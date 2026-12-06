#!/usr/bin/env bash
# Idempotent Hermes Agent LAN client installer for PaperGraph Intelligence Service (PGIS).
#
# Performs all five client-side steps cleanly without breaking existing Hermes settings:
#   1. Verifies LAN connectivity to PGIS /health (aborts early on firewall/network error).
#   2. Stores PGIS_API_TOKEN in ~/.hermes/.env with mode 0600 (if --token is given).
#   3. Merges the `papergraph` MCP server block into ~/.hermes/config.yaml preserving
#      all existing settings and other mcp_servers entries.
#   4. Installs the pinned `papergraph-research` skill into
#      ~/.hermes/skills/research/papergraph-research/SKILL.md.
#   5. Runs end-to-end verification via verify_hermes_mcp.sh.
#
# Usage:
#   ./hermes-MCP/scripts/install_hermes_client.sh \
#     --url http://192.168.1.85:8787 \
#     --token pgis_YOUR_TOKEN_HERE \
#     --ref 2e9fa9d
#
# Options:
#   --url URL          Base PGIS URL without /mcp suffix (default: http://192.168.1.85:8787)
#   --token TOKEN      PGIS Bearer token (optional if already present in ~/.hermes/.env)
#   --ref REF          Git ref/SHA for SKILL.md, or --local (default: 2e9fa9d)
#   --hermes-home DIR  Hermes directory (default: ~/.hermes)
#   --skip-verify      Skip final verification step
#   -h, --help         Show this help text

set -euo pipefail

PGIS_URL="http://192.168.1.85:8787"
PGIS_TOKEN=""
SKILL_REF="2e9fa9d"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
SKIP_VERIFY=0
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() {
  sed -n '2,28p' "$0" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --url)
      PGIS_URL="${2%/}"
      shift 2
      ;;
    --token)
      PGIS_TOKEN="$2"
      shift 2
      ;;
    --ref)
      SKILL_REF="$2"
      shift 2
      ;;
    --hermes-home)
      HERMES_HOME="$2"
      shift 2
      ;;
    --skip-verify)
      SKIP_VERIFY=1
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

# Strip accidental /mcp suffix if caller passed full MCP endpoint
PGIS_BASE_URL="${PGIS_URL%/mcp}"
PGIS_MCP_URL="${PGIS_BASE_URL}/mcp"

echo "=== [1/5] Checking LAN connectivity to ${PGIS_BASE_URL}/health ==="
if ! HEALTH_JSON="$(curl --connect-timeout 5 -fsS "${PGIS_BASE_URL}/health")"; then
  echo "ERROR: Unable to reach ${PGIS_BASE_URL}/health." >&2
  echo "Check that PGIS is running on the server host and TCP port is allowed through the host firewall." >&2
  exit 1
fi
echo "[ok] ${HEALTH_JSON}"

mkdir -p "${HERMES_HOME}"
ENV_FILE="${HERMES_HOME}/.env"
CONFIG_FILE="${HERMES_HOME}/config.yaml"

echo "=== [2/5] Managing PGIS_API_TOKEN in ${ENV_FILE} (mode 0600) ==="
if [[ -n "${PGIS_TOKEN}" ]]; then
  # Strip accidental <...> wrapper brackets if pasted from docs
  PGIS_TOKEN="${PGIS_TOKEN#<}"
  PGIS_TOKEN="${PGIS_TOKEN%>}"
  PGIS_TOKEN_VALUE="${PGIS_TOKEN}" ENV_FILE_PATH="${ENV_FILE}" python3 - <<'PY'
import os
from pathlib import Path

env_path = Path(os.environ["ENV_FILE_PATH"])
token = os.environ["PGIS_TOKEN_VALUE"]
token_line = f"PGIS_API_TOKEN={token}"

if env_path.exists():
    lines = env_path.read_text(encoding="utf-8").splitlines()
    replaced = False
    out = []
    for line in lines:
        s = line.lstrip()
        if s.startswith("PGIS_API_TOKEN=") or s.startswith("export PGIS_API_TOKEN="):
            if not replaced:
                out.append(token_line)
                replaced = True
        else:
            out.append(line)
    if not replaced:
        out.append(token_line)
    content = "\n".join(out) + "\n"
    action = "updated in place" if replaced else "appended"
else:
    content = token_line + "\n"
    action = "created"

tmp_path = env_path.with_name(".env.pgis.tmp")
fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as fh:
    fh.write(content)
os.chmod(tmp_path, 0o600)
os.replace(tmp_path, env_path)
os.chmod(env_path, 0o600)
print(f"[ok] {env_path} {action} (mode=0600, lines={len(content.splitlines())})")
PY
elif [[ -f "${ENV_FILE}" ]] && grep -qE '^[[:space:]]*(export[[:space:]]+)?PGIS_API_TOKEN=' "${ENV_FILE}"; then
  chmod 600 "${ENV_FILE}"
  echo "[ok] Existing PGIS_API_TOKEN preserved in ${ENV_FILE} (mode=0600)"
else
  echo "ERROR: No --token supplied and PGIS_API_TOKEN not found in ${ENV_FILE}." >&2
  exit 1
fi

echo "=== [3/5] Merging papergraph MCP server into ${CONFIG_FILE} ==="
CONFIG_PATH="${CONFIG_FILE}" MCP_URL="${PGIS_MCP_URL}" python3 - <<'PY'
import os
from pathlib import Path
import yaml

cfg_path = Path(os.environ["CONFIG_PATH"])
mcp_url = os.environ["MCP_URL"]

papergraph_entry = {
    "url": mcp_url,
    "headers": {"Authorization": "Bearer ${PGIS_API_TOKEN}"},
    "connect_timeout": 15,
    "timeout": 30,
    "enabled": True,
}

if cfg_path.exists():
    raw = cfg_path.read_text(encoding="utf-8")
    data = yaml.safe_load(raw) or {}
    if not isinstance(data, dict):
        raise SystemExit(f"ERROR: {cfg_path} root must be a YAML mapping")
    if "mcp_servers" not in data or not isinstance(data.get("mcp_servers"), dict):
        # Preserve comments/formatting by appending when mcp_servers is absent
        suffix = (
            "\n\nmcp_servers:\n"
            "  papergraph:\n"
            f"    url: {mcp_url}\n"
            "    headers:\n"
            '      Authorization: "Bearer ${PGIS_API_TOKEN}"\n'
            "    connect_timeout: 15\n"
            "    timeout: 30\n"
            "    enabled: true\n"
        )
        cfg_path.write_text(raw.rstrip() + suffix, encoding="utf-8")
        action = "appended mcp_servers.papergraph block"
    else:
        data["mcp_servers"]["papergraph"] = papergraph_entry
        cfg_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        action = "updated mcp_servers.papergraph in existing mcp_servers mapping"
else:
    data = {"mcp_servers": {"papergraph": papergraph_entry}}
    cfg_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    action = "created config.yaml with mcp_servers.papergraph"

# Validate round-trip YAML parse
parsed = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
assert parsed["mcp_servers"]["papergraph"]["url"] == mcp_url
print(f"[ok] {cfg_path}: {action} (YAML validated)")
PY

echo "=== [4/5] Installing papergraph-research skill (${SKILL_REF}) ==="
HERMES_HOME="${HERMES_HOME}" "${SCRIPT_DIR}/update_skill.sh" "${SKILL_REF}"

if [[ "${SKIP_VERIFY}" -eq 0 ]]; then
  echo "=== [5/5] Running end-to-end verification ==="
  HERMES_HOME="${HERMES_HOME}" "${SCRIPT_DIR}/verify_hermes_mcp.sh" --url "${PGIS_BASE_URL}"
else
  echo "=== [5/5] Skipping verification (--skip-verify) ==="
fi
