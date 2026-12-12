"""Regression suite for §11/§12/§24 epistemic annotation of extracted propositions.

The invariant: a `:Theorem` record must never reach an agent as a bare confident
statement. Every returned proposition declares what kind of evidence it is,
whether it has been checked, and whether its paper attribution is trustworthy —
including (especially) when the store has no classification for it, which is the
case for 28.5 % of theorem names.
"""

from __future__ import annotations

import pytest

from pgis.epistemic_guard import (
    CLASS_UNCLASSIFIED,
    EVIDENCE_ALGORITHMIC_DESCRIPTION,
    EVIDENCE_EMPIRICAL_OBSERVATION,
    EVIDENCE_EXTRACTOR_INFERENCE,
    EVIDENCE_UNVERIFIED_FORMALIZATION,
    NO_STABLE_ID_LIMITATION,
    PROOF_STATUS_NOT_CHECKED,
    UNCLASSIFIED_WARNING,
    annotate_theorem,
    annotate_theorems,
    epistemic_note,
)

# The real Energy Optimality record: a universal claim with no scope, extracted
# from a sweat-sensor paper whose full text contains no theorem at all.
ENERGY_OPTIMALITY = {
    "name": "Energy Optimality Theorem",
    "statement": "Spiking-based wireless transmission consumes less energy than continuous transmission.",
    "paper_name": "s41467-022-34442-y.pdf",
}


def test_unclassified_theorem_is_never_silent() -> None:
    """The defect: no classification row meant no class, no status, no warning."""
    t = annotate_theorem(dict(ENERGY_OPTIMALITY), None, paper_count=1)
    assert t["epistemic_class"] == CLASS_UNCLASSIFIED
    assert t["proof_status"] == PROOF_STATUS_NOT_CHECKED
    assert t["evidence_category"] == EVIDENCE_EXTRACTOR_INFERENCE
    assert t["epistemically_classified"] is False
    assert t["mathematically_verified"] is False
    assert UNCLASSIFIED_WARNING in t["epistemic_warnings"]


def test_mathematical_wording_does_not_imply_verification() -> None:
    """§12: a record is not verified because it is phrased as a theorem."""
    for proof in (
        "author_labeled_proof_not_checked",
        "author_claimed_not_checked",
        "unverified",
        "unproven",
        PROOF_STATUS_NOT_CHECKED,
    ):
        t = annotate_theorem(
            dict(ENERGY_OPTIMALITY),
            {"epistemic_class": "extracted_proposition", "proof_status": proof},
        )
        assert t["mathematically_verified"] is False, proof


@pytest.mark.parametrize(
    ("store_class", "expected_category"),
    [
        ("extracted_proposition", EVIDENCE_UNVERIFIED_FORMALIZATION),
        ("experimental_result", EVIDENCE_EMPIRICAL_OBSERVATION),
        ("negative_result", EVIDENCE_EMPIRICAL_OBSERVATION),
        ("algorithm", EVIDENCE_ALGORITHMIC_DESCRIPTION),
        (CLASS_UNCLASSIFIED, EVIDENCE_EXTRACTOR_INFERENCE),
    ],
)
def test_store_classes_map_onto_evidence_categories(store_class, expected_category) -> None:
    t = annotate_theorem(
        {"name": "X", "statement": "y"},
        {"epistemic_class": store_class, "proof_status": "unverified"},
    )
    assert t["evidence_category"] == expected_category


def test_multi_paper_attribution_is_flagged_as_unreliable() -> None:
    """`Theorem 1` is one node, one statement, 426 attributed papers."""
    t = annotate_theorem(
        {
            "name": "Theorem 1",
            "statement": "MLA reduces KV cache memory usage from 516KB to 70KB.",
            "paper_name": "slides-105-mpls-sessa-ietf105-lsp-ping-iana-draft-01.pdf",
        },
        None,
        paper_count=426,
    )
    assert t["attributed_paper_count"] == 426
    conflation = [w for w in t["epistemic_warnings"] if "attributed to 426" in w]
    assert conflation, "a 426-way attribution must be flagged"
    assert "at most 1" in conflation[0]
    assert any("keyed by name" in limit for limit in t["epistemic_limitations"])


def test_single_paper_attribution_is_not_flagged_as_conflated() -> None:
    t = annotate_theorem(dict(ENERGY_OPTIMALITY), None, paper_count=1)
    assert t["attributed_paper_count"] == 1
    assert not [w for w in t["epistemic_warnings"] if "attributed to" in w]


def test_missing_stable_id_is_always_disclosed() -> None:
    """Theorem nodes have no id, so a record cannot be re-retrieved or tracked."""
    t = annotate_theorem(dict(ENERGY_OPTIMALITY), None)
    assert NO_STABLE_ID_LIMITATION in t["epistemic_limitations"]


def test_annotation_is_idempotent() -> None:
    """Repeated annotation must not accumulate duplicate warnings."""
    t = annotate_theorem(dict(ENERGY_OPTIMALITY), None, paper_count=426)
    first = (len(t["epistemic_warnings"]), len(t["epistemic_limitations"]))
    annotate_theorem(t, None, paper_count=426)
    assert (len(t["epistemic_warnings"]), len(t["epistemic_limitations"])) != (0, 0)
    assert len(t["epistemic_limitations"]) == first[1], "limitations must not duplicate"


def test_batch_annotation_covers_every_record() -> None:
    """A classified and an unclassified record in one batch: both annotated."""
    batch = [
        {"name": "Classified Thm", "statement": "a", "paper_count": 1},
        {"name": "Unclassified Thm", "statement": "b", "attributed_paper_count": 3},
    ]
    annotate_theorems(
        batch,
        {
            "Classified Thm": {
                "epistemic_class": "experimental_result",
                "proof_status": "empirical_only",
            }
        },
    )
    assert batch[0]["epistemically_classified"] is True
    assert batch[0]["evidence_category"] == EVIDENCE_EMPIRICAL_OBSERVATION
    assert batch[1]["epistemically_classified"] is False
    assert batch[1]["evidence_category"] == EVIDENCE_EXTRACTOR_INFERENCE
    assert batch[1]["attributed_paper_count"] == 3
    # Every record carries a category and a verdict on checking.
    for t in batch:
        assert t["epistemic_class"]
        assert t["proof_status"]
        assert "evidence_category" in t


def test_batch_reads_paper_count_from_either_field_name() -> None:
    batch = [
        {"name": "A", "paper_count": 7},
        {"name": "B", "attributed_paper_count": 9},
        {"name": "C"},
    ]
    annotate_theorems(batch, {}, paper_counts={"C": 11})
    assert [t.get("attributed_paper_count") for t in batch] == [7, 9, 11]


def test_epistemic_note_quantifies_unclassified_records() -> None:
    note = epistemic_note(10, 4)
    assert "not verified mathematical results" in note
    assert "4 of 10" in note
    # With nothing unclassified the count is omitted but the framing remains.
    assert "4 of 10" not in epistemic_note(10, 0)
    assert "not verified mathematical results" in epistemic_note(10, 0)


def test_existing_singular_warning_field_is_preserved() -> None:
    """Older clients read `epistemic_warning`; it must still be populated."""
    t = annotate_theorem(dict(ENERGY_OPTIMALITY), None)
    assert t["epistemic_warning"] == t["epistemic_warnings"][0]
