"""Regression suite for §19/§29 conflict-verification disclosure.

An empty counterevidence result must never read as "the proposition is
correct". The deployed system reports `verified_empirical_conflicts_indexed: 0`
with 40k+ unadjudicated candidates, and that zero is a fact about the
subsystem — there is no automated empirical adjudicator — not about the corpus.
These tests pin the disclosure that makes the difference legible.
"""

from __future__ import annotations

from pgis.retrieval import _conflict_verification_status


def _status(**over):
    cov = {
        "conflict_candidates": 40243,
        "verified_empirical_conflicts": 0,
        "verified_mathematical_properties": 4,
    }
    cov.update(over)
    return _conflict_verification_status(cov)


def test_empirical_adjudication_is_declared_unimplemented() -> None:
    """§19: the honest classification is 'unimplemented', not 'none found'."""
    s = _status()
    assert s["empirical_adjudication"] == "not_implemented"
    assert "no automated empirical conflict adjudicator" in s["empirical_adjudication_note"]
    # It must say what the only path to 'verified' actually is.
    assert "human_reviewed" in s["empirical_adjudication_note"]


def test_mathematical_verification_scope_is_bounded_and_named() -> None:
    """4 verified properties come from four hand-written checks, not a general verifier."""
    s = _status()
    assert s["mathematical_verification"] == "implemented_narrow_scope"
    note = s["mathematical_verification_note"]
    assert "four hand-written" in note
    assert "does not generalize" in note
    assert "bounded by those checks, not by the corpus" in note


def test_empty_result_is_explicitly_not_evidence_of_correctness() -> None:
    s = _status()
    interp = s["interpretation_of_empty_result"]
    assert "NOT evidence that the proposition is correct" in interp
    assert "NOT evidence that no contradicting paper exists" in interp


def test_candidate_is_distinguished_from_verified_conflict() -> None:
    """§34: CandidateConflict(a,b) does not imply VerifiedConflict(a,b)."""
    s = _status()
    assert "does not imply VerifiedConflict" in s["candidates_are_not_conflicts"]
    assert s["unverified_candidate_backlog"] == 40243


def test_counts_are_echoed_so_the_zero_is_attributable() -> None:
    s = _status(verified_empirical_conflicts=0, verified_mathematical_properties=7)
    assert "verified_empirical_conflicts_indexed=0" in s["empirical_adjudication_note"]
    assert "verified_mathematical_properties_indexed=7" in s["mathematical_verification_note"]


def test_disclosure_survives_missing_or_null_coverage_fields() -> None:
    """The consolidation layer may be unavailable; disclosure must still render."""
    for cov in ({}, {"conflict_candidates": None, "verified_empirical_conflicts": None}):
        s = _conflict_verification_status(cov)
        assert s["empirical_adjudication"] == "not_implemented"
        assert s["unverified_candidate_backlog"] == 0


def test_disclosure_is_present_on_find_counterevidence(tmp_path, monkeypatch) -> None:
    """The block must actually reach the tool response, not just exist."""
    import sqlite3

    from paper_consolidator.store import ConsolidationStore
    from pgis.config import PGISConfig
    from pgis.retrieval import RetrievalService

    cdb = tmp_path / "c.db"
    ConsolidationStore(cdb)
    pdb = tmp_path / "p.db"
    conn = sqlite3.connect(pdb)
    conn.executescript(
        """
        CREATE TABLE papers (
            paper_hash TEXT PRIMARY KEY, paper_name TEXT, pdf_path TEXT,
            page_count INTEGER, chunk_strategy TEXT, model_used TEXT, code_model TEXT,
            processed_at TEXT, sections_completed TEXT, summary_md TEXT,
            symbolic_logic_md TEXT, cpp_examples_md TEXT, extras_md TEXT,
            diagrams_raw_output TEXT, source_corpus TEXT, created_at TEXT, updated_at TEXT
        );
        CREATE TABLE ocr_cache (paper_hash TEXT, page_idx INTEGER, text TEXT, PRIMARY KEY (paper_hash, page_idx));
        CREATE TABLE processing_locks (pdf_path TEXT PRIMARY KEY, claimed_at REAL, claimed_by TEXT);
        """
    )
    conn.close()

    cfg = PGISConfig(
        db_path=pdb,
        consolidation_db_path=cdb,
        neo4j_uri="bolt://127.0.0.1:1",
        api_token="t",
        ensure_fulltext_indexes=False,
    )
    svc = RetrievalService(cfg)
    # Stand in for an unreachable graph: available() is consulted on some paths
    # and _run_read is called directly on others.
    monkeypatch.setattr(svc.graph, "available", lambda: False, raising=False)
    monkeypatch.setattr(
        svc.graph, "_run_read", lambda *a, **k: [], raising=False
    )
    res, _ = svc.find_counterevidence("anything at all", limit=3)
    assert "verification_subsystem_status" in res
    assert res["verification_subsystem_status"]["empirical_adjudication"] == "not_implemented"
