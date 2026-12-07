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

## MCP Tools (14 Read-Only Tools)

| Tool | Purpose |
|---|---|
| `search_papers` | Hybrid Neo4j full-text + entity-graph + live SQLite delta paper search with provenance status |
| `search_concepts` | Search paper-local & canonical concepts, theorems, and algorithms with hub suppression & candidate senses |
| `expand_concept` | Bounded, hub-protected neighborhood expansion (1–2 hops) with disambiguation warnings & formal mechanisms |
| `find_evidence` | Extracted theorems (with `epistemic_class`/`proof_status`), algorithms, concepts, mechanisms, findings, and code |
| `find_connections` | Consolidated mechanism equivalences/bridges first, then bounded hub-filtered graph paths |
| `find_counterevidence` | Consolidated conflict/incompatibility edges, mechanism limitations, paper limitations, open questions, and bounds |
| `get_source_passage` | Verbatim PDF/OCR passages (including SHA-256 hash-repaired paths) or labeled extracted sections |
| `build_context` | Token-budgeted knowledge packet $K_q=(C,M,E,R,A,L,P)$ (`512`..`16384` tokens) |
| `resolve_concept` | Resolve a term or acronym to canonical scientific concepts and disambiguated multi-discipline senses |
| `search_mechanisms` | Search `FormalMechanism` records via FTS5 ranked by query match + fundamentality heuristic $F(m)$ |
| `find_equivalences` | Retrieve `symbolically_verified` (SymPy) and candidate mechanism equivalences/analogies with explicit mappings & assumptions |
| `get_mechanism` | Full structured `FormalMechanism` record: equations, SymPy normal forms, inputs/outputs, assumptions, invariants, DAG |
| `find_compositions` | Identify formally typed vs heuristic interface-compatible mechanism compositions |
| `get_provenance` | Source identity, verification status (`source_verified`, `neo4j_only`, `extraction_only`, etc.), and checkpoint lineage |

## Consolidation REST Endpoints (TUI & Local Diagnostics)

- `GET /api/consolidation/status` — live coverage stats, service state, backlog, throughput, provenance breakdown.
- `GET /api/consolidation/inspect` — ambiguous terms, candidate duplicate concepts, and verified/candidate equivalences.
- `POST /api/consolidation/control` — authenticated **localhost-only** control plane (`paused`, `rate_limit_per_min`, `backfill_batch_size`, `llm_enabled`).

## Paper Wizard TUI

Launch `wizard/target/release/paper-wizard` and switch to the **Intelligence** or **Consolidation** tabs:
- **Intelligence tab**: `s`/`x`/`r` (start/stop/restart PGIS), `h`/`F5` (health/refresh), `/` (test query), `c` (Hermes LAN config).
- **Consolidation tab**: `s`/`x`/`p` (start/stop/pause-or-resume consolidator), `+`/`-` (rate), `[`/`]` (batch size), `a`/`u`/`e` (activity/unresolved/equivalences), `/` (mechanism query), `r`/`F5` (refresh).

See also [`docs/CONSOLIDATION.md`](CONSOLIDATION.md) and [`docs/CONTAINERIZATION.md`](CONTAINERIZATION.md).
