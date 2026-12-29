"""Confirmed delivery and minimal read contracts for the existing Book task monitor."""
from __future__ import annotations

import hashlib
import http.client
import json
import ssl
import uuid
from urllib.parse import urlsplit


class Rejected(RuntimeError):
    """Server declined the request or no payload was sent."""


class Unconfirmed(RuntimeError):
    """No confirmed receipt. Never replay automatically."""


def task_rows(raw):
    for _ in range(4):
        if isinstance(raw, list) and all(isinstance(row, dict) for row in raw):
            return raw
        if not isinstance(raw, dict) or raw.get("success") is False:
            break
        raw = next((raw[key] for key in ("todoCards", "tasks", "items", "result", "data") if key in raw), None)
    raise ValueError("dingtalk_missing_todo_list")


def connect(proxy):
    host = "open.feishu.cn"
    context = ssl.create_default_context()
    if proxy:
        url = urlsplit(proxy)
        if url.scheme != "http" or url.hostname not in ("localhost", "127.0.0.1", "::1") or not url.port:
            raise Rejected("unsupported_proxy")
        conn = http.client.HTTPSConnection(url.hostname, url.port, timeout=8, context=context)
        conn.set_tunnel(host, 443)
    else:
        conn = http.client.HTTPSConnection(host, timeout=8, context=context)
    try:
        conn.connect()
    except (OSError, http.client.HTTPException) as exc:
        conn.close()
        raise Rejected("feishu_connection_unavailable") from exc
    return conn


def _post(path, payload, proxy, bearer=None):
    headers = {"Content-Type": "application/json", "Connection": "close"}
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    conn = connect(proxy)
    try:
        conn.request("POST", path, json.dumps(payload, ensure_ascii=False).encode(), headers)
        response = conn.getresponse()
        if response.status != 200:
            raise Unconfirmed("feishu_http_error")
        data = json.loads(response.read(1024 * 1024))
        if not isinstance(data, dict) or type(data.get("code")) is not int:
            raise Unconfirmed("malformed_receipt")
        if data["code"] != 0:
            raise Rejected("feishu_declined")
        return data
    finally:
        conn.close()


def access(app_id, secret, proxy):
    reply = _post("/open-apis/auth/v3/tenant_access_token/internal",
                  {"app_id": app_id, "app_secret": secret}, proxy)
    value = reply.get("tenant_access_token")
    if not isinstance(value, str) or not value.strip():
        raise Rejected("missing_access")
    return value


def send_message(token, kind, recipient, body, request_id, proxy):
    if kind not in ("open_id", "chat_id") or not recipient or not token:
        raise Rejected("invalid_target")
    reply = _post("/open-apis/im/v1/messages?receive_id_type=" + kind,
                  {"receive_id": recipient, "msg_type": "text", "uuid": request_id,
                   "content": json.dumps({"text": body}, ensure_ascii=False)}, proxy, token)
    if not (reply.get("data") or {}).get("message_id"):
        raise Unconfirmed("missing_message_receipt")


def fresh_batch(rows, state):
    seen = set(state.get("seen", []))
    journal = state.get("deliveries", {})
    fresh = {}
    for item in rows:
        key = item["id"]
        if key not in seen and "pending" not in journal.get(key, {}).values():
            fresh.setdefault(key, item)
    return list(fresh.values())[:10]


def deliver(state, batch, targets, send, save):
    if not targets or not batch:
        raise Rejected("missing_batch_or_targets")
    journal = state.setdefault("deliveries", {})
    if any("pending" in journal.get(row["id"], {}).values() for row in batch):
        raise Unconfirmed("pending_delivery")
    for recipient, kind in dict.fromkeys(targets):
        recipient_key = hashlib.sha256(f"{kind}:{recipient}".encode()).hexdigest()[:24]
        left = [row for row in batch if journal.get(row["id"], {}).get(recipient_key) != "confirmed"]
        if not left:
            continue
        ids = sorted(row["id"] for row in left)
        dedup = str(uuid.uuid5(uuid.NAMESPACE_URL, "task-intake/" + recipient_key + "/" + "/".join(ids)))
        # A process exit between submission and the receipt must never cause a second send.
        for key in ids:
            journal.setdefault(key, {})[recipient_key] = "pending"
        save(state)
        try:
            send(recipient, kind, dedup, left)
        except Rejected:
            for key in ids:
                journal[key].pop(recipient_key, None)
            save(state)
            raise
        for key in ids:
            journal[key][recipient_key] = "confirmed"
        save(state)
    for row in batch:
        journal.pop(row["id"], None)
    state["seen"] = list(dict.fromkeys(state.get("seen", []) + [row["id"] for row in batch]))[-500:]
    save(state)
