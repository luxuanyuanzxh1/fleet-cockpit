import base64
import concurrent.futures
import json
import pathlib
import sqlite3
import sys
import tempfile
import time
import unittest
import urllib.error
from unittest.mock import patch

BACKEND = pathlib.Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))

import magpie_control
import chatgpt_oauth_pool
import dsh_cockpit_runtime
import gateway_proxy_engine
import login_hub
import mini_probe
import proxy_request_logger
import system_telemetry
import bitwarden_vault
import agent_task_guard


def _fake_jwt(acct_id: str, exp: int, plan: str = "prolite") -> str:
    hdr = base64.urlsafe_b64encode(json.dumps({"alg": "RS256"}).encode()).decode().rstrip("=")
    body = base64.urlsafe_b64encode(
        json.dumps({"exp": exp, "https://api.openai.com/auth": {"chatgpt_account_id": acct_id, "chatgpt_plan_type": plan}}).encode()
    ).decode().rstrip("=")
    return f"{hdr}.{body}.sig"


class GatewayPoolLoginDshTests(unittest.TestCase):
    def test_oauth_pool_sync_sticky_and_zero_secret_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            pool_file = root / "pool.json"
            f1 = root / "auth1.json"
            f2 = root / "auth2.json"
            future_exp = int(time.time()) + 7200
            f1.write_text(json.dumps({"tokens": {"access_token": _fake_jwt("acct_aaa111222333", future_exp), "refresh_token": "rt_secret_1", "account_id": "acct_aaa111222333"}}), encoding="utf-8")
            f2.write_text(json.dumps({"tokens": {"access_token": _fake_jwt("acct_bbb444555666", future_exp + 3600), "refresh_token": "rt_secret_2", "account_id": "acct_bbb444555666"}}), encoding="utf-8")

            res = chatgpt_oauth_pool.sync_from_local_files(pool_file=pool_file, discovery_files=(f1, f2))
            self.assertTrue(res["ok"])
            self.assertEqual(res["total"], 2)

            a1 = chatgpt_oauth_pool.select_account(session_key="sess-sticky-1", pool_file=pool_file, auto_sync=False)
            a2 = chatgpt_oauth_pool.select_account(session_key="sess-sticky-1", pool_file=pool_file, auto_sync=False)
            self.assertEqual(a1["account_id"], a2["account_id"])

            # Cooldown forces rotation to second account
            chatgpt_oauth_pool.record_outcome(a1["account_id"], ok=False, status_code=429, error="rate_limit", pool_file=pool_file)
            a3 = chatgpt_oauth_pool.select_account(session_key="sess-new-2", pool_file=pool_file, auto_sync=False)
            self.assertNotEqual(a3["account_id"], a1["account_id"])

            status = chatgpt_oauth_pool.get_pool_status(pool_file=pool_file, auto_sync=False)
            blob = json.dumps(status)
            self.assertNotIn("rt_secret_1", blob)
            self.assertNotIn("rt_secret_2", blob)
            self.assertEqual(status["total"], 2)

    def test_proxy_request_logger_sse_extract_and_db_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = pathlib.Path(tmp) / "test.db"
            con = sqlite3.connect(str(db))
            con.executescript(
                """
                CREATE TABLE model_pricing (
                    model_id TEXT PRIMARY KEY, display_name TEXT,
                    input_cost_per_million TEXT, output_cost_per_million TEXT,
                    cache_read_cost_per_million TEXT, cache_creation_cost_per_million TEXT
                );
                INSERT INTO model_pricing VALUES ('gemini-4-neon', 'Gemini 4 Neon', '2.0', '12.0', '0.2', '0');
                CREATE TABLE proxy_request_logs (
                    request_id TEXT PRIMARY KEY, provider_id TEXT NOT NULL, app_type TEXT NOT NULL,
                    model TEXT NOT NULL, request_model TEXT, pricing_model TEXT,
                    input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
                    cache_read_tokens INTEGER NOT NULL DEFAULT 0, cache_creation_tokens INTEGER NOT NULL DEFAULT 0,
                    input_cost_usd TEXT NOT NULL DEFAULT '0', output_cost_usd TEXT NOT NULL DEFAULT '0',
                    cache_read_cost_usd TEXT NOT NULL DEFAULT '0', cache_creation_cost_usd TEXT NOT NULL DEFAULT '0',
                    total_cost_usd TEXT NOT NULL DEFAULT '0', latency_ms INTEGER NOT NULL,
                    first_token_ms INTEGER, duration_ms INTEGER, status_code INTEGER NOT NULL,
                    error_message TEXT, session_id TEXT, provider_type TEXT, is_streaming INTEGER NOT NULL DEFAULT 0,
                    cost_multiplier TEXT NOT NULL DEFAULT '1.0', created_at INTEGER NOT NULL,
                    data_source TEXT NOT NULL DEFAULT 'proxy', input_token_semantics INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            con.commit()
            con.close()

            ext = proxy_request_logger.StreamUsageExtractor()
            ext.feed(b'event: response.completed\ndata: {"response":{"model":"gemini-4-neon","usage":{"input_tokens":100000,"output_tokens":1000,"input_tokens_details":{"cached_tokens":90000}}}}\n\n')
            ext.finish()
            self.assertEqual(ext.input_tokens, 100000)
            self.assertEqual(ext.cache_read_tokens, 90000)
            self.assertEqual(ext.output_tokens, 1000)
            self.assertEqual(ext.input_token_semantics, 1)

            row = proxy_request_logger.log_request(
                provider_id="fandai", app_type="codex", model=ext.response_model,
                input_tokens=ext.input_tokens, output_tokens=ext.output_tokens,
                cache_read_tokens=ext.cache_read_tokens, latency_ms=1200, first_token_ms=400,
                status_code=200, db_path=db, sync=True,
            )
            # Billable new_in=10k ($0.02) + cache_read=90k ($0.018) + out=1k ($0.012) = $0.05
            self.assertAlmostEqual(float(row["total_cost_usd"]), 0.05, places=4)
            con = sqlite3.connect(str(db))
            cnt = con.execute("SELECT COUNT(*) FROM proxy_request_logs").fetchone()[0]
            con.close()
            self.assertEqual(cnt, 1)

    def test_dual_window_concurrent_gpt_and_gemini_resolution_and_cache_optimizer(self) -> None:
        def _resolve(m: str):
            return gateway_proxy_engine.resolve_upstream_candidates(m, app_type="codex")

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_gpt = pool.submit(_resolve, "ccs-gpt/gpt-6.2-sol")
            f_gem = pool.submit(_resolve, "ccs-gemini/gemini-4-neon")
            c_gpt = f_gpt.result()
            c_gem = f_gem.result()
        self.assertTrue(c_gpt and c_gpt[0]["id"] in ("gpt-official", "codex-official"))
        self.assertTrue(c_gpt[0].get("use_oauth_pool"))
        self.assertTrue(c_gem and c_gem[0]["id"] == "fandai")

        # Cache optimizer injects cache_control on Anthropic/Qwen messages & prompt_cache_key on OpenAI/Responses
        msg_payload = {"model": "qwen3.8-max", "system": "A" * 600, "tools": [{"name": "t1"}], "messages": [{"role": "user", "content": "1"}, {"role": "assistant", "content": "2" * 300}, {"role": "user", "content": "3"}]}
        patched, changed = gateway_proxy_engine.optimize_prompt_cache_payload(
            msg_payload, req_path="/v1/messages", provider_id="dashscope", session_key="sess1"
        )
        self.assertTrue(changed)
        self.assertEqual(patched["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(patched["tools"][-1]["cache_control"], {"type": "ephemeral"})

        resp_payload = {"model": "gpt-6.2-sol", "input": "hi"}
        patched2, changed2 = gateway_proxy_engine.optimize_prompt_cache_payload(
            resp_payload, req_path="/v1/responses", provider_id="gpt-official", session_key="sess1"
        )
        self.assertTrue(changed2)
        self.assertTrue(patched2["prompt_cache_key"].startswith("fleet_"))

    def test_analytics_past_future_matrix_and_semantics_cache_hit_rate(self) -> None:
        an = magpie_control.get_usage_analytics(period="today")
        self.assertTrue(an["ok"])
        self.assertEqual(len(an["series"]), 24)
        self.assertIn("heatmap_matrix", an)
        self.assertEqual(an["heatmap_matrix"]["mode"], "week_hourly")
        self.assertEqual(len(an["heatmap_matrix"]["rows"]), 7)
        self.assertEqual(len(an["heatmap_matrix"]["rows"][0]["cells"]), 24)
        # Verify semantics-aware 30d model cache hit rate is NOT halved (~90%+ for gpt-6.2-sol / gemini-4-neon)
        snap = magpie_control.get_full_snapshot()
        u30 = snap.get("model_usage_30d") or {}
        if "gpt-6.2-astra" in u30 and u30["gpt-6.2-astra"]["requests"] > 10:
            self.assertGreater(u30["gpt-6.2-astra"]["cache_hit_rate"], 70.0)
            self.assertGreater(u30["gpt-6.2-astra"]["cache_read_tokens"], 0)
            self.assertGreater(u30["gpt-6.2-astra"]["new_input"], 0)
        if "gpt-6.1-terra" in u30 and u30["gpt-6.1-terra"]["requests"] > 10:
            self.assertGreater(u30["gpt-6.1-terra"]["cache_hit_rate"], 80.0)
            mon = system_telemetry.inspect_factory_node("m-model:gpt-6.1-terra", overview={}, ccswitch=snap)
            items_map = {it["k"]: it["v"] for it in (mon.get("items") or [])}
            self.assertNotEqual(items_map.get("缓存读取 Token"), "0")
            self.assertNotEqual(items_map.get("新输入 / 输出 Token"), "0 / 0")

    def test_login_hub_and_dsh_isolated_profile(self) -> None:
        t0 = time.monotonic()
        hub = login_hub.build_login_hub_snapshot(None)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertTrue(hub["ok"])
        self.assertGreaterEqual(len(hub["groups"]), 4)
        bad = login_hub.launch_login_target("unknown-xyz", "web")
        self.assertFalse(bad["ok"])

        with patch.object(login_hub.mini_transport.MINI, "write_probe_with_route", return_value=({"ok": True}, "tailscale")) as mock_probe:
            xhs_res = login_hub.launch_login_target("xiaohongshu", "mini_web")
            self.assertTrue(xhs_res["ok"])
            mock_probe.assert_called_once_with(
                "/launch",
                {"kind": "media_url", "value": "https://www.xiaohongshu.com/explore"},
                timeout=12,
            )

        bad_media = mini_probe.launch_allowlisted("media_url", "https://evil.example.com/")
        self.assertFalse(bad_media["ok"])
        self.assertEqual(bad_media["reason"], "url_not_allowlisted")
        with tempfile.TemporaryDirectory() as tmp:
            prof = pathlib.Path(tmp) / "media-chrome"
            with patch.object(mini_probe, "MEDIA_CHROME_PROFILE", prof), \
                 patch.object(mini_probe.pathlib.Path, "is_file", return_value=True), \
                 patch.object(mini_probe.subprocess, "Popen") as mock_popen:
                ok_media = mini_probe.launch_allowlisted("media_url", "https://www.xiaohongshu.com/explore")
                self.assertTrue(ok_media["ok"])
                self.assertEqual(ok_media["cdp_port"], 9225)
                args = mock_popen.call_args[0][0]
                self.assertIn(f"--user-data-dir={prof}", args)
                self.assertIn("--remote-debugging-port=9225", args)
                self.assertEqual(args[-1], "https://www.xiaohongshu.com/explore")

        dsh = dsh_cockpit_runtime.get_dsh_status()
        self.assertTrue(dsh["profile_ready"])

        self.assertTrue(dsh["web_profile_ready"])
        self.assertTrue(dsh["client_ready"])
        self.assertEqual(dsh["web_port"], 20003)
        self.assertGreaterEqual(dsh["tools_count"], 18)
        self.assertTrue(dsh["plugin_ready"])
        self.assertTrue(dsh["quant_profile_isolated"])
        self.assertTrue(dsh["history_isolated"])
        self.assertTrue(dsh["history_dir"].endswith("fleet-cockpit-data"))

        with tempfile.TemporaryDirectory() as tmp:
            pdir = pathlib.Path(tmp) / "fake-profile"
            pdir.mkdir(parents=True, exist_ok=True)
            patch_yml = pdir / "cordis.patch.yml"
            patch_yml.write_text("- id: working-directory\n  config:\n    defaultDirectory: /tmp\n", encoding="utf-8")
            self.assertFalse(dsh_cockpit_runtime._is_profile_history_isolated(pdir))
            self.assertTrue(dsh_cockpit_runtime.ensure_profile_history_isolated(pdir))
            self.assertTrue(dsh_cockpit_runtime._is_profile_history_isolated(pdir))
            text = patch_yml.read_text(encoding="utf-8")
            self.assertIn("dshHomePath('fleet-cockpit-data', 'sessions')", text)
            self.assertIn("dshHomePath('fleet-cockpit-data', 'storages')", text)
            self.assertIn("dshHomePath('fleet-cockpit-data')", text)
            self.assertTrue(dsh_cockpit_runtime.ensure_profile_history_isolated(pdir))
            self.assertEqual(patch_yml.read_text(encoding="utf-8").count("session-persistence-jsonl"), 1)

    def test_mini_login_never_replays_denied_or_unconfirmed_launch(self) -> None:
        transport = login_hub.mini_transport
        for target, mode in (("xiaohongshu", "mini_web"), ("quark", "mini_app")):
            with self.subTest(target=target), patch.object(transport.MINI, "write_command") as ssh:
                with patch.object(transport.MINI, "write_probe_with_route", return_value=({"ok": False}, "tailscale")):
                    self.assertEqual(login_hub.launch_login_target(target, mode)["status"], "rejected")
                with patch.object(transport.MINI, "write_probe_with_route", return_value=({}, "tailscale")):
                    self.assertEqual(login_hub.launch_login_target(target, mode)["status"], "unknown")
                for error, status in (
                    (urllib.error.HTTPError("http://fixture/route", 403, "refused", {}, None), "rejected"),
                    (transport.UnconfirmedWrite("fixture"), "unknown"),
                ):
                    with patch.object(transport.MINI, "write_probe_with_route", side_effect=error):
                        self.assertEqual(login_hub.launch_login_target(target, mode)["status"], status)
                self.assertEqual(ssh.call_count, 0)
                ssh.return_value = "", "tailscale_ssh"
                with patch.object(transport.MINI, "write_probe_with_route", side_effect=transport.ProbeUnavailable):
                    self.assertTrue(login_hub.launch_login_target(target, mode)["ok"])
                self.assertEqual(ssh.call_count, 1)

    def test_agent_task_guard_conflict_worktree_and_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            leases_file = root / "leases.json"
            target_dir = root / "project-0073"
            target_file = target_dir / "backend/server.py"
            target_file.parent.mkdir(parents=True, exist_ok=True)
            target_file.write_text("# demo\n", encoding="utf-8")

            # Codex acquires directory lease
            r1 = agent_task_guard.acquire_lease(
                "codex", [str(target_dir)], task_id="T-CODEX", ttl_sec=120,
                note="editing cockpit", leases_file=leases_file,
            )
            self.assertTrue(r1["ok"])
            lid = r1["lease"]["lease_id"]

            # DSH trying to write overlapping file is blocked
            r2 = agent_task_guard.acquire_lease(
                "dsh", [str(target_file)], task_id="T-DSH", ttl_sec=120,
                leases_file=leases_file,
            )
            self.assertFalse(r2["ok"])
            self.assertTrue(r2["conflict"])
            self.assertEqual(r2["conflicts"][0]["holder_agent"], "codex")

            # Separate worktree allows DSH without colliding
            r3 = agent_task_guard.acquire_lease(
                "dsh", [str(target_file)], task_id="T-DSH-WT", ttl_sec=120,
                worktree_path=str(root / "wt-dsh"), leases_file=leases_file,
            )
            self.assertTrue(r3["ok"])

            rel = agent_task_guard.release_lease(lid, agent="codex", leases_file=leases_file)
            self.assertEqual(rel["released_count"], 1)
            agent_task_guard.release_lease(r3["lease"]["lease_id"], agent="dsh", leases_file=leases_file)

            # Now DSH can acquire directly on the main file
            r4 = agent_task_guard.acquire_lease(
                "dsh", [str(target_file)], task_id="T-DSH-2", ttl_sec=120,
                leases_file=leases_file,
            )
            self.assertTrue(r4["ok"])
            agent_task_guard.release_lease(r4["lease"]["lease_id"], agent="dsh", leases_file=leases_file)

    def test_bitwarden_vault_memory_session_audit_and_platform_sync(self) -> None:
        # Verify platform sync detection works cleanly without unlocking real vault
        ps = bitwarden_vault.detect_platform_sync_readiness()
        self.assertIn("platforms", ps)
        self.assertEqual(len(ps["platforms"]), 3)

        # Test locked boundary: listing items must fail closed when locked
        with patch.object(bitwarden_vault, "_run_bw") as mock_bw:
            mock_bw.return_value = (0, json.dumps({"status": "locked", "userEmail": "demo@example.com"}), "")
            bitwarden_vault.lock_vault()
            res_locked = bitwarden_vault.list_vault_items()
            self.assertFalse(res_locked["ok"])
            self.assertTrue(res_locked.get("locked"))

        # Test password generator + mocked unlock -> list -> detail -> audit -> lock cleanup
        fake_items = [
            {
                "id": "it-1", "type": 1, "name": "GitHub", "folderId": "f-1", "favorite": True,
                "login": {"username": "dev@example.com", "password": "weak", "totp": "JBSWY3DPEHPK3PXP", "uris": [{"uri": "https://github.com"}]},
                "revisionDate": "2026-11-27T10:00:00Z",
            },
            {
                "id": "it-2", "type": 1, "name": "Legacy Site", "folderId": None, "favorite": False,
                "login": {"username": "dev@example.com", "password": "weak", "uris": [{"uri": "http://legacy.example.com"}]},
                "revisionDate": "2026-11-27T10:00:00Z",
            },
        ]
        fake_folders = [{"id": "f-1", "name": "开发"}]

        def _fake_bw(args, **kwargs):
            if args[0] == "unlock":
                # Master password must travel ONLY via extra_env, never CLI args
                self.assertNotIn("secret-master", args)
                self.assertEqual((kwargs.get("extra_env") or {}).get("BW_PASSWORD"), "secret-master")
                return 0, "Q2xlYW5GYWtlU2Vzc2lvbktleUZvclVuaXRUZXN0MTIzNDU2Nzg5MDEyMzQ1Njc4OTA=\n", ""
            if args[0] == "sync":
                return 0, "Syncing complete.", ""
            if args[0] == "status":
                return 0, json.dumps({"status": "unlocked", "userEmail": "demo@example.com", "serverUrl": "https://vault.bitwarden.com"}), ""
            if args[:2] == ["list", "folders"]:
                return 0, json.dumps(fake_folders), ""
            if args[:2] == ["list", "items"]:
                return 0, json.dumps(fake_items), ""
            if args[:2] == ["get", "totp"]:
                return 0, "123456\n", ""
            if args[0] == "generate":
                return 0, "Xy9!Kp2#Lm8@Qr4$Wz6^\n", ""
            if args[0] == "lock":
                return 0, "Your vault is locked.", ""
            return 0, "{}", ""

        with patch.object(bitwarden_vault, "_run_bw", side_effect=_fake_bw):
            u = bitwarden_vault.unlock_vault("secret-master", auto_lock_minutes=10)
            self.assertTrue(u["ok"])
            self.assertTrue(u["unlocked"])
            # Session key must NEVER appear in returned HTTP payload
            self.assertNotIn("Q2xlYW5GYWtlU2Vzc2lvbktleUZvclVuaXRUZXN0MTIzNDU2Nzg5MDEyMzQ1Njc4OTA=", json.dumps(u))

            lst = bitwarden_vault.list_vault_items(search="github")
            self.assertTrue(lst["ok"])
            self.assertEqual(len(lst["items"]), 1)
            self.assertEqual(lst["audit"]["weak_count"], 2)
            self.assertEqual(lst["audit"]["reused_count"], 2)
            self.assertEqual(lst["audit"]["totp_count"], 1)

            det = bitwarden_vault.get_item_detail("it-1")
            self.assertTrue(det["ok"])
            self.assertEqual(det["item"]["login"]["username"], "dev@example.com")
            self.assertEqual(det["item"]["totp_live"]["code"], "123456")

            gen = bitwarden_vault.generate_password({"mode": "password", "length": 20})
            self.assertTrue(gen["ok"])
            self.assertEqual(len(gen["value"]), 20)

            lk = bitwarden_vault.lock_vault()
            self.assertFalse(lk["unlocked"])

        # Test automatic recovery when stale CLI token triggers invalid_grant, and API-key login safety
        calls = []
        def _fake_invalid_grant(args, **kwargs):
            calls.append(args[0])
            if args[0] == "status":
                return 0, json.dumps({"status": "locked", "userEmail": "demo@example.com", "serverUrl": "https://vault.bitwarden.com"}), ""
            if args[0] == "unlock":
                if "login" not in calls:
                    return 1, "", "Unable to fetch ServerConfig from https://vault.bitwarden.com/api ErrorResponse { response: { error: 'invalid_grant' }, statusCode: 400 }"
                return 0, "Q2xlYW5GYWtlU2Vzc2lvbktleUZvclVuaXRUZXN0MTIzNDU2Nzg5MDEyMzQ1Njc4OTA=\n", ""
            if args[0] == "logout":
                return 0, "You have logged out.", ""
            if args[0] == "login" and "--apikey" in args:
                self.assertEqual((kwargs.get("extra_env") or {}).get("BW_CLIENTID"), "user.demo")
                self.assertEqual((kwargs.get("extra_env") or {}).get("BW_CLIENTSECRET"), "sec_demo")
                return 0, "You are logged in!", ""
            if args[0] == "login":
                return 1, "", "Two-step login required"
            return 0, "", ""

        with patch.object(bitwarden_vault, "_run_bw", side_effect=_fake_invalid_grant):
            r1 = bitwarden_vault.unlock_vault("secret-master")
            self.assertFalse(r1["ok"])
            self.assertTrue(r1.get("need_relogin"))
            self.assertTrue(r1.get("need_2fa"))
            r2 = bitwarden_vault.login_with_apikey("user.demo", "sec_demo", "secret-master")
            self.assertTrue(r2["ok"])
            self.assertTrue(r2["unlocked"])
            bitwarden_vault.lock_vault()


if __name__ == "__main__":
    unittest.main()
