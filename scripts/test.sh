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
  # Find Python with websockets + pytest in local Python or Docker fallback
  if python3 -c "import pytest, websockets" >/dev/null 2>&1; then
    PYTHONPATH="${REPO_ROOT}:${HERMES_REPO}" HERMES_AGENT_PATH="${HERMES_REPO}" \
      python3 -m pytest "${REPO_ROOT}/hermes/tests/test_hermes_integration.py" -v "${PYTEST_ARGS[@]}"
  else
    DOCKER_PY_DEPS="${REPO_ROOT}/.cache/py311-test-deps"
    mkdir -p "$DOCKER_PY_DEPS"
    if ! docker run --rm -v "${REPO_ROOT}:/work" -v "${HERMES_REPO}:/hermes-agent:ro" -w /work \
      -e PYTHONPATH="/work:/hermes-agent:/work/.cache/py311-test-deps" \
      -e HERMES_AGENT_PATH="/hermes-agent" \
      "$DOCKER_IMAGE" python3 -c "import pytest, websockets" >/dev/null 2>&1; then
      echo "Installing test deps (pytest, pytest-asyncio, websockets, cryptography) into .cache/py311-test-deps..."
      docker run --rm -v "${REPO_ROOT}:/work" -w /work "$DOCKER_IMAGE" \
        python3 -m pip install --quiet --target /work/.cache/py311-test-deps pytest pytest-asyncio websockets cryptography
    fi
    docker run --rm -v "${REPO_ROOT}:/work" -v "${HERMES_REPO}:/hermes-agent:ro" -w /work \
      -e PYTHONPATH="/work:/hermes-agent:/work/.cache/py311-test-deps" \
      -e HERMES_AGENT_PATH="/hermes-agent" \
      "$DOCKER_IMAGE" python3 -m pytest "hermes/tests/test_hermes_integration.py" -v "${PYTEST_ARGS[@]}"
  fi
fi

# Prefer local Python when it has Redbot and pytest installed
if command -v python3 >/dev/null 2>&1 && python3 -c "import pytest, redbot" >/dev/null 2>&1; then
  echo "Running tests with local Python: ${TEST_PATHS[*]}"
  cd "$REPO_ROOT"
  exec python3 -m pytest "${TEST_PATHS[@]}" -v "${PYTEST_ARGS[@]}"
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

if ! docker run --rm -v "${REPO_ROOT}:/work" -w /work \
  -e PYTHONPATH="/work:/work/.cache/py311-test-deps" \
  "$DOCKER_IMAGE" python3 -c "import pytest, pytest_asyncio, cryptography" >/dev/null 2>&1; then
  echo "Caching Python 3.11 test dependencies into .cache/py311-test-deps..."
  docker run --rm -v "${REPO_ROOT}:/work" -w /work "$DOCKER_IMAGE" \
    python3 -m pip install --quiet --target /work/.cache/py311-test-deps pytest pytest-asyncio cryptography
fi

echo "Running tests in Docker image '$DOCKER_IMAGE': ${TEST_PATHS[*]}"
exec docker run --rm -v "${REPO_ROOT}:/work" -w /work \
  -e PYTHONPATH="/work:/work/.cache/py311-test-deps" \
  "$DOCKER_IMAGE" python3 -m pytest "${TEST_PATHS[@]}" -v "${PYTEST_ARGS[@]}"
