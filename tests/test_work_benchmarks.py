"""Validate work scoring against the repository's published benchmark evidence."""
import json
import pathlib
import sys
import unittest
from collections import Counter

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "scripts")]
import model_benchmarks as inventory
import work_benchmarks as work
import refresh_work_benchmarks as refresh


class WorkBenchmarks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Keep exact historical numbers and dates testable as the live sources advance.
        cls.snapshot = inventory.snapshot(edition={"public": inventory.read_document(inventory.PUBLIC_PROFILES),
                                                   "work": work.read_archive()})
        cls.report = cls.snapshot["work"]
        cls.rows = cls.report["rows"]

    def rows_for(self, model, effort=None):
        return [r for r in self.rows if r["model"] == model and (effort is None or r["effort"] == effort)]

    def component(self, row, dimension, metric):
        return next(p for p in row["scores"][dimension]["components"] if p["metric"] == metric)

    def test_snapshot_covers_entire_configured_inventory_and_has_one_default_per_model(self):
        configured = {m["id"] for m in self.snapshot["models"] if "configured" in m["scopes"]}
        self.assertTrue(configured)
        self.assertEqual({r["model"] for r in self.rows if "configured" in r["scopes"]}, configured)
        self.assertEqual(Counter(r["model"] for r in self.rows if r["is_reference"]),
                         Counter(set(r["model"] for r in self.rows)))
        self.assertEqual(len(self.rows), len({r["id"] for r in self.rows}))
        model_ids = {m["id"] for m in self.snapshot["models"]}
        self.assertLessEqual({r["model"] for r in self.rows}, model_ids)
        self.assertEqual(self.report["model_aliases"]["deepseek-v4-pro-0813"], "deepseek-v4-pro")
        self.assertEqual([d["id"] for d in self.report["dimensions"]],
                         ["quant", "coding", "ops", "automation", "knowledge", "ppt", "video"])
        flashx, = self.rows_for("glm-5.3-flashx")
        self.assertEqual(flashx["effort"], "unspecified")
        self.assertTrue(all(v["score"] is None and v["coverage"] == 0 for v in flashx["scores"].values()))
        self.assertTrue(all(
            (d["score"] is not None) == (d["coverage"] == 100)
            for r in self.rows for d in r["scores"].values()
        ))
        self.assertNotIn("work", inventory.snapshot(include_public=False))
        json.dumps(self.report, allow_nan=False)

    def test_known_efforts_have_their_own_published_evidence(self):
        xhigh, = self.rows_for("gpt-6.2-astra", "xhigh")
        high, = self.rows_for("gpt-6.2-astra", "high")
        max_row, = self.rows_for("gpt-6.2-astra", "max")
        self.assertTrue(xhigh["is_reference"])
        self.assertEqual(xhigh["scores"]["ppt"]["score"], 69.2)
        self.assertIsNone(xhigh["scores"]["video"]["score"])
        self.assertEqual(high["scores"]["video"]["score"], 79.8)
        self.assertIsNone(high["scores"]["ppt"]["score"])
        finance = self.component(max_row, "quant", "aa-finance-index")
        self.assertAlmostEqual(finance["raw"], 60.9040689518801)
        self.assertEqual(finance["harness"], "Artificial Analysis evaluation")
        evidence_date = work.read_archive()["observed_at"]
        self.assertRegex(evidence_date, r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual(finance["observed_at"], evidence_date)
        self.assertEqual(finance["raw"], finance["index_cross_check"])
        self.assertEqual(xhigh["scores"]["quant"]["coverage"], 100)
        self.assertEqual(self.component(xhigh, "quant", "aa-finance-index")["raw"], 60.2010181364069)
        self.assertNotEqual(self.component(high, "quant", "aa-finance-index")["raw"], finance["raw"])

    def test_glm_54_publication_is_vendor_evidence_with_empty_work_scores(self):
        model = next(m for m in self.snapshot["models"] if m["id"] == "glm-5.4")
        self.assertIn("mainstream", model["scopes"])
        self.assertNotIn("configured", model["scopes"])
        recorded = self.snapshot["public"]
        settings = {p["effort"]: p for p in recorded["profiles"] if p["model"] == "glm-5.4"}
        self.assertEqual(set(settings), {"high", "low", "max"})
        for row in self.rows_for("glm-5.4"):
            source = settings[row["effort"]]
            component = self.component(row, "coding", "frontiercode-2-0")
            self.assertEqual(component["source_profile"], source["id"])
            self.assertEqual(component["raw"], source["scores"]["frontiercode-2-0"])
        # Exercise the vendor-only state separately from a release that now has AA results.
        public = {**recorded, "profiles": [p for p in recorded["profiles"] if p["model"] != "glm-5.4"]}
        self.assertFalse(any(p["model"] == "glm-5.4" for p in public["profiles"]))
        vendor = [(group, row) for group in self.snapshot["cohorts"] for row in group["rows"] if row["model"] == "glm-5.4"]
        self.assertEqual(len(vendor), 8)
        self.assertTrue(all(group["evidence_kind"] == "vendor_reported" and not group["rankable"] for group, _ in vendor))
        ablation = {row["benchmark"].split(" · ")[0]: row["score"] for _, row in vendor if row["source"].startswith("https://z.ai/")}
        self.assertEqual(ablation, {"AIME25": 30.42, "GPQA-Diamond": 56.26, "AA-LCR": 47.67,
                                    "MMLU-Pro": 75.05, "IFBench": 53.47})
        self.assertTrue(all("30B" in row["harness"] and "Thinking enabled" in row["effort"]
                            for _, row in vendor if row["source"].startswith("https://z.ai/")))
        vs_glm = next(row for _, row in vendor if row["benchmark"] == "GLM-5.4 Win Rate vs GLM-5.3")
        self.assertEqual(vs_glm["score"], 51.1)
        self.assertIn("Tie 25.7% · Lose 23.1%", vs_glm["harness"])
        vendor_only = work.snapshot(self.snapshot["models"], public, work.read_archive())
        row, = [r for r in vendor_only["rows"] if r["model"] == "glm-5.4"]
        self.assertTrue(row["is_reference"])
        self.assertTrue(all(v["score"] is None and v["coverage"] == 0 and v["raw_coverage"] == 0
                            for v in row["scores"].values()))

    def test_glm_53_standard_work_profiles_use_exact_aa_settings(self):
        rows = {row["effort"]: row for row in self.rows_for("glm-5.3")}
        self.assertEqual(set(rows), {"max", "low"})
        self.assertTrue(rows["max"]["is_reference"])
        self.assertEqual(rows["max"]["scores"]["quant"]["score"], 43.21)
        self.assertEqual(rows["low"]["scores"]["quant"]["coverage"], 75)
        self.assertIsNone(rows["low"]["scores"]["quant"]["score"])
        audit = work.read_archive()["finance_detail_audit"]["glm-5.3"]
        settings = {part["effort"]: part for part in audit["settings"]}
        for effort, raw, slug in (("max", 42.1341201326862, "glm-5-3"), ("low", 31.1892724362964, "glm-5-3-low")):
            with self.subTest(effort=effort):
                finance = self.component(rows[effort], "quant", "aa-finance-index")
                self.assertEqual((finance["raw"], finance["setting_slug"]), (raw, slug))
                self.assertEqual(finance["source"], audit["source"])
                self.assertEqual(finance["source_profile"], settings[effort]["id"])
                coding = self.component(rows[effort], "coding", "frontiercode-2-0")
                self.assertEqual(coding["source_profile"], settings[effort]["id"])
                self.assertEqual(coding["source_detail"], audit["source"])

    def test_finance_detail_coverage_and_sol_high(self):
        data = work.read_archive()
        audit = data["finance_detail_audit"]
        configured = {m["id"] for m in self.snapshot["models"] if "configured" in m["scopes"]}
        self.assertEqual(set(audit), configured)
        self.assertEqual((data["finance_profile_revision"], self.snapshot["public"]["revision"]),
                         ("a7d9cd490d4ed771", "ad1de29f6ff8dd6e"))
        latest = inventory.snapshot()
        refreshed = work.read_evidence()
        self.assertEqual(refreshed["finance_profile_revision"], latest["public"]["revision"])
        self.assertEqual(set(refreshed["finance_detail_audit"]), configured)
        self.assertEqual(latest["work"]["profile_revision"], latest["public"]["revision"])
        self.assertEqual(audit["glm-5.3-flashx"]["http_status"], 404)
        self.assertEqual(audit["gemini-3-flash"]["reported_release"], "gemini-3-flash-preview")
        self.assertTrue(all(p["status"] == "missing" for p in audit["gpt-5.6-sol"]["settings"]))
        self.assertEqual({p["effort"] for p in audit["gpt-5.6-luna"]["settings"] if p["status"] == "published"}, {"max"})
        high, = self.rows_for("gpt-6.2-sol", "high")
        finance = self.component(high, "quant", "aa-finance-index")
        self.assertEqual(finance["raw"], 54.8045133818589)
        self.assertEqual(finance["setting_slug"], "gpt-6-2-sol-high")
        self.assertEqual(finance["source_profile"], "cd85e412-c43f-4535-bf8e-5ba113d97ca3")
        self.assertEqual(finance["source"], "https://artificialanalysis.ai/models/gpt-6-2-sol")
        self.assertIsNone(finance["index_cross_check"])
        self.assertEqual(self.component(high, "quant", "aa-analyst-agent")["raw"], 52.5)
        self.assertEqual(high["scores"]["quant"]["coverage"], 100)
        self.assertEqual(high["scores"]["quant"]["score"], 78.09)

    def test_finance_rejects_null_zero_and_swapped_settings(self):
        evidence = work.read_archive()
        rows = {r["setting_slug"]: r for r in evidence["evidence"]["aa-finance-index"]}
        high, max_row = rows["gpt-6-2-sol-high"], rows["gpt-6-2-sol"]
        public = {**self.snapshot["public"], "profiles": [
            p for p in self.snapshot["public"]["profiles"] if p["model"] == "gpt-6.2-sol"
        ]}
        variants = (
            {"raw": None}, {"raw": 0}, {"effort": "max", "setting": "Max"},
            {"setting_slug": max_row["setting_slug"]},
            {"id": max_row["id"], "effort": "max", "setting": "Max", "label": max_row["label"]},
        )
        for change in variants:
            with self.subTest(change=change):
                slim = {**evidence, "evidence": {"aa-finance-index": [{**high, **change}]}}
                candidates = work.snapshot([], public, slim)["rows"]
                self.assertTrue(all(self.component(r, "quant", "aa-finance-index")["raw"] is None for r in candidates))

        def detail_html(row, value):
            obj = {"id": row["id"], "name": row["label"], "slug": row["setting_slug"],
                   "release": {"slug": row["release"], "name": row["name"]},
                   "suffix": row["setting"], "effort": {"slug": row["effort"]},
                   "capabilities": {"financeAndAccounting": value}}
            packet = json.dumps([1, '"initialModels":' + json.dumps([obj])])
            return f'<link rel="canonical" href="{row["source"]}"><script>self.__next_f.push({packet})</script>'

        for value, status in ((None, "missing"), (0, "zero")):
            with self.subTest(value=value):
                only = {**public, "profiles": [p for p in public["profiles"] if p["id"] == high["id"]]}
                actual, audit = refresh.finance_details([], {"gpt-6.2-sol": (high["release"], (200, detail_html(high, value)))}, only)
                self.assertEqual(actual, [])
                self.assertEqual(audit["gpt-6.2-sol"]["settings"][0]["status"], status)

        only = {**public, "profiles": [p for p in public["profiles"] if p["id"] == max_row["id"]]}
        with self.assertRaisesRegex(ValueError, "index and detail disagree"):
            refresh.finance_details([max_row], {
                "gpt-6.2-sol": (max_row["release"], (200, detail_html(max_row, high["raw"])))
            }, only)

    def test_starzero_model_release_dates_and_board_dates_are_separate(self):
        sol, = self.rows_for("gpt-6.2-sol", "high")
        star = self.component(sol, "video", "starzero-video")
        self.assertEqual((star["released_at"], star["board_added_at"], star["source_updated_at"]),
                         ("2026-11-17", "2026-11-21", "2026-11-21"))
        self.assertTrue(star["release_date_match"])
        astra = next(r for r in self.rows_for("gpt-6-astra", "high") if r["version_status"] == "release_date_mismatch")
        star = self.component(astra, "video", "starzero-video")
        self.assertEqual((star["released_at"], star["comparison_release_dates"]), ("2026-09-04", ["2026-09-03"]))
        self.assertIsNone(astra["scores"]["video"]["score"])
        self.assertEqual(star["raw"], 74.3)
        deepseek, = self.rows_for("deepseek-v4.1-flash", "high")
        star = self.component(deepseek, "video", "starzero-video")
        self.assertEqual((star["released_at"], star["comparison_release_dates"], star["comparison_release"]),
                         ("2026-09-10", ["2026-10-17"], "deepseek-v4-1-flash-1017"))
        self.assertIsNone(deepseek["scores"]["video"]["score"])

    def test_keeps_full_ppt_judge_and_starzero_each_effort_confidence_interval(self):
        neon, = self.rows_for("gemini-4-neon", "xhigh")
        ppt = self.component(neon, "ppt", "pptarena-full")
        self.assertEqual((ppt["raw"], ppt["instruction"], ppt["visual"], ppt["cases"]), (72.5, 79.0, 66.0, 100))
        self.assertEqual((ppt["judge"], ppt["harness"]), ("GPT-6.2 Sol", "Antigravity"))
        baidu, = self.rows_for("baidu-dumate")
        ppt = self.component(baidu, "ppt", "pptarena-full")
        self.assertEqual((ppt["raw"], ppt["judge"], ppt["percentile"]), (58.1, "Kimi K2.6", None))
        self.assertIsNone(baidu["scores"]["ppt"]["score"])
        self.assertEqual(baidu["scores"]["ppt"]["raw_coverage"], 100)
        self.assertEqual(baidu["scores"]["ppt"]["coverage"], 0)
        self.assertFalse(ppt["in_reference"])
        star = self.component(neon, "video", "starzero-video")
        self.assertEqual((star["raw"], star["ci_half_width"], star["ci_level"], star["runs"]), (92.6, 2.1, 95, 5))
        self.assertEqual(star["source_updated_at"], "2026-11-21")
        high, = self.rows_for("gemini-4-neon", "high")
        star_high = self.component(high, "video", "starzero-video")
        self.assertEqual((star_high["raw"], star_high["ci_half_width"], star_high["runs"]), (91.6, 1.1, None))
        fixed, = self.rows_for("minicpm-v-4-7-35b", "off")
        self.assertEqual(fixed["scores"]["video"]["score"], 40.6)

    def test_undisclosed_settings_and_revisions_stay_separate(self):
        kimi = self.rows_for("kimi-k2.7-code", "unspecified")
        self.assertEqual(len(kimi), 2)
        self.assertEqual([r["scores"]["ppt"]["score"] for r in kimi], [None, 46.8])
        self.assertEqual(kimi[1]["scores"]["coding"]["coverage"], 0)
        deepseek, = self.rows_for("deepseek-v4-pro", "unspecified")
        ppt = self.component(deepseek, "ppt", "pptarena-full")
        self.assertEqual((ppt["raw"], ppt["percentile"], deepseek["version_status"]), (46.4, None, "undisclosed"))
        self.assertIsNone(deepseek["scores"]["ppt"]["score"])
        qwen_video, = self.rows_for("qwen3.8-max", "high")
        self.assertEqual(self.component(qwen_video, "video", "starzero-video")["raw"], 74.6)
        self.assertIsNone(qwen_video["scores"]["video"]["score"])
        qwen, = self.rows_for("qwen3.8-max", "xhigh")
        self.assertEqual(qwen["model_version"], "Qwen3.8 Max (0902)")
        self.assertIsNone(qwen["scores"]["video"]["score"])
        claude = self.rows_for("claude-opus-5-5", "max")
        self.assertEqual({r["qualified"]: r["scores"]["ppt"]["score"] for r in claude}, {False: 71.4, True: None})
        available, = self.rows_for("qwen4-max", "xhigh")
        published = self.component(available, "quant", "aa-analyst-agent")
        self.assertEqual(published["raw"], 46.25)
        self.assertTrue(published["source_profile"])
        recorded = self.snapshot["public"]
        without = [{**p, "scores": {k: v for k, v in p["scores"].items() if k != "aa-analyst-agent"}}
                   if p["id"] == published["source_profile"] else p for p in recorded["profiles"]]
        partial = work.snapshot(self.snapshot["models"], {**recorded, "profiles": without}, work.read_archive())
        qwen4, = [r for r in partial["rows"] if r["model"] == "qwen4-max" and r["effort"] == "xhigh"]
        self.assertIsNone(self.component(qwen4, "quant", "aa-analyst-agent")["raw"])
        self.assertIsNone(qwen4["scores"]["quant"]["score"])

    def test_small_references_keep_single_public_direct_score_visible(self):
        data = work.read_archive()
        ppt = next(r for r in data["evidence"]["pptarena-full"] if r["name"] == "Gemini 4 Neon")
        finance = next(r for r in data["evidence"]["aa-finance-index"] if r["name"] == "Gemini 4 Neon" and r["effort"] == "xhigh")
        slim = {**data, "evidence": {"pptarena-full": [ppt], "aa-finance-index": [finance]}}
        public = {"profiles": [p for p in self.snapshot["public"]["profiles"] if p["id"] == finance["id"]]}
        row = next(r for r in work.snapshot([], public, slim)["rows"] if r["is_reference"])
        self.assertEqual(row["scores"]["ppt"]["score"], 72.5)
        self.assertIsNone(self.component(row, "ppt", "pptarena-full")["percentile"])
        self.assertIsNone(row["scores"]["quant"]["score"])
        self.assertEqual(row["scores"]["quant"]["coverage"], 0)
        self.assertEqual(row["scores"]["quant"]["raw_coverage"], 75)

        standard = data["metrics"]["pptarena-full"]
        alternate_judge = next(r["judge"] for r in data["evidence"]["pptarena-full"] if r["name"] == "Baidu DuMate")
        slim["metrics"] = {**slim["metrics"], "pptarena-full": {**standard, "reference_judge": alternate_judge}}
        row = next(r for r in work.snapshot([], public, slim)["rows"] if r["is_reference"])
        self.assertEqual(self.component(row, "ppt", "pptarena-full")["raw"], 72.5)
        self.assertIsNone(row["scores"]["ppt"]["score"])
        self.assertEqual(row["scores"]["ppt"]["coverage"], 0)

    def test_percentile_uses_one_reference_per_model_and_missing_weight_stays_missing(self):
        quant = next(d for d in self.report["dimensions"] if d["id"] == "quant")
        finance = quant["components"][0]
        ref = [(r["model"], self.component(r, "quant", finance["metric"])) for r in self.rows]
        ref = [(model, c["raw"]) for model, c in ref if c["in_reference"]]
        self.assertEqual(len(ref), finance["reference_n"])
        self.assertEqual(len(ref), len(dict(ref)))
        neon, = self.rows_for("gemini-4-neon", "xhigh")
        score = neon["scores"]["quant"]
        raw = score["components"][0]["raw"]
        expected = 100 * sum((v < raw) + 0.5 * (v == raw) for _, v in ref) / len(ref)
        self.assertEqual(score["components"][0]["percentile"], round(expected, 2))
        self.assertIsNone(score["score"])
        self.assertEqual(score["known_lower_bound"], round(expected * 0.75, 2))
        self.assertEqual(score["coverage"], 75)
        self.assertEqual(neon["scores"]["coding"]["coverage"], 100)
        self.assertEqual(neon["scores"]["coding"]["score"], neon["scores"]["coding"]["known_lower_bound"])
        self.assertEqual(work.percentile(2, [0, 1, 2, 2, 3]), 60)
        self.assertIsNone(work.percentile(100, [100]))
        self.assertEqual(work.percentile(5, [5, 5, 5, 5, 5]), 50)


if __name__ == "__main__":
    unittest.main()
