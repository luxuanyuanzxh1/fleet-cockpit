"""Check Fandai discovery. --generate explicitly sends one short Chat Completions request per model."""
import argparse
import datetime as dt
import http.client
import json
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from fandai_upload_guard import UPSTREAM_HOST
from backend_contracts import GEMINI_GUARD, record_gemini_models
from provider_models import models_at_endpoint


def check(generate=False):
    db_path = Path.home() / ".cc-switch/cc-switch.db"
    with closing(sqlite3.connect(db_path.as_uri()+"?mode=ro", uri=True, timeout=3)) as db:
        record = db.execute("SELECT settings_config FROM providers WHERE app_type='gemini' AND id='fandai'").fetchone()
    env = json.loads(record[0])["env"] if record else {}
    base = GEMINI_GUARD
    key = env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY")
    if not key or env.get("GOOGLE_GEMINI_BASE_URL", "").rstrip("/") != base:
        raise ValueError("Expected configured Gemini guard and API key")
    def request(method, path, payload=None):
        headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
        with closing(http.client.HTTPConnection("127.0.0.1", 21002, timeout=45)) as conn:
            conn.request(method, "/agy/v1"+path, json.dumps(payload).encode() if payload else None, headers)
            resp = conn.getresponse()
            return resp.status, json.load(resp)

    status, listing = request("GET", "/models")
    if status != 200 or not isinstance(listing.get("data"), list):
        raise ValueError("Model list unavailable")
    declared = models_at_endpoint(db_path, "fandai", base)
    catalog = record_gemini_models(row["id"] for row in listing["data"])
    listed = set(catalog["models"])
    report = {"provider": "fandai", "endpoint": f"https://{UPSTREAM_HOST}/agy/v1/chat/completions",
              "observed_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
              "configured": len(declared), "local_listed": len(listed), "visible_models": catalog["models"],
              "missing": sorted(set(declared)-listed)}
    if not generate:
        return report
    rows = []
    for model in declared:
        row = {"model": model, "generated": False, "transport": "configured_upload_guard"}
        try:
            status, doc = request("POST", "/chat/completions", {"model": model, "max_tokens": 24,
                                  "messages": [{"role": "user", "content": "Reply with OK."}], "stream": False})
            row["http"] = status
            first = next(iter(doc.get("choices") or []), {})
            content = (first.get("message") or {}).get("content")
            row["generated"] = (status == 200 and doc.get("model") == model
                                and isinstance(content, str) and bool(content.strip()))
            if not row["generated"]:
                err = doc.get("error") or {}
                code = err.get("code") if isinstance(err, dict) else None
                row["error"] = code if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_]{1,40}", code) else "unverified_response"
        except (OSError, http.client.HTTPException, ValueError):
            row["error"] = "transport_or_response_error"
        rows.append(row)
    report["results"] = rows
    target = ROOT / "state/gemini-api-check.json"
    target.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=target.parent, delete=False) as tmp:
        stage = Path(tmp.name)
        try:
            json.dump(report, tmp, indent=2)
            tmp.flush()
            stage.replace(target)
        finally:
            stage.unlink(missing_ok=True)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generate", action="store_true", help="Test generation and record only sanitized outcomes")
    args = parser.parse_args()
    report = check(args.generate)
    print(json.dumps(report, ensure_ascii=False))
    sys.exit(int(bool(report["missing"]) or any(not row["generated"] for row in report.get("results", []))))
