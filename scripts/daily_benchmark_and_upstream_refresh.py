#!/usr/bin/env python3
"""Daily scheduled runner: refreshes public & work benchmarks, runs saturation audit,
10-lab release matching, and CC Switch / Magpie upstream GitHub check."""

from __future__ import annotations

import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import benchmark_auto_updater
import upstream_repo_watcher


def main() -> int:
    bench = benchmark_auto_updater.run_full_benchmark_refresh()
    upstream = upstream_repo_watcher.check_upstream_updates(write_obsidian=True)
    ok = bool(bench.get("ok")) and bool(upstream.get("ok"))
    print(
        json.dumps(
            {
                "ok": ok,
                "benchmarks_ok": bool(bench.get("ok")),
                "upstream_ok": bool(upstream.get("ok")),
                "edition": bench.get("revision"),
                "refreshed_at": bench.get("refreshed_at"),
                "saturated_count": len(((bench.get("saturation") or {}).get("saturated") or [])),
                "upstream_new_updates": upstream.get("new_updates_count", 0),
            },
            ensure_ascii=False,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
