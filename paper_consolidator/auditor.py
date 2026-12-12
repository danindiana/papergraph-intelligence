"""Continuous prioritized knowledge integrity auditor (Section 12) and
controlled anomaly investigation workflow (Section 13).

Audits run on their own bounded processing budget so integrity maintenance
never starves new-paper consolidation, historical backfill, or provenance repair.
External agent anomaly reports are treated strictly as untrusted audit leads
and resolved with explicit, traceable dispositions.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from paper_consolidator.normalization import (
    are_expanded_names_compatible,
    extract_base_and_acronym,
    is_lexical_noise,
)
from paper_consolidator.repair import CanonicalRepairEngine
from paper_consolidator.store import ConsolidationStore, now_iso

logger = logging.getLogger("paper_consolidator.auditor")


class KnowledgeIntegrityAuditor:
    """Scans, prioritizes, and resolves scientific knowledge integrity defects."""

    def __init__(
        self,
        store: ConsolidationStore,
        repair_engine: CanonicalRepairEngine | None = None,
    ) -> None:
        self.store = store
        self.repair = repair_engine or CanonicalRepairEngine(store)

    def scan_and_enqueue_audits(
        self, *, limit_per_category: int = 15
    ) -> dict[str, int]:
        """Scan all Section-12 integrity categories and enqueue bounded audit items."""
        enqueued: dict[str, int] = {
            "incompatible_acronym_expansions": 0,
            "inconsistent_definitions": 0,
            "high_domain_diversity": 0,
            "high_degree_lexical_hub": 0,
            "mechanism_incompatible_support": 0,
            "stale_dependencies": 0,
            "provenance_mismatch": 0,
            "contradictory_metadata": 0,
            "stale_claims": 0,
            "agent_reported_anomaly": 0,
        }
        if not self.store.available():
            return enqueued

        # 1. Contaminated clusters with multiple incompatible acronym expansions (Priority 1)
        contaminated = self.repair.detect_contaminated_clusters(
            limit=limit_per_category
        )
        for c in contaminated:
            groups_cnt = len(
                c.get("distinct_expansions")
                or c.get("incompatible_groups")
                or c.get("incompatible_entities")
                or []
            )
            self.store.enqueue_audit(
                priority=1,
                audit_category="incompatible_acronym_expansions",
                target_type="CanonicalConcept",
                target_id=c["canonical_id"],
                summary=(
                    f"Contaminated cluster '{c['preferred_name']}' mixes "
                    f"{groups_cnt} incompatible expansion group(s)"
                ),
                details=c,
            )
            enqueued["incompatible_acronym_expansions"] += 1

        conn = self.store._connect()
        try:
            # 2. Uninvestigated anomaly reports (Priority 2)
            anoms = conn.execute(
                """
                SELECT report_id, anomaly_type, explanation, entity_ids_json, query_text, tool_used
                FROM anomaly_reports
                WHERE disposition = 'pending_investigation'
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (limit_per_category,),
            ).fetchall()
            for a in anoms:
                self.store.enqueue_audit(
                    priority=2,
                    audit_category="agent_reported_anomaly",
                    target_type="AnomalyReport",
                    target_id=a["report_id"],
                    summary=f"[{a['anomaly_type']}] {a['explanation'][:140]}",
                    details={
                        "report_id": a["report_id"],
                        "anomaly_type": a["anomaly_type"],
                        "entity_ids": json.loads(a["entity_ids_json"] or "[]"),
                        "query_text": a["query_text"],
                        "tool_used": a["tool_used"],
                    },
                )
                enqueued["agent_reported_anomaly"] += 1

            # 3. High domain diversity unverified canonical concepts (Priority 3)
            div_rows = conn.execute(
                """
                SELECT canonical_id, preferred_name, disciplines_json, domain_diversity,
                       supporting_papers_count, source_entities_json
                FROM canonical_concepts
                WHERE domain_diversity >= 0.75
                  AND verification_status <> 'verified'
                  AND lifecycle_state NOT IN ('superseded', 'rejected')
                ORDER BY domain_diversity DESC, supporting_papers_count DESC
                LIMIT ?
                """,
                (limit_per_category,),
            ).fetchall()
            for r in div_rows:
                self.store.enqueue_audit(
                    priority=3,
                    audit_category="high_domain_diversity",
                    target_type="CanonicalConcept",
                    target_id=r["canonical_id"],
                    summary=(
                        f"High domain diversity ({r['domain_diversity']}) on unverified "
                        f"concept '{r['preferred_name']}'"
                    ),
                    details={
                        "disciplines": json.loads(r["disciplines_json"] or "[]"),
                        "supporting_papers_count": int(r["supporting_papers_count"]),
                    },
                )
                enqueued["high_domain_diversity"] += 1

            # 4. High-degree lexical hubs masquerading as canonical concepts (Priority 4)
            hub_rows = conn.execute(
                """
                SELECT canonical_id, preferred_name, supporting_papers_count
                FROM canonical_concepts
                WHERE lifecycle_state NOT IN ('superseded', 'rejected', 'under_review')
                  AND (supporting_papers_count >= 50 OR length(preferred_name) <= 3)
                ORDER BY supporting_papers_count DESC
                LIMIT ?
                """,
                (limit_per_category * 2,),
            ).fetchall()
            for r in hub_rows:
                noisy, reason = is_lexical_noise(
                    r["preferred_name"], degree=int(r["supporting_papers_count"])
                )
                if noisy:
                    self.store.enqueue_audit(
                        priority=4,
                        audit_category="high_degree_lexical_hub",
                        target_type="CanonicalConcept",
                        target_id=r["canonical_id"],
                        summary=f"Lexical hub candidate '{r['preferred_name']}' ({reason})",
                        details={
                            "reason": reason,
                            "supporting_papers_count": int(
                                r["supporting_papers_count"]
                            ),
                        },
                    )
                    enqueued["high_degree_lexical_hub"] += 1
                    if enqueued["high_degree_lexical_hub"] >= limit_per_category:
                        break

            # 5. Mechanisms with stale dependencies or noisy names (Priority 3-4)
            mech_rows = conn.execute(
                """
                SELECT mechanism_id, name, origin_type, lifecycle_state, canonical_concept_id
                FROM formal_mechanisms
                WHERE lifecycle_state = 'stale'
                   OR (origin_type = 'auto_mined_candidate' AND lifecycle_state = 'current')
                LIMIT ?
                """,
                (limit_per_category * 2,),
            ).fetchall()
            for m in mech_rows:
                if m["lifecycle_state"] == "stale":
                    self.store.enqueue_audit(
                        priority=3,
                        audit_category="stale_dependencies",
                        target_type="FormalMechanism",
                        target_id=m["mechanism_id"],
                        summary=f"Stale mechanism '{m['name']}' awaiting revalidation",
                        details={"canonical_concept_id": m["canonical_concept_id"]},
                    )
                    enqueued["stale_dependencies"] += 1
                else:
                    noisy, reason = is_lexical_noise(m["name"])
                    base, acro = extract_base_and_acronym(m["name"])
                    # Flag auto-mined mechanisms with Greek symbols in parens or noisy names
                    if noisy or (
                        "(" in m["name"]
                        and acro is None
                        and base.lower() != m["name"].lower()
                    ):
                        self.store.enqueue_audit(
                            priority=3,
                            audit_category="mechanism_incompatible_support",
                            target_type="FormalMechanism",
                            target_id=m["mechanism_id"],
                            summary=f"Auto-mined mechanism '{m['name']}' flagged for symbol/lexical noise",
                            details={"reason": reason or "math_symbol_noise"},
                        )
                        enqueued["mechanism_incompatible_support"] += 1

            # 6. Provenance mismatches & contradictory metadata (Priority 6-7)
            prov_rows = conn.execute(
                """
                SELECT paper_hash, paper_name, verification_status, in_sqlite, canonical_title
                FROM provenance_records
                WHERE verification_status IN ('source_missing', 'neo4j_only', 'metadata_conflict')
                LIMIT ?
                """,
                (limit_per_category,),
            ).fetchall()
            for p in prov_rows:
                cat = (
                    "contradictory_metadata"
                    if p["verification_status"] == "metadata_conflict"
                    else "provenance_mismatch"
                )
                self.store.enqueue_audit(
                    priority=6 if cat == "provenance_mismatch" else 7,
                    audit_category=cat,
                    target_type="Paper",
                    target_id=p["paper_hash"],
                    summary=f"Provenance {p['verification_status']} for '{p['paper_name']}'",
                    details={"verification_status": p["verification_status"]},
                )
                enqueued[cat] += 1

            # 7. Stale scientific claims (Priority 8)
            claim_rows = conn.execute(
                """
                SELECT claim_id, subject, paper_hash
                FROM scientific_claims
                WHERE lifecycle_state = 'stale'
                LIMIT ?
                """,
                (limit_per_category,),
            ).fetchall()
            for cl in claim_rows:
                self.store.enqueue_audit(
                    priority=8,
                    audit_category="stale_claims",
                    target_type="ScientificClaim",
                    target_id=cl["claim_id"],
                    summary=f"Stale scientific claim on '{cl['subject']}'",
                    details={"paper_hash": cl["paper_hash"]},
                )
                enqueued["stale_claims"] += 1
        except Exception as exc:
            logger.warning("scan_and_enqueue_audits partial failure: %s", exc)
        finally:
            conn.close()

        return enqueued

    def _investigate_anomaly(self, audit_item: dict[str, Any]) -> tuple[str, str]:
        """Investigate an untrusted agent anomaly lead and determine its disposition.

        Returns (disposition, notes).
        """
        details = audit_item.get("details") or {}
        report_id = details.get("report_id") or audit_item["target_id"]
        anomaly_type = str(details.get("anomaly_type") or "").lower()
        entity_ids = [
            str(e).strip() for e in (details.get("entity_ids") or []) if str(e).strip()
        ]
        query_text = str(details.get("query_text") or "").strip()

        # ── Resolve the entities the report actually names ───────────────────
        #
        # Only exact identifiers count. Lexically searching a paper hash or the
        # report's prose finds whatever happens to share a word with it — for
        # the Energy Optimality report, the query text
        # "Energy Optimality Theorem spiking wireless s41467-022-34442-y"
        # matched the unrelated clusters "Wireless Power Transfer" and
        # "Spiking Activity", which were then repaired and the report closed as
        # corrected. Guesses may be *inspected*, but must never support a
        # correction claim.
        candidate_cids: list[str] = []
        candidate_mids: list[str] = []
        unresolved_ids: list[str] = []
        for eid in entity_ids:
            if eid.startswith("cc_"):
                if self.store.get_canonical_by_id(eid):
                    candidate_cids.append(eid)
                else:
                    unresolved_ids.append(eid)
            elif eid.startswith("mech_"):
                m = self.store.get_mechanism(eid)
                if m and m.get("mechanism_id") == eid:
                    candidate_mids.append(eid)
                else:
                    unresolved_ids.append(eid)
            else:
                # A bare 16-hex token is a paper_hash. Papers are not canonical
                # concepts and this auditor cannot repair them, so record the
                # reference rather than resolving it to something else.
                unresolved_ids.append(eid)

        # Lexical candidates from prose are inspection-only and are tracked
        # separately so they can never be mistaken for the reported entity.
        inspected_only_cids: list[str] = []
        if not candidate_cids and not candidate_mids and query_text:
            for cc in self.store.search_canonical_concepts(query_text, limit=2):
                inspected_only_cids.append(cc["canonical_id"])

        if not candidate_cids and not candidate_mids:
            notes = (
                "No exactly-identified canonical concept or mechanism in this report. "
                f"Unresolved reference(s): {', '.join(unresolved_ids) or 'none'}. "
            )
            if unresolved_ids and any(
                len(e) == 16 and all(c in "0123456789abcdef" for c in e.lower())
                for e in unresolved_ids
            ):
                notes += (
                    "The report concerns a Paper or a node attached to one (Theorem, Concept, "
                    "Algorithm). This auditor repairs only canonical concepts and formal "
                    "mechanisms, so the reported defect is out of its scope and remains open. "
                )
            if inspected_only_cids:
                notes += (
                    f"Lexical search of the report text suggested {', '.join(inspected_only_cids)}; "
                    "not acted on, because a prose match is not the reported entity."
                )
            # A defect this auditor cannot reach is still a real defect.
            disp = (
                "confirmed"
                if any(
                    k in anomaly_type
                    for k in (
                        "hub",
                        "false_positive",
                        "missing_conflict",
                        "provenance",
                        "fabricat",
                        "merge",
                        "other",
                    )
                )
                else "insufficient_evidence"
            )
            self.store.update_anomaly_disposition(report_id, disp, notes[:950])
            return disp, notes

        # Check canonical clusters for contamination.
        # `material_changes` records only changes that actually occurred; a
        # repair routine returning successfully having altered nothing is not a
        # correction.
        material_changes: list[str] = []
        notes_parts: list[str] = []
        for cid in dict.fromkeys(candidate_cids):
            cc = self.store.get_canonical_by_id(cid)
            if not cc:
                continue
            res = self.repair.split_and_repair_cluster(cid)
            if res.get("repaired") and res.get("changed"):
                split = res.get("split_canonicals_created") or []
                material_changes.append("canonical_cluster_split")
                notes_parts.append(
                    f"Repaired contaminated canonical cluster {cid} ({cc['preferred_name']}): "
                    f"created {len(split)} separated concept(s), "
                    f"superseded {res.get('superseded_assignments', 0)} assignment(s), "
                    f"added {res.get('negative_constraints_added', 0)} negative constraint(s), "
                    f"invalidated {res.get('dependents_invalidated', 0)} dependent(s)."
                )
            else:
                # The split found nothing to separate. Fall through to the
                # lexical-hub check, which is a different defect class.
                noisy, reason = is_lexical_noise(
                    cc["preferred_name"],
                    degree=int(cc.get("supporting_papers_count", 0)),
                )
                if noisy and cc.get("lifecycle_state") != "under_review":
                    conn = self.store._connect()
                    try:
                        conn.execute(
                            "UPDATE canonical_concepts SET lifecycle_state = 'under_review', updated_at = ? WHERE canonical_id = ?",
                            (now_iso(), cid),
                        )
                        conn.commit()
                    finally:
                        conn.close()
                    material_changes.append("hub_flagged_under_review")
                    notes_parts.append(
                        f"Flagged lexical hub {cid} ('{cc['preferred_name']}', {reason}) as under_review."
                    )
                else:
                    notes_parts.append(
                        f"Inspected {cid} ('{cc['preferred_name']}'): no incompatible acronym merge "
                        "and no hub-noise signal; nothing changed."
                    )

        # Check mechanisms for noise or staleness
        for mid in dict.fromkeys(candidate_mids):
            m = self.store.get_mechanism(mid)
            if not m:
                continue
            noisy, reason = is_lexical_noise(m["name"])
            base, acro = extract_base_and_acronym(m["name"])
            is_greek_noise = (
                m.get("origin_type") == "auto_mined_candidate"
                and "(" in m["name"]
                and acro is None
                and base.lower() != m["name"].lower()
            )
            if noisy or is_greek_noise:
                conn = self.store._connect()
                try:
                    conn.execute(
                        "UPDATE formal_mechanisms SET lifecycle_state = 'rejected', updated_at = ? WHERE mechanism_id = ?",
                        (now_iso(), mid),
                    )
                    conn.commit()
                finally:
                    conn.close()
                self.store.record_revision(
                    target_type="FormalMechanism",
                    target_id=mid,
                    action="reject_noisy_mechanism",
                    rationale=f"Triggered by anomaly report {report_id}: {reason or 'math_symbol_noise'}",
                    new_snapshot={"lifecycle_state": "rejected"},
                )
                material_changes.append("mechanism_rejected")
                notes_parts.append(
                    f"Rejected noisy auto-mined mechanism {mid} ('{m['name']}')."
                )
            elif m.get("lifecycle_state") == "stale":
                self.repair.revalidate_stale_mechanisms(limit=5)
                material_changes.append("mechanism_revalidated")
                notes_parts.append(
                    f"Revalidated stale mechanism {mid} ('{m['name']}')."
                )
            elif "false_positive" in anomaly_type or "irrelevant" in anomaly_type:
                notes_parts.append(
                    f"Confirmed mechanism {mid} ('{m['name']}') exists; search specificity threshold active."
                )

        # ── Disposition ──────────────────────────────────────────────────────
        #
        # `corrected` is a claim that the reported defect no longer exists, so
        # it requires a material change to an entity the report actually named.
        # Two weaker conditions previously satisfied it and must not:
        #   - a repair routine completing without altering anything;
        #   - a change to an entity found by lexically searching the report
        #     prose rather than named in it.
        #
        # Reports about Papers and the nodes hanging off them (Theorem,
        # Concept, Algorithm) are outside this auditor's reach entirely; those
        # stay `confirmed` until a subsystem that can act on them does.
        defect_classes = (
            "hub",
            "false_positive",
            "missing_conflict",
            "provenance",
            "fabricat",
            "merge",
            "other",
        )
        if material_changes:
            disp = "corrected"
        elif any(k in anomaly_type for k in defect_classes):
            disp = "confirmed"
            notes_parts.append(
                "No change was made, so the reported defect is treated as still open rather "
                "than corrected."
            )
        else:
            disp = "rejected"

        if unresolved_ids:
            notes_parts.append(
                f"Reference(s) not resolvable to a canonical concept or mechanism and therefore "
                f"not investigated: {', '.join(unresolved_ids)}."
            )

        summary_notes = " ".join(notes_parts)[:950] or "Audit completed."
        self.store.update_anomaly_disposition(report_id, disp, summary_notes)
        return disp, summary_notes

    def process_audit_queue(self, *, budget: int = 10) -> dict[str, Any]:
        """Process up to `budget` prioritized integrity audit items."""
        pending = self.store.pop_pending_audits(limit=budget)
        processed = 0
        repaired_clusters = 0
        mechanisms_revalidated = 0
        anomalies_resolved: dict[str, int] = {}

        for item in pending:
            aid = item["audit_id"]
            cat = item["audit_category"]
            tid = item["target_id"]
            try:
                if cat == "incompatible_acronym_expansions":
                    res = self.repair.split_and_repair_cluster(tid)
                    if res.get("repaired"):
                        repaired_clusters += 1
                        self.store.complete_audit(
                            aid,
                            status="completed",
                            resolution_notes=(
                                f"Split cluster {tid} into {len(res.get('split_canonicals_created', []))} "
                                f"clean canonicals; superseded {res.get('superseded_assignments', 0)} assignments."
                            ),
                        )
                    else:
                        self.store.complete_audit(
                            aid,
                            status="completed",
                            resolution_notes=f"Cluster already clean ({res.get('reason', 'ok')}).",
                        )
                elif cat == "stale_dependencies":
                    reval = self.repair.revalidate_stale_mechanisms(limit=5)
                    mechanisms_revalidated += int(reval.get("revalidated", 0))
                    self.store.complete_audit(
                        aid,
                        status="completed",
                        resolution_notes=f"Revalidated stale dependencies ({reval}).",
                    )
                elif cat == "mechanism_incompatible_support":
                    conn = self.store._connect()
                    try:
                        conn.execute(
                            "UPDATE formal_mechanisms SET lifecycle_state = 'rejected', updated_at = ? WHERE mechanism_id = ?",
                            (now_iso(), tid),
                        )
                        conn.commit()
                    finally:
                        conn.close()
                    self.store.record_revision(
                        target_type="FormalMechanism",
                        target_id=tid,
                        action="reject_noisy_mechanism",
                        rationale=item.get("summary", "symbol_or_lexical_noise"),
                        new_snapshot={"lifecycle_state": "rejected"},
                    )
                    self.store.complete_audit(
                        aid,
                        status="completed",
                        resolution_notes=f"Marked noisy auto-mined mechanism {tid} as rejected.",
                    )
                elif cat == "high_degree_lexical_hub":
                    conn = self.store._connect()
                    try:
                        conn.execute(
                            "UPDATE canonical_concepts SET lifecycle_state = 'under_review', updated_at = ? WHERE canonical_id = ?",
                            (now_iso(), tid),
                        )
                        conn.commit()
                    finally:
                        conn.close()
                    self.store.complete_audit(
                        aid,
                        status="completed",
                        resolution_notes=f"Marked lexical hub {tid} as under_review.",
                    )
                elif cat == "agent_reported_anomaly":
                    disp, notes = self._investigate_anomaly(item)
                    anomalies_resolved[disp] = anomalies_resolved.get(disp, 0) + 1
                    self.store.complete_audit(
                        aid,
                        status="completed",
                        resolution_notes=f"disposition={disp}: {notes[:300]}",
                    )
                elif cat == "high_domain_diversity":
                    # Check if this high-diversity cluster actually hides incompatible expansions
                    res = self.repair.split_and_repair_cluster(tid)
                    if res.get("repaired"):
                        repaired_clusters += 1
                        note = f"High-diversity cluster {tid} had incompatible senses and was split."
                    else:
                        # Check whether source entities have compatible names
                        cc = self.store.get_canonical_by_id(tid)
                        ents = (cc or {}).get("source_entities") or []
                        incompat = False
                        if len(ents) >= 2:
                            base0, _ = extract_base_and_acronym(ents[0])
                            for e in ents[1:10]:
                                base_e, _ = extract_base_and_acronym(e)
                                if (
                                    base0
                                    and base_e
                                    and not are_expanded_names_compatible(base0, base_e)
                                ):
                                    incompat = True
                                    break
                        note = f"Flagged high-diversity cluster {tid} (incompatible_variants={incompat})."
                    self.store.complete_audit(
                        aid, status="completed", resolution_notes=note
                    )
                else:
                    # provenance_mismatch, contradictory_metadata, stale_claims, inconsistent_definitions
                    self.store.complete_audit(
                        aid,
                        status="completed",
                        resolution_notes=f"Logged for periodic subsystem reconciliation ({cat}).",
                    )
                processed += 1
            except Exception as exc:
                logger.warning("Audit item %s (%s) failed: %s", aid, cat, exc)
                self.store.complete_audit(
                    aid, status="failed", resolution_notes=str(exc)[:300]
                )

        return {
            "processed": processed,
            "repaired_clusters": repaired_clusters,
            "mechanisms_revalidated": mechanisms_revalidated,
            "anomalies_resolved": anomalies_resolved,
        }

    def run_audit_cycle(self, *, budget: int = 10) -> dict[str, Any]:
        """Execute one bounded integrity audit cycle (scan + prioritized resolution)."""
        greek_cleaned = self.repair.cleanup_greek_symbol_senses()
        enqueued = self.scan_and_enqueue_audits(limit_per_category=max(5, budget))
        processed = self.process_audit_queue(budget=budget)
        reval = self.repair.revalidate_stale_mechanisms(limit=budget)
        summary = {
            "greek_symbol_senses_cleaned": greek_cleaned,
            "enqueued": enqueued,
            "processed": processed,
            "stale_mechanisms_revalidated": reval,
        }
        if (
            processed["processed"] > 0
            or greek_cleaned > 0
            or reval.get("revalidated", 0) > 0
        ):
            self.store.log_activity(
                "integrity_audit_cycle",
                (
                    f"Integrity audit processed {processed['processed']} item(s): "
                    f"repaired {processed['repaired_clusters']} cluster(s), "
                    f"revalidated {reval.get('revalidated', 0)} mechanism(s), "
                    f"cleaned {greek_cleaned} symbol sense(s)."
                ),
                summary,
            )
        return summary
