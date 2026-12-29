"""One validated publication for the cockpit. The routing policy keeps its own pinned reference."""
from __future__ import annotations

import datetime as dt
import hashlib
import importlib
import json
import math
import os
import pathlib
import tempfile

agent_clash = importlib.import_module(f"{__package__}.agent_clash" if __package__ else "agent_clash")
NAME = "benchmark-current.json"


def revision(obj: dict) -> str:
    content = {k: v for k, v in obj.items() if k != "revision"}
    raw = json.dumps(content, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def validate(data: dict) -> None:
    public, work, agents = data["public"], data["work"], data["agents"]
    if data["schema_version"] != 1 or revision(data) != data["revision"]:
        raise ValueError("Benchmark bundle checksum mismatch")
    if revision(public) != public["revision"] or work["finance_profile_revision"] != public["revision"]:
        raise ValueError("Public and finance editions differ")
    day = dt.date.fromisoformat(public["observed_at"])
    if (agents["observed_at"] != day.isoformat() or work["observed_at"] != day.isoformat()
            or day > dt.date.today() + dt.timedelta(days=1)):
        raise ValueError("Collection dates differ")
    metrics = {m["id"]: m for m in public["metrics"]}
    profiles = {p["id"]: p for p in public["profiles"]}
    releases = {p["release"] for p in profiles.values() if p["listed"]}
    releases.update(p["release"] for p in public["pending"])
    if (len(profiles) != len(public["profiles"]) or len(metrics) != len(public["metrics"])
            or len(releases) != public["release_count"] or len(releases) < 180
            or not public["index_version"] or not public["source_sha256"]):
        raise ValueError("Incomplete leaderboard")
    for p in profiles.values():
        if not p["scores"] or not p["effort"] or not p["label"]:
            raise ValueError("Incomplete setting")
        for key, value in p["scores"].items():
            unit = metrics[key]["unit"]
            if (type(value) not in (float, int) or not math.isfinite(value)
                    or unit not in ("points", "Elo", "%") or (unit == "%" and not 0 <= value <= 100)):
                raise ValueError("Invalid score unit or scale")
    evidence = work["evidence"]
    if any(not evidence.get(key) for key in ("aa-finance-index", "pptarena-full", "starzero-video")):
        raise ValueError("Work evidence unavailable")
    if any(row["cases"] != 100 for row in evidence["pptarena-full"]):
        raise ValueError("Mismatched slide benchmark split")
    finances = {s["id"]: s for s in evidence["aa-finance-index"]}
    if not work["finance_detail_audit"]:
        raise ValueError("No configured model checks")
    for model, audit in work["finance_detail_audit"].items():
        for setting in audit["settings"]:
            uid = setting["id"]
            if setting["status"] == "not_scored" and any(p["id"] == uid for p in public["pending"]):
                continue
            p = profiles.get(uid)
            if not p or (p["model"], p["release"], p["effort"], p["setting_slug"]) != (
                    model, audit["release"], setting["effort"], setting["slug"]):
                raise ValueError("Stale or swapped model setting")
            if setting["status"] == "published":
                item = finances.get(uid)
                if not item or (item["release"], item["effort"], item["setting_slug"], item["label"]) != (
                        p["release"], p["effort"], p["setting_slug"], p["label"]):
                    raise ValueError("Finance evidence differs from the leaderboard")
    agent_clash.validate(agents)


def assemble(public: dict, work: dict, agents: dict) -> dict:
    data = {"schema_version": 1, "public": public, "work": work, "agents": agents}
    data["revision"] = revision(data)
    validate(data)
    return data


def read(folder: pathlib.Path) -> dict:
    try:
        data = json.loads((folder / NAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    validate(data)
    return data


def publish(folder: pathlib.Path, data: dict) -> None:
    validate(data)
    target = folder / NAME
    if target.is_symlink():
        raise ValueError("Unexpected benchmark link")
    current = read(folder)
    if current:
        for key in ("observed_at", "edition", "terminal_date", "swe_date"):
            if current["agents"][key] > data["agents"][key]:
                raise ValueError("Stale upstream edition")
        for key in ("public", "work"):
            if current[key]["observed_at"] > data[key]["observed_at"]:
                raise ValueError("Stale results")
        if current["revision"] == data["revision"]:
            return
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, dir=folder, prefix=".benchmark-") as f:
        stage = pathlib.Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
            validate(json.loads(stage.read_text(encoding="utf-8")))
            os.replace(stage, target)
        finally:
            stage.unlink(missing_ok=True)
