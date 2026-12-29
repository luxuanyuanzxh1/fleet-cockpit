from __future__ import annotations

import datetime as dt
import math
import pathlib
import sqlite3
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import hardware_history  # noqa: E402


def _anchor_hour() -> dt.datetime:
    now = dt.datetime.now().replace(minute=0, second=0, microsecond=0)
    return now - dt.timedelta(hours=1)


def test_per_field_valid_counts_uplink_only_real_zero_and_non_finite(tmp_path: pathlib.Path) -> None:
    db_path = tmp_path / "hw.sqlite3"
    hour = _anchor_hour()
    hour_key = hour.strftime("%Y-%m-%d %H:00")

    assert hardware_history.record_sample(
        "book",
        cpu_pct=50.0,
        memory_pct=70.0,
        temperature_c=60.0,
        sampled_at=hour + dt.timedelta(seconds=10),
        db_path=db_path,
    )
    assert hardware_history.record_sample(
        "book",
        cpu_pct=None,
        memory_pct=None,
        temperature_c=62.0,
        sampled_at=hour + dt.timedelta(seconds=20),
        db_path=db_path,
    )
    assert hardware_history.record_sample(
        "book",
        up_bps=1024.0,
        down_bps=None,
        sampled_at=hour + dt.timedelta(seconds=30),
        db_path=db_path,
    )
    # Non-finite and negative/boolean inputs are ignored rather than corrupting averages.
    assert not hardware_history.record_sample(
        "book",
        cpu_pct=math.nan,
        memory_pct=math.inf,
        temperature_c=-math.inf,
        fan_rpm=-100.0,
        down_bps=-5.0,
        up_bps=True,
        sampled_at=hour + dt.timedelta(seconds=40),
        db_path=db_path,
    )

    res = hardware_history.query_history("book", "24h", db_path=db_path)
    assert res["ok"] is True
    assert res["legacy_precision"] is False
    pt = next(p for p in res["points"] if p["ts"] == hour_key)
    assert pt["samples"] == 3
    assert pt["cpu_pct"] == 50.0
    assert pt["memory_pct"] == 70.0
    assert pt["temperature_c"] == 61.0
    assert pt["up_kbps"] == 1.0
    assert pt["down_kbps"] is None

    # Real zero samples are valid and distinct from missing (None).
    zero_hour = hour - dt.timedelta(hours=1)
    zero_key = zero_hour.strftime("%Y-%m-%d %H:00")
    assert hardware_history.record_sample(
        "mini",
        cpu_pct=0.0,
        memory_pct=0.0,
        temperature_c=0.0,
        fan_rpm=0.0,
        down_bps=0.0,
        up_bps=0.0,
        sampled_at=zero_hour + dt.timedelta(seconds=5),
        db_path=db_path,
    )
    mini_res = hardware_history.query_history("mini", "24h", db_path=db_path)
    zero_pt = next(p for p in mini_res["points"] if p["ts"] == zero_key)
    assert zero_pt["samples"] == 1
    assert zero_pt["cpu_pct"] == 0.0
    assert zero_pt["memory_pct"] == 0.0
    assert zero_pt["temperature_c"] == 0.0
    assert zero_pt["fan_rpm"] == 0
    assert zero_pt["down_kbps"] == 0.0
    assert zero_pt["up_kbps"] == 0.0


def test_source_timestamp_dedup_and_weighted_daily_monthly_aggregation(tmp_path: pathlib.Path) -> None:
    db_path = tmp_path / "weighted.sqlite3"
    day = (dt.datetime.now() - dt.timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    day_key = day.strftime("%Y-%m-%d")
    month_key = day.strftime("%Y-%m")

    # Hour 10: 1 valid CPU sample = 80 (plus a duplicate of the exact same source timestamp)
    ts_dup = day + dt.timedelta(seconds=15)
    assert hardware_history.record_sample("book", cpu_pct=80.0, sampled_at=ts_dup, db_path=db_path) is True
    assert hardware_history.record_sample("book", cpu_pct=80.0, sampled_at=ts_dup, db_path=db_path) is False

    # Hour 11: 3 valid CPU samples = 40 each -> weighted average = (80 + 40*3) / 4 = 50.0 (not 60.0)
    for offset in (10, 20, 30):
        assert hardware_history.record_sample(
            "book",
            cpu_pct=40.0,
            sampled_at=day + dt.timedelta(hours=1, seconds=offset),
            db_path=db_path,
        )

    day_res = hardware_history.query_history("book", "7d", db_path=db_path)
    day_pt = next(p for p in day_res["points"] if p["ts"] == day_key)
    assert day_pt["samples"] == 4
    assert day_pt["cpu_pct"] == 50.0
    assert day_pt["cpu_max"] == 80.0

    year_res = hardware_history.query_history("book", "1y", db_path=db_path)
    month_pt = next(p for p in year_res["points"] if p["ts"] == month_key)
    assert month_pt["samples"] == 4
    assert month_pt["cpu_pct"] == 50.0


def test_legacy_hourly_bucket_preserves_precision_note_without_fabricating_counts(tmp_path: pathlib.Path) -> None:
    db_path = tmp_path / "legacy.sqlite3"
    hour = _anchor_hour()
    hour_key = hour.strftime("%Y-%m-%d %H:00")

    # Create a pre-migration legacy schema without cpu_cnt / mem_cnt.
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE hw_samples (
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
            CREATE TABLE hw_hourly (
                host TEXT NOT NULL,
                hour_key TEXT NOT NULL,
                samples INTEGER NOT NULL DEFAULT 0,
                cpu_sum REAL NOT NULL DEFAULT 0,
                cpu_max REAL,
                mem_sum REAL NOT NULL DEFAULT 0,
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
        conn.execute(
            """
            INSERT INTO hw_hourly (host, hour_key, samples, cpu_sum, cpu_max, mem_sum, temp_sum, temp_cnt, temp_max)
            VALUES (?, ?, 2, 50.0, 50.0, 70.0, 122.0, 2, 62.0)
            """,
            ("book", hour_key),
        )

    res = hardware_history.query_history("book", "24h", db_path=db_path)
    assert res["legacy_precision"] is True
    assert "precision_note" in res
    pt = next(p for p in res["points"] if p["ts"] == hour_key)
    assert pt["legacy_precision"] is True
    assert pt["cpu_pct"] == 25.0
    assert pt["memory_pct"] == 35.0
    assert pt["temperature_c"] == 61.0

    # New samples in a different hour use exact per-field counts.
    fresh_hour = hour - dt.timedelta(hours=1)
    fresh_key = fresh_hour.strftime("%Y-%m-%d %H:00")
    assert hardware_history.record_sample(
        "book", cpu_pct=60.0, temperature_c=55.0, sampled_at=fresh_hour + dt.timedelta(seconds=5), db_path=db_path
    )
    assert hardware_history.record_sample(
        "book", cpu_pct=None, temperature_c=57.0, sampled_at=fresh_hour + dt.timedelta(seconds=15), db_path=db_path
    )
    res2 = hardware_history.query_history("book", "24h", db_path=db_path)
    fresh_pt = next(p for p in res2["points"] if p["ts"] == fresh_key)
    assert fresh_pt.get("legacy_precision") is None
    assert fresh_pt["cpu_pct"] == 60.0
    assert fresh_pt["temperature_c"] == 56.0


def test_bounded_writer_handles_backlog_write_failure_gap_and_dedup_recovery(
    tmp_path: pathlib.Path, monkeypatch
) -> None:
    db_path = tmp_path / "writer.sqlite3"
    writer = hardware_history.HardwareHistoryWriter(
        db_path=db_path,
        max_queue_size=2,
        backlog_warn_ratio=0.5,
        enqueue_timeout_sec=0.01,
        retry_backoff_sec=0.01,
    )
    base = _anchor_hour()

    # Queue full & backlog alert (without starting consumer thread yet).
    s1 = hardware_history.build_sample("book", cpu_pct=10.0, sampled_at=base + dt.timedelta(seconds=1))
    s2 = hardware_history.build_sample("book", cpu_pct=20.0, sampled_at=base + dt.timedelta(seconds=2))
    s3 = hardware_history.build_sample("book", cpu_pct=30.0, sampled_at=base + dt.timedelta(seconds=3))
    assert s1 and s2 and s3
    assert writer.enqueue(s1, auto_start=False) is True
    assert writer.status()["backlog_alert"] is True
    assert writer.enqueue(s2, auto_start=False) is True
    assert writer.enqueue(s3, auto_start=False) is False
    st = writer.status()
    assert st["dropped_count"] == 1
    assert st["has_gap"] is True
    assert st["last_error"] == "history_queue_full"

    # Simulate temporary SQLite write failure during drain.
    real_connect = hardware_history._connect
    fail = {"on": True}

    def flaky_connect(path=None):
        if fail["on"]:
            raise sqlite3.OperationalError("database is locked")
        return real_connect(path)

    monkeypatch.setattr(hardware_history, "_connect", flaky_connect)
    writer.drain_once()
    st_fail = writer.status()
    assert st_fail["write_failures"] == 2
    assert st_fail["has_gap"] is True
    assert st_fail["persisted_count"] == 0
    assert st_fail["last_persisted_at"] is None

    # Recover DB and replay s1, s2, s3 plus a duplicate of s1 -> exactly 3 rows persisted, 0 duplicates.
    fail["on"] = False
    writer.start()
    try:
        assert writer.enqueue(s1) is True
        assert writer.enqueue(s2) is True
        assert writer.enqueue(s3) is True
        assert writer.enqueue(s1) is False  # duplicate skipped in memory
        assert writer.flush(timeout=3.0) is True
    finally:
        writer.stop(drain=True)

    st_ok = writer.status()
    assert st_ok["persisted_count"] == 3
    assert st_ok["duplicate_skipped"] >= 1
    assert st_ok["last_persisted_at"] is not None
    assert st_ok["last_error"] is None
    assert st_ok["has_gap"] is True  # gap history remains observable

    # Re-persisting s1 via a fresh writer still deduplicates at the SQLite layer.
    fresh_writer = hardware_history.HardwareHistoryWriter(db_path=db_path)
    assert fresh_writer.persist_direct(s1) is False
    live = hardware_history.query_history("book", "live", db_path=db_path)
    assert len(live["points"]) == 3


def test_same_timestamp_complementary_merge_and_restart_dedup(tmp_path):
    db_path = tmp_path / "hw_merge.sqlite3"
    ts = int(dt.datetime.now().replace(minute=15, second=20, microsecond=0).timestamp())
    hour_key = dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:00")

    writer = hardware_history.HardwareHistoryWriter(db_path=db_path)
    s_cpu = hardware_history.build_sample("book", cpu_pct=57.0, sampled_at=ts)
    s_up = hardware_history.build_sample("book", up_bps=1024.0, sampled_at=ts)
    s_both = hardware_history.build_sample("book", cpu_pct=57.0, up_bps=1024.0, sampled_at=ts)
    assert s_cpu is not None and s_up is not None and s_both is not None

    writer.start()
    try:
        assert writer.enqueue(s_cpu) is True
        assert writer.enqueue(s_up) is True
        # Re-sending already-recorded fields is skipped in memory.
        assert writer.enqueue(s_cpu) is False
        assert writer.enqueue(s_up) is False
        assert writer.enqueue(s_both) is False
        assert writer.flush(timeout=3.0) is True
    finally:
        writer.stop(drain=True)

    with sqlite3.connect(str(db_path)) as conn:
        row = conn.execute("SELECT COUNT(*), COUNT(cpu_pct), COUNT(up_kbps) FROM hw_samples WHERE host = 'book'").fetchone()
        assert row == (1, 1, 1)
        bucket = conn.execute(
            "SELECT samples, cpu_sum, cpu_cnt, up_sum, up_cnt FROM hw_hourly WHERE host = 'book' AND hour_key = ?",
            (hour_key,),
        ).fetchone()
        assert bucket == (1, 57.0, 1, 1.0, 1)

    # Simulate restart with a brand-new writer instance: duplicates must still be ignored,
    # while a new complementary field (memory_pct) merges without inflating samples/cpu_cnt/up_cnt.
    restarted = hardware_history.HardwareHistoryWriter(db_path=db_path)
    assert restarted.persist_direct(s_cpu) is False
    assert restarted.persist_direct(s_up) is False
    assert restarted.persist_direct(s_both) is False
    s_mem = hardware_history.build_sample("book", memory_pct=64.0, sampled_at=ts)
    assert s_mem is not None
    assert restarted.persist_direct(s_mem) is True
    assert restarted.persist_direct(s_mem) is False

    with sqlite3.connect(str(db_path)) as conn:
        row2 = conn.execute(
            "SELECT COUNT(*), COUNT(cpu_pct), COUNT(memory_pct), COUNT(up_kbps) FROM hw_samples WHERE host = 'book'"
        ).fetchone()
        assert row2 == (1, 1, 1, 1)
        bucket2 = conn.execute(
            "SELECT samples, cpu_sum, cpu_cnt, mem_sum, mem_cnt, up_sum, up_cnt FROM hw_hourly WHERE host = 'book' AND hour_key = ?",
            (hour_key,),
        ).fetchone()
        assert bucket2 == (1, 57.0, 1, 64.0, 1, 1.0, 1)


def test_complementary_merge_preserves_legacy_bucket_precision_note(tmp_path):
    db_path = tmp_path / "hw_legacy_merge.sqlite3"
    ts = int((dt.datetime.now() - dt.timedelta(hours=2)).replace(minute=10, second=0, microsecond=0).timestamp())
    hour_key = dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:00")
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE hw_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                host TEXT NOT NULL, ts_epoch REAL NOT NULL, ts_iso TEXT NOT NULL,
                cpu_pct REAL, memory_pct REAL, temperature_c REAL, fan_rpm REAL,
                down_kbps REAL, up_kbps REAL
            );
            CREATE TABLE hw_hourly (
                host TEXT NOT NULL, hour_key TEXT NOT NULL, samples INTEGER NOT NULL DEFAULT 0,
                cpu_sum REAL NOT NULL DEFAULT 0, cpu_max REAL, mem_sum REAL NOT NULL DEFAULT 0,
                temp_sum REAL NOT NULL DEFAULT 0, temp_cnt INTEGER NOT NULL DEFAULT 0, temp_max REAL,
                fan_sum REAL NOT NULL DEFAULT 0, fan_cnt INTEGER NOT NULL DEFAULT 0, fan_max REAL,
                down_sum REAL NOT NULL DEFAULT 0, down_cnt INTEGER NOT NULL DEFAULT 0,
                up_sum REAL NOT NULL DEFAULT 0, up_cnt INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (host, hour_key)
            );
            """
        )
        conn.execute(
            "INSERT INTO hw_hourly (host, hour_key, samples, cpu_sum, mem_sum) VALUES ('book', ?, 4, 200.0, 240.0)",
            (hour_key,),
        )

    writer = hardware_history.HardwareHistoryWriter(db_path=db_path)
    s1 = hardware_history.build_sample("book", cpu_pct=50.0, sampled_at=ts)
    s2 = hardware_history.build_sample("book", up_bps=2048.0, sampled_at=ts)
    assert s1 is not None and s2 is not None
    assert writer.persist_direct(s1) is True
    assert writer.persist_direct(s2) is True

    with sqlite3.connect(str(db_path)) as conn:
        legacy_row = conn.execute(
            "SELECT samples, cpu_cnt, mem_cnt, up_cnt FROM hw_hourly WHERE host = 'book' AND hour_key = ?",
            (hour_key,),
        ).fetchone()
        assert legacy_row == (5, None, None, 1)
    res = hardware_history.query_history("book", "24h", db_path=db_path)
    assert res.get("legacy_precision") is True
    assert res.get("precision_note") == hardware_history.LEGACY_PRECISION_NOTE
