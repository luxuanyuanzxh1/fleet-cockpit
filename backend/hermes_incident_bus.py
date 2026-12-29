#!/usr/bin/env python3
"""Event-driven (message-triggered, non-cron) Hermes Incident Auto-Repair Bus.

Classifies runtime incidents into 3 safety tiers and dispatches immediately
to Hermes via alert_dispatcher (`book.sock` -> mini-hermes / book-hermes)
with fingerprint cooldown & hourly circuit-breaker protection:

- L1 `api_failure`: API timeout/5xx/probe down/stale lock -> immediate safe auto-heal.
- L2 `data_mutation`: Data write/schema mismatch -> backup + patch/dry-run diff only, wait approval.
- L3 `permission_auth`: macOS TCC / Keychain / Cookie / OAuth expired -> never touch secrets, push direct fix link.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import pathlib
import queue
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any

import alert_dispatcher
import interflow_bus

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "state"
STATE_FILE = STATE_DIR / "hermes_incident_bus.json"
LOCK_FILE = STATE_DIR / "hermes_incident_bus.lock"

IGNORED_SUBSTRINGS = (
    "499",
    "client closed",
    "broken pipe",
    "connection reset by peer",
    "cancelled",
)

PERMISSION_KEYWORDS = (
    "permission denied",
    "operation not permitted",
    "eacces",
    "eperm",
    "tcc",
    "full disk access",
    "keychain",
    "unauthorized",
    "forbidden",
    "invalid_grant",
    "cookie",
    "token expired",
    "supplier_auth_failed",
    "401",
    "403",
    "无权限",
    "未授权",
    "过期",
)

DATA_MUTATION_KEYWORDS = (
    "schema",
    "sqlite",
    "duckdb",
    "database",
    "integrity",
    "corrupt",
    "jsondecodeerror",
    "migration",
    "write failed",
    "数据修改",
    "字段缺失",
    "入库失败",
    "写库失败",
)

_DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": True,
    "cooldown_minutes": 15,
    "max_dispatches_per_hour": 6,
    "auto_dispatch_l1": True,
    "auto_dispatch_l2": True,
    "auto_dispatch_l3": True,
    "default_book_peer": "book-hermes",
    "default_mini_peer": "mini-hermes",
}


@contextmanager
def _locked():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOCK_FILE, "a+", encoding="utf-8") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "config": dict(_DEFAULT_CONFIG),
        "fingerprints": {},
        "dispatch_timestamps": [],
        "incidents": [],
        "stats": {
            "total_received": 0,
            "total_dispatched": 0,
            "total_suppressed": 0,
            "last_incident_at": "",
        },
        "updated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def _read_state_unlocked() -> dict[str, Any]:
    if not STATE_FILE.exists():
        st = _default_state()
        _write_state_unlocked(st)
        return st
    try:
        raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _default_state()
        cfg = dict(_DEFAULT_CONFIG)
        cfg.update(raw.get("config") or {})
        raw["config"] = cfg
        raw.setdefault("fingerprints", {})
        raw.setdefault("dispatch_timestamps", [])
        raw.setdefault("incidents", [])
        raw.setdefault("stats", _default_state()["stats"])
        return raw
    except Exception:
        return _default_state()


def _write_state_unlocked(data: dict[str, Any]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def classify_incident(kind: str, error: str, endpoint: str = "") -> tuple[str, str]:
    """Classify incident into (tier, normalized_kind): L1/L2/L3."""
    k = (kind or "").strip().lower()
    blob = f"{k} {error} {endpoint}".lower()
    if k in ("permission_auth", "permission", "auth", "l3") or any(w in blob for w in PERMISSION_KEYWORDS):
        return "L3", "permission_auth"
    if k in ("data_mutation", "data", "schema", "l2") or any(w in blob for w in DATA_MUTATION_KEYWORDS):
        return "L2", "data_mutation"
    return "L1", "api_failure"


def compute_fingerprint(kind: str, endpoint: str, host: str, error: str) -> str:
    norm_err = " ".join(str(error or "").strip().lower().split())[:120]
    raw = f"{kind}|{endpoint}|{host}|{norm_err}"
    return hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()[:12]


def _build_tiered_prompt(incident: dict[str, Any]) -> tuple[str, str]:
    tier = incident["tier"]
    title_prefix = {
        "L1": "[L1 接口失效自动抢修]",
        "L2": "[L2 数据修改安全预案]",
        "L3": "[L3 权限/鉴权失效指引]",
    }.get(tier, "[事件抢修]")
    title = f"{title_prefix} {incident['summary'][:90]}"
    policy_instruction = {
        "L1": (
            "执行级别 L1（安全无害自愈）：请立即核查接口/服务根因，执行安全修复"
            "（切换健康路由、重启异常探针/服务、清理陈旧锁文件），完成后实测复核，用 3 行中文汇报。"
        ),
        "L2": (
            "执行级别 L2（数据/结构变更保护）：严禁直接修改正式数据库或生产数据！"
            "请先确认/创建新鲜备份，分析数据结构或写库失败根因，生成补丁与 Dry-Run 差异，"
            "推送到飞书/中控台等待用户一键确认后再落盘。"
        ),
        "L3": (
            "执行级别 L3（权限/凭据红线）：严禁读取、打印或修改任何密码/Cookie/Token/Keychain！"
            "请精准定位缺失的系统权限或过期的登录态，生成一步直达的授权或登录入口指引（联动 login_hub）推送给用户。"
        ),
    }[tier]
    detail = (
        f"触发源：{incident['source']} | 路径：{incident['endpoint'] or '—'} | "
        f"主机：{incident['host']} | 指纹：{incident['fingerprint']}\n"
        f"报错详情：{incident['error']}\n"
        f"{policy_instruction}"
    )
    return title, detail


class HermesIncidentBus:
    def __init__(self) -> None:
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=128)
        self._thread: threading.Thread | None = None
        self._started = False
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            self._thread = threading.Thread(target=self._worker, name="hermes-incident-bus", daemon=True)
            self._thread.start()

    def _worker(self) -> None:
        while True:
            item = self._queue.get()
            try:
                self._process_incident(item)
            except Exception:
                pass
            finally:
                self._queue.task_done()

    def report_incident(
        self,
        *,
        source: str,
        error: str,
        endpoint: str = "",
        host: str = "book",
        kind: str = "",
        summary: str = "",
        dry_run: bool = False,
        sync: bool = False,
    ) -> dict[str, Any]:
        err_text = str(error or "").strip()[:300]
        if not err_text:
            return {"ok": False, "ignored": True, "reason": "empty_error"}
        low = err_text.lower()
        if any(ign in low for ign in IGNORED_SUBSTRINGS):
            return {"ok": True, "ignored": True, "reason": "noise_filtered"}

        tier, norm_kind = classify_incident(kind, err_text, endpoint)
        fp = compute_fingerprint(norm_kind, endpoint, host, err_text)
        incident = {
            "id": f"inc-{uuid.uuid4().hex[:8]}",
            "ts": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "epoch": time.time(),
            "source": str(source or "cockpit")[:60],
            "endpoint": str(endpoint or "")[:140],
            "host": "mini" if str(host or "").lower() == "mini" else "book",
            "tier": tier,
            "kind": norm_kind,
            "fingerprint": fp,
            "summary": (str(summary or "").strip() or f"{endpoint or source}: {err_text[:60]}")[:120],
            "error": err_text,
            "dry_run": bool(dry_run),
            "status": "queued",
            "dispatch": None,
        }
        if sync:
            return self._process_incident(incident)
        self.start()
        try:
            self._queue.put_nowait(incident)
            return {"ok": True, "queued": True, "incident_id": incident["id"], "tier": tier, "fingerprint": fp}
        except queue.Full:
            return {"ok": False, "queued": False, "reason": "queue_full"}

    def _process_incident(self, incident: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        should_dispatch = False
        suppress_reason = ""
        target_peer = "mini-hermes"

        with _locked():
            st = _read_state_unlocked()
            cfg = st["config"]
            stats = st["stats"]
            stats["total_received"] = int(stats.get("total_received") or 0) + 1
            stats["last_incident_at"] = incident["ts"]

            tier_key = {"L1": "auto_dispatch_l1", "L2": "auto_dispatch_l2", "L3": "auto_dispatch_l3"}[incident["tier"]]
            cooldown_sec = max(60, int(cfg.get("cooldown_minutes") or 15) * 60)
            max_per_hour = max(1, int(cfg.get("max_dispatches_per_hour") or 6))

            # Prune hourly timestamps
            recent_ts = [t for t in (st.get("dispatch_timestamps") or []) if now - float(t) < 3600]
            st["dispatch_timestamps"] = recent_ts

            last_fp_ts = float((st.get("fingerprints") or {}).get(incident["fingerprint"]) or 0)
            if not cfg.get("enabled"):
                suppress_reason = "bus_disabled"
            elif not cfg.get(tier_key, True):
                suppress_reason = f"{incident['tier']}_disabled"
            elif not incident["dry_run"] and (now - last_fp_ts) < cooldown_sec:
                suppress_reason = f"cooldown_{int((cooldown_sec - (now - last_fp_ts)) // 60) + 1}m"
            elif not incident["dry_run"] and len(recent_ts) >= max_per_hour:
                suppress_reason = f"hourly_cap_{max_per_hour}"
            else:
                should_dispatch = True
                if not incident["dry_run"]:
                    st["fingerprints"][incident["fingerprint"]] = now
                    st["dispatch_timestamps"].append(now)

            target_peer = (
                cfg.get("default_mini_peer", "mini-hermes")
                if incident["host"] == "mini"
                else cfg.get("default_book_peer", "book-hermes")
            )
            if not should_dispatch:
                incident["status"] = f"suppressed:{suppress_reason}"
                stats["total_suppressed"] = int(stats.get("total_suppressed") or 0) + 1
                st["incidents"] = ([incident] + list(st.get("incidents") or []))[:50]
                _write_state_unlocked(st)
                return {"ok": True, "dispatched": False, "reason": suppress_reason, "incident": incident}

            _write_state_unlocked(st)

        title, detail = _build_tiered_prompt(incident)
        if incident["dry_run"]:
            dispatch_res = {
                "ok": True,
                "dry_run": True,
                "peer": target_peer,
                "summary": f"[演练] 已分类为 {incident['tier']}({incident['kind']})，目标 {target_peer}",
            }
            incident["status"] = "dry_run_ok"
        else:
            dispatch_res = alert_dispatcher.dispatch_alert_to_agent(
                title=title,
                detail=detail,
                category=f"Hermes-{incident['tier']}",
                host=incident["host"],
                target_peer=target_peer,
                target_tab="agents",
            )
            incident["status"] = "dispatched" if dispatch_res.get("ok") else "dispatch_failed"
            try:
                interflow_bus.record_feedback(
                    kind="alert",
                    from_node="incident-bus",
                    to_node="sw-hermes",
                    action="self_heal",
                    message=f"{incident['tier']} 消息触发抢修：{incident['summary']}",
                    status="ok" if dispatch_res.get("ok") else "warn",
                    result_summary=str(dispatch_res.get("summary") or dispatch_res.get("peer") or ""),
                )
            except Exception:
                pass

        incident["dispatch"] = dispatch_res
        with _locked():
            st = _read_state_unlocked()
            if not incident["dry_run"] and dispatch_res.get("ok"):
                st["stats"]["total_dispatched"] = int(st["stats"].get("total_dispatched") or 0) + 1
            st["incidents"] = ([incident] + list(st.get("incidents") or []))[:50]
            _write_state_unlocked(st)
        return {"ok": True, "dispatched": not incident["dry_run"] and bool(dispatch_res.get("ok")), "incident": incident}

    def get_status(self) -> dict[str, Any]:
        now = time.time()
        with _locked():
            st = _read_state_unlocked()
        recent_ts = [t for t in (st.get("dispatch_timestamps") or []) if now - float(t) < 3600]
        cfg = st.get("config") or dict(_DEFAULT_CONFIG)
        return {
            "ok": True,
            "enabled": bool(cfg.get("enabled")),
            "config": cfg,
            "dispatches_last_hour": len(recent_ts),
            "hourly_remaining": max(0, int(cfg.get("max_dispatches_per_hour") or 6) - len(recent_ts)),
            "stats": st.get("stats") or {},
            "incidents": (st.get("incidents") or [])[:25],
            "updated_at": st.get("updated_at") or "",
        }

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        with _locked():
            st = _read_state_unlocked()
            cfg = dict(st.get("config") or _DEFAULT_CONFIG)
            for bkey in ("enabled", "auto_dispatch_l1", "auto_dispatch_l2", "auto_dispatch_l3"):
                if bkey in patch:
                    cfg[bkey] = bool(patch[bkey])
            if "cooldown_minutes" in patch:
                try:
                    cfg["cooldown_minutes"] = max(1, min(120, int(patch["cooldown_minutes"])))
                except (TypeError, ValueError):
                    pass
            if "max_dispatches_per_hour" in patch:
                try:
                    cfg["max_dispatches_per_hour"] = max(1, min(30, int(patch["max_dispatches_per_hour"])))
                except (TypeError, ValueError):
                    pass
            st["config"] = cfg
            _write_state_unlocked(st)
        return {"ok": True, "status": self.get_status()}

    def clear_history(self) -> dict[str, Any]:
        with _locked():
            st = _read_state_unlocked()
            st["incidents"] = []
            st["fingerprints"] = {}
            _write_state_unlocked(st)
        return {"ok": True, "status": self.get_status()}


BUS = HermesIncidentBus()
