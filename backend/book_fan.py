#!/usr/bin/env python3
"""MacBook Pro AppleSMC fan telemetry, Stats-style auto-curve policy, and safe privileged write bridge."""
from __future__ import annotations

import atexit
import getpass
import json
import os
import pathlib
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
POLICY_FILE = ROOT / "state/book_fan_policy.json"
SOURCE_WRITER = SCRIPTS_DIR / "book_smc_fan_writer.py"
INSTALLED_HELPER = pathlib.Path("/Library/Application Support/DualMacAgents/book_smc_fan_writer.py")
SUDOERS_FILE = pathlib.Path("/etc/sudoers.d/dualmac-book-fan")

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import book_smc_fan_writer as _smc_mod
import mini_probe

_LOCK = threading.Lock()
_LOOP_STARTED = False
_LAST_DECISION: dict[str, Any] = {"action": "init", "reason": "尚未运行温控决策", "at": 0}

PRESETS: dict[str, dict[str, Any]] = {
    "quiet": {"label": "静音优先", "start_temp_c": 78.0, "max_temp_c": 92.0, "hysteresis_c": 5.0, "min_pct": 30, "max_pct": 100},
    "balanced": {"label": "均衡智能", "start_temp_c": 70.0, "max_temp_c": 88.0, "hysteresis_c": 5.0, "min_pct": 35, "max_pct": 100},
    "cool": {"label": "积极散热", "start_temp_c": 62.0, "max_temp_c": 82.0, "hysteresis_c": 4.0, "min_pct": 45, "max_pct": 100},
}

_DEFAULT_POLICY: dict[str, Any] = {
    "mode": "system",  # system | manual | auto_curve
    "preset": "balanced",
    "manual_pct": 55,
    "start_temp_c": 70.0,
    "max_temp_c": 88.0,
    "hysteresis_c": 5.0,
    "min_pct": 35,
    "max_pct": 100,
    "active_owner": "",
    "updated_at": 0,
}


def _clamp_float(val: Any, lo: float, hi: float, default: float) -> float:
    try:
        v = float(val)
        if v != v:
            return default
        return round(max(lo, min(hi, v)), 1)
    except (TypeError, ValueError):
        return default


def _clamp_int(val: Any, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(round(float(val)))))
    except (TypeError, ValueError):
        return default


def load_policy() -> dict[str, Any]:
    cfg = dict(_DEFAULT_POLICY)
    if POLICY_FILE.is_file():
        try:
            raw = json.loads(POLICY_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k in _DEFAULT_POLICY:
                    if k in raw:
                        cfg[k] = raw[k]
        except (OSError, ValueError):
            pass
    if cfg.get("mode") not in ("system", "manual", "auto_curve"):
        cfg["mode"] = "system"
    cfg["start_temp_c"] = _clamp_float(cfg.get("start_temp_c"), 50.0, 95.0, 70.0)
    cfg["max_temp_c"] = _clamp_float(cfg.get("max_temp_c"), cfg["start_temp_c"] + 4.0, 102.0, max(88.0, cfg["start_temp_c"] + 8.0))
    cfg["hysteresis_c"] = _clamp_float(cfg.get("hysteresis_c"), 2.0, 15.0, 5.0)
    cfg["min_pct"] = _clamp_int(cfg.get("min_pct"), 10, 95, 35)
    cfg["max_pct"] = _clamp_int(cfg.get("max_pct"), cfg["min_pct"], 100, 100)
    cfg["manual_pct"] = _clamp_int(cfg.get("manual_pct"), 0, 100, 55)
    return cfg


def save_policy(cfg: dict[str, Any]) -> None:
    POLICY_FILE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=POLICY_FILE.parent, delete=False) as tf:
        stage = pathlib.Path(tf.name)
        try:
            json.dump(cfg, tf, ensure_ascii=False, indent=2)
            tf.flush()
            os.fsync(tf.fileno())
            stage.replace(POLICY_FILE)
        finally:
            stage.unlink(missing_ok=True)


def is_writable() -> bool:
    try:
        st = INSTALLED_HELPER.stat()
        return (
            INSTALLED_HELPER.is_file()
            and SUDOERS_FILE.is_file()
            and st.st_uid == 0
            and (st.st_mode & 0o022) == 0
        )
    except OSError:
        return False


def read_smc() -> dict[str, Any]:
    """Read-only AppleSMC fan telemetry (never requires root)."""
    port = None
    try:
        port = _smc_mod.SMCPort()
        fnum = int(port.read("FNum"))
        if fnum < 1:
            return {"available": False, "reason": "no_fan"}
        rpm = int(round(float(port.read("F0Ac"))))
        low = int(round(float(port.read("F0Mn"))))
        high = int(round(float(port.read("F0Mx"))))
        md = int(port.read("F0md"))
        target = int(round(float(port.read("F0Tg"))))
        span = max(1, high - low)
        pct = 0 if rpm <= 0 else max(0, min(100, int(round((rpm - low) * 100.0 / span))))
        return {
            "available": True,
            "fan_count": fnum,
            "mode": "manual" if md == 1 else "auto",
            "rpm": rpm,
            "min_rpm": low,
            "max_rpm": high,
            "target_rpm": target,
            "percent": pct,
        }
    except Exception as exc:
        return {"available": False, "reason": str(exc)[:120]}
    finally:
        if port is not None:
            try:
                port.close()
            except Exception:
                pass


def percent_to_rpm(pct: int, low: int, high: int) -> int:
    if pct <= 0:
        return 0
    clamped = max(1, min(100, int(pct)))
    if clamped <= 1:
        return low
    if clamped >= 100:
        return high
    return int(round(low + (high - low) * (clamped / 100.0)))


def compute_curve_target_pct(
    temp_c: float | None,
    thermal_state: int,
    policy: dict[str, Any],
    currently_manual: bool,
) -> tuple[int | None, str]:
    """Return (target_pct_or_None_to_hold, reason). 0 means return to system auto."""
    if thermal_state >= 3:
        return (0 if currently_manual else None), "系统热压力严重，交回固件接管"
    if temp_c is None:
        return (0 if currently_manual else None), "缺少温度读数，保持系统自动"
    start = float(policy["start_temp_c"])
    stop = start - float(policy["hysteresis_c"])
    top = max(start + 2.0, float(policy["max_temp_c"]))
    min_pct = int(policy["min_pct"])
    max_pct = int(policy["max_pct"])
    if temp_c <= stop:
        return (0 if currently_manual else None), f"当前 {temp_c:.1f}°C ≤ 回落线 {stop:.1f}°C，恢复静音自动"
    if temp_c < start:
        return None, f"当前 {temp_c:.1f}°C 处于滞回区间（{stop:.1f}~{start:.1f}°C），保持当前状态"
    if temp_c >= top:
        return max_pct, f"当前 {temp_c:.1f}°C ≥ 上限 {top:.1f}°C，拉升至 {max_pct}%"
    ratio = (temp_c - start) / (top - start)
    pct = int(round(min_pct + (max_pct - min_pct) * ratio))
    return max(min_pct, min(max_pct, pct)), f"当前 {temp_c:.1f}°C ≥ 启转线 {start:.1f}°C，温控目标 {pct}%"


def _write_smc(action: str, rpm: int = 0) -> dict[str, Any]:
    if not is_writable():
        return {"ok": False, "needs_install": True, "message": "尚未授权 MacBook 风扇写入权限"}
    cmd = ["sudo", "-n", "/usr/bin/python3", "-B", str(INSTALLED_HELPER), "--action", action]
    if action == "manual":
        cmd.extend(["--rpm", str(int(rpm))])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=6)
        out = (proc.stdout or "").strip()
        if out:
            res = json.loads(out)
            if isinstance(res, dict):
                return res
        return {"ok": proc.returncode == 0, "message": (proc.stderr or "").strip()[:160] or "smc_write_failed"}
    except Exception as exc:
        return {"ok": False, "message": str(exc)[:160]}


def install_helper() -> dict[str, Any]:
    """Prompt once via native macOS admin dialog to install the allowlisted root SMC writer."""
    if not SOURCE_WRITER.is_file():
        return {"ok": False, "message": "缺少底层 SMC 写入脚本"}
    user = getpass.getuser()
    if not user or any(c in user for c in " \n\r\t:;"):
        return {"ok": False, "message": "invalid_user"}
    helper_dir = INSTALLED_HELPER.parent
    sudo_line = f"{user} ALL=(root) NOPASSWD: /usr/bin/python3 -B {INSTALLED_HELPER} *"
    shell_cmd = (
        f"mkdir -p {shlex.quote(str(helper_dir))} && "
        f"cp {shlex.quote(str(SOURCE_WRITER))} {shlex.quote(str(INSTALLED_HELPER))} && "
        f"chown root:wheel {shlex.quote(str(INSTALLED_HELPER))} && "
        f"chmod 755 {shlex.quote(str(INSTALLED_HELPER))} && "
        f"printf '%s\\n' {shlex.quote(sudo_line)} > {shlex.quote(str(SUDOERS_FILE))} && "
        f"chown root:wheel {shlex.quote(str(SUDOERS_FILE))} && "
        f"chmod 440 {shlex.quote(str(SUDOERS_FILE))} && "
        f"/usr/sbin/visudo -cf {shlex.quote(str(SUDOERS_FILE))}"
    )
    osa = f'do shell script "{shell_cmd.replace(chr(92), chr(92)*2).replace(chr(34), chr(92)+chr(34))}" with administrator privileges'
    try:
        proc = subprocess.run(["/usr/bin/osascript", "-e", osa], capture_output=True, text=True, timeout=90)
        if proc.returncode != 0:
            err = (proc.stderr or "").strip()
            if "cancel" in err.lower() or "取消" in err:
                return {"ok": False, "cancelled": True, "message": "已取消管理员授权"}
            return {"ok": False, "message": err[:180] or "管理员授权失败"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "message": "授权弹窗超时"}
    except Exception as exc:
        return {"ok": False, "message": str(exc)[:160]}
    return {"ok": is_writable(), "writable": is_writable(), "state": get_state()}


def get_state() -> dict[str, Any]:
    smc = read_smc()
    hw = mini_probe.sample_hardware()
    policy = load_policy()
    writable = is_writable()
    return {
        "ok": True,
        "host": "book",
        "available": bool(smc.get("available")),
        "writable": writable,
        "needs_install": not writable,
        "mode": smc.get("mode", "auto"),
        "rpm": smc.get("rpm"),
        "min_rpm": smc.get("min_rpm"),
        "max_rpm": smc.get("max_rpm"),
        "target_rpm": smc.get("target_rpm"),
        "percent": smc.get("percent"),
        "temperature_c": hw.get("temperature_c"),
        "thermal_state": hw.get("thermal_state", 0),
        "policy": policy,
        "last_decision": dict(_LAST_DECISION),
        "presets": PRESETS,
        "sampled_at": int(time.time()),
    }


def tick_policy() -> dict[str, Any]:
    global _LAST_DECISION
    with _LOCK:
        policy = load_policy()
        mode = policy.get("mode", "system")
        if mode == "system":
            return {"ok": True, "action": "noop"}
        smc = read_smc()
        if not smc.get("available"):
            return {"ok": False, "reason": smc.get("reason", "smc_unavailable")}
        hw = mini_probe.sample_hardware()
        temp_c = hw.get("temperature_c")
        thermal_state = int(hw.get("thermal_state") or 0)
        cur_manual = smc.get("mode") == "manual"
        if thermal_state >= 3:
            if cur_manual and is_writable():
                _write_smc("auto")
            _LAST_DECISION = {"action": "auto", "reason": "系统热压力严重，恢复系统自动", "at": int(time.time())}
            return {"ok": True, **_LAST_DECISION}
        if mode == "manual":
            return {"ok": True, "action": "hold_manual", "rpm": smc.get("rpm")}
        # mode == "auto_curve"
        target_pct, reason = compute_curve_target_pct(temp_c, thermal_state, policy, cur_manual)
        _LAST_DECISION = {"action": "hold" if target_pct is None else ("auto" if target_pct == 0 else f"manual:{target_pct}%"), "reason": reason, "at": int(time.time())}
        if target_pct is None or not is_writable():
            return {"ok": True, **_LAST_DECISION}
        if target_pct == 0:
            if cur_manual:
                res = _write_smc("auto")
                if res.get("ok"):
                    policy["active_owner"] = ""
                    save_policy(policy)
                return res
            return {"ok": True, **_LAST_DECISION}
        target_rpm = percent_to_rpm(target_pct, int(smc["min_rpm"]), int(smc["max_rpm"]))
        if cur_manual and abs(int(smc.get("target_rpm") or 0) - target_rpm) < 120:
            return {"ok": True, **_LAST_DECISION}
        res = _write_smc("manual", target_rpm)
        if res.get("ok"):
            policy["active_owner"] = "auto_curve"
            save_policy(policy)
        return res


def apply_action(payload: dict[str, Any]) -> dict[str, Any]:
    global _LAST_DECISION
    action = str(payload.get("action") or "").strip().lower()
    if action == "install":
        return install_helper()
    with _LOCK:
        policy = load_policy()
        smc = read_smc()
        if not smc.get("available"):
            return {"ok": False, "message": "未检测到 MacBook 风扇传感器"}
        if action == "system" or action == "auto":
            policy["mode"] = "system"
            policy["active_owner"] = ""
            policy["updated_at"] = int(time.time())
            save_policy(policy)
            if smc.get("mode") == "manual":
                res = _write_smc("auto")
                if not res.get("ok"):
                    return {**res, "state": get_state()}
            _LAST_DECISION = {"action": "auto", "reason": "已切回系统自动", "at": int(time.time())}
            return {"ok": True, "state": get_state()}
        if action in ("manual", "full_speed"):
            if not is_writable():
                return {"ok": False, "needs_install": True, "message": "请先点击「授权开启 MacBook 风扇调控」完成一次管理员授权", "state": get_state()}
            pct = 100 if action == "full_speed" else _clamp_int(payload.get("percent"), 0, 100, policy["manual_pct"])
            policy["manual_pct"] = pct
            if pct == 0:
                policy["mode"] = "system"
                policy["active_owner"] = ""
                policy["updated_at"] = int(time.time())
                save_policy(policy)
                res = _write_smc("auto")
            else:
                policy["mode"] = "manual"
                policy["active_owner"] = "manual"
                policy["updated_at"] = int(time.time())
                save_policy(policy)
                rpm = percent_to_rpm(pct, int(smc["min_rpm"]), int(smc["max_rpm"]))
                res = _write_smc("manual", rpm)
                _LAST_DECISION = {"action": f"manual:{pct}%", "reason": f"手动设定 {pct}%（{rpm} RPM）", "at": int(time.time())}
            return {**res, "state": get_state()}
        if action == "sleep":
            max_pct = _clamp_int(payload.get("max_pct"), 15, 70, 38)
            start_c = _clamp_float(payload.get("start_temp_c"), 68.0, 92.0, 82.0)
            min_pct = _clamp_int(payload.get("min_pct"), 10, max_pct, min(25, max_pct))
            hyst_c = _clamp_float(payload.get("hysteresis_c"), 2.0, 15.0, 6.0)
            policy["preset"] = "quiet"
            policy["mode"] = "auto_curve"
            policy["start_temp_c"] = start_c
            policy["max_temp_c"] = _clamp_float(payload.get("max_temp_c"), start_c + 4.0, 102.0, min(96.0, start_c + 12.0))
            policy["hysteresis_c"] = hyst_c
            policy["min_pct"] = min_pct
            policy["max_pct"] = max_pct
            policy["updated_at"] = int(time.time())
            save_policy(policy)
            if not is_writable():
                return {"ok": False, "needs_install": True, "message": "睡眠静音规则已保存，请先授权一次管理员权限以激活调速", "state": get_state()}
        if action in ("auto_curve", "policy"):
            preset = str(payload.get("preset") or policy.get("preset") or "balanced")
            if preset in PRESETS and "start_temp_c" not in payload and "hysteresis_c" not in payload:
                p_def = PRESETS[preset]
                policy.update({k: p_def[k] for k in ("start_temp_c", "max_temp_c", "hysteresis_c", "min_pct", "max_pct")})
            else:
                if "start_temp_c" in payload:
                    policy["start_temp_c"] = _clamp_float(payload["start_temp_c"], 50.0, 95.0, policy["start_temp_c"])
                if "max_temp_c" in payload:
                    policy["max_temp_c"] = _clamp_float(payload["max_temp_c"], policy["start_temp_c"] + 4.0, 102.0, policy["max_temp_c"])
                if "hysteresis_c" in payload:
                    policy["hysteresis_c"] = _clamp_float(payload["hysteresis_c"], 2.0, 15.0, policy["hysteresis_c"])
                if "min_pct" in payload:
                    policy["min_pct"] = _clamp_int(payload["min_pct"], 10, 95, policy["min_pct"])
                if "max_pct" in payload:
                    policy["max_pct"] = _clamp_int(payload["max_pct"], policy["min_pct"], 100, policy["max_pct"])
            policy["preset"] = preset if preset in PRESETS else "custom"
            policy["mode"] = "auto_curve"
            policy["updated_at"] = int(time.time())
            save_policy(policy)
            if not is_writable():
                return {"ok": False, "needs_install": True, "message": "温控规则已保存，请先授权一次管理员权限以激活调速", "state": get_state()}
    tick_policy()
    return {"ok": True, "state": get_state()}


def _restore_on_exit() -> None:
    try:
        policy = load_policy()
        if policy.get("mode") in ("auto_curve", "manual") and is_writable():
            smc = read_smc()
            if smc.get("available") and smc.get("mode") == "manual":
                _write_smc("auto")
    except Exception:
        pass


def ensure_policy_loop() -> None:
    global _LOOP_STARTED
    if _LOOP_STARTED:
        return
    with _LOCK:
        if _LOOP_STARTED:
            return
        _LOOP_STARTED = True
        atexit.register(_restore_on_exit)

        def _worker() -> None:
            while True:
                try:
                    tick_policy()
                except Exception:
                    pass
                time.sleep(5.0)

        threading.Thread(target=_worker, name="book-fan-policy", daemon=True).start()
