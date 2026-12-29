import json
import socket
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
import gateway_proxy_engine


class GatewayIntakeTest(unittest.TestCase):
    def test_delayed_fragmented_body_reaches_authentication(self):
        server = gateway_proxy_engine.ThreadingGatewayServer(
            ("127.0.0.1", 0), gateway_proxy_engine.GatewayEngineHandler
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            body = json.dumps({"padding": "x" * 200_000}).encode()
            with socket.create_connection(server.server_address, timeout=5) as client:
                client.sendall(
                    b"POST /v1beta/models/gemini-test:generateContent HTTP/1.1\r\n"
                    b"Host: localhost\r\nContent-Type: application/json\r\n"
                    + f"Content-Length: {len(body)}\r\n\r\n".encode()
                )
                time.sleep(0.05)
                for offset in range(0, len(body), 32768):
                    client.sendall(body[offset:offset + 32768])
                response = client.recv(4096)
                self.assertTrue(response.startswith(b"HTTP/1.1 401"), response[:200])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
