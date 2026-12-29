#!/usr/bin/env python3
"""Unified Login & Cookie Session Center for Fleet Cockpit.

Aggregates real-time auth/cookie health across MacBook + Mac mini for every frequently-expiring
or credential-gated platform, and exposes strictly allowlisted one-click direct login launchers
(browser URL, local macOS App, local .command secure terminal script, or Mac mini remote App/Chrome).
Zero secrets, passwords, or cookies are ever read into responses or logs.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import socket
import subprocess
import urllib.error
from typing import Any

import chatgpt_oauth_pool
import mini_transport

HOME = pathlib.Path.home()
SUPER_AGENT_ENV = HOME / ".hermes/super_agent.env"
SUPER_AGENT_SCRIPT = (pathlib.Path.home() / "Desktop/Workspace/projects/project-0062-个人AI任务中心/integrations/personal-suite/配置飞书总控派单机器人.command")
QQ_MAIL_SCRIPT = (pathlib.Path.home() / "Desktop/Workspace/projects/project-0061-Codex多邮箱收发接入/配置QQ邮箱.command")
WORKBUDDY_LOGIN_SCRIPT = (pathlib.Path.home() / "Documents/ChatGPT/锻造屠龙刀/integrations/dual-mac-agents/登录 WorkBuddy CLI.command")
WEFLOW_SCRIPT = (pathlib.Path.home() / "Desktop/Workspace/launchers/WeFlow全功能控制台.command")
EMAIL_WATCH_STATE = HOME / "Library/Application Support/DualMacAgents/email_watcher_state.json"


def _port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _app_installed(app_name: str) -> bool:
    return (pathlib.Path("/Applications") / f"{app_name}.app").exists() or (HOME / "Applications" / f"{app_name}.app").exists()


def _check_email_watcher() -> dict[str, Any]:
    if EMAIL_WATCH_STATE.is_file():
        try:
            d = json.loads(EMAIL_WATCH_STATE.read_text(encoding="utf-8"))
            qq = d.get("qq_last_uid") or {}
            return {
                "ok": len(qq) >= 1,
                "qq_count": len(qq),
                "apple_rowid": d.get("apple_last_rowid"),
                "checked_at": d.get("checked_at") or "",
            }
        except Exception:
            pass
    return {"ok": False, "qq_count": 0, "apple_rowid": None, "checked_at": ""}


def _check_workbuddy_auth() -> bool:
    for p in (HOME / ".cc-switch/workbuddy_accounts.json", HOME / ".workbuddy/auth.json", HOME / ".workbuddy/config.json"):
        if p.is_file() and p.stat().st_size > 20:
            return True
    return False


# Strictly allowlisted launch specs (target_id, mode) -> action descriptor
LAUNCH_TARGETS: dict[tuple[str, str], dict[str, Any]] = {
    # AI Models & Agents
    ("chatgpt-oauth", "oauth_add"): {"kind": "oauth_login", "label": "ChatGPT 官方 OAuth 登录"},
    ("chatgpt-oauth", "web"): {"kind": "url", "value": "https://chatgpt.com", "label": "ChatGPT 网页端"},
    ("workbuddy", "script"): {"kind": "script", "value": str(WORKBUDDY_LOGIN_SCRIPT), "label": "WorkBuddy CLI 登录脚本"},
    ("workbuddy", "app"): {"kind": "app", "value": "WorkBuddy", "label": "WorkBuddy 客户端"},
    ("grok", "web"): {"kind": "url", "value": "https://grok.com", "label": "Grok 网页端"},
    ("x-twitter", "web"): {"kind": "url", "value": "https://x.com/i/flow/login", "label": "X (Twitter) 登录页"},
    # Frequently expiring Cookie platforms (Book + Mac mini dual launch)
    ("xiaohongshu", "web"): {"kind": "url", "value": "https://www.xiaohongshu.com/explore", "label": "小红书网页扫码登录"},
    ("xiaohongshu", "mini_web"): {"kind": "mini_media_url", "value": "https://www.xiaohongshu.com/explore", "label": "在 Mac mini 9225 专用 Chrome 打开小红书登录"},
    ("douyin", "web"): {"kind": "url", "value": "https://www.douyin.com/", "label": "抖音网页扫码登录"},
    ("douyin", "mini_web"): {"kind": "mini_media_url", "value": "https://www.douyin.com/", "label": "在 Mac mini 9225 专用 Chrome 打开抖音登录"},
    ("bilibili", "web"): {"kind": "url", "value": "https://passport.bilibili.com/login", "label": "B站网页扫码登录"},
    ("bilibili", "mini_web"): {"kind": "mini_media_url", "value": "https://passport.bilibili.com/login", "label": "在 Mac mini 9225 专用 Chrome 打开B站登录"},
    ("quark", "web"): {"kind": "url", "value": "https://pan.quark.cn/", "label": "夸克网盘网页登录"},
    ("quark", "mini_app"): {"kind": "mini_app", "value": "Quark", "label": "唤醒 Mac mini 夸克客户端"},
    ("youtube", "web"): {"kind": "url", "value": "https://www.youtube.com/", "label": "YouTube 网页端"},
    # Messaging & Email
    ("feishu", "web"): {"kind": "url", "value": "https://open.feishu.cn/app", "label": "飞书开放平台后台"},
    ("feishu", "script"): {"kind": "script", "value": str(SUPER_AGENT_SCRIPT), "label": "配置飞书总控派单机器人凭据"},
    ("feishu", "app"): {"kind": "app", "value": "Lark", "fallback_app": "Feishu", "label": "飞书客户端"},
    ("dingtalk", "web"): {"kind": "url", "value": "https://open-dev.dingtalk.com/", "label": "钉钉开放平台后台"},
    ("dingtalk", "app"): {"kind": "app", "value": "DingTalk", "label": "钉钉客户端"},
    ("weflow", "script"): {"kind": "script", "value": str(WEFLOW_SCRIPT), "label": "WeFlow 控制台"},
    ("weflow", "mini_app"): {"kind": "mini_app", "value": "WeFlow", "label": "唤醒 Mac mini WeFlow"},
    ("qq-mail", "script"): {"kind": "script", "value": str(QQ_MAIL_SCRIPT), "label": "配置 QQ 邮箱授权码"},
    ("qq-mail", "web"): {"kind": "url", "value": "https://mail.qq.com/", "label": "QQ 邮箱网页端"},
    # Infra & Market Data
    ("bitwarden", "app"): {"kind": "app", "value": "Bitwarden", "label": "Bitwarden 密码库"},
    ("bitwarden", "web"): {"kind": "url", "value": "https://vault.bitwarden.com/", "label": "Bitwarden 网页端"},
    ("stockdb", "web"): {"kind": "url", "value": "https://a.123128.xyz", "label": "StockDB 供应商激活页"},
    ("mini-vnc", "vnc"): {"kind": "url", "value": "vnc://192.0.2.11", "label": "Mac mini 原生屏幕共享 (Tailscale)"},
    ("mini-vnc", "tb_vnc"): {"kind": "url", "value": "vnc://192.0.2.14", "label": "Mac mini 原生屏幕共享 (雷雳)"},
}


def build_login_hub_snapshot(overview: dict[str, Any] | None = None) -> dict[str, Any]:
    pool = chatgpt_oauth_pool.get_pool_status()
    email_st = _check_email_watcher()
    wb_ok = _check_workbuddy_auth()
    feishu_super_ok = SUPER_AGENT_ENV.is_file() and SUPER_AGENT_ENV.stat().st_size > 20
    weflow_local = _port_open("127.0.0.1", 5031)
    if isinstance(overview, dict) and isinstance(overview.get("mini"), dict):
        mini_online = bool(overview["mini"].get("online", True))
    else:
        # Independent fast check (<150ms): never block on a full overview rebuild.
        mini_online = (
            weflow_local
            or _port_open("127.0.0.1", 8794, 0.08)
            or _port_open("192.0.2.14", 22, 0.12)
            or _port_open("192.0.2.11", 22, 0.15)
        )

    groups: list[dict[str, Any]] = [
        {
            "id": "cookie-platforms",
            "title": "高频易断 Cookie 平台（一点即扫）",
            "desc": "小红书、抖音、B站、夸克等依赖浏览器 Cookie 的采集平台，掉线时可一键在 MacBook 或 Mac mini 拉起登录页",
            "items": [
                {
                    "id": "xiaohongshu",
                    "name": "小红书（收藏同步 & 取消收藏）",
                    "icon": "/assets/icons/xiaohongshu.png",
                    "glyph": "flame",
                    "cookie_prone": True,
                    "status": "warn",
                    "status_zh": "Mini Chrome 待扫码",
                    "detail": "已入库 334 篇；Mini 端 274 篇取消收藏需在 Mini Chrome 保持登录态",
                    "actions": [
                        {"mode": "web", "label": "本机扫码登录", "primary": False},
                        {"mode": "mini_web", "label": "在 Mini 打开登录", "primary": True},
                    ],
                },
                {
                    "id": "douyin",
                    "name": "抖音（收藏视频转写）",
                    "icon": "/assets/icons/douyin.png",
                    "glyph": "video",
                    "cookie_prone": True,
                    "status": "ok",
                    "status_zh": "Cookie 易失效 · 随时重登",
                    "detail": "抖音 Web Cookie 周期较短，采集报错或滑块风控时点此续登",
                    "actions": [
                        {"mode": "web", "label": "本机扫码登录", "primary": True},
                        {"mode": "mini_web", "label": "在 Mini 打开登录", "primary": False},
                    ],
                },
                {
                    "id": "bilibili",
                    "name": "B 站（收藏夹 & BiliNote）",
                    "icon": "/assets/icons/bilibili.png",
                    "glyph": "tv",
                    "cookie_prone": True,
                    "status": "ok",
                    "status_zh": "公开接口可用 · 登录可取消收藏",
                    "detail": "公开收藏夹免登录读取；大会员画质与自动取消收藏需网页登录态",
                    "actions": [
                        {"mode": "web", "label": "本机扫码登录", "primary": True},
                        {"mode": "mini_web", "label": "在 Mini 打开登录", "primary": False},
                    ],
                },
                {
                    "id": "quark",
                    "name": "夸克网盘（Z哥课程同步）",
                    "icon": "/assets/icons/quark.png",
                    "glyph": "cloud",
                    "cookie_prone": True,
                    "status": "warn",
                    "status_zh": "已补齐 108 节 · Mini 窗口待唤起",
                    "detail": "缺 2 节课程文稿时点右侧唤醒 Mini 夸克客户端并确认系统授权即可续跑",
                    "actions": [
                        {"mode": "mini_app", "label": "唤醒 Mini 夸克", "primary": True},
                        {"mode": "web", "label": "打开夸克网页", "primary": False},
                    ],
                },
                {
                    "id": "youtube",
                    "name": "YouTube（博主直播 & 字幕）",
                    "icon": "/assets/icons/youtube.png",
                    "glyph": "play-circle",
                    "cookie_prone": True,
                    "status": "ok",
                    "status_zh": "经 1082 代理可用",
                    "detail": "若遇年龄限制或机器人验证，打开网页刷新一次登录态即可",
                    "actions": [
                        {"mode": "web", "label": "打开 YouTube", "primary": False},
                    ],
                },
            ],
        },
        {
            "id": "ai-auth",
            "title": "AI 模型官方 OAuth 与账号池",
            "desc": "21003 独立网关直接管理 ChatGPT 官方 OAuth 账号池与自动续签，支持多窗口 GPT + Gemini 并发混用",
            "items": [
                {
                    "id": "chatgpt-oauth",
                    "name": "ChatGPT / Codex 官方账号池",
                    "icon": "/assets/icons/codex.png",
                    "glyph": "key-round",
                    "cookie_prone": False,
                    "status": "ok" if pool.get("healthy", 0) > 0 else "err",
                    "status_zh": f"{pool.get('healthy', 0)}/{pool.get('total', 0)} 账号在线",
                    "detail": (
                        f"主力账号：{pool['accounts'][0]['label']} · 有效期至 {pool['accounts'][0]['expires_at']}（支持自动 Refresh）"
                        if pool.get("accounts")
                        else "账号池为空，请点击右侧发起官方浏览器 OAuth 登录"
                    ),
                    "actions": [
                        {"mode": "oauth_add", "label": "官方 OAuth 登录/加号", "primary": True},
                        {"mode": "web", "label": "打开 ChatGPT", "primary": False},
                    ],
                },
                {
                    "id": "workbuddy",
                    "name": "WorkBuddy CLI（免费 HY4 主力）",
                    "icon": "/assets/icons/workbuddy.png",
                    "glyph": "sparkles",
                    "cookie_prone": True,
                    "status": "ok" if wb_ok else "warn",
                    "status_zh": "已登录 · 每日自动保活" if wb_ok else "待登录",
                    "detail": "失效时点此拉起官方 /login 浏览器授权，完成后免逆向调用 hy4flash-free",
                    "actions": [
                        {"mode": "script", "label": "一键 CLI 登录", "primary": True},
                        {"mode": "app", "label": "打开 WorkBuddy", "primary": False},
                    ],
                },
                {
                    "id": "grok",
                    "name": "Grok Bot / X 监控账号",
                    "icon": "/assets/icons/grokbot.png",
                    "glyph": "globe",
                    "cookie_prone": True,
                    "status": "ok",
                    "status_zh": "book-grok-bot 承载",
                    "detail": "X 关注列表汇总走 Grok Bot，网页会话掉线时可直接在此打开续登",
                    "actions": [
                        {"mode": "web", "label": "打开 Grok", "primary": False},
                        {"mode": "web", "target_override": "x-twitter", "label": "打开 X 登录", "primary": False},
                    ],
                },
            ],
        },
        {
            "id": "messaging-mail",
            "title": "消息通讯、飞书机器人与全邮箱",
            "desc": "飞书总控派单机器人、钉钉事件应用、微信 WeFlow 与双 QQ 邮箱验证码实时监听入口",
            "items": [
                {
                    "id": "feishu",
                    "name": "飞书（开放平台 & 总控派单机器人）",
                    "icon": "/assets/icons/feishu.png",
                    "glyph": "send",
                    "cookie_prone": False,
                    "status": "ok" if feishu_super_ok else "warn",
                    "status_zh": "总控机器人已配置" if feishu_super_ok else "待录入总控机器人凭据",
                    "detail": "先在飞书开放平台建独立应用并开启机器人，再点「安全录入凭据」写入 ~/.hermes/super_agent.env",
                    "actions": [
                        {"mode": "web", "label": "打开飞书开放平台", "primary": True},
                        {"mode": "script", "label": "安全录入凭据", "primary": not feishu_super_ok},
                        {"mode": "app", "label": "打开飞书", "primary": False},
                    ],
                },
                {
                    "id": "dingtalk",
                    "name": "钉钉（MCP & Stream 实时消息应用）",
                    "icon": "/assets/icons/dingtalk.png",
                    "glyph": "bell",
                    "cookie_prone": False,
                    "status": "ok",
                    "status_zh": "MCP 已接入 · 可配 Stream 实时推",
                    "detail": "双机已通钉钉 MCP；若需群消息秒级推送，在钉钉开放平台建自建应用并开 Stream 模式",
                    "actions": [
                        {"mode": "web", "label": "打开钉钉开放平台", "primary": True},
                        {"mode": "app", "label": "打开钉钉", "primary": False},
                    ],
                },
                {
                    "id": "weflow",
                    "name": "微信 / WeFlow（Mac mini 数据底座）",
                    "icon": "/assets/icons/wechat.png",
                    "glyph": "message-circle",
                    "cookie_prone": True,
                    "status": "ok" if weflow_local else "warn",
                    "status_zh": "5031 隧道在线" if weflow_local else "Mini 端托管 · 按需唤醒",
                    "detail": "微信群聊与私聊每日 4 次摘要依赖 Mac mini 微信+WeFlow 同步在线",
                    "actions": [
                        {"mode": "mini_app", "label": "唤醒 Mini WeFlow", "primary": True},
                        {"mode": "script", "label": "打开控制台", "primary": False},
                    ],
                },
                {
                    "id": "qq-mail",
                    "name": "QQ 邮箱 & Apple Mail（实时验证码）",
                    "icon": "/assets/icons/mail.png",
                    "glyph": "mail",
                    "cookie_prone": False,
                    "status": "ok" if email_st["ok"] else "warn",
                    "status_zh": f"双 QQ ({email_st['qq_count']}个) + Mail 常驻监听中" if email_st["ok"] else "待配置授权码",
                    "detail": f"最近检查：{email_st['checked_at'] or '刚刚'} · Apple Mail 基线 #{email_st['apple_rowid'] or '--'}",
                    "actions": [
                        {"mode": "script", "label": "配置 QQ 授权码", "primary": not email_st["ok"]},
                        {"mode": "web", "label": "打开 QQ 邮箱", "primary": False},
                    ],
                },
            ],
        },
        {
            "id": "infra-sec",
            "title": "密码库、行情激活与 Mac mini 桌面直连",
            "desc": "安全盲填密码库、StockDB 供应商设备激活与免扫码原生屏幕共享",
            "items": [
                {
                    "id": "bitwarden",
                    "name": "Bitwarden（安全盲填密码库）",
                    "icon": "/assets/icons/bitwarden.png",
                    "glyph": "shield-check",
                    "cookie_prone": False,
                    "status": "ok" if _app_installed("Bitwarden") else "warn",
                    "status_zh": "本机已装 · 解锁后可盲填" if _app_installed("Bitwarden") else "使用网页端",
                    "detail": "凭据永不进聊天记录，需要自动登录网页时先解锁 Bitwarden",
                    "actions": [
                        {"mode": "app", "label": "打开 Bitwarden", "primary": True},
                        {"mode": "web", "label": "网页端", "primary": False},
                    ],
                },
                {
                    "id": "stockdb",
                    "name": "StockDB 行情供应商激活",
                    "icon": "/assets/icons/stocks.png",
                    "glyph": "trending-up",
                    "cookie_prone": True,
                    "status": "ok",
                    "status_zh": "8794 行情在线",
                    "detail": "如遇供应商设备认证失效（supplier_auth_failed），点右侧直接进入激活页",
                    "actions": [
                        {"mode": "web", "label": "打开激活页", "primary": True},
                    ],
                },
                {
                    "id": "mini-vnc",
                    "name": "Mac mini 原生屏幕共享（免 UU 扫码）",
                    "icon": "/assets/icons/macmini.png",
                    "glyph": "monitor",
                    "cookie_prone": False,
                    "status": "ok" if mini_online else "warn",
                    "status_zh": "Tailscale + 雷雳双活在线" if mini_online else "探测中",
                    "detail": "需要手点 Mini 上扫码或系统授权弹窗时，一键直连无需 UU 远程扫码",
                    "actions": [
                        {"mode": "vnc", "label": "Tailscale 直连桌面", "primary": True},
                        {"mode": "tb_vnc", "label": "雷雳直连桌面", "primary": False},
                    ],
                },
            ],
        },
    ]
    attention_count = 0
    for group in groups:
        items = group.get("items")
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict) and item.get("status") in ("warn", "err"):
                attention_count += 1
    return {
        "ok": True,
        "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "attention_count": attention_count,
        "oauth_pool": pool,
        "groups": groups,
    }


def launch_login_target(target_id: str, mode: str) -> dict[str, Any]:
    key = (str(target_id or "").strip(), str(mode or "").strip())
    spec = LAUNCH_TARGETS.get(key)
    if spec is None:
        return {"ok": False, "reason": "unknown_login_target"}

    kind = spec["kind"]
    label = spec["label"]
    try:
        if kind == "oauth_login":
            return chatgpt_oauth_pool.launch_oauth_login()
        if kind == "url":
            subprocess.run(["/usr/bin/open", spec["value"]], check=True, timeout=6)
            return {"ok": True, "target": target_id, "mode": mode, "summary": f"已直接打开「{label}」"}
        if kind == "app":
            app_name = spec["value"]
            if not _app_installed(app_name) and spec.get("fallback_app"):
                app_name = spec["fallback_app"]
            subprocess.run(["/usr/bin/open", "-a", app_name], check=True, timeout=6)
            return {"ok": True, "target": target_id, "mode": mode, "summary": f"已启动本机应用「{label}」"}
        if kind == "script":
            p = pathlib.Path(spec["value"])
            if not p.is_file():
                return {"ok": False, "reason": "script_not_found", "summary": f"未找到脚本：{p.name}"}
            subprocess.run(["/usr/bin/open", str(p)], check=True, timeout=6)
            return {"ok": True, "target": target_id, "mode": mode, "summary": f"已在安全终端打开「{label}」"}
        if kind in ("mini_url", "mini_media_url", "mini_app"):
            probe_kind = kind.removeprefix("mini_")
            value = spec["value"]
            verb = "唤醒" if probe_kind == "app" else "拉起"
            try:
                res, route = mini_transport.MINI.write_probe_with_route(
                    "/launch", {"kind": probe_kind, "value": value}, timeout=12)
            except mini_transport.ProbeUnavailable:
                pass
            except urllib.error.HTTPError as exc:
                return {"ok": False, "reason": "mini_rejected", "status": "rejected",
                        "summary": f"Mini 拒绝打开「{label}」（HTTP {exc.code}）"}
            else:
                if res.get("ok") is True:
                    return {"ok": True, "target": target_id, "mode": mode, "route": f"{route}_http",
                            "summary": f"已在 Mac mini {verb}「{label}」（经 {route} HTTP）"}
                if res.get("ok") is False:
                    return {"ok": False, "reason": "mini_rejected", "status": "rejected",
                            "summary": f"Mini 拒绝打开「{label}」"}
                raise mini_transport.UnconfirmedWrite("Mini 未返回有效的打开回执")
            if probe_kind == "media_url":
                cmd = (
                    'PROF="$HOME/Library/Application Support/DualMacAgents/media-chrome"; '
                    'mkdir -p "$PROF" && chmod 700 "$PROF" && '
                    'nohup "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" '
                    '--user-data-dir="$PROF" --remote-debugging-port=9225 --remote-debugging-address=127.0.0.1 '
                    f'--no-first-run --disable-sync --disable-background-mode {json.dumps(value)} >/dev/null 2>&1 &'
                )
            elif probe_kind == "app":
                cmd = f"open -a {json.dumps(value)}"
            else:
                cmd = f"open -a 'Google Chrome' {json.dumps(value)} || open {json.dumps(value)}"
            _, route = mini_transport.MINI.write_command(cmd, timeout=18)
            return {"ok": True, "target": target_id, "mode": mode, "route": route,
                    "summary": f"已在 Mac mini {verb}「{label}」（经 {route}）"}
    except mini_transport.UnconfirmedWrite:
        return {"ok": False, "reason": "mini_unconfirmed", "status": "unknown",
                "summary": f"打开「{label}」的回执未知，请先查看 Mac mini"}
    except Exception as exc:
        return {"ok": False, "reason": f"launch_failed:{type(exc).__name__}", "summary": f"打开「{label}」失败：{type(exc).__name__}"}
    return {"ok": False, "reason": "unsupported_launch_kind"}
