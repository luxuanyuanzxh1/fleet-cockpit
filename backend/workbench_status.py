"""Read-only runtime records for the fleet workbench page."""

from __future__ import annotations

import json
import math
import pathlib
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass

from mini_transport import MINI
from model_gateway_runtime import PORT as LOCAL_GATEWAY_PORT


LOG_FILE = pathlib.Path.home() / "Library/Application Support/DualMacAgents/workbench-runtime.log"
SAMPLE_INTERVAL = 900

GROUPS = (
    ("assistant", "助手与工具", "panels-top-left"),
    ("sync", "双机协作", "arrow-left-right"),
    ("research", "量化研究与行情", "chart-candlestick"),
    ("content", "自动化与内容", "workflow"),
    ("system", "模型与系统服务", "network"),
)

@dataclass(frozen=True)
class Service:
    id: str
    group: str
    name: str
    host: str
    summary: str
    tab: str
    port: int | None = None
    label: str | None = None
    mode: str = "resident"


SERVICES = (
    Service("cockpit", "assistant", "全设备中控台", "book", "双机设备、网络与自动化的管理入口", "overview", port=20002),
    Service("orra", "assistant", "Orra 眼镜助手", "book", "眼镜与本机助手的连接服务", "projects", port=20004, mode="on-demand"),
    Service("kaoyan-mobile", "assistant", "考研工作台 · 手机连接", "book", "手机端与本机工作台连接", "projects", port=20005, mode="on-demand"),
    Service("mude", "assistant", "mu 本地裁判 mude", "book", "本地模型裁决服务", "projects", port=21004, mode="on-demand"),
    Service("hermes-studio", "assistant", "Hermes 管理界面", "book", "管理本机 Hermes 会话与配置", "agents", port=8748),
    Service("hermes-mini", "assistant", "Hermes 常驻服务", "mini", "接收消息、调度任务与汇报", "agents", label="ai.hermes.gateway"),
    Service("evolve-book", "sync", "共享经验同步", "book", "按计划检查雷雳连接后同步", "automations", label="local.dual-mac-evolve-sync", mode="scheduled"),
    Service("evolve-mini", "sync", "共享经验同步", "mini", "检查同步任务的加载和退出状态", "automations", label="local.dual-mac-evolve-sync", mode="scheduled"),
    Service("xiaodou-bridge", "sync", "小豆协作桥", "mini", "EasyTier 消息桥接进程", "agents", label="local.hermes.xiaodou-a2a-bridge"),
    Service("quant-bridge", "research", "QUANTAI 客户端桥接", "book", "本机桌面客户端入口", "projects", port=21000, label="org.example.ruipan.v2-bridge"),
    Service("quant-tunnel", "research", "量化工作台隧道", "book", "本机到 Mini 数据服务的转发", "projects", port=8789, label="org.example.ruipan.workbench-tunnel"),
    Service("quant-data", "research", "量化研究数据服务", "mini", "工作台主服务，只检查运行状态", "projects", port=8789, label="org.example.ruipan.workbench"),
    Service("ticker", "research", "睿盘实时行情", "mini", "实时行情服务入口", "projects", port=8794),
    Service("stockdb", "research", "StockDB 行情源", "mini", "历史行情只读服务", "projects", port=17989, label="local.dual-mac-stockdb-reader"),
    Service("task-intake-book", "content", "任务收集", "book", "检查本机任务收集进程", "automations", label="local.hermes.task-intake", mode="scheduled"),
    Service("task-intake-mini", "content", "任务收集", "mini", "检查后台任务收集进程", "automations", label="local.hermes.task-intake", mode="scheduled"),
    Service("auth-watchdog", "content", "登录状态巡检", "mini", "仅检查任务退出状态", "automations", label="local.hermes.auth-watchdog", mode="scheduled"),
    Service("content-harvester", "content", "跨平台内容采集", "mini", "采集任务的计划与执行状态", "automations", label="local.hermes.content-harvester", mode="scheduled"),
    Service("feishu-watchdog", "content", "飞书长连接巡检", "mini", "后台连接检查任务", "automations", label="local.hermes.feishu-ws-watchdog", mode="scheduled"),
    Service("weflow-book", "content", "WeFlow 网页控制台", "book", "微信数据查看与自动化管理入口", "automations", port=20001),
    Service("weflow-mini", "content", "WeFlow 同步服务", "mini", "采集并向其他入口提供微信数据", "automations", port=21000),
    Service("bilinote", "content", "BiliNote 转写入口", "mini", "视频转写与笔记归档", "automations", port=3200, mode="on-demand"),
    Service("bilinote-sync", "content", "BiliNote 归档任务", "mini", "按计划同步来源和转写归档", "automations", label="local.dual-mac-bilinote-sync", mode="scheduled"),
    Service("quota-guard", "system", "GPT 额度保护", "book", "Codex 本机额度守护与转发", "gw-usage", port=21005, label="local.codex-gpt-quota-guard"),
    Service("magpie", "system", "Magpie 本机网关", "book", "检查本机网关监听", "gw-providers", port=LOCAL_GATEWAY_PORT),
    Service("magpie-mini", "system", "Mini 模型网关", "mini", "检查远端网关监听", "gw-providers", port=3425),
    Service("fleet-gateway", "system", "中控台模型转发", "book", "处理 Codex 等客户端的模型请求", "gw-logs", port=21003),
    Service("gemini-book", "system", "Gemini 上传中继", "book", "转发 MacBook 的反代 Gemini 请求", "gw-logs", port=21002),
    Service("gemini-mini", "system", "Gemini 上传中继", "mini", "转发 Mac mini 的反代 Gemini 请求", "gw-logs", port=21002),
    Service("mini-probe", "sync", "Mac mini 遥测探针", "mini", "提供远程设备状态和运行数据", "fleet", port=21001),
    Service("agent-bridge", "sync", "双机智能体通信", "book", "连接两台 Mac 的 Agent 派单入口", "agents", port=15722),
    Service("cli-proxy-book", "system", "CLIProxyAPI 网关", "book", "本机命令行模型代理", "gw-providers", port=8317),
    Service("cli-proxy-mini", "system", "CLIProxyAPI 网关", "mini", "Mac mini 的命令行模型代理", "gw-providers", port=8317),
)

# The same batch runs on both Macs and captures no process arguments or environment.
SAMPLE_COMMAND = """export LC_ALL=C
printf '%s\\n' '===launchd==='
/bin/launchctl list || exit 1
/bin/launchctl print-disabled "gui/$(/usr/bin/id -u)" 2>/dev/null | /usr/bin/awk '$2 == "=>" && $3 == "disabled" { print $1, "=>", "disabled" }'
printf '%s\\n' '===listeners==='
/usr/sbin/lsof -anP -iTCP -sTCP:LISTEN -Fpcn || [ "$?" -eq 1 ] || exit 1
printf '%s\\n' '===processes==='
/bin/ps -ax -o pid= -o ppid= -o etime= || exit 1
printf '%s\\n' '===clock==='
/bin/date +%s
"""


def elapsed_seconds(value: str) -> int | None:
    match = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d{2})", value)
    if not match:
        return None
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    if minutes >= 60 or seconds >= 60:
        return None
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def parse_sample(output: str) -> tuple[int, dict, dict, dict]:
    parts = re.split(r"^===(launchd|listeners|processes|clock)===$\n", output, flags=re.MULTILINE)
    if len(parts) != 9 or parts[1::2] != ["launchd", "listeners", "processes", "clock"]:
        raise ValueError("incomplete runtime sample")
    launchd_text, listener_text, processes_text, clock_text = parts[2::2]
    clock = int(clock_text.strip())
    if not launchd_text.startswith("PID\tStatus\tLabel") or not processes_text.strip() or clock <= 0:
        raise ValueError("invalid runtime sample")

    launchd: dict[str, tuple[int | None, int | None]] = {}
    for line in launchd_text.splitlines()[1:]:
        cells = line.split()
        if len(cells) == 3 and cells[1].lstrip("-").isdigit():
            launchd[cells[2]] = (int(cells[0]) if cells[0].isdigit() else None, int(cells[1]))

    for label in re.findall(r'^"([\w.-]+)" => disabled$', launchd_text, re.MULTILINE):
        launchd.setdefault(label, (None, None))

    ages, parents = {}, {}
    for line in processes_text.splitlines():
        cells = line.split()
        if len(cells) not in (2, 3) or not cells[0].isdigit():
            continue
        age = elapsed_seconds(cells[-1])
        if age is not None:
            proc = int(cells[0])
            ages[proc] = age
            if len(cells) == 3 and cells[1].isdigit():
                parents[proc] = int(cells[1])

    ports: dict[int, dict[int, tuple]] = {}
    pid = None
    name = ""
    for line in listener_text.splitlines():
        if line.startswith("p"):
            pid = int(line[1:]) if line[1:].isdigit() else None
            name = ""
        elif line.startswith("c"):
            name = line[1:]
        elif line.startswith("n") and pid:
            address, _, port = line[1:].rpartition(":")
            if port.isdigit():
                ports.setdefault(int(port), {})[pid] = (parents.get(pid), name, address)
    if not ages:
        raise ValueError("missing process run times")
    return clock, launchd, ports, ages


def build_service_row(service: Service, sample: tuple[int, dict, dict, dict] | None,
                      checked_at: int, link: str) -> dict:
    row = {
        "id": service.id, "group": service.group, "name": service.name, "host": service.host,
        "summary": service.summary, "tab": service.tab, "mode": service.mode, "port": service.port,
        "checked_at": checked_at, "link": link, "pid": None, "started_at": None,
        "uptime_seconds": None, "last_exit": None,
    }
    if sample is None:
        return {**row, "status": "unknown", "detail": "本轮未读取到设备上的运行数据"}

    clock, launchd, ports, ages = sample
    if service.port is not None and not ports:
        return {**row, "status": "unknown", "detail": "未读取到该设备的监听清单"}
    if service.label and not launchd:
        return {**row, "status": "unknown", "detail": "未读取到该设备的任务清单"}
    job = launchd.get(service.label)
    job_pid, exit_code = job if job is not None else (None, None)
    row["last_exit"] = exit_code
    listeners = ports.get(service.port, {})
    if service.port is not None and listeners:
        current = job_pid if job_pid in listeners else next(iter(listeners)) if len(listeners) == 1 else None
        detail = "端口正在监听" if len(listeners) == 1 else "检测到多个监听进程"
        if service.label and job_pid not in listeners:
            # launchd owns the snapshot wrapper. Only its directly spawned, loopback-only reader counts.
            if (service.id == "stockdb" and service.label == "local.dual-mac-stockdb-reader"
                    and job_pid in ages and current in ages and ages[current] <= ages[job_pid]
                    and isinstance(listeners, dict)
                    and listeners.get(current) == (job_pid, "stockdb-server", "127.0.0.1")):
                detail = "已核对只读服务和监听进程"
            else:
                return {**row, "status": "unknown", "detail": "端口有监听，进程与登记服务未匹配"}
    elif service.port is None and job_pid is not None and job_pid not in ages:
        return {**row, "status": "unknown", "detail": "采样期间进程发生变化，等待复核"}
    elif service.port is None and job_pid in ages:
        current = job_pid
        detail = "定时任务在采样时正在执行" if service.mode == "scheduled" else "常驻进程正在运行"
    else:
        if service.mode == "scheduled" and job == (None, None):
            return {**row, "status": "disabled", "detail": "系统已停用此定时任务，当前设备不会自动执行"}
        if service.mode == "scheduled" and job is not None:
            if exit_code:
                return {**row, "status": "abnormal", "detail": f"上次执行退出码 {exit_code}"}
            return {**row, "status": "scheduled", "detail": "等待下一次计划触发"}
        if service.mode == "on-demand":
            return {**row, "status": "idle", "detail": "按需运行，当前未启动"}
        detail = "该常驻服务未监听" if service.port is not None else "未发现已启动进程"
        if service.mode == "scheduled":
            detail = "未加载定时任务"
        return {**row, "status": "abnormal", "detail": detail}

    age = ages.get(current)
    return {
        **row, "status": "running", "detail": detail, "pid": current,
        "started_at": clock - age if age is not None else None, "uptime_seconds": age,
    }


def _number(value: object) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or abs(value) >= 1e12:
        return None
    return value if math.isfinite(value) else None


def quota_sample(now: int, source: pathlib.Path | None = None) -> dict | None:
    """Only retain numeric windows and guard flags in the local, single-sample file."""
    path = source or (pathlib.Path.home() / ".codex/quota-guard-state.json")
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 262144:
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("windows"), dict):
        return None
    updated = _number(raw.get("updated_at"))
    if updated is None or not -30 <= now - updated <= 180:
        return None
    if not all(isinstance(raw.get(key), bool) for key in ("enabled", "tripped")):
        return None
    windows = {}
    for key in ("five_hour", "weekly"):
        item = raw["windows"].get(key)
        if not isinstance(item, dict):
            continue
        pct, observed, reset = (_number(item.get(k)) for k in ("remaining_percent", "observed_at", "resets_at"))
        if pct is None or observed is None or reset is None:
            continue
        if 0 <= pct <= 100 and -30 <= now - observed <= 1800 and now < reset <= now + 8 * 86400:
            windows[key] = {"remaining_percent": pct, "observed_at": observed, "resets_at": reset}
    return {"updated_at": updated, "enabled": raw["enabled"], "tripped": raw["tripped"], "windows": windows}


def collect_runtime() -> dict:
    local = {}
    for host in ("book", "mini"):
        link = "local" if host == "book" else ""
        try:
            if host == "book":
                output = subprocess.run(
                    ["/bin/sh", "-c", SAMPLE_COMMAND], capture_output=True,
                    timeout=6, text=True, check=True,
                ).stdout
            else:
                output, link = MINI.read_command(SAMPLE_COMMAND, timeout=8)
            parsed = parse_sample(output)
        except (OSError, ValueError, subprocess.SubprocessError):
            parsed = None
        local[host] = (parsed, int(time.time()), link)
    items = [build_service_row(service, *local[service.host]) for service in SERVICES]
    pair = [row for row in items if row["id"] in ("task-intake-book", "task-intake-mini")]
    both_disabled = len(pair) == 2 and all(r["status"] == "disabled" for r in pair)
    for row in pair:
        if row["status"] != "disabled":
            continue
        peer = next((other for other in pair if other["host"] != row["host"]), None)
        if peer and peer["status"] in {"scheduled", "running"}:
            peer_name = "Mac mini" if peer["host"] == "mini" else "MacBook"
            row["detail"] += f"。{peer_name} 正在执行或等待下次计划"
        elif both_disabled:
            row.update(status="abnormal", detail="两台设备均已停用任务收集")
    return {
        "version": 1,
        "sample_interval_seconds": SAMPLE_INTERVAL,
        "checked_at": local["book"][1],
        "groups": [{"id": key, "label": label, "icon": icon} for key, label, icon in GROUPS],
        "items": items,
    }


def _validate_runtime(snapshot: dict) -> None:
    """Reject a broken catalogue before replacing the single visible sample."""
    groups = {group["id"] for group in snapshot["groups"] if group.get("label")}
    rows = snapshot["items"]
    ids = {row["id"] for row in rows if row.get("id")}
    if (not groups or len(groups) != len(snapshot["groups"]) or
            not ids or len(ids) != len(rows) or ids != {s.id for s in SERVICES}):
        raise ValueError("incomplete or duplicate service catalogue")
    for row in rows:
        if (row.get("host") not in {"book", "mini"} or row.get("group") not in groups
                or not row.get("name") or row.get("status") not in {"running", "idle", "scheduled", "disabled", "abnormal", "unknown"}
                or (_number(row.get("checked_at")) or 0) <= 0):
            raise ValueError("invalid service sample")


def write_runtime_snapshot() -> dict:
    snapshot = collect_runtime()
    _validate_runtime(snapshot)
    snapshot["quota_guard"] = quota_sample(int(time.time()))
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=LOG_FILE.parent,
                                     prefix=".workbench-runtime.", delete=False) as output:
        pending = pathlib.Path(output.name)
        try:
            json.dump(snapshot, output, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            output.write("\n")
            output.flush()
            pending.replace(LOG_FILE)
        finally:
            pending.unlink(missing_ok=True)
    return snapshot


if __name__ == "__main__":
    result = write_runtime_snapshot()
    print(f'工作台状态已采集，共 {len(result["items"])} 项')
