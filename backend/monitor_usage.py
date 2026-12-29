"""Local, aggregate-only usage capture. Run --local on either Mac."""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import math
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

from model_gateway_runtime import data_directory

SHANGHAI = ZoneInfo("Asia/Shanghai")
HOME = pathlib.Path.home()
STATE = pathlib.Path(__file__).resolve().parents[1] / "state"
ARCHIVE = HOME / "Library/Application Support/Token Monitor"
LEDGER = HOME / "Library/Application Support/DualMacAgents"
SCANNER = STATE / "tools/tokscale"
MAGPIE_USAGE = data_directory() / "usage.jsonl"
CLIENTS = ("codex", "workbuddy", "claude", "hermes", "dsh", "codebuddy", "opencode",
           "gemini", "openclaw", "trae", "grok", "copilot", "pi", "cursor")
LOCAL_CLIENTS = tuple(c for c in CLIENTS if c != "cursor")
PERIODS = ("day", "week", "30d", "month", "all")


def _amount(value, integer=True):
    try:
        number = float(value)
        if math.isfinite(number) and number >= 0:
            return int(number) if integer else round(number, 8)
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def _id(value):
    return value[:110] if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _./:@+\-]{0,109}", value) else "unknown"


def _opaque(value):
    return hashlib.sha256(str(value).encode()).hexdigest()[:12] if value else ""


def _project(value, key):
    if isinstance(value, str) and re.match(r"^project-\d{4}(?:-|$)", value):
        return value[:80]
    return f"项目 {_opaque(key)}" if key else ""


def _day(value):
    try:
        return dt.date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


def _row(tool, model, date, count, cost, inp, cache, creation, out, tokens=None):
    exact = all(v is not None for v in (inp, cache, creation, out))
    result = {
        "tool": _id(tool), "model": _id(model), "date": date, "messages": count,
        "cost_usd": cost, "input": inp, "output": out, "cache_read": cache, "cache_write": creation,
        "tokens": sum((inp, cache, creation, out)) if exact else tokens,
    }
    return result


def _read_file(path):
    try:
        if path.stat().st_size <= 16 * 1024 * 1024:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                return payload
    except (OSError, ValueError):
        pass
    return {}


def _archive_rows(path, since, until):
    payload = _read_file(path)
    days = {}
    # The two Token Monitor buckets are revisions of the same observations.
    for key in ("days", "liveDays"):
        for day, item in (payload.get(key) or {}).items():
            if not _day(day) or not since <= day <= until or not isinstance(item, dict):
                continue
            bucket = days.setdefault(day, {})
            for _, raw in (item.get("observations") or {}).items():
                if not isinstance(raw, dict):
                    continue
                tool, model = _id(raw.get("client")), _id(raw.get("modelId"))
                total = _amount(raw.get("tokens"))
                cache = _amount(raw.get("cacheReadTokens", 0))
                creation = _amount(raw.get("cacheWriteTokens", 0))
                out = _amount(raw.get("outputTokens", 0))
                inp = None
                if raw.get("tokenComponentsAvailable") is True and None not in (total, cache, creation, out):
                    inp = total - cache - creation - out
                    if inp < 0:
                        inp = None
                if inp is None:
                    cache = creation = out = None
                bucket.setdefault((tool, model), {
                    **_row(tool, model, day, _amount(raw.get("messages")), _amount(raw.get("cost"), False),
                           inp, cache, creation, out, total), "origin": "archive",
                })
    return days


def _gateway_rows(db, start, end):
    if not db.is_file():
        return [], "missing"
    try:
        with contextlib.closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1.2)) as con:
            columns = {r[1] for r in con.execute("PRAGMA table_info(proxy_request_logs)")}
            semantics = "COALESCE(input_token_semantics,0)" if "input_token_semantics" in columns else "0"
            rows = con.execute(f"""
                SELECT date(created_at, 'unixepoch', '+8 hours') AS day,
                  app_type, COALESCE(NULLIF(model,''), NULLIF(request_model,''), 'unknown'), COUNT(*),
                  SUM(COALESCE(total_cost_usd,0)),
                  SUM(CASE WHEN {semantics}=1 AND COALESCE(input_tokens,0)>=COALESCE(cache_read_tokens,0)
                      THEN COALESCE(input_tokens,0)-COALESCE(cache_read_tokens,0) ELSE COALESCE(input_tokens,0) END),
                  SUM(COALESCE(cache_read_tokens,0)), SUM(COALESCE(cache_creation_tokens,0)), SUM(COALESCE(output_tokens,0))
                FROM proxy_request_logs WHERE created_at >= ? AND created_at < ?
                GROUP BY day,app_type,3 ORDER BY day
                """, (int(start.timestamp()), int(end.timestamp()))).fetchall()
        return [{**_row(tool, model, day, count, _amount(cost, False), inp, cache, creation, out),
                 "origin": "gateway"} for day, tool, model, count, cost, inp, cache, creation, out in rows], "ok"
    except sqlite3.Error:
        return [], "unreadable"


def _magpie_rows(path, start, end):
    if not path.is_file():
        return [], "missing"
    buckets = {}
    try:
        with path.open(encoding="utf-8") as source:
            for line in source:
                try:
                    item = json.loads(line)
                    if not isinstance(item, dict) or item.get("handed_on") is True:
                        continue
                    stamp = dt.datetime.fromisoformat(str(item.get("t") or "").replace("Z", "+00:00"))
                except ValueError:
                    continue
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=SHANGHAI)
                stamp = stamp.astimezone(SHANGHAI)
                if not start <= stamp < end:
                    continue
                tool = _id(item.get("provider") or "magpie")
                model = _id(item.get("served") or item.get("model") or "unknown")
                key = stamp.date().isoformat(), tool, model
                row = buckets.setdefault(key, {
                    "messages": 0, "input": 0, "output": 0,
                    "cache_read": 0, "cache_write": 0,
                })
                row["messages"] += 1
                for target, field in (
                    ("input", "in"), ("output", "out"), ("cache_read", "cache_read"),
                    ("cache_write", "cache_write"),
                ):
                    value = _amount(item.get(field, 0))
                    current = row[target]
                    row[target] = current + value if current is not None and value is not None else None
    except OSError:
        return [], "unreadable"
    rows = [
        _row(tool, model, day, values["messages"], None, values["input"],
             values["cache_read"], values["cache_write"], values["output"])
        | {"origin": "magpie"}
        for (day, tool, model), values in sorted(buckets.items())
    ]
    return rows, "ok"


def _gateway_snapshot(start, end, db_path=None, magpie_path=None):
    rows, state = _magpie_rows(magpie_path or MAGPIE_USAGE, start, end)
    if state == "ok":
        return rows, state
    return _gateway_rows(db_path or HOME / ".cc-switch/cc-switch.db", start, end)


def _live_sessions(today, window="--today"):
    if not SCANNER.is_file():
        return [], "missing"
    cursor_cache_dir = HOME / ".config/tokscale/cursor-cache"
    has_cursor_cache = cursor_cache_dir.is_dir() and any(cursor_cache_dir.glob("*.csv"))
    clients = CLIENTS if (has_cursor_cache and not (HOME / ".config/tokscale/cursor-credentials.json").is_file()) else LOCAL_CLIENTS
    try:
        run = subprocess.run(
            [str(SCANNER), "--json", "--client", ",".join(clients), "--group-by",
             "client,workspace,session,model", window, "--no-spinner"],
            env={**os.environ, "RAYON_NUM_THREADS": "2", "TZ": "Asia/Shanghai",
                 "TOKSCALE_PRICING_CACHE_ONLY": "1"}, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=20, check=True,
        )
        payload = json.loads(run.stdout)
        entries = payload["entries"]
        if not isinstance(entries, list):
            raise ValueError
        rows = []
        for item in entries:
            inp, out, cache, creation = [_amount(item.get(k)) for k in ("input", "output", "cacheRead", "cacheWrite")]
            cost = _amount(item.get("cost"), False)
            # A cold price cache can emit zero for an unpriced model.
            row = _row(item.get("client"), item.get("model"), today, _amount(item.get("messageCount")),
                       cost if cost else None, inp, cache, creation, out)
            performance = item.get("performance") or {}
            duration = _amount(performance.get("totalDurationMs"))
            timed = _amount(performance.get("timedTokens"))
            rows.append({
                **row, "origin": "client_live", "session": _opaque(item.get("sessionId")),
                "project": _project(item.get("workspaceLabel"), item.get("workspaceKey")),
                "timed_tokens": timed, "timed_ms": duration,
            })
        return rows, "ok"
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        return [], "unreadable"


def _old_sessions(path, limit=80):
    if not path.is_file():
        return []
    result = []
    try:
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as con:
            for (body,) in con.execute("SELECT entry_json FROM sessions ORDER BY revision DESC LIMIT ?", (limit,)):
                item = json.loads(body)
                windows = item.get("periods") or {}
                r = windows.get("allTime") or windows.get("month") or windows.get("day") or {}
                result.append({
                    "tool": _id(item.get("client")), "model": ", ".join(_id(x) for x in list(r.get("models") or [])[:4]),
                    "date": item.get("day") if _day(item.get("day")) else None,
                    "origin": "session_archive", "session": _opaque(item.get("sessionId")),
                    "project": _project(r.get("projectLabel"), r.get("projectId")),
                    "tokens": _amount(r.get("totalTokens")), "cost_usd": _amount(r.get("costUsd"), False),
                    "input": None, "output": _amount(r.get("outputTokens")), "cache_read": None, "cache_write": None,
                    "messages": _amount(r.get("messageCount")),
                })
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        pass
    return result


def _codex_limits(day):
    root = HOME / ".codex/sessions"
    dates = (day, day - dt.timedelta(days=1))
    paths = [p for d in dates for p in (root / d.strftime("%Y/%m/%d")).glob("*.jsonl")]
    latest = {}
    for path in sorted(paths, key=lambda p: p.name, reverse=True)[:16]:
        try:
            with path.open("rb") as source:
                source.seek(max(0, path.stat().st_size - 512 * 1024))
                lines = source.read().splitlines()
            for line in reversed(lines):
                if b'"rate_limits":{' not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                payload = event.get("payload") or {}
                sample = payload.get("rate_limits") or {}
                if not isinstance(sample, dict):
                    continue
                stamp = event.get("timestamp")
                if not isinstance(stamp, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT[0-9:.+Z-]{8,30}", stamp):
                    continue
                lane = _id(sample.get("limit_id") or "codex")
                for kind in ("primary", "secondary"):
                    current = sample.get(kind) or {}
                    if not isinstance(current, dict):
                        continue
                    used = _amount(current.get("used_percent"), False)
                    window = _amount(current.get("window_minutes"))
                    if used is None or used > 100 or not window:
                        continue
                    key = (lane, window)
                    if key not in latest or stamp > latest[key]["observed_at"]:
                        latest[key] = {"provider": lane, "window_min": window, "remaining_pct": round(100 - used, 1),
                                       "reset_epoch": _amount(current.get("resets_at")), "observed_at": stamp}
                break
        except (OSError, AttributeError, TypeError):
            continue
    return list(latest.values())


def _rollup(rows):
    groups = {}
    fields = ("messages", "tokens", "cost_usd", "input", "output", "cache_read", "cache_write")
    for row in rows:
        key = (row["tool"], row["model"])
        if key not in groups:
            groups[key] = {k: row.get(k) for k in ("tool", "model", "date", "origin", *fields)}
            continue
        previous = groups[key]
        for name in fields:
            old, new = previous[name], row.get(name)
            previous[name] = old + new if old is not None and new is not None else None
    return groups


def _save(path, payload):
    path.parent.mkdir(exist_ok=True, parents=True)
    stage = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as output:
            stage = pathlib.Path(output.name)
            json.dump(payload, output, ensure_ascii=False, allow_nan=False)
        stage.replace(path)
    finally:
        if stage is not None:
            stage.unlink(missing_ok=True)


def local_snapshot(now=None):
    from workspace_routes import observe

    now = now or dt.datetime.now(SHANGHAI)
    today = now.date()
    min_day = today - dt.timedelta(days=369)
    start = dt.datetime.combine(min_day, dt.time(), SHANGHAI)
    end = dt.datetime.combine(today + dt.timedelta(days=1), dt.time(), SHANGHAI)
    date, since = today.isoformat(), min_day.isoformat()
    gateway, gateway_state = _gateway_snapshot(start, end)
    history_file = STATE / "monitor-activity-days.json"
    saved = _read_file(history_file)
    archive = _archive_rows(ARCHIVE / "daily-history-archive.json", since, date)
    for day, rows in saved.items():
        if _day(day) and since <= day <= date and isinstance(rows, list):
            archive.setdefault(day, {}).update({(row["tool"], row["model"]): row for row in rows})
    live, live_state = _live_sessions(date)
    candidate = {d: rows for d, rows in saved.items() if _day(d) and since <= d <= date}
    yesterday = (today - dt.timedelta(days=1)).isoformat()
    windows = [(date, live, live_state)]
    if live_state == "ok" and yesterday not in candidate:
        older, older_state = _live_sessions(yesterday, "--yesterday")
        windows.insert(0, (yesterday, older, older_state))
    for day, items, status in windows:
        if status != "ok":
            continue
        observed = _rollup(items)
        archive.setdefault(day, {}).update(observed)
        current = {(row["tool"], row["model"]): row for row in candidate.get(day, [])}
        current.update(observed)
        candidate[day] = list(current.values())
    if candidate != saved:
        try:
            _save(history_file, candidate)
        except OSError:
            live_state = "retention_error"
    unified = _read_file(LEDGER / "dual-mac-usage-unified.json")
    return {
        "date": date, "collected_at": now.isoformat(timespec="seconds"),
        "gateway_state": gateway_state, "scanner_state": live_state,
        "gateway": gateway, "activity": [item for bucket in archive.values() for item in bucket.values()],
        "sessions": sorted(live, key=lambda r: r["tokens"] or 0, reverse=True)[:120],
        "workspace_routes": observe(HOME, live[:200], live_state, now),
        "archived_sessions": _old_sessions(ARCHIVE / "session-usage-archive.sqlite"),
        "limits": _codex_limits(today),
        "asr_scope": {"date": unified.get("date"), "synced_at": unified.get("synced_at"),
                      "devices": {role: {key: {
                          metric: _amount(((unified.get(role) or {}).get(key) or {}).get(metric), metric == "calls")
                          for metric in ("calls", "duration_sec", "est_cost_cny")
                      } for key in ("asr_today", "asr_7d")} for role in ("book", "mini")}},
    }


def period_start(date, period):
    today = dt.date.fromisoformat(date)
    if period == "day":
        return date
    if period == "week":
        return (today - dt.timedelta(days=6)).isoformat()
    if period == "30d":
        return (today - dt.timedelta(days=29)).isoformat()
    if period == "month":
        return today.replace(day=1).isoformat()
    return (today - dt.timedelta(days=369)).isoformat()


if __name__ == "__main__" and sys.argv[1:] == ["--local"]:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    print(json.dumps(local_snapshot(), ensure_ascii=False, allow_nan=False, separators=(",", ":")))
