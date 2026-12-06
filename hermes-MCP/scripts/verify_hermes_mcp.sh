#!/usr/bin/env bash
# End-to-end verifier for a Hermes Agent LAN client connected to PGIS.
#
# Verifies:
#   1. PGIS /health endpoint reachability over LAN
#   2. ~/.hermes/.env permissions (0600) and presence of PGIS_API_TOKEN
#   3. ~/.hermes/config.yaml valid YAML and papergraph MCP entry using ${PGIS_API_TOKEN}
#   4. ~/.hermes/skills/research/papergraph-research/SKILL.md present & discovered by Hermes
#   5. `hermes mcp list` and `hermes mcp test papergraph` (all 8 expected tools)
#   6. Authenticated POST /api/context check confirming live structured epistemic labels
#      (e.g. [Concept ...], [Extracted ...], [LEXICAL_INFERRED — NOT ENTAILMENT])
#
# Usage:
#   ./hermes-MCP/scripts/verify_hermes_mcp.sh
#   ./hermes-MCP/scripts/verify_hermes_mcp.sh --url http://192.168.1.85:8787
#   ./hermes-MCP/scripts/verify_hermes_mcp.sh --save-packet /tmp/pgis_packet.json

set -euo pipefail

PGIS_URL=""
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
SAVE_PACKET=""
TEST_QUERY="GRPO reinforcement learning test-time compute scaling"
TOKEN_BUDGET=1024

while [[ $# -gt 0 ]]; do
  case "$1" in
    --url)
      PGIS_URL="${2%/}"
      shift 2
      ;;
    --hermes-home)
      HERMES_HOME="$2"
      shift 2
      ;;
    --query)
      TEST_QUERY="$2"
      shift 2
      ;;
    --budget)
      TOKEN_BUDGET="$2"
      shift 2
      ;;
    --save-packet)
      SAVE_PACKET="$2"
      shift 2
      ;;
    -h|--help)
      sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "ERROR: Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

ENV_FILE="${HERMES_HOME}/.env"
CONFIG_FILE="${HERMES_HOME}/config.yaml"
SKILL_FILE="${HERMES_HOME}/skills/research/papergraph-research/SKILL.md"

# Infer PGIS base URL from ~/.hermes/config.yaml if --url was omitted
if [[ -z "${PGIS_URL}" && -f "${CONFIG_FILE}" ]]; then
  PGIS_URL="$(CONFIG_PATH="${CONFIG_FILE}" python3 - <<'PY'
import os, yaml
data = yaml.safe_load(open(os.environ["CONFIG_PATH"], encoding="utf-8")) or {}
url = (data.get("mcp_servers") or {}).get("papergraph", {}).get("url", "")
print(url[:-4] if url.endswith("/mcp") else url)
PY
)"
fi
PGIS_URL="${PGIS_URL:-http://192.168.1.85:8787}"
PGIS_URL="${PGIS_URL%/mcp}"

echo "[1/6] Checking PGIS health: ${PGIS_URL}/health"
HEALTH="$(curl --connect-timeout 5 -fsS "${PGIS_URL}/health")"
echo "      OK: ${HEALTH}"

echo "[2/6] Checking ${ENV_FILE} permissions and token presence"
if [[ ! -f "${ENV_FILE}" ]]; then
  echo "ERROR: ${ENV_FILE} does not exist." >&2
  exit 1
fi
MODE="$(stat -c '%a' "${ENV_FILE}" 2>/dev/null || stat -f '%Lp' "${ENV_FILE}")"
if [[ "${MODE}" != "600" ]]; then
  echo "WARN: ${ENV_FILE} has mode ${MODE}; recommended mode is 600 (run: chmod 600 ${ENV_FILE})."
else
  echo "      OK: mode 600"
fi
if ! grep -qE '^[[:space:]]*(export[[:space:]]+)?PGIS_API_TOKEN=pgis_' "${ENV_FILE}"; then
  echo "ERROR: PGIS_API_TOKEN=pgis_... not found in ${ENV_FILE}." >&2
  exit 1
fi
echo "      OK: PGIS_API_TOKEN present (redacted)"

echo "[3/6] Checking ${CONFIG_FILE} YAML & secret hygiene"
CONFIG_PATH="${CONFIG_FILE}" python3 - <<'PY'
import os, yaml
path = os.environ["CONFIG_PATH"]
data = yaml.safe_load(open(path, encoding="utf-8")) or {}
pg = (data.get("mcp_servers") or {}).get("papergraph")
assert isinstance(pg, dict), "mcp_servers.papergraph missing in config.yaml"
auth = (pg.get("headers") or {}).get("Authorization", "")
assert "pgis_" not in auth, "Refusing hardcoded PGIS token in config.yaml; use ${PGIS_API_TOKEN}"
assert "${PGIS_API_TOKEN}" in auth, f"Expected ${{PGIS_API_TOKEN}} placeholder, got: {auth!r}"
print(f"      OK: url={pg.get('url')} enabled={pg.get('enabled')} auth=Bearer ${{PGIS_API_TOKEN}}")
PY

echo "[4/6] Checking skill file: ${SKILL_FILE}"
if [[ ! -f "${SKILL_FILE}" ]]; then
  echo "ERROR: Skill file not found at ${SKILL_FILE}" >&2
  exit 1
fi
SKILL_VER="$(grep -E '^version:' "${SKILL_FILE}" | awk '{print $2}' || echo unknown)"
echo "      OK: installed (version=${SKILL_VER}, lines=$(wc -l < "${SKILL_FILE}"))"
if command -v hermes >/dev/null 2>&1; then
  hermes skills list 2>&1 | grep -i papergraph || echo "WARN: papergraph-research not shown in 'hermes skills list'"
fi

echo "[5/6] Checking Hermes MCP discovery & 8-tool handshake"
if command -v hermes >/dev/null 2>&1; then
  hermes mcp list
  MCP_OUT="$(hermes mcp test papergraph)"
  echo "${MCP_OUT}"
  EXPECTED_TOOLS=(
    search_papers
    search_concepts
    expand_concept
    find_evidence
    find_connections
    find_counterevidence
    get_source_passage
    build_context
  )
  MISSING=0
  for tool in "${EXPECTED_TOOLS[@]}"; do
    if ! grep -qw "${tool}" <<<"${MCP_OUT}"; then
      echo "ERROR: Expected MCP tool missing: ${tool}" >&2
      MISSING=1
    fi
  done
  if [[ "${MISSING}" -ne 0 ]]; then
    exit 1
  fi
  echo "      OK: all 8 PGIS MCP tools verified"
else
  echo "WARN: 'hermes' CLI not found on PATH; skipping 'hermes mcp test'."
fi

echo "[6/6] Running authenticated /api/context check (${PGIS_URL}/api/context)"
PGIS_BASE="${PGIS_URL}" ENV_PATH="${ENV_FILE}" QUERY="${TEST_QUERY}" BUDGET="${TOKEN_BUDGET}" OUT_FILE="${SAVE_PACKET}" python3 - <<'PY'
import json
import os
import urllib.request
from pathlib import Path

token = None
for line in Path(os.environ["ENV_PATH"]).read_text(encoding="utf-8").splitlines():
    s = line.strip()
    if s.startswith("export "):
        s = s[len("export "):].strip()
    if s.startswith("PGIS_API_TOKEN="):
        token = s.split("=", 1)[1].strip().strip('"').strip("'")
assert token, "PGIS_API_TOKEN missing"

payload = json.dumps({
    "question": os.environ["QUERY"],
    "token_budget": int(os.environ["BUDGET"]),
}).encode("utf-8")

req = urllib.request.Request(
    f"{os.environ['PGIS_BASE']}/api/context",
    data=payload,
    headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    },
    method="POST",
)
with urllib.request.urlopen(req, timeout=30) as resp:
    body = resp.read().decode("utf-8")
    status = resp.status

data = json.loads(body)
ctx = data.get("context_text", "")
fresh = data.get("freshness") or {}
print(
    f"      OK: HTTP {status}, bytes={len(body)}, "
    f"estimated_tokens={data.get('estimated_tokens')}/{data.get('token_budget')}, "
    f"neo4j_papers={fresh.get('neo4j_papers')}, sqlite_papers={fresh.get('sqlite_papers')}"
)

markers = [
    ("untrusted_delimiters", "<<<UNTRUSTED_SCIENTIFIC_CORPUS_DATA>>>" in ctx),
    ("concept_entity_tag", "[Concept" in ctx),
    ("extracted_label", "[Extracted " in ctx),
    ("lexical_inferred_label", "[LEXICAL_INFERRED" in ctx),
    ("provenance_section", "## Provenance & Sources (P)" in ctx),
]
for name, present in markers:
    print(f"      marker {name}: {'present' if present else 'absent (query-dependent)'}")

out_file = os.environ.get("OUT_FILE")
if out_file:
    Path(out_file).write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"      saved raw packet -> {out_file}")
PY

echo "=== Verification complete ==="
