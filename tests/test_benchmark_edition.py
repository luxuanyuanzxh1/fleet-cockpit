"""Online feeds change shape. Verify source contracts without making any network requests."""
import copy
import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "scripts")]
import refresh_public_benchmarks as refresh
import refresh_work_benchmarks as work_refresh
import benchmark_edition as edition
import model_benchmarks as inventory
import agent_clash
import personal_benchmark_studio as studio


class FreshScores(unittest.TestCase):
    def test_release_catalog_uses_real_leaderboard_rows_when_the_releases_field_is_gone(self):
        entry = {"id": "setting", "name": "Test (High)", "release": {"name": "Test", "slug": "test"}}
        payload = json.dumps({"initialModels": [entry, entry]}, separators=(",", ":"))
        self.assertEqual(refresh.catalogue(payload), [entry["release"]])
        with self.assertRaises(ValueError):
            refresh.catalogue('{"initialModels":[]}')
        with self.assertRaises(ValueError):
            refresh.catalogue('{"initialModels":[{"release":{"name":"test","slug":"../data"}}]}')

    def test_units_survive_the_two_distinct_encodings(self):
        entry = {"id": "one", "release": {"slug": "a", "name": "A"}, "name": "A (Persistent)",
                 "suffix": "Persistent", "frontierphysics": 0, "atlasFinance": 0.125, "tinkerbench": 0.163,
                 "deeprsiElo": 1600, "calendarbench": 0.5, "inboxbench": 0.25}
        expected = {"frontierphysics": 0, "atlas-finance-aa": 12.5, "tinkerbench-aa": 16.3, "deeprsi": 1600,
                    "aa-calendarbench": 50, "aa-inboxbench": 25}
        detail = refresh.profile(entry, "a", True)
        self.assertEqual(detail["effort"], "persistent")
        self.assertEqual(detail["scores"], expected)
        entry["scores"] = {"frontierphysics": 0, "atlas-finance-aa": 0.125, "tinkerbench-aa": 16.3,
                           "deeprsi": 1600, "aa-calendarbench": 0.5, "aa-inboxbench": 0.25}
        self.assertEqual(refresh.profile(entry, "a", False)["scores"], expected)
        with self.assertRaises(ValueError):
            refresh.profile({**entry, "inboxbench": 2}, "a", True)

    def test_route_totals_use_terminal_evidence_and_local_time_not_log_lines(self):
        from unittest.mock import patch
        import datetime as dt
        import gzip
        with tempfile.TemporaryDirectory() as tmp, patch.object(inventory,"MAGPIE_USAGE",pathlib.Path(tmp)/"usage.jsonl"):
            src = inventory.MAGPIE_USAGE
            old = src.parent/"usage-archive"
            old.mkdir()
            def event(stamp, status=200, **props):
                return json.dumps({"t":stamp,"agent":"app","status":status,"model":"alpha",**props})+"\n"
            with gzip.open(old/"usage-000001.jsonl.gz","wt") as f:
                f.write(event("2026-12-28T16:00:00.00001Z",429))
                f.write(event("2026-12-29T08:02:03+08:00",503,route_id=7,handed_on=True))
            src.write_text(event("2026-12-29T08:02:04+08:00",200,route_id=7)
                           +event("2026-12-29T08:03:12+08:00",200,err="disconnected")
                           +event("2026-12-29T08:03:14+08:00",500,source="probe")
                           +event("2026-12-29T08:09:14+08:00",None)
                           +event("2026-12-29T10:06:16+08:00",500,handed_on=True)
                           +event("2026-12-30T00:00:00+08:00",500))
            t=dt.datetime(2026,12,29,23,59,59,tzinfo=inventory.SHANGHAI)
            stats=inventory.daily_usage(t)
            self.assertTrue(stats["available"])
            self.assertEqual((stats["requests"],stats["errors"],stats["unconfirmed"]),(3,2,2))
            self.assertEqual((stats["hours"][0],stats["hours"][8]),(1,1))
            self.assertEqual(sum(stats["hours"]),stats["errors"])
            self.assertEqual(sum(row['count'] for row in stats["causes"]),2)
            self.assertNotIn('disconnected',json.dumps(stats))
            self.assertFalse(inventory.daily_usage(t-dt.timedelta(days=50))['available'])

    def test_no_unrelated_or_lower_tier_peers_even_with_thin_coverage(self):
        def model(group, score):
            return {"provider_group":group, "dimensions":{"ops":{"display_score":score}}}
        candidates=[model("A",96),model("A",95),model("B",83)]
        self.assertIsNone(studio.same_tier_peer(candidates,"ops"))
        candidates.append(model("C",84))
        self.assertEqual(studio.same_tier_peer(candidates,"ops"),candidates[-1])
        self.assertIsNone(studio.same_tier_peer([],"ops"))

    def test_reference_refresh_never_reaches_the_transfer_policy(self):
        from unittest import mock
        import codex_continuity as policy
        with mock.patch.object(edition, "read", side_effect=AssertionError("loaded rolling data")):
            base, view = policy.policy_evidence()
            self.assertEqual(base["public"], inventory.read_document(inventory.PUBLIC_PROFILES))
            self.assertNotIn("agents", base)
            self.assertEqual({m["id"] for m in view["dimensions"]}, {"automation","quant","ops","knowledge","video","ppt","coding"})
            self.assertEqual({m["metric"]:m["weight"] for m in next(d for d in view["dimensions"]
                                    if d["id"]=="automation")["components"]},
                             {"automationbench-aa":55,"aa-briefcase":35,"gdp-pdf":10})

    def test_new_edition_integrity_and_atomic_replacement(self):
        source = edition.read(ROOT / 'config')
        self.assertTrue(source)
        self.assertEqual(source["public"]["revision"], source["work"]["finance_profile_revision"])
        self.assertEqual(source["public"]["observed_at"], source["work"]["observed_at"])
        self.assertEqual(work_refresh.SOURCES["ppa"], "https://pptarena.com/")
        for attr in ("public", "agents", "work"):
            copy_edition = copy.deepcopy(source)
            copy_edition[attr]["observed_at"] = "1901-01-01"
            with self.assertRaises(ValueError):
                edition.validate(copy_edition)
        with tempfile.TemporaryDirectory() as directory:
            folder = pathlib.Path(directory)
            edition.publish(folder, source)
            self.assertEqual(edition.read(folder), source)
            damaged = copy.deepcopy(source)
            damaged["work"]["finance_profile_revision"] = "broken"
            with self.assertRaises(ValueError):
                edition.publish(folder, damaged)
            self.assertEqual(edition.read(folder), source)

    def test_current_exercises_and_all_releases_are_traceable(self):
        now = inventory.snapshot()
        public = now['public']
        self.assertEqual(public["revision"], now["work"]["profile_revision"])
        self.assertTrue(public['index_version'])
        self.assertTrue(public['source_sha256'])
        self.assertTrue({"aa-calendarbench", "aa-inboxbench", "atlas-finance-aa", "deeprsi",
                         "frontierphysics", "tinkerbench-aa"} <= set().union(*(p["scores"] for p in public["profiles"])))
        for p in public['profiles']:
            self.assertTrue(p["id"] and p["release"] and p["effort"])
        self.assertEqual(len(set(p["id"] for p in public["profiles"])),len(public["profiles"]))
        self.assertGreaterEqual(len({p["release"] for p in public["profiles"] if p["listed"]}), 180)
        self.assertTrue(any(p["listed"] and "intelligence-index" in p["scores"] for p in public["profiles"]))

    def test_official_agent_export_checks_ties_subsets_and_exact_case_totals(self):
        data = edition.read(ROOT / 'config')['agents']
        self.assertGreaterEqual(len(data["products"]),11)
        for p in data["products"]:
            self.assertEqual(sum(p["facets"][:5]), p["capabilities"])
            self.assertEqual(p["facets"][5], p["allowance"])
        scores = agent_clash.rank(data["products"], data["default_weight"])
        self.assertEqual([(p["score"], p["rank"]) for p in data["products"]], scores)
        for weight in (0, 30, 62, 100):
            self.assertEqual(max(score for score, _ in agent_clash.rank(data["products"], weight)), 100)
        for suite, size in (("verified",500),("multilingual",300)):
            table = data["suites"][suite]
            self.assertEqual(len(set(table["cases"])), size)
            for run in table["runs"]:
                self.assertEqual(len(run["results"]), size)
                self.assertLessEqual(abs(run["score"] - run["results"].count("1") * 100 / size), 0.050001)
        bad = copy.deepcopy(data)
        bad["suites"]["verified"]["runs"][0]["results"] = "1"
        with self.assertRaises(ValueError):
            agent_clash.validate(bad)

    def test_cannot_borrow_evidence_from_other_efforts_or_judges(self):
        inputs = [{"id":"gpt-6.2-sol","scopes":["configured"]}]
        row = {"id":"first","model":"gpt-6.2-sol","name":"GPT-6.2 Sol","release":"gpt-6-2-sol","effort":"high",
               "scores":{"intelligence-index":60},"setting":"High"}
        other = {"id":"other","effort":"max","name":"GPT-6.2 Sol","release":"gpt-6-2-sol","raw":100,
                 "version_status":"as_published","judge":"another"}
        evidence = {"evidence":{key:[other] for key in ["aa-finance-index","pptarena-full","starzero-video"]}}
        test = studio.build_studio_snapshot(inputs, {"profiles":[row]},evidence,db_path=ROOT / 'not-created')
        model = next(i for i in test["models"] if i["id"]=="gpt-6.2-sol")
        for dim in ("quant","video","ppt"):
            self.assertEqual(model["dimensions"][dim]["coverage"],0)

class ScheduledRefresh(unittest.TestCase):
    def test_news_alone_cannot_mark_a_failed_publication_as_success(self):
        from unittest import mock
        import benchmark_auto_updater as schedule
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(schedule, "STATE_DIR", pathlib.Path(temp)), \
                mock.patch.object(schedule, "WATCH_FILE", pathlib.Path(temp, "queue.json")), \
                mock.patch.object(schedule, "scan_news_and_update", return_value={"ok": True}), \
                mock.patch.object(schedule.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=1, stdout="error=Timeout", stderr="")
            result = schedule.run_full_benchmark_refresh()
            self.assertFalse(result["ok"])
            self.assertEqual(run.call_count, 1)
            self.assertNotIn("last_full_refresh_at", schedule._load_watch())
            run.return_value = mock.Mock(returncode=0, stdout='{"ok":true,"revision":"unknown"}', stderr="")
            self.assertFalse(schedule.run_full_benchmark_refresh()["ok"])
            live = edition.read(ROOT / 'config')
            run.return_value = mock.Mock(returncode=0, stdout=json.dumps({"ok":True, "revision":live["revision"]}), stderr="")
            result = schedule.run_full_benchmark_refresh()
            self.assertTrue(result["ok"])
            self.assertEqual(result["revision"], live["revision"])
            self.assertEqual(schedule._load_watch()["last_full_refresh_at"], result["refreshed_at"])

    def test_saturation_uses_distinct_listed_releases_including_zero(self):
        from unittest import mock
        import benchmark_auto_updater as schedule
        rows = [{"release":str(n), "listed":True, "scores":{"one":n*10}} for n in range(10)]
        entries = rows + [rows[-1]] * 12 + [{"release":"archived", "listed":False, "scores":{"one":100}}]
        public = {"profiles":entries, "metrics":[{"id":"one", "unit":"%"}]}
        with mock.patch.object(schedule, "_public_snapshot", return_value=public):
            report = schedule.analyze_benchmark_saturation()
            self.assertEqual(report["saturated"], [])
            self.assertEqual(report["approaching"][0]["models_evaluated"], 10)
            self.assertEqual(report["approaching"][0]["top5_avg"], 70.0)

    def test_daily_exit_follows_both_inputs(self):
        from unittest import mock
        import daily_benchmark_and_upstream_refresh as daily
        with mock.patch.object(daily.benchmark_auto_updater, "run_full_benchmark_refresh") as refresh, \
                mock.patch.object(daily.upstream_repo_watcher, "check_upstream_updates") as watch, \
                mock.patch("builtins.print"):
            for a,b in ((True,False),(False,True),(False,False),(True,True)):
                refresh.return_value,watch.return_value = {"ok":a},{"ok":b}
                self.assertEqual(daily.main(), 0 if a and b else 1)
