#!/usr/bin/env bash
# Idempotent Hermes Agent LAN client installer for PaperGraph Intelligence Service (PGIS).
#
# Performs a fail-fast preflight followed by five safe, non-destructive steps:
#   0. Preflight: validates required binaries, PyYAML, sibling scripts, PGIS /health,
#      existing config.yaml syntax (read-only), and live token authentication BEFORE mutating disk.
#   1. Connectivity & auth check against PGIS /health and /api/capabilities.
#   2. Stores PGIS_API_TOKEN in ~/.hermes/.env (mode 0600, atomic mkstemp + replace).
#   3. Merges mcp_servers.papergraph into ~/.hermes/config.yaml non-destructively
#      (preserves all comments, formatting, and existing entries; backs up before editing).
#   4. Installs the SHA-256-verified `papergraph-research` skill into
#      ~/.hermes/skills/research/papergraph-research/SKILL.md.
#   5. Runs end-to-end verification via verify_hermes_mcp.sh.
#
# Usage (recommended — keeps token out of /proc and shell history):
#   ssh pgis-host 'cat ~/.config/paper_processor/pgis.token' \
#     | ./hermes-MCP/scripts/install_hermes_client.sh --url http://worlock.local:8787 --token-stdin
#
# Options:
#   --url URL          Base PGIS URL without /mcp (env: PGIS_URL; default: http://worlock.local:8787)
#   --token-stdin      Read PGIS Bearer token from stdin (recommended)
#   --token-file FILE  Read PGIS Bearer token from a 0600 file
#   --token TOKEN      PGIS Bearer token on argv (DEPRECATED: visible via /proc & shell history)
#   --ref REF          Git ref/SHA for SKILL.md, or --local (default: 0643b2d)
#   --sha256 HEX       Expected SHA-256 digest for non-default --ref
#   --allow-unverified Allow unverified remote --ref (passes ALLOW_UNVERIFIED=1 to update_skill.sh)
#   --timeout SEC      MCP client request timeout in seconds (default: 120)
#   --cacert FILE      CA certificate bundle for HTTPS/TLS endpoints (env: PGIS_CA_CERT)
#   --hermes-home DIR  Hermes directory (env: HERMES_HOME; default: ~/.hermes)
#   --dry-run          Run preflight and show planned diffs without modifying any files
#   --skip-verify      Skip final verification step
#   -h, --help         Show this help text

set -euo pipefail

# BEGIN SKILL PIN (managed by `make -C hermes-MCP pin`)
DEFAULT_SKILL_REF="0643b2d"
DEFAULT_SKILL_SHA256="93a4f0333c791913363c6137a4b37f686cfc18b19d038f06b0deaabbedadca5d"
# END SKILL PIN

PGIS_URL="${PGIS_URL:-http://worlock.local:8787}"
PGIS_TOKEN=""
TOKEN_FROM_ARGV=0
TOKEN_FROM_STDIN=0
TOKEN_FILE=""
SKILL_REF="${DEFAULT_SKILL_REF}"
SKILL_SHA256=""
ALLOW_UNVERIFIED="${ALLOW_UNVERIFIED:-0}"
MCP_TIMEOUT=120
CA_CERT="${PGIS_CA_CERT:-}"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
DRY_RUN=0
SKIP_VERIFY=0
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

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
    --token)
      need_val "$@"
      PGIS_TOKEN="$2"
      TOKEN_FROM_ARGV=1
      shift 2
      ;;
    --token-stdin)
      TOKEN_FROM_STDIN=1
      shift
      ;;
    --token-file)
      need_val "$@"
      TOKEN_FILE="$2"
      shift 2
      ;;
    --ref)
      need_val "$@"
      SKILL_REF="$2"
      shift 2
      ;;
    --sha256)
      need_val "$@"
      SKILL_SHA256="$2"
      shift 2
      ;;
    --allow-unverified)
      ALLOW_UNVERIFIED=1
      shift
      ;;
    --timeout)
      need_val "$@"
      MCP_TIMEOUT="$2"
      shift 2
      ;;
    --cacert)
      need_val "$@"
      CA_CERT="$2"
      shift 2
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

if [[ ! "${MCP_TIMEOUT}" =~ ^[0-9]+$ ]] || [[ "${MCP_TIMEOUT}" -lt 5 ]]; then
  echo "ERROR: --timeout must be an integer >= 5 (got '${MCP_TIMEOUT}')" >&2
  exit 2
fi

PGIS_URL="$(strip_trailing_slashes "${PGIS_URL}")"
# Strip accidental /mcp suffix (and any trailing slashes before it)
PGIS_BASE_URL="$(strip_trailing_slashes "${PGIS_URL%/mcp}")"
PGIS_MCP_URL="${PGIS_BASE_URL}/mcp"

CURL_EXTRA_ARGS=()
if [[ -n "${CA_CERT}" ]]; then
  if [[ ! -f "${CA_CERT}" ]]; then
    echo "ERROR: CA certificate file not found: ${CA_CERT}" >&2
    exit 2
  fi
  CURL_EXTRA_ARGS+=(--cacert "${CA_CERT}")
fi

# ── Step 0: Dependency, file, and input preflight (BEFORE any mutation) ──────
echo "=== [0/5] Running preflight checks ==="

for bin in curl python3 sha256sum install; do
  if ! command -v "${bin}" >/dev/null 2>&1; then
    echo "ERROR: required command not found: ${bin}" >&2
    exit 1
  fi
done

if ! python3 -c 'import yaml' 2>/dev/null; then
  echo "ERROR: PyYAML is not available to python3." >&2
  echo "Install with: sudo apt install python3-yaml   # or: python3 -m pip install --user PyYAML" >&2
  exit 1
fi

for s in update_skill.sh verify_hermes_mcp.sh; do
  if [[ ! -x "${SCRIPT_DIR}/${s}" ]]; then
    echo "ERROR: missing or non-executable sibling script: ${SCRIPT_DIR}/${s}" >&2
    exit 1
  fi
done

ENV_FILE="${HERMES_HOME}/.env"
CONFIG_FILE="${HERMES_HOME}/config.yaml"

# Read-only YAML preflight on existing config.yaml before touching .env (D2)
if [[ -f "${CONFIG_FILE}" ]]; then
  CONFIG_PATH="${CONFIG_FILE}" python3 - <<'PY'
import os
from pathlib import Path
import yaml

cfg_path = Path(os.environ["CONFIG_PATH"])
try:
    raw = cfg_path.read_text(encoding="utf-8")
    data = yaml.safe_load(raw) or {}
except yaml.YAMLError as exc:
    raise SystemExit(
        f"ERROR: {cfg_path} is not valid YAML ({exc.__class__.__name__}); fix it and re-run.\n{exc}"
    )
if not isinstance(data, dict):
    raise SystemExit(f"ERROR: {cfg_path} root must be a YAML mapping")
PY
  echo "[ok] Existing ${CONFIG_FILE} parsed cleanly"
fi

# Resolve target host early and fail closed on unsafe/unusable addresses (R7, R12)
PGIS_TARGET_URL="${PGIS_BASE_URL}" python3 - <<'PY'
import ipaddress
import os
import socket
from urllib.parse import urlparse

parsed = urlparse(os.environ["PGIS_TARGET_URL"])
host = (parsed.hostname or "").strip()
port = parsed.port or (443 if parsed.scheme == "https" else 80)
if not host:
    raise SystemExit(f"ERROR: invalid --url {os.environ['PGIS_TARGET_URL']!r} (no host)")
try:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
except OSError as exc:
    raise SystemExit(
        f"ERROR: cannot resolve host {host!r}: {exc}. "
        "Use a resolvable hostname, /etc/hosts entry, or DHCP-reserved IP."
    )
addrs = []
for _fam, _t, _p, _c, sa in infos:
    ip = sa[0].split("%", 1)[0]
    if ip not in addrs:
        addrs.append(ip)
print(f"[ok] resolved {host} -> {', '.join(addrs)}")

parsed_ips = [ipaddress.ip_address(a) for a in addrs]
explicit_local = host.lower() in ("localhost", "127.0.0.1", "::1")

if not explicit_local and any(ip.is_loopback for ip in parsed_ips):
    raise SystemExit(
        f"ERROR: hostname {host!r} resolved to loopback ({', '.join(addrs)}). "
        "Refusing to send PGIS Bearer token to loopback! "
        "Fix Avahi (allow-interfaces=<lan-iface> in /etc/avahi/avahi-daemon.conf) "
        "or pass a LAN IP / /etc/hosts hostname."
    )

if all(ip.is_link_local for ip in parsed_ips):
    raise SystemExit(
        f"ERROR: hostname {host!r} resolved only to link-local addresses ({', '.join(addrs)}). "
        "Ensure IPv4 resolution (Avahi allow-interfaces=<lan-iface>, DHCP reservation, or /etc/hosts)."
    )

docker_bridge_nets = [ipaddress.ip_network(f"172.{o}.0.0/16") for o in range(17, 32)]
if host.lower().endswith(".local") and any(
    isinstance(ip, ipaddress.IPv4Address) and any(ip in net for net in docker_bridge_nets)
    for ip in parsed_ips
):
    raise SystemExit(
        f"ERROR: mDNS hostname {host!r} resolved to Docker bridge subnet ({', '.join(addrs)}). "
        "Restrict Avahi on the server host with allow-interfaces=<lan-iface> in /etc/avahi/avahi-daemon.conf."
    )
PY

# Warn on plaintext HTTP to non-localhost targets (C1)
if [[ "${PGIS_BASE_URL}" == http://* ]] && [[ ! "${PGIS_BASE_URL}" =~ ^http://(127\.0\.0\.1|localhost|\[::1\])(:|/|$) ]]; then
  echo "WARN: ${PGIS_BASE_URL} uses plaintext HTTP — Bearer tokens are exposed to LAN observers. Prefer https:// with TLS." >&2
fi

# Acquire token safely (C2, R9)
TOKEN_SUPPLIED=0
if [[ "${TOKEN_FROM_ARGV}" -eq 1 ]]; then
  echo "WARN: --token exposes the secret via /proc and shell history; prefer --token-stdin or --token-file." >&2
  TOKEN_SUPPLIED=1
elif [[ "${TOKEN_FROM_STDIN}" -eq 1 ]]; then
  if [[ -t 0 ]]; then
    printf 'Paste PGIS Bearer token then press Enter (input hidden): ' >&2
    IFS= read -rs PGIS_TOKEN || true
    printf '\n' >&2
  else
    IFS= read -r PGIS_TOKEN || true
  fi
  TOKEN_SUPPLIED=1
elif [[ -n "${TOKEN_FILE}" ]]; then
  if [[ ! -f "${TOKEN_FILE}" ]]; then
    echo "ERROR: --token-file not found: ${TOKEN_FILE}" >&2
    exit 2
  fi
  TF_MODE="$(stat -c '%a' "${TOKEN_FILE}" 2>/dev/null || stat -f '%Lp' "${TOKEN_FILE}" 2>/dev/null || true)"
  if [[ -n "${TF_MODE}" ]] && (( 8#${TF_MODE} & 8#077 )); then
    echo "WARN: ${TOKEN_FILE} has permissive mode ${TF_MODE}; recommend chmod 600." >&2
  fi
  PGIS_TOKEN="$(head -n 1 "${TOKEN_FILE}")"
  TOKEN_SUPPLIED=1
elif [[ -n "${PGIS_API_TOKEN:-}" ]]; then
  PGIS_TOKEN="${PGIS_API_TOKEN}"
  TOKEN_SUPPLIED=1
fi

# Normalize & validate supplied token (C8)
if [[ "${TOKEN_SUPPLIED}" -eq 1 ]]; then
  PGIS_TOKEN="${PGIS_TOKEN//[$'\r\n\t']/}"
  PGIS_TOKEN="$(printf '%s' "${PGIS_TOKEN}" | sed -E "s/^[[:space:]<\"']+//; s/[[:space:]>\"']+\$//")"
  if [[ ${#PGIS_TOKEN} -lt 16 ]]; then
    echo "ERROR: supplied token looks empty or truncated (${#PGIS_TOKEN} chars; expected >= 16)." >&2
    exit 2
  fi
  if [[ "${PGIS_TOKEN}" != pgis_* ]]; then
    echo "WARN: token does not start with 'pgis_' — proceeding (custom operator token?)." >&2
  fi
else
  # Attempt to reuse existing token from ~/.hermes/.env, or prompt interactively on a TTY
  if [[ -f "${ENV_FILE}" ]]; then
    EXISTING_TOKEN="$(ENV_FILE_PATH="${ENV_FILE}" python3 - <<'PY'
import os, re
from pathlib import Path

env_path = Path(os.environ["ENV_FILE_PATH"])
matches = [
    line for line in env_path.read_text(encoding="utf-8").splitlines()
    if re.match(r"^\s*(?:export\s+)?PGIS_API_TOKEN=", line)
]
if len(matches) > 1:
    raise SystemExit(f"ERROR: {env_path} defines PGIS_API_TOKEN {len(matches)} times; keep exactly one.")
if len(matches) == 1:
    val = matches[0].split("=", 1)[1].strip().strip('"').strip("'")
    print(val)
PY
)"
  else
    EXISTING_TOKEN=""
  fi

  if [[ -n "${EXISTING_TOKEN}" ]]; then
    PGIS_TOKEN="${EXISTING_TOKEN}"
  elif [[ -t 0 ]]; then
    printf 'Enter PGIS Bearer token (input hidden): ' >&2
    IFS= read -rs PGIS_TOKEN
    printf '\n' >&2
    PGIS_TOKEN="${PGIS_TOKEN//[$'\r\n\t']/}"
    PGIS_TOKEN="$(printf '%s' "${PGIS_TOKEN}" | sed -E "s/^[[:space:]<\"']+//; s/[[:space:]>\"']+\$//")"
    if [[ ${#PGIS_TOKEN} -lt 16 ]]; then
      echo "ERROR: entered token looks empty or truncated (${#PGIS_TOKEN} chars)." >&2
      exit 2
    fi
    TOKEN_SUPPLIED=1
  else
    echo "ERROR: No token supplied (--token-stdin, --token-file, PGIS_API_TOKEN) and none found in ${ENV_FILE}." >&2
    exit 1
  fi
fi

# ── Step 1: Connectivity + live token validation (BEFORE mutating disk) ──────
echo "=== [1/5] Checking connectivity & token auth (${PGIS_BASE_URL}) ==="
if ! HEALTH_JSON="$(curl --connect-timeout 5 -fsS "${CURL_EXTRA_ARGS[@]}" "${PGIS_BASE_URL}/health")"; then
  echo "ERROR: Unable to reach ${PGIS_BASE_URL}/health." >&2
  echo "Check that PGIS is running on the server host and TCP port is allowed through the host firewall." >&2
  exit 1
fi
echo "[ok] /health: ${HEALTH_JSON}"

# Validate token against /api/capabilities via curl config on stdin (keeps token off argv!)
AUTH_STATUS="$(
  curl --connect-timeout 5 -sS -o /dev/null -w '%{http_code}' \
    "${CURL_EXTRA_ARGS[@]}" \
    -K <(printf 'header = "Authorization: Bearer %s"\n' "${PGIS_TOKEN}") \
    "${PGIS_BASE_URL}/api/capabilities"
)"
if [[ "${AUTH_STATUS}" != "200" ]]; then
  echo "ERROR: Token authentication failed against ${PGIS_BASE_URL}/api/capabilities (HTTP ${AUTH_STATUS})." >&2
  echo "Check the token on the PGIS host (~/.config/paper_processor/pgis.token) and retry." >&2
  exit 1
fi
echo "[ok] Bearer token verified against /api/capabilities (HTTP 200)"

# ── Step 2: Manage PGIS_API_TOKEN in ~/.hermes/.env (mode 0600) ──────────────
echo "=== [2/5] Managing PGIS_API_TOKEN in ${ENV_FILE} (mode 0600) ==="
if [[ "${DRY_RUN}" -eq 0 ]]; then
  mkdir -p "${HERMES_HOME}"
  chmod 0700 "${HERMES_HOME}" 2>/dev/null || true
fi

if [[ "${TOKEN_SUPPLIED}" -eq 1 ]]; then
  PGIS_TOKEN_VALUE="${PGIS_TOKEN}" ENV_FILE_PATH="${ENV_FILE}" DRY_RUN_FLAG="${DRY_RUN}" python3 - <<'PY'
import os
import re
import tempfile
from pathlib import Path

env_path = Path(os.environ["ENV_FILE_PATH"])
token = os.environ["PGIS_TOKEN_VALUE"]
dry_run = os.environ["DRY_RUN_FLAG"] == "1"
token_line = f"PGIS_API_TOKEN={token}"

if env_path.exists():
    orig_text = env_path.read_text(encoding="utf-8")
    lines = orig_text.splitlines()
    replaced = False
    out = []
    for line in lines:
        if re.match(r"^\s*(?:export\s+)?PGIS_API_TOKEN=", line):
            if not replaced:
                out.append(token_line)
                replaced = True
        else:
            out.append(line)
    if not replaced:
        out.append(token_line)
    content = "\n".join(out) + "\n"
    if content == orig_text:
        if not dry_run:
            os.chmod(env_path, 0o600)
        print(f"[ok] {env_path} already current (mode=0600, no change)")
        raise SystemExit(0)
    action = "updated in place" if replaced else "appended"
else:
    content = token_line + "\n"
    action = "created"

if dry_run:
    print(f"[dry-run] Would write {env_path} ({action}, mode=0600, PGIS_API_TOKEN=<redacted>)")
    raise SystemExit(0)

fd, tmp_name = tempfile.mkstemp(prefix=".env.pgis.", dir=str(env_path.parent))
tmp_path = Path(tmp_name)
try:
    os.chmod(tmp_path, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(content)
    os.replace(tmp_path, env_path)
    os.chmod(env_path, 0o600)
except Exception:
    tmp_path.unlink(missing_ok=True)
    raise
print(f"[ok] {env_path} {action} (mode=0600, lines={len(content.splitlines())})")
PY
else
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[dry-run] Would preserve existing PGIS_API_TOKEN in ${ENV_FILE} (mode=0600)"
  else
    chmod 0600 "${ENV_FILE}"
    echo "[ok] Existing PGIS_API_TOKEN preserved in ${ENV_FILE} (mode=0600)"
  fi
fi

# ── Step 3: Non-destructive, comment-preserving merge into config.yaml (D1) ──
echo "=== [3/5] Merging papergraph MCP server into ${CONFIG_FILE} ==="
CONFIG_PATH="${CONFIG_FILE}" MCP_URL="${PGIS_MCP_URL}" MCP_TIMEOUT_SEC="${MCP_TIMEOUT}" DRY_RUN_FLAG="${DRY_RUN}" python3 - <<'PY'
import difflib
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
import yaml

cfg_path = Path(os.environ["CONFIG_PATH"])
mcp_url = os.environ["MCP_URL"]
timeout_sec = int(os.environ["MCP_TIMEOUT_SEC"])
dry_run = os.environ["DRY_RUN_FLAG"] == "1"

desired_entry = {
    "url": mcp_url,
    "headers": {"Authorization": "Bearer ${PGIS_API_TOKEN}"},
    "connect_timeout": 15,
    "timeout": timeout_sec,
    "enabled": True,
}


def render_papergraph_block(indent: int) -> list[str]:
    p = " " * indent
    return [
        f"{p}papergraph:",
        f"{p}  url: {mcp_url}",
        f"{p}  headers:",
        f'{p}    Authorization: "Bearer ${{PGIS_API_TOKEN}}"',
        f"{p}  connect_timeout: 15",
        f"{p}  timeout: {timeout_sec}",
        f"{p}  enabled: true",
    ]


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def splice_papergraph(raw_text: str) -> tuple[str, str]:
    """Splice mcp_servers.papergraph into raw YAML while preserving all comments & unrelated lines."""
    lines = raw_text.splitlines()

    # Locate top-level `mcp_servers:` key
    mcp_idx = None
    for idx, line in enumerate(lines):
        if re.match(r"^mcp_servers\s*:", line):
            mcp_idx = idx
            break

    if mcp_idx is None:
        block = ["mcp_servers:"] + render_papergraph_block(2)
        base = raw_text.rstrip("\n")
        sep = "\n\n" if base else ""
        return base + sep + "\n".join(block) + "\n", "appended mcp_servers.papergraph block"

    # Handle inline empty/null value e.g. `mcp_servers: {}` or `mcp_servers: null`
    after_colon = lines[mcp_idx].split(":", 1)[1].split("#", 1)[0].strip()
    if after_colon in ("{}", "null", "~"):
        comment_tail = ""
        if "#" in lines[mcp_idx]:
            comment_tail = "  #" + lines[mcp_idx].split("#", 1)[1]
        new_lines = (
            lines[:mcp_idx]
            + [f"mcp_servers:{comment_tail}"]
            + render_papergraph_block(2)
            + lines[mcp_idx + 1 :]
        )
        return "\n".join(new_lines) + "\n", "populated empty mcp_servers with papergraph"

    if after_colon:
        raise SystemExit(
            f"ERROR: {cfg_path} uses inline flow syntax for mcp_servers ({lines[mcp_idx]!r}); "
            "convert mcp_servers to block YAML format and re-run."
        )

    # Determine end of the mcp_servers block (stop at next top-level non-comment/non-blank line)
    block_end = len(lines)
    child_indent = None
    for idx in range(mcp_idx + 1, len(lines)):
        stripped = lines[idx].strip()
        if not stripped or stripped.startswith("#"):
            continue
        ind = _indent_of(lines[idx])
        if ind == 0:
            block_end = idx
            break
        if child_indent is None:
            child_indent = ind
    if child_indent is None:
        child_indent = 2

    # Check if `papergraph:` already exists directly under `mcp_servers:`
    pg_start = None
    pg_end = None
    for idx in range(mcp_idx + 1, block_end):
        line = lines[idx]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if _indent_of(line) == child_indent and re.match(r"^papergraph\s*:", stripped):
            pg_start = idx
            pg_end = block_end
            for j in range(idx + 1, block_end):
                s2 = lines[j].strip()
                if not s2 or s2.startswith("#"):
                    continue
                if _indent_of(lines[j]) <= child_indent:
                    pg_end = j
                    break
            # Keep trailing blank lines/comments after pg_end untouched
            while pg_end > pg_start + 1 and (
                not lines[pg_end - 1].strip() or lines[pg_end - 1].lstrip().startswith("#")
            ):
                pg_end -= 1
            break

    pg_block = render_papergraph_block(child_indent)
    if pg_start is not None:
        new_lines = lines[:pg_start] + pg_block + lines[pg_end:]
        return "\n".join(new_lines) + "\n", "updated mcp_servers.papergraph in place (comments preserved)"

    # Insert before trailing blank lines at the end of mcp_servers block
    ins_at = block_end
    while ins_at > mcp_idx + 1 and not lines[ins_at - 1].strip():
        ins_at -= 1
    new_lines = lines[:ins_at] + pg_block + lines[ins_at:]
    return "\n".join(new_lines) + "\n", "inserted papergraph into existing mcp_servers (comments preserved)"


if cfg_path.exists():
    orig_raw = cfg_path.read_text(encoding="utf-8")
    existing_data = yaml.safe_load(orig_raw) or {}
    existing_pg = (existing_data.get("mcp_servers") or {}).get("papergraph")
    if isinstance(existing_pg, dict) and existing_pg == desired_entry:
        print(f"[ok] {cfg_path}: papergraph entry already current; no change")
        raise SystemExit(0)
    new_raw, action = splice_papergraph(orig_raw)
else:
    orig_raw = ""
    new_raw = "mcp_servers:\n" + "\n".join(render_papergraph_block(2)) + "\n"
    action = "created config.yaml with mcp_servers.papergraph"

# Validate candidate YAML BEFORE writing to disk (C4: explicit check, no assert)
try:
    parsed = yaml.safe_load(new_raw)
except yaml.YAMLError as exc:
    raise SystemExit(f"ERROR: generated config.yaml failed YAML validation: {exc}")

if not isinstance(parsed, dict):
    raise SystemExit("ERROR: generated config.yaml root is not a mapping")
pg_parsed = (parsed.get("mcp_servers") or {}).get("papergraph")
if not isinstance(pg_parsed, dict) or pg_parsed.get("url") != mcp_url:
    raise SystemExit("ERROR: generated config.yaml missing expected mcp_servers.papergraph.url")
auth_val = (pg_parsed.get("headers") or {}).get("Authorization", "")
if "${PGIS_API_TOKEN}" not in str(auth_val):
    raise SystemExit("ERROR: generated config.yaml missing ${PGIS_API_TOKEN} placeholder")

if dry_run:
    diff = "".join(
        difflib.unified_diff(
            orig_raw.splitlines(keepends=True),
            new_raw.splitlines(keepends=True),
            fromfile=str(cfg_path),
            tofile=f"{cfg_path} (planned)",
        )
    )
    print(f"[dry-run] Would apply: {action}")
    if diff:
        print(diff.rstrip("\n"))
    raise SystemExit(0)

if cfg_path.exists():
    backup = cfg_path.with_name(f"{cfg_path.name}.bak-{int(time.time())}")
    shutil.copy2(cfg_path, backup)
    print(f"[ok] backed up {cfg_path} -> {backup}")

fd, tmp_name = tempfile.mkstemp(prefix=".config.pgis.", dir=str(cfg_path.parent))
tmp_path = Path(tmp_name)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(new_raw)
    if cfg_path.exists():
        os.chmod(tmp_path, cfg_path.stat().st_mode & 0o777)
    else:
        os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, cfg_path)
except Exception:
    tmp_path.unlink(missing_ok=True)
    raise

print(f"[ok] {cfg_path}: {action} (YAML validated)")
PY

# ── Step 4: Install SHA-256-verified papergraph-research skill ───────────────
echo "=== [4/5] Installing papergraph-research skill (${SKILL_REF}) ==="
SKILL_ARGS=(--hermes-home "${HERMES_HOME}")
if [[ "${DRY_RUN}" -eq 1 ]]; then
  SKILL_ARGS+=(--dry-run)
fi
if [[ "${SKILL_REF}" == "--local" ]]; then
  SKILL_ARGS+=(--local)
else
  SKILL_ARGS+=("${SKILL_REF}")
  if [[ -n "${SKILL_SHA256}" ]]; then
    SKILL_ARGS+=(--sha256 "${SKILL_SHA256}")
  elif [[ "${SKILL_REF}" == "${DEFAULT_SKILL_REF}" ]]; then
    SKILL_ARGS+=(--sha256 "${DEFAULT_SKILL_SHA256}")
  fi
fi
if [[ "${ALLOW_UNVERIFIED}" == "1" ]]; then
  SKILL_ARGS+=(--allow-unverified)
fi
"${SCRIPT_DIR}/update_skill.sh" "${SKILL_ARGS[@]}"

# ── Step 5: End-to-end verification ──────────────────────────────────────────
if [[ "${DRY_RUN}" -eq 1 ]]; then
  echo "=== [5/5] Dry run complete — no files were modified ==="
  exit 0
fi

if [[ "${SKIP_VERIFY}" -eq 0 ]]; then
  echo "=== [5/5] Running end-to-end verification ==="
  VERIFY_ARGS=(--url "${PGIS_BASE_URL}" --hermes-home "${HERMES_HOME}")
  if [[ -n "${CA_CERT}" ]]; then
    VERIFY_ARGS+=(--cacert "${CA_CERT}")
  fi
  "${SCRIPT_DIR}/verify_hermes_mcp.sh" "${VERIFY_ARGS[@]}"
else
  echo "=== [5/5] Skipping verification (--skip-verify) ==="
fi

cat <<'EOS'

=== Next steps ===
  1. Restart your Hermes session, or run:
       hermes mcp reconnect papergraph
     (cached pre-upgrade 8-tool manifests are not refreshed automatically)
  2. Confirm full tool discovery:
       hermes mcp test papergraph
  3. Rollback if needed:
       restore ~/.hermes/config.yaml.bak-* and SKILL.md.bak-*, or re-run
       update_skill.sh with the previous ref and --sha256 digest.
EOS
