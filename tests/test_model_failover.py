import datetime as dt
import http.client
import http.server
import json
import pathlib
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack, closing
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))
import gateway_proxy_engine as gateway
import model_benchmarks as bench
import model_failover as failover


def serve(handler):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    worker.start()
    return server


def run_request(addr, payload, headers=None):
    conn = http.client.HTTPConnection(*addr, timeout=4)
    try:
        conn.request("POST", "/v1/responses", json.dumps(payload), {"Content-Type": "application/json", **(headers or {})})
        result = conn.getresponse()
        return result.status, result.getheader("X-Fleet-Failover"), result.read()
    finally:
        conn.close()


class RoutingPolicy(unittest.TestCase):
    def test_same_tier_and_effort_benchmark_order_and_scope(self):
        now = dt.datetime.now(dt.timezone.utc)
        models = {id_: {"domain_tiers": {"coding": 3 if id_ != "small" else 2}} for id_ in ("primary", "first", "second", "small")}
        scores = {"rankable": True, "benchmark": "example", "source": "https://benchmark.example/test", "benchmark_version": "1",
                  "harness": "reference", "effort": "high", "rows": [
                      {"model": model, "score": score} for model, score in zip(models, (78, 82, 95, 100))
                  ]}
        inv = {("kimi", "first"): {"efforts": ["high"], "context": 2000},
               ("deepseek", "second"): {"efforts": ["high"], "context": 2000},
               ("zhipu", "small"): {"efforts": ["high"], "context": 2000},
               ("gpt-official", "primary"): {"efforts": ["high"], "context": 2000}}
        def mapping(provider, model, effort="high", domain="coding", age=1):
            return {
                "enabled": True, "domain": domain, "destination_authorized": True, "budget_verified": True, "max_input_bytes": 1000,
                "verified_at": (now - dt.timedelta(days=age)).isoformat(),
                "primary": {"model": "primary", "provider": "gpt-official", "effort": "high", "fault_domain": "main"},
                "target": {"model": model, "provider": provider, "effort": effort, "fault_domain": provider},
                "data_scope": "codex_workspace",
                "evidence": {"authorization": "test approval", "billing": "test subscription", "effort_equivalence": "test mapping",
                             "independent_fault_domain": "test topology", "route_receipt": "test receipt"},
                "verification": {"provider": provider, "wire_model": f"ccs-{failover.PROVIDER_PREFIX[provider]}/{model}",
                                 "effort": effort, "returned_model": model, "http_status": 200, "completed": True,
                                 "protocol": "responses", "destination": f"https://{provider}.example/v1"},
                "capabilities": ["text"], "benchmark": "example", "benchmark_source": scores["source"],
                "benchmark_version": "1", "benchmark_harness": "reference",
            }
        doc = {"mappings": [mapping("kimi", "first"), mapping("deepseek", "second"), mapping("zhipu", "small"),
                            mapping("kimi", "first", "medium"), mapping("kimi", "first", age=8)]}
        result = failover._compiled_mappings(doc, models, [scores], inv, now)
        good = mapping("kimi", "first")
        for bad in (
            {**good, "destination_authorized": "false"},
            {**good, "budget_verified": "false"},
            {**good, "data_scope": "synthetic"},
            {**good, "evidence": {**good["evidence"], "billing": ""}},
            {**good, "verification": {**good["verification"], "effort": "low"}},
            {**good, "verification": {**good["verification"], "returned_model": "second"}},
            {**good, "verification": {**good["verification"], "destination": "https://kimi.example/v1?key=fixture"}},
        ):
            self.assertEqual(failover._compiled_mappings({"mappings": [bad]}, models, [scores], inv, now), {})
        route = result[("gpt-official", "primary", "high")]
        self.assertEqual([r["model"] for r in route], ["second", "first"])
        self.assertEqual(route[0]["wire_model"], "ccs-deepseek/second")
        body = {"model": "primary", "reasoning": {"effort": "high"}, "input": "test"}
        destinations = {"kimi": "https://kimi.example/v1", "deepseek": "https://deepseek.example/v1"}
        with patch.object(failover, "_load_mappings", return_value=result), patch.object(
            failover, "adapter_policy", return_value={"single_attempt": True}
        ), patch.object(failover, "adapter_destinations", return_value=destinations), patch.object(
            failover, "codex_proxy_state", return_value={"mode": "stack", "stack": {"enabled": True, "members": ["kimi", "deepseek"]}}
        ):
            self.assertEqual(failover.available_backups(body, 200, "gpt-official"), route)
            self.assertEqual(failover.available_backups({**body, "previous_response_id": "resp_x"}, 200, "gpt-official"), [])
            image = [{"type": "message", "content": [{"type":"input_image", "image_url": "https://example.com/a.png"}]}]
            self.assertEqual(failover.available_backups({**body, "input": image}, 200, "gpt-official"), [])
            self.assertEqual(failover.available_backups(body, 1001, "gpt-official"), [])

    def test_reads_exact_adapter_destination_and_native_retry_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "adapter.sqlite"
            self.assertFalse(failover.adapter_policy(path)["available"])
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE proxy_config(app_type,proxy_enabled,listen_port,auto_failover_enabled,max_retries)")
                db.execute("INSERT INTO proxy_config VALUES ('codex',1,3425,1,6)")
                db.execute("CREATE TABLE providers(app_type,id,settings_config,meta)")
                settings = json.dumps({"config": 'model_provider="kimi"\n[model_providers.kimi]\nbase_url="https://kimi.example/v1/"'})
                db.executemany("INSERT INTO providers VALUES ('codex',?,?,?)",
                               [("kimi", settings, "{}"), ("fandai", settings, '{"endpointAutoSelect":true}')])
            self.assertEqual(failover.adapter_policy(path), {"available": True, "port": 3425,
                             "native_auto_failover": True, "native_max_retries": 6, "single_attempt": False})
            self.assertEqual(failover.adapter_destinations(path), {"kimi": "https://kimi.example/v1"})
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE proxy_config SET auto_failover_enabled=0,max_retries=0")
            self.assertTrue(failover.adapter_policy(path)["single_attempt"])

    def test_error_classification_does_not_replay_general_400_or_403(self):
        for status, expected in [(401, "authentication"), (408, "timeout"), (429, "rate_limit"), (503, "upstream"), (403, ""), (400, "")]:
            self.assertEqual(failover.error_kind(status), expected)
        self.assertEqual(failover.error_kind(400,b'{"error":{"code":"model_not_found"}}'),"model_mapping")
        self.assertEqual(failover.error_kind(403,b'{"error":{"message":"account paused"}}'),"quota")

    def test_public_scores_and_cohorts_are_distinct(self):
        asof, cohorts = bench.benchmarks()
        self.assertTrue(asof)
        self.assertTrue(all(len({bench.comparison_key(r) for r in c["rows"]}) == 1 for c in cohorts))
        self.assertTrue(any(c["benchmark"] == "Terminal-Bench 4.1" and c["rankable"] for c in cohorts))
        self.assertTrue(any(r["model"] == "gpt-6.2-sol" and r["score"] == 61.5 for c in cohorts for r in c["rows"] if c["benchmark"] == "Terminal-Bench 4.1"))
        self.assertTrue(any(r["model"] == "gemini-4-neon" and r["score"] == 62 for c in cohorts for r in c["rows"] if c["benchmark_version"] == "v5.0.2"))


class ResponsesReplay(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.headers = []
        self.kind = "quota"
        self.resources = ExitStack()
        self.addCleanup(self.resources.close)
        tmp = self.resources.enter_context(tempfile.TemporaryDirectory())
        self.receipts = pathlib.Path(tmp, "receipts.sqlite")
        self.resources.enter_context(patch.object(failover, "RECEIPTS", self.receipts))
        self.resources.enter_context(patch.object(failover, "DIRECT_ROUTE_ONLY", False))
        self.resources.enter_context(patch.object(failover, "COOLDOWN", {}))
        self.resources.enter_context(patch.object(failover, "adapter_policy", return_value={"single_attempt": True}))
        self.resources.enter_context(patch.object(failover, "adapter_destinations", return_value={"kimi": "https://kimi.example/v1"}))
        case = self

        class Upstream(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                case.requests.append(body)
                case.headers.append({k.lower(): v for k, v in self.headers.items()})
                if len(case.requests) == 1:
                    if case.kind in {"prelude", "partial", "untyped_prelude"}:
                        prelude = b'event: response.created\ndata: {"type":"response.created"}\n\n'
                        data = b'event: response.output_text.delta\ndata: {"delta":"already delivered"}\n\n'
                        self.send_response(200)
                        if case.kind != "untyped_prelude":
                            self.send_header("Content-Type", "text/event-stream")
                        self.send_header("Transfer-Encoding", "chunked")
                        self.end_headers()
                        fragment = prelude + data if case.kind == "partial" else prelude
                        self.wfile.write(f"{len(fragment):x}\r\n".encode() + fragment + b"\r\n")
                        self.wfile.flush()
                        return
                    code = {"validation": 400, "authentication": 401, "quota403": 403, "forbidden": 403, "entitlement": 403,
                            "timeout": 408, "upstream": 503}.get(case.kind, 429)
                    error = {"validation": "bad_argument", "forbidden": "permission_denied",
                             "entitlement": "model_not_allowed"}.get(case.kind, "insufficient_quota")
                    value = json.dumps({"error": {"code": error}}, separators=(",", ":")).encode()
                    self.send_response(code)
                    self.send_header("Retry-After","42")
                else:
                    code = 200
                    value = b'{"output_text":"continued"}'
                    self.send_response(code)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length",str(len(value)))
                self.end_headers()
                self.wfile.write(value)

        self.upstream = serve(Upstream)
        original = failover.proxy
        self.resources.enter_context(patch.object(failover, "proxy", side_effect=lambda handler: original(handler, self.upstream.server_address)))
        self.resources.enter_context(patch.object(failover, "runtime_provider", return_value="gpt-official"))
        self.resources.enter_context(patch.object(failover, "codex_proxy_state", return_value={"mode":"stack","stack":{"enabled": True,"members":["kimi"]}}))
        self.resources.enter_context(patch.object(failover, "_load_mappings", return_value={
            ("gpt-official", "primary", "high"): [{"model":"backup","wire_model":"ccs-kimi/backup","provider":"kimi",
                "effort":"high","fault_domain":"backup","primary_fault_domain":"main","max_input_bytes":2000,
                "capabilities":["text"],"benchmark":"example","score":91,"destination":"https://kimi.example/v1"}]
        }))
        self.gateway = serve(gateway.GatewayEngineHandler)
        self.addCleanup(self.upstream.server_close)
        self.addCleanup(self.upstream.shutdown)
        self.addCleanup(self.gateway.server_close)
        self.addCleanup(self.gateway.shutdown)
        self.payload = {"model":"primary","reasoning":{"effort":"high"},"input":"fixed marker"}

    def test_strict_responses_returns_original_upstream_error_after_one_request(self):
        with patch.object(failover, "DIRECT_ROUTE_ONLY", True):
            status, selected, raw = run_request(self.gateway.server_address, self.payload)
        self.assertEqual((status, selected, raw), (429, None, b'{"error":{"code":"insufficient_quota"}}'))
        self.assertEqual(self.requests, [self.payload])

    def test_429_uses_mapped_route_without_changing_payload_or_effort(self):
        status, selected, raw = run_request(self.gateway.server_address, self.payload)
        self.assertEqual((status, selected, raw), (200, "1", b'{"output_text":"continued"}'))
        self.assertEqual(self.requests, [self.payload, {**self.payload, "model":"ccs-kimi/backup"}])

    def test_auth_timeout_and_upstream_failures_use_the_same_boundary(self):
        for kind in ("authentication", "quota403", "timeout", "upstream"):
            with self.subTest(kind=kind):
                self.requests.clear()
                failover.COOLDOWN.clear()
                self.kind = kind
                self.assertEqual(run_request(self.gateway.server_address, self.payload)[:2], (200, "1"))
                self.assertEqual(len(self.requests), 2)

    def test_prelude_only_disconnect_can_resume(self):
        self.kind = "prelude"
        self.assertEqual(run_request(self.gateway.server_address, self.payload)[:2], (200,"1"))
        self.assertEqual(len(self.requests), 2)

    def test_after_output_disconnect_does_not_replay(self):
        self.kind = "partial"
        status, selected, body = run_request(self.gateway.server_address, self.payload)
        self.assertEqual((status, selected), (200,None))
        self.assertIn(b"already delivered", body)
        self.assertEqual(len(self.requests), 1)

    def test_requested_stream_without_content_type_recovers_before_output(self):
        self.kind = "untyped_prelude"
        self.assertEqual(run_request(self.gateway.server_address, {**self.payload, "stream": True})[:2], (200, "1"))
        self.assertEqual(len(self.requests), 2)

    def test_invalid_request_does_not_fan_out(self):
        for kind, status in (("validation", 400), ("forbidden", 403), ("entitlement", 403)):
            with self.subTest(kind=kind):
                self.requests.clear()
                self.kind = kind
                self.assertEqual(run_request(self.gateway.server_address, self.payload)[:2], (status, None))
                self.assertEqual(self.requests, [self.payload])

    def test_fallback_uses_local_adapter_credential_and_never_forwards_client_identity(self):
        headers = {"Authorization": "Bearer fleet-test-placeholder", "OpenAI-Project": "test-project", "Session_Id": "test-session"}
        self.assertEqual(run_request(self.gateway.server_address, self.payload, headers)[:2], (200, "1"))
        self.assertIn("authorization", self.headers[0])
        self.assertTrue({"authorization", "openai-project", "session_id"}.isdisjoint(self.headers[1]))

    def test_native_adapter_retry_blocks_gateway_replay(self):
        with patch.object(failover, "adapter_policy", return_value={"single_attempt": False}):
            self.assertEqual(run_request(self.gateway.server_address, self.payload)[:2], (429, None))
        self.assertEqual(len(self.requests), 1)

    def test_retargeted_destination_blocks_gateway_replay(self):
        with patch.object(failover, "adapter_destinations", return_value={"kimi": "https://different.example/v1"}):
            self.assertEqual(run_request(self.gateway.server_address, self.payload)[:2], (429, None))
        self.assertEqual(len(self.requests), 1)

    def test_sensitive_input_stays_on_primary_even_if_display_masking_disabled(self):
        import magpie_optimizer

        with patch.object(magpie_optimizer, "load_config", return_value={"privacy_masking": {"mask_private_ip": False}}):
            payload = {**self.payload, "input": "Example LAN endpoint 192.168.235.6"}
            self.assertEqual(run_request(self.gateway.server_address, payload)[:2], (429, None))
        self.assertEqual(self.requests, [payload])

    def test_provider_scoped_content_cannot_replay(self):
        for extra, headers in (
            ({"prompt": {"id": "pmpt_example"}}, {}),
            ({"include": ["reasoning.encrypted_content"]}, {}),
            ({"input": [{"type": "function_call", "arguments": "{}"}]}, {}),
            ({}, {"Conversation_Id": "provider-conversation"}),
        ):
            with self.subTest(extra=extra, headers=headers):
                self.requests.clear()
                self.assertEqual(run_request(self.gateway.server_address, {**self.payload, **extra}, headers)[:2], (429, None))
                self.assertEqual(len(self.requests), 1)

    def test_continuation_with_provider_state_does_not_replay(self):
        payload = {**self.payload, "previous_response_id":"resp_123"}
        self.assertEqual(run_request(self.gateway.server_address, payload)[:2], (429,None))
        self.assertEqual(self.requests, [payload])


if __name__ == "__main__":
    unittest.main()
