#!/usr/bin/env python3
"""DeepSeek Harness (DSH) Isolated Profile & Control Plane Runtime for Fleet Cockpit.

Maintains a dedicated `~/.dsh/profiles/fleet-cockpit` profile completely isolated from
`~/.dsh/profiles/quant` (Quant Workbench), wired with the native Cordis plugin
`integrations/dsh-fleet-cockpit/index.mjs` that gives DeepSeek Harness full read,
control, and self-modification tools across the entire Fleet Cockpit.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
PLUGIN_ENTRY = ROOT / "integrations/dsh-fleet-cockpit/index.mjs"
CLIENT_ENTRY = ROOT / "integrations/dsh-fleet-cockpit/client.js"
DSH_BIN = pathlib.Path.home() / ".local/bin/dsh"
DSH_HOME = pathlib.Path.home() / ".dsh"
PROFILE_NAME = "fleet-cockpit"
PROFILE_DIR = DSH_HOME / "profiles" / PROFILE_NAME
WEB_PROFILE_NAME = "fleet-cockpit-web"
WEB_PROFILE_DIR = DSH_HOME / "profiles" / WEB_PROFILE_NAME
FLEET_DATA_DIR = DSH_HOME / "fleet-cockpit-data"
WEB_HOST = "127.0.0.1"
WEB_PORT = 20003
WEB_URL = f"http://{WEB_HOST}:{WEB_PORT}"
WEB_LOG_DIR = pathlib.Path.home() / "Library/Application Support/DualMacAgents"
WEB_STDOUT_LOG = WEB_LOG_DIR / "dsh-fleet-cockpit.stdout.log"
WEB_STDERR_LOG = WEB_LOG_DIR / "dsh-fleet-cockpit.stderr.log"
HISTORY_FILE = ROOT / "state/dsh_control_history.json"

_HISTORY_ISOLATION_SNIPPET = (
    "- id: session-persistence-jsonl\n"
    "  config:\n"
    "    root: !!js dshHomePath('fleet-cockpit-data', 'sessions')\n"
    "- id: storage-json\n"
    "  config:\n"
    "    root: !!js dshHomePath('fleet-cockpit-data', 'storages')\n"
    "- id: attachment-local\n"
    "  config:\n"
    "    dshHome: !!js dshHomePath('fleet-cockpit-data')\n"
)


def _is_profile_history_isolated(profile_dir: pathlib.Path) -> bool:
    patch_file = profile_dir / "cordis.patch.yml"
    if not patch_file.is_file():
        return False
    text = patch_file.read_text(encoding="utf-8", errors="ignore")
    return (
        "dshHomePath('fleet-cockpit-data', 'sessions')" in text
        and "dshHomePath('fleet-cockpit-data', 'storages')" in text
        and "dshHomePath('fleet-cockpit-data')" in text
    )


def ensure_profile_history_isolated(profile_dir: pathlib.Path) -> bool:
    patch_file = profile_dir / "cordis.patch.yml"
    if not patch_file.is_file():
        return False
    if _is_profile_history_isolated(profile_dir):
        return True
    text = patch_file.read_text(encoding="utf-8")
    if text and not text.endswith("\n"):
        text += "\n"
    patch_file.write_text(text + _HISTORY_ISOLATION_SNIPPET, encoding="utf-8")
    return True

_RUN_LOCK = threading.Lock()
_WEB_TOKEN_RE = re.compile(r"dsh web:\s*(http://127\.0\.0\.1:\d+/\?token=[A-Za-z0-9_=-]+)")


def _read_local_launch_url() -> str:
    if not WEB_STDOUT_LOG.is_file():
        return WEB_URL
    try:
        text = WEB_STDOUT_LOG.read_text(encoding="utf-8", errors="ignore")
        matches = _WEB_TOKEN_RE.findall(text)
        if matches:
            return matches[-1]
    except Exception:
        pass
    return WEB_URL


def _is_web_listening() -> bool:
    try:
        with socket.create_connection((WEB_HOST, WEB_PORT), timeout=0.6):
            return True
    except OSError:
        return False


def _web_http_ready() -> bool:
    if not _is_web_listening():
        return False
    try:
        req = urllib.request.Request(WEB_URL, method="GET")
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            return 200 <= int(resp.status) < 400
    except Exception:
        return _is_web_listening()


def _load_history() -> list[dict[str, Any]]:
    if HISTORY_FILE.is_file():
        try:
            data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data[-20:]
        except Exception:
            pass
    return []


def _append_history(item: dict[str, Any]) -> None:
    rows = _load_history()
    rows.append(item)
    HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    HISTORY_FILE.write_text(json.dumps(rows[-20:], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def get_dsh_status() -> dict[str, Any]:
    dsh_bin = str(DSH_BIN) if DSH_BIN.is_file() else (shutil.which("dsh") or "")
    profile_ready = (PROFILE_DIR / "package.json").is_file() and (PROFILE_DIR / "cordis.patch.yml").is_file()
    web_profile_ready = (WEB_PROFILE_DIR / "package.json").is_file() and (WEB_PROFILE_DIR / "cordis.patch.yml").is_file()
    history_isolated = _is_profile_history_isolated(PROFILE_DIR) and _is_profile_history_isolated(WEB_PROFILE_DIR)
    quant_isolated = (DSH_HOME / "profiles/quant").is_dir() and PROFILE_DIR != (DSH_HOME / "profiles/quant") and history_isolated
    return {
        "ok": True,
        "dsh_installed": bool(dsh_bin),
        "dsh_bin": dsh_bin,
        "profile": PROFILE_NAME,
        "profile_dir": str(PROFILE_DIR),
        "profile_ready": profile_ready,
        "web_profile": WEB_PROFILE_NAME,
        "web_profile_ready": web_profile_ready,
        "web_running": _web_http_ready(),
        "web_port": WEB_PORT,
        "web_url": WEB_URL,
        "plugin_ready": PLUGIN_ENTRY.is_file(),
        "client_ready": CLIENT_ENTRY.is_file(),
        "plugin_path": str(PLUGIN_ENTRY),
        "quant_profile_isolated": quant_isolated,
        "history_isolated": history_isolated,
        "history_dir": str(FLEET_DATA_DIR),
        "tools_count": 18,
        "history": _load_history()[-8:],
    }


def ensure_dsh_web_workbench(*, open_browser: bool = False) -> dict[str, Any]:
    dsh_bin = str(DSH_BIN) if DSH_BIN.is_file() else (shutil.which("dsh") or "")
    if not dsh_bin:
        return {"ok": False, "reason": "dsh_not_installed"}
    if not (WEB_PROFILE_DIR / "cordis.patch.yml").is_file():
        return {"ok": False, "reason": "fleet_cockpit_web_profile_not_initialized"}
    ensure_profile_history_isolated(WEB_PROFILE_DIR)

    already = _web_http_ready()
    if not already:
        WEB_LOG_DIR.mkdir(parents=True, exist_ok=True)
        stdout_log = WEB_STDOUT_LOG.open("wb")
        stderr_log = WEB_STDERR_LOG.open("wb")
        try:
            subprocess.Popen(
                [dsh_bin, "--profile", WEB_PROFILE_NAME, "--host", WEB_HOST, "--port", str(WEB_PORT), "--no-open"],
                cwd=str(ROOT),
                stdin=subprocess.DEVNULL,
                stdout=stdout_log,
                stderr=stderr_log,
                start_new_session=True,
            )
        finally:
            stdout_log.close()
            stderr_log.close()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if _web_http_ready():
                already = True
                break
            time.sleep(0.35)

    if already and open_browser:
        launch_url = _read_local_launch_url()
        try:
            subprocess.run(["/usr/bin/open", launch_url], timeout=5)
        except Exception:
            pass
    return {
        "ok": already,
        "running": already,
        "url": WEB_URL,
        "port": WEB_PORT,
        "profile": WEB_PROFILE_NAME,
        "summary": f"DeepSeek Harness 全台工作台已就绪：{WEB_URL}" if already else "DSH 工作台启动超时，请查看日志",
    }


def run_dsh_command(prompt: str, *, timeout: int = 120) -> dict[str, Any]:
    clean = str(prompt or "").strip()
    if not clean:
        return {"ok": False, "reason": "empty_prompt"}
    if len(clean) > 2000:
        return {"ok": False, "reason": "prompt_too_long"}
    dsh_bin = str(DSH_BIN) if DSH_BIN.is_file() else (shutil.which("dsh") or "")
    if not dsh_bin:
        return {"ok": False, "reason": "dsh_not_installed"}
    if not (PROFILE_DIR / "cordis.patch.yml").is_file():
        return {"ok": False, "reason": "fleet_cockpit_profile_not_initialized"}
    ensure_profile_history_isolated(PROFILE_DIR)

    started = dt.datetime.now().isoformat(timespec="seconds")
    with _RUN_LOCK:
        try:
            cp = subprocess.run(
                [dsh_bin, "--profile", PROFILE_NAME, clean],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=max(15, min(int(timeout or 120), 240)),
            )
            out = (cp.stdout or "").strip()
            err = (cp.stderr or "").strip()
            ok = cp.returncode == 0
            rec = {
                "at": started,
                "prompt": clean[:240],
                "ok": ok,
                "exit_code": cp.returncode,
                "reply": (out or err or "(无输出)")[-4000:],
            }
            _append_history(rec)
            return {
                "ok": ok,
                "profile": PROFILE_NAME,
                "exit_code": cp.returncode,
                "reply": rec["reply"],
                "summary": f"DeepSeek Harness ({PROFILE_NAME}) 执行完成" if ok else f"DSH 执行返回 {cp.returncode}",
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "reason": "dsh_timeout", "summary": "DeepSeek Harness 执行超时，请缩短指令或分步执行"}
        except Exception as exc:
            return {"ok": False, "reason": f"dsh_error:{type(exc).__name__}", "summary": f"调用 DSH 失败：{type(exc).__name__}"}
