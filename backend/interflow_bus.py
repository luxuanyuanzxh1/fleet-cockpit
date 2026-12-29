#!/usr/bin/env python3
"""Unified Inter-Node Control, Agent Messaging & Feedback Bus for Fleet Cockpit.

Enables true closed-loop communication across all 5 information-factory swimlanes:
1. Mutual Control (dispatch): any source node can issue real control commands to any target node
   (probe gateways, trigger sync/self-heal/quant-evolve, launch apps, run automations, ping dual-Mac, push Feishu).
2. Inter-Node Messaging (talk): structured messages routed between Codex, Hermes, Grok Bot, Quant, BiliNote,
   Feishu, Obsidian, and local services, logged with delivery status and optionally echoed to Feishu / SyncBus.
3. Unified Feedback Ledger: every control action, message exchange, and automated alert writes a standardized
   receipt into state/interflow_ledger.json and pushes a live pulse to the frontend so the 2D Information Factory
   can animate live bidirectional feedback particles.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import pathlib
import time
import uuid
from typing import Any

import magpie_control
import sync_evolve_bus
import system_telemetry
import v2_collectors

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "state"
LEDGER_FILE = STATE_DIR / "interflow_ledger.json"

CONTROL_DIRECTORY: list[dict[str, Any]] = [
    {"id": "sw-hermes", "label": "Hermes 24h 总管家", "lane": "lane-msg", "commands": [
        {"cmd": "self_heal", "label": "巡检并修复双机异常"},
        {"cmd": "sync_all", "label": "触发全系统实时同步"},
        {"cmd": "feishu_test", "label": "向飞书发送回执卡片"},
    ]},
    {"id": "sw-codex", "label": "Codex 主力编码", "lane": "lane-ai", "commands": [
        {"cmd": "probe_gateway", "label": "并发测速全部模型线路"},
        {"cmd": "port_audit", "label": "双机端口体检"},
        {"cmd": "launch_app", "label": "唤醒 Codex 桌面端", "app_name": "ChatGPT"},
    ]},
    {"id": "gw-magpie", "label": "Magpie 网关 (3425)", "lane": "lane-ai", "commands": [
        {"cmd": "probe_gateway", "label": "全供应商连通测速"},
        {"cmd": "profile_budget", "label": "一键切至极致省钱方案"},
        {"cmd": "profile_balanced", "label": "一键切回主力均衡方案"},
    ]},
    {"id": "in-bili", "label": "B站公开收藏采集", "lane": "lane-intel", "commands": [
        {"cmd": "notify_hermes", "label": "通知 Hermes 同步 B站收藏"},
        {"cmd": "sync_all", "label": "刷新收藏流水线状态"},
    ]},
    {"id": "in-xhs", "label": "小红书防风控分批", "lane": "lane-intel", "commands": [
        {"cmd": "notify_hermes", "label": "请求 Hermes 安排下批小红书"},
    ]},
    {"id": "in-douyin", "label": "抖音浏览器采集", "lane": "lane-intel", "commands": [
        {"cmd": "notify_hermes", "label": "检查抖音待抓清单"},
    ]},
    {"id": "in-quark", "label": "夸克网盘课程同步", "lane": "lane-intel", "commands": [
        {"cmd": "launch_app", "label": "唤醒夸克客户端", "app_name": "Quark"},
        {"cmd": "notify_hermes", "label": "巡检夸克新增课程"},
    ]},
    {"id": "in-x", "label": "X / 常总 (Grok Bot)", "lane": "lane-intel", "commands": [
        {"cmd": "launch_app", "label": "唤醒 Grok Bot", "app_name": "Grok Bot"},
        {"cmd": "notify_hermes", "label": "拉取最新 X 摘要回执"},
    ]},
    {"id": "sw-quant", "label": "量化工作台 & 35路因子", "lane": "lane-quant", "commands": [
        {"cmd": "quant_evolve", "label": "一键触发量化自进化"},
        {"cmd": "sync_all", "label": "刷新行情与因子进度"},
    ]},
    {"id": "hw-mini", "label": "Mac mini 24h 中枢", "lane": "lane-infra", "commands": [
        {"cmd": "net_ping", "label": "双机延迟与链路测速"},
        {"cmd": "self_heal", "label": "执行双机自愈巡检"},
        {"cmd": "launch_app", "label": "打开屏幕共享控 Mini", "app_name": "Screen Sharing"},
    ]},
    {"id": "hw-book", "label": "MacBook Pro 主力机", "lane": "lane-infra", "commands": [
        {"cmd": "port_audit", "label": "运行端口体检"},
        {"cmd": "net_ping", "label": "测量双机网络延迟"},
    ]},
    {"id": "out-obsidian", "label": "Obsidian 知识库", "lane": "lane-msg", "commands": [
        {"cmd": "launch_app", "label": "打开 Obsidian", "app_name": "Obsidian"},
        {"cmd": "sync_all", "label": "同步跨 Agent 共享记忆"},
    ]},
]

NODE_LABELS: dict[str, str] = {x["id"]: x["label"] for x in CONTROL_DIRECTORY}
NODE_LABELS.update(
    {
        "cockpit": "全设备中控台",
        "out-feishu": "飞书 4 频道推送",
        "out-feedback": "统一反馈中枢",
        "in-wechat": "微信群聊 (WeFlow)",
        "in-dingtalk": "钉钉消息流",
        "in-mail": "QQ 邮箱 & 验证码",
        "in-youtube": "YouTube 常士杉直播",
        "pipe-bilinote": "BiliNote 转写管道",
        "sw-claude": "Claude Code / Desktop",
        "sw-wb": "WorkBuddy 协作",
        "sw-cursor": "Cursor IDE",
        "sw-dsh": "DeepSeek Harness",
        "sw-orca": "Orca 蜂群",
    }
)


def _load_ledger() -> list[dict[str, Any]]:
    if LEDGER_FILE.is_file():
        try:
            data = json.loads(LEDGER_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data[-120:]
        except Exception:
            pass
    return []


def _save_ledger(items: list[dict[str, Any]]) -> None:
    tmp = LEDGER_FILE.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(items[-120:], ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(LEDGER_FILE)
    finally:
        tmp.unlink(missing_ok=True)


def record_feedback(
    *,
    kind: str,
    from_node: str,
    to_node: str,
    action: str,
    message: str,
    status: str = "ok",
    result_summary: str = "",
    latency_ms: int = 0,
) -> dict[str, Any]:
    entry = {
        "id": uuid.uuid4().hex[:10],
        "ts": dt.datetime.now().strftime("%H:%M:%S"),
        "iso": dt.datetime.now().isoformat(timespec="seconds"),
        "kind": kind,  # control | message | feedback | alert
        "from_node": from_node,
        "from_label": NODE_LABELS.get(from_node, from_node),
        "to_node": to_node,
        "to_label": NODE_LABELS.get(to_node, to_node),
        "action": action,
        "message": message,
        "status": status,  # ok | warn | err
        "result_summary": result_summary,
        "latency_ms": latency_ms,
    }
    LEDGER_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LEDGER_FILE.with_suffix(".json.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        items = _load_ledger()
        items.append(entry)
        _save_ledger(items)
    return entry


def _push_feishu_text(text: str) -> dict[str, Any]:
    """Send a real Feishu message using the verified local Hermes Feishu profile (never logs secrets)."""
    import subprocess
    env_path = pathlib.Path.home() / ".hermes/profiles/feishu/.env"
    if not env_path.is_file():
        return {"ok": False, "error": "feishu_env_missing"}
    env: dict[str, str] = {}
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "=" in line and not line.strip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    app_id = env.get("FEISHU_APP_ID", "")
    app_secret = env.get("FEISHU_APP_SECRET", "")
    uid = (env.get("FEISHU_ALLOWED_USERS") or "").split(",")[0].strip()
    if not (app_id and app_secret and uid):
        return {"ok": False, "error": "feishu_creds_incomplete"}
    try:
        tok_raw = subprocess.check_output(
            [
                "curl", "-sS", "--noproxy", "*", "-m", "8", "-X", "POST",
                "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
                "-H", "Content-Type: application/json",
                "-d", json.dumps({"app_id": app_id, "app_secret": app_secret}),
            ],
            text=True,
        )
        tok = json.loads(tok_raw).get("tenant_access_token")
        if not tok:
            return {"ok": False, "error": "token_failed"}
        send_raw = subprocess.check_output(
            [
                "curl", "-sS", "--noproxy", "*", "-m", "8", "-X", "POST",
                "https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=open_id",
                "-H", "Content-Type: application/json",
                "-H", f"Authorization: Bearer {tok}",
                "-d", json.dumps({"receive_id": uid, "msg_type": "text", "content": json.dumps({"text": text})}),
            ],
            text=True,
        )
        resp = json.loads(send_raw)
        return {"ok": resp.get("code") == 0, "message_id": (resp.get("data") or {}).get("message_id")}
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__}


def dispatch_interflow(
    *,
    from_node: str,
    to_node: str,
    cmd: str = "message",
    message: str = "",
    push_feishu: bool = False,
    app_name: str = "",
) -> dict[str, Any]:
    """Execute a real cross-node control command or inter-agent message and record unified feedback."""
    import magpie_optimizer

    t0 = time.monotonic()
    src = (from_node or "cockpit").strip()
    dst = (to_node or "sw-hermes").strip()
    action = (cmd or "message").strip()
    msg = (message or "").strip()
    ok = True
    summary = ""
    extra: dict[str, Any] = {}

    try:
        if action == "probe_gateway":
            r = magpie_control.probe_all_providers("")
            probed = r.get("results") or []
            ok_cnt = sum(1 for x in probed if x.get("ok"))
            ok = r.get("ok") is True and bool(probed) and ok_cnt == len(probed)
            summary = f"并发测速完成：{ok_cnt}/{len(probed)} 个供应商可达"
            extra = {"ok_count": ok_cnt, "total": len(probed)}
        elif action in ("profile_budget", "profile_balanced"):
            profile = action.removeprefix("profile_")
            r = magpie_optimizer.apply_profile(profile)
            ok = r.get("ok") is True
            name = "极致省钱" if profile == "budget" else "主力均衡"
            summary = f"「{name}」方案{'已生效' if ok else '应用未完成'}（已完成 {len(r.get('applied') or [])} 个 Agent）"
        elif action == "quant_evolve":
            r = v2_collectors.trigger_quant_self_evolve()
            ok = bool(r.get("ok"))
            summary = ((r.get("run") or {}).get("summary") or "量化自进化体检已完成") if ok else "量化自进化体检失败"
        elif action == "sync_all":
            r = sync_evolve_bus.BUS.trigger_now("all")
            ok = r.get("ok") is True
            summary = "已提交全系统同步请求" if ok else "全系统同步请求未全部提交"
        elif action == "net_ping":
            from mini_probe import ping_targets

            r = ping_targets()
            targets = r.get("results") or []
            reachable = sum(t.get("ok") is True for t in targets)
            ok = r.get("ok") is True and bool(targets) and reachable == len(targets)
            summary = f"网络探测：{reachable}/{len(targets)} 个目标可达"
            extra = {"ok_count": reachable, "total": len(targets)}
        elif action == "launch_app":
            target_app = app_name
            if not target_app:
                for d in CONTROL_DIRECTORY:
                    if d["id"] == dst:
                        for c in d["commands"]:
                            if c.get("app_name"):
                                target_app = c["app_name"]
                                break
            r = system_telemetry.launch_local_app(target_app or "Finder")
            ok = bool(r.get("ok"))
            summary = f"已唤醒应用 {target_app}" if ok else f"无法唤醒 {target_app}"
        elif action == "port_audit":
            import subprocess
            cp = subprocess.run(
                ["python3", str(pathlib.Path.home() / "Desktop/Workspace/scripts/port-guard"), "check"],
                capture_output=True, text=True, timeout=10,
            )
            ok = cp.returncode == 0
            summary = "端口体检完成" if ok else f"端口体检失败（退出码 {cp.returncode}）"
        elif action == "self_heal":
            import subprocess
            cp = subprocess.run(
                ["python3", str(ROOT / "backend/dual_mac_self_heal.py"), "--once"],
                capture_output=True, text=True, timeout=20,
            )
            report = json.loads(cp.stdout.strip().splitlines()[-1]) if cp.stdout.strip() else {}
            ok = cp.returncode == 0 and report.get("ok") is True
            summary = "自愈巡检通过" if ok else "自愈巡检未通过"
        elif action in ("feishu_test", "notify_hermes", "message"):
            text_body = msg or f"[{NODE_LABELS.get(src, src)} → {NODE_LABELS.get(dst, dst)}] 收到跨节点联动指令（{action}）"
            sync_evolve_bus.BUS.emit_change(
                f"interflow:{src}->{dst}",
                text_body,
                affected_tabs=["overview", "agents", "automations"],
            )
            summary = "消息已写入本地联动总线"
            if push_feishu or action == "feishu_test":
                try:
                    fr = _push_feishu_text(text_body)
                    pushed = bool(fr.get("ok"))
                except Exception:
                    pushed = False
                ok = pushed
                summary += "，飞书已接受推送" if ok else "，飞书推送失败"
            if action == "notify_hermes":
                ok = False
                summary += "，尚无 Hermes 接收回执"
        else:
            ok = False
            summary = "不支持的跨节点控制指令"
    except Exception as exc:
        ok = False
        summary = f"执行异常：{type(exc).__name__}"

    latency_ms = int((time.monotonic() - t0) * 1000)
    entry = record_feedback(
        kind="message" if action in ("message", "notify_hermes") else "control",
        from_node=src,
        to_node=dst,
        action=action,
        message=msg or summary,
        status="ok" if ok else "err",
        result_summary=summary,
        latency_ms=latency_ms,
    )
    # Emit bus pulse so every open tab sees the live control & feedback receipt immediately
    sync_evolve_bus.BUS.emit_change(
        f"interflow:{entry['id']}",
        f"{entry['from_label']} → {entry['to_label']}：{summary}",
        affected_tabs=["overview", "agents"],
    )
    return {"ok": ok, "entry": entry, "summary": summary, "extra": extra}


def get_interflow_state(limit: int = 30) -> dict[str, Any]:
    items = _load_ledger()
    recent = list(reversed(items[-limit:]))
    ok_cnt = sum(1 for x in items if x.get("status") == "ok")
    err_cnt = sum(1 for x in items if x.get("status") == "err")
    # Active feedback links in the last 10 minutes so the 2D canvas can animate reverse feedback particles
    cutoff = dt.datetime.now() - dt.timedelta(minutes=10)
    active_links: list[dict[str, str]] = []
    for x in recent[:8]:
        try:
            t = dt.datetime.fromisoformat(x.get("iso") or "")
            if t >= cutoff:
                active_links.append({"from": x["from_node"], "to": x["to_node"], "status": x["status"], "label": x["action"]})
        except Exception:
            pass
    return {
        "ok": True,
        "directory": CONTROL_DIRECTORY,
        "stats": {"total": len(items), "ok": ok_cnt, "err": err_cnt},
        "recent": recent,
        "active_links": active_links,
    }
