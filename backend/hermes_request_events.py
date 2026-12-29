"""Read redacted local Hermes API receipts; never infer a route from a lease."""
import datetime as dt
import json
import os
import re

MAX_AGE = 1800
ACTIVE_EVIDENCE_SECONDS = 120
HEX = re.compile(r"^[0-9a-f]{12}$")


def read_lifecycle(home, now):
    directory = home / "Library/Application Support/DualMacAgents/hermes-route-observer"
    if not directory.is_dir():
        return {}, "missing"
    grouped = {}
    try:
        ready = False
        for marker in directory.glob("ready-*"):
            match = re.fullmatch(r"ready-([1-9][0-9]{0,9})", marker.name)
            if not match or marker.is_symlink() or not marker.is_file():
                continue
            try:
                os.kill(int(match.group(1)), 0)
                ready = True
                break
            except (ProcessLookupError, PermissionError, OverflowError):
                continue
        files = list(directory.glob("*.json"))[:500]
        for path in files:
            try:
                if not HEX.fullmatch(path.stem) or path.is_symlink() or path.stat().st_size > 4096:
                    continue
                row = json.loads(path.read_text(encoding="utf-8"))
                sid, request = row.get("session"), row.get("request")
                start, updated, pid = row.get("started_at"), row.get("updated_at"), row.get("pid")
                if not isinstance(sid, str) or not HEX.fullmatch(sid) or request != path.stem:
                    continue
                if type(start) not in (int, float) or type(updated) not in (int, float) or type(pid) is not int or pid <= 0:
                    continue
                if not now.timestamp() - MAX_AGE <= updated <= now.timestamp() + 5 or not 0 < start <= updated + 5:
                    continue
                status = row.get("status")
                if status not in ("started", "completed", "failed"):
                    continue
                if status == "started":
                    if not ready or now.timestamp() - updated > ACTIVE_EVIDENCE_SECONDS:
                        status = "unknown"
                    else:
                        try:
                            os.kill(pid, 0)
                        except (ProcessLookupError, PermissionError):
                            status = "unknown"
                from workspace_routes import _model, PROVIDERS
                provider = row.get("provider_ref")
                provider_key = row.get("provider_key")
                provider_label = PROVIDERS.get(provider_key) if isinstance(provider_key, str) else None
                event = {"request": request, "status": status, "provider": provider_label,
                         "phase": "preflight" if status == "started" else None,
                         "provider_ref": provider if isinstance(provider, str) and HEX.fullmatch(provider) else None,
                         "gateway_model": _model(row.get("gateway_model")),
                         "served_model": _model(row.get("served_model")) if status == "completed" else None,
                         "at": dt.datetime.fromtimestamp(updated, now.tzinfo).isoformat(timespec="seconds")}
                grouped.setdefault(("hermes", sid), []).append(event)
            except (OSError, ValueError, TypeError, AttributeError, OverflowError):
                continue
    except OSError:
        return {}, "unreadable"
    for requests in grouped.values():
        requests.sort(key=lambda row: row["at"], reverse=True)
    return grouped, "ok" if ready else "inactive"
