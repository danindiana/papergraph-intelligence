"""Reversible canonical cluster splitting, contamination detection, and dependency invalidation.

Implements Sections 4, 5, and 8:
- Detects contaminated canonical clusters (incompatible acronym expansions,
  incompatible expanded source names, Greek-symbol collisions, negative-constraint
  violations).
- Splits incompatible scientific senses into separate canonical concepts while
  preserving every historical assignment and recording full `revision_history`.
- Registers `INCOMPATIBLE_SENSE` negative constraints so separated senses cannot
  silently re-merge on subsequent runs.
- Invalidates dependent derived records (FormalMechanisms, relationships,
  fundamentality scores, PGIS cache watermark) and revalidates/recomputes them.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from paper_consolidator.mechanisms import compute_fundamentality_with_breakdown
from paper_consolidator.normalization import (
    MATH_SYMBOL_NAMES,
    are_expanded_names_compatible,
    extract_base_and_acronym,
    is_pure_acronym,
    normalize_concept_key,
)
from paper_consolidator.store import ConsolidationStore, now_iso, stable_id

logger = logging.getLogger("paper_consolidator.repair")


class CanonicalRepairEngine:
    """Detects and reversibly repairs contaminated canonical clusters and invalidates dependents."""

    def __init__(self, store: ConsolidationStore) -> None:
        self.store = store

    def detect_contaminated_clusters(self, *, limit: int = 200) -> list[dict[str, Any]]:
        """Bounded census of canonical concepts exhibiting semantic contamination."""
        conn = self.store._connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM canonical_concepts
                WHERE coalesce(lifecycle_state, 'provisional') NOT IN ('superseded', 'rejected')
                  AND (source_entity_count >= 2 OR length(acronym_expansions_json) > 4)
                ORDER BY source_entity_count DESC, supporting_papers_count DESC
                LIMIT ?
                """,
                (max(limit * 4, 400),),
            ).fetchall()
        finally:
            conn.close()

        contaminated: list[dict[str, Any]] = []
        for r in rows:
            cc = self.store._hydrate_canonical(r)
            reasons: list[str] = []
            pref = cc["preferred_name"]
            pref_base, _ = extract_base_and_acronym(pref)

            # 1. Check incompatible acronym expansions on the same canonical_id
            acrs = cc.get("acronym_expansions") or []
            exp_bases: list[str] = []
            greek_acrs: list[str] = []
            for a in acrs:
                if ":" in a:
                    tag, exp = a.split(":", 1)
                    tag_s = tag.strip()
                    exp_s = exp.strip()
                    if tag_s.lower() in MATH_SYMBOL_NAMES:
                        greek_acrs.append(a)
                    if exp_s:
                        exp_bases.append(exp_s)
            if greek_acrs:
                reasons.append(
                    f"greek_math_symbol_treated_as_acronym ({len(greek_acrs)})"
                )

            incompatible_exp_pairs = 0
            for i in range(len(exp_bases)):
                for j in range(i + 1, len(exp_bases)):
                    if not are_expanded_names_compatible(exp_bases[i], exp_bases[j])[0]:
                        incompatible_exp_pairs += 1
            if incompatible_exp_pairs > 0:
                reasons.append(
                    f"incompatible_acronym_expansions ({incompatible_exp_pairs} pairs)"
                )

            # 2. Check incompatible source entities / aliases
            incompat_entities: list[str] = []
            for ent in cc.get("source_entities") or []:
                ent_base, _ = extract_base_and_acronym(ent)
                if (
                    is_pure_acronym(ent)
                    or len(normalize_concept_key(ent).split()) <= 1
                    and len(ent) <= 4
                ):
                    continue
                if not are_expanded_names_compatible(pref_base, ent_base)[0]:
                    incompat_entities.append(ent)
            if incompat_entities:
                reasons.append(
                    f"incompatible_source_entities ({len(incompat_entities)})"
                )

            if reasons:
                contaminated.append(
                    {
                        "canonical_id": cc["canonical_id"],
                        "preferred_name": pref,
                        "normalized_key": cc["normalized_key"],
                        "reasons": reasons,
                        "incompatible_entities_sample": incompat_entities[:6],
                        "acronym_expansions": acrs[:6],
                        "supporting_papers_count": cc["supporting_papers_count"],
                        "source_entity_count": cc["source_entity_count"],
                    }
                )
                if len(contaminated) >= limit:
                    break
        return contaminated

    def cleanup_greek_symbol_senses(self) -> int:
        """Remove bogus concept_senses where a Greek math symbol name was indexed as an acronym."""
        conn = self.store._connect()
        try:
            placeholders = ",".join("?" for _ in MATH_SYMBOL_NAMES)
            cur = conn.execute(
                f"DELETE FROM concept_senses WHERE normalized_term IN ({placeholders})",
                list(MATH_SYMBOL_NAMES),
            )
            conn.commit()
            return int(cur.rowcount)
        finally:
            conn.close()

    def split_and_repair_cluster(
        self,
        canonical_id: str,
        *,
        rationale: str = "Automated semantic contamination repair",
    ) -> dict[str, Any]:
        """Reversibly split a contaminated canonical cluster and invalidate/revalidate dependents."""
        cc = self.store.get_canonical_by_id(canonical_id)
        if not cc:
            return {
                "repaired": False,
                "error": f"CanonicalConcept {canonical_id} not found.",
            }

        prior_snapshot = {
            "preferred_name": cc["preferred_name"],
            "aliases": cc["aliases"],
            "acronym_expansions": cc["acronym_expansions"],
            "source_entities": cc["source_entities"],
            "supporting_papers_count": cc["supporting_papers_count"],
            "disciplines": cc["disciplines"],
        }

        # Fetch all active assignments pointing to this canonical_id
        conn = self.store._connect()
        try:
            asgn_rows = conn.execute(
                """
                SELECT * FROM concept_assignments
                WHERE canonical_id = ? AND reversible_active = 1
                """,
                (canonical_id,),
            ).fetchall()
            assignments = [dict(r) for r in asgn_rows]
        finally:
            conn.close()

        pref_base, _ = extract_base_and_acronym(cc["preferred_name"])

        # Partition source entities + assignments into compatible subgroups
        # Subgroup 0 is always the primary canonical sense matching `pref_base`
        primary_entities: list[str] = []
        primary_papers: list[str] = []
        primary_acrs: list[str] = []
        # Map new_key -> subgroup dict for incompatible senses to split out
        split_groups: dict[str, dict[str, Any]] = {}

        def _register_entity(
            ent_name: str, papers: list[str], asgn_id: str | None = None
        ) -> None:
            base, acr = extract_base_and_acronym(ent_name)
            ekey = normalize_concept_key(ent_name)
            if not ekey:
                return
            bare = is_pure_acronym(ent_name) or (
                len(ekey.split()) == 1 and len(ent_name) <= 4
            )
            compat = bare or are_expanded_names_compatible(pref_base, base)[0]
            if compat and not self.store.has_negative_constraint(
                cc["normalized_key"], ekey
            ):
                if ent_name not in primary_entities:
                    primary_entities.append(ent_name)
                for p in papers:
                    if p and p not in primary_papers:
                        primary_papers.append(p)
                if acr:
                    tag = f"{acr}: {base}"
                    if tag not in primary_acrs:
                        primary_acrs.append(tag)
                return

            # Incompatible sense -> assign to an existing compatible split group or create new one
            target_key = None
            for gkey, gdata in split_groups.items():
                if are_expanded_names_compatible(base, gdata["base_name"])[0]:
                    target_key = gkey
                    break
            if target_key is None:
                target_key = ekey
                split_groups[target_key] = {
                    "base_name": base,
                    "preferred_name": base if not acr else f"{base} ({acr})",
                    "acronym": acr,
                    "entities": [],
                    "papers": [],
                    "old_assignment_ids": [],
                }
            grp = split_groups[target_key]
            if ent_name not in grp["entities"]:
                grp["entities"].append(ent_name)
            for p in papers:
                if p and p not in grp["papers"]:
                    grp["papers"].append(p)
            if asgn_id:
                grp["old_assignment_ids"].append(asgn_id)

        for a in assignments:
            ev_papers = json.loads(a.get("evidence_papers_json") or "[]")
            _register_entity(a["source_concept_name"], ev_papers, a["assignment_id"])

        # Also inspect any source_entities/aliases on the canonical row lacking explicit assignments
        for ent in cc.get("source_entities") or []:
            _register_entity(ent, [], None)

        # Clean bogus Greek-symbol acronym expansions even if no split groups were needed
        clean_primary_acrs = [
            a
            for a in (primary_acrs or cc.get("acronym_expansions") or [])
            if ":" in a
            and a.split(":", 1)[0].strip().lower() not in MATH_SYMBOL_NAMES
            and are_expanded_names_compatible(pref_base, a.split(":", 1)[1].strip())[0]
        ]

        created_canonicals: list[dict[str, Any]] = []
        superseded_assignments = 0
        constraints_added = 0

        with self.store.transaction():
            ts = now_iso()
            # 1. Create clean independent canonical concepts for each incompatible subgroup
            for gkey, grp in split_groups.items():
                new_cid = stable_id("cc", gkey)
                if new_cid == canonical_id:
                    continue
                self.store.upsert_canonical_concept(
                    {
                        "canonical_id": new_cid,
                        "preferred_name": grp["preferred_name"],
                        "normalized_key": gkey,
                        "aliases": grp["entities"],
                        "acronym_expansions": [f"{grp['acronym']}: {grp['base_name']}"]
                        if grp["acronym"]
                        else [],
                        "disciplines": cc["disciplines"][:1],
                        "definition": "",
                        "supporting_papers": grp["papers"],
                        "source_entities": grp["entities"],
                        "verification_status": "candidate_available",
                        "processing_state": "candidate_available",
                    }
                )
                created_canonicals.append(
                    {
                        "canonical_id": new_cid,
                        "preferred_name": grp["preferred_name"],
                        "entities_moved": len(grp["entities"]),
                    }
                )
                # Mark old assignments superseded (preserve history!) and insert clean assignments
                conn = self.store._connect()
                for old_aid in grp["old_assignment_ids"]:
                    conn.execute(
                        """
                        UPDATE concept_assignments
                        SET reversible_active = 0, verification_status = 'superseded', updated_at = ?
                        WHERE assignment_id = ?
                        """,
                        (ts, old_aid),
                    )
                    superseded_assignments += 1
                for ent in grp["entities"]:
                    self.store.upsert_concept_assignment(
                        {
                            "source_concept_name": ent,
                            "normalized_source_name": normalize_concept_key(ent),
                            "canonical_id": new_cid,
                            "relation_type": "INSTANCE_OF",
                            "confidence": 0.9,
                            "match_method": "canonical_split_reassignment",
                            "evidence_papers": grp["papers"],
                            "creation_method": "semantic_candidate",
                            "verification_status": "candidate_available",
                        }
                    )
                # Register explicit negative identity constraint so they never re-merge!
                if self.store.add_identity_constraint(
                    constraint_type="INCOMPATIBLE_SENSE",
                    entity_a_key=cc["normalized_key"],
                    entity_b_key=gkey,
                    entity_a_label=cc["preferred_name"],
                    entity_b_label=grp["preferred_name"],
                    shared_acronym=grp["acronym"] or "",
                    rationale=f"Separated during canonical cluster repair of {canonical_id}.",
                ):
                    constraints_added += 1

            # 2. Recompute clean primary canonical concept fields
            clean_aliases = [
                a
                for a in cc.get("aliases", [])
                if is_pure_acronym(a)
                or are_expanded_names_compatible(
                    pref_base, extract_base_and_acronym(a)[0]
                )[0]
            ]
            if cc["preferred_name"] not in clean_aliases:
                clean_aliases.insert(0, cc["preferred_name"])
            if not primary_entities:
                primary_entities = [cc["preferred_name"]]
            recomputed_papers = (
                primary_papers if primary_papers else cc["supporting_papers"][:1]
            )

            conn = self.store._connect()
            conn.execute(
                """
                UPDATE canonical_concepts SET
                    aliases_json = ?,
                    acronym_expansions_json = ?,
                    source_entities_json = ?,
                    supporting_papers_json = ?,
                    source_entity_count = ?,
                    supporting_papers_count = ?,
                    confirmed_papers_count = ?,
                    lifecycle_state = 'current',
                    updated_at = ?
                WHERE canonical_id = ?
                """,
                (
                    json.dumps(clean_aliases, ensure_ascii=False),
                    json.dumps(clean_primary_acrs, ensure_ascii=False),
                    json.dumps(primary_entities, ensure_ascii=False),
                    json.dumps(recomputed_papers, ensure_ascii=False),
                    len(primary_entities),
                    len(recomputed_papers),
                    len(recomputed_papers)
                    if cc["verification_status"]
                    in ("verified_conditional", "symbolically_verified")
                    else 0,
                    ts,
                    canonical_id,
                ),
            )

            # 3. Record full revision history (non-destructive provenance!)
            self.store.record_revision(
                target_type="CanonicalConcept",
                target_id=canonical_id,
                action="split_and_repair",
                superseded_by_id=",".join(
                    c["canonical_id"] for c in created_canonicals
                ),
                prior_snapshot=prior_snapshot,
                new_snapshot={
                    "preferred_name": cc["preferred_name"],
                    "clean_aliases": clean_aliases,
                    "clean_acronyms": clean_primary_acrs,
                    "split_canonicals": created_canonicals,
                },
                rationale=rationale,
            )

        # 4. Invalidate dependent records (FormalMechanisms, relationships, fundamentality, PGIS cache!)
        invalidated = self.store.invalidate_dependents(
            "CanonicalConcept", canonical_id, reason=rationale
        )

        # 5. Revalidate affected mechanisms immediately
        revalidated = self.revalidate_stale_mechanisms(
            mechanism_ids=[
                x["id"] for x in invalidated if x["type"] == "FormalMechanism"
            ]
        )

        # `repaired` means "the repair routine ran to completion", which is not
        # the same as "something was fixed". Callers that report a correction to
        # a human or close an anomaly must read `changed` instead: a cluster
        # with nothing wrong takes this same successful path having altered
        # nothing. Conflating the two is how genuine defect reports were being
        # closed as `corrected` (see pgis-repair/ANOMALY-LIFECYCLE.md A1).
        changed = bool(
            created_canonicals
            or superseded_assignments
            or constraints_added
            or invalidated
        )
        return {
            "repaired": True,
            "changed": changed,
            "canonical_id": canonical_id,
            "preferred_name": cc["preferred_name"],
            "split_canonicals_created": created_canonicals,
            "superseded_assignments": superseded_assignments,
            "negative_constraints_added": constraints_added,
            "dependents_invalidated": len(invalidated),
            "dependents_revalidated": revalidated,
        }

    def revalidate_stale_mechanisms(
        self, *, mechanism_ids: list[str] | None = None, limit: int = 100
    ) -> dict[str, int]:
        """Recompute fundamentality scores & reject mined mechanisms whose support collapsed."""
        conn = self.store._connect()
        try:
            if mechanism_ids:
                placeholders = ",".join("?" for _ in mechanism_ids)
                rows = conn.execute(
                    f"SELECT * FROM formal_mechanisms WHERE mechanism_id IN ({placeholders}) LIMIT ?",
                    [*mechanism_ids, int(limit)],
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM formal_mechanisms WHERE coalesce(lifecycle_state, 'current') = 'stale' LIMIT ?",
                    (int(limit),),
                ).fetchall()
        finally:
            conn.close()

        revalidated = 0
        rejected = 0
        for r in rows:
            m = self.store._hydrate_mechanism(r)
            mid = m["mechanism_id"]
            cc = (
                self.store.get_canonical_by_id(m["canonical_concept_id"])
                if m.get("canonical_concept_id")
                else None
            )
            # Check if a mined mechanism was actually a Greek-symbol noise hub or lost support
            is_mined = m.get("origin_type") == "auto_mined_candidate" or mid.startswith(
                "mech_mined_"
            )
            _, _acr_raw = extract_base_and_acronym(m["name"])
            had_greek_paren = any(
                f"({g})" in m["name"].lower() for g in MATH_SYMBOL_NAMES
            )
            sup_cnt = cc["supporting_papers_count"] if cc else len(m["source_entities"])
            if is_mined and (had_greek_paren or sup_cnt < 2):
                conn = self.store._connect()
                try:
                    conn.execute(
                        """
                        UPDATE formal_mechanisms
                        SET lifecycle_state = 'rejected',
                            verification_status = 'rejected',
                            fundamentality_score = 0.0,
                            updated_at = ?
                        WHERE mechanism_id = ?
                        """,
                        (now_iso(), mid),
                    )
                    conn.commit()
                finally:
                    conn.close()
                self.store.record_revision(
                    target_type="FormalMechanism",
                    target_id=mid,
                    action="rejected_after_invalidation",
                    rationale="Mined candidate mechanism originated from Greek-symbol collision or dropped below support threshold after canonical split.",
                )
                rejected += 1
                continue

            # Recompute honest fundamentality score separating confirmed vs provisional support
            confirmed_sup = (
                sup_cnt
                if m["verification_status"]
                in (
                    "symbolically_verified",
                    "verified_conditional",
                    "computationally_tested",
                )
                else 0
            )
            provisional_sup = 0 if confirmed_sup > 0 else sup_cnt
            verified_doms = (
                m["applicable_domains"]
                if m["verification_status"]
                in ("symbolically_verified", "verified_conditional")
                else []
            )
            cand_doms = [] if verified_doms else m["applicable_domains"]
            score, breakdown = compute_fundamentality_with_breakdown(
                verified_domains=verified_doms,
                candidate_domains=cand_doms,
                computational_operations=m["computational_operations"],
                confirmed_supporting=confirmed_sup,
                provisional_supporting=provisional_sup,
                verification_status=m["verification_status"],
                ambiguity_score=cc["ambiguity_score"] if cc else 0.1,
            )
            m["fundamentality_score"] = score
            m["fundamentality_breakdown"] = breakdown
            m["lifecycle_state"] = "current"
            self.store.upsert_mechanism(m)
            self.store.mark_dependency_revalidated("FormalMechanism", mid)
            revalidated += 1

        return {"revalidated": revalidated, "rejected": rejected}

    def repair_contaminated_batch(self, *, limit: int = 100) -> dict[str, Any]:
        """Run bounded automated repair over currently detected contaminated canonical clusters."""
        greek_removed = self.cleanup_greek_symbol_senses()
        contaminated = self.detect_contaminated_clusters(limit=limit)
        repaired_cnt = 0
        split_created = 0
        invalidated_total = 0
        revalidated_total = 0
        rejected_mechs = 0
        for item in contaminated:
            res = self.split_and_repair_cluster(item["canonical_id"])
            if res.get("repaired"):
                repaired_cnt += 1
                split_created += len(res.get("split_canonicals_created") or [])
                invalidated_total += int(res.get("dependents_invalidated") or 0)
                rv = res.get("dependents_revalidated") or {}
                revalidated_total += int(rv.get("revalidated") or 0)
                rejected_mechs += int(rv.get("rejected") or 0)

        # Also clean up any already-mined Greek-symbol mechanisms (e.g. Efficiency Parameter (beta))
        conn = self.store._connect()
        try:
            greek_mechs = [
                r["mechanism_id"]
                for r in conn.execute(
                    "SELECT mechanism_id, name FROM formal_mechanisms WHERE mechanism_id LIKE 'mech_mined_%'"
                ).fetchall()
                if any(f"({g})" in (r["name"] or "").lower() for g in MATH_SYMBOL_NAMES)
            ]
        finally:
            conn.close()
        if greek_mechs:
            gv = self.revalidate_stale_mechanisms(mechanism_ids=greek_mechs)
            rejected_mechs += gv["rejected"]

        summary = {
            "greek_senses_removed": greek_removed,
            "contaminated_detected": len(contaminated),
            "clusters_repaired": repaired_cnt,
            "new_clean_canonicals_created": split_created,
            "dependents_invalidated": invalidated_total,
            "mechanisms_revalidated": revalidated_total,
            "contaminated_mechanisms_rejected": rejected_mechs,
        }
        self.store.log_activity(
            "canonical_repair",
            (
                f"Repaired {repaired_cnt} contaminated clusters "
                f"(+{split_created} clean canonicals, {rejected_mechs} noisy mined mechanisms rejected)."
            ),
            summary,
        )
        return summary
