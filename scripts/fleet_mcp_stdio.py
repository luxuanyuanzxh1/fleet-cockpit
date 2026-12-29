#!/usr/bin/env python3
"""Thin stdio-to-HTTP MCP bridge for Fleet Cockpit Dispatch Gateway.

Allows any stdio MCP client (Claude Code, Cursor, WorkBuddy, Codex, etc.) to
connect to the single unified Fleet Cockpit endpoint:
`http://127.0.0.1:20002/mcp/<client_id>`.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--client", default="codex")
    ap.add_argument("--url", default="")
    args = ap.parse_args()
    url = args.url or f"http://127.0.0.1:20002/mcp/{args.client}"

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except Exception:
            continue
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode("utf-8", errors="replace").strip()
            if body and payload.get("id") is not None:
                sys.stdout.write(body + "\n")
                sys.stdout.flush()
        except Exception as exc:
            if payload.get("id") is not None:
                err = {
                    "jsonrpc": "2.0",
                    "id": payload.get("id"),
                    "error": {"code": -32000, "message": f"fleet_mcp_stdio bridge error: {exc}"},
                }
                sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
                sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
