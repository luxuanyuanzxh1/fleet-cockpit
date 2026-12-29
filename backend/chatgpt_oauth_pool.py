#!/usr/bin/env python3
"""ChatGPT Official OAuth Account Pool for Fleet Cockpit Standalone Gateway (21003).

Features:
- Multi-account pool stored at ~/.cc-switch/chatgpt_oauth_pool.json (0600 permissions)
- Auto-discovers and deduplicates existing official OAuth credentials from:
    * ~/.codex/auth.json
    * ~/.cc-switch/codex-auth-official.json
- Thread-safe per-account token refresh via OpenAI official OAuth token endpoint
- Session-sticky account affinity (preserves upstream KV/prompt cache across turns)
- Automatic 429 / quota cooldown and rotation to healthy accounts in the pool
- Strict zero-secret exposure: status APIs never emit access_token, refresh_token, or id_token
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import http.client
import json
import os
import pathlib
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.parse
from typing import Any

CCSWITCH_DIR = pathlib.Path.home() / ".cc-switch"
POOL_FILE = CCSWITCH_DIR / "chatgpt_oauth_pool.json"
DISCOVERY_FILES = (
    pathlib.Path.home() / ".codex/auth.json",
    CCSWITCH_DIR / "codex-auth-official.json",
)

OPENAI_TOKEN_URL = "https://auth.openai.com/oauth/token"
OPENAI_CLIENT_ID = os.environ.get("FLEET_OAUTH_CLIENT_ID", "")
CHATGPT_CODEX_BASE = "https://chatgpt.com/backend-api/codex"
REFRESH_SKEW_SECONDS = 300
STICKY_TTL_SECONDS = 1800

_POOL_LOCK = threading.RLock()
_REFRESH_LOCKS: dict[str, threading.Lock] = {}
_SESSION_AFFINITY: dict[str, tuple[str, float]] = {}


def _decode_jwt_claims(token: str) -> dict[str, Any]:
    if not isinstance(token, str) or token.count(".") != 2:
        return {}
    try:
        part = token.split(".")[1]
        raw = base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return {}


def _mask_account_id(acct_id: str) -> str:
    s = str(acct_id or "").strip()
    if len(s) <= 10:
        return s or "unknown"
    return f"{s[:6]}...{s[-4:]}"


def _parse_token_bundle(doc: dict[str, Any], source_label: str) -> dict[str, Any] | None:
    if not isinstance(doc, dict):
        return None
    tokens = doc.get("tokens")
    if not isinstance(tokens, dict):
        return None
    access_token = str(tokens.get("access_token") or "").strip()
    refresh_token = str(tokens.get("refresh_token") or "").strip()
    if not access_token and not refresh_token:
        return None
    claims = _decode_jwt_claims(access_token)
    auth_claim = claims.get("https://api.openai.com/auth")
    if not isinstance(auth_claim, dict):
        auth_claim = {}
    account_id = str(
        tokens.get("account_id")
        or auth_claim.get("chatgpt_account_id")
        or ""
    ).strip()
    if not account_id:
        # Fallback deterministic key without leaking token bytes
        account_id = "acct_" + hashlib.sha256((refresh_token or access_token).encode("utf-8")).hexdigest()[:12]
    exp = int(claims.get("exp") or 0)
    plan = str(auth_claim.get("chatgpt_plan_type") or "chatgpt").strip() or "chatgpt"
    return {
        "account_id": account_id,
        "label": f"ChatGPT {plan.upper()} ({_mask_account_id(account_id)})",
        "plan": plan,
        "source": source_label,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "id_token": str(tokens.get("id_token") or "").strip(),
        "expires_at": exp,
        "last_refresh": str(doc.get("last_refresh") or ""),
        "enabled": True,
        "cooldown_until": 0.0,
        "last_error": "",
        "requests_ok": 0,
        "requests_err": 0,
        "last_used_at": "",
    }


def _atomic_save_pool(data: dict[str, Any], pool_file: pathlib.Path = POOL_FILE) -> None:
    pool_file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".chatgpt-pool-", dir=str(pool_file.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
        os.replace(tmp_name, pool_file)
        os.chmod(pool_file, 0o600)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _load_pool_raw(pool_file: pathlib.Path = POOL_FILE) -> dict[str, Any]:
    if pool_file.is_file():
        try:
            data = json.loads(pool_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("accounts"), list):
                return data
        except Exception:
            pass
    return {"version": 1, "updated_at": "", "accounts": []}


def sync_from_local_files(
    *,
    pool_file: pathlib.Path = POOL_FILE,
    discovery_files: tuple[pathlib.Path, ...] = DISCOVERY_FILES,
    persist: bool = True,
) -> dict[str, Any]:
    """Import/refresh OAuth accounts from ~/.codex/auth.json & ~/.cc-switch/codex-auth-official.json."""
    with _POOL_LOCK:
        pool = _load_pool_raw(pool_file)
        by_id: dict[str, dict[str, Any]] = {
            str(a["account_id"]): dict(a)
            for a in (pool.get("accounts") or [])
            if isinstance(a, dict) and a.get("account_id")
        }
        changed = False
        imported = 0
        for src in discovery_files:
            if not src.is_file():
                continue
            try:
                doc = json.loads(src.read_text(encoding="utf-8"))
            except Exception:
                continue
            parsed = _parse_token_bundle(doc, src.name)
            if not parsed:
                continue
            aid = parsed["account_id"]
            existing = by_id.get(aid)
            if existing is None:
                by_id[aid] = parsed
                changed = True
                imported += 1
            else:
                # Keep whichever credential has a later JWT exp or non-empty refresh token
                old_exp = int(existing.get("expires_at") or 0)
                new_exp = int(parsed.get("expires_at") or 0)
                if new_exp > old_exp or (not existing.get("access_token") and parsed.get("access_token")):
                    existing["access_token"] = parsed["access_token"]
                    if parsed.get("refresh_token"):
                        existing["refresh_token"] = parsed["refresh_token"]
                    if parsed.get("id_token"):
                        existing["id_token"] = parsed["id_token"]
                    existing["expires_at"] = new_exp
                    existing["last_refresh"] = parsed["last_refresh"]
                    existing["plan"] = parsed["plan"]
                    existing["source"] = parsed["source"]
                    changed = True
        pool["accounts"] = list(by_id.values())
        pool["updated_at"] = dt.datetime.now().isoformat(timespec="seconds")
        if persist and (changed or not pool_file.is_file()):
            _atomic_save_pool(pool, pool_file)
        return {"ok": True, "imported": imported, "changed": changed, "total": len(pool["accounts"])}


def _refresh_account_locked(acct: dict[str, Any], *, timeout: float = 20.0) -> tuple[bool, str]:
    rt = str(acct.get("refresh_token") or "").strip()
    if not rt:
        return False, "missing_refresh_token"
    payload = urllib.parse.urlencode(
        {
            "grant_type": "refresh_token",
            "client_id": OPENAI_CLIENT_ID,
            "refresh_token": rt,
        }
    ).encode("utf-8")
    parsed = urllib.parse.urlsplit(OPENAI_TOKEN_URL)
    ctx = ssl.create_default_context()
    conn = http.client.HTTPSConnection(parsed.hostname or "auth.openai.com", parsed.port or 443, timeout=timeout, context=ctx)
    try:
        conn.request(
            "POST",
            parsed.path,
            body=payload,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
        )
        resp = conn.getresponse()
        raw = resp.read(65536)
        if resp.status >= 400:
            return False, f"refresh_http_{resp.status}"
        data = json.loads(raw.decode("utf-8"))
        new_at = str(data.get("access_token") or "").strip()
        if not new_at:
            return False, "refresh_missing_access_token"
        new_rt = str(data.get("refresh_token") or "").strip()
        claims = _decode_jwt_claims(new_at)
        acct["access_token"] = new_at
        if new_rt:
            acct["refresh_token"] = new_rt
        if data.get("id_token"):
            acct["id_token"] = str(data["id_token"])
        acct["expires_at"] = int(claims.get("exp") or (int(time.time()) + int(data.get("expires_in") or 3600)))
        acct["last_refresh"] = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
        acct["last_error"] = ""
        return True, "refreshed"
    except Exception as exc:
        return False, f"refresh_error:{type(exc).__name__}"
    finally:
        try:
            conn.close()
        except Exception:
            pass


def ensure_valid_token(account_id: str, *, pool_file: pathlib.Path = POOL_FILE, force: bool = False) -> dict[str, Any] | None:
    """Return an account dict with a valid access_token, refreshing safely if near expiry."""
    with _POOL_LOCK:
        lock = _REFRESH_LOCKS.setdefault(account_id, threading.Lock())
    with lock:
        with _POOL_LOCK:
            pool = _load_pool_raw(pool_file)
            acct = next((a for a in pool.get("accounts") or [] if a.get("account_id") == account_id), None)
            if acct is None:
                return None
            now = int(time.time())
            exp = int(acct.get("expires_at") or 0)
            needs_refresh = force or not acct.get("access_token") or (exp > 0 and exp - now <= REFRESH_SKEW_SECONDS)
            if not needs_refresh:
                return dict(acct)
            acct_copy = dict(acct)
        ok, reason = _refresh_account_locked(acct_copy)
        with _POOL_LOCK:
            pool = _load_pool_raw(pool_file)
            for idx, item in enumerate(pool.get("accounts") or []):
                if item.get("account_id") == account_id:
                    if ok:
                        pool["accounts"][idx] = acct_copy
                    else:
                        item["last_error"] = reason
                        item["cooldown_until"] = max(float(item.get("cooldown_until") or 0), time.time() + 120.0)
                    pool["updated_at"] = dt.datetime.now().isoformat(timespec="seconds")
                    _atomic_save_pool(pool, pool_file)
                    return dict(pool["accounts"][idx]) if ok else None
        return None


def select_account(
    *,
    session_key: str = "",
    pool_file: pathlib.Path = POOL_FILE,
    auto_sync: bool = True,
) -> dict[str, Any] | None:
    """Pick a healthy ChatGPT OAuth account with session-sticky affinity for KV cache preservation."""
    if auto_sync and not pool_file.is_file():
        sync_from_local_files(pool_file=pool_file, persist=True)
    with _POOL_LOCK:
        pool = _load_pool_raw(pool_file)
        accounts = [a for a in (pool.get("accounts") or []) if a.get("enabled", True)]
        if not accounts and auto_sync:
            sync_from_local_files(pool_file=pool_file, persist=True)
            pool = _load_pool_raw(pool_file)
            accounts = [a for a in (pool.get("accounts") or []) if a.get("enabled", True)]
        if not accounts:
            return None

        now = time.time()
        healthy = [a for a in accounts if float(a.get("cooldown_until") or 0) <= now]
        candidates = healthy or sorted(accounts, key=lambda a: float(a.get("cooldown_until") or 0))

        # Session-sticky affinity: keep multi-turn conversation on the same account for prompt cache hits
        if session_key:
            pinned = _SESSION_AFFINITY.get(session_key)
            if pinned and pinned[1] > now:
                match = next((a for a in candidates if a.get("account_id") == pinned[0]), None)
                if match is not None:
                    candidates = [match] + [a for a in candidates if a.get("account_id") != match.get("account_id")]

        # Prefer least-recently-errored & longest remaining validity
        candidates.sort(
            key=lambda a: (
                0 if (session_key and _SESSION_AFFINITY.get(session_key, ("", 0))[0] == a.get("account_id")) else 1,
                int(a.get("requests_err") or 0),
                -int(a.get("expires_at") or 0),
            )
        )
        chosen_id = str(candidates[0]["account_id"])

    valid = ensure_valid_token(chosen_id, pool_file=pool_file)
    if valid and session_key:
        with _POOL_LOCK:
            if len(_SESSION_AFFINITY) > 4096:
                _SESSION_AFFINITY.clear()
            _SESSION_AFFINITY[session_key] = (chosen_id, time.time() + STICKY_TTL_SECONDS)
    return valid


def record_outcome(
    account_id: str,
    *,
    ok: bool,
    status_code: int = 200,
    error: str = "",
    cooldown_s: float = 0.0,
    pool_file: pathlib.Path = POOL_FILE,
) -> None:
    if not account_id:
        return
    with _POOL_LOCK:
        pool = _load_pool_raw(pool_file)
        changed = False
        for item in pool.get("accounts") or []:
            if item.get("account_id") != account_id:
                continue
            item["last_used_at"] = dt.datetime.now().isoformat(timespec="seconds")
            if ok:
                item["requests_ok"] = int(item.get("requests_ok") or 0) + 1
                item["last_error"] = ""
                item["cooldown_until"] = 0.0
            else:
                item["requests_err"] = int(item.get("requests_err") or 0) + 1
                item["last_error"] = (error or f"HTTP {status_code}")[:160]
                if cooldown_s > 0 or status_code in (401, 402, 429):
                    delay = cooldown_s or (300.0 if status_code in (402, 429) else 60.0)
                    item["cooldown_until"] = max(float(item.get("cooldown_until") or 0), time.time() + delay)
            changed = True
            break
        if changed:
            pool["updated_at"] = dt.datetime.now().isoformat(timespec="seconds")
            try:
                _atomic_save_pool(pool, pool_file)
            except OSError:
                pass


def get_pool_status(*, pool_file: pathlib.Path = POOL_FILE, auto_sync: bool = True) -> dict[str, Any]:
    """Return sanitized pool status safe for UI and API (never leaks raw tokens)."""
    if auto_sync:
        sync_from_local_files(pool_file=pool_file, persist=True)
    with _POOL_LOCK:
        pool = _load_pool_raw(pool_file)
        now = time.time()
        rows: list[dict[str, Any]] = []
        healthy_count = 0
        for a in pool.get("accounts") or []:
            exp = int(a.get("expires_at") or 0)
            rem_h = round((exp - now) / 3600.0, 1) if exp > 0 else None
            cooling = float(a.get("cooldown_until") or 0) > now
            expired = exp > 0 and exp <= now
            has_rt = bool(a.get("refresh_token"))
            status = "cooldown" if cooling else ("expired" if (expired and not has_rt) else ("expiring" if (rem_h is not None and rem_h < 24) else "healthy"))
            if status in ("healthy", "expiring") and a.get("enabled", True):
                healthy_count += 1
            rows.append(
                {
                    "account_id_masked": _mask_account_id(str(a.get("account_id") or "")),
                    "label": a.get("label") or _mask_account_id(str(a.get("account_id") or "")),
                    "plan": a.get("plan") or "chatgpt",
                    "source": a.get("source") or "",
                    "enabled": bool(a.get("enabled", True)),
                    "has_refresh_token": has_rt,
                    "expires_at": dt.datetime.fromtimestamp(exp).strftime("%Y-%m-%d %H:%M") if exp > 0 else "未知",
                    "remaining_hours": rem_h,
                    "status": status,
                    "status_zh": {
                        "healthy": "在线可用",
                        "expiring": "即将自动续签",
                        "cooldown": "限流冷却中",
                        "expired": "需重新登录",
                    }.get(status, status),
                    "requests_ok": int(a.get("requests_ok") or 0),
                    "requests_err": int(a.get("requests_err") or 0),
                    "last_used_at": a.get("last_used_at") or "",
                    "last_error": a.get("last_error") or "",
                }
            )
        return {
            "ok": True,
            "updated_at": pool.get("updated_at") or "",
            "total": len(rows),
            "healthy": healthy_count,
            "sticky_sessions": len(_SESSION_AFFINITY),
            "accounts": rows,
        }


def launch_oauth_login() -> dict[str, Any]:
    """Open an interactive local Terminal running `codex login` so the user signs in securely via browser."""
    script = (
        'tell application "Terminal"\n'
        '  activate\n'
        '  do script "echo \\"即将启动 ChatGPT/Codex 官方浏览器 OAuth 登录，完成后中控台将自动导入账号池...\\"; codex login"\n'
        'end tell'
    )
    try:
        subprocess.run(["/usr/bin/osascript", "-e", script], check=True, timeout=8)
        return {"ok": True, "summary": "已拉起终端执行 codex login 浏览器登录，完成后点「同步账号池」即可自动收录"}
    except Exception as exc:
        return {"ok": False, "reason": f"launch_failed:{type(exc).__name__}"}
