"""Mac mini fan bridge output and failure-mapping contracts."""
from __future__ import annotations

import contextlib
import io
import json
import pathlib
import sys
import unittest
import urllib.error
from unittest.mock import Mock, patch

BACKEND = pathlib.Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))
import mini_fan_client


class MiniFanClientTests(unittest.TestCase):
    def run_client(self, *args):
        output = io.StringIO()
        with patch.object(sys, "argv", ["mini_fan_client.py", *args]), contextlib.redirect_stdout(output):
            mini_fan_client.main()
        return json.loads(output.getvalue())

    def test_status_reads_only_over_ssh_and_reports_transport(self):
        mini = Mock()
        mini.read_probe.return_value = ({"ok": True, "rpm": 1800}, "thunderbolt")
        with patch.object(mini_fan_client, "MINI", mini):
            result = self.run_client("status")
        self.assertEqual(result, {"ok": True, "rpm": 1800, "transport": "thunderbolt"})
        mini.read_probe.assert_called_once_with("/fan/status", 16, ssh_only=True)
        mini.write_probe.assert_not_called()

    def test_successful_auto_action_returns_native_write_reply(self):
        mini = Mock()
        mini.ssh_probe_routes.return_value = ("thunderbolt", "tailscale")
        mini.write_probe.return_value = {"ok": True, "mode": "auto"}
        with patch.object(mini_fan_client, "MINI", mini):
            result = self.run_client("auto")
        self.assertEqual(result, {"ok": True, "mode": "auto"})
        mini.write_probe.assert_called_once_with(
            "/fan/auto",
            None,
            17,
            ("thunderbolt", "tailscale"),
        )
        mini.read_probe.assert_not_called()

    def test_failed_boost_write_reads_back_current_state_and_keeps_action_error(self):
        mini = Mock()
        mini.ssh_probe_routes.return_value = ("thunderbolt",)
        mini.write_probe.return_value = {"ok": False, "message": "mode rejected"}
        mini.read_probe.return_value = ({"ok": True, "mode": "auto", "rpm": 1200}, "tailscale")
        with patch.object(mini_fan_client, "MINI", mini):
            result = self.run_client("boost")
        self.assertEqual(result, {
            "ok": True,
            "mode": "auto",
            "rpm": 1200,
            "transport": "tailscale",
            "action_error": "mode rejected",
        })
        mini.read_probe.assert_called_once_with("/fan/status", 8, ssh_only=True)

    def test_failed_write_with_unavailable_readback_preserves_write_error(self):
        mini = Mock()
        mini.ssh_probe_routes.return_value = ("thunderbolt",)
        mini.write_probe.return_value = {"ok": False, "message": "mode rejected"}
        mini.read_probe.return_value = ({"ok": False, "message": "offline"}, "tailscale")
        with patch.object(mini_fan_client, "MINI", mini):
            result = self.run_client("auto")
        self.assertEqual(result, {"ok": False, "message": "mode rejected"})

    def test_unconfirmed_write_has_a_refresh_confirmation_message(self):
        mini = Mock()
        mini.ssh_probe_routes.return_value = ("thunderbolt",)
        mini.write_probe.side_effect = mini_fan_client.UnconfirmedWrite("fixture")
        with patch.object(mini_fan_client, "MINI", mini):
            result = self.run_client("boost")
        self.assertEqual(result, {
            "ok": False,
            "message": "操作回执未知，请刷新确认 Mini 当前状态",
        })

    def test_http_and_os_errors_are_mapped_without_tracebacks(self):
        http_error = urllib.error.HTTPError(
            "https://mini.example/fan/status",
            503,
            "unavailable",
            None,
            None,
        )
        mini = Mock()
        mini.read_probe.side_effect = http_error
        with patch.object(mini_fan_client, "MINI", mini):
            result = self.run_client("status")
        self.assertEqual(result, {
            "ok": False,
            "http_status": 503,
            "message": "Mac mini 风扇接口返回 HTTP 503",
        })

        mini.read_probe.side_effect = OSError("offline")
        with patch.object(mini_fan_client, "MINI", mini):
            result = self.run_client("status")
        self.assertEqual(result, {
            "ok": False,
            "message": "Mac mini 风扇接口暂不可用",
        })

    def test_invalid_or_missing_action_does_not_touch_the_transport(self):
        mini = Mock()
        with patch.object(mini_fan_client, "MINI", mini):
            self.assertEqual(self.run_client("invalid"), {
                "ok": False,
                "message": "无效的风扇操作",
            })
            self.assertEqual(self.run_client(), {
                "ok": False,
                "message": "无效的风扇操作",
            })
        mini.method_calls.clear()
        self.assertEqual(mini.method_calls, [])


if __name__ == "__main__":
    unittest.main()
