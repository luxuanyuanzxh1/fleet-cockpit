"""Select the local model gateway and its data directory for this service."""
from __future__ import annotations

import os
from pathlib import Path


HOST = "127.0.0.1"
MANAGED_HOME = Path.home() / ".config/fleet-cockpit"
MANAGED_MARKER = MANAGED_HOME / "model-gateway.active"
CONFIG_HOME = os.environ.get("FLEET_MODEL_GATEWAY_CONFIG_HOME") or (
    str(MANAGED_HOME) if MANAGED_MARKER.is_file() else None
)
MANAGED = bool(CONFIG_HOME)
if CONFIG_HOME and not Path(CONFIG_HOME).is_absolute():
    raise ValueError("FLEET_MODEL_GATEWAY_CONFIG_HOME must be an absolute path")
PORT = int(os.environ.get("FLEET_MODEL_GATEWAY_PORT", "3425")) if MANAGED else 3425
if not 1 <= PORT <= 65535:
    raise ValueError("FLEET_MODEL_GATEWAY_PORT must be a valid TCP port")
BASE_URL = f"http://{HOST}:{PORT}"
_bundled_binary = Path(__file__).resolve().parents[1] / "integrations/model-gateway/fleet-model-gateway"
BINARY = Path(os.environ.get("FLEET_MODEL_GATEWAY_BINARY", str(_bundled_binary))).resolve() if MANAGED else _bundled_binary


def data_directory(home: Path | None = None) -> Path:
    if CONFIG_HOME and (home is None or home == Path.home()):
        return Path(CONFIG_HOME) / "magpie"
    return (home or Path.home()) / ".config/magpie"


def command_environment() -> dict[str, str]:
    env = {**os.environ, "NO_COLOR": "1"}
    if CONFIG_HOME:
        env.update(XDG_CONFIG_HOME=CONFIG_HOME, MAGPIE_ADDR=f"{HOST}:{PORT}",
                   MAGPIE_NO_INSTALL="1", MAGPIE_NO_STATS="1")
    return env
