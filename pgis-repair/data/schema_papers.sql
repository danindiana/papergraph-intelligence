-- index: idx_diagrams_hash
CREATE INDEX idx_diagrams_hash   ON diagrams(paper_hash);

-- index: idx_papers_name
CREATE INDEX idx_papers_name     ON papers(paper_name);

-- index: idx_papers_pdf_path
CREATE INDEX idx_papers_pdf_path ON papers(pdf_path);

-- index: sqlite_autoindex_diagrams_1
;

-- index: sqlite_autoindex_ocr_cache_1
;

-- index: sqlite_autoindex_papers_1
;

-- index: sqlite_autoindex_processing_locks_1
;

-- table: diagrams
CREATE TABLE diagrams (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_hash  TEXT NOT NULL REFERENCES papers(paper_hash) ON DELETE CASCADE,
    idx         INTEGER NOT NULL,
    title       TEXT NOT NULL,
    dot_src     TEXT NOT NULL,
    svg_content TEXT,
    UNIQUE(paper_hash, idx)
);

-- table: ocr_cache
CREATE TABLE ocr_cache (
    paper_hash  TEXT NOT NULL,
    page_idx    INTEGER NOT NULL,
    text        TEXT NOT NULL,
    PRIMARY KEY (paper_hash, page_idx)
);

-- table: papers
CREATE TABLE papers (
    paper_hash          TEXT PRIMARY KEY,
    paper_name          TEXT NOT NULL,
    pdf_path            TEXT NOT NULL,
    page_count          INTEGER,
    chunk_strategy      TEXT,
    model_used          TEXT,
    code_model          TEXT,
    processed_at        TEXT,
    sections_completed  TEXT NOT NULL DEFAULT '[]',
    summary_md          TEXT,
    symbolic_logic_md   TEXT,
    cpp_examples_md     TEXT,
    extras_md           TEXT,
    diagrams_raw_output TEXT,
    source_corpus       TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

-- table: processing_locks
CREATE TABLE processing_locks (
    pdf_path    TEXT PRIMARY KEY,
    claimed_at  REAL NOT NULL,
    claimed_by  TEXT
);

-- table: sqlite_sequence
CREATE TABLE sqlite_sequence(name,seq);
