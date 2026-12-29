#!/usr/bin/env python3
"""Refresh public evidence, validate the pair and publish a single coherent local file."""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import fcntl
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

import requests

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import agent_clash
import benchmark_edition
import mini_https
import refresh_public_benchmarks as public
import refresh_work_benchmarks as work
import work_benchmarks


def probe(proxy=None) -> bool:
    try:
        with requests.Session() as session:
            session.trust_env = False
            if proxy:
                session.proxies["https"] = proxy
            with session.get(public.LEADERBOARD, timeout=(4, 6), stream=True,
                             headers={"User-Agent": "Mozilla/5.0"}) as response:
                return response.status_code == 200 and response.url.startswith(public.AA + "/")
    except requests.RequestException:
        return False


def collect_agents(cache, observed, offline):
    if not offline:
        node = shutil.which("node") or str(pathlib.Path.home() / ".local/bin/node")
        subprocess.run([node, str(ROOT / "scripts/capture_agent_scores.cjs"), str(cache)],
                       check=True, timeout=110, capture_output=True)
        for name in ("terminal", "swe"):
            content = public.fetch(cache, f"dataset-{name}", f"{agent_clash.SITE}/datasets/{name}.json")
            (cache / (name + ".json")).write_text(content, encoding="utf-8")
    return agent_clash.build(cache, observed)


def collect(cache, destination, offline=False):
    observed = dt.datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    models = public.inventory.snapshot(include_public=False)["models"]
    configured = {row["id"] for row in models if "configured" in row["scopes"]}
    if not configured:
        raise ValueError("missing_inventory")
    print("stage=sources", flush=True)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        agent_job = pool.submit(collect_agents, cache, observed, offline)
        feeds = {key: pool.submit(public.fetch, cache, key, url) for key, url in work.SOURCES.items()}
        rankings = public.build(cache, models)
        rankings["revision"] = benchmark_edition.revision(rankings)
        print("stage=details", flush=True)
        pages = {name: job.result() for name, job in feeds.items()}
        details = work.collect_details(cache, configured, rankings, offline=offline)
        evidence = work.build(pages, observed, details, rankings)
        agents = agent_job.result()
    print("stage=validation", flush=True)
    if observed != dt.datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat():
        raise ValueError("capture_spans_two_days")
    data = benchmark_edition.assemble(rankings, evidence, agents)
    report = work_benchmarks.snapshot(models, rankings, evidence)
    if {r["model"] for r in report["rows"] if "configured" in r["scopes"] and r["is_reference"]} != configured:
        raise ValueError("missing_configured_settings")
    benchmark_edition.publish(destination, data)
    print(json.dumps({"ok": True, "settings": len(rankings["profiles"]), "metrics": len(rankings["metrics"]),
                      "scores": sum(len(x["scores"]) for x in rankings["profiles"]),
                      "products": len(agents["products"]), "revision": data["revision"]}), flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output-dir", type=pathlib.Path, default=ROOT / "config")
    args = ap.parse_args()
    dest = args.output_dir.resolve(strict=True)
    with (dest / ".benchmark-refresh.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("error=refresh_in_progress")
            return 2
        os.environ.pop("FLEET_SOURCE_PROXY", None)
        try:
            with tempfile.TemporaryDirectory(prefix="cockpit-scores-") as temp:
                if probe():
                    collect(pathlib.Path(temp), dest)
                else:
                    with mini_https.temporary_proxy() as route:
                        if not probe(route):
                            raise ConnectionError("unreachable")
                        os.environ["FLEET_SOURCE_PROXY"] = route
                        collect(pathlib.Path(temp), dest)
        except Exception as exc:
            print("error=" + type(exc).__name__, flush=True)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
