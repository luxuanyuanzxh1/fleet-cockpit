"""Observe Hermes API attempts locally; never persist prompts, credentials or URLs."""
import atexit
import hashlib
import json
import os
import pathlib
import re
import stat
import tempfile
import time

STATE_DIR = pathlib.Path.home() / "Library/Application Support/DualMacAgents/hermes-route-observer"
MAX_AGE = 1800
_last_cleanup = 0.0
PROVIDERS = frozenset(("deepseek", "dashscope", "openai", "openai-codex", "anthropic", "google", "gemini", "openrouter", "minimax", "zhipu", "mimo", "kimi", "moonshot", "xai"))


def opaque(value):
    return hashlib.sha256(value.encode()).hexdigest()[:12]


def model(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_+.:/-]{0,119}", value):
        return None
    if "://" in value or value.lower().startswith(("sk-", "ghp_", "xox", "aiza")):
        return None
    return value


def state_dir_ready():
    STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = STATE_DIR.lstat()
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def announce():
    try:
        if not state_dir_ready():
            return
        marker = STATE_DIR / ("ready-" + str(os.getpid()))
        fd = os.open(str(marker), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
        os.close(fd)
        def cleanup():
            try:
                marker.unlink(missing_ok=True)
            except OSError:
                pass
        atexit.register(cleanup)
    except OSError:
        pass


def write_event(status, **event):
    global _last_cleanup
    try:
        session, request = event.get("session_id"), event.get("api_request_id")
        if not all(isinstance(x, str) and 0 < len(x) <= 512 for x in (session, request)):
            return
        now = time.time()
        start = event.get("started_at")
        if not isinstance(start, (int, float)) or isinstance(start, bool) or not now - MAX_AGE <= start <= now + 5:
            return
        provider = event.get("provider")
        provider = provider if isinstance(provider, str) and 0 < len(provider) <= 128 else ""
        provider_key = provider if provider in PROVIDERS else None
        base_url = event.get("base_url")
        if provider == "custom" and isinstance(base_url, str) and base_url.rstrip("/").lower() in ("https://qinglanapi.top", "https://qinglanapi.top/v1"):
            provider_key = "custom:qinglan"
        row = {"session": opaque(session), "request": opaque(session + "\0" + request),
               "status": status, "started_at": start, "updated_at": now, "pid": os.getpid(),
               "gateway_model": model(event.get("model")), "provider_key": provider_key,
               "provider_ref": opaque(provider) if provider and not provider_key else None}
        if status == "completed":
            row["served_model"] = model(event.get("response_model"))
        if not state_dir_ready():
            return
        if now - _last_cleanup >= 60:
            _last_cleanup = now
            for item in STATE_DIR.glob("*.json"):
                try:
                    if re.fullmatch(r"[0-9a-f]{12}\.json", item.name) and now - item.stat().st_mtime > MAX_AGE:
                        item.unlink()
                except OSError:
                    pass
        target = STATE_DIR / (row["request"] + ".json")
        fd, name = tempfile.mkstemp(prefix=".event-", dir=str(STATE_DIR))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(row, stream, ensure_ascii=True, separators=(",", ":"))
            os.replace(name, target)
        finally:
            if os.path.exists(name):
                os.unlink(name)
    except (OSError, ValueError, TypeError, OverflowError):
        return


def register(ctx):
    announce()
    ctx.register_hook("pre_api_request", lambda **kw: write_event("started", **kw))
    ctx.register_hook("post_api_request", lambda **kw: write_event("completed", **kw))
    ctx.register_hook("api_request_error", lambda **kw: write_event("failed", **kw))
