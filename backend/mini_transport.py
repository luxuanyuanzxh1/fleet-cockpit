"""Dual-mode auto-switching transport (Thunderbolt Direct HTTP <-> Tailscale HTTP Keep-Alive+Gzip -> SSH fallback)."""
from __future__ import annotations

import ctypes
import datetime as dt
import gzip
import http.client
import io
import json
import pathlib
import queue
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error

MINI_IP = "192.0.2.11"
MINI_TB_IP = "192.0.2.14"
MINI_PORT = 21001
MINI_URL = f"http://{MINI_IP}:{MINI_PORT}"
TOKEN_FILE = pathlib.Path.home() / "Library/Application Support/DualMacAgents/fleet_probe.token"
SSH_ROUTES = ("thunderbolt", "tailscale_ssh")
MAX_BODY = 4 * 1024 * 1024
MAX_DECOMPRESSED_BODY = 16 * 1024 * 1024
_IFF_UP = 0x1
_IFF_RUNNING = 0x40


class _SockAddr(ctypes.Structure):
    _fields_ = [("sa_len", ctypes.c_uint8), ("sa_family", ctypes.c_uint8), ("sa_data", ctypes.c_char * 14)]


class _SockAddrIn(ctypes.Structure):
    _fields_ = [
        ("sin_len", ctypes.c_uint8),
        ("sin_family", ctypes.c_uint8),
        ("sin_port", ctypes.c_uint16),
        ("sin_addr", ctypes.c_uint32),
        ("sin_zero", ctypes.c_char * 8),
    ]


class _IfAddrs(ctypes.Structure):
    pass


_IfAddrs._fields_ = [
    ("ifa_next", ctypes.POINTER(_IfAddrs)),
    ("ifa_name", ctypes.c_char_p),
    ("ifa_flags", ctypes.c_uint),
    ("ifa_addr", ctypes.POINTER(_SockAddr)),
    ("ifa_netmask", ctypes.POINTER(_SockAddr)),
    ("ifa_dstaddr", ctypes.POINTER(_SockAddr)),
    ("ifa_data", ctypes.c_void_p),
]


def _probe_local_ifaces() -> tuple[bool, bool]:
    """Zero-subprocess macOS interface probe: returns (thunderbolt_up, tailscale_up)."""
    tb_up = False
    ts_up = False
    try:
        libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        ptr = ctypes.POINTER(_IfAddrs)()
        if libc.getifaddrs(ctypes.byref(ptr)) != 0:
            return False, False
        try:
            cur = ptr
            while cur:
                ifa = cur.contents
                flags = int(ifa.ifa_flags)
                if (flags & (_IFF_UP | _IFF_RUNNING)) == (_IFF_UP | _IFF_RUNNING) and ifa.ifa_addr:
                    if ifa.ifa_addr.contents.sa_family == socket.AF_INET:
                        name = (ifa.ifa_name or b"").decode("ascii", errors="ignore")
                        sin = ctypes.cast(ifa.ifa_addr, ctypes.POINTER(_SockAddrIn)).contents
                        ip = socket.inet_ntoa(struct.pack("<I", sin.sin_addr))
                        if name == "bridge0" and ip.startswith("10.77.77."):
                            tb_up = True
                        elif name.startswith("utun") and ip.startswith("100."):
                            ts_up = True
                cur = ifa.ifa_next
        finally:
            libc.freeifaddrs(ptr)
    except Exception:
        pass
    return tb_up, ts_up


class UnconfirmedWrite(ConnectionError):
    pass


class ProbeUnavailable(ConnectionError):
    """No probe write was accepted, so an authorized legacy path can be used."""


class _SocketReply:
    def __init__(self, body):
        self.body = body

    def makefile(self, *_args):
        return io.BytesIO(self.body)


class MiniTransport:
    def __init__(self):
        self._directory = None
        self._lock = threading.Lock()
        self._slots = {route: threading.BoundedSemaphore(5) for route in SSH_ROUTES}
        self._http_pools = {
            "thunderbolt": queue.LifoQueue(maxsize=8),
            "tailscale": queue.LifoQueue(maxsize=8),
        }
        self._stats = {}
        self._cooldown = {}
        self._tb_active_ts = 0.0
        self._tb_active = False
        self._ts_active = False

    def _thunderbolt_active(self) -> bool:
        now = time.monotonic()
        if now - self._tb_active_ts < 4.0:
            return self._tb_active
        tb_up, ts_up = _probe_local_ifaces()
        self._tb_active = tb_up
        self._ts_active = ts_up
        self._tb_active_ts = now
        return tb_up

    def active_mode(self) -> dict:
        tb_up = self._thunderbolt_active()
        ts_up = self._ts_active
        stats = self.status()
        tb_ok = bool(stats.get("thunderbolt", {}).get("ok"))
        ts_ok = bool(stats.get("tailscale", {}).get("ok"))
        if tb_up and (tb_ok or not ts_ok):
            mode = "thunderbolt_direct"
            label = "雷雳直连高速模式（HTTP 长连接）"
            preferred = "thunderbolt"
        elif ts_up or ts_ok:
            mode = "tailscale_http"
            label = "Tailscale 远程模式（HTTP/1.1 长连接 + Gzip）"
            preferred = "tailscale"
        else:
            mode = "ssh_fallback"
            label = "SSH 应急兜底模式"
            preferred = "tailscale_ssh"
        return {
            "mode": mode,
            "label": label,
            "preferred_route": preferred,
            "thunderbolt_link_up": tb_up,
            "tailscale_link_up": ts_up,
            "transport_protocol": "http_keepalive_gzip",
            "routes": stats,
        }

    def clear_pools(self) -> None:
        for pool in self._http_pools.values():
            while True:
                try:
                    conn = pool.get_nowait()
                    try:
                        conn.close()
                    except Exception:
                        pass
                except queue.Empty:
                    break

    def _ssh_routes(self) -> tuple[str, ...]:
        # Skip wasting 2s+ on unplugged Thunderbolt when away on Tailscale DERP.
        return SSH_ROUTES if self._thunderbolt_active() else ("tailscale_ssh",)

    def _ssh_args(self, route):
        with self._lock:
            if self._directory is None:
                self._directory = tempfile.TemporaryDirectory(prefix="fleet-ssh-", dir="/tmp")
            path = f"{self._directory.name}/{route}"
        host = "192.0.2.14" if route == "thunderbolt" else MINI_IP
        return [
            "/usr/bin/ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", f"HostName={host}", "-o", f"HostKeyAlias={MINI_IP}",
            "-o", "ConnectTimeout=2" if route == "thunderbolt" else "ConnectTimeout=9", "-o", "ConnectionAttempts=1",
            "-o", "ForwardAgent=no", "-o", "ForwardX11=no",
            "-o", "ClearAllForwardings=yes", "-o", "ControlMaster=auto",
            "-o", f"ControlPath={path}", "-o", "ControlPersist=120s",
            "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
        ]

    def _ssh(self, route, args, timeout, body=b""):
        deadline = time.monotonic() + timeout
        slot = self._slots[route]
        if not slot.acquire(timeout=timeout):
            raise TimeoutError("Mini SSH busy")
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Mini SSH budget exhausted")
            return subprocess.run(
                [*self._ssh_args(route), *args], input=body, capture_output=True, timeout=remaining
            )
        finally:
            slot.release()

    def _ordered(self, routes):
        now = time.monotonic()
        with self._lock:
            return sorted(routes, key=lambda r: self._cooldown.get(r, 0) > now)

    def _record(self, route, start, ok):
        with self._lock:
            data = self._stats.get(route, {})
            failures = 0 if ok else data.get("consecutive_failures", 0) + 1
            self._stats[route] = {
                "ok": ok,
                "latency_ms": round((time.monotonic() - start) * 1000),
                "checked_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                "last_success_at": dt.datetime.now().astimezone().isoformat(timespec="seconds") if ok else data.get("last_success_at"),
                "consecutive_failures": failures,
            }
            self._cooldown[route] = 0 if ok else time.monotonic() + (8 if failures < 3 else 20)
            return self._stats[route].copy()

    def status(self):
        with self._lock:
            return {key: value.copy() for key, value in self._stats.items()}

    def _failover(self, routes, timeout, attempt, primary_cap=None):
        deadline = time.monotonic() + timeout
        ordered = self._ordered(routes)
        last = None
        for i, route in enumerate(ordered):
            t0 = time.monotonic()
            remaining = deadline - t0
            if remaining <= 0:
                break
            budget = remaining if i == len(ordered) - 1 else min(remaining * 0.60, remaining - 0.08)
            if i == 0 and route == routes[0] and primary_cap is not None:
                budget = min(budget, primary_cap)
            if budget <= 0:
                break
            try:
                result = attempt(route, budget)
            except urllib.error.HTTPError:
                self._record(route, t0, True)
                raise
            except (OSError, http.client.HTTPException, subprocess.TimeoutExpired, ValueError) as exc:
                last = exc
                self._record(route, t0, False)
                continue
            self._record(route, t0, True)
            return result, route
        raise ConnectionError("Mini 双链路读取失败") from last

    def _run(self, route, command, timeout, body=b""):
        result = self._ssh(route, ["fleet-peer", command], timeout, body)
        if result.returncode != 0:
            raise ConnectionError("Mini SSH 命令未成功")
        return result.stdout.decode("utf-8", errors="replace")

    def read_command(self, command, timeout=10):
        routes = self._ssh_routes()
        return self._failover(routes, max(timeout, 9 if routes == ("tailscale_ssh",) else timeout), lambda route, budget: self._run(route, command, budget))

    def _select(self, routes, timeout, attempt):
        return self._failover(routes, timeout, attempt)[1]

    def write_command(self, command, body=b"", timeout=12):
        routes = self._ssh_routes()
        route = self._select(routes, 10, lambda selected, budget: self._run(selected, "/usr/bin/true", budget))
        try:
            return self._run(route, command, timeout, body), route
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise UnconfirmedWrite("Mini 已尝试下发，结果未知，请先回读设备状态") from exc

    def check_ssh(self):
        results = {}
        for route in SSH_ROUTES:
            if route == "thunderbolt" and not self._thunderbolt_active():
                continue
            key = "thunderbolt_ssh" if route == "thunderbolt" else route
            start = time.monotonic()
            try:
                self._run(route, "/usr/bin/true", 3 if route == "thunderbolt" else 9)
            except (OSError, subprocess.TimeoutExpired):
                results[key] = self._record(key, start, False)
            else:
                results[key] = self._record(key, start, True)
        return results

    def check_http_plane(self):
        """Probe active HTTP Keep-Alive routes without spawning SSH."""
        tb_up = self._thunderbolt_active()
        targets = ("thunderbolt", "tailscale") if tb_up else ("tailscale",)
        results = {}
        for route in targets:
            start = time.monotonic()
            try:
                self._http_keepalive(route, "GET", "/health", None, 2.0 if route == "thunderbolt" else 9.0, authenticated=False)
            except (OSError, http.client.HTTPException, ValueError):
                results[route] = self._record(route, start, False)
            else:
                results[route] = self._record(route, start, True)
        return results

    def _http_keepalive(self, route: str, method: str, path: str, body: bytes | None, timeout: float, authenticated: bool = True):
        host = MINI_TB_IP if route == "thunderbolt" else MINI_IP
        headers = {
            "Host": f"{host}:{MINI_PORT}",
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "Connection": "keep-alive",
        }
        if authenticated:
            try:
                token = TOKEN_FILE.read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                token = ""
            if token:
                headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        pool = self._http_pools[route]
        # Idempotent GET may retry once on a stale pooled Keep-Alive socket; POST is strictly single-send.
        max_attempts = 2 if method == "GET" else 1
        last_err: Exception | None = None
        for attempt in range(max_attempts):
            conn = None
            reused = False
            if attempt == 0:
                try:
                    conn = pool.get_nowait()
                    reused = True
                except queue.Empty:
                    conn = None
            try:
                if conn is None:
                    conn = http.client.HTTPConnection(host, MINI_PORT, timeout=timeout)
                    conn.connect()
                    if getattr(conn, "sock", None) is not None:
                        try:
                            conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        except OSError:
                            pass
                elif getattr(conn, "sock", None) is not None:
                    conn.sock.settimeout(timeout)
                conn.request(method, path, body=body, headers=headers)
                response = conn.getresponse()
                try:
                    data = self._response(path, response)
                    keep = (
                        isinstance(response, http.client.HTTPResponse)
                        and not getattr(response, "will_close", True)
                        and getattr(conn, "sock", None) is not None
                    )
                finally:
                    response.close()
                if keep:
                    try:
                        pool.put_nowait(conn)
                    except queue.Full:
                        conn.close()
                else:
                    conn.close()
                return data
            except urllib.error.HTTPError:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                raise
            except (OSError, http.client.HTTPException, ValueError) as exc:
                last_err = exc
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                if not reused:
                    raise
        raise last_err or ConnectionError("Mini HTTP keep-alive failed")

    def _http(self, route, method, path, body, timeout, authenticated=True, *,
              via_ssh=False, allow_ssh_fallback=True):
        if not path.startswith("/") or path.startswith("//") or any(not 32 < ord(c) < 127 for c in path):
            raise ValueError("invalid Mini probe path")
        if not via_ssh and (route == "tailscale" or
                            route == "thunderbolt" and (method != "GET" or not allow_ssh_fallback)):
            return self._http_keepalive(route, method, path, body, timeout, authenticated=authenticated)
        if not via_ssh and route == "thunderbolt":
            # Prefer direct Thunderbolt HTTP Keep-Alive (192.0.2.14:21001) when available, falling back to SSH tunnel.
            direct_budget = min(timeout * 0.5, 1.8)
            if direct_budget >= 0.2:
                try:
                    return self._http_keepalive("thunderbolt", method, path, body, direct_budget, authenticated=authenticated)
                except urllib.error.HTTPError:
                    raise
                except (OSError, http.client.HTTPException, ValueError):
                    pass
        headers = {"Accept": "application/json", "Connection": "close"}
        if authenticated:
            try:
                token = TOKEN_FILE.read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                token = ""
            if token:
                headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        headers["Host"] = f"{MINI_IP}:{MINI_PORT}"
        if body is not None:
            headers["Content-Length"] = str(len(body))
        lines = [f"{method} {path} HTTP/1.0", *(f"{k}: {v}" for k, v in headers.items()), "", ""]
        request = "\r\n".join(lines).encode("ascii") + (body or b"")
        args = ["-W", f"127.0.0.1:{MINI_PORT}", "fleet-peer"]
        proc = self._ssh(route, args, timeout, request)
        if proc.returncode or not proc.stdout:
            raise ConnectionError("Mini SSH 探针未收到响应")
        with http.client.HTTPResponse(_SocketReply(proc.stdout), method=method) as response:
            response.begin()
            return self._response(path, response)

    @staticmethod
    def _response(path, response):
        if response.status != 200:
            raise urllib.error.HTTPError(MINI_URL + path, response.status, "Mini probe rejected the request", response.headers, None)
        payload = response.read(MAX_BODY + 1)
        if len(payload) > MAX_BODY or response.length not in (0, None):
            raise ConnectionError("Mini probe response incomplete or oversized")
        enc = ""
        if hasattr(response, "getheader"):
            enc = (response.getheader("Content-Encoding") or "").lower()
        if enc == "gzip" and payload:
            with gzip.GzipFile(fileobj=io.BytesIO(payload)) as gz:
                payload = gz.read(MAX_DECOMPRESSED_BODY + 1)
            if len(payload) > MAX_DECOMPRESSED_BODY:
                raise ConnectionError("Mini probe decompressed response oversized")
        data = json.loads(payload)
        if not isinstance(data, dict):
            raise ValueError("invalid Mini probe response")
        return data

    def read_probe(self, path, timeout=8, *, ssh_only=False):
        snapshot = path == "/snapshot" or path.startswith("/snapshot?")
        if ssh_only:
            routes = self.ssh_probe_routes()
            return self._failover(routes, timeout,
                                  lambda route, budget: self._http(route, "GET", path, None, budget, via_ssh=True),
                                  primary_cap=2.0 if snapshot else 2.5)
        if self._thunderbolt_active():
            routes = ("thunderbolt", "tailscale")
            return self._failover(routes, timeout, lambda route, budget: self._http(route, "GET", path, None, budget),
                                  primary_cap=2.0 if snapshot else 2.5)
        # Away on Tailscale: use persistent Tailscale HTTP Keep-Alive+Gzip with DERP-safe budget;
        # keep thunderbolt as secondary fallback in case direct route becomes reachable.
        routes = ("tailscale", "thunderbolt")
        eff_timeout = max(timeout, 10.0)
        return self._failover(routes, eff_timeout, lambda route, budget: self._http(route, "GET", path, None, budget),
                              primary_cap=None)

    @staticmethod
    def ssh_probe_routes():
        try:
            bridge = subprocess.run(["/sbin/ifconfig", "bridge0"], capture_output=True, timeout=1, check=True).stdout
            if b"status: active" not in bridge:
                return SSH_ROUTES[::-1]
        except (OSError, subprocess.SubprocessError):
            pass
        return SSH_ROUTES

    def write_probe_with_route(self, path, payload, timeout, preferred=None):
        if preferred is None:
            preferred = ("thunderbolt", "tailscale") if self._thunderbolt_active() else ("tailscale", "thunderbolt")
        via_ssh = set(preferred) == set(SSH_ROUTES)
        if via_ssh:
            budget = 12
        elif preferred[0] == "tailscale":
            budget = 9
        else:
            budget = 4
        try:
            route = self._select(preferred, budget, lambda selected, budget: self._http(
                selected, "GET", "/health", None, budget,
                authenticated=False, via_ssh=via_ssh, allow_ssh_fallback=False))
        except ConnectionError as exc:
            raise ProbeUnavailable("Mini 没有可用的探针写入链路") from exc
        try:
            body = json.dumps(payload).encode("utf-8") if payload is not None else None
            return self._http(route, "POST", path, body, timeout, via_ssh=via_ssh), route
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 405):
                raise ProbeUnavailable("Mini 探针未提供此操作") from exc
            if exc.code == 408 or exc.code >= 500:
                raise UnconfirmedWrite("Mini 返回服务错误，结果未知，请先回读设备状态") from exc
            raise
        except (OSError, http.client.HTTPException, subprocess.TimeoutExpired, ValueError) as exc:
            raise UnconfirmedWrite("Mini 已尝试下发，结果未知，请先回读设备状态") from exc

    def write_probe(self, path, payload, timeout, preferred=("tailscale", "thunderbolt")):
        return self.write_probe_with_route(path, payload, timeout, preferred=preferred)[0]


MINI = MiniTransport()
