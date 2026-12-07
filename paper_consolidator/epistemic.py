"""Epistemic classification and extraction completeness accounting.

Addresses Section 3.7 and Section 9:
- Prevents programming conventions (e.g. main(), entry points), news digests,
  or speculative ontologies from being treated as proven mathematical theorems.
- Distinguishes author-labeled theorems from proof-verified theorems, empirical
  results, hypotheses, definitions, limitations, and LLM-inferred links.
- Records explicit extraction completeness statuses so absence of an extraction
  is never confused with absence from the source document.
"""

from __future__ import annotations

import re
from typing import Any

EPISTEMIC_CLASSES: frozenset[str] = frozenset(
    {
        "scientific_definition",
        "mathematical_assumption",
        "mathematical_conjecture",
        "proven_theorem",
        "extracted_proposition",
        "empirical_observation",
        "experimental_result",
        "statistical_inference",
        "author_hypothesis",
        "engineering_design",
        "algorithm",
        "speculative_assertion",
        "literature_citation",
        "limitation",
        "negative_result",
        "llm_inferred_relationship",
    }
)

COMPLETENESS_STATUSES: frozenset[str] = frozenset(
    {
        "present_and_extracted",
        "not_present_in_source",
        "not_applicable",
        "extraction_incomplete",
        "unable_to_determine",
    }
)

# Heuristic patterns for spotting non-theorem / misclassified entities
_SOFTWARE_CONVENTION_RE = re.compile(
    r"\b(main\s*\(\)|__name__\s*==|entry[\s\-]?point|argc|argv|void\s+main|int\s+main|"
    r"command[\s\-]?line|boilerplate|hello\s+world|syntax\s+convention|api\s+endpoint)\b",
    re.IGNORECASE,
)
_NEWS_DIGEST_RE = re.compile(
    r"\b(news\s+digest|newsletter|press\s+release|weekly\s+roundup|daily\s+briefing|"
    r"magazine\s+issue|blog\s+post|editorial|podcast\s+transcript)\b",
    re.IGNORECASE,
)
_SUPPLEMENTARY_RE = re.compile(
    r"\b(supplementary\s+material|supporting\s+information|appendix\s+only|erratum|corrigendum|"
    r"slides|presentation|lecture\s+notes|4up|handout|syllabus)\b",
    re.IGNORECASE,
)
_PROOF_EVIDENCE_RE = re.compile(
    r"\b(proof[:.\s]|q\.e\.d\.|by\s+induction|by\s+contradiction|lemma\s+\d+|follows\s+directly\s+from|"
    r"we\s+prove\s+that|∎)\b",
    re.IGNORECASE,
)
_CONJECTURE_RE = re.compile(
    r"\b(conjecture|open\s+problem|hypothesize|hypothesized|we\s+conjecture|unproven)\b",
    re.IGNORECASE,
)
_ASSUMPTION_RE = re.compile(
    r"\b(assume\s+that|assumption\s+\d*|suppose\s+that|provided\s+that|under\s+the\s+assumption|"
    r"lipschitz|convexity\s+assumption|i\.i\.d\.|regularity\s+condition)\b",
    re.IGNORECASE,
)
_EMPIRICAL_RE = re.compile(
    r"\b(outperforms|achieves\s+\d|accuracy\s+of|f1\s+score|bleu|perplexity|benchmark|"
    r"ablation|empirically|experimentally|on\s+imagenet|on\s+cifar|p\s*<\s*0\.\d+)\b",
    re.IGNORECASE,
)
_SPECULATIVE_RE = re.compile(
    r"\b(speculative|metaphysical|panpsych|quantum\s+consciousness|universal\s+ontology|"
    r"could\s+eventually|might\s+one\s+day|philosophical\s+speculation)\b",
    re.IGNORECASE,
)
_NEGATIVE_RESULT_RE = re.compile(
    r"\b(fails\s+to|no\s+significant\s+improvement|does\s+not\s+converge|impossibility|"
    r"cannot\s+achieve|negative\s+result|degrades\s+performance|null\s+result)\b",
    re.IGNORECASE,
)


def classify_document_type(
    paper_name: str,
    title: str | None = None,
    summary_md: str = "",
    pdf_path: str = "",
) -> str:
    """Classify source document kind conservatively from metadata and text cues."""
    blob = " ".join(
        [paper_name or "", title or "", pdf_path or "", (summary_md or "")[:800]]
    )
    blob = blob.replace("_", " ").replace("-", " ")
    if _NEWS_DIGEST_RE.search(blob):
        return "news_or_digest"
    if _SUPPLEMENTARY_RE.search(blob):
        return "supplementary_or_slides"
    if re.search(
        r"\b(rfc\d+|ietf|draft-ietf|standard|specification)\b", blob, re.IGNORECASE
    ):
        return "technical_specification"
    if re.search(r"\b(thesis|dissertation|ph\.?d\.?)\b", blob, re.IGNORECASE):
        return "thesis"
    if re.search(
        r"\b(survey|review\s+of|a\s+comprehensive\s+review|systematic\s+review)\b",
        blob,
        re.IGNORECASE,
    ):
        return "survey_or_review"
    if re.search(
        r"\b(\d{4}\.\d{4,5}|arxiv|abstract|methodology|experiments|theorem)\b",
        blob,
        re.IGNORECASE,
    ):
        return "research_paper"
    return "unknown_document"


def classify_entity_epistemics(
    *,
    entity_type: str,
    name: str,
    text: str,
    document_type: str = "research_paper",
    has_retrieved_proof: bool = False,
) -> dict[str, Any]:
    """Classify an extracted entity's epistemic status honestly.

    Never promotes an extracted proposition to `proven_theorem` unless proof
    material was actually retrieved/checked. Flags software conventions,
    news digests, and speculative assertions explicitly.
    """
    combined = f"{name or ''} {text or ''}".strip()
    etype = (entity_type or "").lower()

    if _SOFTWARE_CONVENTION_RE.search(combined):
        return {
            "epistemic_class": "engineering_design",
            "proof_status": "not_applicable",
            "rationale": "Matches software/programming convention pattern rather than a mathematical theorem.",
            "warning": "software_convention_not_theorem",
        }

    if document_type == "news_or_digest":
        return {
            "epistemic_class": "literature_citation",
            "proof_status": "unverified",
            "rationale": "Originates from a news digest or secondary summary rather than primary research.",
            "warning": "secondary_news_source",
        }

    if _SPECULATIVE_RE.search(combined):
        return {
            "epistemic_class": "speculative_assertion",
            "proof_status": "unverified",
            "rationale": "Contains speculative/unverified ontological framing.",
            "warning": "speculative_claim",
        }

    if etype == "algorithm":
        return {
            "epistemic_class": "algorithm",
            "proof_status": "not_applicable",
            "rationale": "Procedural/computational specification extracted from paper.",
            "warning": None,
        }

    if etype == "codesnippet":
        return {
            "epistemic_class": "engineering_design",
            "proof_status": "unverified",
            "rationale": "LLM-generated or extracted code implementation; not executed or formally verified.",
            "warning": None,
        }

    if etype == "concept":
        if _ASSUMPTION_RE.search(combined):
            return {
                "epistemic_class": "mathematical_assumption",
                "proof_status": "not_applicable",
                "rationale": "States a regularity condition or modeling assumption.",
                "warning": None,
            }
        return {
            "epistemic_class": "scientific_definition",
            "proof_status": "not_applicable",
            "rationale": "Paper-local concept or notation definition.",
            "warning": None,
        }

    if etype == "theorem":
        if _CONJECTURE_RE.search(combined):
            return {
                "epistemic_class": "mathematical_conjecture",
                "proof_status": "unproven",
                "rationale": "Explicitly framed as a conjecture or open problem.",
                "warning": None,
            }
        if _ASSUMPTION_RE.search(combined) and "theorem" not in (name or "").lower():
            return {
                "epistemic_class": "mathematical_assumption",
                "proof_status": "not_applicable",
                "rationale": "States an assumption rather than a proven result.",
                "warning": None,
            }
        if _NEGATIVE_RESULT_RE.search(combined):
            return {
                "epistemic_class": "negative_result",
                "proof_status": "author_claimed_not_checked",
                "rationale": "Reports an impossibility, failure mode, or negative finding.",
                "warning": None,
            }
        if _EMPIRICAL_RE.search(combined) and not _PROOF_EVIDENCE_RE.search(combined):
            return {
                "epistemic_class": "experimental_result",
                "proof_status": "empirical_only",
                "rationale": "Empirical benchmark or experimental observation stored under :Theorem label.",
                "warning": "empirical_finding_labeled_as_theorem",
            }
        if has_retrieved_proof:
            return {
                "epistemic_class": "proven_theorem",
                "proof_status": "proof_passage_retrieved",
                "rationale": "Author-labeled theorem with supporting proof passage retrieved.",
                "warning": None,
            }
        # Default for :Theorem without checked proof: extracted_proposition (honest!)
        return {
            "epistemic_class": "extracted_proposition",
            "proof_status": "author_labeled_proof_not_checked",
            "rationale": "Extracted from paper under :Theorem label; proof material not independently verified.",
            "warning": None,
        }

    if _NEGATIVE_RESULT_RE.search(combined):
        return {
            "epistemic_class": "negative_result",
            "proof_status": "unverified",
            "rationale": "Documents a negative result or limitation.",
            "warning": None,
        }

    if _EMPIRICAL_RE.search(combined):
        return {
            "epistemic_class": "empirical_observation",
            "proof_status": "empirical_only",
            "rationale": "Empirical or experimental finding.",
            "warning": None,
        }

    return {
        "epistemic_class": "extracted_proposition",
        "proof_status": "unverified",
        "rationale": "General extracted scientific statement.",
        "warning": None,
    }


def evaluate_extraction_completeness(
    *,
    sections_completed: list[str],
    summary_md: str = "",
    logic_md: str = "",
    extras_md: str = "",
    has_title: bool = False,
    has_ids: bool = False,
    concepts_count: int = 0,
    theorems_count: int = 0,
    algorithms_count: int = 0,
) -> dict[str, str]:
    """Return explicit completeness status per target extraction category.

    Distinguishes 'present_and_extracted', 'extraction_incomplete',
    'not_present_in_source', and 'unable_to_determine'.
    """
    secs = set(sections_completed or [])
    has_summary = "summary" in secs and bool(summary_md.strip())
    has_logic = "logic" in secs and bool(logic_md.strip())
    has_extras = "extras" in secs and bool(extras_md.strip())

    def _check_kw(blob: str, *kws: str) -> bool:
        low = blob.lower()
        return any(k in low for k in kws)

    return {
        "bibliographic_identity": (
            "present_and_extracted"
            if (has_title and has_ids)
            else (
                "extraction_incomplete"
                if (has_title or has_ids)
                else "unable_to_determine"
            )
        ),
        "research_problem_and_motivation": (
            "present_and_extracted"
            if (has_summary and _check_kw(summary_md, "motivation", "problem"))
            else ("extraction_incomplete" if has_summary else "unable_to_determine")
        ),
        "definitions": (
            "present_and_extracted"
            if concepts_count > 0
            else ("extraction_incomplete" if has_logic else "unable_to_determine")
        ),
        "mathematical_formulations": (
            "present_and_extracted"
            if (
                has_logic
                and (
                    theorems_count > 0
                    or "$" in logic_md
                    or "\\frac" in logic_md
                    or "∀" in logic_md
                )
            )
            else ("unable_to_determine" if not has_logic else "not_present_in_source")
        ),
        "algorithms": (
            "present_and_extracted"
            if algorithms_count > 0
            else ("unable_to_determine" if not has_logic else "not_present_in_source")
        ),
        "experimental_results": (
            "present_and_extracted"
            if (
                has_summary
                and _check_kw(
                    summary_md, "experiment", "benchmark", "dataset", "result"
                )
            )
            else ("unable_to_determine" if not has_summary else "not_present_in_source")
        ),
        "assumptions_and_limitations": (
            "present_and_extracted"
            if (
                (has_summary and _check_kw(summary_md, "limitation", "failure"))
                or (
                    has_extras
                    and _check_kw(extras_md, "assumption", "critique", "limitation")
                )
            )
            else "extraction_incomplete"
        ),
        "open_questions": (
            "present_and_extracted"
            if (
                has_extras
                and _check_kw(extras_md, "open question", "unresolved", "follow-up")
            )
            else (
                "extraction_incomplete" if not has_extras else "not_present_in_source"
            )
        ),
    }
