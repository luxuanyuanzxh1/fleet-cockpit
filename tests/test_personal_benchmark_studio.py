"""Regression tests for Personal Multi-Benchmark Studio & Visual Failover Ladders."""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from contextlib import closing
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import dual_mac_self_heal
import model_benchmarks
import model_evaluation
import model_failover
import personal_benchmark_studio


class PersonalBenchmarkStudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Run against public rankings and a disposable catalog, including on a fresh clone.
        edition = json.loads((ROOT / "tests/fixtures/public-comparison.json").read_text(encoding="utf-8"))
        model_benchmarks.benchmark_edition.validate(edition)
        model = next(p["model"] for p in edition["public"]["profiles"] if p.get("listed"))
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            db_path = folder / "catalog.sqlite"
            with closing(sqlite3.connect(db_path)) as db:
                db.execute("CREATE TABLE providers (app_type TEXT, id TEXT, settings_config TEXT, meta TEXT)")
                db.execute("CREATE TABLE model_pricing (model_id TEXT)")
                db.execute("CREATE TABLE proxy_request_logs (app_type TEXT, model TEXT, request_model TEXT)")
                db.execute(
                    "INSERT INTO providers VALUES (?, ?, ?, ?)",
                    ("fixture", "fixture", json.dumps({"models": [model]}), "{}"),
                )
                db.commit()
            cls.payload = model_benchmarks.snapshot(db_path=db_path, routing=folder, edition=edition)
            cls.studio = personal_benchmark_studio.build_studio_snapshot(
                cls.payload["models"], cls.payload["public"], evidence=edition["work"], db_path=db_path
            )

    def test_dimensions_and_presets_sum_to_100(self) -> None:
        dims = self.studio["dimensions"]
        self.assertEqual(len(dims), 7)
        self.assertEqual(sum(d["daily_weight"] for d in dims), 100)
        for d in dims:
            self.assertEqual(sum(c["weight"] for c in d["components"]), 100)
        for preset in self.studio["presets"]:
            self.assertEqual(sum(preset["weights"].values()), 100)

    def test_curated_roster_zero_noise_and_workbuddy_included(self) -> None:
        models = self.studio["models"]
        by_id = {m["id"]: m for m in models}

        # All 5 WorkBuddy native models must be usable and flagged is_workbuddy
        for wb_id in personal_benchmark_studio.WORKBUDDY_MODELS:
            self.assertIn(wb_id, by_id)
            self.assertEqual(by_id[wb_id]["group"], "usable")
            self.assertTrue(by_id[wb_id]["is_workbuddy"])

        # Free HY4 must have $0 pricing and a genuine non-null personal_score
        hy4 = by_id["tencent-hy4"]
        self.assertTrue(hy4["free"])
        self.assertEqual(hy4["pricing"]["blended"], 0.0)
        self.assertIsNotNone(hy4["personal_score"])

        # All 7 curated landmarks must be present as landmarks
        excluded = {m["id"].lower() for m in self.payload["models"] if "configured" in m["scopes"]}
        excluded.update(personal_benchmark_studio.WORKBUDDY_MODELS)
        landmark_ids = set()
        for family in ("claude-", "gpt-", "gemini-", "kimi-", "minimax-", "qwen", "glm-"):
            candidates = [(-p["scores"]["intelligence-index"], p["model"]) for p in self.payload["public"]["profiles"]
                          if p.get("listed") and p["release"].startswith(family) and "intelligence-index" in p["scores"]
                          and p["model"] not in excluded]
            self.assertTrue(candidates, family)
            landmark_ids.add(min(candidates)[1])
        actual_landmarks = {m["id"] for m in models if m["group"] == "landmark"}
        self.assertEqual(actual_landmarks, landmark_ids)
        self.assertEqual(self.studio["summary"]["landmark_count"], 7)

        # 403-restricted Gemini models must be isolated into restricted, never usable
        for bad_id in ("gemini-3-flash", "gemini-3.5-flash-lite", "gemini-3.8-flash"):
            if bad_id in by_id:
                self.assertEqual(by_id[bad_id]["group"], "restricted")

        # Roster must stay strictly bounded (no 200+ public catalog noise)
        self.assertLessEqual(len(models), 45)

    def test_strict_no_fake_scores_and_direct_published_semantics(self) -> None:
        for m in self.studio["models"]:
            for dim in self.studio["dimensions"]:
                ds = m["dimensions"][dim["id"]]
                cov = ds["coverage"]
                if cov < 60:
                    self.assertIsNone(ds["score"])
                    self.assertIsNone(ds["partial_score"])
                    self.assertIsNone(ds["display_score"])
                elif cov < 100:
                    self.assertIsNone(ds["score"])
                    self.assertTrue(ds["is_partial"])
                else:
                    self.assertIsNotNone(ds["score"])
                    self.assertFalse(ds["is_partial"])
                expected_kind = "published" if dim["direct"] else "percentile"
                self.assertEqual(ds["score_kind"], expected_kind)
            if m["core_coverage_pct"] < 55:
                self.assertIsNone(m["personal_score"])

    def test_failover_ladders_use_only_usable_models(self) -> None:
        usable_ids = {m["id"] for m in self.studio["models"] if m["group"] == "usable"}
        ladders = self.studio["failover_ladders"]
        self.assertEqual(len(ladders), 5)
        for lad in ladders:
            p = lad["primary"]
            b = lad["backup"]
            s = lad["safety_net"]
            self.assertIsNotNone(p)
            self.assertIn(p["id"], usable_ids)
            if b:
                self.assertIn(b["id"], usable_ids)
                self.assertNotEqual(b["id"], p["id"])
            if s:
                self.assertIn(s["id"], usable_ids)
                self.assertTrue(s["free"] or (s["blended_usd"] is not None and s["blended_usd"] <= 0.6))

    def test_api_payload_retains_legacy_self_heal_contracts(self) -> None:
        evaluation = model_evaluation.snapshot(self.payload["models"])
        combined = {
            **self.payload,
            "evaluation": evaluation,
            "failover": model_failover.public_state(
                self.payload["cohorts"], self.payload["public"], self.payload["models"], evaluation
            ),
            "studio": self.studio,
        }
        self.assertTrue(dual_mac_self_heal.valid_work_benchmarks(combined))
        self.assertTrue(combined["studio"]["ok"])


if __name__ == "__main__":
    unittest.main()
