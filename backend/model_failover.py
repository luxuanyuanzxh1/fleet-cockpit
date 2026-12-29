"""Verified Codex Responses failover through the existing local protocol adapter."""
from __future__ import annotations

import base64
import binascii
import ctypes
import datetime as dt
import functools
import http.client
import json
import pathlib
import re
import socket
import sqlite3
import ssl
import subprocess
import sys
import plistlib
import threading
import time
import tomllib
import uuid
import zlib
from collections import defaultdict
from contextlib import closing
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit
from urllib.request import getproxies

import model_benchmarks as bench
import model_evaluation
from model_gateway_runtime import HOST as GATEWAY_HOST, PORT as GATEWAY_PORT
import codex_continuity as continuity
import chatgpt_oauth_pool
import proxy_request_logger

ROOT = pathlib.Path(__file__).resolve().parents[1]
POLICY = ROOT / "config/model-failover.json"
RECEIPTS = ROOT / "state/model_failover.sqlite"
UPSTREAM = (GATEWAY_HOST, GATEWAY_PORT)
MAX_ATTEMPTS = 4
LOCAL_PROXY_HOST = "127.0.0.1"
LOCAL_PROXY_PORT = 1082
QINGLAN_PROVIDER_ID = "00000000-0000-4000-8000-000000000008"
# The desktop entry sets request_max_retries=0 / stream_max_retries=0 so this gateway
# owns recovery. When no verified cross-provider backup qualifies (mappings empty, or
# CC Switch's own auto-failover is on), a single transient upstream 502 would otherwise
# be handed straight back to Codex. Retry the identical request on the identical route.
# Strict direct routing: never move a request to another provider or model.
# The selected route is forwarded exactly once and any upstream error is
# returned verbatim. Setting this to False restores verified failover.
DIRECT_ROUTE_ONLY = True
# Official ChatGPT Codex has no /responses/compact endpoint. When the
# selected route rejects compaction with 404, use the very same provider and
# model through /responses instead. Set to False to return the 404 verbatim.
DIRECT_COMPACT_ADAPT = True
DESKTOP_TRANSIENT_RETRIES = 1
DESKTOP_TRANSIENT_BACKOFF = (1.0,)
DESKTOP_TRANSIENT_KINDS = {"upstream", "connection", "timeout", "max_output_tokens"}
PRE_OUTPUT_BUDGET = 75
MAX_BODY = 32 * 1024 * 1024
DESKTOP_MAX_BODY = 200 * 1024 * 1024  # CC Switch's native Responses request limit
MAX_PRELUDE = 2 * 1024 * 1024
MAPPING_EVIDENCE = ("authorization", "billing", "effort_equivalence", "independent_fault_domain", "route_receipt")
EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
PROVIDER_PREFIX = {"gpt-official": "gpt", "fandai": "gemini", "deepseek": "deepseek", "zhipu": "zhipu",
                   "kimi": "kimi", "dashscope": "qwen", "minimax": "minimax", "mimo": "mimo",
                   QINGLAN_PROVIDER_ID: "gemini-2"}
LOCK = threading.Lock()
COOLDOWN: dict[str, float] = {}
BREAKER_STATE: dict[str, dict[str, Any]] = {}
_LOADED_BREAKER_KEYS: set[tuple[str, int]] = set()
SESSION_TARGETS: dict[str, tuple[str, float]] = {}
CC_SWITCH_INFO = pathlib.Path("/Applications/CC Switch.app/Contents/Info.plist")
GEMINI_PROVIDERS = {"fandai", QINGLAN_PROVIDER_ID}
TRANSIENT_BREAKER_THRESHOLD = 3
STREAM_BREAKER_THRESHOLD = 2
RATE_LIMIT_BREAKER_THRESHOLD = 2
BREAKER_BASE_COOLDOWN_S = 60
BREAKER_STREAM_COOLDOWN_S = 120
BREAKER_MAX_COOLDOWN_S = 600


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


def _local_proxy_up() -> bool:
    try:
        with socket.create_connection((LOCAL_PROXY_HOST, LOCAL_PROXY_PORT), timeout=0.5):
            return True
    except OSError:
        return False


def _proxy_connect_status(exc: BaseException) -> int | None:
    if type(exc) is OSError:
        status = re.match(r"Tunnel connection failed: (\d{3})\b", str(exc))
        if status:
            return int(status[1])
    return None


def _connect_external_https(host: str, port: int = 443, timeout: float = 120.0) -> http.client.HTTPSConnection:
    configured = getproxies().get("https", "").rstrip("/")
    use_proxy = configured == f"http://{LOCAL_PROXY_HOST}:{LOCAL_PROXY_PORT}" or _local_proxy_up()
    attempts = 3 if use_proxy else 1
    connect_timeout = min(timeout, 8.0) if use_proxy else timeout
    for attempt in range(attempts):
        address = (LOCAL_PROXY_HOST, LOCAL_PROXY_PORT) if use_proxy else (host, port)
        conn = http.client.HTTPSConnection(*address, timeout=connect_timeout, context=_SSL_CTX)
        if use_proxy:
            conn.set_tunnel(host, port)
        try:
            conn.connect()
            conn.sock.settimeout(timeout)
            return conn
        except (OSError, http.client.HTTPException) as exc:
            conn.close()
            # A rejected CONNECT has sent no OAuth headers or model request.
            if not use_proxy or _proxy_connect_status(exc) != 503 or attempt + 1 == attempts:
                raise
            time.sleep(0.2 * (attempt + 1))
    raise RuntimeError("HTTPS connection attempts exhausted")


def _policy_fallback_chains() -> dict[str, list[dict]]:
    doc = bench.read_document(POLICY)
    raw = doc.get("fallback_chains")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, list[dict]] = {}
    for src, hops in raw.items():
        if not isinstance(src, str) or not isinstance(hops, list):
            continue
        valid = []
        for h in hops:
            if isinstance(h, dict) and isinstance(h.get("provider"), str) and isinstance(h.get("wire_model"), str):
                valid.append(dict(h))
        if valid:
            out[src] = valid
    return out


def book_fail_fast_prefixes():
    if "mini" in socket.gethostname().lower():
        return ()
    desktop = bench.read_document(POLICY).get("desktop")
    prefixes = desktop.get("book_fail_fast_prefixes") if isinstance(desktop, dict) else None
    return tuple(p for p in prefixes if isinstance(p, str) and p.startswith("ccs-") and p.endswith("/")) if isinstance(prefixes, list) else ()


def _book_fail_fast(model, wire):
    prefixes = book_fail_fast_prefixes()
    # An ambiguous bare Gemini name must not silently resolve through the global default route.
    return wire.startswith(prefixes) or ("ccs-gemini/" in prefixes and model == wire and model.startswith("gemini-"))


def _book_fail_fast_pinned(wire, provider, pinned):
    if not provider or provider not in pinned or "/" not in wire:
        return False
    key = wire.partition("/")[0].removeprefix("ccs-")
    stack = codex_proxy_state().get("stack") or {}
    return (stack.get("keys") or {}).get(key) == provider


def _adapt_fallback_body(body: dict, candidate: dict) -> dict:
    """Adapt a Responses request body cleanly for a cross-provider fallback target."""
    portable = continuity.portable_body(body)
    if portable is not None:
        adapted = json.loads(json.dumps(portable))
    else:
        local_fields = {
            "prompt_cache_key", "prompt_cache_retention", "metadata", "client_metadata",
            "user", "safety_identifier", "service_tier", "previous_response_id", "conversation",
        }
        adapted = json.loads(json.dumps({k: v for k, v in body.items() if k not in local_fields}))
        if isinstance(adapted.get("input"), list):
            cleaned = []
            for item in adapted["input"]:
                if not isinstance(item, dict) or item.get("type") == "reasoning":
                    continue
                cleaned.append({k: v for k, v in item.items() if k not in ("id", "encrypted_content", "status")})
            adapted["input"] = cleaned
        if isinstance(adapted.get("include"), list):
            adapted["include"] = [v for v in adapted["include"] if v != "reasoning.encrypted_content"]

    if candidate.get("effort"):
        reasoning = dict(adapted.get("reasoning") or {}) if isinstance(adapted.get("reasoning"), dict) else {}
        reasoning["effort"] = candidate["effort"]
        adapted["reasoning"] = reasoning

    if candidate.get("strip_images") and isinstance(adapted.get("input"), list):
        for item in adapted["input"]:
            if not isinstance(item, dict):
                continue
            for field in ("content", "output"):
                parts = item.get(field)
                if isinstance(parts, list):
                    new_parts = []
                    for p in parts:
                        if isinstance(p, dict) and p.get("type") == "input_image":
                            new_parts.append({"type": "input_text", "text": "[图片在文本兜底通道已自动略去]"})
                        elif isinstance(p, dict) and p.get("type") == "input_file":
                            fname = p.get("filename") or "附件"
                            new_parts.append({"type": "input_text", "text": f"[文件 {fname} 在文本兜底通道已自动略去]"})
                        else:
                            new_parts.append(p)
                    item[field] = new_parts

    if candidate.get("provider") == "deepseek" and isinstance(adapted.get("tools"), list):
        adapted["tools"] = [
            t for t in adapted["tools"]
            if isinstance(t, dict) and (t.get("type") != "custom" or t.get("name") == "apply_patch")
        ]
    return adapted


def _sanitize_schema_node(node):
    """Recursively remove empty enum lists in JSON Schema nodes (Gemini rejects enum: [])."""
    if isinstance(node, list):
        changed = False
        out = []
        for item in node:
            new_item, item_changed = _sanitize_schema_node(item)
            if item_changed:
                changed = True
            out.append(new_item)
        return (out, True) if changed else (node, False)
    if not isinstance(node, dict):
        return node, False
    changed = False
    out = None
    if isinstance(node.get("enum"), list) and len(node["enum"]) == 0:
        out = dict(node)
        out.pop("enum", None)
        changed = True
    src = out if out is not None else node
    for k, v in list(src.items()):
        if isinstance(v, (dict, list)):
            nv, vc = _sanitize_schema_node(v)
            if vc:
                if out is None:
                    out = dict(node)
                out[k] = nv
                changed = True
    return (out if out is not None else node), changed


def sanitize_gemini_request_body(body):
    """Return (sanitized_body, changed) for Gemini-routed requests without mutating clean payloads."""
    if not isinstance(body, dict):
        return body, False
    tools = body.get("tools")
    if not isinstance(tools, list) or not tools:
        return body, False
    changed = False
    new_tools = []
    for tool in tools:
        if not isinstance(tool, dict):
            new_tools.append(tool)
            continue
        if tool.get("type") == "namespace" and isinstance(tool.get("tools"), list) and len(tool["tools"]) == 0:
            changed = True
            continue
        new_tool, tc = _sanitize_schema_node(tool)
        if tc:
            changed = True
        new_tools.append(new_tool)
    if not changed:
        return body, False
    out = dict(body)
    out["tools"] = new_tools
    return out, True


def _breaker_key_str(domain) -> str:
    return domain if isinstance(domain, str) else json.dumps(list(domain), ensure_ascii=False)


def _breaker_key_parse(raw: str):
    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return tuple(parsed)
        except ValueError:
            pass
    return raw


def _persist_breaker(domain, state: str, consecutive_failures: int, cooldown_until_epoch: float, last_reason: str, path=None) -> None:
    db_path = pathlib.Path(path or RECEIPTS)
    key = _breaker_key_str(domain)
    now_iso = dt.datetime.now(bench.SHANGHAI).isoformat(timespec="seconds")
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(db_path, timeout=1)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS circuit_breakers("
                "domain_key TEXT PRIMARY KEY, state TEXT NOT NULL, "
                "consecutive_failures INTEGER NOT NULL, cooldown_until_epoch REAL NOT NULL, "
                "last_reason TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            if state == "closed" and consecutive_failures == 0:
                db.execute("DELETE FROM circuit_breakers WHERE domain_key = ?", (key,))
            else:
                db.execute(
                    "INSERT INTO circuit_breakers(domain_key, state, consecutive_failures, cooldown_until_epoch, last_reason, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(domain_key) DO UPDATE SET "
                    "state=excluded.state, consecutive_failures=excluded.consecutive_failures, "
                    "cooldown_until_epoch=excluded.cooldown_until_epoch, last_reason=excluded.last_reason, "
                    "updated_at=excluded.updated_at",
                    (key, state, int(consecutive_failures), float(cooldown_until_epoch), str(last_reason)[:120], now_iso),
                )
    except (OSError, sqlite3.Error):
        pass


def _sync_breakers_locked(path=None) -> None:
    if not COOLDOWN and any(st.get("had_cooldown") or st.get("state") == "open" for st in BREAKER_STATE.values()):
        BREAKER_STATE.clear()
    db_path = pathlib.Path(path or RECEIPTS)
    load_key = (str(db_path), id(COOLDOWN))
    if load_key in _LOADED_BREAKER_KEYS:
        return
    _LOADED_BREAKER_KEYS.add(load_key)
    if not db_path.is_file():
        return
    now_epoch = time.time()
    now_mono = time.monotonic()
    try:
        with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True, timeout=1)) as db:
            has_tbl = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='circuit_breakers'").fetchone()
            if not has_tbl:
                return
            rows = db.execute(
                "SELECT domain_key, state, consecutive_failures, cooldown_until_epoch, last_reason FROM circuit_breakers"
            ).fetchall()
    except (OSError, sqlite3.Error):
        return
    for domain_key, state, failures, until_epoch, last_reason in rows:
        rem = float(until_epoch or 0) - now_epoch
        if rem <= 0:
            continue
        dom = _breaker_key_parse(domain_key)
        COOLDOWN[dom] = max(COOLDOWN.get(dom, 0), now_mono + rem)
        BREAKER_STATE[dom] = {
            "state": state or "open",
            "consecutive_failures": int(failures or 0),
            "last_reason": last_reason or "",
            "probe_inflight": False,
            "had_cooldown": True,
        }


def _is_domain_paused_locked(domain, now: float) -> bool:
    if not domain:
        return False
    if COOLDOWN.get(domain, 0) > now:
        return True
    st = BREAKER_STATE.get(domain)
    if st and st.get("state") in {"open", "half_open"} and st.get("probe_inflight"):
        return True
    return False


def _provider_billing_blocked(provider: str) -> bool:
    """A 402/quota cooldown is a billing state, not a transient fault.

    Replaying a request against a provider with an exhausted balance never
    succeeds, so such providers must not be placed into an automatic failover
    chain. They stay fully usable when the user selects them as the primary
    route; only implicit fallback hops are filtered here.
    """
    if not provider:
        return False
    domain = "desktop:" + provider
    with LOCK:
        _sync_breakers_locked()
        if COOLDOWN.get(domain, 0) <= time.monotonic():
            return False
        state = BREAKER_STATE.get(domain) or {}
        return str(state.get("last_reason") or "") in {"quota", "authentication"}


def _suppress_backup_quota_error(status, raw, model, provider, attempts):
    """Do not surface a third-party billing 402 as if it were the user's model.

    When every primary/fallback hop failed and the last error came from a
    backup provider reporting insufficient balance, replace it with an
    explicit gateway error. A directly selected DeepSeek route keeps its
    original 402 so the user still sees the real billing problem.
    """
    if status != 402:
        return status, raw
    last = attempts[-1] if attempts else {}
    last_provider = last.get("provider")
    if not last_provider or last_provider == provider or last.get("status") != 402:
        return status, raw
    detail = {
        "error": {
            "message": "All qualified fallback routes failed; the last backup provider reported insufficient balance",
            "code": "fallback_provider_quota_exhausted",
            "type": "fleet_gateway_error",
            "requested_model": model,
            "upstream_status": 402,
            "fallback_provider": last_provider,
        }
    }
    return 502, json.dumps(detail, ensure_ascii=False).encode()


def _try_acquire_half_open_locked(domain, now: float) -> bool:
    if not domain:
        return False
    if COOLDOWN.get(domain, 0) > now:
        return False
    st = BREAKER_STATE.get(domain)
    if st and st.get("state") == "open" and not st.get("probe_inflight"):
        st["state"] = "half_open"
        st["probe_inflight"] = True
        return True
    return False


def _release_half_open_probes(domains) -> None:
    if not domains:
        return
    with LOCK:
        for dom in domains:
            st = BREAKER_STATE.get(dom)
            if st and st.get("probe_inflight"):
                st["probe_inflight"] = False
                if st.get("state") == "half_open":
                    st["state"] = "open" if COOLDOWN.get(dom, 0) > time.monotonic() else "closed"


def _breaker_record_success(*domains) -> None:
    cleaned = [d for d in domains if d]
    if not cleaned:
        return
    with LOCK:
        _sync_breakers_locked()
        for dom in cleaned:
            COOLDOWN.pop(dom, None)
            BREAKER_STATE[dom] = {
                "state": "closed",
                "consecutive_failures": 0,
                "last_reason": "",
                "probe_inflight": False,
                "had_cooldown": False,
            }
    for dom in cleaned:
        _persist_breaker(dom, "closed", 0, 0.0, "")


def _breaker_record_failure(
    domain,
    kind: str,
    *,
    delay: float = 0.0,
    threshold: int = 1,
    last_reason: str = "",
    persist: bool = True,
) -> None:
    if not domain:
        return
    persist_payload: tuple[str, str, int, float, str] | None = None
    with LOCK:
        _sync_breakers_locked()
        now = time.monotonic()
        st: dict[str, Any] = BREAKER_STATE.setdefault(
            domain,
            {"state": "closed", "consecutive_failures": 0, "last_reason": "", "probe_inflight": False},
        )
        st["probe_inflight"] = False
        st["consecutive_failures"] = int(st.get("consecutive_failures") or 0) + 1
        st["last_reason"] = str(last_reason or kind)[:120]
        failures = int(st["consecutive_failures"])
        applied_delay = 0.0
        if delay > 0 and failures >= threshold:
            applied_delay = float(delay)
        elif failures >= threshold:
            base = BREAKER_STREAM_COOLDOWN_S if kind == "stream_interrupted" else BREAKER_BASE_COOLDOWN_S
            applied_delay = float(min(BREAKER_MAX_COOLDOWN_S, base * (2 ** min(failures - threshold, 3))))
        if applied_delay > 0:
            COOLDOWN[domain] = max(COOLDOWN.get(domain, 0), now + applied_delay)
            st["state"] = "open"
            st["had_cooldown"] = True
            rem = max(0.0, COOLDOWN[domain] - now)
            if persist:
                persist_payload = (domain, "open", failures, time.time() + rem, st["last_reason"])
    if persist_payload is not None:
        _persist_breaker(*persist_payload)


def breaker_snapshot() -> list[dict]:
    with LOCK:
        _sync_breakers_locked()
        now = time.monotonic()
        keys = set(BREAKER_STATE.keys()) | set(COOLDOWN.keys())
        rows = []
        for dom in keys:
            st = BREAKER_STATE.get(dom, {})
            rem = max(0, int(round(COOLDOWN.get(dom, 0) - now)))
            state = st.get("state") or ("open" if rem > 0 else "closed")
            if rem <= 0 and state == "open":
                state = "half_open_ready"
            if state == "closed" and int(st.get("consecutive_failures") or 0) == 0 and rem <= 0:
                continue
            rows.append({
                "domain": _breaker_key_str(dom),
                "state": state,
                "remaining_s": rem,
                "consecutive_failures": int(st.get("consecutive_failures") or 0),
                "probe_inflight": bool(st.get("probe_inflight")),
                "last_reason": st.get("last_reason") or "",
            })
    return sorted(rows, key=lambda r: (-r["remaining_s"], r["domain"]))


def _parse_quota_cooldown(raw: bytes, retry_after: str) -> int:
    if retry_after:
        return min(1800, max(30, retry_seconds(retry_after)))
    txt = raw.decode("utf-8", errors="ignore")
    m = re.search(r"resets?\s+at\s+([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|[+-][0-9:]+))", txt, re.I)
    if m:
        try:
            ts = dt.datetime.fromisoformat(m.group(1).replace("Z", "+00:00")).timestamp()
            delta = int(ts - time.time())
            if delta > 0:
                return min(1800, max(60, delta))
        except ValueError:
            pass
    return 300


def native_account(headers):
    account = headers.get("ChatGPT-Account-Id")
    bearer = (headers.get("Authorization") or "").split()
    if not account or len(bearer) != 2 or bearer[0].lower() != "bearer" or len(bearer[1]) > 32768:
        return False
    parts = bearer[1].split(".")
    if len(parts) != 3:
        return False
    try:
        claims = bench.object_json(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, binascii.Error):
        return False
    identity = claims.get("https://api.openai.com/auth")
    return (claims.get("iss") in ("https://auth.openai.com", "https://auth.openai.com/")
            and isinstance(identity, dict) and identity.get("chatgpt_account_id") == account)


def desktop_connection(provider, timeout, headers):
    """CC Switch pins prefixed models and supplies the destination's own credentials."""
    allowed = {"content-type", "accept", "accept-encoding", "user-agent"}
    if provider == "codex-official":
        allowed.update({"authorization", "chatgpt-account-id", "originator", "openai-beta", "version",
                        "session-id", "session_id", "x-codex-turn-metadata", "x-codex-turn-state", "x-codex-beta-features"})
    outgoing = {k:v for k,v in headers.items() if k.lower() in allowed}
    outgoing["Accept-Encoding"] = "identity"
    return http.client.HTTPConnection(*UPSTREAM, timeout=timeout), "/v1/responses", outgoing


def pinned_providers():
    state = codex_proxy_state()
    if not state.get("attached") or state.get("mode") != "proxy" or not (state.get("stack") or {}).get("enabled"):
        return set()
    try:
        with CC_SWITCH_INFO.open("rb") as f:
            version = plistlib.load(f).get("CFBundleShortVersionString")
    except (OSError, ValueError):
        return set()
    # CC Switch 4.0.39 RequestContext forces a single provider on Stack requests,
    # including its default route in Proxy + Stack mode. The global retries can still be six.
    if version != "4.0.39":
        return set()
    members = active_stack_members(state)
    if state.get("proxy_route") != "codex-official":
        members.discard("codex-official")
    return members


def error_kind(status, raw=b"", *, provider=""):
    obj = bench.object_json(raw)
    error = obj.get("error") if isinstance(obj.get("error"), dict) else obj
    if any(error.get(k) == "delivery_unknown" or status == 408 and error.get(k) == "generation_timeout"
           for k in ("type", "code")):
        return "delivery_unknown"
    detail = " ".join(str(error.get(k, "")) for k in ("type", "code", "message")).lower()
    if status == 503 and str(error.get("code", "")).lower() == "no_account":
        return "no_account"
    if status == 403 and error.get("code") == "model_not_allowed":
        return "model_not_allowed"
    if status == 401:
        return "authentication"
    if status in (402, 429) or status == 403 and re.search(r"paused|quota|usage.limit|额度|配额|订阅|登录", detail):
        return "quota" if status != 429 or re.search(r"quota|credits|balance|usage[ _-]?limit|exhausted|subscription|余额|额度", detail) else "rate_limit"
    if status == 408:
        # The Gemini upload guard already decides whether this POST can be resubmitted.
        return "delivery_unknown" if provider == "fandai" else "timeout"
    if status in (500, 502, 503, 504, 529):
        return "upstream"
    if status == 400 and re.search(r"429\s*resource_exhausted|resource_exhausted|rate_limit_exceeded|too many requests|quota_exceeded", detail):
        return "quota" if re.search(r"subscription_quota|quota_exceeded|resets\s+at|insufficient_quota", detail) else "rate_limit"
    if status == 400 and provider in GEMINI_PROVIDERS and re.search(r"requests ending with a model turn are not supported", detail):
        return "model_mapping"
    if status in (400, 404) and re.search(r"model_not_found|unsupported_model|unsupported.{0,20}reasoning", detail):
        return "model_mapping"
    return ""


def retry_seconds(value):
    if not value:
        return 30
    try:
        return max(1, int(value))
    except ValueError:
        try:
            return max(1, int(parsedate_to_datetime(value).timestamp() - time.time()))
        except (TypeError, ValueError, OverflowError):
            return 30


def payload_capabilities(body):
    if "messages" in body or "contents" in body or not isinstance(body.get("instructions", ""), str):
        return None
    if any(body.get(key) for key in ("previous_response_id", "conversation", "background", "prompt", "context_management")):
        return None
    include = body.get("include") or []
    if not isinstance(include, list) or "reasoning.encrypted_content" in include:
        return None
    capabilities = {"text"}
    tools = body.get("tools") or []
    if not isinstance(tools, list):
        return None
    for tool in tools:
        if not isinstance(tool, dict) or tool.get("type") not in ("function", "custom"):
            return None
        capabilities.add("tools")
    text = body.get("text")
    text_format = text.get("format") if isinstance(text, dict) else None
    if isinstance(text_format, dict) and text_format.get("type") in {"json_schema", "json_object"}:
        capabilities.add("structured")
    inputs = body.get("input")
    if isinstance(inputs, str):
        return capabilities
    if not isinstance(inputs, list) or not inputs:
        return None
    for message in inputs:
        if (not isinstance(message, dict) or message.get("type", "message") != "message"
                or message.get("role") not in ("user", "system", "developer", "assistant")
                or "id" in message or "encrypted_content" in message):
            return None
        content = message.get("content")
        if isinstance(content, str):
            continue
        if not isinstance(content, list) or not content:
            return None
        for part in content:
            if not isinstance(part, dict) or any(k in part for k in ("id", "file_id", "encrypted_content")):
                return None
            if part.get("type") in ("input_text", "output_text") and isinstance(part.get("text"), str) and not part.get("annotations"):
                continue
            if part.get("type") != "input_image" or not isinstance(part.get("image_url"), str):
                return None
            capabilities.add("image")
    return capabilities


def codex_proxy_state():
    apps = bench.read_document(bench.HOME / ".cc-switch/live-state.json").get("apps") or {}
    return apps.get("codex") or {}


def active_stack_members(config):
    stack = config.get("stack") or {}
    return set(stack.get("members") or []) if config.get("mode") in {"proxy", "stack"} and stack.get("enabled") else set()


def runtime_provider(model):
    cfg = codex_proxy_state()
    if model.lower().startswith("ccs-"):
        members = active_stack_members(cfg)
        return next((pid for pid, prefix in PROVIDER_PREFIX.items() if pid in members and model.startswith(f"ccs-{prefix}/")), "")
    provider = cfg.get("proxy_route") if cfg.get("mode") in {"route", "proxy"} else ""
    return provider if provider in PROVIDER_PREFIX or provider == "codex-official" else ""


def adapter_policy(db_path=None):
    path = db_path or bench.DATABASE
    state = {"available": False, "single_attempt": False}
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=0.5)) as db:
            row = db.execute(
                "SELECT proxy_enabled,listen_port,auto_failover_enabled,max_retries "
                "FROM proxy_config WHERE app_type='codex'"
            ).fetchone()
    except (OSError, sqlite3.Error):
        return state
    if row is None:
        return state
    enabled, port, native_failover, retries = row
    return {"available": True, "port": port, "native_auto_failover": bool(native_failover),
            "native_max_retries": retries,
            "single_attempt": enabled == 1 and port == UPSTREAM[1] and native_failover == 0 and retries == 0}


def destination_url(value):
    if not isinstance(value, str):
        return ""
    try:
        endpoint = urlsplit(value)
        if endpoint.username or endpoint.password or endpoint.query or endpoint.fragment or not endpoint.hostname:
            return ""
        if endpoint.scheme == "https" or (
            endpoint.scheme == "http" and endpoint.hostname in {"127.0.0.1", "localhost", "::1"}
        ):
            return value.rstrip("/")
    except ValueError:
        pass
    return ""


def adapter_destinations(db_path=None):
    path = db_path or bench.DATABASE
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=0.5)) as db:
            providers = db.execute("SELECT id,settings_config,meta FROM providers WHERE app_type='codex'").fetchall()
    except (OSError, sqlite3.Error):
        return {}
    destinations = {}
    for provider, raw_settings, raw_meta in providers:
        if provider not in PROVIDER_PREFIX or bench.object_json(raw_meta).get("endpointAutoSelect"):
            continue
        raw_config = bench.object_json(raw_settings).get("config")
        if not isinstance(raw_config, str):
            continue
        try:
            config = tomllib.loads(raw_config)
            route = config.get("model_providers", {}).get(config.get("model_provider"), {})
            endpoint = destination_url(route.get("base_url"))
        except (TypeError, ValueError, AttributeError):
            continue
        if endpoint:
            destinations[provider] = endpoint
    return destinations


def _named_level(value):
    return value.get("effort") if isinstance(value, dict) else value


PUBLIC_TASKS = {"frontiercode-2-0": "coding", "hle-diamond": "research",
                "automationbench-aa": "office", "mmmu-pro": "vision"}


def public_task_cohorts(published):
    metrics = {m["id"]: m for m in published.get("metrics", [])}
    settings = defaultdict(dict)
    for p in published.get("profiles", []):
        if p["qualified"] or p["effort"] not in EFFORTS:
            continue
        for key in sorted(PUBLIC_TASKS.keys() & p["scores"].keys()):
            group = settings[key, p["effort"]]
            score = p["scores"][key]
            # More than one distinct result at the same setting needs a harness review.
            group[p["model"]] = score if group.get(p["model"], score) == score else None
    result = []
    for (key, effort), by_model in settings.items():
        metric = metrics[key]
        rows = [{"model": model, "score": score} for model, score in by_model.items() if score is not None]
        if len(rows) > 1:
            result.append({"domain": PUBLIC_TASKS[key], "rankable": True, "benchmark": metric["name"],
                           "benchmark_version": metric["version"], "source": metric["url"], "unit": "percent",
                           "harness": "Artificial Analysis", "effort": effort, "rows": rows})
    return result


def public_peers(cohorts, models, inventory):
    tiers = {m["id"]: m["tiers"] for m in models if "configured" in m["scopes"]}
    providers = defaultdict(set)
    for (provider, wire), route in inventory.items():
        if provider in PROVIDER_PREFIX:
            for level in route["efforts"]:
                providers[bench.canonical(wire), _named_level(level)].add(provider)
    matches = []
    for cohort in cohorts:
        effort, domain = cohort["effort"], cohort["domain"]
        lanes = defaultdict(list)
        for row in cohort["rows"]:
            model = row["model"]
            tier = tiers.get(model, {}).get(domain)
            if tier and providers[model, effort]:
                lanes[tier].append(row)
        for tier, entries in lanes.items():
            entries.sort(key=lambda r: (-r["score"], r["model"]))
            for primary in entries:
                model = primary["model"]
                targets = [r for r in entries if r["score"] >= primary["score"]
                           and r["model"] != model and providers[r["model"], effort] - providers[model, effort]]
                if targets:
                    matches.append({"model": model, "effort": effort, "domain": domain, "tier": tier,
                                    "score": primary["score"], "targets": targets,
                                    "benchmark": cohort["benchmark"], "source": cohort["source"]})
    return matches


def _compiled_mappings(doc, route_catalog, cohorts, inventory, now):
    results = {}
    wire_routes = {(pid, bench.canonical(wire)): (wire, props) for (pid, wire), props in inventory.items()}
    for mapping in doc.get("mappings") or []:
        if not isinstance(mapping, dict) or mapping.get("enabled") is not True:
            continue
        primary = mapping.get("primary") or {}
        target = mapping.get("target") or {}
        if not isinstance(primary, dict) or not isinstance(target, dict):
            continue
        p_model, t_model = primary.get("model"), target.get("model")
        p_provider, t_provider = primary.get("provider"), target.get("provider")
        effort = primary.get("effort")
        domain = mapping.get("domain")
        if not bench.model_id(p_model) or not bench.model_id(t_model) or not isinstance(effort, str) or effort not in EFFORTS or domain not in ("coding", "research", "office", "vision"):
            continue
        if not isinstance(p_provider, str) or not isinstance(t_provider, str):
            continue
        if p_provider not in PROVIDER_PREFIX and p_provider != "codex-official":
            continue
        if t_provider not in PROVIDER_PREFIX or t_provider == p_provider or target.get("effort") != effort:
            continue
        if p_provider == "fandai" and t_provider == "gpt-official":
            continue
        primary_group, target_group = primary.get("fault_domain"), target.get("fault_domain")
        if not all(isinstance(group, str) and group.strip() for group in (primary_group, target_group)):
            continue
        primary_group, target_group = primary_group.strip().casefold(), target_group.strip().casefold()
        if primary_group == target_group:
            continue
        p_model, t_model = bench.canonical(p_model), bench.canonical(t_model)
        p_info = route_catalog.get(p_model) or {}
        t_info = route_catalog.get(t_model) or {}
        tier = (p_info.get("domain_tiers") or {}).get(domain)
        if not tier or tier != (t_info.get("domain_tiers") or {}).get(domain):
            continue
        _, primary_route = wire_routes.get((p_provider, p_model), ("", {}))
        target_wire, live = wire_routes.get((t_provider, t_model), ("", {}))
        if any(effort not in {_named_level(x) for x in route.get("efforts", [])} for route in (primary_route, live)):
            continue
        capabilities = mapping.get("capabilities") or []
        if not isinstance(capabilities, list) or not all(
            isinstance(value, str) and value in {"text", "image", "tools", "structured"} for value in capabilities
        ):
            continue
        if "text" not in capabilities or "image" in capabilities and "image" not in live.get("modalities", []):
            continue
        if mapping.get("destination_authorized") is not True or mapping.get("budget_verified") is not True:
            continue
        proof = mapping.get("evidence")
        if mapping.get("data_scope") != "codex_workspace" or not isinstance(proof, dict) or any(
            not isinstance(proof.get(key), str) or not proof[key].strip() for key in MAPPING_EVIDENCE
        ):
            continue
        named_target = f"ccs-{PROVIDER_PREFIX[t_provider]}/{target_wire}"
        validation = mapping.get("verification")
        if not isinstance(validation, dict) or (
            validation.get("provider"), validation.get("wire_model"), validation.get("effort"),
            validation.get("protocol"), validation.get("http_status"), validation.get("completed"),
        ) != (t_provider, named_target, effort, "responses", 200, True) or validation.get("completed") is not True:
            continue
        returned = bench.model_id(validation.get("returned_model"))
        destination = destination_url(validation.get("destination"))
        if not returned or bench.canonical(returned) != t_model or not destination:
            continue
        context = mapping.get("max_input_bytes")
        if type(context) is not int or context <= 0 or type(live.get("context")) is not int or context > live["context"]:
            continue
        try:
            verified = dt.datetime.fromisoformat(str(mapping.get("verified_at")).replace("Z", "+00:00"))
            if not dt.timedelta() <= now - verified <= dt.timedelta(days=7):
                continue
        except (TypeError, ValueError):
            continue
        scores = [
            (cohort["benchmark"], {bench.canonical(r["model"]): r["score"] for r in cohort["rows"]})
            for cohort in cohorts if cohort["rankable"] and cohort["benchmark"] == mapping.get("benchmark")
            and cohort.get("domain", domain) == domain
            and cohort["source"] == mapping.get("benchmark_source")
            and cohort["benchmark_version"] == mapping.get("benchmark_version")
            and cohort["harness"] == mapping.get("benchmark_harness") and cohort["effort"] == effort
        ]
        matching_scores = [(name, values[t_model]) for name, values in scores
                           if p_model in values and t_model in values and values[t_model] >= values[p_model]]
        if len(matching_scores) != 1:
            continue
        name, score = matching_scores[0]
        record = {"model": t_model, "provider": t_provider, "effort": effort, "tier": tier, "domain": domain,
                  "fault_domain": target_group, "primary_fault_domain": primary_group, "benchmark": name,
                  "benchmark_source": mapping["benchmark_source"], "benchmark_version": mapping["benchmark_version"],
                  "benchmark_harness": mapping["benchmark_harness"], "score": score, "max_input_bytes": context,
                  "capabilities": sorted(set(capabilities)), "wire_model": named_target, "destination": destination}
        results.setdefault((p_provider, p_model, effort), []).append(record)
    return {
        key: sorted(values, key=lambda x: (-x["score"], x["provider"], x["model"]))
        for key, values in results.items()
        if len({(x["domain"], x["benchmark"], x["benchmark_source"], x["benchmark_version"], x["benchmark_harness"]) for x in values}) == 1
    }


@functools.lru_cache(maxsize=2)
def _load_mappings(bucket):
    doc = bench.read_document(POLICY)
    if not doc.get("mappings"):
        return {}
    models = bench.read_document(bench.ROUTING / "catalog.json").get("models") or {}
    try:
        routes = bench.codex_routes()
    except (OSError, sqlite3.Error):
        return {}
    cohorts = bench.benchmarks()[1] + public_task_cohorts(bench.read_document(bench.PUBLIC_PROFILES))
    if any(str(m.get("benchmark_source", "")).startswith("local:") for m in doc["mappings"] if isinstance(m, dict)):
        roster = bench.snapshot(include_public=False)["models"]
        cohorts += model_evaluation.coding_cohorts(model_evaluation.snapshot(roster))
    return _compiled_mappings(doc, models, cohorts, routes, dt.datetime.now(dt.timezone.utc))


def mappings():
    compiled = _load_mappings(int(time.time()) // 15)
    # The adapter and this gateway must not both retry the same request.
    if not compiled or not adapter_policy()["single_attempt"]:
        return {}
    destinations = adapter_destinations()
    return {key: approved for key, targets in compiled.items() if (
        approved := [r for r in targets if destinations.get(r["provider"]) == r["destination"]]
    )}


def available_backups(body, size, provider):
    request_model = str(body.get("model") or "")
    effort = (body.get("reasoning") or {}).get("effort") if isinstance(body.get("reasoning"), dict) else ""
    caps = payload_capabilities(body)
    if caps is None or not isinstance(effort, str) or effort not in EFFORTS:
        return []
    key = (provider, bench.canonical(request_model), effort)
    members = active_stack_members(codex_proxy_state())
    candidates = [candidate for candidate in mappings().get(key, []) if candidate["provider"] in members]
    if not candidates or len({c["primary_fault_domain"] for c in candidates}) != 1:
        return []
    output = []
    seen = set()
    for candidate in candidates:
        group = candidate["fault_domain"]
        with LOCK:
            _sync_breakers_locked()
            now = time.monotonic()
            paused = _is_domain_paused_locked(group, now)
        if paused or group in seen or size > candidate["max_input_bytes"] or not caps.issubset(candidate["capabilities"]):
            continue
        seen.add(group)
        output.append(candidate)
    return output[:MAX_ATTEMPTS - 1]


def _receipt(payload, path=None):
    try:
        with closing(sqlite3.connect(path or RECEIPTS, timeout=1)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS receipts(id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
            db.execute("INSERT INTO receipts(payload) VALUES (?)", (json.dumps(payload, ensure_ascii=False),))
            db.execute("DELETE FROM receipts WHERE id <= (SELECT max(id) - 1000 FROM receipts)")
    except (OSError, sqlite3.Error):
        pass


def recent_receipts():
    try:
        with closing(sqlite3.connect(f"{RECEIPTS.as_uri()}?mode=ro", uri=True, timeout=1)) as db:
            rows = [json.loads(row[0]) for row in db.execute("SELECT payload FROM receipts ORDER BY id DESC LIMIT 40")]
        drills = set(bench.read_document(ROOT / "state/codex-continuity-drill.json").get("synthetic_receipt_ids", []))
        for row in rows:
            if row.get("id") in drills:
                row["synthetic"] = True
        return rows
    except (OSError, ValueError, sqlite3.Error):
        return []


SSE_END = re.compile(rb"\r?\n\r?\n")


def _sse_event(frame):
    lines = frame.splitlines()
    named = next((line[6:].strip() for line in lines if line.startswith(b"event:")), b"")
    data = [line[5:].strip() for line in lines if line.startswith(b"data:")]
    payload = bench.object_json(b"\n".join(data))
    event = payload.get("type")
    typed = event.encode() if isinstance(event, str) else b""
    if named and typed and named != typed:
        return b"unknown", payload
    return named or typed or (b"unknown" if data else b""), payload


def _sse_prelude(response, deadline, observed=None):
    """Hold gateway-generated prelude events until a substantive SSE frame arrives."""
    buffered = bytearray()
    start = 0
    prelude_seen = False
    while len(buffered) < MAX_PRELUDE:
        try:
            chunk = response.read1(8192) if time.monotonic() < deadline else b""
        except http.client.IncompleteRead as exc:
            buffered.extend(exc.partial)
            chunk = b""
        except (OSError, http.client.HTTPException):
            chunk = b""
        buffered.extend(chunk)
        for boundary in SSE_END.finditer(buffered, start):
            frame = bytes(buffered[start:boundary.start()])
            event, payload = _sse_event(frame)
            start = boundary.end()
            state = payload.get("response")
            if observed is not None and isinstance(state, dict) and bench.model_id(state.get("model")):
                observed["returned_model"] = state["model"]
            if event in (b"error", b"response.failed", b"response.incomplete", b"response.completed") or (
                isinstance(state, dict) and state.get("status") == "incomplete"
            ):
                resp_obj = payload.get("response") if isinstance(payload.get("response"), dict) else {}
                out_items = resp_obj.get("output")
                if isinstance(out_items, list) and any(isinstance(it, dict) and it.get("type") != "reasoning" for it in out_items):
                    return bytes(buffered), ""
                error = resp_obj.get("error") if resp_obj else payload.get("error")
                if isinstance(error, dict):
                    code = str(error.get("code") or "")
                    detail = " ".join(str(error.get(k, "")) for k in ("type", "code", "message")).lower()
                    if re.search(r"429\s*resource_exhausted|resource_exhausted|too many requests|rate_limit|insufficient_quota|quota_exceeded", detail):
                        return bytes(buffered), ("insufficient_quota" if "quota" in detail else "rate_limit_exceeded")
                    if code in {"rate_limit_exceeded", "insufficient_quota", "server_error", "overloaded", "model_not_found"}:
                        return bytes(buffered), code
                    if re.search(r"upstream_error|service unavailable|overloaded|server_error|temporarily unavailable|暂时不可用", detail):
                        return bytes(buffered), "server_error"
                inc = resp_obj.get("incomplete_details") if isinstance(resp_obj, dict) else None
                if (
                    isinstance(resp_obj, dict)
                    and resp_obj.get("status") == "incomplete"
                    and isinstance(inc, dict)
                    and inc.get("reason") == "max_output_tokens"
                ):
                    return bytes(buffered), "max_output_tokens"
                return bytes(buffered), ""
            if isinstance(state, dict) and any(
                isinstance(it, dict) and it.get("type") != "reasoning" for it in (state.get("output") or [])
            ):
                return bytes(buffered), ""
            if not event:
                if frame.lstrip().startswith(b":"):
                    prelude_seen = True
                continue
            item, part = payload.get("item") or {}, payload.get("part") or {}
            if (event in (b"response.created", b"response.queued", b"response.in_progress", b"ping")
                    or event.startswith(b"response.reasoning")
                    or event in (b"response.output_item.added", b"response.output_item.done") and item.get("type") == "reasoning"
                    or event == b"response.output_item.added" and item.get("type") == "message" and not item.get("content")
                    or event in (b"response.content_part.added", b"response.content_part.done") and (
                        part.get("type") in ("reasoning_text", "summary_text")
                        or (part.get("type") == "output_text" and not part.get("text"))
                    )
                    or event == b"response.output_text.delta" and not payload.get("delta")
                    or event == b"response.output_text.done" and not payload.get("text")):
                prelude_seen = True
                continue
            return bytes(buffered), ""
        if not chunk:
            if prelude_seen and (not buffered[start:].strip() or observed is not None):
                return bytes(buffered), "prelude_disconnect"
            if not buffered:
                raise http.client.RemoteDisconnected("Empty response stream")
            break
    return bytes(buffered), ""


class _ClientWriteDisconnect(OSError):
    """Raised when writing/flushing response chunks to the downstream client fails."""

    def __init__(self, cause: BaseException) -> None:
        super().__init__(str(cause))
        self.cause = cause


def _clear_handler_timeout(handler) -> None:
    conn = getattr(handler, "connection", None)
    if conn is not None and hasattr(conn, "settimeout"):
        try:
            conn.settimeout(None)
        except OSError:
            pass


def _send(handler, response, initial, status, fallback=False, observed=None):
    media = response.getheader("Content-Type", "")
    sse = media.lower().startswith("text/event-stream") or not media and initial.lstrip().startswith((b"event:", b"data:", b":"))
    try:
        handler.send_response(status)
        for name, value in response.getheaders():
            if sse and observed is not None and name.lower() == "content-length":
                continue
            if name.lower() not in {"connection", "proxy-connection", "transfer-encoding", "keep-alive", "set-cookie", "location"} and not (
                    fallback and name.lower() in {"x-codex-turn-state", "x-request-id", "openai-processing-ms"}):
                handler.send_header(name, value)
        if sse and not media:
            handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Connection", "close")
        if fallback:
            handler.send_header("X-Fleet-Failover", "1")
        handler.end_headers()
        handler.close_connection = True
    except (OSError, http.client.HTTPException) as exc:
        raise _ClientWriteDisconnect(exc) from exc

    upstream_incomplete: BaseException | None = None

    def chunks():
        nonlocal upstream_incomplete
        if initial:
            yield initial
        while True:
            try:
                chunk = response.read1(65536)
            except http.client.IncompleteRead as exc:
                upstream_incomplete = exc
                if exc.partial:
                    yield exc.partial
                return
            if not chunk:
                return
            yield chunk

    tail = b""
    terminal = b""
    oversized_event = None
    recovered_state = None
    recovered_items = {}
    for chunk in chunks():
        try:
            handler.wfile.write(chunk)
            handler.wfile.flush()
        except (OSError, http.client.HTTPException) as exc:
            raise _ClientWriteDisconnect(exc) from exc
        if sse and not terminal:
            frames = SSE_END.split(tail + chunk)
            tail = frames.pop()
            for frame in frames:
                event, payload = _sse_event(frame) if oversized_event is None else (oversized_event, {})
                oversized_event = None
                if observed is not None:
                    state = payload.get("response")
                    if isinstance(state, dict):
                        recovered_state = state
                        if bench.model_id(state.get("model")):
                            observed["returned_model"] = state["model"]
                    if event == b"response.output_item.done" and isinstance(payload.get("item"), dict):
                        recovered_items[payload.get("output_index", len(recovered_items))] = payload["item"]
                if event in (b"response.completed", b"response.failed", b"response.incomplete", b"error"):
                    terminal = event
            if len(tail) > MAX_PRELUDE:
                if oversized_event is None:
                    oversized_event = _sse_event(tail)[0]
                tail = tail[-3:]
            if observed is not None and terminal:
                break
    if sse and not terminal and observed is not None and not DIRECT_ROUTE_ONLY:
        # Only synthesize response.completed when complete output_item.done items arrived and
        # no partial SSE frame was cut mid-flight; never disguise an empty/truncated stream as OK.
        if recovered_items and not tail.strip():
            state = dict(recovered_state or {})
            state.setdefault("id", "fleet-stream-repaired")
            state.setdefault("object", "response")
            state["status"] = "completed"
            state["output"] = list(recovered_items.values())
            patch = (b'event: response.completed\ndata: ' +
                     json.dumps({"type": "response.completed", "response": state},
                                ensure_ascii=False).encode() + b'\n\n')
            try:
                handler.wfile.write(patch)
                handler.wfile.flush()
            except (OSError, http.client.HTTPException) as exc:
                raise _ClientWriteDisconnect(exc) from exc
            terminal = b"response.completed"
            observed["stream_repaired"] = True
    if upstream_incomplete is not None and not (sse and terminal == b"response.completed"):
        raise upstream_incomplete
    if sse and terminal != b"response.completed":
        return "provider_stream_failed" if terminal else "stream_interrupted"
    return "fallback_ok" if fallback else "primary_ok"


def _close_error(handler, status, message, raw=b"", retry_after=""):
    response = raw or json.dumps({"error": {"message": message, "type": "fleet_gateway_error"}}).encode()
    handler.close_connection = True
    try:
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(response)))
        if retry_after and re.fullmatch(r"[A-Za-z0-9 ,:\-]{1,64}", retry_after):
            handler.send_header("Retry-After", retry_after)
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.wfile.write(response)
        handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        pass


def _send_buffered(handler, status, hdr_list, raw):
    handler.close_connection = True
    try:
        handler.send_response(status)
        for name, value in hdr_list:
            if name.lower() not in {"connection", "proxy-connection", "transfer-encoding", "keep-alive", "set-cookie", "location", "content-length"}:
                handler.send_header(name, value)
        handler.send_header("Content-Length", str(len(raw)))
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.wfile.write(raw)
        handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        pass


def _inspect_compact_payload(raw):
    """Inspect a /responses/compact response (JSON or SSE) for max_output_tokens truncation."""
    obj = bench.object_json(raw)
    if not obj and b"data:" in raw:
        for frame in SSE_END.split(raw):
            ev, payload = _sse_event(frame)
            if ev in (b"response.completed", b"response.incomplete") and isinstance(payload.get("response"), dict):
                obj = payload["response"]
    if not isinstance(obj, dict):
        return False, False, {}
    inc = obj.get("incomplete_details")
    is_max_tokens = obj.get("status") == "incomplete" and isinstance(inc, dict) and inc.get("reason") == "max_output_tokens"
    has_output = isinstance(obj.get("output"), list) and len(obj["output"]) > 0
    return is_max_tokens, has_output, obj


def _post_compact_once(provider, out_path, payload, req_headers, timeout=120):
    raw_req = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    conn, _, fwd_headers = desktop_connection(provider, timeout, req_headers)
    try:
        conn.request("POST", out_path, raw_req, fwd_headers)
        resp = conn.getresponse()
        body = resp.read(MAX_BODY)
        return resp.status, list(resp.getheaders()), body
    finally:
        conn.close()


def _compact_via_chatgpt_oauth_pool(payload, wire_model, req_headers, timeout=90.0):
    clean_model = wire_model.split("/", 1)[1] if wire_model.startswith("ccs-gpt/") else wire_model
    pool_acct = chatgpt_oauth_pool.select_account(session_key="")
    if not pool_acct or not pool_acct.get("access_token"):
        return 503, [("Content-Type", "application/json")], b'{"error":{"message":"ChatGPT OAuth pool has no healthy account"}}'
    fwd_body = dict(payload)
    fwd_body["model"] = clean_model
    fwd_body["store"] = False
    raw_req = json.dumps(fwd_body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    parsed = urlsplit(chatgpt_oauth_pool.CHATGPT_CODEX_BASE)
    target_path = parsed.path.rstrip("/") + "/responses/compact"
    out_headers = {
        "Content-Type": "application/json",
        "Accept": req_headers.get("Accept") or "application/json",
        "Accept-Encoding": "identity",
        "Authorization": f"Bearer {pool_acct['access_token']}",
        "originator": req_headers.get("originator") or "codex_cli_rs",
        "User-Agent": req_headers.get("User-Agent") or "codex_cli_rs/0.117.0",
    }
    if pool_acct.get("account_id"):
        out_headers["ChatGPT-Account-Id"] = str(pool_acct["account_id"])
    for attempt in range(2):
        conn = _connect_external_https(parsed.hostname or "chatgpt.com", parsed.port or 443, timeout=timeout)
        try:
            conn.request("POST", target_path, body=raw_req, headers=out_headers)
            resp = conn.getresponse()
            raw_resp = resp.read(MAX_BODY)
            if (
                attempt == 0
                and resp.status == 400
                and re.search(r"unknown parameter|unsupported|max_output_tokens|reasoning", raw_resp.decode("utf-8", errors="ignore"), re.I)
            ):
                stripped = {k: v for k, v in fwd_body.items() if k not in ("max_output_tokens", "reasoning")}
                raw_req = json.dumps(stripped, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                continue
            chatgpt_oauth_pool.record_outcome(
                str(pool_acct["account_id"]),
                ok=resp.status < 400,
                status_code=resp.status,
                error=raw_resp.decode("utf-8", errors="ignore")[:160] if resp.status >= 400 else "",
            )
            return resp.status, list(resp.getheaders()), raw_resp
        finally:
            try:
                conn.close()
            except Exception:
                pass
    return 502, [("Content-Type", "application/json")], b'{"error":{"message":"ChatGPT OAuth compact failed"}}'


def models_proxy(handler):
    conn = http.client.HTTPConnection(*UPSTREAM, timeout=5)
    try:
        auth = handler.headers.get("Authorization")
        conn.request("GET", "/v1/models", headers={"Authorization": auth} if auth else {})
        response = conn.getresponse()
    except (OSError, http.client.HTTPException):
        conn.close()
        return _close_error(handler, 502, "Local model catalogue unavailable")
    try:
        _send(handler, response, b"", response.status)
    except (OSError, http.client.HTTPException):
        handler.close_connection = True
    finally:
        conn.close()


class _IntakeError(ValueError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class _ZstdInBuf(ctypes.Structure):
    _fields_ = [("src", ctypes.c_void_p), ("size", ctypes.c_size_t), ("pos", ctypes.c_size_t)]


class _ZstdOutBuf(ctypes.Structure):
    _fields_ = [("dst", ctypes.c_void_p), ("size", ctypes.c_size_t), ("pos", ctypes.c_size_t)]


@functools.lru_cache(maxsize=1)
def _load_libzstd():
    for candidate in ("/opt/homebrew/lib/libzstd.dylib", "/opt/homebrew/opt/zstd/lib/libzstd.dylib", "/usr/local/lib/libzstd.dylib"):
        if not pathlib.Path(candidate).is_file():
            continue
        try:
            lib = ctypes.CDLL(candidate)
            lib.ZSTD_createDStream.restype = ctypes.c_void_p
            lib.ZSTD_freeDStream.argtypes = [ctypes.c_void_p]
            lib.ZSTD_initDStream.argtypes = [ctypes.c_void_p]
            lib.ZSTD_initDStream.restype = ctypes.c_size_t
            lib.ZSTD_decompressStream.argtypes = [
                ctypes.c_void_p, ctypes.POINTER(_ZstdOutBuf), ctypes.POINTER(_ZstdInBuf)
            ]
            lib.ZSTD_decompressStream.restype = ctypes.c_size_t
            lib.ZSTD_isError.argtypes = [ctypes.c_size_t]
            lib.ZSTD_isError.restype = ctypes.c_uint
            return lib
        except OSError:
            continue
    return None


def _zstd_decompress(data: bytes, max_bytes: int) -> bytes:
    lib = _load_libzstd()
    if lib is not None:
        dstream = lib.ZSTD_createDStream()
        if not dstream:
            raise ValueError("ZSTD_createDStream failed")
        try:
            rc = lib.ZSTD_initDStream(dstream)
            if lib.ZSTD_isError(rc):
                raise ValueError("ZSTD_initDStream failed")
            src_buf = ctypes.create_string_buffer(data, len(data))
            in_b = _ZstdInBuf(ctypes.addressof(src_buf), len(data), 0)
            out_chunk = ctypes.create_string_buffer(65536)
            parts = []
            total = 0
            while in_b.pos < in_b.size:
                prev_pos = in_b.pos
                out_b = _ZstdOutBuf(ctypes.addressof(out_chunk), 65536, 0)
                res = lib.ZSTD_decompressStream(dstream, ctypes.byref(out_b), ctypes.byref(in_b))
                if lib.ZSTD_isError(res):
                    raise ValueError(f"ZSTD_decompressStream error {res}")
                if in_b.pos == prev_pos and out_b.pos == 0 and res != 0:
                    raise ValueError("ZSTD_decompressStream made no progress")
                if out_b.pos:
                    total += out_b.pos
                    if total > max_bytes:
                        raise _IntakeError(413, "Invalid request size")
                    parts.append(out_chunk.raw[:out_b.pos])
                elif res == 0 and in_b.pos < in_b.size:
                    # Multi-frame zstd stream: reset for next frame if trailing bytes exist
                    rc2 = lib.ZSTD_initDStream(dstream)
                    if lib.ZSTD_isError(rc2):
                        raise ValueError("ZSTD_initDStream reset failed")
            return b"".join(parts)
        finally:
            lib.ZSTD_freeDStream(dstream)
    for exe in ("/opt/homebrew/bin/zstd", "/usr/local/bin/zstd", "zstd"):
        try:
            proc = subprocess.run([exe, "-dc"], input=data, capture_output=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0:
            if len(proc.stdout) > max_bytes:
                raise _IntakeError(413, "Invalid request size")
            return proc.stdout
    raise ValueError("Unsupported zstd request encoding")


def _zlib_decompress(data: bytes, wbits: int, max_bytes: int) -> bytes:
    dec = zlib.decompressobj(wbits)
    out = dec.decompress(data, max_bytes + 1)
    if len(out) > max_bytes or dec.unconsumed_tail:
        raise _IntakeError(413, "Invalid request size")
    tail = dec.flush(max_bytes - len(out) + 1)
    out += tail
    if len(out) > max_bytes:
        raise _IntakeError(413, "Invalid request size")
    return out


def _decompress_request_body(raw: bytes, encoding: str, max_bytes: int) -> bytes:
    encodings = [e.strip().lower() for e in (encoding or "").split(",") if e.strip() and e.strip().lower() != "identity"]
    if not encodings:
        if raw.startswith(b"\x28\xb5\x2f\xfd"):
            encodings = ["zstd"]
        elif raw.startswith(b"\x1f\x8b"):
            encodings = ["gzip"]
    data = raw
    for enc in reversed(encodings):
        if enc == "zstd":
            data = _zstd_decompress(data, max_bytes)
        elif enc in ("gzip", "x-gzip"):
            data = _zlib_decompress(data, 16 + zlib.MAX_WBITS, max_bytes)
        elif enc == "deflate":
            try:
                data = _zlib_decompress(data, zlib.MAX_WBITS, max_bytes)
            except zlib.error:
                data = _zlib_decompress(data, -zlib.MAX_WBITS, max_bytes)
        else:
            raise ValueError(f"Unsupported Content-Encoding: {enc}")
    return data


def _read_request_body(handler, limit: int, *, incomplete_msg: str) -> bytes:
    te = (handler.headers.get("Transfer-Encoding") or "").strip().lower()
    if te:
        if te != "chunked" or handler.headers.get("Content-Length") is not None:
            raise ValueError(f"Unsupported framing te={te!r}")
        chunks: list[bytes] = []
        total = 0
        while True:
            line = handler.rfile.readline(65536)
            digits = line.rstrip(b"\r\n").split(b";", 1)[0]
            if not line.endswith(b"\r\n") or not re.fullmatch(rb"[0-9a-fA-F]+", digits):
                raise _IntakeError(400, incomplete_msg)
            size = int(digits, 16)
            if size == 0:
                while True:
                    tr = handler.rfile.readline(65536)
                    if tr == b"\r\n":
                        raw = b"".join(chunks)
                        return _decompress_request_body(raw, handler.headers.get("Content-Encoding") or "", limit)
                    if not tr.endswith(b"\r\n"):
                        raise _IntakeError(400, incomplete_msg)
            total += size
            if total > limit:
                raise _IntakeError(413, "Invalid request size")
            data = handler.rfile.read(size)
            if len(data) != size or handler.rfile.read(2) != b"\r\n":
                raise _IntakeError(400, incomplete_msg)
            chunks.append(data)
    cl_raw = (handler.headers.get("Content-Length") or "").strip()
    if not cl_raw:
        raise _IntakeError(400, "Invalid request size")
    length = int(cl_raw)
    if not 0 < length <= limit:
        raise _IntakeError(413 if length > limit else 400, "Invalid request size")
    raw = handler.rfile.read(length)
    if len(raw) != length:
        raise _IntakeError(400, incomplete_msg)
    return _decompress_request_body(raw, handler.headers.get("Content-Encoding") or "", limit)


def codex_auxiliary(handler):
    """Preserve the client's existing same-provider compaction and token-count endpoints."""
    try:
        handler.connection.settimeout(60)
        raw = _read_request_body(handler, DESKTOP_MAX_BODY, incomplete_msg="Incomplete request")
    except _IntakeError as exc:
        print(f"[model_failover] aux intake {exc.status}: {exc.message} path={handler.path} te={handler.headers.get('Transfer-Encoding')} ce={handler.headers.get('Content-Encoding')} cl={handler.headers.get('Content-Length')}", file=sys.stderr, flush=True)
        return _close_error(handler, exc.status, exc.message)
    except (OSError, ValueError, zlib.error) as exc:
        print(f"[model_failover] aux intake 400: {type(exc).__name__}: {exc} path={handler.path} te={handler.headers.get('Transfer-Encoding')} ce={handler.headers.get('Content-Encoding')} cl={handler.headers.get('Content-Length')}", file=sys.stderr, flush=True)
        return _close_error(handler, 400, "Invalid request")
    finally:
        _clear_handler_timeout(handler)
    req_path = urlsplit(handler.path).path
    out_path = req_path.removeprefix("/codex")
    is_compact = out_path.endswith("/compact")
    try:
        body = json.loads(raw)
        if not isinstance(body, dict) or not bench.model_id(body.get("model")):
            return _close_error(handler, 400, "Invalid Codex auxiliary model")
        wire = continuity.wire_name(body["model"])
        provider = runtime_provider(wire)
        fail_fast = DIRECT_ROUTE_ONLY or (req_path.startswith("/codex/") and _book_fail_fast(body["model"], wire))
        if fail_fast and not DIRECT_ROUTE_ONLY and not _book_fail_fast_pinned(wire, provider, pinned_providers()):
            return _close_error(handler, 503, "Requested Codex route is not pinned; fallback is disabled")
        headers = {
            k: v for k, v in handler.headers.items()
            if k.lower() not in {"content-encoding", "transfer-encoding", "content-length"}
        }
        headers["Accept-Encoding"] = "identity"
        effort = (body.get("reasoning") or {}).get("effort") if isinstance(body.get("reasoning"), dict) else None
        key = continuity.thread_key(handler.headers, wire, effort)
        remembered = ""
        if key and not fail_fast:
            with LOCK:
                picks = {(k[2], selected) for k, (selected, until) in SESSION_TARGETS.items()
                         if k[:2] == key[:2] and until > time.monotonic() and (effort is None or k[2] == effort)}
            if len(picks) == 1:
                level, remembered = picks.pop()
                scene = handler.headers.get("X-Fleet-Scenario") or continuity.default_scenario()
                allowed = desktop_routes(scene if scene in continuity.SCENARIO_METRICS else continuity.default_scenario())
                target = next((t for t in allowed.get((wire, level), []) if t["wire_model"] == remembered), None)
                if target and (target["provider"] != "codex-official" or
                               native_account(handler.headers) and runtime_provider(remembered) == "codex-official"):
                    try:
                        carried = continuity.protected_replay(body)
                    except ValueError:
                        carried = None
                    if carried is not None:
                        body, wire, provider = carried, remembered, target["provider"]
                        if effort is None and is_compact:
                            body["reasoning"] = {**(body.get("reasoning") or {}), "effort": level}
                        headers = {k: v for k, v in headers.items() if k.lower() not in {
                            "x-codex-turn-state", "conversation_id", "session-id", "session_id", "x-codex-turn-metadata"}}
                    elif not is_compact:
                        return _close_error(handler, 409, "Cannot move provider-owned compaction state")
        primary_payload = {**body, "model": wire}
        if provider in GEMINI_PROVIDERS:
            primary_payload, _ = sanitize_gemini_request_body(primary_payload)
        if not is_compact:
            raw = json.dumps(primary_payload, ensure_ascii=False, separators=(",", ":")).encode()
            conn, _, fwd_headers = desktop_connection(provider, 120, headers)
    except (ValueError, TypeError):
        return _close_error(handler, 400, "Invalid Codex auxiliary request")

    if not is_compact:
        try:
            conn.request("POST", out_path, raw, fwd_headers)
            response = conn.getresponse()
        except (OSError, http.client.HTTPException):
            conn.close()
            return _close_error(handler, 502, "Local Codex adapter unavailable")
        try:
            _send(handler, response, b"", response.status)
        except (OSError, http.client.HTTPException):
            handler.close_connection = True
        finally:
            conn.close()
        return

    if fail_fast:
        try:
            status, hdrs, resp_raw = _post_compact_once(provider, out_path, primary_payload, headers)
            if (DIRECT_COMPACT_ADAPT and is_compact and status == 404
                    and re.search(rb"Unsupported endpoint|responses/compact|Not Found", resp_raw, re.I)):
                status, hdrs, resp_raw = _post_compact_once(
                    provider, "/v1/responses", primary_payload, headers
                )
        except (OSError, http.client.HTTPException):
            return _close_error(handler, 502, "Requested Codex route unavailable; fallback is disabled")
        if 200 <= status < 300 and _inspect_compact_payload(resp_raw)[0]:
            return _close_error(handler, 502, "Upstream compaction exceeded max_output_tokens; fallback is disabled")
        return _send_buffered(handler, status, hdrs, resp_raw)

    # /responses/compact guard against reverse-proxy max_output_tokens truncation & dead 15722
    best_reply = None
    salvage_reply = None
    try:
        carried_for_backup = continuity.protected_replay(body)
    except ValueError:
        carried_for_backup = None
    primary_domain = f"desktop:{provider}" if provider else ""
    skip_primary = False
    if primary_domain and carried_for_backup is not None:
        with LOCK:
            _sync_breakers_locked()
            skip_primary = COOLDOWN.get(primary_domain, 0) > time.monotonic()

    status, hdrs, resp_raw = 503, [], b""
    is_max_tok = False
    primary_kind = ""
    if not skip_primary:
        try:
            status, hdrs, resp_raw = _post_compact_once(provider, out_path, primary_payload, headers, timeout=120)
        except (OSError, http.client.HTTPException):
            status, hdrs, resp_raw = 502, [], b""
            if provider == "gpt-official" or wire.startswith("ccs-gpt/"):
                try:
                    status, hdrs, resp_raw = _compact_via_chatgpt_oauth_pool(primary_payload, wire, headers)
                except (OSError, http.client.HTTPException):
                    status, hdrs, resp_raw = 502, [], b""
        is_max_tok, has_out, obj = _inspect_compact_payload(resp_raw)
        if 200 <= status < 400 and not is_max_tok:
            _breaker_record_success(primary_domain)
            return _send_buffered(handler, status, hdrs, resp_raw)
        best_reply = (status, hdrs, resp_raw)
        if is_max_tok and has_out:
            salvage_reply = (status, hdrs, obj)
        if status >= 400:
            primary_kind = error_kind(status, resp_raw, provider=provider)
            if primary_domain and primary_kind in {"quota", "authentication"}:
                cd = 600 if primary_kind == "authentication" else _parse_quota_cooldown(resp_raw, "")
                _breaker_record_failure(primary_domain, primary_kind, delay=cd, threshold=1, last_reason=primary_kind)
            elif primary_domain and primary_kind in {"rate_limit", "upstream", "timeout", "connection"}:
                _breaker_record_failure(
                    primary_domain,
                    primary_kind,
                    threshold=RATE_LIMIT_BREAKER_THRESHOLD if primary_kind == "rate_limit" else TRANSIENT_BREAKER_THRESHOLD,
                    last_reason=primary_kind,
                )

    # Retry 1: lower reasoning effort & ensure generous max_output_tokens on non-official routes
    if not skip_primary and primary_kind not in {"quota", "authentication"} and (
        is_max_tok or status in (400, 404, 408, 429, 500, 502, 503, 504)
    ):
        tuned = dict(primary_payload)
        tuned["reasoning"] = {"effort": "low"}
        if provider != "codex-official":
            tuned["max_output_tokens"] = max(int(body.get("max_output_tokens") or 0), 32768)
        for attempt_payload in (tuned,):
            try:
                r_st, r_hdrs, r_raw = _post_compact_once(provider, out_path, attempt_payload, headers, timeout=120)
            except (OSError, http.client.HTTPException):
                break
            r_max, r_out, r_obj = _inspect_compact_payload(r_raw)
            if 200 <= r_st < 400 and not r_max:
                _breaker_record_success(primary_domain)
                return _send_buffered(handler, r_st, r_hdrs, r_raw)
            if r_max and r_out and salvage_reply is None:
                salvage_reply = (r_st, r_hdrs, r_obj)
            if r_st == 400 and re.search(r"unknown parameter|unsupported|max_output_tokens|reasoning", r_raw.decode("utf-8", errors="ignore"), re.I):
                stripped = {k: v for k, v in primary_payload.items() if k not in ("max_output_tokens", "reasoning")}
                try:
                    s_st, s_hdrs, s_raw = _post_compact_once(provider, out_path, stripped, headers, timeout=120)
                    s_max, s_out, s_obj = _inspect_compact_payload(s_raw)
                    if 200 <= s_st < 400 and not s_max:
                        _breaker_record_success(primary_domain)
                        return _send_buffered(handler, s_st, s_hdrs, s_raw)
                    if s_max and s_out and salvage_reply is None:
                        salvage_reply = (s_st, s_hdrs, s_obj)
                except (OSError, http.client.HTTPException):
                    pass

    # Retry 2: cross-provider portable backup for compaction
    carried = carried_for_backup
    if carried is None:
        # A server-owned history pointer (previous_response_id) makes
        # protected_replay() return None, which used to disable the entire
        # cross-provider fallback and leave long-session compaction stuck on
        # a flaky Gemini upstream. Rebuild a client-owned history instead.
        try:
            cleaned = _adapt_fallback_body(body, {"effort": "low"})
        except (ValueError, TypeError):
            cleaned = None
        if isinstance(cleaned, dict) and cleaned.get("input"):
            carried = cleaned
    if carried is not None:
        stack_members = active_stack_members(codex_proxy_state())
        chains = _policy_fallback_chains()
        hops = [dict(h) for h in (chains.get(wire) or chains.get(body["model"]) or [])
                if h.get("provider") in stack_members
                and not _provider_billing_blocked(h.get("provider"))]
        scene = handler.headers.get("X-Fleet-Scenario") or continuity.default_scenario()
        allowed = desktop_routes(scene if scene in continuity.SCENARIO_METRICS else continuity.default_scenario())
        for peer in allowed.get((wire, effort or "high"), []):
            if (peer["provider"] not in {h.get("provider") for h in hops}
                    and not _provider_billing_blocked(peer["provider"])):
                hops.append(peer)
        backup_headers = {k: v for k, v in headers.items() if k.lower() in {"content-type", "accept", "accept-encoding", "user-agent"}}
        for hop in hops:
            hp = hop.get("provider")
            hw = hop.get("wire_model")
            if not hp or not hw or hp == provider:
                continue
            if hp == "codex-official" and not (native_account(handler.headers) and runtime_provider(hw) == "codex-official"):
                continue
            b_payload = {**carried, "model": hw, "reasoning": {"effort": "low"}}
            if hp != "codex-official":
                b_payload["max_output_tokens"] = max(int(body.get("max_output_tokens") or 0), 32768)
            if hp in GEMINI_PROVIDERS:
                b_payload, _ = sanitize_gemini_request_body(b_payload)
            try:
                if hp == "gpt-official" and UPSTREAM == ("127.0.0.1", 3425):
                    b_st, b_hdrs, b_raw = _compact_via_chatgpt_oauth_pool(b_payload, hw, headers)
                else:
                    h_hdrs = headers if hp == "codex-official" else backup_headers
                    b_st, b_hdrs, b_raw = _post_compact_once(hp, out_path, b_payload, h_hdrs, timeout=120)
            except (OSError, http.client.HTTPException):
                continue
            b_max, b_out, b_obj = _inspect_compact_payload(b_raw)
            if 200 <= b_st < 400 and not b_max:
                _breaker_record_success(f"desktop:{hp}")
                return _send_buffered(handler, b_st, b_hdrs, b_raw)
            if best_reply is None:
                best_reply = (b_st, b_hdrs, b_raw)
            if b_max and b_out and salvage_reply is None:
                salvage_reply = (b_st, b_hdrs, b_obj)

    if salvage_reply is not None:
        s_st, s_hdrs, s_obj = salvage_reply
        patched = dict(s_obj)
        patched["status"] = "completed"
        patched.pop("incomplete_details", None)
        return _send_buffered(handler, s_st, s_hdrs, json.dumps(patched, ensure_ascii=False, separators=(",", ":")).encode())

    if best_reply and best_reply[2]:
        return _send_buffered(handler, *best_reply)
    return _close_error(handler, 502, "Local Codex adapter unavailable")


def desktop_routes(scenario="coding"):
    return continuity.routes(scenario, codex_proxy_state(), PROVIDER_PREFIX)


def desktop_state(client, models, published, studio_data, adapter):
    catalog = continuity.catalogue().get("models", [])
    visible = [m for m in catalog if m.get("supported_in_api") and
               (m.get("visibility") == "list" or m.get("visibility") == "hide" and m["slug"].startswith("ccs-"))]
    legacy = {m["slug"] for m in visible if m.get("visibility") == "hide"}
    installed = {m["id"] for m in models if "configured" in m.get("scopes", [])}
    installed.update(bench.canonical(m["slug"]) for m in visible)
    levels = defaultdict(set)
    for m in visible:
        levels[m["slug"]].update(x["effort"] for x in m.get("supported_reasoning_levels", []))
    ids = {bench.canonical(w) for w in levels}
    pinned = pinned_providers()
    fail_fast_prefixes = book_fail_fast_prefixes()
    scopes = {r["dim_id"]:r["label"] for r in studio_data.get("failover_ladders", [])}
    grades = {r["id"]:r.get("dimensions", {}) for r in studio_data.get("models", [])}
    profiles = {(p["model"], p["effort"], metric) for p in published.get("profiles", []) if not p.get("qualified")
                for metric,score in p.get("scores", {}).items() if type(score) in (int, float)}
    scenarios = []
    for dim, metric in continuity.SCENARIO_METRICS.items():
        mapping = {} if DIRECT_ROUTE_ONLY else desktop_routes(dim)
        rows = []
        for wire in sorted(levels):
            model, provider = bench.canonical(wire), runtime_provider(wire)
            for effort in sorted(levels[wire]):
                peers = mapping.get((wire, effort), [])
                ready = []
                seen = set()
                for peer in peers:
                    if peer["provider"] in seen or not (peer["provider"] in pinned or adapter["single_attempt"]):
                        continue
                    seen.add(peer["provider"])
                    ready.append({k:v for k,v in peer.items() if k not in {"context","modalities"}})
                reason = ""
                if DIRECT_ROUTE_ONLY or wire.startswith(fail_fast_prefixes):
                    reason = "只走所选线路，失败直接报错"
                elif (model, effort, metric) not in profiles:
                    reason = "缺少该强度的公开成绩"
                elif grades.get(model, {}).get(dim, {}).get("display_score") is None:
                    reason = "缺少该场景评分"
                elif not provider or provider not in pinned and not adapter["single_attempt"]:
                    reason = "当前主路未验证单次转发"
                elif not ready:
                    reason = "缺少同档、同强度且通过实测的跨供应商备路"
                rows.append(dict(model=model, wire_model=wire, provider=provider, effort=effort, reason=reason, legacy_source=wire in legacy,
                                 targets=[] if reason else ready[:MAX_ATTEMPTS-1]))
        rows.extend(dict(model=m, wire_model=m, provider="", effort="", reason="当前 Codex 目录未开放", targets=[])
                    for m in sorted(installed - ids))
        scenarios.append(dict(id=dim, label=scopes.get(dim, dim), rows=rows))
    drill = bench.read_document(ROOT / "state/codex-continuity-drill.json")
    return {"active": bool(client.get("desktop_entry")), "direct_only": DIRECT_ROUTE_ONLY,
            "default_scenario": continuity.default_scenario(),
            "scenarios": scenarios, "models": len(installed), "hold_seconds": continuity.HOLD_SECONDS,
            "drill": drill if drill.get("verified") is True else None}


def routed_model_name(value):
    """Normalize a routed model name when comparing it with an upstream reply.

    bench.canonical() only strips ccs-<family>/ prefixes and does not recognise
    numbered channels such as ccs-gemini-2/. Upstreams answer with the bare model
    name, so compare the segment after the last '/' on both sides. This keeps real
    model substitutions detectable without changing global benchmark matching.
    """
    return bench.canonical(str(value).rsplit("/", 1)[-1])


def proxy(handler, upstream=UPSTREAM, *, desktop=False):
    try:
        limit = DESKTOP_MAX_BODY if desktop else MAX_BODY
        handler.connection.settimeout(60 if desktop else 25)
        original = _read_request_body(handler, limit, incomplete_msg="Incomplete Responses request")
        length = len(original)
        body = json.loads(original)
        if not isinstance(body, dict) or not bench.model_id(body.get("model")):
            return _close_error(handler, 400, "Invalid Responses model")
    except _IntakeError as exc:
        print(f"[model_failover] proxy intake {exc.status}: {exc.message} path={handler.path} te={handler.headers.get('Transfer-Encoding')} ce={handler.headers.get('Content-Encoding')} cl={handler.headers.get('Content-Length')}", file=sys.stderr, flush=True)
        return _close_error(handler, exc.status, exc.message)
    except (OSError, ValueError, zlib.error) as exc:
        print(f"[model_failover] proxy intake 400: {type(exc).__name__}: {exc} path={handler.path} te={handler.headers.get('Transfer-Encoding')} ce={handler.headers.get('Content-Encoding')} cl={handler.headers.get('Content-Length')}", file=sys.stderr, flush=True)
        return _close_error(handler, 400, "Invalid Responses request")
    finally:
        _clear_handler_timeout(handler)

    model = body["model"]
    wire_model = continuity.wire_name(model) if desktop else model
    fail_fast = DIRECT_ROUTE_ONLY or (desktop and _book_fail_fast(model, wire_model))
    effort = (body.get("reasoning") or {}).get("effort") if isinstance(body.get("reasoning"), dict) else None
    if not isinstance(effort, str) or effort not in EFFORTS:
        effort = None
    scenario = handler.headers.get("X-Fleet-Scenario") or continuity.default_scenario()
    if scenario not in continuity.SCENARIO_METRICS:
        scenario = continuity.default_scenario()
    live = desktop_routes(scenario) if desktop and not fail_fast else {}
    provider = runtime_provider(wire_model)
    pinned = pinned_providers() if desktop else set()
    if fail_fast and not DIRECT_ROUTE_ONLY and not _book_fail_fast_pinned(wire_model, provider, pinned):
        return _close_error(handler, 503, "Requested Codex route is not pinned; fallback is disabled")
    if desktop and model.startswith("gemini-") and wire_model == model and provider != "fandai":
        return _close_error(handler, 400, "Gemini model is unavailable in the current Codex catalogue")
    # Dual-window concurrency guard: in live desktop mode, route ccs-gpt/* (when 15722 is unused)
    # or bare gpt-* when another window switched proxy_route away from codex-official directly
    # through the ChatGPT OAuth Pool; if OAuth pool fails and fallback_chains has backups (e.g. DeepSeek),
    # fall through cleanly into the failover chain instead of failing hard.
    stack_members = active_stack_members(codex_proxy_state()) if desktop else set()
    explicit_chains = _policy_fallback_chains() if desktop and not fail_fast else {}
    raw_explicit_hops = explicit_chains.get(wire_model) or explicit_chains.get(model) or []
    explicit_hops = [h for h in raw_explicit_hops
                     if h.get("provider") in stack_members
                     and not _provider_billing_blocked(h.get("provider"))]
    if desktop and upstream == UPSTREAM and (
        wire_model.startswith("ccs-gpt/")
        or (wire_model.startswith(("gpt-", "o1", "o3", "o4")) and "/" not in wire_model and provider != "codex-official")
    ):
        sk = handler.headers.get("session_id") or handler.headers.get("session-id") or handler.headers.get("conversation_id") or ""
        ok, oauth_status, oauth_error = _proxy_via_chatgpt_oauth_pool(
            handler, body, wire_model, sk, allow_fallback=bool(explicit_hops)
        )
        if ok:
            return
        if fail_fast:
            if oauth_error:
                return _close_error(handler, oauth_status, "ChatGPT account route failed", oauth_error)
            handler.close_connection = True
            return
        if explicit_hops:
            provider = "gpt-official"
    has_state = any(handler.headers.get(key) for key in ("x-codex-turn-state", "conversation_id"))
    session = continuity.thread_key(handler.headers, wire_model, effort) if desktop else None
    replay = None
    if desktop:
        primary_domain = "desktop:" + provider
        official_login = native_account(handler.headers) and codex_proxy_state().get("proxy_route") == "codex-official"
        backups = []
        single = not fail_fast and adapter_policy()["single_attempt"]
        if explicit_hops:
            seen_p = {provider}
            for hop in explicit_hops:
                hp = hop["provider"]
                if hp in seen_p:
                    continue
                seen_p.add(hp)
                backups.append({
                    "provider": hp,
                    "model": hop.get("model") or routed_model_name(hop["wire_model"]),
                    "wire_model": hop["wire_model"],
                    "effort": hop.get("effort") or effort,
                    "transport": hop.get("transport", ""),
                    "strip_images": bool(hop.get("strip_images")),
                    "explicit_chain": True,
                    "primary_fault_domain": primary_domain,
                    "fault_domain": "desktop:" + hp,
                })
            backups = backups[:MAX_ATTEMPTS - 1]
        elif not fail_fast and (provider in pinned or single):
            domains = set()
            for peer in live.get((wire_model, effort), []):
                if peer["provider"] == "codex-official" and not official_login:
                    continue
                if peer["provider"] in domains or peer["provider"] not in pinned and not single:
                    continue
                if _provider_billing_blocked(peer["provider"]):
                    continue
                domains.add(peer["provider"])
                backups.append({**peer, "primary_fault_domain": primary_domain, "fault_domain": "desktop:" + peer["provider"]})
            if backups:
                try:
                    replay = continuity.protected_replay(body)
                except (OSError, ValueError, TypeError):
                    pass
                backups = [p for p in backups if replay is not None and continuity.fits_request(replay, p)][:MAX_ATTEMPTS - 1]
    else:
        backups = [] if fail_fast or has_state or handler.path != "/v1/responses" else available_backups(body, length, provider)
    if backups and not desktop:
        import magpie_optimizer

        # A replay may leave the primary provider's trust boundary.
        try:
            current_mask = magpie_optimizer.load_config().get("privacy_masking") or {}
            safeguards = {"privacy_masking": {"mask_secrets": True, "mask_personal": True, "mask_private_ip": True,
                                             "custom_words": current_mask.get("custom_words", [])}}
            if magpie_optimizer.mask_text(json.dumps(body, ensure_ascii=False), safeguards, record=False).get("count"):
                backups = []
        except (OSError, ValueError, TypeError, AttributeError):
            backups = []
    primary = {"model": wire_model, "provider": provider, "effort": effort, "wire_model": wire_model,
               "fault_domain": backups[0]["primary_fault_domain"] if backups else ""}
    receipt = {"id": uuid.uuid4().hex, "at": dt.datetime.now(bench.SHANGHAI).isoformat(timespec="seconds"),
               "requested_model": model, "effort": effort, "attempts": [], "outcome": "no_backup"}
    if desktop:
        receipt.update(entry="desktop", scenario=scenario)
        if handler.headers.get("X-Fleet-Check") == "continuity":
            receipt["synthetic"] = True
    headers = {key: value for key, value in handler.headers.items() if key.lower() in {
        "authorization", "content-type", "accept", "openai-beta", "openai-organization", "openai-project",
        "session_id", "session-id", "conversation_id", "originator", "user-agent", "x-codex-turn-state",
        "x-codex-turn-metadata", "chatgpt-account-id", "version", "x-codex-beta-features"
    }}
    headers["Accept-Encoding"] = "identity"
    deadline = time.monotonic() + (240 if desktop else PRE_OUTPUT_BUDGET if backups else 120)
    original_error = None
    candidates = [primary, *backups]
    if desktop and explicit_hops and provider == "gpt-official" and (
        wire_model.startswith("ccs-gpt/") or wire_model.startswith(("gpt-", "o1", "o3", "o4"))
    ) and upstream == UPSTREAM:
        candidates = list(backups)
    remembered, until = "", 0
    if session and backups:
        with LOCK:
            remembered, until = SESSION_TARGETS.get(session, ("", 0))
        if until > time.monotonic():
            candidates.sort(key=lambda c: c["wire_model"] != remembered)
    acquired_probes = []
    if desktop and backups:
        with LOCK:
            _sync_breakers_locked()
            now = time.monotonic()
            available = []
            for c in candidates:
                p_dom = c.get("fault_domain")
                s_dom = (p_dom, c["wire_model"], effort) if p_dom else None
                if _is_domain_paused_locked(p_dom, now) or (s_dom and _is_domain_paused_locked(s_dom, now)):
                    continue
                if _try_acquire_half_open_locked(p_dom, now):
                    acquired_probes.append(p_dom)
                if s_dom and _try_acquire_half_open_locked(s_dom, now):
                    acquired_probes.append(s_dom)
                available.append(c)
        # When every route is cooling, get one authoritative response from the requested model.
        candidates = available or [primary]
        if not available:
            receipt["outcome"] = "routes_cooling"
    transient_retries = 0
    try:
        candidate_index = 0
        while candidate_index < len(candidates):
            candidate = candidates[candidate_index]
            candidate_index += 1
            # A same-route retry must replay byte-identical headers/body and must not be
            # labelled as a cross-provider failover.
            i = candidate is not primary and not candidate.get("same_route_retry")
            if deadline <= time.monotonic():
                break
            wire = candidate["wire_model"]
            attempt = {key: candidate.get(key) for key in ("model", "provider", "effort", "benchmark", "score")}
            domain = candidate.get("fault_domain")
            specific_domain = (domain, wire, effort) if (desktop and domain) else None
            with LOCK:
                _sync_breakers_locked()
                paused = _is_domain_paused_locked(domain, time.monotonic())
            if paused and not desktop:
                continue
            timeout = min((105 if desktop else 25) if backups else 180, max(0.25, deadline - time.monotonic()))
            direct = desktop and candidate["provider"] in pinned
            conn = None
            receipt["attempts"].append(attempt)
            committed = False
            submitted = False
            err_body_raw = b""
            if desktop and candidate.get("transport") == "oauth_pool" and upstream == UPSTREAM:
                attempt["transport"] = "chatgpt_oauth_pool"
                sk = handler.headers.get("session_id") or handler.headers.get("session-id") or handler.headers.get("conversation_id") or ""
                oauth_body = _adapt_fallback_body(body, candidate)
                has_more = candidate_index < len(candidates)
                ok, st_code, err_raw = _proxy_via_chatgpt_oauth_pool(
                    handler, oauth_body, wire, sk, allow_fallback=has_more, fallback_header=True
                )
                if ok:
                    attempt["status"] = 200
                    receipt["outcome"] = "fallback_ok"
                    _breaker_record_success(domain, specific_domain)
                    return
                attempt["status"] = st_code or 502
                kind = error_kind(st_code or 502, err_raw, provider="gpt-official") or "upstream"
                attempt["reason"] = kind
                if original_error is None:
                    original_error = (st_code or 502, err_raw, "")
                if domain:
                    cd = _parse_quota_cooldown(err_raw, "") if kind == "quota" else 45
                    _breaker_record_failure(domain, kind, delay=cd, threshold=1, last_reason=kind)
                continue
            try:
                allowed = {"content-type", "accept", "accept-encoding", "user-agent"}
                if desktop and i and candidate["provider"] == "codex-official":
                    if runtime_provider(wire) != "codex-official":
                        attempt["reason"] = "destination_changed"
                        continue
                    allowed.update({"authorization", "chatgpt-account-id", "originator", "openai-beta", "version"})
                route_headers = headers if not i else {k: val for k, val in headers.items() if k.lower() in allowed}
                data_model = wire
                path = "/v1/responses" if desktop else handler.path
                if direct:
                    conn, path, route_headers = desktop_connection(candidate["provider"], timeout, route_headers)
                    attempt["transport"] = "ccswitch_stack"
                else:
                    conn = http.client.HTTPConnection(*upstream, timeout=timeout)
                returning = desktop and not i and remembered and remembered != wire
                if desktop and i and candidate.get("explicit_chain"):
                    data_body = _adapt_fallback_body(body, candidate)
                else:
                    data_body = replay if desktop and i else continuity.portable_body(body) if returning else body
                if data_body is None:
                    attempt["reason"] = "history_not_portable"
                    continue
                if candidate.get("effort_override"):
                    data_body = dict(data_body)
                    data_body["reasoning"] = {**(data_body.get("reasoning") or {}), "effort": candidate["effort_override"]}
                if candidate.get("min_max_output_tokens") and candidate.get("provider") != "codex-official":
                    data_body = dict(data_body)
                    data_body["max_output_tokens"] = max(int(data_body.get("max_output_tokens") or 0), int(candidate["min_max_output_tokens"]))
                if candidate.get("provider") in GEMINI_PROVIDERS:
                    data_body, schema_changed = sanitize_gemini_request_body(data_body)
                else:
                    schema_changed = False
                if returning:
                    route_headers = {k:v for k,v in route_headers.items() if k.lower() not in {"x-codex-turn-state", "conversation_id"}}
                data = original if (data_body is body and data_model == model and not candidate.get("effort_override") and not candidate.get("min_max_output_tokens") and not schema_changed) else json.dumps(
                    {**data_body, "model": data_model}, ensure_ascii=False, separators=(",", ":")).encode()
                conn.connect()
                submitted = True
                conn.request("POST", path, body=data, headers=route_headers)
                response = conn.getresponse()
                status = response.status
                attempt["status"] = status
                retry_after = response.getheader("Retry-After") or ""
                if status >= 300 and fail_fast:
                    raw = response.read()
                    receipt["outcome"] = "upstream_error"
                    _send_buffered(handler, status, response.getheaders(), raw)
                    return
                if status >= 300:
                    try:
                        raw = response.read(16384)
                    except (OSError, http.client.HTTPException):
                        raw = b""
                    err_body_raw = raw
                    kind = error_kind(status, raw, provider=candidate["provider"])
                    if original_error is None or not i:
                        content_type = response.getheader("Content-Type") or ""
                        original_error = (status, raw if "json" in content_type and bench.object_json(raw) else b"", retry_after)
                elif response.getheader("Content-Type", "").lower().startswith("text/event-stream") or (
                    body.get("stream") is True and not response.getheader("Content-Type")
                ):
                    initial, stream_error = _sse_prelude(response, deadline, attempt if desktop else None)
                    kind = {
                        "rate_limit_exceeded": "rate_limit", "insufficient_quota": "quota",
                        "server_error": "upstream", "overloaded": "upstream", "model_not_found": "model_mapping",
                        "prelude_disconnect": "connection", "max_output_tokens": "max_output_tokens",
                    }.get(stream_error, "")
                    actual = attempt.get("returned_model")
                    if desktop and i and actual and routed_model_name(actual) != routed_model_name(wire):
                        kind = "model_mapping"
                    if fail_fast and kind and initial and stream_error != "prelude_disconnect":
                        committed = True
                        receipt["outcome"] = _send(handler, response, initial, status, observed=attempt)
                        return
                    if kind and not original_error:
                        original_error = (502, json.dumps({"error":{"code": stream_error or kind}}).encode(), "")
                    if not kind or (not backups and not fail_fast):
                        if not (desktop and kind == "max_output_tokens" and transient_retries < DESKTOP_TRANSIENT_RETRIES and not committed):
                            committed = True
                            if conn.sock:
                                conn.sock.settimeout(110)
                            receipt["outcome"] = _send(handler, response, initial, status, i, attempt if desktop else None)
                            attempt["reason"] = kind
                            if receipt["outcome"] in ("primary_ok", "fallback_ok", "sticky_ok"):
                                _breaker_record_success(domain, specific_domain)
                            elif domain and receipt["outcome"] in ("stream_interrupted", "provider_stream_failed"):
                                _breaker_record_failure(
                                    domain, "stream_interrupted",
                                    threshold=STREAM_BREAKER_THRESHOLD, last_reason=receipt["outcome"],
                                )
                            return
                else:
                    committed = True
                    receipt["outcome"] = _send(handler, response, b"", status, i)
                    if receipt["outcome"] in ("primary_ok", "fallback_ok", "sticky_ok"):
                        _breaker_record_success(domain, specific_domain)
                    return
            except (ValueError, sqlite3.Error):
                kind = "destination_changed"
                retry_after = ""
            except (OSError, http.client.HTTPException) as exc:
                if committed:
                    handler.close_connection = True
                    receipt["outcome"] = "stream_interrupted"
                    if isinstance(exc, _ClientWriteDisconnect):
                        attempt["reason"] = f"client_disconnected:{type(exc.cause).__name__}"
                    else:
                        attempt["reason"] = f"upstream_stream_error:{type(exc).__name__}"
                        if domain:
                            _breaker_record_failure(
                                domain, "stream_interrupted",
                                threshold=STREAM_BREAKER_THRESHOLD, last_reason=attempt["reason"],
                            )
                    return
                kind = "timeout" if isinstance(exc, (TimeoutError, socket.timeout)) else "connection"
                if submitted and not (desktop and replay is not None and backups):
                    # This branch is only reachable with committed False, i.e. _send()
                    # has not written a single byte to the client yet. Replaying an
                    # idempotent generation request is therefore safe on the desktop
                    # entry; let the bounded same-route retry handle a flaky upstream
                    # instead of turning one reset connection into a hard 502.
                    if not (desktop and not fail_fast and transient_retries < DESKTOP_TRANSIENT_RETRIES):
                        kind = "delivery_unknown"
                retry_after = ""
                if original_error is None and not fail_fast:
                    original_error = (502, json.dumps({"error": {
                        "message": "上游连接在返回前中断（网关已尝试同路由重试）",
                        "code": "stream_interrupted",
                        "type": "fleet_gateway_error"}}).encode(), "")
            finally:
                if conn is not None:
                    conn.close()
            attempt["reason"] = kind or "request_rejected"
            can_same_route_max_tok = (
                kind == "max_output_tokens"
                and not candidate.get("same_route_retry")
                and candidate is primary
            )
            if fail_fast and kind:
                receipt["outcome"] = kind
                break
            if (desktop and not committed and (not backups or can_same_route_max_tok)
                    and kind in DESKTOP_TRANSIENT_KINDS
                    and transient_retries < DESKTOP_TRANSIENT_RETRIES
                    and time.monotonic() < deadline - 5):
                transient_retries += 1
                delay = DESKTOP_TRANSIENT_BACKOFF[min(transient_retries - 1,
                                                      len(DESKTOP_TRANSIENT_BACKOFF) - 1)]
                attempt["transient_retry_scheduled"] = delay
                retry_cand = {**primary, "same_route_retry": True}
                if kind == "max_output_tokens":
                    retry_cand["effort_override"] = "low"
                    retry_cand["min_max_output_tokens"] = 32768
                    for rem in candidates[candidate_index:]:
                        rem["effort_override"] = "low"
                        rem["min_max_output_tokens"] = max(int(rem.get("min_max_output_tokens") or 0), 32768)
                    candidates.insert(candidate_index, retry_cand)
                else:
                    candidates.append(retry_cand)
                time.sleep(delay)
            if (kind == "delivery_unknown" and not (desktop and explicit_hops and not committed and candidate_index < len(candidates))) or (kind == "model_not_allowed" and not desktop):
                receipt["outcome"] = kind
                break
            if domain and kind in {"authentication", "rate_limit", "quota", "timeout", "connection", "upstream", "no_account", "model_not_allowed"}:
                if kind == "quota":
                    delay = _parse_quota_cooldown(err_body_raw, retry_after)
                    _breaker_record_failure(domain, kind, delay=delay, threshold=1, last_reason=kind)
                elif kind == "authentication":
                    delay = 600
                    _breaker_record_failure(domain, kind, delay=delay, threshold=1, last_reason=kind)
                elif desktop and kind in {"model_not_allowed", "no_account", "rate_limit"}:
                    delay = max(1, retry_seconds(retry_after))
                    _breaker_record_failure(specific_domain, kind, delay=delay, threshold=1, last_reason=kind, persist=False)
                    if kind == "rate_limit":
                        _breaker_record_failure(
                            domain, kind,
                            threshold=RATE_LIMIT_BREAKER_THRESHOLD, last_reason=kind,
                        )
                else:
                    delay = max(1, retry_seconds(retry_after))
                    with LOCK:
                        COOLDOWN[domain] = max(COOLDOWN.get(domain, 0), time.monotonic() + delay)
                        st = BREAKER_STATE.setdefault(
                            domain,
                            {"state": "closed", "consecutive_failures": 0, "last_reason": "", "probe_inflight": False},
                        )
                        st["had_cooldown"] = True
                    _breaker_record_failure(
                        domain, kind,
                        threshold=TRANSIENT_BREAKER_THRESHOLD, last_reason=kind,
                    )
            elif domain:
                _release_half_open_probes([domain, specific_domain])
            if not kind:
                receipt["outcome"] = "request_rejected"
                break
        if len(receipt["attempts"]) > 1 and receipt["outcome"] != "delivery_unknown":
            receipt["outcome"] = ("transient_retries_exhausted" if transient_retries and not backups
                                  else "backups_failed")
        status, raw, retry_after = original_error or (502, b"", "")
        if desktop and not fail_fast:
            replaced_status, replaced_raw = _suppress_backup_quota_error(
                status, raw, model, provider, receipt["attempts"]
            )
            if replaced_status != status:
                receipt["quota_402_suppressed"] = True
                status, raw, retry_after = replaced_status, replaced_raw, ""
        message = ("Requested Codex route failed; fallback is disabled" if fail_fast
                   else "No qualified model route completed this request")
        _close_error(handler, status, message, raw, retry_after)
    finally:
        _release_half_open_probes(acquired_probes)
        receipt["transient_retries"] = transient_retries
        if desktop and receipt["attempts"]:
            served = receipt["attempts"][-1]
            if receipt["outcome"] == "fallback_ok":
                receipt["served_model"] = bench.canonical(served.get("returned_model") or served["model"])
                if served.get("returned_model") and routed_model_name(served["returned_model"]) != routed_model_name(wire):
                    receipt["outcome"] = "model_mismatch"
                elif len(receipt["attempts"]) == 1 and remembered == wire and until > time.monotonic():
                    receipt["outcome"] = "sticky_ok"
                if session and receipt["outcome"] != "model_mismatch":
                    with LOCK:
                        if len(SESSION_TARGETS) >= 2048:
                            SESSION_TARGETS.pop(next(iter(SESSION_TARGETS)))
                        SESSION_TARGETS[session] = (wire, time.monotonic() + continuity.HOLD_SECONDS)
            elif session and receipt["outcome"] == "primary_ok":
                with LOCK:
                    SESSION_TARGETS.pop(session, None)
        if receipt["outcome"] != "primary_ok" or transient_retries:
            _receipt(receipt)


def review_candidates(client, cohorts, task_cohorts, models, inventory, evaluation):
    """Show same-setting evidence and live validation gaps for the user's primary coding model."""
    current, effort = bench.canonical(bench.model_id(client.get("model"))), client.get("effort")
    candidates = [c for c in task_cohorts if c["domain"] == "coding" and c["effort"] == effort
                  and any(r["model"] == current for r in c["rows"])]
    if not candidates:
        candidates = [c for c in cohorts if c["rankable"] and c["benchmark"] == "Terminal-Bench 4.1"
                      and c["source"] == "https://www.tbench.ai/" and c["effort"] == effort and c["harness"] == "Codex"
                      and any(r["model"] == current for r in c["rows"])]
    tiers = {m["id"]: m["tiers"].get("coding") for m in models}
    receipts = {r["model"]: r for r in (evaluation or {}).get("results", [])}
    review = []
    for suite in candidates:
        scores = {r["model"]: r["score"] for r in suite["rows"]}
        for (provider, wire), route in inventory.items():
            model = bench.canonical(wire)
            if (provider not in PROVIDER_PREFIX or model == current or model not in scores
                    or scores[model] < scores[current] or effort not in {_named_level(v) for v in route["efforts"]}):
                continue
            if tiers.get(current) and tiers.get(model) and tiers[model] != tiers[current]:
                continue
            reason = []
            if not (tiers.get(current) and tiers.get(model)):
                reason.append("编程档位待核定")
            if provider == "gpt-official":
                reason.append("GPT 账号与上游独立性待核验")
            last = receipts.get(model, {})
            if last.get("provider") == provider and last.get("status") in ("quota", "rate_limit"):
                reason.append("最近一次通道实测返回 429")
                if last.get("retry_at"):
                    reason.append("供应商重试时间 " + last["retry_at"][:16].replace("T", " "))
            reason.append("线路与费用核验后方可自动接手")
            review.append({"model": model, "provider": provider, "suite": suite["benchmark"], "source": suite["source"],
                           "harness": suite["harness"], "bench_effort": effort, "score": scores[model],
                           "primary_score": scores[current], "reason": " · ".join(reason)})
    return sorted(review, key=lambda r: (r["provider"] == "gpt-official", -r["score"], r["model"]))


def client_state():
    client = {}
    try:
        with (bench.HOME / ".codex/config.toml").open("rb") as fp:
            config = tomllib.load(fp)
        native = config.get("model_providers", {}).get(config.get("model_provider"), {})
        endpoint = urlsplit(native.get("base_url", ""))
        client = {
            "model": bench.model_id(config.get("model")), "effort": config.get("model_reasoning_effort"),
            "active": endpoint.hostname in {"127.0.0.1", "localhost"} and endpoint.port == 21003,
            "desktop_entry": (endpoint.hostname in {"127.0.0.1", "localhost"} and endpoint.port == 21003
                              and endpoint.path.rstrip("/") == "/codex/v1" and native.get("requires_openai_auth") is True
                              and not native.get("supports_websockets") and native.get("request_max_retries") == 0
                              and native.get("stream_max_retries") == 0),
            "local_port": endpoint.port if endpoint.hostname in {"127.0.0.1", "localhost"} else None,
            "provider": runtime_provider(bench.model_id(config.get("model"))),
        }
    except (OSError, TypeError, ValueError):
        pass
    return client


def public_state(cohorts=None, published=None, models=(), evaluation=None, studio_data=None):
    client = client_state()
    route_map = mappings()
    task_cohorts = public_task_cohorts(published or {})
    try:
        inventory = bench.codex_routes()
    except (OSError, sqlite3.Error):
        inventory = {}
    peers = public_peers(task_cohorts, models, inventory)
    adapter = adapter_policy()
    if studio_data is None:
        studio_data = continuity.studio.build_studio_snapshot(models, published or {}) if models else {}
    return {
        "client": client,
        "desktop": desktop_state(client, models, published or {}, studio_data, adapter),
        "review": review_candidates(client, cohorts or [], task_cohorts, models, inventory, evaluation),
        "public_peers": peers,
        "max_attempts": MAX_ATTEMPTS,
        "stack_active": bool(active_stack_members(codex_proxy_state())),
        "adapter": adapter,
        "mappings": [{"provider": key[0], "model": key[1], "effort": key[2], "targets": [
            {k: target[k] for k in ("model", "provider", "effort", "tier", "domain", "benchmark", "score")}
            for target in targets]} for key, targets in sorted(route_map.items())],
        "receipts": recent_receipts(),
        "circuit_breakers": breaker_snapshot(),
        "synthetic_check": bench.read_document(ROOT / "state/benchmark-fallback-check.json") or None,
    }
def _proxy_via_chatgpt_oauth_pool(
    handler,
    body: dict,
    wire_model: str,
    session_key: str,
    *,
    allow_fallback: bool = False,
    fallback_header: bool = False,
) -> tuple[bool, int, bytes]:
    """Direct concurrent route to ChatGPT Official OAuth Pool for dual-window GPT+Gemini usage.

    Avoids dead port 15722 and avoids conflicting with another window's active Gemini/fandai route.
    Records full request telemetry & USD cost into proxy_request_logs via proxy_request_logger.
    """
    t0 = time.monotonic()
    clean_model = wire_model.split("/", 1)[1] if wire_model.startswith("ccs-gpt/") else wire_model
    use_native = native_account(handler.headers)
    pool_acct = None
    auth_header = handler.headers.get("Authorization") or ""
    acct_header = handler.headers.get("ChatGPT-Account-Id") or ""
    if not use_native:
        pool_acct = chatgpt_oauth_pool.select_account(session_key=session_key)
        if not pool_acct or not pool_acct.get("access_token"):
            return False, 503, b'{"error":{"message":"ChatGPT OAuth pool has no healthy account"}}'
        auth_header = f"Bearer {pool_acct['access_token']}"
        acct_header = str(pool_acct.get("account_id") or "")

    fwd_body = dict(body)
    fwd_body["model"] = clean_model
    fwd_body["store"] = False
    fwd_body.setdefault("stream", True)
    raw = json.dumps(fwd_body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    parsed = urlsplit(chatgpt_oauth_pool.CHATGPT_CODEX_BASE)
    target_path = parsed.path.rstrip("/") + "/responses"
    out_headers = {
        "Content-Type": "application/json",
        "Accept": handler.headers.get("Accept") or "text/event-stream",
        "Accept-Encoding": "identity",
        "Authorization": auth_header,
        "originator": handler.headers.get("originator") or "codex_cli_rs",
        "User-Agent": handler.headers.get("User-Agent") or "codex_cli_rs/0.117.0",
    }
    if acct_header:
        out_headers["ChatGPT-Account-Id"] = acct_header
    for hk in ("openai-beta", "version", "session-id", "session_id", "x-codex-turn-state", "x-codex-turn-metadata", "x-codex-beta-features"):
        v = handler.headers.get(hk)
        if v:
            out_headers[hk] = v

    last_status = 502
    last_err_raw = b""
    max_attempts = 1 if DIRECT_ROUTE_ONLY else 2
    for attempt in range(max_attempts):
        committed = False
        conn = None
        phase = "connect"
        try:
            conn = _connect_external_https(parsed.hostname or "chatgpt.com", parsed.port or 443, timeout=90.0)
            if conn.sock:
                try:
                    conn.sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                    conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                except OSError:
                    pass
            phase = "send"
            conn.request("POST", target_path, body=raw, headers=out_headers)
            phase = "read_headers"
            resp = conn.getresponse()
            if resp.status == 401 and pool_acct and attempt + 1 < max_attempts:
                try:
                    resp.read(4096)
                except Exception:
                    pass
                refreshed = chatgpt_oauth_pool.ensure_valid_token(str(pool_acct["account_id"]), force=True)
                if refreshed and refreshed.get("access_token"):
                    pool_acct = refreshed
                    out_headers["Authorization"] = f"Bearer {pool_acct['access_token']}"
                    continue
            if resp.status == 429 and pool_acct and attempt + 1 < max_attempts:
                try:
                    resp.read(4096)
                except Exception:
                    pass
                chatgpt_oauth_pool.record_outcome(str(pool_acct["account_id"]), ok=False, status_code=429, error="rate_limited")
                alt = chatgpt_oauth_pool.select_account(session_key="")
                if alt and alt.get("account_id") != pool_acct.get("account_id") and alt.get("access_token"):
                    pool_acct = alt
                    out_headers["Authorization"] = f"Bearer {pool_acct['access_token']}"
                    if pool_acct.get("account_id"):
                        out_headers["ChatGPT-Account-Id"] = str(pool_acct["account_id"])
                    continue
            if allow_fallback and resp.status in (401, 403, 429, 500, 502, 503, 504):
                last_status = resp.status
                try:
                    last_err_raw = resp.read(16384)
                except Exception:
                    last_err_raw = b""
                if pool_acct:
                    chatgpt_oauth_pool.record_outcome(
                        str(pool_acct["account_id"]),
                        ok=False,
                        status_code=resp.status,
                        error=last_err_raw.decode("utf-8", errors="ignore")[:160],
                    )
                return False, last_status, last_err_raw

            committed = True
            phase = "client_write"
            handler.send_response(resp.status)
            for k, v in resp.getheaders():
                if k.lower() not in {"connection", "proxy-connection", "transfer-encoding", "keep-alive", "set-cookie", "location"}:
                    handler.send_header(k, v)
            handler.send_header("Connection", "close")
            handler.send_header("X-Fleet-Gateway-Provider", "gpt-official-pool")
            if fallback_header:
                handler.send_header("X-Fleet-Failover", "1")
            handler.end_headers()
            handler.close_connection = True

            ext = proxy_request_logger.StreamUsageExtractor()
            first_ms = None
            err_preview = b""
            while True:
                phase = "read_body"
                chunk = resp.read1(65536)
                if not chunk:
                    break
                if first_ms is None:
                    first_ms = int((time.monotonic() - t0) * 1000)
                ext.feed(chunk)
                if resp.status >= 400 and len(err_preview) < 512:
                    err_preview += chunk[: 512 - len(err_preview)]
                phase = "client_write"
                handler.wfile.write(chunk)
                handler.wfile.flush()
            ext.finish()
            latency_ms = int((time.monotonic() - t0) * 1000)
            if pool_acct:
                chatgpt_oauth_pool.record_outcome(
                    str(pool_acct["account_id"]),
                    ok=resp.status < 400,
                    status_code=resp.status,
                    error=err_preview.decode("utf-8", errors="ignore")[:160] if resp.status >= 400 else "",
                )
            proxy_request_logger.log_request(
                provider_id="gpt-official" if wire_model.startswith("ccs-gpt/") else "codex-official",
                app_type="codex",
                model=ext.response_model or clean_model,
                request_model=wire_model,
                input_tokens=ext.input_tokens,
                output_tokens=ext.output_tokens,
                cache_read_tokens=ext.cache_read_tokens,
                cache_creation_tokens=ext.cache_creation_tokens,
                latency_ms=latency_ms,
                first_token_ms=first_ms,
                status_code=resp.status,
                error_message=err_preview.decode("utf-8", errors="ignore")[:220] if resp.status >= 400 else "",
                session_id=session_key[:80] if session_key else "",
                provider_type="chatgpt_oauth_pool",
                is_streaming=bool(body.get("stream", True)),
                input_token_semantics=ext.input_token_semantics,
                data_source="proxy",
            )
            return True, resp.status, b""
        except (OSError, http.client.HTTPException) as exc:
            last_status = 499 if phase == "client_write" else 504 if isinstance(exc, TimeoutError) else 502
            code = "client_disconnected" if phase == "client_write" else (
                "transport_connection_failed" if phase == "connect" else
                "stream_interrupted" if phase == "read_body" else "delivery_unknown"
            )
            summary = f"{code}:{phase}:{type(exc).__name__}"
            proxy_status = _proxy_connect_status(exc) if phase == "connect" else None
            if proxy_status is not None:
                summary += f":proxy_connect_http_{proxy_status}"
            proxy_request_logger.log_request(
                provider_id="gpt-official" if wire_model.startswith("ccs-gpt/") else "codex-official",
                app_type="codex",
                model=clean_model,
                request_model=wire_model,
                latency_ms=int((time.monotonic() - t0) * 1000),
                status_code=last_status,
                error_message=summary,
                session_id=session_key[:80] if session_key else "",
                provider_type="chatgpt_oauth_pool",
                is_streaming=bool(body.get("stream", True)),
                data_source="proxy",
            )
            if committed:
                handler.close_connection = True
                return False, last_status, b""
            last_err_raw = json.dumps({"error": {"message": f"ChatGPT account route: {summary}", "code": code}}).encode()
            if attempt + 1 < max_attempts:
                continue
            return False, last_status, last_err_raw
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return False, last_status, last_err_raw
