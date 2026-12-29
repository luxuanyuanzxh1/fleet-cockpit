#!/usr/bin/env python3
"""Hermes daily job: dual-Mac system inspection, safe self-healing & hygiene summary.

Two-layer hybrid design:
1. Deterministic zero-token layer runs Mini self-heal (service probe/kickstart, copytruncate >20MB logs,
   safe Homebrew cache trim >500MB, LaunchAgent & Hermes cron checks) and reads MacBook latest pushed
   self-heal + port-guard audit snapshot.
2. Only when unrecoverable issues remain does it wake Hermes oneshot for root-cause diagnosis.
Never deletes formal databases, original backups, credentials, or active browser sessions.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import subprocess
from typing import Any

HOME = pathlib.Path.home()
STATE_DIR = HOME / "Library/Application Support/DualMacAgents"
SELF_HEAL_PY = HOME / "Desktop/Workspace/projects/project-0073-全设备与AI集群总控台/backend/dual_mac_self_heal.py"
BOOK_SNAP_FILE = STATE_DIR / "book-self-heal-status.json"
LATEST_REPORT_FILE = STATE_DIR / "daily-system-optimize-latest.md"
CRON_JOBS_FILE = HOME / ".hermes/cron/jobs.json"
HERMES_BIN = HOME / ".local/bin/hermes"


def run_mini_self_heal() -> dict[str, Any]:
    try:
        p = subprocess.run(["/usr/bin/python3", "-B", str(SELF_HEAL_PY)], capture_output=True, text=True, timeout=180)
        if p.returncode == 0 and p.stdout.strip():
            report = json.loads(p.stdout.strip().splitlines()[-1])
            if isinstance(report, dict) and type(report.get("ok")) is bool:
                return report
        reason = "invalid_report" if p.returncode == 0 else f"rc={p.returncode}"
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        reason = type(exc).__name__
    return {
        "ok": False,
        "error": reason,
        "services": [],
        "issues": ["Mini自愈脚本执行异常"],
    }


def _launchd_states() -> dict[str, tuple[int | None, int | None]] | None:
    try:
        p = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    running: dict[str, tuple[int | None, int | None]] = {}
    for ln in p.stdout.splitlines()[1:]:
        parts = ln.split("\t")
        if len(parts) >= 3:
            pid = int(parts[0]) if parts[0].strip().isdigit() else None
            code = int(parts[1]) if parts[1].strip().lstrip("-").isdigit() else None
            running[parts[2].strip()] = (pid, code)
    return running


def check_mini_launch_agents() -> tuple[int, list[str], list[str]]:
    """Return (total, bad_labels, auto_retried)."""
    launch_dir = HOME / "Library/LaunchAgents"
    running = _launchd_states()
    if running is None:
        return 0, ["launchctl 列表读取失败"], []
    total = 0
    bad: list[str] = []
    retried: list[str] = []
    uid = os.getuid()
    if launch_dir.is_dir():
        for pl in sorted(launch_dir.glob("*.plist")):
            if not pl.name.startswith(("local.", "com.local.", "ai.hermes.")):
                continue
            label = pl.stem
            total += 1
            pid, code = running.get(label, (None, None))
            healthy = label in running and (code == 0 or pid is not None)
            if not healthy and label == "local.dual-mac-billing-sync":
                try:
                    r = subprocess.run(["launchctl", "kickstart", "-k", f"gui/{uid}/{label}"], capture_output=True, text=True, timeout=15)
                except (OSError, subprocess.TimeoutExpired):
                    bad.append(f"{label}(重试失败)")
                    continue
                if r.returncode == 0:
                    retried.append(label)
                    fresh = _launchd_states() or {}
                    pid, code = fresh.get(label, (None, None))
                    healthy = label in fresh and (code == 0 or pid is not None)
            if not healthy:
                bad.append(f"{label}(exit={code})")
    return total, bad, retried


def check_hermes_crons() -> tuple[int, list[str]]:
    if not CRON_JOBS_FILE.is_file():
        return 0, ["jobs.json 缺失"]
    try:
        raw = json.loads(CRON_JOBS_FILE.read_text(encoding="utf-8"))
        jobs = raw.get("jobs") if isinstance(raw, dict) else raw
        if not isinstance(jobs, list) or not all(isinstance(j, dict) for j in jobs):
            return 0, ["jobs.json 格式无效"]
    except (OSError, ValueError):
        return 0, ["jobs.json读取失败"]
    enabled = [j for j in jobs if j.get("enabled", True)]
    failed = [
        f"{j.get('name') or j.get('id')}({j.get('last_status')})"
        for j in enabled
        if j.get("last_status") in ("delivery_failed", "failed", "error")
    ]
    return len(enabled), failed


def load_book_snapshot() -> tuple[dict[str, Any] | None, str]:
    if not BOOK_SNAP_FILE.is_file():
        return None, "尚未收到 MacBook 上报"
    try:
        data = json.loads(BOOK_SNAP_FILE.read_text(encoding="utf-8"))
        ts_str = str(data.get("checked_at") or "")
        checked = dt.datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        age_h = (dt.datetime.now(checked.tzinfo) - checked).total_seconds() / 3600.0
        age_note = f"{ts_str}（已休眠/离线约 {age_h:.1f} 小时）" if age_h > 2.0 else f"{ts_str}（在线）"
        return data, age_note
    except Exception:
        return None, "MacBook 快照解析失败"


def diagnose_with_hermes(issues: list[str]) -> str | None:
    """Invoke Hermes oneshot diagnosis and strip CLI query/banner echo lines."""
    return _parse_hermes_diagnosis_output(_run_hermes_diagnosis(issues))


def _parse_hermes_diagnosis_output(stdout: str) -> str | None:
    cleaned: list[str] = []
    skip_prefixes = (
        "Query:",
        "你是双机系统每日巡检自愈诊断助手",
        "不要调用任何工具",
        "Initializing agent",
        "Loading ",
        "Using model",
        "Model:",
    )
    stop_prefixes = (
        "──",
        "Resume this session",
        "hermes --resume",
        "hermes -c",
        "Session:",
        "Title:",
        "Duration:",
        "Messages:",
        "⚠ Iteration budget",
    )
    seen_body = False
    for ln in (stdout or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        if s.startswith(stop_prefixes):
            if seen_body:
                break
            continue
        if s.startswith(skip_prefixes):
            continue
        if not seen_body and s.startswith("- ") and ("异常：" in s or "巡检未通过" in s):
            continue
        seen_body = True
        cleaned.append(s)
    ans = " ".join(cleaned).strip()
    return ans[:320] if ans else None


def _run_hermes_diagnosis(issues: list[str]) -> str:
    if not issues or not HERMES_BIN.is_file():
        return ""
    prompt = (
        "你是双机系统每日巡检自愈诊断助手。确定性自愈脚本未能完全修复以下异常：\n"
        + "\n".join(f"- {x}" for x in issues)
        + "\n不要调用任何工具，直接基于上述异常用 80-120 字简洁中文给出最可能根因与下一步安全建议。"
    )
    try:
        p = subprocess.run(
            [str(HERMES_BIN), "chat", "--query-file", "-", "--oneshot", "--max-turns", "1", "--run-budget", "30"],
            input=prompt,
            capture_output=True,
            text=True,
            timeout=45,
        )
        return p.stdout or ""
    except Exception:
        return ""


def main() -> int:
    today = dt.date.today().isoformat()
    mini = run_mini_self_heal()
    la_total, la_bad, la_retried = check_mini_launch_agents()
    cron_total, cron_bad = check_hermes_crons()
    book, book_age = load_book_snapshot()

    mini_svcs = mini.get("services") or []
    mini_alive = sum(1 for s in mini_svcs if s.get("alive"))
    mini_healed = [s["name"] for s in mini_svcs if s.get("healed")]
    mini_res = mini.get("resources") or {}
    mini_rot = mini.get("rotated_logs") or []

    unrecovered: list[str] = list(mini.get("issues") or [])
    if mini.get("ok") is False and not unrecovered:
        unrecovered.append("Mini 自愈巡检未通过")
    if la_bad:
        unrecovered.append(f"Mini 后台任务异常：{', '.join(la_bad[:4])}")
    if cron_bad:
        unrecovered.append(f"Hermes 定时任务异常：{', '.join(cron_bad[:4])}")
    book_current = bool(book) and "休眠" not in book_age
    if book and book_current:
        unrecovered.extend(book.get("issues") or (["MacBook 自愈巡检未通过"] if book.get("ok") is False else []))

    actions: list[str] = []
    if mini_healed:
        actions.append(f"自动拉起 Mini 服务：{'、'.join(mini_healed)}")
    if la_retried:
        actions.append(f"自动重试任务：{'、'.join(la_retried)}")
    for r in mini_rot:
        if "freed_mb" in r:
            actions.append(f"Mini 日志轮转 `{pathlib.Path(r['path']).name}` 释放 {r['freed_mb']} MB")
    if isinstance(mini.get("brew_clean"), dict) and mini["brew_clean"].get("freed_mb"):
        actions.append(f"Mini Homebrew 缓存清理释放 {mini['brew_clean']['freed_mb']} MB")

    lines = [f"【双机系统每日巡检与安全自愈 · {today}】"]
    overall = "全部健康" if book_current else "Mini 检查通过，MacBook 状态待更新"
    if unrecovered:
        overall = f"发现 {len(unrecovered)} 项待关注"
    la_status = "状态未知" if la_bad and not la_total else f"{la_total - len(la_bad)}/{la_total} 正常"
    cron_status = "状态未知" if cron_bad and not cron_total else f"{cron_total - len(cron_bad)}/{cron_total} 正常"
    lines.append(f"- 总体结论：{overall}")
    lines.append(
        f"- Mac mini（24h 中枢）：核心服务 {mini_alive}/{len(mini_svcs)} 在线｜"
        f"主盘可用 {mini_res.get('disk_free_gb', '?')} GB｜空闲内存 {mini_res.get('mem_free_pct', '?')}%｜"
        f"后台任务 {la_status}｜Hermes 定时 {cron_status}"
    )

    if book:
        b_svcs = book.get("services") or []
        b_alive = sum(1 for s in b_svcs if s.get("alive"))
        b_res = book.get("resources") or {}
        pa = book.get("port_audit") or {}
        pa_txt = (
            f"冲突 {pa.get('static_conflicts', '?')} / 野生 {pa.get('unregistered', '?')} / "
            f"全网卡 {pa.get('wildcard_exposed', '?')} / 隧道 {pa.get('tunnels_ok', '?')}/{pa.get('tunnels_total', '?')}"
            if pa else "等待下次采集"
        )
        lines.append(
            f"- MacBook（主力机，{book_age}）：核心服务 {b_alive}/{len(b_svcs)} 在线｜"
            f"主盘可用 {b_res.get('disk_free_gb', '?')} GB｜空闲内存 {b_res.get('mem_free_pct', '?')}%"
        )
        lines.append(f"- 双机端口体检：{pa_txt}")
        for r in (book.get("rotated_logs") or []):
            if "freed_mb" in r:
                actions.append(f"Book 日志轮转 `{pathlib.Path(r['path']).name}` 释放 {r['freed_mb']} MB")
        if isinstance(book.get("brew_clean"), dict) and book["brew_clean"].get("freed_mb"):
            actions.append(f"Book Homebrew 缓存清理释放 {book['brew_clean']['freed_mb']} MB")
    else:
        lines.append(f"- MacBook（主力机）：{book_age}")

    if actions:
        lines.append("- 本次自动优化/自愈：" + "；".join(actions))
    else:
        lines.append("- 本次自动优化/自愈：无自动处理记录")

    if unrecovered:
        lines.append("- 待关注异常：")
        for x in unrecovered[:6]:
            lines.append(f"  · {x}")
        diag = diagnose_with_hermes(unrecovered)
        if diag:
            lines.append(f"- Hermes 诊断建议：{diag}")

    text = "\n".join(lines)
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        LATEST_REPORT_FILE.write_text(text + "\n", encoding="utf-8")
    except OSError:
        pass
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
