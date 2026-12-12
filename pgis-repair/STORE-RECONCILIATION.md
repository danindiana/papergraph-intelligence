# Neo4j ↔ SQLite Population Reconciliation — §6

Driver: `reconcile_stores.py`. Outputs: `data/reconciliation_summary.json`,
`data/reconciliation_manifest.jsonl.gz` (43,581 rows, gzipped, one per stable identity with
an explicit disposition). Strictly read-only throughout.

## R0. The join key (CONFIRMED)

Reconciliation on the obvious key fails silently. `:Paper` carries **`paper_hash`**,
not `hash`:

```
MATCH (p:Paper) RETURN count(DISTINCT p.hash)   -- returns 0
  warning: property key `hash` does not exist in database `neo4j`
```

Sampling `keys(p)` over 2,000 nodes shows the real property set: `paper_hash`,
`name`, `pdf_path`, `page_count`, `processed_at`, `chunk_strategy`,
`relationships_synced`, `motivation`, `methodology`, `contributions`,
`limitations`, `significance`, `extras`, plus `fx`/`fy` layout coordinates on
1,189 of 2,000. Any future audit must join on `paper_hash`.

## R1. Dispositions

| Disposition | Papers | Meaning |
|---|---:|---|
| `present_both_complete_consolidated` | 34,062 | Healthy core. |
| **`neo4j_only`** | **8,481** | In Neo4j, absent from papers.db. See R3. |
| **`duplicate_neo4j_identity`** | **945** | One `paper_hash`, multiple `:Paper` nodes. See R2. |
| `present_both_complete_awaiting_consolidation` | 69 | Normal in-flight backlog. |
| `present_both_sqlite_incomplete` | 24 | Ingested, extraction not finished. |
| `sqlite_only` | **0** | — |

Totals at capture (2026-12-12T02:37Z, consolidation running):

| Quantity | Value |
|---|---:|
| papers.db papers | 34,332 |
| Neo4j `:Paper` nodes | 44,549 |
| Neo4j **distinct** `paper_hash` | **43,581** |
| Neo4j nodes with null `paper_hash` | 0 |
| Union of distinct identities | 43,581 |
| Intersection | 34,155 |

**`sqlite_only` is zero and the union equals the Neo4j distinct count — so
papers.db ⊂ Neo4j, exactly.** The 10,217-node headline gap decomposes cleanly
into 8,481 genuine Neo4j-only identities + 968 surplus duplicate nodes + 69 + 24
in-flight. Nothing is unaccounted for, and nothing needs copying from SQLite to
Neo4j.

## R2. 945 duplicate `:Paper` identities — missing constraint (CONFIRMED)

```
SHOW CONSTRAINTS  -->  (empty)
```

**The database has no constraints at all**, so nothing prevents two `:Paper`
nodes sharing a `paper_hash`. Observed distribution:

| nodes per hash | groups |
|---:|---:|
| 2 | 927 |
| 3 | 15 |
| 4 | 1 |
| 5 | 2 |

945 groups, **968 surplus nodes** (44,549 − 43,581).

These are not hashing errors. The duplicates are byte-identical PDFs stored at
different paths, e.g. for `000512eb99484112`:

| name | processed_at | pdf_path |
|---|---|---|
| `20140210m.pdf` | 2026-06-04T15:05:37 | `/mnt/raid0/monolithic_pdf_folderv3/illoinois_edu/20140210m.pdf` |
| `20140210m_1.pdf` | 2026-06-04T15:05:37 | `/mnt/raid0/monolithic_pdf_folderv3/illoinois_edu/20140210m_1.pdf` |

Same content hash, same processing timestamp, filesystem copy with a `_1`
suffix. Content-addressed identity worked correctly; ingestion simply created a
node per file.

**Consequence beyond tidiness:** these 945 groups carry **3,003 paper→theorem
relationships over 2,612 distinct theorems**, so each duplicated document votes
more than once in any count of "how many papers support this". That inflates the
concept- and theorem-degree statistics that §18's hub-pollution work depends on,
and double-counts evidence diversity. It is a measurable, bounded inflation
rather than a diffuse worry.

Repair is **not** applied here: merging 945 node groups and re-pointing their
relationships is a graph migration requiring its own staged validation and
rollback, and a `CREATE CONSTRAINT ... REQUIRE p.paper_hash IS UNIQUE` would
**fail outright** while duplicates remain. Sequenced in `MIGRATION-PLAN.md`.

## R3. 8,481 Neo4j-only papers are orphaned extractions with no recoverable source (CONFIRMED)

Two hypotheses tested and **refuted**:

1. *They live in the other SQLite file.* `papers-v2.db` holds 2,772 papers and
   its intersection with the Neo4j-only set is **0**.
2. *They are an intentional older population.* Their `processed_at` spans
   **2026-06-04 → 2026-11-29**, fully inside the `present_both` span of
   2026-04-14 → 2026-12-11. The two tiers are interleaved in time, not stacked.

What they actually are:

- **Their source PDFs are gone.** Of a 200-paper sample, **0** had an existing
  file at the recorded `pdf_path`. Paths point into
  `/mnt/raid0/monolithic_pdf_folderv3` (144/200) and
  `/mnt/raid0/monolithic_folderv4` (45/200). `/mnt/raid0` is still mounted
  (11 T, 86 % full), so the mount is present and the specific files were
  deleted — consistent with the 2026-08-21 raid0 space-cleanup recorded in
  `~/CLAUDE.md`.
- **Their extracted content survives.** 195 of the same 200 carry a non-trivial
  `extras` field, so the LLM-extracted material is intact in the graph while the
  document it came from is not.
- **Recovery is mostly impossible locally.** Only **326 of 8,481** appear in
  `pdf_inventory` (118,500 distinct hashes). The remaining **8,155 have no local
  original source at all.**

So this tier is neither a synchronization defect to repair by copying, nor a
deliberate archive. It is a population of extractions whose provenance chain is
**permanently severed** at the source. Under §15's taxonomy they are
`SOURCE_UNAVAILABLE`, with 326 at `SOURCE_LOCATOR_AVAILABLE`.

### Why this dominates the theorem integrity question

Theorem attribution by tier:

| Tier | Papers | Paper→Theorem rels | Distinct theorems |
|---|---:|---:|---:|
| `present_both_complete_consolidated` | 34,062 | 49,578 | 40,905 |
| **`neo4j_only`** | **8,481** | **13,358** | **11,879** |
| `duplicate_neo4j_identity` | 945 | 3,003 | 2,612 |
| `present_both_sqlite_incomplete` | 24 | 27 | 27 |
| `present_both_complete_awaiting_consolidation` | 69 | 43 | 43 |
| **Total** | | **66,009** | |

And the number that matters:

> **10,921 of 54,163 Theorem nodes (20.2 %) are attributed *exclusively* to
> papers whose original source no longer exists.**

Measured as theorems with no incoming edge from any paper outside the
Neo4j-only tier. For these, source attestation is not merely missing — it is
**unobtainable**, now and permanently.

Three consequences:

1. **§25 must stratify on source availability.** A uniform sample of 100
   theorems will land ~20 on this stratum and return
   `INACCESSIBLE_ORIGINAL_SOURCE` by construction. Reporting that as a
   fabrication rate, or pooling it with verified strata, would be wrong in both
   directions. Sampling weights are required.
2. **It bounds what §16 source recovery can achieve.** The ceiling for this
   tier is 326 papers (3.8 %), via `pdf_inventory`. DOI/arXiv recovery may add
   more but only where an identifier was captured — these nodes store
   `pdf_path` and `name`, not DOIs.
3. **It is the honest explanation for a large share of
   `llm_extracted_fallback`.** §15 reported 8 theorem records returning that
   marker and cautioned it does not prove 8 fabrications. This reconciliation
   shows a structural reason ~20 % of theorem nodes *cannot* return a verbatim
   passage: the document is gone. That is a provenance failure to disclose, not
   evidence of fabrication.

## R4. Reconciliation manifest

`data/reconciliation_manifest.jsonl.gz` — one JSON object per distinct
`paper_hash`, 43,581 rows:

```json
{"paper_hash":"...","disposition":"neo4j_only","in_sqlite":false,"in_neo4j":true,
 "has_consolidation_checkpoint":false,"sqlite_complete":null,
 "provenance_verification_status":"","neo4j_node_count":1,"name":"...",
 "neo4j_processed_at":"...","sqlite_created_at":""}
```

Dispositions are assigned, not inferred at read time, so the manifest is a
stable frame for the §25 sample and for migration sequencing. No record was
deleted, merged or rewritten in producing it.

## R5. Recommended dispositions (none applied)

| Tier | Recommended action | Why not now |
|---|---|---|
| `present_both_*` (34,155) | none | healthy |
| `duplicate_neo4j_identity` (945) | merge nodes, re-point relationships, then add a `paper_hash` uniqueness constraint | graph migration; needs staged validation + rollback, and the constraint cannot be created until duplicates are gone |
| `neo4j_only`, 326 with inventory hits | attempt bounded source recovery | §16 work, not yet built |
| `neo4j_only`, 8,155 without | **mark `SOURCE_UNAVAILABLE` and exclude from source-attested retrieval** — do **not** delete | §4 forbids deleting original scientific papers, and the extractions remain legitimate evidence *about* a lost document provided their status is disclosed |
