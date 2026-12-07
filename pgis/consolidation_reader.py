"""Read-only adapter over the Paper Consolidator derived store (G_2, G_3, G_4) for PGIS.

Accesses `consolidation.db` strictly in SQLite `mode=ro` during retrieval so
PGIS remains strictly read-only for external agents while seamlessly exploiting
canonical concepts, disambiguated senses, formal mechanisms, verified symbolic
equivalences, epistemic classifications, and repaired provenance records.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from paper_consolidator.mechanisms import MechanismEngine
from paper_consolidator.normalization import normalize_concept_key
from paper_consolidator.resolver import EntityResolver
from paper_consolidator.store import CONFLICT_REL_TYPES, ConsolidationStore


class ConsolidationReader:
    """Strictly read-only facade over `consolidation.db` with graceful empty fallback."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._store = ConsolidationStore(self.db_path, read_only=True)
        self._resolver = EntityResolver(self._store)
        self._mechanisms = MechanismEngine(self._store)

    def available(self) -> bool:
        return self._store.available()

    def get_coverage_stats(
        self, *, total_source_papers: int | None = None
    ) -> dict[str, Any]:
        if not self.available():
            return {
                "available": False,
                "note": "Consolidation store not yet initialized; run `paper_consolidator` to populate G_2/G_3/G_4 layers.",
            }
        try:
            return self._store.get_coverage_stats(
                total_source_papers=total_source_papers
            )
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def inspect_unresolved(self, limit: int = 25) -> dict[str, Any]:
        if not self.available():
            return {
                "available": False,
                "candidate_duplicates": [],
                "ambiguous_terms": [],
                "equivalences": [],
            }
        try:
            data = self._store.inspect_unresolved(limit=limit)
            data["available"] = True
            return data
        except Exception as exc:
            return {"available": False, "error": str(exc)}

    def resolve_concept(self, term: str, *, context: str = "") -> dict[str, Any]:
        if not self.available():
            return {
                "query": term,
                "available": False,
                "ambiguous": False,
                "resolution_status": "consolidation_layer_unavailable",
                "senses": [],
                "canonical_matches": [],
                "note": "Consolidation layer is not yet populated; falling back to legacy G_1 concepts.",
            }
        try:
            res = self._resolver.resolve_query_term(term, context=context)
            res["available"] = True
            return res
        except Exception as exc:
            return {
                "query": term,
                "available": False,
                "error": str(exc),
                "senses": [],
                "canonical_matches": [],
            }

    def search_canonical_concepts(
        self, query: str, limit: int = 10
    ) -> list[dict[str, Any]]:
        if not self.available():
            return []
        try:
            return self._store.search_canonical_concepts(query, limit=limit)
        except Exception:
            return []

    def get_assignments_for_source(self, source_name: str) -> list[dict[str, Any]]:
        if not self.available():
            return []
        try:
            return self._store.get_assignments_for_source(source_name)
        except Exception:
            return []

    def search_mechanisms(
        self,
        query: str,
        limit: int = 10,
        *,
        min_score: float = 0.85,
        exclude_stale: bool = False,
    ) -> list[dict[str, Any]]:
        if not self.available():
            return []
        try:
            mechs = self._store.search_mechanisms(
                query, limit=limit * 2 if exclude_stale else limit, min_score=min_score
            )
            if exclude_stale:
                mechs = [
                    m
                    for m in mechs
                    if m.get("lifecycle_state", "current") not in ("stale", "rejected", "superseded")
                ][:limit]
            return mechs
        except Exception:
            return []

    def get_mechanism(self, mechanism_id_or_name: str) -> dict[str, Any] | None:
        if not self.available():
            return None
        try:
            mech = self._store.get_mechanism(mechanism_id_or_name)
            if not mech:
                return None
            mech["normalized_expressions"] = self._store.get_expressions_for_mechanism(
                mech["mechanism_id"]
            )
            mech["relationships"] = self._store.get_relationships(
                entity_id=mech["mechanism_id"], limit=25
            )
            if mech.get("canonical_concept_id"):
                mech["canonical_concept"] = self._store.get_canonical_by_id(
                    mech["canonical_concept_id"]
                )
            return mech
        except Exception:
            return None

    def find_equivalences(
        self,
        query: str,
        *,
        include_candidates: bool = True,
        limit: int = 15,
    ) -> dict[str, Any]:
        if not self.available():
            return {
                "query": query,
                "available": False,
                "equivalences": [],
                "note": "Consolidation layer unavailable.",
            }
        eq_types = [
            "MATHEMATICALLY_EQUIVALENT_TO",
            "FUNCTIONALLY_EQUIVALENT_TO",
            "STRUCTURALLY_ANALOGOUS_TO",
            "SPECIAL_CASE_OF",
            "GENERALIZES",
            "APPROXIMATES_UNDER",
        ]
        mechs = self._store.search_mechanisms(query, limit=6)
        rels_by_id: dict[str, dict[str, Any]] = {}
        for m in mechs:
            for r in self._store.get_relationships(
                entity_id=m["mechanism_id"], rel_types=eq_types, limit=limit
            ):
                rels_by_id[r["rel_id"]] = r

        # Also scan all equivalence edges if query mentions either endpoint name
        ql = (query or "").strip().lower()
        all_mechs = {
            m["mechanism_id"]: m for m in self._store.search_mechanisms("", limit=100)
        }
        for r in self._store.get_relationships(rel_types=eq_types, limit=50):
            src_m = all_mechs.get(r["source_id"])
            tgt_m = all_mechs.get(r["target_id"])
            blob = " ".join(
                [
                    src_m["name"] if src_m else r["source_id"],
                    tgt_m["name"] if tgt_m else r["target_id"],
                    r.get("derivation", ""),
                ]
            ).lower()
            if not ql or any(tok in blob for tok in ql.split() if len(tok) >= 2):
                rels_by_id[r["rel_id"]] = r

        items = []
        for r in rels_by_id.values():
            is_verified = r["creation_method"] in (
                "symbolically_verified",
                "computationally_tested",
                "human_reviewed",
            )
            if not include_candidates and not is_verified:
                continue
            src_m = all_mechs.get(r["source_id"])
            tgt_m = all_mechs.get(r["target_id"])
            items.append(
                {
                    **r,
                    "source_name": src_m["name"] if src_m else r["source_id"],
                    "target_name": tgt_m["name"] if tgt_m else r["target_id"],
                    "is_verified": is_verified,
                }
            )
        items.sort(
            key=lambda x: (
                x["is_verified"],
                x["rel_type"] == "MATHEMATICALLY_EQUIVALENT_TO",
            ),
            reverse=True,
        )
        return {
            "query": query,
            "available": True,
            "count": len(items[:limit]),
            "equivalences": items[:limit],
            "epistemic_note": (
                "Equivalences strictly distinguish `symbolically_verified` (deterministic SymPy proof "
                "under stated parameter mapping and assumptions) from `STRUCTURALLY_ANALOGOUS_TO`, "
                "`semantic_candidate`, and `llm_proposed`."
            ),
        }

    def find_mechanism_bridge(self, source: str, target: str) -> list[dict[str, Any]]:
        """Check if two terms connect via consolidated formal mechanisms or G_4 relationships."""
        if not self.available():
            return []
        src_mechs = self._store.search_mechanisms(source, limit=4)
        tgt_mechs = self._store.search_mechanisms(target, limit=4)
        src_ids = {m["mechanism_id"] for m in src_mechs}
        tgt_ids = {m["mechanism_id"] for m in tgt_mechs}
        if not src_ids or not tgt_ids:
            return []

        all_mechs = {m["mechanism_id"]: m for m in src_mechs + tgt_mechs}
        bridges: list[dict[str, Any]] = []
        for sid in src_ids:
            for r in self._store.get_relationships(entity_id=sid, limit=30):
                other = r["target_id"] if r["source_id"] == sid else r["source_id"]
                if other in tgt_ids:
                    sm = all_mechs.get(r["source_id"])
                    tm = all_mechs.get(r["target_id"])
                    bridges.append(
                        {
                            "kind": "consolidated_mechanism_relationship",
                            "rel_type": r["rel_type"],
                            "hops": 1,
                            "edge_provenance": r["creation_method"],
                            "verification_status": r["verification_status"],
                            "verification_method": r["verification_method"],
                            "variable_mapping": r["variable_mapping"],
                            "parameter_mapping": r["parameter_mapping"],
                            "conditions": r["conditions"],
                            "preserved_invariants": r["preserved_invariants"],
                            "failure_conditions": r["failure_conditions"],
                            "derivation": r["derivation"],
                            "path": [
                                {
                                    "label": "FormalMechanism",
                                    "mechanism_id": r["source_id"],
                                    "name": sm["name"] if sm else r["source_id"],
                                },
                                {
                                    "rel": r["rel_type"],
                                    "verification_status": r["verification_status"],
                                },
                                {
                                    "label": "FormalMechanism",
                                    "mechanism_id": r["target_id"],
                                    "name": tm["name"] if tm else r["target_id"],
                                },
                            ],
                        }
                    )
        return bridges

    def find_compositions(self, goal: str, *, limit: int = 8) -> dict[str, Any]:
        if not self.available():
            return {
                "goal": goal,
                "available": False,
                "formal_compositions": [],
                "heuristic_suggestions": [],
                "coverage_note": "Consolidation layer unavailable.",
            }
        res = self._mechanisms.find_compositions(goal, limit=limit)
        res["available"] = True
        return res

    def get_provenance_record(self, identifier: str) -> dict[str, Any] | None:
        if not self.available():
            return None
        try:
            return self._store.get_provenance(identifier)
        except Exception:
            return None

    def get_checkpoint(self, paper_hash: str) -> dict[str, Any] | None:
        if not self.available():
            return None
        try:
            return self._store.get_checkpoint(paper_hash)
        except Exception:
            return None

    def get_epistemic_for_entities(
        self, entity_names: list[str]
    ) -> dict[str, dict[str, Any]]:
        if not self.available() or not entity_names:
            return {}
        try:
            return self._store.get_epistemic_for_entities(entity_names)
        except Exception:
            return {}

    def search_claims(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        if not self.available():
            return []
        try:
            return self._store.search_claims(query, limit=limit)
        except Exception:
            return []

    def list_identity_constraints(
        self, term: str = "", limit: int = 25
    ) -> list[dict[str, Any]]:
        if not self.available():
            return []
        try:
            return self._store.list_identity_constraints(
                term=term or None, active_only=True, limit=limit
            )
        except Exception:
            return []

    def list_anomaly_reports(
        self, status: str | None = None, limit: int = 25
    ) -> list[dict[str, Any]]:
        if not self.available():
            return []
        try:
            return self._store.list_anomaly_reports(disposition=status, limit=limit)
        except Exception:
            return []

    def get_counterevidence_relationships(
        self, topic: str, limit: int = 10
    ) -> list[dict[str, Any]]:
        if not self.available():
            return []
        neg_types = sorted(
            CONFLICT_REL_TYPES
            | {"INCOMPATIBLE_WITH", "VIOLATES_INVARIANT"}
        )
        rels = self._store.get_relationships(rel_types=neg_types, limit=80)
        tokens = [t for t in normalize_concept_key(topic).split() if len(t) >= 2]
        out = []
        for r in rels:
            if r.get("lifecycle_state") in ("rejected", "superseded"):
                continue
            blob = (
                f"{r['source_id']} {r['target_id']} {r.get('derivation', '')} "
                f"{' '.join(r.get('conditions') or [])} {' '.join(r.get('failure_conditions') or [])}"
            ).lower()
            if not tokens or any(t in blob for t in tokens):
                out.append(r)
        return out[:limit]
