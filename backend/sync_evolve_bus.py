#!/usr/bin/env python3
"""Real-Time Event + Tiered Scheduled Update & Self-Evolution Bus for Fleet Cockpit."""

from __future__ import annotations

import magpie_control
from skill_inventory import SOURCE_PATHS, installed_skill_fingerprint

import datetime as dt
import json
import pathlib
import subprocess
import threading
import time
from collections import deque
from typing import Any, Callable

HOME = pathlib.Path.home()
STATE_DIR = HOME / "Library/Application Support/DualMacAgents"
POLICY_FILE = STATE_DIR / "sync_bus_policy.json"
EVOLVE_SYNC_SCRIPT = HOME / "Desktop/Workspace/projects/project-0062-个人AI任务中心/integrations/agent-evolve/agent_evolve_sync.py"

WATCH_TARGETS: list[dict[str, Any]] = [
    {
        "id": "magpie_usage",
        "label": "Magpie 请求回执",
        "path": magpie_control.USAGE_FILE,
        "cache_prefix": "usage_event",
        "affected_tabs": ["gw-providers", "gw-usage", "gw-logs", "agents"],
        "auto_evolve_sync": False,
    },
    {
        "id": "magpie_providers",
        "label": "Magpie 供应商配置",
        "path": magpie_control.PROVIDERS_FILE,
        "cache_prefix": "",
        "affected_tabs": ["gw-providers", "gw-usage", "overview"],
        "auto_evolve_sync": False,
    },
    {
        "id": "magpie_settings",
        "label": "Magpie 网关设置",
        "path": magpie_control.SETTINGS_FILE,
        "cache_prefix": "",
        "affected_tabs": ["gw-providers", "fleet", "overview"],
        "auto_evolve_sync": False,
    },
    {
        "id": "port_registry",
        "label": "双机端口台账",
        "path": HOME / "Desktop/Workspace/config/port-registry.json",
        "cache_prefix": "",
        "affected_tabs": ["projects", "overview"],
        "auto_evolve_sync": False,
    },
    {
        "id": "sleepless_prefs",
        "label": "防休眠策略与历史",
        "path": STATE_DIR / "sleepless_prefs.json",
        "cache_prefix": "",
        "affected_tabs": ["fleet", "overview"],
        "auto_evolve_sync": False,
    },
    {
        "id": "evolution_policy",
        "label": "审批敏感度与进化策略",
        "path": STATE_DIR / "evolution_policy.json",
        "cache_prefix": "agents",
        "affected_tabs": ["agents", "overview"],
        "auto_evolve_sync": True,
    },
    {
        "id": "workflow_lessons",
        "label": "跨智能体自进化档案",
        "path": HOME / "Documents/软件资料/Obsidian/03-关联资料与工具/ExampleVault/知识库管理/AI自进化档案/WORKFLOW_LESSONS.md",
        "cache_prefix": "agents",
        "affected_tabs": ["agents"],
        "auto_evolve_sync": True,
    },
]

WATCH_TARGETS.extend({"id": f"skill_root_{source}_{index}", "label": "本机技能目录",
                      "path": HOME / folder, "cache_prefix": "library_event",
                      "affected_tabs": ["gw-skills"], "auto_evolve_sync": False}
                     for source, folders in SOURCE_PATHS.items() for index, folder in enumerate(folders))
WATCH_TARGETS.extend({"id": f"mcp_config_{name}", "label": "客户端工具配置",
                      "path": HOME / path, "cache_prefix": "library_event",
                      "affected_tabs": ["gw-mcp"], "auto_evolve_sync": False}
                     for name, path in (("codex", ".codex/config.toml"), ("claude", ".claude.json"),
                                        ("claude_settings", ".claude/settings.json"), ("gemini", ".gemini/settings.json")))


def _port_state(value: Any) -> tuple[Any, ...]:
    """Keep project port fingerprints hashable across legacy collector shapes."""
    if isinstance(value, bool) or value is None:
        return ()
    if isinstance(value, int):
        return (value,)
    if isinstance(value, str):
        return tuple(part.strip() for part in value.split(",") if part.strip())
    if isinstance(value, (list, tuple)):
        return tuple(value)
    if isinstance(value, set):
        return tuple(sorted(str(item) for item in value))
    if isinstance(value, dict):
        return tuple(sorted(str(key) for key in value))
    return ()


DEFAULT_TIERS: list[dict[str, Any]] = [
    {
        "id": "hw_net",
        "name": "硬件负载、实时网速与防休眠",
        "mode": "realtime",
        "interval_sec": 2,
        "desc": "每 2 秒 SSE 实时推送，改动防休眠或网络状态秒级生效",
        "tabs": ["overview", "fleet"],
    },
    {
        "id": "gateway_cfg",
        "name": "模型网关切源、增删改与 MCP/技能",
        "mode": "realtime",
        "interval_sec": 0,
        "desc": "变更即刻触发：你在总控台或本地一改配置，立刻广播刷新双端",
        "tabs": ["gateway", "overview"],
    },
    {
        "id": "stock_realtime",
        "name": "A股实时行情与 StockDB 对账",
        "mode": "scheduled",
        "interval_sec": 30,
        "desc": "每 30 秒定时拉取 5,558 只行情最新状态，盘后自动对账",
        "tabs": ["quant", "overview"],
    },
    {
        "id": "automations_watch",
        "name": "自动化中心（定时与消息任务状态）",
        "mode": "scheduled",
        "interval_sec": 60,
        "desc": "每 60 秒定时同步 Hermes 14 条计划、WeFlow 与异常提醒",
        "tabs": ["automations", "overview"],
    },
    {
        "id": "projects_usage",
        "name": "项目清单、端口体检与双机费用汇总",
        "mode": "scheduled",
        "interval_sec": 45,
        "desc": "每 45 秒检查项目清单和端口体检，只有状态变化才刷新页面",
        "tabs": ["projects", "overview"],
    },
    {
        "id": "self_evolve_sync",
        "name": "跨智能体自进化档案与双机同步",
        "mode": "hybrid",
        "interval_sec": 1800,
        "desc": "改了规则/偏好后 15 秒防抖自动同步双机，同时每 30 分钟定时兜底校准",
        "tabs": ["agents"],
    },
    {
        "id": "benchmark_refresh",
        "name": "权威模型榜单、能力上限体检与10大厂商追榜",
        "mode": "scheduled",
        "interval_sec": 86400,
        "desc": "每日 06:30 自动拉取 Artificial Analysis 与工作榜单，检测触顶题集并推荐前沿替补",
        "tabs": ["gw-benchmarks"],
    },
    {
        "id": "upstream_watch",
        "name": "Magpie（喜鹊）上游更新追踪",
        "mode": "scheduled",
        "interval_sec": 86400,
        "desc": "每日 07:00 自动核查 GitHub 新版本与提交，生成待审批功能集成提案",
        "tabs": ["gw-benchmarks", "gw-providers"],
    },
]


class SyncEvolveBus:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._version = 1
        self._events: deque[dict[str, Any]] = deque(maxlen=60)
        self._mtimes: dict[str, tuple[int, ...]] = {}
        self._tiers: list[dict[str, Any]] = self._load_tiers()
        self._last_tier_run: dict[str, float] = {t["id"]: time.time() for t in self._tiers}
        self._invalidate_cb: Callable[[str], None] | None = None
        self._pending_evolve_sync_at: float | None = None
        self._evolve_running = False
        self._evolve_rerun = False
        self._started = False
        self._magpie_active_state: tuple[Any, ...] | None = None
        self._hermes_request_state: tuple[Any, ...] | None = None
        self._skill_state: tuple | None = None
        self._project_port_state: tuple | None = None

    def _load_tiers(self) -> list[dict[str, Any]]:
        tiers = [dict(t) for t in DEFAULT_TIERS]
        try:
            if POLICY_FILE.is_file():
                saved = json.loads(POLICY_FILE.read_text(encoding="utf-8"))
                if isinstance(saved, dict) and isinstance(saved.get("tiers"), dict):
                    for t in tiers:
                        ov = saved["tiers"].get(t["id"])
                        if isinstance(ov, dict):
                            if ov.get("mode") in ("realtime", "scheduled", "hybrid"):
                                t["mode"] = ov["mode"]
                            if isinstance(ov.get("interval_sec"), (int, float)):
                                t["interval_sec"] = max(0, min(86400, int(ov["interval_sec"])))
        except Exception:
            pass
        return tiers

    def _save_tiers(self) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "tiers": {t["id"]: {"mode": t["mode"], "interval_sec": t["interval_sec"]} for t in self._tiers},
        }
        tmp = POLICY_FILE.with_suffix(".json.tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(POLICY_FILE)
        finally:
            tmp.unlink(missing_ok=True)

    def start(self, invalidate_cb: Callable[[str], None] | None = None) -> None:
        with self._lock:
            if invalidate_cb is not None:
                self._invalidate_cb = invalidate_cb
            if self._started:
                return
            self._started = True
            for tgt in WATCH_TARGETS:
                self._mtimes[tgt["id"]] = self._stat_file(self._target_path(tgt))
        threading.Thread(target=self._loop, daemon=True, name="sync-evolve-bus").start()
        threading.Thread(target=self._watch_magpie_active, daemon=True, name="magpie-active-watch").start()
        threading.Thread(target=self._watch_hermes_requests, daemon=True, name="hermes-request-watch").start()
        threading.Thread(target=self._watch_skills, daemon=True, name="skill-inventory-watch").start()

    def _check_projects_and_ports(self) -> None:
        try:
            import collectors
            audit = collectors.collect_port_audit()
            projects = collectors.collect_projects_index()
        except Exception:
            audit, projects = {"ok": False}, None
        if not isinstance(audit, dict):
            audit = {"ok": False}
        rows = tuple(
            (item.get("name"), _port_state(item.get("running_ports")))
            for item in projects if isinstance(item, dict)
        ) if isinstance(projects, list) else None
        fingerprint = (
            audit.get("ok"), audit.get("complete"), tuple(audit.get("unavailable_hosts") or ()),
            audit.get("static_duplicates"), audit.get("unregistered"), audit.get("wildcard_exposed"),
            audit.get("tunnels_failed"), rows,
        )
        with self._lock:
            previous, self._project_port_state = self._project_port_state, fingerprint
        if previous is None or previous == fingerprint:
            return
        callback = self._invalidate_cb
        if callback is not None:
            for prefix in ("port_audit", "ports", "projects"):
                try:
                    callback(prefix)
                except Exception:
                    pass
        self.emit_change(
            "watch:projects_ports", "项目或端口状态已变化",
            affected_tabs=["projects", "overview"], cache_prefix="projects_ports",
        )

    def observe_skills(self, fingerprint: tuple) -> None:
        with self._lock:
            previous, self._skill_state = self._skill_state, fingerprint
        if previous is not None and previous != fingerprint:
            magpie_control.invalidate_cache("installed_skills")
            self.emit_change("watch:skill_inventory", "本机技能清单已更新", affected_tabs=["gw-skills"], cache_prefix="library_event")

    def _watch_skills(self) -> None:
        while True:
            try:
                self.observe_skills(installed_skill_fingerprint(HOME))
            except OSError:
                pass
            time.sleep(30)

    @staticmethod
    def _target_path(target: dict[str, Any]) -> pathlib.Path:
        return target["path"]

    def observe_magpie_active(self, grouped: dict[tuple[str, str], list[dict]], source: str) -> None:
        rows = tuple(sorted(
            (agent, session, *(str(item.get(key) or "") for key in ("request", "phase", "gateway_model", "provider", "provider_ref", "at")))
            for (agent, session), requests in grouped.items() for item in requests
        ))
        fingerprint = (source, rows)
        with self._lock:
            previous = self._magpie_active_state
            self._magpie_active_state = fingerprint
        if previous is not None and previous != fingerprint:
            self.emit_change("watch:magpie_active", "Magpie 请求状态已更新",
                             affected_tabs=["overview", "gw-providers", "agents"], cache_prefix="usage_event")

    def _watch_magpie_active(self) -> None:
        from live_request_events import read_lifecycle
        while True:
            try:
                grouped, source = read_lifecycle(HOME, dt.datetime.now().astimezone())
                self.observe_magpie_active(grouped, source)
            except Exception:
                self.observe_magpie_active({}, "unreadable")
            time.sleep(2.0)

    def observe_hermes_requests(self, grouped: dict, source: str) -> None:
        fingerprint = (source, tuple(sorted((session, row.get("request"), row.get("status"), row.get("at"))
                                            for (_, session), rows in grouped.items() for row in rows)))
        with self._lock:
            previous, self._hermes_request_state = self._hermes_request_state, fingerprint
        if previous is not None and previous != fingerprint:
            self.emit_change("watch:hermes_request", "Hermes 请求状态已更新",
                             affected_tabs=["overview", "gw-providers", "agents"], cache_prefix="usage_event")

    def _watch_hermes_requests(self) -> None:
        from hermes_request_events import read_lifecycle
        while True:
            try:
                grouped, source = read_lifecycle(HOME, dt.datetime.now().astimezone())
                self.observe_hermes_requests(grouped, source)
            except Exception:
                self.observe_hermes_requests({}, "unreadable")
            time.sleep(2)

    @staticmethod
    def _stat_file(p: pathlib.Path) -> tuple[int, ...]:
        try:
            st = p.stat()
        except OSError:
            return (0, 0)
        stamp = (st.st_mtime_ns, st.st_size)
        if p.suffix == ".db":
            # Committed provider changes can live only in the WAL until a checkpoint.
            try:
                wal = p.with_name(p.name + "-wal").stat()
                return (*stamp, wal.st_mtime_ns, wal.st_size)
            except OSError:
                pass
        return stamp

    def emit_change(
        self,
        source: str,
        summary: str,
        *,
        affected_tabs: list[str] | None = None,
        cache_prefix: str = "",
        trigger_evolve_sync: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            self._version += 1
            evt = {
                "version": self._version,
                "ts": dt.datetime.now().isoformat(timespec="seconds"),
                "source": source,
                "summary": summary,
                "affected_tabs": affected_tabs or ["overview"],
                "kind": "realtime_change",
            }
            self._events.appendleft(evt)
            if trigger_evolve_sync:
                self._pending_evolve_sync_at = time.time() + 15.0
            cb = self._invalidate_cb
        if cb is not None:
            try:
                cb(cache_prefix)
            except Exception:
                pass
        return evt

    def update_tier(self, tier_id: str, mode: str | None = None, interval_sec: int | None = None) -> dict[str, Any]:
        with self._lock:
            target = next((t for t in self._tiers if t["id"] == tier_id), None)
            if not target:
                return {"ok": False, "reason": "tier_not_found"}
            if mode is not None and mode not in ("realtime", "scheduled", "hybrid"):
                return {"ok": False, "reason": "invalid_mode"}
            if interval_sec is not None:
                try:
                    interval_sec = max(0, min(86400, int(interval_sec)))
                except (TypeError, ValueError, OverflowError):
                    return {"ok": False, "reason": "invalid_interval"}
            before = dict(target)
            if mode is not None:
                target["mode"] = mode
            if interval_sec is not None:
                target["interval_sec"] = interval_sec
            try:
                self._save_tiers()
            except OSError:
                target.update(before)
                return {"ok": False, "reason": "policy_write_failed"}
        self.emit_change("sync_policy", f"已调整「{target['name']}」刷新策略", affected_tabs=["agents"])
        return {"ok": True, "status": self.status()}

    def trigger_now(self, tier_id: str = "all") -> dict[str, Any]:
        with self._lock:
            now = time.time()
            if tier_id == "all":
                for t in self._tiers:
                    self._last_tier_run[t["id"]] = now
            elif tier_id in self._last_tier_run:
                self._last_tier_run[tier_id] = now
            else:
                return {"ok": False, "reason": "tier_not_found"}
        self.emit_change(
            "manual_sync",
            "手动触发全系统增量同步与缓存刷新" if tier_id == "all" else f"手动触发定时模块刷新 ({tier_id})",
            affected_tabs=["overview", "fleet", "gateway", "quant", "automations", "agents", "projects"],
            cache_prefix="",
        )
        if tier_id in ("all", "self_evolve_sync") and not self._run_evolve_sync_bg():
            return {"ok": False, "reason": "sync_not_started", "status": self.status()}
        return {"ok": True, "status": self.status()}

    def _run_evolve_sync_bg(self) -> bool:
        if not EVOLVE_SYNC_SCRIPT.is_file():
            self.emit_change("evolve_sync_failed", "自进化同步失败：同步脚本缺失", affected_tabs=["agents"])
            return False

        with self._lock:
            if self._evolve_running:
                self._evolve_rerun = True
                return True
            self._evolve_running = True

        def run_once() -> None:
            try:
                proc = subprocess.run(
                    ["/Library/Frameworks/Python.framework/Versions/3.13/bin/python3", str(EVOLVE_SYNC_SCRIPT), "sync"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=25,
                )
                if proc.returncode == 0:
                    self.emit_change("evolve_sync", "已完成双机自进化档案自动联动同步", affected_tabs=["agents"])
                    return
                failure = f"退出码 {proc.returncode}"
            except subprocess.TimeoutExpired:
                failure = "执行超时"
            except (OSError, ValueError) as exc:
                failure = type(exc).__name__
            self.emit_change("evolve_sync_failed", f"自进化同步失败：{failure}", affected_tabs=["agents"])

        def worker() -> None:
            while True:
                run_once()
                with self._lock:
                    if not self._evolve_rerun:
                        self._evolve_running = False
                        return
                    self._evolve_rerun = False

        try:
            threading.Thread(target=worker, daemon=True).start()
        except RuntimeError:
            with self._lock:
                self._evolve_running = False
                self._evolve_rerun = False
            self.emit_change("evolve_sync_failed", "自进化同步失败：无法启动后台任务", affected_tabs=["agents"])
            return False
        return True

    @staticmethod
    def _scheduled_interval(tier: dict[str, Any]) -> int:
        return max(15, int(tier.get("interval_sec") or 60))

    def _loop(self) -> None:
        while True:
            time.sleep(3.0)
            now = time.time()
            for tgt in WATCH_TARGETS:
                cur = self._stat_file(self._target_path(tgt))
                prev = self._mtimes.get(tgt["id"], (0.0, 0))
                if cur != prev:
                    self._mtimes[tgt["id"]] = cur
                    if tgt["id"] == "magpie_usage":
                        magpie_control.invalidate_cache("usage")
                    elif tgt["id"].startswith("magpie_"):
                        magpie_control.invalidate_cache()
                    elif tgt["id"].startswith("skill_root_"):
                        magpie_control.invalidate_cache("installed_skills")
                    elif tgt["id"].startswith("mcp_config_"):
                        magpie_control.invalidate_cache("library")
                    self.emit_change(
                        f"watch:{tgt['id']}",
                        f"检测到「{tgt['label']}」变更，已实时联动刷新",
                        affected_tabs=tgt["affected_tabs"],
                        cache_prefix=tgt["cache_prefix"],
                        trigger_evolve_sync=bool(tgt.get("auto_evolve_sync")),
                    )

            do_sync = False
            with self._lock:
                if self._pending_evolve_sync_at is not None and now >= self._pending_evolve_sync_at:
                    self._pending_evolve_sync_at = None
                    do_sync = True
            if do_sync:
                self._run_evolve_sync_bg()

            with self._lock:
                tiers_copy = [dict(t) for t in self._tiers]
            for t in tiers_copy:
                if t["mode"] == "realtime":
                    continue
                interval = self._scheduled_interval(t)
                last = self._last_tier_run.get(t["id"], 0.0)
                if now - last >= interval:
                    with self._lock:
                        self._last_tier_run[t["id"]] = now
                    if t["id"] == "self_evolve_sync":
                        self._run_evolve_sync_bg()
                    elif t["id"] == "projects_usage":
                        try:
                            self._check_projects_and_ports()
                        except Exception:
                            pass
                    else:
                        cb = self._invalidate_cb
                        if cb is not None:
                            try:
                                cb("overview_brief" if t["id"] in ("stock_realtime", "automations_watch") else "")
                            except Exception:
                                pass

    def latest_version(self) -> tuple[int, dict[str, Any] | None]:
        with self._lock:
            return self._version, (self._events[0] if self._events else None)

    def events_since(self, version: int) -> tuple[int, list[dict[str, Any]], bool]:
        with self._lock:
            events = [event for event in reversed(self._events) if event["version"] > version]
            gap = bool(events and events[0]["version"] > version + 1)
            return self._version, events, gap

    def status(self) -> dict[str, Any]:
        with self._lock:
            now = time.time()
            tiers_out = []
            for t in self._tiers:
                last = self._last_tier_run.get(t["id"], now)
                tiers_out.append(
                    {
                        **t,
                        "last_run_at": dt.datetime.fromtimestamp(last).isoformat(timespec="seconds"),
                        "next_in_sec": (
                            0
                            if t["mode"] == "realtime"
                            else max(0, int(round(self._scheduled_interval(t) - (now - last))))
                        ),
                    }
                )
            return {
                "ok": True,
                "version": self._version,
                "pending_evolve_sync": self._pending_evolve_sync_at is not None or self._evolve_rerun,
                "tiers": tiers_out,
                "recent_events": list(self._events)[:20],
            }


BUS = SyncEvolveBus()
