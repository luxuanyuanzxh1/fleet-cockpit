"""Desktop Responses continuity through an isolated HTTP gateway and a scripted Magpie adapter."""
import base64
import http.client
import http.server
import json
import pathlib
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from collections import deque
from contextlib import closing, contextmanager
from typing import NamedTuple
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))
import codex_continuity as continuity
import gateway_proxy_engine as gateway
import magpie_optimizer
import model_failover as failover


GPT = "gpt-6.2-astra"
GEMINI = "gemini-4-neon"
GEMINI_ROUTE = "ccs-gemini/" + GEMINI
ADAPTER = ("127.0.0.1", 3425)
RESPONSES = "/v1/responses"
COMPACT = RESPONSES + "/compact"
SSE = "text/event-stream"


def fixture_bearer(issuer="https://auth.openai.com"):
    claims = {"iss": issuer, "https://api.openai.com/auth": {"chatgpt_account_id": "fixture"}}
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode("ascii")
    return f"Bearer fake.{payload}.fake"


NATIVE = {"Authorization": fixture_bearer(), "ChatGPT-Account-Id": "fixture"}
NATIVE_TOOLS = [
    {"type": "namespace", "name": "colours", "description": "Fixture palette",
     "tools": [{"type": "function", "name": "lookup", "parameters": {"type": "object", "properties": {}}}]},
    {"type": "custom", "name": "paint", "description": "Fixture colour notation",
     "format": {"type": "grammar", "syntax": "lark", "definition": 'start: "ochre"'}},
]


class Reply(NamedTuple):
    status: int
    body: bytes
    media: str = "application/json"
    retry_after: str = ""
    truncated: bool = False


def fault(status, code, retry_after="1"):
    return Reply(status, json.dumps({"error": {"code": code}}).encode(), retry_after=retry_after)


def event(kind, **fields):
    data = json.dumps({"type": kind, **fields})
    return f"event: {kind}\ndata: {data}\n\n".encode()


def message(role, text):
    part = "output_text" if role == "assistant" else "input_text"
    return {"type": "message", "role": role, "content": [{"type": part, "text": text}]}


def completed(model, output=None):
    response = {"id": "resp_fixture_ok", "object": "response", "model": model, "status": "completed",
                "output": [message("assistant", "fixture answer")] if output is None else output}
    return Reply(200, event("response.completed", response=response), SSE)


def request_body(model=GPT, **fields):
    return {"model": model, "reasoning": {"effort": "high"}, "stream": True, "store": False,
            "instructions": "Use the fixture.", "input": [message("user", "first fixture turn")], **fields}


class Call(NamedTuple):
    path: str
    headers: dict
    body: dict


class Upstream(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(Call(self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        reply = self.server.replies.popleft() if self.server.replies else fault(400, "unexpected_request")
        self.send_response(reply.status)
        self.send_header("Content-Type", reply.media)
        self.send_header("Connection", "close")
        if reply.retry_after:
            self.send_header("Retry-After", reply.retry_after)
        if reply.media == SSE:
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(f"{len(reply.body):x}\r\n".encode() + reply.body + b"\r\n")
            # A real premature EOF after a whole SSE frame, without the terminating HTTP chunk.
            if not reply.truncated:
                self.wfile.write(b"0\r\n\r\n")
        else:
            self.send_header("Content-Length", str(len(reply.body)))
            self.end_headers()
            self.wfile.write(reply.body)


@contextmanager
def serving(handler):
    # Sequential handling makes a following turn observe the preceding receipt and session update.
    with http.server.HTTPServer(("127.0.0.1", 0), handler) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()


def peer(provider, model, wire):
    return {"provider": provider, "model": model, "wire_model": wire, "effort": "high",
            "context": 65536, "modalities": ["text"], "benchmark": "fixture", "score": 90}


class DesktopConnectionHeaders(unittest.TestCase):
    def test_only_native_route_carries_client_identity_to_local_adapter(self):
        sensitive = {"Session_Id": "fixture-session", "X-Codex-Turn-State": "fixture-state",
                     "X-Codex-Turn-Metadata": "fixture-metadata", "Account-Id": "fixture-alternate-id",
                     "OpenAI-Organization": "fixture-org", "OpenAI-Project": "fixture-project",
                     "Cookie": "fixture-cookie", "X-Api-Key": "fixture-other-key"}
        incoming = {**NATIVE, **sensitive, "Content-Type": "application/json"}
        self.enterContext(patch.object(sqlite3, "connect", side_effect=AssertionError("factory opened a credential store")))
        self.enterContext(patch.object(socket, "getaddrinfo", side_effect=AssertionError("offline factory resolved a host")))
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("offline factory connected")))
        for provider in ("codex-official", "fandai", "zhipu"):
            with self.subTest(provider=provider):
                conn, path, headers = failover.desktop_connection(provider, 2, dict(incoming))
                with closing(conn):
                    self.assertIsInstance(conn, http.client.HTTPConnection)
                    self.assertNotIsInstance(conn, http.client.HTTPSConnection)
                    self.assertIsNone(conn.sock)
                    self.assertEqual(((conn.host, conn.port), path), (ADAPTER, RESPONSES))
                    outgoing = {k.lower(): v for k, v in headers.items()}
                    self.assertEqual(outgoing["content-type"], "application/json")
                    if provider == "codex-official":
                        self.assertEqual(outgoing["authorization"], NATIVE["Authorization"])
                        self.assertEqual(outgoing["chatgpt-account-id"], NATIVE["ChatGPT-Account-Id"])
                    else:
                        private_names = {"authorization", "chatgpt-account-id"}.union(k.lower() for k in sensitive)
                        self.assertTrue(private_names.isdisjoint(outgoing))
                        self.assertTrue(set(NATIVE.values()).union(sensitive.values()).isdisjoint(outgoing.values()))


class DesktopContinuityHTTP(unittest.TestCase):
    def setUp(self):
        directory = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(failover, "DIRECT_ROUTE_ONLY", False))
        self.fixture_policy = directory / "model-failover.json"
        self.enterContext(patch.object(failover, "POLICY", self.fixture_policy))
        self.enterContext(patch.object(failover.bench, "HOME", directory))
        self.enterContext(patch.object(failover.bench, "DATABASE", directory / "adapter.sqlite"))
        self.enterContext(patch.object(failover, "ROOT", directory))
        self.enterContext(patch.object(continuity, "SCENARIO_FILE", directory / "scenario.json"))
        self.enterContext(patch.object(gateway, "resolve_upstream_candidates", return_value=[]))
        self.enterContext(patch.object(failover, "RECEIPTS", directory / "receipts.sqlite"))
        self.enterContext(patch.object(failover, "COOLDOWN", {}))
        self.enterContext(patch.object(failover, "SESSION_TARGETS", {}))
        self.clock = self.enterContext(patch.object(failover, "time", wraps=time))
        self.clock.monotonic.return_value = time.monotonic()
        state = {"mode": "proxy", "attached": True, "proxy_route": "codex-official",
                 "stack": {"enabled": True, "members": ["fandai", "zhipu"], "keys": {"gemini": "fandai"}}}
        self.enterContext(patch.object(failover, "codex_proxy_state", return_value=state))
        self.enterContext(patch.object(failover, "adapter_policy", return_value={"single_attempt": False}))
        self.enterContext(patch.object(failover, "pinned_providers", return_value={"codex-official", "fandai", "zhipu"}))
        self.routes = {(GPT, "high"): [peer("fandai", GEMINI, GEMINI_ROUTE)],
                       (GEMINI_ROUTE, "high"): [peer("codex-official", GPT, GPT)]}
        self.enterContext(patch.object(failover, "desktop_routes", return_value=self.routes))
        catalogue = {"models": [{"slug": GEMINI_ROUTE, "visibility": "list", "supported_in_api": True}]}
        self.enterContext(patch.object(continuity, "catalogue", return_value=catalogue))
        masking = {"privacy_masking": {"mask_private_ip": False, "custom_words": ["Fixture Owner"]}}
        self.enterContext(patch.object(magpie_optimizer, "load_config", return_value=masking))

        upstream = self.enterContext(serving(Upstream))
        self.calls = upstream.calls = []
        self.replies = upstream.replies = deque()
        self.gateway = self.enterContext(serving(gateway.GatewayEngineHandler)).server_address
        create_connection = socket.create_connection
        blocked = []

        def fixture_dial(address, *args, **kwargs):
            # Keep the real connection factory, request path, model and headers. Replace only its TCP destination.
            if threading.current_thread().name.startswith("fleet-"):
                raise OSError("background sampler connection outside this fixture")
            if address == ADAPTER:
                address = upstream.server_address
            elif address != self.gateway:
                blocked.append(address)
                raise OSError("connection outside the HTTP fixture")
            return create_connection(address, *args, **kwargs)

        self.enterContext(patch.object(socket, "create_connection", fixture_dial))
        self.addCleanup(self.assertEqual, blocked, [], "attempted connection outside the HTTP fixture")

    def post(self, body, *replies, session="session-fixture", headers=None, path=RESPONSES):
        self.replies.clear()
        self.replies.extend(replies)
        incoming = {**NATIVE, "Content-Type": "application/json", "Session_Id": session, **(headers or {})}
        with closing(http.client.HTTPConnection(*self.gateway, timeout=4)) as conn:
            conn.request("POST", "/codex" + path, json.dumps(body), incoming)
            with conn.getresponse() as response:
                return response.status, response.headers, response.read()

    def assert_routes(self, *wire_models):
        self.assertEqual([(call.path, call.body.get("model")) for call in self.calls],
                         [(RESPONSES, model) for model in wire_models])

    def test_429_official_to_gemini_and_503_gemini_to_official(self):
        for source, status, code, target, models in (
            (GPT, 429, "rate_limit_exceeded", GEMINI, (GPT, GEMINI_ROUTE)),
            (GEMINI, 503, "no_account", GPT, (GEMINI_ROUTE, GPT)),
        ):
            with self.subTest(status=status), patch.object(failover, "COOLDOWN", {}):
                self.calls.clear()
                body = request_body(source)
                success = completed(target)
                result, headers, raw = self.post(body, fault(status, code), success, session=f"session-{status}")
                self.assert_routes(*models)
                self.assertEqual((result, headers.get("X-Fleet-Failover"), raw), (200, "1", success.body))
                self.assertEqual(self.calls[1].body["input"], body["input"])
                self.assertEqual(self.calls[1].body["reasoning"], body["reasoning"])
                official = next(call.headers for call in self.calls if call.body["model"] == GPT)
                gemini = next(call.headers for call in self.calls if call.body["model"] == GEMINI_ROUTE)
                self.assertEqual((official["authorization"], official["chatgpt-account-id"]),
                                 (NATIVE["Authorization"], NATIVE["ChatGPT-Account-Id"]))
                self.assertTrue({"authorization", "chatgpt-account-id", "account-id", "session_id"}.isdisjoint(gemini))

    def test_non_native_bearer_with_account_id_cannot_enable_official_backup(self):
        original = fault(503, "no_account", "37")
        for name, override in (("opaque", {"Authorization": "Bearer fake"}),
                               ("external", {"Authorization": "Bearer external"}),
                               ("external key", {"Authorization": "Bearer fake/external"}),
                               ("other issuer", {"Authorization": fixture_bearer("https://issuer.fixture.invalid")}),
                               ("mismatched account", {"ChatGPT-Account-Id": "another-fixture"})):
            with self.subTest(case=name), patch.object(failover, "COOLDOWN", {}):
                self.calls.clear()
                status, headers, raw = self.post(request_body(GEMINI_ROUTE), original, completed(GPT), headers=override)
                self.assert_routes(GEMINI_ROUTE)
                self.assertEqual((status, headers.get("Retry-After"), raw), (503, "37", original.body))

    def test_disconnect_after_empty_sse_prelude_hands_over_once(self):
        prelude = event("response.created", response={"id": "resp_discard", "output": []})
        prelude += event("response.output_item.added", output_index=0,
                         item={"type": "message", "role": "assistant", "content": []})
        prelude += event("response.content_part.added", part={"type": "output_text", "text": ""})
        success = completed(GEMINI)
        status, headers, raw = self.post(request_body(), Reply(200, prelude, SSE, truncated=True), success)
        self.assert_routes(GPT, GEMINI_ROUTE)
        self.assertEqual((status, headers.get("X-Fleet-Failover"), raw), (200, "1", success.body))

    def test_disconnect_after_tool_call_is_delivered_once_without_replay(self):
        for item in ({"type": "function_call", "namespace": "colours", "name": "lookup", "arguments": ""},
                     {"type": "custom_tool_call", "name": "paint", "input": ""}):
            with self.subTest(kind=item["type"]), patch.object(failover, "COOLDOWN", {}):
                self.calls.clear()
                fragment = event("response.created", response={"output": []})
                fragment += event("response.output_item.added", output_index=0, item={**item, "call_id": "call_fixture"})
                status, headers, raw = self.post(request_body(tools=NATIVE_TOOLS), Reply(200, fragment, SSE, truncated=True))
                self.assert_routes(GPT)
                self.assertEqual((status, headers.get("X-Fleet-Failover"), raw), (200, None, fragment))

    def first_handover(self, body, session, output=None):
        success = completed(GEMINI, output)
        status, headers, raw = self.post(body, fault(503, "overloaded"), success, session=session)
        self.assert_routes(GPT, GEMINI_ROUTE)
        self.assertEqual((status, headers.get("X-Fleet-Failover"), raw), (200, "1", success.body))
        # Expire the one-second primary cooldown while the session still holds its fallback.
        self.clock.monotonic.return_value += 2
        data = next(line[5:] for line in raw.splitlines() if line.startswith(b"data:"))
        return json.loads(data)["response"]["output"]

    def test_same_session_sends_history_and_paired_tool_result_to_sticky_target(self):
        body = request_body(tools=NATIVE_TOOLS)
        call = {"type": "function_call", "namespace": "colours", "name": "lookup", "call_id": "call_colour", "arguments": "{}"}
        custom = {"type": "custom_tool_call", "name": "paint", "call_id": "call_paint", "input": "ochre"}
        previous = self.first_handover(body, "chat-a", [message("assistant", "Checking the palette."), call, custom])
        self.assertEqual([c.body["tools"] for c in self.calls], [NATIVE_TOOLS, NATIVE_TOOLS])
        results = [{"type": "custom_tool_call_output", "call_id": "call_paint", "output": "painted"},
                   {"type": "function_call_output", "call_id": "call_colour", "output": "ochre"}]
        history = [*body["input"], *previous, *results, message("user", "Which colour did the tool return?")]
        success = completed(GEMINI)
        status, _, raw = self.post({**body, "input": history}, success, session="chat-a")
        self.assert_routes(GPT, GEMINI_ROUTE, GEMINI_ROUTE)
        self.assertEqual((status, raw), (200, success.body))
        sent = self.calls[-1].body
        self.assertEqual((sent["reasoning"], sent["tools"], sent["input"]), (body["reasoning"], NATIVE_TOOLS, history))
        receipts = failover.recent_receipts()
        self.assertEqual([(r["outcome"], r.get("served_model")) for r in receipts],
                         [("sticky_ok", GEMINI), ("fallback_ok", GEMINI)])
        self.assertEqual([a["provider"] for a in receipts[0]["attempts"]], ["fandai"])

    def test_interleaved_sessions_do_not_share_target_or_history(self):
        body_a = request_body(input=[message("user", "only visible to chat A")])
        self.first_handover(body_a, "chat-a")
        body_b = request_body(input=[message("user", "only visible to chat B")])
        ok_b = completed(GPT)
        status, headers, raw = self.post(body_b, ok_b, session="chat-b")
        self.assert_routes(GPT, GEMINI_ROUTE, GPT)
        self.assertEqual((status, headers.get("X-Fleet-Failover"), raw), (200, None, ok_b.body))
        self.assertEqual(self.calls[-1].body["input"], body_b["input"])
        self.assertNotIn("only visible to chat A", json.dumps(self.calls[-1]))
        ok_a = completed(GEMINI)
        status, _, raw = self.post(body_a, ok_a, session="chat-a")
        self.assert_routes(GPT, GEMINI_ROUTE, GPT, GEMINI_ROUTE)
        self.assertEqual((status, raw, self.calls[-1].body["input"]), (200, ok_a.body, body_a["input"]))
        self.assertNotIn("only visible to chat B", json.dumps(self.calls[-1]))

    def test_both_routes_cooling_returns_fresh_original_error_and_retry_after(self):
        first = fault(429, "rate_limit_exceeded", "17")
        second = fault(503, "no_account", "43")
        status, headers, raw = self.post(request_body(), first, second)
        self.assert_routes(GPT, GEMINI_ROUTE)
        self.assertEqual((status, headers.get("Retry-After"), raw), (429, "17", first.body))
        current = fault(429, "still_rate_limited", "11")
        status, headers, raw = self.post(request_body(), current)
        self.assert_routes(GPT, GEMINI_ROUTE, GPT)
        self.assertEqual((status, headers.get("Retry-After"), raw), (429, "11", current.body))

    def test_opaque_state_and_unpaired_tool_history_never_reach_backup(self):
        self.first_handover(request_body(), "chat-a")
        call = {"type": "function_call", "name": "lookup", "call_id": "call_a", "arguments": "{}"}
        orphan = {"type": "function_call_output", "call_id": "call_b", "output": "fixture result"}
        file_result = {"type": "function_call_output", "call_id": "call_a",
                       "output": [{"type": "input_file", "file_id": "file_origin_only"}]}
        cases = {"previous response": {"previous_response_id": "resp_private"},
                 "conversation": {"conversation": "conv_private"},
                 "referenced item": {"input": [{"type": "item_reference", "id": "item_private"}]},
                 "provider file": {"input": [{"role": "user", "content": [{"type": "input_image", "file_id": "file_private"}]}]},
                 "missing result": {"input": [call]}, "orphan result": {"input": [orphan]},
                 "mismatched pair": {"input": [call, orphan]}, "provider file in tool result": {"input": [call, file_result]}}
        for case, extra in cases.items():
            with self.subTest(case=case), patch.object(failover, "COOLDOWN", {}):
                self.calls.clear()
                original = fault(429, "rate_limit_exceeded")
                body = request_body(**extra)
                status, _, raw = self.post(body, original, session="chat-a")
                self.assert_routes(GPT)
                self.assertEqual((status, raw, self.calls[0].body), (429, original.body, body))

    def test_replay_removes_private_text_reasoning_and_origin_identity(self):
        text = "Keep the fixture marker for Fixture Owner at 192.168.42.9"
        history = [{"type": "reasoning", "id": "rs_origin_only", "encrypted_content": "origin-ciphertext"},
                   {**message("user", text), "id": "msg_origin_only"}]
        body = request_body(input=history, include=["reasoning.encrypted_content"],
                            prompt_cache_key="origin-cache-key", metadata={"owner": "origin-profile"})
        private = {"OpenAI-Project": "origin-project", "OpenAI-Organization": "origin-organization",
                   "X-Codex-Turn-Metadata": "origin-turn-metadata", "Cookie": "origin-cookie"}
        success = completed(GEMINI)
        status, _, raw = self.post(body, fault(503, "overloaded"), success, headers=private)
        self.assert_routes(GPT, GEMINI_ROUTE)
        self.assertEqual((status, raw, self.calls[0].body), (200, success.body, body))
        target = self.calls[1]
        self.assertIn("Keep the fixture marker", target.body["input"][0]["content"][0]["text"])
        serialized = json.dumps([target.body, target.headers])
        for value in ("Fixture Owner", "192.168.42.9", "rs_origin_only", "origin-ciphertext", "msg_origin_only",
                      "reasoning.encrypted_content", "origin-cache-key", "origin-profile", *private.values(),
                      NATIVE["Authorization"], "session-fixture"):
            self.assertNotIn(value, serialized)
        self.assertTrue({"authorization", "chatgpt-account-id", "account-id"}.isdisjoint(target.headers))

    def test_end_user_identifiers_do_not_follow_replay(self):
        body = request_body(user="origin-end-user", safety_identifier="origin-safety-id")
        original, success = fault(429, "rate_limit_exceeded"), completed(GEMINI)
        status, _, raw = self.post(body, original, success)
        self.assertEqual(self.calls[0].body, body)
        if len(self.calls) == 1:
            self.assert_routes(GPT)
            self.assertEqual((status, raw), (429, original.body))
            return
        self.assert_routes(GPT, GEMINI_ROUTE)
        self.assertEqual((status, raw), (200, success.body))
        target = json.dumps(self.calls[1])
        leaked = [key for key in ("user", "safety_identifier") if body[key] in target]
        self.assertEqual(leaked, [], "origin identity fields reached the other provider")

    def test_bare_gemini_uses_catalogue_even_without_backup_route(self):
        self.routes.clear()
        success = completed(GEMINI)
        status, headers, raw = self.post(request_body(GEMINI), success)
        self.assertEqual((status, headers.get("X-Fleet-Failover"), raw), (200, None, success.body))
        self.assert_routes(GEMINI_ROUTE)
        self.assertTrue({"authorization", "chatgpt-account-id", "account-id"}.isdisjoint(self.calls[0].headers),
                        "a primary-only Gemini request carried native account headers")

    def enable_book_gemini_fail_fast(self, chains=None):
        self.enterContext(patch.object(socket, "gethostname", return_value="macbook-fixture"))
        policy = json.loads((pathlib.Path(__file__).resolve().parents[1] / "config/model-failover.json").read_text())
        if chains is not None:
            policy["fallback_chains"] = chains
        self.fixture_policy.write_text(json.dumps(policy))

    def test_book_gemini_returns_original_failure_without_replay_or_retry(self):
        model = "ccs-gemini/gemini-4-hydrogen"
        fault_reply = fault(502, "upstream_error", "17")
        for candidates in ([], [peer("codex-official", GPT, GPT)]):
            with self.subTest(has_backup=bool(candidates)), patch.dict(self.routes, {(model, "high"): candidates}):
                self.enable_book_gemini_fail_fast({model: [{"provider": "zhipu", "wire_model": "ccs-zhipu/glm"}]} if candidates else {})
                self.calls.clear()
                status, headers, raw = self.post(request_body(model), fault_reply, completed(GPT))
                self.assert_routes(model)
                self.assertEqual((status, headers.get("Retry-After"), raw), (502, "17", fault_reply.body))

    def test_book_gemini_auxiliary_ignores_old_sticky_route_and_dynamic_backup(self):
        self.enable_book_gemini_fail_fast()
        model = GEMINI_ROUTE
        body = request_body(model)
        preferred = continuity.thread_key({"session_id": "session-fixture"}, model, "high")
        self.assertIsNotNone(preferred)
        failure = fault(502, "upstream_error", "17")
        success = Reply(200, b'{"id":"cmp_fixture","object":"response.compaction","output":[]}')
        for path in (COMPACT, RESPONSES + "/input_tokens"):
            with self.subTest(path=path), patch.dict(failover.SESSION_TARGETS, {
                preferred: (GPT, time.monotonic() + 60),
            }):
                self.calls.clear()
                status, headers, raw = self.post(body, failure, success, path=path)
                self.assertEqual([(c.path, c.body["model"]) for c in self.calls], [(path, model)])
                self.assertEqual((status, headers.get("Retry-After"), raw), (502, "17", failure.body))

    def test_book_gemini_compact_failure_does_not_replay_to_dynamic_backup(self):
        self.enable_book_gemini_fail_fast()
        failure = fault(403, "insufficient_quota")
        success = Reply(200, b'{"id":"cmp_fixture","object":"response.compaction","output":[]}')
        status, _, raw = self.post(request_body(GEMINI_ROUTE), failure, success, path=COMPACT)
        self.assertEqual([(c.path, c.body["model"]) for c in self.calls], [(COMPACT, GEMINI_ROUTE)])
        self.assertEqual((status, raw), (403, failure.body))

    def test_book_gemini_rejects_unpinned_adapter(self):
        self.enable_book_gemini_fail_fast()
        for path in (RESPONSES, COMPACT, RESPONSES + "/input_tokens"):
            with self.subTest(path=path), patch.object(failover, "pinned_providers", return_value=set()):
                status, _, _ = self.post(request_body(GEMINI_ROUTE), path=path)
                self.assertEqual(status, 503)
                self.assertEqual(self.calls, [])

    def test_hidden_gemini_is_a_saved_chat_source_but_only_listed_models_are_targets(self):
        old = "gemini-3.8-flash"
        old_wire = "ccs-gemini/" + old
        models = [(old, old_wire, "hide"), (GEMINI, GEMINI_ROUTE, "list"), (GPT, GPT, "list")]
        catalogue = {"models": [
            {"slug": wire, "visibility": visibility, "supported_in_api": True, "context_window": 65536,
             "supported_reasoning_levels": [{"effort": "high"}], "input_modalities": ["text"]}
            for _, wire, visibility in models
        ]}
        policy = {"enabled": True, "targets": {wire: ["high"] for _, wire, _ in models}}
        metric = "frontiercode-2-0"
        public = {"metrics": [{"id": metric, "name": "Fixture coding", "url": "http://127.0.0.1/fixture-metric"}],
                  "profiles": [{"model": name, "effort": "high", "scores": {metric: 90}} for name, _, _ in models]}
        studio = {"models": [{"id": name, "dimensions": {"coding": {"display_score": 90}}} for name, _, _ in models]}
        routes = continuity.select_routes(policy, catalogue, studio, public, "coding", {"fandai": "gemini"},
                                          official_active=True)
        self.assertEqual([t["wire_model"] for t in routes[old_wire, "high"]], [GPT])
        self.assertEqual([t["wire_model"] for t in routes[GPT, "high"]], [GEMINI_ROUTE])
        with (patch.object(continuity, "catalogue", return_value=catalogue),
              patch.object(failover, "desktop_routes", return_value=routes)):
            self.assertEqual(continuity.wire_name(old), old_wire)
            success = completed(GPT)
            status, headers, raw = self.post(request_body(old), fault(503, "no_account"), success)
        self.assert_routes(old_wire, GPT)
        self.assertEqual((status, headers.get("X-Fleet-Failover"), raw), (200, "1", success.body))

    def test_compact_normalizes_gemini_and_moves_portable_input_only_to_eligible_sticky_gpt(self):
        chat = "chat-compact"
        first = message("user", "Find the fixture colour.")
        body = {"model": GEMINI, "reasoning": {"effort": "high"}, "instructions": "Summarize the fixture.", "input": [first]}
        reply = Reply(200, b'{"id":"cmp_fixture","object":"response.compaction","output":[]}')
        identity = {"OpenAI-Project": "fixture-project", "OpenAI-Organization": "fixture-org",
                    "X-Codex-Turn-State": "fixture-source-state"}
        private_headers = {"authorization", "chatgpt-account-id", "account-id", "session_id"}
        private_headers.update(k.lower() for k in identity)

        def compact(payload, *, session=chat, headers=None):
            self.calls.clear()
            status, _, raw = self.post(payload, reply, path=COMPACT, session=session, headers={**identity, **(headers or {})})
            self.assertEqual((status, raw), (200, reply.body))
            self.assertEqual([call.path for call in self.calls], [COMPACT])
            return self.calls[0]

        def assert_gemini(payload, **kwargs):
            sent = compact(payload, **kwargs)
            self.assertEqual(sent.body, {**payload, "model": GEMINI_ROUTE})
            self.assertTrue(private_headers.isdisjoint(sent.headers), "native identity reached Gemini compaction")

        with self.subTest(stage="bare Gemini before handover"):
            assert_gemini(body)

        self.calls.clear()
        assistant = message("assistant", "I will look it up.")
        call = {"type": "function_call", "namespace": "colours", "name": "lookup", "call_id": "call_palette", "arguments": "{}"}
        success = completed(GPT, [assistant, call])
        status, headers, raw = self.post(request_body(GEMINI_ROUTE, input=[first], tools=NATIVE_TOOLS),
                                         fault(503, "overloaded"), success, session=chat)
        self.assert_routes(GEMINI_ROUTE, GPT)
        self.assertEqual((status, headers.get("X-Fleet-Failover"), raw), (200, "1", success.body))
        self.clock.monotonic.return_value += 2  # Only the session preference survives the one-second cooldown.

        result = {"type": "function_call_output", "call_id": "call_palette", "output": "ochre"}
        latest = message("user", "Keep the colour in the summary.")
        full_input = [first, assistant, call, result, latest]
        opaque = {"type": "reasoning", "id": "rs_origin_only", "encrypted_content": "origin-only-ciphertext"}
        portable = {**body, "input": [first, opaque, {**assistant, "id": "msg_origin_only"}, call, result, latest]}
        with self.subTest(stage="same chat and effort"):
            sent = compact(portable)
            self.assertEqual(sent.body, {**body, "model": GPT, "input": full_input})
            self.assertEqual((sent.headers.get("authorization"), sent.headers.get("chatgpt-account-id")),
                             (NATIVE["Authorization"], NATIVE["ChatGPT-Account-Id"]))
            self.assertNotIn("x-codex-turn-state", sent.headers)

        with self.subTest(stage="unique remembered effort"):
            implicit = {k: v for k, v in portable.items() if k != "reasoning"}
            sent = compact(implicit)
            self.assertEqual((sent.body["model"], sent.body["input"]), (GPT, full_input))
            self.assertEqual((sent.body.get("reasoning") or {}).get("effort"), "high",
                             "the sticky route's known effort must reach the compact adapter")
        with self.subTest(stage="provider-owned history"):
            self.calls.clear()
            pointer = {**body, "previous_response_id": "resp_origin_only"}
            status, _, _ = self.post(pointer, reply, path=COMPACT, session=chat)
            if self.calls:
                self.assertEqual([(c.path, c.body["model"]) for c in self.calls], [(COMPACT, GEMINI_ROUTE)])
                self.assertEqual(status, 200)
                self.assertTrue(private_headers.isdisjoint(self.calls[0].headers))
            else:
                self.assertTrue(400 <= status < 500, "expected a client error for provider-owned history")
        with self.subTest(stage="different chat"):
            assert_gemini(body, session="other-compact-chat")
        with self.subTest(stage="different effort"):
            assert_gemini({**body, "reasoning": {"effort": "medium"}})
        with self.subTest(stage="foreign bearer with matching account header"):
            assert_gemini(body, headers={"Authorization": "Bearer external"})
        with self.subTest(stage="published route withdrawn"), patch.dict(self.routes, {(GEMINI_ROUTE, "high"): []}):
            assert_gemini(body)

    def test_zhipu_backup_keeps_stack_prefix_and_leaves_credentials_to_adapter(self):
        wire = "ccs-zhipu/glm-fixture"
        self.routes[GPT, "high"] = [peer("zhipu", "glm-fixture", wire)]
        success = completed("glm-fixture")
        status, headers, raw = self.post(request_body(), fault(503, "overloaded"), success)
        self.assert_routes(GPT, wire)
        self.assertEqual((status, headers.get("X-Fleet-Failover"), raw), (200, "1", success.body))
        self.assertTrue({"authorization", "chatgpt-account-id", "account-id"}.isdisjoint(self.calls[1].headers))

    def test_public_served_model_omits_provider_prefix_even_when_upstream_echoes_it(self):
        success = completed(GEMINI_ROUTE)
        status, _, raw = self.post(request_body(), fault(503, "overloaded"), success)
        self.assert_routes(GPT, GEMINI_ROUTE)
        self.assertEqual((status, raw), (200, success.body))
        receipt, = failover.recent_receipts()
        self.assertEqual((receipt["outcome"], receipt["served_model"]), ("fallback_ok", GEMINI))


if __name__ == "__main__":
    unittest.main()
