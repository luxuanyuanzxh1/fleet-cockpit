"""Control the installed iFan through its native accessibility controls."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
import uuid

HOME = pathlib.Path.home()
STATE = HOME / "Library/Application Support/DualMacAgents/mini-fan-control"
LEASE = STATE / "lease.json"
READY = STATE / "watching.json"
POLICY_FILE = STATE / "policy.json"
APP = "/Applications/iFan.app"
AX_SOCKET = STATE / "ax.sock"
HELPER = HOME / "Applications/Mini 风扇助手.app"
BOOST_SECONDS = 20
POLICY_LEASE_TTL = 90

PRESETS = {
    "quiet": {"label": "静音优先", "start_temp_c": 82.0, "hysteresis_c": 6.0},
    "balanced": {"label": "均衡智能", "start_temp_c": 76.0, "hysteresis_c": 6.0},
    "cool": {"label": "积极散热", "start_temp_c": 68.0, "hysteresis_c": 5.0},
}
_DEFAULT_POLICY = {
    "mode": "system",  # system | auto_curve
    "preset": "balanced",
    "start_temp_c": 76.0,
    "hysteresis_c": 6.0,
    "active_owner": "",
    "updated_at": 0,
}
_LAST_DECISION = {"action": "init", "reason": "尚未运行温控决策", "at": 0}


class FanError(Exception):
    pass


def _native_request(action):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(4)
        try:
            client.connect(str(AX_SOCKET))
        except OSError:
            try:
                subprocess.run(["/usr/bin/open", "-ga", str(HELPER)], check=True, capture_output=True, timeout=4)
            except (OSError, subprocess.SubprocessError):
                raise FanError("Mac mini 风扇助手尚未启动") from None
            for _ in range(8):
                time.sleep(0.2)
                try:
                    client.connect(str(AX_SOCKET))
                    break
                except OSError:
                    continue
            else:
                raise FanError("Mac mini 风扇助手未就绪")
        try:
            client.sendall((action + "\n").encode("ascii"))
            data = bytearray()
            while len(data) < 4096:
                chunk = client.recv(4096 - len(data))
                if not chunk:
                    break
                data += chunk
            panel = json.loads(data)
            if panel.get("ok") is True:
                return panel
            raise FanError(panel.get("message") or "iFan 没有返回可核对的结果")
        except (OSError, ValueError, TypeError, AttributeError):
            raise FanError("Mac mini 风扇助手未返回可核对的结果") from None


def _verify_vendor():
    try:
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", APP], capture_output=True, check=True, timeout=4)
        info = subprocess.run(["/usr/bin/codesign", "-dv", "--verbose=4", APP], capture_output=True, check=True, timeout=4)
        lines = info.stderr.decode(errors="replace").splitlines()
        if "Identifier=com.better365.iFanOffline" in lines and "TeamIdentifier=4K6FWZU8C4" in lines:
            return
    except (OSError, subprocess.SubprocessError):
        pass
    raise FanError("iFan 签名核验失败")


def _open_panel():
    return _native_request("status")


def _set_mode(panel, choice):
    return panel if panel["mode"] == choice else _native_request(choice)


@contextlib.contextmanager
def _locked():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / "control.lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(path, data):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=STATE, delete=False) as file:
        stage = pathlib.Path(file.name)
        try:
            json.dump(data, file)
            file.flush()
            os.fsync(file.fileno())
            stage.replace(path)
        finally:
            stage.unlink(missing_ok=True)


def _log(event, panel):
    print(json.dumps({"event": event, "at": int(time.time()), "mode": panel["mode"],
                      "rpm": panel["rpm"]}, ensure_ascii=False), flush=True)


def execute(action):
    try:
        with _locked():
            _verify_vendor()
            panel = _open_panel()
            lease = _load(LEASE)
            if action == "auto":
                panel = _set_mode(panel, "auto")
                LEASE.unlink(missing_ok=True)
                lease = {}
                policy = load_policy()
                if policy.get("mode") != "system" or policy.get("active_owner"):
                    policy["mode"] = "system"
                    policy["active_owner"] = ""
                    policy["updated_at"] = int(time.time())
                    _save(POLICY_FILE, policy)
                _LAST_DECISION.update({"action": "auto", "reason": "已切回系统自动", "at": int(time.time())})
                _log("fan_system_auto", panel)
            elif action == "boost":
                if lease or panel["mode"] != "auto":
                    raise FanError("请先切到系统自动，再使用短时提速")
                if panel["temperature_c"] is None or panel.get("thermal_state", 3) >= 3:
                    raise FanError("Mini 热压力严重或温度读数缺失，保持系统自动")
                if panel["percent"] >= 98:
                    raise FanError("风扇已接近最大转速")
                lease = {"id": uuid.uuid4().hex, "until": time.time() + BOOST_SECONDS}
                _save(LEASE, lease)
                try:
                    # The separate launchd job must acknowledge the lease before any manual write.
                    deadline = time.monotonic() + 4
                    while _load(READY).get("id") != lease["id"]:
                        if time.monotonic() >= deadline:
                            LEASE.unlink(missing_ok=True)
                            raise FanError("Mini 本地自动恢复保护尚未启动")
                        time.sleep(0.12)
                    panel = _open_panel()
                    if panel["mode"] != "auto" or time.time() >= lease["until"] - 3:
                        LEASE.unlink(missing_ok=True)
                        raise FanError("风扇模式或提速期限已变化")
                    panel = _set_mode(panel, "max")
                    _log("fan_boost", panel)
                except FanError:
                    # Keep the lease after an uncertain write so the watcher can restore auto.
                    raise
            elif action != "status":
                raise FanError("无效的风扇操作")
            result = {k: panel.get(k) for k in ("mode", "rpm", "percent", "temperature_c", "thermal_state")}
            return {"ok": True, **result, "until": lease.get("until"), "sampled_at": int(time.time())}
    except (FanError, OSError) as exc:
        return {"ok": False, "message": str(exc) if isinstance(exc, FanError) else "Mac mini 风扇状态暂不可用"}


def _clamp_float(val, lo, hi, default):
    try:
        v = float(val)
        if v != v:
            return default
        return round(max(lo, min(hi, v)), 1)
    except (TypeError, ValueError):
        return default


def load_policy():
    cfg = dict(_DEFAULT_POLICY)
    raw = _load(POLICY_FILE)
    if isinstance(raw, dict):
        for k in _DEFAULT_POLICY:
            if k in raw:
                cfg[k] = raw[k]
    if cfg.get("mode") not in ("system", "auto_curve"):
        cfg["mode"] = "system"
    cfg["start_temp_c"] = _clamp_float(cfg.get("start_temp_c"), 55.0, 95.0, 76.0)
    cfg["hysteresis_c"] = _clamp_float(cfg.get("hysteresis_c"), 2.0, 15.0, 6.0)
    return cfg


def get_policy_state():
    st = execute("status")
    return {
        **st,
        "host": "mini",
        "writable": bool(st.get("ok")),
        "policy": load_policy(),
        "last_decision": dict(_LAST_DECISION),
        "presets": PRESETS,
    }


def tick_policy():
    global _LAST_DECISION
    try:
        with _locked():
            policy = load_policy()
            if policy.get("mode") != "auto_curve":
                return {"ok": True, "action": "noop"}
            lease = _load(LEASE)
            if lease and lease.get("kind") != "policy":
                return {"ok": True, "action": "boost_active"}
            _verify_vendor()
            panel = _open_panel()
            temp = panel.get("temperature_c")
            thermal = int(panel.get("thermal_state", 3) or 0)
            start = float(policy["start_temp_c"])
            stop = start - float(policy["hysteresis_c"])
            if temp is None or thermal >= 3:
                if policy.get("active_owner") == "auto_curve" and panel["mode"] != "auto":
                    panel = _set_mode(panel, "auto")
                LEASE.unlink(missing_ok=True)
                policy["active_owner"] = ""
                _save(POLICY_FILE, policy)
                _LAST_DECISION = {"action": "auto", "reason": "系统热压力严重或温度缺失，恢复系统自动", "at": int(time.time())}
                return {"ok": True, **_LAST_DECISION}
            if temp >= start:
                if panel["mode"] == "auto":
                    panel = _set_mode(panel, "max")
                    _log("fan_policy_max", panel)
                if panel["mode"] == "max":
                    _save(LEASE, {"id": lease.get("id") or ("policy-" + uuid.uuid4().hex[:12]),
                                 "kind": "policy", "until": time.time() + POLICY_LEASE_TTL})
                    policy["active_owner"] = "auto_curve"
                    _save(POLICY_FILE, policy)
                _LAST_DECISION = {"action": "max", "reason": f"当前 {temp:.1f}°C ≥ 启转线 {start:.1f}°C，已开启全速降温", "at": int(time.time())}
                return {"ok": True, **_LAST_DECISION}
            if temp <= stop:
                if policy.get("active_owner") == "auto_curve" and panel["mode"] == "max":
                    panel = _set_mode(panel, "auto")
                    _log("fan_policy_auto", panel)
                if lease.get("kind") == "policy":
                    LEASE.unlink(missing_ok=True)
                if policy.get("active_owner"):
                    policy["active_owner"] = ""
                    _save(POLICY_FILE, policy)
                _LAST_DECISION = {"action": "auto", "reason": f"当前 {temp:.1f}°C ≤ 回落线 {stop:.1f}°C，恢复系统自动", "at": int(time.time())}
                return {"ok": True, **_LAST_DECISION}
            if policy.get("active_owner") == "auto_curve" and panel["mode"] == "max" and lease.get("kind") == "policy":
                _save(LEASE, {"id": lease["id"], "kind": "policy", "until": time.time() + POLICY_LEASE_TTL})
            _LAST_DECISION = {"action": "hold", "reason": f"当前 {temp:.1f}°C 处于滞回区间（{stop:.1f}~{start:.1f}°C）", "at": int(time.time())}
            return {"ok": True, **_LAST_DECISION}
    except (FanError, OSError) as exc:
        return {"ok": False, "message": str(exc) if isinstance(exc, FanError) else "Mac mini 温控检查暂不可用"}


def apply_policy(payload):
    action = str((payload or {}).get("action") or "").strip().lower()
    if action in ("system", "auto"):
        res = execute("auto")
        return {**res, **get_policy_state()} if res.get("ok") else res
    if action == "boost":
        res = execute("boost")
        return {**res, **get_policy_state()} if res.get("ok") else res
    if action in ("auto_curve", "policy"):
        with _locked():
            policy = load_policy()
            preset = str((payload or {}).get("preset") or policy.get("preset") or "balanced")
            if preset in PRESETS and "start_temp_c" not in payload and "hysteresis_c" not in payload:
                policy["start_temp_c"] = PRESETS[preset]["start_temp_c"]
                policy["hysteresis_c"] = PRESETS[preset]["hysteresis_c"]
            else:
                if "start_temp_c" in payload:
                    policy["start_temp_c"] = _clamp_float(payload["start_temp_c"], 55.0, 95.0, policy["start_temp_c"])
                if "hysteresis_c" in payload:
                    policy["hysteresis_c"] = _clamp_float(payload["hysteresis_c"], 2.0, 15.0, policy["hysteresis_c"])
            policy["preset"] = preset if preset in PRESETS else "custom"
            policy["mode"] = "auto_curve"
            policy["updated_at"] = int(time.time())
            _save(POLICY_FILE, policy)
        tick_policy()
        return get_policy_state()
    return {"ok": False, "message": "无效的风扇策略操作"}


def watch():
    last_check = 0.0
    ready = None
    while True:
        lease = _load(LEASE)
        if not lease:
            return
        if ready != lease["id"]:
            try:
                _verify_vendor()
                _open_panel()
                _save(READY, {"id": lease["id"]})
                ready = lease["id"]
            except (FanError, OSError):
                time.sleep(1)
                continue
        now = time.time()
        if now >= lease["until"] or now - last_check >= 5:
            try:
                with _locked():
                    if _load(LEASE).get("id") != lease["id"]:
                        continue
                    panel = _open_panel()
                    if time.time() < lease["until"] and panel["mode"] != "max":
                        # The original command or the user already returned control.
                        LEASE.unlink(missing_ok=True)
                        return
                    if time.time() >= lease["until"] or panel["temperature_c"] is None or panel.get("thermal_state", 3) >= 3:
                        panel = _set_mode(panel, "auto")
                        LEASE.unlink(missing_ok=True)
                        _log("fan_watchdog_restored_auto", panel)
                        return
            except (FanError, OSError):
                # A transient GUI/permission failure must not discard the pending restore.
                pass
            last_check = now
        time.sleep(1)


if __name__ == "__main__" and sys.argv[1:] == ["--watch"]:
    watch()
