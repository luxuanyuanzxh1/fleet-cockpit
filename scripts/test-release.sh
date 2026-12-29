#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

step() {
  printf '\n== %s ==\n' "$1"
}

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 is required" >&2
  exit 2
fi
if ! command -v node >/dev/null 2>&1; then
  echo "Node.js 22+ is required" >&2
  exit 2
fi
if ! python3 -c 'import pytest' >/dev/null 2>&1; then
  echo "Missing Python test dependencies. Run: python3 -m pip install -r requirements-dev.txt" >&2
  exit 2
fi
if python3 -m ruff --version >/dev/null 2>&1; then
  RUFF=(python3 -m ruff)
elif command -v ruff >/dev/null 2>&1; then
  RUFF=(ruff)
else
  echo "Missing Ruff. Run: python3 -m pip install -r requirements-dev.txt" >&2
  exit 2
fi
if python3 -m mypy --version >/dev/null 2>&1; then
  MYPY=(python3 -m mypy)
elif command -v mypy >/dev/null 2>&1; then
  MYPY=(mypy)
else
  echo "Missing mypy. Run: python3 -m pip install -r requirements-dev.txt" >&2
  exit 2
fi
if ! node -e "require('playwright')" >/dev/null 2>&1; then
  echo "Missing browser test dependencies. Run: PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm ci" >&2
  exit 2
fi

step "Python and JavaScript syntax"
python3 -m py_compile backend/*.py tests/test_*.py scripts/*.py
while IFS= read -r -d '' file; do
  node --check "$file"
done < <(find frontend tests scripts -type f \( -name '*.js' -o -name '*.cjs' -o -name '*.mjs' \) -print0)

step "Python static analysis"
"${RUFF[@]}" check --no-respect-gitignore backend tests scripts

step "Python type checks"
"${MYPY[@]}" backend
"${MYPY[@]}" backend/optional_dependencies.py backend/provider_models.py \
  backend/workspace_routes.py backend/proxy_request_logger.py backend/mini_fan_client.py \
  backend/v2_runtime.py backend/v2_operations.py backend/hardware_history.py \
  backend/gateway_proxy_engine.py backend/dual_mac_self_heal.py backend/backend_contracts.py

step "Python regression"
python3 -m pytest tests/test_*.py -q --tb=line \
  -W error::pytest.PytestUnhandledThreadExceptionWarning

if [[ "$(uname -s)" == Darwin && -x /usr/bin/python3 ]]; then
  step "Workbench sampler under the LaunchAgent interpreter"
  /usr/bin/python3 -B -m unittest discover -s tests -p test_workbench_status.py
fi

step "POST dispatch and HTTP safety"
python3 -IB tests/check_post_dispatch.py

step "Node behavior contracts"
node --test tests/test_web_action_contracts.cjs tests/test_popover_actions.cjs \
  tests/test_device_log_drawer.cjs tests/check_button_responsiveness.cjs \
  tests/check_desktop_routes.cjs tests/test_route_baseline.cjs \
  tests/test_v2_frontend.cjs tests/test_v2_navigation.cjs tests/test_v2_ops_frontend.cjs \
  tests/test_cockpit_curation.cjs

step "Playwright desktop and mobile routes"
DESKTOP_ROUTE_BROWSER=1 FLEET_PLAYWRIGHT_MODULE=playwright node --test tests/check_desktop_routes.cjs tests/check_button_responsiveness.cjs \
  tests/test_cockpit_curation.cjs

step "Live read routes and health"
python3 -I -B tests/check_read_routes.py
curl --noproxy '*' -fsS --max-time 5 http://127.0.0.1:20002/api/health
printf '\n'

step "Node dependency audit"
npm audit --audit-level=high

printf '\nAll release checks passed.\n'
