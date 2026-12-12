# pgis-repair

Investigation, repair and regression artifacts for the PaperGraph Intelligence
Service, 2026-12-11/12. Branch `fix/pgis-repair-phase1` off `1a92089`.

Tests: **109 passed / 6 xfailed → 187 passed / 6 xfailed**, all green.

## Read in this order

| file | what it covers |
|---|---|
| `BASELINE.md` | deployed configuration, reconciled counters, what moved since the Dec 11 audit, counter semantics |
| `OPERATIONAL-DIAGNOSIS.md` | §5/§6 — the consolidation stall, its real cause, the repair and its test |
| `MCP-CONTRACT.md` | §7/§8/§9 — exact-identifier resolution defects, reproduced and fixed |
| `ANOMALY-LIFECYCLE.md` | §22/§40 — **the most consequential finding**: genuine defect reports auto-closed as `corrected` |
| `THEOREM-INTEGRITY.md` | §10/§25 — sampling frame, name conflation, source verifiability, cases A–D |
| `STORE-RECONCILIATION.md` | §6 — Neo4j ↔ SQLite identity reconciliation and the orphaned-extraction tier |
| `CANONICAL-IDENTITY.md` | §17/§18 — why the "duplicate key" metric was misread, and what the real defect is |
| `CONFLICT-VERIFICATION.md` | §19/§20/§21/§29 — why zero conflicts are verified |
| `SECURITY-AUDIT.md` | §31 — credential exposure and what `READ` access mode does not provide |
| `IMPLEMENTATION-LOG.md` | §40 — every repair: defect, cause, files, commit, test, before/after |
| `KNOWN-LIMITATIONS.md` | what was **not** fixed and why |
| `MIGRATION-PLAN.md` | migrations identified but deliberately not executed |
| `ROLLBACK-PLAN.md` | how to undo everything |
| `RELEASE-NOTES.md` | summary for a reviewer |

Machine-readable: `REGRESSION-RESULTS.json`, `BENCHMARK-RESULTS.json`,
`AUDIT-RESULTS.json`, `SHA256SUMS`, and `data/`.

## Scripts (all read-only unless noted)

| script | purpose |
|---|---|
| `capture_baseline.py` | counter capture with per-counter source, definition and timestamp |
| `reconcile_stores.py` | identity-based Neo4j ↔ SQLite reconciliation → manifest |
| `theorem_audit.py` | §25 stratified sampling frame and reproducible sample (seed 20261211) |
| `repro_exact_id.py` | reproduces the §7 defect against the live stores |
| `reopen_false_corrections.py` | **writes** — reopens falsely-closed anomalies; dry-run by default |
| `benchmark.py` | §35 latency and RSS measurement |
| `collect_results.py` | per-file regression run + live counter snapshot |

`reopen_false_corrections.py` is the only script that writes, requires
`--apply`, is idempotent, and records prior state in `revision_history` first.

## Headline findings

1. **Anomaly reports were being auto-closed as `corrected` with zero material
   change** — destroying the evidence that defects exist. All 7 reports, every
   note ending "created 0 separated concept(s)". Five compounding bugs. Fixed;
   production now reports 6 `confirmed` / 1 `corrected`.
2. **`get_provenance` could not return NOT_FOUND for any concept-shaped input.**
   A non-existent id and a malformed string both returned `found: true` with
   confident unrelated matches. Fixed, with a §8 response envelope.
3. **The consolidation stall was an absent worker**, not a blocked one — SIGTERM
   on Dec 8, no supervision installed anywhere. Fixed and tested against the
   exact failure mode.
4. **≥11,784 paper→theorem attributions are necessarily wrong**, derived by
   counting alone: theorem nodes are keyed by name and store one statement, yet
   4,072 names span multiple papers. `Theorem 1` is one node across 426 papers.
5. **Only 7.6 % of theorem nodes have a retrievable original source.**
   `llm_extracted_fallback` is the norm, not an anomaly.
6. **The 1,042 duplicate canonical keys are a feature, not corruption** — all
   size 2, all from the sense-disambiguation path. Merging them would destroy
   the disambiguation layer.
7. **A hardcoded default Neo4j credential ships in the repo** and is the
   fallback whenever `NEO4J_PASSWORD` is unset. Rotation is mandatory, not
   optional; see `SECURITY-AUDIT.md` S1.
