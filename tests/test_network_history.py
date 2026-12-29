import datetime as dt
import pathlib
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))
from history_ranges import history_window
import magpie_control
import network_control


class DashboardHistoryTests(unittest.TestCase):
    def test_custom_calendar_includes_both_days_and_rejects_inverted_ranges(self):
        now = dt.datetime(2026, 11, 30, 12)
        window = history_window("custom", "2026-11-03", "2026-11-06", now=now)
        self.assertEqual(window.keys(), ["2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"])
        hours = history_window("24h", now=now).keys()
        self.assertEqual((len(hours), hours[0], hours[-1]), (24, "2026-11-29 13:00", "2026-11-30 12:00"))
        self.assertEqual(history_window("1y", now=now).keys()[0], "2025-12")
        for a, b in (("2026-11-06", "2026-11-03"), ("2025-11-01", "2026-11-30"), ("2026-11-30", "2026-12-01")):
            with self.assertRaises(ValueError):
                history_window("custom", a, b, now=now)

    def test_thunderbolt_uses_its_own_counters_and_rebases_large_gaps(self):
        yesterday = dt.date.today() - dt.timedelta(days=1)
        start = dt.datetime.combine(yesterday, dt.time(10))
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "history.sqlite"
            with patch.object(network_control, "INTERFACE_DB_PATH", path):
                for offset, tx, rx in ((0, 100, 200), (60, 120, 240), (120, 130, 250),
                                       (90, 125, 245), (4000, 500, 800), (4050, 510, 810), (4200, 5, 8)):
                    network_control._record_interface_traffic({
                        "thunderbolt": {"counter_sample_at": start.timestamp() + offset,
                                        "total_tx_bytes": tx, "total_rx_bytes": rx},
                    })
                result = network_control.get_transfer_history("thunderbolt", "custom", yesterday.isoformat(), yesterday.isoformat())
                self.assertEqual(result["points"][9]["rx_bytes"], None)
                self.assertEqual(result["points"][10]["rx_bytes"], 50)
                self.assertEqual(result["points"][11]["tx_bytes"], 10)
                self.assertTrue(all(x["tx_bytes"] is None for x in network_control.get_transfer_history("mini", "24h")["points"]))

    def test_tailscale_ranges_preserve_missing_buckets_and_boundaries(self):
        today = dt.date.today()
        prior = today - dt.timedelta(days=1)
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "tailscale.sqlite"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE ts_hourly (hour_key TEXT, tx_bytes INTEGER, rx_bytes INTEGER)")
                db.executemany("INSERT INTO ts_hourly VALUES (?, ?, ?)", [
                    (f"{prior} 23:00", 90, 91), (f"{today} 00:00", 2, 3), (f"{today} 00:00", 5, 7),
                ])
            with patch.object(network_control, "TS_DB_PATH", path):
                result = network_control.get_transfer_history("tailscale", "today")
        self.assertEqual(result["points"][0]["tx_bytes"], 7)
        self.assertEqual(result["points"][0]["rx_bytes"], 10)
        self.assertIsNone(result["points"][1]["tx_bytes"])
        self.assertEqual(result["available_from"], f"{prior} 23:00")

    def test_usage_chart_total_and_selected_days_use_the_same_requests(self):
        now = dt.datetime.now()
        base = now.replace(hour=0, minute=0, second=0, microsecond=0)
        yesterday = base - dt.timedelta(days=1)
        entries = [
            {"t": yesterday.replace(hour=23).isoformat(), "agent": "codex", "model": "alpha", "status": 200, "in": 999},
            {"t": base.isoformat(), "agent": "codex", "model": "alpha", "status": 200, "in": 10},
            {"t": base.replace(hour=1).isoformat(), "agent": "claude", "model": "beta", "status": 429},
        ]
        with patch.object(magpie_control, "_load_usage", return_value=entries):
            today = magpie_control.get_usage_analytics(period="today")
            custom = magpie_control.get_usage_analytics(period="custom", start=yesterday.date().isoformat(),
                                                       end=now.date().isoformat(), app_type="codex")
        self.assertEqual(today["totals"]["input_tokens"], 10)
        self.assertEqual(today["totals"]["requests"], sum(p["requests"] for p in today["timeline"]))
        self.assertEqual([p["requests"] for p in custom["timeline"]], [1, 1])
        self.assertEqual(custom["totals"]["errors"], 0)


if __name__ == "__main__":
    unittest.main()
