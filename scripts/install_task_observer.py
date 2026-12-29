"""Append the fleet observer to supported Harness configurations."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import stat
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from harness_task_hooks import END, REFRESH, START, WAIT  # noqa: E402

CONFIGS = {"codex": ".codex/hooks.json", "claude": ".claude/settings.json",
           "cursor": ".cursor/hooks.json", "gemini": ".gemini/settings.json"}
OBSERVER = ROOT / "backend/harness_task_hooks.py"


def install(home, apps, backup, apply):
    for app in apps:
        path = home / CONFIGS[app]
        if path.is_symlink():
            raise ValueError(f"{app}: config points to another file")
        original = path.read_bytes() if path.exists() else None
        config = json.loads(original) if original is not None else {}
        if config.get("disableAllHooks") or config.get("allowManagedHooksOnly"):
            print(f"{app}: managed policy, skipped")
            continue
        hooks = config.setdefault("hooks", {})
        events = (START[app], *END[app], *REFRESH[app])
        if app in WAIT:
            events = (*events, WAIT[app])
        if app == "cursor":
            config.setdefault("version", 1)
        added = []
        for event in events:
            command = shlex.join(("/usr/bin/python3", str(OBSERVER), app, event))
            entries = hooks.setdefault(event, [])
            handlers = [item for group in entries for item in group.get("hooks", [group])]
            if any(item.get("command") == command for item in handlers):
                continue
            handler = {"command": command}
            if app == "cursor":
                entries.append(handler)
            else:
                handler.update(type="command", timeout=2)
                if app == "gemini":
                    handler["timeout"] = 2000
                entries.append({"hooks": [handler]})
            added.append(event)
        if added and apply:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            mode = 0o600
            if original is not None:
                mode = stat.S_IMODE(path.stat().st_mode)
            # The inverse change is enough to roll back and contains no settings or credentials.
            receipt = {"new_file": original is None, "added_events": added, "observer": str(OBSERVER),
                       "previous_sha256": hashlib.sha256(original).hexdigest() if original is not None else None}
            target = backup / f"{app}.json"
            target.write_text(json.dumps(receipt))
            if json.loads(target.read_text()) != receipt:
                raise OSError(f"{app}: rollback receipt verification failed")
            replacement = (json.dumps(config, indent=2, ensure_ascii=False) + "\n").encode()
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                pending = Path(stream.name)
                try:
                    stream.write(replacement)
                    stream.flush()
                    os.fchmod(stream.fileno(), mode)
                    current = path.read_bytes() if path.exists() else None
                    if current != original:
                        raise OSError(f"{app}: config changed during install")
                    pending.replace(path)
                finally:
                    pending.unlink(missing_ok=True)
            if path.read_bytes() != replacement:
                raise OSError(f"{app}: verification failed")
        print(f"{app}: {len(added)} new events" + (" installed" if apply else " (preview)"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apps", choices=CONFIGS, nargs="+")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    backup = None
    if args.apply:
        backup = Path(tempfile.mkdtemp(prefix="fleet-harness-hooks-backup."))
        print(f"Backup directory: {backup}", flush=True)
    install(Path.home(), args.apps, backup, args.apply)
