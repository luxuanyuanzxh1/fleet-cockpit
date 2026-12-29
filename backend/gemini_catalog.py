"""Fill an empty Fandai model list from exact, caller-authorized GetModel replies."""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl, quote, urlencode, urlsplit


def _json(status, value):
    return status, {"Content-Type": "application/json"}, json.dumps(value, ensure_ascii=False).encode()


def discover(target, fetch, candidate_ids):
    url = urlsplit(target)
    native = url.path == "/agy/v1beta/models"
    field = "models" if native else "data"
    query = parse_qsl(url.query, keep_blank_values=True)
    params = dict(query)
    token = params.get("pageToken") or params.get("page_token", "")
    local_page = native and token.startswith("fleet-models-")
    listing_query = [(k, v) for k, v in query if not (local_page and k in ("pageToken", "page_token"))]
    upstream_query = urlencode(listing_query)
    reply = fetch(url.path + ("?" + upstream_query if upstream_query else ""))
    if reply[0] != 200 or (token and not local_page):
        return reply
    doc = json.loads(reply[2])
    if not isinstance(doc, dict) or doc.get(field) != [] or doc.get("nextPageToken"):
        if local_page:
            return _json(400, {"error": {"message": "Model list changed; request the first page again"}})
        return reply
    # Unknown filters or partial-response field masks must keep their upstream semantics.
    if set(params) - {"key", "alt", "prettyPrint", "pageSize", "pageToken", "page_size", "page_token"}:
        return reply
    try:
        size = int(params.get("pageSize", params.get("page_size", "0"))) or 50
        offset = int(token.removeprefix("fleet-models-")) if local_page else 0
        if size < 1 or offset < 0:
            raise ValueError
    except ValueError:
        return _json(400, {"error": {"message": "Invalid model list pagination"}})
    size = min(size, 1000)
    # The caller's key, including the supported query form, stays on its original origin.
    auth_query = urlencode([(k, v) for k, v in query if k == "key"])
    ids = [m for m in candidate_ids() if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,154}", m)]
    def lookup(model):
        path = url.path + "/" + quote(model, safe="") + ("?" + auth_query if auth_query else "")
        return model, fetch(path)
    rows = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for model, detail in pool.map(lookup, ids):
            if detail[0] in (403, 404):
                continue
            if detail[0] != 200:
                return detail
            row = json.loads(detail[2])
            if not isinstance(row, dict) or (row.get("name") != "models/" + model if native else row.get("id") != model):
                return _json(502, {"error": {"message": "Upstream GetModel identifier mismatch"}})
            rows.append(row)
    if native:
        if offset > len(rows):
            return _json(400, {"error": {"message": "Invalid model list page token"}})
        doc[field] = rows[offset:offset + size]
        if offset + size < len(rows):
            doc["nextPageToken"] = f"fleet-models-{offset + size}"
    else:
        doc[field] = rows
    return _json(200, doc)
