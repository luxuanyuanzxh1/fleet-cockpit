#!/usr/bin/env python3
"""Unified Live Telemetry Aggregator for Fleet Cockpit.

Reuses existing local modules cleanly:
- project-0049/hardware.py (Book hardware + AppleSMC + USB/Bluetooth/Displays)
- mini_probe.py over Tailscale HTTP 192.0.2.11:21001 (Mini hardware, processes, LaunchAgents, Hermes crons, Stock 8794)
- project-0062/integrations/personal-suite/* (usage_unified, capability_router, need_radar_rsi, feishu_hub_push, vault_blind_fill)
- magpie_control.py (Magpie 配置、用量和网关状态)
- Workspace/config/port-registry.json & port-guard
- Tailscale CLI + xcrun devicectl (iPhone / Apple Watch / iPad physical fleet)
- Mole read-only storage & backup audit (NEVER deletes files)
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Union

HERE = pathlib.Path(__file__).resolve().parent
HOME = pathlib.Path.home()
WORKSPACE = HOME / "Desktop/Workspace"
PROJECTS_DIR = WORKSPACE / "projects"
PORT_REGISTRY_FILE = WORKSPACE / "config/port-registry.json"
STATE_DIR = HOME / "Library/Application Support/DualMacAgents"
IPHONE_LOCK_FILE = STATE_DIR / "iphone_device_lock.json"
MINI_PROBE_URL = "http://192.0.2.11:21001"

P62_PS = PROJECTS_DIR / "project-0062-个人AI任务中心/integrations/personal-suite"
P62_EV = PROJECTS_DIR / "project-0062-个人AI任务中心/integrations/agent-evolve"
for _p in (str(HERE), str(P62_PS), str(P62_EV)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import billing_ledger
import magpie_control
import sleepless_control
import v2_collectors
import mini_probe
from mini_transport import MINI, ProbeUnavailable, UnconfirmedWrite
from optional_dependencies import optional_module

capability_router = optional_module("capability_router")
codex_self_evolve = optional_module("codex_self_evolve")
feishu_hub_push = optional_module("feishu_hub_push", defaults={"load_hub_config": dict})
need_radar_rsi = optional_module("need_radar_rsi")
quick_note_agent = optional_module("quick_note_agent")
usage_unified = optional_module("usage_unified")
vault_blind_fill = optional_module("vault_blind_fill")

_CACHE_LOCK = threading.Lock()
_LOCAL_DAY_KEYS = frozenset({
    "ccs_today_kpi", "usage", "overview_brief", "monitor",
    "resp:overview", "resp:menubar_summary", "resp:monitor",
})
_CacheEntry = Union[tuple[float, Any], tuple[float, Any, str]]
_CACHE: dict[str, _CacheEntry] = {}
_KEY_LOCKS: dict[str, threading.Lock] = {}
_REFRESHING: set[str] = set()
_LAST_MINI_GOOD: dict[str, Any] = {"ts": 0.0, "data": None}
_MINI_ACTIVITY_LOCK = threading.Lock()
_MINI_ACTIVITY: dict[str, Any] = {}
_OVERVIEW_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="fleet-overview")
_OVERVIEW_MAGPIE_LOCK = threading.Lock()
_OVERVIEW_MAGPIE_PENDING = False
_OVERVIEW_MAGPIE_LAST: tuple[float, dict[str, Any]] | None = None


def _overview_magpie_snapshot() -> dict[str, Any]:
    """Show the last real snapshot while the expensive first read runs in background."""
    global _OVERVIEW_MAGPIE_PENDING
    with _CACHE_LOCK:
        hit = _CACHE.get('magpie')
    if not hit or time.monotonic() - hit[0] >= 4:
        with _OVERVIEW_MAGPIE_LOCK:
            if not _OVERVIEW_MAGPIE_PENDING:
                _OVERVIEW_MAGPIE_PENDING = True

                def refresh():
                    global _OVERVIEW_MAGPIE_PENDING, _OVERVIEW_MAGPIE_LAST
                    try:
                        value = _cached('magpie', 4.0, magpie_control.get_full_snapshot)
                        with _CACHE_LOCK:
                            fresh_hit = _CACHE.get('magpie')
                        if value.get('ok') is True and fresh_hit and fresh_hit[1] is value:
                            with _OVERVIEW_MAGPIE_LOCK:
                                _OVERVIEW_MAGPIE_LAST = (fresh_hit[0], value)
                        invalidate_cache('magpie_overview')
                        invalidate_cache('overview_brief')
                    except Exception:
                        pass
                    finally:
                        with _OVERVIEW_MAGPIE_LOCK:
                            _OVERVIEW_MAGPIE_PENDING = False

                threading.Thread(target=refresh, name='fleet-overview-magpie', daemon=True).start()
    with _OVERVIEW_MAGPIE_LOCK:
        last = _OVERVIEW_MAGPIE_LAST
    observed = hit if hit and isinstance(hit[1], dict) and hit[1].get('ok') is True else last
    if not observed:
        return {'ok': False, 'summary': {}, 'overview_source_state': 'pending'}
    return {**observed[1], 'overview_source_state': 'ok' if time.monotonic() - observed[0] <= 60 else 'stale'}


def _cached(key: str, ttl: float, fn, *, scope: str = "") -> Any:
    if not scope and key in _LOCAL_DAY_KEYS:
        scope = dt.datetime.now().date().isoformat()

    # A new day or edition must miss even a fresh value. Keep one lock and one slot per key.
    def lookup() -> _CacheEntry | None:
        entry = _CACHE.get(key)
        if entry is not None and (entry[2] if len(entry) == 3 else "") == scope:
            return entry
        return None

    def record(value: Any) -> _CacheEntry:
        stamp = time.monotonic()
        return (stamp, value, scope) if scope else (stamp, value)

    now = time.monotonic()
    stale_window = max(ttl * 12.0, 120.0)
    with _CACHE_LOCK:
        hit = lookup()
        if hit and now - hit[0] < ttl:
            return hit[1]
        # Stale-while-revalidate: never block UI tab switching on slow Tailscale DERP refreshes
        if hit and now - hit[0] < stale_window:
            if key not in _REFRESHING:
                _REFRESHING.add(key)
                def _bg_refresh(k: str = key, producer=fn) -> None:
                    try:
                        v = producer()
                        with _CACHE_LOCK:
                            # Never overwrite a replacement, including a later day, with an older read.
                            if _CACHE.get(k) is hit:
                                _CACHE[k] = record(v)
                    except Exception:
                        pass
                    finally:
                        with _CACHE_LOCK:
                            _REFRESHING.discard(k)
                threading.Thread(target=_bg_refresh, daemon=True).start()
            return hit[1]
        key_lock = _KEY_LOCKS.get(key)
        if key_lock is None:
            key_lock = threading.Lock()
            _KEY_LOCKS[key] = key_lock
    # Per-key single-flight prevents thundering-herd recomputation under concurrency
    with key_lock:
        now2 = time.monotonic()
        with _CACHE_LOCK:
            hit2 = lookup()
            if hit2 and now2 - hit2[0] < ttl:
                return hit2[1]
        val = fn()
        with _CACHE_LOCK:
            _CACHE[key] = record(val)
        return val


def invalidate_cache(prefix: str = "") -> None:
    with _CACHE_LOCK:
        if not prefix:
            _CACHE.clear()
        elif prefix == "mini_activity_event":
            names = ("overview_brief", "resp:overview", "automations_v2", "agents_evo_v2", "stock_v2", "resp:quant", "monitor", "resp:monitor", "mini_skills")
            for k in names:
                _CACHE.pop(k, None)
        elif prefix == "usage_event":
            usage_names = ("monitor", "resp:monitor", "magpie", "resp:magpie", "ccs_today_kpi")
            for k in [k for k in _CACHE if k in usage_names or k.startswith("resp:ccs_analytics:")]:
                _CACHE.pop(k, None)
        elif prefix == "library_event":
            for k in ("magpie", "resp:magpie", "book_skills"):
                _CACHE.pop(k, None)
        else:
            extra = ("agents_v2", "resp:agents", "overview_brief", "resp:overview") if prefix in ("radar", "rsi", "codex_evo", "agents") else ()
            for k in [k for k in _CACHE if k.startswith(prefix) or k in extra]:
                _CACHE.pop(k, None)


def mini_read(path: str, timeout: float = 8.0) -> tuple[dict[str, Any], str]:
    data, route = MINI.read_probe(path, timeout)
    return data, "ssh_lan" if route == "thunderbolt" else route


def collect_mini_skills() -> dict[str, Any]:
    try:
        data, route = mini_read("/inventory/skills", timeout=8)
        if not isinstance(data, dict) or data.get("ok") is not True or not isinstance(data.get("rows"), list):
            return {"ok": False, "reason": "mini_skill_inventory_unavailable"}
        rows = []
        allowed_sources = {"shared", "codex", "dsh", "hermes", "claude", "workbuddy", "cursor", "codebuddy", "gemini", "opencode"}
        for row in data["rows"]:
            if not isinstance(row, dict):
                continue
            raw_sources = row.get("sources")
            sources = raw_sources if isinstance(raw_sources, list) else []
            rows.append({"name": str(row.get("name") or "")[:100], "description": str(row.get("description") or "")[:240],
                         "directory": str(row.get("directory") or "")[:100],
                         "sources": [s for s in sources if isinstance(s, str) and s in allowed_sources]})
        sampled_at = data.get("sampled_at")
        return {"ok": True, "rows": rows, "sampled_at": sampled_at[:32] if isinstance(sampled_at, str) else None, "route": route}
    except Exception:
        return {"ok": False, "reason": "mini_skill_inventory_unavailable"}


def open_mini_fan_ui() -> dict[str, Any]:
    try:
        res, route = MINI.write_probe_with_route("/launch", {"kind": "app", "value": "iFan"}, timeout=12, preferred=None)
    except ProbeUnavailable:
        pass
    except UnconfirmedWrite as exc:
        return {"ok": False, "status": "unknown", "message": str(exc)}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "status": "rejected", "message": f"Mini 拒绝打开 iFan（HTTP {exc.code}）"}
    else:
        if res.get("ok") is True:
            return {"ok": True, "status": "opened", "transport": f"{route}_http"}
        if res.get("reason") in ("ifan_signature_invalid", "ifan_identity_mismatch"):
            return {"ok": False, "status": "blocked", "message": f"iFan 签名核验未通过（{res.get('reason')}）"}
        if res.get("ok") is False:
            return {"ok": False, "status": "rejected", "message": "Mini 拒绝打开 iFan"}
        return {"ok": False, "status": "unknown", "message": "未确认 iFan 是否打开，请先检查 Mini"}
    command = (
        "/usr/bin/codesign --verify --strict /Applications/iFan.app && "
        "meta=$(/usr/bin/codesign -dv --verbose=4 /Applications/iFan.app 2>&1) && "
        "printf '%s\\n' \"$meta\" | /usr/bin/grep -Fxq 'Identifier=com.better365.iFanOffline' && "
        "printf '%s\\n' \"$meta\" | /usr/bin/grep -Fxq 'TeamIdentifier=4K6FWZU8C4' && "
        "/usr/bin/open -ga /Applications/iFan.app"
    )
    try:
        _, route = MINI.write_command(command, timeout=8)
        return {"ok": True, "status": "opened", "transport": route}
    except UnconfirmedWrite as exc:
        return {"ok": False, "status": "unknown", "message": str(exc)}
    except ConnectionError:
        return {"ok": False, "status": "unreachable", "message": "无法连接 Mac mini"}


def run_mini_hermes_cron(job_id: str) -> dict[str, Any]:
    try:
        res, route = MINI.write_probe_with_route("/cron/run", {"job_id": job_id}, timeout=28, preferred=None)
    except ProbeUnavailable:
        pass
    except UnconfirmedWrite as exc:
        return {"ok": False, "status": "unknown", "message": str(exc)}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "status": "rejected", "message": f"Mini 拒绝运行 Hermes 任务（HTTP {exc.code}）"}
    else:
        if res.get("ok") is True:
            return {"ok": True, "status": "submitted", "transport": f"{route}_http"}
        if res.get("ok") is False:
            return {"ok": False, "status": "rejected", "message": "Mini 拒绝运行 Hermes 任务"}
        return {"ok": False, "status": "unknown", "message": "任务回执未知，请先查 Hermes 任务记录"}
    try:
        _, route = MINI.write_command(f'"$HOME/.local/bin/hermes" cron run {shlex.quote(job_id)}', timeout=25)
        return {"ok": True, "status": "submitted", "transport": route}
    except UnconfirmedWrite as exc:
        return {"ok": False, "status": "unknown", "message": str(exc)}
    except ConnectionError:
        return {"ok": False, "status": "unreachable", "message": "无法连接 Mac mini"}


def fetch_mini_snapshot() -> dict[str, Any]:
    t0 = time.monotonic()
    try:
        path = "/snapshot?focus=hardware" if mini_probe.hardware_detail_active() else "/snapshot"
        data, transport = mini_read(path)
        if not isinstance(data, dict) or data.get("ok") is not True or not isinstance(data.get("hardware"), dict):
            raise ValueError("invalid Mini snapshot")
        if any(not isinstance(data.get(key, {}), dict) for key in ("network", "stock", "factor_swarm", "self_heal")):
            raise ValueError("invalid Mini snapshot")
        if any(not isinstance(data.get(key, []), list) for key in ("top_processes", "launch_agents", "hermes_crons")):
            raise ValueError("invalid Mini snapshot")
        now = time.monotonic()
        live = {**data, "probe_transport": transport, "probe_latency_ms": int((now - t0) * 1000), "online": True}
        with _CACHE_LOCK:
            _LAST_MINI_GOOD.update(ts=now, data=live)
        return live
    except Exception as exc:
        offline = {
            "ok": False,
            "online": False,
            "error": f"Mini 探针读取失败 ({type(exc).__name__})",
            "hardware": {},
            "network": {},
            "top_processes": [],
            "launch_agents": [],
            "hermes_crons": [],
            "stock": {},
        }
        with _CACHE_LOCK:
            if _LAST_MINI_GOOD["data"] is not None and time.monotonic() - _LAST_MINI_GOOD["ts"] < 45.0:
                offline.update(stale=True, last_known=_LAST_MINI_GOOD["data"])
        return offline


def observe_mini_activity(snapshot: dict[str, Any]) -> None:
    """Emit a change only when observed Mini task or connection state changes."""
    online = bool(snapshot.get("online"))
    unavailable = set(snapshot.get("unavailable_collectors") or [])
    observed: dict[str, Any] = {"online": online}
    if online:
        observed["unavailable_collectors"] = tuple(sorted(unavailable & {"hermes_crons", "launch_agents", "factor_swarm"}))
        for key, fields in (
            ("hermes_crons", ("id", "enabled", "last_run_at", "last_status", "delivery_failed")),
            ("launch_agents", ("label", "loaded", "healthy", "last_exit", "pid")),
        ):
            rows = snapshot.get(key)
            if key not in unavailable and isinstance(rows, list):
                observed[key] = tuple(sorted(
                    tuple(str(row.get(field, "")) for field in fields)
                    for row in rows if isinstance(row, dict)
                ))
        swarm = snapshot.get("factor_swarm")
        if "factor_swarm" not in unavailable and isinstance(swarm, dict):
            totals = swarm.get("totals") or {}
            if not isinstance(totals, dict):
                totals = {}
            observed["factor_swarm"] = tuple(str(value) for value in (
                swarm.get("running"), swarm.get("wave"), totals.get("evaluated"), totals.get("pass"),
            ))
        turns = snapshot.get("hermes_turn_state")
        progress = snapshot.get("transcription_progress")
        if isinstance(progress, dict) and progress.get("source") in ("ok", "missing", "unreadable"):
            observed["transcription_source"] = progress["source"]
            if progress["source"] == "ok" and isinstance(progress.get("tasks"), list):
                observed["transcription_progress"] = tuple(sorted(
                    (str(row.get("task", "")), str(row.get("status", "")), str(row.get("stage", "")),
                     str(row.get("completed", "")), str(row.get("total", "")))
                    for row in progress["tasks"] if isinstance(row, dict)
                ))
        if isinstance(snapshot.get("skill_revision"), str):
            observed["skill_revision"] = snapshot["skill_revision"]
        if isinstance(turns, dict) and turns.get("source") == "ok" and isinstance(turns.get("sessions"), list):
            observed["hermes_turn_state"] = tuple(tuple(row) for row in turns["sessions"] if isinstance(row, (list, tuple)) and len(row) == 2)
        if isinstance(turns, dict) and turns.get("request_source") in ("ok", "inactive", "missing", "unreadable"):
            observed["hermes_request_source"] = turns["request_source"]
        if isinstance(turns, dict) and turns.get("request_source") == "ok" and isinstance(turns.get("requests"), list):
            observed["hermes_request_state"] = tuple(tuple(row) for row in turns["requests"] if isinstance(row, (list, tuple)) and len(row) == 4)
    with _MINI_ACTIVITY_LOCK:
        previous = dict(_MINI_ACTIVITY)
        if online:
            _MINI_ACTIVITY.update(observed)
        else:
            _MINI_ACTIVITY["online"] = False
        changed = bool(previous) and any(previous.get(key) != value for key, value in observed.items())
    if changed:
        import sync_evolve_bus
        sync_evolve_bus.BUS.emit_change(
            "watch:mini_activity", "Mac mini 连接或任务状态已更新",
            affected_tabs=["fleet", "overview", "automations", "agents", "gw-providers", "gw-skills", "quant"],
            cache_prefix="mini_activity_event",
        )


def poll_mini_activity() -> None:
    snapshot = _cached("mini_snap", 1.0, fetch_mini_snapshot)
    if isinstance(snapshot, dict):
        observe_mini_activity(snapshot)


def collect_tailscale() -> dict[str, Any]:
    ts_bin = shutil.which("tailscale") or "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    if not pathlib.Path(ts_bin).exists():
        return {"ok": False, "peers": []}
    try:
        raw = subprocess.check_output([ts_bin, "status", "--json"], timeout=4, text=True)
        d = json.loads(raw)
        backend_state = str(d.get("BackendState") or "")
        running = backend_state == "Running"
        peers = []
        self_node = d.get("Self") or {}
        peers.append(
            {
                "name": self_node.get("HostName") or "macbook-pro",
                "os": self_node.get("OS") or "macOS",
                "ip": (self_node.get("TailscaleIPs") or [""])[0],
                "online": running and bool(self_node.get("Online")),
                "active": running and bool(self_node.get("Online")),
                "relay": self_node.get("Relay") or "",
                "direct": running and bool(self_node.get("Online")),
                "tx_bytes": self_node.get("TxBytes") or 0,
                "rx_bytes": self_node.get("RxBytes") or 0,
                "is_self": True,
            }
        )
        for _, p in (d.get("Peer") or {}).items():
            cur_addr = str(p.get("CurAddr") or "")
            online = running and bool(p.get("Online"))
            peers.append(
                {
                    "name": p.get("HostName") or "",
                    "os": p.get("OS") or "",
                    "ip": (p.get("TailscaleIPs") or [""])[0],
                    "online": online,
                    "active": online and bool(p.get("Active")),
                    "relay": p.get("Relay") or "",
                    "direct": online and bool(cur_addr),
                    "cur_addr": cur_addr,
                    "tx_bytes": p.get("TxBytes") or 0,
                    "rx_bytes": p.get("RxBytes") or 0,
                    "last_seen": p.get("LastSeen") or "",
                    "is_self": False,
                    "is_mini": urllib.parse.urlsplit(MINI_PROBE_URL).hostname in (p.get("TailscaleIPs") or []),
                }
            )
        return {"ok": running, "backend_state": backend_state, "peers": peers}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:120], "peers": []}


def collect_apple_mobile_devices() -> list[dict[str, Any]]:
    """Discover physical paired iPhone / Apple Watch / iPad via xcrun devicectl (read-only)."""
    out: list[dict[str, Any]] = []
    try:
        raw = subprocess.check_output(["/usr/bin/xcrun", "devicectl", "list", "devices"], timeout=6, text=True)
        for ln in raw.splitlines()[2:]:
            m = re.search(r"\b([0-9A-Fa-f-]{20,})(?:\s+\(UDID\))?\s+(.+?)\s{2,}(.+?)(?:\s{2,}physical\b.*)?$", ln.rstrip())
            if not m:
                continue
            prefix = ln[: m.start()].strip()
            name = re.split(r"\s{2,}", prefix)[0].strip()
            udid, state, model = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
            dtype = next((kind for kind in ("watch", "ipad", "iphone") if kind in model.lower()), None)
            if dtype is None or "simulator" in ln.lower():
                continue
            is_online = bool(re.match(r"^(available|connected)\b", state, re.IGNORECASE))
            state_zh = "在线已配对" if is_online else "离线 / 未连接"
            out.append(
                {
                    "id": f"apple-{udid[:8].lower()}",
                    "name": name.replace("\u00a0", " "),
                    "type": dtype,
                    "model": model,
                    "state": state,
                    "state_zh": state_zh,
                    "online": is_online,
                    "udid_short": udid[:8] + "...",
                }
            )
        out.sort(key=lambda x: (not x["online"], x["type"], x["name"]))
    except Exception:
        pass
    return out


def read_iphone_lock() -> dict[str, Any]:
    if IPHONE_LOCK_FILE.is_file():
        try:
            return json.loads(IPHONE_LOCK_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"locked": False, "owner": "", "reason": "", "updated_at": None}


def collect_listening_ports_local() -> set[int]:
    ports: set[int] = set()
    try:
        out = subprocess.check_output(["/usr/sbin/lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-Fn"],
                                      timeout=4, encoding="utf-8", errors="replace")
        for ln in out.splitlines():
            m = re.fullmatch(r"n.*:(\d+)", ln)
            if m:
                ports.add(int(m.group(1)))
    except Exception:
        pass
    return ports


def collect_ports() -> dict[str, Any]:
    if not PORT_REGISTRY_FILE.is_file():
        return {"ok": False, "ports": [], "bands": {}}
    raw = json.loads(PORT_REGISTRY_FILE.read_text(encoding="utf-8"))
    listening = collect_listening_ports_local()
    entries = []
    for p in raw.get("ports") or []:
        d = dict(p)
        port_num = int(d["port"])
        if d.get("host") in ("book", "both"):
            d["book_listening"] = port_num in listening
        else:
            d["book_listening"] = None
        entries.append(d)
    return {
        "ok": True,
        "updated_at": raw.get("updated_at"),
        "forbidden": raw.get("forbidden_new_ports") or [],
        "bands": raw.get("bands") or {},
        "ports": entries,
    }


def collect_port_audit() -> dict[str, Any]:
    """Summarize the existing read-only dual-host audit without process details."""
    tool = shutil.which('port-guard') or str(HOME / '.local/bin/port-guard')
    try:
        result = subprocess.run([tool, 'audit', '--json'], capture_output=True, text=True, timeout=25)
        if result.returncode not in (0, 1):
            raise ValueError('audit_failed')
        report = json.loads(result.stdout)
        lists = ('static_duplicates', 'conflict_notes', 'unregistered', 'wildcard_exposed', 'tunnel_checks')
        if not isinstance(report, dict) or any(not isinstance(report.get(k), list) for k in lists) or not isinstance(report.get('host_errors'), dict):
            raise ValueError('invalid_audit')
        tunnels = report['tunnel_checks']
        if any(not isinstance(t, dict) or type(t.get('ok')) is not bool for t in tunnels):
            raise ValueError('invalid_tunnel_status')
        failed_hosts = [h for h in ('book', 'mini') if h in report['host_errors']]
        return {'ok': True, 'scanned_at': dt.datetime.now().astimezone().isoformat(timespec='seconds'),
                'complete': not failed_hosts, 'unavailable_hosts': failed_hosts,
                'static_duplicates': len(report['static_duplicates']), 'known_risks': len(report['conflict_notes']),
                'unregistered': len(report['unregistered']), 'wildcard_exposed': len(report['wildcard_exposed']),
                'tunnels_total': len(tunnels), 'tunnels_failed': sum(not t['ok'] for t in tunnels)}
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError):
        return {'ok': False, 'error': '端口体检暂不可用'}


def collect_storage_and_backups() -> dict[str, Any]:
    du_book = shutil.disk_usage("/")
    book_free_gb = round(du_book.free / 1e9, 1)
    book_total_gb = round(du_book.total / 1e9, 1)

    legacy_router_dir = HOME / ".cc-switch"
    legacy_router_files = []
    legacy_router_bytes = 0
    if legacy_router_dir.is_dir():
        for p in legacy_router_dir.iterdir():
            if p.is_file() and (".bak" in p.name or "backup" in p.name or p.name.startswith("ccs-backup")):
                sz = p.stat().st_size
                legacy_router_bytes += sz
                legacy_router_files.append(p.name)

    tcc_baks = sorted((STATE_DIR / "tcc_backups").glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True) if (STATE_DIR / "tcc_backups").is_dir() else []
    magpie_cockpit_baks = sorted((STATE_DIR / "magpie_cockpit_backups").glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True) if (STATE_DIR / "magpie_cockpit_backups").is_dir() else []
    evolve_git = STATE_DIR / "agent-evolve-history.git"
    evolve_head = ""
    if evolve_git.is_dir():
        try:
            evolve_head = subprocess.check_output(
                ["/usr/bin/git", f"--git-dir={evolve_git}", "log", "-1", "--format=%h %ci %s"],
                timeout=3,
                text=True,
            ).strip()
        except Exception:
            pass

    return {
        "book_disk_free_gb": book_free_gb,
        "book_disk_total_gb": book_total_gb,
        "book_disk_target_gb": 150,
        "book_below_target": book_free_gb < 150,
        "mole_installed": bool(shutil.which("mo")),
        "legacy_router_backups": {
            "count": len(legacy_router_files),
            "size_gb": round(legacy_router_bytes / 1e9, 2),
            "path": str(legacy_router_dir),
            "note": "只读审计发现大量历史 .db.bak 备份，可在确认后手工精简",
        },
        "safety_backups": [
            {
                "name": "TCC 系统权限库备份",
                "count": len(tcc_baks),
                "latest": dt.datetime.fromtimestamp(tcc_baks[0].stat().st_mtime).strftime("%Y-%m-%d %H:%M") if tcc_baks else "暂无",
                "path": str(STATE_DIR / "tcc_backups"),
            },
            {
                "name": "Magpie 写入前自动快照",
                "count": len(magpie_cockpit_baks),
                "latest": dt.datetime.fromtimestamp(magpie_cockpit_baks[0].stat().st_mtime).strftime("%Y-%m-%d %H:%M") if magpie_cockpit_baks else "尚未触发写入",
                "path": str(STATE_DIR / "magpie_cockpit_backups"),
            },
            {
                "name": "AI 自进化档案 Git 快照",
                "count": 1 if evolve_head else 0,
                "latest": evolve_head or "未知",
                "path": str(evolve_git),
            },
        ],
    }


def collect_projects_index() -> list[dict[str, Any]]:
    ports_data = collect_ports()
    ports_by_proj: dict[str, list[dict[str, Any]]] = {}
    for p in ports_data.get("ports") or []:
        proj = str(p.get("project") or "")
        if proj:
            ports_by_proj.setdefault(proj, []).append(p)

    items: list[dict[str, Any]] = []
    if not PROJECTS_DIR.is_dir():
        return items
    for p in sorted(PROJECTS_DIR.iterdir(), reverse=True):
        if not p.is_dir() or p.name.startswith("."):
            continue
        has_git = (p / ".git").exists()
        has_readme = (p / "README.md").is_file() or (p / "项目总览.md").is_file()
        linked_ports = ports_by_proj.get(p.name, [])
        mtime = dt.datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        items.append(
            {
                "name": p.name,
                "path": str(p),
                "updated_at": mtime,
                "has_git": has_git,
                "has_doc": has_readme,
                "ports": [{"port": x["port"], "host": x["host"], "status": x.get("status"), "service": x.get("service")} for x in linked_ports],
                "running_ports": sum(1 for x in linked_ports if x.get("status") == "running" or x.get("book_listening")),
            }
        )
    return items


def inspect_project_detail(project_name: str) -> dict[str, Any]:
    safe_name = pathlib.Path(project_name).name
    p = (PROJECTS_DIR / safe_name).resolve()
    if not str(p).startswith(str(PROJECTS_DIR.resolve())) or not p.is_dir():
        return {"ok": False, "reason": "project_not_found"}

    size_mb = None
    try:
        out = subprocess.check_output(["/usr/bin/du", "-sk", str(p)], timeout=6, text=True)
        size_mb = round(int(out.split()[0]) / 1024.0, 1)
    except Exception:
        pass

    git_info: dict[str, Any] = {"is_repo": (p / ".git").exists()}
    if git_info["is_repo"]:
        try:
            branch = subprocess.check_output(["/usr/bin/git", "-C", str(p), "rev-parse", "--abbrev-ref", "HEAD"], timeout=3, text=True).strip()
            dirty = subprocess.check_output(["/usr/bin/git", "-C", str(p), "status", "--porcelain"], timeout=3, text=True).splitlines()
            last_commit = subprocess.check_output(["/usr/bin/git", "-C", str(p), "log", "-1", "--format=%h %ci %s"], timeout=3, text=True).strip()
            git_info.update({"branch": branch, "dirty_count": len(dirty), "dirty_sample": dirty[:10], "last_commit": last_commit})
        except Exception:
            pass

    doc_excerpt = ""
    doc_name = ""
    for cand in ("docs/需求与方案对齐.md", "项目总览.md", "README.md", "交接.md"):
        fp = p / cand
        if fp.is_file():
            doc_name = cand
            doc_excerpt = fp.read_text(encoding="utf-8", errors="ignore")[:2600]
            break

    ports_data = collect_ports()
    linked_ports = [x for x in (ports_data.get("ports") or []) if x.get("project") == safe_name]
    top_files = sorted([c.name + ("/" if c.is_dir() else "") for c in p.iterdir() if not c.name.startswith(".")])[:30]
    return {
        "ok": True,
        "name": safe_name,
        "path": str(p),
        "size_mb": size_mb,
        "git": git_info,
        "doc_name": doc_name,
        "doc_excerpt": doc_excerpt,
        "ports": linked_ports,
        "files": top_files,
    }


def collect_agents_presence() -> list[dict[str, Any]]:
    running_ps = ""
    try:
        running_ps = subprocess.check_output(["/bin/ps", "-Ao", "comm"], timeout=3, text=True).lower()
    except Exception:
        pass
    catalog = [
        {"id": "codex", "name": "Codex", "host": "Book + Mini", "role": "主力编码/工程执行/系统改造", "proc": "chatgpt", "app": "/Applications/ChatGPT.app"},
        {"id": "hermes", "name": "Hermes", "host": "Mini 24h + Book", "role": "统一个人中枢/微信飞书/定时进化", "proc": "hermes", "app": "/Applications/Hermes.app"},
        {"id": "workbuddy", "name": "WorkBuddy", "host": "Book + Mini", "role": "桌面协作/内置免费模型通道", "proc": "workbuddy", "app": "/Applications/WorkBuddy.app"},
        {"id": "claude", "name": "Claude", "host": "Book + Mini", "role": "顾问评审/长文分析", "proc": "claude", "app": "/Applications/Claude.app"},
        {"id": "cursor", "name": "Cursor", "host": "Book + Mini", "role": "IDE 交互开发", "proc": "cursor", "app": "/Applications/Cursor.app"},
        {"id": "orca", "name": "Orca", "host": "Book", "role": "真实多 Agent 蜂群并行编排", "proc": "orca", "app": "/Applications/Orca.app"},
        {"id": "grokbot", "name": "Grok Bot", "host": "Book + Mini", "role": "53 个 X 博主监控与日更", "proc": "grok", "app": "/Applications/Grok Bot.app"},
        {"id": "quant_dsh", "name": "量化工作台", "host": "Book + Mini", "role": "A 股独立量化研究应用", "proc": "quant", "app": "/Applications/量化工作台.app"},
    ]
    out = []
    for a in catalog:
        out.append(
            {
                **a,
                "installed": pathlib.Path(a["app"]).exists(),
                "running_on_book": a["proc"] in running_ps,
            }
        )
    return out


LAUNCH_AGENT_ZH: dict[str, tuple[str, str]] = {
    "ai.hermes.gateway": ("Hermes 24小时总控网关", "常驻接收飞书/微信消息，调度所有定时汇报与自进化"),
    "com.local.workspace-git-review": ("工作区 Git 变更巡检", "每 2 分钟扫描工程改动并记录状态"),
    "local.dual-mac-agents": ("双机 Agent 互通桥接", "维持 MacBook 与 Mac mini 跨机派单与回执通信"),
    "local.dual-mac-amv-daily": ("0AMV 活跃市值每日更新", "收盘后同步流通股本并计算最新活跃市值日线"),
    "local.dual-mac-bilinote-sync": ("B站收藏自动转写归档", "免登录读取 B 站公开收藏夹，转写摘要并存入 Obsidian"),
    "local.dual-mac-billing-sync": ("大模型账单双机同步", "每 15 分钟把两台电脑的模型账单聚合到统一台账"),
    "local.dual-mac-config-pull": ("双机配置与技能拉取", "每 2 分钟同步两台电脑的共用配置、MCP 与 Skill"),
    "local.dual-mac-dingtalk-watch": ("钉钉消息实时监控", "实时监听钉钉消息并按重要性筛选，过滤留学垃圾群"),
    "local.dual-mac-evolve-daily": ("每日 AI 自进化与视野生成", "每天执行需求雷达、官方 MCP 巡检和视野拓展，并推飞书"),
    "local.dual-mac-evolve-sync": ("共享自进化档案即时同步", "监测 AI 自进化档案变动，立即在双机间同步"),
    "local.dual-mac-fleet-cockpit": ("全设备与 AI 集群总控台", "本页面主服务，提供实时拓扑、Magpie 路由控制与日志操作"),
    "local.dual-mac-fandai-guard": ("反代 Gemini 上传加速与防 408 中继", "物理网卡直连加速 + 大图智能瘦身 + 408 透明重试，根治大上下文上传超时"),
    "local.dual-mac-fleet-cockpit-app": ("全设备中控台菜单栏应用", "轻量原生 Swift 菜单栏与桌面窗口入口，随时查看实时指标"),
    "local.dual-mac-fleet-probe": ("Mac mini 轻量化硬件探针", "在 Mac mini 采集硬件、进程、股票与任务状态供总控台读取"),
    "local.dual-mac-self-heal": ("双机零 Token 自动巡检自愈", "每 15 分钟检查核心端口、轮转超大日志并守底内存与磁盘"),
    "local.dual-mac-codex-evolve": ("Codex 每日直觉与技能演进", "融合 ECC Instincts 与 Lamarck 机制，扫描会话提炼规则并推飞书审批"),
    "local.dual-mac-hermes-webui": ("Hermes 本地网页界面", "提供本机浏览器直接访问 Hermes 的交互界面"),
    "local.dual-mac-media-watch": ("博主视频与直播定时追踪", "追踪常士杉等博主更新并自动走转写归档链路"),
    "local.dual-mac-minute-kline": ("A 股 1 分钟 K 线增量拉取", "交易时段拉取全市场 1 分钟线，滚动保留最近 7 天"),
    "local.dual-mac-quant-db-sync": ("量化数据库双机同步", "把 Mac mini 更新好的股票数据库同步回 MacBook"),
    "local.dual-mac-stockdb-daily-retry": ("股票日线收盘增量补齐", "每日收盘后拉取全市场日 K 线，失败时自动重试补漏"),
    "local.dual-mac-stockdb-reader": ("StockDB 股票只读查询服务", "为双机量化工作台与 AI 提供高速只读股票行情查询"),
    "local.dual-mac-stockdb-refresh": ("股票全量历史刷新任务", "按需手动触发的股票底座全量修复与重算脚本"),
    "local.dual-mac-tdx-public-daily": ("通达信板块与公开行情同步", "每小时同步通达信公开行情与行业概念板块快照"),
    "local.dual-mac-usage-unified": ("双机 Token 用量汇总", "每 5 分钟汇总两台电脑今日与近 7 日大模型消耗"),
    "local.dual-mac-voice-bridge": ("双机语音转写桥接服务", "为语音输入与录音文件提供本地高速转文字服务"),
    "local.dual-mac-voicememo-watch": ("iPhone 语音备忘录自动转写", "监听手机同步来的语音备忘录，自动转文字存入笔记"),
    "local.dual-mac-wechat-mirror": ("微信聊天数据增量镜像", "每 3 分钟把 MacBook 微信增量同步给 Mac mini 供分析"),
    "local.dual-mac-weflow-control": ("WeFlow 微信中控服务", "在 Mac mini 管理微信消息读取、群聊总结与发送调度"),
    "local.dual-mac-weflow-tunnel": ("WeFlow 跨机加密隧道", "打通 MacBook 与 Mac mini 的 5031/22003 双向 SSH 通道"),
    "local.dual-mac-weflow-web": ("WeFlow 网页查看入口", "MacBook 无需安装客户端，通过隧道直接看微信分析"),
    "local.dual-mac-xhs-safe-sync": ("小红书收藏防风控同步", "按安全限速批量抓取小红书收藏并转写进 Obsidian"),
    "local.dual-mac-xhs-safe-unfav": ("小红书已入库自动取消收藏", "把已经安全入库笔记的小红书帖子低速取消收藏"),
    "local.dualmac.mcpsync": ("双机 MCP 工具配置同步", "定时校验并同步两台电脑的 MCP 插件清单"),
    "local.mu-forge.book-worker": ("多智能体任务执行器 (MuForge)", "后台接单执行多 Agent 编排任务的本地工作进程"),
    "local.weflowhub.file-match": ("微信附件与高清图匹配", "每 30 分钟整理并关联微信聊天里的图片和文件"),
    "local.weflowhub.file-sync": ("微信媒体文件每日备份", "每天把聊天附件增量归档同步，避免重复占用"),
    "local.weflowhub.mini-observer": ("Mac mini 微信实时观察器", "每分钟巡检最新群聊与私聊消息，供日报提炼"),
}

STOCK_SOURCE_ZH: dict[tuple[str, str], str] = {
    ("stockdb-local", "raw"): "本地 StockDB A股日线（不复权）",
    ("stockdb-local", "qfq"): "本地 StockDB A股日线（前复权）",
    ("stockdb-local", "hfq"): "本地 StockDB A股日线（后复权）",
    ("tencent:public_stock_daily_empty_adjust_day", "raw"): "腾讯公开行情 A股日线（不复权）",
    ("tencent:public_stock_daily_qfq", "qfq"): "腾讯公开行情 A股日线（前复权）",
    ("tencent:public_stock_daily_hfq", "hfq"): "腾讯公开行情 A股日线（后复权）",
    ("tencent:public_index_daily_empty_adjust_day", "raw"): "腾讯公开行情 指数日线（不复权）",
    ("akshare-em:stock_zh_a_hist:raw", "raw"): "东方财富 A股历史日线（不复权）",
    ("akshare-em:stock_zh_a_hist:adjusted", "qfq"): "东方财富 A股历史日线（前复权）",
    ("akshare-em:stock_zh_a_hist:adjusted", "hfq"): "东方财富 A股历史日线（后复权）",
    ("akshare:stock_zh_a_hist_tx", "raw"): "腾讯通道 A股日线备份（不复权）",
    ("akshare:stock_zh_index_daily_em", "raw"): "东方财富 大盘指数日线（不复权）",
    ("akshare:stock_zh_index_daily_tx", "raw"): "腾讯通道 大盘指数日线（不复权）",
}


def _format_trigger_zh(trigger: str) -> str:
    t = str(trigger or "").strip()
    if t == "daemon:KeepAlive":
        return "常驻后台（断线自启）"
    if t == "event:WatchPaths":
        return "文件变动即刻触发"
    if t == "cron:Calendar":
        return "按日程定时运行"
    if t == "manual":
        return "手动按需触发"
    m = re.match(r"interval:(\d+)s", t)
    if m:
        sec = int(m.group(1))
        if sec >= 86400:
            return f"每 {sec // 86400} 天一次"
        if sec >= 3600:
            return f"每 {sec // 3600} 小时一次"
        if sec >= 60:
            return f"每 {sec // 60} 分钟一次"
        return f"每 {sec} 秒一次"
    return t or "自动调度"


def _enrich_launch_agents(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for it in items:
        lbl = str(it.get("label") or "")
        zh_name, zh_desc = LAUNCH_AGENT_ZH.get(lbl, (lbl.replace("local.", "").replace("com.local.", ""), "双机后台自动化服务"))
        host = str(it.get("host") or "")
        out.append(
            {
                **it,
                "zh_name": zh_name,
                "zh_desc": zh_desc,
                "trigger_zh": _format_trigger_zh(str(it.get("trigger") or "")),
                "host_zh": "MacBook 主力机" if host == "book" else ("Mac mini 中枢" if host == "mini" else host),
            }
        )
    return out


def _enrich_stock_sources(stock_dict: dict[str, Any]) -> dict[str, Any]:
    hub = (stock_dict or {}).get("realtime_hub")
    if isinstance(hub, dict) and isinstance(hub.get("historical_sources"), list):
        adj_map = {"raw": "不复权", "qfq": "前复权", "hfq": "后复权"}
        new_hist = []
        for s in hub["historical_sources"]:
            sid = str(s.get("source_id") or "")
            adj = str(s.get("adjustment") or "")
            zh = STOCK_SOURCE_ZH.get((sid, adj)) or f"{sid}（{adj_map.get(adj, adj)}）"
            new_hist.append(
                {
                    **s,
                    "zh_name": zh,
                    "adjustment_zh": adj_map.get(adj, adj),
                    "bar_kind_zh": "日线" if s.get("bar_kind") == "daily" else str(s.get("bar_kind") or ""),
                }
            )
        hub = {**hub, "historical_sources": new_hist}
        stock_dict = {**stock_dict, "realtime_hub": hub}
    return stock_dict



def _usage_kpi(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Keep request counts that were counted. Cost and cache stay unknown until measured."""
    src: dict[str, Any] = {}
    if isinstance(payload, dict):
        summary = payload.get("summary")
        totals = payload.get("totals")
        if isinstance(summary, dict) and "request_count" in summary:
            src = summary
        elif isinstance(totals, dict):
            src = {
                "request_count": totals.get("request_count", totals.get("requests")),
                "total_cost_usd": totals.get("total_cost_usd", totals.get("cost_usd")),
                "cache_hit_rate": totals.get("cache_hit_rate"),
            }
    requests = src.get("request_count")
    cost = src.get("total_cost_usd")
    rate = src.get("cache_hit_rate")
    return {
        "request_count": requests if type(requests) is int and requests >= 0 else None,
        "total_cost_usd": cost if type(cost) in (int, float) else None,
        "cache_hit_rate": rate if type(rate) in (int, float) else None,
    }


def _kpi_count(kpi: dict[str, Any]) -> str:
    count = kpi.get("request_count")
    return str(count) if type(count) is int else "未知"


def _kpi_money(kpi: dict[str, Any]) -> str:
    cost = kpi.get("total_cost_usd")
    return f"${cost:.2f}" if type(cost) in (int, float) else "费用未知"


def _kpi_cache(kpi: dict[str, Any]) -> str:
    rate = kpi.get("cache_hit_rate")
    return f"{rate}%" if type(rate) in (int, float) else "未知"


def tool_route_status(*, include_domains: bool = False) -> tuple[dict, dict]:
    # A partially written Personal Suite registry must not take down the device overview.
    try:
        domains = (capability_router.load_routes().get("domains") or {}) if include_domains else {}
        return domains, capability_router.get_rsi_status()
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}, {"ok": False, "reason": "tool_routes_unavailable"}


def build_overview_and_alerts() -> dict[str, Any]:
    jobs = {
        "book_hw": (1.8, mini_probe.peek_hardware),
        "book_net": (1.8, mini_probe.peek_network_and_wifi),
        "book_procs": (3.0, lambda: mini_probe.sample_top_processes(12)),
        "book_la": (15.0, lambda: mini_probe.sample_launch_agents("book")),
        "mini_snap": (2.5, fetch_mini_snapshot),
        "tailscale": (15.0, collect_tailscale),
        "mobiles": (25.0, collect_apple_mobile_devices),
        "ports": (5.0, collect_ports),
        "magpie_overview": (4.0, _overview_magpie_snapshot),
        "ccs_today_kpi": (4.0, lambda: magpie_control.get_usage_analytics(period="today", limit=1)),
        "storage": (30.0, collect_storage_and_backups),
        "usage": (20.0, lambda: usage_unified.read_unified()),
        "rsi": (10.0, lambda: tool_route_status()[1]),
        "radar": (10.0, need_radar_rsi.get_status),
        "codex_evo_summary": (15.0, lambda: codex_self_evolve.get_status(include_all=False)),
        "book_self_heal": (15.0, mini_probe.sample_self_heal_status),
        "browsers": (30.0, vault_blind_fill.check_browsers_status),
        "agents_presence": (15.0, collect_agents_presence),
    }
    pending = {key: _OVERVIEW_POOL.submit(_cached, key, ttl, fn) for key, (ttl, fn) in jobs.items()}
    values = {key: future.result() for key, future in pending.items()}
    book_hw, book_net, book_procs, book_agents = (values[key] for key in ("book_hw", "book_net", "book_procs", "book_la"))
    mini, tailscale, mobiles, ports, ccs = (values[key] for key in ("mini_snap", "tailscale", "mobiles", "ports", "magpie_overview"))
    ccs_today, storage, usage = (values[key] for key in ("ccs_today_kpi", "storage", "usage"))
    rsi, radar, codex_evo, book_heal = (values[key] for key in ("rsi", "radar", "codex_evo_summary", "book_self_heal"))
    browsers, agents_list = values["browsers"], values["agents_presence"]
    gateway_online = magpie_control.gateway_runtime()["online"]
    feishu_cfg = feishu_hub_push.load_hub_config()

    book_agents_zh = _enrich_launch_agents(book_agents)
    mini_agents_zh = _enrich_launch_agents(list(mini.get("launch_agents") or []))
    mini_enriched = {k: v for k, v in mini.items() if k not in ("stock", "factor_swarm")}
    mini_enriched["launch_agents"] = mini_agents_zh
    if isinstance(mini.get("gateway_activity"), dict):
        mini_enriched["gateway_activity"] = {
            k: v for k, v in mini["gateway_activity"].items() if k != "verification"
        }

    alerts: list[dict[str, Any]] = []
    score = 100

    if not mini.get("online"):
        score -= 25
        alerts.append({"id": "mini-offline", "severity": "error", "category": "设备集群", "title": "Mac mini 探针离线", "detail": mini.get("error") or "21001 不可达", "target_tab": "fleet", "host": "mini", "target_peer": "mini-hermes", "target_agent_label": "Mac mini Hermes"})
    else:
        m_mem = (mini.get("hardware") or {}).get("memory_pct") or 0
        if m_mem >= 85:
            score -= 12
            alerts.append({"id": "mini-mem", "severity": "warn", "category": "设备集群", "title": f"Mac mini 内存偏高 ({m_mem}%)", "detail": "16GB 统一内存接近警戒线，建议检查高内存进程", "target_tab": "fleet", "host": "mini", "target_peer": "mini-hermes", "target_agent_label": "Mac mini Hermes"})

    if storage.get("book_below_target"):
        score -= 8
        alerts.append({"id": "book-disk", "severity": "warn", "category": "磁盘存储", "title": f"MacBook 主盘空闲 {storage['book_disk_free_gb']} GB < 150 GB 目标线", "detail": "可在「网络与设备」查看只读清理建议", "target_tab": "fleet", "host": "book", "target_peer": "book-codex", "target_agent_label": "MacBook Codex"})

    router_bak_gb = (storage.get("legacy_router_backups") or {}).get("size_gb") or 0
    if router_bak_gb >= 2.0:
        score -= 4
        alerts.append({"id": "ccs-bak", "severity": "info", "category": "磁盘存储", "title": f"旧路由历史备份占 {router_bak_gb} GB", "detail": f"共 {storage['legacy_router_backups']['count']} 份历史备份文件（只读提示，未自动删除）", "target_tab": "fleet", "host": "book", "target_peer": "book-codex", "target_agent_label": "MacBook Codex"})

    mini_peer = next((p for p in (tailscale.get("peers") or []) if not p.get("is_self") and
                      (p.get("is_mini") or "mini" in (p.get("name") or "").lower())), None)
    # Using Tailscale (direct or relay) when away from home is normal working mode, not an alert.

    hub = (mini.get("stock") or {}).get("realtime_hub") or {}
    all_la = list(book_agents_zh) + list(mini_agents_zh)
    # com.local.workspace-git-review returns exit 1 intentionally when nested sub-repos are outside allowlist
    git_review_flag = [a for a in all_la if a.get("label") == "com.local.workspace-git-review" and not a.get("healthy") and a.get("last_exit") == 1]
    bad_la = [a for a in all_la if not a.get("healthy") and a.get("label") != "com.local.workspace-git-review"]
    if bad_la:
        score -= min(12, len(bad_la) * 3)
        has_mini_bad = any(a.get("host") == "mini" for a in bad_la)
        alerts.append({
            "id": "bad-launchagents",
            "severity": "warn",
            "category": "后台任务",
            "title": f"{len(bad_la)} 个后台任务异常或未启动",
            "detail": "、".join(a["zh_name"] for a in bad_la[:3]),
            "target_tab": "automations",
            "host": "mini" if has_mini_bad else "book",
            "target_peer": "mini-hermes" if has_mini_bad else "book-codex",
            "target_agent_label": "Mac mini Hermes" if has_mini_bad else "MacBook Codex",
        })
    elif git_review_flag:
        alerts.append({"id": "git-review", "severity": "info", "category": "工作区安全", "title": "Git 巡检发现未收录的嵌套子仓", "detail": "project-0018 与 project-0072 为独立子仓库，属正常安全拦截（非服务故障）", "target_tab": "projects", "host": "book", "target_peer": "book-codex", "target_agent_label": "MacBook Codex"})

    unhealthy_ccs = (ccs.get("summary") or {}).get("providers_unhealthy") or 0
    if unhealthy_ccs:
        score -= min(8, unhealthy_ccs * 2)
        alerts.append({"id": "ccs-unhealthy", "severity": "warn", "category": "模型网关", "title": f"模型网关有 {unhealthy_ccs} 个供应商健康检查异常", "detail": "前往「供应商与路由」一键探活或调整容灾队列", "target_tab": "gw-providers", "host": "book", "target_peer": "book-codex", "target_agent_label": "MacBook Codex"})

    if rsi.get("reason") == "tool_routes_unavailable":
        alerts.append({"id": "tool-routes-unavailable", "severity": "warn", "category": "智能体路由",
                       "title": "工具路由配置暂时无法读取", "detail": "请检查 Personal Suite 路由文件的完整性。其他设备状态仍会更新。",
                       "target_tab": "agents", "host": "book"})
    if rsi.get("open_circuits"):
        score -= 6
        alerts.append({"id": "rsi-circuit", "severity": "warn", "category": "智能体路由", "title": f"{len(rsi['open_circuits'])} 条工具路由处于熔断状态", "detail": "、".join(rsi["open_circuits"]), "target_tab": "agents", "host": "mini", "target_peer": "mini-hermes", "target_agent_label": "Mac mini Hermes"})

    try:
        bill_alerts = billing_ledger.cached_alerts_only()
    except Exception:
        bill_alerts = []
    if bill_alerts:
        crit_b = [a for a in bill_alerts if a.get("level") == "critical"]
        score -= min(8, len(bill_alerts) * 2)
        alerts.append({
            "id": "billing-low-or-expiring",
            "severity": "error" if crit_b else "warn",
            "category": "付费与余额",
            "title": f"{len(bill_alerts)} 项余额不足或会员临期",
            "detail": "；".join(f"{a['name']}：{a['reason']}" for a in bill_alerts[:3]),
            "target_tab": "billing-ledger",
            "host": "book",
            "target_peer": "book-codex",
            "target_agent_label": "MacBook Codex",
        })

    codex_ready_cnt = len(codex_evo.get("ready_for_promotion") or [])
    codex_sk_prop_cnt = len(codex_evo.get("pending_skill_proposals") or [])
    pending_approvals = (
        int(rsi.get("pending_proposals_count") or 0)
        + int(radar.get("pending_needs_count") or 0)
        + codex_ready_cnt
        + codex_sk_prop_cnt
    )
    score = max(0, min(100, score))

    iphone = next((d for d in mobiles if d["type"] == "iphone" and d["online"]), None) or next((d for d in mobiles if d["type"] == "iphone"), None)
    watch = next((d for d in mobiles if d["type"] == "watch" and d["online"]), None) or next((d for d in mobiles if d["type"] == "watch"), None)
    ipad = next((d for d in mobiles if d["type"] == "ipad" and d["online"]), None) or next((d for d in mobiles if d["type"] == "ipad"), None)
    tunnels = [p for p in (ports.get("ports") or []) if p.get("tunnel_target") or p.get("port") in (5031, 8794, 15722, 22003)]
    magpie_kpi = _usage_kpi(ccs_today)

    browsers_ready = sum(1 for b in (browsers or {}).values() if b.get("bitwarden_extension_installed"))
    mini_tx_gb = round(((mini_peer or {}).get("tx_bytes") or 0) / 1e9, 2)
    mini_rx_gb = round(((mini_peer or {}).get("rx_bytes") or 0) / 1e9, 2)
    hub_quotes = hub.get("quote_objects") or 0
    hermes_cron_cnt = len(mini.get("hermes_crons") or [])

    topology = {
        "nodes": [
            {
                "id": "iphone",
                "label": iphone["name"] if iphone else "iPhone 15 Pro",
                "col": 0,
                "subtitle": iphone.get("model", "iPhone 15 Pro") if iphone else "iPhone 15 Pro",
                "role": "短信取码 · 语音转写 · 太极真机",
                "online": bool(iphone and iphone.get("online")),
                "state": iphone.get("state_zh") if iphone else "未知",
                "locked": bool(read_iphone_lock().get("locked")),
                "badges": [
                    "真机已锁定" if read_iphone_lock().get("locked") else "真机空闲",
                    "短信取码",
                    "语音同步",
                ],
            },
            {
                "id": "watch_ipad",
                "label": "Apple Watch & iPad M3",
                "col": 0,
                "subtitle": "Watch S10 · iPad Air M3",
                "role": "穿戴健康与提醒 · 平板大屏协同",
                "online": bool((watch and watch.get("online")) or (ipad and ipad.get("online"))),
                "state": f"手表:{'在线' if (watch and watch.get('online')) else '离线'} · 平板:{'在线' if (ipad and ipad.get('online')) else '离线'}",
                "badges": ["手表S10", "平板M3", "内网组网"],
            },
            {
                "id": "book",
                "label": "MacBook Pro（主力开发机）",
                "col": 1,
                "subtitle": f"192.0.2.12 · {len(book_agents_zh)} 任务 · {browsers_ready} 浏览器",
                "role": "主力编码 · 微信发送 · 浏览器盲填",
                "ip": "192.0.2.12",
                "online": True,
                "cpu_pct": book_hw.get("cpu_pct"),
                "memory_pct": book_hw.get("memory_pct"),
                "disk_free_gb": book_hw.get("disk_free_gb"),
                "badges": ["Codex", "Hermes", f"{browsers_ready}浏览器"],
            },
            {
                "id": "mini",
                "label": "Mac mini（24小时算力中枢）",
                "col": 2,
                "subtitle": f"192.0.2.11 · {len(mini_agents_zh)} 守护 · {hermes_cron_cnt} 定时",
                "role": "Hermes · WeFlow · 行情 8794 · 进化",
                "ip": "192.0.2.11",
                "online": bool(mini.get("online")),
                "cpu_pct": (mini.get("hardware") or {}).get("cpu_pct"),
                "memory_pct": (mini.get("hardware") or {}).get("memory_pct"),
                "disk_free_gb": (mini.get("hardware") or {}).get("disk_free_gb"),
                "latency_ms": mini.get("probe_latency_ms"),
                "badges": ["Hermes", "WeFlow", "行情8794"],
            },
            {
                "id": "gw_llm",
                "label": "大模型统一网关 (Magpie)",
                "col": 3,
                "subtitle": f"端口 3425 · 今日 {_kpi_count(magpie_kpi)} 次 · {_kpi_money(magpie_kpi)}",
                "role": f"{(ccs.get('summary') or {}).get('providers_total', 0)} 供应商 · 缓存命中 {_kpi_cache(magpie_kpi)}",
                "online": gateway_online,
                "state": f"生效 {(ccs.get('summary') or {}).get('providers_current', 0)} · 容灾 {(ccs.get('summary') or {}).get('providers_failover', 0)} 源",
                "icons": [magpie_control.MAGPIE_ICON, "/assets/icons/codex.png", "/assets/icons/claude.png"],
                "badges": [f"MCP {(ccs.get('summary') or {}).get('mcp_total', 0)}", f"技能 {(ccs.get('summary') or {}).get('skills_total', 0)}", "代理 1082"],
            },
            {
                "id": "gw_comms",
                "label": "消息通知与协同通道",
                "col": 3,
                "subtitle": "飞书 4 频道 · 微信收发 · 钉钉 · QQ邮箱",
                "role": "审批卡片 · 群聊日报 · 验证码提取",
                "online": True,
                "state": "飞书已建群 · 钉钉实时监听",
                "icons": ["/assets/icons/feishu.png", "/assets/icons/wechat.png", "/assets/icons/dingtalk.png", "/assets/icons/qq.png"],
                "badges": ["飞书卡片", "微信双机", "钉钉过滤"],
            },
            {
                "id": "gw_data",
                "label": "股票行情与内容采集源",
                "col": 3,
                "subtitle": f"全市场 {hub_quotes} 标的 · 13 历史源 · 0AMV",
                "role": "B站 / 小红书 / 抖音 / 夸克 → 笔记",
                "online": True,
                "state": f"实时行情:{'正常' if hub.get('status') == 'available' else '待核查'}",
                "icons": ["/assets/icons/stocks.png", "/assets/icons/obsidian.png", "/assets/icons/quark.png"],
                "badges": ["腾讯东财", "B站免登", "小红书"],
            },
        ],
        "links": [
            {
                "id": "iphone-book",
                "source": "iphone",
                "target": "book",
                "layer": "hardware",
                "label": "验证码 · 语音 · 调试",
                "detail": "iMessage 短信验证码自动读取、语音备忘录变动即转写、太极 iOS 真机调试",
                "streams": ["短信验证码自动提取", "语音备忘录自动转文字进笔记", "太极 App 真机安装与调试通道"],
                "healthy": bool(iphone and iphone.get("online")),
            },
            {
                "id": "watch-iphone",
                "source": "watch_ipad",
                "target": "iphone",
                "layer": "hardware",
                "label": "Apple 穿戴接力 · 平板协同",
                "detail": "Apple Watch S10 通知与健康同步，iPad Air M3 经 Tailscale 接入双机网络",
                "streams": ["Watch S10 配对在线", "iPad Tailscale 192.0.2.13"],
                "healthy": bool((watch and watch.get("online")) or (ipad and ipad.get("online"))),
            },
            {
                "id": "book-mini-mesh",
                "source": "book",
                "target": "mini",
                "layer": "hardware",
                "label": f"双机内网 · 发{mini_tx_gb}G / 收{mini_rx_gb}G",
                "detail": f"Tailscale {'直连' if (mini_peer and mini_peer.get('direct')) else '中继'}（当前延迟 {mini.get('probe_latency_ms') or '?'}ms），承载 WeFlow、行情、Agent 互调与档案同步",
                "streams": [
                    "端口 5031：WeFlow 微信只读数据隧道（Book → Mini）",
                    "端口 22003：微信发送反向隧道（Mini → Book 20001）",
                    "端口 8794：A股实时行情与 0AMV 数据隧道",
                    "端口 15722↔15723：双机 Agent 跨机派单桥接",
                    "端口 21001：Mac mini 硬件与任务实时探针",
                    "双向同步：AI 自进化档案 / Obsidian 笔记 / 股票库",
                ],
                "healthy": bool(mini.get("online")),
            },
            {
                "id": "book-llm",
                "source": "book",
                "target": "gw_llm",
                "layer": "ai",
                "label": f"模型网关 3425 · 今日 {_kpi_money(magpie_kpi)}",
                "detail": "Codex / Claude / Cursor / WorkBuddy 统一经 Magpie 路由模型、统计费用并自动容灾",
                "streams": ["60 个模型源统一管理与自动容灾", "13 个 MCP + 105 个技能矩阵", "Shadowrocket 代理 1082 出口"],
                "healthy": True,
            },
            {
                "id": "book-comms",
                "source": "book",
                "target": "gw_comms",
                "layer": "data",
                "label": "飞书推送 · 微信发送 · QQ 邮箱",
                "detail": "MacBook 负责飞书卡片推送、微信实际发送、以及双 QQ 邮箱验证码实时读取",
                "streams": ["飞书 4 频道卡片交互", "微信消息发送出口", "双 QQ 邮箱 IMAP 自动取验证码"],
                "healthy": True,
            },
            {
                "id": "mini-llm",
                "source": "mini",
                "target": "gw_llm",
                "layer": "ai",
                "label": "Hermes 模型调用 · 账单汇总",
                "detail": "Mac mini 上的 Hermes、视频转写摘要与每日进化调用大模型，用量每 5 分钟回传统一账本",
                "streams": ["DeepSeek / Gemini / 智谱调用", "每 5 分钟同步到双机统一 Token 账本"],
                "healthy": bool(mini.get("online")),
            },
            {
                "id": "mini-comms",
                "source": "mini",
                "target": "gw_comms",
                "layer": "data",
                "label": "Hermes 飞书/微信 · 钉钉实时监控",
                "detail": "24 小时在线收消息：飞书长连接、微信群聊观察、钉钉重要消息筛选推送",
                "streams": ["飞书机器人 24 小时在线", "钉钉实时事件监听（屏蔽留学大群）", "每日 22:00 微信群聊总结"],
                "healthy": bool(mini.get("online")),
            },
            {
                "id": "mini-data",
                "source": "mini",
                "target": "gw_data",
                "layer": "data",
                "label": f"行情 {hub_quotes} 标的 · 内容转写",
                "detail": "Mac mini 24 小时拉取全市场股票日线/分钟线，并定时采集 B站/小红书/抖音/YouTube/夸克存入 Obsidian",
                "streams": ["5,558 只股票实时行情 + 1 分钟线", "收盘后 13 历史源对账与 0AMV 算力", "B站/小红书/抖音/常士杉直播转写归档"],
                "healthy": bool(mini.get("online")),
            },
        ],
        "pipelines": [
            {
                "id": "pipe-llm",
                "title": "大模型调度与用量流",
                "steps": "Codex / Hermes → Magpie (3425) → 容灾切源 → 双机统一账本",
                "metric": f"今日 {_kpi_count(magpie_kpi)} 次 · {_kpi_money(magpie_kpi)} · 缓存 {_kpi_cache(magpie_kpi)}",
                "ok": True,
                "target_tab": "gateway",
            },
            {
                "id": "pipe-comms",
                "title": "微信 / 飞书 / 钉钉消息流",
                "steps": "Book 微信镜像 → Mini WeFlow (5031) → Hermes 提炼 → 飞书卡片推送",
                "metric": "双向隧道 5031/22003 · 飞书 4 频道就绪 · 钉钉实时过滤",
                "ok": bool(mini.get("online")),
                "target_tab": "agents",
            },
            {
                "id": "pipe-media",
                "title": "内容收藏转写与自进化流",
                "steps": "B站 / 小红书 / 夸克 / 语音 → Mini 转写 → Obsidian → 双机同步",
                "metric": f"待审批提案 {pending_approvals} 条 · 8 大能力自动兜底路由",
                "ok": True,
                "target_tab": "agents",
            },
        ],
    }

    agents_map = {a["id"]: a for a in agents_list}
    la_ok_cnt = sum(1 for a in all_la if a.get("healthy"))
    la_bad_cnt = len(all_la) - la_ok_cnt
    amv_cnt = (mini_enriched.get("stock") or {}).get("amv_float_shares_count") or 0
    magpie_sum = ccs.get("summary") or {}

    topology3d = {
        "layers": [
            {"id": "hardware", "index": 0, "y": -4.8, "name": "硬件与终端层", "color": "#14b8a6"},
            {"id": "software", "index": 1, "y": -1.6, "name": "软件与网关层", "color": "#38bdf8"},
            {"id": "agents", "index": 2, "y": 1.7, "name": "AI 智能体层", "color": "#22c55e"},
            {"id": "automation", "index": 3, "y": 5.0, "name": "自动化与消息层", "color": "#f59e0b"},
        ],
        "nodes": [
            # Layer 0: Hardware & Devices
            {
                "id": "hw_book", "layer": "hardware", "shape": "laptop", "pos": [-4.6, -4.8, 0.8],
                "label": "MacBook Pro 主力机",
                "metric": f"处理器 {book_hw.get('cpu_pct', '--')}% · 内存 {book_hw.get('memory_pct', '--')}%",
                "sub": f"192.0.2.12 · 盘余 {book_hw.get('disk_free_gb', '--')}G",
                "role": "主力开发、浏览器盲填、微信发送出口、本总控台主机",
                "status": "ok", "action": {"kind": "device", "id": "book"},
            },
            {
                "id": "hw_mini", "layer": "hardware", "shape": "mini", "pos": [4.6, -4.8, 0.8],
                "label": "Mac mini 24h 中枢",
                "metric": f"处理器 {(mini.get('hardware') or {}).get('cpu_pct', '--')}% · 内存 {(mini.get('hardware') or {}).get('memory_pct', '--')}%",
                "sub": f"192.0.2.11 · 延迟 {mini.get('probe_latency_ms') or '--'}ms",
                "role": "24小时常驻中枢：Hermes、WeFlow、StockDB、行情 8794、RSI 巡检",
                "status": "ok" if mini.get("online") else "err", "action": {"kind": "device", "id": "mini"},
            },
            {
                "id": "hw_iphone", "layer": "hardware", "shape": "phone", "pos": [-9.2, -4.8, -1.8],
                "label": iphone["name"] if iphone else "iPhone 15 Pro",
                "metric": iphone.get("state_zh") if iphone else "未连接",
                "sub": "真机已锁定" if read_iphone_lock().get("locked") else "真机空闲 · 短信取码",
                "role": "短信验证码实时提取、语音备忘录自动转写、太极 iOS 真机调试",
                "status": "ok" if (iphone and iphone.get("online")) else "warn", "action": {"kind": "tab", "tab": "fleet"},
            },
            {
                "id": "hw_watch", "layer": "hardware", "shape": "watch", "pos": [-9.6, -4.8, 2.8],
                "label": "Apple Watch S10",
                "metric": "在线已配对" if (watch and watch.get("online")) else "离线",
                "sub": "穿戴健康与提醒",
                "role": "穿戴消息提醒与健康体征同步",
                "status": "ok" if (watch and watch.get("online")) else "muted", "action": {"kind": "tab", "tab": "fleet"},
            },
            {
                "id": "hw_ipad", "layer": "hardware", "shape": "tablet", "pos": [0.0, -4.8, 4.4],
                "label": "iPad Air M3",
                "metric": "在线已配对" if (ipad and ipad.get("online")) else "离线",
                "sub": "192.0.2.13 · 大屏协同",
                "role": "平板端随航与 Tailscale 内网协同",
                "status": "ok" if (ipad and ipad.get("online")) else "muted", "action": {"kind": "tab", "tab": "fleet"},
            },
            # Layer 1: Software & Core Apps
            {
                "id": "app_magpie", "layer": "software", "shape": "hub", "pos": [-2.2, -1.6, -1.8],
                "label": "Magpie 模型网关",
                "metric": f"今日 {_kpi_money(magpie_kpi)} · {_kpi_count(magpie_kpi)} 次",
                "sub": f"端口 3425 · {magpie_sum.get('providers_total', 0)} 源 · 命中 {_kpi_cache(magpie_kpi)}",
                "role": "统一模型路由、容灾切源、13 MCP 与 105 技能控制面、请求日志计费",
                "icons": [magpie_control.MAGPIE_ICON],
                "status": "err" if not gateway_online else "warn" if unhealthy_ccs else "ok",
                "action": {"kind": "tab", "tab": "gw-providers"},
            },
            {
                "id": "app_weflow", "layer": "software", "shape": "server", "pos": [2.8, -1.6, -2.0],
                "label": "WeFlow 微信中控",
                "metric": "隧道 5031 / 22003",
                "sub": "Mini 读取 · Book 发送",
                "role": "微信聊天增量镜像、群聊提炼、高清附件同步与双向加密隧道",
                "icons": ["/assets/icons/weflow.png"],
                "status": "ok" if mini.get("online") else "err", "action": {"kind": "tab", "tab": "quant"},
            },
            {
                "id": "app_stockhub", "layer": "software", "shape": "database", "pos": [7.6, -1.6, 0.2],
                "label": "行情中心 & StockDB",
                "metric": f"{hub_quotes} 标的实时",
                "sub": f"端口 8794 · 13 历史源 · 0AMV {amv_cnt}",
                "role": "全市场 5,558 只股票实时轮询、1 分钟线滚动与多源历史日线底座",
                "icons": ["/assets/icons/stocks.png"],
                "status": "ok" if hub.get("status") == "available" else "warn", "action": {"kind": "tab", "tab": "projects"},
            },
            {
                "id": "app_browsers", "layer": "software", "shape": "app", "pos": [-7.4, -1.6, 0.4],
                "label": "四浏览器盲填矩阵",
                "metric": f"{browsers_ready}/4 浏览器就绪",
                "sub": "Ego / Chrome / Quark / Safari",
                "role": "Bitwarden 密码库盲填与网页自动化执行环境",
                "icons": ["/assets/icons/ego.png", "/assets/icons/chrome.png", "/assets/icons/quark.png", "/assets/icons/safari.png"],
                "status": "ok" if browsers_ready >= 4 else "warn", "action": {"kind": "tab", "tab": "fleet"},
            },
            {
                "id": "app_obsidian", "layer": "software", "shape": "app", "pos": [0.2, -1.6, 3.0],
                "label": "Obsidian & AI 档案",
                "metric": "双机实时同步",
                "sub": "知识库 / 收藏转写 / 自进化记忆",
                "role": "个人知识库、全平台视频笔记归档与跨 Agent 共享自进化档案",
                "icons": ["/assets/icons/obsidian.png"],
                "status": "ok", "action": {"kind": "tab", "tab": "agents"},
            },
            {
                "id": "app_proxy", "layer": "software", "shape": "network", "pos": [-5.4, -1.6, 3.4],
                "label": "Tailscale & 代理 1082",
                "metric": f"发 {mini_tx_gb}G / 收 {mini_rx_gb}G",
                "sub": f"{'P2P直连' if (mini_peer and mini_peer.get('direct')) else '中继'} · 代理 1082",
                "role": "双机与移动设备零信任内网互联及 Shadowrocket 外网加速通道",
                "icons": ["/assets/icons/tailscale.png", "/assets/icons/shadowrocket.png"],
                "status": "ok" if mini.get("online") else "warn", "action": {"kind": "tab", "tab": "fleet"},
            },
            # Layer 2: 8 AI Agents
            {
                "id": "ag_codex", "layer": "agents", "shape": "agent", "pos": [-6.8, 1.7, -1.6],
                "label": "Codex",
                "metric": "主力运行中" if (agents_map.get("codex") or {}).get("running_on_book") else "就绪待命",
                "sub": "主力开发与系统工程",
                "role": "双机主力编码、自动化部署与全栈工程执行",
                "icons": ["/assets/icons/codex.png"],
                "status": "ok" if (agents_map.get("codex") or {}).get("running_on_book") else "info", "action": {"kind": "tab", "tab": "agents"},
            },
            {
                "id": "ag_hermes", "layer": "agents", "shape": "agent_core", "pos": [2.2, 1.7, -1.4],
                "label": "Hermes 总控",
                "metric": f"Mini 24h · {hermes_cron_cnt} 计划",
                "sub": "飞书 / 微信 / 定时进化",
                "role": "24小时个人总控中枢，统一接入飞书、微信与全部定时汇报",
                "icons": ["/assets/icons/hermes.png"],
                "status": "ok" if mini.get("online") else "err", "action": {"kind": "tab", "tab": "agents"},
            },
            {
                "id": "ag_workbuddy", "layer": "agents", "shape": "agent", "pos": [-2.6, 1.7, -2.4],
                "label": "WorkBuddy",
                "metric": "运行中" if (agents_map.get("workbuddy") or {}).get("running_on_book") else "双机就绪",
                "sub": "桌面协作与免费模型通道",
                "role": "桌面日常协作与内置免费高速模型调用",
                "icons": ["/assets/icons/workbuddy.png"],
                "status": "ok" if (agents_map.get("workbuddy") or {}).get("running_on_book") else "info", "action": {"kind": "tab", "tab": "agents"},
            },
            {
                "id": "ag_claude", "layer": "agents", "shape": "agent", "pos": [-8.4, 1.7, 2.0],
                "label": "Claude",
                "metric": "运行中" if (agents_map.get("claude") or {}).get("running_on_book") else "随时可调",
                "sub": "顾问评审与长文分析",
                "role": "代码审查顾问与深度方案论证",
                "icons": ["/assets/icons/claude.png"],
                "status": "ok" if (agents_map.get("claude") or {}).get("running_on_book") else "info", "action": {"kind": "tab", "tab": "agents"},
            },
            {
                "id": "ag_cursor", "layer": "agents", "shape": "agent", "pos": [-4.2, 1.7, 2.4],
                "label": "Cursor",
                "metric": "运行中" if (agents_map.get("cursor") or {}).get("running_on_book") else "随时可调",
                "sub": "IDE 交互开发",
                "role": "可视化代码编辑与局部快速重构",
                "icons": ["/assets/icons/cursor.png"],
                "status": "ok" if (agents_map.get("cursor") or {}).get("running_on_book") else "info", "action": {"kind": "tab", "tab": "agents"},
            },
            {
                "id": "ag_orca", "layer": "agents", "shape": "agent", "pos": [-0.2, 1.7, 2.6],
                "label": "Orca 蜂群",
                "metric": "多工位编排",
                "sub": "复杂任务并行拆解",
                "role": "真实多 Agent 并行蜂群调度引擎",
                "icons": ["/assets/icons/orca.png"],
                "status": "info", "action": {"kind": "tab", "tab": "agents"},
            },
            {
                "id": "ag_grokbot", "layer": "agents", "shape": "agent", "pos": [4.2, 1.7, 2.6],
                "label": "Grok Bot",
                "metric": "53 个 X 博主",
                "sub": "每日 X 情报汇总",
                "role": "常驻监控 X 平台重点关注名单并汇总推送",
                "icons": ["/assets/icons/grokbot.png"],
                "status": "ok", "action": {"kind": "tab", "tab": "agents"},
            },
            {
                "id": "ag_quant", "layer": "agents", "shape": "agent", "pos": [7.8, 1.7, -0.4],
                "label": "量化工作台",
                "metric": "六区协同研究",
                "sub": "A 股回测与 0AMV 分析",
                "role": "接入 StockDB 与 8794 实时行情的 A 股量化投研工作台",
                "icons": ["/assets/icons/quant.png"],
                "status": "ok" if hub.get("status") == "available" else "warn", "action": {"kind": "tab", "tab": "projects"},
            },
            # Layer 3: Automation, Messaging & Content Sources
            {
                "id": "auto_launch", "layer": "automation", "shape": "gear", "pos": [-6.6, 5.0, 0.2],
                "label": f"双机后台守护 ({len(all_la)})",
                "metric": f"正常 {la_ok_cnt} · 异常 {la_bad_cnt}",
                "sub": f"Book {len(book_agents_zh)} + Mini {len(mini_agents_zh)}",
                "role": "覆盖同步、隧道、行情拉取、监控与备份的全部后台常驻与定时服务",
                "icons": ["/assets/icons/automator.png"],
                "status": "warn" if la_bad_cnt else "ok", "action": {"kind": "tab", "tab": "quant"},
            },
            {
                "id": "auto_cron", "layer": "automation", "shape": "clock", "pos": [-1.8, 5.0, -2.0],
                "label": f"Hermes 定时汇报 ({hermes_cron_cnt})",
                "metric": "早报 / 群聊 / 收盘 / 账单",
                "sub": "全天候自动触发推送",
                "role": "每日早报、微信群聊日报、收盘检查、用量汇总与直播追踪",
                "icons": ["/assets/icons/clock.png"],
                "status": "ok", "action": {"kind": "tab", "tab": "quant"},
            },
            {
                "id": "auto_rsi", "layer": "automation", "shape": "spark", "pos": [-1.8, 5.0, 2.4],
                "label": "自进化 & 需求雷达",
                "metric": f"待审批 {pending_approvals} 条",
                "sub": "8 域熔断路由 · 今日视野",
                "role": "每日发现痛点、评估官方新 MCP 并生成个人视野拓展卡片",
                "icons": ["/assets/icons/hermes.png", "/assets/icons/codex.png"],
                "status": "warn" if pending_approvals else "ok", "action": {"kind": "tab", "tab": "agents"},
            },
            {
                "id": "msg_feishu", "layer": "automation", "shape": "msg", "pos": [3.2, 5.0, -2.2],
                "label": "飞书 4 频道中枢",
                "metric": "私聊 / 审批 / 视野 / 量化",
                "sub": "统一交互与卡片审批窗口",
                "role": "手机与电脑统一的 AI 对话、审批卡片和每日报告推送入口",
                "icons": ["/assets/icons/feishu.png"],
                "status": "ok", "action": {"kind": "tab", "tab": "overview"},
            },
            {
                "id": "msg_im", "layer": "automation", "shape": "msg", "pos": [3.4, 5.0, 2.4],
                "label": "微信 / 钉钉 / QQ邮箱",
                "metric": "实时监听 · 自动取码",
                "sub": "屏蔽留学群 · 群聊提炼",
                "role": "微信双机收发、钉钉按重要性筛选推送、双 QQ 邮箱验证码实时读取",
                "icons": ["/assets/icons/wechat.png", "/assets/icons/dingtalk.png", "/assets/icons/qq.png"],
                "status": "ok", "action": {"kind": "tab", "tab": "agents"},
            },
            {
                "id": "src_media", "layer": "automation", "shape": "cloud", "pos": [8.2, 5.0, 0.2],
                "label": "股票与内容外部源",
                "metric": "行情 + B站/小红书/抖音/夸克",
                "sub": "腾讯东财 / 常士杉直播 / 课程",
                "role": "外部股票行情接口与多平台视频收藏自动转写采集源",
                "icons": ["/assets/icons/stocks.png", "/assets/icons/quark.png"],
                "status": "ok", "action": {"kind": "tab", "tab": "quant"},
            },
        ],
        "links": [
            # Hardware mesh
            {"from": "hw_book", "to": "hw_mini", "kind": "hardware", "label": f"Tailscale 内网 · 发{mini_tx_gb}G/收{mini_rx_gb}G"},
            {"from": "hw_iphone", "to": "hw_book", "kind": "hardware", "label": "短信取码 · 语音备忘录 · 真机调试"},
            {"from": "hw_watch", "to": "hw_iphone", "kind": "hardware", "label": "Apple 穿戴接力"},
            {"from": "hw_ipad", "to": "hw_book", "kind": "hardware", "label": "iPad 协同与 Tailscale"},
            # Hardware -> Software
            {"from": "hw_book", "to": "app_magpie", "kind": "ai", "label": "本地模型网关 3425"},
            {"from": "hw_book", "to": "app_browsers", "kind": "hardware", "label": "四浏览器盲填引擎"},
            {"from": "hw_book", "to": "app_proxy", "kind": "hardware", "label": "Shadowrocket 1082 & Tailscale"},
            {"from": "hw_book", "to": "app_obsidian", "kind": "data", "label": "Obsidian 笔记实时同步"},
            {"from": "hw_mini", "to": "app_weflow", "kind": "data", "label": "WeFlow 5031/22003 双向隧道"},
            {"from": "hw_mini", "to": "app_stockhub", "kind": "quant", "label": "Mini 行情中心 8794 & StockDB"},
            {"from": "hw_mini", "to": "app_obsidian", "kind": "data", "label": "Mini 转写归档入库"},
            {"from": "hw_mini", "to": "app_magpie", "kind": "ai", "label": "Mini 账单每 5 分钟回传"},
            # Software -> Agents
            {"from": "app_magpie", "to": "ag_codex", "kind": "ai", "label": "Codex 路由与容灾"},
            {"from": "app_magpie", "to": "ag_hermes", "kind": "ai", "label": "Hermes 模型调用"},
            {"from": "app_magpie", "to": "ag_workbuddy", "kind": "ai", "label": "WorkBuddy 模型通道"},
            {"from": "app_magpie", "to": "ag_claude", "kind": "ai", "label": "Claude 路由"},
            {"from": "app_magpie", "to": "ag_cursor", "kind": "ai", "label": "Cursor 接口"},
            {"from": "app_browsers", "to": "ag_codex", "kind": "hardware", "label": "网页自动化与登录盲填"},
            {"from": "app_weflow", "to": "ag_hermes", "kind": "data", "label": "微信群聊数据喂给 Hermes"},
            {"from": "app_stockhub", "to": "ag_quant", "kind": "quant", "label": "实时行情与 0AMV 数据供给"},
            {"from": "app_obsidian", "to": "ag_codex", "kind": "data", "label": "共享自进化档案读写"},
            {"from": "app_obsidian", "to": "ag_hermes", "kind": "data", "label": "个人长期记忆与日报归档"},
            {"from": "ag_codex", "to": "ag_orca", "kind": "ai", "label": "复杂任务派发蜂群并行"},
            {"from": "ag_codex", "to": "ag_hermes", "kind": "ai", "label": "双机 Agent 跨机互通"},
            # Agents -> Automation & Messaging
            {"from": "ag_codex", "to": "auto_launch", "kind": "hardware", "label": "39 个后台任务编排监控"},
            {"from": "ag_hermes", "to": "auto_cron", "kind": "data", "label": "11 项定时汇报调度"},
            {"from": "ag_hermes", "to": "auto_rsi", "kind": "ai", "label": "每日自进化与视野拓展"},
            {"from": "ag_codex", "to": "auto_rsi", "kind": "ai", "label": "8 域多通道自动兜底路由"},
            {"from": "ag_hermes", "to": "msg_feishu", "kind": "data", "label": "飞书 4 频道卡片与语音交互"},
            {"from": "auto_rsi", "to": "msg_feishu", "kind": "ai", "label": "进化审批卡与视野卡推送"},
            {"from": "ag_hermes", "to": "msg_im", "kind": "data", "label": "微信日报 & 钉钉重要消息转发"},
            {"from": "ag_grokbot", "to": "msg_feishu", "kind": "data", "label": "53 个 X 博主动态汇总"},
            {"from": "ag_quant", "to": "src_media", "kind": "quant", "label": "腾讯/东财/通达信行情拉取"},
            {"from": "auto_cron", "to": "src_media", "kind": "data", "label": "B站/小红书/抖音/夸克采集转写"},
        ],
    }

    base_overview = {
        "ok": True,
        "ts": dt.datetime.now().isoformat(timespec="seconds"),
        "health_score": score if ccs.get('ok') and ccs.get('overview_source_state', 'ok') == 'ok' else None,
        "pending_approvals": pending_approvals,
        "alerts": alerts,
        "topology": topology,
        "topology3d": topology3d,
        "book": {
            "hardware": book_hw,
            "network": book_net,
            "top_processes": book_procs,
            "launch_agents": book_agents_zh,
            "browsers": browsers,
            "self_heal": book_heal,
        },
        "mini": mini_enriched,
        "tailscale": tailscale,
        "mobiles": mobiles,
        "iphone_lock": read_iphone_lock(),
        "storage": storage,
        "usage": {
            "date": usage.get("date"),
            "book_today": (usage.get("book") or {}).get("today"),
            "mini_today": (usage.get("mini") or {}).get("today"),
            "combined_today": (usage.get("combined") or {}).get("today"),
            "combined_7d": {k: v for k, v in ((usage.get("combined") or {}).get("last_7d") or {}).items() if k != "by_model"},
        },
        "magpie_summary": {**(ccs.get("summary") or {}), "source_state": ccs.get('overview_source_state', 'ok' if ccs.get('ok') else 'pending')},
        "magpie_today": magpie_kpi,
        "tunnels": tunnels,
        "feishu": feishu_cfg,
        "codex_evolve_summary": {
            "instincts_total": int(codex_evo.get("instincts_total") or 0),
            "ready_count": codex_ready_cnt,
            "skills_tracked": int(codex_evo.get("skills_tracked") or 0),
            "stable_skills_count": len(codex_evo.get("stable_skills") or []),
            "pending_skill_proposals": codex_sk_prop_cnt,
            "evolution_health_score": int(((codex_evo.get("analytics") or {}).get("evolution_health_score")) or 0),
            "updated_at": codex_evo.get("updated_at") or "",
        },
        "horizon_date": ((radar.get("last_horizon") or [{}])[-1]).get("date") or dt.date.today().isoformat(),
    }
    weflow = _cached("weflow_live", 10.0, v2_collectors.collect_weflow_live_status)
    traffic = v2_collectors.collect_daily_traffic_summary(book_net, (mini_enriched.get("network") or {}))
    sleepless_st = sleepless_control.CONTROLLER.status()
    automations = v2_collectors.collect_automations_center(base_overview, weflow)
    base_overview["weflow"] = weflow
    base_overview["traffic"] = traffic
    base_overview["sleepless"] = sleepless_st
    base_overview["automations_summary"] = {
        "total": automations.get("total", 0),
        "cron_count": automations.get("cron_count", 0),
        "event_count": automations.get("event_count", 0),
        "ok_count": automations.get("ok_count", 0),
        "abnormal_count": automations.get("abnormal_count", 0),
    }
    base_overview["topology3d"] = v2_collectors.build_enhanced_topology3d(
        base_overview, automations, traffic, sleepless_st
    )
    # Plain Chinese rewrite for alerts + surface Hermes Feishu delivery errors cleanly
    for al in base_overview["alerts"]:
        al["title"] = v2_collectors.plain_zh(al.get("title", ""))
        al["detail"] = v2_collectors.plain_zh(al.get("detail", ""))
        if al.get("category") == "后台任务":
            al["target_tab"] = "automations"
    feishu_fail_cnt = sum(1 for t in automations.get("tasks", []) if t.get("missing_feishu_credentials"))
    if feishu_fail_cnt > 0:
        base_overview["alerts"].insert(
            0,
            {
                "severity": "warn",
                "category": "自动化推送",
                "title": f"{feishu_fail_cnt} 条定时任务报告飞书投递凭据缺失",
                "detail": "请核对 Mini 上对应任务的飞书投递配置",
                "target_tab": "automations",
            },
        )
    # Respect approval sensitivity filter for topbar pending badge
    ev_pol = v2_collectors.load_evolution_policy()
    if ev_pol.get("sensitivity") == "quiet":
        base_overview["pending_approvals"] = 0
    elif ev_pol.get("sensitivity") == "balanced":
        base_overview["pending_approvals"] = sum(
            1 for p in ((rsi.get("pending_proposals") or [])) if int(p.get("score") or 0) >= 85
        ) + codex_sk_prop_cnt
    return base_overview


def parse_horizon_markdown(md_text: str) -> dict[str, Any]:
    """Parse HORIZON_GROWTH.md into structured visual cards."""
    clean = re.sub(r"^---[\s\S]*?---\s*", "", md_text or "").strip()
    if not clean:
        return {"ok": False, "title": "", "frontiers": [], "blindspot": "", "micro_action": "", "repos": []}
    title = ""
    frontiers: list[dict[str, str]] = []
    blindspot_lines: list[str] = []
    micro_lines: list[str] = []
    repos: list[dict[str, str]] = []
    section = ""
    for raw in clean.splitlines():
        ln = raw.strip()
        if not ln:
            continue
        if ln.startswith("# ") and not title:
            title = ln[2:].strip()
            continue
        if re.match(r"^\*\*1\.", ln) or "前沿视野" in ln[:16]:
            section = "frontiers"
            continue
        if re.match(r"^\*\*2\.", ln) or "认知盲区" in ln[:16]:
            section = "blindspot"
            continue
        if re.match(r"^\*\*3\.", ln) or "微行动" in ln[:16]:
            section = "micro"
            continue
        if ln.startswith("## ") and ("参考" in ln or "原始" in ln):
            section = "repos"
            continue
        if section == "frontiers" and ln.startswith("- "):
            item = ln[2:].strip()
            m = re.match(r"^\*\*(.+?)\*\*[：:]?\s*(.*)$", item)
            if m:
                frontiers.append({"title": m.group(1).strip(), "body": m.group(2).strip()})
            else:
                frontiers.append({"title": item[:28], "body": item})
        elif section == "blindspot":
            blindspot_lines.append(ln.lstrip("- ").replace("**", ""))
        elif section == "micro":
            micro_lines.append(ln.lstrip("- ").replace("**", ""))
        elif section == "repos" and ln.startswith("- "):
            item = ln[2:].strip()
            m_url = re.search(r"\[(https?://[^\]]+)\]", item)
            url = m_url.group(1) if m_url else ""
            body = re.sub(r"\s*\[https?://[^\]]+\]\s*$", "", item)
            m_repo = re.match(r"^([^\s(]+)\s*\(([^)]+)\):\s*(.*)$", body)
            if m_repo:
                repos.append({"name": m_repo.group(1), "meta": m_repo.group(2), "desc": m_repo.group(3), "url": url})
            else:
                repos.append({"name": body[:36], "meta": "", "desc": body, "url": url})
    return {
        "ok": True,
        "title": title,
        "frontiers": frontiers,
        "blindspot": " ".join(blindspot_lines),
        "micro_action": " ".join(micro_lines),
        "repos": repos,
    }


def collect_agents_and_evolution() -> dict[str, Any]:
    def _build() -> dict[str, Any]:
        domains, rsi = tool_route_status(include_domains=True)
        radar = need_radar_rsi.get_status()
        hpath = need_radar_rsi.horizon_md_path()
        if not isinstance(hpath, pathlib.Path):
            hpath = pathlib.Path("/nonexistent")
        horizon_md = hpath.read_text(encoding="utf-8", errors="ignore") if hpath.is_file() else ""
        codex_evo = codex_self_evolve.get_status(include_all=True)
        keyword_tax = quick_note_agent.load_keyword_taxonomy()
        base = {
            "ok": True,
            "agents": collect_agents_presence(),
            "routes": domains,
            "rsi": rsi,
            "radar": radar,
            "codex_evolve": codex_evo,
            "keyword_taxonomy": keyword_tax,
            "horizon": parse_horizon_markdown(horizon_md),
            "horizon_md": horizon_md,
            "feishu": feishu_hub_push.load_hub_config(),
        }
        weflow = _cached("weflow_live", 10.0, v2_collectors.collect_weflow_live_status)
        ov = _cached("overview_brief", 8.0, build_overview_and_alerts)
        auto = v2_collectors.collect_automations_center(ov, weflow)
        return v2_collectors.enrich_agents_v2(base, auto, weflow)
    return _cached("agents_evo_v2", 20.0, _build)


def collect_automations() -> dict[str, Any]:
    def _build() -> dict[str, Any]:
        ov = _cached("overview_brief", 8.0, build_overview_and_alerts)
        weflow = ov.get("weflow") or _cached("weflow_live", 10.0, v2_collectors.collect_weflow_live_status)
        return v2_collectors.collect_automations_center(ov, weflow)
    return _cached("automations_v2", 10.0, _build)


def collect_stock() -> dict[str, Any]:
    def _build() -> dict[str, Any]:
        mini = _cached("mini_snap", 15.0, fetch_mini_snapshot)
        ov = {"mini": {**mini, "stock": _enrich_stock_sources(mini.get("stock") or {})}}
        return v2_collectors.collect_stock_hub(ov)
    return _cached("stock_v2", 25.0, _build)
