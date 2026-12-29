import importlib.util
import io
import json
import pathlib
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from unittest.mock import Mock, patch

from test_gemini_interfaces import http_call

BACKEND = pathlib.Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))
import magpie_control as ccs
import gateway_proxy_engine as gateway

spec = importlib.util.spec_from_file_location("contract_server", BACKEND / "server.py")
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)

HISTORY_RESPONSES = [
    {"ok": True, "link": link, "points": [{"time": "fixture", "tx_bytes": None, "rx_bytes": None}] * 24}
    for link in ("tailscale", "thunderbolt")
]


class ActionContracts(unittest.TestCase):
    def test_magpie_reverse_gemini_lists_preserve_agent_scope(self):
        import backend_contracts as contracts
        hydrogen = "fandai-gemini/ccs-gemini/gemini-4-hydrogen"
        neon = "fandai-gemini/ccs-gemini/gemini-4-neon"
        agents = ("cursor", "grok", "grok-build", "grok-cli")
        selections = {agent: ["other/gemini-4-neon"] for agent in agents}
        selections["codex"] = [hydrogen, neon]

        def catalogue(port, path, *, timeout):
            self.assertEqual((port, timeout), (3425, 3))
            return {"data": [{"id": model} for model in selections[path.split("/")[2]]]}

        with patch.object(contracts, "_read", side_effect=catalogue):
            self.assertTrue(contracts.check_magpie_fandai_lists()["ok"])
            selections["codex"] = [hydrogen, "other/gemini-4-neon"]
            selections["cursor"].append(hydrogen)
            result = contracts.check_magpie_fandai_lists()
        self.assertFalse(result["ok"])
        self.assertEqual(result["missing_codex"], [neon])
        self.assertEqual(result["leaked_agents"], ["cursor"])

    def test_codex_picker_compares_named_route_success_with_current_access_and_visibility(self):
        import backend_contracts as contracts
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "routes.db"
            with closing(sqlite3.connect(path)) as con, con:
                con.execute("CREATE TABLE proxy_request_logs(app_type,provider_id,request_model,model,status_code,output_tokens)")
                con.executemany("INSERT INTO proxy_request_logs VALUES (?,?,?,?,?,?)", [
                    ("codex", "fandai", "ccs-gemini/" + name, name, 200, 8)
                    for name in ("neon", "hydrogen", "revoked")
                ] + [("codex", "fandai", "flash", "flash", 200, 8),
                     ("codex", "other", "ccs-gemini/flash", "flash", 200, 8),
                     ("codex", "fandai", "ccs-gemini/flash", "flash", 429, 0)])
            rows = [{"slug": "ccs-gemini/neon", "visibility": "list"},
                    {"slug": "ccs-gemini/hydrogen", "visibility": "hide"},
                    {"slug": "ccs-other/hydrogen", "visibility": "list"}]
            configured = ["neon", "hydrogen", "revoked", "flash"]
            for visibility, missing in [("hide", ["hydrogen"]), ("list", [])]:
                rows[1]["visibility"] = visibility
                catalog = json.dumps({"models": rows}).encode()
                with patch.object(contracts.subprocess, "run", return_value=contracts.subprocess.CompletedProcess([], 0, catalog)):
                    picker = contracts.check_codex_gemini_picker(path, configured, {"neon", "hydrogen", "flash"})
                self.assertEqual(picker["missing"], missing)
                self.assertEqual(picker["verified"], ["hydrogen", "neon"])

    def test_catalogue_pages_include_unconfigured_models_and_failed_reads_keep_the_last_receipt(self):
        import backend_contracts as contracts
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            folder = home / ".cc-switch"
            folder.mkdir()
            with closing(sqlite3.connect(folder / "cc-switch.db")) as con, con:
                con.execute("CREATE TABLE providers(app_type,id,is_current,settings_config)")
                config = {"env": {"GEMINI_API_KEY": "fixture", "GOOGLE_GEMINI_BASE_URL": contracts.GEMINI_GUARD}}
                con.execute("INSERT INTO providers VALUES ('gemini','fandai',1,?)", (json.dumps(config),))
            provider = {"app_type": "gemini", "id": "fandai", "is_current": True, "base_host": "http://127.0.0.1:21002",
                        "route_models": ["gemini-chat"], "default_model": "gemini-chat"}
            responses = [{"power": {"sleep_disabled": False}, "lid_label": "已关"}, {"ok": True, "providers": [provider]},
                         {"models": [{"name": "models/gemini-chat"}], "nextPageToken": "next"},
                         {"models": [{"name": "models/gemini-image"}]},
                         {"ok": True, "links_matrix": [{"id": "mesh", "status": "ok"}]},
                         *HISTORY_RESPONSES,
                         {"ok": True, "rows": [], "missing": ["000001.SZ"]}]
            snapshot = home / "catalogue.json"
            with patch.object(pathlib.Path, "home", return_value=home), \
                 patch.object(contracts, "GEMINI_CATALOG_PATH", snapshot), patch.object(contracts.subprocess, "run"):
                with patch.object(contracts, "_read", side_effect=responses):
                    self.assertEqual(contracts.check_backend_contracts()["gemini"], {"configured": 1, "listed": 2, "missing": 0})
                first = snapshot.read_bytes()
                self.assertEqual(json.loads(first)["models"], ["gemini-chat", "gemini-image"])
                self.assertNotIn(b"fixture", first)
                responses[3] = ValueError("http_503")
                with patch.object(contracts, "_read", side_effect=responses):
                    self.assertIn("gemini_catalogue_unavailable", contracts.check_backend_contracts()["reason"])
                self.assertEqual(first, snapshot.read_bytes())
                provider["route_models"].append("gemini-restricted")
                provider["generation_check"] = {"results": [{"model": "gemini-restricted", "http": 403,
                                                             "error": "model_not_allowed"}]}
                responses[3] = {"models": []}
                with patch.object(contracts, "_read", side_effect=responses):
                    status = contracts.check_backend_contracts()
                    self.assertTrue(status["ok"])
                    self.assertEqual(status["gemini"]["not_allowed"], 1)

    def test_existing_web_payloads_use_the_selected_mode_and_numeric_settings(self):
        with patch.object(ccs, "set_app_mode", return_value={"ok": True}) as change_mode, \
             patch.object(server.sync_evolve_bus.BUS, "emit_change"), \
             patch.object(ccs, "update_proxy_config", return_value={"ok": True}) as update:
            server.run_action("/api/magpie/set-mode", {"app_type": "gemini", "mode": "stack"})
            change_mode.assert_called_once_with("gemini", "stack", proxy_route=None, stack_members=None)
            server.run_action("/api/magpie/proxy-config", {
                "app_type": "gemini", "max_retries": 2, "enabled": "off",
                "updates": {"max_retries": 3, "streaming_first_byte_timeout": 60},
            })
            update.assert_called_once_with("gemini", {
                "max_retries": 3, "enabled": False, "streaming_first_byte_timeout": 60,
            })

    def test_monitor_detects_an_empty_or_unreadable_topology(self):
        import backend_contracts
        previous = [{"power": {"sleep_disabled": False}, "lid_label": "已关"}, {"ok": True, "providers": []}]
        observed_quote = {"ok": True, "rows": [], "missing": ["000001.SZ"]}
        for topology in ({"ok": True, "links_matrix": []}, OSError("fixture")):
            with self.subTest(topology=topology), patch.object(
                backend_contracts, "_read", side_effect=[*previous, topology, *HISTORY_RESPONSES, observed_quote],
            ):
                result = backend_contracts.check_backend_contracts()
                self.assertFalse(result["ok"])
                self.assertEqual(result["reason"], "network_hub_unavailable")

    def test_quote_tunnel_slow_live_response_and_explicit_outage(self):
        def market_read(url, timeout):
            if timeout < 5:
                return {"ok": False, "error": "timed out"}
            self.assertTrue(url.endswith("symbols=000001.SZ"))
            return {"rows": [{"symbol": "000001.SZ"}], "missing": []}

        with patch.object(server.v2_collectors, "_http_json", side_effect=market_read):
            result = server.v2_collectors.query_live_quotes("000001")
            self.assertTrue(result["ok"])
            self.assertEqual(result["rows"][0]["symbol"], "000001.SZ")
        with patch.object(server.v2_collectors, "_http_json", return_value={"ok": False}):
            self.assertFalse(server.v2_collectors.query_live_quotes("000001")["ok"])

    def test_self_heal_reports_failed_isolated_write_regression(self):
        import backend_contracts as contracts
        responses = [
            {"power": {"sleep_disabled": False}, "lid_label": "已关"}, {"ok": True, "providers": []},
            {"ok": True, "links_matrix": [{"id": "mesh", "status": "ok"}]},
            *HISTORY_RESPONSES,
            {"ok": True, "rows": [], "missing": ["000001.SZ"]},
        ]
        with patch.object(contracts, "_read", side_effect=responses), patch.object(
            contracts, "check_installed_window_close", return_value={"ok": None, "status": "not_installed"},
        ), patch.object(
            contracts.subprocess, "run", side_effect=[None, OSError(), None, None, None],
        ) as run:
            result = contracts.check_backend_contracts()
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "mini_write_contract_failed")
        self.assertTrue(result["isolated_actions_ok"])
        self.assertTrue(result["magpie_receipt_contract_ok"])
        self.assertTrue(result["frontend_receipt_contract_ok"])
        self.assertFalse(result["mini_write_contract_ok"])
        self.assertEqual(run.call_args_list[1].args[0][-1], "TransportTests")
        self.assertEqual(run.call_args_list[1].kwargs["stderr"], contracts.subprocess.DEVNULL)

    def test_remote_fan_reports_http_rejection_separately_from_an_unknown_write(self):
        from urllib.error import HTTPError
        from mini_transport import UnconfirmedWrite

        rejected = HTTPError("https://fixture.invalid", 401, "fixture authentication", {}, None)
        with patch.object(server.collectors.MINI, "read_probe", side_effect=rejected):
            self.assertEqual(server._mini_fan_state()["http_status"], 401)
        with patch.object(server.collectors.MINI, "write_probe", side_effect=rejected):
            receipt = server._mini_fan_control({"action": "system"})
            self.assertEqual(receipt["status"], "rejected")
            self.assertIn("HTTP 401", receipt["message"])
            self.assertNotIn("fixture", receipt["message"])
        with patch.object(server.collectors.MINI, "write_probe", side_effect=UnconfirmedWrite("fixture")):
            receipt = server._mini_fan_control({"action": "system"})
            self.assertEqual(receipt["status"], "unknown")
            self.assertNotIn("http_status", receipt)

    def test_os_command_text_keeps_valid_fields_with_non_utf8_process_names(self):
        cmd = [sys.executable, "-c", "import os; os.write(1, bytes([255])+b' :21002 (LISTEN)')"]
        rc, out, _ = server.network_control._run(cmd)
        self.assertEqual(rc, 0)
        self.assertIn(":21002", out)
        self.assertIn(":21002", server.system_telemetry._run(cmd))

    def test_invalid_route_mode_is_rejected_without_touching_agents(self) -> None:
        """非法模式直接拒绝，且不改动任何 agent 的现有绑定。"""
        before = {k: v.get("model") for k, v in ccs._parse_ls().items()}
        result = ccs.set_app_mode("gemini", "nonsense-mode")
        self.assertFalse(result["ok"])
        self.assertEqual(result.get("reason"), "invalid_mode")
        after = {k: v.get("model") for k, v in ccs._parse_ls().items()}
        self.assertEqual(before, after)

    def test_both_hosts_are_returned_and_partial_failure_is_visible(self):
        with patch.object(server.mini_probe,"ping_targets",return_value={"ok":True,"results":[]}), \
             patch.object(server.collectors,"mini_read",return_value=({"ok":False,"results":[]},"test")), \
             patch.object(server.mini_probe,"load_or_create_token",side_effect=AssertionError("unexpected token write")):
            got=server.run_action("/api/actions/network-ping",{"host":"both"})
        self.assertIn("mini",got)
        self.assertIn("book",got)
        self.assertFalse(got["ok"])
        self.assertFalse(server.run_action("/api/actions/self-heal-run",{"host":"unavailable-host"})["ok"])

    def test_failed_changes_do_not_publish_success_events(self):
        with patch.object(server.magpie_optimizer,"apply_profile",return_value={"ok":False}), \
             patch.object(server.sync_evolve_bus.BUS,"emit_change") as events:
            self.assertFalse(server.run_action("/api/magpie/profile/apply",{"id":"absent"})["ok"])
            events.assert_not_called()

    def test_project_trash_action_uses_safety_guard_and_emits_only_verified_success(self):
        project = "project-0099-disposable"
        ports = {"ports": [{"project": project, "port": 23456, "host": "book"}]}
        success = {
            "ok": True,
            "project": project,
            "trashed_to": "/tmp/Trash/fixture",
            "message": "fixture moved",
        }
        with patch.object(server.collectors, "collect_ports", return_value=ports), \
             patch.object(server.cleanup_center, "move_project_to_trash", return_value=success) as move, \
             patch.object(server.collectors, "invalidate_cache") as invalidate, \
             patch.object(server.sync_evolve_bus.BUS, "emit_change") as events:
            result = server.run_action("/api/actions/project-trash", {
                "project": project,
                "confirmation": project,
            })
            self.assertTrue(result["ok"])
            move.assert_called_once()
            self.assertEqual(move.call_args.args, (project, project))
            self.assertEqual(move.call_args.kwargs["linked_ports"], ports["ports"])
            self.assertEqual(move.call_args.kwargs["projects_dir"], server.collectors.PROJECTS_DIR)
            invalidate.assert_called_once_with("projects")
            events.assert_called_once()

            move.return_value = {"ok": False, "reason": "project_protected", "message": "fixture blocked"}
            invalidate.reset_mock()
            events.reset_mock()
            blocked = server.run_action("/api/actions/project-trash", {
                "project": project,
                "confirmation": project,
            })
            self.assertFalse(blocked["ok"])
            invalidate.assert_not_called()
            events.assert_not_called()

    def test_http_validates_object_and_pagination_before_dispatch(self):
        handler=server.CockpitHandler
        for method,path,body in [("GET","/api/interflow?limit=two",b""),
                                 ("GET","/api/magpie/logs?limit=two",b""),
                                 ("POST","/api/actions/refresh",b"[]")]:
            with self.subTest(path=path):
                code,raw=http_call(handler,method,path,body)
                self.assertEqual(code,400)
                self.assertFalse(json.loads(raw)["ok"])

    def test_http_rejects_malformed_length_unknown_action_and_unexpected_exception(self):
        handler = object.__new__(server.CockpitHandler)
        handler.path = "/api/actions/refresh"
        handler.headers = {
            "Content-Type": "application/json",
            "Content-Length": "not-a-number",
        }
        handler.rfile = io.BytesIO()
        handler._send_json = Mock()
        with patch.object(server, "run_action") as dispatch:
            handler.do_POST()
        self.assertEqual(handler._send_json.call_args.args, (
            400, {"ok": False, "reason": "invalid_json"},
        ))
        dispatch.assert_not_called()

        code, raw = http_call(server.CockpitHandler, "POST", "/api/actions/not-real", b"{}")
        self.assertEqual(code, 404)
        self.assertEqual(json.loads(raw), {
            "ok": False,
            "reason": "unknown_action",
            "path": "/api/actions/not-real",
        })

        with patch.object(server, "run_action", side_effect=RuntimeError("fixture")):
            code, raw = http_call(server.CockpitHandler, "POST", "/api/actions/refresh", b"{}")
        self.assertEqual(code, 500)
        self.assertEqual(json.loads(raw), {"ok": False, "reason": "backend_action_failed"})

    def test_cross_origin_simple_post_is_rejected_before_dispatch(self):
        with patch.object(server, "run_action", return_value={"ok": True}) as dispatch:
            code, raw = http_call(
                server.CockpitHandler,
                "POST",
                "/api/actions/refresh",
                b"{}",
                {"Origin": "https://evil.example", "Content-Type": "text/plain"},
            )
        self.assertEqual(code, 403)
        self.assertEqual(json.loads(raw)["reason"], "origin_mismatch")
        dispatch.assert_not_called()

    def test_post_requires_json_content_type_and_bounded_body_before_dispatch(self):
        with patch.object(server, "run_action", return_value={"ok": True}) as dispatch:
            code, raw = http_call(
                server.CockpitHandler,
                "POST",
                "/api/actions/refresh",
                b"{}",
                {"Content-Type": "text/plain"},
            )
            self.assertEqual(code, 415)
            self.assertEqual(json.loads(raw)["reason"], "json_content_type_required")
            dispatch.assert_not_called()

            code, raw = http_call(
                server.CockpitHandler,
                "POST",
                "/api/actions/refresh",
                b"{}",
                {
                    "Content-Type": "application/json",
                    "Content-Length": str(server._MAX_POST_BYTES + 1),
                },
            )
            self.assertEqual(code, 413)
            self.assertEqual(json.loads(raw)["reason"], "request_body_too_large")
            dispatch.assert_not_called()

    def test_subscription_provider_cannot_be_deleted(self) -> None:
        """订阅账号由 Magpie 登录态管理，不能当普通供应商删除。"""
        subs = [p for p in ccs._all_providers() if p.get("subscription")]
        self.assertTrue(subs, "当前机器没有订阅账号，无法验证")
        pid = str(subs[0]["id"])
        result = ccs.delete_provider(pid, pid)
        self.assertFalse(result["ok"])
        self.assertEqual(result.get("reason"), "subscription_provider")

    def test_logical_model_group_uses_its_members_and_their_wire_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=pathlib.Path(tmp)/"providers.db"
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("CREATE TABLE providers (id,name,app_type,is_current,in_failover_queue,sort_index,settings_config)")
                for idx,provider in enumerate(("gpt-official","fandai")):
                    cfg=json.dumps({"base_url":"https://example.test/v1","model":"model-"+provider})
                    conn.execute("INSERT INTO providers VALUES (?,?, 'codex',?,0,?,?)",(provider,provider,int(idx==0),idx,cfg))
            cfg={"routing_groups":[{"id":"group/test","members":["fandai"]}]}
            with patch.object(gateway.magpie_optimizer,"load_config",return_value=cfg):
                rows=gateway.resolve_upstream_candidates("group/test",db_path=db)
                self.assertEqual([(r["id"],r["model"]) for r in rows],[("fandai","model-fandai")])
                self.assertEqual(gateway.resolve_upstream_candidates("group/missing",db_path=db),[])
                self.assertEqual(gateway.resolve_upstream_candidates("ccs-gpt/model-a",db_path=db)[0]["id"],"gpt-official")

    def test_menubar_summary_otp_whitelist_excludes_codes(self) -> None:
        raw = {
            "enabled": True,
            "running": True,
            "auto_paste": True,
            "legacy_running": False,
            "legacy_conflict": False,
            "captured_today": 3,
            "latest": {
                "id": "otp-99",
                "code": "654321",
                "brand": "BankDemo",
                "source_label": "短信",
                "received_at": "2026-12-13T12:00:00+08:00",
                "raw_text": "您的验证码是 654321",
            },
        }
        sanitized = server._sanitize_menubar_otp(raw)
        self.assertEqual(
            set(sanitized.keys()),
            {"enabled", "running", "legacy_running", "legacy_conflict", "captured_today", "has_latest"},
        )
        self.assertNotIn("latest", sanitized)
        self.assertNotIn("latest_meta", sanitized)
        self.assertTrue(sanitized["has_latest"])
        serialized = json.dumps(sanitized, ensure_ascii=False)
        for forbidden in ("otp-99", "654321", "BankDemo", "短信", "2026-12-13", "您的验证码"):
            self.assertNotIn(forbidden, serialized)

    def test_v2_summary_sleepless_preserves_unknown_fields_without_defaulting_off(self) -> None:
        with patch.object(server.collectors, "_cached", return_value={"ok": True, "power": {}}):
            snap = server._v2_summary_sleepless()
        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertIsNone(snap["active"])
        self.assertIsNone(snap["mode_label"])
        self.assertIsNone(snap["power"]["sleep_disabled"])
