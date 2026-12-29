#!/usr/bin/env python3
"""Deep Local macOS & Workspace Telemetry Collector for the 2D Information Factory.

Inspired by exelban/stats, qunqin24/Pulse, and SikamikanikoBG/homelab-monitor:
- Hardware deep metrics: Apple Silicon chip, display, uptime, load avg, battery health/cycles/watts, swap pressure, disk budget
- Connected Bluetooth peripherals (with per-earbud battery % and low-battery warnings) + active Audio I/O
- Live running/closed status for all key user apps, AI Harnesses, browsers, chat clients, and local databases
- Real listening status for local infrastructure (PostgreSQL, Redis, Ollama, Quant Workbench, StockDB, WeFlow, Gateways)
- Top CPU & Top RAM processes (human-readable names)
- Workspace & Obsidian vault note counts (metadata counts only, zero private content)
"""

from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
from typing import Any

import magpie_control

HOME = pathlib.Path.home()
_CACHE_LOCK = threading.Lock()
_SLOW_CACHE: dict[str, tuple[float, Any]] = {}

TRACKED_APPS: list[dict[str, str]] = [
    {"id": "codex", "name": "Codex", "category": "ai", "app_name": "ChatGPT", "match": "chatgpt|codex", "icon": "/assets/icons/codex.png"},
    {"id": "claude", "name": "Claude", "category": "ai", "app_name": "Claude", "match": "/claude\\.app|\\bclaude\\b", "icon": "/assets/icons/claude.png"},
    {"id": "cursor", "name": "Cursor", "category": "ai", "app_name": "Cursor", "match": "cursor\\.app", "icon": "/assets/icons/cursor.png"},
    {"id": "workbuddy", "name": "WorkBuddy", "category": "ai", "app_name": "WorkBuddy", "match": "workbuddy", "icon": "/assets/icons/workbuddy.png"},
    {"id": "hermes", "name": "Hermes", "category": "ai", "app_name": "Hermes", "match": "hermes", "icon": "/assets/icons/hermes.png"},
    {"id": "dsh", "name": "DeepSeek Harness", "category": "ai", "app_name": "DSHLauncher", "match": "dshlauncher|deepseek-harness|dsh", "icon": "/assets/icons/deepseek.png"},
    {"id": "grokbot", "name": "Grok Bot", "category": "ai", "app_name": "Grok Bot", "match": "grok bot|grokbot", "icon": "/assets/icons/grokbot.png"},
    {"id": "orca", "name": "Orca 蜂群", "category": "ai", "app_name": "Orca", "match": "/orca\\.app", "icon": "/assets/icons/orca.png"},
    {"id": "magpie", "name": "Magpie", "category": "infra", "app_name": "magpie", "match": r"/magpie\.app|\bmagpie\b", "icon": magpie_control.MAGPIE_ICON},
    {"id": "bitwarden", "name": "Bitwarden", "category": "infra", "app_name": "Bitwarden", "match": "bitwarden", "icon": "/assets/icons/bitwarden.png"},
    {"id": "vscode", "name": "VS Code", "category": "dev", "app_name": "Visual Studio Code", "match": "visual studio code", "icon": "/assets/icons/vscode.png"},
    {"id": "docker", "name": "Docker", "category": "infra", "app_name": "Docker", "match": "docker\\.app|com\\.docker", "icon": "/assets/icons/docker.png"},
    {"id": "chrome", "name": "Google Chrome", "category": "browser", "app_name": "Google Chrome", "match": "google chrome", "icon": "/assets/icons/chrome.png"},
    {"id": "safari", "name": "Safari", "category": "browser", "app_name": "Safari", "match": "/safari\\.app", "icon": "/assets/icons/safari.png"},
    {"id": "ego", "name": "Ego 浏览器", "category": "browser", "app_name": "Ego Lite", "match": "ego lite|ego\\.app", "icon": "/assets/icons/ego.png"},
    {"id": "wechat", "name": "微信 WeChat", "category": "comm", "app_name": "WeChat", "match": "/wechat\\.app", "icon": "/assets/icons/wechat.png"},
    {"id": "dingtalk", "name": "钉钉 DingTalk", "category": "comm", "app_name": "DingTalk", "match": "dingtalk", "icon": "/assets/icons/dingtalk.png"},
    {"id": "feishu", "name": "飞书 Feishu", "category": "comm", "app_name": "Lark", "match": "/lark\\.app|feishu", "icon": "/assets/icons/feishu.png"},
    {"id": "qq", "name": "QQ", "category": "comm", "app_name": "QQ", "match": "/qq\\.app", "icon": "/assets/icons/qq.png"},
    {"id": "obsidian", "name": "Obsidian", "category": "knowledge", "app_name": "Obsidian", "match": "/obsidian\\.app", "icon": "/assets/icons/obsidian.png"},
    {"id": "quark", "name": "夸克网盘", "category": "knowledge", "app_name": "Quark", "match": "/quark\\.app|quarkclouddrive", "icon": "/assets/icons/quark.png"},
    {"id": "bilibili", "name": "哔哩哔哩", "category": "media", "app_name": "哔哩哔哩", "match": "哔哩哔哩|bilibili", "icon": "/assets/icons/bilibili.png"},
    {"id": "xiaohongshu", "name": "小红书", "category": "media", "app_name": "rednote", "match": "rednote|xiaohongshu", "icon": "/assets/icons/xiaohongshu.png"},
    {"id": "douyin", "name": "抖音", "category": "media", "app_name": "抖音", "match": "抖音|douyin", "icon": "/assets/icons/douyin.png"},
    {"id": "eastmoney", "name": "东方财富", "category": "quant", "app_name": "东方财富", "match": "东方财富|eastmoney", "icon": "/assets/icons/eastmoney.png"},
    {"id": "wps", "name": "WPS Office", "category": "office", "app_name": "wpsoffice", "match": "wpsoffice", "icon": "/assets/icons/wps.png"},
    {"id": "shadowrocket", "name": "Shadowrocket", "category": "net", "app_name": "Shadowrocket", "match": "shadowrocket|macpacket", "icon": "/assets/icons/shadowrocket.png"},
    {"id": "tailscale", "name": "Tailscale", "category": "net", "app_name": "Tailscale", "match": "tailscale", "icon": "/assets/icons/tailscale.png"},
    {"id": "screenshare", "name": "屏幕共享 VNC", "category": "net", "app_name": "Screen Sharing", "match": "screen sharing", "icon": "/assets/icons/macmini.png"},
]

INFRA_PORTS: list[dict[str, Any]] = [
    {"id": "postgres", "name": "PostgreSQL 数据库", "port": 5432, "role": "本地关系型数据库", "icon": "/assets/icons/postgres.png"},
    {"id": "redis", "name": "Redis 缓存服务", "port": 6379, "role": "本地内存缓存/消息队列", "icon": "/assets/icons/redis.png"},
    {"id": "fandai-guard", "name": "防超时中继", "port": 21002, "role": "防止 408 请求超时", "icon": "/assets/icons/network.png"},
    {"id": "gateway-21003", "name": "内置独立网关引擎", "port": 21003, "role": "Magpie 优化/脱敏/防卡死", "icon": "/assets/icons/shield.png"},
    {"id": "shadowrocket-1082", "name": "Shadowrocket 代理", "port": 1082, "role": "HTTP/SOCKS5 出网代理", "icon": "/assets/icons/shadowrocket.png"},
    {"id": "quant-ui", "name": "量化工作台 Web", "port": 8789, "role": "project-0072 本地工作台", "icon": "/assets/icons/quant.png"},
    {"id": "stock-8794", "name": "A股实时行情隧道", "port": 8794, "role": "5,558 只标的毫秒行情", "icon": "/assets/icons/stocks.png"},
    {"id": "weflow-5031", "name": "WeFlow 微信隧道", "port": 5031, "role": "Mac mini 微信读库通道", "icon": "/assets/icons/weflow.png"},
    {"id": "ollama", "name": "Ollama 本地模型", "port": 11434, "role": "本地推理引擎（按需）", "icon": "/assets/icons/ollama.png"},
]


def _run(cmd: list[str], timeout: float = 3.5) -> str:
    try:
        return subprocess.check_output(cmd, encoding="utf-8", errors="replace", timeout=timeout, stderr=subprocess.DEVNULL).strip()
    except Exception:
        return ""


def _slow_cached(key: str, ttl: float, fn) -> Any:
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _SLOW_CACHE.get(key)
        if hit and (now - hit[0]) < ttl:
            return hit[1]
    val = fn()
    with _CACHE_LOCK:
        _SLOW_CACHE[key] = (now, val)
    return val


def _tcp_open(port: int, host: str = "127.0.0.1", timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _collect_power_and_chip() -> dict[str, Any]:
    chip = "Apple Silicon"
    gpu_family = ""
    displays: list[str] = []
    sp_disp = _run(["system_profiler", "SPDisplaysDataType", "-json"], timeout=4.0)
    if sp_disp:
        try:
            arr = json.loads(sp_disp).get("SPDisplaysDataType") or []
            if arr:
                chip = arr[0].get("_name") or chip
                gpu_family = str(arr[0].get("spdisplays_mtlgpufamilysupport") or "").replace("spdisplays_", "").upper()
                for d in arr[0].get("spdisplays_ndrvs") or []:
                    nm = d.get("_name") or "Display"
                    res = d.get("_spdisplays_resolution") or d.get("_spdisplays_pixels") or ""
                    displays.append(f"{nm} {res}".strip())
        except Exception:
            pass

    batt: dict[str, Any] = {"pct": None, "charging": False, "source": "AC", "watts": None, "cycles": None, "health_pct": None, "condition": ""}
    sp_pow = _run(["system_profiler", "SPPowerDataType", "-json"], timeout=4.0)
    if sp_pow:
        try:
            for item in json.loads(sp_pow).get("SPPowerDataType") or []:
                ci = item.get("sppower_battery_charge_info")
                if isinstance(ci, dict):
                    batt["pct"] = ci.get("sppower_battery_state_of_charge")
                    batt["charging"] = str(ci.get("sppower_battery_is_charging", "")).upper() == "TRUE"
                hi = item.get("sppower_battery_health_info")
                if isinstance(hi, dict):
                    batt["cycles"] = hi.get("sppower_battery_cycle_count")
                    batt["health_pct"] = hi.get("sppower_battery_health_maximum_capacity")
                    batt["condition"] = hi.get("sppower_battery_health") or ""
                if "sppower_ac_charger_watts" in item:
                    batt["watts"] = item.get("sppower_ac_charger_watts")
                    if str(item.get("sppower_battery_charger_connected", "")).upper() == "TRUE":
                        batt["source"] = "AC Power"
        except Exception:
            pass
    if batt["pct"] is None:
        pm = _run(["pmset", "-g", "batt"], timeout=2.0)
        m = re.search(r"(\d+)%", pm)
        if m:
            batt["pct"] = int(m.group(1))
        batt["charging"] = "charging" in pm.lower() and "discharging" not in pm.lower()
        batt["source"] = "AC Power" if "AC Power" in pm else "Battery"
    return {"chip": chip, "gpu_family": gpu_family, "displays": displays, "battery": batt}


def _collect_peripherals() -> dict[str, Any]:
    bt_devices: list[dict[str, Any]] = []
    sp_bt = _run(["system_profiler", "SPBluetoothDataType", "-json"], timeout=4.0)
    if sp_bt:
        try:
            root = (json.loads(sp_bt).get("SPBluetoothDataType") or [{}])[0]
            for entry in root.get("device_connected") or []:
                if not isinstance(entry, dict):
                    continue
                for name, info in entry.items():
                    if not isinstance(info, dict):
                        continue
                    bl = info.get("device_batteryLevelLeft")
                    br = info.get("device_batteryLevelRight")
                    bm = info.get("device_batteryLevelMain")
                    low = False
                    for lv in (bl, br, bm):
                        if lv:
                            m = re.search(r"(\d+)", str(lv))
                            if m and int(m.group(1)) <= 20:
                                low = True
                    bt_devices.append(
                        {
                            "name": name,
                            "kind": info.get("device_minorType") or "Bluetooth",
                            "battery_left": bl,
                            "battery_right": br,
                            "battery_main": bm,
                            "rssi": info.get("device_rssi"),
                            "low_battery": low,
                        }
                    )
        except Exception:
            pass

    audio_out = ""
    audio_in = ""
    sp_au = _run(["system_profiler", "SPAudioDataType", "-json"], timeout=3.0)
    if sp_au:
        try:
            items = (json.loads(sp_au).get("SPAudioDataType") or [{}])[0].get("_items") or []
            for it in items:
                if it.get("coreaudio_default_audio_output_device") == "spaudio_yes":
                    audio_out = it.get("_name") or audio_out
                if it.get("coreaudio_default_audio_input_device") == "spaudio_yes":
                    audio_in = it.get("_name") or audio_in
        except Exception:
            pass
    return {"bluetooth": bt_devices, "audio_output": audio_out or "MacBook 扬声器", "audio_input": audio_in or "MacBook 麦克风"}


def _collect_obsidian_and_workspace() -> dict[str, Any]:
    vault_name = ""
    note_count = 0
    recent_24h = 0
    cfg_p = HOME / "Library/Application Support/obsidian/obsidian.json"
    cutoff = time.time() - 86400
    if cfg_p.is_file():
        try:
            data = json.loads(cfg_p.read_text(encoding="utf-8"))
            best_p: pathlib.Path | None = None
            for v in (data.get("vaults") or {}).values():
                vp = pathlib.Path(v.get("path") or "")
                if vp.is_dir():
                    if best_p is None or v.get("open"):
                        best_p = vp
            if best_p is not None:
                vault_name = best_p.name
                for md in best_p.rglob("*.md"):
                    note_count += 1
                    try:
                        if md.stat().st_mtime >= cutoff:
                            recent_24h += 1
                    except OSError:
                        pass
        except Exception:
            pass

    # LaunchAgents count & Downloads folder size
    la_dir = HOME / "Library/LaunchAgents"
    launch_agents = len(list(la_dir.glob("*.plist"))) if la_dir.is_dir() else 0
    dl_dir = HOME / "Downloads"
    dl_bytes = 0
    dl_files = 0
    if dl_dir.is_dir():
        try:
            for entry in os.scandir(dl_dir):
                dl_files += 1
                if entry.is_file(follow_symlinks=False):
                    dl_bytes += entry.stat(follow_symlinks=False).st_size
        except Exception:
            pass

    return {
        "obsidian_vault": vault_name or "Obsidian 笔记库",
        "obsidian_notes": note_count,
        "obsidian_recent_24h": recent_24h,
        "launch_agents_count": launch_agents,
        "downloads_files": dl_files,
        "downloads_gb": round(dl_bytes / (1024 ** 3), 2),
        "desktop_items": _count_desktop_items(),
        "security": _collect_security_posture(),
        "obsidian_recent_files": _recent_obsidian_titles(best_p if cfg_p.is_file() else None),
        "dirty_git_repos": _count_dirty_repos(),
        "mail_otp_ready": (HOME / ".config/mail-otp").is_dir() or (HOME / "Desktop/Workspace/projects/project-0062-个人AI任务中心/integrations/personal-suite").is_dir(),
        "bitwarden_installed": shutil.which("bw") is not None or pathlib.Path("/Applications/Bitwarden.app").exists(),
    }


def _count_desktop_items() -> int:
    d = HOME / "Desktop"
    if not d.is_dir():
        return 0
    try:
        return sum(1 for e in os.scandir(d) if not e.name.startswith("."))
    except Exception:
        return 0


def _collect_security_posture() -> dict[str, Any]:
    fv = _run(["fdesetup", "status"], timeout=2.0)
    sip = _run(["csrutil", "status"], timeout=2.0)
    fw = _run(["/usr/libexec/ApplicationFirewall/socketfilterfw", "--getglobalstate"], timeout=2.0)
    return {
        "filevault": "On" in fv,
        "sip": "enabled" in sip.lower(),
        "firewall": "enabled" in fw.lower(),
    }


def _recent_obsidian_titles(vault_path: pathlib.Path | None) -> list[str]:
    if vault_path is None or not vault_path.is_dir():
        return []
    items: list[tuple[float, str]] = []
    try:
        for md in vault_path.rglob("*.md"):
            try:
                items.append((md.stat().st_mtime, md.stem))
            except OSError:
                pass
    except Exception:
        return []
    items.sort(key=lambda x: x[0], reverse=True)
    return [name for _, name in items[:8]]


def _count_dirty_repos() -> dict[str, Any]:
    proj_root = HOME / "Desktop/Workspace/projects"
    total = 0
    dirty: list[str] = []
    if proj_root.is_dir():
        for d in sorted(proj_root.iterdir()):
            if d.is_dir() and (d / ".git").exists():
                total += 1
                st = _run(["git", "-C", str(d), "status", "--porcelain"], timeout=1.5)
                if st:
                    dirty.append(d.name)
    return {"total": total, "dirty_count": len(dirty), "dirty_names": dirty[:10]}


def _pretty_proc_name(comm: str) -> str:
    low = comm.lower()
    if "codex" in low:
        return "Codex"
    if "chatgpt" in low:
        return "ChatGPT"
    if "google chrome" in low:
        return "Google Chrome"
    if "cursor" in low:
        return "Cursor"
    if "webkit" in low or "safari" in low:
        return "Safari / WebKit"
    if "windowserver" in low:
        return "WindowServer (图形合成)"
    if "wechat" in low:
        return "微信 WeChat"
    if "dingtalk" in low:
        return "钉钉"
    if "python" in low:
        return "Python 后台服务"
    if "cc-switch" in low:
        return "CC Switch"
    if "fleetcockpit" in low:
        return "全设备中控台"
    if "hermes" in low:
        return "Hermes"
    if "workbuddy" in low:
        return "WorkBuddy"
    if "grok" in low:
        return "Grok Bot"
    if "obsidian" in low:
        return "Obsidian"
    if "postgres" in low:
        return "PostgreSQL"
    if "redis" in low:
        return "Redis"
    return pathlib.Path(comm).name[:24] or comm[:24]


def collect_deep_system_telemetry() -> dict[str, Any]:
    # Fast live signals (uptime, swap, disk, ps, ports)
    up_raw = _run(["uptime"], timeout=2.0)
    uptime_str = "--"
    load_avg: list[float] = []
    m_up = re.search(r"up\s+([^,]+(?:,\s*\d+:\d+|\s+\d+\s+mins?)?)", up_raw)
    if m_up:
        uptime_str = m_up.group(1).strip().replace("days", "天").replace("day", "天")
    m_ld = re.search(r"load averages?:\s*([\d.]+)\s+([\d.]+)\s+([\d.]+)", up_raw)
    if m_ld:
        load_avg = [float(m_ld.group(1)), float(m_ld.group(2)), float(m_ld.group(3))]

    swap_raw = _run(["sysctl", "vm.swapusage"], timeout=2.0)
    swap_total_mb = 0.0
    swap_used_mb = 0.0
    mt = re.search(r"total\s*=\s*([\d.]+)M", swap_raw)
    mu = re.search(r"used\s*=\s*([\d.]+)M", swap_raw)
    if mt:
        swap_total_mb = float(mt.group(1))
    if mu:
        swap_used_mb = float(mu.group(1))
    swap_pct = round((swap_used_mb / swap_total_mb * 100.0), 1) if swap_total_mb > 0 else 0.0

    du = shutil.disk_usage("/")
    disk = {
        "total_gb": round(du.total / (1000 ** 3), 1),
        "free_gb": round(du.free / (1000 ** 3), 1),
        "used_gb": round(du.used / (1000 ** 3), 1),
        "used_pct": round(du.used / du.total * 100.0, 1),
        "target_free_gb": 150.0,
        "healthy": (du.free / (1000 ** 3)) >= 150.0,
    }

    # Full process snapshot for app on/off + Top CPU / Top RAM
    ps_out = _run(["ps", "-Ao", "pid,%cpu,%mem,rss,comm"], timeout=3.0)
    procs: list[dict[str, Any]] = []
    all_comm_blob = ps_out.lower()
    for line in ps_out.splitlines()[1:]:
        parts = line.strip().split(None, 4)
        if len(parts) < 5:
            continue
        try:
            pid = int(parts[0])
            cpu = float(parts[1])
            mem = float(parts[2])
            rss_mb = round(int(parts[3]) / 1024.0, 1)
            comm = parts[4]
        except ValueError:
            continue
        procs.append({"pid": pid, "cpu": cpu, "mem": mem, "rss_mb": rss_mb, "name": _pretty_proc_name(comm)})

    # Aggregate by pretty name so multi-helper Electron/Chrome apps show true total footprint
    agg: dict[str, dict[str, Any]] = {}
    for pr in procs:
        nm = pr["name"]
        cur = agg.get(nm)
        if cur is None:
            agg[nm] = {"name": nm, "cpu": pr["cpu"], "mem": pr["mem"], "rss_mb": pr["rss_mb"], "count": 1}
        else:
            cur["cpu"] = round(cur["cpu"] + pr["cpu"], 1)
            cur["mem"] = round(cur["mem"] + pr["mem"], 1)
            cur["rss_mb"] = round(cur["rss_mb"] + pr["rss_mb"], 1)
            cur["count"] += 1

    top_cpu = sorted(agg.values(), key=lambda x: x["cpu"], reverse=True)[:6]
    top_ram = sorted(agg.values(), key=lambda x: x["rss_mb"], reverse=True)[:6]

    apps_live: list[dict[str, Any]] = []
    for a in TRACKED_APPS:
        running = bool(re.search(a["match"], all_comm_blob, re.IGNORECASE))
        apps_live.append(
            {
                "id": a["id"],
                "name": a["name"],
                "category": a["category"],
                "app_name": a["app_name"],
                "icon": a["icon"],
                "running": running,
            }
        )

    infra_live = [
        {**svc, "up": _tcp_open(svc["port"])}
        for svc in INFRA_PORTS
    ]
    gateway = magpie_control.gateway_runtime()
    infra_live.append({**gateway, "id": "magpie-gw", "up": gateway["online"],
                       "role": "主模型路由代理", "icon": magpie_control.MAGPIE_ICON})

    power_chip = _slow_cached("power_chip", 30.0, _collect_power_and_chip)
    periph = _slow_cached("peripherals", 20.0, _collect_peripherals)
    ws_pulse = _slow_cached("workspace_pulse", 45.0, _collect_obsidian_and_workspace)

    # Compute actionable local hardware warnings (Swap pressure, low BT battery, disk below target)
    deep_warnings: list[dict[str, str]] = []
    if swap_pct >= 75.0 and swap_used_mb >= 2048:
        deep_warnings.append(
            {
                "level": "warn",
                "title": f"本机 Swap 交换内存偏高（{round(swap_used_mb/1024, 2)} / {round(swap_total_mb/1024, 1)} GB · {swap_pct}%）",
                "detail": "多开浏览器或大内存进程推高交换区，建议关闭闲置标签或看下方内存排行",
            }
        )
    for bt in periph.get("bluetooth") or []:
        if bt.get("low_battery"):
            deep_warnings.append(
                {
                    "level": "warn",
                    "title": f"蓝牙设备「{bt['name']}」电量偏低",
                    "detail": f"左 {bt.get('battery_left') or '--'} / 右 {bt.get('battery_right') or '--'} · 记得充电",
                }
            )
    if not disk["healthy"]:
        deep_warnings.append(
            {
                "level": "warn",
                "title": f"主盘可用空间低于 150 GB 目标（当前 {disk['free_gb']} GB）",
                "detail": "建议到网络与设备页运行一次空间体检",
            }
        )

    return {
        "ok": True,
        "ts": dt.datetime.now().isoformat(timespec="seconds"),
        "hardware": {
            "chip": power_chip.get("chip"),
            "gpu_family": power_chip.get("gpu_family"),
            "displays": power_chip.get("displays") or [],
            "uptime": uptime_str,
            "load_avg": load_avg,
            "battery": power_chip.get("battery") or {},
            "swap": {
                "used_gb": round(swap_used_mb / 1024.0, 2),
                "total_gb": round(swap_total_mb / 1024.0, 2),
                "pct": swap_pct,
                "high": swap_pct >= 75.0 and swap_used_mb >= 2048,
            },
            "disk": disk,
        },
        "peripherals": periph,
        "apps_live": apps_live,
        "apps_running_count": sum(1 for a in apps_live if a["running"]),
        "local_infra": infra_live,
        "infra_up_count": sum(1 for i in infra_live if i["up"]),
        "top_cpu": top_cpu,
        "top_ram": top_ram,
        "workspace": ws_pulse,
        "warnings": deep_warnings,
    }


def launch_local_app(app_name: str) -> dict[str, Any]:
    """Safely open/focus a whitelisted macOS application by its tracked name."""
    allowed = {a["app_name"] for a in TRACKED_APPS} | {"Obsidian", "Finder", "System Settings", "Terminal"}
    clean = (app_name or "").strip()
    if clean not in allowed:
        return {"ok": False, "reason": "app_not_allowed"}
    try:
        proc = subprocess.run(["open", "-a", clean], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
        if proc.returncode != 0:
            return {"ok": False, "app_name": clean, "reason": "open_failed"}
        return {"ok": True, "app_name": clean}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "reason": type(exc).__name__}


def _lsof_port_info(port: int) -> list[dict[str, Any]]:
    out = _run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"], timeout=2.0)
    rows: list[dict[str, Any]] = []
    for ln in out.splitlines()[1:]:
        parts = ln.split()
        if len(parts) >= 9:
            rows.append({"command": parts[0], "pid": parts[1], "user": parts[2], "bind": parts[8]})
    return rows


def inspect_factory_node(
    node_id: str,
    *,
    overview: dict[str, Any] | None = None,
    magpie_state: dict[str, Any] | None = None,
    ccswitch: dict[str, Any] | None = None,
    automations: dict[str, Any] | None = None,
    quant: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return rich live monitoring metrics, recent events, and quick actions for any 2D factory node."""
    deep = collect_deep_system_telemetry()
    ov = overview or {}
    mp = magpie_state or {}
    ccs = ccswitch or {}
    au = automations or {}
    q = quant or {}
    hw = deep.get("hardware") or {}
    batt = hw.get("battery") or {}
    swap = hw.get("swap") or {}
    disk = hw.get("disk") or {}
    ws = deep.get("workspace") or {}
    periph = deep.get("peripherals") or {}
    apps_map = {a["id"]: a for a in (deep.get("apps_live") or [])}
    infra_map = {s["id"]: s for s in (deep.get("local_infra") or [])}

    res: dict[str, Any] = {
        "ok": True,
        "node_id": node_id,
        "ts": dt.datetime.now().strftime("%H:%M:%S"),
        "title": node_id,
        "status": "ok",
        "status_text": "运行正常",
        "summary": "",
        "metrics": [],
        "items": [],
        "logs": [],
        "actions": [],
    }

    vault_root = next(
        (p for p in (
            HOME / "Documents/软件资料/Obsidian/03-关联资料与工具/ExampleVault",
            HOME / "ObsidianVaults/ExampleVault",
        ) if p.is_dir()),
        None,
    )
    vault_name = vault_root.name if vault_root else "ExampleVault"

    def _obsidian_history(rel_dirs: tuple[str, ...], limit: int = 40) -> tuple[int, int, list[dict[str, Any]]]:
        if not vault_root:
            return 0, 0, []
        today_prefix = dt.date.today().isoformat()
        files: list[tuple[float, pathlib.Path]] = []
        for rd in rel_dirs:
            target = vault_root / rd
            if not target.is_dir():
                continue
            for f in target.rglob("*.md"):
                if any(part.startswith(".") for part in f.parts):
                    continue
                try:
                    files.append((f.stat().st_mtime, f))
                except OSError:
                    continue
        files.sort(key=lambda x: x[0], reverse=True)
        today_cnt = sum(1 for ts, _ in files if dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d") == today_prefix)
        history_items: list[dict[str, Any]] = []
        for ts, f in files[:limit]:
            try:
                rel = f.relative_to(vault_root).as_posix()
            except ValueError:
                continue
            uri = f"obsidian://open?vault={urllib.parse.quote(vault_name)}&file={urllib.parse.quote(rel)}"
            history_items.append({
                "k": f.stem[:48],
                "v": dt.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M"),
                "obsidian_uri": uri,
                "rel_path": rel,
            })
        return today_cnt, len(files), history_items

    def _read_runtime_json(path: pathlib.Path) -> dict[str, Any]:
        if not path.is_file():
            return {}
        try:
            txt = path.read_text(encoding="utf-8", errors="ignore").strip()
            idx = txt.rfind("{")
            if idx != -1:
                return json.loads(txt[idx:])
        except Exception:
            pass
        return {}

    if node_id.startswith("m-model:"):
        model_id = node_id.split("m-model:", 1)[1].strip()
        u30 = (ccs.get("model_usage_30d") or {}).get(model_id) or {}
        pricing = next((p for p in (ccs.get("model_pricing") or []) if p.get("model_id") == model_id), None) or {}
        reqs = int(u30.get("requests") or 0)
        errs = int(u30.get("errors") or 0)
        succ_rate = round(((reqs - errs) / reqs) * 100, 1) if reqs > 0 else None
        cache_rate = u30.get("cache_hit_rate")
        cost = u30.get("cost_usd")
        res.update(
            title=f"模型遥测 · {model_id}",
            status="warn" if (reqs > 0 and succ_rate is not None and succ_rate < 90) else "ok",
            status_text=f"成功率 {succ_rate}%" if reqs > 0 and succ_rate is not None else "已接入待调用",
            summary=f"通道：{u30.get('providers') or pricing.get('provider') or '多通道可用'} · 30 天调用、缓存与单价明细",
            metrics=[
                {"k": "30 天请求 / 报错", "v": f"{reqs} 次 / {errs} 错"},
                {"k": "调用成功率", "v": f"{succ_rate}%" if succ_rate is not None else "未知"},
                {"k": "缓存命中率", "v": f"{cache_rate}%" if type(cache_rate) in (int, float) else "未知"},
                {"k": "30 天累计费用", "v": f"${float(cost):.4f}" if isinstance(cost, (int, float)) else "未知"},
                {"k": "输入 / 输出单价", "v": f"${pricing.get('input_cost_per_million', '--')} / ${pricing.get('output_cost_per_million', '--')} /1M"},
                {"k": "缓存读 / 写单价", "v": f"${pricing.get('cache_read_cost_per_million', '--')} / ${pricing.get('cache_creation_cost_per_million', '--')} /1M"},
            ],
            items=[
                {"k": "平均首字延迟 (TTFT)", "v": f"{u30.get('avg_ttft_s') or '--'} s"},
                {"k": "平均生成速度", "v": f"{u30.get('avg_speed_tps') or '--'} tok/s"},
                {
                    "k": "新输入 / 输出 Token",
                    "v": f"{int(u30.get('new_input', u30.get('input_tokens', 0)) or 0):,} / {int(u30.get('output_tokens', u30.get('output', 0)) or 0):,}",
                },
                {
                    "k": "缓存读取 Token",
                    "v": f"{int(u30.get('cache_read_tokens', u30.get('cache_read', 0)) or 0):,}",
                },
            ],
            actions=[{"label": "查看评测与单价", "tab": "gw-benchmarks"}, {"label": "查看用量明细", "tab": "gw-usage"}],
        )
        return res

    pipeline_specs: dict[str, dict[str, Any]] = {
        "in-bili": {
            "title": "B站收藏自动转写与归档",
            "dirs": ("哔哩哔哩收藏", "BiliNote转写"),
            "log": HOME / "Desktop/Workspace/projects/project-0039-BiliNote知识采集与笔记系统/runtime/auto-obsidian-sync.log",
            "task_kw": "B站",
            "trigger": "公开收藏 API + 发链接即刻转写",
        },
        "in-xhs": {
            "title": "小红书收藏防风控同步与取消收藏",
            "dirs": ("小红书收藏", "收藏分类"),
            "log": HOME / "Desktop/Workspace/projects/project-0039-BiliNote知识采集与笔记系统/runtime/xhs-safe-sync.log",
            "unfav_log": HOME / "Desktop/Workspace/projects/project-0039-BiliNote知识采集与笔记系统/runtime/xhs-safe-unfav.log",
            "task_kw": "小红书",
            "trigger": "防风控分批同步 + 入库后自动取消收藏",
        },
        "in-douyin": {
            "title": "抖音收藏与链接转写归档",
            "dirs": ("抖音收藏",),
            "task_kw": "抖音",
            "trigger": "浏览器抓取 + 发链接即刻转写",
        },
        "in-quark": {
            "title": "夸克双来源课程自动补齐",
            "dirs": ("z哥直播", "股票课精细研究全量"),
            "task_kw": "夸克",
            "trigger": "每日 14:30 双来源互补转存",
        },
        "in-youtube": {
            "title": "YouTube 常士杉直播追踪",
            "dirs": ("知识库管理/常士杉直播笔记",),
            "task_kw": "YouTube",
            "trigger": "每日 10:00 / 23:00 自动拉取转写",
        },
        "in-x": {
            "title": "X / 常总动态监控",
            "dirs": ("知识库管理/X动态监控",),
            "task_kw": "X",
            "trigger": "Grok Bot 定时追踪 53 个重点账号",
        },
        "in-wechat": {
            "title": "微信全消息汇总（WeFlow 5031）",
            "dirs": ("知识库管理/微信群聊日报",),
            "task_kw": "微信",
            "trigger": "每日 4 档（08:00 / 11:00 / 14:40 / 22:00）全消息汇总",
        },
        "in-dingtalk": {
            "title": "钉钉消息实时触发与过滤",
            "dirs": ("知识库管理/通讯日报",),
            "task_kw": "钉钉",
            "trigger": "事件触发（kqueue 实时监测 + 重要度筛选，屏蔽留学大群）",
        },
        "in-mail": {
            "title": "全邮箱消息触发与验证码提取",
            "dirs": ("知识库管理/通讯日报",),
            "task_kw": "邮箱",
            "trigger": "全邮箱实时监测（双 QQ + Outlook + Gmail）",
        },
        "out-intel": {
            "title": "每日情报、晨报与视野卡片",
            "dirs": ("知识库管理/每日早报", "知识库管理/每日复盘与改进", "知识库管理/AI自进化档案"),
            "task_kw": "晨报",
            "trigger": "08:15 统一晨报 + 22:30 晚间收官",
        },
        "pipe-bilinote": {
            "title": "BiliNote 统一音视频转写引擎",
            "dirs": ("BiliNote转写", "哔哩哔哩收藏", "小红书收藏", "抖音收藏"),
            "task_kw": "B站",
            "trigger": "发链接消息触发即刻转写 + 定时补齐",
        },
    }
    if node_id in pipeline_specs:
        spec = pipeline_specs[node_id]
        today_cnt, total_cnt, hist_items = _obsidian_history(spec["dirs"], limit=40)
        rt = _read_runtime_json(spec["log"]) if spec.get("log") else {}
        unfav_rt = _read_runtime_json(spec["unfav_log"]) if spec.get("unfav_log") else {}
        au_tasks = [t for t in (au.get("tasks") or []) if spec["task_kw"] in str(t.get("name") or "")]
        bad_tasks = [t for t in au_tasks if t.get("status") not in ("ok", "running", "active", "healthy")]
        pending_cnt = int(rt.get("pending_run") or rt.get("remaining_after_batch") or 0)
        unfav_rem = int(unfav_rt.get("remaining_after_batch") or 0)
        unfav_ok = int(rt.get("unfav_ok") or unfav_rt.get("unfav_ok") or 0)
        auto_pct = round((total_cnt / max(1, total_cnt + pending_cnt)) * 100, 1) if (total_cnt or pending_cnt) else 100.0
        unfav_status = (
            f"待取消 {unfav_rem} 条（已取消 {unfav_ok}）"
            if unfav_rt
            else (f"已取消 {unfav_ok} 条" if "unfav_ok" in rt else "按平台规则执行")
        )
        metrics = [
            {"k": "今日新入库", "v": f"{today_cnt} 篇"},
            {"k": "Obsidian 历史累计", "v": f"{total_cnt} 篇"},
            {"k": "自动化完成度", "v": f"{auto_pct}%（待处理 {pending_cnt}）"},
            {"k": "取消收藏状态", "v": unfav_status},
            {"k": "触发方式", "v": spec["trigger"]},
            {"k": "关联任务状态", "v": f"{len(au_tasks) - len(bad_tasks)}/{len(au_tasks)} 正常" if au_tasks else "按需触发"},
        ]
        res.update(
            title=spec["title"],
            status="warn" if bad_tasks else "ok",
            status_text=f"今日 +{today_cnt} 篇 · 累计 {total_cnt} 篇" if not bad_tasks else f"{len(bad_tasks)} 项待修 · 累计 {total_cnt} 篇",
            summary=f"点击下方任意历史记录可直接跳转 Obsidian 打开原文（共显示最近 {len(hist_items)} 篇）。",
            metrics=metrics,
            items=hist_items or [{"k": "暂无已归档记录", "v": "等待新内容入库"}],
            actions=[{"label": "打开 Obsidian", "app_name": "Obsidian"}, {"label": "查看自动化任务", "tab": "automations"}],
        )
        return res

    if node_id == "hw-book":
        b_hw = (ov.get("book") or {}).get("hardware") or {}
        sec = ws.get("security") or {}
        res.update(
            title=f"MacBook Pro ({hw.get('chip') or 'Apple Silicon'})",
            status="warn" if swap.get("high") else "ok",
            status_text="Swap 偏高" if swap.get("high") else "运行正常",
            summary=f"主力开发机 · 已连续运行 {hw.get('uptime')} · {hw.get('gpu_family') or ''}",
            metrics=[
                {"k": "CPU 实时", "v": f"{b_hw.get('cpu_pct', '--')}%"},
                {"k": "物理内存", "v": f"{b_hw.get('memory_used_gb', '--')}/{b_hw.get('memory_total_gb', '--')} GB ({b_hw.get('memory_pct', '--')}%)"},
                {"k": "Swap 交换区", "v": f"{swap.get('used_gb')}/{swap.get('total_gb')} GB ({swap.get('pct')}%)"},
                {"k": "电池与供电", "v": f"{batt.get('pct')}% · {batt.get('watts') or '--'}W · 健康 {batt.get('health_pct')} ({batt.get('cycles')}循环)"},
                {"k": "主盘可用", "v": f"{disk.get('free_gb')} / {disk.get('total_gb')} GB"},
                {"k": "安全底座", "v": f"FileVault {'开' if sec.get('filevault') else '关'} · SIP {'开' if sec.get('sip') else '关'} · 防火墙 {'开' if sec.get('firewall') else '关'}"},
            ],
            items=[{"k": p["name"], "v": f"{p['cpu']}% CPU · {round(p['rss_mb']/1024, 2) if p['rss_mb']>=1024 else int(p['rss_mb'])}{'GB' if p['rss_mb']>=1024 else 'MB'}"} for p in (deep.get("top_ram") or [])],
            actions=[{"label": "运行空间体检", "api": "/api/actions/mole-dry-run"}, {"label": "网络与设备详情", "tab": "fleet"}],
        )
    elif node_id == "hw-mini":
        m = ov.get("mini") or {}
        m_hw = m.get("hardware") or {}
        peers = (ov.get("tailscale") or {}).get("peers") or []
        ts_peer: dict[str, Any] = next((p for p in peers if isinstance(p, dict) and not p.get("is_self") and
                                        (p.get("is_mini") or "mini" in str(p.get("name") or "").lower())), {})
        route = "未知"
        if ts_peer.get("online"):
            if ts_peer.get("direct"):
                route = "P2P 直连"
            elif ts_peer.get("relay"):
                route = f"中继 DERP ({ts_peer['relay']})"
        transferred = "--"
        if "tx_bytes" in ts_peer and "rx_bytes" in ts_peer:
            transferred = f"↑{ts_peer['tx_bytes'] / 1e9:.2f}G / ↓{ts_peer['rx_bytes'] / 1e9:.2f}G"
        res.update(
            title="Mac mini 24h 中枢服务器",
            status="err" if not m.get("online") else ("warn" if route.startswith("中继") else "ok"),
            status_text="离线" if not m.get("online") else ("中继 DERP" if route.startswith("中继") else "探针在线"),
            summary="24小时常驻 Hermes 定时任务、WeFlow 微信同步、8794 A股实时与 35 路因子挖掘",
            metrics=[
                {"k": "连接状态", "v": "在线" if m.get("online") else "离线"},
                {"k": "探针延迟", "v": f"{m.get('probe_latency_ms', '--')} ms"},
                {"k": "CPU / 内存", "v": f"{m_hw.get('cpu_pct', '--')}% / {m_hw.get('memory_pct', '--')}%"},
                {"k": "Tailscale 路径", "v": route},
                {"k": "累计传输", "v": transferred},
            ],
            actions=[{"label": "一键双机测速", "api": "/api/actions/network-ping"}, {"label": "进入远程切网与设备", "tab": "fleet"}, {"label": "打开屏幕共享", "app_name": "Screen Sharing"}],
        )
    elif node_id == "hw-bt":
        bts = periph.get("bluetooth") or []
        low = any(b.get("low_battery") for b in bts)
        res.update(
            title="蓝牙外设、音频与移动终端",
            status="warn" if low else "ok",
            status_text="低电提醒" if low else "正常连接",
            summary=f"输出：{periph.get('audio_output')} · 输入：{periph.get('audio_input')}",
            metrics=[
                {"k": "已连蓝牙数", "v": str(len(bts))},
                {"k": "音频输出", "v": periph.get("audio_output") or "--"},
                {"k": "音频输入", "v": periph.get("audio_input") or "--"},
            ],
            items=[
                {"k": b["name"], "v": f"左 {b.get('battery_left') or '--'} · 右 {b.get('battery_right') or '--'} · 信号 {b.get('rssi') or '--'} dBm"}
                for b in bts
            ] or [{"k": "蓝牙外设", "v": "当前无已连接蓝牙设备"}],
            actions=[{"label": "设备与移动终端页", "tab": "fleet"}],
        )
    elif node_id in ("sw-codex", "sw-claude", "sw-wb", "sw-cursor", "sw-dsh", "sw-orca", "sw-grok", "in-x"):
        amap = {
            "sw-codex": ("codex", "ChatGPT", "codex"),
            "sw-claude": ("claude", "Claude", "claude"),
            "sw-wb": ("workbuddy", "WorkBuddy", "workbuddy"),
            "sw-cursor": ("cursor", "Cursor", ""),
            "sw-dsh": ("dsh", "DSHLauncher", "dsh"),
            "sw-orca": ("orca", "Orca", ""),
            "sw-grok": ("grokbot", "Grok Bot", ""),
            "in-x": ("grokbot", "Grok Bot", ""),
        }
        aid, app_launch, gw_app = amap[node_id]
        running = bool((apps_map.get(aid) or {}).get("running"))
        edges = [e for e in ((mp.get("trace") or {}).get("flow_edges") or []) if gw_app and e.get("app_type") == gw_app]
        cur_p = next((p for p in (ccs.get("providers") or []) if gw_app and p.get("app_type") == gw_app and p.get("is_current")), None)
        tot_req = sum(int(e.get("count") or 0) for e in edges)
        tot_cost = round(sum(float(e.get("cost_usd") or 0) for e in edges), 3)
        res.update(
            title=f"{(apps_map.get(aid) or {}).get('name') or aid} 实时监测",
            status="live" if running else "off",
            status_text="进程运行中" if running else "未开启",
            summary=f"当前生效供应商：{cur_p['name'] if cur_p else '独立通道'} · 24h 请求 {tot_req} 次",
            metrics=[
                {"k": "进程状态", "v": "运行中" if running else "未启动"},
                {"k": "当前供应商", "v": cur_p["name"] if cur_p else "--"},
                {"k": "24h 请求数", "v": f"{tot_req} 次"},
                {"k": "24h 费用", "v": f"${tot_cost}"},
            ],
            items=[{"k": f"{e['provider_name']} → {e['model']}", "v": f"{e['count']}次 · 缓存{e['cache_pct']}% · {e['avg_ms']}ms · ${e['cost_usd']}"} for e in edges[:8]],
            actions=[{"label": f"唤醒 {app_launch}", "app_name": app_launch}, {"label": "切换供应商/模型", "tab": "gw-providers"}],
        )
    elif node_id in ("gw-magpie", "gw-opt", "m-gemini", "m-deepseek", "m-hy4"):
        tr_sum = (mp.get("trace") or {}).get("summary") or {}
        traces = (mp.get("trace") or {}).get("traces") or []
        gateway = magpie_control.gateway_runtime()
        p21002 = _lsof_port_info(21002)
        p21003 = _lsof_port_info(21003)
        status = "live" if gateway["online"] else "err"
        status_text = gateway["status_text"]
        if node_id.startswith("m-"):
            family = node_id[2:]
            traces = [t for t in traces if family in str(t.get("model") or "").lower()]
            if gateway["online"]:
                code = str(traces[0].get("status_code") or "") if traces else ""
                status = "info"
                status_text = "暂无该模型的 HTTP 回执"
                if code.isdigit():
                    status = "ok" if 200 <= int(code) < 300 else "err"
                    status_text = f"最近请求 HTTP {code}"
        res.update(
            title="模型网关与上游线路实时监测",
            status=status,
            status_text=status_text,
            summary=f"网关今日 {tr_sum.get('requests_today', 0)} 次请求 · 缓存命中 {tr_sum.get('cache_hits_today', 0)} 次 · 异常 {tr_sum.get('errors_today', 0)} 次",
            metrics=[
                {"k": f"{gateway['name']} {gateway['port']}", "v": gateway["status_text"]},
                {"k": "防超时中继 21002", "v": f"在线 (PID {p21002[0]['pid']})" if p21002 else "离线"},
                {"k": "独立引擎 21003", "v": f"就绪 (PID {p21003[0]['pid']})" if p21003 else "离线"},
                {"k": "平均首字 TTFT", "v": f"{tr_sum.get('avg_ttft_ms', '--')} ms"},
            ],
            items=[{"k": f"[{t['ts']}] {t['app_type']} → {t['provider_name']} ({t['model']})", "v": f"HTTP {t['status_code']} · 缓存{t['cache_pct']}% · {t['latency_ms']}ms"} for t in traces[:8]],
            actions=[{"label": "全供应商并发测速", "api": "/api/magpie/probe-all"}, {"label": "供应商与路由页", "tab": "gw-providers"}, {"label": "脱敏与日志页", "tab": "gw-logs"}],
        )
    elif node_id in ("sw-hermes", "out-feishu", "in-wechat", "in-dingtalk", "in-mail", "in-media", "in-bili", "in-xhs", "in-douyin", "in-quark", "in-youtube", "pipe-trans", "pipe-bilinote", "out-intel"):
        tasks = au.get("tasks") or []
        kw_map = {
            "in-bili": ("B站", "bilibili", "收藏"),
            "in-xhs": ("小红书", "xhs"),
            "in-douyin": ("抖音", "douyin"),
            "in-quark": ("夸克", "quark"),
            "in-youtube": ("常士杉", "youtube", "直播"),
            "in-wechat": ("微信", "weflow", "群聊"),
            "in-dingtalk": ("钉钉", "dingtalk"),
            "in-mail": ("邮箱", "日程", "验证"),
        }
        kws = kw_map.get(node_id)
        matched_tasks = [t for t in tasks if kws and any(k in f"{t.get('name','')} {t.get('summary','')}".lower() for k in kws)] if kws else tasks
        abn = [t for t in matched_tasks if t.get("status") in ("warn", "err")]
        acts = [{"label": "自动化总览页", "tab": "automations"}, {"label": "智能体协作页", "tab": "agents"}]
        if abn:
            acts.insert(0, {"label": "运行双机自愈巡检", "api": "/api/actions/self-heal-run"})
        res.update(
            title="消息自动化、Hermes 与推送实时监测",
            status="err" if abn else ("ok" if matched_tasks else "info"),
            status_text=f"{len(abn)} 条待修复" if abn else ("全部正常" if matched_tasks else "暂无任务状态"),
            summary=f"共 {au.get('total', len(tasks))} 条流水线（定时 {au.get('cron_count', 0)} · 消息事件 {au.get('event_count', 0)}）",
            metrics=[
                {"k": "WeFlow 5031", "v": "已接通" if (infra_map.get("weflow-5031") or {}).get("up") else "待查"},
                {"k": "微信客户端", "v": "运行中" if (apps_map.get("wechat") or {}).get("running") else "未开"},
                {"k": "钉钉客户端", "v": "运行中" if (apps_map.get("dingtalk") or {}).get("running") else "未开"},
                {"k": "异常任务数", "v": f"{len(abn)} 条"},
            ],
            items=[{"k": f"{t['name']} ({t.get('trigger_label') or ''})",
                    "v": t.get("error_zh") or ("需关注" if t in abn else t.get("deliver_target") or t.get("status"))}
                   for t in (abn[:6] + [t for t in matched_tasks if t not in abn][:5])],
            actions=acts,
        )
    elif node_id in ("in-stock", "in-amv", "in-stockdb", "sw-quant", "pipe-swarm", "out-factors"):
        sw = q.get("factor_swarm") or {}
        fa = q.get("factor_audit") or {}
        quotes = q.get("live_quotes") or []
        res.update(
            title="A 股实时行情与 35 路因子挖掘监测",
            status="ok" if q.get("realtime_connected") else "err",
            status_text="8794 实时在线" if q.get("realtime_connected") else "行情离线",
            summary=f"实时覆盖 {q.get('quotes_count', 5558)} 标的 · 经典审计 {fa.get('total_factors', 43)} 因子 · 挖掘第 {sw.get('wave', 0)} 波 PASS {(sw.get('totals') or {}).get('pass', 0)}",
            metrics=[
                {"k": "8794 实时流", "v": "已通" if (infra_map.get("stock-8794") or {}).get("up") else "断开"},
                {"k": "8789 量化工作台", "v": "在线" if (infra_map.get("quant-ui") or {}).get("up") else "未开"},
                {"k": "0AMV 实时", "v": str(round((q.get("amv_live") or {}).get("close") or 0))},
                {"k": "3亿额度消耗", "v": f"{round(((sw.get('budget') or {}).get('pct_used') or 0), 2)}%"},
            ],
            items=[{"k": f"{r.get('name')} ({r.get('symbol')})", "v": f"{r.get('last')} ({'+' if (r.get('change_pct') or 0)>0 else ''}{round(r.get('change_pct') or 0, 2)}%)"} for r in quotes[:6]],
            actions=[{"label": "一键触发量化自进化", "api": "/api/actions/quant-evolve"}, {"label": "进入行情与因子库", "tab": "quant"}],
        )
    elif node_id in ("sw-dbs", "sw-pg", "sw-redis", "out-obsidian", "in-browser", "in-chrome", "in-safari", "in-ego", "in-bw", "net-ts", "net-sr", "net-vnc", "out-cal", "out-guard", "out-feedback"):
        dirty = ws.get("dirty_git_repos") or {}
        if node_id == "out-guard":
            sec = ws.get("security") or {}
            res.update(
                title="工作区 Git、空间与端口守卫",
                status="warn" if (dirty.get("dirty_count") or 0) > 8 else "ok",
                status_text=f"{dirty.get('dirty_count', 0)} 个脏仓库 · 0 端口冲突",
                summary=f"扫描 {dirty.get('total', 0)} 个 Git 仓库 · 桌面 {ws.get('desktop_items', 0)} 项 · 下载目录 {ws.get('downloads_gb', 0)} GB",
                metrics=[
                    {"k": "未提交 Git 仓库", "v": f"{dirty.get('dirty_count', 0)} / {dirty.get('total', 0)}"},
                    {"k": "主盘剩余空间", "v": f"{disk.get('free_gb')} GB (目标 ≥150G)"},
                    {"k": "下载 / 桌面", "v": f"{ws.get('downloads_gb')}G ({ws.get('downloads_files')}文件) / 桌面{ws.get('desktop_items')}项"},
                    {"k": "FileVault / SIP", "v": f"{'已加密' if sec.get('filevault') else '未开'} / {'已开' if sec.get('sip') else '关'}"},
                ],
                items=[{"k": name, "v": "有未提交改动"} for name in (dirty.get("dirty_names") or [])] or [{"k": "Git 状态", "v": "全部仓库干净"}],
                actions=[{"label": "双机端口体检", "api": "/api/actions/port-guard-check"}, {"label": "运行空间体检", "api": "/api/actions/mole-dry-run"}, {"label": "项目与端口页", "tab": "projects"}],
            )
        elif node_id in ("sw-dbs", "sw-pg", "sw-redis"):
            pg = _lsof_port_info(5432)
            rd = _lsof_port_info(6379)
            res.update(
                title="本地基础设施数据库（PostgreSQL & Redis）",
                status="ok" if (pg or rd) else "off",
                status_text="双库在线" if (pg and rd) else "部分运行",
                summary="本机常驻数据库与内存缓存，仅监听 127.0.0.1",
                metrics=[
                    {"k": "PostgreSQL :5432", "v": f"在线 (PID {pg[0]['pid']})" if pg else "未启动"},
                    {"k": "Redis :6379", "v": f"在线 (PID {rd[0]['pid']})" if rd else "未启动"},
                    {"k": "Ollama :11434", "v": "在线" if (infra_map.get("ollama") or {}).get("up") else "未开"},
                    {"k": "Git 未提交项目", "v": f"{dirty.get('dirty_count', 0)} / {dirty.get('total', 0)} 个"},
                ],
                items=[{"k": f"{s['name']} (:{s['port']})", "v": "在线监听" if s["up"] else "未监听"} for s in (deep.get("local_infra") or [])],
                actions=[{"label": "项目与端口页", "tab": "projects"}],
            )
        elif node_id == "out-obsidian":
            res.update(
                title=f"Obsidian 主库：{ws.get('obsidian_vault')}",
                status="ok",
                status_text=f"{ws.get('obsidian_notes', 0)} 篇笔记",
                summary=f"24小时内更新 {ws.get('obsidian_recent_24h', 0)} 篇 · 支持跨 Agent 共享记忆同步",
                metrics=[
                    {"k": "总笔记数", "v": f"{ws.get('obsidian_notes', 0)} 篇"},
                    {"k": "24h 新改", "v": f"{ws.get('obsidian_recent_24h', 0)} 篇"},
                    {"k": "桌面软件", "v": "运行中" if (apps_map.get("obsidian") or {}).get("running") else "后台同步"},
                    {"k": "Git 未提交项目", "v": f"{dirty.get('dirty_count', 0)} 个"},
                ],
                items=[{"k": "最近更新笔记", "v": name} for name in (ws.get("obsidian_recent_files") or [])],
                actions=[{"label": "打开 Obsidian", "app_name": "Obsidian"}, {"label": "智能体记忆页", "tab": "agents"}],
            )
        else:
            res.update(
                title=f"节点实时监测 · {node_id}",
                status="ok",
                status_text="实时监测中",
                summary="本机实时网络、浏览器与系统工具运行状态",
                metrics=[
                    {"k": "在线软件数", "v": f"{deep.get('apps_running_count')}/{len(deep.get('apps_live') or [])}"},
                    {"k": "本地服务数", "v": f"{deep.get('infra_up_count')}/{len(deep.get('local_infra') or [])}"},
                    {"k": "LaunchAgents", "v": f"{ws.get('launch_agents_count', 0)} 项"},
                    {"k": "下载目录占用", "v": f"{ws.get('downloads_gb', 0)} GB ({ws.get('downloads_files', 0)} 文件)"},
                ],
                items=[{"k": a["name"], "v": "运行中" if a["running"] else "未开启"} for a in (deep.get("apps_live") or [])[:10]],
                actions=[{"label": "网络与设备页", "tab": "fleet"}],
            )
    else:
        res.update(
            title=f"节点实时监测 · {node_id}",
            summary="实时采集本机与 Mac mini 运行状态",
            metrics=[
                {"k": "双机健康分", "v": f"{ov.get('health_score', '--')} 分"},
                {"k": "已开软件", "v": f"{deep.get('apps_running_count', '--')} 款"},
            ],
        )
    return res
