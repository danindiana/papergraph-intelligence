#!/usr/bin/env bash
# Generate a self-signed TLS certificate for LAN HTTPS transport on PGIS.
# Usage:
#   ./scripts/pgis_tls_cert.sh [LAN_IP]
# Then start PGIS with:
#   PGIS_SSL_CERTFILE=~/.config/paper_processor/pgis.crt \
#   PGIS_SSL_KEYFILE=~/.config/paper_processor/pgis.key \
#   ./scripts/pgis.sh start

set -euo pipefail

CONF_DIR="${HOME}/.config/paper_processor"
LAN_IP="${1:-$(hostname -I | awk '{print $1}')}"
mkdir -p "${CONF_DIR}"

openssl req -x509 -newkey rsa:2048 -nodes \
  -keyout "${CONF_DIR}/pgis.key" \
  -out "${CONF_DIR}/pgis.crt" \
  -days 365 \
  -subj "/CN=papergraph-intelligence" \
  -addext "subjectAltName=IP:127.0.0.1,IP:${LAN_IP},DNS:localhost"

chmod 600 "${CONF_DIR}/pgis.key"
echo "Generated TLS cert: ${CONF_DIR}/pgis.crt (SAN: 127.0.0.1, ${LAN_IP}, localhost)"
