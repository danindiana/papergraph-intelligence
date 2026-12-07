"""Canonical LLM extraction prompts shared across all Paper Processor scripts."""

from __future__ import annotations

import textwrap

PROMPTS: dict[str, str] = {
    "summary": textwrap.dedent("""\
        Write a comprehensive, well-structured scientific summary of this document.
        Start with a brief Bibliographic Identity header (only fields present in the source; mark missing fields as 'not_present_in_source'):
          - Canonical Title, Authors, Publication Date, DOI / arXiv ID, Venue, Document Type (research_paper | survey_or_review | technical_specification | supplementary_or_slides | news_or_digest | unknown).
        Your summary must cover ALL of the following (mark any category genuinely absent from the source as 'Not present in source' rather than fabricating):
          1. Motivation & Problem Statement — what scientific gap does this address?
          2. Core Methodology & Formal Mechanisms — how does the approach work, including governing assumptions and constraints?
          3. Key Contributions — what is genuinely novel?
          4. Experimental Setup, Baselines & Quantitative Results — benchmarks, datasets, metrics, numbers, and any negative findings.
          5. Limitations & Failure Modes — where does the approach break down or fail?
          6. Significance — how does this advance the field?
        Be thorough and precise. Use section headers."""),
    "logic": textwrap.dedent("""\
        Refactor the document's core scientific content using rigorous symbolic logic and formal notation.
        Preserve strict epistemic accuracy: do NOT label programming conventions, empirical trends, or speculative claims as proven theorems.
        Structure your response as:

        ## 1. Core Definitions & Notation
        Define all entities, sets, variables, domains/codomains, units/dimensions, and functions with formal notation (∈, ⊂, →, ℝⁿ, etc.)

        ## 2. Key Theorems, Propositions & Assumptions
        State the paper's central claims as formal propositions with ∀, ∃, →, ↔ quantifiers, explicitly tagging whether each is a proven_theorem (with proof in source), extracted_proposition, mathematical_assumption, mathematical_conjecture, empirical_observation, or author_hypothesis.

        ## 3. Algorithm Formalisation
        Express each major algorithm using pseudocode with mathematical notation,
        preconditions, postconditions, loop invariants, and complexity bounds (O, Ω, Θ).

        ## 4. Optimality, Constraints & Convergence Conditions
        State any convergence theorems, constraints, loss landscape properties, or PAC-learning bounds.

        ## 5. Information-Theoretic View
        Express the core learning objective using entropy H(·), KL divergence, mutual information I(·;·) where applicable (or mark 'Not applicable' if absent).

        At the very end of your response, output a fenced JSON block containing all parsed concepts, theorems, and algorithms.
        Use this backward-compatible schema (extra fields are optional and safe):
        ```json
        {
          "bibliographic": {"canonical_title": "", "doi": "", "arxiv_id": "", "document_type": "research_paper"},
          "concepts": [{"name": "Concept Name", "description": "Concept Description", "epistemic_class": "scientific_definition"}],
          "theorems": [{"name": "Proposition Name", "statement": "Formal Statement", "epistemic_class": "extracted_proposition", "proof_in_source": false}],
          "algorithms": [{"name": "Algorithm Name", "pseudocode": "Brief pseudocode text", "invariant": "Invariant condition", "complexity": ""}],
          "assumptions": ["Explicit governing assumption or constraint"],
          "completeness": {"definitions": "present_and_extracted", "mathematical_formulations": "present_and_extracted", "algorithms": "present_and_extracted"}
        }
        ```"""),
    "cpp": textwrap.dedent("""\
        Refactor the paper's core insights using well-crafted C++ code examples.
        Requirements:
          - Use modern C++20 / C++23 (concepts, ranges, coroutines, std::expected, etc.)
          - Implement the key algorithms and data structures described in the paper
          - Each code block must open with a comment block citing the relevant paper section/equation
          - Provide at least 3 self-contained, compilable examples
          - Include a main() that exercises each implementation with sample data
          - Prefer STL containers and algorithms; avoid raw owning pointers
          - Show template metaprogramming or concept constraints where they model the paper's abstractions
          - Add inline comments explaining the mapping from math → code
          
        At the very end of your response, output a fenced JSON block containing all C++ examples.
        Use this exact schema:
        ```json
        {
          "examples": [{"name": "Example Name", "code": "The full C++ code string", "complexity": "Big O string if applicable"}]
        }
        ```"""),
    "extras": textwrap.dedent("""\
        Provide deep additional analysis beyond what the paper itself claims:

        ## 1. Open Questions
        What does this paper leave unresolved? What follow-up experiments are obviously needed?

        ## 2. Related Work & Connections
        How does this relate to other landmark AI/ML papers? What does it supersede?
        What does it complement? Are there surprising connections to other subfields?

        ## 3. Practical Deployment Considerations
        Real-world tradeoffs: latency, memory, data requirements, failure modes in production.

        ## 4. Critical Assessment
        Evaluate the paper's claims critically:
          - Is the experimental setup fair and reproducible?
          - Are there cherry-picked baselines?
          - Do the ablations actually support the claimed conclusions?

        ## 5. Surprising or Underappreciated Insights
        What does the paper imply but not say explicitly? What would a careful reader notice
        that a casual reader would miss?

        ## 6. One-Paragraph Pitch & One-Paragraph Critique
        Steelman the paper in one paragraph. Then write the strongest possible critique in one paragraph."""),
}

DIAGRAM_PROMPT: str = textwrap.dedent("""\
    Generate exactly 6 Graphviz DOT diagrams that illuminate this AI/ML paper from 6 different angles:

      Diagram 1 — High-Level Architecture / System Overview
      Diagram 2 — Data Flow & Processing Pipeline
      Diagram 3 — Core Algorithm as a Flowchart
      Diagram 4 — Concept Taxonomy / Knowledge Hierarchy
      Diagram 5 — Training Loop / Optimisation Dynamics
      Diagram 6 — Comparison vs Prior Art (or Ablation Structure)

    ══ MANDATORY VISUAL STYLE (apply to EVERY diagram) ══
    Include these exact two statements, verbatim, as the first two lines inside
    every "digraph G {" body (this is real DOT syntax — copy it exactly,
    do not paraphrase or restructure it):
      bgcolor="black";
      node [style=filled, fillcolor="#0a0a0a", fontname="Courier New", fontsize=11];

      Use NEON accent colours for borders, labels, and edges. Pick from:
        Electric Green  #00FF41    Hot Magenta  #FF00FF    Cyan      #00FFFF
        Neon Orange     #FF6600    Volt Yellow  #FFFF00    Hot Pink  #FF0055
        Chartreuse      #7FFF00    Electric Blue #0080FF   Lavender  #DA70FF
      Edges: penwidth=2.0, use neon colours (vary per diagram)
      Graph titles: set label="..." and labelloc=t and a bright fontcolor="..."
        as attributes of the digraph itself (not inside a subgraph/cluster).
      Mix rankdir=LR and rankdir=TB between diagrams for variety.
      Every line must be valid, renderable Graphviz DOT syntax — no
      pseudo-syntax, no descriptive labels standing in for real statements.

    ══ OUTPUT FORMAT — strictly follow this delimiter pattern ══
    ===DIAGRAM_START: <Descriptive Title for Diagram N>===
    digraph G {
      // ... full valid DOT source ...
    }
    ===DIAGRAM_END===

    Output ONLY the 6 delimited DOT blocks. No prose before, between, or after.""")
