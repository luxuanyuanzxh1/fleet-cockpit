"""Read Magpie's local in-flight requests without exposing request or session IDs."""
from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import subprocess
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path
from typing import Any

from monitor_usage import _opaque
from model_gateway_runtime import BASE_URL

URL = BASE_URL + "/v1/magpie/concurrency"
MAX_BYTES = 1024 * 1024
AGENTS = frozenset(("codex", "claude", "hermes", "workbuddy", "gemini", "opencode", "dsh", "codebuddy", "openclaw", "trae", "grok", "copilot", "pi", "cursor"))
PHASES = frozenset(("slot", "rpm", "upstream"))
ROUTE_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_+.:/-]{0,119}")
ROUTE_SECRET_PREFIXES = ("sk-", "ghp_", "xox", "aiza", "bearer ")
VISIBLE_PROVIDERS = frozenset(("codex", "qinglan", "fandai-gemini"))


def _read_concurrency() -> dict[str, Any]:
    with urllib.request.urlopen(URL, timeout=1.5) as response:
        payload = response.read(MAX_BYTES + 1)
    if len(payload) > MAX_BYTES:
        raise ValueError("response too large")
    data = json.loads(payload)
    if not isinstance(data, dict) or not isinstance(data.get("active"), list):
        raise ValueError("invalid concurrency response")
    return data


def _safe_route_token(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    token = value.strip()
    if not token or "://" in token or not ROUTE_TOKEN_RE.fullmatch(token):
        return None
    if token.lower().startswith(ROUTE_SECRET_PREFIXES):
        return None
    return token


def read_route_activity(now: dt.datetime) -> dict[str, Any]:
    """Aggregate in-flight Magpie requests by public route dimensions.

    The concurrency endpoint contains session IDs and request IDs. They stay
    inside this module; callers only receive route counts needed by the UI.
    """
    try:
        data = _read_concurrency()
    except urllib.error.HTTPError as exc:
        return {"source": "missing" if exc.code == 404 else "unreadable", "routes": []}
    except (OSError, ValueError, TypeError):
        return {"source": "unreadable", "routes": []}

    counts: dict[tuple[str, str, str], int] = {}
    for row in data["active"][:500]:
        if not isinstance(row, dict):
            continue
        agent = _safe_route_token(row.get("agent"))
        provider = _safe_route_token(row.get("provider"))
        model = _safe_route_token(row.get("model"))
        if agent not in AGENTS or not provider or not model:
            continue
        prefix = (agent, provider, model)
        counts[prefix] = counts.get(prefix, 0) + 1

    routes: list[dict[str, Any]] = [
        {"app_type": agent, "provider_id": provider, "model": model, "count": count}
        for (agent, provider, model), count in counts.items()
    ]
    routes.sort(key=lambda row: (-int(row["count"]), str(row["provider_id"]), str(row["app_type"]), str(row["model"])))
    return {
        "source": "ok",
        "observed_at": now.astimezone(now.tzinfo).isoformat(timespec="seconds"),
        "routes": routes,
    }


def _workbuddy_running() -> bool:
    return subprocess.run(
        ["/usr/bin/pgrep", "-f", r"/WorkBuddy[.]app/Contents/MacOS/Electron( |$)"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=0.5, check=False,
    ).returncode == 0


def read_client_tasks(home: Path) -> dict[str, int]:
    db = home / ".workbuddy/workbuddy.db"
    if not db.is_file():
        return {}
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.25)) as conn:
            count, = conn.execute("""
                SELECT COUNT(*) FROM sessions WHERE status = 'working' AND deleted_at IS NULL
                AND (transport = 'local' OR transport IS NULL)
                """).fetchone()
        if count and _workbuddy_running():
            return {"workbuddy": count}
    except (sqlite3.Error, OSError, subprocess.TimeoutExpired):
        pass
    return {}


def sample_route_activity(now: dt.datetime, home: Path) -> dict[str, Any]:
    from harness_task_hooks import read_tasks
    from workspace_routes import hermes_turn_leases

    running, waiting = read_tasks(home, now.timestamp())
    leases, _ = hermes_turn_leases(home, now)
    if leases:
        running["hermes"] = len(leases)
    running.update(read_client_tasks(home))
    return {**read_route_activity(now), "observed_at": now.isoformat(timespec="seconds"),
            "client_tasks": dict(running), "client_waiting": dict(waiting)}


def read_recent_provider_receipts(path: Path, now: dt.datetime) -> list[dict[str, Any]]:
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            offset = max(0, size - 128 * 1024)
            stream.seek(offset)
            if offset:
                stream.readline(128 * 1024)
            lines = stream.read(128 * 1024).splitlines()
    except OSError:
        return []
    latest: dict[str, tuple[dt.datetime, dict[str, Any]]] = {}
    for line in lines:
        try:
            row = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(row, dict) or row.get("handed_on") is True:
            continue
        provider, code = row.get("provider"), row.get("status")
        if not isinstance(provider, str) or provider not in VISIBLE_PROVIDERS or type(code) is not int or not 200 <= code <= 599 or code == 499:
            continue
        try:
            stamp = dt.datetime.fromisoformat(str(row.get("t")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if stamp.tzinfo is None or not -5 <= (now - stamp).total_seconds() <= 86400:
            continue
        if provider not in latest or stamp >= latest[provider][0]:
            state = "err" if code >= 500 or (code < 400 and row.get("err")) else "warn" if code >= 400 else "ok"
            latest[provider] = (stamp, {"provider_id": provider, "status_code": code, "state": state,
                                        "observed_at": stamp.isoformat(timespec="seconds")})
    return [latest[provider][1] for provider in sorted(latest)]


def merge_route_activity(book: Any, mini: Any, now: dt.datetime) -> dict[str, Any]:
    sources = {}
    mini_receipts: list[dict[str, Any]] = []
    counts: dict[tuple[str, str, str], dict[str, int]] = {}
    tasks: dict[str, dict[str, int]] = {}
    waiting: dict[str, dict[str, int]] = {}
    for host, snapshot in (("book", book), ("mini", mini)):
        sources[host] = "unavailable"
        if not isinstance(snapshot, dict):
            continue
        try:
            stamp = dt.datetime.fromisoformat(str(snapshot.get("observed_at")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if stamp.tzinfo is None or not -5 <= (now - stamp).total_seconds() <= 8:
            continue
        for key, target in (("client_tasks", tasks), ("client_waiting", waiting)):
            native = snapshot.get(key)
            if isinstance(native, dict):
                for agent, count in native.items():
                    if agent in AGENTS and type(count) is int and 0 < count <= 500:
                        target.setdefault(agent, {})[host] = count
        rows = snapshot.get("routes")
        if snapshot.get("source") != "ok" or not isinstance(rows, list):
            continue
        sources[host] = "ok"
        if host == "mini" and isinstance(receipts := snapshot.get("provider_receipts"), list):
            mini_receipts = receipts
        for row in rows[:500]:
            if not isinstance(row, dict):
                continue
            agent, provider, model = (_safe_route_token(row.get(field)) for field in ("app_type", "provider_id", "model"))
            count = row.get("count")
            if agent is not None and agent in AGENTS and provider and model and type(count) is int and 0 < count <= 500:
                counts.setdefault((agent, provider, model), {})[host] = count
    routes: list[dict[str, Any]] = [
        {"app_type": agent, "provider_id": provider, "model": model, "count": sum(hosts.values()), "hosts": hosts}
        for (agent, provider, model), hosts in counts.items()
    ]
    routes.sort(key=lambda row: (-row["count"], row["provider_id"], row["app_type"], row["model"]))
    return {"source": "ok" if "ok" in sources.values() else "unreadable", "sources": sources,
            "observed_at": now.isoformat(timespec="seconds"), "routes": routes,
            "client_tasks": [{"app_type": agent, "count": sum(hosts.values()), "hosts": hosts}
                             for agent, hosts in sorted(tasks.items())],
            "client_waiting": [{"app_type": agent, "count": sum(hosts.values()), "hosts": hosts}
                               for agent, hosts in sorted(waiting.items())],
            "mini_provider_receipts": mini_receipts}


def read_lifecycle(home, now: dt.datetime, providers: dict[str, str] | None = None) -> tuple[dict[tuple[str, str], list[dict]], str]:
    del home
    try:
        data = _read_concurrency()
    except urllib.error.HTTPError as exc:
        return {}, "missing" if exc.code == 404 else "unreadable"
    except (OSError, ValueError, TypeError):
        return {}, "unreadable"
    grouped: dict[tuple[str, str], list[dict]] = {}
    for row in data["active"][:500]:
        if not isinstance(row, dict):
            continue
        agent, session, request_id = row.get("agent"), row.get("session"), row.get("id")
        if not isinstance(agent, str) or agent not in AGENTS or not isinstance(session, str) or not 0 < len(session) <= 512:
            continue
        if type(request_id) is not int or request_id < 0:
            continue
        stamp = row.get("started")
        if not isinstance(stamp, str):
            continue
        try:
            date = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            continue
        if date.tzinfo is None or (date - now).total_seconds() > 5:
            continue
        model = row.get("model")
        if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_+.:/-]{0,119}", model) or "://" in model or model.lower().startswith(("sk-", "ghp_", "xox", "aiza")):
            model = None
        provider_value = row.get("provider")
        provider = provider_value if isinstance(provider_value, str) else ""
        known_provider = (providers or {}).get(provider)
        raw_phase = row.get("phase")
        phase = raw_phase if isinstance(raw_phase, str) and raw_phase in PHASES else None
        grouped.setdefault((agent, _opaque(session)), []).append({
            "request": _opaque(str(request_id)), "status": "started", "phase": phase,
            "gateway_model": model, "provider": known_provider,
            "provider_ref": _opaque(provider) if provider and not known_provider else None,
            "at": date.astimezone(now.tzinfo).isoformat(timespec="seconds"),
        })
    return grouped, "ok"
