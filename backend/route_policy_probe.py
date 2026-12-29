import http.client
import json
import pathlib
import re
import sqlite3
import ssl
from contextlib import closing
from urllib.request import getproxies

from codex_catalog_policy import ensure_gemini_catalog_policy


def check_single_route_policy(role, home=pathlib.Path.home()):
    issues = []
    try:
        corrected_models = ensure_gemini_catalog_policy(home)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        corrected_models = 0
        issues.append("codex_gemini_catalog_policy")
    db = home / ".cc-switch/cc-switch.db"
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1)) as con:
            rows = con.execute("SELECT auto_failover_enabled,max_retries FROM proxy_config").fetchall()
            row = con.execute("SELECT value FROM settings WHERE key='rectifier_config'").fetchone()
        if not rows or any(failover or retries for failover, retries in rows):
            issues.append("cc_switch_attempt_policy")
        if row is None or json.loads(row[0]).get("enabled") is not False:
            issues.append("cc_switch_rectifier")
    except (sqlite3.Error, OSError, ValueError, AttributeError):
        issues.append("cc_switch_readback")

    hermes = home / ".hermes"
    for config in [hermes / "config.yaml", *sorted(hermes.glob("profiles/*/config.yaml"))]:
        if not config.is_file():
            continue
        try:
            text = config.read_text()
            fallbacks = re.findall(r"(?m)^fallback_providers:[ \t]*(.*)$", text)
            if any(value.strip() != "[]" for value in fallbacks) or re.search(r"(?m)^fallback_model:", text):
                issues.append("hermes_fallback")
            if not (re.search(r"(?m)^  api_max_retries:[ \t]*1[ \t]*$", text)
                    and re.search(r"(?m)^  auto_recovery_cycles:[ \t]*0[ \t]*$", text)):
                issues.append("hermes_attempt_policy")
        except (OSError, UnicodeError):
            issues.append("hermes_readback")

    ports = (21002, 21003) if role == "book" else (21002,)
    for port in ports:
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=2)) as conn:
            try:
                conn.request("GET", "/health")
                response = conn.getresponse()
                if response.status != 200 or json.load(response).get("single_attempt") is not True:
                    issues.append(f"gateway_{port}_attempt_policy")
            except (OSError, ValueError, AttributeError, http.client.HTTPException):
                issues.append(f"gateway_{port}_readback")

    oauth_tunnel = None
    if role == "book" and getproxies().get("https", "").rstrip("/") == "http://127.0.0.1:1082":
        try:
            context = ssl.create_default_context(cafile="/etc/ssl/cert.pem")
            with closing(http.client.HTTPSConnection("127.0.0.1", 1082, timeout=8, context=context)) as conn:
                conn.set_tunnel("chatgpt.com", 443)
                conn.connect()
            oauth_tunnel = "ok"
        except (OSError, http.client.HTTPException) as exc:
            match = re.match(r"Tunnel connection failed: (\d{3})\b", str(exc))
            oauth_tunnel = "connect_http_" + match[1] if match else type(exc).__name__
            issues.append("codex_oauth_proxy_connection")
    return {"ok": not issues, "issues": sorted(set(issues)), "codex_catalog_corrected_models": corrected_models,
            "codex_oauth_proxy_tunnel": oauth_tunnel}
