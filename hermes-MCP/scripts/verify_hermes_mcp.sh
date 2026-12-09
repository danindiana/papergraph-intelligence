#!/usr/bin/env bash
# End-to-end verifier for a Hermes Agent LAN client connected to PGIS.
#
# Verifies seven gates:
#   1. PGIS /health reachability over LAN/TLS
#   2. ~/.hermes directory & .env ownership/permissions (0600) and unique PGIS_API_TOKEN
#   3. ~/.hermes/config.yaml valid YAML, ${PGIS_API_TOKEN} placeholder, and whole-file secret scan
#   4. ~/.hermes/skills/research/papergraph-research/SKILL.md present & meets minimum version (0.3.2+)
#   5. Server tool manifest via GET /api/capabilities vs Hermes MCP discovery (`hermes mcp test`)
#   6. Authenticated POST /api/context confirming structural markers (nonced untrusted delimiters,
#      Provenance section) and optional strict content markers
#
# Usage:
#   ./hermes-MCP/scripts/verify_hermes_mcp.sh
#   ./hermes-MCP/scripts/verify_hermes_mcp.sh --url https://worlock.local:8787
#   ./hermes-MCP/scripts/verify_hermes_mcp.sh --save-packet /tmp/pgis_packet.json
#   ./hermes-MCP/scripts/verify_hermes_mcp.sh --json
#
# Options:
#   --url URL          Base PGIS URL without /mcp (env: PGIS_URL; inferred from config.yaml if omitted)
#   --hermes-home DIR  Hermes directory (env: HERMES_HOME; default: ~/.hermes)
#   --query TEXT       Query for /api/context (default: dynamically derived from server concepts)
#   --budget INT       Token budget for /api/context (default: 1024)
#   --save-packet FILE Save raw /api/context JSON response with mode 0600
#   --cacert FILE      CA certificate bundle for HTTPS/TLS endpoints (env: PGIS_CA_CERT)
#   --min-skill VER    Minimum required SKILL.md version (default: 0.3.2)
#   --require-markers  Fail gate 6 if content markers (Concept/Extracted/Lexical) are absent
#   --lenient          Downgrade permission/ownership failures in gate 2 to warnings
#   --json             Emit machine-readable JSON gate report
#   -h, --help         Show this help text

set -euo pipefail

# BEGIN SKILL PIN (managed by `make -C hermes-MCP pin`)
MIN_SKILL_VER="0.3.2"
# END SKILL PIN

PGIS_URL="${PGIS_URL:-}"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
SAVE_PACKET=""
TEST_QUERY=""
TOKEN_BUDGET=1024
CA_CERT="${PGIS_CA_CERT:-}"
REQUIRE_MARKERS=0
LENIENT=0
JSON_MODE=0

usage() {
  sed -n '2,${/^#/!q;s/^# \{0,1\}//p;}' "$0"
}

need_val() {
  if [[ $# -lt 2 || -z "${2:-}" ]]; then
    echo "ERROR: $1 requires a value" >&2
    exit 2
  fi
}

strip_trailing_slashes() {
  local s="$1"
  while [[ "${s}" == */ ]]; do
    s="${s%/}"
  done
  printf '%s' "${s}"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --url)
      need_val "$@"
      PGIS_URL="$2"
      shift 2
      ;;
    --hermes-home)
      need_val "$@"
      HERMES_HOME="$2"
      shift 2
      ;;
    --query)
      need_val "$@"
      TEST_QUERY="$2"
      shift 2
      ;;
    --budget)
      need_val "$@"
      TOKEN_BUDGET="$2"
      shift 2
      ;;
    --save-packet)
      need_val "$@"
      SAVE_PACKET="$2"
      shift 2
      ;;
    --cacert)
      need_val "$@"
      CA_CERT="$2"
      shift 2
      ;;
    --min-skill)
      need_val "$@"
      MIN_SKILL_VER="$2"
      shift 2
      ;;
    --require-markers)
      REQUIRE_MARKERS=1
      shift
      ;;
    --lenient)
      LENIENT=1
      shift
      ;;
    --json)
      JSON_MODE=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

for bin in curl python3; do
  if ! command -v "${bin}" >/dev/null 2>&1; then
    echo "ERROR: required command not found: ${bin}" >&2
    exit 1
  fi
done

if ! python3 -c 'import yaml' 2>/dev/null; then
  echo "ERROR: PyYAML is not available to python3 (install python3-yaml or PyYAML)." >&2
  exit 1
fi

CURL_EXTRA_ARGS=()
if [[ -n "${CA_CERT}" ]]; then
  if [[ ! -f "${CA_CERT}" ]]; then
    echo "ERROR: CA certificate file not found: ${CA_CERT}" >&2
    exit 2
  fi
  CURL_EXTRA_ARGS+=(--cacert "${CA_CERT}")
fi

ENV_FILE="${HERMES_HOME}/.env"
CONFIG_FILE="${HERMES_HOME}/config.yaml"
SKILL_FILE="${HERMES_HOME}/skills/research/papergraph-research/SKILL.md"

# Infer PGIS base URL from config.yaml if --url / PGIS_URL were omitted
if [[ -z "${PGIS_URL}" && -f "${CONFIG_FILE}" ]]; then
  PGIS_URL="$(CONFIG_PATH="${CONFIG_FILE}" python3 - <<'PY'
import os
import yaml

try:
    with open(os.environ["CONFIG_PATH"], encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
except Exception:
    data = {}
if isinstance(data, dict):
    url = ((data.get("mcp_servers") or {}).get("papergraph") or {}).get("url", "")
    if isinstance(url, str):
        url = url.rstrip("/")
        print(url[:-4] if url.endswith("/mcp") else url)
PY
)"
fi
PGIS_URL="${PGIS_URL:-http://worlock.local:8787}"
PGIS_URL="$(strip_trailing_slashes "${PGIS_URL}")"
PGIS_URL="$(strip_trailing_slashes "${PGIS_URL%/mcp}")"

# Gate tracking for summary table and --json output (F5)
GATE_NAMES=()
GATE_STATUSES=()
GATE_DETAILS=()
OVERALL_FAILED=0

log_msg() {
  if [[ "${JSON_MODE}" -eq 0 ]]; then
    echo "$@"
  fi
}

record_gate() {
  local name="$1" status="$2" detail="$3"
  GATE_NAMES+=("${name}")
  GATE_STATUSES+=("${status}")
  GATE_DETAILS+=("${detail}")
  if [[ "${status}" == "fail" ]]; then
    OVERALL_FAILED=1
  fi
}

emit_report_and_exit() {
  if [[ "${JSON_MODE}" -eq 1 ]]; then
    python3 - "${OVERALL_FAILED}" "${#GATE_NAMES[@]}" "${GATE_NAMES[@]}" "${GATE_STATUSES[@]}" "${GATE_DETAILS[@]}" <<'PY'
import json
import sys

failed = int(sys.argv[1])
n = int(sys.argv[2])
names = sys.argv[3 : 3 + n]
statuses = sys.argv[3 + n : 3 + 2 * n]
details = sys.argv[3 + 2 * n : 3 + 3 * n]
gates = [
    {"gate": g, "status": s, "detail": d}
    for g, s, d in zip(names, statuses, details)
]
print(json.dumps({"ok": failed == 0, "gates": gates}, indent=2))
PY
  else
    echo ""
    echo "=== Verification Summary ==="
    local i
    for (( i = 0; i < ${#GATE_NAMES[@]}; i++ )); do
      printf "  %-6s  %-22s  %s\n" "${GATE_STATUSES[$i]^^}" "${GATE_NAMES[$i]}" "${GATE_DETAILS[$i]}"
    done
    if [[ "${OVERALL_FAILED}" -eq 0 ]]; then
      echo "=== Result: PASS ==="
    else
      echo "=== Result: FAIL ==="
    fi
  fi
  exit "${OVERALL_FAILED}"
}

# ── Gate 1: /health ──────────────────────────────────────────────────────────
log_msg "[1/6] Checking PGIS health: ${PGIS_URL}/health"
if HEALTH="$(curl --connect-timeout 5 -fsS "${CURL_EXTRA_ARGS[@]}" "${PGIS_URL}/health" 2>&1)"; then
  log_msg "      OK: ${HEALTH}"
  record_gate "health" "pass" "${HEALTH}"
else
  log_msg "      FAIL: cannot reach ${PGIS_URL}/health (${HEALTH})"
  record_gate "health" "fail" "unreachable: ${PGIS_URL}/health"
  emit_report_and_exit
fi

# ── Gate 2: .env ownership, permissions & unique token (C6, C7, C9) ──────────
log_msg "[2/6] Checking ${ENV_FILE} permissions, ownership, and PGIS_API_TOKEN"
TOKEN=""
G2_STATUS="pass"
G2_DETAIL=""

if [[ ! -f "${ENV_FILE}" ]]; then
  log_msg "      FAIL: ${ENV_FILE} does not exist."
  record_gate "env_secrets" "fail" "${ENV_FILE} missing"
  emit_report_and_exit
fi

CURRENT_USER="$(id -un)"
PERM_ISSUES=()
for p in "${HERMES_HOME}" "${ENV_FILE}"; do
  [[ -e "$p" ]] || continue
  m="$(stat -c '%a' "$p" 2>/dev/null || stat -f '%Lp' "$p")"
  o="$(stat -c '%U' "$p" 2>/dev/null || stat -f '%Su' "$p")"
  if [[ "$o" != "${CURRENT_USER}" ]]; then
    PERM_ISSUES+=("$p owned by $o (expected ${CURRENT_USER})")
  fi
  if (( 8#${m} & 8#077 )); then
    PERM_ISSUES+=("$p mode ${m} is group/world accessible (recommend 0700 dir / 0600 file)")
  fi
done
if [[ -d "${HERMES_HOME}/skills" ]]; then
  sm="$(stat -c '%a' "${HERMES_HOME}/skills" 2>/dev/null || stat -f '%Lp' "${HERMES_HOME}/skills")"
  so="$(stat -c '%U' "${HERMES_HOME}/skills" 2>/dev/null || stat -f '%Su' "${HERMES_HOME}/skills")"
  if [[ "${so}" != "${CURRENT_USER}" ]]; then
    PERM_ISSUES+=("${HERMES_HOME}/skills owned by ${so} (expected ${CURRENT_USER})")
  fi
  if (( 8#${sm} & 8#022 )); then
    PERM_ISSUES+=("${HERMES_HOME}/skills mode ${sm} is group/world writable")
  fi
fi

if [[ "${#PERM_ISSUES[@]}" -gt 0 ]]; then
  ISSUE_STR="$(IFS='; '; echo "${PERM_ISSUES[*]}")"
  if [[ "${LENIENT}" -eq 1 ]]; then
    log_msg "      WARN (--lenient): ${ISSUE_STR}"
    G2_STATUS="warn"
    G2_DETAIL="${ISSUE_STR}"
  else
    log_msg "      FAIL: ${ISSUE_STR}"
    record_gate "env_secrets" "fail" "${ISSUE_STR}"
    emit_report_and_exit
  fi
fi

# Parse token strictly: fail on duplicates (C9), allow custom tokens >= 16 chars (C7)
if TOKEN_INFO="$(ENV_PATH="${ENV_FILE}" python3 - <<'PY' 2>&1
import os, re
from pathlib import Path

env_path = Path(os.environ["ENV_PATH"])
lines = env_path.read_text(encoding="utf-8").splitlines()
matches = [l for l in lines if re.match(r"^\s*(?:export\s+)?PGIS_API_TOKEN=", l)]
if len(matches) == 0:
    raise SystemExit(f"PGIS_API_TOKEN not found in {env_path}")
if len(matches) > 1:
    raise SystemExit(f"{env_path} defines PGIS_API_TOKEN {len(matches)} times; keep exactly one")
val = matches[0].split("=", 1)[1].strip().strip('"').strip("'")
if len(val) < 16:
    raise SystemExit(f"PGIS_API_TOKEN in {env_path} is empty or truncated ({len(val)} chars)")
warn = "" if val.startswith("pgis_") else "custom-prefix"
print(f"{warn}\t{val}")
PY
)"; then
  TOKEN_WARN="${TOKEN_INFO%%$'\t'*}"
  TOKEN="${TOKEN_INFO#*$'\t'}"
  if [[ "${TOKEN_WARN}" == "custom-prefix" ]]; then
    log_msg "      WARN: PGIS_API_TOKEN does not start with 'pgis_' (custom operator token)"
    [[ "${G2_STATUS}" == "pass" ]] && G2_STATUS="warn"
    G2_DETAIL="${G2_DETAIL:+${G2_DETAIL}; }custom token prefix"
  fi
  log_msg "      OK: mode/ownership checked and unique PGIS_API_TOKEN present (redacted)"
  record_gate "env_secrets" "${G2_STATUS}" "${G2_DETAIL:-mode 0600, unique token present}"
else
  log_msg "      FAIL: ${TOKEN_INFO}"
  record_gate "env_secrets" "fail" "${TOKEN_INFO}"
  emit_report_and_exit
fi

# ── Gate 3: config.yaml YAML & whole-file secret hygiene (C3, C4, C5) ────────
log_msg "[3/6] Checking ${CONFIG_FILE} YAML & secret hygiene"
if [[ ! -f "${CONFIG_FILE}" ]]; then
  log_msg "      FAIL: ${CONFIG_FILE} does not exist."
  record_gate "config_hygiene" "fail" "${CONFIG_FILE} missing"
  emit_report_and_exit
fi

if G3_OUT="$(CONFIG_PATH="${CONFIG_FILE}" python3 - <<'PY' 2>&1
import os
from pathlib import Path
import yaml

path = Path(os.environ["CONFIG_PATH"])
raw = path.read_text(encoding="utf-8")

# Whole-file secret scan (C5) — catches tokens pasted in any block or comment
hits = [i + 1 for i, line in enumerate(raw.splitlines()) if "pgis_" in line]
if hits:
    raise SystemExit(
        f"literal 'pgis_' token material found in {path} at line(s) {hits}; move it to .env"
    )

try:
    data = yaml.safe_load(raw) or {}
except yaml.YAMLError as exc:
    raise SystemExit(f"invalid YAML in {path}: {exc}")

if not isinstance(data, dict):
    raise SystemExit(f"{path} root must be a YAML mapping")

pg = (data.get("mcp_servers") or {}).get("papergraph")
if not isinstance(pg, dict):
    raise SystemExit("mcp_servers.papergraph missing in config.yaml")

auth = str((pg.get("headers") or {}).get("Authorization") or "")
if "${PGIS_API_TOKEN}" not in auth:
    # Redact Authorization header so custom secrets are never echoed (C3)
    shape = "empty" if not auth else f"{len(auth)} chars, starts {auth[:7]!r}"
    raise SystemExit(
        f"config.yaml Authorization must use ${{PGIS_API_TOKEN}} placeholder (got {shape})"
    )

print(f"url={pg.get('url')} enabled={pg.get('enabled')} auth=Bearer ${{PGIS_API_TOKEN}}")
PY
)"; then
  log_msg "      OK: ${G3_OUT}"
  record_gate "config_hygiene" "pass" "${G3_OUT}"
else
  log_msg "      FAIL: ${G3_OUT}"
  record_gate "config_hygiene" "fail" "${G3_OUT}"
  emit_report_and_exit
fi

# ── Gate 4: Skill presence & minimum version enforcement (F3) ────────────────
log_msg "[4/6] Checking skill file: ${SKILL_FILE} (min version ${MIN_SKILL_VER})"
if [[ ! -f "${SKILL_FILE}" ]]; then
  log_msg "      FAIL: Skill file not found at ${SKILL_FILE}"
  record_gate "skill_version" "fail" "missing ${SKILL_FILE}"
  emit_report_and_exit
fi

SKILL_VER="$(grep -E '^version:' "${SKILL_FILE}" | head -n 1 | awk '{print $2}' || true)"
SKILL_VER="${SKILL_VER:-0.0.0}"
SKILL_LINES="$(wc -l < "${SKILL_FILE}")"
if [[ "$(printf '%s\n%s\n' "${MIN_SKILL_VER}" "${SKILL_VER}" | sort -V | head -n 1)" != "${MIN_SKILL_VER}" ]]; then
  log_msg "      FAIL: skill v${SKILL_VER} is older than required v${MIN_SKILL_VER}; run update_skill.sh"
  record_gate "skill_version" "fail" "v${SKILL_VER} < required v${MIN_SKILL_VER}"
  emit_report_and_exit
fi
log_msg "      OK: installed (version=${SKILL_VER}, lines=${SKILL_LINES})"
if command -v hermes >/dev/null 2>&1 && [[ "${JSON_MODE}" -eq 0 ]]; then
  hermes skills list 2>&1 | grep -i papergraph || echo "      WARN: papergraph-research not shown in 'hermes skills list'"
fi
record_gate "skill_version" "pass" "v${SKILL_VER} (${SKILL_LINES} lines)"

# ── Gate 5: Server tool manifest (/api/capabilities) vs Hermes MCP (A2, F4) ──
log_msg "[5/6] Verifying server tool manifest via ${PGIS_URL}/api/capabilities"
if CAPS="$(curl --connect-timeout 5 -fsS "${CURL_EXTRA_ARGS[@]}" \
  -K <(printf 'header = "Authorization: Bearer %s"\n' "${TOKEN}") \
  "${PGIS_URL}/api/capabilities" 2>&1)"; then
  MANIFEST_SUMMARY="$(CAPS_JSON="${CAPS}" python3 - <<'PY'
import json, os

caps = json.loads(os.environ["CAPS_JSON"])
tools = sorted(caps.get("tools") or [])
if not tools:
    raise SystemExit("server /api/capabilities returned empty tool list")
print(f"{len(tools)}\t{caps.get('tool_manifest_version', 'unknown')}\t{','.join(tools)}")
PY
)"
  SERVER_COUNT="${MANIFEST_SUMMARY%%$'\t'*}"
  REST="${MANIFEST_SUMMARY#*$'\t'}"
  MANIFEST_VER="${REST%%$'\t'*}"
  SERVER_TOOLS_CSV="${REST#*$'\t'}"
  log_msg "      OK: server advertises ${SERVER_COUNT} tools (manifest=${MANIFEST_VER})"

  G5_STATUS="pass"
  G5_DETAIL="server=${SERVER_COUNT} tools (${MANIFEST_VER})"
  if command -v hermes >/dev/null 2>&1; then
    CLIENT_JSON="$(hermes mcp test papergraph --json 2>/dev/null || true)"
    CLIENT_TXT=""
    if [[ -z "${CLIENT_JSON}" ]]; then
      CLIENT_TXT="$(hermes mcp test papergraph 2>&1 || true)"
    fi
    if CMP_OUT="$(SERVER_CSV="${SERVER_TOOLS_CSV}" CLIENT_JSON="${CLIENT_JSON}" CLIENT_TXT="${CLIENT_TXT}" python3 - <<'PY' 2>&1
import json, os, re

server_tools = sorted(t for t in os.environ["SERVER_CSV"].split(",") if t)
cjson = os.environ.get("CLIENT_JSON", "").strip()
ctxt = os.environ.get("CLIENT_TXT", "")
client_tools = None

if cjson:
    try:
        parsed = json.loads(cjson)
        if isinstance(parsed, dict) and isinstance(parsed.get("tools"), list):
            client_tools = sorted(
                t["name"] if isinstance(t, dict) else str(t)
                for t in parsed["tools"]
            )
    except Exception:
        client_tools = None

if client_tools is None and ctxt:
    # Match tool names as standalone tokens on tool-listing lines
    found = [t for t in server_tools if re.search(rf"(?m)(?:^|\s|•|-){re.escape(t)}(?:\s|$|:|\()", ctxt)]
    client_tools = sorted(found)

if not client_tools:
    print("WARN: could not parse client tool list from 'hermes mcp test papergraph'")
    raise SystemExit(0)

missing = sorted(set(server_tools) - set(client_tools))
extra = sorted(set(client_tools) - set(server_tools))
if missing or extra:
    raise SystemExit(
        f"client/server tool manifest mismatch (missing={missing}, extra={extra}); "
        "run: hermes mcp reconnect papergraph"
    )
print(f"OK: Hermes client discovered all {len(client_tools)}/{len(server_tools)} tools")
PY
)"; then
      log_msg "      ${CMP_OUT}"
      if [[ "${CMP_OUT}" == WARN:* ]]; then
        G5_STATUS="warn"
      fi
      G5_DETAIL="${G5_DETAIL}; ${CMP_OUT}"
    else
      log_msg "      FAIL: ${CMP_OUT}"
      record_gate "tool_manifest" "fail" "${CMP_OUT}"
      emit_report_and_exit
    fi
  else
    log_msg "      WARN: 'hermes' CLI not found on PATH; verified server manifest only."
    G5_DETAIL="${G5_DETAIL}; hermes CLI absent"
  fi
  record_gate "tool_manifest" "${G5_STATUS}" "${G5_DETAIL}"
else
  log_msg "      FAIL: /api/capabilities check failed (${CAPS})"
  record_gate "tool_manifest" "fail" "/api/capabilities request failed"
  emit_report_and_exit
fi

# ── Gate 6: Authenticated POST /api/context + structural markers (F1, F2, H4) ─
log_msg "[6/6] Running authenticated /api/context check (${PGIS_URL}/api/context)"
if G6_OUT="$(PGIS_BASE="${PGIS_URL}" ENV_PATH="${ENV_FILE}" TOKEN_VAL="${TOKEN}" QUERY="${TEST_QUERY}" BUDGET="${TOKEN_BUDGET}" OUT_FILE="${SAVE_PACKET}" CA_CERT_PATH="${CA_CERT}" REQUIRE_CONTENT="${REQUIRE_MARKERS}" python3 - <<'PY' 2>&1
import json
import os
import re
import ssl
import urllib.error
import urllib.request
from pathlib import Path

base = os.environ["PGIS_BASE"]
token = os.environ["TOKEN_VAL"]
query = os.environ.get("QUERY", "").strip()
budget = int(os.environ["BUDGET"])
out_file = os.environ.get("OUT_FILE", "")
ca_cert = os.environ.get("CA_CERT_PATH", "")
require_content = os.environ.get("REQUIRE_CONTENT") == "1"

ssl_ctx = ssl.create_default_context(cafile=ca_cert) if ca_cert else None


def post_json(path: str, body_dict: dict) -> tuple[int, dict, int]:
    payload = json.dumps(body_dict).encode("utf-8")
    req = urllib.request.Request(
        f"{base}{path}",
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30, context=ssl_ctx) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw), len(raw)
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise SystemExit(
                "HTTP 401 Unauthorized. "
                f"The token in {os.environ['ENV_PATH']} does not match the server's "
                "(~/.config/paper_processor/pgis.token). Check for stray '<', '>', quotes, or whitespace."
            )
        snippet = exc.read()[:300].decode("utf-8", "replace")
        raise SystemExit(f"HTTP {exc.code} from {path}: {snippet}")
    except urllib.error.URLError as exc:
        raise SystemExit(f"cannot reach {base}{path}: {exc.reason}")


# If caller did not specify --query, probe search_concepts to pick a guaranteed-hit query (F1)
if not query:
    query = "GRPO reinforcement learning test-time compute scaling"
    try:
        _, qdata, _ = post_json(
            "/api/query",
            {"query": "diffusion attention learning", "tool": "search_concepts", "limit": 3},
        )
        concepts = qdata.get("concepts") or []
        if concepts and isinstance(concepts[0], dict) and concepts[0].get("name"):
            query = str(concepts[0]["name"])
    except SystemExit:
        pass

status, data, nbytes = post_json(
    "/api/context",
    {"question": query, "token_budget": budget},
)

ctx = str(data.get("context_text") or "")
fresh = data.get("freshness") or {}
pkt = data.get("packet") or {}

# Match either nonced (<<<UNTRUSTED_SCIENTIFIC_CORPUS_DATA:<hex>>>>) or legacy static delimiters
m_start = re.search(r"<<<UNTRUSTED_SCIENTIFIC_CORPUS_DATA(?::([0-9a-fA-F]+))?>>>", ctx)
if m_start:
    nonce = m_start.group(1)
    expected_end = (
        f"<<<END_UNTRUSTED_SCIENTIFIC_CORPUS_DATA:{nonce}>>>"
        if nonce
        else "<<<END_UNTRUSTED_SCIENTIFIC_CORPUS_DATA>>>"
    )
    has_delimiters = expected_end in ctx
else:
    has_delimiters = False

has_provenance = "## Provenance & Sources (P)" in ctx
has_any_provenance_data = bool(pkt.get("P_provenance"))

structural = [
    ("untrusted_delimiters", has_delimiters),
    ("provenance_section", has_provenance or not has_any_provenance_data),
]
missing_struct = [name for name, ok in structural if not ok]
if missing_struct:
    raise SystemExit(f"packet is missing required structural markers: {missing_struct}")

content_markers = [
    ("concept_entity_tag", ("[Concept" in ctx or "[CanonicalConcept" in ctx)),
    ("mechanisms_section", "## Formal Mechanisms & Cross-Disciplinary Mappings (M)" in ctx),
    ("extracted_label", "[Extracted " in ctx),
    ("lexical_inferred_label", "[LEXICAL_INFERRED" in ctx),
]
missing_content = [name for name, ok in content_markers if not ok]
if require_content and missing_content:
    raise SystemExit(f"packet is missing required content markers (--require-markers): {missing_content}")

if out_file:
    out_p = Path(out_file)
    out_p.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.chmod(out_p, 0o600)

marker_summary = ", ".join(
    f"{n}={'yes' if ok else 'no'}" for n, ok in structural + content_markers
)
print(
    f"HTTP {status}, query={query!r}, bytes={nbytes}, "
    f"tokens={data.get('estimated_tokens')}/{data.get('token_budget')}, "
    f"papers={fresh.get('neo4j_papers')}, markers=[{marker_summary}]"
)
PY
)"; then
  log_msg "      OK: ${G6_OUT}"
  if [[ -n "${SAVE_PACKET}" ]]; then
    log_msg "      saved raw packet (mode 0600) -> ${SAVE_PACKET}"
  fi
  record_gate "context_packet" "pass" "${G6_OUT}"
else
  log_msg "      FAIL: ${G6_OUT}"
  record_gate "context_packet" "fail" "${G6_OUT}"
  emit_report_and_exit
fi

emit_report_and_exit
