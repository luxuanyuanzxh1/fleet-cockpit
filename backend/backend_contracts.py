"""Book's 15-minute health checks and credential-free catalog receipt (system Python 3.9)."""
import http.client
import datetime as dt
import json
from contextlib import closing
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from urllib.parse import urlencode

from model_gateway_runtime import PORT as GATEWAY_PORT

GEMINI_CATALOG_PATH = Path(__file__).resolve().parents[1] / "state/gemini-catalog-check.json"
GEMINI_GUARD = "http://127.0.0.1:21002/agy"
BUNDLED_CODEX = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
FLEET_APP = Path("/Applications/全设备中控台.app")
MAGPIE_FANDAI_MODELS = {
    "fandai-gemini/ccs-gemini/gemini-4-hydrogen",
    "fandai-gemini/ccs-gemini/gemini-4-neon",
}
MAGPIE_FANDAI_EXCLUDED = ("cursor", "grok", "grok-build", "grok-cli")
V2_SUMMARY_MAX_BYTES = 32 * 1024
V2_SIGNAL_STATES = frozenset({"pending", "fresh", "stale", "unavailable"})
V2_OPERATION_STATUSES = frozenset(
    {"accepted", "in_flight", "confirmed", "observed_match", "partial", "unknown", "rejected", "failed"}
)
V2_FORBIDDEN_PUBLIC_KEYS = frozenset(
    {
        "password",
        "secret",
        "token",
        "api_key",
        "otp",
        "otp_code",
        "verification_code",
        "raw_logs",
        "raw_body",
        "request_body",
        "cookie",
        "session_cookie",
        "headers",
        "authorization",
        "passphrase",
        "private_key",
        "credential",
        "credentials",
        "prompt",
        "messages",
        "transcript",
    }
)


def _validate_signal_envelope(signal):
    required = ("value", "unit", "source", "sampled_at", "fresh_until", "state")
    if not isinstance(signal, dict):
        return ["signal_not_dict"]
    errors = []
    for key in required:
        if key not in signal:
            errors.append(f"missing_signal_key:{key}")
    if signal.get("state") not in V2_SIGNAL_STATES:
        errors.append(f"invalid_signal_state:{signal.get('state')}")
    return errors


def _find_forbidden_keys(obj, prefix=""):
    hits = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            key_low = str(key).lower()
            if key_low in V2_FORBIDDEN_PUBLIC_KEYS:
                hits.append(f"{prefix}{key}")
            hits.extend(_find_forbidden_keys(value, f"{prefix}{key}."))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            hits.extend(_find_forbidden_keys(item, f"{prefix}[{idx}]."))
    return hits


def validate_v2_summary_contract(payload):
    """Validate the /api/v2/summary schema, signal envelopes, size cap, and privacy boundaries."""
    issues = []
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return {"ok": False, "issues": ["invalid_root_payload"]}
    for key in ("epoch", "cursor", "generated_at", "devices", "tasks", "gateway", "incidents", "recent_actions"):
        if key not in payload:
            issues.append(f"missing_root_key:{key}")
    if not isinstance(payload.get("epoch"), str) or not payload["epoch"]:
        issues.append("invalid_epoch")
    if not isinstance(payload.get("cursor"), int) or isinstance(payload.get("cursor"), bool) or payload["cursor"] < 0:
        issues.append("invalid_cursor")
    devices = payload.get("devices")
    if not isinstance(devices, dict) or not {"book", "mini"}.issubset(devices.keys()):
        issues.append("missing_dual_devices")
    else:
        for host in ("book", "mini"):
            dev = devices.get(host)
            if not isinstance(dev, dict) or not isinstance(dev.get("metrics"), dict):
                issues.append(f"invalid_device:{host}")
                continue
            for metric_name, sig in dev["metrics"].items():
                for err in _validate_signal_envelope(sig):
                    issues.append(f"{host}.{metric_name}:{err}")
    gw = payload.get("gateway")
    if isinstance(gw, dict) and "today_cost_usd" in gw:
        for err in _validate_signal_envelope(gw["today_cost_usd"]):
            issues.append(f"gateway.today_cost_usd:{err}")
    raw_bytes = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    if raw_bytes > V2_SUMMARY_MAX_BYTES:
        issues.append(f"summary_too_large:{raw_bytes}")
    for leaked in _find_forbidden_keys(payload):
        issues.append(f"forbidden_public_key:{leaked}")
    return {"ok": not issues, "bytes": raw_bytes, "issues": issues}


def validate_v2_device_detail_contract(payload, expected_host):
    """Validate /api/v2/devices/{host} projection schema and privacy boundaries."""
    issues = []
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return {"ok": False, "issues": ["invalid_root_payload"]}
    dev = payload.get("device")
    if not isinstance(dev, dict) or dev.get("host") != expected_host:
        issues.append("host_mismatch")
    else:
        if not isinstance(dev.get("reachability"), dict):
            issues.append("missing_reachability")
        if not isinstance(dev.get("metrics"), dict):
            issues.append("missing_metrics")
        else:
            for metric_name, sig in dev["metrics"].items():
                for err in _validate_signal_envelope(sig):
                    issues.append(f"{expected_host}.{metric_name}:{err}")
    for leaked in _find_forbidden_keys(payload):
        issues.append(f"forbidden_public_key:{leaked}")
    return {"ok": not issues, "issues": issues}


def _parse_iso_epoch(raw):
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.timestamp()
    except ValueError:
        return None


def inspect_port_listeners(port):
    """Strictly read-only deterministic listener inspection via lsof (zero mutation)."""
    lsof_bin = shutil.which("lsof") or "/usr/sbin/lsof"
    if not Path(lsof_bin).is_file():
        return {"ok": False, "reason": "lsof_unavailable", "listeners": []}
    try:
        proc = subprocess.run(
            [lsof_bin, "-nP", f"-iTCP:{int(port)}", "-sTCP:LISTEN", "-Fpc"],
            capture_output=True,
            text=True,
            timeout=4,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return {"ok": False, "reason": "lsof_failed", "listeners": []}
    listeners = []
    cur_pid = None
    cur_cmd = ""
    for line in (proc.stdout or "").splitlines():
        if line.startswith("p"):
            if cur_pid is not None:
                listeners.append({"pid": cur_pid, "command": cur_cmd})
            pid_str = line[1:].strip()
            cur_pid = int(pid_str) if pid_str.isdigit() else None
            cur_cmd = ""
        elif line.startswith("c"):
            cur_cmd = line[1:].strip()
    if cur_pid is not None:
        listeners.append({"pid": cur_pid, "command": cur_cmd})
    dedup = []
    seen = set()
    for row in listeners:
        if row["pid"] not in seen:
            seen.add(row["pid"])
            dedup.append(row)
    return {"ok": True, "listeners": dedup}


def check_v2_runtime_and_ports_contract(
    *,
    cockpit_port=20002,
    gateway_port=21003,
    magpie_port=3425,
    reader=None,
    port_inspector=None,
    now_ts=None,
    heartbeat_max_age_sec=120.0,
    history_latency_max_ms=2000.0,
    pending_op_max_age_sec=300.0,
):
    """Zero-token, read-only deterministic check for v2 runtime, operations, and 20002/21003/3425 ownership."""
    read_fn = reader or _read
    inspect_fn = port_inspector or inspect_port_listeners
    now = float(now_ts) if now_ts is not None else dt.datetime.now(tz=dt.timezone.utc).timestamp()
    issues = []
    report = {
        "status": "ok",
        "skipped": False,
        "summary_checked": False,
        "operations_checked": False,
        "ports": {},
        "issues": issues,
    }

    # 1. Port ownership checks (read-only, deterministic)
    port_pids = {}
    for label, port in (("cockpit", cockpit_port), ("gateway", gateway_port), ("magpie", magpie_port)):
        info = inspect_fn(port)
        listeners = info.get("listeners") if isinstance(info, dict) and isinstance(info.get("listeners"), list) else []
        pids = sorted({int(item["pid"]) for item in listeners if isinstance(item, dict) and isinstance(item.get("pid"), int)})
        port_pids[label] = pids
        report["ports"][str(port)] = {
            "role": label,
            "inspected": bool(isinstance(info, dict) and info.get("ok")),
            "pids": pids,
            "commands": [str(item.get("command") or "") for item in listeners if isinstance(item, dict)],
        }
        if len(pids) > 1:
            issues.append(f"port_multiple_listeners:{port}")

    cockpit_pids = set(port_pids.get("cockpit") or [])
    gateway_pids = set(port_pids.get("gateway") or [])
    magpie_pids = set(port_pids.get("magpie") or [])
    if gateway_pids and cockpit_pids:
        report["gateway_ownership"] = "embedded" if gateway_pids == cockpit_pids else "standalone"
    elif gateway_pids:
        report["gateway_ownership"] = "standalone"
    else:
        report["gateway_ownership"] = "not_listening"

    if magpie_pids and gateway_pids and magpie_pids == gateway_pids:
        issues.append("port_3425_shared_with_gateway")

    # 2. v2 summary read-only check (safely skip if running server has not upgraded to v2 yet)
    try:
        summary = read_fn(cockpit_port, "/api/v2/summary", timeout=4)
    except ValueError as exc:
        if str(exc) == "http_404":
            report["skipped"] = True
            report["status"] = "skipped_unupgraded"
            report["ok"] = not issues
            return report
        issues.append("v2_summary_unavailable")
        report["status"] = "degraded"
        report["ok"] = False
        return report
    except (OSError, http.client.HTTPException, TypeError, KeyError):
        issues.append("v2_summary_unavailable")
        report["status"] = "degraded"
        report["ok"] = False
        return report

    if isinstance(summary, dict) and summary.get("ok") is False and summary.get("reason") == "not_found":
        report["skipped"] = True
        report["status"] = "skipped_unupgraded"
        report["ok"] = not issues
        return report

    report["summary_checked"] = True
    summary_check = validate_v2_summary_contract(summary)
    if not summary_check["ok"]:
        issues.append("v2_summary_contract_invalid")

    # Sampling heartbeat check
    devices = summary.get("devices") if isinstance(summary, dict) and isinstance(summary.get("devices"), dict) else {}
    heartbeat_ages = {}
    for host in ("book", "mini"):
        dev = devices.get(host) if isinstance(devices.get(host), dict) else {}
        reach = dev.get("reachability") if isinstance(dev.get("reachability"), dict) else {}
        ts = _parse_iso_epoch(dev.get("last_success_at"))
        age = round(now - ts, 1) if ts is not None else None
        heartbeat_ages[host] = age
        if reach.get("device_online") is True:
            if age is None or age > heartbeat_max_age_sec:
                issues.append(f"sampling_heartbeat_stale:{host}")
    report["heartbeat_ages_sec"] = heartbeat_ages

    # History write latency & gaps
    hh = summary.get("history_health") if isinstance(summary, dict) and isinstance(summary.get("history_health"), dict) else {}
    report["history_health"] = {
        "has_gap": bool(hh.get("has_gap")),
        "write_failures": int(hh.get("write_failures") or 0),
        "dropped_samples": int(hh.get("dropped_samples") or 0),
        "last_write_latency_ms": hh.get("last_write_latency_ms"),
    }
    if hh.get("has_gap") is True or int(hh.get("write_failures") or 0) > 0 or int(hh.get("dropped_samples") or 0) > 0:
        issues.append("history_write_gap")
    lat_ms = hh.get("last_write_latency_ms")
    if isinstance(lat_ms, (int, float)) and not isinstance(lat_ms, bool) and lat_ms > history_latency_max_ms:
        issues.append("history_write_latency_high")

    # Event stream gap indicators
    stream_health = summary.get("stream_health") if isinstance(summary, dict) and isinstance(summary.get("stream_health"), dict) else {}
    if int(summary.get("event_gaps") or 0) > 0 or int(stream_health.get("gaps") or 0) > 0:
        issues.append("event_stream_gap")

    # 3. Operations read-only check (safely skip if server has not upgraded to B3 /api/v2/operations yet)
    try:
        ops_doc = read_fn(cockpit_port, "/api/v2/operations", timeout=4)
    except ValueError as exc:
        if str(exc) == "http_404":
            report["operations_status"] = "skipped_unupgraded"
            report["ok"] = not issues
            report["status"] = "ok" if report["ok"] else "degraded"
            return report
        issues.append("v2_operations_unavailable")
        report["ok"] = False
        report["status"] = "degraded"
        return report
    except (OSError, http.client.HTTPException, TypeError, KeyError):
        issues.append("v2_operations_unavailable")
        report["ok"] = False
        report["status"] = "degraded"
        return report

    if isinstance(ops_doc, dict) and ops_doc.get("ok") is False and ops_doc.get("reason") == "not_found":
        report["operations_status"] = "skipped_unupgraded"
        report["ok"] = not issues
        report["status"] = "ok" if report["ok"] else "degraded"
        return report

    report["operations_checked"] = True
    ops_list = ops_doc.get("operations") if isinstance(ops_doc, dict) and isinstance(ops_doc.get("operations"), list) else []
    seen_ids = set()
    dup_ids = []
    stale_pending = []
    invalid_ops = 0
    for rec in ops_list:
        if not isinstance(rec, dict):
            invalid_ops += 1
            continue
        if not validate_v2_operation_receipt(rec)["ok"]:
            invalid_ops += 1
        op_id = str(rec.get("op_id") or "")
        if op_id:
            if op_id in seen_ids:
                dup_ids.append(op_id)
            seen_ids.add(op_id)
        if rec.get("status") in ("unknown", "accepted", "in_flight"):
            op_ts = _parse_iso_epoch(rec.get("updated_at") or rec.get("observed_at"))
            if op_ts is not None and (now - op_ts) > pending_op_max_age_sec:
                stale_pending.append(op_id or "unknown")
    if dup_ids:
        issues.append("duplicate_operation_id")
    if stale_pending:
        issues.append("stale_pending_operations")
    if invalid_ops:
        issues.append("invalid_operation_receipt")
    report["operations_summary"] = {
        "count": len(ops_list),
        "duplicate_ids": dup_ids,
        "stale_pending_ids": stale_pending,
        "invalid_receipts": invalid_ops,
    }
    report["ok"] = not issues
    report["status"] = "ok" if report["ok"] else "degraded"
    return report


def validate_v2_operation_receipt(payload):
    """Validate /api/v2/operations/{op_id} receipt schema and privacy boundaries."""
    issues = []
    if not isinstance(payload, dict):
        return {"ok": False, "issues": ["invalid_receipt_payload"]}
    receipt = payload.get("operation") if isinstance(payload.get("operation"), dict) else payload
    for key in ("op_id", "action", "target", "status", "observed_at"):
        if not receipt.get(key):
            issues.append(f"missing_operation_key:{key}")
    if receipt.get("status") not in V2_OPERATION_STATUSES:
        issues.append(f"invalid_operation_status:{receipt.get('status')}")
    rev = receipt.get("resource_revision")
    if rev is not None and (not isinstance(rev, int) or isinstance(rev, bool) or rev < 0):
        issues.append("invalid_resource_revision")
    for leaked in _find_forbidden_keys(payload):
        issues.append(f"forbidden_public_key:{leaked}")
    return {"ok": not issues, "issues": issues}


def check_installed_window_close(app=FLEET_APP):
    check = app / "Contents/Helpers/FleetWindowCloseCheck"
    if not check.is_file():
        return {"ok": False, "status": "not_packaged"} if app.is_dir() else {"ok": None, "status": "not_installed"}
    try:
        for command in (["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], [str(check)]):
            subprocess.run(command, check=True, timeout=5, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return {"ok": False, "status": "failed"}
    return {"ok": True, "status": "passed"}


def record_gemini_models(names):
    models = sorted(set(names))
    if any(not isinstance(name, str) or not re.fullmatch(r"(?!sk-|ghp_|xox[bp]-|AIza)[A-Za-z0-9][A-Za-z0-9_.-]{0,154}", name)
           for name in models):
        raise ValueError("invalid_model_id")
    snapshot = {"provider": "fandai", "guard": GEMINI_GUARD, "models": models,
                "observed_at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}
    GEMINI_CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=GEMINI_CATALOG_PATH.parent, delete=False) as output:
        path = Path(output.name)
        try:
            json.dump(snapshot, output, ensure_ascii=False, indent=2)
            output.flush()
            path.replace(GEMINI_CATALOG_PATH)
        finally:
            path.unlink(missing_ok=True)
    return snapshot


def _read(port, path, headers=None, timeout=12):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", path, headers={"Accept": "application/json", **(headers or {})})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("http_" + str(response.status))
        return json.load(response)
    finally:
        conn.close()


def check_magpie_fandai_lists():
    matches = {}
    for agent in ("codex", *MAGPIE_FANDAI_EXCLUDED):
        rows = _read(GATEWAY_PORT, f"/agent/{agent}/v1/models", timeout=3)["data"]
        if not isinstance(rows, list) or not all(isinstance(row, dict) and isinstance(row.get("id"), str) for row in rows):
            raise ValueError("invalid_magpie_catalog")
        matches[agent] = MAGPIE_FANDAI_MODELS.intersection(row["id"] for row in rows)
    missing = sorted(MAGPIE_FANDAI_MODELS - matches["codex"])
    leaked = [agent for agent in MAGPIE_FANDAI_EXCLUDED if matches[agent]]
    return {"ok": not missing and not leaked, "missing_codex": missing, "leaked_agents": leaked}


def check_codex_gemini_picker(db_path, configured, granted):
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        served = {row[0] for row in db.execute(
            "SELECT DISTINCT model FROM proxy_request_logs WHERE app_type='codex' AND provider_id='fandai' "
            "AND request_model='ccs-gemini/' || model AND status_code=200 AND output_tokens>0"
        )}
    verified = served.intersection(configured, granted)
    # The desktop and the shell can ship different Codex versions and different built-in catalogs.
    process = subprocess.run([BUNDLED_CODEX, "debug", "models"], cwd=Path.home(), timeout=8, check=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    models = json.loads(process.stdout)["models"]
    if not isinstance(models, list) or not all(isinstance(row, dict) and isinstance(row.get("slug"), str)
                                               for row in models):
        raise ValueError("invalid_codex_model_catalog")
    visible = {row["slug"].removeprefix("ccs-gemini/") for row in models
               if row["slug"].startswith("ccs-gemini/") and row.get("visibility") == "list"}
    return {"verified": sorted(verified), "visible": sorted(visible), "missing": sorted(verified - visible)}


def check_backend_contracts():
    issues = []
    result = {}
    try:
        state = _read(20002, "/api/sleepless")
        system = state["power"]["sleep_disabled"]
        label = state["lid_label"]
        expected = {True: "已开", False: "已关", None: "未知"}[system]
        if expected not in label or state.get("lid_restore_pending"):
            issues.append("lid_state_or_restore")
        result["sleep_disabled"] = system
        result["lid_setting_owned"] = bool(state.get("lid_pmset_applied"))
    except (KeyError, TypeError, ValueError, OSError, http.client.HTTPException):
        issues.append("lid_status_unavailable")
    try:
        snapshot = _read(20002, "/api/magpie")
        if not snapshot.get("ok"):
            raise ValueError("providers_unavailable")
        if snapshot.get("engine") == "magpie":
            try:
                fandai_lists = check_magpie_fandai_lists()
                result["magpie_fandai_lists"] = fandai_lists
                if not fandai_lists["ok"]:
                    issues.append("magpie_fandai_model_visibility")
            except (KeyError, TypeError, ValueError, OSError, http.client.HTTPException):
                issues.append("magpie_fandai_catalogue_unavailable")
            skills = snapshot.get("skills")
            installed = (snapshot.get("skill_inventory") or {}).get("installed")
            local_skill_exists = any(p.is_file() for p in (Path.home() / ".codex/skills").glob("*/SKILL.md"))
            skill_index_ok = (
                isinstance(skills, list)
                and (snapshot.get("summary") or {}).get("skills_total") == len(skills)
                and installed == sum(bool(row.get("sources")) for row in skills if isinstance(row, dict))
                and (not local_skill_exists or bool(installed))
            )
            result["skill_inventory"] = skill_index_ok
            if not skill_index_ok:
                issues.append("local_skill_inventory_missing")
        current = next((p for p in snapshot["providers"] if p["app_type"] == "gemini" and p["is_current"]), {})
        expected = set(current.get("route_models", []))
        # Verify the owner's existing local guard directly, using only the key configured for that exact endpoint.
        if current.get("id") == "fandai" and current.get("base_host") == "http://127.0.0.1:21002":
            db_path = Path.home() / ".cc-switch/cc-switch.db"
            with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                record = db.execute("SELECT settings_config FROM providers WHERE app_type='gemini' AND id='fandai' AND is_current=1").fetchone()
            env = json.loads(record[0])["env"] if record else {}
            if env.get("GOOGLE_GEMINI_BASE_URL", "").rstrip("/") != GEMINI_GUARD:
                raise ValueError("configured_guard_changed")
            key = env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY")
            if not key:
                raise ValueError("no_native_key_configured")
            if not expected or current.get("default_model") not in expected:
                issues.append("gemini_missing_configuration")
            found, tokens = set(), set()
            path = "/agy/v1beta/models?pageSize=1000"
            while True:
                doc = _read(21002, path, {"x-goog-api-key": key})
                for row in doc["models"]:
                    name = row["name"]
                    if not isinstance(name, str) or not name.startswith("models/"):
                        raise ValueError("invalid_model_name")
                    found.add(name.removeprefix("models/"))
                token = doc.get("nextPageToken")
                if not token:
                    break
                if token in tokens or len(tokens) >= 10:
                    raise ValueError("model_list_pagination")
                tokens.add(token)
                path = "/agy/v1beta/models?" + urlencode({"pageSize": 1000, "pageToken": token})
            record_gemini_models(found)
            missing = expected - found
            checks = (current.get("generation_check") or {}).get("results", [])
            denied = {row["model"] for row in checks if row.get("http") == 403
                      and row.get("error") == "model_not_allowed"} & missing
            result["gemini"] = {"configured": len(expected), "listed": len(found), "missing": len(missing)}
            if denied:
                result["gemini"]["not_allowed"] = len(denied)
            if missing - denied or current.get("default_model") not in found:
                issues.append("gemini_catalogue_mismatch")
            codex = snapshot.get("live_state", {}).get("apps", {}).get("codex", {})
            if codex.get("attached") and codex.get("effective_mode") == "stack" and "fandai" in codex.get("stack_members", []):
                route = next((p for p in snapshot["providers"] if p["app_type"] == "codex" and p.get("id") == "fandai"), {})
                if route.get("base_host") == "http://127.0.0.1:21002":
                    try:
                        picker = check_codex_gemini_picker(db_path, route["configured_models"], found)
                        result["codex_gemini_picker"] = picker
                        if picker["missing"]:
                            issues.append("codex_picker_missing_verified_model")
                    except (KeyError, OSError, TypeError, ValueError, sqlite3.Error, subprocess.SubprocessError):
                        issues.append("codex_picker_unavailable")
        else:
            result["gemini"] = {"status": "guard_not_selected"}
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error, http.client.HTTPException):
        issues.append("gemini_catalogue_unavailable")
    try:
        network = _read(20002, "/api/network-hub", timeout=45)
        links = network["links_matrix"]
        if network["ok"] is not True or not isinstance(links, list) or not links or not all(
            isinstance(link, dict) and link.get("id") and link.get("status") for link in links
        ):
            raise ValueError("invalid_network_links")
        result["network_links"] = len(links)
    except (KeyError, TypeError, ValueError, OSError, http.client.HTTPException):
        issues.append("network_hub_unavailable")
        network = {}
    try:
        for link in ("tailscale", "thunderbolt"):
            history = _read(20002, f"/api/network/history?period=24h&link={link}", timeout=5)
            points = history["points"]
            if not (history["ok"] and history["link"] == link and len(points) == 24 and
                    all(all(key in row for key in ("time", "rx_bytes", "tx_bytes")) for row in points)):
                raise ValueError("history_contract_mismatch")
        result["network_history"] = True
    except (KeyError, TypeError, ValueError, OSError, http.client.HTTPException):
        issues.append("network_history_unavailable")
    try:
        quote = _read(20002, "/api/quant/quotes?symbols=000001.SZ", timeout=16)
        if quote["ok"] is not True or not isinstance(quote["rows"], list) or not isinstance(quote["missing"], list):
            raise ValueError("invalid_quote_response")
        if not quote["rows"] and "000001.SZ" not in quote["missing"]:
            raise ValueError("quote_unaccounted")
        result["quote_rows"] = len(quote["rows"])
    except (KeyError, TypeError, ValueError, OSError, http.client.HTTPException):
        issues.append("quote_service_unavailable")
    test_dir = Path(__file__).resolve().parents[1] / "tests"
    python = [sys.executable, "-IB"]
    node = shutil.which("node") or "/opt/homebrew/bin/node"
    for key, failure, command in (
        ("isolated_actions_ok", "action_dispatch_contract_failed", [*python, str(test_dir / "check_post_dispatch.py")]),
        ("mini_write_contract_ok", "mini_write_contract_failed",
         [*python, str(test_dir / "test_monitor_transport.py"), "TransportTests"]),
        ("network_history_contract_ok", "network_history_contract_failed",
         [*python, str(test_dir / "test_network_history.py")]),
        ("magpie_receipt_contract_ok", "magpie_receipt_contract_failed", [*python, str(test_dir / "test_magpie_trace_source.py")]),
        ("frontend_receipt_contract_ok", "frontend_receipt_contract_failed",
         [node, "--test", str(test_dir / "test_web_action_contracts.cjs")]),
    ):
        try:
            subprocess.run(command, check=True, timeout=10,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            result[key] = True
        except (OSError, subprocess.SubprocessError):
            result[key] = False
            issues.append(failure)
    native_close = check_installed_window_close()
    result["native_window_close"] = native_close
    if native_close["ok"] is False:
        issues.append("native_window_close_contract_failed")
    if "transport" in network:
        try:
            monitor = _read(20002, "/api/monitor/health", timeout=22)
            result["monitor"] = monitor
            links = monitor["links"]
            if not links.get("tailscale_ssh", {}).get("ok"):
                issues.append("mini_tailscale_ssh_unavailable")
            if network.get("book_wifi", {}).get("thunderbolt_up") and not links.get("thunderbolt_ssh", {}).get("ok"):
                issues.append("mini_thunderbolt_ssh_unavailable")
            if not all(row.get("time") and not row.get("stale") and row.get("gateway") == row.get("scanner") == "ok"
                       for row in (monitor["devices"]["book"], monitor["devices"]["mini"])):
                issues.append("dual_mac_usage_stale")
        except (KeyError, TypeError, ValueError, OSError, http.client.HTTPException):
            issues.append("dual_mac_monitor_unavailable")
        try:
            fan = _read(20002, "/api/fan/state", timeout=16)["mini"]
            route = fan.get("transport")
            ok = fan.get("ok") is True and fan.get("writable") is True and route in ("thunderbolt", "tailscale_ssh")
            result["mini_fan"] = {"ok": ok, "transport": route if ok else None}
            if not ok:
                issues.append("mini_fan_control_unavailable")
        except (KeyError, TypeError, ValueError, OSError, http.client.HTTPException):
            issues.append("mini_fan_control_unavailable")
    return {"ok": not issues, "reason": ", ".join(issues) or "ok", **result}
