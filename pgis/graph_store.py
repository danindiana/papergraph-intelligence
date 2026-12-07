"""Read-only Neo4j graph store for PaperGraph Intelligence Service.

All retrieval queries execute on `READ_ACCESS` sessions with explicit query
timeouts, parameterized Cypher, deduplication (`DISTINCT`), and super-hub
filtering so multi-hop exploration stays bounded on a 13M+ relationship graph.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from neo4j import GraphDatabase, Query, READ_ACCESS

from paper_consolidator.normalization import is_lexical_noise
from pgis.config import PGISConfig

logger = logging.getLogger("pgis.graph_store")

# Characters with special meaning in Lucene query syntax
_LUCENE_SPECIAL_RE = re.compile(r'([+\-!(){}\[\]^"~*?:\\/]|&&|\|\|)')
_VALID_REL_TYPES = frozenset(
    {
        "DEFINES",
        "PROPOSES",
        "FORMALISES",
        "PROVIDES_CODE",
        "HAS_DIAGRAM",
        "REFERS_TO",
        "IMPLEMENTS",
        "MENTIONS",
    }
)
EXPLICIT_REL_TYPES = frozenset(
    {"DEFINES", "PROPOSES", "FORMALISES", "PROVIDES_CODE", "HAS_DIAGRAM"}
)
INFERRED_REL_TYPES = frozenset({"REFERS_TO", "IMPLEMENTS", "MENTIONS"})

FULLTEXT_INDEX_DDL = (
    (
        "pgis_concept_ft",
        "CREATE FULLTEXT INDEX pgis_concept_ft IF NOT EXISTS FOR (c:Concept) ON EACH [c.name, c.definition]",
    ),
    (
        "pgis_paper_ft",
        "CREATE FULLTEXT INDEX pgis_paper_ft IF NOT EXISTS FOR (p:Paper) ON EACH [p.name, p.motivation, p.methodology, p.contributions, p.limitations, p.significance, p.extras]",
    ),
    (
        "pgis_theorem_ft",
        "CREATE FULLTEXT INDEX pgis_theorem_ft IF NOT EXISTS FOR (t:Theorem) ON EACH [t.name, t.statement]",
    ),
    (
        "pgis_algorithm_ft",
        "CREATE FULLTEXT INDEX pgis_algorithm_ft IF NOT EXISTS FOR (a:Algorithm) ON EACH [a.name, a.pseudocode, a.invariant]",
    ),
    (
        "pgis_code_ft",
        "CREATE FULLTEXT INDEX pgis_code_ft IF NOT EXISTS FOR (c:CodeSnippet) ON EACH [c.title, c.code]",
    ),
)


def sanitize_lucene_query(raw: str) -> str:
    """Convert arbitrary user text into a safe, non-throwing Lucene query string."""
    cleaned = _LUCENE_SPECIAL_RE.sub(" ", raw or "")
    tokens = [t.strip() for t in cleaned.split() if len(t.strip()) >= 2]
    # Strip reserved Lucene boolean keywords
    tokens = [t for t in tokens if t.upper() not in ("AND", "OR", "NOT", "TO")]
    if not tokens:
        fallback = re.sub(r"[^a-zA-Z0-9]+", " ", raw or "").strip()
        return fallback or "science"
    return " ".join(tokens[:16])


class GraphStore:
    """Read-only Neo4j interface with fulltext search, hub protection, and graceful fallback."""

    def __init__(self, config: PGISConfig) -> None:
        self.config = config
        self._driver = None
        self._online_ft_indexes: set[str] = set()
        self._ft_checked_at: float = 0.0

    def connect(self) -> bool:
        if self._driver is not None:
            return True
        try:
            self._driver = GraphDatabase.driver(
                self.config.neo4j_uri,
                auth=(self.config.neo4j_user, self.config.neo4j_password),
                connection_timeout=5.0,
                max_connection_pool_size=20,
            )
            self._driver.verify_connectivity()
            if self.config.ensure_fulltext_indexes:
                self.ensure_fulltext_indexes()
            self._refresh_online_indexes(force=True)
            return True
        except Exception as exc:
            logger.warning(
                "Neo4j connection unavailable (%s): %s", self.config.neo4j_uri, exc
            )
            if self._driver is not None:
                try:
                    self._driver.close()
                except Exception:
                    pass
                self._driver = None
            return False

    def close(self) -> None:
        if self._driver is not None:
            try:
                self._driver.close()
            except Exception:
                pass
            self._driver = None

    def ensure_fulltext_indexes(self) -> None:
        """Idempotently ensure Neo4j native fulltext indexes exist (non-blocking DDL)."""
        if self._driver is None:
            return
        try:
            with self._driver.session() as session:
                for name, ddl in FULLTEXT_INDEX_DDL:
                    try:
                        session.run(Query(ddl, timeout=10.0)).consume()
                    except Exception as exc:
                        logger.warning(
                            "Could not ensure fulltext index %s: %s", name, exc
                        )
        except Exception as exc:
            logger.warning("Fulltext index bootstrap skipped: %s", exc)

    def _refresh_online_indexes(self, force: bool = False) -> set[str]:
        now = time.time()
        if not force and (now - self._ft_checked_at) < 30.0 and self._online_ft_indexes:
            return self._online_ft_indexes
        if self._driver is None:
            return set()
        try:
            rows = self._run_read(
                "SHOW FULLTEXT INDEXES YIELD name, state WHERE state = 'ONLINE' RETURN name",
                timeout=4.0,
            )
            self._online_ft_indexes = {r["name"] for r in rows}
            self._ft_checked_at = now
        except Exception:
            pass
        return self._online_ft_indexes

    def _has_ft(self, index_name: str) -> bool:
        return index_name in self._refresh_online_indexes()

    def _run_read(
        self,
        cypher: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> list[dict[str, Any]]:
        if self._driver is None and not self.connect():
            raise ConnectionError(f"Neo4j unavailable at {self.config.neo4j_uri}")
        t = timeout if timeout is not None else self.config.query_timeout_s
        with self._driver.session(default_access_mode=READ_ACCESS) as session:
            result = session.run(Query(cypher, timeout=t), params or {})
            return result.data()

    # ── Health & Graph Stats ─────────────────────────────────────────────────

    def get_graph_stats(self) -> dict[str, Any]:
        if not self.connect():
            return {
                "connected": False,
                "uri": self.config.neo4j_uri,
                "error": "Neo4j unreachable",
            }
        try:
            counts_row = self._run_read(
                """
                CALL () { MATCH (p:Paper) RETURN count(p) AS papers }
                CALL () { MATCH (c:Concept) RETURN count(c) AS concepts }
                CALL () { MATCH (t:Theorem) RETURN count(t) AS theorems }
                CALL () { MATCH (a:Algorithm) RETURN count(a) AS algorithms }
                CALL () { MATCH (cs:CodeSnippet) RETURN count(cs) AS code_snippets }
                CALL () { MATCH (d:Diagram) RETURN count(d) AS diagrams }
                RETURN papers, concepts, theorems, algorithms, code_snippets, diagrams
                """,
                timeout=6.0,
            )[0]
            rel_total_row = self._run_read(
                "MATCH ()-[r]->() RETURN count(r) AS total_rels", timeout=6.0
            )[0]
            freshness_row = self._run_read(
                """
                MATCH (p:Paper)
                WHERE p.processed_at IS NOT NULL AND p.processed_at <> ''
                RETURN max(p.processed_at) AS latest_processed_at
                """,
                timeout=6.0,
            )[0]
            pending_row = self._run_read(
                """
                MATCH (p:Paper)
                WHERE p.relationships_synced = false
                RETURN count(p) AS pending_rel_sync
                """,
                timeout=5.0,
            )[0]
            online_ft = sorted(self._refresh_online_indexes(force=True))
            total_nodes = sum(int(counts_row[k]) for k in counts_row)
            return {
                "connected": True,
                "uri": self.config.neo4j_uri,
                "total_nodes": total_nodes,
                "total_relationships": int(rel_total_row["total_rels"]),
                "counts": {k: int(v) for k, v in counts_row.items()},
                "latest_processed_at": freshness_row.get("latest_processed_at") or "",
                "pending_relationship_sync": int(
                    pending_row.get("pending_rel_sync") or 0
                ),
                "fulltext_indexes_online": online_ft,
            }
        except Exception as exc:
            logger.warning("get_graph_stats failed: %s", exc)
            return {"connected": False, "uri": self.config.neo4j_uri, "error": str(exc)}

    # ── Concept / Entity Search ──────────────────────────────────────────────

    def search_concepts(self, query: str, limit: int = 15) -> list[dict[str, Any]]:
        limit = max(1, min(self.config.max_results, limit))
        lq = sanitize_lucene_query(query)
        raw_lower = (query or "").strip().lower()
        results: list[dict[str, Any]] = []

        # 1. Concepts (fulltext or fallback) with lexical super-hub suppression
        if self._has_ft("pgis_concept_ft"):
            rows = self._run_read(
                """
                CALL db.index.fulltext.queryNodes('pgis_concept_ft', $q, {limit: $fetch})
                YIELD node AS c, score
                WHERE c.name IS NOT NULL AND size(trim(c.name)) >= 2
                WITH c, score, COUNT { (c)<-[:DEFINES]-(:Paper) } AS paper_count,
                     COUNT { (c)--() } AS total_degree
                ORDER BY (CASE WHEN toLower(c.name) = $exact THEN score * 3.0 ELSE score END) DESC
                LIMIT $fetch
                OPTIONAL MATCH (p:Paper)-[:DEFINES]->(c)
                WITH c, score, paper_count, total_degree, collect(DISTINCT {
                    paper_hash: p.paper_hash,
                    paper_name: p.name,
                    processed_at: p.processed_at
                })[0..5] AS sample_papers
                RETURN 'Concept' AS entity_type,
                       c.name AS name,
                       coalesce(c.definition, '') AS description,
                       score,
                       paper_count,
                       total_degree,
                       sample_papers
                """,
                {"q": lq, "exact": raw_lower, "fetch": min(limit * 4, 80)},
            )
            filtered_rows = []
            for r in rows:
                noisy, _ = is_lexical_noise(
                    r.get("name", ""), degree=int(r.get("total_degree") or 0)
                )
                if noisy and r.get("name", "").strip().lower() != raw_lower:
                    continue
                filtered_rows.append(r)
                if len(filtered_rows) >= limit:
                    break
            results.extend(filtered_rows)
        else:
            rows = self._run_read(
                """
                MATCH (c:Concept)
                WHERE c.name IS NOT NULL AND size(trim(c.name)) >= 2
                  AND toLower(c.name) CONTAINS $exact
                WITH c, COUNT { (c)<-[:DEFINES]-(:Paper) } AS paper_count
                LIMIT $limit
                OPTIONAL MATCH (p:Paper)-[:DEFINES]->(c)
                RETURN 'Concept' AS entity_type,
                       c.name AS name,
                       coalesce(c.definition, '') AS description,
                       1.0 AS score,
                       paper_count,
                       collect(DISTINCT {
                           paper_hash: p.paper_hash,
                           paper_name: p.name,
                           processed_at: p.processed_at
                       })[0..5] AS sample_papers
                """,
                {"exact": raw_lower, "limit": limit},
            )
            results.extend(rows)

        # 2. Also surface top matching Theorems and Algorithms if room
        sub_limit = max(3, limit // 3)
        if self._has_ft("pgis_theorem_ft"):
            t_rows = self._run_read(
                """
                CALL db.index.fulltext.queryNodes('pgis_theorem_ft', $q, {limit: $fetch})
                YIELD node AS t, score
                WHERE t.name IS NOT NULL AND trim(t.name) <> ''
                WITH t, score LIMIT $limit
                OPTIONAL MATCH (p:Paper)-[:PROPOSES]->(t)
                RETURN 'Theorem' AS entity_type,
                       t.name AS name,
                       coalesce(t.statement, '') AS description,
                       score,
                       count(DISTINCT p) AS paper_count,
                       collect(DISTINCT {
                           paper_hash: p.paper_hash,
                           paper_name: p.name,
                           processed_at: p.processed_at
                       })[0..3] AS sample_papers
                """,
                {"q": lq, "fetch": sub_limit * 2, "limit": sub_limit},
            )
            results.extend(t_rows)

        if self._has_ft("pgis_algorithm_ft"):
            a_rows = self._run_read(
                """
                CALL db.index.fulltext.queryNodes('pgis_algorithm_ft', $q, {limit: $fetch})
                YIELD node AS a, score
                WHERE a.name IS NOT NULL AND trim(a.name) <> ''
                WITH a, score LIMIT $limit
                OPTIONAL MATCH (p:Paper)-[:FORMALISES]->(a)
                RETURN 'Algorithm' AS entity_type,
                       a.name AS name,
                       coalesce(a.invariant, left(coalesce(a.pseudocode, ''), 240)) AS description,
                       score,
                       count(DISTINCT p) AS paper_count,
                       collect(DISTINCT {
                           paper_hash: p.paper_hash,
                           paper_name: p.name,
                           processed_at: p.processed_at
                       })[0..3] AS sample_papers
                """,
                {"q": lq, "fetch": sub_limit * 2, "limit": sub_limit},
            )
            results.extend(a_rows)

        results.sort(key=lambda r: float(r.get("score") or 0.0), reverse=True)
        return results[:limit]

    # ── Hybrid Paper Search (Fulltext + Graph Entity Aggregation) ────────────

    def search_papers(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        limit = max(1, min(self.config.max_results, limit))
        lq = sanitize_lucene_query(query)
        paper_scores: dict[str, dict[str, Any]] = {}

        def _acc(
            row: dict[str, Any], boost: float, signal: str, matched_item: str = ""
        ) -> None:
            ph = row.get("paper_hash")
            if not ph:
                return
            entry = paper_scores.get(ph)
            if entry is None:
                entry = {
                    "paper_hash": ph,
                    "paper_name": row.get("paper_name") or "",
                    "processed_at": row.get("processed_at") or "",
                    "page_count": row.get("page_count") or 0,
                    "relationships_synced": bool(row.get("relationships_synced")),
                    "motivation": row.get("motivation") or "",
                    "methodology": row.get("methodology") or "",
                    "contributions": row.get("contributions") or "",
                    "limitations": row.get("limitations") or "",
                    "extras_preview": (row.get("extras") or "")[:400],
                    "score": 0.0,
                    "matched_signals": [],
                    "matched_entities": [],
                }
                paper_scores[ph] = entry
            entry["score"] += float(row.get("score") or 0.5) * boost
            if signal not in entry["matched_signals"]:
                entry["matched_signals"].append(signal)
            if (
                matched_item
                and matched_item not in entry["matched_entities"]
                and len(entry["matched_entities"]) < 8
            ):
                entry["matched_entities"].append(matched_item)

        # Signal 1: Paper fulltext index (name, motivation, methodology, contributions, limitations, extras)
        if self._has_ft("pgis_paper_ft"):
            p_rows = self._run_read(
                """
                CALL db.index.fulltext.queryNodes('pgis_paper_ft', $q, {limit: $fetch})
                YIELD node AS p, score
                WHERE p.paper_hash IS NOT NULL
                RETURN p.paper_hash AS paper_hash,
                       p.name AS paper_name,
                       p.processed_at AS processed_at,
                       p.page_count AS page_count,
                       p.relationships_synced AS relationships_synced,
                       p.motivation AS motivation,
                       p.methodology AS methodology,
                       p.contributions AS contributions,
                       p.limitations AS limitations,
                       left(coalesce(p.extras, ''), 500) AS extras,
                       score
                """,
                {"q": lq, "fetch": min(limit * 3, 40)},
            )
            for r in p_rows:
                _acc(r, 1.4, "paper_fulltext")

        # Signal 2: Concepts -> Defining Papers (hub-safe)
        if self._has_ft("pgis_concept_ft"):
            c_rows = self._run_read(
                """
                CALL db.index.fulltext.queryNodes('pgis_concept_ft', $q, {limit: 20})
                YIELD node AS c, score
                WHERE c.name IS NOT NULL AND size(trim(c.name)) >= 3
                WITH c, score
                MATCH (p:Paper)-[:DEFINES]->(c)
                WHERE p.paper_hash IS NOT NULL
                WITH p, c.name AS cname, score
                LIMIT 120
                RETURN DISTINCT p.paper_hash AS paper_hash,
                       p.name AS paper_name,
                       p.processed_at AS processed_at,
                       p.page_count AS page_count,
                       p.relationships_synced AS relationships_synced,
                       p.motivation AS motivation,
                       p.methodology AS methodology,
                       p.contributions AS contributions,
                       p.limitations AS limitations,
                       left(coalesce(p.extras, ''), 400) AS extras,
                       score,
                       cname
                """,
                {"q": lq},
            )
            for r in c_rows:
                _acc(r, 1.1, "defined_concept", f"Concept:{r['cname']}")

        # Signal 3: Theorems -> Proposing Papers
        if self._has_ft("pgis_theorem_ft"):
            t_rows = self._run_read(
                """
                CALL db.index.fulltext.queryNodes('pgis_theorem_ft', $q, {limit: 15})
                YIELD node AS t, score
                WHERE t.name IS NOT NULL AND trim(t.name) <> ''
                MATCH (p:Paper)-[:PROPOSES]->(t)
                WHERE p.paper_hash IS NOT NULL
                WITH p, t.name AS tname, score
                LIMIT 60
                RETURN DISTINCT p.paper_hash AS paper_hash,
                       p.name AS paper_name,
                       p.processed_at AS processed_at,
                       p.page_count AS page_count,
                       p.relationships_synced AS relationships_synced,
                       p.motivation AS motivation,
                       p.methodology AS methodology,
                       p.contributions AS contributions,
                       p.limitations AS limitations,
                       left(coalesce(p.extras, ''), 400) AS extras,
                       score,
                       tname
                """,
                {"q": lq},
            )
            for r in t_rows:
                _acc(r, 1.2, "proposed_theorem", f"Theorem:{r['tname']}")

        # Signal 4: Algorithms -> Formalising Papers
        if self._has_ft("pgis_algorithm_ft"):
            a_rows = self._run_read(
                """
                CALL db.index.fulltext.queryNodes('pgis_algorithm_ft', $q, {limit: 15})
                YIELD node AS a, score
                WHERE a.name IS NOT NULL AND trim(a.name) <> ''
                MATCH (p:Paper)-[:FORMALISES]->(a)
                WHERE p.paper_hash IS NOT NULL
                WITH p, a.name AS aname, score
                LIMIT 60
                RETURN DISTINCT p.paper_hash AS paper_hash,
                       p.name AS paper_name,
                       p.processed_at AS processed_at,
                       p.page_count AS page_count,
                       p.relationships_synced AS relationships_synced,
                       p.motivation AS motivation,
                       p.methodology AS methodology,
                       p.contributions AS contributions,
                       p.limitations AS limitations,
                       left(coalesce(p.extras, ''), 400) AS extras,
                       score,
                       aname
                """,
                {"q": lq},
            )
            for r in a_rows:
                _acc(r, 1.15, "formalised_algorithm", f"Algorithm:{r['aname']}")

        # Fallback if no fulltext indexes are online yet
        if not paper_scores:
            fb_rows = self._run_read(
                """
                MATCH (p:Paper)
                WHERE p.paper_hash IS NOT NULL
                  AND (toLower(p.name) CONTAINS $q OR toLower(coalesce(p.extras, '')) CONTAINS $q)
                RETURN p.paper_hash AS paper_hash,
                       p.name AS paper_name,
                       p.processed_at AS processed_at,
                       p.page_count AS page_count,
                       p.relationships_synced AS relationships_synced,
                       p.motivation AS motivation,
                       p.methodology AS methodology,
                       p.contributions AS contributions,
                       p.limitations AS limitations,
                       left(coalesce(p.extras, ''), 400) AS extras,
                       1.0 AS score
                LIMIT $limit
                """,
                {"q": (query or "").strip().lower(), "limit": limit},
            )
            for r in fb_rows:
                _acc(r, 1.0, "lexical_fallback")

        ranked = sorted(paper_scores.values(), key=lambda x: x["score"], reverse=True)
        for item in ranked:
            item["score"] = round(item["score"], 3)
        return ranked[:limit]

    # ── Bounded Concept Expansion (Hub-Protected) ────────────────────────────

    def expand_concept(
        self,
        concept: str,
        *,
        depth: int = 1,
        limit: int = 20,
        relationship_types: list[str] | None = None,
        max_hub_degree: int | None = None,
    ) -> dict[str, Any]:
        depth = max(1, min(2, int(depth)))
        limit = max(1, min(self.config.max_results, int(limit)))
        hub_cap = (
            max_hub_degree if max_hub_degree is not None else self.config.max_hub_degree
        )
        allowed_rels = (
            {r.upper() for r in relationship_types if r.upper() in _VALID_REL_TYPES}
            if relationship_types
            else set(_VALID_REL_TYPES)
        )

        # Resolve seed concept (exact case-insensitive match first, else top fulltext match)
        seed = self._resolve_concept(concept)
        if seed is None:
            return {
                "found": False,
                "query": concept,
                "error": "No matching concept found in graph.",
            }

        cname = seed["name"]
        seed_deg = int(seed["degree"])
        out: dict[str, Any] = {
            "found": True,
            "provenance_legend": {
                "explicit_extraction": "Directly extracted from a paper's structure (DEFINES/PROPOSES/FORMALISES/PROVIDES_CODE).",
                "inferred_lexical_link": "Substring co-occurrence heuristic (REFERS_TO/IMPLEMENTS/MENTIONS); discovery aid only, NOT scientific entailment or citation.",
            },
            "concept": {
                "entity_type": "Concept (not a paper title)",
                "name": cname,
                "definition": seed["definition"],
                "degree": seed_deg,
                "is_high_degree_hub": seed_deg > hub_cap,
            },
            "defining_papers": [],
            "mentioning_papers": [],
            "related_concepts": [],
            "implementing_algorithms": [],
            "implementing_code": [],
            "co_defined_theorems": [],
            "co_defined_algorithms": [],
            "hop2_concepts": [],
        }

        if "DEFINES" in allowed_rels:
            out["defining_papers"] = self._run_read(
                """
                MATCH (p:Paper)-[:DEFINES]->(c:Concept {name: $name})
                WHERE p.paper_hash IS NOT NULL
                RETURN DISTINCT p.paper_hash AS paper_hash,
                       p.name AS paper_name,
                       p.processed_at AS processed_at,
                       p.relationships_synced AS relationships_synced,
                       'DEFINES' AS relationship,
                       'explicit_extraction' AS edge_provenance
                ORDER BY p.processed_at DESC
                LIMIT $limit
                """,
                {"name": cname, "limit": limit},
            )

        if "MENTIONS" in allowed_rels:
            out["mentioning_papers"] = self._run_read(
                """
                MATCH (p:Paper)-[:MENTIONS]->(c:Concept {name: $name})
                WHERE p.paper_hash IS NOT NULL
                RETURN DISTINCT p.paper_hash AS paper_hash,
                       p.name AS paper_name,
                       p.processed_at AS processed_at,
                       'MENTIONS' AS relationship,
                       'inferred_lexical_link' AS edge_provenance
                LIMIT $limit
                """,
                {"name": cname, "limit": min(limit, 12)},
            )

        if "REFERS_TO" in allowed_rels:
            raw_rel = self._run_read(
                """
                MATCH (c:Concept {name: $name})-[r:REFERS_TO]-(other:Concept)
                WHERE other.name IS NOT NULL
                  AND size(trim(other.name)) >= 3
                  AND other.name <> $name
                  AND COUNT { (other)--() } <= $hub_cap
                RETURN DISTINCT other.name AS name,
                       coalesce(other.definition, '') AS definition,
                       CASE WHEN startNode(r) = c THEN 'outgoing_REFERS_TO' ELSE 'incoming_REFERS_TO' END AS direction,
                       'inferred_lexical_link' AS edge_provenance,
                       coalesce(r.algo_version, 'legacy_substring') AS lexical_algo_version,
                       COUNT { (other)<-[:DEFINES]-(:Paper) } AS paper_count
                ORDER BY (CASE WHEN lexical_algo_version = 'lexical_v2' THEN 1 ELSE 0 END) DESC, paper_count DESC
                LIMIT $fetch
                """,
                {"name": cname, "hub_cap": hub_cap, "fetch": min(limit * 2, 60)},
            )
            out["related_concepts"] = [
                r for r in raw_rel if not is_lexical_noise(r.get("name", ""))[0]
            ][:limit]

        if "IMPLEMENTS" in allowed_rels:
            out["implementing_algorithms"] = self._run_read(
                """
                MATCH (a:Algorithm)-[:IMPLEMENTS]->(c:Concept {name: $name})
                WHERE a.name IS NOT NULL AND trim(a.name) <> ''
                OPTIONAL MATCH (p:Paper)-[:FORMALISES]->(a)
                RETURN DISTINCT a.name AS name,
                       coalesce(a.invariant, '') AS invariant,
                       left(coalesce(a.pseudocode, ''), 600) AS pseudocode,
                       p.paper_hash AS paper_hash,
                       p.name AS paper_name,
                       'IMPLEMENTS' AS relationship,
                       'inferred_lexical_link' AS edge_provenance
                LIMIT $limit
                """,
                {"name": cname, "limit": min(limit, 12)},
            )
            out["implementing_code"] = self._run_read(
                """
                MATCH (cs:CodeSnippet)-[:IMPLEMENTS]->(c:Concept {name: $name})
                WHERE cs.title IS NOT NULL AND trim(cs.title) <> ''
                OPTIONAL MATCH (p:Paper)-[:PROVIDES_CODE]->(cs)
                RETURN DISTINCT cs.title AS title,
                       coalesce(cs.language, 'cpp') AS language,
                       left(coalesce(cs.code, ''), 500) AS code_preview,
                       p.paper_hash AS paper_hash,
                       p.name AS paper_name,
                       'IMPLEMENTS' AS relationship,
                       'inferred_lexical_link' AS edge_provenance
                LIMIT $limit
                """,
                {"name": cname, "limit": min(limit, 8)},
            )

        # Structural co-definition: theorems & algorithms formalised by the same defining papers
        paper_hashes = [
            p["paper_hash"] for p in out["defining_papers"][:8] if p.get("paper_hash")
        ]
        if paper_hashes:
            if "PROPOSES" in allowed_rels:
                out["co_defined_theorems"] = self._run_read(
                    """
                    MATCH (p:Paper)-[:PROPOSES]->(t:Theorem)
                    WHERE p.paper_hash IN $hashes AND t.name IS NOT NULL AND trim(t.name) <> ''
                    RETURN DISTINCT t.name AS name,
                           coalesce(t.statement, '') AS statement,
                           p.paper_hash AS paper_hash,
                           p.name AS paper_name,
                           'explicit_extraction' AS edge_provenance
                    LIMIT $limit
                    """,
                    {"hashes": paper_hashes, "limit": min(limit, 12)},
                )
            if "FORMALISES" in allowed_rels:
                out["co_defined_algorithms"] = self._run_read(
                    """
                    MATCH (p:Paper)-[:FORMALISES]->(a:Algorithm)
                    WHERE p.paper_hash IN $hashes AND a.name IS NOT NULL AND trim(a.name) <> ''
                    RETURN DISTINCT a.name AS name,
                           coalesce(a.invariant, '') AS invariant,
                           left(coalesce(a.pseudocode, ''), 600) AS pseudocode,
                           p.paper_hash AS paper_hash,
                           p.name AS paper_name,
                           'explicit_extraction' AS edge_provenance
                    LIMIT $limit
                    """,
                    {"hashes": paper_hashes, "limit": min(limit, 12)},
                )

        # Depth 2: bounded expansion via co-defined concepts in defining papers (much cleaner than 2-hop substring REFERS_TO!)
        if depth >= 2 and paper_hashes:
            out["hop2_concepts"] = self._run_read(
                """
                MATCH (p:Paper)-[:DEFINES]->(c2:Concept)
                WHERE p.paper_hash IN $hashes
                  AND c2.name IS NOT NULL
                  AND size(trim(c2.name)) >= 3
                  AND c2.name <> $name
                  AND COUNT { (c2)--() } <= $hub_cap
                WITH c2, count(DISTINCT p) AS shared_papers
                ORDER BY shared_papers DESC
                LIMIT $limit
                RETURN c2.name AS name,
                       coalesce(c2.definition, '') AS definition,
                       shared_papers,
                       'co_defined_in_papers' AS relationship,
                       'explicit_extraction' AS edge_provenance
                """,
                {
                    "hashes": paper_hashes,
                    "name": cname,
                    "hub_cap": hub_cap,
                    "limit": min(limit, 15),
                },
            )

        return out

    def _resolve_concept(self, concept: str) -> dict[str, Any] | None:
        raw = (concept or "").strip()
        if not raw:
            return None
        # Exact match via index first
        rows = self._run_read(
            """
            MATCH (c:Concept {name: $name})
            RETURN c.name AS name, coalesce(c.definition, '') AS definition, COUNT { (c)--() } AS degree
            LIMIT 1
            """,
            {"name": raw},
        )
        if rows:
            return rows[0]
        if self._has_ft("pgis_concept_ft"):
            lq = sanitize_lucene_query(raw)
            rows = self._run_read(
                """
                CALL db.index.fulltext.queryNodes('pgis_concept_ft', $q, {limit: 10})
                YIELD node AS c, score
                WHERE c.name IS NOT NULL AND size(trim(c.name)) >= 2
                RETURN c.name AS name,
                       coalesce(c.definition, '') AS definition,
                       COUNT { (c)--() } AS degree,
                       score
                ORDER BY (CASE WHEN toLower(c.name) = toLower($raw) THEN 1 ELSE 0 END) DESC, score DESC
                LIMIT 1
                """,
                {"q": lq, "raw": raw},
            )
            if rows:
                return rows[0]
        return None

    # ── Scientific Evidence (Theorems, Algorithms, Code, Concepts) ───────────

    def find_evidence_entities(
        self, question: str, *, limit: int = 10, include_code: bool = True
    ) -> dict[str, list[dict[str, Any]]]:
        limit = max(1, min(self.config.max_results, limit))
        lq = sanitize_lucene_query(question)
        theorems: list[dict[str, Any]] = []
        algorithms: list[dict[str, Any]] = []
        concepts: list[dict[str, Any]] = []
        code_snippets: list[dict[str, Any]] = []

        if self._has_ft("pgis_theorem_ft"):
            theorems = self._run_read(
                """
                CALL db.index.fulltext.queryNodes('pgis_theorem_ft', $q, {limit: $fetch})
                YIELD node AS t, score
                WHERE t.name IS NOT NULL AND trim(t.name) <> ''
                  AND coalesce(t.statement, '') <> ''
                WITH t, score LIMIT $limit
                OPTIONAL MATCH (p:Paper)-[:PROPOSES]->(t)
                RETURN t.name AS name,
                       t.statement AS statement,
                       round(score, 3) AS score,
                       p.paper_hash AS paper_hash,
                       p.name AS paper_name,
                       p.processed_at AS processed_at,
                       'extracted_theorem' AS evidence_kind
                """,
                {"q": lq, "fetch": min(limit * 3, 40), "limit": limit},
            )

        if self._has_ft("pgis_algorithm_ft"):
            algorithms = self._run_read(
                """
                CALL db.index.fulltext.queryNodes('pgis_algorithm_ft', $q, {limit: $fetch})
                YIELD node AS a, score
                WHERE a.name IS NOT NULL AND trim(a.name) <> ''
                  AND (coalesce(a.pseudocode, '') <> '' OR coalesce(a.invariant, '') <> '')
                WITH a, score LIMIT $limit
                OPTIONAL MATCH (p:Paper)-[:FORMALISES]->(a)
                RETURN a.name AS name,
                       coalesce(a.invariant, '') AS invariant,
                       left(coalesce(a.pseudocode, ''), 900) AS pseudocode,
                       round(score, 3) AS score,
                       p.paper_hash AS paper_hash,
                       p.name AS paper_name,
                       p.processed_at AS processed_at,
                       'extracted_algorithm' AS evidence_kind
                """,
                {"q": lq, "fetch": min(limit * 3, 40), "limit": limit},
            )

        if self._has_ft("pgis_concept_ft"):
            concepts = self._run_read(
                """
                CALL db.index.fulltext.queryNodes('pgis_concept_ft', $q, {limit: $fetch})
                YIELD node AS c, score
                WHERE c.name IS NOT NULL AND size(trim(c.name)) >= 3
                  AND coalesce(c.definition, '') <> ''
                WITH c, score LIMIT $limit
                OPTIONAL MATCH (p:Paper)-[:DEFINES]->(c)
                WITH c, score, collect(DISTINCT {
                    paper_hash: p.paper_hash,
                    paper_name: p.name,
                    processed_at: p.processed_at
                })[0..3] AS papers
                RETURN c.name AS name,
                       c.definition AS definition,
                       round(score, 3) AS score,
                       papers,
                       'extracted_concept' AS evidence_kind
                """,
                {"q": lq, "fetch": min(limit * 3, 40), "limit": limit},
            )

        if include_code and self._has_ft("pgis_code_ft"):
            code_snippets = self._run_read(
                """
                CALL db.index.fulltext.queryNodes('pgis_code_ft', $q, {limit: $fetch})
                YIELD node AS cs, score
                WHERE cs.title IS NOT NULL AND trim(cs.title) <> ''
                WITH cs, score LIMIT $limit
                OPTIONAL MATCH (p:Paper)-[:PROVIDES_CODE]->(cs)
                RETURN cs.title AS title,
                       coalesce(cs.language, 'cpp') AS language,
                       left(coalesce(cs.code, ''), 900) AS code,
                       round(score, 3) AS score,
                       p.paper_hash AS paper_hash,
                       p.name AS paper_name,
                       p.processed_at AS processed_at,
                       'extracted_code' AS evidence_kind
                """,
                {"q": lq, "fetch": min(limit * 2, 20), "limit": max(2, limit // 2)},
            )

        return {
            "theorems": theorems,
            "algorithms": algorithms,
            "concepts": concepts,
            "code_snippets": code_snippets,
        }

    # ── Bounded Connection Discovery (Hub-Protected) ─────────────────────────

    def find_connections(
        self,
        source: str,
        target: str,
        *,
        max_depth: int = 3,
        limit: int = 10,
    ) -> dict[str, Any]:
        max_depth = max(1, min(self.config.max_traversal_depth, int(max_depth)))
        limit = max(1, min(25, int(limit)))
        hub_cap = self.config.max_hub_degree

        src_node = self._resolve_concept(source)
        tgt_node = self._resolve_concept(target)

        # Also support paper hash / paper name endpoints
        if src_node is None or tgt_node is None:
            return self._find_paper_connections(source, target, limit=limit)

        sname, tname = src_node["name"], tgt_node["name"]
        connections: list[dict[str, Any]] = []

        # 1. Direct Concept-Concept links
        direct = self._run_read(
            """
            MATCH (a:Concept {name: $s})-[r:REFERS_TO]-(b:Concept {name: $t})
            RETURN CASE WHEN startNode(r) = a THEN $s ELSE $t END AS from_node,
                   type(r) AS rel,
                   CASE WHEN startNode(r) = a THEN $t ELSE $s END AS to_node
            LIMIT 4
            """,
            {"s": sname, "t": tname},
        )
        for d in direct:
            connections.append(
                {
                    "kind": "direct_concept_link",
                    "hops": 1,
                    "edge_provenance": "inferred_lexical_link",
                    "path": [
                        {"label": "Concept", "name": d["from_node"]},
                        {"rel": d["rel"]},
                        {"label": "Concept", "name": d["to_node"]},
                    ],
                }
            )

        # 2. Shared Papers defining both concepts (strongest scientific link!)
        shared_papers = self._run_read(
            """
            MATCH (a:Concept {name: $s})<-[:DEFINES]-(p:Paper)-[:DEFINES]->(b:Concept {name: $t})
            WHERE p.paper_hash IS NOT NULL
            RETURN DISTINCT p.paper_hash AS paper_hash,
                   p.name AS paper_name,
                   p.processed_at AS processed_at
            LIMIT $limit
            """,
            {"s": sname, "t": tname, "limit": limit},
        )
        for p in shared_papers:
            connections.append(
                {
                    "kind": "co_defined_in_paper",
                    "hops": 2,
                    "edge_provenance": "explicit_extraction",
                    "bridge_paper": p,
                    "path": [
                        {"label": "Concept", "name": sname},
                        {"rel": "DEFINED_BY"},
                        {
                            "label": "Paper",
                            "name": p["paper_name"],
                            "paper_hash": p["paper_hash"],
                        },
                        {"rel": "DEFINES"},
                        {"label": "Concept", "name": tname},
                    ],
                }
            )

        # 3. Shared Algorithms implementing both concepts
        if len(connections) < limit:
            shared_algs = self._run_read(
                """
                MATCH (c1:Concept {name: $s})<-[:IMPLEMENTS]-(a:Algorithm)-[:IMPLEMENTS]->(c2:Concept {name: $t})
                WHERE a.name IS NOT NULL AND trim(a.name) <> ''
                RETURN DISTINCT a.name AS alg_name, coalesce(a.invariant, '') AS invariant
                LIMIT $rem
                """,
                {"s": sname, "t": tname, "rem": max(2, limit - len(connections))},
            )
            for a in shared_algs:
                connections.append(
                    {
                        "kind": "shared_implementing_algorithm",
                        "hops": 2,
                        "edge_provenance": "inferred_lexical_link",
                        "path": [
                            {"label": "Concept", "name": sname},
                            {"rel": "IMPLEMENTED_BY"},
                            {"label": "Algorithm", "name": a["alg_name"]},
                            {"rel": "IMPLEMENTS"},
                            {"label": "Concept", "name": tname},
                        ],
                    }
                )

        # 4. Shared intermediate non-hub Concept (2-hop REFERS_TO or co-paper bridge)
        if len(connections) < limit and max_depth >= 2:
            bridges = self._run_read(
                """
                MATCH (a:Concept {name: $s})-[:REFERS_TO]-(m:Concept)-[:REFERS_TO]-(b:Concept {name: $t})
                WHERE m.name IS NOT NULL
                  AND size(trim(m.name)) >= 4
                  AND m.name <> $s AND m.name <> $t
                  AND COUNT { (m)--() } <= $hub_cap
                RETURN DISTINCT m.name AS mid_name,
                       coalesce(m.definition, '') AS mid_def,
                       COUNT { (m)<-[:DEFINES]-(:Paper) } AS papers
                ORDER BY papers DESC
                LIMIT $rem
                """,
                {
                    "s": sname,
                    "t": tname,
                    "hub_cap": hub_cap,
                    "rem": max(3, limit - len(connections)),
                },
            )
            for m in bridges:
                connections.append(
                    {
                        "kind": "intermediate_concept_bridge",
                        "hops": 2,
                        "edge_provenance": "inferred_lexical_link",
                        "bridge_definition": m["mid_def"][:240],
                        "path": [
                            {"label": "Concept", "name": sname},
                            {"rel": "REFERS_TO"},
                            {"label": "Concept", "name": m["mid_name"]},
                            {"rel": "REFERS_TO"},
                            {"label": "Concept", "name": tname},
                        ],
                    }
                )

        return {
            "found": bool(connections),
            "provenance_legend": {
                "explicit_extraction": "Directly extracted from paper structure (e.g., co-defined in the same paper).",
                "inferred_lexical_link": "Substring match heuristic (REFERS_TO/IMPLEMENTS); discovery aid only, NOT entailment or causal link.",
            },
            "source": {
                "label": "Concept",
                "name": sname,
                "definition": src_node["definition"][:240],
            },
            "target": {
                "label": "Concept",
                "name": tname,
                "definition": tgt_node["definition"][:240],
            },
            "connections": connections[:limit],
            "note": "Hub concepts (degree > max_hub_degree or name < 4 chars) are excluded from intermediate hops to prevent noisy substring bridges.",
        }

    def _find_paper_connections(
        self, source: str, target: str, limit: int
    ) -> dict[str, Any]:
        hub_cap = self.config.max_hub_degree
        rows = self._run_read(
            """
            MATCH (p1:Paper), (p2:Paper)
            WHERE (p1.paper_hash = $s OR p1.name = $s)
              AND (p2.paper_hash = $t OR p2.name = $t)
              AND p1 <> p2
            WITH p1, p2 LIMIT 1
            MATCH (p1)-[:DEFINES]->(c:Concept)<-[:DEFINES]-(p2)
            WHERE c.name IS NOT NULL AND size(trim(c.name)) >= 3
              AND COUNT { (c)--() } <= $hub_cap
            RETURN p1.paper_hash AS p1_hash, p1.name AS p1_name,
                   p2.paper_hash AS p2_hash, p2.name AS p2_name,
                   c.name AS shared_concept, coalesce(c.definition, '') AS definition
            LIMIT $limit
            """,
            {
                "s": source.strip(),
                "t": target.strip(),
                "hub_cap": hub_cap,
                "limit": limit,
            },
        )
        if not rows:
            return {
                "found": False,
                "source": source,
                "target": target,
                "connections": [],
                "note": "No bounded connection found between the specified concepts or papers.",
            }
        return {
            "found": True,
            "source": {
                "label": "Paper",
                "paper_hash": rows[0]["p1_hash"],
                "name": rows[0]["p1_name"],
            },
            "target": {
                "label": "Paper",
                "paper_hash": rows[0]["p2_hash"],
                "name": rows[0]["p2_name"],
            },
            "connections": [
                {
                    "kind": "shared_defined_concept",
                    "hops": 2,
                    "edge_provenance": "explicit_extraction",
                    "concept": r["shared_concept"],
                    "definition": r["definition"][:240],
                }
                for r in rows
            ],
        }
