"""AgentClash's published exports. No vendor code runs in the cockpit."""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

SITE = "https://aiagentclash.com"
FACETS = ("code", "office", "research", "automation", "business", "quota")
FILES = ("harness.csv", "checks.csv", "swe.json", "terminal.json")


def rank(products, weight):
    if type(weight) is not int or not 0 <= weight <= 100:
        raise ValueError("Invalid allowance weight")
    values = [(100 - weight) * row["capabilities"] + weight * 5 * row["allowance"] for row in products]
    peak = max(values)
    if peak <= 0:
        raise ValueError("No rated products")
    scores = [math.floor(1000 * n / peak + .5) / 10 for n in values]
    return [(s, 1 + sum(t > s for t in scores)) for s in scores]


def _csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _products(folder):
    rows, checks = _csv(folder / "harness.csv"), _csv(folder / "checks.csv")
    names = {r["agent"] for r in rows}
    if (len({r["edition"] for r in rows}) != 1 or len({r["allowance_weight_pct"] for r in rows}) != 1
            or names != {c["agent"] for c in checks} or len(names) != len(rows)):
        raise ValueError("Inconsistent AgentClash edition")
    items = []
    for row in rows:
        subset = [c for c in checks if c["agent"] == row["agent"]]
        if (Counter(c["group"] for c in subset) != dict.fromkeys(FACETS, 5)
                or len({(c["group"], c["check"]) for c in subset}) != 30
                or any(c["verified"] not in {"0", "1"} for c in subset)):
            raise ValueError("Incomplete product evidence")
        items.append({"name": row["agent"], "rank": int(row["rank"]), "score": float(row["score"]),
                      "capabilities": int(row["harness_of_25"]), "allowance": int(row["allowance_of_5"]),
                      "profile": row["profile"], "facets": [
                          sum(int(c["verified"]) for c in subset if c["group"] == group) for group in FACETS]})
    return rows[0]["edition"], int(rows[0]["allowance_weight_pct"]), items


def build(folder: Path, observed: str) -> dict:
    date, weight, products = _products(folder)
    swe = json.loads((folder / "swe.json").read_text())
    terminal = json.loads((folder / "terminal.json").read_text())
    if swe["source"] != "https://www.swebench.com/" or terminal["source"] != "https://www.tbench.ai/?version=4.1":
        raise ValueError("Unrecognized AgentClash benchmark source or version")
    suites = {}
    for key in ("verified", "multilingual"):
        suite = swe["suites"][key]
        runs = []
        for entry in suite["runs"]:
            values = entry["values"]
            if not all(type(v[0]) is int and v[0] in (0, 1) for v in values):
                raise ValueError("Unsupported SWE outcome")
            runs.append({"id": entry["id"], "name": entry["name"], "date": entry["date"],
                         "version": entry["version"], "checked": entry["checked"], "score": entry["reported"],
                         "results": "".join(str(v[0]) for v in values)})
        suites[key] = {"cases": [x["id"] for x in suite["cases"]], "runs": runs}
    selected = ("id", "rank", "agent", "model", "effort", "date", "accuracy", "ci",
                "successes", "tokens", "cost", "seconds", "isRouter")
    data = {"observed_at": observed, "edition": date, "default_weight": weight, "products": products,
            "swe_date": swe["retrieved"], "suites": suites, "omitted_count": len(swe.get("omitted", [])),
            "terminal_date": terminal["retrieved"], "terminal_trials": terminal["trials"],
            "terminal": [{key: r.get(key) for key in selected} for r in terminal["runs"]],
            "sources": {"products": SITE + "/harness", "terminal": SITE + "/bench", "swe": SITE + "/cases",
                        "terminal_origin": terminal["source"], "swe_origin": swe["source"]},
            "source_sha256": {k: hashlib.sha256((folder / k).read_bytes()).hexdigest() for k in FILES}}
    validate(data)
    return data


def validate(data):
    observed = dt.date.fromisoformat(data["observed_at"])
    if any(dt.date.fromisoformat(data[k]) > observed for k in ("edition", "swe_date", "terminal_date")):
        raise ValueError("AgentClash dates unavailable")
    products = data["products"]
    if len(products) < 11 or len({p["name"] for p in products}) != len(products):
        raise ValueError("Missing product rows")
    for row, expected in zip(products, rank(products, data["default_weight"])):
        if (len(row["facets"]) != 6 or not all(0 <= n <= 5 for n in row["facets"])
                or row["allowance"] != row["facets"][5] or sum(row["facets"][:5]) != row["capabilities"]
                or (row["score"], row["rank"]) != expected or not row["profile"].startswith(SITE + "/harness")):
            raise ValueError("AgentClash score disagrees with checks")
    for name, count in (("verified", 500), ("multilingual", 300)):
        suite = data["suites"][name]
        rows = suite["runs"]
        if (len(suite["cases"]) != count or len(set(suite["cases"])) != count
                or len(rows) < 2 or len({r["id"] for r in rows}) != len(rows)):
            raise ValueError("SWE sample incomplete")
        for run in rows:
            outcomes = run["results"]
            if (len(outcomes) != count or set(outcomes) - {"0", "1"}
                    or abs(outcomes.count("1") * 100 / count - run["score"]) > .050001):
                raise ValueError("SWE reported score mismatch")
    total = data["terminal_trials"]
    runs = data["terminal"]
    if total != 330 or not runs or len({r["id"] for r in runs}) != len(runs):
        raise ValueError("Terminal-Bench 4.1 sample incomplete")
    for run in runs:
        if not 0 <= run["successes"] <= total or abs(run["accuracy"] - 100 * run["successes"] / total) > .005001:
            raise ValueError("Terminal-Bench 4.1 score mismatch")
