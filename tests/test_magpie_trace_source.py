import datetime as dt
import json
import pathlib
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))

import magpie_optimizer
import magpie_control


class MagpieTraceSourceTests(unittest.TestCase):
    def test_request_receipts_never_infer_reply_from_the_route(self):
        event = {"agent":"Codex","req":"requested","model":"routed","host":"private-user@host",
                 "ep":"/v1/responses?secret=private","status":200,"in":2,"ms":9}
        events = [event, {**event, "served":"reported", "wire":"sent"},
                  {**event, "served":"reported", "status":429, "err":"private"},
                  {**event, "status":0, "agent":"private-user@host", "handed_on":True}]
        with patch.object(magpie_control, "_load_usage", return_value=events):
            rows = magpie_control.get_request_logs()["logs"]
            self.assertEqual(rows[0]["app_type"], "codex")
            self.assertEqual(rows[0]["requested_model"], "requested")
            self.assertEqual(rows[0]["routed_model"], "routed")
            self.assertEqual(rows[0]["actual_model"], "")
            self.assertEqual(rows[1]["sent_model"], "sent")
            self.assertEqual(rows[1]["served_model"], "reported")
            self.assertEqual(rows[2]["served_model"], "")
            self.assertEqual(rows[3]["outcome"], "handoff")
            self.assertNotIn("private", json.dumps(rows))
            self.assertEqual(len(magpie_control.get_request_logs(errors_only=True)["logs"]), 2)

    def test_graph_uses_gateway_receipts_and_keeps_missing_cost_unknown(self):
        when = dt.datetime.now(dt.timezone.utc).isoformat()
        event = {"t": when, "agent": "Gemini CLI", "provider": "test-provider", "model": "gemini-test",
                 "in": 100, "cache_read": 25, "status": 200, "ms": 8, "session": "private-session"}
        rows = [
            event, {**event, "status": 429, "err": "private-upstream-error"},
            {**event, "source": "reported", "model": "imported"},
            {**event, "provider": "https://do-not-export.invalid", "model": "invalid-provider"},
            {**event, "agent": "unknown raw label", "model": "invalid-agent"},
        ]
        with patch.object(magpie_control, "_load_usage", return_value=rows), patch.object(
            magpie_control, "_all_providers", return_value=[{"id": "test-provider", "name": "测试供应商"}]
        ):
            result = magpie_optimizer.build_live_decision_trace()
        self.assertEqual(result["source"], "magpie")
        self.assertEqual([r["status_code"] for r in result["traces"]], [200, 429])
        edge, = result["flow_edges"]
        self.assertEqual((edge["app_type"], edge["provider_name"], edge["count"], edge["cache_pct"]),
                         ("gemini", "测试供应商", 2, 25))
        self.assertIsNone(edge["cost_usd"])
        for value in ("private-session", "private-upstream-error", "imported", "invalid-provider", "invalid-agent"):
            self.assertNotIn(value, json.dumps(result))


    def test_usage_analytics_keeps_unpriced_cost_unknown_and_measures_cache(self):
        now = dt.datetime.now().replace(microsecond=0)
        rows = [
            {"t": now.isoformat(), "agent": "codex", "provider": "p", "model": "m",
             "in": 100, "out": 4, "cache_read": 25, "status": 200},
            {"t": now.isoformat(), "agent": "codex", "provider": "p", "model": "m",
             "in": 0, "out": 1, "cache_read": 0, "status": 200},
        ]
        with patch.object(magpie_control, "_load_usage", return_value=rows):
            result = magpie_control.get_usage_analytics(period="today")
        self.assertEqual(result["summary"]["request_count"], 2)
        self.assertIsNone(result["summary"]["total_cost_usd"])
        self.assertEqual(result["summary"]["cache_hit_rate"], 25.0)
        self.assertIsNone(result["totals"]["cost_usd"])
        empty = magpie_control._model_usage([{"model": "empty", "in": 0, "cache_read": 0, "status": 200}])
        self.assertIsNone(empty["empty"]["cache_hit_rate"])
        self.assertIsNone(empty["empty"]["cost_usd"])
        separate = magpie_control._model_usage([{"model": "separate", "in": 20, "cache_read": 80, "status": 200}])
        self.assertEqual(separate["separate"]["cache_hit_rate"], 80.0)



if __name__ == "__main__":
    unittest.main()
