import fcntl
import hashlib
import json
import os
import pathlib
import re
import tempfile


def ensure_gemini_catalog_policy(home: pathlib.Path) -> int:
    directory = home / ".codex"
    config = directory / "config.toml"
    if not config.is_file():
        return 0
    target = directory / "cc-switch-model-catalog.json"
    top_level = re.split(r"(?m)^\s*\[", config.read_text(encoding="utf-8"), maxsplit=1)[0]
    catalog_match = re.search(r'(?m)^model_catalog_json[ \t]*=[ \t]*("(?:[^"\\]|\\.)*")', top_level)
    if catalog_match is None or pathlib.Path(json.loads(catalog_match[1])).expanduser().resolve() != target.resolve():
        return 0
    with (directory / ".fleet-catalog-policy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        original = target.read_bytes()
        document = json.loads(original)
        changed = 0
        for model in document["models"]:
            slug = model.get("slug", "")
            if re.fullmatch(r"ccs-gemini(?:-\d+)?/.+", slug) and model.get("comp_hash"):
                # CC Switch's third-party catalogue cannot attest to upstream compatibility.
                # Missing hashes preserve normal token-limit compaction.
                del model["comp_hash"]
                changed += 1
        if not changed:
            return 0
        backup_dir = home / "Library/Application Support/DualMacAgents/catalog-policy-backups"
        backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        digest = hashlib.sha256(original).hexdigest()[:16]
        backup = backup_dir / f"cc-switch-model-catalog.{digest}.json"
        if not backup.exists():
            with backup.open("xb") as output:
                backup.chmod(0o600)
                output.write(original)
        if backup.read_bytes() != original:
            raise OSError("catalogue backup verification failed")
        pending = json.dumps(document, indent=2, ensure_ascii=False).encode() + b"\n"
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".codex-catalog-", delete=False) as output:
            stage = pathlib.Path(output.name)
            output.write(pending)
        try:
            if target.read_bytes() != original:
                raise BlockingIOError("catalogue was refreshed concurrently")
            os.replace(stage, target)
        finally:
            stage.unlink(missing_ok=True)
        return changed
