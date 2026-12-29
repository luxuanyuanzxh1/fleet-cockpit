#!/usr/bin/env python3
"""Run the same synthetic suite on the connected roster. Default resumes without re-billing completed rows."""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import fcntl
import hashlib
import json
import os
import pathlib
import re
import sqlite3
import sys
import threading
import time
from contextlib import closing
from urllib.parse import urlsplit

import requests

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))
import model_benchmarks as bench
import model_evaluation as evaluation
from gateway_proxy_engine import _extract_provider_endpoint

OFFICIAL = "https://chatgpt.com/backend-api/codex"
HOSTS = {"deepseek": "api.deepseek.com", "zhipu": "open.bigmodel.cn", "kimi": "api.moonshot.cn",
         "mimo": "api.xiaomimimo.com", "minimax": "api.minimaxi.com", "dashscope": "dashscope.aliyuncs.com"}
ALLOWED_MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/+-]{0,99}")
BYTE_LIMIT = 1024 * 1024
DEADLINE = 150
OUTPUT_LIMIT = 8192


def now():
    return dt.datetime.now(bench.SHANGHAI).isoformat(timespec="seconds")


def routes(wanted):
    result = {}
    with closing(sqlite3.connect(f"{bench.DATABASE.as_uri()}?mode=ro", uri=True)) as db:
        for app, pid, cfg, meta, entries in bench.providers(db):
            if app != "codex" or pid not in {*HOSTS, "fandai", "codex-official"}:
                continue
            base, key = _extract_provider_endpoint(json.dumps(cfg))
            headers = {}
            if pid == "codex-official":
                base = OFFICIAL
                auth = cfg.get("auth") or {}
                tokens = auth.get("tokens") or {}
                local = bench.read_document(bench.HOME / ".codex/auth.json")
                live = local.get("tokens") or {}
                if live.get("account_id") and live.get("account_id") == tokens.get("account_id") and live.get("access_token"):
                    tokens = live
                key = tokens.get("access_token") if auth.get("auth_mode") == "chatgpt" else None
                if tokens.get("account_id"):
                    headers["ChatGPT-Account-Id"] = tokens["account_id"]
                headers.update({"originator": "codex_cli_rs", "OpenAI-Beta": "responses=experimental"})
            parts = urlsplit(base)
            direct = parts.scheme == "https" and parts.hostname == HOSTS.get(pid) and pid in HOSTS and parts.port in (None, 443)
            relay = pid == "fandai" and (parts.scheme, parts.hostname, parts.port, parts.path) == ("http", "127.0.0.1", 21002, "/agy/v1")
            if parts.username or parts.password or parts.query or parts.fragment or not (direct or relay or pid == "codex-official"):
                continue
            for item in entries:
                wire = item.get("model", "")
                model = bench.canonical(wire)
                if model not in wanted:
                    continue
                efforts = [v.get("effort") if isinstance(v, dict) else v for v in item.get("reasoningLevels", [])]
                effort = next((v for v in ("high", "medium", "low", "none", "max", "xhigh") if v in efforts), None)
                if effort:
                    result[model] = (pid, wire, effort, base, {"Authorization": "Bearer " + key, **headers} if key else {})
    return result


def failure(status, raw):
    detail = raw.lower()
    if status == 401:
        return "authentication"
    if status == 402 or any(s in detail for s in ("insufficient_quota", "insufficient balance", "insufficient_balance",
                                                 "余额不足", "额度用尽", "quota exceeded", "quota_exhausted", "quota exhausted")):
        return "quota"
    if status == 429:
        return "rate_limit"
    if status in (408, 504):
        return "timeout"
    if any(s in detail for s in ("model_not_found", "model not found", "model does not exist", "model is not available", "model is not supported", "model_not_supported", "模型不存在", "无权访问该模型", "没有权限访问", "model access")):
        return "model_unavailable"
    if status == 403:
        return "forbidden"
    if status in (404, 405, 501):
        return "endpoint"
    if status == 400 and any(s in detail for s in ("not supported for this endpoint", "use the responses api", "only supports the responses", "not supported in the v1/chat", "does not support chat completions")):
        return "endpoint"
    if status in (400, 422):
        return "parameters"
    return "upstream" if status >= 500 else "rejected"


def unpack(obj, protocol, deltas=""):
    if not isinstance(obj, dict):
        return {}, "", "invalid_response"
    if protocol == "responses":
        if obj.get("status") != "completed":
            return obj, "", "incomplete" if obj.get("status") == "incomplete" else "upstream"
        parts = [part.get("text", "") for item in obj.get("output", []) if item.get("type") == "message"
                 for part in item.get("content", []) if part.get("type") == "output_text"]
        return obj, "".join(parts) or deltas, ""
    choices = obj.get("choices") or []
    if not choices:
        return obj, "", "invalid_response"
    choice = choices[0]
    if choice.get("finish_reason") != "stop":
        return obj, "", "incomplete"
    content = (choice.get("message") or {}).get("content")
    return obj, content if isinstance(content, str) else "", ""


def receive(response, protocol, started, expected_stream=False, deadline=DEADLINE):
    media = response.headers.get("Content-Type", "").lower()
    if "text/event-stream" not in media and not (expected_stream and "json" not in media):
        data = bytearray()
        for part in response.iter_content(8192):
            data.extend(part)
            if len(data) > BYTE_LIMIT or time.monotonic() - started > deadline:
                return {}, "", "incomplete"
        return unpack(json.loads(data), protocol)
    size = 0
    deltas = []
    chat = {"choices": [{"message": {}, "finish_reason": None}]}
    for line in response.iter_lines():
        size += len(line) + 1
        if size > BYTE_LIMIT or time.monotonic() - started > deadline:
            return {}, "", "incomplete"
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            if protocol == "chat":
                chat["choices"][0]["message"]["content"] = "".join(deltas)
                return unpack(chat, protocol)
            break
        obj = json.loads(data)
        if protocol == "chat":
            if obj.get("error"):
                return {}, "", "upstream"
            if obj.get("model"):
                if chat.get("model", obj["model"]) != obj["model"]:
                    return {}, "", "identity"
                chat["model"] = obj["model"]
            if obj.get("usage"):
                chat["usage"] = obj["usage"]
            for choice in obj.get("choices") or []:
                if choice.get("index", 0) != 0:
                    continue
                deltas.append((choice.get("delta") or {}).get("content") or "")
                if choice.get("finish_reason"):
                    chat["choices"][0]["finish_reason"] = choice["finish_reason"]
            continue
        event = obj.get("type")
        if event == "response.output_text.delta":
            deltas.append(obj.get("delta", ""))
        elif event in ("response.completed", "response.incomplete", "response.failed"):
            return unpack(obj.get("response") or {}, protocol, "".join(deltas))
        elif event == "error":
            return {}, "", failure(int(obj.get("status") or 500), str(obj.get("error") or obj.get("code") or ""))
    return {}, "", "incomplete"


def dispatch(pid, wire, effort, url, headers, protocol, prompt, spec, output_limit, deadline):
    stream = pid == "codex-official" or pid == "dashscope" and protocol == "chat"
    if protocol == "responses":
        data = {"model": wire, "reasoning": {"effort": effort}, "input": [{"role": "user", "content": prompt}],
                "instructions": "Answer the supplied synthetic evaluation.", "stream": stream, "store": False}
        if not stream:
            data["max_output_tokens"] = output_limit
    else:
        data = {"model": wire, "messages": [{"role": "user", "content": prompt}],
                "reasoning_effort": effort, "max_tokens": output_limit, "stream": stream}
        if pid in ("deepseek", "fandai"):
            data["thinking"] = {"type": "enabled"}
        elif pid == "dashscope":
            data["enable_thinking"] = True
        elif pid == "minimax":
            data["reasoning_split"] = True
    started = time.monotonic()
    receipt = {"at": now(), "protocol": protocol, "http": None, "deadline_s": deadline}
    if not stream or protocol == "chat":
        receipt["output_limit"] = output_limit
    answer = {"status": "connection"}
    try:
        with requests.post(url, headers=headers, json=data, timeout=(8, deadline), stream=True, allow_redirects=False) as res:
            receipt["http"] = res.status_code
            delay = res.headers.get("Retry-After", "")
            if re.fullmatch(r"[0-9]{1,7}", delay):
                receipt["retry_after_seconds"] = int(delay)
            if not 200 <= res.status_code < 300:
                raw = next(res.iter_content(8192), b"").decode("utf-8", "replace")
                answer["status"] = failure(res.status_code, raw)
                # Retain numeric vendor error codes only. Messages and credentials stay out of the report.
                err = bench.object_json(raw).get("error") or {}
                code = str(err.get("code", "")) if isinstance(err, dict) else ""
                if re.fullmatch(r"[0-9]{2,9}", code):
                    receipt["vendor_code"] = code
            else:
                obj, content, error = receive(res, protocol, started, stream, deadline)
                returned = obj.get("model")
                reasoning = obj.get("reasoning") or {}
                echoed = reasoning.get("effort") if isinstance(reasoning, dict) else None
                if echoed in ("none", "low", "medium", "high", "xhigh", "max", "ultra"):
                    receipt["reported_effort"] = echoed
                if isinstance(returned, str) and ALLOWED_MODEL.fullmatch(returned):
                    answer["returned_model"] = returned
                usage = obj.get("usage") or {}
                for name, keys in (("input_tokens", ("input_tokens", "prompt_tokens")), ("output_tokens", ("output_tokens", "completion_tokens"))):
                    for k in keys:
                        if type(usage.get(k)) is int:
                            receipt[name] = usage[k]
                            break
                if error:
                    answer["status"] = error
                elif not isinstance(returned, str) or not re.fullmatch(re.escape(wire) + r"(?:-\d{4}-\d{2}-\d{2})?", returned, re.I):
                    answer["status"] = "identity"
                elif receipt.get("reported_effort", effort) != effort:
                    answer["status"] = "effort_mismatch"
                else:
                    answer.update(evaluation.grade(spec, content))
                    answer["identity_verified"] = True
    except (requests.Timeout, TimeoutError):
        answer["status"] = "timeout"
    except requests.RequestException:
        answer["status"] = "connection"
    except (TypeError, ValueError, AttributeError, KeyError):
        answer["status"] = "invalid_response"
    receipt["status"] = answer["status"]
    receipt["ms"] = round(1000 * (time.monotonic() - started))
    return answer, receipt


def evaluate(model, route, spec, prompt, output_limit=OUTPUT_LIMIT, deadline=DEADLINE):
    row = {"model": model, "at": now(), "attempts": []}
    if not route:
        return {**row, "status": "no_route"}
    pid, wire, effort, base, headers = route
    row.update(provider=pid, wire_model=wire, effort=effort)
    if not headers:
        return {**row, "status": "authentication"}
    chat_url = base + "/chat/completions"
    if pid == "zhipu":
        chat_url = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
    options = [("chat", chat_url), ("responses", base + "/responses")]
    if pid in ("codex-official", "zhipu"):
        options.reverse()
    if pid in ("fandai", "codex-official"):
        options = options[:1]
    for protocol, url in options:
        answer, receipt = dispatch(pid, wire, effort, url, headers, protocol, prompt, spec, output_limit, deadline)
        row["attempts"].append(receipt)
        if answer["status"] != "endpoint":
            break
    return {**row, **answer}


def save(path, data):
    data["updated_at"] = now()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    os.replace(tmp, path)


def run_sections(spec, digest, selected, available, retry, extended=False):
    original = bench.read_document(evaluation.REPORT)
    if original.get("suite_digest") != digest:
        return
    path = evaluation.SECTIONS
    output = bench.read_document(path)
    if output and output.get("suite_digest") != digest:
        archive = path.with_name("text-sections-" + str(output.get("suite_digest", ""))[:12] + ".json")
        if not archive.exists():
            archive.write_bytes(path.read_bytes())
        output = {}
    output["suite_digest"] = digest
    batches = output.setdefault("results", {})
    recoverable = {"partial", "invalid_answer", "incomplete", "timeout", "connection", "invalid_response"}
    pending = [m for m in sorted(selected) if m in available and original.get("results", {}).get(m, {}).get("status") in recoverable]
    # Interleave suppliers so one slow service cannot occupy the entire worker pool.
    providers = {}
    for m in pending:
        providers.setdefault(available[m][0], []).append(m)
    order = [group[i] for i in range(max(map(len, providers.values()), default=0)) for group in providers.values() if i < len(group)]
    write_lock = threading.Lock()
    gates = {pid: threading.Semaphore(2) for pid in providers}
    stop = {"rate_limit", "quota", "authentication", "forbidden", "model_unavailable", "identity", "effort_mismatch"}
    def record(m, key, result):
        with write_lock:
            batches.setdefault(m, {})[key] = result
            save(path, output)
        print(m, key, result["status"], result.get("overall"), flush=True)

    def run_model(m):
        with gates[available[m][0]]:
            for dimension in reversed(spec["dimensions"]):
                key = dimension["id"]
                prev = batches.get(m, {}).get(key) or {}
                if prev and (not retry or prev["status"] not in recoverable):
                    continue
                if not prev and (original["results"][m].get("scores", {}).get(key) or {}).get("score") is not None:
                    continue
                if prev:
                    # Each unresolved question can receive one individually bounded submission.
                    known = dict(prev.get("marks") or {}) if prev.get("identity_verified") else {}
                    history = list(prev.get("attempts") or [])
                    samples = dimension["items"]
                    for item in samples:
                        question = item[0]
                        previous = [a for a in history if a.get("question") == question]
                        if known.get(question) is not None:
                            continue
                        if extended and (not previous or previous[-1]["status"] not in recoverable):
                            continue
                        if previous and (not extended or any(a.get("extended") for a in previous)):
                            continue
                        subset = {**spec, "dimensions": [{**dimension, "items": [item]}]}
                        prompt = evaluation.question_text(subset)
                        if extended:
                            prompt += '\n请仅提交这个结构的最终答案：' + json.dumps({question:"答案"},ensure_ascii=False)
                        one = evaluate(m, available[m], subset, prompt, 16384 if extended else OUTPUT_LIMIT,
                                       260 if extended else DEADLINE)
                        for a in one["attempts"]:
                            a.update(section=key, question=question, extended=extended)
                        history.extend(one["attempts"])
                        if one.get("identity_verified") and one.get("marks"):
                            known.update(one["marks"])
                        valid = {k: known.get(k) for k, _, _ in samples}
                        n = sum(v is not None for v in valid.values())
                        correct = sum(v is True for v in valid.values())
                        result = {**prev, "at": one["at"], "attempts": list(history)}
                        if n:
                            percent = round(100 * correct / len(samples), 1) if n == len(samples) else None
                            result.update(status="scored" if n == len(samples) else "partial", marks=valid,
                                          identity_verified=True, returned_model=one.get("returned_model") if one.get("identity_verified") else prev["returned_model"],
                                          overall=percent, scores={key: {"count": len(samples), "answered": n, "correct": correct, "score": percent}})
                        else:
                            result["status"] = one["status"]
                        record(m, key, result)
                        prev = result
                        if one["status"] in stop:
                            return
                    continue
                if extended:
                    continue
                subset = {**spec, "dimensions": [dimension]}
                result = evaluate(m, available[m], subset, evaluation.question_text(subset))
                for attempt in result["attempts"]:
                    attempt["section"] = key
                record(m, key, result)
                if result["status"] in stop:
                    break
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(run_model, order))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retry", action="store_true", help="Retry unsuccessful rows once for this invocation")
    parser.add_argument("--model", action="append", default=[], help="Limit the pass to this exact configured model")
    parser.add_argument("--sections", action="store_true", help="Recover unfinished answer sheets in separate dimension-sized requests")
    parser.add_argument("--extended", action="store_true", help="Give only failed individual questions one longer submission")
    args = parser.parse_args()
    if args.extended and not (args.sections and args.retry):
        parser.error("--extended requires --sections --retry")
    spec, info = evaluation.suite_info()
    path = evaluation.REPORT
    path.parent.mkdir(exist_ok=True)
    lock_name = ".text-evaluation-sections.lock" if args.sections else ".text-evaluation.lock"
    with (path.parent / lock_name).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(2, "An evaluation is already in progress.\n")
        model_rows = bench.snapshot()["models"]
        roster = evaluation.configured(model_rows)
        selected = {bench.canonical(m) for m in args.model} or set(roster)
        if selected - roster.keys():
            parser.error("model absent from the configured roster")
        available = routes(roster)
        if args.sections:
            return run_sections(spec, info["digest"], selected, available, args.retry, args.extended)
        saved = bench.read_document(path)
        if saved and saved.get("suite_digest") != info["digest"]:
            # Preserve old measurements if the answer key or any question changes.
            archive = path.with_name("text-evaluation-" + str(saved.get("suite_digest", ""))[:12] + ".json")
            if not archive.exists():
                archive.write_bytes(path.read_bytes())
            saved = {}
        prompt = evaluation.question_text(spec)
        saved.update(suite_digest=info["digest"], prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(), version=info["version"])
        rows = saved.setdefault("results", {})
        recovered = {r["model"] for r in evaluation.snapshot(model_rows)["results"] if r["status"] == "scored"}
        pending = []
        for m in sorted(selected):
            if m in recovered:
                continue
            existing = rows.get(m) or {}
            earliest = evaluation.retry_after(existing)
            if earliest and earliest > dt.datetime.now(bench.SHANGHAI):
                print(m, "cooldown until", earliest.isoformat(timespec="minutes"), flush=True)
                continue
            if not existing or args.retry and existing["status"] != "scored":
                pending.append(m)
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            jobs = {pool.submit(evaluate, m, available.get(m), spec, prompt): m for m in pending}
            for future in concurrent.futures.as_completed(jobs):
                m = jobs[future]
                row = future.result()
                row["attempts"] = (rows.get(m, {}).get("attempts") or []) + row["attempts"]
                rows[m] = row
                save(path, saved)
                print(m, row["status"], row.get("overall"), flush=True)

if __name__ == "__main__":
    main()
