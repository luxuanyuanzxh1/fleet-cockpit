"""A real usage-file change invalidates only request-related snapshots."""
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))
import collectors
import sync_evolve_bus


class MagpieUsageEventsTests(unittest.TestCase):
    def test_skill_observation_only_invalidates_library_and_emits_on_change(self):
        bus = sync_evolve_bus.SyncEvolveBus()
        bus._invalidate_cb = collectors.invalidate_cache
        with collectors._CACHE_LOCK:
            collectors._CACHE.update({key: (0, object()) for key in ("magpie", "resp:magpie", "book_hw")})
        with patch.object(sync_evolve_bus.magpie_control, "invalidate_cache") as invalidate:
            bus.observe_skills((("a", 1, 2),))
            bus.observe_skills((("a", 1, 2),))
            invalidate.assert_not_called()
            bus.observe_skills((("a", 2, 2),))
            invalidate.assert_called_once_with("installed_skills")
        _, event = bus.latest_version()
        self.assertEqual(event["source"], "watch:skill_inventory")
        self.assertEqual(event["affected_tabs"], ["gw-skills"])
        with collectors._CACHE_LOCK:
            self.assertNotIn("resp:magpie", collectors._CACHE)
            self.assertIn("book_hw", collectors._CACHE)
            collectors._CACHE.clear()

    def test_project_and_port_check_emits_only_when_the_result_changes(self):
        bus = sync_evolve_bus.SyncEvolveBus()
        bus._invalidate_cb = collectors.invalidate_cache
        same = {"ok": True, "complete": True, "unavailable_hosts": [], "static_duplicates": 0,
                "unregistered": 1, "wildcard_exposed": 0, "tunnels_failed": 0}
        changed = {**same, "unregistered": 2}
        projects = [{"name": "demo", "running_ports": [20002]}]
        with collectors._CACHE_LOCK:
            collectors._CACHE.update({key: (0, object()) for key in ("port_audit", "ports", "projects", "book_hw")})
        with patch.object(collectors, "collect_port_audit", side_effect=[same, same, changed]), \
             patch.object(collectors, "collect_projects_index", return_value=projects):
            bus._check_projects_and_ports()
            bus._check_projects_and_ports()
            self.assertIsNone(bus.latest_version()[1])
            bus._check_projects_and_ports()
        _, event = bus.latest_version()
        self.assertEqual(event["source"], "watch:projects_ports")
        self.assertEqual(event["affected_tabs"], ["projects", "overview"])
        with collectors._CACHE_LOCK:
            self.assertNotIn("port_audit", collectors._CACHE)
            self.assertNotIn("projects", collectors._CACHE)
            self.assertIn("book_hw", collectors._CACHE)
            collectors._CACHE.clear()

    def test_project_port_count_does_not_stop_the_check(self):
        audit = {"ok": True, "complete": True, "unavailable_hosts": [], "static_duplicates": 0,
                 "unregistered": 0, "wildcard_exposed": 0, "tunnels_failed": 0}
        shapes = (2, "20002", "20002, 24002", [20002], (20002,), {20002}, {"20002": "running"}, None, True)
        for value in shapes:
            bus = sync_evolve_bus.SyncEvolveBus()
            with self.subTest(value=value), \
                 patch.object(collectors, "collect_port_audit", return_value=audit), \
                 patch.object(collectors, "collect_projects_index", return_value=[
                     {"name": "demo", "running_ports": value},
                 ]):
                bus._check_projects_and_ports()
                bus._check_projects_and_ports()
            self.assertIsNone(bus.latest_version()[1])

    def test_tool_configuration_change_emits_only_mcp_update_without_reading_config(self):
        with tempfile.TemporaryDirectory() as folder:
            config = pathlib.Path(folder) / "config.toml"
            config.write_text("private configuration", encoding="utf-8")
            target = {"id": "mcp_config_test", "label": "客户端工具配置", "path": config,
                      "cache_prefix": "library_event", "affected_tabs": ["gw-mcp"]}
            bus = sync_evolve_bus.SyncEvolveBus()
            bus._mtimes[target["id"]] = bus._stat_file(config)
            config.write_text("changed private configuration", encoding="utf-8")
            with patch.object(sync_evolve_bus, "WATCH_TARGETS", [target]), \
                 patch.object(sync_evolve_bus.time, "sleep", side_effect=[None, StopIteration]), \
                 patch.object(sync_evolve_bus.magpie_control, "invalidate_cache") as invalidate:
                with self.assertRaises(StopIteration):
                    bus._loop()
            invalidate.assert_called_once_with("library")
            _, event = bus.latest_version()
            self.assertEqual(event["source"], "watch:mcp_config_test")
            self.assertEqual(event["affected_tabs"], ["gw-mcp"])
            self.assertNotIn("private", str(event))
    def test_multiple_changes_are_delivered_in_order_and_overflow_is_reported(self):
        bus = sync_evolve_bus.SyncEvolveBus()
        for index in range(62):
            bus.emit_change("fixture", str(index))
        version, events, gap = bus.events_since(61)
        self.assertEqual(version, 63)
        self.assertEqual([event["version"] for event in events], [62, 63])
        self.assertFalse(gap)
        _, events, gap = bus.events_since(1)
        self.assertTrue(gap)
        self.assertEqual(len(events), 60)
        self.assertEqual(events[0]["version"], 4)

    def test_usage_change_invalidates_request_data_and_emits_event(self):
        with tempfile.TemporaryDirectory() as folder:
            usage = pathlib.Path(folder) / "usage.jsonl"
            usage.write_text("", encoding="utf-8")
            target = next(row for row in sync_evolve_bus.WATCH_TARGETS if row["id"] == "magpie_usage")
            target = {**target, "path": usage}
            bus = sync_evolve_bus.SyncEvolveBus()
            bus._mtimes[target["id"]] = bus._stat_file(usage)
            bus._invalidate_cb = collectors.invalidate_cache
            with collectors._CACHE_LOCK:
                collectors._CACHE.update({key: (0, object()) for key in (
                    "monitor", "resp:monitor", "magpie", "resp:magpie", "ccs_today_kpi",
                    "resp:ccs_analytics:today", "ports", "book_hw",
                )})
            usage.write_text('{"status":200}\n', encoding="utf-8")
            with patch.object(sync_evolve_bus, "WATCH_TARGETS", [target]), \
                 patch.object(sync_evolve_bus.time, "sleep", side_effect=[None, StopIteration]), \
                 patch.object(sync_evolve_bus.magpie_control, "invalidate_cache") as invalidate:
                with self.assertRaises(StopIteration):
                    bus._loop()
            invalidate.assert_called_once_with("usage")
            version, event = bus.latest_version()
            self.assertGreater(version, 1)
            self.assertEqual(event["source"], "watch:magpie_usage")
            self.assertIn("gw-logs", event["affected_tabs"])
            with collectors._CACHE_LOCK:
                self.assertNotIn("resp:monitor", collectors._CACHE)
                self.assertNotIn("resp:ccs_analytics:today", collectors._CACHE)
                self.assertIn("ports", collectors._CACHE)
                self.assertIn("book_hw", collectors._CACHE)
                collectors._CACHE.clear()


if __name__ == "__main__":
    unittest.main()
