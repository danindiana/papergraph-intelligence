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

# 2. Incrementally index local PDFs into persistent SHA-256 pdf_inventory (O(1) provenance repair)
.venv/bin/python -m paper_consolidator index-pdfs --max-new 5000

# 3. Mine emerging candidate FormalMechanisms from consolidated canonical concepts
.venv/bin/python -m paper_consolidator mine-mechanisms --min-papers 3 --limit 50

# 4. Start continuous incremental consolidation daemon
./scripts/consolidator.sh start
./scripts/consolidator.sh status

# 5. Pause / resume / stop / adjust rate
./scripts/consolidator.sh pause
./scripts/consolidator.sh resume
.venv/bin/python -m paper_consolidator configure --rate-per-min 120 --batch-size 50
./scripts/consolidator.sh stop
```

## Performance & Storage Optimizations

- **Batched SQLite Transactions**: `with store.transaction():` commits once per paper rather than per entity, with a 32 MB SQLite cache and `temp_store=MEMORY`.
- **SQLite FTS5 Indexes**: `canonical_concepts_fts` and `formal_mechanisms_fts` (trigger-maintained) keep concept and mechanism lookup sub-millisecond at tens of thousands of concepts.
- **2-Phase Paper Discovery**: Scans only lightweight metadata (`paper_hash`, `updated_at`, section lengths) first and fetches full markdown blobs strictly for the selected batch.
- **Incremental Dirty-Tracking Neo4j Projection**: Projects only records updated since the `neo4j_last_synced_at` watermark in chunked 500-row `UNWIND` batches.
- **Declarative YAML Ontologies**: Extend seed primitives and disambiguation senses without editing Python in [`configs/ontologies/primitives.yaml`](../configs/ontologies/primitives.yaml) and [`configs/ontologies/disambiguation_senses.yaml`](../configs/ontologies/disambiguation_senses.yaml) (override directory via `CONSOLIDATOR_ONTOLOGY_DIR`).
- **Opt-In Legacy Neo4j Compaction**: Audit (dry-run default) or clean up legacy parallel `DEFINES` edges and duplicate-hash `:Paper` nodes with `python scripts/neo4j_maintenance.py audit`.

Optional CPU/LAN embedding candidate recall (off by default; candidate recall only, never auto-merges):

```bash
export CONSOLIDATOR_EMBED_ENABLED=true
export CONSOLIDATOR_EMBED_URL=http://<lan-host>:11434
export CONSOLIDATOR_EMBED_MODEL=nomic-embed-text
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
