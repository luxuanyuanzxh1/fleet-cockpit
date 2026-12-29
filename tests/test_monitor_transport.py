import datetime as dt
import json
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from unittest.mock import Mock
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))

import mini_transport
import monitor_usage


class TransportTests(unittest.TestCase):
    def setUp(self):
        token_file = Mock(read_text=Mock(return_value="fixture-only"))
        patcher = patch.object(mini_transport, "TOKEN_FILE", token_file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_thunderbolt_write_without_receipt_does_not_get_replayed_over_ssh(self):
        transport = mini_transport.MiniTransport()
        with patch.object(transport, "_thunderbolt_active", return_value=True), \
             patch.object(transport, "_http_keepalive", side_effect=[{"ok": True}, TimeoutError()]) as http, \
             patch.object(transport, "_ssh") as ssh:
            with self.assertRaises(mini_transport.UnconfirmedWrite):
                transport.write_probe_with_route("/network/switch-wifi", {"ssid": "Fixture"}, 8)
        self.assertEqual([call.args[:3] for call in http.call_args_list],
                         [("thunderbolt", "GET", "/health"), ("thunderbolt", "POST", "/network/switch-wifi")])
        self.assertEqual(ssh.call_count, 0)

    def test_probe_write_distinguishes_missing_operation_from_unknown_delivery(self):
        for status, error in (
            (404, mini_transport.ProbeUnavailable), (405, mini_transport.ProbeUnavailable),
            (403, urllib.error.HTTPError), (408, mini_transport.UnconfirmedWrite),
            (503, mini_transport.UnconfirmedWrite),
        ):
            transport = mini_transport.MiniTransport()
            http_error = urllib.error.HTTPError("http://fixture/route", status, "fixture", {}, None)
            with self.subTest(status=status), patch.object(transport, "_http", side_effect=[{"ok": True}, http_error]) as http:
                with self.assertRaises(error):
                    transport.write_probe_with_route("/launch", None, 8, preferred=("thunderbolt", "tailscale"))
                self.assertEqual([call.args[1] for call in http.call_args_list], ["GET", "POST"])

    def test_explicit_ssh_probe_uses_the_same_tunnel_for_preflight_and_write(self):
        transport = mini_transport.MiniTransport()
        body = b'{"ok":true}'
        response = b"HTTP/1.0 200 OK\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
        request_methods = []

        def fake_ssh(route, args, timeout, request):
            request_methods.append((route, request.split(b" ", 1)[0]))
            return subprocess.CompletedProcess([], 0, stdout=response, stderr=b"")

        with patch.object(transport, "_http_keepalive") as direct, \
             patch.object(transport, "_ssh", side_effect=fake_ssh):
            data, route = transport.write_probe_with_route("/fan/policy", None, 8, preferred=mini_transport.SSH_ROUTES)
        self.assertEqual((data, route), ({"ok": True}, "thunderbolt"))
        self.assertEqual(request_methods, [("thunderbolt", b"GET"), ("thunderbolt", b"POST")])
        self.assertEqual(direct.call_count, 0)

    def test_health_checks_return_fresh_protocol_specific_results(self):
        transport = mini_transport.MiniTransport()
        transport._record("tailscale_ssh", time.monotonic(), False)
        with patch.object(transport, "_thunderbolt_active", return_value=True), \
             patch.object(transport, "_http_keepalive", side_effect=[{}, {}]), \
             patch.object(transport, "_run", side_effect=[TimeoutError(), ""]) as ssh:
            http = transport.check_http_plane()
            self.assertEqual(set(http), {"thunderbolt", "tailscale"})
            fresh_ssh = transport.check_ssh()
        self.assertTrue(http["thunderbolt"]["ok"])
        self.assertFalse(fresh_ssh["thunderbolt_ssh"]["ok"])
        self.assertTrue(fresh_ssh["tailscale_ssh"]["ok"])
        self.assertEqual([call.args[0] for call in ssh.call_args_list], ["thunderbolt", "tailscale_ssh"])
        self.assertTrue(transport.status()["thunderbolt"]["ok"])

    def test_read_falls_back_and_skips_recently_failed_route(self):
        transport = mini_transport.MiniTransport()
        transport._http = Mock(side_effect=[TimeoutError(), {"ok": True}, {"ok": True}])
        with patch.object(transport, "_thunderbolt_active", return_value=True):
            self.assertEqual(transport.read_probe("/snapshot")[1], "tailscale")
            self.assertEqual(transport.read_probe("/snapshot")[1], "tailscale")
            self.assertEqual([args.args[0] for args in transport._http.call_args_list],
                             ["thunderbolt", "tailscale", "tailscale"])

    def test_auth_failure_is_preserved_and_does_not_try_another_link(self):
        transport = mini_transport.MiniTransport()
        transport._http = Mock(side_effect=urllib.error.HTTPError(
            "http://probe/snapshot", 401, "unauthorized", None, None
        ))
        with self.assertRaises(urllib.error.HTTPError):
            transport.read_probe("/snapshot")
        self.assertEqual(transport._http.call_count, 1)

    def test_snapshot_startup_prefers_wired_with_bounded_budget(self):
        transport = mini_transport.MiniTransport()
        transport._http = Mock(return_value={"ok": True})
        with patch.object(transport, "_thunderbolt_active", return_value=True):
            self.assertEqual(transport.read_probe("/snapshot")[1], "thunderbolt")
            self.assertLessEqual(transport._http.call_args.args[-1], 3)

    def test_auto_switches_to_tailscale_http_when_thunderbolt_unplugged(self):
        transport = mini_transport.MiniTransport()
        transport._http = Mock(return_value={"ok": True})
        with patch.object(transport, "_thunderbolt_active", return_value=False):
            data, route = transport.read_probe("/snapshot", timeout=8)
            self.assertEqual(route, "tailscale")
            self.assertEqual(data, {"ok": True})
            # Away on Tailscale DERP gets expanded budget (>=10s) and hits tailscale first
            self.assertEqual(transport._http.call_args.args[0], "tailscale")
            self.assertGreaterEqual(transport._http.call_args.args[-1], 5.0)
            # Active mode reflects tailscale_http when bridge0 is down and tailscale succeeded
            mode = transport.active_mode()
            self.assertEqual(mode["mode"], "tailscale_http")
            self.assertEqual(mode["preferred_route"], "tailscale")
        # Re-plugging Thunderbolt cable promotes mode automatically to thunderbolt_direct
        with patch.object(transport, "_thunderbolt_active", return_value=True):
            data2, route2 = transport.read_probe("/snapshot", timeout=8)
            self.assertEqual(route2, "thunderbolt")
            self.assertEqual(data2, {"ok": True})

    def test_write_checks_health_but_never_repeats_post_on_timeout(self):
        transport = mini_transport.MiniTransport()
        transport._http = Mock(side_effect=[TimeoutError(), {"ok": True}, TimeoutError()])
        with self.assertRaises(mini_transport.UnconfirmedWrite):
            transport.write_probe("/restart-agent", {"label": "local.example"}, 10)
        self.assertEqual([(c.args[0], c.args[1]) for c in transport._http.call_args_list],
                         [("tailscale", "GET"), ("thunderbolt", "GET"), ("thunderbolt", "POST")])


class UsageTests(unittest.TestCase):
    def test_magpie_usage_is_primary_and_legacy_database_is_the_fallback(self):
        with tempfile.TemporaryDirectory() as root:
            root = pathlib.Path(root)
            usage = root / "usage.jsonl"
            usage.write_text("\n".join([
                json.dumps({"t": "2026-11-27T10:00:00+08:00", "provider": "magpie-provider",
                            "model": "magpie-model", "in": 10, "out": 4, "cache_read": 3}),
                json.dumps({"t": "2026-11-27T10:00:01+08:00", "provider": "magpie-provider",
                            "model": "magpie-model", "in": 6, "out": 2, "cache_read": 1}),
            ]) + "\n", encoding="utf-8")
            start = dt.datetime(2026, 11, 27, tzinfo=monitor_usage.SHANGHAI)
            end = start + dt.timedelta(days=1)
            rows, state = monitor_usage._gateway_snapshot(start, end, root / "missing.db", usage)
            self.assertEqual(state, "ok")
            self.assertEqual((rows[0]["tool"], rows[0]["model"], rows[0]["messages"], rows[0]["tokens"]),
                             ("magpie-provider", "magpie-model", 2, 26))
            self.assertIsNone(rows[0]["cost_usd"])

            db = root / "legacy.db"
            conn = sqlite3.connect(db)
            conn.execute("""CREATE TABLE proxy_request_logs(
                created_at integer, app_type text, model text, request_model text,
                total_cost_usd real, input_tokens integer, cache_read_tokens integer,
                cache_creation_tokens integer, output_tokens integer, input_token_semantics integer)""")
            conn.execute("INSERT INTO proxy_request_logs VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (int(start.timestamp()), "legacy", "legacy-model", "", 1, 2, 0, 0, 1, 0))
            conn.commit()
            conn.close()
            rows, state = monitor_usage._gateway_snapshot(start, end, db, root / "missing.jsonl")
            self.assertEqual((state, rows[0]["model"]), ("ok", "legacy-model"))

    def test_gateway_counts_final_receipts_and_keeps_invalid_usage_unknown(self):
        with tempfile.TemporaryDirectory() as root:
            usage = pathlib.Path(root) / "usage.jsonl"
            receipt = {"t": "2026-11-27T10:00:00+08:00", "provider": "provider-id",
                       "model": "requested-model", "served": "served-model", "in": 12, "credits": 4}
            usage.write_text("\n".join(map(json.dumps, [
                "not a receipt", {**receipt, "status": 502, "handed_on": True},
                {**receipt, "in": "invalid"}, receipt,
            ])) + "\n", encoding="utf-8")
            start = dt.datetime(2026, 11, 27, tzinfo=monitor_usage.SHANGHAI)
            rows, state = monitor_usage._magpie_rows(usage, start, start + dt.timedelta(days=1))
            self.assertEqual(state, "ok")
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["model"], rows[0]["messages"]), ("served-model", 2))
            self.assertIsNone(rows[0]["input"])
            self.assertIsNone(rows[0]["tokens"])
            self.assertIsNone(rows[0]["cost_usd"])

    def test_gateway_uses_shanghai_day_and_deducts_preincluded_cache(self):
        with tempfile.TemporaryDirectory() as root:
            db = pathlib.Path(root) / "cc.db"
            start = dt.datetime(2026, 11, 27, tzinfo=monitor_usage.SHANGHAI)
            conn = sqlite3.connect(db)
            conn.execute("""CREATE TABLE proxy_request_logs(
                created_at integer, app_type text, model text, request_model text,
                total_cost_usd real, input_tokens integer, cache_read_tokens integer,
                cache_creation_tokens integer, output_tokens integer, input_token_semantics integer)""")
            conn.executemany("INSERT INTO proxy_request_logs VALUES(?,?,?,?,?,?,?,?,?,?)", [
                (int(start.timestamp()) - 1, "codex", "m", "", 9, 1, 0, 0, 0, 0),
                (int(start.timestamp()), "codex", "m", "", 1, 10, 7, 2, 4, 1),
                (int(start.timestamp()) + 1, "codex", "m", "", 2, 10, 7, 2, 4, 0),
            ])
            conn.commit()
            conn.close()
            rows, state = monitor_usage._gateway_rows(db, start, start + dt.timedelta(days=1))
            self.assertEqual(state, "ok")
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["date"], rows[0]["input"], rows[0]["cache_read"], rows[0]["tokens"], rows[0]["cost_usd"]),
                             ("2026-11-27", 13, 14, 39, 3))

    def test_archive_revisions_are_not_added_and_missing_components_stay_unknown(self):
        with tempfile.TemporaryDirectory() as root:
            p = pathlib.Path(root) / "daily.json"
            obs = {"client": "codex", "modelId": "m", "tokens": 21, "messages": 2, "cost": 0}
            d = "2026-11-27"
            p.write_text(json.dumps({"days": {d: {"observations": {"x": obs}}},
                                     "liveDays": {d: {"observations": {"x": {**obs, "tokens": 11}}}}}))
            rows = monitor_usage._archive_rows(p, d, d)
            item = rows[d][("codex", "m")]
            self.assertEqual(item["tokens"], 21)
            self.assertIsNone(item["cache_read"])
            self.assertEqual(item["cost_usd"], 0)

    def test_grouped_scanner_does_not_export_paths_or_raw_session(self):
        self.assertNotEqual(monitor_usage._opaque("session-user-original"), "session-user-original")
        self.assertNotIn("/private/", monitor_usage._project("/private/papers", "key"))
        self.assertEqual(monitor_usage._project("project-0073-Monitor", "key"), "project-0073-Monitor")

    def test_live_sessions_skips_online_cursor_sync_when_credentials_present(self):
        with tempfile.TemporaryDirectory() as root:
            home = pathlib.Path(root)
            cred = home / ".config/tokscale/cursor-credentials.json"
            cred.parent.mkdir(parents=True, exist_ok=True)
            cred.write_text("{}")
            scanner = home / "tokscale"
            scanner.write_text("#!/bin/sh\n")
            seen = []
            def fake_run(cmd, **kwargs):
                seen.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout=b'{"entries":[]}', stderr=b"")
            with patch.object(monitor_usage, "HOME", home), \
                 patch.object(monitor_usage, "SCANNER", scanner), \
                 patch.object(monitor_usage.subprocess, "run", side_effect=fake_run):
                rows, state = monitor_usage._live_sessions("2026-11-28")
            self.assertEqual((rows, state), ([], "ok"))
            clients_arg = seen[0][seen[0].index("--client") + 1]
            self.assertNotIn("cursor", clients_arg.split(","))


if __name__ == "__main__":
    unittest.main()
