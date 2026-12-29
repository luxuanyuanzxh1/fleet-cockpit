"""Session-scoped, read-only routing evidence. Never export source identifiers."""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import sqlite3
from collections import Counter
from contextlib import closing

from monitor_usage import CLIENTS, SHANGHAI, _opaque
from model_gateway_runtime import data_directory

VERSION = 1
DAYS = 7
LIMIT = 160
MAGPIE_TAIL_BYTES = 2 * 1024 * 1024
PROVIDERS = {
    "fandai": "反代 Gemini",
    "00000000-0000-4000-8000-000000000008": "青岚 Gemini",
    "gpt-official": "ChatGPT 官方账号池",
    "codex-official": "ChatGPT 官方账号池",
    "chatgpt_oauth_pool": "ChatGPT 官方账号池",
    "gemini-official": "Gemini 官方",
    "custom:qinglan": "青岚中转",
    "claude-official": "Anthropic 官方",
    "deepseek": "DeepSeek",
    "dashscope": "阿里百炼",
    "openai": "OpenAI",
    "openai-codex": "OpenAI Codex",
    "anthropic": "Anthropic",
    "google": "Google",
    "gemini": "Gemini",
    "openrouter": "OpenRouter",
    "minimax": "MiniMax",
    "zhipu": "智谱",
    "mimo": "小米 MiMo",
    "kimi": "Kimi",
    "moonshot": "Kimi",
    "xai": "xAI",
}


def _model(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][a-zA-Z0-9_+.:/-]{0,119}", value):
        return None
    if "://" in value or value.casefold().startswith(("sk-", "ghp_", "xox", "aiza")) or value == "unknown":
        return None
    return value


def _workspace(value, scanner=False):
    if not value:
        return None
    name = str(value) if scanner else pathlib.PurePath(value).name
    if match := re.match(r"^project-(\d{4})(?:-|$)", name):
        return "project-" + match[1]
    if scanner and (match := re.fullmatch(r"项目 ([0-9a-f]{12})", name)):
        return "项目 " + match[1]
    return "项目 " + _opaque(value)


def _read(db, query, params):
    if not db.is_file():
        return [], "missing"
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.6)) as conn:
            return conn.execute(query, params).fetchall(), "ok"
    except sqlite3.Error:
        return [], "unreadable"


def _receipt_time(stamp):
    return dt.datetime.fromtimestamp(stamp, SHANGHAI).isoformat(timespec="seconds")


def hermes_turn_leases(home, now):
    """Live turn leases describe conversation ownership, not an active model request."""
    rows, status = _read(home / ".hermes/state.db", """
        SELECT s.id, s.cwd, s.model, l.acquired_at
        FROM session_turn_leases l JOIN sessions s ON s.id = l.conversation_id
        WHERE l.expires_at > ? AND l.acquired_at <= ?
        ORDER BY l.acquired_at DESC LIMIT ?
        """, (now.timestamp(), now.timestamp() + 5, LIMIT))
    result = []
    for sid, cwd, model, acquired in rows:
        if not isinstance(sid, str) or not sid or not isinstance(acquired, (int, float)):
            continue
        try:
            at = _receipt_time(acquired)
        except (ValueError, OverflowError, OSError):
            continue
        result.append({"session": _opaque(sid), "workspace": _workspace(cwd),
                       "selected_model": _model(model), "at": at})
    return result, status


def _magpie_receipts(path, codex_threads, cutoff, until):
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            offset = max(0, size - MAGPIE_TAIL_BYTES)
            stream.seek(offset)
            recent = stream.read(MAGPIE_TAIL_BYTES)
    except FileNotFoundError:
        return [], "missing"
    except OSError:
        return [], "unreadable"
    lines = recent.splitlines()
    receipts = []
    for line in lines[bool(offset):]:
        try:
            row = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(row, dict) or row.get("agent") != "codex" or row.get("source") not in (None, "", "gateway"):
            continue
        sid = row.get("native_session")
        if not isinstance(sid, str) or sid not in codex_threads:
            continue
        timestamp = row.get("t")
        if not isinstance(timestamp, str):
            continue
        try:
            date = dt.datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError:
            continue
        if date.tzinfo is None or not cutoff <= date.timestamp() < until:
            continue
        code, provider = row.get("status"), row.get("provider")
        valid_http = type(code) is int and 100 <= code <= 599
        ok = valid_http and 200 <= code < 300 and not row.get("err")
        failed = bool(row.get("err")) or valid_http and code >= 400
        provider = provider if isinstance(provider, str) else ""
        label = PROVIDERS["chatgpt_oauth_pool"] if provider == "codex" else PROVIDERS.get(provider)
        receipts.append((codex_threads[sid], {
            "source": "magpie", "provider": label,
            "provider_ref": _opaque(provider) if provider and not label else None,
            "requested_model": _model(row.get("req")), "gateway_model": _model(row.get("model")),
            "served_model": _model(row.get("served")) if ok else None,
            "status": "http_ok" if ok else "failed" if failed else "unknown",
            "http_status": code if valid_http else None,
            "at": date.astimezone(SHANGHAI).isoformat(timespec="seconds"),
        }))
    return receipts, "ok"


def observe(home, live, scanner_state, now):
    cutoff, until = int(now.timestamp()) - DAYS * 86400, int(now.timestamp()) + 1
    sources = {"scanner": scanner_state}
    records = {}
    threads, sources["codex"] = _read(home / ".codex/state_5.sqlite", """
        SELECT id, cwd, rollout_path, model FROM threads
        WHERE archived = 0 AND updated_at >= ? AND updated_at < ?
        ORDER BY updated_at DESC, id LIMIT ?
        """, (cutoff, until, LIMIT))
    by_alias = {}
    alias_counts = Counter()
    codex_threads = {}
    for sid, cwd, rollout, selected in threads:
        key = ("codex", _opaque(sid))
        codex_threads[sid] = key
        records[key] = {
            "agent": "codex", "session": key[1], "workspace": _workspace(cwd),
            "selected_model": _model(selected), "status": "configured", "receipts": [],
        }
        # The index's exact rollout path owns the scanner alias, including on forks.
        for alias in {_opaque(pathlib.PurePath(rollout).stem), key[1]} if rollout else {key[1]}:
            by_alias[alias] = key
            alias_counts[alias] += 1

    gateway_db = home / ".cc-switch/cc-switch.db"
    sources["gateway"] = "not_queried" if gateway_db.is_file() else "missing"
    if threads:
        placeholders = ",".join("?" for _ in threads)
        attempts, sources["gateway"] = _read(gateway_db, f"""
            WITH recent AS (
              SELECT session_id, provider_id, request_model, model, status_code,
                     length(COALESCE(error_message,'')) > 0 AS has_error, created_at,
                     ROW_NUMBER() OVER (PARTITION BY session_id
                         ORDER BY created_at DESC, rowid DESC) AS recency
              FROM proxy_request_logs
              WHERE created_at >= ? AND created_at < ? AND app_type = 'codex'
                AND data_source = 'proxy' AND request_id GLOB 'fleet21003:*'
                AND session_id IN ({placeholders})
            )
            SELECT session_id, provider_id, request_model, model, status_code, has_error, created_at
            FROM recent WHERE recency <= 4 ORDER BY session_id, recency
            """, (cutoff, until, *(row[0] for row in threads)))
        for sid, provider, requested, model, code, has_error, stamp in attempts:
            ok = isinstance(code, int) and 200 <= code < 300 and not has_error
            record = records[("codex", _opaque(sid))]
            record["status"] = "receipt"
            record["receipts"].append({
                "source": "gateway", "provider": PROVIDERS.get(provider),
                "provider_ref": _opaque(provider) if provider not in PROVIDERS else None,
                "requested_model": _model(requested), "gateway_model": _model(model),
                "status": "http_ok" if ok else "failed" if has_error or isinstance(code, int) and code >= 400 else "unknown",
                "http_status": code if isinstance(code, int) and 100 <= code <= 599 else None,
                "at": _receipt_time(stamp),
            })

    magpie, sources["magpie"] = _magpie_receipts(data_directory(home) / "usage.jsonl", codex_threads, cutoff, until)
    for key, receipt in reversed(magpie):
        records[key]["status"] = "receipt"
        records[key]["receipts"].append(receipt)
    for key in codex_threads.values():
        records[key]["receipts"] = sorted(records[key]["receipts"], key=lambda r: r["at"], reverse=True)[:4]

    hermes, sources["hermes"] = _read(home / ".hermes/state.db", """
        WITH recent_sessions AS (
          SELECT id, cwd, model FROM sessions
          WHERE COALESCE(last_activity_at, started_at) >= ?
            AND COALESCE(last_activity_at, started_at) < ?
          ORDER BY COALESCE(last_activity_at, started_at) DESC, id LIMIT ?
        ), recent_usage AS (
          SELECT s.id, u.model, CASE
                   WHEN u.billing_provider IN ('custom', '') AND RTRIM(lower(u.billing_base_url), '/')
                     IN ('https://qinglanapi.top', 'https://qinglanapi.top/v1') THEN 'custom:qinglan'
                   ELSE u.billing_provider END AS billing_provider, u.last_seen,
                 ROW_NUMBER() OVER (PARTITION BY s.id ORDER BY u.last_seen DESC, u.model, u.billing_provider) AS recency
          FROM recent_sessions s JOIN session_model_usage u ON u.session_id = s.id
          WHERE u.api_call_count > 0 AND u.last_seen >= ? AND u.last_seen < ?
        )
        SELECT s.id, s.cwd, s.model, u.model, u.billing_provider, u.last_seen
        FROM recent_sessions s LEFT JOIN recent_usage u ON u.id = s.id AND u.recency <= 4
        ORDER BY u.last_seen DESC, u.recency
        """, (cutoff, until, LIMIT, cutoff, until))
    for sid, cwd, selected, model, provider, stamp in hermes:
        key = ("hermes", _opaque(sid))
        record = records.setdefault(key, {
            "agent": "hermes", "session": key[1], "workspace": _workspace(cwd),
            "selected_model": _model(selected), "status": "configured", "receipts": [],
        })
        if stamp is not None:
            record["status"] = "receipt"
            record["receipts"].append({
                "source": "hermes_usage", "provider": PROVIDERS.get(provider),
                "usage_model": _model(model), "status": "usage_recorded",
                "at": _receipt_time(stamp),
            })

    leases, sources["hermes_turn_lease"] = hermes_turn_leases(home, now)
    for lease in leases:
        key = ("hermes", lease["session"])
        record = records.setdefault(key, {
            "agent": "hermes", "session": lease["session"], "workspace": lease["workspace"],
            "selected_model": lease["selected_model"], "status": "configured", "receipts": [],
        })
        record["turn_lease"] = {"at": lease["at"]}

    for row in live:
        agent, session = row.get("tool"), row.get("session")
        if agent not in CLIENTS or not isinstance(session, str) or not re.fullmatch(r"[0-9a-f]{12}", session):
            continue
        key = by_alias[session] if agent == "codex" and alias_counts[session] == 1 else (agent, session)
        record = records.setdefault(key, {
            "agent": agent, "session": session, "workspace": _workspace(row.get("project"), scanner=True),
            "selected_model": None, "status": "local_only", "receipts": [],
        })
        if model := _model(row.get("model")):
            models = record.setdefault("observed_models", [])
            if model not in models and len(models) < 8:
                models.append(model)

    from live_request_events import read_lifecycle
    lifecycle, sources["magpie_lifecycle"] = read_lifecycle(home, now, {**PROVIDERS, "codex": PROVIDERS["chatgpt_oauth_pool"]})
    for key, requests in lifecycle.items():
        if key in records:
            records[key]["live_requests"] = requests

    from hermes_request_events import read_lifecycle as read_hermes_lifecycle
    hermes_events, sources["hermes_lifecycle"] = read_hermes_lifecycle(home, now)
    for key, requests in hermes_events.items():
        if key in records:
            records[key].setdefault("live_requests", []).extend(requests)

    for record in records.values():
        if record.get("live_requests"):
            record["live_requests"].sort(key=lambda row: row.get("at") or "", reverse=True)

    return {
        "version": VERSION, "window_days": DAYS, "sources": sources,
        "sessions": sorted(records.values(), key=lambda r: (
            not bool(r["receipts"]), r["agent"], r["workspace"] or "", r["session"],
        )),
    }
