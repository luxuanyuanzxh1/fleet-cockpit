"""Exercise the source-pinned headless gateway against a local protocol fixture."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request


MODEL = "fixture-model"
ROUTED = f"fleet-probe/{MODEL}"
GEMINI = "fixture-gemini"
GEMINI_ROUTE = f"fleet-gemini/{GEMINI}"
GEMINI_UPSTREAM = f"/v1beta/models/{GEMINI}:streamGenerateContent?alt=sse"
RELAY_PROVIDER = "fleet-gemini-relay"
RELAY_ALIAS = f"{RELAY_PROVIDER}/ccs-gemini/{GEMINI}"
RELAY_CHAT = "/agy/v1/chat/completions"
TEXT = "fleet protocol check"
READS = {
    "/v1/models": "data",
    "/v1/magpie/concurrency": "active",
    "/v1/magpie/trace": "routes",
    "/v1/magpie/quotas": "data",
}
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def request(base, path, body=None, *, gateway_key="magpie", client="codex_cli_rs"):
    headers = {"Accept": "application/json", "User-Agent": f"{client}/fleet-parity"}
    if gateway_key:
        headers["Authorization"] = f"Bearer {gateway_key}"
    if body is not None:
        headers.update({"Content-Type": "application/json", "anthropic-version": "2023-06-01"})
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers=headers)
    try:
        with HTTP.open(req, timeout=12) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.read()


def json_read(base, path):
    code, data = request(base, path)
    if code != 200:
        raise RuntimeError(f"GET {path} returned HTTP {code}")
    return json.loads(data)


def until(predicate, seconds=12):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except (OSError, RuntimeError):
            pass
        time.sleep(0.1)
    raise RuntimeError("Timed out waiting for the gateway check")


@contextmanager
def upstream(port):
    responses_entered = threading.Event()
    gemini_entered = threading.Event()
    release = threading.Event()
    received = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, _format, *args):
            pass

        def reply(self, data, content_type="application/json", status=200):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            data = {"balance": 12.5} if self.path == "/balance" else {
                "object": "list", "data": [{"id": MODEL, "object": "model"}],
            }
            self.reply(json.dumps(data).encode())

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == GEMINI_UPSTREAM:
                received.append((self.path, GEMINI))
                gemini_entered.set()
                if not release.wait(8):
                    self.reply(b'{"error":{"message":"fixture deadline"}}', status=504)
                    return
                event = json.dumps({
                    "candidates": [{"content": {"role": "model", "parts": [{"text": TEXT}]}, "finishReason": "STOP"}],
                    "modelVersion": GEMINI,
                    "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 2, "totalTokenCount": 7},
                })
                self.reply(f"data: {event}\n\n".encode(), "text/event-stream")
                return
            received.append((self.path, body.get("model")))
            expected_model = GEMINI if self.path == RELAY_CHAT else MODEL
            if body.get("model") != expected_model:
                self.reply(b'{"error":{"message":"incorrect model"}}', status=422)
                return
            if self.path == "/v1/responses":
                responses_entered.set()
                if not release.wait(8):
                    self.reply(b'{"error":{"message":"fixture deadline"}}', status=504)
                    return
                response = {"id": "resp_fixture", "object": "response", "model": MODEL, "status": "completed",
                            "output": [], "usage": {"input_tokens": 5, "output_tokens": 2, "total_tokens": 7}}
                events = [
                    {"type": "response.output_text.delta", "delta": TEXT,
                     "item_id": "msg_fixture", "output_index": 0, "content_index": 0},
                    {"type": "response.completed", "response": response},
                ]
                payload = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
                self.reply(payload.encode(), "text/event-stream")
            elif self.path == "/v1/messages":
                self.reply(json.dumps({"id": "msg_fixture", "type": "message", "role": "assistant",
                                       "model": MODEL, "content": [{"type": "text", "text": TEXT}],
                                       "stop_reason": "end_turn", "usage": {"input_tokens": 5, "output_tokens": 2}}).encode())
            elif self.path in ("/v1/chat/completions", RELAY_CHAT):
                self.reply(json.dumps({"id": "chat_fixture", "object": "chat.completion", "model": expected_model,
                                       "choices": [{"index": 0, "message": {"role": "assistant", "content": TEXT},
                                                    "finish_reason": "stop"}],
                                       "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}).encode())
            else:
                self.reply(b'{"error":{"message":"incorrect protocol"}}', status=404)

    with http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield responses_entered, gemini_entered, release, received
        finally:
            release.set()
            server.shutdown()
            worker.join(3)


@contextmanager
def candidate(binary: Path, port: int, upstream_base: str):
    with tempfile.TemporaryDirectory(prefix="fleet-gateway-parity-") as temp:
        env = {
            "PATH": os.defpath,
            "HOME": temp,
            "XDG_CONFIG_HOME": temp + "/config",
            "XDG_CACHE_HOME": temp + "/cache",
            "XDG_DATA_HOME": temp + "/data",
            "MAGPIE_ADDR": f"127.0.0.1:{port}",
            "MAGPIE_NO_ACCOUNTS": "1",
            "MAGPIE_NO_INSTALL": "1",
            "MAGPIE_NO_STATS": "1",
            "DO_NOT_TRACK": "1",
            "FLEET_MODEL_GATEWAY_CONFIG_HOME": temp + "/config",
            "FLEET_MODEL_GATEWAY_PORT": str(port),
            "FLEET_MODEL_GATEWAY_BINARY": str(binary),
        }
        subprocess.run([binary, "provider", "add", "Fleet Probe", "id=fleet-probe",
                        f"url={upstream_base}/v1", f"responses={upstream_base}/v1", f"anthropic={upstream_base}",
                        f"models={MODEL}", f"balance={upstream_base}/balance", "balance.path=$balance",
                        "key=local-fixture"], check=True, timeout=20,
                       env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run([binary, "provider", "add", "Fleet Gemini", "id=fleet-gemini",
                        f"gemini={upstream_base}/v1beta", f"models={GEMINI}", "key=local-gemini-fixture"],
                       check=True, timeout=20, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run([binary, "provider", "add", "Fleet Gemini relay", f"id={RELAY_PROVIDER}",
                        f"chat={upstream_base}/v1", f"models=ccs-gemini/{GEMINI}", "list=off"],
                       check=True, timeout=20, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        gateway_key = subprocess.check_output([binary, "gateway-key", "add", "Fleet protocol fixture"], env=env,
                                              timeout=10, text=True, stderr=subprocess.DEVNULL).strip()
        if not gateway_key:
            raise RuntimeError("Fixture gateway key was not created")
        process = subprocess.Popen([binary, "serve"], env=env, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        try:
            base = f"http://127.0.0.1:{port}"
            until(lambda: process.poll() is None and "active" in json_read(base, "/v1/magpie/concurrency"))
            yield base, env, gateway_key
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def assert_state(base, gateway_key):
    for path, field in READS.items():
        assert isinstance(json_read(base, path)[field], list), path
    code, _ = request(base, "/backend-api/codex/models", gateway_key=gateway_key)
    assert code == 401, ("Codex catalogue with gateway key only", code)


def cockpit_check(env, code):
    backend = Path(__file__).resolve().parents[1] / "backend"
    receipt = subprocess.run(
        [sys.executable, "-B", "-c", "import sys; sys.path.insert(0, sys.argv[1])\n" + code, str(backend)],
        env=env, timeout=12, capture_output=True, text=True,
    )
    if receipt.returncode != 0:
        raise RuntimeError(receipt.stderr.strip() or "The cockpit could not read the candidate gateway")


def verify(binary, port, fixture_port):
    with upstream(fixture_port) as (responses_entered, gemini_entered, release, received), candidate(
        binary, port, f"http://127.0.0.1:{fixture_port}"
    ) as (base, env, gateway_key):
        assert_state(base, gateway_key)
        models = json_read(base, "/v1/models")["data"]
        assert any(row["id"] == ROUTED for row in models), "fixture model missing"
        quota = json_read(base, "/v1/magpie/quotas")["data"]
        assert any(row.get("provider") == "fleet-probe" and "12.5" in str(row.get("balance")) for row in quota), "balance not observed"
        cockpit_check(env, """
import magpie_control as gateway
runtime = gateway.gateway_runtime()
assert runtime["online"] and runtime["name"] == "中控台模型网关", "managed listener not detected"
code, output, _ = gateway._run(["models"])
assert code == 0 and "fleet-probe/fixture-model" in output, "managed provider catalogue missing"
""")
        messages = [{"role": "user", "content": TEXT}]
        for path in ("/v1/chat/completions", "/v1/messages"):
            code, body = request(base, path, {"model": ROUTED, "messages": messages, "max_tokens": 32})
            assert code == 200 and TEXT.encode() in body, (path, code)
        for update in (
            ("provider", "set", RELAY_PROVIDER, f"chat=http://127.0.0.1:{fixture_port}/agy/v1"),
            ("model", "wire", RELAY_ALIAS, GEMINI),
        ):
            subprocess.run([binary, *update], check=True, timeout=20, env=env, capture_output=True)
        assert {row["id"] for row in models} == {row["id"] for row in json_read(base, "/v1/models")["data"]}
        code, body = request(base, "/v1/chat/completions", {"model": RELAY_ALIAS, "messages": messages, "max_tokens": 32})
        assert code == 200 and TEXT.encode() in body, (RELAY_CHAT, code)
        with ThreadPoolExecutor(max_workers=2) as worker:
            stream = worker.submit(request, base, "/v1/responses",
                                   {"model": ROUTED, "input": TEXT, "stream": True, "max_output_tokens": 32})
            gemini = worker.submit(request, base, f"/v1beta/models/{GEMINI_ROUTE}:generateContent",
                                   {"contents": [{"role": "user", "parts": [{"text": TEXT}]}]}, client="gemini-cli")
            try:
                assert responses_entered.wait(timeout=6), "Responses did not reach the fixture"
                assert gemini_entered.wait(timeout=6), "Gemini did not reach the fixture"
                active = json_read(base, "/v1/magpie/concurrency")["active"]
                assert {"fleet-probe", "fleet-gemini"} <= {row.get("provider") for row in active}, "parallel routes not visible"
                cockpit_check(env, """
import datetime as dt
import live_request_events as requests
data = requests.read_route_activity(dt.datetime.now().astimezone())
assert data["source"] == "ok" and {"fleet-probe", "fleet-gemini"} <= {r["provider_id"] for r in data["routes"]}, "cockpit missed a parallel route"
""")
            finally:
                release.set()
            code, body = stream.result()
            assert code == 200 and TEXT.encode() in body and b"response.completed" in body, ("Responses SSE", code)
            code, body = gemini.result()
            assert code == 200 and TEXT.encode() in body, ("Gemini", code)
        until(lambda: not json_read(base, "/v1/magpie/concurrency")["active"])
        until(lambda: len(json_read(base, "/v1/magpie/trace")["routes"]) >= 5)
        assert sorted(received) == sorted([("/v1/chat/completions", MODEL), ("/v1/messages", MODEL),
                                           ("/v1/responses", MODEL), (GEMINI_UPSTREAM, GEMINI), (RELAY_CHAT, GEMINI)])
        cockpit_check(env, """
import magpie_control as gateway
import monitor_usage
assert monitor_usage.MAGPIE_USAGE == gateway.USAGE_FILE
data = gateway.get_request_logs()
assert {"fleet-probe", "fleet-gemini"} <= {row["provider"] for row in data["logs"] if row["status"] == 200}, "cockpit missed a completed receipt"
""")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--fixture-port", required=True, type=int)
    args = parser.parse_args()
    for port in (args.port, args.fixture_port):
        subprocess.run(["port-guard", "check", str(port)], check=True, timeout=12)
    verify(args.binary.resolve(), args.port, args.fixture_port)
    print("Candidate and cockpit passed four wire protocols, relay hot reload, Codex key separation, balance and parallel receipts.")


if __name__ == "__main__":
    main()
