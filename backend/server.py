#!/usr/bin/env python3
"""Fleet Cockpit Main Server (Port 20002): Frontend + REST Control API + Live SSE Stream."""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import http.server
import json
import math
import mimetypes
import os
import pathlib
import re
import shutil
import signal
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
import shlex
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.error import HTTPError

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
FRONTEND_DIR = ROOT / "frontend"
HOME = pathlib.Path.home()
P62_PS = HOME / "Desktop/Workspace/projects/project-0062-个人AI任务中心/integrations/personal-suite"
P62_EV = HOME / "Desktop/Workspace/projects/project-0062-个人AI任务中心/integrations/agent-evolve"
for _p in (str(HERE), str(P62_PS), str(P62_EV)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import alert_dispatcher
import agent_dispatch_gateway
import agent_task_guard
import benchmark_auto_updater
import billing_ledger
import topology_registry
import book_fan
import magpie_control
import chatgpt_oauth_pool
import cleanup_center
import codex_continuity
import collectors
import dsh_cockpit_runtime
import gateway_proxy_engine
import hardware_history
import v2_operations
import v2_runtime
import hermes_incident_bus
import interflow_bus
import live_request_events
import login_hub
import macos_settings
import magpie_optimizer
import mini_probe
import model_benchmarks
import model_evaluation
import model_failover
import network_control
import night_quiet_mode
import otp_automator
import personal_benchmark_studio
import sleepless_control
import upstream_repo_watcher
import sync_evolve_bus
import system_telemetry
import v2_collectors
from optional_dependencies import optional_module

capability_router = optional_module("capability_router")
codex_self_evolve = optional_module("codex_self_evolve")
need_radar_rsi = optional_module("need_radar_rsi")
feishu_hub_push = optional_module("feishu_hub_push", defaults={"load_hub_config": dict})
quick_note_agent = optional_module("quick_note_agent")
super_agent_dispatcher = optional_module("super_agent_dispatcher")

mimetypes.add_type("model/gltf-binary", ".glb")
mimetypes.add_type("application/javascript", ".mjs")
PORT_GUARD_BIN = shutil.which("port-guard") or str(HOME / ".local/bin/port-guard")
EVOLVE_SYNC_PY = HOME / "Desktop/Workspace/projects/project-0062-个人AI任务中心/integrations/agent-evolve/agent_evolve_sync.py"

_STATIC_LOCK = threading.Lock()
_STATIC_CACHE: dict[str, tuple[int, int, str, bytes, bytes | None]] = {}
_SSE_SEM = threading.BoundedSemaphore(32)
_V2_SSE_SEM = threading.BoundedSemaphore(32)
_GZIP_MIN_BYTES = 1024
_MAX_POST_BYTES = 2 * 1024 * 1024
_LAST_MONITOR_MINI: dict[str, Any] = {}
_GATEWAY_HANDLE: dict[str, Any] | None = None
_GATEWAY_STATUS: dict[str, Any] = {
    "mode": "embedded",
    "ownership": "uninitialized",
    "owned": False,
    "host": "127.0.0.1",
    "port": 21003,
}


def _encode_json_pair(payload: Any) -> tuple[bytes, bytes | None]:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    gz = gzip.compress(raw, compresslevel=5) if len(raw) >= _GZIP_MIN_BYTES else None
    return raw, gz


def _mini_post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    from mini_transport import UnconfirmedWrite

    timeout = {"/run-self-heal": 55, "/network/wifi": 40, "/restart-agent": 15}.get(path, 10)
    routes = ("thunderbolt", "tailscale") if path == "/network/wifi" else ("tailscale", "thunderbolt")
    try:
        return collectors.MINI.write_probe(path, payload, timeout, routes)
    except UnconfirmedWrite as exc:
        return {"ok": False, "status": "unknown", "message": str(exc)}


def _mini_get(path: str) -> dict[str, Any]:
    return collectors.mini_read(path)[0]


_LAST_MINI_FAN_OK: tuple[float, dict[str, Any]] | None = None
_LAST_THERMAL_OK: tuple[float, dict[str, Any]] | None = None


def _mini_fan_state() -> dict[str, Any]:
    global _LAST_MINI_FAN_OK
    try:
        data, route = collectors.MINI.read_probe("/fan/policy", 16, ssh_only=True)
        res = {**data, "transport": route}
        if res.get("ok"):
            _LAST_MINI_FAN_OK = (time.monotonic(), res)
        return res
    except HTTPError as exc:
        return {"ok": False, "host": "mini", "http_status": exc.code,
                "message": f"Mac mini 风扇状态读取被探针拒绝（HTTP {exc.code}）"}
    except Exception as exc:
        if _LAST_MINI_FAN_OK is not None and (time.monotonic() - _LAST_MINI_FAN_OK[0]) < 60.0:
            return {**_LAST_MINI_FAN_OK[1], "stale": True}
        return {"ok": False, "host": "mini", "message": f"Mac mini 风扇状态暂不可用（{type(exc).__name__}）"}


def _mini_fan_control(payload: dict[str, Any]) -> dict[str, Any]:
    from mini_transport import UnconfirmedWrite

    try:
        return collectors.MINI.write_probe("/fan/policy", payload, 17, collectors.MINI.ssh_probe_routes())
    except UnconfirmedWrite:
        return {"ok": False, "status": "unknown", "message": "操作回执未知，请刷新确认 Mac mini 当前风扇状态"}
    except HTTPError as exc:
        return {"ok": False, "status": "rejected", "http_status": exc.code,
                "message": f"Mac mini 风扇操作被探针拒绝（HTTP {exc.code}）"}
    except Exception as exc:
        return {"ok": False, "message": f"Mac mini 风扇控制失败（{type(exc).__name__}）"}


_MINI_GATEWAY_CHECK = (
    "/usr/bin/python3 -c \"import json,pathlib,subprocess; "
    "c=pathlib.Path.home()/'.config'; m=c/'fleet-cockpit'; "
    "managed=(m/'model-gateway.active').is_file(); "
    "p=(m if managed else c)/'magpie/usage.jsonl'; "
    "rows=subprocess.check_output(['/bin/ps','-Ao','command='],text=True).splitlines(); "
    "running=any((row.split(None,1) or [''])[0].lower().endswith("
    "'/integrations/model-gateway/fleet-model-gateway' if managed else '/magpie.app/contents/macos/magpie') "
    "for row in rows if row.strip()); "
    "legacy=(pathlib.Path.home()/'.cc-switch/cc-switch.db').is_file(); "
    "print(json.dumps({'source_present':p.is_file(),'process_running':running,"
    "'legacy_present':legacy}))\""
)


def _mini_gateway_evidence(raw: str, transport: str = "") -> dict[str, Any]:
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return {"state": "unknown", "source": "probe", "reason": "invalid_probe_payload", "transport": transport}
    if not isinstance(payload, dict) or not all(
        isinstance(payload.get(key), bool) for key in ("source_present", "process_running", "legacy_present")
    ):
        return {"state": "unknown", "source": "probe", "reason": "incomplete_probe_payload", "transport": transport}
    source = payload["source_present"]
    running = payload["process_running"]
    legacy = payload["legacy_present"]
    if source and running:
        state, reason = "ok", "magpie_source_and_process"
    elif source:
        state, reason = "unavailable", "magpie_process_not_running"
    elif legacy:
        state, reason = "unavailable", "legacy_source_present_but_snapshot_unreadable"
    else:
        state, reason = "missing", "magpie_source_and_legacy_database_missing"
    return {"state": state, "source": "magpie" if source else "none", "reason": reason, "transport": transport}


def _probe_mini_gateway_state(reader=None) -> dict[str, Any]:
    reader = reader or collectors.MINI.read_command
    try:
        raw, transport = reader(_MINI_GATEWAY_CHECK, timeout=12)
        return _mini_gateway_evidence(raw, transport)
    except Exception:
        return {"state": "unknown", "source": "probe", "reason": "probe_unavailable", "transport": ""}


def _merge_mini_gateway_health(device: dict[str, Any], evidence: dict[str, Any]) -> dict[str, Any]:
    merged = dict(device)
    if merged.get("gateway") == "ok":
        return merged
    state = evidence.get("state")
    if state not in {"ok", "missing", "unavailable", "unknown"}:
        return merged
    merged["gateway"] = state
    for key in ("source", "reason", "transport"):
        if evidence.get(key):
            merged[f"gateway_{key}"] = evidence[key]
    return merged


def _sanitize_menubar_otp(raw_otp: Any) -> dict[str, Any]:
    """Whitelist only aggregate non-sensitive OTP status fields for /api/menubar-summary."""
    otp = raw_otp if isinstance(raw_otp, dict) else {}
    raw_latest = otp.get("latest") if isinstance(otp.get("latest"), dict) else None
    has_latest = bool(
        otp.get("has_latest")
        or (raw_latest and (raw_latest.get("id") or raw_latest.get("received_at") or raw_latest.get("code")))
    )
    return {
        "enabled": bool(otp.get("enabled")),
        "running": bool(otp.get("running")),
        "legacy_running": bool(otp.get("legacy_running")),
        "legacy_conflict": bool(otp.get("legacy_conflict")),
        "captured_today": int(otp.get("captured_today") or 0),
        "has_latest": has_latest,
    }


def _v2_summary_sleepless() -> dict[str, Any] | None:
    """Read cached non-sensitive sleepless summary for /api/v2/summary without failing summary."""
    try:
        sl = collectors._cached("sleepless", 5.0, sleepless_control.CONTROLLER.status)
    except Exception:
        return None
    if not isinstance(sl, dict):
        return None
    raw_power = sl.get("power")
    power: dict[str, Any] = raw_power if isinstance(raw_power, dict) else {}
    sleep_disabled = power.get("sleep_disabled")
    return {
        "ok": bool(sl.get("ok", True)),
        "active": sl.get("active") if isinstance(sl.get("active"), bool) else None,
        "mode_label": sl.get("mode_label") if isinstance(sl.get("mode_label"), str) else None,
        "lid_label": sl.get("lid_label") if isinstance(sl.get("lid_label"), str) else None,
        "power": {"sleep_disabled": sleep_disabled if isinstance(sleep_disabled, bool) else None},
    }


def _wire_v2_operations() -> None:
    coord = getattr(v2_operations, "COORDINATOR", None)
    if coord is None or not hasattr(coord, "configure"):
        return
    coord.configure(on_receipt=v2_runtime.RUNTIME.record_action_receipt)
    coord.register_observer("sleepless", lambda _desired: sleepless_control.CONTROLLER.status())
    coord.register_observer("night_quiet", lambda _desired: night_quiet_mode.get_status())
    coord.register_observer(
        "fan",
        lambda desired: (
            book_fan.get_state()
            if str(desired.get("host") or "book") == "book"
            else (
                _mini_fan_state()
                if str(desired.get("host") or "") == "mini"
                else {"book": book_fan.get_state(), "mini": _mini_fan_state()}
            )
        ),
    )


def _monitor_snapshot() -> dict[str, Any]:
    import monitor_usage

    global _LAST_MONITOR_MINI
    book = monitor_usage.local_snapshot()
    # 1. Prefer Mini HTTP Keep-Alive+Gzip plane /monitor/local (~500ms vs 6s SSH python3)
    try:
        mini, route = collectors.MINI.read_probe("/monitor/local", timeout=12)
        if isinstance(mini, dict) and all(isinstance(mini.get(k), list) for k in ("gateway", "activity", "sessions", "archived_sessions")):
            _LAST_MONITOR_MINI = {**mini, "transport": f"{route}_http"}
            return {"ok": True, "date": book["date"], "devices": {"book": book, "mini": _LAST_MONITOR_MINI}}
    except (OSError, ValueError, Exception):
        pass
    # 2. SSH fallback if Mini probe is older or unreachable over HTTP
    cmd = "/usr/bin/python3 -IB " + shlex.quote(str(HERE / "monitor_usage.py")) + " --local"
    try:
        raw, route = collectors.MINI.read_command(cmd, timeout=12)
        mini = json.loads(raw)
        if not isinstance(mini, dict) or not all(isinstance(mini.get(k), list) for k in ("gateway", "activity", "sessions", "archived_sessions")):
            raise ValueError("invalid Mini monitor snapshot")
        _LAST_MONITOR_MINI = {**mini, "transport": route}
        mini = _LAST_MONITOR_MINI
    except (OSError, ValueError):
        mini = {**_LAST_MONITOR_MINI, "stale": True, "error": "Mini 用量暂时读不到"}
    return {"ok": True, "date": book["date"], "devices": {"book": book, "mini": mini}}


def _fleet_route_activity(mini: dict[str, Any]) -> dict[str, Any]:
    now = dt.datetime.now().astimezone()
    return live_request_events.merge_route_activity(
        live_request_events.sample_route_activity(now, pathlib.Path.home()),
        mini.get("gateway_activity") if mini.get("online") else None,
        now,
    )


_ACTION_BOOLEAN_FIELDS = {
    "/api/network/wifi-power": ("on",),
    "/api/actions/iphone-lock": ("locked",),
    "/api/actions/quick-capture": ("preview", "sync_apple"),
    "/api/actions/rsi-run": ("check_registry",),
    "/api/actions/need-scan": ("use_llm",),
    "/api/actions/super-agent-dispatch": ("isolate_worktree", "execute", "notify_feishu"),
    "/api/actions/agent-lock": ("force",),
    "/api/actions/dsh-web-start": ("open_browser",),
    "/api/actions/evolution-policy": ("auto_archive_low_risk",),
    "/api/interflow/dispatch": ("push_feishu",),
    "/api/sleepless/enable": ("keep_display", "prevent_lid_sleep"),
    "/api/sleepless/disable": ("force_lid",),
    "/api/sleepless/prefs": ("keep_display", "prevent_lid_sleep", "auto_off_low_power"),
    "/api/magpie/update-provider": ("in_failover_queue",),
    "/api/magpie/toggle-matrix": ("enabled",),
    "/api/magpie/toggle-skill-repo": ("enabled",),
    "/api/magpie/upsert-prompt": ("enabled",),
    "/api/magpie/group/upsert": ("enabled",),
    "/api/magpie/mask-test": ("record",),
}
_PROXY_BOOLEAN_FIELDS = ("proxy_enabled", "enable_logging", "enabled", "auto_failover_enabled", "live_takeover_active")


def _action_boolean(value: Any) -> bool:
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        word = value.strip().casefold()
        if word in ("true", "1", "yes", "on", "t", "y", "是", "开", "开启"):
            return True
        if word in ("false", "0", "no", "off", "f", "n", "否", "关", "关闭"):
            return False
    raise ValueError("invalid_boolean")


def _boolean_fields(values: dict[str, Any], fields: Iterable[str] | None = None) -> dict[str, Any]:
    if not isinstance(values, dict):
        raise ValueError("invalid_boolean")
    result = values.copy()
    for key in (values if fields is None else fields):
        if key in values:
            result[key] = _action_boolean(values[key])
    return result


def run_action(action_path: str, body: dict[str, Any]) -> dict[str, Any]:
    if "host" in body and action_path.startswith(("/api/actions/", "/api/network/")):
        hosts = ("book", "mini", "both") if action_path in ("/api/actions/self-heal-run", "/api/actions/network-ping") else ("book", "mini")
        if str(body["host"]).lower() not in hosts:
            return {"ok": False, "reason": "invalid_host"}
    try:
        if action_path in _ACTION_BOOLEAN_FIELDS:
            body = _boolean_fields(body, _ACTION_BOOLEAN_FIELDS[action_path])
        elif action_path == "/api/magpie/upsert-mcp" and "enabled_agents" in body:
            body = {**body, "enabled_agents": _boolean_fields(body["enabled_agents"])}
        elif action_path == "/api/magpie/proxy-config":
            flat = {key: value for key, value in body.items() if key not in ("app_type", "updates")}
            updates = _boolean_fields(flat, _PROXY_BOOLEAN_FIELDS)
            updates.update(_boolean_fields(body.get("updates", {}), _PROXY_BOOLEAN_FIELDS))
            body = {**body, "updates": updates}
        elif action_path == "/api/magpie/settings":
            body = body.copy()
            for section in ("cache_affinity", "stall_guard", "privacy_masking"):
                if section in body:
                    defaults = magpie_optimizer.DEFAULT_CONFIG[section]
                    fields = (key for key, default in defaults.items() if isinstance(default, bool))
                    body[section] = _boolean_fields(body[section], fields)
    except ValueError:
        return {"ok": False, "reason": "invalid_boolean"}
    # Magpie controlled mutations
    if action_path == "/api/magpie/switch-provider":
        res = magpie_control.switch_provider(str(body.get("app_type") or ""), str(body.get("provider_id") or ""))
        collectors.invalidate_cache("magpie")
        return res
    if action_path == "/api/magpie/update-provider":
        res = magpie_control.update_provider_settings(
            str(body.get("app_type") or ""),
            str(body.get("provider_id") or ""),
            in_failover_queue=body.get("in_failover_queue"),
            cost_multiplier=body.get("cost_multiplier"),
            limit_daily_usd=body.get("limit_daily_usd"),
            limit_monthly_usd=body.get("limit_monthly_usd"),
        )
        collectors.invalidate_cache("magpie")
        return res
    if action_path == "/api/magpie/proxy-config":
        res = magpie_control.update_proxy_config(str(body.get("app_type") or ""), body.get("updates") or {})
        collectors.invalidate_cache("magpie")
        return res
    if action_path == "/api/magpie/toggle-matrix":
        res = magpie_control.toggle_matrix_cell(
            str(body.get("table") or ""),
            str(body.get("id") or ""),
            str(body.get("agent_col") or ""),
            body.get("enabled", False),
        )
        collectors.invalidate_cache("magpie")
        return res
    if action_path == "/api/magpie/probe":
        return magpie_control.probe_provider_endpoint(str(body.get("app_type") or ""), str(body.get("provider_id") or ""))
    if action_path == "/api/magpie/create-provider":
        res = magpie_control.create_provider(
            str(body.get("app_type") or ""),
            str(body.get("provider_id") or ""),
            str(body.get("name") or ""),
            str(body.get("base_url") or ""),
            str(body.get("default_model") or ""),
            str(body.get("notes") or ""),
        )
        collectors.invalidate_cache("magpie")
        return res
    if action_path == "/api/magpie/clone-provider":
        res = magpie_control.clone_provider(
            str(body.get("app_type") or ""),
            str(body.get("source_id") or ""),
            str(body.get("new_id") or ""),
            str(body.get("new_name") or ""),
        )
        collectors.invalidate_cache("magpie")
        return res
    if action_path == "/api/magpie/delete-provider":
        res = magpie_control.delete_provider(str(body.get("app_type") or ""), str(body.get("provider_id") or ""))
        collectors.invalidate_cache("magpie")
        return res
    if action_path == "/api/magpie/update-pricing":
        res = magpie_control.update_model_pricing(
            str(body.get("model_id") or ""),
            float(body.get("input_cost") or 0),
            float(body.get("output_cost") or 0),
            float(body["cache_read_cost"]) if body.get("cache_read_cost") not in (None, "") else None,
            float(body["cache_creation_cost"]) if body.get("cache_creation_cost") not in (None, "") else None,
            str(body.get("display_name") or "") or None,
        )
        collectors.invalidate_cache("magpie")
        return res
    if action_path == "/api/magpie/delete-pricing":
        res = magpie_control.delete_model_pricing(str(body.get("model_id") or ""))
        collectors.invalidate_cache("magpie")
        return res
    if action_path == "/api/magpie/set-mode":
        mode = str(body.get("effective_mode", body.get("mode", "direct")))
        res = magpie_control.set_app_mode(
            str(body.get("app_type") or ""),
            mode,
            proxy_route=str(body.get("proxy_route") or "") or None,
            stack_members=body.get("stack_members") if isinstance(body.get("stack_members"), list) else None,
        )
        collectors.invalidate_cache("magpie")
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:magpie-mode", f"已切换 {body.get('app_type')} 路由模式为 {mode}", affected_tabs=["gateway", "overview"])
        return res
    if action_path == "/api/magpie/reset-health":
        res = magpie_control.reset_provider_health(
            str(body.get("app_type") or ""),
            str(body.get("provider_id") or ""),
        )
        collectors.invalidate_cache("magpie")
        return res
    if action_path == "/api/magpie/upsert-mcp":
        args_val = body.get("args")
        if isinstance(args_val, str):
            args_list = [x for x in args_val.split() if x]
        elif isinstance(args_val, list):
            args_list = [str(x) for x in args_val]
        else:
            args_list = []
        res = magpie_control.upsert_mcp_server(
            str(body.get("id") or ""),
            str(body.get("name") or ""),
            str(body.get("description") or ""),
            str(body.get("server_type") or "stdio"),
            str(body.get("command") or ""),
            args_list,
            str(body.get("url") or ""),
            body.get("enabled_agents") if isinstance(body.get("enabled_agents"), dict) else None,
        )
        collectors.invalidate_cache("magpie")
        return res
    if action_path == "/api/magpie/delete-mcp":
        res = magpie_control.delete_mcp_server(str(body.get("id") or ""))
        collectors.invalidate_cache("magpie")
        return res
    if action_path == "/api/magpie/toggle-skill-repo":
        res = magpie_control.toggle_skill_repo(
            str(body.get("owner") or ""),
            str(body.get("name") or ""),
            body.get("enabled", True),
        )
        collectors.invalidate_cache("magpie")
        return res
    if action_path == "/api/magpie/update-slot":
        res = magpie_control.update_claude_desktop_slot(
            str(body.get("slot_model") or ""),
            str(body.get("target_model") or ""),
        )
        collectors.invalidate_cache("magpie")
        return res
    if action_path == "/api/magpie/delete-prompt":
        res = magpie_control.delete_prompt(
            str(body.get("prompt_id") or ""),
            str(body.get("app_type") or ""),
        )
        collectors.invalidate_cache("magpie")
        return res
    if action_path == "/api/magpie/add-harness":
        res = magpie_control.add_harness(
            str(body.get("app_id") or ""),
            str(body.get("display_name") or ""),
            str(body.get("protocol") or "openai"),
            str(body.get("default_base_url") or "http://127.0.0.1:3425/v1"),
            str(body.get("default_model") or "gemini-4-neon"),
            str(body.get("config_path") or ""),
        )
        collectors.invalidate_cache("magpie")
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:add-harness", f"已接入新 Harness：{body.get('display_name') or body.get('app_id')}", affected_tabs=["gateway", "agents", "overview"])
        return res
    if action_path == "/api/magpie/upsert-prompt":
        res = magpie_control.upsert_prompt(
            str(body.get("prompt_id") or ""),
            str(body.get("app_type") or "codex"),
            str(body.get("name") or ""),
            str(body.get("content") or ""),
            body.get("enabled", True),
        )
        collectors.invalidate_cache("magpie")
        return res
    if action_path == "/api/actions/codex-failover-scenario":
        result = codex_continuity.set_default_scenario(body.get("scenario"))
        collectors.invalidate_cache("model_failover")
        collectors.invalidate_cache("resp:model_benchmarks")
        return result
    if action_path == "/api/magpie/probe-all":
        return magpie_control.probe_all_providers(str(body.get("app_type") or ""))
    if action_path == "/api/magpie/settings":
        res = magpie_optimizer.update_settings(body if isinstance(body, dict) else {})
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:magpie-settings", "已更新智能路由与隐私脱敏配置", affected_tabs=["gateway", "overview"])
        return res
    if action_path == "/api/magpie/group/upsert":
        res = magpie_optimizer.upsert_routing_group(body if isinstance(body, dict) else {})
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:magpie-group", f"已更新路由组 {body.get('name') or body.get('id')}", affected_tabs=["gateway"])
        return res
    if action_path == "/api/magpie/group/delete":
        res = magpie_optimizer.delete_routing_group(str(body.get("id") or ""))
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:magpie-group", "已删除路由组", affected_tabs=["gateway"])
        return res
    if action_path == "/api/topology/registry/add":
        res = topology_registry.add_item(body if isinstance(body, dict) else {})
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:topology-registry", f"已接入节点 {body.get('label') or ''}", affected_tabs=["overview"])
        return res
    if action_path == "/api/topology/registry/delete":
        res = topology_registry.delete_item(str(body.get("id") or ""))
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:topology-registry", f"已移除节点 {body.get('id') or ''}", affected_tabs=["overview"])
        return res
    if action_path == "/api/topology/registry/restore":
        res = topology_registry.restore_hidden(str(body.get("id") or ""))
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:topology-registry", "已恢复默认节点", affected_tabs=["overview"])
        return res
    if action_path == "/api/otp/config":
        res = otp_automator.CONTROLLER.update_config(body if isinstance(body, dict) else {})
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:otp", "已更新验证码自动接管配置", affected_tabs=["otp", "overview"])
        return res
    if action_path == "/api/otp/test-extract":
        return otp_automator.CONTROLLER.test_extract(
            str(body.get("text") or ""),
            copy_if_matched=bool(body.get("copy", False)),
        )
    if action_path == "/api/otp/copy":
        return otp_automator.CONTROLLER.copy_or_paste(
            str(body.get("code") or ""),
            paste=bool(body.get("paste", False)),
        )
    if action_path == "/api/otp/scan-now":
        return otp_automator.CONTROLLER.scan_recent_backfill()
    if action_path == "/api/otp/takeover":
        res = otp_automator.CONTROLLER.takeover_from_legacy()
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:otp", "已由中控台接管旧 MessAuto", affected_tabs=["otp", "overview"])
        return res
    if action_path == "/api/otp/rollback":
        res = otp_automator.CONTROLLER.rollback_to_legacy()
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:otp", "已回退至旧 MessAuto", affected_tabs=["otp", "overview"])
        return res
    if action_path == "/api/otp/clear-history":
        return otp_automator.CONTROLLER.clear_history()
    if action_path == "/api/night-quiet/apply":
        res = night_quiet_mode.update_and_apply(body if isinstance(body, dict) else {})
        collectors.invalidate_cache("fan_mini_state")
        collectors.invalidate_cache("menubar_summary")
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change(
                "api:night-quiet",
                "已开启夜间静音模式" if res.get("enabled") else "已关闭夜间静音模式",
                affected_tabs=["fleet", "overview"],
            )
        return res
    if action_path == "/api/hermes-incidents/config":
        res = hermes_incident_bus.BUS.update_config(body if isinstance(body, dict) else {})
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:hermes-incidents", "已更新 Hermes 消息触发抢修配置", affected_tabs=["agents", "overview"])
        return res
    if action_path == "/api/hermes-incidents/report":
        if not isinstance(body, dict):
            body = {}
        return hermes_incident_bus.BUS.report_incident(
            source=str(body.get("source") or "cockpit-manual"),
            error=str(body.get("error") or ""),
            endpoint=str(body.get("endpoint") or ""),
            host=str(body.get("host") or "book"),
            kind=str(body.get("kind") or ""),
            summary=str(body.get("summary") or ""),
            dry_run=bool(body.get("dry_run", False)),
            sync=bool(body.get("sync", True)),
        )
    if action_path == "/api/hermes-incidents/clear":
        return hermes_incident_bus.BUS.clear_history()
    if action_path == "/api/dispatch/toggle-provider":
        res = agent_dispatch_gateway.GATEWAY.toggle_provider(
            str(body.get("provider_id") or ""),
            enabled=body.get("enabled") if "enabled" in body else None,
            agent_id=str(body.get("agent_id") or ""),
        )
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:dispatch", "已更新接口接入状态", affected_tabs=["gw-mcp", "agents", "overview"])
        return res
    if action_path == "/api/dispatch/toggle-tool":
        res = agent_dispatch_gateway.GATEWAY.toggle_tool_kill(
            str(body.get("tool_name") or ""),
            disabled=body.get("disabled") if "disabled" in body else None,
        )
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:dispatch", "已更新单工具急停状态", affected_tabs=["gw-mcp", "agents"])
        return res
    if action_path == "/api/dispatch/policy":
        return agent_dispatch_gateway.GATEWAY.set_high_risk_policy(str(body.get("high_risk_policy") or "approve"))
    if action_path == "/api/dispatch/approval":
        res = agent_dispatch_gateway.GATEWAY.resolve_approval(
            str(body.get("approval_id") or ""),
            str(body.get("decision") or ""),
        )
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:dispatch", "已处理高危接口审批", affected_tabs=["gw-mcp", "agents"])
        return res
    if action_path == "/api/dispatch/import-paste":
        res = agent_dispatch_gateway.GATEWAY.add_provider_from_paste(str(body.get("raw_json") or ""))
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:dispatch", "已热插拔接入新接口", affected_tabs=["gw-mcp", "agents", "overview"])
        return res
    if action_path == "/api/dispatch/remove-provider":
        res = agent_dispatch_gateway.GATEWAY.remove_provider(str(body.get("provider_id") or ""))
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:dispatch", "已移除外部接口", affected_tabs=["gw-mcp", "agents", "overview"])
        return res
    if action_path == "/api/dispatch/probe-provider":
        return agent_dispatch_gateway.GATEWAY.probe_provider(str(body.get("provider_id") or ""))
    if action_path == "/api/dispatch/sync-clients":
        return agent_dispatch_gateway.GATEWAY.generate_client_sync_bundle(write_files=bool(body.get("write_files", False)))
    if action_path == "/api/dispatch/call-tool":
        return agent_dispatch_gateway.GATEWAY.call_tool(
            str(body.get("agent_id") or "codex"),
            str(body.get("tool_name") or ""),
            body.get("arguments") if isinstance(body.get("arguments"), dict) else {},
        )
    if action_path == "/api/magpie/profile/save":
        res = magpie_optimizer.save_current_profile(str(body.get("name") or ""), str(body.get("desc") or ""))
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:magpie-profile", f"已保存方案 {body.get('name')}", affected_tabs=["gateway", "overview"])
        return res
    if action_path == "/api/magpie/profile/apply":
        res = magpie_optimizer.apply_profile(str(body.get("id") or ""))
        collectors.invalidate_cache("magpie")
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:magpie-profile", f"已一键切换方案：{res.get('profile_name')}", affected_tabs=["gateway", "overview"])
        return res
    if action_path == "/api/magpie/mask-test":
        txt = str(body.get("text") or "")
        res = magpie_optimizer.mask_text(txt, record=body.get("record", False), app_type="sandbox", target="preview")
        # Never return raw secrets in restore_map over API; only masked preview & findings metadata
        return {"ok": True, "masked": res["masked"], "count": res["count"], "findings": res["findings"]}
    if action_path == "/api/actions/launch-app":
        return system_telemetry.launch_local_app(str(body.get("app_name") or ""))
    if action_path == "/api/interflow/dispatch":
        return interflow_bus.dispatch_interflow(
            from_node=str(body.get("from_node") or "cockpit"),
            to_node=str(body.get("to_node") or "sw-hermes"),
            cmd=str(body.get("cmd") or "message"),
            message=str(body.get("message") or ""),
            push_feishu=body.get("push_feishu", False),
            app_name=str(body.get("app_name") or ""),
        )
    if action_path == "/api/sleepless/enable":
        dur = body.get("duration_minutes")
        duration_minutes = int(dur) if isinstance(dur, (int, float, str)) and str(dur).strip() not in ("", "0") else None
        return sleepless_control.CONTROLLER.enable(
            duration_minutes=duration_minutes,
            keep_display=body.get("keep_display"),
            prevent_lid_sleep=body.get("prevent_lid_sleep"),
            source=str(body.get("source") or "web"),
        )
    if action_path == "/api/sleepless/disable":
        kwargs: dict[str, Any] = {"reason": str(body.get("reason") or "手动关闭")}
        if "force_lid" in body:
            kwargs["force_lid"] = body["force_lid"]
        return sleepless_control.CONTROLLER.disable(**kwargs)
    if action_path == "/api/sleepless/prefs":
        return sleepless_control.CONTROLLER.update_prefs(body if isinstance(body, dict) else {})
    if action_path == "/api/sleepless/clear-history":
        return sleepless_control.CONTROLLER.clear_history()
    if action_path == "/api/actions/evolution-policy":
        res = v2_collectors.save_evolution_policy(body if isinstance(body, dict) else {})
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:evolution-policy", "已更新审批敏感度策略并同步进化队列", affected_tabs=["agents", "overview"], trigger_evolve_sync=True)
        return res
    if action_path == "/api/sync-bus/config":
        return sync_evolve_bus.BUS.update_tier(
            str(body.get("tier_id") or ""),
            mode=body.get("mode"),
            interval_sec=body.get("interval_sec"),
        )
    if action_path == "/api/sync-bus/trigger":
        return sync_evolve_bus.BUS.trigger_now(str(body.get("tier_id") or "all"))
    if action_path == "/api/actions/quant-evolve":
        return v2_collectors.trigger_quant_self_evolve(str(body.get("mode") or "quick_audit"))
    if action_path == "/api/network/switch-wifi":
        res = network_control.switch_wifi(
            str(body.get("host") or "book"),
            str(body.get("ssid") or ""),
            str(body.get("password") or ""),
        )
        if res.get("ok"):
            sync_evolve_bus.BUS.emit_change("api:wifi-switch", "已提交 Wi-Fi 切换", affected_tabs=["fleet", "overview"])
        return res
    if action_path == "/api/network/wifi-power":
        return network_control.toggle_wifi_power(
            str(body.get("host") or "book"),
            body.get("on", True),
        )
    if action_path == "/api/actions/automation-run":
        kind = str(body.get("kind") or "")
        raw_id = str(body.get("raw_id") or "")
        host = str(body.get("host") or "mini")
        if kind == "hermes_cron" and raw_id:
            if host != "mini" or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", raw_id):
                return {"ok": False, "reason": "invalid_mini_cron"}
            return collectors.run_mini_hermes_cron(raw_id)
        if kind == "launch_agent" and raw_id:
            return run_action("/api/actions/restart-agent", {"host": host, "label": raw_id})
        return {"ok": False, "reason": "unsupported_automation_kind"}

    # Capability Router & RSI & Need Radar & Feishu actions
    if action_path == "/api/actions/route-test":
        return capability_router.resolve_route(str(body.get("query") or ""))
    if action_path == "/api/actions/route-reset-circuit":
        res = capability_router.record_outcome(str(body.get("domain") or ""), str(body.get("channel_id") or ""), ok=True)
        collectors.invalidate_cache("rsi")
        return res
    if action_path == "/api/actions/rsi-run":
        res = capability_router.run_daily_rsi(check_registry=body.get("check_registry", True))
        collectors.invalidate_cache("rsi")
        return res
    if action_path == "/api/actions/rsi-promote":
        res = capability_router.promote_proposal(str(body.get("proposal_id") or ""))
        collectors.invalidate_cache("rsi")
        return res
    if action_path == "/api/actions/rsi-reject":
        res = capability_router.reject_proposal(str(body.get("proposal_id") or ""), reason=str(body.get("reason") or ""))
        collectors.invalidate_cache("rsi")
        return res
    if action_path == "/api/actions/need-scan":
        res = need_radar_rsi.run_daily_need_radar(hours=int(body.get("hours") or 48), use_llm=body.get("use_llm", True))
        collectors.invalidate_cache("radar")
        return res
    if action_path == "/api/actions/need-approve":
        res = need_radar_rsi.approve_need(str(body.get("need_id") or ""))
        collectors.invalidate_cache("radar")
        return res
    if action_path == "/api/actions/need-reject":
        res = need_radar_rsi.reject_need(str(body.get("need_id") or ""), reason=str(body.get("reason") or ""))
        collectors.invalidate_cache("radar")
        return res
    if action_path == "/api/actions/codex-evolve-scan":
        hours = max(1, min(168, int(body.get("hours") or 48)))
        res = codex_self_evolve.run_evolution_scan(hours=hours)
        pushed = res.get("ok") is True and codex_self_evolve.push_snapshot_to_mini()
        collectors.invalidate_cache("codex_evo")
        return {**res, "mini_pushed": pushed, "ok": pushed}
    if action_path == "/api/actions/instinct-action":
        act = str(body.get("action") or "").lower()
        inst_id = str(body.get("id") or "")
        if act == "promote":
            res = codex_self_evolve.promote_instinct(inst_id, target_doc=str(body.get("target_doc") or "auto"))
        elif act == "reject":
            res = codex_self_evolve.reject_instinct(inst_id, reason=str(body.get("reason") or ""))
        else:
            return {"ok": False, "reason": "unknown_instinct_action", "action": act}
        collectors.invalidate_cache("codex_evo")
        return res
    if action_path == "/api/actions/skill-patch-action":
        act = str(body.get("action") or "").lower()
        prop_id = str(body.get("id") or "")
        if act == "approve":
            res = codex_self_evolve.approve_skill_patch(prop_id)
        elif act == "rollback":
            res = codex_self_evolve.rollback_skill_patch(prop_id)
        else:
            return {"ok": False, "reason": "unknown_skill_patch_action", "action": act}
        collectors.invalidate_cache("codex_evo")
        return res
    if action_path == "/api/actions/keyword-add":
        cat = str(body.get("category") or "")
        kw = str(body.get("keyword") or "")
        res = quick_note_agent.add_keyword(cat, kw)
        if res.get("ok"):
            res["taxonomy"] = quick_note_agent.load_keyword_taxonomy()
        return res
    if action_path == "/api/actions/quick-capture":
        text = str(body.get("text") or "").strip()
        if not text:
            return {"ok": False, "reason": "empty_text"}
        if body.get("preview"):
            analysis = quick_note_agent.analyze_keywords(text)
            routed = quick_note_agent.classify_note(text, explicit_kind=str(body.get("kind") or ""))
            return {"ok": True, "preview": True, "routed": routed, "analysis": analysis}
        return quick_note_agent.capture_note(
            text,
            kind=str(body.get("kind") or ""),
            source="cockpit",
            sync_apple=body.get("sync_apple", True),
        )
    if action_path == "/api/actions/self-heal-run":
        host = str(body.get("host") or "both").lower()
        out: dict[str, Any] = {"ok": True}
        if host in ("book", "both"):
            out["book"] = mini_probe.run_local_self_heal()
            collectors.invalidate_cache("book_self_heal")
        if host in ("mini", "both"):
            try:
                out["mini"] = _mini_post("/run-self-heal", {})
                collectors.invalidate_cache("mini_snap")
            except Exception as exc:
                out["mini"] = {"ok": False, "error": str(exc)[:160]}
        out["ok"] = all(result.get("ok") is True for key, result in out.items() if key in ("book", "mini"))
        return out
    if action_path == "/api/actions/feishu-push":
        kind = body.get("kind", "approval")
        if kind not in ("welcome", "horizon", "daily_all", "approval"):
            return {"ok": False, "reason": "unknown_push_kind"}
        cfg = feishu_hub_push.load_hub_config()
        if kind == "welcome":
            return feishu_hub_push.send_card("dm", feishu_hub_push.build_welcome_hub_card(cfg), cfg=cfg)
        if kind == "horizon":
            return feishu_hub_push.send_card("horizon", feishu_hub_push.build_horizon_digest_card(), cfg=cfg)
        if kind == "daily_all":
            return feishu_hub_push.push_daily_bundle()
        return feishu_hub_push.send_card("approval", feishu_hub_push.build_approval_card(), cfg=cfg)

    # LaunchAgent restart (whitelisted only)
    if action_path == "/api/actions/restart-agent":
        host = str(body.get("host") or "book").lower()
        label = str(body.get("label") or "")
        if host == "mini":
            res = _mini_post("/restart-agent", {"label": label})
            collectors.invalidate_cache("mini_snap")
            return res
        res = mini_probe.restart_launch_agent(label)
        collectors.invalidate_cache("book_la")
        return res

    # iPhone exclusive device lock
    if action_path == "/api/actions/iphone-lock":
        locked = body.get("locked", False)
        payload = {
            "locked": locked,
            "owner": str(body.get("owner") or ("FleetCockpit" if locked else "")),
            "reason": str(body.get("reason") or ("真机测试独占" if locked else "")),
            "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
        }
        collectors.IPHONE_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        collectors.IPHONE_LOCK_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"ok": True, **payload}

    # Read-only Mole dry-run scan (NEVER deletes!)
    if action_path == "/api/actions/mole-dry-run":
        mo_bin = shutil.which("mo")
        if not mo_bin:
            return {"ok": False, "reason": "mole_not_installed"}
        p = subprocess.run([mo_bin, "clean", "--dry-run"], capture_output=True, text=True, timeout=25)
        mole_output = (p.stdout or p.stderr or "").strip()
        lines = [ln for ln in mole_output.splitlines() if ln.strip()][-40:]
        return {"ok": p.returncode == 0, "readonly": True, "lines": lines}

    # port-guard audit
    if action_path == "/api/actions/port-guard-check":
        collectors.invalidate_cache("port_audit")
        return collectors.collect_port_audit()

    # Trigger dual-Mac evolve sync
    if action_path == "/api/actions/evolve-sync":
        if not EVOLVE_SYNC_PY.is_file():
            return {"ok": False, "reason": "evolve_sync_missing"}
        p = subprocess.run([sys.executable, str(EVOLVE_SYNC_PY), "sync-dual"], capture_output=True, text=True, timeout=30)
        return {"ok": p.returncode == 0, "output": (p.stdout or p.stderr or "")[:1200]}

    # Safe local open project in Finder / Cursor
    if action_path == "/api/actions/open-project":
        safe_name = str(body.get("project") or body.get("name") or "")
        proj_dir = (collectors.PROJECTS_DIR / safe_name).resolve()
        if proj_dir.parent != collectors.PROJECTS_DIR.resolve() or pathlib.Path(safe_name).name != safe_name or not proj_dir.is_dir():
            return {"ok": False, "reason": "project_not_found"}
        app = str(body.get("app") or "Finder")
        if app != "Cursor" or not pathlib.Path("/Applications/Cursor.app").exists():
            app = "Finder"
        proc = subprocess.run(["/usr/bin/open", "-a", app, str(proj_dir)], timeout=5)
        if proc.returncode:
            return {"ok": False, "reason": "open_failed"}
        return {"ok": True, "opened": str(proj_dir), "app": app}

    if action_path == "/api/actions/project-trash":
        project_name = str(body.get("project") or "")
        ports_data = collectors.collect_ports()
        res = cleanup_center.move_project_to_trash(
            project_name,
            str(body.get("confirmation") or ""),
            linked_ports=ports_data.get("ports") or [],
            projects_dir=collectors.PROJECTS_DIR,
        )
        if res.get("ok"):
            collectors.invalidate_cache("projects")
            sync_evolve_bus.BUS.emit_change(
                "api:project-trash",
                f"项目 {project_name} 已移入废纸篓",
                affected_tabs=["projects", "overview"],
            )
        return res

    if action_path == "/api/actions/refresh":
        collectors.invalidate_cache()
        return {"ok": True, "refreshed_at": dt.datetime.now().isoformat(timespec="seconds")}

    # Dual-Mac network latency ping, nearby Wi-Fi scan & safe Wi-Fi management
    if action_path == "/api/actions/network-ping":
        host = str(body.get("host") or "both").lower()
        network_out: dict[str, Any] = {"ok": True}
        if host in ("book", "both"):
            network_out["book"] = mini_probe.ping_targets()
        if host in ("mini", "both"):
            try:
                start = time.monotonic()
                network_out["mini"], _ = collectors.mini_read("/network/ping", timeout=14)
                network_out["mini_probe_elapsed_ms"] = round((time.monotonic() - start) * 1000)
            except Exception as exc:
                network_out["mini"] = {"ok": False, "error": str(exc)[:160], "results": []}
        network_out["ok"] = all(
            result.get("ok") is True
            for key, result in network_out.items()
            if key in ("book", "mini") and isinstance(result, dict)
        )
        return network_out

    if action_path == "/api/actions/wifi-scan":
        host = str(body.get("host") or "book").lower()
        if host == "mini":
            try:
                res, _ = collectors.mini_read("/network/scan-wifi", timeout=14)
                return res
            except Exception as exc:
                return {"ok": False, "error": str(exc)[:160], "networks": []}
        return mini_probe.scan_nearby_wifi()

    if action_path == "/api/actions/mini-fan-ui":
        return collectors.open_mini_fan_ui()

    if action_path == "/api/actions/fan-control":
        host = str(body.get("host") or "book").strip().lower()
        act = str(body.get("action") or "").strip().lower()
        if host == "both":
            if act == "sleep":
                nq_patch = {"enabled": True, "control_book": True, "control_mini": True}
                for k in ("book_fan_max_pct", "book_fan_start_temp_c", "mini_fan_start_temp_c"):
                    if k in body:
                        nq_patch[k] = body[k]
                res = night_quiet_mode.update_and_apply(nq_patch)
                collectors.invalidate_cache("fan_mini_state")
                collectors.invalidate_cache("menubar_summary")
                return {**res, "host": "both"}
            b_res = book_fan.apply_action(body)
            m_payload = {"action": "boost"} if act == "full_speed" else body
            m_res = _mini_fan_control(m_payload)
            nq_brief = night_quiet_mode.get_brief()
            if isinstance(nq_brief, dict) and nq_brief.get("enabled"):
                night_quiet_mode.update_and_apply({"enabled": False, "control_book": False, "control_mini": False})
            collectors.invalidate_cache("fan_mini_state")
            collectors.invalidate_cache("menubar_summary")
            return {
                "ok": bool(b_res.get("ok") or m_res.get("ok")),
                "host": "both",
                "book": b_res,
                "mini": m_res,
                "night_quiet": night_quiet_mode.get_status(),
            }
        if host == "mini":
            m_payload = {"action": "boost"} if act == "full_speed" else body
            res = _mini_fan_control(m_payload)
            collectors.invalidate_cache("fan_mini_state")
            collectors.invalidate_cache("menubar_summary")
            return res
        if host == "book":
            res = book_fan.apply_action(body)
            collectors.invalidate_cache("menubar_summary")
            return res
        return {"ok": False, "reason": "invalid_host"}

    if action_path == "/api/actions/macos-setting":
        act = str(body.get("action") or "")
        return macos_settings.apply_system_setting(act, body.get("value"))

    if action_path == "/api/actions/display-mode":
        mode_id = str(body.get("mode_id") or "")
        revert_s = int(body.get("revert_seconds", 12))
        return macos_settings.set_display_mode(mode_id, revert_seconds=revert_s)

    if action_path == "/api/actions/display-confirm":
        return macos_settings.confirm_display_mode()

    if action_path == "/api/actions/benchmark-watch-run":
        extra = str(body.get("text") or "")
        return benchmark_auto_updater.scan_news_and_update(extra_text=extra)

    if action_path == "/api/actions/benchmark-full-refresh":
        res = benchmark_auto_updater.run_full_benchmark_refresh()
        collectors.invalidate_cache()
        return res

    if action_path == "/api/actions/upstream-watch-run":
        return upstream_repo_watcher.check_upstream_updates(write_obsidian=True)

    if action_path == "/api/actions/alert-dispatch":
        return alert_dispatcher.dispatch_alert_to_agent(
            title=str(body.get("title") or ""),
            detail=str(body.get("detail") or ""),
            category=str(body.get("category") or ""),
            host=str(body.get("host") or "book"),
            target_peer=str(body.get("target_peer") or ""),
            target_tab=str(body.get("target_tab") or ""),
        )

    if action_path == "/api/actions/login-launch":
        return login_hub.launch_login_target(str(body.get("target_id") or ""), str(body.get("mode") or ""))

    if action_path == "/api/actions/billing-refresh":
        res = billing_ledger.get_billing_hub(force_refresh=True)
        collectors.invalidate_cache("billing_hub")
        return res

    if action_path == "/api/actions/billing-open":
        return billing_ledger.open_billing_url(str(body.get("id") or ""), mode=str(body.get("mode") or "pay"))

    if action_path == "/api/actions/billing-save":
        res = billing_ledger.save_subscription(body)
        collectors.invalidate_cache("billing_hub")
        return res

    if action_path == "/api/actions/billing-delete":
        res = billing_ledger.delete_subscription(str(body.get("id") or ""))
        collectors.invalidate_cache("billing_hub")
        return res

    if action_path == "/api/actions/billing-alert":
        return billing_ledger.check_and_notify_alerts(force=bool(body.get("force", True)))

    if action_path == "/api/actions/ledger-add":
        res = billing_ledger.add_ledger_entry(body)
        collectors.invalidate_cache("ledger")
        return res

    if action_path == "/api/actions/ledger-delete":
        res = billing_ledger.delete_ledger_entry(body.get("id"))
        collectors.invalidate_cache("ledger")
        return res

    if action_path == "/api/actions/ledger-import-csv":
        res = billing_ledger.import_ledger_csv(
            str(body.get("csv_text") or ""),
            filename=str(body.get("filename") or "bill.csv"),
            file_path=str(body.get("file_path") or ""),
        )
        collectors.invalidate_cache("ledger")
        return res

    if action_path == "/api/actions/ledger-open-obsidian":
        return billing_ledger.open_obsidian_ledger(str(body.get("month") or ""))

    if action_path == "/api/actions/oauth-pool-sync":
        res = chatgpt_oauth_pool.sync_from_local_files()
        res["pool"] = chatgpt_oauth_pool.get_pool_status()
        return res

    if action_path == "/api/actions/cache-optimizer-config":
        return gateway_proxy_engine.save_cache_optimizer_config(body)

    if action_path == "/api/actions/dsh-run":
        return dsh_cockpit_runtime.run_dsh_command(
            str(body.get("prompt") or ""),
            timeout=int(body.get("timeout") or 120),
        )

    if action_path == "/api/actions/dsh-web-start":
        return dsh_cockpit_runtime.ensure_dsh_web_workbench(open_browser=bool(body.get("open_browser", False)))

    if action_path == "/api/actions/super-agent-dispatch":
        if str(body.get("action") or "").lower() == "confirm":
            return super_agent_dispatcher.confirm_dispatch(str(body.get("task_id") or ""))
        raw_paths = body.get("target_paths")
        paths_list = [str(p).strip() for p in raw_paths if str(p).strip()] if isinstance(raw_paths, list) else None
        return super_agent_dispatcher.create_dispatch_plan(
            str(body.get("task") or ""),
            source=str(body.get("source") or "cockpit"),
            use_llm=False,
            notify_feishu=bool(body.get("notify_feishu", False)),
            harness=str(body.get("harness") or ""),
            model=str(body.get("model") or ""),
            device=str(body.get("device") or ""),
            target_paths=paths_list,
            isolate_worktree=bool(body.get("isolate_worktree", False)),
            execute=bool(body.get("execute", False)),
        )

    if action_path == "/api/actions/agent-lock":
        act = str(body.get("action") or "status").lower()
        ag = str(body.get("agent") or "codex")
        raw_paths = body.get("paths")
        paths = [str(p).strip() for p in raw_paths if str(p).strip()] if isinstance(raw_paths, list) else []
        if act == "check":
            return agent_task_guard.check_conflict(ag, paths, task_id=str(body.get("task_id") or ""))
        if act == "acquire":
            return agent_task_guard.acquire_lease(
                ag,
                paths,
                task_id=str(body.get("task_id") or ""),
                ttl_sec=int(body.get("ttl_sec") or 900),
                note=str(body.get("note") or ""),
            )
        if act == "release":
            return agent_task_guard.release_lease(
                str(body.get("lease_id") or ""),
                task_id=str(body.get("task_id") or ""),
                agent=ag if not body.get("force") else "",
                force=bool(body.get("force", False)),
            )
        return agent_task_guard.get_locks_status()

    if action_path == "/api/actions/wifi-manage":
        host = str(body.get("host") or "book").lower()
        act = str(body.get("action") or "")
        if host == "mini":
            res = _mini_post("/network/wifi", {"action": act})
            collectors.invalidate_cache("mini_snap")
            return res
        res = mini_probe.manage_wifi(act)
        collectors.invalidate_cache("book_net")
        return res

    return {"ok": False, "reason": "unknown_action", "path": action_path}


class CockpitHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30.0

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _accepts_gzip(self) -> bool:
        return "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

    def _send_bytes(self, code: int, ctype: str, raw: bytes, gz: bytes | None, cache_ctrl: str, extra_no_cache: bool = False) -> None:
        use_gz = gz is not None and self._accepts_gzip()
        body = gz if use_gz and gz is not None else raw
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache_ctrl)
        origin = self.headers.get("Origin") or ""
        if origin in ("http://127.0.0.1:20002", "http://localhost:20002") and not self.path.startswith("/api/bitwarden/"):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        if extra_no_cache:
            self.send_header("Pragma", "no-cache")
        if use_gz:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            view = memoryview(body)
            for off in range(0, len(view), 65536):
                self.wfile.write(view[off:off + 65536])
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError):
            self.close_connection = True

    def _send_json(self, code: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        gz = gzip.compress(raw, compresslevel=5) if (len(raw) >= _GZIP_MIN_BYTES and self._accepts_gzip()) else None
        self._send_bytes(code, "application/json; charset=utf-8", raw, gz, "no-store")

    def _send_cached_json(self, cache_key: str, ttl: float, producer, *, scope: str = "") -> None:
        raw, gz = collectors._cached(f"resp:{cache_key}", ttl, lambda: _encode_json_pair(producer()), scope=scope)
        self._send_bytes(200, "application/json; charset=utf-8", raw, gz, "no-store")

    def _check_vault_origin(self, require_same_origin: bool = False) -> bool:
        host_ip = (self.client_address[0] if self.client_address else "")
        if host_ip not in ("127.0.0.1", "::1", ""):
            self._send_json(403, {"ok": False, "reason": "localhost_only"})
            return False
        if require_same_origin:
            origin = self.headers.get("Origin")
            sec_site = (self.headers.get("Sec-Fetch-Site") or "").lower()
            if sec_site == "cross-site":
                self._send_json(403, {"ok": False, "reason": "origin_mismatch"})
                return False
            if origin and origin not in (
                f"http://{self.headers.get('Host') or ''}",
                "http://127.0.0.1:20002",
                "http://localhost:20002",
            ):
                self._send_json(403, {"ok": False, "reason": "origin_mismatch"})
                return False
        return True

    def _check_post_request(self) -> bool:
        client_address = getattr(self, "client_address", ("127.0.0.1", 0))
        host_ip = client_address[0] if client_address else ""
        if host_ip not in ("127.0.0.1", "::1", ""):
            self.close_connection = True
            self._send_json(403, {"ok": False, "reason": "localhost_only"})
            return False
        host = self.headers.get("Host") or ""
        origin = self.headers.get("Origin") or ""
        sec_site = (self.headers.get("Sec-Fetch-Site") or "").lower()
        allowed_origins = {
            f"http://{host}",
            f"https://{host}",
            "http://127.0.0.1:20002",
            "http://localhost:20002",
            "http://127.0.0.1:20003",
            "http://localhost:20003",
        }
        if sec_site == "cross-site" or (origin and origin not in allowed_origins):
            self.close_connection = True
            self._send_json(403, {"ok": False, "reason": "origin_mismatch"})
            return False
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            self.close_connection = True
            self._send_json(415, {"ok": False, "reason": "json_content_type_required"})
            return False
        return True

    def _handle_bitwarden_get(self, path: str, qs: dict[str, list[str]]) -> None:
        if not self._check_vault_origin(require_same_origin=False):
            return
        import bitwarden_vault

        if path in ("/api/bitwarden/", "/api/bitwarden/status"):
            force = (qs.get("force") or ["0"])[0] in ("1", "true")
            self._send_json(200, bitwarden_vault.get_status(force=force))
            return
        if path == "/api/bitwarden/items":
            search = (qs.get("search") or [""])[0]
            folder_id = (qs.get("folder_id") or [""])[0]
            t_raw = (qs.get("type") or [""])[0]
            item_type = int(t_raw) if t_raw.isdigit() else None
            fav = (qs.get("favorite") or ["0"])[0] in ("1", "true")
            trash = (qs.get("trash") or ["0"])[0] in ("1", "true")
            force = (qs.get("force") or ["0"])[0] in ("1", "true")
            self._send_json(
                200,
                bitwarden_vault.list_vault_items(
                    search=search, folder_id=folder_id, item_type=item_type, favorite=fav, trash=trash, force=force
                ),
            )
            return
        if path == "/api/bitwarden/item":
            item_id = (qs.get("id") or [""])[0].strip()
            self._send_json(200, bitwarden_vault.get_item_detail(item_id))
            return
        if path == "/api/bitwarden/totp":
            item_id = (qs.get("id") or [""])[0].strip()
            self._send_json(200, bitwarden_vault.get_item_totp(item_id))
            return
        self._send_json(404, {"ok": False, "reason": "unknown_vault_endpoint"})

    def _handle_bitwarden_post(self, path: str, body: dict[str, Any]) -> None:
        if not self._check_vault_origin(require_same_origin=True):
            return
        import bitwarden_vault

        if path == "/api/bitwarden/unlock":
            self._send_json(
                200,
                bitwarden_vault.unlock_vault(
                    str(body.get("master_password") or ""),
                    auto_lock_minutes=int(body.get("auto_lock_minutes") or 15),
                ),
            )
            return
        if path == "/api/bitwarden/login":
            m_raw = body.get("method")
            method = int(m_raw) if isinstance(m_raw, (int, str)) and str(m_raw).isdigit() else None
            self._send_json(
                200,
                bitwarden_vault.login_vault(
                    str(body.get("email") or ""),
                    str(body.get("master_password") or ""),
                    method=method,
                    code=str(body.get("code") or "") or None,
                    auto_lock_minutes=int(body.get("auto_lock_minutes") or 15),
                ),
            )
            return
        if path == "/api/bitwarden/login-apikey":
            self._send_json(
                200,
                bitwarden_vault.login_with_apikey(
                    str(body.get("client_id") or ""),
                    str(body.get("client_secret") or ""),
                    str(body.get("master_password") or ""),
                    auto_lock_minutes=int(body.get("auto_lock_minutes") or 15),
                ),
            )
            return
        if path == "/api/bitwarden/logout":
            self._send_json(200, bitwarden_vault.logout_vault())
            return
        if path == "/api/bitwarden/lock":
            self._send_json(200, bitwarden_vault.lock_vault())
            return
        if path == "/api/bitwarden/sync":
            self._send_json(200, bitwarden_vault.sync_vault())
            return
        if path == "/api/bitwarden/generate":
            self._send_json(200, bitwarden_vault.generate_password(body))
            return
        if path == "/api/bitwarden/item/create":
            self._send_json(200, bitwarden_vault.create_item(body))
            return
        if path == "/api/bitwarden/item/edit":
            self._send_json(200, bitwarden_vault.edit_item(str(body.get("id") or ""), body))
            return
        if path == "/api/bitwarden/item/delete":
            self._send_json(
                200,
                bitwarden_vault.delete_item(str(body.get("id") or ""), permanent=bool(body.get("permanent"))),
            )
            return
        if path == "/api/bitwarden/item/restore":
            self._send_json(200, bitwarden_vault.restore_item(str(body.get("id") or "")))
            return
        if path == "/api/bitwarden/folder/create":
            self._send_json(200, bitwarden_vault.create_folder(str(body.get("name") or "")))
            return
        if path == "/api/bitwarden/import":
            self._send_json(
                200,
                bitwarden_vault.import_passwords(str(body.get("format") or ""), str(body.get("content") or "")),
            )
            return
        if path == "/api/bitwarden/open-platform":
            self._send_json(200, bitwarden_vault.open_platform_sync_target(str(body.get("target") or "")))
            return
        self._send_json(404, {"ok": False, "reason": "unknown_vault_action"})

    def _serve_static(self, rel_path: str) -> None:
        target = (FRONTEND_DIR / (rel_path.lstrip("/") or "index.html")).resolve()
        if not target.is_relative_to(FRONTEND_DIR.resolve()) or not target.is_file():
            self._send_json(404, {"ok": False, "reason": "asset_not_found"})
            return
        try:
            st = target.stat()
        except OSError:
            self._send_json(404, {"ok": False, "reason": "asset_not_found"})
            return
        cache_k = str(target)
        with _STATIC_LOCK:
            hit = _STATIC_CACHE.get(cache_k)
        if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
            _, _, ct_hdr, data, gz = hit
        else:
            ctype: str | None
            if target.suffix.lower() == ".glb":
                ctype = "model/gltf-binary"
            else:
                ctype, _ = mimetypes.guess_type(str(target))
            data = target.read_bytes()
            is_text = (ctype or "").startswith(("text/", "application/javascript", "application/json"))
            ct_hdr = f"{ctype}; charset=utf-8" if is_text else (ctype or "application/octet-stream")
            gz = gzip.compress(data, compresslevel=5) if (is_text and len(data) >= _GZIP_MIN_BYTES) else None
            with _STATIC_LOCK:
                _STATIC_CACHE[cache_k] = (st.st_mtime_ns, st.st_size, ct_hdr, data, gz)
        is_bin = rel_path.endswith((".png", ".glb"))
        cache_ctrl = "public, max-age=3600" if is_bin else "no-store, no-cache, must-revalidate, max-age=0"
        self._send_bytes(200, ct_hdr, data, gz, cache_ctrl, extra_no_cache=not is_bin)

    def _serve_sse(self) -> None:
        if not _SSE_SEM.acquire(blocking=False):
            self._send_json(503, {"ok": False, "reason": "too_many_sse_clients"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        try:
            conn = getattr(self, "connection", None)
            if conn is not None:
                try:
                    conn.settimeout(None)
                except OSError:
                    pass
            current_ver, _ = sync_evolve_bus.BUS.latest_version()
            raw_last = str(getattr(self, 'headers', {}).get('Last-Event-ID', '')).strip()
            valid_last = raw_last.isascii() and raw_last.isdecimal() and len(raw_last) <= 18
            previous_ver = int(raw_last) if valid_last else current_ver
            needs_resync = bool(raw_last) and (not valid_last or previous_ver > current_ver)
            last_ver = current_ver if needs_resync else previous_ver
            for _ in range(300):
                cur_ver, events, gap = sync_evolve_bus.BUS.events_since(last_ver)
                if needs_resync or gap or (cur_ver > last_ver and not events):
                    events.insert(0, {"source": "watch:resync", "summary": "状态已重新同步",
                                      "affected_tabs": ["fleet", "overview", "automations", "agents", "gw-providers", "gw-usage", "gw-logs", "gw-skills", "gw-mcp", "projects"]})
                needs_resync = False
                for event in events:
                    version = event.get('version')
                    event_id = f'id: {version}\n' if type(version) is int and version >= 0 else ''
                    ev_chunk = f"{event_id}event: change\ndata: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")
                    self.wfile.write(ev_chunk)
                last_ver = cur_ver
                def _build_pulse_chunk() -> bytes:
                    ov = collectors._cached("overview_brief", 2.0, collectors.build_overview_and_alerts)
                    book_hw = mini_probe.peek_hardware()
                    b_net = mini_probe.peek_network_and_wifi()
                    mini = collectors._cached("mini_snap", 1.0, collectors.fetch_mini_snapshot)
                    collectors.observe_mini_activity(mini)
                    mini_hw = (mini.get("hardware") or {}) if mini.get("online") else {}
                    m_net = (mini.get("network") or {}) if mini.get("online") else {}
                    swarm = mini.get("factor_swarm") or {}
                    v_now, _ = sync_evolve_bus.BUS.latest_version()
                    ai_live_activity = collectors._cached(
                        "ai_live_activity",
                        1.5,
                        lambda: _fleet_route_activity(mini),
                    )
                    mp_state = collectors._cached("magpie_state", 4.0, magpie_optimizer.get_full_optimizer_state)
                    mp_trace = (mp_state.get("trace") or {}) if isinstance(mp_state, dict) else {}
                    mp_native = (mp_state.get("native_features") or {}) if isinstance(mp_state, dict) else {}
                    pulse = {
                        "ts": ov["ts"],
                        "health_score": ov["health_score"],
                        "pending_approvals": ov["pending_approvals"],
                        "alerts_count": len(ov["alerts"]),
                        "book_cpu": book_hw.get("cpu_pct"),
                        "book_mem": book_hw.get("memory_pct"),
                        "book_cpu_at": book_hw.get("cpu_sampled_at"),
                        "book_mem_at": book_hw.get("memory_sampled_at"),
                        "book_temp": book_hw.get("temperature_c"),
                        "book_fan": book_hw.get("fan_rpm"),
                        "book_hw_at": book_hw.get("sampled_at"),
                        "book_sensor_at": book_hw.get("sensor_sampled_at"),
                        "book_sensor_state": book_hw.get("sensor_state"),
                        "book_down_bps": b_net.get("down_bps"),
                        "book_up_bps": b_net.get("up_bps"),
                        "book_net_at": b_net.get("counter_sample_at"),
                        "mini_online": bool(mini.get("online")),
                        "mini_cpu": mini_hw.get("cpu_pct"),
                        "mini_mem": mini_hw.get("memory_pct"),
                        "mini_cpu_at": mini_hw.get("cpu_sampled_at"),
                        "mini_mem_at": mini_hw.get("memory_sampled_at"),
                        "mini_temp": mini_hw.get("temperature_c"),
                        "mini_fan": mini_hw.get("fan_rpm"),
                        "mini_hw_at": mini_hw.get("sampled_at"),
                        "mini_sensor_at": mini_hw.get("sensor_sampled_at"),
                        "mini_sensor_state": mini_hw.get("sensor_state"),
                        "mini_down_bps": m_net.get("down_bps"),
                        "mini_up_bps": m_net.get("up_bps"),
                        "mini_net_at": m_net.get("counter_sample_at"),
                        "mini_latency_ms": mini.get("probe_latency_ms"),
                        "swarm_running": bool(swarm.get("running")),
                        "swarm_wave": swarm.get("wave"),
                        "swarm_pass": ((swarm.get("totals") or {}).get("pass")),
                        "bus_version": v_now,
                        "ai_live": {
                            "live_activity": ai_live_activity,
                            "provider_connectivity": mp_trace.get("provider_connectivity") or [],
                            "requests_today": (mp_trace.get("summary") or {}).get("requests_today"),
                            "native_features": {
                                "online": bool(mp_native.get("online")),
                                "quotas": mp_native.get("quotas") or [],
                                "trace_totals": mp_native.get("trace_totals") or {},
                                "traces": mp_native.get("traces") or [],
                            },
                        },
                    }
                    return f"event: pulse\ndata: {json.dumps(pulse, ensure_ascii=False)}\n\n".encode("utf-8")
                chunk = _build_pulse_chunk()
                self.wfile.write(chunk)
                self.wfile.flush()
                time.sleep(2)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.close_connection = True
            _SSE_SEM.release()

    def _serve_v2_stream(self, qs: dict[str, list[str]]) -> None:
        if not _V2_SSE_SEM.acquire(blocking=False):
            self._send_json(503, {"ok": False, "reason": "too_many_sse_clients"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        sub = None
        try:
            conn = getattr(self, "connection", None)
            if conn is not None:
                try:
                    conn.settimeout(None)
                except OSError:
                    pass
            raw_last = str(getattr(self, "headers", {}).get("Last-Event-ID", "")).strip()
            after = (qs.get("after") or [""])[0].strip()
            req_epoch = (qs.get("epoch") or [""])[0].strip()
            sub, initial = v2_runtime.RUNTIME.broker.subscribe(
                last_event_id=raw_last or None,
                after=after or None,
                expected_epoch=req_epoch or None,
            )
            for env in initial:
                self.wfile.write(env.format_sse())
            self.wfile.flush()
            for _ in range(600):
                env = sub.next_event(timeout=15.0)
                if env is None:
                    self.wfile.write(b": keepalive\n\n")
                else:
                    self.wfile.write(env.format_sse())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            if sub is not None:
                v2_runtime.RUNTIME.broker.unsubscribe(sub)
            self.close_connection = True
            _V2_SSE_SEM.release()

    def do_GET(self) -> None:
        self._response_started = False
        try:
            self._dispatch_get()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:
            if not self.path.startswith("/api/hermes-incidents"):
                try:
                    hermes_incident_bus.BUS.report_incident(
                        source="cockpit-get",
                        error=f"{type(exc).__name__}: {exc}",
                        endpoint=urllib.parse.urlsplit(self.path).path,
                        host="book",
                    )
                except Exception:
                    pass
            if getattr(self, "_response_started", False):
                self.close_connection = True
            else:
                self._send_json(500, {"ok": False, "reason": "backend_read_failed"})

    def end_headers(self) -> None:
        self._response_started = True
        super().end_headers()

    def _dispatch_get(self) -> None:
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        limits = {"/api/interflow": ("limit", 30), "/api/magpie/analytics": ("limit", 150),
                  "/api/magpie/logs": ("limit", 80), "/api/logs": ("lines", 100), "/api/ledger": ("limit", 120)}
        if u.path in limits:
            key, default = limits[u.path]
            try:
                limit = int(qs.get(key, [default])[0])
            except ValueError:
                return self._send_json(400, {"ok": False, "reason": "invalid_" + key})
        if u.path == "/api/health":
            self._send_json(200, {"ok": True, "service": "fleet-cockpit", "pid": os.getpid(),
                                  "ts": dt.datetime.now().isoformat(timespec="seconds")})
            return
        if u.path == "/api/personal-assistant/status":
            pa_candidates = (
                ROOT / "state" / "personal_assistant_status.json",
                HOME / ".hermes" / "mini-mirror" / "state" / "personal_assistant_status.json",
            )
            for pa_file in pa_candidates:
                if pa_file.exists():
                    try:
                        self._send_json(200, json.loads(pa_file.read_text(encoding="utf-8")))
                        return
                    except Exception:
                        continue
            self._send_json(200, {"ok": False, "reason": "status_snapshot_missing"})
            return
        if u.path == "/api/menubar-summary":
            def _build_mb():
                ov = collectors._cached("overview_brief", 3.0, collectors.build_overview_and_alerts)
                sl = collectors._cached("sleepless", 2.0, sleepless_control.CONTROLLER.status)
                mini = ov.get('mini') or {}
                hub = (mini.get('stock') or {}).get('realtime_hub') or {}
                quotes = hub.get('quote_objects')
                today = ov.get('magpie_today') or {}
                cost = today.get('total_cost_usd')
                count = today.get('request_count')
                usage_today = (((ov.get("usage") or {}).get("combined") or {}).get("today") or {})
                usage_count = usage_today.get("request_count")
                usage_cost = usage_today.get("total_cost_usd")

                def observed_money(amount, requests):
                    if type(requests) is not int or requests <= 0:
                        return None
                    if type(amount) in (int, float) and math.isfinite(amount):
                        return amount
                    return None

                if type(count) is int and count > 0:
                    observed_cost = observed_money(cost, count)
                else:
                    observed_cost = observed_money(usage_cost, usage_count)
                book = ov.get("book") or {}
                book_hw = book.get("hardware") or {}
                mini_hw = mini.get("hardware") or {}
                alerts = ov.get("alerts") or []
                net_down_bps = book_hw.get("net_down_bps")
                net_up_bps = book_hw.get("net_up_bps")
                net_in = round(float(net_down_bps) / 1024.0, 1) if isinstance(net_down_bps, (int, float)) else book_hw.get("net_in_kbps")
                net_out = round(float(net_up_bps) / 1024.0, 1) if isinstance(net_up_bps, (int, float)) else book_hw.get("net_out_kbps")
                cache_hit = today.get("cache_hit_pct")
                if cache_hit is None:
                    cache_hit = usage_today.get("cache_hit_pct")
                req_count = count if (type(count) is int and count > 0) else usage_count
                ai_live = ov.get("ai_live") or {}
                active_reqs = len(ai_live.get("active_requests") or []) if isinstance(ai_live.get("active_requests"), list) else 0
                mini_fan_info = mini_hw.get("fan") if isinstance(mini_hw.get("fan"), dict) else {}
                book_smc = book_fan.read_smc()
                book_fan_rpm = book_smc.get("rpm") if book_smc.get("available") else book_hw.get("fan_rpm")
                book_fan_pct = book_smc.get("percent") if book_smc.get("available") else None
                mini_fan_rpm_val = int(round(mini_fan_info.get("rpm") or mini_hw.get("fan_rpm"))) if isinstance(mini_fan_info.get("rpm") or mini_hw.get("fan_rpm"), (int, float)) else None
                mini_fan_pct_val = mini_fan_info.get("percent") if isinstance(mini_fan_info.get("percent"), (int, float)) else (min(100, int(round(mini_fan_rpm_val * 100.0 / 4900))) if mini_fan_rpm_val is not None else None)
                return {
                    "ok": True,
                    "ts": dt.datetime.now().isoformat(timespec="seconds"),
                    "health_score": ov.get("health_score"),
                    "book_cpu": book_hw.get("cpu_pct"),
                    "book_mem": book_hw.get("memory_pct") if book_hw.get("memory_pct") is not None else book_hw.get("mem_pct"),
                    "book_temp": book_hw.get("temperature_c") if book_hw.get("temperature_c") is not None else (book_hw.get("cpu_temp_c") or book_hw.get("temp_c")),
                    "book_battery": book_hw.get("battery_pct"),
                    "book_wifi": book_hw.get("wifi_ssid") or ((book.get("network") or {}).get("ssid")),
                    "book_fan_rpm": book_fan_rpm,
                    "book_fan_pct": book_fan_pct,
                    "book_fan_mode": book_fan.load_policy().get("mode"),
                    "net_in_kbps": net_in,
                    "net_out_kbps": net_out,
                    "mini_online": bool(mini.get("online")),
                    "mini_cpu": mini_hw.get("cpu_pct"),
                    "mini_mem": mini_hw.get("memory_pct") if mini_hw.get("memory_pct") is not None else mini_hw.get("mem_pct"),
                    "mini_temp": mini_hw.get("temperature_c") if mini_hw.get("temperature_c") is not None else (mini_hw.get("cpu_temp_c") or mini_hw.get("temp_c")),
                    "mini_fan_rpm": mini_fan_rpm_val,
                    "mini_fan_pct": mini_fan_pct_val,
                    "mini_fan_mode": mini_fan_info.get("mode") or mini_hw.get("fan_mode"),
                    "mini_transport": mini.get("probe_transport"),
                    "overview_at": ov.get('ts'),
                    "stock_quotes": quotes if mini.get('online') is True and hub.get('status') == 'available' and type(quotes) is int and quotes >= 0 else None,
                    "observed_cost_usd": observed_cost,
                    "cost_usd": observed_cost,
                    "today_requests": req_count,
                    "cache_hit_pct": cache_hit,
                    "active_requests": active_reqs,
                    "alerts_count": len(alerts),
                    "top_alert": (alerts[0].get("title") or alerts[0].get("message") or "") if alerts and isinstance(alerts[0], dict) else "",
                    "sleepless": sl,
                    "otp": _sanitize_menubar_otp(otp_automator.CONTROLLER.get_brief()),
                    "night_quiet": night_quiet_mode.get_brief(),
                }
            self._send_cached_json("menubar_summary", 2.0, _build_mb)
            return
        if u.path == "/api/macos-settings":
            self._send_cached_json("macos_settings", 4.0, macos_settings.get_system_controls)
            return
        if u.path == "/api/benchmark-watch":
            self._send_cached_json("benchmark_watch", 10.0, benchmark_auto_updater.get_watch_state)
            return
        if u.path == "/api/upstream-watch":
            self._send_cached_json("upstream_watch", 15.0, upstream_repo_watcher.get_upstream_watch_state)
            return
        if u.path == "/api/login-hub":
            def _build_login_hub():
                # Reuse warm overview cache if present; never stall /api/login-hub on a cold rebuild.
                ov = None
                with collectors._CACHE_LOCK:
                    cached_entry = collectors._CACHE.get("overview_brief")
                    if cached_entry:
                        ov = cached_entry[1]
                return login_hub.build_login_hub_snapshot(ov)
            self._send_cached_json("login_hub", 5.0, _build_login_hub)
            return
        if u.path == "/api/billing/hub":
            force_b = (qs.get("refresh") or ["0"])[0] in ("1", "true")
            if force_b:
                self._send_json(200, billing_ledger.get_billing_hub(force_refresh=True))
            else:
                self._send_cached_json("billing_hub", 30.0, lambda: billing_ledger.get_billing_hub(force_refresh=False))
            return
        if u.path == "/api/topology/registry":
            self._send_json(200, topology_registry.get_registry())
            return
        if u.path == "/api/otp/status":
            self._send_json(200, otp_automator.CONTROLLER.get_status())
            return
        if u.path == "/api/night-quiet":
            self._send_json(200, night_quiet_mode.get_status())
            return
        if u.path == "/api/thermal-dispatch":
            def read_thermal_dispatch():
                global _LAST_THERMAL_OK
                try:
                    status = alert_dispatcher._bridge_call("thermal_dispatch_status", {}, timeout=6.0)
                except (OSError, RuntimeError, ValueError):
                    if _LAST_THERMAL_OK is not None and (time.monotonic() - _LAST_THERMAL_OK[0]) < 45.0:
                        return {**_LAST_THERMAL_OK[1], "stale": True}
                    return {"ok": False, "reason": "thermal_scheduler_unavailable"}
                heartbeat = status.get("last_tick")
                devices = status.get("devices") if isinstance(status.get("devices"), dict) else {}
                mini_sampled = (devices.get("mini") or {}).get("sampled_at") if isinstance(devices.get("mini"), dict) else None
                now_ts = time.time()
                hb_fresh = False
                if isinstance(heartbeat, (int, float)):
                    if 0 <= now_ts - heartbeat <= 60:
                        hb_fresh = True
                    elif isinstance(mini_sampled, (int, float)) and abs(mini_sampled - heartbeat) <= 90:
                        hb_fresh = True
                if isinstance(devices.get("book"), dict) and devices["book"].get("reason") == "temperature_unavailable":
                    try:
                        book_hw = mini_probe.collect_hardware_fast() if hasattr(mini_probe, "collect_hardware_fast") else mini_probe.collect_hardware()
                        live_temp = (book_hw or {}).get("temp_c") or ((book_hw or {}).get("sensors") or {}).get("cpu_temp_c")
                        if isinstance(live_temp, (int, float)) and live_temp > 0:
                            devices = {**devices, "book": {**devices["book"], "temperature_c": round(float(live_temp), 1), "sampled_at": int(now_ts), "reason": None}}
                            status = {**status, "devices": devices}
                    except Exception:
                        pass
                ok = (status.get("enabled") is True and hb_fresh and not status.get("last_error"))
                res = {**status, "ok": ok}
                if ok:
                    _LAST_THERMAL_OK = (time.monotonic(), res)
                return res

            self._send_cached_json("thermal-dispatch", 3.0, read_thermal_dispatch)
            return
        if u.path == "/api/hermes-incidents":
            self._send_json(200, hermes_incident_bus.BUS.get_status())
            return
        if u.path == "/api/dispatch/state":
            self._send_json(200, agent_dispatch_gateway.GATEWAY.get_state())
            return
        if u.path == "/api/ledger":
            m_str = (qs.get("month") or [""])[0]
            mth_str = (qs.get("method") or [""])[0]
            cat_str = (qs.get("category") or [""])[0]
            q_str = (qs.get("query") or [""])[0]
            self._send_json(
                200,
                billing_ledger.get_ledger_snapshot(
                    month=m_str,
                    method=mth_str,
                    category=cat_str,
                    query=q_str,
                    limit=limit,
                ),
            )
            return
        if u.path == "/api/ledger/history":
            period, start, end = (qs.get(key, [default])[0] for key, default in (
                ("period", "90d"), ("from", ""), ("to", "")))
            try:
                payload = billing_ledger.get_ledger_history(period, start, end)
            except ValueError:
                return self._send_json(400, {"ok": False, "reason": "invalid_history_range"})
            self._send_json(200, payload)
            return
        if u.path == "/api/gateway/oauth-pool":
            self._send_json(200, chatgpt_oauth_pool.get_pool_status())
            return
        if u.path == "/api/dsh-runtime":
            self._send_json(200, dsh_cockpit_runtime.get_dsh_status())
            return
        if u.path == "/api/agent-locks":
            self._send_json(200, agent_task_guard.get_locks_status())
            return
        if u.path == "/api/super-agent/status":
            self._send_json(200, super_agent_dispatcher.get_bot_status())
            return
        if u.path.startswith("/api/bitwarden/"):
            self._handle_bitwarden_get(u.path, qs)
            return
        if u.path == "/api/stream":
            self._serve_sse()
            return
        if u.path == "/api/overview":
            self._send_cached_json("overview", 2.0, lambda: collectors._cached("overview_brief", 2.0, collectors.build_overview_and_alerts))
            return
        if u.path == "/popover":
            self._serve_static("popover.html")
            return
        if u.path == "/api/magpie":
            self._send_cached_json("magpie", 4.0, lambda: collectors._cached("magpie", 4.0, magpie_control.get_full_snapshot))
            return
        if u.path == "/api/skills/mini":
            self._send_json(200, collectors._cached("mini_skills", 30.0, collectors.collect_mini_skills))
            return
        if u.path == "/api/skills/book":
            self._send_json(200, collectors._cached("book_skills", 30.0, magpie_control.get_skills_snapshot))
            return
        if u.path == "/api/model-benchmarks":
            now = dt.datetime.now(model_benchmarks.SHANGHAI)
            today = now.date().isoformat()
            selected = (qs.get("day") or [""])[0]
            if selected == today:
                selected = ""
            if selected:
                try:
                    day = dt.date.fromisoformat(selected)
                    if day.isoformat() != selected or selected > today:
                        raise ValueError
                except ValueError:
                    self._send_json(400, {"ok": False, "reason": "invalid_usage_date"})
                    return

            directory = model_benchmarks.PUBLIC_PROFILES.parent
            try:
                published = (directory / model_benchmarks.benchmark_edition.NAME).stat().st_mtime_ns
            except FileNotFoundError:
                published = 0
            scope = f"{today}:{published}"

            def _read_benchmark_context():
                edition = model_benchmarks.benchmark_edition.read(directory)
                return model_benchmarks.snapshot(edition=edition, now=now), edition.get("work")

            def _build_benchmarks_resp():
                payload, evidence = collectors._cached("model_benchmarks", 20.0, _read_benchmark_context, scope=scope)
                edition = payload.get("edition", "legacy")
                if selected:
                    cutoff = dt.datetime.combine(day, dt.time(23, 59, 59), tzinfo=model_benchmarks.SHANGHAI)
                    payload = {**payload, "usage_date": selected, "usage": model_benchmarks.daily_usage(cutoff)}
                evaluation = collectors._cached("model_eval_snap", 15.0, lambda: model_evaluation.snapshot(payload["models"]),
                                                scope=edition)
                studio = collectors._cached("model_studio_snap", 15.0, lambda:
                    personal_benchmark_studio.build_studio_snapshot(payload["models"], payload["public"], evidence),
                    scope=edition)
                failover = collectors._cached("model_failover_snap", 15.0, lambda: model_failover.public_state(
                    payload["cohorts"], payload["public"], payload["models"], evaluation, studio), scope=edition)
                return {**payload, "evaluation": evaluation, "failover": failover, "studio": studio}

            slot = "history" if selected else "today"
            self._send_cached_json(f"model_benchmarks:{slot}", 15.0, _build_benchmarks_resp, scope=f"{scope}:{selected}")
            return
        if u.path == "/api/magpie/state":
            state = collectors._cached("magpie_state", 3.0, magpie_optimizer.get_full_optimizer_state)
            activity = collectors._cached("ai_live_activity", 1.5, lambda: _fleet_route_activity(
                collectors._cached("mini_snap", 1.0, collectors.fetch_mini_snapshot)
            ))
            self._send_json(200, {**state, "trace": {**state["trace"], "live_activity": activity}})
            return
        if u.path == "/api/system-deep":
            self._send_json(200, collectors._cached("system_deep", 6.0, system_telemetry.collect_deep_system_telemetry))
            return
        if u.path == "/api/interflow":
            self._send_json(200, interflow_bus.get_interflow_state(limit=limit))
            return
        if u.path == "/api/node-monitor":
            nid = (qs.get("id") or [""])[0].strip()
            ov = collectors._cached("overview_brief", 4.0, collectors.build_overview_and_alerts)
            mp = collectors._cached("magpie_state", 4.0, magpie_optimizer.get_full_optimizer_state)
            ccs = collectors._cached("magpie", 4.0, magpie_control.get_full_snapshot)
            au = collectors._cached("automations_brief", 8.0, collectors.collect_automations) if nid in ("sw-hermes", "out-feishu", "in-wechat", "in-dingtalk", "in-mail", "in-media", "in-bili", "in-xhs", "in-douyin", "in-quark", "in-youtube", "in-x", "pipe-trans", "pipe-bilinote", "out-intel") else {}
            q = collectors._cached("quant_full", 8.0, collectors.collect_stock) if nid in ("in-stock", "in-amv", "in-stockdb", "sw-quant", "pipe-swarm", "out-factors") else {}
            self._send_json(200, system_telemetry.inspect_factory_node(nid, overview=ov, magpie_state=mp, ccswitch=ccs, automations=au, quant=q))
            return
        if u.path == "/api/magpie/analytics":
            p_period = (qs.get("period") or ["today"])[0]
            p_start, p_end = (qs.get(key, [""])[0] for key in ("from", "to"))
            p_app = (qs.get("app_type") or [""])[0]
            p_prov = (qs.get("provider_id") or [""])[0]
            p_model = (qs.get("model") or [""])[0]
            p_st = (qs.get("status") or [""])[0]
            ak = f"ccs_analytics:{p_period}:{p_start}:{p_end}:{p_app}:{p_prov}:{p_model}:{p_st}:{limit}"
            self._send_cached_json(
                ak,
                4.0,
                lambda: magpie_control.get_usage_analytics(
                    period=p_period, start=p_start, end=p_end, app_type=p_app,
                    provider_id=p_prov, model=p_model, status_filter=p_st, limit=limit
                ),
                scope=dt.datetime.now().date().isoformat(),
            )
            return
        if u.path == "/api/monitor":
            self._send_cached_json("monitor", 15, lambda: collectors._cached("monitor", 15, _monitor_snapshot))
            return
        if u.path == "/api/magpie/verification":
            import route_verification

            period = (qs.get("period") or ["24h"])[0]
            if period not in route_verification.WINDOWS or len(qs.get("period", [])) > 1:
                self._send_json(400, {"ok": False, "reason": "invalid_period"})
                return

            # Use the same local instant for the day boundary and the evidence window.
            observed = dt.datetime.now().astimezone()
            day_scope = observed.date().isoformat() if period == "today" else ""

            def _read_verification():
                try:
                    mini = collectors._cached("mini_snap", 1.0, collectors.fetch_mini_snapshot)
                    activity = mini.get("gateway_activity") if mini.get("online") else None
                except (OSError, ValueError, AttributeError, TimeoutError):
                    activity = None
                return route_verification.snapshot(
                    period=period, now=observed, mini=activity.get("verification") if isinstance(activity, dict) else None,
                )

            self._send_cached_json(f"magpie_verification:{period}", 3.0, _read_verification, scope=day_scope)
            return
        if u.path == "/api/magpie/logs":
            self._send_json(
                200,
                magpie_control.get_request_logs(
                    limit=limit,
                    app_type=(qs.get("app_type") or [""])[0],
                    model=(qs.get("model") or [""])[0],
                    errors_only=(qs.get("errors_only") or ["0"])[0] in ("1", "true"),
                ),
            )
            return
        if u.path == "/api/agents":
            self._send_json(200, collectors._cached("agents_full", 10.0, collectors.collect_agents_and_evolution))
            return
        if u.path == "/api/automations":
            self._send_json(200, collectors.collect_automations())
            return
        if u.path == "/api/quant":
            self._send_cached_json("quant", 20.0, lambda: collectors._cached("quant_full", 20.0, collectors.collect_stock))
            return
        if u.path == "/api/quant/quotes":
            self._send_json(200, v2_collectors.query_live_quotes((qs.get("symbols") or [""])[0]))
            return
        if u.path == "/api/network-hub":
            def _build_net_hub():
                ov = collectors._cached("overview_brief", 4.0, collectors.build_overview_and_alerts)
                return network_control.build_network_hub(ov)
            self._send_json(200, collectors._cached("network_hub_full", 10.0, _build_net_hub))
            return
        if u.path == "/api/network/history":
            link, period, start, end = (qs.get(key, [default])[0] for key, default in (
                ("link", "tailscale"), ("period", "24h"), ("from", ""), ("to", "")))
            try:
                payload = network_control.get_transfer_history(link, period, start, end)
            except ValueError:
                return self._send_json(400, {"ok": False, "reason": "invalid_history_range"})
            self._send_json(200, payload)
            return
        if u.path == "/api/monitor/health":
            def monitor_health():
                with ThreadPoolExecutor(max_workers=3) as pool:
                    http = pool.submit(collectors.MINI.check_http_plane)
                    ssh = pool.submit(collectors.MINI.check_ssh)
                    mini_gateway = pool.submit(_probe_mini_gateway_state)
                    payload = collectors._cached("monitor", 15, _monitor_snapshot)
                    links = {**http.result(), **ssh.result()}
                    gateway_evidence = mini_gateway.result()
                mode_info = collectors.MINI.active_mode()
                devices = {host: {"time": data.get("collected_at"), "gateway": data.get("gateway_state"),
                                  "scanner": data.get("scanner_state"), "stale": bool(data.get("stale"))}
                           for host, data in payload["devices"].items()}
                if "mini" in devices:
                    devices["mini"] = _merge_mini_gateway_health(devices["mini"], gateway_evidence)
                return {"ok": any(link["ok"] for link in links.values())
                        and all(d["time"] and not d["stale"] and d["gateway"] == d["scanner"] == "ok" for d in devices.values()),
                        "links": links, "devices": devices, "mode": mode_info["mode"], "transport_mode": mode_info}
            self._send_json(200, collectors._cached("monitor_health", 55, monitor_health))
            return
        if u.path == "/api/network/scan-wifi":
            self._send_json(200, network_control.scan_wifi_networks((qs.get("host") or ["book"])[0]))
            return
        if u.path == "/api/network/wifi-status":
            self._send_json(200, network_control.read_wifi_switch_status((qs.get("host") or ["book"])[0]))
            return
        if u.path == "/api/sleepless":
            self._send_json(200, sleepless_control.CONTROLLER.status())
            return
        if u.path == "/api/sleepless/history":
            period, start, end = (qs.get(key, [default])[0] for key, default in (
                ("period", "7d"), ("from", ""), ("to", "")))
            try:
                payload = sleepless_control.CONTROLLER.history(period, start, end)
            except ValueError:
                return self._send_json(400, {"ok": False, "reason": "invalid_history_range"})
            self._send_json(200, payload)
            return
        if u.path == "/api/hardware/history":
            host = (qs.get("host") or ["book"])[0]
            period = (qs.get("period") or ["24h"])[0]
            start = (qs.get("from") or [""])[0]
            end = (qs.get("to") or [""])[0]
            try:
                payload = hardware_history.query_history(host, period, start, end)
            except ValueError:
                return self._send_json(400, {"ok": False, "reason": "invalid_hardware_history_query"})
            self._send_json(200, payload)
            return
        if u.path == "/api/v2/summary":
            payload = dict(v2_runtime.RUNTIME.get_summary())
            coord = getattr(v2_operations, "COORDINATOR", None)
            if coord is not None and getattr(coord, "is_configured", False):
                merged_revs = dict(payload.get("resource_revisions") or {})
                merged_revs.update(coord.get_all_revisions())
                payload["resource_revisions"] = merged_revs
            if "sleepless" not in payload:
                sl_snap = _v2_summary_sleepless()
                if sl_snap is not None:
                    payload["sleepless"] = sl_snap
            self._send_json(200, payload)
            return
        if u.path == "/api/v2/stream":
            self._serve_v2_stream(qs)
            return
        if u.path == "/api/v2/operations":
            coord = getattr(v2_operations, "COORDINATOR", None)
            if coord is None or not getattr(coord, "is_configured", False) or not hasattr(coord, "list_recent_operations"):
                self._send_json(200, {"ok": True, "revisions": {}, "operations": []})
                return
            self._send_json(
                200,
                {
                    "ok": True,
                    "revisions": coord.get_all_revisions(),
                    "operations": coord.list_recent_operations(limit=20),
                },
            )
            return
        if u.path.startswith("/api/v2/operations/"):
            op_id = urllib.parse.unquote(u.path[len("/api/v2/operations/") :]).strip("/")
            observe = (qs.get("observe") or [""])[0].strip().lower() in ("1", "true", "yes")
            coord = getattr(v2_operations, "COORDINATOR", None)
            rec = (
                coord.get_operation(op_id, observe=observe)
                if (coord is not None and getattr(coord, "is_configured", False) and hasattr(coord, "get_operation"))
                else None
            )
            if rec is None:
                self._send_json(404, {"ok": False, "reason": "operation_not_found"})
                return
            self._send_json(200, {"ok": True, "operation": rec})
            return
        if u.path.startswith("/api/v2/devices/"):
            host = urllib.parse.unquote(u.path[len("/api/v2/devices/") :]).strip("/").lower()
            try:
                payload = v2_runtime.RUNTIME.get_device_detail(host)
            except ValueError:
                return self._send_json(400, {"ok": False, "reason": "invalid_device_host"})
            self._send_json(200, payload)
            return
        if u.path == "/api/fan/state":
            book = book_fan.get_state()
            mini = collectors._cached("fan_mini_state", 3.0, _mini_fan_state)
            self._send_json(200, {"ok": True, "book": book, "mini": mini, "night_quiet": night_quiet_mode.get_status()})
            return
        if u.path == "/api/gateway-engine":
            gw_host = str(_GATEWAY_STATUS.get("host") or "127.0.0.1")
            gw_port = int(_GATEWAY_STATUS.get("port") or 21003)
            health = v2_collectors._http_json(f"http://{gw_host}:{gw_port}/health", timeout=1.5)
            if isinstance(health, dict):
                payload = dict(health)
                payload["gateway_mode"] = _GATEWAY_STATUS.get("mode", "embedded")
                payload["gateway_ownership"] = _GATEWAY_STATUS.get("ownership", "uninitialized")
                payload["gateway_owned"] = bool(_GATEWAY_STATUS.get("owned", False))
                if _GATEWAY_STATUS.get("reason"):
                    payload["startup_reason"] = _GATEWAY_STATUS["reason"]
                self._send_json(200, payload)
            else:
                self._send_json(200, {"ok": False, "gateway_mode": _GATEWAY_STATUS.get("mode", "embedded"), "gateway_ownership": _GATEWAY_STATUS.get("ownership", "uninitialized")})
            return
        if u.path == "/api/sync-bus":
            self._send_json(200, sync_evolve_bus.BUS.status())
            return
        if u.path == "/api/ports":
            self._send_cached_json("ports", 4.0, lambda: collectors._cached("ports", 4.0, collectors.collect_ports))
            return
        if u.path == "/api/port-audit":
            self._send_json(200, collectors._cached("port_audit", 30.0, collectors.collect_port_audit))
            return
        if u.path == "/api/projects":
            self._send_json(200, {"ok": True, "projects": collectors._cached("projects", 30.0, collectors.collect_projects_index)})
            return
        if u.path.startswith("/api/project/"):
            name = urllib.parse.unquote(u.path[len("/api/project/") :])
            self._send_json(200, collectors.inspect_project_detail(name))
            return
        if u.path == "/api/logs":
            host = (qs.get("host") or ["book"])[0].lower()
            lp = (qs.get("path") or [""])[0]
            n = limit
            lv = (qs.get("level") or [""])[0]
            if host == "mini":
                try:
                    q = urllib.parse.urlencode({"path": lp, "lines": n, "level": lv})
                    self._send_json(200, _mini_get(f"/logs?{q}"))
                except Exception as exc:
                    self._send_json(200, {"ok": False, "reason": str(exc)[:140]})
            else:
                self._send_json(200, mini_probe.read_log_tail(lp, lines=n, level=lv))
            return
        if u.path in ("/v2", "/v2/", "/v2/index.html"):
            self._serve_static("v2/index.html")
            return
        if u.path in ("/v2/app.js", "/v2/styles.css", "/v2/routes.js", "/v2/views.js", "/v2/ops.js"):
            self._serve_static(u.path)
            return
        if u.path in (
            "/",
            "/index.html",
            "/app.js",
            "/model_evaluation.js",
            "/model_studio.js",
            "/benchmark_board.js",
            "/route_verification.js",
            "/route_verification.css",
            "/monitor.js",
            "/particle_flow.js",
            "/dispatch_center.js",
            "/data_hub.js",
            "/fleet_charts.js",
            "/visual_hub.js",
            "/personal_assistant_panel.js",
            "/cyto_topology.js",
            "/tv_telemetry.js",
            "/styles.css",
            "/vendor/lucide.min.js",
            "/vendor/echarts.min.js",
            "/vendor/cytoscape.min.js",
            "/vendor/lightweight-charts.standalone.production.js",
        ):
            self._serve_static("index.html" if u.path == "/" else u.path)
            return
        if u.path == "/favicon.ico":
            self._serve_static(magpie_control.MAGPIE_ICON)
            return
        if u.path.startswith("/assets/icons/") and u.path.endswith(".png") and ".." not in u.path:
            self._serve_static(u.path)
            return
        self._send_json(404, {"ok": False, "reason": "not_found"})

    def do_POST(self) -> None:
        if not self._check_post_request():
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length < 0:
                raise ValueError
            if length > _MAX_POST_BYTES:
                self.close_connection = True
                self._send_json(413, {"ok": False, "reason": "request_body_too_large"})
                return
            body = json.loads(self.rfile.read(length)) if length else {}
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, UnicodeError):
            self.close_connection = True
            self._send_json(400, {"ok": False, "reason": "invalid_json"})
            return
        try:
            path = urllib.parse.urlsplit(self.path).path
            if path == "/api/hardware/detail-focus":
                if not self._check_vault_origin(require_same_origin=True):
                    return
                mini_probe.note_hardware_detail()
                v2_runtime.RUNTIME.note_detail_focus()
                self._send_json(200, {"ok": True})
                return
            if path == "/api/personal-assistant/action":
                if not self._check_vault_origin(require_same_origin=True):
                    return
                action = str(body.get("action") or "").strip()
                py_mini = "python3"
                allowed = {
                    "ping_xiaodou": (
                        "curl --noproxy '*' -sS -m 5 http://127.0.0.1:22180/health"
                    ),
                    "refresh_status": (
                        f"{py_mini} ~/.hermes/bin/personal_assistant_hub.py"
                    ),
                    "run_content_harvest": (
                        f"{py_mini} ~/.hermes/bin/content_harvester.py && {py_mini} ~/.hermes/bin/personal_assistant_hub.py"
                    ),
                    "reconnect_feishu_ws": (
                        "launchctl kickstart -k gui/$(id -u)/ai.hermes.gateway && sleep 4 && "
                        f"{py_mini} ~/.hermes/bin/personal_assistant_hub.py"
                    ),
                }
                if action not in allowed:
                    self._send_json(400, {"ok": False, "reason": "unsupported_action"})
                    return
                last_err = ""
                for host in ("fleet-peer-et", "fleet-peer", "fleet-peer-ts"):
                    try:
                        proc = subprocess.run(
                            ["ssh", "-o", "ConnectTimeout=4", "-o", "BatchMode=yes", host, allowed[action]],
                            capture_output=True, text=True, timeout=55,
                        )
                        if proc.returncode == 0:
                            subprocess.run(
                                [str(HOME / ".hermes/bin/sync_from_mini.sh")],
                                capture_output=True, text=True, timeout=20,
                            )
                            self._send_json(200, {
                                "ok": True,
                                "action": action,
                                "host": host,
                                "output": (proc.stdout or "").strip()[:600],
                            })
                            return
                        last_err = (proc.stderr or proc.stdout or f"rc={proc.returncode}").strip()[:240]
                    except Exception as exc:
                        last_err = f"{type(exc).__name__}: {exc}"[:240]
                self._send_json(502, {"ok": False, "action": action, "error": last_err or "mini_unreachable"})
                return
            if path.startswith("/api/bitwarden/"):
                self._handle_bitwarden_post(path, body)
                return
            if path.startswith("/mcp/"):
                client_id = urllib.parse.unquote(path[len("/mcp/") :]).strip("/") or "codex"
                rpc_resp = agent_dispatch_gateway.GATEWAY.handle_mcp_jsonrpc(client_id, body)
                raw = json.dumps(rpc_resp, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("mcp-session-id", f"fleet-{client_id}")
                self.end_headers()
                self.wfile.write(raw)
                return
            coord = getattr(v2_operations, "COORDINATOR", None)
            hdr_op_id = (self.headers.get("X-Op-Id") or "").strip() or None
            hdr_exp_rev = (self.headers.get("X-Expected-Revision") or "").strip() or None
            hdr_op_target = (self.headers.get("X-Op-Target") or "").strip() or None
            hdr_v2_op = (self.headers.get("X-V2-Operation") or "").strip().lower() in ("1", "true", "yes")
            has_v2_envelope = (
                hdr_v2_op
                or hdr_op_id is not None
                or hdr_exp_rev is not None
                or hdr_op_target is not None
                or any(k in body for k in ("op_id", "expected_revision", "op_target", "v2_op"))
            )
            http_status = 200
            if coord is not None and hasattr(coord, "is_whitelisted") and (
                has_v2_envelope or (getattr(coord, "is_configured", False) and coord.is_whitelisted(path))
            ):
                if has_v2_envelope and (hdr_v2_op or body.get("v2_op")) and not coord.is_whitelisted(path):
                    http_status, res = coord.execute(
                        path,
                        body,
                        lambda clean_body: run_action(path, clean_body),
                        op_id=hdr_op_id,
                        expected_revision=hdr_exp_rev,
                        op_target=hdr_op_target,
                        source=str(body.get("source_window") or "web"),
                    )
                elif coord.is_whitelisted(path):
                    http_status, res = coord.execute(
                        path,
                        body,
                        lambda clean_body: run_action(path, clean_body),
                        op_id=hdr_op_id,
                        expected_revision=hdr_exp_rev,
                        op_target=hdr_op_target,
                        source=str(body.get("source_window") or "web"),
                    )
                    if not has_v2_envelope and isinstance(res, dict):
                        res = {k: v for k, v in res.items() if k != "operation"}
                else:
                    res = run_action(path, body)
            else:
                res = run_action(path, body)
            if res.get("ok") and path.startswith(("/api/magpie/", "/api/sleepless/", "/api/actions/")):
                if path not in ("/api/magpie/probe", "/api/magpie/probe-all", "/api/magpie/set-mode", "/api/magpie/add-harness", "/api/actions/refresh", "/api/actions/network-ping", "/api/actions/evolution-policy"):
                    tabs = ["gw-providers", "gw-usage", "overview"] if path.startswith("/api/magpie/") else ["fleet", "overview"] if "/sleepless/" in path else ["overview", "agents"]
                    sync_evolve_bus.BUS.emit_change(
                        f"action:{path}",
                        f"已响应改动 {path}，自动联动更新相关模块",
                        affected_tabs=tabs,
                        cache_prefix="",
                        trigger_evolve_sync=("/actions/rsi-" in path or "/actions/skill-" in path or "/actions/keyword-" in path),
                    )
            elif (
                not res.get("ok")
                and not path.startswith("/api/hermes-incidents")
                and res.get("reason") not in ("unknown_action", "invalid_json", "invalid_action_parameters", "missing_fields")
            ):
                err_msg = str(res.get("error") or res.get("detail") or res.get("reason") or "").strip()
                err_low = err_msg.lower()
                if err_msg and any(
                    kw in err_low
                    for kw in (
                        "timeout", "502", "503", "504", "500", "httperror", "connection", "unreachable", "offline",
                        "permission", "unauthorized", "forbidden", "tcc", "keychain", "cookie", "expired", "401", "403",
                        "sqlite", "duckdb", "database", "schema", "corrupt", "write failed", "写库", "权限", "未授权",
                    )
                ):
                    hermes_incident_bus.BUS.report_incident(
                        source="cockpit-action",
                        error=err_msg,
                        endpoint=path,
                        host="mini" if str(body.get("host") or "").lower() == "mini" else "book",
                    )
            self._send_json(404 if res.get("reason") == "unknown_action" else http_status, res)
        except (ValueError, TypeError):
            self._send_json(400, {"ok": False, "reason": "invalid_action_parameters"})
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:
            if not self.path.startswith("/api/hermes-incidents"):
                try:
                    hermes_incident_bus.BUS.report_incident(
                        source="cockpit-post",
                        error=f"{type(exc).__name__}: {exc}",
                        endpoint=urllib.parse.urlsplit(self.path).path,
                        host="mini" if isinstance(body, dict) and str(body.get("host") or "").lower() == "mini" else "book",
                    )
                except Exception:
                    pass
            self._send_json(500, {"ok": False, "reason": "backend_action_failed"})


class ThreadingCockpitServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError)):
            return
        if isinstance(exc, OSError) and getattr(exc, "errno", None) in (9, 32, 54, 57, 60):
            return
        super().handle_error(request, client_address)


def _start_configured_gateway(
    cli_mode: str | None = None,
    host: str = "127.0.0.1",
    port: int = 21003,
) -> dict[str, Any]:
    global _GATEWAY_HANDLE, _GATEWAY_STATUS
    resolved_mode = gateway_proxy_engine.resolve_gateway_mode(cli_mode, os.environ)
    result = gateway_proxy_engine.start_gateway_with_ownership(resolved_mode, host=host, port=port)
    _GATEWAY_HANDLE = result
    _GATEWAY_STATUS = {
        key: val
        for key, val in result.items()
        if key not in ("server", "thread")
    }
    return result


def _shutdown_cockpit_services(
    srv: Any | None = None,
    gateway_handle: dict[str, Any] | None = None,
    *,
    drain_timeout: float = 5.0,
) -> dict[str, bool]:
    """Drain v2_runtime & hardware_history queues and stop ONLY an owned embedded gateway."""
    global _GATEWAY_HANDLE
    drained_runtime = False
    drained_history = False
    stopped_gateway = False
    try:
        runtime = getattr(v2_runtime, "RUNTIME", None)
        if runtime is not None and hasattr(runtime, "stop"):
            runtime.stop(drain_history=True, timeout=drain_timeout)
            drained_runtime = True
    except Exception:
        pass
    try:
        writer = getattr(hardware_history, "WRITER", None)
        if writer is not None and hasattr(writer, "stop"):
            writer.stop(drain=True, timeout=drain_timeout)
            drained_history = True
        elif writer is not None and hasattr(writer, "flush"):
            writer.flush(timeout=drain_timeout)
            drained_history = True
    except Exception:
        pass
    target_handle = gateway_handle if gateway_handle is not None else _GATEWAY_HANDLE
    try:
        if target_handle is not None and hasattr(gateway_proxy_engine, "stop_owned_gateway"):
            stopped_gateway = bool(gateway_proxy_engine.stop_owned_gateway(target_handle, timeout=drain_timeout))
    except Exception:
        pass
    if target_handle is _GATEWAY_HANDLE:
        _GATEWAY_HANDLE = None
    if srv is not None:
        try:
            srv.server_close()
        except Exception:
            pass
    return {
        "drained_runtime": drained_runtime,
        "drained_history": drained_history,
        "stopped_gateway": stopped_gateway,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="全设备与 AI 集群总控台 (Fleet Cockpit)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=20002)
    ap.add_argument(
        "--gateway-mode",
        choices=gateway_proxy_engine.VALID_GATEWAY_MODES,
        default=None,
        help="模型转发归属模式：embedded（默认内嵌）/ standalone（独立进程，不静默回退）/ disabled（关闭）",
    )
    ap.add_argument("--gateway-port", type=int, default=21003)
    args = ap.parse_args(argv)
    try:
        resolved_gw_mode = gateway_proxy_engine.resolve_gateway_mode(args.gateway_mode, os.environ)
    except ValueError as exc:
        ap.error(str(exc))
    srv = ThreadingCockpitServer((args.host, args.port), CockpitHandler)
    gw_handle = _start_configured_gateway(resolved_gw_mode, "127.0.0.1", args.gateway_port)
    mini_probe.ensure_background_sampler()
    v2_runtime.wire_default_sources(v2_runtime.RUNTIME)
    v2_runtime.RUNTIME.start()
    _wire_v2_operations()
    book_fan.ensure_policy_loop()
    otp_automator.CONTROLLER.start()
    hermes_incident_bus.BUS.start()
    sync_evolve_bus.BUS.start(invalidate_cb=collectors.invalidate_cache)
    if not gw_handle.get("ok"):
        print(
            f"Fleet Cockpit gateway startup notice: mode={gw_handle.get('mode')} "
            f"ownership={gw_handle.get('ownership')} reason={gw_handle.get('reason')} "
            f"port={gw_handle.get('port')}",
            file=sys.stderr,
            flush=True,
        )
    def _watch_mini_activity() -> None:
        while True:
            try:
                collectors.poll_mini_activity()
            except Exception:
                pass
            time.sleep(5.0)
    threading.Thread(target=_watch_mini_activity, name="cockpit-mini-activity", daemon=True).start()
    def _warmup_caches() -> None:
        try:
            collectors._cached("overview_brief", 8.0, collectors.build_overview_and_alerts)
        except Exception:
            pass
    threading.Thread(target=_warmup_caches, name="cockpit-cache-warmup", daemon=True).start()

    def _request_shutdown(_signum: int, _frame: Any) -> None:
        threading.Thread(target=srv.shutdown, daemon=True).start()

    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, _request_shutdown)
            except (OSError, ValueError):
                pass

    print(
        f"Fleet Cockpit running at http://{args.host}:{args.port} "
        f"(gateway mode={gw_handle.get('mode')}, ownership={gw_handle.get('ownership')})",
        flush=True,
    )
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _shutdown_cockpit_services(srv, gw_handle)
    return 0


if __name__ == "__main__":
    sys.exit(main())
