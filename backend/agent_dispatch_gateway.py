#!/usr/bin/env python3
"""Unified Agent Interface & MCP Dispatch Gateway (Agent-Edition Magpie).

Ports and unifies battle-tested patterns from:
- chernomaz/aMazeControlPlane: Streamable-HTTP/SSE MCP handshake probe, per-agent
  `tools/list` filtering (hide unauthorized tools), and anti-loop rate limiting.
- lloyd-aloysius/mcp-gateway: `server__tool` namespacing, 3-state ACL
  (allow / deny / inherit), per-tool kill switch, pasted `mcp.json` importer.
- wink-run/tokenbank: in-process built-in fleet tools + external stdio/HTTP MCP
  aggregation + plain HTTP/CLI tool wrapping + multi-agent config sync with backup.

Mounted directly on Fleet Cockpit (`http://127.0.0.1:20002/mcp/<client_id>`) so
zero new ports are required.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import pathlib
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from typing import Any

import billing_ledger
import book_fan
import collectors
import hermes_incident_bus
import interflow_bus
import login_hub
import magpie_control
import network_control
import night_quiet_mode
import otp_automator
import sleepless_control
import workbench_status

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "state"
STATE_FILE = STATE_DIR / "agent_dispatch_gateway.json"
LOCK_FILE = STATE_DIR / "agent_dispatch_gateway.lock"
SYNC_BACKUP_DIR = STATE_DIR / "mcp_sync_backups"
STDIO_BRIDGE_SCRIPT = ROOT / "scripts" / "fleet_mcp_stdio.py"
HOME = pathlib.Path.home()

GATEWAY_BASE_URL = "http://127.0.0.1:20002"

DEFAULT_AGENTS: list[dict[str, Any]] = [
    {
        "id": "codex",
        "name": "Codex",
        "icon": "codex",
        "default_policy": "allow",
        "rate_limit_per_min": 60,
        "config_path": str(HOME / ".codex" / "config.toml"),
        "config_format": "codex_toml",
        "enabled": True,
    },
    {
        "id": "claude-code",
        "name": "Claude Code",
        "icon": "claude",
        "default_policy": "allow",
        "rate_limit_per_min": 60,
        "config_path": str(HOME / ".claude.json"),
        "config_format": "mcp_servers_json",
        "enabled": True,
    },
    {
        "id": "hermes",
        "name": "Hermes",
        "icon": "hermes",
        "default_policy": "allow",
        "rate_limit_per_min": 60,
        "config_path": str(HOME / ".hermes" / "config.yaml"),
        "config_format": "hermes_yaml",
        "enabled": True,
    },
    {
        "id": "workbuddy",
        "name": "WorkBuddy",
        "icon": "workbuddy",
        "default_policy": "allow",
        "rate_limit_per_min": 60,
        "config_path": str(HOME / ".workbuddy" / "mcp.json"),
        "config_format": "mcp_servers_json",
        "enabled": True,
    },
    {
        "id": "cursor",
        "name": "Cursor",
        "icon": "cursor",
        "default_policy": "allow",
        "rate_limit_per_min": 60,
        "config_path": str(HOME / ".cursor" / "mcp.json"),
        "config_format": "mcp_servers_json",
        "enabled": True,
    },
    {
        "id": "dsh",
        "name": "DeepSeek Harness",
        "icon": "deepseek",
        "default_policy": "allow",
        "rate_limit_per_min": 60,
        "config_path": str(ROOT / "state" / "dsh_mcp_config.json"),
        "config_format": "mcp_servers_json",
        "enabled": True,
    },
]

# Built-in interface providers exposed directly in-process (zero subprocess overhead)
BUILTIN_PROVIDERS: list[dict[str, Any]] = [
    {
        "id": "fleet-hardware",
        "name": "双机硬件与电源",
        "subtitle": "CPU/温度/风扇/夜间静音/防休眠",
        "category": "hardware",
        "transport": "builtin",
        "enabled": True,
        "builtin": True,
    },
    {
        "id": "fleet-network",
        "name": "双机网络与通道",
        "subtitle": "Wi-Fi/雷雳/Tailscale 状态",
        "category": "network",
        "transport": "builtin",
        "enabled": True,
        "builtin": True,
    },
    {
        "id": "fleet-software",
        "name": "个人软件与验证码",
        "subtitle": "OTP/登录会话/账单/工作台",
        "category": "software",
        "transport": "builtin",
        "enabled": True,
        "builtin": True,
    },
    {
        "id": "fleet-gateway",
        "name": "模型路由与抢修",
        "subtitle": "模型网关/股票/自动化/Hermes抢修",
        "category": "gateway",
        "transport": "builtin",
        "enabled": True,
        "builtin": True,
    },
]

# Tool specifications: (provider_id, short_name, description, risk_level, input_schema)
# risk_level: "read" (auto-allow) | "high" (intercept & pause for approval when policy=approve)
BUILTIN_TOOLS: list[dict[str, Any]] = [
    {
        "provider": "fleet-hardware",
        "name": "fleet__hardware_status",
        "description": "读取 MacBook Pro 与 Mac mini 实时硬件状态（CPU、内存、温度、风扇转速、夜间静音与防休眠状态）。",
        "risk": "read",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "provider": "fleet-hardware",
        "name": "fleet__night_quiet_toggle",
        "description": "【高危写入】开启或关闭双机夜间静音模式（风扇上限 + 并发限流）。",
        "risk": "high",
        "inputSchema": {
            "type": "object",
            "properties": {"enabled": {"type": "boolean", "description": "true 开启夜间静音，false 关闭"}},
            "required": ["enabled"],
        },
    },
    {
        "provider": "fleet-hardware",
        "name": "fleet__sleepless_toggle",
        "description": "【高危写入】开启或关闭 MacBook 合盖防休眠。",
        "risk": "high",
        "inputSchema": {
            "type": "object",
            "properties": {"enabled": {"type": "boolean", "description": "true 开启防休眠，false 关闭"}},
            "required": ["enabled"],
        },
    },
    {
        "provider": "fleet-network",
        "name": "fleet__network_status",
        "description": "读取双机 Wi-Fi、雷雳直连与 Tailscale 在线和链路状态。",
        "risk": "read",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "provider": "fleet-software",
        "name": "fleet__otp_latest",
        "description": "读取中控台验证码接管引擎最近捕获的脱敏验证码记录（仅读状态与时间/来源，不越权读私密聊天）。",
        "risk": "read",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "provider": "fleet-software",
        "name": "fleet__login_sessions",
        "description": "查看各平台（飞书、小红书、B站、抖音、StockDB 等）登录态健康状态与直达入口。",
        "risk": "read",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "provider": "fleet-software",
        "name": "fleet__workbenches_status",
        "description": "读取全机所有工作台与后台常驻服务的运行状态与异常巡检结果。",
        "risk": "read",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "provider": "fleet-software",
        "name": "fleet__billing_summary",
        "description": "读取 API 厂商余额监控与当月记账汇总（不含凭据）。",
        "risk": "read",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "provider": "fleet-gateway",
        "name": "fleet__model_routes",
        "description": "读取当前模型网关在线状态、活跃供应商与各 Agent 路由绑定。",
        "risk": "read",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "provider": "fleet-gateway",
        "name": "fleet__stock_status",
        "description": "读取 A 股行情与 StockDB 数据底座同步状态。",
        "risk": "read",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "provider": "fleet-gateway",
        "name": "fleet__report_incident",
        "description": "向 Hermes 消息触发抢修总线提交异常事件（支持 dry_run 演练）。",
        "risk": "read",
        "inputSchema": {
            "type": "object",
            "properties": {
                "error": {"type": "string"},
                "endpoint": {"type": "string"},
                "host": {"type": "string", "enum": ["book", "mini"]},
                "dry_run": {"type": "boolean"},
            },
            "required": ["error"],
        },
    },
]


@contextmanager
def _locked():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOCK_FILE, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def _now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _suggest_key(name: str) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", str(name or "").strip().lower()).strip("-")
    return s or f"srv-{uuid.uuid4().hex[:6]}"


def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "high_risk_policy": "approve",  # "approve" (intercept & pause) | "allow_audit"
        "agents": [dict(a) for a in DEFAULT_AGENTS],
        "providers": [dict(p) for p in BUILTIN_PROVIDERS],
        # acl[agent_id][provider_id] = "allow" | "deny" | "inherit"
        "acl": {},
        # disabled_tools: list of full tool names globally killed
        "disabled_tools": [],
        # cached discovered tools for external providers: provider_id -> list[dict]
        "discovered_tools": {},
        # pending high-risk approvals
        "pending_approvals": [],
        # recent tool call audit trail
        "audit": [],
        "updated_at": _now_iso(),
    }


def _read_state_unlocked() -> dict[str, Any]:
    if not STATE_FILE.exists():
        st = _default_state()
        _write_state_unlocked(st)
        return st
    try:
        raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _default_state()
        base = _default_state()
        for k, v in base.items():
            raw.setdefault(k, v)
        # Ensure built-in providers always exist while preserving user enabled state
        existing_p = {p["id"]: p for p in raw.get("providers") or [] if isinstance(p, dict) and p.get("id")}
        merged_p: list[dict[str, Any]] = []
        for bp in BUILTIN_PROVIDERS:
            cur = existing_p.pop(bp["id"], None)
            if cur:
                item = dict(bp)
                item["enabled"] = bool(cur.get("enabled", True))
                merged_p.append(item)
            else:
                merged_p.append(dict(bp))
        for _, ep in existing_p.items():
            merged_p.append(ep)
        raw["providers"] = merged_p
        return raw
    except Exception:
        return _default_state()


def _write_state_unlocked(st: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    st["updated_at"] = _now_iso()
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


# ---------------------------------------------------------------------------
# Ported from lloyd-aloysius/mcp-gateway `server-config-import.ts`
# ---------------------------------------------------------------------------
def parse_pasted_server_config(raw: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)
    except Exception as exc:
        return {"ok": False, "error": f"JSON 解析失败: {exc}"}
    if not isinstance(parsed, dict):
        return {"ok": False, "error": "配置必须是 JSON 对象"}

    def _build_one(obj: Any, name_hint: str = "") -> dict[str, Any]:
        if not isinstance(obj, dict):
            return {"ok": False, "error": "服务配置项必须是对象"}
        cmd = str(obj.get("command") or "").strip()
        url = str(obj.get("url") or "").strip()
        if not cmd and not url:
            return {"ok": False, "error": "必须提供 command (stdio) 或 url (http/sse)"}
        if cmd:
            return {
                "ok": True,
                "value": {
                    "id": _suggest_key(name_hint or pathlib.Path(cmd).name),
                    "name": name_hint or pathlib.Path(cmd).name,
                    "transport": "stdio",
                    "command": cmd,
                    "args": [str(a) for a in (obj.get("args") or []) if isinstance(a, (str, int, float))],
                    "env": {str(k): str(v) for k, v in (obj.get("env") or {}).items()} if isinstance(obj.get("env"), dict) else {},
                    "category": "mcp",
                    "subtitle": f"stdio: {cmd}",
                },
            }
        t_hint = str(obj.get("type") or obj.get("transport") or "http").lower()
        transport = "sse" if t_hint in ("sse", "sse-only") else "http"
        host = urllib.parse.urlparse(url).netloc or url[:36]
        return {
            "ok": True,
            "value": {
                "id": _suggest_key(name_hint or host),
                "name": name_hint or host,
                "transport": transport,
                "url": url,
                "headers": {str(k): str(v) for k, v in (obj.get("headers") or {}).items()} if isinstance(obj.get("headers"), dict) else {},
                "category": "mcp",
                "subtitle": host,
            },
        }

    if isinstance(parsed.get("mcpServers"), dict):
        entries = list(parsed["mcpServers"].items())
        if not entries:
            return {"ok": False, "error": "mcpServers 为空"}
        items = []
        for name, cfg in entries:
            r = _build_one(cfg, str(name))
            if r.get("ok"):
                items.append(r["value"])
        if not items:
            return {"ok": False, "error": "未解析出有效的 MCP 服务"}
        return {"ok": True, "items": items}

    if "command" in parsed or "url" in parsed:
        r = _build_one(parsed, str(parsed.get("name") or ""))
        return {"ok": True, "items": [r["value"]]} if r.get("ok") else r

    # Shorthand {"server-name": {...}}
    items = []
    for name, cfg in parsed.items():
        r = _build_one(cfg, str(name))
        if r.get("ok"):
            items.append(r["value"])
    if not items:
        return {"ok": False, "error": "未识别出合法的 MCP/HTTP 配置"}
    return {"ok": True, "items": items}


# ---------------------------------------------------------------------------
# Ported from chernomaz/aMazeControlPlane `mcp_probe.py` (stdlib urllib)
# ---------------------------------------------------------------------------
def _parse_sse_or_json(body: str) -> dict[str, Any]:
    txt = (body or "").strip()
    if not txt:
        return {}
    if txt.startswith("{"):
        return json.loads(txt)
    for line in txt.splitlines():
        s = line.strip()
        if s.startswith("data:"):
            payload = s[5:].strip()
            if payload:
                return json.loads(payload)
    raise ValueError("响应中未找到有效 JSON 或 SSE data 载荷")


def probe_http_mcp_tools(url: str, headers: dict[str, str] | None = None, timeout: float = 5.0) -> list[dict[str, Any]]:
    url = url.rstrip("/")
    base_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        **(headers or {}),
    }

    def _post(payload: dict[str, Any], extra_headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], str]:
        hdrs = dict(base_headers)
        if extra_headers:
            hdrs.update(extra_headers)
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=hdrs, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, raw_hdrs, resp.read().decode("utf-8", errors="replace")

    # Step 1: initialize
    status1, hdrs1, body1 = _post(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "fleet-dispatch-probe", "version": "1.0.0"},
            },
        }
    )
    if status1 != 200:
        raise RuntimeError(f"initialize HTTP {status1}")
    sid = hdrs1.get("mcp-session-id")
    extra = {"mcp-session-id": sid} if sid else {}

    # Step 2: notifications/initialized (best-effort)
    try:
        _post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, extra)
    except Exception:
        pass

    # Step 3: tools/list
    status3, _, body3 = _post({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, extra)
    if status3 != 200:
        raise RuntimeError(f"tools/list HTTP {status3}")
    parsed = _parse_sse_or_json(body3)
    if "error" in parsed:
        raise RuntimeError(f"tools/list error: {parsed['error']}")
    tools = (parsed.get("result") or {}).get("tools")
    return tools if isinstance(tools, list) else []


def call_http_mcp_tool(
    url: str,
    tool_name: str,
    arguments: dict[str, Any],
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    url = url.rstrip("/")
    base_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        **(headers or {}),
    }

    def _post(payload: dict[str, Any], extra_headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], str]:
        hdrs = dict(base_headers)
        if extra_headers:
            hdrs.update(extra_headers)
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=hdrs, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, raw_hdrs, resp.read().decode("utf-8", errors="replace")

    _, hdrs1, _ = _post(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "fleet-dispatch-gateway", "version": "1.0.0"},
            },
        }
    )
    sid = hdrs1.get("mcp-session-id")
    extra = {"mcp-session-id": sid} if sid else {}
    _, _, body = _post(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments or {}},
        },
        extra,
    )
    parsed = _parse_sse_or_json(body)
    if "error" in parsed:
        return {"ok": False, "error": str(parsed["error"])}
    return {"ok": True, "result": parsed.get("result")}


# ---------------------------------------------------------------------------
# Built-in tool execution (in-process, zero subprocess overhead)
# ---------------------------------------------------------------------------
def _execute_builtin_tool(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    args = arguments if isinstance(arguments, dict) else {}
    if tool_name == "fleet__hardware_status":
        return {
            "ok": True,
            "book_fan": book_fan.get_state(),
            "night_quiet": night_quiet_mode.get_brief(),
            "sleepless": sleepless_control.CONTROLLER.status(),
        }
    if tool_name == "fleet__night_quiet_toggle":
        return night_quiet_mode.update_and_apply({"enabled": bool(args.get("enabled"))})
    if tool_name == "fleet__sleepless_toggle":
        en = bool(args.get("enabled"))
        return sleepless_control.CONTROLLER.enable() if en else sleepless_control.CONTROLLER.disable()
    if tool_name == "fleet__network_status":
        return {
            "ok": True,
            "wifi": network_control.get_local_wifi_panel(),
            "tailscale": network_control.get_tailscale_detail(),
        }
    if tool_name == "fleet__otp_latest":
        return otp_automator.CONTROLLER.get_brief()
    if tool_name == "fleet__login_sessions":
        return login_hub.build_login_hub_snapshot()
    if tool_name == "fleet__workbenches_status":
        return workbench_status.collect_runtime()
    if tool_name == "fleet__billing_summary":
        return billing_ledger.get_billing_hub()
    if tool_name == "fleet__model_routes":
        snap = magpie_control.get_full_snapshot()
        return {
            "ok": True,
            "runtime": snap.get("gateway_runtime"),
            "providers": [
                {"id": p.get("id"), "name": p.get("name"), "enabled": p.get("enabled"), "category": p.get("category")}
                for p in (snap.get("providers") or [])
            ],
        }
    if tool_name == "fleet__stock_status":
        st = collectors._cached("quant_full", 15.0, collectors.collect_stock)
        return {"ok": True, "summary": st.get("summary") or st.get("status") or {}, "updated_at": st.get("updated_at")}
    if tool_name == "fleet__report_incident":
        return hermes_incident_bus.BUS.report_incident(
            source="mcp-agent-tool",
            error=str(args.get("error") or ""),
            endpoint=str(args.get("endpoint") or "fleet__report_incident"),
            host=str(args.get("host") or "book"),
            dry_run=bool(args.get("dry_run", False)),
            sync=True,
        )
    return {"ok": False, "error": f"unknown builtin tool: {tool_name}"}


# ---------------------------------------------------------------------------
# Core Dispatch Gateway Class
# ---------------------------------------------------------------------------
class AgentDispatchGateway:
    def __init__(self) -> None:
        self._rate_lock = threading.Lock()
        # agent_id -> list[epoch_seconds]
        self._call_windows: dict[str, list[float]] = {}

    def _is_provider_allowed(self, st: dict[str, Any], agent_id: str, provider: dict[str, Any]) -> bool:
        if not provider.get("enabled", True):
            return False
        agent = next((a for a in (st.get("agents") or []) if a.get("id") == agent_id), None)
        if agent and not agent.get("enabled", True):
            return False
        rule = ((st.get("acl") or {}).get(agent_id) or {}).get(provider["id"], "inherit")
        if rule == "deny":
            return False
        if rule == "allow":
            return True
        default_pol = (agent or {}).get("default_policy", "allow")
        return default_pol != "deny"

    def _all_tools_for_provider(self, st: dict[str, Any], provider: dict[str, Any]) -> list[dict[str, Any]]:
        pid = provider["id"]
        if provider.get("transport") == "builtin":
            return [dict(t) for t in BUILTIN_TOOLS if t["provider"] == pid]
        if provider.get("transport") == "cli":
            return [
                {
                    "provider": pid,
                    "name": f"{pid}__run",
                    "description": provider.get("subtitle") or f"执行本地 CLI: {provider.get('command', '')}",
                    "risk": "high",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"args": {"type": "array", "items": {"type": "string"}}},
                    },
                }
            ]
        raw_tools = (st.get("discovered_tools") or {}).get(pid) or []
        out = []
        for t in raw_tools:
            if not isinstance(t, dict) or not t.get("name"):
                continue
            short = str(t["name"])
            out.append(
                {
                    "provider": pid,
                    "raw_name": short,
                    "name": f"{pid}__{short}",
                    "description": str(t.get("description") or ""),
                    "risk": "high" if any(k in short.lower() for k in ("delete", "write", "drop", "exec", "shell", "set", "update", "send")) else "read",
                    "inputSchema": t.get("inputSchema") or {"type": "object", "properties": {}},
                }
            )
        return out

    def list_tools_for_agent(self, agent_id: str) -> list[dict[str, Any]]:
        """Ported from aMazeControlPlane tool_list_filter: hide unauthorized & killed tools."""
        with _locked():
            st = _read_state_unlocked()
        disabled = set(st.get("disabled_tools") or [])
        tools: list[dict[str, Any]] = []
        for prov in st.get("providers") or []:
            if not self._is_provider_allowed(st, agent_id, prov):
                continue
            for t in self._all_tools_for_provider(st, prov):
                if t["name"] in disabled:
                    continue
                tools.append(
                    {
                        "name": t["name"],
                        "description": t["description"],
                        "inputSchema": t["inputSchema"],
                    }
                )
        return tools

    def _check_rate_limit(self, agent_id: str, limit_per_min: int) -> bool:
        now = time.time()
        with self._rate_lock:
            win = [t for t in self._call_windows.get(agent_id, []) if now - t < 60.0]
            if len(win) >= max(1, limit_per_min):
                self._call_windows[agent_id] = win
                return False
            win.append(now)
            self._call_windows[agent_id] = win
            return True

    def _record_audit(
        self,
        *,
        agent_id: str,
        provider_id: str,
        tool_name: str,
        status: str,
        latency_ms: int,
        summary: str = "",
    ) -> None:
        entry = {
            "id": f"dc-{uuid.uuid4().hex[:8]}",
            "ts": _now_iso(),
            "agent_id": agent_id,
            "provider_id": provider_id,
            "tool": tool_name,
            "status": status,  # ok | denied | pending_approval | rate_limited | error
            "latency_ms": latency_ms,
            "summary": summary[:180],
        }
        with _locked():
            st = _read_state_unlocked()
            st["audit"] = ([entry] + list(st.get("audit") or []))[:120]
            _write_state_unlocked(st)
        try:
            interflow_bus.record_feedback(
                kind="control" if status == "ok" else "alert",
                from_node=f"agent-{agent_id}",
                to_node=provider_id,
                action=tool_name,
                message=summary or f"{agent_id} -> {tool_name} ({status})",
                status="ok" if status == "ok" else ("warn" if status in ("pending_approval", "denied", "rate_limited") else "err"),
                result_summary=summary[:120],
                latency_ms=latency_ms,
            )
        except Exception:
            pass

    def call_tool(
        self,
        agent_id: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        bypass_approval: bool = False,
    ) -> dict[str, Any]:
        t0 = time.time()
        args = arguments if isinstance(arguments, dict) else {}
        with _locked():
            st = _read_state_unlocked()

        agent = next((a for a in (st.get("agents") or []) if a.get("id") == agent_id), None)
        rate_limit = int((agent or {}).get("rate_limit_per_min") or 60)
        if not self._check_rate_limit(agent_id, rate_limit):
            ms = int((time.time() - t0) * 1000)
            self._record_audit(agent_id=agent_id, provider_id="policy", tool_name=tool_name, status="rate_limited", latency_ms=ms, summary=f"超过每分钟 {rate_limit} 次调用上限")
            return {"ok": False, "status": "rate_limited", "error": f"触发防死循环熔断：每分钟上限 {rate_limit} 次"}

        if tool_name in set(st.get("disabled_tools") or []):
            ms = int((time.time() - t0) * 1000)
            self._record_audit(agent_id=agent_id, provider_id="policy", tool_name=tool_name, status="denied", latency_ms=ms, summary="工具已被全局急停关闭")
            return {"ok": False, "status": "denied", "error": "该工具已被全局急停禁用"}

        target_prov = None
        target_tool = None
        for prov in st.get("providers") or []:
            for t in self._all_tools_for_provider(st, prov):
                if t["name"] == tool_name:
                    target_prov = prov
                    target_tool = t
                    break
            if target_tool:
                break

        if not target_prov or not target_tool:
            ms = int((time.time() - t0) * 1000)
            self._record_audit(agent_id=agent_id, provider_id="unknown", tool_name=tool_name, status="error", latency_ms=ms, summary="未找到目标工具")
            return {"ok": False, "status": "not_found", "error": f"未注册的工具: {tool_name}"}

        if not self._is_provider_allowed(st, agent_id, target_prov):
            ms = int((time.time() - t0) * 1000)
            self._record_audit(agent_id=agent_id, provider_id=target_prov["id"], tool_name=tool_name, status="denied", latency_ms=ms, summary="当前 Agent 无权访问该接口")
            return {"ok": False, "status": "denied", "error": f"Agent `{agent_id}` 未被授权接入 `{target_prov['id']}`"}

        # High-risk interception -> pause & queue for 1-click Feishu/Cockpit approval
        if not bypass_approval and target_tool.get("risk") == "high" and st.get("high_risk_policy", "approve") == "approve":
            req_id = f"apr-{uuid.uuid4().hex[:8]}"
            item = {
                "id": req_id,
                "ts": _now_iso(),
                "agent_id": agent_id,
                "provider_id": target_prov["id"],
                "tool": tool_name,
                "arguments": args,
                "status": "pending",
            }
            with _locked():
                st2 = _read_state_unlocked()
                st2["pending_approvals"] = ([item] + list(st2.get("pending_approvals") or []))[:40]
                _write_state_unlocked(st2)
            ms = int((time.time() - t0) * 1000)
            self._record_audit(agent_id=agent_id, provider_id=target_prov["id"], tool_name=tool_name, status="pending_approval", latency_ms=ms, summary=f"高危写入已拦截等待放行 ({req_id})")
            try:
                interflow_bus._push_feishu_text(
                    f"【高危接口拦截待放行】\n单号：{req_id}\nAgent：{agent_id}\n接口：{tool_name}\n参数：{json.dumps(args, ensure_ascii=False)[:160]}\n请在中控台「接口调度中心」一键放行或拒绝。"
                )
            except Exception:
                pass
            return {
                "ok": False,
                "status": "pending_approval",
                "approval_id": req_id,
                "error": f"高危操作已拦截暂停（单号 {req_id}），请在中控台或飞书确认放行。",
            }

        try:
            if target_prov.get("transport") == "builtin":
                res = _execute_builtin_tool(tool_name, args)
            elif target_prov.get("transport") in ("http", "sse"):
                res = call_http_mcp_tool(
                    str(target_prov.get("url") or ""),
                    str(target_tool.get("raw_name") or tool_name),
                    args,
                    headers=target_prov.get("headers") or {},
                )
            else:
                res = {"ok": False, "error": f"暂不支持实时执行 {target_prov.get('transport')} 通道"}
        except Exception as exc:
            res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        ms = int((time.time() - t0) * 1000)
        ok = bool(res.get("ok", True))
        self._record_audit(
            agent_id=agent_id,
            provider_id=target_prov["id"],
            tool_name=tool_name,
            status="ok" if ok else "error",
            latency_ms=ms,
            summary="执行成功" if ok else str(res.get("error") or "执行失败"),
        )
        if not ok:
            try:
                hermes_incident_bus.BUS.report_incident(
                    source=f"dispatch:{agent_id}",
                    endpoint=tool_name,
                    host="book",
                    error=str(res.get("error") or "tool call failed"),
                )
            except Exception:
                pass
        return res

    def handle_mcp_jsonrpc(self, client_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Standard MCP Streamable-HTTP JSON-RPC 2.0 handler at `/mcp/<client_id>`."""
        req_id = payload.get("id")
        method = str(payload.get("method") or "")
        params = payload.get("params")
        if not isinstance(params, dict):
            params = {}

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {"listChanged": True}},
                    "serverInfo": {"name": "fleet-cockpit-dispatch", "version": "1.0.0"},
                },
            }
        if method == "notifications/initialized":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self.list_tools_for_agent(client_id)}}
        if method == "tools/call":
            tname = str(params.get("name") or "")
            targs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            res = self.call_tool(client_id, tname, targs)
            is_err = not bool(res.get("ok", True))
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": is_err,
                    "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}],
                },
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    # ------------------------------------------------------------------
    # Admin / UI APIs
    # ------------------------------------------------------------------
    _AGENT_TO_MAGPIE_COL = {
        "codex": "enabled_codex",
        "claude-code": "enabled_claude",
        "hermes": "enabled_hermes",
        "workbuddy": "enabled_workbuddy",
        "dsh": "enabled_dsh",
    }

    def _merged_providers(self, st: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, dict[str, str]]]:
        """Merge built-in + pasted providers with all discovered client MCP servers."""
        providers = [dict(p) for p in (st.get("providers") or [])]
        by_id = {p["id"]: p for p in providers if p.get("id")}
        acl_out: dict[str, dict[str, str]] = {k: dict(v) for k, v in (st.get("acl") or {}).items()}
        overrides = st.get("discovered_overrides") or {}

        try:
            discovered = magpie_control.get_mcp_servers_snapshot()
        except Exception:
            discovered = []

        for m in discovered:
            if not isinstance(m, dict) or not m.get("id"):
                continue
            mid = str(m["id"])
            if mid in by_id:
                continue
            agents_map = m.get("agents") or {}
            enabled_cnt = int(m.get("enabled_count") or 0)
            ov = overrides.get(mid)
            global_enabled = bool(ov["enabled"]) if isinstance(ov, dict) and "enabled" in ov else enabled_cnt > 0
            providers.append(
                {
                    "id": mid,
                    "name": str(m.get("name") or mid),
                    "subtitle": str(m.get("command_line") or "").strip()[:48] or f"{enabled_cnt} 个 Agent 已配",
                    "category": "mcp",
                    "transport": "mcp-discovered",
                    "enabled": global_enabled,
                    "builtin": False,
                    "discovered": True,
                    "enabled_count": enabled_cnt,
                }
            )
            for aid, col in self._AGENT_TO_MAGPIE_COL.items():
                agent_acl = acl_out.setdefault(aid, {})
                if mid not in agent_acl:
                    agent_acl[mid] = "allow" if bool(agents_map.get(col)) else "deny"
        return providers, acl_out

    def get_state(self) -> dict[str, Any]:
        with _locked():
            st = _read_state_unlocked()
        merged_providers, effective_acl = self._merged_providers(st)
        providers_out = []
        disabled_set = set(st.get("disabled_tools") or [])
        for p in merged_providers:
            tools = self._all_tools_for_provider(st, p)
            providers_out.append(
                {
                    **p,
                    "tool_count": len(tools),
                    "tools": [
                        {"name": t["name"], "description": t["description"], "risk": t.get("risk", "read"), "disabled": t["name"] in disabled_set}
                        for t in tools
                    ],
                }
            )
        return {
            "ok": True,
            "gateway_url": f"{GATEWAY_BASE_URL}/mcp/<client_id>",
            "high_risk_policy": st.get("high_risk_policy", "approve"),
            "agents": st.get("agents") or [],
            "providers": providers_out,
            "acl": effective_acl,
            "disabled_tools": st.get("disabled_tools") or [],
            "pending_approvals": [x for x in (st.get("pending_approvals") or []) if x.get("status") == "pending"],
            "audit": (st.get("audit") or [])[:40],
            "updated_at": st.get("updated_at") or "",
        }

    def toggle_provider(self, provider_id: str, enabled: bool | None = None, agent_id: str = "") -> dict[str, Any]:
        """Click-to-toggle: if agent_id is given, toggles per-agent ACL allow/deny; else global provider enabled."""
        with _locked():
            st = _read_state_unlocked()
            prov = next((p for p in (st.get("providers") or []) if p.get("id") == provider_id), None)
            merged_providers, effective_acl = self._merged_providers(st)
            merged_prov = prov or next((p for p in merged_providers if p.get("id") == provider_id), None)
            if not merged_prov:
                return {"ok": False, "reason": "provider_not_found"}
            if agent_id:
                acl = st.setdefault("acl", {})
                agent_acl = acl.setdefault(agent_id, {})
                cur_rule = (effective_acl.get(agent_id) or {}).get(provider_id, "inherit")
                if cur_rule == "allow":
                    cur_allowed = bool(merged_prov.get("enabled", True))
                elif cur_rule == "deny":
                    cur_allowed = False
                else:
                    cur_allowed = self._is_provider_allowed(st, agent_id, merged_prov)
                next_val = (not cur_allowed) if enabled is None else bool(enabled)
                agent_acl[provider_id] = "allow" if next_val else "deny"
                if next_val and not merged_prov.get("enabled", True):
                    if prov:
                        prov["enabled"] = True
                    else:
                        st.setdefault("discovered_overrides", {})[provider_id] = {"enabled": True}
            else:
                next_en = (not bool(merged_prov.get("enabled", True))) if enabled is None else bool(enabled)
                if prov:
                    prov["enabled"] = next_en
                else:
                    st.setdefault("discovered_overrides", {})[provider_id] = {"enabled": next_en}
            _write_state_unlocked(st)
        return {"ok": True, "state": self.get_state()}

    def toggle_tool_kill(self, tool_name: str, disabled: bool | None = None) -> dict[str, Any]:
        with _locked():
            st = _read_state_unlocked()
            cur = set(st.get("disabled_tools") or [])
            target = (tool_name not in cur) if disabled is None else bool(disabled)
            if target:
                cur.add(tool_name)
            else:
                cur.discard(tool_name)
            st["disabled_tools"] = sorted(cur)
            _write_state_unlocked(st)
        return {"ok": True, "state": self.get_state()}

    def set_high_risk_policy(self, policy: str) -> dict[str, Any]:
        if policy not in ("approve", "allow_audit"):
            return {"ok": False, "reason": "invalid_policy"}
        with _locked():
            st = _read_state_unlocked()
            st["high_risk_policy"] = policy
            _write_state_unlocked(st)
        return {"ok": True, "state": self.get_state()}

    def resolve_approval(self, approval_id: str, decision: str) -> dict[str, Any]:
        if decision not in ("approve", "reject"):
            return {"ok": False, "reason": "invalid_decision"}
        target = None
        with _locked():
            st = _read_state_unlocked()
            for item in st.get("pending_approvals") or []:
                if item.get("id") == approval_id and item.get("status") == "pending":
                    item["status"] = "approved" if decision == "approve" else "rejected"
                    item["resolved_at"] = _now_iso()
                    target = dict(item)
                    break
            _write_state_unlocked(st)
        if not target:
            return {"ok": False, "reason": "approval_not_found"}
        exec_res = None
        if decision == "approve":
            exec_res = self.call_tool(target["agent_id"], target["tool"], target.get("arguments") or {}, bypass_approval=True)
        return {"ok": True, "decision": decision, "execution": exec_res, "state": self.get_state()}

    def add_provider_from_paste(self, raw_json: str) -> dict[str, Any]:
        parsed = parse_pasted_server_config(raw_json)
        if not parsed.get("ok"):
            return parsed
        added = []
        with _locked():
            st = _read_state_unlocked()
            provs = st.setdefault("providers", [])
            by_id = {p["id"]: p for p in provs}
            for item in parsed.get("items") or []:
                pid = item["id"]
                entry = {
                    **item,
                    "enabled": True,
                    "builtin": False,
                    "added_at": _now_iso(),
                }
                if pid in by_id:
                    by_id[pid].update(entry)
                else:
                    provs.append(entry)
                    by_id[pid] = entry
                added.append(pid)
            _write_state_unlocked(st)
        # Best-effort auto-probe for HTTP/SSE providers
        for pid in added:
            self.probe_provider(pid)
        return {"ok": True, "added": added, "state": self.get_state()}

    def remove_provider(self, provider_id: str) -> dict[str, Any]:
        with _locked():
            st = _read_state_unlocked()
            prov = next((p for p in (st.get("providers") or []) if p.get("id") == provider_id), None)
            if not prov:
                return {"ok": False, "reason": "provider_not_found"}
            if prov.get("builtin"):
                return {"ok": False, "reason": "cannot_delete_builtin"}
            st["providers"] = [p for p in st["providers"] if p.get("id") != provider_id]
            (st.get("discovered_tools") or {}).pop(provider_id, None)
            for agent_acl in (st.get("acl") or {}).values():
                agent_acl.pop(provider_id, None)
            _write_state_unlocked(st)
        return {"ok": True, "state": self.get_state()}

    def probe_provider(self, provider_id: str) -> dict[str, Any]:
        with _locked():
            st = _read_state_unlocked()
            prov = next((p for p in (st.get("providers") or []) if p.get("id") == provider_id), None)
        if not prov:
            return {"ok": False, "reason": "provider_not_found"}
        if prov.get("transport") == "builtin":
            return {"ok": True, "tool_count": len(self._all_tools_for_provider(st, prov))}
        if prov.get("transport") in ("http", "sse"):
            try:
                tools = probe_http_mcp_tools(str(prov.get("url") or ""), headers=prov.get("headers") or {})
                with _locked():
                    st2 = _read_state_unlocked()
                    st2.setdefault("discovered_tools", {})[provider_id] = tools
                    _write_state_unlocked(st2)
                return {"ok": True, "tool_count": len(tools), "state": self.get_state()}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
        return {"ok": True, "note": "stdio provider registered"}

    # ------------------------------------------------------------------
    # Multi-Agent Client Config Generator (all 6 agents, non-destructive)
    # ------------------------------------------------------------------
    def generate_client_sync_bundle(self, write_files: bool = False) -> dict[str, Any]:
        """Generates ready-to-apply single-entry MCP configs for all 6 agents.

        Always writes a timestamped preview bundle to `state/mcp_sync_bundle.json`.
        Only modifies live client JSON files (with backup) when `write_files=True`
        and never touches Codex/Hermes YAML/TOML blindly without explicit confirmation.
        """
        with _locked():
            st = _read_state_unlocked()
        results = []
        ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        SYNC_BACKUP_DIR.mkdir(parents=True, exist_ok=True)

        for ag in st.get("agents") or []:
            aid = ag["id"]
            endpoint_url = f"{GATEWAY_BASE_URL}/mcp/{aid}"
            stdio_entry = {
                "command": "python3",
                "args": [str(STDIO_BRIDGE_SCRIPT), "--client", aid, "--url", endpoint_url],
            }
            http_entry = {"type": "http", "url": endpoint_url}
            fmt = ag.get("config_format")
            cfg_path = pathlib.Path(ag.get("config_path") or "")
            snippet = ""
            applied = False
            backup_path = ""

            if fmt == "codex_toml":
                snippet = (
                    f"[mcp_servers.fleet-dispatch]\n"
                    f'url = "{endpoint_url}"\n'
                )
            elif fmt == "hermes_yaml":
                snippet = (
                    f"mcp_servers:\n"
                    f"  fleet-dispatch:\n"
                    f"    url: {endpoint_url}\n"
                )
            else:
                snippet = json.dumps({"mcpServers": {"fleet-dispatch": stdio_entry}}, ensure_ascii=False, indent=2)
                if write_files and cfg_path:
                    try:
                        cfg_path.parent.mkdir(parents=True, exist_ok=True)
                        cur_data: dict[str, Any] = {}
                        if cfg_path.exists():
                            backup = SYNC_BACKUP_DIR / f"{aid}-{ts}.json.bak"
                            shutil.copy2(cfg_path, backup)
                            backup_path = str(backup)
                            cur_data = json.loads(cfg_path.read_text(encoding="utf-8") or "{}")
                        if isinstance(cur_data, dict):
                            cur_data.setdefault("mcpServers", {})["fleet-dispatch"] = stdio_entry
                            tmp = cfg_path.with_suffix(".tmp")
                            tmp.write_text(json.dumps(cur_data, ensure_ascii=False, indent=2), encoding="utf-8")
                            tmp.replace(cfg_path)
                            applied = True
                    except Exception as exc:
                        snippet += f"\n# sync error: {exc}"

            results.append(
                {
                    "agent_id": aid,
                    "name": ag.get("name", aid),
                    "endpoint_url": endpoint_url,
                    "config_path": str(cfg_path),
                    "config_exists": cfg_path.exists() if str(cfg_path) else False,
                    "config_format": fmt,
                    "stdio_entry": stdio_entry,
                    "http_entry": http_entry,
                    "snippet": snippet,
                    "applied": applied,
                    "backup_path": backup_path,
                }
            )

        bundle_path = STATE_DIR / "mcp_sync_bundle.json"
        bundle = {"ok": True, "generated_at": _now_iso(), "agents": results}
        bundle_path.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
        return bundle


GATEWAY = AgentDispatchGateway()
