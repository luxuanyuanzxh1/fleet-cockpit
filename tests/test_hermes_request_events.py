import datetime as dt
import importlib.util
import json
import pathlib
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from hermes_request_events import read_lifecycle
from workspace_routes import observe
from monitor_usage import _opaque

spec = importlib.util.spec_from_file_location('fleet_hermes_observer', ROOT / 'integrations/hermes-route-observer/__init__.py')
plugin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plugin)


class HermesRequestEventsTests(unittest.TestCase):
    def test_plugin_registers_only_documented_observation_hooks(self):
        registered = {}
        class Context:
            def register_hook(self, name, callback):
                registered[name] = callback
        with tempfile.TemporaryDirectory() as temp, patch.object(plugin, 'STATE_DIR', pathlib.Path(temp) / 'Library/Application Support/DualMacAgents/hermes-route-observer'):
            plugin.register(Context())
            grouped, source = read_lifecycle(pathlib.Path(temp), dt.datetime.now().astimezone())
            self.assertEqual((grouped, source), ({}, 'ok'))
        self.assertEqual(set(registered), {'pre_api_request', 'post_api_request', 'api_request_error'})

    def test_concurrent_start_completion_failure_and_privacy(self):
        with tempfile.TemporaryDirectory() as folder:
            home = pathlib.Path(folder)
            state = home / 'Library/Application Support/DualMacAgents/hermes-route-observer'
            now = dt.datetime.now().astimezone()
            base = {'session_id': 'private-session', 'started_at': now.timestamp(), 'model': 'route-model',
                    'provider': 'private-provider', 'base_url': 'https://private.invalid',
                    'request': {'messages': ['private-prompt']}, 'user_message': 'private-prompt'}
            with patch.object(plugin, 'STATE_DIR', state):
                plugin.announce()
                plugin.write_event('started', **base, api_request_id='one')
                plugin.write_event('started', **base, api_request_id='two')
                plugin.write_event('failed', **base, api_request_id='two', error={'message': 'private-error'})
                grouped, source = read_lifecycle(home, dt.datetime.now().astimezone())
                rows, = grouped.values()
                self.assertEqual(source, 'ok')
                self.assertEqual({x['status'] for x in rows}, {'started', 'failed'})
                plugin.write_event('completed', **base, api_request_id='one', response_model='actual-model', assistant_message='private-reply')
                grouped, _ = read_lifecycle(home, dt.datetime.now().astimezone())
                rows, = grouped.values()
                self.assertEqual(next(x for x in rows if x['status'] == 'completed')['served_model'], 'actual-model')
                serialized = ''.join(p.read_text() for p in state.glob('*.json')) + str(grouped)
                for private in ('private-session', 'private-provider', 'private.invalid', 'private-prompt', 'private-reply', 'private-error'):
                    self.assertNotIn(private, serialized)

    def test_missing_and_dead_process_do_not_claim_running(self):
        with tempfile.TemporaryDirectory() as folder:
            home = pathlib.Path(folder)
            self.assertEqual(read_lifecycle(home, dt.datetime.now().astimezone()), ({}, 'missing'))
            state = home / 'Library/Application Support/DualMacAgents/hermes-route-observer'
            with patch.object(plugin, 'STATE_DIR', state):
                plugin.write_event('started', session_id='s', api_request_id='r', started_at=dt.datetime.now().timestamp())
            with patch('hermes_request_events.os.kill', side_effect=ProcessLookupError()):
                grouped, _ = read_lifecycle(home, dt.datetime.now().astimezone())
            rows, = grouped.values()
            self.assertEqual(rows[0]['status'], 'unknown')

    def test_stale_readiness_marker_is_not_reported_as_active(self):
        with tempfile.TemporaryDirectory() as folder:
            home = pathlib.Path(folder)
            state = home / 'Library/Application Support/DualMacAgents/hermes-route-observer'
            state.mkdir(parents=True)
            (state / 'ready-123456').touch()
            with patch('hermes_request_events.os.kill', side_effect=ProcessLookupError()):
                self.assertEqual(read_lifecycle(home, dt.datetime.now().astimezone()), ({}, 'inactive'))

    def test_live_process_without_recent_attempt_evidence_is_unknown(self):
        with tempfile.TemporaryDirectory() as folder:
            home = pathlib.Path(folder)
            state = home / 'Library/Application Support/DualMacAgents/hermes-route-observer'
            with patch.object(plugin, 'STATE_DIR', state):
                plugin.write_event('started', session_id='s', api_request_id='r', started_at=dt.datetime.now().timestamp() - 121)
            path = next(state.glob('*.json'))
            data = json.loads(path.read_text())
            data['updated_at'] = data['started_at']
            path.write_text(json.dumps(data))
            grouped, source = read_lifecycle(home, dt.datetime.now().astimezone())
            rows, = grouped.values()
            self.assertEqual(source, 'inactive')
            self.assertEqual(rows[0]['status'], 'unknown')

    def test_known_provider_is_named_without_storing_base_url(self):
        with tempfile.TemporaryDirectory() as folder:
            home = pathlib.Path(folder)
            state = home / 'Library/Application Support/DualMacAgents/hermes-route-observer'
            with patch.object(plugin, 'STATE_DIR', state):
                plugin.write_event('started', session_id='s', api_request_id='r', started_at=dt.datetime.now().timestamp(),
                                   provider='custom', base_url='https://qinglanapi.top/v1/')
            grouped, _ = read_lifecycle(home, dt.datetime.now().astimezone())
            rows, = grouped.values()
            self.assertEqual(rows[0]['provider'], '青岚中转')
            self.assertNotIn('qinglanapi.top', next(state.glob('*.json')).read_text())

    def test_live_event_joins_only_the_exact_hermes_session(self):
        with tempfile.TemporaryDirectory() as folder:
            home = pathlib.Path(folder)
            db = home / '.hermes/state.db'
            db.parent.mkdir()
            now = dt.datetime.now().astimezone()
            with sqlite3.connect(db) as c:
                c.executescript('CREATE TABLE sessions(id TEXT,cwd TEXT,model TEXT,started_at REAL,last_activity_at REAL);'
                                'CREATE TABLE session_model_usage(session_id TEXT,model TEXT,billing_provider TEXT,billing_base_url TEXT,last_seen REAL,api_call_count INTEGER);'
                                'CREATE TABLE session_turn_leases(conversation_id TEXT,holder TEXT,acquired_at REAL,expires_at REAL);')
                c.executemany('INSERT INTO sessions VALUES (?,?,?,?,?)', [('session-a', '/private/a', 'chosen', now.timestamp()-5, now.timestamp()-1),
                                                                          ('session-b', '/private/b', 'chosen', now.timestamp()-5, now.timestamp()-1)])
            state = home / 'Library/Application Support/DualMacAgents/hermes-route-observer'
            with patch.object(plugin, 'STATE_DIR', state), patch('live_request_events._read_concurrency', return_value={'active': []}):
                plugin.write_event('started', session_id='session-a', api_request_id='one', started_at=now.timestamp(), model='actual-route')
                data = observe(home, [], 'ok', dt.datetime.now().astimezone())
            rows = {row['session']: row for row in data['sessions']}
            self.assertEqual(rows[_opaque('session-a')]['live_requests'][0]['gateway_model'], 'actual-route')
            self.assertNotIn('live_requests', rows[_opaque('session-b')])
            self.assertNotIn('session-a', str(data))


if __name__ == '__main__':
    unittest.main()
