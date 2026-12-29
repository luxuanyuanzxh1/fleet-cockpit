import json
import datetime as dt
import importlib.util
import pathlib
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing

BACKEND = pathlib.Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))

import magpie_control
import collectors
import dual_mac_self_heal
import mini_probe
import model_benchmarks as bench

_srv_spec = importlib.util.spec_from_file_location("cockpit_server", BACKEND / "server.py")
assert _srv_spec and _srv_spec.loader
cockpit_server = importlib.util.module_from_spec(_srv_spec)
_srv_spec.loader.exec_module(cockpit_server)


class FleetCockpitTests(unittest.TestCase):
    def test_tool_registry_can_fail_without_faking_a_healthy_route(self):
        from unittest import mock
        for error in (json.JSONDecodeError("short file", "", 0), ValueError("invalid routes"), PermissionError()):
            with mock.patch.object(collectors.capability_router, "load_routes", side_effect=error), \
                    mock.patch.object(collectors.capability_router, "get_rsi_status", side_effect=error):
                routes, status = collectors.tool_route_status(include_domains=True)
                self.assertEqual(routes, {})
                self.assertFalse(status["ok"])
                self.assertEqual(status["reason"], "tool_routes_unavailable")
                self.assertEqual(collectors.tool_route_status()[1], status)
        with mock.patch.object(collectors.capability_router, "load_routes", return_value={"domains":{"active":{}}}), \
                mock.patch.object(collectors.capability_router, "get_rsi_status", return_value={"ok":True}):
            self.assertEqual(collectors.tool_route_status(include_domains=True), ({"active":{}}, {"ok":True}))

    def test_error_history_stops_at_shanghai_midnight(self):
        last = dt.datetime(2026, 11, 25, 23, 59, 59, tzinfo=bench.SHANGHAI)
        stamp = int(last.timestamp())
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "logs.db"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE proxy_request_logs(created_at,provider_id,data_source,status_code,error_message)")
                db.executemany("INSERT INTO proxy_request_logs VALUES (?,'provider','proxy',?,?)",
                               [(stamp - 5, 200, ""), (stamp, 502, "connect"), (stamp + 1, 401, "expired")])
            day = bench.daily_usage(last, path)
            self.assertEqual((day["requests"], day["errors"], day["hours"][23]), (2, 1, 1))
            self.assertEqual(day["causes"][0]["cause"], "上游连接失败")
            self.assertEqual(bench.daily_usage(last + dt.timedelta(seconds=1), path)["hours"][0], 1)

    def test_redaction_strips_keys_and_tokens(self) -> None:
        # Generate inert strings with the same shapes as the supported input formats.
        api_sample = "sk-test-" + "A" * 24
        bearer_sample = "eyJhbGci" + "B" * 28
        github_sample = "ghp_" + "C" * 24
        note_sample = "sk-" + "D" * 20
        raw = {
            "api_key": api_sample,
            "Authorization": "Bearer " + bearer_sample,
            "base_url": "https://api.example.com/v1",
            "nested": {"token": github_sample, "note": "id: " + note_sample},
        }
        clean = magpie_control.redact_obj(raw)
        dump = json.dumps(clean)
        for value in (api_sample, bearer_sample, github_sample, note_sample):
            self.assertNotIn(value[:10], dump)
        self.assertEqual(clean["base_url"], "https://api.example.com/v1")
        self.assertEqual(clean["api_key"], "***configured***")

    def test_magpie_snapshot_shape_and_no_secret_leak(self) -> None:
        """Magpie 数据面：快照结构完整，且任何 API key 不得进入返回体。"""
        snap = magpie_control.get_full_snapshot()
        self.assertTrue(snap["ok"])
        self.assertEqual(snap.get("engine"), "magpie")
        required = {
            "ok", "db_path", "agent_columns", "app_types", "summary", "providers",
            "proxy_configs", "mcp_servers", "skills", "model_pricing",
            "model_usage_30d", "live_state", "app_settings", "daily_rollups",
        }
        self.assertTrue(required.issubset(snap.keys()), sorted(required - snap.keys()))
        self.assertGreater(snap["summary"]["providers_total"], 0)
        self.assertTrue(snap["app_types"])
        # 密钥不得出现在快照里
        dump = json.dumps(snap["providers"], ensure_ascii=False)
        self.assertNotIn("sk-", dump)
        self.assertNotIn("Bearer ", dump)
        # 逐请求日志走 Magpie 的 usage.jsonl
        logs = magpie_control.get_request_logs(limit=5)
        self.assertTrue(logs["ok"])
        self.assertEqual(logs.get("engine"), "magpie")
        self.assertLessEqual(len(logs["logs"]), 5)
        # 读取路径不应触碰已被移除的 CC Switch 数据库
        self.assertNotIn(".cc-switch", str(snap["db_path"]))

    def test_restart_whitelist_blocks_arbitrary_labels(self) -> None:
        r = mini_probe.restart_launch_agent("com.apple.Finder")
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "label_not_whitelisted")

    def test_log_reader_blocks_path_traversal(self) -> None:
        r = mini_probe.read_log_tail("/etc/passwd")
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "path_outside_allowed_log_dirs")

    def test_project_detail_and_live_overview(self) -> None:
        det = collectors.inspect_project_detail("project-0073-全设备与AI集群总控台")
        self.assertTrue(det["ok"])
        self.assertIn("backend/", det["files"])
        ov = collectors.build_overview_and_alerts()
        self.assertTrue(ov["ok"])
        self.assertIn("topology", ov)
        self.assertTrue(ov["mini"]["online"])
        self.assertGreater(len(ov["book"]["launch_agents"]), 5)

    def test_self_heal_copytruncate_and_whitelist(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            logf = pathlib.Path(td) / "big.log"
            lines = [f"line-{i:04d} payload\n" for i in range(120)]
            logf.write_text("".join(lines), encoding="utf-8")
            ino_before = logf.stat().st_ino
            res = dual_mac_self_heal.copytruncate_log(logf, max_bytes=100, keep_lines=20)
            self.assertIsNotNone(res)
            self.assertEqual(logf.stat().st_ino, ino_before)
            kept = logf.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(kept), 20)
            self.assertEqual(kept[-1], "line-0119 payload")
        ok, reason = dual_mac_self_heal.kickstart_label("com.apple.Finder")
        self.assertFalse(ok)
        self.assertEqual(reason, "not_whitelisted")

    def test_evolution_payload_horizon_parser_and_quick_capture_preview(self) -> None:
        hw = mini_probe.sample_hardware()
        self.assertIsInstance(hw.get("history"), list)
        self.assertGreaterEqual(len(hw["history"]), 1)

        heal = mini_probe.sample_self_heal_status()
        self.assertIn("checks_total", heal)

        ag = collectors.collect_agents_and_evolution()
        self.assertTrue(ag["ok"])
        self.assertIn("codex_evolve", ag)
        self.assertIn("analytics", ag["codex_evolve"])
        self.assertGreaterEqual(len(ag.get("keyword_taxonomy") or {}), 8)
        self.assertIn("horizon", ag)

        parsed = collectors.parse_horizon_markdown(
            "# 每日成长\n\n**1. 前沿视野**\n- **测试方向**：核心启发内容。\n\n**2. 认知盲区 / 反共识**\n反共识要点。\n\n**3. 10 分钟微行动**\n立刻实践一步。\n\n## 今日原始前沿参考\n- foo/bar (1000★, updated 2026-11-24): demo desc [https://github.com/foo/bar]\n"
        )
        self.assertTrue(parsed["ok"])
        self.assertEqual(len(parsed["frontiers"]), 1)
        self.assertEqual(len(parsed["repos"]), 1)

        prev = cockpit_server.run_action("/api/actions/quick-capture", {"text": "明天下午三点开复盘会", "preview": True})
        self.assertTrue(prev["ok"])
        self.assertEqual(prev["routed"], "schedule")

    def test_hermes_diagnosis_parser_and_disconnect_silence(self) -> None:
        import io
        import sys
        import daily_system_optimize

        raw = (
            "Query: 你是双机系统每日巡检自愈诊断助手。\n"
            "- Hermes 定时任务异常：微信群聊日报(error)\n"
            "不要调用任何工具，直接基于上述异常用 80-120 字简洁中文给出最可能根因与下一步安全建议。\n"
            "Initializing agent...\n"
            "微信群聊日报报错大概率因 WeFlow 5031 瞬态 500，建议增加重试并复跑核验。\n"
            "──\n"
            "Session: abc\n"
        )
        parsed = daily_system_optimize._parse_hermes_diagnosis_output(raw)
        self.assertIsNotNone(parsed)
        self.assertIn("WeFlow 5031", parsed)
        self.assertNotIn("Query:", parsed)
        self.assertNotIn("Initializing agent", parsed)

        buf = io.StringIO()
        old_err = sys.stderr
        try:
            sys.stderr = buf
            try:
                raise ConnectionResetError(54, "Connection reset by peer")
            except ConnectionResetError:
                cockpit_server.ThreadingCockpitServer.handle_error(None, None, ("127.0.0.1", 1))
        finally:
            sys.stderr = old_err
        self.assertEqual(buf.getvalue(), "")

    def test_single_flight_cache_gzip_and_backlog_guards(self) -> None:
        import concurrent.futures
        import gzip
        import time

        # 1. TCP listen backlog must be >= 64 to survive burst page loads & SSE
        self.assertGreaterEqual(cockpit_server.ThreadingCockpitServer.request_queue_size, 64)
        self.assertGreaterEqual(mini_probe.ThreadingServer.request_queue_size, 64)

        # 2. Per-key single-flight prevents thundering-herd recomputation under concurrency
        calls = 0
        def slow_fn():
            nonlocal calls
            calls += 1
            time.sleep(0.06)
            return {"v": calls}

        collectors.invalidate_cache("test_sf_")
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
            results = list(ex.map(lambda _: collectors._cached("test_sf_key", 5.0, slow_fn), range(12)))
        self.assertEqual(calls, 1)
        self.assertTrue(all(r == {"v": 1} for r in results))
        collectors.invalidate_cache("test_sf_")

        # 3. Large JSON response pre-encodes a valid gzip payload smaller than raw
        big = {"ok": True, "rows": [{"id": i, "label": f"model-{i}", "score": 95.5} for i in range(200)]}
        raw, gz = cockpit_server._encode_json_pair(big)
        self.assertIsNotNone(gz)
        self.assertLess(len(gz), len(raw) * 0.4)
        self.assertEqual(gzip.decompress(gz), raw)



class MidnightCacheTests(unittest.TestCase):
    def setUp(self):
        from unittest import mock
        from types import SimpleNamespace
        import route_verification
        self.now = dt.datetime(2026, 12, 29, 23, 59, 59, tzinfo=bench.SHANGHAI)
        self.elapsed = 100.0

        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return self.now.astimezone(tz) if tz is not None else self.now.replace(tzinfo=None)

        def patch(target, key, *args, **kwargs):
            p = mock.patch.object(target, key, *args, **kwargs)
            self.addCleanup(p.stop)
            return p.start()

        def snapshot(**kwargs):
            clock = kwargs.get("now") or self.now
            return {"date": clock.date().isoformat(), "models": [], "cohorts": [], "public": {},
                    "edition": "fixture", "usage": {"day": clock.date().isoformat()}}

        patch(cockpit_server, "dt", SimpleNamespace(datetime=Clock, date=dt.date, time=dt.time))
        patch(collectors, "dt", SimpleNamespace(datetime=Clock))
        patch(collectors, "time", SimpleNamespace(monotonic=lambda: self.elapsed))
        patch(collectors, "_CACHE", {})
        patch(collectors, "_REFRESHING", set())
        patch(collectors, "_KEY_LOCKS", {})
        patch(collectors, "fetch_mini_snapshot", return_value={"online": False})
        self.verification = patch(route_verification, "snapshot", side_effect=lambda **kw: {
            "period": kw["period"], "day": (kw.get("now") or self.now).date().isoformat()})
        self.analytics = patch(magpie_control, "get_usage_analytics", side_effect=lambda **kw: {
            "day": self.now.date().isoformat()})
        patch(bench.benchmark_edition, "read", return_value={})
        self.bench = patch(bench, "snapshot", side_effect=snapshot)
        patch(bench, "daily_usage", side_effect=lambda day: {"day": day.date().isoformat()})
        patch(cockpit_server.model_evaluation, "snapshot", return_value={})
        patch(cockpit_server.personal_benchmark_studio, "build_studio_snapshot", return_value={})
        patch(cockpit_server.model_failover, "public_state", return_value={})

    def get(self, path, expected=200):
        h = object.__new__(cockpit_server.CockpitHandler)
        h.path = "/api/" + path
        sent = []
        h._send_bytes = lambda code, kind, raw, *args: sent.append((code, json.loads(raw)))
        h._dispatch_get()
        self.assertEqual([s[0] for s in sent], [expected])
        return sent[0][1]

    def test_midnight_replaces_today_only_even_when_fresh_and_reuses_bounded_slots(self):
        for period in ("today", "24h", "7d", "30d"):
            self.get("magpie/verification?period=" + period)
        self.now += dt.timedelta(seconds=1)
        self.elapsed += 1
        first = self.get("magpie/verification?period=today")
        self.assertEqual(first["day"], "2026-12-30")
        for period in ("today", "24h", "7d", "30d"):
            self.get("magpie/verification?period=" + period)
        self.assertEqual(self.verification.call_count, 5)
        for _ in range(45):
            self.now += dt.timedelta(days=1)
            self.assertEqual(self.get("magpie/verification?period=today")["day"], self.now.date().isoformat())
        self.assertEqual(len([k for k in collectors._KEY_LOCKS if "magpie_verification" in k]), 4)
        self.get("magpie/verification?period=today&period=24h", 400)

    def test_stale_today_is_never_the_first_response_of_a_new_day(self):
        for path in ("magpie/verification?period=today", "magpie/analytics?period=today"):
            self.assertEqual(self.get(path)["day"], "2026-12-29")
        self.now += dt.timedelta(seconds=11)
        self.elapsed += 11
        for path in ("magpie/verification?period=today", "magpie/analytics?period=today"):
            self.assertEqual(self.get(path)["day"], "2026-12-30")

    def test_benchmark_source_response_and_selected_day_roll_together(self):
        selected = "model-benchmarks?day="
        self.assertEqual(self.get("model-benchmarks")["date"], "2026-12-29")
        self.get(selected + "2026-12-30", 400)
        self.get(selected + "2026-12-27")
        self.now += dt.timedelta(seconds=1)
        self.elapsed += 1
        today = self.get("model-benchmarks")
        self.assertEqual(today["date"], "2026-12-30")
        self.assertEqual(today["usage"]["day"], today["date"])
        self.assertEqual(self.get(selected + today["date"]), today)
        for offset in range(1, 32):
            day = (self.now.date() - dt.timedelta(days=offset)).isoformat()
            prior = self.get(selected + day)
            self.assertEqual((prior["date"], prior["usage_date"], prior["usage"]["day"]),
                             (today["date"], day, day))
        self.assertEqual(self.bench.call_count, 2)
        self.assertLessEqual(len([k for k in collectors._KEY_LOCKS if "model_benchmarks" in k]), 3)
        self.get(selected + "2026-12-31", 400)
        self.get(selected + "2026-02-31", 400)

    def test_midnight_rotates_calendar_summaries_but_not_the_live_probe(self):
        keys = ("ccs_today_kpi", "usage", "overview_brief", "monitor",
                "resp:overview", "resp:menubar_summary", "resp:monitor")
        for key in (*keys, "mini_snap"):
            self.assertEqual(collectors._cached(key, 10, lambda: 29), 29)
        self.now += dt.timedelta(seconds=1)
        for key in keys:
            self.assertEqual(collectors._cached(key, 10, lambda: 30), 30, key)
        self.assertEqual(collectors._cached("mini_snap", 10, lambda: 30), 29)

    def test_same_day_publication_invalidates_source_and_encoded_board(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
                bench, "PUBLIC_PROFILES", pathlib.Path(folder) / "archive.json"):
            current = pathlib.Path(folder) / bench.benchmark_edition.NAME
            self.get("model-benchmarks")
            self.get("model-benchmarks")
            self.assertEqual(self.bench.call_count, 1)
            current.touch()
            self.get("model-benchmarks")
            self.assertEqual(self.bench.call_count, 2)

    def test_late_stale_refresh_cannot_republish_the_previous_day(self):
        import threading
        started, release = threading.Event(), threading.Event()

        def delayed():
            started.set()
            release.wait(3)
            return "late"

        key = "inflight_calendar"
        self.assertEqual(collectors._cached(key, 3, lambda: "previous", scope="old"), "previous")
        self.elapsed += 8
        existing = set(threading.enumerate())
        self.assertEqual(collectors._cached(key, 3, delayed, scope="old"), "previous")
        try:
            self.assertTrue(started.wait(2))
            self.assertEqual(collectors._cached(key, 3, lambda: "current", scope="new"), "current")
        finally:
            release.set()
            for thread in set(threading.enumerate()) - existing:
                if thread.daemon and "_bg_refresh" in thread.name:
                    thread.join(2)
        self.assertNotIn(key, collectors._REFRESHING)
        self.assertEqual(collectors._cached(key, 3, lambda: "needless refresh", scope="new"), "current")


if __name__ == "__main__":
    unittest.main()
