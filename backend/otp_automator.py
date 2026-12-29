#!/usr/bin/env python3
"""Full MessAuto replacement engine for Fleet Cockpit.

Watches macOS Messages (~/Library/Messages/chat.db) and Apple Mail
(~/Library/Mail/V*/MailData/Envelope Index) with zero LLM tokens, extracts
verification codes using MessAuto-compatible keywords + regex, copies/pastes
automatically, tracks recent codes, and safely manages legacy MessAuto.app
conflict detection & one-click takeover/rollback.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import threading
import time
import tomllib
import uuid
from contextlib import contextmanager
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "state"
STATE_FILE = STATE_DIR / "otp_automator.json"
LOCK_FILE = STATE_DIR / "otp_automator.lock"

LEGACY_APP = pathlib.Path("/Applications/MessAuto.app")
LEGACY_CONFIG = pathlib.Path.home() / "Library/Application Support/messauto/config.toml"
LEGACY_PLIST = pathlib.Path.home() / "Library/LaunchAgents/Messauto.plist"
LEGACY_PLIST_DISABLED = pathlib.Path.home() / "Library/LaunchAgents/Messauto.plist.disabled-by-cockpit"
MESSAGES_DB = pathlib.Path.home() / "Library/Messages/chat.db"
MAIL_ROOT = pathlib.Path.home() / "Library/Mail"

DEFAULT_KEYWORDS = [
    "验证码",
    "动态密码",
    "验证",
    "代码",
    "verification code",
    "captcha code",
    "verification",
    "captcha",
    "code",
    "인증",
]
DEFAULT_REGEX = r"(?=[a-zA-Z0-9-]*[0-9])[a-zA-Z0-9-]{4,8}"
APPLE_EPOCH_OFFSET = 978307200  # 2001-01-01T00:00:00Z


@contextmanager
def _file_lock():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOCK_FILE, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def _load_legacy_toml() -> dict[str, Any]:
    if not LEGACY_CONFIG.exists():
        return {}
    try:
        return tomllib.loads(LEGACY_CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _default_config() -> dict[str, Any]:
    legacy = _load_legacy_toml()
    kws = legacy.get("verification_keywords")
    if not isinstance(kws, list) or not kws:
        kws = list(DEFAULT_KEYWORDS)
    regex = str(legacy.get("verification_regex") or DEFAULT_REGEX)
    return {
        "enabled": True,
        "listen_message": bool(legacy.get("listen_message", True)),
        "listen_email": bool(legacy.get("listen_email", True)),
        "auto_copy": True,
        "auto_paste": bool(legacy.get("auto_paste", True)),
        "auto_enter": bool(legacy.get("auto_enter", False)),
        "direct_input": bool(legacy.get("direct_input", False)),
        "restore_clipboard": False,
        "floating_window": bool(legacy.get("floating_window", True)),
        "verification_keywords": [str(k).strip() for k in kws if str(k).strip()],
        "verification_regex": regex,
        "poll_interval_sec": 1.0,
        "imported_from_legacy": bool(legacy),
    }


def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "config": _default_config(),
        "history": [],
        "stats": {
            "captured_total": 0,
            "captured_today": 0,
            "stats_day": dt.date.today().isoformat(),
            "last_capture_at": "",
        },
        "updated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def _read_state_unlocked() -> dict[str, Any]:
    if not STATE_FILE.exists():
        st = _default_state()
        _write_state_unlocked(st)
        return st
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _default_state()
        cfg = _default_config()
        cfg.update(data.get("config") or {})
        data["config"] = cfg
        data.setdefault("history", [])
        data.setdefault("stats", _default_state()["stats"])
        return data
    except Exception:
        return _default_state()


def _write_state_unlocked(data: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def _find_mail_envelope_db() -> pathlib.Path | None:
    if not MAIL_ROOT.exists():
        return None
    candidates = sorted(MAIL_ROOT.glob("V*/MailData/Envelope Index"), reverse=True)
    for p in candidates:
        if p.exists():
            return p
    return None


def _decode_attributed_body(blob: bytes | None) -> str:
    if not blob:
        return ""
    try:
        # macOS Messages NSAttributedString streamtyped payload stores UTF-8 string
        # after b"NSString" marker + length byte(s). Fallback to UTF-8 text extraction.
        idx = blob.find(b"NSString")
        if idx != -1:
            tail = blob[idx + 8 :]
            plus = tail.find(b"+")
            if plus != -1 and plus < 24:
                chunk = tail[plus + 2 :]
                end = chunk.find(b"\x86\x84")
                if end > 0:
                    decoded = chunk[:end].decode("utf-8", errors="ignore").strip()
                    if decoded:
                        return decoded
        text = blob.decode("utf-8", errors="ignore")
        runs = re.findall(r"[\u4e00-\u9fffA-Za-z0-9\s【】\[\]():：，。,.!?！？\-]{6,}", text)
        for r in runs:
            s = r.strip()
            if s and not s.startswith(("NSString", "NSMutable", "NSObject", "streamtyped", "NSDictionary", "NSNumber")):
                return s
    except Exception:
        pass
    return ""


def _mask_sender(sender: str) -> str:
    s = (sender or "").strip()
    if not s:
        return "未知发件人"
    if "@" in s:
        name, _, dom = s.partition("@")
        if len(name) > 3:
            return f"{name[:2]}***@{dom}"
        return s
    digits = re.sub(r"\D", "", s)
    if len(digits) >= 7:
        return f"{s[:3]}****{s[-4:]}"
    return s[:28]


def _extract_brand(text: str, sender: str) -> str:
    m = re.search(r"[【\[]([^【\[\]】]{1,18})[】\]]", text or "")
    if m:
        return m.group(1).strip()
    return _mask_sender(sender)


def extract_verification_code(
    text: str,
    keywords: list[str] | None = None,
    regex_pattern: str | None = None,
) -> dict[str, Any]:
    """Extract OTP code from SMS/email text using MessAuto-compatible rules."""
    raw = (text or "").strip()
    if not raw:
        return {"matched": False, "code": "", "keyword": ""}
    kws = keywords if keywords is not None else DEFAULT_KEYWORDS
    low = raw.lower()
    matched_kw = ""
    for kw in kws:
        k = str(kw or "").strip()
        if k and k.lower() in low:
            matched_kw = k
            break
    if not matched_kw:
        return {"matched": False, "code": "", "keyword": ""}

    pattern = (regex_pattern or DEFAULT_REGEX).strip()
    try:
        compiled = re.compile(pattern)
    except re.error:
        compiled = re.compile(DEFAULT_REGEX)

    # Avoid matching URLs or email addresses
    cleaned = re.sub(r"https?://\S+", " ", raw)
    cleaned = re.sub(r"\b\d{4}[-/年]\d{1,2}[-/月]\d{1,2}\b", " ", cleaned)
    cleaned = re.sub(r"\b1[3-9]\d{9}\b", " ", cleaned)

    candidates: list[str] = []
    for m in compiled.finditer(cleaned):
        token = m.group(0).strip("-")
        if not token or len(token) < 4 or len(token) > 10:
            continue
        if re.fullmatch(r"20[2-3]\d", token):
            continue
        candidates.append(token)

    if not candidates:
        return {"matched": False, "code": "", "keyword": matched_kw}

    # Prefer pure 6-digit, then pure 4-8 digit, then first regex match
    best = candidates[0]
    for c in candidates:
        if re.fullmatch(r"\d{6}", c):
            best = c
            break
    else:
        for c in candidates:
            if re.fullmatch(r"\d{4,8}", c):
                best = c
                break

    return {"matched": True, "code": best, "keyword": matched_kw, "candidates": candidates[:5]}


def _apple_date_to_iso(raw_val: Any) -> str:
    try:
        v = float(raw_val or 0)
        if v <= 0:
            return dt.datetime.now().astimezone().isoformat(timespec="seconds")
        # Messages stores nanoseconds since 2001-01-01 on modern macOS
        if v > 1e14:
            ts = (v / 1e9) + APPLE_EPOCH_OFFSET
        elif v > 1e11:
            ts = (v / 1e3) + APPLE_EPOCH_OFFSET
        elif v < 1.2e9:
            ts = v + APPLE_EPOCH_OFFSET
        else:
            ts = v
        return dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")
    except Exception:
        return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def check_permissions() -> dict[str, Any]:
    msg_ok, msg_err = False, ""
    try:
        conn = sqlite3.connect(f"file:{MESSAGES_DB}?mode=ro", uri=True, timeout=0.8)
        conn.execute("SELECT MAX(ROWID) FROM message").fetchone()
        conn.close()
        msg_ok = True
    except Exception as exc:
        msg_err = str(exc)[:120]

    mail_db = _find_mail_envelope_db()
    mail_ok, mail_err = False, ""
    if mail_db is None:
        mail_err = "未检测到 Apple Mail 数据库"
    else:
        try:
            conn = sqlite3.connect(f"file:{mail_db}?mode=ro", uri=True, timeout=0.8)
            conn.execute("SELECT MAX(ROWID) FROM messages").fetchone()
            conn.close()
            mail_ok = True
        except Exception as exc:
            mail_err = str(exc)[:120]

    return {
        "messages_readable": msg_ok,
        "messages_error": msg_err,
        "mail_readable": mail_ok,
        "mail_error": mail_err,
        "mail_db": str(mail_db) if mail_db else "",
    }


def check_legacy_messauto() -> dict[str, Any]:
    pids: list[int] = []
    try:
        res = subprocess.run(
            ["pgrep", "-f", "/Applications/MessAuto.app/Contents/MacOS/messauto"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        for line in (res.stdout or "").splitlines():
            line = line.strip()
            if line.isdigit():
                pids.append(int(line))
    except Exception:
        pass
    plist_active = LEGACY_PLIST.exists()
    plist_disabled = LEGACY_PLIST_DISABLED.exists()
    installed = LEGACY_APP.exists()
    running = bool(pids)
    return {
        "installed": installed,
        "running": running,
        "pids": pids,
        "launch_agent_active": plist_active,
        "launch_agent_disabled": plist_disabled,
        "conflict": running or plist_active,
    }


def _pbget() -> str:
    try:
        r = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=1.5, check=False)
        return r.stdout if r.returncode == 0 else ""
    except Exception:
        return ""


def _pbset(text: str) -> bool:
    try:
        r = subprocess.run(["pbcopy"], input=text, text=True, capture_output=True, timeout=1.5, check=False)
        return r.returncode == 0
    except Exception:
        return False


def _notify_macos(title: str, subtitle: str, body: str) -> None:
    def _esc(s: str) -> str:
        return (s or "").replace("\\", "\\\\").replace('"', '\\"')

    script = f'display notification "{_esc(body)}" with title "{_esc(title)}" subtitle "{_esc(subtitle)}"'
    try:
        subprocess.run(["osascript", "-e", script], capture_output=True, timeout=2.5, check=False)
    except Exception:
        pass


def _perform_paste_or_type(code: str, *, direct_input: bool, auto_paste: bool, auto_enter: bool, restore_clipboard: bool) -> dict[str, Any]:
    copied = False
    pasted = False
    prev_clip = _pbget() if (restore_clipboard and not direct_input) else None

    if direct_input:
        safe = code.replace("\\", "\\\\").replace('"', '\\"')
        script = f'tell application "System Events" to keystroke "{safe}"'
        if auto_enter:
            script += '\ntell application "System Events" to key code 36'
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=3, check=False)
        pasted = r.returncode == 0
        return {"copied": False, "pasted": pasted, "method": "direct_input", "error": (r.stderr or "").strip()[:120] if not pasted else ""}

    copied = _pbset(code)
    err = ""
    if auto_paste and copied:
        script = 'tell application "System Events" to keystroke "v" using command down'
        if auto_enter:
            script += '\ndelay 0.08\ntell application "System Events" to key code 36'
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=3, check=False)
        pasted = r.returncode == 0
        if not pasted:
            err = (r.stderr or "").strip()[:120]
        if restore_clipboard and prev_clip is not None:
            def _restore():
                time.sleep(0.6)
                _pbset(prev_clip)
            threading.Thread(target=_restore, daemon=True).start()
    return {"copied": copied, "pasted": pasted, "method": "clipboard_paste" if auto_paste else "clipboard", "error": err}


class OtpAutomator:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last_msg_rowid: int = 0
        self._last_mail_rowid: int = 0
        self._last_msg_mtime: float = 0.0
        self._last_mail_mtime: float = 0.0
        self._running = False
        self._last_scan_at = ""
        self._last_error = ""

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._seed_cursors()
            self._stop.clear()
            self._running = True
            self._thread = threading.Thread(target=self._loop, name="otp-automator", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._running = False

    def _seed_cursors(self) -> None:
        try:
            conn = sqlite3.connect(f"file:{MESSAGES_DB}?mode=ro", uri=True, timeout=0.8)
            row = conn.execute("SELECT COALESCE(MAX(ROWID), 0) FROM message").fetchone()
            self._last_msg_rowid = int(row[0] or 0) if row else 0
            conn.close()
        except Exception:
            self._last_msg_rowid = 0

        mail_db = _find_mail_envelope_db()
        if mail_db:
            try:
                conn = sqlite3.connect(f"file:{mail_db}?mode=ro", uri=True, timeout=0.8)
                row = conn.execute("SELECT COALESCE(MAX(ROWID), 0) FROM messages").fetchone()
                self._last_mail_rowid = int(row[0] or 0) if row else 0
                conn.close()
            except Exception:
                self._last_mail_rowid = 0

    def _loop(self) -> None:
        while not self._stop.is_set():
            interval = 1.0
            try:
                with _file_lock():
                    st = _read_state_unlocked()
                cfg = st.get("config") or {}
                interval = max(0.5, min(5.0, float(cfg.get("poll_interval_sec") or 1.0)))
                if cfg.get("enabled"):
                    # Do not double-paste if legacy MessAuto is still running!
                    legacy = check_legacy_messauto()
                    allow_act = not legacy.get("running")
                    self._poll_once(cfg, trigger_actions=allow_act)
            except Exception as exc:
                self._last_error = str(exc)[:160]
            self._stop.wait(interval)

    def _poll_once(self, cfg: dict[str, Any], *, trigger_actions: bool) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        self._last_scan_at = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        if cfg.get("listen_message") and MESSAGES_DB.exists():
            try:
                mt = MESSAGES_DB.stat().st_mtime
                wal = MESSAGES_DB.with_name("chat.db-wal")
                if wal.exists():
                    mt = max(mt, wal.stat().st_mtime)
                if mt != self._last_msg_mtime or not trigger_actions:
                    self._last_msg_mtime = mt
                    found.extend(self._scan_messages(cfg, trigger_actions=trigger_actions))
            except Exception as exc:
                self._last_error = f"短信监听: {str(exc)[:100]}"

        if cfg.get("listen_email"):
            mail_db = _find_mail_envelope_db()
            if mail_db and mail_db.exists():
                try:
                    mt = mail_db.stat().st_mtime
                    wal = mail_db.with_name("Envelope Index-wal")
                    if wal.exists():
                        mt = max(mt, wal.stat().st_mtime)
                    if mt != self._last_mail_mtime or not trigger_actions:
                        self._last_mail_mtime = mt
                        found.extend(self._scan_mail(mail_db, cfg, trigger_actions=trigger_actions))
                except Exception as exc:
                    self._last_error = f"邮件监听: {str(exc)[:100]}"
        return found

    def _scan_messages(self, cfg: dict[str, Any], *, trigger_actions: bool, backfill_limit: int = 0) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        conn = sqlite3.connect(f"file:{MESSAGES_DB}?mode=ro", uri=True, timeout=0.8)
        try:
            if backfill_limit > 0:
                rows = conn.execute(
                    """
                    SELECT m.ROWID, m.text, m.attributedBody, m.date, COALESCE(h.id, '')
                    FROM message m
                    LEFT JOIN handle h ON m.handle_id = h.ROWID
                    WHERE m.is_from_me = 0
                    ORDER BY m.ROWID DESC
                    LIMIT ?
                    """,
                    (backfill_limit,),
                ).fetchall()
                rows.reverse()
            else:
                rows = conn.execute(
                    """
                    SELECT m.ROWID, m.text, m.attributedBody, m.date, COALESCE(h.id, '')
                    FROM message m
                    LEFT JOIN handle h ON m.handle_id = h.ROWID
                    WHERE m.ROWID > ? AND m.is_from_me = 0
                    ORDER BY m.ROWID ASC
                    LIMIT 20
                    """,
                    (self._last_msg_rowid,),
                ).fetchall()
            for rowid, text, body_blob, msg_date, sender in rows:
                if rowid > self._last_msg_rowid:
                    self._last_msg_rowid = int(rowid)
                content = (text or "").strip() or _decode_attributed_body(body_blob)
                if not content:
                    continue
                ext = extract_verification_code(
                    content,
                    keywords=cfg.get("verification_keywords"),
                    regex_pattern=cfg.get("verification_regex"),
                )
                if not ext.get("matched"):
                    continue
                entry = self._record_entry(
                    source="message",
                    source_label="短信",
                    code=ext["code"],
                    brand=_extract_brand(content, sender),
                    sender=_mask_sender(sender),
                    keyword=ext["keyword"],
                    snippet=content[:68],
                    received_at=_apple_date_to_iso(msg_date),
                    unique_key=f"msg:{rowid}",
                    cfg=cfg,
                    trigger_actions=trigger_actions,
                )
                if entry:
                    results.append(entry)
        finally:
            conn.close()
        return results

    def _scan_mail(self, mail_db: pathlib.Path, cfg: dict[str, Any], *, trigger_actions: bool, backfill_limit: int = 0) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        conn = sqlite3.connect(f"file:{mail_db}?mode=ro", uri=True, timeout=0.8)
        try:
            if backfill_limit > 0:
                rows = conn.execute(
                    """
                    SELECT m.ROWID, COALESCE(s.subject, ''), COALESCE(a.address, ''), m.date_received
                    FROM messages m
                    LEFT JOIN subjects s ON m.subject = s.ROWID
                    LEFT JOIN addresses a ON m.sender = a.ROWID
                    WHERE COALESCE(m.deleted, 0) = 0
                    ORDER BY m.ROWID DESC
                    LIMIT ?
                    """,
                    (backfill_limit,),
                ).fetchall()
                rows.reverse()
            else:
                rows = conn.execute(
                    """
                    SELECT m.ROWID, COALESCE(s.subject, ''), COALESCE(a.address, ''), m.date_received
                    FROM messages m
                    LEFT JOIN subjects s ON m.subject = s.ROWID
                    LEFT JOIN addresses a ON m.sender = a.ROWID
                    WHERE m.ROWID > ? AND COALESCE(m.deleted, 0) = 0
                    ORDER BY m.ROWID ASC
                    LIMIT 20
                    """,
                    (self._last_mail_rowid,),
                ).fetchall()
            for rowid, subject, sender, recv_ts in rows:
                if rowid > self._last_mail_rowid:
                    self._last_mail_rowid = int(rowid)
                text = (subject or "").strip()
                if not text:
                    continue
                ext = extract_verification_code(
                    text,
                    keywords=cfg.get("verification_keywords"),
                    regex_pattern=cfg.get("verification_regex"),
                )
                if not ext.get("matched"):
                    continue
                ts_iso = (
                    dt.datetime.fromtimestamp(float(recv_ts)).astimezone().isoformat(timespec="seconds")
                    if recv_ts
                    else dt.datetime.now().astimezone().isoformat(timespec="seconds")
                )
                entry = self._record_entry(
                    source="email",
                    source_label="邮件",
                    code=ext["code"],
                    brand=_extract_brand(text, sender),
                    sender=_mask_sender(sender),
                    keyword=ext["keyword"],
                    snippet=text[:68],
                    received_at=ts_iso,
                    unique_key=f"mail:{rowid}",
                    cfg=cfg,
                    trigger_actions=trigger_actions,
                )
                if entry:
                    results.append(entry)
        finally:
            conn.close()
        return results

    def _record_entry(
        self,
        *,
        source: str,
        source_label: str,
        code: str,
        brand: str,
        sender: str,
        keyword: str,
        snippet: str,
        received_at: str,
        unique_key: str,
        cfg: dict[str, Any],
        trigger_actions: bool,
    ) -> dict[str, Any] | None:
        with _file_lock():
            st = _read_state_unlocked()
            history = list(st.get("history") or [])
            if any(x.get("unique_key") == unique_key for x in history):
                return None
            action_res: dict[str, Any] = {"copied": False, "pasted": False, "method": "history_only"}
            if trigger_actions and cfg.get("enabled"):
                action_res = _perform_paste_or_type(
                    code,
                    direct_input=bool(cfg.get("direct_input")),
                    auto_paste=bool(cfg.get("auto_paste")),
                    auto_enter=bool(cfg.get("auto_enter")),
                    restore_clipboard=bool(cfg.get("restore_clipboard")),
                )
                if cfg.get("floating_window"):
                    _notify_macos("验证码已接管", f"{source_label} · {brand}", f"验证码 {code} 已自动处理")
            entry = {
                "id": f"otp-{uuid.uuid4().hex[:8]}",
                "unique_key": unique_key,
                "source": source,
                "source_label": source_label,
                "code": code,
                "brand": brand,
                "sender": sender,
                "keyword": keyword,
                "snippet": snippet,
                "received_at": received_at,
                "captured_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                "action": action_res,
            }
            history.insert(0, entry)
            st["history"] = history[:40]
            stats = st.get("stats") or {}
            today = dt.date.today().isoformat()
            if stats.get("stats_day") != today:
                stats["stats_day"] = today
                stats["captured_today"] = 0
            if trigger_actions:
                stats["captured_total"] = int(stats.get("captured_total") or 0) + 1
                stats["captured_today"] = int(stats.get("captured_today") or 0) + 1
                stats["last_capture_at"] = entry["captured_at"]
            st["stats"] = stats
            _write_state_unlocked(st)
            return entry

    def scan_recent_backfill(self) -> dict[str, Any]:
        with _file_lock():
            st = _read_state_unlocked()
        cfg = st.get("config") or {}
        added: list[dict[str, Any]] = []
        if cfg.get("listen_message") and MESSAGES_DB.exists():
            try:
                added.extend(self._scan_messages(cfg, trigger_actions=False, backfill_limit=40))
            except Exception as exc:
                self._last_error = f"短信回扫: {str(exc)[:100]}"
        if cfg.get("listen_email"):
            mail_db = _find_mail_envelope_db()
            if mail_db and mail_db.exists():
                try:
                    added.extend(self._scan_mail(mail_db, cfg, trigger_actions=False, backfill_limit=40))
                except Exception as exc:
                    self._last_error = f"邮件回扫: {str(exc)[:100]}"
        self._last_scan_at = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        return {"ok": True, "added_count": len(added), "status": self.get_status()}

    def get_status(self) -> dict[str, Any]:
        with _file_lock():
            st = _read_state_unlocked()
        legacy = check_legacy_messauto()
        perms = check_permissions()
        history = st.get("history") or []
        latest = history[0] if history else None
        cfg = st.get("config") or {}
        active_guard = bool(cfg.get("enabled")) and self._running and not legacy.get("running")
        return {
            "ok": True,
            "running": self._running,
            "active_guard": active_guard,
            "paused_for_legacy_conflict": bool(cfg.get("enabled")) and bool(legacy.get("running")),
            "last_scan_at": self._last_scan_at,
            "last_error": self._last_error,
            "config": cfg,
            "permissions": perms,
            "legacy": legacy,
            "stats": st.get("stats") or {},
            "latest": latest,
            "history": history[:25],
        }

    def get_brief(self) -> dict[str, Any]:
        with _file_lock():
            st = _read_state_unlocked()
        legacy = check_legacy_messauto()
        cfg = st.get("config") or {}
        history = st.get("history") or []
        latest = history[0] if history else None
        return {
            "enabled": bool(cfg.get("enabled")),
            "running": self._running,
            "auto_paste": bool(cfg.get("auto_paste")),
            "auto_enter": bool(cfg.get("auto_enter")),
            "listen_message": bool(cfg.get("listen_message")),
            "listen_email": bool(cfg.get("listen_email")),
            "legacy_running": bool(legacy.get("running")),
            "legacy_conflict": bool(legacy.get("conflict")),
            "latest": {
                "id": latest.get("id"),
                "code": latest.get("code"),
                "brand": latest.get("brand"),
                "source_label": latest.get("source_label"),
                "received_at": latest.get("received_at"),
            } if latest else None,
            "captured_today": int((st.get("stats") or {}).get("captured_today") or 0),
        }

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        with _file_lock():
            st = _read_state_unlocked()
            cfg = dict(st.get("config") or _default_config())
            for key in (
                "enabled",
                "listen_message",
                "listen_email",
                "auto_copy",
                "auto_paste",
                "auto_enter",
                "direct_input",
                "restore_clipboard",
                "floating_window",
            ):
                if key in patch:
                    cfg[key] = bool(patch[key])
            if "verification_keywords" in patch:
                raw_kws = patch["verification_keywords"]
                if isinstance(raw_kws, str):
                    kws = [x.strip() for x in re.split(r"[,，\n]+", raw_kws) if x.strip()]
                elif isinstance(raw_kws, list):
                    kws = [str(x).strip() for x in raw_kws if str(x).strip()]
                else:
                    kws = cfg["verification_keywords"]
                if kws:
                    cfg["verification_keywords"] = kws[:40]
            if "verification_regex" in patch:
                rx = str(patch["verification_regex"] or "").strip()
                if rx:
                    try:
                        re.compile(rx)
                        cfg["verification_regex"] = rx
                    except re.error as exc:
                        return {"ok": False, "error": f"正则表达式语法错误: {exc}"}
            st["config"] = cfg
            _write_state_unlocked(st)
        return {"ok": True, "status": self.get_status()}

    def copy_or_paste(self, code: str, *, paste: bool = False) -> dict[str, Any]:
        val = str(code or "").strip()
        if not val:
            return {"ok": False, "error": "缺少验证码"}
        with _file_lock():
            st = _read_state_unlocked()
        cfg = st.get("config") or {}
        res = _perform_paste_or_type(
            val,
            direct_input=bool(cfg.get("direct_input")) if paste else False,
            auto_paste=paste,
            auto_enter=bool(cfg.get("auto_enter")) if paste else False,
            restore_clipboard=bool(cfg.get("restore_clipboard")) if paste else False,
        )
        return {"ok": bool(res.get("copied") or res.get("pasted")), "code": val, "result": res}

    def test_extract(self, sample_text: str, *, copy_if_matched: bool = False) -> dict[str, Any]:
        with _file_lock():
            st = _read_state_unlocked()
        cfg = st.get("config") or {}
        ext = extract_verification_code(
            sample_text,
            keywords=cfg.get("verification_keywords"),
            regex_pattern=cfg.get("verification_regex"),
        )
        copied = False
        if copy_if_matched and ext.get("matched") and ext.get("code"):
            copied = _pbset(ext["code"])
        return {"ok": True, "copied": copied, **ext}

    def clear_history(self) -> dict[str, Any]:
        with _file_lock():
            st = _read_state_unlocked()
            st["history"] = []
            _write_state_unlocked(st)
        return {"ok": True, "status": self.get_status()}

    def takeover_from_legacy(self) -> dict[str, Any]:
        """Safely stop legacy MessAuto & disable its LaunchAgent without deleting the .app."""
        uid = os.getuid()
        steps: list[str] = []
        if LEGACY_PLIST.exists():
            subprocess.run(
                ["launchctl", "bootout", f"gui/{uid}", str(LEGACY_PLIST)],
                capture_output=True,
                timeout=4,
                check=False,
            )
            try:
                LEGACY_PLIST.replace(LEGACY_PLIST_DISABLED)
                steps.append("已停用旧 MessAuto 开机自启配置（保留备份便于回退）")
            except Exception as exc:
                steps.append(f"停用自启失败: {exc}")
        subprocess.run(
            ["osascript", "-e", 'tell application "MessAuto" to quit'],
            capture_output=True,
            timeout=3,
            check=False,
        )
        time.sleep(0.4)
        subprocess.run(
            ["pkill", "-f", "/Applications/MessAuto.app/Contents/MacOS/messauto"],
            capture_output=True,
            timeout=2,
            check=False,
        )
        steps.append("已退出旧 MessAuto 进程（原 App 保留在 /Applications）")
        self.update_config({"enabled": True})
        self.start()
        steps.append("已由全设备中控台正式接管短信/邮件验证码监听")
        return {"ok": True, "steps": steps, "status": self.get_status()}

    def rollback_to_legacy(self) -> dict[str, Any]:
        """Disable Cockpit OTP watcher and restore legacy MessAuto."""
        uid = os.getuid()
        self.update_config({"enabled": False})
        if LEGACY_PLIST_DISABLED.exists() and not LEGACY_PLIST.exists():
            LEGACY_PLIST_DISABLED.replace(LEGACY_PLIST)
            subprocess.run(
                ["launchctl", "bootstrap", f"gui/{uid}", str(LEGACY_PLIST)],
                capture_output=True,
                timeout=4,
                check=False,
            )
        if LEGACY_APP.exists():
            subprocess.run(["open", "-a", str(LEGACY_APP)], capture_output=True, timeout=3, check=False)
        return {"ok": True, "status": self.get_status()}


CONTROLLER = OtpAutomator()
