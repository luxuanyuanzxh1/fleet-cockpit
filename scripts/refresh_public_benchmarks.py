"""Refresh the cockpit's public scores from Artificial Analysis release pages and leaderboard."""
from __future__ import annotations

import argparse
from collections import defaultdict
import concurrent.futures
import datetime as dt
import hashlib
import json
import math
import os
import pathlib
import re
import sys
import tempfile
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
import model_benchmarks as inventory

AA = "https://artificialanalysis.ai"
LEADERBOARD = AA + "/leaderboards/models"
METHOD = AA + "/methodology/intelligence-benchmarking"
DS = "https://api-docs.deepseek.com/"
GOOGLE = "https://aistudio.google.com/docs/models/gemini-3-flash-preview"
GLM = "https://docs.bigmodel.cn/cn/guide/models/vlm/glm-5.3-flash"
OUT = ROOT / "config/public-benchmark-profiles.json"

# Leaderboard slug, corresponding field in AA's release view, domain label and unit.
METRICS = [
    ("intelligence-index", "intelligenceIndex", "综合指数", "points"),
    ("frontierphysics", "frontierphysics", "前沿物理", "%"),
    ("atlas-finance-aa", "atlasFinance", "金融交付", "%"),
    ("aa-calendarbench", "calendarbench", "日程安排", "%"),
    ("aa-inboxbench", "inboxbench", "收件箱处理", "%"),
    ("deeprsi", "deeprsiElo", "机器学习研究", "Elo"),
    ("tinkerbench-aa", "tinkerbench", "模型训练", "points"),
    ("hle-diamond", "hleDiamond", "学科推理", "%"),
    ("critpt-v2-hard", "critptAgenticHard", "前沿物理", "%"),
    ("frontiercode-2-0", "frontierCode20", "代码工程", "%"),
    ("terminalbench-4-1", "terminalBench41", "终端操作", "%"),
    ("automationbench-aa", "automationBenchPartialScore", "办公自动化", "%"),
    ("mlcr-aa", "mlcrOverall", "医学长文", "%"),
    ("gpqa-diamond", "gpqa", "科学问答", "%"),
    ("aime-2025", "aime25", "竞赛数学", "%"),
    ("humanitys-last-exam", "hle", "跨学科推理", "%"),
    ("critpt", "critpt", "研究物理", "%"),
    ("scicode", "scicode", "科学编程", "%"),
    ("livecodebench", "livecodebench", "代码生成", "%"),
    ("ifbench", "ifbench", "指令遵循", "%"),
    ("artificial-analysis-long-context-reasoning", "lcr", "长文推理", "%"),
    ("mmmu-pro", "mmmuPro", "图文推理", "%"),
    ("tau2-bench", "tau2", "电信工具", "%"),
    ("tau3-banking", "tauBanking", "银行工具", "%"),
    ("omniscience-accuracy", "omniscienceAccuracy", "知识准确率", "%"),
    ("omniscience-non-hallucination", None, "非幻觉率", "%"),
    ("omniscience-net", "omniscience", "知识净分", "points"),
    ("aa-briefcase", None, "知识工作", "Elo"),
    ("gdpval-aa-normalized", "gdpval", "专业工作", "Elo"),
    ("aa-3d", "aa3dElo", "三维交互", "Elo"),
    ("code2video-aa", "code2videoElo", "代码视频", "Elo"),
    ("gdp-pdf", "gdpPdfAllPass", "文档交付", "%"),
    ("harvey-lab-aa", "harveyLab", "法律代理", "%"),
    ("apex-agents-aa", "apexAgents", "专业代理", "%"),
    ("aa-analyst-agent", "analystAgent", "分析代理", "%"),
    ("enterprise-ops-gym-aa", "enterpriseOpsGym", "企业运营", "%"),
    ("itbench-aa", "itBenchSre", "系统运维", "%"),
    ("terminalbench-2-1", "terminalBench21", "终端操作", "%"),
    ("terminalbench-4-0", "terminalBench40", "终端操作", "%"),
    ("terminalbench-hard", "terminalbenchHard", "终端操作", "%"),
    ("terminal-bench-science", "terminalBenchScience", "科学终端", "%"),
    ("frontiercode", "frontierCode", "代码工程", "%"),
    ("healthbench", "healthbench", "健康问答", "%"),
    ("healthbench-professional", "healthbenchProfessional", "医学实务", "%"),
    ("vials-aa", "vials", "视觉理解", "%"),
    ("mka", "mkaClimbWsr", "多模态知识", "%"),
]
EVAL_PAGE = {"intelligence-index": "artificial-analysis-intelligence-index", "critpt-v2-hard": "critpt-v2",
             "omniscience-accuracy": "omniscience", "omniscience-non-hallucination": "omniscience", "omniscience-net": "omniscience",
             "gdpval-aa-normalized": "gdpval-aa", "healthbench-professional": "healthbench"}
EFFORTS = {"persistent", "minimal", "low", "medium", "high", "xhigh", "max", "none", "non-reasoning", "reasoning"}


class Flight(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.script = False
        self.chunks = []

    def handle_starttag(self, tag, attrs):
        self.script = tag == "script"

    def handle_endtag(self, tag):
        if tag == "script":
            self.script = False

    def handle_data(self, value):
        if self.script:
            match = re.fullmatch(r"\s*self\.__next_f\.push\((\[.*\])\)\s*;?\s*", value, flags=re.S)
            if match:
                packet = json.loads(match[1])
                if len(packet) > 1 and isinstance(packet[1], str):
                    self.chunks.append(packet[1])


def page_payload(html):
    parser = Flight()
    parser.feed(html)
    return "".join(parser.chunks)


def field(payload, name):
    marker = '"' + name + '":'
    start = payload.index(marker) + len(marker)
    return json.JSONDecoder().raw_decode(payload, start)[0]


def catalogue(payload):
    # Current rankings embed the release alongside each setting. Older pages also carry a separate list.
    by_slug = {}
    for row in field(payload, "initialModels"):
        release = row["release"]
        slug = release["slug"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,109}", slug) or ".." in slug or not release.get("name"):
            raise ValueError("Invalid AA release")
        if by_slug.setdefault(slug, release)["name"] != release["name"]:
            raise ValueError("Conflicting AA release identities")
    if not by_slug:
        raise ValueError("AA has no published releases")
    return list(by_slug.values())


def fetch(cache, filename, url):
    path = cache / (filename + ".html")
    zone = ZoneInfo("Asia/Shanghai")
    if not path.exists() or dt.datetime.fromtimestamp(path.stat().st_mtime, zone).date() != dt.datetime.now(zone).date():
        with requests.Session() as session:
            retry = Retry(total=2, backoff_factor=0.8, status_forcelist=(429, 502, 503, 504),
                          allowed_methods={"GET"}, respect_retry_after_header=False)
            session.mount("https://", HTTPAdapter(max_retries=retry))
            session.trust_env = False
            route = os.environ.get("FLEET_SOURCE_PROXY")
            if route:
                if not re.fullmatch(r"http://127\.0\.0\.1:\d{4,5}", route):
                    raise ValueError("Invalid local HTTPS route")
                session.proxies["https"] = route
            response = session.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=(6, 24))
            if not response.url.startswith("https://"):
                raise ValueError("Unverified source redirect")
            response.raise_for_status()
            path.write_bytes(response.content)
    return path.read_text()


def metric_definitions(evaluations):
    pages = {e["href"].split("/")[-1]: e for e in evaluations["generalEvaluations"]}
    metrics = []
    for key, _, domain, unit in METRICS:
        page = pages[EVAL_PAGE.get(key, key)]
        label = page["shortName"]
        if key.startswith("omniscience-"):
            label += " · " + domain
        if key == "healthbench-professional":
            label = "HealthBench Professional"
        if key == "critpt-v2-hard":
            label += " (Hard)"
        metrics.append({"id": key, "name": label, "domain": domain, "unit": unit,
                        "url": AA + page["href"], "version": page["name"]})
    return metrics


def numeric(score):
    return type(score) in (int, float) and math.isfinite(score)


def profile(row, model, detail):
    release = row["release"]
    suffix = row.get("suffix") or ""
    effort = (row.get("effort") or {}).get("slug")
    if not effort and suffix.lower() in EFFORTS:
        effort = suffix.lower()
    if not effort:
        effort = "unspecified"
    scores = dict(row.get("scores") or {}) if not detail else {}
    scores["intelligence-index"] = row.get("intelligenceIndex")
    scores["omniscience-net"] = row.get("omniscience")
    if detail:
        scores.update({key: row.get(attr) for key, attr, _, _ in METRICS if attr})
        scores["aa-briefcase"] = ((row.get("briefcaseBreakdown") or {}).get("overall") or {}).get("elo")
        rate = row.get("omniscienceHallucinationRate")
        if numeric(rate):
            scores["omniscience-non-hallucination"] = 1 - rate
    values = {}
    for key, _, _, unit in METRICS:
        raw = scores.get(key)
        if not numeric(raw):
            continue
        if unit == "%" and not 0 <= raw <= 1:
            raise ValueError(f"Unexpected {key} scale for {row['name']}")
        # TinkerBench publishes points in the index and a fraction in the detail payload.
        scale = unit == "%" or (key == "tinkerbench-aa" and detail)
        if key == "tinkerbench-aa" and not 0 <= raw <= (1 if detail else 100):
            raise ValueError("Unexpected TinkerBench scale")
        values[key] = round(raw * (100 if scale else 1), 8)
    # Preserve fallback, base-weight and dated-release qualifiers in the original setting.
    return {"id": row["id"], "model": model, "release": release["slug"], "name": release["name"],
            "label": row["name"], "setting": suffix or (effort if effort != "unspecified" else "档位未披露"),
            "effort": effort, "qualified": bool(suffix and suffix.lower() not in EFFORTS),
            "detail_page": detail, "deprecated": bool(row.get("deprecated")),
            "released_at": row.get("releaseDate"), "setting_slug": row.get("slug"),
            "scores": values}


def build(cache, models):
    html = fetch(cache, "aa", LEADERBOARD)
    data = page_payload(html)
    catalog = catalogue(data)
    releases = {r["slug"] for r in catalog}
    release_names = defaultdict(set)
    for release in catalog:
        release_names[re.sub(r"[^a-z0-9]+", "-", release["name"].lower()).strip("-")].add(release["slug"])
    metrics = metric_definitions(field(data, "evaluations"))
    cfg = {m["id"] for m in models if "configured" in m["scopes"]}
    main = {m["id"] for m in models if "mainstream" in m["scopes"]}
    owners = {}
    aliases = {}
    for model in sorted(main | cfg, key=lambda m: (m not in cfg, m)):
        slug = model.replace(".", "-")
        if slug not in releases and len(release_names[slug]) == 1:
            slug = next(iter(release_names[slug]))
        if slug in releases:
            owners.setdefault(slug, model)
            aliases[model] = slug
    # Preserve verified older releases used by the local roster. Never send arbitrary local aliases to a website.
    archive = inventory.read_document(OUT).get("model_releases", {})
    for model in sorted(archive, key=lambda m: (m not in cfg, m)):
        slug = archive[model]
        if model == "deepseek-flash" or model in aliases or not re.fullmatch(r"[a-z0-9-]+", slug):
            continue
        aliases[model] = slug
        owners.setdefault(slug, model)
    notes = {
        "glm-5.3-flashx": {"text": "智谱在 Flash/FlashX 说明中将公开智能分数标给 Flash。FlashX 的独立分项待公布。", "url": GLM},
        "gemini-3-flash": {"text": "Google 以 Gemini 3 Flash 名义公布厂商成绩。独立榜测试的是 Preview，当前反代的具体修订待核对。", "url": GOOGLE},
        "deepseek-v4-pro": {"text": "评测版本见模型名称。DeepSeek 价目页列出 API 型号及对应的服务版本。", "url": DS + "quick_start/pricing/"},
        "qwen3.8-max": {"text": "独立榜所测快照标在型号名称中。阿里云另列日期版与快照别名，当前通道路由的具体修订以回执为准。", "url": "https://www.alibabacloud.com/help/en/model-studio/qwen3-8-max"},
    }
    if "deepseek-flash" in cfg:
        doc = re.sub(r"<[^>]+>", " ", fetch(cache, "dsmodel", DS))
        doc = " ".join(doc.split())
        match = re.search(r"Use\s+deepseek-flash\s+as the model name\.\s+It is now served by\s+(DeepSeek[-\w.]+)", doc, re.I)
        slug = match[1].rstrip(".,").lower().replace(".", "-") if match else ""
        if slug not in releases and len(release_names[slug]) == 1:
            slug = next(iter(release_names[slug]))
        if slug in releases:
            owners[slug] = "deepseek-flash"
            aliases["deepseek-flash"] = slug
            notes["deepseek-flash"] = {"text": f"DeepSeek 官方在快照日期将此 API 别名指向 {match[1].rstrip('.,')}。", "url": DS}
        else:
            notes["deepseek-flash"] = {"text": "DeepSeek 的当前 API 别名与独立榜版本待核对。", "url": DS}

    for slug in sorted(releases):
        owners.setdefault(slug, slug)
    profiles = {}
    leaders = field(data, "initialModels")
    for row in leaders:
        slug = row["release"]["slug"]
        obj = profile(row, owners.get(slug, slug), False)
        if obj["scores"]:
            profiles[obj["id"]] = obj

    def collect(slug):
        try:
            html = fetch(cache, "model-" + slug, AA + "/models/" + slug)
        except requests.HTTPError as exc:
            if owners[slug] not in cfg and exc.response.status_code in (403, 404):
                print(f"{slug}: detail page HTTP {exc.response.status_code}, using published leaderboard rows", file=sys.stderr)
                return []
            raise
        rows = [r for r in field(page_payload(html), "initialModels") if r["release"]["slug"] == slug]
        if not rows and owners[slug] not in cfg and slug not in releases:
            return []
        if not rows:
            raise ValueError("Missing exact release in AA model page: " + slug)
        return [profile(r, owners[slug], True) for r in rows]

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        for entries in executor.map(collect, sorted(owners)):
            for obj in entries:
                old = profiles.get(obj["id"])
                if old:
                    for key in old["scores"].keys() & obj["scores"].keys():
                        if abs(old["scores"][key] - obj["scores"][key]) > 0.001:
                            raise ValueError(f"Disagreement between AA pages for {obj['label']} / {key}")
                    obj["leaderboard_fields"] = sorted(old["scores"].keys() - obj["scores"].keys())
                    obj["scores"] = {**old["scores"], **obj["scores"]}
                if obj["scores"]:
                    profiles[obj["id"]] = obj
    if not profiles or not cfg:
        raise ValueError("Public source or configured inventory unavailable")
    for item in profiles.values():
        item["listed"] = item["release"] in releases and not item["deprecated"]
    pending = [{"id": row["id"], "label": row["name"], "release": row["release"]["slug"]}
               for row in leaders if row["id"] not in profiles]
    return {"observed_at": dt.datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(),
            "index_version": next(m["version"] for m in metrics if m["id"] == "intelligence-index"),
            "source_sha256": hashlib.sha256(html.encode()).hexdigest(), "release_count": len(releases),
            "pending": pending,
            "source": LEADERBOARD, "method": METHOD, "metrics": metrics, "model_releases": aliases, "notes": notes,
            "profiles": sorted(profiles.values(), key=lambda p: (p["model"], p["label"], p["id"]))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=pathlib.Path, required=True, help="Stage outside the active routing configuration")
    parser.add_argument("--cache-dir", type=pathlib.Path, help="Reuse public source pages from a single collection date")
    args = parser.parse_args()
    models = inventory.snapshot(include_public=False)["models"]
    with tempfile.TemporaryDirectory(prefix="fleet-public-benchmarks-") as temp:
        cache = args.cache_dir or pathlib.Path(temp)
        cache.mkdir(exist_ok=True, parents=True)
        result = build(cache, models)
    result["revision"] = hashlib.sha256(json.dumps(result, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    if args.output.resolve() == OUT.resolve():
        parser.error("The routing snapshot is pinned. Use the paired refresh.")
    with tempfile.NamedTemporaryFile("w", dir=args.output.parent, prefix=".public-scores-", delete=False) as staged:
        json.dump(result, staged, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        staged.write("\n")
    pathlib.Path(staged.name).replace(args.output)
    print(f"{len(result['profiles'])} settings, {sum(len(p['scores']) for p in result['profiles'])} public scores")


if __name__ == "__main__":
    main()
