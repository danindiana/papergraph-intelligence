# Canonical Identity — §17, §18

## C1. The "duplicate normalized key" metric measures a feature, not a defect (CONFIRMED)

**The headline number has been misread.** §17 cites 718 duplicate-key groups
over 1,436 records and treats the growth as corruption. Re-measured
(`data/canonical_duplicate_pattern.json`):

| | groups | records |
|---|---:|---:|
| Dec 11 audit | 718 | 1,436 |
| Re-measure | **1,042** | **2,084** |

Every group is **exactly size 2** — there is not one group of 3 or more in
1,042 groups. That uniformity is the giveaway: a corruption process would not
produce a strict pairing.

### The generating mechanism

`paper_consolidator/resolver.py:1332`:

```python
# Same normalized string, incompatible domain! Create distinct sense + canonical concept!
disc_tag = inferred_discs[0] if inferred_discs else "general"
new_cid = stable_id("cc", f"{norm_key}::{disc_tag}")
self.store.upsert_canonical_concept({
    "canonical_id": new_cid,                                   # sense-qualified
    "preferred_name": f"{base_name} ({disc_tag.replace('_',' ')})",  # sense-qualified
    "normalized_key": norm_key,                                # NOT sense-qualified
    "ambiguity_score": 0.6,
    ...
})
```

This is the **acronym/sense disambiguation feature working as designed**. When a
term appears with an incompatible domain, the resolver deliberately mints a
second canonical record. The `canonical_id` is correctly derived from
`norm_key::disc_tag`; only `normalized_key` is left unqualified, so the two
records — which are *supposed* to be distinct — share a key.

Measured signature across all 1,042 groups:

| signature | groups | share |
|---|---:|---:|
| plain record + later domain-suffixed record | **911** | 87.4 % |
| other | 131 | 12.6 % |

In **all 911** the ambiguity-score pair is exactly `(0.0, 0.6)` — the literal
constant from the code above. The 131 "other" groups are the same mechanism
where the plain record already carried a parenthetical acronym
(`Agent (A)` → `Agent (A) (mathematics and probability)`). Effectively **100 %
of duplicate-key groups are this one code path.**

Domain tags used (a fixed 7-value vocabulary from `resolver.py`):

| suffix | groups |
|---|---:|
| `systems and storage` | 254 |
| `machine learning` | 254 |
| `mathematics and probability` | 199 |
| `cognitive neuroscience` | 108 |
| `security and cryptography` | 48 |
| `statistical physics` | 39 |
| `finance and economics` | 9 |

§17 is explicit: *"Do not assume every duplicate normalized key should be
merged"* and *"Preserve the existing acronym-disambiguation and multi-sense
capabilities."* Both apply directly. **Merging these 1,042 pairs would destroy
the disambiguation layer.** The growth from 718 → 1,042 is the resolver
separating more senses as the corpus grows, not corruption accumulating.

## C2. The real defect: the splits are over-triggered (CONFIRMED)

Reading the definitions tells a different story from the counts. Three examples,
verbatim from the store:

**`accelerator`**
| record | disciplines | papers | definition |
|---|---|---:|---|
| `cc_0bd36bfd4d80867c` Accelerator | `["cognitive_neuroscience","systems_and_storage"]` | 3 | "Hardware optimized for DNN computation." |
| `cc_0fad212dd346ba89` Accelerator (systems and storage) | `["systems_and_storage","statistical_physics"]` | 1 | "Specialized hardware component, such as GPU or DSP." |

**`abductive reasoning`**
| record | disciplines | papers | definition |
|---|---|---:|---|
| `cc_3577dd16847a4384` Abductive Reasoning | `["systems_and_storage","mathematics_and_probability"]` | 5 | "The process of inferring the most plausible causes … from observed results." |
| `cc_271365c35896a1b2` Abductive Reasoning (machine learning) | `["machine_learning"]` | 1 | "Deriving the most likely explanation from an incomplete set of observations." |

**`3d representation`**
| record | disciplines | papers | definition |
|---|---|---:|---|
| `cc_bed883fc6e572f77` 3D Representation | `["machine_learning"]` | 3 | "A learned 4D constant tensor 𝒯 representing objects in a canonical pose." |
| `cc_337edbd045e8c557` 3D Representation (statistical physics) | `["statistical_physics"]` | 1 | "A composite embedding **h** comprising appearance, pose, and spatial-temporal keypoints." |

In the first two the definitions are **synonymous** — these are one concept
split in two. And the discipline labels driving the split are implausible: a
hardware accelerator tagged `cognitive_neuroscience`, a logic concept tagged
`systems_and_storage`, a computer-vision tensor tagged `statistical_physics`.

Two compounding causes:

1. **Discipline inference is unreliable** at the granularity it is being trusted
   for. It is derived from keyword sets in `resolver.py` over a definition of a
   few dozen words.
2. **The split uses `inferred_discs[0]`** — the single first element of a
   multi-label inference — as the sense discriminator, while the sibling record
   often carries *overlapping* labels. In the `accelerator` case both records
   list `systems_and_storage`, so they are not even domain-disjoint; the split
   fires anyway.

The consequence is the §18 fragmentation the SNN anomaly describes: supporting
papers are divided across records, so neither shows the concept's real support,
and 911 of these splits put exactly **1** paper on the new record.

### This is a different defect from the SNN pair

`anom_a802f427f8a551` concerns `cc_3b75cb9520e3d5e8` "Spiking Neural Network"
and `cc_9332fa54fd678325` "Spike Neural Network". Their normalized keys are
`spiking neural network` and `spike neural network` — **different keys**. That
is a *morphological-variant* failure, not the domain-split path, and it would
not appear in the 1,042 duplicate-key groups at all. Confirmed by direct lookup:
both are still `provisional`, with `verified_conditional` and
`candidate_available` respectively.

So there are **three distinct canonical-identity defects**, which prior reporting
collapsed into one "duplication" number:

| # | defect | population | mechanism |
|---|---|---:|---|
| 1 | Domain over-splitting | ~911–1,042 pairs | `resolver.py:1332` on unreliable `inferred_discs[0]` |
| 2 | Morphological variants not unified | ≥1 known (SNN) | normalization does not stem `spiking`→`spike` |
| 3 | Duplicate `:Paper` nodes inflating support | 945 groups | no Neo4j uniqueness constraint (`STORE-RECONCILIATION.md` R2) |

## C3. The identity model §17 asks for

§17 distinguishes LexicalEqual, MorphologicalEquivalent, SemanticEquivalent and
MathematicallyEquivalent(·|A). Mapped onto what the store can currently express:

| relation | representable today? |
|---|---|
| `LexicalEqual(a,b)` | yes — `preferred_name` equality |
| `MorphologicalEquivalent(a,b)` | **partly** — `normalized_key` collapses case/hyphens/underscores (`normalization.py:505`) but does not stem, which is why defect 2 survives |
| `SemanticEquivalent(a,b)` | **no** — no column asserts that two canonical records denote the same concept; `identity_constraints` (4,088 rows) expresses only the *negative* (`INCOMPATIBLE_SENSE`) |
| `MathematicallyEquivalent(a,b\|A)` | yes, for mechanisms — `MATHEMATICALLY_EQUIVALENT_TO` with `conditions_json` (2 rows) |

**The schema can say "these are not the same" but has no way to say "these are
the same, pending review."** That asymmetry is why defect 1 accumulates: the
resolver can split but nothing can propose a reversal.

§17's concrete instruction — *"If uniqueness constraints are appropriate, apply
them to semantically valid identity keys, not normalized strings alone"* — is
the right fix and is **not applied here**. It requires a new
`sense_identity_key` column (`normalized_key` + sense discriminator), a
backfill, and a unique index; a schema migration sequenced in
`MIGRATION-PLAN.md`. Adding a unique index on `normalized_key` as it stands
would **fail on 1,042 rows and destroy the disambiguation layer** — the single
most important thing not to do here.

## C4. Hub pollution (§18) — measured, not repaired

`anom_a802f427f8a551` reports raw hub nodes with 6,059 and 2,034 attached
papers bridging into `cc_9332fa54fd678325`. The mechanism for inflated degree is
now partly explained by `STORE-RECONCILIATION.md` R2: 945 duplicate `:Paper`
node groups mean the same document can contribute several edges to one concept,
so raw degree over-counts distinct supporting documents.

`is_lexical_noise(name, degree=...)` already exists in the auditor and flags
high-degree lexical hubs as `under_review`, and that path was made reachable
again as part of the anomaly-lifecycle fix (`ANOMALY-LIFECYCLE.md` A1) — it had
become dead code once candidate ids were pre-verified. No IDF-style scoring or
hub suppression was added; `find_*` already applies `max_hub_degree` (default
500) and a specificity threshold. Recorded as remaining work in
`KNOWN-LIMITATIONS.md`.

## C5. What was changed here

**Nothing in the canonical layer.** No record merged, split, superseded or
deleted. §4 forbids destructive canonical merges, and C1 shows that the obvious
"fix" would delete a working feature.

What this phase delivers is the diagnosis that makes a safe repair possible: the
generating code path, its exact signature, the measured over-trigger evidence,
the separation of three conflated defects, and the reason a `normalized_key`
uniqueness constraint must not be applied.
