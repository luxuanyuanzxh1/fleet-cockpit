#!/usr/bin/env python3
"""Built-in Sleepless replacement engine for Fleet Cockpit.

Features:
- Keep MacBook awake (display/system/lid-closed where permitted via caffeinate / pmset)
- Preset timers (30m / 1h / 2h / 4h / indefinite)
- Auto-off at battery floor percentage & Low Power Mode
- Persistent session history log + usage statistics
"""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import pathlib
import re
import subprocess
import tempfile
import threading
import time
import uuid
from typing import Any, BinaryIO

STATE_DIR = pathlib.Path.home() / "Library/Application Support/DualMacAgents"
HISTORY_FILE = STATE_DIR / "sleepless_history.json"
PREFS_FILE = STATE_DIR / "sleepless_prefs.json"
LID_CLEAR = b"0"
LID_OWNED = b"1"
LID_RELEASING = b"?"

DEFAULT_PREFS: dict[str, Any] = {
    "keep_display": False,
    "prevent_lid_sleep": True,
    "battery_floor_pct": 20,
    "auto_off_low_power": True,
    "default_duration_min": 120,
}


class SleeplessController:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._active: bool = False
        self._started_at: float | None = None
        self._expires_at: float | None = None
        self._planned_minutes: int | None = None
        self._session_id: str | None = None
        self._source: str = "web"
        self._mode_label: str = "系统保持唤醒"
        self._lid_pmset_applied: bool = False
        self._lid_record: BinaryIO | None = None
        self._lid_restore_pending = False
        self._stop_retry_reason: str | None = None
        self._prefs: dict[str, Any] = self._load_prefs()
        self._history: list[dict[str, Any]] = self._load_history()
        self._recover_lid()
        self._watchdog = threading.Thread(target=self._watchdog_loop, daemon=True, name="sleepless-watchdog")
        self._watchdog.start()

    def _load_prefs(self) -> dict[str, Any]:
        prefs = dict(DEFAULT_PREFS)
        try:
            if PREFS_FILE.is_file():
                raw = json.loads(PREFS_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    prefs.update(raw)
        except Exception:
            pass
        return prefs

    def _save_prefs(self) -> bool:
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=STATE_DIR, delete=False) as out:
                tmp = pathlib.Path(out.name)
                try:
                    json.dump(self._prefs, out, ensure_ascii=False, indent=2)
                    out.flush()
                    tmp.replace(PREFS_FILE)
                finally:
                    tmp.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    def _load_history(self) -> list[dict[str, Any]]:
        try:
            if HISTORY_FILE.is_file():
                raw = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    return raw[-200:]
        except Exception:
            pass
        return []

    def _save_history(self) -> None:
        try:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            HISTORY_FILE.write_text(
                json.dumps(self._history[-200:], ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    @staticmethod
    def read_power_info() -> dict[str, Any]:
        battery_pct: int | None = None
        on_ac: bool | None = None
        low_power_mode: bool | None = None
        sleep_disabled: bool | None = None
        try:
            out = subprocess.check_output(["/usr/bin/pmset", "-g", "batt"], timeout=2, text=True)
            if "AC Power" in out or "Battery Power" in out:
                on_ac = "AC Power" in out
            m = re.search(r"(\d+)%", out)
            if m:
                battery_pct = int(m.group(1))
        except Exception:
            pass
        try:
            out2 = subprocess.check_output(["/usr/bin/pmset", "-g"], timeout=2, text=True)
            m_lp = re.search(r"^\s*lowpowermode[ \t]+([01])[ \t]*$", out2, re.I | re.M)
            if m_lp:
                low_power_mode = m_lp.group(1) == "1"
            m_ds = re.search(r"^\s*SleepDisabled[ \t]+([01])[ \t]*$", out2, re.I | re.M)
            if m_ds:
                sleep_disabled = m_ds.group(1) == "1"
        except Exception:
            pass
        return {
            "battery_pct": battery_pct,
            "on_ac": on_ac,
            "low_power_mode": low_power_mode,
            "sleep_disabled": sleep_disabled,
        }

    @staticmethod
    def _try_pmset_disablesleep(enable: bool) -> bool | None:
        """Try non-interactive sudo pmset disablesleep only if passwordless sudoers rule exists."""
        val = "1" if enable else "0"
        try:
            res = subprocess.run(
                ["/usr/bin/sudo", "-n", "/usr/bin/pmset", "-a", "disablesleep", val],
                capture_output=True,
                timeout=2,
            )
            return res.returncode == 0
        except Exception:
            return None

    def _open_lid_record(self, *, create: bool) -> None:
        if self._lid_record is not None:
            return
        flags = os.O_RDWR
        if create:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            flags |= os.O_CREAT
        fd = os.open(STATE_DIR / "sleepless_lid.owner", flags, 0o600)
        record = os.fdopen(fd, "r+b", buffering=0)
        try:
            # Keep this inode locked until release. A second server must not recover a live session.
            fcntl.flock(record, fcntl.LOCK_EX | fcntl.LOCK_NB)
            marker = record.read(2)
            if marker not in (b"", LID_CLEAR, LID_OWNED, LID_RELEASING):
                raise ValueError("无法识别合盖所有权记录")
        except (OSError, ValueError):
            record.close()
            raise
        self._lid_record = record
        self._lid_pmset_applied = marker == LID_OWNED
        self._lid_restore_pending = marker == LID_RELEASING

    def _write_lid_record(self, marker: bytes) -> None:
        record = self._lid_record
        assert record is not None
        record.seek(0)
        record.write(marker)
        os.fsync(record.fileno())

    def _close_lid_record(self) -> None:
        if self._lid_record is not None:
            self._lid_record.close()
            self._lid_record = None

    def _forget_lid(self) -> str | None:
        # Retiring the receipt must never grant a new system write, even on a disk error.
        self._lid_pmset_applied = False
        try:
            self._write_lid_record(LID_CLEAR)
        except OSError:
            self._lid_restore_pending = True
            return "合盖已恢复，所有权记录待更新"
        self._lid_restore_pending = False
        self._close_lid_record()
        return None

    def _restore_lid(self) -> str | None:
        if self._lid_record is None:
            return None
        observed = self.read_power_info()["sleep_disabled"]
        if observed is False:
            return self._forget_lid()
        self._lid_restore_pending = True
        if observed is None:
            return "系统合盖状态未知，待恢复，将自动复查"
        if not self._lid_pmset_applied:
            return self._forget_lid() or "上次恢复期间合盖设置来源未确认，已保留当前设置"
        try:
            # A crash after the reset must not let a subsequent external "on" inherit our receipt.
            self._write_lid_record(LID_RELEASING)
            applied = self._try_pmset_disablesleep(False)
            observed = self.read_power_info()["sleep_disabled"]
            if observed is False:
                return self._forget_lid()
            if observed is None and applied is not False:
                self._lid_pmset_applied = False
                return "合盖恢复结果未知，将自动复查系统状态"
            self._write_lid_record(LID_OWNED)
        except OSError:
            return "无法更新合盖所有权记录，待恢复"
        return "本工具的合盖设置待恢复，将自动重试"

    def _recover_lid(self) -> None:
        try:
            self._open_lid_record(create=False)
        except (OSError, ValueError):
            return
        if self._lid_pmset_applied or self._lid_restore_pending:
            self._restore_lid()
        else:
            self._close_lid_record()

    def _observed_power(self) -> dict[str, Any]:
        pwr = self.read_power_info()
        if (self._lid_pmset_applied or self._lid_restore_pending) and pwr["sleep_disabled"] is False:
            self._forget_lid()
        return pwr

    def _enable_lid(self) -> str | None:
        try:
            self._open_lid_record(create=True)
            if self._lid_restore_pending:
                return "上次合盖恢复待确认，将自动复查"
            observed = self.read_power_info()["sleep_disabled"]
            if observed is None:
                return "系统合盖状态未知，已保留当前设置"
            if observed is True:
                return None
            self._lid_pmset_applied = False
            self._write_lid_record(LID_CLEAR)
            if not self._try_pmset_disablesleep(True):
                return "未能开启合盖防休眠"
            if self.read_power_info()["sleep_disabled"] is not True:
                return "未能确认合盖防休眠已开启"
            # A crash before this confirmation leaves the flag unattributed, never eligible for rollback.
            self._lid_pmset_applied = True
            try:
                self._write_lid_record(LID_OWNED)
            except OSError:
                return self._restore_lid() or "无法保存合盖所有权记录，已恢复原设置"
            return None
        except (OSError, ValueError):
            return "无法取得合盖所有权记录，已保留系统设置"
        finally:
            if not self._lid_pmset_applied and not self._lid_restore_pending:
                self._close_lid_record()

    def update_prefs(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if "keep_display" in updates:
                self._prefs["keep_display"] = bool(updates["keep_display"])
            if "prevent_lid_sleep" in updates:
                self._prefs["prevent_lid_sleep"] = bool(updates["prevent_lid_sleep"])
            if "battery_floor_pct" in updates:
                val = int(updates["battery_floor_pct"])
                self._prefs["battery_floor_pct"] = max(5, min(80, val))
            if "auto_off_low_power" in updates:
                self._prefs["auto_off_low_power"] = bool(updates["auto_off_low_power"])
            if "default_duration_min" in updates:
                val = int(updates["default_duration_min"])
                self._prefs["default_duration_min"] = max(0, min(1440, val))
            saved = self._save_prefs()
            error = None
            if "prevent_lid_sleep" in updates:
                if not self._prefs["prevent_lid_sleep"]:
                    error = self._restore_lid()
                elif self._active:
                    if self._lid_restore_pending:
                        error = self._restore_lid()
                    if not error:
                        error = self._enable_lid()
            status = self.status()
            if not saved:
                error = (error + "。 " if error else "") + "偏好未能保存到磁盘"
            if error:
                status.update(ok=False, error=error)
            return status

    def enable(
        self,
        *,
        duration_minutes: int | None = None,
        keep_display: bool | None = None,
        prevent_lid_sleep: bool | None = None,
        source: str = "web",
    ) -> dict[str, Any]:
        with self._lock:
            pwr = self._observed_power()
            floor = int(self._prefs.get("battery_floor_pct", 20))
            if pwr["on_ac"] is False and pwr["battery_pct"] is not None and pwr["battery_pct"] <= floor:
                return {
                    "ok": False,
                    "error": f"当前电量 {pwr['battery_pct']}% 已低于安全下限 {floor}%，未开启防休眠",
                    "status": self.status(),
                }
            if self._prefs.get("auto_off_low_power") and pwr["low_power_mode"]:
                return {
                    "ok": False,
                    "error": "系统当前处于低电量模式，按策略阻止开启防休眠",
                    "status": self.status(),
                }

            if self._active or self._lid_restore_pending:
                error = self._stop_locked(reason="切换新定时")
                if error:
                    return {"ok": False, "error": error, "status": self.status()}

            if keep_display is not None:
                self._prefs["keep_display"] = bool(keep_display)
            if prevent_lid_sleep is not None:
                self._prefs["prevent_lid_sleep"] = bool(prevent_lid_sleep)
            saved = self._save_prefs()

            flags = ["-i", "-m", "-s", "-w", str(os.getpid())]
            if self._prefs.get("keep_display"):
                flags.insert(0, "-d")
            if duration_minutes and duration_minutes > 0:
                flags.extend(["-t", str(int(duration_minutes) * 60)])

            try:
                self._proc = subprocess.Popen(
                    ["/usr/bin/caffeinate", *flags],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                return {"ok": False, "error": "无法启动 caffeinate", "status": self.status()}
            warning = self._enable_lid() if self._prefs.get("prevent_lid_sleep") else None
            if not saved:
                warning = (warning + "。 " if warning else "") + "偏好未能保存到磁盘"

            now = time.time()
            self._active = True
            self._started_at = now
            self._planned_minutes = int(duration_minutes) if (duration_minutes and duration_minutes > 0) else None
            self._expires_at = (now + self._planned_minutes * 60) if self._planned_minutes else None
            self._session_id = uuid.uuid4().hex[:10]
            self._source = source
            self._mode_label = "系统与屏幕防休眠" if self._prefs.get("keep_display") else "系统防休眠"
            result = {"ok": True, "status": self.status()}
            if warning:
                result["warning"] = warning
            return result

    def _stop_locked(self, reason: str) -> str | None:
        if self._proc is not None:
            try:
                if self._proc.poll() is None:
                    self._proc.terminate()
                    try:
                        self._proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        self._proc.kill()
                        self._proc.wait(timeout=2)
            except (OSError, subprocess.SubprocessError):
                if self._proc.poll() is None:
                    self._stop_retry_reason = reason
                    self._restore_lid()
                    return "caffeinate 尚未退出，将自动重试"
            self._proc = None
        self._stop_retry_reason = None
        was_lid_owned = self._lid_pmset_applied
        error = self._restore_lid()

        if self._active and self._started_at is not None:
            ended = time.time()
            dur_sec = max(1, int(round(ended - self._started_at)))
            rec = {
                "id": self._session_id or uuid.uuid4().hex[:10],
                "started_at": dt.datetime.fromtimestamp(self._started_at).isoformat(timespec="seconds"),
                "ended_at": dt.datetime.fromtimestamp(ended).isoformat(timespec="seconds"),
                "duration_sec": dur_sec,
                "planned_minutes": self._planned_minutes,
                "mode": self._mode_label + (" · 合盖防休眠" if was_lid_owned else ""),
                "source": self._source,
                "end_reason": reason,
            }
            self._history.append(rec)
            self._save_history()

        self._active = False
        self._started_at = None
        self._expires_at = None
        self._planned_minutes = None
        self._session_id = None
        return error

    def _force_clear_system_lid(self) -> str | None:
        observed = self.read_power_info()["sleep_disabled"]
        if observed is False:
            self._forget_lid() if self._lid_record is not None else None
            self._lid_pmset_applied = False
            self._lid_restore_pending = False
            return None
        if observed is None:
            return "系统合盖状态未知，未能强制关闭"
        applied = self._try_pmset_disablesleep(False)
        after = self.read_power_info()["sleep_disabled"]
        if after is False:
            if self._lid_record is not None:
                self._forget_lid()
            self._lid_pmset_applied = False
            self._lid_restore_pending = False
            return None
        if applied is False:
            return "系统拒绝关闭合盖防休眠（请检查 pmset 免密权限）"
        return "已发送关闭指令，但系统仍处于合盖防休眠状态"

    def disable(self, reason: str = "手动关闭", force_lid: bool = False) -> dict[str, Any]:
        with self._lock:
            error = self._stop_locked(reason=reason)
            if force_lid and not error:
                error = self._force_clear_system_lid()
            if error:
                return {"ok": False, "error": error, "status": self.status()}
            return {"ok": True, "status": self.status()}

    def _watchdog_loop(self) -> None:
        while True:
            time.sleep(5.0)
            self._watchdog_tick()

    def _watchdog_tick(self) -> None:
        with self._lock:
            if not self._active:
                self._recover_lid()
                return
            if self._stop_retry_reason:
                self._stop_locked(reason=self._stop_retry_reason)
                return
            if self._expires_at is not None and time.time() >= self._expires_at:
                self._stop_locked(reason="定时到期自动关闭")
                return
            if self._proc is not None and self._proc.poll() is not None:
                self._stop_locked(reason="caffeinate 已退出")
                return
            pwr = self._observed_power()
            floor = int(self._prefs.get("battery_floor_pct", 20))
            if pwr["on_ac"] is False and pwr["battery_pct"] is not None and pwr["battery_pct"] <= floor:
                self._stop_locked(reason=f"电量降至 {pwr['battery_pct']}% 自动保护关闭")
            elif self._prefs.get("auto_off_low_power") and pwr["low_power_mode"]:
                self._stop_locked(reason="进入低电量模式自动关闭")
            elif self._lid_restore_pending:
                self._restore_lid()

    def clear_history(self) -> dict[str, Any]:
        with self._lock:
            self._history = []
            self._save_history()
            return {"ok": True, "status": self.status()}

    def history(self, period: str, start: str = "", end: str = "") -> dict[str, Any]:
        from history_ranges import history_window

        window = history_window(period, start, end)
        first = window.start.date().isoformat()
        stop = window.stop.date().isoformat()
        with self._lock:
            items = [item for item in reversed(self._history[-200:])
                     if first <= str(item.get("started_at") or "")[:10] < stop]
        return {"ok": True, **window.metadata(), "items": items}

    def status(self) -> dict[str, Any]:
        with self._lock:
            pwr = self._observed_power()
            lid = pwr["sleep_disabled"]
            if lid is None:
                lid_label = "合盖防休眠状态未知"
            elif lid:
                owner = "本工具" if self._lid_pmset_applied else "来源未确认"
                lid_label = f"合盖防休眠已开（{owner}）"
            else:
                lid_label = "合盖防休眠已关"
            if self._lid_restore_pending:
                lid_label += " · 待恢复"
            now = time.time()
            remaining_sec = max(0, int(round(self._expires_at - now))) if (self._active and self._expires_at) else None
            elapsed_sec = max(0, int(round(now - self._started_at))) if (self._active and self._started_at) else 0

            today_prefix = dt.date.today().isoformat()
            today_sec = sum(int(h.get("duration_sec") or 0) for h in self._history if str(h.get("started_at", "")).startswith(today_prefix))
            if self._active:
                today_sec += elapsed_sec
            total_sec = sum(int(h.get("duration_sec") or 0) for h in self._history) + (elapsed_sec if self._active else 0)

            # Check if legacy Sleepless.app is still running
            legacy_running = False
            try:
                res = subprocess.run(["/usr/bin/pgrep", "-x", "Sleepless"], capture_output=True, timeout=1)
                legacy_running = res.returncode == 0
            except Exception:
                pass

            return {
                "ok": True,
                "active": self._active,
                "mode_label": f"{self._mode_label if self._active else '会话已关闭'} · {lid_label}",
                "lid_label": lid_label,
                "lid_pmset_applied": self._lid_pmset_applied,
                "lid_restore_pending": self._lid_restore_pending,
                "started_at": dt.datetime.fromtimestamp(self._started_at).isoformat(timespec="seconds") if self._started_at else None,
                "expires_at": dt.datetime.fromtimestamp(self._expires_at).isoformat(timespec="seconds") if self._expires_at else None,
                "planned_minutes": self._planned_minutes,
                "elapsed_sec": elapsed_sec,
                "remaining_sec": remaining_sec,
                "prefs": dict(self._prefs),
                "power": pwr,
                "legacy_sleepless_running": legacy_running,
                "stats": {
                    "today_minutes": round(today_sec / 60.0, 1),
                    "total_hours": round(total_sec / 3600.0, 2),
                    "sessions_count": len(self._history),
                },
                "history": list(reversed(self._history[-40:])),
            }


CONTROLLER = SleeplessController()
