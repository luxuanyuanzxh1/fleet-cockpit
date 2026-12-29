#!/usr/bin/env python3
"""Night Quiet Mode controller for Dual-Mac Fleet Cockpit.

One-click toggle for sleeping hours that controls both MacBook Pro and Mac mini:
1. Fan speed ceiling (quiet fan cap on MacBook via book_fan auto_curve max_pct,
   and quiet/system mode on Mac mini via mini_fan without noisy boosts; includes
   thermal safety override above safety_temp_c).
2. Concurrency caps (NOT killing processes — writes structured concurrency limits
   for AI model calls, parallel Agent workers, factor backtest workers, and media
   transcription jobs, synced to local state + Mac mini shared policy file).
"""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import pathlib
import shlex
import threading
from contextlib import contextmanager
from typing import Any

import book_fan
import mini_transport

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "state"
STATE_FILE = STATE_DIR / "night_quiet_mode.json"
LOCK_FILE = STATE_DIR / "night_quiet_mode.lock"
SHARED_POLICY_FILE = pathlib.Path.home() / "Library/Application Support/DualMacAgents/night_quiet_policy.json"

_DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "control_book": True,
    "control_mini": True,
    "book_fan_max_pct": 38,        # ~2400-2700 RPM quiet ceiling on MacBook
    "book_fan_start_temp_c": 82.0, # delay ramp-up until 82C
    "mini_fan_start_temp_c": 86.0, # keep Mac mini quiet (no noisy boost)
    "thermal_safety_temp_c": 94.0, # hard thermal safety guard
    "max_ai_concurrency": 3,       # max parallel LLM requests across harnesses
    "max_agent_workers": 2,        # max parallel coding/research agents
    "max_quant_workers": 1,        # max parallel factor backtest workers
    "max_media_workers": 1,        # max parallel video transcription workers
    "schedule_enabled": False,
    "schedule_start": "23:30",
    "schedule_end": "07:30",
}

_THREAD_LOCK = threading.Lock()


@contextmanager
def _locked():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOCK_FILE, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def _clamp_int(val: Any, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(round(float(val)))))
    except (TypeError, ValueError):
        return default


def _clamp_float(val: Any, lo: float, hi: float, default: float) -> float:
    try:
        return round(max(lo, min(hi, float(val))), 1)
    except (TypeError, ValueError):
        return default


def _read_state_unlocked() -> dict[str, Any]:
    if not STATE_FILE.exists():
        st = {
            "version": 1,
            "config": dict(_DEFAULT_CONFIG),
            "saved_book_policy": None,
            "last_apply": {},
            "updated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        _write_state_unlocked(st)
        return st
    try:
        raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("invalid")
        cfg = dict(_DEFAULT_CONFIG)
        cfg.update(raw.get("config") or {})
        raw["config"] = cfg
        raw.setdefault("saved_book_policy", None)
        raw.setdefault("last_apply", {})
        return raw
    except Exception:
        return {
            "version": 1,
            "config": dict(_DEFAULT_CONFIG),
            "saved_book_policy": None,
            "last_apply": {},
            "updated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        }


def _write_state_unlocked(data: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)
    # Mirror concurrency policy to shared location for harnesses/scripts to read
    try:
        SHARED_POLICY_FILE.parent.mkdir(parents=True, exist_ok=True)
        cfg = data.get("config") or {}
        policy_doc = {
            "enabled": bool(cfg.get("enabled")),
            "max_ai_concurrency": int(cfg.get("max_ai_concurrency", 3)),
            "max_agent_workers": int(cfg.get("max_agent_workers", 2)),
            "max_quant_workers": int(cfg.get("max_quant_workers", 1)),
            "max_media_workers": int(cfg.get("max_media_workers", 1)),
            "book_fan_max_pct": int(cfg.get("book_fan_max_pct", 38)),
            "mini_fan_start_temp_c": float(cfg.get("mini_fan_start_temp_c", 86.0)),
            "updated_at": data["updated_at"],
        }
        stmp = SHARED_POLICY_FILE.with_suffix(".json.tmp")
        stmp.write_text(json.dumps(policy_doc, ensure_ascii=False, indent=2), encoding="utf-8")
        stmp.replace(SHARED_POLICY_FILE)
    except Exception:
        pass


def _apply_mini_quiet(cfg: dict[str, Any], enabled: bool) -> dict[str, Any]:
    """Apply quiet fan policy + concurrency cap file on Mac mini safely."""
    results: dict[str, Any] = {"ok": False, "fan": None, "concurrency_synced": False}
    try:
        if enabled:
            fan_payload = {
                "action": "auto_curve",
                "preset": "quiet",
                "start_temp_c": float(cfg.get("mini_fan_start_temp_c", 86.0)),
                "hysteresis_c": 6.0,
            }
        else:
            fan_payload = {"action": "system"}
        res = mini_transport.MINI.write_probe(
            "/fan/policy",
            fan_payload,
            14,
            mini_transport.MINI.ssh_probe_routes(),
        )
        results["fan"] = {"ok": bool(res and res.get("ok")), "mode": fan_payload["action"]}
    except Exception as exc:
        results["fan"] = {"ok": False, "error": str(exc)[:100]}

    # Sync concurrency policy JSON to Mac mini (non-blocking, best-effort)
    try:
        policy_json = json.dumps(
            {
                "enabled": enabled,
                "max_ai_concurrency": int(cfg.get("max_ai_concurrency", 3)),
                "max_agent_workers": int(cfg.get("max_agent_workers", 2)),
                "max_quant_workers": int(cfg.get("max_quant_workers", 1)),
                "max_media_workers": int(cfg.get("max_media_workers", 1)),
                "updated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            },
            ensure_ascii=False,
        )
        cmd = shlex.join([
            "python3",
            "-c",
            "import pathlib, sys; p = pathlib.Path.home()/'Library/Application Support/DualMacAgents/night_quiet_policy.json'; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(sys.argv[1], encoding='utf-8'); print('OK')",
            policy_json,
        ])
        out, _route = mini_transport.MINI.write_command(cmd, timeout=10)
        results["concurrency_synced"] = "OK" in (out or "")
    except Exception as exc:
        results["concurrency_error"] = str(exc)[:100]

    results["ok"] = bool((results.get("fan") or {}).get("ok") or results.get("concurrency_synced"))
    return results


def _apply_book_quiet(cfg: dict[str, Any], enabled: bool, saved_policy: dict[str, Any] | None) -> dict[str, Any]:
    try:
        if enabled:
            max_pct = _clamp_int(cfg.get("book_fan_max_pct"), 15, 70, 38)
            start_c = _clamp_float(cfg.get("book_fan_start_temp_c"), 68.0, 92.0, 82.0)
            min_pct = min(25, max_pct)
            res = book_fan.apply_action(
                {
                    "action": "auto_curve",
                    "preset": "quiet",
                    "start_temp_c": start_c,
                    "max_temp_c": min(96.0, start_c + 12.0),
                    "hysteresis_c": 6.0,
                    "min_pct": min_pct,
                    "max_pct": max_pct,
                }
            )
            return {
                "ok": bool(res.get("ok")),
                "needs_install": bool(res.get("needs_install")),
                "message": res.get("message") or f"MacBook 风扇上限已设为 {max_pct}%",
            }
        else:
            if saved_policy and saved_policy.get("mode") == "auto_curve":
                res = book_fan.apply_action(
                    {
                        "action": "auto_curve",
                        "preset": saved_policy.get("preset", "balanced"),
                        "start_temp_c": saved_policy.get("start_temp_c", 70.0),
                        "max_temp_c": saved_policy.get("max_temp_c", 88.0),
                        "hysteresis_c": saved_policy.get("hysteresis_c", 5.0),
                        "min_pct": saved_policy.get("min_pct", 35),
                        "max_pct": saved_policy.get("max_pct", 100),
                    }
                )
            else:
                res = book_fan.apply_action({"action": "system"})
            return {"ok": bool(res.get("ok")), "message": res.get("message") or "MacBook 风扇已恢复正常"}
    except Exception as exc:
        return {"ok": False, "message": str(exc)[:120]}


def get_status() -> dict[str, Any]:
    with _locked():
        st = _read_state_unlocked()
    cfg = st.get("config") or dict(_DEFAULT_CONFIG)
    return {
        "ok": True,
        "enabled": bool(cfg.get("enabled")),
        "config": cfg,
        "last_apply": st.get("last_apply") or {},
        "updated_at": st.get("updated_at") or "",
    }


def get_brief() -> dict[str, Any]:
    with _locked():
        st = _read_state_unlocked()
    cfg = st.get("config") or dict(_DEFAULT_CONFIG)
    return {
        "enabled": bool(cfg.get("enabled")),
        "book_fan_max_pct": int(cfg.get("book_fan_max_pct", 38)),
        "mini_fan_start_temp_c": float(cfg.get("mini_fan_start_temp_c", 86.0)),
        "max_ai_concurrency": int(cfg.get("max_ai_concurrency", 3)),
        "max_agent_workers": int(cfg.get("max_agent_workers", 2)),
        "max_quant_workers": int(cfg.get("max_quant_workers", 1)),
        "max_media_workers": int(cfg.get("max_media_workers", 1)),
        "control_book": bool(cfg.get("control_book", True)),
        "control_mini": bool(cfg.get("control_mini", True)),
    }


def update_and_apply(patch: dict[str, Any]) -> dict[str, Any]:
    with _THREAD_LOCK:
        with _locked():
            st = _read_state_unlocked()
            cfg = dict(st.get("config") or _DEFAULT_CONFIG)
            prev_enabled = bool(cfg.get("enabled"))

            for bkey in ("enabled", "control_book", "control_mini", "schedule_enabled"):
                if bkey in patch:
                    cfg[bkey] = bool(patch[bkey])
            if "book_fan_max_pct" in patch:
                cfg["book_fan_max_pct"] = _clamp_int(patch["book_fan_max_pct"], 15, 70, cfg["book_fan_max_pct"])
            if "book_fan_start_temp_c" in patch:
                cfg["book_fan_start_temp_c"] = _clamp_float(patch["book_fan_start_temp_c"], 68.0, 92.0, cfg["book_fan_start_temp_c"])
            if "mini_fan_start_temp_c" in patch:
                cfg["mini_fan_start_temp_c"] = _clamp_float(patch["mini_fan_start_temp_c"], 74.0, 94.0, cfg["mini_fan_start_temp_c"])
            if "thermal_safety_temp_c" in patch:
                cfg["thermal_safety_temp_c"] = _clamp_float(patch["thermal_safety_temp_c"], 88.0, 98.0, cfg["thermal_safety_temp_c"])
            if "max_ai_concurrency" in patch:
                cfg["max_ai_concurrency"] = _clamp_int(patch["max_ai_concurrency"], 1, 16, cfg["max_ai_concurrency"])
            if "max_agent_workers" in patch:
                cfg["max_agent_workers"] = _clamp_int(patch["max_agent_workers"], 1, 8, cfg["max_agent_workers"])
            if "max_quant_workers" in patch:
                cfg["max_quant_workers"] = _clamp_int(patch["max_quant_workers"], 1, 8, cfg["max_quant_workers"])
            if "max_media_workers" in patch:
                cfg["max_media_workers"] = _clamp_int(patch["max_media_workers"], 1, 6, cfg["max_media_workers"])
            if "schedule_start" in patch and isinstance(patch["schedule_start"], str):
                cfg["schedule_start"] = patch["schedule_start"][:5]
            if "schedule_end" in patch and isinstance(patch["schedule_end"], str):
                cfg["schedule_end"] = patch["schedule_end"][:5]

            new_enabled = bool(cfg["enabled"])
            if new_enabled and not prev_enabled:
                st["saved_book_policy"] = book_fan.load_policy()
            st["config"] = cfg
            _write_state_unlocked(st)
            saved_policy = st.get("saved_book_policy")

        apply_report: dict[str, Any] = {"at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}
        should_apply = ("enabled" in patch) or new_enabled
        if should_apply:
            if cfg.get("control_book"):
                apply_report["book"] = _apply_book_quiet(cfg, new_enabled, saved_policy)
            else:
                apply_report["book"] = {"ok": True, "skipped": True, "message": "未勾选 MacBook"}
            if cfg.get("control_mini"):
                apply_report["mini"] = _apply_mini_quiet(cfg, new_enabled)
            else:
                apply_report["mini"] = {"ok": True, "skipped": True, "message": "未勾选 Mac mini"}

        with _locked():
            st2 = _read_state_unlocked()
            st2["last_apply"] = apply_report
            if not new_enabled:
                st2["saved_book_policy"] = None
            _write_state_unlocked(st2)

        return {"ok": True, "enabled": new_enabled, "config": cfg, "apply": apply_report}
