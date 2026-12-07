# PaperGraph

<p align="center">
  <img src="docs/logo.png" alt="PaperGraph logo" width="600">
</p>

<p align="center">
  <a href="https://github.com/danindiana/paper-graph/actions/workflows/lint.yml"><img src="https://github.com/danindiana/paper-graph/actions/workflows/lint.yml/badge.svg" alt="Lint & Test Status"></a>
  <a href="https://github.com/danindiana/paper-graph/releases"><img src="https://img.shields.io/github/v/release/danindiana/paper-graph?style=flat-square" alt="Latest Release"></a>
  <a href="https://python.org"><img src="https://img.shields.io/badge/python-3.10+-blue.svg?style=flat-square" alt="Python Version"></a>
  <a href="https://ubuntu.com"><img src="https://img.shields.io/badge/OS-Ubuntu_Linux-E95420.svg?style=flat-square&logo=ubuntu" alt="Ubuntu"></a>
  <a href="https://nvidia.com"><img src="https://img.shields.io/badge/GPU-RTX_5080_|_3080-76B900.svg?style=flat-square&logo=nvidia" alt="NVIDIA GPUs"></a>
  <a href="#vram-residency--swap-optimization"><img src="https://img.shields.io/badge/VRAM-Zero--Swap_Concurrency-9cf.svg?style=flat-square" alt="Zero-Swap Concurrency"></a>
  <a href="https://ollama.com"><img src="https://img.shields.io/badge/ollama-resident-orange.svg?style=flat-square" alt="Ollama Resident"></a>
  <a href="https://neo4j.com"><img src="https://img.shields.io/badge/neo4j-graph-blue.svg?style=flat-square" alt="Neo4j Graph"></a>
  <a href="https://neo4j.com"><img src="https://img.shields.io/badge/neo4j-docker-blue.svg?style=flat-square&logo=docker" alt="Neo4j via Docker"></a>
  <a href="#papergraph-intelligence-service-pgis--lan-scientific-mcp-server"><img src="https://img.shields.io/badge/MCP-PGIS_LAN_Server-00FF41.svg?style=flat-square" alt="PGIS MCP Server"></a>
  <a href="https://github.com/danindiana/paper-graph/actions/workflows/lint.yml"><img src="https://img.shields.io/badge/rust-clippy-DEA584.svg?style=flat-square&logo=rust" alt="Rust TUI Clippy"></a>
  <a href="https://github.com/facebookresearch/faiss"><img src="https://img.shields.io/badge/vector_search-FAISS-red.svg?style=flat-square" alt="FAISS Vector Search"></a>
  <a href="https://huggingface.co/BAAI/bge-m3"><img src="https://img.shields.io/badge/embeddings-BAAI%2Fbge--m3-9cf.svg?style=flat-square" alt="bge-m3 Embeddings"></a>
  <a href="https://opensource.org/licenses/MIT"><img src="https://img.shields.io/badge/license-MIT-green.svg?style=flat-square" alt="License"></a>
</p>

A local-first pipeline designed to process a corpus of AI/ML research paper PDFs into structured, high-fidelity study dossiers. It performs text extraction, map-reduce summarization, symbolic logic refactoring,C++ implementation generation, Graphviz diagram parsing, and critical analysis.

This repository includes a specialized **VRAM Concurrent Resident Fork** and a split-instance launcher designed to achieve **Zero-Swap Concurrency** on multi-GPU setups, as well as the **PaperGraph Intelligence Service (PGIS)** — an authenticated, read-only LAN **Model Context Protocol (MCP)** server that lets Hermes Agent clients and heterogeneous local LLMs consult the continuously growing Neo4j + SQLite scientific knowledge graph without modifying neural weights or interrupting ingestion.

---

> **New to PaperGraph?** Check out the [Overview for Researchers](docs/OVERVIEW.md) to learn exactly what it does, why it's useful, and what hardware you need to run it.

---

## `paper-wizard` — the Rust TUI

Built automatically by `install.sh`/`setup_paper_processor.sh` (or manually: `cargo build --release --manifest-path wizard/Cargo.toml`), `paper-wizard` is a modular **10-tab** Ratatui dashboard (`wizard/src/{main,theme,intelligence,consolidation}.rs`) over the whole pipeline and its surrounding infrastructure: live GPU/Ollama/Neo4j environment probes, a recursive corpus scan with a progress bar, a form-driven config editor, a scrolling live log, Neo4j node/edge counts and disk usage, listening-port/service visibility, Docker container status, live PGIS MCP management & test queries, continuous **Scientific Knowledge Consolidation** monitoring/controls, and full multi-instance process control (stop/force-kill/pause/resume/restart — including pipelines started outside the TUI itself, e.g. via `nohup`).

| Overview | Scan |
|---|---|
| ![paper-wizard Overview tab](docs/screenshots/wizard-overview.png) | ![paper-wizard Scan tab](docs/screenshots/wizard-scan.png) |

| Config | Run |
|---|---|
| ![paper-wizard Config tab](docs/screenshots/wizard-config.png) | ![paper-wizard Run tab](docs/screenshots/wizard-run.png) |

| Graphs | Networking |
|---|---|
| ![paper-wizard Graphs tab](docs/screenshots/wizard-graphs.png) | ![paper-wizard Networking tab](docs/screenshots/wizard-networking.png) |

| Docker | Help |
|---|---|
| ![paper-wizard Docker tab](docs/screenshots/wizard-docker.png) | ![paper-wizard Help tab](docs/screenshots/wizard-help.png) |

* **Overview / Scan / Config / Run**: environment health checks, a recursive corpus scan with progress, a form-driven config editor, and a live log for the run itself.
* **Graphs**: every Neo4j container detected on the host — node/edge counts (via Neo4j's HTTP Cypher endpoint), data size/location — plus this project's own SQLite data size, disk usage, and CosmosGL's systemd/port status.
* **Networking**: every project-relevant port's live bind state (via `sudo ss -tlnp`), including PGIS (`:8787`), ports that are documented but not currently listening, and any other listening port not in the known list.
* **Docker**: every container on the host, running or stopped, live from `docker ps -a`.
* **Intelligence (PGIS)**: live status of the PaperGraph Intelligence Service (`:8787`), LAN/local MCP endpoints, Neo4j connectivity, node/relationship counts, Neo4j + SQLite freshness timestamps, query/latency telemetry, active MCP clients, and interactive controls to **start** (`s`), **stop** (`x`), **restart** (`r`), **health-check** (`h`/`F5`), run a live scientific retrieval **test query** (`/`), or display **Hermes Agent LAN config** (`c`).
* **Consolidation (`paper_consolidator`)**: live status of the independent CPU-first scientific knowledge consolidation daemon (`G_2`/`G_3`/`G_4`), consolidated vs awaiting paper backlog, canonical/ambiguous/candidate-duplicate concept counts, formal mechanisms & seed primitives, verified vs candidate equivalences, source provenance coverage, throughput, local LLM usage, last checkpoint, inspection views (`a` activity, `u` unresolved/ambiguous concepts, `e` equivalences), interactive formal mechanism search (`/`), and live controls (`s` start, `x` stop, `p` pause/resume, `+`/`-` rate, `[`/`]` batch size).
* **Run tab process control**: select any detected pipeline instance — this TUI's own launch, or one started externally — with `←`/`→`, then **stop** (`S`, graceful `SIGTERM` escalating to `SIGKILL`), **force-kill** (`X`), **pause**/**resume** (`P`/`R`, raw `SIGSTOP`/`SIGCONT`), **restart** (`Enter`, graceful stop then relaunch using the Run tab's current Config), or jump straight to editing `papers_dir` (`D`).

### The Graph Itself

Both browser dashboards — `neo4j_viz/webgl.html` (3D force-directed, `neo4j-driver` over Bolt) and `neo4j_viz/cosmos_dashboard.html` (CosmosGL, GPU-precomputed layout over HTTP) — rendering live production data:

| webgl.html | CosmosGL |
|---|---|
| ![webgl.html rendering a live neighborhood of the production graph](docs/screenshots/webgl-production-graph.jpg) | ![CosmosGL rendering a slice of the production graph](docs/screenshots/cosmosgl-production-graph.jpg) |

---

## Technical Features

* **`paper_core/` (Shared Core)**: Single source of truth for extraction prompts (including bibliographic metadata and epistemic tags), sliding-window chunking, and Graphviz diagram parsing/rendering shared across all 4 processor scripts (`paper_proc_smrtevict.py`, `paper_processor.py`, `paper_processor_dir.py`, `vram_resident_processor.py`).
* **`paper_consolidator/` (Continuous Knowledge Consolidator)**: Independent CPU-first daemon progressively consolidating paper-local extractions (`G_1`) into canonical concepts & multi-sense disambiguation (`G_2`), formal scientific mechanisms & 25 seed primitives (`G_3`), and SymPy-verified / evidence-bearing typed scientific relationships (`G_4`), backed by batched SQLite WAL transactions, FTS5 full-text indexes, declarative YAML ontologies (`configs/ontologies/`), incremental Neo4j projection, dynamic `MechanismMiner`, optional CPU/LAN embeddings, and O(1) SHA-256 `pdf_inventory` provenance repair.
* **`Dockerfile.intel` & `docker-compose.intel.yml` (CPU Intelligence Stack)**: Optional containerized deployment for PGIS, `paper_consolidator`, and visualization dashboards with non-root execution, `:ro` volume mounts, cgroup CPU/RAM limits, and healthchecks (keeping GPU ingestion native). See [`docs/CONTAINERIZATION.md`](docs/CONTAINERIZATION.md).
* **`scripts/neo4j_maintenance.py`**: Opt-in, dry-run-first Neo4j compaction utility to audit and safely clean up legacy parallel `DEFINES` edges or duplicate-hash `:Paper` nodes.
* **`paper_processor.py` (Main)**: Sequential single-instance processing.
* **`vram_resident_processor.py` (Concurrent Fork)**: Multi-endpoint routing script optimized to run split model endpoints simultaneously, eliminating VRAM loading churn.
* **`neo4j_viz/` (Dashboard Web App)**: Real-time Neo4j interactive visualization interface supporting Light/Dark modes, Graphviz SVG rendering, and completely offline portable `.json` graph state exports. Includes an Interactive Control Panel with:
  * **Physics Tuning**: Live sliders for Gravity, Repulsion, and Integration Speed.
  * **Visualization FX**: Focus Mode (egocentric views), Hubs Mode (degree centrality sizing), Tree Layouts, Orbit physics (drift-free rigid body rotation), and a Radar Minimap.
* **`neo4j_viz/cosmos_*` (CosmosGL Dashboard)**: A second, complementary Neo4j visualization built on [`@cosmos.gl/graph`](https://github.com/cosmosgl/graph), served on port **8686** alongside the main dashboard on 8585. Both read the same live `paper-processor-neo4j` instance. Renders points/links from GPU-precomputed ForceAtlas2 positions (`compute_layout.py`) with client-side simulation disabled, so the full graph — currently ~15K nodes / ~1.2M edges — stays responsive to pan/zoom/hover without running physics in the browser. **Double-click any node** to open a detail panel (definition/statement/pseudocode/code/etc., pulled straight from Neo4j); double-clicking a `Paper` node also tries to open its source PDF in a new tab (`pdf_path`, looked up server-side by node id — if the source file has since been moved or archived, it 404s with an explanation instead of failing silently, and the detail panel still shows the paper's stored summary regardless). Runs as a **systemd service** (`cosmos-dashboard.service`, `Restart=always`), with its up/down state broadcast via `wall`, shown at login via `/etc/update-motd.d/96-cosmosgl-status`, and surfaced by `vram_wizard.py` / `paper_processor_dir.py` at startup.
* **`installers/` & `snapshot_db.sh`**: Multi-platform deployment tools (`apt`, `brew`, `winget`) and native Neo4j snapshot management.
* **`vram_wizard.py` (CLI Wizard)**: Interactive Python terminal dashboard tool to configure directories, endpoints, scope, launch processes, and create database snapshots.
* **`telemetry_monitor.py` (Profiler)**: Zero-dependency live CPU, RAM, Disk, and dual-GPU telemetry terminal monitor.
* **`wizard/` (TUI Wizard)**: Rust-based Ratatui terminal dashboard that scans the corpus, configures runs, and streams logs with ANSI syntax highlighting.

Everything runs locally; there is no third-party cloud dependency.

---

## PaperGraph Intelligence Service (PGIS v0.2) & Scientific Knowledge Consolidation

PGIS (`pgis/`) turns the live Paper Processor Neo4j knowledge graph, SQLite document store, and consolidated derived store (`consolidation.db`) into a persistent, mechanism-centric scientific memory accessible across your LAN via authenticated **Streamable HTTP MCP** (`/mcp`, port **8787**) and REST (`/api/*`), while operating completely independently of the continuously running `paper_proc` ingestion process.

* **Live & Zero-Restart**: Queries live Neo4j (`READ_ACCESS`) backed by native Lucene `FULLTEXT` indexes, read-only SQLite `papers.db` (`mode=ro`), and read-only SQLite FTS5 `consolidation.db` (`mode=ro`) with a freshness-watermarked TTL cache — newly ingested and consolidated papers become searchable immediately.
* **Bounded, Hub-Protected & Disambiguated**: Parameterized Cypher with 8s query timeouts, automatic suppression of lexical noise hubs (`""`, single-char variables, substring traps like `TIO`/`ENT`/`TIN`), word-boundary `lexical_v2` sync, and multi-sense disambiguation (`Diffusion`, `Consolidation`, `Replay`, `LBA`, `BNN`) that refuses to absorb unrelated scientific mechanisms.
* **Token-Budgeted Knowledge Packets ($K_q = (C, M, E, R, A, L, P)$)**: Deterministic CPU-only context construction strictly bounded to `512`..`16384` tokens incorporating canonical concepts, disambiguated senses, formal mechanisms, SymPy-verified mappings, assumptions, limitations, verification gaps, and guaranteed verbatim provenance inside untrusted-data delimiters.
* **14 Read-Only Agent Tools** (no raw Cypher exposed):
  * Core retrieval: `search_papers`, `search_concepts`, `expand_concept`, `find_evidence`, `find_connections`, `find_counterevidence`, `get_source_passage`, `build_context`.
  * Mechanism-centric & consolidation: `resolve_concept`, `search_mechanisms`, `find_equivalences`, `get_mechanism`, `find_compositions`, `get_provenance`.
* **Hermes Agent & Local Ollama Ready**: Ships the updated v0.3 research skill ([`skills/papergraph-research/SKILL.md`](skills/papergraph-research/SKILL.md)), client configuration examples ([`configs/hermes_mcp_example.yaml`](configs/hermes_mcp_example.yaml)), systemd user units ([`configs/pgis.service`](configs/pgis.service), [`configs/paper-consolidator.service`](configs/paper-consolidator.service)), optional LAN TLS cert generator ([`scripts/pgis_tls_cert.sh`](scripts/pgis_tls_cert.sh)), and `python -m pgis.ollama_augment` for non-tool-calling models.

```bash
# Start independent Knowledge Consolidator (CPU-first, zero GPU contention)
./scripts/consolidator.sh start
./scripts/consolidator.sh status

# Start PGIS independently of paper_proc (auto-generates 0600 Bearer token)
./scripts/pgis.sh start
./scripts/pgis.sh status

# Print LAN Hermes Agent client setup instructions
.venv/bin/python -m pgis hermes-config

# Retrieval-first context packet for non-tool-calling local models
.venv/bin/python -m pgis.ollama_augment --budget 2048 "How is softmax normalization related to the Boltzmann distribution?"
```

See [`docs/PGIS.md`](docs/PGIS.md), [`docs/CONSOLIDATION.md`](docs/CONSOLIDATION.md), and [`docs/CONTAINERIZATION.md`](docs/CONTAINERIZATION.md) for full deployment, ontology customization, and container instructions.

---

## System Diagrams & Architecture

### 1. System Architecture
The Python pipeline coordinates text extraction, chunking, and stage completions, querying Ollama APIs.
![system architecture](docs/diagrams/01_architecture.png)

### 2. Per-Paper Processing Flow
PDFs are processed through an iterative pipeline. Checking metadata checkpoints ensures resume-on-interruption capability.
![per-paper flow](docs/diagrams/02_per_paper_flow.png)

### 3. Model Auto-Routing
Page counts pick the model tier. The C++ examples stage runs on a code-specialized candidate.
![model routing](docs/diagrams/03_model_routing.png)

### 4. Hardware Topology & VRAM Pinned Allocation
In Concurrent Resident mode, GPU resources are isolated. GPU 0 pins the primary reasoning model, and GPU 1 pins the code-generation model, avoiding cross-GPU overhead.
![hardware topology](docs/diagrams/05_hardware_topology.png)

### 5. Split-Instance Network Topology
To enforce physical VRAM isolation, twin Ollama daemons run on separate ports, restricted to single GPUs using `CUDA_VISIBLE_DEVICES`.
![network topology](docs/diagrams/06_split_network_topology.png)

### 6. I/O Disk Reads: Swapping vs. Pinned Residency
In standard scheduling, switching between large models triggers high SSD read rates and 30–60 second loading penalties. Concurrent pinning reduces model loading times to **0 seconds** after startup.
![io disk residency](docs/diagrams/07_io_disk_residency.png)

### 7. CosmosGL Dashboard Architecture
The companion dashboard (`neo4j_viz/cosmos_*`, port 8686) is a thin `cosmos_server.py` HTTP layer over the same live `paper-processor-neo4j` graph the 8585 `webgl.html` dashboard reads — both consume GPU-precomputed `fx`/`fy` positions from `compute_layout.py` rather than running physics client-side.
![CosmosGL dashboard architecture](docs/diagrams/10_cosmosgl_dashboard_architecture.png)

### 8. Double-Click a Node: Detail Modal / Source PDF
Since `@cosmos.gl/graph` has no native double-click event, the frontend detects two clicks on the same point within 400ms. Every node type opens a detail modal built from its Neo4j properties; a `Paper` node also attempts to open its source PDF, looked up server-side by node id — many have since been moved or archived post-processing, so a missing file 404s with an explanation instead of failing silently.
![double-click node detail flow](docs/diagrams/11_node_double_click_flow.png)

### 9. CosmosGL Dashboard: systemd, wall, motd, and entry-point notices
`cosmos-dashboard.service` runs the dashboard under systemd (`Restart=always`, boots after `paper-processor-neo4j.service`) instead of being started by hand. Its start/stop lifecycle broadcasts a `wall` message to every open terminal, `/etc/update-motd.d/96-cosmosgl-status` shows live status on every login, and both `vram_wizard.py` and `paper_processor_dir.py` print a status line so the dashboard is never a silent surprise. See `docs/ARCHITECTURE.md` → "CosmosGL Dashboard" for the full unit file and rationale.
![CosmosGL systemd, wall, motd, and entry-point notices](docs/diagrams/12_cosmosgl_systemd_notifications.png)

### 10. Session Archiving
Semantic search + a knowledge graph over a folder of dated session logs (originally built here as `session_archive/`, sharing this repo's Neo4j graph) has been extracted into its own standalone, containerized project: **[`sessionarchive`](https://github.com/danindiana/sessionarchive)**. It bundles its own Neo4j (trading the automatic `Concept` cross-linking with this repo's papers for full portability), packages `ingest`/`query`/`label` as one Docker image with a single CLI, and includes `--like SLUG` ("more like this" similarity) and `--rerank` (relevance-probe re-ranking, a pattern ported from the sibling `militia-classifier` project). See that repo for setup, usage, and architecture docs.

### 11. Neo4j Sync Decoupling
`neo4j_viz/neo4j_importer.py` used to do per-paper node MERGE and corpus-wide relationship inference in one subprocess call sharing a single 120s timeout. At this corpus's size the relationship pass alone measured 141s for a 129-paper batch, so every periodic sync was failing. The two are now decoupled onto independent threads, locks, cadences, and timeouts (`--mode nodes` every 5 min / 90s budget; `--mode relationships` every 30 min / 900s budget), linked by a `Paper.relationships_synced` flag. See `docs/ARCHITECTURE.md` → "Neo4j Sync" for the full writeup.
![Neo4j sync decoupling](docs/diagrams/13_neo4j_sync_decoupling.png)

### 12. Paper Node Identity Fix
Paper nodes were merged on filename (`MERGE (p:Paper {name: $name})`), so two different papers sharing a generic scraped name (`document.pdf`, `main.pdf`, `thesis.pdf`, …) collided onto one node, each sync overwriting the last — found in 100 filenames (231 of 32,115 papers). The merge key is now `paper_hash` (content SHA-256), matching the SQLite identity; the fix is self-healing, with no backfill script needed.
![Paper node identity fix](docs/diagrams/14_paper_identity_hash_vs_name.png)

### 13. PGIS Continuous Acquisition & LAN MCP Architecture
PGIS decouples continuous scientific ingestion (`paper_proc_smrtevict.py` + Ollama) from multi-client LAN consumption. Read-only Neo4j (`READ_ACCESS`) and read-only SQLite (`mode=ro`) feed an authenticated Streamable HTTP MCP server (`0.0.0.0:8787`) serving Hermes Agent workstations, non-tool-calling Ollama models, and the `paper-wizard` Intelligence tab simultaneously.
![PGIS LAN architecture](docs/diagrams/15_pgis_lan_architecture.png)

### 14. PGIS Hybrid Retrieval, Hub Protection & Live Delta Freshness
Each query passes through a freshness-watermarked TTL cache and Lucene sanitizer into 4 parallel Neo4j BM25 full-text indexes plus hub-protected bounded graph expansion (excluding empty/short names and super-hubs above `max_hub_degree`), then enriches from SQLite by `paper_hash` and merges brand-new papers ingested since the last Neo4j sync tick — with zero service restarts.
![PGIS hybrid retrieval flow](docs/diagrams/16_pgis_hybrid_retrieval_flow.png)

### 15. Token-Budgeted Scientific Knowledge Packet $K_q = (C, E, R, A, L, P)$
`build_context` deterministically allocates token budgets (`512`..`16384`) on CPU across Concepts, Evidence, Relationships, Assumptions, Limitations, and guaranteed Provenance, wrapping retrieved corpus text in untrusted-data boundaries so smaller and larger local models alike gain grounded scientific context without weight updates.
![PGIS knowledge packet budget](docs/diagrams/17_pgis_knowledge_packet_budget.png)

### 16. Hermes Agent + PaperGraph Scientific Reasoning Loop
Installed via `skills/papergraph-research/SKILL.md`, Hermes Agents automatically recognize scientific and engineering tasks, retrieve an initial token-budgeted packet via `build_context`, run at most 1–3 bounded follow-up tool calls when gaps remain (`resolve_concept`, `search_mechanisms`, `find_equivalences`, `expand_concept`, `find_connections`, `find_counterevidence`, `get_source_passage`), and fall back to retrieval-first injection (`python -m pgis.ollama_augment`) for models without native tool calling.
![Hermes reasoning loop](docs/diagrams/18_pgis_hermes_reasoning_loop.png)

### 17. Progressive Scientific Knowledge Consolidation ($G_0 \cup G_1 \cup G_2 \cup G_3 \cup G_4$)
The independent CPU-first `paper_consolidator` service preserves the source (`G_0`) and paper-local (`G_1`) layers untouched while progressively building canonical concepts & disambiguated senses (`G_2`), formal scientific mechanisms & 25 seed primitives (`G_3`), and SymPy-verified / evidence-bearing scientific relationships (`G_4`).
![Knowledge consolidation layers](docs/diagrams/19_knowledge_consolidation_layers.png)

### 18. Mechanism-Centric Retrieval, Disambiguation & Context Packet $K_q = (C, M, E, R, A, L, P)$
PGIS v0.2 routes scientific queries through 14 read-only MCP tools guarded by multi-sense ambiguity checks, SymPy verification separation (`symbolically_verified` vs `STRUCTURALLY_ANALOGOUS_TO` vs `llm_proposed`), and lexical super-hub suppression.
![Mechanism-centric retrieval](docs/diagrams/20_mechanism_centric_retrieval_and_disambiguation.png)

### 19. Modular Codebase & CPU-Containerized Intelligence Topology
Shared `paper_core/` unifies all 4 processor scripts on the GPU host, while the CPU intelligence stack (`pgis`, `paper-consolidator`, optional dashboards) can run either natively or inside resource-capped Docker containers (`docker-compose.intel.yml`) alongside Neo4j and the modular 10-tab Rust `paper-wizard`.
![Modular and containerized topology](docs/diagrams/21_modular_containerized_topology.png)

---

## VRAM Residency & Swap Optimization

### The Problem
When running large models (e.g. `nemotron-3-nano-30b-small` ~24GB and `qwen3-coder:30b` ~18GB), the combined weight footprint (42 GB) exceeds the workstation's physical VRAM capacity (26 GB). As the pipeline transitions between abstract reasoning and C++ code generation, Ollama evicts the inactive model and reads the target model from disk, introducing a **1–2 minute swap penalty per paper**.

### The Solution: Pinned Concurrency
By sizing down the models to fit concurrently inside VRAM and binding Ollama daemons to specific GPUs, we keep both models resident in memory:
1. **GPU 0 (RTX 5080, 16GB)**: Load `deepseek-r1:14b-qwen-distill-q8_0` (VRAM: ~15 GB) on Port **11434**.
2. **GPU 1 (RTX 3080, 10GB)**: Load `qwen2.5-coder:14b` (VRAM: ~9 GB) on Port **11435**.

---

## Getting Started

### 1. One-Line Install (Linux)
```bash
curl -fsSL https://raw.githubusercontent.com/danindiana/paper-graph/main/install.sh | bash
```
Clones the repo to `~/paper-graph` (override with `PAPERGRAPH_DIR=/your/path`) and runs the full environment setup: system packages (`graphviz`, `tesseract-ocr`, `python3-venv`), a `.venv` with every Python dependency, [Ollama](https://ollama.com/) (installed if missing), a Neo4j startup hint via the repo's own `neo4j_viz/docker-compose.yml`, a GPU check, and the Rust `paper-wizard` TUI build.

Prefer to read a script before piping it into `bash`? That's a reasonable instinct — inspect it first:
```bash
curl -fsSL https://raw.githubusercontent.com/danindiana/paper-graph/main/install.sh -o install.sh
less install.sh      # review it
bash install.sh
```
Already have the repo cloned? Just run `./setup_paper_processor.sh` directly — `install.sh` detects an existing checkout and delegates to the same script.

### 2. Prerequisites
* **OS**: Linux (Ubuntu 22.04+ recommended)
* **GPU**: Dual-GPU pool (NVIDIA RTX 5080 + RTX 3080 or equivalent) — hardware the installer can check for but not provide
* **API**: [Ollama](https://ollama.com/) running locally — installed automatically by step 1 if missing

### 3. Spawning Split Endpoints
To start the isolated, VRAM-locked Ollama daemons:
```bash
chmod +x docs/sessions/2026-06-04T14-03-40_gpu_telemetry/start_isolated_backends.sh
./docs/sessions/2026-06-04T14-03-40_gpu_telemetry/start_isolated_backends.sh
```

### 4. Launching the Interactive CLI Wizard
To configure your run options, pick papers, choose models, and run:
```bash
./vram_wizard.py
```

![Quickstart Flowchart](docs/diagrams/explainer/howto_quickstart.svg)

### 5. Running the Telemetry Monitor
To check GPU core load, temperature, power, and Ollama VRAM allocations in real-time:
```bash
python3 docs/sessions/2026-06-04T14-03-40_gpu_telemetry/telemetry_monitor.py
```
To print an instant hardware snapshot and exit:
```bash
python3 docs/sessions/2026-06-04T14-03-40_gpu_telemetry/telemetry_monitor.py --once
```

---

## CLI Flags (Resident Fork)

```
python vram_resident_processor.py [papers_dir] [flags]
    --primary-url URL      URL of primary reasoning Ollama server (default: port 11434)
    --code-url URL         URL of code-generation Ollama server (default: port 11434)
    --model MODEL          Force a primary model
    --code-model MODEL     Force a code model
    --paper FILENAME       Process a single PDF
    --reprocess SECTION    Force re-running summary|logic|cpp|diagrams|extras|all
    --workers N            Parallel paper workers
    --list                 Print status table and exit
    --override             Force-evict all loaded models on both endpoints
```

---

## Forks Table

| Directory | Feature | Rationale |
|-----------|---------|-----------|
| [`vram_resident_processor.py`](vram_resident_processor.py) | **Zero-Swap Concurrency** | Pinned dual-endpoint routing utilizing GPU 0 (distill-q8_0) and GPU 1 (coder-14b) concurrently. |
| [`fork_2026-05-15T235801Z/`](fork_2026-05-15T235801Z/) | **Performance Optimization** | Configurable context window size, KV cache, and Flash Attention tweaks. |
| [`fork_gptOSS_textonly_2026-05-14T205304Z/`](fork_gptOSS_textonly_2026-05-14T205304Z/) | **Text-Only Gemma Eviction** | Replaces Gemma 31B vision model with text-only `gpt-oss:20b`, saving ~6 GB VRAM. |
| [`fork_all-models-tui_2026-06-12T135237Z/`](fork_all-models-tui_2026-06-12T135237Z/) | **All-Models TUI Selector** | `-s`/`-c` open a scrollable curses list of **every** local Ollama model (↑/↓ + Enter), instead of the curated numbered menu. Falls back to the numbered menu without a TTY. |

---

## Roadmap

![Future Directions Roadmap](docs/diagrams/explainer/future_directions.svg)

---

## License

MIT
