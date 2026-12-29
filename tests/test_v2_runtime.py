from __future__ import annotations

import datetime as dt
import io
import json
import pathlib
import sqlite3
import sys
import threading
import time
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import backend_contracts  # noqa: E402
import hardware_history  # noqa: E402
import server  # noqa: E402
import v2_runtime  # noqa: E402


def test_zero_one_four_windows_record_1_to_1_without_duplicates_or_offline_fabrication(tmp_path: pathlib.Path) -> None:
    db_path = tmp_path / "coord.sqlite3"
    writer = hardware_history.HardwareHistoryWriter(db_path=db_path)
    base_wall = dt.datetime.now().replace(minute=0, second=0, microsecond=0).timestamp()
    clock = {"mono": 100.0, "wall": base_wall}
    rt = v2_runtime.CockpitV2Runtime(
        history_writer=writer,
        detail_interval_sec=2.0,
        background_interval_sec=8.0,
        clock_mono=lambda: clock["mono"],
        clock_wall=lambda: clock["wall"],
    )
    try:
        # Zero windows still records background samples 1:1; 1 or 4 windows never duplicate samples.
        for window_count, step in ((0, 1), (1, 2), (4, 3)):
            rt.set_active_windows(window_count)
            sample_ts = base_wall + step * 10
            payload = {
                "online": True,
                "probe_readable": True,
                "ssh_available": True,
                "cpu_pct": 10.0 * step,
                "memory_pct": 40.0 + step,
                "temperature_c": 55.0 + step,
                "down_bps": 2048.0 * step,
                "up_bps": 1024.0 * step,
                "sampled_at": sample_ts,
            }
            assert rt.ingest_hardware_sample("book", payload) is True
            # Re-sending the same source sample (e.g. from multiple windows) produces 0 duplicate writes.
            for _ in range(max(1, window_count)):
                assert rt.ingest_hardware_sample("book", payload) is False

        # Offline / sleeping Mini must never fabricate history rows.
        assert rt.ingest_hardware_sample("mini", {"online": False, "probe_readable": False}) is False

        assert writer.flush(timeout=3.0) is True
        book_live = hardware_history.query_history("book", "live", db_path=db_path)
        mini_live = hardware_history.query_history("mini", "live", db_path=db_path)
        assert len(book_live["points"]) == 3
        assert len(mini_live["points"]) == 0

        # Detail focus switches interval 8s -> 2s -> 8s without multiplying tasks.
        assert rt.current_interval() == 8.0
        rt.note_detail_focus(ttl_sec=12.0)
        assert rt.current_interval() == 2.0
        clock["mono"] += 13.0
        assert rt.current_interval() == 8.0
    finally:
        rt.stop(drain_history=True)


def test_sustained_source_timeout_and_error_backoff_saturate_then_recover(tmp_path: pathlib.Path) -> None:
    writer = hardware_history.HardwareHistoryWriter(db_path=tmp_path / "persistent.sqlite3")
    rt = v2_runtime.CockpitV2Runtime(history_writer=writer, clock_mono=lambda: 12.0)
    gate = threading.Event()

    def fail() -> None:
        raise TimeoutError("offline")

    try:
        rt.register_source("mini", "mini_probe", fail, timeout_sec=0.05, base_backoff_sec=2.0, max_backoff_sec=30.0)
        spec = rt._sources[("mini", "mini_probe")]
        for failures, delay in ((0, 2), (1, 4), (4, 30), (1024, 30), (999999, 30)):
            spec.consecutive_failures = failures
            assert rt.run_source_now("mini", "mini_probe")
            assert spec.next_due_mono == 12.0 + delay
            assert not spec.in_flight and spec.consecutive_failures == failures + 1
        spec.collector = lambda: gate.wait(1.5) and {}
        assert rt.run_source_now("mini", "mini_probe")
        assert spec.next_due_mono == 42.0 and spec.in_flight
        assert not rt.run_source_now("mini", "mini_probe")
        gate.set()
        deadline = time.monotonic() + 1
        while spec.in_flight and time.monotonic() < deadline:
            time.sleep(0.005)
        spec.collector = lambda: {"_pending": True}
        assert rt.run_source_now("mini", "mini_probe")
        assert spec.consecutive_failures == 0 and spec.last_error is None and not spec.in_flight
    finally:
        gate.set()
        rt.stop()


def test_single_in_flight_slow_source_timeout_backoff_link_isolation_and_thermal_guard(tmp_path: pathlib.Path) -> None:
    db_path = tmp_path / "slow.sqlite3"
    writer = hardware_history.HardwareHistoryWriter(db_path=db_path)
    now_wall = time.time()
    clock = {"mono": 50.0, "wall": now_wall}
    rt = v2_runtime.CockpitV2Runtime(
        history_writer=writer,
        clock_mono=lambda: clock["mono"],
        clock_wall=lambda: clock["wall"],
    )
    gate = threading.Event()

    def slow_collector() -> dict[str, Any]:
        gate.wait(timeout=0.5)
        return {"online": True, "cpu_pct": 12.0}

    def fast_mini_collector() -> dict[str, Any]:
        return {
            "online": True,
            "probe_readable": False,
            "ssh_available": True,
            "cpu_pct": 33.0,
            "temperature_c": None,
            "links": {
                "thunderbolt": {"status": "down", "latency_ms": None, "detail": "雷雳断开"},
                "tailscale": {"status": "ok", "latency_ms": 8, "detail": "Tailscale 正常"},
            },
            "sampled_at": clock["wall"],
        }

    rt.register_source("book", "hardware", slow_collector, timeout_sec=0.08, base_backoff_sec=3.0)
    rt.register_source("mini", "mini_probe", fast_mini_collector, timeout_sec=1.0, fresh_ttl_sec=10.0)
    try:
        launched_first = rt.poll_due_sources(force=True)
        assert ("book", "hardware") in launched_first
        assert ("mini", "mini_probe") in launched_first
        # Immediate second poll while slow book source is still in-flight must NOT double-launch it.
        launched_second = rt.poll_due_sources(force=True)
        assert ("book", "hardware") not in launched_second

        time.sleep(0.18)
        gate.set()
        assert writer.flush(timeout=3.0) is True

        summary = rt.get_summary()
        mini = summary["devices"]["mini"]
        assert mini["metrics"]["cpu_pct"]["value"] == 33.0
        assert mini["metrics"]["cpu_pct"]["state"] == "fresh"
        # Missing temperature triggers conservative thermal hold.
        assert mini["thermal_guard"]["temperature_confirmed"] is False
        assert mini["thermal_guard"]["thermal_policy"] == "conservative_hold"
        # Reachability keeps online, probe_readable, ssh_available distinct.
        assert mini["reachability"]["device_online"] is True
        assert mini["reachability"]["probe_readable"] is False
        assert mini["reachability"]["ssh_available"] is True

        # Single-path anomalies never trigger Hermes auto-dispatch.
        incidents = {inc["id"]: inc for inc in summary["incidents"]}
        assert "link:mini:thunderbolt" in incidents
        assert incidents["link:mini:thunderbolt"]["auto_dispatch_hermes"] is False
        assert "probe:mini:http" in incidents
        assert incidents["probe:mini:http"]["auto_dispatch_hermes"] is False
        assert "source:book:hardware" in incidents
        assert incidents["source:book:hardware"]["auto_dispatch_hermes"] is False

        # Verify freshness expiry transitions fresh -> stale without waiting for another sample.
        clock["wall"] += 15.0
        expired_summary = rt.get_summary()
        assert expired_summary["devices"]["mini"]["metrics"]["cpu_pct"]["state"] == "stale"

        # Cross-host future clock skew marks pending / verification note.
        rt.ingest_hardware_sample(
            "mini",
            {"online": True, "cpu_pct": 20.0, "sampled_at": clock["wall"] + 120.0},
            persist_history=False,
        )
        skew_sig = rt.get_summary()["devices"]["mini"]["metrics"]["cpu_pct"]
        assert skew_sig["state"] == "pending"
        assert skew_sig.get("clock_skew") is True
    finally:
        gate.set()
        rt.stop(drain_history=True)


def test_stream_broker_cursor_replay_last_event_id_telemetry_coalescing_and_resync() -> None:
    broker = v2_runtime.EventStreamBroker(epoch="e-test-1", retention=8)

    # Publish 3 reliable changes and interleaved telemetry.
    c1 = broker.publish_reliable("change", {"kind": "tasks_updated", "n": 1})
    t1 = broker.publish_telemetry({"host": "book", "cpu": 10})
    c2 = broker.publish_reliable("action", {"action": {"op_id": "op-1"}})
    c3 = broker.publish_reliable("change", {"kind": "gateway_updated", "n": 3})

    assert c1.cursor == 1 and c1.event_id == "e-test-1:1"
    assert c2.cursor == 2 and c2.event == "action"
    assert c3.cursor == 3 and c3.event == "change"
    assert t1.event_id is None and t1.sample_seq == 1
    assert broker.state() == ("e-test-1", 3, 1)  # telemetry never alters reliable cursor

    # Last-Event-ID takes precedence over query `after`.
    sub_resume, initial = broker.subscribe(last_event_id="e-test-1:1", after="0")
    assert [env.cursor for env in initial] == [2, 3]
    broker.unsubscribe(sub_resume)

    # Epoch mismatch triggers single resync event.
    sub_epoch, init_epoch = broker.subscribe(last_event_id="e-old-0:1")
    assert len(init_epoch) == 1 and init_epoch[0].event == "resync"
    assert init_epoch[0].data["reason"] == "epoch_changed"
    broker.unsubscribe(sub_epoch)

    # Overflow retention window (>8 events) -> old cursor triggers single resync.
    for idx in range(10):
        broker.publish_reliable("change", {"kind": "tasks_updated", "n": idx + 10})
    sub_evicted, init_evicted = broker.subscribe(after="1")
    assert len(init_evicted) == 1 and init_evicted[0].event == "resync"
    assert init_evicted[0].data["reason"] == "cursor_evicted"
    broker.unsubscribe(sub_evicted)

    # Slow subscriber coalesces 50 telemetry frames into the latest frame without stalling fast subscriber.
    slow_sub, _ = broker.subscribe()
    fast_sub, _ = broker.subscribe()
    for seq in range(50):
        broker.publish_telemetry({"host": "book", "val": seq})
    latest_for_slow = slow_sub.next_event(timeout=0.5)
    assert latest_for_slow is not None
    assert latest_for_slow.event == "telemetry"
    assert latest_for_slow.data["val"] == 49
    assert slow_sub.next_event(timeout=0.05) is None
    latest_for_fast = fast_sub.next_event(timeout=0.5)
    assert latest_for_fast is not None and latest_for_fast.data["val"] == 49
    broker.unsubscribe(slow_sub)
    broker.unsubscribe(fast_sub)


def test_b1r1_regressions_source_ts_monotonic_stale_thermal_skew_and_single_flight(tmp_path: pathlib.Path) -> None:
    db_path = tmp_path / "b1r1.sqlite3"
    writer = hardware_history.HardwareHistoryWriter(db_path=db_path)
    now = [time.time()]
    rt = v2_runtime.CockpitV2Runtime(
        history_writer=writer,
        clock_wall=lambda: now[0],
        background_interval_sec=0.1,
        detail_interval_sec=0.05,
    )
    gate = threading.Event()
    tracker = {"busy": 0, "peak": 0, "fast": 0}
    lock = threading.Lock()

    def slow() -> dict[str, Any]:
        with lock:
            tracker["busy"] += 1
            tracker["peak"] = max(tracker["peak"], tracker["busy"])
        gate.wait(0.6)
        with lock:
            tracker["busy"] -= 1
        return {"sampled_at": now[0], "cpu_pct": 15.0}

    def fast() -> dict[str, Any]:
        tracker["fast"] += 1
        return {"sampled_at": now[0], "cpu_pct": 20.0}

    try:
        # Missing source timestamp never fabricates history.
        assert rt.ingest_hardware_sample("mini", {"online": True, "cpu_pct": 90.0}) is False
        # Monotonic source time prevents stale overwrite.
        assert rt.ingest_hardware_sample(
            "book", {"online": True, "sampled_at": now[0], "cpu_pct": 9.0, "temperature_c": 63.0}
        ) is True
        assert rt.ingest_hardware_sample(
            "book", {"online": True, "sampled_at": now[0] - 8.0, "cpu_pct": 40.0}
        ) is False
        assert rt.get_summary()["devices"]["book"]["metrics"]["cpu_pct"]["value"] == 9.0
        # Expired temperature forces conservative thermal hold.
        now[0] += 40.0
        book_after = rt.get_summary()["devices"]["book"]
        assert book_after["metrics"]["temperature_c"]["state"] == "stale"
        assert book_after["thermal_guard"]["temperature_confirmed"] is False
        assert book_after["thermal_guard"]["thermal_policy"] == "conservative_hold"
        # Future clock skew (+600s) marks pending without persisting to history.
        assert rt.ingest_hardware_sample("mini", {"sampled_at": now[0] + 600.0, "cpu_pct": 77.0}) is False
        mini_cpu = rt.get_summary()["devices"]["mini"]["metrics"]["cpu_pct"]
        assert mini_cpu["state"] == "pending" and mini_cpu.get("clock_skew") is True
        assert writer.flush(timeout=3.0) is True
        assert len(hardware_history.query_history("mini", "live", db_path=db_path)["points"]) == 0

        # Slow blocked source never exceeds peak=1 while fast source continues.
        rt.register_source("mini", "mini_probe", slow, timeout_sec=0.08, base_backoff_sec=0.1, max_backoff_sec=0.2)
        rt.register_source("book", "hardware", fast, timeout_sec=0.5)
        rt.start()
        time.sleep(0.55)
        assert tracker["peak"] == 1
        assert tracker["fast"] >= 3
    finally:
        gate.set()
        rt.stop(drain_history=True)


def test_wire_default_sources_separates_timestamps_keeps_unknown_links_and_reads_cached_projections(
    tmp_path: pathlib.Path, monkeypatch
) -> None:
    import collectors
    import mini_probe

    db_path = tmp_path / "wired.sqlite3"
    writer = hardware_history.HardwareHistoryWriter(db_path=db_path)
    base_wall = dt.datetime.now().replace(minute=0, second=0, microsecond=0).timestamp() + 30.0
    rt = v2_runtime.CockpitV2Runtime(history_writer=writer, clock_wall=lambda: base_wall + 10.0)

    monkeypatch.setattr(
        mini_probe,
        "peek_hardware",
        lambda: {
            "cpu_pct": 24.0,
            "memory_pct": 62.0,
            "temperature_c": 58.0,
            "cpu_sampled_at": base_wall,
            "memory_sampled_at": base_wall,
            "sensor_sampled_at": base_wall - 2.0,
        },
    )
    monkeypatch.setattr(
        mini_probe,
        "peek_network_and_wifi",
        lambda: {"down_bps": 4096.0, "up_bps": 1024.0, "counter_sample_at": None},
    )
    monkeypatch.setattr(
        collectors,
        "fetch_mini_snapshot",
        lambda: {
            "ok": True,
            "online": True,
            "probe_transport": "tailscale",
            "probe_latency_ms": 9,
            "hardware": {"cpu_pct": 18.0, "cpu_sampled_at": base_wall, "sampled_at": base_wall},
            "network": {"down_bps": 2048.0, "counter_sample_at": None},
        },
    )
    monkeypatch.setitem(
        collectors._CACHE,
        "overview_brief",
        (
            time.monotonic(),
            {
                "ts": dt.datetime.fromtimestamp(base_wall).astimezone().isoformat(timespec="seconds"),
                "pending_approvals": 1,
                "automations_summary": {"abnormal_count": 0},
                "magpie_today": {"total_cost_usd": 0.42},
            },
        ),
    )
    monkeypatch.setitem(
        collectors._CACHE,
        "ai_live_activity",
        (
            time.monotonic(),
            {
                "observed_at": dt.datetime.fromtimestamp(base_wall).astimezone().isoformat(timespec="seconds"),
                "client_tasks": [{"app_type": "codex", "count": 2}],
                "routes": [{"app_type": "codex", "provider_id": "codex", "model": "gpt", "count": 1}],
            },
        ),
    )

    try:
        v2_runtime.wire_default_sources(rt)
        for dev, name in (("book", "hardware"), ("book", "network"), ("mini", "mini_probe"), ("fleet", "tasks"), ("fleet", "gateway")):
            assert rt.run_source_now(dev, name) is True
        assert writer.flush(timeout=3.0) is True

        summary = rt.get_summary()
        assert backend_contracts.validate_v2_summary_contract(summary)["ok"] is True
        # Hardware timestamp must NEVER refresh network when network counter_sample_at is missing.
        assert summary["devices"]["book"]["metrics"]["cpu_pct"]["value"] == 24.0
        assert summary["devices"]["book"]["metrics"]["down_kbps"]["state"] == "pending"
        assert summary["devices"]["mini"]["metrics"]["cpu_pct"]["value"] == 18.0
        assert summary["devices"]["mini"]["metrics"]["down_kbps"]["state"] == "pending"
        # Unprobed thunderbolt link and SSH must stay unknown / None rather than inferred available.
        mini_reach = summary["devices"]["mini"]["reachability"]
        assert mini_reach["links"]["tailscale"]["status"] == "ok"
        assert mini_reach["links"]["thunderbolt"]["status"] == "unknown"
        assert mini_reach["ssh_available"] is None
        # Sanitized cached tasks and gateway projections populate cleanly.
        assert summary["tasks"]["running_count"] == 2
        assert summary["tasks"]["pending_approvals"] == 1
        assert summary["gateway"]["in_flight_requests"] == 1
        assert summary["gateway"]["today_cost_usd"]["value"] == 0.42

        # Legacy _serve_sse must be strictly read-only (zero history writes on SSE path).
        server_src = (BACKEND / "server.py").read_text(encoding="utf-8")
        sse_block = server_src.split("def _serve_sse(self)", 1)[1].split("def _serve_v2_stream(self", 1)[0]
        assert "record_sample(" not in sse_block
        assert "ingest_hardware_sample(" not in sse_block
    finally:
        rt.stop(drain_history=True)


def test_v2_contracts_and_in_memory_server_dispatch_preserve_legacy_entry(tmp_path: pathlib.Path, monkeypatch) -> None:
    db_path = tmp_path / "srv.sqlite3"
    writer = hardware_history.HardwareHistoryWriter(db_path=db_path)
    rt = v2_runtime.CockpitV2Runtime(history_writer=writer, epoch="e-srv-1")
    rt.ingest_hardware_sample(
        "book",
        {
            "online": True,
            "probe_readable": True,
            "ssh_available": True,
            "cpu_pct": 22.5,
            "memory_pct": 51.0,
            "sampled_at": time.time(),
        },
    )
    now_ts = time.time()
    rt.update_tasks_summary(
        {"running_count": 2, "pending_approvals": 0, "abnormal_count": 0, "items": [], "sampled_at": now_ts}
    )
    rt.update_gateway_summary({"in_flight_requests": 0, "today_cost_usd": 0.0, "sampled_at": now_ts})
    monkeypatch.setattr(v2_runtime, "RUNTIME", rt)
    monkeypatch.setattr(server.v2_runtime, "RUNTIME", rt)

    def dispatch_get(path: str) -> tuple[int, dict[str, str], bytes]:
        status_box: dict[str, Any] = {"code": 0, "headers": {}}
        buf = io.BytesIO()
        handler = object.__new__(server.CockpitHandler)
        handler.path = path
        handler.headers = {}
        handler.wfile = buf
        handler._response_started = False
        handler.close_connection = False
        handler.send_response = lambda code, *_args: status_box.__setitem__("code", code)
        handler.send_header = lambda k, v: status_box["headers"].__setitem__(k.lower(), v)
        handler.end_headers = lambda: setattr(handler, "_response_started", True)
        handler._dispatch_get()
        return int(status_box["code"]), status_box["headers"], buf.getvalue()

    try:
        code, _hdrs, raw = dispatch_get("/api/v2/summary")
        assert code == 200
        summary = json.loads(raw.decode("utf-8"))
        check = backend_contracts.validate_v2_summary_contract(summary)
        assert check["ok"] is True, check
        assert check["bytes"] <= 32 * 1024
        assert summary["tasks"]["running_count"] == 2
        assert summary["gateway"]["in_flight_requests"] == 0
        assert summary["gateway"]["today_cost_usd"]["value"] == 0.0

        code_b, _, raw_b = dispatch_get("/api/v2/devices/book")
        assert code_b == 200
        assert backend_contracts.validate_v2_device_detail_contract(json.loads(raw_b.decode("utf-8")), "book")["ok"]

        code_bad, _, _ = dispatch_get("/api/v2/devices/unknown")
        assert code_bad == 400

        # Independent v2 static assets work while default `/` stays on legacy frontend/index.html.
        code_v2, _, raw_v2 = dispatch_get("/v2/")
        assert code_v2 == 200 and b"/v2/app.js" in raw_v2
        code_v2_js, _, raw_v2_js = dispatch_get("/v2/app.js")
        assert code_v2_js == 200 and b"createV2Store" in raw_v2_js
        code_root, _, raw_root = dispatch_get("/")
        entry = b'"/app.js?v=95"'
        assert code_root == 200 and raw_root.count(entry) == raw_root.count(b'"/app.js?') == 1
        for script in (b"/v2/routes.js", b"/route_verification.js?v=3", b"/benchmark_board.js?v=1",
                       b"/model_evaluation.js?v=7", b"/model_studio.js?v=8"):
            assert raw_root.count(script) == 1 and raw_root.index(script) < raw_root.index(entry)
        assert b"/personal_assistant_panel.js?v=2" in raw_root
    finally:
        rt.stop(drain_history=True)


def test_same_second_complementary_ingest_merges_cpu_and_network(tmp_path):
    db_path = tmp_path / "rt_same_sec.sqlite3"
    writer = hardware_history.HardwareHistoryWriter(db_path=db_path)
    rt = v2_runtime.CockpitV2Runtime(history_writer=writer, epoch="e-merge")
    ts = int(time.time())
    try:
        assert rt.ingest_hardware_sample("book", {"cpu_pct": 57, "cpu_sampled_at": ts}) is True
        assert rt.ingest_hardware_sample("book", {"up_bps": 1024, "network_sampled_at": ts}, source="network") is True
        assert writer.flush(timeout=3.0) is True
    finally:
        rt.stop(drain_history=True)

    with sqlite3.connect(str(db_path)) as conn:
        counts = conn.execute(
            "SELECT COUNT(cpu_pct), COUNT(up_kbps) FROM hw_samples WHERE host = 'book'"
        ).fetchone()
        assert counts == (1, 1)

    # Restarted runtime re-sending the exact same timestamp/fields does not inflate counts.
    writer2 = hardware_history.HardwareHistoryWriter(db_path=db_path)
    rt2 = v2_runtime.CockpitV2Runtime(history_writer=writer2, epoch="e-merge-2")
    try:
        rt2.ingest_hardware_sample("book", {"cpu_pct": 57, "cpu_sampled_at": ts})
        rt2.ingest_hardware_sample("book", {"up_bps": 1024, "network_sampled_at": ts}, source="network")
        assert writer2.flush(timeout=3.0) is True
    finally:
        rt2.stop(drain_history=True)

    with sqlite3.connect(str(db_path)) as conn:
        counts2 = conn.execute(
            "SELECT COUNT(*), COUNT(cpu_pct), COUNT(up_kbps) FROM hw_samples WHERE host = 'book'"
        ).fetchone()
        assert counts2 == (1, 1, 1)
        hourly = conn.execute(
            "SELECT samples, cpu_cnt, up_cnt FROM hw_hourly WHERE host = 'book'"
        ).fetchone()
        assert hourly == (1, 1, 1)


def test_tasks_and_gateway_freshness_respects_source_timestamp_and_zero_vs_unknown(tmp_path):
    db_path = tmp_path / "rt_fresh.sqlite3"
    wall_now = [1_765_000_000.0]
    writer = hardware_history.HardwareHistoryWriter(db_path=db_path)
    rt = v2_runtime.CockpitV2Runtime(history_writer=writer, epoch="e-fresh", clock_wall=lambda: wall_now[0])

    old_ts = wall_now[0] - 900.0
    rt.update_tasks_summary(
        {"running_count": 1, "pending_approvals": 0, "abnormal_count": 0, "sampled_at": old_ts},
        fresh_ttl_sec=30.0,
    )
    rt.update_gateway_summary(
        {"in_flight_requests": 0, "today_cost_usd": 1.25, "sampled_at": old_ts},
        fresh_ttl_sec=30.0,
    )
    s1 = rt.get_summary()
    assert s1["tasks"]["state"] == "stale"
    assert s1["gateway"]["state"] == "stale"
    assert s1["gateway"]["today_cost_usd"]["state"] == "stale"

    # Re-polling the same old cached timestamp must NOT renew freshness.
    wall_now[0] += 5.0
    rt.update_tasks_summary(
        {"running_count": 1, "pending_approvals": 0, "abnormal_count": 0, "sampled_at": old_ts},
        fresh_ttl_sec=30.0,
    )
    rt.update_gateway_summary(
        {"in_flight_requests": 0, "today_cost_usd": 1.25, "sampled_at": old_ts},
        fresh_ttl_sec=30.0,
    )
    s2 = rt.get_summary()
    assert s2["tasks"]["state"] == "stale"
    assert s2["gateway"]["state"] == "stale"
    assert s2["gateway"]["today_cost_usd"]["state"] == "stale"

    # Missing source timestamp never fabricates fresh; future +600s marks pending + clock_skew.
    rt_missing = v2_runtime.CockpitV2Runtime(history_writer=writer, epoch="e-miss", clock_wall=lambda: wall_now[0])
    rt_missing.update_tasks_summary({"running_count": 0})
    rt_missing.update_gateway_summary({"in_flight_requests": 0, "today_cost_usd": 0.0})
    sm = rt_missing.get_summary()
    assert sm["tasks"]["state"] == "pending"
    assert sm["gateway"]["state"] == "pending"
    assert sm["gateway"]["today_cost_usd"]["state"] == "pending"

    rt_skew = v2_runtime.CockpitV2Runtime(history_writer=writer, epoch="e-skew", clock_wall=lambda: wall_now[0])
    rt_skew.update_tasks_summary({"running_count": 2, "sampled_at": wall_now[0] + 600.0})
    rt_skew.update_gateway_summary({"in_flight_requests": 1, "today_cost_usd": 2.0, "sampled_at": wall_now[0] + 600.0})
    sk = rt_skew.get_summary()
    assert sk["tasks"]["state"] == "pending" and sk["tasks"].get("clock_skew") is True
    assert sk["gateway"]["state"] == "pending" and sk["gateway"].get("clock_skew") is True
    assert sk["gateway"]["today_cost_usd"]["state"] == "pending"

    # Real zero vs unknown (None) with fresh source timestamp, then natural expiry.
    rt_zero = v2_runtime.CockpitV2Runtime(history_writer=writer, epoch="e-zero", clock_wall=lambda: wall_now[0])
    rt_zero.update_tasks_summary(
        {"running_count": 0, "pending_approvals": None, "abnormal_count": 0, "sampled_at": wall_now[0]},
        fresh_ttl_sec=20.0,
    )
    rt_zero.update_gateway_summary(
        {"in_flight_requests": None, "today_cost_usd": 0.0, "sampled_at": wall_now[0]},
        fresh_ttl_sec=20.0,
    )
    sz = rt_zero.get_summary()
    assert sz["tasks"]["running_count"] == 0 and sz["tasks"]["pending_approvals"] is None
    assert sz["tasks"]["state"] == "fresh"
    assert sz["gateway"]["in_flight_requests"] is None
    assert sz["gateway"]["today_cost_usd"]["value"] == 0.0
    assert sz["gateway"]["today_cost_usd"]["state"] == "fresh"

    wall_now[0] += 25.0
    sz_exp = rt_zero.get_summary()
    assert sz_exp["tasks"]["state"] == "stale"
    assert sz_exp["gateway"]["today_cost_usd"]["state"] == "stale"


def test_wire_default_sources_populates_tasks_and_gateway_independently_of_legacy_sse(tmp_path, monkeypatch):
    import capability_router
    import codex_self_evolve
    import collectors
    import live_request_events
    import magpie_control
    import mini_probe
    import need_radar_rsi

    db_path = tmp_path / "rt_wired.sqlite3"
    writer = hardware_history.HardwareHistoryWriter(db_path=db_path)
    rt = v2_runtime.CockpitV2Runtime(history_writer=writer, epoch="e-wired")

    # Ensure legacy caches are completely empty.
    with collectors._CACHE_LOCK:
        collectors._CACHE.clear()

    now_iso = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    monkeypatch.setattr(
        live_request_events,
        "sample_route_activity",
        lambda now, home: {
            "source": "ok",
            "observed_at": now_iso,
            "routes": [{"app_type": "codex", "provider_id": "codex", "model": "gpt-5.4", "count": 2}],
            "client_tasks": {"codex": 1},
            "client_waiting": {"workbuddy": 1},
        },
    )
    monkeypatch.setattr(capability_router, "get_rsi_status", lambda: {"pending_proposals_count": 1})
    monkeypatch.setattr(need_radar_rsi, "get_status", lambda: {"pending_needs_count": 2})
    monkeypatch.setattr(
        codex_self_evolve,
        "get_status",
        lambda include_all=False: {"ready_for_promotion": ["p1"], "pending_skill_proposals": []},
    )
    monkeypatch.setattr(
        mini_probe,
        "sample_launch_agents",
        lambda host: [{"label": "com.local.demo", "zh_name": "示例守护", "host": "book", "healthy": False, "last_exit": 2}],
    )
    monkeypatch.setattr(
        magpie_control,
        "get_usage_analytics",
        lambda period="today", limit=1: {"summary": {"request_count": 5, "total_cost_usd": 0.0}},
    )

    v2_runtime.wire_default_sources(rt)
    assert rt.run_source_now("fleet", "tasks") is True
    assert rt.run_source_now("fleet", "gateway") is True

    snap = rt.get_summary()
    assert snap["tasks"]["state"] == "fresh"
    assert snap["tasks"]["running_count"] == 1
    assert snap["tasks"]["pending_approvals"] == 4
    assert snap["tasks"]["abnormal_count"] == 1
    assert len(snap["tasks"]["items"]) == 3
    statuses = {row["status"] for row in snap["tasks"]["items"]}
    assert statuses == {"running", "waiting", "abnormal"}

    assert snap["gateway"]["state"] == "fresh"
    assert snap["gateway"]["in_flight_requests"] == 2
    assert snap["gateway"]["today_cost_usd"]["value"] == 0.0
    assert snap["gateway"]["today_cost_usd"]["state"] == "fresh"
    assert len(snap["gateway"]["routes"]) == 1
    assert snap["gateway"]["routes"][0]["model"] == "gpt-5.4"
    assert backend_contracts.validate_v2_summary_contract(snap)["ok"] is True


def test_slow_subscriber_keeps_latest_telemetry_per_device_in_ascending_seq() -> None:
    broker = v2_runtime.EventStreamBroker(epoch="e-b1r6", retention=16)
    broker.publish_reliable("change", {"kind": "tasks_updated", "tasks": {"running_count": 1}})
    sub, initial = broker.subscribe(after="1", expected_epoch="e-b1r6")
    assert initial == []
    try:
        for _ in range(12):
            broker.publish_telemetry({"host": "book", "device_online": True})
            broker.publish_telemetry({"host": "mini", "device_online": True})

        e1 = sub.next_event(timeout=0.2)
        e2 = sub.next_event(timeout=0.2)
        e3 = sub.next_event(timeout=0.05)
        assert e1 is not None and e2 is not None and e3 is None
        assert (e1.data["host"], e1.sample_seq) == ("book", 23)
        assert (e2.data["host"], e2.sample_seq) == ("mini", 24)
        assert e1.event_id is None and e2.event_id is None
        assert broker.state() == ("e-b1r6", 1, 24)

        # Reverse ordering still drains in ascending global sample_seq order (mini=25, book=26).
        broker.publish_telemetry({"host": "mini", "device_online": True})
        broker.publish_telemetry({"host": "book", "device_online": True})
        r1 = sub.next_event(timeout=0.2)
        r2 = sub.next_event(timeout=0.2)
        assert r1 is not None and r2 is not None
        assert (r1.data["host"], r1.sample_seq) == ("mini", 25)
        assert (r2.data["host"], r2.sample_seq) == ("book", 26)

        # Bounded device table never grows unbounded under arbitrary hosts and preserves book/mini.
        for idx in range(25):
            broker.publish_telemetry({"host": f"extra-{idx}"})
        broker.publish_telemetry({"host": "book"})
        broker.publish_telemetry({"host": "mini"})
        drained = []
        while True:
            item = sub.next_event(timeout=0.02)
            if item is None:
                break
            drained.append((item.data["host"], item.sample_seq))
        assert len(drained) <= 8
        assert [seq for _, seq in drained] == sorted(seq for _, seq in drained)
        assert {host for host, _ in drained} >= {"book", "mini"}
    finally:
        broker.unsubscribe(sub)


def test_subscribe_atomic_with_concurrent_history_eviction() -> None:
    broker = v2_runtime.EventStreamBroker(epoch="e-race", retention=8)
    stop = threading.Event()
    errors: list[str] = []

    for idx in range(4):
        broker.publish_reliable("change", {"kind": "tasks_updated", "seq": idx})

    def _publisher() -> None:
        step = 0
        while not stop.is_set() and step < 400:
            broker.publish_reliable("change", {"kind": "tasks_updated", "seq": step})
            step += 1

    pub_thread = threading.Thread(target=_publisher, daemon=True)
    pub_thread.start()
    try:
        for _ in range(120):
            _, cur_before, _ = broker.state()
            target_after = max(0, cur_before - 3)
            sub, initial = broker.subscribe(after=str(target_after), expected_epoch="e-race")
            try:
                if any(env.event == "resync" for env in initial):
                    resync_envs = [env for env in initial if env.event == "resync"]
                    if resync_envs[0].data.get("reason") != "cursor_evicted":
                        errors.append(f"unexpected resync reason: {resync_envs[0].data}")
                    continue
                replayed = [env.cursor for env in initial if env.cursor is not None]
                expected_start = target_after + 1
                if replayed:
                    if replayed != list(range(expected_start, expected_start + len(replayed))):
                        errors.append(f"non-contiguous replay after={target_after}: {replayed}")
                        break
                    expected_next = replayed[-1] + 1
                else:
                    expected_next = expected_start
                live = sub.next_event(timeout=0.05)
                if live is not None and live.event != "resync" and live.cursor is not None:
                    if live.cursor != expected_next:
                        errors.append(f"gap between replay and live: expected {expected_next}, got {live.cursor}")
                        break
            finally:
                broker.unsubscribe(sub)
    finally:
        stop.set()
        pub_thread.join(timeout=3.0)

    assert errors == []
