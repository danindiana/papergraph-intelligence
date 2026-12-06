# PaperGraph Intelligence Service (PGIS)

PGIS exposes the live Paper Processor Neo4j knowledge graph and SQLite document store as an authenticated, read-only **Model Context Protocol (MCP)** service over the LAN so heterogeneous local LLMs and Hermes Agent clients can consult continuously acquired scientific knowledge without modifying model weights or interrupting `paper_proc`.

## Quick Start

PGIS operates completely independently of `paper_proc` (starting, stopping, or restarting PGIS never touches paper ingestion):

```bash
# Start PGIS in the background on 0.0.0.0:8787
./scripts/pgis.sh start

# Check health & live graph/freshness/telemetry status
./scripts/pgis.sh health
./scripts/pgis.sh status

# Stop or restart PGIS
./scripts/pgis.sh stop
./scripts/pgis.sh restart
```

Or run in the foreground:

```bash
.venv/bin/python -m pgis serve --host 0.0.0.0 --port 8787
```

An optional systemd user service is provided at `configs/pgis.service`. For HTTPS over LAN, generate a self-signed certificate with `./scripts/pgis_tls_cert.sh` and set `PGIS_SSL_CERTFILE` and `PGIS_SSL_KEYFILE`.

## Authentication

On first start, PGIS generates a random Bearer token stored with mode `0600` at `~/.config/paper_processor/pgis.token` (override via `PGIS_API_TOKEN` or `PGIS_TOKEN_FILE`).

```bash
.venv/bin/python -m pgis token --show
```

Keep PGIS bound to your LAN only — do **not** expose port `8787` or Neo4j (`7687`/`7474`) to the public internet.

## Connecting Hermes Agent Clients Across the LAN

Print ready-to-copy client instructions from the host:

```bash
.venv/bin/python -m pgis hermes-config
```

On each LAN machine running Hermes Agent:

1. Put the token in `~/.hermes/.env` (chmod `600`):
   ```bash
   PGIS_API_TOKEN="pgis_<token-from-host>"
   ```
2. Add the MCP server to `~/.hermes/config.yaml` (see `configs/hermes_mcp_example.yaml`):
   ```yaml
   mcp_servers:
     papergraph:
       url: http://<HOST_LAN_IP>:8787/mcp
       headers:
         Authorization: "Bearer ${PGIS_API_TOKEN}"
       connect_timeout: 15
       timeout: 30
       enabled: true
   ```
   Or register via CLI:
   ```bash
   hermes mcp add papergraph --url http://<HOST_LAN_IP>:8787/mcp --auth header
   hermes mcp test papergraph
   ```
3. Install the reusable research skill on the client:
   ```bash
   mkdir -p ~/.hermes/skills/research/papergraph-research
   cp skills/papergraph-research/SKILL.md ~/.hermes/skills/research/papergraph-research/SKILL.md
   ```

## Non-Tool-Calling Local Models (Retrieval-First Context Injection)

Local Ollama models without reliable native tool calling can request a token-budgeted knowledge packet via `POST /api/context` or the CLI helper:

```bash
# Print a 2048-token knowledge packet
.venv/bin/python -m pgis.ollama_augment --budget 2048 "How does linear attention avoid quadratic scaling?"

# Inject the packet directly into a local Ollama model
.venv/bin/python -m pgis.ollama_augment --model qwen3:8b --budget 2048 "How does linear attention avoid quadratic scaling?"
```

## MCP Tools

| Tool | Purpose |
|---|---|
| `search_papers` | Hybrid Neo4j full-text + entity-graph + live SQLite delta paper search |
| `search_concepts` | Search concepts, theorems, and algorithms with definitions & defining papers |
| `expand_concept` | Bounded, hub-protected neighborhood expansion (1–2 hops) |
| `find_evidence` | Extracted theorems, algorithms, concepts, paper findings, and optional C++ code |
| `find_connections` | Hub-filtered bounded paths between two concepts or papers |
| `find_counterevidence` | Documented limitations, failure modes, assumptions, open questions, and bounds |
| `get_source_passage` | Verbatim PDF/OCR passages (strictly by DB `paper_hash`) or labeled extracted sections |
| `build_context` | Token-budgeted knowledge packet $K_q=(C,E,R,A,L,P)$ (`512`..`16384` tokens) |

## Paper Wizard TUI

Launch `wizard/target/release/paper-wizard` and switch to the **Intelligence** tab:
- `s` / `x` / `r`: Start / Stop / Restart PGIS
- `h` / `F5`: Health check & refresh graph/freshness/latency metrics
- `/`: Run a live scientific retrieval query
- `c`: Display Hermes Agent LAN client configuration
