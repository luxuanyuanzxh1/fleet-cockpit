"""Persistent SQLite time-series store for Dual-Mac hardware telemetry (live / hourly / daily / 1y).

Features a bounded single-writer queue, source-timestamp deduplication, per-field valid sample
counts, legacy hourly bucket precision preservation, and non-blocking write failure reporting.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import datetime as dt
import math
import pathlib
import queue
import sqlite3
import threading
import time
from typing import Any

from history_ranges import history_window

STATE_DIR = pathlib.Path(__file__).resolve().parent.parent / "state"
DB_PATH = STATE_DIR / "hardware_history.sqlite3"
VALID_HOSTS = ("book", "mini")
LEGACY_PRECISION_NOTE = "包含旧版小时桶（缺少单字段有效计数，按总样本数估算，未反推明细）"

_LOCK = threading.Lock()
_LAST_WRITE: dict[str, float] = {}
_INITIALIZED_PATHS: set[str] = set()
METRIC_FIELDS = ("cpu_pct", "memory_pct", "temperature_c", "fan_rpm", "down_kbps", "up_kbps")


@dataclass(frozen=True)
class HardwareSample:
    host: str
    ts_epoch: float
    ts_iso: str
    hour_key: str
    cpu_pct: float | None = None
    memory_pct: float | None = None
    temperature_c: float | None = None
    fan_rpm: float | None = None
    down_kbps: float | None = None
    up_kbps: float | None = None

    def present_fields(self) -> frozenset[str]:
        return frozenset(name for name in METRIC_FIELDS if getattr(self, name) is not None)


def _resolve_db_path(db_path: pathlib.Path | str | None = None) -> pathlib.Path:
    if db_path is not None:
        return pathlib.Path(db_path)
    return pathlib.Path(DB_PATH)


def _connect(db_path: pathlib.Path | str | None = None) -> sqlite3.Connection:
    target = _resolve_db_path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=5.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _ensure_schema(conn: sqlite3.Connection, db_key: str | None = None) -> None:
    if db_key and db_key in _INITIALIZED_PATHS:
        return
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS hw_samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            host TEXT NOT NULL,
            ts_epoch REAL NOT NULL,
            ts_iso TEXT NOT NULL,
            cpu_pct REAL,
            memory_pct REAL,
            temperature_c REAL,
            fan_rpm REAL,
            down_kbps REAL,
            up_kbps REAL
        );
        CREATE INDEX IF NOT EXISTS idx_hw_samples_host_ts ON hw_samples(host, ts_epoch);

        CREATE TABLE IF NOT EXISTS hw_hourly (
            host TEXT NOT NULL,
            hour_key TEXT NOT NULL,
            samples INTEGER NOT NULL DEFAULT 0,
            cpu_sum REAL NOT NULL DEFAULT 0,
            cpu_cnt INTEGER,
            cpu_max REAL,
            mem_sum REAL NOT NULL DEFAULT 0,
            mem_cnt INTEGER,
            temp_sum REAL NOT NULL DEFAULT 0,
            temp_cnt INTEGER NOT NULL DEFAULT 0,
            temp_max REAL,
            fan_sum REAL NOT NULL DEFAULT 0,
            fan_cnt INTEGER NOT NULL DEFAULT 0,
            fan_max REAL,
            down_sum REAL NOT NULL DEFAULT 0,
            down_cnt INTEGER NOT NULL DEFAULT 0,
            up_sum REAL NOT NULL DEFAULT 0,
            up_cnt INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (host, hour_key)
        );
        """
    )
    cols = {str(row[1]) for row in conn.execute("PRAGMA table_info(hw_hourly)").fetchall()}
    if "cpu_cnt" not in cols:
        conn.execute("ALTER TABLE hw_hourly ADD COLUMN cpu_cnt INTEGER")
    if "mem_cnt" not in cols:
        conn.execute("ALTER TABLE hw_hourly ADD COLUMN mem_cnt INTEGER")
    if db_key:
        _INITIALIZED_PATHS.add(db_key)


def _num(val: Any, *, allow_negative: bool = False) -> float | None:
    try:
        if val is None or isinstance(val, bool):
            return None
        parsed = float(val)
        if not math.isfinite(parsed):
            return None
        if not allow_negative and parsed < 0.0:
            return None
        return parsed
    except (TypeError, ValueError):
        return None


def _parse_sampled_at(sampled_at: Any) -> dt.datetime | None:
    if sampled_at is None:
        return dt.datetime.now()
    if isinstance(sampled_at, dt.datetime):
        parsed = sampled_at
    elif isinstance(sampled_at, bool):
        return None
    elif isinstance(sampled_at, (int, float)):
        val = float(sampled_at)
        if not math.isfinite(val) or val <= 0.0:
            return None
        try:
            parsed = dt.datetime.fromtimestamp(val)
        except (OverflowError, OSError, ValueError):
            return None
    elif isinstance(sampled_at, str):
        raw = sampled_at.strip()
        if not raw:
            return None
        try:
            if raw.endswith("Z"):
                raw = raw[:-1] + "+00:00"
            parsed = dt.datetime.fromisoformat(raw)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is not None:
        return parsed.astimezone().replace(tzinfo=None)
    return parsed


def build_sample(
    host: str,
    *,
    cpu_pct: Any = None,
    memory_pct: Any = None,
    temperature_c: Any = None,
    fan_rpm: Any = None,
    down_bps: Any = None,
    up_bps: Any = None,
    sampled_at: Any = None,
) -> HardwareSample | None:
    """Validate and normalize one observed hardware sample using its source timestamp."""
    if host not in VALID_HOSTS:
        return None
    sample_dt = _parse_sampled_at(sampled_at)
    if sample_dt is None:
        return None
    cpu = _num(cpu_pct)
    mem = _num(memory_pct)
    temp = _num(temperature_c, allow_negative=True)
    fan = _num(fan_rpm)
    down = _num(down_bps)
    up = _num(up_bps)
    down_k = down / 1024.0 if down is not None else None
    up_k = up / 1024.0 if up is not None else None
    if cpu is None and mem is None and temp is None and fan is None and down_k is None and up_k is None:
        return None
    ts_epoch = round(sample_dt.timestamp(), 3)
    return HardwareSample(
        host=host,
        ts_epoch=ts_epoch,
        ts_iso=sample_dt.strftime("%Y-%m-%d %H:%M:%S"),
        hour_key=sample_dt.strftime("%Y-%m-%d %H:00"),
        cpu_pct=cpu,
        memory_pct=mem,
        temperature_c=temp,
        fan_rpm=fan,
        down_kbps=down_k,
        up_kbps=up_k,
    )


def _persist_sample_conn(conn: sqlite3.Connection, sample: HardwareSample) -> bool:
    """Insert or complementarily merge one sample by (host, source ts_epoch). Returns False if duplicate."""
    existing = conn.execute(
        """
        SELECT id, cpu_pct, memory_pct, temperature_c, fan_rpm, down_kbps, up_kbps
        FROM hw_samples
        WHERE host = ? AND ts_epoch = ?
        ORDER BY id ASC
        LIMIT 1
        """,
        (sample.host, sample.ts_epoch),
    ).fetchone()
    if existing is not None:
        row_id, ex_cpu, ex_mem, ex_temp, ex_fan, ex_down, ex_up = existing
        delta_cpu = sample.cpu_pct if ex_cpu is None and sample.cpu_pct is not None else None
        delta_mem = sample.memory_pct if ex_mem is None and sample.memory_pct is not None else None
        delta_temp = sample.temperature_c if ex_temp is None and sample.temperature_c is not None else None
        delta_fan = sample.fan_rpm if ex_fan is None and sample.fan_rpm is not None else None
        delta_down = sample.down_kbps if ex_down is None and sample.down_kbps is not None else None
        delta_up = sample.up_kbps if ex_up is None and sample.up_kbps is not None else None
        if (
            delta_cpu is None
            and delta_mem is None
            and delta_temp is None
            and delta_fan is None
            and delta_down is None
            and delta_up is None
        ):
            return False
        conn.execute(
            """
            UPDATE hw_samples
            SET cpu_pct = COALESCE(cpu_pct, ?),
                memory_pct = COALESCE(memory_pct, ?),
                temperature_c = COALESCE(temperature_c, ?),
                fan_rpm = COALESCE(fan_rpm, ?),
                down_kbps = COALESCE(down_kbps, ?),
                up_kbps = COALESCE(up_kbps, ?)
            WHERE id = ?
            """,
            (delta_cpu, delta_mem, delta_temp, delta_fan, delta_down, delta_up, row_id),
        )
        conn.execute(
            """
            INSERT INTO hw_hourly (
                host, hour_key, samples,
                cpu_sum, cpu_cnt, cpu_max,
                mem_sum, mem_cnt,
                temp_sum, temp_cnt, temp_max,
                fan_sum, fan_cnt, fan_max,
                down_sum, down_cnt, up_sum, up_cnt
            )
            VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(host, hour_key) DO UPDATE SET
                cpu_sum = cpu_sum + COALESCE(excluded.cpu_sum, 0),
                cpu_cnt = CASE
                    WHEN cpu_cnt IS NULL THEN NULL
                    ELSE cpu_cnt + excluded.cpu_cnt
                END,
                cpu_max = CASE
                    WHEN excluded.cpu_max IS NULL THEN cpu_max
                    WHEN cpu_max IS NULL THEN excluded.cpu_max
                    ELSE MAX(cpu_max, excluded.cpu_max)
                END,
                mem_sum = mem_sum + COALESCE(excluded.mem_sum, 0),
                mem_cnt = CASE
                    WHEN mem_cnt IS NULL THEN NULL
                    ELSE mem_cnt + excluded.mem_cnt
                END,
                temp_sum = temp_sum + COALESCE(excluded.temp_sum, 0),
                temp_cnt = temp_cnt + excluded.temp_cnt,
                temp_max = CASE
                    WHEN excluded.temp_max IS NULL THEN temp_max
                    WHEN temp_max IS NULL THEN excluded.temp_max
                    ELSE MAX(temp_max, excluded.temp_max)
                END,
                fan_sum = fan_sum + COALESCE(excluded.fan_sum, 0),
                fan_cnt = fan_cnt + excluded.fan_cnt,
                fan_max = CASE
                    WHEN excluded.fan_max IS NULL THEN fan_max
                    WHEN fan_max IS NULL THEN excluded.fan_max
                    ELSE MAX(fan_max, excluded.fan_max)
                END,
                down_sum = down_sum + COALESCE(excluded.down_sum, 0),
                down_cnt = down_cnt + excluded.down_cnt,
                up_sum = up_sum + COALESCE(excluded.up_sum, 0),
                up_cnt = up_cnt + excluded.up_cnt
            """,
            (
                sample.host,
                sample.hour_key,
                delta_cpu if delta_cpu is not None else 0.0,
                1 if delta_cpu is not None else 0,
                delta_cpu,
                delta_mem if delta_mem is not None else 0.0,
                1 if delta_mem is not None else 0,
                delta_temp if delta_temp is not None else 0.0,
                1 if delta_temp is not None else 0,
                delta_temp,
                delta_fan if delta_fan is not None else 0.0,
                1 if delta_fan is not None else 0,
                delta_fan,
                delta_down if delta_down is not None else 0.0,
                1 if delta_down is not None else 0,
                delta_up if delta_up is not None else 0.0,
                1 if delta_up is not None else 0,
            ),
        )
        return True
    conn.execute(
        """
        INSERT INTO hw_samples (host, ts_epoch, ts_iso, cpu_pct, memory_pct, temperature_c, fan_rpm, down_kbps, up_kbps)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            sample.host,
            sample.ts_epoch,
            sample.ts_iso,
            sample.cpu_pct,
            sample.memory_pct,
            sample.temperature_c,
            sample.fan_rpm,
            sample.down_kbps,
            sample.up_kbps,
        ),
    )
    conn.execute(
        """
        INSERT INTO hw_hourly (
            host, hour_key, samples,
            cpu_sum, cpu_cnt, cpu_max,
            mem_sum, mem_cnt,
            temp_sum, temp_cnt, temp_max,
            fan_sum, fan_cnt, fan_max,
            down_sum, down_cnt, up_sum, up_cnt
        )
        VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(host, hour_key) DO UPDATE SET
            samples = samples + 1,
            cpu_sum = cpu_sum + COALESCE(excluded.cpu_sum, 0),
            cpu_cnt = CASE
                WHEN cpu_cnt IS NULL THEN NULL
                ELSE cpu_cnt + excluded.cpu_cnt
            END,
            cpu_max = CASE
                WHEN excluded.cpu_max IS NULL THEN cpu_max
                WHEN cpu_max IS NULL THEN excluded.cpu_max
                ELSE MAX(cpu_max, excluded.cpu_max)
            END,
            mem_sum = mem_sum + COALESCE(excluded.mem_sum, 0),
            mem_cnt = CASE
                WHEN mem_cnt IS NULL THEN NULL
                ELSE mem_cnt + excluded.mem_cnt
            END,
            temp_sum = temp_sum + COALESCE(excluded.temp_sum, 0),
            temp_cnt = temp_cnt + excluded.temp_cnt,
            temp_max = CASE
                WHEN excluded.temp_max IS NULL THEN temp_max
                WHEN temp_max IS NULL THEN excluded.temp_max
                ELSE MAX(temp_max, excluded.temp_max)
            END,
            fan_sum = fan_sum + COALESCE(excluded.fan_sum, 0),
            fan_cnt = fan_cnt + excluded.fan_cnt,
            fan_max = CASE
                WHEN excluded.fan_max IS NULL THEN fan_max
                WHEN fan_max IS NULL THEN excluded.fan_max
                ELSE MAX(fan_max, excluded.fan_max)
            END,
            down_sum = down_sum + COALESCE(excluded.down_sum, 0),
            down_cnt = down_cnt + excluded.down_cnt,
            up_sum = up_sum + COALESCE(excluded.up_sum, 0),
            up_cnt = up_cnt + excluded.up_cnt
        """,
        (
            sample.host,
            sample.hour_key,
            sample.cpu_pct if sample.cpu_pct is not None else 0.0,
            1 if sample.cpu_pct is not None else 0,
            sample.cpu_pct,
            sample.memory_pct if sample.memory_pct is not None else 0.0,
            1 if sample.memory_pct is not None else 0,
            sample.temperature_c if sample.temperature_c is not None else 0.0,
            1 if sample.temperature_c is not None else 0,
            sample.temperature_c,
            sample.fan_rpm if sample.fan_rpm is not None else 0.0,
            1 if sample.fan_rpm is not None else 0,
            sample.fan_rpm,
            sample.down_kbps if sample.down_kbps is not None else 0.0,
            1 if sample.down_kbps is not None else 0,
            sample.up_kbps if sample.up_kbps is not None else 0.0,
            1 if sample.up_kbps is not None else 0,
        ),
    )
    if int(sample.ts_epoch) % 120 == 0:
        conn.execute("DELETE FROM hw_samples WHERE ts_epoch < ?", (sample.ts_epoch - 48 * 3600,))
    return True


class HardwareHistoryWriter:
    """Single-writer bounded queue that persists hardware samples without blocking callers."""

    def __init__(
        self,
        *,
        db_path: pathlib.Path | str | None = None,
        max_queue_size: int = 256,
        backlog_warn_ratio: float = 0.75,
        enqueue_timeout_sec: float = 0.05,
        retry_backoff_sec: float = 0.25,
    ) -> None:
        self._explicit_db_path = pathlib.Path(db_path) if db_path is not None else None
        self._capacity = max(1, int(max_queue_size))
        self._backlog_threshold = max(1, int(math.ceil(self._capacity * backlog_warn_ratio)))
        self._enqueue_timeout = max(0.0, float(enqueue_timeout_sec))
        self._retry_backoff_sec = max(0.01, float(retry_backoff_sec))
        self._queue: queue.Queue[HardwareSample | None] = queue.Queue(maxsize=self._capacity)
        self._state_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._recent_fields: dict[str, dict[float, set[str]]] = {host: {} for host in VALID_HOSTS}
        self._recent_order: dict[str, deque[float]] = {host: deque() for host in VALID_HOSTS}
        self._persisted_count = 0
        self._duplicate_skipped = 0
        self._dropped_count = 0
        self._write_failures = 0
        self._gap_count = 0
        self._has_gap = False
        self._last_persisted_at: str | None = None
        self._last_error: str | None = None
        self._last_error_at: str | None = None
        self._last_source_ts: dict[str, float] = {}

    def _db_path(self) -> pathlib.Path:
        return self._explicit_db_path if self._explicit_db_path is not None else _resolve_db_path(None)

    def start(self) -> None:
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="cockpit-hw-history-writer",
                daemon=True,
            )
            self._thread.start()

    def stop(self, *, drain: bool = True, timeout: float = 5.0) -> None:
        with self._state_lock:
            thread = self._thread
        if thread is None or not thread.is_alive():
            return
        if not drain:
            self._stop_event.set()
        try:
            self._queue.put(None, timeout=min(timeout, 0.5))
        except queue.Full:
            self._stop_event.set()
        thread.join(timeout=timeout)
        with self._state_lock:
            if self._thread is thread and not thread.is_alive():
                self._thread = None

    def _claim_source_fields(self, host: str, ts_epoch: float, fields: frozenset[str]) -> frozenset[str]:
        seen_map = self._recent_fields[host]
        existing = seen_map.get(ts_epoch)
        if existing is None:
            existing = set()
            seen_map[ts_epoch] = existing
            order = self._recent_order[host]
            order.append(ts_epoch)
            while len(order) > 512:
                oldest = order.popleft()
                seen_map.pop(oldest, None)
        newly_claimed = frozenset(fields - existing)
        if newly_claimed:
            existing.update(newly_claimed)
        self._last_source_ts[host] = max(self._last_source_ts.get(host, 0.0), ts_epoch)
        return newly_claimed

    def _forget_source_fields(self, host: str, ts_epoch: float, fields: frozenset[str]) -> None:
        seen_map = self._recent_fields[host]
        existing = seen_map.get(ts_epoch)
        if existing is None:
            return
        existing.difference_update(fields)
        if not existing:
            seen_map.pop(ts_epoch, None)

    def enqueue(
        self,
        sample: HardwareSample,
        *,
        timeout: float | None = None,
        auto_start: bool = True,
    ) -> bool:
        if auto_start:
            self.start()
        incoming_fields = sample.present_fields()
        if not incoming_fields:
            return False
        with self._state_lock:
            claimed = self._claim_source_fields(sample.host, sample.ts_epoch, incoming_fields)
            if not claimed:
                self._duplicate_skipped += 1
                return False
        wait_timeout = self._enqueue_timeout if timeout is None else max(0.0, float(timeout))
        try:
            self._queue.put(sample, timeout=wait_timeout)
            return True
        except queue.Full:
            with self._state_lock:
                self._forget_source_fields(sample.host, sample.ts_epoch, claimed)
                self._dropped_count += 1
                self._gap_count += 1
                self._has_gap = True
                self._last_error = "history_queue_full"
                self._last_error_at = dt.datetime.now().astimezone().isoformat(timespec="seconds")
            return False

    def persist_direct(self, sample: HardwareSample) -> bool:
        """Persist a single sample synchronously through the writer's error/gap accounting."""
        target = self._db_path()
        db_key = str(target.resolve())
        incoming_fields = sample.present_fields()
        try:
            with _LOCK:
                with _connect(target) as conn:
                    _ensure_schema(conn, db_key)
                    inserted = _persist_sample_conn(conn, sample)
        except (sqlite3.Error, OSError) as exc:
            with self._state_lock:
                self._forget_source_fields(sample.host, sample.ts_epoch, incoming_fields)
                self._write_failures += 1
                self._gap_count += 1
                self._has_gap = True
                self._last_error = f"{type(exc).__name__}: {exc}"
                self._last_error_at = dt.datetime.now().astimezone().isoformat(timespec="seconds")
            return False
        with self._state_lock:
            self._claim_source_fields(sample.host, sample.ts_epoch, incoming_fields)
            if inserted:
                self._persisted_count += 1
                self._last_persisted_at = dt.datetime.now().astimezone().isoformat(timespec="seconds")
                self._last_error = None
            else:
                self._duplicate_skipped += 1
        return inserted

    def drain_once(self) -> int:
        """Process all currently queued samples synchronously (useful for tests/shutdown)."""
        processed = 0
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                if item is None:
                    break
                self.persist_direct(item)
                processed += 1
            finally:
                self._queue.task_done()
        return processed

    def flush(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.05, float(timeout))
        while time.monotonic() < deadline:
            if self._queue.unfinished_tasks == 0:
                return True
            time.sleep(0.01)
        return self._queue.unfinished_tasks == 0

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                if item is None:
                    break
                ok = self.persist_direct(item)
                if not ok:
                    time.sleep(self._retry_backoff_sec)
            finally:
                self._queue.task_done()

    def status(self) -> dict[str, Any]:
        depth = self._queue.qsize()
        with self._state_lock:
            return {
                "ok": self._last_error is None and depth < self._backlog_threshold,
                "queue_depth": depth,
                "queue_capacity": self._capacity,
                "backlog_alert": depth >= self._backlog_threshold,
                "persisted_count": self._persisted_count,
                "duplicate_skipped": self._duplicate_skipped,
                "dropped_count": self._dropped_count,
                "write_failures": self._write_failures,
                "has_gap": self._has_gap,
                "gap_count": self._gap_count,
                "last_persisted_at": self._last_persisted_at,
                "last_error": self._last_error,
                "last_error_at": self._last_error_at,
            }


WRITER = HardwareHistoryWriter()


def get_writer_status() -> dict[str, Any]:
    return WRITER.status()


def enqueue_sample(
    host: str,
    *,
    cpu_pct: Any = None,
    memory_pct: Any = None,
    temperature_c: Any = None,
    fan_rpm: Any = None,
    down_bps: Any = None,
    up_bps: Any = None,
    sampled_at: Any = None,
    writer: HardwareHistoryWriter | None = None,
    timeout: float | None = None,
    auto_start: bool = True,
) -> bool:
    """Validate and submit one observed sample to the single history writer queue."""
    sample = build_sample(
        host,
        cpu_pct=cpu_pct,
        memory_pct=memory_pct,
        temperature_c=temperature_c,
        fan_rpm=fan_rpm,
        down_bps=down_bps,
        up_bps=up_bps,
        sampled_at=sampled_at,
    )
    if sample is None:
        return False
    target_writer = writer if writer is not None else WRITER
    return target_writer.enqueue(sample, timeout=timeout, auto_start=auto_start)


def record_sample(
    host: str,
    *,
    cpu_pct: Any = None,
    memory_pct: Any = None,
    temperature_c: Any = None,
    fan_rpm: Any = None,
    down_bps: Any = None,
    up_bps: Any = None,
    sampled_at: Any = None,
    min_interval_sec: float | None = None,
    db_path: pathlib.Path | str | None = None,
    writer: HardwareHistoryWriter | None = None,
) -> bool:
    """Persist one observed hardware sample and roll it into the permanent hourly bucket."""
    sample = build_sample(
        host,
        cpu_pct=cpu_pct,
        memory_pct=memory_pct,
        temperature_c=temperature_c,
        fan_rpm=fan_rpm,
        down_bps=down_bps,
        up_bps=up_bps,
        sampled_at=sampled_at,
    )
    if sample is None:
        return False

    effective_interval = (0.0 if sampled_at is not None else 2.0) if min_interval_sec is None else max(0.0, min_interval_sec)
    if effective_interval > 0.0:
        now_mono = time.monotonic()
        with _LOCK:
            if now_mono - _LAST_WRITE.get(host, 0.0) < effective_interval:
                return False
            _LAST_WRITE[host] = now_mono

    if writer is not None:
        return writer.persist_direct(sample)
    if db_path is not None:
        return HardwareHistoryWriter(db_path=db_path).persist_direct(sample)
    return WRITER.persist_direct(sample)


def query_history(
    host: str,
    period: str = "24h",
    start: str = "",
    end: str = "",
    *,
    db_path: pathlib.Path | str | None = None,
) -> dict[str, Any]:
    """Query persistent hardware history for live / 24h (hourly) / 7d / 30d / 90d / 1y."""
    if host not in VALID_HOSTS:
        raise ValueError("invalid host")
    target = _resolve_db_path(db_path)
    db_key = str(target.resolve())
    with _LOCK:
        with _connect(target) as conn:
            _ensure_schema(conn, db_key)
            oldest_row = conn.execute(
                "SELECT MIN(hour_key) FROM hw_hourly WHERE host = ?",
                (host,),
            ).fetchone()
            available_from = oldest_row[0] if oldest_row and oldest_row[0] else None

            if period == "live":
                rows = conn.execute(
                    """
                    SELECT ts_iso, cpu_pct, memory_pct, temperature_c, fan_rpm, down_kbps, up_kbps
                    FROM hw_samples
                    WHERE host = ?
                    ORDER BY ts_epoch DESC
                    LIMIT 60
                    """,
                    (host,),
                ).fetchall()
                rows.reverse()
                points = [
                    {
                        "ts": r[0],
                        "cpu_pct": round(r[1], 1) if r[1] is not None else None,
                        "memory_pct": round(r[2], 1) if r[2] is not None else None,
                        "temperature_c": round(r[3], 1) if r[3] is not None else None,
                        "fan_rpm": round(r[4]) if r[4] is not None else None,
                        "down_kbps": round(r[5], 1) if r[5] is not None else None,
                        "up_kbps": round(r[6], 1) if r[6] is not None else None,
                    }
                    for r in rows
                ]
                return {
                    "ok": True,
                    "host": host,
                    "period": "live",
                    "bucket": "sample",
                    "available_from": available_from,
                    "points": points,
                }

            window = history_window(period, start, end)
            lower = window.start.strftime("%Y-%m-%d %H:00")
            upper = window.stop.strftime("%Y-%m-%d %H:00")
            length = 16 if window.bucket == "hour" else 10 if window.bucket == "day" else 7
            rows = conn.execute(
                """
                SELECT
                    substr(hour_key, 1, ?) AS b,
                    SUM(samples),
                    SUM(cpu_sum),
                    SUM(COALESCE(cpu_cnt, 0)),
                    SUM(CASE WHEN cpu_cnt IS NULL AND samples > 0 THEN 1 ELSE 0 END),
                    MAX(cpu_max),
                    SUM(mem_sum),
                    SUM(COALESCE(mem_cnt, 0)),
                    SUM(CASE WHEN mem_cnt IS NULL AND samples > 0 THEN 1 ELSE 0 END),
                    SUM(temp_sum),
                    SUM(temp_cnt),
                    MAX(temp_max),
                    SUM(fan_sum),
                    SUM(fan_cnt),
                    MAX(fan_max),
                    SUM(down_sum),
                    SUM(down_cnt),
                    SUM(up_sum),
                    SUM(up_cnt)
                FROM hw_hourly
                WHERE host = ? AND hour_key >= ? AND hour_key < ?
                GROUP BY b
                """,
                (length, host, lower, upper),
            ).fetchall()
            by_key: dict[str, dict[str, Any]] = {}
            any_legacy_precision = False
            for r in rows:
                key = str(r[0])
                cnt = int(r[1] or 0)
                cpu_cnt = int(r[3] or 0)
                cpu_legacy = int(r[4] or 0) > 0
                mem_cnt = int(r[7] or 0)
                mem_legacy = int(r[8] or 0) > 0
                t_cnt = int(r[10] or 0)
                f_cnt = int(r[13] or 0)
                d_cnt = int(r[16] or 0)
                u_cnt = int(r[18] or 0)
                point_legacy = cpu_legacy or mem_legacy
                if point_legacy:
                    any_legacy_precision = True
                cpu_avg = (
                    round(float(r[2]) / cnt, 1)
                    if cpu_legacy and cnt > 0
                    else (round(float(r[2]) / cpu_cnt, 1) if cpu_cnt > 0 else None)
                )
                mem_avg = (
                    round(float(r[6]) / cnt, 1)
                    if mem_legacy and cnt > 0
                    else (round(float(r[6]) / mem_cnt, 1) if mem_cnt > 0 else None)
                )
                entry: dict[str, Any] = {
                    "ts": key,
                    "samples": cnt,
                    "cpu_pct": cpu_avg,
                    "cpu_max": round(float(r[5]), 1) if r[5] is not None else None,
                    "memory_pct": mem_avg,
                    "temperature_c": round(float(r[9]) / t_cnt, 1) if t_cnt > 0 else None,
                    "temp_max": round(float(r[11]), 1) if r[11] is not None else None,
                    "fan_rpm": round(float(r[12]) / f_cnt) if f_cnt > 0 else None,
                    "fan_max": round(float(r[14])) if r[14] is not None else None,
                    "down_kbps": round(float(r[15]) / d_cnt, 1) if d_cnt > 0 else None,
                    "up_kbps": round(float(r[17]) / u_cnt, 1) if u_cnt > 0 else None,
                }
                if point_legacy:
                    entry["legacy_precision"] = True
                by_key[key] = entry
            points = [
                by_key.get(
                    k,
                    {
                        "ts": k,
                        "samples": 0,
                        "cpu_pct": None,
                        "cpu_max": None,
                        "memory_pct": None,
                        "temperature_c": None,
                        "temp_max": None,
                        "fan_rpm": None,
                        "fan_max": None,
                        "down_kbps": None,
                        "up_kbps": None,
                    },
                )
                for k in window.keys()
            ]
            result: dict[str, Any] = {
                "ok": True,
                "host": host,
                "period": period,
                **window.metadata(),
                "available_from": available_from,
                "legacy_precision": any_legacy_precision,
                "points": points,
            }
            if any_legacy_precision:
                result["precision_note"] = LEGACY_PRECISION_NOTE
            return result
