#!/usr/bin/env python3
"""Full Dual-Mac Network, Wi-Fi, Tailscale Mesh & Proxy Control Plane."""

from __future__ import annotations

import magpie_control

import datetime as dt
import json
import pathlib
import re
import shlex
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.parse
from collections import deque
from contextlib import closing
from typing import Any

from history_ranges import history_window
from mini_probe import WIFI_ASSOCIATION_SH, WIFI_SWITCH_SH
from mini_transport import MINI, MINI_IP, ProbeUnavailable, UnconfirmedWrite

TAILSCALE_BIN = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
STATE_DIR = pathlib.Path(__file__).resolve().parents[1] / "state"
TS_DB_PATH = STATE_DIR / "tailscale_history.sqlite3"
INTERFACE_DB_PATH = STATE_DIR / "interface_traffic_history.sqlite3"
WIFI_HELPER_BIN = STATE_DIR / "wifi_helper"

_TS_HIST_LOCK = threading.Lock()
_TS_HISTORY: deque[dict[str, Any]] = deque(maxlen=36)
_TS_PREV: dict[str, tuple[float, int, int]] = {}
_MINI_WIFI_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_WIFI_SCAN_CACHE: dict[str, dict[str, Any]] = {}
_TS_DB_READY = False

_SWIFT_WIFI_SCAN_CODE = r'''
import CoreWLAN
import Foundation

guard let iface = CWWiFiClient.shared().interface() else {
    print("{\"ok\":false,\"networks\":[]}")
    exit(0)
}
let curSsid = iface.ssid() ?? ""
var list: [[String: Any]] = []
var seen = Set<String>()
var rawCount = 0
if let nets = try? iface.scanForNetworks(withName: nil) {
    rawCount = nets.count
    for n in nets.sorted(by: { $0.rssiValue > $1.rssiValue }) {
        guard let ssid = n.ssid, !ssid.isEmpty, !seen.contains(ssid) else { continue }
        seen.insert(ssid)
        list.append([
            "ssid": ssid,
            "rssi_dbm": n.rssiValue,
            "signal": "\(n.rssiValue) dBm",
            "channel": n.wlanChannel?.channelNumber ?? 0,
            "current": !curSsid.isEmpty && ssid == curSsid,
        ])
    }
}
let payload: [String: Any] = [
    "ok": true,
    "current_ssid": curSsid,
    "raw_count": rawCount,
    "networks": list,
]
if let data = try? JSONSerialization.data(withJSONObject: payload, options: []),
   let str = String(data: data, encoding: .utf8) {
    print(str)
}
'''


def _scan_book_corewlan_swift() -> dict[str, Any]:
    rc, out, _ = _run(["/usr/bin/swift", "-e", _SWIFT_WIFI_SCAN_CODE], timeout=12)
    if rc == 0 and out:
        for line in reversed(out.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    return json.loads(line)
                except Exception:
                    pass
    return {"ok": False, "networks": []}


def _ts_db() -> sqlite3.Connection:
    global _TS_DB_READY
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(TS_DB_PATH), timeout=5)
    if not _TS_DB_READY:
        con.execute(
            "CREATE TABLE IF NOT EXISTS ts_counters ("
            "peer_ip TEXT PRIMARY KEY, hostname TEXT, last_tx INTEGER NOT NULL, last_rx INTEGER NOT NULL, updated_ts REAL NOT NULL)"
        )
        con.execute(
            "CREATE TABLE IF NOT EXISTS ts_hourly ("
            "hour_key TEXT NOT NULL, peer_ip TEXT NOT NULL, hostname TEXT NOT NULL, "
            "tx_bytes INTEGER NOT NULL DEFAULT 0, rx_bytes INTEGER NOT NULL DEFAULT 0, "
            "PRIMARY KEY (hour_key, peer_ip))"
        )
        con.commit()
        _TS_DB_READY = True
    return con


def _record_ts_persistent(peers: list[dict[str, Any]]) -> None:
    if not peers:
        return
    now_dt = dt.datetime.now()
    hour_key = now_dt.strftime("%Y-%m-%d %H:00")
    now_ts = time.time()
    try:
        with _ts_db() as con:
            for p in peers:
                ip = str(p.get("ip") or "")
                if not ip:
                    continue
                host = str(p.get("hostname") or ip)
                tx = int(p.get("tx_bytes") or 0)
                rx = int(p.get("rx_bytes") or 0)
                row = con.execute("SELECT last_tx, last_rx FROM ts_counters WHERE peer_ip = ?", (ip,)).fetchone()
                if row is not None:
                    prev_tx, prev_rx = int(row[0]), int(row[1])
                    d_tx = tx - prev_tx if tx >= prev_tx else tx
                    d_rx = rx - prev_rx if rx >= prev_rx else rx
                    if d_tx > 0 or d_rx > 0:
                        con.execute(
                            "INSERT INTO ts_hourly (hour_key, peer_ip, hostname, tx_bytes, rx_bytes) VALUES (?, ?, ?, ?, ?) "
                            "ON CONFLICT(hour_key, peer_ip) DO UPDATE SET hostname=excluded.hostname, "
                            "tx_bytes=tx_bytes + excluded.tx_bytes, rx_bytes=rx_bytes + excluded.rx_bytes",
                            (hour_key, ip, host, d_tx, d_rx),
                        )
                else:
                    # Seed current hour row with 0 delta so chart shows baseline tracking immediately.
                    con.execute(
                        "INSERT OR IGNORE INTO ts_hourly (hour_key, peer_ip, hostname, tx_bytes, rx_bytes) VALUES (?, ?, ?, 0, 0)",
                        (hour_key, ip, host),
                    )
                con.execute(
                    "INSERT OR REPLACE INTO ts_counters (peer_ip, hostname, last_tx, last_rx, updated_ts) VALUES (?, ?, ?, ?, ?)",
                    (ip, host, tx, rx, now_ts),
                )
    except Exception:
        pass


def get_tailscale_transfer_history(hours: int = 24, days: int = 14) -> dict[str, Any]:
    now = dt.datetime.now().replace(minute=0, second=0, microsecond=0)
    hourly_keys = [(now - dt.timedelta(hours=i)).strftime("%Y-%m-%d %H:00") for i in range(hours - 1, -1, -1)]
    day_keys = [(now.date() - dt.timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]
    hourly_map: dict[str, list[int]] = {k: [0, 0] for k in hourly_keys}
    daily_map: dict[str, list[int]] = {k: [0, 0] for k in day_keys}
    per_peer_today: dict[str, dict[str, Any]] = {}
    today_prefix = now.strftime("%Y-%m-%d")
    try:
        with _ts_db() as con:
            min_hour = hourly_keys[0]
            for hk, tx, rx in con.execute(
                "SELECT hour_key, SUM(tx_bytes), SUM(rx_bytes) FROM ts_hourly WHERE hour_key >= ? GROUP BY hour_key",
                (min_hour,),
            ).fetchall():
                if hk in hourly_map:
                    hourly_map[hk][0] += int(tx or 0)
                    hourly_map[hk][1] += int(rx or 0)
            min_day = day_keys[0]
            for dk, tx, rx in con.execute(
                "SELECT substr(hour_key, 1, 10) AS d, SUM(tx_bytes), SUM(rx_bytes) FROM ts_hourly "
                "WHERE substr(hour_key, 1, 10) >= ? GROUP BY d",
                (min_day,),
            ).fetchall():
                if dk in daily_map:
                    daily_map[dk][0] += int(tx or 0)
                    daily_map[dk][1] += int(rx or 0)
            for ip, host, tx, rx in con.execute(
                "SELECT peer_ip, MAX(hostname), SUM(tx_bytes), SUM(rx_bytes) FROM ts_hourly "
                "WHERE substr(hour_key, 1, 10) = ? GROUP BY peer_ip",
                (today_prefix,),
            ).fetchall():
                per_peer_today[ip] = {
                    "ip": ip,
                    "hostname": host,
                    "tx_mb": round(int(tx or 0) / (1024 ** 2), 2),
                    "rx_mb": round(int(rx or 0) / (1024 ** 2), 2),
                }
    except Exception:
        pass

    hourly = [
        {
            "hour": k,
            "label": k[11:16],
            "tx_mb": round(hourly_map[k][0] / (1024 ** 2), 2),
            "rx_mb": round(hourly_map[k][1] / (1024 ** 2), 2),
            "total_mb": round((hourly_map[k][0] + hourly_map[k][1]) / (1024 ** 2), 2),
        }
        for k in hourly_keys
    ]
    daily = [
        {
            "date": k,
            "label": k[5:],
            "tx_mb": round(daily_map[k][0] / (1024 ** 2), 2),
            "rx_mb": round(daily_map[k][1] / (1024 ** 2), 2),
            "total_mb": round((daily_map[k][0] + daily_map[k][1]) / (1024 ** 2), 2),
        }
        for k in day_keys
    ]
    today_total = daily[-1].get("total_mb") if daily else 0.0
    return {
        "hourly": hourly,
        "daily": daily,
        "today_total_mb": round(float(today_total), 2) if isinstance(today_total, (int, float)) else 0.0,
        "per_peer_today": list(per_peer_today.values()),
    }


def _run(cmd: list[str], timeout: float = 6.0) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return -1, "", "命令超时"
    except OSError as exc:
        return -1, "", type(exc).__name__


def _detect_wifi_iface_local() -> str:
    rc, out, _ = _run(["networksetup", "-listallhardwareports"], timeout=4)
    if rc == 0:
        lines = out.splitlines()
        for i, ln in enumerate(lines):
            if "Wi-Fi" in ln or "AirPort" in ln:
                for nxt in lines[i + 1 : i + 4]:
                    if "Device:" in nxt:
                        return nxt.split("Device:", 1)[1].strip()
    return "en0"


def _local_wifi_association(iface: str) -> tuple[str, dict[str, Any]]:
    details: dict[str, Any] = {}
    if WIFI_HELPER_BIN.is_file():
        rc, output, _ = _run([str(WIFI_HELPER_BIN), "status"], timeout=1)
        if rc == 0 and output:
            try:
                payload = json.loads(output)
                if payload.get("ok") and payload.get("iface") == iface:
                    details = payload
            except (ValueError, AttributeError):
                pass
    name = str(details.get("ssid") or "").strip()
    if name and name.lower() not in ("<redacted>", "redacted"):
        return name, details
    rc, output, _ = _run(["/usr/sbin/networksetup", "-getairportnetwork", iface], timeout=1)
    return (_current_ssid(output) if rc == 0 else ""), details


def _local_wifi_link_fingerprint(iface: str) -> dict[str, str]:
    """Return non-secret link identifiers used when macOS redacts the current SSID."""
    rc, ip, _ = _run(["/usr/sbin/ipconfig", "getifaddr", iface], timeout=2)
    rc_router, router, _ = _run(["/usr/sbin/ipconfig", "getoption", iface, "router"], timeout=2)
    return {"ip": ip.strip() if rc == 0 else "", "router": router}


def _read_bridge_counters() -> dict[str, Any]:
    rc, output, _ = _run(["/usr/sbin/netstat", "-ibn", "-I", "bridge0"], timeout=2)
    lines = output.splitlines()
    if rc != 0 or not lines:
        return {}
    columns = lines[0].split()
    if not {"Ibytes", "Obytes"}.issubset(columns):
        return {}
    rx_col, tx_col = columns.index("Ibytes"), columns.index("Obytes")
    for line in lines[1:]:
        parts = line.split()
        if len(parts) <= max(rx_col, tx_col) or parts[0] != "bridge0" or not parts[2].startswith("<Link#"):
            continue
        if parts[rx_col].isdigit() and parts[tx_col].isdigit():
            return {
                "counter_sample_at": time.time(),
                "total_rx_bytes": int(parts[rx_col]),
                "total_tx_bytes": int(parts[tx_col]),
            }
    return {}


def _record_interface_traffic(samples: dict[str, dict[str, Any]]) -> None:
    available: list[tuple[str, float, int, int]] = []
    for link, row in samples.items():
        stamp = row.get("counter_sample_at")
        tx = row.get("total_tx_bytes")
        rx = row.get("total_rx_bytes")
        if (
            isinstance(stamp, (int, float))
            and isinstance(tx, (int, float))
            and isinstance(rx, (int, float))
            and stamp >= 0
            and tx >= 0
            and rx >= 0
        ):
            available.append((link, float(stamp), int(tx), int(rx)))
    if not available:
        return
    try:
        with closing(sqlite3.connect(INTERFACE_DB_PATH, timeout=1.0)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS interface_counters ("
                       "link TEXT PRIMARY KEY, sample_at REAL, tx_bytes INTEGER, rx_bytes INTEGER)")
            db.execute("CREATE TABLE IF NOT EXISTS interface_hourly ("
                       "link TEXT, hour_key TEXT, tx_bytes INTEGER, rx_bytes INTEGER, PRIMARY KEY(link, hour_key))")
            db.execute("BEGIN IMMEDIATE")
            for link, stamp, tx, rx in available:
                previous = db.execute("SELECT sample_at, tx_bytes, rx_bytes FROM interface_counters WHERE link=?", (link,)).fetchone()
                if previous and stamp <= previous[0]:
                    continue
                if previous and stamp - previous[0] <= 30 * 60 and tx >= previous[1] and rx >= previous[2]:
                    hour = dt.datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:00")
                    db.execute("INSERT INTO interface_hourly VALUES (?, ?, ?, ?) "
                               "ON CONFLICT(link, hour_key) DO UPDATE SET "
                               "tx_bytes=tx_bytes+excluded.tx_bytes, rx_bytes=rx_bytes+excluded.rx_bytes",
                               (link, hour, tx - previous[1], rx - previous[2]))
                db.execute("INSERT OR REPLACE INTO interface_counters VALUES (?, ?, ?, ?)", (link, stamp, tx, rx))
    except sqlite3.Error:
        pass


def get_transfer_history(link: str, period: str, start: str = "", end: str = "") -> dict[str, Any]:
    if link not in ("tailscale", "thunderbolt", "book", "mini"):
        raise ValueError("无效的网络链路")
    window = history_window(period, start, end)
    length = {"hour": 16, "day": 10, "month": 7}[window.bucket]
    lower = window.start.strftime("%Y-%m-%d %H:%M")
    upper = window.stop.strftime("%Y-%m-%d %H:%M")
    tailscale = link == "tailscale"
    path, table = (TS_DB_PATH, "ts_hourly") if tailscale else (INTERFACE_DB_PATH, "interface_hourly")
    condition, args = ("", ()) if tailscale else ("link = ?", (link,))
    samples, oldest = {}, None
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1.0)) as db:
            oldest = db.execute(f"SELECT MIN(hour_key) FROM {table}" + (f" WHERE {condition}" if condition else ""), args).fetchone()[0]
            where = (condition + " AND " if condition else "") + "hour_key >= ? AND hour_key < ?"
            samples = {
                key: {"time": key, "tx_bytes": tx, "rx_bytes": rx}
                for key, tx, rx in db.execute(
                    f"SELECT substr(hour_key, 1, ?) AS bucket, SUM(tx_bytes), SUM(rx_bytes) "
                    f"FROM {table} WHERE {where} GROUP BY bucket", (length, *args, lower, upper))
            }
    points = [samples.get(key, {"time": key, "tx_bytes": None, "rx_bytes": None}) for key in window.keys()]
    return {"ok": True, "link": link, "period": period, **window.metadata(), "available_from": oldest, "points": points}


def get_tailscale_detail(fallback_ts: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read live Tailscale mesh status including exact Tx/Rx bytes, relay/direct mode & peers."""
    bin_path = shutil.which("tailscale") or (TAILSCALE_BIN if pathlib.Path(TAILSCALE_BIN).exists() else "tailscale")
    rc, out, err = _run([bin_path, "status", "--json"], timeout=4)
    if rc != 0 or not out:
        if fallback_ts and fallback_ts.get("peers"):
            # Build structured fallback from overview.tailscale
            local: dict[str, Any] = next(
                (p for p in fallback_ts["peers"] if isinstance(p, dict) and p.get("is_self")),
                {},
            )
            running = bool(fallback_ts.get("ok")) and fallback_ts.get("backend_state", "Running") == "Running"
            fallback_peers: list[dict[str, Any]] = []
            total_tx = 0
            total_rx = 0
            for p in fallback_ts.get("peers") or []:
                if p.get("is_self"):
                    continue
                tx = int(p.get("tx_bytes") or 0)
                rx = int(p.get("rx_bytes") or 0)
                total_tx += tx
                total_rx += rx
                cur = str(p.get("cur_addr") or "")
                rel = str(p.get("relay") or "")
                peer_relay = bool(p.get("peer_relay"))
                online = running and bool(p.get("online"))
                fallback_peers.append({
                    "id": str(p.get("ip") or p.get("name")),
                    "hostname": str(p.get("name") or ""),
                    "dns_name": str(p.get("dns_name") or ""),
                    "os": str(p.get("os") or ""),
                    "ip": str(p.get("ip") or ""),
                    "online": online,
                    "active": online and bool(p.get("active")),
                    "direct": online and bool(cur),
                    "cur_addr": cur,
                    "relay": rel,
                    "conn_mode": _connection_mode(online, bool(p.get("active")), cur, rel, peer_relay),
                    "tx_bytes": tx,
                    "rx_bytes": rx,
                    "tx_gb": round(tx / (1024 ** 3), 2),
                    "rx_gb": round(rx / (1024 ** 3), 2),
                    "tx_bps": 0.0,
                    "rx_bps": 0.0,
                    "last_seen": str(p.get("last_seen") or ""),
                })
            return {
                "ok": running,
                "backend_state": fallback_ts.get("backend_state") or "",
                "self": {"hostname": local.get("name") or "", "ip": local.get("ip") or "",
                         "relay": local.get("relay") or "", "online": running and bool(local.get("online"))},
                "peers": fallback_peers,
                "total_tx_gb": round(total_tx / (1024 ** 3), 2),
                "total_rx_gb": round(total_rx / (1024 ** 3), 2),
                "total_gb": round((total_tx + total_rx) / (1024 ** 3), 2),
                "tx_bps": 0.0,
                "rx_bps": 0.0,
                "history": list(_TS_HISTORY),
            }
        return {"ok": False, "reason": err or "tailscale_unavailable", "peers": [], "history": list(_TS_HISTORY)}
    try:
        raw = json.loads(out)
    except Exception as e:
        return {"ok": False, "reason": str(e), "peers": [], "history": list(_TS_HISTORY)}

    if not isinstance(raw, dict):
        return {"ok": False, "reason": "invalid_tailscale_status", "peers": [], "history": list(_TS_HISTORY)}
    self_node = raw.get("Self") or {}
    running = raw.get("BackendState") == "Running"
    now = time.monotonic()
    peers: list[dict[str, Any]] = []
    total_tx = 0
    total_rx = 0
    total_tx_rate = 0.0
    total_rx_rate = 0.0

    for _, p in (raw.get("Peer") or {}).items():
        if not isinstance(p, dict):
            continue
        ips = [ip for ip in (p.get("TailscaleIPs") or []) if ":" not in ip]
        ip4 = ips[0] if ips else ""
        tx = int(p.get("TxBytes") or 0)
        rx = int(p.get("RxBytes") or 0)
        total_tx += tx
        total_rx += rx
        cur_addr = str(p.get("CurAddr") or "")
        relay = str(p.get("Relay") or "")
        online = running and bool(p.get("Online"))
        conn_mode = _connection_mode(online, bool(p.get("Active")), cur_addr, relay, bool(p.get("PeerRelay")))
        # Compute delta rate
        tx_bps = 0.0
        rx_bps = 0.0
        with _TS_HIST_LOCK:
            prev = _TS_PREV.get(ip4)
            if prev and now > prev[0]:
                dt_s = max(0.5, now - prev[0])
                tx_bps = max(0.0, (tx - prev[1]) / dt_s)
                rx_bps = max(0.0, (rx - prev[2]) / dt_s)
            _TS_PREV[ip4] = (now, tx, rx)
        total_tx_rate += tx_bps
        total_rx_rate += rx_bps
        peers.append(
            {
                "id": str(p.get("ID") or ip4),
                "hostname": str(p.get("HostName") or p.get("DNSName") or ip4),
                "dns_name": str(p.get("DNSName") or "").rstrip("."),
                "os": str(p.get("OS") or ""),
                "ip": ip4,
                "online": online,
                "active": online and bool(p.get("Active")),
                "direct": online and bool(cur_addr),
                "cur_addr": cur_addr,
                "relay": relay,
                "conn_mode": conn_mode,
                "tx_bytes": tx,
                "rx_bytes": rx,
                "tx_gb": round(tx / (1024 ** 3), 2),
                "rx_gb": round(rx / (1024 ** 3), 2),
                "tx_bps": round(tx_bps, 1),
                "rx_bps": round(rx_bps, 1),
                "last_seen": str(p.get("LastSeen") or ""),
            }
        )
    peers.sort(
        key=lambda item: (
            not bool(item.get("online")),
            -(int(item.get("tx_bytes") or 0) + int(item.get("rx_bytes") or 0)),
        )
    )
    _record_ts_persistent(peers)
    with _TS_HIST_LOCK:
        _TS_HISTORY.append(
            {
                "ts": dt.datetime.now().strftime("%H:%M:%S"),
                "tx_kbps": round(total_tx_rate / 1024.0, 2),
                "rx_kbps": round(total_rx_rate / 1024.0, 2),
                "total_gb": round((total_tx + total_rx) / (1024 ** 3), 2),
            }
        )
        hist = list(_TS_HISTORY)

    self_ips = [ip for ip in (self_node.get("TailscaleIPs") or []) if ":" not in ip]
    transfer_hist = get_tailscale_transfer_history(hours=24, days=14)
    return {
        "ok": running,
        "backend_state": str(raw.get("BackendState") or ""),
        "self": {
            "hostname": str(self_node.get("HostName") or "MacBook Pro"),
            "ip": self_ips[0] if self_ips else "",
            "relay": str(self_node.get("Relay") or ""),
            "online": running and bool(self_node.get("Online")),
        },
        "peers": peers,
        "total_tx_gb": round(total_tx / (1024 ** 3), 2),
        "total_rx_gb": round(total_rx / (1024 ** 3), 2),
        "total_gb": round((total_tx + total_rx) / (1024 ** 3), 2),
        "tx_bps": round(total_tx_rate, 1),
        "rx_bps": round(total_rx_rate, 1),
        "history": hist,
        "hourly_history": transfer_hist["hourly"],
        "daily_history": transfer_hist["daily"],
        "today_total_mb": transfer_hist["today_total_mb"],
        "per_peer_today": transfer_hist["per_peer_today"],
    }


def get_local_wifi_panel() -> dict[str, Any]:
    iface = _detect_wifi_iface_local()
    cur_ssid, details = _local_wifi_association(iface)
    power_on = details.get("power_on")
    if power_on is None:
        _, out_p, _ = _run(["networksetup", "-getairportpower", iface], timeout=3)
        power_on = "On" in out_p
    rc_ip, ip_out, _ = _run(["ipconfig", "getifaddr", iface], timeout=2)
    ip_addr = ip_out if rc_ip == 0 else ""
    rc_pref, pref_out, _ = _run(["networksetup", "-listpreferredwirelessnetworks", iface], timeout=4)
    saved: list[str] = []
    if rc_pref == 0:
        for ln in pref_out.splitlines()[1:]:
            s = ln.strip()
            if s:
                saved.append(s)

    # Quick proxy & Shadowrocket check
    rc_w, w_out, _ = _run(["networksetup", "-getwebproxy", "Wi-Fi"], timeout=3)
    http_proxy_on = "Enabled: Yes" in w_out
    rc_s, s_out, _ = _run(["networksetup", "-getsocksfirewallproxy", "Wi-Fi"], timeout=3)
    socks_proxy_on = "Enabled: Yes" in s_out
    rc_sr, sr_out, _ = _run(["lsof", "-iTCP:1082", "-sTCP:LISTEN", "-n", "-P"], timeout=2)
    shadowrocket_1082 = rc_sr == 0 and bool(sr_out)

    # Thunderbolt bridge IP check
    rc_tb, tb_out, _ = _run(["ifconfig", "bridge0"], timeout=2)
    tb_up = rc_tb == 0 and "inet " in tb_out and "status: active" in tb_out
    tb_ip = ""
    if tb_up:
        m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", tb_out)
        if m:
            tb_ip = m.group(1)

    return {
        "host": "book",
        "iface": iface,
        "power_on": power_on,
        "ssid": cur_ssid or ("已连 Wi-Fi（需授定位权限显示名称）" if power_on and ip_addr else ""),
        "ssid_redacted": bool(power_on and ip_addr and not cur_ssid),
        "ip": ip_addr,
        "rssi_dbm": details.get("rssi_dbm"),
        "tx_rate_mbps": details.get("tx_rate_mbps"),
        "saved_networks": saved[:24],
        "http_proxy_on": http_proxy_on,
        "socks_proxy_on": socks_proxy_on,
        "shadowrocket_1082": shadowrocket_1082,
        "thunderbolt_up": tb_up,
        "thunderbolt_ip": tb_ip,
    }


def _mini_probe_get(path: str, timeout: float = 3.5) -> dict[str, Any]:
    try:
        return MINI.read_probe(path, timeout)[0]
    except (ConnectionError, OSError, ValueError):
        return {}


def get_mini_wifi_panel(mini_overview: dict[str, Any] | None = None) -> dict[str, Any]:
    snapshot = mini_overview or {}
    online = snapshot.get("online") is True and not snapshot.get("stale")
    net = (snapshot.get("network") or {}) if online else {}
    wifi = net.get("wifi") or {}
    saved = []
    if online:
        if isinstance(wifi.get("saved_networks"), list):
            saved = [str(s).strip() for s in wifi.get("saved_networks") or [] if str(s).strip()][:24]
            _MINI_WIFI_CACHE.update(ts=time.monotonic(), data=saved)
        else:
            now = time.monotonic()
            if _MINI_WIFI_CACHE["data"] is None or now - _MINI_WIFI_CACHE["ts"] >= 25.0:
                command = (
                    "iface=$(networksetup -listallhardwareports | awk '/Wi-Fi|AirPort/{getline; print $2; exit}'); "
                    "networksetup -listpreferredwirelessnetworks ${iface:-en1} 2>/dev/null | tail -n +2 | head -n 16"
                )
                try:
                    out, _ = MINI.read_command(command, timeout=4)
                    saved = [line.strip() for line in out.splitlines() if line.strip()]
                except ConnectionError:
                    saved = _MINI_WIFI_CACHE["data"] or []
                _MINI_WIFI_CACHE.update(ts=now, data=saved)
            else:
                saved = _MINI_WIFI_CACHE["data"]
    return {
        "host": "mini",
        "ok": online,
        "iface": wifi.get("device") or wifi.get("interface") or "",
        "power_on": wifi.get("power_on"),
        "connected": wifi.get("connected"),
        "ssid": wifi.get("ssid") or ("已连接 Wi-Fi（名称隐藏）" if wifi.get("connected") else ""),
        "ip": wifi.get("ip") or net.get("local_ip") or "",
        "rssi_dbm": wifi.get("rssi_dbm"),
        "tx_rate_mbps": wifi.get("tx_rate_mbps"),
        "shadowrocket_1082": net.get("proxy_1082_alive"),
        "saved_networks": saved,
    }


def scan_wifi_networks(host: str = "book") -> dict[str, Any]:
    if host not in ("book", "mini"):
        return {"ok": False, "host": host, "reason": "unknown_host", "networks": []}

    def _parse_sp_json(raw: str) -> list[dict[str, Any]]:
        try:
            doc = json.loads(raw)
        except Exception:
            return []
        rows = []
        for block in (doc.get("SPAirPortDataType") or []) if isinstance(doc, dict) else []:
            for iface in (block.get("spairport_airport_interfaces") or []) if isinstance(block, dict) else []:
                cur = iface.get("spairport_current_network_information")
                if isinstance(cur, dict) and cur.get("_name") and cur["_name"] != "<redacted>":
                    rows.append({"ssid": cur["_name"], "signal": cur.get("spairport_signal_noise") or "", "channel": str(cur.get("spairport_network_channel") or ""), "current": True})
                for other in iface.get("spairport_airport_other_local_wireless_networks") or []:
                    if isinstance(other, dict) and other.get("_name") and other["_name"] != "<redacted>":
                        rows.append({"ssid": other["_name"], "signal": other.get("spairport_signal_noise") or "", "channel": str(other.get("spairport_network_channel") or ""), "current": False})
        return rows

    if host == "book":
        saved_set = set(get_local_wifi_panel().get("saved_networks") or [])
        # 1. Try fast compiled helper first
        if WIFI_HELPER_BIN.is_file():
            rc_h, out_h, _ = _run([str(WIFI_HELPER_BIN), "scan"], timeout=8)
            if rc_h == 0 and out_h:
                try:
                    hd = json.loads(out_h)
                    nets = [n for n in (hd.get("networks") or []) if n.get("ssid") and n.get("ssid") != "<redacted>"]
                    if nets:
                        for n in nets:
                            n["saved"] = n["ssid"] in saved_set
                        res = {"ok": True, "host": host, "source": "corewlan_helper", "current_ssid": hd.get("current_ssid") or "", "networks": nets[:30]}
                        _WIFI_SCAN_CACHE["book"] = {**res, "ts": time.monotonic()}
                        return res
                except Exception:
                    pass
        # 2. Signed /usr/bin/swift CoreWLAN scan (returns real unredacted nearby SSIDs on macOS 15/26!)
        sw = _scan_book_corewlan_swift()
        nets = [n for n in (sw.get("networks") or []) if n.get("ssid") and n.get("ssid") != "<redacted>"]
        if nets:
            for n in nets:
                n["saved"] = n["ssid"] in saved_set
            res = {
                "ok": True,
                "host": host,
                "source": "corewlan_swift",
                "current_ssid": sw.get("current_ssid") or "",
                "networks": nets[:30],
            }
            _WIFI_SCAN_CACHE["book"] = {**res, "ts": time.monotonic()}
            return res
        # 3. system_profiler JSON fallback (supports offline/test profiler output)
        rc_sp, out_sp, _ = _run(["system_profiler", "-json", "SPAirPortDataType"], timeout=8)
        if rc_sp == 0 and out_sp:
            sp_nets = _parse_sp_json(out_sp)
            if sp_nets:
                for n in sp_nets:
                    n["saved"] = n["ssid"] in saved_set
                res = {"ok": True, "host": host, "source": "system_profiler", "current_ssid": next((n["ssid"] for n in sp_nets if n.get("current")), ""), "networks": sp_nets[:30]}
                _WIFI_SCAN_CACHE["book"] = {**res, "ts": time.monotonic()}
                return res
        # 4. Fallback to saved preferred list if location privacy still redacts all SSIDs
        if saved_set:
            fallback = [{"ssid": s, "signal": "已保存热点", "channel": "", "current": False, "saved": True} for s in sorted(saved_set)[:24]]
            res = {"ok": True, "host": host, "source": "saved_fallback", "current_ssid": "", "redacted": True, "networks": fallback}
            _WIFI_SCAN_CACHE["book"] = {**res, "ts": time.monotonic()}
            return res
        return {"ok": False, "host": host, "reason": "scan_empty", "networks": []}

    if host == "mini":
        # 1. Prefer Mini HTTP probe (Zero SSH: uses mini_wifi_helper CoreWLAN + saved_networks over Keep-Alive+Gzip)
        probe = _mini_probe_get("/network/scan-wifi", timeout=14.0)
        if isinstance(probe, dict) and probe.get("ok") is True and isinstance(probe.get("networks"), list):
            clean = [n for n in probe["networks"] if n.get("ssid") and n.get("ssid") != "<redacted>"]
            saved_probe = [str(s).strip() for s in (probe.get("saved_networks") or []) if str(s).strip()]
            if clean:
                seen_ssids = {n["ssid"] for n in clean}
                for s in saved_probe:
                    if s not in seen_ssids:
                        clean.append({"ssid": s, "signal": "Mini 已保存", "channel": "", "current": False, "saved": True})
                res = {
                    "ok": True,
                    "host": host,
                    "source": probe.get("source") or "mini_probe",
                    "current_ssid": probe.get("current_ssid") or "",
                    "saved_networks": saved_probe[:24],
                    "networks": clean[:30],
                }
                _WIFI_SCAN_CACHE["mini"] = {**res, "ts": time.monotonic()}
                return res
            if saved_probe:
                fallback = [{"ssid": s, "signal": "Mini 已保存", "channel": "", "current": False, "saved": True} for s in saved_probe[:24]]
                res = {"ok": True, "host": host, "source": "mini_probe_saved", "saved_networks": saved_probe[:24], "redacted": True, "networks": fallback}
                _WIFI_SCAN_CACHE["mini"] = {**res, "ts": time.monotonic()}
                return res
            # Probe returned explicit empty scan without redacted items: trust HTTP probe without spawning SSH
            if not probe["networks"]:
                res = {"ok": True, "host": host, "source": probe.get("source") or "mini_probe", "networks": []}
                _WIFI_SCAN_CACHE["mini"] = {**res, "ts": time.monotonic()}
                return res
        # 2. SSH fallback only if HTTP probe was unreachable or returned only redacted placeholders
        remote_cmd = (
            "iface=$(networksetup -listallhardwareports | awk '/Wi-Fi|AirPort/{getline; print $2; exit}'); iface=${iface:-en1}; "
            "saved=$(networksetup -listpreferredwirelessnetworks \"$iface\" 2>/dev/null | tail -n +2 | head -n 20); "
            "echo \"===SAVED===\"; printf '%s\\n' \"$saved\"; "
            "echo \"===SCAN===\"; "
            f"/usr/bin/swift -e {shlex.quote(_SWIFT_WIFI_SCAN_CODE)} 2>/dev/null || true"
        )
        try:
            out, route = MINI.read_command(remote_cmd, timeout=18)
        except ConnectionError:
            cached = _WIFI_SCAN_CACHE.get("mini")
            if cached:
                return {**cached, "stale": True}
            return {"ok": False, "host": host, "reason": "mini_unreachable", "networks": []}
        if out.lstrip().startswith("{") and "SPAirPortDataType" in out:
            sp_nets = _parse_sp_json(out)
            if sp_nets:
                res = {"ok": True, "host": host, "source": f"mini_profiler:{route}", "networks": sp_nets[:30]}
                _WIFI_SCAN_CACHE["mini"] = {**res, "ts": time.monotonic()}
                return res
        saved_lines: list[str] = []
        scan_json: dict[str, Any] = {}
        section = ""
        for ln in out.splitlines():
            s = ln.strip()
            if s == "===SAVED===":
                section = "saved"
                continue
            if s == "===SCAN===":
                section = "scan"
                continue
            if section == "saved" and s:
                saved_lines.append(s)
            elif section == "scan" and s.startswith("{"):
                try:
                    scan_json = json.loads(s)
                except Exception:
                    pass
        saved_set = set(saved_lines)
        nets = [n for n in (scan_json.get("networks") or []) if n.get("ssid") and n.get("ssid") != "<redacted>"]
        if nets:
            for n in nets:
                n["saved"] = n["ssid"] in saved_set
            res = {
                "ok": True,
                "host": host,
                "source": f"mini_corewlan:{route}",
                "current_ssid": scan_json.get("current_ssid") or "",
                "networks": nets[:30],
            }
            _WIFI_SCAN_CACHE["mini"] = {**res, "ts": time.monotonic()}
            return res
        # If macOS on Mini redacted nearby SSIDs (no Location Services on Mini), still surface saved networks cleanly
        if saved_lines:
            fallback = [{"ssid": s, "signal": "Mini 已保存（需 Mini 定位权限显全量附近）", "channel": "", "current": False, "saved": True} for s in saved_lines]
            res = {"ok": True, "host": host, "source": f"mini_saved:{route}", "redacted": True, "networks": fallback}
            _WIFI_SCAN_CACHE["mini"] = {**res, "ts": time.monotonic()}
            return res
        return {"ok": False, "host": host, "reason": "mini_scan_empty", "networks": []}
    return {"ok": False, "host": host, "reason": "unknown_host", "networks": []}


def _current_ssid(output: str) -> str:
    match = re.match(r"^Current (?:Wi-Fi|AirPort) Network:\s*(.+)$", output.strip(), re.IGNORECASE)
    name = match.group(1).strip() if match else ""
    return "" if name.lower() in ("<redacted>", "redacted") else name


_REMOTE_WIFI_IFACE_SH = (
    'iface=$(/usr/sbin/networksetup -listallhardwareports | /usr/bin/awk '
    "'/Wi-Fi|AirPort/{getline; print $2; exit}'); iface=${iface:-en1}; "
)


def read_wifi_switch_status(host: str) -> dict[str, Any]:
    if host == "book":
        name, _ = _local_wifi_association(_detect_wifi_iface_local())
        return {"ok": True, "host": host, "ssid": name, "verified": bool(name)}
    if host != "mini":
        return {"ok": False, "reason": "unknown_host"}
    current = _mini_probe_get("/network/wifi-status", timeout=6)
    if current.get("ok"):
        return {"ok": True, "host": host, "ssid": current.get("ssid") or "", "verified": bool(current.get("verified"))}
    try:
        name, _ = MINI.read_command(_REMOTE_WIFI_IFACE_SH + WIFI_ASSOCIATION_SH + 'wifi_ssid "$iface"', timeout=6)
    except ConnectionError:
        return {"ok": False, "host": host, "reason": "mini_wifi_state_unavailable"}
    return {"ok": True, "host": host, "ssid": name.strip(), "verified": bool(name.strip())}


def _connection_mode(online: bool, active: bool, direct: str, relay: str, peer_relay: bool) -> str:
    if not online:
        return "离线"
    if direct:
        return "直连 P2P"
    if peer_relay:
        return "节点中继"
    if active and relay:
        return f"中继 DERP（{relay}）"
    return "待机"


def switch_wifi(host: str, ssid: str, password: str = "") -> dict[str, Any]:
    """Switch Wi-Fi on Book locally or on Mini remotely (with safe auto-rollback if Mini loses connectivity)."""
    ssid_clean = (ssid or "").strip()
    if not ssid_clean:
        return {"ok": False, "reason": "ssid_required"}
    if any(c in ssid or c in password for c in ("\r", "\n", "\x00")):
        return {"ok": False, "reason": "invalid_wifi_input"}
    if host == "book":
        iface = _detect_wifi_iface_local()
        before_link = _local_wifi_link_fingerprint(iface)
        cmd = ["/usr/sbin/networksetup", "-setairportnetwork", iface, ssid_clean]
        if password:
            cmd.append(password)
        rc, out, err = _run(cmd, timeout=12)
        if rc == -1 and err == "命令超时":
            return {"ok": False, "status": "unknown", "host": host, "message": "系统回执超时，正在回读 Wi-Fi"}
        command_rejected = rc != 0 or bool(re.search(r"could not|failed|error", out + "\n" + err, re.IGNORECASE))
        _WIFI_SCAN_CACHE.pop(host, None)
        for delay in (0, 0.25, 0.65):
            if delay:
                time.sleep(delay)
            current, _ = _local_wifi_association(iface)
            if current == ssid_clean:
                return {"ok": True, "status": "confirmed", "host": host, "ssid": ssid_clean, "message": "已连接目标 Wi-Fi"}
        after_link = _local_wifi_link_fingerprint(iface)
        if (
            before_link.get("ip")
            and after_link.get("ip")
            and before_link != after_link
        ):
            return {
                "ok": False,
                "status": "changed_unverified",
                "host": host,
                "ssid": ssid_clean,
                "before": before_link,
                "after": after_link,
                "message": "链路地址已变化，但 macOS 隐藏了当前 Wi-Fi 名称，无法确认目标 SSID",
            }
        if command_rejected:
            return {"ok": False, "status": "rejected", "host": host, "message": "系统未接受 Wi-Fi 切换，检查网络是否可用及密码是否正确"}
        return {"ok": False, "status": "unknown", "host": host, "message": "系统已受理，尚未确认目标 Wi-Fi"}
    if host == "mini":
        # 1. Prefer Mini HTTP probe /network/switch-wifi (Zero SSH over Keep-Alive+Gzip)
        try:
            res, route = MINI.write_probe_with_route(
                "/network/switch-wifi",
                {"ssid": ssid_clean, "password": password},
                timeout=12,
                preferred=None,
            )
        except ProbeUnavailable:
            pass
        except UnconfirmedWrite:
            return {"ok": False, "status": "unknown", "host": host,
                    "message": "远程切网回执未知，请先查设备当前网络"}
        except urllib.error.HTTPError as exc:
            return {"ok": False, "status": "rejected", "host": host,
                    "message": f"Mini 拒绝了远程切网（HTTP {exc.code}）"}
        else:
            if res.get("ok") is True and res.get("status") == "scheduled":
                return {
                    "ok": True,
                    "status": "scheduled",
                    "host": host,
                    "ssid": ssid_clean,
                    "transport": f"{route}_http",
                    "message": f"已通过 {route} HTTP 下发远程切网指令，等待 Mini 确认",
                }
            if res.get("ok") is False:
                return {"ok": False, "status": "rejected", "host": host, "message": "Mini 拒绝了远程切网"}
            return {"ok": False, "status": "unknown", "host": host, "message": "远程切网回执未知，请先查设备当前网络"}
        # 2. SSH fallback only if HTTP probe does not support /network/switch-wifi or is unreachable
        remote_cmd = (
            'IFS= read -r ssid || exit 2; IFS= read -r password || exit 2; '
            + _REMOTE_WIFI_IFACE_SH
            +
            'set -- "$iface" "$ssid"; [ -z "$password" ] || set -- "$@" "$password"; '
            f'nohup sh -c {shlex.quote(WIFI_SWITCH_SH)} sh "$@" </dev/null >/dev/null 2>&1 & echo SCHEDULED'
        )
        try:
            out, _ = MINI.write_command(remote_cmd, f"{ssid_clean}\n{password}\n".encode(), timeout=8)
        except UnconfirmedWrite:
            return {"ok": False, "status": "unknown", "host": host,
                    "message": "远程切网回执未知，请先查设备当前网络"}
        except ConnectionError:
            return {"ok": False, "status": "unreachable", "host": host,
                    "message": "没有可用的远程管理链路"}
        scheduled = "SCHEDULED" in out.splitlines()
        return {"ok": scheduled, "status": "scheduled" if scheduled else "failed", "host": host, "ssid": ssid_clean,
                "message": "已下发远程切网指令，等待 Mini 确认" if scheduled else "远程切网指令未获确认"}
    return {"ok": False, "reason": "unknown_host"}


def toggle_wifi_power(host: str, on: bool) -> dict[str, Any]:
    state = "on" if on else "off"
    if host == "book":
        iface = _detect_wifi_iface_local()
        rc, out, err = _run(["networksetup", "-setairportpower", iface, state], timeout=6)
        if rc != 0 or re.search(r"failed|error", out + "\n" + err, re.IGNORECASE):
            return {"ok": False, "host": host, "power_on": None, "message": "Wi-Fi 电源设置失败"}
        rc, current, _ = _run(["networksetup", "-getairportpower", iface], timeout=3)
        match = re.search(r":\s*(On|Off)$", current, re.IGNORECASE) if rc == 0 else None
        observed = match.group(1).lower() == "on" if match else None
        confirmed = observed == on
        return {"ok": confirmed, "host": host, "power_on": observed,
                "message": f"Wi-Fi 已{'开启' if on else '关闭'}" if confirmed else "未确认 Wi-Fi 电源状态"}
    return {"ok": False, "reason": "remote_power_off_blocked_for_safety", "message": "为防止远程失联，禁止远程关闭 Mac mini Wi-Fi 电源"}


def build_network_hub(overview: dict[str, Any]) -> dict[str, Any]:
    """Unified Network Topology + Tailscale Transfer + Wi-Fi Management + Tunnels snapshot."""
    gateway = magpie_control.gateway_runtime()
    ts = get_tailscale_detail(overview.get("tailscale"))
    book_wifi = get_local_wifi_panel()
    mini_wifi = get_mini_wifi_panel(overview.get("mini"))
    book_net = (overview.get("book") or {}).get("network") or {}
    mini = overview.get("mini") or {}
    mini_net = mini.get("network") or {}
    traffic = overview.get("traffic") or {}
    _record_interface_traffic({
        "book": book_net,
        "mini": mini_net if mini.get("online") and not mini.get("stale") else {},
        "thunderbolt": _read_bridge_counters() if book_wifi.get("thunderbolt_up") else {},
    })

    # Active SSH tunnels & local bridges
    rc_l, lsof_out, _ = _run(["lsof", "-iTCP", "-sTCP:LISTEN", "-n", "-P"], timeout=3)
    def _port_up(port: int) -> bool:
        return f":{port} " in lsof_out or f":{port}\n" in lsof_out

    peer: dict[str, Any] = next(
        (
            p
            for p in ts.get("peers", [])
            if isinstance(p, dict)
            and (p.get("ip") == MINI_IP or "mini" in str(p.get("hostname") or "").lower())
        ),
        {},
    )
    mini_proxy = mini_wifi.get("shadowrocket_1082")
    proxy_state = "未知" if mini_proxy is None else ("在线" if mini_proxy else "离线")

    links_matrix = [
        {
            "id": "tailscale_mesh",
            "name": "Tailscale 加密组网（主跨机总线）",
            "kind": "mesh",
            "status": "ok" if ts.get("ok") and peer.get("online") else "err",
            "detail": f"Book 192.0.2.12 ⇄ Mini 192.0.2.11 · 累计 {ts.get('total_gb', 0)} GB",
            "mode": peer.get("conn_mode") if peer.get("online") else "未连接",
        },
        {
            "id": "thunderbolt",
            "name": "雷雳桥接直连",
            "kind": "cable",
            "status": "ok" if book_wifi.get("thunderbolt_up") else "muted",
            "detail": f"直连 IP {book_wifi.get('thunderbolt_ip')}" if book_wifi.get("thunderbolt_up") else "待直连 · 外出时使用 Tailscale",
            "mode": "有线网桥" if book_wifi.get("thunderbolt_up") else "待命",
        },
        {
            "id": "shadowrocket",
            "name": "Shadowrocket 本地代理 (1082)",
            "kind": "proxy",
            "status": "ok" if book_wifi.get("shadowrocket_1082") else "warn",
            "detail": f"Book 1082 {'在线' if book_wifi.get('shadowrocket_1082') else '离线'} · Mini 1082 {proxy_state}",
            "mode": "HTTP/SOCKS5 混合",
        },
        {
            "id": "tunnel_stock",
            "name": "行情加密隧道 (8794)",
            "kind": "tunnel",
            "status": "ok" if _port_up(8794) else "warn",
            "detail": "Book 127.0.0.1:8794 → Mini 实时行情中心",
            "mode": "雷雳/Tailscale 双模 HTTP 长连接",
        },
        {
            "id": "gateway_guard",
            "name": "外部模型 API 网关与防断流中继 (21003 / 21002 / 3425)",
            "kind": "gateway",
            "status": "ok" if gateway["online"] and _port_up(21002) else "warn",
            "detail": f"{gateway['name']} {gateway['port']} {gateway['status_text']} · 内置引擎 21003 {'在线' if _port_up(21003) else '待启'} · 防超时 21002 {'通' if _port_up(21002) else '断'}",
            "mode": "本机低延迟",
        },
    ]

    return {
        "ok": True,
        "ts": dt.datetime.now().isoformat(timespec="seconds"),
        "tailscale": ts,
        "book_wifi": book_wifi,
        "mini_wifi": mini_wifi,
        "book_net": book_net,
        "mini_net": mini_net,
        "traffic": traffic,
        "links_matrix": links_matrix,
        "transport": MINI.status(),
        "transport_mode": MINI.active_mode(),
    }
