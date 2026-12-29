import base64
import http.client
import io
import json
import pathlib
import random
import sys
import tempfile
import unittest
from email.message import Message
from unittest import mock

from PIL import Image

BACKEND = pathlib.Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))

import fandai_upload_guard as guard
import gateway_proxy_engine as gw
import model_failover as failover


def _make_png_b64(w: int = 1600, h: int = 1200, seed: int = 11) -> str:
    rng = random.Random(seed)
    raw = bytes(rng.getrandbits(8) for _ in range(w * h * 3 // 16))
    im = Image.frombytes("RGB", (w // 4, h // 4), raw).resize((w, h), Image.Resampling.BILINEAR)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _mock_resp(status: int, body: bytes, content_type: str = "application/json", headers: dict | None = None):
    r = mock.Mock()
    r.status = status
    r.reason = "OK" if status < 400 else "Error"
    hdrs = {"Content-Type": content_type, **(headers or {})}
    if content_type != "text/event-stream" and "Content-Length" not in hdrs:
        hdrs["Content-Length"] = str(len(body))
    r.getheaders.return_value = list(hdrs.items())
    r.getheader.side_effect = lambda k, default=None: next(
        (v for hk, v in hdrs.items() if hk.lower() == k.lower()), default
    )
    stream = io.BytesIO(body)
    r.read.side_effect = lambda n=-1: stream.read() if n == -1 else stream.read(n)
    r.read1.side_effect = lambda n=8192: stream.read(n)
    return r


def _make_guard_handler(path: str, body: bytes, method: str = "POST"):
    cls = guard.make_handler("upstream.invalid", 443)
    h = object.__new__(cls)
    h.command = method
    h.path = path
    h.request_version = "HTTP/1.1"
    h.requestline = f"{method} {path} HTTP/1.1"
    h.close_connection = False
    h.headers = Message()
    h.headers["Content-Type"] = "application/json"
    h.headers["Content-Length"] = str(len(body))
    h.rfile = io.BytesIO(body)
    h.wfile = io.BytesIO()
    h.client_address = ("127.0.0.1", 55555)
    return h


class UploadAndFailoverRefactorTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(failover, "DIRECT_ROUTE_ONLY", False))
        route_state = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())) / "health.json"
        self.enterContext(mock.patch.object(guard, "ROUTE_STATE_FILE", route_state))
        self.enterContext(mock.patch.object(guard, "_ROUTE_HEALTH", {}))

    def test_qinglan_usage_sanitizer_fixes_inflated_sse_and_preserves_normal_usage(self) -> None:
        # ~100KB request (~30k real tokens) vs Qinglan's buggy 875,858 input_tokens
        req_body = json.dumps({"model": "gemini-4-neon", "input": "hello world " * 8500}).encode("utf-8")
        est, upper = guard.estimate_request_token_bounds(req_body)
        self.assertLess(est, 40_000)
        self.assertGreater(est, 20_000)

        inflated_sse = (
            b'event: response.completed\n'
            b'data: {"type":"response.completed","response":{"id":"msg_1","status":"completed",'
            b'"usage":{"input_tokens":875858,"output_tokens":1694,"total_tokens":877552}}}\n\n'
        )
        conn = mock.Mock()
        conn._fleet_reused = False
        conn.getresponse.return_value = _mock_resp(200, inflated_sse, "text/event-stream")
        h = _make_guard_handler("/qinglan/v1/responses", req_body)
        with mock.patch.object(guard, "_open_fixed_upstream", return_value=(conn, False)) as opener, \
             mock.patch.object(guard, "_STATS", guard._STATS.copy()):
            h.do_POST()
        # Must route to qinglanapi.top and strip /qinglan prefix
        self.assertEqual(opener.call_args.args[0], guard.QINGLAN_HOST)
        self.assertEqual(conn.request.call_args.args[1], "/v1/responses")
        raw_out = h.wfile.getvalue().decode("utf-8", errors="replace")
        self.assertNotIn("875858", raw_out)
        self.assertIn(f'"input_tokens":{est}', raw_out)
        self.assertIn(f'"total_tokens":{est + 1694}', raw_out)

        # Normal usage must pass through untouched
        normal_frame = (
            b'data: {"type":"response.completed","response":{"usage":{"input_tokens":34605,"output_tokens":721,"total_tokens":35326}}}'
        )
        out_frame, changed = guard.sanitize_sse_frame_usage(normal_frame, est, upper)
        self.assertFalse(changed)
        self.assertEqual(out_frame, normal_frame)

    def test_prompt_cache_stability_when_appending_new_images(self) -> None:
        img1 = _make_png_b64(1400, 1000, seed=1)
        img2 = _make_png_b64(1400, 1000, seed=2)
        img3 = _make_png_b64(1400, 1000, seed=3)
        img4 = _make_png_b64(1400, 1000, seed=4)

        def build(imgs):
            return json.dumps({
                "model": "gemini-4-neon",
                "messages": [
                    {"role": "user", "content": [{"type": "image_url", "image_url": {"url": f"data:image/png;base64,{x}"}}]}
                    for x in imgs
                ],
            }).encode("utf-8")

        with mock.patch.object(guard, "COMPACT_THRESHOLD_BYTES", 50_000), \
             mock.patch.object(guard, "TARGET_NORMAL_BYTES", 5_000_000), \
             mock.patch.object(guard, "SINGLE_IMG_REENCODE_BYTES", 10_000):
            out3, _ = guard.optimize_request_body(build([img1, img2, img3]), aggressive=False)
            out4, _ = guard.optimize_request_body(build([img1, img2, img3, img4]), aggressive=False)
        p3 = json.loads(out3)["messages"]
        p4 = json.loads(out4)["messages"]
        # Turn 0 image bytes MUST stay identical after turn 3 is added (Prompt Cache preserved!)
        self.assertEqual(p3[0]["content"][0]["image_url"]["url"], p4[0]["content"][0]["image_url"]["url"])

    def test_quota_429_returns_immediately_without_wasting_retries(self) -> None:
        body_429 = b'{"error":{"code":"subscription_quota_exceeded","message":"subscription 5h quota exhausted (resets at 2026-11-28T05:00:00Z)"}}'
        conn = mock.Mock()
        conn._fleet_reused = False
        conn.getresponse.return_value = _mock_resp(429, body_429)
        h = _make_guard_handler("/agy/v1/chat/completions", b'{"model":"gemini-4-neon","messages":[]}')
        stats = guard._STATS.copy()
        with mock.patch.object(guard, "_open_fixed_upstream", return_value=(conn, True)), \
             mock.patch.object(guard, "_STATS", stats):
            h.do_POST()
        self.assertEqual(conn.request.call_count, 1)
        self.assertIn(body_429, h.wfile.getvalue())
        self.assertEqual(stats["retries_transient"], 0)

    def test_route_health_circuit_breaker_switches_after_consecutive_failures(self) -> None:
        with mock.patch.object(guard, "_ROUTE_HEALTH", {}):
            self.assertTrue(guard._pick_prefer_direct("example.invalid", True))
            guard._route_record("example.invalid", True, False, "SSLEOFError")
            self.assertTrue(guard._pick_prefer_direct("example.invalid", True))
            guard._route_record("example.invalid", True, False, "SSLEOFError")
            self.assertFalse(guard._pick_prefer_direct("example.invalid", True))
            guard._route_record("example.invalid", True, True)
            self.assertTrue(guard._pick_prefer_direct("example.invalid", True))

    def test_sse_honest_completion_vs_truncation(self) -> None:
        # Case 1: finish_reason=stop without [DONE] -> append [DONE]
        body_finished = b'data: {"choices":[{"delta":{"content":"hi"},"finish_reason":"stop"}]}\n\n'
        conn1 = mock.Mock()
        conn1._fleet_reused = False
        conn1.getresponse.return_value = _mock_resp(200, body_finished, "text/event-stream")
        h1 = _make_guard_handler("/agy/v1/chat/completions", b'{"model":"gemini-4-neon"}')
        st1 = guard._STATS.copy()
        with mock.patch.object(guard, "_open_fixed_upstream", return_value=(conn1, True)), \
             mock.patch.object(guard, "_STATS", st1):
            h1.do_POST()
        self.assertIn(b"data: [DONE]", h1.wfile.getvalue())
        self.assertEqual(st1["stream_patched"], 1)

        # Case 2: mid-stream cut without finish_reason -> do NOT forge [DONE]
        body_cut = b'data: {"choices":[{"delta":{"content":"half"},"finish_reason":null}]}\n\n'
        conn2 = mock.Mock()
        conn2._fleet_reused = False
        conn2.getresponse.return_value = _mock_resp(200, body_cut, "text/event-stream")
        h2 = _make_guard_handler("/agy/v1/chat/completions", b'{"model":"gemini-4-neon"}')
        st2 = guard._STATS.copy()
        with mock.patch.object(guard, "_open_fixed_upstream", return_value=(conn2, True)), \
             mock.patch.object(guard, "_STATS", st2):
            h2.do_POST()
        self.assertNotIn(b"data: [DONE]", h2.wfile.getvalue())
        self.assertEqual(st2["stream_truncated"], 1)

    def test_adapt_fallback_body_for_deepseek_strips_media_and_unsupported_tools(self) -> None:
        req = {
            "model": "ccs-gemini/gemini-4-neon",
            "reasoning": {"effort": "xhigh"},
            "tools": [
                {"type": "function", "name": "read_file"},
                {"type": "custom", "name": "apply_patch"},
                {"type": "custom", "name": "exec"},
            ],
            "input": [{
                "type": "message",
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "analyze"},
                    {"type": "input_image", "image_url": "data:image/png;base64,AAA"},
                    {"type": "input_file", "filename": "report.pdf", "file_data": "JVBERi0="},
                ],
            }],
        }
        cand = {"provider": "deepseek", "effort": "high", "strip_images": True}
        adapted = failover._adapt_fallback_body(req, cand)
        self.assertEqual(adapted["reasoning"]["effort"], "high")
        self.assertEqual([t["name"] for t in adapted["tools"]], ["read_file", "apply_patch"])
        parts = adapted["input"][0]["content"]
        self.assertEqual([p["type"] for p in parts], ["input_text", "input_text", "input_text"])
        self.assertIn("report.pdf", parts[2]["text"])

    def test_four_hop_failover_chain_fandai_qinglan_chatgpt_deepseek(self) -> None:
        sent_models = []
        policy_doc = {
            "fallback_chains": {
                "ccs-gemini/gemini-4-neon": [
                    {"provider": failover.QINGLAN_PROVIDER_ID, "wire_model": "ccs-gemini-2/gemini-4-neon", "model": "gemini-4-neon"},
                    {"provider": "gpt-official", "wire_model": "ccs-gpt/gpt-6.2-sol", "model": "gpt-6.2-sol", "transport": "oauth_pool"},
                    {"provider": "deepseek", "wire_model": "ccs-deepseek/deepseek-v4-pro", "model": "deepseek-v4-pro", "effort": "high", "strip_images": True},
                ]
            }
        }
        live_state = {
            "mode": "proxy",
            "attached": True,
            "proxy_route": "fandai",
            "stack": {
                "enabled": True,
                "members": ["fandai", failover.QINGLAN_PROVIDER_ID, "gpt-official", "deepseek"],
            },
        }
        body = json.dumps({
            "model": "ccs-gemini/gemini-4-neon",
            "reasoning": {"effort": "high"},
            "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "ping"}]}],
            "stream": True,
        }).encode("utf-8")

        class FakeConn:
            def __init__(self):
                self.sock = None
                self._reply = None
            def connect(self):
                pass
            def request(self, method, path, body=b"", headers=None):
                m = json.loads(body).get("model")
                sent_models.append(m)
                if m == "ccs-gemini/gemini-4-neon":
                    self._reply = _mock_resp(429, b'{"error":{"code":"subscription_quota_exceeded","message":"subscription 5h quota exhausted"}}')
                elif m == "ccs-gemini-2/gemini-4-neon":
                    self._reply = _mock_resp(502, b'{"error":{"message":"qinglan temporary 502"}}')
                elif m == "ccs-deepseek/deepseek-v4-pro":
                    sse = b'event: response.completed\ndata: {"type":"response.completed","response":{"id":"r_ds","model":"deepseek-v4-pro","status":"completed","output":[{"type":"message","content":[{"type":"output_text","text":"OK"}]}]}}\n\n'
                    self._reply = _mock_resp(200, sse, "text/event-stream")
            def getresponse(self):
                return self._reply
            def close(self):
                pass

        h = mock.Mock()
        h.path = "/codex/v1/responses"
        h.headers = Message()
        h.headers["Content-Type"] = "application/json"
        h.headers["Content-Length"] = str(len(body))
        h.rfile = io.BytesIO(body)
        h.wfile = io.BytesIO()
        h.connection = mock.Mock()
        h.close_connection = False

        def fake_oauth_pool(handler, b, wire, sk, **kw):
            sent_models.append(wire)
            return False, 429, b'{"error":{"type":"usage_limit_reached"}}'

        with tempfile.TemporaryDirectory() as td:
            pol = pathlib.Path(td) / "model-failover.json"
            pol.write_text(json.dumps(policy_doc))
            rec = pathlib.Path(td) / "receipts.sqlite"
            with mock.patch.object(failover, "POLICY", pol), \
                 mock.patch.object(failover, "RECEIPTS", rec), \
                 mock.patch.object(failover, "COOLDOWN", {}), \
                 mock.patch.object(failover, "SESSION_TARGETS", {}), \
                 mock.patch.object(failover, "codex_proxy_state", return_value=live_state), \
                 mock.patch.object(failover, "pinned_providers", return_value={"fandai", failover.QINGLAN_PROVIDER_ID, "gpt-official", "deepseek"}), \
                 mock.patch.object(failover, "desktop_connection", side_effect=lambda p, t, hdrs: (FakeConn(), "/v1/responses", hdrs)), \
                 mock.patch.object(failover, "_proxy_via_chatgpt_oauth_pool", side_effect=fake_oauth_pool):
                failover.proxy(h, desktop=True)

        self.assertEqual(
            sent_models,
            [
                "ccs-gemini/gemini-4-neon",
                "ccs-gemini-2/gemini-4-neon",
                "ccs-gpt/gpt-6.2-sol",
                "ccs-deepseek/deepseek-v4-pro",
            ],
        )
        h.send_response.assert_called_with(200)

    def test_compact_retries_on_max_output_tokens_with_lower_reasoning_and_higher_budget(self) -> None:
        seen_payloads = []
        body = json.dumps({
            "model": "ccs-gemini-2/gemini-4-neon",
            "reasoning": {"effort": "xhigh"},
            "instructions": "Compact conversation",
            "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hello"}]}],
        }).encode("utf-8")

        def fake_post(provider, out_path, payload, req_headers, timeout=120):
            seen_payloads.append((provider, out_path, json.loads(json.dumps(payload))))
            if len(seen_payloads) == 1:
                return 200, [("Content-Type", "application/json")], json.dumps({
                    "id": "cmp_1",
                    "status": "incomplete",
                    "incomplete_details": {"reason": "max_output_tokens"},
                    "output": [],
                }).encode("utf-8")
            return 200, [("Content-Type", "application/json")], json.dumps({
                "id": "cmp_2",
                "object": "response.compaction",
                "status": "completed",
                "output": [{"type": "compaction", "encrypted_content": "ok"}],
            }).encode("utf-8")

        h = mock.Mock()
        h.path = "/codex/v1/responses/compact"
        h.headers = Message()
        h.headers["Content-Type"] = "application/json"
        h.headers["Content-Length"] = str(len(body))
        h.rfile = io.BytesIO(body)
        h.wfile = io.BytesIO()
        h.connection = mock.Mock()
        h.close_connection = False

        live_state = {
            "mode": "proxy",
            "attached": True,
            "proxy_route": "fandai",
            "stack": {"enabled": True, "members": [failover.QINGLAN_PROVIDER_ID]},
        }
        with mock.patch.object(failover, "codex_proxy_state", return_value=live_state), \
             mock.patch.object(failover, "_post_compact_once", side_effect=fake_post):
            failover.codex_auxiliary(h)

        self.assertEqual(len(seen_payloads), 2)
        self.assertEqual(seen_payloads[0][2]["reasoning"]["effort"], "xhigh")
        self.assertEqual(seen_payloads[1][2]["reasoning"]["effort"], "low")
        self.assertGreaterEqual(seen_payloads[1][2]["max_output_tokens"], 32768)
        out = json.loads(h.wfile.getvalue().decode("utf-8"))
        self.assertEqual(out["status"], "completed")

    def test_sse_incomplete_max_output_tokens_empty_output_retries_cleanly(self) -> None:
        seen = []
        body = json.dumps({
            "model": "ccs-gemini-2/gemini-4-neon",
            "reasoning": {"effort": "xhigh"},
            "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "summarize"}]}],
            "stream": True,
        }).encode("utf-8")

        class FakeConn:
            def __init__(self):
                self.sock = None
                self._reply = None
            def connect(self):
                pass
            def request(self, method, path, body=b"", headers=None):
                payload = json.loads(body)
                seen.append(payload)
                if len(seen) == 1:
                    sse = (
                        b'event: response.incomplete\n'
                        b'data: {"type":"response.incomplete","response":{"id":"r1","status":"incomplete",'
                        b'"incomplete_details":{"reason":"max_output_tokens"},"output":[]}}\n\n'
                    )
                    self._reply = _mock_resp(200, sse, "text/event-stream")
                else:
                    sse = (
                        b'event: response.completed\n'
                        b'data: {"type":"response.completed","response":{"id":"r2","model":"gemini-4-neon","status":"completed",'
                        b'"output":[{"type":"message","content":[{"type":"output_text","text":"DONE"}]}]}}\n\n'
                    )
                    self._reply = _mock_resp(200, sse, "text/event-stream")
            def getresponse(self):
                return self._reply
            def close(self):
                pass

        h = mock.Mock()
        h.path = "/codex/v1/responses"
        h.headers = Message()
        h.headers["Content-Type"] = "application/json"
        h.headers["Content-Length"] = str(len(body))
        h.rfile = io.BytesIO(body)
        h.wfile = io.BytesIO()
        h.connection = mock.Mock()
        h.close_connection = False

        live_state = {
            "mode": "proxy",
            "attached": True,
            "proxy_route": "fandai",
            "stack": {"enabled": True, "members": [failover.QINGLAN_PROVIDER_ID]},
        }
        with tempfile.TemporaryDirectory() as td:
            pol = pathlib.Path(td) / "model-failover.json"
            pol.write_text(json.dumps({"fallback_chains": {}}))
            rec = pathlib.Path(td) / "receipts.sqlite"
            with mock.patch.object(failover, "POLICY", pol), \
                 mock.patch.object(failover, "RECEIPTS", rec), \
                 mock.patch.object(failover, "COOLDOWN", {}), \
                 mock.patch.object(failover, "SESSION_TARGETS", {}), \
                 mock.patch.object(failover, "DESKTOP_TRANSIENT_BACKOFF", (0.0,)), \
                 mock.patch.object(failover, "codex_proxy_state", return_value=live_state), \
                 mock.patch.object(failover, "pinned_providers", return_value={failover.QINGLAN_PROVIDER_ID}), \
                 mock.patch.object(failover, "desktop_connection", side_effect=lambda p, t, hdrs: (FakeConn(), "/v1/responses", hdrs)):
                failover.proxy(h, desktop=True)

        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0]["reasoning"]["effort"], "xhigh")
        self.assertEqual(seen[1]["reasoning"]["effort"], "low")
        self.assertIn(b"DONE", h.wfile.getvalue())

    def test_upload_guard_recovers_finish_reason_inside_incomplete_read_partial(self) -> None:
        partial = b'data: {"choices":[{"delta":{"content":"done"},"finish_reason":"stop"}]}\n\n'
        r = mock.Mock()
        r.status = 200
        r.reason = "OK"
        hdrs = {"Content-Type": "text/event-stream"}
        r.getheaders.return_value = list(hdrs.items())
        r.getheader.side_effect = lambda k, default=None: next(
            (v for hk, v in hdrs.items() if hk.lower() == k.lower()), default
        )
        r.read1.side_effect = [http.client.IncompleteRead(partial, expected=len(partial) + 10)]
        conn = mock.Mock()
        conn._fleet_reused = False
        conn.getresponse.return_value = r
        h = _make_guard_handler("/agy/v1/chat/completions", b'{"model":"gemini-4-neon"}')
        st = guard._STATS.copy()
        with mock.patch.object(guard, "_open_fixed_upstream", return_value=(conn, False)), \
             mock.patch.object(guard, "_STATS", st):
            h.do_POST()
        raw_out = h.wfile.getvalue()
        self.assertIn(b"data: [DONE]", raw_out)
        self.assertIn(b"0\r\n\r\n", raw_out)
        self.assertEqual(st["stream_patched"], 1)
        self.assertEqual(st["stream_truncated"], 0)

    def test_upload_guard_preserves_408_without_replay(self) -> None:
        with mock.patch.object(guard, "_ROUTE_HEALTH", {}):
            guard._route_record("example.invalid", True, False, "ConnectionRefusedError")
            guard._route_record("example.invalid", True, False, "ConnectionRefusedError")
            first_cool = guard._ROUTE_HEALTH[("example.invalid", True)]["cooldown_until"]
            guard._route_record("example.invalid", True, False, "ConnectionRefusedError")
            second_cool = guard._ROUTE_HEALTH[("example.invalid", True)]["cooldown_until"]
            self.assertGreater(second_cool, first_cool)

        conn_408 = mock.Mock()
        conn_408._fleet_reused = False
        conn_408.getresponse.return_value = _mock_resp(
            408, b'{"error":{"code":"body_timeout","message":"timed out while reading the request body"}}'
        )
        conn_ok = mock.Mock()
        conn_ok._fleet_reused = False
        conn_ok.getresponse.return_value = _mock_resp(200, b'{"id":"ok"}')
        h = _make_guard_handler("/agy/v1/chat/completions", b'{"model":"gemini-4-neon"}')
        st = guard._STATS.copy()
        with mock.patch.object(
            guard, "_open_fixed_upstream", side_effect=[(conn_408, True), (conn_ok, False)]
        ) as opener, mock.patch.object(guard, "_STATS", st):
            h.do_POST()
        self.assertEqual(opener.call_count, 1)
        self.assertEqual(conn_408.request.call_count, 1)
        conn_ok.request.assert_not_called()
        self.assertIn(b'body_timeout', h.wfile.getvalue())
        self.assertEqual(st["retries_408"], 0)

    def test_failover_clears_client_timeout_forces_identity_and_labels_disconnect_side(self) -> None:
        body = json.dumps({
            "model": "ccs-gemini/gemini-4-hydrogen",
            "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]}],
            "stream": True,
        }).encode("utf-8")

        r = mock.Mock()
        r.status = 200
        r.reason = "OK"
        hdrs = {"Content-Type": "text/event-stream"}
        r.getheaders.return_value = list(hdrs.items())
        r.getheader.side_effect = lambda k, default=None: next(
            (v for hk, v in hdrs.items() if hk.lower() == k.lower()), default
        )
        delta = b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"hel"}\n\n'
        r.read1.side_effect = [delta, http.client.IncompleteRead(b"", expected=100)]

        class FakeConn:
            def __init__(self):
                self.sock = mock.Mock()
            def connect(self):
                pass
            def request(self, method, path, body=b"", headers=None):
                self.seen_headers = headers
            def getresponse(self):
                return r
            def close(self):
                pass

        fake_conn = FakeConn()
        h = mock.Mock()
        h.path = "/codex/v1/responses"
        h.headers = Message()
        h.headers["Content-Type"] = "application/json"
        h.headers["Content-Length"] = str(len(body))
        h.headers["Accept-Encoding"] = "gzip, zstd"
        h.rfile = io.BytesIO(body)
        h.wfile = io.BytesIO()
        h.connection = mock.Mock()
        h.close_connection = False

        live_state = {
            "mode": "proxy",
            "attached": True,
            "proxy_route": "fandai",
            "stack": {"enabled": True, "members": ["fandai"]},
        }
        with tempfile.TemporaryDirectory() as td:
            pol = pathlib.Path(td) / "model-failover.json"
            pol.write_text(json.dumps({"fallback_chains": {}}))
            rec = pathlib.Path(td) / "receipts.sqlite"
            with mock.patch.object(failover, "POLICY", pol), \
                 mock.patch.object(failover, "RECEIPTS", rec), \
                 mock.patch.object(failover, "COOLDOWN", {}), \
                 mock.patch.object(failover, "SESSION_TARGETS", {}), \
                 mock.patch.object(failover, "codex_proxy_state", return_value=live_state), \
                 mock.patch.object(failover, "pinned_providers", return_value={"fandai"}), \
                 mock.patch.object(failover, "desktop_connection", side_effect=lambda p, t, hdrs: (fake_conn, "/v1/responses", hdrs)):
                failover.proxy(h, desktop=True)
            receipts = failover.recent_receipts() if False else [
                json.loads(row[0]) for row in failover.sqlite3.connect(rec).execute("SELECT payload FROM receipts")
            ]

        # Client connection timeout must be set to 60 for desktop body read, then cleared to None
        self.assertEqual(h.connection.settimeout.call_args_list, [mock.call(60), mock.call(None)])
        self.assertEqual(fake_conn.seen_headers["Accept-Encoding"], "identity")
        self.assertEqual(receipts[0]["outcome"], "stream_interrupted")
        self.assertEqual(receipts[0]["attempts"][0]["reason"], "upstream_stream_error:IncompleteRead")

    def test_gateway_error_json_closes_keepalive_socket(self) -> None:
        h = object.__new__(gw.GatewayEngineHandler)
        h.request_version = "HTTP/1.1"
        h.close_connection = False
        h._headers_buffer = []
        h.wfile = io.BytesIO()
        h.send_response = mock.Mock()
        sent_hdrs = []
        h.send_header = lambda k, v: sent_hdrs.append((k, v))
        h.end_headers = mock.Mock()
        h._send_json(502, {"error": {"message": "fail"}})
        self.assertTrue(h.close_connection)
        self.assertIn(("Connection", "close"), sent_hdrs)

    def test_sse_completed_status_incomplete_reasoning_only_with_backups_retries_low_effort(self) -> None:
        seen = []
        body = json.dumps({
            "model": "ccs-gemini/gemini-4-hydrogen",
            "reasoning": {"effort": "high"},
            "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "compact"}]}],
            "stream": True,
        }).encode("utf-8")

        class FakeConn:
            def __init__(self):
                self.sock = None
                self._reply = None
            def connect(self):
                pass
            def request(self, method, path, body=b"", headers=None):
                payload = json.loads(body)
                seen.append(payload)
                if len(seen) == 1:
                    sse = (
                        b'event: response.created\ndata: {"type":"response.created","response":{"id":"r1","status":"in_progress","output":[]}}\n\n'
                        b'event: response.output_item.added\ndata: {"type":"response.output_item.added","output_index":0,"item":{"id":"rs1","type":"reasoning","status":"in_progress","summary":[]}}\n\n'
                        b'event: response.reasoning_summary_text.delta\ndata: {"type":"response.reasoning_summary_text.delta","delta":"thinking..."}\n\n'
                        b'event: response.output_item.done\ndata: {"type":"response.output_item.done","output_index":0,"item":{"id":"rs1","type":"reasoning","summary":[{"type":"summary_text","text":"thinking..."}]}}\n\n'
                        b'event: response.completed\ndata: {"type":"response.completed","response":{"id":"r1","model":"gemini-4-hydrogen","status":"incomplete","output":[{"id":"rs1","type":"reasoning","summary":[{"type":"summary_text","text":"thinking..."}]}],"incomplete_details":{"reason":"max_output_tokens"}}}\n\n'
                    )
                    self._reply = _mock_resp(200, sse, "text/event-stream")
                else:
                    sse = (
                        b'event: response.completed\n'
                        b'data: {"type":"response.completed","response":{"id":"r2","model":"gemini-4-hydrogen","status":"completed",'
                        b'"output":[{"type":"message","content":[{"type":"output_text","text":"COMPACTED_OK"}]}]}}\n\n'
                    )
                    self._reply = _mock_resp(200, sse, "text/event-stream")
            def getresponse(self):
                return self._reply
            def close(self):
                pass

        policy_doc = {
            "fallback_chains": {
                "ccs-gemini/gemini-4-hydrogen": [
                    {"provider": failover.QINGLAN_PROVIDER_ID, "wire_model": "ccs-gemini-2/gemini-4-hydrogen", "model": "gemini-4-hydrogen"},
                ]
            }
        }
        live_state = {
            "mode": "proxy",
            "attached": True,
            "proxy_route": "fandai",
            "stack": {"enabled": True, "members": ["fandai", failover.QINGLAN_PROVIDER_ID]},
        }
        h = mock.Mock()
        h.path = "/codex/v1/responses"
        h.headers = Message()
        h.headers["Content-Type"] = "application/json"
        h.headers["Content-Length"] = str(len(body))
        h.rfile = io.BytesIO(body)
        h.wfile = io.BytesIO()
        h.connection = mock.Mock()
        h.close_connection = False

        with tempfile.TemporaryDirectory() as td:
            pol = pathlib.Path(td) / "model-failover.json"
            pol.write_text(json.dumps(policy_doc))
            rec = pathlib.Path(td) / "receipts.sqlite"
            with mock.patch.object(failover, "POLICY", pol), \
                 mock.patch.object(failover, "RECEIPTS", rec), \
                 mock.patch.object(failover, "COOLDOWN", {}), \
                 mock.patch.object(failover, "SESSION_TARGETS", {}), \
                 mock.patch.object(failover, "DESKTOP_TRANSIENT_BACKOFF", (0.0,)), \
                 mock.patch.object(failover, "codex_proxy_state", return_value=live_state), \
                 mock.patch.object(failover, "pinned_providers", return_value={"fandai", failover.QINGLAN_PROVIDER_ID}), \
                 mock.patch.object(failover, "desktop_connection", side_effect=lambda p, t, hdrs: (FakeConn(), "/v1/responses", hdrs)):
                failover.proxy(h, desktop=True)

        self.assertEqual([s["model"] for s in seen], ["ccs-gemini/gemini-4-hydrogen", "ccs-gemini/gemini-4-hydrogen"])
        self.assertEqual(seen[0]["reasoning"]["effort"], "high")
        self.assertEqual(seen[1]["reasoning"]["effort"], "low")
        self.assertGreaterEqual(seen[1]["max_output_tokens"], 32768)
        out = h.wfile.getvalue()
        self.assertIn(b"COMPACTED_OK", out)
        self.assertNotIn(b'"reason":"max_output_tokens"', out)

    def test_upload_guard_returns_unknown_delivery_after_remote_disconnect(self) -> None:
        direct_calls = self._disconnect_after_submission(0, 0)
        self.assertEqual(direct_calls, [True])
        self.assertEqual(self._disconnect_after_submission(1, 0), [True])
        self.assertEqual(self._disconnect_after_submission(2, 0), [False])
        self.assertEqual(self._disconnect_after_submission(2, 2), [True])
        self.assertEqual(self._disconnect_after_submission(2, 0, recovered=True), [True])

    def _disconnect_after_submission(self, direct_failures, proxy_failures, recovered=False):
        conn_stale = mock.Mock()
        conn_stale._fleet_reused = True
        conn_stale.getresponse.side_effect = http.client.RemoteDisconnected("stale keepalive")
        conn_ok = mock.Mock()
        conn_ok._fleet_reused = False
        conn_ok.getresponse.return_value = _mock_resp(200, b'{"ok":true}')
        h = _make_guard_handler("/agy/v1/chat/completions", b'{"model":"gemini-4-neon"}')
        st = guard._STATS.copy()
        direct_calls = []

        def opener(host, port, *, prefer_direct=True, timeout=84.0):
            direct_calls.append(prefer_direct)
            return (conn_stale if len(direct_calls) == 1 else conn_ok), prefer_direct

        with mock.patch.object(guard, "_ROUTE_HEALTH", {}), \
             mock.patch.object(guard, "_open_fixed_upstream", side_effect=opener), \
             mock.patch.object(guard, "_STATS", st), \
             mock.patch.object(guard.time, "sleep"):
            for direct, count in ((True, direct_failures), (False, proxy_failures)):
                for _ in range(count):
                    guard._route_record("upstream.invalid", direct, False, "ConnectionRefusedError")
            if recovered:
                guard._route_record("upstream.invalid", True, True)
            h.do_POST()
        self.assertIn(b"delivery_unknown", h.wfile.getvalue())
        self.assertEqual(len(direct_calls), 1)
        conn_stale.request.assert_called_once()
        conn_ok.request.assert_not_called()
        self.assertEqual(st["gemini_inflight"], 0)
        return direct_calls

    def test_upload_guard_gemini_native_finish_reason_and_client_disconnect(self) -> None:
        gem_sse = b'data: {"candidates":[{"content":{"parts":[{"text":"ok"}]},"finishReason":"STOP"}]}\n\n'
        conn = mock.Mock()
        conn._fleet_reused = False
        conn.getresponse.return_value = _mock_resp(200, gem_sse, "text/event-stream")
        h = _make_guard_handler("/agy/v1beta/models/gemini-4-neon:streamGenerateContent?alt=sse", b'{"contents":[]}')
        st = guard._STATS.copy()
        with mock.patch.object(guard, "_open_fixed_upstream", return_value=(conn, False)), \
             mock.patch.object(guard, "_STATS", st):
            h.do_POST()
        raw = h.wfile.getvalue()
        self.assertIn(b"0\r\n\r\n", raw)
        self.assertNotIn(b"data: [DONE]", raw)
        self.assertEqual(st["stream_truncated"], 0)

        # Client BrokenPipeError must not falsely count as stream_truncated
        body_mid = b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
        conn2 = mock.Mock()
        conn2._fleet_reused = False
        conn2.getresponse.return_value = _mock_resp(200, body_mid, "text/event-stream")
        h2 = _make_guard_handler("/agy/v1/chat/completions", b'{"model":"gemini-4-neon"}')
        h2.wfile = mock.Mock()
        h2.wfile.write.side_effect = [None, BrokenPipeError("client closed")]
        st2 = guard._STATS.copy()
        with mock.patch.object(guard, "_open_fixed_upstream", return_value=(conn2, False)), \
             mock.patch.object(guard, "_STATS", st2):
            h2.do_POST()
        self.assertEqual(st2["stream_truncated"], 0)

    def test_qinglan_400_wrapped_429_resource_exhausted_fails_over(self) -> None:
        wrapped_400 = (
            b'{"error":{"code":"server_error","message":"Upstream rejected the request content '
            b'(usually a phrase in the system prompt); this is not a quota or rate limit and retrying '
            b'the same request fails again: upstream 429 RESOURCE_EXHAUSTED: Resource has been exhausted."}}'
        )
        self.assertEqual(failover.error_kind(400, wrapped_400, provider=failover.QINGLAN_PROVIDER_ID), "rate_limit")
        self.assertEqual(failover.error_kind(400, b'{"error":{"code":"invalid_request","message":"bad field"}}'), "")

        sent_models = []
        policy_doc = {
            "fallback_chains": {
                "ccs-gemini/gemini-4-hydrogen": [
                    {"provider": failover.QINGLAN_PROVIDER_ID, "wire_model": "ccs-gemini-2/gemini-4-hydrogen", "model": "gemini-4-hydrogen"},
                    {"provider": "deepseek", "wire_model": "ccs-deepseek/deepseek-v4-pro", "model": "deepseek-v4-pro", "effort": "high", "strip_images": True},
                ]
            }
        }
        live_state = {
            "mode": "proxy",
            "attached": True,
            "proxy_route": "fandai",
            "stack": {"enabled": True, "members": ["fandai", failover.QINGLAN_PROVIDER_ID, "deepseek"]},
        }
        body = json.dumps({
            "model": "ccs-gemini/gemini-4-hydrogen",
            "reasoning": {"effort": "high"},
            "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "ping"}]}],
            "stream": True,
        }).encode("utf-8")

        class FakeConn:
            def __init__(self):
                self.sock = None
                self._reply = None
            def connect(self):
                pass
            def request(self, method, path, body=b"", headers=None):
                m = json.loads(body).get("model")
                sent_models.append(m)
                if m == "ccs-gemini/gemini-4-hydrogen":
                    self._reply = _mock_resp(429, b'{"error":{"code":"subscription_quota_exceeded","message":"5h quota exhausted"}}')
                elif m == "ccs-gemini-2/gemini-4-hydrogen":
                    self._reply = _mock_resp(400, wrapped_400)
                elif m == "ccs-deepseek/deepseek-v4-pro":
                    sse = b'event: response.completed\ndata: {"type":"response.completed","response":{"id":"r_ds","model":"deepseek-v4-pro","status":"completed","output":[{"type":"message","content":[{"type":"output_text","text":"OK"}]}]}}\n\n'
                    self._reply = _mock_resp(200, sse, "text/event-stream")
            def getresponse(self):
                return self._reply
            def close(self):
                pass

        h = mock.Mock()
        h.path = "/codex/v1/responses"
        h.headers = Message()
        h.headers["Content-Type"] = "application/json"
        h.headers["Content-Length"] = str(len(body))
        h.rfile = io.BytesIO(body)
        h.wfile = io.BytesIO()
        h.connection = mock.Mock()
        h.close_connection = False

        with tempfile.TemporaryDirectory() as td:
            pol = pathlib.Path(td) / "model-failover.json"
            pol.write_text(json.dumps(policy_doc))
            rec = pathlib.Path(td) / "receipts.sqlite"
            with mock.patch.object(failover, "POLICY", pol), \
                 mock.patch.object(failover, "RECEIPTS", rec), \
                 mock.patch.object(failover, "COOLDOWN", {}), \
                 mock.patch.object(failover, "BREAKER_STATE", {}), \
                 mock.patch.object(failover, "_LOADED_BREAKER_KEYS", set()), \
                 mock.patch.object(failover, "SESSION_TARGETS", {}), \
                 mock.patch.object(failover, "codex_proxy_state", return_value=live_state), \
                 mock.patch.object(failover, "pinned_providers", return_value={"fandai", failover.QINGLAN_PROVIDER_ID, "deepseek"}), \
                 mock.patch.object(failover, "desktop_connection", side_effect=lambda p, t, hdrs: (FakeConn(), "/v1/responses", hdrs)):
                failover.proxy(h, desktop=True)

        self.assertEqual(sent_models, ["ccs-gemini/gemini-4-hydrogen", "ccs-gemini-2/gemini-4-hydrogen", "ccs-deepseek/deepseek-v4-pro"])
        self.assertIn(b"OK", h.wfile.getvalue())

    def test_persistent_provider_wide_quota_breaker_and_half_open_probe(self) -> None:
        import time as pytime

        policy_doc = {
            "fallback_chains": {
                "ccs-gemini/gemini-4-neon": [
                    {"provider": "deepseek", "wire_model": "ccs-deepseek/deepseek-v4-pro", "model": "deepseek-v4-pro", "effort": "high"},
                ],
                "ccs-gemini/gemini-4-hydrogen": [
                    {"provider": "deepseek", "wire_model": "ccs-deepseek/deepseek-v4-pro", "model": "deepseek-v4-pro", "effort": "high"},
                ],
            }
        }
        live_state = {
            "mode": "proxy",
            "attached": True,
            "proxy_route": "fandai",
            "stack": {"enabled": True, "members": ["fandai", "deepseek"]},
        }
        sent = []

        class FakeConn:
            def __init__(self):
                self.sock = None
                self._reply = None
            def connect(self):
                pass
            def request(self, method, path, body=b"", headers=None):
                m = json.loads(body).get("model")
                sent.append(m)
                if m.startswith("ccs-gemini/"):
                    self._reply = _mock_resp(429, b'{"error":{"code":"subscription_quota_exceeded","message":"subscription 5h quota exhausted (resets at 2099-01-01T00:00:00Z)"}}')
                else:
                    sse = b'event: response.completed\ndata: {"type":"response.completed","response":{"id":"r_ok","model":"deepseek-v4-pro","status":"completed","output":[{"type":"message","content":[{"type":"output_text","text":"BACKUP_OK"}]}]}}\n\n'
                    self._reply = _mock_resp(200, sse, "text/event-stream")
            def getresponse(self):
                return self._reply
            def close(self):
                pass

        def make_h(model_name: str):
            b = json.dumps({
                "model": model_name,
                "reasoning": {"effort": "medium"},
                "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]}],
                "stream": True,
            }).encode("utf-8")
            h = mock.Mock()
            h.path = "/codex/v1/responses"
            h.headers = Message()
            h.headers["Content-Type"] = "application/json"
            h.headers["Content-Length"] = str(len(b))
            h.rfile = io.BytesIO(b)
            h.wfile = io.BytesIO()
            h.connection = mock.Mock()
            h.close_connection = False
            return h

        with tempfile.TemporaryDirectory() as td:
            pol = pathlib.Path(td) / "model-failover.json"
            pol.write_text(json.dumps(policy_doc))
            rec = pathlib.Path(td) / "receipts.sqlite"
            with mock.patch.object(failover, "POLICY", pol), \
                 mock.patch.object(failover, "RECEIPTS", rec), \
                 mock.patch.object(failover, "COOLDOWN", {}), \
                 mock.patch.object(failover, "BREAKER_STATE", {}), \
                 mock.patch.object(failover, "_LOADED_BREAKER_KEYS", set()), \
                 mock.patch.object(failover, "SESSION_TARGETS", {}), \
                 mock.patch.object(failover, "codex_proxy_state", return_value=live_state), \
                 mock.patch.object(failover, "pinned_providers", return_value={"fandai", "deepseek"}), \
                 mock.patch.object(failover, "desktop_connection", side_effect=lambda p, t, hdrs: (FakeConn(), "/v1/responses", hdrs)):
                failover.proxy(make_h("ccs-gemini/gemini-4-neon"), desktop=True)
                self.assertEqual(sent, ["ccs-gemini/gemini-4-neon", "ccs-deepseek/deepseek-v4-pro"])
                snaps = failover.breaker_snapshot()
                self.assertTrue(any(s["domain"] == "desktop:fandai" and s["state"] == "open" for s in snaps))

                sent.clear()
                failover.COOLDOWN.clear()
                failover.BREAKER_STATE.clear()
                failover._LOADED_BREAKER_KEYS.clear()
                failover.proxy(make_h("ccs-gemini/gemini-4-hydrogen"), desktop=True)
                self.assertEqual(sent, ["ccs-deepseek/deepseek-v4-pro"])

                sent.clear()
                failover.COOLDOWN["desktop:fandai"] = pytime.monotonic() - 1
                with failover.LOCK:
                    self.assertTrue(failover._try_acquire_half_open_locked("desktop:fandai", pytime.monotonic()))
                    self.assertTrue(failover._is_domain_paused_locked("desktop:fandai", pytime.monotonic()))
                    self.assertFalse(failover._try_acquire_half_open_locked("desktop:fandai", pytime.monotonic()))
                failover.proxy(make_h("ccs-gemini/gemini-4-hydrogen"), desktop=True)
                self.assertEqual(sent, ["ccs-deepseek/deepseek-v4-pro"])

                failover._breaker_record_success("desktop:fandai")
                self.assertEqual(failover.breaker_snapshot(), [])

    def test_mid_stream_upstream_disconnect_trips_breaker_while_client_disconnect_does_not(self) -> None:
        body = json.dumps({
            "model": "ccs-gemini/gemini-4-hydrogen",
            "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]}],
            "stream": True,
        }).encode("utf-8")
        live_state = {
            "mode": "proxy",
            "attached": True,
            "proxy_route": "fandai",
            "stack": {"enabled": True, "members": ["fandai", "deepseek"]},
        }
        policy_doc = {
            "fallback_chains": {
                "ccs-gemini/gemini-4-hydrogen": [
                    {"provider": "deepseek", "wire_model": "ccs-deepseek/deepseek-v4-pro", "model": "deepseek-v4-pro", "effort": "high"},
                ]
            }
        }

        def make_conn(exc_on_read):
            r = mock.Mock()
            r.status = 200
            r.reason = "OK"
            hdrs = {"Content-Type": "text/event-stream"}
            r.getheaders.return_value = list(hdrs.items())
            r.getheader.side_effect = lambda k, default=None: next((v for hk, v in hdrs.items() if hk.lower() == k.lower()), default)
            delta = b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"x"}\n\n'
            r.read1.side_effect = [delta, exc_on_read] if exc_on_read else [delta, b""]
            c = mock.Mock()
            c.sock = mock.Mock()
            c.getresponse.return_value = r
            return c

        def make_h(broken_pipe: bool = False):
            h = mock.Mock()
            h.path = "/codex/v1/responses"
            h.headers = Message()
            h.headers["Content-Type"] = "application/json"
            h.headers["Content-Length"] = str(len(body))
            h.rfile = io.BytesIO(body)
            if broken_pipe:
                h.wfile = mock.Mock()
                h.wfile.write.side_effect = [BrokenPipeError("client gone")]
            else:
                h.wfile = io.BytesIO()
            h.connection = mock.Mock()
            h.close_connection = False
            return h

        with tempfile.TemporaryDirectory() as td:
            pol = pathlib.Path(td) / "model-failover.json"
            pol.write_text(json.dumps(policy_doc))
            rec = pathlib.Path(td) / "receipts.sqlite"
            with mock.patch.object(failover, "POLICY", pol), \
                 mock.patch.object(failover, "RECEIPTS", rec), \
                 mock.patch.object(failover, "COOLDOWN", {}), \
                 mock.patch.object(failover, "BREAKER_STATE", {}), \
                 mock.patch.object(failover, "_LOADED_BREAKER_KEYS", set()), \
                 mock.patch.object(failover, "SESSION_TARGETS", {}), \
                 mock.patch.object(failover, "codex_proxy_state", return_value=live_state), \
                 mock.patch.object(failover, "pinned_providers", return_value={"fandai", "deepseek"}):
                with mock.patch.object(failover, "desktop_connection", side_effect=lambda p, t, hdrs: (make_conn(None), "/v1/responses", hdrs)):
                    failover.proxy(make_h(broken_pipe=True), desktop=True)
                self.assertEqual(failover.breaker_snapshot(), [])

                with mock.patch.object(failover, "desktop_connection", side_effect=lambda p, t, hdrs: (make_conn(http.client.IncompleteRead(b"", 50)), "/v1/responses", hdrs)):
                    failover.proxy(make_h(), desktop=True)
                    failover.proxy(make_h(), desktop=True)
                snaps = failover.breaker_snapshot()
                self.assertTrue(any(s["domain"] == "desktop:fandai" and s["state"] == "open" and s["consecutive_failures"] >= 2 for s in snaps))

    def test_reasoning_prelude_and_sse_error_failover_before_commit(self) -> None:
        sse_reasoning_then_err = (
            b": keepalive\n\n"
            b'event: response.created\ndata: {"type":"response.created","response":{"id":"r1","status":"in_progress","output":[]}}\n\n'
            b'event: response.content_part.added\ndata: {"type":"response.content_part.added","part":{"type":"reasoning_text","text":""}}\n\n'
            b'event: response.reasoning_summary_text.delta\ndata: {"type":"response.reasoning_summary_text.delta","delta":"step 1"}\n\n'
            b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":""}\n\n'
            b'event: error\ndata: {"type":"error","error":{"code":"server_error","message":"upstream 429 RESOURCE_EXHAUSTED"}}\n\n'
        )
        r = _mock_resp(200, sse_reasoning_then_err, "text/event-stream")
        _, code = failover._sse_prelude(r, 10**12, {})
        self.assertEqual(code, "rate_limit_exceeded")

    def test_compact_encrypted_state_sticky_no_409_and_quota_skips_to_oauth_pool(self) -> None:
        import subprocess

        compact_body = {
            "model": "ccs-gemini/gemini-4-hydrogen",
            "reasoning": {"effort": "high"},
            "instructions": "Compact history",
            "input": [
                {"type": "compaction", "id": "cmp_prev", "encrypted_content": "opaque-ciphertext"},
                {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "continue"}]},
            ],
        }
        raw_json = json.dumps(compact_body).encode("utf-8")
        zstd_raw = subprocess.run(["/opt/homebrew/bin/zstd", "-c"], input=raw_json, capture_output=True, check=True).stdout

        h = mock.Mock()
        h.path = "/codex/v1/responses/compact"
        h.headers = Message()
        h.headers["Content-Type"] = "application/json"
        h.headers["Content-Encoding"] = "zstd"
        h.headers["Content-Length"] = str(len(zstd_raw))
        h.headers["Session-Id"] = "sess-compact-1"
        h.rfile = io.BytesIO(zstd_raw)
        h.wfile = io.BytesIO()
        h.connection = mock.Mock()
        h.close_connection = False

        seen_providers = []
        def fake_post(provider, out_path, payload, req_headers, timeout=120):
            seen_providers.append(provider)
            return 200, [("Content-Type", "application/json")], b'{"id":"cmp_ok","status":"completed","output":[]}'

        live_state = {
            "mode": "proxy",
            "attached": True,
            "proxy_route": "fandai",
            "stack": {"enabled": True, "members": ["fandai", "gpt-official", "deepseek"]},
        }
        sk = failover.continuity.thread_key(h.headers, "ccs-gemini/gemini-4-hydrogen", "high")
        with mock.patch.object(failover, "book_fail_fast_prefixes", return_value=()), \
             mock.patch.object(failover, "codex_proxy_state", return_value=live_state), \
             mock.patch.object(failover, "SESSION_TARGETS", {sk: ("ccs-gpt/gpt-6.2-sol", 10**12)}), \
             mock.patch.object(failover, "desktop_routes", return_value={("ccs-gemini/gemini-4-hydrogen", "high"): [{"provider": "gpt-official", "wire_model": "ccs-gpt/gpt-6.2-sol"}]}), \
             mock.patch.object(failover, "_post_compact_once", side_effect=fake_post):
            failover.codex_auxiliary(h)
        self.assertEqual(seen_providers, ["fandai"])
        self.assertIn(b'"cmp_ok"', h.wfile.getvalue())

        portable_raw = json.dumps({
            "model": "ccs-gemini/gemini-4-hydrogen",
            "reasoning": {"effort": "high"},
            "instructions": "Compact",
            "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]}],
        }).encode("utf-8")
        h2 = mock.Mock()
        h2.path = "/codex/v1/responses/compact"
        h2.headers = Message()
        h2.headers["Content-Type"] = "application/json"
        h2.headers["Content-Length"] = str(len(portable_raw))
        h2.rfile = io.BytesIO(portable_raw)
        h2.wfile = io.BytesIO()
        h2.connection = mock.Mock()
        h2.close_connection = False

        calls = []
        def fake_post_quota(provider, out_path, payload, req_headers, timeout=120):
            calls.append(("post", provider))
            return 429, [("Content-Type", "application/json")], b'{"error":{"code":"subscription_quota_exceeded","message":"5h quota exhausted"}}'

        def fake_oauth_compact(payload, wire_model, req_headers, timeout=90.0):
            calls.append(("oauth", wire_model))
            return 200, [("Content-Type", "application/json")], b'{"id":"cmp_oauth","status":"completed","output":[]}'

        policy_doc = {
            "fallback_chains": {
                "ccs-gemini/gemini-4-hydrogen": [
                    {"provider": "gpt-official", "wire_model": "ccs-gpt/gpt-6.2-sol", "model": "gpt-6.2-sol", "transport": "oauth_pool"},
                ]
            }
        }
        with tempfile.TemporaryDirectory() as td:
            pol = pathlib.Path(td) / "model-failover.json"
            pol.write_text(json.dumps(policy_doc))
            rec = pathlib.Path(td) / "receipts.sqlite"
            with mock.patch.object(failover, "POLICY", pol), \
                 mock.patch.object(failover, "RECEIPTS", rec), \
                 mock.patch.object(failover, "COOLDOWN", {}), \
                 mock.patch.object(failover, "BREAKER_STATE", {}), \
                 mock.patch.object(failover, "_LOADED_BREAKER_KEYS", set()), \
                 mock.patch.object(failover, "codex_proxy_state", return_value=live_state), \
                 mock.patch.object(failover, "_post_compact_once", side_effect=fake_post_quota), \
                 mock.patch.object(failover, "_compact_via_chatgpt_oauth_pool", side_effect=fake_oauth_compact):
                failover.codex_auxiliary(h2)
        self.assertEqual(calls, [("post", "fandai"), ("oauth", "ccs-gpt/gpt-6.2-sol")])
        self.assertIn(b'"cmp_oauth"', h2.wfile.getvalue())

    def test_gemini_schema_sanitization_strips_empty_enums_and_preserves_valid_tools(self) -> None:
        dirty = {
            "model": "ccs-gemini/gemini-4-hydrogen",
            "tools": [
                {"type": "namespace", "name": "empty_ns", "tools": []},
                {
                    "type": "function",
                    "name": "search",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "mode": {"type": "string", "enum": []},
                            "kind": {"type": "string", "enum": ["a", "b"]},
                        },
                    },
                },
            ],
        }
        cleaned, changed = failover.sanitize_gemini_request_body(dirty)
        self.assertTrue(changed)
        self.assertEqual(len(cleaned["tools"]), 1)
        props = cleaned["tools"][0]["parameters"]["properties"]
        self.assertNotIn("enum", props["mode"])
        self.assertEqual(props["kind"]["enum"], ["a", "b"])

        clean_req = {
            "model": "ccs-gemini/gemini-4-hydrogen",
            "tools": [{"type": "function", "name": "ping", "parameters": {"type": "object", "properties": {"q": {"type": "string"}}}}],
        }
        untouched, changed2 = failover.sanitize_gemini_request_body(clean_req)
        self.assertFalse(changed2)
        self.assertIs(untouched, clean_req)


if __name__ == "__main__":
    unittest.main()
