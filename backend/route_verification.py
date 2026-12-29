"""Passive route evidence for Fleet Cockpit. No inference, outbound calls or log writes."""
from __future__ import annotations

import datetime as dt
import gzip
import json
import re
import sqlite3
import sys
import threading
import time
import zlib
from collections import Counter
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

from model_gateway_runtime import data_directory


WINDOWS = {"today": 0, "24h": 1, "7d": 7, "30d": 30}
_SKIP = {"model_list", "api_detect", "provider_test", "list_models", "models", "quota", "health"}
_BACKGROUND = {
    "thread_title", "thread_description", "memory_consolidation", "compact", "compaction", "summary",
    "ambient_suggestions", "ambient_suggestion_safety", "composer_predictions", "guardian", "system",
    "auto_review", "title", "thread_summary", "memory", "agent_created_thread", "tool_search",
}
_SUB = {"collab_spawn", "subagent", "sub_agent"}
_PRIVATE = re.compile(
    r"(?i)(?:^|[/_.:-])(?:sk-|sk_|pk-|rk-|sess-|gh[pousr]_|github_pat_|AIza|xox[baprs]-|eyJ|"
    r"bearer|authorization|api[_-]?key|token|password|secret|oauth|auth[_-]|key-|PRIVATE|AKIA|"
    r"users/|home/|var/|private/|etc/|volumes/)|[a-f0-9]{20,}|[a-z0-9]{36,}|\d{10,}|"
    r"(?:\d{1,3}\.){3}\d{1,3}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
)
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:+/-]{0,138}(?:\[\d+[kKmM]\]|@\d+[kKmM])?")
_ENDPOINTS = frozenset(
    ("/v1/responses", "/v1/responses/compact", "/v1/messages", "/v1/chat/completions",
     "/backend-api/codex/responses", "/backend-api/codex/responses/compact", "/v1/embeddings",
     "/v1/images/generations", "/v1/audio/transcriptions", "/v1/completions")
)
# A separate outbound name is recorded as 'wire' by Magpie. Never treat 'sent_ms' as a model.
_VERSION = re.compile(r"(?:[-_@:](?:\d{4}-\d{2}-\d{2}|\d{8}|\d{3}|v\d+:\d+|latest|preview|exp))+$")
_VENDOR = re.compile(r"^(?:(?:global|us-gov|[a-z]{2,4})\.)?(?:anthropic|amazon|meta|mistral|cohere|"
                     r"ai21|deepseek|qwen|openai|google|moonshotai|moonshot|minimax|nvidia|writer|xai|zai)\.")
_LIMIT = 1024 * 1024
_RECENT = 100
_REMOTE = 60
_MAX_STEPS = 12
_MAX_GROUPS = 1400
_LOCK = threading.RLock()


def _name(value: Any) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value) or _PRIVATE.search(value) or value.lower() in {"unknown", "none", "null", "n/a", "undefined"}:
        return ""
    return "" if ".." in value or "//" in value else sys.intern(value)


def _num(value: Any, maximum: int = 2**31 - 1) -> int:
    return value if type(value) is int and 0 <= value <= maximum else 0


_FRACTION = re.compile(r"(?<=:\d\d)\.(\d{1,9})(?=Z$|[+-]\d{2}:\d{2}$)")


def _time(value: Any) -> float:
    if not isinstance(value, str) or len(value) > 45:
        return 0.0
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.timestamp() if stamp.tzinfo else 0.0
    except ValueError:
        # Go's RFC3339Nano trims trailing zeroes. Python 3.9 only accepts 3 or 6 fractional digits.
        fixed = _FRACTION.sub(lambda m: "." + m[1][:6].ljust(6, "0"), value)
        if fixed != value:
            try:
                stamp = dt.datetime.fromisoformat(fixed.replace("Z", "+00:00"))
                return stamp.timestamp() if stamp.tzinfo else 0.0
            except (OverflowError, ValueError, OSError):
                pass
    except (OverflowError, OSError):
        pass
    return 0.0


def _iso(stamp: float) -> str:
    return dt.datetime.fromtimestamp(stamp, dt.timezone.utc).isoformat(timespec="milliseconds")


@lru_cache(maxsize=2048)
def _bare(name: str) -> str:
    base = re.sub(r"(?:\[\d+[km]\]|@\d+[km])$", "", name.casefold().rsplit("/", 1)[-1])
    return re.sub(r"[-_.]", "", _VERSION.sub("", _VENDOR.sub("", base)))


@lru_cache(maxsize=4096)
def _compare(a: str, b: str) -> str:
    if not a or not b:
        return "unknown"
    if a == b:
        return "same"
    if a.startswith(("auto/", "group/")) or b.startswith(("auto/", "group/")):
        return "group"
    x, y = _bare(a), _bare(b)
    if x and x == y:
        return "variant"
    if x.startswith("grok") and re.sub(r"^(grok[0-9]+)build", r"\g<1>", y) == x:
        return "variant"
    # Some Gemini deployments report a one-letter build suffix.
    if x.startswith("gemini") and re.fullmatch(re.escape(re.sub(r"(?:low|medium|high)$", "", x)) + "[a-z]", y):
        return "variant"
    return "different"


def _scope(kind: str, source: str) -> str:
    if source in {"search", "probe", "log", "session", "import"} or kind in _SKIP or kind == "web_search":
        return "other"
    if kind in _SUB:
        return "subagent"
    if kind in _BACKGROUND:
        return "background"
    return "regular" if not kind or kind in {"voice_chat", "chat", "responses", "completion", "turn"} else "unspecified"


class Attempt(NamedTuple):
    stamp: float
    route: int | str
    agent: str
    provider: str
    requested: str
    routed: str
    wire: str
    served: str
    upstream: str
    status: int
    upstream_status: int
    reason: str
    handed: bool
    tries: int
    kind: str
    scope: str
    ms: int


def _failure(r: dict, code: int, upstream_status: int) -> str:
    if r.get("rejected"):
        return "rejected"
    if code == 499:
        return "cancelled"
    if 429 in (code, upstream_status):
        return "rate_limit"
    if code in (408, 504) or upstream_status in (408, 504):
        return "timeout"
    if code in (401, 403) or upstream_status in (401, 403):
        return "auth"
    if 400 <= code or 400 <= upstream_status:
        return "http"
    if r.get("err") or r.get("err_type") or r.get("error"):
        return "stream"
    if not 200 <= code < 300 or (upstream_status and not 200 <= upstream_status < 300):
        return "unconfirmed"
    return ""


def _parse(r: dict) -> Attempt:
    code = _num(r.get("status"), 599)
    status = _num(r.get("upstream_status"), 599)
    reason = _failure(r, code, status)
    handed = bool(r.get("handed_on"))
    kind, source = _name(r.get("kind")), _name(r.get("source"))
    scope = _scope(kind, source)
    if (r.get("source") and not source) or (r.get("kind") and not kind):
        scope = "other"
    rid = r.get("route_id")
    if type(rid) is not int or rid <= 0:
        rid = rid if isinstance(rid, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,72}", rid) else 0
    return Attempt(
        _time(r.get("t")), rid, _name(r.get("agent")) or "other", _name(r.get("provider")),
        _name(r.get("req")), _name(r.get("model")), _name(r.get("wire") or r.get("sent_model")),
        _name(r.get("served")) if not (reason or handed or scope == "other") else "",
        _name(r.get("upstream")) if not (reason or handed or scope == "other") else "",
        code, status, reason, handed, _num(r.get("tries"), 1000), kind, scope, _num(r.get("ms")),
    )


def public_log_fields(r: dict) -> dict:
    """Overlay the legacy request view. Drop free text, URLs, account labels and raw identifiers."""
    a = _parse(r)
    endpoint = r.get("ep")
    reason = a.reason
    error = (f"HTTP {a.status}" if a.status >= 400 else "响应异常") if reason and reason != "unconfirmed" else ""
    return {
        "host": "", "provider": a.provider, "model": a.routed, "requested_model": a.requested,
        "routed_model": a.routed, "sent_model": a.wire, "actual_model": a.served, "served_model": a.served,
        "upstream": a.upstream, "status": a.status, "upstream_status": a.upstream_status,
        "handed_on": a.handed, "error": error, "kind": a.kind, "source": _name(r.get("source")),
        "endpoint": endpoint if isinstance(endpoint, str) and endpoint in _ENDPOINTS else "",
        "time": _iso(a.stamp) if a.stamp > 0 else "", "scope": a.scope,
        "outcome": "handoff" if a.handed else "unknown" if reason == "unconfirmed" or a.scope == "other"
        else "failed" if reason else "completed",
    }


# Reuse only the normalized route fields. Do not cache source rows or payloads.
class Segment(NamedTuple):
    stamp: tuple
    rows: list[Attempt]
    problems: int
    offset: int
    clipped: bool


_SEGMENTS: dict[Path, Segment] = {}


def _read(path: Path, *, tail: bool = False) -> Segment:
    stat = path.stat()
    key = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, tail)
    cached = _SEGMENTS.get(path)
    if cached and key == cached.stamp:
        return cached
    packed = path.suffix == ".gz"
    cap = 2 * _LIMIT if tail else 160 * _LIMIT
    start = 0 if packed else max(0, stat.st_size - cap)
    extend = (cached is not None and not packed and cached.stamp[:2] == key[:2] and cached.stamp[4] == tail
              and stat.st_size > cached.stamp[2] and start == 0)
    rows = list(cached.rows) if cached and extend else []
    problems = cached.problems if cached and extend else 0
    offset = cached.offset if cached and extend else start
    clipped = start > 0
    with (gzip.open(path, "rb") if packed else path.open("rb")) as stream:
        if offset:
            stream.seek(offset)
            if not extend:
                stream.readline(_LIMIT)
        while stream.tell() < start + cap:
            before = stream.tell()
            raw = stream.readline(_LIMIT)
            if not raw:
                break
            if not raw.endswith(b"\n") and len(raw) >= _LIMIT:
                problems += 1
                while raw and not raw.endswith(b"\n") and stream.tell() < start + cap:
                    raw = stream.readline(_LIMIT)
                offset = stream.tell()
                continue
            offset = stream.tell()
            try:
                row = json.loads(raw)
                if not isinstance(row, dict):
                    raise ValueError
                a = _parse(row)
                if a.stamp <= 0:
                    raise ValueError
                rows.append(a)
            except (ValueError, UnicodeError, RecursionError, TypeError):
                if not raw.endswith(b"\n") and not packed:
                    offset = before
                    break
                problems += 1
        if stream.tell() >= start + cap and stream.read(1):
            clipped = True
    result = Segment(key, rows, problems, offset, clipped)
    _SEGMENTS[path] = result
    return result


def _load(base: Path, *, tail: bool = False, cutoff: float = 0.0) -> tuple[list[Attempt], dict]:
    paths = []
    failures = problems = clipped = 0
    if not tail:
        try:
            # Rotation happens after the last closed request. Allow an extra day for attempts crossing midnight.
            archives = sorted(f for f in (base / "usage-archive").glob("usage-*.jsonl.gz")
                              if f.stat().st_mtime >= cutoff - 86400)
            paths.extend(archives[-20:])
            clipped += int(len(archives) > 20)
        except OSError:
            failures += 1
    current = base / "usage.jsonl"
    paths.append(current)
    rows: list[Attempt] = []
    current_ok = False
    with _LOCK:
        for path in paths:
            try:
                if path.is_symlink() or not path.is_file():
                    failures += 1
                    continue
                seg = _read(path, tail=tail)
            except (OSError, EOFError, ValueError, zlib.error):
                failures += 1
                continue
            if path == current:
                current_ok = True
            rows.extend(seg.rows)
            problems += seg.problems
            clipped += int(seg.clipped and not tail)
        for old in list(_SEGMENTS):
            if old not in paths and (not old.exists() or len(_SEGMENTS) > 24) and not tail:
                _SEGMENTS.pop(old, None)
    state = "ok" if current_ok and not (failures or problems or clipped) else "partial" if rows else "missing"
    return rows, {"state": state, "unreadable": failures, "malformed": problems, "clipped": bool(clipped)}


def _group(rows: list[Attempt], cutoff: float, now: float) -> tuple[list[tuple[Attempt, list[Attempt]]], int]:
    groups: list[tuple[Attempt, list[Attempt]]] = []
    pending: dict[tuple, list] = {}
    skipped = 0
    for a in rows:
        if a.stamp > now + 5:
            continue
        if a.stamp < cutoff and not a.handed:
            continue
        if a.scope == "other":
            skipped += int(a.stamp >= cutoff)
            continue
        key = (a.route, a.agent)
        if a.handed and a.route:
            pending.setdefault(key, []).append(a)
            continue
        steps = pending.pop(key, []) if a.route else []
        if steps and abs(a.stamp - steps[0].stamp) > 24 * 3600:
            if steps[-1].stamp >= cutoff:
                groups.append((steps[-1], steps[:-1]))
            steps = []
        groups.append((a, steps))
    groups.extend((steps[-1], steps[:-1]) for steps in pending.values() if steps[-1].stamp >= cutoff)
    groups.sort(key=lambda pair: pair[0].stamp, reverse=True)
    return groups, skipped


def _assessment(a: Attempt) -> tuple[str, str, str]:
    gateway = _compare(a.requested, a.wire or a.routed)
    report = _compare(a.wire or a.routed, a.served)
    if a.handed:
        verdict = "handoff"
    elif a.reason:
        verdict = "unknown" if a.reason == "unconfirmed" else "failed"
    elif not a.served:
        verdict = "missing"
    elif report == "different":
        verdict = "different"
    elif gateway == "different":
        verdict = "routed"
    elif "unknown" in (gateway, report):
        verdict = "unknown"
    elif "group" in (gateway, report):
        verdict = "group"
    elif "variant" in (gateway, report):
        verdict = "variant"
    else:
        verdict = "same"
    return verdict, gateway, report


def _step(a: Attempt) -> dict:
    return {"provider": a.provider, "routed": a.routed, "wire": a.wire, "status": a.status,
            "upstream_status": a.upstream_status, "reason": a.reason, "ms": a.ms, "tries": a.tries}


def _entry(a: Attempt, steps: list[Attempt], device: str) -> dict:
    verdict, gateway, report = _assessment(a)
    return {
        **_step(a), "device": device, "time": _iso(a.stamp), "agent": a.agent, "scope": a.scope,
        "kind": a.kind, "requested": a.requested, "served": a.served, "upstream": a.upstream,
        "verdict": verdict, "gateway": gateway, "report": report, "handed": a.handed,
        "prior": [_step(x) for x in steps[-_MAX_STEPS:]], "handoffs": len(steps),
        "retried": bool(steps or a.tries > 1), "count": 1,
    }


def _aggregate(groups: list[tuple[Attempt, list[Attempt]]], device: str) -> tuple[list, list, bool]:
    recent: list[dict] = []
    patterns: dict[tuple, dict] = {}
    for a, steps in groups:
        if len(recent) < _RECENT:
            recent.append(_entry(a, steps, device))
        key = (a.agent, a.kind, a.scope, a.requested, a.routed, a.wire, a.provider, a.served, a.upstream,
               a.status, a.upstream_status, a.reason, a.handed, bool(steps or a.tries > 1))
        if key not in patterns:
            patterns[key] = _entry(a, steps, device)
        else:
            patterns[key]["count"] += 1
    return recent, list(patterns.values())[:_MAX_GROUPS], len(patterns) > _MAX_GROUPS


def mini_sample(*, home: Path | None = None, now: float | None = None) -> dict:
    """Bounded tail for the existing Mini collector. No IDs leave the device."""
    now = time.time() if now is None else now
    rows, info = _load(data_directory(home), tail=True)
    groups, _ = _group(rows[-900:], now - 30 * 86400, now)
    return {"at": _iso(now), "state": info["state"], "items": [
        _entry(a, steps, "mini") for a, steps in groups[:_REMOTE]
    ]}


def _remote(mini: Any, cutoff: float, now: float) -> tuple[list, dict]:
    out: list[tuple[Attempt, list[Attempt]]] = []
    info: dict[str, Any] = {"state": "missing", "sample": True, "limit": _REMOTE}
    if not isinstance(mini, dict) or not isinstance(mini.get("items"), list):
        return out, info
    observed = _time(mini.get("at"))
    if not 0 < observed <= now + 5 or mini.get("state") not in ("ok", "partial"):
        return out, info
    info.update(state="stale" if now - observed > 90 else mini["state"], at=_iso(observed))
    for row in mini["items"][:_REMOTE]:
        if not isinstance(row, dict) or not cutoff <= _time(row.get("time")) <= min(now, observed) + 5:
            continue
        def rebuild(item: dict, previous: bool = False) -> Attempt:
            # Revalidate across the device boundary. Recompute labels instead of trusting the probe.
            a = _parse({
                "t": row.get("time"), "agent": row.get("agent"), "provider": item.get("provider"),
                "req": row.get("requested"), "model": item.get("routed"), "wire": item.get("wire"),
                "served": item.get("served"), "upstream": item.get("upstream"), "kind": row.get("kind"),
                "status": item.get("status"), "upstream_status": item.get("upstream_status"),
                "tries": item.get("tries"), "ms": item.get("ms"), "handed_on": previous or bool(item.get("handed")),
                "err": item.get("reason") == "stream", "rejected": item.get("reason") == "rejected",
            })
            return a
        final = rebuild(row)
        if final.scope == "other":
            continue
        prior = row.get("prior")
        steps = [rebuild(item, True) for item in prior[-_MAX_STEPS:] if isinstance(item, dict)] if isinstance(prior, list) else []
        out.append((final, steps))
    out.sort(key=lambda pair: pair[0].stamp, reverse=True)
    return out, info


_APPS = {
    "codex": ("Codex", ".codex/config.toml"), "claude": ("Claude Code", ".claude/settings.json"),
    "claude-desktop": ("Claude", "Claude.app"), "chatgpt": ("ChatGPT", "ChatGPT.app"),
    "cursor": ("Cursor", "Cursor.app"), "workbuddy": ("WorkBuddy", "WorkBuddy.app"),
    "antigravity": ("Antigravity", "Antigravity.app"), "agy-cli": ("Antigravity CLI", ".local/bin/agy"),
    "mu": ("mu", ".local/bin/mu"), "vscode": ("VS Code", "Visual Studio Code.app"),
    "hermes": ("Hermes", ".hermes/state.db"), "grok": ("Grok CLI", ".local/bin/grok"),
    "grok-bot": ("Grok Bot", "Grok Bot.app"), "codepilot": ("CodePilot", "CodePilot.app"),
    "opencode": ("OpenCode", ".local/share/opencode"), "openbot": ("OpenBot", ".openbot"),
    "orca": ("Orca", "Orca.app"), "aionui": ("AionUi", "AionUi.app"), "t3": ("T3 Code", "T3 Code (Beta).app"),
    "codebuddy": ("CodeBuddy", ".codebuddy"), "deepseek": ("DeepSeek", "DeepSeek Superagent.app"),
    "dsh": ("DeepSeek CLI", ".local/bin/dsh"), "gemini": ("Gemini CLI", ".gemini/settings.json"),
    "ollama": ("Ollama", "Ollama.app"), "qwen": ("Qwen Code", ".qwen/settings.json"),
    "doubao": ("豆包", "Doubao.app"), "copilot": ("Copilot CLI", ".copilot"), "windsurf": ("Windsurf", "Windsurf.app"),
    "ima": ("ima", "ima.copilot.app"), "livecopilot": ("LiveCopilot", "LiveCopilot.app"),
    "lmstudio": ("LM Studio", "LM Studio.app"), "cherry": ("Cherry Studio", "Cherry Studio.app"),
    "aider": ("Aider", ".local/bin/aider"), "goose": ("Goose", ".config/goose"),
    "zed": ("Zed", "Zed.app"), "amp": ("Amp", ".local/bin/amp"), "pi": ("Pi", ".pi/agent"),
}
_META = {
    "codex": (".codex/state_5.sqlite", "SELECT model,updated_at FROM threads WHERE archived=0 AND model IS NOT NULL ORDER BY updated_at DESC LIMIT 1"),
    "hermes": (".hermes/state.db", "SELECT model,started_at FROM sessions WHERE model IS NOT NULL ORDER BY started_at DESC LIMIT 1"),
    "workbuddy": (".workbuddy/workbuddy.db", "SELECT model,updated_at/1000 FROM sessions WHERE deleted_at IS NULL AND model IS NOT NULL ORDER BY updated_at DESC LIMIT 1"),
    "codepilot": (".codepilot/codepilot.db", "SELECT model,strftime('%s',updated_at) FROM chat_sessions WHERE model IS NOT NULL ORDER BY updated_at DESC LIMIT 1"),
}


def _client_defaults(home: Path, agent: str) -> tuple[str, str]:
    """Public selection only. A configured endpoint is never counted as a receipt."""
    if agent not in ("codex", "claude"):
        return "", ""
    path = home / (".codex/config.toml" if agent == "codex" else ".claude/settings.json")
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > _LIMIT:
            return "", ""
        if agent == "codex":
            # Settings are top-level; provider tables can also contain base_url.
            import tomllib
            with path.open("rb") as stream:
                config = tomllib.load(stream)
            model = _name(config.get("model"))
            provider = config.get("model_provider", "openai")
            if provider == "openai":
                url = config.get("openai_base_url")
            else:
                url = config.get("model_providers", {}).get(provider, {}).get("base_url")
        else:
            env = json.loads(path.read_text(encoding="utf-8")).get("env", {})
            names = {_name(env.get("ANTHROPIC_DEFAULT_" + tier + "_MODEL"))
                     for tier in ("FABLE", "OPUS", "SONNET", "HAIKU")} - {""}
            model = _name(env.get("ANTHROPIC_MODEL")) or (next(iter(names)) if len(names) == 1 else "")
            url = env.get("ANTHROPIC_BASE_URL")
        if not isinstance(url, str):
            return model, ""
        if re.fullmatch(r"http://(?:127[.]0[.]0[.]1|localhost):21005/(?:backend-api/codex|v1)/?", url):
            return model, "quota"
        if re.fullmatch(r"http://(?:127[.]0[.]0[.]1|localhost):3425(?:/(?:backend-api/codex|v1|anthropic))?/?", url):
            return model, "magpie"
        return model, ""
    except (ImportError, OSError, ValueError, TypeError, AttributeError, RecursionError):
        return "", ""


def _inventory(home: Path, now: float) -> list[dict]:
    out = []
    for name, (title, marker) in _APPS.items():
        path = home / marker
        if marker.endswith(".app"):
            path = home / "Applications" / marker
            if not path.is_dir() and home == Path.home():
                path = Path("/Applications") / marker
        if not path.exists() and not (name in _META and (home / _META[name][0]).is_file()):
            continue
        configured, entry = _client_defaults(home, name)
        item = {"agent": name, "label": title, "model": "", "time": "", "configured": configured, "entry": entry}
        if name in _META:
            filename, query = _META[name]
            db = home / filename
            if db.is_file() and not db.is_symlink():
                try:
                    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.08)) as conn:
                        conn.execute("PRAGMA query_only=ON")
                        last = conn.execute(query).fetchone()
                    if last and _name(last[0]) and 0 < float(last[1]) <= now + 5:
                        item.update(model=_name(last[0]), time=_iso(float(last[1])))
                except (OSError, TypeError, sqlite3.Error, ValueError, OverflowError):
                    pass
        out.append(item)
    return out


def snapshot(period: str = "24h", *, mini: Any = None, home: Path | None = None,
             now: dt.datetime | None = None) -> dict:
    """Group equivalent paths. Each path's details describe only its newest final attempt."""
    if period not in WINDOWS:
        return {"ok": False, "reason": "invalid_period"}
    home = home or Path.home()
    now = now or dt.datetime.now().astimezone()
    stamp = now.timestamp()
    cutoff = (now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() if period == "today"
              else stamp - WINDOWS[period] * 86400)
    rows, book_info = _load(data_directory(home), cutoff=cutoff)
    book, skipped = _group(rows, cutoff, stamp)
    remote, mini_info = _remote(mini, cutoff, stamp)
    recent, patterns, clipped = _aggregate(book, "book")
    mini_recent, mini_paths, _ = _aggregate(remote, "mini")
    patterns.extend(mini_paths)
    recent.extend(mini_recent)
    summary: Counter = Counter()
    for row in patterns:
        summary[row["verdict"]] += row["count"]
    return {
        "ok": True, "version": 1, "period": period, "time": _iso(stamp), "from": _iso(cutoff),
        "devices": {"book": {**book_info, "total": len(book), "excluded": skipped, "limited": clipped},
                    "mini": {**mini_info, "total": len(remote)}},
        "inventory": _inventory(home, stamp), "recent": recent, "paths": patterns, "summary": dict(summary),
        "fingerprint_installed": (data_directory(home) / "magpie-fingerprint/bank/unified_bank.json").is_file(),
    }
