#!/usr/bin/env python3
"""Extensible Topology & Resource Registry for Fleet Cockpit.

Allows dynamically adding or removing data sources (X, YouTube, TikTok, etc.),
AI harnesses / model routes, stock data sources, devices, and automation tasks
across all 4 overview lanes with immediate backend persistence and frontend sync.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import pathlib
import re
import uuid
from contextlib import contextmanager
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "state"
REGISTRY_FILE = STATE_DIR / "topology_registry.json"

VALID_LANES = {"lane-ai", "lane-msg", "lane-quant", "lane-infra"}

PRESET_TEMPLATES: dict[str, list[dict[str, Any]]] = {
    "lane-ai": [
        {"kind": "harness", "label": "新 AI Harness", "sub": "接入 Magpie 统一路由", "col": 0, "target": "gw-ccs", "icon": "/assets/icons/magpie.png", "tab": "gw-providers"},
        {"kind": "model_route", "label": "新模型通道", "sub": "自定义 API / 本地模型", "col": 2, "source": "gw-ccs", "icon": "/assets/icons/magpie.png", "tab": "gw-providers"},
    ],
    "lane-msg": [
        {"kind": "source", "label": "TikTok 收藏", "sub": "视频抓取 + 自动转写", "col": 0, "target": "pipe-bilinote", "icon": "/assets/icons/douyin.png", "tab": "automations"},
        {"kind": "source", "label": "YouTube 频道", "sub": "订阅更新 + 字幕/转写", "col": 0, "target": "pipe-bilinote", "icon": "/assets/icons/youtube.png", "tab": "automations"},
        {"kind": "source", "label": "X 关注账号", "sub": "动态追踪 + 每日汇总", "col": 0, "target": "sw-grok", "icon": "/assets/icons/x.png", "tab": "automations"},
        {"kind": "automation", "label": "新定时 / 触发任务", "sub": "Hermes 调度执行", "col": 1, "source": "sw-hermes", "target": "out-obsidian", "icon": "/assets/icons/automator.png", "tab": "automations"},
    ],
    "lane-quant": [
        {"kind": "stock_source", "label": "新股票数据源", "sub": "Tushare / AkShare / 券商接口", "col": 0, "target": "sw-quant", "icon": "/assets/icons/stocks.png", "tab": "quant"},
        {"kind": "factor_pipe", "label": "新因子策略流水线", "sub": "自定义回测与入库", "col": 2, "source": "sw-quant", "target": "out-factors", "icon": "/assets/icons/factors.png", "tab": "quant"},
    ],
    "lane-infra": [
        {"kind": "device", "label": "新电脑 / 设备节点", "sub": "Tailscale / SSH 接入", "col": 0, "target": "net-ts", "icon": "/assets/icons/macmini.png", "tab": "fleet"},
        {"kind": "service", "label": "新基础设施服务", "sub": "数据库 / Docker / 代理", "col": 2, "source": "net-ts", "target": "out-guard", "icon": "/assets/icons/shield.png", "tab": "projects"},
    ],
}

DEFAULT_CONNECTORS: dict[str, dict[int, dict[str, str]]] = {
    "lane-ai": {
        0: {"target": "gw-ccs"},
        2: {"source": "gw-ccs"},
    },
    "lane-msg": {
        0: {"target": "sw-hermes"},
        1: {"target": "out-obsidian"},
        2: {"source": "sw-hermes", "target": "out-feishu"},
        3: {"source": "out-obsidian"},
    },
    "lane-quant": {
        0: {"target": "sw-quant"},
        1: {"target": "pipe-swarm"},
        2: {"source": "sw-quant", "target": "out-factors"},
        3: {"source": "pipe-swarm"},
    },
    "lane-infra": {
        0: {"target": "net-ts"},
        1: {"source": "hw-book", "target": "out-guard"},
        2: {"source": "net-ts", "target": "out-guard"},
        3: {"source": "net-ts"},
    },
}


@contextmanager
def _locked_registry():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = STATE_DIR / "topology_registry.lock"
    with open(lock_path, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "items": [],
        "hidden_ids": [],
        "updated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def _read_raw() -> dict[str, Any]:
    if not REGISTRY_FILE.exists():
        return _default_state()
    try:
        data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _default_state()
        data.setdefault("items", [])
        data.setdefault("hidden_ids", [])
        return data
    except Exception:
        return _default_state()


def _write_raw(data: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    tmp = REGISTRY_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(REGISTRY_FILE)


def _safe_str(val: Any, max_len: int = 120) -> str:
    return str(val or "").strip()[:max_len]


def _safe_id(val: Any) -> str:
    raw = re.sub(r"[^a-zA-Z0-9_-]", "-", str(val or "").strip())
    return raw[:48]


def get_registry() -> dict[str, Any]:
    with _locked_registry():
        data = _read_raw()
    return {
        "ok": True,
        "items": data.get("items") or [],
        "hidden_ids": data.get("hidden_ids") or [],
        "presets": PRESET_TEMPLATES,
        "updated_at": data.get("updated_at") or "",
    }


def add_item(payload: dict[str, Any]) -> dict[str, Any]:
    lane = _safe_str(payload.get("lane"), 32)
    if lane not in VALID_LANES:
        return {"ok": False, "error": f"不支持的板块: {lane}"}
    label = _safe_str(payload.get("label"), 64)
    if not label:
        return {"ok": False, "error": "名称不能为空"}
    try:
        col = int(payload.get("col", 0))
    except (TypeError, ValueError):
        col = 0
    col = max(0, min(3, col))
    kind = _safe_str(payload.get("kind") or "custom", 32)
    sub = _safe_str(payload.get("sub") or "自定义接入节点", 96)
    endpoint = _safe_str(payload.get("endpoint") or "", 200)
    schedule = _safe_str(payload.get("schedule") or "", 64)
    icon = _safe_str(payload.get("icon") or "/assets/icons/magpie.png", 120)
    if not icon.startswith("/assets/"):
        icon = "/assets/icons/magpie.png"
    tab = _safe_str(payload.get("tab") or "", 32)
    if not tab:
        tab = {"lane-ai": "gw-providers", "lane-msg": "automations", "lane-quant": "quant", "lane-infra": "fleet"}.get(lane, "overview")

    defaults = DEFAULT_CONNECTORS.get(lane, {}).get(col, {})
    source_id = _safe_id(payload.get("source") or defaults.get("source") or "")
    target_id = _safe_id(payload.get("target") or defaults.get("target") or "")
    item_id = _safe_id(payload.get("id")) or f"custom-{lane.split('-')[-1]}-{uuid.uuid4().hex[:6]}"

    item = {
        "id": item_id,
        "lane": lane,
        "col": col,
        "kind": kind,
        "label": label,
        "sub": sub,
        "endpoint": endpoint,
        "schedule": schedule,
        "icon": icon,
        "tab": tab,
        "source": source_id,
        "target": target_id,
        "state": "ok",
        "statusText": "已接入",
        "custom": True,
        "created_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
    }

    with _locked_registry():
        data = _read_raw()
        items = [x for x in (data.get("items") or []) if x.get("id") != item_id]
        items.append(item)
        data["items"] = items
        data["hidden_ids"] = [x for x in (data.get("hidden_ids") or []) if x != item_id]
        _write_raw(data)
    return {"ok": True, "item": item, "registry": get_registry()}


def delete_item(node_id: str) -> dict[str, Any]:
    nid = _safe_id(node_id)
    if not nid:
        return {"ok": False, "error": "缺少节点 ID"}
    with _locked_registry():
        data = _read_raw()
        items = data.get("items") or []
        before = len(items)
        items = [x for x in items if x.get("id") != nid]
        removed_custom = len(items) < before
        data["items"] = items
        if not removed_custom:
            hidden = list(data.get("hidden_ids") or [])
            if nid not in hidden:
                hidden.append(nid)
            data["hidden_ids"] = hidden
        _write_raw(data)
    return {"ok": True, "id": nid, "removed_custom": removed_custom, "registry": get_registry()}


def restore_hidden(node_id: str = "") -> dict[str, Any]:
    nid = _safe_id(node_id)
    with _locked_registry():
        data = _read_raw()
        if nid:
            data["hidden_ids"] = [x for x in (data.get("hidden_ids") or []) if x != nid]
        else:
            data["hidden_ids"] = []
        _write_raw(data)
    return {"ok": True, "registry": get_registry()}
