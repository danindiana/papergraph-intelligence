# PGIS Baseline — captured 2026-12-11/12

Status labels per §40: CONFIRMED / REPRODUCED / SUSPECTED / INCONCLUSIVE / BLOCKED.

## 1. Deployed implementation (CONFIRMED)

| Item | Value |
|---|---|
| Host | worlock |
| Deployed unit | `/etc/systemd/system/pgis.service` (enabled, active since 2026-12-09 18:33:47 CST) |
| Main PID | 10665, `.venv/bin/python -m pgis serve` |
| WorkingDirectory | `/home/jeb/programs/python_programs/paper_processor` |
| Deployed code == repo working tree | yes — the unit executes the repo in place, no separate checkout |
| Repo HEAD | `1a920897b7145372bab02a63821ab0e1cdf7c3bf` (2026-12-09 00:02:20 -0600) |
| Uncommitted at session start | `paper_proc_smrtevict.py`, `tests/test_smrtevict_helpers.py` (unrelated to PGIS; preserved) |
| Bind | `PGIS_HOST=0.0.0.0`, `PGIS_PORT=8787` |
| Neo4j | `bolt://localhost:7687`, **Neo4j Kernel 2026.06.0 (community)** |
| papers.db | `/mnt/nvme_staging/paper_processor_data/papers.db` — 2,506,764,288 B |
| consolidation.db | `/mnt/nvme_staging/paper_processor_data/consolidation.db` — 400,973,824 B |
| Free space on /mnt/nvme_staging | 3.3 T avail of 3.6 T (4 % used) |

Auth on the HTTP surface is live: `/api/status`, `/api/consolidation/status`, `/api/capabilities`
all return 401 without a Bearer/X-API-Key token. `PGIS_ALLOW_UNAUTH_LOCALHOST` is present in
`~/.config/paper_processor/pgis.env` but resolves falsy, so even `127.0.0.1` is challenged.
`/health` is deliberately unauthenticated and minimal (`{"status":"ok","service":"pgis"}`).

### Prior-audit artifacts: BLOCKED

`/workspace/pgis_audit_2026-12-11/` and `/workspace/MASTER_DOCUMENT.md` **do not exist on worlock**
(`/workspace` itself is absent). A filesystem-wide search to depth 4 found neither. These paths
belong to the Hermes Agent / Charizard sandbox, not this host. The December 11 sampling frames,
seed-`20261211` sample membership and partial source-verification results are therefore
**not recoverable from this host**, and §25's "do not repeat expensive extraction work" cannot be
honored for that artifact set. The audit's *conclusions* are reproducible against the live stores
(below); its *sample identities* are not.

## 2. Counter reconciliation

Raw capture: `data/baseline_counters.json`. Schemas: `data/schema_papers.sql`,
`data/schema_consolidation.sql`.

### 2.1 Counters that reproduce exactly

| Metric | Dec 11 audit | Dec 11/12 re-measure | Source + definition |
|---|---:|---:|---|
| Theorem nodes | 54,163 | **54,163** | Neo4j `MATCH (t:Theorem) RETURN count(t)` |
| Paper–theorem relationships | 66,009 | **66,009** | Neo4j `MATCH (:Paper)-[r]->(:Theorem) RETURN count(r)` — *relationships, any type* |
| Structured scientific claims | 103,305 | **103,305** | consolidation.db `scientific_claims` rows |
| Consolidated papers | 34,027 | **34,027** | consolidation.db `paper_checkpoints` rows |

The consolidated-paper figure is frozen at exactly the audit value because the consolidator has
not run since (§3).

### 2.2 Counters that have moved or were differently defined

| Metric | Dec 11 audit | Dec 11/12 re-measure | Notes |
|---|---:|---:|---|
| Neo4j papers | 44,539 | **44,549** | +10; `:Paper` node count. Still growing. |
| SQLite papers | 34,322 | **34,332** | +10; `papers` rows == `COUNT(DISTINCT paper_hash)`, so **no duplicate identities in papers.db**. |
| Completed SQLite papers | 34,302 | *not directly measurable* | **papers.db has no `status` column.** Completion is derived from the `sections_completed` JSON array. The audit's 34,302 is a derived figure whose definition must be restated, not a stored counter. |
| Canonical concepts | 62,754 | **86,797** | +24,043 (+38 %). Written by a process still active after the consolidator stopped. |
| Conflict candidates | 39,763 | **46,365** total `scientific_relationships` | The 46,365 total is *not* all conflicts — 6,343 are `USES_MECHANISM` and 100 `INSTANTIATES_PRIMITIVE`, which are not conflict relations at all. See 2.4. |
| Verified mathematical properties | 4 | **7** | 5 `symbolically_verified` + 2 `computationally_tested`. |
| Verified empirical conflicts | 0 | **0** | CONFIRMED — see 2.4. |
| Duplicate normalized-key groups | 718 | **1,038** | +320 groups. |
| Canonical records in those groups | 1,436 | **2,076** | +640 records. **Duplication is growing, not static.** |

`papers_max_created` == `papers_max_updated` == `2026-12-11T20:08:42` — ingestion is live.

### 2.3 Why Neo4j and SQLite paper counts are not directly comparable (CONFIRMED)

`MATCH (p:Paper) RETURN count(DISTINCT p.hash)` returns **0**, with the server warning
`property key 'hash' does not exist in database 'neo4j'`. The Neo4j `:Paper` node does **not**
carry a `hash` property, so the 44,549 vs 34,332 gap cannot be reconciled by joining on the
identifier an analyst would reach for first. Any subtraction of these two counters is comparing
populations keyed differently. Identity-based set reconciliation requires first discovering the
actual `:Paper` identity property (§5 / task 1d).

`orphan_theorems` = **0** — every `:Theorem` node has at least one incoming `:Paper` edge. With
54,163 theorem nodes against 66,009 paper→theorem relationships, the excess 11,846 edges are
multi-paper attribution or multiple edge types per pair, not orphans. The §25 sampling frame must
therefore be defined over theorem *nodes* or over *(paper, theorem)* pairs explicitly — the two
frames differ by ~18 %.

### 2.4 Conflict verification: the 0 is real (CONFIRMED)

`scientific_relationships` by `rel_type`:

| rel_type | rows |
|---|---:|
| `LIMITS_APPLICABILITY_OF` | 37,308 |
| `USES_MECHANISM` | 6,343 |
| `UNRESOLVED_TENSION` | 1,625 |
| `COUNTEREXAMPLE_TO` | 554 |
| `DIFFERENT_EXPERIMENTAL_REGIME` | 161 |
| `SUPPORTS` | 150 |
| `EMPIRICALLY_DISAGREES_WITH` | 116 |
| `INSTANTIATES_PRIMITIVE` | 100 |
| `FAILS_TO_REPLICATE` | 2 |
| `MATHEMATICALLY_EQUIVALENT_TO` | 2 |
| `APPROXIMATES_UNDER`, `COMPOSES_WITH`, `INCOMPATIBLE_ASSUMPTIONS`, `STRUCTURALLY_ANALOGOUS_TO` | 1 each |

by `verification_status` × `creation_method`:

| verification_status | creation_method | rows |
|---|---|---:|
| `candidate_available` | `author_stated` | **37,861** |
| `candidate_available` | `semantic_candidate` | 8,469 |
| `verified_conditional` | `human_reviewed` | 28 |
| `symbolically_verified` | `symbolically_verified` | 5 |
| `computationally_tested` | `computationally_tested` | 2 |

All 116 `EMPIRICALLY_DISAGREES_WITH` rows sit at `candidate_available`. **Zero empirical conflicts
have ever been verified** — reproduced against the authoritative SQLite integration store, not a
Neo4j sample. 99.92 % of all relationships (46,330 / 46,365) remain unverified candidates.

### 2.5 Epistemic layer already exists and is partly honest

`epistemic_classifications` holds 95,684 rows:

| epistemic_class | proof_status | rows |
|---|---|---:|
| `extracted_proposition` | `author_labeled_proof_not_checked` | 55,372 |
| `algorithm` | `not_applicable` | 38,244 |
| `experimental_result` | `empirical_only` | 1,314 |
| `mathematical_assumption` | `not_applicable` | 265 |
| `literature_citation` | `unverified` | 218 |
| `negative_result` | `author_claimed_not_checked` | 148 |
| `speculative_assertion` | `unverified` | 95 |
| `mathematical_conjecture` | `unproven` | 23 |
| `engineering_design` | `not_applicable` | 5 |

Notably the 55,372 `extracted_proposition` / `author_labeled_proof_not_checked` population is the
same order as the 54,163 `:Theorem` nodes. The store already declines to call these proved. The
open question for §11/§24 is whether *retrieval* surfaces that caveat to an agent, or whether the
`:Theorem` label alone is what reaches the model.

Correction infrastructure is likewise already present and non-empty: `provenance_records` 34,278;
`revision_history` 446; `dependency_links` 69; `identity_constraints` 4,088; `audit_queue` 92;
`anomaly_reports` 7 (6 `pending_investigation`, 1 `corrected`).

`pdf_inventory` holds **117,500** rows against 34,332 processed papers — a substantial local
source-recovery asset for §16.

Other populations: `math_expressions` 89,118; `concept_assignments` 100,330; `concept_senses`
7,998; `formal_mechanisms` **70**; `scientific_primitives` 25; `activity_log` 500 (capped).

## 3. Consolidation pipeline state (CONFIRMED)

`consolidation_control` (single row, id=1):

| column | value |
|---|---|
| `service_state` | **`stopped`** |
| `current_task` | `stopped` |
| `paused` | 0 |
| `last_checkpoint_at` | **2026-12-08T20:17:15** |
| `last_heartbeat_at` | **2026-12-08T20:21:28** |
| `papers_per_min` | 1557.47 (last observed rate, now meaningless) |
| `llm_enabled` | 0 |
| `schema_version` / `algo_version` | 1.0.0 / 1.0.0 |

`sync_watermarks`: `neo4j_last_synced_at = 2026-12-08T20:17:15`.

The control table is **honest** — it recorded its own clean shutdown. The defect is that nothing
restarts the worker and nothing treats a 3-day-old heartbeat as an alarm. See
`OPERATIONAL-DIAGNOSIS.md`.

### `paper_checkpoints` has no failure or queue representation

All 34,027 rows carry `status='completed'`; there are **zero** rows in any other state
(`min(updated_at)` 2026-12-07T10:07:17, `max` 2026-12-08T20:17:15). A row is only written on
success. Consequently:

- \(Q_t\) (eligible unconsolidated) is **not stored anywhere** — it can only be derived as
  papers.db ∖ paper_checkpoints.
- \(F_t\) (unresolved failures) is **unrepresentable**. The `attempts` / `last_error` /
  `provenance_status` columns exist but are never populated with failure state.
- There is no dead-letter queue.

This is a schema-level observability gap, independent of the stall.

## 4. Baseline regression results

See `data/baseline_pytest.txt` and `REGRESSION-RESULTS.json`.
