#!/usr/bin/env bash
# Update the local Hermes `papergraph-research` skill to a pinned Git commit
# with mandatory SHA-256 integrity verification before installation.
#
# Usage:
#   ./hermes-MCP/scripts/update_skill.sh                         # pinned default (0643b2d)
#   ./hermes-MCP/scripts/update_skill.sh --local                 # copy from this repo's skills/ dir
#   ./hermes-MCP/scripts/update_skill.sh <ref> --sha256 <hex>    # verified custom ref
#   ALLOW_UNVERIFIED=1 ./hermes-MCP/scripts/update_skill.sh main # explicit opt-out for moving ref
#
# Options:
#   --local             Install from this repository's local skills/papergraph-research/SKILL.md
#   --sha256 HEX        Expected SHA-256 hex digest (required for non-default remote refs)
#   --allow-unverified  Allow installing an unverified remote ref (equivalent to ALLOW_UNVERIFIED=1)
#   --hermes-home DIR   Path to Hermes config directory (default: ~/.hermes)
#   --dry-run           Verify and show what would change without modifying files
#   -h, --help          Show this help text
#
# Environment overrides:
#   HERMES_HOME         Path to Hermes config directory (default: ~/.hermes)
#   PGIS_REPO           GitHub owner/repo (default: danindiana/papergraph-intelligence)
#   EXPECT_SHA256       Expected SHA-256 digest (overridden by --sha256)
#   ALLOW_UNVERIFIED    Set to 1 to bypass checksum enforcement on non-default remote refs

set -euo pipefail

# BEGIN SKILL PIN (managed by `make -C hermes-MCP pin`)
DEFAULT_REF="0643b2d"
DEFAULT_VERSION="0.3.2"
DEFAULT_SHA256="93a4f0333c791913363c6137a4b37f686cfc18b19d038f06b0deaabbedadca5d"
DEFAULT_LINES="85"
# END SKILL PIN

HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
PGIS_REPO="${PGIS_REPO:-danindiana/papergraph-intelligence}"
EXPECT_SHA256="${EXPECT_SHA256:-}"
ALLOW_UNVERIFIED="${ALLOW_UNVERIFIED:-0}"
REF=""
USE_LOCAL=0
DRY_RUN=0

usage() {
  sed -n '2,${/^#/!q;s/^# \{0,1\}//p;}' "$0"
}

need_val() {
  if [[ $# -lt 2 || -z "${2:-}" ]]; then
    echo "ERROR: $1 requires a value" >&2
    exit 2
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --local)
      USE_LOCAL=1
      shift
      ;;
    --sha256)
      need_val "$@"
      EXPECT_SHA256="$2"
      shift 2
      ;;
    --allow-unverified)
      ALLOW_UNVERIFIED=1
      shift
      ;;
    --hermes-home)
      need_val "$@"
      HERMES_HOME="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    -*)
      echo "ERROR: Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
    *)
      if [[ -n "${REF}" ]]; then
        echo "ERROR: Unexpected extra positional argument: $1" >&2
        exit 2
      fi
      REF="$1"
      shift
      ;;
  esac
done

if [[ "${USE_LOCAL}" -eq 0 && -z "${REF}" ]]; then
  REF="${DEFAULT_REF}"
fi

# Validate git ref before touching the filesystem (B2)
if [[ "${USE_LOCAL}" -eq 0 ]]; then
  if [[ ! "${REF}" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] || [[ "${REF}" == *".."* ]]; then
    echo "ERROR: invalid git ref '${REF}'" >&2
    exit 2
  fi
fi

# Validate expected SHA-256 format if supplied
if [[ -n "${EXPECT_SHA256}" && ! "${EXPECT_SHA256}" =~ ^[0-9a-fA-F]{64}$ ]]; then
  echo "ERROR: invalid SHA-256 digest '${EXPECT_SHA256}' (expected 64 hex chars)" >&2
  exit 2
fi
EXPECT_SHA256="${EXPECT_SHA256,,}"

# Default to pinned digest when fetching DEFAULT_REF
if [[ "${USE_LOCAL}" -eq 0 && "${REF}" == "${DEFAULT_REF}" && -z "${EXPECT_SHA256}" ]]; then
  EXPECT_SHA256="${DEFAULT_SHA256}"
fi

for bin in sha256sum install; do
  if ! command -v "${bin}" >/dev/null 2>&1; then
    echo "ERROR: required command not found: ${bin}" >&2
    exit 1
  fi
done
if [[ "${USE_LOCAL}" -eq 0 ]] && ! command -v curl >/dev/null 2>&1; then
  echo "ERROR: required command not found: curl" >&2
  exit 1
fi

SKILL_DIR="${HERMES_HOME}/skills/research/papergraph-research"
SKILL_PATH="${SKILL_DIR}/SKILL.md"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCAL_SKILL="${SCRIPT_DIR}/../../skills/papergraph-research/SKILL.md"

TMP_FILE="$(mktemp "${TMPDIR:-/tmp}/.papergraph-skill.XXXXXX")"
trap 'rm -f "${TMP_FILE}"' EXIT

if [[ "${USE_LOCAL}" -eq 1 ]]; then
  if [[ ! -f "${LOCAL_SKILL}" ]]; then
    echo "ERROR: Local skill not found at ${LOCAL_SKILL}" >&2
    exit 1
  fi
  cp "${LOCAL_SKILL}" "${TMP_FILE}"
  SOURCE_DESC="local (${LOCAL_SKILL})"
else
  URL="https://raw.githubusercontent.com/${PGIS_REPO}/${REF}/skills/papergraph-research/SKILL.md"
  echo "[..] Downloading ${URL}"
  curl -fsSL --proto '=https' --tlsv1.2 --connect-timeout 10 "${URL}" -o "${TMP_FILE}"
  SOURCE_DESC="remote ref ${REF}"
fi

# Structural sanity checks before any install (B1)
if [[ ! -s "${TMP_FILE}" ]]; then
  echo "ERROR: candidate SKILL.md is empty (${SOURCE_DESC})" >&2
  exit 1
fi
if ! head -n 1 "${TMP_FILE}" | grep -qx -- '---'; then
  echo "ERROR: candidate SKILL.md has no YAML frontmatter (${SOURCE_DESC})" >&2
  exit 1
fi

GOT_SHA256="$(sha256sum "${TMP_FILE}" | awk '{print $1}')"

if [[ -n "${EXPECT_SHA256}" ]]; then
  if [[ "${GOT_SHA256}" != "${EXPECT_SHA256}" ]]; then
    echo "ERROR: SKILL.md checksum mismatch for ${SOURCE_DESC}" >&2
    echo "  expected: ${EXPECT_SHA256}" >&2
    echo "  got:      ${GOT_SHA256}" >&2
    echo "Refusing to install an unverified agent policy file." >&2
    exit 1
  fi
  echo "[ok] sha256 verified: ${GOT_SHA256}"
elif [[ "${USE_LOCAL}" -eq 0 && "${ALLOW_UNVERIFIED}" != "1" ]]; then
  echo "ERROR: no expected SHA-256 digest for remote ref '${REF}'." >&2
  echo "Pass --sha256 <digest> (or EXPECT_SHA256=<digest>), or set ALLOW_UNVERIFIED=1 / --allow-unverified." >&2
  exit 1
elif [[ "${USE_LOCAL}" -eq 0 ]]; then
  echo "WARN: installing unverified remote SKILL.md (${REF}) because ALLOW_UNVERIFIED=1" >&2
elif [[ "${GOT_SHA256}" != "${DEFAULT_SHA256}" ]]; then
  echo "WARN: local SKILL.md digest (${GOT_SHA256}) differs from pinned digest (${DEFAULT_SHA256}); run 'make -C hermes-MCP pin' if intentional." >&2
fi

if [[ "${DRY_RUN}" -eq 1 ]]; then
  echo "[dry-run] Would install ${SOURCE_DESC} (sha256=${GOT_SHA256}) -> ${SKILL_PATH} (mode 0644)"
  exit 0
fi

# Defer directory creation until candidate is fetched and verified (B2)
mkdir -p "${SKILL_DIR}"

if [[ -f "${SKILL_PATH}" ]] && cmp -s "${TMP_FILE}" "${SKILL_PATH}"; then
  chmod 0644 "${SKILL_PATH}"
  echo "[ok] Skill already up to date -> ${SKILL_PATH} (no change)"
else
  if [[ -f "${SKILL_PATH}" ]]; then
    BACKUP="${SKILL_PATH}.bak-$(date +%s)"
    cp -p "${SKILL_PATH}" "${BACKUP}"
    echo "[ok] Backed up previous skill -> ${BACKUP}"
  fi
  install -m 0644 "${TMP_FILE}" "${SKILL_PATH}"
  echo "[ok] Installed skill (${SOURCE_DESC}) -> ${SKILL_PATH} (mode 0644)"
fi

echo "[info] sha256:  ${GOT_SHA256}"
echo "[info] lines:   $(wc -l < "${SKILL_PATH}") (pinned default: ${DEFAULT_LINES})"
echo "[info] default: v${DEFAULT_VERSION} @ ${DEFAULT_REF}"
grep -E '^(name|version):' "${SKILL_PATH}" || true

if command -v hermes >/dev/null 2>&1; then
  echo "[..] Checking Hermes skill discovery..."
  hermes skills list 2>&1 | grep -i -C 1 papergraph || true
else
  echo "[warn] 'hermes' CLI not found on PATH; skipping 'hermes skills list'."
fi
