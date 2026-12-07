"""Additive, non-destructive Neo4j projection for derived layers G_2, G_3, G_4.

Creates namespaced derived node labels (:CanonicalConcept, :ConceptSense,
:FormalMechanism, :ScientificPrimitive) and versioned typed scientific
relationships while NEVER deleting, mutating, or overwriting existing G_1
entities (:Paper, :Concept, :Theorem, :Algorithm, :CodeSnippet, :Diagram)
or legacy relationships.
"""

from __future__ import annotations

import logging
from typing import Any

from neo4j import GraphDatabase, Query

from paper_consolidator import ALGO_VERSION
from paper_consolidator.config import ConsolidatorConfig
from paper_consolidator.store import (
    SCIENTIFIC_RELATIONSHIP_TYPES,
    ConsolidationStore,
    now_iso,
)

logger = logging.getLogger("paper_consolidator.neo4j_sync")

DERIVED_INDEX_DDL = (
    "CREATE INDEX cc_id_idx IF NOT EXISTS FOR (c:CanonicalConcept) ON (c.canonical_id)",
    "CREATE INDEX cc_norm_idx IF NOT EXISTS FOR (c:CanonicalConcept) ON (c.normalized_key)",
    "CREATE INDEX sense_id_idx IF NOT EXISTS FOR (s:ConceptSense) ON (s.sense_id)",
    "CREATE INDEX sense_term_idx IF NOT EXISTS FOR (s:ConceptSense) ON (s.normalized_term)",
    "CREATE INDEX mech_id_idx IF NOT EXISTS FOR (m:FormalMechanism) ON (m.mechanism_id)",
    "CREATE INDEX prim_id_idx IF NOT EXISTS FOR (p:ScientificPrimitive) ON (p.primitive_id)",
    "CREATE FULLTEXT INDEX pgis_canonical_ft IF NOT EXISTS FOR (c:CanonicalConcept) ON EACH [c.preferred_name, c.definition, c.aliases_text]",
    "CREATE FULLTEXT INDEX pgis_mechanism_ft IF NOT EXISTS FOR (m:FormalMechanism) ON EACH [m.name, m.description, m.aliases_text, m.equations_text]",
)


class DerivedGraphProjector:
    """Projects derived G_2/G_3/G_4 records into Neo4j additively and idempotently."""

    def __init__(self, store: ConsolidationStore, config: ConsolidatorConfig) -> None:
        self.store = store
        self.config = config

    def _connect(self):
        driver = GraphDatabase.driver(
            self.config.neo4j_uri,
            auth=(self.config.neo4j_user, self.config.neo4j_password),
            connection_timeout=5.0,
        )
        driver.verify_connectivity()
        return driver

    def ensure_indexes(self, driver) -> None:
        with driver.session() as session:
            for ddl in DERIVED_INDEX_DDL:
                try:
                    session.run(Query(ddl, timeout=10.0)).consume()
                except Exception as exc:
                    logger.warning(
                        "Derived Neo4j index DDL skipped (%s): %s", ddl[:48], exc
                    )

    def project_all(
        self,
        *,
        max_concepts: int = 2000,
        max_assignments: int = 4000,
        incremental: bool = True,
    ) -> dict[str, Any]:
        """Idempotently project derived canonical concepts, senses, primitives, mechanisms,
        and typed relationships into Neo4j using incremental dirty-tracking watermarks."""
        if not self.config.sync_to_neo4j:
            return {"synced": False, "reason": "sync_to_neo4j disabled"}
        try:
            driver = self._connect()
        except Exception as exc:
            logger.warning(
                "Derived Neo4j projection skipped (Neo4j unreachable): %s", exc
            )
            return {"synced": False, "error": str(exc)}

        since_ts = (
            self.store.get_watermark("neo4j_last_synced_at", "") if incremental else ""
        )
        sync_started_at = now_iso()

        counts = {
            "primitives": 0,
            "canonical_concepts": 0,
            "senses": 0,
            "assignments": 0,
            "mechanisms": 0,
            "relationships": 0,
        }
        try:
            self.ensure_indexes(driver)
            conn = self.store._connect()
            try:
                prims = (
                    self.store.list_primitives()
                    if not since_ts
                    else [p for p in self.store.list_primitives() if not since_ts]
                )
                if since_ts:
                    ccs = [
                        self.store._hydrate_canonical(r)
                        for r in conn.execute(
                            "SELECT * FROM canonical_concepts WHERE updated_at >= ? ORDER BY updated_at ASC LIMIT ?",
                            (since_ts, max_concepts),
                        ).fetchall()
                    ]
                    senses = [
                        dict(r)
                        for r in conn.execute(
                            "SELECT * FROM concept_senses WHERE updated_at >= ? LIMIT 1000",
                            (since_ts,),
                        ).fetchall()
                    ]
                    assigns = [
                        dict(r)
                        for r in conn.execute(
                            "SELECT * FROM concept_assignments WHERE reversible_active = 1 AND updated_at >= ? ORDER BY updated_at ASC LIMIT ?",
                            (since_ts, max_assignments),
                        ).fetchall()
                    ]
                    mechs = [
                        self.store._hydrate_mechanism(r)
                        for r in conn.execute(
                            "SELECT * FROM formal_mechanisms WHERE updated_at >= ? LIMIT 500",
                            (since_ts,),
                        ).fetchall()
                    ]
                    rels = [
                        self.store._hydrate_relationship(r)
                        for r in conn.execute(
                            "SELECT * FROM scientific_relationships WHERE updated_at >= ? LIMIT 1000",
                            (since_ts,),
                        ).fetchall()
                    ]
                else:
                    ccs = [
                        self.store._hydrate_canonical(r)
                        for r in conn.execute(
                            "SELECT * FROM canonical_concepts ORDER BY supporting_papers_count DESC LIMIT ?",
                            (max_concepts,),
                        ).fetchall()
                    ]
                    senses = [
                        dict(r)
                        for r in conn.execute(
                            "SELECT * FROM concept_senses LIMIT 1000"
                        ).fetchall()
                    ]
                    assigns = [
                        dict(r)
                        for r in conn.execute(
                            "SELECT * FROM concept_assignments WHERE reversible_active = 1 LIMIT ?",
                            (max_assignments,),
                        ).fetchall()
                    ]
                    mechs = [
                        self.store._hydrate_mechanism(r)
                        for r in conn.execute(
                            "SELECT * FROM formal_mechanisms LIMIT 500"
                        ).fetchall()
                    ]
                    rels = self.store.get_relationships(limit=1000)
            finally:
                conn.close()

            def _chunks(seq: list[Any], size: int = 500):
                for idx in range(0, len(seq), size):
                    yield seq[idx : idx + size]

            with driver.session() as session:
                # 1. Scientific Primitives
                if prims:
                    session.run(
                        """
                        UNWIND $rows AS row
                        MERGE (p:ScientificPrimitive {primitive_id: row.primitive_id})
                        SET p.name = row.name,
                            p.category = row.category,
                            p.description = row.description,
                            p.input_signature = row.input_signature,
                            p.output_signature = row.output_signature,
                            p.formal_template = row.formal_template,
                            p.is_seed = row.is_seed,
                            p.consolidation_version = $ver
                        """,
                        {"rows": prims, "ver": ALGO_VERSION},
                    ).consume()
                    counts["primitives"] = len(prims)

                # 2. Canonical Concepts (G_2, chunked UNWIND)
                if ccs:
                    cc_payload = [
                        {
                            "canonical_id": c["canonical_id"],
                            "preferred_name": c["preferred_name"],
                            "normalized_key": c["normalized_key"],
                            "definition": c["definition"],
                            "aliases": c["aliases"][:30],
                            "aliases_text": " | ".join(c["aliases"][:30]),
                            "disciplines": c["disciplines"],
                            "supporting_papers_count": c["supporting_papers_count"],
                            "source_entity_count": c["source_entity_count"],
                            "ambiguity_score": c["ambiguity_score"],
                            "verification_status": c["verification_status"],
                        }
                        for c in ccs
                    ]
                    for chunk in _chunks(cc_payload, 500):
                        session.run(
                            """
                            UNWIND $rows AS row
                            MERGE (cc:CanonicalConcept {canonical_id: row.canonical_id})
                            SET cc.preferred_name = row.preferred_name,
                                cc.normalized_key = row.normalized_key,
                                cc.definition = row.definition,
                                cc.aliases = row.aliases,
                                cc.aliases_text = row.aliases_text,
                                cc.disciplines = row.disciplines,
                                cc.supporting_papers_count = row.supporting_papers_count,
                                cc.source_entity_count = row.source_entity_count,
                                cc.ambiguity_score = row.ambiguity_score,
                                cc.verification_status = row.verification_status,
                                cc.consolidation_version = $ver
                            """,
                            {"rows": chunk, "ver": ALGO_VERSION},
                        ).consume()
                    counts["canonical_concepts"] = len(cc_payload)

                # 3. Concept Senses
                if senses:
                    for chunk in _chunks(senses, 500):
                        session.run(
                            """
                            UNWIND $rows AS row
                            MERGE (s:ConceptSense {sense_id: row.sense_id})
                            SET s.term = row.term,
                                s.normalized_term = row.normalized_term,
                                s.discipline = row.discipline,
                                s.mechanism_summary = row.mechanism_summary,
                                s.inputs_outputs = row.inputs_outputs,
                                s.governing_assumptions = row.governing_assumptions,
                                s.verification_status = row.verification_status,
                                s.consolidation_version = $ver
                            WITH s, row
                            MATCH (cc:CanonicalConcept {canonical_id: row.canonical_id})
                            MERGE (cc)-[r:HAS_SENSE]->(s)
                            SET r.consolidation_version = $ver,
                                r.creation_method = 'semantic_candidate'
                            """,
                            {"rows": chunk, "ver": ALGO_VERSION},
                        ).consume()
                    counts["senses"] = len(senses)

                # 4. Paper-local Concept -> CanonicalConcept assignments (chunked, non-destructive)
                for rel_type in (
                    "INSTANCE_OF",
                    "ALIAS_OF",
                    "CANDIDATE_SAME_AS",
                    "HAS_SENSE",
                ):
                    subset = [a for a in assigns if a["relation_type"] == rel_type]
                    if not subset:
                        continue
                    for chunk in _chunks(subset, 500):
                        session.run(
                            f"""
                            UNWIND $rows AS row
                            MATCH (c:Concept {{name: row.source_concept_name}})
                            MATCH (cc:CanonicalConcept {{canonical_id: row.canonical_id}})
                            MERGE (c)-[r:{rel_type} {{assignment_id: row.assignment_id}}]->(cc)
                            SET r.confidence = row.confidence,
                                r.match_method = row.match_method,
                                r.creation_method = row.creation_method,
                                r.verification_status = row.verification_status,
                                r.consolidation_version = $ver
                            """,
                            {"rows": chunk, "ver": ALGO_VERSION},
                        ).consume()
                    counts["assignments"] += len(subset)

                # 5. Formal Mechanisms (G_3)
                if mechs:
                    m_payload = [
                        {
                            "mechanism_id": m["mechanism_id"],
                            "name": m["name"],
                            "description": m["description"],
                            "aliases": m["aliases"][:20],
                            "aliases_text": " | ".join(m["aliases"][:20]),
                            "equations": m["equations"],
                            "equations_text": " ; ".join(m["equations"]),
                            "assumptions": m["assumptions"],
                            "invariants": m["invariants"],
                            "applicable_domains": m["applicable_domains"],
                            "complexity": m["complexity"],
                            "verification_status": m["verification_status"],
                            "fundamentality_score": m["fundamentality_score"],
                            "canonical_concept_id": m["canonical_concept_id"],
                        }
                        for m in mechs
                    ]
                    session.run(
                        """
                        UNWIND $rows AS row
                        MERGE (m:FormalMechanism {mechanism_id: row.mechanism_id})
                        SET m.name = row.name,
                            m.description = row.description,
                            m.aliases = row.aliases,
                            m.aliases_text = row.aliases_text,
                            m.equations = row.equations,
                            m.equations_text = row.equations_text,
                            m.assumptions = row.assumptions,
                            m.invariants = row.invariants,
                            m.applicable_domains = row.applicable_domains,
                            m.complexity = row.complexity,
                            m.verification_status = row.verification_status,
                            m.fundamentality_score = row.fundamentality_score,
                            m.consolidation_version = $ver
                        WITH m, row
                        WHERE row.canonical_concept_id <> ''
                        OPTIONAL MATCH (cc:CanonicalConcept {canonical_id: row.canonical_concept_id})
                        FOREACH (_ IN CASE WHEN cc IS NOT NULL THEN [1] ELSE [] END |
                            MERGE (cc)-[r:USES_MECHANISM]->(m)
                            SET r.consolidation_version = $ver,
                                r.verification_status = row.verification_status
                        )
                        """,
                        {"rows": m_payload, "ver": ALGO_VERSION},
                    ).consume()
                    counts["mechanisms"] = len(m_payload)

                # 6. Typed Scientific Relationships (G_4)
                label_key = {
                    "FormalMechanism": ("FormalMechanism", "mechanism_id"),
                    "ScientificPrimitive": ("ScientificPrimitive", "primitive_id"),
                    "CanonicalConcept": ("CanonicalConcept", "canonical_id"),
                    "Paper": ("Paper", "paper_hash"),
                }
                for r in rels:
                    rtype = r["rel_type"]
                    if rtype not in SCIENTIFIC_RELATIONSHIP_TYPES:
                        continue
                    src_spec = label_key.get(r["source_type"])
                    tgt_spec = label_key.get(r["target_type"])
                    if not src_spec or not tgt_spec:
                        continue
                    slbl, skey = src_spec
                    tlbl, tkey = tgt_spec
                    session.run(
                        f"""
                        MATCH (a:{slbl} {{{skey}: $sid}})
                        MATCH (b:{tlbl} {{{tkey}: $tid}})
                        MERGE (a)-[rel:{rtype} {{rel_id: $rid}}]->(b)
                        SET rel.derivation = $derivation,
                            rel.conditions = $conditions,
                            rel.creation_method = $cmethod,
                            rel.verification_status = $vstatus,
                            rel.verification_method = $vmethod,
                            rel.consolidation_version = $ver
                        """,
                        {
                            "sid": r["source_id"],
                            "tid": r["target_id"],
                            "rid": r["rel_id"],
                            "derivation": r["derivation"],
                            "conditions": r["conditions"],
                            "cmethod": r["creation_method"],
                            "vstatus": r["verification_status"],
                            "vmethod": r["verification_method"],
                            "ver": ALGO_VERSION,
                        },
                    ).consume()
                    counts["relationships"] += 1

            self.store.set_watermark("neo4j_last_synced_at", sync_started_at)
            return {"synced": True, "incremental": bool(since_ts), "counts": counts}
        except Exception as exc:
            logger.warning("Derived Neo4j projection error: %s", exc)
            return {"synced": False, "error": str(exc), "partial_counts": counts}
        finally:
            driver.close()
