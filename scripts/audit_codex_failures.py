"""Read local Codex history and emit metadata only."""

import argparse
import collections
import contextlib
import datetime as dt
import hashlib
import json
import pathlib
import re
import shutil
import sqlite3
import subprocess

SHANGHAI = dt.timezone(dt.timedelta(hours=8))
UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", re.I)
SUMMARY_EVENTS = {
    "task_started", "turn_started", "task_complete", "task_completed", "turn_completed", "turn_complete",
    "turn_aborted", "task_aborted", "turn_failed", "task_failed", "error", "stream_error",
}
EVENT_MARKERS = tuple(f'"{event}"'.encode() for event in SUMMARY_EVENTS)
ERROR_SIGNALS = (
    ("quota", r"subscription_quota_exceeded|usage[_ -]limit|insufficient_quota|quota exhausted|额度.{0,8}耗尽"),
    ("context_or_compaction", r"compaction|context[_ -]length|context window|encrypted.content|previous_response_id"),
    ("auth", r"unauthori[sz]ed|invalid.{0,12}(api key|token)|authentication|re-?authenticate"),
    ("model_or_route", r"model.not.found|unsupported.model|does not support|no active upstream|provider.not.found"),
    ("transport", r"connection refused|connection reset|stream disconnected|error sending request|broken pipe|tls|eof|timed out|timeout|network"),
    ("rate_limit", r"rate.limit|too many requests|resource.exhausted"),
    ("request_shape", r"invalid request|invalid_request|bad request|schema|invalid argument"),
    ("app_environment", r"mcp|plugin|skill|sandbox|permission denied|worktree|working directory"),
    ("upstream_service", r"bad gateway|service unavailable|internal.server.error|overloaded|upstream"),
)
HTTP_STATUS = re.compile(r"(?i)(?:http[\s/_-]+(?:status|code)?[: =]*|status(?:_code| code)?[: =]+|unexpected status\s+|\()(4\d\d|5\d\d)\b")


def classify(text, status=None):
    text = text or ""
    match = HTTP_STATUS.search(text)
    code = int(match[1]) if status is None and match else status
    tags = [tag for tag, pattern in ERROR_SIGNALS if re.search(pattern, text, flags=re.I)]
    if not tags:
        defaults = {400: "request_shape", 401: "auth", 402: "quota", 403: "permission", 404: "model_or_route",
                    408: "transport", 429: "rate_limit"}
        tags = [defaults.get(code, "http_5xx" if code and code >= 500 else "unclassified")]
    return code, tags


def identifier(value):
    if not value:
        return None
    return hashlib.sha256(str(value).lower().encode()).hexdigest()[:16]


@contextlib.contextmanager
def database(path):
    if not path.is_file():
        yield None
    else:
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as connection:
            yield connection


@contextlib.contextmanager
def journal_lines(path):
    if path.suffix != ".zst":
        with path.open("rb") as stream:
            yield stream
    elif shutil.which("zstd"):
        with subprocess.Popen(["zstd", "-q", "-dc", "--", str(path)], stdout=subprocess.PIPE) as process:
            yield process.stdout
            if process.wait():
                raise OSError("journal decompression failed")
    else:
        from compression import zstd
        with zstd.open(path, "rb") as stream:
            yield stream


def capture_turns(codex):
    detected = {}
    journals = collections.Counter()
    owners = set()
    paths = {}
    with database(codex / "state_5.sqlite") as connection:
        if connection:
            for thread, rollout in connection.execute("SELECT id,rollout_path FROM threads"):
                owners.add(thread)
                if rollout:
                    physical = pathlib.Path(rollout)
                    if physical.is_file() and physical.resolve().is_relative_to(codex):
                        paths[physical] = thread
    for folder in ("sessions", "archived_sessions"):
        for pattern in ("*.jsonl", "*.jsonl.zst"):
            for path in (codex / folder).rglob(pattern):
                match = UUID.search(path.name)
                if match:
                    paths.setdefault(path, match[0])

    with database(codex / "thread_history_1.sqlite") as connection:
        if connection:
            for thread, turn, status, error, start in connection.execute(
                "SELECT thread_id,turn_id,status,error_json,started_at FROM thread_turns"
            ):
                if turn:
                    detected[thread, turn] = (status, error, start, "history_db")
    indexed = len(detected)
    readable_threads = set()
    for path, thread in paths.items():
        turns = {}
        last_turn = None
        try:
            with journal_lines(path) as stream:
                for raw in stream:
                    if not (b'"type":"event_msg"' in raw[:250] or b'"type": "event_msg"' in raw[:250]):
                        continue
                    if not any(marker in raw[:350] for marker in EVENT_MARKERS):
                        continue
                    try:
                        obj = json.loads(raw)
                    except (UnicodeError, ValueError):
                        journals["malformed_records"] += 1
                        continue
                    payload = obj.get("payload") or {}
                    kind = payload.get("type")
                    if kind not in SUMMARY_EVENTS:
                        continue
                    turn = payload.get("turn_id") or last_turn
                    if not turn:
                        journals["events_without_turn"] += 1
                        continue
                    last_turn = turn
                    old_status, old_error, onset, source = turns.get(turn, ("inProgress", None, obj.get("timestamp"), "journal"))
                    if kind in {"task_complete", "task_completed", "turn_completed", "turn_complete"}:
                        status = payload.get("status") or ("failed" if old_error else "completed")
                    elif kind in {"turn_aborted", "task_aborted"}:
                        status = "interrupted"
                    elif kind in {"turn_failed", "task_failed", "error"}:
                        status = "failed"
                        old_error = json.dumps(payload.get("error") or {
                            "message": payload.get("message"), "codexErrorInfo": payload.get("codex_error_info")
                        }, ensure_ascii=False)
                    else:
                        status = old_status
                    turns[turn] = (status, old_error, onset, source)
            journals["read"] += 1
            readable_threads.add(thread)
        except (OSError, ImportError, EOFError, ValueError):
            journals["unreadable"] += 1
        for turn, details in turns.items():
            key = (thread, turn)
            if key not in detected or detected[key][0] == "inProgress" and details[0] != "inProgress":
                detected[key] = details
    covered = {thread for thread, _ in detected} | readable_threads
    journals["files"] = len(paths)
    return detected, indexed, dict(journals), len(covered), len(owners), len(owners - covered)


def audit(home, host):
    codex = home / ".codex"
    turns, indexed, journals, coverage, registered, no_records = capture_turns(codex)
    outcomes = collections.Counter()
    turn_causes = collections.Counter()
    incident_threads = set()
    incidents = []
    for (thread, turn), (status, error, start, source) in sorted(turns.items()):
        outcomes[status] += 1
        if status != "failed":
            continue
        http, causes = classify(error)
        if isinstance(start, (int, float)):
            start = dt.datetime.fromtimestamp(start / 1000 if start > 100000000000 else start, SHANGHAI).isoformat()
        incident_threads.add(thread)
        turn_causes[causes[0]] += 1
        incidents.append({"thread": identifier(thread), "turn": identifier(turn), "started_at": start,
                          "source": source, "http": http, "class": causes[0], "signals": causes})

    proxy_status = collections.Counter()
    proxy_causes = collections.Counter()
    proxy_rows = []
    first = last = None
    with database(home / ".cc-switch/cc-switch.db") as conn:
        if conn:
            first, last = conn.execute("SELECT min(created_at),max(created_at) FROM proxy_request_logs "
                                       "WHERE app_type='codex' AND data_source='proxy'").fetchone()
            for req, provider, model, code, message, session, created in conn.execute(
                "SELECT request_id,provider_id,request_model,status_code,error_message,session_id,created_at "
                "FROM proxy_request_logs WHERE app_type='codex' AND data_source='proxy' AND status_code>=400 "
                "ORDER BY created_at,request_id"
            ):
                _, labels = classify(message, code)
                proxy_status[code] += 1
                proxy_causes[labels[0]] += 1
                proxy_rows.append({"request": identifier(req), "provider": identifier(provider),
                                   "session": identifier(session), "epoch": created, "status": code,
                                   "class": labels[0], "signals": labels})

    app_events = collections.Counter()
    with database(codex / "logs_2.sqlite") as conn:
        if conn:
            for level, message in conn.execute(
                "SELECT level,feedback_log_body FROM logs WHERE level IN ('WARN','ERROR')"
            ):
                _, signals = classify(message)
                app_events[f"{level}:{signals[0]}"] += 1
    return {
        "host": host, "as_of": dt.datetime.now(SHANGHAI).isoformat(),
        "registered_sessions": registered, "covered_sessions": coverage, "registered_without_source": no_records,
        "history_db_turns": indexed, "journals": journals, "turn_outcomes": dict(outcomes),
        "sessions_with_failed_turns": len(incident_threads), "failed_turn_causes": dict(turn_causes),
        "proxy_period_epoch": [first, last], "proxy_failures_by_status": dict(proxy_status),
        "proxy_causes": dict(proxy_causes), "app_log_events": dict(app_events),
        "failed_turns": incidents, "failed_proxy_requests": proxy_rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", choices=("Book", "Mini"))
    print(json.dumps(audit(pathlib.Path.home(), parser.parse_args().host), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
