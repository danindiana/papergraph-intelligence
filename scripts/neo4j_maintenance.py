#!/usr/bin/env python3
"""Opt-in, dry-run-first Neo4j legacy graph compaction utility.

Safely audits (default) and optionally compacts two historical ingestion
artifacts without touching unique scientific content:
  1. Duplicate parallel (Paper)-[:DEFINES]->(Concept) edges caused by an older
     `CREATE` statement before `neo4j_importer.py` switched to `MERGE`.
  2. Duplicate `:Paper` nodes sharing the exact same `paper_hash` (caused by
     pre-2026-11-29 filename-keyed MERGE when PDFs were renamed).

Usage:
  # Read-only audit (safe anytime, default):
  .venv/bin/python scripts/neo4j_maintenance.py audit

  # Opt-in bounded compaction of duplicate DEFINES edges:
  .venv/bin/python scripts/neo4j_maintenance.py dedup-defines --apply --batch-size 500 --max-batches 20

  # Opt-in bounded coalescing of duplicate-hash Paper nodes:
  .venv/bin/python scripts/neo4j_maintenance.py coalesce-papers --apply --limit 100
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Any

from neo4j import GraphDatabase, READ_ACCESS

NEO4J_URI = os.environ.get("NEO4J_URI", "bolt://localhost:7687")
NEO4J_USER = os.environ.get("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = os.environ.get("NEO4J_PASSWORD", "password123")


def _driver():
    drv = GraphDatabase.driver(
        NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD), connection_timeout=5.0
    )
    drv.verify_connectivity()
    return drv


def run_audit(driver) -> dict[str, Any]:
    """Read-only diagnostic of duplicate-hash Paper nodes and sample DEFINES multiplicity."""
    with driver.session(default_access_mode=READ_ACCESS) as s:
        p_stats = (
            s.run(
                """
            MATCH (p:Paper)
            WHERE p.paper_hash IS NOT NULL
            WITH p.paper_hash AS h, count(p) AS cnt
            RETURN count(h) AS distinct_hashes,
                   sum(cnt) AS total_paper_nodes,
                   sum(CASE WHEN cnt > 1 THEN 1 ELSE 0 END) AS duplicated_hash_groups,
                   sum(CASE WHEN cnt > 1 THEN cnt - 1 ELSE 0 END) AS extra_paper_nodes
            """
            )
            .single()
            .data()
        )

        def_total = s.run("MATCH ()-[r:DEFINES]->() RETURN count(r) AS c").single()["c"]
        # Bounded 200-paper sample of parallel DEFINES edge multiplicity
        def_sample = (
            s.run(
                """
            MATCH (p:Paper)
            WITH p LIMIT 200
            MATCH (p)-[r:DEFINES]->(c:Concept)
            WITH p, c, count(r) AS mult
            RETURN count(*) AS distinct_pairs,
                   sum(mult) AS total_edges,
                   sum(CASE WHEN mult > 1 THEN mult - 1 ELSE 0 END) AS redundant_edges
            """
            )
            .single()
            .data()
        )

    return {
        "paper_nodes": p_stats,
        "defines_total_edges": int(def_total),
        "defines_200_paper_sample": def_sample,
    }


def dedup_defines(
    driver, *, apply: bool, batch_size: int, max_batches: int
) -> dict[str, Any]:
    """Deduplicate parallel (Paper)-[r:DEFINES]->(Concept) edges in bounded paper batches."""
    if not apply:
        return {
            "dry_run": True,
            "note": "Pass --apply to delete redundant parallel DEFINES edges (keeps 1 edge per Paper-Concept pair).",
            "audit": run_audit(driver),
        }

    total_deleted = 0
    batches_run = 0
    with driver.session() as s:
        # Fetch paper hashes that have redundant DEFINES edges in bounded chunks
        for _ in range(max_batches):
            res = s.run(
                """
                MATCH (p:Paper)-[r:DEFINES]->(c:Concept)
                WITH p, c, collect(r) AS rels
                WHERE size(rels) > 1
                WITH rels[1..] AS to_delete
                LIMIT $batch
                UNWIND to_delete AS d
                DELETE d
                RETURN count(d) AS deleted
                """,
                {"batch": batch_size},
            ).single()
            deleted = int(res["deleted"] or 0) if res else 0
            batches_run += 1
            total_deleted += deleted
            if deleted == 0:
                break

    return {
        "dry_run": False,
        "batches_run": batches_run,
        "redundant_defines_deleted": total_deleted,
    }


def coalesce_duplicate_papers(driver, *, apply: bool, limit: int) -> dict[str, Any]:
    """Coalesce duplicate `:Paper` nodes sharing identical `paper_hash` without losing outgoing edges."""
    with driver.session(default_access_mode=READ_ACCESS) as s:
        dup_hashes = [
            r["h"]
            for r in s.run(
                """
                MATCH (p:Paper)
                WHERE p.paper_hash IS NOT NULL
                WITH p.paper_hash AS h, count(p) AS cnt
                WHERE cnt > 1
                RETURN h LIMIT $limit
                """,
                {"limit": limit},
            )
        ]

    if not apply:
        return {
            "dry_run": True,
            "candidate_duplicate_hashes": len(dup_hashes),
            "sample_hashes": dup_hashes[:10],
            "note": "Pass --apply to merge outgoing relationships onto the newest node per paper_hash and remove duplicates.",
        }

    coalesced = 0
    with driver.session() as s:
        for h in dup_hashes:
            # Keep the node with the latest processed_at (or longest extras); move explicit edges over
            s.run(
                """
                MATCH (p:Paper {paper_hash: $h})
                WITH p ORDER BY coalesce(p.processed_at, '') DESC, size(coalesce(p.extras, '')) DESC
                WITH collect(p) AS nodes
                WHERE size(nodes) > 1
                WITH nodes[0] AS keep, nodes[1..] AS dups
                UNWIND dups AS d
                OPTIONAL MATCH (d)-[:DEFINES]->(c:Concept)
                FOREACH (_ IN CASE WHEN c IS NOT NULL THEN [1] ELSE [] END | MERGE (keep)-[:DEFINES]->(c))
                WITH keep, d
                OPTIONAL MATCH (d)-[:PROPOSES]->(t:Theorem)
                FOREACH (_ IN CASE WHEN t IS NOT NULL THEN [1] ELSE [] END | MERGE (keep)-[:PROPOSES]->(t))
                WITH keep, d
                OPTIONAL MATCH (d)-[:FORMALISES]->(a:Algorithm)
                FOREACH (_ IN CASE WHEN a IS NOT NULL THEN [1] ELSE [] END | MERGE (keep)-[:FORMALISES]->(a))
                WITH keep, d
                OPTIONAL MATCH (d)-[:PROVIDES_CODE]->(cs:CodeSnippet)
                FOREACH (_ IN CASE WHEN cs IS NOT NULL THEN [1] ELSE [] END | MERGE (keep)-[:PROVIDES_CODE]->(cs))
                WITH keep, d
                OPTIONAL MATCH (d)-[:HAS_DIAGRAM]->(dg:Diagram)
                FOREACH (_ IN CASE WHEN dg IS NOT NULL THEN [1] ELSE [] END | MERGE (keep)-[:HAS_DIAGRAM]->(dg))
                WITH d
                DETACH DELETE d
                """,
                {"h": h},
            ).consume()
            coalesced += 1

    return {
        "dry_run": False,
        "duplicate_hash_groups_coalesced": coalesced,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Opt-in, dry-run-first Neo4j legacy compaction utility."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser(
        "audit", help="Read-only audit of duplicate Paper hashes and DEFINES edges."
    )

    p_def = sub.add_parser("dedup-defines", help="Deduplicate parallel DEFINES edges.")
    p_def.add_argument(
        "--apply",
        action="store_true",
        help="Actually delete redundant edges (default: dry-run).",
    )
    p_def.add_argument("--batch-size", type=int, default=500)
    p_def.add_argument("--max-batches", type=int, default=20)

    p_pap = sub.add_parser(
        "coalesce-papers", help="Coalesce duplicate-hash Paper nodes."
    )
    p_pap.add_argument(
        "--apply",
        action="store_true",
        help="Actually coalesce duplicate nodes (default: dry-run).",
    )
    p_pap.add_argument("--limit", type=int, default=100)

    args = parser.parse_args()
    driver = _driver()
    try:
        if args.cmd == "audit":
            out = run_audit(driver)
        elif args.cmd == "dedup-defines":
            out = dedup_defines(
                driver,
                apply=args.apply,
                batch_size=args.batch_size,
                max_batches=args.max_batches,
            )
        else:
            out = coalesce_duplicate_papers(driver, apply=args.apply, limit=args.limit)
        print(json.dumps(out, indent=2))
        return 0
    finally:
        driver.close()


if __name__ == "__main__":
    raise SystemExit(main())
