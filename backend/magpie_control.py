#!/usr/bin/env python3
"""Magpie 控制面：全设备中控台的唯一路由数据源。

取代旧的 CC Switch 控制面（直读 ~/.cc-switch/cc-switch.db 的 17 张表）。
本模块直接以 Magpie 为数据面：

- providers  ~/.config/magpie/providers.json（API key 型供应商，含各协议端点）
- accounts   ~/.config/magpie/logins.json（订阅账号，ChatGPT / Claude / Copilot…）
- usage      ~/.config/magpie/usage.jsonl（逐请求日志）
- settings   ~/.config/magpie/settings.json
- 绑定关系   `magpie ls`（每个 harness 当前指向的模型）

设计取舍：
- 对外函数签名与旧控制面保持一致，`db_path` 仅作兼容保留、不生效，
  这样 server.py 与测试的调用面不需要重写。
- Magpie 没有 provider 健康度表、没有 agent×provider 开关矩阵、没有可编辑定价，
  这些能力对应函数返回 ok=False 并带 reason，由前端显示为「Magpie 下不可用」，
  不做静默成功。
- 写操作一律走 magpie CLI，不直接改 providers.json，避免与 Magpie 自身的
  写锁（*.lock）冲突。
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import shutil
import ssl
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from history_ranges import history_window
import model_gateway_runtime as gateway_runtime_config
from skill_inventory import collect_installed_skills, merge_skill_catalog

HOME = pathlib.Path.home()
MAGPIE_DIR = gateway_runtime_config.data_directory()
PROVIDERS_FILE = MAGPIE_DIR / "providers.json"
LOGINS_FILE = MAGPIE_DIR / "logins.json"
USAGE_FILE = MAGPIE_DIR / "usage.jsonl"
SETTINGS_FILE = MAGPIE_DIR / "settings.json"
BACKUP_DIR = HOME / "Library/Application Support/DualMacAgents/magpie_cockpit_backups"

MAGPIE_BIN = (str(gateway_runtime_config.BINARY) if gateway_runtime_config.MANAGED
              else shutil.which("magpie") or str(HOME / ".local/bin/magpie"))
MAGPIE_PORT = gateway_runtime_config.PORT
MAGPIE_GATEWAY = gateway_runtime_config.BASE_URL
MAGPIE_ICON = "/assets/icons/magpie.png"

# Magpie 的 harness 名称 -> 中控台沿用至今的 app_type 键
AGENT_TO_APP = {
    "Claude Code": "claude",
    "Claude Desktop": "claude-desktop",
    "Codex": "codex",
    "DeepSeek Harness": "dsh",
    "Gemini CLI": "gemini",
    "Hermes Agent": "hermes",
    "WorkBuddy": "workbuddy",
    "CodeBuddy": "codebuddy",
    "OpenCode": "opencode",
    "Grok Build": "grokbuild",
    "Pi": "pi",
    "Cursor CLI": "cursor",
    "Antigravity CLI": "agy",
    "Orca": "orca",
}

APP_TYPES = ["claude", "claude-desktop", "codex", "dsh", "gemini", "hermes", "pi", "workbuddy"]

AGENT_COLUMNS = [
    ("enabled_claude", "Claude"),
    ("enabled_codex", "Codex"),
    ("enabled_gemini", "Gemini"),
    ("enabled_opencode", "OpenCode"),
    ("enabled_hermes", "Hermes"),
    ("enabled_workbuddy", "WorkBuddy"),
    ("enabled_dsh", "DSH"),
    ("enabled_grokbuild", "GrokBuild"),
    ("enabled_copilot", "Copilot"),
    ("enabled_kimi", "Kimi"),
    ("enabled_pi", "Pi"),
    ("enabled_mcode", "MCode"),
    ("enabled_agy", "AGY"),
    ("enabled_omp", "OMP"),
]

SECRET_KEY_RE = re.compile(
    r"(api[_-]?key|secret|token|password|passwd|auth|cookie|bearer|private[_-]?key|credential|session)",
    re.IGNORECASE,
)
SECRET_VAL_RE = re.compile(r"(sk-[A-Za-z0-9_\-]{12,}|gh[pousr]_[A-Za-z0-9]{16,}|Bearer\s+\S{12,})", re.IGNORECASE)

_CacheKey = tuple[pathlib.Path, str]
_CACHE: dict[_CacheKey, tuple[float, Any]] = {}
CACHE_TTL = 2.0


# --------------------------------------------------------------------------- 基础


_SWR_INFLIGHT: set[_CacheKey] = set()
_SWR_LOCK = threading.Lock()


def _cached(key: str, producer, ttl: float | None = None) -> Any:
    slot = (MAGPIE_DIR, key)
    now = time.time()
    limit = CACHE_TTL if ttl is None else ttl
    hit = _CACHE.get(slot)
    if hit and now - hit[0] < limit:
        return hit[1]
    val = producer()
    _CACHE[slot] = (now, val)
    return val


def _cached_swr(key: str, producer, fresh_ttl: float = 25.0, stale_ttl: float = 300.0) -> Any:
    slot = (MAGPIE_DIR, key)
    now = time.time()
    hit = _CACHE.get(slot)
    if hit:
        age = now - hit[0]
        if age < fresh_ttl:
            return hit[1]
        if age < stale_ttl:
            with _SWR_LOCK:
                if slot not in _SWR_INFLIGHT:
                    _SWR_INFLIGHT.add(slot)

                    def _bg() -> None:
                        try:
                            val = producer()
                            _CACHE[slot] = (time.time(), val)
                        except Exception:
                            pass
                        finally:
                            with _SWR_LOCK:
                                _SWR_INFLIGHT.discard(slot)

                    threading.Thread(target=_bg, name=f"magpie-swr-{key}", daemon=True).start()
            return hit[1]
    val = producer()
    _CACHE[slot] = (time.time(), val)
    return val


def gateway_runtime() -> dict[str, Any]:
    def read() -> dict[str, Any]:
        status = "unknown"
        try:
            result = subprocess.run(
                ["/usr/sbin/lsof", "-nP", f"-iTCP:{MAGPIE_PORT}", "-sTCP:LISTEN", "-Fpc"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2,
            )
            owners = {line[1:].casefold() for line in result.stdout.splitlines() if line.startswith("c")}
            if result.returncode == 0 and owners:
                if gateway_runtime_config.MANAGED:
                    pids = [line[1:] for line in result.stdout.splitlines() if line.startswith("p") and line[1:].isdigit()]
                    names = subprocess.run(["/bin/ps", "-p", ",".join(pids), "-o", "comm="], capture_output=True,
                                           text=True, timeout=2).stdout.splitlines() if pids else []
                    active = bool(names) and all(pathlib.Path(name.strip()).resolve() == gateway_runtime_config.BINARY
                                                 for name in names)
                else:
                    active = owners == {"magpie"}
                status = "online" if active else "port_occupied"
            elif result.returncode == 1 and not result.stdout and not result.stderr:
                status = "offline"
        except (OSError, subprocess.TimeoutExpired):
            pass
        name = "中控台模型网关" if gateway_runtime_config.MANAGED else "Magpie 网关"
        return {"id": "magpie", "name": name, "port": MAGPIE_PORT, "status": status,
                "online": status == "online", "status_text": {
                    "online": "在线", "port_occupied": "端口由其他程序监听", "offline": "离线", "unknown": "状态未知",
                }[status]}

    return _cached("gateway_runtime", read, 5)


def invalidate_cache(prefix: str = "") -> None:
    for k in list(_CACHE):
        if not k[1].startswith(prefix):
            continue
        _CACHE.pop(k, None)


def _run(args: list[str], timeout: float = 20.0) -> tuple[int, str, str]:
    try:
        p = subprocess.run(
            [MAGPIE_BIN, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=gateway_runtime_config.command_environment(),
        )
        return p.returncode, p.stdout or "", p.stderr or ""
    except FileNotFoundError:
        return 127, "", f"找不到 magpie 可执行文件（{MAGPIE_BIN}）"
    except subprocess.TimeoutExpired:
        return 124, "", f"magpie {args[0] if args else ''} 超时"


def _tls_context() -> ssl.SSLContext:
    """CA 来源优先系统/Homebrew 证书，其次 certifi。billing_ledger 的余额探测要用。"""
    for ca in ("/etc/ssl/cert.pem", "/opt/homebrew/etc/openssl@3/cert.pem"):
        if pathlib.Path(ca).is_file():
            return ssl.create_default_context(cafile=ca)
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def redact_obj(obj: Any) -> Any:
    """递归抹掉凭据/令牌字段，返回给 UI 前必须过一遍。"""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if SECRET_KEY_RE.search(str(k)):
                out[k] = "***configured***" if v else ""
            else:
                out[k] = redact_obj(v)
        return out
    if isinstance(obj, list):
        return [redact_obj(x) for x in obj]
    if isinstance(obj, str):
        return SECRET_VAL_RE.sub("***REDACTED***", obj)
    return obj


def mask_key(key: str) -> str:
    s = (key or "").strip()
    if not s:
        return ""
    return "…" + s[-4:] if len(s) >= 4 else "…"


# --------------------------------------------------------------------------- 读取


def _load_providers() -> list[dict]:
    def read() -> list[dict]:
        try:
            raw = json.loads(PROVIDERS_FILE.read_text(encoding="utf-8"))
        except Exception:
            return []
        items = raw.get("providers") if isinstance(raw, dict) else raw
        return [x for x in (items or []) if isinstance(x, dict)]

    return _cached("providers", read, 30)


def _load_logins() -> Any:
    def read() -> Any:
        try:
            return json.loads(LOGINS_FILE.read_text(encoding="utf-8"))
        except Exception:
            return []

    return _cached("logins", read, 60)


def _provider_models(pid: str) -> list[str]:
    """`magpie provider <id>` 的模型行形如 `  deepseek/deepseek-v4-pro  DeepSeek-V4-Pro`。"""
    code, out, _ = _run(["provider", pid], timeout=25)
    if code != 0:
        return []
    models: list[str] = []
    for line in out.splitlines():
        m = re.match(r"^\s{2,}(\S+/\S+)\s{2,}\S", line)
        if m:
            models.append(m.group(1).split("/", 1)[1])
    return list(dict.fromkeys(models))


def _subscription_providers() -> list[dict]:
    """把 logins.json 里的订阅账号转成 provider 行，让它们和 API 供应商同列展示。"""
    logins = _load_logins()
    items = logins if isinstance(logins, list) else []
    out: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        agent = str(item.get("agent") or "").strip()
        if not agent:
            continue
        user = str(item.get("user") or "").strip()
        plan = str(item.get("plan") or "").strip()
        label = {"codex": "ChatGPT", "claude": "Claude", "copilot": "GitHub Copilot"}.get(agent, agent.title())
        out.append(
            {
                "id": agent,
                "name": f"{label} · {user}" if user else label,
                "host": "",
                "models": _provider_models(agent),
                "chat": "",
                "responses": "",
                "anthropic": "",
                "gemini": "",
                "preset": agent,
                "subscription": True,
                "plan": plan,
                "user": user,
            }
        )
    return out


def _all_providers() -> list[dict]:
    """API key 供应商 + 订阅账号，去重后合并（订阅 id 与 agent 同名时以订阅为准）。"""

    def read() -> list[dict]:
        api = _load_providers()
        subs = _subscription_providers()
        by_id = {str(p.get("id")): p for p in api}
        for s in subs:
            existing = by_id.get(str(s["id"]))
            if existing:
                merged = {**existing, **{k: v for k, v in s.items() if v}}
                merged["models"] = list(dict.fromkeys((existing.get("models") or []) + (s.get("models") or [])))
                by_id[str(s["id"])] = merged
            else:
                by_id[str(s["id"])] = s
        return list(by_id.values())

    return _cached("all_providers", read, 20)


def _load_usage(limit: int | None = None) -> list[dict]:
    """逐请求日志，新到旧。"""

    def read() -> list[dict]:
        rows: list[dict] = []
        try:
            with USAGE_FILE.open(encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    if isinstance(obj, dict):
                        rows.append(obj)
        except Exception:
            return []
        return rows

    rows = _cached("usage", read)
    rows = sorted(rows, key=lambda r: str(r.get("t") or ""), reverse=True)
    return rows[:limit] if limit else rows


def _parse_ls() -> dict[str, dict]:
    """解析 `magpie ls`：harness 名 -> {model, app_type}。"""
    code, out, _ = _run(["ls"])
    result: dict[str, dict] = {}
    if code != 0:
        return result
    for line in out.splitlines():
        if not line.strip():
            continue
        # 去掉行尾配置文件路径
        body = re.sub(r"\s{2,}(~/\S+|/\S+)\s*$", "", line).strip()
        parts = [p for p in re.split(r"\s{2,}", body) if p]
        if not parts:
            continue
        name = parts[0].strip()
        app = AGENT_TO_APP.get(name)
        if not app:
            continue
        current = ""
        if len(parts) > 1:
            cand = parts[1].strip()
            cand = re.sub(r"^provider\b", "", cand).strip()
            current = re.split(r"\s*·\s*", cand)[0].strip()
            if current in ("—", "-"):
                current = ""
        result[app] = {
            "name": name,
            "model": current,
            "attached": bool(current) and not current.startswith("magpie aionui"),
        }
    return result


def _json_payload(out: str) -> Any:
    """magpie 有些子命令会在 JSON 前打印提示行，取第一个完整 JSON。"""
    out = out.strip()
    if not out:
        return None
    try:
        return json.loads(out)
    except Exception:
        pass
    for start in (out.find("["), out.find("{")):
        if start < 0:
            continue
        try:
            return json.loads(out[start:])
        except Exception:
            continue
    return None


def _quota() -> list[dict]:
    def read() -> list[dict]:
        code, out, _ = _run(["quota", "--json"], timeout=3)
        data = _json_payload(out) if code == 0 else None
        return data if isinstance(data, list) else []

    return _cached("quota", read, 45)


def _accounts() -> list[dict]:
    def read() -> list[dict]:
        code, out, _ = _run(["accounts", "--json"], timeout=6)
        data = _json_payload(out) if code == 0 else None
        return data if isinstance(data, list) else []

    return _cached("accounts", read, 60)


def _library() -> dict[str, list[dict]]:
    """解析 `magpie library`：instructions / MCP servers / skills。"""

    def read() -> dict[str, list[dict]]:
        code, out, _ = _run(["library"], timeout=25)
        if code != 0:
            return {"mcp": [], "skills": [], "instructions": []}
        mcp: list[dict] = []
        skills: list[dict] = []
        section = ""
        for line in out.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("MCP servers"):
                section = "mcp"
                continue
            if stripped.startswith("Skills"):
                section = "skills"
                continue
            if stripped.startswith("Instructions"):
                section = "instructions"
                continue
            if stripped.startswith("in your agents, not in the library:"):
                section = "mcp_agents"
                rest = stripped.split(":", 1)[1] if ":" in stripped else ""
                for m in re.finditer(r"([A-Za-z0-9_.\-]+)\s*\(([^)]*)\)", rest):
                    mcp.append(
                        {
                            "id": m.group(1),
                            "name": m.group(1),
                            "agents_raw": m.group(2),
                            "in_library": False,
                        }
                    )
                continue
            if stripped.startswith("kept in ") or stripped.startswith("added by the agent itself"):
                section = "skip"
                continue
            if section == "mcp_agents":
                for m in re.finditer(r"([A-Za-z0-9_.\-]+)\s*\(([^)]*)\)", stripped):
                    mcp.append(
                        {
                            "id": m.group(1),
                            "name": m.group(1),
                            "agents_raw": m.group(2),
                            "in_library": False,
                        }
                    )
            elif section == "mcp" and not stripped.startswith("none yet"):
                mcp.append({"id": stripped.split()[0], "name": stripped.split()[0], "in_library": True})
            elif section == "skills" and not stripped.startswith("none yet"):
                skills.append({"id": stripped.split()[0], "name": stripped.split()[0], "in_library": True})
        return {"mcp": mcp, "skills": skills, "instructions": []}

    return _cached("library", read, 60)


# --------------------------------------------------------------------------- 快照


def _provider_recipients(agent_rows: dict[str, dict], provs=None) -> dict[str, str]:
    """app_type -> 当前模型所属 provider id。"""
    out: dict[str, str] = {}
    provs = _all_providers() if provs is None else provs
    for app, info in agent_rows.items():
        cur = (info.get("model") or "").lower()
        if not cur:
            continue
        matched = ""
        for p in provs:
            names = [str(m).lower() for m in (p.get("models") or [])]
            if cur in names:
                matched = str(p.get("id") or "")
                break
        if not matched:
            # 订阅型 provider 的模型目录是动态拉取的，文件里可能为空：同名的认它
            for p in provs:
                if str(p.get("id")) == app:
                    matched = app
                    break
        if matched:
            out[app] = matched
    return out


def _expand_providers(provs=None, agent_rows=None, quotas=None) -> list[dict]:
    """Magpie 的 provider 是全局的；前端按 app_type 分栏，所以按 app_type 展开。"""
    provs = _all_providers() if provs is None else provs
    agent_rows = _parse_ls() if agent_rows is None else agent_rows
    current_of = _provider_recipients(agent_rows, provs)
    quota_by_id = {str(q.get("provider") or ""): q for q in (_quota() if quotas is None else quotas)}
    rows: list[dict] = []
    for app in APP_TYPES:
        for order, p in enumerate(provs):
            pid = str(p.get("id") or "")
            endpoints = {
                "chat": p.get("chat") or "",
                "responses": p.get("responses") or "",
                "anthropic": p.get("anthropic") or "",
                "gemini": p.get("gemini") or "",
            }
            api_format = ""
            if endpoints["anthropic"]:
                api_format = "anthropic"
            elif endpoints["responses"]:
                api_format = "responses"
            elif endpoints["gemini"]:
                api_format = "gemini"
            elif endpoints["chat"]:
                api_format = "openai"
            q = quota_by_id.get(pid) or {}
            health = None
            if q:
                health = {
                    "status": "error" if q.get("error") else "ok",
                    "error": q.get("error") or "",
                    "until": q.get("until") or "",
                    "windows": q.get("windows") or [],
                }
            models = [str(m) for m in (p.get("models") or [])]
            rows.append(
                {
                    "id": f"{pid}@{app}",
                    "app_type": app,
                    "name": str(p.get("name") or pid),
                    "website_url": str(p.get("website") or ""),
                    "category": "official" if p.get("preset") else "custom",
                    "sort_index": order,
                    "notes": "",
                    "icon": str(p.get("icon") or ""),
                    "icon_color": "",
                    "is_current": current_of.get(app) == pid,
                    "in_failover_queue": False,
                    "cost_multiplier": "1.0",
                    "limit_daily_usd": None,
                    "limit_monthly_usd": None,
                    "provider_type": "subscription" if pid == "codex" else None,
                    "base_host": str(p.get("host") or ""),
                    "model": (agent_rows.get(app) or {}).get("model", "") if current_of.get(app) == pid else "",
                    "has_api_key": bool(p.get("key")),
                    "config_preview": {k: v for k, v in endpoints.items() if v},
                    "api_format": api_format,
                    "stack_models": [],
                    "configured_models": models,
                    "default_model": models[0] if models else "",
                    "health": health,
                    "route_models": models,
                }
            )
    return rows


def _live_state(agent_rows: dict[str, dict]) -> dict:
    provs = _all_providers()
    stack = [str(p.get("id")) for p in provs if p.get("id")]
    apps: dict[str, dict] = {}
    for app in APP_TYPES:
        info = agent_rows.get(app) or {}
        attached = bool(info.get("model"))
        apps[app] = {
            "mode": "proxy",
            "effective_mode": "route",
            "attached": attached,
            "proxy_route": info.get("model", ""),
            "stack_enabled": True,
            "stack_members": stack,
            "source": "magpie",
        }
    return {"version": 2, "engine": "magpie", "gateway": MAGPIE_GATEWAY, "apps": apps}


def _proxy_configs() -> list[dict]:
    """Magpie 只有一个全局网关，没有 per-app 代理配置；按原结构给同一份。"""
    return [
        {
            "app_type": app,
            "proxy_enabled": True,
            "listen_address": "127.0.0.1",
            "listen_port": MAGPIE_PORT,
            "enable_logging": True,
            "enabled": True,
            "auto_failover_enabled": True,
            "max_retries": 2,
            "streaming_first_byte_timeout": 90,
            "streaming_idle_timeout": 180,
            "non_streaming_timeout": 600,
            "circuit_failure_threshold": 8,
            "circuit_success_threshold": 3,
            "circuit_timeout_seconds": 90,
            "engine": "magpie",
        }
        for app in ("claude", "codex", "gemini", "dsh")
    ]


def _daily_rollups(usage: list[dict]) -> list[dict]:
    buckets: dict[str, dict] = {}
    for r in usage:
        day = str(r.get("t") or "")[:10]
        if not day:
            continue
        b = buckets.setdefault(day, {"date": day, "requests": 0, "errors": 0, "input_tokens": 0, "output_tokens": 0})
        b["requests"] += 1
        if int(r.get("status") or 0) >= 400:
            b["errors"] += 1
        b["input_tokens"] += int(r.get("in") or 0)
        b["output_tokens"] += int(r.get("out") or 0)
    return [buckets[d] for d in sorted(buckets, reverse=True)]


def _cache_rate(cache_read: int, input_tokens: int) -> float | None:
    if cache_read < 0 or input_tokens < 0 or (cache_read == 0 and input_tokens == 0):
        return None
    # Some gateways include cached tokens in input; others report them separately.
    denominator = input_tokens if input_tokens >= cache_read else input_tokens + cache_read
    if denominator <= 0:
        return None
    rate = round(100.0 * cache_read / denominator, 1)
    return rate if 0 <= rate <= 100 else None


def _model_usage(usage: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in usage:
        model = str(r.get("model") or "").strip()
        if not model:
            continue
        b = out.setdefault(
            model,
            {"requests": 0, "errors": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "providers": set()},
        )
        b["requests"] += 1
        if int(r.get("status") or 0) >= 400:
            b["errors"] += 1
        b["input_tokens"] += int(r.get("in") or 0)
        b["output_tokens"] += int(r.get("out") or 0)
        b["cache_read_tokens"] += int(r.get("cache_read") or 0)
        if r.get("provider"):
            b["providers"].add(str(r["provider"]))
    for v in out.values():
        v["providers"] = ",".join(sorted(v["providers"]))
        v["new_input"] = v["input_tokens"]
        v["output"] = v["output_tokens"]
        v["cache_read"] = v["cache_read_tokens"]
        v["cache_creation_tokens"] = 0
        v["cache_hit_rate"] = _cache_rate(v["cache_read_tokens"], v["input_tokens"])
        v["cost_usd"] = None
        v["avg_ttft_s"] = None
        v["avg_speed_tps"] = None
    return out


def get_skills_snapshot() -> dict[str, Any]:
    library = _library()
    installed = _cached("installed_skills", lambda: collect_installed_skills(HOME), 60)
    return {"ok": True, "skills": merge_skill_catalog(installed, library["skills"]),
            "skill_inventory": {"host": "book", "installed": len(installed["rows"]), "sources": installed["sources"]},
            "skill_repos": []}


def _build_mcp_servers_from_lib(lib: dict[str, Any]) -> list[dict[str, Any]]:
    mcp_servers = []
    seen_mcp = set()
    raw_to_app = {
        "claude": "claude",
        "claude-desktop": "claude-desktop",
        "codex": "codex",
        "cursor": "cursor",
        "hermes": "hermes",
        "grok": "grokbuild",
        "workbuddy": "workbuddy",
        "codebuddy": "codebuddy",
        "gemini": "gemini",
        "opencode": "opencode",
        "pi": "pi",
        "copilot": "copilot",
        "mimocode": "mcode",
        "antigravity": "agy",
    }
    for m in lib.get("mcp") or []:
        if m["id"] in seen_mcp:
            continue
        seen_mcp.add(m["id"])
        agents = {col: False for col, _ in AGENT_COLUMNS}
        for raw in (m.get("agents_raw") or "").split(","):
            raw_app = raw_to_app.get(raw.strip().lower())
            agent_col = f"enabled_{raw_app}" if raw_app else ""
            if agent_col in agents:
                agents[agent_col] = True
        mcp_servers.append(
            {
                "id": m["id"],
                "name": m["name"],
                "description": "",
                "tags": "[]",
                "command_line": "",
                "config_preview": {},
                "agents": agents,
                "enabled_count": sum(1 for v in agents.values() if v),
                "in_library": m.get("in_library", False),
            }
        )
    return mcp_servers


def get_mcp_servers_snapshot() -> list[dict[str, Any]]:
    hit = _CACHE.get((MAGPIE_DIR, "full_snapshot"))
    if hit and time.time() - hit[0] < 120.0 and isinstance(hit[1], dict):
        return list(hit[1].get("mcp_servers") or [])
    return _cached_swr("mcp_servers_only", lambda: _build_mcp_servers_from_lib(_library()), fresh_ttl=30.0, stale_ttl=300.0)


def get_full_snapshot(*, db_path: pathlib.Path | None = None) -> dict[str, Any]:
    """产出与原快照同形的结构（19 个顶层键），数据全部来自 Magpie。"""
    if db_path is None:
        return _cached_swr("full_snapshot", _compute_full_snapshot, fresh_ttl=20.0, stale_ttl=300.0)
    return _compute_full_snapshot()


def _compute_full_snapshot() -> dict[str, Any]:
    with ThreadPoolExecutor(max_workers=5, thread_name_prefix="magpie-snapshot") as pool:
        pending_ls = pool.submit(_parse_ls)
        pending_providers = pool.submit(_all_providers)
        pending_quota = pool.submit(_quota)
        pending_usage = pool.submit(_load_usage)
        pending_library = pool.submit(_library)
    agent_rows = pending_ls.result()
    raw_providers = pending_providers.result()
    quotas = pending_quota.result()
    usage = pending_usage.result()
    lib = pending_library.result()
    providers = _expand_providers(raw_providers, agent_rows, quotas)

    app_set: list[str] = []
    for app in APP_TYPES:
        if app in agent_rows or providers:
            app_set.append(app)

    mcp_servers = []
    seen_mcp = set()
    raw_to_app = {
        "claude": "claude",
        "claude-desktop": "claude-desktop",
        "codex": "codex",
        "cursor": "cursor",
        "hermes": "hermes",
        "grok": "grokbuild",
        "workbuddy": "workbuddy",
        "codebuddy": "codebuddy",
        "gemini": "gemini",
        "opencode": "opencode",
        "pi": "pi",
        "copilot": "copilot",
        "mimocode": "mcode",
        "antigravity": "agy",
    }
    for m in lib["mcp"]:
        if m["id"] in seen_mcp:
            continue
        seen_mcp.add(m["id"])
        agents = {col: False for col, _ in AGENT_COLUMNS}
        for raw in (m.get("agents_raw") or "").split(","):
            raw_app = raw_to_app.get(raw.strip().lower())
            agent_col = f"enabled_{raw_app}" if raw_app else ""
            if agent_col in agents:
                agents[agent_col] = True
        mcp_servers.append(
            {
                "id": m["id"],
                "name": m["name"],
                "description": "",
                "tags": "[]",
                "command_line": "",
                "config_preview": {},
                "agents": agents,
                "enabled_count": sum(1 for v in agents.values() if v),
                "in_library": m.get("in_library", False),
            }
        )

    installed_skills = _cached("installed_skills", lambda: collect_installed_skills(HOME), 60)
    skills = merge_skill_catalog(installed_skills, lib["skills"])

    health_error = 0
    for p in providers:
        if p["health"] and p["health"].get("status") == "error":
            health_error += 1

    summary = {
        "providers_total": len(providers),
        "providers_current": sum(1 for p in providers if p["is_current"]),
        "providers_failover": sum(1 for p in providers if p["in_failover_queue"]),
        "providers_unhealthy": health_error,
        "mcp_total": len(mcp_servers),
        "skills_total": len(skills),
        "pricing_total": 0,
        "request_logs_total": len(usage),
        "today": dt.date.today().isoformat(),
        "engine": "magpie",
    }

    return {
        "ok": True,
        "db_path": str(MAGPIE_DIR),
        "db_size_mb": round(sum(f.stat().st_size for f in MAGPIE_DIR.glob("*") if f.is_file()) / 1048576, 2),
        "agent_columns": [{"col": code, "label": label} for code, label in AGENT_COLUMNS],
        "app_types": app_set,
        "summary": summary,
        "providers": providers,
        "proxy_configs": _proxy_configs(),
        "mcp_servers": mcp_servers,
        "skills": skills,
        "skill_inventory": {"host": "book", "installed": len(installed_skills["rows"]), "sources": installed_skills["sources"]},
        "skill_repos": [],
        "prompts": [],
        "model_pricing": [],
        "model_usage_30d": _model_usage(usage),
        "live_state": _live_state(agent_rows),
        "app_settings": {
            "visibleApps": {app: True for app in APP_TYPES},
            "enableLocalProxy": True,
            "enableStackMode": True,
            "enableFailoverToggle": True,
            "codexQuotaProtection": False,
            "skillSyncMethod": "magpie-library",
            "language": "zh",
            "engine": "magpie",
        },
        "claude_desktop_slots": {},
        "common_configs": {},
        "daily_rollups": _daily_rollups(usage),
        "engine": "magpie",
    }


def get_request_logs(
    *,
    limit: int = 80,
    app_type: str = "",
    model: str = "",
    errors_only: bool = False,
    db_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    from route_verification import public_log_fields

    rows = _load_usage()
    out = []
    known_apps = frozenset(AGENT_TO_APP.values())
    for r in rows:
        if not isinstance(r, dict):
            continue
        log = public_log_fields(r)
        if errors_only and log["outcome"] not in {"failed", "handoff"}:
            continue
        if model and log["routed_model"].lower() != model.lower():
            continue
        agent = str(r.get("agent") or "")
        app = AGENT_TO_APP.get(agent, agent if agent in known_apps else "other")
        if app_type and app != app_type:
            continue
        log["app_type"] = app
        for raw, key in (("in", "input_tokens"), ("out", "output_tokens"), ("cache_read", "cache_read_tokens"),
                         ("ms", "duration_ms")):
            val = r.get(raw)
            log[key] = val if type(val) is int and 0 <= val < 2**53 else 0
        out.append(log)
        if len(out) >= limit:
            break
    return {"ok": True, "logs": out, "total": len(rows), "engine": "magpie"}


def get_usage_analytics(
    *,
    period: str = "today",
    start: str = "",
    end: str = "",
    app_type: str = "",
    provider_id: str = "",
    model: str = "",
    status_filter: str = "",
    limit: int = 150,
    db_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    now = dt.datetime.now()
    try:
        window = history_window(period, start, end, now=now)
    except ValueError:
        return {"ok": False, "reason": "invalid_history_range"}
    pid = provider_id.split("@", 1)[0]

    by_model: dict[str, dict] = {}
    by_provider: dict[str, dict] = {}
    by_day: dict[str, dict] = {}
    by_slot: dict[str, dict] = {}
    total = dict(requests=0, errors=0, input_tokens=0, output_tokens=0, cache_read_tokens=0)
    series = [
        {"hour": h, "requests": 0, "errors": 0, "input_tokens": 0, "output_tokens": 0} for h in range(24)
    ]
    weekdays = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
    heat = [[{"requests": 0, "errors": 0} for _ in range(24)] for _ in range(7)]
    for r in _load_usage():
        try:
            ts = dt.datetime.fromisoformat(str(r.get("t") or "").replace("Z", "+00:00"))
            if ts.tzinfo is not None:
                ts = ts.astimezone().replace(tzinfo=None)
        except ValueError:
            continue
        if not window.start <= ts < window.stop:
            continue
        m = str(r.get("model") or "(unknown)")
        p = str(r.get("provider") or "(unknown)")
        agent = str(r.get("agent") or "")
        d = ts.date().isoformat()
        ok = int(r.get("status") or 0) < 400
        if (pid and p != pid or model and m.casefold() != model.casefold()
                or app_type and AGENT_TO_APP.get(agent, agent) != app_type
                or status_filter == "error" and ok or status_filter == "ok" and not ok):
            continue
        slot = ts.strftime("%Y-%m-%d %H:00") if window.bucket == "hour" else d[:7] if window.bucket == "month" else d
        for b in (total, *(bucket.setdefault(key, dict.fromkeys(total, 0)) for bucket, key in
                           ((by_model, m), (by_provider, p), (by_day, d), (by_slot, slot)))):
            b["requests"] += 1
            b["errors"] += 0 if ok else 1
            b["input_tokens"] += int(r.get("in") or 0)
            b["output_tokens"] += int(r.get("out") or 0)
            b["cache_read_tokens"] += int(r.get("cache_read") or 0)
        if ts.date() == now.date():
            s = series[ts.hour]
            s["requests"] += 1
            s["errors"] += 0 if ok else 1
            s["input_tokens"] += int(r.get("in") or 0)
            s["output_tokens"] += int(r.get("out") or 0)
        cell = heat[ts.weekday()][ts.hour]
        cell["requests"] += 1
        cell["errors"] += 0 if ok else 1

    heatmap = {
        "mode": "week_hourly",
        "rows": [
            {"day": i, "label": weekdays[i], "cells": heat[i]} for i in range(7)
        ],
    }

    return {
        "ok": True,
        "period": period,
        "range": window.metadata(),
        "timeline": [{"time": slot, **by_slot.get(slot, dict.fromkeys(total, 0))} for slot in window.keys()],
        "series": series,
        "heatmap_matrix": heatmap,
        "totals": {
            **total,
            "cost_usd": None,
            "total_cost_usd": None,
            "request_count": total["requests"],
            "cache_hit_rate": _cache_rate(total["cache_read_tokens"], total["input_tokens"]),
        },
        "summary": {
            "request_count": total["requests"],
            "total_cost_usd": None,
            "cache_hit_rate": _cache_rate(total["cache_read_tokens"], total["input_tokens"]),
        },
        "by_model": by_model,
        "by_provider": by_provider,
        "by_day": by_day,
        "engine": "magpie",
    }


# --------------------------------------------------------------------------- 写入


def _resolve_agent(app_type: str) -> str:
    for name, app in AGENT_TO_APP.items():
        if app == app_type:
            return name
    return app_type


def _agent_cli_key(app_type: str) -> str:
    """magpie CLI 里 harness 的短名。"""
    return {
        "claude": "claude",
        "claude-desktop": "claude",
        "codex": "codex",
        "gemini": "gemini",
        "dsh": "dsh",
        "hermes": "hermes",
        "workbuddy": "workbuddy",
        "codebuddy": "codebuddy",
        "opencode": "opencode",
        "pi": "pi",
        "cursor": "cursor",
        "grokbuild": "grok",
    }.get(app_type, app_type)


def _find_provider(provider_id: str) -> dict | None:
    pid = (provider_id or "").split("@")[0]
    for p in _all_providers():
        if str(p.get("id")) == pid:
            return p
    return None


def _backup_state(tag: str) -> pathlib.Path | None:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    if not PROVIDERS_FILE.exists():
        return None
    dst = BACKUP_DIR / f"providers-{tag}-{dt.datetime.now():%Y%m%d-%H%M%S}.json"
    try:
        dst.write_bytes(PROVIDERS_FILE.read_bytes())
        return dst
    except Exception:
        return None


def switch_provider(app_type: str, provider_id: str, *, db_path: pathlib.Path | None = None) -> dict[str, Any]:
    p = _find_provider(provider_id)
    if not p:
        return {"ok": False, "message": f"Magpie 中没有供应商 {provider_id}"}
    models = [str(m) for m in (p.get("models") or [])]
    if not models:
        return {"ok": False, "message": f"{p.get('name')} 没有已配置模型，先 `magpie sync`"}
    target = f"{p.get('id')}/{models[0]}"
    _backup_state("before-switch")
    code, out, err = _run([_agent_cli_key(app_type), target])
    invalidate_cache()
    if code != 0:
        return {"ok": False, "message": (err or out).strip() or f"切换失败（{code}）"}
    return {"ok": True, "message": f"{_resolve_agent(app_type)} 已指向 {target}", "target": target, "engine": "magpie"}


def update_provider_settings(
    app_type: str,
    provider_id: str,
    *,
    in_failover_queue: bool | None = None,
    cost_multiplier: float | None = None,
    limit_daily_usd: float | None = None,
    limit_monthly_usd: float | None = None,
    db_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    return {
        "ok": False,
        "reason": "unsupported_by_magpie",
        "message": "Magpie 没有供应商级属性（故障队列、成本倍率、日/月额度上限）；请用「路由组」代替",
    }


def update_proxy_config(app_type: str, updates: dict[str, Any], *, db_path: pathlib.Path | None = None) -> dict[str, Any]:
    applied: dict[str, Any] = {}
    for key, val in (updates or {}).items():
        code, out, err = _run(["settings", "set", key, str(val)])
        if code == 0:
            applied[key] = val
        else:
            return {"ok": False, "message": (err or out).strip() or f"设置 {key} 失败", "applied": applied}
    invalidate_cache("settings")
    return {
        "ok": True,
        "message": "已写入 Magpie 全局设置（Magpie 的网关是全局的，不分 app）",
        "applied": applied,
        "engine": "magpie",
    }


def toggle_matrix_cell(
    table: str,
    item_id: str,
    agent_col: str,
    enabled: bool,
    *,
    db_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    if table != "providers":
        return {"ok": False, "reason": "unsupported_by_magpie", "message": "Magpie 没有 MCP/Skill 的 agent 开关矩阵"}
    app = agent_col.replace("enabled_", "")
    if not enabled:
        return {
            "ok": False,
            "reason": "unsupported_by_magpie",
            "message": "Magpie 不支持「取消某个 agent 对该供应商的授权」，只能把 agent 切到别的模型",
        }
    return switch_provider(app, item_id)


def probe_provider_endpoint(app_type: str, provider_id: str, *, db_path: pathlib.Path | None = None) -> dict[str, Any]:
    p = _find_provider(provider_id)
    if not p:
        return {"ok": False, "message": f"Magpie 中没有供应商 {provider_id}"}
    pid = str(p.get("id"))
    code, out, err = _run(["provider", "test", pid], timeout=60)
    invalidate_cache("quota")
    text = (out or err).strip()
    return {
        "ok": code == 0,
        "provider": pid,
        "message": text[-400:] if text else ("通过" if code == 0 else f"失败（{code}）"),
        "engine": "magpie",
    }


def create_provider(
    app_type: str,
    provider_id: str,
    name: str,
    base_url: str,
    default_model: str = "",
    notes: str = "",
    *,
    db_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    ident = re.sub(r"[^a-zA-Z0-9._-]+", "-", (provider_id or name or "provider")).strip("-").lower() or "provider"
    args = ["provider", "add", name or ident, f"id={ident}", f"url={base_url}"]
    if default_model:
        args.append(f"models={default_model}")
    _backup_state("before-create")
    code, out, err = _run(args)
    invalidate_cache()
    if code != 0:
        return {"ok": False, "message": (err or out).strip() or f"创建失败（{code}）"}
    return {"ok": True, "message": f"已在 Magpie 创建 {name or ident}", "id": ident, "engine": "magpie"}


def clone_provider(
    app_type: str, source_id: str, new_id: str, new_name: str, *, db_path: pathlib.Path | None = None
) -> dict[str, Any]:
    src = _find_provider(source_id)
    if src is None:
        return {"ok": False, "message": f"Magpie 中没有供应商 {source_id}"}
    ident = re.sub(r"[^a-zA-Z0-9._-]+", "-", (new_id or new_name)).strip("-").lower()
    args = ["provider", "add", new_name or ident, f"id={ident}"]
    raw_endpoints = src.get("endpoints")
    ep: dict[str, Any] = raw_endpoints if isinstance(raw_endpoints, dict) else {}
    primary = src.get("chat") or src.get("anthropic") or src.get("responses") or ep.get("chat")
    if not primary:
        return {"ok": False, "message": "源供应商没有可用端点"}
    args.append(f"url={primary}")
    code, out, err = _run(args)
    invalidate_cache()
    if code != 0:
        return {"ok": False, "message": (err or out).strip() or f"克隆失败（{code}）"}
    return {
        "ok": True,
        "message": f"已克隆为 {new_name or ident}（Magpie 的 key 需要单独 `magpie provider key {ident} <key>` 补上）",
        "id": ident,
        "engine": "magpie",
    }


def delete_provider(app_type: str, provider_id: str, *, db_path: pathlib.Path | None = None) -> dict[str, Any]:
    pid = (provider_id or "").split("@")[0]
    p = _find_provider(pid)
    if not p:
        return {"ok": False, "message": f"Magpie 中没有供应商 {pid}"}
    if p.get("subscription"):
        return {
            "ok": False,
            "reason": "subscription_provider",
            "message": f"{p.get('name')} 是订阅账号，由 Magpie 的登录态管理，请在账号页退出登录",
        }
    _backup_state("before-delete")
    code, out, err = _run(["provider", "rm", pid])
    invalidate_cache()
    if code != 0:
        return {"ok": False, "message": (err or out).strip() or f"删除失败（{code}）"}
    return {"ok": True, "message": f"已从 Magpie 删除 {pid}", "engine": "magpie"}


def update_model_pricing(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return {
        "ok": False,
        "reason": "unsupported_by_magpie",
        "message": "Magpie 的定价内置在二进制里，不提供按型号编辑",
    }


def delete_model_pricing(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return {"ok": False, "reason": "unsupported_by_magpie", "message": "Magpie 不提供定价删除"}


def set_app_mode(
    app_type: str,
    effective_mode: str,
    *,
    proxy_route: str | None = None,
    stack_members: list[str] | None = None,
    db_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    valid_modes = {"direct", "off", "proxy", "route", "stack", "aggregate", "relay"}
    if effective_mode not in valid_modes:
        return {"ok": False, "reason": "invalid_mode", "message": f"未知路由模式：{effective_mode}"}
    if effective_mode in ("direct", "off"):
        code, out, err = _run([_agent_cli_key(app_type), "default"])
        invalidate_cache()
        if code != 0:
            return {"ok": False, "message": (err or out).strip()}
        return {"ok": True, "message": f"{_resolve_agent(app_type)} 已退出 Magpie，回到原生配置", "engine": "magpie"}
    return {
        "ok": True,
        "message": "Magpie 下所有 agent 默认走网关；聚合由 providers 的 fallback 链表达，不再有独立三态",
        "engine": "magpie",
        "mode": "proxy",
    }


def reset_provider_health(*args: Any, **kwargs: Any) -> dict[str, Any]:
    invalidate_cache("quota")
    _run(["quota"], timeout=45)
    return {"ok": True, "message": "已触发 Magpie 重新读取各账号额度", "engine": "magpie"}


def upsert_mcp_server(
    server_id: str,
    name: str,
    description: str,
    server_type: str,
    command: str,
    args: list[str],
    url: str,
    enabled_agents: dict[str, bool] | None = None,
    *,
    db_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    return {
        "ok": False,
        "reason": "unsupported_by_magpie",
        "message": f"Magpie 的 MCP 走 `magpie library mcp`（库级)，不支持中控台按 agent 逐项写入：{server_id}",
    }


def delete_mcp_server(server_id: str, *, db_path: pathlib.Path | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "reason": "unsupported_by_magpie",
        "message": "Magpie 不提供从库中删除 MCP 的 CLI；请在客户端自身配置里移除",
    }


def toggle_skill_repo(owner: str, name: str, enabled: bool, *, db_path: pathlib.Path | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "reason": "unsupported_by_magpie",
        "message": "Magpie 没有 skill 仓库（repo）概念，只有 `magpie library skill`",
    }


def update_claude_desktop_slot(slot_model: str, target_model: str) -> dict[str, Any]:
    return {
        "ok": False,
        "reason": "unsupported_by_magpie",
        "message": "Magpie 通过 provider 映射 Claude Desktop，没有模型槽位概念",
    }


def delete_prompt(prompt_id: str, app_type: str = "", *, db_path: pathlib.Path | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "reason": "unsupported_by_magpie",
        "message": "Magpie 的 instructions 是单文件，用 `magpie library instructions set <file>` 覆盖",
    }


def add_harness(
    app_id: str,
    display_name: str,
    protocol: str = "openai",
    default_base_url: str = "http://127.0.0.1:3425/v1",
    default_model: str = "",
    config_path: str = "",
    *,
    db_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    code, out, err = _run(["agents"])
    known = (out or "").lower()
    if app_id.lower() in known or display_name.lower() in known:
        return {"ok": True, "message": f"{display_name} 已由 Magpie 原生支持，无需新增", "engine": "magpie"}
    return {
        "ok": False,
        "reason": "unsupported_by_magpie",
        "message": f"Magpie 只接管它内置认识的 harness；{display_name} 不在支持列表，需用 `magpie agent config` 手动生成配置",
    }


def upsert_prompt(
    prompt_id: str, app_type: str, name: str, content: str, enabled: bool = True, *, db_path: pathlib.Path | None = None
) -> dict[str, Any]:
    target = MAGPIE_DIR / "library" / "instructions.md"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content or "", encoding="utf-8")
    except Exception as exc:
        return {"ok": False, "message": f"写入失败：{exc}"}
    code, out, err = _run(["library", "instructions", "set", str(target)])
    invalidate_cache("library")
    if code != 0:
        return {"ok": False, "message": (err or out).strip() or "Magpie 未接受该 instructions"}
    return {"ok": True, "message": "已写入 Magpie library instructions（对所有 agent 生效）", "engine": "magpie"}


def probe_all_providers(app_type: str = "", *, db_path: pathlib.Path | None = None) -> dict[str, Any]:
    invalidate_cache("quota")
    code, out, err = _run(["quota", "--json"], timeout=90)
    data = _json_payload(out) if code == 0 else None
    rows = data if isinstance(data, list) else []
    ok = sum(0 if r.get("error") else 1 for r in rows)
    return {
        "ok": True,
        "results": rows,
        "ok_count": ok,
        "error_count": len(rows) - ok,
        "message": f"Magpie 读取 {len(rows)} 个账号/供应商额度",
        "engine": "magpie",
    }


# 供 server.py 兼容调用
DEFAULT_DB = PROVIDERS_FILE
