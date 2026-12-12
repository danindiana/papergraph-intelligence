"""Regression suite for §22/§40 anomaly disposition honesty.

The governing rule: an anomaly report is not a completed knowledge correction.
`corrected` asserts that the reported defect no longer exists, so it requires a
material change to an entity the report actually named. Every case below is
drawn from a real December 2026 report that was closed as `corrected` while its
defect remained fully present.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from paper_consolidator.auditor import KnowledgeIntegrityAuditor
from paper_consolidator.store import ConsolidationStore


@pytest.fixture
def auditor(tmp_path: Path):
    store = ConsolidationStore(tmp_path / "anomaly.db")
    # Two concepts whose names share words with the report prose below, so a
    # lexical fallback has something plausible to latch onto.
    for cid, name, key in (
        ("cc_a3b84429c801d2a6", "Wireless Power Transfer", "wireless power transfer"),
        ("cc_a42c3f9cbbe0f28d", "Spiking Activity", "spiking activity"),
    ):
        store.upsert_canonical_concept(
            {
                "canonical_id": cid,
                "preferred_name": name,
                "normalized_key": key,
                "source_entities": [name],
                "supporting_papers": ["deadbeefdeadbeef"],
            }
        )
    return KnowledgeIntegrityAuditor(store), store


def _report(store: ConsolidationStore, **over) -> str:
    payload = {
        "query_text": "Energy Optimality Theorem spiking wireless s41467-022-34442-y",
        "tool_used": "search_concepts",
        "anomaly_type": "provenance_mismatch",
        "explanation": (
            "Graph holds 'Energy Optimality Theorem' attributed to s41467-022-34442-y, "
            "a sweat-sensor hardware paper containing no theorem. Full text verified: "
            "0 occurrences of theorem, optimality, lemma or proposition."
        ),
        "entity_ids": ["a339ec501bbff932"],
        "reporter_id": "test",
    }
    payload.update(over)
    return store.submit_anomaly_report(**payload)["report_id"]


def _fetch(store: ConsolidationStore, report_id: str) -> dict:
    for r in store.list_anomaly_reports(limit=100):
        if r["report_id"] == report_id:
            return r
    raise AssertionError(f"report {report_id} not found")


def _investigate(auditor_pair, report_id: str) -> tuple[str, str]:
    aud, store = auditor_pair
    rep = _fetch(store, report_id)
    return aud._investigate_anomaly(
        {
            "target_id": report_id,
            "details": {
                "report_id": report_id,
                "anomaly_type": rep["anomaly_type"],
                "entity_ids": rep["entity_ids"],
                "query_text": rep["query_text"],
            },
        }
    )


def test_paper_scoped_report_is_confirmed_not_corrected(auditor) -> None:
    """The Energy Optimality case: a paper hash this auditor cannot act on.

    Previously the report's prose was lexically searched, the unrelated
    'Wireless Power Transfer' and 'Spiking Activity' clusters were "repaired",
    and the report was closed as corrected while the fabricated Theorem node
    remained in the graph untouched.
    """
    _, store = auditor
    rid = _report(store)
    disp, notes = _investigate(auditor, rid)

    assert disp == "confirmed", "a defect this auditor cannot reach is still a defect"
    assert disp != "corrected"
    assert _fetch(store, rid)["disposition"] == "confirmed"
    # It must say why, and must not imply the unrelated clusters were the target.
    assert "out of its scope" in notes or "not investigated" in notes
    assert "a339ec501bbff932" in notes


def test_lexical_prose_match_never_supports_a_correction(auditor) -> None:
    """Concepts found by searching the report text must not be repaired as the target."""
    _, store = auditor
    rid = _report(store)
    _investigate(auditor, rid)
    notes = _fetch(store, rid)["disposition_notes"]
    # They may be named as a suggestion, but not as something acted on.
    if "Wireless Power Transfer" in notes or "cc_a3b84429c801d2a6" in notes:
        assert "not acted on" in notes
    assert "Repaired contaminated canonical cluster" not in notes


def test_a_repair_that_changed_nothing_is_not_a_correction(auditor) -> None:
    """A clean cluster takes the same successful code path; that is not a fix."""
    _, store = auditor
    rid = _report(
        store,
        entity_ids=["cc_a42c3f9cbbe0f28d"],
        anomaly_type="false_canonical_merge",
        query_text="Spiking Activity",
    )
    disp, notes = _investigate(auditor, rid)
    assert disp != "corrected", f"nothing changed, yet disposition was {disp}"
    assert disp == "confirmed"
    assert "nothing changed" in notes or "still open" in notes


def test_unknown_canonical_id_is_not_resolved_to_a_neighbour(auditor) -> None:
    """A cc_ id absent from the store must not fall back to a lexical match."""
    _, store = auditor
    rid = _report(
        store,
        entity_ids=["cc_0000000000000000"],
        query_text="wireless spiking",
    )
    disp, notes = _investigate(auditor, rid)
    assert disp != "corrected"
    assert "cc_0000000000000000" in notes
    assert "Repaired" not in notes


def test_split_and_repair_reports_whether_it_changed_anything(tmp_path: Path) -> None:
    """`repaired` means the routine ran; `changed` means something was altered."""
    from paper_consolidator.repair import CanonicalRepairEngine

    store = ConsolidationStore(tmp_path / "r.db")
    store.upsert_canonical_concept(
        {
            "canonical_id": "cc_clean000000000",
            "preferred_name": "Spiking Activity",
            "normalized_key": "spiking activity",
            "source_entities": ["Spiking Activity"],
            "supporting_papers": ["deadbeefdeadbeef"],
        }
    )
    res = CanonicalRepairEngine(store).split_and_repair_cluster("cc_clean000000000")
    assert res["repaired"] is True, "the routine completed"
    assert "changed" in res, "callers need to distinguish completion from change"
    assert res["changed"] is False, "an uncontaminated cluster changed nothing"
    assert res["split_canonicals_created"] == []


def test_split_result_key_is_the_one_callers_read(tmp_path: Path) -> None:
    """The auditor used to read a key that never existed, so notes always said 'created 0'."""
    from paper_consolidator.repair import CanonicalRepairEngine

    store = ConsolidationStore(tmp_path / "r2.db")
    store.upsert_canonical_concept(
        {
            "canonical_id": "cc_keycheck000000",
            "preferred_name": "Spiking Activity",
            "normalized_key": "spiking activity",
            "source_entities": ["Spiking Activity"],
            "supporting_papers": ["deadbeefdeadbeef"],
        }
    )
    res = CanonicalRepairEngine(store).split_and_repair_cluster("cc_keycheck000000")
    assert "split_canonicals_created" in res
    assert "new_canonicals" not in res, (
        "if this key reappears, update the auditor too — reading a missing key silently "
        "reported zero splits for every repair"
    )


def test_completed_audit_item_can_be_reopened(tmp_path: Path) -> None:
    """The queue must not be write-once.

    `audit_id` is a stable hash of (category, target_type, target_id), and the
    upsert used to leave a `completed` row completed. A reopened anomaly — or a
    fresh report about the same entity — could therefore never be re-audited,
    which turned idempotence into permanent suppression.
    """
    store = ConsolidationStore(tmp_path / "q.db")
    kwargs = {
        "priority": 2,
        "audit_category": "agent_reported_anomaly",
        "target_type": "AnomalyReport",
        "target_id": "anom_deadbeefdead01",
        "summary": "first pass",
    }
    aid = store.enqueue_audit(**kwargs)
    assert [a["audit_id"] for a in store.pop_pending_audits(limit=10)] == [aid]

    store.complete_audit(aid, status="completed", resolution_notes="disposition=corrected")
    assert store.pop_pending_audits(limit=10) == []

    # Re-enqueueing the same target must make it pending again and drop the
    # stale resolution note.
    again = store.enqueue_audit(**{**kwargs, "summary": "reopened"})
    assert again == aid, "stable audit_id is relied upon for dedup"
    pending = store.pop_pending_audits(limit=10)
    assert [a["audit_id"] for a in pending] == [aid]
    assert pending[0]["summary"] == "reopened"
    assert not pending[0].get("resolution_notes")


def test_reenqueue_does_not_steal_an_in_progress_item(tmp_path: Path) -> None:
    store = ConsolidationStore(tmp_path / "q2.db")
    kwargs = {
        "priority": 3,
        "audit_category": "stale_claims",
        "target_type": "CanonicalConcept",
        "target_id": "cc_inflight0000001",
        "summary": "s",
    }
    aid = store.enqueue_audit(**kwargs)
    store.complete_audit(aid, status="in_progress", resolution_notes="worker-A holding")
    store.enqueue_audit(**kwargs)
    conn = sqlite3.connect(tmp_path / "q2.db")
    try:
        status, notes = conn.execute(
            "SELECT status, resolution_notes FROM audit_queue WHERE audit_id = ?", (aid,)
        ).fetchone()
    finally:
        conn.close()
    assert status == "in_progress"
    assert notes == "worker-A holding"


def test_disposition_vocabulary_is_enforced(tmp_path: Path) -> None:
    store = ConsolidationStore(tmp_path / "v.db")
    rid = _report(store)
    with pytest.raises(ValueError):
        store.update_anomaly_disposition(rid, "totally_fixed_trust_me", "")


def test_every_live_anomaly_disposition_is_a_known_value() -> None:
    """Guards the production store against a disposition the code cannot interpret."""
    from paper_consolidator.store import ANOMALY_DISPOSITIONS

    db = Path("/mnt/nvme_staging/paper_processor_data/consolidation.db")
    if not db.exists():
        pytest.skip("live consolidation store not present")
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        live = {r[0] for r in conn.execute("SELECT DISTINCT disposition FROM anomaly_reports")}
    finally:
        conn.close()
    assert live <= set(ANOMALY_DISPOSITIONS), f"unknown dispositions in production: {live}"
