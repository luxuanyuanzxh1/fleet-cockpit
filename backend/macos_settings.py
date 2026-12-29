#!/usr/bin/env python3
"""Safe macOS Hardware & System Settings Control (Display Resolution w/ 10s Auto-Revert, Audio, Appearance, Power)."""

from __future__ import annotations

import json
import pathlib
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

STATE_DIR = pathlib.Path(__file__).resolve().parents[1] / "state"
DISPLAY_CTRL_BIN = STATE_DIR / "display_ctrl"

_REVERT_LOCK = threading.Lock()
_PENDING_REVERT: dict[str, Any] = {}
_REVERT_TIMER: threading.Timer | None = None
_DISPLAY_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_SYS_CTRL_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}

QUICK_PANES = [
    {"id": "displays", "label": "显示器设置", "url": "x-apple.systempreferences:com.apple.Displays-Settings.extension"},
    {"id": "wifi", "label": "网络与 Wi-Fi", "url": "x-apple.systempreferences:com.apple.wifi-settings-extension"},
    {"id": "privacy", "label": "隐私与定位", "url": "x-apple.systempreferences:com.apple.preference.security?Privacy_LocationServices"},
    {"id": "battery", "label": "电池与节能", "url": "x-apple.systempreferences:com.apple.Battery-Settings.extension"},
    {"id": "sound", "label": "声音与音频", "url": "x-apple.systempreferences:com.apple.Sound-Settings.extension"},
    {"id": "bluetooth", "label": "蓝牙外设", "url": "x-apple.systempreferences:com.apple.BluetoothSettings"},
]


def _run(cmd: list[str], timeout: float = 4.0) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except Exception as exc:
        return -1, "", type(exc).__name__


def get_display_modes(force: bool = False) -> dict[str, Any]:
    if not DISPLAY_CTRL_BIN.is_file():
        return {"ok": False, "error": "display_ctrl_not_built", "modes": [], "current": None}
    now = time.monotonic()
    if not force and _DISPLAY_CACHE["data"] is not None and (now - _DISPLAY_CACHE["ts"] < 20.0):
        data = dict(_DISPLAY_CACHE["data"])
    else:
        rc, out, err = _run([str(DISPLAY_CTRL_BIN), "list"], timeout=4)
        if rc != 0 or not out:
            return {"ok": False, "error": err or "list_failed", "modes": [], "current": None}
        try:
            data = json.loads(out)
            _DISPLAY_CACHE["data"] = dict(data)
            _DISPLAY_CACHE["ts"] = now
        except Exception as exc:
            return {"ok": False, "error": str(exc), "modes": [], "current": None}
    with _REVERT_LOCK:
        if _PENDING_REVERT:
            left = max(0, int(round(_PENDING_REVERT["deadline"] - time.time())))
            data["pending_confirm"] = {
                "applied": _PENDING_REVERT["applied"],
                "previous": _PENDING_REVERT["previous"],
                "seconds_left": left,
            }
    return data


def _do_revert(expected_token: str) -> None:
    global _REVERT_TIMER
    with _REVERT_LOCK:
        if _PENDING_REVERT.get("token") != expected_token:
            return
        prev = _PENDING_REVERT.get("previous")
        _PENDING_REVERT.clear()
        _REVERT_TIMER = None
    if prev and DISPLAY_CTRL_BIN.is_file():
        _run([str(DISPLAY_CTRL_BIN), "set", str(prev)], timeout=4)


def set_display_mode(mode_id: str, revert_seconds: int = 12) -> dict[str, Any]:
    global _REVERT_TIMER
    target = (mode_id or "").strip()
    if not target or not DISPLAY_CTRL_BIN.is_file():
        return {"ok": False, "error": "display_ctrl_unavailable"}
    rc, out, err = _run([str(DISPLAY_CTRL_BIN), "set", target], timeout=5)
    if rc != 0 or not out:
        return {"ok": False, "error": err or "set_failed"}
    try:
        res = json.loads(out)
    except Exception:
        return {"ok": False, "error": "invalid_output"}
    if not res.get("ok"):
        return res
    _DISPLAY_CACHE["ts"] = 0.0
    prev = str(res.get("previous") or "")
    if prev and prev != target and revert_seconds > 0:
        token = f"{time.time():.6f}"
        with _REVERT_LOCK:
            if _REVERT_TIMER is not None:
                _REVERT_TIMER.cancel()
            _PENDING_REVERT.clear()
            _PENDING_REVERT.update({
                "token": token,
                "applied": target,
                "previous": prev,
                "deadline": time.time() + revert_seconds,
            })
            _REVERT_TIMER = threading.Timer(revert_seconds, _do_revert, args=(token,))
            _REVERT_TIMER.daemon = True
            _REVERT_TIMER.start()
        res["revert_seconds"] = revert_seconds
        res["message"] = f"已切换分辨率，请在 {revert_seconds} 秒内确认保留，否则自动恢复原分辨率"
    return res


def confirm_display_mode() -> dict[str, Any]:
    global _REVERT_TIMER
    with _REVERT_LOCK:
        if _REVERT_TIMER is not None:
            _REVERT_TIMER.cancel()
            _REVERT_TIMER = None
        applied = _PENDING_REVERT.get("applied")
        _PENDING_REVERT.clear()
    return {"ok": True, "confirmed": applied or "current", "message": "已锁定当前分辨率"}


def get_system_controls() -> dict[str, Any]:
    # Run all 5 macOS probes concurrently (~120ms total instead of ~600ms serial).
    with ThreadPoolExecutor(max_workers=5) as ex:
        f_vol = ex.submit(_run, ["osascript", "-e", "get volume settings"], 2.0)
        f_dark = ex.submit(_run, ["defaults", "read", "-g", "AppleInterfaceStyle"], 1.5)
        f_pm = ex.submit(_run, ["pmset", "-g"], 1.5)
        f_bt = ex.submit(_run, ["defaults", "read", "/Library/Preferences/com.apple.Bluetooth", "ControllerPowerState"], 1.5)
        f_disp = ex.submit(get_display_modes, False)
        rc_v, out_v, _ = f_vol.result()
        rc_d, out_d, _ = f_dark.result()
        rc_p, out_p, _ = f_pm.result()
        rc_bt, out_bt, _ = f_bt.result()
        disp = f_disp.result()
    vol = None
    muted = None
    if rc_v == 0 and out_v:
        for part in out_v.split(","):
            kv = part.strip().split(":")
            if len(kv) == 2:
                k, v = kv[0].strip(), kv[1].strip()
                if k == "output volume" and v.isdigit():
                    vol = int(v)
                elif k == "output muted":
                    muted = v.lower() == "true"
    dark_mode = (rc_d == 0 and "dark" in out_d.lower())
    low_power = None
    for ln in out_p.splitlines():
        if "lowpowermode" in ln.lower():
            parts = ln.split()
            if parts and parts[-1].isdigit():
                low_power = parts[-1] == "1"
    bt_on = (out_bt.strip() == "1") if rc_bt == 0 else None

    res = {
        "ok": True,
        "display": disp,
        "volume": vol,
        "muted": muted,
        "dark_mode": dark_mode,
        "low_power_mode": low_power,
        "bluetooth_on": bt_on,
        "quick_panes": QUICK_PANES,
    }
    _SYS_CTRL_CACHE["data"] = dict(res)
    _SYS_CTRL_CACHE["ts"] = time.monotonic()
    return res


def apply_system_setting(action: str, value: Any = None) -> dict[str, Any]:
    if action == "volume":
        try:
            level = max(0, min(100, int(value)))
        except (TypeError, ValueError):
            return {"ok": False, "error": "invalid_volume"}
        rc, _, err = _run(["osascript", "-e", f"set volume output volume {level}"], timeout=3)
        return {"ok": rc == 0, "volume": level, "error": err if rc != 0 else None}
    if action == "mute":
        flag = "true" if bool(value) else "false"
        rc, _, err = _run(["osascript", "-e", f"set volume output muted {flag}"], timeout=3)
        return {"ok": rc == 0, "muted": bool(value), "error": err if rc != 0 else None}
    if action == "dark_mode":
        flag = "true" if bool(value) else "false"
        rc, _, err = _run(
            ["osascript", "-e", f'tell application "System Events" to tell appearance preferences to set dark mode to {flag}'],
            timeout=3,
        )
        return {"ok": rc == 0, "dark_mode": bool(value), "error": err if rc != 0 else None}
    if action == "open_pane":
        allowed = {p["id"]: p["url"] for p in QUICK_PANES}
        url = allowed.get(str(value or ""))
        if not url:
            return {"ok": False, "error": "invalid_pane"}
        rc, _, err = _run(["open", url], timeout=3)
        return {"ok": rc == 0, "pane": value, "error": err if rc != 0 else None}
    return {"ok": False, "error": "unknown_setting_action"}
