import http.client
import http.server
import json
import pathlib
import sys
import threading
import unittest
from contextlib import contextmanager
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))

import fandai_upload_guard as guard
import gateway_proxy_engine as gateway


@contextmanager
def server(handler):
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as listener:
        worker = threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        try:
            yield listener.server_address
        finally:
            listener.shutdown()
            worker.join()


def receiver(received, status, body):
    class Receiver(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            received.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Type", "application/json")
            self.send_header("Retry-After", "42")
            self.end_headers()
            self.wfile.write(body)

    return Receiver


def send(address, path):
    connection = http.client.HTTPConnection(*address, timeout=3)
    try:
        connection.request("POST", path, body=b'{"model":"fixture"}', headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, response.getheader("Retry-After"), json.loads(response.read())
    finally:
        connection.close()


class SingleRouteHTTP(unittest.TestCase):
    def test_gateway_refuses_to_bind_its_own_responses_upstream(self):
        port = gateway.model_failover.UPSTREAM[1]
        with patch.object(gateway, "ThreadingGatewayServer") as listener:
            with self.assertRaisesRegex(ValueError, "Responses"):
                gateway.start_embedded_gateway(port=port)
            with patch.object(sys, "argv", ["gateway", "--port", str(port), "--check-bind"]):
                with self.assertRaises(SystemExit) as error:
                    gateway.main()
                self.assertEqual(error.exception.code, 2)
            listener.assert_not_called()

    def test_each_http_error_returns_from_primary_once(self):
        body = b'{"error":{"code":"body_timeout","message":"fixture"}}'
        for code in (400, 401, 403, 408, 429, 502, 503, 504):
            with self.subTest(code=code), self.subTest(proxy="gateway"):
                first, second = [], []
                with server(receiver(first, code, body)) as primary, server(receiver(second, 200, b"{}")) as alternate:
                    candidates = [
                        {"base_url": f"http://{host}:{port}", "id": name, "model": "fixture", "api_key": ""}
                        for (host, port), name in ((primary, "selected"), (alternate, "alternate"))
                    ]
                    with patch.object(gateway, "resolve_upstream_candidates", return_value=candidates), \
                         patch.object(gateway, "magpie_optimizer", None), \
                         patch.object(gateway.proxy_request_logger, "log_request"), \
                         server(gateway.GatewayEngineHandler) as entry:
                        self.assertEqual(send(entry, "/v1/chat/completions"), (code, "42", json.loads(body)))
                    self.assertEqual(len(first), 1)
                    self.assertEqual(second, [])
            with self.subTest(code=code, proxy="upload guard"):
                first, second = [], []
                with server(receiver(first, code, body)) as primary, server(receiver(second, 200, b"{}")) as alternate:
                    connectors = [(http.client.HTTPConnection(*address, timeout=3), True) for address in (primary, alternate)]
                    with patch.object(guard, "_open_fixed_upstream", side_effect=connectors) as opener, \
                         server(guard.make_handler()) as entry:
                        self.assertEqual(send(entry, "/agy/v1/responses"), (code, "42", json.loads(body)))
                    self.assertEqual(opener.call_count, 1)
                    self.assertEqual(len(first), 1)
                    self.assertEqual(second, [])
