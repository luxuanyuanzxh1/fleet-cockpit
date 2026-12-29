#!/usr/bin/env python3
"""Real Alert-to-Agent Dispatcher for Fleet Cockpit.

Routes alerts on MacBook -> book-codex (or book-workbuddy fallback) and alerts on Mac mini -> mini-hermes
through the existing private dual-mac-agents Unix socket (`~/Library/Application Support/DualMacAgents/book.sock`),
and writes standardized receipts to interflow_bus.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import socket
import stat
import uuid
from typing import Any

import interflow_bus

BOOK_SOCKET = pathlib.Path.home() / "Library/Application Support/DualMacAgents/book.sock"
ALLOWED_PEERS = frozenset({
    "book-codex",
    "book-workbuddy",
    "book-hermes",
    "mini-hermes",
    "mini-codex",
})


def _bridge_call(tool_name: str, arguments: dict[str, Any], timeout: float = 20.0) -> dict[str, Any]:
    if not BOOK_SOCKET.exists():
        raise ConnectionError("dual-mac-agents 本地桥接 socket 未运行")
    info = BOOK_SOCKET.lstat()
    if info.st_uid != os.getuid() or not stat.S_ISSOCK(info.st_mode) or (info.st_mode & 0o077):
        raise PermissionError("dual-mac-agents socket 权限不安全")
    req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": arguments}}
    wire = json.dumps(req, ensure_ascii=False).encode("utf-8") + b"\n"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect(str(BOOK_SOCKET))
        with conn.makefile("rwb") as stream:
            stream.write(wire)
            stream.flush()
            raw = stream.readline()
    if not raw:
        raise ConnectionError("dual-mac-agents 未返回响应")
    resp = json.loads(raw.decode("utf-8"))
    if "error" in resp:
        err = resp["error"]
        raise RuntimeError(str(err.get("message") or err))
    result = resp.get("result") or {}
    if isinstance(result, dict) and isinstance(result.get("content"), list):
        for item in result["content"]:
            if item.get("type") == "text":
                try:
                    return json.loads(item["text"])
                except Exception:
                    return {"raw_text": item["text"]}
    return result if isinstance(result, dict) else {"result": result}


def pick_peer_for_alert(host: str, category: str = "", explicit_peer: str = "") -> tuple[str, str]:
    if explicit_peer in ALLOWED_PEERS:
        label = "Mac mini Hermes" if explicit_peer.startswith("mini-") else f"MacBook {explicit_peer.split('-', 1)[1].capitalize()}"
        return explicit_peer, label
    h = (host or "").lower()
    cat = (category or "").lower()
    if h == "mini" or any(k in cat for k in ("股票", "行情", "双机网络", "后台任务", "自动化", "设备集群")):
        return "mini-hermes", "Mac mini Hermes"
    return "book-codex", "MacBook Codex"


def dispatch_alert_to_agent(
    *,
    title: str,
    detail: str = "",
    category: str = "",
    host: str = "book",
    target_peer: str = "",
    target_tab: str = "",
) -> dict[str, Any]:
    clean_title = str(title or "").strip()[:160]
    clean_detail = str(detail or "").strip()[:320]
    if not clean_title:
        return {"ok": False, "reason": "missing_alert_title"}
    peer, peer_label = pick_peer_for_alert(host, category, target_peer)
    client_id = f"cockpit-alert-{uuid.uuid4().hex[:12]}"
    prompt = (
        f"【来自全设备中控台的一键排障派单】\n"
        f"- 问题标题：{clean_title}\n"
        f"- 分类：{category or '系统提醒'} · 所属主机：{host or 'auto'} · 关联页面：{target_tab or 'overview'}\n"
        f"- 详情：{clean_detail or '无额外说明'}\n\n"
        "请你立刻核查该问题根因：属于安全无害自愈（如重启探针/刷新健康检查/重连通道）的可直接修复并实测复核；"
        "涉及删数据、改凭据、付款或高风险变更的只给出精确修复建议，不擅自执行。最后用 3 行中文汇报现状与结果。"
    )
    bridge_ok = False
    session_id = ""
    bridge_error = ""
    bridge_reply: dict[str, Any] = {}
    try:
        bridge_reply = _bridge_call(
            "start_session",
            {
                "peer": peer,
                "workspace": "check",
                "text": prompt,
                "client_id": client_id,
            },
            timeout=18.0,
        )
        session_id = str(bridge_reply.get("session_id") or bridge_reply.get("id") or "")
        bridge_ok = not bool(bridge_reply.get("isError") or bridge_reply.get("error"))
        if not bridge_ok:
            bridge_error = str(bridge_reply.get("error") or bridge_reply.get("message") or "bridge_rejected")[:180]
    except Exception as exc:
        bridge_error = str(exc)[:180]

    to_node = "sw-hermes" if peer.startswith("mini-") else "sw-codex"
    try:
        interflow_bus.dispatch_control(
            from_node="cockpit",
            to_node=to_node,
            cmd="message",
            message=f"一键派单给 {peer_label}：{clean_title}（session={session_id or 'fallback'}）",
        )
    except Exception:
        pass

    return {
        "ok": bridge_ok,
        "peer": peer,
        "peer_label": peer_label,
        "session_id": session_id,
        "client_id": client_id,
        "dispatched_at": dt.datetime.now().isoformat(timespec="seconds"),
        "summary": (
            f"已派单给 {peer_label} 处理「{clean_title}」" + (f"（会话 {session_id[:16]}）" if session_id else "")
            if bridge_ok
            else f"派单给 {peer_label} 失败：{bridge_error}"
        ),
        "error": bridge_error if not bridge_ok else "",
    }
