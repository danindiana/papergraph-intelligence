"""Read-only adapter over the Paper Consolidator derived store (G_2, G_3, G_4) for PGIS.

Accesses `consolidation.db` strictly in SQLite `mode=ro` during retrieval so
PGIS remains strictly read-only for external agents while seamlessly exploiting
canonical concepts, disambiguated senses, formal mechanisms, verified symbolic
equivalences, epistemic classifications, and repaired provenance records.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from paper_consolidator.mechanisms import MechanismEngine
from paper_consolidator.normalization import normalize_concept_key
from paper_consolidator.resolver import EntityResolver
from paper_consolidator.store import CONFLICT_REL_TYPES, ConsolidationStore

# Generic performance / framing words that must NOT independently match unrelated
# scientific conflicts (e.g., "GNN scaling" matching "scaling" inside a Differential Privacy paper).
_CONFLICT_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "into",
        "over",
        "under",
        "that",
        "this",
        "can",
        "does",
        "do",
        "are",
        "is",
        "in",
        "on",
        "to",
        "by",
        "as",
        "at",
        "or",
        "an",
        "scale",
        "scaling",
        "scales",
        "scaled",
        "efficient",
        "efficiently",
        "efficiency",
        "large",
        "small",
        "fast",
        "slow",
        "billion",
        "million",
        "massive",
        "huge",
        "performance",
        "training",
        "inference",
        "accuracy",
        "latency",
        "memory",
        "speed",
        "model",
        "models",
        "method",
        "methods",
        "approach",
        "approaches",
        "system",
        "systems",
        "network",
        "networks",
        "neural",
        "learning",
        "deep",
        "machine",
        "data",
        "dataset",
        "based",
        "improve",
        "improves",
        "improved",
        "degrade",
        "degrades",
        "better",
        "worse",
        "high",
        "low",
        "edge",
        "edges",
        "node",
        "nodes",
        "layer",
        "layers",
        "problem",
        "study",
        "analysis",
        "framework",
        "algorithm",
        "algorithms",
        "paper",
        "result",
        "results",
        "limitation",
        "limitations",
        "failure",
        "fails",
        "fail",
        "bound",
        "bounds",
        "tradeoff",
    }
)

# Well-known abbreviation <-> expanded phrase equivalents for conflict subject anchoring
_SUBJECT_SYNONYMS: dict[str, tuple[str, ...]] = {
    "gnn": ("graph neural network", "graph neural networks", "gnn", "gnns"),
    "graph neural network": (
        "gnn",
        "gnns",
        "graph neural network",
        "graph neural networks",
    ),
    "bnn": ("binarized neural network", "binary neural network", "bnn"),
    "snn": ("spiking neural network", "spike neural network", "snn"),
    "ddm": ("drift diffusion", "drift-diffusion", "ddm"),
    "ddpm": ("denoising diffusion", "generative diffusion", "ddpm"),
    "rl": ("reinforcement learning",),
    "rlhf": ("reinforcement learning from human feedback", "reward model", "rlhf"),
    "llm": ("large language model", "llm", "llms"),
    "nerf": ("neural radiance field", "nerf"),
    "dp": ("differential privacy",),
}


def classify_relationship_epistemic_category(rel: dict[str, Any]) -> str:
    """Explicitly separate the 7 Section-4 epistemic categories so verified mathematical
    properties are never conflated with empirical contradictions or unverified extractions.
    """
    cm = (rel.get("creation_method") or "").lower()
    rt = (rel.get("rel_type") or "").upper()
    if cm == "symbolically_verified":
        return "symbolically_verified_property"
    if cm == "computationally_tested":
        return "computationally_tested_property"
    if cm == "human_reviewed":
        return "source_supported_relationship"
    if cm == "author_stated":
        return "author_stated_relationship"
    if rt == "EMPIRICALLY_DISAGREES_WITH":
        return "empirical_disagreement"
    if rt == "UNRESOLVED_TENSION":
        return "unresolved_scientific_tension"
    return "automatically_extracted_candidate"


def _word_hit(text: str, phrase: str) -> bool:
    if not text or not phrase:
        return False
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", text))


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

    def get_canonicals_by_ids(
        self, canonical_ids: list[str]
    ) -> dict[str, dict[str, Any]]:
        if not self.available() or not canonical_ids:
            return {}
        try:
            return self._store.get_canonicals_by_ids(canonical_ids)
        except Exception:
            return {}

    @staticmethod
    def authoritative_canonical_pointer(cc: dict[str, Any]) -> dict[str, Any]:
        """Single uniform canonical representation hydrated from consolidation_store."""
        return {
            "canonical_id": cc["canonical_id"],
            "preferred_name": cc["preferred_name"],
            "revision_id": cc["revision_id"],
            "verification_status": cc["verification_status"],
            "lifecycle_state": cc["lifecycle_state"],
            "is_active": cc["is_active"],
            "supporting_papers_count": cc["supporting_papers_count"],
            "disciplines": cc["disciplines"],
            "authoritative_source": "consolidation_store",
        }

    def reconcile_response_canonicals(
        self,
        *,
        canonical_matches: list[dict[str, Any]] | None = None,
        senses: list[dict[str, Any]] | None = None,
        concept_items: list[dict[str, Any]] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Atomically hydrate all canonical entity references inside one response from ONE
        snapshot of `canonical_concepts` so repeated canonical_ids can NEVER disagree.
        """
        cids: set[str] = set()
        for m in canonical_matches or []:
            if m.get("canonical_id"):
                cids.add(m["canonical_id"])
        for s in senses or []:
            if s.get("canonical_id"):
                cids.add(s["canonical_id"])
        for it in concept_items or []:
            cc = it.get("canonical_concept")
            if isinstance(cc, dict) and cc.get("canonical_id"):
                cids.add(cc["canonical_id"])
        if not cids:
            return {}

        auth_map = self.get_canonicals_by_ids(list(cids))
        for m in canonical_matches or []:
            cid = m.get("canonical_id")
            if cid and cid in auth_map:
                a = auth_map[cid]
                m["preferred_name"] = a["preferred_name"]
                m["revision_id"] = a["revision_id"]
                m["verification_status"] = a["verification_status"]
                m["lifecycle_state"] = a["lifecycle_state"]
                m["is_active"] = a["is_active"]
                m["supporting_papers_count"] = a["supporting_papers_count"]
                m["authoritative_source"] = "consolidation_store"

        for s in senses or []:
            cid = s.get("canonical_id")
            if cid and cid in auth_map:
                a = auth_map[cid]
                s["preferred_name"] = a["preferred_name"]
                s["revision_id"] = a["revision_id"]
                s["verification_status"] = a["verification_status"]
                s["lifecycle_state"] = a["lifecycle_state"]
                s["is_active"] = a["is_active"]
                s["supporting_papers_count"] = a["supporting_papers_count"]
                s["authoritative_source"] = "consolidation_store"

        for it in concept_items or []:
            cc = it.get("canonical_concept")
            if isinstance(cc, dict):
                cid = cc.get("canonical_id")
                if cid and cid in auth_map:
                    a = auth_map[cid]
                    cc["preferred_name"] = a["preferred_name"]
                    cc["revision_id"] = a["revision_id"]
                    cc["verification_status"] = a["verification_status"]
                    cc["lifecycle_state"] = a["lifecycle_state"]
                    cc["is_active"] = a["is_active"]
                    cc["supporting_papers_count"] = a["supporting_papers_count"]
                    cc["authoritative_source"] = "consolidation_store"
        return auth_map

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
                    if m.get("lifecycle_state", "current")
                    not in ("stale", "rejected", "superseded")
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

    # ── Exact-identity lookups (§7) ──────────────────────────────────────────
    #
    # These never fall back to lexical or semantic matching. A miss returns
    # None so the caller can report NOT_FOUND rather than a confident guess.

    def get_canonical_by_id(self, canonical_id: str) -> dict[str, Any] | None:
        if not self.available() or not canonical_id:
            return None
        try:
            return self._store.get_canonical_by_id(canonical_id)
        except Exception:
            return None

    def get_claim_by_id(self, claim_id: str) -> dict[str, Any] | None:
        if not self.available() or not claim_id:
            return None
        try:
            return (self._store.get_claims_by_ids([claim_id]) or {}).get(claim_id)
        except Exception:
            return None

    def get_row_by_id(
        self, table: str, id_column: str, identifier: str
    ) -> dict[str, Any] | None:
        """Exact single-row lookup for namespaces without a dedicated store method.

        `table` and `id_column` are never caller-supplied — they come from the
        fixed namespace dispatch table in `pgis.retrieval`.
        """
        if not self.available() or not identifier:
            return None
        try:
            return self._store.get_row_by_id(table, id_column, identifier)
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

    def get_counterevidence_relationships_detailed(
        self, topic: str, *, limit: int = 10, forensic_mode: bool = False
    ) -> dict[str, Any]:
        """Subject-anchored, precision-ranked G_4 conflict & applicability-limit retrieval.

        Separates scientific relationship validity, query relevance, canonical/mechanism
        identity, applicability conditions, and epistemic category. Prefers clean abstention
        over returning irrelevant substring matches (e.g. DP/NeRF conflicts for GNN queries).
        """
        if not self.available():
            return {
                "direct_conflicts": [],
                "loosely_related": [],
                "abstained": True,
                "abstention_note": "Consolidation layer unavailable.",
                "query_anchors": {},
            }

        neg_types = sorted(
            CONFLICT_REL_TYPES | {"INCOMPATIBLE_WITH", "VIOLATES_INVARIANT"}
        )
        rels = self._store.get_relationships(rel_types=neg_types, limit=500)
        if not rels:
            return {
                "direct_conflicts": [],
                "loosely_related": [],
                "abstained": True,
                "abstention_note": "No G_4 conflict or applicability-limit edges are currently indexed.",
                "query_anchors": {},
            }

        # 1. Resolve scientific query anchors (canonical concepts, mechanisms, domain phrases)
        norm_topic = normalize_concept_key(topic)
        raw_tokens = list(
            dict.fromkeys(
                t for t in re.findall(r"[a-z0-9]+", norm_topic) if len(t) >= 2
            )
        )
        specific_tokens = [
            t for t in raw_tokens if t not in _CONFLICT_STOPWORDS and len(t) >= 2
        ]

        resolved = self.resolve_concept(topic)
        anchor_cids: set[str] = set()
        for m in resolved.get("canonical_matches") or []:
            nm = normalize_concept_key(m.get("preferred_name", ""))
            if m.get("canonical_id") and (
                (len(nm) >= 3 and _word_hit(norm_topic, nm))
                or any(_word_hit(nm, st) for st in specific_tokens)
            ):
                anchor_cids.add(m["canonical_id"])
        for s in resolved.get("senses") or []:
            nm = normalize_concept_key(s.get("preferred_name", ""))
            if s.get("canonical_id") and (
                (len(nm) >= 3 and _word_hit(norm_topic, nm))
                or any(_word_hit(nm, st) for st in specific_tokens)
            ):
                anchor_cids.add(s["canonical_id"])

        raw_anchor_mechs = self.search_mechanisms(topic, limit=5, min_score=1.4)
        # Only anchor to a FormalMechanism if it directly matches the query's specific scientific terms
        anchor_mechs = [
            m
            for m in raw_anchor_mechs
            if m.get("relevance_match_kind") == "direct_mechanism_match"
            and any(
                _word_hit(
                    normalize_concept_key(
                        m["name"] + " " + " ".join(m.get("aliases") or [])
                    ),
                    st,
                )
                for st in (specific_tokens or raw_tokens)
            )
        ]
        anchor_mids = {m["mechanism_id"] for m in anchor_mechs}

        # Build domain phrase anchors (including explicit synonym expansions like GNN <-> graph neural network)
        phrase_anchors: set[str] = set()
        if len(norm_topic) >= 3 and norm_topic not in _CONFLICT_STOPWORDS:
            phrase_anchors.add(norm_topic)
        for key, syns in _SUBJECT_SYNONYMS.items():
            if _word_hit(norm_topic, key):
                phrase_anchors.update(syns)
        for m in anchor_mechs:
            nm = normalize_concept_key(m["name"])
            if len(nm) >= 4:
                phrase_anchors.add(nm)
            for al in m.get("aliases") or []:
                nal = normalize_concept_key(al)
                if len(nal) >= 3:
                    phrase_anchors.add(nal)
        # Add 2-gram and 3-gram phrases from topic that contain at least one specific token
        tok_seq = [t for t in re.findall(r"[a-z0-9]+", norm_topic) if len(t) >= 2]
        for n in (2, 3):
            for i in range(len(tok_seq) - n + 1):
                gram = tok_seq[i : i + n]
                if any(t in specific_tokens for t in gram):
                    phrase_anchors.add(" ".join(gram))

        # 2. Batch-hydrate referenced ScientificClaims and FormalMechanisms
        claim_ids = [
            r["source_id"]
            for r in rels
            if str(r.get("source_id", "")).startswith("clm_")
        ] + [
            r["target_id"]
            for r in rels
            if str(r.get("target_id", "")).startswith("clm_")
        ]
        claims_map = self._store.get_claims_by_ids(claim_ids)
        all_mechs_map = {
            m["mechanism_id"]: m for m in self._store.search_mechanisms("", limit=200)
        }

        direct: list[dict[str, Any]] = []
        loose: list[dict[str, Any]] = []

        for r in rels:
            if r.get("lifecycle_state") in ("rejected", "superseded"):
                continue
            sid = str(r.get("source_id") or "")
            tid = str(r.get("target_id") or "")
            src_claim = claims_map.get(sid)
            tgt_claim = claims_map.get(tid)
            src_mech = all_mechs_map.get(sid)
            tgt_mech = all_mechs_map.get(tid)

            # Extract structured scientific subject(s) of this relationship
            subject_parts: list[str] = []
            matched_entities: list[str] = []
            if src_claim and src_claim.get("subject"):
                subject_parts.append(src_claim["subject"])
            if tgt_claim and tgt_claim.get("subject"):
                subject_parts.append(tgt_claim["subject"])
            if src_mech:
                subject_parts.append(src_mech["name"])
                subject_parts.extend(src_mech.get("aliases") or [])
            if tgt_mech:
                subject_parts.append(tgt_mech["name"])
                subject_parts.extend(tgt_mech.get("aliases") or [])
            if tid.startswith("subj:"):
                subject_parts.append(tid[5:])
            subject_blob = " ".join(
                normalize_concept_key(p) for p in subject_parts if p
            ).strip()

            body_blob = normalize_concept_key(
                " ".join(
                    [
                        r.get("derivation", ""),
                        " ".join(r.get("conditions") or []),
                        " ".join(r.get("failure_conditions") or []),
                        (src_claim.get("object_outcome", "") if src_claim else ""),
                        (tgt_claim.get("object_outcome", "") if tgt_claim else ""),
                    ]
                )
            )

            score = 0.0
            signals: list[str] = []
            subject_matched = False

            # Signal A: Direct CanonicalConcept or FormalMechanism ID match
            if sid in anchor_mids or tid in anchor_mids:
                score += 4.5
                subject_matched = True
                if sid in anchor_mids and src_mech:
                    matched_entities.append(f"FormalMechanism:{src_mech['name']}")
                if tid in anchor_mids and tgt_mech:
                    matched_entities.append(f"FormalMechanism:{tgt_mech['name']}")
                signals.append("mechanism_id_match")
            if sid in anchor_cids or tid in anchor_cids:
                score += 4.0
                subject_matched = True
                matched_entities.append(
                    f"CanonicalConcept:{sid if sid in anchor_cids else tid}"
                )
                signals.append("canonical_id_match")

            # Signal B: Exact domain phrase / synonym match inside structured subject
            for phr in phrase_anchors:
                if len(phr) >= 3 and _word_hit(subject_blob, phr):
                    score += 3.5 if len(phr) >= 5 else 2.8
                    subject_matched = True
                    signals.append(f"subject_phrase:{phr}")
                    if subject_parts:
                        matched_entities.append(f"Subject:{subject_parts[0]}")
                    break

            # Signal C: Specific (non-stopword) token matches inside structured subject
            subj_tok_hits = [t for t in specific_tokens if _word_hit(subject_blob, t)]
            if subj_tok_hits:
                score += min(3.6, 1.8 * len(subj_tok_hits))
                subject_matched = True
                signals.append(f"subject_tokens:{','.join(subj_tok_hits[:4])}")
                if (
                    subject_parts
                    and f"Subject:{subject_parts[0]}" not in matched_entities
                ):
                    matched_entities.append(f"Subject:{subject_parts[0]}")

            # Signal D: Body/derivation match ONLY (strictly down-weighted when subject is unrelated!)
            body_phr_hits = [
                phr
                for phr in phrase_anchors
                if len(phr) >= 4 and _word_hit(body_blob, phr)
            ]
            body_tok_hits = [t for t in specific_tokens if _word_hit(body_blob, t)]
            if body_phr_hits:
                score += 1.6 if subject_matched else 1.2
                signals.append(f"body_phrase:{body_phr_hits[0]}")
            elif body_tok_hits:
                if subject_matched:
                    score += min(1.0, 0.5 * len(body_tok_hits))
                    signals.append(f"body_tokens:{','.join(body_tok_hits[:3])}")
                elif forensic_mode and len(body_tok_hits) >= max(
                    1, min(2, len(specific_tokens))
                ):
                    score += 0.9
                    signals.append(f"forensic_body_only:{','.join(body_tok_hits[:3])}")

            if score < 0.8:
                continue

            epistemic_cat = classify_relationship_epistemic_category(r)
            is_verified_prop = epistemic_cat in (
                "symbolically_verified_property",
                "computationally_tested_property",
            )
            enriched = {
                **r,
                "relationship_epistemic_category": epistemic_cat,
                "matched_subject": subject_parts[0] if subject_parts else "",
                "matched_entities": list(dict.fromkeys(matched_entities))[:5],
                "relevance_score": round(score, 3),
                "relevance_signals": signals,
                "relevance_tier": (
                    "direct_subject_match"
                    if (subject_matched and score >= 2.5)
                    else "loosely_related_exploratory"
                ),
                "experimental_regime": (
                    src_claim.get("environment_or_population", "") if src_claim else ""
                ),
                "is_verified_mathematical_property": is_verified_prop,
            }

            if subject_matched and score >= 2.5:
                direct.append(enriched)
            elif forensic_mode or (score >= 1.2 and body_phr_hits):
                loose.append(enriched)

        direct.sort(
            key=lambda x: (
                x["is_verified_mathematical_property"],
                x["relevance_score"],
            ),
            reverse=True,
        )
        loose.sort(key=lambda x: x["relevance_score"], reverse=True)

        abstained = len(direct) == 0
        abstention_note = ""
        if abstained:
            abstention_note = (
                f"No indexed G_4 conflict or applicability-limit edge directly targeted the scientific "
                f"subject of '{topic}' (specific anchors: {sorted(specific_tokens)[:6]}). "
                "Empty direct-conflict results mean ONLY that no directly relevant indexed relationship "
                "was found — this does NOT establish the scientific claim and does NOT imply contradictory "
                "evidence is absent from the corpus or literature. Inspect limitations_and_failure_modes "
                "below or pass forensic_mode=true for exploratory lexical scan."
            )

        return {
            "direct_conflicts": direct[:limit],
            "loosely_related": loose[: max(3, limit // 2)],
            "abstained": abstained,
            "abstention_note": abstention_note,
            "query_anchors": {
                "specific_tokens": specific_tokens[:8],
                "phrase_anchors": sorted(phrase_anchors)[:8],
                "matched_mechanism_ids": sorted(anchor_mids),
                "matched_canonical_ids": sorted(anchor_cids)[:6],
            },
        }

    def get_counterevidence_relationships(
        self, topic: str, limit: int = 10, *, forensic_mode: bool = False
    ) -> list[dict[str, Any]]:
        detailed = self.get_counterevidence_relationships_detailed(
            topic, limit=limit, forensic_mode=forensic_mode
        )
        if detailed["direct_conflicts"]:
            return detailed["direct_conflicts"]
        if forensic_mode:
            return detailed["loosely_related"]
        return []
