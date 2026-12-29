#!/usr/bin/env python3
"""Local-only Bitwarden Vault Integration for Fleet Cockpit.

Security guarantees:
- Master password is NEVER passed as a CLI argument, NEVER logged, NEVER stored.
- BW_SESSION key lives strictly in process RAM with an automatic idle lock timer
  and is NEVER persisted to disk or returned to any HTTP client or AI/DSH tool.
- Vault plaintext fields are served ONLY to verified 127.0.0.1 same-origin UI requests
  with Cache-Control: no-store, never cached to disk, never emitted to SSE/events/logs.
"""

from __future__ import annotations

import base64
import collections
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any

HOME = pathlib.Path.home()
BW_EXT_ID = "nngceckbapebfimnlniiiahkandclblb"

_LOCK = threading.Lock()
_SESSION: dict[str, Any] = {
    "key": None,
    "unlocked_at": 0.0,
    "last_active": 0.0,
    "auto_lock_sec": 900,  # 15 minutes default
}
_MEM_CACHE: dict[str, Any] = {
    "items": None,
    "items_ts": 0.0,
    "trash": None,
    "trash_ts": 0.0,
    "folders": None,
    "folders_ts": 0.0,
    "status": None,
    "status_ts": 0.0,
}

ALLOWED_IMPORT_FORMATS = {
    "safaricsv": "Apple 密码 / Safari CSV",
    "chromecsv": "Google Chrome / 夸克 (Chromium) CSV",
    "bitwardencsv": "Bitwarden CSV",
    "bitwardenjson": "Bitwarden JSON",
    "edgecsv": "Microsoft Edge CSV",
    "firefoxcsv": "Firefox CSV",
    "1password1pux": "1Password (.1pux)",
}


def _find_bw() -> str | None:
    for cand in (
        shutil.which("bw"),
        str(HOME / ".local/bin/bw"),
        "/opt/homebrew/bin/bw",
        "/usr/local/bin/bw",
    ):
        if cand and pathlib.Path(cand).is_file():
            return cand
    return None


def _clear_mem_cache() -> None:
    _MEM_CACHE["items"] = None
    _MEM_CACHE["items_ts"] = 0.0
    _MEM_CACHE["trash"] = None
    _MEM_CACHE["trash_ts"] = 0.0
    _MEM_CACHE["folders"] = None
    _MEM_CACHE["folders_ts"] = 0.0
    _MEM_CACHE["status"] = None
    _MEM_CACHE["status_ts"] = 0.0


def _get_session_key(touch: bool = True) -> str | None:
    with _LOCK:
        key = _SESSION.get("key")
        if not key:
            return None
        now = time.monotonic()
        limit = max(60, int(_SESSION.get("auto_lock_sec") or 900))
        if now - float(_SESSION.get("last_active") or 0.0) > limit:
            _SESSION["key"] = None
            _SESSION["unlocked_at"] = 0.0
            _SESSION["last_active"] = 0.0
            _clear_mem_cache()
            return None
        if touch:
            _SESSION["last_active"] = now
        return str(key)


def _remaining_lock_sec() -> int:
    with _LOCK:
        if not _SESSION.get("key"):
            return 0
        limit = max(60, int(_SESSION.get("auto_lock_sec") or 900))
        elapsed = time.monotonic() - float(_SESSION.get("last_active") or 0.0)
        return max(0, int(limit - elapsed))


def _run_bw(
    args: list[str],
    *,
    session_key: str | None = None,
    extra_env: dict[str, str] | None = None,
    stdin_text: str | None = None,
    timeout: float = 25.0,
) -> tuple[int, str, str]:
    bw_bin = _find_bw()
    if not bw_bin:
        return 127, "", "本机未找到 Bitwarden CLI (bw)"
    env = dict(os.environ)
    env["PATH"] = f"{HOME / '.local/bin'}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    env.pop("BW_SESSION", None)
    env.pop("BW_PASSWORD", None)
    env.pop("BW_CLIENTID", None)
    env.pop("BW_CLIENTSECRET", None)
    if session_key:
        env["BW_SESSION"] = session_key
    if extra_env:
        env.update(extra_env)
    cmd = [bw_bin, "--nointeraction", *args]
    try:
        proc = subprocess.run(
            cmd,
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", "Bitwarden CLI 响应超时，请稍后重试"
    except OSError as exc:
        return 1, "", f"执行 Bitwarden CLI 失败: {exc}"
    finally:
        env.pop("BW_SESSION", None)
        env.pop("BW_PASSWORD", None)
        env.pop("BW_CLIENTID", None)
        env.pop("BW_CLIENTSECRET", None)


def detect_platform_sync_readiness() -> dict[str, Any]:
    """Read-only check of Chrome/Quark/Safari/Apple Passwords integration on this Mac."""
    def _has_ext(base: pathlib.Path) -> list[str]:
        if not base.is_dir():
            return []
        return sorted({p.parent.parent.name for p in base.glob(f"*/Extensions/{BW_EXT_ID}")})

    chrome_profiles = _has_ext(HOME / "Library/Application Support/Google/Chrome")
    quark_profiles = _has_ext(HOME / "Library/Application Support/Quark")
    edge_profiles = _has_ext(HOME / "Library/Application Support/Microsoft Edge")

    bw_app = pathlib.Path("/Applications/Bitwarden.app")
    plugins_dir = bw_app / "Contents/PlugIns"
    safari_ext = (plugins_dir / "safari.appex").exists()
    macos_autofill = (plugins_dir / "autofill-extension.appex").exists()
    apple_passwords = pathlib.Path("/System/Applications/Passwords.app").exists()

    return {
        "bitwarden_app_installed": bw_app.exists(),
        "bw_cli_installed": _find_bw() is not None,
        "chrome_ext_installed": bool(chrome_profiles),
        "chrome_profiles": chrome_profiles,
        "quark_ext_installed": bool(quark_profiles),
        "quark_profiles": quark_profiles,
        "edge_ext_installed": bool(edge_profiles),
        "safari_ext_bundled": safari_ext,
        "macos_autofill_bundled": macos_autofill,
        "apple_passwords_app": apple_passwords,
        "architecture_note": (
            "Apple 密码（iCloud 钥匙串）与 Google 密码管理器均处于系统加密沙盒，不开放第三方后台静默双向写入接口。"
            "最稳妥方案是以 Bitwarden 为唯一主库：一次性将 Apple/Chrome/夸克存量 CSV 导入 Bitwarden，"
            "同时开启 macOS/iOS 系统级 Bitwarden 自动填充与 Chrome/夸克 Bitwarden 扩展，即可在全平台共用同一份密码。"
        ),
        "platforms": [
            {
                "id": "apple",
                "name": "Apple 密码 / Safari / iPhone 自动填充",
                "icon": "/assets/icons/safari.png",
                "ready": bw_app.exists() and macos_autofill and safari_ext,
                "status_zh": "插件已内置 · 可设系统默认自动填充" if macos_autofill else "需安装 Bitwarden 桌面端",
                "sync_mode": "系统级自动填充共用 + CSV 双向导入/导出",
                "steps": [
                    "Mac 打开「系统设置 → 通用 → 自动填充与密码」，打开 Bitwarden 开关（Safari 与全系统 App 直接填充 Bitwarden 密码与通行密钥）",
                    "iPhone/iPad 打开「设置 → 通用 → 自动填充与密码」，勾选 Bitwarden",
                    "如需把原有 Apple 密码迁入 Bitwarden：在 Apple 密码 App 点「文件 → 导出密码为 CSV」，再到下方一键导入",
                ],
                "actions": [
                    {"target": "apple_autofill_settings", "label": "打开系统自动填充设置", "primary": True},
                    {"target": "apple_passwords_app", "label": "打开 Apple 密码 App", "primary": False},
                ],
            },
            {
                "id": "chrome",
                "name": "Google Chrome 密码联动",
                "icon": "/assets/icons/chrome.png",
                "ready": bool(chrome_profiles),
                "status_zh": f"Bitwarden 扩展已装 ({', '.join(chrome_profiles)})" if chrome_profiles else "待装 Chrome 扩展",
                "sync_mode": "扩展接管自动填充 + CSV 一键导入",
                "steps": [
                    "Chrome 已安装 Bitwarden 扩展，登录即可直接自动填充与自动保存新密码到 Bitwarden",
                    "建议在 Chrome 密码设置中关闭「提示保存密码」，避免与 Bitwarden 重复弹窗",
                    "在 Chrome 密码管理器「设置 → 导出密码」得到 CSV，再到下方一键导入 Bitwarden 完成统一",
                ],
                "actions": [
                    {"target": "chrome_passwords", "label": "打开 Chrome 密码设置", "primary": True},
                    {"target": "chrome_bw_ext", "label": "打开 Bitwarden 扩展页", "primary": False},
                ],
            },
            {
                "id": "quark",
                "name": "夸克浏览器密码联动",
                "icon": "/assets/icons/quark.png",
                "ready": bool(quark_profiles),
                "status_zh": f"Bitwarden 扩展已装 ({', '.join(quark_profiles)})" if quark_profiles else "待装夸克扩展",
                "sync_mode": "扩展接管自动填充 + Chromium CSV 导入",
                "steps": [
                    "夸克浏览器已安装 Bitwarden 扩展，开启后所有网站登录直接读写 Bitwarden 主库",
                    "在夸克设置 → 密码管理导出 CSV，选「Google Chrome / 夸克 CSV」一键导入 Bitwarden",
                ],
                "actions": [
                    {"target": "quark_app", "label": "打开夸克浏览器", "primary": True},
                    {"target": "bitwarden_app", "label": "打开 Bitwarden 客户端", "primary": False},
                ],
            },
        ],
    }


def get_status(force: bool = False) -> dict[str, Any]:
    now = time.monotonic()
    key = _get_session_key(touch=False)
    raw_st: dict[str, Any] = {}
    with _LOCK:
        cached = _MEM_CACHE.get("status")
        if not force and cached and (now - float(_MEM_CACHE.get("status_ts") or 0.0) < 45.0):
            raw_st = dict(cached)
    if not raw_st:
        rc, out, err = _run_bw(["status"], timeout=8.0)
        if rc == 0 and out.strip():
            try:
                raw_st = json.loads(out.strip())
            except json.JSONDecodeError:
                raw_st = {"status": "error", "error": out.strip()[:160]}
        else:
            raw_st = {"status": "unavailable" if rc == 127 else "locked", "error": (err or out).strip()[:160]}
        with _LOCK:
            _MEM_CACHE["status"] = dict(raw_st)
            _MEM_CACHE["status_ts"] = now

    cli_status = str(raw_st.get("status") or "locked")
    effective_status = "unlocked" if key else ("unauthenticated" if cli_status == "unauthenticated" else "locked")
    return {
        "ok": True,
        "status": effective_status,
        "unlocked": bool(key),
        "server_url": raw_st.get("serverUrl") or "https://vault.bitwarden.com",
        "user_email": raw_st.get("userEmail") or "",
        "last_sync": raw_st.get("lastSync") or "",
        "auto_lock_minutes": max(1, int((_SESSION.get("auto_lock_sec") or 900) // 60)),
        "remaining_sec": _remaining_lock_sec(),
        "import_formats": [{"id": k, "label": v} for k, v in ALLOWED_IMPORT_FORMATS.items()],
        "platform_sync": detect_platform_sync_readiness(),
    }


def _extract_session_key(stdout: str) -> str:
    for line in reversed((stdout or "").splitlines()):
        tok = line.strip()
        if not tok:
            continue
        # Bitwarden --raw session key is a 64-byte base64 string (around 88 chars, no spaces).
        if len(tok) >= 40 and " " not in tok and not tok.startswith("{") and "Error" not in tok:
            return tok
    return ""


def _store_session(session_key: str, auto_lock_minutes: int = 15) -> int:
    lock_sec = max(60, min(int(auto_lock_minutes or 15) * 60, 7200))
    now = time.monotonic()
    with _LOCK:
        _SESSION["key"] = session_key
        _SESSION["unlocked_at"] = now
        _SESSION["last_active"] = now
        _SESSION["auto_lock_sec"] = lock_sec
        _clear_mem_cache()
    return lock_sec


def _classify_auth_error(raw_msg: str) -> dict[str, Any]:
    low = raw_msg.lower()
    if "invalid master password" in low or "invalid username or password" in low:
        return {"error": "邮箱或主密码不正确，请核对后重试", "need_relogin": False, "need_2fa": False}
    if "two-step" in low or "two factor" in low or "twofactor" in low or "2fa" in low:
        return {
            "error": "账号开启了二步验证（2FA），请切换到「重新登录 / 2FA」填写 6 位验证码，或使用「API Key 登录」",
            "need_relogin": True,
            "need_2fa": True,
        }
    if "new device" in low or "device verification" in low or "verification code" in low:
        return {
            "error": "Bitwarden 触发了新设备邮箱验证，请查看邮箱验证码后使用「终端交互登录」，或直接用「API Key 登录」（一次配置永久免验证）",
            "need_relogin": True,
            "need_2fa": True,
            "need_device_verify": True,
        }
    if "captcha" in low:
        return {
            "error": "Bitwarden 服务端触发人机校验，请直接改用「API Key 登录」（官方推荐，不受人机校验拦截）",
            "need_relogin": True,
            "need_apikey": True,
        }
    if "invalid_grant" in low or "unable to fetch serverconfig" in low or "not logged in" in low:
        return {
            "error": "本机旧 Bitwarden CLI 登录令牌已过期（invalid_grant），请使用「重新登录 / 2FA」或「API Key 登录」刷新会话",
            "need_relogin": True,
            "need_2fa": False,
        }
    return {"error": (raw_msg or "认证失败").strip()[:220], "need_relogin": False, "need_2fa": False}


def unlock_vault(master_password: str, auto_lock_minutes: int = 15) -> dict[str, Any]:
    if not master_password:
        return {"ok": False, "error": "请输入 Bitwarden 主密码"}
    pre_status = get_status(force=False)
    rc, out, err = _run_bw(
        ["unlock", "--passwordenv", "BW_PASSWORD", "--raw"],
        extra_env={"BW_PASSWORD": master_password},
        timeout=25.0,
    )
    session_key = _extract_session_key(out)
    if rc != 0 or not session_key:
        raw_msg = (err or out or "解锁失败，请检查主密码").strip()
        low = raw_msg.lower()
        # Auto-recover expired CLI OAuth refresh token (invalid_grant) by re-logging in once.
        if ("invalid_grant" in low or "unable to fetch serverconfig" in low) and pre_status.get("user_email"):
            relogin = login_vault(
                email=str(pre_status["user_email"]),
                master_password=master_password,
                auto_lock_minutes=auto_lock_minutes,
            )
            if relogin.get("ok"):
                relogin["message"] = "检测到旧令牌过期，已自动刷新会话并解锁密码库"
                return relogin
            relogin["need_relogin"] = True
            return relogin
        info = _classify_auth_error(raw_msg)
        return {"ok": False, **info}

    lock_sec = _store_session(session_key, auto_lock_minutes)
    _run_bw(["sync"], session_key=session_key, timeout=15.0)
    st = get_status(force=True)
    st["message"] = f"密码库已解锁（纯内存会话，无操作 {lock_sec // 60} 分钟后自动锁库）"
    return st


def login_vault(
    email: str,
    master_password: str,
    method: int | None = None,
    code: str | None = None,
    auto_lock_minutes: int = 15,
) -> dict[str, Any]:
    if not email or not master_password:
        return {"ok": False, "error": "请填写邮箱与主密码"}
    # Clear stale/expired CLI session first so `bw login` never fails with "already logged in".
    _run_bw(["logout"], timeout=10.0)
    args = ["login", email.strip(), "--passwordenv", "BW_PASSWORD", "--raw"]
    if method is not None and code:
        args.extend(["--method", str(int(method)), "--code", str(code).strip()])
    rc, out, err = _run_bw(args, extra_env={"BW_PASSWORD": master_password}, timeout=30.0)
    session_key = _extract_session_key(out)
    if rc != 0 or not session_key:
        raw_msg = (err or out or "登录失败").strip()
        info = _classify_auth_error(raw_msg)
        return {"ok": False, **info}
    lock_sec = _store_session(session_key, auto_lock_minutes)
    _run_bw(["sync"], session_key=session_key, timeout=15.0)
    st = get_status(force=True)
    st["message"] = f"已重新登录并解锁 Bitwarden 密码库（无操作 {lock_sec // 60} 分钟后自动锁库）"
    return st


def login_with_apikey(
    client_id: str,
    client_secret: str,
    master_password: str,
    auto_lock_minutes: int = 15,
) -> dict[str, Any]:
    cid = str(client_id or "").strip()
    csec = str(client_secret or "").strip()
    if not cid or not csec or not master_password:
        return {"ok": False, "error": "请完整填写 Client ID、Client Secret 与主密码"}
    _run_bw(["logout"], timeout=10.0)
    rc1, out1, err1 = _run_bw(
        ["login", "--apikey"],
        extra_env={"BW_CLIENTID": cid, "BW_CLIENTSECRET": csec},
        timeout=25.0,
    )
    if rc1 != 0:
        info = _classify_auth_error((err1 or out1 or "API Key 登录失败").strip())
        return {"ok": False, **info}
    rc2, out2, err2 = _run_bw(
        ["unlock", "--passwordenv", "BW_PASSWORD", "--raw"],
        extra_env={"BW_PASSWORD": master_password},
        timeout=25.0,
    )
    session_key = _extract_session_key(out2)
    if rc2 != 0 or not session_key:
        info = _classify_auth_error((err2 or out2 or "API Key 已登录，但主密码解锁失败").strip())
        return {"ok": False, **info}
    lock_sec = _store_session(session_key, auto_lock_minutes)
    _run_bw(["sync"], session_key=session_key, timeout=15.0)
    st = get_status(force=True)
    st["message"] = f"已通过 API Key 登录并解锁密码库（无操作 {lock_sec // 60} 分钟后自动锁库）"
    return st


def logout_vault() -> dict[str, Any]:
    with _LOCK:
        _SESSION["key"] = None
        _SESSION["unlocked_at"] = 0.0
        _SESSION["last_active"] = 0.0
        _clear_mem_cache()
    _run_bw(["logout"], timeout=10.0)
    st = get_status(force=True)
    st["message"] = "已退出旧 Bitwarden CLI 登录态，请重新登录"
    return st


def lock_vault() -> dict[str, Any]:
    with _LOCK:
        _SESSION["key"] = None
        _SESSION["unlocked_at"] = 0.0
        _SESSION["last_active"] = 0.0
        _clear_mem_cache()
    _run_bw(["lock"], timeout=8.0)
    st = get_status(force=True)
    st["message"] = "密码库已立即锁定，内存会话已清除"
    return st


def sync_vault() -> dict[str, Any]:
    key = _get_session_key()
    if not key:
        return {"ok": False, "locked": True, "error": "请先解锁密码库"}
    rc, out, err = _run_bw(["sync"], session_key=key, timeout=25.0)
    if rc != 0:
        return {"ok": False, "error": (err or out or "云端同步失败").strip()[:200]}
    with _LOCK:
        _clear_mem_cache()
    st = get_status(force=True)
    st["message"] = "已与 Bitwarden 云端完成双向同步"
    return st


def _load_raw_folders(key: str, force: bool = False) -> list[dict[str, Any]]:
    now = time.monotonic()
    with _LOCK:
        if not force and _MEM_CACHE.get("folders") is not None and (now - float(_MEM_CACHE.get("folders_ts") or 0.0) < 20.0):
            return list(_MEM_CACHE["folders"])
    rc, out, _ = _run_bw(["list", "folders"], session_key=key, timeout=15.0)
    if rc != 0 or not out.strip():
        return []
    try:
        rows = json.loads(out)
        if not isinstance(rows, list):
            return []
    except json.JSONDecodeError:
        return []
    with _LOCK:
        _MEM_CACHE["folders"] = rows
        _MEM_CACHE["folders_ts"] = now
    return rows


def _load_raw_items(key: str, *, trash: bool = False, force: bool = False) -> list[dict[str, Any]]:
    now = time.monotonic()
    ck = "trash" if trash else "items"
    tk = "trash_ts" if trash else "items_ts"
    with _LOCK:
        if not force and _MEM_CACHE.get(ck) is not None and (now - float(_MEM_CACHE.get(tk) or 0.0) < 20.0):
            return list(_MEM_CACHE[ck])
    args = ["list", "items", "--trash"] if trash else ["list", "items"]
    rc, out, _ = _run_bw(args, session_key=key, timeout=25.0)
    if rc != 0 or not out.strip():
        return []
    try:
        rows = json.loads(out)
        if not isinstance(rows, list):
            return []
    except json.JSONDecodeError:
        return []
    with _LOCK:
        _MEM_CACHE[ck] = rows
        _MEM_CACHE[tk] = now
    return rows


def _summarize_item(it: dict[str, Any], folder_map: dict[str, str]) -> dict[str, Any]:
    itype = int(it.get("type") or 1)
    login = it.get("login") or {}
    card = it.get("card") or {}
    ident = it.get("identity") or {}
    uris = [str(u.get("uri") or "") for u in (login.get("uris") or []) if isinstance(u, dict) and u.get("uri")]
    fid = it.get("folderId")
    card_num = str(card.get("number") or "")
    last4 = card_num[-4:] if len(card_num) >= 4 else ""
    subtitle = ""
    if itype == 1:
        subtitle = str(login.get("username") or (uris[0] if uris else ""))
    elif itype == 2:
        subtitle = "安全笔记"
    elif itype == 3:
        subtitle = f"{card.get('brand') or '银行卡'} •••• {last4}" if last4 else (card.get("cardholderName") or "银行卡")
    elif itype == 4:
        subtitle = " ".join(x for x in (ident.get("firstName"), ident.get("lastName"), ident.get("email")) if x) or "身份信息"

    return {
        "id": str(it.get("id") or ""),
        "type": itype,
        "name": str(it.get("name") or "未命名条目"),
        "subtitle": subtitle,
        "folder_id": fid,
        "folder_name": folder_map.get(str(fid or ""), ""),
        "favorite": bool(it.get("favorite")),
        "username": str(login.get("username") or ""),
        "uris": uris[:5],
        "has_password": bool(login.get("password")),
        "has_totp": bool(login.get("totp")),
        "has_notes": bool(it.get("notes")),
        "revision_date": str(it.get("revisionDate") or ""),
        "deleted_date": it.get("deletedDate"),
    }


def _compute_audit(items: list[dict[str, Any]]) -> dict[str, Any]:
    logins = [it for it in items if int(it.get("type") or 0) == 1]
    pwd_hashes: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
    weak: list[dict[str, str]] = []
    http_only: list[dict[str, str]] = []
    totp_count = 0

    for it in logins:
        login = it.get("login") or {}
        pwd = str(login.get("password") or "")
        item_ref = {"id": str(it.get("id") or ""), "name": str(it.get("name") or "")}
        if login.get("totp"):
            totp_count += 1
        if pwd:
            h = hashlib.sha256(pwd.encode("utf-8")).hexdigest()
            pwd_hashes[h].append(item_ref)
            classes = sum(
                1
                for pat in (r"[a-z]", r"[A-Z]", r"[0-9]", r"[^A-Za-z0-9]")
                if re.search(pat, pwd)
            )
            if len(pwd) < 10 or classes < 2:
                weak.append(item_ref)
        uris = [str(u.get("uri") or "") for u in (login.get("uris") or []) if isinstance(u, dict)]
        if uris and all(u.startswith("http://") and "127.0.0.1" not in u and "localhost" not in u for u in uris):
            http_only.append(item_ref)

    reused: list[dict[str, str]] = []
    reused_groups = 0
    for refs in pwd_hashes.values():
        if len(refs) > 1:
            reused_groups += 1
            reused.extend(refs)

    total_logins = len(logins)
    score = 100
    if total_logins > 0:
        score -= min(35, int((len(weak) / total_logins) * 100))
        score -= min(35, int((len(reused) / total_logins) * 80))
        score -= min(10, len(http_only) * 2)
    return {
        "score": max(20, score),
        "total_items": len(items),
        "total_logins": total_logins,
        "totp_count": totp_count,
        "weak_count": len(weak),
        "reused_count": len(reused),
        "reused_groups": reused_groups,
        "http_count": len(http_only),
        "weak_items": weak[:20],
        "reused_items": reused[:20],
    }


def list_vault_items(
    *,
    search: str = "",
    folder_id: str = "",
    item_type: int | None = None,
    favorite: bool = False,
    trash: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    key = _get_session_key()
    if not key:
        return {"ok": False, "locked": True, "error": "密码库已锁定，请先输入主密码解锁"}
    folders = _load_raw_folders(key, force=force)
    folder_map = {str(f.get("id") or ""): str(f.get("name") or "") for f in folders if f.get("id")}
    raw_items = _load_raw_items(key, trash=trash, force=force)
    q = search.strip().lower()

    counts = {
        "all": len(raw_items),
        "favorites": sum(1 for it in raw_items if it.get("favorite")),
        "login": sum(1 for it in raw_items if int(it.get("type") or 0) == 1),
        "note": sum(1 for it in raw_items if int(it.get("type") or 0) == 2),
        "card": sum(1 for it in raw_items if int(it.get("type") or 0) == 3),
        "identity": sum(1 for it in raw_items if int(it.get("type") or 0) == 4),
    }

    filtered = []
    for it in raw_items:
        if favorite and not it.get("favorite"):
            continue
        if item_type and int(it.get("type") or 0) != int(item_type):
            continue
        if folder_id:
            if folder_id == "__none__":
                if it.get("folderId"):
                    continue
            elif str(it.get("folderId") or "") != folder_id:
                continue
        summary = _summarize_item(it, folder_map)
        if q:
            hay = " ".join(
                [summary["name"], summary["subtitle"], summary["username"], " ".join(summary["uris"]), summary["folder_name"]]
            ).lower()
            if q not in hay:
                continue
        filtered.append(summary)

    filtered.sort(key=lambda x: (not x["favorite"], x["name"].lower()))
    return {
        "ok": True,
        "unlocked": True,
        "remaining_sec": _remaining_lock_sec(),
        "counts": counts,
        "folders": [{"id": str(f.get("id") or ""), "name": str(f.get("name") or "")} for f in folders if f.get("id")],
        "items": filtered,
        "audit": _compute_audit(raw_items) if not trash else None,
    }


def get_item_detail(item_id: str) -> dict[str, Any]:
    key = _get_session_key()
    if not key:
        return {"ok": False, "locked": True, "error": "密码库已锁定"}
    if not item_id or len(item_id) > 80:
        return {"ok": False, "error": "条目 ID 无效"}
    raw = None
    for is_trash in (False, True):
        for it in _load_raw_items(key, trash=is_trash):
            if str(it.get("id") or "") == item_id:
                raw = it
                break
        if raw:
            break
    if raw is None:
        rc, out, err = _run_bw(["get", "item", item_id], session_key=key, timeout=12.0)
        if rc != 0 or not out.strip():
            return {"ok": False, "error": (err or out or "未找到该条目").strip()[:160]}
        raw = json.loads(out)

    login = raw.get("login") or {}
    card = raw.get("card") or {}
    ident = raw.get("identity") or {}
    totp_info = None
    if login.get("totp"):
        totp_res = get_item_totp(item_id)
        if totp_res.get("ok"):
            totp_info = totp_res

    return {
        "ok": True,
        "item": {
            "id": str(raw.get("id") or ""),
            "type": int(raw.get("type") or 1),
            "name": str(raw.get("name") or ""),
            "folder_id": raw.get("folderId") or "",
            "favorite": bool(raw.get("favorite")),
            "notes": str(raw.get("notes") or ""),
            "revision_date": str(raw.get("revisionDate") or ""),
            "deleted_date": raw.get("deletedDate"),
            "login": {
                "username": str(login.get("username") or ""),
                "password": str(login.get("password") or ""),
                "totp_configured": bool(login.get("totp")),
                "totp": str(login.get("totp") or ""),
                "uris": [str(u.get("uri") or "") for u in (login.get("uris") or []) if isinstance(u, dict) and u.get("uri")],
            },
            "card": {
                "cardholderName": str(card.get("cardholderName") or ""),
                "brand": str(card.get("brand") or ""),
                "number": str(card.get("number") or ""),
                "expMonth": str(card.get("expMonth") or ""),
                "expYear": str(card.get("expYear") or ""),
                "code": str(card.get("code") or ""),
            },
            "identity": {
                "firstName": str(ident.get("firstName") or ""),
                "lastName": str(ident.get("lastName") or ""),
                "email": str(ident.get("email") or ""),
                "phone": str(ident.get("phone") or ""),
                "company": str(ident.get("company") or ""),
                "username": str(ident.get("username") or ""),
            },
            "fields": [
                {"name": str(f.get("name") or ""), "value": str(f.get("value") or ""), "type": int(f.get("type") or 0)}
                for f in (raw.get("fields") or [])
                if isinstance(f, dict)
            ],
            "totp_live": totp_info,
        },
    }


def get_item_totp(item_id: str) -> dict[str, Any]:
    key = _get_session_key()
    if not key:
        return {"ok": False, "locked": True, "error": "密码库已锁定"}
    rc, out, err = _run_bw(["get", "totp", item_id], session_key=key, timeout=10.0)
    if rc != 0 or not out.strip():
        return {"ok": False, "error": (err or out or "无 TOTP 验证码").strip()[:140]}
    period = 30
    remaining = period - (int(time.time()) % period)
    return {"ok": True, "code": out.strip(), "period": period, "remaining_sec": remaining}


def _build_bw_item_doc(payload: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    doc = dict(base or {})
    itype = int(payload.get("type") or doc.get("type") or 1)
    doc["type"] = itype
    doc["name"] = str(payload.get("name") or doc.get("name") or "").strip()
    doc["folderId"] = (payload.get("folder_id") or None) if "folder_id" in payload else doc.get("folderId")
    if "favorite" in payload:
        doc["favorite"] = bool(payload.get("favorite"))
    if "notes" in payload:
        doc["notes"] = str(payload.get("notes") or "") or None

    if itype == 1:
        login = dict(doc.get("login") or {})
        if "username" in payload:
            login["username"] = str(payload.get("username") or "")
        if "password" in payload:
            login["password"] = str(payload.get("password") or "")
        if "totp" in payload:
            login["totp"] = str(payload.get("totp") or "") or None
        if "uris" in payload:
            raw_uris = payload.get("uris")
            if isinstance(raw_uris, str):
                raw_uris = [u.strip() for u in raw_uris.splitlines() if u.strip()]
            login["uris"] = [{"match": None, "uri": str(u).strip()} for u in (raw_uris or []) if str(u).strip()]
        doc["login"] = login
    elif itype == 2:
        doc["secureNote"] = {"type": 0}
    elif itype == 3:
        card = dict(doc.get("card") or {})
        for k in ("cardholderName", "brand", "number", "expMonth", "expYear", "code"):
            if k in payload:
                card[k] = str(payload.get(k) or "")
        doc["card"] = card
    elif itype == 4:
        ident = dict(doc.get("identity") or {})
        for k in ("firstName", "lastName", "email", "phone", "company", "username"):
            if k in payload:
                ident[k] = str(payload.get(k) or "")
        doc["identity"] = ident
    return doc


def create_item(payload: dict[str, Any]) -> dict[str, Any]:
    key = _get_session_key()
    if not key:
        return {"ok": False, "locked": True, "error": "密码库已锁定"}
    if not str(payload.get("name") or "").strip():
        return {"ok": False, "error": "请填写条目名称"}
    doc = _build_bw_item_doc(payload)
    encoded = base64.b64encode(json.dumps(doc, ensure_ascii=False).encode("utf-8")).decode("ascii")
    rc, out, err = _run_bw(["create", "item"], session_key=key, stdin_text=encoded, timeout=20.0)
    if rc != 0:
        return {"ok": False, "error": (err or out or "创建条目失败").strip()[:200]}
    with _LOCK:
        _clear_mem_cache()
    created = {}
    try:
        created = json.loads(out)
    except Exception:
        pass
    return {"ok": True, "id": created.get("id") or "", "message": f"已保存条目「{doc['name']}」并同步到 Bitwarden"}


def edit_item(item_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    key = _get_session_key()
    if not key:
        return {"ok": False, "locked": True, "error": "密码库已锁定"}
    if not item_id:
        return {"ok": False, "error": "缺少条目 ID"}
    rc0, out0, err0 = _run_bw(["get", "item", item_id], session_key=key, timeout=12.0)
    if rc0 != 0 or not out0.strip():
        return {"ok": False, "error": (err0 or out0 or "未找到目标条目").strip()[:180]}
    base = json.loads(out0)
    doc = _build_bw_item_doc(payload, base=base)
    encoded = base64.b64encode(json.dumps(doc, ensure_ascii=False).encode("utf-8")).decode("ascii")
    rc, out, err = _run_bw(["edit", "item", item_id], session_key=key, stdin_text=encoded, timeout=20.0)
    if rc != 0:
        return {"ok": False, "error": (err or out or "更新条目失败").strip()[:200]}
    with _LOCK:
        _clear_mem_cache()
    return {"ok": True, "id": item_id, "message": f"已更新条目「{doc.get('name', '')}」"}


def delete_item(item_id: str, permanent: bool = False) -> dict[str, Any]:
    key = _get_session_key()
    if not key:
        return {"ok": False, "locked": True, "error": "密码库已锁定"}
    args = ["delete", "item", item_id]
    if permanent:
        args.append("--permanent")
    rc, out, err = _run_bw(args, session_key=key, timeout=15.0)
    if rc != 0:
        return {"ok": False, "error": (err or out or "删除失败").strip()[:180]}
    with _LOCK:
        _clear_mem_cache()
    return {"ok": True, "message": "已永久删除" if permanent else "已移入回收站（可恢复）"}


def restore_item(item_id: str) -> dict[str, Any]:
    key = _get_session_key()
    if not key:
        return {"ok": False, "locked": True, "error": "密码库已锁定"}
    rc, out, err = _run_bw(["restore", "item", item_id], session_key=key, timeout=15.0)
    if rc != 0:
        return {"ok": False, "error": (err or out or "恢复失败").strip()[:180]}
    with _LOCK:
        _clear_mem_cache()
    return {"ok": True, "message": "已从回收站恢复"}


def create_folder(name: str) -> dict[str, Any]:
    key = _get_session_key()
    if not key:
        return {"ok": False, "locked": True, "error": "密码库已锁定"}
    clean = str(name or "").strip()
    if not clean:
        return {"ok": False, "error": "请输入文件夹名称"}
    encoded = base64.b64encode(json.dumps({"name": clean}, ensure_ascii=False).encode("utf-8")).decode("ascii")
    rc, out, err = _run_bw(["create", "folder"], session_key=key, stdin_text=encoded, timeout=15.0)
    if rc != 0:
        return {"ok": False, "error": (err or out or "创建文件夹失败").strip()[:180]}
    with _LOCK:
        _clear_mem_cache()
    return {"ok": True, "message": f"已创建文件夹「{clean}」"}


def generate_password(options: dict[str, Any]) -> dict[str, Any]:
    mode = str(options.get("mode") or "password")
    args = ["generate"]
    if mode == "passphrase":
        words = max(3, min(int(options.get("words") or 4), 10))
        sep = str(options.get("separator") or "-")[:2] or "-"
        args.extend(["--passphrase", "--words", str(words), "--separator", sep])
        if options.get("capitalize", True):
            args.append("--capitalize")
        if options.get("include_number", True):
            args.append("--includeNumber")
    else:
        length = max(8, min(int(options.get("length") or 18), 64))
        args.extend(["--length", str(length)])
        upper = bool(options.get("uppercase", True))
        lower = bool(options.get("lowercase", True))
        number = bool(options.get("number", True))
        special = bool(options.get("special", True))
        if not any((upper, lower, number, special)):
            lower = number = True
        if upper:
            args.append("--uppercase")
        if lower:
            args.append("--lowercase")
        if number:
            args.append("--number")
        if special:
            args.append("--special")
    rc, out, err = _run_bw(args, timeout=10.0)
    if rc != 0 or not out.strip():
        return {"ok": False, "error": (err or out or "生成密码失败").strip()[:160]}
    return {"ok": True, "value": out.strip()}


def import_passwords(fmt: str, content: str) -> dict[str, Any]:
    key = _get_session_key()
    if not key:
        return {"ok": False, "locked": True, "error": "请先解锁密码库再导入"}
    clean_fmt = str(fmt or "").strip().lower()
    if clean_fmt not in ALLOWED_IMPORT_FORMATS:
        return {"ok": False, "error": f"不支持的导入格式: {clean_fmt}"}
    if not content or not content.strip():
        return {"ok": False, "error": "导入内容为空，请选择从 Apple 密码 / Chrome / 夸克导出的文件"}

    ext = ".json" if "json" in clean_fmt else ".csv"
    with tempfile.TemporaryDirectory(prefix="bw_imp_") as tmpdir:
        tmp_path = pathlib.Path(tmpdir) / f"import{ext}"
        fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
            rc, out, err = _run_bw(["import", clean_fmt, str(tmp_path)], session_key=key, timeout=45.0)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
    if rc != 0:
        return {"ok": False, "error": (err or out or "导入失败，请核对文件格式是否匹配").strip()[:220]}
    _run_bw(["sync"], session_key=key, timeout=20.0)
    with _LOCK:
        _clear_mem_cache()
    return {"ok": True, "message": f"已成功导入 {ALLOWED_IMPORT_FORMATS[clean_fmt]} 并完成云端同步（临时文件已粉碎清除）"}


def open_platform_sync_target(target: str) -> dict[str, Any]:
    """Strictly allowlisted launchers for Apple Passwords / Chrome / Quark / Bitwarden setup."""
    t = str(target or "").strip()
    cmds: dict[str, tuple[list[str], str]] = {
        "apple_autofill_settings": (
            ["open", "x-apple.systempreferences:com.apple.Passwords-Settings.extension"],
            "已打开 macOS 系统「自动填充与密码」设置，请打开 Bitwarden 开关",
        ),
        "apple_passwords_app": (
            ["open", "-a", "Passwords"],
            "已打开 Apple 密码 App（菜单栏「文件 → 导出密码」可导出 CSV 迁入 Bitwarden）",
        ),
        "chrome_passwords": (
            ["open", "-a", "Google Chrome", "chrome://password-manager/settings"],
            "已在 Chrome 打开密码管理器设置（可导出 CSV 或关闭 Chrome 自带保存弹窗）",
        ),
        "chrome_bw_ext": (
            ["open", "-a", "Google Chrome", f"chrome://extensions/?id={BW_EXT_ID}"],
            "已在 Chrome 打开 Bitwarden 扩展管理页",
        ),
        "quark_app": (
            ["open", "-a", "Quark"],
            "已唤醒夸克浏览器（右上角 Bitwarden 扩展图标可直接接管自动填充）",
        ),
        "safari_app": (
            ["open", "-a", "Safari"],
            "已打开 Safari（在「设置 → 扩展」勾选 Bitwarden 即可直接自动填充）",
        ),
        "bitwarden_app": (
            ["open", "-a", "Bitwarden"],
            "已打开 Bitwarden 桌面客户端",
        ),
        "bw_security_apikey": (
            ["open", "https://vault.bitwarden.com/#/settings/security/security-keys"],
            "已打开 Bitwarden 网页端安全设置页（点击「查看 API 密钥」即可获取 client_id / client_secret）",
        ),
        "bw_terminal_login": (
            [
                "osascript",
                "-e",
                'tell application "Terminal" to do script "bw logout; bw login"',
                "-e",
                'tell application "Terminal" to activate',
            ],
            "已在系统终端启动官方 bw login 交互登录，完成后回到中控台直接用主密码解锁即可",
        ),
    }
    spec = cmds.get(t)
    if not spec:
        return {"ok": False, "error": f"不支持的联动目标: {t}"}
    cmd, msg = spec
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"ok": True, "message": msg}
    except OSError as exc:
        return {"ok": False, "error": f"启动失败: {exc}"}
