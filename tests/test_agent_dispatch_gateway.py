#!/usr/bin/env python3
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import agent_dispatch_gateway  # noqa: E402


class TestAgentDispatchGateway(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        td = pathlib.Path(self._tmp.name)
        self._orig = (
            agent_dispatch_gateway.STATE_DIR,
            agent_dispatch_gateway.STATE_FILE,
            agent_dispatch_gateway.LOCK_FILE,
            agent_dispatch_gateway.SYNC_BACKUP_DIR,
        )
        agent_dispatch_gateway.STATE_DIR = td
        agent_dispatch_gateway.STATE_FILE = td / "agent_dispatch_gateway.json"
        agent_dispatch_gateway.LOCK_FILE = td / "agent_dispatch_gateway.lock"
        agent_dispatch_gateway.SYNC_BACKUP_DIR = td / "backups"
        self.gw = agent_dispatch_gateway.AgentDispatchGateway()

    def tearDown(self) -> None:
        (
            agent_dispatch_gateway.STATE_DIR,
            agent_dispatch_gateway.STATE_FILE,
            agent_dispatch_gateway.LOCK_FILE,
            agent_dispatch_gateway.SYNC_BACKUP_DIR,
        ) = self._orig
        self._tmp.cleanup()

    def test_mcp_initialize_and_tools_list_acl_filtering(self) -> None:
        init = self.gw.handle_mcp_jsonrpc("codex", {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init["result"]["serverInfo"]["name"], "fleet-cockpit-dispatch")

        before = self.gw.list_tools_for_agent("codex")
        names_before = {t["name"] for t in before}
        self.assertIn("fleet__hardware_status", names_before)

        # Click-to-cancel provider access for codex only -> hides hardware tools for codex, keeps for hermes
        self.gw.toggle_provider("fleet-hardware", enabled=False, agent_id="codex")
        after_codex = {t["name"] for t in self.gw.list_tools_for_agent("codex")}
        after_hermes = {t["name"] for t in self.gw.list_tools_for_agent("hermes")}
        self.assertNotIn("fleet__hardware_status", after_codex)
        self.assertIn("fleet__hardware_status", after_hermes)

    def test_high_risk_intercept_and_approval_flow(self) -> None:
        with mock.patch("interflow_bus._push_feishu_text", return_value={"ok": True}), \
             mock.patch("interflow_bus.record_feedback", return_value={"ok": True}), \
             mock.patch("agent_dispatch_gateway._execute_builtin_tool", return_value={"ok": True, "enabled": True}) as m_exec:
            res = self.gw.call_tool("codex", "fleet__night_quiet_toggle", {"enabled": True})
            self.assertFalse(res.get("ok"))
            self.assertEqual(res.get("status"), "pending_approval")
            m_exec.assert_not_called()

            apr_id = res["approval_id"]
            res2 = self.gw.resolve_approval(apr_id, "approve")
            self.assertTrue(res2.get("ok"))
            self.assertTrue(res2["execution"].get("ok"))
            m_exec.assert_called_once()

    def test_parse_pasted_mcp_json_and_remove(self) -> None:
        raw = json.dumps({"mcpServers": {"demo-srv": {"url": "http://127.0.0.1:9999/mcp"}}})
        with mock.patch.object(self.gw, "probe_provider", return_value={"ok": True, "tool_count": 0}):
            r = self.gw.add_provider_from_paste(raw)
        self.assertTrue(r.get("ok"))
        self.assertIn("demo-srv", r["added"])

        rem = self.gw.remove_provider("demo-srv")
        self.assertTrue(rem.get("ok"))
        self.assertFalse(any(p["id"] == "demo-srv" for p in rem["state"]["providers"]))

    def test_generate_client_sync_bundle_all_six_agents(self) -> None:
        bundle = self.gw.generate_client_sync_bundle(write_files=False)
        self.assertTrue(bundle.get("ok"))
        ids = {a["agent_id"] for a in bundle["agents"]}
        self.assertEqual(ids, {"codex", "claude-code", "hermes", "workbuddy", "cursor", "dsh"})


if __name__ == "__main__":
    unittest.main()
