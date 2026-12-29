"""Exercise the existing Book cockpit's read routes. Never dispatches an action."""
import ast
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
import sys
from urllib.parse import quote

PROJECT = Path(__file__).resolve().parents[1]
EXAMPLES = {
    "/api/project/": quote(PROJECT.name),
    "/api/node-monitor": "?id=m-gemini",
    "/api/quant/quotes": "?symbols=000001.SZ",
    "/api/magpie/logs": "?limit=1",
    "/api/magpie/analytics": "?period=today&limit=1",
    "/api/interflow": "?limit=1",
    "/api/v2/devices/": "book",
}


def read_routes():
    module = ast.parse((PROJECT / "backend/server.py").read_text(encoding="utf-8"))
    handler = next(n for n in ast.walk(module) if isinstance(n, ast.FunctionDef) and n.name == "_dispatch_get")
    return sorted({n.value for n in ast.walk(handler) if isinstance(n, ast.Constant)
                   and isinstance(n.value, str) and n.value.startswith("/api/") and "?" not in n.value})


def check(path):
    conn = http.client.HTTPConnection("127.0.0.1", 20002, timeout=60)
    try:
        operation = None
        if path == "/api/v2/operations/":
            conn.request("GET", "/api/v2/operations")
            recent = conn.getresponse()
            listing = json.load(recent)
            if recent.status != 200 or listing.get("ok") is not True or not isinstance(listing.get("operations"), list):
                return path, "invalid operation listing"
            # Check missing-record denial and then an actual read-only detail, without invoking an operation.
            conn.request("GET", path)
            missing = conn.getresponse()
            if missing.status != 404 or json.load(missing).get("reason") != "operation_not_found":
                return path, "missing operation not rejected"
            if not listing["operations"]:
                return path, "no operation available for detail check"
            operation = listing["operations"][0].get("op_id")
            if not isinstance(operation, str) or not operation:
                return path, "invalid operation id"
        conn.request("GET", path + (quote(operation, safe="") if operation else EXAMPLES.get(path, "")))
        response = conn.getresponse()
        if response.status != 200:
            return path, "HTTP " + str(response.status)
        if path in ("/api/stream", "/api/v2/stream"):
            for _ in range(4):
                line = response.readline(256)
                if not line:
                    break
                if line.startswith((b"event: ", b"id: ", b":")):
                    return path, None
            return path, "missing SSE event"
        payload = json.load(response)
        if not isinstance(payload, dict) or not payload:
            return path, "missing JSON object"
        if operation and (payload.get("ok") is not True or (payload.get("operation") or {}).get("op_id") != operation):
            return path, "operation receipt mismatch"
        if path == "/api/logs":
            denied = payload.get("ok") is False and payload.get("reason") == "path_outside_allowed_log_dirs"
            return path, None if denied else "empty path did not return expected denial"
        return path, "backend returned failure" if payload.get("ok") is False else None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return path, type(exc).__name__
    finally:
        conn.close()


if __name__ == "__main__":
    paths = read_routes()
    with ThreadPoolExecutor(max_workers=3) as pool:
        failures = [(path, error) for path, error in pool.map(check, paths) if error]
    print(f"GET routes {len(paths) - len(failures)}/{len(paths)}")
    for path, error in failures:
        print(path, error)
    sys.exit(int(not paths or bool(failures)))
