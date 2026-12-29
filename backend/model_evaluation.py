"""Versioned synthetic text evaluation shared by the runner, cockpit and health check."""
from __future__ import annotations

import hashlib
import datetime as dt
import json
import pathlib
import re

import model_benchmarks as bench

ROOT = pathlib.Path(__file__).resolve().parents[1]
SUITE = ROOT / "config/text-evaluation-v1.json"
REPORT = ROOT / "state/text-evaluation.json"
SECTIONS = ROOT / "state/text-evaluation-sections.json"


def suite_info():
    spec = json.loads(SUITE.read_text())
    digest = hashlib.sha256(SUITE.read_bytes()).hexdigest()
    dimensions = [{"id": d["id"], "label": d["label"], "short": d["short"], "count": len(d["items"])}
                  for d in spec["dimensions"]]
    return spec, {"version": spec["version"], "digest": digest, "dimensions": dimensions,
                  "questions": sum(d["count"] for d in dimensions)}


def question_text(spec):
    parts = [spec["instructions"]]
    for d in spec["dimensions"]:
        parts.append(d["label"])
        if d.get("material"):
            parts.append(d["material"])
        parts.extend(f"{key}. {question}" for key, question, _ in d["items"])
    return "\n".join(parts)


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate answer key")
    return obj


def grade(spec, answer_text):
    text = answer_text.strip()
    thought = re.fullmatch(r"<think>.*?</think>\s*(.+)", text, re.S)
    if thought:
        text = thought[1].strip()
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.I | re.S)
    text = fence[1] if fence else text
    keys = {key for d in spec["dimensions"] for key, _, _ in d["items"]}
    single_value = len(keys) == 1 and spec["dimensions"][0]["id"] != "instruction"
    try:
        obj = json.loads(text, object_pairs_hook=_unique_object)
    except (ValueError, TypeError):
        if not single_value or not re.fullmatch(r"[\w/|,+.\-]{1,100}", text):
            return {"status": "invalid_answer"}
        obj = text
    if single_value and type(obj) in (str, int):
        obj = {next(iter(keys)): obj}
    if not isinstance(obj, dict) or not keys.intersection(obj):
        return {"status": "invalid_answer"}
    marks = {}
    scores = {}
    total = 0
    for d in spec["dimensions"]:
        hits = []
        for key, _, expected in d["items"]:
            answer = obj.get(key)
            hit = None if answer is None else type(answer) in (str, int) and str(answer) == expected
            marks[key] = hit
            hits.append(hit)
        correct = hits.count(True)
        total += correct
        scores[d["id"]] = {"correct": correct, "answered": len(hits) - hits.count(None), "count": len(hits),
                            "score": None if None in hits else round(correct * 100 / len(hits), 1)}
    complete = all(mark is not None for mark in marks.values())
    return {"status": "scored" if complete else "partial", "marks": marks, "scores": scores,
            "overall": round(100 * total / len(marks), 1) if complete else None}


def configured(models):
    return {m["id"]: next((a for a in m["aliases"] if a.lower() == m["id"]), m["id"])
            for m in models if "configured" in m["scopes"]}


def retry_after(row):
    history = row.get("attempts") or []
    if not history or row.get("status") not in {"quota", "rate_limit"}:
        return None
    last = history[-1]
    seconds = last.get("retry_after_seconds")
    if type(seconds) is not int or seconds <= 0:
        return None
    return dt.datetime.fromisoformat(last["at"]) + dt.timedelta(seconds=seconds)


def with_sections(row, batches, spec):
    if not batches or row.get("status") == "scored":
        return row
    sections = [(dim, batches[dim["id"]]) for dim in spec["dimensions"] if batches.get(dim["id"])]
    if not sections:
        return row
    fields = ("model", "wire_model", "provider", "effort")
    anchor = row if row.get("provider") else max((s for _, s in sections), key=lambda s: s["at"])
    sections = [(dim, s) for dim, s in sections if all(s.get(k) == anchor.get(k) for k in fields)]
    if not sections:
        return row
    runs = [s for _, s in sections]
    attempts = sorted([*row.get("attempts", []), *(a for r in runs for a in r.get("attempts", []))],
                      key=lambda a: a["at"])
    last = max([row, *runs], key=lambda r: r.get("at", ""))
    source = {k: anchor[k] for k in fields if k in anchor}
    result = {**source, **row, "at": last["at"], "attempts": attempts, "delivery": "sections",
              "status": last["status"], "sections_done": len(runs)}
    for field in ("scores", "overall", "marks", "identity_verified", "returned_model"):
        result.pop(field, None)
    keys = [key for dim in spec["dimensions"] for key, _, _ in dim["items"]]
    samples = [(row, keys)] + [(s, [key for key, _, _ in dim["items"]]) for dim, s in sections]
    marked, observed = {}, {}
    returned = None
    for sample, sample_keys in sorted(samples, key=lambda entry: entry[0].get("at", "")):
        if sample.get("identity_verified") is not True:
            continue
        answers = sample.get("marks") or {}
        for key in sample_keys:
            if type(answers.get(key)) is bool:
                marked[key] = answers[key]
                observed[key] = sample.get("score_at", sample.get("at"))
                returned = sample.get("returned_model")
    if not marked:
        if result["status"] in ("scored", "partial"):
            result["status"] = "invalid_answer"
        return result
    scores = {}
    marks = {}
    for dim in spec["dimensions"]:
        hits = {key: marked.get(key) for key, _, _ in dim["items"]}
        marks.update(hits)
        n, correct = len(hits), sum(v is True for v in hits.values())
        count = sum(v is not None for v in hits.values())
        scores[dim["id"]] = {"count": n, "answered": count, "correct": correct,
                              "score": round(100 * correct / n, 1) if count == n else None}
    full = None not in marks.values()
    try:
        score_at = min(dt.datetime.fromisoformat(at) for at in observed.values()).isoformat()
    except (TypeError, ValueError):
        score_at = None
    return {**result, "status": "scored" if full else "partial", "scores": scores, "marks": marks,
            "returned_model": returned, "identity_verified": True, "score_at": score_at,
            "overall": round(100 * sum(marks.values()) / len(marks), 1) if full else None}


def snapshot(models, path=REPORT, sections_path=SECTIONS):
    spec, info = suite_info()
    saved = bench.read_document(path)
    rows = saved.get("results", {}) if saved.get("suite_digest") == info["digest"] else {}
    batches = bench.read_document(sections_path)
    by_model = batches.get("results", {}) if batches.get("suite_digest") == info["digest"] else {}
    roster = configured(models)
    results = []
    for model, label in roster.items():
        base = rows.get(model) or {}
        if base.get("model", model) != model:
            base = {}
        sections = {key: s for key, s in (by_model.get(model) or {}).items()
                    if isinstance(s, dict) and s.get("model", model) == model}
        row = with_sections({"model": model, **base}, sections, spec)
        permitted = retry_after(row)
        results.append({"model": model, "label": row.get("wire_model") or label, "status": "pending", **row,
                        "retry_at": permitted.isoformat(timespec="minutes") if permitted else None})
    tiers = {m["id"]: m.get("tiers", {}).get("coding") for m in models}
    eligible = [r for r in results if fresh_score(r)]
    for row in results:
        tier = tiers.get(row["model"])
        row["coding_tier"] = tier
        candidates = []
        if tier and row in eligible:
            candidates = [r for r in eligible if tiers.get(r["model"]) == tier and r["effort"] == row["effort"]
                          and r["provider"] not in (row["provider"], "codex-official")
                          and r["scores"]["code"]["score"] >= row["scores"]["code"]["score"]]
        # The named GPT shim may substitute a peer. The verified subscription path is primary-only.
        ranked = sorted(candidates, key=lambda t: (-t["scores"]["code"]["score"], -t["overall"], t["model"]))
        peers = {}
        for r in ranked:
            peers.setdefault(r["provider"], {"model": r["model"], "label": r["label"], "score": r["scores"]["code"]["score"],
                                              "provider": r["provider"]})
        row["coding_peers"] = list(peers.values())[:2]
    latest = max((a["at"] for r in results for a in r.get("attempts", [])), default=None)
    questions = [{"label": d["label"], "material": d.get("material", ""), "items": d["items"]} for d in spec["dimensions"]]
    return {**info, "question_catalog": questions, "at": max(filter(None, [latest, saved.get("updated_at") if rows else None,
                                            batches.get("updated_at") if by_model else None]), default=None), "results": results,
            "attempted": sum(bool(row.get("attempts")) for row in results),
            "scored": sum(row["status"] == "scored" for row in results), "total": len(roster)}


def fresh_score(row):
    if row["status"] != "scored" or not row.get("identity_verified") or not row.get("scores", {}).get("code"):
        return False
    try:
        age = dt.datetime.now(bench.SHANGHAI) - dt.datetime.fromisoformat(row.get("score_at", row["at"]))
        return dt.timedelta(0) <= age <= dt.timedelta(days=7)
    except (TypeError, ValueError, KeyError):
        return False


def coding_cohorts(report):
    groups = {}
    for row in report["results"]:
        if fresh_score(row):
            groups.setdefault(row["effort"], []).append({"model": row["model"], "score": row["scores"]["code"]["score"]})
    return [{"domain": "coding", "benchmark": "中控台代码理解", "benchmark_version": report["version"], "source": "local:" + report["digest"],
             "harness": "fleet-text-evaluation", "effort": effort, "rows": rows, "rankable": len(rows) > 1}
            for effort, rows in groups.items()]
