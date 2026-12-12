"""Continuous incremental scientific knowledge consolidation daemon.

Implements Sections 5, 18, 20, and 21:
- Operates completely independently of `paper_proc_smrtevict.py`.
- Conservatively discovers newly completed papers (complete/usable sections,
  no active processing lock, settled past grace window) and detects revised
  source extractions via `source_revision_hash`.
- Supports incremental backfill of existing corpus with persistent checkpoints,
  resumability after restart, rate limiting, pause/resume, and graceful shutdown.
- CPU-first deterministic processing by default (zero GPU contention with live ingestion).
"""

from __future__ import annotations

import hashlib
import json
import logging
import signal
import sqlite3
import time
from typing import Any

from neo4j import READ_ACCESS, GraphDatabase

from neo4j_viz.neo4j_importer import (
    clean_markdown_headers,
    extract_json_block,
    parse_logic_algorithms,
    parse_logic_definitions,
    parse_logic_theorems,
)
from paper_consolidator import ALGO_VERSION, SCHEMA_VERSION
from paper_consolidator.auditor import KnowledgeIntegrityAuditor
from paper_consolidator.claims import (
    ConflictCandidateGenerator,
    extract_claims_from_paper,
)
from paper_consolidator.config import ConsolidatorConfig
from paper_consolidator.epistemic import (
    classify_entity_epistemics,
    evaluate_extraction_completeness,
)
from paper_consolidator.math_norm import (
    extract_latex_expressions,
    normalize_math_expression,
)
from paper_consolidator.mechanism_miner import MechanismMiner
from paper_consolidator.mechanisms import MechanismEngine
from paper_consolidator.neo4j_sync import DerivedGraphProjector
from paper_consolidator.provenance import ProvenanceReconciler
from paper_consolidator.repair import CanonicalRepairEngine
from paper_consolidator.resolver import EntityResolver
from paper_consolidator.store import ConsolidationStore, now_iso
from pgis.doc_store import MIN_USABLE_SECTIONS, extract_title_and_ids

logger = logging.getLogger("paper_consolidator.service")


def compute_source_revision_hash(row: dict[str, Any]) -> str:
    """Compute a deterministic fingerprint of a paper's extracted state to detect revisions."""
    payload = "|".join(
        [
            str(row.get("paper_hash") or ""),
            str(row.get("updated_at") or ""),
            str(row.get("sections_completed") or ""),
            str(len(row.get("summary_md") or "")),
            str(len(row.get("symbolic_logic_md") or "")),
            str(len(row.get("extras_md") or "")),
            SCHEMA_VERSION,
            ALGO_VERSION,
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def parse_extracted_entities(
    logic_md: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse concepts, theorems, and algorithms from symbolic_logic_md (JSON or markdown fallback)."""
    if not logic_md:
        return [], [], []
    jblock = extract_json_block(logic_md)
    if jblock and any(k in jblock for k in ("concepts", "theorems", "algorithms")):
        defs = [
            {
                "name": str(d.get("name") or "").strip(),
                "definition": str(
                    d.get("description") or d.get("definition") or ""
                ).strip(),
            }
            for d in (jblock.get("concepts") or [])
            if isinstance(d, dict) and d.get("name")
        ]
        thms = [
            {
                "name": str(t.get("name") or "").strip(),
                "statement": str(t.get("statement") or "").strip(),
            }
            for t in (jblock.get("theorems") or [])
            if isinstance(t, dict) and t.get("name")
        ]
        algs = [
            {
                "name": str(a.get("name") or "").strip(),
                "pseudocode": str(a.get("pseudocode") or "").strip(),
                "invariant": str(a.get("invariant") or "").strip(),
            }
            for a in (jblock.get("algorithms") or [])
            if isinstance(a, dict) and a.get("name")
        ]
        return defs, thms, algs

    secs = clean_markdown_headers(logic_md)
    defs = parse_logic_definitions(secs.get("1. Core Definitions & Notation", ""))
    thms = parse_logic_theorems(secs.get("2. Key Theorems & Propositions", ""))
    algs = parse_logic_algorithms(secs.get("3. Algorithm Formalisation", ""))
    return defs, thms, algs


class PaperConsolidator:
    """Orchestrates continuous incremental knowledge consolidation."""

    def __init__(self, config: ConsolidatorConfig) -> None:
        self.config = config
        self.store = ConsolidationStore(config.consolidation_db_path, read_only=False)
        self.resolver = EntityResolver(self.store, config)
        self.mechanisms = MechanismEngine(self.store, config)
        self.miner = MechanismMiner(self.store, config)
        self.provenance = ProvenanceReconciler(self.store, config)
        self.projector = DerivedGraphProjector(self.store, config)
        self.repair = CanonicalRepairEngine(self.store)
        self.conflicts = ConflictCandidateGenerator(self.store)
        self.auditor = KnowledgeIntegrityAuditor(self.store, self.repair)
        self._stop_requested = False

    def bootstrap_foundations(self) -> dict[str, Any]:
        """Idempotently seed disambiguation senses, 25 scientific primitives, and representative mechanisms."""
        sense_res = self.resolver.seed_disambiguation_ontology()
        mech_res = self.mechanisms.seed_representative_mechanisms()
        summary = {**sense_res, **mech_res}
        self.store.log_activity(
            "bootstrap",
            (
                f"Seeded {sense_res['canonical_concepts_seeded']} canonical concepts, "
                f"{sense_res['senses_seeded']} senses, {mech_res['primitives_seeded']} primitives, "
                f"{mech_res['mechanisms_seeded']} mechanisms "
                f"(softmax<->boltzmann verified={mech_res['softmax_boltzmann_sympy_verified']})."
            ),
            summary,
        )
        return summary

    def seed_representative_corpus_cases(self) -> dict[str, Any]:
        """Connect representative cases to real papers/concepts in Neo4j/SQLite, ground narrow
        mathematical verifications with real corpus paper hashes, and align ranking versions."""
        boot = self.bootstrap_foundations()
        # Ground the 4 narrow mathematical property verifications in real corpus papers when available
        corpus_papers: dict[str, list[str]] = {}
        pconn = self._connect_papers_ro()
        if pconn is not None:
            try:
                for key, kw in (
                    ("divisive_normalization", "divisive normalization"),
                    ("drift_diffusion", "drift-diffusion"),
                    ("logistic_normal", "logistic-normal"),
                ):
                    rows = pconn.execute(
                        "SELECT paper_hash FROM papers WHERE lower(summary_md) LIKE ? OR lower(symbolic_logic_md) LIKE ? LIMIT 6",
                        (f"%{kw}%", f"%{kw}%"),
                    ).fetchall()
                    corpus_papers[key] = [r[0] for r in rows if r[0]]
            except Exception:
                pass
            finally:
                pconn.close()
        math_ver = self.mechanisms.verify_and_record_narrow_math_properties(
            corpus_papers=corpus_papers
        )
        recomp = self.mechanisms.recompute_all_fundamentality()
        representative_queries = [
            "Binarized Neural Network",
            "Softmax",
            "Boltzmann Distribution",
            "Drift-Diffusion",
            "Memory Consolidation",
            "Replay",
            "LBA",
        ]
        resolved_samples = 0
        try:
            driver = GraphDatabase.driver(
                self.config.neo4j_uri,
                auth=(self.config.neo4j_user, self.config.neo4j_password),
                connection_timeout=5.0,
            )
            try:
                with driver.session(default_access_mode=READ_ACCESS) as session:
                    for term in representative_queries:
                        rows = session.run(
                            """
                            CALL db.index.fulltext.queryNodes('pgis_concept_ft', $q, {limit: 12})
                            YIELD node AS c, score
                            WHERE c.name IS NOT NULL AND size(trim(c.name)) >= 2
                            OPTIONAL MATCH (p:Paper)-[:DEFINES]->(c)
                            WITH c, collect(DISTINCT p.paper_hash)[0..5] AS paper_hashes,
                                 COUNT { (c)--() } AS deg
                            RETURN c.name AS name, coalesce(c.definition, '') AS definition,
                                   paper_hashes, deg
                            """,
                            {"q": term},
                        ).data()
                        for r in rows:
                            phs = [h for h in (r.get("paper_hashes") or []) if h]
                            out = self.resolver.resolve_and_assign(
                                source_name=r["name"],
                                definition=r["definition"],
                                paper_hash=phs[0] if phs else "",
                                degree=int(r.get("deg") or 0),
                            )
                            if out.status != "skipped_noise":
                                resolved_samples += 1
            finally:
                driver.close()
        except Exception as exc:
            logger.warning("Representative Neo4j concept grounding skipped: %s", exc)

        # Also reconcile a bounded sample of provenance records (including neo4j_only!)
        prov_res = self.provenance.reconcile_batch(
            limit=250, repair_neo4j_only=True, verify_hashes=True
        )
        # Project derived layers additively into Neo4j
        proj_res = self.projector.project_all()
        self.store.update_control(last_checkpoint_at=now_iso(), current_task="idle")
        return {
            "bootstrap": boot,
            "narrow_math_verifications": math_ver,
            "fundamentality_recompute": recomp,
            "representative_concepts_resolved": resolved_samples,
            "provenance": prov_res,
            "neo4j_projection": proj_res,
        }

    def _connect_papers_ro(self) -> sqlite3.Connection | None:
        if not self.config.papers_db_path.exists():
            return None
        conn = sqlite3.connect(
            f"file:{self.config.papers_db_path}?mode=ro", uri=True, timeout=5.0
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def discover_pending_papers(self, *, batch_size: int) -> list[dict[str, Any]]:
        """Conservatively discover newly completed or revised papers ready for consolidation.

        Safeguards:
        - Skips papers whose `pdf_path` currently holds an active lock in `processing_locks`.
        - Skips papers updated within `settle_grace_seconds` (conservative completion check).
        - Requires at least `MIN_USABLE_SECTIONS` (`summary`, `logic`) completed.
        - Skips papers whose `source_revision_hash` already matches a completed checkpoint.
        """
        conn = self._connect_papers_ro()
        if conn is None:
            return []
        completed_revs = self.store.get_completed_revisions()
        cutoff_iso = time.strftime(
            "%Y-%m-%dT%H:%M:%S",
            time.localtime(time.time() - self.config.settle_grace_seconds),
        )
        try:
            active_locks = {
                r["pdf_path"]
                for r in conn.execute(
                    "SELECT pdf_path FROM processing_locks"
                ).fetchall()
                if r["pdf_path"]
            }
            # 2-phase lightweight discovery: scan ONLY small metadata columns first
            # (never reading large summary_md/symbolic_logic_md blobs for already-completed rows!),
            # then fetch full blobs strictly for the selected batch_size hashes.
            cursor = conn.execute(
                """
                SELECT paper_hash, pdf_path, updated_at, sections_completed,
                       length(coalesce(summary_md, '')) AS sum_len,
                       length(coalesce(symbolic_logic_md, '')) AS log_len,
                       length(coalesce(extras_md, '')) AS ext_len
                FROM papers
                WHERE sections_completed LIKE '%summary%'
                  AND sections_completed LIKE '%logic%'
                  AND updated_at <= ?
                ORDER BY updated_at DESC
                """,
                (cutoff_iso,),
            )
            selected: list[tuple[str, str]] = []
            for row in cursor:
                if row["pdf_path"] in active_locks:
                    continue
                secs = set(json.loads(row["sections_completed"] or "[]"))
                if not MIN_USABLE_SECTIONS.issubset(secs):
                    continue
                rev_payload = "|".join(
                    [
                        str(row["paper_hash"] or ""),
                        str(row["updated_at"] or ""),
                        str(row["sections_completed"] or ""),
                        str(row["sum_len"]),
                        str(row["log_len"]),
                        str(row["ext_len"]),
                        SCHEMA_VERSION,
                        ALGO_VERSION,
                    ]
                )
                rev = hashlib.sha256(rev_payload.encode("utf-8")).hexdigest()[:16]
                if completed_revs.get(row["paper_hash"]) == rev:
                    continue
                selected.append((row["paper_hash"], rev))
                if len(selected) >= batch_size:
                    break

            if not selected:
                return []

            rev_map = dict(selected)
            hashes = [h for h, _ in selected]
            placeholders = ",".join("?" for _ in hashes)
            full_rows = conn.execute(
                f"""
                SELECT paper_hash, paper_name, pdf_path, page_count, model_used,
                       processed_at, updated_at, sections_completed, summary_md,
                       symbolic_logic_md, extras_md
                FROM papers
                WHERE paper_hash IN ({placeholders})
                """,
                hashes,
            ).fetchall()
            by_hash = {r["paper_hash"]: dict(r) for r in full_rows}
            batch: list[dict[str, Any]] = []
            for h in hashes:
                if h in by_hash:
                    d = by_hash[h]
                    d["_source_revision_hash"] = rev_map[h]
                    batch.append(d)
            return batch
        finally:
            conn.close()

    def consolidate_paper(
        self, row: dict[str, Any], *, in_ocr_cache: bool = False
    ) -> dict[str, Any]:
        """Consolidate a single paper's extractions idempotently into G_2, G_3, G_4."""
        ph = row["paper_hash"]
        pname = row.get("paper_name") or ""
        rev = row.get("_source_revision_hash") or compute_source_revision_hash(row)
        secs = (
            json.loads(row["sections_completed"])
            if isinstance(row.get("sections_completed"), str)
            else (row.get("sections_completed") or [])
        )
        summary_md = row.get("summary_md") or ""
        logic_md = row.get("symbolic_logic_md") or ""
        extras_md = row.get("extras_md") or ""

        # 1. Provenance audit
        prov = self.provenance.audit_single_sqlite_paper(
            row, in_ocr_cache=in_ocr_cache, verify_hash=False
        )
        ids = extract_title_and_ids(pname, summary_md, extras_md)
        doc_type = prov["document_type"]

        # 2. Parse entities from symbolic_logic_md
        concepts, theorems, algorithms = parse_extracted_entities(logic_md)
        completeness = evaluate_extraction_completeness(
            sections_completed=secs,
            summary_md=summary_md,
            logic_md=logic_md,
            extras_md=extras_md,
            has_title=bool(ids.get("title")),
            has_ids=bool(ids.get("arxiv_id") or ids.get("doi")),
            concepts_count=len(concepts),
            theorems_count=len(theorems),
            algorithms_count=len(algorithms),
        )

        # 3. Canonical concept resolution & disambiguation (bounded per paper)
        concept_names = [c["name"] for c in concepts if c.get("name")]
        concepts_resolved = 0
        for c in concepts[:40]:
            out = self.resolver.resolve_and_assign(
                source_name=c["name"],
                definition=c.get("definition", ""),
                paper_hash=ph,
                context_text=summary_md[:1000],
                neighbor_concepts=concept_names[:15],
            )
            if out.status != "skipped_noise":
                concepts_resolved += 1

        # 4. Epistemic classification for theorems, algorithms, and concepts
        for t in theorems[:20]:
            epi = classify_entity_epistemics(
                entity_type="Theorem",
                name=t["name"],
                text=t.get("statement", ""),
                document_type=doc_type,
                has_retrieved_proof=False,
            )
            self.store.upsert_epistemic(
                {
                    "paper_hash": ph,
                    "entity_type": "Theorem",
                    "entity_name": t["name"],
                    "document_type": doc_type,
                    **epi,
                }
            )
        for a in algorithms[:15]:
            epi = classify_entity_epistemics(
                entity_type="Algorithm",
                name=a["name"],
                text=(a.get("invariant", "") + " " + a.get("pseudocode", ""))[:400],
                document_type=doc_type,
            )
            self.store.upsert_epistemic(
                {
                    "paper_hash": ph,
                    "entity_type": "Algorithm",
                    "entity_name": a["name"],
                    "document_type": doc_type,
                    **epi,
                }
            )

        # 5. Formal mechanism matching & math expression normalization
        mechs_linked = self.mechanisms.link_paper_to_mechanisms(
            paper_hash=ph,
            concepts=concepts,
            algorithms=algorithms,
            summary_md=summary_md,
            logic_md=logic_md,
        )
        for latex_expr in extract_latex_expressions(logic_md, limit=4):
            norm = normalize_math_expression(latex_expr)
            norm["source_paper_hash"] = ph
            self.store.upsert_math_expression(norm)

        # 5b. Structured scientific claim extraction (Section 10)
        extracted_claims = extract_claims_from_paper(
            paper_hash=ph,
            paper_name=pname,
            summary_md=summary_md,
            symbolic_logic_md=logic_md,
            concept_names=concept_names[:25],
            theorems=theorems[:5],
            canonical_title=ids.get("title") or "",
            max_claims=8,
        )
        for clm in extracted_claims:
            self.store.upsert_claim(clm)

        # 6. Persist completed checkpoint
        self.store.upsert_checkpoint(
            paper_hash=ph,
            paper_name=pname,
            source_revision_hash=rev,
            status="completed",
            provenance_status=prov["verification_status"],
            document_type=doc_type,
            completeness=completeness,
            concepts_processed=concepts_resolved,
            mechanisms_linked=mechs_linked,
            increment_attempts=True,
        )
        return {
            "paper_hash": ph,
            "concepts_resolved": concepts_resolved,
            "mechanisms_linked": mechs_linked,
            "claims_extracted": len(extracted_claims),
            "provenance_status": prov["verification_status"],
        }

    def backfill_claims_and_conflicts(
        self, *, paper_limit: int = 250, max_edges: int = 200
    ) -> dict[str, Any]:
        """Extract structured claims for already-consolidated papers and build G_4 conflict candidates."""
        conn = self._connect_papers_ro()
        if conn is None:
            return {"papers_scanned": 0, "claims_stored": 0, "conflicts": {}}
        papers_scanned = 0
        claims_stored = 0
        try:
            # Find consolidated papers that do not yet have claims indexed
            cconn = self.store._connect()
            try:
                already = {
                    r[0]
                    for r in cconn.execute(
                        "SELECT DISTINCT paper_hash FROM scientific_claims"
                    ).fetchall()
                }
                ckpt_hashes = [
                    r[0]
                    for r in cconn.execute(
                        "SELECT paper_hash FROM paper_checkpoints WHERE status = 'completed' ORDER BY updated_at DESC LIMIT ?",
                        (paper_limit * 3,),
                    ).fetchall()
                    if r[0] not in already
                ][:paper_limit]
            finally:
                cconn.close()

            if ckpt_hashes:
                placeholders = ",".join("?" for _ in ckpt_hashes)
                rows = conn.execute(
                    f"""
                    SELECT paper_hash, paper_name, summary_md, symbolic_logic_md, extras_md
                    FROM papers
                    WHERE paper_hash IN ({placeholders})
                    """,
                    ckpt_hashes,
                ).fetchall()
                with self.store.transaction():
                    for r in rows:
                        concepts, theorems, _ = parse_extracted_entities(
                            r["symbolic_logic_md"]
                        )
                        ids = extract_title_and_ids(
                            r["paper_name"] or "",
                            r["summary_md"] or "",
                            r["extras_md"] or "",
                        )
                        cnames = [c["name"] for c in concepts if c.get("name")]
                        clms = extract_claims_from_paper(
                            paper_hash=r["paper_hash"],
                            paper_name=r["paper_name"] or "",
                            summary_md=r["summary_md"] or "",
                            symbolic_logic_md=r["symbolic_logic_md"] or "",
                            concept_names=cnames[:25],
                            theorems=theorems[:5],
                            canonical_title=ids.get("title") or "",
                            max_claims=8,
                        )
                        for clm in clms:
                            self.store.upsert_claim(clm)
                            claims_stored += 1
                        papers_scanned += 1
        finally:
            conn.close()

        conflict_res = self.conflicts.generate_candidates(max_edges=max_edges)
        summary = {
            "papers_scanned": papers_scanned,
            "claims_stored": claims_stored,
            "conflicts": conflict_res,
        }
        self.store.log_activity(
            "claims_and_conflicts_backfill",
            (
                f"Extracted {claims_stored} structured claim(s) from {papers_scanned} paper(s); "
                f"generated {conflict_res.get('edges_created', 0)} G_4 conflict/support candidate(s)."
            ),
            summary,
        )
        return summary

    def run_batch(
        self, *, batch_size: int | None = None, sync_neo4j: bool = True
    ) -> dict[str, Any]:
        """Run one incremental consolidation batch respecting rate limits and checkpoints."""
        ctrl = self.store.get_control()
        bsize = int(
            batch_size
            or ctrl.get("backfill_batch_size")
            or self.config.backfill_batch_size
        )
        rate = float(
            ctrl.get("rate_limit_per_min") or self.config.rate_limit_papers_per_min
        )
        min_interval = 60.0 / max(1.0, rate)

        self.store.update_control(
            current_task="discovering_pending_papers", last_heartbeat_at=now_iso()
        )
        batch = self.discover_pending_papers(batch_size=bsize)
        if not batch:
            self.store.update_control(current_task="idle", last_heartbeat_at=now_iso())
            return {"processed": 0, "failed": 0, "batch_size": bsize}

        # Pre-check OCR cache membership for the batch in one fast query
        ocr_set: set[str] = set()
        conn = self._connect_papers_ro()
        if conn is not None:
            try:
                phs = [r["paper_hash"] for r in batch]
                placeholders = ",".join("?" for _ in phs)
                ocr_set = {
                    r[0]
                    for r in conn.execute(
                        f"SELECT DISTINCT paper_hash FROM ocr_cache WHERE paper_hash IN ({placeholders})",
                        phs,
                    ).fetchall()
                }
            finally:
                conn.close()

        t_start = time.perf_counter()
        processed = 0
        failed = 0
        for row in batch:
            if self._stop_requested:
                break
            # Check live pause state between papers
            if self.store.get_control().get("paused"):
                self.store.update_control(
                    current_task="paused", last_heartbeat_at=now_iso()
                )
                break
            t_item = time.perf_counter()
            ph = row["paper_hash"]
            self.store.update_control(
                current_task=f"consolidating:{row.get('paper_name', ph)[:48]}",
                last_heartbeat_at=now_iso(),
            )
            try:
                with self.store.transaction():
                    self.consolidate_paper(row, in_ocr_cache=(ph in ocr_set))
                processed += 1
            except Exception as exc:
                failed += 1
                logger.warning("Consolidation failed for %s: %s", ph, exc)
                self.store.upsert_checkpoint(
                    paper_hash=ph,
                    paper_name=row.get("paper_name") or "",
                    source_revision_hash=row.get("_source_revision_hash") or "",
                    status="failed",
                    last_error=str(exc)[:400],
                    increment_attempts=True,
                )
            # Enforce configurable rate limit smoothly
            elapsed_item = time.perf_counter() - t_item
            if (
                elapsed_item < min_interval
                and processed < len(batch)
                and not self._stop_requested
            ):
                time.sleep(min(2.0, min_interval - elapsed_item))

        elapsed_total = max(0.01, time.perf_counter() - t_start)
        ppm = round((processed / elapsed_total) * 60.0, 2)
        proj = (
            self.projector.project_all()
            if (sync_neo4j and processed > 0)
            else {"synced": False}
        )
        self.store.update_control(
            last_checkpoint_at=now_iso(),
            last_heartbeat_at=now_iso(),
            papers_per_min=ppm,
            current_task="idle",
        )
        if processed > 0 or failed > 0:
            self.store.log_activity(
                "batch_consolidated",
                f"Consolidated {processed} paper(s) ({failed} failed) at {ppm} papers/min.",
                {
                    "processed": processed,
                    "failed": failed,
                    "papers_per_min": ppm,
                    "neo4j_synced": proj.get("synced", False),
                },
            )
        return {
            "processed": processed,
            "failed": failed,
            "papers_per_min": ppm,
            "neo4j_projection": proj,
        }

    def serve_forever(self) -> None:
        """Continuous consolidation loop with graceful SIGINT/SIGTERM handling."""

        def _handle_sig(signum, _frame):
            logger.info(
                "Received signal %s; shutting down paper_consolidator gracefully...",
                signum,
            )
            self._stop_requested = True

        signal.signal(signal.SIGINT, _handle_sig)
        signal.signal(signal.SIGTERM, _handle_sig)

        self.bootstrap_foundations()
        self.store.update_control(
            service_state="running",
            rate_limit_per_min=self.config.rate_limit_papers_per_min,
            backfill_batch_size=self.config.backfill_batch_size,
            llm_enabled=self.config.llm_enabled,
            ollama_url=self.config.ollama_url,
            ollama_model=self.config.ollama_model,
            current_task="starting",
            last_heartbeat_at=now_iso(),
        )
        self.store.log_activity("service_start", "paper_consolidator service started.")

        cycles = 0
        try:
            while not self._stop_requested:
                ctrl = self.store.get_control()
                if ctrl.get("paused"):
                    self.store.update_control(
                        service_state="paused",
                        current_task="paused",
                        last_heartbeat_at=now_iso(),
                    )
                else:
                    self.store.update_control(
                        service_state="running", last_heartbeat_at=now_iso()
                    )
                    # Separate bounded processing budgets (Section 12):
                    # (a) New papers + historical backlog consolidation
                    self.run_batch(sync_neo4j=self.config.sync_to_neo4j)

                    # (b) Dedicated bounded knowledge integrity audit & conflict candidate refresh every 5 cycles
                    if cycles % 5 == 0:
                        self.store.update_control(
                            current_task="knowledge_integrity_audit",
                            last_heartbeat_at=now_iso(),
                        )
                        try:
                            self.auditor.run_audit_cycle(budget=10)
                        except Exception as exc:
                            logger.warning("Integrity audit cycle failed: %s", exc)
                        self.store.update_control(
                            current_task="generating_conflict_candidates",
                            last_heartbeat_at=now_iso(),
                        )
                        try:
                            self.conflicts.generate_candidates(max_edges=250)
                        except Exception as exc:
                            logger.warning(
                                "Conflict candidate generation failed: %s", exc
                            )
                        self.store.update_control(
                            current_task="idle", last_heartbeat_at=now_iso()
                        )

                    # (c) Periodic mechanism mining every 10 cycles
                    if cycles > 0 and cycles % 10 == 0:
                        self.store.update_control(
                            current_task="mining_formal_mechanisms",
                            last_heartbeat_at=now_iso(),
                        )
                        self.miner.mine_candidate_mechanisms(
                            min_supporting_papers=3, limit=25
                        )
                        self.store.update_control(
                            current_task="idle", last_heartbeat_at=now_iso()
                        )

                    # (d) Dedicated bounded provenance repair budget every 20 cycles
                    if cycles % 20 == 0:
                        self.store.update_control(
                            current_task="indexing_pdf_inventory",
                            last_heartbeat_at=now_iso(),
                        )
                        self.provenance.index_pdf_roots(max_new_files=500)
                        self.store.update_control(
                            current_task="reconciling_provenance",
                            last_heartbeat_at=now_iso(),
                        )
                        self.provenance.reconcile_batch(
                            limit=150, repair_neo4j_only=True, verify_hashes=False
                        )
                        self.store.update_control(
                            current_task="idle", last_heartbeat_at=now_iso()
                        )
                    cycles += 1

                # Interruptible sleep
                slept = 0.0
                while slept < self.config.poll_interval_s and not self._stop_requested:
                    time.sleep(0.5)
                    slept += 0.5
        finally:
            self.store.update_control(
                service_state="stopped",
                current_task="stopped",
                last_heartbeat_at=now_iso(),
            )
            self.store.log_activity(
                "service_stop", "paper_consolidator service stopped gracefully."
            )
