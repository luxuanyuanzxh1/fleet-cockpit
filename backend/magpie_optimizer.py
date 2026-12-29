#!/usr/bin/env python3
"""Magpie-inspired Gateway Optimizations for Fleet Cockpit.

Absorbs key optimizations learned from yetone/magpie on top of CC Switch:
1. Routing Groups (smart / order / rotate / usage / fastest) with Prompt-Cache Affinity.
2. One-Click Profiles (snapshot & atomically apply all agents' provider/mode bindings).
3. Local Privacy Masking (deterministic placeholder redaction + restore, zero secret persistence).
4. Stall-Aware Stream Guard configuration (idle-byte timeout instead of brittle wall-clock timeout).
5. Live Routing Decision Trace built from real CC Switch logs + local 21003 engine telemetry.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import pathlib
import re
import sqlite3
import urllib.request
from contextlib import contextmanager
from typing import Any

import magpie_control
import live_request_events

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "state"
CONFIG_FILE = STATE_DIR / "magpie_optimizer.json"
MASK_EVENTS_FILE = STATE_DIR / "mask_events.json"

STRATEGY_META: dict[str, dict[str, str]] = {
    "smart": {
        "name": "智能优先 (Smart)",
        "desc": "综合健康度、提示词缓存粘性与限流冷却状态，优先保缓存不掉线，失败自动无感改道。",
    },
    "order": {
        "name": "按顺序容灾 (Order)",
        "desc": "始终优先第一位主力线路，遇 429/5xx 或熔断时按序降级到备用成员。",
    },
    "rotate": {
        "name": "轮询分摊 (Rotate)",
        "desc": "每次新会话在成员间轮流分配，均衡多通道并发压力。",
    },
    "usage": {
        "name": "最低用量 (Usage)",
        "desc": "优先调度近期消耗最少、成本更低的成员，控制日预算。",
    },
    "fastest": {
        "name": "最低延迟 (Fastest)",
        "desc": "根据近期真实 TTFT 首字延迟自动挑选响应最快的成员。",
    },
}

DEFAULT_CONFIG: dict[str, Any] = {
    "cache_affinity": {
        "enabled": True,
        "min_cache_read_tokens": 512,
        "ttl_seconds": 1800,
    },
    "stall_guard": {
        "enabled": True,
        "first_byte_timeout_s": 45,
        "stream_idle_timeout_s": 30,
        "max_retries": 2,
    },
    "privacy_masking": {
        "enabled": False,
        "mode": "mask",  # mask | alert | block
        "mask_secrets": True,
        "mask_personal": True,
        "mask_private_ip": True,
        "custom_words": [],
        "never_mask": ["example.com", "127.0.0.1"],
    },
    "routing_groups": [
        {
            "id": "group/daily-coding",
            "name": "主力编码组",
            "strategy": "smart",
            "members": ["fandai", "codex-official", "deepseek", "kimi"],
            "enabled": True,
            "note": "默认用于 Codex / Claude 日常写码，保缓存粘性",
        },
        {
            "id": "group/cheap-and-fast",
            "name": "极速省钱组",
            "strategy": "usage",
            "members": ["deepseek", "zhipu", "qwen", "mimo"],
            "enabled": True,
            "note": "适合批量转写、摘要与轻量自动化任务",
        },
        {
            "id": "group/long-context",
            "name": "长文深度推理组",
            "strategy": "fastest",
            "members": ["fandai", "kimi", "minimax", "deepseek"],
            "enabled": True,
            "note": "适合长文档分析、架构评审与复杂推理",
        },
    ],
    "profiles": [
        {
            "id": "balanced",
            "name": "主力均衡",
            "builtin": True,
            "desc": "Codex/Claude 走高稳聚合，Hermes 走极速低价通道",
            "bindings": {},
        },
        {
            "id": "budget",
            "name": "极致省钱",
            "builtin": True,
            "desc": "所有 Agent 切向 DeepSeek / 智谱 / MiMo 低价高速线路",
            "bindings": {},
        },
        {
            "id": "focus",
            "name": "深度编码",
            "builtin": True,
            "desc": "开启全员缓存粘性 + 强模型优先，减少上下文切换",
            "bindings": {},
        },
    ],
    "active_profile": "balanced",
    "rotate_cursors": {},
}

# Deterministic regex detectors for local privacy masking
_MASK_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    ("secrets", "API_KEY", re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{25,}|xox[baprs]-[A-Za-z0-9\-]{12,}|AKIA[0-9A-Z]{16})\b")),
    ("secrets", "BEARER", re.compile(r"(?i)(Bearer\s+)([A-Za-z0-9\-\._~\+\/]{20,}=*)")),
    ("secrets", "JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{16,}\b")),
    ("secrets", "COOKIE", re.compile(r"(?i)((?:set-)?cookie\s*:\s*)([^\r\n]{8,})")),
    ("secrets", "PRIVATE_KEY", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----")),
    ("secrets", "PASSWORD", re.compile(r"(?i)((?:password|passwd|pwd|secret|api_key|token)\s*[=:]\s*['\"]?)([^\s'\",;]{6,})(['\"]?)")),
    ("personal", "EMAIL", re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")),
    ("personal", "PHONE_CN", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("personal", "ID_CARD", re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)")),
    ("personal", "PAYMENT_CARD", re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")),
    ("personal", "BANK_ACCOUNT", re.compile(r"(?i)((?:银行卡|银行账号|账户号|account|iban)\s*[:：=]?\s*)([A-Z0-9][A-Z0-9 -]{10,32}[A-Z0-9])")),
    ("private_ip", "IP", re.compile(r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b")),
]


def _valid_payment_card(value: str) -> bool:
    digits = re.sub(r"\D", "", value)
    if not 13 <= len(digits) <= 19 or len(set(digits)) == 1:
        return False
    total = 0
    for index, char in enumerate(reversed(digits)):
        number = int(char)
        if index % 2:
            number *= 2
            if number > 9:
                number -= 9
        total += number
    return total % 10 == 0


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(base))
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


@contextmanager
def _state_lock(path: pathlib.Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Lock a stable sibling: atomic replacement changes the data file's inode.
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _write_locked_json(path: pathlib.Path, data: Any, indent: int | None = None) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=indent), encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _read_config() -> dict[str, Any]:
    raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8")) if CONFIG_FILE.is_file() else {}
    if not isinstance(raw, dict):
        raise ValueError("invalid_optimizer_config")
    return _deep_merge(DEFAULT_CONFIG, raw)


@contextmanager
def _edit_config():
    with _state_lock(CONFIG_FILE):
        cfg = _read_config()
        yield cfg
        _write_locked_json(CONFIG_FILE, cfg, indent=2)


def load_config() -> dict[str, Any]:
    if CONFIG_FILE.is_file():
        try:
            return _read_config()
        except (OSError, ValueError):
            return _deep_merge(DEFAULT_CONFIG, {})
    with _edit_config() as cfg:
        return cfg


def save_config(cfg: dict[str, Any]) -> dict[str, Any]:
    with _state_lock(CONFIG_FILE):
        merged = _deep_merge(DEFAULT_CONFIG, cfg)
        _write_locked_json(CONFIG_FILE, merged, indent=2)
        return merged


def _load_mask_events() -> list[dict[str, Any]]:
    if MASK_EVENTS_FILE.is_file():
        try:
            data = json.loads(MASK_EVENTS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data[-120:]
        except Exception:
            pass
    return []


def _record_mask_event(app_type: str, target: str, findings: list[dict[str, Any]]) -> None:
    if not findings:
        return
    with _state_lock(MASK_EVENTS_FILE):
        events = _load_mask_events()
        counts: dict[str, int] = {}
        for f in findings:
            k = f["kind"]
            counts[k] = counts.get(k, 0) + 1
        events.append(
            {
                "ts": dt.datetime.now().strftime("%H:%M:%S"),
                "date": dt.date.today().isoformat(),
                "app_type": app_type or "gateway",
                "target": target or "upstream",
                "total": len(findings),
                "counts": counts,
            }
        )
        _write_locked_json(MASK_EVENTS_FILE, events[-120:])


def _placeholder(kind: str, raw_val: str) -> str:
    digest = hashlib.sha256(raw_val.encode("utf-8", errors="ignore")).hexdigest()[:8]
    return f"{{{{{kind}_{digest}}}}}"


def mask_text(
    text: str,
    cfg: dict[str, Any] | None = None,
    *,
    record: bool = False,
    app_type: str = "sandbox",
    target: str = "preview",
) -> dict[str, Any]:
    """Deterministically mask secrets/PII locally, returning masked text + in-memory restore map."""
    conf = (cfg or load_config()).get("privacy_masking") or {}
    never = {str(w).strip().lower() for w in (conf.get("never_mask") or []) if str(w).strip()}
    custom_words = [str(w).strip() for w in (conf.get("custom_words") or []) if str(w).strip()]
    want_secrets = bool(conf.get("mask_secrets", True))
    want_personal = bool(conf.get("mask_personal", True))
    want_ip = bool(conf.get("mask_private_ip", False))

    masked = text or ""
    restore_map: dict[str, str] = {}
    findings: list[dict[str, Any]] = []

    def _should_skip(val: str) -> bool:
        low = val.lower()
        if low in never:
            return True
        if "@" in low and any(low.endswith(f"@{entry}") or low.endswith(f".{entry}") for entry in never):
            return True
        if val.startswith("{{") and val.endswith("}}"):
            return True
        return False

    for group, kind, pat in _MASK_PATTERNS:
        if group == "secrets" and not want_secrets:
            continue
        if group == "personal" and not want_personal:
            continue
        if group == "private_ip" and not want_ip:
            continue

        def _repl(m: re.Match[str], _kind: str = kind) -> str:
            if _kind in ("BEARER", "COOKIE"):
                val = m.group(2)
                if _should_skip(val):
                    return m.group(0)
                ph = _placeholder(_kind, val)
                restore_map[ph] = val
                findings.append({"kind": _kind, "len": len(val), "prefix": val[:3] + "…", "placeholder": ph})
                return m.group(1) + ph
            if _kind == "BANK_ACCOUNT":
                val = m.group(2)
                if _should_skip(val):
                    return m.group(0)
                ph = _placeholder(_kind, re.sub(r"\s+", "", val))
                restore_map[ph] = val
                findings.append({"kind": _kind, "len": len(val), "prefix": "***", "placeholder": ph})
                return m.group(1) + ph
            if _kind == "PASSWORD":
                val = m.group(2)
                if _should_skip(val):
                    return m.group(0)
                ph = _placeholder(_kind, val)
                restore_map[ph] = val
                findings.append({"kind": _kind, "len": len(val), "prefix": val[:2] + "…", "placeholder": ph})
                return m.group(1) + ph + m.group(3)
            val = m.group(0)
            if _kind == "PAYMENT_CARD" and not _valid_payment_card(val):
                return val
            if _should_skip(val):
                return val
            ph = _placeholder(_kind, val)
            restore_map[ph] = val
            findings.append({"kind": _kind, "len": len(val), "prefix": val[:4] + "…", "placeholder": ph})
            return ph

        masked = pat.sub(_repl, masked)

    for w in custom_words:
        if not w or _should_skip(w):
            continue
        if w in masked:
            ph = _placeholder("CUSTOM", w)
            restore_map[ph] = w
            cnt = masked.count(w)
            masked = masked.replace(w, ph)
            for _ in range(cnt):
                findings.append({"kind": "CUSTOM", "len": len(w), "prefix": w[:2] + "…", "placeholder": ph})

    if record and findings:
        _record_mask_event(app_type, target, findings)

    return {
        "ok": True,
        "masked": masked,
        "count": len(findings),
        "findings": findings,
        "restore_map": restore_map,
    }


def restore_text(text: str, restore_map: dict[str, str]) -> str:
    out = text
    for ph, val in (restore_map or {}).items():
        out = out.replace(ph, val)
    return out


def update_settings(updates: dict[str, Any]) -> dict[str, Any]:
    with _edit_config() as cfg:
        for sec in ("cache_affinity", "stall_guard", "privacy_masking"):
            if isinstance(updates.get(sec), dict):
                cfg[sec] = _deep_merge(cfg.get(sec) or {}, updates[sec])
    return {"ok": True, "config": cfg}


def _named_id(name: str, entries: list[dict[str, Any]], prefix: str, fallback: str) -> str:
    for entry in entries:
        if entry.get("name") == name and not entry.get("builtin"):
            return entry["id"]
    slug = re.sub(r"[^a-z0-9\-]+", "-", name.lower()).strip("-")
    if not slug or any(entry["id"] == prefix + slug for entry in entries):
        slug = fallback + hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]
    return prefix + slug


def upsert_routing_group(group: dict[str, Any]) -> dict[str, Any]:
    gid = str(group.get("id") or "").strip()
    name = str(group.get("name") or "").strip()
    if not gid and not name:
        return {"ok": False, "reason": "missing_group_id"}
    if gid and not gid.startswith("group/"):
        gid = f"group/{gid}"
    strategy = str(group.get("strategy") or "smart").strip().lower()
    if strategy not in STRATEGY_META:
        strategy = "smart"
    members = [str(m).strip() for m in (group.get("members") or []) if str(m).strip()]
    with _edit_config() as cfg:
        gid = gid or _named_id(name, cfg["routing_groups"], "group/", "grp-")
        entry = {
            "id": gid,
            "name": name or gid.split("/", 1)[-1],
            "strategy": strategy,
            "members": members,
            "enabled": bool(group.get("enabled", True)),
            "note": str(group.get("note") or ""),
        }
        groups = [g for g in (cfg.get("routing_groups") or []) if g.get("id") != gid]
        groups.append(entry)
        cfg["routing_groups"] = groups
    return {"ok": True, "group": entry, "routing_groups": groups}


def delete_routing_group(group_id: str) -> dict[str, Any]:
    with _edit_config() as cfg:
        before = len(cfg.get("routing_groups") or [])
        cfg["routing_groups"] = [g for g in (cfg.get("routing_groups") or []) if g.get("id") != group_id]
    return {"ok": True, "removed": before - len(cfg["routing_groups"]), "routing_groups": cfg["routing_groups"]}


def save_current_profile(name: str, desc: str = "") -> dict[str, Any]:
    """Snapshot every agent's current active provider & mode into a 1-click Magpie Profile."""
    clean_name = (name or "").strip()
    if not clean_name:
        return {"ok": False, "reason": "missing_profile_name"}
    snap = magpie_control.get_full_snapshot()
    if not snap.get("ok"):
        return {"ok": False, "reason": "snapshot_unavailable"}
    live_apps = (snap.get("live_state") or {}).get("apps") or {}
    bindings: dict[str, dict[str, Any]] = {}
    for p in snap.get("providers") or []:
        if p.get("is_current"):
            at = p["app_type"]
            ls = live_apps.get(at) or {}
            bindings[at] = {
                "provider_id": p["id"],
                "provider_name": p["name"],
                "mode": ls.get("effective_mode") or "direct",
            }
    if not bindings:
        return {"ok": False, "reason": "no_active_providers"}
    with _edit_config() as cfg:
        pid = _named_id(clean_name, cfg["profiles"], "", "prof-")
        entry = {
            "id": pid,
            "name": clean_name,
            "builtin": False,
            "desc": desc or f"保存于 {dt.datetime.now().strftime('%m-%d %H:%M')} · 含 {len(bindings)} 个 Agent",
            "bindings": bindings,
            "saved_at": dt.datetime.now().isoformat(timespec="seconds"),
        }
        profs = [pr for pr in (cfg.get("profiles") or []) if pr.get("id") != pid]
        profs.append(entry)
        cfg["profiles"] = profs
        cfg["active_profile"] = pid
    return {"ok": True, "profile": entry, "profiles": profs}


def apply_profile(profile_id: str) -> dict[str, Any]:
    """Apply a saved or built-in Magpie Profile across all installed agents."""
    with _state_lock(CONFIG_FILE):
        cfg = _read_config()
        result = _apply_profile_bindings(profile_id, cfg)
        if result["ok"]:
            cfg["active_profile"] = profile_id
            _write_locked_json(CONFIG_FILE, cfg, indent=2)
        return result


def _apply_profile_bindings(profile_id: str, cfg: dict[str, Any]) -> dict[str, Any]:
    prof = next((p for p in (cfg.get("profiles") or []) if p.get("id") == profile_id), None)
    if not prof:
        return {"ok": False, "reason": "profile_not_found"}
    applied: list[str] = []
    failed: list[dict[str, str]] = []
    targets = []
    bindings = prof.get("bindings") or {}
    if bindings:
        for app_type, b in bindings.items():
            pid = b.get("provider_id")
            targets.append((app_type, pid, b.get("mode"), pid or b.get("mode")))
    elif prof.get("builtin"):
        snap = magpie_control.get_full_snapshot()
        if not snap.get("ok"):
            return {"ok": False, "reason": "snapshot_unavailable", "applied": []}
        by_app: dict[str, list[dict[str, Any]]] = {}
        for provider in snap.get("providers") or []:
            by_app.setdefault(provider["app_type"], []).append(provider)
        for app_type, plist in by_app.items():
            chosen = None
            if profile_id == "budget":
                for kw in ("deepseek", "zhipu", "mimo", "qwen", "minimax"):
                    chosen = next((p for p in plist if kw in f"{p['id']} {p['name']}".lower()), None)
                    if chosen:
                        break
            elif profile_id == "focus":
                for kw in ("fandai", "gemini", "codex-official", "claude", "kimi"):
                    chosen = next((p for p in plist if kw in f"{p['id']} {p['name']}".lower()), None)
                    if chosen:
                        break
            else:  # balanced
                if app_type in ("hermes", "dsh"):
                    chosen = next((p for p in plist if "deepseek" in f"{p['id']} {p['name']}".lower()), None)
                else:
                    chosen = next((p for p in plist if "fandai" in f"{p['id']} {p['name']}".lower()), None)
            if chosen:
                targets.append((app_type, chosen["id"], None, chosen["name"]))
            else:
                failed.append({"app_type": app_type, "step": "no_matching_provider"})

    for app_type, pid, mode, label in targets:
        step = "provider" if pid else "mode"
        try:
            if pid and not magpie_control.switch_provider(app_type, pid).get("ok"):
                failed.append({"app_type": app_type, "step": step})
                continue
            step = "mode"
            if mode and not magpie_control.set_app_mode(app_type, mode).get("ok"):
                failed.append({"app_type": app_type, "step": step})
                continue
        except (OSError, ValueError, sqlite3.Error):
            failed.append({"app_type": app_type, "step": step})
            continue
        if label:
            applied.append(f"{app_type}→{label}")
        else:
            failed.append({"app_type": app_type, "step": "empty_binding"})
    result = {"ok": bool(applied) and not failed, "profile_id": profile_id, "profile_name": prof.get("name"),
              "applied": applied, "failed": failed}
    if not result["ok"]:
        result["reason"] = "binding_failed" if failed else "no_matching_providers"
    return result


def build_live_decision_trace(limit: int = 12) -> dict[str, Any]:
    """Project the active Magpie ledger into the cockpit's routing graph."""
    now = dt.datetime.now().astimezone()
    live_activity = live_request_events.read_route_activity(now)
    names = {p["id"]: magpie_control.redact_obj(p.get("name") or p["id"])
             for p in magpie_control._all_providers() if isinstance(p.get("id"), str)}
    logs = []
    for row in magpie_control._load_usage():
        if row.get("source") not in (None, "", "gateway"):
            continue
        try:
            ts = dt.datetime.fromisoformat(str(row.get("t") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        if ts.tzinfo is None or not 0 <= (now - ts).total_seconds() <= 86400:
            continue
        agent, provider, model = (row.get(k) for k in ("agent", "provider", "model"))
        if isinstance(agent, str):
            agent = magpie_control.AGENT_TO_APP.get(agent, agent)
        if not all(isinstance(v, str) and re.fullmatch(r"[\w.][\w.+:/-]{0,119}", v)
                   and "://" not in v and magpie_control.redact_obj(v) == v for v in (agent, provider, model)):
            continue
        status = row.get("status")
        if type(status) is not int or not 100 <= status <= 599:
            continue
        logs.append({
            "when": ts.astimezone(), "app_type": agent,
            "provider_id": provider, "provider_name": names.get(provider, provider), "model": model,
            "status_code": status, "error": bool(row.get("err")) or status >= 400,
            "latency_ms": row.get("ms") if type(row.get("ms")) is int else 0,
            "first_token_ms": row.get("ttft_ms") if type(row.get("ttft_ms")) is int else 0,
            "cache_read_tokens": max(0, row.get("cache_read")) if type(row.get("cache_read")) is int else 0,
            "input_tokens": max(0, row.get("in")) if type(row.get("in")) is int else 0,
            "cost_usd": row.get("cost") if type(row.get("cost")) in (int, float) and 0 <= row["cost"] < 1e8 else None,
        })
    logs.sort(key=lambda row: row["when"], reverse=True)
    today = [r for r in logs if r["when"].date() == now.date()]

    def cache_pct(rows):
        return round(min(100, sum(r["cache_read_tokens"] for r in rows) * 100 /
                         max(1, sum(r["input_tokens"] for r in rows))), 1)

    def mean(rows, key):
        values = [r[key] for r in rows if r[key] > 0]
        return round(sum(values) / len(values)) if values else 0

    def cost(rows):
        return round(sum(r["cost_usd"] for r in rows), 5) if all(
            r["cost_usd"] is not None for r in rows) else None

    def pulse(rows):
        return (now - rows[0]["when"]).total_seconds() < 600

    grouped: dict[tuple[Any, Any, Any], list[dict[str, Any]]] = {}
    by_provider: dict[tuple[Any, Any], list[dict[str, Any]]] = {}
    by_agent: dict[Any, list[dict[str, Any]]] = {}
    for row in logs:
        key = (row["app_type"], row["provider_id"], row["model"])
        grouped.setdefault(key, []).append(row)
        if (now - row["when"]).total_seconds() <= 21600:
            by_provider.setdefault(key[:2], []).append(row)
    for row in today:
        by_agent.setdefault(row["app_type"], []).append(row)

    latest_by_provider: dict[str, dict[str, Any]] = {}
    for row in logs:
        if row["status_code"] == 499:
            continue
        latest_by_provider.setdefault(row["provider_id"], row)
    for row in logs:
        latest_by_provider.setdefault(row["provider_id"], row)

    def public_provider_name(provider_id: str, value: Any) -> str:
        label = {"qinglan": "青岚网关", "fandai-gemini": "反代 Gemini", "codex": "ChatGPT"}.get(provider_id)
        if label:
            return label
        name = magpie_control.redact_obj(str(value or provider_id))
        name = re.sub(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "[已隐藏]", name)
        return name[:120]

    provider_connectivity = [
        {
            "provider_id": provider_id,
            "app_type": row["app_type"],
            "name": public_provider_name(provider_id, row["provider_name"]),
            "status_code": row["status_code"],
            "state": "ok" if (row["status_code"] < 400 or row["status_code"] == 499) else "warn" if row["status_code"] < 500 else "err",
            "observed_at": row["when"].isoformat(timespec="seconds"),
            "latency_ms": row["latency_ms"],
        }
        for provider_id, row in latest_by_provider.items()
    ]

    traces = []
    for index, row in enumerate(logs[:max(1, min(limit, 30))]):
        public = {k: v for k, v in row.items() if k not in {"when", "input_tokens", "error"}}
        traces.append({
            **public, "id": str(index), "ts": row["when"].strftime("%H:%M:%S"), "cache_pct": cache_pct([row]),
            "steps": [f"{row['app_type']} 请求 · {row['model']}",
                      f"Magpie 记录供应商「{row['provider_name']}」",
                      f"{'请求报错' if row['error'] else '收到回执'} · HTTP {row['status_code']}"],
        })

    return {
        "ok": True, "source": "magpie",
        "summary": {
            "requests_today": len(today), "errors_today": sum(r["error"] for r in today),
            "cache_hits_today": sum(r["cache_read_tokens"] > 0 for r in today),
            "avg_ttft_ms": mean(today, "first_token_ms"),
        },
        "live_activity": live_activity,
        "provider_connectivity": provider_connectivity,
        "traces": traces,
        "provider_pulse": [
            {"app_type": app, "provider_id": provider, "name": rows[0]["provider_name"],
             "count_6h": len(rows), "avg_ms": mean(rows, "latency_ms"), "avg_ttft": mean(rows, "first_token_ms"),
             "errors": sum(r["error"] for r in rows), "active_now": pulse(rows), "cache_hit_pct": cache_pct(rows)}
            for (app, provider), rows in by_provider.items()
        ],
        "agent_pulse": [
            {"app_type": app, "count_today": len(rows), "last_model": rows[0]["model"],
             "cost_usd": cost(rows), "active_now": pulse(rows)} for app, rows in by_agent.items()
        ],
        "flow_edges": [
            {"app_type": app, "provider_id": provider, "provider_name": rows[0]["provider_name"],
             "model": model, "count": len(rows), "avg_ms": mean(rows, "latency_ms"),
             "cache_pct": cache_pct(rows), "cost_usd": cost(rows), "active_now": pulse(rows)}
            for (app, provider, model), rows in sorted(grouped.items(), key=lambda pair: -len(pair[1]))[:24]
        ],
    }


MAGPIE_LOCAL_BASE = magpie_control.MAGPIE_GATEWAY
_QUOTAS_CACHE: dict[str, Any] = {"ts": 0.0, "data": []}


def _fetch_magpie_json(path: str, timeout: float = 1.5) -> Any:
    url = f"{MAGPIE_LOCAL_BASE}{path}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _clean_text(value: Any, max_len: int = 120) -> str:
    text = magpie_control.redact_obj(str(value or ""))
    text = re.sub(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "[已隐藏]", text)
    return text[:max_len]


def collect_magpie_native_features(limit: int = 16) -> dict[str, Any]:
    """Read-only, redacted snapshot of the local gateway panels."""
    quotas: list[dict[str, Any]] = []
    accounts: list[dict[str, Any]] = []
    traces: list[dict[str, Any]] = []
    trace_totals: dict[str, int] = {"requests": 0, "rerouted": 0, "errors": 0}
    mcp_servers: list[dict[str, Any]] = []
    online = False

    now_ts = dt.datetime.now(dt.timezone.utc).timestamp()
    if _QUOTAS_CACHE["data"] and (now_ts - float(_QUOTAS_CACHE["ts"])) < 30:
        quotas = list(_QUOTAS_CACHE["data"])
        online = True
    else:
        try:
            q_raw = _fetch_magpie_json("/v1/magpie/quotas", timeout=4.5)
            online = True
            for item in (q_raw.get("data") if isinstance(q_raw, dict) else []) or []:
                if not isinstance(item, dict):
                    continue
                windows = []
                for w in item.get("windows") or []:
                    if not isinstance(w, dict):
                        continue
                    windows.append({
                        "name": _clean_text(w.get("name"), 48),
                        "used": round(float(w.get("used") or 0), 1),
                        "remaining": round(float(w.get("remaining") or 0), 1),
                        "resets_at": str(w.get("resetsAt") or "")[:32],
                        "display": _clean_text(w.get("display"), 32) if w.get("display") else "",
                        "text_only": bool(w.get("text")),
                    })
                quotas.append({
                    "provider": _clean_text(item.get("provider"), 40),
                    "name": _clean_text(item.get("name") or item.get("provider"), 64),
                    "kind": _clean_text(item.get("kind") or "subscription", 24),
                    "plan": _clean_text(item.get("plan"), 32),
                    "balance": _clean_text(item.get("balance"), 32) if item.get("balance") else "",
                    "until": str(item.get("until") or "")[:32],
                    "read_at": str(item.get("readAt") or "")[:32],
                    "last_served_at": str(item.get("lastServedAt") or "")[:32],
                    "windows": windows,
                    "error": _clean_text(item.get("error"), 180) if item.get("error") else "",
                })
            if quotas:
                _QUOTAS_CACHE["ts"] = now_ts
                _QUOTAS_CACHE["data"] = list(quotas)
        except Exception:
            if _QUOTAS_CACHE["data"]:
                quotas = list(_QUOTAS_CACHE["data"])

    try:
        a_raw = _fetch_magpie_json("/v1/magpie/accounts")
        online = True
        for item in (a_raw.get("data") if isinstance(a_raw, dict) else []) or []:
            if not isinstance(item, dict):
                continue
            accounts.append({
                "id": _clean_text(item.get("id"), 24),
                "provider": _clean_text(item.get("provider"), 40),
                "name": _clean_text(item.get("providerName") or item.get("provider"), 64),
                "kind": _clean_text(item.get("kind") or "key", 24),
                "on": bool(item.get("on")),
                "plan": _clean_text(item.get("plan"), 32),
            })
    except Exception:
        pass

    try:
        t_raw = _fetch_magpie_json("/v1/magpie/trace")
        online = True
        if isinstance(t_raw, dict):
            totals = t_raw.get("totals") or {}
            if isinstance(totals, dict):
                trace_totals = {
                    "requests": int(totals.get("requests") or 0),
                    "rerouted": int(totals.get("rerouted") or 0),
                    "errors": int(totals.get("errors") or 0),
                }
            routes = t_raw.get("routes") or []
            if isinstance(routes, list):
                for r in list(reversed(routes))[:max(1, min(limit, 30))]:
                    if not isinstance(r, dict):
                        continue
                    usage = r.get("usage")
                    usage_list = usage if isinstance(usage, list) else []
                    in_tok = sum(int(u.get("in") or 0) for u in usage_list if isinstance(u, dict))
                    out_tok = sum(int(u.get("out") or 0) for u in usage_list if isinstance(u, dict)) or int(r.get("out") or 0)
                    cache_read = sum(int(u.get("cache_read") or 0) for u in usage_list if isinstance(u, dict))
                    reasoning = sum(int(u.get("reasoning") or 0) for u in usage_list if isinstance(u, dict)) or int(r.get("reasoning") or 0)
                    tries_raw = r.get("tries")
                    tries = tries_raw if isinstance(tries_raw, list) else []
                    last_try = tries[-1] if tries and isinstance(tries[-1], dict) else {}
                    net_raw = last_try.get("net")
                    if not isinstance(net_raw, dict):
                        net_raw = {}
                    net = {
                        "connect": round(float(net_raw.get("connect") or 0), 1),
                        "tls": round(float(net_raw.get("tls") or 0), 1),
                        "send": round(float(net_raw.get("send") or 0), 1),
                        "wait": round(float(net_raw.get("wait") or 0), 1),
                        "head": round(float(net_raw.get("head") or 0), 1),
                        "own": round(float(net_raw.get("own") or 0), 1),
                    }
                    prompt_raw = r.get("prompt")
                    if not isinstance(prompt_raw, dict):
                        prompt_raw = {}
                    parts = []
                    for p in (prompt_raw.get("parts") or []):
                        if not isinstance(p, dict):
                            continue
                        top_items = [
                            {"name": _clean_text(it.get("name"), 48), "tokens": int(it.get("tokens") or 0)}
                            for it in (p.get("items") or [])[:6]
                            if isinstance(it, dict)
                        ]
                        parts.append({
                            "kind": _clean_text(p.get("kind"), 24),
                            "tokens": int(p.get("tokens") or 0),
                            "items": top_items,
                        })
                    masked_raw = r.get("masked")
                    if not isinstance(masked_raw, dict):
                        masked_raw = {}
                    ts_str = str(r.get("time") or "")
                    ts_short = ts_str[11:19] if len(ts_str) >= 19 else ts_str
                    traces.append({
                        "id": str(r.get("id") or r.get("seq") or ""),
                        "ts": ts_short,
                        "agent": _clean_text(r.get("agent") or "unknown", 32),
                        "provider": _clean_text(r.get("provider") or "", 40),
                        "model": _clean_text(r.get("served") or r.get("model") or "", 80),
                        "effort": _clean_text(r.get("effort") or "", 16),
                        "done": bool(r.get("done")),
                        "status": int(r.get("status") or 0),
                        "ms": int(r.get("ms") or 0),
                        "ttft": int(r.get("ttft") or 0),
                        "first_reasoning": int(r.get("firstReasoning") or 0),
                        "flow": int(r.get("flow") or 0),
                        "masking_ms": int(r.get("masking") or 0),
                        "masked_count": int(masked_raw.get("n") or 0),
                        "tokens": int(r.get("tokens") or 0),
                        "in_tokens": in_tok,
                        "out_tokens": out_tok,
                        "cache_read": cache_read,
                        "reasoning": reasoning,
                        "tries_count": len(tries),
                        "net": net,
                        "prompt": {
                            "window": int(prompt_raw.get("window") or 0),
                            "tokens": int(prompt_raw.get("tokens") or 0),
                            "turns": int(prompt_raw.get("turns") or 0),
                            "parts": parts,
                        },
                    })
    except Exception:
        pass

    try:
        m_raw = _fetch_magpie_json("/v1/magpie/mcp")
        online = True
        for srv in (m_raw.get("servers") if isinstance(m_raw, dict) else []) or []:
            if not isinstance(srv, dict):
                continue
            mcp_servers.append({
                "name": _clean_text(srv.get("name"), 48),
                "title": _clean_text(srv.get("title") or srv.get("name"), 64),
                "path": _clean_text(srv.get("path"), 64),
            })
    except Exception:
        pass

    return {
        "online": online,
        "quotas": quotas,
        "accounts": accounts,
        "trace_totals": trace_totals,
        "traces": traces,
        "mcp_servers": mcp_servers,
    }


def get_full_optimizer_state() -> dict[str, Any]:
    cfg = load_config()
    trace = build_live_decision_trace(limit=12)
    events = _load_mask_events()
    native_features = collect_magpie_native_features(limit=16)
    total_masked = sum(int(e.get("total") or 0) for e in events)
    by_kind: dict[str, int] = {}
    for e in events:
        for k, v in (e.get("counts") or {}).items():
            by_kind[k] = by_kind.get(k, 0) + int(v or 0)
    return {
        "ok": True,
        "config": cfg,
        "strategies": STRATEGY_META,
        "trace": trace,
        "native_features": native_features,
        "masking_stats": {
            "total_masked": total_masked,
            "events_count": len(events),
            "by_kind": by_kind,
            "recent_events": list(reversed(events[-20:])),
        },
    }
