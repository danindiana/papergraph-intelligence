# Migration Plan

Migrations identified but **deliberately not executed**. Each is a schema or
graph change needing its own staged validation; §4 forbids activating high-risk
production migrations on the strength of a synthetic unit test, and §38 Phase 6
requires staged migration tests before activation.

Order matters: M1 and M2 unblock the theorem work, M3 unblocks canonical repair.

## Pre-flight, common to all

```bash
# 1. Stop writers (ingestion may continue; it does not touch these tables).
sudo systemctl stop paper-consolidator.service

# 2. Snapshot SQLite via the online backup API (never cp a live WAL database).
./.venv/bin/python - <<'PY'
import sqlite3, hashlib, pathlib, time
ts = time.strftime("%Y%m%dT%H%M%S")
for name in ("consolidation.db", "papers.db"):
    src = f"/mnt/nvme_staging/paper_processor_data/{name}"
    dst = f"/mnt/nvme_staging/paper_processor_data/backups/{name}.pre-migration-{ts}"
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True); d = sqlite3.connect(dst)
    s.backup(d); d.close(); s.close()
    h = hashlib.sha256(pathlib.Path(dst).read_bytes()).hexdigest()
    print(f"{dst}\n  sha256 {h}")
PY

# 3. Snapshot Neo4j (required for M1/M2; the container must be stopped).
sudo systemctl stop paper-processor-neo4j.service
sudo tar -C ~/programs/python_programs/paper_processor/neo4j_viz \
  -czf /mnt/nvme_staging/paper_processor_data/backups/neo4j-data-$(date +%Y%m%dT%H%M%S).tar.gz data
sudo systemctl start paper-processor-neo4j.service
```

Disk budget: `/mnt/nvme_staging` has 3.3 T free; the three snapshots total
roughly 3 GB. Not a constraint.

Every migration below must be **idempotent and restartable**: batch with
`LIMIT`, commit per batch, and record progress in `sync_watermarks` so an
interrupted run resumes rather than restarts.

## M1. Deduplicate `:Paper` nodes, then constrain `paper_hash`

**Why:** `STORE-RECONCILIATION.md` R2 — 945 duplicate-hash groups, 968 surplus
nodes, and `SHOW CONSTRAINTS` is empty so nothing prevents more. Duplicates let
one document vote repeatedly in support counts.

**Blocking:** the constraint cannot be created while duplicates exist, so
dedup must come first. 326 of these nodes also sit in the `neo4j_only` tier, so
M1 must run before any tier-based cleanup.

**Steps.**

1. Dry-run inventory (read-only), per group: node count, distinct `pdf_path`,
   distinct `processed_at`, and relationship counts per node — surplus nodes may
   carry edges the survivor lacks.
   ```cypher
   MATCH (p:Paper) WITH p.paper_hash AS h, collect(p) AS ps, count(*) AS n
   WHERE n > 1
   RETURN h, n, [x IN ps | {path: x.pdf_path, rels: size([(x)--() | 1])}]
   ```
2. Pick the survivor deterministically: most relationships, then earliest
   `processed_at`, then lexicographically smallest `pdf_path`. Record the choice
   and the full prior state of every node in `revision_history`
   (`target_type='Paper'`, `action='merge_duplicate_paper_nodes'`) **before**
   touching the graph.
3. Re-point relationships onto the survivor in batches, preserving union
   semantics, then delete the surplus node. `apoc.refactor.mergeNodes` is
   unavailable (no APOC on this deployment), so do it explicitly per
   relationship type.
4. Verify: `count(:Paper) == count(DISTINCT p.paper_hash)`, and total
   paper→theorem relationships drops by **no more than 3,003** (the measured
   duplicate-tier contribution). A larger drop means edges were lost — abort and
   restore.
5. Only then:
   ```cypher
   CREATE CONSTRAINT paper_hash_unique IF NOT EXISTS
   FOR (p:Paper) REQUIRE p.paper_hash IS UNIQUE
   ```
6. Re-run `reconcile_stores.py`; `duplicate_neo4j_identity` must be 0 and
   `neo4j_distinct_paper_hash` unchanged at 43,581.

**Risk: medium.** Relationship re-pointing is the dangerous step. **Rollback:**
restore the Neo4j tarball.

## M2. Give `:Theorem` a stable id and stop keying on name

**Why:** `KNOWN-LIMITATIONS.md` L1.3/L1.4. No id blocks quarantine, supersession
and any repeatable §25 sample; name-keying causes ≥11,784 wrong attributions.

**Depends on M1** — paper dedup changes which `(paper_hash, name)` pairs exist.

**Steps.**

1. Add `theorem_id` to every existing node, computed as
   `sha256(paper_hash + "::" + name + "::" + statement)[:16]` prefixed `thm_`.
   For a multi-paper node, pick the lowest `paper_hash` among its attributions so
   the value is deterministic — this preserves the existing (wrong) grouping
   rather than silently changing it.
   ```cypher
   MATCH (t:Theorem) WHERE t.theorem_id IS NULL
   WITH t LIMIT 5000
   OPTIONAL MATCH (p:Paper)-[:PROPOSES]->(t)
   WITH t, min(p.paper_hash) AS ph
   SET t.theorem_id = 'thm_' + left(
     apoc.util.sha256([coalesce(ph,''), t.name, coalesce(t.statement,'')]), 16)
   ```
   No APOC here, so compute the digest in Python and `SET` via `UNWIND $rows`.
2. `CREATE CONSTRAINT theorem_id_unique ... REQUIRE t.theorem_id IS UNIQUE` and
   a RANGE index.
3. **Separately, and only after review:** split the 4,072 conflated names into
   one node per `(paper_hash, name)`. This is the behaviour change, and it alters
   graph shape substantially — 54,163 nodes become roughly 66,009. Do it behind
   a flag, measure retrieval quality before and after, and keep the old nodes as
   `lifecycle_state='superseded'` rather than deleting them.
4. Change the extraction writer to MERGE on `theorem_id`, not `name`, or step 3
   silently re-conflates on the next ingest.

**Risk: high** (step 3 especially). Step 1–2 alone are low risk and deliver most
of the unblocking value; **recommend splitting the activation.**

## M3. Sense-qualified canonical identity key

**Why:** §17 says apply uniqueness to semantically valid identity keys, not
normalized strings. `CANONICAL-IDENTITY.md` C1 shows 1,042 legitimate sense
pairs share a `normalized_key`.

> **A uniqueness constraint on `normalized_key` would fail on 1,042 rows and,
> if forced by merging, destroy the disambiguation layer. Do not do this.**

**Steps.**

1. `ALTER TABLE canonical_concepts ADD COLUMN sense_identity_key TEXT NOT NULL DEFAULT ''`.
2. Backfill `sense_identity_key = normalized_key || '::' || COALESCE(primary_discipline,'general')`,
   derived from `disciplines_json[0]` — matching the `stable_id("cc", f"{norm_key}::{disc_tag}")`
   already used for `canonical_id` at `resolver.py:1333`, so the new column is
   consistent with existing ids by construction.
3. Verify uniqueness **before** constraining:
   ```sql
   SELECT COUNT(*) FROM (SELECT sense_identity_key FROM canonical_concepts
                         GROUP BY 1 HAVING COUNT(*) > 1);
   ```
   Must be 0. If not, the residue is genuine duplication within one discipline
   and needs review, not a constraint.
4. `CREATE UNIQUE INDEX cc_sense_identity_uniq ON canonical_concepts(sense_identity_key)`.
5. Add a `merge_candidates` table — `(a_id, b_id, evidence, confidence,
   review_state, decided_by, decided_at)` — and have the resolver propose
   reversals for over-split pairs (C2) instead of merging. Review state is
   mandatory; nothing merges without a decision recorded.

**Risk: low** for steps 1–4 (additive; no existing column changes). Step 5 is
new functionality, not a migration.

## M4. Relabel `author_stated` relationships

**Why:** `MCP-CONTRACT.md` D4 — 37,861 rows claim author attestation for a
binding that is extractor inference.

**Steps.** Add `binding_method` (values `mechanism_dictionary_hit`,
`substring_fallback`, `unbound_subject`), backfill from `target_type` and the
`subj:` prefix, then change `creation_method` to `llm_proposed` for rows whose
binding was not an exact mechanism id. Keep the original value in
`revision_history`. Update `classify_relationship_epistemic_category` so
`author_stated` requires an exactly-bound target.

**Risk: low** — relabelling only, fully reversible from `revision_history`.

## M5. Type unbound relationship targets honestly

**Why:** `KNOWN-LIMITATIONS.md` L1.5 — 34,862 edges declare
`target_type='CanonicalConcept'` for an id that is not one.

**Steps.** `UPDATE scientific_relationships SET target_type='UnboundClaimSubject'
WHERE target_id LIKE 'subj:%'`, add `UnboundClaimSubject` to the type vocabulary,
and fix `claims.py:608` to emit it. Cheapest honest improvement available: one
UPDATE plus a constant, no identity change, trivially reversible.

**Risk: very low.** Recommended first if only one migration is to be run.

## Activation sequence

| phase | migrations | gate |
|---|---|---|
| 1 | M5, M4 | relabelling only; full suite green + `reconcile_stores.py` unchanged |
| 2 | M3 steps 1–4 | additive column; uniqueness verified 0 before constraining |
| 3 | M1 | Neo4j snapshot restored once in staging first |
| 4 | M2 steps 1–2 | id + constraint only, no re-shaping |
| 5 | M2 step 3, M3 step 5 | behaviour changes; require measured retrieval-quality comparison |

Do not begin a phase because the previous one produced a report. Each gate needs
working code, a green suite, and verified counters.
