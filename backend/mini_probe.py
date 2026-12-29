#!/usr/bin/env python3
"""Lightweight Mac mini Telemetry & Safe Action Probe (port 21001, <30MB RSS).

Serves read-only hardware, top processes, LaunchAgents, Hermes crons, StockDB/Realtime Hub 8794 health,
and whitelisted safe actions (log tail, kickstart whitelisted LaunchAgents) to Fleet Cockpit on Book.
"""

from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import fcntl
import math
import struct
import gzip
import hashlib
import http.client
import http.server
import hmac
import io
import json
import os
import pathlib
import plistlib
import queue
import re
import shutil
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from typing import Any, Mapping

HOME = pathlib.Path.home()
STATE_DIR = HOME / "Library/Application Support/DualMacAgents"
LAUNCH_DIR = HOME / "Library/LaunchAgents"
HERMES_CRON_JOBS = HOME / ".hermes/cron/jobs.json"
TOKEN_FILE = STATE_DIR / "fleet_probe.token"

# Reuse project-0049 hardware module if present
P49 = HOME / "Desktop/Workspace/projects/project-0049-模型费用与硬件统一面板"
if P49.is_dir() and str(P49) not in sys.path:
    sys.path.insert(0, str(P49))

_HW = None
_p49_hw: Any = None
try:
    import hardware

    _p49_hw = hardware
    _HW = hardware.Hardware()
except Exception:
    _HW = None

SAFE_RESTART_PREFIXES = ("local.dual-mac-", "local.weflowhub.", "ai.hermes.gateway")
QUANT_HUB_ALLOWED = frozenset({
    "health", "status", "snapshot", "quotes", "minutes", "snapshot-minutes",
    "history-minutes", "market", "sectors", "amv", "amv-minutes", "tdx-aidata",
})
SAFE_LAUNCH_URL_HOSTS = frozenset({
    "www.xiaohongshu.com", "xiaohongshu.com",
    "www.douyin.com", "douyin.com",
    "passport.bilibili.com", "www.bilibili.com",
    "pan.quark.cn", "www.youtube.com",
    "chatgpt.com", "grok.com", "x.com",
    "open.feishu.cn", "open-dev.dingtalk.com",
    "mail.qq.com", "vault.bitwarden.com", "a.123128.xyz",
})
SAFE_LAUNCH_APPS = frozenset({"Quark", "WeFlow", "Google Chrome", "iFan"})
MEDIA_CHROME_PROFILE = STATE_DIR / "media-chrome"
MEDIA_CHROME_CDP_PORT = 9225
_GZIP_MIN_BYTES = 512
_MONITOR_CACHE_LOCK = threading.Lock()
_MONITOR_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_SKILLS_CACHE_LOCK = threading.Lock()
_SKILLS_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_SKILL_ROOT_REVISION = None
_TURN_SNAPSHOT_LOCK = threading.Lock()
_TURN_SNAPSHOT = None
_LOCAL_HUB_POOL: queue.LifoQueue = queue.LifoQueue(maxsize=12)


def _read_saved_wifi_networks(wifi_dev: str) -> list[str]:
    try:
        out = subprocess.check_output(
            ["/usr/sbin/networksetup", "-listpreferredwirelessnetworks", wifi_dev],
            timeout=3,
            text=True,
        )
        return [ln.strip() for ln in out.splitlines()[1:] if ln.strip()][:24]
    except Exception:
        return []




_QUANT_WORKBENCH_FWD_HEADERS = (
    "Origin",
    "X-Workbench-Request",
    "X-Ruipan-CSRF",
    "X-Ruipan-Bridge",
    "X-Ruipan-Data-Update",
    "Cookie",
)


def _proxy_local_quant_workbench(
    method: str,
    target_path: str,
    body: bytes | None = None,
    content_type: str = "",
    forward_headers: Mapping[str, str | None] | None = None,
) -> tuple[int, bytes, str]:
    """Forward authenticated /quant-workbench/<path> to Mini local 127.0.0.1:8789."""
    if not target_path.startswith("/"):
        target_path = "/" + target_path
    timeout = 90.0 if ("backtest" in target_path or "screener" in target_path or method in {"POST", "PUT"}) else 25.0
    conn = None
    try:
        conn = http.client.HTTPConnection("127.0.0.1", 8789, timeout=timeout)
        conn.connect()
        if conn.sock is not None:
            try:
                conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
        headers = {"Host": "127.0.0.1:8789", "Accept-Encoding": "gzip", "Connection": "close"}
        if forward_headers:
            for hk in _QUANT_WORKBENCH_FWD_HEADERS:
                hv = forward_headers.get(hk)
                if hv is not None:
                    headers[hk] = str(hv)
        if body is not None:
            headers["Content-Length"] = str(len(body))
            headers["Content-Type"] = (content_type or "application/json").split(";")[0]
        conn.request(method, target_path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read(32 * 1024 * 1024 + 1)
        ctype = resp.getheader("Content-Type") or "application/json; charset=utf-8"
        enc = (resp.getheader("Content-Encoding") or "").lower()
        status = resp.status
        if enc == "gzip" and raw:
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
                raw = gz.read(64 * 1024 * 1024 + 1)
        return status, raw, ctype
    except Exception as exc:
        err = json.dumps({"ok": False, "error": f"quant_workbench_upstream: {exc}"}, ensure_ascii=False).encode("utf-8")
        return 502, err, "application/json; charset=utf-8"
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _proxy_local_quant_hub(op: str, query: str = "") -> tuple[int, bytes, str]:
    """Forward allowlisted /quant-hub/<op> directly to Mini local 127.0.0.1:8794 via Keep-Alive."""
    if op not in QUANT_HUB_ALLOWED:
        return 404, json.dumps({"ok": False, "reason": "unknown_quant_op"}).encode("utf-8"), "application/json; charset=utf-8"
    path = "/" + op + ("?" + query if query else "")
    timeout = 6.0 if op == "history-minutes" else 3.5
    last_err = ""
    for attempt in range(2):
        conn = None
        reused = False
        if attempt == 0:
            try:
                conn = _LOCAL_HUB_POOL.get_nowait()
                reused = True
            except queue.Empty:
                conn = None
        try:
            if conn is None:
                conn = http.client.HTTPConnection("127.0.0.1", 8794, timeout=timeout)
                conn.connect()
                if conn.sock is not None:
                    try:
                        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError:
                        pass
            elif conn.sock is not None:
                conn.sock.settimeout(timeout)
            conn.request("GET", path, headers={"Host": "127.0.0.1:8794", "Accept-Encoding": "gzip", "Connection": "keep-alive"})
            resp = conn.getresponse()
            raw = resp.read(4 * 1024 * 1024 + 1)
            ctype = resp.getheader("Content-Type") or "application/json; charset=utf-8"
            enc = (resp.getheader("Content-Encoding") or "").lower()
            status = resp.status
            if enc == "gzip" and raw:
                with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
                    raw = gz.read(16 * 1024 * 1024 + 1)
            if resp.will_close:
                conn.close()
            else:
                try:
                    _LOCAL_HUB_POOL.put_nowait(conn)
                except queue.Full:
                    conn.close()
            return status, raw, ctype
        except Exception as exc:
            last_err = str(exc)[:140]
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            if not reused:
                break
    return 503, json.dumps({"ok": False, "status": "unavailable", "error": last_err or "local_hub_unreachable"}).encode("utf-8"), "application/json; charset=utf-8"

_NET_LOCK = threading.Lock()
_NET_PREV: dict[str, Any] = {"ts": 0.0, "rx": 0, "tx": 0}
_NET_HISTORY: deque[dict[str, Any]] = deque(maxlen=28)
_NET_LATEST: dict[str, Any] = {"ts": 0.0, "data": None}
_WIFI_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_HW_LOCK = threading.Lock()
_HW_HISTORY: deque[dict[str, Any]] = deque(maxlen=28)
_HW_LATEST: dict[str, Any] = {"ts": 0.0, "data": None}
_FAST_HW_LOCK = threading.Lock()
_FAST_HW: dict[str, dict[str, Any]] = {}
_DETAIL_LOCK = threading.Lock()
_DETAIL_UNTIL = 0.0
_DETAIL_NETWORK_WAKE = threading.Event()
_DETAIL_HARDWARE_WAKE = threading.Event()
_DETAIL_CPU_WAKE = threading.Event()
_DETAIL_MEMORY_WAKE = threading.Event()
_DETAIL_SENSOR_WAKE = threading.Event()
_CPU_TICKS: tuple[int, ...] | None = None
_CPU_TICKS_LOCK = threading.Lock()
_SLOW_LOCK = threading.Lock()
_SLOW_DEFAULTS: dict[str, Any] = {
    "top_processes": [],
    "launch_agents": [],
    "hermes_crons": [],
    "stock": {},
    "self_heal": {},
    "factor_swarm": {},
    "gateway_activity": {"source": "unavailable", "routes": []},
}
_SLOW_CACHE: dict[str, Any] = {}
_BG_STARTED = False
_BG_LOCK = threading.Lock()

THERMAL_LABELS = {0: "清凉", 1: "微温", 2: "偏热", 3: "过热"}


def _read_macos_thermal_state() -> tuple[int | None, str]:
    try:
        objc = ctypes.cdll.LoadLibrary("/usr/lib/libobjc.A.dylib")
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Foundation.framework/Foundation")
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.objc_msgSend.restype = ctypes.c_void_p
        objc.objc_msgSend.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cls = objc.objc_getClass(b"NSProcessInfo")
        proc = objc.objc_msgSend(cls, objc.sel_registerName(b"processInfo"))
        objc.objc_msgSend.restype = ctypes.c_long
        st = int(objc.objc_msgSend(proc, objc.sel_registerName(b"thermalState")))
        if 0 <= st <= 3:
            return st, THERMAL_LABELS[st]
    except Exception:
        pass
    return None, ""


def _detect_wifi_device() -> str:
    try:
        out = subprocess.check_output(["/usr/sbin/networksetup", "-listallhardwareports"], timeout=3, text=True)
        blocks = out.split("\n\n")
        for blk in blocks:
            if "Hardware Port: Wi-Fi" in blk or "Hardware Port: AirPort" in blk:
                m = re.search(r"Device:\s*(en\d+)", blk)
                if m:
                    return m.group(1)
    except Exception:
        pass
    return "en1" if "mini" in socket.gethostname().lower() else "en0"


def _read_net_counters() -> tuple[int | None, int | None, list[dict[str, Any]]]:
    """Read per-interface link-layer byte totals from `netstat -ibn`."""
    rx_total = 0
    tx_total = 0
    ifaces: list[dict[str, Any]] = []
    seen: set[str] = set()
    try:
        out = subprocess.check_output(["/usr/sbin/netstat", "-ibn"], timeout=3, text=True)
        for ln in out.splitlines()[1:]:
            parts = ln.split()
            if len(parts) < 10 or not parts[2].startswith("<Link#"):
                continue
            name = parts[0].rstrip("*")
            if name in seen or name.startswith(("lo", "gif", "stf", "XHC", "ap", "awdl", "llw", "anpi", "utun")):
                continue
            # When MAC address is missing, columns shift by 1; locate Ibytes & Obytes from the right
            try:
                ibytes = int(parts[-5])
                obytes = int(parts[-2])
            except (ValueError, IndexError):
                continue
            seen.add(name)
            if ibytes == 0 and obytes == 0:
                continue
            rx_total += ibytes
            tx_total += obytes
            ifaces.append({"name": name, "rx_gb": round(ibytes / 1e9, 2), "tx_gb": round(obytes / 1e9, 2)})
    except Exception:
        pass
    return (rx_total, tx_total, ifaces) if seen else (None, None, [])


def _read_wifi_info(wifi_dev: str, *, force: bool = False) -> dict[str, Any]:
    now = time.monotonic()
    if not force and (_WIFI_CACHE["data"] or {}).get("device") == wifi_dev and now - _WIFI_CACHE["ts"] < 20.0:
        return dict(_WIFI_CACHE["data"])

    info: dict[str, Any] = {
        "device": wifi_dev,
        "power_on": None,
        "connected": False,
        "ssid": "",
        "phy_mode": "",
        "channel": "",
        "band": "",
        "rssi_dbm": None,
        "noise_dbm": None,
        "snr_db": None,
        "quality_pct": 0,
        "tx_rate_mbps": None,
        "security": "",
        "ip": "",
        "gateway": "",
    }
    try:
        pwr = subprocess.check_output(["/usr/sbin/networksetup", "-getairportpower", wifi_dev], timeout=3, text=True)
        state = re.search(r":\s*(On|Off)\s*$", pwr, re.IGNORECASE)
        info["power_on"] = state.group(1).lower() == "on" if state else None
    except Exception:
        pass
    try:
        ip_out = subprocess.check_output(["/usr/sbin/ipconfig", "getifaddr", wifi_dev], timeout=2, text=True).strip()
        info["ip"] = ip_out
    except Exception:
        pass
    try:
        rt = subprocess.check_output(["/sbin/route", "-n", "get", "default"], timeout=2, text=True)
        mg = re.search(r"gateway:\s*([0-9.]+)", rt)
        if mg:
            info["gateway"] = mg.group(1)
    except Exception:
        pass
    try:
        sp = subprocess.check_output(["/usr/sbin/system_profiler", "SPAirPortDataType"], timeout=8, text=True)
        m_st = re.search(r"Status:\s*(.+)", sp)
        if m_st and m_st.group(1).strip().lower() == "connected":
            info["connected"] = True
        # Extract Current Network Information block only
        idx = sp.find("Current Network Information:")
        if idx != -1:
            blk = sp[idx : idx + 900]
            other_idx = blk.find("Other Local Wi-Fi Networks:")
            if other_idx != -1:
                blk = blk[:other_idx]
            lines = blk.splitlines()
            if len(lines) >= 2:
                cand_ssid = lines[1].strip().rstrip(":")
                if cand_ssid and cand_ssid != "<redacted>":
                    info["ssid"] = cand_ssid
                else:
                    info["ssid"] = "已连接 Wi-Fi（macOS 隐私隐藏名）"
            m_phy = re.search(r"PHY Mode:\s*(.+)", blk)
            if m_phy:
                info["phy_mode"] = m_phy.group(1).strip()
            m_ch = re.search(r"Channel:\s*(.+)", blk)
            if m_ch:
                ch_s = m_ch.group(1).strip()
                info["channel"] = ch_s
                info["band"] = "5GHz" if "5GHz" in ch_s else ("6GHz" if "6GHz" in ch_s else "2.4GHz")
            m_sec = re.search(r"Security:\s*(.+)", blk)
            if m_sec:
                info["security"] = m_sec.group(1).strip()
            m_sig = re.search(r"Signal / Noise:\s*(-?\d+)\s*dBm\s*/\s*(-?\d+)\s*dBm", blk)
            if m_sig:
                rssi, noise = int(m_sig.group(1)), int(m_sig.group(2))
                info["rssi_dbm"] = rssi
                info["noise_dbm"] = noise
                info["snr_db"] = rssi - noise
                # Map RSSI [-90, -35] to [0, 100]%
                info["quality_pct"] = max(0, min(100, int(round((rssi + 90) * (100.0 / 55.0)))))
            m_tx = re.search(r"Transmit Rate:\s*(\d+)", blk)
            if m_tx:
                info["tx_rate_mbps"] = int(m_tx.group(1))
    except Exception:
        pass
    info["saved_networks"] = _read_saved_wifi_networks(wifi_dev)
    _WIFI_CACHE["ts"] = now
    _WIFI_CACHE["data"] = dict(info)
    return info


def _sample_network_once(*, force_wifi: bool = False) -> dict[str, Any]:
    wifi_dev = _detect_wifi_device()
    rx, tx, ifaces = _read_net_counters()
    now = time.monotonic()
    sampled_at: float | None = time.time()
    down_bps: float | None = None
    up_bps: float | None = None
    with _NET_LOCK:
        prev_ts = float(_NET_PREV["ts"])
        if rx is None or tx is None:
            down_bps = up_bps = None
            sampled_at = None  # Keep the last measured counters for recovery, not as a new sample.
        elif prev_ts > 0 and (now - prev_ts) >= 0.45:
            dt_s = now - prev_ts
            down_bps = max(0.0, (rx - int(_NET_PREV["rx"])) / dt_s)
            up_bps = max(0.0, (tx - int(_NET_PREV["tx"])) / dt_s)
            _NET_PREV["ts"] = now
            _NET_PREV["rx"] = rx
            _NET_PREV["tx"] = tx
            _NET_HISTORY.append(
                {
                    "ts": dt.datetime.now().strftime("%H:%M:%S"),
                    "down_kbps": round(down_bps / 1024.0, 1),
                    "up_kbps": round(up_bps / 1024.0, 1),
                }
            )
        elif prev_ts == 0:
            _NET_PREV["ts"] = now
            _NET_PREV["rx"] = rx
            _NET_PREV["tx"] = tx
        elif _NET_LATEST["data"] is not None:
            down_bps = _NET_LATEST["data"].get("down_bps")
            up_bps = _NET_LATEST["data"].get("up_bps")
            sampled_at = _NET_LATEST["data"].get("counter_sample_at")
        history = list(_NET_HISTORY)

    wifi = _read_wifi_info(wifi_dev, force=force_wifi)
    proxy_1082 = False
    try:
        with socket.create_connection(("127.0.0.1", 1082), timeout=0.4):
            proxy_1082 = True
    except OSError:
        pass

    out = {
        "down_bps": round(down_bps, 1) if down_bps is not None else None,
        "up_bps": round(up_bps, 1) if up_bps is not None else None,
        "counter_sample_at": sampled_at,
        "total_rx_bytes": rx,
        "total_tx_bytes": tx,
        "total_rx_gb": round(rx / 1e9, 2) if rx is not None else None,
        "total_tx_gb": round(tx / 1e9, 2) if tx is not None else None,
        "interfaces": ifaces[:6],
        "history": history,
        "wifi": wifi,
        "proxy_1082_alive": proxy_1082,
    }
    with _NET_LOCK:
        if now >= _NET_LATEST["ts"]:
            _NET_LATEST.update(ts=now, data=out)
    return dict(out)


def hardware_detail_active() -> bool:
    with _DETAIL_LOCK:
        return time.monotonic() < _DETAIL_UNTIL


def hardware_sample_interval() -> float:
    return 2.0 if hardware_detail_active() else 8.0


def note_hardware_detail() -> None:
    global _DETAIL_UNTIL
    with _DETAIL_LOCK:
        now = time.monotonic()
        became_active = now >= _DETAIL_UNTIL
        _DETAIL_UNTIL = now + 12.0
    if became_active:
        _DETAIL_NETWORK_WAKE.set()
        _DETAIL_HARDWARE_WAKE.set()
        _DETAIL_CPU_WAKE.set()
        _DETAIL_MEMORY_WAKE.set()
        _DETAIL_SENSOR_WAKE.set()


def sample_network_and_wifi(*, force_wifi: bool = False) -> dict[str, Any]:
    ensure_background_sampler()
    now = time.monotonic()
    if not force_wifi:
        with _NET_LOCK:
            max_age = 6.0 if hardware_detail_active() else 14.0
            if _NET_LATEST["data"] is not None and (now - float(_NET_LATEST["ts"])) < max_age:
                return dict(_NET_LATEST["data"])
    return _sample_network_once(force_wifi=force_wifi)


def peek_network_and_wifi() -> dict[str, Any]:
    """Return the background sample without starting another blocking network scan."""
    ensure_background_sampler()
    with _NET_LOCK:
        max_age = 6.0 if hardware_detail_active() else 14.0
        if _NET_LATEST['data'] is not None and time.monotonic() - float(_NET_LATEST['ts']) < max_age:
            return dict(_NET_LATEST['data'])
    return {'sample_state': 'pending'}


def ping_targets() -> dict[str, Any]:
    wifi = _read_wifi_info(_detect_wifi_device())
    gw = wifi.get("gateway") or "192.0.2.15"
    peer_ip = "192.0.2.12" if "mini" in socket.gethostname().lower() else "192.0.2.11"
    targets = [
        ("路由器网关", gw),
        ("公网 DNS (阿里)", "223.5.5.5"),
        ("Tailscale 对端", peer_ip),
    ]
    results = []
    for label, host in targets:
        ms = None
        ok = False
        try:
            p = subprocess.run(["/sbin/ping", "-c", "2", "-W", "1200", host], capture_output=True, text=True, timeout=5)
            if p.returncode == 0:
                m = re.search(r"round-trip.*=\s*[0-9.]+/([0-9.]+)/", p.stdout)
                if m:
                    ms = round(float(m.group(1)), 1)
                ok = True
        except Exception:
            pass
        results.append({"label": label, "host": host, "ok": ok, "avg_ms": ms})
    return {"ok": all(item["ok"] for item in results), "checked_at": dt.datetime.now().isoformat(timespec="seconds"), "results": results}


def scan_nearby_wifi() -> dict[str, Any]:
    nets: list[dict[str, Any]] = []
    for helper_name in ("mini_wifi_helper", "wifi_helper"):
        helper = STATE_DIR / helper_name
        if helper.is_file():
            try:
                raw = subprocess.check_output([str(helper), "scan"], timeout=10, text=True)
                hd = json.loads(raw)
                saved = hd.get("saved_networks") if isinstance(hd.get("saved_networks"), list) else _read_saved_wifi_networks(_detect_wifi_device())
                if isinstance(hd.get("networks"), list) and hd["networks"]:
                    return {
                        "ok": True,
                        "source": "corewlan_helper",
                        "current_ssid": hd.get("current_ssid") or "",
                        "saved_networks": saved[:24],
                        "networks": hd["networks"][:30],
                        "count": len(hd["networks"][:30]),
                    }
            except Exception:
                pass
    saved = _read_saved_wifi_networks(_detect_wifi_device())
    try:
        sp = subprocess.check_output(["/usr/sbin/system_profiler", "SPAirPortDataType"], timeout=10, text=True)
        idx = sp.find("Other Local Wi-Fi Networks:")
        if idx != -1:
            blk = sp[idx:]
            cur: dict[str, Any] | None = None
            for raw in blk.splitlines()[1:]:
                s = raw.strip()
                if not s:
                    continue
                if raw.startswith("              ") and not raw.startswith("                ") and s.endswith(":"):
                    if cur:
                        nets.append(cur)
                    name = s.rstrip(":")
                    cur = {"ssid": name if name != "<redacted>" else "隐藏名称热点", "phy": "", "channel": "", "rssi": None, "security": ""}
                elif cur:
                    if s.startswith("PHY Mode:"):
                        cur["phy"] = s.split(":", 1)[1].strip()
                    elif s.startswith("Channel:"):
                        cur["channel"] = s.split(":", 1)[1].strip()
                    elif s.startswith("Security:"):
                        cur["security"] = s.split(":", 1)[1].strip()
                    elif s.startswith("Signal / Noise:"):
                        ms = re.search(r"(-?\d+)\s*dBm", s)
                        if ms:
                            cur["rssi"] = int(ms.group(1))
            if cur:
                nets.append(cur)
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:160], "networks": []}
    nets.sort(key=lambda x: x["rssi"] if x.get("rssi") is not None else -999, reverse=True)
    return {"ok": True, "count": len(nets), "saved_networks": saved[:24], "networks": nets[:15]}


WIFI_ASSOCIATION_SH = r'''
wifi_ssid() {
    for helper in "$HOME/Library/Application Support/DualMacAgents/mini_wifi_helper" \
                  "$HOME/Library/Application Support/DualMacAgents/wifi_helper"; do
        [ -x "$helper" ] || continue
        name=$("$helper" status 2>/dev/null | /usr/bin/python3 -c '
import json, sys
info = json.load(sys.stdin)
name = info.get("ssid") or ""
if info.get("ok") and info.get("iface") == sys.argv[1] and name.lower() not in ("<redacted>", "redacted"):
    print(name)
' "$1" 2>/dev/null)
        if [ -n "$name" ]; then printf '%s\n' "$name"; return; fi
    done
    /usr/sbin/networksetup -getairportnetwork "$1" 2>/dev/null | /usr/bin/sed -En 's/^Current (Wi-Fi|AirPort) Network: //p'
}
'''

WIFI_SWITCH_SH = WIFI_ASSOCIATION_SH + r'''
old=$(wifi_ssid "$1")
[ "$old" = "$2" ] && exit 0
sleep 1
result=$(/usr/sbin/networksetup -setairportnetwork "$@" 2>&1)
rc=$?
sleep 10
current=$(wifi_ssid "$1")
if [ -n "$old" ] && [ "$old" != "$current" ]; then
    if [ "$rc" -ne 0 ] || printf '%s' "$result" | /usr/bin/grep -Eqi 'could not|failed|error' ||
       { [ -n "$current" ] && [ "$current" != "$2" ]; } ||
       { ! /sbin/ping -c 1 -W 1200 192.0.2.12 >/dev/null 2>&1 &&
         ! /sbin/ping -c 1 -W 1200 192.0.2.16 >/dev/null 2>&1; }; then
        /usr/sbin/networksetup -setairportnetwork "$1" "$old"
    fi
fi
'''


def wifi_association() -> dict[str, Any]:
    dev = _detect_wifi_device()
    try:
        observed = subprocess.check_output(
            ["/bin/sh", "-c", WIFI_ASSOCIATION_SH + 'wifi_ssid "$1"', "sh", dev],
            text=True, stderr=subprocess.DEVNULL, timeout=4,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        observed = ""
    return {"ok": True, "host": "mini", "ssid": observed, "verified": bool(observed)}


def switch_wifi_safe(ssid: str, password: str = "") -> dict[str, Any]:
    """Schedule a safe Wi-Fi switch on Mini with automatic 10s connectivity rollback."""
    ssid_clean = (ssid or "").strip()
    if not ssid_clean:
        return {"ok": False, "reason": "ssid_required"}
    if any(c in ssid_clean or c in (password or "") for c in ("\r", "\n", "\x00")):
        return {"ok": False, "reason": "invalid_wifi_input"}
    dev = _detect_wifi_device()
    args = ["/bin/sh", "-c", WIFI_SWITCH_SH, "sh", dev, ssid_clean]
    if password:
        args.append(password)
    try:
        subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return {"ok": True, "status": "scheduled", "host": "mini", "ssid": ssid_clean, "device": dev}
    except OSError:
        return {"ok": False, "status": "failed", "reason": "wifi_worker_failed"}


def launch_allowlisted(kind: str, value: str) -> dict[str, Any]:
    """Strictly allowlisted remote URL/App launcher on Mac mini (replaces SSH open)."""
    kind = (kind or "").strip()
    value = (value or "").strip()
    if kind == "url":
        parsed = urllib.parse.urlparse(value)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() not in SAFE_LAUNCH_URL_HOSTS:
            return {"ok": False, "reason": "url_not_allowlisted"}
        p = subprocess.run(["/usr/bin/open", "-a", "Google Chrome", value], capture_output=True, text=True, timeout=8)
        if p.returncode != 0:
            p = subprocess.run(["/usr/bin/open", value], capture_output=True, text=True, timeout=8)
        return {"ok": p.returncode == 0, "kind": kind, "value": value}
    if kind == "media_url":
        parsed = urllib.parse.urlparse(value)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() not in SAFE_LAUNCH_URL_HOSTS:
            return {"ok": False, "reason": "url_not_allowlisted"}
        chrome_bin = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        if not pathlib.Path(chrome_bin).is_file():
            return {"ok": False, "reason": "chrome_not_found"}
        MEDIA_CHROME_PROFILE.mkdir(mode=0o700, exist_ok=True)
        subprocess.Popen(
            [
                chrome_bin,
                f"--user-data-dir={MEDIA_CHROME_PROFILE}",
                f"--remote-debugging-port={MEDIA_CHROME_CDP_PORT}",
                "--remote-debugging-address=127.0.0.1",
                "--no-first-run",
                "--disable-sync",
                "--disable-background-mode",
                value,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return {"ok": True, "kind": kind, "value": value, "cdp_port": MEDIA_CHROME_CDP_PORT}
    if kind == "app":
        if value not in SAFE_LAUNCH_APPS:
            return {"ok": False, "reason": "app_not_allowlisted"}
        if value == "iFan":
            v = subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "/Applications/iFan.app"], capture_output=True, text=True, timeout=6)
            if v.returncode != 0:
                return {"ok": False, "reason": "ifan_signature_invalid"}
            dv = subprocess.run(["/usr/bin/codesign", "-dv", "--verbose=4", "/Applications/iFan.app"], capture_output=True, text=True, timeout=6)
            meta_lines = set((dv.stdout + "\n" + dv.stderr).splitlines())
            if "Identifier=com.better365.iFanOffline" not in meta_lines or "TeamIdentifier=4K6FWZU8C4" not in meta_lines:
                return {"ok": False, "reason": "ifan_identity_mismatch"}
            p = subprocess.run(["/usr/bin/open", "-ga", "/Applications/iFan.app"], capture_output=True, text=True, timeout=8)
            return {"ok": p.returncode == 0, "status": "opened" if p.returncode == 0 else "failed", "app": value}
        p = subprocess.run(["/usr/bin/open", "-a", value], capture_output=True, text=True, timeout=8)
        return {"ok": p.returncode == 0, "kind": kind, "app": value}
    return {"ok": False, "reason": "unknown_launch_kind"}


def run_hermes_cron_job(job_id: str) -> dict[str, Any]:
    job_id = (job_id or "").strip()
    if not job_id or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", job_id):
        return {"ok": False, "reason": "invalid_job_id"}
    hermes_bin = HOME / ".local/bin/hermes"
    if not hermes_bin.is_file():
        return {"ok": False, "reason": "hermes_not_found"}
    try:
        p = subprocess.run([str(hermes_bin), "cron", "run", job_id], capture_output=True, text=True, timeout=25)
        return {"ok": p.returncode == 0, "status": "submitted" if p.returncode == 0 else "failed", "job_id": job_id, "stderr": (p.stderr or "").strip()[:180]}
    except subprocess.TimeoutExpired:
        return {"ok": True, "status": "submitted", "job_id": job_id, "note": "running_async"}
    except Exception as exc:
        return {"ok": False, "reason": str(exc)[:140]}


def sample_skill_root_revision() -> str | None:
    global _SKILL_ROOT_REVISION
    try:
        from skill_inventory import SOURCE_PATHS
        rows = []
        for folders in SOURCE_PATHS.values():
            for folder in folders:
                try:
                    info = (HOME / folder).stat()
                    rows.append((folder, info.st_mtime_ns, info.st_size))
                except OSError:
                    rows.append((folder, 0, 0))
        revision = hashlib.sha256(repr(rows).encode()).hexdigest()[:16]
        with _SKILLS_CACHE_LOCK:
            if _SKILL_ROOT_REVISION is not None and _SKILL_ROOT_REVISION != revision:
                _SKILLS_CACHE["ts"] = 0.0
            _SKILL_ROOT_REVISION = revision
        return revision
    except (ImportError, OSError, ValueError):
        return None


def sample_skills_local() -> dict[str, Any]:
    now = time.monotonic()
    with _SKILLS_CACHE_LOCK:
        if _SKILLS_CACHE["data"] is not None and now - _SKILLS_CACHE["ts"] < 30:
            return dict(_SKILLS_CACHE["data"])
    try:
        from skill_inventory import collect_installed_skills
        inventory = collect_installed_skills(HOME)
        result = {"ok": True, "host": "mini", "rows": inventory["rows"], "sources": inventory["sources"],
                  "sampled_at": dt.datetime.now().isoformat(timespec="seconds")}
    except (ImportError, OSError, ValueError, TypeError, KeyError):
        return {"ok": False, "reason": "skill_inventory_unavailable"}
    with _SKILLS_CACHE_LOCK:
        _SKILLS_CACHE.update(ts=now, data=result)
    return result


def sample_transcription_progress() -> dict[str, Any]:
    try:
        from transcription_progress import read_progress
        return read_progress()
    except Exception:
        return {"source": "unreadable", "tasks": []}


def sample_hermes_turn_state() -> dict[str, Any]:
    global _TURN_SNAPSHOT
    try:
        from workspace_routes import hermes_turn_leases
        from hermes_request_events import read_lifecycle
        now = dt.datetime.now().astimezone()
        rows, source = hermes_turn_leases(HOME, now)
        requests, request_source = read_lifecycle(HOME, now)
        sessions = sorted((row["session"], row["at"]) for row in rows)
        request_states = sorted((session, row["request"], row["status"], row["at"])
                                for (_, session), items in requests.items() for row in items)
        with _TURN_SNAPSHOT_LOCK:
            previous, _TURN_SNAPSHOT = _TURN_SNAPSHOT, (source, sessions, request_source, request_states)
        if previous is not None and previous != _TURN_SNAPSHOT:
            with _MONITOR_CACHE_LOCK:
                _MONITOR_CACHE["ts"] = 0.0
        return {"source": source, "sessions": sessions, "request_source": request_source, "requests": request_states}
    except Exception:
        return {"source": "unreadable", "sessions": [], "request_source": "unreadable", "requests": []}


def sample_gateway_activity() -> dict[str, Any]:
    try:
        from live_request_events import read_recent_provider_receipts, sample_route_activity
        from model_gateway_runtime import data_directory
    except ImportError:
        return {"source": "unavailable", "routes": []}
    now = dt.datetime.now().astimezone()
    result = {**sample_route_activity(now, HOME),
              "provider_receipts": read_recent_provider_receipts(data_directory() / "usage.jsonl", now)}
    try:
        from route_verification import mini_sample
        result["verification"] = mini_sample(home=HOME)
    except (ImportError, OSError, ValueError, TypeError, KeyError, OverflowError):
        result["verification"] = {"state": "unavailable", "items": []}
    return result


def sample_monitor_local() -> dict[str, Any]:
    now = time.monotonic()
    with _MONITOR_CACHE_LOCK:
        if _MONITOR_CACHE["data"] is not None and (now - float(_MONITOR_CACHE["ts"])) < 10.0:
            return dict(_MONITOR_CACHE["data"])
    here = pathlib.Path(__file__).resolve().parent
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    try:
        import monitor_usage  # type: ignore

        snap = monitor_usage.local_snapshot()
        with _MONITOR_CACHE_LOCK:
            _MONITOR_CACHE["ts"] = now
            _MONITOR_CACHE["data"] = snap
        return dict(snap)
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:160]}


def read_quant_night_status(folder_name: str) -> dict[str, Any]:
    name = (folder_name or "").strip()
    if not re.fullmatch(r"[0-9]{8}-[A-Za-z0-9_-]{1,40}", name):
        return {"ok": False, "reason": "invalid_folder"}
    base = HOME / "Desktop/Workspace/projects/project-0072-量化研究工作台/data/night-runs"
    fp = (base / name / "status.json").resolve()
    if base.resolve() not in fp.parents or not fp.is_file():
        return {"ok": False, "reason": "not_found"}
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception as exc:
        return {"ok": False, "reason": str(exc)[:120]}
    return {"ok": False, "reason": "invalid_json"}


def control_quant_swarm(action: str) -> dict[str, Any]:
    if action not in ("start", "stop"):
        return {"ok": False, "reason": "unknown_swarm_action"}
    root = HOME / "Desktop/Workspace/projects/project-0072-量化研究工作台"
    runtime = root / "runtime"
    script = "integrations/multi_workspace_factor_swarm.py"
    py_bin = root / ".venv-mini/bin/python"
    if not root.is_dir() or not py_bin.is_file():
        return {"ok": False, "reason": "quant_runtime_missing"}
    runtime.mkdir(parents=True, exist_ok=True)
    try:
        with (runtime / "multi_workspace_swarm.control.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            stop_flag = runtime / "multi_workspace_swarm.stop"
            if action == "stop":
                stop_flag.touch()
                return {"ok": True, "action": "stop", "status": "stop_requested"}
            ps = subprocess.run(["/bin/ps", "-axo", "command="], text=True, capture_output=True, check=True, timeout=5)
            running = any(script in row.split() or str(root / script) in row.split() for row in ps.stdout.splitlines())
            if not running:
                if stop_flag.exists():
                    stop_flag.unlink()
                with (runtime / "multi-workspace-swarm.log").open("ab") as log:
                    subprocess.Popen(
                        [str(py_bin), "-u", script, "--workers", "4", "--cands-per-lane", "3", "--max-waves", "200", "--stop-hour", "8"],
                        cwd=str(root),
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        stdin=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                return {"ok": True, "action": "start", "status": "started"}
            return {"ok": True, "action": "start", "status": "already_running"}
    except Exception as exc:
        return {"ok": False, "reason": str(exc)[:160]}


def manage_wifi(action: str) -> dict[str, Any]:
    dev = _detect_wifi_device()
    is_mini = "mini" in socket.gethostname().lower()
    if is_mini and action == "off":
        return {"ok": False, "reason": "mini_wifi_off_blocked_to_prevent_disconnect"}

    def run(cmd):
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=6)
            return p.returncode == 0 and not re.search(r"failed|error", p.stdout + p.stderr, re.IGNORECASE)
        except (OSError, subprocess.TimeoutExpired):
            return False

    if action in ("on", "off", "reconnect"):
        power_cmd = ["/usr/sbin/networksetup", "-setairportpower", dev]
        off_ok = True
        if action == "reconnect":
            off_ok = run([*power_cmd, "off"])
            time.sleep(1.5)
        requested_on = action != "off"
        set_ok = run([*power_cmd, "on" if requested_on else "off"])
        if action == "reconnect":
            time.sleep(2.0)
        wifi = _read_wifi_info(dev, force=True)
        ok = off_ok and set_ok and wifi["power_on"] is requested_on
        if action == "reconnect":
            ok = ok and wifi["connected"]
        with _NET_LOCK:
            _NET_LATEST["data"] = None
        return {"ok": ok, "action": action, "device": dev, "wifi": wifi}
    if action == "flush_dns":
        return {"ok": run(["/usr/bin/dscacheutil", "-flushcache"]), "action": action}
    return {"ok": False, "reason": "unknown_wifi_action", "action": action}


def load_or_create_token() -> str:
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    if TOKEN_FILE.is_file():
        t = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if t:
            return t
    tok = os.urandom(24).hex()
    TOKEN_FILE.write_text(tok + "\n", encoding="utf-8")
    os.chmod(TOKEN_FILE, 0o600)
    return tok


def _read_cpu_ticks() -> float | None:
    global _CPU_TICKS
    try:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        lib.mach_host_self.restype = ctypes.c_uint
        lib.host_statistics.argtypes = (ctypes.c_uint, ctypes.c_int, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint))
        ticks = (ctypes.c_uint * 4)()
        count = ctypes.c_uint(4)
        if lib.host_statistics(lib.mach_host_self(), 3, ticks, ctypes.byref(count)) or count.value != 4:
            return None
        previous, _CPU_TICKS = _CPU_TICKS, tuple(ticks)
        if previous is not None:
            diffs = [(new - old) % (1 << 32) for new, old in zip(_CPU_TICKS, previous)]
            if sum(diffs):
                return round((sum(diffs) - diffs[2]) * 100 / sum(diffs), 1)
    except (OSError, AttributeError):
        pass
    return None


def _fallback_cpu() -> float | None:
    with _CPU_TICKS_LOCK:
        return _read_cpu_ticks()


def _sample_fast_cpu() -> None:
    value = _fallback_cpu()
    sample = {"cpu_pct": value, "cpu_sampled_at": dt.datetime.now().isoformat(timespec="seconds") if value is not None else None}
    with _FAST_HW_LOCK:
        _FAST_HW["cpu"] = sample


def _vm_used_bytes(vm: str, total: int) -> int | None:
    match = re.search(r"page size of (\d+) bytes", vm)
    if not match or total <= 0:
        return None
    page_size = int(match[1])
    pages = {k.strip(): int(v) for k, v in re.findall(r"([^\n:]+):\s+(\d+)\.", vm)}
    fields = ("Anonymous pages", "Pages wired down", "Pages occupied by compressor")
    if page_size not in (4096, 16384) or not all(key in pages for key in fields):
        return None
    used = sum(pages[key] for key in fields) * page_size
    return used if 0 <= used <= total else None


def _sample_fast_memory() -> None:
    sample: dict[str, Any] = {"memory_pct": None, "memory_used_gb": None, "memory_total_gb": None, "swap_used_gb": None, "memory_sampled_at": None}
    try:
        if _p49_hw is not None and _HW is not None:
            metrics, _ = _p49_hw.memory_fields(_p49_hw.run, _HW.total)
            for field, key in (("memory_pct", "memory"), ("memory_used_gb", "memory_used"),
                               ("memory_total_gb", "memory_total"), ("swap_used_gb", "memory_swap")):
                sample[field] = (metrics.get(key) or {}).get("value")
            if sample["memory_pct"] is not None:
                sample["memory_sampled_at"] = dt.datetime.now().isoformat(timespec="seconds")
        else:
            total = int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"], timeout=3))
            vm = subprocess.check_output(["/usr/bin/vm_stat"], timeout=3).decode()
            used = _vm_used_bytes(vm, total)
            if used is None:
                raise ValueError("invalid memory sample")
            sample.update(memory_pct=round(100 * used / total, 1), memory_used_gb=round(used / 2**30, 2),
                          memory_total_gb=round(total / 2**30, 2), memory_sampled_at=dt.datetime.now().isoformat(timespec="seconds"))
            try:
                swap = subprocess.check_output(["/usr/sbin/sysctl", "-n", "vm.swapusage"], timeout=3).decode()
                match = re.search(r"used\s*=\s*([0-9.]+)([MG])", swap)
                if match:
                    sample["swap_used_gb"] = round(float(match[1]) / (1024 if match[2] == "M" else 1), 3)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
    except (OSError, ValueError, TypeError, AttributeError, KeyError, subprocess.SubprocessError):
        pass
    with _FAST_HW_LOCK:
        _FAST_HW["memory"] = sample


def _with_fast_hardware(snapshot: dict[str, Any]) -> dict[str, Any]:
    result = dict(snapshot)
    with _FAST_HW_LOCK:
        smc = _FAST_HW.get("smc")
        for key, sample in _FAST_HW.items():
            if key != "smc":
                result.update(sample)
    if not smc:
        return result
    if smc.get("sensor_state") == "apple_smc":
        result.update(smc)
    elif smc.get("sensor_state") == "read_failed" and result.get("temperature_c") is None and result.get("fan_rpm") is None:
        result.update(smc)
    return result


def _record_fan_observation(result: dict[str, Any]) -> None:
    if result.get("ok") is not True:
        return
    stamp = result.get("sampled_at")
    if not isinstance(stamp, (int, float)) or isinstance(stamp, bool) or not 0 < stamp <= time.time() + 5:
        return
    rpm, temperature = result.get("rpm"), result.get("temperature_c")
    if not isinstance(rpm, (int, float)) or isinstance(rpm, bool) or not 0 <= rpm <= 20000:
        rpm = None
    if not isinstance(temperature, (int, float)) or isinstance(temperature, bool) or not 0 < temperature < 130:
        temperature = None
    if rpm is None and temperature is None:
        return
    reading = {"fan_rpm": rpm, "temperature_c": temperature,
               "sensor_sampled_at": dt.datetime.fromtimestamp(stamp).isoformat(timespec="seconds"),
               "sensor_state": "ifan_last_observation"}
    with _FAST_HW_LOCK:
        previous = _FAST_HW.get("fan_observation", {})
        if reading["sensor_sampled_at"] >= previous.get("sensor_sampled_at", ""):
            _FAST_HW["fan_observation"] = reading


def _decode_smc(kind: str, raw: bytes) -> float | None:
    if kind == "flt " and len(raw) == 4:
        value = struct.unpack("<f", raw)[0]
    elif kind in ("ui8 ", "ui16", "ui32"):
        value = int.from_bytes(raw, "big")
    elif kind == "fpe2" and len(raw) == 2:
        value = int.from_bytes(raw, "big") / 4
    elif kind == "sp78" and len(raw) == 2:
        value = int.from_bytes(raw, "big", signed=True) / 256
    else:
        return None
    return float(value) if math.isfinite(value) else None


class _SmcVersion(ctypes.Structure):
    _fields_ = [("major", ctypes.c_uint8), ("minor", ctypes.c_uint8), ("build", ctypes.c_uint8),
                ("reserved", ctypes.c_uint8), ("release", ctypes.c_uint16)]


class _SmcLimits(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint16), ("length", ctypes.c_uint16), ("cpu", ctypes.c_uint32),
                ("gpu", ctypes.c_uint32), ("memory", ctypes.c_uint32)]


class _SmcKeyInfo(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("type", ctypes.c_uint32), ("attributes", ctypes.c_uint8)]


class _SmcPacket(ctypes.Structure):
    _fields_ = [("key", ctypes.c_uint32), ("version", _SmcVersion), ("limits", _SmcLimits), ("info", _SmcKeyInfo),
                ("result", ctypes.c_uint8), ("status", ctypes.c_uint8), ("opcode", ctypes.c_uint8),
                ("index", ctypes.c_uint32), ("data", ctypes.c_uint8 * 32)]


class AppleSmc:
    """Read-only AppleSMC temperature and fan speed. Write opcode 6 is never used."""

    def __init__(self) -> None:
        self.io: ctypes.CDLL | None = None
        self.conn = ctypes.c_uint(0)
        self.available = False
        self.temp_keys: list[str] = []
        self.fan_key: str | None = None
        self._scanned_at = 0.0

    def _open(self) -> bool:
        if self.available:
            return True
        try:
            io = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
            lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            io.IOServiceMatching.argtypes = [ctypes.c_char_p]
            io.IOServiceMatching.restype = ctypes.c_void_p
            io.IOServiceGetMatchingService.argtypes = [ctypes.c_uint, ctypes.c_void_p]
            io.IOServiceGetMatchingService.restype = ctypes.c_uint
            io.IOServiceOpen.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint)]
            io.IOConnectCallStructMethod.argtypes = [
                ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t)
            ]
            lib.mach_task_self.restype = ctypes.c_uint
            if ctypes.sizeof(_SmcPacket) != 80:
                return False
            service = io.IOServiceGetMatchingService(0, io.IOServiceMatching(b"AppleSMC"))
            if not service:
                return False
            result = io.IOServiceOpen(service, lib.mach_task_self(), 0, ctypes.byref(self.conn))
            io.IOObjectRelease(service)
            if result != 0:
                return False
            self.io = io
            self.available = True
            return True
        except (OSError, AttributeError):
            self.available = False
            return False

    def _call(self, packet):
        if packet.opcode not in (5, 8, 9):
            raise ValueError("SMC write is not permitted")
        out = _SmcPacket()
        size = ctypes.c_size_t(ctypes.sizeof(out))
        status = self.io.IOConnectCallStructMethod(self.conn, 2, ctypes.byref(packet), ctypes.sizeof(packet), ctypes.byref(out), ctypes.byref(size))
        return out if status == 0 and out.result == 0 and size.value == 80 else None

    def _read(self, key: str) -> tuple[str | None, float | None]:
        packet = _SmcPacket()
        packet.key = int.from_bytes(key.encode("ascii"), "big")
        packet.opcode = 9
        info = self._call(packet)
        if not info or not 0 < info.info.size <= 32:
            return None, None
        kind = info.info.type.to_bytes(4, "big").decode("ascii", errors="replace")
        packet = _SmcPacket()
        packet.key = int.from_bytes(key.encode("ascii"), "big")
        packet.info.size = info.info.size
        packet.opcode = 5
        out = self._call(packet)
        if not out:
            return kind, None
        return kind, _decode_smc(kind, bytes(out.data)[:info.info.size])

    def _scan(self) -> None:
        _kind, total = self._read("#KEY")
        temps: list[str] = []
        fan = None
        if isinstance(total, float) and 0 < total <= 6000:
            for index in range(int(total)):
                packet = _SmcPacket()
                packet.opcode = 8
                packet.index = index
                row = self._call(packet)
                if not row:
                    continue
                key = row.key.to_bytes(4, "big").decode("ascii", errors="replace")
                if key.startswith("T") and len(temps) < 256:
                    temps.append(key)
                elif key == "F0Ac" or (fan is None and key == "F1Ac"):
                    fan = key
        self.temp_keys = temps
        self.fan_key = fan

    def sample(self) -> dict[str, Any] | None:
        if not self._open():
            return None
        now = time.monotonic()
        if now - self._scanned_at >= 60 or not (self.temp_keys or self.fan_key):
            self._scan()
            self._scanned_at = now
        temps = []
        for key in self.temp_keys:
            _kind, value = self._read(key)
            if value is not None and 0 < value < 130:
                temps.append(value)
        fan = None
        if self.fan_key:
            _kind, value = self._read(self.fan_key)
            if value is not None and 0 <= value <= 20000:
                fan = round(value, 1)
        if not temps and fan is None:
            return None
        return {
            "temperature_c": round(max(temps), 1) if temps else None,
            "fan_rpm": fan,
            "sensor_sampled_at": dt.datetime.now().isoformat(timespec="seconds"),
            "sensor_state": "apple_smc",
        }

    def close(self) -> None:
        if self.available and self.io is not None:
            self.io.IOServiceClose(self.conn)
        self.available = False


_SMC = AppleSmc()


def _sample_smc() -> None:
    try:
        reading = _SMC.sample()
    except (OSError, ValueError, TypeError, AttributeError):
        reading = None
        _SMC.close()
    with _FAST_HW_LOCK:
        _FAST_HW["smc"] = reading or {
            "temperature_c": None,
            "fan_rpm": None,
            "sensor_sampled_at": None,
            "sensor_state": "read_failed",
        }


def _fallback_gpu() -> float | None:
    try:
        raw = subprocess.check_output(["/usr/sbin/ioreg", "-r", "-c", "IOAccelerator", "-d", "1", "-a"], timeout=2)
        for row in plistlib.loads(raw):
            value = (row.get("PerformanceStatistics") or {}).get("Device Utilization %")
            if isinstance(value, (int, float)) and 0 <= value <= 100:
                return float(value)
    except (OSError, ValueError, subprocess.SubprocessError, plistlib.InvalidFileException):
        pass
    return None


def _fallback_hardware() -> dict[str, Any]:
    # Lightweight macOS stdlib hardware snapshot
    total_bytes = int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"], timeout=3).decode().strip())
    model = subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.model"], timeout=3).decode().strip()
    try:
        vm = subprocess.check_output(["/usr/bin/vm_stat"], timeout=3).decode()
        used_bytes = _vm_used_bytes(vm, total_bytes)
    except (OSError, ValueError, subprocess.SubprocessError):
        used_bytes = None
    swap_gb = None
    try:
        swap_raw = subprocess.check_output(["/usr/sbin/sysctl", "-n", "vm.swapusage"], timeout=3).decode()
        m_swap = re.search(r"used\s*=\s*([0-9.]+)([MG])", swap_raw)
        if m_swap:
            val = float(m_swap.group(1))
            swap_gb = round(val if m_swap.group(2) == "G" else val / 1024.0, 2)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    du = shutil.disk_usage("/")
    load1, load5, load15 = os.getloadavg()
    return {
        "model": model,
        "hostname": socket.gethostname(),
        "cpu_pct": _fallback_cpu(),
        "gpu_pct": _fallback_gpu(),
        "load_avg": [round(load1, 2), round(load5, 2), round(load15, 2)],
        "memory_pct": round(100.0 * used_bytes / total_bytes, 1) if used_bytes is not None else None,
        "memory_used_gb": round(used_bytes / 2**30, 2) if used_bytes is not None else None,
        "memory_total_gb": round(total_bytes / 2**30, 2),
        "swap_used_gb": swap_gb,
        "disk_free_gb": round(du.free / 1e9, 1),
        "disk_total_gb": round(du.total / 1e9, 1),
        "disk_used_pct": round(100.0 * du.used / du.total, 1),
        "temperature_c": None,
        "fan_rpm": None,
        "power_w": None,
        "battery_pct": None,
        "source": "host_statistics+IORegistry+vm_stat",
        "sensor_state": "collector_unavailable",
    }


def _sample_hardware_once(net_snap: dict[str, Any] | None = None) -> dict[str, Any]:
    if net_snap is None:
        net_snap = sample_network_and_wifi()
    snap: dict[str, Any] | None = None
    th_state, th_label = _read_macos_thermal_state()
    load1, load5, load15 = os.getloadavg()
    if _HW is not None:
        try:
            s = _HW.sample()
            m = s.get("metrics") or {}
            du = shutil.disk_usage("/")
            cpu_v = (m.get("cpu") or {}).get("value")
            if cpu_v is None:
                cpu_v = _fallback_cpu()
            # Zero is a valid network sample; an unavailable reading stays unavailable.
            eff_down = net_snap.get("down_bps")
            eff_up = net_snap.get("up_bps")
            snap = {
                "model": s.get("model"),
                "hostname": socket.gethostname(),
                "cpu_pct": cpu_v,
                "gpu_pct": (m.get("gpu") or {}).get("value"),
                "memory_pct": (m.get("memory") or {}).get("value"),
                "memory_used_gb": (m.get("memory_used") or {}).get("value"),
                "memory_total_gb": (m.get("memory_total") or {}).get("value"),
                "swap_used_gb": (m.get("memory_swap") or {}).get("value"),
                "load_avg": [round(load1, 2), round(load5, 2), round(load15, 2)],
                "thermal_state": th_state,
                "thermal_label": th_label,
                "disk_free_gb": round(du.free / 1e9, 1),
                "disk_total_gb": round(du.total / 1e9, 1),
                "disk_used_pct": round(100.0 * du.used / du.total, 1),
                "temperature_c": (m.get("temperature") or {}).get("value"),
                "fan_rpm": (m.get("fan") or {}).get("value"),
                "sensor_sampled_at": (m.get("temperature") or {}).get("observed_at"),
                "power_w": (m.get("power") or {}).get("value"),
                "net_down_bps": eff_down,
                "net_up_bps": eff_up,
                "battery_pct": (m.get("battery") or {}).get("value"),
                "connectivity": s.get("connectivity"),
                "source": "project-0049/hardware.py",
            }
        except Exception:
            pass
    if snap is None:
        snap = _fallback_hardware()
        snap["net_down_bps"] = net_snap["down_bps"]
        snap["net_up_bps"] = net_snap["up_bps"]
        snap["thermal_state"] = th_state
        snap["thermal_label"] = th_label
    snap["sampled_at"] = dt.datetime.now().isoformat(timespec="seconds")
    with _HW_LOCK:
        _HW_HISTORY.append(
            {
                "ts": dt.datetime.now().strftime("%H:%M:%S"),
                "cpu_pct": snap.get("cpu_pct"),
                "mem_pct": snap.get("memory_pct"),
                "gpu_pct": snap.get("gpu_pct"),
                "temperature_c": snap.get("temperature_c"),
                "fan_rpm": snap.get("fan_rpm"),
            }
        )
        snap["history"] = list(_HW_HISTORY)
        _HW_LATEST["ts"] = time.monotonic()
        _HW_LATEST["data"] = snap
    return dict(snap)


def sample_hardware() -> dict[str, Any]:
    ensure_background_sampler()
    now = time.monotonic()
    with _HW_LOCK:
        # Background sampler refreshes continuously (~2-4s per SMC cycle); serve latest reading immediately
        if _HW_LATEST["data"] is not None and (now - float(_HW_LATEST["ts"])) < 15.0:
            return _with_fast_hardware(_HW_LATEST["data"])
    return _with_fast_hardware(_sample_hardware_once())


def peek_hardware() -> dict[str, Any]:
    """Return independent background readings while the slow sensor sampler warms up."""
    ensure_background_sampler()
    with _HW_LOCK:
        if _HW_LATEST['data'] is not None and time.monotonic() - float(_HW_LATEST['ts']) < 15.0:
            return _with_fast_hardware(_HW_LATEST['data'])
    return _with_fast_hardware({'sample_state': 'pending'})


def ensure_background_sampler(*, watch_gateway: bool = False) -> None:
    """Sample visible hardware more frequently while retaining a low-rate background baseline."""
    global _BG_STARTED
    if _BG_STARTED:
        return
    with _BG_LOCK:
        if _BG_STARTED:
            return
        _BG_STARTED = True

        def sample_fast_hardware():
            with _NET_LOCK:
                network = dict(_NET_LATEST["data"] or {"down_bps": 0.0, "up_bps": 0.0})
            _sample_hardware_once(network)

        def poll(jobs):
            due = [0.0] * len(jobs)
            while True:
                for i, (key, interval, read) in enumerate(jobs):
                    now = time.monotonic()
                    if now < due[i]:
                        continue
                    due[i] = now + interval
                    try:
                        value = read()
                    except Exception:
                        with _SLOW_LOCK:
                            _SLOW_CACHE.pop(key, None)
                        continue
                    if key:
                        with _SLOW_LOCK:
                            _SLOW_CACHE[key] = value
                time.sleep(max(0.05, min(due) - time.monotonic()))

        def poll_detail(read, wake):
            while True:
                wake.clear()
                try:
                    read()
                except Exception:
                    pass
                wake.wait(hardware_sample_interval())

        slow_jobs = (
            ("top_processes", 4, lambda: sample_top_processes(12)),
            ("factor_swarm", 4, sample_factor_swarm_status),
            ("stock", 6, sample_stock_health),
            ("launch_agents", 10, lambda: sample_launch_agents("mini")),
            ("hermes_crons", 10, sample_hermes_crons),
            ("self_heal", 10, sample_self_heal_status),
        )
        threading.Thread(target=lambda: poll_detail(_sample_network_once, _DETAIL_NETWORK_WAKE), name="fleet-network-sampler", daemon=True).start()
        threading.Thread(target=lambda: poll_detail(sample_fast_hardware, _DETAIL_HARDWARE_WAKE), name="fleet-hardware-sampler", daemon=True).start()
        threading.Thread(target=lambda: poll_detail(_sample_fast_cpu, _DETAIL_CPU_WAKE), name="fleet-cpu-sampler", daemon=True).start()
        threading.Thread(target=lambda: poll_detail(_sample_fast_memory, _DETAIL_MEMORY_WAKE), name="fleet-memory-sampler", daemon=True).start()
        threading.Thread(target=lambda: poll_detail(_sample_smc, _DETAIL_SENSOR_WAKE), name="fleet-sensor-sampler", daemon=True).start()
        threading.Thread(target=lambda: poll(slow_jobs), name="fleet-slow-sampler", daemon=True).start()
        if watch_gateway:
            threading.Thread(target=lambda: poll((("gateway_activity", 1.0, sample_gateway_activity),)),
                             name="fleet-gateway-sampler", daemon=True).start()


def sample_factor_swarm_status() -> dict[str, Any]:
    fp = HOME / "Desktop/Workspace/projects/project-0072-量化研究工作台/data/multi_workspace_swarm_status.json"
    if not fp.is_file():
        return {"ok": False, "running": False}
    try:
        d = json.loads(fp.read_text(encoding="utf-8"))
        pid = d.get("pid")
        if pid and d.get("running"):
            try:
                os.kill(int(pid), 0)
            except OSError:
                d["running"] = False
        return d
    except Exception:
        return {"ok": False, "running": False}


def _self_heal_summary(raw: dict[str, Any]) -> dict[str, Any]:
    services = raw.get("services")
    if isinstance(services, list):
        total = len(services)
        healthy = sum(1 for s in services if s.get("alive"))
        healed = [s["name"] for s in services if s.get("healed") and s.get("name")]
    else:
        checks = raw.get("checks") or []
        total = len(checks) if checks else int(raw.get("checks_total") or 0)
        healthy = sum(1 for c in checks if c.get("ok")) if checks else int(raw.get("checks_ok") or 0)
        healed = list(raw.get("healed") or [])
    issues = list(raw.get("issues") or [])
    return {
        "ok": raw.get("ok", total > 0 and healthy == total and not issues) is True,
        "present": True,
        "ts": str(raw.get("ts") or raw.get("checked_at") or ""),
        "host": str(raw.get("role") or raw.get("host") or socket.gethostname()),
        "checks_ok": healthy,
        "checks_total": total,
        "healed": healed[:8],
        "issues": issues[:8],
        "port_audit": raw.get("port_audit") or {},
    }


def sample_self_heal_status() -> dict[str, Any]:
    fp = STATE_DIR / "self-heal-status.json"
    if not fp.is_file():
        return {"ok": False, "present": False, "ts": "", "healed": [], "issues": [], "checks_ok": 0, "checks_total": 0}
    try:
        return _self_heal_summary(json.loads(fp.read_text(encoding="utf-8")))
    except Exception as exc:
        return {"ok": False, "present": False, "error": str(exc)[:120], "healed": [], "issues": [], "checks_ok": 0, "checks_total": 0}


def run_local_self_heal() -> dict[str, Any]:
    script = pathlib.Path(__file__).resolve().parent / "dual_mac_self_heal.py"
    if not script.is_file():
        return {"ok": False, "reason": "self_heal_script_missing"}
    try:
        p = subprocess.run([sys.executable, "-B", str(script)], capture_output=True, text=True, timeout=45)
        status = _self_heal_summary(json.loads(p.stdout))
        return {"ok": p.returncode == 0 and status["ok"], "status": status}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:160]}


def sample_top_processes(limit: int = 10) -> list[dict[str, Any]]:
    try:
        out = subprocess.check_output(["/bin/ps", "-Ao", "pid,%cpu,rss,comm"], timeout=4, text=True)
        rows: list[dict[str, Any]] = []
        for ln in out.splitlines()[1:]:
            parts = ln.strip().split(None, 3)
            if len(parts) < 4:
                continue
            pid, cpu, rss, comm = int(parts[0]), float(parts[1]), int(parts[2]), parts[3]
            rows.append({"pid": pid, "cpu_pct": cpu, "rss_mb": round(rss / 1024.0, 1), "name": pathlib.Path(comm).name})
        rows.sort(key=lambda x: x["rss_mb"], reverse=True)
        return rows[:limit]
    except Exception:
        return []


def sample_launch_agents(host_label: str = "mini") -> list[dict[str, Any]]:
    running: dict[str, tuple[int | None, int | None]] = {}
    try:
        out = subprocess.check_output(["/bin/launchctl", "list"], timeout=4, text=True)
        for ln in out.splitlines()[1:]:
            parts = ln.split("\t")
            if len(parts) >= 3:
                pid = int(parts[0]) if parts[0].isdigit() else None
                code = int(parts[1]) if parts[1].lstrip("-").isdigit() else None
                running[parts[2].strip()] = (pid, code)
    except Exception:
        pass

    items = []
    running_gui_cockpit = False
    try:
        pg = subprocess.run(["pgrep", "-x", "FleetCockpit"], capture_output=True, text=True, timeout=3)
        running_gui_cockpit = pg.returncode == 0 and bool(pg.stdout.strip())
    except Exception:
        pass
    if LAUNCH_DIR.is_dir():
        for p in sorted(LAUNCH_DIR.glob("*.plist")):
            if not p.name.startswith(("local.", "com.local.", "ai.hermes.")):
                continue
            try:
                pl = plistlib.loads(p.read_bytes())
            except Exception:
                continue
            label = str(pl.get("Label") or p.stem)
            if pl.get("WatchPaths"):
                trigger = "event:WatchPaths"
            elif pl.get("StartCalendarInterval"):
                trigger = "cron:Calendar"
            elif pl.get("StartInterval"):
                trigger = f"interval:{pl['StartInterval']}s"
            elif pl.get("KeepAlive"):
                trigger = "daemon:KeepAlive"
            else:
                trigger = "manual"
            pid, exit_code = running.get(label, (None, None))
            is_healthy = (label in running) and (exit_code in (None, 0) or pid is not None)
            if label == "local.dual-mac-fleet-cockpit-app" and running_gui_cockpit:
                is_healthy = True
            items.append(
                {
                    "host": host_label,
                    "label": label,
                    "trigger": trigger,
                    "loaded": label in running,
                    "pid": pid,
                    "last_exit": exit_code,
                    "stdout_log": str(pl.get("StandardOutPath") or ""),
                    "stderr_log": str(pl.get("StandardErrorPath") or ""),
                    "healthy": is_healthy,
                }
            )
    return items


def sample_hermes_crons() -> list[dict[str, Any]]:
    if not HERMES_CRON_JOBS.is_file():
        return []
    try:
        raw = json.loads(HERMES_CRON_JOBS.read_text(encoding="utf-8"))
        jobs = raw.get("jobs") if isinstance(raw, dict) else raw
        out = []
        for j in jobs or []:
            if not isinstance(j, dict):
                continue
            schedule = j.get("schedule")
            if isinstance(schedule, dict):
                schedule = schedule.get("expr") or schedule.get("display")
            deliver = str(j.get("deliver") or "")
            delivery_error = str(j.get("last_delivery_error") or "")
            out.append(
                {
                    "id": j.get("id"),
                    "name": j.get("name"),
                    "enabled": bool(j.get("enabled", True)),
                    "schedule": schedule or j.get("schedule_display"),
                    "schedule_display": j.get("schedule_display"),
                    "last_status": j.get("last_status") or "pending",
                    "last_run_at": j.get("last_run_at"),
                    "next_run_at": j.get("next_run_at"),
                    "deliver_target": "飞书" if deliver.split(":", 1)[0] == "feishu" else ("已配置投递渠道" if deliver and deliver != "local" else "本地日志归档"),
                    "delivery_failed": bool(delivery_error),
                    "missing_feishu_credentials": "app_id or app_secret not found" in delivery_error.lower(),
                    "last_error": str(j.get("last_error") or "")[:160],
                }
            )
        return out
    except Exception:
        return []


def sample_stock_health() -> dict[str, Any]:
    hub = {}
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open("http://127.0.0.1:8794/health", timeout=4) as resp:
            hub = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        hub = {"error": str(exc)[:120]}

    baostock = {}
    bs_file = STATE_DIR / "baostock-backfill-status.json"
    if bs_file.is_file():
        try:
            baostock = json.loads(bs_file.read_text(encoding="utf-8"))
        except Exception:
            pass

    amv_state = {}
    amv_file = STATE_DIR / "amv/amv_eod_state.json"
    if amv_file.is_file():
        try:
            amv_state = json.loads(amv_file.read_text(encoding="utf-8"))
        except Exception:
            pass

    return {
        "realtime_hub": hub,
        "baostock": baostock,
        "amv_state": {k: v for k, v in amv_state.items() if k != "next_day_float_shares"} if isinstance(amv_state, dict) else {},
        "amv_float_shares_count": len(amv_state.get("next_day_float_shares") or {}) if isinstance(amv_state, dict) else 0,
    }


def read_log_tail(log_path: str, lines: int = 80, level: str = "") -> dict[str, Any]:
    p = pathlib.Path(log_path).expanduser().resolve()
    allowed_roots = (STATE_DIR.resolve(), (HOME / ".hermes/logs").resolve(), pathlib.Path("/tmp").resolve())
    if not any(r in p.parents for r in allowed_roots):
        return {"ok": False, "reason": "path_outside_allowed_log_dirs"}
    if not re.search(r"\.(log|out|err|stdout|stderr)(\.\d+)?$", p.name, re.IGNORECASE):
        return {"ok": False, "reason": "not_a_log_file"}
    if not p.is_file():
        return {"ok": False, "reason": "log_not_found", "path": str(p)}
    tail: deque[str] = deque(maxlen=max(10, min(lines, 400)))
    total = 0
    with p.open(encoding="utf-8", errors="ignore") as stream:
        for total, line in enumerate(stream, 1):
            tail.append(line.rstrip("\n"))
    filtered = [line for line in tail if level.upper() in line.upper()] if level else list(tail)
    return {"ok": True, "path": str(p), "total_lines": total, "lines": filtered}


def restart_launch_agent(label: str) -> dict[str, Any]:
    if not label.startswith(SAFE_RESTART_PREFIXES):
        return {"ok": False, "reason": "label_not_whitelisted", "label": label}
    uid = os.getuid()
    p = subprocess.run(
        ["/bin/launchctl", "kickstart", "-k", f"gui/{uid}/{label}"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    return {"ok": p.returncode == 0, "label": label, "stderr": (p.stderr or "").strip()[:200]}


def make_handler(expected_token: str):
    class ProbeHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self) -> None:
            super().setup()
            try:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.connection.settimeout(30.0)
            except OSError:
                pass

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _auth_ok(self) -> bool:
            hdr = self.headers.get("Authorization", "")
            if hdr == f"Bearer {expected_token}":
                return True
            if getattr(self.server, "server_address", (None, None))[1] == 22001:
                return False
            if self.client_address[0] in ("127.0.0.1", "::1"):
                return True
            return False

        def _fan_authorized(self) -> bool:
            return self.client_address[0] == "127.0.0.1" and bool(expected_token) and hmac.compare_digest(
                self.headers.get("Authorization", "").encode(), f"Bearer {expected_token}".encode()
            )

        def _send_bytes(self, code: int, raw: bytes, ctype: str = "application/json; charset=utf-8") -> None:
            accept_enc = (self.headers.get("Accept-Encoding") or "").lower()
            use_gzip = ("gzip" in accept_enc) and len(raw) >= _GZIP_MIN_BYTES
            body = gzip.compress(raw, compresslevel=5) if use_gzip else raw
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            if use_gzip:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            if self.request_version == "HTTP/1.1" and (self.headers.get("Connection") or "").lower() != "close":
                self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                self.close_connection = True

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(code, raw)

        def do_GET(self) -> None:
            u = urllib.parse.urlparse(self.path)
            if u.path == "/fan/status":
                if not self._fan_authorized():
                    self._send(401, {"ok": False, "reason": "unauthorized"})
                    return
                from mini_fan import execute
                result = execute("status")
                _record_fan_observation(result)
                self._send(200, result)
                return
            if u.path == "/fan/policy":
                if not self._fan_authorized():
                    self._send(401, {"ok": False, "reason": "unauthorized"})
                    return
                from mini_fan import get_policy_state
                self._send(200, get_policy_state())
                return
            if u.path == "/health":
                self._send(
                    200,
                    {
                        "ok": True,
                        "host": socket.gethostname(),
                        "ts": dt.datetime.now().isoformat(timespec="seconds"),
                        "capabilities": ["keepalive", "gzip", "wifi", "launch", "cron", "monitor", "quant_hub", "route_verification"],
                    },
                )
                return
            if not self._auth_ok():
                self._send(401, {"ok": False, "reason": "unauthorized"})
                return
            qs = urllib.parse.parse_qs(u.query)
            if u.path == "/snapshot":
                if (qs.get("focus") or [""])[0] == "hardware":
                    note_hardware_detail()
                with _SLOW_LOCK:
                    slow = {**_SLOW_DEFAULTS, **_SLOW_CACHE}
                    unavailable = [key for key in _SLOW_DEFAULTS if key not in _SLOW_CACHE]
                self._send(
                    200,
                    {
                        "ok": True,
                        "ts": dt.datetime.now().isoformat(timespec="seconds"),
                        "hardware": sample_hardware(),
                        "network": sample_network_and_wifi(),
                        "hermes_turn_state": sample_hermes_turn_state(),
                        "transcription_progress": sample_transcription_progress(),
                        "skill_revision": sample_skill_root_revision(),
                        "unavailable_collectors": unavailable,
                        **slow,
                    },
                )
                return
            if u.path == "/network/ping":
                self._send(200, ping_targets())
                return
            if u.path == "/inventory/skills":
                self._send(200, sample_skills_local())
                return
            if u.path == "/network/scan-wifi":
                self._send(200, scan_nearby_wifi())
                return
            if u.path == "/network/wifi-status":
                self._send(200, wifi_association())
                return
            if u.path == "/monitor/local":
                self._send(200, sample_monitor_local())
                return
            if u.path == "/quant/night-status":
                folder = (qs.get("folder") or [""])[0]
                self._send(200, read_quant_night_status(folder))
                return
            if u.path.startswith("/quant-hub/"):
                op = u.path[len("/quant-hub/"):].strip("/")
                code, raw, ctype = _proxy_local_quant_hub(op, u.query)
                self._send_bytes(code, raw, ctype)
                return
            if u.path == "/quant-workbench/api/realtime/events":
                sub = "/api/realtime/events" + ("?" + u.query if u.query else "")
                conn = None
                try:
                    conn = http.client.HTTPConnection("127.0.0.1", 8789, timeout=30.0)
                    conn.connect()
                    if conn.sock is not None:
                        try:
                            conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        except OSError:
                            pass
                    conn.request("GET", sub, headers={"Host": "127.0.0.1:8789", "Accept": "text/event-stream", "Cache-Control": "no-cache", "Connection": "close"})
                    resp = conn.getresponse()
                    ctype = resp.getheader("Content-Type") or "text/event-stream; charset=utf-8"
                    if resp.status != 200 or "text/event-stream" not in ctype.lower():
                        raw = resp.read(2 * 1024 * 1024)
                        self._send_bytes(resp.status, raw, ctype)
                        return
                    self.close_connection = True
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if conn.sock is not None:
                        conn.sock.settimeout(60.0)
                    while True:
                        line = resp.fp.readline()
                        if not line:
                            break
                        self.wfile.write(line)
                        if line in (b"\n", b"\r\n"):
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError):
                    self.close_connection = True
                except Exception as exc:
                    self._send(502, {"ok": False, "error": f"sse_upstream: {exc}"})
                finally:
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass
                return
            if u.path.startswith("/quant-workbench/"):
                sub = u.path[len("/quant-workbench"):]
                if u.query:
                    sub = sub + "?" + u.query
                fwd = {hk: self.headers.get(hk) for hk in _QUANT_WORKBENCH_FWD_HEADERS if self.headers.get(hk) is not None}
                code, raw, ctype = _proxy_local_quant_workbench("GET", sub, forward_headers=fwd)
                self._send_bytes(code, raw, ctype)
                return
            if u.path == "/logs":
                lp = (qs.get("path") or [""])[0]
                n = int((qs.get("lines") or ["80"])[0])
                lv = (qs.get("level") or [""])[0]
                self._send(200, read_log_tail(lp, lines=n, level=lv))
                return
            self._send(404, {"ok": False, "reason": "not_found"})

        def do_PUT(self) -> None:
            if not self._auth_ok():
                self._send(401, {"ok": False, "reason": "unauthorized"})
                return
            u_put = urllib.parse.urlparse(self.path)
            if u_put.path.startswith("/quant-workbench/"):
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0 or length > 8 * 1024 * 1024:
                    self._send(400, {"ok": False, "reason": "invalid_length"})
                    return
                raw_body = self.rfile.read(length) if length else b""
                sub = u_put.path[len("/quant-workbench"):]
                if u_put.query:
                    sub = sub + "?" + u_put.query
                fwd = {hk: self.headers.get(hk) for hk in _QUANT_WORKBENCH_FWD_HEADERS if self.headers.get(hk) is not None}
                code, raw, ctype = _proxy_local_quant_workbench(
                    "PUT",
                    sub,
                    body=raw_body,
                    content_type=self.headers.get("Content-Type") or "application/json",
                    forward_headers=fwd,
                )
                self._send_bytes(code, raw, ctype)
                return
            self._send(404, {"ok": False, "reason": "not_found"})

        def do_DELETE(self) -> None:
            if not self._auth_ok():
                self._send(401, {"ok": False, "reason": "unauthorized"})
                return
            u_del = urllib.parse.urlparse(self.path)
            if u_del.path.startswith("/quant-workbench/"):
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0 or length > 8 * 1024 * 1024:
                    self._send(400, {"ok": False, "reason": "invalid_length"})
                    return
                raw_body = self.rfile.read(length) if length else b""
                sub = u_del.path[len("/quant-workbench"):]
                if u_del.query:
                    sub = sub + "?" + u_del.query
                fwd = {hk: self.headers.get(hk) for hk in _QUANT_WORKBENCH_FWD_HEADERS if self.headers.get(hk) is not None}
                code, raw, ctype = _proxy_local_quant_workbench(
                    "DELETE",
                    sub,
                    body=raw_body,
                    content_type=self.headers.get("Content-Type") or "application/json",
                    forward_headers=fwd,
                )
                self._send_bytes(code, raw, ctype)
                return
            self._send(404, {"ok": False, "reason": "not_found"})

        def do_POST(self) -> None:
            if self.path in ("/fan/auto", "/fan/boost"):
                if not self._fan_authorized():
                    self._send(401, {"ok": False, "reason": "unauthorized"})
                    return
                if self.headers.get("Content-Length", "0") != "0" or self.headers.get("Transfer-Encoding"):
                    self._send(400, {"ok": False, "reason": "unexpected_body"})
                    return
                from mini_fan import execute
                result = execute(self.path.rsplit("/", 1)[1])
                _record_fan_observation(result)
                self._send(200, result)
                return
            if self.path == "/fan/policy":
                if not self._fan_authorized():
                    self._send(401, {"ok": False, "reason": "unauthorized"})
                    return
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0 or length > 4096:
                    self._send(400, {"ok": False, "reason": "invalid_length"})
                    return
                body = json.loads(self.rfile.read(length).decode("utf-8") or "{}") if length else {}
                from mini_fan import apply_policy
                self._send(200, apply_policy(body if isinstance(body, dict) else {}))
                return
            if not self._auth_ok():
                self._send(401, {"ok": False, "reason": "unauthorized"})
                return
            u_post = urllib.parse.urlparse(self.path)
            if u_post.path.startswith("/quant-workbench/"):
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0 or length > 8 * 1024 * 1024:
                    self._send(400, {"ok": False, "reason": "invalid_length"})
                    return
                raw_body = self.rfile.read(length) if length else b""
                sub = u_post.path[len("/quant-workbench"):]
                if u_post.query:
                    sub = sub + "?" + u_post.query
                fwd = {hk: self.headers.get(hk) for hk in _QUANT_WORKBENCH_FWD_HEADERS if self.headers.get(hk) is not None}
                code, raw, ctype = _proxy_local_quant_workbench(
                    "POST",
                    sub,
                    body=raw_body,
                    content_type=self.headers.get("Content-Type") or "application/json",
                    forward_headers=fwd,
                )
                self._send_bytes(code, raw, ctype)
                return
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}") if length else {}
            if self.path == "/restart-agent":
                self._send(200, restart_launch_agent(str(body.get("label") or "")))
                return
            if self.path == "/network/wifi":
                self._send(200, manage_wifi(str(body.get("action") or "")))
                return
            if self.path == "/network/switch-wifi":
                self._send(200, switch_wifi_safe(str(body.get("ssid") or ""), str(body.get("password") or "")))
                return
            if self.path == "/launch":
                self._send(200, launch_allowlisted(str(body.get("kind") or ""), str(body.get("value") or "")))
                return
            if self.path == "/cron/run":
                self._send(200, run_hermes_cron_job(str(body.get("job_id") or "")))
                return
            if self.path == "/quant/swarm":
                self._send(200, control_quant_swarm(str(body.get("action") or "")))
                return
            if self.path == "/run-self-heal":
                self._send(200, run_local_self_heal())
                return
            self._send(404, {"ok": False, "reason": "not_found"})

    return ProbeHandler


class ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def serve_tailnet(host: str, port: int, handler) -> None:
    while True:
        try:
            with ThreadingServer((host, port), handler) as server:
                print(f"mini_probe listening on http://{host}:{port}", flush=True)
                server.serve_forever()
                return
        except OSError:
            # Interface (Tailscale or Thunderbolt bridge) may come up after launchd or reconnect later.
            time.sleep(10)


def _is_private_lan_ip(ip_str: str) -> bool:
    import ipaddress
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if addr.version != 4 or addr.is_loopback or addr.is_link_local or not addr.is_private:
        return False
    if ip_str in {"192.0.2.14", "192.0.2.17"}:
        return False
    if addr in ipaddress.ip_network("100.64.0.0/10"):
        return False
    return True


def _discover_private_lan_ips() -> set[str]:
    found: set[str] = set()
    for iface in ("en0", "en1"):
        try:
            res = subprocess.run(["ipconfig", "getifaddr", iface], capture_output=True, text=True, timeout=2.0)
            ip_str = (res.stdout or "").strip()
            if res.returncode == 0 and _is_private_lan_ip(ip_str):
                found.add(ip_str)
        except Exception:
            pass
    return found


def serve_dynamic_lan(port: int, handler, static_hosts: set[str]) -> None:
    active: dict[str, ThreadingServer] = {}
    while True:
        try:
            desired = _discover_private_lan_ips() - static_hosts
            for gone_ip in list(active.keys()):
                if gone_ip not in desired:
                    srv = active.pop(gone_ip)
                    try:
                        srv.shutdown()
                        srv.server_close()
                    except Exception:
                        pass
            for new_ip in sorted(desired):
                if new_ip not in active:
                    try:
                        srv = ThreadingServer((new_ip, port), handler)
                        active[new_ip] = srv
                        threading.Thread(
                            target=lambda s=srv, ip=new_ip: (
                                print(f"mini_probe listening on http://{ip}:{port} (dynamic-lan)", flush=True),
                                s.serve_forever(),
                            ),
                            name=f"mini-probe-lan-{new_ip}",
                            daemon=True,
                        ).start()
                    except OSError:
                        pass
        except Exception:
            pass
        time.sleep(10)


def main() -> int:
    ap = argparse.ArgumentParser(description="Fleet Cockpit Mac mini lightweight telemetry probe")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=21001)
    ap.add_argument("--extra-host", action="append", default=[], help="Additional private interface IPs to bind")
    args = ap.parse_args()
    tok = load_or_create_token()
    ensure_background_sampler(watch_gateway=True)
    try:
        import mini_fan as _mini_fan
        if _mini_fan.HELPER.exists():
            def _mini_fan_loop() -> None:
                while True:
                    try:
                        _mini_fan.tick_policy()
                    except Exception:
                        pass
                    time.sleep(5.0)
            threading.Thread(target=_mini_fan_loop, name="mini-fan-policy", daemon=True).start()
    except Exception:
        pass
    handler = make_handler(tok)
    host = args.host
    extra_hosts = list(args.extra_host or [])
    # Serve the same authenticated API over SSH, Tailscale, and Thunderbolt bridge independently.
    if args.host == "192.0.2.11":
        host = "127.0.0.1"
        if args.host not in extra_hosts:
            extra_hosts.append(args.host)
        if "192.0.2.14" not in extra_hosts:
            extra_hosts.append("192.0.2.14")
    with ThreadingServer((host, args.port), handler) as srv:
        for bind_ip in extra_hosts:
            if bind_ip and bind_ip != host:
                threading.Thread(target=serve_tailnet, args=(bind_ip, args.port, handler), daemon=True).start()
        if args.host == "192.0.2.11":
            static_set = {host, *extra_hosts}
            threading.Thread(target=serve_dynamic_lan, args=(args.port, handler, static_set), name="mini-probe-dynamic-lan", daemon=True).start()
            threading.Thread(target=serve_tailnet, args=("127.0.0.1", 22001, handler), name="mini-probe-easytier-auth", daemon=True).start()
        print(f"mini_probe listening on http://{host}:{args.port}", flush=True)
        srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
