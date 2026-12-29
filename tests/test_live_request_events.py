import datetime as dt
import json
import pathlib
import sqlite3
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'backend'))
import live_request_events
import sync_evolve_bus


class LiveRequestEventsTests(unittest.TestCase):
    def setUp(self):
        self.now = dt.datetime(2026, 12, 1, 2, tzinfo=dt.timezone.utc)

    def test_concurrent_requests_are_scoped_and_private_fields_are_not_exported(self):
        rows = [
            {'id': 12, 'agent': 'codex', 'session': 'private-session', 'started': '2026-12-01T01:59:59Z',
             'model': 'provider/model', 'provider': 'codex', 'phase': 'upstream', 'prompt': 'private-prompt'},
            {'id': 13, 'agent': 'codex', 'session': 'private-session', 'started': '2026-12-01T01:59:59Z',
             'model': 'https://private.invalid', 'provider': 'private-provider', 'phase': 'slot'},
            {'id': 14, 'agent': 'codex', 'session': '', 'started': '2026-12-01T01:59:59Z'},
        ]
        with patch.object(live_request_events, '_read_concurrency', return_value={'active': rows}):
            grouped, status = live_request_events.read_lifecycle(pathlib.Path('/fixture'), self.now, {'codex': '官方账号'})
        self.assertEqual(status, 'ok')
        requests, = grouped.values()
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0]['phase'], 'upstream')
        self.assertEqual(requests[0]['provider'], '官方账号')
        self.assertIsNone(requests[1]['gateway_model'])
        for secret in ('private-session', 'private-prompt', 'private-provider', 'private.invalid'):
            self.assertNotIn(secret, str(grouped))

    def test_missing_and_failed_endpoint_remain_unavailable(self):
        for error, expected in ((urllib.error.HTTPError('fixture', 404, '', {}, None), 'missing'),
                                (OSError('offline'), 'unreadable')):
            with self.subTest(expected=expected), patch.object(live_request_events, '_read_concurrency', side_effect=error):
                self.assertEqual(live_request_events.read_lifecycle(None, self.now), ({}, expected))

    def test_malformed_rows_do_not_break_valid_requests(self):
        base = {'id': 12, 'agent': 'codex', 'session': 'session', 'started': '2026-12-01T01:59:59Z'}
        rows = [{**base, 'agent': []}, {**base, 'started': {}}, {**base, 'phase': {}}]
        with patch.object(live_request_events, '_read_concurrency', return_value={'active': rows}):
            grouped, status = live_request_events.read_lifecycle(None, self.now)
        self.assertEqual(status, 'ok')
        requests, = grouped.values()
        self.assertEqual(len(requests), 1)
        self.assertIsNone(requests[0]['phase'])

    def test_route_activity_aggregates_only_public_inflight_fields(self):
        rows = [
            {'agent': 'codex', 'provider': 'qinglan', 'model': 'deepseek-v4.1-flash', 'session': 'private-session', 'id': 1},
            {'agent': 'codex', 'provider': 'qinglan', 'model': 'deepseek-v4.1-flash', 'session': 'other-session', 'id': 2},
            {'agent': 'codex', 'provider': 'fandai-gemini', 'model': 'ccs-gemini/gemini-4-hydrogen'},
            {'agent': 'codex', 'provider': 'https://private.invalid', 'model': 'private-model'},
            {'agent': 'unknown-agent', 'provider': 'codex', 'model': 'gpt-6.2-sol'},
            {'agent': 'codex', 'provider': 'codex', 'model': 'sk-private-token'},
            {'agent': [], 'provider': 'codex', 'model': 'gpt-6.2-sol'},
        ]
        with patch.object(live_request_events, '_read_concurrency', return_value={'active': rows}):
            activity = live_request_events.read_route_activity(self.now)
        self.assertEqual(activity['source'], 'ok')
        self.assertEqual(activity['routes'], [
            {'app_type': 'codex', 'provider_id': 'qinglan', 'model': 'deepseek-v4.1-flash', 'count': 2},
            {'app_type': 'codex', 'provider_id': 'fandai-gemini', 'model': 'ccs-gemini/gemini-4-hydrogen', 'count': 1},
        ])
        for secret in ('private-session', 'private.invalid', 'private-model', 'sk-private-token'):
            self.assertNotIn(secret, str(activity))

    def test_route_activity_reports_unavailable_sources(self):
        for error, expected in ((urllib.error.HTTPError('fixture', 404, '', {}, None), 'missing'),
                                (OSError('offline'), 'unreadable')):
            with self.subTest(expected=expected), patch.object(live_request_events, '_read_concurrency', side_effect=error):
                activity = live_request_events.read_route_activity(self.now)
                self.assertEqual(activity, {'source': expected, 'routes': []})

    def test_dual_mac_routes_merge_counts_and_drop_stale_remote_activity(self):
        route = {'app_type': 'codex', 'provider_id': 'codex', 'model': 'gpt-6.2-sol', 'count': 1}
        book = {'source': 'ok', 'observed_at': self.now.isoformat(), 'routes': [route]}
        receipt = {'provider_id': 'fandai-gemini', 'status_code': 401, 'state': 'warn', 'observed_at': self.now.isoformat()}
        mini = {**book, 'routes': [{**route, 'count': 2, 'session': 'private-session'}], 'provider_receipts': [receipt]}
        snapshot = live_request_events.merge_route_activity(book, mini, self.now)
        self.assertEqual(snapshot['sources'], {'book': 'ok', 'mini': 'ok'})
        self.assertEqual(snapshot['routes'], [{**route, 'count': 3, 'hosts': {'book': 1, 'mini': 2}}])
        self.assertEqual(snapshot['mini_provider_receipts'], [receipt])
        mini['observed_at'] = (self.now - dt.timedelta(seconds=9)).isoformat()
        snapshot = live_request_events.merge_route_activity(book, mini, self.now)
        self.assertEqual(snapshot['sources'], {'book': 'ok', 'mini': 'unavailable'})
        self.assertEqual(snapshot['routes'], [{**route, 'hosts': {'book': 1}}])
        self.assertEqual(snapshot['mini_provider_receipts'], [])

    def test_workbuddy_counts_only_working_local_sessions_while_app_runs(self):
        with tempfile.TemporaryDirectory() as folder:
            home = pathlib.Path(folder)
            db = home / '.workbuddy/workbuddy.db'
            db.parent.mkdir()
            with sqlite3.connect(db) as conn:
                conn.execute('CREATE TABLE sessions (status, deleted_at, transport, title)')
                conn.executemany('INSERT INTO sessions VALUES (?, ?, ?, ?)', [
                    ('working', None, 'local', 'private task'), ('working', None, None, 'private task'),
                    ('working', None, 'remote', 'remote task'), ('working', 1, 'local', 'deleted'),
                    ('active', None, 'local', 'idle'), ('completed', None, 'local', 'done'),
                ])
                conn.commit()
                with patch.object(live_request_events, '_workbuddy_running', return_value=True):
                    self.assertEqual(live_request_events.read_client_tasks(home), {'workbuddy': 2})
                    conn.execute("UPDATE sessions SET status='completed' WHERE status='working' AND transport='local'")
                    conn.commit()
                    self.assertEqual(live_request_events.read_client_tasks(home), {'workbuddy': 1})
                with patch.object(live_request_events, '_workbuddy_running', return_value=False):
                    self.assertEqual(live_request_events.read_client_tasks(home), {})

    def test_native_activity_is_independent_of_gateway_and_expires_per_host(self):
        book = {'source': 'unreadable', 'observed_at': self.now.isoformat(), 'client_tasks': {'workbuddy': 1}}
        mini = {'source': 'ok', 'observed_at': self.now.isoformat(), 'routes': [], 'client_tasks': {'workbuddy': 2}}
        merged = live_request_events.merge_route_activity(book, mini, self.now)
        self.assertEqual(merged['routes'], [])
        self.assertEqual(merged['client_tasks'], [{'app_type': 'workbuddy', 'count': 3, 'hosts': {'book': 1, 'mini': 2}}])
        mini['observed_at'] = (self.now - dt.timedelta(seconds=9)).isoformat()
        merged = live_request_events.merge_route_activity(book, mini, self.now)
        self.assertEqual(merged['source'], 'unreadable')
        self.assertEqual(merged['client_tasks'], [{'app_type': 'workbuddy', 'count': 1, 'hosts': {'book': 1}}])

    def test_provider_health_uses_latest_final_receipts_without_private_fields(self):
        old = self.now - dt.timedelta(seconds=3)
        prior = {'provider': 'fandai-gemini', 't': old.isoformat(), 'status': 502}
        auth = {**prior, 't': self.now.isoformat(), 'status': 401, 'err': 'private value', 'session': 'private session'}
        stream_error = {'provider': 'codex', 't': self.now.isoformat(), 'status': 200, 'err': 'stream broken'}
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "usage.jsonl"
            rows = [prior, stream_error, auth, {**auth, 'status': 502, 'handed_on': True}, {**auth, 'status': 499}]
            path.write_text('\n'.join(map(json.dumps, rows)) + '\n', encoding='utf-8')
            self.assertEqual(live_request_events.read_recent_provider_receipts(path, self.now), [
                {'provider_id': 'codex', 'status_code': 200, 'state': 'err', 'observed_at': self.now.isoformat()},
                {'provider_id': 'fandai-gemini', 'status_code': 401, 'state': 'warn', 'observed_at': self.now.isoformat()},
            ])

    def test_watcher_emits_only_real_request_or_route_changes(self):
        bus = sync_evolve_bus.SyncEvolveBus()
        active = {('codex', 'abcdef123456'): [{'request': '123456abcdef', 'phase': 'slot', 'gateway_model': 'm', 'ms': 1}]}
        bus.observe_magpie_active(active, 'ok')
        bus.observe_magpie_active({('codex', 'abcdef123456'): [{**active[('codex', 'abcdef123456')][0], 'ms': 100}]}, 'ok')
        self.assertEqual(bus.latest_version()[0], 1)
        bus.observe_magpie_active({('codex', 'abcdef123456'): [{**active[('codex', 'abcdef123456')][0], 'phase': 'upstream'}]}, 'ok')
        self.assertEqual(bus.latest_version()[1]['source'], 'watch:magpie_active')
        bus.observe_magpie_active({('codex', 'abcdef123456'): [{**active[('codex', 'abcdef123456')][0], 'phase': 'upstream', 'at': 'new start'}]}, 'ok')
        bus.observe_magpie_active({}, 'unreadable')
        self.assertEqual(bus.latest_version()[0], 4)


if __name__ == '__main__':
    unittest.main()
