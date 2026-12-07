"""Read-only SQLite document store and safe source-passage retrieval for PGIS.

Accesses the live Paper Processor `papers.db` strictly in read-only mode
(`mode=ro`, `PRAGMA query_only=ON`) so it never blocks or modifies the
concurrently running `paper_proc` ingestion pipeline.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

ALL_SECTIONS = frozenset({"summary", "logic", "cpp", "diagrams", "extras"})
MIN_USABLE_SECTIONS = frozenset({"summary", "logic"})

_ARXIV_RE = re.compile(r"(?:arxiv[:/\s_]*)?(\d{4}\.\d{4,5}(?:v\d+)?)", re.IGNORECASE)
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)\b")
_WORD_RE = re.compile(r"[a-zA-Z0-9_+#.-]{2,}")

_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "are",
        "was",
        "were",
        "have",
        "has",
        "had",
        "not",
        "but",
        "can",
        "into",
        "about",
        "what",
        "how",
        "why",
        "when",
        "where",
        "which",
        "who",
        "its",
        "their",
        "our",
        "your",
        "they",
        "them",
        "these",
        "those",
        "been",
        "being",
        "also",
        "more",
        "most",
        "some",
        "such",
        "than",
        "then",
        "there",
        "here",
        "over",
        "under",
        "between",
        "using",
        "used",
        "use",
        "does",
        "did",
        "will",
        "would",
        "could",
        "should",
        "paper",
        "papers",
        "study",
        "work",
        "method",
        "approach",
        "based",
    }
)


def tokenize_query(text: str) -> list[str]:
    """Extract lowercase informative query terms."""
    tokens = [t.lower().strip("._-") for t in _WORD_RE.findall(text or "")]
    filtered = [t for t in tokens if len(t) >= 2 and t not in _STOPWORDS]
    return filtered or [t for t in tokens if len(t) >= 2]


def parse_markdown_sections(content: str | None) -> dict[str, str]:
    """Split markdown by H2/H3 headers, normalizing optional leading numbering."""
    if not content:
        return {}
    sections: dict[str, str] = {}
    current_key = "intro"
    buf: list[str] = []
    for line in content.splitlines():
        m = re.match(r"^#{2,3}\s+(?:\d+[\.\)]\s*)?(.+?)\s*$", line)
        if m:
            if buf:
                sections[current_key] = "\n".join(buf).strip()
            current_key = m.group(1).strip()
            buf = []
        elif line.startswith("# "):
            continue
        else:
            buf.append(line)
    if buf:
        sections[current_key] = "\n".join(buf).strip()
    return sections


def _find_section(sections: dict[str, str], *keywords: str) -> str:
    for header, body in sections.items():
        low = header.lower()
        if any(kw in low for kw in keywords):
            if body.strip():
                return body.strip()
    return ""


def extract_title_and_ids(
    paper_name: str, summary_md: str | None, extras_md: str | None = None
) -> dict[str, str | None]:
    """Extract genuine title, arXiv ID, and DOI when present; never fabricate."""
    arxiv_id: str | None = None
    doi: str | None = None
    title: str | None = None

    m_arxiv = _ARXIV_RE.search(paper_name or "")
    if m_arxiv:
        arxiv_id = m_arxiv.group(1)

    head_text = (summary_md or "")[:1500]
    if not arxiv_id and head_text:
        m_arxiv = re.search(
            r"arXiv[:\s]+(\d{4}\.\d{4,5}(?:v\d+)?)", head_text, re.IGNORECASE
        )
        if m_arxiv:
            arxiv_id = m_arxiv.group(1)

    for blob in (head_text, (extras_md or "")[:1200]):
        if blob and not doi:
            m_doi = _DOI_RE.search(blob)
            if m_doi:
                doi = m_doi.group(1).rstrip(".,;)")

    if summary_md:
        for line in summary_md.splitlines()[:12]:
            s = line.strip()
            if not s or s == "---":
                continue
            low = s.lower()
            if low in ("# summary", "## summary", "# research summary"):
                continue
            # Match `# Research Summary: Title`, `# Summary of "Title"`, or `**Title – Comprehensive Summary**`
            m1 = re.match(
                r"^#+\s*(?:research\s+)?summary(?:\s+of)?[:\s\-–—]*[\"“']?(.+?)[\"”']?\s*$",
                s,
                re.IGNORECASE,
            )
            if m1 and len(m1.group(1).strip()) > 6:
                cand = m1.group(1).strip().strip("*\"' ")
                # Reject generic meta-phrases like "the X Research Paper" that are not canonical titles
                if not re.match(
                    r"^(?:the|this|a)\s+.+\s+(?:research\s+)?paper$",
                    cand,
                    re.IGNORECASE,
                ):
                    title = cand
                    break
            m2 = re.match(r"^\*\*(.+?)\*\*\s*$", s)
            if m2 and len(m2.group(1).strip()) > 6:
                cand = re.sub(
                    r"\s*[–—-]\s*(?:comprehensive\s+)?summary\s*$",
                    "",
                    m2.group(1).strip(),
                    flags=re.IGNORECASE,
                ).strip()
                if len(cand) > 6 and not re.match(
                    r"^(?:the|this|a)\s+.+\s+(?:research\s+)?paper$",
                    cand,
                    re.IGNORECASE,
                ):
                    title = cand
                    break

    return {"title": title, "arxiv_id": arxiv_id, "doi": doi}


def classify_ingestion_status(sections_completed: list[str]) -> str:
    sec = set(sections_completed or [])
    if ALL_SECTIONS.issubset(sec):
        return "complete"
    if MIN_USABLE_SECTIONS.issubset(sec):
        return "usable_partial"
    if sec:
        return "partial"
    return "incomplete"


class DocStore:
    """Thread-safe read-only accessor for Paper Processor's SQLite database."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)

    def available(self) -> bool:
        return self.db_path.exists() and self.db_path.is_file()

    def _connect_ro(self) -> sqlite3.Connection:
        uri = f"file:{self.db_path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def get_freshness_stats(self) -> dict[str, Any]:
        if not self.available():
            return {"available": False, "error": f"Database not found: {self.db_path}"}
        conn = self._connect_ro()
        try:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_papers,
                    SUM(CASE WHEN sections_completed LIKE '%summary%'
                              AND sections_completed LIKE '%logic%'
                              AND sections_completed LIKE '%cpp%'
                              AND sections_completed LIKE '%extras%'
                              AND sections_completed LIKE '%diagrams%' THEN 1 ELSE 0 END) AS complete_papers,
                    MAX(processed_at) AS latest_processed_at,
                    MAX(updated_at) AS latest_updated_at
                FROM papers
                """
            ).fetchone()
            locks = conn.execute(
                "SELECT pdf_path, claimed_at, claimed_by FROM processing_locks ORDER BY claimed_at DESC LIMIT 5"
            ).fetchall()
            total = int(row["total_papers"] or 0)
            complete = int(row["complete_papers"] or 0)
            return {
                "available": True,
                "db_path": str(self.db_path),
                "total_papers": total,
                "complete_papers": complete,
                "partial_papers": max(0, total - complete),
                "latest_processed_at": row["latest_processed_at"] or "",
                "latest_updated_at": row["latest_updated_at"] or "",
                "active_ingestion_locks": [
                    {
                        "pdf_name": Path(r["pdf_path"]).name,
                        "claimed_by": r["claimed_by"] or "",
                    }
                    for r in locks
                ],
            }
        finally:
            conn.close()

    def get_papers_by_hashes(
        self, paper_hashes: list[str]
    ) -> dict[str, dict[str, Any]]:
        if not paper_hashes or not self.available():
            return {}
        unique_hashes = list(dict.fromkeys(h for h in paper_hashes if h))
        if not unique_hashes:
            return {}
        conn = self._connect_ro()
        try:
            placeholders = ",".join("?" for _ in unique_hashes)
            rows = conn.execute(
                f"""
                SELECT paper_hash, paper_name, pdf_path, page_count, model_used,
                       code_model, processed_at, sections_completed, summary_md,
                       symbolic_logic_md, extras_md, source_corpus, updated_at
                FROM papers
                WHERE paper_hash IN ({placeholders})
                """,
                unique_hashes,
            ).fetchall()
            out: dict[str, dict[str, Any]] = {}
            for row in rows:
                out[row["paper_hash"]] = self._parse_paper_row(row)
            return out
        finally:
            conn.close()

    def _parse_paper_row(self, row: sqlite3.Row) -> dict[str, Any]:
        sections_completed = json.loads(row["sections_completed"] or "[]")
        summary_md = row["summary_md"] or ""
        extras_md = row["extras_md"] or ""
        sum_secs = parse_markdown_sections(summary_md)
        ext_secs = parse_markdown_sections(extras_md)
        ids = extract_title_and_ids(row["paper_name"], summary_md, extras_md)
        return {
            "paper_hash": row["paper_hash"],
            "paper_name": row["paper_name"],
            "title": ids["title"],
            "arxiv_id": ids["arxiv_id"],
            "doi": ids["doi"],
            "pdf_path": row["pdf_path"],
            "page_count": row["page_count"],
            "model_used": row["model_used"] or "",
            "processed_at": row["processed_at"] or "",
            "updated_at": row["updated_at"] or "",
            "source_corpus": row["source_corpus"] or "",
            "sections_completed": sections_completed,
            "ingestion_status": classify_ingestion_status(sections_completed),
            "motivation": _find_section(sum_secs, "motivation", "problem statement"),
            "methodology": _find_section(
                sum_secs, "methodology", "method", "architecture"
            ),
            "contributions": _find_section(
                sum_secs, "contribution", "key result", "finding"
            ),
            "limitations": _find_section(
                sum_secs, "limitation", "failure mode", "weakness"
            ),
            "significance": _find_section(sum_secs, "significance", "impact"),
            "open_questions": _find_section(
                ext_secs, "open question", "follow-up", "unanswered"
            ),
            "critiques_and_assumptions": _find_section(
                ext_secs,
                "assumption",
                "critique",
                "trade-off",
                "subtle",
                "hidden",
                "limitation",
            ),
            "summary_preview": summary_md[:600].strip(),
        }

    def search_recent_papers(
        self,
        query: str,
        *,
        since_iso: str = "",
        scan_limit: int = 250,
        limit: int = 10,
        include_partial: bool = False,
    ) -> list[dict[str, Any]]:
        """Search recently ingested SQLite papers not yet synced to Neo4j.

        Bounded to at most `scan_limit` recent rows so query cost stays <15ms
        while making newly ingested papers available immediately with zero restart.
        """
        if not self.available():
            return []
        terms = tokenize_query(query)
        if not terms:
            return []
        conn = self._connect_ro()
        try:
            if since_iso:
                rows = conn.execute(
                    """
                    SELECT paper_hash, paper_name, pdf_path, page_count, model_used,
                           code_model, processed_at, sections_completed, summary_md,
                           symbolic_logic_md, extras_md, source_corpus, updated_at
                    FROM papers
                    WHERE updated_at > ?
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (since_iso, scan_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT paper_hash, paper_name, pdf_path, page_count, model_used,
                           code_model, processed_at, sections_completed, summary_md,
                           symbolic_logic_md, extras_md, source_corpus, updated_at
                    FROM papers
                    ORDER BY updated_at DESC
                    LIMIT ?
                    """,
                    (scan_limit,),
                ).fetchall()

            scored: list[tuple[float, dict[str, Any]]] = []
            for row in rows:
                secs = json.loads(row["sections_completed"] or "[]")
                status = classify_ingestion_status(secs)
                if not include_partial and status in ("incomplete", "partial"):
                    continue
                haystack = " ".join(
                    [
                        row["paper_name"] or "",
                        (row["summary_md"] or "")[:4000],
                        (row["symbolic_logic_md"] or "")[:2000],
                        (row["extras_md"] or "")[:2000],
                    ]
                ).lower()
                hits = sum(1 for t in terms if t in haystack)
                if hits == 0:
                    continue
                # Phrase bonus + term density
                phrase_bonus = 2.0 if query.strip().lower() in haystack else 0.0
                score = (hits / len(terms)) * 5.0 + phrase_bonus
                parsed = self._parse_paper_row(row)
                parsed["score"] = round(score, 3)
                parsed["source"] = "live_sqlite_recent"
                scored.append((score, parsed))

            scored.sort(key=lambda x: (x[0], x[1].get("updated_at", "")), reverse=True)
            return [item for _, item in scored[:limit]]
        finally:
            conn.close()

    def resolve_paper_record(self, paper_id: str) -> sqlite3.Row | None:
        """Resolve a paper by exact hash, hash prefix, or filename (strictly via DB)."""
        if not paper_id or not self.available():
            return None
        pid = paper_id.strip()
        conn = self._connect_ro()
        try:
            row = conn.execute(
                "SELECT * FROM papers WHERE paper_hash = ? LIMIT 1", (pid,)
            ).fetchone()
            if row:
                return row
            row = conn.execute(
                "SELECT * FROM papers WHERE paper_name = ? LIMIT 1", (pid,)
            ).fetchone()
            if row:
                return row
            if len(pid) >= 6:
                row = conn.execute(
                    "SELECT * FROM papers WHERE paper_hash LIKE ? LIMIT 1",
                    (f"{pid}%",),
                ).fetchone()
                if row:
                    return row
            row = conn.execute(
                "SELECT * FROM papers WHERE paper_name LIKE ? LIMIT 1",
                (f"%{pid}%",),
            ).fetchone()
            return row
        finally:
            conn.close()

    def get_source_passage(
        self,
        paper_id: str,
        *,
        query: str | None = None,
        page: int | None = None,
        section: str | None = None,
        max_chars: int = 4000,
        repaired_pdf_path: str | None = None,
    ) -> dict[str, Any]:
        """Retrieve verbatim PDF/OCR passages and/or extracted markdown sections for a paper.

        Never accesses arbitrary filesystem paths: PDF reads are strictly limited
        to the `pdf_path` registered in `papers.db` or a SHA-256 hash-verified
        `repaired_pdf_path` from the provenance reconciler.
        """
        max_chars = max(300, min(16000, int(max_chars)))
        row = self.resolve_paper_record(paper_id)
        if row is None:
            # Support hash-verified repaired PDF path even for neo4j_only records!
            if repaired_pdf_path and not section:
                pdf_passages = self._read_registered_pdf_passages(
                    repaired_pdf_path, query=query, page=page, max_chars=max_chars
                )
                if pdf_passages:
                    return {
                        "found": True,
                        "paper_hash": paper_id,
                        "paper_name": Path(repaired_pdf_path).name,
                        "title": None,
                        "arxiv_id": None,
                        "doi": None,
                        "ingestion_status": "neo4j_only_source_repaired",
                        "provenance_type": "verbatim_pdf_passage_repaired",
                        "passages": pdf_passages,
                    }
            return {
                "found": False,
                "paper_id": paper_id,
                "error": "Paper not found in SQLite document store and no hash-verified local PDF available.",
            }

        parsed = self._parse_paper_row(row)
        paper_hash = row["paper_hash"]

        # 1. If a specific extracted section is requested, serve it explicitly tagged
        if section:
            sec_key = section.strip().lower()
            sec_map = {
                "summary": ("summary_md", row["summary_md"] or ""),
                "logic": ("symbolic_logic_md", row["symbolic_logic_md"] or ""),
                "symbolic_logic": ("symbolic_logic_md", row["symbolic_logic_md"] or ""),
                "cpp": ("cpp_examples_md", row["cpp_examples_md"] or ""),
                "code": ("cpp_examples_md", row["cpp_examples_md"] or ""),
                "extras": ("extras_md", row["extras_md"] or ""),
                "motivation": ("summary_md:motivation", parsed["motivation"]),
                "methodology": ("summary_md:methodology", parsed["methodology"]),
                "contributions": ("summary_md:contributions", parsed["contributions"]),
                "limitations": ("summary_md:limitations", parsed["limitations"]),
                "open_questions": (
                    "extras_md:open_questions",
                    parsed["open_questions"],
                ),
            }
            if sec_key in sec_map:
                label, text = sec_map[sec_key]
                excerpt = (
                    _extract_focused_excerpt(text, query, max_chars) if text else ""
                )
                return {
                    "found": bool(excerpt),
                    "paper_hash": paper_hash,
                    "paper_name": row["paper_name"],
                    "title": parsed["title"],
                    "arxiv_id": parsed["arxiv_id"],
                    "doi": parsed["doi"],
                    "processed_at": parsed["processed_at"],
                    "model_used": parsed["model_used"],
                    "ingestion_status": parsed["ingestion_status"],
                    "provenance_type": "llm_extracted_section",
                    "section": label,
                    "text": excerpt,
                    "truncated": len(text) > len(excerpt),
                }

        # 2. Try verbatim text from ocr_cache first
        passages = self._read_ocr_cache_passages(
            paper_hash, query=query, page=page, max_chars=max_chars
        )
        if passages:
            return {
                "found": True,
                "paper_hash": paper_hash,
                "paper_name": row["paper_name"],
                "title": parsed["title"],
                "arxiv_id": parsed["arxiv_id"],
                "doi": parsed["doi"],
                "processed_at": parsed["processed_at"],
                "model_used": parsed["model_used"],
                "ingestion_status": parsed["ingestion_status"],
                "provenance_type": "verbatim_pdf_ocr_cache",
                "passages": passages,
            }

        # 3. Try safe read-only PDF text extraction from DB-registered or hash-verified repaired pdf_path
        pdf_path_str = row["pdf_path"] or repaired_pdf_path or ""
        if pdf_path_str and not Path(pdf_path_str).is_file() and repaired_pdf_path:
            pdf_path_str = repaired_pdf_path
        if pdf_path_str:
            pdf_passages = self._read_registered_pdf_passages(
                pdf_path_str, query=query, page=page, max_chars=max_chars
            )
            if pdf_passages:
                return {
                    "found": True,
                    "paper_hash": paper_hash,
                    "paper_name": row["paper_name"],
                    "title": parsed["title"],
                    "arxiv_id": parsed["arxiv_id"],
                    "doi": parsed["doi"],
                    "processed_at": parsed["processed_at"],
                    "model_used": parsed["model_used"],
                    "ingestion_status": parsed["ingestion_status"],
                    "provenance_type": "verbatim_pdf_passage",
                    "passages": pdf_passages,
                }

        # 4. Fallback: return extracted summary/logic excerpt with explicit provenance label
        combined = "\n\n".join(
            part
            for part in [row["summary_md"] or "", row["symbolic_logic_md"] or ""]
            if part
        )
        excerpt = _extract_focused_excerpt(combined, query, max_chars)
        return {
            "found": bool(excerpt),
            "paper_hash": paper_hash,
            "paper_name": row["paper_name"],
            "title": parsed["title"],
            "arxiv_id": parsed["arxiv_id"],
            "doi": parsed["doi"],
            "processed_at": parsed["processed_at"],
            "model_used": parsed["model_used"],
            "ingestion_status": parsed["ingestion_status"],
            "provenance_type": "llm_extracted_fallback",
            "note": "Original PDF not accessible on disk and not in ocr_cache; returning LLM-extracted summary/formalisation.",
            "text": excerpt,
            "truncated": len(combined) > len(excerpt),
        }

    def _read_ocr_cache_passages(
        self,
        paper_hash: str,
        *,
        query: str | None,
        page: int | None,
        max_chars: int,
    ) -> list[dict[str, Any]]:
        conn = self._connect_ro()
        try:
            if page is not None:
                # Support both 1-indexed (human) and 0-indexed page requests
                rows = conn.execute(
                    "SELECT page_idx, text FROM ocr_cache WHERE paper_hash = ? AND page_idx IN (?, ?) ORDER BY page_idx LIMIT 2",
                    (paper_hash, max(0, page - 1), page),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT page_idx, text FROM ocr_cache WHERE paper_hash = ? ORDER BY page_idx LIMIT 60",
                    (paper_hash,),
                ).fetchall()
        finally:
            conn.close()

        if not rows:
            return []

        return _select_best_pages(
            [(int(r["page_idx"]) + 1, r["text"] or "") for r in rows],
            query=query,
            max_chars=max_chars,
        )

    def _read_registered_pdf_passages(
        self,
        pdf_path_str: str,
        *,
        query: str | None,
        page: int | None,
        max_chars: int,
    ) -> list[dict[str, Any]]:
        try:
            p = Path(pdf_path_str)
            if p.suffix.lower() != ".pdf" or not p.is_file():
                return []
            import fitz  # PyMuPDF (already installed in .venv)
        except Exception:
            return []

        pages_text: list[tuple[int, str]] = []
        try:
            with fitz.open(str(p)) as doc:
                n_pages = len(doc)
                if n_pages == 0:
                    return []
                if page is not None:
                    idx = max(0, min(n_pages - 1, page - 1))
                    txt = doc[idx].get_text("text") or ""
                    if txt.strip():
                        pages_text.append((idx + 1, txt))
                else:
                    # Bound scanned pages to avoid stalling on 500-page books
                    scan_n = min(n_pages, 40)
                    for i in range(scan_n):
                        txt = doc[i].get_text("text") or ""
                        if txt.strip():
                            pages_text.append((i + 1, txt))
        except Exception:
            return []

        return _select_best_pages(pages_text, query=query, max_chars=max_chars)


def _select_best_pages(
    pages: list[tuple[int, str]], *, query: str | None, max_chars: int
) -> list[dict[str, Any]]:
    if not pages:
        return []
    terms = tokenize_query(query or "")
    if not terms:
        out = []
        remaining = max_chars
        for pg, txt in pages[:3]:
            if remaining <= 100:
                break
            chunk = txt.strip()[:remaining]
            out.append({"page": pg, "score": 1.0, "text": chunk})
            remaining -= len(chunk)
        return out

    scored: list[tuple[float, int, str]] = []
    for pg, txt in pages:
        low = txt.lower()
        hits = sum(low.count(t) for t in terms)
        distinct = sum(1 for t in terms if t in low)
        if distinct == 0:
            continue
        score = distinct * 3.0 + min(hits, 20) * 0.25
        scored.append((score, pg, txt))

    if not scored:
        # Return first page excerpt when query terms don't literally appear
        pg, txt = pages[0]
        return [{"page": pg, "score": 0.0, "text": txt.strip()[:max_chars]}]

    scored.sort(key=lambda x: x[0], reverse=True)
    out = []
    remaining = max_chars
    for score, pg, txt in scored[:3]:
        if remaining <= 200:
            break
        per_page = min(remaining, max(600, max_chars // 2))
        excerpt = _extract_focused_excerpt(txt, query, per_page)
        out.append({"page": pg, "score": round(score, 2), "text": excerpt})
        remaining -= len(excerpt)
    return out


def _extract_focused_excerpt(text: str, query: str | None, max_chars: int) -> str:
    clean = (text or "").strip()
    if len(clean) <= max_chars:
        return clean
    terms = tokenize_query(query or "")
    if not terms:
        return clean[:max_chars].rstrip() + "…"
    low = clean.lower()
    best_pos = -1
    for t in terms:
        pos = low.find(t)
        if pos != -1 and (best_pos == -1 or pos < best_pos):
            best_pos = pos
    if best_pos == -1:
        return clean[:max_chars].rstrip() + "…"
    start = max(0, best_pos - max_chars // 4)
    end = min(len(clean), start + max_chars)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(clean) else ""
    return prefix + clean[start:end].strip() + suffix
