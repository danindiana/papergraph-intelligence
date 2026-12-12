# Theorem Integrity — §10, §25

Artifacts: `theorem_audit.py` → `data/theorem_frame_summary.json`,
`data/theorem_frame.jsonl.gz` (54,163 rows, gzipped), `data/theorem_sample.jsonl`
(100 rows, sha256 `5b8ba621a212243240c67d7e61f745245dbad867a4aad0e79f02affc3757631e`),
`data/theorem_name_collisions.json`.

## T1. Sampling frame reconciled (CONFIRMED)

| Quantity | Value |
|---|---:|
| `:Theorem` nodes | 54,163 |
| Paper→Theorem relationships | 66,009 |
| Relationships per node | 1.2187 |
| **Orphan theorems (no paper edge)** | **0** |
| Multi-paper attributed theorem nodes | 3,939 |
| Max distinct papers on one theorem node | **426** |
| Relationship types present | `PROPOSES` only |
| Theorem nodes with an **empty** `statement` | **736** |
| Statements that appear truncated | 1,590 |

The two populations differ by 18 %, so §25's frame must state which it uses.
This frame is **one row per node**; weights are reported per record.

**`:Theorem` nodes carry no stable identifier.** Their only properties are
`name`, `statement` and (sometimes) `fx`/`fy` layout coordinates. There is a
`theorem_name_idx` RANGE index and a `pgis_theorem_ft` fulltext index on
`(name, statement)` — but no id. The frame therefore keys on `elementId()`,
which is stable only until a node is recreated. **Any longitudinal theorem audit
needs a real theorem id**; this is a prerequisite for §25 being repeatable, and
it is not currently satisfiable.

## T2. Theorem identity is keyed by name, conflating distinct results (CONFIRMED)

54,114 distinct names across 54,163 nodes — effectively one node per name. Nodes
are merged on `name`, and each node holds **exactly one** `statement`.

Consequently a generic title collapses every paper that used it into a single
node bearing one paper's statement:

| distinct papers | theorem name | the one stored statement |
|---:|---|---|
| **426** | `Theorem 1` | "MLA reduces KV cache memory usage from 516KB to 70KB." |
| 384 | `Convergence Theorem` | "The iterative refinement process converges when the expected error distance…" |
| 293 | `Proposition 1` | "For all \(S_i \in \mathcal{S}\), if \(S_i = S_1\) then there exists a decryption key…" |
| 287 | `Complexity Reduction Theorem` | "In-memory computing reduces MVM time complexity from O(N^2) to O(1)." |
| 224 | `Theorem 2` | "If a payload is injected into `svchost.exe`…" |
| **111** | `Efficiency Theorem` | **"Applying Agile transformation over 18 months results in a 3x increase in project efficiency."** |
| 77 | `Decoupling Theorem` | "For m_A >> M_Z, the properties of h approach those of the SM Higgs boson." |
| 70 | `Scalability Theorem` | "As dataset size \|D\| approaches infinity, generative fidelity approaches…" |

426 unrelated papers are each asserted to `PROPOSES` a DeepSeek MLA KV-cache
result. 111 papers are each asserted to propose a claim about Agile project
management.

Scale of the conflation:

| | names | paper attributions |
|---|---:|---:|
| Names on >1 paper | 4,072 | **15,856** |
| …generically numbered (`Theorem 1`, `Proposition 2`, …) | 44 | 1,258 |
| …substantively but genericly *titled* (`Convergence Theorem`, …) | 4,028 | 14,598 |

**15,856 of 66,009 paper→theorem attributions (24.0 %) point at a node whose
single statement belongs to some other paper.** Since each node stores one
statement, at most one attributed paper per node can be correctly described by
it, giving a **lower bound of 15,856 − 4,072 = 11,784 necessarily-incorrect
attributions (17.9 % of all paper→theorem edges)**.

That bound is derived by counting alone. It requires no source verification, no
LLM judgment, and no assumption about extraction quality — which is exactly what
§25 asks for and what a heuristic fabrication rate cannot provide.

Note the distinction the names invite and do not deserve: `Decoupling Theorem`
is a real result in Higgs physics, so 77 papers legitimately *discuss* it. But
the graph does not record 77 statements; it records one. Legitimate shared
reference and erroneous conflation are indistinguishable in the current schema.

## T3. Only 7.6 % of theorem nodes can be source-verified locally (CONFIRMED)

Source availability under §15's taxonomy, computed per theorem as the best state
across all papers attributed to it (PDF existence tested on disk):

| §15 state | theorem nodes | share |
|---|---:|---:|
| `ORIGINAL_PDF_AVAILABLE` | 1,113 | 2.1 % |
| `VERIFIED_OCR_AVAILABLE` | 3,026 | 5.6 % |
| `EXTRACTED_SUMMARY_ONLY` | 37,126 | 68.5 % |
| `SOURCE_LOCATOR_AVAILABLE` | 520 | 1.0 % |
| `SOURCE_UNAVAILABLE` | 12,378 | 22.9 % |

Strata used for sampling:

| stratum | population | share |
|---|---:|---:|
| `extracted_text_only` | 37,126 | 68.5 % |
| `source_permanently_unavailable` | 12,378 | 22.9 % |
| `verifiable_local_source` | 4,139 | 7.6 % |
| `recoverable_locator_only` | 520 | 1.0 % |

> **Only 4,139 of 54,163 theorem nodes (7.6 %) have a retrievable original
> document — a PDF on disk or a verified OCR cache.** For the other 92.4 % a
> verbatim source passage cannot be produced at all.

This is the honest reading of §15's observation that 8 inspected theorem records
returned `llm_extracted_fallback`. §15 rightly cautioned that this does not
prove 8 fabrications. It understates the matter in the other direction: the
fallback is not an exception, it is **the norm for over nine in ten theorem
records**. The correct response is to disclose source state on every retrieval,
not to treat the marker as an anomaly signal.

## T4. The §25 sample (DRAWN — assessments pending source review)

`data/theorem_sample.jsonl`, 100 records, seed **20261211** (matching the
earlier audit), drawn by `random.Random(20261211).sample` over each stratum
sorted by `elementId`. Re-running against an unchanged graph reproduces it
exactly.

| stratum | population | allocated | inclusion prob. | weight |
|---|---:|---:|---:|---:|
| `extracted_text_only` | 37,126 | 64 | 0.00172 | 580.1 |
| `source_permanently_unavailable` | 12,378 | 23 | 0.00186 | 538.2 |
| `verifiable_local_source` | 4,139 | 8 | 0.00193 | 517.4 |
| `recoverable_locator_only` | 520 | 5 | 0.00962 | 104.0 |

Allocation is proportional with a floor of 5 per stratum, hence
**disproportionate**: an unweighted mean over this sample is not a population
estimate, and every record carries its `sampling_weight` for projection.

23 of 100 are **`INACCESSIBLE_ORIGINAL_SOURCE` a priori** — their source is
permanently gone (`STORE-RECONCILIATION.md` R3), so no verdict on support is
reachable for them, now or later. The remaining 77 are
`PENDING_SOURCE_REVIEW`.

**No fabrication rate is computed, and none should be inferred from this
artifact.** §25 forbids deriving one from LLM heuristic classification, and the
only verdict reachable without reading sources is "inaccessible". What this
establishes is *which* records can be audited and with what weight — the
precondition the December 11 audit lacked.

## T5. Cases A–D (§10)

I hypothesized that name-conflation (T2) explained these and **it does not**.
Checked directly: each is a single node attributed to a single paper.

| case | theorem node | nodes | papers | status |
|---|---|---:|---:|---|
| C | `Energy Optimality Theorem` | 1 | 1 (`s41467-022-34442-y.pdf`) | genuine extraction fault |
| A | `Convergence of Surrogate Gradient Learning` | 1 | 1 (`cramer-et-al-2022-…pdf`) | genuine extraction fault |
| B | `Effectiveness of Biologically Plausible Rules` | 1 | 1 (`s41467-023-37562-1.pdf`) | genuine extraction fault |
| D | `Neuromorphic Efficiency Theorem` | 1 | 1 (`4a376e08e219bdac0ac44ae3dd92c236.pdf`) | genuine extraction fault |

So there are **two independent defect mechanisms**, and they must not be
conflated:

1. **Per-paper extraction faults** (cases A–D) — one model, one document,
   producing a proposition the document does not support. The December 11 audit
   established case C rigorously by downloading the actual PDF and finding zero
   occurrences of theorem/optimality/lemma/proposition after ligature
   normalization.
2. **Graph-level identity conflation** (T2) — correct per-paper extractions
   merged into one node by name, so ≥11,784 attributions are wrong regardless of
   extraction quality.

### Case D — the incoherent statement, verbatim

```
∀ computational task T, ∀ traditional system S and neuromorphic system N
implementing T, if N emulates biological neural structures with spiking
dynamics, then Ω(N) = O(1) while Ω(S) = Ω(n)
```

§10(D) asks for the original source and extraction history, and warns against
repairing an incoherent equation by inventing a plausible theorem. Established:
the node is attributed solely to `4a376e08e219bdac0ac44ae3dd92c236.pdf`, whose
*filename is itself a 32-hex digest* rather than a title — the signature of a
document ingested without recoverable bibliographic identity. The statement
mixes `Ω` (asymptotic lower bound) with `O(1)` on one side of an equality, which
is not a well-formed asymptotic claim under any reading. **No repair is
proposed**: there is no principled way to recover what, if anything, the source
said. The correct disposition is quarantine with the incoherence recorded, not
rewriting.

### Case C — the valid observation inside the invalid theorem

§22 is right that the Energy Optimality anomaly needs its own correction. The
underlying measurement in Kim et al. (Nat Commun 2022) — approximately 17.5 µJ
versus 2798.4 µJ, a ratio of about 0.63 % — is a real scoped empirical result
and must be **retained**, not deleted along with the theorem framing. Per §13
the source supports

$$\exists s,c:\ \frac{E_{\mathrm{event}}(s,c)}{E_{\mathrm{continuous}}(s,c)}\approx 0.0063$$

for one sweat-sensor platform and transmission scheme, and does **not** support

$$\forall s,c:\ E_{\mathrm{event}}(s,c) < E_{\mathrm{continuous}}(s,c).$$

The stored statement — "Spiking-based wireless transmission consumes less energy
than continuous transmission" — is the universal form, with no scope, no
platform, and no assumptions. It is the quantifier escalation of §13, stored as
a `:Theorem`.

## T6. Why the graph cannot currently hold the right answer (CONFIRMED)

The repair §11/§13 call for cannot be expressed in the deployed `:Theorem`
schema. The node has exactly three usable fields — `name`, `statement`, plus
layout coordinates. There is nowhere to record:

- evidence category (§11) — `EMPIRICAL_COMPARISON` vs `SOURCE_ATTESTED_THEOREM`;
- quantifier and scope (§13) — ∃ over one platform, not ∀ over all systems;
- assumptions, measurement semantics, uncertainty;
- verification state across §11's independent dimensions;
- revision history or supersession.

Meanwhile the SQLite layer **already holds** much of this:
`epistemic_classifications` carries 55,372 rows at
`extracted_proposition` / `author_labeled_proof_not_checked` — the same order as
the 54,163 theorem nodes. **The store already declines to call these proved.**

So the epistemic information largely exists; what is missing is that the
`:Theorem` label and its bare `statement` are what reach a research agent, with
the caveat left behind in a table the agent does not see. That is the gap §24
describes, and it is the highest-value remaining work:

1. Give `:Theorem` a stable id (prerequisite for everything else, including a
   repeatable §25).
2. Stop merging theorem nodes on `name`; key them on `(paper_hash, name)` or a
   content hash, which dissolves T2 at the root.
3. Project `epistemic_class`, `proof_status` and source-availability state onto
   the retrieval path so a bare `:Theorem` can never reach an agent unqualified.
4. Then, and only then, quarantine cases A–D with scope-corrected replacements
   for the salvageable empirical content in case C.

Items 1–2 are graph migrations and are sequenced in `MIGRATION-PLAN.md`; none of
the four is applied here, and no theorem node was altered during this
investigation.
