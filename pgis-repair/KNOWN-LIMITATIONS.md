# Known Limitations

What this work did **not** fix, stated plainly. Each entry says why it was left,
so the next pass does not have to rediscover it.

## L1. Open and dangerous

### L1.1 A published default Neo4j credential remains in the code (BLOCKED on authorization)

`SECURITY-AUDIT.md` S1. `paper_consolidator/config.py:15` defines a
`DEFAULT_NEO4J_PASSWORD` constant used as the fallback whenever
`NEO4J_PASSWORD` is unset, mirrored across twelve other tracked locations —
three of them module-level literals with no env override at all. Neo4j
**Community** edition offers no role separation, so a deployment on this
credential has no read-only identity to fall back on and Bolt authentication
grants full read-write access.

Not remediated here because removing the fallback and rotating simultaneously
affects `pgis.service`, `paper-consolidator.service`, `cosmos-dashboard.service`,
`webgl-dashboard.service` and the `neo4j_viz` scripts. The full seven-step
procedure is in `SECURITY-AUDIT.md` S1. **This is the highest-priority
outstanding item.**

### L1.2 Four unsupported theorem nodes remain in the graph

`THEOREM-INTEGRITY.md` T5. The Energy Optimality, surrogate-gradient
convergence, Oja zero-loss and `Ω(N)=O(1)` nodes are still present and still
reachable. Their anomaly reports are now honestly `confirmed` rather than falsely
`corrected`, and retrieval now labels them `EXTRACTOR_INFERENCE` /
`mathematically_verified: false` with warnings — so an agent is no longer misled
— but the nodes themselves are unchanged.

They cannot be quarantined yet: **no subsystem can act on a `:Theorem` node.**
`revision_history`, `dependency_links` and the lifecycle machinery all key on
`CanonicalConcept` / `FormalMechanism` ids, and `:Theorem` has no id at all
(L1.3). Quarantine requires L1.3 first.

### L1.3 `:Theorem` nodes have no stable identifier

Only `name`, `statement` and layout coordinates. Consequences: the §25 sample is
keyed on `elementId()` and so is not stable across node recreation; a theorem
cannot be cited, superseded or quarantined; and nodes are merged on `name`,
which causes L1.4. This single missing property blocks most remaining theorem
work.

### L1.4 Theorem name conflation: ≥11,784 wrong attributions

`THEOREM-INTEGRITY.md` T2. 15,856 of 66,009 paper→theorem edges (24.0 %) point
at a name-keyed node holding one statement. `Theorem 1` is one node attributed
to 426 papers carrying a DeepSeek MLA KV-cache statement; `Efficiency Theorem`
spans 111 papers with a claim about Agile project management.

Mitigated but not fixed: retrieval now reports `attributed_paper_count` and
warns that at most one attribution can be correct. The fix is to key theorem
identity on `(paper_hash, name)` or a statement hash — a graph migration
(`MIGRATION-PLAN.md` M2).

### L1.5 34,862 relationship targets are unresolvable by construction

`MCP-CONTRACT.md` D3. 75.2 % of all `scientific_relationships` declare
`target_type='CanonicalConcept'` with a synthesized `subj:<text>` id matching
zero rows. Mitigated: exact-ID resolution now returns `NOT_FOUND` with an
explanation for these rather than confident unrelated matches. Not fixed:
`claims.py:608` still mints them, so the population grows.

Fixing it means either canonicalizing the subject before binding, or typing the
edge honestly (`target_type='UnboundClaimSubject'`) so it stops claiming to
reference a concept. The second is cheap and was deferred only to keep this
pass's blast radius small.

### L1.6 945 duplicate `:Paper` nodes and no Neo4j constraints at all

`STORE-RECONCILIATION.md` R2. `SHOW CONSTRAINTS` returns empty. 968 surplus
nodes let one document vote several times in support counts, inflating the
degree statistics §18 depends on. A uniqueness constraint **cannot** be created
until the duplicates are merged, and merging re-points relationships — a graph
migration (`MIGRATION-PLAN.md` M1).

## L2. Diagnosed, repair designed, not applied

### L2.1 Canonical over-splitting

`CANONICAL-IDENTITY.md` C2. ~911 pairs split on unreliable single-label
discipline inference, fragmenting paper support. Deliberately **not** merged:
§17 forbids assuming duplicate keys should merge, and C1 shows these records are
the disambiguation feature working. The schema also has no way to express
"these are the same, pending review" — `identity_constraints` encodes only the
negative. Needs a `sense_identity_key` column plus a reversible merge-candidate
queue (`MIGRATION-PLAN.md` M3).

### L2.2 Morphological variants not unified

The SNN pair (`spiking neural network` / `spike neural network`) has *different*
normalized keys, so it is invisible to every duplicate-key metric.
`normalization.py:505` folds case, hyphens and underscores but does not stem. A
stemming pass would catch it and is low-risk, but changes `normalized_key` for
existing rows — a data migration, not a code tweak.

### L2.3 Queue and failure state unrepresentable

`OPERATIONAL-DIAGNOSIS.md` O2. `paper_checkpoints` only ever receives rows on
success, so \(F_t\) cannot be represented and there is no dead-letter queue.
`assess_pipeline_health` now derives `queue_depth` by set reconciliation and
warns on a backlog with no live worker, but a failed paper still leaves no trace.

### L2.4 `creation_method='author_stated'` on 37,861 rows

`MCP-CONTRACT.md` D4 / `CONFLICT-VERIFICATION.md` V3. The label is applied
unconditionally to edges whose subject→target binding is extractor inference,
and `consolidation_reader.py:66` surfaces it as `author_stated_relationship`.
Correcting it means relabelling 37,861 existing rows — reversible, but a data
migration with its own validation.

## L3. Required by the brief, not delivered

| § | requirement | status |
|---|---|---|
| §14 | full \(S_0 \to E_1 \to P_2 \to F_3 \to C_4 \to V_5\) transformation chain | **not built.** `provenance_records` (34,278) covers \(S_0\); `epistemic_classifications` partially covers \(P_2\); prompt/model/config versions per transformation are not recorded anywhere, so the chain cannot be reconstructed. |
| §16 | bounded source recovery | **not built.** Scoped: `pdf_inventory` holds 118,500 hashes but covers only **326 of 8,481** unrecoverable papers (3.8 %). The nodes store `pdf_path` and `name`, not DOIs or arXiv ids, so remote recovery has little to key on. No network access was performed. |
| §20 | 5 of 12 conflict relationship labels | missing `CONDITIONAL_CONTRADICTION`, `DIFFERENT_DEFINITION`, `NUMERICAL_DISAGREEMENT`, `APPARENT_CONFLICT`, `UNSUPPORTED_EXTRACTION`, `INSUFFICIENT_EVIDENCE`. `NUMERICAL_DISAGREEMENT` is the cheapest win — claims already carry `quantitative_value` and `units`. |
| §21 | candidate blocking / dedup | **deliberately deferred.** Optimizing generation is premature while 75 % of the population is dangling (L1.5). |
| §23 | downstream dependency revalidation | partially present (`dependency_links`, 69 rows; `invalidate_dependents` called during cluster repair) but never exercised for theorem or claim corrections. |
| §25 | fabrication rate | **deliberately not computed.** §25 forbids deriving one from LLM heuristics, and 23 % of any sample is a priori inaccessible. The frame, strata, weights and seed are delivered; the 77 `PENDING_SOURCE_REVIEW` records need source reading, which needs §16. |
| §26 | recurring quality metrics | one-shot measurements only; nothing is scheduled or trended. |
| §27 | `build_context` epistemic budgeting | **not changed.** Benchmarked at 1,055 ms cold. Provenance-aware token allocation not implemented. |
| §28 | `find_compositions` semantics | **not changed.** `Composable(M₁,M₂|A)` as a conditional property, and the TriMod-STDP regression case, are untouched. |
| §30 | fundamentality score semantics | **verified unchanged**, not extended. How corrected claims should affect rankings is unanswered. |
| §33 | concurrency / migration fixtures | the suite covers identity, epistemic, conflict and MCP correctness, plus pipeline liveness. Concurrent-ingestion and partial-transaction fixtures are absent. |
| §34 | property-based testing | invariants are asserted as **example-based** tests, not generated. Idempotence of `Consolidate` is not tested at all. |
| §36 | the ten-step correction lifecycle | steps 1–2 and 7–9 demonstrated (defect encountered, reported, honest revision applied, future retrieval corrected). Steps 3–6 (source recovery → validated correction) and step 10 (agents stop repeating the error) are not demonstrated. |
| §37 | PG-INTEL-01 expansion | **not prepared.** Correctly gated: §37 says prepare only after repair work is validated, and L1.1–L1.6 remain open. |

## L4. Methodological caveats on what *was* delivered

- **Prior audit artifacts are unrecoverable.** `/workspace/pgis_audit_2026-12-11/`
  and `/workspace/MASTER_DOCUMENT.md` do not exist on worlock. The December 11
  sample identities cannot be reused, so the new theorem sample is a fresh draw
  that happens to share the seed, not a continuation.
- **Counters moved during the work.** Consolidation was restarted mid-session by
  design, so figures captured at different points differ legitimately
  (checkpoints 34,027 → 34,314+). Every artifact carries its own timestamp;
  numbers across documents should be compared by timestamp, not assumed
  simultaneous.
- **Benchmarks were taken under live load**, with ingestion and consolidation
  running. They reflect real conditions but are not a controlled comparison, and
  there is no pre-change benchmark for the same cases — only the structural
  argument that an indexed primary-key lookup (1.65 ms) replaced a fulltext scan
  over 86,797 concepts (111.64 ms on the surviving discovery path).
- **One in-repo bug was found and fixed in my own first attempt**: `AMBIGUOUS`
  was briefly forcing `found: false` on legitimate discovery results. Caught by
  the live repro before commit; the narrower `NO_RESULT_STATUSES` set is what
  shipped.
