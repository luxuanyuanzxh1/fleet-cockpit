"""Curated Personal Multi-Benchmark Studio & Visual Failover Ladder Engine.

Stitches multiple independent authoritative public benchmarks (Artificial Analysis,
PPTArena, StarZero) against the user's real daily workflow distribution, keeping ONLY:
  1) All genuinely usable models configured in CC Switch + WorkBuddy (including free HY4)
  2) Curated famous / watershed industry landmark models as coordinate anchors
"""
from __future__ import annotations

import datetime as dt
import importlib
import json
import math
import pathlib
import sqlite3
from bisect import bisect_left, bisect_right
from contextlib import closing
from typing import Any

work_benchmarks = importlib.import_module(f"{__package__}.work_benchmarks" if __package__ else "work_benchmarks")

ROOT = pathlib.Path(__file__).resolve().parents[1]
HOME = pathlib.Path.home()
CC_DB = HOME / ".cc-switch/cc-switch.db"
GEMINI_CHECK = ROOT / "state/gemini-api-check.json"
AA = "https://artificialanalysis.ai"
MIN_REFERENCE = 5

# User's real daily workload weights (derived from 14d Codex sessions, 66 Workspace projects,
# 14 Hermes 24h crons, and 2,383 Obsidian notes). Sum = 100.
SAME_TIER_POINTS = 12.0
STUDIO_DIMENSIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "coding",
        "label": "软件开发与工程",
        "short": "开发工程",
        "daily_weight": 24,
        "icon": "code-2",
        "accent": "#2563eb",
        "summary": "中控台、量化工作台、太极 App、Rokid 与脚本工程",
        "direct": False,
        "components": (
            {"metric": "frontiercode-2-0", "weight": 50, "label": "FrontierCode-AA 2.0"},
            {"metric": "terminalbench-4-1", "weight": 30, "label": "Terminal-Bench 4.1"},
            {"metric": "terminal-bench-science", "weight": 20, "label": "Terminal-Bench Science"},
        ),
    },
    {
        "id": "automation",
        "label": "Agent 编排与自动化",
        "short": "Agent自动",
        "daily_weight": 22,
        "icon": "workflow",
        "accent": "#0d9488",
        "summary": "跨应用操作、文档、收件箱和日程安排",
        "direct": False,
        "components": (
            {"metric": "automationbench-aa", "weight": 45, "label": "AutomationBench-AA 1.5"},
            {"metric": "aa-briefcase", "weight": 25, "label": "AA-Briefcase v1.1"},
            {"metric": "gdp-pdf", "weight": 10, "label": "GDP.pdf 1.1"},
            {"metric": "aa-inboxbench", "weight": 10, "label": "AA-InboxBench"},
            {"metric": "aa-calendarbench", "weight": 10, "label": "AA-CalendarBench"},
        ),
    },
    {
        "id": "quant",
        "label": "A股量化与因子研究",
        "short": "量化研究",
        "daily_weight": 20,
        "icon": "trending-up",
        "accent": "#ea580c",
        "summary": "金融分析与工具任务的公开测评。未测试 A 股策略收益。",
        "direct": False,
        "components": (
            {"metric": "aa-finance-index", "weight": 40, "label": "AA 金融与会计指数"},
            {"metric": "aa-analyst-agent", "weight": 25, "label": "AA-AnalystAgent"},
            {"metric": "terminal-bench-science", "weight": 20, "label": "Terminal-Bench Science"},
            {"metric": "atlas-finance-aa", "weight": 15, "label": "ATLAS-Finance-AA"},
        ),
    },
    {
        "id": "knowledge",
        "label": "知识库与计划书长文",
        "short": "长文文档",
        "daily_weight": 14,
        "icon": "book-open",
        "accent": "#7c3aed",
        "summary": "长文整合、文档交付和知识准确性",
        "direct": False,
        "components": (
            {"metric": "gdp-pdf", "weight": 40, "label": "GDP.pdf"},
            {
                "metric": "mlcr-aa",
                "fallback_metric": "artificial-analysis-long-context-reasoning",
                "weight": 35,
                "label": "长文多文档推理 (MLCR / AA-LCR)",
            },
            {"metric": "omniscience-net", "weight": 25, "label": "AA-Omniscience 知识净分"},
        ),
    },
    {
        "id": "ops",
        "label": "双 Mac 运维与排错",
        "short": "双Mac运维",
        "daily_weight": 10,
        "icon": "terminal",
        "accent": "#0284c7",
        "summary": "MacBook + Mini 自愈、Tailscale、端口治理与日志排错",
        "direct": False,
        "components": (
            {"metric": "terminalbench-4-1", "weight": 60, "label": "Terminal-Bench 4.1"},
            {"metric": "automationbench-aa", "weight": 25, "label": "AutomationBench-AA"},
            {"metric": "terminal-bench-science", "weight": 15, "label": "Terminal-Bench Science"},
        ),
    },
    {
        "id": "ppt",
        "label": "PPT 答辩与视觉",
        "short": "PPT答辩",
        "daily_weight": 5,
        "icon": "presentation",
        "accent": "#db2777",
        "summary": "挑战杯 / 创新大赛路演与四阶段视觉 PPT",
        "direct": True,
        "components": (
            {"metric": "pptarena-full", "weight": 100, "label": "PPTArena Full"},
        ),
    },
    {
        "id": "video",
        "label": "课程 / 太极视频理解",
        "short": "视频理解",
        "daily_weight": 5,
        "icon": "clapperboard",
        "accent": "#059669",
        "summary": "太极动作识别、常士杉直播、B站/夸克课程理解",
        "direct": True,
        "components": (
            {"metric": "starzero-video", "weight": 100, "label": "StarZero 视频理解"},
        ),
    },
)

WEIGHT_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "daily",
        "name": "日常均衡",
        "desc": "固定日常预设。五项核心能力按相对权重汇总，PPT 和视频单列原分。",
        "weights": {"coding": 24, "automation": 22, "quant": 20, "knowledge": 14, "ops": 10, "ppt": 5, "video": 5},
    },
    {
        "id": "quant_sprint",
        "name": "量化因子冲刺",
        "desc": "侧重金融知识、深度数理推理与科学代码回测",
        "weights": {"coding": 22, "automation": 8, "quant": 50, "knowledge": 12, "ops": 8, "ppt": 0, "video": 0},
    },
    {
        "id": "dev_heavy",
        "name": "重度工程开发",
        "desc": "侧重代码架构、前端重构与双 Mac 运维排错",
        "weights": {"coding": 50, "automation": 15, "quant": 5, "knowledge": 10, "ops": 20, "ppt": 0, "video": 0},
    },
    {
        "id": "auto_docs",
        "name": "自动化与汇报",
        "desc": "侧重 Hermes 多步工具链、计划书长文与 PPT/视频",
        "weights": {"coding": 10, "automation": 35, "quant": 5, "knowledge": 28, "ops": 7, "ppt": 8, "video": 7},
    },
)

# WorkBuddy built-in / verified models that should be included in the user's usable roster
# even when not explicitly listed in CC Switch's Codex modelCatalog.
WORKBUDDY_MODELS: dict[str, dict[str, Any]] = {
    "tencent-hy4": {
        "display_name": "腾讯混元 HY4 (WorkBuddy免费)",
        "channel": "WorkBuddy 免费内置",
        "provider_group": "workbuddy",
        "free": True,
        "aliases": ["hy4", "hy4-free", "hy4-flash-free", "hy4-preview"],
        "note": "WorkBuddy 官方命令行免费主力（hy4 / hy4-flash-free），零成本并发主力",
    },
    "claude-opus-5-5": {
        "display_name": "Claude Opus 5.5",
        "channel": "WorkBuddy / Claude",
        "provider_group": "workbuddy",
        "free": False,
        "aliases": ["claude-opus-5-5"],
        "note": "WorkBuddy 内置。调用量按近 14 天本机记录统计。",
    },
    "deepseek-v4.1-flash": {
        "display_name": "DeepSeek V4.1 Flash",
        "channel": "WorkBuddy / DSH",
        "provider_group": "workbuddy",
        "free": False,
        "aliases": ["deepseek-v4.1-flash"],
        "note": "WorkBuddy 内置。工作场景分数取自匹配的公开评测。",
    },
    "kimi-k3.1-pro": {
        "display_name": "Kimi K3.1 Pro",
        "channel": "WorkBuddy / Kimi",
        "provider_group": "workbuddy",
        "free": False,
        "aliases": ["kimi-k3.1-pro"],
        "note": "WorkBuddy 内置。长文档和自动化分别计分。",
    },
    "gemini-4-argon": {
        "display_name": "Gemini 4 Argon",
        "channel": "WorkBuddy",
        "provider_group": "workbuddy",
        "free": False,
        "aliases": ["gemini-4-argon"],
        "note": "WorkBuddy 内置。可在运维和知识维度查看证据。",
    },
}

# Each family supplies one current public reference, separate from the installed clients.
LANDMARK_MODELS: tuple[dict[str, str], ...] = (
    {"family": "claude-", "id": "claude-opus-5-6", "display_name": "Claude Opus 5.6"},
    {"family": "gpt-", "id": "gpt-6-3-astra", "display_name": "GPT-6.3 Astra"},
    {"family": "gemini-", "id": "gemini-4-carbon", "display_name": "Gemini 4 Carbon"},
    {"family": "kimi-", "id": "kimi-k3-2-flash", "display_name": "Kimi K3.2 Flash"},
    {"family": "minimax-", "id": "minimax-m4", "display_name": "MiniMax-M4"},
    {"family": "qwen", "id": "qwen4-max", "display_name": "Qwen4 Max"},
    {"family": "glm-", "id": "glm-5.4", "display_name": "GLM-5.4"},
)


def current_landmarks(profiles, excluded):
    for family in LANDMARK_MODELS:
        candidates = [
            p for p in profiles if p.get("listed") and p["model"] not in excluded
            and p["release"].startswith(family["family"]) and "intelligence-index" in p["scores"]
        ]
        if not candidates:
            continue
        leader = min(candidates, key=lambda p: (-p["scores"]["intelligence-index"], p["model"], p["id"]))
        yield {"id": leader["model"], "display_name": leader["name"], "badge": "公开参照",
               "note": "按当前公开指数选择同系列未配置的参照型号。工作评分按各项实测覆盖选定同一档位。"}


DISPLAY_NAMES: dict[str, str] = {
    "gpt-6.2-astra": "GPT-6.2 Astra",
    "gpt-6.2-sol": "GPT-6.2 Sol",
    "gpt-6.1-sol": "GPT-6.1 Sol",
    "gpt-6.1-terra": "GPT-6.1 Terra",
    "gpt-6-astra": "GPT-6 Astra",
    "gpt-6-sol": "GPT-6 Sol",
    "gpt-6-luna": "GPT-6 Luna",
    "gpt-5.6-sol": "GPT-5.6 Sol",
    "gpt-5.6-terra": "GPT-5.6 Terra",
    "gpt-5.6-luna": "GPT-5.6 Luna",
    "gemini-4-neon": "Gemini 4 Neon",
    "gemini-4-hydrogen": "Gemini 4 Hydrogen",
    "gemini-3.8-flash": "Gemini 3.8 Flash",
    "gemini-3-flash": "Gemini 3 Flash",
    "gemini-3.5-flash-lite": "Gemini 3.5 Flash-Lite",
    "deepseek-v4-pro": "DeepSeek V4 Pro",
    "deepseek-flash": "DeepSeek Flash",
    "glm-5.3": "GLM-5.3",
    "glm-5.3-flash": "GLM-5.3 Flash",
    "glm-5.3-flashx": "GLM-5.3 FlashX",
    "kimi-k3": "Kimi K3",
    "kimi-k2.7-code": "Kimi K2.7 Code",
    "minimax-m3": "MiniMax M3",
    "minimax-m3.1-flash": "MiniMax M3.1 Flash",
    "qwen3.8-max": "Qwen 3.8 Max",
    "mimo-v2.6-pro": "MiMo V2.6 Pro",
    "mimo-v2.6-flash": "MiMo V2.6 Flash",
}

CHANNEL_META: tuple[tuple[str, str, str], ...] = (
    ("gpt-", "Codex / ChatGPT 官方", "openai"),
    ("gemini-", "反代 Gemini", "gemini"),
    ("deepseek-", "DeepSeek 官方", "deepseek"),
    ("glm-", "智谱 GLM", "zhipu"),
    ("kimi-", "Kimi 月之暗面", "kimi"),
    ("minimax-", "MiniMax", "minimax"),
    ("qwen", "阿里百炼 Qwen", "qwen"),
    ("mimo-", "小米 MiMo", "mimo"),
    ("claude-", "Claude / WorkBuddy", "claude"),
    ("tencent-", "WorkBuddy 免费内置", "workbuddy"),
    ("grok-", "xAI 标杆", "xai"),
    ("mistral-", "Mistral 标杆", "mistral"),
    ("gemma-", "Google 开源基线", "google"),
)


def _channel_for(model_id: str, is_landmark: bool = False) -> tuple[str, str]:
    low = model_id.lower()
    if low in WORKBUDDY_MODELS:
        meta = WORKBUDDY_MODELS[low]
        return meta["channel"], meta["provider_group"]
    for prefix, label, group in CHANNEL_META:
        if low.startswith(prefix):
            return ("行业标杆" if is_landmark else label), group
    return ("行业标杆" if is_landmark else "本机配置"), "other"


def _percentile(raw: float, ref: list[float]) -> float | None:
    if len(ref) < MIN_REFERENCE:
        return None
    lo = bisect_left(ref, raw)
    hi = bisect_right(ref, raw)
    return 100.0 * (lo + hi) / (2.0 * len(ref))


def _load_gemini_restrictions() -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(GEMINI_CHECK.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in data.get("results") or data.get("models") or []:
        if isinstance(row, dict) and row.get("model"):
            out[str(row["model"]).lower()] = row
    return out


def _load_db_pricing_and_usage(db_path: pathlib.Path = CC_DB) -> tuple[dict[str, dict[str, float]], dict[str, dict[str, Any]]]:
    pricing: dict[str, dict[str, float]] = {}
    usage: dict[str, dict[str, Any]] = {}
    if not db_path.is_file():
        return pricing, usage
    try:
        with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True, timeout=2)) as con:
            for mid, inp, outp in con.execute(
                "SELECT model_id, input_cost_per_million, output_cost_per_million FROM model_pricing"
            ):
                if not mid:
                    continue
                try:
                    iv = float(inp) if inp is not None else None
                    ov = float(outp) if outp is not None else None
                except (TypeError, ValueError):
                    continue
                if iv is not None and ov is not None and math.isfinite(iv) and math.isfinite(ov):
                    # Standard 3:1 input:output blended price per 1M tokens
                    blended = round((iv * 3.0 + ov) / 4.0, 4)
                    pricing[str(mid).lower()] = {"input": iv, "output": ov, "blended": blended}

            for mid, ok_c, err_c, usd in con.execute(
                """SELECT lower(model),
                          SUM(CASE WHEN status_code>=200 AND status_code<300 THEN 1 ELSE 0 END),
                          SUM(CASE WHEN status_code>=400 THEN 1 ELSE 0 END),
                          ROUND(SUM(COALESCE(total_cost_usd, 0)), 2)
                   FROM proxy_request_logs
                   WHERE created_at >= strftime('%s','now','-14 days') AND model IS NOT NULL
                   GROUP BY lower(model)"""
            ):
                if not mid:
                    continue
                total = int(ok_c or 0) + int(err_c or 0)
                usage[str(mid)] = {
                    "calls_14d": total,
                    "ok_14d": int(ok_c or 0),
                    "errors_14d": int(err_c or 0),
                    "error_rate_14d": round(100.0 * int(err_c or 0) / total, 1) if total else 0.0,
                    "cost_usd_14d": float(usd or 0.0),
                }
    except (OSError, sqlite3.Error):
        pass
    return pricing, usage


def _usage_for_model(model_id: str, usage_map: dict[str, dict[str, Any]]) -> dict[str, Any]:
    keys = [model_id.lower()]
    if model_id.lower() in WORKBUDDY_MODELS:
        keys.extend(a.lower() for a in WORKBUDDY_MODELS[model_id.lower()].get("aliases", []))
    agg = {"calls_14d": 0, "ok_14d": 0, "errors_14d": 0, "cost_usd_14d": 0.0}
    seen: set[str] = set()
    for k in keys:
        if k in seen or k not in usage_map:
            continue
        seen.add(k)
        u = usage_map[k]
        agg["calls_14d"] += u["calls_14d"]
        agg["ok_14d"] += u["ok_14d"]
        agg["errors_14d"] += u["errors_14d"]
        agg["cost_usd_14d"] = round(agg["cost_usd_14d"] + u["cost_usd_14d"], 2)
    agg["error_rate_14d"] = round(100.0 * agg["errors_14d"] / agg["calls_14d"], 1) if agg["calls_14d"] else 0.0
    return agg


def _pick_flagship_profile(profiles: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Pick the richest flagship profile (preferring unqualified, higher score coverage, xhigh/max/high)."""
    if not profiles:
        return None
    effort_rank = {
        "xhigh": 0, "max": 1, "high": 2, "medium": 3, "low": 4,
        "reasoning": 5, "unspecified": 6, "minimal": 7, "none": 8, "non-reasoning": 9,
    }
    core_keys = {
        "frontiercode-2-0", "terminalbench-4-1", "terminal-bench-science",
        "automationbench-aa", "aa-briefcase", "gdp-pdf", "hle-diamond",
        "atlas-finance-aa", "mlcr-aa", "artificial-analysis-long-context-reasoning",
        "aa-analyst-agent", "aa-calendarbench", "aa-inboxbench",
        "omniscience-net", "intelligence-index",
    }

    def key(p: dict[str, Any]) -> tuple[Any, ...]:
        sc = p.get("scores") or {}
        core_hits = sum(1 for k in core_keys if k in sc)
        return (
            bool(p.get("qualified", False)),
            -core_hits,
            -len(sc),
            effort_rank.get(str(p.get("effort") or "unspecified"), 20),
            str(p.get("id") or ""),
        )

    return sorted(profiles, key=key)[0]


def same_tier_peer(ranked: list[dict[str, Any]], dimension: str) -> dict[str, Any] | None:
    if not ranked:
        return None
    first = ranked[0]
    primary_score = first["dimensions"][dimension]["display_score"]
    for item in ranked[1:]:
        score = item["dimensions"][dimension]["display_score"]
        if (item["provider_group"] and first["provider_group"] and item["provider_group"] != first["provider_group"]
                and abs(primary_score - score) <= SAME_TIER_POINTS):
            return item
    return None


def build_studio_snapshot(
    inventory_models: list[dict[str, Any]],
    public: dict[str, Any],
    evidence: dict[str, Any] | None = None,
    db_path: pathlib.Path = CC_DB,
    *, dimensions: tuple[dict[str, Any], ...] = STUDIO_DIMENSIONS, pinned_policy: bool = False,
) -> dict[str, Any]:
    """Build the curated personal multi-benchmark studio payload."""
    evidence = work_benchmarks.read_evidence() if evidence is None else evidence
    metric_defs = {m["id"]: m for m in public.get("metrics", []) if isinstance(m, dict) and m.get("id")}
    ev_metrics = evidence.get("metrics") or {}
    all_profiles = [p for p in (public.get("profiles") or []) if isinstance(p, dict) and p.get("model")]

    # Index AA Finance, PPTArena, StarZero evidence cleanly
    fin_by_id: dict[str, dict[str, Any]] = {}
    for item in (evidence.get("evidence") or {}).get("aa-finance-index", []):
        if item.get("id") and work_benchmarks.finance_number(item.get("raw")):
            fin_by_id[item["id"]] = item

    def finance_for(setting):
        match = fin_by_id.get(setting["id"])
        if (match and match["release"] == setting["release"] and match["effort"] == setting["effort"]
                and match["label"] == setting["label"] and match["name"] == setting["name"]):
            return match
        return None

    ppt_ref_judge = (ev_metrics.get("pptarena-full") or {}).get("reference_judge") or "GPT-6.2 Sol"
    def direct_candidates(metric):
        results = {}
        for item in (evidence.get("evidence") or {}).get(metric, []):
            if (item.get("version_status") != "as_published" or item.get("release_date_match") is False
                    or not item.get("effort") or item["effort"] == "unspecified"
                    or type(item.get("raw")) not in (int, float) or not 0 <= item["raw"] <= 100):
                continue
            if metric == "pptarena-full" and item.get("judge") != ppt_ref_judge:
                continue
            key = (work_benchmarks.identity(item["name"]), item["effort"])
            results[key] = None if key in results else item
        return results

    ppt_by_key = direct_candidates("pptarena-full")
    vid_by_key = direct_candidates("starzero-video")

    # Group all public profiles by canonical model ID (for global reference universe)
    profiles_by_model: dict[str, list[dict[str, Any]]] = {}
    for p in all_profiles:
        profiles_by_model.setdefault(str(p["model"]).lower(), []).append(p)

    # Build global reference distributions (1 flagship profile per model across ~200+ models)
    global_refs: dict[str, list[float]] = {}
    for m_id, plist in profiles_by_model.items():
        rep = _pick_flagship_profile(plist)
        if not rep:
            continue
        sc = dict(rep.get("scores") or {})
        fin_item = finance_for(rep)
        if fin_item is not None:
            sc["aa-finance-index"] = fin_item["raw"]
        for mk, mv in sc.items():
            if type(mv) in (int, float) and math.isfinite(mv):
                global_refs.setdefault(mk, []).append(float(mv))
    for arr in global_refs.values():
        arr.sort()

    # Build curated roster: ONLY user's usable models (CC Switch configured + WorkBuddy) + curated landmarks
    pricing_map, usage_map = _load_db_pricing_and_usage(db_path)
    gemini_checks = _load_gemini_restrictions()
    inv_by_id = {str(m["id"]).lower(): m for m in inventory_models if m.get("id")}
    configured_ids = sorted(m["id"].lower() for m in inventory_models if "configured" in (m.get("scopes") or []))

    curated_entries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    # 1. All configured CC Switch models
    for mid in configured_ids:
        if mid in seen_ids:
            continue
        seen_ids.add(mid)
        gem_chk = gemini_checks.get(mid)
        is_restricted = bool(gem_chk and gem_chk.get("error") == "model_not_allowed")
        ch_label, ch_group = _channel_for(mid, is_landmark=False)
        clients = list((inv_by_id.get(mid) or {}).get("configured_clients") or [])
        is_wb_native = mid in WORKBUDDY_MODELS
        curated_entries.append({
            "id": mid,
            "display_name": DISPLAY_NAMES.get(mid, mid),
            "group": "restricted" if is_restricted else "usable",
            "is_workbuddy": is_wb_native,
            "is_workbuddy_synced": "workbuddy" in clients,
            "is_landmark": False,
            "free": False,
            "channel": ch_label,
            "provider_group": ch_group,
            "clients": clients,
            "availability": "restricted_403" if is_restricted else "available",
            "availability_label": "访问受限" if is_restricted else "已配置",
            "badge": "403 受限" if is_restricted else "",
            "note": "当前反代 Key 返回 403 model_not_allowed" if is_restricted else "",
        })

    # 2. All WorkBuddy built-in / active models (HY4 free, Claude Opus 5.5, DeepSeek V4.1 Flash, Kimi K3.1 Pro, Gemini 4 Argon)
    for mid, meta in WORKBUDDY_MODELS.items():
        if mid in seen_ids:
            continue
        seen_ids.add(mid)
        curated_entries.append({
            "id": mid,
            "display_name": meta["display_name"],
            "group": "usable",
            "is_workbuddy": True,
            "is_workbuddy_synced": True,
            "is_landmark": False,
            "free": bool(meta.get("free")),
            "channel": meta["channel"],
            "provider_group": meta["provider_group"],
            "clients": ["workbuddy"],
            "availability": "workbuddy_free" if meta.get("free") else "workbuddy_active",
            "availability_label": "WorkBuddy 免费" if meta.get("free") else "WorkBuddy 内置",
            "badge": "免费主力" if meta.get("free") else "WorkBuddy",
            "note": meta["note"],
        })

    # 3. Curated watershed / famous landmark models
    for lm in current_landmarks(all_profiles, seen_ids):
        mid = lm["id"].lower()
        if mid in seen_ids:
            continue
        seen_ids.add(mid)
        _, ch_group = _channel_for(mid, is_landmark=True)
        curated_entries.append({
            "id": mid,
            "display_name": lm["display_name"],
            "group": "landmark",
            "is_workbuddy": False,
            "is_workbuddy_synced": False,
            "is_landmark": True,
            "free": False,
            "channel": "公开参照",
            "provider_group": ch_group,
            "clients": [],
            "availability": "landmark",
            "availability_label": lm["badge"],
            "badge": lm["badge"],
            "note": lm["note"],
        })

    def _metric_meta(metric_id: str) -> dict[str, Any]:
        if metric_id in ev_metrics:
            em = ev_metrics[metric_id]
            return {
                "label": em.get("label") or metric_id,
                "unit": em.get("unit") or "points",
                "source": em.get("source") or AA,
                "version": em.get("version") or "",
            }
        dm = metric_defs.get(metric_id) or {}
        return {
            "label": dm.get("name") or metric_id,
            "unit": dm.get("unit") or "%",
            "source": dm.get("url") or f"{AA}/evaluations/{metric_id}",
            "version": dm.get("version") or "",
        }

    # Score every curated model across all 7 stitched dimensions
    scored_models: list[dict[str, Any]] = []
    for entry in curated_entries:
        mid = entry["id"]
        plist = profiles_by_model.get(mid) or []
        rep = _pick_flagship_profile(plist)
        raw_scores: dict[str, float] = {}
        effort = "unspecified"
        setting = "暂无匹配公开评测"
        profile_id = ""
        if rep:
            raw_scores = dict(rep.get("scores") or {})
            effort = str(rep.get("effort") or "unspecified")
            setting = str(rep.get("setting") or effort)
            profile_id = str(rep.get("id") or "")
            fin_item = finance_for(rep)
            if fin_item is not None:
                raw_scores["aa-finance-index"] = float(fin_item["raw"])
        # A direct result is comparable only for this exact release, unqualified run and effort.
        matching = (work_benchmarks.identity(rep["name"]), effort) if rep and not rep.get("qualified") else None
        ppt_item = ppt_by_key.get(matching)
        vid_item = vid_by_key.get(matching)
        if vid_item and rep and rep.get("released_at") and vid_item.get("released_at") != rep["released_at"]:
            vid_item = None
        if ppt_item is not None:
            raw_scores["pptarena-full"] = float(ppt_item["raw"])
        if vid_item is not None:
            raw_scores["starzero-video"] = float(vid_item["raw"])

        dim_scores: dict[str, dict[str, Any]] = {}
        for dim in dimensions:
            did = dim["id"]
            is_direct = bool(dim["direct"])
            total_weighted = 0.0
            cov = 0
            comp_rows: list[dict[str, Any]] = []
            for comp in dim["components"]:
                primary_m = comp["metric"]
                fallback_m = comp.get("fallback_metric")
                w = int(comp["weight"])
                used_m = primary_m
                raw_v = raw_scores.get(primary_m)
                used_fallback = False
                if raw_v is None and fallback_m and fallback_m in raw_scores:
                    used_m = fallback_m
                    raw_v = raw_scores[fallback_m]
                    used_fallback = True
                mmeta = _metric_meta(used_m)
                pct_v = None
                if raw_v is not None and not is_direct:
                    pct_v = _percentile(float(raw_v), global_refs.get(used_m, []))
                contrib_base = (float(raw_v) if raw_v is not None else None) if is_direct else pct_v
                if contrib_base is not None:
                    cov += w
                    total_weighted += contrib_base * w / 100.0
                comp_rows.append({
                    "metric": used_m,
                    "label": mmeta["label"] + ("（旧代长文口径）" if used_fallback else ""),
                    "weight": w,
                    "unit": mmeta["unit"],
                    "source": mmeta["source"],
                    "raw": round(float(raw_v), 2) if raw_v is not None else None,
                    "percentile": round(pct_v, 1) if pct_v is not None else None,
                    "contribution": round(contrib_base * w / 100.0, 2) if contrib_base is not None else None,
                    "reference_n": len(global_refs.get(used_m, [])),
                })
            # Official score when 100% covered; normalized partial estimate only when >= 60% covered (clearly tagged!)
            strict_score = round(total_weighted, 1) if cov == 100 else None
            partial_score = round(total_weighted * 100.0 / cov, 1) if 60 <= cov < 100 else None
            dim_scores[did] = {
                "score": strict_score,
                "partial_score": partial_score,
                "display_score": strict_score if strict_score is not None else partial_score,
                "coverage": cov,
                "is_partial": strict_score is None and partial_score is not None,
                "score_kind": "published" if is_direct else "percentile",
                "components": comp_rows,
            }

        # Default personal composite score across the 5 core daily dimensions (90% of daily workload)
        core_dims = [d for d in dimensions if not d["direct"]]
        core_w_sum = 0
        core_acc = 0.0
        core_strict_count = 0
        for d in core_dims:
            ds = dim_scores[d["id"]]
            val = ds["display_score"]
            if val is not None:
                core_w_sum += d["daily_weight"]
                core_acc += val * d["daily_weight"]
                if ds["score"] is not None:
                    core_strict_count += 1
        personal_score = round(core_acc / core_w_sum, 1) if core_w_sum >= 55 else None
        core_coverage_pct = round(100.0 * core_w_sum / sum(d["daily_weight"] for d in core_dims))

        # Pricing & 14-day telemetry
        price = {"input": 0.0, "output": 0.0, "blended": 0.0} if entry["free"] else pricing_map.get(mid)
        if price is None and mid == "tencent-hy4":
            price = {"input": 0.0, "output": 0.0, "blended": 0.0}
        u14 = _usage_for_model(mid, usage_map)

        # Intelligence Index anchor (raw)
        aa_idx = raw_scores.get("intelligence-index")
        itbench_raw = raw_scores.get("itbench-aa")

        scored_models.append({
            **entry,
            "effort": effort,
            "setting": setting,
            "profile_id": profile_id,
            "release": rep.get("release") if rep else None,
            "public_label": rep.get("label") if rep else None,
            "listed": rep.get("listed") if rep else None,
            "aa_intelligence_index": round(float(aa_idx), 1) if aa_idx is not None else None,
            "itbench_raw": round(float(itbench_raw), 1) if itbench_raw is not None else None,
            "personal_score": personal_score,
            "core_coverage_pct": core_coverage_pct,
            "core_strict_dims": core_strict_count,
            "dimensions": dim_scores,
            "pricing": price,
            "usage_14d": u14,
        })

    scored_models.sort(key=lambda m: (
        m["group"] == "restricted",
        -(m["personal_score"] if m["personal_score"] is not None else -1.0),
        m["id"],
    ))

    usable_models = [m for m in scored_models if m["group"] == "usable"]
    landmark_models = [m for m in scored_models if m["group"] == "landmark"]
    restricted_models = [m for m in scored_models if m["group"] == "restricted"]

    # Task champions per dimension (from user's usable models + top landmark anchor)
    champions: list[dict[str, Any]] = []
    for dim in dimensions:
        did = dim["id"]
        ranked_usable = sorted(
            [m for m in usable_models if m["dimensions"][did]["display_score"] is not None],
            key=lambda m: -(m["dimensions"][did]["display_score"] or -1.0),
        )
        ranked_value = sorted(
            [
                m for m in ranked_usable
                if m["free"] or (m["pricing"] and m["pricing"]["blended"] <= 1.2)
            ],
            key=lambda m: -(m["dimensions"][did]["display_score"] or -1.0),
        )
        ranked_lm = sorted(
            [m for m in landmark_models if m["dimensions"][did]["display_score"] is not None],
            key=lambda m: -(m["dimensions"][did]["display_score"] or -1.0),
        )
        top_u = ranked_usable[0] if ranked_usable else None
        top_v = ranked_value[0] if ranked_value else None
        top_l = ranked_lm[0] if ranked_lm else None
        champions.append({
            "dim_id": did,
            "label": dim["label"],
            "short": dim["short"],
            "daily_weight": dim["daily_weight"],
            "accent": dim["accent"],
            "icon": dim["icon"],
            "summary": dim["summary"],
            "benchmarks": [c["label"] for c in dim["components"]],
            "champion": {
                "id": top_u["id"],
                "name": top_u["display_name"],
                "channel": top_u["channel"],
                "score": top_u["dimensions"][did]["display_score"],
                "is_partial": top_u["dimensions"][did]["is_partial"],
            } if top_u else None,
            "value_pick": {
                "id": top_v["id"],
                "name": top_v["display_name"],
                "free": top_v["free"],
                "blended_usd": (top_v["pricing"] or {}).get("blended"),
                "score": top_v["dimensions"][did]["display_score"],
            } if top_v else None,
            "landmark": {
                "id": top_l["id"],
                "name": top_l["display_name"],
                "badge": top_l["badge"],
                "score": top_l["dimensions"][did]["display_score"],
            } if top_l else None,
        })

    # Visual multi-scenario failover ladders (Primary -> Independent Cross-Vendor Same-Tier Backup -> Low-Cost/Free Safety Net)
    failover_ladders: list[dict[str, Any]] = []
    for dim in dimensions[:5]:
        did = dim["id"]
        ranked = sorted(
            [m for m in usable_models if m["dimensions"][did]["display_score"] is not None],
            key=lambda m: -(m["dimensions"][did]["display_score"] or -1.0),
        )
        if not ranked:
            continue
        primary = ranked[0]
        p_score = primary["dimensions"][did]["display_score"]
        peer = same_tier_peer(ranked, did)
        if pinned_policy and not peer and len(ranked) > 1:
            # Preserve the established gateway's priority order; it separately checks score, vendor and effort.
            peer = ranked[1]
        # Free or ultra-low-cost safety net (independent provider if possible)
        safety = next(
            (m for m in ranked if (m["free"] or (m["pricing"] and m["pricing"]["blended"] <= 0.6))
             and m["id"] not in {primary["id"], peer["id"] if peer else ""}),
            None,
        )

        def _node(m: dict[str, Any] | None, role: str) -> dict[str, Any] | None:
            if not m:
                return None
            sc = m["dimensions"][did]["display_score"]
            return {
                "id": m["id"],
                "name": m["display_name"],
                "role": role,
                "channel": m["channel"],
                "provider_group": m["provider_group"],
                "effort": m["effort"],
                "score": sc,
                "delta": round(sc - p_score, 1) if (sc is not None and p_score is not None and role != "primary") else 0.0,
                "free": m["free"],
                "blended_usd": (m["pricing"] or {}).get("blended"),
                "error_rate_14d": m["usage_14d"]["error_rate_14d"],
                "calls_14d": m["usage_14d"]["calls_14d"],
                "independent": m["provider_group"] != primary["provider_group"] if role != "primary" else True,
            }

        failover_ladders.append({
            "dim_id": did,
            "label": dim["label"],
            "short": dim["short"],
            "accent": dim["accent"],
            "daily_weight": dim["daily_weight"],
            "primary": _node(primary, "primary"),
            "backup": _node(peer, "backup"),
            "safety_net": _node(safety, "safety"),
        })

    best_overall = next((m for m in usable_models if m["personal_score"] is not None), None)
    best_free = next((m for m in usable_models if m["free"] and m["personal_score"] is not None), None)
    best_budget = next(
        (m for m in usable_models if not m["free"] and m["pricing"] and m["pricing"]["blended"] <= 1.0 and m["personal_score"] is not None),
        None,
    )

    return {
        "ok": True,
        "as_of": max(str(evidence.get("observed_at") or ""), str(public.get("observed_at") or "")),
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "summary": {
            "usable_count": len(usable_models),
            "workbuddy_count": sum(1 for m in usable_models if m["is_workbuddy"]),
            "landmark_count": len(landmark_models),
            "restricted_count": len(restricted_models),
            "universe_models": len(profiles_by_model),
            "best_overall": {
                "id": best_overall["id"],
                "name": best_overall["display_name"],
                "score": best_overall["personal_score"],
                "channel": best_overall["channel"],
            } if best_overall else None,
            "best_free": {
                "id": best_free["id"],
                "name": best_free["display_name"],
                "score": best_free["personal_score"],
            } if best_free else None,
            "best_budget": {
                "id": best_budget["id"],
                "name": best_budget["display_name"],
                "score": best_budget["personal_score"],
                "blended_usd": best_budget["pricing"]["blended"],
            } if best_budget else None,
        },
        "dimensions": [
            {
                "id": d["id"],
                "label": d["label"],
                "short": d["short"],
                "daily_weight": d["daily_weight"],
                "icon": d["icon"],
                "accent": d["accent"],
                "summary": d["summary"],
                "direct": d["direct"],
                "components": [
                    {
                        "metric": c["metric"],
                        "label": c["label"],
                        "weight": c["weight"],
                        "reference_n": len(global_refs.get(c["metric"], [])),
                    }
                    for c in d["components"]
                ],
            }
            for d in dimensions
        ],
        "presets": list(WEIGHT_PRESETS),
        "champions": champions,
        "failover_ladders": failover_ladders,
        "models": scored_models,
        "methodology": (
            f"公开来源包括 Artificial Analysis 的 {len(metric_defs)} 项指标、金融与会计指数、PPTArena 和 StarZero。"
            "每个型号取一条设置计算各项百分位，按场景权重汇总。分项覆盖不足 60% 时留空，部分覆盖会标明。"
            "PPT 和视频只用同版本同档位的直接评测。已配置仅表示存在通道，参照型号不参与转发。"
        ),
    }
