#!/usr/bin/env python3
"""Automated Mainstream Model Release & Benchmark Tracker (10 Labs + 2-Day Deferred Retry Queue).

Watches daily news/Hermes model announcements for the 10 mainstream labs:
Claude, Gemini, GPT, DeepSeek, Kimi, Qwen, Grok, MiniMax, MiMo, GLM.
When a new model release is detected:
- Checks whether it already matches metrics in the authoritative local benchmark snapshot.
- If matched, records an update candidate / refreshes local studio cache.
- If benchmark scores are not published yet, enqueues the model with `retry_after = now + 2 days`
  so Hermes automatically re-checks 48 hours later without spamming.
"""

from __future__ import annotations

import datetime as dt
import importlib
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from typing import Any

benchmark_edition = importlib.import_module(f"{__package__}.benchmark_edition" if __package__ else "benchmark_edition")

STATE_DIR = pathlib.Path(__file__).resolve().parents[1] / "state"
CONFIG_DIR = pathlib.Path(__file__).resolve().parents[1] / "config"
SCRIPTS_DIR = pathlib.Path(__file__).resolve().parents[1] / "scripts"
WATCH_FILE = STATE_DIR / "benchmark_watch_queue.json"
PUBLIC_BENCH_FILE = CONFIG_DIR / "public-benchmark-profiles.json"
PUBLIC_SNAPSHOT_FILE = CONFIG_DIR / "benchmark-snapshot.json"

FRONTIER_REPLACEMENTS: dict[str, dict[str, str]] = {
    "tau2-bench": {"replacement": "tau3-banking / apex-agents-aa", "reason": "多模型接近满分，切向更难的多步工具与代理基准"},
    "gpqa-diamond": {"replacement": "hle-diamond / critpt-v2-hard", "reason": "可结合 HLE-Diamond 与 CritPt v2 Hard 分析"},
    "aime-2025": {"replacement": "humanitys-last-exam / critpt-v2-hard", "reason": "竞赛数学题集接近满分，改用跨学科高难推理"},
    "terminalbench-2-1": {"replacement": "terminalbench-4-1 / terminalbench-hard", "reason": "旧版终端测评区分度下降，建议参考 Terminal-Bench 4.1"},
    "omniscience-non-hallucination": {"replacement": "omniscience-net / omniscience-accuracy", "reason": "单项非幻觉率偏饱和，改用综合知识净分"},
    "mmmu-pro": {"replacement": "vials-aa / mka", "reason": "多模态传统题接近 90%，补充新一代视觉与多模态基准"},
    "artificial-analysis-long-context-reasoning": {"replacement": "mlcr-aa / gdp-pdf", "reason": "常规长文推理接近 89%，补充多文档专业长文评测"},
}


def _public_snapshot() -> dict[str, Any]:
    publication = benchmark_edition.read(CONFIG_DIR)
    if publication:
        return publication["public"]
    return json.loads(PUBLIC_BENCH_FILE.read_text(encoding="utf-8"))


def analyze_benchmark_saturation() -> dict[str, Any]:
    """Avoid treating several efforts of one model as different frontier models."""
    try:
        raw = _public_snapshot()
    except (OSError, ValueError, KeyError, TypeError):
        return {"ok": False, "observed_at": "", "saturated": [], "approaching": [], "healthy_count": 0}

    metrics_meta = {str(m.get("id")): m for m in (raw.get("metrics") or []) if m.get("id")}
    vals: dict[str, dict[str, float]] = defaultdict(dict)
    for prof in raw.get("profiles") or []:
        release = prof.get("release")
        if not release or prof.get("deprecated") or not prof.get("listed", True):
            continue
        for mid, score in (prof.get("scores") or {}).items():
            if type(score) in (int, float):
                best = vals[str(mid)]
                best[release] = max(best.get(release, score), score)

    saturated: list[dict[str, Any]] = []
    approaching: list[dict[str, Any]] = []
    healthy: list[dict[str, Any]] = []

    for mid, scores in vals.items():
        meta = metrics_meta.get(mid) or {}
        if meta.get("unit") != "%" or len(scores) < 10:
            continue
        ranked = sorted(scores.values(), reverse=True)
        top5 = ranked[:5]
        top1 = round(top5[0], 1)
        top5_avg = round(sum(top5) / len(top5), 1)
        spread = round(top5[0] - top5[-1], 2)
        rep = FRONTIER_REPLACEMENTS.get(mid) or {
            "replacement": "hle-diamond / frontiercode-2-0 / terminalbench-4-1",
            "reason": "头部模型已逼近上限，建议降低权重并切向前沿难榜",
        }
        row = {
            "id": mid,
            "name": str(meta.get("name") or mid),
            "domain": str(meta.get("domain") or "通用"),
            "models_evaluated": len(scores),
            "top1": top1,
            "top5_avg": top5_avg,
            "top5_spread": spread,
            "replacement": rep["replacement"],
            "reason": rep["reason"],
        }
        if top1 >= 91.0 or (top1 >= 89.5 and spread <= 2.5):
            row["status"] = "saturated"
            row["status_label"] = "接近满分 · 建议换项"
            saturated.append(row)
        elif top1 >= 85.0 or (top1 >= 80.0 and spread <= 2.2):
            row["status"] = "approaching"
            row["status_label"] = "逼近上限 · 持续观察"
            approaching.append(row)
        else:
            row["status"] = "healthy"
            row["status_label"] = "区分度充足"
            healthy.append(row)

    saturated.sort(key=lambda x: -x["top1"])
    approaching.sort(key=lambda x: -x["top1"])
    return {
        "ok": True,
        "observed_at": str(raw.get("observed_at") or ""),
        "saturated": saturated,
        "approaching": approaching,
        "healthy_count": len(healthy),
        "release_count": raw.get("release_count", len({p["release"] for p in raw.get("profiles", [])})),
        "total_pct_benchmarks": len(saturated) + len(approaching) + len(healthy),
    }


def run_full_benchmark_refresh() -> dict[str, Any]:
    """Only count a refresh after the collector receipt matches the installed edition."""
    step: dict[str, Any] = {"label": "模型、工作场景与 AgentClash", "ok": False}
    try:
        job = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_DIR / "refresh_benchmark_edition.py"),
             "--output-dir", str(CONFIG_DIR)], capture_output=True, text=True, timeout=600)
        if job.returncode:
            step["error"] = "already_running" if job.returncode == 2 else "collection_failed"
        else:
            receipt = json.loads(job.stdout.strip().splitlines()[-1])
            installed = benchmark_edition.read(CONFIG_DIR)
            if not installed or receipt.get("ok") is not True or receipt.get("revision") != installed["revision"]:
                step["error"] = "revision_mismatch"
            else:
                step.update(ok=True, revision=installed["revision"], summary=installed["public"]["observed_at"])
    except subprocess.TimeoutExpired:
        step["error"] = "timeout"
    except (AttributeError, KeyError, IndexError, OSError, TypeError, ValueError):
        step["error"] = "invalid_receipt"
    # News indexing is independent of the public feeds and cannot mask a failed fetch.
    try:
        watch = scan_news_and_update() if step.get("error") != "already_running" else {}
    except Exception:
        watch = {"ok": False, "error": "news_scan_failed"}
    sat = analyze_benchmark_saturation()
    state = _load_watch()
    state["last_full_attempt_at"] = dt.datetime.now().isoformat(timespec="seconds")
    if step["ok"]:
        state["last_full_refresh_at"] = state["last_full_attempt_at"]
    state["last_full_refresh_steps"] = [step]
    if step.get("error") != "already_running":
        _save_watch(state)
    return {
        "ok": step["ok"],
        "revision": step.get("revision"),
        "refreshed_at": state.get("last_full_refresh_at"),
        "steps": [step],
        "watch": watch,
        "saturation": sat,
    }


VAULT_CANDIDATES = (
    pathlib.Path.home() / "Documents/软件资料/Obsidian/03-关联资料与工具/ExampleVault/知识库管理/每日早报",
    pathlib.Path.home() / "ObsidianVaults/ExampleVault/知识库管理/每日早报",
)

MAINSTREAM_LABS: tuple[dict[str, Any], ...] = (
    {"id": "claude", "label": "Claude (Anthropic)", "pattern": r"\bclaude[\s-]*(?:opus|sonnet|haiku)?[\s-]*\d+(?:\.\d+)?(?:[\s-]*[a-z]+)?\b"},
    {"id": "gemini", "label": "Gemini (Google)", "pattern": r"\bgemini[\s-]*\d+(?:\.\d+)?(?:[\s-]*(?:pro|flash|ultra|neon|hydrogen|lite|thinking))*\b"},
    {"id": "gpt", "label": "GPT (OpenAI)", "pattern": r"\b(?:gpt[\s-]*\d+(?:\.\d+)?(?:[\s-]*(?:pro|mini|codex|sol|astra|turbo|o))?|o[34][\s-]*(?:mini|pro)?)\b"},
    {"id": "deepseek", "label": "DeepSeek", "pattern": r"\bdeepseek[\s-]*(?:v\d+(?:\.\d+)?|r\d+(?:\.\d+)?)(?:[\s-]*(?:flash|pro|chat|reasoner|lite))?\b"},
    {"id": "kimi", "label": "Kimi (Moonshot)", "pattern": r"\bkimi[\s-]*(?:k\d+(?:\.\d+)?|v\d+(?:\.\d+)?)(?:[\s-]*(?:thinking|pro|flash|turbo))?\b"},
    {"id": "qwen", "label": "千问 Qwen (阿里)", "pattern": r"\bqwen[\s-]*\d+(?:\.\d+)?(?:[\s-]*(?:max|plus|turbo|coder|vl|omni|thinking))?\b"},
    {"id": "grok", "label": "Grok (xAI)", "pattern": r"\bgrok[\s-]*\d+(?:\.\d+)?(?:[\s-]*(?:fast|mini|pro|heavy))?\b"},
    {"id": "minimax", "label": "MiniMax", "pattern": r"\bminimax[\s-]*(?:m\d+(?:\.\d+)?|abab\d+)(?:[\s-]*(?:flash|pro|lightning))?\b"},
    {"id": "mimo", "label": "小米 MiMo", "pattern": r"\bmimo[\s-]*(?:v?\d+(?:\.\d+)?)(?:[\s-]*(?:pro|flash|rl|omni))?\b"},
    {"id": "glm", "label": "智谱 GLM", "pattern": r"\bglm[\s-]*\d+(?:\.\d+)?(?:[\s-]*(?:plus|flash|flashx|air|pro|z\d))?\b"},
)


def _load_watch() -> dict[str, Any]:
    if WATCH_FILE.is_file():
        try:
            data = json.loads(WATCH_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {
        "updated_at": "",
        "labs": [x["id"] for x in MAINSTREAM_LABS],
        "pending_retry": [],
        "matched_recent": [],
        "last_scan_sources": 0,
    }


def _save_watch(data: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=STATE_DIR, delete=False, encoding="utf-8") as f:
        tmp = pathlib.Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
            os.replace(tmp, WATCH_FILE)
        finally:
            tmp.unlink(missing_ok=True)


def _known_benchmark_models() -> set[str]:
    known: set[str] = set()
    try:
        raw = _public_snapshot()
        for prof in raw.get("profiles") or []:
            for key in ("model", "release", "name"):
                if prof.get(key):
                    known.add(_norm_model(prof[key]))
        known.update(_norm_model(key) for key in raw.get("model_releases", {}) if key)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if PUBLIC_SNAPSHOT_FILE.is_file():
        try:
            snap = json.loads(PUBLIC_SNAPSHOT_FILE.read_text(encoding="utf-8"))
            for row in snap.get("rows") or []:
                m = str(row.get("model") or "").strip().lower()
                if m:
                    known.add(re.sub(r"[\s_]+", "-", m))
        except Exception:
            pass
    return known


def _norm_model(name: str) -> str:
    return re.sub(r"[\s_]+", "-", (name or "").strip().lower())


def extract_mainstream_mentions(text: str) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for lab in MAINSTREAM_LABS:
        for m in re.finditer(lab["pattern"], text or "", re.IGNORECASE):
            raw = " ".join(m.group(0).split())
            norm = _norm_model(raw)
            if len(norm) < 4 or norm in seen:
                continue
            seen.add(norm)
            found.append({"lab": lab["id"], "lab_label": lab["label"], "model": norm, "display": raw})
    return found


def scan_news_and_update(*, extra_text: str = "", news_dir: pathlib.Path | None = None) -> dict[str, Any]:
    now = dt.datetime.now()
    today = now.date().isoformat()
    state = _load_watch()
    known = _known_benchmark_models()

    texts: list[str] = [extra_text] if extra_text else []
    sources_count = 0
    target_dir = news_dir or next((d for d in VAULT_CANDIDATES if d.is_dir()), None)
    if target_dir and target_dir.is_dir():
        for p in sorted(target_dir.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True)[:5]:
            try:
                texts.append(p.read_text(encoding="utf-8", errors="ignore")[:12000])
                sources_count += 1
            except OSError:
                continue

    mentions = extract_mainstream_mentions("\n\n".join(texts))
    pending_map: dict[str, dict[str, Any]] = {
        str(item.get("model")): item for item in (state.get("pending_retry") or []) if item.get("model")
    }
    matched_map: dict[str, dict[str, Any]] = {
        str(item.get("model")): item for item in (state.get("matched_recent") or []) if item.get("model")
    }

    newly_matched: list[str] = []
    newly_queued: list[str] = []
    for item in mentions:
        mid = item["model"]
        if any(mid == km or mid in km or km in mid for km in known):
            pending_map.pop(mid, None)
            if mid not in matched_map:
                newly_matched.append(mid)
            matched_map[mid] = {
                **item,
                "status": "matched",
                "matched_at": today,
            }
        else:
            if mid not in pending_map:
                retry_date = (now.date() + dt.timedelta(days=2)).isoformat()
                pending_map[mid] = {
                    **item,
                    "status": "awaiting_benchmark",
                    "first_seen": today,
                    "retry_after": retry_date,
                    "attempts": 1,
                }
                newly_queued.append(mid)
            else:
                entry = pending_map[mid]
                if str(entry.get("retry_after") or "") <= today:
                    entry["attempts"] = int(entry.get("attempts") or 1) + 1
                    entry["retry_after"] = (now.date() + dt.timedelta(days=2)).isoformat()
                    entry["last_checked"] = today

    state["updated_at"] = now.isoformat(timespec="seconds")
    state["labs"] = [x["id"] for x in MAINSTREAM_LABS]
    state["pending_retry"] = list(pending_map.values())[:24]
    state["matched_recent"] = list(matched_map.values())[-24:]
    state["last_scan_sources"] = sources_count
    _save_watch(state)
    return {
        "ok": True,
        "updated_at": state["updated_at"],
        "labs": [{"id": x["id"], "label": x["label"]} for x in MAINSTREAM_LABS],
        "known_benchmark_count": len(known),
        "scanned_sources": sources_count,
        "newly_matched": newly_matched,
        "newly_queued": newly_queued,
        "pending_retry": state["pending_retry"],
        "matched_recent": state["matched_recent"],
    }


def get_watch_state() -> dict[str, Any]:
    state = _load_watch()
    sat = analyze_benchmark_saturation()
    return {
        "ok": True,
        "updated_at": state.get("updated_at") or "",
        "last_full_refresh_at": state.get("last_full_refresh_at") or sat.get("observed_at") or "",
        "last_full_attempt_at": state.get("last_full_attempt_at", ""),
        "last_full_refresh_steps": state.get("last_full_refresh_steps") or [],
        "schedule_note": "每日 06:30 自动拉取权威榜单 + 10 大厂商追榜 + 饱和度重算",
        "labs": [{"id": x["id"], "label": x["label"]} for x in MAINSTREAM_LABS],
        "known_benchmark_count": sat.get("release_count", 0),
        "pending_retry": state.get("pending_retry") or [],
        "matched_recent": state.get("matched_recent") or [],
        "last_scan_sources": int(state.get("last_scan_sources") or 0),
        "saturation": sat,
    }
