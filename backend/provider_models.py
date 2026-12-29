"""Read exact model IDs and endpoint identities from the installed client formats."""
from __future__ import annotations

import json
import re
import sqlite3
import tomllib
from contextlib import closing
from urllib.parse import urlsplit


def object_doc(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def endpoint_default(cfg):
    env = object_doc(cfg.get("env"))
    toml = {}
    if isinstance(cfg.get("config"), str):
        try:
            toml = tomllib.loads(cfg["config"])
        except ValueError:
            pass
    selected = object_doc(object_doc(toml.get("model_providers")).get(toml.get("model_provider")))
    base = next((x for x in (env.get("GOOGLE_GEMINI_BASE_URL"), env.get("ANTHROPIC_BASE_URL"),
                             env.get("OPENAI_BASE_URL"), selected.get("base_url"), cfg.get("base_url"),
                             cfg.get("baseUrl"), cfg.get("baseURL"), cfg.get("url"),
                             object_doc(cfg.get("options")).get("baseURL")) if isinstance(x, str) and x), "")
    model = next((x for x in (env.get("GEMINI_MODEL"), env.get("GOOGLE_GEMINI_MODEL"),
                              env.get("ANTHROPIC_MODEL"), env.get("OPENAI_MODEL"), toml.get("model"),
                              cfg.get("model"), cfg.get("default_model"), cfg.get("primary_model"))
                  if isinstance(x, str) and x), "")
    return base.strip(), model.strip()


def configured_models(cfg, meta=None):
    ids = [endpoint_default(cfg)[1]]
    env = object_doc(cfg.get("env"))
    ids.extend(value for key, value in env.items()
               if re.fullmatch(r"(?:ANTHROPIC|GOOGLE_GEMINI|GEMINI|OPENAI)_[A-Z_]*MODEL", key))
    for entries in (cfg.get("models"), object_doc(cfg.get("modelCatalog")).get("models"),
                    object_doc(meta).get("stackModels")):
        if isinstance(entries, dict):
            ids.extend(row.get("id") or key if isinstance(row, dict) else key for key, row in entries.items())
        elif isinstance(entries, list):
            ids.extend(row.get("model") or row.get("id") if isinstance(row, dict) else row for row in entries)
    return list(dict.fromkeys(v for v in ids if isinstance(v, str)
                              and re.fullmatch(r"[A-Za-z0-9][\w.:/@+()-]{0,155}", v)
                              and not re.match(r"(?i)(sk-|ghp_|xox[bp]-|AIza)", v)))


def endpoint_identity(value):
    """Group only the same origin and service prefix across wire protocols."""
    try:
        u = urlsplit(value)
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password or u.query or u.fragment:
            return None
        path = re.sub(
            r"/(?:v1(?:beta)?(?:/(?:chat/completions|messages|responses|models))?)$",
            "",
            u.path.rstrip("/"),
        )
        return u.scheme, u.hostname.lower(), u.port or (443 if u.scheme == "https" else 80), path
    except ValueError:
        return None


def models_at_endpoint(db_path, provider, endpoint):
    wanted = endpoint_identity(endpoint)
    if not wanted:
        return []
    ids = set()
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        for raw, meta in db.execute("SELECT settings_config,meta FROM providers WHERE id=?", (provider,)):
            cfg = object_doc(raw)
            if endpoint_identity(endpoint_default(cfg)[0]) == wanted:
                ids.update(configured_models(cfg, meta))
    return sorted(ids)
