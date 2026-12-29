"""Public evidence and fixed-weight scores for the cockpit's work view."""
from __future__ import annotations

import importlib
import json
import math
import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from pathlib import Path

benchmark_edition = importlib.import_module(f"{__package__}.benchmark_edition" if __package__ else "benchmark_edition")
EVIDENCE_PATH = Path(__file__).resolve().parents[1] / "config/work-benchmark-evidence.json"
AA = "https://artificialanalysis.ai"
AA_HARNESS = "Artificial Analysis evaluation"
MIN_REFERENCE = 5
EFFORT_ORDER = (
    "high", "max", "xhigh", "medium", "low", "minimal", "off", "none", "non-reasoning", "reasoning", "persistent", "unspecified",
)
PREFERRED_EFFORT = {"gemini-4-neon": "xhigh", "gemini-4-hydrogen": "xhigh", "gpt-6.2-astra": "xhigh"}
DIRECT_METRICS = {"pptarena-full", "starzero-video"}
DIMENSIONS = (
    ("quant", "A股量化研究", "量化",
     "金融知识、分析和工具操作的公开代理指标。A 股因子、回测和实盘表现待评。",
     (("aa-finance-index", 75), ("aa-analyst-agent", 25))),
    ("coding", "软件开发", "开发", "代码工程为主，终端任务补充执行与调试能力。",
     (("frontiercode-2-0", 65), ("terminalbench-4-1", 35))),
    ("ops", "双Mac运维", "运维", "SRE 与终端公开任务作为代理，双 Mac 的同步和恢复待评。",
     (("itbench-aa", 70), ("terminalbench-4-1", 30))),
    ("automation", "Agent/办公自动化", "自动化", "SaaS 工作流为主，企业运营任务补充跨工具执行。",
     (("automationbench-aa", 70), ("enterprise-ops-gym-aa", 30))),
    ("knowledge", "知识库文档", "文档", "PDF 任务交付为主，结合长文推理和知识净分。",
     (("gdp-pdf", 50), ("artificial-analysis-long-context-reasoning", 30), ("omniscience-net", 20))),
    ("ppt", "PPT答辩", "PPT", "100 套真实 PPT 的编辑评分，涵盖指令遵循与视觉质量。现场答辩待评。",
     (("pptarena-full", 100),)),
    ("video", "课程/太极视频理解", "视频", "通用视频理解直评。课程转录和太极动作专业性待评。",
     (("starzero-video", 100),)),
)
FALLBACK_METRICS = {
    "aa-finance-index": ("AA 金融与会计指数", "points", AA + "/indexes/finance-and-accounting"),
    "aa-analyst-agent": ("AA-AnalystAgent", "%", AA + "/evaluations/aa-analyst-agent"),
    "frontiercode-2-0": ("FrontierCode-AA 2.0", "%", AA + "/evaluations/frontiercode-2-0"),
    "terminalbench-4-1": ("Terminal-Bench 4.1", "%", AA + "/evaluations/terminalbench-4-1"),
    "itbench-aa": ("ITBench-AA", "%", AA + "/evaluations/itbench-aa"),
    "automationbench-aa": ("AutomationBench-AA", "%", AA + "/evaluations/automationbench-aa"),
    "enterprise-ops-gym-aa": ("EnterpriseOps-Gym-AA", "%", AA + "/evaluations/enterprise-ops-gym-aa"),
    "gdp-pdf": ("GDP.pdf", "%", AA + "/evaluations/gdp-pdf"),
    "artificial-analysis-long-context-reasoning": ("AA-LCR", "%", AA + "/evaluations/artificial-analysis-long-context-reasoning"),
    "omniscience-net": ("AA-Omniscience · 知识净分", "points", AA + "/evaluations/omniscience"),
    "pptarena-full": ("PPTArena Full", "%", "https://pptarena.com/"),
    "starzero-video": ("StarZero 视频理解", "points", "https://starzero.ai/video-understanding-leaderboard/"),
}
METHODOLOGY = (
    "只使用署名公开评测。每个指标以该来源、版本和评分口径下，每个型号的一条公开设置组成参照组。"
    "先选版本明确、无额外限定的配置，再按预设档位顺序选取，有并列按发布标识固定。"
    "默认每型号也按这一规则选一条配置，各列保持该配置。"
    "常规顺序为 High、Max、XHigh、Medium、Low、Minimal、Off、None、Non-reasoning、Reasoning、Persistent、未披露。"
    "Gemini 4 Neon、Gemini 4 Hydrogen、GPT-6.2 Astra 优先 XHigh。"
    "各指标在具备此项成绩的配置中单独选定一组参照，切换档位或展示范围时保持不变。未披露档位或带限定词的公开设置保留独立身份。"
    "版本待核实、发行日期有冲突、底层型号未披露或评委不同的直评仅保留原始证据，维度主分留空。"
    "样本至少 5 个型号才给出百分位，公式为 100 ×（低于当前原分的数量 + 同分数量的一半）÷ 参照组大小。"
    "复合项的覆盖率等于可比分项的权重之和，已知贡献下界为这些分项的加权百分位之和。覆盖率达 100% 时才发布维度主分。"
    "PPT 和视频各为单项直评，型号版本及评测口径符合参照组时，维度主分显示公开原分。样本足够时同时提供百分位。排名和曲线使用维度主分。"
    "AA 金融指数按详情页的公开设置取值，同 UUID 在指数首页出现时交叉核对原分。"
    "视频百分位使用点估计，置信区间反映原分的不确定性。各维度独立阅读，评测工具、配置与答题范围见分项证据。"
)


def identity(value):
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def finance_number(value):
    return type(value) in (int, float) and 0 < value <= 100


def read_evidence():
    return benchmark_edition.read(EVIDENCE_PATH.parent).get("work") or read_archive()


def read_archive():
    try:
        data = json.loads(EVIDENCE_PATH.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("schema_version") == 1 else {}


def metric_definitions(public, evidence):
    definitions = {m["id"]: m for m in public.get("metrics", [])}
    result = {}
    for metric, (label, unit, source) in FALLBACK_METRICS.items():
        if metric in definitions:
            info = definitions[metric]
            if info["unit"] != unit:
                continue
            result[metric] = {
                "label": info["name"], "unit": unit, "source": info["url"],
                "version": info["version"], "harness": AA_HARNESS, "judge": None,
            }
        else:
            result[metric] = {"label": label, "unit": unit, "source": source}
        result[metric].update(evidence.get("metrics", {}).get(metric, {}))
    return result


def configuration_order(row):
    order = EFFORT_ORDER
    effort = row["effort"]
    preference = order.index(effort) if effort in order else len(order)
    if effort == PREFERRED_EFFORT.get(row["model"]):
        preference = -1
    return row["version_status"] != "as_published", row["qualified"], preference, row["id"]


def percentile(raw, reference):
    if len(reference) < MIN_REFERENCE:
        return None
    left = bisect_left(reference, raw)
    right = bisect_right(reference, raw)
    return 100 * (left + right) / (2 * len(reference))


def snapshot(models, public, evidence=None):
    evidence = read_evidence() if evidence is None else evidence
    metric_info = metric_definitions(public, evidence)
    profiles = {profile["id"]: profile for profile in public.get("profiles", [])}
    releases = public.get("model_releases", {})
    inventory = {}
    for model in models:
        scopes = set(model["scopes"])
        if scopes & {"configured", "mainstream"}:
            inventory[model["id"]] = scopes
    configured = {model for model, scopes in inventory.items() if "configured" in scopes}
    inventory_ids = {model.lower(): model for model in inventory}
    release_owners = {}
    declarations = [(p["model"], p["release"], True) for p in profiles.values()]
    declarations.extend((model, release, False) for model, release in releases.items())
    for model, release, _ in sorted(declarations, key=lambda d: (
        inventory_ids.get(d[0].lower()) not in configured, not d[2], d[0]
    )):
        release_owners.setdefault(release, inventory_ids.get(model.lower(), model))
    model_owners = {}
    for model in sorted(inventory, key=lambda model: (model not in configured, model)):
        owner = model if model in configured else release_owners.get(releases.get(model), model)
        model_owners.setdefault(identity(model), owner)
    for profile in profiles.values():
        model_owners[identity(profile["model"])] = release_owners[profile["release"]]
        model_owners.setdefault(identity(profile["name"]), release_owners[profile["release"]])
    model_scopes = defaultdict(set)
    model_aliases = {}
    for model, scopes in inventory.items():
        owner = model if model in configured else model_owners.get(identity(model), model)
        model_scopes[owner].update(scopes)
        if owner != model:
            model_aliases[model] = owner

    rows = {}

    def add(model, name, effort, setting, variant="", qualified=False, version_status="as_published"):
        # Unqualified settings can share a row across distinct metrics only for the exact release and effort.
        key = (model, identity(name), effort, variant)
        row = rows.setdefault(key, {
            "id": ":".join(part for part in key if part), "model": model, "label": name, "effort": effort,
            "setting": setting, "model_version": name, "qualified": qualified, "version_status": version_status,
            "scores": {},
        })
        return row["scores"]

    def record(target, metric, raw, setting, name, effort, observed_at, details):
        if metric not in metric_info or type(raw) not in (int, float) or not math.isfinite(raw):
            return
        info = metric_info[metric]
        item = {
            "raw": raw, "source": info["source"], "setting": setting, "model_version": name, "effort": effort,
            "harness": info.get("harness"), "judge": info.get("judge"), "observed_at": observed_at,
            "benchmark_version": info.get("version"), **details,
        }
        if metric in target and target[metric] != item:
            raise ValueError(f"Conflicting public settings for {name} / {setting} / {metric}")
        target[metric] = item

    aa_configs = Counter(
        (p["release"], p["effort"]) for p in profiles.values() if not p.get("qualified", False)
    )

    def aa_setting(model, profile):
        effort, setting = profile["effort"], profile["setting"]
        qualified = profile.get("qualified", False)
        distinct = qualified or effort == "unspecified" or aa_configs[profile["release"], effort] > 1
        variant = f"aa:{profile['id']}" if distinct else ""
        return add(model, profile["name"], effort, setting, variant, qualified)

    for profile in profiles.values():
        for metric in sorted(profile["scores"].keys() & (metric_info.keys() - evidence.get("metrics", {}).keys())):
            model = release_owners[profile["release"]]
            target = aa_setting(model, profile)
            info = metric_info[metric]
            record(target, metric, profile["scores"][metric], profile["setting"], profile["name"],
                   profile["effort"], public.get("observed_at"), {
                       "source_profile": profile["id"], "source_release": profile["release"],
                       "published_label": profile["label"], "qualified": profile.get("qualified", False),
                       "version_status": "as_published",
                       "source_detail": AA + "/models/" + profile["release"] if (
                           profile.get("detail_page") and metric not in profile.get("leaderboard_fields", ())
                       ) else public.get("source"),
                       "judge": info.get("judge"),
                   })

    finance_settings = {
        setting["id"]: (entry["release"], setting["slug"], setting["effort"])
        for entry in evidence.get("finance_detail_audit", {}).values()
        for setting in entry["settings"] if setting["status"] == "published"
    }
    for metric, items in evidence.get("evidence", {}).items():
        if metric not in metric_info:
            continue
        source_configs = Counter((identity(item["name"]), item["effort"]) for item in items)
        for item in items:
            name, effort, setting = item["name"], item["effort"], item["setting"]
            source_id = item["id"]
            version_status = item.get("version_status", "as_published")
            release = item.get("release")
            model = release_owners.get(release, release) if release else model_owners.get(identity(name), identity(name))
            if metric == "aa-finance-index":
                if not finance_number(item["raw"]):
                    continue
                profile = profiles.get(source_id)
                qualified = setting.casefold() not in {effort.casefold(), ""}
                same_release = profile and (profile["release"], profile["name"]) == (release, name)
                exact = same_release and profile["effort"] == effort and profile.get("qualified", False) == qualified
                if item.get("origin") == "model_detail" and (
                    not exact or profile["label"] != item["label"]
                    or finance_settings.get(source_id) != (release, item.get("setting_slug"), effort)
                ):
                    continue
                if exact:
                    target = aa_setting(model, profile)
                else:
                    target = aa_setting(model, {
                        "id": source_id, "name": name, "release": release,
                        "effort": effort, "setting": setting, "qualified": qualified,
                    })
            else:
                qualified = False
                distinct = (effort == "unspecified" or version_status != "as_published"
                            or source_configs[identity(name), effort] > 1)
                variant = f"{metric}:{source_id}" if distinct else ""
                target = add(model, name, effort, setting, variant, qualified, version_status)
            details = {key: value for key, value in item.items() if key not in {"id", "name", "raw", "setting", "effort", "label", "release"}}
            details.update(source_profile=source_id, source_release=release, published_label=item["label"],
                           qualified=qualified, version_status=version_status)
            if metric_info[metric].get("source_updated_at"):
                details["source_updated_at"] = metric_info[metric]["source_updated_at"]
            record(target, metric, item["raw"], setting, name, effort, evidence.get("observed_at"), details)

    grouped = defaultdict(list)
    for row in rows.values():
        grouped[row["model"]].append(row)
    for model in model_scopes.keys() - grouped.keys():
        add(model, model, "unspecified", "暂无匹配公开评测", version_status="unavailable")
        grouped[model].append(rows[(model, identity(model), "unspecified", "")])

    def eligible(value, metric):
        info = metric_info[metric]
        return value["version_status"] == "as_published" and (
            not info.get("reference_judge") or value["judge"] == info["reference_judge"]
        )

    references = defaultdict(list)
    reference_rows = defaultdict(set)
    for group in grouped.values():
        group.sort(key=configuration_order)
        used = set()
        for i, row in enumerate(group):
            row["is_reference"] = i == 0
            row["scopes"] = sorted(model_scopes.get(row["model"], {"mainstream"}))
            for metric, value in row["scores"].items():
                if metric not in used and eligible(value, metric):
                    references[metric].append(value["raw"])
                    reference_rows[metric].add(row["id"])
                    used.add(metric)
    for scores in references.values():
        scores.sort()

    dimensions = []
    for dim, label, short, note, weights in DIMENSIONS:
        parts = []
        for metric, weight in weights:
            default_label, default_unit, default_source = FALLBACK_METRICS[metric]
            info = metric_info.get(metric, {"label": default_label, "unit": default_unit, "source": default_source})
            parts.append({
                "metric": metric, "label": info["label"], "weight": weight, "unit": info["unit"],
                "source": info["source"], "reference_n": len(references[metric]),
            })
        dimensions.append({"id": dim, "label": label, "short": short, "note": note, "components": parts})

    output = []
    for model in sorted(grouped, key=lambda model: (model not in configured, model)):
        for row in grouped[model]:
            scores = {}
            for dimension in dimensions:
                total, coverage, raw_coverage = 0, 0, 0
                components = []
                direct = dimension["components"][0]["metric"] in DIRECT_METRICS
                for component in dimension["components"]:
                    metric, weight = component["metric"], component["weight"]
                    value = row["scores"].get(metric)
                    raw = value["raw"] if value else None
                    comparable = value is not None and eligible(value, metric)
                    rank = percentile(raw, references[metric]) if comparable else None
                    contribution = (raw if comparable else None) if direct else rank
                    if raw is not None:
                        raw_coverage += weight
                    if contribution is not None:
                        coverage += weight
                        total += contribution * weight / 100
                    components.append({
                        **component, "raw": None, "setting": None, "harness": None, "judge": None,
                        "observed_at": None, "benchmark_version": metric_info.get(metric, {}).get("version"),
                        **(value or {}), "in_reference": row["id"] in reference_rows[metric],
                        "percentile": round(rank, 2) if rank is not None else None,
                    })
                complete = coverage == 100
                scores[dimension["id"]] = {
                    "score": round(total, 2) if complete else None, "coverage": coverage,
                    "known_lower_bound": round(total, 2) if coverage else None,
                    "raw_coverage": raw_coverage, "components": components,
                    "score_kind": ("published" if direct else "percentile") if complete else None,
                }
            output.append({**row, "scores": scores})
    return {
        "dimensions": dimensions, "rows": output, "methodology": METHODOLOGY, "model_aliases": model_aliases,
        "profile_revision": evidence.get("finance_profile_revision"),
        "source_updated_at": evidence.get("metrics", {}).get("starzero-video", {}).get("source_updated_at"),
        "as_of": max(evidence.get("observed_at") or "", public.get("observed_at") or ""),
    }
