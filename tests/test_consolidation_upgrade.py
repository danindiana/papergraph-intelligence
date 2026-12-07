"""Unit and integration tests for the Scientific Knowledge Consolidation Upgrade."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from paper_consolidator.config import ConsolidatorConfig
from paper_consolidator.epistemic import (
    classify_document_type,
    classify_entity_epistemics,
    evaluate_extraction_completeness,
)
from paper_consolidator.math_norm import (
    normalize_math_expression,
    verify_symbolic_mapping,
)
from paper_consolidator.mechanisms import (
    SEED_SCIENTIFIC_PRIMITIVES,
    MechanismEngine,
    compute_fundamentality_score,
)
from paper_consolidator.normalization import (
    extract_base_and_acronym,
    is_lexical_noise,
    is_valid_lexical_match_term,
    normalize_concept_key,
    word_boundary_contains,
)
from paper_consolidator.provenance import ProvenanceReconciler, compute_pdf_hash16
from paper_consolidator.resolver import EntityResolver
from paper_consolidator.service import PaperConsolidator
from paper_consolidator.store import ConsolidationStore
from pgis.config import PGISConfig
from pgis.mcp_server import MCPHandler, TOOL_DEFINITIONS
from pgis.retrieval import RetrievalService
from pgis.telemetry import TelemetryStore


def test_lexical_noise_and_normalization():
    # Super-hubs and noise rejected
    assert is_lexical_noise("")[0] is True
    assert is_lexical_noise("e")[0] is True
    assert is_lexical_noise("TIO")[0] is True
    assert is_lexical_noise("ENT")[0] is True
    assert is_lexical_noise("Neural Network Operations")[0] is True
    assert is_lexical_noise("x_i")[0] is True

    # Meaningful short scientific acronyms preserved
    assert is_lexical_noise("BNN")[0] is False
    assert is_lexical_noise("LBA")[0] is False
    assert is_lexical_noise("KL")[0] is False
    assert is_valid_lexical_match_term("BNN") is True
    assert is_valid_lexical_match_term("TIO") is False

    # Word boundary matching rejects substring collisions
    assert word_boundary_contains("Attention mechanism uses softmax", "Softmax") is True
    assert word_boundary_contains("Attention mechanism", "TIO") is False

    # Variant normalization collapses BNN variants cleanly
    assert (
        normalize_concept_key("Binarized Neural Network") == "binarized neural network"
    )
    assert (
        normalize_concept_key("Binarized Neural Network (BNN)")
        == "binarized neural network"
    )
    assert (
        normalize_concept_key("Binarized Neural Networks") == "binarized neural network"
    )
    assert extract_base_and_acronym("Binarized Neural Network (BNN)") == (
        "Binarized Neural Network",
        "BNN",
    )


def test_canonical_resolution_disambiguation_and_reversibility(tmp_path: Path):
    store = ConsolidationStore(tmp_path / "consolidation.db")
    resolver = EntityResolver(store)
    resolver.seed_disambiguation_ontology()

    # 1. Duplicate Binarized Neural Network variants map to ONE canonical concept idempotently
    r1 = resolver.resolve_and_assign(
        source_name="Binarized Neural Network",
        definition="1-bit quantized neural network using XNOR-popcount.",
        paper_hash="paper_bnn_1",
    )
    r2 = resolver.resolve_and_assign(
        source_name="Binarized Neural Network (BNN)",
        definition="Quantized neural network with binary weights {-1, +1} trained via STE.",
        paper_hash="paper_bnn_2",
    )
    r3 = resolver.resolve_and_assign(
        source_name="Binarized Neural Networks",
        definition="Binary neural networks with 1-bit weights.",
        paper_hash="paper_bnn_3",
    )
    assert r1.canonical_id == r2.canonical_id == r3.canonical_id
    # Re-running does not duplicate canonical records
    before_cc = store.get_coverage_stats()["concepts"]["canonical_concepts"]
    resolver.resolve_and_assign(
        source_name="Binarized Neural Network (BNN)",
        definition="Quantized neural network with binary weights.",
        paper_hash="paper_bnn_2",
    )
    assert store.get_coverage_stats()["concepts"]["canonical_concepts"] == before_cc

    # 2. Ambiguous scientific terms stay distinct across disciplines!
    ddm = resolver.resolve_and_assign(
        source_name="Drift-Diffusion Model",
        definition="Evidence accumulation model of reaction time and decision boundaries in cognitive neuroscience.",
        paper_hash="paper_ddm_1",
    )
    ddpm = resolver.resolve_and_assign(
        source_name="Diffusion Model",
        definition="Denoising diffusion probabilistic model (DDPM) for score-based generative image sampling.",
        paper_hash="paper_ddpm_1",
    )
    assert ddm.canonical_id != ddpm.canonical_id

    # Biological replay vs OAuth token-replay attack stay distinct
    bio_rep = resolver.resolve_and_assign(
        source_name="Hippocampal Replay",
        definition="Reactivation of place cell firing sequences during sharp-wave ripples in sleep.",
        paper_hash="paper_bio_replay",
    )
    sec_rep = resolver.resolve_and_assign(
        source_name="Anti-Replay Protection",
        definition="Prevents OAuth token replay attacks using nonces and authentication timestamps.",
        paper_hash="paper_sec_replay",
    )
    assert bio_rep.canonical_id != sec_rep.canonical_id

    # Ambiguous query with no context returns multiple senses instead of silently picking a hub
    for term in ("Diffusion", "Consolidation", "Replay", "LBA"):
        qres = resolver.resolve_query_term(term)
        assert qres["ambiguous"] is True
        assert len(qres["senses"]) >= 3

    # Context disambiguates LBA cleanly
    lba_ssd = resolver.resolve_query_term(
        "LBA", context="NVMe SSD flash translation layer L2P indirection"
    )
    assert lba_ssd["senses"][0]["discipline"] == "systems_and_storage"
    lba_cog = resolver.resolve_query_term(
        "LBA", context="Linear Ballistic Accumulator reaction time cognitive decision"
    )
    assert lba_cog["senses"][0]["discipline"] == "cognitive_neuroscience"

    # Canonical assignments are reversible without deleting audit trail
    asgns = store.get_assignments_for_source("Binarized Neural Networks")
    assert len(asgns) >= 1
    assert store.revert_concept_assignment(asgns[0]["assignment_id"]) is True
    assert store.get_assignments_for_source("Binarized Neural Networks") == []


def test_math_normalization_and_softmax_boltzmann_sympy_proof():
    n1 = normalize_math_expression(r"p_i = \frac{\exp(z_i / T)}{Z}")
    n2 = normalize_math_expression(r"q_k = \frac{\exp(u_k / \tau)}{W}")
    assert n1["parse_status"] == "parsed"
    assert n2["parse_status"] == "parsed"
    assert n1["alpha_signature"] == n2["alpha_signature"]

    # Deterministic symbolic proof: Softmax <-> Boltzmann under explicit parameter mapping
    proof = verify_symbolic_mapping(
        source_expr_str="exp(z_i / T) / Z",
        target_expr_str="exp(-E_i / (k_B * T_phys)) / Z_B",
        substitution_map={"z_i": "-E_i", "T": "k_B * T_phys", "Z": "Z_B"},
        positive_symbols=["T", "k_B", "T_phys", "Z", "Z_B"],
    )
    assert proof["verified"] is True
    assert proof["residual"] == "0"

    # Non-commutativity guard: A*B != B*A for non-commutative matrices
    nc_check = verify_symbolic_mapping(
        source_expr_str="A * B",
        target_expr_str="B * A",
        substitution_map={},
        noncommutative_symbols=["A", "B"],
    )
    assert nc_check["verified"] is False
    assert nc_check["noncommutative_respected"] is True


def test_mechanisms_primitives_and_compositions(tmp_path: Path):
    store = ConsolidationStore(tmp_path / "consolidation.db")
    resolver = EntityResolver(store)
    resolver.seed_disambiguation_ontology()
    engine = MechanismEngine(store)
    res = engine.seed_representative_mechanisms()

    assert res["primitives_seeded"] == 25
    assert len(SEED_SCIENTIFIC_PRIMITIVES) == 25
    assert res["softmax_boltzmann_sympy_verified"] is True

    softmax = store.get_mechanism("Softmax")
    assert softmax is not None
    assert "T > 0" in softmax["constraints"]
    assert len(softmax["assumptions"]) >= 3
    assert len(softmax["invariants"]) >= 3

    rels = store.get_relationships(
        entity_id="mech_exp_family_softmax", rel_types=["MATHEMATICALLY_EQUIVALENT_TO"]
    )
    assert len(rels) == 1
    assert rels[0]["creation_method"] == "symbolically_verified"
    assert "T (softmax temperature)" in rels[0]["parameter_mapping"]

    comps = engine.find_compositions("softmax attention")
    assert len(comps["formal_compositions"]) >= 1
    assert (
        compute_fundamentality_score(
            applicable_domains=["ml", "physics", "info"],
            computational_operations=["exp", "sum", "div"],
            supporting_count=8,
            verification_status="symbolically_verified",
        )
        > 0.5
    )


def test_epistemic_classification():
    sw = classify_entity_epistemics(
        entity_type="Theorem",
        name="Program Entry Point",
        text="Every C++ program must define int main() as its entry point.",
    )
    assert sw["epistemic_class"] == "engineering_design"
    assert sw["warning"] == "software_convention_not_theorem"

    news = classify_entity_epistemics(
        entity_type="Theorem",
        name="AI Weekly Claim",
        text="Models improved dramatically this month.",
        document_type=classify_document_type("ai_news_digest_2026.pdf"),
    )
    assert news["epistemic_class"] == "literature_citation"

    unproven = classify_entity_epistemics(
        entity_type="Theorem",
        name="Convergence Bound",
        text="For all learning rates eta < 1/L, gradient descent converges.",
        has_retrieved_proof=False,
    )
    assert unproven["epistemic_class"] == "extracted_proposition"
    assert unproven["proof_status"] == "author_labeled_proof_not_checked"

    comp = evaluate_extraction_completeness(
        sections_completed=["summary", "logic"],
        summary_md="## Motivation\nFix fragmentation.\n## Limitations\nLimited corpus.",
        logic_md="Concepts $p_i = \\exp(z_i)/Z$",
        concepts_count=3,
    )
    assert comp["definitions"] == "present_and_extracted"
    assert comp["open_questions"] == "extraction_incomplete"


def test_provenance_hash_verification_and_end_to_end_consolidator_plus_pgis(
    tmp_path: Path,
):
    # Create a miniature papers.db and a real sample PDF file
    papers_db = tmp_path / "papers.db"
    pdf_file = tmp_path / "sample_softmax.pdf"
    pdf_bytes = b"%PDF-1.4\nSoftmax and Boltzmann distribution test payload\n%%EOF\n"
    pdf_file.write_bytes(pdf_bytes)
    ph = hashlib.sha256(pdf_bytes).hexdigest()[:16]
    assert compute_pdf_hash16(pdf_file) == ph

    conn = sqlite3.connect(str(papers_db))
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
    logic_md = (
        "## 1. Core Definitions & Notation\n"
        "$p_i = \\frac{\\exp(z_i / T)}{Z}$\n"
        "```json\n"
        + json.dumps(
            {
                "concepts": [
                    {
                        "name": "Softmax Distribution",
                        "description": "Exponential-family normalization over logits with temperature T.",
                    },
                    {
                        "name": "Binarized Neural Network (BNN)",
                        "description": "1-bit quantized neural network.",
                    },
                    {"name": "e", "description": "noise variable"},
                ],
                "theorems": [
                    {
                        "name": "Shift Invariance",
                        "statement": "Adding a constant c to all logits leaves softmax probabilities unchanged.",
                    }
                ],
                "algorithms": [
                    {
                        "name": "Numerically Stable Softmax",
                        "pseudocode": "subtract max(z); exp; normalize",
                        "invariant": "sum(p) == 1",
                    }
                ],
            }
        )
        + "\n```"
    )
    conn.execute(
        """
        INSERT INTO papers VALUES (?, ?, ?, 8, 'full', 'test-model', 'test-code',
        '2026-01-01T00:00:00', '["summary","logic","cpp","diagrams","extras"]',
        '# Summary: Softmax and Boltzmann Correspondence\n## Motivation\nStudy temperature-scaled softmax.\n## Limitations\nAssumes finite partition sum.',
        ?, '', '## Open Questions\nHow does sparsity alter IIA?', '', 'test',
        '2026-01-01T00:00:00', '2026-01-01T00:00:00')
        """,
        (ph, "sample_softmax.pdf", str(pdf_file), logic_md),
    )
    conn.execute(
        "INSERT INTO ocr_cache VALUES (?, 0, 'Verbatim softmax temperature T > 0 passage.')",
        (ph,),
    )
    conn.commit()
    conn.close()

    cons_db = tmp_path / "consolidation.db"
    ccfg = ConsolidatorConfig(
        papers_db_path=papers_db,
        consolidation_db_path=cons_db,
        sync_to_neo4j=False,
        settle_grace_seconds=0.0,
    )
    svc = PaperConsolidator(ccfg)
    svc.bootstrap_foundations()
    b1 = svc.run_batch(batch_size=10, sync_neo4j=False)
    assert b1["processed"] == 1
    # Running a second batch skips the already-consolidated unchanged paper (idempotent!)
    b2 = svc.run_batch(batch_size=10, sync_neo4j=False)
    assert b2["processed"] == 0

    # Verify provenance audit detects exact SHA-256 match
    reconciler = ProvenanceReconciler(svc.store, ccfg)
    rec = reconciler.audit_single_sqlite_paper(
        {
            "paper_hash": ph,
            "paper_name": "sample_softmax.pdf",
            "pdf_path": str(pdf_file),
            "sections_completed": '["summary","logic"]',
            "summary_md": "# Summary: Softmax",
        },
        in_ocr_cache=True,
        verify_hash=True,
    )
    assert rec["verification_status"] == "source_verified"

    # Verify PGIS MCPHandler exposes 14 read-only tools + 1 controlled anomaly intake tool
    assert len(TOOL_DEFINITIONS) == 15
    pcfg = PGISConfig(
        db_path=papers_db,
        consolidation_db_path=cons_db,
        api_token="test_token",
        ensure_fulltext_indexes=False,
    )
    retrieval = RetrievalService(pcfg)
    mcp = MCPHandler(retrieval, TelemetryStore())

    r_res = mcp.dispatch_tool("resolve_concept", {"term": "Diffusion"})
    assert r_res["ambiguous"] is True
    assert len(r_res["senses"]) >= 3

    m_res = mcp.dispatch_tool("get_mechanism", {"mechanism": "Softmax"})
    assert m_res["found"] is True
    assert m_res["mechanism"]["verification_status"] == "symbolically_verified"

    e_res = mcp.dispatch_tool("find_equivalences", {"query": "Softmax"})
    assert e_res["count"] >= 1
    assert any(
        eq["creation_method"] == "symbolically_verified" for eq in e_res["equivalences"]
    )

    c_res = mcp.dispatch_tool("find_compositions", {"goal": "softmax attention"})
    assert len(c_res["formal_compositions"]) >= 1

    p_res = mcp.dispatch_tool("get_provenance", {"identifier": ph})
    assert p_res["found"] is True
    assert p_res["provenance_record"]["verification_status"] == "source_verified"

    psg_res = mcp.dispatch_tool(
        "get_source_passage", {"paper_id": ph, "query": "softmax"}
    )
    assert psg_res["found"] is True
    assert psg_res["provenance_verification_status"] == "source_verified"


def test_batched_transactions_fts5_pdf_inventory_yaml_and_mechanism_miner(
    tmp_path: Path,
):
    from paper_consolidator.embeddings import EmbeddingIndex, _cosine
    from paper_consolidator.mechanism_miner import MechanismMiner
    from paper_consolidator.ontology_loader import load_yaml_list

    # 1. YAML ontologies load cleanly
    prims = load_yaml_list("primitives.yaml", "primitives", [])
    senses = load_yaml_list("disambiguation_senses.yaml", "senses", [])
    assert len(prims) == 25
    assert len(senses) >= 15

    # 2. Batched transaction commits cleanly & rolls back on error
    store = ConsolidationStore(tmp_path / "perf.db")
    with store.transaction():
        store.upsert_canonical_concept(
            {
                "preferred_name": "FlashAttention Tiled Softmax",
                "normalized_key": "flashattention tiled softmax",
                "definition": (
                    "IO-aware exact tiled attention algorithm computing online "
                    "softmax and weighted aggregation in SRAM."
                ),
                "disciplines": ["machine_learning", "systems_and_storage"],
                "supporting_papers": ["p1", "p2", "p3", "p4"],
                "source_entities": ["FlashAttention"],
            }
        )
    try:
        with store.transaction():
            store.upsert_canonical_concept(
                {
                    "preferred_name": "Should Rollback Concept",
                    "normalized_key": "should rollback concept",
                    "definition": "Temporary test concept.",
                }
            )
            raise RuntimeError("forced rollback")
    except RuntimeError:
        pass
    assert store.get_canonical_by_key("should rollback concept") == []

    # 3. FTS5 search finds canonical concept fast
    hits = store.search_canonical_concepts("IO-aware tiled attention")
    assert (
        len(hits) >= 1 and hits[0]["preferred_name"] == "FlashAttention Tiled Softmax"
    )

    # 4. MechanismMiner promotes high-support canonical concept into candidate FormalMechanism
    engine = MechanismEngine(store)
    engine.seed_primitives()
    miner = MechanismMiner(store)
    mres = miner.mine_candidate_mechanisms(min_supporting_papers=3, limit=10)
    assert mres["mined_mechanisms"] >= 1
    assert mres["primitive_links"] >= 1
    mined_hits = store.search_mechanisms("FlashAttention")
    assert len(mined_hits) >= 1
    assert mined_hits[0]["verification_status"] == "candidate_available"

    # 5. Persistent pdf_inventory indexes moved PDF and repairs extraction_only in O(1)
    corpus_dir = tmp_path / "pdf_corpus"
    corpus_dir.mkdir()
    moved_pdf = corpus_dir / "moved_paper.pdf"
    pdf_bytes = b"%PDF-1.4\nMoved corpus PDF content\n%%EOF"
    moved_pdf.write_bytes(pdf_bytes)
    ph = hashlib.sha256(pdf_bytes).hexdigest()[:16]

    ccfg = ConsolidatorConfig(
        papers_db_path=tmp_path / "missing.db",
        consolidation_db_path=tmp_path / "perf.db",
        pdf_search_roots=[corpus_dir],
    )
    reconciler = ProvenanceReconciler(store, ccfg)
    idx_res = reconciler.index_pdf_roots(max_new_files=100)
    assert idx_res["newly_indexed"] == 1
    assert store.lookup_pdf_by_hash(ph) == str(moved_pdf)
    idx_res2 = reconciler.index_pdf_roots(max_new_files=100)
    assert idx_res2["newly_indexed"] == 0 and idx_res2["skipped_unchanged"] == 1

    # Audit a paper whose registered pdf_path is dead -> auto-repaired via pdf_inventory!
    rep = reconciler.audit_single_sqlite_paper(
        {
            "paper_hash": ph,
            "paper_name": "old_name.pdf",
            "pdf_path": "/nonexistent/old_path.pdf",
            "sections_completed": '["summary", "logic"]',
            "summary_md": "# Summary: Moved Paper",
        },
        in_ocr_cache=False,
    )
    assert rep["verification_status"] == "source_verified"
    assert rep["verified_pdf_path"] == str(moved_pdf)

    # 6. Embedding helper respects disabled-by-default and cosine math is exact
    eidx = EmbeddingIndex(tmp_path / "perf.db", enabled=False)
    assert eidx.search_similar("softmax") == []
    assert abs(_cosine([1.0, 0.0], [1.0, 0.0]) - 1.0) < 1e-6
    assert abs(_cosine([1.0, 0.0], [0.0, 1.0]) - 0.0) < 1e-6


# ──────────────────────────────────────────────────────────────────────────────
# Integrity & Continuous Revision Upgrade Regression Tests (Section 16)
# ──────────────────────────────────────────────────────────────────────────────


def test_acronym_collision_prevention_and_negative_constraints_persist(tmp_path: Path):
    db_path = tmp_path / "integrity.db"
    store = ConsolidationStore(db_path)
    resolver = EntityResolver(store)
    resolver.seed_disambiguation_ontology()

    # 1. Known acronym collision regressions MUST stay separated
    rl_ml = resolver.resolve_and_assign(
        source_name="Reinforcement Learning (RL)",
        definition="Agent learns a policy to maximize cumulative reward in an MDP.",
        paper_hash="p_rl_1",
    )
    rl_resp = resolver.resolve_and_assign(
        source_name="Responsiveness Level (RL)",
        definition="System responsiveness level metric for SLA latency monitoring.",
        paper_hash="p_rl_2",
    )
    assert rl_ml.canonical_id != rl_resp.canonical_id

    rm_ml = resolver.resolve_and_assign(
        source_name="Reward Model (RM)",
        definition="Learned preference scoring model used in RLHF alignment.",
        paper_hash="p_rm_1",
    )
    rm_risk = resolver.resolve_and_assign(
        source_name="Risk Management Action (RM)",
        definition="Enterprise risk management action mitigating operational exposure.",
        paper_hash="p_rm_2",
    )
    assert rm_ml.canonical_id != rm_risk.canonical_id

    inr_ml = resolver.resolve_and_assign(
        source_name="Implicit Neural Representation (INR)",
        definition="Coordinate-based MLP representing continuous 3D signals or images.",
        paper_hash="p_inr_1",
    )
    inr_sig = resolver.resolve_and_assign(
        source_name="Incremental Noise Ratio (INR)",
        definition="Ratio measuring incremental noise accumulation in signal channels.",
        paper_hash="p_inr_2",
    )
    assert inr_ml.canonical_id != inr_sig.canonical_id

    # 2. Greek math symbols in parentheses MUST NOT be treated as acronyms
    base_b, acro_b = extract_base_and_acronym("Efficiency Parameter (beta)")
    assert base_b == "Efficiency Parameter"
    assert acro_b is None
    base_p, acro_p = extract_base_and_acronym("Phase Shift (Phi)")
    assert base_p == "Phase Shift"
    assert acro_p is None

    # 3. Legitimate consolidation cases MUST still merge cleanly!
    bnn_a = resolver.resolve_and_assign(
        source_name="Binarized Neural Network",
        definition="1-bit neural network with binary weights.",
        paper_hash="p_bnn_a",
    )
    bnn_b = resolver.resolve_and_assign(
        source_name="Binarized Neural Network (BNN)",
        definition="Quantized neural network with binary weights {-1, +1}.",
        paper_hash="p_bnn_b",
    )
    assert bnn_a.canonical_id == bnn_b.canonical_id

    snn_a = resolver.resolve_and_assign(
        source_name="Spike Neural Network",
        definition="Event-driven neuromorphic neural network communicating via discrete spikes.",
        paper_hash="p_snn_a",
    )
    snn_b = resolver.resolve_and_assign(
        source_name="Spiking Neural Network (SNN)",
        definition="Biologically inspired spiking neural network using leaky integrate-and-fire neurons.",
        paper_hash="p_snn_b",
    )
    assert snn_a.canonical_id == snn_b.canonical_id

    # 4. Bare ambiguous acronyms without context stay unresolved rather than forcing merge
    bare_rm = resolver.resolve_and_assign(
        source_name="RM",
        definition="A parameter or module denoted RM.",
        paper_hash="p_bare_rm",
    )
    assert bare_rm.status == "ambiguous_multiple_senses"

    # 5. Negative constraints survive restart (fresh ConsolidationStore instance)
    store2 = ConsolidationStore(db_path)
    neg = store2.has_negative_constraint("reward model", "risk management action")
    assert neg is not None
    assert neg["active"] == 1


def test_reversible_canonical_splitting_and_dependency_invalidation(tmp_path: Path):
    from paper_consolidator.repair import CanonicalRepairEngine

    store = ConsolidationStore(tmp_path / "repair.db")
    # Simulate a legacy contaminated canonical cluster mixing RL senses
    contaminated_cid = store.upsert_canonical_concept(
        {
            "canonical_id": "cc_legacy_rl_contaminated",
            "preferred_name": "Responsiveness Level (RL)",
            "normalized_key": "responsiveness level",
            "aliases": [
                "Responsiveness Level (RL)",
                "Reinforcement Learning (RL)",
            ],
            "acronym_expansions": ["RL"],
            "disciplines": ["machine_learning", "systems_and_storage"],
            "definition": "Contaminated mixed RL cluster.",
            "supporting_papers": ["p1", "p2", "p3"],
            "source_entities": [
                "Responsiveness Level (RL)",
                "Reinforcement Learning (RL)",
            ],
        }
    )
    store.upsert_concept_assignment(
        {
            "source_concept_name": "Responsiveness Level (RL)",
            "normalized_source_name": "responsiveness level",
            "evidence_papers": ["p1", "p3"],
            "canonical_id": contaminated_cid,
            "relation_type": "INSTANCE_OF",
            "confidence": 0.9,
            "match_method": "legacy_exact",
            "verification_status": "verified",
        }
    )
    store.upsert_concept_assignment(
        {
            "source_concept_name": "Reinforcement Learning (RL)",
            "normalized_source_name": "reinforcement learning",
            "evidence_papers": ["p2"],
            "canonical_id": contaminated_cid,
            "relation_type": "INSTANCE_OF",
            "confidence": 0.85,
            "match_method": "legacy_acronym_bug",
            "verification_status": "candidate_available",
        }
    )
    # Attach a dependent FormalMechanism to the contaminated cluster
    mid = store.upsert_mechanism(
        {
            "mechanism_id": "mech_mined_rl_test",
            "name": "Responsiveness Level",
            "canonical_concept_id": contaminated_cid,
            "applicable_domains": ["machine_learning", "systems_and_storage"],
            "source_entities": ["Responsiveness Level (RL)", "RL"],
            "origin_type": "auto_mined_candidate",
            "fundamentality_score": 0.65,
        }
    )
    store.add_dependency(
        "CanonicalConcept",
        contaminated_cid,
        "FormalMechanism",
        mid,
    )

    repair = CanonicalRepairEngine(store)
    detected = repair.detect_contaminated_clusters(limit=20)
    assert any(d["canonical_id"] == contaminated_cid for d in detected)

    res = repair.split_and_repair_cluster(contaminated_cid)
    assert res["repaired"] is True
    assert len(res["split_canonicals_created"]) >= 1
    assert res["dependents_invalidated"] >= 1

    # Verify historical split assignments were preserved (reversible_active=0), NOT deleted
    conn = store._connect()
    try:
        superseded_cnt = conn.execute(
            "SELECT COUNT(*) FROM concept_assignments WHERE canonical_id = ? AND reversible_active = 0",
            (contaminated_cid,),
        ).fetchone()[0]
        rev_cnt = conn.execute(
            "SELECT COUNT(*) FROM revision_history WHERE target_id = ?",
            (contaminated_cid,),
        ).fetchone()[0]
    finally:
        conn.close()
    assert superseded_cnt >= 1
    assert rev_cnt >= 1

    # Verify negative constraint was automatically recorded between the split senses
    assert (
        store.has_negative_constraint("reinforcement learning", "responsiveness level")
        is not None
    )

    # Verify dependent mechanism was invalidated and immediately revalidated cleanly
    mech_after = store.get_mechanism(mid)
    assert mech_after["lifecycle_state"] in ("current", "rejected")
    if mech_after["lifecycle_state"] == "current":
        assert "components" in mech_after["fundamentality_breakdown"]


def test_mechanism_retrieval_specificity_and_fundamentality_breakdown(tmp_path: Path):
    from paper_consolidator.mechanisms import compute_fundamentality_with_breakdown

    store = ConsolidationStore(tmp_path / "mechs.db")
    resolver = EntityResolver(store)
    resolver.seed_disambiguation_ontology()
    engine = MechanismEngine(store)
    engine.seed_representative_mechanisms()

    # Querying 'activation function' MUST NOT return DDPM (false positive regression!)
    hits_act = store.search_mechanisms("activation function", limit=5)
    assert all("diffusion" not in h["name"].lower() for h in hits_act)

    # Querying 'Softmax' returns Softmax with breakdown & verified/seeded origin
    hits_sm = store.search_mechanisms("Softmax", limit=5)
    assert len(hits_sm) >= 1
    assert hits_sm[0]["mechanism_id"] == "mech_exp_family_softmax"
    assert hits_sm[0]["origin_type"] in ("manually_seeded", "symbolically_verified")
    assert "components" in hits_sm[0]["fundamentality_breakdown"]

    # Provisional auto-mined scores are strictly discounted relative to verified mechanisms
    ver_score, ver_bd = compute_fundamentality_with_breakdown(
        verified_domains=["machine_learning", "statistical_physics", "information_theory"],
        candidate_domains=[],
        computational_operations=["exp", "sum", "div"],
        confirmed_supporting=10,
        provisional_supporting=0,
        verification_status="symbolically_verified",
    )
    prov_score, prov_bd = compute_fundamentality_with_breakdown(
        verified_domains=[],
        candidate_domains=["machine_learning", "statistical_physics", "information_theory"],
        computational_operations=["exp", "sum", "div"],
        confirmed_supporting=0,
        provisional_supporting=10,
        verification_status="candidate_available",
    )
    assert ver_score > prov_score + 0.20
    assert "notice" in prov_bd
    assert "heuristic" in prov_bd["notice"].lower()


def test_hub_suppression_and_evidence_specificity():
    from pgis.graph_store import _passes_evidence_specificity

    # Unrelated memristor proposition should be rejected for neural network activation query
    assert (
        _passes_evidence_specificity(
            "neural network activation function ReLU",
            "Proposition 3: Memristor crossbar voltage drift model",
            forensic_mode=False,
        )
        is False
    )
    # Same item allowed in forensic_mode=True
    assert (
        _passes_evidence_specificity(
            "neural network activation function ReLU",
            "Proposition 3: Memristor crossbar voltage drift model",
            forensic_mode=True,
        )
        is True
    )
    # Relevant activation theorem passes default mode
    assert (
        _passes_evidence_specificity(
            "neural network activation function ReLU",
            "Theorem 1: Piecewise linear expressivity of ReLU activation functions",
            forensic_mode=False,
        )
        is True
    )
    # High-degree hub suppressed
    noisy, _ = is_lexical_noise("Neural Network Operations", degree=2024)
    assert noisy is True


def test_structured_claims_and_scope_aware_conflict_candidates(tmp_path: Path):
    from paper_consolidator.claims import (
        ConflictCandidateGenerator,
        extract_claims_from_paper,
    )

    store = ConsolidationStore(tmp_path / "claims.db")
    resolver = EntityResolver(store)
    resolver.seed_disambiguation_ontology()
    MechanismEngine(store).seed_representative_mechanisms()

    # Paper A: positive empirical finding on ImageNet under convex assumption + author-stated limitation
    claims_a = extract_claims_from_paper(
        paper_hash="paper_a_001",
        paper_name="paper_a.pdf",
        summary_md=(
            "## Contributions\n"
            "Binarized Neural Network outperforms full-precision baselines by 12.5% energy efficiency on ImageNet assuming convex loss landscapes.\n"
            "## Limitations\n"
            "Binarized Neural Network suffers from gradient mismatch and degrades when quantization noise is unbounded."
        ),
        concept_names=["Binarized Neural Network"],
    )
    # Paper B: negative empirical finding on CIFAR-10 (different dataset -> DIFFERENT_EXPERIMENTAL_REGIME!)
    claims_b = extract_claims_from_paper(
        paper_hash="paper_b_002",
        paper_name="paper_b.pdf",
        summary_md=(
            "## Results\n"
            "Binarized Neural Network degrades accuracy by 4.2% compared to ResNet-50 on CIFAR-10 under non-convex optimization."
        ),
        concept_names=["Binarized Neural Network"],
    )
    assert len(claims_a) >= 2
    assert len(claims_b) >= 1
    for c in claims_a + claims_b:
        store.upsert_claim(c)

    gen = ConflictCandidateGenerator(store)
    res = gen.generate_candidates(max_edges=50)
    assert res["edges_created"] >= 2
    by_type = res["by_type"]
    # Must record author-stated applicability limit AND distinguish regime/assumption mismatch rather than asserting DIRECTLY_CONTRADICTS
    assert by_type.get("LIMITS_APPLICABILITY_OF", 0) >= 1
    assert (
        by_type.get("DIFFERENT_EXPERIMENTAL_REGIME", 0)
        + by_type.get("INCOMPATIBLE_ASSUMPTIONS", 0)
        >= 1
    )
    assert by_type.get("DIRECTLY_CONTRADICTS", 0) == 0


def test_controlled_anomaly_intake_and_auditor_disposition(tmp_path: Path):
    from paper_consolidator.auditor import KnowledgeIntegrityAuditor
    from paper_consolidator.repair import CanonicalRepairEngine

    cons_db = tmp_path / "anom.db"
    papers_db = tmp_path / "empty_papers.db"
    store = ConsolidationStore(cons_db)
    # Seed a noisy auto-mined Greek-symbol mechanism to verify auditor fixes it cleanly
    noisy_mid = store.upsert_mechanism(
        {
            "mechanism_id": "mech_mined_beta_noise",
            "name": "Efficiency Parameter (beta)",
            "applicable_domains": ["machine_learning"],
            "origin_type": "auto_mined_candidate",
            "fundamentality_score": 0.66,
        }
    )

    pcfg = PGISConfig(
        db_path=papers_db,
        consolidation_db_path=cons_db,
        api_token="test_token",
        ensure_fulltext_indexes=False,
    )
    retrieval = RetrievalService(pcfg)
    mcp = MCPHandler(retrieval, TelemetryStore())

    # 1. Validation rejects invalid anomaly_type and short explanation
    bad = mcp.dispatch_tool(
        "report_anomaly",
        {
            "query_text": "beta",
            "tool_used": "search_mechanisms",
            "anomaly_type": "invalid_type",
            "explanation": "Bad mechanism.",
        },
    )
    assert bad["accepted"] is False

    # 2. Valid anomaly report accepted as untrusted lead; mechanism NOT mutated yet!
    ok1 = mcp.dispatch_tool(
        "report_anomaly",
        {
            "query_text": "Efficiency Parameter",
            "tool_used": "search_mechanisms",
            "anomaly_type": "mechanism_false_positive",
            "explanation": "Greek symbol parameter (beta) was auto-mined as a FormalMechanism.",
            "entity_ids": [noisy_mid],
        },
    )
    assert ok1["accepted"] is True
    assert ok1["duplicate"] is False
    assert ok1["disposition"] == "pending_investigation"
    # Scientific knowledge MUST remain untouched before controlled audit
    assert store.get_mechanism(noisy_mid)["lifecycle_state"] == "current"

    # 3. Duplicate submission is deduplicated cleanly
    dup = mcp.dispatch_tool(
        "report_anomaly",
        {
            "query_text": "Efficiency Parameter",
            "tool_used": "search_mechanisms",
            "anomaly_type": "mechanism_false_positive",
            "explanation": "Duplicate report for same entity.",
            "entity_ids": [noisy_mid],
        },
    )
    assert dup["accepted"] is True
    assert dup["duplicate"] is True
    assert dup["disposition"] == "duplicate"

    # 4. Controlled auditor investigates lead, rejects noisy mechanism, and records disposition='corrected'
    auditor = KnowledgeIntegrityAuditor(store, CanonicalRepairEngine(store))
    audit_res = auditor.run_audit_cycle(budget=10)
    assert audit_res["processed"]["processed"] >= 1
    assert store.get_mechanism(noisy_mid)["lifecycle_state"] == "rejected"
    reports = store.list_anomaly_reports(limit=10)
    assert reports[0]["disposition"] == "corrected"

    # 5. Expanded coverage accounting reports all new Section 14/15 fields cleanly
    cov = store.get_coverage_stats()
    assert "claims_and_conflicts" in cov
    assert "integrity" in cov
    assert "by_origin" in cov["mechanisms"]
    assert cov["integrity"]["anomalies_by_disposition"].get("corrected", 0) >= 1
