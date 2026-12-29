#!/usr/bin/env python3
"""Asynchronous Full Request Logger for Fleet Cockpit Standalone Gateway (21003).

Writes sanitized per-request telemetry into ~/.cc-switch/cc-switch.db (`proxy_request_logs`)
using the exact 27-column schema expected by CC Switch and Fleet Cockpit analytics:
- Non-blocking background queue thread (never delays model streaming)
- SQLite WAL + busy_timeout=5000ms for safe concurrent access alongside CC Switch
- Exact USD cost calculation from `model_pricing` table
- Extracts usage tokens (input, output, cache_read, cache_creation) from:
    * OpenAI Responses API (SSE `response.completed` & JSON)
    * OpenAI Chat Completions API (SSE final chunk & JSON)
    * Anthropic Messages API (SSE `message_start`/`message_delta` & JSON)
    * Gemini Native API (`usageMetadata`)
- Strict zero-secret logging: never logs prompts, responses, or Authorization keys
"""

from __future__ import annotations

import json
import pathlib
import queue
import sqlite3
import threading
import time
import uuid
from typing import Any

DEFAULT_DB = pathlib.Path.home() / ".cc-switch/cc-switch.db"

_QUEUE: "queue.Queue[tuple[pathlib.Path, dict[str, Any]]]" = queue.Queue(maxsize=2048)
_WORKER_LOCK = threading.Lock()
_WORKER_STARTED = False
_PRICING_LOCK = threading.Lock()
_PRICING_CACHE: dict[str, tuple[float, dict[str, tuple[float, float, float, float]]]] = {}
_PRICING_TTL = 60.0

_WRITER_STATS_LOCK = threading.Lock()
_WRITER_STATS = {"written": 0, "dropped": 0, "errors": 0, "last_written_at": 0}


def _normalize_pricing_model(model: str) -> str:
    m = str(model or "").strip()
    for pref in ("ccs-gemini/", "ccs-deepseek/", "ccs-zhipu/", "ccs-minimax/", "ccs-mimo/", "ccs-kimi/", "ccs-qwen/", "ccs-gpt/", "ccs-claude/"):
        if m.startswith(pref):
            m = m[len(pref):]
            break
    return m


def _load_pricing_map(db_path: pathlib.Path) -> dict[str, tuple[float, float, float, float]]:
    key = str(db_path)
    now = time.monotonic()
    with _PRICING_LOCK:
        hit = _PRICING_CACHE.get(key)
        if hit and now - hit[0] < _PRICING_TTL:
            return hit[1]
    out: dict[str, tuple[float, float, float, float]] = {}
    if db_path.is_file():
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
            try:
                for mid, inp, outp, cr, cc in con.execute(
                    "SELECT model_id, input_cost_per_million, output_cost_per_million, "
                    "cache_read_cost_per_million, cache_creation_cost_per_million FROM model_pricing"
                ):
                    out[str(mid).lower()] = (
                        float(inp or 0),
                        float(outp or 0),
                        float(cr or 0),
                        float(cc or 0),
                    )
            finally:
                con.close()
        except sqlite3.Error:
            pass
    with _PRICING_LOCK:
        _PRICING_CACHE[key] = (now, out)
    return out


def compute_costs(
    model: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
    input_token_semantics: int = 1,
    cost_multiplier: float = 1.0,
    db_path: pathlib.Path = DEFAULT_DB,
) -> dict[str, str]:
    pmap = _load_pricing_map(db_path)
    clean = _normalize_pricing_model(model).lower()
    rates = pmap.get(clean)
    if rates is None:
        # Prefix fallback match for dated snapshots (e.g. gpt-6.2-sol-2026-10 -> gpt-6.2-sol)
        for cand_key, cand_val in pmap.items():
            if clean.startswith(cand_key) or cand_key.startswith(clean):
                rates = cand_val
                break
    if rates is None:
        return {
            "input_cost_usd": "0",
            "output_cost_usd": "0",
            "cache_read_cost_usd": "0",
            "cache_creation_cost_usd": "0",
            "total_cost_usd": "0",
        }
    in_rate, out_rate, cr_rate, cc_rate = rates
    billable_in = max(0, input_tokens - cache_read_tokens) if (input_token_semantics == 1 and input_tokens >= cache_read_tokens) else max(0, input_tokens)
    c_in = (billable_in / 1_000_000.0) * in_rate * cost_multiplier
    c_out = (max(0, output_tokens) / 1_000_000.0) * out_rate * cost_multiplier
    c_cr = (max(0, cache_read_tokens) / 1_000_000.0) * cr_rate * cost_multiplier
    c_cc = (max(0, cache_creation_tokens) / 1_000_000.0) * cc_rate * cost_multiplier
    c_tot = c_in + c_out + c_cr + c_cc

    def fmt(value):
        return f"{value:.8f}".rstrip("0").rstrip(".") or "0"

    return {
        "input_cost_usd": fmt(c_in),
        "output_cost_usd": fmt(c_out),
        "cache_read_cost_usd": fmt(c_cr),
        "cache_creation_cost_usd": fmt(c_cc),
        "total_cost_usd": fmt(c_tot),
    }


class StreamUsageExtractor:
    """Incrementally parses SSE or JSON response chunks to extract usage metrics without buffering full text."""

    def __init__(self) -> None:
        self.input_tokens = 0
        self.output_tokens = 0
        self.cache_read_tokens = 0
        self.cache_creation_tokens = 0
        self.response_model = ""
        self.input_token_semantics = 1
        self._tail = b""
        self._raw_buf = bytearray()
        self._is_sse: bool | None = None

    def feed(self, chunk: bytes) -> None:
        if not chunk:
            return
        if self._is_sse is None:
            head = chunk.lstrip()[:16]
            self._is_sse = head.startswith((b"data:", b"event:", b":"))
        if self._is_sse:
            buf = self._tail + chunk
            lines = buf.split(b"\n")
            self._tail = lines.pop()[-16384:]
            for raw_line in lines:
                line = raw_line.strip()
                if not line.startswith(b"data:"):
                    continue
                payload_b = line[5:].strip()
                if not payload_b or payload_b == b"[DONE]":
                    continue
                if b"usage" not in payload_b and b"usageMetadata" not in payload_b and b'"model"' not in payload_b:
                    continue
                try:
                    obj = json.loads(payload_b.decode("utf-8", errors="ignore"))
                except Exception:
                    continue
                if isinstance(obj, dict):
                    self._ingest_obj(obj)
        else:
            if len(self._raw_buf) < 262144:
                self._raw_buf.extend(chunk[: 262144 - len(self._raw_buf)])

    def finish(self) -> None:
        if self._is_sse is False and self._raw_buf:
            try:
                obj = json.loads(bytes(self._raw_buf).decode("utf-8", errors="ignore"))
                if isinstance(obj, dict):
                    self._ingest_obj(obj)
            except Exception:
                pass

    def _ingest_obj(self, obj: dict[str, Any]) -> None:
        if isinstance(obj.get("model"), str) and obj["model"]:
            self.response_model = obj["model"]
        resp_obj = obj.get("response")
        if isinstance(resp_obj, dict):
            if isinstance(resp_obj.get("model"), str) and resp_obj["model"]:
                self.response_model = resp_obj["model"]
            if isinstance(resp_obj.get("usage"), dict):
                self._apply_usage(resp_obj["usage"])
        msg_obj = obj.get("message")
        if isinstance(msg_obj, dict):
            if isinstance(msg_obj.get("model"), str) and msg_obj["model"]:
                self.response_model = msg_obj["model"]
            if isinstance(msg_obj.get("usage"), dict):
                self._apply_usage(msg_obj["usage"], anthropic=True)
        if isinstance(obj.get("usage"), dict):
            self._apply_usage(obj["usage"], anthropic=("cache_creation_input_tokens" in obj["usage"] or obj.get("type") == "message_delta"))
        if isinstance(obj.get("usageMetadata"), dict):
            um = obj["usageMetadata"]
            self.input_tokens = max(self.input_tokens, int(um.get("promptTokenCount") or 0))
            self.output_tokens = max(self.output_tokens, int(um.get("candidatesTokenCount") or 0))
            self.cache_read_tokens = max(self.cache_read_tokens, int(um.get("cachedContentTokenCount") or 0))
            self.input_token_semantics = 1

    def _apply_usage(self, u: dict[str, Any], *, anthropic: bool = False) -> None:
        inp = int(u.get("input_tokens") or u.get("prompt_tokens") or 0)
        outp = int(u.get("output_tokens") or u.get("completion_tokens") or 0)
        if inp > 0:
            self.input_tokens = max(self.input_tokens, inp)
        if outp > 0:
            self.output_tokens = max(self.output_tokens, outp)
        # OpenAI / Responses cached_tokens
        in_det = u.get("input_tokens_details") or u.get("prompt_tokens_details") or {}
        if isinstance(in_det, dict) and in_det.get("cached_tokens"):
            self.cache_read_tokens = max(self.cache_read_tokens, int(in_det["cached_tokens"]))
            self.input_token_semantics = 1
        # Anthropic / DeepSeek / Moonshot cache fields
        if u.get("cache_read_input_tokens") or u.get("prompt_cache_hit_tokens"):
            self.cache_read_tokens = max(
                self.cache_read_tokens,
                int(u.get("cache_read_input_tokens") or u.get("prompt_cache_hit_tokens") or 0),
            )
            if anthropic or "cache_read_input_tokens" in u:
                self.input_token_semantics = 0
        if u.get("cache_creation_input_tokens"):
            self.cache_creation_tokens = max(self.cache_creation_tokens, int(u["cache_creation_input_tokens"]))
            self.input_token_semantics = 0


def _write_row(db_path: pathlib.Path, row: dict[str, Any]) -> None:
    if not db_path.is_file():
        return
    con = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        con.execute("PRAGMA busy_timeout=5000")
        con.execute(
            """
            INSERT OR IGNORE INTO proxy_request_logs (
                request_id, provider_id, app_type, model, request_model, pricing_model,
                input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens,
                input_cost_usd, output_cost_usd, cache_read_cost_usd, cache_creation_cost_usd, total_cost_usd,
                latency_ms, first_token_ms, duration_ms, status_code, error_message,
                session_id, provider_type, is_streaming, cost_multiplier, created_at,
                data_source, input_token_semantics
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["request_id"],
                row["provider_id"],
                row["app_type"],
                row["model"],
                row["request_model"],
                row["pricing_model"],
                row["input_tokens"],
                row["output_tokens"],
                row["cache_read_tokens"],
                row["cache_creation_tokens"],
                row["input_cost_usd"],
                row["output_cost_usd"],
                row["cache_read_cost_usd"],
                row["cache_creation_cost_usd"],
                row["total_cost_usd"],
                row["latency_ms"],
                row["first_token_ms"],
                row["duration_ms"],
                row["status_code"],
                row["error_message"],
                row["session_id"],
                row["provider_type"],
                row["is_streaming"],
                row["cost_multiplier"],
                row["created_at"],
                row["data_source"],
                row["input_token_semantics"],
            ),
        )
        con.commit()
        with _WRITER_STATS_LOCK:
            _WRITER_STATS["written"] += 1
            _WRITER_STATS["last_written_at"] = int(time.time())
    except sqlite3.Error:
        with _WRITER_STATS_LOCK:
            _WRITER_STATS["errors"] += 1
    finally:
        con.close()


def _worker_loop() -> None:
    while True:
        db_path, row = _QUEUE.get()
        try:
            _write_row(db_path, row)
        finally:
            _QUEUE.task_done()


def _ensure_worker() -> None:
    global _WORKER_STARTED
    if _WORKER_STARTED:
        return
    with _WORKER_LOCK:
        if _WORKER_STARTED:
            return
        t = threading.Thread(target=_worker_loop, daemon=True, name="fleet-proxy-logger")
        t.start()
        _WORKER_STARTED = True


def log_request(
    *,
    provider_id: str,
    app_type: str,
    model: str,
    request_model: str = "",
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
    latency_ms: int = 0,
    first_token_ms: int | None = None,
    status_code: int = 200,
    error_message: str = "",
    session_id: str = "",
    provider_type: str | None = None,
    is_streaming: bool = True,
    input_token_semantics: int = 1,
    data_source: str = "proxy",
    db_path: pathlib.Path = DEFAULT_DB,
    sync: bool = False,
) -> dict[str, Any]:
    clean_model = _normalize_pricing_model(model or request_model)
    costs = compute_costs(
        clean_model,
        input_tokens=int(input_tokens or 0),
        output_tokens=int(output_tokens or 0),
        cache_read_tokens=int(cache_read_tokens or 0),
        cache_creation_tokens=int(cache_creation_tokens or 0),
        input_token_semantics=input_token_semantics,
        db_path=db_path,
    )
    row = {
        "request_id": f"fleet21003:{app_type}:{provider_id}:{uuid.uuid4().hex[:16]}",
        "provider_id": str(provider_id or "unknown")[:64],
        "app_type": str(app_type or "codex")[:32],
        "model": clean_model[:120] or "unknown",
        "request_model": str(request_model or model or "")[:120],
        "pricing_model": clean_model[:120] or "unknown",
        "input_tokens": max(0, int(input_tokens or 0)),
        "output_tokens": max(0, int(output_tokens or 0)),
        "cache_read_tokens": max(0, int(cache_read_tokens or 0)),
        "cache_creation_tokens": max(0, int(cache_creation_tokens or 0)),
        "input_cost_usd": costs["input_cost_usd"],
        "output_cost_usd": costs["output_cost_usd"],
        "cache_read_cost_usd": costs["cache_read_cost_usd"],
        "cache_creation_cost_usd": costs["cache_creation_cost_usd"],
        "total_cost_usd": costs["total_cost_usd"],
        "latency_ms": max(0, int(latency_ms or 0)),
        "first_token_ms": int(first_token_ms) if first_token_ms is not None and first_token_ms >= 0 else None,
        "duration_ms": max(0, int(latency_ms or 0)),
        "status_code": int(status_code or 200),
        "error_message": str(error_message or "")[:240] or None,
        "session_id": str(session_id or "")[:80] or None,
        "provider_type": provider_type,
        "is_streaming": 1 if is_streaming else 0,
        "cost_multiplier": "1.0",
        "created_at": int(time.time()),
        "data_source": str(data_source or "proxy")[:32],
        "input_token_semantics": int(input_token_semantics),
    }
    if sync:
        _write_row(db_path, row)
    else:
        _ensure_worker()
        try:
            _QUEUE.put_nowait((db_path, row))
        except queue.Full:
            with _WRITER_STATS_LOCK:
                _WRITER_STATS["dropped"] += 1
    return row


def writer_stats() -> dict[str, Any]:
    with _WRITER_STATS_LOCK:
        return {**dict(_WRITER_STATS), "queued": _QUEUE.qsize()}
