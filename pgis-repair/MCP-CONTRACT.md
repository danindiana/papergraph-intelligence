# MCP Contract Defects — §7, §8, §9

## D1. `get_provenance` cannot return NOT_FOUND for any concept-shaped input (REPRODUCED)

**Severity: critical.** This is strictly worse than the December 11 audit reported.

### Root cause

`pgis/retrieval.py:1167` `RetrievalService.get_provenance()` resolves in three ordered steps:

1. paper provenance — exact lookups (`get_provenance_record`, `get_checkpoint`, `resolve_paper_record`)
2. mechanism provenance — exact lookup (`get_mechanism`)
3. concept provenance — **`self.consolidation.resolve_concept(ident)`**

Step 3 is the defect. `resolve_concept` is the *discovery* resolver: it performs FTS/lexical
matching over concept names and acronym expansions. `get_provenance` hands it a **canonical
identifier** as though it were a free-text search term. There is **no exact `canonical_id` lookup
anywhere in the function**, even though `ConsolidationStore.get_canonical_by_id()` already exists
at `paper_consolidator/store.py:1425` and `get_canonicals_by_ids()` at `:1394`.

The guard is `if resolved.get("canonical_matches") or asgns or resolved.get("senses")`. Because
lexical search over 86,797 concepts almost always returns *something*, the function reports
`found: true` virtually unconditionally.

### Reproduced behavior (`data/repro_exact_id_before.json`)

Driver: `repro_exact_id.py`, run in-process against the live read-only stores.

| requested identifier | `found` | returned instead |
|---|---|---|
| `cc_3b75cb9520e3d5e8` (exists: *Spiking Neural Network (SNN)*) | `true` | CCMOR, CC0, Cyclomatic Complexity (CC), Clip Context (CC), Concept Clustering (CC) |
| `cc_9332fa54fd678325` (exists: *Spike Neural Network (SNN)*) | `true` | identical 5 unrelated "CC" concepts |
| `cc_0000000000000000` (**does not exist**) | **`true`** | identical 5 unrelated "CC" concepts |
| `clm_00ed14715fcf797b` (exists as a claim) | `true` | Continuous LogMiner (CLM), Context Language Model (CLM), Character-level Language Model (CLM) |
| `subj:latent optimization` (synthetic rel. target) | `true` | Personalized Optimization, Subject-Prior Optimization, Subject Skill |
| `!!!not-an-id!!!` (**malformed**) | **`true`** | Notice (N), Memory Note (m_i), Apophatic Method |
| `mech_mined_41cd957247d1dcec` | `true` | **correct** — "Domain Gap" (step 2 does an exact lookup) |
| `spiking neural networks for energy efficiency` (NL query) | `true` | **correct** — both SNN concepts rank 1 and 2 |

Three things this establishes:

1. The identifier prefix is being lexically tokenized. `cc_` matches the acronym **CC**, `clm_`
   matches **CLM**. The failure is systematic across every ID namespace whose prefix resembles an
   acronym — not specific to the two IDs in the audit.
2. **A non-existent and even a malformed identifier both return `found: true`.** An agent has no
   way to learn the entity is absent. This directly violates §7's required
   \(\operatorname{Resolve}(id)=\mathrm{NOT\_FOUND}\) for \(id\notin D\), and the §34 property
   \(\operatorname{Resolve}(id)=x\implies\operatorname{Identity}(x)=id\).
3. The data is **not** missing. Both canonical records exist and are returned correctly by the
   natural-language query. Only the exact-identity path is broken, so the fix is local to
   resolution and needs no data migration.

Confirmed present in the store:

| canonical_id | preferred_name | normalized_key | lifecycle_state | verification_status |
|---|---|---|---|---|
| `cc_3b75cb9520e3d5e8` | Spiking Neural Network (SNN) | `spiking neural network` | provisional | verified_conditional |
| `cc_9332fa54fd678325` | Spike Neural Network (SNN) | `spike neural network` | provisional | candidate_available |

### Fix

Insert an exact-identity stage ahead of all discovery, dispatched on identifier namespace, and
make discovery reachable only for inputs that are not identifier-shaped. See
`IMPLEMENTATION-LOG.md` D1.

## D2. No response envelope (§8) (CONFIRMED)

Every probe returned `resolution_mode`, `fallback_used` and `status` as **absent**. An agent
cannot distinguish an exact hit from a lexical guess, because the response carries no field that
expresses the difference. There is no `request_id`, `requested_identifier`, `resolved_identifier`,
`evidence_status`, `data_watermark`, `warnings`, `limitations` or `truncated` field.

`freshness` *is* present (from `get_status_snapshot()`), so there is an existing hook to extend
rather than a greenfield addition.

## D3. 34,862 relationship targets are unresolvable by construction (CONFIRMED)

`paper_consolidator/claims.py:608` creates relationships with

```python
target_type = "FormalMechanism" if target_mech else "CanonicalConcept"
target_id   = target_mech["mechanism_id"] if target_mech else f"subj:{skey[:60]}"
```

When no mechanism matches, the edge declares `target_type="CanonicalConcept"` and synthesizes
`target_id = "subj:<normalized subject>"`. Measured against the live store:

| rel_type | target_type | target id shape | rows |
|---|---|---|---:|
| `LIMITS_APPLICABILITY_OF` | CanonicalConcept | **synthetic `subj:`** | 34,348 |
| `LIMITS_APPLICABILITY_OF` | FormalMechanism | real | 2,958 |
| `COUNTEREXAMPLE_TO` | CanonicalConcept | **synthetic `subj:`** | 512 |
| `COUNTEREXAMPLE_TO` | FormalMechanism | real | 41 |
| `FAILS_TO_REPLICATE` | CanonicalConcept | **synthetic `subj:`** | 2 |

Total `subj:`-targeted rows: **34,862** — 75.2 % of all 46,365 `scientific_relationships`.

`SELECT COUNT(*) FROM canonical_concepts WHERE canonical_id LIKE 'subj:%'` returns **0**. Not one
of these 34,862 targets is a real CanonicalConcept. The edges assert a typed relationship to an
entity that does not exist, and — because of D1 — looking one up returns confident unrelated
matches rather than an error.

This also explains much of §21's candidate explosion: the same subject can receive both a real
mechanism edge and a synthetic `subj:` edge. `Latent Optimization` is observed with both
`mech_mined_41cd957247d1dcec` and `subj:latent optimization`, double-counting one relationship.

## D4. `author_stated` overstates the epistemic status of an inferred edge (CONFIRMED)

37,861 rows (81.7 % of all relationships) carry `creation_method='author_stated'`, assigned
unconditionally at `paper_consolidator/claims.py:608` in Pass 1. `pgis/consolidation_reader.py:66`
maps that to the category `author_stated_relationship`, and `pgis/retrieval.py:755` advertises that
category to agents as separated from mere extraction.

What the authors actually stated is a **limitation about a subject**. *What that limitation limits*
is chosen by PGIS using a normalized-key dictionary hit, falling back to a substring scan:

```python
blob = f" {normalize_concept_key(c['subject'])} {normalize_concept_key(c['object_outcome'])} "
for mk, m in mech_by_key.items():
    if len(mk) >= 6 and f" {mk} " in blob:
        target_mech = m
        break
```

The subject–target binding is **extractor inference**, and in 34,862 of these cases the binding
target does not exist at all (D3). Labeling the resulting edge `author_stated` and surfacing it as
`author_stated_relationship` is precisely the §12 escalation that extraction must not perform:
reformatting and association are not author attestation. Per §11 the correct classification for
the binding is `EXTRACTOR_INFERENCE`, while the underlying limitation claim may legitimately be
`AUTHOR_HYPOTHESIS` or `EMPIRICAL_OBSERVATION`.

Note the data is internally inconsistent about this: all 37,861 rows sit at
`verification_status='candidate_available'`, which is honest. It is the `creation_method` and the
derived epistemic category that overstate.

## D5. Capability manifest (§9) — no defect reproduced

`/api/capabilities` is authenticated and `pgis/mcp_server.py` declares all 15 tools statically in
one list (`search_papers`, `search_concepts`, `expand_concept`, `find_evidence`,
`find_connections`, `find_counterevidence`, `get_source_passage`, `build_context`,
`resolve_concept`, `search_mechanisms`, `find_equivalences`, `get_mechanism`, `find_compositions`,
`get_provenance`, `report_anomaly`). `pgis/server.py:191` already emits client-side
reinitialization guidance naming the seven tools that were missing from the earlier 8-tool Hermes
session. The earlier truncation is therefore consistent with a stale **client** manifest cache, not
a server-side omission. Regression coverage for negotiation/restart is still absent — recorded in
`KNOWN-LIMITATIONS.md`, not claimed as fixed.
