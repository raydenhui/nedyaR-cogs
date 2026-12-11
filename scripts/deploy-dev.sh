#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

COG=""
CONTAINER=""
TARGET=""
CONTAINER_COGS_PATH="/data/NCA_Bot/cogs/CogManager/cogs"
WHAT_IF=false

usage() {
  cat <<'EOF'
Usage: scripts/deploy-dev.sh --cog <name> (--container <name> | --target <dir>) [options]

Options:
  --cog <name>                  Cog directory in this repo (e.g. hermes, fcfinance)
  --container <name>            Running Redbot Docker container name
  --container-cogs-path <path>  CogManager cogs directory inside container (default: /data/NCA_Bot/cogs/CogManager/cogs)
  --target <dir>                Local CogManager cogs directory on host
  --what-if, --dry-run          Print planned deployment actions without modifying files
  -h, --help                    Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --cog)
      COG="${2:?missing value for --cog}"
      shift 2
      ;;
    --container)
      CONTAINER="${2:?missing value for --container}"
      shift 2
      ;;
    --container-cogs-path)
      CONTAINER_COGS_PATH="${2:?missing value for --container-cogs-path}"
      shift 2
      ;;
    --target)
      TARGET="${2:?missing value for --target}"
      shift 2
      ;;
    --what-if|--dry-run)
      WHAT_IF=true
      shift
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

if [[ -z "$COG" ]]; then
  echo "Error: --cog is required." >&2
  usage >&2
  exit 2
fi

SRC_DIR="${REPO_ROOT}/${COG}"
if [[ ! -d "$SRC_DIR" ]]; then
  echo "Error: cog directory not found: $SRC_DIR" >&2
  exit 2
fi

if [[ -n "$CONTAINER" && -n "$TARGET" ]]; then
  echo "Error: specify only one of --container or --target." >&2
  exit 2
fi

if [[ -z "$CONTAINER" && -z "$TARGET" ]]; then
  echo "Error: specify either --container or --target." >&2
  exit 2
fi

STAGING_DIR="$(mktemp -d)"
trap 'rm -rf "$STAGING_DIR"' EXIT

# Copy cog files without tests or Python bytecode caches
tar -C "$SRC_DIR" \
  --exclude='tests' \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='*.pyo' \
  --exclude='.pytest_cache' \
  -cf - . | tar -C "$STAGING_DIR" -xf -

if [[ -n "$TARGET" ]]; then
  DEST_DIR="${TARGET}/${COG}"
  echo "Deploying cog '${COG}' from ${SRC_DIR} -> ${DEST_DIR}"
  if [[ "$WHAT_IF" == true ]]; then
    echo "[WhatIf] Would replace ${DEST_DIR} with staged cog files"
    find "$STAGING_DIR" -type f | sort
    exit 0
  fi
  mkdir -p "$DEST_DIR"
  find "$DEST_DIR" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
  cp -a "${STAGING_DIR}/." "${DEST_DIR}/"
  echo "Deployed '${COG}' to ${DEST_DIR}. Reload in Discord with: [p]reload ${COG}"
  exit 0
fi

DEST_PATH="${CONTAINER_COGS_PATH}/${COG}"
echo "Deploying cog '${COG}' from ${SRC_DIR} -> container '${CONTAINER}:${DEST_PATH}'"
if [[ "$WHAT_IF" == true ]]; then
  echo "[WhatIf] Would copy staged files to ${CONTAINER}:${DEST_PATH}"
  find "$STAGING_DIR" -type f | sort
  exit 0
fi

if ! docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null | grep -qx 'true'; then
  echo "Error: Docker container '${CONTAINER}' is not running." >&2
  exit 1
fi

docker exec "$CONTAINER" rm -rf "$DEST_PATH"
docker exec "$CONTAINER" mkdir -p "$DEST_PATH"
tar -C "$STAGING_DIR" -cf - . | docker exec -i "$CONTAINER" tar -C "$DEST_PATH" -xf -

echo "Deployed '${COG}' to ${CONTAINER}:${DEST_PATH}."
echo "Next in Discord: [p]reload ${COG} (or [p]load ${COG} if not yet loaded)"
