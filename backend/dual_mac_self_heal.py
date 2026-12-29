#!/usr/bin/env python3
"""Zero-token deterministic dual-Mac self-healing watchdog.

Runs every 15 minutes via LaunchAgent `local.dual-mac-self-heal` on both MacBook and Mac mini:
1. Probes core local ports/services and kickstarts dead whitelisted LaunchAgents.
2. Rotates oversized logs (>20 MB) in-place (copytruncate, keeping last 2,000 lines, preserving open FDs).
3. Monitors MacBook free disk (<150 GB) and Mac mini memory pressure (>=88% used) / disk (<50 GB).
4. Writes structured state to ~/Library/Application Support/DualMacAgents/self-heal-status.json.
5. Sends rate-limited Feishu alert (max 1 per 4h per issue) ONLY on unrecoverable failures.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import http.client
import json
import os
import pathlib
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from typing import Any

import magpie_control


HOME = pathlib.Path.home()
STATE_DIR = HOME / "Library/Application Support/DualMacAgents"
STATUS_FILE = STATE_DIR / "self-heal-status.json"
ALERT_STATE_FILE = STATE_DIR / "self-heal-alert-state.json"
PORT_AUDIT_CACHE_FILE = STATE_DIR / "port-audit-cache.json"
FEISHU_HUB_TARGET = os.environ.get("FLEET_NOTIFICATION_TARGET", "")
MINI_HERMES_BIN = os.environ.get("FLEET_PEER_HERMES", "hermes")
PORT_GUARD_BIN = HOME / ".local/bin/port-guard"
BREW_CACHE_THRESHOLD_BYTES = 500 * 1024 * 1024  # 500 MB

# 供应商注册表：21003 网关、用量统计、请求日志、基准数据都从这里读 providers。
# Magpie 升级会在 ~/.cc-switch 里清理旧 CC Switch 数据，把 cc-switch.db 一起删掉，
# 表现就是 21003 回 "No active upstream provider configured"（503），全链路断流。
CCS_DB = HOME / ".cc-switch/cc-switch.db"
CCS_RECOVERY_DIRS = (
    (pathlib.Path.home() / "Desktop/Workspace/projects/project-0073-全设备与AI集群总控台/.migration-backup"),
    STATE_DIR / "ccswitch_cockpit_backups",
)
CCS_MIN_PROVIDERS = 1

LOG_MAX_BYTES = 20 * 1024 * 1024  # 20 MB
LOG_KEEP_LINES = 2000
ALERT_COOLDOWN_SECONDS = 4 * 3600  # 4 hours

BOOK_SERVICE_PROBES: list[dict[str, Any]] = [
    {"name": "总控台主服务", "host": "127.0.0.1", "port": 20002, "launchd_label": "local.dual-mac-fleet-cockpit"},
    {"name": "反代 Gemini 上传加速中继", "host": "127.0.0.1", "port": 21002, "launchd_label": "local.dual-mac-fandai-guard"},
    {"name": "睿盘行情隧道", "host": "127.0.0.1", "port": 8794, "launchd_label": "org.example.ruipan.realtime-tunnel"},
    {"name": "WeFlow 跨机隧道", "host": "127.0.0.1", "port": 5031, "launchd_label": "local.dual-mac-weflow-tunnel"},
    {"name": "WeFlow 网页入口", "host": "127.0.0.1", "port": 20001, "launchd_label": "local.dual-mac-weflow-web"},
    {"name": "双机 Agent 桥接", "host": "127.0.0.1", "port": 15722, "launchd_label": "local.dual-mac-agents"},
    {"name": "Magpie 网关", "host": "127.0.0.1", "port": magpie_control.MAGPIE_PORT, "launchd_label": None, "engine": "magpie"},
    {"name": "CLIProxyAPI 网关", "host": "127.0.0.1", "port": 8317, "launchd_label": None},
]

MINI_SERVICE_PROBES: list[dict[str, Any]] = [
    {"name": "Mini 遥测探针", "host": "192.0.2.11", "port": 21001, "launchd_label": "local.dual-mac-fleet-probe"},
    {"name": "反代 Gemini 上传加速中继", "host": "127.0.0.1", "port": 21002, "launchd_label": "local.dual-mac-fandai-guard"},
    {"name": "StockDB 只读服务", "host": "127.0.0.1", "port": 17989, "launchd_label": "local.dual-mac-stockdb-reader"},
    {"name": "WeFlow Mini 中控", "host": "127.0.0.1", "port": 21000, "launchd_label": "local.dual-mac-weflow-control"},
    {"name": "Hermes 24h 网关", "host": None, "port": None, "launchd_label": "ai.hermes.gateway", "require_pid": True},
    {"name": "睿盘实时 Hub", "host": "127.0.0.1", "port": 8794, "launchd_label": None},
    {"name": "WeFlow 读库服务", "host": "127.0.0.1", "port": 5031, "launchd_label": None},
    {"name": "CLIProxyAPI 网关", "host": "127.0.0.1", "port": 8317, "launchd_label": None},
]

WHITELIST_KICKSTART = {
    "local.dual-mac-fleet-cockpit",
    "local.dual-mac-fandai-guard",
    "org.example.ruipan.realtime-tunnel",
    "local.dual-mac-weflow-tunnel",
    "local.dual-mac-weflow-web",
    "local.dual-mac-agents",
    "local.dual-mac-fleet-probe",
    "local.dual-mac-stockdb-reader",
    "local.dual-mac-weflow-control",
    "ai.hermes.gateway",
}


def detect_host_role() -> str:
    return "mini" if "mini" in socket.gethostname().lower() else "book"


def tcp_alive(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def launchd_pid(label: str) -> int | None:
    try:
        p = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=5)
        for line in p.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) >= 3 and parts[2].strip() == label:
                pid_str = parts[0].strip()
                return int(pid_str) if pid_str.isdigit() else None
    except Exception:
        pass
    return None


def kickstart_label(label: str) -> tuple[bool, str]:
    if label not in WHITELIST_KICKSTART:
        return False, "not_whitelisted"
    plist = HOME / "Library/LaunchAgents" / f"{label}.plist"
    uid = os.getuid()
    target = f"gui/{uid}/{label}"
    args = ["launchctl", "kickstart"]
    if label != "local.dual-mac-fleet-cockpit":
        args.append("-k")
    try:
        p = subprocess.run([*args, target], capture_output=True, text=True, timeout=12)
        if p.returncode == 0:
            return True, "kickstarted"
        if plist.is_file():
            b = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(plist)], capture_output=True, text=True, timeout=12)
            if b.returncode == 0:
                return True, "bootstrapped"
            return False, (b.stderr or p.stderr or f"rc={b.returncode}").strip()[:160]
        return False, (p.stderr or f"rc={p.returncode}").strip()[:160]
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"[:160]


def _provider_db_healthy(db: pathlib.Path) -> bool:
    if not db.is_file() or db.stat().st_size < 4096:
        return False
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
        try:
            count = con.execute("SELECT COUNT(*) FROM providers").fetchone()[0]
        finally:
            con.close()
        return count >= CCS_MIN_PROVIDERS
    except Exception:
        return False


def check_provider_registry(db: pathlib.Path | None = None) -> dict[str, Any]:
    """Keep ~/.cc-switch/cc-switch.db alive; restore it from the newest healthy backup if purged."""
    target = db or CCS_DB
    if _provider_db_healthy(target):
        return {"ok": True, "restored": None, "reason": ""}
    sources: list[pathlib.Path] = []
    for folder in CCS_RECOVERY_DIRS:
        try:
            if folder.is_dir():
                sources.extend(p for p in folder.glob("cc-switch*.db") if p.is_file())
        except OSError:
            continue
    healthy = [p for p in sources if _provider_db_healthy(p)]
    if not healthy:
        return {"ok": False, "restored": None, "reason": "no healthy backup available"}
    source = max(healthy, key=lambda p: p.stat().st_mtime)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".restore")
        shutil.copy2(source, tmp)
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except OSError as exc:
        return {"ok": False, "restored": None, "reason": f"restore_failed:{type(exc).__name__}"}
    return {
        "ok": _provider_db_healthy(target),
        "restored": str(source),
        "reason": "restored_from_backup",
    }


def check_and_heal_services(role: str) -> tuple[list[dict[str, Any]], list[str]]:
    probes = MINI_SERVICE_PROBES if role == "mini" else BOOK_SERVICE_PROBES
    results: list[dict[str, Any]] = []
    unrecovered: list[str] = []

    for item in probes:
        label = item.get("launchd_label")
        label_text = str(label) if label else ""
        if item.get("require_pid"):
            alive = launchd_pid(label_text) is not None
        elif item.get("engine") == "magpie":
            alive = magpie_control.gateway_runtime()["online"]
        else:
            alive = tcp_alive(str(item["host"]), int(item["port"]))

        healed = False
        heal_note = None
        if not alive and label_text:
            ok, note = kickstart_label(label_text)
            heal_note = note
            if ok:
                time.sleep(3.0)
                if item.get("require_pid"):
                    alive = launchd_pid(label_text) is not None
                else:
                    alive = tcp_alive(str(item["host"]), int(item["port"]))
                healed = alive

        results.append(
            {
                "name": item["name"],
                "target": label if item.get("require_pid") else f"{item['host']}:{item['port']}",
                "alive": alive,
                "healed": healed,
                "heal_note": heal_note,
            }
        )
        if not alive:
            if label or item.get("port") in (8794, 5031, 3425, 8317):
                unrecovered.append(f"[{role}] {item['name']} ({results[-1]['target']}) 异常未恢复")

    return results, unrecovered


def check_usage_chart_contract() -> dict[str, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", 20002, timeout=3)
    try:
        conn.request("GET", "/api/magpie/analytics?period=today&limit=1")
        response = conn.getresponse()
        if response.status != 200:
            return {"ok": False, "reason": f"http_{response.status}"}
        payload = json.load(response)
        series = payload.get("series")
        if payload.get("engine") == "magpie":
            def valid_counts(bucket):
                return isinstance(bucket, dict) and all(
                    type(bucket.get(key)) is int and bucket[key] >= 0
                    for key in ("requests", "errors", "input_tokens", "output_tokens")
                ) and bucket["errors"] <= bucket["requests"]

            valid = (
                payload.get("ok") is True and isinstance(series, list) and len(series) == 24
                and all(valid_counts(bucket) and type(bucket.get("hour")) is int and bucket["hour"] == hour
                        for hour, bucket in enumerate(series))
                and all(isinstance(payload.get(key), dict) and all(valid_counts(row) for row in payload[key].values())
                        for key in ("by_model", "by_provider", "by_day"))
            )
            return {"ok": True, "buckets": 24, "engine": "magpie"} if valid else {"ok": False, "reason": "invalid_usage_series"}
        keys = ("cost_usd", "requests", "tokens", "cache_hit_rate")
        valid = payload.get("ok") is True and isinstance(series, list) and bool(series) and all(
            isinstance(bucket, dict)
            and isinstance(bucket.get("label"), str)
            and all(type(bucket.get(key)) in (int, float) for key in keys)
            and 0 <= bucket["cache_hit_rate"] <= 100
            for bucket in series
        )
        return {"ok": True, "buckets": len(series)} if valid else {"ok": False, "reason": "invalid_usage_series"}
    except (OSError, ValueError, TypeError, AttributeError, http.client.HTTPException) as exc:
        return {"ok": False, "reason": type(exc).__name__}
    finally:
        conn.close()


def valid_evaluation_payload(payload):
    report = payload.get("evaluation") or {}
    models = {m["id"] for m in payload.get("models", []) if "configured" in m.get("scopes", [])}
    rows = report.get("results") or []
    dims = {d["id"]: d["count"] for d in report.get("dimensions", [])}
    if (not models or not dims or any(type(n) is not int or n <= 0 for n in dims.values())
            or len(rows) != len(models) or {r.get("model") for r in rows} != models
            or report.get("total") != len(rows) or report.get("attempted") != sum(bool(r.get("attempts")) for r in rows)
            or report.get("scored") != sum(r.get("status") == "scored" for r in rows)):
        return False
    for row in rows:
        if row.get("status") in ("pending", "no_route") or not row.get("attempts"):
            return False
        measured = row["status"] in ("scored", "partial")
        if not measured:
            if row.get("overall") is not None or row.get("scores"):
                return False
            continue
        if not row.get("identity_verified") or set(row.get("scores", {})) != set(dims):
            return False
        for key, n in dims.items():
            v = row["scores"][key]
            if not (v["count"] == n and 0 <= v["correct"] <= v["answered"] <= n):
                return False
            expected = round(100 * v["correct"] / n, 1) if v["answered"] == n else None
            if expected != v["score"]:
                return False
        complete = all(v["answered"] == v["count"] for v in row["scores"].values())
        total = sum(v["correct"] for v in row["scores"].values())
        if (row["status"] == "scored") != complete or row.get("overall") != (round(100 * total / sum(dims.values()), 1) if complete else None):
            return False
    return True


def valid_desktop_routes(payload, *, gateway=None):
    failover = payload.get("failover") or {}
    desk, client = failover.get("desktop") or {}, failover.get("client") or {}
    if gateway is None:
        if desk.get("active") is not True:
            return False
    else:
        # A healthy listener may be on standby when the client uses another entry.
        active = desk.get("active")
        if (type(active) is not bool or not client.get("model") or gateway.get("ok") is not True
                or gateway.get("service") != "fleet-gateway-engine" or gateway.get("port") != 21003
                or gateway.get("mode") != ("desktop-active" if active else "standby")
                or gateway.get("desktop_active") is not active or client.get("desktop_entry") is not active
                or client.get("active") is not active or (client.get("local_port") == 21003) != active):
            return False
    # The local catalog can remove an entire provider. Check every remaining wire/effort
    # independently against the on-disk catalog before accepting a single-route deployment.
    direct = desk.get("direct_only") is True
    expected = set()
    if direct:
        if not gateway or gateway.get("single_attempt") is not True or gateway.get("responses_failover") is not False:
            return False
        try:
            catalog = json.loads((HOME / ".codex/cc-switch-model-catalog.json").read_bytes())
            expected = {(m["slug"], level["effort"]) for m in catalog["models"] if m.get("supported_in_api")
                        and (m.get("visibility") == "list" or m.get("visibility") == "hide" and m["slug"].startswith("ccs-"))
                        for level in m.get("supported_reasoning_levels", [])}
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            return False
        if not expected:
            return False
    scenes = {s["id"]:s.get("rows", []) for s in desk.get("scenarios", [])}
    if set(scenes) != {"coding","quant","ops","automation","knowledge"} or desk.get("default_scenario") not in scenes:
        return False
    configured = {m["id"] for m in payload.get("models", []) if "configured" in m.get("scopes", [])}
    for rows in scenes.values():
        if not configured or not configured.issubset({r["model"] for r in rows}):
            return False
        pinned = [r for r in rows if str(r.get("wire_model", "")).startswith("ccs-gemini/")]
        if direct:
            observed = [(r.get("wire_model"),r.get("effort")) for r in rows if r.get("effort")]
            if (len(observed) != len(expected) or set(observed) != expected
                    or any(r.get("targets") or not r.get("reason") for r in rows)):
                return False
        elif not pinned or any(r.get("targets") or not r.get("reason") for r in pinned):
            return False
        for r in rows:
            if not r.get("targets") and not r.get("reason"):
                return False
            if any(t.get("effort") != r.get("effort") or t.get("provider") == r.get("provider") or
                   not t.get("benchmark") for t in r.get("targets", [])):
                return False
    return True


def check_model_failover_contract() -> dict[str, Any]:
    gateway: dict[str, Any] = {}
    checks = (
        (21003, "/health", lambda payload: payload.get("single_attempt") is True
            and payload.get("responses_failover") is False
            and payload.get("codex_continuity") is True),
        (21002, "/health", lambda payload: payload.get("single_attempt") is True),
        (20002, "/api/model-benchmarks", lambda payload:
            len(payload.get("usage", {}).get("hours", [])) == 24
            and payload.get("usage", {}).get("available") is True
            and bool(payload.get("cohorts"))
            and valid_public_benchmarks(payload)
            and valid_work_benchmarks(payload)
            and valid_evaluation_payload(payload)
            and valid_desktop_routes(payload, gateway=gateway)),
    )
    for port, path, valid in checks:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            result = json.load(response)
            if response.status != 200 or not isinstance(result, dict) or not valid(result):
                return {"ok": False, "reason": path}
            if port == 21003:
                gateway = result
        except (OSError, TypeError, ValueError, KeyError, AttributeError, http.client.HTTPException):
            return {"ok": False, "reason": path}
        finally:
            conn.close()
    return {"ok": True, "desktop_mode": gateway["mode"]}


def check_v2_ops_and_ports() -> dict[str, Any]:
    """Zero-token read-only probe for v2 sampling heartbeat, history health, operations, and 20002/21003/3425 ownership."""
    try:
        from backend_contracts import check_v2_runtime_and_ports_contract

        return check_v2_runtime_and_ports_contract(
            cockpit_port=20002,
            gateway_port=21003,
            magpie_port=magpie_control.MAGPIE_PORT,
        )
    except Exception:
        return {"ok": False, "skipped": False, "status": "probe_unavailable", "issues": ["v2_probe_unavailable"]}


def valid_work_benchmarks(payload):
    work = payload.get("work") or {}
    if payload.get("edition"):
        public = payload.get("public") or {}
        agents = payload.get("agents") or {}
        if (not public.get("revision") or work.get("profile_revision") != public["revision"]
                or not agents.get("products") or not agents.get("terminal")
                or not all(agents.get("suites", {}).get(key, {}).get("runs")
                           for key in ("verified", "multilingual"))):
            return False
    configured = {m["id"] for m in payload.get("models", []) if "configured" in m["scopes"]}
    dims = {d["id"] for d in work.get("dimensions", [])}
    if dims != {"quant", "coding", "ops", "automation", "knowledge", "ppt", "video"}:
        return False
    references = [r for r in work.get("rows", []) if r["model"] in configured and r.get("is_reference")]
    if not configured or len(references) != len(configured) or {r["model"] for r in references} != configured:
        return False
    for r in references:
        if set(r["scores"]) != dims:
            return False
        for value in r["scores"].values():
            coverage, score = value["coverage"], value["score"]
            if not 0 <= coverage <= 100 or score is not None and (coverage != 100 or not 0 <= score <= 100):
                return False
    return True


def valid_public_benchmarks(payload):
    from math import isfinite
    public = payload.get("public") or {}
    metrics = {m["id"]: m for m in public.get("metrics", [])}
    configured = {m["id"] for m in payload.get("models", []) if "configured" in m.get("scopes", [])}
    profiles = public.get("profiles") or []
    if (not configured or not profiles or metrics.get("intelligence-index", {}).get("unit") != "points"
            or len({p["id"] for p in profiles}) != len(profiles)):
        return False
    for p in profiles:
        if not p["release"] or not p["label"] or not p["effort"] or not p["scores"]:
            return False
        for key, v in p["scores"].items():
            m = metrics.get(key) or {}
            if (not m.get("url", "").startswith("https://artificialanalysis.ai/evaluations/")
                    or type(v) not in (int, float) or not isfinite(v)
                    or m["unit"] not in ("%", "points", "Elo") or (m["unit"] == "%" and not 0 <= v <= 100)):
                return False
    known = {p["model"] for p in profiles} | set(public.get("notes", {}))
    known.update(r["model"] for c in payload.get("cohorts", []) for r in c["rows"])
    return configured <= known


def copytruncate_log(path: pathlib.Path, max_bytes: int = LOG_MAX_BYTES, keep_lines: int = LOG_KEEP_LINES) -> dict[str, Any] | None:
    if not path.is_file() or path.is_symlink():
        return None
    try:
        size_before = path.stat().st_size
    except OSError:
        return None
    if size_before <= max_bytes:
        return None

    tail_window = min(size_before, 4 * 1024 * 1024)
    try:
        with path.open("r+b") as fh:
            fh.seek(size_before - tail_window)
            chunk = fh.read(tail_window)
            lines = chunk.splitlines(keepends=True)
            kept = b"".join(lines[-keep_lines:])
            fh.seek(0)
            fh.write(kept)
            fh.truncate()
            fh.flush()
            os.fsync(fh.fileno())
        size_after = path.stat().st_size
        return {
            "path": str(path),
            "before_mb": round(size_before / (1024 * 1024), 2),
            "after_mb": round(size_after / (1024 * 1024), 2),
            "freed_mb": round((size_before - size_after) / (1024 * 1024), 2),
        }
    except OSError as exc:
        return {"path": str(path), "error": str(exc)[:120]}


def rotate_oversized_logs() -> list[dict[str, Any]]:
    scan_dirs = [
        STATE_DIR,
        HOME / ".hermes/logs",
        HOME / "Desktop/Workspace/projects/project-0072-量化研究工作台/runtime-data-update",
    ]
    rotated: list[dict[str, Any]] = []
    for d in scan_dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.log")):
            res = copytruncate_log(p)
            if res:
                rotated.append(res)
    return rotated


def check_resources(role: str) -> tuple[dict[str, Any], list[str]]:
    usage = shutil.disk_usage("/")
    free_gb = round(usage.free / (1024**3), 2)
    issues: list[str] = []

    mem_free_pct = None
    mem_used_pct = None
    try:
        p = subprocess.run(["memory_pressure"], capture_output=True, text=True, timeout=6)
        m = re.search(r"System-wide memory free percentage:\s*(\d+)%", p.stdout)
        if m:
            mem_free_pct = int(m.group(1))
            mem_used_pct = 100 - mem_free_pct
    except Exception:
        pass

    if role == "book" and free_gb < 150.0:
        issues.append(f"[book] 主盘可用空间 {free_gb} GB < 150 GB 目标线")
    if role == "mini":
        if free_gb < 50.0:
            issues.append(f"[mini] 主盘可用空间 {free_gb} GB < 50 GB 警戒线")
        if mem_used_pct is not None and mem_used_pct >= 88:
            issues.append(f"[mini] 内存占用 {mem_used_pct}% >= 88% 警戒线")

    return {
        "disk_free_gb": free_gb,
        "mem_free_pct": mem_free_pct,
        "mem_used_pct": mem_used_pct,
    }, issues


def dir_size_bytes(path: pathlib.Path) -> int:
    total = 0
    if not path.is_dir():
        return 0
    for root, _dirs, files in os.walk(path):
        for fn in files:
            try:
                total += (pathlib.Path(root) / fn).stat().st_size
            except OSError:
                pass
    return total


def maybe_clean_homebrew_cache() -> dict[str, Any] | None:
    cache_dir = HOME / "Library/Caches/Homebrew"
    brew_bin = shutil.which("brew") or ("/opt/homebrew/bin/brew" if pathlib.Path("/opt/homebrew/bin/brew").is_file() else None)
    if not brew_bin or not cache_dir.is_dir():
        return None
    before = dir_size_bytes(cache_dir)
    if before < BREW_CACHE_THRESHOLD_BYTES:
        return None
    try:
        p = subprocess.run([brew_bin, "cleanup", "--prune=7"], capture_output=True, text=True, timeout=120)
        after = dir_size_bytes(cache_dir)
        return {
            "ok": p.returncode == 0,
            "before_mb": round(before / (1024 * 1024), 1),
            "after_mb": round(after / (1024 * 1024), 1),
            "freed_mb": round(max(0, before - after) / (1024 * 1024), 1),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:120]}


def sample_port_audit_cached() -> dict[str, Any] | None:
    if not PORT_GUARD_BIN.is_file():
        return None
    now_ts = time.time()
    if PORT_AUDIT_CACHE_FILE.is_file():
        try:
            cached = json.loads(PORT_AUDIT_CACHE_FILE.read_text(encoding="utf-8"))
            if now_ts - float(cached.get("ts") or 0.0) < 3300:
                return cached.get("summary")
        except Exception:
            pass
    try:
        p = subprocess.run([str(PORT_GUARD_BIN), "audit", "--json"], capture_output=True, text=True, timeout=25)
        if p.returncode != 0:
            return None
        raw = json.loads(p.stdout)
        tunnels = raw.get("tunnel_checks") or []
        summary = {
            "checked_at": dt.datetime.now().isoformat(timespec="seconds"),
            "static_conflicts": len(raw.get("static_duplicates") or []),
            "unregistered": len(raw.get("unregistered") or []),
            "wildcard_exposed": len(raw.get("wildcard_exposed") or []),
            "tunnels_ok": sum(1 for t in tunnels if t.get("ok")),
            "tunnels_total": len(tunnels),
        }
        PORT_AUDIT_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        PORT_AUDIT_CACHE_FILE.write_text(json.dumps({"ts": now_ts, "summary": summary}, ensure_ascii=False) + "\n", encoding="utf-8")
        return summary
    except Exception:
        return None


def push_book_snapshot_to_mini(report: dict[str, Any]) -> bool:
    payload = (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    cmd = [
        "ssh",
        "-o", "ConnectTimeout=5",
        "-o", "BatchMode=yes",
        "fleet-peer",
        'dest="$HOME/Library/Application Support/DualMacAgents/book-self-heal-status.json"\n'
        'tmp=$(mktemp "$dest.XXXXXX") || exit 1\n'
        'trap \'rm -f "$tmp"\' EXIT\n'
        'trap \'exit 1\' HUP INT TERM\n'
        'if [ -f "$dest" ]; then chmod "$(stat -f %Lp "$dest")" "$tmp" || exit 1; fi\n'
        'cat > "$tmp" && mv -f "$tmp" "$dest"',
    ]
    try:
        p = subprocess.run(cmd, input=payload, capture_output=True, timeout=12)
        return p.returncode == 0
    except Exception:
        return False


def send_rate_limited_alert(role: str, issues: list[str]) -> dict[str, Any]:
    if not issues:
        return {"sent": False, "reason": "healthy"}
    fp = hashlib.sha256("\n".join(sorted(issues)).encode("utf-8")).hexdigest()[:16]
    now_ts = time.time()
    prev: dict[str, Any] = {}
    if ALERT_STATE_FILE.is_file():
        try:
            prev = json.loads(ALERT_STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            prev = {}

    last_sent = float(prev.get(fp) or 0.0)
    if now_ts - last_sent < ALERT_COOLDOWN_SECONDS:
        return {"sent": False, "reason": "cooldown_suppressed", "fingerprint": fp}

    msg = f"【双机自动巡检告警 · {role}】\n" + "\n".join(f"- {x}" for x in issues)
    if role == "mini":
        cmd = [MINI_HERMES_BIN, "send", "-t", FEISHU_HUB_TARGET, "-f", "-"]
    else:
        cmd = ["ssh", "-o", "ConnectTimeout=8", "fleet-peer", f"{MINI_HERMES_BIN} send -t {FEISHU_HUB_TARGET} -f -"]
    try:
        p = subprocess.run(cmd, input=msg, capture_output=True, text=True, timeout=30)
        ok = p.returncode == 0
        if ok:
            prev[fp] = now_ts
            ALERT_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            ALERT_STATE_FILE.write_text(json.dumps(prev, indent=2) + "\n", encoding="utf-8")
        return {"sent": ok, "rc": p.returncode, "fingerprint": fp}
    except Exception as exc:
        return {"sent": False, "error": str(exc)[:160]}


def main() -> int:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    # The LaunchAgent and manual triggers share logs, cooldown state and snapshot paths.
    with (STATE_DIR / "self-heal.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _run_watchdog()


def _run_watchdog() -> int:
    role = detect_host_role()
    registry = check_provider_registry() if role == "book" else {"ok": True, "restored": None, "reason": "skipped"}
    services, svc_issues = check_and_heal_services(role)
    rotated = rotate_oversized_logs()
    brew_clean = maybe_clean_homebrew_cache()
    resources, res_issues = check_resources(role)
    port_audit = sample_port_audit_cached() if role == "book" else None
    if port_audit:
        if port_audit.get("static_conflicts") or port_audit.get("wildcard_exposed"):
            res_issues.append(
                f"[ports] 端口体检异常：静态冲突={port_audit['static_conflicts']} 全网卡暴露={port_audit['wildcard_exposed']}"
            )
    all_issues = svc_issues + res_issues
    if not registry.get("ok"):
        all_issues.append(f"[{role}] 供应商注册表 cc-switch.db 缺失且无可用备份（{registry.get('reason')}）")
    elif registry.get("restored"):
        all_issues.append(f"[{role}] 供应商注册表被清空，已从备份恢复：{pathlib.Path(registry['restored']).name}")

    report: dict[str, Any] = {
        "role": role,
        "checked_at": dt.datetime.now().isoformat(timespec="seconds"),
        "services": services,
        "provider_registry": registry,
        "rotated_logs": rotated,
        "brew_clean": brew_clean,
        "port_audit": port_audit,
        "resources": resources,
        "issues": all_issues,
    }
    if role == "book":
        usage_chart = check_usage_chart_contract()
        report["usage_chart"] = usage_chart
        model_contract = check_model_failover_contract()
        report["model_failover"] = model_contract
        if not model_contract["ok"]:
            all_issues.append(f"[book] 模型容灾接口异常（{model_contract['reason']}）")
        if not usage_chart["ok"]:
            all_issues.append(f"[book] 模型用量图接口异常（{usage_chart['reason']}）")
        try:
            from backend_contracts import check_backend_contracts

            backend = check_backend_contracts()
            failures = [] if backend["ok"] is True else [code.strip() for code in backend["reason"].split(",") if code.strip()]
            if backend["ok"] is not True and not failures:
                failures = ["backend_contract_failed"]
        except Exception:
            # Exception messages from a transport can include the request or response.
            failures = ["backend_contract_check_unavailable"]
            backend = {"ok": False, "reason": failures[0]}
        report["backend_contracts"] = {**backend, "failed_count": len(failures)}
        all_issues.extend(f"[book] 后端契约异常（{code}）" for code in failures)
        v2_probe = check_v2_ops_and_ports()
        report["v2_probe"] = v2_probe
        if not v2_probe.get("ok"):
            all_issues.extend(f"[book] V2运行与端口巡检异常（{code}）" for code in (v2_probe.get("issues") or []))
        try:
            from workbench_status import write_runtime_snapshot

            snapshot = write_runtime_snapshot()
            report["workbenches"] = {"ok": True, "checked_at": snapshot["checked_at"], "count": len(snapshot["items"])}
        except Exception:
            report["workbenches"] = {"ok": False, "reason": "runtime_snapshot_unavailable"}
        try:
            import billing_ledger
            report["billing_alert"] = billing_ledger.check_and_notify_alerts(force=False)
        except Exception as exc:
            report["billing_alert"] = {"ok": False, "reason": str(exc)[:100]}
    from route_policy_probe import check_single_route_policy

    route_policy = check_single_route_policy(role)
    report["route_policy"] = route_policy
    all_issues.extend(f"[{role}] 单路直返配置异常（{issue}）" for issue in route_policy["issues"])
    report["ok"] = not all_issues
    report["alert"] = send_rate_limited_alert(role, all_issues)
    output = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=STATUS_FILE.parent,
                                         prefix=f".{STATUS_FILE.name}.", delete=False)
    tmp = pathlib.Path(output.name)
    try:
        with output:
            if STATUS_FILE.is_file():
                os.fchmod(output.fileno(), STATUS_FILE.stat().st_mode & 0o777)
            json.dump(report, output, ensure_ascii=False, indent=2)
            output.write("\n")
        tmp.replace(STATUS_FILE)
    finally:
        tmp.unlink(missing_ok=True)
    if role == "book":
        push_book_snapshot_to_mini(report)
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
