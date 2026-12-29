"""Model selection and portable Responses history for the Codex desktop entry."""
from __future__ import annotations

import functools
import hashlib
import json
import pathlib
import tempfile
import time

import magpie_optimizer
import model_benchmarks as bench
import personal_benchmark_studio as studio

SCENARIO_METRICS = {"coding": "frontiercode-2-0", "automation": "automationbench-aa", "quant": "hle-diamond",
                    "knowledge": "hle-diamond", "ops": "frontiercode-2-0"}
CALL_TYPES = {"function_call": "function_call_output", "custom_tool_call": "custom_tool_call_output",
              "tool_search_call": "tool_search_output"}
SAFE_TOOLS = {"function", "custom", "namespace", "tool_search", "web_search", "web_search_preview"}
HOLD_SECONDS = 300
DEFAULT_SCENARIO = "coding"
SCENARIO_FILE = pathlib.Path(__file__).resolve().parents[1] / "state/codex-failover-scenario.json"


def default_scenario():
    value = bench.read_document(SCENARIO_FILE).get("scenario")
    return value if isinstance(value, str) and value in SCENARIO_METRICS else DEFAULT_SCENARIO


def set_default_scenario(value):
    if not isinstance(value, str) or value not in SCENARIO_METRICS:
        raise ValueError("invalid_scenario")
    with tempfile.NamedTemporaryFile("w", dir=SCENARIO_FILE.parent, delete=False) as tmp:
        staged = pathlib.Path(tmp.name)
        try:
            json.dump({"scenario":value}, tmp)
            tmp.flush()
            staged.replace(SCENARIO_FILE)
        finally:
            staged.unlink(missing_ok=True)
    return {"ok": True, "scenario": value}


def catalogue():
    return bench.read_document(bench.HOME / ".codex/cc-switch-model-catalog.json")


def wire_name(model):
    if "/" in model or model.startswith("gpt-"):
        return model
    choices = {m["slug"] for m in catalogue().get("models", [])
               if m.get("visibility") in ("list","hide") and m.get("supported_in_api")
               and bench.canonical(m["slug"]) == model.lower()}
    return choices.pop() if len(choices) == 1 else model


def select_routes(policy, catalogue, studio_data, public, scenario, members, official_active):
    """Read the same scenario rows as the dashboard, then intersect exact effort, catalogue and allowed accounts."""
    metrics = {m["id"]: m for m in public.get("metrics", [])}
    metric_id = SCENARIO_METRICS[scenario]
    metric = metrics.get(metric_id)
    if not metric or not policy.get("enabled"):
        return {}
    scores = {}
    for profile in public.get("profiles", []):
        value = profile.get("scores", {}).get(metric_id)
        if profile.get("qualified") or type(value) not in (int, float):
            continue
        key = profile["model"], profile["effort"]
        scores[key] = value if scores.get(key, value) == value else None

    ladder = next((r for r in studio_data.get("failover_ladders", []) if r["dim_id"] == scenario), {})
    order = [n["id"] for k in ("primary", "backup", "safety_net") if (n := ladder.get(k))]
    grades = {m["id"]: m.get("dimensions", {}).get(scenario, {}).get("display_score")
              for m in studio_data.get("models", [])}
    configured = {}
    for row in catalogue.get("models", []):
        slug = row["slug"]
        # A saved thread can still request a former catalogue model. Only new targets must be visible.
        if row.get("visibility") not in ("list","hide") or not row.get("supported_in_api"):
            continue
        provider = next((p for p, prefix in members.items() if slug.startswith(f"ccs-{prefix}/")), None)
        if not provider and official_active and slug.startswith("gpt-") and "/" not in slug:
            provider = "codex-official"
        if provider:
            configured[slug] = (provider, bench.canonical(slug), row)
    targets = policy.get("targets", {})
    routes = {}
    for slug, (provider, source, row) in configured.items():
        source_grade = grades.get(source)
        if source_grade is None:
            continue
        for level in row.get("supported_reasoning_levels", []):
            effort = level.get("effort")
            source_public = scores.get((source, effort))
            if source_public is None:
                continue
            peers = []
            for wire, verified_efforts in targets.items():
                if wire not in configured or effort not in verified_efforts:
                    continue
                other, name, target = configured[wire]
                if target.get("visibility") != "list":
                    continue
                target_grade, target_public = grades.get(name), scores.get((name, effort))
                # The two GPT paths can share an account and cannot back each other up.
                if other == provider or name == source or (name.startswith("gpt-") and source.startswith("gpt-")):
                    continue
                if target_grade is None or target_public is None or abs(source_grade - target_grade) > studio.SAME_TIER_POINTS:
                    continue
                if effort not in {x.get("effort") for x in target.get("supported_reasoning_levels", [])}:
                    continue
                peers.append({"provider": other, "model": name, "wire_model": wire, "effort": effort,
                              "benchmark": metric["name"], "score": target_public, "source_score": source_public,
                              "scenario_score": target_grade, "source_scenario_score": source_grade,
                              "source": metric["url"], "scenario": scenario,
                              "context": target.get("context_window", 0), "modalities": target.get("input_modalities", [])})
            peers.sort(key=lambda r: (order.index(r["model"]) if r["model"] in order else len(order),
                                      -r["scenario_score"], -r["score"], r["wire_model"]))
            if peers:
                routes[slug, effort] = peers
    return routes


def policy_evidence():
    """An interactive refresh must not enroll new model settings or change transfer weights."""
    evidence = studio.work_benchmarks.read_archive()
    base = bench.snapshot(edition={"public": bench.read_document(bench.PUBLIC_PROFILES), "work": evidence})
    policy_weights = {
        "automation": {"automationbench-aa": 55, "aa-briefcase": 35, "gdp-pdf": 10},
        "quant": {"aa-finance-index": 40, "hle-diamond": 25, "terminal-bench-science": 20, "critpt-v2-hard": 15},
    }
    dimensions = tuple(
        {**d, "components": tuple({"metric": key, "weight": weight, "label": key}
                                  for key, weight in policy_weights[d["id"]].items())}
        if d["id"] in policy_weights else d for d in studio.STUDIO_DIMENSIONS
    )
    return base, studio.build_studio_snapshot(base["models"], base["public"], evidence, dimensions=dimensions, pinned_policy=True)


@functools.lru_cache(maxsize=12)
def _cached_routes(bucket, scenario, members, official_active):
    policy = bench.read_document(bench.PUBLIC_PROFILES.with_name("model-failover.json")).get("desktop", {})
    if not policy.get("enabled"):
        return {}
    base, view = policy_evidence()
    return select_routes(policy, catalogue(), view, base["public"], scenario, dict(members), official_active)


def routes(scenario, state, prefixes):
    stack = state.get("stack") or {}
    if not state.get("attached") or not stack.get("enabled") or state.get("mode") not in ("stack", "proxy"):
        return {}
    assigned = {provider: prefix for prefix, provider in (stack.get("keys") or {}).items()}
    members = tuple(sorted((p, assigned.get(p, prefixes[p])) for p in stack.get("members", []) if p in prefixes))
    return _cached_routes(int(time.time()) // 45, scenario, members, state.get("proxy_route") == "codex-official")


def fits_request(body, target):
    # The target tokenizer decides the length of the full history. Byte length would wrongly reject long chats.
    try:
        window = int(target.get("context") or 0)
        if not window or int(body.get("max_output_tokens") or 0) >= window:
            return False
    except (TypeError, ValueError):
        return False
    history = body.get("input")
    if not isinstance(history, list):
        return True
    return all("image" in (target.get("modalities") or []) for item in history
               for part in (item.get("content") or []) if isinstance(part, dict) and part.get("type") == "input_image")


def portable_body(body):
    """Carry client-owned history; an opaque pointer alone cannot reconstruct a conversation."""
    if (any(body.get(k) for k in ("previous_response_id", "conversation", "background", "prompt", "context_management"))
            or "messages" in body or "contents" in body or not isinstance(body.get("instructions", ""), str)):
        return None
    tools = body.get("tools") or []
    if not isinstance(tools, list) or any(not isinstance(t, dict) or t.get("type") not in SAFE_TOOLS for t in tools):
        return None
    inputs = body.get("input")
    if not isinstance(inputs, (str, list)) or not inputs:
        return None
    local_fields = {"prompt_cache_key", "prompt_cache_retention", "metadata", "client_metadata",
                    "user", "safety_identifier", "service_tier"}
    result = {k:v for k,v in body.items() if k not in local_fields}
    if isinstance(inputs, list):
        history, pending = [], {}
        for item in inputs:
            if not isinstance(item, dict):
                return None
            kind = item.get("type", "message")
            if kind == "reasoning":
                continue
            if kind == "message":
                if item.get("role") not in ("user", "assistant", "developer", "system"):
                    return None
                content = item.get("content")
                if not isinstance(content, (list, str)):
                    return None
                if isinstance(content, list) and any(not isinstance(p, dict) or p.get("file_id") or p.get("type") not in
                                                     ("input_text", "output_text", "input_image", "refusal") for p in content):
                    return None
            elif kind in CALL_TYPES:
                cid = item.get("call_id")
                if not isinstance(cid, str) or not cid or cid in pending:
                    return None
                pending[cid] = CALL_TYPES[kind]
            elif kind in CALL_TYPES.values():
                cid = item.get("call_id")
                if not isinstance(cid, str) or pending.pop(cid, None) != kind:
                    return None
                output = item.get("output")
                if isinstance(output, list) and any(not isinstance(p, dict) or p.get("file_id")
                        or p.get("type") not in {"input_text", "input_image", "output_text"} for p in output):
                    return None
            else:
                return None
            history.append({k:v for k,v in item.items() if k not in ("id", "encrypted_content", "status")})
        if pending or not history:
            return None
        result["input"] = history
    include = result.get("include")
    if include is not None:
        if not isinstance(include, list):
            return None
        result["include"] = [v for v in include if v != "reasoning.encrypted_content"]
    return result


def protected_replay(body):
    portable = portable_body(body)
    if portable is None:
        return None
    custom = (magpie_optimizer.load_config().get("privacy_masking") or {}).get("custom_words", [])
    config = {"privacy_masking": {"mask_secrets": True, "mask_personal": True, "mask_private_ip": True, "custom_words": custom}}
    # Only free text is redacted. A match inside a structural identifier requires staying on the original route.
    def protect(value, key=""):
        if isinstance(value, list):
            return [protect(item, key) for item in value]
        if isinstance(value, dict):
            return {k:protect(v,k) for k,v in value.items()}
        if not isinstance(value,str) or not value:
            return value
        masked = magpie_optimizer.mask_text(value, config, record=False)
        if not masked["count"]:
            return value
        if key not in {"text","instructions","input","output","description","content","arguments","refusal"}:
            raise ValueError("nonportable_private_value")
        return masked["masked"]
    return protect(portable)


def thread_key(headers, model, effort):
    sid = headers.get("session-id") or headers.get("session_id") or headers.get("x-codex-session-id")
    if not sid or len(sid)>200:
        return None
    return hashlib.sha256(sid.encode()).digest(), model, effort
