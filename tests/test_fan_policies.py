import http.client
import io
import pathlib
import sys
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))
import book_fan
import mini_fan
import mini_probe


def _mini_panel(mode, temp=75.0, thermal=0):
    return {
        "mode": mode,
        "rpm": 1000 if mode == "auto" else 4900,
        "percent": 20 if mode == "auto" else 100,
        "temperature_c": temp,
        "thermal_state": thermal,
    }


class BookFanPolicyTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.tmp = pathlib.Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(book_fan, "POLICY_FILE", self.tmp / "book_fan_policy.json"))

    def test_curve_math_and_hysteresis(self):
        pol = {"start_temp_c": 70.0, "max_temp_c": 90.0, "hysteresis_c": 5.0, "min_pct": 30, "max_pct": 100}
        self.assertEqual(book_fan.compute_curve_target_pct(70.0, 0, pol, False)[0], 30)
        self.assertEqual(book_fan.compute_curve_target_pct(80.0, 0, pol, True)[0], 65)
        self.assertEqual(book_fan.compute_curve_target_pct(95.0, 0, pol, True)[0], 100)
        # Inside hysteresis band (65..70): hold current state
        self.assertIsNone(book_fan.compute_curve_target_pct(67.5, 0, pol, True)[0])
        # At/below stop temp (65): return to system auto (0)
        self.assertEqual(book_fan.compute_curve_target_pct(65.0, 0, pol, True)[0], 0)
        # Critical thermal state restores system auto
        self.assertEqual(book_fan.compute_curve_target_pct(85.0, 3, pol, True)[0], 0)

    def test_tick_policy_engages_and_restores_auto(self):
        smc_auto = {"available": True, "mode": "auto", "rpm": 2500, "min_rpm": 2317, "max_rpm": 6550, "target_rpm": 2500, "percent": 4}
        smc_manual = {"available": True, "mode": "manual", "rpm": 4200, "min_rpm": 2317, "max_rpm": 6550, "target_rpm": 4200, "percent": 44}
        writes = []

        with patch.object(book_fan, "is_writable", return_value=True), \
             patch.object(book_fan, "read_smc", return_value=smc_auto), \
             patch.object(book_fan, "_write_smc", side_effect=lambda a, r=0: (writes.append((a, r)), {"ok": True})[1]), \
             patch.object(book_fan.mini_probe, "sample_hardware", return_value={"temperature_c": 76.0, "thermal_state": 0}):
            res = book_fan.apply_action({"action": "auto_curve", "preset": "balanced"})
            self.assertTrue(res["ok"])
            self.assertEqual(writes[-1][0], "manual")
            self.assertGreater(writes[-1][1], 2317)

        with patch.object(book_fan, "is_writable", return_value=True), \
             patch.object(book_fan, "read_smc", return_value=smc_manual), \
             patch.object(book_fan, "_write_smc", side_effect=lambda a, r=0: (writes.append((a, r)), {"ok": True})[1]), \
             patch.object(book_fan.mini_probe, "sample_hardware", return_value={"temperature_c": 64.0, "thermal_state": 0}):
            book_fan.tick_policy()
            self.assertEqual(writes[-1], ("auto", 0))

    def test_uninstalled_helper_preserves_policy_and_prompts_install(self):
        smc_auto = {"available": True, "mode": "auto", "rpm": 2500, "min_rpm": 2317, "max_rpm": 6550, "target_rpm": 2500, "percent": 4}
        with patch.object(book_fan, "is_writable", return_value=False), \
             patch.object(book_fan, "read_smc", return_value=smc_auto), \
             patch.object(book_fan.mini_probe, "sample_hardware", return_value={"temperature_c": 74.0, "thermal_state": 0}):
            res = book_fan.apply_action({"action": "auto_curve", "start_temp_c": 68, "hysteresis_c": 4})
            self.assertFalse(res["ok"])
            self.assertTrue(res["needs_install"])
            self.assertEqual(book_fan.load_policy()["start_temp_c"], 68.0)


class MiniFanPolicyTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = pathlib.Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.lease = directory / "lease.json"
        self.ready = directory / "watching.json"
        self.policy = directory / "policy.json"
        for name, path in {"STATE": directory, "LEASE": self.lease, "READY": self.ready, "POLICY_FILE": self.policy}.items():
            stack.enter_context(patch.object(mini_fan, name, path))
        stack.enter_context(patch.object(mini_fan, "_verify_vendor"))

    def test_mini_auto_curve_switches_between_auto_and_max_with_hysteresis(self):
        with patch.object(mini_fan, "_open_panel", return_value=_mini_panel("auto", temp=78.0)), \
             patch.object(mini_fan, "_set_mode", return_value=_mini_panel("max", temp=78.0)) as set_mode:
            res = mini_fan.apply_policy({"action": "auto_curve", "start_temp_c": 76.0, "hysteresis_c": 6.0})
            self.assertEqual(res["policy"]["mode"], "auto_curve")
            set_mode.assert_called_once()
            self.assertEqual(mini_fan._load(self.lease)["kind"], "policy")

        # Inside hysteresis band (70..76): stays max without toggling
        with patch.object(mini_fan, "_open_panel", return_value=_mini_panel("max", temp=72.0)), \
             patch.object(mini_fan, "_set_mode") as set_mode:
            mini_fan.tick_policy()
            set_mode.assert_not_called()

        # At/below stop temp (70.0): restores auto and removes policy lease
        with patch.object(mini_fan, "_open_panel", return_value=_mini_panel("max", temp=69.5)), \
             patch.object(mini_fan, "_set_mode", return_value=_mini_panel("auto", temp=69.5)) as set_mode:
            mini_fan.tick_policy()
            set_mode.assert_called_once()
            self.assertFalse(self.lease.exists())

    def test_fan_policy_endpoint_requires_loopback_and_token(self):
        handler = object.__new__(mini_probe.make_handler("secret-tok"))
        handler.headers = http.client.HTTPMessage()
        handler.client_address = ("192.0.2.11", 0)
        handler.path = "/fan/policy"
        handler.request_version = "HTTP/1.1"
        handler.wfile = io.BytesIO()
        handler.send_response = lambda *a: None
        handler.send_header = lambda *a: None
        handler.end_headers = lambda: None
        handler.do_GET()
        self.assertIn(b"unauthorized", handler.wfile.getvalue())


if __name__ == "__main__":
    unittest.main()
