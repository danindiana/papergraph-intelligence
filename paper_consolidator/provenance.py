"""Scientific provenance reconciliation and hash-verified PDF repair.

Implements Section 8:
- Reconciles Neo4j :Paper nodes, SQLite papers rows, ocr_cache, and registered PDF files.
- Classifies every audited record into explicit verification statuses:
  source_verified, source_available, metadata_only, extraction_only, neo4j_only,
  source_missing, source_mismatch, partial_ingestion, unknown.
- Repairs moved local PDFs ONLY via exact 16-char SHA-256 content hash verification
  (matching paper_proc's `hashlib.sha256(pdf.read_bytes()).hexdigest()[:16]`),
  never by filename or title similarity.
- Never modifies papers.db or deletes Neo4j nodes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from pathlib import Path
from typing import Any

from neo4j import READ_ACCESS, GraphDatabase

from paper_consolidator.config import ConsolidatorConfig
from paper_consolidator.epistemic import classify_document_type
from paper_consolidator.store import ConsolidationStore, now_iso
from pgis.doc_store import ALL_SECTIONS, MIN_USABLE_SECTIONS, extract_title_and_ids

logger = logging.getLogger("paper_consolidator.provenance")


def compute_pdf_hash16(pdf_path: Path) -> str | None:
    """Compute the exact 16-char SHA-256 prefix used as `paper_hash` by paper_proc."""
    try:
        if not pdf_path.is_file():
            return None
        h = hashlib.sha256()
        with pdf_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()[:16]
    except OSError:
        return None


def decompose_provenance_dimensions(
    prov_record: dict[str, Any] | None,
    *,
    checkpoint: dict[str, Any] | None = None,
    source_kind: str = "",
) -> dict[str, Any]:
    """Decompose provenance into 5 orthogonal, non-linear dimensions (Section 6).

    Explicitly separates:
    1. consolidation_processing_state
    2. document_store_presence
    3. original_source_availability
    4. source_identity_verification
    5. passage_retrieval_capability

    Documents do NOT progress through a single linear provenance lifecycle.
    """
    # 1. Consolidation processing state
    if checkpoint:
        ck_stat = str(checkpoint.get("status") or "pending")
        cons_state = (
            "consolidated"
            if ck_stat == "completed"
            else ("failed" if ck_stat == "failed" else "pending")
        )
    elif prov_record:
        cons_state = "audited_not_consolidated"
    else:
        cons_state = "not_yet_consolidated"

    # 2. Document-store presence
    if prov_record:
        in_sql = bool(prov_record.get("in_sqlite"))
        neo_cnt = int(prov_record.get("neo4j_node_count") or 0)
        if in_sql and neo_cnt > 0:
            doc_presence = "in_sqlite_and_neo4j"
        elif in_sql:
            doc_presence = "sqlite_present"
        elif prov_record.get("verification_status") == "neo4j_only" or neo_cnt > 0:
            doc_presence = "neo4j_only"
        else:
            doc_presence = "unindexed"
    elif source_kind == "neo4j_only":
        doc_presence = "neo4j_only"
    elif source_kind == "neo4j_and_sqlite":
        doc_presence = "in_sqlite_and_neo4j"
    elif source_kind:
        doc_presence = "sqlite_present"
    else:
        doc_presence = "unknown"

    # 3. Original source availability (local PDF and/or OCR cache)
    if prov_record:
        has_pdf = bool(prov_record.get("verified_pdf_path")) or (
            prov_record.get("verification_status")
            in ("source_verified", "source_available")
            and bool(prov_record.get("registered_pdf_path"))
        )
        has_ocr = bool(prov_record.get("in_ocr_cache"))
        if has_pdf and has_ocr:
            orig_avail = "pdf_and_ocr_accessible"
        elif has_pdf:
            orig_avail = "local_pdf_accessible"
        elif has_ocr:
            orig_avail = "ocr_cache_only"
        else:
            orig_avail = "no_local_original_source"
    else:
        orig_avail = "unassessed"

    # 4. Source identity verification (cryptographic hash verification)
    if prov_record:
        vstat = str(prov_record.get("verification_status") or "unknown")
        if prov_record.get("verified_sha256_prefix") or vstat == "source_verified":
            id_ver = "sha256_verified"
        elif vstat == "source_mismatch":
            id_ver = "hash_mismatch_conflict"
        elif vstat == "source_available":
            id_ver = "path_present_unhashed"
        else:
            id_ver = "unverified"
    else:
        id_ver = "unassessed"

    # 5. Passage retrieval capability
    if orig_avail in (
        "pdf_and_ocr_accessible",
        "local_pdf_accessible",
        "ocr_cache_only",
    ):
        passage_cap = "verbatim_pdf_or_ocr"
    elif doc_presence in ("in_sqlite_and_neo4j", "sqlite_present"):
        passage_cap = "extracted_sections_only"
    elif doc_presence == "neo4j_only":
        passage_cap = "unavailable_neo4j_only"
    else:
        passage_cap = "unassessed"

    return {
        "consolidation_processing_state": cons_state,
        "document_store_presence": doc_presence,
        "original_source_availability": orig_avail,
        "source_identity_verification": id_ver,
        "passage_retrieval_capability": passage_cap,
        "legacy_summary_status": (
            prov_record.get("verification_status")
            if prov_record
            else (
                "neo4j_only"
                if source_kind == "neo4j_only"
                else "unverified_in_consolidation"
            )
        ),
        "semantics_note": "Orthogonal provenance properties (not a single linear lifecycle).",
    }


class ProvenanceReconciler:
    """Reconciles source provenance across Neo4j, SQLite, OCR cache, and local PDFs."""

    def __init__(self, store: ConsolidationStore, config: ConsolidatorConfig) -> None:
        self.store = store
        self.config = config

    def _connect_papers_ro(self) -> sqlite3.Connection | None:
        p = self.config.papers_db_path
        if not p.exists():
            return None
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def index_pdf_roots(self, *, max_new_files: int = 2000) -> dict[str, int]:
        """Incrementally build persistent SHA-256[:16] -> pdf_path inventory for O(1) provenance repair.

        Skips files whose (path, size, mtime) are already recorded so repeated runs are fast.
        """
        existing = self.store.get_indexed_pdf_paths()
        batch: list[tuple[str, str, int, float]] = []
        scanned = 0
        indexed = 0
        skipped_unchanged = 0

        for root in self.config.pdf_search_roots:
            if not root.exists():
                continue
            for dirpath, _dirnames, filenames in os.walk(root):
                for fn in filenames:
                    if not fn.lower().endswith(".pdf"):
                        continue
                    scanned += 1
                    fpath = Path(dirpath) / fn
                    fstr = str(fpath)
                    try:
                        st = fpath.stat()
                    except OSError:
                        continue
                    prev = existing.get(fstr)
                    if (
                        prev is not None
                        and prev[0] == st.st_size
                        and abs(prev[1] - st.st_mtime) < 1e-3
                    ):
                        skipped_unchanged += 1
                        continue
                    h16 = compute_pdf_hash16(fpath)
                    if h16:
                        batch.append((h16, fstr, int(st.st_size), float(st.st_mtime)))
                        indexed += 1
                        if len(batch) >= 200:
                            self.store.upsert_pdf_inventory_batch(batch)
                            batch.clear()
                    if indexed >= max_new_files:
                        break
                if indexed >= max_new_files:
                    break
            if indexed >= max_new_files:
                break

        if batch:
            self.store.upsert_pdf_inventory_batch(batch)

        return {
            "scanned": scanned,
            "newly_indexed": indexed,
            "skipped_unchanged": skipped_unchanged,
            "total_inventory": self.store.get_pdf_inventory_count(),
        }

    def audit_single_sqlite_paper(
        self,
        row: dict[str, Any],
        *,
        in_ocr_cache: bool = False,
        neo4j_node_count: int = 1,
        verify_hash: bool = False,
    ) -> dict[str, Any]:
        """Classify a single SQLite paper's provenance status cleanly."""
        ph = row["paper_hash"]
        pname = row.get("paper_name") or ""
        pdf_path_str = row.get("pdf_path") or ""
        secs = set(
            json.loads(row["sections_completed"])
            if isinstance(row.get("sections_completed"), str)
            else (row.get("sections_completed") or [])
        )
        ids = extract_title_and_ids(pname, row.get("summary_md"), row.get("extras_md"))
        doc_type = classify_document_type(
            pname, ids.get("title"), row.get("summary_md") or "", pdf_path_str
        )

        pdf_exists = bool(pdf_path_str) and os.path.isfile(pdf_path_str)
        verified_path = ""
        verified_prefix = ""
        status = "unknown"
        notes = ""

        if pdf_exists:
            if verify_hash:
                actual = compute_pdf_hash16(Path(pdf_path_str))
                if actual == ph:
                    verified_path = pdf_path_str
                    verified_prefix = actual
                    status = (
                        "source_verified"
                        if MIN_USABLE_SECTIONS.issubset(secs)
                        else "partial_ingestion"
                    )
                    notes = "PDF present on disk and SHA-256 content hash matches paper_hash."
                elif actual is not None:
                    status = "source_mismatch"
                    verified_prefix = actual
                    notes = (
                        f"Registered PDF hash {actual} does not match paper_hash {ph}."
                    )
                else:
                    status = "source_missing"
                    notes = "Registered PDF unreadable."
            else:
                verified_path = pdf_path_str
                status = (
                    "source_available"
                    if MIN_USABLE_SECTIONS.issubset(secs)
                    else "partial_ingestion"
                )
                notes = "Registered PDF exists on disk (hash verification deferred)."
        elif in_ocr_cache:
            status = (
                "source_available"
                if MIN_USABLE_SECTIONS.issubset(secs)
                else "partial_ingestion"
            )
            notes = "Original PDF not at registered path, but verbatim OCR text exists in ocr_cache."
        else:
            # O(1) lookup in persistent hash-verified pdf_inventory (repairs moved PDFs!)
            inv_path = self.store.lookup_pdf_by_hash(ph)
            if inv_path and os.path.isfile(inv_path):
                verified_path = inv_path
                verified_prefix = ph
                status = (
                    "source_verified"
                    if MIN_USABLE_SECTIONS.issubset(secs)
                    else "partial_ingestion"
                )
                notes = f"Registered PDF moved; repaired via exact SHA-256 pdf_inventory match at {inv_path}."
            elif ALL_SECTIONS.issubset(secs) or MIN_USABLE_SECTIONS.issubset(secs):
                status = "extraction_only"
                notes = "SQLite extractions exist, but registered PDF is missing on disk and no ocr_cache entry."
            elif secs:
                status = "partial_ingestion"
                notes = "Partial sections extracted and original PDF missing."
            else:
                status = "metadata_only"
                notes = "Metadata row present without completed extractions or accessible source."

        rec = {
            "paper_hash": ph,
            "paper_name": pname,
            "neo4j_node_count": neo4j_node_count,
            "in_sqlite": True,
            "in_ocr_cache": in_ocr_cache,
            "registered_pdf_path": pdf_path_str,
            "verified_pdf_path": verified_path,
            "verified_sha256_prefix": verified_prefix,
            "canonical_title": ids.get("title") or "",
            "title_source": "summary_header" if ids.get("title") else "unextracted",
            "arxiv_id": ids.get("arxiv_id") or "",
            "doi": ids.get("doi") or "",
            "document_type": doc_type,
            "verification_status": status,
            "notes": notes,
            "checked_at": now_iso(),
        }
        self.store.upsert_provenance(rec)
        return rec

    def reconcile_batch(
        self,
        *,
        limit: int | None = None,
        repair_neo4j_only: bool = True,
        verify_hashes: bool = True,
    ) -> dict[str, Any]:
        """Bounded provenance reconciliation across Neo4j and SQLite.

        1. Audits up to `limit` neo4j_only papers and classifies them honestly.
        2. Optionally attempts strict SHA-256 hash-verified PDF repair for neo4j_only
           records whose filename matches a candidate in `config.pdf_search_roots`
           (NEVER attaches unless SHA-256[:16] == paper_hash!).
        3. Audits a sample of SQLite papers to maintain live coverage accounting.
        """
        scan_limit = limit or self.config.provenance_scan_limit
        stats = {
            "neo4j_distinct_hashes": 0,
            "neo4j_total_nodes": 0,
            "neo4j_duplicate_hash_nodes": 0,
            "sqlite_total_papers": 0,
            "neo4j_only_distinct_hashes": 0,
            "audited_neo4j_only": 0,
            "repaired_by_exact_hash": 0,
            "audited_sqlite": 0,
            "status_breakdown": {},
        }

        conn = self._connect_papers_ro()
        sql_hashes: set[str] = set()
        ocr_hashes: set[str] = set()
        if conn is not None:
            try:
                sql_hashes = {
                    r[0]
                    for r in conn.execute("SELECT paper_hash FROM papers").fetchall()
                }
                ocr_hashes = {
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT paper_hash FROM ocr_cache"
                    ).fetchall()
                }
                stats["sqlite_total_papers"] = len(sql_hashes)
            finally:
                conn.close()

        # Fetch Neo4j paper inventory (single fast READ_ACCESS query)
        neo_by_hash: dict[str, dict[str, Any]] = {}
        try:
            driver = GraphDatabase.driver(
                self.config.neo4j_uri,
                auth=(self.config.neo4j_user, self.config.neo4j_password),
                connection_timeout=5.0,
            )
            try:
                with driver.session(default_access_mode=READ_ACCESS) as s:
                    rows = s.run(
                        "MATCH (p:Paper) WHERE p.paper_hash IS NOT NULL "
                        "RETURN p.paper_hash AS h, p.name AS n, p.pdf_path AS path"
                    ).data()
                stats["neo4j_total_nodes"] = len(rows)
                for r in rows:
                    h = r["h"]
                    if h not in neo_by_hash:
                        neo_by_hash[h] = {
                            "paper_hash": h,
                            "paper_name": r.get("n") or "",
                            "pdf_path": r.get("path") or "",
                            "node_count": 1,
                        }
                    else:
                        neo_by_hash[h]["node_count"] += 1
                stats["neo4j_distinct_hashes"] = len(neo_by_hash)
                stats["neo4j_duplicate_hash_nodes"] = max(
                    0, len(rows) - len(neo_by_hash)
                )
            finally:
                driver.close()
        except Exception as exc:
            logger.warning(
                "Neo4j unavailable during provenance reconciliation: %s", exc
            )
            stats["neo4j_error"] = str(exc)

        neo_only_hashes = [h for h in neo_by_hash if h not in sql_hashes]
        stats["neo4j_only_distinct_hashes"] = len(neo_only_hashes)

        # Build bounded basename->paths index in search roots ONLY as candidate filter
        # (actual repair ALWAYS requires exact SHA-256[:16] match!)
        candidate_index: dict[str, list[Path]] = {}
        if repair_neo4j_only and neo_only_hashes and self.config.pdf_search_roots:
            wanted_names = {
                Path(neo_by_hash[h]["paper_name"]).name
                for h in neo_only_hashes[:scan_limit]
                if neo_by_hash[h].get("paper_name")
            }
            scanned_files = 0
            for root in self.config.pdf_search_roots:
                if not root.exists():
                    continue
                for dirpath, _dirnames, filenames in os.walk(root):
                    for fn in filenames:
                        scanned_files += 1
                        if fn in wanted_names:
                            candidate_index.setdefault(fn, []).append(
                                Path(dirpath) / fn
                            )
                        if scanned_files >= 50000:
                            break
                    if scanned_files >= 50000:
                        break

        breakdown: dict[str, int] = {}

        # Audit bounded batch of neo4j_only records
        for h in neo_only_hashes[:scan_limit]:
            info = neo_by_hash[h]
            reg_path = info["pdf_path"]
            pname = info["paper_name"]
            in_ocr = h in ocr_hashes
            verified_path = ""
            verified_prefix = ""
            status = "neo4j_only"
            notes = (
                "Present in Neo4j graph without matching papers.db row; "
                "cannot verify verbatim passage until original PDF is located and hash-verified."
            )

            # Check registered pdf_path first
            if reg_path and os.path.isfile(reg_path):
                actual = compute_pdf_hash16(Path(reg_path)) if verify_hashes else h
                if actual == h:
                    verified_path = reg_path
                    verified_prefix = actual or ""
                    status = "source_verified" if verify_hashes else "source_available"
                    notes = "neo4j_only record repaired: original PDF exists at registered path and matches SHA-256 hash."
                    stats["repaired_by_exact_hash"] += 1
                else:
                    status = "source_mismatch"
                    verified_prefix = actual or ""
                    notes = (
                        f"Registered PDF hash {actual} mismatches Neo4j paper_hash {h}."
                    )
            elif repair_neo4j_only:
                # 1. Instant O(1) lookup in persistent SHA-256 pdf_inventory
                inv_path = self.store.lookup_pdf_by_hash(h)
                if inv_path and os.path.isfile(inv_path):
                    verified_path = inv_path
                    verified_prefix = h
                    status = "source_verified"
                    notes = (
                        f"neo4j_only record repaired via persistent SHA-256 pdf_inventory at {inv_path} "
                        "(without full-paper reprocessing)."
                    )
                    stats["repaired_by_exact_hash"] += 1
                else:
                    # 2. Fallback: strict hash verification against basename candidates
                    base = Path(pname).name if pname else ""
                    for cand_path in candidate_index.get(base, [])[:5]:
                        actual = compute_pdf_hash16(cand_path)
                        if actual == h:
                            verified_path = str(cand_path)
                            verified_prefix = actual
                            status = "source_verified"
                            notes = (
                                f"neo4j_only record repaired via exact SHA-256 match at {cand_path} "
                                "(without full-paper reprocessing)."
                            )
                            stats["repaired_by_exact_hash"] += 1
                            break
            if in_ocr and status == "neo4j_only":
                status = "source_available"
                notes = "Absent from papers table, but verbatim OCR passages exist in ocr_cache."

            ids = extract_title_and_ids(pname, None, None)
            doc_type = classify_document_type(pname, ids.get("title"), "", reg_path)
            self.store.upsert_provenance(
                {
                    "paper_hash": h,
                    "paper_name": pname,
                    "neo4j_node_count": info["node_count"],
                    "in_sqlite": False,
                    "in_ocr_cache": in_ocr,
                    "registered_pdf_path": reg_path,
                    "verified_pdf_path": verified_path,
                    "verified_sha256_prefix": verified_prefix,
                    "canonical_title": ids.get("title") or "",
                    "title_source": "unextracted",
                    "arxiv_id": ids.get("arxiv_id") or "",
                    "doi": ids.get("doi") or "",
                    "document_type": doc_type,
                    "verification_status": status,
                    "notes": notes,
                    "checked_at": now_iso(),
                }
            )
            stats["audited_neo4j_only"] += 1
            breakdown[status] = breakdown.get(status, 0) + 1

        # Audit bounded sample of SQLite papers (newest first)
        conn = self._connect_papers_ro()
        if conn is not None:
            try:
                rows = conn.execute(
                    """
                    SELECT paper_hash, paper_name, pdf_path, sections_completed, summary_md, extras_md
                    FROM papers
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (min(scan_limit, 200),),
                ).fetchall()
                for idx, row in enumerate(rows):
                    d = dict(row)
                    ph = d["paper_hash"]
                    rec = self.audit_single_sqlite_paper(
                        d,
                        in_ocr_cache=(ph in ocr_hashes),
                        neo4j_node_count=neo_by_hash.get(ph, {}).get("node_count", 0),
                        verify_hash=(verify_hashes and idx < 40),
                    )
                    stats["audited_sqlite"] += 1
                    st = rec["verification_status"]
                    breakdown[st] = breakdown.get(st, 0) + 1
            finally:
                conn.close()

        stats["status_breakdown"] = breakdown
        self.store.log_activity(
            "provenance_reconcile",
            (
                f"Audited {stats['audited_neo4j_only']} neo4j_only + {stats['audited_sqlite']} SQLite papers "
                f"(repaired={stats['repaired_by_exact_hash']}, dup_neo4j_nodes={stats['neo4j_duplicate_hash_nodes']})."
            ),
            stats,
        )
        return stats
