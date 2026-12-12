"""Default-deny epistemic annotation for extracted propositions (§11, §12, §24).

A `:Theorem` node in this graph carries exactly `name` and `statement` (plus
layout coordinates). Nothing in the node records whether the source proved it,
asserted it, measured it, or whether an extraction model inferred it. Agents
read `statement` and `:Theorem` and reasonably take both at face value.

The epistemic information mostly exists, in SQLite `epistemic_classifications`
(58,046 Theorem rows over 48,342 distinct names). But 15,428 of 54,113 distinct
theorem names — **28.5 %** — have no row there, and the enrichment was
conditional: no row meant no `epistemic_class`, no `proof_status`, no warning.
Silence then reads as endorsement.

This module makes annotation unconditional. An unclassified extraction is
labelled as such and carries a warning, so a bare confident statement can never
reach an agent unqualified. It also surfaces the two graph-level hazards the
node itself hides: multi-paper name conflation, and the absence of a stable
identifier.

Pure functions over dicts; no I/O, so the behaviour is deterministically
testable.
"""

from __future__ import annotations

from typing import Any

#: §11 evidence categories, as far as the deployed data can distinguish them.
#: These name what the record *is*, separately from whether it is verified.
EVIDENCE_UNVERIFIED_FORMALIZATION = "UNVERIFIED_FORMALIZATION"
EVIDENCE_EXTRACTOR_INFERENCE = "EXTRACTOR_INFERENCE"
EVIDENCE_EMPIRICAL_OBSERVATION = "EMPIRICAL_OBSERVATION"
EVIDENCE_ALGORITHMIC_DESCRIPTION = "ALGORITHMIC_DESCRIPTION"
EVIDENCE_AUTHOR_HYPOTHESIS = "AUTHOR_HYPOTHESIS"
EVIDENCE_MODEL_ASSUMPTION = "MODEL_ASSUMPTION"
EVIDENCE_UNKNOWN = "UNKNOWN"

#: The class assigned when the store has no opinion. Deliberately not "UNKNOWN":
#: the record *is* known to be a model extraction, and that is a stronger and
#: more useful statement than an absence of information.
CLASS_UNCLASSIFIED = "unclassified_extraction"
PROOF_STATUS_NOT_CHECKED = "not_checked"

#: Maps the store's `epistemic_class` vocabulary onto §11 evidence categories.
_CLASS_TO_EVIDENCE: dict[str, str] = {
    "extracted_proposition": EVIDENCE_UNVERIFIED_FORMALIZATION,
    "experimental_result": EVIDENCE_EMPIRICAL_OBSERVATION,
    "algorithm": EVIDENCE_ALGORITHMIC_DESCRIPTION,
    "mathematical_assumption": EVIDENCE_MODEL_ASSUMPTION,
    "mathematical_conjecture": EVIDENCE_AUTHOR_HYPOTHESIS,
    "speculative_assertion": EVIDENCE_AUTHOR_HYPOTHESIS,
    "negative_result": EVIDENCE_EMPIRICAL_OBSERVATION,
    "literature_citation": EVIDENCE_UNKNOWN,
    "engineering_design": EVIDENCE_ALGORITHMIC_DESCRIPTION,
    CLASS_UNCLASSIFIED: EVIDENCE_EXTRACTOR_INFERENCE,
}

UNCLASSIFIED_WARNING = (
    "No epistemic classification exists for this record. It is an LLM extraction from the "
    "source document and has NOT been checked for proof, source attestation, or correct "
    "scope. The ':Theorem' label reflects the extractor's wording, not a verified theorem."
)

NO_STABLE_ID_LIMITATION = (
    "Theorem nodes carry no stable identifier (only name and statement), so this record "
    "cannot be cited or re-retrieved by id, and cannot be tracked across revisions."
)

NAME_KEYED_LIMITATION = (
    "Theorem nodes are keyed by name and store a single statement. When one name is "
    "attributed to several papers, at most one of them can be correctly described by that "
    "statement; the attribution shown may belong to a different paper."
)


def conflation_warning(paper_count: int) -> str:
    return (
        f"This theorem node is attributed to {paper_count} distinct papers but stores one "
        f"statement, so at most 1 of the {paper_count} attributions can be correct. "
        "Treat the paper attribution as unreliable and confirm with get_source_passage."
    )


def annotate_theorem(
    theorem: dict[str, Any],
    epistemic_info: dict[str, Any] | None = None,
    *,
    paper_count: int | None = None,
) -> dict[str, Any]:
    """Attach an explicit epistemic status to one extracted proposition.

    Mutates and returns `theorem`. Called for every theorem on every retrieval
    path, including when `epistemic_info` is None — that case is the whole
    point, since it was previously silent.
    """
    info = epistemic_info or {}
    cls = str(info.get("epistemic_class") or "").strip() or CLASS_UNCLASSIFIED
    proof = str(info.get("proof_status") or "").strip() or PROOF_STATUS_NOT_CHECKED

    theorem["epistemic_class"] = cls
    theorem["proof_status"] = proof
    theorem["evidence_category"] = _CLASS_TO_EVIDENCE.get(cls, EVIDENCE_UNKNOWN)
    theorem["epistemically_classified"] = bool(info)

    warnings: list[str] = list(theorem.get("epistemic_warnings") or [])
    if not info:
        warnings.append(UNCLASSIFIED_WARNING)
    elif info.get("warning"):
        warnings.append(str(info["warning"]))

    # §12: a mathematical-sounding label is not verification. Say so whenever
    # the record has not actually been checked.
    if proof in (
        PROOF_STATUS_NOT_CHECKED,
        "author_labeled_proof_not_checked",
        "author_claimed_not_checked",
        "unverified",
        "unproven",
    ):
        theorem["mathematically_verified"] = False

    if paper_count is not None:
        theorem["attributed_paper_count"] = int(paper_count)
        if paper_count > 1:
            warnings.append(conflation_warning(int(paper_count)))

    limitations = list(theorem.get("epistemic_limitations") or [])
    if NO_STABLE_ID_LIMITATION not in limitations:
        limitations.append(NO_STABLE_ID_LIMITATION)
    if paper_count is not None and paper_count > 1 and NAME_KEYED_LIMITATION not in limitations:
        limitations.append(NAME_KEYED_LIMITATION)

    theorem["epistemic_warnings"] = warnings
    theorem["epistemic_limitations"] = limitations
    # Preserved for existing clients that read the old singular field.
    if warnings:
        theorem["epistemic_warning"] = warnings[0]
    return theorem


def annotate_theorems(
    theorems: list[dict[str, Any]],
    epistemic_map: dict[str, dict[str, Any]] | None = None,
    *,
    paper_counts: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Annotate a batch, keyed on theorem name (the only key the graph has)."""
    emap = epistemic_map or {}
    counts = paper_counts or {}
    for t in theorems:
        name = str(t.get("name") or "")
        pc = t.get("attributed_paper_count")
        if pc is None:
            pc = t.get("paper_count")
        if pc is None:
            pc = counts.get(name)
        annotate_theorem(
            t,
            emap.get(name),
            paper_count=int(pc) if pc is not None else None,
        )
    return theorems


def epistemic_note(n_theorems: int, n_unclassified: int) -> str:
    """A framing line stating what the returned propositions are and are not."""
    base = (
        "Theorem/proposition records below are LLM extractions from source documents, not "
        "verified mathematical results. `evidence_category` states what each record is; "
        "`proof_status` and `mathematically_verified` state whether it has been checked. "
        "Verify anything load-bearing with get_source_passage."
    )
    if n_theorems and n_unclassified:
        base += (
            f" {n_unclassified} of {n_theorems} returned record(s) have no epistemic "
            "classification at all and are flagged accordingly."
        )
    return base
