import datetime as dt
import json
import pathlib
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))

from monitor_usage import _opaque
from workspace_routes import observe


class WorkspaceRouteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = pathlib.Path(temporary.name)
        self.now = dt.datetime(2026, 11, 29, 2, tzinfo=dt.timezone.utc)
        self.timestamp = int(self.now.timestamp())
        fake = patch('live_request_events._read_concurrency', return_value={'active': []})
        fake.start()
        self.addCleanup(fake.stop)

    def db(self, relative, sql, batches):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.executescript(sql)
            for statement, values in batches:
                conn.executemany(statement, values)

    def test_parallel_codex_threads_use_exact_identity_and_latest_attempts(self):
        ts = self.timestamp
        root, branch = "root-session-private", "branch-session-private"
        root_file, branch_file = "rollout-date-root", "rollout-date-root_branch"
        self.db(".codex/state_5.sqlite", """
            CREATE TABLE threads(id TEXT PRIMARY KEY, cwd TEXT, rollout_path TEXT,
              model TEXT, updated_at INTEGER, archived INTEGER);
        """, [("INSERT INTO threads VALUES (?,?,?,?,?,0)", [
            (root, "/Private/project-0073-control", f"/private/{root_file}.jsonl", "ccs-gemini/gemini-4-hydrogen", ts),
            (branch, "/Private/project-0072-quant", f"/private/{branch_file}.jsonl", "deepseek-v4", ts),
            ("unseen-session", "/Private/secret-work", "/private/unseen.jsonl", "gpt", ts),
        ])])
        self.db(".cc-switch/cc-switch.db", """
            CREATE TABLE proxy_request_logs(request_id TEXT, app_type TEXT, session_id TEXT,
              provider_id TEXT, request_model TEXT, model TEXT, status_code INTEGER,
              created_at INTEGER, error_message TEXT, data_source TEXT);
        """, [("INSERT INTO proxy_request_logs VALUES (?,?,?,?,?,?,?,?,?,?)", [
            ("fleet21003:one", "codex", root, "fandai", "ccs-gemini/gemini-4-hydrogen", "gemini-4-hydrogen", 429, ts-5, "not for export", "proxy"),
            ("fleet21003:two", "codex", root, "deepseek", "ccs-gemini/gemini-4-hydrogen", "deepseek-v4", 200, ts-5, None, "proxy"),
            ("fleet21003:three", "codex", branch, "deepseek", "deepseek-v4", "deepseek-v4", 502, ts-3, None, "proxy"),
            ("fleet21003:fake", "codex", "request-only-id", "fandai", "deepseek-v4", "same-model-wrong-session", 200, ts-1, None, "proxy"),
            ("session:codex:local-only", "codex", branch, "_codex_session", "gpt", "not-a-route", 200, ts-1, None, "codex_session"),
            ("fleet21003:off", "codex", root, "fandai", "gpt", "sse-error", 200, ts-7, "private error", "proxy"),
        ])])
        live = [
            {"tool": "codex", "session": _opaque(branch_file), "project": "project-0072-quant", "model": "deepseek-v4"},
            {"tool": "workbuddy", "session": "123456789abc", "project": "项目 abc123", "model": "hy4flash-free"},
        ]
        result = observe(self.home, live, "ok", self.now)
        rows = {s["session"]: s for s in result["sessions"]}
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[_opaque(root)]["workspace"], "project-0073")
        self.assertEqual(rows[_opaque(branch)]["workspace"], "project-0072")
        root_history = rows[_opaque(root)]["receipts"]
        self.assertEqual([r["status"] for r in root_history], ["http_ok", "failed", "failed"])
        self.assertEqual(root_history[0]["provider"], "DeepSeek")
        self.assertEqual(root_history[0]["requested_model"], "ccs-gemini/gemini-4-hydrogen")
        self.assertEqual(root_history[0]["gateway_model"], "deepseek-v4")
        self.assertEqual(rows[_opaque(branch)]["receipts"][0]["status"], "failed")
        self.assertEqual(rows[_opaque("unseen-session")]["status"], "configured")
        self.assertEqual(rows["123456789abc"]["status"], "local_only")
        for private in ("/Private/", root, branch, "not for export", "_codex_session", "not-a-route"):
            self.assertNotIn(private, json.dumps(result, ensure_ascii=False))

    def test_hermes_usage_distinguishes_ledger_receipt_from_request_status(self):
        self.db(".hermes/state.db", """
            CREATE TABLE sessions(id TEXT PRIMARY KEY, cwd TEXT, model TEXT,
              started_at REAL, last_activity_at REAL);
            CREATE TABLE session_model_usage(session_id TEXT, model TEXT, billing_provider TEXT,
              billing_base_url TEXT, last_seen REAL, api_call_count INTEGER);
        """, [("INSERT INTO sessions VALUES (?,?,?,?,?)", [
            ("private-hermes-id", "/user/private", "chosen-model", self.timestamp-50, self.timestamp-2),
        ]), ("INSERT INTO session_model_usage VALUES (?,?,?,?,?,?)", [
            ("private-hermes-id", "actual-model", "custom", "https://do-not-export.invalid/secret", self.timestamp-2, 2),
            ("private-hermes-id", "old-model", "custom", "https://qinglanapi.top/v1/", self.timestamp-3, 1),
            ("other-session", "wrong", "deepseek", "", self.timestamp-1, 1),
        ])])
        result = observe(self.home, [], "ok", self.now)
        row, = result["sessions"]
        self.assertEqual(row["selected_model"], "chosen-model")
        self.assertEqual(row["receipts"][0]["usage_model"], "actual-model")
        self.assertEqual(row["receipts"][0]["status"], "usage_recorded")
        self.assertIsNone(row["receipts"][0]["provider"])
        self.assertEqual(row["receipts"][1]["provider"], "青岚中转")
        self.assertNotIn("do-not-export", json.dumps(result))
        self.assertNotIn("qinglanapi", json.dumps(result))
        self.assertNotIn("private-hermes-id", json.dumps(result))

    def test_empty_and_source_unavailable_are_distinguished(self):
        result = observe(self.home, [], "unreadable", self.now)
        self.assertEqual(result["sessions"], [])
        self.assertEqual(result["sources"], {
            "codex": "missing", "gateway": "missing", "hermes": "missing", "hermes_turn_lease": "missing", "hermes_lifecycle": "missing", "magpie": "missing", "magpie_lifecycle": "ok", "scanner": "unreadable",
        })

    def test_hermes_live_turn_lease_is_not_a_model_request_and_does_not_cross_sessions(self):
        ts = self.timestamp
        self.db(".hermes/state.db", """
            CREATE TABLE sessions(id TEXT, cwd TEXT, model TEXT, started_at REAL, last_activity_at REAL);
            CREATE TABLE session_model_usage(session_id TEXT, model TEXT, billing_provider TEXT, billing_base_url TEXT, last_seen REAL, api_call_count INTEGER);
            CREATE TABLE session_turn_leases(conversation_id TEXT, holder TEXT, acquired_at REAL, expires_at REAL);
        """, [("INSERT INTO sessions VALUES (?,?,?,?,?)", [
            ("private-root", "/Private/project-0073-control", "selected", ts-20, ts-1),
            ("private-fork", "/Private/fork", "other", ts-20, ts-1),
        ]), ("INSERT INTO session_turn_leases VALUES (?,?,?,?)", [
            ("private-root", "private-holder", ts-4, ts+60),
            ("private-fork", "private-holder", ts-100, ts-1),
        ])])
        result = observe(self.home, [], "ok", self.now)
        rows = {row["session"]: row for row in result["sessions"]}
        self.assertIn("turn_lease", rows[_opaque("private-root")])
        self.assertNotIn("turn_lease", rows[_opaque("private-fork")])
        self.assertNotIn("live_requests", rows[_opaque("private-root")])
        self.assertNotIn("private-holder", json.dumps(result))
        self.assertNotIn("private-root", json.dumps(result))

    def test_lifecycle_matches_exact_session_and_keeps_concurrent_requests_separate(self):
        session = "private-codex-session"
        self.db(".codex/state_5.sqlite", """
            CREATE TABLE threads(id TEXT PRIMARY KEY, cwd TEXT, rollout_path TEXT,
              model TEXT, updated_at INTEGER, archived INTEGER);
        """, [("INSERT INTO threads VALUES (?,?,NULL,?,?,0)", [
            (session, "/Private/project-0073-control", "chosen-model", self.timestamp),
        ])])
        def row(request, sid, phase):
            return {"id": request, "agent": "codex", "session": sid, "phase": phase,
                    "provider": "codex", "model": "actual-route-model", "started": (self.now - dt.timedelta(seconds=40)).isoformat()}
        events = [row(101, session, 'upstream'), row(102, session, 'slot'), row(103, 'other-session', 'upstream')]
        with patch('live_request_events._read_concurrency', return_value={'active': events}):
            result = observe(self.home, [], 'ok', self.now)
        record, = result['sessions']
        self.assertEqual([event['status'] for event in record['live_requests']], ['started', 'started'])
        self.assertEqual([event['phase'] for event in record['live_requests']], ['upstream', 'slot'])
        self.assertEqual(record['live_requests'][0]['gateway_model'], 'actual-route-model')
        self.assertEqual(result['sources']['magpie_lifecycle'], 'ok')
        for private in (session, 'other-session', '/Private/'):
            self.assertNotIn(private, json.dumps(result))

    def test_magpie_reconciles_native_id_and_keeps_requested_and_served_separate(self):
        root, fork = "magpie-private-root", "magpie-private-fork"
        self.db(".codex/state_5.sqlite", """
            CREATE TABLE threads(id TEXT PRIMARY KEY, cwd TEXT, rollout_path TEXT,
              model TEXT, updated_at INTEGER, archived INTEGER);
        """, [("INSERT INTO threads VALUES (?,?,NULL,?,?,0)", [
            (root, "/Private/project-0073-control", "codex/requested", self.timestamp),
            (fork, "/Private/project-0072-quant", "other/model", self.timestamp),
        ])])
        path = self.home / ".config/magpie/usage.jsonl"
        path.parent.mkdir(parents=True)
        entries = [
            {"native_session": root, "session": fork, "provider": "codex", "status": 200, "served": "actual-model"},
            {"native_session": fork, "provider": "unknown-private-provider", "status": 429, "err": "private error"},
            {"native_session": root, "provider": "codex", "status": 200},
            {"session": fork, "provider": "codex", "status": 200, "served": "wrong-unverified-session"},
            {"native_session": fork, "provider": "codex", "source": "reported", "status": 200, "served": "wrong-import"},
            {"native_session": fork, "provider": "codex", "agent": "claude", "status": 200, "served": "wrong-agent"},
        ]
        path.write_text("\n".join(json.dumps({
            "t": (self.now - dt.timedelta(seconds=50-index)).isoformat(), "agent": "codex",
            "req": "friendly-route", "model": "configured-upstream", **row,
        }) for index, row in enumerate(entries)) + '\n{"unfinished":', encoding="utf-8")
        result = observe(self.home, [], "ok", self.now)
        rows = {s["session"]: s for s in result["sessions"]}
        self.assertEqual(result["sources"]["magpie"], "ok")
        pending_confirmation, reported_model = rows[_opaque(root)]["receipts"]
        self.assertEqual(pending_confirmation["gateway_model"], "configured-upstream")
        self.assertIsNone(pending_confirmation["served_model"])
        self.assertEqual(reported_model["source"], "magpie")
        self.assertEqual(reported_model["provider"], "ChatGPT 官方账号池")
        self.assertEqual(reported_model["requested_model"], "friendly-route")
        self.assertEqual(reported_model["served_model"], "actual-model")
        failed, = rows[_opaque(fork)]["receipts"]
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["http_status"], 429)
        self.assertIsNone(failed["provider"])
        output = json.dumps(result)
        for private in (root, fork, "unknown-private-provider", "private error", "wrong-"):
            self.assertNotIn(private, output)


if __name__ == "__main__":
    unittest.main()
