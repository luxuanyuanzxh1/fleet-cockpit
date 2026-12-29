"""Model inventory and benchmark cohorts for the cockpit."""
from __future__ import annotations

import datetime as dt
import importlib
import json
import math
import pathlib
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from urllib.parse import urlsplit
from typing import Any
from zoneinfo import ZoneInfo

benchmark_edition = importlib.import_module(f"{__package__}.benchmark_edition" if __package__ else "benchmark_edition")
work_benchmarks = importlib.import_module(f"{__package__}.work_benchmarks" if __package__ else "work_benchmarks")
provider_models = importlib.import_module(
    f"{__package__}.provider_models" if __package__ else "provider_models"
)
gateway_runtime_config = importlib.import_module(
    f"{__package__}.model_gateway_runtime" if __package__ else "model_gateway_runtime"
)


def configured_models(*args: Any, **kwargs: Any) -> Any:
    return provider_models.configured_models(*args, **kwargs)

HOME = pathlib.Path.home()
ROUTING = HOME / "Desktop/Workspace/projects/project-0044-mu-agent安装修复/routing"
ROOT = pathlib.Path(__file__).resolve().parents[1]
DATABASE = HOME / ".cc-switch/cc-switch.db"
MIGRATION_DIR = ROOT / ".migration-backup"
MAGPIE_USAGE = gateway_runtime_config.data_directory() / "usage.jsonl"
PUBLIC_SNAPSHOT = pathlib.Path(__file__).resolve().parents[1] / "config/benchmark-snapshot.json"
PUBLIC_PROFILES = PUBLIC_SNAPSHOT.with_name("public-benchmark-profiles.json")
SHANGHAI = ZoneInfo("Asia/Shanghai")
ALIAS = re.compile(r"^ccs-(?:claude-)?(?:gpt|gemini|deepseek|zhipu|kimi|qwen|minimax|mimo)(?:/|--)")
MODEL_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/+()（） ·x×@-]{0,155}")


def migration_database():
    """Return the newest read-only CC Switch archive kept with this project."""
    try:
        candidates = sorted(
            MIGRATION_DIR.glob("cc-switch-cold-*.db"),
            key=lambda path: (path.stat().st_mtime, path.name),
            reverse=True,
        )
    except OSError:
        return None
    return candidates[0] if candidates else None


def catalog_database():
    """Use the live library when present, otherwise the documented migration snapshot."""
    return DATABASE if DATABASE.is_file() else (migration_database() or DATABASE)


CATALOG_DATABASE = catalog_database()


def model_id(value):
    return value if isinstance(value, str) and MODEL_ID.fullmatch(value) and not re.match(r"(?i)(?:sk-|ghp_|xox[bp]-|AIza)", value) else ""


def canonical(value):
    return ALIAS.sub("", value).lower()


def object_json(raw):
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def read_document(path):
    try:
        return object_json(path.read_text())
    except OSError:
        return {}


def comparison_key(row):
    return tuple(row[k] for k in ("benchmark", "benchmark_version", "unit", "source", "harness", "effort", "evidence_kind"))


def comparable(row):
    effort = row["effort"].lower()
    notes = row["notes"].lower()
    return (
        effort in {"none", "minimal", "low", "medium", "high", "xhigh", "max", "32k thinking", "128k thinking"}
        and row["evidence_kind"] == "benchmark_author_leaderboard"
        and "fallback" not in notes and "different" not in notes
        and "not extracted" not in row["harness"].lower()
    )


def benchmarks(routing=ROUTING):
    doc = read_document(routing / "benchmarks.json")
    public = read_document(PUBLIC_SNAPSHOT)
    groups = defaultdict(list)
    fields = ("model", "label", "benchmark", "benchmark_version", "unit", "source", "harness", "effort", "evidence_kind", "notes", "observed_at")
    for item in [*doc.get("rows", []), *public.get("rows", [])]:
        if not isinstance(item, dict) or not model_id(item.get("model")):
            continue
        score = item.get("score")
        if type(score) not in (int, float) or not math.isfinite(score) or score < 0:
            continue
        row = {k: str(item.get(k) or "")[:500] for k in fields}
        try:
            source = urlsplit(row["source"])
            if source.scheme != "https" or not source.hostname or source.username:
                continue
        except ValueError:
            continue
        row["score"] = score
        groups[comparison_key(row)].append(row)
    cohorts = []
    for i, rows in enumerate(sorted(groups.values(), key=lambda rs: comparison_key(rs[0]))):
        rows.sort(key=lambda r: (-r["score"], r["model"]))
        first = rows[0]
        scores_by_model = defaultdict(set)
        for row in rows:
            scores_by_model[canonical(row["model"])].add(row["score"])
        cohorts.append({
            "id": str(i),
            **{key: first[key] for key in fields if key not in ("model", "label", "notes", "observed_at")},
            "rankable": len(scores_by_model) > 1 and all(len(scores) == 1 for scores in scores_by_model.values())
                        and all(comparable(r) for r in rows),
            "rows": rows,
        })
    return public.get("observed_at") or doc.get("observed_at"), cohorts


def providers(db):
    for app, pid, config, raw_meta in db.execute("SELECT app_type, id, settings_config, meta FROM providers"):
        cfg = object_json(config)
        meta = object_json(raw_meta)
        cat = cfg.get("modelCatalog") or {}
        entries = (cat.get("models") or []) if isinstance(cat, dict) else []
        yield app, pid, cfg, meta, [x for x in entries if isinstance(x, dict)]


def codex_routes(db_path=None):
    path = db_path or (DATABASE if DATABASE.is_file() else CATALOG_DATABASE)
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=2)) as db:
        return {
            (pid, item["model"]): {
                "efforts": item.get("reasoningLevels") or [],
                "modalities": item.get("inputModalities") or [],
                "context": item.get("contextWindow"),
            }
            for app, pid, _, _, entries in providers(db) if app == "codex"
            for item in entries if model_id(item.get("model"))
        }


def _magpie_daily_usage(now):
    # Match the verification view: count one terminal result per request, even across log rotation.
    evidence = importlib.import_module(f"{__package__}.route_verification" if __package__ else "route_verification")
    day = now.astimezone(SHANGHAI).replace(hour=0, minute=0, second=0, microsecond=0)
    start = day.timestamp()
    end = (day + dt.timedelta(days=1)).timestamp()
    records, info = evidence._load(MAGPIE_USAGE.parent, cutoff=start)
    groups, _ = evidence._group([a for a in records if a.stamp < end], start, now.timestamp())
    hours = [0] * 24
    requests = unconfirmed = 0
    statuses: dict[tuple[str, int], int] = defaultdict(int)
    causes: dict[tuple[str, int, str], int] = defaultdict(int)
    reasons = {"http":"接口报错", "rejected":"网关拒绝", "stream":"响应中断", "cancelled":"请求取消",
               "auth":"鉴权失败", "timeout":"超时", "rate_limit":"限流"}
    for attempt, _steps in groups:
        if attempt.handed or attempt.reason == "unconfirmed":
            unconfirmed += 1
            continue
        requests += 1
        if not attempt.reason:
            continue
        status = attempt.upstream_status if attempt.upstream_status >= 400 else attempt.status
        provider = attempt.provider or "unknown"
        statuses[provider, status] += 1
        causes[provider, status, reasons.get(attempt.reason, "响应异常")] += 1
        hours[dt.datetime.fromtimestamp(attempt.stamp, SHANGHAI).hour] += 1
    today = day.date() == dt.datetime.now(SHANGHAI).date()
    available = bool(groups) or (today and info["state"] == "ok")
    return {
        "available": available, "partial": info["state"] == "partial", "unconfirmed": unconfirmed,
        "requests": requests, "errors": sum(hours), "hours": hours,
        "statuses": [{"provider": p, "status": s, "count": n} for (p,s),n in sorted(statuses.items())],
        "causes": [{"provider": p, "status": s, "cause": c, "count": n} for (p,s,c),n in sorted(causes.items())],
        "sources": [{"source":"magpie", "requests": requests}],
    }


def daily_usage(now, db_path=None):
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    usage = {"available": False, "requests": 0, "errors": 0, "hours": [0] * 24, "statuses": [], "sources": []}
    if db_path is None and MAGPIE_USAGE.is_file():
        return _magpie_daily_usage(now)
    path = db_path or DATABASE
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=2)) as db:
            start = int(day.timestamp())
            bounds = (start, int(now.timestamp()) + 1)
            for source, n in db.execute(
                "SELECT data_source, count(*) FROM proxy_request_logs WHERE created_at>=? AND created_at<? GROUP BY data_source",
                bounds,
            ):
                usage["sources"].append({"source": source or "unknown", "requests": n})
                if source == "proxy":
                    usage["requests"] = n
            for provider, status, n in db.execute(
                """SELECT provider_id,status_code,count(*) FROM proxy_request_logs
                   WHERE created_at>=? AND created_at<? AND data_source='proxy'
                   AND (status_code>=400 OR coalesce(error_message,'')!='')
                   GROUP BY provider_id,status_code ORDER BY count(*) DESC""", bounds,
            ):
                usage["statuses"].append({"provider": provider, "status": status, "count": n})
                usage["errors"] += n
            usage["causes"] = [
                {"provider": provider, "status": status, "cause": cause, "count": count}
                for provider, status, cause, count in db.execute(
                    """SELECT provider_id, status_code, CASE
                        WHEN status_code=503 AND instr(lower(error_message), 'no_account')>0 THEN '上游无可用账号'
                        WHEN status_code=403 AND instr(lower(error_message), 'model_not_allowed')>0 THEN '当前凭据无该型号权限'
                        WHEN status_code=502 AND lower(error_message) LIKE '%connect%' THEN '上游连接失败'
                        WHEN status_code=401 THEN '身份验证失败'
                        WHEN status_code=408 AND lower(error_message) LIKE '%body%' THEN '上传请求体超时'
                        WHEN status_code IN (403,429) AND lower(error_message) LIKE '%quota%' THEN '上游额度受限'
                        WHEN status_code=429 THEN '调用限流'
                        WHEN status_code=400 AND lower(error_message) LIKE '%not supported%' THEN '模型不受支持'
                        WHEN status_code=400 AND lower(error_message) LIKE '%stream%' THEN '流式参数不兼容'
                        WHEN status_code=403 THEN '权限受限'
                        ELSE '其他代理错误' END, count(*)
                       FROM proxy_request_logs WHERE created_at>=? AND created_at<? AND data_source='proxy'
                       AND (status_code>=400 OR coalesce(error_message,'')!='') GROUP BY 1,2,3 ORDER BY 4 DESC""", bounds)
            ]
            for hour, n in db.execute(
                """SELECT (created_at-?)/3600,count(*) FROM proxy_request_logs
                   WHERE created_at>=? AND created_at<? AND data_source='proxy'
                   AND (status_code>=400 OR coalesce(error_message,'')!='') GROUP BY 1""", (start, *bounds),
            ):
                usage["hours"][hour] = n
            usage["available"] = True
    except (OSError, sqlite3.Error):
        pass
    return usage


def snapshot(db_path=None, routing=ROUTING, now=None, include_public=True, *, edition=None):
    now = (now or dt.datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    models = {}
    catalog_path = pathlib.Path(db_path) if db_path is not None else catalog_database()
    usage = daily_usage(now, catalog_path if db_path is not None else None)

    def add(value, category, client=""):
        if not model_id(value):
            return
        key = canonical(value)
        model = models.setdefault(key, {"id": key, "aliases": set(), "scopes": set(), "clients": set(),
                                        "configured_clients": set(), "scores": 0, "tiers": {}})
        model["aliases"].add(value)
        model["scopes"].add(category)
        if client:
            model["clients"].add(client)
            if category == "configured":
                model["configured_clients"].add(client)
        return model

    as_of, cohorts = benchmarks(routing)
    catalog = read_document(routing / "catalog.json").get("models") or {}
    for model, details in catalog.items():
        registered = add(model, "mainstream")
        if registered is not None and isinstance(details, dict):
            registered["tiers"] = details.get("domain_tiers") or {}
    for cohort in cohorts:
        for row in cohort["rows"]:
            add(row["model"], "mainstream")
            models[canonical(row["model"])]["scores"] += 1

    if include_public and edition is None:
        edition = benchmark_edition.read(PUBLIC_PROFILES.parent)
    edition = edition or {}
    published = (edition.get("public") or read_document(PUBLIC_PROFILES)) if include_public else {}
    for profile in published.get("profiles", []):
        registered = add(profile["model"], "mainstream")
        if registered is not None:
            registered["scores"] += len(profile["scores"])

    try:
        with closing(sqlite3.connect(f"{catalog_path.as_uri()}?mode=ro", uri=True, timeout=2)) as db:
            for app, _, cfg, meta, _ in providers(db):
                for model in configured_models(cfg, meta):
                    add(model, "configured", app)
            for model, in db.execute("SELECT model_id FROM model_pricing"):
                add(model, "price")
            for app, model in db.execute("SELECT DISTINCT app_type, model FROM proxy_request_logs WHERE model IS NOT NULL"):
                add(model, "used", app)
            for app, model in db.execute("SELECT DISTINCT app_type, request_model FROM proxy_request_logs WHERE request_model IS NOT NULL"):
                add(model, "used", app)
    except (OSError, sqlite3.Error):
        pass
    work = work_benchmarks.snapshot(models.values(), published, edition.get("work")) if include_public else None
    if work is not None:
        for row in work["rows"]:
            if row["is_reference"] and "mainstream" in row["scopes"]:
                add(row["model"], "mainstream")
    inventory = sorted(
        ({**m, **{key: sorted(m[key]) for key in ("aliases", "scopes", "clients", "configured_clients")}} for m in models.values()),
        key=lambda m: m["id"],
    )
    return {
        "ok": True, "date": day.date().isoformat(), "updated_at": now.isoformat(timespec="seconds"),
        "usage": usage, "benchmark_observed_at": as_of,
        "cohorts": cohorts, "public": published, "models": inventory,
        "catalog_source": "live" if catalog_path == DATABASE and DATABASE.is_file() else "migration-archive",
        **({"work": work} if work is not None else {}),
        **({"agents": edition["agents"], "edition": edition["revision"]} if edition.get("agents") else {}),
    }
