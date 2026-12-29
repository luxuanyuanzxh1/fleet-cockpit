#!/usr/bin/env python3
"""Unified Recharge/Payment Entry + Real-Time Balance/Expiry Monitor + China Personal Ledger Bridge.

Zero-secret invariant:
- Queries upstream provider balance APIs strictly inside memory using existing local credentials.
- NEVER returns, logs, or writes API keys, tokens, passwords, or bank card numbers.
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from typing import Any

import magpie_control
import chatgpt_oauth_pool
from history_ranges import HistoryWindow, history_window

HOME = pathlib.Path.home()
STATE_DIR = HOME / "Library/Application Support/DualMacAgents"
SUBS_FILE = STATE_DIR / "billing_subscriptions.json"
BALANCE_CACHE_FILE = STATE_DIR / "billing_balance_cache.json"
ALERT_STATE_FILE = STATE_DIR / "billing_alert_state.json"
WORKBUDDY_BALANCE_FILE = STATE_DIR / "workbuddy-balance.json"
LOCAL_ASSISTANT_CFG_FILE = HOME / ".config/fleet-cockpit/channel.json"

P62_PS = HOME / "Desktop/Workspace/projects/project-0062-个人AI任务中心/integrations/personal-suite"
if str(P62_PS) not in sys.path:
    sys.path.insert(0, str(P62_PS))

from optional_dependencies import (
    dependency_available,
    ledger_defaults,
    optional_module,
    unavailable_receipt,
)

ledger_agent = optional_module("ledger_agent", defaults=ledger_defaults(HOME))
feishu_hub_push = optional_module("feishu_hub_push", defaults={"load_hub_config": dict})

_LOCK = threading.Lock()
_CACHE_TTL_SEC = 120.0
_ALERT_COOLDOWN_SEC = 12 * 3600


DEFAULT_CATALOG: list[dict[str, Any]] = [
    # Relays & Paid AI Software (Qinglan + Grok Bot Alipay + ChatGPT + WorkBuddy)
    {
        "id": "qinglan",
        "name": "青蓝 API 中转站",
        "group": "relay_software",
        "icon": "/assets/icons/gemini.png",
        "glyph": "route",
        "url": "https://qinglanapi.top/purchase",
        "console_url": "https://qinglanapi.top/dashboard",
        "billing_type": "balance",
        "currency": "USD",
        "low_threshold": 5.0,
        "pay_methods": ["支付宝", "微信"],
        "live_probe": "qinglan",
        "desc": "Hermes / 备用 Gemini 主力中转站（实时查余额）",
    },
    {
        "id": "grokbot-alipay",
        "name": "Grok Bot / Cursor（支付宝续费）",
        "group": "relay_software",
        "icon": "/assets/icons/grokbot.png",
        "glyph": "credit-card",
        "url": "https://cursor.com/dashboard?tab=billing",
        "console_url": "https://cursor.com/dashboard/spending",
        "billing_type": "subscription",
        "currency": "CNY",
        "monthly_cost": 200.0,
        "warn_days": 5,
        "pay_methods": ["支付宝"],
        "live_probe": "none",
        "desc": "Grok Bot 与 Cursor 共用计费后台，支持直接支付宝续费与用量查询",
    },
    {
        "id": "chatgpt-plus",
        "name": "ChatGPT 会员 / OpenAI API",
        "group": "relay_software",
        "icon": "/assets/icons/codex.png",
        "glyph": "key-round",
        "url": "https://chatgpt.com/#settings/Subscription",
        "console_url": "https://platform.openai.com/settings/organization/billing/overview",
        "billing_type": "subscription",
        "currency": "USD",
        "monthly_cost": 20.0,
        "warn_days": 5,
        "pay_methods": ["支付宝/App Store", "外币卡"],
        "live_probe": "chatgpt_pool",
        "desc": "21003 官方 OAuth 账号池与 OpenAI API 账单统一入口",
    },
    {
        "id": "workbuddy",
        "name": "WorkBuddy 积分与会员",
        "group": "relay_software",
        "icon": "/assets/icons/workbuddy.png",
        "glyph": "sparkles",
        "url": "https://copilot.tencent.com/",
        "console_url": "https://copilot.tencent.com/",
        "billing_type": "credits",
        "currency": "积分",
        "low_threshold": 150.0,
        "warn_days": 5,
        "pay_methods": ["微信", "支付宝"],
        "live_probe": "workbuddy",
        "desc": "HY4 Free 免费主力底座与积分余额观测",
    },
]

DEFAULT_BY_ID = {item["id"]: item for item in DEFAULT_CATALOG}


def _atomic_write_json(path: pathlib.Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.chmod(tmp, 0o600)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _load_json(path: pathlib.Path, default: Any) -> Any:
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


def _load_subscriptions_store() -> dict[str, Any]:
    data = _load_json(SUBS_FILE, {})
    if not isinstance(data, dict):
        data = {}
    overrides = data.get("overrides") if isinstance(data.get("overrides"), dict) else {}
    custom = data.get("custom") if isinstance(data.get("custom"), list) else []
    return {"overrides": overrides, "custom": custom}


def _safe_https_url(url: str) -> str:
    s = str(url or "").strip()
    if not s:
        return ""
    p = urllib.parse.urlparse(s)
    if p.scheme != "https" or not p.netloc:
        return ""
    return s


def _merged_items() -> list[dict[str, Any]]:
    st = _load_subscriptions_store()
    overrides = st["overrides"]
    out: list[dict[str, Any]] = []
    for base in DEFAULT_CATALOG:
        item = dict(base)
        ov = overrides.get(item["id"])
        if isinstance(ov, dict):
            for k in (
                "name", "url", "console_url", "billing_type", "currency",
                "low_threshold", "monthly_cost", "expires_at", "warn_days",
                "manual_balance", "manual_updated_at", "notes", "pay_methods",
            ):
                if k in ov and ov[k] not in (None, ""):
                    item[k] = ov[k]
            if "manual_balance" in ov and ov["manual_balance"] == "":
                item["manual_balance"] = None
            if "expires_at" in ov and ov["expires_at"] == "":
                item["expires_at"] = ""
        item["is_custom"] = False
        out.append(item)
    for raw in st["custom"]:
        if not isinstance(raw, dict) or not raw.get("id") or not raw.get("name"):
            continue
        item = {
            "id": str(raw["id"]),
            "name": str(raw["name"]),
            "group": str(raw.get("group") or "infra_tools"),
            "icon": "",
            "glyph": "wallet",
            "url": _safe_https_url(str(raw.get("url") or "")),
            "console_url": _safe_https_url(str(raw.get("console_url") or raw.get("url") or "")),
            "billing_type": str(raw.get("billing_type") or "subscription"),
            "currency": str(raw.get("currency") or "CNY"),
            "low_threshold": raw.get("low_threshold"),
            "monthly_cost": raw.get("monthly_cost"),
            "expires_at": str(raw.get("expires_at") or ""),
            "warn_days": int(raw.get("warn_days") or 5),
            "manual_balance": raw.get("manual_balance"),
            "manual_updated_at": str(raw.get("manual_updated_at") or ""),
            "pay_methods": raw.get("pay_methods") or ["支付宝"],
            "live_probe": "none",
            "desc": str(raw.get("desc") or "自定义订阅或充值渠道"),
            "notes": str(raw.get("notes") or ""),
            "is_custom": True,
        }
        out.append(item)
    return out


def _load_magpie_balance_keys() -> dict[str, str]:
    hosts = {"deepseek": "api.deepseek.com", "kimi": "api.moonshot.cn"}
    keys: dict[str, str] = {}
    for provider in magpie_control._load_providers():
        pid, key, endpoint = provider.get("id"), provider.get("key"), provider.get("chat")
        if not isinstance(pid, str) or pid not in hosts or not isinstance(key, str) or not isinstance(endpoint, str):
            continue
        try:
            url = urllib.parse.urlsplit(endpoint)
            if url.scheme == "https" and url.netloc.lower() == hosts[pid] and key.strip():
                keys.setdefault(pid, key.strip())
        except ValueError:
            continue
    return keys


def _probe_deepseek(key: str) -> dict[str, Any]:
    if not key:
        return {"ok": False, "source": "unavailable", "note": "Magpie 未提供 DeepSeek 官方余额查询凭据"}
    ctx = magpie_control._tls_context()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
    req = urllib.request.Request(
        "https://api.deepseek.com/user/balance",
        headers={"Authorization": f"Bearer {key}", "User-Agent": "FleetCockpit-Billing/1.0"},
    )
    with opener.open(req, timeout=6) as resp:
        data = json.loads(resp.read().decode("utf-8", "ignore"))
    infos = data.get("balance_infos") or []
    first = infos[0] if infos else {}
    bal = float(first.get("total_balance") or 0.0)
    curr = str(first.get("currency") or "CNY")
    return {
        "ok": True,
        "source": "live_api",
        "balance": round(bal, 2),
        "currency": curr,
        "note": f"赠送 {first.get('granted_balance', '0')} · 充值 {first.get('topped_up_balance', '0')}",
    }


def _probe_kimi(key: str) -> dict[str, Any]:
    if not key:
        return {"ok": False, "source": "unavailable", "note": "Magpie 未提供 Kimi 官方余额查询凭据"}
    ctx = magpie_control._tls_context()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
    req = urllib.request.Request(
        "https://api.moonshot.cn/v1/users/me/balance",
        headers={"Authorization": f"Bearer {key}", "User-Agent": "FleetCockpit-Billing/1.0"},
    )
    with opener.open(req, timeout=6) as resp:
        data = json.loads(resp.read().decode("utf-8", "ignore"))
    d = data.get("data") or {}
    bal = float(d.get("available_balance") or 0.0)
    return {
        "ok": True,
        "source": "live_api",
        "balance": round(bal, 2),
        "currency": "CNY",
        "note": f"现金 {float(d.get('cash_balance') or 0.0):.2f} · 代金券 {float(d.get('voucher_balance') or 0.0):.2f}",
    }


def _probe_qinglan() -> dict[str, Any]:
    if not LOCAL_ASSISTANT_CFG_FILE.is_file():
        return {"ok": False, "source": "unavailable", "note": "未配置青蓝控制台账号"}
    try:
        q = (json.loads(LOCAL_ASSISTANT_CFG_FILE.read_text(encoding="utf-8")) or {}).get("qinglan") or {}
    except Exception:
        return {"ok": False, "source": "unavailable", "note": "青蓝配置读取失败"}
    email = str(q.get("email") or "").strip()
    password = str(q.get("password") or "").strip()
    if not email or not password:
        return {"ok": False, "source": "unavailable", "note": "缺少青蓝账号信息"}
    ctx = magpie_control._tls_context()
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx))
    req = urllib.request.Request(
        "https://qinglanapi.top/api/v1/auth/login",
        data=json.dumps({"email": email, "password": password}).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "FleetCockpit-Billing/1.0"},
        method="POST",
    )
    with opener.open(req, timeout=8) as r:
        tok = (json.loads(r.read().decode("utf-8", "ignore")).get("data") or {}).get("access_token") or ""
    if not tok:
        return {"ok": False, "source": "error", "note": "青蓝登录未返回令牌"}
    req2 = urllib.request.Request(
        "https://qinglanapi.top/api/v1/auth/me",
        headers={"Authorization": f"Bearer {tok}", "User-Agent": "FleetCockpit-Billing/1.0"},
    )
    with opener.open(req2, timeout=8) as r:
        me = json.loads(r.read().decode("utf-8", "ignore")).get("data") or {}
    bal = float(me.get("balance") or 0.0)
    recharged = float(me.get("total_recharged") or 0.0)
    return {
        "ok": True,
        "source": "live_api",
        "balance": round(bal, 2),
        "currency": "USD",
        "note": f"累计充值 ${recharged:.2f} · 账号状态 {me.get('status', 'active')}",
    }


def _probe_workbuddy() -> dict[str, Any]:
    if not WORKBUDDY_BALANCE_FILE.is_file():
        return {"ok": False, "source": "unavailable", "note": "未生成积分快照"}
    try:
        d = json.loads(WORKBUDDY_BALANCE_FILE.read_text(encoding="utf-8"))
        total = float(d.get("total_credits") or 0.0)
        return {
            "ok": True,
            "source": "local_snapshot",
            "balance": round(total, 2),
            "currency": "积分",
            "observed_at": str(d.get("observed_at") or ""),
            "note": f"基础 {d.get('base_credits', 0)} · 奖励 {d.get('reward_credits', 0)}",
        }
    except Exception:
        return {"ok": False, "source": "error", "note": "WorkBuddy 快照解析失败"}


def _probe_chatgpt_pool() -> dict[str, Any]:
    pool = chatgpt_oauth_pool.get_pool_status(auto_sync=False)
    healthy = int(pool.get("healthy") or 0)
    total = int(pool.get("total") or 0)
    accts = pool.get("accounts") or []
    plan = str(accts[0].get("plan") or "plus") if accts else "未知"
    exp_str = str(accts[0].get("expires_at") or "") if accts else ""
    return {
        "ok": healthy > 0,
        "source": "local_pool",
        "balance": None,
        "note": f"{healthy}/{total} 官方账号在线 ({plan}) · OAuth 续签至 {exp_str or '未知'}",
    }


def _run_live_probes() -> dict[str, Any]:
    keys = _load_magpie_balance_keys()
    results: dict[str, Any] = {}
    tasks = {
        "deepseek": lambda: _probe_deepseek(keys.get("deepseek", "")),
        "kimi": lambda: _probe_kimi(keys.get("kimi", "")),
        "qinglan": _probe_qinglan,
        "workbuddy": _probe_workbuddy,
        "chatgpt_pool": _probe_chatgpt_pool,
    }
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        fut_map = {name: pool.submit(fn) for name, fn in tasks.items()}
        for name, fut in fut_map.items():
            try:
                results[name] = fut.result(timeout=9)
            except Exception as exc:
                results[name] = {"ok": False, "source": "error", "note": f"探测超时或失败 ({type(exc).__name__})"}
    return {
        "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "ts": time.time(),
        "probes": results,
    }


def refresh_balances(*, force: bool = True) -> dict[str, Any]:
    with _LOCK:
        cached = _load_json(BALANCE_CACHE_FILE, {})
        age = time.time() - float(cached.get("ts") or 0.0)
        if not force and cached.get("probes") and age < _CACHE_TTL_SEC:
            return cached
        fresh = _run_live_probes()
        _atomic_write_json(BALANCE_CACHE_FILE, fresh)
        return fresh


def _days_until(date_str: str) -> int | None:
    s = str(date_str or "").strip()
    if not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", s):
        return None
    try:
        target = dt.date.fromisoformat(s)
        return (target - dt.date.today()).days
    except ValueError:
        return None


def _evaluate_item(item: dict[str, Any], probe: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(item)
    p = probe if isinstance(probe, dict) else {}
    live_bal = p.get("balance")
    manual_bal = merged.get("manual_balance")
    try:
        manual_bal_f = float(manual_bal) if isinstance(manual_bal, (int, float, str)) and manual_bal != "" else None
    except (TypeError, ValueError):
        manual_bal_f = None

    if isinstance(live_bal, (int, float)):
        balance = round(float(live_bal), 2)
        bal_source = str(p.get("source") or "live_api")
        currency = str(p.get("currency") or merged.get("currency") or "CNY")
    elif manual_bal_f is not None:
        balance = round(manual_bal_f, 2)
        bal_source = "manual"
        currency = str(merged.get("currency") or "CNY")
    else:
        balance = None
        bal_source = str(p.get("source") or "manual_needed")
        currency = str(merged.get("currency") or "CNY")

    low_thr = merged.get("low_threshold")
    try:
        low_thr_f = float(low_thr) if isinstance(low_thr, (int, float, str)) and low_thr != "" else None
    except (TypeError, ValueError):
        low_thr_f = None

    exp = str(merged.get("expires_at") or "").strip()
    days_left = _days_until(exp)
    warn_days = int(merged.get("warn_days") or 5)

    alert_level = "ok"
    alert_reason = ""
    if balance is not None and low_thr_f is not None and low_thr_f > 0:
        if balance <= low_thr_f * 0.5:
            alert_level = "critical"
            alert_reason = f"余额仅剩 {balance:g} {currency}，严重低于警戒线 ({low_thr_f:g})"
        elif balance <= low_thr_f:
            alert_level = "warn"
            alert_reason = f"余额剩余 {balance:g} {currency}，已低于提醒线 ({low_thr_f:g})"

    if days_left is not None:
        if days_left <= 0:
            alert_level = "critical"
            alert_reason = f"会员已于 {exp} 到期" if days_left < 0 else "会员今日到期，请及时续费"
        elif days_left <= min(2, warn_days):
            if alert_level != "critical":
                alert_level = "critical"
                alert_reason = f"会员仅剩 {days_left} 天到期（{exp}）"
        elif days_left <= warn_days and alert_level == "ok":
            alert_level = "warn"
            alert_reason = f"会员还有 {days_left} 天到期（{exp}）"

    if alert_level == "ok" and balance is None and days_left is None and merged.get("live_probe") == "none":
        alert_level = "manual"

    merged.update({
        "balance": balance,
        "currency": currency,
        "balance_source": bal_source,
        "probe_note": str(p.get("note") or ""),
        "observed_at": str(p.get("observed_at") or ""),
        "days_left": days_left,
        "alert_level": alert_level,
        "alert_reason": alert_reason,
    })
    return merged


def get_billing_hub(*, force_refresh: bool = False) -> dict[str, Any]:
    cache = refresh_balances(force=force_refresh)
    raw_probes = cache.get("probes")
    probes: dict[str, Any] = raw_probes if isinstance(raw_probes, dict) else {}
    items = [_evaluate_item(it, probes.get(str(it.get("live_probe") or ""))) for it in _merged_items()]

    alerts = [
        {
            "id": it["id"],
            "name": it["name"],
            "level": it["alert_level"],
            "reason": it["alert_reason"],
            "url": it["url"],
            "balance": it["balance"],
            "currency": it["currency"],
            "days_left": it["days_left"],
        }
        for it in items
        if it["alert_level"] in ("critical", "warn")
    ]
    alerts.sort(key=lambda a: (0 if a["level"] == "critical" else 1, a["name"]))

    cny_total = round(sum(it["balance"] for it in items if isinstance(it["balance"], (int, float)) and it["currency"] == "CNY"), 2)
    usd_total = round(sum(it["balance"] for it in items if isinstance(it["balance"], (int, float)) and it["currency"] == "USD"), 2)
    monthly_cny = 0.0
    monthly_usd = 0.0
    for it in items:
        mc = it.get("monthly_cost")
        if mc in (None, ""):
            continue
        try:
            mcf = float(mc) if isinstance(mc, (int, float, str)) else 0.0
        except (TypeError, ValueError):
            continue
        if it.get("currency") == "USD":
            monthly_usd += mcf
        elif it.get("currency") == "CNY":
            monthly_cny += mcf

    group_meta = [
        ("relay_software", "中转站与付费 AI 软件（含 Grok Bot 支付宝入口）", "青蓝 API 实时查余，Grok Bot / Cursor 支持支付宝续费，ChatGPT 与 WorkBuddy 自动联动"),
    ]
    groups = [
        {
            "id": gid,
            "title": title,
            "desc": desc,
            "items": [it for it in items if it.get("group") == gid],
        }
        for gid, title, desc in group_meta
    ]
    custom_items = [it for it in items if it.get("group") != "relay_software"]
    if custom_items:
        groups.append({
            "id": "custom_other",
            "title": "其他自定义订阅",
            "desc": "手动新增的自定义付费与到期监控项",
            "items": custom_items,
        })

    return {
        "ok": True,
        "updated_at": str(cache.get("updated_at") or dt.datetime.now().isoformat(timespec="seconds")),
        "summary": {
            "total_items": len(items),
            "alert_count": len(alerts),
            "critical_count": sum(1 for a in alerts if a["level"] == "critical"),
            "cny_balance_total": cny_total,
            "usd_balance_total": usd_total,
            "monthly_cny_est": round(monthly_cny, 2),
            "monthly_usd_est": round(monthly_usd, 2),
        },
        "alerts": alerts,
        "groups": groups,
    }


def cached_alerts_only() -> list[dict[str, Any]]:
    """Fast (<1ms) local-only billing alert evaluation using cached probes (never blocks overview)."""
    cache = _load_json(BALANCE_CACHE_FILE, {})
    probes = cache.get("probes") if isinstance(cache.get("probes"), dict) else {}
    items = [_evaluate_item(it, probes.get(str(it.get("live_probe") or ""))) for it in _merged_items()]
    alerts = [
        {
            "id": it["id"],
            "name": it["name"],
            "level": it["alert_level"],
            "reason": it["alert_reason"],
            "url": it["url"],
            "balance": it["balance"],
            "currency": it["currency"],
            "days_left": it["days_left"],
        }
        for it in items
        if it["alert_level"] in ("critical", "warn")
    ]
    alerts.sort(key=lambda a: (0 if a["level"] == "critical" else 1, a["name"]))
    return alerts


def save_subscription(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "reason": "invalid_payload"}
    item_id = re.sub(r"[^a-zA-Z0-9_-]", "-", str(payload.get("id") or "").strip()).strip("-")
    is_new = not item_id or item_id not in DEFAULT_BY_ID
    if not item_id:
        item_id = f"sub-{int(time.time())}"

    url = str(payload.get("url") or "").strip()
    if url and not _safe_https_url(url):
        return {"ok": False, "reason": "url_must_be_https"}
    console_url = str(payload.get("console_url") or "").strip()
    if console_url and not _safe_https_url(console_url):
        return {"ok": False, "reason": "console_url_must_be_https"}

    exp = str(payload.get("expires_at") or "").strip()
    if exp and not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", exp):
        return {"ok": False, "reason": "invalid_expires_at"}

    def _opt_float(key: str) -> float | str | None:
        v = payload.get(key)
        if v is None or str(v).strip() == "":
            return ""
        try:
            return round(float(v), 2)
        except (TypeError, ValueError):
            raise ValueError(f"invalid_{key}")

    try:
        low_thr = _opt_float("low_threshold")
        monthly_cost = _opt_float("monthly_cost")
        manual_balance = _opt_float("manual_balance")
        warn_days_raw = payload.get("warn_days")
        warn_days = int(warn_days_raw) if isinstance(warn_days_raw, (int, float, str)) and str(warn_days_raw).strip() else 5
    except ValueError as exc:
        return {"ok": False, "reason": str(exc)}

    with _LOCK:
        st = _load_subscriptions_store()
        if item_id in DEFAULT_BY_ID:
            ov = dict(st["overrides"].get(item_id) or {})
            if url:
                ov["url"] = url
            if console_url:
                ov["console_url"] = console_url
            for k, val in (
                ("low_threshold", low_thr),
                ("monthly_cost", monthly_cost),
                ("manual_balance", manual_balance),
            ):
                if val == "":
                    ov.pop(k, None)
                else:
                    ov[k] = val
            if manual_balance not in ("", None):
                ov["manual_updated_at"] = dt.date.today().isoformat()
            if exp:
                ov["expires_at"] = exp
            elif "expires_at" in payload:
                ov.pop("expires_at", None)
            ov["warn_days"] = max(1, min(60, warn_days))
            if "notes" in payload:
                ov["notes"] = str(payload.get("notes") or "")[:200]
            st["overrides"][item_id] = ov
        else:
            name = str(payload.get("name") or "").strip()[:60]
            if not name:
                return {"ok": False, "reason": "missing_name"}
            if not url:
                return {"ok": False, "reason": "missing_https_url"}
            rec = {
                "id": item_id,
                "name": name,
                "group": str(payload.get("group") or "custom_other") if str(payload.get("group") or "") in ("model_api", "relay_software", "custom_other") else "custom_other",
                "url": url,
                "console_url": console_url or url,
                "billing_type": str(payload.get("billing_type") or "subscription"),
                "currency": str(payload.get("currency") or "CNY")[:8],
                "low_threshold": None if low_thr == "" else low_thr,
                "monthly_cost": None if monthly_cost == "" else monthly_cost,
                "manual_balance": None if manual_balance == "" else manual_balance,
                "manual_updated_at": dt.date.today().isoformat() if manual_balance not in ("", None) else "",
                "expires_at": exp,
                "warn_days": max(1, min(60, warn_days)),
                "pay_methods": payload.get("pay_methods") if isinstance(payload.get("pay_methods"), list) else ["支付宝"],
                "desc": str(payload.get("desc") or "自定义付费监控项")[:120],
                "notes": str(payload.get("notes") or "")[:200],
            }
            st["custom"] = [c for c in st["custom"] if str(c.get("id")) != item_id] + [rec]
        _atomic_write_json(SUBS_FILE, st)
    return {"ok": True, "id": item_id, "created": is_new, "hub": get_billing_hub(force_refresh=False)}


def delete_subscription(item_id: str) -> dict[str, Any]:
    cid = str(item_id or "").strip()
    if not cid:
        return {"ok": False, "reason": "missing_id"}
    with _LOCK:
        st = _load_subscriptions_store()
        if cid in DEFAULT_BY_ID:
            if cid in st["overrides"]:
                st["overrides"].pop(cid, None)
                _atomic_write_json(SUBS_FILE, st)
            return {"ok": True, "id": cid, "reset_default": True, "hub": get_billing_hub(force_refresh=False)}
        before = len(st["custom"])
        st["custom"] = [c for c in st["custom"] if str(c.get("id")) != cid]
        if len(st["custom"]) == before:
            return {"ok": False, "reason": "subscription_not_found"}
        _atomic_write_json(SUBS_FILE, st)
    return {"ok": True, "id": cid, "deleted": True, "hub": get_billing_hub(force_refresh=False)}


def open_billing_url(item_id: str, *, mode: str = "pay") -> dict[str, Any]:
    cid = str(item_id or "").strip()
    items = {it["id"]: it for it in _merged_items()}
    it = items.get(cid)
    if not it:
        return {"ok": False, "reason": "unknown_billing_target"}
    target = it.get("console_url") if mode == "console" else it.get("url")
    safe = _safe_https_url(str(target or it.get("url") or ""))
    if not safe:
        return {"ok": False, "reason": "invalid_target_url"}
    subprocess.run(["/usr/bin/open", safe], check=True, timeout=6)
    return {"ok": True, "id": cid, "mode": mode, "url": safe, "summary": f"已打开「{it['name']}」付费页面"}


def check_and_notify_alerts(*, force: bool = False) -> dict[str, Any]:
    hub = get_billing_hub(force_refresh=force)
    alerts = hub.get("alerts") or []
    if not alerts:
        return {"ok": True, "sent": False, "reason": "no_billing_alerts", "alert_count": 0}

    sig = "|".join(f"{a['id']}:{a['level']}:{a.get('balance')}:{a.get('days_left')}" for a in alerts)
    state = _load_json(ALERT_STATE_FILE, {})
    now = time.time()
    if not force and state.get("sig") == sig and (now - float(state.get("sent_at") or 0.0)) < _ALERT_COOLDOWN_SEC:
        return {"ok": True, "sent": False, "reason": "cooldown", "alert_count": len(alerts), "alerts": alerts}

    if feishu_hub_push is None:
        return {"ok": False, "sent": False, "reason": "feishu_push_unavailable", "alerts": alerts}

    lines = [
        f"- **{a['name']}**（{'紧急' if a['level'] == 'critical' else '注意'}）：{a['reason']} → [去充值]({a['url']})"
        for a in alerts[:12]
    ]
    card = {
        "schema": "2.0",
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"余额与会员到期预警（{len(alerts)} 项）"},
            "template": "red" if any(a["level"] == "critical" for a in alerts) else "orange",
        },
        "body": {
            "elements": [
                {"tag": "markdown", "content": "\n".join(lines)},
                {"tag": "markdown", "content": "可在「全设备中控台 → 付费与记账」查看全部余额与续费直达入口。"},
            ]
        },
    }
    try:
        cfg = feishu_hub_push.load_hub_config()
        receipt = feishu_hub_push.send_card("approval", card, cfg=cfg)
        if receipt.get("ok"):
            _atomic_write_json(ALERT_STATE_FILE, {"sig": sig, "sent_at": now, "count": len(alerts)})
            return {"ok": True, "sent": True, "alert_count": len(alerts), "receipt": receipt}
        return {"ok": False, "sent": False, "reason": str(receipt.get("reason") or "send_failed"), "receipt": receipt}
    except Exception as exc:
        return {"ok": False, "sent": False, "reason": str(exc)[:120]}


# ---------------------------------------------------------------------------
# China Personal Ledger Bridge (Alipay / WeChat / Daily Quick Note)
# ---------------------------------------------------------------------------

def _detect_tailscale_ip() -> str:
    try:
        out = subprocess.check_output(["/sbin/ifconfig"], timeout=2, text=True)
        for m in re.finditer(r"inet (100\.\d+\.\d+\.\d+)\b", out):
            return m.group(1)
    except Exception:
        pass
    return "127.0.0.1"


def get_ledger_snapshot(
    *,
    month: str = "",
    method: str = "",
    category: str = "",
    query: str = "",
    limit: int = 120,
) -> dict[str, Any]:
    if not dependency_available(ledger_agent):
        return unavailable_receipt("ledger_agent")
    store = ledger_agent.LedgerStore()
    snap = store.analytics(month=month, method=method, category=category, query=query, limit=limit)
    md_dir = ledger_agent.cl.get_km_dir("个人账本")
    md_file = md_dir / f"{snap['month']}.md"
    snap["obsidian_file"] = str(md_file)
    snap["obsidian_exists"] = md_file.is_file()
    snap["categories_available"] = [c for c, _ in ledger_agent.CATEGORY_RULES] + ["其他"]
    snap["methods_available"] = ["微信", "支付宝", "银行卡(手动)", "其他"]
    ts_ip = _detect_tailscale_ip()
    snap["iphone_shortcut_hint"] = {
        "endpoint": f"http://{ts_ip}:20002/api/actions/ledger-add",
        "sample_body": {"text": "午饭 35 微信"},
    }
    return snap


def get_ledger_history(period: str, start: str = "", end: str = "") -> dict[str, Any]:
    if not dependency_available(ledger_agent):
        return unavailable_receipt("ledger_agent")
    window = history_window(period, start, end)
    if window.bucket == "hour":
        window = HistoryWindow(window.start, window.stop, "day")
    length = 7 if window.bucket == "month" else 10
    buckets = {key: {"month": key, "expense": 0.0, "income": 0.0, "count": 0} for key in window.keys()}
    path = ledger_agent.DEFAULT_DB
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            for key, direction, amount, count in db.execute(
                "SELECT substr(tx_date, 1, ?) AS bucket, direction, SUM(amount), COUNT(*) "
                "FROM ledger_entries WHERE tx_date >= ? AND tx_date < ? GROUP BY bucket, direction",
                (length, window.start.date().isoformat(), window.stop.date().isoformat()),
            ):
                if key in buckets:
                    if direction in ("expense", "income"):
                        buckets[key][direction] += round(amount, 2)
                    buckets[key]["count"] += count
    return {"ok": True, **window.metadata(), "rows": list(buckets.values())}


def add_ledger_entry(payload: dict[str, Any]) -> dict[str, Any]:
    if not dependency_available(ledger_agent):
        return unavailable_receipt("ledger_agent")
    if not isinstance(payload, dict):
        return {"ok": False, "reason": "invalid_payload"}
    store = ledger_agent.LedgerStore()
    raw_text = str(payload.get("text") or "").strip()
    if raw_text and payload.get("amount") in (None, ""):
        try:
            parsed = ledger_agent.parse_natural_expense(raw_text)
        except ValueError as exc:
            return {"ok": False, "reason": str(exc)}
        tx_date = str(payload.get("tx_date") or parsed["tx_date"])
        direction = str(payload.get("direction") or parsed["direction"])
        amount = float(parsed["amount"])
        category = str(payload.get("category") or parsed["category"])
        method = str(payload.get("method") or parsed["method"])
        note = str(payload.get("note") or parsed["note"])
    else:
        raw_amount = payload.get("amount")
        try:
            if not isinstance(raw_amount, (int, float, str)):
                raise ValueError
            amount = float(raw_amount)
        except (TypeError, ValueError):
            return {"ok": False, "reason": "invalid_amount"}
        if amount <= 0 or amount > 10_000_000:
            return {"ok": False, "reason": "invalid_amount_range"}
        tx_date = str(payload.get("tx_date") or ledger_agent.cl.today_str()).strip()
        if not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", tx_date):
            return {"ok": False, "reason": "invalid_tx_date"}
        direction = "income" if str(payload.get("direction") or "") == "income" else "expense"
        note = str(payload.get("note") or raw_text or "日常消费").strip()[:160]
        category = str(payload.get("category") or "").strip() or ledger_agent.infer_category(note)
        method = str(payload.get("method") or "").strip() or ledger_agent.infer_method(note)

    if method == "默认":
        method = "微信"
    res = store.add(
        amount=amount,
        note=note,
        category=category,
        method=method,
        direction=direction,
        tx_date=tx_date,
        source="cockpit",
    )
    md = store.render_obsidian_month(tx_date[:7])
    res["obsidian_file"] = str(md)
    res["snapshot"] = get_ledger_snapshot(month=tx_date[:7])
    return res


def delete_ledger_entry(entry_id: Any) -> dict[str, Any]:
    if not dependency_available(ledger_agent):
        return unavailable_receipt("ledger_agent")
    try:
        eid = int(entry_id)
    except (TypeError, ValueError):
        return {"ok": False, "reason": "invalid_entry_id"}
    store = ledger_agent.LedgerStore()
    res = store.delete(eid)
    if not res.get("ok"):
        return res
    month = str(res.get("month") or ledger_agent.cl.today_str()[:7])
    store.render_obsidian_month(month)
    res["snapshot"] = get_ledger_snapshot(month=month)
    return res


def import_ledger_csv(csv_text: str = "", *, filename: str = "bill.csv", file_path: str = "") -> dict[str, Any]:
    if not dependency_available(ledger_agent):
        return unavailable_receipt("ledger_agent")
    store = ledger_agent.LedgerStore()
    if str(csv_text or "").strip():
        if len(csv_text.encode("utf-8", "ignore")) > 5 * 1024 * 1024:
            return {"ok": False, "reason": "csv_too_large"}
        try:
            res = ledger_agent.import_bill_csv_text(store, csv_text, filename=filename)
        except ValueError as exc:
            return {"ok": False, "reason": str(exc)}
        target_month = (res.get("months") or [ledger_agent.cl.today_str()[:7]])[-1]
        res["snapshot"] = get_ledger_snapshot(month=target_month)
        return res

    if str(file_path or "").strip():
        p = pathlib.Path(file_path).expanduser().resolve()
        allowed_roots = (HOME / "Downloads", HOME / "Desktop")
        if not any(p.is_relative_to(r.resolve()) for r in allowed_roots) or not p.is_file():
            return {"ok": False, "reason": "path_not_allowed_or_missing"}
        try:
            res = ledger_agent.import_bill_csv(store, p)
        except ValueError as exc:
            return {"ok": False, "reason": str(exc)}
        target_month = (res.get("months") or [ledger_agent.cl.today_str()[:7]])[-1]
        res["snapshot"] = get_ledger_snapshot(month=target_month)
        return res

    return {"ok": False, "reason": "missing_csv_content"}


def open_obsidian_ledger(month: str = "") -> dict[str, Any]:
    if not dependency_available(ledger_agent):
        return unavailable_receipt("ledger_agent")
    m = month if re.fullmatch(r"20\d{2}-\d{2}", str(month or "").strip()) else ledger_agent.cl.today_str()[:7]
    store = ledger_agent.LedgerStore()
    md = store.render_obsidian_month(m)
    subprocess.run(["/usr/bin/open", str(md)], check=True, timeout=6)
    return {"ok": True, "file": str(md), "summary": f"已打开 {m} 月 Obsidian 账本"}
