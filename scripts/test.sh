#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

COG="all"
DOCKER_IMAGE="redbot-redbot"
HERMES_REPO=""
PYTEST_ARGS=()

usage() {
  cat <<'EOF'
Usage: scripts/test.sh [options] [-- pytest_args...]

Options:
  --cog <all|hermes|fcfinance>   Cog test suite to run (default: all)
  --docker-image <name>          Docker image with Python 3.11 + Redbot (default: redbot-redbot)
  --hermes-repo <path>           Optional path to hermes-agent checkout for wire-compat tests
  -h, --help                     Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --cog)
      COG="${2:?missing value for --cog}"
      shift 2
      ;;
    --docker-image)
      DOCKER_IMAGE="${2:?missing value for --docker-image}"
      shift 2
      ;;
    --hermes-repo)
      HERMES_REPO="${2:?missing value for --hermes-repo}"
      shift 2
      ;;
    --)
      shift
      PYTEST_ARGS+=("$@")
      break
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

case "$COG" in
  all)
    TEST_PATHS=("hermes/tests" "fcfinance/tests")
    ;;
  hermes)
    TEST_PATHS=("hermes/tests")
    ;;
  fcfinance)
    TEST_PATHS=("fcfinance/tests")
    ;;
  *)
    echo "Invalid --cog value: $COG (expected: all, hermes, fcfinance)" >&2
    exit 2
    ;;
esac

if [[ -n "$HERMES_REPO" ]]; then
  if [[ ! -d "$HERMES_REPO/gateway/relay" ]]; then
    echo "Invalid --hermes-repo path: $HERMES_REPO (gateway/relay not found)" >&2
    exit 2
  fi
  echo "Running cross-repo Relay wire tests against: $HERMES_REPO"
  HERMES_PY="${HERMES_PYTHON:-}"
  if [[ -z "$HERMES_PY" ]]; then
    for candidate in \
      "${HERMES_REPO}/.venv/bin/python3" \
      "${HERMES_REPO}"/../installs/*/environments/*/venv/bin/python3; do
      if [[ -x "$candidate" ]]; then
        HERMES_PY="$candidate"
        break
      fi
    done
  fi
  if [[ -n "$HERMES_PY" ]] && "$HERMES_PY" -c "import aiohttp, websockets" >/dev/null 2>&1; then
    PY_DEPS_314="${REPO_ROOT}/.cache/py314-test-deps"
    if ! "$HERMES_PY" -c "import pytest, pytest_asyncio" >/dev/null 2>&1; then
      if [[ ! -d "$PY_DEPS_314/pytest" ]]; then
        echo "Caching pytest for Hermes Python runtime into .cache/py314-test-deps..."
        mkdir -p "$PY_DEPS_314"
        PY_BASE="$(dirname "$(readlink -f "$HERMES_PY")")/python3"
        "$PY_BASE" -m pip install --quiet --target "$PY_DEPS_314" pytest pytest-asyncio
      fi
    fi
    HERMES_DISABLE_LAZY_INSTALLS=1 PYTHONPATH="${REPO_ROOT}:${HERMES_REPO}:${PY_DEPS_314}" HERMES_AGENT_PATH="${HERMES_REPO}" \
      "$HERMES_PY" -m pytest \
      "${REPO_ROOT}/hermes/tests/test_hermes_integration.py" \
      "${REPO_ROOT}/hermes/tests/test_hermes_mcp_integration.py" \
      -v "${PYTEST_ARGS[@]}"
  elif command -v python3 >/dev/null 2>&1 && python3 -c "import pytest, websockets, ruamel.yaml" >/dev/null 2>&1; then
    PYTHONPATH="${REPO_ROOT}:${HERMES_REPO}" HERMES_AGENT_PATH="${HERMES_REPO}" \
      python3 -m pytest \
      "${REPO_ROOT}/hermes/tests/test_hermes_integration.py" \
      "${REPO_ROOT}/hermes/tests/test_hermes_mcp_integration.py" \
      -v "${PYTEST_ARGS[@]}"
  else
    echo "Error: could not find a Python runtime with hermes-agent dependencies. Set HERMES_PYTHON." >&2
    exit 1
  fi
fi

# Prefer local Python when it has Redbot and pytest installed
if command -v python3 >/dev/null 2>&1 && python3 -c "import pytest, redbot" >/dev/null 2>&1; then
  echo "Running tests with local Python: ${TEST_PATHS[*]}"
  cd "$REPO_ROOT"
  exec python3 -m pytest --import-mode=importlib "${TEST_PATHS[@]}" -v "${PYTEST_ARGS[@]}"
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "Error: neither local Redbot+pytest nor Docker is available." >&2
  exit 1
fi

if ! docker image inspect "$DOCKER_IMAGE" >/dev/null 2>&1; then
  echo "Error: Docker image '$DOCKER_IMAGE' not found." >&2
  exit 1
fi

DEPS_DIR="${REPO_ROOT}/.cache/py311-test-deps"
mkdir -p "$DEPS_DIR"

if ! docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "${REPO_ROOT}:/work" -w /work \
  -e PYTHONPATH="/work:/work/.cache/py311-test-deps" \
  "$DOCKER_IMAGE" python3 -c "import pytest, pytest_asyncio, cryptography" >/dev/null 2>&1; then
  echo "Caching Python 3.11 test dependencies into .cache/py311-test-deps..."
  docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "${REPO_ROOT}:/work" -w /work "$DOCKER_IMAGE" \
    python3 -m pip install --quiet --no-cache-dir --target /work/.cache/py311-test-deps pytest pytest-asyncio cryptography
fi

echo "Running tests in Docker image '$DOCKER_IMAGE': ${TEST_PATHS[*]}"
exec docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "${REPO_ROOT}:/work" -w /work \
  -e PYTHONPATH="/work:/work/.cache/py311-test-deps" \
  "$DOCKER_IMAGE" python3 -m pytest -o cache_dir=/tmp/pytest_cache --import-mode=importlib "${TEST_PATHS[@]}" -v "${PYTEST_ARGS[@]}"
