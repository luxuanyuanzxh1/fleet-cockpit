import json
import pathlib
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))

import server


class MiniGatewayHealthTests(unittest.TestCase):
    def test_live_magpie_evidence_corrects_old_monitor_missing_state(self):
        evidence = server._mini_gateway_evidence(json.dumps({
            "source_present": True,
            "process_running": True,
            "legacy_present": False,
        }), "thunderbolt")
        merged = server._merge_mini_gateway_health(
            {"time": "2026-12-01T19:40:08+08:00", "gateway": "missing", "scanner": "ok", "stale": False},
            evidence,
        )
        self.assertEqual((merged["gateway"], merged["scanner"]), ("ok", "ok"))
        self.assertEqual(merged["gateway_source"], "magpie")
        self.assertEqual(merged["gateway_reason"], "magpie_source_and_process")
        self.assertEqual(merged["gateway_transport"], "thunderbolt")

    def test_missing_magpie_and_legacy_database_stays_missing(self):
        evidence = server._mini_gateway_evidence(json.dumps({
            "source_present": False,
            "process_running": False,
            "legacy_present": False,
        }))
        merged = server._merge_mini_gateway_health({"gateway": "missing", "scanner": "ok"}, evidence)
        self.assertEqual(merged["gateway"], "missing")
        self.assertEqual(merged["gateway_reason"], "magpie_source_and_legacy_database_missing")

    def test_present_source_without_process_is_not_marked_healthy(self):
        evidence = server._mini_gateway_evidence(json.dumps({
            "source_present": True,
            "process_running": False,
            "legacy_present": False,
        }))
        merged = server._merge_mini_gateway_health({"gateway": "missing", "scanner": "ok"}, evidence)
        self.assertEqual(merged["gateway"], "unavailable")
        self.assertEqual(merged["gateway_reason"], "magpie_process_not_running")

    def test_probe_failure_is_unknown_and_does_not_fake_success(self):
        reader = Mock(side_effect=TimeoutError("fixture timeout"))
        evidence = server._probe_mini_gateway_state(reader)
        merged = server._merge_mini_gateway_health({"gateway": "missing", "scanner": "ok"}, evidence)
        self.assertEqual((merged["gateway"], merged["gateway_reason"]), ("unknown", "probe_unavailable"))

    def test_invalid_probe_payload_is_unknown(self):
        for raw in ("", "not-json", json.dumps({"source_present": True})):
            with self.subTest(raw=raw):
                evidence = server._mini_gateway_evidence(raw, "tailscale")
                self.assertEqual(evidence["state"], "unknown")
                self.assertEqual(evidence["transport"], "tailscale")

    def test_fresh_healthy_snapshot_is_not_overwritten_by_probe_failure(self):
        device = {"gateway": "ok", "scanner": "ok"}
        evidence = {"state": "unknown", "source": "probe", "reason": "probe_unavailable"}
        self.assertEqual(server._merge_mini_gateway_health(device, evidence), device)


if __name__ == "__main__":
    unittest.main()
