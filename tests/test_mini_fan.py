import http.client
import pathlib
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))
import mini_fan
import mini_probe
import mini_transport


def panel(mode):
    return {"mode": mode, "rpm": 1350 if mode == "auto" else 4900,
            "percent": 29 if mode == "auto" else 100, "temperature_c": 35.5, "thermal_state": 0}


class MiniFanTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = pathlib.Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.lease = directory / "lease.json"
        self.ready = directory / "watching.json"
        for name, path in {"STATE": directory, "LEASE": self.lease, "READY": self.ready}.items():
            stack.enter_context(patch.object(mini_fan, name, path))
        stack.enter_context(patch.object(mini_fan, "_verify_vendor"))

    def test_manual_owner_is_preserved_if_boost_requested(self):
        with patch.object(mini_fan, "_open_panel", return_value=panel("manual")), patch.object(mini_fan, "_set_mode") as change:
            self.assertFalse(mini_fan.execute("boost")["ok"])
            change.assert_not_called()
            self.assertFalse(self.lease.exists())

    def test_no_manual_write_until_watchdog_has_acknowledged_lease(self):
        with patch.object(mini_fan, "_open_panel", return_value=panel("auto")), \
             patch.object(mini_fan, "_set_mode") as change, \
             patch.object(mini_fan.time, "monotonic", side_effect=[0.0, 4.01]):
            result = mini_fan.execute("boost")
            self.assertFalse(result["ok"])
            self.assertIn("自动恢复", result["message"])
            change.assert_not_called()
            self.assertFalse(self.lease.exists())

    def test_expired_lease_restores_auto_independently(self):
        mini_fan._save(self.lease, {"id": "fixture", "until": 10})
        with patch.object(mini_fan, "_open_panel", return_value=panel("max")), \
             patch.object(mini_fan, "_set_mode", return_value=panel("auto")) as change, \
             patch.object(mini_fan.time, "time", return_value=12):
            mini_fan.watch()
            change.assert_called_once_with(panel("max"), "auto")
            self.assertFalse(self.lease.exists())

    def test_normal_thermal_pressure_allows_boost_on_a_warm_cpu(self):
        warm = {**panel("auto"), "temperature_c": 81.0}
        save = mini_fan._save

        def acknowledge(path, data):
            save(path, data)
            if path == self.lease:
                save(self.ready, {"id": data["id"]})

        with patch.object(mini_fan, "_open_panel", return_value=warm), \
             patch.object(mini_fan, "_set_mode", return_value=panel("max")) as change, \
             patch.object(mini_fan, "_save", side_effect=acknowledge):
            self.assertTrue(mini_fan.execute("boost")["ok"])
            change.assert_called_once_with(warm, "max")

    def test_fan_requires_both_loopback_and_explicit_token(self):
        handler = object.__new__(mini_probe.make_handler("fixture"))
        handler.headers = http.client.HTTPMessage()
        handler.client_address = ("127.0.0.1", 0)
        self.assertFalse(handler._fan_authorized())
        handler.headers["Authorization"] = "Bearer fixture"
        self.assertTrue(handler._fan_authorized())
        handler.client_address = ("192.0.2.11", 0)
        self.assertFalse(handler._fan_authorized())

    def test_private_probe_prefers_tailscale_when_cable_is_disconnected(self):
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"status: inactive")):
            self.assertEqual(mini_transport.MINI.ssh_probe_routes(), ("tailscale_ssh", "thunderbolt"))
