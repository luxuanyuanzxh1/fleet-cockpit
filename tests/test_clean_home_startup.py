"""Clean-home startup regression for optional local integrations."""
from __future__ import annotations

import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request


ROOT = pathlib.Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class CleanHomeStartupTests(unittest.TestCase):
    def test_optional_config_readers_stay_callable_without_sibling_projects(self):
        with tempfile.TemporaryDirectory(prefix="fleet-clean-config-") as home:
            subprocess.run(
                [
                    sys.executable, "-IB", "-c",
                    """
import sys
sys.path.insert(0, "backend")
sys.modules["feishu_hub_push"] = None
import billing_ledger, collectors, server
for source in (billing_ledger, collectors, server):
    integration = source.feishu_hub_push
    assert integration.available is False
    cfg = integration.load_hub_config()
    assert cfg == {}
    cfg["test"] = True
    assert integration.load_hub_config() == {}
""",
                ],
                cwd=ROOT,
                env={**os.environ, "HOME": home, "FLEET_GATEWAY_MODE": "disabled"},
                timeout=15, check=True,
            )

    def test_server_starts_when_optional_sibling_projects_are_absent(self):
        with tempfile.TemporaryDirectory(prefix="fleet-clean-home-") as home:
            port = free_port()
            env = {
                **os.environ,
                "HOME": home,
                "PYTHONUNBUFFERED": "1",
                "FLEET_GATEWAY_MODE": "disabled",
            }
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    "backend/server.py",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                ],
                cwd=ROOT,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            try:
                deadline = time.monotonic() + 12
                payload = None
                while time.monotonic() < deadline and proc.poll() is None:
                    try:
                        with urllib.request.urlopen(
                            f"http://127.0.0.1:{port}/api/health",
                            timeout=0.5,
                        ) as response:
                            payload = json.loads(response.read())
                        break
                    except (OSError, ValueError):
                        time.sleep(0.1)
                if payload is None:
                    output = proc.stdout.read() if proc.stdout else ""
                    self.fail(f"clean-home server did not become healthy\n{output}")
                self.assertEqual(payload.get("service"), "fleet-cockpit")
                self.assertTrue(payload.get("ok"))
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
