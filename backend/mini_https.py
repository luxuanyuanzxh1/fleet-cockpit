"""Short-lived loopback route for HTTPS reads; no persistent proxy or client changes."""
from __future__ import annotations

import contextlib
import os
import pathlib
import re
import subprocess
import time
from collections.abc import Iterator


def free_port() -> int:
    guard = pathlib.Path.home() / ".local/bin/port-guard"
    env = {**os.environ, "PATH": f"{guard.parent}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin"}
    check = subprocess.run([str(guard), "alloc", "temp", "fleet-https-read", "--host", "book", "--local-only"],
                           text=True, capture_output=True, timeout=6, env=env)
    match = re.search(r"^SUGGESTED .*?: (\d+) -> \[book\]", check.stdout, re.M)
    if check.returncode or not match:
        raise OSError("port_guard_unavailable")
    port = int(match[1])
    check = subprocess.run([str(guard), "check", str(port), "--host", "book", "--local-only"],
                           text=True, capture_output=True, timeout=6, env=env)
    if check.returncode or not check.stdout.startswith("AVAILABLE:") or not 1024 <= port < 65536:
        raise OSError("port_not_available")
    return port


@contextlib.contextmanager
def temporary_proxy() -> Iterator[str]:
    port = free_port()
    args = ["/usr/bin/ssh", "-N", "-T", "-S", "none", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "ExitOnForwardFailure=yes", "-o", "ForwardAgent=no", "-o", "ConnectTimeout=5",
            "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=2", "-o", "GatewayPorts=no",
            "-L", f"127.0.0.1:{port}:127.0.0.1:1082", "fleet-peer-tb"]
    with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
        try:
            deadline = time.monotonic() + 7
            while proc.poll() is None and time.monotonic() < deadline:
                check = subprocess.run(["/usr/sbin/lsof", "-anP", "-p", str(proc.pid), f"-iTCP:{port}",
                                        "-sTCP:LISTEN", "-Fpn"], text=True, capture_output=True, timeout=2)
                if not check.returncode and f"n127.0.0.1:{port}" in check.stdout.splitlines():
                    yield f"http://127.0.0.1:{port}"
                    return
                time.sleep(0.10)
            raise OSError("trusted_mini_unavailable")
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
