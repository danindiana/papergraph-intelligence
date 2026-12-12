#!/usr/bin/env python3
"""Identity-based reconciliation of the Neo4j and SQLite paper populations (§6).

Joins on `paper_hash` — the actual identity property on `:Paper`, confirmed by
sampling node keys (the `:Paper` label carries no `hash` property at all).
Classifies every identifier into one explicit disposition and writes a manifest.

Strictly read-only: SQLite is opened `mode=ro` and Neo4j in a READ session.
"""

from __future__ import annotations

import json
import os
import pathlib
import sqlite3
from collections import Counter
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parent
PAPERS_DB = pathlib.Path(
    os.environ.get("PAPER_PROCESSOR_DB", "/mnt/nvme_staging/paper_processor_data/papers.db")
)
CONS_DB = pathlib.Path(
    os.environ.get(
        "PAPER_CONSOLIDATOR_DB", "/mnt/nvme_staging/paper_processor_data/consolidation.db"
    )
)
ENV = pathlib.Path.home() / ".config" / "paper_processor" / "pgis.env"

#: The five-section predicate DocStore uses to call a paper "complete"
#: (pgis/doc_store.py). Reproduced here so the manifest's notion of complete
#: matches the one the service reports.
COMPLETE_SECTIONS = ("summary", "logic", "cpp", "extras", "diagrams")


def neo4j_password() -> str:
    pw = os.environ.get("NEO4J_PASSWORD", "")
    if pw:
        return pw
    for line in ENV.read_text().splitlines():
        if line.strip().startswith("NEO4J_PASSWORD="):
            return line.split("=", 1)[1].strip().strip("'\"")
    raise SystemExit("NEO4J_PASSWORD unavailable")


def main() -> int:
    started = datetime.now(timezone.utc).isoformat()

    # ── SQLite side ──────────────────────────────────────────────────────────
    pconn = sqlite3.connect(f"file:{PAPERS_DB}?mode=ro", uri=True, timeout=60)
    pconn.row_factory = sqlite3.Row
    sqlite_rows: dict[str, dict] = {}
    for r in pconn.execute(
        "SELECT paper_hash, paper_name, pdf_path, sections_completed, source_corpus, "
        "processed_at, created_at, updated_at FROM papers"
    ):
        sc = r["sections_completed"] or "[]"
        sqlite_rows[r["paper_hash"]] = {
            "paper_name": r["paper_name"],
            "pdf_path": r["pdf_path"],
            "complete": all(s in sc for s in COMPLETE_SECTIONS),
            "sections_completed": sc,
            "source_corpus": r["source_corpus"],
            "processed_at": r["processed_at"],
            "created_at": r["created_at"],
        }
    pconn.close()

    # ── Consolidation side ───────────────────────────────────────────────────
    cconn = sqlite3.connect(f"file:{CONS_DB}?mode=ro", uri=True, timeout=60)
    checkpoints = {r[0] for r in cconn.execute("SELECT paper_hash FROM paper_checkpoints")}
    prov_status = dict(
        cconn.execute("SELECT paper_hash, verification_status FROM provenance_records")
    )
    # pdf_inventory is the local source-recovery asset (§16).
    inventory_hashes = {
        r[0] for r in cconn.execute("SELECT sha256_prefix FROM pdf_inventory")
    } if _has_col(cconn, "pdf_inventory", "sha256_prefix") else set()
    cconn.close()

    # ── Neo4j side ───────────────────────────────────────────────────────────
    from neo4j import GraphDatabase

    driver = GraphDatabase.driver("bolt://localhost:7687", auth=("neo4j", neo4j_password()))
    neo_rows: dict[str, dict] = {}
    neo_null_hash = 0
    neo_dup_hash = Counter()
    try:
        with driver.session(default_access_mode="READ") as s:
            for rec in s.run(
                "MATCH (p:Paper) RETURN p.paper_hash AS h, p.name AS name, "
                "p.processed_at AS processed_at, p.pdf_path AS pdf_path, "
                "p.relationships_synced AS synced"
            ):
                h = rec["h"]
                if not h:
                    neo_null_hash += 1
                    continue
                neo_dup_hash[h] += 1
                neo_rows.setdefault(
                    h,
                    {
                        "name": rec["name"],
                        "processed_at": rec["processed_at"],
                        "pdf_path": rec["pdf_path"],
                        "relationships_synced": rec["synced"],
                    },
                )
    finally:
        driver.close()

    duplicates = {h: n for h, n in neo_dup_hash.items() if n > 1}

    # ── Classify ─────────────────────────────────────────────────────────────
    all_hashes = set(sqlite_rows) | set(neo_rows)
    dispositions: dict[str, str] = {}
    manifest: list[dict] = []

    for h in sorted(all_hashes):
        in_sql = h in sqlite_rows
        in_neo = h in neo_rows
        has_ckpt = h in checkpoints
        srow = sqlite_rows.get(h, {})

        if in_sql and in_neo:
            if not srow.get("complete"):
                disp = "present_both_sqlite_incomplete"
            elif has_ckpt:
                disp = "present_both_complete_consolidated"
            else:
                disp = "present_both_complete_awaiting_consolidation"
        elif in_neo and not in_sql:
            disp = "neo4j_only"
        else:
            disp = "sqlite_only"

        if h in duplicates:
            disp = "duplicate_neo4j_identity"

        dispositions[h] = disp
        manifest.append(
            {
                "paper_hash": h,
                "disposition": disp,
                "in_sqlite": in_sql,
                "in_neo4j": in_neo,
                "has_consolidation_checkpoint": has_ckpt,
                "sqlite_complete": srow.get("complete"),
                "provenance_verification_status": prov_status.get(h, ""),
                "neo4j_node_count": neo_dup_hash.get(h, 0),
                "name": srow.get("paper_name") or (neo_rows.get(h) or {}).get("name") or "",
                "neo4j_processed_at": (neo_rows.get(h) or {}).get("processed_at") or "",
                "sqlite_created_at": srow.get("created_at") or "",
            }
        )

    counts = Counter(dispositions.values())

    # Neo4j-only characterisation: are these an older population?
    neo_only = [m for m in manifest if m["disposition"] == "neo4j_only"]
    neo_only_dates = sorted(
        m["neo4j_processed_at"] for m in neo_only if m["neo4j_processed_at"]
    )
    both_dates = sorted(
        m["neo4j_processed_at"]
        for m in manifest
        if m["in_sqlite"] and m["in_neo4j"] and m["neo4j_processed_at"]
    )

    summary = {
        "captured_at": started,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "join_key": "paper_hash",
        "join_key_note": (
            "The :Paper label carries `paper_hash`, not `hash`. A query on p.hash returns 0 "
            "distinct values with a server-side 'property key does not exist' warning, which "
            "is why naive reconciliation on that key fails."
        ),
        "totals": {
            "sqlite_papers": len(sqlite_rows),
            "neo4j_paper_nodes": sum(neo_dup_hash.values()) + neo_null_hash,
            "neo4j_distinct_paper_hash": len(neo_rows),
            "neo4j_nodes_with_null_paper_hash": neo_null_hash,
            "neo4j_duplicate_hash_groups": len(duplicates),
            "consolidation_checkpoints": len(checkpoints),
            "union_distinct_identities": len(all_hashes),
            "intersection": counts["present_both_sqlite_incomplete"]
            + counts["present_both_complete_consolidated"]
            + counts["present_both_complete_awaiting_consolidation"],
        },
        "dispositions": dict(counts),
        "neo4j_only_processed_at_range": (
            {"min": neo_only_dates[0], "max": neo_only_dates[-1], "n_dated": len(neo_only_dates)}
            if neo_only_dates
            else {"n_dated": 0}
        ),
        "present_both_processed_at_range": (
            {"min": both_dates[0], "max": both_dates[-1], "n_dated": len(both_dates)}
            if both_dates
            else {"n_dated": 0}
        ),
        "pdf_inventory_prefixes": len(inventory_hashes),
    }

    (ROOT / "data" / "reconciliation_summary.json").write_text(
        json.dumps(summary, indent=2, default=str)
    )
    with (ROOT / "data" / "reconciliation_manifest.jsonl").open("w") as f:
        for m in manifest:
            f.write(json.dumps(m, default=str) + "\n")

    print(json.dumps(summary, indent=2, default=str))
    print(f"\nmanifest rows: {len(manifest)} -> data/reconciliation_manifest.jsonl")
    return 0


def _has_col(conn: sqlite3.Connection, table: str, col: str) -> bool:
    try:
        return any(r[1] == col for r in conn.execute(f"PRAGMA table_info({table})"))
    except Exception:
        return False


if __name__ == "__main__":
    raise SystemExit(main())
