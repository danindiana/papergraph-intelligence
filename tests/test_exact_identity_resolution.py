"""Regression suite for §7/§8 exact-identifier resolution and the response envelope.

These tests are deterministic: identifier classification is pure, and the
resolution tests drive `RetrievalService.get_provenance` against a purpose-built
temporary consolidation store rather than the live graph, so they neither
require Neo4j nor depend on an external model producing identical prose.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pgis.identity import (
    NAMESPACES,
    NO_RESULT_STATUSES,
    RESOLUTION_DISCOVERY,
    RESOLUTION_EXACT_ID,
    STATUS_INVALID_ARGUMENT,
    STATUS_NOT_FOUND,
    STATUS_OK,
    ResolutionEnvelope,
    apply_envelope,
    classify_identifier,
)

# ── Identifier classification ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "namespace"),
    [
        ("cc_3b75cb9520e3d5e8", "canonical_concept"),
        ("sense_0019e6e03e7eb5f6", "concept_sense"),
        ("clm_000125bf3c4feace", "scientific_claim"),
        ("srel_0000509461b5c84d", "scientific_relationship"),
        ("expr_0000e74960e03a17", "math_expression"),
        ("anom_2c866337ca1bc9", "anomaly_report"),
        ("rev_006762842b16888e", "revision"),
        ("mech_mined_41cd957247d1dcec", "formal_mechanism"),
        ("mech_bnn_quantization_ste", "formal_mechanism"),
        ("prim_approximation", "scientific_primitive"),
        ("000064513526be00", "paper_hash"),
        ("subj:latent optimization", "synthetic_subject_target"),
    ],
)
def test_live_identifier_namespaces_are_recognized(raw: str, namespace: str) -> None:
    """Every identifier shape sampled from the deployed stores must classify."""
    idc = classify_identifier(raw)
    assert idc.identifier_shaped is True
    assert idc.namespace_name == namespace
    assert idc.malformed_reason == ""


@pytest.mark.parametrize(
    "raw",
    [
        "spiking neural networks for energy efficiency",
        "surrogate gradient convergence",
        "energy optimality",
        "does event-driven sensing reduce transmission energy?",
    ],
)
def test_natural_language_is_not_identifier_shaped(raw: str) -> None:
    idc = classify_identifier(raw)
    assert idc.identifier_shaped is False
    assert idc.namespace is None


@pytest.mark.parametrize(
    "raw",
    [
        "cc_nothex",            # reserved prefix, invalid body
        "cc_",                  # reserved prefix, empty body
        "clm_ZZZZ",             # reserved prefix, non-hex body
        "!!!not-an-id!!!",      # punctuation-laden single token
        "deadbeef",             # bare hex of the wrong length for a paper hash
        "000064513526be00aa",   # 18 hex chars; paper hashes are exactly 16
    ],
)
def test_malformed_identifiers_are_flagged_not_searched(raw: str) -> None:
    """A mistyped identifier must never be reinterpreted as a search phrase."""
    idc = classify_identifier(raw)
    assert idc.identifier_shaped is True
    assert idc.namespace is None
    assert idc.malformed_reason


def test_synthetic_subject_target_is_unresolvable_by_construction() -> None:
    idc = classify_identifier("subj:spiking neural network")
    assert idc.unresolvable_by_construction is True


def test_identifier_prefixes_do_not_collide() -> None:
    """No identifier may match two namespaces, or dispatch becomes order-dependent."""
    samples = [
        "cc_3b75cb9520e3d5e8",
        "sense_0019e6e03e7eb5f6",
        "clm_000125bf3c4feace",
        "srel_0000509461b5c84d",
        "expr_0000e74960e03a17",
        "anom_2c866337ca1bc9",
        "rev_006762842b16888e",
        "mech_mined_41cd957247d1dcec",
        "prim_approximation",
        "000064513526be00",
    ]
    for s in samples:
        hits = [ns.name for ns in NAMESPACES if ns.pattern.match(s.lower())]
        assert len(hits) == 1, f"{s} matched {hits}"


# ── Response envelope ────────────────────────────────────────────────────────


def test_envelope_exposes_every_required_contract_field() -> None:
    env = ResolutionEnvelope(tool_name="get_provenance", server_version="0.3.0")
    d = env.to_dict()
    for field in (
        "request_id",
        "tool_name",
        "server_version",
        "schema_version",
        "manifest_version",
        "resolution_mode",
        "requested_identifier",
        "resolved_identifier",
        "status",
        "fallback_used",
        "evidence_status",
        "data_watermark",
        "warnings",
        "limitations",
        "truncated",
    ):
        assert field in d, f"envelope is missing {field}"


def test_no_result_statuses_force_found_false() -> None:
    for status in NO_RESULT_STATUSES:
        env = ResolutionEnvelope(tool_name="t", server_version="0.3.0")
        env.status = status
        out = apply_envelope({"found": True, "entity_type": "concept"}, env)
        assert out["found"] is False, f"{status} must not report found=True"


def test_ambiguous_discovery_still_returns_its_candidates() -> None:
    """AMBIGUOUS and PARTIAL_RESULT carry real records; they are not failures."""
    env = ResolutionEnvelope(tool_name="t", server_version="0.3.0")
    env.status = "AMBIGUOUS"
    out = apply_envelope({"found": True, "resolution": {"canonical_matches": [1, 2]}}, env)
    assert out["found"] is True


# ── End-to-end resolution against a synthetic store ──────────────────────────


@pytest.fixture
def exact_id_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A RetrievalService over a minimal consolidation store, Neo4j disabled.

    The fixture seeds two canonical concepts that differ only morphologically —
    the real `Spiking` / `Spike Neural Network` pair from the December 11 audit —
    so a lexical fallback would be visibly wrong rather than merely imprecise.
    """
    from paper_consolidator.store import ConsolidationStore
    from pgis.config import PGISConfig
    from pgis.retrieval import RetrievalService

    cdb = tmp_path / "consolidation.db"
    ConsolidationStore(cdb)  # constructor ensures the schema

    now = "2026-12-11T00:00:00"
    conn = sqlite3.connect(cdb)
    with conn:
        for cid, name, key, state in (
            ("cc_3b75cb9520e3d5e8", "Spiking Neural Network (SNN)", "spiking neural network", "provisional"),
            ("cc_9332fa54fd678325", "Spike Neural Network (SNN)", "spike neural network", "provisional"),
            ("cc_bcad601d8ccdabfb", "CCMOR", "ccmor", "current"),
        ):
            conn.execute(
                "INSERT INTO canonical_concepts "
                "(canonical_id, preferred_name, normalized_key, lifecycle_state, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?)",
                (cid, name, key, state, now, now),
            )
    conn.close()

    pdb = tmp_path / "papers.db"
    pconn = sqlite3.connect(pdb)
    pconn.executescript(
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
    pconn.close()

    # A closed port rather than a wrong password: repeated bad-credential
    # attempts trip Neo4j's authentication rate limiter for the whole server,
    # which would disrupt the live service running on this host.
    cfg = PGISConfig(
        db_path=pdb,
        consolidation_db_path=cdb,
        neo4j_uri="bolt://127.0.0.1:1",
        api_token="test_token",
        ensure_fulltext_indexes=False,
    )
    svc = RetrievalService(cfg)
    monkeypatch.setattr(svc.graph, "available", lambda: False, raising=False)
    return svc


def test_exact_canonical_id_returns_that_exact_entity(exact_id_service) -> None:
    res, _ = exact_id_service.get_provenance("cc_3b75cb9520e3d5e8")
    assert res["status"] == STATUS_OK
    assert res["resolution_mode"] == RESOLUTION_EXACT_ID
    assert res["fallback_used"] is False
    assert res["resolved_identifier"] == "cc_3b75cb9520e3d5e8"
    assert res["canonical_concept"]["preferred_name"] == "Spiking Neural Network (SNN)"


def test_morphological_twin_is_not_conflated(exact_id_service) -> None:
    """The two SNN records share a sense but not an id; each must resolve to itself."""
    a, _ = exact_id_service.get_provenance("cc_3b75cb9520e3d5e8")
    b, _ = exact_id_service.get_provenance("cc_9332fa54fd678325")
    assert a["resolved_identifier"] != b["resolved_identifier"]
    assert a["canonical_concept"]["normalized_key"] == "spiking neural network"
    assert b["canonical_concept"]["normalized_key"] == "spike neural network"


def test_absent_but_wellformed_id_is_not_found(exact_id_service) -> None:
    """The historical defect: this returned found=True with unrelated 'CC' concepts."""
    res, _ = exact_id_service.get_provenance("cc_0000000000000000")
    assert res["found"] is False
    assert res["status"] == STATUS_NOT_FOUND
    assert res["resolution_mode"] == RESOLUTION_EXACT_ID
    assert "CCMOR" not in str(res)


def test_malformed_id_is_invalid_argument(exact_id_service) -> None:
    res, _ = exact_id_service.get_provenance("!!!not-an-id!!!")
    assert res["found"] is False
    assert res["status"] == STATUS_INVALID_ARGUMENT
    assert res["warnings"]


def test_synthetic_subject_target_never_masquerades_as_a_concept(exact_id_service) -> None:
    res, _ = exact_id_service.get_provenance("subj:spiking neural network")
    assert res["found"] is False
    assert res["status"] == STATUS_NOT_FOUND
    assert res["entity_type"] == "synthetic_relationship_target"
    # Must not resolve to the real SNN concept that shares its normalized key.
    assert "cc_3b75cb9520e3d5e8" not in str(res)


def test_natural_language_query_uses_discovery_mode(exact_id_service) -> None:
    res, _ = exact_id_service.get_provenance("spiking neural network")
    assert res["resolution_mode"] == RESOLUTION_DISCOVERY
    assert res["limitations"], "discovery results must state that they are not exact matches"


def test_provisional_lifecycle_is_surfaced_as_a_warning(exact_id_service) -> None:
    res, _ = exact_id_service.get_provenance("cc_3b75cb9520e3d5e8")
    assert any("provisional" in w.lower() for w in res["warnings"])


def test_resolve_identity_property_holds(exact_id_service) -> None:
    """§34: Resolve(id)=x implies Identity(x)=id, for every id in the store."""
    for cid in ("cc_3b75cb9520e3d5e8", "cc_9332fa54fd678325", "cc_bcad601d8ccdabfb"):
        res, _ = exact_id_service.get_provenance(cid)
        assert res["status"] == STATUS_OK
        assert res["resolved_identifier"] == cid
        assert res["canonical_concept"]["canonical_id"] == cid


def test_exact_lookup_table_allowlist_rejects_arbitrary_tables(tmp_path: Path) -> None:
    """get_row_by_id must not accept caller-chosen table or column names."""
    from paper_consolidator.store import ConsolidationStore

    cdb = tmp_path / "c.db"
    store = ConsolidationStore(cdb)
    with pytest.raises(ValueError):
        store.get_row_by_id("sqlite_master", "name", "canonical_concepts")
    with pytest.raises(ValueError):
        store.get_row_by_id("canonical_concepts", "preferred_name", "Spiking Neural Network")
