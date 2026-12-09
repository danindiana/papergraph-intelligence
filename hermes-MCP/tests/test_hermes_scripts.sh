#!/usr/bin/env bash
# Automated test suite for hermes-MCP scripts against a local PGIS stub server.
# Exercises fresh install, idempotency, comment preservation, secret hygiene,
# checksum enforcement, error handling, dry-run, and verifier gates.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MCP_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
SCRIPTS="${MCP_DIR}/scripts"
TOKEN="pgis_test_token_1234567890abcdef"

TMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/hermes-mcp-test.XXXXXX")"
STUB_PID=""
cleanup() {
  if [[ -n "${STUB_PID}" ]]; then
    kill "${STUB_PID}" 2>/dev/null || true
    wait "${STUB_PID}" 2>/dev/null || true
  fi
  rm -rf "${TMP_ROOT}"
}
trap cleanup EXIT

PORT_FILE="${TMP_ROOT}/stub.port"
python3 "${SCRIPT_DIR}/pgis_stub.py" --token "${TOKEN}" --port-file "${PORT_FILE}" &
STUB_PID=$!

for _ in $(seq 1 30); do
  if [[ -s "${PORT_FILE}" ]]; then
    break
  fi
  sleep 0.1
done
PORT="$(cat "${PORT_FILE}")"
STUB_URL="http://127.0.0.1:${PORT}"

PASS=0
fail() {
  echo "FAIL: $*" >&2
  exit 1
}
pass() {
  PASS=$((PASS + 1))
  echo "[PASS] $*"
}

# 1. --help never prints shell code (E1, B2)
for s in update_skill.sh install_hermes_client.sh verify_hermes_mcp.sh; do
  help_out="$(bash "${SCRIPTS}/${s}" --help)"
  if grep -q 'set -euo pipefail' <<<"${help_out}"; then
    fail "${s} --help leaked shell code"
  fi
done
pass "All scripts --help output is clean (no shell code leaked)"

# 2. Missing value after flag produces clear exit 2 (E2)
if err_out="$(bash "${SCRIPTS}/install_hermes_client.sh" --token 2>&1)"; then
  fail "install_hermes_client.sh --token with no value should fail"
fi
grep -q 'requires a value' <<<"${err_out}" || fail "expected 'requires a value', got: ${err_out}"
pass "Value-taking options reject missing arguments cleanly"

# 3. update_skill.sh rejects invalid ref & checksum mismatch & unverified non-default ref (B1, B2)
H_BAD="${TMP_ROOT}/home_bad_ref"
if bash "${SCRIPTS}/update_skill.sh" --hermes-home "${H_BAD}" "../etc/passwd" >/dev/null 2>&1; then
  fail "update_skill.sh accepted path-traversal ref"
fi
[[ ! -d "${H_BAD}" ]] || fail "update_skill.sh created directory despite invalid ref"
if bash "${SCRIPTS}/update_skill.sh" --hermes-home "${H_BAD}" --local --sha256 "0000000000000000000000000000000000000000000000000000000000000000" >/dev/null 2>&1; then
  fail "update_skill.sh accepted mismatched sha256"
fi
pass "update_skill.sh rejects invalid refs and SHA-256 mismatches without touching disk"

# 4. --dry-run mutates zero files (D5)
H_DRY="${TMP_ROOT}/home_dry"
printf '%s\n' "${TOKEN}" | bash "${SCRIPTS}/install_hermes_client.sh" \
  --url "${STUB_URL}///mcp///" --token-stdin --ref --local --hermes-home "${H_DRY}" --dry-run >/dev/null
[[ ! -e "${H_DRY}/.env" && ! -e "${H_DRY}/config.yaml" ]] || fail "--dry-run created files"
pass "install_hermes_client.sh --dry-run mutates zero files and normalizes trailing slashes"

# 5. Fresh install via --token-stdin + verification (C2, C8, A2, F1, F5, H4)
H_FRESH="${TMP_ROOT}/home_fresh"
PACKET_OUT="${TMP_ROOT}/packet.json"
printf '  <%s>\r\n' "${TOKEN}" | bash "${SCRIPTS}/install_hermes_client.sh" \
  --url "${STUB_URL}///" --token-stdin --ref --local --hermes-home "${H_FRESH}" >/dev/null
[[ "$(stat -c '%a' "${H_FRESH}/.env")" == "600" ]] || fail ".env mode is not 600"
[[ "$(stat -c '%a' "${H_FRESH}/skills/research/papergraph-research/SKILL.md")" == "644" ]] || fail "SKILL.md mode is not 644"
JSON_OUT="$(PYTHONOPTIMIZE=1 bash "${SCRIPTS}/verify_hermes_mcp.sh" --hermes-home "${H_FRESH}" --require-markers --save-packet "${PACKET_OUT}" --json)"
python3 -c 'import json, sys; d=json.loads(sys.stdin.read()); assert d["ok"] is True and len(d["gates"]) == 6' <<<"${JSON_OUT}"
[[ "$(stat -c '%a' "${PACKET_OUT}")" == "600" ]] || fail "saved packet mode is not 600"
pass "Fresh install, token normalization, PYTHONOPTIMIZE=1 verify, --json, and 0600 packet save"

# 6. Idempotency: re-run produces byte-identical config.yaml and no backup (D1)
BEFORE_HASH="$(sha256sum "${H_FRESH}/config.yaml" | awk '{print $1}')"
bash "${SCRIPTS}/install_hermes_client.sh" \
  --url "${STUB_URL}" --ref --local --hermes-home "${H_FRESH}" --skip-verify >/dev/null
AFTER_HASH="$(sha256sum "${H_FRESH}/config.yaml" | awk '{print $1}')"
[[ "${BEFORE_HASH}" == "${AFTER_HASH}" ]] || fail "config.yaml changed on idempotent re-run"
if compgen -G "${H_FRESH}/config.yaml.bak-*" >/dev/null; then
  fail "idempotent re-run created unnecessary backup"
fi
pass "Idempotent re-run leaves config.yaml byte-identical with no spurious backup"

# 7. Comment-preserving merge over existing config.yaml with other mcp_servers (D1)
H_CMT="${TMP_ROOT}/home_comments"
mkdir -p "${H_CMT}"
chmod 700 "${H_CMT}"
cat > "${H_CMT}/config.yaml" <<'YAML'
# Top-level user comment MUST survive
model: qwen3:4b
# Section comment for MCP servers
mcp_servers:
  # Existing server comment
  github:
    url: http://localhost:9000/mcp
    enabled: true
# Trailing comment MUST survive
logging:
  level: info
YAML
printf '%s\n' "${TOKEN}" | bash "${SCRIPTS}/install_hermes_client.sh" \
  --url "${STUB_URL}" --token-stdin --ref --local --hermes-home "${H_CMT}" --skip-verify >/dev/null
grep -q '# Top-level user comment MUST survive' "${H_CMT}/config.yaml" || fail "top-level comment lost"
grep -q '# Existing server comment' "${H_CMT}/config.yaml" || fail "nested comment lost"
grep -q '# Trailing comment MUST survive' "${H_CMT}/config.yaml" || fail "trailing comment lost"
grep -q 'github:' "${H_CMT}/config.yaml" || fail "existing sibling mcp server lost"
compgen -G "${H_CMT}/config.yaml.bak-*" >/dev/null || fail "expected backup before modifying config.yaml"
pass "Comment-preserving merge kept all comments, sibling servers, and created backup"

# 8. Invalid YAML aborts BEFORE mutating .env (D2)
H_BADYAML="${TMP_ROOT}/home_badyaml"
mkdir -p "${H_BADYAML}"
printf 'bad: [unterminated\n' > "${H_BADYAML}/config.yaml"
if printf '%s\n' "${TOKEN}" | bash "${SCRIPTS}/install_hermes_client.sh" \
  --url "${STUB_URL}" --token-stdin --ref --local --hermes-home "${H_BADYAML}" --skip-verify >/dev/null 2>&1; then
  fail "installer should abort on invalid config.yaml"
fi
[[ ! -e "${H_BADYAML}/.env" ]] || fail "installer wrote .env despite invalid config.yaml"
pass "Invalid YAML aborts in preflight without writing .env"

# 9. Bad 401 token aborts BEFORE mutating disk (C8, D2)
H_BADTOK="${TMP_ROOT}/home_badtok"
if printf '%s\n' "pgis_wrong_token_999999999999" | bash "${SCRIPTS}/install_hermes_client.sh" \
  --url "${STUB_URL}" --token-stdin --ref --local --hermes-home "${H_BADTOK}" --skip-verify >/dev/null 2>&1; then
  fail "installer should abort on HTTP 401 token"
fi
[[ ! -e "${H_BADTOK}/.env" && ! -e "${H_BADTOK}/config.yaml" ]] || fail "installer mutated files on 401 token"
pass "Invalid token fails fast against /api/capabilities before writing files"

# 9b. R12: non-localhost host resolving to loopback fails closed in Step 0 preflight
if lb_out="$(printf '%s\n' "${TOKEN}" | bash "${SCRIPTS}/install_hermes_client.sh" \
  --url "http://127.0.0.2:${PORT}" --token-stdin --ref --local --hermes-home "${H_BADTOK}" --dry-run 2>&1)"; then
  fail "installer should reject non-localhost host resolving to loopback"
fi
grep -q 'Refusing to send PGIS Bearer token to loopback' <<<"${lb_out}" || fail "expected loopback refusal, got: ${lb_out}"
pass "Step 0 preflight fails closed on non-localhost loopback resolution (R12)"

# 10. Verifier security gates: C3 redaction, C5 whole-file scan, C6 perms, C9 duplicates, F2 401, F3 stale skill
# C6: permissive .env fails by default, passes with --lenient
chmod 644 "${H_FRESH}/.env"
if bash "${SCRIPTS}/verify_hermes_mcp.sh" --hermes-home "${H_FRESH}" >/dev/null 2>&1; then
  fail "verify should fail on 0644 .env"
fi
bash "${SCRIPTS}/verify_hermes_mcp.sh" --hermes-home "${H_FRESH}" --lenient >/dev/null
chmod 600 "${H_FRESH}/.env"

# C9: duplicate PGIS_API_TOKEN fails
cp "${H_FRESH}/.env" "${H_FRESH}/.env.orig"
printf 'PGIS_API_TOKEN=%s\n' "${TOKEN}" >> "${H_FRESH}/.env"
if bash "${SCRIPTS}/verify_hermes_mcp.sh" --hermes-home "${H_FRESH}" >/dev/null 2>&1; then
  fail "verify should fail on duplicate PGIS_API_TOKEN"
fi
mv "${H_FRESH}/.env.orig" "${H_FRESH}/.env"
chmod 600 "${H_FRESH}/.env"

# C5: whole-file pgis_ leak in comment fails
cp "${H_FRESH}/config.yaml" "${H_FRESH}/config.yaml.orig"
printf '\n# leaked pgis_secret_here\n' >> "${H_FRESH}/config.yaml"
if bash "${SCRIPTS}/verify_hermes_mcp.sh" --hermes-home "${H_FRESH}" >/dev/null 2>&1; then
  fail "verify should fail on literal pgis_ anywhere in config.yaml"
fi

# C3: custom non-pgis_ hardcoded Authorization header is redacted in error output
# shellcheck disable=SC2016
sed 's/\${PGIS_API_TOKEN}/SUPER_SECRET_CUSTOM_99999/' "${H_FRESH}/config.yaml.orig" > "${H_FRESH}/config.yaml"
if c3_out="$(bash "${SCRIPTS}/verify_hermes_mcp.sh" --hermes-home "${H_FRESH}" 2>&1)"; then
  fail "verify should fail when Authorization omits placeholder"
fi
if grep -q 'SUPER_SECRET_CUSTOM_99999' <<<"${c3_out}"; then
  fail "verify leaked raw Authorization secret in error output: ${c3_out}"
fi
mv "${H_FRESH}/config.yaml.orig" "${H_FRESH}/config.yaml"

# F3: stale v0.2.0 skill fails
cp "${H_FRESH}/skills/research/papergraph-research/SKILL.md" "${H_FRESH}/SKILL.orig"
sed -i 's/^version: .*/version: 0.2.0/' "${H_FRESH}/skills/research/papergraph-research/SKILL.md"
if bash "${SCRIPTS}/verify_hermes_mcp.sh" --hermes-home "${H_FRESH}" >/dev/null 2>&1; then
  fail "verify should fail on stale skill v0.2.0"
fi
mv "${H_FRESH}/SKILL.orig" "${H_FRESH}/skills/research/papergraph-research/SKILL.md"
pass "Verifier enforces C3 redaction, C5 whole-file scan, C6 perms, C9 duplicates, and F3 min skill version"

echo "=== All ${PASS} hermes-MCP script test groups passed ==="
