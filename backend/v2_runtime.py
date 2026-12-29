"""Batch 1 v2 runtime: sampling coordinator, lightweight read projections and reliable SSE broker."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import datetime as dt
import json
import math
import pathlib
import re
import threading
import time
from typing import Any, Callable
import uuid

import hardware_history

VALID_HOSTS = ("book", "mini")
VALID_SIGNAL_STATES = ("pending", "fresh", "stale", "unavailable")
_RECEIPT_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{12,}|AIza[0-9A-Za-z_-]{16,}|Bearer\s+[A-Za-z0-9._-]{10,})",
    re.IGNORECASE,
)
CLOCK_SKEW_THRESHOLD_SEC = 30.0
DETAIL_INTERVAL_SEC = 2.0
BACKGROUND_INTERVAL_SEC = 8.0
DEFAULT_FRESH_TTL_SEC = 20.0


def _now_iso(now_wall: float | None = None) -> str:
    if now_wall is None:
        return dt.datetime.now().astimezone().isoformat(timespec="seconds")
    return dt.datetime.fromtimestamp(now_wall).astimezone().isoformat(timespec="seconds")


def _parse_ts_epoch(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
        return parsed if math.isfinite(parsed) and parsed > 0 else None
    if isinstance(value, dt.datetime):
        return value.timestamp()
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            if raw.endswith("Z"):
                raw = raw[:-1] + "+00:00"
            parsed_dt = dt.datetime.fromisoformat(raw)
            if parsed_dt.tzinfo is None:
                return parsed_dt.timestamp()
            return parsed_dt.timestamp()
        except ValueError:
            return None
    return None


def _clean_number(value: Any, *, allow_negative: bool = False) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    if not allow_negative and num < 0.0:
        return None
    return num


def make_signal(
    value: Any,
    *,
    unit: str,
    source: str,
    sampled_at: str | None = None,
    fresh_until: str | None = None,
    state: str = "pending",
    clock_skew: bool = False,
    note: str | None = None,
) -> dict[str, Any]:
    resolved_state = state if state in VALID_SIGNAL_STATES else "unavailable"
    out: dict[str, Any] = {
        "value": value,
        "unit": unit,
        "source": source,
        "sampled_at": sampled_at,
        "fresh_until": fresh_until,
        "state": resolved_state,
    }
    if clock_skew:
        out["clock_skew"] = True
    if note:
        out["note"] = note
    return out


def _pending_device_metrics(source_prefix: str) -> dict[str, dict[str, Any]]:
    return {
        "cpu_pct": make_signal(None, unit="%", source=f"{source_prefix}:hardware", state="pending"),
        "memory_pct": make_signal(None, unit="%", source=f"{source_prefix}:hardware", state="pending"),
        "temperature_c": make_signal(None, unit="°C", source=f"{source_prefix}:sensor", state="pending"),
        "fan_rpm": make_signal(None, unit="RPM", source=f"{source_prefix}:sensor", state="pending"),
        "down_kbps": make_signal(None, unit="KiB/s", source=f"{source_prefix}:network", state="pending"),
        "up_kbps": make_signal(None, unit="KiB/s", source=f"{source_prefix}:network", state="pending"),
    }


@dataclass
class StreamEnvelope:
    event: str
    data: dict[str, Any]
    event_id: str | None = None
    cursor: int | None = None
    sample_seq: int | None = None

    def format_sse(self) -> bytes:
        lines: list[str] = []
        if self.event_id is not None:
            lines.append(f"id: {self.event_id}")
        lines.append(f"event: {self.event}")
        lines.append("data: " + json.dumps(self.data, ensure_ascii=False))
        return ("\n".join(lines) + "\n\n").encode("utf-8")


class _StreamSubscriber:
    """Per-client delivery buffer that coalesces telemetry and collapses reliable overflow to resync."""

    def __init__(self, max_reliable: int = 128, max_telemetry_keys: int = 8) -> None:
        self._cond = threading.Condition()
        self._reliable: deque[StreamEnvelope] = deque()
        self._max_reliable = max(4, int(max_reliable))
        self._max_telemetry_keys = max(len(VALID_HOSTS) + 1, int(max_telemetry_keys))
        self._latest_telemetry: dict[str, StreamEnvelope] = {}
        self._needs_resync_payload: dict[str, Any] | None = None
        self._closed = False

    def _telemetry_key_locked(self, env: StreamEnvelope) -> str:
        raw_host = env.data.get("host")
        key = raw_host.strip().lower() if isinstance(raw_host, str) and raw_host.strip() else "_default"
        if key in VALID_HOSTS or key in self._latest_telemetry:
            return key
        other_keys = sum(1 for existing_key in self._latest_telemetry if existing_key not in VALID_HOSTS)
        max_other = self._max_telemetry_keys - len(VALID_HOSTS) - 1
        if other_keys < max_other:
            return key
        return "_other"

    def push_reliable(self, env: StreamEnvelope, *, epoch: str, cursor: int) -> None:
        with self._cond:
            if self._closed:
                return
            if len(self._reliable) >= self._max_reliable:
                self._reliable.clear()
                self._needs_resync_payload = {
                    "epoch": epoch,
                    "cursor": cursor,
                    "reason": "slow_subscriber_overflow",
                }
            else:
                self._reliable.append(env)
            self._cond.notify_all()

    def push_telemetry(self, env: StreamEnvelope) -> None:
        with self._cond:
            if self._closed:
                return
            # Coalesce high-frequency telemetry per bounded device key so slow clients never lose another device.
            key = self._telemetry_key_locked(env)
            existing = self._latest_telemetry.get(key)
            if (
                existing is not None
                and existing.sample_seq is not None
                and env.sample_seq is not None
                and env.sample_seq < existing.sample_seq
            ):
                return
            self._latest_telemetry[key] = env
            self._cond.notify_all()

    def next_event(self, timeout: float = 15.0) -> StreamEnvelope | None:
        deadline = time.monotonic() + max(0.01, float(timeout))
        with self._cond:
            while not self._closed:
                if self._needs_resync_payload is not None:
                    payload = self._needs_resync_payload
                    self._needs_resync_payload = None
                    return StreamEnvelope(event="resync", data=payload)
                if self._reliable:
                    return self._reliable.popleft()
                if self._latest_telemetry:
                    next_key = min(
                        self._latest_telemetry,
                        key=lambda k: (
                            self._latest_telemetry[k].sample_seq
                            if self._latest_telemetry[k].sample_seq is not None
                            else -1,
                            k,
                        ),
                    )
                    return self._latest_telemetry.pop(next_key)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(timeout=remaining)
        return None

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()


class EventStreamBroker:
    """Process-scoped reliable event log + coalesced telemetry pub-sub broker."""

    def __init__(self, *, epoch: str | None = None, retention: int = 128) -> None:
        self.epoch = epoch or f"e-{int(time.time())}-{uuid.uuid4().hex[:6]}"
        self._retention = max(8, int(retention))
        self._lock = threading.Lock()
        self._cursor = 0
        self._sample_seq = 0
        self._history: deque[StreamEnvelope] = deque(maxlen=self._retention)
        self._subscribers: set[_StreamSubscriber] = set()

    def state(self) -> tuple[str, int, int]:
        with self._lock:
            return self.epoch, self._cursor, self._sample_seq

    def _parse_resume_token_locked(
        self,
        *,
        last_event_id: str | None = None,
        after: str | None = None,
        expected_epoch: str | None = None,
    ) -> tuple[bool, int, str | None]:
        raw = (last_event_id or "").strip() or (after or "").strip()
        req_epoch = (expected_epoch or "").strip() or None
        if not raw:
            if req_epoch and req_epoch != self.epoch:
                return True, self._cursor, "epoch_changed"
            return False, self._cursor, None

        token_epoch = req_epoch
        token_cursor = raw
        if ":" in raw:
            parts = raw.split(":", 1)
            token_epoch = parts[0].strip() or token_epoch
            token_cursor = parts[1].strip()

        cur = self._cursor
        if token_epoch is not None and token_epoch != self.epoch:
            return True, cur, "epoch_changed"
        if not (token_cursor.isascii() and token_cursor.isdecimal() and len(token_cursor) <= 18):
            return True, cur, "invalid_cursor"
        parsed_cursor = int(token_cursor)
        if parsed_cursor > cur:
            return True, cur, "cursor_ahead_of_server"
        if parsed_cursor == cur:
            return False, cur, None
        oldest = self._history[0].cursor if self._history else None
        if oldest is None or parsed_cursor < (oldest - 1):
            return True, cur, "cursor_evicted"
        return False, parsed_cursor, None

    def parse_resume_token(
        self,
        *,
        last_event_id: str | None = None,
        after: str | None = None,
        expected_epoch: str | None = None,
    ) -> tuple[bool, int, str | None]:
        """Resolve reconnect cursor. Last-Event-ID takes precedence over query `after`.

        Returns (needs_resync, resume_cursor, reason).
        """
        with self._lock:
            return self._parse_resume_token_locked(
                last_event_id=last_event_id,
                after=after,
                expected_epoch=expected_epoch,
            )

    def publish_reliable(self, event_type: str, payload: dict[str, Any]) -> StreamEnvelope:
        if event_type not in ("change", "action"):
            raise ValueError("reliable event_type must be 'change' or 'action'")
        with self._lock:
            self._cursor += 1
            cursor = self._cursor
            event_id = f"{self.epoch}:{cursor}"
            body = {
                "epoch": self.epoch,
                "cursor": cursor,
                "ts": _now_iso(),
                **payload,
            }
            env = StreamEnvelope(event=event_type, data=body, event_id=event_id, cursor=cursor)
            self._history.append(env)
            subscribers = list(self._subscribers)
        for sub in subscribers:
            sub.push_reliable(env, epoch=self.epoch, cursor=cursor)
        return env

    def publish_telemetry(self, payload: dict[str, Any]) -> StreamEnvelope:
        with self._lock:
            self._sample_seq += 1
            seq = self._sample_seq
            body = {
                "epoch": self.epoch,
                "sample_seq": seq,
                "ts": _now_iso(),
                **payload,
            }
            # Telemetry intentionally omits SSE `id:` so it NEVER overwrites Last-Event-ID reliable cursor.
            env = StreamEnvelope(event="telemetry", data=body, event_id=None, sample_seq=seq)
            subscribers = list(self._subscribers)
        for sub in subscribers:
            sub.push_telemetry(env)
        return env

    def subscribe(
        self,
        *,
        last_event_id: str | None = None,
        after: str | None = None,
        expected_epoch: str | None = None,
        initial_snapshot: dict[str, Any] | None = None,
        max_reliable: int = 128,
    ) -> tuple[_StreamSubscriber, list[StreamEnvelope]]:
        sub = _StreamSubscriber(max_reliable=max_reliable)
        initial: list[StreamEnvelope] = []
        with self._lock:
            needs_resync, resume_cursor, reason = self._parse_resume_token_locked(
                last_event_id=last_event_id,
                after=after,
                expected_epoch=expected_epoch,
            )
            self._subscribers.add(sub)
            if initial_snapshot is not None:
                initial.append(
                    StreamEnvelope(
                        event="snapshot",
                        data=initial_snapshot,
                        event_id=f"{self.epoch}:{self._cursor}",
                        cursor=self._cursor,
                    )
                )
            if needs_resync:
                initial.append(
                    StreamEnvelope(
                        event="resync",
                        data={
                            "epoch": self.epoch,
                            "cursor": self._cursor,
                            "reason": reason or "resync_required",
                        },
                    )
                )
            else:
                for item in self._history:
                    if item.cursor is not None and item.cursor > resume_cursor:
                        initial.append(item)
        return sub, initial

    def unsubscribe(self, sub: _StreamSubscriber) -> None:
        sub.close()
        with self._lock:
            self._subscribers.discard(sub)


@dataclass
class _SourceSpec:
    device: str
    name: str
    collector: Callable[[], dict[str, Any]]
    timeout_sec: float = 4.0
    fresh_ttl_sec: float = DEFAULT_FRESH_TTL_SEC
    base_backoff_sec: float = 2.0
    max_backoff_sec: float = 30.0
    in_flight: bool = False
    consecutive_failures: int = 0
    next_due_mono: float = 0.0
    last_success_at: str | None = None
    last_error: str | None = None
    last_error_at: str | None = None
    run_count: int = 0
    skipped_in_flight: int = 0

    def failure_delay(self) -> float:
        # Saturate before exponentiation even after weeks of consecutive failures.
        exponent = max(0, self.consecutive_failures - 1)
        if exponent >= math.log2(self.max_backoff_sec) - math.log2(self.base_backoff_sec):
            return self.max_backoff_sec
        return math.ldexp(self.base_backoff_sec, exponent)


class CockpitV2Runtime:
    """Coordinated dual-Mac background sampler, consistent projection store, and v2 stream hub."""

    def __init__(
        self,
        *,
        history_writer: hardware_history.HardwareHistoryWriter | None = None,
        epoch: str | None = None,
        stream_retention: int = 128,
        detail_interval_sec: float = DETAIL_INTERVAL_SEC,
        background_interval_sec: float = BACKGROUND_INTERVAL_SEC,
        clock_mono: Callable[[], float] = time.monotonic,
        clock_wall: Callable[[], float] = time.time,
    ) -> None:
        self.history_writer = history_writer if history_writer is not None else hardware_history.WRITER
        self.broker = EventStreamBroker(epoch=epoch, retention=stream_retention)
        self._detail_interval = max(0.05, float(detail_interval_sec))
        self._background_interval = max(self._detail_interval, float(background_interval_sec))
        self._mono = clock_mono
        self._wall = clock_wall

        self._lock = threading.RLock()
        self._detail_until_mono = 0.0
        self._active_windows = 0
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._loop_thread: threading.Thread | None = None
        self._sources: dict[tuple[str, str], _SourceSpec] = {}
        self._last_hw_source_ts: dict[tuple[str, str], float] = {}
        self._tasks_source_epoch: float | None = None
        self._gateway_req_source_epoch: float | None = None
        self._gateway_cost_source_epoch: float | None = None

        self._devices: dict[str, dict[str, Any]] = {
            "book": {
                "host": "book",
                "label": "MacBook Pro",
                "reachability": {
                    "device_online": True,
                    "probe_readable": None,
                    "ssh_available": None,
                    "links": {},
                },
                "metrics": _pending_device_metrics("book"),
                "metric_epochs": {},
                "process_count": None,
                "thermal_guard": {"temperature_confirmed": False, "thermal_policy": "conservative_hold"},
                "last_success_at": None,
                "source_status": {},
            },
            "mini": {
                "host": "mini",
                "label": "Mac mini",
                "reachability": {
                    "device_online": None,
                    "probe_readable": None,
                    "ssh_available": None,
                    "links": {
                        "thunderbolt": {"status": "unknown", "latency_ms": None, "detail": "待采集"},
                        "tailscale": {"status": "unknown", "latency_ms": None, "detail": "待采集"},
                    },
                },
                "metrics": _pending_device_metrics("mini"),
                "metric_epochs": {},
                "process_count": None,
                "thermal_guard": {"temperature_confirmed": False, "thermal_policy": "conservative_hold"},
                "last_success_at": None,
                "source_status": {},
            },
        }
        self._tasks: dict[str, Any] = {
            "running_count": None,
            "pending_approvals": None,
            "abnormal_count": None,
            "state": "pending",
            "sampled_at": None,
            "fresh_until": None,
            "items": [],
        }
        self._gateway: dict[str, Any] = {
            "in_flight_requests": None,
            "today_cost_usd": make_signal(None, unit="USD", source="magpie", state="pending"),
            "state": "pending",
            "sampled_at": None,
            "fresh_until": None,
            "routes": [],
        }
        self._incidents: dict[str, dict[str, Any]] = {}
        self._recent_actions: deque[dict[str, Any]] = deque(maxlen=20)
        self._resource_revisions: dict[str, int] = {}

    def register_source(
        self,
        device: str,
        name: str,
        collector: Callable[[], dict[str, Any]],
        *,
        timeout_sec: float = 4.0,
        fresh_ttl_sec: float = DEFAULT_FRESH_TTL_SEC,
        base_backoff_sec: float = 2.0,
        max_backoff_sec: float = 30.0,
    ) -> None:
        if device not in ("book", "mini", "fleet"):
            raise ValueError("invalid source device")
        with self._lock:
            self._sources[(device, name)] = _SourceSpec(
                device=device,
                name=name,
                collector=collector,
                timeout_sec=max(0.05, float(timeout_sec)),
                fresh_ttl_sec=max(1.0, float(fresh_ttl_sec)),
                base_backoff_sec=max(0.05, float(base_backoff_sec)),
                max_backoff_sec=max(0.1, float(max_backoff_sec)),
            )

    def note_detail_focus(self, ttl_sec: float = 12.0) -> None:
        with self._lock:
            now = self._mono()
            became_active = now >= self._detail_until_mono
            self._detail_until_mono = max(self._detail_until_mono, now + max(1.0, float(ttl_sec)))
        if became_active:
            self._wake.set()

    def set_active_windows(self, count: int) -> None:
        """Track open window count for observability; windows never multiply background sampling tasks."""
        with self._lock:
            self._active_windows = max(0, int(count))

    def detail_focus_active(self) -> bool:
        with self._lock:
            return self._mono() < self._detail_until_mono

    def current_interval(self) -> float:
        return self._detail_interval if self.detail_focus_active() else self._background_interval

    def start(self) -> None:
        self.history_writer.start()
        with self._lock:
            if self._loop_thread is not None and self._loop_thread.is_alive():
                return
            self._stop.clear()
            self._loop_thread = threading.Thread(
                target=self._scheduler_loop,
                name="cockpit-v2-coordinator",
                daemon=True,
            )
            self._loop_thread.start()

    def stop(self, *, drain_history: bool = True, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        with self._lock:
            thread = self._loop_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        with self._lock:
            if self._loop_thread is thread and (thread is None or not thread.is_alive()):
                self._loop_thread = None
        if drain_history:
            self.history_writer.stop(drain=True, timeout=timeout)

    def _scheduler_loop(self) -> None:
        while not self._stop.is_set():
            self.poll_due_sources()
            wait_sec = min(self.current_interval(), 0.5)
            self._wake.wait(timeout=wait_sec)
            self._wake.clear()

    def poll_due_sources(self, *, force: bool = False) -> list[tuple[str, str]]:
        """Schedule due sources respecting single in-flight per (device, source) and backoff."""
        now_mono = self._mono()
        launched: list[tuple[str, str]] = []
        with self._lock:
            specs = list(self._sources.values())
            for spec in specs:
                if spec.in_flight:
                    spec.skipped_in_flight += 1
                    continue
                if not force and now_mono < spec.next_due_mono:
                    continue
                spec.in_flight = True
                spec.run_count += 1
                launched.append((spec.device, spec.name))
                threading.Thread(
                    target=self._run_source,
                    args=(spec,),
                    name=f"cockpit-v2-watch-{spec.device}-{spec.name}",
                    daemon=True,
                ).start()
        return launched

    def run_source_now(self, device: str, name: str) -> bool:
        """Synchronously execute one source respecting single-in-flight and timeout."""
        with self._lock:
            spec = self._sources.get((device, name))
            if spec is None or spec.in_flight:
                if spec is not None:
                    spec.skipped_in_flight += 1
                return False
            spec.in_flight = True
            spec.run_count += 1
        self._run_source(spec)
        return True

    def _run_source(self, spec: _SourceSpec) -> None:
        done = threading.Event()
        state_box: dict[str, Any] = {"payload": None, "err": None, "timed_out": False, "backoff": spec.base_backoff_sec}

        def _worker() -> None:
            try:
                raw = spec.collector()
                if not isinstance(raw, dict):
                    state_box["err"] = "invalid_source_payload"
                else:
                    state_box["payload"] = raw
            except Exception as exc:
                state_box["err"] = f"{type(exc).__name__}: {exc}"
            finally:
                done.set()
                with self._lock:
                    if state_box["timed_out"]:
                        spec.in_flight = False
                        spec.next_due_mono = max(spec.next_due_mono, self._mono() + float(state_box["backoff"]))
                        self._record_source_status_locked(spec)

        worker = threading.Thread(
            target=_worker,
            name=f"cockpit-v2-src-{spec.device}-{spec.name}",
            daemon=True,
        )
        worker.start()
        finished = done.wait(timeout=spec.timeout_sec)

        now_mono = self._mono()
        now_wall = self._wall()
        now_iso = _now_iso(now_wall)

        with self._lock:
            if not finished:
                spec.consecutive_failures += 1
                backoff = spec.failure_delay()
                state_box["backoff"] = backoff
                state_box["timed_out"] = True
                if done.is_set():
                    spec.in_flight = False
                spec.last_error = f"source_timeout_{spec.timeout_sec:.2f}s"
                spec.last_error_at = now_iso
                spec.next_due_mono = now_mono + backoff
                self._record_source_status_locked(spec)
                self._apply_source_failure_locked(spec, spec.last_error, now_iso=now_iso)
                return

            spec.in_flight = False
            err = state_box["err"]
            payload = state_box["payload"]
            if err is None and payload is not None:
                spec.consecutive_failures = 0
                spec.last_success_at = now_iso
                spec.last_error = None
                spec.next_due_mono = now_mono + self.current_interval()
                self._record_source_status_locked(spec)
                if not payload.get("_pending"):
                    self._apply_source_payload_locked(spec, payload, now_wall=now_wall)
            else:
                spec.consecutive_failures += 1
                spec.last_error = str(err or "source_failed")
                spec.last_error_at = now_iso
                backoff = spec.failure_delay()
                spec.next_due_mono = now_mono + backoff
                self._record_source_status_locked(spec)
                self._apply_source_failure_locked(spec, spec.last_error, now_iso=now_iso)

    def _record_source_status_locked(self, spec: _SourceSpec) -> None:
        if spec.device in self._devices:
            dev = self._devices[spec.device]
            dev["source_status"][spec.name] = {
                "ok": spec.last_error is None,
                "consecutive_failures": spec.consecutive_failures,
                "last_success_at": spec.last_success_at,
                "last_error": spec.last_error,
                "last_error_at": spec.last_error_at,
                "run_count": spec.run_count,
                "skipped_in_flight": spec.skipped_in_flight,
            }
            if spec.last_success_at:
                dev["last_success_at"] = spec.last_success_at

    def _apply_source_failure_locked(self, spec: _SourceSpec, error: str, *, now_iso: str) -> None:
        inc_id = f"source:{spec.device}:{spec.name}"
        changed = False
        if spec.device in self._devices:
            dev = self._devices[spec.device]
            if spec.name == "hardware":
                dev["thermal_guard"] = {"temperature_confirmed": False, "thermal_policy": "conservative_hold"}
            if spec.name == "mini_probe":
                dev["reachability"]["probe_readable"] = False
        incident = {
            "id": inc_id,
            "severity": "warn",
            "device": spec.device,
            "source": spec.name,
            "title": f"{spec.device} / {spec.name} 采集失败",
            "detail": error,
            "observed_at": now_iso,
            "affected_tasks": [],
            "auto_dispatch_hermes": False,
            "action": {"label": "查看设备详情", "tab": "fleet"},
        }
        if self._incidents.get(inc_id) != incident:
            self._incidents[inc_id] = incident
            changed = True
        if changed:
            self.broker.publish_reliable("change", {"kind": "incident_updated", "incident": incident})

    def ingest_hardware_sample(
        self,
        host: str,
        sample_data: dict[str, Any],
        *,
        source: str = "hardware",
        fresh_ttl_sec: float = DEFAULT_FRESH_TTL_SEC,
        persist_history: bool = True,
    ) -> bool:
        """Split a hardware reading into the latest projection lane and the single-writer history lane."""
        if host not in VALID_HOSTS:
            return False
        now_wall = self._wall()
        with self._lock:
            return self._apply_hardware_locked(
                host,
                sample_data,
                source=source,
                fresh_ttl_sec=fresh_ttl_sec,
                now_wall=now_wall,
                persist_history=persist_history,
            )

    def _apply_hardware_locked(
        self,
        host: str,
        data: dict[str, Any],
        *,
        source: str,
        fresh_ttl_sec: float,
        now_wall: float,
        persist_history: bool,
    ) -> bool:
        dev = self._devices[host]
        online = data.get("online")
        if isinstance(online, bool):
            dev["reachability"]["device_online"] = online
        if "probe_readable" in data and isinstance(data.get("probe_readable"), bool):
            dev["reachability"]["probe_readable"] = data["probe_readable"]
        if "ssh_available" in data and isinstance(data.get("ssh_available"), bool):
            dev["reachability"]["ssh_available"] = data["ssh_available"]
        if isinstance(data.get("links"), dict):
            dev["reachability"]["links"].update(data["links"])
        if isinstance(data.get("process_count"), int) and not isinstance(data.get("process_count"), bool):
            dev["process_count"] = data["process_count"]

        # Evaluate single-path anomalies without triggering Hermes auto-dispatch.
        self._reconcile_link_incidents_locked(host, now_wall=now_wall)

        if online is False:
            dev["thermal_guard"] = {"temperature_confirmed": False, "thermal_policy": "conservative_hold"}
            # Do NOT fabricate samples when offline or sleeping; mark missing metrics unavailable/stale.
            for key, sig in dev["metrics"].items():
                if sig["value"] is None:
                    sig["state"] = "unavailable"
                else:
                    sig["state"] = "stale"
            self.broker.publish_telemetry({"host": host, "device_online": False, "metrics": dev["metrics"]})
            return False

        fallback_epoch = _parse_ts_epoch(data.get("sampled_at"))
        has_explicit_hw_ts = any(k in data for k in ("cpu_sampled_at", "memory_sampled_at", "sensor_sampled_at"))
        has_explicit_net_ts = any(k in data for k in ("network_sampled_at", "counter_sample_at"))

        def _metric_epoch(specific_keys: tuple[str, ...], *, allow_fallback: bool = True) -> float | None:
            for key in specific_keys:
                if key in data:
                    return _parse_ts_epoch(data.get(key))
            return fallback_epoch if allow_fallback else None

        cpu_epoch = _metric_epoch(("cpu_sampled_at",))
        mem_epoch = _metric_epoch(("memory_sampled_at",))
        sensor_epoch = _metric_epoch(("sensor_sampled_at",))
        net_epoch = _metric_epoch(
            ("network_sampled_at", "counter_sample_at"),
            allow_fallback=(not has_explicit_hw_ts or has_explicit_net_ts),
        )

        cpu = _clean_number(data.get("cpu_pct"))
        mem = _clean_number(data.get("memory_pct"))
        temp = _clean_number(data.get("temperature_c"), allow_negative=True)
        fan = _clean_number(data.get("fan_rpm"))
        down_bps = _clean_number(data.get("down_bps"))
        up_bps = _clean_number(data.get("up_bps"))
        down_kbps = round(down_bps / 1024.0, 2) if down_bps is not None else None
        up_kbps = round(up_bps / 1024.0, 2) if up_bps is not None else None

        metric_updates = (
            ("cpu_pct", cpu, "%", f"{host}:{source}", cpu_epoch),
            ("memory_pct", mem, "%", f"{host}:{source}", mem_epoch),
            ("temperature_c", temp, "°C", f"{host}:sensor", sensor_epoch),
            ("fan_rpm", fan, "RPM", f"{host}:sensor", sensor_epoch),
            ("down_kbps", down_kbps, "KiB/s", f"{host}:network", net_epoch),
            ("up_kbps", up_kbps, "KiB/s", f"{host}:network", net_epoch),
        )
        metric_epochs: dict[str, float] = dev["metric_epochs"]
        history_groups: dict[float, dict[str, Any]] = {}
        any_accepted = False

        for field_name, val, unit, src_label, m_epoch in metric_updates:
            if val is not None:
                if m_epoch is None:
                    continue
                is_skewed = (m_epoch - now_wall) > CLOCK_SKEW_THRESHOLD_SEC
                prev_epoch = metric_epochs.get(field_name)
                if prev_epoch is not None and m_epoch < prev_epoch:
                    continue
                sampled_iso = _now_iso(m_epoch)
                fresh_until_epoch = min(m_epoch, now_wall) + fresh_ttl_sec
                fresh_until_iso = _now_iso(fresh_until_epoch)
                if is_skewed:
                    dev["metrics"][field_name] = make_signal(
                        val,
                        unit=unit,
                        source=src_label,
                        sampled_at=sampled_iso,
                        fresh_until=None,
                        state="pending",
                        clock_skew=True,
                        note="跨机时钟偏差，待核验",
                    )
                    continue
                metric_epochs[field_name] = m_epoch
                any_accepted = True
                metric_state = "fresh" if now_wall <= fresh_until_epoch else "stale"
                dev["metrics"][field_name] = make_signal(
                    val,
                    unit=unit,
                    source=src_label,
                    sampled_at=sampled_iso,
                    fresh_until=fresh_until_iso,
                    state=metric_state,
                )
                if prev_epoch is None or m_epoch > prev_epoch:
                    ts_key = round(m_epoch, 3)
                    bucket = history_groups.setdefault(ts_key, {})
                    if field_name == "down_kbps":
                        bucket["down_bps"] = down_bps
                    elif field_name == "up_kbps":
                        bucket["up_bps"] = up_bps
                    else:
                        bucket[field_name] = val
            elif field_name in data and data[field_name] is None:
                # Explicitly absent metric: never fabricate zero; keep unavailable if never observed.
                if dev["metrics"][field_name]["value"] is None:
                    dev["metrics"][field_name]["state"] = "unavailable"

        temp_sig = self._apply_freshness_view(dev["metrics"]["temperature_c"], now_wall=now_wall)
        if temp_sig["state"] == "fresh" and temp_sig["value"] is not None and not temp_sig.get("clock_skew"):
            dev["thermal_guard"] = {
                "temperature_confirmed": True,
                "thermal_policy": "normal",
                "temperature_c": temp_sig["value"],
                "sampled_at": temp_sig.get("sampled_at"),
            }
        else:
            dev["thermal_guard"] = {
                "temperature_confirmed": False,
                "thermal_policy": "conservative_hold",
                "reason": f"temperature_{temp_sig['state']}",
                "sampled_at": temp_sig.get("sampled_at"),
            }

        if any_accepted:
            dev["last_success_at"] = _now_iso(now_wall)

        # Clear source failure incident if present.
        cleared_id = f"source:{host}:{source}"
        if cleared_id in self._incidents:
            del self._incidents[cleared_id]
            self.broker.publish_reliable("change", {"kind": "incident_cleared", "id": cleared_id})

        enqueued = False
        if persist_history and history_groups:
            for ts_key, fields in sorted(history_groups.items()):
                sample = hardware_history.build_sample(
                    host,
                    cpu_pct=fields.get("cpu_pct"),
                    memory_pct=fields.get("memory_pct"),
                    temperature_c=fields.get("temperature_c"),
                    fan_rpm=fields.get("fan_rpm"),
                    down_bps=fields.get("down_bps"),
                    up_bps=fields.get("up_bps"),
                    sampled_at=ts_key,
                )
                if sample is not None:
                    if self.history_writer.enqueue(sample):
                        enqueued = True

        self.broker.publish_telemetry(
            {
                "host": host,
                "device_online": dev["reachability"]["device_online"],
                "metrics": dict(dev["metrics"]),
                "thermal_guard": dict(dev["thermal_guard"]),
            }
        )
        return enqueued

    def _reconcile_link_incidents_locked(self, host: str, *, now_wall: float) -> None:
        dev = self._devices[host]
        reach = dev["reachability"]
        links = reach.get("links") or {}
        raw_tb = links.get("thunderbolt")
        raw_ts = links.get("tailscale")
        tb: dict[str, Any] = raw_tb if isinstance(raw_tb, dict) else {}
        ts: dict[str, Any] = raw_ts if isinstance(raw_ts, dict) else {}
        inc_tb = f"link:{host}:thunderbolt"
        if tb.get("status") == "down" and ts.get("status") == "ok":
            incident = {
                "id": inc_tb,
                "severity": "warn",
                "device": host,
                "source": "link:thunderbolt",
                "title": f"{host} 雷雳直连断开（Tailscale 仍可用）",
                "detail": str(tb.get("detail") or "单线路异常，不自动派单给 Hermes"),
                "observed_at": _now_iso(now_wall),
                "affected_tasks": [],
                "auto_dispatch_hermes": False,
                "action": {"label": "查看连接证据", "tab": "fleet"},
            }
            if self._incidents.get(inc_tb) != incident:
                self._incidents[inc_tb] = incident
                self.broker.publish_reliable("change", {"kind": "incident_updated", "incident": incident})
        elif inc_tb in self._incidents and tb.get("status") == "ok":
            del self._incidents[inc_tb]
            self.broker.publish_reliable("change", {"kind": "incident_cleared", "id": inc_tb})

        inc_probe = f"probe:{host}:http"
        if reach.get("probe_readable") is False and reach.get("ssh_available") is True:
            incident = {
                "id": inc_probe,
                "severity": "warn",
                "device": host,
                "source": "probe:http",
                "title": f"{host} 探针读取失败（SSH 仍可达）",
                "detail": "探针与 SSH 分开计数，不自动派修",
                "observed_at": _now_iso(now_wall),
                "affected_tasks": [],
                "auto_dispatch_hermes": False,
                "action": {"label": "查看设备详情", "tab": "fleet"},
            }
            if self._incidents.get(inc_probe) != incident:
                self._incidents[inc_probe] = incident
                self.broker.publish_reliable("change", {"kind": "incident_updated", "incident": incident})
        elif inc_probe in self._incidents and reach.get("probe_readable") is True:
            del self._incidents[inc_probe]
            self.broker.publish_reliable("change", {"kind": "incident_cleared", "id": inc_probe})

    def _apply_source_payload_locked(self, spec: _SourceSpec, payload: dict[str, Any], *, now_wall: float) -> None:
        if spec.device in VALID_HOSTS and spec.name in ("hardware", "network", "mini_probe"):
            self._apply_hardware_locked(
                spec.device,
                payload,
                source=spec.name,
                fresh_ttl_sec=spec.fresh_ttl_sec,
                now_wall=now_wall,
                persist_history=bool(payload.get("persist_history", True)),
            )
            return
        if spec.name == "tasks":
            self.update_tasks_summary(payload, fresh_ttl_sec=spec.fresh_ttl_sec)
            return
        if spec.name == "gateway":
            self.update_gateway_summary(payload, fresh_ttl_sec=spec.fresh_ttl_sec)

    @staticmethod
    def _evaluate_source_freshness(
        src_epoch: float | None,
        *,
        now_wall: float,
        fresh_ttl_sec: float,
    ) -> tuple[str, str | None, str | None, bool]:
        if src_epoch is None:
            return ("pending", None, None, False)
        if (src_epoch - now_wall) > CLOCK_SKEW_THRESHOLD_SEC:
            return ("pending", _now_iso(src_epoch), None, True)
        fresh_until_epoch = src_epoch + max(1.0, float(fresh_ttl_sec))
        state = "fresh" if now_wall <= fresh_until_epoch else "stale"
        return (state, _now_iso(src_epoch), _now_iso(fresh_until_epoch), False)

    @staticmethod
    def _clean_non_neg_int(val: Any) -> int | None:
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            return val
        return None

    def update_tasks_summary(self, payload: dict[str, Any], *, fresh_ttl_sec: float = 30.0) -> None:
        if not isinstance(payload, dict) or payload.get("_pending") is True:
            return
        now_wall = self._wall()
        src_epoch = _parse_ts_epoch(payload.get("sampled_at"))
        running = self._clean_non_neg_int(payload.get("running_count"))
        pending_approvals = self._clean_non_neg_int(payload.get("pending_approvals"))
        abnormal = self._clean_non_neg_int(payload.get("abnormal_count"))
        items_raw = payload.get("items")
        items: list[dict[str, Any]] = []
        for row in (items_raw if isinstance(items_raw, list) else [])[:16]:
            if not isinstance(row, dict):
                continue
            entry: dict[str, Any] = {
                "id": str(row.get("id") or ""),
                "name": str(row.get("name") or ""),
                "host": str(row.get("host") or "book"),
                "status": str(row.get("status") or "unknown"),
                "updated_at": row.get("updated_at"),
            }
            row_count = self._clean_non_neg_int(row.get("count"))
            if row_count is not None:
                entry["count"] = row_count
            if isinstance(row.get("kind"), str) and row["kind"].strip():
                entry["kind"] = row["kind"].strip()
            items.append(entry)
        with self._lock:
            if src_epoch is not None and self._tasks_source_epoch is not None and src_epoch < self._tasks_source_epoch:
                return
            state, sampled_iso, fresh_until_iso, clock_skew = self._evaluate_source_freshness(
                src_epoch, now_wall=now_wall, fresh_ttl_sec=fresh_ttl_sec
            )
            has_any_value = (
                running is not None or pending_approvals is not None or abnormal is not None or bool(items)
            )
            if not has_any_value and not clock_skew:
                state = "unavailable" if src_epoch is not None else "pending"
                fresh_until_iso = None
            if src_epoch is not None and not clock_skew:
                self._tasks_source_epoch = src_epoch
            next_tasks: dict[str, Any] = {
                "running_count": running,
                "pending_approvals": pending_approvals,
                "abnormal_count": abnormal,
                "state": state,
                "sampled_at": sampled_iso,
                "fresh_until": fresh_until_iso,
                "items": items,
            }
            if clock_skew:
                next_tasks["clock_skew"] = True
            changed = next_tasks != self._tasks
            self._tasks = next_tasks
            if changed:
                self.broker.publish_reliable("change", {"kind": "tasks_updated", "tasks": dict(next_tasks)})

    def update_gateway_summary(self, payload: dict[str, Any], *, fresh_ttl_sec: float = 30.0) -> None:
        if not isinstance(payload, dict) or payload.get("_pending") is True:
            return
        now_wall = self._wall()
        base_epoch = _parse_ts_epoch(payload.get("sampled_at"))
        req_epoch = (
            _parse_ts_epoch(payload.get("requests_sampled_at"))
            if "requests_sampled_at" in payload
            else base_epoch
        )
        cost_epoch = (
            _parse_ts_epoch(payload.get("cost_sampled_at"))
            if "cost_sampled_at" in payload
            else base_epoch
        )
        cost = _clean_number(payload.get("today_cost_usd"))
        in_flight_val = self._clean_non_neg_int(payload.get("in_flight_requests"))
        routes_raw = payload.get("routes")
        routes: list[dict[str, Any]] = []
        for row in (routes_raw if isinstance(routes_raw, list) else [])[:10]:
            if not isinstance(row, dict):
                continue
            cnt = self._clean_non_neg_int(row.get("count"))
            if cnt is None or cnt <= 0:
                continue
            hosts_raw = row.get("hosts")
            hosts: dict[str, int] = {}
            if isinstance(hosts_raw, dict):
                for hk, hv in hosts_raw.items():
                    hv_clean = self._clean_non_neg_int(hv)
                    if str(hk) in VALID_HOSTS and hv_clean is not None and hv_clean > 0:
                        hosts[str(hk)] = hv_clean
            routes.append(
                {
                    "app_type": str(row.get("app_type") or ""),
                    "provider_id": str(row.get("provider_id") or ""),
                    "model": str(row.get("model") or ""),
                    "count": cnt,
                    "hosts": hosts,
                }
            )
        with self._lock:
            if (
                req_epoch is not None
                and self._gateway_req_source_epoch is not None
                and req_epoch < self._gateway_req_source_epoch
            ):
                kept_in_flight = self._gateway.get("in_flight_requests")
                kept_routes = list(self._gateway.get("routes") or [])
                req_state, req_sampled_iso, req_fresh_until, req_skew = self._evaluate_source_freshness(
                    self._gateway_req_source_epoch, now_wall=now_wall, fresh_ttl_sec=fresh_ttl_sec
                )
                if kept_in_flight is None:
                    req_state = "unavailable" if req_sampled_iso else "pending"
                    req_fresh_until = None
            else:
                kept_in_flight = in_flight_val
                kept_routes = routes if isinstance(routes_raw, list) else list(self._gateway.get("routes") or [])
                req_state, req_sampled_iso, req_fresh_until, req_skew = self._evaluate_source_freshness(
                    req_epoch, now_wall=now_wall, fresh_ttl_sec=fresh_ttl_sec
                )
                if kept_in_flight is None and not req_skew:
                    req_state = "unavailable" if (req_epoch is not None or "in_flight_requests" in payload) else "pending"
                    req_fresh_until = None
                elif req_epoch is not None and not req_skew and kept_in_flight is not None:
                    self._gateway_req_source_epoch = req_epoch

            if (
                cost_epoch is not None
                and self._gateway_cost_source_epoch is not None
                and cost_epoch < self._gateway_cost_source_epoch
            ):
                cost_sig = self._apply_freshness_view(self._gateway["today_cost_usd"], now_wall=now_wall)
            else:
                cost_state, cost_sampled_iso, cost_fresh_until, cost_skew = self._evaluate_source_freshness(
                    cost_epoch, now_wall=now_wall, fresh_ttl_sec=fresh_ttl_sec
                )
                if cost is None and not cost_skew:
                    cost_sig = make_signal(
                        None,
                        unit="USD",
                        source="magpie",
                        sampled_at=cost_sampled_iso,
                        fresh_until=None,
                        state="unavailable" if cost_epoch is not None else "pending",
                    )
                else:
                    cost_sig = make_signal(
                        round(cost, 4) if cost is not None else None,
                        unit="USD",
                        source="magpie",
                        sampled_at=cost_sampled_iso,
                        fresh_until=cost_fresh_until,
                        state=cost_state,
                        clock_skew=cost_skew,
                        note="跨机时钟偏差，待核验" if cost_skew else None,
                    )
                    if cost_epoch is not None and not cost_skew and cost is not None:
                        self._gateway_cost_source_epoch = cost_epoch

            if kept_in_flight is not None:
                gw_state, gw_sampled_iso, gw_fresh_until, gw_skew = (
                    req_state,
                    req_sampled_iso,
                    req_fresh_until,
                    req_skew,
                )
            elif cost_sig.get("value") is not None:
                gw_state = str(cost_sig.get("state") or "pending")
                gw_sampled_iso = cost_sig.get("sampled_at")
                gw_fresh_until = cost_sig.get("fresh_until")
                gw_skew = bool(cost_sig.get("clock_skew"))
            else:
                gw_state = "unavailable" if (req_sampled_iso or cost_sig.get("sampled_at")) else "pending"
                gw_sampled_iso = req_sampled_iso or cost_sig.get("sampled_at")
                gw_fresh_until = None
                gw_skew = req_skew or bool(cost_sig.get("clock_skew"))

            next_gw: dict[str, Any] = {
                "in_flight_requests": kept_in_flight,
                "today_cost_usd": cost_sig,
                "state": gw_state,
                "sampled_at": gw_sampled_iso,
                "fresh_until": gw_fresh_until,
                "routes": kept_routes,
            }
            if gw_skew:
                next_gw["clock_skew"] = True
            changed = next_gw != self._gateway
            self._gateway = next_gw
            if changed:
                self.broker.publish_reliable("change", {"kind": "gateway_updated", "gateway": dict(next_gw)})

    def record_action_receipt(self, receipt: dict[str, Any]) -> None:
        forbidden = {
            "password",
            "secret",
            "token",
            "api_key",
            "otp",
            "otp_code",
            "verification_code",
            "raw_logs",
            "raw_body",
            "request_body",
            "cookie",
            "session_cookie",
            "headers",
            "authorization",
            "passphrase",
            "private_key",
            "credential",
            "credentials",
            "prompt",
            "messages",
            "transcript",
        }

        def _clean(val: Any) -> Any:
            if isinstance(val, dict):
                return {
                    str(k): _clean(v)
                    for k, v in val.items()
                    if str(k).lower() not in forbidden
                }
            if isinstance(val, list):
                return [_clean(v) for v in val[:16]]
            if isinstance(val, str):
                return _RECEIPT_SECRET_RE.sub("[REDACTED]", val)[:180]
            if isinstance(val, (bool, int, float)) or val is None:
                return val
            return _RECEIPT_SECRET_RE.sub("[REDACTED]", str(val))[:120]

        op_id = str(receipt.get("op_id") or f"op-{uuid.uuid4().hex[:8]}")
        item: dict[str, Any] = {
            "op_id": op_id,
            "target": str(receipt.get("target") or "fleet"),
            "status": str(receipt.get("status") or "unknown"),
            "observed_at": str(receipt.get("observed_at") or _now_iso(self._wall())),
            "code": str(receipt.get("code") or "ok"),
        }
        for optional_key in (
            "action",
            "domain",
            "label",
            "resource_key",
            "verification_basis",
            "message",
            "task_id",
            "coalesced_into",
            "source",
        ):
            if receipt.get(optional_key):
                item[optional_key] = str(receipt[optional_key])[:180]
        if isinstance(receipt.get("resource_revision"), int) and not isinstance(receipt.get("resource_revision"), bool):
            item["resource_revision"] = int(receipt["resource_revision"])
        if isinstance(receipt.get("recovered_after_restart"), bool):
            item["recovered_after_restart"] = receipt["recovered_after_restart"]
        if isinstance(receipt.get("coalesced"), bool):
            item["coalesced"] = receipt["coalesced"]
        if isinstance(receipt.get("devices"), dict) and receipt["devices"]:
            item["devices"] = _clean(receipt["devices"])
        item = _clean(item)
        with self._lock:
            if item.get("resource_key") and isinstance(item.get("resource_revision"), int):
                self._resource_revisions[str(item["resource_key"])] = int(item["resource_revision"])
            existing_list = [row for row in self._recent_actions if row.get("op_id") != op_id]
            self._recent_actions.clear()
            self._recent_actions.append(item)
            for row in existing_list[:19]:
                self._recent_actions.append(row)
            self.broker.publish_reliable("action", {"action": item})

    def _apply_freshness_view(self, sig: dict[str, Any], *, now_wall: float) -> dict[str, Any]:
        out = dict(sig)
        if out.get("state") == "fresh" and out.get("fresh_until"):
            exp = _parse_ts_epoch(out["fresh_until"])
            if exp is not None and now_wall > exp:
                out["state"] = "stale"
        return out

    def _project_device_locked(self, host: str, *, now_wall: float, include_sources: bool) -> dict[str, Any]:
        dev = self._devices[host]
        metrics = {k: self._apply_freshness_view(v, now_wall=now_wall) for k, v in dev["metrics"].items()}
        temp_sig = metrics["temperature_c"]
        if temp_sig["state"] == "fresh" and temp_sig["value"] is not None and not temp_sig.get("clock_skew"):
            thermal_guard: dict[str, Any] = {
                "temperature_confirmed": True,
                "thermal_policy": "normal",
                "temperature_c": temp_sig["value"],
                "sampled_at": temp_sig.get("sampled_at"),
            }
        else:
            thermal_guard = {
                "temperature_confirmed": False,
                "thermal_policy": "conservative_hold",
                "reason": f"temperature_{temp_sig['state']}",
                "sampled_at": temp_sig.get("sampled_at"),
            }
        out: dict[str, Any] = {
            "host": host,
            "label": dev["label"],
            "reachability": {
                "device_online": dev["reachability"]["device_online"],
                "probe_readable": dev["reachability"]["probe_readable"],
                "ssh_available": dev["reachability"]["ssh_available"],
                "links": {k: dict(v) for k, v in (dev["reachability"].get("links") or {}).items()},
            },
            "metrics": metrics,
            "process_count": dev["process_count"],
            "thermal_guard": thermal_guard,
            "last_success_at": dev["last_success_at"],
        }
        if include_sources:
            out["source_status"] = {k: dict(v) for k, v in dev["source_status"].items()}
        return out

    def get_summary(self) -> dict[str, Any]:
        """Return a consistent snapshot + (epoch, cursor) read strictly from in-memory projections."""
        now_wall = self._wall()
        with self._lock:
            epoch, cursor, sample_seq = self.broker.state()
            tasks_copy = dict(self._tasks)
            if tasks_copy.get("state") == "fresh" and tasks_copy.get("fresh_until"):
                exp = _parse_ts_epoch(tasks_copy["fresh_until"])
                if exp is not None and now_wall > exp:
                    tasks_copy["state"] = "stale"
            gw_copy = dict(self._gateway)
            gw_copy["today_cost_usd"] = self._apply_freshness_view(gw_copy["today_cost_usd"], now_wall=now_wall)
            if gw_copy.get("state") == "fresh" and gw_copy.get("fresh_until"):
                exp = _parse_ts_epoch(gw_copy["fresh_until"])
                if exp is not None and now_wall > exp:
                    gw_copy["state"] = "stale"
            return {
                "ok": True,
                "schema_version": 2,
                "epoch": epoch,
                "cursor": cursor,
                "sample_seq": sample_seq,
                "generated_at": _now_iso(now_wall),
                "sampling": {
                    "interval_sec": self.current_interval(),
                    "detail_focus": self.detail_focus_active(),
                    "active_windows": self._active_windows,
                },
                "devices": {
                    "book": self._project_device_locked("book", now_wall=now_wall, include_sources=False),
                    "mini": self._project_device_locked("mini", now_wall=now_wall, include_sources=False),
                },
                "tasks": tasks_copy,
                "gateway": gw_copy,
                "incidents": list(self._incidents.values()),
                "recent_actions": list(self._recent_actions),
                "resource_revisions": dict(self._resource_revisions),
                "history_health": self.history_writer.status(),
            }

    def get_device_detail(self, host: str) -> dict[str, Any]:
        if host not in VALID_HOSTS:
            raise ValueError("invalid_host")
        now_wall = self._wall()
        with self._lock:
            epoch, cursor, sample_seq = self.broker.state()
            return {
                "ok": True,
                "schema_version": 2,
                "epoch": epoch,
                "cursor": cursor,
                "sample_seq": sample_seq,
                "generated_at": _now_iso(now_wall),
                "device": self._project_device_locked(host, now_wall=now_wall, include_sources=True),
                "incidents": [inc for inc in self._incidents.values() if inc.get("device") == host],
                "history_health": self.history_writer.status(),
            }


RUNTIME = CockpitV2Runtime()


def wire_default_sources(runtime: CockpitV2Runtime | None = None) -> CockpitV2Runtime:
    """Register live Book/Mini/task/gateway projection sources on the runtime (called from server.main)."""
    import collectors
    import live_request_events
    import magpie_control
    import mini_probe
    from collectors import capability_router, codex_self_evolve, need_radar_rsi

    target = runtime if runtime is not None else RUNTIME
    shared_lock = threading.Lock()
    shared_state: dict[str, Any] = {
        "mini_snap": None,
        "activity": None,
        "activity_mono": 0.0,
        "task_meta": None,
        "task_meta_mono": 0.0,
        "cost_meta": None,
        "cost_meta_mono": 0.0,
    }

    def _peek_cache(key: str) -> Any:
        with collectors._CACHE_LOCK:
            hit = collectors._CACHE.get(key)
        return hit[1] if hit else None

    def _peek_fresh_cache(key: str, max_age_sec: float) -> Any:
        now_mono = time.monotonic()
        with collectors._CACHE_LOCK:
            hit = collectors._CACHE.get(key)
        if hit and (now_mono - float(hit[0])) < max_age_sec:
            return hit[1]
        return None

    def _collect_live_activity() -> dict[str, Any] | None:
        cached_ext = _peek_fresh_cache("ai_live_activity", 1.5)
        if isinstance(cached_ext, dict):
            return cached_ext
        now_mono = time.monotonic()
        with shared_lock:
            cached = shared_state["activity"]
            if cached is not None and (now_mono - float(shared_state["activity_mono"])) < 1.5:
                return cached
            mini_snap = shared_state["mini_snap"]
        if not isinstance(mini_snap, dict):
            mini_snap = _peek_cache("mini_snap")
        now_dt = dt.datetime.now().astimezone()
        try:
            book_act = live_request_events.sample_route_activity(now_dt, pathlib.Path.home())
            mini_act = mini_snap.get("gateway_activity") if isinstance(mini_snap, dict) and mini_snap.get("online") else None
            merged = live_request_events.merge_route_activity(book_act, mini_act, now_dt)
        except Exception:
            return None
        with shared_lock:
            shared_state["activity"] = merged
            shared_state["activity_mono"] = time.monotonic()
        with collectors._CACHE_LOCK:
            collectors._CACHE["ai_live_activity"] = (time.monotonic(), merged)
        return merged

    def _collect_task_meta() -> dict[str, Any]:
        ov_fresh = _peek_fresh_cache("overview_brief", 8.0)
        if isinstance(ov_fresh, dict):
            raw_auto = ov_fresh.get("automations_summary")
            auto_sum: dict[str, Any] = raw_auto if isinstance(raw_auto, dict) else {}
            return {
                "pending_approvals": target._clean_non_neg_int(ov_fresh.get("pending_approvals")),
                "abnormal_count": target._clean_non_neg_int(auto_sum.get("abnormal_count")),
                "abnormal_items": [],
                "sampled_at": ov_fresh.get("ts"),
            }
        now_mono = time.monotonic()
        with shared_lock:
            cached = shared_state["task_meta"]
            if cached is not None and (now_mono - float(shared_state["task_meta_mono"])) < 15.0:
                return cached
            mini_snap = shared_state["mini_snap"]
        pending_parts: list[int] = []
        for reader, keys in (
            (capability_router.get_rsi_status, ("pending_proposals_count",)),
            (need_radar_rsi.get_status, ("pending_needs_count",)),
            (lambda: codex_self_evolve.get_status(include_all=False), ("ready_for_promotion", "pending_skill_proposals")),
        ):
            try:
                data = reader()
                if isinstance(data, dict):
                    for key in keys:
                        raw = data.get(key)
                        if isinstance(raw, int) and not isinstance(raw, bool):
                            pending_parts.append(max(0, raw))
                        elif isinstance(raw, list):
                            pending_parts.append(len(raw))
            except Exception:
                pass
        pending_approvals: int | None = sum(pending_parts) if pending_parts else None
        abnormal_items: list[dict[str, Any]] = []
        abnormal_count: int | None = None
        try:
            book_agents = list(mini_probe.sample_launch_agents("book") or [])
            mini_agents = (
                list(mini_snap.get("launch_agents") or [])
                if isinstance(mini_snap, dict) and mini_snap.get("online")
                else []
            )
            all_agents = book_agents + mini_agents
            bad = [
                a
                for a in all_agents
                if isinstance(a, dict)
                and not a.get("healthy")
                and not (a.get("label") == "com.local.workspace-git-review" and a.get("last_exit") == 1)
            ]
            abnormal_count = len(bad)
            observed = _now_iso()
            for row in bad[:6]:
                label = str(row.get("zh_name") or row.get("label") or "后台任务")
                host = "mini" if str(row.get("host") or "").lower() == "mini" else "book"
                abnormal_items.append(
                    {
                        "id": f"la:{host}:{row.get('label') or label}",
                        "name": label,
                        "host": host,
                        "status": "abnormal",
                        "kind": "service",
                        "updated_at": observed,
                    }
                )
        except Exception:
            pass
        meta = {
            "pending_approvals": pending_approvals,
            "abnormal_count": abnormal_count,
            "abnormal_items": abnormal_items,
            "sampled_at": _now_iso(),
        }
        with shared_lock:
            shared_state["task_meta"] = meta
            shared_state["task_meta_mono"] = time.monotonic()
        return meta

    def _collect_cost_meta() -> dict[str, Any]:
        ov_fresh = _peek_fresh_cache("overview_brief", 8.0)
        if isinstance(ov_fresh, dict) and isinstance(ov_fresh.get("magpie_today"), dict):
            return {
                "today_cost_usd": _clean_number(ov_fresh["magpie_today"].get("total_cost_usd")),
                "cost_sampled_at": ov_fresh.get("ts"),
            }
        now_mono = time.monotonic()
        with shared_lock:
            cached = shared_state["cost_meta"]
            if cached is not None and (now_mono - float(shared_state["cost_meta_mono"])) < 10.0:
                return cached
        cost_val: float | None = None
        sampled_iso: str | None = None
        try:
            usage = magpie_control.get_usage_analytics(period="today", limit=1)
            kpi = collectors._usage_kpi(usage)
            cost_val = _clean_number(kpi.get("total_cost_usd"))
            sampled_iso = _now_iso()
        except Exception:
            ov = _peek_cache("overview_brief")
            if isinstance(ov, dict):
                raw_today = ov.get("magpie_today")
                if isinstance(raw_today, dict):
                    cost_val = _clean_number(raw_today.get("total_cost_usd"))
                    sampled_iso = ov.get("ts")
        meta = {"today_cost_usd": cost_val, "cost_sampled_at": sampled_iso}
        with shared_lock:
            shared_state["cost_meta"] = meta
            shared_state["cost_meta_mono"] = time.monotonic()
        return meta

    def _collect_book_hw() -> dict[str, Any]:
        hw = mini_probe.peek_hardware()
        return {
            "online": True,
            "probe_readable": True,
            "cpu_pct": hw.get("cpu_pct"),
            "memory_pct": hw.get("memory_pct"),
            "temperature_c": hw.get("temperature_c"),
            "fan_rpm": hw.get("fan_rpm"),
            "cpu_sampled_at": hw.get("cpu_sampled_at") or hw.get("sampled_at"),
            "memory_sampled_at": hw.get("memory_sampled_at") or hw.get("sampled_at"),
            "sensor_sampled_at": hw.get("sensor_sampled_at"),
        }

    def _collect_book_net() -> dict[str, Any]:
        net = mini_probe.peek_network_and_wifi()
        return {
            "online": True,
            "probe_readable": True,
            "down_bps": net.get("down_bps"),
            "up_bps": net.get("up_bps"),
            "network_sampled_at": net.get("counter_sample_at"),
        }

    def _collect_mini() -> dict[str, Any]:
        snap = collectors.fetch_mini_snapshot()
        with shared_lock:
            shared_state["mini_snap"] = snap
        online = bool(snap.get("online"))
        hw = (snap.get("hardware") or {}) if online else {}
        net = (snap.get("network") or {}) if online else {}
        transport = str(snap.get("probe_transport") or "").lower()
        latency = snap.get("probe_latency_ms")
        links = {
            "thunderbolt": {
                "status": "ok" if online and transport == "thunderbolt" else "unknown",
                "latency_ms": latency if transport == "thunderbolt" else None,
                "detail": "雷雳探针实测可达" if online and transport == "thunderbolt" else "未独立实测，状态未知",
            },
            "tailscale": {
                "status": "ok" if online and transport == "tailscale" else "unknown",
                "latency_ms": latency if transport == "tailscale" else None,
                "detail": "Tailscale 探针实测可达" if online and transport == "tailscale" else "未独立实测，状态未知",
            },
        }
        return {
            "online": online,
            "probe_readable": online,
            "cpu_pct": hw.get("cpu_pct"),
            "memory_pct": hw.get("memory_pct"),
            "temperature_c": hw.get("temperature_c"),
            "fan_rpm": hw.get("fan_rpm"),
            "down_bps": net.get("down_bps"),
            "up_bps": net.get("up_bps"),
            "cpu_sampled_at": hw.get("cpu_sampled_at") or hw.get("sampled_at"),
            "memory_sampled_at": hw.get("memory_sampled_at") or hw.get("sampled_at"),
            "sensor_sampled_at": hw.get("sensor_sampled_at"),
            "network_sampled_at": net.get("counter_sample_at"),
            "links": links,
        }

    def _hosts_label(hosts_map: Any) -> str:
        if not isinstance(hosts_map, dict):
            return "book"
        active = [h for h in VALID_HOSTS if isinstance(hosts_map.get(h), int) and hosts_map[h] > 0]
        if len(active) > 1:
            return "both"
        return active[0] if active else "book"

    def _collect_tasks_live() -> dict[str, Any]:
        ai_act = _collect_live_activity()
        meta = _collect_task_meta()
        running: int | None = None
        items: list[dict[str, Any]] = []
        observed_at: Any = None
        if isinstance(ai_act, dict):
            observed_at = ai_act.get("observed_at")
            client_tasks = ai_act.get("client_tasks")
            if isinstance(client_tasks, list):
                running = 0
                for row in client_tasks:
                    if not isinstance(row, dict):
                        continue
                    cnt = target._clean_non_neg_int(row.get("count"))
                    if cnt is None or cnt <= 0:
                        continue
                    running += cnt
                    app_type = str(row.get("app_type") or "agent")
                    items.append(
                        {
                            "id": f"task:run:{app_type}",
                            "name": app_type,
                            "host": _hosts_label(row.get("hosts")),
                            "status": "running",
                            "count": cnt,
                            "kind": "task",
                            "updated_at": observed_at,
                        }
                    )
            client_waiting = ai_act.get("client_waiting")
            if isinstance(client_waiting, list):
                for row in client_waiting:
                    if not isinstance(row, dict):
                        continue
                    cnt = target._clean_non_neg_int(row.get("count"))
                    if cnt is None or cnt <= 0:
                        continue
                    app_type = str(row.get("app_type") or "agent")
                    items.append(
                        {
                            "id": f"task:wait:{app_type}",
                            "name": app_type,
                            "host": _hosts_label(row.get("hosts")),
                            "status": "waiting",
                            "count": cnt,
                            "kind": "task",
                            "updated_at": observed_at,
                        }
                    )
        items.extend(meta.get("abnormal_items") or [])
        sampled_at = observed_at or meta.get("sampled_at")
        return {
            "running_count": running,
            "pending_approvals": meta.get("pending_approvals"),
            "abnormal_count": meta.get("abnormal_count"),
            "sampled_at": sampled_at,
            "items": items[:16],
        }

    def _collect_gateway_live() -> dict[str, Any]:
        ai_act = _collect_live_activity()
        cost_meta = _collect_cost_meta()
        in_flight: int | None = None
        routes: list[dict[str, Any]] = []
        req_sampled_at: Any = None
        if isinstance(ai_act, dict):
            req_sampled_at = ai_act.get("observed_at")
            if ai_act.get("source") in (None, "ok") and isinstance(ai_act.get("routes"), list):
                in_flight = 0
                for row in ai_act["routes"]:
                    if not isinstance(row, dict):
                        continue
                    cnt = target._clean_non_neg_int(row.get("count"))
                    if cnt is None or cnt <= 0:
                        continue
                    in_flight += cnt
                    routes.append(row)
        return {
            "in_flight_requests": in_flight,
            "requests_sampled_at": req_sampled_at,
            "today_cost_usd": cost_meta.get("today_cost_usd"),
            "cost_sampled_at": cost_meta.get("cost_sampled_at"),
            "routes": routes[:10],
        }

    target.register_source("book", "hardware", _collect_book_hw, timeout_sec=3.0, fresh_ttl_sec=20.0)
    target.register_source("book", "network", _collect_book_net, timeout_sec=3.0, fresh_ttl_sec=20.0)
    target.register_source("mini", "mini_probe", _collect_mini, timeout_sec=5.0, fresh_ttl_sec=25.0)
    target.register_source("fleet", "tasks", _collect_tasks_live, timeout_sec=3.0, fresh_ttl_sec=30.0)
    target.register_source("fleet", "gateway", _collect_gateway_live, timeout_sec=3.0, fresh_ttl_sec=30.0)
    return target
