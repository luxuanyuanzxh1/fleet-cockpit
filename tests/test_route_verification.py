"""Regression coverage for the passive route ledger. All fixtures are synthetic."""
import datetime as dt
import gzip
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import route_verification as rv


class RouteEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.base = self.home / ".config/magpie"
        self.base.mkdir(parents=True)
        self.log = self.base / "usage.jsonl"
        self.now = dt.datetime(2026, 12, 29, 0, 3, tzinfo=dt.timezone(dt.timedelta(hours=8)))
        self.addCleanup(rv._SEGMENTS.clear)

    def event(self, seconds=0, **props):
        return dict({"t": (self.now - dt.timedelta(seconds=seconds)).isoformat(), "agent": "codex",
                     "status": 200, "provider": "primary", "req": "alpha", "model": "alpha", "served": "alpha"},
                    **props)

    def write(self, *events):
        with self.log.open("ab") as out:
            for row in events:
                out.write(json.dumps(row).encode() + b"\n")

    def snap(self, period="24h", mini=None):
        return rv.snapshot(period, home=self.home, now=self.now, mini=mini)

    def test_request_chosen_wire_and_report_are_independent(self):
        self.write(self.event(30), self.event(20, req="alpha", model="beta", served="beta"),
                   self.event(10, model="alpha", wire="beta", served="gamma", upstream="secondary"),
                   self.event(0, req="group/g1", model="alpha", served="alpha"))
        self.assertEqual(self.snap()["summary"], {"same": 1, "routed": 1, "different": 1, "group": 1})
        row = self.snap()["recent"][1]
        self.assertEqual((row["gateway"], row["report"]), ("different", "different"))
        self.assertEqual((row["routed"], row["wire"], row["upstream"]), ("alpha", "beta", "secondary"))

    def test_prefix_versions_and_family_differences(self):
        variants = [
            ("provider/gpt-6.3-astra", "gpt-6.3-astra-2026-12-19"), ("grok/grok-4.7@500k", "grok-4.7-build"),
            ("us.anthropic.claude-sonnet-4-5[1m]", "claude-sonnet-4-5-20250929"),
            ("models/gemini-3.8-flash-high", "gemini-3.8-flash-n"), ("deepseek-v4.1", "deepseek-v4-1"),
        ]
        for a, b in variants:
            with self.subTest(name=a):
                self.assertEqual(rv._compare(a, b), "variant")
        for a, b in [("gpt-6", "gpt-6-mini"), ("deepseek-v4", "deepseek-v3"),
                     ("gpt-5", "gpt-5-n"), ("gemini-3.8-flash", "gemini-3.8-flash-lite")]:
            self.assertEqual(rv._compare(a, b), "different")

    def test_only_successful_final_rows_can_supply_report(self):
        for extra in [{"status": 0}, {"status": 302}, {"status": 404}, {"status": 499},
                      {"status": 504}, {"status": 200, "upstream_status": 502},
                      {"status": 200, "err": "stream ended"}, {"handed_on": True},
                      {"rejected": True}, {"source": "log"}, {"kind": "model_list"}]:
            with self.subTest(extra=extra):
                fields = rv.public_log_fields(self.event(**extra))
                self.assertEqual(fields["served_model"], "")
                self.assertEqual(fields["actual_model"], "")
                self.assertNotEqual(fields["outcome"], "completed")
        fields = rv.public_log_fields(self.event(req="", served="", model="chosen", sent_ms=300))
        self.assertEqual([fields[k] for k in ("requested_model", "served_model", "sent_model")], ["", "", ""])
        self.assertEqual(fields["routed_model"], "chosen")

    def test_retries_are_not_failures_and_not_merged_by_proximity(self):
        self.write(self.event(10, route_id=111, handed_on=True, status=429, provider="first"),
                   self.event(9, route_id=111, agent="claude", status=503),
                   self.event(8, route_id=111, handed_on=True, status=504, provider="second"),
                   self.event(7, route_id=111, tries=3, provider="third"),
                   self.event(6, route_id=111), self.event(4, handed_on=True, status=502),
                   self.event(3, route_id=112, handed_on=True, status=502), self.event(2))
        snap = self.snap()
        self.assertEqual(snap["summary"], {"same": 3, "failed": 1, "handoff": 2})
        final = next(x for x in snap["recent"] if x["provider"] == "third")
        self.assertTrue(final["retried"])
        self.assertEqual([a["reason"] for a in final["prior"]], ["rate_limit", "timeout"])
        self.assertNotIn("route_id", json.dumps(snap))

    def test_passive_metadata_excludes_probes_and_keeps_other_clients(self):
        self.write(self.event(1, source="log"), self.event(2, kind="model_list"), self.event(3, source="probe"),
                   self.event(4, kind="web_search"), self.event(5, agent="other-client", kind="thread_title"),
                   self.event(6, agent="orca", kind="collab_spawn"), self.event(7, served=""))
        snap = self.snap()
        self.assertEqual(snap["devices"]["book"]["excluded"], 4)
        self.assertEqual([r["scope"] for r in snap["recent"]], ["background", "subagent", "regular"])
        self.assertEqual(snap["recent"][0]["agent"], "other-client")
        self.assertEqual(snap["recent"][-1]["verdict"], "missing")

    def test_redaction_blocks_identifiers_payloads_and_paths(self):
        row = self.event(host="user@example.invalid", provider="provider@example.invalid",
                         req="https://bad.invalid?q=hidden", served="sk-do-not-export", model="/tmp/hidden",
                         wire="hidden@example.invalid", ep="/private/hidden", agent="<script>hidden</script>",
                         session="hidden1", native_session="hidden2", rid="hidden3", route_id="hidden4",
                         providerAccount="hidden5", response_id="hidden6", prompt="hidden7", err="hidden8")
        self.write(row)
        value = json.dumps([self.snap(), rv.public_log_fields(row), rv.mini_sample(home=self.home, now=self.now.timestamp())])
        for bad in ("example.invalid", "sk-do-not-export", "hidden", "bad.invalid", "<script>"):
            self.assertNotIn(bad, value)

    def test_truncated_records_rotation_and_corrupt_gzip(self):
        self.write(self.event(10))
        self.assertEqual(self.snap()["devices"]["book"]["total"], 1)
        new = json.dumps(self.event(3, served="beta")).encode()
        with self.log.open("ab") as out:
            out.write(new[:20])
        self.assertEqual(self.snap()["devices"]["book"]["total"], 1)
        with self.log.open("ab") as out:
            out.write(new[20:] + b"\n" + b"not-json\n")
        self.assertEqual(self.snap()["summary"], {"same": 1, "different": 1})
        self.assertEqual(self.snap()["devices"]["book"]["malformed"], 1)
        arc = self.base / "usage-archive"
        arc.mkdir()
        with gzip.open(arc / "usage-000001.jsonl.gz", "wb") as out:
            out.write(self.log.read_bytes())
        (arc / "usage-000002.jsonl.gz").write_bytes(b"not a gzip file")
        self.log.rename(self.base / "rotated")
        self.write(self.event(1, status=503))
        snap = self.snap()
        self.assertEqual(snap["devices"]["book"]["state"], "partial")
        self.assertEqual(snap["summary"], {"same": 1, "different": 1, "failed": 1})

    def test_go_fractional_timestamp_precision_on_mini(self):
        for digits in ("1", "12", "123", "1234", "12345", "123456", "1234567", "12345678", "123456789"):
            expected = dt.datetime(2026, 12, 28, 16, 1, 2, int(digits[:6].ljust(6, "0")), tzinfo=dt.timezone.utc)
            for prefix, zone in (("2026-12-29T00:01:02.", "+08:00"), ("2026-12-28T16:01:02.", "Z")):
                stamp = prefix + digits + zone
                self.assertEqual(rv._time(stamp), expected.timestamp())
                self.write(self.event(t=stamp))
        probe = rv.mini_sample(home=self.home, now=self.now.timestamp())
        self.assertEqual(probe["state"], "ok")
        self.assertEqual(len(probe["items"]), 18)
        self.assertEqual(self.snap(mini=probe)["devices"]["mini"]["total"], 18)
        self.assertEqual(rv._time("2026-12-29T00:01:02.23456"), 0)
        self.assertEqual(rv._time("2026-13-44T33:01:02.23456Z"), 0)

    def test_user_app_folder_and_placeholder_model(self):
        (self.home / "Applications/DeepSeek Superagent.app").mkdir(parents=True)
        self.write(self.event(served="unknown"))
        data = self.snap()
        self.assertEqual(data["summary"], {"missing": 1})
        self.assertIn("deepseek", [r["agent"] for r in data["inventory"]])

    def test_day_boundaries_and_out_of_range(self):
        self.write(self.event(180), self.event(181), self.event(86400), self.event(86401), self.event(-120))
        self.assertEqual(self.snap("today")["summary"], {"same": 1})
        self.assertEqual(self.snap()["summary"], {"same": 3})
        self.assertEqual(self.snap("7d")["summary"], {"same": 4})
        self.assertFalse(self.snap("arbitrary")["ok"])

    def test_mini_tail_is_bounded_separate_stale_and_revalidated(self):
        self.write(*(self.event(i, route_id=i+1) for i in range(80)))
        mini = rv.mini_sample(home=self.home, now=self.now.timestamp())
        self.assertEqual(len(mini["items"]), 60)
        mini["items"][0].update(provider="a@example.invalid", requested="https://hidden.invalid",
                                count=500, device="book", verdict="failed", notes="hidden")
        snap = self.snap(mini=mini)
        self.assertEqual(snap["devices"]["book"]["total"], 80)
        self.assertEqual(snap["devices"]["mini"]["total"], 60)
        self.assertEqual(sum(snap["summary"].values()), 140)
        self.assertNotIn("hidden", json.dumps(snap))
        self.assertNotIn("example.invalid", json.dumps(snap))
        mini["at"] = self.event(120)["t"]
        self.assertEqual(self.snap(mini=mini)["devices"]["mini"]["state"], "stale")
        self.assertEqual(self.snap(mini=None)["devices"]["mini"]["state"], "missing")

    def test_local_defaults_cannot_manufacture_a_receipt(self):
        (self.home / ".claude").mkdir()
        (self.home / ".claude/settings.json").write_text(json.dumps({"env": {
            "ANTHROPIC_DEFAULT_OPUS_MODEL": "provider/alpha", "ANTHROPIC_DEFAULT_SONNET_MODEL": "provider/alpha",
            "ANTHROPIC_BASE_URL": "http://127.0.0.1:3425", "IGNORED": "sensitive-fixture"}}))
        (self.home / ".codex").mkdir()
        (self.home / ".codex/config.toml").write_text(
            'model="alpha"\nopenai_base_url="http://127.0.0.1:21005/backend-api/codex"\n')
        data = self.snap()
        info = {row["agent"]: row for row in data["inventory"]}
        self.assertEqual(info["claude"]["configured"], "provider/alpha")
        self.assertEqual(info["claude"]["entry"], "magpie")
        if sys.version_info >= (3, 11):
            self.assertEqual(info["codex"]["entry"], "quota")
        self.assertNotIn("sensitive-fixture", json.dumps(data))
        self.assertFalse(data["paths"])
        self.assertFalse(data["recent"])

    def test_missing_log_and_session_only_metadata(self):
        db = self.home / ".codex/state_5.sqlite"
        db.parent.mkdir()
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE threads (model TEXT, updated_at REAL, archived INT, title TEXT)")
            conn.execute("INSERT INTO threads VALUES ('alpha', ?, 0, 'hidden')", (self.now.timestamp()-5,))
            conn.commit()
        before = db.stat().st_mtime_ns
        snap = self.snap()
        self.assertEqual(snap["devices"]["book"]["state"], "missing")
        self.assertEqual(snap["inventory"][0]["model"], "alpha")
        self.assertEqual(snap["recent"], [])
        self.assertEqual(before, db.stat().st_mtime_ns)
        self.assertNotIn("hidden", json.dumps(snap))

    def test_bad_input_is_not_a_success(self):
        self.write([], None, {"t": []}, self.event(1, status=True), self.event(2, served=123, route_id=[]),
                   self.event(3, provider=[], agent={}, status="200", kind=[]))
        snap = self.snap()
        self.assertEqual(snap["devices"]["book"]["state"], "partial")
        self.assertEqual(snap["devices"]["book"]["malformed"], 3)
        self.assertFalse(any(row["served"] for row in snap["recent"]))


if __name__ == "__main__":
    unittest.main()
