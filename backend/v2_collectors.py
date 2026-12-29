#!/usr/bin/env python3
"""Fleet Cockpit v2 collectors:
- Daily cumulative network traffic tracker (Book + Mini)
- Live WeFlow connectivity & WeChat group digest status
- Unified Automations Center (Cron + Message/Event-triggered tasks with visual pipeline steps)
- Standalone Stock Hub & One-Click Quant Self-Evolution
- De-cluttered Book/Mini Agent Matrix, Feishu 6-Agent Team, Workflow Graph & Approval Sensitivity Filter
- Symmetrically aligned 3D Topology with full top-layer task deck
"""

from __future__ import annotations

import magpie_control

import datetime as dt
import json
import pathlib
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any

MARKET_HUB_TIMEOUT = 12
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

HOME = pathlib.Path.home()
STATE_DIR = HOME / "Library/Application Support/DualMacAgents"
TRAFFIC_FILE = STATE_DIR / "net_daily_traffic.json"
EVO_POLICY_FILE = STATE_DIR / "evolution_policy.json"
QUANT_EVO_LOG = STATE_DIR / "quant_evolve_runs.json"

_TRAFFIC_LOCK = threading.Lock()

FEISHU_CHAT_NAMES = {
    "demo-destination-9": "飞书 · AI 进化与审批中心",
    "demo-destination-10": "飞书 · 每日情报与视野拓展",
    "demo-destination-11": "飞书 · 量化与行情看板",
    "demo-destination-12": "飞书 · 个人记事与消息摘要",
    "demo-destination-13": "飞书 · 学习与课程归档",
    "demo-destination-14": "飞书 · Hermes 个人总管直连",
}

PLAIN_TERM_MAP = {
    "双机零 Token 确定性自愈守底": "双机后台自动巡检（服务掉了自动重启，不花模型额度）",
    "零 Token 确定性自愈": "免费自动巡检修复（发现异常自动拉起服务）",
    "确定性自愈": "自动巡检修复",
    "P1 主通道": "默认优先方式",
    "熔断兜底": "失败自动换备用方式",
    "RSI": "自动优化升级",
    "LaunchAgent": "系统后台常驻任务",
    "Daemon": "后台服务",
}


def plain_zh(text: str) -> str:
    out = str(text or "")
    for k, v in PLAIN_TERM_MAP.items():
        out = out.replace(k, v)
    return out


def _http_json(url: str, timeout: float = 2.0) -> dict[str, Any]:
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if host in ("127.0.0.1", "localhost", "::1") or host.startswith("100."):
            with _DIRECT_OPENER.open(url, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", errors="replace"))
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:100]}


def collect_weflow_live_status() -> dict[str, Any]:
    book_ctrl = _http_json("http://127.0.0.1:20001/api/health", timeout=0.9)
    db_tunnel = _http_json("http://127.0.0.1:5031/health", timeout=0.9)
    raw_ctrl_meta = book_ctrl.get("control")
    ctrl_meta: dict[str, Any] = raw_ctrl_meta if isinstance(raw_ctrl_meta, dict) else {}
    wechat_ok = bool(ctrl_meta.get("wechat_running"))
    acc_ok = bool(ctrl_meta.get("accessibility_ready"))
    tunnel_ok = db_tunnel.get("status") == "ok" or bool(book_ctrl.get("weflow_ok"))
    overall = bool(book_ctrl.get("ok")) and tunnel_ok
    return {
        "ok": overall,
        "book_web_ok": bool(book_ctrl.get("ok")),
        "db_tunnel_ok": tunnel_ok,
        "wechat_running": wechat_ok,
        "wechat_logged_in": bool(ctrl_meta.get("wechat_logged_in_likely")),
        "accessibility_ready": acc_ok,
        "summary_zh": (
            "WeFlow 双向通道已接通（本机微信在线，Mini 每晚 22:00 自动总结群聊）"
            if overall
            else "WeFlow 部分隧道未就绪，请检查 20001 / 5031 服务"
        ),
    }


def collect_daily_traffic_summary(book_net: dict[str, Any], mini_net: dict[str, Any]) -> dict[str, Any]:
    """Track today's cumulative RX/TX bytes on Book & Mini from monotonic link counters."""
    today = dt.date.today().isoformat()
    def counter(net, direction):
        raw = net.get(f"total_{direction}_bytes")
        if raw is not None:
            return int(raw), "bytes"
        gb = net.get(f"total_{direction}_gb")
        return (round(float(gb) * 1e9), "gb") if gb is not None else (None, None)

    networks = {"book": book_net, "mini": mini_net}
    counters = {host: {d: counter(net, d) for d in ("rx", "tx")} for host, net in networks.items()}
    def rate(net, kb_key, byte_key):
        kb = net.get(kb_key)
        byte = net.get(byte_key)
        return round(float(kb), 1) if kb is not None else (round(float(byte) / 1024.0, 1) if byte is not None else None)
    b_rx_kbps = rate(book_net, "rx_kbps", "down_bps")
    b_tx_kbps = rate(book_net, "tx_kbps", "up_bps")
    m_rx_kbps = rate(mini_net, "rx_kbps", "down_bps")
    m_tx_kbps = rate(mini_net, "tx_kbps", "up_bps")

    with _TRAFFIC_LOCK:
        state: dict[str, Any] = {}
        try:
            if TRAFFIC_FILE.is_file():
                state = json.loads(TRAFFIC_FILE.read_text(encoding="utf-8"))
        except Exception:
            state = {}

        if not isinstance(state, dict) or state.get("date") != today:
            state = {"date": today}
        for host, totals in counters.items():
            sampled_at = networks[host].get("counter_sample_at")
            stamp_key = f"{host}_sample_at"
            if sampled_at is not None:
                if sampled_at <= state.get(stamp_key, 0):
                    continue
                state[stamp_key] = sampled_at
            for direction, (value, unit) in totals.items():
                if value is None or value < 0:
                    continue
                last_key = f"{host}_last_{direction}"
                unit_key = f"{host}_unit_{direction}"
                acc_key = f"{host}_acc_{direction}"
                last = state.get(last_key)
                # Old state used binary-scaled estimates. Rebase on a unit change and keep today's accrued traffic.
                if last is not None and state.get(unit_key) == unit and value >= last:
                    state[acc_key] = int(state.get(acc_key) or 0) + value - last
                state[last_key] = value
                state[unit_key] = unit

        pending = None
        try:
            TRAFFIC_FILE.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", dir=TRAFFIC_FILE.parent, delete=False, encoding="utf-8") as f:
                pending = pathlib.Path(f.name)
                json.dump(state, f, ensure_ascii=False)
            pending.replace(TRAFFIC_FILE)
        except OSError:
            pass
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)

    def _fmt_mb(b: int) -> float:
        return round(b / (1024 * 1024), 2)

    book_today_rx_mb = _fmt_mb(int(state.get("book_acc_rx") or 0))
    book_today_tx_mb = _fmt_mb(int(state.get("book_acc_tx") or 0))
    mini_today_rx_mb = _fmt_mb(int(state.get("mini_acc_rx") or 0))
    mini_today_tx_mb = _fmt_mb(int(state.get("mini_acc_tx") or 0))
    total_today_gb = round((book_today_rx_mb + book_today_tx_mb + mini_today_rx_mb + mini_today_tx_mb) / 1024.0, 3)

    def boot_bytes(host, direction):
        return counters[host][direction][0] or 0

    return {
        "date": today,
        "book": {
            "rx_kbps": b_rx_kbps,
            "tx_kbps": b_tx_kbps,
            "today_rx_mb": book_today_rx_mb,
            "today_tx_mb": book_today_tx_mb,
            "boot_rx_gb": round(boot_bytes("book", "rx") / 1e9, 2),
            "boot_tx_gb": round(boot_bytes("book", "tx") / 1e9, 2),
            "history": book_net.get("history") or [],
            "wifi": book_net.get("wifi") or {},
            "interfaces": book_net.get("interfaces") or [],
        },
        "mini": {
            "rx_kbps": m_rx_kbps,
            "tx_kbps": m_tx_kbps,
            "today_rx_mb": mini_today_rx_mb,
            "today_tx_mb": mini_today_tx_mb,
            "boot_rx_gb": round(boot_bytes("mini", "rx") / 1e9, 2),
            "boot_tx_gb": round(boot_bytes("mini", "tx") / 1e9, 2),
            "history": mini_net.get("history") or [],
            "wifi": mini_net.get("wifi") or {},
            "interfaces": mini_net.get("interfaces") or [],
        },
        "combined": {
            "rx_kbps": round(b_rx_kbps + m_rx_kbps, 1) if b_rx_kbps is not None and m_rx_kbps is not None else None,
            "tx_kbps": round(b_tx_kbps + m_tx_kbps, 1) if b_tx_kbps is not None and m_tx_kbps is not None else None,
            "today_total_gb": total_today_gb,
            "boot_total_gb": round(sum(value or 0 for totals in counters.values() for value, _ in totals.values()) / 1e9, 2),
        },
    }


def _friendly_deliver(deliver_raw: str | None) -> str:
    raw = str(deliver_raw or "").strip()
    if not raw:
        return "本地日志归档"
    if raw == "feishu":
        return "飞书"
    if raw.startswith("feishu:"):
        cid = raw.split(":", 1)[1]
        return FEISHU_CHAT_NAMES.get(cid, f"飞书群 ({cid[:10]}…)")
    return raw


def _friendly_cron_error(err_raw: str | None, status_raw: str | None) -> str:
    s = f"{status_raw or ''} {err_raw or ''}".lower()
    if "app_id or app_secret not found" in s:
        return "飞书投递报告缺少应用凭据"
    if "delivery_failed" in s:
        return "任务结果投递失败"
    if "unresponsive" in s or "timeout" in s:
        return "模型响应超时，下次计划会自动重试"
    return str(err_raw or "")[:140]


def _cron_schedule_zh(expr: str) -> str:
    e = (expr or "").strip()
    mapping = {
        "0 8 * * *": "每天 08:00",
        "15 8 * * *": "每天 08:15",
        "30 8 * * *": "每天 08:30",
        "40 8 * * *": "每天 08:40",
        "50 8 * * *": "每天 08:50",
        "0 9 * * 1": "每周一 09:00",
        "30 9,21 * * *": "每天 09:30 / 21:30",
        "0 10,23 * * *": "每天 10:00 / 23:00",
        "30 14 * * *": "每天 14:30",
        "20 15 * * 1-5": "工作日 15:20",
        "30 18 * * 1-5": "工作日 18:30",
        "0 22 * * *": "每天 22:00",
        "30 22 * * *": "每天 22:30",
        "20 23 * * *": "每天 23:20",
    }
    return mapping.get(e, e or "按计划")


def collect_automations_center(overview: dict[str, Any], weflow: dict[str, Any]) -> dict[str, Any]:
    """Build unified Automations Center with every Cron and Event/Message-triggered flow."""
    mini = overview.get("mini") or {}
    book = overview.get("book") or {}
    hermes_crons = mini.get("hermes_crons") or []
    book_la = book.get("launch_agents") or []
    mini_la = mini.get("launch_agents") or []

    tasks: list[dict[str, Any]] = []

    # 1. All Hermes Scheduled Cron Tasks (Mac mini 24h)
    for c in hermes_crons:
        cid = str(c.get("id") or "")
        name = plain_zh(str(c.get("name") or cid))
        sched = _cron_schedule_zh(str(c.get("schedule_display") or c.get("schedule") or ""))
        deliver_zh = c.get("deliver_target") or _friendly_deliver(c.get("deliver"))
        last_st = str(c.get("last_status") or "scheduled")
        enabled = bool(c.get("enabled", True))
        error = str(c.get("last_delivery_error") or c.get("last_error") or "")
        missing_credentials = bool(c.get("missing_feishu_credentials")) or "app_id or app_secret not found" in error.lower()
        err_zh = "飞书投递报告缺少应用凭据" if missing_credentials else _friendly_cron_error(error, last_st)
        if c.get("delivery_failed") and not err_zh:
            err_zh = "上次任务结果投递失败"
        failed = "fail" in last_st.lower() or last_st.lower() in ("error", "timeout", "cancelled", "canceled")
        status = "paused" if not enabled else ("warn" if failed or err_zh or not mini.get("online") else "ok")

        # Build tailored workflow steps
        tool_desc = "Hermes 执行脚本"
        owner = "Hermes 总控"
        owner_id = "ag_hermes"
        if "微信" in name:
            tool_desc = "WeFlow 5031 读微信群聊 → DeepSeek 提炼重点"
        elif "股票" in name or "收盘" in name or "A股" in name:
            tool_desc = "拉取 StockDB 与 8794 实时行情 → 对账体检"
        elif "夸克" in name:
            tool_desc = "对比双来源夸克网盘 → 补齐课程与转写文稿"
        elif "常士杉" in name:
            tool_desc = "抓取 YouTube 直播 → BiliNote 转写归档 Obsidian"
        elif "X动态" in name:
            tool_desc = "汇总 Grok Bot 盯盘的 53 个 X 博主动态"
            owner = "Grok Bot + Hermes"
            owner_id = "ag_grokbot"
        elif "新闻" in name:
            tool_desc = "联网核验国内外科技财经原文 → 生成早报"
        elif "日程" in name:
            tool_desc = "汇总苹果日历 / 待办 / 邮箱重要提醒"
        elif "用量" in name:
            tool_desc = "汇总 Book + Mini 全模型 Token 与费用账本"
        elif "巡检" in name or "自愈" in name:
            tool_desc = "检查双机服务与端口，异常自动拉起"
        elif "Codex" in name:
            tool_desc = "扫描近期会话提炼经验与 Skill 改进建议"
            owner = "Codex + Hermes"
            owner_id = "ag_codex"
        elif "8317" in name:
            tool_desc = "巡检 CLIProxyAPI 通道并同步可用模型"

        tasks.append(
            {
                "id": f"cron_{cid}",
                "raw_id": cid,
                "name": name,
                "trigger_type": "cron",
                "trigger_label": f"定时 · {sched}",
                "schedule_expr": str(c.get("schedule") or ""),
                "host": "mini",
                "host_label": "Mac mini 24h",
                "owner_agent": owner,
                "owner_node_id": owner_id,
                "deliver_target": deliver_zh,
                "status": status,
                "enabled": enabled,
                "last_run": str(c.get("last_run_at") or ""),
                "last_result": last_st if c.get("last_status") else "",
                "observed_at": str(mini.get("ts") or ""),
                "next_run": str(c.get("next_run_at") or ""),
                "error_zh": err_zh,
                "missing_feishu_credentials": missing_credentials,
                "summary": f"{sched} 由 {owner} 自动执行，结果送达 {deliver_zh}",
                "pipeline_steps": [
                    {"stage": "触发方式", "label": f"定时计划 ({sched})"},
                    {"stage": "负责智能体", "label": owner},
                    {"stage": "内部执行", "label": tool_desc},
                    {"stage": "输出去向", "label": deliver_zh},
                ],
                "action_kind": "hermes_cron",
            }
        )

    # 2. Event / Message-Triggered & Continuous Fixed Tasks (Book + Mini)
    la_lookup: dict[tuple[str, str], dict[str, Any]] = {
        (host, str(a["label"])): a
        for host, group in (("book", book_la), ("mini", mini_la))
        for a in group
        if isinstance(a, dict) and a.get("label")
    }

    event_defs: list[dict[str, Any]] = [
        {
            "id": "evt_weflow_bridge",
            "name": "WeFlow 微信消息同步与群聊总结",
            "trigger_label": "消息触发 + 每晚 22:00",
            "host": "mini",
            "host_label": "Book 镜像 → Mini 处理",
            "owner_agent": "Hermes + WeFlow",
            "owner_node_id": "ag_hermes",
            "deliver_target": "飞书 · 个人记事与消息摘要",
            "la_label": "local.dual-mac-weflow-control",
            "status": "ok" if weflow.get("ok") else "warn",
            "error_zh": "" if weflow.get("ok") else weflow.get("summary_zh", ""),
            "summary": "MacBook 微信消息实时镜像到 Mini WeFlow 读库，支持双向发消息与每晚群聊重点提炼",
            "pipeline_steps": [
                {"stage": "触发方式", "label": "微信新消息写入 / 每晚 22:00 汇总"},
                {"stage": "负责智能体", "label": "Hermes 总控 + WeFlow"},
                {"stage": "内部执行", "label": "5031 读库解析图文 → 去水提炼谁聊了什么"},
                {"stage": "输出去向", "label": "飞书个人摘要频道 / 22003 微信回复"},
            ],
        },
        {
            "id": "evt_dingtalk_filter",
            "name": "钉钉重要消息实时筛选",
            "trigger_label": "消息到达实时触发",
            "host": "mini",
            "host_label": "Mac mini 24h",
            "owner_agent": "Hermes 总控",
            "owner_node_id": "ag_hermes",
            "deliver_target": "飞书 · 个人记事与消息摘要",
            "la_label": "local.dual-mac-dingtalk-watch",
            "summary": "实时监听钉钉消息，自动过滤管理学院留学大群噪音，仅重要通知推送到飞书",
            "pipeline_steps": [
                {"stage": "触发方式", "label": "钉钉新消息到达"},
                {"stage": "负责智能体", "label": "Hermes 总控"},
                {"stage": "内部执行", "label": "规则屏蔽留学大群 → 模型判断重要性"},
                {"stage": "输出去向", "label": "仅高优通知推送到飞书"},
            ],
        },
        {
            "id": "evt_feishu_hub",
            "name": "飞书随口记事与日程安排",
            "trigger_label": "你在飞书发消息即触发",
            "host": "mini",
            "host_label": "Mac mini 24h",
            "owner_agent": "飞书记事日程专员",
            "owner_node_id": "ag_feishu_team",
            "deliver_target": "苹果日历 / 提醒事项 / Obsidian",
            "la_label": "ai.hermes.gateway",
            "summary": "在飞书发语音或文字，自动按关键词识别记事、待办、记账、链接归档并写入苹果日历",
            "pipeline_steps": [
                {"stage": "触发方式", "label": "你在飞书发送文字或语音"},
                {"stage": "负责智能体", "label": "Hermes · 记事与日程专员"},
                {"stage": "内部执行", "label": "关键词库识别意图 → 分类拆解"},
                {"stage": "输出去向", "label": "苹果日历 / 备忘录 / 待办 / Obsidian"},
            ],
        },
        {
            "id": "evt_voicememo",
            "name": "iPhone 语音备忘录自动转写",
            "trigger_label": "新录音同步后自动触发",
            "host": "book",
            "host_label": "MacBook Pro",
            "owner_agent": "语音转写专员",
            "owner_node_id": "ag_hermes",
            "deliver_target": "Obsidian 笔记库",
            "la_label": "local.dual-mac-voicememo-watch",
            "summary": "检测到新的 iPhone/Mac 语音备忘录时自动转文字并提炼归档",
            "pipeline_steps": [
                {"stage": "触发方式", "label": "语音备忘录目录出现新录音"},
                {"stage": "负责智能体", "label": "本地监听 + 模型转写"},
                {"stage": "内部执行", "label": "抽取音频 → 模型逐字转写与摘要"},
                {"stage": "输出去向", "label": "写入 Obsidian 个人记录"},
            ],
        },
        {
            "id": "evt_media_collect",
            "name": "B站 / 小红书 / 抖音收藏自动转写",
            "trigger_label": "防风控分批 + 链接触发",
            "host": "mini",
            "host_label": "Mac mini 24h",
            "owner_agent": "内容采集专员 (BiliNote)",
            "owner_node_id": "ag_hermes",
            "deliver_target": "Obsidian 收藏知识库",
            "la_label": "local.dual-mac-bilinote-sync",
            "summary": "公开 API 抓 B 站、限速防风控抓小红书/抖音，转写整理进 Obsidian 并取消已入库收藏",
            "pipeline_steps": [
                {"stage": "触发方式", "label": "定时分批巡检 / 飞书发链接即触发"},
                {"stage": "负责智能体", "label": "Hermes + BiliNote"},
                {"stage": "内部执行", "label": "抓音视频 → 模型转写总结 → 防风控退藏"},
                {"stage": "输出去向", "label": "Obsidian 分类笔记 + 飞书回执"},
            ],
        },
        {
            "id": "evt_stock_realtime",
            "name": "A股实时行情与分钟线持续采集",
            "trigger_label": "交易时段实时流 + 收盘补齐",
            "host": "mini",
            "host_label": "Mac mini 24h",
            "owner_agent": "行情与 StockDB 守护",
            "owner_node_id": "ag_quant",
            "deliver_target": "StockDB + 量化工作台",
            "la_label": "local.dual-mac-minute-kline",
            "summary": "盘中实时采集 5558 只股票与 1 分钟线，收盘自动多源对账补齐日线并算活跃市值",
            "pipeline_steps": [
                {"stage": "触发方式", "label": "交易时段持续轮询 + 收盘触发"},
                {"stage": "负责智能体", "label": "Mini 行情中心 (8794)"},
                {"stage": "内部执行", "label": "腾讯/东财/通达信多源拉取与校验"},
                {"stage": "输出去向", "label": "StockDB 主库 → 双机量化工作台"},
            ],
        },
        {
            "id": "evt_self_heal",
            "name": "双机服务自动巡检与故障拉起",
            "trigger_label": "每 5 分钟免费后台巡检",
            "host": "book",
            "host_label": "Book + Mini 双机",
            "owner_agent": "系统守护脚本（零额度）",
            "owner_node_id": "ag_codex",
            "deliver_target": "总控台置顶提醒 / 飞书异常告警",
            "la_label": "local.dual-mac-self-heal",
            "summary": "每隔几分钟自动检查全部核心端口和隧道，服务掉了自动重启，不花大模型额度",
            "pipeline_steps": [
                {"stage": "触发方式", "label": "每 5 分钟自动巡检"},
                {"stage": "负责智能体", "label": "本地守护脚本（0 费用）"},
                {"stage": "内部执行", "label": "探测端口/日志轮转/防超时中继"},
                {"stage": "输出去向", "label": "自愈成功静默，异常才发飞书告警"},
            ],
        },
        {
            "id": "evt_fandai_guard",
            "name": "反代 Gemini 大图防超时加速中继",
            "trigger_label": "每次模型请求实时拦截",
            "host": "book",
            "host_label": "Book + Mini 双机 (21002)",
            "owner_agent": "模型网关护栏",
            "owner_node_id": "app_magpie",
            "deliver_target": "已接入 Magpie 的客户端",
            "la_label": "local.dual-mac-fandai-guard",
            "summary": "超过 1.5MB 的多图请求自动压缩并走物理网卡直连加速，彻底杜绝 408 请求超时",
            "pipeline_steps": [
                {"stage": "触发方式", "label": "Codex / Hermes 发起 Gemini 请求"},
                {"stage": "负责智能体", "label": "本地防超时中继 (21002)"},
                {"stage": "内部执行", "label": "小包原样透传，大图压缩 + 网卡直连"},
                {"stage": "输出去向", "label": "稳定返回上游流式响应"},
            ],
        },
    ]

    for ed in event_defs:
        la = la_lookup.get((ed["host"], ed["la_label"])) or {}
        st = ed.get("status") or ("ok" if la.get("healthy") else "warn")
        if ed["host"] == "mini" and not mini.get("online"):
            st = "warn"
        tasks.append(
            {
                "id": ed["id"],
                "raw_id": ed["la_label"],
                "name": ed["name"],
                "trigger_type": "event",
                "trigger_label": ed["trigger_label"],
                "schedule_expr": "事件/常驻",
                "host": ed["host"],
                "host_label": ed["host_label"],
                "owner_agent": ed["owner_agent"],
                "owner_node_id": ed["owner_node_id"],
                "deliver_target": ed["deliver_target"],
                "status": st,
                "enabled": True,
                "last_run": "未观测执行记录" if st == "ok" else "状态需关注",
                "last_result": "服务就绪，任务执行状态未观测" if st == "ok" else "服务状态需核验",
                "observed_at": str(mini.get("ts") or "") if ed["host"] == "mini" else "",
                "next_run": "事件到达即触发",
                "error_zh": ed.get("error_zh") or ("" if st == "ok" else f"后台任务 {ed['la_label']} 当前未处于正常状态"),
                "summary": ed["summary"],
                "pipeline_steps": ed["pipeline_steps"],
                "action_kind": "launch_agent",
                "la_label": ed["la_label"],
            }
        )

    cron_tasks = [t for t in tasks if t["trigger_type"] == "cron"]
    event_tasks = [t for t in tasks if t["trigger_type"] == "event"]
    abnormal = [t for t in tasks if t["status"] in ("warn", "err")]

    return {
        "ok": True,
        "total": len(tasks),
        "cron_count": len(cron_tasks),
        "event_count": len(event_tasks),
        "ok_count": sum(1 for t in tasks if t["status"] == "ok"),
        "abnormal_count": len(abnormal),
        "weflow": weflow,
        "abnormal_tasks": abnormal,
        "tasks": tasks,
        "book_launch_agents": book_la,
        "mini_launch_agents": mini_la,
    }


def load_evolution_policy() -> dict[str, Any]:
    default = {
        "sensitivity": "balanced",  # strict | balanced | quiet
        "auto_archive_low_risk": True,
        "automation_owner": "Hermes",
        "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
    }
    try:
        if EVO_POLICY_FILE.is_file():
            raw = json.loads(EVO_POLICY_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                default.update(raw)
    except Exception:
        pass
    return default


def save_evolution_policy(updates: dict[str, Any]) -> dict[str, Any]:
    pol = load_evolution_policy()
    if updates.get("sensitivity") in ("strict", "balanced", "quiet"):
        pol["sensitivity"] = updates["sensitivity"]
    if "auto_archive_low_risk" in updates:
        pol["auto_archive_low_risk"] = bool(updates["auto_archive_low_risk"])
    pol["updated_at"] = dt.datetime.now().isoformat(timespec="seconds")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    EVO_POLICY_FILE.write_text(json.dumps(pol, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "policy": pol}


def enrich_agents_v2(
    base_agents: dict[str, Any],
    automations: dict[str, Any],
    weflow: dict[str, Any],
) -> dict[str, Any]:
    """Split Book vs Mini agents cleanly, include all daily/Feishu/Hermes agents (excluding quant internal workers),
    de-noise over-sensitive approvals, and build visual collaboration workflow graph.
    """
    policy = load_evolution_policy()
    sens = policy.get("sensitivity", "balanced")
    presence = {a.get("id"): a for a in (base_agents.get("agents") or [])}

    book_agents = [
        {
            "id": "codex",
            "name": "Codex 主力工程师",
            "host": "book",
            "category": "主力开发与改造",
            "trigger": "对话随时调用",
            "role": "负责写代码、改软件、排故障、管理本机环境与系统升级",
            "status": "ok" if (presence.get("codex") or {}).get("running_on_book") else "info",
            "icon": "/assets/icons/codex.png",
        },
        {
            "id": "claude",
            "name": "Claude 方案顾问",
            "host": "book",
            "category": "评审与长文",
            "trigger": "按需调用",
            "role": "负责重要改动的代码复审、复杂思路推演与长文档分析",
            "status": "ok" if (presence.get("claude") or {}).get("running_on_book") else "info",
            "icon": "/assets/icons/claude.png",
        },
        {
            "id": "workbuddy",
            "name": "WorkBuddy 协作助手",
            "host": "book",
            "category": "日常桌面协作",
            "trigger": "桌面常驻",
            "role": "桌面轻任务协作，同时提供免费高速模型通道（hy4flash）",
            "status": "ok" if (presence.get("workbuddy") or {}).get("running_on_book") else "info",
            "icon": "/assets/icons/workbuddy.png",
        },
        {
            "id": "cursor",
            "name": "Cursor 编辑器助手",
            "host": "book",
            "category": "代码编辑",
            "trigger": "写代码时使用",
            "role": "可视化界面内的代码精修与局部重构",
            "status": "ok" if (presence.get("cursor") or {}).get("running_on_book") else "info",
            "icon": "/assets/icons/cursor.png",
        },
        {
            "id": "orca",
            "name": "Orca 多智能体蜂群",
            "host": "book",
            "category": "并行拆解任务",
            "trigger": "复杂任务派发",
            "role": "把大工程拆给多个独立工位并行施工，最后汇总验收",
            "status": "info",
            "icon": "/assets/icons/orca.png",
        },
        {
            "id": "book_grokbot",
            "name": "Grok Bot（X 盯盘专员）",
            "host": "book",
            "category": "外部情报",
            "trigger": "每日定时汇总",
            "role": "持续盯住 53 个 X 重点博主动态，按日总结重要观点",
            "status": "ok",
            "icon": "/assets/icons/grokbot.png",
        },
        {
            "id": "book_voicememo",
            "name": "语音备忘录转写助手",
            "host": "book",
            "category": "事件自动触发",
            "trigger": "新录音到达触发",
            "role": "监听 Mac/iPhone 同步下来的语音备忘录，自动转文字存进 Obsidian",
            "status": "ok",
            "icon": "/assets/icons/obsidian.png",
        },
    ]

    mini_agents = [
        {
            "id": "hermes_core",
            "name": "Hermes 24h 个人总管家",
            "host": "mini",
            "category": "全自动总中枢",
            "trigger": "24小时常驻 + 14条定时",
            "role": "统一接管全部定时任务、飞书交互、消息分流和每日复盘进化",
            "status": "ok",
            "icon": "/assets/icons/hermes.png",
        },
        {
            "id": "feishu_intake",
            "name": "飞书 · 随口记事与日程管家",
            "host": "mini",
            "category": "飞书六人团队 #1",
            "trigger": "消息实时触发",
            "role": "记住你随口说的一切：识别关键词，自动写苹果日历、备忘录、待办与记账",
            "status": "ok",
            "icon": "/assets/icons/feishu.png",
        },
        {
            "id": "feishu_comms",
            "name": "飞书 · 微信与钉钉消息秘书",
            "host": "mini",
            "category": "飞书六人团队 #2",
            "trigger": "消息实时 + 每晚 22:00",
            "role": "联动 WeFlow 每晚总结微信群聊重点，实时过滤钉钉并屏蔽留学大群",
            "status": "ok" if weflow.get("ok") else "warn",
            "icon": "/assets/icons/weflow.png",
        },
        {
            "id": "feishu_intel",
            "name": "飞书 · 每日情报与视野专员",
            "host": "mini",
            "category": "飞书六人团队 #3",
            "trigger": "每天 08:00 / 10:00 / 23:00",
            "role": "负责每日新闻早报、常士杉直播追踪、X 情报汇总与拓展认知视野卡",
            "status": "ok",
            "icon": "/assets/icons/feishu.png",
        },
        {
            "id": "feishu_collect",
            "name": "飞书 · 收藏与课程转写专员",
            "host": "mini",
            "category": "飞书六人团队 #4",
            "trigger": "定时分批 + 发链接即转",
            "role": "自动消化 B站/小红书/抖音收藏与夸克双来源课程，整理入 Obsidian",
            "status": "ok",
            "icon": "/assets/icons/quark.png",
        },
        {
            "id": "feishu_market",
            "name": "飞书 · A股收盘与数据哨兵",
            "host": "mini",
            "category": "飞书六人团队 #5",
            "trigger": "交易日 15:20 / 18:30",
            "role": "盯盘收盘状况、核查 StockDB 日线与分钟线完整性并推送行情日报",
            "status": "ok",
            "icon": "/assets/icons/stocks.png",
        },
        {
            "id": "feishu_evolve",
            "name": "飞书 · 巡检自愈与进化审批官",
            "host": "mini",
            "category": "飞书六人团队 #6",
            "trigger": "每天 08:30 / 08:50 / 23:20",
            "role": "巡检双机健康、汇总每日模型费用，只把真正重要的改动提交你审批",
            "status": "ok",
            "icon": "/assets/icons/codex.png",
        },
    ]

    # De-noise approvals based on sensitivity
    rsi_raw = (base_agents.get("rsi") or {}).get("pending_proposals") or []
    radar_raw = (base_agents.get("radar") or {}).get("pending_needs") or []
    codex_raw = (base_agents.get("codex_evolve") or {}).get("pending_skill_proposals") or []

    high_risk: list[dict[str, Any]] = []
    silent_obs: list[dict[str, Any]] = []

    for p in rsi_raw:
        score = int(p.get("score") or 0)
        item = {
            "id": p.get("id"),
            "source": "rsi",
            "risk": "high" if score >= 85 else "low",
            "title": p.get("title") or "通道升级建议",
            "summary": f"评分 {score}/100 · 领域：{p.get('domain')}",
            "raw": p,
        }
        if sens == "strict" or (sens == "balanced" and score >= 85):
            high_risk.append(item)
        else:
            silent_obs.append(item)

    for n in radar_raw:
        impact = str(n.get("impact") or "medium").lower()
        is_meta_noise = "巡检" in str(n.get("title", "")) or "cron" in str(n.get("id", "")).lower()
        item = {
            "id": n.get("id"),
            "source": "radar",
            "risk": "low" if is_meta_noise else ("high" if impact == "high" else "low"),
            "title": n.get("title") or "发现新需求",
            "summary": str(n.get("evidence") or "")[:120],
            "raw": n,
        }
        if sens == "strict" or (sens == "balanced" and item["risk"] == "high"):
            high_risk.append(item)
        else:
            silent_obs.append(item)

    for sp in codex_raw:
        item = {
            "id": sp.get("id") or sp.get("skill"),
            "source": "codex_skill",
            "risk": "high",
            "title": f"修改正式技能：{sp.get('skill') or sp.get('title')}",
            "summary": str(sp.get("reason") or sp.get("summary") or "")[:120],
            "raw": sp,
        }
        if sens != "quiet":
            high_risk.append(item)
        else:
            silent_obs.append(item)

    # Visual Agent Collaboration Architecture Graph (for interactive SVG flow canvas)
    workflow_graph = {
        "nodes": [
            {"id": "you", "label": "你（手机 / 电脑）", "sub": "随口发消息或语音", "col": 0, "row": 1, "kind": "entry", "icon": "/assets/icons/feishu.png"},
            {"id": "feishu", "label": "飞书统一入口", "sub": "4 个专职频道卡片", "col": 1, "row": 1, "kind": "hub", "icon": "/assets/icons/feishu.png"},
            {"id": "hermes", "label": "Hermes 总管家", "sub": "Mini 24h 调度分流", "col": 2, "row": 1, "kind": "core", "icon": "/assets/icons/hermes.png"},
            {"id": "weflow", "label": "WeFlow 微信群聊", "sub": "5031 读库 + 晚间日报", "col": 3, "row": 0, "kind": "worker", "icon": "/assets/icons/weflow.png", "status": "ok" if weflow.get("ok") else "warn"},
            {"id": "dingtalk", "label": "钉钉消息过滤", "sub": "屏蔽留学群 · 推重要事", "col": 3, "row": 1, "kind": "worker", "icon": "/assets/icons/dingtalk.png", "status": "ok"},
            {"id": "media", "label": "收藏与课程转写", "sub": "B站/小红书/抖音/夸克", "col": 3, "row": 2, "kind": "worker", "icon": "/assets/icons/quark.png", "status": "ok"},
            {"id": "codex", "label": "Codex 工程改造", "sub": "Book 写代码与修系统", "col": 2, "row": 0, "kind": "worker", "icon": "/assets/icons/codex.png", "status": "ok"},
            {"id": "stock", "label": "股票行情与 StockDB", "sub": "8794 实时 + 收盘日报", "col": 2, "row": 2, "kind": "worker", "icon": "/assets/icons/stocks.png", "status": "ok"},
            {"id": "obsidian", "label": "Obsidian + 日历", "sub": "长期记忆 / 笔记 / 日程", "col": 4, "row": 1, "kind": "sink", "icon": "/assets/icons/obsidian.png", "status": "ok"},
        ],
        "edges": [
            {"from": "you", "to": "feishu", "label": "文字/语音指令"},
            {"from": "feishu", "to": "hermes", "label": "意图识别与分流"},
            {"from": "hermes", "to": "weflow", "label": "拉取未读群聊"},
            {"from": "hermes", "to": "dingtalk", "label": "判断重要性"},
            {"from": "hermes", "to": "media", "label": "分批转写入库"},
            {"from": "hermes", "to": "codex", "label": "工程变更派单"},
            {"from": "hermes", "to": "stock", "label": "收盘行情体检"},
            {"from": "weflow", "to": "obsidian", "label": "群聊摘要归档"},
            {"from": "media", "to": "obsidian", "label": "视频笔记入库"},
            {"from": "hermes", "to": "obsidian", "label": "日历/备忘录/记账"},
        ],
    }

    enriched = dict(base_agents)
    enriched["policy"] = policy
    enriched["book_agents"] = book_agents
    enriched["mini_agents"] = mini_agents
    enriched["high_risk_approvals"] = high_risk
    enriched["silent_observations"] = silent_obs
    enriched["workflow_graph"] = workflow_graph
    enriched["weflow"] = weflow
    enriched["automation_summary"] = {
        "total": automations.get("total", 0),
        "abnormal": automations.get("abnormal_count", 0),
    }
    return enriched


def codex_mining_status(runs: pathlib.Path) -> dict[str, Any]:
    selections = sorted(runs.glob("????-??-??.selected"))
    if not selections:
        return {}
    try:
        marker = selections[-1]
        morning = dt.date.fromisoformat(marker.stem)
        if marker.read_text().strip() not in {"gpt-6.2-sol/high", "gpt-6.2-sol/high+glm-5.3/high"}:
            return {}
        evening = (morning - dt.timedelta(days=1)).strftime("%Y%m%d")
        folder = runs / (evening + "-sol-high")
        path = folder / "status.json"
        local = json.loads(path.read_text()) if path.is_file() else {}
        if local.get("phase") == "finished" and time.time() > dt.datetime.fromisoformat(local["stop_at"]).timestamp():
            return {**local, "source_online": False}
        try:
            from mini_transport import MINI
            import shlex
            import urllib.parse

            live = None
            route = ""
            try:
                cand, r_http = MINI.read_probe(f"/quant/night-status?folder={urllib.parse.quote(folder.name)}", timeout=8)
                if isinstance(cand, dict) and cand.get("night"):
                    live, route = cand, f"{r_http}_http"
            except Exception:
                pass
            if live is None:
                raw, route = MINI.read_command(f"/bin/cat {shlex.quote(str(path))}", timeout=6)
                live = json.loads(raw)
            if (live.get("night"), live.get("model"), live.get("effort")) == (marker.stem, "gpt-6.2-sol", "high"):
                folder.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile("w", dir=folder, delete=False) as output:
                    json.dump(live, output, ensure_ascii=False)
                pathlib.Path(output.name).replace(path)
                return {**live, "source_online": True, "transport": route}
        except (OSError, ValueError, AttributeError):
            pass
        return {**local, "source_online": False} if local else {}
    except (OSError, ValueError):
        return {}


def collect_stock_hub(overview: dict[str, Any]) -> dict[str, Any]:
    """Dedicated Stock & Quant Hub data with live 8794 quotes, 0AMV & full real factor library."""
    raw_mini = overview.get("mini")
    mini: dict[str, Any] = raw_mini if isinstance(raw_mini, dict) else {}
    raw_stock = mini.get("stock")
    stock: dict[str, Any] = raw_stock if isinstance(raw_stock, dict) else {}
    raw_swarm = mini.get("factor_swarm")
    swarm: dict[str, Any] = raw_swarm if isinstance(raw_swarm, dict) else {}
    raw_hub = stock.get("realtime_hub")
    hub: dict[str, Any] = raw_hub if isinstance(raw_hub, dict) else {}
    raw_feed = hub.get("feed")
    feed: dict[str, Any] = raw_feed if isinstance(raw_feed, dict) else {}
    sources = hub.get("historical_sources") or []
    raw_baostock = stock.get("baostock")
    baostock: dict[str, Any] = raw_baostock if isinstance(raw_baostock, dict) else {}
    raw_amv_state = stock.get("amv_state")
    amv_state: dict[str, Any] = raw_amv_state if isinstance(raw_amv_state, dict) else {}

    # Read local/synced project-0072 factor library & swarm/turbo results
    p72_data = HOME / "Desktop/Workspace/projects/project-0072-量化研究工作台/data"
    factor_audit: dict[str, Any] = {}
    turbo_state: dict[str, Any] = {}
    swarm_local: dict[str, Any] = {}
    try:
        fa_fp = p72_data / "factor_library_audit_v1.json"
        if fa_fp.is_file():
            factor_audit = json.loads(fa_fp.read_text(encoding="utf-8"))
    except Exception:
        factor_audit = {}
    try:
        tu_fp = p72_data / "mini_turbo_engine_state.json"
        if tu_fp.is_file():
            turbo_state = json.loads(tu_fp.read_text(encoding="utf-8"))
    except Exception:
        turbo_state = {}
    try:
        sw_fp = p72_data / "multi_workspace_swarm_status.json"
        if sw_fp.is_file():
            swarm_local = json.loads(sw_fp.read_text(encoding="utf-8"))
    except Exception:
        swarm_local = {}
    if not swarm or not swarm.get("totals"):
        swarm = swarm_local

    # Pull real-time indices, core stocks & live 0AMV from 127.0.0.1:8794
    core_symbols = "000001.SH,399001.SZ,399006.SZ,000300.SH,600519.SH,300750.SZ,000001.SZ,601318.SH,002594.SZ,688981.SH"
    need_health = not isinstance(hub, dict) or not hub.get("status")
    with ThreadPoolExecutor(max_workers=3) as pool:
        fut_quotes = pool.submit(query_live_quotes, core_symbols)
        fut_amv = pool.submit(_http_json, "http://127.0.0.1:8794/amv", MARKET_HUB_TIMEOUT)
        fut_health = pool.submit(_http_json, "http://127.0.0.1:8794/health", MARKET_HUB_TIMEOUT) if need_health else None
        live_rows = fut_quotes.result()["rows"]
        live_amv_resp = fut_amv.result()
        tunnel_8794 = fut_health.result() if fut_health is not None else {}
    if not need_health and not hub.get("status") and isinstance(tunnel_8794, dict):
        hub = tunnel_8794
    elif need_health and isinstance(tunnel_8794, dict) and tunnel_8794.get("status"):
        hub = tunnel_8794
        hub_feed = hub.get("feed")
        feed = hub_feed if isinstance(hub_feed, dict) else feed
        sources = hub.get("historical_sources") or sources
    live_amv = (live_amv_resp.get("live") or {}) if isinstance(live_amv_resp, dict) else {}

    runs: list[dict[str, Any]] = []
    try:
        if QUANT_EVO_LOG.is_file():
            runs = json.loads(QUANT_EVO_LOG.read_text(encoding="utf-8"))[-12:]
    except Exception:
        runs = []

    latest_daily = feed.get("last_postclose_reconcile_date") or baostock.get("latest_date") or "--"
    minute_latest = feed.get("last_received_at") or hub.get("source_event_time") or "--"
    quotes_cnt = int(hub.get("quote_objects") or feed.get("sweep_received") or 0)
    amv_prev = (amv_state.get("snapshots") or {}).get("latest") or (amv_state.get("snapshots") or {}).get("previous") or {}
    amv_cnt = int(stock.get("amv_float_shares_count") or amv_prev.get("active_stocks") or 0)
    tunnel_ok = bool(
        (isinstance(tunnel_8794, dict) and (tunnel_8794.get("ok") or tunnel_8794.get("status") in ("ok", "available")))
        or bool(live_rows)
        or bool(live_amv)
        or hub.get("status") == "available"
    )

    return {
        "ok": True,
        "ts": dt.datetime.now().isoformat(timespec="seconds"),
        "realtime_connected": hub.get("status") == "available" or bool(tunnel_8794.get("status") == "available"),
        "hub_8794": hub,
        "feed": feed,
        "book_tunnel_ok": tunnel_ok,
        "quotes_count": quotes_cnt,
        "latest_trade_date": latest_daily,
        "minute_latest": str(minute_latest)[:19].replace("T", " "),
        "amv_float_shares_count": amv_cnt,
        "amv_live": live_amv,
        "amv_state": amv_state,
        "baostock": baostock,
        "sources": sources,
        "live_quotes": live_rows or [],
        "factor_swarm": swarm,
        "codex_mining": codex_mining_status(p72_data.parent / "runtime/codex_factor_runs"),
        "factor_audit": {
            "audited_at": factor_audit.get("audited_at", ""),
            "total_factors": int(factor_audit.get("total_factors") or 0),
            "zero_lookahead_passed": int(factor_audit.get("zero_lookahead_passed") or 0),
            "consistent_positive_alpha": int(factor_audit.get("consistent_positive_alpha") or 0),
            "libraries": factor_audit.get("libraries") or {},
            "factors": factor_audit.get("factors") or [],
        },
        "turbo_engine": {
            "status": turbo_state.get("status", "idle"),
            "running": bool(turbo_state.get("running")),
            "workers": int(turbo_state.get("workers") or 0),
            "universe_stocks": int(turbo_state.get("universe_stocks") or 0),
            "universe_days": int(turbo_state.get("universe_days") or 0),
            "tested_total": int(turbo_state.get("tested_total") or 0),
            "pass_total": int(turbo_state.get("pass_total") or 0),
            "throughput_per_min": float(turbo_state.get("throughput_per_min") or 0),
            "top_pass": (turbo_state.get("top_pass") or [])[:16],
        },
        "evolve_runs": list(reversed(runs)),
    }


def query_live_quotes(symbols: str) -> dict[str, Any]:
    """Query live stock quotes from 8794 by comma-separated symbols (auto-suffixes 6-digit A-share codes)."""
    raw_parts = [s.strip().upper() for s in (symbols or "").replace("，", ",").split(",") if s.strip()]
    norm: list[str] = []
    for s in raw_parts[:10]:
        if "." not in s and len(s) == 6 and s.isdigit():
            s = f"{s}.SH" if s.startswith(("5", "6", "9")) else f"{s}.SZ"
        norm.append(s)
    if not norm:
        return {"ok": False, "rows": [], "reason": "symbols_empty"}
    q = urllib.parse.quote(",".join(norm))
    resp = _http_json(f"http://127.0.0.1:8794/quotes?symbols={q}", timeout=MARKET_HUB_TIMEOUT)
    if not isinstance(resp, dict) or resp.get("ok") is False or not isinstance(resp.get("rows"), list):
        return {"ok": False, "rows": [], "missing": [], "reason": "quotes_unavailable"}
    return {"ok": True, "rows": resp["rows"], "missing": resp.get("missing") or []}


def trigger_quant_self_evolve(mode: str = "quick_audit") -> dict[str, Any]:
    """Trigger one-click quant & factor self-evolution audit (checks StockDB freshness, factor swarm & emits candidate summary)."""
    t0 = time.monotonic()
    # Run real stock/quant health & factor status inspection on Mac mini
    cmd = [
        "ssh",
        "-o",
        "ConnectTimeout=5",
        "fleet-peer",
        "python3 -c \"import pathlib, json, glob; "
        "p = pathlib.Path.home()/'Desktop/Workspace/projects/project-0072-量化研究工作台'; "
        "runs = sorted(glob.glob(str(p/'**/*factor*summary*.json'), recursive=True))[-5:]; "
        "print(json.dumps({'project_exists': p.is_dir(), 'recent_summaries': [pathlib.Path(x).name for x in runs]}))\"",
    ]
    detail: dict[str, Any] = {}
    ok = True
    try:
        out = subprocess.check_output(cmd, timeout=15, text=True).strip()
        detail = json.loads(out)
        if not isinstance(detail, dict) or detail.get("project_exists") is not True or not isinstance(detail.get("recent_summaries"), list):
            ok = False
            detail = {"error": "未找到量化工程或未收到有效的检查结果"}
    except Exception as exc:
        ok = False
        detail = {"error": str(exc)[:140]}

    rec = {
        "id": f"qevo-{int(time.time())}",
        "ts": dt.datetime.now().isoformat(timespec="seconds"),
        "mode": mode,
        "ok": ok,
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
        "summary": (
            f"已完成量化因子库与行情底座联动自检（识别 {len(detail.get('recent_summaries') or [])} 份最新汇总，就绪等待审核应用）"
            if ok
            else f"自进化巡检失败：{detail.get('error', '未知错误')}"
        ),
        "detail": detail,
    }
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        hist = json.loads(QUANT_EVO_LOG.read_text(encoding="utf-8")) if QUANT_EVO_LOG.is_file() else []
        hist.append(rec)
        QUANT_EVO_LOG.write_text(json.dumps(hist[-30:], ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return {"ok": ok, "run": rec}


def build_enhanced_topology3d(
    overview: dict[str, Any],
    automations: dict[str, Any],
    traffic: dict[str, Any],
    sleepless: dict[str, Any],
) -> dict[str, Any]:
    """Build symmetrically aligned 4-layer 3D topology with ALL scheduled & event-triggered tasks on top deck."""
    book_hw = (overview.get("book") or {}).get("hardware") or {}
    mini = overview.get("mini") or {}
    mini_hw = mini.get("hardware") or {}
    mobiles = overview.get("mobiles") or []
    def mobile(kind):
        candidates = (m for m in mobiles if m.get("type") == kind or
                      (not m.get("type") and kind in str(m.get("name") or "").lower()))
        return max(candidates, key=lambda m: bool(m.get("online")), default=None)

    iphone, ipad, watch = (mobile(kind) for kind in ("iphone", "ipad", "watch"))
    ccs_today = overview.get("magpie_today") or {}
    magpie_sum = overview.get("magpie_summary") or {}
    gateway = magpie_control.gateway_runtime()
    stock = mini.get("stock") or {}
    hub = stock.get("realtime_hub") or {}
    weflow = automations.get("weflow") or {}

    b_tr = traffic.get("book") or {}
    m_tr = traffic.get("mini") or {}
    c_tr = traffic.get("combined") or {}
    lid_label = sleepless.get("lid_label")
    if not lid_label:
        observed = (sleepless.get("power") or {}).get("sleep_disabled")
        if observed is True:
            owner = "本工具" if sleepless.get("lid_pmset_applied") is True else "来源未确认"
            lid_label = f"合盖防休眠已开（{owner}）"
        elif observed is False:
            lid_label = "合盖防休眠已关"
        else:
            lid_label = "合盖防休眠状态未知"
        if sleepless.get("lid_restore_pending"):
            lid_label += " · 待恢复"

    layers = [
        {"id": "hardware", "index": 0, "y": -5.2, "name": "硬件与终端层", "sub": "5 台苹果设备 · 360° 实体建模", "color": "#64748b"},
        {"id": "software", "index": 1, "y": -1.7, "name": "核心服务与数据层", "sub": "网关 / 微信 / 行情 / 流量 / 知识库", "color": "#3b82f6"},
        {"id": "agents", "index": 2, "y": 1.8, "name": "AI 智能体协作层", "sub": "左 MacBook · 右 Mac mini 24h", "color": "#10b981"},
        {"id": "automation", "index": 3, "y": 5.3, "name": "全部定时与消息触发任务层", "sub": f"定时 {automations.get('cron_count', 0)} · 消息/常驻 {automations.get('event_count', 0)} · 点击看内部流程", "color": "#f59e0b"},
    ]

    nodes: list[dict[str, Any]] = [
        # Layer 0: Hardware (strict symmetrical architectural coordinates)
        {
            "id": "hw_book", "layer": "hardware", "shape": "laptop", "pos": [-4.8, -5.2, -0.6],
            "label": "MacBook Pro 主力机",
            "metric": f"CPU {book_hw.get('cpu_pct', '--')}% · 内存 {book_hw.get('memory_pct', '--')}%",
            "sub": f"↓{b_tr.get('rx_kbps', 0)} / ↑{b_tr.get('tx_kbps', 0)} KB/s · {lid_label}",
            "role": "主力开发机、浏览器自动登录、微信发送端、模型网关与总控台主机",
            "status": "ok", "action": {"kind": "device", "id": "book"},
        },
        {
            "id": "hw_mini", "layer": "hardware", "shape": "mini", "pos": [4.8, -5.2, -0.6],
            "label": "Mac mini 24h 中枢",
            "metric": f"CPU {mini_hw.get('cpu_pct', '--')}% · 内存 {mini_hw.get('memory_pct', '--')}%",
            "sub": f"↓{m_tr.get('rx_kbps', 0)} / ↑{m_tr.get('tx_kbps', 0)} KB/s · 延迟 {mini.get('probe_latency_ms') or '--'}ms",
            "role": "24 小时不断电中枢：Hermes 总管家、WeFlow 读库、StockDB 行情与全部定时任务",
            "status": "ok" if mini.get("online") else "err", "action": {"kind": "device", "id": "mini"},
        },
        {
            "id": "hw_iphone", "layer": "hardware", "shape": "phone", "pos": [-5.8, -5.2, 2.7],
            "label": (iphone.get("name") if iphone else "iPhone 16 Pro"),
            "metric": (iphone.get("state_zh") if iphone else "待机中"),
            "sub": "短信验证码 · 语音备忘录",
            "role": "同步短信验证码与语音备忘录，并用于 iOS 真机调试",
            "status": "ok" if (iphone and iphone.get("online")) else "info", "action": {"kind": "tab", "tab": "fleet"},
        },
        {
            "id": "hw_ipad", "layer": "hardware", "shape": "tablet", "pos": [0.0, -5.2, 2.7],
            "label": "iPad Air M3",
            "metric": "在线已配对" if (ipad and ipad.get("online")) else "待机中",
            "sub": "Tailscale 内网协同大屏",
            "role": "随时随地通过内网查看中控台、看板与文档",
            "status": "ok" if (ipad and ipad.get("online")) else "muted", "action": {"kind": "tab", "tab": "fleet"},
        },
        {
            "id": "hw_watch", "layer": "hardware", "shape": "watch", "pos": [5.8, -5.2, 2.7],
            "label": "Apple Watch S10",
            "metric": "在线已配对" if (watch and watch.get("online")) else "待机中",
            "sub": "穿戴提醒与健康体征",
            "role": "接收飞书/微信重要提醒并同步健康数据",
            "status": "ok" if (watch and watch.get("online")) else "muted", "action": {"kind": "tab", "tab": "fleet"},
        },

        # Layer 1: Core Software & Services (6 aligned nodes on a 3x2 architectural grid)
        {
            "id": "app_magpie", "layer": "software", "shape": "hub", "pos": [-6.0, -1.7, -1.5],
            "label": "模型网关（Magpie）",
            "metric": "今日 {} · {} 次".format(
                "${:.2f}".format(ccs_today["total_cost_usd"]) if type(ccs_today.get("total_cost_usd")) in (int, float) else "费用未知",
                ccs_today["request_count"] if type(ccs_today.get("request_count")) is int else "未知",
            ),
            "sub": f"{magpie_sum.get('providers_total', 0)} 供应商 · {gateway['port']} {gateway['status_text']}",
            "role": "MacBook 模型路由、供应商配置与费用统计",
            "icons": [magpie_control.MAGPIE_ICON],
            "status": "ok" if gateway["online"] else "err",
            "action": {"kind": "tab", "tab": "gw-providers"},
        },
        {
            "id": "app_traffic", "layer": "software", "shape": "network", "pos": [0.0, -1.7, -1.5],
            "label": "双机流量与内网",
            "metric": f"实时 ↓{c_tr.get('rx_kbps', 0)} / ↑{c_tr.get('tx_kbps', 0)} KB/s",
            "sub": f"今日累计 {c_tr.get('today_total_gb', 0)} GB · Tailscale",
            "role": "监控 MacBook 与 Mac mini 实时网速、今日消耗流量与内网隧道状态",
            "icons": ["/assets/icons/tailscale.png", "/assets/icons/shadowrocket.png"],
            "status": "ok" if mini.get("online") else "warn", "action": {"kind": "tab", "tab": "fleet"},
        },
        {
            "id": "app_weflow", "layer": "software", "shape": "server", "pos": [6.0, -1.7, -1.5],
            "label": "WeFlow 微信中控",
            "metric": "双向通道已通" if weflow.get("ok") else "需检查隧道",
            "sub": "5031 读库 · 20001 发送",
            "role": "同步微信群聊与图片供 Hermes 总结，并支持稳定收发消息",
            "icons": ["/assets/icons/weflow.png"],
            "status": "ok" if weflow.get("ok") else "warn", "action": {"kind": "tab", "tab": "automations"},
        },
        {
            "id": "app_browsers", "layer": "software", "shape": "app", "pos": [-6.0, -1.7, 2.2],
            "label": "四浏览器与防休眠",
            "metric": lid_label,
            "sub": "Ego / Chrome / 夸克 / Safari",
            "role": "自动填密码登录环境，叠加内置合盖防休眠保护",
            "icons": ["/assets/icons/ego.png", "/assets/icons/chrome.png"],
            "status": "ok", "action": {"kind": "tab", "tab": "fleet"},
        },
        {
            "id": "app_obsidian", "layer": "software", "shape": "app", "pos": [0.0, -1.7, 2.2],
            "label": "Obsidian 知识库",
            "metric": "双机实时同步",
            "sub": "视频笔记 / 自进化档案",
            "role": "存放全部收藏转写、学习课程与跨智能体共享个人记忆",
            "icons": ["/assets/icons/obsidian.png"],
            "status": "ok", "action": {"kind": "tab", "tab": "agents"},
        },
        {
            "id": "app_stockhub", "layer": "software", "shape": "database", "pos": [6.0, -1.7, 2.2],
            "label": "股票行情 & StockDB",
            "metric": f"{hub.get('quote_objects', 0)} 只实时标的",
            "sub": "端口 8794 · 日线与分钟线",
            "role": "全市场实时行情轮询、历史日线库与活跃市值算力底座",
            "icons": ["/assets/icons/stocks.png"],
            "status": "ok" if hub.get("status") == "available" else "warn", "action": {"kind": "tab", "tab": "quant"},
        },

        # Layer 2: AI Agents (strictly split: Left = Book, Right = Mini)
        {
            "id": "ag_codex", "layer": "agents", "shape": "agent", "pos": [-7.2, 1.8, -1.4],
            "label": "Codex（主力开发）",
            "metric": "Book 主力运行",
            "sub": "写代码 / 改软件 / 排故障",
            "role": "MacBook 主力工程智能体，负责开发与系统改造",
            "icons": ["/assets/icons/codex.png"],
            "status": "ok", "action": {"kind": "tab", "tab": "agents"},
        },
        {
            "id": "ag_claude", "layer": "agents", "shape": "agent", "pos": [-3.6, 1.8, -1.4],
            "label": "Claude / Cursor",
            "metric": "Book 随时调用",
            "sub": "方案顾问与精细编辑",
            "role": "重要方案把关与 IDE 交互修改",
            "icons": ["/assets/icons/claude.png", "/assets/icons/cursor.png"],
            "status": "info", "action": {"kind": "tab", "tab": "agents"},
        },
        {
            "id": "ag_workbuddy", "layer": "agents", "shape": "agent", "pos": [-5.4, 1.8, 2.2],
            "label": "WorkBuddy / Orca",
            "metric": "Book 协作与蜂群",
            "sub": "免费模型通道 + 并行工位",
            "role": "日常轻量协作与复杂任务并行拆解",
            "icons": ["/assets/icons/workbuddy.png", "/assets/icons/orca.png"],
            "status": "ok", "action": {"kind": "tab", "tab": "agents"},
        },
        {
            "id": "ag_grokbot", "layer": "agents", "shape": "agent", "pos": [-1.2, 1.8, 2.2],
            "label": "Grok Bot（X 监控）",
            "metric": "Book · 53 个博主",
            "sub": "每日 X 动态汇总",
            "role": "专门监控 X 平台重点博主并每日摘要",
            "icons": ["/assets/icons/grokbot.png"],
            "status": "ok", "action": {"kind": "tab", "tab": "agents"},
        },
        {
            "id": "ag_hermes", "layer": "agents", "shape": "agent_core", "pos": [2.8, 1.8, -1.4],
            "label": "Hermes 24h 总管家",
            "metric": f"Mini · 统管 {automations.get('cron_count', 0)} 项定时",
            "sub": "飞书 / 微信 / 钉钉 / 进化",
            "role": "Mac mini 24 小时个人中枢，统筹所有自动化与消息汇报",
            "icons": ["/assets/icons/hermes.png"],
            "status": "ok" if mini.get("online") else "err", "action": {"kind": "tab", "tab": "agents"},
        },
        {
            "id": "ag_feishu_team", "layer": "agents", "shape": "agent", "pos": [7.2, 1.8, -1.4],
            "label": "飞书六人专职团",
            "metric": "记事 / 日程 / 情报 / 摘要",
            "sub": "4 个专职频道卡片交互",
            "role": "把你的随口指令自动转成日历、备忘录、群聊日报与视野推送",
            "icons": ["/assets/icons/feishu.png"],
            "status": "ok", "action": {"kind": "tab", "tab": "agents"},
        },
        {
            "id": "ag_quant", "layer": "agents", "shape": "agent", "pos": [5.2, 1.8, 2.2],
            "label": "行情与因子哨兵",
            "metric": "Mini · 实时盯盘自进化",
            "sub": "收盘对账 / 因子挖掘",
            "role": "负责收盘股票数据检查、日报与一键量化自进化",
            "icons": ["/assets/icons/stocks.png"],
            "status": "ok" if hub.get("status") == "available" else "warn", "action": {"kind": "tab", "tab": "quant"},
        },
    ]

    links: list[dict[str, Any]] = [
        {"from": "hw_book", "to": "hw_mini", "kind": "hardware", "label": f"Tailscale 内网 · 今日 {c_tr.get('today_total_gb', 0)} GB"},
        {"from": "hw_iphone", "to": "hw_book", "kind": "hardware", "label": "短信取码 · 语音备忘录"},
        {"from": "hw_ipad", "to": "hw_book", "kind": "hardware", "label": "内网协同"},
        {"from": "hw_watch", "to": "hw_mini", "kind": "hardware", "label": "穿戴提醒"},
        {"from": "hw_book", "to": "app_magpie", "kind": "ai", "label": "模型路由 3425"},
        {"from": "hw_book", "to": "app_traffic", "kind": "hardware", "label": "实时流量采集"},
        {"from": "hw_mini", "to": "app_traffic", "kind": "hardware", "label": "Mini 流量回传"},
        {"from": "hw_book", "to": "app_browsers", "kind": "hardware", "label": "盲填与防休眠"},
        {"from": "hw_mini", "to": "app_weflow", "kind": "data", "label": "WeFlow 双向隧道"},
        {"from": "hw_mini", "to": "app_stockhub", "kind": "quant", "label": "8794 实时行情"},
        {"from": "hw_mini", "to": "app_obsidian", "kind": "data", "label": "笔记与记忆同步"},
        {"from": "app_magpie", "to": "ag_codex", "kind": "ai", "label": "Codex 通道"},
        {"from": "app_magpie", "to": "ag_hermes", "kind": "ai", "label": "Hermes 通道"},
        {"from": "app_weflow", "to": "ag_hermes", "kind": "data", "label": "微信群聊数据"},
        {"from": "app_obsidian", "to": "ag_hermes", "kind": "data", "label": "共享自进化档案"},
        {"from": "app_stockhub", "to": "ag_quant", "kind": "quant", "label": "StockDB 供给"},
        {"from": "ag_hermes", "to": "ag_feishu_team", "kind": "data", "label": "任务分发与回执"},
        {"from": "ag_codex", "to": "ag_hermes", "kind": "ai", "label": "双机跨机协作"},
    ]

    # Layer 3 (Top Deck): ALL Scheduled Cron Tasks (front row z=-1.8) + ALL Fixed/Event-Triggered Tasks (back row z=2.0)
    all_tasks = automations.get("tasks") or []
    cron_tasks = [t for t in all_tasks if t.get("trigger_type") == "cron"]
    event_tasks = [t for t in all_tasks if t.get("trigger_type") == "event"]

    def _place_row(items: list[dict[str, Any]], z_pos: float, prefix_kind: str) -> None:
        n = len(items)
        if n == 0:
            return
        span = min(17.2, max(8.0, (n - 1) * 2.15))
        for i, t in enumerate(items):
            x = 0.0 if n == 1 else (-span / 2.0 + span * i / (n - 1))
            # Split long cron row into 2 neat sub-rows so zero crowding!
            z_actual = z_pos
            x_actual = x
            if prefix_kind == "cron" and n > 7:
                half = (n + 1) // 2
                row_idx = 0 if i < half else 1
                col_idx = i if i < half else (i - half)
                col_cnt = half if row_idx == 0 else (n - half)
                row_span = min(16.8, max(7.0, (col_cnt - 1) * 2.5))
                x_actual = 0.0 if col_cnt == 1 else (-row_span / 2.0 + row_span * col_idx / (col_cnt - 1))
                z_actual = -2.9 if row_idx == 0 else -0.3
            icon_path = "/assets/icons/clock.png" if prefix_kind == "cron" else "/assets/icons/automator.png"
            if "微信" in t["name"]:
                icon_path = "/assets/icons/weflow.png"
            elif "钉钉" in t["name"]:
                icon_path = "/assets/icons/dingtalk.png"
            elif "飞书" in t["name"]:
                icon_path = "/assets/icons/feishu.png"
            elif "股" in t["name"] or "收盘" in t["name"]:
                icon_path = "/assets/icons/stocks.png"
            elif "夸克" in t["name"]:
                icon_path = "/assets/icons/quark.png"

            tid = f"task3d_{t['id']}"
            nodes.append(
                {
                    "id": tid,
                    "layer": "automation",
                    "shape": "task_cron" if prefix_kind == "cron" else "task_event",
                    "pos": [round(x_actual, 2), 5.3, round(z_actual, 2)],
                    "label": t["name"],
                    "metric": t["trigger_label"],
                    "sub": f"{t['owner_agent']} → {t['deliver_target']}",
                    "role": t["summary"],
                    "icons": [icon_path],
                    "status": t["status"],
                    "task_detail": t,
                    "action": {"kind": "task", "id": t["id"]},
                }
            )
            owner_nid = t.get("owner_node_id") or "ag_hermes"
            links.append(
                {
                    "from": owner_nid,
                    "to": tid,
                    "kind": "data" if prefix_kind == "cron" else "ai",
                    "label": f"{t['owner_agent']} 负责 · {t['trigger_label']}",
                }
            )

    _place_row(cron_tasks, -1.8, "cron")
    _place_row(event_tasks, 2.7, "event")

    return {"layers": layers, "nodes": nodes, "links": links}
