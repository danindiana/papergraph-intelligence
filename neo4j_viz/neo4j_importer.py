#!/usr/bin/env python3
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# neo4j_importer.py
# Parses processed paper output from the shared paper_store SQLite database
# and loads it into Neo4j graph database.
#
# Identity note: every Paper node is keyed by `paper_hash` (content hash),
# never by filename. Two source PDFs can share a generic scraped filename
# (e.g. "document.pdf", "main.pdf") while being entirely different papers —
# merging on name would silently collapse them onto one node, each sync
# overwriting the last. See docs/ARCHITECTURE.md -> "Neo4j Sync" for the
# 2026-11-29 incident this fixed and the historical duplicate-hash-node
# cleanup it still leaves as a follow-up.
#
# Mode note: `sync_nodes()` (fast, index-backed MERGEs) and
# `sync_relationships()` (the unindexed CONTAINS-based cross-link inference
# pass) are deliberately separable via --mode, because at this corpus's size
# the relationship pass alone can take minutes — far past any budget safe to
# share with the fast per-paper node sync. See paper_proc_smrtevict.py's
# _periodic_node_sync_worker / _periodic_relationship_sync_worker.
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

from neo4j import GraphDatabase

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import paper_store

NEO4J_URI = os.environ.get("NEO4J_URI", "bolt://localhost:7687")
NEO4J_USER = os.environ.get("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = os.environ.get("NEO4J_PASSWORD", "password123")


def extract_json_block(text: str) -> dict:
    """Attempts to find and parse a fenced JSON block from the text."""
    matches = list(
        re.finditer(r"```json\s*\n(.*?)\n```", text, re.DOTALL | re.IGNORECASE)
    )
    if matches:
        try:
            return json.loads(matches[-1].group(1))
        except json.JSONDecodeError:
            pass
    return {}


def clean_markdown_headers(content: str) -> dict:
    """Splits markdown content by H2 headers and returns a dict mapping headers to text."""
    sections = {}
    current_header = "Intro"
    current_text = []

    # Split lines
    for line in content.splitlines():
        if line.startswith("## "):
            if current_text:
                sections[current_header] = "\n".join(current_text).strip()
            current_header = line[3:].strip()
            current_text = []
        elif line.startswith("# "):
            # Skip title
            continue
        else:
            current_text.append(line)

    if current_text:
        sections[current_header] = "\n".join(current_text).strip()

    return sections


def parse_logic_definitions(text: str) -> list:
    """Parses definitions under Core Definitions & Notation."""
    definitions = []
    # Match bullet points: - **Name**: Description
    pattern = r"-\s*\*\*([^*]+)\*\*:\s*(.*)"
    for line in text.splitlines():
        m = re.match(pattern, line.strip())
        if m:
            definitions.append(
                {"name": m.group(1).strip(), "definition": m.group(2).strip()}
            )
    return definitions


def parse_logic_theorems(text: str) -> list:
    """Parses theorems and propositions."""
    theorems = []
    pattern = r"-\s*\*\*([^*]+)\*\*:\s*(.*)"
    for line in text.splitlines():
        m = re.match(pattern, line.strip())
        if m:
            theorems.append(
                {"name": m.group(1).strip(), "statement": m.group(2).strip()}
            )
    return theorems


def parse_logic_algorithms(text: str) -> list:
    """Parses pseudocode blocks."""
    algorithms = []
    # Split text by - **Algorithm Name**: but ignore - **Invariant**:
    pattern = r"-\s*\*\*(?![Ii]nvariant\*\*)([^*]+)\*\*:\s*"
    parts = re.split(pattern, text)
    if len(parts) > 1:
        # parts[0] is intro text before the first algorithm
        for i in range(1, len(parts), 2):
            alg_name = parts[i].strip()
            rest = parts[i + 1] if i + 1 < len(parts) else ""
            # Extract code blocks
            code_m = re.search(r"```(?:pseudocode)?\s*\n(.*?)\n```", rest, re.DOTALL)
            code = code_m.group(1).strip() if code_m else ""
            # Extract invariant/complexity
            invariant = ""
            inv_m = re.search(r"-\s*\*\*Invariant\*\*:\s*(.*)", rest, re.IGNORECASE)
            if inv_m:
                invariant = inv_m.group(1).strip()
            algorithms.append(
                {"name": alg_name, "pseudocode": code, "invariant": invariant}
            )
    return algorithms


def parse_cpp_examples(content: str) -> list:
    """Parses C++ examples from 03_cpp_examples.md."""
    examples = []
    # Split by ### Example
    parts = re.split(r"###\s*Example\s*\d+:\s*", content)
    if len(parts) > 1:
        for part in parts[1:]:
            lines = part.splitlines()
            if not lines:
                continue
            title = lines[0].strip()
            rest = "\n".join(lines[1:])
            # Extract code block
            code_m = re.search(r"```cpp\s*\n(.*?)\n```", rest, re.DOTALL)
            code = code_m.group(1).strip() if code_m else ""
            examples.append({"title": title, "code": code})
    return examples


def _sanitize_items(items) -> list:
    """The per-item LLM JSON output occasionally doesn't match the expected
    {name, ...} dict shape (e.g. a bare string in the list instead of an
    object). Drop anything that isn't a dict rather than letting a single
    malformed paper crash the whole corpus's sync."""
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def _safe_str(d: dict, key: str) -> str:
    """dict.get(key, "") only substitutes the default when the key is
    ABSENT — an explicit `"key": null` in the source JSON makes it return
    None instead, which crashes a Cypher MERGE on that property. Coerce
    None/non-string values to an empty string."""
    val = d.get(key)
    return val if isinstance(val, str) else ""


def _connect_with_retry(max_attempts: int = 5):
    driver = None
    for attempt in range(1, max_attempts + 1):
        try:
            driver = GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASSWORD))
            driver.verify_connectivity()
            print("✅ Connected to Neo4j successfully!")
            return driver
        except Exception as e:
            if driver is not None:
                driver.close()
                driver = None
            if attempt == max_attempts:
                print(
                    f"❌ Failed to connect to Neo4j after {max_attempts} attempts: {e}"
                )
                return None
            # The host machine is often CPU-starved by concurrent LLM inference at the
            # moment this subprocess is spawned, which can push the driver's handshake
            # past Neo4j's 30s auth timeout on the first try. Back off and retry.
            wait = 2**attempt
            print(
                f"⚠️  Connect attempt {attempt}/{max_attempts} failed ({e}); retrying in {wait}s..."
            )
            time.sleep(wait)
    return None


def _ensure_indexes(driver) -> None:
    # paper_hash has NO uniqueness constraint (yet): 945 pre-existing paper_hash
    # values are already duplicated across separate Paper nodes, left behind by
    # the old name-keyed MERGE whenever a PDF got renamed after its first sync
    # (rename -> new $name -> old code's MERGE on name created a second node
    # under the new name, orphaning the first with the same paper_hash
    # property). A uniqueness constraint would refuse to install while that
    # data exists. Index-only for now; coalescing those duplicate nodes is a
    # separate follow-up (see docs/ARCHITECTURE.md -> "Neo4j Sync").
    try:
        with driver.session() as session:
            session.run(
                "CREATE INDEX paper_hash_idx IF NOT EXISTS FOR (p:Paper) ON (p.paper_hash)"
            )
            session.run(
                "CREATE INDEX paper_name_idx IF NOT EXISTS FOR (p:Paper) ON (p.name)"
            )
            session.run(
                "CREATE INDEX paper_relationships_synced_idx IF NOT EXISTS FOR (p:Paper) ON (p.relationships_synced)"
            )
            session.run(
                "CREATE INDEX concept_name_idx IF NOT EXISTS FOR (c:Concept) ON (c.name)"
            )
            session.run(
                "CREATE INDEX theorem_name_idx IF NOT EXISTS FOR (t:Theorem) ON (t.name)"
            )
            session.run(
                "CREATE INDEX algorithm_name_idx IF NOT EXISTS FOR (a:Algorithm) ON (a.name)"
            )
            session.run(
                "CREATE INDEX codesnippet_title_idx IF NOT EXISTS FOR (c:CodeSnippet) ON (c.title)"
            )
    except Exception as e:
        print(f"  ⚠️ Could not ensure indexes exist (continuing without them): {e}")


def sync_nodes(driver, db_path: Path) -> set:
    """Steps 1-6: MERGE Paper/Concept/Theorem/Algorithm/CodeSnippet/Diagram
    nodes for every paper_hash not already in the graph. Fast and
    index-backed — safe to run on a tight (seconds-to-low-minutes) budget.

    Every Paper node touched here is (re)stamped `relationships_synced:
    false`, which is what tells the decoupled relationship pass (see
    sync_relationships) that this paper is pending cross-link inference.

    Returns the set of paper_hash values touched this run.
    """
    if not db_path.exists():
        print(f"❌ Database does not exist: {db_path}")
        return set()
    conn = paper_store.connect(db_path)

    # Fetch every already-synced Paper's hash in ONE query, so unchanged
    # papers can be skipped without redoing their (many-round-trip) Cypher
    # work. See docs/FINDINGS.md (speculative-paper-proc) for the >1hr full
    # rescan this was originally added to avoid.
    already_synced = {}
    try:
        with driver.session() as session:
            for rec in session.run(
                "MATCH (p:Paper) WHERE p.paper_hash IS NOT NULL RETURN p.paper_hash AS hash"
            ):
                already_synced[rec["hash"]] = rec["hash"]
        print(
            f"⚡ {len(already_synced)} papers already synced (will skip unchanged ones)"
        )
    except Exception as e:
        print(f"  ⚠️ Could not pre-fetch synced hashes, will re-sync everything: {e}")

    total_papers = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    synced = 0
    touched_hashes = set()
    try:
        for record in paper_store.iter_papers_for_sync(
            conn, since_hash_map=already_synced
        ):
            paper_name = record.paper_name
            paper_hash = record.paper_hash

            synced += 1
            touched_hashes.add(paper_hash)
            print(f"\n📂 Processing paper: {paper_name} ({paper_hash})...")

            try:
                # Initialize default properties
                motivation = ""
                methodology = ""
                contributions = ""
                limitations = ""
                significance = ""
                extras = ""
                defs, algs, cpp_examples = [], [], []

                # 2. Parse Summary
                if record.summary_md:
                    sum_sections = clean_markdown_headers(record.summary_md)
                    motivation = sum_sections.get("Motivation & Problem Statement", "")
                    methodology = sum_sections.get("Core Methodology", "")
                    contributions = sum_sections.get("Key Contributions", "")
                    limitations = sum_sections.get("Limitations & Failure Modes", "")
                    significance = sum_sections.get("Significance", "")

                # 3. Parse Extras
                if record.extras_md:
                    extras = record.extras_md.strip()

                # Create/update the Paper node. Identity key is paper_hash, NOT
                # name — a generic filename (document.pdf, main.pdf, ...) can
                # legitimately belong to many distinct papers.
                with driver.session() as session:
                    session.run(
                        """
                        MERGE (p:Paper {paper_hash: $paper_hash})
                        SET p += {
                            name: $name,
                            pdf_path: $pdf_path,
                            page_count: $page_count,
                            chunk_strategy: $chunk_strategy,
                            processed_at: $processed_at,
                            motivation: $motivation,
                            methodology: $methodology,
                            contributions: $contributions,
                            limitations: $limitations,
                            significance: $significance,
                            extras: $extras,
                            relationships_synced: false
                        }
                    """,
                        {
                            "paper_hash": paper_hash,
                            "name": paper_name,
                            "pdf_path": record.pdf_path or "",
                            "page_count": record.page_count or 0,
                            "chunk_strategy": record.chunk_strategy or "",
                            "processed_at": record.processed_at or "",
                            "motivation": motivation,
                            "methodology": methodology,
                            "contributions": contributions,
                            "limitations": limitations,
                            "significance": significance,
                            "extras": extras,
                        },
                    )
                    print(f"  📝 Created/updated Paper node: {paper_name}")

                # 4. Parse Logic Definitions, Theorems, Algorithms
                if record.symbolic_logic_md:
                    logic_content = record.symbolic_logic_md

                    logic_json = extract_json_block(logic_content)
                    if logic_json and (
                        "concepts" in logic_json
                        or "theorems" in logic_json
                        or "algorithms" in logic_json
                    ):
                        defs = _sanitize_items(logic_json.get("concepts", []))
                        theorems = _sanitize_items(logic_json.get("theorems", []))
                        algs = _sanitize_items(logic_json.get("algorithms", []))
                    else:
                        logic_sections = clean_markdown_headers(logic_content)
                        defs = parse_logic_definitions(
                            logic_sections.get("1. Core Definitions & Notation", "")
                        )
                        theorems = parse_logic_theorems(
                            logic_sections.get("2. Key Theorems & Propositions", "")
                        )
                        algs = parse_logic_algorithms(
                            logic_sections.get("3. Algorithm Formalisation", "")
                        )

                    with driver.session() as session:
                        for d in defs:
                            cname = _safe_str(d, "name").strip()
                            if not cname:
                                continue
                            session.run(
                                """
                                MATCH (p:Paper {paper_hash: $paper_hash})
                                MERGE (c:Concept {name: $name})
                                ON CREATE SET c.definition = $definition
                                MERGE (p)-[:DEFINES]->(c)
                            """,
                                {
                                    "paper_hash": paper_hash,
                                    "name": cname,
                                    "definition": _safe_str(d, "description")
                                    or _safe_str(d, "definition"),
                                },
                            )
                    print(f"  🔣 Imported {len(defs)} Core Concepts")

                    with driver.session() as session:
                        for t in theorems:
                            tname = _safe_str(t, "name").strip()
                            if not tname:
                                continue
                            session.run(
                                """
                                MATCH (p:Paper {paper_hash: $paper_hash})
                                MERGE (t:Theorem {name: $name})
                                SET t.statement = $statement,
                                    t.epistemic_class = coalesce($epistemic_class, t.epistemic_class)
                                MERGE (p)-[:PROPOSES]->(t)
                            """,
                                {
                                    "paper_hash": paper_hash,
                                    "name": tname,
                                    "statement": _safe_str(t, "statement"),
                                    "epistemic_class": _safe_str(t, "epistemic_class")
                                    or None,
                                },
                            )
                    print(f"  📐 Imported {len(theorems)} Theorems")

                    with driver.session() as session:
                        for a in algs:
                            session.run(
                                """
                                MATCH (p:Paper {paper_hash: $paper_hash})
                                MERGE (alg:Algorithm {name: $name})
                                SET alg.pseudocode = $code, alg.invariant = $invariant
                                MERGE (p)-[:FORMALISES]->(alg)
                            """,
                                {
                                    "paper_hash": paper_hash,
                                    "name": _safe_str(a, "name"),
                                    "code": _safe_str(a, "pseudocode"),
                                    "invariant": _safe_str(a, "invariant"),
                                },
                            )
                    print(f"  🤖 Imported {len(algs)} Algorithms")

                # 5. Parse C++ Examples
                if record.cpp_examples_md:
                    cpp_content = record.cpp_examples_md

                    cpp_json = extract_json_block(cpp_content)
                    if cpp_json and "examples" in cpp_json:
                        cpp_examples = _sanitize_items(cpp_json.get("examples", []))
                    else:
                        cpp_examples = parse_cpp_examples(cpp_content)

                    with driver.session() as session:
                        for c in cpp_examples:
                            session.run(
                                """
                                MATCH (p:Paper {paper_hash: $paper_hash})
                                MERGE (code:CodeSnippet {title: $title})
                                SET code.language = 'cpp', code.code = $code
                                MERGE (p)-[:PROVIDES_CODE]->(code)
                            """,
                                {
                                    "paper_hash": paper_hash,
                                    "title": _safe_str(c, "name")
                                    or _safe_str(c, "title"),
                                    "code": _safe_str(c, "code"),
                                },
                            )
                    print(f"  💻 Imported {len(cpp_examples)} C++ Examples")

                # 6. Parse Diagrams
                diagrams = paper_store.load_diagrams(conn, paper_hash)
                if diagrams:
                    with driver.session() as session:
                        for d in diagrams:
                            # No leading slash: neo4j_viz/{index,webgl}.html render
                            # this as `<img src="/${props.svg_path}">`, prepending
                            # the slash themselves — a leading slash here would
                            # produce a protocol-relative "//diagram/..." URL.
                            svg_path = f"diagram/{paper_hash}/{d.idx}.svg"
                            session.run(
                                """
                                MATCH (p:Paper {paper_hash: $paper_hash})
                                MERGE (dg:Diagram {title: $title})
                                SET dg.dot_src = $dot, dg.svg_path = $svg
                                MERGE (p)-[:HAS_DIAGRAM]->(dg)
                            """,
                                {
                                    "paper_hash": paper_hash,
                                    "title": d.title,
                                    "dot": d.dot_src,
                                    "svg": svg_path,
                                },
                            )
                    print(f"  📊 Imported {len(diagrams)} DOT/SVG Diagrams")

            except Exception as e:
                print(
                    f"  ⚠️  Error processing paper {paper_name!r} — skipping this paper, continuing batch: {e}"
                )
                continue
    finally:
        conn.close()

    print(
        f"⚡ Skipped {total_papers - synced} unchanged paper(s) (matching paper_hash already in graph)"
    )
    print(f"🎉 Node sync complete — {synced} paper(s) touched this run.")
    return touched_hashes


def sync_relationships(driver, touched_hashes=None) -> None:
    """Step 7: cross-link inference (MENTIONS / REFERS_TO / IMPLEMENTS).

    This is an unindexed CONTAINS substring scan on one side of each
    comparison — Neo4j has no index support for substring CONTAINS — so even
    scoped to a touched-node set it costs O(touched x all). At this corpus's
    size (~100k Concept nodes) that alone takes well over a minute, which is
    why it is run on its own slower cadence with a much longer timeout
    rather than inline with sync_nodes() (see paper_proc_smrtevict.py).

    If `touched_hashes` is None (standalone `--mode relationships` run), the
    pending set is instead whatever Neo4j has flagged
    `relationships_synced=false` (or never set) — i.e. every paper a node
    sync has touched since the last time this completed for it.
    """
    if touched_hashes is None:
        with driver.session() as session:
            touched_hashes = {
                rec["hash"]
                for rec in session.run(
                    "MATCH (p:Paper) WHERE p.relationships_synced = false OR p.relationships_synced IS NULL "
                    "RETURN p.paper_hash AS hash"
                )
                if rec["hash"] is not None
            }

    if not touched_hashes:
        print(
            "⏭️  No papers pending relationship sync — skipping full-graph relationship rescan"
        )
        print("🎉 Relationship sync complete!")
        return

    print(
        f"\n🔗 Generating concept inter-link relationships for {len(touched_hashes)} pending paper(s)..."
    )
    touched_hashes_list = list(touched_hashes)

    with driver.session() as session:
        touched_papers_list = [
            rec["name"]
            for rec in session.run(
                "MATCH (p:Paper) WHERE p.paper_hash IN $hashes RETURN p.name AS name",
                {"hashes": touched_hashes_list},
            )
        ]
        touched_concepts_list = [
            rec["name"]
            for rec in session.run(
                "MATCH (p:Paper)-[:DEFINES]->(c:Concept) WHERE p.paper_hash IN $hashes "
                "RETURN DISTINCT c.name AS name",
                {"hashes": touched_hashes_list},
            )
        ]
        touched_algorithms_list = [
            rec["name"]
            for rec in session.run(
                "MATCH (p:Paper)-[:FORMALISES]->(a:Algorithm) WHERE p.paper_hash IN $hashes "
                "RETURN DISTINCT a.name AS name",
                {"hashes": touched_hashes_list},
            )
        ]
        touched_codesnippets_list = [
            rec["title"]
            for rec in session.run(
                "MATCH (p:Paper)-[:PROVIDES_CODE]->(c:CodeSnippet) WHERE p.paper_hash IN $hashes "
                "RETURN DISTINCT c.title AS title",
                {"hashes": touched_hashes_list},
            )
        ]

    LEXICAL_ALGO_VERSION = "lexical_v2"
    try:
        from paper_consolidator.normalization import is_valid_lexical_match_term
    except Exception:

        def is_valid_lexical_match_term(term: str) -> bool:  # type: ignore[misc]
            return bool(term and len(term.strip()) >= 4)

    # Filter touched concept terms so empty strings, 1-char variables, generic hubs,
    # and short substring-collision traps ('TIO', 'ENT', 'TIN', ...) never generate new edges.
    safe_touched_concepts = [
        c for c in touched_concepts_list if is_valid_lexical_match_term(c)
    ]

    # Build a Cypher regex helper for word-boundary matching rather than raw substring CONTAINS.
    # Preserves all existing legacy relationships untouched; tags newly created ones with algo_version.
    def _escape_regex(term: str) -> str:
        return re.sub(r"([\\.^$|?*+()\[\]{}])", r"\\\1", term.strip())

    safe_concept_pairs = [
        {
            "name": c,
            "regex": r"(?i).*(?:^|[^a-z0-9_])"
            + _escape_regex(c)
            + r"(?:$|[^a-z0-9_]).*",
        }
        for c in safe_touched_concepts
    ]

    with driver.session() as session:
        # MENTIONS: Paper -> Concept (word-boundary gated, hub-safe, versioned)
        if touched_papers_list:
            session.run(
                """
                MATCH (p:Paper), (c:Concept)
                WHERE p.name IN $touched
                  AND c.name IS NOT NULL
                  AND size(trim(c.name)) >= 4
                  AND NOT (p)-[:DEFINES]->(c)
                  AND COUNT { (c)--() } <= 2000
                  AND (toLower(coalesce(p.motivation, '')) CONTAINS toLower(c.name)
                       OR toLower(coalesce(p.methodology, '')) CONTAINS toLower(c.name))
                WITH p, c
                WHERE coalesce(p.motivation, '') =~ ('(?is).*\\b' + replace(replace(c.name, '\\', '\\\\'), '.', '\\.') + '\\b.*')
                   OR coalesce(p.methodology, '') =~ ('(?is).*\\b' + replace(replace(c.name, '\\', '\\\\'), '.', '\\.') + '\\b.*')
                MERGE (p)-[r:MENTIONS]->(c)
                ON CREATE SET r.algo_version = $ver, r.edge_provenance = 'inferred_lexical_link'
            """,
                {"touched": touched_papers_list, "ver": LEXICAL_ALGO_VERSION},
            )
        if safe_concept_pairs:
            session.run(
                """
                UNWIND $pairs AS item
                MATCH (c:Concept {name: item.name})
                WHERE COUNT { (c)--() } <= 2000
                MATCH (p:Paper)
                WHERE NOT (p)-[:DEFINES]->(c)
                  AND (toLower(coalesce(p.motivation, '')) CONTAINS toLower(c.name)
                       OR toLower(coalesce(p.methodology, '')) CONTAINS toLower(c.name))
                  AND (coalesce(p.motivation, '') =~ item.regex
                       OR coalesce(p.methodology, '') =~ item.regex)
                MERGE (p)-[r:MENTIONS]->(c)
                ON CREATE SET r.algo_version = $ver, r.edge_provenance = 'inferred_lexical_link'
            """,
                {"pairs": safe_concept_pairs, "ver": LEXICAL_ALGO_VERSION},
            )

        # REFERS_TO: Concept -> Concept (word-boundary gated, excludes noise hubs)
        if safe_concept_pairs:
            session.run(
                """
                UNWIND $pairs AS item
                MATCH (c1:Concept {name: item.name}), (c2:Concept)
                WHERE c1 <> c2
                  AND c2.name IS NOT NULL
                  AND size(trim(c2.name)) >= 4
                  AND COUNT { (c2)--() } <= 2000
                  AND toLower(coalesce(c1.definition, '')) CONTAINS toLower(c2.name)
                WITH c1, c2
                WHERE coalesce(c1.definition, '') =~ ('(?is).*\\b' + replace(replace(c2.name, '\\', '\\\\'), '.', '\\.') + '\\b.*')
                MERGE (c1)-[r:REFERS_TO]->(c2)
                ON CREATE SET r.algo_version = $ver, r.edge_provenance = 'inferred_lexical_link'
            """,
                {"pairs": safe_concept_pairs, "ver": LEXICAL_ALGO_VERSION},
            )
            session.run(
                """
                UNWIND $pairs AS item
                MATCH (c2:Concept {name: item.name})
                WHERE COUNT { (c2)--() } <= 2000
                MATCH (c1:Concept)
                WHERE c1 <> c2
                  AND toLower(coalesce(c1.definition, '')) CONTAINS toLower(c2.name)
                  AND coalesce(c1.definition, '') =~ item.regex
                MERGE (c1)-[r:REFERS_TO]->(c2)
                ON CREATE SET r.algo_version = $ver, r.edge_provenance = 'inferred_lexical_link'
            """,
                {"pairs": safe_concept_pairs, "ver": LEXICAL_ALGO_VERSION},
            )

        # IMPLEMENTS: Algorithm -> Concept (word-boundary gated, rejects short noise terms)
        if touched_algorithms_list:
            session.run(
                """
                MATCH (a:Algorithm), (c:Concept)
                WHERE a.name IN $touched
                  AND c.name IS NOT NULL
                  AND size(trim(c.name)) >= 4
                  AND COUNT { (c)--() } <= 2000
                  AND (toLower(a.name) CONTAINS toLower(c.name)
                       OR toLower(c.name) CONTAINS toLower(a.name))
                MERGE (a)-[r:IMPLEMENTS]->(c)
                ON CREATE SET r.algo_version = $ver, r.edge_provenance = 'inferred_lexical_link'
            """,
                {"touched": touched_algorithms_list, "ver": LEXICAL_ALGO_VERSION},
            )
        if safe_concept_pairs:
            session.run(
                """
                UNWIND $pairs AS item
                MATCH (c:Concept {name: item.name})
                WHERE COUNT { (c)--() } <= 2000
                MATCH (a:Algorithm)
                WHERE a.name IS NOT NULL AND size(trim(a.name)) >= 4
                  AND (a.name =~ item.regex OR toLower(c.name) CONTAINS toLower(a.name))
                MERGE (a)-[r:IMPLEMENTS]->(c)
                ON CREATE SET r.algo_version = $ver, r.edge_provenance = 'inferred_lexical_link'
            """,
                {"pairs": safe_concept_pairs, "ver": LEXICAL_ALGO_VERSION},
            )

        # IMPLEMENTS: CodeSnippet -> Concept (word-boundary gated)
        if touched_codesnippets_list:
            session.run(
                """
                MATCH (code:CodeSnippet), (c:Concept)
                WHERE code.title IN $touched
                  AND c.name IS NOT NULL
                  AND size(trim(c.name)) >= 4
                  AND COUNT { (c)--() } <= 2000
                  AND toLower(code.title) CONTAINS toLower(c.name)
                MERGE (code)-[r:IMPLEMENTS]->(c)
                ON CREATE SET r.algo_version = $ver, r.edge_provenance = 'inferred_lexical_link'
            """,
                {"touched": touched_codesnippets_list, "ver": LEXICAL_ALGO_VERSION},
            )
        if safe_concept_pairs:
            session.run(
                """
                UNWIND $pairs AS item
                MATCH (c:Concept {name: item.name})
                WHERE COUNT { (c)--() } <= 2000
                MATCH (code:CodeSnippet)
                WHERE code.title IS NOT NULL
                  AND code.title =~ item.regex
                MERGE (code)-[r:IMPLEMENTS]->(c)
                ON CREATE SET r.algo_version = $ver, r.edge_provenance = 'inferred_lexical_link'
            """,
                {"pairs": safe_concept_pairs, "ver": LEXICAL_ALGO_VERSION},
            )

        session.run(
            "MATCH (p:Paper) WHERE p.paper_hash IN $hashes SET p.relationships_synced = true",
            {"hashes": touched_hashes_list},
        )

    print(
        f"🎉 Relationship sync complete — {len(touched_hashes)} paper(s) marked up to date."
    )


def main():
    parser = argparse.ArgumentParser(
        description="Sync paper_store SQLite data into Neo4j."
    )
    parser.add_argument(
        "db_path",
        nargs="?",
        default=None,
        help="Path to papers.db (default: paper_store.resolve_db_path())",
    )
    parser.add_argument(
        "--mode",
        choices=["full", "nodes", "relationships"],
        default="full",
        help=(
            "full (default): node sync + relationship inference in one pass — matches the "
            "original pre-decoupling behavior, for manual/standalone runs. "
            "nodes: fast Paper/Concept/Theorem/Algorithm/CodeSnippet/Diagram MERGE only, no "
            "relationship inference. "
            "relationships: only the cross-link inference pass, scoped to whatever Neo4j has "
            "flagged relationships_synced=false."
        ),
    )
    args = parser.parse_args()

    db_path = Path(args.db_path) if args.db_path else paper_store.resolve_db_path()

    print(f"🔗 Connecting to Neo4j at {NEO4J_URI}...")
    driver = _connect_with_retry()
    if driver is None:
        return

    try:
        print("🔄 Ensuring database graph is ready...")
        _ensure_indexes(driver)

        touched = None
        if args.mode in ("full", "nodes"):
            touched = sync_nodes(driver, db_path)

        if args.mode == "full":
            sync_relationships(driver, touched)
        elif args.mode == "relationships":
            sync_relationships(driver, None)
    finally:
        driver.close()


if __name__ == "__main__":
    main()
