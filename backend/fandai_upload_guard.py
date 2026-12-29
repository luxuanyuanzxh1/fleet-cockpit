#!/usr/bin/env python3
"""Single-attempt upload relay and usage sanitizer on port 21002.

Route discovery selects a transport before opening the upstream connection.
Request compaction, concurrency limits, and stream termination handling stay
within the selected request.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import http.client
import http.server
import io
import json
import os
import pathlib
import re
import signal
import socket
import socketserver
import sqlite3
import ssl
import struct
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.parse import urlsplit

import gemini_catalog
import provider_models

try:
    from PIL import Image
except Exception:
    Image = None  # type: ignore

UPSTREAM_HOST = "internal.hoyorouter.com"
UPSTREAM_PORT = 443
QINGLAN_HOST = "qinglanapi.top"
QINGLAN_PORT = 443
LOCAL_PROXY_HOST = "127.0.0.1"
LOCAL_PROXY_PORT = 1082
CATALOG_DB = pathlib.Path.home() / ".cc-switch/cc-switch.db"
IP_BOUND_IF = 25  # macOS Darwin IP_BOUND_IF

COMPACT_THRESHOLD_BYTES = 1_400_000   # <= 1.4 MB: zero-touch byte-identical pass-through to preserve prompt cache
TARGET_NORMAL_BYTES = 2_400_000       # normal pass target max body size
TARGET_AGGRESSIVE_BYTES = 1_500_000   # 408-retry pass target max body size
SINGLE_IMG_REENCODE_BYTES = 180_000   # re-encode PNG/large images > 180 KB
NORMAL_IMG_MAX_DIM = 1440             # uniform deterministic spec across turns for Prompt Cache stability
NORMAL_IMG_QUALITY = 80
KEEP_CRISP_IMAGES = 3
KEEP_RECENT_MAX = 6
GEMINI_MAX_CONCURRENCY = 7
GEMINI_QUEUE_TIMEOUT_S = 120.0
UPSTREAM_CONNECT_TIMEOUT_S = 8.0
UPSTREAM_READ_TIMEOUT_S = 84.0        # strictly < CC Switch 90s first-byte timeout
ROUTE_FAIL_THRESHOLD = 2
ROUTE_COOLDOWN_S = 120.0
ROUTE_STATE_FILE = pathlib.Path.home() / "Library/Application Support/DualMacAgents/fandai-route-health.json"
POOL_MAX_PER_KEY = 10
POOL_IDLE_TTL_S = 40.0

_GEMINI_SEM = threading.BoundedSemaphore(GEMINI_MAX_CONCURRENCY)
_UPSTREAM_SEMS_LOCK = threading.Lock()
_UPSTREAM_SEMS: dict[str, threading.BoundedSemaphore] = {"fandai": _GEMINI_SEM}
_REENCODE_LOCK = threading.Lock()
_REENCODE_CACHE: dict[tuple[str, int, int], tuple[str, str] | None] = {}
_REENCODE_CACHE_MAX = 512
_ROUTE_HEALTH_LOCK = threading.Lock()
_ROUTE_HEALTH: dict[tuple[str, bool], dict[str, Any]] = {}
_POOL_LOCK = threading.Lock()
_CONN_POOL: dict[tuple[str, int, bool], list[tuple[http.client.HTTPSConnection, float]]] = {}

QUOTA_429_RE = re.compile(
    r"quota|subscription|usage_limit|insufficient|exhausted|credits|balance|resets\s+at|额度|配额|余额",
    re.IGNORECASE,
)

DATA_URL_RE = re.compile(r"^data:(image/[a-zA-Z0-9.+-]+);base64,(.+)$", re.DOTALL)
HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
    "expect",
}

_DNS_LOCK = threading.Lock()
_DNS_CACHE: dict[str, Any] = {"ip": "", "iface": "", "ts": 0.0}
_STATS_LOCK = threading.Lock()
_STATS: dict[str, Any] = {
    "started_at": dt.datetime.now().isoformat(timespec="seconds"),
    "requests": 0,
    "passthrough": 0,
    "compacted": 0,
    "images_reencoded": 0,
    "images_pruned": 0,
    "bytes_in": 0,
    "bytes_sent": 0,
    "direct_ok": 0,
    "direct_failover": 0,
    "fallback_used": 0,
    "retries_408": 0,
    "retries_408_recovered": 0,
    "retries_transient": 0,
    "retries_transient_recovered": 0,
    "quota_429_fast_return": 0,
    "usage_sanitized": 0,
    "pool_hits": 0,
    "stream_patched": 0,
    "stream_truncated": 0,
    "qinglan_requests": 0,
    "gemini_max_concurrency": GEMINI_MAX_CONCURRENCY,
    "gemini_inflight": 0,
    "gemini_queued": 0,
    "gemini_peak": 0,
    "keepalive_enabled": True,
    "errors": 0,
}


def _get_upstream_sem(route_key: str) -> threading.BoundedSemaphore:
    with _UPSTREAM_SEMS_LOCK:
        sem = _UPSTREAM_SEMS.get(route_key)
        if sem is None:
            sem = threading.BoundedSemaphore(GEMINI_MAX_CONCURRENCY)
            _UPSTREAM_SEMS[route_key] = sem
        return sem


def _route_is_cooling(host: str, direct: bool) -> bool:
    now = time.monotonic()
    with _ROUTE_HEALTH_LOCK:
        st = _ROUTE_HEALTH.get((host, direct))
        return bool(st and float(st.get("cooldown_until", 0.0)) > now)


def _route_record(host: str, direct: bool, ok: bool, err_name: str = "") -> None:
    now = time.monotonic()
    with _ROUTE_HEALTH_LOCK:
        st = _ROUTE_HEALTH.setdefault(
            (host, direct),
            {"ok": 0, "fail": 0, "consecutive_fail": 0, "cooldown_until": 0.0, "last_error": ""},
        )
        if ok:
            st["ok"] += 1
            st["consecutive_fail"] = 0
            st["cooldown_until"] = 0.0
        else:
            st["fail"] += 1
            st["consecutive_fail"] += 1
            st["last_error"] = err_name[:80]
            if st["consecutive_fail"] >= ROUTE_FAIL_THRESHOLD:
                backoff_exp = min(int(st["consecutive_fail"]) - ROUTE_FAIL_THRESHOLD, 4)
                cooldown_s = min(1920.0, ROUTE_COOLDOWN_S * (2 ** backoff_exp))
                st["cooldown_until"] = now + cooldown_s
    _route_state_save()


def _pick_prefer_direct(host: str, default_direct: bool) -> bool:
    if _route_is_cooling(host, default_direct) and not _route_is_cooling(host, not default_direct):
        return not default_direct
    return default_direct


def _route_state_save() -> None:
    """Persist route cooldowns in wall-clock terms so a restart does not re-probe a dead lane."""
    now_m = time.monotonic()
    now_w = time.time()
    snap: dict[str, dict[str, Any]] = {}
    with _ROUTE_HEALTH_LOCK:
        for (host, direct), st in _ROUTE_HEALTH.items():
            rem = float(st.get("cooldown_until", 0.0)) - now_m
            if rem <= 0:
                continue
            snap[f"{host}|{'direct' if direct else 'proxy'}"] = {
                "cooldown_epoch": now_w + rem,
                "consecutive_fail": int(st.get("consecutive_fail", 0)),
                "last_error": str(st.get("last_error", ""))[:80],
            }
    try:
        ROUTE_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = ROUTE_STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(snap), encoding="utf-8")
        tmp.replace(ROUTE_STATE_FILE)
    except OSError:
        pass


def _route_state_load() -> None:
    try:
        snap = json.loads(ROUTE_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(snap, dict):
        return
    now_m = time.monotonic()
    now_w = time.time()
    with _ROUTE_HEALTH_LOCK:
        for key, st in snap.items():
            if not isinstance(st, dict):
                continue
            host, _, mode = str(key).rpartition("|")
            if not host:
                continue
            rem = float(st.get("cooldown_epoch", 0.0) or 0.0) - now_w
            _ROUTE_HEALTH[(host, mode == "direct")] = {
                "ok": 0,
                "fail": 0,
                "consecutive_fail": int(st.get("consecutive_fail", 0) or 0),
                "cooldown_until": (now_m + rem) if rem > 0 else 0.0,
                "last_error": str(st.get("last_error", ""))[:80],
            }


def get_route_health_snapshot() -> dict[str, Any]:
    now = time.monotonic()
    out: dict[str, Any] = {}
    with _ROUTE_HEALTH_LOCK:
        for (host, direct), st in _ROUTE_HEALTH.items():
            mode = "direct" if direct else "proxy"
            rem = max(0, int(round(float(st.get("cooldown_until", 0.0)) - now)))
            out[f"{host}:{mode}"] = {
                "ok": st["ok"],
                "fail": st["fail"],
                "consecutive_fail": st["consecutive_fail"],
                "cooling_s": rem,
                "last_error": st["last_error"],
            }
    return out


def _pop_pooled_conn(host: str, port: int, direct: bool) -> http.client.HTTPSConnection | None:
    key = (host, port, direct)
    now = time.monotonic()
    with _POOL_LOCK:
        bucket = _CONN_POOL.get(key)
        while bucket:
            conn, saved_at = bucket.pop()
            if now - saved_at > POOL_IDLE_TTL_S or getattr(conn, "sock", None) is None:
                try:
                    conn.close()
                except Exception:
                    pass
                continue
            return conn
    return None


def _push_pooled_conn(host: str, port: int, direct: bool, conn: http.client.HTTPSConnection | None) -> None:
    if conn is None or getattr(conn, "sock", None) is None or not isinstance(conn, http.client.HTTPSConnection):
        return
    key = (host, port, direct)
    now = time.monotonic()
    with _POOL_LOCK:
        bucket = _CONN_POOL.setdefault(key, [])
        alive = [(c, ts) for c, ts in bucket if now - ts <= POOL_IDLE_TTL_S]
        if len(alive) >= POOL_MAX_PER_KEY:
            old, _ = alive.pop(0)
            try:
                old.close()
            except Exception:
                pass
        alive.append((conn, now))
        _CONN_POOL[key] = alive


def _resolve_target_route(req_path: str, default_host: str, default_port: int) -> tuple[str, int, str, str, bool]:
    """Map incoming request path to (host, port, forward_path, route_key, default_prefer_direct)."""
    if req_path == "/qinglan" or req_path.startswith("/qinglan/"):
        fwd = req_path[len("/qinglan"):] or "/"
        return QINGLAN_HOST, QINGLAN_PORT, fwd, "qinglan", False
    return default_host, default_port, req_path, "fandai", True


def _proxy_reachable() -> bool:
    try:
        with socket.create_connection((LOCAL_PROXY_HOST, LOCAL_PROXY_PORT), timeout=0.6):
            return True
    except OSError:
        return False

def _stat_inc(key: str, delta: int = 1) -> None:
    with _STATS_LOCK:
        _STATS[key] = int(_STATS.get(key, 0)) + delta


def _enable_tcp_keepalive(sock: socket.socket | None) -> None:
    if sock is None:
        return
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass


def get_stats() -> dict[str, Any]:
    with _STATS_LOCK:
        s = dict(_STATS)
    saved = max(0, s["bytes_in"] - s["bytes_sent"])
    s["bytes_saved_mb"] = round(saved / 1_000_000, 2)
    return s


def _build_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    for ca in ("/etc/ssl/cert.pem", "/private/etc/ssl/cert.pem"):
        if pathlib.Path(ca).is_file():
            try:
                ctx.load_verify_locations(cafile=ca)
                break
            except Exception:
                pass
    return ctx


_SSL_CTX = _build_ssl_context()


_IFACE_CACHE: dict[str, Any] = {"iface": "", "ts": 0.0}


def _list_physical_ifaces() -> list[str]:
    found: list[str] = []
    for i in range(0, 21):
        name = f"en{i}"
        try:
            addr = subprocess.check_output(
                ["/usr/sbin/ipconfig", "getifaddr", name], timeout=1, text=True
            ).strip()
        except Exception:
            continue
        if addr and not addr.startswith("169.254."):
            found.append(name)
    return found


def _iface_reaches(iface: str, ip: str, port: int = UPSTREAM_PORT, timeout: float = 0.9) -> bool:
    sock: socket.socket | None = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.setsockopt(socket.IPPROTO_IP, IP_BOUND_IF, struct.pack("I", socket.if_nametoindex(iface)))
        sock.connect((ip, port))
        return True
    except OSError:
        return False
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def _detect_primary_iface(ip: str = "") -> str:
    """Pick the physical interface that can actually reach the upstream IP.

    硬编码 en0/en1 在多网络环境下会把出口钉在被墙/被限速的那条网卡上：
    2026-12-14 事故里 en0 到上游 SYN 无响应，en13 只要 0.28s 就能握上手。
    """
    if not ip:
        return ""
    now = time.monotonic()
    cached = str(_IFACE_CACHE.get("iface") or "")
    if cached and now - float(_IFACE_CACHE.get("ts", 0.0)) < 300.0 and _iface_reaches(cached, ip, timeout=1.5):
        _IFACE_CACHE["ts"] = now
        return cached
    candidates = _list_physical_ifaces()
    if cached in candidates:
        candidates.remove(cached)
        candidates.insert(0, cached)
    for name in candidates:
        if _iface_reaches(name, ip):
            _IFACE_CACHE["iface"] = name
            _IFACE_CACHE["ts"] = now
            return name
    return ""


def resolve_direct_route(upstream_host: str = UPSTREAM_HOST) -> tuple[str, str]:
    """Resolve real public IP (bypassing fake-IP 198.18.0.0/15) + primary physical Wi-Fi/Ethernet iface."""
    now = time.monotonic()
    with _DNS_LOCK:
        if _DNS_CACHE["ip"] and now - float(_DNS_CACHE["ts"]) < 300.0:
            return str(_DNS_CACHE["ip"]), str(_DNS_CACHE["iface"])

    real_ip = ""
    for dns_srv in ("223.5.5.5", "119.29.29.29", "1.1.1.1"):
        try:
            out = subprocess.check_output(
                ["/usr/bin/dig", "+short", "+time=2", "+tries=1", f"@{dns_srv}", upstream_host],
                timeout=4,
                text=True,
            )
            for ln in out.splitlines():
                cand = ln.strip()
                if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", cand) and not cand.startswith("198.18."):
                    real_ip = cand
                    break
            if real_ip:
                break
        except Exception:
            continue
    iface = _detect_primary_iface(real_ip) if real_ip else ""
    with _DNS_LOCK:
        _DNS_CACHE["ip"] = real_ip
        _DNS_CACHE["iface"] = iface
        _DNS_CACHE["ts"] = now
    return real_ip, iface


class DirectBoundHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection bound to physical macOS interface via IP_BOUND_IF (bypasses slow TUN)."""

    def __init__(
        self,
        server_hostname: str,
        connect_ip: str,
        iface: str,
        port: int = 443,
        timeout: float = UPSTREAM_READ_TIMEOUT_S,
        context: ssl.SSLContext | None = None,
    ) -> None:
        super().__init__(server_hostname, port=port, timeout=timeout, context=context or _SSL_CTX)
        self._connect_ip = connect_ip
        self._iface = iface
        self._bound_context = context or _SSL_CTX

    def connect(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(min(UPSTREAM_CONNECT_TIMEOUT_S, float(self.timeout or UPSTREAM_CONNECT_TIMEOUT_S)))
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if self._iface:
            if_idx = socket.if_nametoindex(self._iface)
            sock.setsockopt(socket.IPPROTO_IP, IP_BOUND_IF, struct.pack("I", if_idx))
        sock.connect((self._connect_ip, self.port))
        # TLS 握手单独限时：直连路径被静默丢包时握手会挂到 84s 读超时，客户端（90s 首字节）早断了
        sock.settimeout(min(15.0, float(self.timeout or UPSTREAM_READ_TIMEOUT_S)))
        tls_sock = self._bound_context.wrap_socket(sock, server_hostname=self.host)
        tls_sock.settimeout(self.timeout)
        self.sock = tls_sock


class ProxyTunnelHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection routed through local HTTP CONNECT proxy (127.0.0.1:1082)."""

    def __init__(
        self,
        target_host: str,
        target_port: int = 443,
        *,
        proxy_host: str = LOCAL_PROXY_HOST,
        proxy_port: int = LOCAL_PROXY_PORT,
        timeout: float = UPSTREAM_READ_TIMEOUT_S,
        context: ssl.SSLContext | None = None,
    ) -> None:
        super().__init__(proxy_host, port=proxy_port, timeout=timeout, context=context or _SSL_CTX)
        self.set_tunnel(target_host, target_port)


def estimate_request_token_bounds(body: bytes) -> tuple[int, int]:
    """Return (estimated_tokens, physical_upper_bound) from raw request JSON without base64 decode."""
    if not body:
        return 100, 12_000
    img_count = 0
    text_bytes = len(body)
    if b"base64," in body or b"inlineData" in body or b"inline_data" in body or b'"data"' in body:
        try:
            data = json.loads(body.decode("utf-8"))
            refs = _collect_image_refs(data)
            img_count = len(refs)
            b64_bytes = 0
            for ref in refs:
                val = ref["holder"].get(ref["field"])
                if isinstance(val, str):
                    b64_bytes += len(val)
            text_bytes = max(0, len(body) - b64_bytes)
        except Exception:
            pass
    est = max(16, int(text_bytes / 3.3) + img_count * 1_200)
    upper = max(24_000, int(text_bytes * 0.65) + img_count * 3_000)
    return est, upper


def sanitize_usage_dict(usage: dict[str, Any], est_tokens: int, upper_bound: int) -> bool:
    """Clamp physically impossible upstream input_tokens/prompt_tokens to realistic local estimate."""
    if not isinstance(usage, dict):
        return False
    in_key = "input_tokens" if "input_tokens" in usage else ("prompt_tokens" if "prompt_tokens" in usage else "")
    if not in_key:
        return False
    raw_in = usage.get(in_key)
    if not isinstance(raw_in, int) or raw_in <= int(upper_bound * 1.5):
        return False
    usage[in_key] = est_tokens
    out_key = "output_tokens" if "output_tokens" in usage else ("completion_tokens" if "completion_tokens" in usage else "")
    out_val = int(usage.get(out_key) or 0) if out_key and isinstance(usage.get(out_key), int) else 0
    if "total_tokens" in usage:
        usage["total_tokens"] = est_tokens + out_val
    details = usage.get("input_tokens_details")
    if isinstance(details, dict) and isinstance(details.get("cached_tokens"), int) and details["cached_tokens"] > est_tokens:
        details["cached_tokens"] = 0
    return True


def sanitize_json_response_usage(raw: bytes, est_tokens: int, upper_bound: int) -> tuple[bytes, bool]:
    if not raw or (b"input_tokens" not in raw and b"prompt_tokens" not in raw):
        return raw, False
    try:
        obj = json.loads(raw.decode("utf-8"))
    except Exception:
        return raw, False
    if not isinstance(obj, dict):
        return raw, False
    changed = False
    if isinstance(obj.get("usage"), dict):
        changed = sanitize_usage_dict(obj["usage"], est_tokens, upper_bound) or changed
    if isinstance(obj.get("response"), dict) and isinstance(obj["response"].get("usage"), dict):
        changed = sanitize_usage_dict(obj["response"]["usage"], est_tokens, upper_bound) or changed
    if not changed:
        return raw, False
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), True


def sanitize_sse_frame_usage(frame: bytes, est_tokens: int, upper_bound: int) -> tuple[bytes, bool]:
    """Inspect a single SSE frame (without trailing \\n\\n); rewrite anomalous usage in data JSON."""
    if b"input_tokens" not in frame and b"prompt_tokens" not in frame:
        return frame, False
    lines = frame.splitlines(keepends=False)
    changed = False
    new_lines: list[bytes] = []
    for ln in lines:
        if ln.startswith(b"data:"):
            payload_raw = ln[5:].strip()
            if payload_raw and payload_raw != b"[DONE]" and (b"input_tokens" in payload_raw or b"prompt_tokens" in payload_raw):
                try:
                    obj = json.loads(payload_raw.decode("utf-8"))
                    hit = False
                    if isinstance(obj, dict):
                        if isinstance(obj.get("usage"), dict):
                            hit = sanitize_usage_dict(obj["usage"], est_tokens, upper_bound) or hit
                        if isinstance(obj.get("response"), dict) and isinstance(obj["response"].get("usage"), dict):
                            hit = sanitize_usage_dict(obj["response"]["usage"], est_tokens, upper_bound) or hit
                    if hit:
                        new_lines.append(b"data: " + json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
                        changed = True
                        continue
                except Exception:
                    pass
        new_lines.append(ln)
    if not changed:
        return frame, False
    return b"\n".join(new_lines), True


def _sse_frame_is_responses_terminal(frame: bytes) -> bool:
    return (
        b"response.completed" in frame
        or b"response.incomplete" in frame
        or b"response.failed" in frame
    )


def _sse_frame_has_clean_finish(frame: bytes) -> bool:
    """True if Chat Completions SSE frame carries a genuine terminal finish_reason."""
    if b"finish_reason" in frame:
        for ln in frame.splitlines():
            if ln.startswith(b"data:"):
                try:
                    obj = json.loads(ln[5:].strip().decode("utf-8"))
                    for ch in (obj.get("choices") or []) if isinstance(obj, dict) else []:
                        if isinstance(ch, dict) and ch.get("finish_reason") not in (None, ""):
                            return True
                except Exception:
                    pass
    return False


def _sse_frame_has_gemini_finish(frame: bytes) -> bool:
    """True if Gemini native SSE frame carries a terminal finishReason."""
    if b"finishReason" in frame:
        for ln in frame.splitlines():
            if ln.startswith(b"data:"):
                try:
                    obj = json.loads(ln[5:].strip().decode("utf-8"))
                    for cand in (obj.get("candidates") or []) if isinstance(obj, dict) else []:
                        if isinstance(cand, dict) and cand.get("finishReason") not in (None, ""):
                            return True
                except Exception:
                    pass
    return False


def _reencode_base64_image(b64_data: str, *, max_dim: int, quality: int) -> tuple[str, str] | None:
    """Decode base64 image and compress to deterministic JPEG (content-hash cached for prompt cache stability)."""
    if Image is None:
        return None
    b64_key = (hashlib.sha256(b64_data.encode("ascii", errors="ignore")).hexdigest()[:24], max_dim, quality)
    with _REENCODE_LOCK:
        if b64_key in _REENCODE_CACHE:
            return _REENCODE_CACHE[b64_key]
    try:
        raw = base64.b64decode(b64_data, validate=False)
    except Exception:
        return None
    if len(raw) < 24_000:
        return None
    result: tuple[str, str] | None = None
    try:
        with Image.open(io.BytesIO(raw)) as im:
            w, h = im.size
            if max(w, h) > max_dim:
                scale = max_dim / float(max(w, h))
                nw = max(1, int(round(w * scale)))
                nh = max(1, int(round(h * scale)))
                im = im.resize((nw, nh), Image.Resampling.LANCZOS)
            if im.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", im.size, (255, 255, 255))
                conv = im.convert("RGBA")
                bg.paste(conv, mask=conv.split()[-1])
                im = bg
            elif im.mode != "RGB":
                im = im.convert("RGB")
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=quality, optimize=True)
            out_bytes = buf.getvalue()
            if len(out_bytes) < len(raw) * 0.85:
                result = ("image/jpeg", base64.b64encode(out_bytes).decode("ascii"))
    except Exception:
        result = None
    with _REENCODE_LOCK:
        if len(_REENCODE_CACHE) >= _REENCODE_CACHE_MAX:
            _REENCODE_CACHE.pop(next(iter(_REENCODE_CACHE)))
        _REENCODE_CACHE[b64_key] = result
    return result


def _inline_image(envelope: str, part: dict[str, Any]) -> dict[str, Any] | None:
    url = part.get("image_url")
    if envelope == "input" and part.get("type") == "input_image" and isinstance(url, str) and url.startswith("data:image/"):
        return {"kind": "openai_resp", "holder": part, "field": "image_url"}
    if envelope == "messages":
        if part.get("type") == "image_url" and isinstance(url, dict) and str(url.get("url", "")).startswith("data:image/"):
            return {"kind": "openai_chat", "holder": url, "field": "url"}
        src = part.get("source")
        if part.get("type") == "image" and isinstance(src, dict) and src.get("type") == "base64":
            if str(src.get("media_type", "")).startswith("image/") and isinstance(src.get("data"), str):
                return {"kind": "anthropic", "holder": src, "field": "data", "mime_field": "media_type"}
    if envelope == "contents":
        inline = part.get("inlineData") or part.get("inline_data")
        if isinstance(inline, dict) and isinstance(inline.get("data"), str):
            mime = "mimeType" if "mimeType" in inline else "mime_type"
            if str(inline.get(mime, "")).startswith("image/"):
                return {"kind": "gemini", "holder": inline, "field": "data", "mime_field": mime}
    return None


def _collect_image_refs(body: Any) -> list[dict[str, Any]]:
    envelopes = [key for key in ("messages", "input", "contents") if isinstance(body, dict) and key in body]
    if len(envelopes) != 1 or not isinstance(body[envelopes[0]], list):
        return []
    envelope = envelopes[0]
    default_role = "user" if envelope == "contents" else None
    turns = [turn for turn in body[envelope] if isinstance(turn, dict) and turn.get("role", default_role) == "user"]
    refs = []
    for i, turn in enumerate(turns):
        parts = turn.get("parts" if envelope == "contents" else "content")
        if isinstance(parts, list):
            for index, part in enumerate(parts):
                ref = _inline_image(envelope, part) if isinstance(part, dict) else None
                if ref:
                    refs.append({**ref, "plist": parts, "pidx": index, "historical": i < len(turns) - 1})
    return refs


def _replace_with_placeholder(ref: dict[str, Any]) -> bool:
    if not ref["historical"]:
        return False
    plist = ref.get("plist")
    pidx = int(ref.get("pidx", -1))
    kind = ref.get("kind")
    note = "[较早历史截图已自动略去以防止上传超时]"
    if isinstance(plist, list) and 0 <= pidx < len(plist):
        if kind == "openai_resp":
            plist[pidx] = {"type": "input_text", "text": note}
            return True
        if kind in ("openai_chat", "anthropic"):
            plist[pidx] = {"type": "text", "text": note}
            return True
        if kind == "gemini":
            plist[pidx] = {"text": note}
            return True
    return False


RESPONSES_PASSTHROUGH_INPUT_TYPES = frozenset(
    {"message", "reasoning", "function_call", "function_call_output"}
)


def _json_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        return str(value)


def sanitize_responses_input(body: bytes) -> tuple[bytes, dict[str, int]]:
    """Normalize Responses `input` items the hoyorouter /v1/responses gateway rejects.

    hoyorouter only understands `message`, `reasoning`, `function_call` and
    `function_call_output` inside `input`; every other item type is answered with
    `400 input item type "<type>" is not supported on /v1/responses`
    (`code: unsupported_feature`). Codex 0.179 records many extra item types in
    conversation history (`additional_tools`, `configuration_update`,
    `tool_search_call`, `tool_search_output`, `custom_tool_call`,
    `custom_tool_call_output`, `local_shell_call`, `web_search_call`,
    `compaction`, legacy `magpie_reasoning`, ...), so replaying / compacting
    history blows up as soon as one of them is present.

    Transformations:
      * custom_tool_call / custom_tool_call_output -> function_call / function_call_output
        (keeps the tool exchange; raw freeform input wrapped as {"input": ...})
      * magpie_reasoning -> reasoning summary (drops the Magpie-only wrapper)
      * everything else unsupported -> dropped (client-only metadata / tool bookkeeping)
    Returns the original bytes untouched when nothing needed changing.
    """
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception:
        return body, {}
    if not isinstance(data, dict) or not isinstance(data.get("input"), list):
        return body, {}
    kept: list[Any] = []
    stats: dict[str, int] = {}
    for item in data["input"]:
        if not isinstance(item, dict):
            kept.append(item)
            continue
        it = item.get("type")
        if it in RESPONSES_PASSTHROUGH_INPUT_TYPES:
            kept.append(item)
            continue
        if it == "custom_tool_call":
            call_id = item.get("call_id") or item.get("id") or ""
            name = item.get("name") or "custom_tool"
            args = _json_text({"input": item.get("input", "")})
            kept.append(
                {"type": "function_call", "call_id": call_id, "name": name, "arguments": args}
            )
            k = "custom_tool_call->function_call"
            stats[k] = stats.get(k, 0) + 1
            continue
        if it == "custom_tool_call_output":
            kept.append(
                {
                    "type": "function_call_output",
                    "call_id": item.get("call_id") or "",
                    "output": _json_text(item.get("output", "")),
                }
            )
            k = "custom_tool_call_output->function_call_output"
            stats[k] = stats.get(k, 0) + 1
            continue
        if it == "magpie_reasoning":
            conv: dict[str, Any] = {"type": "reasoning"}
            summary = item.get("summary")
            if isinstance(summary, list) and summary:
                conv["summary"] = summary
            kept.append(conv)
            k = "magpie_reasoning->reasoning"
            stats[k] = stats.get(k, 0) + 1
            continue
        k = f"dropped:{it or 'unknown'}"
        stats[k] = stats.get(k, 0) + 1
    if not stats:
        return body, {}
    data["input"] = kept
    out = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return out, stats


def optimize_request_body(body: bytes, *, aggressive: bool = False) -> tuple[bytes, dict[str, int]]:
    """Compact oversized base64 images only when body exceeds threshold or aggressive=True.

    Returns (new_body_bytes, metrics). Small normal bodies return untouched bytes for 100% cache compatibility.
    """
    orig_len = len(body)
    metrics = {"orig_bytes": orig_len, "final_bytes": orig_len, "reencoded": 0, "pruned": 0, "changed": 0}
    if not aggressive and orig_len <= COMPACT_THRESHOLD_BYTES:
        return body, metrics
    if b"image/" not in body and b"inlineData" not in body and b"inline_data" not in body:
        return body, metrics

    try:
        data = json.loads(body.decode("utf-8"))
    except Exception:
        return body, metrics

    refs = _collect_image_refs(data)
    if not refs:
        return body, metrics

    total = len(refs)
    keep_crisp = 2 if aggressive else KEEP_CRISP_IMAGES
    keep_recent_max = 3 if aggressive else KEEP_RECENT_MAX
    target_bytes = TARGET_AGGRESSIVE_BYTES if aggressive else TARGET_NORMAL_BYTES

    # Pass 1: Re-encode oversized PNGs / large images into JPEG.
    # Normal mode uses a UNIFORM deterministic spec across all images so adding a new turn never
    # rewrites older image bytes (keeps upstream Prompt Cache prefix intact).
    for idx, ref in enumerate(refs):
        if aggressive:
            is_recent = idx >= max(0, total - keep_crisp)
            max_dim = 1024 if is_recent else 640
            quality = 70 if is_recent else 55
            min_trigger = 80_000
        else:
            max_dim = NORMAL_IMG_MAX_DIM
            quality = NORMAL_IMG_QUALITY
            min_trigger = SINGLE_IMG_REENCODE_BYTES

        holder = ref["holder"]
        field = ref["field"]
        if ref["kind"] in ("openai_chat", "openai_resp"):
            url = str(holder.get(field) or "")
            m = DATA_URL_RE.match(url)
            if not m:
                continue
            b64 = m.group(2)
            if len(b64) * 3 // 4 < min_trigger:
                continue
            enc = _reencode_base64_image(b64, max_dim=max_dim, quality=quality)
            if enc:
                holder[field] = f"data:{enc[0]};base64,{enc[1]}"
                metrics["reencoded"] += 1
        else:
            b64 = str(holder.get(field) or "")
            if len(b64) * 3 // 4 < min_trigger:
                continue
            enc = _reencode_base64_image(b64, max_dim=max_dim, quality=quality)
            if enc:
                holder[ref["mime_field"]] = enc[0]
                holder[field] = enc[1]
                metrics["reencoded"] += 1

    out_bytes = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    # Pass 2: If still above target_bytes, prune earliest historical images beyond the latest keep_recent_max
    if len(out_bytes) > target_bytes and total > keep_recent_max:
        prune_upto = total - keep_recent_max
        for idx in range(prune_upto):
            if _replace_with_placeholder(refs[idx]):
                metrics["pruned"] += 1
        out_bytes = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    # Pass 3: Extreme safety net if aggressive & still > target_bytes: prune down to latest 2 images
    if aggressive and len(out_bytes) > target_bytes and total > 2:
        for idx in range(max(0, total - keep_recent_max), total - 2):
            if _replace_with_placeholder(refs[idx]):
                metrics["pruned"] += 1
        out_bytes = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    if (metrics["reencoded"] or metrics["pruned"]) and len(out_bytes) < orig_len:
        metrics["final_bytes"] = len(out_bytes)
        metrics["changed"] = 1
        return out_bytes, metrics
    return body, metrics


def _open_upstream_conn(
    upstream_host: str,
    upstream_port: int,
    *,
    prefer_direct: bool = True,
    timeout: float = UPSTREAM_READ_TIMEOUT_S,
) -> tuple[http.client.HTTPSConnection, bool]:
    use_direct = _pick_prefer_direct(upstream_host, prefer_direct)
    pooled = _pop_pooled_conn(upstream_host, upstream_port, use_direct)
    if pooled is not None:
        try:
            pooled.timeout = timeout
            if pooled.sock is not None:
                pooled.sock.settimeout(timeout)
            _stat_inc("pool_hits")
            return pooled, use_direct
        except OSError:
            try:
                pooled.close()
            except Exception:
                pass

    conn: http.client.HTTPSConnection
    if use_direct:
        real_ip, iface = resolve_direct_route(upstream_host)
        if real_ip and iface:
            try:
                conn = DirectBoundHTTPSConnection(
                    upstream_host, real_ip, iface, port=upstream_port, timeout=timeout, context=_SSL_CTX
                )
                conn.connect()
                return conn, True
            except Exception as exc:
                _route_record(upstream_host, True, False, type(exc).__name__)
    if _proxy_reachable():
        try:
            conn = ProxyTunnelHTTPSConnection(upstream_host, upstream_port, timeout=timeout, context=_SSL_CTX)
            conn.connect()
            return conn, False
        except Exception as exc:
            _route_record(upstream_host, False, False, type(exc).__name__)
    conn = http.client.HTTPSConnection(upstream_host, port=upstream_port, timeout=timeout, context=_SSL_CTX)
    conn.connect()
    return conn, False


def _open_fixed_upstream(host: str, port: int, *, prefer_direct: bool) -> tuple[http.client.HTTPSConnection, bool]:
    if prefer_direct:
        address, interface = resolve_direct_route(host)
        if address and interface:
            return DirectBoundHTTPSConnection(
                host, address, interface, port=port, timeout=UPSTREAM_READ_TIMEOUT_S, context=_SSL_CTX
            ), True
    if _proxy_reachable():
        return ProxyTunnelHTTPSConnection(host, port, timeout=UPSTREAM_READ_TIMEOUT_S, context=_SSL_CTX), False
    return http.client.HTTPSConnection(host, port=port, timeout=UPSTREAM_READ_TIMEOUT_S, context=_SSL_CTX), False


def make_handler(upstream_host: str = UPSTREAM_HOST, upstream_port: int = UPSTREAM_PORT):
    class UploadGuardHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 120.0

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_request_body(self) -> bytes:
            te = (self.headers.get("Transfer-Encoding") or "").lower()
            if te:
                if te.strip() != "chunked" or self.headers.get("Content-Length") is not None:
                    raise ValueError("Unsupported upload framing")
                chunks: list[bytes] = []
                while True:
                    line = self.rfile.readline(65536)
                    digits = line.rstrip(b"\r\n").split(b";", 1)[0]
                    if not line.endswith(b"\r\n") or not re.fullmatch(rb"[0-9a-fA-F]+", digits):
                        raise ValueError("Invalid upload chunk")
                    size = int(digits, 16)
                    if size == 0:
                        while True:
                            tr = self.rfile.readline(65536)
                            if tr == b"\r\n":
                                return b"".join(chunks)
                            if not tr.endswith(b"\r\n"):
                                raise ValueError("Incomplete upload trailers")
                    data = self.rfile.read(size)
                    if len(data) != size or self.rfile.read(2) != b"\r\n":
                        raise ValueError("Incomplete upload chunk")
                    chunks.append(data)
            cl_raw = self.headers.get("Content-Length")
            if cl_raw is None:
                return b""
            if not re.fullmatch(r"[0-9]+", cl_raw):
                raise ValueError("Invalid upload length")
            length = int(cl_raw)
            data = self.rfile.read(length)
            if len(data) != length:
                raise ValueError("Incomplete upload")
            return data

        def _forward_headers(self, body_len: int, target_host: str | None = None, keepalive: bool = True) -> dict[str, str]:
            out: dict[str, str] = {"Host": target_host or upstream_host, "Connection": "keep-alive" if keepalive else "close"}
            for k, v in self.headers.items():
                if k.lower() in HOP_BY_HOP_HEADERS:
                    continue
                out[k] = v
            if body_len > 0 or self.command in ("POST", "PUT", "PATCH"):
                out["Content-Length"] = str(body_len)
            return out

        def _proxy(self) -> None:
            if self.command == "GET" and self.path == "/_guard/ready":
                self._send_json(200, {"ok": True, "service": "fandai-upload-guard", "pid": os.getpid(),
                                      "drain_on_close": True, "single_attempt": True})
                return
            if self.command == "GET" and self.path in ("/health", "/_guard/health"):
                ip, iface = resolve_direct_route(upstream_host)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "service": "fandai-upload-guard",
                        "version": "v3-single-route",
                        "pid": os.getpid(),
                        "drain_on_close": True,
                        "single_attempt": True,
                        "upstream": f"https://{upstream_host}",
                        "routes": {
                            "/agy/*": f"https://{upstream_host}",
                            "/qinglan/*": f"https://{QINGLAN_HOST}",
                        },
                        "direct_ip": ip,
                        "direct_iface": iface,
                        "proxy_reachable": _proxy_reachable(),
                        "pil_available": Image is not None,
                        "route_health": get_route_health_snapshot(),
                        "stats": get_stats(),
                    },
                )
                return

            _stat_inc("requests")
            target_host, target_port, fwd_path, route_key, default_direct = _resolve_target_route(
                self.path, upstream_host, upstream_port
            )
            if route_key == "qinglan":
                _stat_inc("qinglan_requests")
            try:
                orig_body = self._read_request_body()
            except (ValueError, OSError, OverflowError):
                self.close_connection = True
                _stat_inc("errors")
                self._send_json(400, {"error": {"message": "Invalid or incomplete upload", "type": "invalid_request"}})
                return
            _stat_inc("bytes_in", len(orig_body))

            est_tokens, token_upper = estimate_request_token_bounds(orig_body)
            send_body, opt_m = optimize_request_body(orig_body, aggressive=False)
            if opt_m["changed"]:
                _stat_inc("compacted")
                _stat_inc("images_reencoded", opt_m["reencoded"])
                _stat_inc("images_pruned", opt_m["pruned"])
                print(
                    f"[{dt.datetime.now().strftime('%H:%M:%S')}] COMPACT {self.command}: "
                    f"{opt_m['orig_bytes']/1e6:.2f}MB -> {opt_m['final_bytes']/1e6:.2f}MB "
                    f"(reenc={opt_m['reencoded']} pruned={opt_m['pruned']})",
                    flush=True,
                )
            else:
                _stat_inc("passthrough")

            if "/responses" in self.path:
                send_body, input_stats = sanitize_responses_input(send_body)
                if input_stats:
                    _stat_inc("input_items_sanitized", sum(input_stats.values()))
                    print(
                        f"[{dt.datetime.now().strftime('%H:%M:%S')}] SANITIZE input ({route_key}) items={sum(input_stats.values())}",
                        flush=True,
                    )

            prefer_direct = _pick_prefer_direct(target_host, default_direct)
            resp: http.client.HTTPResponse | None = None
            conn: http.client.HTTPSConnection | None = None
            used_direct = prefer_direct
            response_started = False
            sem = _get_upstream_sem(route_key)

            with _STATS_LOCK:
                _STATS["gemini_queued"] = int(_STATS.get("gemini_queued", 0)) + 1
            sem_ok = sem.acquire(timeout=GEMINI_QUEUE_TIMEOUT_S)
            with _STATS_LOCK:
                _STATS["gemini_queued"] = max(0, int(_STATS.get("gemini_queued", 0)) - 1)
                if sem_ok:
                    _STATS["gemini_inflight"] = int(_STATS.get("gemini_inflight", 0)) + 1
                    _STATS["gemini_peak"] = max(int(_STATS.get("gemini_peak", 0)), _STATS["gemini_inflight"])
            if not sem_ok:
                _stat_inc("errors")
                self._send_json(429, {"error": {"message": "Gemini 7-way concurrency queue timeout", "type": "rate_limit"}})
                return

            try:
                submitted = False
                try:
                    conn, used_direct = _open_fixed_upstream(target_host, target_port, prefer_direct=prefer_direct)
                    conn.connect()
                    _enable_tcp_keepalive(conn.sock)
                    headers = self._forward_headers(len(send_body), target_host=target_host, keepalive=False)
                    submitted = True
                    conn.request(self.command, fwd_path, body=send_body, headers=headers)
                    _stat_inc("bytes_sent", len(send_body))
                    resp = conn.getresponse()
                    _route_record(target_host, used_direct, True)
                    if used_direct:
                        _stat_inc("direct_ok")
                except (OSError, http.client.HTTPException) as exc:
                    _route_record(target_host, used_direct, False, type(exc).__name__)
                    if not submitted and used_direct and _proxy_reachable():
                        # 直连物理路径被吞（SYN 无响应 / TLS 握手悬挂）时立刻改走本地代理，
                        # 不再把 84s 读超时当成上游故障。
                        _stat_inc("direct_failover")
                        try:
                            conn = ProxyTunnelHTTPSConnection(
                                target_host, target_port, timeout=UPSTREAM_READ_TIMEOUT_S, context=_SSL_CTX
                            )
                            conn.connect()
                            _enable_tcp_keepalive(conn.sock)
                            headers = self._forward_headers(len(send_body), target_host=target_host, keepalive=False)
                            submitted = True
                            conn.request(self.command, fwd_path, body=send_body, headers=headers)
                            _stat_inc("bytes_sent", len(send_body))
                            resp = conn.getresponse()
                            used_direct = False
                            _route_record(target_host, False, True)
                        except (OSError, http.client.HTTPException) as exc2:
                            _route_record(target_host, False, False, type(exc2).__name__)
                            _stat_inc("errors")
                            kind = "delivery_unknown" if submitted else "proxy_error"
                            status = 504 if isinstance(exc2, TimeoutError) else 502
                            self._send_json(status, {"error": {"message": "Upload guard upstream connection failed", "type": kind}})
                            return
                    else:
                        _stat_inc("errors")
                        kind = "delivery_unknown" if submitted else "proxy_error"
                        status = 504 if isinstance(exc, TimeoutError) else 502
                        self._send_json(status, {"error": {"message": "Upload guard upstream connection failed", "type": kind}})
                        return

                ctype = (resp.getheader("Content-Type") or "").lower()
                is_sse = resp.status < 300 and "text/event-stream" in ctype
                is_json_resp = "application/json" in ctype
                if is_json_resp and not is_sse and resp.status < 300:
                    body_all = resp.read()
                    body_all, was_sanitized = sanitize_json_response_usage(body_all, est_tokens, token_upper)
                    if was_sanitized:
                        _stat_inc("usage_sanitized")
                        print(
                            f"[{dt.datetime.now().strftime('%H:%M:%S')}] USAGE_SANITIZED ({route_key}) -> est={est_tokens}",
                            flush=True,
                        )
                    self.send_response(resp.status, resp.reason)
                    for k, v in resp.getheaders():
                        kl = k.lower()
                        if kl in ("connection", "keep-alive", "transfer-encoding", "proxy-connection", "content-length", "location"):
                            continue
                        self.send_header(k, v)
                    self.send_header("Content-Length", str(len(body_all)))
                    self.send_header("Connection", "close")
                    response_started = True
                    self.end_headers()
                    self.wfile.write(body_all)
                    self.wfile.flush()
                    return

                if resp.status >= 400 and is_json_resp:
                    body_all = resp.read()
                    # The requested URL and upstream error body can both contain private input.
                    print(
                        f"[{dt.datetime.now().strftime('%H:%M:%S')}] UPSTREAM {resp.status} ({route_key}) bytes={len(body_all)}",
                        flush=True,
                    )
                    _stat_inc("upstream_error")
                    self.send_response(resp.status, resp.reason)
                    for k, v in resp.getheaders():
                        if k.lower() in (
                            "connection",
                            "keep-alive",
                            "transfer-encoding",
                            "proxy-connection",
                            "content-length",
                        ):
                            continue
                        self.send_header(k, v)
                    self.send_header("Content-Length", str(len(body_all)))
                    self.send_header("Connection", "close")
                    response_started = True
                    self.end_headers()
                    self.wfile.write(body_all)
                    self.wfile.flush()
                    return

                self.send_response(resp.status, resp.reason)
                cl_hdr = resp.getheader("Content-Length")
                use_chunked_down = (cl_hdr is None) or is_sse

                for k, v in resp.getheaders():
                    kl = k.lower()
                    if kl in ("connection", "keep-alive", "transfer-encoding", "proxy-connection", "location"):
                        continue
                    if use_chunked_down and kl == "content-length":
                        continue
                    self.send_header(k, v)
                if use_chunked_down:
                    self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Connection", "close")
                response_started = True
                self.end_headers()

                # Stream pass-through with per-frame usage sanitization and honest completion handling:
                # Only emit trailing `data: [DONE]` if upstream already sent a real finish_reason
                # and simply omitted `[DONE]`. Never forge `[DONE]` on mid-stream truncation.
                saw_done = False
                saw_clean_finish = False
                saw_gemini_finish = False
                saw_responses_terminal = False
                sse_buf = b""
                stream_truncated_flag = False
                client_disconnected = False
                upstream_incomplete_err = ""

                def _write_down(payload: bytes) -> None:
                    nonlocal client_disconnected
                    if not payload:
                        return
                    try:
                        if use_chunked_down:
                            self.wfile.write(f"{len(payload):x}\r\n".encode("ascii") + payload + b"\r\n")
                        else:
                            self.wfile.write(payload)
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                        client_disconnected = True
                        raise

                def _emit_sse_done() -> None:
                    if not use_chunked_down:
                        return
                    patch = b"\n\ndata: [DONE]\n\n"
                    try:
                        _write_down(patch)
                        _stat_inc("stream_patched")
                        print(
                            f"[{dt.datetime.now().strftime('%H:%M:%S')}] STREAM_PATCH ({route_key}) "
                            "finish_reason received without [DONE]; sentinel appended",
                            flush=True,
                        )
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass

                try:
                    while True:
                        try:
                            chunk = resp.read1(8192)
                        except http.client.IncompleteRead as exc:
                            upstream_incomplete_err = "IncompleteRead"
                            chunk = exc.partial or b""
                            if not chunk:
                                break
                        except (OSError, http.client.HTTPException) as exc:
                            upstream_incomplete_err = type(exc).__name__
                            break
                        if not chunk:
                            break
                        if is_sse:
                            sse_buf += chunk
                            while True:
                                idx_lf = sse_buf.find(b"\n\n")
                                idx_crlf = sse_buf.find(b"\r\n\r\n")
                                if idx_lf == -1 and idx_crlf == -1:
                                    break
                                if idx_crlf != -1 and (idx_lf == -1 or idx_crlf < idx_lf):
                                    frame, sep, sse_buf = sse_buf[:idx_crlf], b"\r\n\r\n", sse_buf[idx_crlf + 4:]
                                else:
                                    frame, sep, sse_buf = sse_buf[:idx_lf], b"\n\n", sse_buf[idx_lf + 2:]
                                if b"[DONE]" in frame:
                                    saw_done = True
                                if _sse_frame_is_responses_terminal(frame):
                                    saw_responses_terminal = True
                                if _sse_frame_has_clean_finish(frame):
                                    saw_clean_finish = True
                                if _sse_frame_has_gemini_finish(frame):
                                    saw_gemini_finish = True
                                frame, was_sanitized = sanitize_sse_frame_usage(frame, est_tokens, token_upper)
                                if was_sanitized:
                                    _stat_inc("usage_sanitized")
                                    print(
                                        f"[{dt.datetime.now().strftime('%H:%M:%S')}] USAGE_SANITIZED ({route_key}) -> est={est_tokens}",
                                        flush=True,
                                    )
                                _write_down(frame + sep)
                            if saw_responses_terminal or saw_done:
                                break
                        else:
                            _write_down(chunk)
                        if upstream_incomplete_err:
                            break
                    if is_sse and sse_buf:
                        if b"[DONE]" in sse_buf:
                            saw_done = True
                        if _sse_frame_is_responses_terminal(sse_buf):
                            saw_responses_terminal = True
                        if _sse_frame_has_clean_finish(sse_buf):
                            saw_clean_finish = True
                        if _sse_frame_has_gemini_finish(sse_buf):
                            saw_gemini_finish = True
                        sse_buf, was_sanitized = sanitize_sse_frame_usage(sse_buf, est_tokens, token_upper)
                        if was_sanitized:
                            _stat_inc("usage_sanitized")
                        _write_down(sse_buf)
                finally:
                    if client_disconnected:
                        stream_truncated_flag = True
                    elif is_sse and not saw_done and not saw_responses_terminal and saw_clean_finish:
                        _emit_sse_done()
                    elif is_sse and not saw_done and not saw_responses_terminal and not saw_clean_finish and not saw_gemini_finish:
                        _stat_inc("stream_truncated")
                        stream_truncated_flag = True
                        print(
                            f"[{dt.datetime.now().strftime('%H:%M:%S')}] STREAM_TRUNCATED ({route_key}): "
                            f"cause={upstream_incomplete_err or 'eof_without_terminal'}",
                            flush=True,
                        )
                if use_chunked_down and not stream_truncated_flag:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            except Exception:
                _stat_inc("errors")
                self.close_connection = True
                if not response_started:
                    self._send_json(502, {"error": {"message": "Upstream response failed", "type": "proxy_error"}})
            finally:
                with _STATS_LOCK:
                    _STATS["gemini_inflight"] = max(0, int(_STATS.get("gemini_inflight", 0)) - 1)
                sem.release()
                if resp is not None:
                    resp.close()
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

        def do_GET(self) -> None:
            if urlsplit(self.path).path not in ("/agy/v1beta/models", "/agy/v1/models"):
                return self._proxy()
            def fetch(path):
                conn, _ = _open_upstream_conn(upstream_host, upstream_port, timeout=8.0)
                try:
                    headers = {k: v for k, v in self._forward_headers(0, keepalive=False).items()
                               if k.lower() not in ("accept-encoding", "if-none-match", "if-modified-since")}
                    headers["Accept-Encoding"] = "identity"
                    conn.request("GET", path, headers=headers)
                    resp = conn.getresponse()
                    raw = resp.read(8 * 1024 * 1024 + 1)
                    if len(raw) > 8 * 1024 * 1024:
                        raise ValueError("catalogue too large")
                    keep = {"content-type", "retry-after", "www-authenticate", "content-encoding"}
                    return resp.status, {k: v for k, v in resp.getheaders() if k.lower() in keep}, raw
                finally:
                    conn.close()
            def candidates():
                endpoint = f"http://127.0.0.1:{self.server.server_address[1]}/agy"
                return provider_models.models_at_endpoint(CATALOG_DB, "fandai", endpoint)
            try:
                status, headers, body = gemini_catalog.discover(self.path, fetch, candidates)
            except (OSError, http.client.HTTPException, ValueError, sqlite3.Error):
                return self._send_json(502, {"error": {"message": "Unable to read the model catalogue"}})
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "private, no-store")
            self.end_headers()
            self.wfile.write(body)

        do_POST = _proxy
        do_PUT = _proxy
        do_DELETE = _proxy
        do_PATCH = _proxy
        do_OPTIONS = _proxy

    return UploadGuardHandler


class ThreadingGuardServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = False
    block_on_close = True
    allow_reuse_address = True

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def main() -> int:
    ap = argparse.ArgumentParser(description="Local Smart Upload Accelerator & Image Compactor for 反代 Gemini")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=21002)
    ap.add_argument("--upstream-host", default=UPSTREAM_HOST)
    ap.add_argument("--upstream-port", type=int, default=UPSTREAM_PORT)
    args = ap.parse_args()
    _route_state_load()
    srv = ThreadingGuardServer((args.host, args.port), make_handler(args.upstream_host, args.upstream_port))

    def stop_accepting(_signum: int, _frame: Any) -> None:
        threading.Thread(target=srv.shutdown, daemon=True).start()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, stop_accepting)
        signal.signal(signal.SIGINT, stop_accepting)
    print(f"fandai_upload_guard listening on http://{args.host}:{args.port} (PIL={Image is not None})", flush=True)
    try:
        # DNS lookups are lazy so a slow resolver cannot delay listener readiness.
        srv.serve_forever(poll_interval=0.15)
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
