#!/usr/bin/env python3
"""Cross-Agent Concurrent Task & File-Lease Conflict Guard.

Prevents multiple AI agents (Codex, DeepSeek Harness / DSH, WorkBuddy, Claude Code,
Hermes) from concurrently modifying the same files or overlapping project directories
inside `$FLEET_WORKSPACE` or target repos.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import pathlib
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

WORKSPACE_ROOT = pathlib.Path(
    os.environ.get("FLEET_WORKSPACE", str(pathlib.Path.home() / "Desktop" / "Workspace"))
).expanduser()
STATE_DIR = WORKSPACE_ROOT / ".workspace-local"
LEASES_FILE = STATE_DIR / "agent_leases.json"
LOCK_FILE = STATE_DIR / "agent_leases.lock"
WORKTREE_ROOT = STATE_DIR / "agent-worktrees"

DEFAULT_TTL_SEC = 900
MAX_TTL_SEC = 7200


def _now_ts() -> float:
    return time.time()


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).isoformat(timespec="seconds")


def _norm_agent(agent: str) -> str:
    raw = str(agent or "").strip().lower()
    aliases = {
        "deepseek-harness": "dsh",
        "dsh-fleet-cockpit": "dsh",
        "fleet-cockpit-dsh": "dsh",
        "codex-quant-hub": "codex",
        "claude-code": "claude",
        "codebuddy": "workbuddy",
    }
    return aliases.get(raw, raw or "unknown")


def _canon_path(raw_path: str) -> str:
    s = str(raw_path or "").strip()
    if not s:
        return ""
    p = pathlib.Path(s).expanduser()
    if not p.is_absolute():
        p = WORKSPACE_ROOT / p
    try:
        return str(p.resolve())
    except OSError:
        return os.path.abspath(str(p))


def _paths_overlap(a_str: str, b_str: str) -> bool:
    if not a_str or not b_str:
        return False
    a = pathlib.Path(a_str)
    b = pathlib.Path(b_str)
    if a == b:
        return True
    try:
        if a.is_relative_to(b) or b.is_relative_to(a):
            return True
    except AttributeError:
        sa, sb = str(a).rstrip("/") + "/", str(b).rstrip("/") + "/"
        if sa.startswith(sb) or sb.startswith(sa):
            return True
    return False


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 1:
        return True
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return True


@contextmanager
def _locked_store(
    leases_file: pathlib.Path | None = None,
) -> Iterator[dict[str, Any]]:
    lf = leases_file or LEASES_FILE
    lf.parent.mkdir(parents=True, exist_ok=True)
    lk = lf.with_suffix(".lock")
    with lk.open("a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            data: dict[str, Any] = {"leases": [], "history": []}
            if lf.is_file():
                try:
                    loaded = json.loads(lf.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        data["leases"] = list(loaded.get("leases") or [])
                        data["history"] = list(loaded.get("history") or [])
                except Exception:
                    pass
            now = _now_ts()
            active: list[dict[str, Any]] = []
            expired: list[dict[str, Any]] = []
            for item in data["leases"]:
                if not isinstance(item, dict):
                    continue
                exp = float(item.get("expires_at_ts") or 0)
                pid = item.get("pid")
                host = str(item.get("host") or "book")
                dead_local = (host == "book") and isinstance(pid, int) and pid > 1 and not _pid_alive(pid)
                if exp <= now or dead_local:
                    item["released_at"] = _iso(now)
                    item["release_reason"] = "dead_pid" if dead_local else "expired"
                    expired.append(item)
                else:
                    active.append(item)
            data["leases"] = active
            if expired:
                data["history"] = (data["history"] + expired)[-80:]
            yield data
            tmp = lf.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, lf)
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def _find_conflicts(
    leases: list[dict[str, Any]],
    *,
    agent: str,
    canon_paths: list[str],
    task_id: str = "",
    worktree_path: str = "",
) -> list[dict[str, Any]]:
    req_agent = _norm_agent(agent)
    req_wt = _canon_path(worktree_path) if worktree_path else ""
    conflicts: list[dict[str, Any]] = []
    for item in leases:
        holder = _norm_agent(str(item.get("agent") or ""))
        holder_task = str(item.get("task_id") or "")
        holder_wt = _canon_path(str(item.get("worktree_path") or "")) if item.get("worktree_path") else ""
        if holder == req_agent and (not task_id or not holder_task or holder_task == task_id):
            continue
        if req_wt != holder_wt:
            continue
        overlap_pairs: list[tuple[str, str]] = []
        for p in canon_paths:
            for hp in item.get("paths") or []:
                if _paths_overlap(p, str(hp)):
                    overlap_pairs.append((p, str(hp)))
        if overlap_pairs:
            conflicts.append({
                "lease_id": item.get("lease_id"),
                "holder_agent": holder,
                "holder_task_id": holder_task,
                "holder_pid": item.get("pid"),
                "holder_note": item.get("note") or "",
                "expires_at": item.get("expires_at"),
                "overlaps": [{"requested": a, "held": b} for a, b in overlap_pairs[:6]],
            })
    return conflicts


def check_conflict(
    agent: str,
    paths: list[str],
    *,
    task_id: str = "",
    worktree_path: str = "",
    leases_file: pathlib.Path | None = None,
) -> dict[str, Any]:
    canon_paths = [c for c in (_canon_path(p) for p in paths) if c]
    if not canon_paths:
        return {"ok": True, "conflict": False, "conflicts": []}
    with _locked_store(leases_file) as data:
        conflicts = _find_conflicts(
            data["leases"],
            agent=agent,
            canon_paths=canon_paths,
            task_id=task_id,
            worktree_path=worktree_path,
        )
    return {
        "ok": not conflicts,
        "conflict": bool(conflicts),
        "agent": _norm_agent(agent),
        "paths": canon_paths,
        "conflicts": conflicts,
    }


def acquire_lease(
    agent: str,
    paths: list[str],
    *,
    task_id: str = "",
    scope: str = "write",
    ttl_sec: int = DEFAULT_TTL_SEC,
    pid: int | None = None,
    host: str = "book",
    worktree_path: str = "",
    note: str = "",
    leases_file: pathlib.Path | None = None,
) -> dict[str, Any]:
    req_agent = _norm_agent(agent)
    canon_paths = [c for c in (_canon_path(p) for p in paths) if c]
    if not canon_paths:
        return {"ok": False, "reason": "empty_paths"}
    ttl = max(10, min(int(ttl_sec or DEFAULT_TTL_SEC), MAX_TTL_SEC))
    now = _now_ts()
    with _locked_store(leases_file) as data:
        conflicts = _find_conflicts(
            data["leases"],
            agent=req_agent,
            canon_paths=canon_paths,
            task_id=task_id,
            worktree_path=worktree_path,
        )
        if conflicts:
            first = conflicts[0]
            return {
                "ok": False,
                "conflict": True,
                "reason": "agent_write_conflict",
                "agent": req_agent,
                "conflicts": conflicts,
                "summary": (
                    f"路径冲突：当前正由 {first['holder_agent']}"
                    + (f"（任务 {first['holder_task_id']}）" if first.get("holder_task_id") else "")
                    + " 占用写入，为避免多 Agent 同时改同一文件打架已拦截。"
                ),
                "resolution_options": ["wait_or_queue", "isolate_worktree"],
            }
        lease_id = f"L-{dt.datetime.now().strftime('%H%M%S')}-{uuid.uuid4().hex[:6]}"
        lease = {
            "lease_id": lease_id,
            "agent": req_agent,
            "task_id": str(task_id or ""),
            "scope": str(scope or "write"),
            "paths": canon_paths,
            "pid": int(pid) if isinstance(pid, int) and pid > 1 else None,
            "host": str(host or "book"),
            "worktree_path": _canon_path(worktree_path) if worktree_path else "",
            "note": str(note or "")[:200],
            "acquired_at": _iso(now),
            "acquired_at_ts": now,
            "expires_at": _iso(now + ttl),
            "expires_at_ts": now + ttl,
        }
        data["leases"].append(lease)
        return {"ok": True, "conflict": False, "lease": lease}


def release_lease(
    lease_id: str = "",
    *,
    task_id: str = "",
    agent: str = "",
    force: bool = False,
    leases_file: pathlib.Path | None = None,
) -> dict[str, Any]:
    req_agent = _norm_agent(agent) if agent else ""
    now = _now_ts()
    removed: list[dict[str, Any]] = []
    with _locked_store(leases_file) as data:
        kept: list[dict[str, Any]] = []
        for item in data["leases"]:
            match_id = bool(lease_id and item.get("lease_id") == lease_id)
            match_task = bool(task_id and item.get("task_id") == task_id)
            match_agent = bool(not lease_id and not task_id and req_agent and item.get("agent") == req_agent)
            if match_id or match_task or match_agent:
                if force or not req_agent or item.get("agent") == req_agent:
                    item["released_at"] = _iso(now)
                    item["release_reason"] = "force_released" if force else "released"
                    removed.append(item)
                    continue
            kept.append(item)
        data["leases"] = kept
        if removed:
            data["history"] = (data["history"] + removed)[-80:]
    return {"ok": True, "released_count": len(removed), "released": removed}


def get_locks_status(leases_file: pathlib.Path | None = None) -> dict[str, Any]:
    with _locked_store(leases_file) as data:
        leases = list(data["leases"])
        history = list(data["history"])[-20:]
    return {
        "ok": True,
        "active_count": len(leases),
        "leases": leases,
        "recent_history": list(reversed(history)),
        "policy": {
            "rule_source": str(WORKSPACE_ROOT / "AGENTS.md"),
            "default_ttl_sec": DEFAULT_TTL_SEC,
            "strategy": "写入前强制查锁抢占 + 重叠路径自动排队或 Git Worktree 隔离",
        },
    }


def find_git_root(target_path: str) -> pathlib.Path | None:
    p = pathlib.Path(_canon_path(target_path))
    cur = p if p.is_dir() else p.parent
    for candidate in (cur, *cur.parents):
        if (candidate / ".git").exists():
            return candidate
        if candidate == WORKSPACE_ROOT.parent:
            break
    return None


def create_isolated_worktree(repo_root: pathlib.Path, task_id: str, agent: str) -> dict[str, Any]:
    safe_id = "".join(ch for ch in f"{_norm_agent(agent)}-{task_id}" if ch.isalnum() or ch in "-_")[:48]
    wt_dir = WORKTREE_ROOT / safe_id
    WORKTREE_ROOT.mkdir(parents=True, exist_ok=True)
    if wt_dir.exists():
        return {"ok": True, "worktree_path": str(wt_dir), "reused": True}
    cp = subprocess.run(
        ["git", "-C", str(repo_root), "worktree", "add", "--detach", str(wt_dir), "HEAD"],
        capture_output=True, text=True, timeout=20,
    )
    if cp.returncode != 0:
        return {"ok": False, "reason": "git_worktree_failed", "detail": (cp.stderr or cp.stdout or "")[:240]}
    return {"ok": True, "worktree_path": str(wt_dir), "repo_root": str(repo_root)}


def main() -> int:
    ap = argparse.ArgumentParser(description="多 Agent 并发任务与文件写锁护栏")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status")

    p_chk = sub.add_parser("check")
    p_chk.add_argument("--agent", required=True)
    p_chk.add_argument("--task-id", default="")
    p_chk.add_argument("--worktree", default="")
    p_chk.add_argument("paths", nargs="+")

    p_acq = sub.add_parser("acquire")
    p_acq.add_argument("--agent", required=True)
    p_acq.add_argument("--task-id", default="")
    p_acq.add_argument("--ttl", type=int, default=DEFAULT_TTL_SEC)
    p_acq.add_argument("--pid", type=int, default=0)
    p_acq.add_argument("--worktree", default="")
    p_acq.add_argument("--note", default="")
    p_acq.add_argument("paths", nargs="+")

    p_rel = sub.add_parser("release")
    p_rel.add_argument("--lease-id", default="")
    p_rel.add_argument("--task-id", default="")
    p_rel.add_argument("--agent", default="")
    p_rel.add_argument("--force", action="store_true")

    args = ap.parse_args()
    if args.cmd == "status":
        res = get_locks_status()
    elif args.cmd == "check":
        res = check_conflict(args.agent, args.paths, task_id=args.task_id, worktree_path=args.worktree)
    elif args.cmd == "acquire":
        res = acquire_lease(
            args.agent, args.paths, task_id=args.task_id, ttl_sec=args.ttl,
            pid=args.pid or None, worktree_path=args.worktree, note=args.note,
        )
    else:
        res = release_lease(args.lease_id, task_id=args.task_id, agent=args.agent, force=args.force)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
