#!/usr/bin/env python3
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import hermes_incident_bus  # noqa: E402


class TestHermesIncidentBus(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp_dir = pathlib.Path(self._tmp.name)
        self._orig_state_dir = hermes_incident_bus.STATE_DIR
        self._orig_state_file = hermes_incident_bus.STATE_FILE
        self._orig_lock_file = hermes_incident_bus.LOCK_FILE
        hermes_incident_bus.STATE_DIR = tmp_dir
        hermes_incident_bus.STATE_FILE = tmp_dir / "hermes_incident_bus.json"
        hermes_incident_bus.LOCK_FILE = tmp_dir / "hermes_incident_bus.lock"
        self.bus = hermes_incident_bus.HermesIncidentBus()

    def tearDown(self) -> None:
        hermes_incident_bus.STATE_DIR = self._orig_state_dir
        hermes_incident_bus.STATE_FILE = self._orig_state_file
        hermes_incident_bus.LOCK_FILE = self._orig_lock_file
        self._tmp.cleanup()

    def test_classify_tiers(self) -> None:
        self.assertEqual(hermes_incident_bus.classify_incident("", "HTTP 503 upstream timeout"), ("L1", "api_failure"))
        self.assertEqual(hermes_incident_bus.classify_incident("", "sqlite3 OperationalError: database schema mismatch"), ("L2", "data_mutation"))
        self.assertEqual(hermes_incident_bus.classify_incident("", "401 unauthorized cookie expired"), ("L3", "permission_auth"))

    def test_noise_filtered(self) -> None:
        r = self.bus.report_incident(source="test", error="HTTP 499 client closed request", sync=True)
        self.assertTrue(r.get("ok"))
        self.assertTrue(r.get("ignored"))
        self.assertEqual(r.get("reason"), "noise_filtered")

    def test_dry_run_does_not_dispatch_or_consume_quota(self) -> None:
        with mock.patch("alert_dispatcher.dispatch_alert_to_agent") as m_disp:
            r = self.bus.report_incident(
                source="ui-drill",
                endpoint="/api/magpie/probe",
                host="mini",
                error="HTTP 502 bad gateway",
                dry_run=True,
                sync=True,
            )
            self.assertTrue(r.get("ok"))
            self.assertFalse(r.get("dispatched"))
            self.assertEqual(r["incident"]["status"], "dry_run_ok")
            self.assertEqual(r["incident"]["tier"], "L1")
            m_disp.assert_not_called()
            st = self.bus.get_status()
            self.assertEqual(st["dispatches_last_hour"], 0)

    def test_real_dispatch_and_cooldown_suppression(self) -> None:
        with mock.patch("alert_dispatcher.dispatch_alert_to_agent", return_value={"ok": True, "peer": "mini-hermes"}) as m_disp, \
             mock.patch("interflow_bus.record_feedback", return_value={"ok": True}):
            r1 = self.bus.report_incident(
                source="cockpit-action",
                endpoint="/api/fan/set",
                host="mini",
                error="HTTPError 503 service unavailable",
                dry_run=False,
                sync=True,
            )
            self.assertTrue(r1.get("dispatched"))
            self.assertEqual(r1["incident"]["status"], "dispatched")
            self.assertEqual(m_disp.call_count, 1)

            # Same fingerprint within cooldown should be suppressed
            r2 = self.bus.report_incident(
                source="cockpit-action",
                endpoint="/api/fan/set",
                host="mini",
                error="HTTPError 503 service unavailable",
                dry_run=False,
                sync=True,
            )
            self.assertFalse(r2.get("dispatched"))
            self.assertTrue(str(r2.get("reason", "")).startswith("cooldown_"))
            self.assertEqual(m_disp.call_count, 1)

    def test_hourly_cap(self) -> None:
        self.bus.update_config({"max_dispatches_per_hour": 2})
        with mock.patch("alert_dispatcher.dispatch_alert_to_agent", return_value={"ok": True}) as m_disp, \
             mock.patch("interflow_bus.record_feedback", return_value={"ok": True}):
            r1 = self.bus.report_incident(source="s", endpoint="/a", error="502 err 1", sync=True)
            r2 = self.bus.report_incident(source="s", endpoint="/b", error="502 err 2", sync=True)
            r3 = self.bus.report_incident(source="s", endpoint="/c", error="502 err 3", sync=True)
            self.assertTrue(r1.get("dispatched"))
            self.assertTrue(r2.get("dispatched"))
            self.assertFalse(r3.get("dispatched"))
            self.assertEqual(r3.get("reason"), "hourly_cap_2")
            self.assertEqual(m_disp.call_count, 2)


if __name__ == "__main__":
    unittest.main()
