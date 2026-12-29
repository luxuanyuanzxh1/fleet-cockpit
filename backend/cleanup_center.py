"""Safety checks for destructive cleanup actions initiated by Fleet Cockpit."""

from __future__ import annotations

import datetime as dt
import os
import pathlib
import re
import subprocess
from typing import Any

HOME = pathlib.Path.home()
DEFAULT_PROJECTS_DIR = HOME / "Desktop/Workspace/projects"
CURRENT_PROJECT_NAME = "project-0073-全设备与AI集群总控台"


def _project_path(project_name: str, projects_dir: pathlib.Path) -> pathlib.Path | None:
    name = str(project_name or "").strip()
    if not name or pathlib.Path(name).name != name or name in {".", ".."}:
        return None
    root = projects_dir.resolve()
    candidate = projects_dir / name
    if candidate.is_symlink():
        return None
    try:
        resolved = candidate.resolve()
    except OSError:
        return None
    if resolved.parent != root or not resolved.is_dir():
        return None
    return resolved


def _git_dirty_count(project_path: pathlib.Path) -> int:
    if not (project_path / ".git").exists():
        return 0
    try:
        result = subprocess.run(
            ["/usr/bin/git", "-C", str(project_path), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return -1
    if result.returncode != 0:
        return -1
    return len([line for line in result.stdout.splitlines() if line.strip()])


def _linked_port_blockers(project_name: str, linked_ports: list[dict[str, Any]] | None) -> list[str]:
    blockers: list[str] = []
    for port in linked_ports or []:
        if str(port.get("project") or "") != project_name:
            continue
        number = str(port.get("port") or "?")
        host = str(port.get("host") or "book")
        blockers.append(f"端口台账仍关联 {host}:{number}")
    return blockers


def project_delete_blockers(
    project_name: str,
    *,
    linked_ports: list[dict[str, Any]] | None = None,
    projects_dir: pathlib.Path = DEFAULT_PROJECTS_DIR,
) -> list[str]:
    project_path = _project_path(project_name, projects_dir)
    if project_path is None:
        return ["项目不存在、不是直接子目录或为符号链接"]
    if project_name == CURRENT_PROJECT_NAME:
        return ["当前总控台项目不能从自身页面移入废纸篓"]
    blockers = _linked_port_blockers(project_name, linked_ports)
    dirty_count = _git_dirty_count(project_path)
    if dirty_count < 0:
        blockers.append("无法读取 Git 状态")
    elif dirty_count:
        blockers.append(f"Git 工作区仍有 {dirty_count} 个未提交改动")
    return blockers


def _unique_trash_target(trash_dir: pathlib.Path, name: str) -> pathlib.Path:
    target = trash_dir / name
    if not target.exists():
        return target
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    target = trash_dir / f"{name} {stamp}"
    suffix = 2
    while target.exists():
        target = trash_dir / f"{name} {stamp}-{suffix}"
        suffix += 1
    return target


def move_project_to_trash(
    project_name: str,
    confirmation: str,
    *,
    linked_ports: list[dict[str, Any]] | None = None,
    projects_dir: pathlib.Path = DEFAULT_PROJECTS_DIR,
    trash_dir: pathlib.Path = HOME / ".Trash",
) -> dict[str, Any]:
    """Move one direct project child to the macOS Trash after all guards pass."""
    name = str(project_name or "").strip()
    if not name or str(confirmation or "") != name:
        return {
            "ok": False,
            "reason": "confirmation_mismatch",
            "message": "二次确认名称不匹配，未执行任何移动",
        }

    project_path = _project_path(name, projects_dir)
    if project_path is None:
        return {"ok": False, "reason": "project_not_found", "message": "项目不存在或路径不安全"}
    blockers = project_delete_blockers(name, linked_ports=linked_ports, projects_dir=projects_dir)
    if blockers:
        return {
            "ok": False,
            "reason": "project_protected",
            "message": "；".join(blockers),
            "blockers": blockers,
        }

    trash_dir.mkdir(parents=True, exist_ok=True)
    if project_path.stat().st_dev != trash_dir.stat().st_dev:
        return {
            "ok": False,
            "reason": "cross_device_trash",
            "message": "项目与废纸篓不在同一磁盘，未执行跨盘移动",
        }
    target = _unique_trash_target(trash_dir, name)
    try:
        os.rename(project_path, target)
    except OSError as exc:
        return {
            "ok": False,
            "reason": "trash_move_failed",
            "message": f"移入废纸篓失败：{exc}",
        }
    return {
        "ok": True,
        "project": name,
        "trashed_to": str(target),
        "message": f"已将 {name} 移入废纸篓，可从废纸篓恢复",
    }


def safe_relative_project_name(value: str) -> bool:
    return bool(re.fullmatch(r"[^/:\x00]+", str(value or "")))
