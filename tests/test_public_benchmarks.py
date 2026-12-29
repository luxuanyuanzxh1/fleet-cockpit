import json
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "scripts")]
import dual_mac_self_heal as self_heal
import model_benchmarks as bench
import model_failover as failover
import refresh_public_benchmarks as refresh


class PublicBenchmarks(unittest.TestCase):
    def test_release_profile_keeps_units_flags_gaps_and_zeroes(self):
        release = {"slug": "example-release", "name": "Example"}
        example = {"id": "one", "release": release, "name": "Example (High)", "suffix": "High",
                   "effort": {"slug": "high"}, "intelligenceIndex": 54.8393607736891, "gpqa": 0.875,
                   "gdpval": -22.5, "lcr": 0, "hleDiamond": None}
        text = '"initialModels":' + json.dumps([example])
        packets = [f'<script>self.__next_f.push({json.dumps([1,v])})</script>' for v in (text[:31], text[31:])]
        row = refresh.field(refresh.page_payload("".join(packets)), "initialModels")[0]
        scored = refresh.profile(row, "example", True)
        self.assertEqual(scored["release"], release["slug"])
        self.assertEqual(scored["effort"], "high")
        self.assertEqual(scored["scores"], {"intelligence-index": 54.83936077, "gpqa-diamond": 87.5,
                                           "gdpval-aa-normalized": -22.5, "artificial-analysis-long-context-reasoning": 0})
        row.update({"suffix": "High, Default Fallback"})
        self.assertTrue(refresh.profile(row, "example", True)["qualified"])

    def test_public_routing_uses_the_same_test_setting_tier_and_available_route(self):
        key = "frontiercode-2-0"
        public = {"metrics": [{"id":key,"name":"FrontierCode-AA 2.0","version":"2.0","url":"https://artificialanalysis.ai/evaluations/frontiercode-2-0"}],
                  "profiles": []}
        options = [("primary","high",65,False), ("better","high",68,False), ("lower","high",42,False),
                   ("other-tier","high",95,False), ("mixed","high",92,True), ("max-only","max",90,False),
                   ("no-wire","high",87,False), ("same-wire","high",87,False)]
        inventory, models = {}, []
        for model, effort, score, qualified in options:
            public["profiles"].append({"model":model,"effort":effort,"qualified":qualified,"scores":{key:score}})
            models.append({"id":model,"scopes":["configured"],"tiers":{"coding":3 if model=="other-tier" else 2}})
            provider = "deepseek" if model in ("primary","same-wire") else "kimi"
            inventory[provider, model] = {"efforts":["low" if model=="no-wire" else effort]}
        groups = failover.public_task_cohorts(public)
        primary = next(r for r in failover.public_peers(groups,models,inventory) if r["model"]=="primary")
        self.assertEqual([r["model"] for r in primary["targets"]],["better"])
        review = failover.review_candidates({"model":"primary","effort":"high"}, [], groups, models, inventory,
                                           {"results":[{"model":"better","provider":"kimi","status":"rate_limit"}]})
        better = next(r for r in review if r["model"]=="better")
        self.assertEqual((better["primary_score"],better["score"],better["bench_effort"]),(65,68,"high"))
        self.assertIn("429",better["reason"])

    def test_published_snapshot_passes_live_probe_and_invalid_units_fail(self):
        d = bench.snapshot()
        self.assertTrue(self_heal.valid_public_benchmarks(d))
        public = d["public"]
        profile = dict(public["profiles"][0], scores={"frontiercode-2-0":200})
        damaged = {**d, "public":{**public,"profiles":[profile]}}
        self.assertFalse(self_heal.valid_public_benchmarks(damaged))
        self.assertEqual(len({m["id"] for m in public["metrics"]}),len(public["metrics"]))


if __name__ == "__main__":
    unittest.main()
