"""Device/backend contracts exercised with synthetic state and no host integrations."""
import datetime as dt
import http.client
import importlib.util
import io
import json
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
from contextlib import ExitStack
from unittest.mock import Mock, patch

BACKEND = pathlib.Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))
import mini_transport


class SamplerConcurrencyTests(unittest.TestCase):
    def test_overview_magpie_cold_read_is_singleflight_and_reports_pending(self):
        import collectors
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        calls = []

        def slow():
            calls.append(1)
            entered.set()
            if not release.wait(3):
                raise TimeoutError('fixture')
            finished.set()
            return {'ok': True, 'summary': {'providers_total': 7}}
        with patch.dict(collectors._CACHE, {}, clear=True), patch.object(collectors, '_OVERVIEW_MAGPIE_PENDING', False), \
             patch.object(collectors, '_OVERVIEW_MAGPIE_LAST', None), \
             patch.object(collectors.magpie_control, 'get_full_snapshot', side_effect=slow):
            try:
                self.assertFalse(collectors._overview_magpie_snapshot()['ok'])
                self.assertTrue(entered.wait(1))
                self.assertFalse(collectors._overview_magpie_snapshot()['ok'])
                self.assertEqual(len(calls), 1)
            finally:
                release.set()
            self.assertTrue(finished.wait(2))
            deadline = __import__('time').monotonic() + 2
            while collectors._OVERVIEW_MAGPIE_PENDING and __import__('time').monotonic() < deadline:
                __import__('time').sleep(.01)
            self.assertEqual(collectors._overview_magpie_snapshot()['summary']['providers_total'], 7)
            collectors.invalidate_cache('magpie')
            self.assertEqual(collectors._overview_magpie_snapshot()['summary']['providers_total'], 7)
            deadline = __import__('time').monotonic() + 2
            while collectors._OVERVIEW_MAGPIE_PENDING and __import__('time').monotonic() < deadline:
                __import__('time').sleep(.01)

    def test_peek_hardware_does_not_start_a_second_blocking_sample(self):
        import mini_probe
        with patch.object(mini_probe, 'ensure_background_sampler'), \
             patch.object(mini_probe, '_HW_LATEST', {'ts': 0.0, 'data': None}), \
             patch.object(mini_probe, '_FAST_HW', {}), \
             patch.object(mini_probe, '_sample_hardware_once', side_effect=AssertionError('blocking sample')):
            self.assertEqual(mini_probe.peek_hardware()['sample_state'], 'pending')

    def test_port_audit_does_not_hide_conflicts_or_partial_hosts(self):
        import collectors
        report = {"static_duplicates": ["private service"], "conflict_notes": [], "unregistered": [{"process": "private"}],
                  "wildcard_exposed": [], "tunnel_checks": [{"ok": False}], "host_errors": {"mini": "private error"}}
        with patch.object(collectors.subprocess, 'run', return_value=Mock(returncode=1, stdout=json.dumps(report))):
            result = collectors.collect_port_audit()
        self.assertTrue(result['ok'])
        self.assertFalse(result['complete'])
        self.assertEqual(result['unavailable_hosts'], ['mini'])
        self.assertEqual((result['static_duplicates'], result['unregistered'], result['tunnels_failed']), (1, 1, 1))
        self.assertNotIn('private', str(result))

    def test_automation_status_does_not_claim_ready_service_is_executing(self):
        import v2_collectors
        overview = {"mini": {"online": True, "ts": "sample-time", "launch_agents": [],
                             "hermes_crons": [{"id": "example", "last_status": "delivery_failed", "last_run_at": "run-time"}]},
                    "book": {"launch_agents": [{"label": "local.dual-mac-self-heal", "healthy": True}]}}
        result = v2_collectors.collect_automations_center(overview, {})
        cron = next(t for t in result["tasks"] if t["id"] == "cron_example")
        self.assertEqual((cron["last_result"], cron["observed_at"]), ("delivery_failed", "sample-time"))
        service = next(t for t in result["tasks"] if t.get("la_label") == "local.dual-mac-self-heal")
        self.assertEqual(service["last_run"], "未观测执行记录")
        self.assertEqual(service["last_result"], "服务就绪，任务执行状态未观测")

    def test_slow_sensor_does_not_block_cpu_or_memory(self):
        script = '''
import sys, threading, time
sys.path.insert(0, sys.argv[1])
import mini_probe as probe
entered, release = threading.Event(), threading.Event()
cpu, memory = [], []
def hardware(snapshot):
    entered.set()
    release.wait(4)
def cpu_read(): cpu.append(time.monotonic())
def memory_read(): memory.append(time.monotonic())
probe._sample_hardware_once = hardware
probe._sample_network_once = lambda: {}
probe._sample_fast_cpu = cpu_read
probe._sample_fast_memory = memory_read
probe.sample_top_processes = lambda *_: []
probe.sample_factor_swarm_status = lambda: {}
probe.sample_stock_health = lambda: {}
probe.sample_launch_agents = lambda *_: []
probe.sample_hermes_crons = lambda: []
probe.sample_self_heal_status = lambda: {}
probe.note_hardware_detail()
probe.ensure_background_sampler()
assert entered.wait(1)
deadline = time.monotonic() + 3.5
while (len(cpu) < 2 or len(memory) < 2) and time.monotonic() < deadline: time.sleep(.05)
release.set()
assert len(cpu) >= 2 and len(memory) >= 2, (len(cpu), len(memory))
'''
        result = subprocess.run([sys.executable, "-B", "-c", script, str(BACKEND)], capture_output=True, text=True, timeout=6)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_slow_hardware_does_not_block_network_sampling(self):
        script = '''
import sys, threading, time
sys.path.insert(0, sys.argv[1])
import mini_probe as probe
network_samples = []
hardware_entered = threading.Event()
release = threading.Event()
def network():
    network_samples.append(time.monotonic())
    with probe._NET_LOCK:
        probe._NET_LATEST.update(ts=time.monotonic(), data={"down_bps": 1.0, "up_bps": 2.0})
    return {"down_bps": 1.0, "up_bps": 2.0}
def hardware(snapshot):
    hardware_entered.set()
    release.wait(4)
probe._sample_network_once = network
probe._sample_hardware_once = hardware
probe.sample_top_processes = lambda *_: []
probe.sample_factor_swarm_status = lambda: {}
probe.sample_stock_health = lambda: {}
probe.sample_launch_agents = lambda *_: []
probe.sample_hermes_crons = lambda: []
probe.sample_self_heal_status = lambda: {}
probe.note_hardware_detail()
probe.ensure_background_sampler()
assert hardware_entered.wait(1)
deadline = time.monotonic() + 3.5
while len(network_samples) < 2 and time.monotonic() < deadline:
    time.sleep(0.05)
release.set()
assert len(network_samples) >= 2, "network stalled behind hardware"
'''
        result = subprocess.run([sys.executable, "-B", "-c", script, str(BACKEND)], capture_output=True, text=True, timeout=6)
        self.assertEqual(result.returncode, 0, result.stderr)


class DeviceBackendTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.temp = pathlib.Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(pathlib.Path, "home", return_value=self.temp))
        stack.enter_context(patch.object(sys, "path", list(sys.path)))
        integrations = (
            "capability_router", "billing_ledger", "magpie_control", "sleepless_control", "codex_self_evolve",
            "feishu_hub_push", "need_radar_rsi", "quick_note_agent", "usage_unified", "vault_blind_fill",
        )
        adapters = {k: Mock() for k in integrations}
        adapters["billing_ledger"].cached_alerts_only.return_value = []
        adapters["magpie_control"].gateway_runtime.return_value = {
            "id": "magpie", "name": "Magpie 网关", "port": 3425,
            "online": True, "status": "online", "status_text": "在线",
        }
        adapters["magpie_control"].MAGPIE_ICON = "/assets/icons/magpie.png"
        stack.enter_context(patch.dict(sys.modules, {**adapters, "hardware": None}))
        transport = mini_transport.MiniTransport()
        stack.enter_context(patch.object(mini_transport, "MINI", transport))
        stack.enter_context(patch.object(mini_transport, "TOKEN_FILE", self.temp / "probe.token"))
        stack.enter_context(patch.object(mini_transport, "_probe_local_ifaces", return_value=(False, False)))
        stack.enter_context(patch("subprocess.Popen", side_effect=AssertionError("unexpected process")))
        stack.enter_context(patch("socket.create_connection", side_effect=AssertionError("unexpected socket")))
        stack.enter_context(patch("socket.gethostname", return_value="fixture"))
        stack.enter_context(patch("shutil.which", return_value=None))
        real_start = threading.Thread.start
        def start_expected_worker(thread):
            if thread.name.startswith("fleet-overview"):
                return real_start(thread)
            raise AssertionError("unexpected worker")
        stack.enter_context(patch("threading.Thread.start", autospec=True, side_effect=start_expected_worker))
        for name in ("mini_probe", "network_control", "system_telemetry", "v2_collectors", "collectors"):
            spec = importlib.util.spec_from_file_location(name, BACKEND / (name + ".py"))
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            setattr(self, name, module)
            if name == "collectors":
                self.addCleanup(module._OVERVIEW_POOL.shutdown)
        self.network_control.TAILSCALE_BIN = str(self.temp / "tailscale")
        self.network_control.STATE_DIR = self.temp / "network"
        self.network_control.TS_DB_PATH = self.network_control.STATE_DIR / "tailscale_history.sqlite3"

    def test_hardware_snapshot_keeps_sensor_and_snapshot_times_separate(self):
        probe = self.mini_probe
        sampler = Mock()
        sampler.sample.return_value = {"metrics": {
            "cpu": {"value": 20}, "temperature": {"value": 52, "observed_at": "sensor-time"},
            "fan": {"value": 1200}, "network": {"value": 100}, "network_upload": {"value": 200},
        }}
        disk = Mock(total=100_000, used=50_000, free=50_000)
        with patch.object(probe, "_HW", sampler), \
             patch.object(probe, "_read_macos_thermal_state", return_value=(0, "正常")), \
             patch.object(probe.os, "getloadavg", return_value=(1, 1, 1)), \
             patch.object(probe.shutil, "disk_usage", return_value=disk):
            result = probe._sample_hardware_once({"down_bps": 0, "up_bps": 0})
        self.assertEqual(result["temperature_c"], 52)
        self.assertEqual((result["net_down_bps"], result["net_up_bps"]), (0, 0))
        self.assertEqual(result["sensor_sampled_at"], "sensor-time")
        self.assertTrue(result["sampled_at"])
        self.assertNotEqual(result["sampled_at"], result["sensor_sampled_at"])

    def test_fast_cpu_and_memory_failures_do_not_preserve_stale_readings(self):
        p = self.mini_probe
        fake = Mock()
        fake.memory_fields.return_value = ({"memory": {"value": 42}, "memory_used": {"value": 5}}, {})
        with patch.object(p, "_FAST_HW", {}), patch.object(p, "_p49_hw", fake), patch.object(p, "_HW", Mock(total=100)), \
             patch.object(p, "_fallback_cpu", side_effect=[25, None]):
            p._sample_fast_cpu()
            p._sample_fast_memory()
            data = p._with_fast_hardware({"temperature_c": 50})
            self.assertEqual((data["cpu_pct"], data["memory_pct"], data["temperature_c"]), (25, 42, 50))
            self.assertTrue(data["cpu_sampled_at"] and data["memory_sampled_at"])
            p._sample_fast_cpu()
            fake.memory_fields.side_effect = OSError("unavailable")
            p._sample_fast_memory()
            data = p._with_fast_hardware({})
            self.assertIsNone(data["cpu_pct"])
            self.assertIsNone(data["memory_pct"])
            self.assertIsNone(data["cpu_sampled_at"])
            self.assertIsNone(data["memory_sampled_at"])

    def test_absent_cpu_is_never_derived_from_load(self):
        p = self.mini_probe
        sampler = Mock()
        sampler.sample.return_value = {"metrics": {}}
        with patch.object(p, "_HW", sampler), patch.object(p, "_fallback_cpu", side_effect=[None, 0.0]), \
             patch.object(p, "_read_macos_thermal_state", return_value=(0, "正常")), \
             patch.object(p.os, "getloadavg", return_value=(32, 12, 9)), \
             patch.object(p.shutil, "disk_usage", return_value=Mock(total=100, used=50, free=50)):
            self.assertIsNone(p._sample_hardware_once({})["cpu_pct"])
            self.assertEqual(p._sample_hardware_once({})["cpu_pct"], 0.0)

    def test_incomplete_vm_stat_preserves_other_readings_without_guessing_memory(self):
        p = self.mini_probe
        for vm in (b'Anonymous pages: 4.', b'(page size of 4096 bytes)\nPages wired down: 1.'):
            with self.subTest(vm=vm), patch.object(p, "_p49_hw", None), patch.object(p, "_HW", None), \
                 patch.object(p, "_fallback_cpu", return_value=0.0), patch.object(p, "_fallback_gpu", return_value=None), \
                 patch.object(p.shutil, "disk_usage", return_value=Mock(total=100, used=50, free=50)), \
                 patch.object(subprocess, "check_output", side_effect=[b'409600', b'Mac', vm, b'unknown']):
                sample = p._fallback_hardware()
                self.assertIsNone(sample["memory_pct"])
                self.assertIsNone(sample["memory_used_gb"])
                self.assertIsNone(sample["swap_used_gb"])
                self.assertEqual(sample["cpu_pct"], 0.0)
                self.assertEqual(sample["disk_used_pct"], 50)

    def test_first_counter_needs_a_second_observation_for_rate(self):
        p = self.mini_probe
        with patch.object(p, "_detect_wifi_device", return_value="en0"), patch.object(p, "_read_wifi_info", return_value={}), \
             patch.object(p, "_read_net_counters", return_value=(100, 40, [])), \
             patch.object(socket, "create_connection", side_effect=OSError()), \
             patch.object(p.time, "monotonic", side_effect=[10., 11.]):
            first = p._sample_network_once()
            self.assertIsNone(first["down_bps"])
            self.assertIsNone(first["up_bps"])
            self.assertEqual(first["history"], [])
            self.assertIsNotNone(first["counter_sample_at"])
            next_read = p._sample_network_once()
            self.assertEqual((next_read["down_bps"], next_read["up_bps"]), (0.0, 0.0))

    def test_fast_memory_works_without_project_0049(self):
        p = self.mini_probe
        vm = b'Mach Virtual Memory Statistics: (page size of 4096 bytes)\nAnonymous pages: 10.\nPages wired down: 5.\nPages occupied by compressor: 5.\n'
        with patch.object(p, "_FAST_HW", {}), patch.object(p, "_p49_hw", None), patch.object(p, "_HW", None), \
             patch.object(subprocess, "check_output", side_effect=[b'409600', vm, b'used = 512M']):
            p._sample_fast_memory()
            data = p._with_fast_hardware({})
            self.assertEqual(data["memory_pct"], 20.0)
            self.assertEqual(data["swap_used_gb"], .5)
            self.assertTrue(data["memory_sampled_at"])

    def test_fan_receipt_keeps_actual_time_and_rejects_failed_or_older_results(self):
        p = self.mini_probe
        with patch.object(p, "_FAST_HW", {}), patch.object(p.time, "time", return_value=2000):
            p._record_fan_observation({"ok": True, "sampled_at": 1000, "rpm": 1300, "temperature_c": 55})
            before = p._with_fast_hardware({})
            self.assertEqual((before["fan_rpm"], before["temperature_c"], before["sensor_state"]), (1300, 55, "ifan_last_observation"))
            p._record_fan_observation({"ok": False, "sampled_at": 1500, "rpm": 10})
            p._record_fan_observation({"ok": True, "sampled_at": 900, "rpm": 20})
            self.assertEqual(p._with_fast_hardware({}), before)
            p._record_fan_observation({"ok": True, "sampled_at": 1500, "rpm": 1500, "temperature_c": None})
            self.assertEqual(p._with_fast_hardware({})["fan_rpm"], 1500)
            self.assertIsNone(p._with_fast_hardware({})["temperature_c"])

    def test_live_smc_replaces_older_fan_receipt_and_failure_does_not_invent_zero(self):
        p = self.mini_probe
        with patch.object(p, "_FAST_HW", {}), patch.object(p.time, "time", return_value=2000):
            p._record_fan_observation({"ok": True, "sampled_at": 1000, "rpm": 900, "temperature_c": 70})
            p._FAST_HW["smc"] = {"temperature_c": 61.5, "fan_rpm": 1400, "sensor_sampled_at": "2026-12-01T11:00:00", "sensor_state": "apple_smc"}
            live = p._with_fast_hardware({"temperature_c": 40, "fan_rpm": 100})
            self.assertEqual((live["temperature_c"], live["fan_rpm"], live["sensor_state"]), (61.5, 1400, "apple_smc"))
            p._FAST_HW["smc"] = {"temperature_c": None, "fan_rpm": None, "sensor_sampled_at": None, "sensor_state": "read_failed"}
            kept = p._with_fast_hardware({})
            self.assertEqual((kept["temperature_c"], kept["fan_rpm"], kept["sensor_state"]), (70, 900, "ifan_last_observation"))
            p._FAST_HW.pop("fan_observation")
            failed = p._with_fast_hardware({"temperature_c": None, "fan_rpm": None})
            self.assertEqual(failed["sensor_state"], "read_failed")
            self.assertIsNone(failed["temperature_c"])
            self.assertIsNone(failed["fan_rpm"])

    def test_sensor_interval_follows_open_detail(self):
        p = self.mini_probe
        now = [0.0]
        with patch.object(p, "_DETAIL_UNTIL", 0.0), patch.object(p.time, "monotonic", side_effect=lambda: now[0]):
            self.assertEqual(p.hardware_sample_interval(), 8.0)
            p.note_hardware_detail()
            now[0] = 5.0
            self.assertEqual(p.hardware_sample_interval(), 2.0)
            now[0] = 20.0
            self.assertEqual(p.hardware_sample_interval(), 8.0)

    def test_detail_lease_renews_and_expires_without_losing_other_viewers(self):
        p = self.mini_probe
        now = [10.0]
        with patch.object(p, "_DETAIL_UNTIL", 0.0), \
             patch.object(p.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(p._DETAIL_NETWORK_WAKE, "set") as network_wake, \
             patch.object(p._DETAIL_HARDWARE_WAKE, "set") as hardware_wake:
            self.assertFalse(p.hardware_detail_active())
            p.note_hardware_detail()
            now[0] = 19.0
            p.note_hardware_detail()
            now[0] = 23.0
            self.assertTrue(p.hardware_detail_active())
            now[0] = 32.0
            self.assertFalse(p.hardware_detail_active())
            p.note_hardware_detail()
            self.assertTrue(p.hardware_detail_active())
            self.assertEqual(network_wake.call_count, 2)
            self.assertEqual(hardware_wake.call_count, 2)

    def test_mini_focus_is_sent_only_while_a_detail_view_is_active(self):
        c = self.collectors
        sample = {"ok": True, "hardware": {}, "network": {}}
        with patch.object(c.mini_probe, "hardware_detail_active", side_effect=[True, False]), \
             patch.object(c, "mini_read", return_value=(sample, "tailscale")) as read:
            self.assertTrue(c.fetch_mini_snapshot()["online"])
            self.assertTrue(c.fetch_mini_snapshot()["online"])
        self.assertEqual([call.args[0] for call in read.call_args_list], ["/snapshot?focus=hardware", "/snapshot"])

    def test_mini_activity_emits_only_observed_status_changes(self):
        c = self.collectors
        bus = Mock()
        snapshot = {"online": True, "hermes_crons": [{"id": "private", "enabled": True, "last_status": "ok"}],
                    "launch_agents": [], "factor_swarm": {"running": True, "wave": 1, "totals": {"evaluated": 3}}}
        with patch.dict(sys.modules, {"sync_evolve_bus": Mock(BUS=bus)}):
            c.observe_mini_activity(snapshot)
            c.observe_mini_activity(snapshot)
            bus.emit_change.assert_not_called()
            c.observe_mini_activity({**snapshot, "unavailable_collectors": ["hermes_crons"], "hermes_crons": []})
            self.assertEqual(bus.emit_change.call_count, 1)
            c.observe_mini_activity({**snapshot, "factor_swarm": {"running": True, "wave": 2, "totals": {"evaluated": 4}}})
            self.assertEqual(bus.emit_change.call_count, 2)
            args, kwargs = bus.emit_change.call_args
            self.assertEqual(args[0], "watch:mini_activity")
            self.assertNotIn("private", str(args) + str(kwargs))
            self.assertIn("automations", kwargs["affected_tabs"])
            c.observe_mini_activity({"online": False})
            self.assertEqual(bus.emit_change.call_count, 3)
            c.observe_mini_activity(snapshot)
            self.assertEqual(bus.emit_change.call_count, 4)

    def test_transcription_progress_changes_refresh_automation_without_leaking_metadata(self):
        c = self.collectors
        bus = Mock()
        base = {"online": True, "transcription_progress": {"source": "ok", "tasks": []}}
        active = {"online": True, "transcription_progress": {"source": "ok", "tasks": [
            {"task": "a" * 32, "status": "running", "stage": "transcribing", "completed": 1, "total": 3}
        ]}}
        with patch.dict(sys.modules, {"sync_evolve_bus": Mock(BUS=bus)}):
            c.observe_mini_activity(base)
            c.observe_mini_activity(active)
            self.assertEqual(bus.emit_change.call_count, 1)
            self.assertIn('automations', bus.emit_change.call_args.kwargs['affected_tabs'])
            self.assertNotIn('a' * 32, str(bus.emit_change.call_args))
            c.observe_mini_activity({"online": True, "transcription_progress": {"source": "unreadable", "tasks": []}})
            self.assertEqual(bus.emit_change.call_count, 2)

    def test_hermes_turn_change_emits_without_exposing_session_id(self):
        c = self.collectors
        bus = Mock()
        base = {"online": True, "hermes_turn_state": {"source": "ok", "sessions": []}}
        active = {"online": True, "hermes_turn_state": {"source": "ok", "sessions": [["opaque-session", "time"]]}}
        with patch.dict(sys.modules, {"sync_evolve_bus": Mock(BUS=bus)}):
            c.observe_mini_activity(base)
            c.observe_mini_activity(active)
            self.assertEqual(bus.emit_change.call_count, 1)
            args, kwargs = bus.emit_change.call_args
            self.assertIn("gw-providers", kwargs["affected_tabs"])
            self.assertNotIn("opaque-session", str(args) + str(kwargs))
            c.observe_mini_activity({"online": True, "hermes_turn_state": {"source": "unreadable", "sessions": []}})
            self.assertEqual(bus.emit_change.call_count, 1)

    def test_turn_change_invalidates_mini_monitor_cache(self):
        p = self.mini_probe
        mock_routes = Mock()
        mock_routes.hermes_turn_leases.side_effect = [([], "ok"), ([{"session": "opaque", "at": "now"}], "ok")]
        with patch.object(p, "_TURN_SNAPSHOT", None), patch.object(p, "_MONITOR_CACHE", {"ts": 9, "data": {}}), \
             patch.dict(sys.modules, {"workspace_routes": mock_routes}):
            p.sample_hermes_turn_state()
            self.assertEqual(p._MONITOR_CACHE["ts"], 9)
            p.sample_hermes_turn_state()
            self.assertEqual(p._MONITOR_CACHE["ts"], 0)

    def test_mini_request_source_loss_emits_change_without_claiming_completion(self):
        c = self.collectors
        bus = Mock()
        active = {"online": True, "hermes_turn_state": {"request_source": "ok", "requests": [["session", "request", "started", "time"]]}}
        unavailable = {"online": True, "hermes_turn_state": {"request_source": "inactive", "requests": []}}
        with patch.dict(sys.modules, {"sync_evolve_bus": Mock(BUS=bus)}):
            c.observe_mini_activity(active)
            c.observe_mini_activity(unavailable)
        self.assertEqual(bus.emit_change.call_count, 1)
        self.assertIn('gw-providers', bus.emit_change.call_args.kwargs['affected_tabs'])

    def test_background_activity_poll_does_not_require_a_browser_stream(self):
        c = self.collectors
        bus = Mock()
        first = {"online": True, "hermes_crons": [{"id": "task", "last_status": "running"}]}
        second = {"online": True, "hermes_crons": [{"id": "task", "last_status": "ok"}]}
        with patch.dict(sys.modules, {"sync_evolve_bus": Mock(BUS=bus)}), \
             patch.object(c, "_cached", side_effect=[first, second]):
            c.poll_mini_activity()
            c.poll_mini_activity()
        self.assertEqual(bus.emit_change.call_count, 1)
        self.assertEqual(bus.emit_change.call_args.args[0], "watch:mini_activity")

    def test_mini_snapshot_accepts_focus_only_after_authentication(self):
        p = self.mini_probe
        handler = object.__new__(p.make_handler("fixture"))
        handler.path = "/snapshot?focus=hardware"
        handler._send = Mock()
        with patch.object(p, "note_hardware_detail") as focus, \
             patch.object(p, "sample_hardware", return_value={}), \
             patch.object(p, "sample_network_and_wifi", return_value={}):
            handler._auth_ok = lambda: False
            handler.do_GET()
            self.assertEqual(handler._send.call_args.args[0], 401)
            focus.assert_not_called()
            handler._auth_ok = lambda: True
            handler.do_GET()
            self.assertEqual(handler._send.call_args.args[0], 200)
            focus.assert_called_once()

    def test_mini_skills_endpoint_requires_auth_and_revision_invalidates_cache(self):
        p = self.mini_probe
        root = p.HOME / '.codex/skills'
        (root / 'one').mkdir(parents=True)
        (root / 'one/SKILL.md').write_text('---\nname: one\n---\n', encoding='utf-8')
        with patch.object(p, '_SKILL_ROOT_REVISION', None), patch.object(p, '_SKILLS_CACHE', {'ts': 0.0, 'data': None}):
            first_revision = p.sample_skill_root_revision()
            first = p.sample_skills_local()
            self.assertTrue(first['ok'])
            self.assertEqual(len(first['rows']), 1)
            (root / 'two').mkdir()
            (root / 'two/SKILL.md').write_text('---\nname: two\n---\n', encoding='utf-8')
            self.assertNotEqual(first_revision, p.sample_skill_root_revision())
            self.assertEqual(len(p.sample_skills_local()['rows']), 2)
            handler = object.__new__(p.make_handler('fixture'))
            handler.path = '/inventory/skills'
            handler._send = Mock()
            handler._auth_ok = lambda: False
            handler.do_GET()
            self.assertEqual(handler._send.call_args.args[0], 401)
            handler._auth_ok = lambda: True
            handler.do_GET()
            self.assertTrue(handler._send.call_args.args[1]['ok'])

    def test_mini_skill_fetch_distinguishes_offline_from_empty(self):
        c = self.collectors
        with patch.object(c, 'mini_read', return_value=({'ok': True, 'rows': [], 'sampled_at': 'time'}, 'tailscale')):
            self.assertEqual(c.collect_mini_skills()['rows'], [])
            self.assertTrue(c.collect_mini_skills()['ok'])
        with patch.object(c, 'mini_read', side_effect=OSError('offline')):
            self.assertFalse(c.collect_mini_skills()['ok'])

    def test_hardware_sampler_slows_after_the_last_view_expires(self):
        p = self.mini_probe
        workers = {}
        now = [10.0]
        waits = []
        class EndPoll(BaseException):
            pass
        def worker(*, target, name, **kwargs):
            workers[name] = target
            return Mock()
        def pause(seconds):
            waits.append(seconds)
            now[0] += seconds
            if now[0] >= 30:
                raise EndPoll()
        with patch.object(p, "_DETAIL_UNTIL", 0.0), \
             patch.object(p.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(p.threading, "Thread", side_effect=worker), \
             patch.object(p._DETAIL_HARDWARE_WAKE, "wait", side_effect=pause), \
             patch.object(p, "_sample_hardware_once", return_value={}):
            p.note_hardware_detail()
            p.ensure_background_sampler()
            with self.assertRaises(EndPoll):
                workers["fleet-hardware-sampler"]()
        self.assertEqual(waits, [2.0] * 6 + [8.0])

    def test_snapshot_loss_expiry_and_recovery(self):
        c = self.collectors
        now = [100.]
        sample = {"ok": True, "ts": "sample", "hardware": {"cpu_pct": 19}, "network": {"down_bps": 500}}
        replies = [(sample, "tailscale"), OSError(), OSError(), (dict(sample), "ssh_lan")]
        with patch.object(c, "mini_read", side_effect=replies), patch.object(c.time, "monotonic", side_effect=lambda: now[0]):
            self.assertTrue(c.fetch_mini_snapshot()["online"])
            lost = c.fetch_mini_snapshot()
            self.assertFalse(lost["online"])
            self.assertFalse(lost["ok"])
            self.assertTrue(lost["stale"])
            self.assertFalse(lost.get("network"))
            self.assertEqual(lost["last_known"]["ts"], "sample")
            now[0] += 46
            self.assertFalse(c.fetch_mini_snapshot().get("last_known"))
            restored = c.fetch_mini_snapshot()
            self.assertTrue(restored["online"])
            self.assertEqual(restored["probe_transport"], "ssh_lan")

    def test_mini_probe_keeps_loopback_independent_of_tailnet_binding(self):
        probe = self.mini_probe
        with patch.object(sys, "argv", ["mini_probe.py", "--host", "192.0.2.11"]), \
             patch.object(probe, "load_or_create_token", return_value="fixture"), \
             patch.object(probe, "ensure_background_sampler"), \
             patch.object(probe, "ThreadingServer", return_value=unittest.mock.MagicMock()) as server, \
             patch.object(probe.threading, "Thread") as thread:
            self.assertEqual(probe.main(), 0)
            self.assertEqual(server.call_args.args[0], ("127.0.0.1", 21001))
            bound_targets = [c.kwargs["args"][:2] for c in thread.call_args_list]
            self.assertIn(("192.0.2.11", 21001), bound_targets)
            self.assertIn(("192.0.2.14", 21001), bound_targets)
            self.assertGreaterEqual(thread.return_value.start.call_count, 2)

    def test_http_error_payload_is_not_a_live_snapshot(self):
        for body in ({"ok": False}, {}, {"ok": True}, [], {"ok": True, "hardware": {}, "network": "invalid"}):
            with self.subTest(body=body), patch.object(self.collectors, "mini_read", return_value=(body, "fixture")):
                self.assertFalse(self.collectors.fetch_mini_snapshot()["online"])

    def test_overview_cold_start_without_horizon(self):
        c = self.collectors
        c.feishu_hub_push.load_hub_config.return_value = {}
        c.sleepless_control.CONTROLLER.status.return_value = {}
        inputs = {"mini_snap": {"online": False}}
        with patch.object(c, "_cached", side_effect=lambda key, ttl, read: inputs.get(key, {})):
            overview = c.build_overview_and_alerts()
        self.assertTrue(overview["ok"])
        self.assertEqual(overview["horizon_date"], dt.date.today().isoformat())
        self.assertFalse(overview["mini"]["online"])

    def test_overview_independent_sources_can_progress_together(self):
        c = self.collectors
        c.feishu_hub_push.load_hub_config.return_value = {}
        c.sleepless_control.CONTROLLER.status.return_value = {}
        barrier = threading.Barrier(6)
        first = {'book_hw', 'book_net', 'book_procs', 'book_la', 'mini_snap', 'tailscale'}
        def read(key, ttl, fn):
            if key in first:
                barrier.wait(timeout=2)
            return {'online': False} if key == 'mini_snap' else {}
        with patch.object(c, '_cached', side_effect=read):
            overview = c.build_overview_and_alerts()
        self.assertTrue(overview['ok'])
        self.assertFalse(overview['mini']['online'])

    def test_mini_panel_uses_current_snapshot_even_with_saved_network_cache(self):
        n = self.network_control
        wifi = {"power_on": True, "connected": True, "ssid": "Fixture", "device": "en7", "ip": "192.0.2.7"}
        overview = {"online": True, "network": {"wifi": wifi, "proxy_1082_alive": False}}
        with patch.object(n.MINI, "read_command", return_value=("Fixture", "thunderbolt")) as run:
            panel = n.get_mini_wifi_panel(overview)
            self.assertEqual((panel["iface"], panel["ip"], panel["ssid"]), ("en7", wifi["ip"], "Fixture"))
            self.assertFalse(panel["shadowrocket_1082"])
            self.assertEqual(panel["saved_networks"], ["Fixture"])
            wifi.update(power_on=False, connected=False, ssid="", ip="")
            self.assertFalse(n.get_mini_wifi_panel(overview)["power_on"])
            for snapshot in ({}, {"online": False, "network": overview["network"]}, {**overview, "stale": True}):
                offline = n.get_mini_wifi_panel(snapshot)
                self.assertFalse(offline["ok"])
                self.assertFalse(offline["ssid"] or offline["ip"] or offline["shadowrocket_1082"])
            self.assertEqual(run.call_count, 1)

    def test_local_and_probe_wifi_disconnected(self):
        p, n = self.mini_probe, self.network_control
        def read(cmd, **kwargs):
            if cmd[-1] == "SPAirPortDataType":
                return "Interfaces:\n  en0:\n    Status: Not Connected\n"
            if "-getairportpower" in cmd:
                return "Wi-Fi Power (en0): On"
            raise OSError()
        with patch.object(subprocess, "check_output", side_effect=read):
            self.assertFalse(p._read_wifi_info("en0", force=True)["connected"])
        with patch.object(n, "_run", return_value=(1, "", "")):
            self.assertFalse(n.get_local_wifi_panel()["ssid"])

    def test_wifi_scan_parses_profiler_and_rejects_invalid_output(self):
        n = self.network_control
        payload = {"SPAirPortDataType": [{"spairport_airport_interfaces": [{
            "spairport_current_network_information": {"_name": "Fixture"},
            "spairport_airport_other_local_wireless_networks": [{"_name": "Other"}],
        }]}]}
        def read(cmd, **kwargs):
            if "system_profiler" not in cmd:
                return 1, "", "unsupported command"
            return 0, json.dumps(payload), ""
        with patch.object(n, "_run", side_effect=read), patch.object(n, "_mini_probe_get", return_value={}), \
             patch.object(n.MINI, "read_command", return_value=(json.dumps(payload), "thunderbolt")):
            for host in ("book", "mini"):
                with self.subTest(host=host):
                    scan = n.scan_wifi_networks(host)
                    self.assertTrue(scan["ok"])
                    self.assertEqual([x["current"] for x in scan["networks"]], [True, False])
        for output in ("invalid output", "{}"):
            with patch.object(n, "_run", return_value=(0, output, "")):
                self.assertFalse(n.scan_wifi_networks("book")["ok"])

    def test_empty_remote_scan_is_success_without_ssh(self):
        n = self.network_control
        with patch.object(n, "_mini_probe_get", return_value={"ok": True, "networks": []}), patch.object(n.MINI, "read_command") as run:
            run.return_value = 1, "", ""
            self.assertTrue(n.scan_wifi_networks("mini")["ok"])
            run.assert_not_called()
        with patch.object(n, "_run") as run:
            run.return_value = 1, "", ""
            self.assertFalse(n.scan_wifi_networks("unknown")["ok"])
            run.assert_not_called()

    def test_wifi_actions_report_command_and_readback_failures(self):
        n = self.network_control
        stable = {"ip": "192.168.0.10", "router": "192.0.2.15"}
        changed = {"ip": "192.168.31.20", "router": "192.168.31.1"}
        with patch.object(n, "_detect_wifi_iface_local", return_value="en0"), \
             patch.object(n.time, "sleep"), \
             patch.object(n, "_local_wifi_link_fingerprint", return_value=stable):
            with patch.object(n, "_run", return_value=(0, "", "** Error: could not join")):
                self.assertEqual(n.switch_wifi("book", "Fixture")["status"], "rejected")
            with patch.object(n, "_run", return_value=(0, "", "")) as run, \
                 patch.object(n, "_local_wifi_association", return_value=("", {})):
                self.assertEqual(n.switch_wifi("book", "Fixture")["status"], "unknown")
                run.assert_called_once()
            with patch.object(n, "_run", return_value=(0, "", "")) as run, \
                 patch.object(n, "_local_wifi_association", side_effect=[("Other", {}), ("Fixture", {})]):
                self.assertEqual(n.switch_wifi("book", "Fixture")["status"], "confirmed")
                run.assert_called_once()
            with patch.object(n, "_run", return_value=(1, "", "")):
                res = n.toggle_wifi_power("book", True)
                self.assertFalse(res["ok"])
                self.assertFalse(res.get("power_on"))
                self.assertNotIn("已开启", res["message"])
        with patch.object(n, "_detect_wifi_iface_local", return_value="en0"), \
             patch.object(n.time, "sleep"), \
             patch.object(n, "_local_wifi_association", return_value=("", {})), \
             patch.object(n, "_local_wifi_link_fingerprint", side_effect=[stable, changed]), \
             patch.object(n, "_run", return_value=(0, "", "** Error: could not join")):
            res = n.switch_wifi("book", "Fixture")
            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "changed_unverified")
            self.assertEqual(res["after"]["router"], "192.168.31.1")
        with patch.object(n.MINI, "write_probe_with_route", side_effect=mini_transport.ProbeUnavailable()):
            with patch.object(n.MINI, "write_command", return_value=("NOT SCHEDULED", "thunderbolt")):
                self.assertFalse(n.switch_wifi("mini", "Fixture")["ok"])
            with patch.object(n.MINI, "write_command", return_value=("SCHEDULED", "thunderbolt")):
                self.assertEqual(n.switch_wifi("mini", "Fixture").get("status"), "scheduled")

    def test_wifi_current_association_uses_helper_and_never_a_stale_scan(self):
        n = self.network_control
        helper = self.temp / "wifi-helper"
        helper.touch()
        with patch.object(n, "WIFI_HELPER_BIN", helper), patch.object(n, "_WIFI_SCAN_CACHE", {"book": {"current_ssid": "Previous"}}):
            hidden = (0, json.dumps({"ok": True, "iface": "en0", "ssid": "<redacted>"}), "")
            real = (0, json.dumps({"ok": True, "iface": "en0", "ssid": "Fixture"}), "")
            with patch.object(n, "_run", side_effect=[hidden, (0, "You are not associated with an AirPort network.", "")]):
                self.assertEqual(n._local_wifi_association("en0")[0], "")
            with patch.object(n, "_run", return_value=real) as run:
                self.assertEqual(n._local_wifi_association("en0")[0], "Fixture")
                run.assert_called_once()

    def test_app_launch_waits_for_open_result(self):
        t = self.system_telemetry
        with patch.object(subprocess, "Popen"), patch.object(subprocess, "run") as run:
            for rc in (1, 0):
                run.return_value = subprocess.CompletedProcess([], rc)
                self.assertEqual(t.launch_local_app("Finder")["ok"], rc == 0)
            self.assertFalse(t.launch_local_app("unknown fixture")["ok"])

    def test_mini_writes_do_not_fallback_after_refusal_or_unknown_receipt(self):
        n, c = self.network_control, self.collectors
        for action, accepted in (
            (lambda: n.switch_wifi("mini", "Fixture"), "scheduled"),
            (c.open_mini_fan_ui, "opened"),
            (lambda: c.run_mini_hermes_cron("fixture-id"), "submitted"),
        ):
            with self.subTest(action=accepted), patch.object(n.MINI, "write_command") as ssh:
                with patch.object(n.MINI, "write_probe_with_route", return_value=({"ok": True, "status": "scheduled"}, "tailscale")):
                    self.assertEqual(action()["status"], accepted)
                with patch.object(n.MINI, "write_probe_with_route", return_value=({"ok": False}, "tailscale")):
                    self.assertEqual(action()["status"], "rejected")
                with patch.object(n.MINI, "write_probe_with_route", return_value=({}, "tailscale")):
                    self.assertEqual(action()["status"], "unknown")
                for error, status in (
                    (urllib.error.HTTPError("http://fixture/route", 403, "refused", {}, None), "rejected"),
                    (mini_transport.UnconfirmedWrite("fixture"), "unknown"),
                ):
                    with patch.object(n.MINI, "write_probe_with_route", side_effect=error):
                        self.assertEqual(action()["status"], status)
                self.assertEqual(ssh.call_count, 0)
                ssh.return_value = "SCHEDULED", "tailscale_ssh"
                with patch.object(n.MINI, "write_probe_with_route", side_effect=mini_transport.ProbeUnavailable):
                    self.assertEqual(action()["status"], accepted)
                self.assertEqual(ssh.call_count, 1)

    def test_self_heal_consumes_same_run_and_current_report_schema(self):
        p = self.mini_probe
        p.STATE_DIR.mkdir(parents=True)
        report = {"ok": False, "role": "mini", "checked_at": "sample", "issues": ["fixture issue"],
                  "services": [{"name": "one", "alive": True, "healed": True}, {"name": "two", "alive": False}]}
        (p.STATE_DIR / "self-heal-status.json").write_text(json.dumps(report))
        status = p.sample_self_heal_status()
        self.assertEqual((status["host"], status["checks_ok"], status["checks_total"]), ("mini", 1, 2))
        self.assertEqual(status["healed"], ["one"])
        for stdout, expected in [(json.dumps(report), False), (json.dumps({**report, "ok": True, "issues": []}), True), ("", False)]:
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout, "")):
                self.assertEqual(p.run_local_self_heal()["ok"], expected)

    def test_mobile_table_and_named_devices_match_topology(self):
        c, v = self.collectors, self.v2_collectors
        ident = "00000000-0000-0000-0000-00000000000"
        rows = [
            f"One  host  {ident}1 (UDID)  disconnected  iPhone 15  physical",
            f"Two  host  {ident}2  available (paired)  iPhone 16 (iPhone17,3)",
            f"Three  host  {ident}3 (UDID)  not connected  iPad Air  physical",
        ]
        with patch.object(subprocess, "check_output", return_value="Name  Host  Identifier  State  Model\n----\n" + "\n".join(rows)):
            devices = c.collect_apple_mobile_devices()
        self.assertEqual({d["name"]: d["online"] for d in devices}, {"One": False, "Two": True, "Three": False})
        topology = v.build_enhanced_topology3d({"mobiles": devices}, {}, {}, {})
        iphone = next(n for n in topology["nodes"] if n["id"] == "hw_iphone")
        self.assertEqual((iphone["label"], iphone["status"]), ("Two", "ok"))

    def test_node_reads_overview_peer_and_distinguishes_missing_route(self):
        t = self.system_telemetry
        peer = {"name": "fixture-mini", "online": True, "direct": False, "relay": "fixture",
                "tx_bytes": 2_000_000_000, "rx_bytes": 1_000_000_000}
        ov = {"mini": {"online": True}, "tailscale": {"ok": True, "peers": [peer]}}
        with patch.object(t, "collect_deep_system_telemetry", return_value={}):
            node = t.inspect_factory_node("hw-mini", overview=ov)
            metrics = {m["k"]: m["v"] for m in node["metrics"]}
            self.assertIn("fixture", metrics["Tailscale 路径"])
            self.assertNotIn("--", metrics["累计传输"])
            ov["tailscale"]["peers"].clear()
            node = t.inspect_factory_node("hw-mini", overview=ov)
            self.assertNotIn("P2P", next(m["v"] for m in node["metrics"] if m["k"] == "Tailscale 路径"))

    def test_failed_counter_poll_does_not_create_a_recovery_spike(self):
        p = self.mini_probe
        header = "Name Mtu Network Address Ipkts Ierrs Ibytes Opkts Oerrs Obytes Coll\n"
        def row(rx, tx):
            return header + f"en0 1500 <Link#4> fixture 10 0 {rx} 12 0 {tx} 0\n"
        now = [10.]
        with patch.object(p, "_detect_wifi_device", return_value="en0"), patch.object(p, "_read_wifi_info", return_value={}), \
             patch.object(subprocess, "check_output", side_effect=[row(10_000, 6000), OSError(), row(10_020, 6010)]), \
             patch.object(socket, "create_connection", side_effect=OSError()), \
             patch.object(p.time, "monotonic", side_effect=lambda: now[0]):
            p._sample_network_once()
            now[0] += 1
            lost = p._sample_network_once()
            self.assertIsNone(lost.get("total_rx_bytes"))
            self.assertIsNone(lost["down_bps"])
            self.assertIsNone(lost["up_bps"])
            self.assertIsNone(lost["counter_sample_at"])
            now[0] += 1
            rec = p._sample_network_once()
            self.assertEqual((rec["down_bps"], rec["up_bps"]), (10.0, 5.0))
            self.assertEqual((rec["total_rx_bytes"], rec["total_tx_bytes"]), (10_020, 6010))

    def test_daily_traffic_accepts_legacy_decimal_and_exact_counters(self):
        v = self.v2_collectors
        v.collect_daily_traffic_summary({"total_rx_gb": 1.00}, {})
        out = v.collect_daily_traffic_summary({"total_rx_gb": 1.01}, {"total_rx_bytes": 0})
        self.assertEqual(out["book"]["today_rx_mb"], round(10_000_000 / 2**20, 2))
        out = v.collect_daily_traffic_summary({"total_rx_bytes": 1_010_000_000}, {"total_rx_bytes": 2**20})
        self.assertEqual(out["mini"]["today_rx_mb"], 1)
        v.collect_daily_traffic_summary({}, {})
        out = v.collect_daily_traffic_summary({"total_rx_bytes": 1_010_000_000 + 2**20}, {"total_rx_bytes": 2**20})
        self.assertEqual(out["book"]["today_rx_mb"], round((10_000_000 + 2**20) / 2**20, 2))

    def test_missing_network_rate_is_not_reported_as_zero(self):
        v = self.v2_collectors
        out = v.collect_daily_traffic_summary({"down_bps": None, "up_bps": None}, {"down_bps": 0, "up_bps": 1024})
        self.assertIsNone(out["book"]["rx_kbps"])
        self.assertEqual(out["mini"]["rx_kbps"], 0)
        self.assertIsNone(out["combined"]["rx_kbps"])
        self.assertIsNone(out["combined"]["tx_kbps"])

    def test_legacy_daily_state_keeps_accumulation_on_upgrade(self):
        v = self.v2_collectors
        v.STATE_DIR.mkdir(parents=True)
        v.TRAFFIC_FILE.write_text(json.dumps({"date": dt.date.today().isoformat(),
            "book_last_rx": 2**30, "book_acc_rx": 2**20, "mini_last_rx": 0}))
        out = v.collect_daily_traffic_summary({"total_rx_bytes": 1_000_000_000}, {"total_rx_bytes": 50_000_000})
        self.assertEqual((out["book"]["today_rx_mb"], out["mini"]["today_rx_mb"]), (1, 0))

    def test_cron_delivery_and_trigger_status_use_originating_host(self):
        p, v = self.mini_probe, self.v2_collectors
        p.HERMES_CRON_JOBS.parent.mkdir(parents=True)
        p.HERMES_CRON_JOBS.write_text(json.dumps({"jobs": [
            {"id": "one", "schedule": {"kind": "cron", "expr": "0 22 * * *"}, "next_run_at": "next",
             "deliver": "feishu", "last_status": "success", "last_delivery_error": "delivery_failed"},
            {"id": "two", "last_status": "error"}, {"id": "three", "enabled": False},
        ]}))
        label = "local.dual-mac-fandai-guard"
        ov = {"book": {"launch_agents": [{"label": label, "healthy": False}]},
              "mini": {"online": True, "hermes_crons": p.sample_hermes_crons(),
                       "launch_agents": [{"label": label, "healthy": True}]}}
        tasks = {t["id"]: t for t in v.collect_automations_center(ov, {})["tasks"]}
        self.assertEqual((tasks["cron_one"]["status"], tasks["cron_one"]["next_run"]), ("warn", "next"))
        self.assertEqual(tasks["cron_one"]["trigger_label"], "定时 · 每天 22:00")
        self.assertIn("飞书", tasks["cron_one"]["deliver_target"])
        self.assertEqual((tasks["cron_two"]["status"], tasks["cron_three"]["status"]), ("warn", "paused"))
        self.assertEqual(tasks["evt_fandai_guard"]["status"], "warn")
        self.assertNotEqual(tasks["evt_dingtalk_filter"]["status"], "ok")
        ov["book"]["launch_agents"][0]["healthy"] = True
        ov["mini"]["online"] = False
        tasks = {t["id"]: t for t in v.collect_automations_center(ov, {})["tasks"]}
        self.assertEqual(tasks["evt_fandai_guard"]["status"], "ok")
        self.assertNotEqual(tasks["cron_one"]["status"], "ok")

    def test_scheduler_collects_others_when_an_independent_source_fails(self):
        p = self.mini_probe
        class EndPoll(BaseException):
            pass
        observed = []
        workers = []
        def make_worker(*, target, **kwargs):
            workers.append(target)
            return Mock()
        now = [10.]
        def pause(seconds):
            now[0] += seconds
            if now[0] >= 23:
                raise EndPoll()
        real_time = p.time
        class TimeProxy:
            def __getattr__(self, name):
                return getattr(real_time, name)

            def sleep(self, seconds):
                pause(seconds)

            def monotonic(self):
                return now[0]

        threading_proxy = Mock(wraps=p.threading)
        threading_proxy.Thread = Mock(side_effect=make_worker)
        with ExitStack() as stack:
            # Replace only mini_probe's module bindings so the real scheduler threads
            # in other modules are not affected by this test's synthetic clock.
            stack.enter_context(patch.object(p, "threading", threading_proxy))
            stack.enter_context(patch.object(p, "time", TimeProxy()))
            stack.enter_context(patch.object(p._DETAIL_NETWORK_WAKE, "wait", side_effect=pause))
            stack.enter_context(patch.object(p._DETAIL_HARDWARE_WAKE, "wait", side_effect=pause))
            stack.enter_context(patch.object(p._DETAIL_CPU_WAKE, "wait", side_effect=pause))
            stack.enter_context(patch.object(p._DETAIL_MEMORY_WAKE, "wait", side_effect=pause))
            stack.enter_context(patch.object(p._DETAIL_SENSOR_WAKE, "wait", side_effect=pause))
            for name in ("_sample_network_once", "_sample_hardware_once", "_sample_fast_cpu", "_sample_fast_memory", "sample_top_processes",
                         "sample_factor_swarm_status", "sample_stock_health", "sample_launch_agents",
                         "sample_hermes_crons", "sample_self_heal_status"):
                def record(*args, key=name, **kwargs):
                    observed.append((key, now[0]))
                    if key == "sample_top_processes":
                        raise OSError("fixture")
                    return {}
                stack.enter_context(patch.object(p, name, side_effect=record))
            p.ensure_background_sampler()
            p.ensure_background_sampler()
            for target in workers:
                now[0] = 10.
                with self.assertRaises(EndPoll):
                    target()
        self.assertEqual([t for k, t in observed if k == "sample_stock_health"], [10., 16., 22.])
        self.assertEqual([t for k, t in observed if k == "sample_hermes_crons"], [10., 20.])
        self.assertEqual([t for k, t in observed if k == "_sample_hardware_once"], [10., 18.])

    def test_upstream_failure_does_not_turn_into_quote_or_audit_success(self):
        v = self.v2_collectors
        with patch.object(v, "_http_json", return_value={"ok": False, "error": "offline"}):
            self.assertFalse(v.query_live_quotes("000001")["ok"])
        with patch.object(v, "_http_json", return_value={"rows": [], "missing": ["FIXTURE"]}):
            self.assertTrue(v.query_live_quotes("FIXTURE")["ok"])
        for body, ok in [("invalid", False), ('{"project_exists":false}', False),
                         ('{"project_exists":true,"recent_summaries":[]}', True)]:
            with patch.object(subprocess, "check_output", return_value=body):
                self.assertEqual(v.trigger_quant_self_evolve()["ok"], ok)


    def test_tailscale_daemon_and_peer_availability(self):
        c, n = self.collectors, self.network_control
        stopped = {"BackendState": "Stopped", "Self": {}, "Peer": {}}
        with patch.object(pathlib.Path, "exists", return_value=True), \
             patch.object(subprocess, "check_output", return_value=json.dumps(stopped)), \
             patch.object(n, "_run", return_value=(0, json.dumps(stopped), "")):
            self.assertFalse(c.collect_tailscale()["ok"])
            self.assertFalse(n.get_tailscale_detail()["ok"])
        overview = {"ok": False, "backend_state": "Stopped",
                    "peers": [{"is_self": True, "online": False, "name": "Fixture"}]}
        with patch.object(n, "_run", return_value=(1, "", "")):
            detail = n.get_tailscale_detail(overview)
            self.assertFalse(detail["ok"])
            self.assertFalse(detail["self"]["online"])
            self.assertEqual(detail["self"]["hostname"], "Fixture")
        peer = {"hostname": "fixture-mini", "online": False, "conn_mode": "离线"}
        running = {"ok": True, "peers": [peer]}
        with patch.object(n, "get_tailscale_detail", return_value=running), \
             patch.object(n, "get_local_wifi_panel", return_value={}), patch.object(n, "_run", return_value=(1, "", "")):
            def mesh():
                return next(x for x in n.build_network_hub({})["links_matrix"] if x["id"] == "tailscale_mesh")
            self.assertNotEqual(mesh()["status"], "ok")
            peer.update(online=True, conn_mode="直连 P2P")
            self.assertEqual((mesh()["status"], mesh()["mode"]), ("ok", "直连 P2P"))

    def test_probe_actions_report_observed_power_connectivity_and_ping(self):
        p = self.mini_probe
        def proc(code=0):
            return subprocess.CompletedProcess([], code, "", "")
        with patch.object(p, "_detect_wifi_device", return_value="en0"), patch.object(socket, "gethostname", return_value="fixture"), \
             patch.object(p.time, "sleep"), patch.object(p, "_read_wifi_info", return_value={"power_on": True, "connected": False}):
            with patch.object(subprocess, "run", return_value=proc()):
                self.assertFalse(p.manage_wifi("reconnect")["ok"])
                self.assertFalse(p.manage_wifi("off")["ok"])
                self.assertTrue(p.manage_wifi("on")["ok"])
            with patch.object(subprocess, "run", side_effect=[subprocess.TimeoutExpired(["fixture"], 1), proc()]) as action:
                self.assertFalse(p.manage_wifi("reconnect")["ok"])
                self.assertEqual(action.call_args_list[-1].args[0][-1], "on")
            with patch.object(subprocess, "run", return_value=proc(1)):
                self.assertFalse(p.ping_targets()["ok"])
            with patch.object(subprocess, "run", side_effect=[proc(), proc(), proc(1)]):
                result = p.ping_targets()
                self.assertFalse(result["ok"])
                self.assertEqual([r["ok"] for r in result["results"]], [True, True, False])
            with patch.object(subprocess, "run", return_value=proc()):
                self.assertTrue(p.ping_targets()["ok"])

    def test_gemini_node_shows_only_its_observed_responses(self):
        t = self.system_telemetry
        trace = {"ts": "10:00", "app_type": "fixture", "provider_name": "example", "model": "other",
                 "status_code": 200, "cache_pct": 0, "latency_ms": 3}
        mp = {"trace": {"traces": [trace]}}
        with patch.object(t, "collect_deep_system_telemetry", return_value={}), \
             patch.object(t, "_lsof_port_info", return_value=[{"pid": 7}]):
            def node():
                return t.inspect_factory_node("m-gemini", magpie_state=mp)
            self.assertFalse(node()["items"])
            self.assertNotIn(node()["status"], ("live", "ok"))
            traced = {**trace, "model": "gemini-fixture", "status_code": 502}
            mp["trace"]["traces"].append(traced)
            self.assertIn("502", node()["status_text"])
            self.assertEqual((node()["status"], len(node()["items"])), ("err", 1))
            traced["status_code"] = 200
            self.assertIn("200", node()["status_text"])

    def test_stale_traffic_samples_cannot_double_count(self):
        v = self.v2_collectors
        def sample(seq, mb):
            return v.collect_daily_traffic_summary({"counter_sample_at": seq, "total_rx_bytes": mb * 2**20}, {})
        sample(100, 10)
        sample(102, 12)
        sample(101, 11)
        self.assertEqual(sample(103, 13)["book"]["today_rx_mb"], 3)
        self.assertEqual(sample(104, 1)["book"]["today_rx_mb"], 3)
        self.assertEqual(sample(105, 2)["book"]["today_rx_mb"], 4)

    def test_log_reader_accepts_only_log_files_and_exact_directories(self):
        p = self.mini_probe
        # Use logical paths only. No file is opened, even if validation regresses.
        root = pathlib.Path("/fixture/state")
        with patch.object(p, "STATE_DIR", root), patch.object(pathlib.Path, "is_file", return_value=False):
            self.assertEqual(p.read_log_tail(str(root / "service.log"))["reason"], "log_not_found")
            self.assertEqual(p.read_log_tail(str(root / "settings.json"))["reason"], "not_a_log_file")
            self.assertEqual(p.read_log_tail("/fixture/state-archive/service.log")["reason"], "path_outside_allowed_log_dirs")

    def test_automation_node_reports_actual_task_error(self):
        t = self.system_telemetry
        item = {"name": "fixture", "summary": "", "status": "warn", "error_zh": "fixture delivery error"}
        with patch.object(t, "collect_deep_system_telemetry", return_value={}):
            empty = t.inspect_factory_node("sw-hermes", automations={})
            self.assertNotEqual(empty["status"], "ok")
            failed = t.inspect_factory_node("sw-hermes", automations={"tasks": [item]})
            self.assertEqual(failed["items"][0]["v"], item["error_zh"])


    def test_snapshot_handler_cold_and_ready_without_synchronous_slow_reads(self):
        p = self.mini_probe
        handler = object.__new__(p.make_handler(""))
        handler.path = "/snapshot"
        handler._auth_ok = lambda: True
        handler._send = Mock()
        with patch.object(p, "sample_hardware", return_value={}), patch.object(p, "sample_network_and_wifi", return_value={}), \
             patch.object(p, "sample_launch_agents") as read_tasks:
            handler.do_GET()
            status, cold = handler._send.call_args.args
            self.assertEqual((status, cold["launch_agents"]), (200, []))
            self.assertIn("launch_agents", cold["unavailable_collectors"])
            self.assertEqual(cold["gateway_activity"]["source"], "unavailable")
            with patch.dict(p._SLOW_CACHE, {"launch_agents": [], "gateway_activity": {"source": "ok", "routes": []}}):
                handler.do_GET()
                ready = handler._send.call_args.args[1]
            self.assertNotIn("launch_agents", ready["unavailable_collectors"])
            self.assertEqual(ready["gateway_activity"]["source"], "ok")
            read_tasks.assert_not_called()

    def test_feishu_delivery_failure_does_not_imply_missing_credentials(self):
        c = self.collectors
        c.feishu_hub_push.load_hub_config.return_value = {}
        c.sleepless_control.CONTROLLER.status.return_value = {}
        cron = {"id": "fixture", "last_status": "delivery_failed", "deliver": "feishu"}
        inputs = {"mini_snap": {"online": True, "hermes_crons": [cron]}}
        with patch.object(c, "_cached", side_effect=lambda key, ttl, read: inputs.get(key, {})):
            alerts = c.build_overview_and_alerts()["alerts"]
            self.assertFalse(any(a["category"] == "自动化推送" for a in alerts))
            cron["last_delivery_error"] = "app_id or app_secret not found"
            alerts = c.build_overview_and_alerts()["alerts"]
            self.assertTrue(any(a["category"] == "自动化推送" for a in alerts))

    def test_log_tail_reads_synthetic_stream_with_existing_filters(self):
        p = self.mini_probe
        data = io.StringIO("".join(f"{i} {'WARN' if i % 2 else 'INFO'}\n" for i in range(20)))
        with patch.object(pathlib.Path, "is_file", return_value=True), patch.object(pathlib.Path, "open", return_value=data):
            result = p.read_log_tail(str(p.STATE_DIR / "fixture.log"), lines=10, level="warn")
        self.assertEqual(result["total_lines"], 20)
        self.assertEqual(result["lines"], [f"{i} WARN" for i in range(11, 20, 2)])


    def test_incomplete_direct_probe_read_uses_existing_readonly_fallback(self):
        c = self.collectors
        payload = b'{"ok":true,"hardware":{}}'
        reply = b"HTTP/1.0 200 OK\r\nContent-Length: " + str(len(payload)).encode() + b"\r\n\r\n" + payload
        stream = Mock()
        stream.makefile.return_value = io.BytesIO(reply[:-3])
        direct = http.client.HTTPResponse(stream)
        direct.begin()
        with patch.object(c.MINI, "_thunderbolt_active", return_value=True), \
             patch.object(http.client, "HTTPConnection") as conn, \
             patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, reply, b"")) as fallback:
            conn.return_value.getresponse.return_value = direct
            result = c.fetch_mini_snapshot()
            self.assertTrue(result["online"])
            self.assertEqual(result["probe_transport"], "ssh_lan")
            fallback.assert_called_once()
            fallback.reset_mock()
            conn.return_value.getresponse.side_effect = urllib.error.HTTPError("http://example.invalid", 403, "denied", {}, None)
            self.assertFalse(c.fetch_mini_snapshot()["online"])
            fallback.assert_not_called()


    def test_both_topology_nodes_use_observed_lid_state_and_ownership(self):
        cases = [
            ({"active": False, "lid_label": "合盖防休眠已开（本工具） · 待恢复"}, "合盖防休眠已开（本工具） · 待恢复"),
            ({"active": False, "power": {"sleep_disabled": True}, "lid_pmset_applied": True}, "合盖防休眠已开（本工具）"),
            ({"active": False, "power": {"sleep_disabled": True}}, "合盖防休眠已开（来源未确认）"),
            ({"active": True, "power": {"sleep_disabled": False}}, "合盖防休眠已关"),
            ({"active": True, "power": {"sleep_disabled": None}}, "合盖防休眠状态未知"),
            ({"active": False, "lid_restore_pending": True}, "合盖防休眠状态未知 · 待恢复"),
        ]
        for sleepless, expected in cases:
            with self.subTest(expected=expected):
                topology = self.v2_collectors.build_enhanced_topology3d({}, {}, {}, sleepless)
                nodes = {n["id"]: n for n in topology["nodes"]}
                self.assertIn(expected, nodes["hw_book"]["sub"])
                self.assertEqual(nodes["app_browsers"]["metric"], expected)


if __name__ == "__main__":
    unittest.main()
