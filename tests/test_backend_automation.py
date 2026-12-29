"""Offline regressions for automation receipts, health reports and concurrent state writers."""
import contextlib
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import io
import json
import multiprocessing
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch


BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))
import daily_system_optimize as daily
import dual_mac_self_heal as heal
# Construct the module-level bus without loading the host's policy.
with patch.object(Path, "is_file", return_value=False):
    import sync_evolve_bus as sync


def isolated_paths(stack, root):
    import interflow_bus as interflow
    import magpie_optimizer as magpie

    locations = (
        (daily, dict(HOME=root, STATE_DIR=root, LATEST_REPORT_FILE=root / "daily.md",
                     CRON_JOBS_FILE=root / "jobs.json", BOOK_SNAP_FILE=root / "book.json")),
        (magpie, dict(STATE_DIR=root, CONFIG_FILE=root / "config.json", MASK_EVENTS_FILE=root / "mask.json")),
        (interflow, dict(STATE_DIR=root, LEDGER_FILE=root / "ledger.json")),
        (sync, dict(STATE_DIR=root, POLICY_FILE=root / "policy.json", EVOLVE_SYNC_SCRIPT=root / "dummy.py")),
    )
    for module, attrs in locations:
        stack.enter_context(patch.multiple(module, **attrs))
    return interflow, magpie


def write_records(root, start, writer):
    with contextlib.ExitStack() as stack:
        interflow, magpie = isolated_paths(stack, root)
        original_read = Path.read_text

        def delayed_read(path, *args, **kwargs):
            data = original_read(path, *args, **kwargs)
            if path.parent == root:
                time.sleep(0.005)
            return data

        stack.enter_context(patch.object(Path, "read_text", delayed_read))
        start.wait(timeout=10)
        for index in range(4):
            name = f"synthetic-{writer}-{index}"
            interflow.record_feedback(kind="message", from_node="a", to_node="b", action=name, message="")
            magpie.upsert_routing_group({"id": name})
            magpie._record_mask_event("sample", name, [{"kind": "CUSTOM"}])


class IsolatedTest(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="automation-test-")))
        # External execution must be explicitly replaced by a fixture for each test.
        self.stack.enter_context(patch("subprocess.Popen", side_effect=AssertionError("external command")))
        self.stack.enter_context(patch("socket.create_connection", side_effect=AssertionError("network")))


class AutomationTests(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.interflow, self.magpie = isolated_paths(self.stack, self.root)
        self.stack.enter_context(patch.object(sync, "BUS", sync.SyncEvolveBus()))

    def test_profile_requires_success_of_each_provider_and_mode(self):
        cfg = self.magpie.load_config()
        cfg["profiles"].append({"id": "sample", "bindings": {
            "gemini": {"provider_id": "g", "mode": "route"},
            "codex": {"provider_id": "c", "mode": "direct"},
        }})
        self.magpie.save_config(cfg)
        with (patch.object(self.magpie.magpie_control, "get_full_snapshot", return_value={"ok": True}),
              patch.object(self.magpie.magpie_control, "switch_provider",
                           side_effect=lambda app, pid: {"ok": app == "codex"}),
              patch.object(self.magpie.magpie_control, "set_app_mode", return_value={"ok": False}) as mode):
            result = self.magpie.apply_profile("sample")
        self.assertFalse(result["ok"])
        self.assertEqual(self.magpie.load_config()["active_profile"], "balanced")
        self.assertEqual([c.args[0] for c in mode.call_args_list], ["codex"])
        self.assertFalse(result["applied"])

    def test_builtin_profile_rejects_empty_snapshot_and_applies_a_match(self):
        provider = {"app_type": "gemini", "id": "g", "name": "Gemini"}
        for snapshot in ({"ok": False}, {"ok": True, "providers": []},
                         {"ok": True, "providers": [dict(provider, name="sample")]}):
            with self.subTest(snapshot=snapshot), patch.object(self.magpie.magpie_control, "get_full_snapshot", return_value=snapshot):
                self.assertFalse(self.magpie.apply_profile("focus")["ok"])
                self.assertEqual(self.magpie.load_config()["active_profile"], "balanced")
        with (patch.object(self.magpie.magpie_control, "get_full_snapshot", return_value={"ok": True, "providers": [provider]}),
              patch.object(self.magpie.magpie_control, "switch_provider", return_value={"ok": True})):
            self.assertTrue(self.magpie.apply_profile("focus")["ok"])
        self.assertEqual(self.magpie.load_config()["active_profile"], "focus")

    def test_empty_snapshot_cannot_be_saved_as_active_profile(self):
        with patch.object(self.magpie.magpie_control, "get_full_snapshot", return_value={"ok": False}):
            self.assertFalse(self.magpie.save_current_profile("sample")["ok"])
        self.assertEqual(self.magpie.load_config()["active_profile"], "balanced")

    def test_two_named_groups_and_profiles_in_one_second_keep_their_own_ids(self):
        snap = {"ok": True, "providers": [{"app_type": "gemini", "id": "g", "name": "Gemini", "is_current": True}]}
        with patch.object(self.magpie.magpie_control, "get_full_snapshot", return_value=snap), patch("time.time", return_value=12):
            for name in ("研究", "写作", "研究"):
                self.magpie.upsert_routing_group({"name": name})
                self.magpie.save_current_profile(name)
        cfg = self.magpie.load_config()
        for key in ("routing_groups", "profiles"):
            with self.subTest(key=key):
                names = [v["name"] for v in cfg[key] if v["name"] in ("研究", "写作")]
                self.assertCountEqual(names, ["研究", "写作"])

    def test_gateway_trace_agrees_with_failure_counts_and_latest_model(self):
        control = self.magpie.magpie_control
        usage = self.root / "usage.jsonl"
        now = dt.datetime(2026, 11, 29, 12, tzinfo=dt.timezone.utc)

        class FixedTime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz) if tz else now.astimezone()

        rows = [
            {"agent": "Gemini CLI", "provider": "pg", "model": "z", "status": 200, "err": ""},
            {"agent": "Gemini CLI", "provider": "pg", "model": "a", "status": 504, "err": "timeout"},
            {"agent": "Codex", "provider": "pc", "model": "a", "status": 200, "err": "stream failed"},
        ]
        lines = [json.dumps({**row, "t": (now - dt.timedelta(seconds=3-i)).isoformat(), "source": "gateway"})
                 for i, row in enumerate(rows)]
        usage.write_text("\n".join(lines) + "\n", encoding="utf-8")
        providers = [{"id": "pg", "name": "Gemini"}, {"id": "pc", "name": "Codex"}]
        with (patch.object(control, "USAGE_FILE", usage), patch.object(control, "_CACHE", {}),
              patch.object(control, "_all_providers", return_value=providers),
              patch.object(self.magpie.live_request_events, "_read_concurrency", return_value={"active": []}),
              patch.object(self.magpie, "dt", types.SimpleNamespace(datetime=FixedTime))):
            data = self.magpie.build_live_decision_trace()
        self.assertEqual(data["summary"]["errors_today"], 2)
        self.assertEqual({p["name"]: p["errors"] for p in data["provider_pulse"]}, {"Gemini": 1, "Codex": 1})
        self.assertEqual(next(p for p in data["agent_pulse"] if p["app_type"] == "gemini")["last_model"], "a")
        for trace in data["traces"]:
            self.assertEqual("收到回执" in trace["steps"][-1], trace["model"] == "z")

    def test_independent_processes_keep_receipts_groups_and_mask_counts(self):
        self.magpie.load_config()
        self.interflow.LEDGER_FILE.write_text("[]")
        self.magpie.MASK_EVENTS_FILE.write_text("[]")
        ctx = multiprocessing.get_context("spawn")
        start = ctx.Barrier(4)
        writers = [ctx.Process(target=write_records, args=(self.root, start, i)) for i in range(4)]
        try:
            for proc in writers:
                proc.start()
            for proc in writers:
                proc.join(15)
                self.assertEqual(proc.exitcode, 0)
        finally:
            for proc in writers:
                if proc.is_alive():
                    proc.terminate()
                    proc.join(3)
        expected = {f"synthetic-{i}-{j}" for i in range(4) for j in range(4)}
        for label, found in (
            ("receipts", {e["action"] for e in self.interflow.get_interflow_state()["recent"]}),
            ("mask counts", {e["target"] for e in self.magpie._load_mask_events()}),
            ("routing groups", {g["id"].removeprefix("group/") for g in self.magpie.load_config()["routing_groups"]}),
        ):
            with self.subTest(label=label):
                self.assertEqual(expected - found, set())

    def dispatch(self, action, **kwargs):
        return self.interflow.dispatch_interflow(from_node="test", to_node="test", cmd=action, **kwargs)

    def test_dispatch_records_only_confirmed_outcomes(self):
        failed = {"ok": False}
        cases = [
            ("probe_gateway", patch.object(self.interflow.magpie_control, "probe_all_providers", return_value=failed)),
            ("probe_gateway", patch.object(self.interflow.magpie_control, "probe_all_providers",
                                          return_value={"ok": True, "results": [failed]})),
            ("sync_all", patch.object(sync.BUS, "trigger_now", return_value=failed)),
            ("feishu_test", patch.object(self.interflow, "_push_feishu_text", return_value=failed)),
            ("self_heal", patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, '{"ok":false}', ""))),
            ("self_heal", patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, 'invalid', ""))),
            ("unknown_command", contextlib.nullcontext()),
        ]
        for action, boundary in cases:
            with self.subTest(action=action), boundary:
                result = self.dispatch(action)
                self.assertFalse(result["ok"])
                self.assertEqual(result["entry"]["status"], "err")
        with patch.object(self.interflow, "_push_feishu_text", return_value=failed):
            self.assertFalse(self.dispatch("message", push_feishu=True)["ok"])
        self.assertTrue(self.dispatch("message")["ok"])
        with patch.object(self.interflow, "_push_feishu_text", return_value={"ok": True}):
            self.assertTrue(self.dispatch("feishu_test")["ok"])

    def test_dispatch_uses_existing_quant_and_ping_implementations(self):
        with patch.object(self.interflow.v2_collectors, "trigger_quant_self_evolve",
                          return_value={"ok": True, "run": {"summary": "fixture"}}):
            self.assertEqual(self.dispatch("quant_evolve")["summary"], "fixture")
        for reachable in (False, True):
            probe = types.SimpleNamespace(ping_targets=lambda: {"ok": True, "results": [{"ok": reachable}]})
            with self.subTest(reachable=reachable), patch.dict(sys.modules, {"mini_probe": probe}):
                self.assertEqual(self.dispatch("net_ping")["ok"], reachable)

    def test_sync_worker_reports_failure_timeout_missing_script_and_success(self):
        def immediate(*, target, **kwargs):
            return types.SimpleNamespace(start=target)

        for outcome, expected in ((None, False), (7, False), ("timeout", False), (0, True)):
            with self.subTest(outcome=outcome):
                bus = sync.SyncEvolveBus()
                sync.EVOLVE_SYNC_SCRIPT.unlink(missing_ok=True)
                if outcome is not None:
                    sync.EVOLVE_SYNC_SCRIPT.touch()
                with (patch.object(sync.threading, "Thread", side_effect=immediate),
                      patch("subprocess.run", return_value=subprocess.CompletedProcess([], outcome),
                            side_effect=subprocess.TimeoutExpired("fixture", 1) if outcome == "timeout" else None)):
                    bus.trigger_now("self_evolve_sync")
                events = [e for e in bus.status()["recent_events"] if e["source"].startswith("evolve_sync")]
                self.assertEqual(len(events), 1)
                self.assertEqual("已完成" in events[0]["summary"], expected)

    def test_invalid_sync_tier_and_failed_persistence_do_not_publish_success(self):
        bus = sync.BUS
        before = bus.status()
        self.assertFalse(bus.trigger_now("missing")["ok"])
        sync.POLICY_FILE.mkdir()
        self.assertFalse(bus.update_tier("stock_realtime", interval_sec=16)["ok"])
        self.assertEqual(bus.status()["version"], before["version"])
        self.assertEqual(bus.status()["tiers"][2]["interval_sec"], before["tiers"][2]["interval_sec"])

    def test_simultaneous_evolve_triggers_keep_one_pending_rerun(self):
        bus = sync.BUS
        sync.EVOLVE_SYNC_SCRIPT.touch()
        queued = []
        def enqueue(*, target, **kwargs):
            return types.SimpleNamespace(start=lambda: queued.append(target))
        with (patch.object(sync.threading, "Thread", side_effect=enqueue),
              patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run):
            for _ in range(3):
                self.assertTrue(bus.trigger_now("self_evolve_sync")["ok"])
            self.assertEqual(len(queued), 1)
            queued.pop()()
            self.assertEqual(run.call_count, 2)
        self.assertEqual(sum(e["source"] == "evolve_sync" for e in bus.status()["recent_events"]), 2)

    def test_next_scheduled_run_uses_scheduler_minimum_interval(self):
        with patch("time.time", return_value=1000):
            bus = sync.SyncEvolveBus()
            status = bus.update_tier("stock_realtime", interval_sec=1)["status"]
        tier = next(t for t in status["tiers"] if t["id"] == "stock_realtime")
        self.assertEqual(tier["next_in_sec"], 15)

    def test_daily_summary_counts_current_book_issues_before_diagnosis(self):
        stamp = dt.datetime.now().astimezone().isoformat()
        daily.BOOK_SNAP_FILE.write_text(json.dumps({"ok": False, "checked_at": stamp, "issues": ["sample issue"]}))
        with (patch.object(daily, "run_mini_self_heal", return_value={"ok": True}),
              patch.object(daily, "check_mini_launch_agents", return_value=(0, [], [])),
              patch.object(daily, "check_hermes_crons", return_value=(0, [])),
              patch.object(daily, "diagnose_with_hermes", return_value=None),
              contextlib.redirect_stdout(io.StringIO())):
            daily.main()
        text = daily.LATEST_REPORT_FILE.read_text()
        self.assertIn("sample issue", text)
        self.assertIn("发现 1 项", text)
        self.assertNotIn("均在健康阈值内", text)

    def test_invalid_cron_manifest_and_self_heal_timeout_are_reported(self):
        for malformed in ('{"other":1}', '{"jobs":[null]}', "null"):
            with self.subTest(malformed=malformed):
                daily.CRON_JOBS_FILE.write_text(malformed)
                self.assertTrue(daily.check_hermes_crons()[1])
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("fixture", 1)):
            self.assertFalse(daily.run_mini_self_heal()["ok"])
        for output in ("[]", "{}", "null"):
            with self.subTest(output=output), patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, output, "")):
                self.assertTrue(daily.run_mini_self_heal()["issues"])

    def test_launchd_retry_needs_a_healthy_followup(self):
        directory = self.root / "Library/LaunchAgents"
        directory.mkdir(parents=True)
        label = "local.dual-mac-billing-sync"
        (directory / f"{label}.plist").touch()
        for last_status, expected_bad in ((1, True), (0, False)):
            def listing(code):
                return subprocess.CompletedProcess([], 0, f"PID\tStatus\tLabel\n-\t{code}\t{label}\n", "")
            replies = [listing(1), subprocess.CompletedProcess([], 0, "", ""), listing(last_status)]
            with self.subTest(code=last_status), patch("subprocess.run", side_effect=replies):
                _, bad, _ = daily.check_mini_launch_agents()
                self.assertEqual(bool(bad), expected_bad)
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "")) as run:
            self.assertTrue(daily.check_mini_launch_agents()[1])
            self.assertEqual(run.call_count, 1)

    def test_sqlite_wal_commit_changes_gateway_watch_stamp_before_checkpoint(self):
        db = self.root / "cc-switch.db"
        with contextlib.closing(sqlite3.connect(db)) as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("CREATE TABLE providers(id)")
            before = sync.BUS._stat_file(db)
            con.execute("INSERT INTO providers VALUES ('synthetic-gemini')")
            con.commit()
            self.assertNotEqual(before, sync.BUS._stat_file(db))


class WatchdogTests(IsolatedTest):
    def test_cockpit_recovery_uses_launchd_without_stopping_a_running_backend(self):
        with patch.object(heal.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
            self.assertEqual(heal.kickstart_label("local.dual-mac-fleet-cockpit"), (True, "kickstarted"))
        argv = run.call_args.args[0]
        self.assertEqual(argv, ["launchctl", "kickstart", f"gui/{heal.os.getuid()}/local.dual-mac-fleet-cockpit"])

    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.multiple(heal, STATE_DIR=self.root, STATUS_FILE=self.root / "status.json",
                                                ALERT_STATE_FILE=self.root / "alerts.json"))

    def test_usage_chart_probe_recognizes_current_magpie_data_without_inventing_cache(self):
        counts = {"requests": 4, "errors": 1, "input_tokens": 7, "output_tokens": 3}
        rows = [dict(counts, hour=hour) for hour in range(24)]
        payload = {"ok": True, "engine": "magpie", "series": rows, "by_model": {"fixture": counts},
                   "by_provider": {"fixture": counts}, "by_day": {}}
        with patch.object(heal.http.client, "HTTPConnection") as http:
            result = http.return_value.getresponse.return_value
            result.status = 200
            result.read.side_effect = lambda: json.dumps(payload)
            self.assertEqual(heal.check_usage_chart_contract(), {"ok": True, "buckets": 24, "engine": "magpie"})
            rows[11]["hour"] = 12
            self.assertEqual(heal.check_usage_chart_contract(), {"ok": False, "reason": "invalid_usage_series"})
            rows[11]["hour"] = 11
            payload["by_provider"] = [counts]
            self.assertFalse(heal.check_usage_chart_contract()["ok"])
            http.return_value.close.assert_called()

    def test_book_route_probe_rejects_any_backup_for_the_pinned_gemini_prefix(self):
        scenes = ("coding", "quant", "ops", "automation", "knowledge")
        row = {"model": "gemini-4-neon", "wire_model": "ccs-gemini/gemini-4-neon",
               "effort": "high", "reason": "selected route only", "targets": []}
        configured = {"id": "gemini-4-neon", "scopes": ["configured"]}
        desktop = {"active": True, "default_scenario": "coding",
                   "scenarios": [{"id": name, "rows": [dict(row)]} for name in scenes]}
        payload = {"models": [configured], "failover": {"desktop": desktop}}
        self.assertTrue(heal.valid_desktop_routes(payload))
        desktop["scenarios"][-1]["rows"][0]["targets"] = [
            {"provider": "codex-official", "effort": "high", "benchmark": "fixture"}
        ]
        self.assertFalse(heal.valid_desktop_routes(payload))

    def test_standby_needs_corresponding_gateway_and_client_evidence(self):
        scenes = ("coding", "quant", "ops", "automation", "knowledge")
        row = {"model":"gemini-4-neon","wire_model":"ccs-gemini/gemini-4-neon","targets":[],"reason":"single"}
        desk = {"active":False,"default_scenario":"ops","scenarios":[{"id":s,"rows":[dict(row)]} for s in scenes]}
        client = {"desktop_entry":False, "active":False, "model":"fixture", "local_port":None}
        data = {"models":[{"id":row["model"],"scopes":["configured"]}],
                "failover":{"client":client, "desktop":desk}}
        health = {"ok":True, "service":"fleet-gateway-engine","port":21003,"mode":"standby","desktop_active":False}
        self.assertFalse(heal.valid_desktop_routes(data))
        self.assertTrue(heal.valid_desktop_routes(data, gateway=health))
        for k,v in (("desktop_active",True),("mode","desktop-active"),("port",21002),("service","other"),("ok",False)):
            self.assertFalse(heal.valid_desktop_routes(data, gateway={**health,k:v}))
        for invalid in ({}, {**client,"model":""},{**client,"local_port":21003},{**client,"desktop_entry":True}):
            data["failover"]["client"] = invalid
            self.assertFalse(heal.valid_desktop_routes(data,gateway=health))
        data["failover"]["client"]=client
        desk["scenarios"][0]["rows"]= []
        self.assertFalse(heal.valid_desktop_routes(data,gateway=health))

    def test_direct_routes_match_current_catalog_even_after_provider_removal(self):
        row = {"model":"alpha","wire_model":"alpha","effort":"high","reason":"direct","targets":[]}
        catalog = {"models":[{"slug":"alpha","supported_in_api":True,"visibility":"list",
                              "supported_reasoning_levels":[{"effort":"high"}]}]}
        desk = {"active":False,"direct_only":True,"default_scenario":"ops",
                "scenarios":[{"id":s,"rows":[dict(row)]} for s in ("coding","quant","ops","automation","knowledge")]}
        data = {"models":[{"id":"alpha","scopes":["configured"]}],
                "failover":{"client":{"desktop_entry":False,"active":False,"model":"alpha","local_port":None},"desktop":desk}}
        health = {"ok":True,"service":"fleet-gateway-engine","port":21003,"mode":"standby","desktop_active":False,
                  "single_attempt":True,"responses_failover":False}
        with tempfile.TemporaryDirectory() as tmp, patch.object(heal,"HOME",Path(tmp)):
            src=Path(tmp)/".codex/cc-switch-model-catalog.json"
            src.parent.mkdir()
            self.assertFalse(heal.valid_desktop_routes(data,gateway=health))
            src.write_text(json.dumps(catalog))
            self.assertTrue(heal.valid_desktop_routes(data,gateway=health))
            for bad in ({"effort":"low"},{"targets":[{"provider":"backup","benchmark":"ok","effort":"high"}]},
                        {"reason":""},{"wire_model":"ccs-gemini/alpha"}):
                desk["scenarios"][0]["rows"]=[{**row,**bad}]
                self.assertFalse(heal.valid_desktop_routes(data,gateway=health))
            desk["scenarios"][0]["rows"]=[row]
            self.assertFalse(heal.valid_desktop_routes(data,gateway={**health,"responses_failover":True}))
            catalog["models"][0]["supported_reasoning_levels"].append({"effort":"xhigh"})
            src.write_text(json.dumps(catalog))
            self.assertFalse(heal.valid_desktop_routes(data,gateway=health))

    def isolate_watchdog(self, role):
        boundaries = {
            "detect_host_role": role,
            "check_and_heal_services": ([], []),
            "rotate_oversized_logs": [],
            "maybe_clean_homebrew_cache": None,
            "check_resources": ({}, []),
            "sample_port_audit_cached": None,
            "check_usage_chart_contract": {"ok": True},
            "check_model_failover_contract": {"ok": True},
            "check_v2_ops_and_ports": {"ok": True, "skipped": False, "status": "ok", "issues": []},
            "push_book_snapshot_to_mini": True,
        }
        for name, value in boundaries.items():
            self.stack.enter_context(patch.object(heal, name, return_value=value))
        self.stack.enter_context(patch("route_policy_probe.check_single_route_policy",
                                       return_value={"ok": True, "issues": []}))
        self.stack.enter_context(patch("builtins.print"))
        # Serialize the alert inputs immediately. A later mutation cannot repair an already sent alert.
        def alert(role, issues):
            return {"sent": bool(issues), "test_issue_count": len(issues)}
        self.stack.enter_context(patch.object(heal, "send_rate_limited_alert", side_effect=alert))

    def test_book_alert_sees_every_contract_failure_before_report_is_written(self):
        import backend_contracts

        self.isolate_watchdog("book")
        snapshots = [
            {"power": {"sleep_disabled": True}, "lid_label": "已关", "debug": "synthetic-private-detail"},
            {"ok": False, "debug": "synthetic-private-detail"},
            {"ok": True, "links_matrix": [{"id": "mesh", "status": "ok"}]},
            *({"ok": True, "link": link, "points": [{"time": "fixture", "tx_bytes": None, "rx_bytes": None}] * 24}
              for link in ("tailscale", "thunderbolt")),
            {"ok": True, "rows": [], "missing": ["000001.SZ"]},
        ]
        with (patch.object(backend_contracts, "_read", side_effect=snapshots),
              patch.object(backend_contracts.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)),
              patch.object(heal, "check_usage_chart_contract", return_value={"ok": False, "reason": "invalid_usage_series"}),
              patch.object(heal, "check_model_failover_contract", return_value={"ok": False, "reason": "fixture"})):
            heal.main()
        report = json.loads(heal.STATUS_FILE.read_text())
        self.assertFalse(report["ok"])
        self.assertEqual(report["alert"]["test_issue_count"], 4)
        self.assertEqual(len(report["issues"]), 4)
        self.assertFalse(report["backend_contracts"]["ok"])
        self.assertEqual(report["backend_contracts"]["failed_count"], 2)
        self.assertIn("gemini_catalogue_unavailable", report["backend_contracts"]["reason"])
        self.assertNotIn("synthetic-private-detail", heal.STATUS_FILE.read_text())

    def test_backend_contract_check_is_book_only_and_exception_is_redacted(self):
        for role, problem in (("book", False), ("book", True), ("mini", False)):
            with self.subTest(role=role, problem=problem), contextlib.ExitStack() as fixtures:
                fixtures.enter_context(patch.object(self, "stack", fixtures))
                self.isolate_watchdog(role)
                checker = Mock(side_effect=RuntimeError("synthetic-private-detail") if problem else None,
                               return_value={"ok": True, "reason": "ok", "gemini": {"status": "guard_not_selected"}})
                fixtures.enter_context(patch.dict(sys.modules, {"backend_contracts": types.SimpleNamespace(check_backend_contracts=checker)}))
                heal.main()
                report = json.loads(heal.STATUS_FILE.read_text())
                self.assertEqual(report["ok"], not problem)
                self.assertEqual("backend_contracts" in report, role == "book")
                self.assertEqual(checker.call_count, int(role == "book"))
                self.assertEqual(report["alert"]["test_issue_count"], int(problem))
                self.assertNotIn("synthetic-private-detail", heal.STATUS_FILE.read_text())

    def test_overlapping_watchdogs_both_publish_complete_reports(self):
        self.isolate_watchdog("mini")
        before_replace = threading.Barrier(2)
        replace = Path.replace
        publication_paths = []

        def overlapping_replace(path, dest):
            if dest == heal.STATUS_FILE:
                publication_paths.append(path)
                try:
                    before_replace.wait(timeout=0.25)
                except threading.BrokenBarrierError:
                    pass
            return replace(path, dest)

        with patch.object(Path, "replace", overlapping_replace), ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(lambda _: heal.main(), range(2))), [0, 0])
        self.assertEqual(len(set(publication_paths)), 2)
        self.assertTrue(json.loads(heal.STATUS_FILE.read_text())["ok"])

    def test_zero_size_evaluation_dimension_fails_closed(self):
        model = {"id": "gemini", "scopes": ["configured"]}
        row = {"model": "gemini", "attempts": [{}], "status": "scored", "identity_verified": True,
               "scores": {"test": {"count": 0, "correct": 0, "answered": 0, "score": 0}}, "overall": 0}
        report = {"dimensions": [{"id": "test", "count": 0}], "results": [row],
                  "total": 1, "attempted": 1, "scored": 1}
        self.assertFalse(heal.valid_evaluation_payload({"models": [model], "evaluation": report}))

    def test_v2_ops_and_ports_probe_alerts_skips_unupgraded_and_is_book_only(self):
        cases = (
            (
                "book",
                {
                    "ok": False,
                    "skipped": False,
                    "status": "degraded",
                    "issues": ["sampling_heartbeat_stale:book", "port_multiple_listeners:21003"],
                },
                False,
                2,
            ),
            (
                "book",
                {"ok": True, "skipped": True, "status": "skipped_unupgraded", "issues": []},
                True,
                0,
            ),
            (
                "mini",
                {"ok": False, "skipped": False, "status": "degraded", "issues": ["should_not_run"]},
                True,
                0,
            ),
        )
        for role, probe_result, expect_ok, expect_issue_count in cases:
            with self.subTest(role=role, status=probe_result["status"]), contextlib.ExitStack() as fixtures:
                fixtures.enter_context(patch.object(self, "stack", fixtures))
                self.isolate_watchdog(role)
                probe_mock = Mock(return_value=probe_result)
                fixtures.enter_context(patch.object(heal, "check_v2_ops_and_ports", probe_mock))
                fixtures.enter_context(
                    patch.dict(
                        sys.modules,
                        {
                            "backend_contracts": types.SimpleNamespace(
                                check_backend_contracts=Mock(return_value={"ok": True, "reason": "ok"})
                            )
                        },
                    )
                )
                heal.main()
                report = json.loads(heal.STATUS_FILE.read_text())
                self.assertEqual(probe_mock.call_count, int(role == "book"))
                self.assertEqual("v2_probe" in report, role == "book")
                self.assertEqual(report["ok"], expect_ok)
                self.assertEqual(report["alert"]["test_issue_count"], expect_issue_count)
                self.assertEqual(report["alert"]["sent"], bool(expect_issue_count))
                if role == "book":
                    self.assertEqual(report["v2_probe"]["status"], probe_result["status"])
                    for code in probe_result["issues"]:
                        self.assertTrue(any(code in item for item in report["issues"]))


if __name__ == "__main__":
    unittest.main()
