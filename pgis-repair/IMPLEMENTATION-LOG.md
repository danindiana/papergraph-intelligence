# Implementation Log

Per §40, each completed repair with its defect, root cause, files, commit,
regression test, before/after behaviour, remaining limitations, migration needs
and rollback.

Branch `fix/pgis-repair-phase1` off `1a92089`. Tests: **109 passed / 6 xfailed →
187 passed / 6 xfailed**, all green (`REGRESSION-RESULTS.json`).

---

## I1. Consolidation stall — CONFIRMED → IMPLEMENTED → TESTED

**Defect.** Consolidated papers frozen at 34,027 since 2026-12-08 20:17:15 while
ingestion advanced ~300 papers.

**Root cause.** No `paper_consolidator` process existed. SIGTERM at 20:21:28 on
Dec 8, clean shutdown, nothing restarted it. `configs/paper-consolidator.service`
was never installed, and would not have helped: `Restart=on-failure` does not
restart a clean exit, it supplied no `NEO4J_PASSWORD`, and it had no mount or
Docker ordering. Eight other §5 candidates ruled out individually
(`OPERATIONAL-DIAGNOSIS.md` O1).

**Files.** `configs/paper-consolidator-system.service` (new).

**Commit.** `bf770b8`.

**Before.** Checkpoint age 3 days and growing; backlog 305 papers; no supervisor.

**After.** Backlog drained; `service_state='running'`, heartbeat sub-second,
62 papers/min. SIGTERM test: worker killed, systemd logged "Deactivated
successfully" then "Scheduled restart job, restart counter is at 1", new PID
active. **Under the repo unit this exact sequence would not have restarted.**

**Verification order.** Backed up `consolidation.db` (sha256 recorded) and ran a
bounded `run-once --batch-size 5` **before** installing supervision: 5
processed, 0 failed, Neo4j synced — proving no code defect blocked consolidation.

**Remaining.** No dead-letter queue; `paper_checkpoints` still records only
successes (`KNOWN-LIMITATIONS.md` L2.3).

**Rollback.** `ROLLBACK-PLAN.md` R2.

---

## I2. `get_provenance` silent exact-identifier fallback — REPRODUCED → IMPLEMENTED → TESTED

**Defect.** §7's reported degradation, but worse: **every** concept-shaped input
returned `found: true`, including non-existent and malformed identifiers.

**Root cause.** `pgis/retrieval.py` step 3 passed the identifier to
`resolve_concept`, the lexical discovery resolver. `cc_` matched the acronym
"CC", `clm_` matched "CLM". No exact `canonical_id` lookup existed anywhere in
the function, although `ConsolidationStore.get_canonical_by_id()` had been
available at `store.py:1425` all along.

**Files.** `pgis/identity.py` (new), `pgis/retrieval.py`,
`pgis/consolidation_reader.py`, `paper_consolidator/store.py`.

**Commit.** `bf770b8`. **Test.** `tests/test_exact_identity_resolution.py` (36).

**Before → after** (`data/repro_exact_id_before.json` / `_after.json`):

| input | before | after |
|---|---|---|
| `cc_3b75cb9520e3d5e8` | found=true, returned CCMOR/CC0/Cyclomatic Complexity | `ok`, `exact_id`, resolves to **Spiking Neural Network (SNN)** |
| `cc_9332fa54fd678325` | same 5 unrelated "CC" concepts | `ok`, resolves to **Spike Neural Network (SNN)** |
| `cc_0000000000000000` | **found=true** | `NOT_FOUND` |
| `clm_00ed14715fcf797b` | Continuous LogMiner (CLM) etc. | `ok`, resolves to the claim |
| `subj:latent optimization` | 8 unrelated concepts | `NOT_FOUND`, typed `synthetic_relationship_target` |
| `!!!not-an-id!!!` | **found=true**, "Apophatic Method" | `INVALID_ARGUMENT` |
| natural-language query | correct | correct, now labelled `resolution_mode: discovery` |

Verified end-to-end over the live `/mcp` endpoint.

**Also.** §8 response envelope (`request_id`, `resolution_mode`,
`requested_identifier`, `resolved_identifier`, `status`, `fallback_used`,
`evidence_status`, `data_watermark`, `warnings`, `limitations`, `truncated`).
`ConsolidationStore.get_row_by_id` uses a fixed table/column allowlist since
neither can be parameterized in SQL.

**Self-correction during implementation.** My first version put `AMBIGUOUS` in
the set that forces `found: false`, which broke legitimate discovery results.
Caught by the live repro before commit; shipped with the narrower
`NO_RESULT_STATUSES`.

**Remaining.** Applied to `get_provenance` only. Other tools accepting
identifiers are not yet gated (§7 asks for consistency across all relevant
tools).

---

## I3. Misleading health indicators — CONFIRMED → IMPLEMENTED → TESTED

**Defect.** `/health` returned `{"status":"ok"}` throughout the three-day stall;
`papers_per_min` held 1557.47 for three days after the worker died; nothing
compared a self-reported `service_state` against its heartbeat.

**Files.** `paper_consolidator/health.py` (new), `paper_consolidator/store.py`,
`pgis/retrieval.py`, `pgis/server.py`, `tests/test_pgis_security_hardening.py`.

**Commit.** `bf770b8`. **Test.** `tests/test_pipeline_health.py` (10), including
the Dec 8 stall replayed as a fixture and the harder case the incident did not
produce — `running` with a stale heartbeat.

**After.** `assess_pipeline_health` derives liveness from stored timestamps, not
self-report, and separates `process_healthy` from `pipeline_progressing`.
Live: `worker_liveness: live`, `queue_depth: 114`, `heartbeat_age_seconds: 0.9`,
`reported_state_trustworthy: true`. Carried on **every** MCP response via
`freshness`. `/health` now declares `scope: process_liveness_only`.

The G5 no-leak assertion was **tightened**, not relaxed: it now pins the exact
key set and asserts the absence of every manifest/version/count/path key.

---

## I4. Anomalies auto-closed as `corrected` — CONFIRMED → IMPLEMENTED → TESTED

**Defect.** The most consequential finding. On restart the auditor marked **all
7** anomaly reports `corrected` within three minutes, every note ending
"created 0 separated concept(s)". Verified immediately afterwards that all three
unsupported theorem nodes were present and unchanged and the SNN pair still
split. `anom_f57b4415c9f736` is decisive: it reported the I2 defect, was closed
`corrected` on Dec 8, and I reproduced that defect in full on Dec 11.

**Root cause.** Five compounding bugs (`ANOMALY-LIFECYCLE.md` A1):
1. entity ids and report prose handed to a lexical concept search — the Energy
   Optimality text matched **Wireless Power Transfer** and **Spiking Activity**,
   which became the repair targets;
2. `split_and_repair_cluster` returns `repaired: True` on its normal success
   path whether or not anything changed;
3. `corrected` inferred from "some action ran", with no check of entity type or
   relevance;
4. notes read `res["new_canonicals"]`, a key the engine never returns — so every
   note has always said "created 0", including for 446 genuine splits;
5. `enqueue_audit`'s `ON CONFLICT` never reset `status`, making the queue
   write-once so a reopened anomaly could never be re-audited.

**Files.** `paper_consolidator/auditor.py`, `paper_consolidator/repair.py`,
`paper_consolidator/store.py`, `pgis-repair/reopen_false_corrections.py` (new).

**Commit.** `aef56ec`. **Test.** `tests/test_anomaly_lifecycle.py` (10).

**Before.** 7/7 `corrected`, 0 defects fixed.
**After (live).** 6 `confirmed` (real, open) + 1 `corrected` (the one genuinely
fixed, notes naming the fix and its test). The Energy Optimality note now reads:

> "No exactly-identified canonical concept or mechanism in this report.
> Unresolved reference(s): a339ec501bbff932. The report concerns a Paper or a
> node attached to one… so the reported defect is out of its scope and remains
> open. Lexical search of the report text suggested cc_a3b84429c801d2a6,
> cc_a42c3f9cbbe0f28d; **not acted on**, because a prose match is not the
> reported entity."

**Data change applied.** Idempotent, dry-run by default, prior disposition and
notes preserved verbatim in `revision_history` before any write.

**Rollback.** `ROLLBACK-PLAN.md` R3.

---

## I5. Default-deny epistemic annotation — CONFIRMED → IMPLEMENTED → TESTED

**Defect.** A `:Theorem` reaches an agent as `name` + `statement` with no
epistemic qualification. Enrichment existed but was conditional, so the
**15,428 of 54,113 theorem names (28.5 %)** with no classification row got
nothing — and silence reads as endorsement. `search_concepts` and
`expand_concept` enriched no theorem at all.

**Files.** `pgis/epistemic_guard.py` (new), `pgis/retrieval.py`,
`pgis/graph_store.py`.

**Commit.** `8ac45ad`. **Test.** `tests/test_epistemic_guard.py` (15).

**After (live over `/mcp`).** Energy Optimality Theorem returns
`evidence_category: EXTRACTOR_INFERENCE`, `epistemic_class:
unclassified_extraction`, `mathematically_verified: false`, plus an explicit
warning. `Theorem 1` returns `attributed_paper_count: 426` with:

> "This theorem node is attributed to 426 distinct papers but stores one
> statement, so at most 1 of the 426 attributions can be correct."

— while showing `paper_name: slides-105-mpls-sessa-ietf105-lsp-ping-iana-draft-01.pdf`
against a statement about DeepSeek MLA KV cache.

**Also.** The theorem Cypher now aggregates `attributed_paper_count`; it
previously returned **one row per attributed paper**, so a 426-way node
amplified the result set.

---

## I6. Conflict verification disclosure — CONFIRMED → IMPLEMENTED → TESTED

**Defect.** `verified_empirical_conflicts_indexed: 0` could not be distinguished
from "none for this topic" or "the corpus has none". It is in fact "no mechanism
exists that could make this nonzero".

**Root cause.** The counter is defined as `creation_method='human_reviewed'`
(`store.py:2806`), so only human action can produce a nonzero value, and the
mathematical layer is four hand-written checks whose docstring states it
"never manufactures direct empirical conflicts". §19's answer is
**unimplemented** — not disabled, blocked or failing.

**Files.** `pgis/retrieval.py` (`_conflict_verification_status`).

**Commit.** `7b43a96`. **Test.**
`tests/test_conflict_verification_disclosure.py` (7).

**After.** Every `find_counterevidence` response carries
`verification_subsystem_status` declaring `empirical_adjudication:
not_implemented`, naming the four checks that bound the math layer, reporting
the 40,244 unadjudicated backlog, and stating that an empty result is **not**
evidence the proposition is correct and that `CandidateConflict(a,b)` does not
imply `VerifiedConflict(a,b)`.

No counter was incremented and no verification requirement weakened.

---

## I7. Findings delivered as diagnosis only (no code change)

| finding | artifact | why not fixed |
|---|---|---|
| 8,481 Neo4j-only papers, sources deleted; 10,921 theorems attributable only to them | `STORE-RECONCILIATION.md` R3 | sources are permanently gone; §4 forbids deleting papers |
| 945 duplicate `:Paper` nodes; **no Neo4j constraints exist at all** | R2 | graph migration (`MIGRATION-PLAN.md` M1) |
| 15,856 conflated paper→theorem edges; ≥11,784 necessarily wrong | `THEOREM-INTEGRITY.md` T2 | needs theorem ids first (M2) |
| only 7.6 % of theorems have a retrievable source | T3 | measurement; bounds what §16 can achieve |
| 1,042 duplicate canonical keys are a **feature**, not corruption | `CANONICAL-IDENTITY.md` C1 | merging would destroy disambiguation |
| canonical over-splitting on unreliable discipline inference | C2 | needs a reversible merge-candidate queue (M3) |
| live Neo4j password = repo default, Bolt LAN-open | `SECURITY-AUDIT.md` S1 | rotation breaks five services at once; needs authorization |
| §25 stratified frame, seed 20261211, weights, 23/100 a priori inaccessible | `THEOREM-INTEGRITY.md` T4 | assessments need source reading (§16, not built) |

---

## I8. Scope discipline

Per §41, nothing outside PGIS/PaperGraph was touched. No neural-architecture
work, no H2/H3, no Grayskull, no TT-EXEC-02, no Hermes architecture changes. The
user's unrelated working-tree edits to `paper_proc_smrtevict.py` and
`tests/test_smrtevict_helpers.py` were deliberately never staged and remain
intact.

`papers.db` was opened `mode=ro` throughout and never written. All Neo4j access
was through READ sessions and no graph mutation was performed by this work — the
only graph writes were the consolidator's own normal incremental sync once
supervision was restored.
