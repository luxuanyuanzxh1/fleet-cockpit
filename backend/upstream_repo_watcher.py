#!/usr/bin/env python3
"""Automated Upstream Tracker for Magpie (yetone/magpie).

Checks GitHub releases and commits on a schedule or on-demand, compares against local integrated
baselines, evaluates parity status for replacing both tools inside Fleet Cockpit, and archives
structured upgrade notes into Obsidian `知识库管理/上游软件追更/`.
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import ssl
import subprocess
import urllib.request
from typing import Any

try:
    import certifi  # type: ignore
except Exception:
    certifi = None

ROOT = pathlib.Path(__file__).resolve().parents[1]
STATE_FILE = ROOT / "state/upstream_watch_state.json"
VAULT_CANDIDATES = (
    pathlib.Path.home() / "Documents/软件资料/Obsidian/03-关联资料与工具/ExampleVault/知识库管理/上游软件追更",
    pathlib.Path.home() / "ObsidianVaults/ExampleVault/知识库管理/上游软件追更",
)

TRACKED_REPOS: tuple[dict[str, str], ...] = (
    {
        "id": "magpie",
        "label": "Magpie（喜鹊）",
        "repo": "yetone/magpie",
        "kind": "commits",
        "local_baseline": "5a62ff9",
        "role": "智能路由组、缓存粘性、隐私脱敏、防卡死流守卫与一键方案",
    },
)

PARITY_MATRIX: tuple[dict[str, Any], ...] = (
    {"feature": "供应商配置、模型选择和请求账本", "source": "Magpie", "integrated": True, "status": "MacBook 已接入", "note": "供应商与用量读取 Magpie，模型回执按 Agent 会话归属"},
    {"feature": "模型代理与兼容中继", "source": "中控台", "integrated": True, "status": "兼容通道", "note": "现有 21002／21003 继续按各自线路工作，部分配置仍来自旧库"},
    {"feature": "Mac mini 网关迁移", "source": "设备路由", "integrated": False, "status": "待迁移", "note": "需要逐入口核对同供应商、账号、模型和协议"},
)


def _load_state() -> dict[str, Any]:
    if STATE_FILE.is_file():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {"updated_at": "", "repos": {}}


def _save_state(data: dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _gh_get(url: str, timeout: float = 10.0) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "FleetCockpit-UpstreamWatcher/1.0",
        },
    )
    ctx = ssl.create_default_context(cafile=certifi.where()) if certifi else ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        # Fallback to system curl which uses macOS Keychain root certificates and proxy settings cleanly.
        cp = subprocess.run(
            [
                "/usr/bin/curl", "-fsSL", "--max-time", str(int(timeout)),
                "-H", "Accept: application/vnd.github+json",
                "-H", "User-Agent: FleetCockpit-UpstreamWatcher/1.0",
                url,
            ],
            capture_output=True, text=True, timeout=timeout + 2, check=True,
        )
        return json.loads(cp.stdout)


def check_upstream_updates(*, write_obsidian: bool = True) -> dict[str, Any]:
    now = dt.datetime.now()
    state = _load_state()
    repos_out: dict[str, Any] = dict(state.get("repos") or {})
    new_updates: list[dict[str, Any]] = []

    for spec in TRACKED_REPOS:
        rid = spec["id"]
        repo = spec["repo"]
        prev = repos_out.get(rid) or {}
        baseline = str(prev.get("integrated_version") or spec["local_baseline"])
        entry: dict[str, Any] = {
            "id": rid,
            "label": spec["label"],
            "repo": repo,
            "role": spec["role"],
            "integrated_version": baseline,
            "latest_version": prev.get("latest_version") or baseline,
            "published_at": prev.get("published_at") or "",
            "url": f"https://github.com/{repo}",
            "summary": prev.get("summary") or "",
            "has_update": False,
            "ok": True,
            "error": "",
        }
        try:
            if spec["kind"] == "releases":
                rels = _gh_get(f"https://api.github.com/repos/{repo}/releases?per_page=3")
                if isinstance(rels, list) and rels:
                    top = rels[0]
                    tag = str(top.get("tag_name") or "")
                    entry["latest_version"] = tag
                    entry["published_at"] = str(top.get("published_at") or "")[:19].replace("T", " ")
                    entry["url"] = str(top.get("html_url") or entry["url"])
                    body = " ".join(str(top.get("body") or "").split())
                    entry["summary"] = body[:260]
                    entry["has_update"] = bool(tag and tag != baseline)
                    entry["recent_items"] = [
                        {"version": str(r.get("tag_name") or ""), "date": str(r.get("published_at") or "")[:10], "title": str(r.get("name") or r.get("tag_name") or "")[:80]}
                        for r in rels[:3]
                    ]
            else:
                commits = _gh_get(f"https://api.github.com/repos/{repo}/commits?per_page=5")
                if isinstance(commits, list) and commits:
                    top = commits[0]
                    sha = str(top.get("sha") or "")[:7]
                    msg = str((top.get("commit") or {}).get("message") or "").splitlines()[0]
                    date = str(((top.get("commit") or {}).get("committer") or {}).get("date") or "")[:19].replace("T", " ")
                    entry["latest_version"] = sha
                    entry["published_at"] = date
                    entry["url"] = str(top.get("html_url") or entry["url"])
                    entry["summary"] = msg[:220]
                    entry["has_update"] = bool(sha and sha != baseline)
                    entry["recent_items"] = [
                        {
                            "version": str(c.get("sha") or "")[:7],
                            "date": str(((c.get("commit") or {}).get("committer") or {}).get("date") or "")[:10],
                            "title": str((c.get("commit") or {}).get("message") or "").splitlines()[0][:90],
                        }
                        for c in commits[:5]
                    ]
        except Exception as exc:
            entry["ok"] = False
            entry["error"] = str(exc)[:140]

        if entry.get("has_update"):
            new_updates.append(entry)
        repos_out[rid] = entry

    state["updated_at"] = now.isoformat(timespec="seconds")
    state["repos"] = repos_out
    _save_state(state)

    obsidian_file = ""
    if write_obsidian:
        target_dir = next((d for d in VAULT_CANDIDATES if d.parent.is_dir()), None)
        if target_dir is not None:
            target_dir.mkdir(parents=True, exist_ok=True)
            fp = target_dir / f"{now.date().isoformat()}-上游追更.md"
            lines = [
                f"---\ntitle: 上游软件追更-{now.date().isoformat()}\ntags: [upstream-watch, magpie]\n---\n",
                f"# Magpie（喜鹊）上游追更（{now.date().isoformat()}）\n",
            ]
            for item in repos_out.values():
                flag = "有新版本可吸收" if item.get("has_update") else "已对齐基线"
                lines.append(
                    f"## {item['label']}（{flag}）\n"
                    f"- 仓库：`{item['repo']}` · 已吸收基线 `{item['integrated_version']}` · 上游最新 `{item['latest_version']}`（{item.get('published_at') or '--'}）\n"
                    f"- 摘要：{item.get('summary') or '无'}\n"
                    f"- 链接：{item.get('url')}\n"
                )
            fp.write_text("\n".join(lines), encoding="utf-8")
            obsidian_file = str(fp)

    return {
        "ok": True,
        "updated_at": state["updated_at"],
        "repos": list(repos_out.values()),
        "new_updates_count": len(new_updates),
        "parity": list(PARITY_MATRIX),
        "can_delete_magpie_now": False,
        "can_delete_ccswitch_now": False,
        "obsidian_file": obsidian_file,
    }


def get_upstream_watch_state() -> dict[str, Any]:
    state = _load_state()
    tracked = {item["id"] for item in TRACKED_REPOS}
    repos = [item for key, item in (state.get("repos") or {}).items() if key in tracked]
    if not repos:
        repos = [
            {
                "id": s["id"],
                "label": s["label"],
                "repo": s["repo"],
                "role": s["role"],
                "integrated_version": s["local_baseline"],
                "latest_version": s["local_baseline"],
                "has_update": False,
                "url": f"https://github.com/{s['repo']}",
                "summary": "尚未联网扫描，点击「立即检查上游更新」获取最新版本",
            }
            for s in TRACKED_REPOS
        ]
    return {
        "ok": True,
        "updated_at": state.get("updated_at") or "",
        "repos": repos,
        "new_updates_count": sum(1 for r in repos if r.get("has_update")),
        "parity": list(PARITY_MATRIX),
        "can_delete_magpie_now": False,
        "can_delete_ccswitch_now": False,
    }
