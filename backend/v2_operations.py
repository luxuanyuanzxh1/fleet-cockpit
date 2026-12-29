"""Whitelisted v2 control-operation coordinator with write-ahead persistence and readback verification."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import re
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from typing import Any, Callable

try:
    from mini_transport import ProbeUnavailable, UnconfirmedWrite
except Exception:  # pragma: no cover - fallback when imported standalone

    class UnconfirmedWrite(ConnectionError):  # type: ignore[no-redef]
        pass

    class ProbeUnavailable(ConnectionError):  # type: ignore[no-redef]
        pass


HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
DEFAULT_DB_PATH = ROOT / "state" / "v2-operations.sqlite3"

OP_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,96}$")
SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9._:@/-]{1,96}$")

OPERATION_STATUSES = frozenset(
    {
        "accepted",
        "in_flight",
        "confirmed",
        "observed_match",
        "partial",
        "unknown",
        "rejected",
        "failed",
    }
)

STRICT_FORBIDDEN_KEYS = frozenset(
    {
        "password",
        "secret",
        "token",
        "api_key",
        "otp",
        "otp_code",
        "verification_code",
        "raw_logs",
        "raw_body",
        "request_body",
        "cookie",
        "session_cookie",
        "headers",
        "authorization",
        "passphrase",
        "private_key",
        "credential",
        "credentials",
        "prompt",
        "messages",
        "transcript",
    }
)

CONTROL_ENVELOPE_KEYS = frozenset(
    {
        "op_id",
        "expected_revision",
        "op_target",
        "v2_op",
        "source_window",
        "task_id",
    }
)

REJECTION_REASONS = frozenset(
    {
        "rejected",
        "permission_denied",
        "unauthorized",
        "forbidden",
        "cancelled",
        "user_cancelled",
        "keychain_locked",
        "vault_locked",
        "credential_locked",
        "invalid_input",
        "invalid_host",
        "invalid_action_parameters",
        "invalid_mini_cron",
        "unsupported_automation_kind",
        "unsupported_operation",
        "missing_fields",
        "op_id_conflict",
        "revision_conflict",
        "target_mismatch",
        "persistence_unavailable",
        "expired_receipt",
    }
)

UNKNOWN_REASONS = frozenset(
    {
        "unknown",
        "unconfirmed_write",
        "unconfirmed_readback",
        "timeout",
        "timed_out",
        "response_lost",
        "pending_verification",
        "recovered_after_restart",
    }
)

SECRET_PATTERN_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{12,}|AIza[0-9A-Za-z_-]{16,}|Bearer\s+[A-Za-z0-9._-]{10,})",
    re.IGNORECASE,
)


def _now_iso(now_wall: float | None = None) -> str:
    ts = time.time() if now_wall is None else now_wall
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def _parse_ts_epoch(raw: Any) -> float | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = float(raw)
        return val if val > 0 else None
    if isinstance(raw, str) and raw.strip():
        text = raw.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = dt.datetime.fromisoformat(text)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            return parsed.timestamp()
        except ValueError:
            return None
    return None


def _is_expired_receipt(res: dict[str, Any], readback: dict[str, Any] | None, started_at: float) -> bool:
    if res.get("stale") is True or res.get("receipt_expired") is True:
        return True
    if str(res.get("reason") or res.get("code") or "").strip().lower() == "expired_receipt":
        return True
    if isinstance(readback, dict) and (readback.get("stale") is True or readback.get("receipt_expired") is True):
        return True
    # If an explicit readback/status timestamp is provided and clearly predates operation start, treat as expired.
    candidates = []
    if isinstance(readback, dict):
        candidates.append(readback)
    if isinstance(res.get("status"), dict):
        candidates.append(res["status"])
    candidates.append(res)
    for obj in candidates:
        for key in ("observed_at", "sampled_at", "updated_at"):
            if key in obj and obj[key] is not None:
                ts = _parse_ts_epoch(obj[key])
                if ts is not None and ts < started_at - 2.0:
                    return True
                if ts is not None:
                    return False
    return False


def sanitize_public_value(value: Any, *, key_name: str = "") -> Any:
    """Recursively strip forbidden/secret fields and mask secret-like tokens."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if key_str.lower() in STRICT_FORBIDDEN_KEYS:
                continue
            out[key_str] = sanitize_public_value(item, key_name=key_str)
        return out
    if isinstance(value, list):
        return [sanitize_public_value(item, key_name=key_name) for item in value[:32]]
    if isinstance(value, str):
        cleaned = SECRET_PATTERN_RE.sub("[REDACTED]", value)
        if len(cleaned) > 240:
            cleaned = cleaned[:237] + "..."
        return cleaned
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return str(value)[:120]


def _normalize_host(raw: Any, *, allow_both: bool = False, default: str = "book") -> str:
    host = str(raw if raw is not None else default).strip().lower()
    allowed = ("book", "mini", "both") if allow_both else ("book", "mini")
    if host not in allowed:
        raise ValueError("invalid_host")
    return host


def _safe_id(raw: Any, *, default: str = "default") -> str:
    val = str(raw or "").strip()
    if not val:
        return default
    if not SAFE_TOKEN_RE.fullmatch(val):
        raise ValueError("invalid_input")
    return val


def _stable_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _compute_intent_hash(action_path: str, resource_key: str, business_body: dict[str, Any]) -> str:
    """Hash normalized business parameters without persisting raw secrets."""
    canonical = _stable_json(
        {
            "action": action_path,
            "resource": resource_key,
            "params": business_body,
        }
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def _parse_expected_revision(raw: Any) -> int | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        raise ValueError("invalid_expected_revision")
    if isinstance(raw, int):
        if raw < 0:
            raise ValueError("invalid_expected_revision")
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("rev-"):
            text = text[4:]
        if text.isdecimal():
            return int(text)
    raise ValueError("invalid_expected_revision")


def _parse_op_id(raw: Any) -> str:
    if raw is None or str(raw).strip() == "":
        return f"op-{uuid.uuid4().hex[:12]}"
    op_id = str(raw).strip()
    if not OP_ID_RE.fullmatch(op_id):
        raise ValueError("invalid_op_id")
    return op_id


def _is_rejection_result(res: dict[str, Any]) -> bool:
    status = str(res.get("status") or "").strip().lower()
    reason = str(res.get("reason") or res.get("code") or "").strip().lower()
    http_status = res.get("http_status")
    if status == "rejected" or reason in REJECTION_REASONS:
        return True
    if isinstance(http_status, int) and http_status in (400, 401, 403, 409, 422):
        return True
    err_low = str(res.get("error") or res.get("message") or "").lower()
    return any(
        kw in err_low
        for kw in (
            "permission denied",
            "unauthorized",
            "forbidden",
            "user cancelled",
            "user canceled",
            "已取消",
            "权限不足",
            "未授权",
            "凭据已锁定",
            "keychain",
            "被探针拒绝",
        )
    )


def _is_unknown_result(res: dict[str, Any]) -> bool:
    status = str(res.get("status") or "").strip().lower()
    reason = str(res.get("reason") or res.get("code") or "").strip().lower()
    if status == "unknown" or reason in UNKNOWN_REASONS:
        return True
    if res.get("unconfirmed") is True:
        return True
    err_low = str(res.get("error") or res.get("message") or "").lower()
    return any(kw in err_low for kw in ("结果未知", "回执未知", "timed out", "timeout", "unconfirmed"))


@dataclass(frozen=True)
class ActionSpec:
    action_path: str
    domain: str
    label: str
    resolve_target: Callable[[dict[str, Any]], tuple[str, str, tuple[str, ...]]]
    extract_desired: Callable[[dict[str, Any]], dict[str, Any]]
    extract_task_id: Callable[[dict[str, Any]], str | None]
    verify_result: Callable[[dict[str, Any], dict[str, Any], dict[str, Any] | None], dict[str, Any]]
    match_observed_state: Callable[[dict[str, Any], dict[str, Any]], bool]


def _classify_single_host_result(
    host: str,
    res: Any,
    *,
    fallback_ok_msg: str = "已确认",
) -> dict[str, Any]:
    if not isinstance(res, dict):
        return {
            "host": host,
            "status": "unknown",
            "confirmed": False,
            "code": "empty_response",
            "message": "未收到设备回执",
        }
    if _is_unknown_result(res):
        return {
            "host": host,
            "status": "unknown",
            "confirmed": False,
            "code": str(res.get("reason") or "unconfirmed_write"),
            "message": str(res.get("message") or res.get("error") or "结果未知，待核验")[:120],
        }
    if _is_rejection_result(res):
        return {
            "host": host,
            "status": "rejected",
            "confirmed": False,
            "code": str(res.get("reason") or "rejected"),
            "message": str(res.get("message") or res.get("error") or "设备拒绝了操作")[:120],
        }
    if res.get("ok") is True:
        return {
            "host": host,
            "status": "confirmed",
            "confirmed": True,
            "code": "ok",
            "message": str(res.get("message") or fallback_ok_msg)[:120],
        }
    return {
        "host": host,
        "status": "failed",
        "confirmed": False,
        "code": str(res.get("reason") or "failed"),
        "message": str(res.get("error") or res.get("message") or "设备执行失败")[:120],
    }


def _sleepless_state_matches(desired: dict[str, Any], state: dict[str, Any]) -> bool:
    if not isinstance(state, dict) or not state or state.get("ok") is False:
        return False
    op_kind = desired.get("op")
    if op_kind == "enable" and state.get("active") is not True:
        return False
    raw_prefs = state.get("prefs")
    prefs: dict[str, Any] = raw_prefs if isinstance(raw_prefs, dict) else {}
    raw_power = state.get("power")
    power: dict[str, Any] = raw_power if isinstance(raw_power, dict) else {}
    if op_kind == "disable":
        if state.get("active") is not False:
            return False
        if desired.get("force_lid") is True and power.get("sleep_disabled") is not False:
            return False
    if isinstance(desired.get("prevent_lid_sleep"), bool):
        expected_lid = desired["prevent_lid_sleep"]
        if power.get("sleep_disabled") is not expected_lid:
            return False
        if "prevent_lid_sleep" in prefs and prefs.get("prevent_lid_sleep") is not expected_lid:
            return False
    for key in ("keep_display", "auto_off_low_power"):
        if isinstance(desired.get(key), bool) and prefs.get(key) is not desired[key]:
            return False
    if desired.get("battery_floor_pct") is not None and prefs.get("battery_floor_pct") != desired["battery_floor_pct"]:
        return False
    return True


def _verify_sleepless(desired: dict[str, Any], res: dict[str, Any], readback: dict[str, Any] | None) -> dict[str, Any]:
    if _is_unknown_result(res):
        return {
            "status": "unknown",
            "code": str(res.get("reason") or "unconfirmed_write"),
            "message": str(res.get("message") or res.get("error") or "防休眠回执未知，待核验"),
            "verification_basis": "unconfirmed_write",
        }
    if _is_rejection_result(res):
        return {
            "status": "rejected",
            "code": str(res.get("reason") or "rejected"),
            "message": str(res.get("error") or res.get("message") or "防休眠操作被拒绝或取消"),
            "verification_basis": "explicit_rejection",
        }
    if res.get("ok") is not True:
        return {
            "status": "failed",
            "code": str(res.get("reason") or "sleepless_failed"),
            "message": str(res.get("error") or res.get("message") or "防休眠操作失败"),
            "verification_basis": "explicit_failure",
        }
    observed = (
        readback
        if isinstance(readback, dict)
        else (
            res.get("status")
            if isinstance(res.get("status"), dict)
            else (res if isinstance(res.get("prefs"), dict) or "active" in res else None)
        )
    )
    if isinstance(observed, dict) and _sleepless_state_matches(desired, observed):
        return {
            "status": "confirmed",
            "code": "ok",
            "message": "防休眠状态已通过系统回读确认",
            "verification_basis": "causal_receipt_and_fresh_readback",
        }
    return {
        "status": "unknown",
        "code": "unconfirmed_readback",
        "message": str(res.get("warning") or "防休眠指令已提交，但系统尚未回读确认目标状态，请待核验"),
        "verification_basis": "unconfirmed_readback",
    }


def _verify_fan(desired: dict[str, Any], res: dict[str, Any], readback: dict[str, Any] | None) -> dict[str, Any]:
    host = str(desired.get("host") or "book")
    if host == "both":
        if _is_unknown_result(res) and not isinstance(res.get("book"), dict) and not isinstance(res.get("mini"), dict):
            return {
                "status": "unknown",
                "code": str(res.get("reason") or "unconfirmed_write"),
                "message": str(res.get("message") or "双机风扇控制回执未知，待核验"),
                "verification_basis": "unconfirmed_write",
            }
        if _is_rejection_result(res) and not isinstance(res.get("book"), dict) and not isinstance(res.get("mini"), dict):
            return {
                "status": "rejected",
                "code": str(res.get("reason") or "rejected"),
                "message": str(res.get("message") or res.get("error") or "双机风扇控制被拒绝"),
                "verification_basis": "explicit_rejection",
            }
        if isinstance(res.get("book"), dict) or isinstance(res.get("mini"), dict):
            book_dev = _classify_single_host_result("book", res.get("book"), fallback_ok_msg="Book 风扇已确认")
            mini_dev = _classify_single_host_result("mini", res.get("mini"), fallback_ok_msg="Mini 风扇已确认")
            devices = {"book": book_dev, "mini": mini_dev}
            statuses = {book_dev["status"], mini_dev["status"]}
            if statuses == {"confirmed"}:
                return {
                    "status": "confirmed",
                    "code": "ok",
                    "message": "双机风扇控制已确认",
                    "verification_basis": "causal_receipt_and_fresh_readback",
                    "devices": devices,
                }
            if "confirmed" in statuses:
                return {
                    "status": "partial",
                    "code": "partial_success",
                    "message": f"双机部分成功：Book {book_dev['status']}，Mini {mini_dev['status']}",
                    "verification_basis": "dual_host_partial_receipt",
                    "devices": devices,
                }
            if "unknown" in statuses:
                return {
                    "status": "unknown",
                    "code": "unconfirmed_write",
                    "message": f"双机风扇结果未知：Book {book_dev['status']}，Mini {mini_dev['status']}",
                    "verification_basis": "unconfirmed_write",
                    "devices": devices,
                }
            if statuses == {"rejected"}:
                return {
                    "status": "rejected",
                    "code": "rejected",
                    "message": "双机风扇控制均被拒绝",
                    "verification_basis": "explicit_rejection",
                    "devices": devices,
                }
            return {
                "status": "failed",
                "code": "fan_control_failed",
                "message": "双机风扇控制失败",
                "verification_basis": "explicit_failure",
                "devices": devices,
            }
    single = _classify_single_host_result(host, res, fallback_ok_msg="风扇策略已确认")
    if single["status"] == "confirmed":
        if isinstance(readback, dict) and readback.get("ok") is False:
            return {
                "status": "unknown",
                "code": "unconfirmed_readback",
                "message": "风扇指令已提交，回读暂未确认，待核验",
                "verification_basis": "unconfirmed_readback",
                "devices": {host: {**single, "status": "unknown", "confirmed": False}},
            }
        return {
            "status": "confirmed",
            "code": "ok",
            "message": single["message"],
            "verification_basis": "causal_receipt_and_fresh_readback",
            "devices": {host: single},
        }
    basis = {
        "unknown": "unconfirmed_write",
        "rejected": "explicit_rejection",
    }.get(single["status"], "explicit_failure")
    return {
        "status": single["status"],
        "code": single["code"],
        "message": single["message"],
        "verification_basis": basis,
        "devices": {host: single},
    }


def _verify_night_quiet(desired: dict[str, Any], res: dict[str, Any], readback: dict[str, Any] | None) -> dict[str, Any]:
    if _is_unknown_result(res):
        return {
            "status": "unknown",
            "code": str(res.get("reason") or "unconfirmed_write"),
            "message": str(res.get("message") or "夜间静音切换结果未知，待核验"),
            "verification_basis": "unconfirmed_write",
        }
    if _is_rejection_result(res):
        return {
            "status": "rejected",
            "code": str(res.get("reason") or "rejected"),
            "message": str(res.get("error") or res.get("message") or "夜间静音操作被拒绝"),
            "verification_basis": "explicit_rejection",
        }
    if isinstance(res.get("book"), dict) and isinstance(res.get("mini"), dict):
        book_dev = _classify_single_host_result("book", res.get("book"), fallback_ok_msg="Book 夜间静音已确认")
        mini_dev = _classify_single_host_result("mini", res.get("mini"), fallback_ok_msg="Mini 夜间静音已确认")
        devices = {"book": book_dev, "mini": mini_dev}
        statuses = {book_dev["status"], mini_dev["status"]}
        if statuses == {"confirmed"} and res.get("ok") is True:
            return {
                "status": "confirmed",
                "code": "ok",
                "message": "双机夜间静音策略已确认",
                "verification_basis": "causal_receipt_and_fresh_readback",
                "devices": devices,
            }
        if "confirmed" in statuses:
            return {
                "status": "partial",
                "code": "partial_success",
                "message": f"夜间静音部分成功：Book {book_dev['status']}，Mini {mini_dev['status']}",
                "verification_basis": "dual_host_partial_receipt",
                "devices": devices,
            }
        if "unknown" in statuses:
            return {
                "status": "unknown",
                "code": "unconfirmed_write",
                "message": "夜间静音双机回执未知，待核验",
                "verification_basis": "unconfirmed_write",
                "devices": devices,
            }
        return {
            "status": "failed",
            "code": str(res.get("reason") or "night_quiet_failed"),
            "message": str(res.get("error") or "夜间静音设置失败"),
            "verification_basis": "explicit_failure",
            "devices": devices,
        }
    if res.get("ok") is not True:
        return {
            "status": "failed",
            "code": str(res.get("reason") or "night_quiet_failed"),
            "message": str(res.get("error") or res.get("message") or "夜间静音设置失败"),
            "verification_basis": "explicit_failure",
        }
    obs = readback if isinstance(readback, dict) else res
    if isinstance(desired.get("enabled"), bool) and "enabled" in obs and obs.get("enabled") is not desired["enabled"]:
        return {
            "status": "unknown",
            "code": "unconfirmed_readback",
            "message": "夜间静音回读状态与目标不一致，待核验",
            "verification_basis": "unconfirmed_readback",
        }
    return {
        "status": "confirmed",
        "code": "ok",
        "message": "夜间静音策略已确认",
        "verification_basis": "causal_receipt_and_fresh_readback",
    }


def _verify_wifi(desired: dict[str, Any], res: dict[str, Any], readback: dict[str, Any] | None) -> dict[str, Any]:
    if _is_unknown_result(res):
        return {
            "status": "unknown",
            "code": str(res.get("reason") or "unconfirmed_write"),
            "message": str(res.get("message") or "网络控制回执未知，待核验"),
            "verification_basis": "unconfirmed_write",
        }
    if _is_rejection_result(res):
        return {
            "status": "rejected",
            "code": str(res.get("reason") or "rejected"),
            "message": str(res.get("error") or res.get("message") or "网络操作被拒绝"),
            "verification_basis": "explicit_rejection",
        }
    if res.get("ok") is not True:
        return {
            "status": "failed",
            "code": str(res.get("reason") or "network_failed"),
            "message": str(res.get("error") or res.get("message") or "网络操作失败"),
            "verification_basis": "explicit_failure",
        }
    if res.get("verified") is False:
        return {
            "status": "unknown",
            "code": "unconfirmed_readback",
            "message": str(res.get("message") or "网络指令已发送，尚未回读确认，待核验"),
            "verification_basis": "unconfirmed_readback",
        }
    obs = readback if isinstance(readback, dict) else res
    if desired.get("ssid") and isinstance(obs, dict) and obs.get("ssid") and obs.get("ssid") != desired["ssid"]:
        return {
            "status": "unknown",
            "code": "unconfirmed_readback",
            "message": "当前连接的 Wi-Fi 尚未切换为目标网络，待核验",
            "verification_basis": "unconfirmed_readback",
        }
    if isinstance(desired.get("on"), bool) and isinstance(obs, dict):
        obs_on = obs.get("power_on") if "power_on" in obs else obs.get("on")
        if isinstance(obs_on, bool) and obs_on is not desired["on"]:
            return {
                "status": "unknown",
                "code": "unconfirmed_readback",
                "message": "Wi-Fi 电源状态回读未达预期，待核验",
                "verification_basis": "unconfirmed_readback",
            }
    return {
        "status": "confirmed",
        "code": "ok",
        "message": "网络控制已确认",
        "verification_basis": "causal_receipt_and_fresh_readback",
    }


def _verify_standard(label: str) -> Callable[[dict[str, Any], dict[str, Any], dict[str, Any] | None], dict[str, Any]]:
    def _verify(desired: dict[str, Any], res: dict[str, Any], readback: dict[str, Any] | None) -> dict[str, Any]:
        if _is_unknown_result(res):
            return {
                "status": "unknown",
                "code": str(res.get("reason") or "unconfirmed_write"),
                "message": str(res.get("message") or f"{label}结果未知，待核验"),
                "verification_basis": "unconfirmed_write",
            }
        if _is_rejection_result(res):
            return {
                "status": "rejected",
                "code": str(res.get("reason") or "rejected"),
                "message": str(res.get("error") or res.get("message") or f"{label}被拒绝"),
                "verification_basis": "explicit_rejection",
            }
        if res.get("ok") is not True:
            return {
                "status": "failed",
                "code": str(res.get("reason") or "action_failed"),
                "message": str(res.get("error") or res.get("message") or f"{label}失败"),
                "verification_basis": "explicit_failure",
            }
        if res.get("verified") is False:
            return {
                "status": "unknown",
                "code": "unconfirmed_readback",
                "message": f"{label}已提交，待系统回读确认",
                "verification_basis": "unconfirmed_readback",
            }
        if isinstance(readback, dict) and readback.get("ok") is False:
            return {
                "status": "unknown",
                "code": "unconfirmed_readback",
                "message": f"{label}已提交，回读失败待核验",
                "verification_basis": "unconfirmed_readback",
            }
        return {
            "status": "confirmed",
            "code": "ok",
            "message": f"{label}已确认",
            "verification_basis": "causal_receipt_and_fresh_readback",
        }

    return _verify


def _generic_observed_match(desired: dict[str, Any], observed: dict[str, Any]) -> bool:
    if not isinstance(observed, dict) or not observed or observed.get("ok") is False:
        return False
    checked = 0
    for key, val in desired.items():
        if key in ("host", "op") or val is None:
            continue
        if key in observed:
            checked += 1
            if observed[key] != val:
                return False
    return checked > 0


def _resolve_fan_target(body: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    host = _normalize_host(body.get("host"), allow_both=True, default="book")
    locks = ("book:fan", "mini:fan") if host == "both" else (f"{host}:fan",)
    return host, f"{host}:fan", locks


def _resolve_wifi_target(body: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    host = _normalize_host(body.get("host"), allow_both=False, default="book")
    return host, f"{host}:wifi", (f"{host}:wifi",)


def _resolve_automation_target(body: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
    host = _normalize_host(body.get("host"), allow_both=False, default="mini")
    kind = _safe_id(body.get("kind"), default="task")
    raw_id = _safe_id(body.get("raw_id"), default="unknown")
    resource_key = f"{host}:automation:{kind}:{raw_id}"
    return host, resource_key, (resource_key,)


def _resolve_named_target(
    target: str,
    prefix: str,
    field_name: str,
    default_val: str = "unknown",
) -> Callable[[dict[str, Any]], tuple[str, str, tuple[str, ...]]]:
    def _resolver(body: dict[str, Any]) -> tuple[str, str, tuple[str, ...]]:
        item_id = _safe_id(body.get(field_name), default=default_val)
        resource_key = f"{prefix}:{item_id}"
        return target, resource_key, (resource_key,)

    return _resolver


def _build_whitelist() -> dict[str, ActionSpec]:
    specs = [
        ActionSpec(
            action_path="/api/sleepless/enable",
            domain="sleepless",
            label="开启防休眠",
            resolve_target=lambda _body: ("book", "book:sleepless", ("book:sleepless",)),
            extract_desired=lambda body: {
                "op": "enable",
                **(
                    {"duration_minutes": int(body["duration_minutes"])}
                    if isinstance(body.get("duration_minutes"), (int, float))
                    and not isinstance(body.get("duration_minutes"), bool)
                    and int(body["duration_minutes"]) > 0
                    else {}
                ),
                **({"keep_display": body["keep_display"]} if isinstance(body.get("keep_display"), bool) else {}),
                **(
                    {"prevent_lid_sleep": body["prevent_lid_sleep"]}
                    if isinstance(body.get("prevent_lid_sleep"), bool)
                    else {}
                ),
            },
            extract_task_id=lambda _body: None,
            verify_result=_verify_sleepless,
            match_observed_state=_sleepless_state_matches,
        ),
        ActionSpec(
            action_path="/api/sleepless/disable",
            domain="sleepless",
            label="关闭防休眠",
            resolve_target=lambda _body: ("book", "book:sleepless", ("book:sleepless",)),
            extract_desired=lambda body: {
                "op": "disable",
                **({"force_lid": body["force_lid"]} if isinstance(body.get("force_lid"), bool) else {}),
            },
            extract_task_id=lambda _body: None,
            verify_result=_verify_sleepless,
            match_observed_state=_sleepless_state_matches,
        ),
        ActionSpec(
            action_path="/api/sleepless/prefs",
            domain="sleepless",
            label="更新防休眠选项",
            resolve_target=lambda _body: ("book", "book:sleepless", ("book:sleepless",)),
            extract_desired=lambda body: {
                "op": "prefs",
                **{
                    key: body[key]
                    for key in ("keep_display", "prevent_lid_sleep", "auto_off_low_power")
                    if isinstance(body.get(key), bool)
                },
                **(
                    {"battery_floor_pct": int(body["battery_floor_pct"])}
                    if isinstance(body.get("battery_floor_pct"), (int, float))
                    and not isinstance(body.get("battery_floor_pct"), bool)
                    else {}
                ),
            },
            extract_task_id=lambda _body: None,
            verify_result=_verify_sleepless,
            match_observed_state=_sleepless_state_matches,
        ),
        ActionSpec(
            action_path="/api/actions/fan-control",
            domain="fan",
            label="风扇控制",
            resolve_target=_resolve_fan_target,
            extract_desired=lambda body: {
                "host": _normalize_host(body.get("host"), allow_both=True, default="book"),
                "action": str(body.get("action") or "").strip().lower(),
                **(
                    {"rpm": int(body["rpm"])}
                    if isinstance(body.get("rpm"), (int, float)) and not isinstance(body.get("rpm"), bool)
                    else {}
                ),
            },
            extract_task_id=lambda _body: None,
            verify_result=_verify_fan,
            match_observed_state=_generic_observed_match,
        ),
        ActionSpec(
            action_path="/api/night-quiet/apply",
            domain="night_quiet",
            label="夜间静音策略",
            resolve_target=lambda _body: ("both", "both:night-quiet", ("book:fan", "both:night-quiet", "mini:fan")),
            extract_desired=lambda body: {
                **({"enabled": body["enabled"]} if isinstance(body.get("enabled"), bool) else {}),
                **({"control_book": body["control_book"]} if isinstance(body.get("control_book"), bool) else {}),
                **({"control_mini": body["control_mini"]} if isinstance(body.get("control_mini"), bool) else {}),
            },
            extract_task_id=lambda _body: None,
            verify_result=_verify_night_quiet,
            match_observed_state=_generic_observed_match,
        ),
        ActionSpec(
            action_path="/api/network/switch-wifi",
            domain="network",
            label="切换 Wi-Fi",
            resolve_target=_resolve_wifi_target,
            extract_desired=lambda body: {
                "host": _normalize_host(body.get("host"), allow_both=False, default="book"),
                "ssid": str(body.get("ssid") or "").strip()[:64],
            },
            extract_task_id=lambda _body: None,
            verify_result=_verify_wifi,
            match_observed_state=_generic_observed_match,
        ),
        ActionSpec(
            action_path="/api/network/wifi-power",
            domain="network",
            label="Wi-Fi 电源开关",
            resolve_target=_resolve_wifi_target,
            extract_desired=lambda body: {
                "host": _normalize_host(body.get("host"), allow_both=False, default="book"),
                "on": bool(body.get("on", True)),
            },
            extract_task_id=lambda _body: None,
            verify_result=_verify_wifi,
            match_observed_state=_generic_observed_match,
        ),
        ActionSpec(
            action_path="/api/actions/evolution-policy",
            domain="tasks",
            label="更新审批敏感度策略",
            resolve_target=lambda _body: ("fleet", "fleet:evolution-policy", ("fleet:evolution-policy",)),
            extract_desired=lambda body: {
                **({"sensitivity": str(body["sensitivity"]).strip()[:32]} if body.get("sensitivity") else {}),
                **(
                    {"auto_archive_low_risk": body["auto_archive_low_risk"]}
                    if isinstance(body.get("auto_archive_low_risk"), bool)
                    else {}
                ),
            },
            extract_task_id=lambda _body: None,
            verify_result=_verify_standard("审批敏感度策略"),
            match_observed_state=_generic_observed_match,
        ),
        ActionSpec(
            action_path="/api/actions/automation-run",
            domain="tasks",
            label="触发自动化任务",
            resolve_target=_resolve_automation_target,
            extract_desired=lambda body: {
                "host": _normalize_host(body.get("host"), allow_both=False, default="mini"),
                "kind": str(body.get("kind") or "").strip()[:32],
                "raw_id": str(body.get("raw_id") or "").strip()[:64],
            },
            extract_task_id=lambda body: str(body.get("raw_id") or "").strip() or None,
            verify_result=_verify_standard("自动化任务"),
            match_observed_state=_generic_observed_match,
        ),
        ActionSpec(
            action_path="/api/dispatch/approval",
            domain="tasks",
            label="处理高危审批",
            resolve_target=_resolve_named_target("fleet", "fleet:approval", "approval_id"),
            extract_desired=lambda body: {
                "approval_id": str(body.get("approval_id") or "").strip()[:64],
                "decision": str(body.get("decision") or "").strip().lower()[:16],
            },
            extract_task_id=lambda body: str(body.get("approval_id") or "").strip() or None,
            verify_result=_verify_standard("高危审批处理"),
            match_observed_state=_generic_observed_match,
        ),
        ActionSpec(
            action_path="/api/dispatch/policy",
            domain="tasks",
            label="更新高危调度策略",
            resolve_target=lambda _body: ("fleet", "fleet:dispatch-policy", ("fleet:dispatch-policy",)),
            extract_desired=lambda body: {"high_risk_policy": str(body.get("high_risk_policy") or "approve").strip()[:32]},
            extract_task_id=lambda _body: None,
            verify_result=_verify_standard("高危调度策略"),
            match_observed_state=_generic_observed_match,
        ),
        ActionSpec(
            action_path="/api/actions/rsi-promote",
            domain="tasks",
            label="批准 RSI 提案",
            resolve_target=_resolve_named_target("fleet", "fleet:rsi", "proposal_id"),
            extract_desired=lambda body: {
                "proposal_id": str(body.get("proposal_id") or "").strip()[:64],
                "decision": "promote",
            },
            extract_task_id=lambda body: str(body.get("proposal_id") or "").strip() or None,
            verify_result=_verify_standard("RSI 提案批准"),
            match_observed_state=_generic_observed_match,
        ),
        ActionSpec(
            action_path="/api/actions/rsi-reject",
            domain="tasks",
            label="拒绝 RSI 提案",
            resolve_target=_resolve_named_target("fleet", "fleet:rsi", "proposal_id"),
            extract_desired=lambda body: {
                "proposal_id": str(body.get("proposal_id") or "").strip()[:64],
                "decision": "reject",
            },
            extract_task_id=lambda body: str(body.get("proposal_id") or "").strip() or None,
            verify_result=_verify_standard("RSI 提案拒绝"),
            match_observed_state=_generic_observed_match,
        ),
        ActionSpec(
            action_path="/api/actions/need-approve",
            domain="tasks",
            label="批准需求建议",
            resolve_target=_resolve_named_target("fleet", "fleet:need", "need_id"),
            extract_desired=lambda body: {
                "need_id": str(body.get("need_id") or "").strip()[:64],
                "decision": "approve",
            },
            extract_task_id=lambda body: str(body.get("need_id") or "").strip() or None,
            verify_result=_verify_standard("需求建议批准"),
            match_observed_state=_generic_observed_match,
        ),
        ActionSpec(
            action_path="/api/actions/need-reject",
            domain="tasks",
            label="拒绝需求建议",
            resolve_target=_resolve_named_target("fleet", "fleet:need", "need_id"),
            extract_desired=lambda body: {
                "need_id": str(body.get("need_id") or "").strip()[:64],
                "decision": "reject",
            },
            extract_task_id=lambda body: str(body.get("need_id") or "").strip() or None,
            verify_result=_verify_standard("需求建议拒绝"),
            match_observed_state=_generic_observed_match,
        ),
        ActionSpec(
            action_path="/api/magpie/switch-provider",
            domain="gateway",
            label="切换模型供应商",
            resolve_target=_resolve_named_target("gateway", "gateway:provider", "app_type", default_val="codex"),
            extract_desired=lambda body: {
                "app_type": str(body.get("app_type") or "codex").strip()[:32],
                "provider_id": str(body.get("provider_id") or "").strip()[:64],
            },
            extract_task_id=lambda _body: None,
            verify_result=_verify_standard("模型供应商切换"),
            match_observed_state=_generic_observed_match,
        ),
        ActionSpec(
            action_path="/api/magpie/set-mode",
            domain="gateway",
            label="切换网关模式",
            resolve_target=_resolve_named_target("gateway", "gateway:mode", "app_type", default_val="codex"),
            extract_desired=lambda body: {
                "app_type": str(body.get("app_type") or "codex").strip()[:32],
                "effective_mode": str(body.get("effective_mode") or "").strip()[:32],
                **(
                    {"stack_members": [str(item)[:64] for item in body["stack_members"][:16]]}
                    if isinstance(body.get("stack_members"), list)
                    else {}
                ),
            },
            extract_task_id=lambda _body: None,
            verify_result=_verify_standard("网关模式切换"),
            match_observed_state=_generic_observed_match,
        ),
        ActionSpec(
            action_path="/api/magpie/profile/apply",
            domain="gateway",
            label="应用网关预设方案",
            resolve_target=lambda _body: ("gateway", "gateway:profile", ("gateway:profile",)),
            extract_desired=lambda body: {"id": str(body.get("id") or "").strip()[:64]},
            extract_task_id=lambda _body: None,
            verify_result=_verify_standard("网关方案应用"),
            match_observed_state=_generic_observed_match,
        ),
        ActionSpec(
            action_path="/api/dispatch/toggle-provider",
            domain="gateway",
            label="切换外部接口启用状态",
            resolve_target=_resolve_named_target("gateway", "gateway:dispatch-provider", "provider_id"),
            extract_desired=lambda body: {
                "provider_id": str(body.get("provider_id") or "").strip()[:64],
                **({"enabled": body["enabled"]} if isinstance(body.get("enabled"), bool) else {}),
            },
            extract_task_id=lambda _body: None,
            verify_result=_verify_standard("外部接口开关"),
            match_observed_state=_generic_observed_match,
        ),
        ActionSpec(
            action_path="/api/dispatch/toggle-tool",
            domain="gateway",
            label="切换单工具急停状态",
            resolve_target=_resolve_named_target("gateway", "gateway:dispatch-tool", "tool_name"),
            extract_desired=lambda body: {
                "tool_name": str(body.get("tool_name") or "").strip()[:64],
                **({"disabled": body["disabled"]} if isinstance(body.get("disabled"), bool) else {}),
            },
            extract_task_id=lambda _body: None,
            verify_result=_verify_standard("工具急停切换"),
            match_observed_state=_generic_observed_match,
        ),
    ]
    return {spec.action_path: spec for spec in specs}


WHITELISTED_ACTIONS: dict[str, ActionSpec] = _build_whitelist()


@dataclass
class _InFlightEntry:
    op_id: str
    action_path: str
    target: str
    resource_key: str
    intent_hash: str
    base_revision: int
    done: threading.Event = field(default_factory=threading.Event)
    final_receipt: dict[str, Any] | None = None
    final_payload: dict[str, Any] | None = None
    http_status: int = 200


class OperationCoordinator:
    """Serialize, deduplicate, write-ahead persist, verify, and recover whitelisted operations."""

    def __init__(
        self,
        db_path: pathlib.Path | str | None = None,
        *,
        on_receipt: Callable[[dict[str, Any]], None] | None = None,
        wall_clock: Callable[[], float] | None = None,
    ) -> None:
        self._db_path: pathlib.Path | None = pathlib.Path(db_path) if db_path is not None else None
        self._on_receipt = on_receipt
        self._wall = wall_clock or time.time
        self._meta_lock = threading.Lock()
        self._resource_locks: dict[str, threading.Lock] = {}
        self._in_flight_by_op: dict[str, _InFlightEntry] = {}
        self._in_flight_by_resource: dict[str, _InFlightEntry] = {}
        self._schema_ready = False
        self._configured = db_path is not None
        self._observers: dict[str, Callable[[dict[str, Any]], dict[str, Any] | None]] = {}
        if self._db_path is not None:
            self._ensure_schema()
            self.recover_unfinished()

    @property
    def is_configured(self) -> bool:
        return self._configured

    def configure(
        self,
        db_path: pathlib.Path | str | None = None,
        *,
        on_receipt: Callable[[dict[str, Any]], None] | None = None,
    ) -> list[dict[str, Any]]:
        with self._meta_lock:
            if db_path is not None:
                self._db_path = pathlib.Path(db_path)
                self._schema_ready = False
            elif self._db_path is None:
                self._db_path = DEFAULT_DB_PATH
            if on_receipt is not None:
                self._on_receipt = on_receipt
            self._configured = True
        self._ensure_schema()
        return self.recover_unfinished()

    def register_observer(
        self,
        domain: str,
        observer: Callable[[dict[str, Any]], dict[str, Any] | None],
    ) -> None:
        self._observers[domain] = observer

    def set_receipt_callback(self, callback: Callable[[dict[str, Any]], None] | None) -> None:
        self._on_receipt = callback

    def is_whitelisted(self, action_path: str) -> bool:
        return action_path in WHITELISTED_ACTIONS

    def _connect(self) -> sqlite3.Connection:
        if not self._configured or self._db_path is None:
            raise RuntimeError("operation_store_unconfigured")
        path = self._db_path
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _ensure_schema(self) -> None:
        if self._schema_ready:
            return
        with self._meta_lock:
            if self._schema_ready:
                return
            with closing(self._connect()) as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS v2_operations (
                        op_id TEXT PRIMARY KEY,
                        action TEXT NOT NULL,
                        domain TEXT NOT NULL,
                        target TEXT NOT NULL,
                        resource_key TEXT NOT NULL,
                        intent_hash TEXT NOT NULL,
                        desired_json TEXT NOT NULL,
                        expected_revision INTEGER,
                        resource_revision INTEGER NOT NULL,
                        status TEXT NOT NULL,
                        verification_basis TEXT NOT NULL,
                        code TEXT NOT NULL,
                        message TEXT NOT NULL,
                        devices_json TEXT,
                        coalesced_into TEXT,
                        task_id TEXT,
                        source TEXT NOT NULL,
                        recovered_after_restart INTEGER NOT NULL DEFAULT 0,
                        send_attempted INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        observed_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS v2_resource_revisions (
                        resource_key TEXT PRIMARY KEY,
                        revision INTEGER NOT NULL DEFAULT 0,
                        last_op_id TEXT,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_v2_ops_updated ON v2_operations(updated_at DESC)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_v2_ops_resource ON v2_operations(resource_key, updated_at DESC)"
                )
            self._schema_ready = True

    def _get_lock_set(self, lock_keys: tuple[str, ...]) -> list[threading.Lock]:
        with self._meta_lock:
            return [self._resource_locks.setdefault(key, threading.Lock()) for key in sorted(set(lock_keys))]

    def _row_to_receipt(self, row: sqlite3.Row) -> dict[str, Any]:
        devices = None
        if row["devices_json"]:
            try:
                devices = json.loads(row["devices_json"])
            except Exception:
                devices = None
        desired = {}
        if row["desired_json"]:
            try:
                desired = json.loads(row["desired_json"])
            except Exception:
                desired = {}
        spec = WHITELISTED_ACTIONS.get(row["action"])
        receipt: dict[str, Any] = {
            "op_id": row["op_id"],
            "action": row["action"],
            "domain": row["domain"],
            "label": spec.label if spec else row["action"],
            "target": row["target"],
            "resource_key": row["resource_key"],
            "expected_revision": row["expected_revision"],
            "resource_revision": int(row["resource_revision"]),
            "status": row["status"],
            "verification_basis": row["verification_basis"],
            "code": row["code"],
            "message": row["message"],
            "desired": sanitize_public_value(desired),
            "recovered_after_restart": bool(row["recovered_after_restart"]),
            "send_attempted": bool(row["send_attempted"]),
            "source": row["source"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "observed_at": row["observed_at"],
        }
        if row["coalesced_into"]:
            receipt["coalesced_into"] = row["coalesced_into"]
            receipt["coalesced"] = True
        if row["task_id"]:
            receipt["task_id"] = row["task_id"]
        if isinstance(devices, dict) and devices:
            receipt["devices"] = sanitize_public_value(devices)
        return sanitize_public_value(receipt)

    def _emit_receipt(self, receipt: dict[str, Any]) -> None:
        cb = self._on_receipt
        if cb is None:
            return
        try:
            cb(sanitize_public_value(receipt))
        except Exception:
            pass

    def _read_revision(self, conn: sqlite3.Connection, resource_key: str) -> int:
        row = conn.execute(
            "SELECT revision FROM v2_resource_revisions WHERE resource_key = ?",
            (resource_key,),
        ).fetchone()
        return int(row["revision"]) if row else 0

    def _bump_revision(self, conn: sqlite3.Connection, resource_key: str, op_id: str, now_iso: str) -> int:
        cur = self._read_revision(conn, resource_key)
        nxt = cur + 1
        conn.execute(
            """
            INSERT INTO v2_resource_revisions(resource_key, revision, last_op_id, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(resource_key) DO UPDATE SET
                revision = excluded.revision,
                last_op_id = excluded.last_op_id,
                updated_at = excluded.updated_at
            """,
            (resource_key, nxt, op_id, now_iso),
        )
        return nxt

    def get_resource_revision(self, resource_key: str) -> int:
        if not self._configured or self._db_path is None:
            return 0
        try:
            self._ensure_schema()
            with closing(self._connect()) as conn:
                return self._read_revision(conn, resource_key)
        except Exception:
            return 0

    def get_all_revisions(self) -> dict[str, int]:
        if not self._configured or self._db_path is None:
            return {}
        try:
            self._ensure_schema()
            with closing(self._connect()) as conn:
                rows = conn.execute("SELECT resource_key, revision FROM v2_resource_revisions").fetchall()
            return {str(row["resource_key"]): int(row["revision"]) for row in rows}
        except Exception:
            return {}

    def list_recent_operations(self, limit: int = 20) -> list[dict[str, Any]]:
        if not self._configured or self._db_path is None:
            return []
        try:
            self._ensure_schema()
            with closing(self._connect()) as conn:
                rows = conn.execute(
                    "SELECT * FROM v2_operations ORDER BY updated_at DESC LIMIT ?",
                    (max(1, min(100, int(limit))),),
                ).fetchall()
            return [self._row_to_receipt(row) for row in rows]
        except Exception:
            return []

    def recover_unfinished(self) -> list[dict[str, Any]]:
        """Recover unfinished accepted/in_flight ops after restart WITHOUT ever replaying commands."""
        if not self._configured or self._db_path is None:
            return []
        recovered: list[dict[str, Any]] = []
        self._ensure_schema()
        now_iso = _now_iso(self._wall())
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT * FROM v2_operations WHERE status IN ('accepted', 'in_flight')"
            ).fetchall()
            for row in rows:
                conn.execute(
                    """
                    UPDATE v2_operations
                    SET status = 'unknown',
                        verification_basis = 'pending_after_restart',
                        code = 'recovered_after_restart',
                        message = '服务重启后恢复，未自动重放，待核验',
                        recovered_after_restart = 1,
                        updated_at = ?,
                        observed_at = ?
                    WHERE op_id = ?
                    """,
                    (now_iso, now_iso, row["op_id"]),
                )
            conn.execute("COMMIT")
            if rows:
                ids = [str(row["op_id"]) for row in rows]
                placeholders = ",".join("?" for _ in ids)
                refreshed = conn.execute(
                    f"SELECT * FROM v2_operations WHERE op_id IN ({placeholders})",
                    ids,
                ).fetchall()
                recovered = [self._row_to_receipt(row) for row in refreshed]
        for rec in recovered:
            self._emit_receipt(rec)
        return recovered

    def get_operation(
        self,
        op_id: str,
        *,
        observe: bool = False,
        observer: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
    ) -> dict[str, Any] | None:
        """Strictly read-only lookup for an operation. Never triggers command resend."""
        if not self._configured or self._db_path is None:
            return None
        if not op_id or not OP_ID_RE.fullmatch(op_id):
            return None
        self._ensure_schema()
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM v2_operations WHERE op_id = ?", (op_id,)).fetchone()
        if row is None:
            return None
        receipt = self._row_to_receipt(row)
        if observe and receipt["status"] == "unknown":
            return self.reconcile_readonly(op_id, observer=observer) or receipt
        return receipt

    def reconcile_readonly(
        self,
        op_id: str,
        *,
        observer: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
    ) -> dict[str, Any] | None:
        """Read-only observation check for an unknown/recovered op. Never promotes to causal 'confirmed'."""
        if not self._configured or self._db_path is None:
            return None
        if not op_id or not OP_ID_RE.fullmatch(op_id):
            return None
        self._ensure_schema()
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM v2_operations WHERE op_id = ?", (op_id,)).fetchone()
        if row is None:
            return None
        receipt = self._row_to_receipt(row)
        if receipt["status"] != "unknown":
            return receipt
        spec = WHITELISTED_ACTIONS.get(receipt["action"])
        if spec is None:
            return receipt
        obs_fn = observer or self._observers.get(spec.domain)
        if obs_fn is None:
            return receipt
        try:
            observed = obs_fn(receipt["desired"])
        except Exception:
            return receipt
        if not isinstance(observed, dict) or not spec.match_observed_state(receipt["desired"], observed):
            return receipt
        now_iso = _now_iso(self._wall())
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                UPDATE v2_operations
                SET status = 'observed_match',
                    verification_basis = 'observed_state_matches_without_causal_proof',
                    code = 'observed_match',
                    message = '当前状态符合预期（仅现状回读，无原命令因果证明）',
                    updated_at = ?,
                    observed_at = ?
                WHERE op_id = ? AND status = 'unknown'
                """,
                (now_iso, now_iso, op_id),
            )
            conn.execute("COMMIT")
            updated_row = conn.execute("SELECT * FROM v2_operations WHERE op_id = ?", (op_id,)).fetchone()
        if updated_row is None:
            return receipt
        updated = self._row_to_receipt(updated_row)
        self._emit_receipt(updated)
        return updated

    def _reject_ephemeral(
        self,
        *,
        op_id: str,
        action_path: str,
        domain: str,
        target: str,
        resource_key: str,
        expected_revision: int | None,
        current_revision: int,
        code: str,
        message: str,
        http_status: int,
    ) -> tuple[int, dict[str, Any]]:
        now_iso = _now_iso(self._wall())
        spec = WHITELISTED_ACTIONS.get(action_path)
        receipt = sanitize_public_value(
            {
                "op_id": op_id,
                "action": action_path,
                "domain": domain,
                "label": spec.label if spec else action_path,
                "target": target,
                "resource_key": resource_key,
                "expected_revision": expected_revision,
                "resource_revision": current_revision,
                "status": "rejected",
                "verification_basis": "precondition_rejected",
                "code": code,
                "message": message,
                "recovered_after_restart": False,
                "send_attempted": False,
                "source": "coordinator",
                "created_at": now_iso,
                "updated_at": now_iso,
                "observed_at": now_iso,
            }
        )
        return http_status, {
            "ok": False,
            "status": "rejected",
            "reason": code,
            "message": message,
            "current_revision": current_revision,
            "operation": receipt,
        }

    def execute(
        self,
        action_path: str,
        raw_body: dict[str, Any],
        executor: Callable[[dict[str, Any]], dict[str, Any]],
        *,
        op_id: str | None = None,
        expected_revision: Any = None,
        op_target: str | None = None,
        source: str = "web",
        auth_check: Callable[[str, dict[str, Any]], tuple[bool, str, str]] | None = None,
        readback_fn: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Execute a whitelisted control operation with persistence, locking, coalescing, and verification."""
        spec = WHITELISTED_ACTIONS.get(action_path)
        if spec is None:
            safe_op = op_id if (isinstance(op_id, str) and OP_ID_RE.fullmatch(op_id)) else f"op-{uuid.uuid4().hex[:8]}"
            return self._reject_ephemeral(
                op_id=safe_op,
                action_path=action_path,
                domain="unknown",
                target="unknown",
                resource_key="unknown",
                expected_revision=None,
                current_revision=0,
                code="unsupported_operation",
                message="该接口不在统一控制白名单内，禁止通用命令下发",
                http_status=400,
            )

        body = dict(raw_body) if isinstance(raw_body, dict) else {}
        try:
            resolved_op_id = _parse_op_id(op_id if op_id is not None else body.get("op_id"))
            exp_rev = _parse_expected_revision(
                expected_revision if expected_revision is not None else body.get("expected_revision")
            )
            explicit_target = op_target if op_target is not None else body.get("op_target")
            explicit_task_id = str(body.get("task_id") or "").strip() or None
        except ValueError as exc:
            return self._reject_ephemeral(
                op_id=f"op-{uuid.uuid4().hex[:8]}",
                action_path=action_path,
                domain=spec.domain,
                target="unknown",
                resource_key="unknown",
                expected_revision=None,
                current_revision=0,
                code=str(exc),
                message="控制操作参数校验失败",
                http_status=400,
            )

        business_body = {key: val for key, val in body.items() if key not in CONTROL_ENVELOPE_KEYS}
        try:
            target, resource_key, lock_keys = spec.resolve_target(business_body)
            desired = sanitize_public_value(spec.extract_desired(business_body))
            task_id = explicit_task_id or spec.extract_task_id(business_body)
        except ValueError as exc:
            return self._reject_ephemeral(
                op_id=resolved_op_id,
                action_path=action_path,
                domain=spec.domain,
                target="unknown",
                resource_key="unknown",
                expected_revision=exp_rev,
                current_revision=0,
                code=str(exc),
                message="目标资源或参数无效",
                http_status=400,
            )

        if explicit_target is not None and str(explicit_target).strip():
            req_target = str(explicit_target).strip().lower()
            if req_target not in (target.lower(), resource_key.lower()):
                return self._reject_ephemeral(
                    op_id=resolved_op_id,
                    action_path=action_path,
                    domain=spec.domain,
                    target=target,
                    resource_key=resource_key,
                    expected_revision=exp_rev,
                    current_revision=self.get_resource_revision(resource_key),
                    code="target_mismatch",
                    message="请求目标与实际控制资源不一致，已拒绝",
                    http_status=400,
                )

        if auth_check is not None:
            allowed, deny_code, deny_msg = auth_check(action_path, business_body)
            if not allowed:
                return self._reject_ephemeral(
                    op_id=resolved_op_id,
                    action_path=action_path,
                    domain=spec.domain,
                    target=target,
                    resource_key=resource_key,
                    expected_revision=exp_rev,
                    current_revision=self.get_resource_revision(resource_key),
                    code=deny_code or "unauthorized",
                    message=deny_msg or "权限或凭据校验未通过，已停止发送",
                    http_status=403,
                )

        intent_hash = _compute_intent_hash(action_path, resource_key, business_body)

        if not self._configured or self._db_path is None:
            return self._reject_ephemeral(
                op_id=resolved_op_id,
                action_path=action_path,
                domain=spec.domain,
                target=target,
                resource_key=resource_key,
                expected_revision=exp_rev,
                current_revision=0,
                code="persistence_unavailable",
                message="操作记录存储未配置，已阻止发送",
                http_status=503,
            )

        try:
            self._ensure_schema()
        except Exception:
            return self._reject_ephemeral(
                op_id=resolved_op_id,
                action_path=action_path,
                domain=spec.domain,
                target=target,
                resource_key=resource_key,
                expected_revision=exp_rev,
                current_revision=0,
                code="persistence_unavailable",
                message="操作记录存储不可用，已阻止发送",
                http_status=503,
            )

        wait_entry: _InFlightEntry | None = None
        coalesce_leader: _InFlightEntry | None = None
        with self._meta_lock:
            existing_flight = self._in_flight_by_op.get(resolved_op_id)
            if existing_flight is not None:
                if (
                    existing_flight.intent_hash != intent_hash
                    or existing_flight.action_path != action_path
                    or existing_flight.resource_key != resource_key
                ):
                    return self._reject_ephemeral(
                        op_id=resolved_op_id,
                        action_path=action_path,
                        domain=spec.domain,
                        target=target,
                        resource_key=resource_key,
                        expected_revision=exp_rev,
                        current_revision=existing_flight.base_revision,
                        code="op_id_conflict",
                        message="相同操作编号携带了不同参数，已拒绝",
                        http_status=409,
                    )
                wait_entry = existing_flight
            else:
                active_res = self._in_flight_by_resource.get(resource_key)
                if (
                    active_res is not None
                    and active_res.action_path == action_path
                    and active_res.intent_hash == intent_hash
                ):
                    if exp_rev is not None and exp_rev != active_res.base_revision:
                        return self._reject_ephemeral(
                            op_id=resolved_op_id,
                            action_path=action_path,
                            domain=spec.domain,
                            target=target,
                            resource_key=resource_key,
                            expected_revision=exp_rev,
                            current_revision=active_res.base_revision,
                            code="revision_conflict",
                            message="目标版本已过时，请刷新后重试",
                            http_status=409,
                        )
                    coalesce_leader = active_res

        if wait_entry is not None:
            wait_entry.done.wait(timeout=65.0)
            rec = self.get_operation(resolved_op_id) or wait_entry.final_receipt
            payload = dict(wait_entry.final_payload or {"ok": rec.get("status") == "confirmed" if rec else False})
            payload["operation"] = {**(rec or {}), "idempotent_replay": True}
            return wait_entry.http_status, payload

        try:
            with closing(self._connect()) as conn:
                existing_row = conn.execute(
                    "SELECT * FROM v2_operations WHERE op_id = ?",
                    (resolved_op_id,),
                ).fetchone()
                cur_rev_snapshot = self._read_revision(conn, resource_key)
        except Exception:
            return self._reject_ephemeral(
                op_id=resolved_op_id,
                action_path=action_path,
                domain=spec.domain,
                target=target,
                resource_key=resource_key,
                expected_revision=exp_rev,
                current_revision=0,
                code="persistence_unavailable",
                message="操作记录存储不可用，已阻止发送",
                http_status=503,
            )

        if existing_row is not None:
            if (
                existing_row["intent_hash"] != intent_hash
                or existing_row["action"] != action_path
                or existing_row["resource_key"] != resource_key
            ):
                return self._reject_ephemeral(
                    op_id=resolved_op_id,
                    action_path=action_path,
                    domain=spec.domain,
                    target=target,
                    resource_key=resource_key,
                    expected_revision=exp_rev,
                    current_revision=cur_rev_snapshot,
                    code="op_id_conflict",
                    message="相同操作编号携带了不同参数，已拒绝",
                    http_status=409,
                )
            rec = self._row_to_receipt(existing_row)
            rec["idempotent_replay"] = True
            return 200, {
                "ok": rec["status"] in ("confirmed", "partial"),
                "status": rec["status"],
                "reason": rec["code"],
                "message": rec["message"],
                "operation": rec,
            }

        if coalesce_leader is not None:
            now_iso = _now_iso(self._wall())
            try:
                with closing(self._connect()) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute(
                        """
                        INSERT INTO v2_operations (
                            op_id, action, domain, target, resource_key, intent_hash, desired_json,
                            expected_revision, resource_revision, status, verification_basis, code,
                            message, devices_json, coalesced_into, task_id, source,
                            recovered_after_restart, send_attempted, created_at, updated_at, observed_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'accepted', 'coalesced_pending', 'accepted',
                                  '已合并到同意图在途操作', NULL, ?, ?, ?, 0, 0, ?, ?, ?)
                        """,
                        (
                            resolved_op_id,
                            action_path,
                            spec.domain,
                            target,
                            resource_key,
                            intent_hash,
                            _stable_json(desired),
                            exp_rev,
                            coalesce_leader.base_revision,
                            coalesce_leader.op_id,
                            task_id,
                            str(source or "web")[:32],
                            now_iso,
                            now_iso,
                            now_iso,
                        ),
                    )
                    conn.execute("COMMIT")
            except Exception:
                return self._reject_ephemeral(
                    op_id=resolved_op_id,
                    action_path=action_path,
                    domain=spec.domain,
                    target=target,
                    resource_key=resource_key,
                    expected_revision=exp_rev,
                    current_revision=cur_rev_snapshot,
                    code="persistence_unavailable",
                    message="操作记录存储不可用，已阻止合并执行",
                    http_status=503,
                )
            coalesce_leader.done.wait(timeout=65.0)
            leader_rec = coalesce_leader.final_receipt or self.get_operation(coalesce_leader.op_id) or {}
            done_iso = _now_iso(self._wall())
            final_status = str(leader_rec.get("status") or "unknown")
            final_basis = str(leader_rec.get("verification_basis") or "coalesced_result")
            final_code = str(leader_rec.get("code") or "ok")
            final_msg = str(leader_rec.get("message") or "已合并执行完成")
            final_rev = int(leader_rec.get("resource_revision", coalesce_leader.base_revision))
            devices_json = _stable_json(leader_rec["devices"]) if isinstance(leader_rec.get("devices"), dict) else None
            try:
                with closing(self._connect()) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute(
                        """
                        UPDATE v2_operations
                        SET resource_revision = ?, status = ?, verification_basis = ?, code = ?,
                            message = ?, devices_json = ?, updated_at = ?, observed_at = ?
                        WHERE op_id = ?
                        """,
                        (
                            final_rev,
                            final_status,
                            final_basis,
                            final_code,
                            final_msg,
                            devices_json,
                            done_iso,
                            done_iso,
                            resolved_op_id,
                        ),
                    )
                    conn.execute("COMMIT")
            except Exception:
                pass
            rec = self.get_operation(resolved_op_id) or {
                **leader_rec,
                "op_id": resolved_op_id,
                "coalesced": True,
                "coalesced_into": coalesce_leader.op_id,
            }
            payload = dict(coalesce_leader.final_payload or {"ok": final_status in ("confirmed", "partial")})
            payload["operation"] = rec
            return coalesce_leader.http_status, payload

        locks = self._get_lock_set(lock_keys)
        acquired: list[threading.Lock] = []
        flight_entry: _InFlightEntry | None = None
        try:
            for lock_obj in locks:
                lock_obj.acquire()
                acquired.append(lock_obj)

            now_iso = _now_iso(self._wall())
            try:
                with closing(self._connect()) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    dup_row = conn.execute(
                        "SELECT * FROM v2_operations WHERE op_id = ?",
                        (resolved_op_id,),
                    ).fetchone()
                    current_rev = self._read_revision(conn, resource_key)
                    if dup_row is not None:
                        conn.execute("ROLLBACK")
                        if (
                            dup_row["intent_hash"] != intent_hash
                            or dup_row["action"] != action_path
                            or dup_row["resource_key"] != resource_key
                        ):
                            return self._reject_ephemeral(
                                op_id=resolved_op_id,
                                action_path=action_path,
                                domain=spec.domain,
                                target=target,
                                resource_key=resource_key,
                                expected_revision=exp_rev,
                                current_revision=current_rev,
                                code="op_id_conflict",
                                message="相同操作编号携带了不同参数，已拒绝",
                                http_status=409,
                            )
                        rec = self._row_to_receipt(dup_row)
                        rec["idempotent_replay"] = True
                        return 200, {
                            "ok": rec["status"] in ("confirmed", "partial"),
                            "status": rec["status"],
                            "reason": rec["code"],
                            "message": rec["message"],
                            "operation": rec,
                        }

                    if exp_rev is not None and exp_rev != current_rev:
                        conn.execute("ROLLBACK")
                        return self._reject_ephemeral(
                            op_id=resolved_op_id,
                            action_path=action_path,
                            domain=spec.domain,
                            target=target,
                            resource_key=resource_key,
                            expected_revision=exp_rev,
                            current_revision=current_rev,
                            code="revision_conflict",
                            message=f"目标版本已变更（期望 {exp_rev}，当前 {current_rev}），请刷新后重试",
                            http_status=409,
                        )

                    conn.execute(
                        """
                        INSERT INTO v2_operations (
                            op_id, action, domain, target, resource_key, intent_hash, desired_json,
                            expected_revision, resource_revision, status, verification_basis, code,
                            message, devices_json, coalesced_into, task_id, source,
                            recovered_after_restart, send_attempted, created_at, updated_at, observed_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'accepted', 'write_ahead_accepted', 'accepted',
                                  '已受理，等待执行', NULL, NULL, ?, ?, 0, 0, ?, ?, ?)
                        """,
                        (
                            resolved_op_id,
                            action_path,
                            spec.domain,
                            target,
                            resource_key,
                            intent_hash,
                            _stable_json(desired),
                            exp_rev,
                            current_rev,
                            task_id,
                            str(source or "web")[:32],
                            now_iso,
                            now_iso,
                            now_iso,
                        ),
                    )
                    conn.execute("COMMIT")
                    accepted_row = conn.execute(
                        "SELECT * FROM v2_operations WHERE op_id = ?",
                        (resolved_op_id,),
                    ).fetchone()
            except Exception:
                return self._reject_ephemeral(
                    op_id=resolved_op_id,
                    action_path=action_path,
                    domain=spec.domain,
                    target=target,
                    resource_key=resource_key,
                    expected_revision=exp_rev,
                    current_revision=0,
                    code="persistence_unavailable",
                    message="写入操作记录失败，已阻止发送",
                    http_status=503,
                )

            if accepted_row is not None:
                self._emit_receipt(self._row_to_receipt(accepted_row))

            try:
                with closing(self._connect()) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute(
                        """
                        UPDATE v2_operations
                        SET status = 'in_flight', send_attempted = 1, updated_at = ?
                        WHERE op_id = ?
                        """,
                        (_now_iso(self._wall()), resolved_op_id),
                    )
                    conn.execute("COMMIT")
            except Exception:
                return self._reject_ephemeral(
                    op_id=resolved_op_id,
                    action_path=action_path,
                    domain=spec.domain,
                    target=target,
                    resource_key=resource_key,
                    expected_revision=exp_rev,
                    current_revision=current_rev,
                    code="persistence_unavailable",
                    message="操作状态更新失败，已阻止发送",
                    http_status=503,
                )

            flight_entry = _InFlightEntry(
                op_id=resolved_op_id,
                action_path=action_path,
                target=target,
                resource_key=resource_key,
                intent_hash=intent_hash,
                base_revision=current_rev,
            )
            with self._meta_lock:
                self._in_flight_by_op[resolved_op_id] = flight_entry
                self._in_flight_by_resource[resource_key] = flight_entry

            raw_res: dict[str, Any]
            exec_exc: Exception | None = None
            started_wall = self._wall()
            try:
                out = executor(business_body)
                raw_res = (
                    out
                    if isinstance(out, dict)
                    else {"ok": False, "status": "unknown", "reason": "invalid_executor_result"}
                )
            except (UnconfirmedWrite, TimeoutError) as exc:
                exec_exc = exc
                raw_res = {
                    "ok": False,
                    "status": "unknown",
                    "reason": "unconfirmed_write" if isinstance(exc, UnconfirmedWrite) else "timeout",
                    "message": str(exc) or "操作已尝试下发，结果未知，请先回读设备状态",
                }
            except ProbeUnavailable as exc:
                exec_exc = exc
                raw_res = {
                    "ok": False,
                    "status": "failed",
                    "reason": "probe_unavailable",
                    "message": str(exc) or "目标设备探针链路不可用",
                }
            except PermissionError as exc:
                exec_exc = exc
                raw_res = {
                    "ok": False,
                    "status": "rejected",
                    "reason": "permission_denied",
                    "message": str(exc) or "权限不足，操作被拒绝",
                }
            except Exception as exc:
                exec_exc = exc
                raw_res = {
                    "ok": False,
                    "status": "failed",
                    "reason": type(exc).__name__,
                    "message": f"执行失败（{type(exc).__name__}）",
                }

            readback_state: dict[str, Any] | None = None
            if exec_exc is None and raw_res.get("ok") is True:
                obs_fn = readback_fn or self._observers.get(spec.domain)
                if obs_fn is not None:
                    try:
                        observed_rb = obs_fn(desired)
                        if isinstance(observed_rb, dict):
                            readback_state = observed_rb
                    except Exception:
                        readback_state = None

            verdict = spec.verify_result(desired, raw_res, readback_state)
            if verdict.get("status") == "confirmed" and _is_expired_receipt(raw_res, readback_state, started_wall):
                verdict = {
                    **verdict,
                    "status": "unknown",
                    "code": "expired_receipt",
                    "message": "收到的状态回执已过期，无法确认本次操作，请待核验",
                    "verification_basis": "expired_readback",
                }
            final_status = verdict["status"]
            if final_status not in OPERATION_STATUSES:
                final_status = "unknown"
            final_code = str(verdict.get("code") or ("ok" if final_status == "confirmed" else final_status))
            final_msg = str(verdict.get("message") or "")
            final_basis = str(verdict.get("verification_basis") or "unknown")
            devices = verdict.get("devices") if isinstance(verdict.get("devices"), dict) else None
            done_iso = _now_iso(self._wall())

            should_bump = final_status in ("confirmed", "partial", "unknown")
            new_rev = current_rev
            try:
                with closing(self._connect()) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if should_bump:
                        new_rev = self._bump_revision(conn, resource_key, resolved_op_id, done_iso)
                        for extra_key in lock_keys:
                            if extra_key != resource_key:
                                self._bump_revision(conn, extra_key, resolved_op_id, done_iso)
                    conn.execute(
                        """
                        UPDATE v2_operations
                        SET resource_revision = ?,
                            status = ?,
                            verification_basis = ?,
                            code = ?,
                            message = ?,
                            devices_json = ?,
                            updated_at = ?,
                            observed_at = ?
                        WHERE op_id = ?
                        """,
                        (
                            new_rev,
                            final_status,
                            final_basis,
                            final_code,
                            sanitize_public_value(final_msg),
                            _stable_json(sanitize_public_value(devices)) if devices else None,
                            done_iso,
                            done_iso,
                            resolved_op_id,
                        ),
                    )
                    conn.execute("COMMIT")
                    final_row = conn.execute(
                        "SELECT * FROM v2_operations WHERE op_id = ?",
                        (resolved_op_id,),
                    ).fetchone()
            except Exception:
                final_row = None

            final_receipt = (
                self._row_to_receipt(final_row)
                if final_row is not None
                else sanitize_public_value(
                    {
                        "op_id": resolved_op_id,
                        "action": action_path,
                        "domain": spec.domain,
                        "label": spec.label,
                        "target": target,
                        "resource_key": resource_key,
                        "expected_revision": exp_rev,
                        "resource_revision": new_rev,
                        "status": final_status,
                        "verification_basis": final_basis,
                        "code": final_code,
                        "message": final_msg,
                        "desired": desired,
                        "recovered_after_restart": False,
                        "send_attempted": True,
                        "source": str(source or "web")[:32],
                        "created_at": now_iso,
                        "updated_at": done_iso,
                        "observed_at": done_iso,
                        **({"devices": devices} if devices else {}),
                    }
                )
            )
            self._emit_receipt(final_receipt)

            response_payload = sanitize_public_value(dict(raw_res))
            if not isinstance(response_payload, dict):
                response_payload = {}
            response_payload["operation"] = final_receipt
            if final_status == "unknown":
                response_payload["ok"] = False
                response_payload["status"] = "unknown"
            elif final_status == "rejected":
                response_payload["ok"] = False
                response_payload["status"] = "rejected"
            elif final_status == "partial":
                response_payload["status"] = "partial"
            http_status = 200
            if final_status == "rejected" and final_code in ("op_id_conflict", "revision_conflict"):
                http_status = 409

            flight_entry.final_receipt = final_receipt
            flight_entry.final_payload = response_payload
            flight_entry.http_status = http_status
            return http_status, response_payload
        finally:
            if flight_entry is not None:
                with self._meta_lock:
                    self._in_flight_by_op.pop(resolved_op_id, None)
                    if self._in_flight_by_resource.get(resource_key) is flight_entry:
                        self._in_flight_by_resource.pop(resource_key, None)
                flight_entry.done.set()
            for lock_obj in reversed(acquired):
                lock_obj.release()


COORDINATOR = OperationCoordinator(db_path=None)
