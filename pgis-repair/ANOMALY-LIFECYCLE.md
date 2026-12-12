# Anomaly Lifecycle — §22, §40

## A1. The system was auto-closing genuine defect reports as `corrected` (CONFIRMED → REPAIRED → TESTED)

**Severity: critical.** This is the most consequential epistemic defect found in
the whole investigation, because it does not merely fail to fix problems — it
**destroys the evidence that they exist.**

### What was observed

When the consolidator was restarted at 20:28 on 2026-12-11, its auditor swept
the anomaly queue and within three minutes marked **all seven** anomaly reports
`disposition='corrected'` (`updated_at` 2026-12-12T02:28:37/38Z). Among them:

| report | subject | note recorded as the "correction" |
|---|---|---|
| `anom_c4a892618ec43b` | Fabricated *Energy Optimality Theorem* on a sweat-sensor paper | "Repaired contaminated canonical cluster cc_a3b84429c801d2a6 (**Wireless Power Transfer**); created 0 separated concept(s). Repaired … cc_a42c3f9cbbe0f28d (**Spiking Activity**); created 0 …" |
| `anom_4a585fa06479a0` | Unsupported surrogate-gradient convergence theorem (Cramer et al., PNAS 2022) | "Repaired … (Convergence Theorem); created 0 … (SGD Convergence Theorem); created 0 …" |
| `anom_4af23d6a88f9dc` | Oja zero-loss assertion (Nat Commun 14:1805) | "Repaired … (Oja's Rule); created 0 … (Distractor Rules); created 0 …" |
| `anom_2c866337ca1bc9` | Incoherent `Ω(N) = O(1)` Neuromorphic Efficiency Theorem | "Repaired … (Neuromorphic Advantage); created 0 … (Neuromorphic Efficiency Roadmap); created 0 …" |
| `anom_a802f427f8a551` | Duplicate SNN canonical pair | "Repaired … cc_3b75cb9520e3d5e8; created 0 … cc_9332fa54fd678325; created 0 …" |
| `anom_6273533a247f7e` | Database paper mis-attached to the SNN cluster | "Repaired … cc_9332fa54fd678325; created 0 …" |
| `anom_f57b4415c9f736` | The `get_provenance` exact-ID defect | "Repaired contaminated canonical cluster cc_997c70d74c2aa23d; created 0 …" |

Every note ends **"created 0 separated concept(s)"**. Nothing was created,
split, or merged.

### Verified: the defects were all still present

Checked directly against Neo4j *after* the reports were marked corrected:

```
Paper a339ec501bbff932 -[PROPOSES]-> Theorem "Energy Optimality Theorem"
  statement: "Spiking-based wireless transmission consumes less energy than
              continuous transmission."
  properties: ['name', 'statement']

Paper ba282fbdb59cc7c2 -[PROPOSES]-> Theorem "Convergence of Surrogate Gradient Learning"
  statement: "For any analog neuromorphic system with LIF neurons and surrogate
              gradients, there exists a learning rate η > 0 such that the
              parameter updates converge to a local minimum."

Paper 22330ee51ac81fed -[PROPOSES]-> Theorem "Effectiveness of Biologically Plausible Rules"
  statement: "Plasticity rules combining Hebbian and Oja-like terms achieve zero
              loss asymptotically"
```

All three present, unchanged, carrying **only** `name` and `statement` (plus
`fx`/`fy` layout coordinates) — no epistemic class, no verification state, no
quantifier scope, no provenance. The two SNN canonical records were likewise
still separate and still `provisional`, which I confirmed independently.

And `anom_f57b4415c9f736` is decisive: it reported the `get_provenance` exact-ID
degradation on 2026-12-08, was closed as `corrected`, and I **reproduced that
exact defect in full on 2026-12-11** (`MCP-CONTRACT.md` D1).

> A report marked `corrected` was proof of nothing. §40 warns "do not claim that
> an anomaly report constitutes a completed knowledge correction" — the system
> was making precisely that claim, automatically, about every report it received.

### Root cause: four compounding bugs in `_investigate_anomaly`

**Bug 1 — identifiers and prose handed to a lexical search.**
`paper_consolidator/auditor.py` resolved `entity_ids` by prefix; anything not
starting `cc_`/`mech_` fell to `search_canonical_concepts(eid)`. A paper hash
matches nothing, so it then searched `query_text`. For the Energy Optimality
report that text —
`"Energy Optimality Theorem spiking wireless s41467-022-34442-y"` — matched
**Wireless Power Transfer** and **Spiking Activity**, which became the repair
targets. The same class of defect as D1, with a worse consequence: here it
manufactures a false correction.

**Bug 2 — a no-op repair counted as a repair.**
`CanonicalRepairEngine.split_and_repair_cluster` returns `{"repaired": True, …}`
on its **normal success path regardless of whether anything changed**; a clean
cluster takes that same path. The auditor read `res.get("repaired")` and set
`repaired_any = True`.

**Bug 3 — `corrected` was inferred from "some action ran".**
`if repaired_any: disp = "corrected"`. Nothing checked that the action addressed
the *reported* defect. A report about a fabricated `:Theorem` node was closed by
touching `CanonicalConcept` clusters — a different entity type entirely. Without
bug 2, `provenance_mismatch` would have fallen to `confirmed`; bug 2 escalated
it.

**Bug 4 — the note read a key that does not exist.**
The auditor interpolated `len(res.get("new_canonicals", []))`, but the engine
returns `split_canonicals_created`. `.get` on the missing key yields `[]`, so
**every note has always said "created 0"** — including for repairs that really
did split clusters. `revision_history` holds 446 rows with `split_and_repair`
actions, so genuine splits have occurred and were all mis-reported as zero. This
bug also masked bugs 2–3: the "created 0" text looks like an honest no-op report
when it is in fact unconditional.

### Repair

`paper_consolidator/repair.py` — `split_and_repair_cluster` now also returns
**`changed`**, true only if concepts were created, assignments superseded,
constraints added, or dependents invalidated. `repaired` keeps its old meaning
("the routine completed") for compatibility, with a comment stating that callers
reporting a correction must read `changed`.

`paper_consolidator/auditor.py` — `_investigate_anomaly` rewritten so that:

- `cc_`/`mech_` ids are **verified to exist** before use; a `cc_` id absent from
  the store is recorded as unresolved, never lexically substituted.
- Bare 16-hex paper hashes are recognized as **Papers**, which this auditor
  cannot repair. It says so and leaves the report open instead of acting on
  something else.
- Concepts found by searching report prose are held in `inspected_only_cids` and
  **never repaired**; if named at all they are labelled "not acted on".
- `material_changes` replaces `repaired_any`, appended only on changes that
  actually happened (`canonical_cluster_split`, `hub_flagged_under_review`,
  `mechanism_rejected`, `mechanism_revalidated`).
- `corrected` requires a non-empty `material_changes`. Otherwise a recognized
  defect class yields **`confirmed`** with the explicit note "No change was
  made, so the reported defect is treated as still open rather than corrected."
- The key-name bug is fixed, and notes now report real counts for splits,
  superseded assignments, negative constraints and invalidated dependents.
- `defect_classes` gained `fabricat` and `merge`, so fabrication and
  false-merge reports can no longer fall through to `rejected`.

The lexical-hub check, which had become unreachable once ids were pre-verified
(`split_and_repair_cluster` returns `repaired: False` only for a missing
concept), was moved onto the "no material change" path so hub flagging still
runs.

### Tests

`tests/test_anomaly_lifecycle.py`, 8 cases
built from the real reports:

- the Energy Optimality report (a paper hash) must be `confirmed`, never
  `corrected`, must name the unresolved hash, and must not claim a cluster
  repair;
- prose-matched concepts must carry "not acted on" if mentioned;
- a repair that changed nothing must not be `corrected`;
- an absent `cc_` id must not resolve to a neighbour;
- `split_and_repair_cluster` must expose `changed`, false for a clean cluster;
- `split_canonicals_created` must remain the key callers read, with a message
  telling the next maintainer to update the auditor if `new_canonicals` returns;
- the disposition vocabulary is enforced;
- every disposition in the **live production store** is a value the code can
  interpret.

Full suite: **163 passed, 6 xfailed** (baseline 109/6).

## A2. The seven false corrections were reopened (APPLIED)

`reopen_false_corrections.py` — idempotent, dry-run by default, preserves the
prior disposition and notes verbatim in `revision_history` before changing
anything.

- **6 reports** reset to `pending_investigation` with a note explaining that the
  prior `corrected` was a no-op closure and that the defect was verified present
  on 2026-12-11.
- **1 report** (`anom_f57b4415c9f736`) kept at `corrected`, but its notes
  **replaced** — they described a no-op cluster repair, and now name the actual
  code fix, the live `/mcp` verification and the regression test file. It also
  records that the original closure was premature.

The consolidator was then restarted so the queue would be re-investigated under
the repaired logic rather than the old code still resident in memory.

**Rollback:** every change has a `revision_history` row with
`action='reopen_false_correction'` or `'restate_verified_correction'` carrying
the full `prior_snapshot`; restoring is a matter of replaying those snapshots.
No anomaly report was deleted and no explanation text was altered.

## A3. What this leaves open

The six reopened reports are now **`confirmed`** — real, unresolved defects.
That is the honest state, and it is a better state than `corrected`, but it is
not a fix. Specifically still outstanding:

- The three unsupported theorem nodes are still in the graph (§10 cases A, B, D
  plus the Energy Optimality case C). No subsystem can currently quarantine a
  `:Theorem` node — see `KNOWN-LIMITATIONS.md`.
- The duplicate SNN canonical pair is still two provisional records.
- The database paper is still attached to the SNN cluster.

§24 asks for corrections to be observable to future agents. The groundwork is
now in place — `revision_history`, `dependency_links`, honest dispositions — but
retrieval does not yet surface "this claim was reported unsupported" to an agent
that retrieves one of these theorems. That is the remaining gap between an
honest anomaly ledger and a self-correcting knowledge base.
