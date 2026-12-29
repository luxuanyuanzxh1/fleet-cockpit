"""Index installed Skill manifests without reading client or gateway credentials."""

import re
from pathlib import Path
from typing import Any


SOURCE_PATHS = {
    "shared": (".agents/skills",),
    "codex": (".codex/skills",),
    "dsh": (".dsh/skills",),
    "hermes": (".hermes/skills",),
    "claude": (".claude/skills",),
    "workbuddy": (".workbuddy/skills",),
    "cursor": (".cursor/skills",),
    "codebuddy": (".codebuddy/skills",),
    "gemini": (".gemini/skills",),
    "opencode": (".config/opencode/skills",),
}
PRIVATE_TEXT = re.compile(
    r"(?i)(?:/Users/|/home/)\S+|\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b"
    r"|\b(?:sk[-_]|gh[pousr]_)[A-Za-z0-9_-]{12,}|\bBearer[ \t]+\S{12,}"
    r"|\b(?:api[_ -]?key|password|secret|token)\s*[:=]\s*\S+"
)


def _display(value: str, limit: int) -> str:
    return PRIVATE_TEXT.sub("…", " ".join(value.split()))[:limit]


def _manifest_header(path: Path) -> dict[str, str]:
    try:
        with path.open("rb") as reader:
            lines = reader.read(8192).decode("utf-8-sig", errors="replace").splitlines()
    except OSError:
        return {}
    if not lines or lines[0].strip() != "---":
        return {}
    end = next((index for index, line in enumerate(lines[1:], 1) if line in ("---", "...")), 0)
    if not end:
        return {}
    fields: dict[str, str] = {}
    for index, line in enumerate(lines[1:end], 1):
        match = re.fullmatch(r"(name|description):[ \t]*(.*)", line)
        if not match:
            continue
        key, value = match.groups()
        value = value.strip()
        if value in (">", ">|", ">-", ">+", "|", "|-", "|+"):
            folded = []
            for continuation in lines[index + 1:end]:
                if continuation and not continuation[0].isspace():
                    break
                folded.append(continuation.strip())
            value = " ".join(folded)
        elif len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        fields[key] = _display(value, 100 if key == "name" else 240)
    return fields


def collect_installed_skills(home: Path) -> dict:
    """Count distinct manifests and record which installed directories link to them."""
    home = home.resolve()
    installed: dict[Path, dict[str, Any]] = {}
    source_counts: dict[str, int] = {}
    for source, folders in SOURCE_PATHS.items():
        for folder in folders:
            root = home / folder
            if not root.is_dir():
                continue
            source_counts.setdefault(source, 0)
            for pattern in ("*/SKILL.md", "*/*/SKILL.md"):
                for candidate in root.glob(pattern):
                    try:
                        manifest = candidate.resolve(strict=True)
                    except (OSError, RuntimeError):
                        continue
                    if manifest.name != "SKILL.md" or not manifest.is_relative_to(home) or not manifest.is_file():
                        continue
                    if manifest not in installed:
                        meta = _manifest_header(manifest)
                        directory = _display(candidate.parent.name, 100)
                        installed[manifest] = {
                            "name": meta.get("name") or directory,
                            "description": meta.get("description", ""),
                            "directory": directory,
                            "sources": [],
                        }
                    row = installed[manifest]
                    if source not in row["sources"]:
                        row["sources"].append(source)
                        source_counts[source] += 1
    return {"rows": list(installed.values()), "sources": source_counts}


def installed_skill_fingerprint(home: Path) -> tuple:
    """Stat the same allowed manifest set without reading manifest contents."""
    home = home.resolve()
    rows = []
    for folders in SOURCE_PATHS.values():
        for folder in folders:
            root = home / folder
            for pattern in ("*/SKILL.md", "*/*/SKILL.md"):
                for candidate in root.glob(pattern):
                    try:
                        target = candidate.resolve(strict=True)
                        if target.name != "SKILL.md" or not target.is_relative_to(home) or not target.is_file():
                            continue
                        info = target.stat()
                        rows.append((str(candidate.relative_to(home)), info.st_mtime_ns, info.st_size))
                    except (OSError, RuntimeError, ValueError):
                        continue
    return tuple(sorted(rows))


def merge_skill_catalog(inventory: dict, catalog: list[dict]) -> list[dict]:
    rows = [dict(row, in_library=False) for row in inventory["rows"]]
    by_name: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_name.setdefault(row["name"].casefold(), []).append(row)
    for entry in catalog:
        name = _display(str(entry.get("name") or entry.get("id") or ""), 100)
        if not name:
            continue
        matched = by_name.get(name.casefold(), [])
        if len(matched) == 1:
            matched[0]["in_library"] = True
        else:
            row = {"name": name, "directory": "", "description": "", "sources": [], "in_library": True}
            rows.append(row)
            by_name[name.casefold()] = [row]
    rows.sort(key=lambda row: (row["name"].casefold(), row["directory"].casefold()))
    return [dict(row, id=f"skill-{index + 1}", enabled_count=0, agents={}, repo="")
            for index, row in enumerate(rows)]
