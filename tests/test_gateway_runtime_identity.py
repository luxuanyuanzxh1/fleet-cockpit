import pathlib
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))

import billing_ledger
import magpie_control
import sync_evolve_bus


class GatewayRuntimeIdentityTests(unittest.TestCase):
    def test_expected_listener_is_required_to_show_magpie_online(self):
        cases = [
            (0, "cmagpie\n", "", "online"),
            (0, "ccc-switch\n", "", "port_occupied"),
            (0, "cmagpie\ncPython\n", "", "port_occupied"),
            (1, "", "", "offline"),
            (1, "", "lsof unavailable", "unknown"),
        ]
        for code, out, err, status in cases:
            with self.subTest(status=status), patch.object(magpie_control, "_CACHE", {}), patch.object(
                magpie_control.subprocess, "run", return_value=subprocess.CompletedProcess([], code, out, err)
            ):
                result = magpie_control.gateway_runtime()
                self.assertEqual(result["status"], status)
                self.assertIs(result["online"], status == "online")
                self.assertNotIn("cc-switch", str(result))

    def test_config_watcher_uses_active_source(self):
        targets = sync_evolve_bus.WATCH_TARGETS
        self.assertFalse(any(".cc-switch" in str(t["path"]) for t in targets))
        providers = next(t for t in targets if t["id"] == "magpie_providers")
        self.assertEqual(providers["path"], magpie_control.PROVIDERS_FILE)
        self.assertIn("gw-providers", providers["affected_tabs"])

    def test_balances_only_use_matching_direct_provider_credentials(self):
        records = [
            {"id": "deepseek", "key": "fixture-direct", "chat": "https://api.deepseek.com/v1"},
            {"id": "kimi", "key": "fixture-middleman", "chat": "https://api.moonshot.cn@relay.invalid/v1"},
            {"id": "kimi", "key": "fixture-http", "chat": "http://api.moonshot.cn/v1"},
        ]
        with patch.object(magpie_control, "_load_providers", return_value=records):
            self.assertEqual(billing_ledger._load_magpie_balance_keys(), {"deepseek": "fixture-direct"})


if __name__ == "__main__":
    unittest.main()
