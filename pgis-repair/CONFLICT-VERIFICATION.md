# Conflict Verification — §19, §20, §21, §29

## V1. Why zero empirical conflicts are verified: UNIMPLEMENTED (CONFIRMED)

§19 lists eight candidate explanations. The answer is the first:
**empirical verification is unimplemented.** Not disabled, not unscheduled, not
blocked on missing sources, not failing silently.

Established from the authoritative SQLite integration store, not a Neo4j sample.

### The counter's actual definition

`paper_consolidator/store.py:2806`:

```sql
SELECT COUNT(*) FROM scientific_relationships
WHERE rel_type IN (<CONFLICT_REL_TYPES>) AND creation_method = 'human_reviewed'
```

So **"verified empirical conflict" is defined as "a human reviewed it."** There
are 28 `human_reviewed` rows in the whole store and none of them is
conflict-typed, hence 0. No code path can produce a nonzero value without human
action.

Conversely `verified_mathematical_properties` counts
`creation_method IN ('symbolically_verified','computationally_tested')` among
conflict-typed relationships — which is why the audit's **4** and my earlier
**7** differ: 7 counts those creation methods across *all* relationship types,
4 restricts to conflict types. Both are correct under their own definitions; the
definitions were simply never stated. A reconciliation note is now in
`BASELINE.md`.

### What the "verification" layer actually is

`MechanismEngine.verify_and_record_narrow_math_properties`
(`paper_consolidator/mechanisms.py:1277`) runs exactly **four hand-written
checks**:

1. `verify_translation_invariance_softmax_vs_divisive()`
2. `verify_iia_softmax_vs_context_divisive()`
3. `verify_binary_softmax_ddm_choice_correspondence()`
4. `verify_noisy_logistic_normal_boundaries()`

There is no general verifier. Its own docstring is explicit that it
"never manufactures direct empirical conflicts" — a correct and conservative
choice, exactly what §19 asks for when it says not to lower verification
requirements to produce positive numbers.

### Where candidates come from

`paper_consolidator/claims.py:640-690` compares opposing claims on a shared
normalized subject across distinct papers, and already applies a scope check
before labelling:

```python
compatible, reason = _regimes_compatible(pc, nc)
if not compatible:
    rel_type = "INCOMPATIBLE_ASSUMPTIONS" if "Incompatible assumptions" in reason \
               else "DIFFERENT_EXPERIMENTAL_REGIME"
elif pc["environment_or_population"] and nc["environment_or_population"]:
    rel_type = "EMPIRICALLY_DISAGREES_WITH"
else:
    rel_type = "UNRESOLVED_TENSION"
```

Every edge is written at `verification_status='candidate_available'`. This is
**§20's scope-aware comparison already partly implemented** — it distinguishes
`DIFFERENT_EXPERIMENTAL_REGIME`, `INCOMPATIBLE_ASSUMPTIONS` and
`UNRESOLVED_TENSION` rather than calling every polarity clash a contradiction,
and it requires both claims to carry an `environment_or_population` before
alleging empirical disagreement. The gap is adjudication, not candidate
typing.

Observed distribution:

| rel_type | rows | verification |
|---|---:|---|
| `LIMITS_APPLICABILITY_OF` | 37,308 | all `candidate_available` |
| `USES_MECHANISM` | 6,343 | not a conflict relation |
| `UNRESOLVED_TENSION` | 1,625 | all `candidate_available` |
| `COUNTEREXAMPLE_TO` | 554 | mixed |
| `DIFFERENT_EXPERIMENTAL_REGIME` | 161 | all `candidate_available` |
| `SUPPORTS` | 150 | not a conflict relation |
| **`EMPIRICALLY_DISAGREES_WITH`** | **116** | **all `candidate_available`** |
| `INSTANTIATES_PRIMITIVE` | 100 | not a conflict relation |
| `FAILS_TO_REPLICATE` | 2 | candidate |
| `MATHEMATICALLY_EQUIVALENT_TO` | 2 | verified |
| `APPROXIMATES_UNDER` / `COMPOSES_WITH` / `INCOMPATIBLE_ASSUMPTIONS` / `STRUCTURALLY_ANALOGOUS_TO` | 1 each | — |

46,365 rows total; **46,330 (99.92 %) are unadjudicated candidates.**

## V2. The candidate "explosion" is mostly dangling applicability edges (CONFIRMED)

§21 asks about growth from ~1,668 to 39,763. The dominant term is
`LIMITS_APPLICABILITY_OF` at 37,308 rows — 80.5 % of all relationships — and
`MCP-CONTRACT.md` D3 establishes that **34,348 of them target a synthesized
`subj:<text>` pseudo-identifier that matches no stored CanonicalConcept**
(`SELECT COUNT(*) FROM canonical_concepts WHERE canonical_id LIKE 'subj:%'` → 0).

So the bulk of the "conflict candidate" population consists of edges that:

- cannot be verified, because their target does not exist;
- cannot be traversed to anything;
- inflate `conflict_candidates_indexed` by construction;
- and double-count, since a subject can receive both a real
  `FormalMechanism` edge and a `subj:` edge (`Latent Optimization` has both
  `mech_mined_41cd957247d1dcec` and `subj:latent optimization`).

Measuring candidates-per-claim against 103,305 structured claims gives ~0.45,
which sounds modest; measuring *verifiable* candidates per claim gives
approximately 11,500/103,305 ≈ 0.11. Neither figure is meaningful while 75 % of
the population is dangling. **Dedup and blocking work on §21 is premature until
D3 is fixed**, since it would be optimizing the generation of unusable edges.

## V3. `creation_method='author_stated'` overstates 37,861 rows (CONFIRMED)

Detailed in `MCP-CONTRACT.md` D4. In brief: Pass 1 of claim consolidation
assigns `creation_method="author_stated"` unconditionally
(`claims.py:608`), and `pgis/consolidation_reader.py:66` maps that to the
epistemic category `author_stated_relationship`, which `retrieval.py` advertises
as distinct from mere extraction.

What the authors stated is a limitation *about a subject*. *What it limits* is
chosen by PGIS via a normalized-key dictionary hit with a substring fallback —
extractor inference, and in 34,862 cases inference onto a target that does not
exist. Under §11 the binding is `EXTRACTOR_INFERENCE`; under §12, association
and reformatting are not attestation.

The data is internally inconsistent in a revealing way: all 37,861 rows sit at
`verification_status='candidate_available'`, which is honest. Only
`creation_method` and the derived category overstate.

## V4. Repair applied: honest disclosure (§29) (IMPLEMENTED → TESTED)

§19 forbids inventing verifications and §29 requires that an empty
counterevidence result not imply correctness. The verifier is deliberately
absent, so the defensible repair is disclosure, not fabrication.

`find_counterevidence` already returned `verified_empirical_conflicts_indexed: 0`
— but a bare zero cannot distinguish three very different situations: "none
matched this topic", "the corpus contains none", and "no mechanism exists that
could ever make this nonzero". It was the third.

Added `verification_subsystem_status` to every `find_counterevidence` response
(`pgis/retrieval.py::_conflict_verification_status`):

```json
{
  "empirical_adjudication": "not_implemented",
  "empirical_adjudication_note": "PGIS has no automated empirical conflict adjudicator. A conflict counts as 'verified empirical' only once a human reviews it (creation_method='human_reviewed'). … verified_empirical_conflicts_indexed=0 says nothing about whether contradictions exist in the corpus.",
  "mathematical_verification": "implemented_narrow_scope",
  "mathematical_verification_note": "Limited to four hand-written symbolic/computational checks … bounded by those checks, not by the corpus.",
  "unverified_candidate_backlog": 40244,
  "interpretation_of_empty_result": "An empty counterevidence result means no candidate matched this topic above the specificity threshold. It is NOT evidence that the proposition is correct, and NOT evidence that no contradicting paper exists.",
  "candidates_are_not_conflicts": "CandidateConflict(a,b) does not imply VerifiedConflict(a,b). …"
}
```

Verified live against the deployed service. Regression:
`tests/test_conflict_verification_disclosure.py`, 7 cases — including that the
block survives a missing/null coverage payload, that the counts are echoed so a
zero is attributable, and that the block actually reaches the tool response
rather than merely existing.

No counter was incremented and no verification requirement was weakened.

## V5. Scope-aware comparison (§20) — status

§20's seven-step procedure, against what exists:

| § | requirement | status |
|---|---|---|
| 1 | same quantity addressed | partial — `normalize_concept_key(subject)` matching |
| 2 | definitions agree | **absent** |
| 3 | assumptions overlap | present — `_regimes_compatible` → `INCOMPATIBLE_ASSUMPTIONS` |
| 4 | conditions comparable | present — `environment_or_population` gate, `DIFFERENT_EXPERIMENTAL_REGIME` |
| 5 | uncertainty intervals | **absent** — `quantitative_value`/`units` exist on claims, unused in comparison |
| 6 | genuinely inconsistent | polarity only (`_polarity(predicate)`) |
| 7 | independently supported | **absent** |

Of §20's twelve required relationship labels, seven exist in
`SCIENTIFIC_RELATIONSHIP_TYPES`: `DIRECT_CONTRADICTION` (as
`DIRECTLY_CONTRADICTS`), `DIFFERENT_EXPERIMENTAL_REGIME`,
`DIFFERENT_ASSUMPTIONS` (as `INCOMPATIBLE_ASSUMPTIONS`),
`LIMITS_APPLICABILITY_OF`, `COUNTEREXAMPLE_TO`, `UNRESOLVED_TENSION`,
`EMPIRICALLY_DISAGREES_WITH`. Missing: `CONDITIONAL_CONTRADICTION`,
`DIFFERENT_DEFINITION`, `NUMERICAL_DISAGREEMENT`, `APPARENT_CONFLICT`,
`UNSUPPORTED_EXTRACTION`, `INSUFFICIENT_EVIDENCE`.

`NUMERICAL_DISAGREEMENT` is the cheapest real gain available — claims already
carry `quantitative_value` and `units`, so comparing magnitudes with unit
checking requires no new data. Not implemented here; recorded in
`KNOWN-LIMITATIONS.md` with the others.
