import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import harness_task_hooks as hooks
import live_request_events


class HarnessTaskHooksTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.now = 1_800_000_000
        self.processes = {45: (1, "birth-1", "/opt/bin/codex"), 46: (45, "birth-2", "/bin/sh")}
        self.payload = {"session_id": "example-session", "turn_id": "current",
                        "prompt": "Private content never belongs here"}

    def event(self, name, **changes):
        hooks.record("codex", name, {**self.payload, **changes}, self.home, self.processes, 46, self.now)

    def counts(self, elapsed=0):
        with patch.object(hooks, "_processes", return_value=self.processes):
            return hooks.read_tasks(self.home, self.now + elapsed)

    def test_start_wait_resume_stop_without_persisting_payload(self):
        self.event("UserPromptSubmit")
        self.assertEqual(self.counts(), ({"codex": 1}, {}))
        marker, = (self.home / hooks.RELATIVE_STATE).glob("*.json")
        self.assertNotIn("example-session", marker.name)
        self.assertEqual(set(json.loads(marker.read_text())), {"at", "phase", "pid", "birth", "generation"})
        self.event("PermissionRequest")
        self.assertEqual(self.counts(), ({}, {"codex": 1}))
        self.event("PreToolUse")
        self.assertEqual(self.counts(), ({"codex": 1}, {}))
        self.event("Stop", turn_id="old")
        self.assertEqual(self.counts(), ({"codex": 1}, {}))
        self.event("Interrupt")
        self.assertEqual(self.counts(), ({}, {}))

    def test_expired_or_replaced_process_cannot_claim_active_work(self):
        self.event("UserPromptSubmit")
        self.assertEqual(self.counts(hooks.MAX_AGE + 1), ({}, {}))
        self.processes[45] = (1, "replacement", "/opt/bin/codex")
        self.assertEqual(self.counts(), ({}, {}))

    def test_other_native_harnesses_use_their_actual_event_names(self):
        for offset, (app, executable) in enumerate((
            ("claude", "/home/test/.local/share/claude/versions/1.2.3"),
            ("cursor", "/opt/bin/cursor-agent"), ("gemini", "/opt/bin/node"), ("dsh", "/opt/bin/node"),
        ), start=50):
            with self.subTest(app=app):
                self.processes[offset] = (1, "birth", executable)
                hooks.record(app, hooks.START[app], self.payload, self.home, self.processes, offset, self.now)
                self.assertEqual(self.counts(), ({app: 1}, {}))
                hooks.record(app, hooks.END[app][0], self.payload, self.home, self.processes, offset, self.now)
                self.assertEqual(self.counts(), ({}, {}))

    def test_native_waiting_and_running_survive_gateway_failure_without_fake_routes(self):
        now = dt.datetime.fromtimestamp(self.now, dt.timezone.utc)
        snapshot = {"source": "unreadable", "observed_at": now.isoformat(),
                    "client_tasks": {"hermes": 1}, "client_waiting": {"claude": 2}}
        merged = live_request_events.merge_route_activity(snapshot, snapshot, now)
        self.assertEqual(merged["routes"], [])
        self.assertEqual(merged["client_tasks"], [{"app_type": "hermes", "count": 2, "hosts": {"book": 1, "mini": 1}}])
        self.assertEqual(merged["client_waiting"], [{"app_type": "claude", "count": 4, "hosts": {"book": 2, "mini": 2}}])
