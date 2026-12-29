#!/usr/bin/env python3
"""Standalone Local Model Gateway Engine for Fleet Cockpit (default port 21003).

Reads ~/.cc-switch/cc-switch.db live so Fleet Cockpit can run its own local model
proxy independently of CC Switch.app, with:
- Active provider resolution per app_type (codex / claude / gemini / hermes / workbuddy / dsh)
- Prefix-based model routing (ccs-gemini/*, ccs-deepseek/*, ccs-zhipu/*, ccs-minimax/*, ccs-mimo/*, etc.)
- Verified Codex Responses failover using scoped model and reasoning mappings
- Streaming SSE pass-through (zero-buffering)
- Sanitized failover receipts alongside CC Switch usage telemetry
- Zero secret logging
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import http.client
import http.server
import json
import os
import pathlib
import re
import signal
import socket
import socketserver
import sqlite3
import ssl
import sys
import threading
import time
import urllib.parse
from collections.abc import Mapping
from typing import Any

import chatgpt_oauth_pool
import model_benchmarks
import model_failover
import provider_models
import proxy_request_logger

try:
    import magpie_optimizer
except Exception:
    magpie_optimizer = None  # type: ignore

DEFAULT_DB = pathlib.Path.home() / ".cc-switch/cc-switch.db"
VALID_GATEWAY_MODES = ("embedded", "standalone", "disabled")
_INTAKE_FORBIDDEN_KEYS = frozenset(
    {
        "password",
        "secret",
        "token",
        "api_key",
        "apikey",
        "key",
        "otp",
        "otp_code",
        "verification_code",
        "raw_logs",
        "raw_body",
        "request_body",
        "body",
        "cookie",
        "session_cookie",
        "headers",
        "authorization",
        "passphrase",
        "private_key",
        "credential",
        "credentials",
        "prompt",
        "messages",
        "transcript",
    }
)
_INTAKE_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{12,}|AIza[0-9A-Za-z_-]{16,}|Bearer\s+[A-Za-z0-9._-]{10,}|(?:api_?key|token|secret|password)=[^&\s]{4,})",
    re.IGNORECASE,
)
ROOT = pathlib.Path(__file__).resolve().parents[1]
CACHE_OPT_FILE = ROOT / "state/cache_optimizer.json"

PREFIX_TO_PROVIDER = {
    "ccs-gemini/": "fandai",
    "ccs-gemini-2/": "00000000-0000-4000-8000-000000000008",
    "ccs-deepseek/": "deepseek",
    "ccs-zhipu/": "zhipu",
    "ccs-minimax/": "minimax",
    "ccs-mimo/": "mimo",
    "ccs-kimi/": "kimi",
    "ccs-qwen/": "dashscope",
    "ccs-gpt/": "gpt-official",
    "ccs-claude/": "claude-official",
}

BARE_MODEL_TO_PROVIDER = (
    ("gemini-", "fandai"),
    ("gpt-", "gpt-official"),
    ("o1", "gpt-official"),
    ("o3", "gpt-official"),
    ("o4", "gpt-official"),
    ("deepseek-", "deepseek"),
    ("glm-", "zhipu"),
    ("kimi-", "kimi"),
    ("moonshot-", "kimi"),
    ("qwen", "dashscope"),
    ("minimax", "minimax"),
    ("mimo", "mimo"),
    ("claude-", "claude-official"),
)

GEMINI_MAX_CONCURRENCY = 7
TRANSIENT_STATUSES = (408, 429, 500, 502, 503, 504)
_GEMINI_SEM = threading.BoundedSemaphore(GEMINI_MAX_CONCURRENCY)

_STATS_LOCK = threading.Lock()
_STATS: dict[str, Any] = {
    "started_at": dt.datetime.now().isoformat(timespec="seconds"),
    "requests": 0,
    "ok": 0,
    "failovers": 0,
    "masked_requests": 0,
    "stall_recoveries": 0,
    "retries_total": 0,
    "retries_recovered": 0,
    "oauth_pool_requests": 0,
    "cache_optimized_requests": 0,
    "logged_requests": 0,
    "gemini_max_concurrency": GEMINI_MAX_CONCURRENCY,
    "gemini_inflight": 0,
    "gemini_queued": 0,
    "gemini_peak": 0,
    "keepalive_enabled": True,
    "errors": 0,
    "last_provider": "",
    "last_model": "",
    "last_latency_ms": 0,
}

_DEFAULT_CACHE_OPT = {
    "enabled": True,
    "prompt_cache_key_enabled": True,
    "anthropic_cache_control_enabled": True,
    "session_sticky_account": True,
    "fandai_threshold_mb": 1.4,
}


def load_cache_optimizer_config() -> dict[str, Any]:
    cfg = dict(_DEFAULT_CACHE_OPT)
    if CACHE_OPT_FILE.is_file():
        try:
            raw = json.loads(CACHE_OPT_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k in _DEFAULT_CACHE_OPT:
                    if k in raw:
                        cfg[k] = raw[k]
        except Exception:
            pass
    return cfg


def save_cache_optimizer_config(patch: dict[str, Any]) -> dict[str, Any]:
    cfg = load_cache_optimizer_config()
    for k in ("enabled", "prompt_cache_key_enabled", "anthropic_cache_control_enabled", "session_sticky_account"):
        if k in patch:
            cfg[k] = bool(patch[k])
    CACHE_OPT_FILE.parent.mkdir(parents=True, exist_ok=True)
    CACHE_OPT_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "config": cfg}


def _derive_session_key(headers: Any, req_json: dict[str, Any], model: str) -> str:
    for hk in ("session_id", "session-id", "conversation_id", "x-codex-session-id"):
        val = headers.get(hk)
        if val:
            return f"hdr:{val[:64]}"
    if isinstance(req_json.get("prompt_cache_key"), str) and req_json["prompt_cache_key"]:
        return f"pck:{req_json['prompt_cache_key'][:64]}"
    # Stable fingerprint from system instructions + model to keep multi-turn KV cache warm
    sys_text = ""
    if isinstance(req_json.get("instructions"), str):
        sys_text = req_json["instructions"][:512]
    elif isinstance(req_json.get("system"), str):
        sys_text = req_json["system"][:512]
    elif isinstance(req_json.get("messages"), list) and req_json["messages"]:
        first = req_json["messages"][0]
        if isinstance(first, dict) and first.get("role") in ("system", "developer"):
            sys_text = json.dumps(first.get("content", ""), ensure_ascii=False)[:512]
    if sys_text:
        digest = hashlib.sha256(f"{model}:{sys_text}".encode("utf-8")).hexdigest()[:16]
        return f"sys:{digest}"
    return ""


def optimize_prompt_cache_payload(
    req_json: dict[str, Any],
    *,
    req_path: str,
    provider_id: str,
    session_key: str,
    cfg: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Non-destructively inject explicit prompt cache anchors to raise cache hit rates."""
    opt = cfg if cfg is not None else load_cache_optimizer_config()
    if not opt.get("enabled", True) or not isinstance(req_json, dict):
        return req_json, False
    changed = False
    patched = req_json

    # 1. Anthropic / Claude / Qwen / MiniMax Messages API explicit ephemeral cache breakpoints
    if opt.get("anthropic_cache_control_enabled", True) and (
        "/messages" in req_path or provider_id in ("claude-official", "dashscope", "minimax")
    ):
        if "/messages" in req_path:
            patched = json.loads(json.dumps(req_json))
            sys_val = patched.get("system")
            if isinstance(sys_val, str) and len(sys_val) >= 512:
                patched["system"] = [{"type": "text", "text": sys_val, "cache_control": {"type": "ephemeral"}}]
                changed = True
            elif isinstance(sys_val, list) and sys_val and isinstance(sys_val[-1], dict) and "cache_control" not in sys_val[-1]:
                sys_val[-1]["cache_control"] = {"type": "ephemeral"}
                changed = True
            tools = patched.get("tools")
            if isinstance(tools, list) and tools and isinstance(tools[-1], dict) and "cache_control" not in tools[-1]:
                tools[-1]["cache_control"] = {"type": "ephemeral"}
                changed = True
            msgs = patched.get("messages")
            if isinstance(msgs, list) and len(msgs) >= 3:
                target = msgs[-2]
                if isinstance(target, dict):
                    content = target.get("content")
                    if isinstance(content, str) and len(content) >= 256:
                        target["content"] = [{"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}]
                        changed = True
                    elif isinstance(content, list) and content and isinstance(content[-1], dict) and "cache_control" not in content[-1]:
                        content[-1]["cache_control"] = {"type": "ephemeral"}
                        changed = True

    # 2. OpenAI / Responses / Chat Completions stable prompt_cache_key for KV cache shard affinity
    if (
        opt.get("prompt_cache_key_enabled", True)
        and session_key
        and ("/responses" in req_path or "/chat/completions" in req_path)
        and provider_id in ("gpt-official", "codex-official", "deepseek", "zhipu")
        and "prompt_cache_key" not in patched
    ):
        if patched is req_json:
            patched = dict(req_json)
        patched["prompt_cache_key"] = f"fleet_{hashlib.sha256(session_key.encode('utf-8')).hexdigest()[:20]}"
        changed = True

    return patched, changed


def _extract_provider_endpoint(settings_raw: str | None) -> tuple[str, str]:
    """Return (base_url, api_key) from a CC Switch provider settings_config JSON without ever logging api_key."""
    if not settings_raw:
        return "", ""
    try:
        data = json.loads(settings_raw)
    except Exception:
        return "", ""
    base_url, _ = provider_models.endpoint_default(provider_models.object_doc(data))
    api_key = ""
    if isinstance(data, dict):
        env = data.get("env")
        if isinstance(env, dict):
            api_key = env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY") or env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_API_KEY") or env.get("OPENAI_API_KEY") or ""
        if not base_url:
            base_url = data.get("base_url") or data.get("baseUrl") or data.get("baseURL") or data.get("url") or ""
        if not api_key:
            api_key = data.get("api_key") or data.get("apiKey") or ""
        auth = data.get("auth")
        if not api_key and isinstance(auth, dict):
            api_key = auth.get("OPENAI_API_KEY") or auth.get("api_key") or auth.get("token") or ""
        cfg = data.get("config")
        if not base_url and isinstance(cfg, str):
            m = re.search(r'base_url\s*=\s*"([^"]+)"', cfg)
            if m:
                base_url = m.group(1)
    return str(base_url).strip().rstrip("/"), str(api_key).strip()


def resolve_upstream_candidates(
    model: str,
    app_type: str = "codex",
    db_path: pathlib.Path | None = None,
) -> list[dict[str, Any]]:
    """Resolve candidates from the live library or its documented migration snapshot."""
    path = db_path or DEFAULT_DB
    if not path.is_file():
        path = model_benchmarks.CATALOG_DATABASE
    if not path.is_file():
        return []
    target_pid: str | None = None
    clean_model = model or ""
    for pref, pid in PREFIX_TO_PROVIDER.items():
        if clean_model.startswith(pref):
            target_pid = pid
            clean_model = clean_model[len(pref):]
            break
    if target_pid is None and clean_model and not clean_model.startswith("group/"):
        low = clean_model.lower()
        for prefix, pid in BARE_MODEL_TO_PROVIDER:
            if low.startswith(prefix):
                target_pid = pid
                break

    # Support Magpie-style routing groups (group/daily-coding, group/cheap-and-fast, ...)
    group_members: list[str] = []
    if clean_model.startswith("group/"):
        if magpie_optimizer is None:
            return []
        opt_cfg = magpie_optimizer.load_config()
        grp = next((g for g in (opt_cfg.get("routing_groups") or []) if g.get("id") == clean_model and g.get("enabled", True)), None)
        if not grp or not grp.get("members"):
            return []
        group_members = list(grp["members"])

    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            """
            SELECT id, name, app_type, is_current, in_failover_queue, sort_index, settings_config
            FROM providers
            WHERE app_type = ?
            ORDER BY is_current DESC, in_failover_queue DESC, COALESCE(sort_index, 999) ASC
            """,
            (app_type,),
        ).fetchall()
        if target_pid and not any(r["id"] == target_pid for r in rows):
            # Seamless cross-software model lookup: borrow configured provider from any client app.
            extra = con.execute(
                """
                SELECT id, name, app_type, is_current, in_failover_queue, sort_index, settings_config
                FROM providers
                WHERE id = ?
                ORDER BY is_current DESC, COALESCE(sort_index, 999) ASC
                LIMIT 1
                """,
                (target_pid,),
            ).fetchall()
            if extra:
                rows = list(rows) + list(extra)
    finally:
        con.close()

    candidates: list[dict[str, Any]] = []
    if target_pid == "gpt-official" and not any(row["id"] == target_pid for row in rows):
        target_pid = "codex-official"
    for r in rows:
        if target_pid and r["id"] != target_pid:
            continue
        if group_members and r["id"] not in group_members:
            continue
        if not target_pid and not group_members and not r["is_current"]:
            continue
        base_url, api_key = _extract_provider_endpoint(r["settings_config"])
        use_oauth_pool = False
        if r["id"] in ("gpt-official", "codex-official") and (
            not base_url or "127.0.0.1:15722" in base_url or "localhost:15722" in base_url
        ):
            base_url = chatgpt_oauth_pool.CHATGPT_CODEX_BASE
            use_oauth_pool = True
        if not base_url:
            continue
        wire_model = clean_model
        if group_members:
            _, wire_model = provider_models.endpoint_default(provider_models.object_doc(r["settings_config"]))
            if not wire_model:
                continue
        item = {
            "id": r["id"],
            "name": r["name"],
            "base_url": base_url,
            "api_key": api_key,
            "model": wire_model,
            "is_current": bool(r["is_current"]),
            "in_failover_queue": bool(r["in_failover_queue"]),
            "use_oauth_pool": use_oauth_pool,
        }
        candidates.append(item)
    if not candidates and target_pid in ("gpt-official", "codex-official"):
        candidates.append(
            {
                "id": "gpt-official",
                "name": "ChatGPT 官方账号池",
                "base_url": chatgpt_oauth_pool.CHATGPT_CODEX_BASE,
                "api_key": "",
                "model": clean_model or "gpt-6.2-sol",
                "is_current": False,
                "in_failover_queue": True,
                "use_oauth_pool": True,
            }
        )
    if group_members:
        order_idx = {pid: i for i, pid in enumerate(group_members)}
        candidates.sort(key=lambda c: order_idx.get(c["id"], 999))
    return candidates[:4]


def _open_conn(parsed: urllib.parse.ParseResult, timeout: float = 180.0) -> http.client.HTTPConnection:
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if parsed.scheme == "https":
        ctx = ssl.create_default_context()
        for ca in ("/etc/ssl/cert.pem", "/private/etc/ssl/cert.pem"):
            if pathlib.Path(ca).is_file():
                try:
                    ctx.load_verify_locations(cafile=ca)
                    break
                except Exception:
                    pass
        if host not in ("127.0.0.1", "localhost", "::1"):
            try:
                with socket.create_connection(("127.0.0.1", 1082), timeout=0.5):
                    conn = http.client.HTTPSConnection("127.0.0.1", 1082, timeout=timeout, context=ctx)
                    conn.set_tunnel(host, port)
                    return conn
            except OSError:
                pass
        return http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
    return http.client.HTTPConnection(host, port, timeout=timeout)


def _tune_keepalive(conn: http.client.HTTPConnection | None) -> None:
    sock = getattr(conn, "sock", None)
    if sock is None:
        return
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass


def _response_chunks(response, restore_map):
    replacements = {token.encode(): value.encode() for token, value in restore_map.items()}
    prefixes = {key[:n] for key in replacements for n in range(1, len(key))}
    max_prefix = max(map(len, prefixes), default=0)
    pending = b""
    while True:
        block = response.read1(8192)
        if not block:
            if getattr(response, "length", None):
                raise http.client.IncompleteRead(b"", response.length)
            if pending:
                yield pending
            return
        data = pending + block
        cut = len(data)
        for n in range(min(len(data), max_prefix), 0, -1):
            if data[-n:] in prefixes:
                cut -= n
                break
        chunk, pending = data[:cut], data[cut:]
        for token, value in replacements.items():
            chunk = chunk.replace(token, value)
        if chunk:
            yield chunk


class _ShortBody(Exception):
    """The client declared more bytes than it actually sent."""

    def __init__(self, declared: int, received: int) -> None:
        super().__init__(f"declared {declared}, received {received}")
        self.declared = declared
        self.received = received


def _sanitize_intake_text(value: Any) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ")
    text = _INTAKE_SECRET_RE.sub("[REDACTED]", text)
    if len(text) > 160:
        return text[:157] + "..."
    return text


def _log_intake(reason: str, handler: "GatewayEngineHandler", **extra: Any) -> None:
    """Say why an inbound model request was refused, on one line, without the body."""
    try:
        raw_path = str(getattr(handler, "path", "") or "")
        clean_path = _sanitize_intake_text(urllib.parse.urlsplit(raw_path).path)
        hdrs = getattr(handler, "headers", None)
        cl_val = hdrs.get("Content-Length") if hdrs is not None else None
        te_val = hdrs.get("Transfer-Encoding") if hdrs is not None else None
        ce_val = hdrs.get("Content-Encoding") if hdrs is not None else None
        parts = [
            f"intake refused: {_sanitize_intake_text(reason)}",
            f"path={clean_path}",
            f"CL={_sanitize_intake_text(cl_val)!r}",
            f"TE={_sanitize_intake_text(te_val)!r}",
            f"CE={_sanitize_intake_text(ce_val)!r}",
        ]
        for key, val in extra.items():
            if str(key).strip().lower() in _INTAKE_FORBIDDEN_KEYS:
                continue
            parts.append(f"{key}={_sanitize_intake_text(val)}")
        print(" ".join(parts), file=sys.stderr, flush=True)
    except Exception:
        pass


class GatewayEngineHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60.0

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _read_body_exact(self, length: int) -> bytes:
        """Read exactly `length` bytes of request body, however it arrives in pieces."""
        chunks: list[bytes] = []
        remaining = length
        while remaining > 0:
            piece = self.rfile.read(remaining)
            if not piece:
                break
            chunks.append(piece)
            remaining -= len(piece)
        return b"".join(chunks)

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            if code >= 400:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            self.wfile.write(raw)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            self.close_connection = True

    def _clear_client_timeout(self) -> None:
        conn = getattr(self, "connection", None)
        if conn is not None and hasattr(conn, "settimeout"):
            try:
                conn.settimeout(self.timeout)
            except OSError:
                pass

    def do_GET(self) -> None:
        self._clear_client_timeout()
        u = urllib.parse.urlsplit(self.path)
        if u.path in ("/health", "/api/health"):
            desktop_active = bool(model_failover.client_state().get("desktop_entry"))
            with _STATS_LOCK:
                st = dict(_STATS)
            raw_addr = getattr(self.server, "server_address", None)
            bound_port = int(raw_addr[1]) if isinstance(raw_addr, tuple) and len(raw_addr) >= 2 else 21003
            self._send_json(
                200,
                {
                    "ok": True,
                    "service": "fleet-gateway-engine",
                    "drain_on_close": True,
                    "pid": os.getpid(),
                    "port": bound_port,
                    "ownership": str(getattr(self.server, "_fleet_ownership", "standalone")),
                    "mode": "desktop-active" if desktop_active else "standby",
                    "db_exists": DEFAULT_DB.is_file(),
                    "responses_failover": not model_failover.DIRECT_ROUTE_ONLY,
                    "single_attempt": True,
                    "codex_continuity": True,
                    "codex_fail_fast_prefixes": model_failover.book_fail_fast_prefixes(),
                    "oauth_pool": chatgpt_oauth_pool.get_pool_status(),
                    "request_logger": proxy_request_logger.writer_stats(),
                    "cache_optimizer": load_cache_optimizer_config(),
                    "dual_window_concurrent": True,
                    "desktop_active": desktop_active,
                    "approved_mappings": len(model_failover.mappings()),
                    "responses_adapter": model_failover.adapter_policy(),
                    "circuit_breakers": model_failover.breaker_snapshot(),
                    "stats": st,
                },
            )
            return
        if re.fullmatch(r"/v1beta/models(?:/[\w.-]+)?", u.path) or (
            self.headers.get("X-Fleet-App") == "gemini" and re.fullmatch(r"/v1/models(?:/[\w.-]+)?", u.path)
        ):
            self._proxy_model(native=True)
            return
        if u.path in ("/v1/models", "/codex/v1/models", "/backend-api/codex/models"):
            model_failover.models_proxy(self)
            return
        self._send_json(404, {"error": {"message": f"Unknown path: {u.path}"}})

    def do_POST(self) -> None:
        self._clear_client_timeout()
        req_path = urllib.parse.urlsplit(self.path).path
        if self.path.startswith("/codex/v1/") and (self.headers.get("Origin") or self.headers.get("Sec-Fetch-Site") == "cross-site"):
            self.close_connection = True
            self._send_json(403, {"error": {"message": "This endpoint accepts native Codex clients"}})
            return
        if req_path in ("/codex/v1/responses", "/backend-api/codex/responses"):
            model_failover.proxy(self, desktop=True)
            return
        if req_path in (
            "/codex/v1/responses/compact",
            "/codex/v1/responses/input_tokens",
            "/backend-api/codex/responses/compact",
            "/backend-api/codex/responses/input_tokens",
            "/v1/responses/compact",
        ):
            model_failover.codex_auxiliary(self)
            return
        if req_path == "/v1/responses":
            model_failover.proxy(self)
            return
        path = req_path
        self._proxy_model(native=bool(re.fullmatch(r"/v1(?:beta)?/models/[\w.-]+:[A-Za-z]+", path)))

    def _proxy_model(self, *, native: bool) -> None:
        t0 = time.monotonic()
        try:
            te = (self.headers.get("Transfer-Encoding") or "").strip().lower()
            ce = (self.headers.get("Content-Encoding") or "").strip().lower()
            if te or (ce and ce != "identity"):
                body = model_failover._read_request_body(
                    self, model_failover.DESKTOP_MAX_BODY, incomplete_msg="Incomplete request"
                )
            else:
                cl = int(self.headers.get("Content-Length") or "0")
                if cl < 0:
                    raise ValueError
                body = self._read_body_exact(cl) if cl else b""
                if len(body) != cl:
                    raise _ShortBody(cl, len(body))
                if body and (body.startswith(b"\x28\xb5\x2f\xfd") or body.startswith(b"\x1f\x8b")):
                    body = model_failover._decompress_request_body(body, "", model_failover.DESKTOP_MAX_BODY)
            req_json = json.loads(body) if body else {}
            if not isinstance(req_json, dict):
                raise ValueError
        except _ShortBody as exc:
            # A body the client never finished sending: report it, but keep the
            # reason apart from a genuinely malformed JSON payload.
            self.close_connection = True
            _log_intake("short body", self, declared=exc.declared, received=exc.received)
            return self._send_json(400, {"error": {"message": "Expected a JSON object and a valid Content-Length"}})
        except (ValueError, UnicodeError, OSError) as exc:
            self.close_connection = True
            _log_intake(f"bad body ({type(exc).__name__}: {exc})", self)
            return self._send_json(400, {"error": {"message": "Expected a JSON object and a valid Content-Length"}})

        request = urllib.parse.urlsplit(self.path)
        native_headers = {}
        if native:
            model = request.path.partition("/models/")[2].partition(":")[0]
            app_type = "gemini"
            query_key = urllib.parse.parse_qs(request.query).get("key", [""])[0]
            key = self.headers.get("x-goog-api-key") or query_key
            if key:
                native_headers["x-goog-api-key"] = key
            elif self.headers.get("Authorization", "").lower().startswith("bearer "):
                native_headers["Authorization"] = self.headers["Authorization"]
            else:
                return self._send_json(401, {"error": {"message": "A Gemini API key is required"}})
        else:
            model = str(req_json.get("model") or "")
            app_type = self.headers.get("X-Fleet-App") or ("claude" if "/messages" in request.path else "codex")
        candidates = resolve_upstream_candidates(model, app_type=app_type)
        # Legacy protocols continue to use the selected provider. The reviewed
        # Responses path above owns any cross-provider retry.
        candidates = candidates[:1]
        if not candidates:
            self._send_json(503, {"error": {"message": "No active upstream provider configured"}})
            return

        with _STATS_LOCK:
            _STATS["requests"] += 1

        # Optional Magpie Local Privacy Masking (never persists raw secrets)
        opt_cfg = magpie_optimizer.load_config() if magpie_optimizer is not None else {}
        mask_cfg = (opt_cfg.get("privacy_masking") or {})
        stall_cfg = (opt_cfg.get("stall_guard") or {})
        first_byte_timeout = float(stall_cfg.get("first_byte_timeout_s") or 60.0)
        stream_idle_timeout = float(stall_cfg.get("stream_idle_timeout_s") or 45.0)
        restore_map: dict[str, str] = {}
        if mask_cfg.get("enabled") and magpie_optimizer is not None and body:
            try:
                raw_txt = body.decode("utf-8")
                mres = magpie_optimizer.mask_text(raw_txt, opt_cfg, record=True, app_type=app_type, target=candidates[0]["id"])
                if mres.get("count", 0) > 0:
                    if mask_cfg.get("mode") == "block":
                        self._send_json(451, {"error": {"message": f"Blocked by local privacy masking ({mres['count']} sensitive items)"}})
                        return
                    if mask_cfg.get("mode") != "alert":
                        body = mres["masked"].encode("utf-8")
                        restore_map = mres.get("restore_map") or {}
                        try:
                            req_json = json.loads(mres["masked"])
                        except Exception:
                            pass
                        with _STATS_LOCK:
                            _STATS["masked_requests"] += 1
            except Exception:
                if mask_cfg.get("enabled"):
                    self._send_json(503, {"error": {"message": "Privacy masker unavailable; refusing unmasked egress"}})
                    return

        last_err = "upstream unavailable"
        session_key = _derive_session_key(self.headers, req_json, model)
        cache_opt_cfg = load_cache_optimizer_config()
        for cand in candidates:
            committed = False
            parsed = urllib.parse.urlsplit(cand["base_url"])
            base_path = parsed.path.rstrip("/")
            req_path = self.path
            if native:
                # Preserve the caller's credential on its own Gemini route without propagating key query strings.
                query = urllib.parse.urlencode([(k, v) for k, v in urllib.parse.parse_qsl(request.query, keep_blank_values=True)
                                               if k.lower() != "key"])
                req_path = request.path + ("?" + query if query else "")
            if re.match(r"^/v1(?:beta)?/", req_path):
                base_path = re.sub(r"/v1(?:beta)?(?:/(?:chat/completions|responses|messages|embeddings))?$", "", base_path)
            if cand.get("use_oauth_pool"):
                # ChatGPT official Codex Responses backend expects /backend-api/codex/responses
                base_path = parsed.path.rstrip("/")
                if req_path.startswith("/v1/responses"):
                    req_path = req_path[len("/v1"):]
            full_path = base_path + req_path

            fwd_body = body
            working_json = req_json
            body_mutated = False
            if not native and cand["model"] and cand["model"] != model:
                working_json = dict(working_json)
                working_json["model"] = cand["model"]
                body_mutated = True
            if cand["id"] in model_failover.GEMINI_PROVIDERS or "gemini" in (cand["model"] or model).lower():
                working_json, schema_changed = model_failover.sanitize_gemini_request_body(working_json)
                if schema_changed:
                    body_mutated = True
            if not native:
                working_json, cache_changed = optimize_prompt_cache_payload(
                    working_json,
                    req_path=req_path,
                    provider_id=cand["id"],
                    session_key=session_key,
                    cfg=cache_opt_cfg,
                )
                if cache_changed:
                    body_mutated = True
                    with _STATS_LOCK:
                        _STATS["cache_optimized_requests"] += 1
            if body_mutated:
                fwd_body = json.dumps(working_json, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

            headers = {
                "Content-Type": self.headers.get("Content-Type") or "application/json",
                "Accept": self.headers.get("Accept") or "*/*",
                "Content-Length": str(len(fwd_body)),
            }
            pool_acct: dict[str, Any] | None = None
            if native:
                headers.update(native_headers)
            elif cand.get("use_oauth_pool"):
                pool_acct = chatgpt_oauth_pool.select_account(
                    session_key=session_key if cache_opt_cfg.get("session_sticky_account", True) else ""
                )
                if not pool_acct or not pool_acct.get("access_token"):
                    self._send_json(503, {"error": {"message": "ChatGPT OAuth 账号池暂无可用账号，请在中控台「登录与会话」重新登录"}})
                    return
                headers["Authorization"] = f"Bearer {pool_acct['access_token']}"
                if pool_acct.get("account_id"):
                    headers["ChatGPT-Account-Id"] = str(pool_acct["account_id"])
                headers["originator"] = self.headers.get("originator") or "codex_cli_rs"
                headers["User-Agent"] = self.headers.get("User-Agent") or "codex_cli_rs/0.117.0"
                with _STATS_LOCK:
                    _STATS["oauth_pool_requests"] += 1
            elif cand["api_key"]:
                if "/messages" in req_path:
                    headers["x-api-key"] = cand["api_key"]
                    headers["anthropic-version"] = self.headers.get("anthropic-version") or "2023-06-01"
                else:
                    headers["Authorization"] = f"Bearer {cand['api_key']}"

            # Avoid double-throttling when forwarding through local 21002 (which owns per-upstream semaphores).
            is_local_guard = parsed.hostname in ("127.0.0.1", "localhost") and parsed.port == 21002
            is_gemini_route = (not is_local_guard) and (
                native or cand["id"] in ("fandai", "gemini-official") or "gemini" in (cand["model"] or model).lower()
            )
            sem_acquired = False
            if is_gemini_route:
                with _STATS_LOCK:
                    _STATS["gemini_queued"] += 1
                sem_acquired = _GEMINI_SEM.acquire(timeout=120.0)
                with _STATS_LOCK:
                    _STATS["gemini_queued"] = max(0, _STATS["gemini_queued"] - 1)
                    if sem_acquired:
                        _STATS["gemini_inflight"] += 1
                        _STATS["gemini_peak"] = max(_STATS["gemini_peak"], _STATS["gemini_inflight"])
                if not sem_acquired:
                    self._send_json(429, {"error": {"message": "Gemini 7-way concurrency queue timeout"}})
                    return
            try:
                conn = None
                try:
                    conn = _open_conn(parsed, timeout=first_byte_timeout if stall_cfg.get("enabled", True) else 180.0)
                    if hasattr(conn, "connect"):
                        conn.connect()
                    _tune_keepalive(conn)
                    conn.request(self.command, full_path, body=fwd_body or None, headers=headers)
                    resp = conn.getresponse()
                    # WorkBuddy-style Stall-Aware Idle Timeout + TCP KeepAlive
                    if stall_cfg.get("enabled", True) and conn.sock is not None:
                        try:
                            conn.sock.settimeout(stream_idle_timeout)
                        except Exception:
                            pass

                    self.send_response(resp.status, resp.reason)
                    cl_up = resp.getheader("Content-Length")
                    use_chunked = cl_up is None or bool(restore_map) or resp.getheader("Transfer-Encoding") is not None
                    for k, v in resp.getheaders():
                        kl = k.lower()
                        if kl in ("connection", "keep-alive", "transfer-encoding", "proxy-connection", "location"):
                            continue
                        if use_chunked and kl == "content-length":
                            continue
                        self.send_header(k, v)
                    if use_chunked:
                        self.send_header("Transfer-Encoding", "chunked")
                    self.send_header("Connection", "close")
                    self.send_header("X-Fleet-Gateway-Provider", cand["id"])
                    self.end_headers()
                    self.close_connection = True
                    committed = True

                    usage_ext = proxy_request_logger.StreamUsageExtractor()
                    first_token_ms: int | None = None
                    err_preview = b""
                    for chunk in _response_chunks(resp, restore_map):
                        if first_token_ms is None:
                            first_token_ms = int((time.monotonic() - t0) * 1000)
                        usage_ext.feed(chunk)
                        if resp.status >= 400 and len(err_preview) < 512:
                            err_preview += chunk[: 512 - len(err_preview)]
                        if use_chunked:
                            self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
                        else:
                            self.wfile.write(chunk)
                        self.wfile.flush()
                    if use_chunked:
                        self.wfile.write(b"0\r\n\r\n")
                        self.wfile.flush()
                    usage_ext.finish()

                    latency_ms = int((time.monotonic() - t0) * 1000)
                    if cand.get("use_oauth_pool") and pool_acct:
                        chatgpt_oauth_pool.record_outcome(
                            str(pool_acct["account_id"]),
                            ok=resp.status < 400,
                            status_code=resp.status,
                            error=err_preview.decode("utf-8", errors="ignore")[:160] if resp.status >= 400 else "",
                        )
                    proxy_request_logger.log_request(
                        provider_id=cand["id"],
                        app_type=app_type,
                        model=usage_ext.response_model or cand["model"] or model,
                        request_model=model or cand["model"],
                        input_tokens=usage_ext.input_tokens,
                        output_tokens=usage_ext.output_tokens,
                        cache_read_tokens=usage_ext.cache_read_tokens,
                        cache_creation_tokens=usage_ext.cache_creation_tokens,
                        latency_ms=latency_ms,
                        first_token_ms=first_token_ms,
                        status_code=resp.status,
                        error_message=err_preview.decode("utf-8", errors="ignore")[:220] if resp.status >= 400 else "",
                        session_id=session_key[:80] if session_key else "",
                        provider_type="chatgpt_oauth_pool" if cand.get("use_oauth_pool") else None,
                        is_streaming=bool(req_json.get("stream", True)),
                        input_token_semantics=usage_ext.input_token_semantics,
                        data_source="proxy",
                    )
                    with _STATS_LOCK:
                        _STATS["ok" if resp.status < 400 else "errors"] += 1
                        _STATS["logged_requests"] += 1
                        _STATS["last_provider"] = cand["id"]
                        _STATS["last_model"] = cand["model"] or model
                        _STATS["last_latency_ms"] = latency_ms
                    return
                except (OSError, http.client.HTTPException) as exc:
                    last_err = type(exc).__name__
                    if committed:
                        self.close_connection = True
                        with _STATS_LOCK:
                            _STATS["errors"] += 1
                        return
                finally:
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass
            finally:
                if sem_acquired:
                    with _STATS_LOCK:
                        _STATS["gemini_inflight"] = max(0, _STATS["gemini_inflight"] - 1)
                    _GEMINI_SEM.release()

        with _STATS_LOCK:
            _STATS["errors"] += 1
        proxy_request_logger.log_request(
            provider_id=candidates[0]["id"] if candidates else "unknown",
            app_type=app_type,
            model=model or "unknown",
            request_model=model or "unknown",
            latency_ms=int((time.monotonic() - t0) * 1000),
            status_code=502,
            error_message=f"Selected upstream failed: {last_err}",
            session_id=session_key[:80] if session_key else "",
            is_streaming=bool(req_json.get("stream", True)),
            data_source="proxy",
        )
        self._send_json(502, {"error": {"message": f"Selected upstream failed: {last_err}"}})


class ThreadingGatewayServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    # server_close must join accepted streams after stopping the listener.
    daemon_threads = False
    block_on_close = True
    allow_reuse_address = True
    request_queue_size = 128

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def _validate_bind_port(port: int) -> None:
    # Responses and model-list handlers still forward to this local upstream.
    if port == model_failover.UPSTREAM[1]:
        raise ValueError(f"不能接管 {port}：模型列表与 Responses 仍依赖这个上游端口")


def resolve_gateway_mode(
    cli_mode: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    source = cli_mode if (cli_mode is not None and str(cli_mode).strip()) else (env if env is not None else os.environ).get("FLEET_GATEWAY_MODE")
    raw = str(source or "embedded").strip().lower()
    if raw not in VALID_GATEWAY_MODES:
        raise ValueError(f"invalid_gateway_mode:{raw}")
    return raw


def probe_gateway_health(host: str = "127.0.0.1", port: int = 21003, timeout: float = 1.5) -> dict[str, Any]:
    """Strictly read-only health check for an existing gateway listener."""
    conn: http.client.HTTPConnection | None = None
    try:
        conn = http.client.HTTPConnection(host, int(port), timeout=timeout)
        conn.request("GET", "/health", headers={"Accept": "application/json", "Connection": "close"})
        resp = conn.getresponse()
        raw = resp.read(65536)
        if resp.status != 200:
            return {"reachable": True, "service_match": False, "http_status": resp.status, "reason": f"http_{resp.status}"}
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            return {"reachable": True, "service_match": False, "reason": "invalid_health_payload"}
        service_match = payload.get("service") == "fleet-gateway-engine" and payload.get("ok") is True
        return {
            "reachable": True,
            "service_match": service_match,
            "pid": payload.get("pid") if isinstance(payload.get("pid"), int) else None,
            "ownership": str(payload.get("ownership") or "unknown"),
            "health": payload,
            "reason": "ok" if service_match else "unexpected_service",
        }
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return {"reachable": False, "service_match": False, "reason": type(exc).__name__}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def start_gateway_with_ownership(
    mode: str = "embedded",
    host: str = "127.0.0.1",
    port: int = 21003,
    *,
    probe_timeout: float = 1.5,
) -> dict[str, Any]:
    """Start or attach to the model gateway strictly respecting mode and port ownership."""
    resolved_mode = resolve_gateway_mode(mode)
    _validate_bind_port(port)

    if resolved_mode == "disabled":
        return {
            "ok": True,
            "mode": "disabled",
            "ownership": "disabled",
            "owned": False,
            "host": host,
            "port": port,
            "port_occupied": False,
            "server": None,
            "thread": None,
            "reason": "disabled_by_config",
        }

    if resolved_mode == "standalone":
        probe = probe_gateway_health(host, port, timeout=probe_timeout)
        if probe.get("service_match"):
            return {
                "ok": True,
                "mode": "standalone",
                "ownership": "external_standalone",
                "owned": False,
                "host": host,
                "port": port,
                "port_occupied": False,
                "external_pid": probe.get("pid"),
                "server": None,
                "thread": None,
                "reason": "external_standalone_healthy",
            }
        return {
            "ok": False,
            "mode": "standalone",
            "ownership": "external_unavailable",
            "owned": False,
            "host": host,
            "port": port,
            "port_occupied": bool(probe.get("reachable")),
            "server": None,
            "thread": None,
            "reason": "standalone_gateway_unavailable",
            "detail": str(probe.get("reason") or "unreachable"),
        }

    try:
        srv = ThreadingGatewayServer((host, port), GatewayEngineHandler)
    except OSError as exc:
        probe = probe_gateway_health(host, port, timeout=probe_timeout)
        return {
            "ok": False,
            "mode": "embedded",
            "ownership": "port_occupied",
            "owned": False,
            "host": host,
            "port": port,
            "port_occupied": True,
            "occupied_by_gateway": bool(probe.get("service_match")),
            "external_pid": probe.get("pid"),
            "server": None,
            "thread": None,
            "reason": "port_in_use",
            "detail": str(exc.strerror or type(exc).__name__),
        }

    setattr(srv, "_fleet_ownership", "embedded")
    bound_port = int(srv.server_address[1])
    thread = threading.Thread(target=srv.serve_forever, daemon=True, name="fleet-gateway-engine")
    thread.start()
    return {
        "ok": True,
        "mode": "embedded",
        "ownership": "embedded",
        "owned": True,
        "host": host,
        "port": bound_port,
        "pid": os.getpid(),
        "port_occupied": False,
        "server": srv,
        "thread": thread,
        "reason": "started_embedded",
    }


def stop_owned_gateway(
    handle: dict[str, Any] | ThreadingGatewayServer | None,
    *,
    timeout: float = 5.0,
) -> bool:
    """Shut down ONLY a gateway instance owned by the current process."""
    srv: ThreadingGatewayServer | None = None
    thread: threading.Thread | None = None
    if isinstance(handle, ThreadingGatewayServer):
        srv = handle
    elif isinstance(handle, dict):
        if not handle.get("owned"):
            return False
        raw_srv = handle.get("server")
        if isinstance(raw_srv, ThreadingGatewayServer):
            srv = raw_srv
        raw_thread = handle.get("thread")
        if isinstance(raw_thread, threading.Thread):
            thread = raw_thread
    if srv is None:
        return False
    try:
        srv.shutdown()
    except Exception:
        pass
    try:
        srv.server_close()
    except Exception:
        pass
    if thread is not None and thread.is_alive():
        thread.join(timeout=timeout)
    return True


def start_embedded_gateway(host: str = "127.0.0.1", port: int = 21003) -> ThreadingGatewayServer | None:
    result = start_gateway_with_ownership("embedded", host=host, port=port)
    srv = result.get("server")
    return srv if isinstance(srv, ThreadingGatewayServer) else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Fleet Cockpit Standalone Model Gateway Engine")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=21003)
    ap.add_argument("--check-bind", action="store_true", help="check the bind configuration without listening")
    args = ap.parse_args(argv)
    try:
        _validate_bind_port(args.port)
    except ValueError as exc:
        ap.error(str(exc))
    if args.check_bind:
        return 0
    try:
        srv = ThreadingGatewayServer((args.host, args.port), GatewayEngineHandler)
    except OSError as exc:
        print(
            f"fleet-gateway-engine bind refused (port_in_use) on {args.host}:{args.port}: {exc.strerror or type(exc).__name__}",
            file=sys.stderr,
            flush=True,
        )
        return 2
    setattr(srv, "_fleet_ownership", "standalone")

    def _request_shutdown(_signum: int, _frame: Any) -> None:
        threading.Thread(target=srv.shutdown, daemon=True).start()

    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, _request_shutdown)
            except (OSError, ValueError):
                pass

    bound_port = int(srv.server_address[1])
    print(f"fleet-gateway-engine listening on http://{args.host}:{bound_port} pid={os.getpid()}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
