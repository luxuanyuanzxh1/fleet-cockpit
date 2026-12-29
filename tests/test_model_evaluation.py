"""Regression coverage for connected-roster scoring and pinned model receipts."""
import collections
import io
import itertools
import json
import math
import pathlib
import sys
import tempfile
import time
import unittest
from fractions import Fraction

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "scripts")]
import evaluate_models as runner
import model_evaluation as ev
from dual_mac_self_heal import valid_evaluation_payload
import requests


class EvaluationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec, cls.info = ev.suite_info()
        cls.key = {k: a for d in cls.spec["dimensions"] for k, _, a in d["items"]}

    def test_questions_do_not_publish_answer_keys_and_grade_zeros_and_gaps(self):
        self.assertEqual(self.info["questions"], 30)
        self.assertEqual(len(self.key), self.info["questions"])
        self.assertEqual(ev.grade(self.spec, json.dumps(self.key))["overall"], 100)
        wrapped = "<think>synthetic scratchpad</think>\n" + json.dumps(self.key)
        self.assertEqual(ev.grade(self.spec, wrapped)["overall"], 100)
        self.assertEqual(ev.grade(self.spec, json.dumps(dict.fromkeys(self.key, "incorrect")))["overall"], 0)
        partial = dict(self.key)
        del partial["c1"]
        score = ev.grade(self.spec, json.dumps(partial))
        self.assertIsNone(score["overall"])
        self.assertIsNone(score["scores"]["code"]["score"])
        self.assertEqual(score["scores"]["code"]["answered"], 4)
        self.assertEqual(ev.grade(self.spec, '{"m1":"20","m1":"10"}')["status"], "invalid_answer")
        self.assertNotIn("73/165", ev.question_text(self.spec))
        dim = self.spec["dimensions"][0]
        single = {**self.spec, "dimensions":[{**dim, "items":[dim["items"][0]]}]}
        self.assertEqual(ev.grade(single,"20")["overall"],100)
        self.assertEqual(ev.grade(single,"19")["overall"],0)

    def test_arithmetic_and_traces(self):
        balls = "RRRRBBBBBGGG"
        sets = list(itertools.combinations(balls, 4))
        self.assertEqual(str(Fraction(sum(len(set(s)) == 2 for s in sets), len(sets))), self.key["m3"])
        paths = itertools.combinations(range(14), 6)
        ok = 0
        for path in paths:
            x = y = 0
            for t in range(14):
                y += t in path
                x += t not in path
                if y > x or (x, y) == (4, 2):
                    break
            else:
                ok += 1
        self.assertEqual(str(ok), self.key["m5"])
        q = collections.deque(range(8))
        digits = []
        for k in range(1, 7):
            q.rotate(k)
            digits.append(str(q.popleft()))
        self.assertEqual("".join(digits), self.key["c4"])
        self.assertEqual(str(next(n for n in range(1, 400) if math.factorial(n) % 2**202 == 0)), self.key["m4"])

    def test_stream_without_content_type_and_truncation(self):
        obj = {"model": "unit-model", "status": "completed", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": '{"m1":"20"}'}]}]}
        res = requests.Response()
        res.raw = io.BytesIO(b"event: response.completed\n" + b"data: " +
                              json.dumps({"type": "response.completed", "response": obj}).encode() + b"\n\n")
        returned, text, error = runner.receive(res, "responses", time.monotonic(), expected_stream=True)
        self.assertEqual((returned["model"], json.loads(text), error), ("unit-model", {"m1":"20"}, ""))
        _, _, error = runner.unpack({"model": "unit-model", "choices": [{"finish_reason": "length",
                                           "message": {"content": '{"m1":"20"}'}}]}, "chat")
        self.assertEqual(error, "incomplete")

    def test_quota_retry_time_uses_provider_window(self):
        last = {"at":"2026-11-25T21:46:03+08:00", "retry_after_seconds":458364}
        self.assertEqual(ev.retry_after({"status":"quota","attempts":[last]}).isoformat(timespec="minutes"),
                         "2026-12-01T05:05+08:00")
        self.assertIsNone(ev.retry_after({"status":"scored","attempts":[last]}))

    def test_peer_plan_matches_tier_effort_and_independent_provider(self):
        records = {}
        models = []
        for name, provider, tier, effort in [
            ("source","codex-official",2,"high"), ("k1","kimi",2,"high"), ("k2","kimi",2,"high"),
            ("z","zhipu",2,"high"), ("q","dashscope",2,"medium"), ("m","mimo",3,"high")]:
            models.append({"id":name,"aliases":[name],"scopes":["configured"],"tiers":{"coding":tier}})
            records[name] = {**ev.grade(self.spec,json.dumps(self.key)), "at":runner.now(),
                             "wire_model":name,"provider":provider,"effort":effort,"identity_verified":True}
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            path = root/"report.json"
            path.write_text(json.dumps({"suite_digest":self.info["digest"],"results":records}))
            report = ev.snapshot(models,path,root/"missing.json")
        source = next(r for r in report["results"] if r["model"]=="source")
        self.assertEqual([r["model"] for r in source["coding_peers"]],["k1","z"])
        self.assertTrue(all(t["model"]!="source" for r in report["results"] for t in r["coding_peers"]))
        self.assertEqual({c["effort"] for c in ev.coding_cohorts(report)},{"medium","high"})

    def test_sections_publish_only_verified_points_and_preserve_roster(self):
        good = {"at": runner.now(), "model": "sample", "wire_model": "Sample", "provider": "A", "effort": "high",
                "attempts": [{"at": runner.now(), "status": "incomplete"}], "status": "incomplete"}
        batches = {}
        for d in self.spec["dimensions"]:
            keys = {k: self.key[k] for k, _, _ in d["items"]}
            batches[d["id"]] = {**good, **ev.grade({**self.spec, "dimensions": [d]}, json.dumps(keys)),
                                 "identity_verified": True, "returned_model": "Sample"}
        snapshot = ev.with_sections(good, batches, self.spec)
        self.assertEqual(snapshot["status"], "scored")
        self.assertEqual(snapshot["overall"], 100)
        batches["math"] = {**good, "status": "identity"}
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            sheet, sections = root / "sheet.json", root / "sections.json"
            sheet.write_text(json.dumps({"suite_digest": self.info["digest"], "results": {"sample": good}}))
            sections.write_text(json.dumps({"suite_digest": self.info["digest"], "results": {"sample": batches}}))
            models = [{"id": id_, "aliases": [id_], "scopes": scopes} for id_, scopes in
                      [("sample", ["configured"]), ("new", ["configured"]), ("old", ["used"])]]
            r = ev.snapshot(models, sheet, sections)
            self.assertEqual((r["attempted"], r["total"], r["scored"]), (1, 2, 0))
            self.assertEqual([v["status"] for v in r["results"]], ["partial", "pending"])
            self.assertIsNone(r["results"][0]["scores"]["math"]["score"])
            self.assertFalse(valid_evaluation_payload({"models":models, "evaluation":r}))
            r = ev.snapshot(models[:1], sheet, sections)
            self.assertTrue(valid_evaluation_payload({"models":models[:1], "evaluation":r}))
            r["results"][0]["scores"]["math"]["score"] = 0
            self.assertFalse(valid_evaluation_payload({"models":models[:1], "evaluation":r}))


if __name__ == "__main__":
    unittest.main()
