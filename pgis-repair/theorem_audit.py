#!/usr/bin/env python3
"""Stratified theorem integrity sampling frame and audit (§25).

Two things §25 asks for that the December 11 audit could not have had:

1. A **reconciled** sampling frame. 54,163 theorem *nodes* against 66,009
   paper→theorem *relationships* are different populations differing by ~18 %;
   the frame must say which it samples and report inclusion probabilities.
2. **Stratification on source availability.** `STORE-RECONCILIATION.md` R3
   establishes that 10,921 theorem nodes (20.2 %) are attributed only to papers
   whose original PDFs no longer exist. A uniform sample hits that stratum ~1 in
   5 and can only return "inaccessible", so pooling it with verifiable strata
   would corrupt any population estimate in both directions.

This script builds the frame, draws a reproducible stratified sample
(seed 20261211, matching the earlier audit), and records per-record source
availability under the §15 taxonomy. It performs **no** network access and
makes **no** claim about whether a theorem is supported — that requires reading
the source, and the point of the frame is to establish for which records that is
even possible.

Read-only against Neo4j and both SQLite stores.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import random
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone

ROOT = pathlib.Path(__file__).resolve().parent
SEED = 20261211

PAPERS_DB = pathlib.Path(
    os.environ.get("PAPER_PROCESSOR_DB", "/mnt/nvme_staging/paper_processor_data/papers.db")
)
CONS_DB = pathlib.Path(
    os.environ.get(
        "PAPER_CONSOLIDATOR_DB", "/mnt/nvme_staging/paper_processor_data/consolidation.db"
    )
)
ENV = pathlib.Path.home() / ".config" / "paper_processor" / "pgis.env"

# §15 source availability taxonomy, restricted to the states decidable locally.
SRC_ORIGINAL_PDF = "ORIGINAL_PDF_AVAILABLE"
SRC_VERIFIED_OCR = "VERIFIED_OCR_AVAILABLE"
SRC_EXTRACTED_ONLY = "EXTRACTED_SUMMARY_ONLY"
SRC_LOCATOR = "SOURCE_LOCATOR_AVAILABLE"
SRC_UNAVAILABLE = "SOURCE_UNAVAILABLE"
SRC_UNRESOLVED = "SOURCE_IDENTITY_UNRESOLVED"


def neo4j_password() -> str:
    pw = os.environ.get("NEO4J_PASSWORD", "")
    if pw:
        return pw
    for line in ENV.read_text().splitlines():
        if line.strip().startswith("NEO4J_PASSWORD="):
            return line.split("=", 1)[1].strip().strip("'\"")
    raise SystemExit("NEO4J_PASSWORD unavailable")


def build_frame() -> dict:
    """Enumerate every theorem node with its attribution and source status."""
    from neo4j import GraphDatabase

    # ── local source-availability inputs ────────────────────────────────────
    pconn = sqlite3.connect(f"file:{PAPERS_DB}?mode=ro", uri=True, timeout=120)
    sqlite_papers = {r[0] for r in pconn.execute("SELECT paper_hash FROM papers")}
    ocr_papers = {r[0] for r in pconn.execute("SELECT DISTINCT paper_hash FROM ocr_cache")}
    pdf_paths = dict(pconn.execute("SELECT paper_hash, pdf_path FROM papers"))
    pconn.close()

    cconn = sqlite3.connect(f"file:{CONS_DB}?mode=ro", uri=True, timeout=120)
    inventory = {r[0] for r in cconn.execute("SELECT paper_hash FROM pdf_inventory")}
    cconn.close()

    # On-disk existence is the decisive test; cache per path since many
    # theorems share a paper.
    exists_cache: dict[str, bool] = {}

    def pdf_on_disk(h: str) -> bool:
        p = pdf_paths.get(h) or ""
        if not p:
            return False
        if p not in exists_cache:
            exists_cache[p] = os.path.exists(p)
        return exists_cache[p]

    def classify_source(hashes: list[str]) -> str:
        """Best source state across all papers attributed to this theorem."""
        if not hashes:
            return SRC_UNRESOLVED
        best = SRC_UNAVAILABLE
        rank = {
            SRC_UNRESOLVED: 0,
            SRC_UNAVAILABLE: 1,
            SRC_LOCATOR: 2,
            SRC_EXTRACTED_ONLY: 3,
            SRC_VERIFIED_OCR: 4,
            SRC_ORIGINAL_PDF: 5,
        }
        for h in hashes:
            if pdf_on_disk(h):
                s = SRC_ORIGINAL_PDF
            elif h in ocr_papers:
                s = SRC_VERIFIED_OCR
            elif h in sqlite_papers:
                s = SRC_EXTRACTED_ONLY
            elif h in inventory:
                s = SRC_LOCATOR
            else:
                s = SRC_UNAVAILABLE
            if rank[s] > rank[best]:
                best = s
        return best

    driver = GraphDatabase.driver("bolt://localhost:7687", auth=("neo4j", neo4j_password()))
    records: list[dict] = []
    try:
        with driver.session(default_access_mode="READ") as s:
            # elementId gives a stable per-node key; :Theorem carries no id
            # property, which is itself a finding (see AUDIT notes).
            rows = s.run(
                """
                MATCH (t:Theorem)
                OPTIONAL MATCH (p:Paper)-[r]->(t)
                RETURN elementId(t)      AS eid,
                       t.name            AS name,
                       t.statement       AS statement,
                       collect(DISTINCT p.paper_hash) AS hashes,
                       collect(DISTINCT type(r))      AS rel_types,
                       count(r)          AS n_rels
                """
            )
            for rec in rows:
                hashes = [h for h in (rec["hashes"] or []) if h]
                stmt = rec["statement"] or ""
                records.append(
                    {
                        "eid": rec["eid"],
                        "name": rec["name"] or "",
                        "statement": stmt,
                        "paper_hashes": hashes,
                        "n_papers": len(hashes),
                        "n_relationships": rec["n_rels"],
                        "rel_types": sorted(t for t in (rec["rel_types"] or []) if t),
                        "source_availability": classify_source(hashes),
                        "statement_len": len(stmt),
                        "statement_truncated": bool(stmt) and not stmt.rstrip().endswith((".", "}", ")", "$")),
                        "statement_empty": not stmt.strip(),
                    }
                )
    finally:
        driver.close()
    return {"records": records}


def stratify(rec: dict) -> str:
    """Stratum = source availability × whether it is verifiable at all.

    Source availability is the dominant factor in whether an audit can reach a
    verdict, so it defines the strata rather than being a covariate.
    """
    sa = rec["source_availability"]
    if sa in (SRC_ORIGINAL_PDF, SRC_VERIFIED_OCR):
        return "verifiable_local_source"
    if sa == SRC_EXTRACTED_ONLY:
        return "extracted_text_only"
    if sa == SRC_LOCATOR:
        return "recoverable_locator_only"
    return "source_permanently_unavailable"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample-size", type=int, default=100)
    args = ap.parse_args()

    started = datetime.now(timezone.utc).isoformat()
    print("Building theorem sampling frame ...", flush=True)
    frame = build_frame()
    records = frame["records"]
    print(f"  theorem nodes enumerated: {len(records)}", flush=True)

    # ── frame reconciliation (§25) ───────────────────────────────────────────
    total_rels = sum(r["n_relationships"] for r in records)
    orphans = [r for r in records if r["n_papers"] == 0]
    multi = [r for r in records if r["n_papers"] > 1]
    by_stratum: dict[str, list[dict]] = {}
    for r in records:
        by_stratum.setdefault(stratify(r), []).append(r)

    frame_report = {
        "captured_at": started,
        "seed": SEED,
        "frame_definition": (
            "One row per :Theorem NODE (not per paper-theorem relationship). The two "
            "populations differ: node count vs relationship count below."
        ),
        "theorem_nodes": len(records),
        "paper_theorem_relationships": total_rels,
        "frame_ratio_rels_per_node": round(total_rels / max(1, len(records)), 4),
        "orphan_theorems_no_paper": len(orphans),
        "multi_paper_attributed": len(multi),
        "max_papers_per_theorem": max((r["n_papers"] for r in records), default=0),
        "theorem_nodes_lack_stable_id_property": True,
        "theorem_id_note": (
            ":Theorem nodes carry no id/uuid property; only name and statement (plus fx/fy "
            "layout coords). elementId() is used as the frame key, which is stable only while "
            "the node is not recreated. Any longitudinal audit needs a real theorem id."
        ),
        "statement_empty": sum(1 for r in records if r["statement_empty"]),
        "statement_possibly_truncated": sum(1 for r in records if r["statement_truncated"]),
        "source_availability_distribution": dict(
            Counter(r["source_availability"] for r in records)
        ),
        "relationship_type_distribution": dict(
            Counter(t for r in records for t in r["rel_types"])
        ),
        "strata": {
            k: {
                "population": len(v),
                "share": round(len(v) / max(1, len(records)), 4),
            }
            for k, v in sorted(by_stratum.items())
        },
    }

    # ── reproducible stratified sample ──────────────────────────────────────
    # Proportional allocation with a floor of 5 per stratum so small strata are
    # represented; the resulting disproportionality is corrected by the weights
    # reported below, per §25.
    rng = random.Random(SEED)
    n = args.sample_size
    alloc: dict[str, int] = {}
    for k, v in sorted(by_stratum.items()):
        alloc[k] = max(5, round(n * len(v) / len(records))) if v else 0
    # Trim the largest stratum so the total matches the requested size.
    while sum(alloc.values()) > n:
        k = max(alloc, key=lambda x: alloc[x])
        alloc[k] -= 1

    sample: list[dict] = []
    for k, take in sorted(alloc.items()):
        pool = sorted(by_stratum[k], key=lambda r: r["eid"])
        chosen = rng.sample(pool, min(take, len(pool)))
        for r in chosen:
            row = dict(r)
            row["stratum"] = k
            row["stratum_population"] = len(pool)
            row["stratum_sampled"] = min(take, len(pool))
            # Inclusion probability and the weight needed to project back.
            row["inclusion_probability"] = round(row["stratum_sampled"] / len(pool), 8)
            row["sampling_weight"] = round(len(pool) / row["stratum_sampled"], 6)
            # Assessment is deliberately left open: deciding support requires
            # reading the source, which this script never does.
            row["assessment"] = (
                "INACCESSIBLE_ORIGINAL_SOURCE"
                if k == "source_permanently_unavailable"
                else "PENDING_SOURCE_REVIEW"
            )
            sample.append(row)

    frame_report["sample"] = {
        "requested_size": n,
        "actual_size": len(sample),
        "allocation": alloc,
        "allocation_note": (
            "Proportional with a floor of 5 per stratum, so allocation is disproportionate. "
            "Population estimates MUST apply sampling_weight per record; an unweighted mean "
            "over this sample is not a population estimate."
        ),
        "determinism": (
            f"random.Random({SEED}).sample over each stratum sorted by elementId; "
            "re-running on an unchanged graph reproduces the same sample."
        ),
        "a_priori_inaccessible": sum(
            1 for r in sample if r["assessment"] == "INACCESSIBLE_ORIGINAL_SOURCE"
        ),
        "pending_source_review": sum(
            1 for r in sample if r["assessment"] == "PENDING_SOURCE_REVIEW"
        ),
    }
    frame_report["fabrication_rate_note"] = (
        "No fabrication rate is computed. §25 forbids deriving one from LLM heuristic "
        "classification, and the only verdict reachable without reading sources is "
        "'inaccessible'. This artifact establishes who CAN be audited, with weights."
    )

    (ROOT / "data" / "theorem_frame_summary.json").write_text(
        json.dumps(frame_report, indent=2, default=str)
    )
    with (ROOT / "data" / "theorem_sample.jsonl").open("w") as f:
        for r in sample:
            f.write(json.dumps(r, default=str) + "\n")
    # The full frame is large; store a digest plus a compact index.
    with (ROOT / "data" / "theorem_frame.jsonl").open("w") as f:
        for r in records:
            f.write(
                json.dumps(
                    {
                        "eid": r["eid"],
                        "name": r["name"],
                        "n_papers": r["n_papers"],
                        "source_availability": r["source_availability"],
                        "stratum": stratify(r),
                    },
                    default=str,
                )
                + "\n"
            )

    digest = hashlib.sha256(
        (ROOT / "data" / "theorem_sample.jsonl").read_bytes()
    ).hexdigest()
    frame_report["sample_sha256"] = digest
    (ROOT / "data" / "theorem_frame_summary.json").write_text(
        json.dumps(frame_report, indent=2, default=str)
    )

    print(json.dumps({k: v for k, v in frame_report.items() if k != "sample"}, indent=2, default=str))
    print("\nsample:", json.dumps(frame_report["sample"], indent=2, default=str))
    print(f"\nsample sha256: {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
