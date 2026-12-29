"""Record local Harness activity without persisting any hook content."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

RELATIVE_STATE = Path("Library/Application Support/DualMacAgents/harness-task-observer")
MAX_EVENT = 1024 * 1024
MAX_AGE = 1800
START = {"codex": "UserPromptSubmit", "claude": "UserPromptSubmit",
         "cursor": "beforeSubmitPrompt", "gemini": "BeforeAgent", "dsh": "running"}
END = {"codex": ("Stop", "Interrupt", "SessionEnd"), "claude": ("Stop", "StopFailure", "SessionEnd"),
       "cursor": ("stop", "sessionEnd"), "gemini": ("AfterAgent", "SessionEnd"), "dsh": ("idle",)}
WAIT = {"codex": "PermissionRequest", "claude": "PermissionRequest", "dsh": "approval/asked"}
REFRESH = {"codex": ("PreToolUse", "PostToolUse"), "claude": ("PreToolUse", "PostToolUse", "PostToolUseFailure"),
           "cursor": ("preToolUse", "postToolUse", "postToolUseFailure"),
           "gemini": ("BeforeTool", "AfterTool"), "dsh": ("approval/decided", "agent/pre-step")}
FILE_RE = re.compile(r"([a-z]+)-[0-9a-f]{24}\.json")


def _identifier(value):
    if isinstance(value, str) and 0 < len(value) <= 512:
        return hashlib.sha256(value.encode()).hexdigest()[:24]
    return None


def _processes():
    result = subprocess.run(["/bin/ps", "-ww", "-axo", "pid=,ppid=,lstart=,comm="],
                            capture_output=True, text=True, errors="replace",
                            env={"LC_ALL": "C"}, timeout=0.7, check=True)
    processes = {}
    for line in result.stdout.splitlines():
        parts = line.split(None, 7)
        if len(parts) == 8 and parts[0].isdigit() and parts[1].isdigit():
            pid, ppid = map(int, parts[:2])
            processes[pid] = (ppid, " ".join(parts[2:7]), parts[7])
    return processes


def _owner(app, processes, pid):
    for _ in range(16):
        row = processes.get(pid)
        if not row:
            return None
        parent, started, executable = row
        name = Path(executable).name.lower()
        if (app == "codex" and name in ("codex", "codex-app-server")
                or app == "claude" and (name == "claude" or "/claude/versions/" in executable)
                or app == "cursor" and (name.startswith("cursor") or "/Cursor.app/" in executable)
                or app == "gemini" and name in ("gemini", "node")
                or app == "dsh" and name in ("dsh", "node")):
            return {"pid": pid, "birth": started}
        pid = parent
    return None


def _read(path):
    try:
        if not path.is_symlink() and path.stat().st_size <= 1024:
            row = json.loads(path.read_bytes())
            if isinstance(row, dict):
                return row
    except (OSError, ValueError):
        pass
    return {}


def record(app, event, payload, home, processes, pid, now):
    if app not in START or not isinstance(payload, dict):
        return
    session = _identifier(payload.get("session_id") or payload.get("conversation_id") or payload.get("sessionId"))
    if not session:
        return
    generation = _identifier(payload.get("turn_id") or payload.get("generation_id") or payload.get("prompt_id"))
    owner = _owner(app, processes, pid)
    if not owner:
        return
    directory = home / RELATIVE_STATE
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.is_symlink():
        return
    path = directory / f"{app}-{session}.json"
    previous = _read(path)
    same_owner = all(previous.get(k) == v for k, v in owner.items())
    same_generation = not (generation and previous.get("generation") and previous["generation"] != generation)
    if event in END[app]:
        if same_owner and same_generation:
            path.unlink(missing_ok=True)
        return
    if event == START[app]:
        phase = "running"
    elif same_owner and same_generation and event == WAIT.get(app):
        phase = "waiting"
    elif same_owner and same_generation and event in REFRESH[app]:
        phase = "running"
    else:
        return
    row = {**owner, "generation": generation or (previous.get("generation") if same_owner else None),
           "at": now, "phase": phase}
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            json.dump(row, stream)
            stream.flush()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def read_tasks(home, now):
    """Return running and waiting counts. A stale or dead owner cannot light a node."""
    running, waiting = Counter(), Counter()
    try:
        files = list((home / RELATIVE_STATE).glob("*.json"))
        if not files:
            return running, waiting
        processes = _processes()
        for path in files[:1000]:
            match = FILE_RE.fullmatch(path.name)
            if not match or match[1] not in START:
                continue
            app = match[1]
            row = _read(path)
            if type(row.get("pid")) is not int or type(row.get("at")) not in (float, int):
                continue
            if not -5 <= now - row["at"] <= MAX_AGE:
                continue
            owner = _owner(app, processes, row["pid"])
            if owner != {"pid": row["pid"], "birth": row.get("birth")}:
                continue
            if row.get("phase") == "waiting":
                waiting[app] += 1
            elif row.get("phase") == "running":
                running[app] += 1
    except (OSError, subprocess.SubprocessError):
        pass
    return running, waiting


if __name__ == "__main__":
    # A monitoring failure must not block the Harness from continuing.
    try:
        app, event = sys.argv[1:]
        raw = sys.stdin.buffer.read(MAX_EVENT + 1)
        if len(raw) <= MAX_EVENT:
            payload = json.loads(raw)
            record(app, event, payload, Path.home(), _processes(), os.getppid(), time.time())
            if app == "codex" and event in ("UserPromptSubmit", "PreToolUse", "PostToolUse"):
                try:
                    guard_dir = str(Path.home() / ".codex" / "scripts")
                    if guard_dir not in sys.path:
                        sys.path.insert(0, guard_dir)
                    import gpt_quota_guard
                    stop_out = gpt_quota_guard.evaluate_hook_payload(event, payload)
                    if stop_out is not None:
                        print(json.dumps(stop_out, ensure_ascii=False))
                except Exception:
                    pass
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
