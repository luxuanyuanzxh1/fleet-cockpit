"""Load optional sibling-project integrations without blocking clean startup."""
from __future__ import annotations

import copy
import importlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping


class UnavailableModule:
    """Return explicit receipts for optional integrations that are not installed."""

    available = False

    def __init__(self, name: str, error: Exception, defaults: Mapping[str, Any] | None = None):
        self.__name__ = name
        self.error_type = type(error).__name__
        self.reason = str(error)[:240]
        self._defaults = dict(defaults or {})

    def __getattr__(self, attr: str) -> Any:
        if attr in self._defaults:
            return copy.deepcopy(self._defaults[attr])

        def unavailable(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {
                "ok": False,
                "reason": "external_dependency_unavailable",
                "dependency": self.__name__,
                "error_type": self.error_type,
            }

        return unavailable


def optional_module(name: str, *, defaults: Mapping[str, Any] | None = None) -> Any:
    try:
        return importlib.import_module(name)
    except Exception as exc:
        return UnavailableModule(name, exc, defaults)


def dependency_available(module: Any) -> bool:
    return bool(getattr(module, "available", True))


def unavailable_receipt(dependency: str) -> dict[str, Any]:
    return {
        "ok": False,
        "reason": "external_dependency_unavailable",
        "dependency": dependency,
    }


def ledger_defaults(home: Path) -> dict[str, Any]:
    return {
        "CATEGORY_RULES": [],
        "DEFAULT_DB": home / "Library/Application Support/DualMacLedger/ledger.sqlite3",
        "cl": SimpleNamespace(
            today_str=lambda: "",
            get_km_dir=lambda _name: home / "Documents",
        ),
    }
