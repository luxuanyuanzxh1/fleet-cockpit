"""Exercise the HTTP dispatcher without opening network connections or starting services."""
import importlib.util
import io
import json
import mimetypes
import pathlib
import sys
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch


BACKEND = pathlib.Path(__file__).resolve().parents[1] / "backend"
INTEGRATIONS = (
    "agent_task_guard", "benchmark_auto_updater", "billing_ledger", "book_fan",
    "capability_router", "magpie_control", "chatgpt_oauth_pool", "codex_continuity",
    "codex_self_evolve", "collectors", "dsh_cockpit_runtime", "feishu_hub_push",
    "gateway_proxy_engine", "interflow_bus", "login_hub", "macos_settings",
    "magpie_optimizer", "mini_probe", "model_benchmarks", "model_evaluation",
    "model_failover", "need_radar_rsi", "network_control", "personal_benchmark_studio",
    "quick_note_agent", "sleepless_control", "super_agent_dispatcher", "sync_evolve_bus",
    "system_telemetry", "upstream_repo_watcher", "v2_collectors",
)


class DeviceActionTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.temp = pathlib.Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(pathlib.Path, "home", return_value=self.temp))
        stack.enter_context(patch.object(sys, "path", list(sys.path)))
        stack.enter_context(patch.object(mimetypes, "add_type"))
        stack.enter_context(patch("subprocess.Popen", side_effect=AssertionError("unexpected process")))
        stack.enter_context(patch("socket.create_connection", side_effect=AssertionError("unexpected socket")))
        integrations = {name: Mock() for name in INTEGRATIONS}
        stack.enter_context(patch.dict(sys.modules, integrations))
        spec = importlib.util.spec_from_file_location("fixture_action_server", BACKEND / "server.py")
        self.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.server)
        self.action = self.server.run_action
        self.server.collectors.MINI_PROBE_URL = "http://example.invalid"
        self.server.collectors._load_probe_token.return_value = ""
        self.server.collectors.IPHONE_LOCK_FILE = self.temp / "device.json"
        self.server.magpie_optimizer.mask_text.return_value = {"masked": "", "count": 0, "findings": []}
        self.server.magpie_optimizer.DEFAULT_CONFIG = {
            "cache_affinity": {"enabled": True}, "stall_guard": {"enabled": True, "max_retries": 2},
            "privacy_masking": {"enabled": False, "mask_secrets": True, "mask_personal": True, "mask_private_ip": False},
        }

    def test_wifi_power_common_values_and_omitted_default(self):
        power = self.server.network_control.toggle_wifi_power
        cases = {
            False: [False, 0, 0.0, "0", " FaLsE ", "off", "NO", "n", "F", "否", "关"],
            True: [True, 1, 1.0, "1", " TrUe ", "on", "YES", "y", "T", "是", "开"],
        }
        for expected, values in cases.items():
            for value in values:
                with self.subTest(value=value):
                    self.action("/api/network/wifi-power", {"on": value})
                    self.assertIs(power.call_args.args[1], expected)
        self.action("/api/network/wifi-power", {})
        power.assert_called_with("book", True)

    def test_invalid_values_do_not_dispatch_or_write_device_state(self):
        for bad in (None, "", "  ", "maybe", 2, -1, 0.5, [], {}, ["on"]):
            for route, field in (("/api/network/wifi-power", "on"), ("/api/actions/iphone-lock", "locked")):
                with self.subTest(route=route, bad=bad):
                    result = self.action(route, {field: bad})
                    self.assertIs(result["ok"], False)
                    self.server.network_control.toggle_wifi_power.assert_not_called()
                    self.assertFalse(self.server.collectors.IPHONE_LOCK_FILE.exists())
        locked = self.action("/api/actions/iphone-lock", {"locked": "off"})
        self.assertIs(locked["locked"], False)
        self.assertIs(json.loads(self.server.collectors.IPHONE_LOCK_FILE.read_text())["locked"], False)

    def test_other_scalar_flags_reach_their_consumers_as_booleans(self):
        s = self.server
        cases = [
            ("/api/magpie/update-provider", "in_failover_queue", s.magpie_control.update_provider_settings, "in_failover_queue"),
            ("/api/magpie/toggle-matrix", "enabled", s.magpie_control.toggle_matrix_cell, 3),
            ("/api/magpie/toggle-skill-repo", "enabled", s.magpie_control.toggle_skill_repo, 2),
            ("/api/magpie/upsert-prompt", "enabled", s.magpie_control.upsert_prompt, 4),
            ("/api/magpie/mask-test", "record", s.magpie_optimizer.mask_text, "record"),
            ("/api/interflow/dispatch", "push_feishu", s.interflow_bus.dispatch_interflow, "push_feishu"),
            ("/api/actions/rsi-run", "check_registry", s.capability_router.run_daily_rsi, "check_registry"),
            ("/api/actions/need-scan", "use_llm", s.need_radar_rsi.run_daily_need_radar, "use_llm"),
            ("/api/sleepless/enable", "keep_display", s.sleepless_control.CONTROLLER.enable, "keep_display"),
            ("/api/sleepless/enable", "prevent_lid_sleep", s.sleepless_control.CONTROLLER.enable, "prevent_lid_sleep"),
        ]
        for route, field, method, argument in cases:
            with self.subTest(route=route, field=field):
                method.reset_mock()
                self.assertIs(self.action(route, {field: "unknown"})["ok"], False)
                method.assert_not_called()
                self.action(route, {field: "off"})
                args, kwargs = method.call_args
                self.assertIs(args[argument] if isinstance(argument, int) else kwargs[argument], False)
        self.action("/api/sleepless/enable", {})
        self.assertIsNone(s.sleepless_control.CONTROLLER.enable.call_args.kwargs["keep_display"])

    def test_quick_capture_validates_preview_and_sync_before_either_action(self):
        notes = self.server.quick_note_agent
        for payload in ({"preview": "yes", "sync_apple": "bad"}, {"preview": "bad", "sync_apple": True}):
            self.assertIs(self.action("/api/actions/quick-capture", {"text": "fixture", **payload})["ok"], False)
        self.assertFalse(notes.mock_calls)
        self.action("/api/actions/quick-capture", {"text": "fixture", "preview": "no", "sync_apple": "off"})
        self.assertIs(notes.capture_note.call_args.kwargs["sync_apple"], False)
        notes.reset_mock()
        result = self.action("/api/actions/quick-capture", {"text": "fixture", "preview": "yes"})
        self.assertTrue(result["preview"])
        notes.capture_note.assert_not_called()

    def test_forwarded_preferences_validate_the_whole_patch(self):
        s = self.server
        cases = [
            ("/api/sleepless/prefs", s.sleepless_control.CONTROLLER.update_prefs,
             {"keep_display": "off", "prevent_lid_sleep": "yes", "auto_off_low_power": "0", "battery_floor_pct": 25},
             {"keep_display": False, "prevent_lid_sleep": True, "auto_off_low_power": False, "battery_floor_pct": 25},
             {"prevent_lid_sleep": True, "auto_off_low_power": []}),
            ("/api/actions/evolution-policy", s.v2_collectors.save_evolution_policy,
             {"auto_archive_low_risk": "no"}, {"auto_archive_low_risk": False}, {"auto_archive_low_risk": ""}),
            ("/api/magpie/group/upsert", s.magpie_optimizer.upsert_routing_group,
             {"enabled": "no", "name": "fixture"}, {"enabled": False, "name": "fixture"}, {"enabled": {}}),
            ("/api/magpie/settings", s.magpie_optimizer.update_settings,
             {"stall_guard": {"enabled": "no", "max_retries": 2}, "privacy_masking": {"mask_private_ip": "1"}},
             {"stall_guard": {"enabled": False, "max_retries": 2}, "privacy_masking": {"mask_private_ip": True}},
             {"cache_affinity": {"enabled": "on"}, "privacy_masking": {"mask_personal": "bad"}}),
        ]
        for route, method, payload, expected, invalid in cases:
            with self.subTest(route=route):
                self.assertIs(self.action(route, invalid)["ok"], False)
                method.assert_not_called()
                before = json.dumps(payload)
                self.action(route, payload)
                self.assertEqual(method.call_args.args[0], expected)
                self.assertEqual(json.dumps(payload), before)

    def test_proxy_and_mcp_boolean_maps(self):
        s = self.server
        proxy = s.magpie_control.update_proxy_config
        for payload in ({"updates": {"enabled": True, "enable_logging": "bad"}},
                        {"enabled": "bad", "updates": {"enabled": True}}, {"updates": []}):
            self.assertIs(self.action("/api/magpie/proxy-config", payload)["ok"], False)
        proxy.assert_not_called()
        self.action("/api/magpie/proxy-config", {"app_type": "fixture", "enable_logging": "off"})
        proxy.assert_called_with("fixture", {"enable_logging": False})
        self.action("/api/magpie/proxy-config", {"app_type": "fixture", "enable_logging": True,
                    "updates": {"enable_logging": "no", "auto_failover_enabled": "1", "max_retries": 2}})
        proxy.assert_called_with("fixture", {"enable_logging": False, "auto_failover_enabled": True, "max_retries": 2})
        mcp = s.magpie_control.upsert_mcp_server
        for invalid in ([], {"enabled_codex": True, "enabled_other": "bad"}):
            self.assertIs(self.action("/api/magpie/upsert-mcp", {"enabled_agents": invalid})["ok"], False)
        mcp.assert_not_called()
        self.action("/api/magpie/upsert-mcp", {"enabled_agents": {"enabled_codex": "off", "enabled_other": "yes"}})
        self.assertEqual(mcp.call_args.args[-1], {"enabled_codex": False, "enabled_other": True})

    def test_rejected_http_action_emits_no_change_event(self):
        handler = object.__new__(self.server.CockpitHandler)
        payload = b'{"enabled":"bad"}'
        handler.path = "/api/magpie/toggle-matrix"
        handler.headers = {"Content-Length": str(len(payload))}
        handler.rfile = io.BytesIO(payload)
        handler._send_json = Mock()
        handler.do_POST()
        result = handler._send_json.call_args.args[1]
        self.assertIs(result["ok"], False)
        self.server.magpie_control.toggle_matrix_cell.assert_not_called()
        self.server.collectors.invalidate_cache.assert_not_called()
        self.server.sync_evolve_bus.BUS.emit_change.assert_not_called()

    def test_hardware_detail_focus_is_local_and_same_origin(self):
        handler = object.__new__(self.server.CockpitHandler)
        handler.path = "/api/hardware/detail-focus"
        handler.client_address = ("127.0.0.1", 12345)
        handler.headers = {
            "Content-Length": "2",
            "Content-Type": "application/json",
            "Host": "127.0.0.1:20002",
            "Origin": "http://127.0.0.1:20002",
        }
        handler.rfile = io.BytesIO(b'{}')
        handler._send_json = Mock()
        handler.do_POST()
        self.assertEqual(handler._send_json.call_args.args, (200, {"ok": True}))
        self.server.mini_probe.note_hardware_detail.assert_called_once()
        self.server.mini_probe.note_hardware_detail.reset_mock()
        handler.headers["Origin"] = "https://other.example"
        handler.rfile = io.BytesIO(b'{}')
        handler.do_POST()
        self.assertEqual(handler._send_json.call_args.args[0], 403)
        self.server.mini_probe.note_hardware_detail.assert_not_called()

    def test_live_pulse_reads_current_hardware_separately_from_stale_overview(self):
        s = self.server
        handler = object.__new__(s.CockpitHandler)
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler.wfile = io.BytesIO()
        overview = {"ts": "old", "health_score": 80, "pending_approvals": 1, "alerts": [],
                    "book": {"hardware": {"cpu_pct": 1}}, "mini": {"online": False}}
        mini = {"online": True, "hardware": {"cpu_pct": 31, "sampled_at": "mini-new"},
                "network": {"down_bps": 7, "counter_sample_at": 123}}
        activity = {
            "source": "ok",
            "observed_at": "2026-12-02T17:00:00+08:00",
            "routes": [
                {"app_type": "codex", "provider_id": "codex", "model": "gpt-fixture", "count": 1},
                {"app_type": "codex", "provider_id": "fandai-gemini", "model": "gemini-fixture", "count": 2},
            ],
        }
        snapshots = {
            "overview_brief": overview,
            "mini_snap": mini,
            "ai_live_activity": activity,
            "magpie_state": {},
        }
        s.collectors._cached.side_effect = lambda key, ttl, producer: snapshots[key]
        s.mini_probe.peek_hardware.return_value = {"cpu_pct": 42, "sampled_at": "book-new"}
        s.mini_probe.peek_network_and_wifi.return_value = {"down_bps": 8, "counter_sample_at": 124}
        s.sync_evolve_bus.BUS.latest_version.return_value = (1, None)
        s.sync_evolve_bus.BUS.events_since.return_value = (1, [], False)
        with patch.object(s.time, "sleep", side_effect=OSError("end fixture")):
            handler._serve_sse()
        payload = handler.wfile.getvalue().decode().split("data: ", 1)[1].strip()
        pulse = json.loads(payload)
        self.assertEqual((pulse["book_cpu"], pulse["book_hw_at"]), (42, "book-new"))
        self.assertEqual((pulse["mini_cpu"], pulse["mini_hw_at"]), (31, "mini-new"))
        self.assertEqual((pulse["book_net_at"], pulse["mini_net_at"]), (124, 123))
        self.assertTrue(pulse["mini_online"])
        self.assertEqual(pulse["ai_live"]["live_activity"], activity)

    def test_menu_summary_preserves_unknown_and_observed_zero(self):
        s = self.server
        handler = object.__new__(s.CockpitHandler)
        handler.path = '/api/menubar-summary'
        handler._send_cached_json = Mock()
        for online, hub_status, quote_count, requests, cost, expected in [
            (False, 'available', 9, 0, 0, (None, None)),
            (True, 'unavailable', 9, 1, 1.2, (None, 1.2)),
            (True, 'available', 0, 1, 0, (0, 0)),
            (True, 'available', 9, 2, 1.2, (9, 1.2)),
        ]:
            overview = {'ts': 'sample', 'mini': {'online': online, 'stock': {'realtime_hub': {'status': hub_status, 'quote_objects': quote_count}}},
                        'magpie_today': {'request_count': requests, 'total_cost_usd': cost}}
            s.collectors._cached.side_effect = lambda key, ttl, producer: overview if key == 'overview_brief' else {}
            handler._dispatch_get()
            sample = handler._send_cached_json.call_args.args[2]()
            self.assertEqual((sample['stock_quotes'], sample['observed_cost_usd']), expected)
            self.assertEqual(sample['cost_usd'], sample['observed_cost_usd'])
            self.assertEqual(sample['overview_at'], 'sample')

    def test_sse_replays_since_last_event_and_resyncs_after_server_restart(self):
        s = self.server
        overview = {"ts": "fixture", "health_score": 80, "pending_approvals": 0, "alerts": [], "book": {}, "mini": {}}
        s.collectors._cached.side_effect = lambda key, ttl, producer: overview if key == 'overview_brief' else {"online": False}
        s.mini_probe.peek_hardware.return_value = {}
        s.mini_probe.peek_network_and_wifi.return_value = {}
        for header, current, events, expected_start, gap, expect_resync in [
            ('1', 3, [{'version': 2, 'source': 'watch:mini_activity'}, {'version': 3, 'source': 'watch:skill_inventory'}], 1, False, False),
            ('1', 3, [{'version': 3, 'source': 'watch:skill_inventory'}], 1, True, True),
            ('1', 3, [], 1, False, True),
            ('99', 3, [], 3, False, True),
            ('invalid', 3, [], 3, False, True),
        ]:
            with self.subTest(header=header):
                handler = object.__new__(s.CockpitHandler)
                handler.headers = {'Last-Event-ID': header}
                handler.send_response = Mock()
                handler.send_header = Mock()
                handler.end_headers = Mock()
                handler.wfile = io.BytesIO()
                s.sync_evolve_bus.BUS.latest_version.return_value = (current, None)
                s.sync_evolve_bus.BUS.events_since.reset_mock()
                s.sync_evolve_bus.BUS.events_since.return_value = (current, list(events), gap)
                with patch.object(s.time, 'sleep', side_effect=OSError('end fixture')):
                    handler._serve_sse()
                s.sync_evolve_bus.BUS.events_since.assert_called_once_with(expected_start)
                wire = handler.wfile.getvalue().decode()
                self.assertEqual('watch:resync' in wire, expect_resync)
                if len(events) == 2:
                    self.assertIn('id: 2\nevent: change', wire)
                    self.assertIn('id: 3\nevent: change', wire)
                if expect_resync:
                    self.assertIn('gw-skills', wire)

    def test_mini_post_waits_for_probe_and_does_not_reissue_actions(self):
        budgets = {"/run-self-heal": 45, "/network/wifi": 34, "/restart-agent": 10}
        with patch.object(self.server.collectors.MINI, "write_probe") as sender:
            def respond(path, payload, timeout, routes):
                self.assertEqual(payload, {})
                self.assertEqual(routes[0], "thunderbolt" if path == "/network/wifi" else "tailscale")
                if timeout <= budgets[path]:
                    raise TimeoutError("fixture read budget expired")
                self.assertLessEqual(timeout, 60)
                return {"ok": True}
            sender.side_effect = respond
            for path in budgets:
                with self.subTest(path=path):
                    self.assertTrue(self.server._mini_post(path, {})["ok"])
            self.assertEqual(sender.call_count, len(budgets))
            sender.reset_mock()
            sender.side_effect = TimeoutError("fixture")
            with self.assertRaises(TimeoutError):
                self.server._mini_post("/run-self-heal", {})
            sender.assert_called_once()


if __name__ == "__main__":
    unittest.main()
