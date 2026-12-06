#!/usr/bin/env bash
# Update the local Hermes `papergraph-research` skill to a pinned Git commit.
#
# Usage:
#   ./hermes-MCP/scripts/update_skill.sh                  # defaults to pinned commit 2e9fa9d
#   ./hermes-MCP/scripts/update_skill.sh main             # fetch latest from main
#   ./hermes-MCP/scripts/update_skill.sh --local          # copy from this repository's skills/ dir
#
# Environment overrides:
#   HERMES_HOME    Path to Hermes config directory (default: ~/.hermes)
#   PGIS_REPO      GitHub owner/repo (default: danindiana/papergraph-intelligence)

set -euo pipefail

HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
PGIS_REPO="${PGIS_REPO:-danindiana/papergraph-intelligence}"
DEFAULT_REF="2e9fa9d"
REF="${1:-$DEFAULT_REF}"

SKILL_DIR="${HERMES_HOME}/skills/research/papergraph-research"
SKILL_PATH="${SKILL_DIR}/SKILL.md"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCAL_SKILL="${SCRIPT_DIR}/../../skills/papergraph-research/SKILL.md"

mkdir -p "${SKILL_DIR}"

if [[ "${REF}" == "--local" ]]; then
  if [[ ! -f "${LOCAL_SKILL}" ]]; then
    echo "ERROR: Local skill not found at ${LOCAL_SKILL}" >&2
    exit 1
  fi
  cp "${LOCAL_SKILL}" "${SKILL_PATH}"
  echo "[ok] Copied local skill -> ${SKILL_PATH}"
else
  URL="https://raw.githubusercontent.com/${PGIS_REPO}/${REF}/skills/papergraph-research/SKILL.md"
  TMP_FILE="$(mktemp "${SKILL_DIR}/.SKILL.md.XXXXXX")"
  trap 'rm -f "${TMP_FILE}"' EXIT
  echo "[..] Downloading ${URL}"
  curl -fsSL "${URL}" -o "${TMP_FILE}"
  mv "${TMP_FILE}" "${SKILL_PATH}"
  trap - EXIT
  echo "[ok] Installed skill (${REF}) -> ${SKILL_PATH}"
fi

if command -v sha256sum >/dev/null 2>&1; then
  echo "[info] sha256: $(sha256sum "${SKILL_PATH}" | awk '{print $1}')"
fi
echo "[info] lines:  $(wc -l < "${SKILL_PATH}")"
grep -E '^(name|version):' "${SKILL_PATH}" || true

if command -v hermes >/dev/null 2>&1; then
  echo "[..] Checking Hermes skill discovery..."
  hermes skills list 2>&1 | grep -i -C 1 papergraph || true
else
  echo "[warn] 'hermes' CLI not found on PATH; skipping 'hermes skills list'."
fi
