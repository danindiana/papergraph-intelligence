#!/usr/bin/env python3
"""Capture a consistent PGIS baseline with explicit counter provenance.

Every counter records: authoritative source, precise definition (the SQL/Cypher
actually executed), sampling timestamp, and whether it counts nodes,
relationships or distinct entities. Nothing here writes to any store.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PAPERS_DB = Path(
    os.environ.get("PAPER_PROCESSOR_DB", "/mnt/nvme_staging/paper_processor_data/papers.db")
)
CONS_DB = Path(
    os.environ.get(
        "PAPER_CONSOLIDATOR_DB", "/mnt/nvme_staging/paper_processor_data/consolidation.db"
    )
)
ENV_FILE = Path.home() / ".config" / "paper_processor" / "pgis.env"


def load_neo4j_password() -> str:
    pw = os.environ.get("NEO4J_PASSWORD", "")
    if pw:
        return pw
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if line.startswith("NEO4J_PASSWORD="):
                return line.split("=", 1)[1].strip().strip("'\"")
    return ""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def ro_uri(path: Path) -> str:
    return f"file:{path}?mode=ro"


class Counters:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def add(
        self,
        key: str,
        value,
        *,
        source: str,
        definition: str,
        unit: str,
        note: str = "",
        error: str = "",
    ) -> None:
        self.rows.append(
            {
                "key": key,
                "value": value,
                "source": source,
                "definition": definition,
                "unit": unit,
                "sampled_at": now(),
                "note": note,
                "error": error,
            }
        )
        status = "ERR" if error else ""
        print(f"  {key:<46} {str(value):>12}  {status}", flush=True)
        if error:
            print(f"      ! {error}", flush=True)


def sqlite_counters(c: Counters, label: str, db: Path, queries: list[tuple]) -> None:
    print(f"\n[{label}] {db}")
    if not db.exists():
        c.add(f"{label}.exists", False, source=str(db), definition="Path.exists()", unit="bool")
        return
    c.add(
        f"{label}.file_size_bytes",
        db.stat().st_size,
        source=str(db),
        definition="stat().st_size",
        unit="bytes",
    )
    conn = sqlite3.connect(ro_uri(db), uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        names = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
            )
        }
        c.add(
            f"{label}.table_count",
            len(names),
            source=str(db),
            definition="count of sqlite_master type in (table,view)",
            unit="tables",
        )
        for key, sql, unit, note in queries:
            # Skip queries whose base table is absent rather than erroring out.
            t0 = time.time()
            try:
                row = conn.execute(sql).fetchone()
                val = row[0] if row else None
                c.add(
                    f"{label}.{key}",
                    val,
                    source=str(db),
                    definition=sql.strip(),
                    unit=unit,
                    note=f"{note} (query {time.time() - t0:.2f}s)".strip(),
                )
            except Exception as exc:  # noqa: BLE001
                c.add(
                    f"{label}.{key}",
                    None,
                    source=str(db),
                    definition=sql.strip(),
                    unit=unit,
                    note=note,
                    error=f"{type(exc).__name__}: {exc}",
                )
    finally:
        conn.close()


def schema_dump(db: Path, out: Path) -> None:
    if not db.exists():
        return
    conn = sqlite3.connect(ro_uri(db), uri=True, timeout=30)
    try:
        lines = []
        for name, typ, sql in conn.execute(
            "SELECT name, type, sql FROM sqlite_master ORDER BY type, name"
        ):
            lines.append(f"-- {typ}: {name}\n{sql or ''};\n")
        out.write_text("\n".join(lines))
        print(f"  schema -> {out.name} ({len(lines)} objects)")
    finally:
        conn.close()


PAPERS_QUERIES = [
    ("papers_total", "SELECT COUNT(*) FROM papers", "rows", "all rows in papers"),
    (
        "papers_distinct_hash",
        "SELECT COUNT(DISTINCT paper_hash) FROM papers",
        "distinct",
        "distinct paper_hash",
    ),
    (
        "papers_completed",
        "SELECT COUNT(*) FROM papers WHERE status='completed'",
        "rows",
        "status completed",
    ),
    (
        "papers_by_status",
        "SELECT group_concat(s||'='||n,', ') FROM (SELECT status s, COUNT(*) n FROM papers GROUP BY status ORDER BY n DESC)",
        "breakdown",
        "full status histogram",
    ),
    (
        "papers_max_updated",
        "SELECT MAX(updated_at) FROM papers",
        "timestamp",
        "most recent paper row update",
    ),
    (
        "papers_max_created",
        "SELECT MAX(created_at) FROM papers",
        "timestamp",
        "most recent paper row insert",
    ),
]

CONS_QUERIES = [
    (
        "consolidated_papers",
        "SELECT COUNT(*) FROM consolidated_papers",
        "rows",
        "papers consolidated into G2+",
    ),
    (
        "canonical_concepts",
        "SELECT COUNT(*) FROM canonical_concepts",
        "rows",
        "canonical concept records",
    ),
    (
        "canonical_distinct_norm_keys",
        "SELECT COUNT(DISTINCT normalized_key) FROM canonical_concepts",
        "distinct",
        "distinct normalized_key",
    ),
    (
        "canonical_dup_key_groups",
        "SELECT COUNT(*) FROM (SELECT normalized_key FROM canonical_concepts GROUP BY normalized_key HAVING COUNT(*)>1)",
        "groups",
        "normalized keys held by >1 canonical record",
    ),
    (
        "canonical_dup_key_records",
        "SELECT COALESCE(SUM(n),0) FROM (SELECT COUNT(*) n FROM canonical_concepts GROUP BY normalized_key HAVING COUNT(*)>1)",
        "rows",
        "canonical records inside duplicate-key groups",
    ),
    (
        "structured_claims",
        "SELECT COUNT(*) FROM scientific_claims",
        "rows",
        "structured scientific claims",
    ),
    (
        "claim_relationships_total",
        "SELECT COUNT(*) FROM claim_relationships",
        "rows",
        "all claim-claim relationship rows",
    ),
    (
        "claim_rel_by_type",
        "SELECT group_concat(t||'='||n,', ') FROM (SELECT rel_type t, COUNT(*) n FROM claim_relationships GROUP BY rel_type ORDER BY n DESC)",
        "breakdown",
        "relationship type histogram",
    ),
    (
        "claim_rel_by_creation_method",
        "SELECT group_concat(m||'='||n,', ') FROM (SELECT COALESCE(creation_method,'(null)') m, COUNT(*) n FROM claim_relationships GROUP BY creation_method ORDER BY n DESC)",
        "breakdown",
        "creation_method histogram = verification provenance",
    ),
    (
        "anomaly_reports",
        "SELECT COUNT(*) FROM anomaly_reports",
        "rows",
        "agent-reported anomalies",
    ),
    (
        "anomaly_by_disposition",
        "SELECT group_concat(d||'='||n,', ') FROM (SELECT COALESCE(disposition,'(null)') d, COUNT(*) n FROM anomaly_reports GROUP BY disposition ORDER BY n DESC)",
        "breakdown",
        "anomaly lifecycle state histogram",
    ),
    (
        "audit_queue_total",
        "SELECT COUNT(*) FROM audit_queue",
        "rows",
        "integrity audit queue depth",
    ),
    (
        "mechanisms",
        "SELECT COUNT(*) FROM mechanisms",
        "rows",
        "formal mechanism records",
    ),
    (
        "concept_senses",
        "SELECT COUNT(*) FROM concept_senses",
        "rows",
        "disambiguated senses",
    ),
]

NEO4J_QUERIES = [
    ("paper_nodes", "MATCH (p:Paper) RETURN count(p) AS v", "nodes", "all :Paper nodes"),
    (
        "paper_distinct_hash",
        "MATCH (p:Paper) RETURN count(DISTINCT p.hash) AS v",
        "distinct",
        "distinct Paper.hash",
    ),
    (
        "theorem_nodes",
        "MATCH (t:Theorem) RETURN count(t) AS v",
        "nodes",
        "all :Theorem nodes",
    ),
    (
        "theorem_distinct_id",
        "MATCH (t:Theorem) RETURN count(DISTINCT t.id) AS v",
        "distinct",
        "distinct Theorem.id",
    ),
    (
        "paper_theorem_rels",
        "MATCH (:Paper)-[r]->(:Theorem) RETURN count(r) AS v",
        "relationships",
        "all Paper->Theorem relationships (any type)",
    ),
    (
        "orphan_theorems",
        "MATCH (t:Theorem) WHERE NOT (:Paper)-[]->(t) RETURN count(t) AS v",
        "nodes",
        "Theorem nodes with no incoming Paper edge",
    ),
    (
        "node_labels",
        "CALL db.labels() YIELD label RETURN collect(label) AS v",
        "labels",
        "all node labels present",
    ),
    (
        "rel_types",
        "CALL db.relationshipTypes() YIELD relationshipType RETURN collect(relationshipType) AS v",
        "types",
        "all relationship types present",
    ),
]


def neo4j_counters(c: Counters) -> None:
    print(f"\n[neo4j] {os.environ.get('NEO4J_URI', 'bolt://localhost:7687')}")
    pw = load_neo4j_password()
    if not pw:
        c.add(
            "neo4j.connected",
            False,
            source="bolt",
            definition="NEO4J_PASSWORD resolution",
            unit="bool",
            error="no NEO4J_PASSWORD available",
        )
        return
    try:
        from neo4j import GraphDatabase
    except ImportError as exc:
        c.add(
            "neo4j.connected",
            False,
            source="bolt",
            definition="import neo4j",
            unit="bool",
            error=str(exc),
        )
        return

    uri = os.environ.get("NEO4J_URI", "bolt://localhost:7687")
    user = os.environ.get("NEO4J_USER", "neo4j")
    driver = GraphDatabase.driver(uri, auth=(user, pw))
    try:
        driver.verify_connectivity()
        c.add(
            "neo4j.connected",
            True,
            source=uri,
            definition="driver.verify_connectivity()",
            unit="bool",
        )
        with driver.session(default_access_mode="READ") as s:
            rec = s.run(
                "CALL dbms.components() YIELD name, versions, edition "
                "RETURN name + ' ' + versions[0] + ' (' + edition + ')' AS v"
            ).single()
            c.add(
                "neo4j.version",
                rec["v"] if rec else None,
                source=uri,
                definition="CALL dbms.components()",
                unit="string",
                note="edition determines whether role-based read-only auth is available",
            )
            for key, cypher, unit, note in NEO4J_QUERIES:
                t0 = time.time()
                try:
                    rec = s.run(cypher).single()
                    val = rec["v"] if rec else None
                    c.add(
                        f"neo4j.{key}",
                        val,
                        source=uri,
                        definition=cypher,
                        unit=unit,
                        note=f"{note} (query {time.time() - t0:.2f}s)",
                    )
                except Exception as exc:  # noqa: BLE001
                    c.add(
                        f"neo4j.{key}",
                        None,
                        source=uri,
                        definition=cypher,
                        unit=unit,
                        note=note,
                        error=f"{type(exc).__name__}: {exc}",
                    )
    except Exception as exc:  # noqa: BLE001
        c.add(
            "neo4j.connected",
            False,
            source=uri,
            definition="driver.verify_connectivity()",
            unit="bool",
            error=f"{type(exc).__name__}: {exc}",
        )
    finally:
        driver.close()


def main() -> int:
    c = Counters()
    started = now()
    print(f"PGIS baseline capture — started {started}")

    sqlite_counters(c, "papers_db", PAPERS_DB, PAPERS_QUERIES)
    sqlite_counters(c, "consolidation_db", CONS_DB, CONS_QUERIES)
    neo4j_counters(c)

    schema_dump(PAPERS_DB, ROOT / "data" / "schema_papers.sql")
    schema_dump(CONS_DB, ROOT / "data" / "schema_consolidation.sql")

    out = {
        "capture_started_at": started,
        "capture_finished_at": now(),
        "host": os.uname().nodename,
        "papers_db": str(PAPERS_DB),
        "consolidation_db": str(CONS_DB),
        "counters": c.rows,
    }
    dest = ROOT / "data" / "baseline_counters.json"
    dest.write_text(json.dumps(out, indent=2, default=str))
    print(f"\nWrote {dest} ({len(c.rows)} counters)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
