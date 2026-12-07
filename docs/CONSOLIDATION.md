# Scientific Knowledge Consolidation (`paper_consolidator`)

The **Paper Consolidator** upgrades Paper Processor + PGIS from a document-centric extraction graph (`G_0 ∪ G_1`) into a progressively consolidated, mechanism-centric scientific knowledge system (`G_0 ∪ G_1 ∪ G_2 ∪ G_3 ∪ G_4`) without modifying or interrupting `paper_proc_smrtevict.py`.

## Layered Architecture

- **`G_0` (Source Documents)**: Original PDFs, `ocr_cache`, and `papers.db` (untouched by consolidator).
- **`G_1` (Paper-Local Extractions)**: Existing Neo4j `:Paper`, `:Concept`, `:Theorem`, `:Algorithm`, `:CodeSnippet`, `:Diagram` nodes and legacy edges (preserved verbatim).
- **`G_2` (Canonical Concepts & Senses)**: `:CanonicalConcept`, `:ConceptSense`, reversible `INSTANCE_OF` / `ALIAS_OF` / `CANDIDATE_SAME_AS` / `HAS_SENSE` assignments, lexical super-hub suppression, and acronym/polysemy disambiguation.
- **`G_3` (Formal Mechanisms & Primitives)**: 25 extensible seed `:ScientificPrimitive` operators, structured `:FormalMechanism` records (inputs, outputs, equations, assumptions, constraints, invariants, composition DAGs, limitations), and SymPy-normalized `math_expressions`.
- **`G_4` (Typed Scientific Relationships)**: Evidence-bearing relationships (`MATHEMATICALLY_EQUIVALENT_TO`, `STRUCTURALLY_ANALOGOUS_TO`, `COMPOSES_WITH`, `INSTANTIATES_PRIMITIVE`, `USES_MECHANISM`, etc.) with explicit `creation_method` (`symbolically_verified`, `human_reviewed`, `semantic_candidate`, `llm_proposed`, `lexical_candidate`).

Derived records live in a dedicated SQLite WAL store (`/mnt/nvme_staging/paper_processor_data/consolidation.db`, configurable via `PAPER_CONSOLIDATOR_DB`) and are additively projected into Neo4j under namespaced labels.

## Running Independently of Paper Ingestion

`paper_consolidator` is CPU-first by default (`CONSOLIDATOR_LLM_ENABLED=false`) so it never competes with `paper_proc_smrtevict.py` for GPU VRAM.

```bash
# 1. Seed primitives, disambiguation ontology, representative mechanisms & provenance audit
.venv/bin/python -m paper_consolidator seed-representative

# 2. Start continuous incremental consolidation daemon
./scripts/consolidator.sh start
./scripts/consolidator.sh status

# 3. Pause / resume / stop / adjust rate
./scripts/consolidator.sh pause
./scripts/consolidator.sh resume
.venv/bin/python -m paper_consolidator configure --rate-per-min 45 --batch-size 20
./scripts/consolidator.sh stop
```

Optional systemd user unit:

```bash
mkdir -p ~/.config/systemd/user
cp configs/paper-consolidator.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now paper-consolidator.service
```

Optional remote/LAN Ollama adjudication (off by default):

```bash
export CONSOLIDATOR_LLM_ENABLED=true
export CONSOLIDATOR_OLLAMA_URL=http://<lan-host>:11434
export CONSOLIDATOR_OLLAMA_MODEL=qwen2.5:7b
```

## PGIS & Paper Wizard Integration

- **PGIS MCP (14 read-only tools)**: Enhances all 8 existing tools and adds `resolve_concept`, `search_mechanisms`, `find_equivalences`, `get_mechanism`, `find_compositions`, and `get_provenance`.
- **Paper Wizard TUI**: Includes a **Consolidation** tab showing service status, backlog, canonical/ambiguous/duplicate concepts, formal mechanisms, verified vs candidate equivalences, provenance coverage, throughput, LLM usage, checkpoints, inspection views (`u`/`e`), mechanism search (`/`), and live start/stop/pause/rate/batch controls.
