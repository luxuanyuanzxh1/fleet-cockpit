"""Offline regressions for model registration, evidence attribution and request replay."""
import datetime as dt
import http.client
import io
import json
import pathlib
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing, redirect_stdout
from email.message import Message
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))
import fandai_upload_guard as guard
import model_benchmarks as bench
import model_evaluation as evaluation
import model_failover as failover
import work_benchmarks as work


def response(status, body, media="application/json"):
    headers = f"HTTP/1.1 {status} Synthetic\r\nContent-Type: {media}\r\nContent-Length: {len(body)}\r\n\r\n"
    sock = SimpleNamespace(makefile=lambda mode: io.BytesIO(headers.encode() + body))
    result = http.client.HTTPResponse(sock)
    result.begin()
    return result


def handler(path, payload):
    cls = guard.make_handler("upstream.invalid")
    req = cls.__new__(cls)
    req.command, req.path, req.request_version = "POST", path, "HTTP/1.1"
    req.requestline = f"POST {path} HTTP/1.1"
    req.headers = Message()
    req.headers["Content-Type"] = "application/json"
    req.headers["Content-Length"] = str(len(payload))
    req.rfile, req.wfile = io.BytesIO(payload), io.BytesIO()
    req.connection = Mock()
    return req


class Registration(unittest.TestCase):
    def test_configured_ids_belong_to_the_declaring_apps_only(self):
        declarations = [
            ("gemini", {"env": {"GEMINI_MODEL": "gemini-unit"}}, {}),
            ("pi", {"models": [{"id": "gemini-unit", "name": "Display only"}]}, {}),
            ("workbuddy", {"models": {"gemini-unit": {"name": "Display only"}}}, {}),
            ("dsh", {"models": ["gemini-unit-alt"]}, {}),
            ("codex", {"modelCatalog": {"models": [{"model": "codex-unit"}]}}, {}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            db_path = root / "registry.sqlite"
            with closing(sqlite3.connect(db_path)) as db, db:
                db.execute("CREATE TABLE providers(app_type, id, settings_config, meta)")
                db.executemany("INSERT INTO providers VALUES (?, 'fixture', ?, ?)",
                               [(app, json.dumps(cfg), json.dumps(meta)) for app, cfg, meta in declarations])
                db.execute("CREATE TABLE model_pricing(model_id)")
                db.execute("CREATE TABLE proxy_request_logs(app_type,model,request_model,data_source,"
                           "provider_id,status_code,error_message,created_at)")
                db.execute("INSERT INTO proxy_request_logs(app_type,model) VALUES ('history-only', 'gemini-unit')")
            with patch.object(bench, "PUBLIC_SNAPSHOT", root / "public.json"):
                report = bench.snapshot(db_path, root, include_public=False)
            routes = bench.codex_routes(db_path)
        clients = {m["id"]: m["clients"] for m in report["models"]}
        self.assertEqual(clients, {"codex-unit": ["codex"], "gemini-unit": ["gemini", "history-only", "pi", "workbuddy"],
                                   "gemini-unit-alt": ["dsh"]})
        owners = {m["id"]: m.get("configured_clients") for m in report["models"]}
        self.assertEqual(owners["gemini-unit"], ["gemini", "pi", "workbuddy"])
        self.assertEqual(set(evaluation.configured(report["models"])), set(clients))
        self.assertEqual(set(routes), {("fixture", "codex-unit")})

    def test_public_profile_uses_the_registered_canonical_key_for_score_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            profiles = root / "profiles.json"
            profiles.write_text(json.dumps({"profiles": [{"id": "p", "release": "unit", "model": "Gemini-Unit",
                                                          "effort": "high", "setting": "High", "name": "Unit",
                                                          "label": "Unit (High)", "scores": {"frontiercode-2-0": 50}}]}))
            with (patch.object(bench, "PUBLIC_SNAPSHOT", root / "public.json"),
                  patch.object(bench, "PUBLIC_PROFILES", profiles), patch.object(work, "EVIDENCE_PATH", root / "work.json")):
                report = bench.snapshot(root / "absent.sqlite", root)
        self.assertEqual([(m["id"], m["scores"]) for m in report["models"]], [("gemini-unit", 1)])

    def test_conflicting_results_for_one_model_do_not_rank_a_fallback(self):
        base = {"benchmark": "Synthetic", "benchmark_version": "1", "unit": "percent",
                "source": "https://bench.invalid", "harness": "Synthetic", "effort": "high",
                "evidence_kind": "benchmark_author_leaderboard"}
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "benchmarks.json").write_text(json.dumps({"rows": [
                {**base, "model": model, "score": score}
                for model, score in [("gemini-unit", 70), ("ccs-gemini/gemini-unit", 80), ("other", 75)]
            ]}))
            with patch.object(bench, "PUBLIC_SNAPSHOT", root / "absent.json"):
                _, (cohort,) = bench.benchmarks(root)
        self.assertEqual(len(cohort["rows"]), 3)
        self.assertFalse(cohort["rankable"])


class EvaluationEvidence(unittest.TestCase):
    spec = {"dimensions": [{"id": "code", "items": [["c1", "one", "A"], ["c2", "two", "B"]]}]}

    def setUp(self):
        self.now = dt.datetime.now(bench.SHANGHAI)
        self.row = {"model": "gemini-unit", "wire_model": "Gemini-Unit", "provider": "fandai", "effort": "high",
                    "identity_verified": True, "returned_model": "Gemini-Unit", "status": "partial",
                    "at": self.now.isoformat(), "marks": {"c1": True, "c2": None}}

    def test_unanswered_section_slot_preserves_a_verified_answer(self):
        section = {**self.row, "marks": {"c1": None, "c2": False}}
        actual = evaluation.with_sections(self.row, {"code": section}, self.spec)
        self.assertEqual((actual["status"], actual["overall"]), ("scored", 50))

    def test_sections_do_not_mix_providers_models_or_efforts(self):
        for field, value in [("model", "another"), ("wire_model", "another"), ("provider", "another"), ("effort", "low")]:
            with self.subTest(field=field):
                section = {**self.row, field: value, "marks": {"c2": True}}
                actual = evaluation.with_sections(self.row, {"code": section}, self.spec)
                self.assertEqual(actual["status"], "partial")
                self.assertIsNone(actual["marks"]["c2"])

    def test_recent_section_does_not_refresh_old_scores_for_routing(self):
        old = {**self.row, "at": (self.now - dt.timedelta(days=10)).isoformat()}
        recent = {**self.row, "marks": {"c2": True}}
        actual = evaluation.with_sections(old, {"code": recent}, self.spec)
        self.assertEqual(actual["overall"], 100)
        self.assertFalse(evaluation.fresh_score(actual))

    def test_local_code_results_are_only_evidence_for_coding(self):
        scored = {**self.row, "status": "scored", "scores": {"code": {"score": 100}}}
        report = {"version": "1", "digest": "unit", "results": [scored, {**scored, "model": "second"}]}
        cohort, = evaluation.coding_cohorts(report)
        self.assertEqual(cohort.get("domain"), "coding")

    def test_roster_key_cannot_publish_a_different_models_results(self):
        model = {"id": "gemini-unit", "aliases": ["gemini-unit"], "scopes": ["configured"]}
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            saved = base / "report.json"
            saved.write_text(json.dumps({"suite_digest": "unit", "results": {
                "gemini-unit": {**self.row, "model": "different", "status": "scored"}}}))
            with patch.object(evaluation, "suite_info", return_value=(
                {"dimensions": []}, {"digest": "unit"}
            )):
                report = evaluation.snapshot([model], saved, base / "no-sections.json")
        row, = report["results"]
        self.assertEqual((row["model"], row["status"], report["scored"]), ("gemini-unit", "pending", 0))

    def test_public_release_alias_credits_the_configured_model(self):
        models = [{"id": "gemini-unit", "scopes": ["configured"]}, {"id": "unit-published", "scopes": ["mainstream"]}]
        public = {"model_releases": {"gemini-unit": "unit-release", "unit-published": "unit-release"},
                  "profiles": [{"id": "pub", "model": "unit-published", "release": "unit-release", "effort": "high",
                                "setting": "High", "name": "Unit", "label": "Unit (High)", "scores": {"frontiercode-2-0": 75}}]}
        rows = work.snapshot(models, public, {})["rows"]
        configured, = [r for r in rows if "configured" in r["scopes"]]
        self.assertEqual(configured["scores"]["coding"]["components"][0]["raw"], 75)
        self.assertEqual(len(rows), 1)

    def test_distinct_explicit_release_cannot_borrow_a_matching_display_name(self):
        public = {"model_releases": {"gemini-unit": "unit-release"}, "profiles": [
            {"id": "pub", "model": "gemini-unit", "release": "unit-release", "effort": "high", "setting": "High",
             "name": "Unit", "label": "Unit", "scores": {"frontiercode-2-0": 75}}]}
        evidence = {"evidence": {"starzero-video": [
            {"id": "other", "release": "other-release", "name": "Unit", "label": "Unit", "effort": "high",
             "setting": "High", "raw": 90}]}}
        rows = work.snapshot([{"id": "gemini-unit", "scopes": ["configured"]}], public, evidence)["rows"]
        scores = {r["model"]: r["scores"]["video"]["score"] for r in rows}
        self.assertEqual(scores, {"gemini-unit": None, "other-release": 90})


class ResponsesReplay(unittest.TestCase):
    def test_unresolved_named_gemini_route_never_inherits_the_default_provider(self):
        state = {"mode": "proxy", "proxy_route": "kimi", "stack": {"enabled": True, "members": ["kimi"]}}
        with patch.object(failover, "codex_proxy_state", return_value=state):
            self.assertEqual(failover.runtime_provider("plain"), "kimi")
            self.assertEqual(failover.runtime_provider("ccs-gemini/gemini-unit"), "")
            self.assertEqual(failover.runtime_provider("ccs-claude-gemini--gemini-unit"), "")

    def test_review_scores_for_a_named_gemini_primary_use_its_model_id(self):
        cohort = {"domain": "coding", "benchmark": "unit", "source": "unit", "effort": "high", "harness": "unit",
                  "rows": [{"model": "gemini-unit", "score": 70}, {"model": "peer", "score": 75}]}
        models = [{"id": key, "tiers": {"coding": 2}} for key in ("gemini-unit", "peer")]
        review = failover.review_candidates({"model": "ccs-gemini/gemini-unit", "effort": "high"}, [], [cohort],
                                            models, {("kimi", "peer"): {"efforts": ["high"]}}, {})
        self.assertEqual([(r["model"], r["primary_score"]) for r in review], [("peer", 70)])

    def test_only_recognized_stateless_responses_inputs_can_cross_providers(self):
        allowed = {"input": [{"role": "user", "content": [{"type": "input_text", "text": "unit"}]}]}
        self.assertEqual(failover.payload_capabilities(allowed), {"text"})
        for payload in ({"messages": []}, {"contents": []}, {**allowed, "contents": [{"parts": []}]},
                        {"input": [{"type": "input_audio"}]}, {"input": [{"id": "unit", "type": "message"}]},
                        {"input": [{"role": "user", "content": [{"type": "input_image", "file_id": "unit"}]}]}):
            with self.subTest(payload=payload):
                self.assertIsNone(failover.payload_capabilities(payload))

    def test_ambiguous_post_disconnect_does_not_reach_a_second_provider(self):
        target = {"wire_model": "ccs-kimi/backup", "model": "backup", "provider": "kimi", "effort": "high",
                  "fault_domain": "unit-target", "primary_fault_domain": "unit-primary"}
        cases = [(http.client.RemoteDisconnected(), 502),
                 (response(502, b'{"error":{"type":"delivery_unknown"}}'), 502),
                 (response(408, b'{"error":{"message":"Operation timed out"}}'), 408)]
        for reply, status in cases:
            with self.subTest(status=status, response_type=type(reply).__name__):
                req = handler("/v1/responses", b'{"model":"gemini-unit","input":"unit","reasoning":{"effort":"high"}}')
                primary, backup = Mock(), Mock()
                if isinstance(reply, Exception):
                    primary.getresponse.side_effect = reply
                else:
                    primary.getresponse.return_value = reply
                backup.getresponse.return_value = response(200, b"{}")
                with (patch.object(failover, "runtime_provider", return_value="fandai"),
                      patch.object(failover, "available_backups", return_value=[target]),
                      patch("magpie_optimizer.load_config", return_value={}), patch.object(failover, "COOLDOWN", {}),
                      patch.object(failover, "_receipt"), patch.object(http.client, "HTTPConnection", side_effect=[primary, backup])):
                    failover.proxy(req)
                self.assertEqual(primary.request.call_count, 1)
                self.assertEqual(backup.request.call_count, 0)
                self.assertTrue(req.wfile.getvalue().startswith(f"HTTP/1.1 {status}".encode()))

    def test_partial_output_frame_is_forwarded_once(self):
        data = b'event: response.created\ndata: {}\n\nevent: response.output_text.delta\ndata: {"delta":"unit'
        upstream = response(200, data, "text/event-stream")
        held, error = failover._sse_prelude(upstream, time.monotonic() + 10)
        self.assertEqual((held, error), (data, ""))

    def test_failure_frame_with_existing_output_cannot_trigger_replay(self):
        data = b'data: {"type":"response.failed","response":{"output":[{"type":"message"}],"error":{"code":"server_error"}}}\n\n'
        upstream = response(200, data, "text/event-stream")
        self.assertEqual(failover._sse_prelude(upstream, time.monotonic() + 10), (data, ""))

    def test_query_on_the_primary_request_stays_with_the_primary(self):
        req = handler("/v1/responses?fixture=private-marker", b'{"model":"gemini-unit","input":"unit"}')
        primary = Mock()
        primary.getresponse.return_value = response(503, b"{}")
        with (patch.object(failover, "runtime_provider", return_value="fandai"),
              patch.object(failover, "available_backups", return_value=[]) as backups,
              patch.object(failover, "_receipt"), patch.object(http.client, "HTTPConnection", return_value=primary)):
            failover.proxy(req)
        self.assertFalse(backups.called)
        self.assertEqual(primary.request.call_args.args[1], req.path)

    def test_data_only_completed_frame_counts_as_a_success(self):
        data = b'data: {"type":"response.output_text.delta","delta":"unit"}\n\ndata: {"type":"response.completed"}\n\n'
        req = handler("/v1/responses", b"{}")
        upstream = response(200, data, "text/event-stream")
        outcome = failover._send(req, upstream, b"", 200)
        self.assertEqual(outcome, "primary_ok")
        self.assertTrue(req.wfile.getvalue().endswith(data))


class UploadTransport(unittest.TestCase):
    def forward(self, replies):
        req = handler("/v1beta/models/gemini-unit:generateContent?test=private-marker", b'{"contents":[]}')
        connections = []
        for reply in replies:
            conn = Mock()
            if isinstance(reply, Exception):
                conn.getresponse.side_effect = reply
            else:
                conn.getresponse.return_value = reply
            connections.append((conn, False))
        log = io.StringIO()
        with (patch.object(guard, "_open_fixed_upstream", side_effect=connections),
              patch.object(guard, "_STATS", guard._STATS.copy()), redirect_stdout(log)):
            req.do_POST()
        return req.wfile.getvalue(), sum(c.request.call_count for c, _ in connections), log.getvalue()

    def test_upstream_diagnostics_exclude_both_url_and_error_body(self):
        body = b'{"error":{"message":"fixture-body-marker"}}'
        raw, calls, log = self.forward([response(400, body)])
        self.assertEqual(calls, 1)
        self.assertTrue(raw.endswith(body))
        self.assertIn("UPSTREAM 400", log)
        self.assertNotIn("fixture-body-marker", log)
        self.assertNotIn("private-marker", log)

    def test_post_disconnect_is_not_a_second_submission(self):
        raw, count, log = self.forward([http.client.RemoteDisconnected(), response(200, b"{}")])
        self.assertEqual(count, 1)
        self.assertTrue(raw.startswith(b"HTTP/1.1 502"))
        self.assertEqual(failover.error_kind(502, raw.split(b"\r\n\r\n", 1)[1]), "delivery_unknown")
        self.assertNotIn("private-marker", log)

    def test_upload_and_generation_timeouts_keep_the_original_route_and_receipt(self):
        for cause, error_kind in [("body_timeout", "timeout"), ("generation_timeout", "delivery_unknown")]:
            with self.subTest(cause=cause):
                body = json.dumps({"error": {"code": cause}}).encode()
                raw, count, log = self.forward([response(408, body), response(200, b"{}")])
                self.assertEqual(count, 1)
                self.assertTrue(raw.startswith(b"HTTP/1.1 408"))
                self.assertTrue(raw.endswith(body))
                self.assertNotIn("private-marker", log)
                self.assertEqual(failover.error_kind(408, body), error_kind)
                self.assertEqual(failover.error_kind(408, body, provider="fandai"), "delivery_unknown")

    def test_stream_error_does_not_write_a_second_http_status(self):
        upstream = response(200, b"unit", "text/event-stream")
        upstream.read = upstream.read1 = Mock(side_effect=http.client.IncompleteRead(b""))
        raw, count, _ = self.forward([upstream])
        self.assertEqual(raw.count(b"HTTP/1.1 "), 1)
        self.assertEqual(count, 1)

    def test_truncated_upload_is_rejected_before_forwarding(self):
        req = handler("/v1/responses", b"{}")
        req.headers.replace_header("Content-Length", "5")
        with (patch.object(guard, "_open_fixed_upstream", return_value=(Mock(), False)) as upstream,
              patch.object(guard, "_STATS", guard._STATS.copy())):
            req.do_POST()
        self.assertFalse(upstream.called)
        self.assertTrue(req.wfile.getvalue().startswith(b"HTTP/1.1 400"))

    def test_pruning_keeps_every_image_in_the_current_user_turn(self):
        data = "QUJD" * 90
        url = "data:image/png;base64," + data
        shapes = [
            ("messages", "content", {"type": "image_url", "image_url": {"url": url}}),
            ("input", "content", {"type": "input_image", "image_url": url}),
            ("messages", "content", {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}),
            ("contents", "parts", {"inlineData": {"mimeType": "image/png", "data": data}}),
            ("contents", "parts", {"inline_data": {"mime_type": "image/png", "data": data}}),
        ]
        for field, parts, image in shapes:
            with self.subTest(field=field, kind=next(iter(image))):
                latest = {"role": "user", parts: [image] * 8}
                raw = json.dumps({field: [{"role": "user", parts: [image]}, latest]}).encode()
                with patch.object(guard, "TARGET_AGGRESSIVE_BYTES", 200):
                    out, metrics = guard.optimize_request_body(raw, aggressive=True)
                self.assertEqual(metrics["pruned"], 1)
                self.assertEqual(json.loads(out)[field][-1], latest)

    def test_gemini_function_arguments_remain_opaque_to_image_compaction(self):
        inline = {"inlineData": {"mimeType": "image/png", "data": "QUJD" * 90}}
        part = {"functionCall": {"name": "unit", "args": {"examples": [inline] * 10}}}
        raw = json.dumps({"contents": [{"role": "model", "parts": [part]}, {"role": "user", "parts": [{"text": "unit"}]}]}).encode()
        with patch.object(guard, "TARGET_AGGRESSIVE_BYTES", 200):
            out, metrics = guard.optimize_request_body(raw, aggressive=True)
        self.assertEqual(metrics["pruned"], 0)
        self.assertEqual(out, raw)


if __name__ == "__main__":
    unittest.main()
