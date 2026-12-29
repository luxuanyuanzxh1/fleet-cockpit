"""Refresh the three work-specific public benchmarks, online or from captured HTML."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import hashlib
import json
import math
import pathlib
import re
import tempfile
from html import unescape
from zoneinfo import ZoneInfo

from requests import HTTPError

from refresh_public_benchmarks import EFFORTS, fetch, field, inventory, page_payload, profile
from work_benchmarks import finance_number, identity

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "config/work-benchmark-evidence.json"
SOURCES = {
    "finance": "https://artificialanalysis.ai/indexes/finance-and-accounting",
    "ppa": "https://pptarena.com/",
    "star": "https://starzero.ai/video-understanding-leaderboard/",
}
PPT_SYSTEMS = {
    "antigravity-gemini-4-neon-xhigh": ("Antigravity (Gemini 4 Neon xhigh)", "Antigravity", "Gemini 4 Neon", "xhigh"),
    "claude-code-opus-5-5-max": ("Claude Code (Opus 5.5 max)", "Claude Code", "Claude Opus 5.5", "max"),
    "codex-gpt-6-2-astra-xhigh": ("Codex (GPT-6.2 Astra xhigh)", "Codex", "GPT-6.2 Astra", "xhigh"),
    "codex-gpt-5-5-xhigh": ("Codex (GPT-5.5 xhigh)", "Codex", "GPT-5.5", "xhigh"),
    "claude-code-opus-4-8": ("Claude Code (Opus 4.8)", "Claude Code", "Claude Opus 4.8", "unspecified"),
    "gemini-cli-3-5-flash": ("Gemini CLI (3.5 Flash)", "Gemini CLI", "Gemini 3.5 Flash", "unspecified"),
    "baidu-dumate": ("Baidu DuMate", "Baidu DuMate", None, "unspecified"),
    "opencode-kimi-k2-7-code": ("OpenCode (Kimi K2.7 Code)", "OpenCode", "Kimi K2.7 Code", "unspecified"),
    "opencode-deepseek-v4-pro": ("OpenCode (DeepSeek V4 Pro)", "OpenCode", "DeepSeek V4 Pro", "unspecified"),
    "opencode-glm-5-2": ("OpenCode (GLM-5.2)", "OpenCode", "GLM-5.2", "unspecified"),
    "opencode-minimax-m3": ("OpenCode (MiniMax-M3)", "OpenCode", "MiniMax-M3", "unspecified"),
}
RUN_COUNT = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
STAR_EFFORTS = {"low", "medium", "high", "xhigh", "max", "minimal", "off", "unspecified"}
# These source labels omit a revision that matters for matching the current routes.
UNVERIFIED_VERSIONS = {"DeepSeek V4 Pro", "DeepSeek V4.1 Flash", "Qwen3.8 Max", "Gemini 3 Flash"}
STAR_VERSION_ROUTES = {
    "DeepSeek V4.1 Flash": "deepseek-flash", "Qwen3.8 Max": "qwen3.8-max", "Gemini 3 Flash": "gemini-3-flash",
}
AA_MODELS = "https://artificialanalysis.ai/models/"
DETAIL_FIELD = "capabilities.financeAndAccounting"


def attr(tag):
    return {key: unescape(value) for key, value in re.findall(r'([\w-]+)="([^"]*)"', tag)}


def finance_rows(html):
    payload = page_payload(html)
    weights = re.search(r'"subScores":(?=\[)', payload)
    if not weights:
        raise ValueError("Finance index component definitions are missing")
    definition = json.JSONDecoder().raw_decode(payload, weights.end())[0]
    rows = []
    for model in field(payload, "initialModels"):
        if model["headlineValue"] != model["weightedIndex"]:
            raise ValueError("Finance headline and weighted index disagree")
        effort = (model.get("effort") or {}).get("slug") or "unspecified"
        release = model["release"]
        rows.append({
            "id": model["id"], "name": release["name"], "release": release["slug"],
            "label": model["name"], "setting": model["suffix"] or effort, "effort": effort,
            "raw": model["weightedIndex"], "subscores": model["subScores"], "released_at": model.get("releaseDate"),
            "setting_slug": model["slug"], "origin": "index_initial_models",
        })
    return rows, definition


def fetch_detail(cache, slug, offline):
    name = f"model-{slug}"
    path, status = cache / f"{name}.html", cache / f"{name}.status"
    if offline or (status.exists() and path.exists() and path.stat().st_mtime <= status.stat().st_mtime
                   and dt.date.fromtimestamp(status.stat().st_mtime) == dt.date.today()):
        return int(status.read_text()) if status.exists() else 200, path.read_text()
    try:
        return 200, fetch(cache, name, AA_MODELS + slug)
    except HTTPError as exc:
        if exc.response.status_code != 404:
            raise
        path.write_bytes(exc.response.content)
        status.write_text("404\n")
        return 404, exc.response.text


def collect_details(cache, configured, public, offline):
    releases = public["model_releases"]
    targets = {model: releases.get(model, model.replace(".", "-")) for model in sorted(configured)}
    with ThreadPoolExecutor(max_workers=6) as pool:
        pages = list(pool.map(lambda slug: fetch_detail(cache, slug, offline), targets.values()))
    return dict(zip(targets, zip(targets.values(), pages, strict=True), strict=True))


def finance_details(index_rows, pages, public):
    index = {row["id"]: row for row in index_rows}
    profiles = {profile["id"]: profile for profile in public.get("profiles", [])}
    audit = {}
    for model, (slug, (status, html)) in pages.items():
        canonical = re.search(r'<link rel="canonical" href="([^"]+)"', html)
        url = AA_MODELS + slug
        entry = {
            "source": url, "release": slug, "http_status": status,
            "sha256": hashlib.sha256(html.encode()).hexdigest(),
            "canonical": canonical[1] if canonical else None, "settings": [],
        }
        audit[model] = entry
        expected = {uid for uid, profile in profiles.items() if (profile["model"], profile["release"]) == (model, slug)}
        if status == 404 and expected:
            raise ValueError(f"Previously published AA detail page unavailable for {slug}")
        if status == 404:
            entry["status"] = "no_detail_page"
            continue
        if status != 200 or not canonical:
            raise ValueError(f"Invalid AA detail capture for {slug}")
        raw_rows = field(page_payload(html), "initialModels")
        details = [r for r in raw_rows if r["release"]["slug"] == slug]
        if canonical[1] != url or not details:
            if expected:
                raise ValueError(f"Previously published AA detail release missing for {slug}")
            entry["status"] = "no_exact_release"
            redirect_release = canonical[1].removeprefix(AA_MODELS)
            redirected = next((r for r in raw_rows if r["release"]["slug"] == redirect_release), None)
            if redirected:
                entry.update(reported_release=redirect_release, reported_name=redirected["release"]["name"],
                             released_at=redirected.get("releaseDate"))
            continue
        entry.update(status="exact_release", reported_name=details[0]["release"]["name"])
        detail_ids = {r["id"] for r in details}
        if len(detail_ids) != len(details) or len({r["slug"] for r in details}) != len(details):
            raise ValueError(f"Duplicate AA setting in {slug}")
        if expected - detail_ids:
            raise ValueError(f"Previously published AA settings missing for {slug}")
        for raw in details:
            uid = raw["id"]
            name, label = raw["release"]["name"], raw["name"]
            suffix = raw.get("suffix") or ""
            effort = (raw.get("effort") or {}).get("slug") or (suffix.lower() if suffix.lower() in EFFORTS else "unspecified")
            qualified = bool(suffix and suffix.lower() not in EFFORTS)
            prior = profiles.get(uid)
            if not prior and uid not in index and (raw.get("capabilities") or {}).get("financeAndAccounting") is None:
                pending = {p["id"]: p for p in public.get("pending", [])}.get(uid)
                if (pending and (pending["release"], pending["label"]) == (slug, label)
                        and not profile(raw, model, True)["scores"]):
                    entry["settings"].append({"id": uid, "slug": raw["slug"], "effort": effort,
                                              "released_at": raw.get("releaseDate"), "status": "not_scored"})
                    continue
            if not prior or (prior["model"], prior["release"], prior["name"], prior["label"], prior["effort"], prior["qualified"]) != (
                model, slug, name, label, effort, qualified,
            ):
                raise ValueError(f"AA detail setting differs from the published profile for {raw['slug']}")
            value = (raw.get("capabilities") or {}).get("financeAndAccounting")
            entry["settings"].append({
                "id": uid, "slug": raw["slug"], "effort": effort, "released_at": raw.get("releaseDate"),
                "status": ("published" if finance_number(value) else
                           "missing" if value is None else "zero" if type(value) in (int, float) and value == 0 else "invalid"),
            })
            headline = index.get(uid)
            if headline:
                if (headline["release"], headline["name"], headline["effort"], headline["setting_slug"]) != (
                    slug, name, effort, raw["slug"],
                ) or not finance_number(value) or not math.isclose(headline["raw"], value, rel_tol=0, abs_tol=1e-9):
                    raise ValueError(f"AA index and detail disagree for {raw['slug']}")
            if not finance_number(value):
                continue
            index[uid] = {
                **(headline or {}), "id": uid, "name": name, "release": slug,
                "label": label, "setting": suffix or effort, "effort": effort, "raw": value,
                "setting_slug": raw["slug"], "source_detail": url, "source": url, "origin": "model_detail",
                "source_field": DETAIL_FIELD, "released_at": raw.get("releaseDate"),
                "index_cross_check": headline["raw"] if headline else None,
                "index_source": SOURCES["finance"] if headline else None,
            }
    return list(index.values()), audit


def ppt_rows(html):
    if not re.search(r'id="tab-full"[^>]*>\s*Full Set<span>100 cases</span>', html, re.S):
        raise ValueError("PPTArena full split does not identify 100 cases")
    table = re.search(r'id="panel-full".*?<tbody>(.*?)</tbody>', html, re.S)
    default_judge = re.search(r"Rows are judged by\s+(.+?) unless a row says", html)
    if not table or not default_judge:
        raise ValueError("PPTArena full results or judge are missing")
    rows = []
    for tag, cells in re.findall(r'(<tr data-id="[^"]+"[^>]*>)(.*?)</tr>', table[1], re.S):
        data = attr(tag)
        row_id, label = data["data-id"], data["data-name"]
        expected, harness, name, effort = PPT_SYSTEMS[row_id]
        if expected != label:
            raise ValueError(f"PPTArena system name changed for {row_id}: {label}")
        judges = re.findall(r'<small>([^<]+) judge</small>', cells)
        if "judge</small>" in cells and len(judges) != 1:
            raise ValueError(f"Unable to read PPTArena judge for {row_id}")
        rows.append({
            "id": row_id, "name": name or label, "label": label, "setting": label,
            "effort": effort, "raw": float(data["data-score"]), "harness": harness,
            "judge": judges[0] if judges else default_judge[1].strip(),
            "version_status": "system_only" if name is None else (
                "undisclosed" if name in UNVERIFIED_VERSIONS else "as_published"
            ),
            "instruction": float(data["data-instruction"]), "visual": float(data["data-visual"]),
            "time_minutes": float(data["data-time"]) if data.get("data-time") else None,
            "cases": 100,
        })
    return rows, default_judge[1].strip()


def star_rows(html):
    date = re.search(r'Last updated\s*<time datetime="(\d{4}-\d\d-\d\d)"', html)
    board = re.search(r'aria-label="Video understanding leaderboard, (\d+) models".*?id="vul-rows"(.*?)</section>', html, re.S)
    if not date or not board:
        raise ValueError("StarZero board size or update date is missing")
    pattern = r'(<div class="row[^"]*" role="row" data-(?:open|score)=[^>]*>)(.*?)(?=<div class="row[^"]*" role="row" data-(?:open|score)=|\Z)'
    blocks = re.findall(pattern, board[2], re.S)
    if len(blocks) != int(board[1]):
        raise ValueError("StarZero parsed model count differs from the board")
    changelog = html.partition('id="changelog"')[2].partition("</section>")[0]
    added = {}
    for entry in re.split(r'<li class="log__entry"', changelog)[1:]:
        event_date = re.search(r'<time[^>]+datetime="([^"]+)"', entry)
        if event_date:
            for label in re.findall(r'>Added</span>\s*<b[^>]*>([^<]+)</b>', entry):
                added.setdefault(unescape(label), event_date[1])
    rows = []
    for tag, body in blocks:
        attrs = attr(tag)
        name = unescape(re.search(r'class="name"[^>]*>\s*([^<]+)', body)[1]).strip()
        score, ci, runs = re.search(
            r'title="([\d.]+) ±([\d.]+): 95% confidence interval across (\w+) runs?"', body
        ).groups()
        if float(score) != float(attrs["data-score"]):
            raise ValueError(f"StarZero headline score differs for {name}")
        drawer = re.search(r'aria-label="Thinking level ([^",]+), show all (\d+)"', body)
        fixed = re.search(r'class="lvpill" title="Thinking level"[^>]*>\s*([^<]+)', body)
        if drawer:
            settings = re.findall(
                r'<div class="drow(?: best)?"[^>]*>\s*<span[^>]*>([^<]+)</span>'
                r'.*?<span class="ds"[^>]*>([\d.]+)\s*<span class="pm"[^>]*>\s*±([\d.]+)',
                body, re.S,
            )
            if len(settings) != int(drawer[2]) or (drawer[1], score, ci) not in settings:
                raise ValueError(f"Incomplete StarZero effort drawer for {name}")
            headline = drawer[1]
        else:
            headline = fixed[1].strip() if fixed else "unspecified"
            settings = [(headline, score, ci)]
        for setting, raw, half_width in settings:
            effort = {"med": "medium"}.get(setting.lower(), setting.lower())
            if effort not in STAR_EFFORTS:
                raise ValueError(f"Unknown StarZero effort {setting} for {name}")
            rows.append({
                "id": f"{name}:{effort}", "name": name, "label": name, "setting": setting,
                "effort": effort, "raw": float(raw), "ci_half_width": float(half_width), "ci_level": 95,
                "runs": RUN_COUNT[runs] if setting == headline else None, "released_at": attrs["data-released"],
                "board_added_at": added.get(name),
                "version_status": "undisclosed" if name in UNVERIFIED_VERSIONS else "as_published",
            })
    return rows, date[1]


def build(pages, observed_at, detail_pages=None, public=None):
    finance, finance_weights = finance_rows(pages["finance"])
    finance, finance_audit = finance_details(finance, detail_pages or {}, public or {})
    ppt, ppt_judge = ppt_rows(pages["ppa"])
    star, star_updated = star_rows(pages["star"])
    aa_names = {identity(entry["reported_name"]): entry for entry in finance_audit.values() if entry.get("reported_name")}
    for row in star:
        candidate = finance_audit.get(STAR_VERSION_ROUTES.get(row["name"])) or aa_names.get(identity(row["name"]))
        if not candidate:
            continue
        dates = sorted({entry["released_at"] for entry in candidate["settings"] if entry["released_at"]})
        dates = dates or ([candidate["released_at"]] if candidate.get("released_at") else [])
        row.update(comparison_release=candidate.get("reported_release", candidate["release"]),
                   comparison_release_dates=dates,
                   release_date_match=(row["released_at"] in dates) if dates else None)
        if dates and not row["release_date_match"] and row["version_status"] == "as_published":
            row["version_status"] = "release_date_mismatch"
    metrics = {
        "aa-finance-index": {
            "label": "AA 金融与会计指数", "unit": "points", "source": SOURCES["finance"],
            "version": "Finance & Accounting Index（公开页未标版本号）",
            "harness": "Artificial Analysis evaluation", "judge": None,
            "index_components": finance_weights,
        },
        "pptarena-full": {
            "label": "PPTArena Full", "unit": "%", "source": SOURCES["ppa"],
            "version": "Full Set · 100 decks", "judge": ppt_judge, "reference_judge": ppt_judge,
            "method": "https://arxiv.org/abs/2512.03042",
        },
        "starzero-video": {
            "label": "StarZero 视频理解", "unit": "points", "source": SOURCES["star"],
            "version": "Video Understanding Leaderboard（公开页未标版本号）",
            "harness": "StarZero proprietary video evaluation", "judge": None, "source_updated_at": star_updated,
        },
    }
    evidence = {}
    for metric, rows in zip(metrics, (finance, ppt, star), strict=True):
        if len(rows) < 5 or len({row["id"] for row in rows}) != len(rows):
            raise ValueError(f"Empty, incomplete or duplicate evidence for {metric}")
        if any(not 0 <= row["raw"] <= 100 for row in rows):
            raise ValueError(f"Unexpected score scale for {metric}")
        evidence[metric] = sorted(rows, key=lambda row: (row["name"], row["effort"], row["id"]))
    return {
        "schema_version": 1, "observed_at": observed_at, "metrics": metrics, "evidence": evidence,
        "source_sha256": {name: hashlib.sha256(html.encode()).hexdigest() for name, html in pages.items()},
        "finance_detail_audit": finance_audit, "finance_profile_revision": (public or {}).get("revision"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=pathlib.Path, help="Replay the three HTML pages and aa-finance-details/ captures")
    parser.add_argument("--observed-at", type=dt.date.fromisoformat, help="Capture date (required with --input-dir)")
    parser.add_argument("--output", type=pathlib.Path, required=True)
    parser.add_argument("--public-profiles", type=pathlib.Path, required=True)
    args = parser.parse_args()
    if args.input_dir and not args.observed_at:
        parser.error("--input-dir requires --observed-at")
    observed = args.observed_at or dt.datetime.now(ZoneInfo("Asia/Shanghai")).date()
    if args.output.resolve() == OUT.resolve():
        parser.error("Use the paired refresh for live evidence")
    public = inventory.read_document(args.public_profiles)
    configured = {row["id"] for row in inventory.snapshot(include_public=False)["models"] if "configured" in row["scopes"]}
    if not configured or not public.get("profiles"):
        raise ValueError("Configured model inventory or public AA profiles unavailable")
    if args.input_dir:
        pages = {name: (args.input_dir / f"{name}.html").read_text() for name in SOURCES}
        details = collect_details(args.input_dir / "aa-finance-details", configured, public, offline=True)
    else:
        with tempfile.TemporaryDirectory(prefix="fleet-work-benchmarks-") as temp:
            cache = pathlib.Path(temp)
            pages = {name: fetch(cache, name, url) for name, url in SOURCES.items()}
            details = collect_details(cache, configured, public, offline=False)
    result = build(pages, observed.isoformat(), details, public)
    with tempfile.NamedTemporaryFile("w", dir=args.output.parent, prefix=".work-evidence-", delete=False) as stage:
        stage_path = pathlib.Path(stage.name)
        try:
            json.dump(result, stage, ensure_ascii=False, indent=2, allow_nan=False)
            stage.write("\n")
            stage.close()
            stage_path.chmod(0o644)
            stage_path.replace(args.output)
        finally:
            stage_path.unlink(missing_ok=True)
    print(", ".join(f"{name}: {len(rows)}" for name, rows in result["evidence"].items()))


if __name__ == "__main__":
    main()
