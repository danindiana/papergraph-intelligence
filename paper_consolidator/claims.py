"""Structured scientific claim extraction (Section 10) and evidence-bearing G_4
conflict / tension / applicability-limit candidate generation (Section 11).

Design invariants:
- Never fabricate contradictions or missing quantitative values.
- Always preserve applicability conditions, environments/datasets, units,
  assumptions, methodology, and verbatim source passages.
- Explicitly compare scope (environment, assumptions, units, methodology)
  before classifying a pair of claims as `EMPIRICALLY_DISAGREES_WITH` vs
  `DIFFERENT_EXPERIMENTAL_REGIME` vs `INCOMPATIBLE_ASSUMPTIONS` vs
  `LIMITS_APPLICABILITY_OF`.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from typing import Any

from paper_consolidator.normalization import normalize_concept_key
from paper_consolidator.store import ConsolidationStore

logger = logging.getLogger("paper_consolidator.claims")

# Patterns for conservative deterministic extraction from paper summaries & symbolic logic
_QUANT_RE = re.compile(
    r"(?P<val>[+-]?\d+(?:\.\d+)?)\s*(?P<unit>%|percent|x|×|ms|s|sec|seconds|ghz|mhz|gb|mb|kb|bits?|flops?|params?|parameters|db|epochs?|steps?|layers?|fps|tokens?/s|tok/s)",
    re.IGNORECASE,
)
_BENCHMARK_RE = re.compile(
    r"\b(ImageNet|CIFAR-?100?|MNIST|Fashion-?MNIST|SVHN|COCO|GLUE|SuperGLUE|MMLU|GSM8K|MATH|"
    r"HumanEval|WMT\d*|Penn Treebank|WikiText-?\d*|SQuAD|MuJoCo|Atari|D4RL|OpenAI Gym|"
    r"LibriSpeech|Cora|CiteSeer|PubMed|OGB|QM9|MoleculeNet|CelebA|LSUN|FFHQ|"
    r"MS-?MARCO|BEIR|AlpacaEval|MT-?Bench|SWE-?bench|ARC|HellaSwag)\b",
    re.IGNORECASE,
)
_POSITIVE_MARKERS = (
    "outperforms",
    "improves",
    "achieves",
    "reduces error",
    "reduces latency",
    "reduces memory",
    "accelerates",
    "converges faster",
    "surpasses",
    "superior to",
    "beats",
    "higher accuracy",
    "lower perplexity",
    "more efficient",
    "enhances",
)
_NEGATIVE_MARKERS = (
    "fails to",
    "fails when",
    "degrades",
    "struggles with",
    "underperforms",
    "cannot handle",
    "breaks down",
    "does not converge",
    "diverges",
    "unstable",
    "suffers from",
    "limited to",
    "limitation",
    "bottleneck",
    "overhead",
    "overfits",
    "sensitive to",
    "fails to replicate",
    "no significant improvement",
    "worse than",
    "mode collapse",
    "catastrophic forgetting",
    "vanishing gradient",
    "exploding gradient",
    "hallucinat",
)
_COUNTEREXAMPLE_MARKERS = (
    "counterexample",
    "impossible",
    "impossibility",
    "no-go theorem",
    "refutes",
    "disproves",
    "contradicts",
    "violates",
)
_REPLICATION_FAILURE_MARKERS = (
    "fails to replicate",
    "failed to replicate",
    "could not reproduce",
    "unable to reproduce",
    "does not reproduce",
)
_ASSUMPTION_RE = re.compile(
    r"\b(assuming|under the assumption|provided that|requires? that|when|if and only if|"
    r"for convex|for smooth|for lipschitz|i\.i\.d\.|iid|gaussian|markov|stationary|"
    r"linear|bounded|finite|independent|differentiable)\b([^.;\n]{3,110})",
    re.IGNORECASE,
)
_COMPARATOR_RE = re.compile(
    r"\b(?:compared to|over|than|versus|vs\.?|against)\s+([A-Za-z0-9][A-Za-z0-9\-\s/+]{2,45})",
    re.IGNORECASE,
)
_QUANTIFIER_RE = re.compile(
    r"(\\forall|\\exists|∀|∃|for all|for every|there exists|for any)", re.IGNORECASE
)
_DOMAIN_MATH_RE = re.compile(
    r"(\\mathbb\{[RNCZQ]\}|ℝ|ℕ|ℤ|ℂ|\bin\s+\[[^\]]+\]|\b>\s*0\b|\b>=\s*0\b|\b≥\s*0\b)"
)

_SECTION_HEADING_RE = re.compile(r"^#+\s*(?P<sec>[^\n]+)$", re.MULTILINE)


def _split_sections(md: str) -> dict[str, str]:
    """Split a paper's summary_md into named lowercase sections."""
    if not md:
        return {}
    sections: dict[str, str] = {}
    matches = list(_SECTION_HEADING_RE.finditer(md))
    if not matches:
        return {"body": md}
    for idx, m in enumerate(matches):
        name = m.group("sec").strip().lower()
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(md)
        body = md[start:end].strip()
        if body:
            sections[name] = body
    return sections


def _split_sentences(text: str) -> list[str]:
    clean = re.sub(r"\s+", " ", (text or "").replace("\n", " ")).strip()
    if not clean:
        return []
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\\(])", clean)
    return [p.strip() for p in parts if len(p.strip()) >= 25]


def _extract_assumptions(text: str) -> list[str]:
    out: list[str] = []
    for m in _ASSUMPTION_RE.finditer(text or ""):
        frag = f"{m.group(1)}{m.group(2)}".strip(" ,;.")
        if frag and frag not in out:
            out.append(frag[:140])
        if len(out) >= 4:
            break
    return out


def _extract_benchmarks(text: str) -> list[str]:
    seen: list[str] = []
    for m in _BENCHMARK_RE.finditer(text or ""):
        tok = m.group(1)
        if tok.lower() not in {s.lower() for s in seen}:
            seen.append(tok)
    return seen[:4]


def _extract_subject_for_sentence(
    sentence: str,
    candidate_subjects: list[str],
    fallback_subject: str,
) -> str:
    sl = sentence.lower()
    # Prefer the longest matching concept/mechanism name present in the sentence
    matches = [
        subj
        for subj in candidate_subjects
        if len(subj) >= 3
        and re.search(rf"(?<![a-z0-9]){re.escape(subj.lower())}(?![a-z0-9])", sl)
    ]
    if matches:
        matches.sort(key=len, reverse=True)
        return matches[0]
    return fallback_subject


def extract_claims_from_paper(
    *,
    paper_hash: str,
    paper_name: str,
    summary_md: str = "",
    symbolic_logic_md: str = "",
    concept_names: list[str] | None = None,
    theorems: list[dict[str, Any]] | None = None,
    canonical_title: str = "",
    max_claims: int = 8,
) -> list[dict[str, Any]]:
    """Deterministically extract structured empirical, limitation, and mathematical claims."""
    claims: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    subjects = [c.strip() for c in (concept_names or []) if c and len(c.strip()) >= 3]
    fallback_subj = (
        subjects[0]
        if subjects
        else (canonical_title[:80].strip() if canonical_title else paper_name[:80])
    )
    sections = _split_sections(summary_md)
    global_benchmarks = _extract_benchmarks(summary_md)
    methodology_snip = ""
    for k, v in sections.items():
        if "method" in k or "approach" in k or "architecture" in k:
            methodology_snip = re.sub(r"\s+", " ", v)[:220]
            break

    def _add(claim: dict[str, Any]) -> None:
        if len(claims) >= max_claims:
            return
        dedup = f"{claim['subject'].lower()}::{claim['predicate']}::{claim['object_outcome'].lower()[:70]}"
        if dedup in seen_keys:
            return
        seen_keys.add(dedup)
        claims.append(claim)

    # 1. Limitations / Failure modes / Critiques section -> explicit negative / applicability claims
    for sec_name, body in sections.items():
        if any(
            kw in sec_name
            for kw in (
                "limit",
                "failure",
                "weakness",
                "critique",
                "assumption",
                "caveat",
                "drawback",
            )
        ):
            for sent in _split_sentences(body)[:4]:
                sl = sent.lower()
                subj = _extract_subject_for_sentence(sent, subjects, fallback_subj)
                assumptions = _extract_assumptions(sent)
                envs = _extract_benchmarks(sent) or global_benchmarks[:2]
                quant = _QUANT_RE.search(sent)
                pred = "limitation_or_failure_mode"
                if any(m in sl for m in _COUNTEREXAMPLE_MARKERS):
                    pred = "counterexample_or_impossibility"
                elif any(m in sl for m in _REPLICATION_FAILURE_MARKERS):
                    pred = "replication_failure"
                _add(
                    {
                        "paper_hash": paper_hash,
                        "paper_name": paper_name,
                        "subject": subj,
                        "predicate": pred,
                        "object_outcome": sent[:260],
                        "quantitative_value": quant.group("val") if quant else "",
                        "units": quant.group("unit") if quant else "",
                        "environment_or_population": ", ".join(envs),
                        "assumptions": assumptions,
                        "applicability_conditions": assumptions
                        or ([f"section:{sec_name}"]),
                        "comparator": (
                            _COMPARATOR_RE.search(sent).group(1).strip(" .,;")
                            if _COMPARATOR_RE.search(sent)
                            else ""
                        ),
                        "methodology": methodology_snip,
                        "math_spec": {},
                        "source_passage": sent[:420],
                        "epistemic_class": "empirical_limitation",
                        "verification_status": "candidate_available",
                        "lifecycle_state": "provisional",
                    }
                )

    # 2. Contributions / Results / Findings -> quantitative or directional empirical claims
    for sec_name, body in sections.items():
        if any(
            kw in sec_name
            for kw in (
                "contribut",
                "result",
                "experiment",
                "finding",
                "evaluat",
                "abstract",
                "body",
            )
        ):
            for sent in _split_sentences(body)[:8]:
                sl = sent.lower()
                has_pos = any(m in sl for m in _POSITIVE_MARKERS)
                has_neg = any(m in sl for m in _NEGATIVE_MARKERS)
                has_ce = any(m in sl for m in _COUNTEREXAMPLE_MARKERS)
                quant = _QUANT_RE.search(sent)
                if not (has_pos or has_neg or has_ce or quant):
                    continue
                subj = _extract_subject_for_sentence(sent, subjects, fallback_subj)
                if has_ce:
                    pred = "counterexample_or_impossibility"
                elif has_neg and not has_pos:
                    pred = "negative_empirical_finding"
                elif has_pos and not has_neg:
                    pred = "positive_empirical_finding"
                elif has_pos and has_neg:
                    pred = "conditional_tradeoff_finding"
                else:
                    pred = "quantitative_empirical_finding"
                envs = _extract_benchmarks(sent) or global_benchmarks[:2]
                assumptions = _extract_assumptions(sent)
                comp_m = _COMPARATOR_RE.search(sent)
                _add(
                    {
                        "paper_hash": paper_hash,
                        "paper_name": paper_name,
                        "subject": subj,
                        "predicate": pred,
                        "object_outcome": sent[:260],
                        "quantitative_value": quant.group("val") if quant else "",
                        "units": quant.group("unit") if quant else "",
                        "environment_or_population": ", ".join(envs),
                        "assumptions": assumptions,
                        "applicability_conditions": assumptions,
                        "comparator": comp_m.group(1).strip(" .,;") if comp_m else "",
                        "methodology": methodology_snip,
                        "math_spec": {},
                        "source_passage": sent[:420],
                        "epistemic_class": "empirical_finding",
                        "verification_status": "candidate_available",
                        "lifecycle_state": "provisional",
                    }
                )

    # 3. Mathematical claims from extracted theorems or symbolic_logic_md
    for thm in (theorems or [])[:3]:
        tname = (thm.get("name") or "").strip()
        stmt = (thm.get("statement") or "").strip()
        if not tname or len(stmt) < 20:
            continue
        assumptions = _extract_assumptions(stmt)
        quants = _QUANTIFIER_RE.findall(stmt)
        domains = _DOMAIN_MATH_RE.findall(stmt)
        pred = (
            "counterexample_or_impossibility"
            if any(m in (tname + " " + stmt).lower() for m in _COUNTEREXAMPLE_MARKERS)
            else "mathematical_theorem_claim"
        )
        subj = _extract_subject_for_sentence(f"{tname} {stmt}", subjects, tname)
        _add(
            {
                "paper_hash": paper_hash,
                "paper_name": paper_name,
                "subject": subj,
                "predicate": pred,
                "object_outcome": f"{tname}: {stmt[:220]}",
                "quantitative_value": "",
                "units": "",
                "environment_or_population": "formal_mathematical_domain",
                "assumptions": assumptions,
                "applicability_conditions": assumptions
                or list(dict.fromkeys(domains))[:3],
                "comparator": "",
                "methodology": "formal_derivation",
                "math_spec": {
                    "theorem_name": tname,
                    "quantifiers": list(dict.fromkeys(quants))[:4],
                    "domains": list(dict.fromkeys(domains))[:4],
                    "preconditions": assumptions,
                    "proof_status": thm.get(
                        "proof_status", "unverified_extracted_statement"
                    ),
                },
                "source_passage": stmt[:420],
                "epistemic_class": thm.get("epistemic_class", "mathematical_claim"),
                "verification_status": "candidate_available",
                "lifecycle_state": "provisional",
            }
        )

    if not theorems and symbolic_logic_md:
        for sent in _split_sentences(symbolic_logic_md)[:2]:
            if any(
                tok in sent.lower()
                for tok in (
                    "theorem",
                    "lemma",
                    "proposition",
                    "bound",
                    "iff",
                    "if and only if",
                )
            ):
                assumptions = _extract_assumptions(sent)
                subj = _extract_subject_for_sentence(sent, subjects, fallback_subj)
                _add(
                    {
                        "paper_hash": paper_hash,
                        "paper_name": paper_name,
                        "subject": subj,
                        "predicate": "mathematical_claim",
                        "object_outcome": sent[:260],
                        "quantitative_value": "",
                        "units": "",
                        "environment_or_population": "formal_mathematical_domain",
                        "assumptions": assumptions,
                        "applicability_conditions": assumptions,
                        "comparator": "",
                        "methodology": "symbolic_logic_extraction",
                        "math_spec": {
                            "quantifiers": _QUANTIFIER_RE.findall(sent)[:4],
                            "domains": _DOMAIN_MATH_RE.findall(sent)[:4],
                            "preconditions": assumptions,
                        },
                        "source_passage": sent[:420],
                        "epistemic_class": "mathematical_claim",
                        "verification_status": "candidate_available",
                        "lifecycle_state": "provisional",
                    }
                )

    return claims


def _polarity(predicate: str) -> str:
    p = (predicate or "").lower()
    if p in ("positive_empirical_finding",):
        return "positive"
    if p in (
        "negative_empirical_finding",
        "limitation_or_failure_mode",
        "counterexample_or_impossibility",
        "replication_failure",
    ):
        return "negative"
    if p == "conditional_tradeoff_finding":
        return "mixed"
    return "neutral"


def _regimes_compatible(
    claim_a: dict[str, Any], claim_b: dict[str, Any]
) -> tuple[bool, str]:
    """Compare experimental regimes, units, and assumptions before asserting disagreement."""
    env_a = {
        e.strip().lower()
        for e in (claim_a.get("environment_or_population") or "").split(",")
        if e.strip()
    }
    env_b = {
        e.strip().lower()
        for e in (claim_b.get("environment_or_population") or "").split(",")
        if e.strip()
    }
    if env_a and env_b and not (env_a & env_b):
        return (
            False,
            f"Different experimental environments/datasets: {sorted(env_a)} vs {sorted(env_b)}",
        )
    unit_a = (claim_a.get("units") or "").strip().lower()
    unit_b = (claim_b.get("units") or "").strip().lower()
    if unit_a and unit_b and unit_a != unit_b:
        return False, f"Different measurement units: '{unit_a}' vs '{unit_b}'"

    assump_a = " ".join(claim_a.get("assumptions") or []).lower()
    assump_b = " ".join(claim_b.get("assumptions") or []).lower()
    if assump_a and assump_b:
        # Check for explicit opposite assumptions (e.g. convex vs non-convex, iid vs non-iid)
        opposite_pairs = [
            ("non-convex", "convex"),
            ("nonconvex", "convex"),
            ("non-iid", "iid"),
            ("non-i.i.d", "i.i.d"),
            ("asynchronous", "synchronous"),
            ("stochastic", "deterministic"),
            ("discrete", "continuous"),
            ("offline", "online"),
            ("unbounded", "bounded"),
        ]
        for neg_tok, pos_tok in opposite_pairs:
            a_has_neg = neg_tok in assump_a
            b_has_neg = neg_tok in assump_b
            a_has_pos = pos_tok in assump_a and not a_has_neg
            b_has_pos = pos_tok in assump_b and not b_has_neg
            if (a_has_neg and b_has_pos) or (b_has_neg and a_has_pos):
                return (
                    False,
                    f"Incompatible assumptions: '{neg_tok}' vs '{pos_tok}'",
                )
    return True, "compatible_or_overlapping_scope"


class ConflictCandidateGenerator:
    """Builds evidence-bearing G_4 conflict, tension, and applicability-limit edges."""

    def __init__(self, store: ConsolidationStore) -> None:
        self.store = store

    def generate_candidates(self, *, max_edges: int = 120) -> dict[str, Any]:
        """Generate G_4 conflict/support/applicability-limit edges from unlinked and multi-paper claims."""
        if not self.store.available():
            return {"claims_scanned": 0, "edges_created": 0, "by_type": {}}

        import json

        def _hydrate(r: Any) -> dict[str, Any]:
            return {
                "claim_id": r["claim_id"],
                "paper_hash": r["paper_hash"],
                "paper_name": r["paper_name"],
                "subject": r["subject"],
                "predicate": r["predicate"],
                "object_outcome": r["object_outcome"],
                "quantitative_value": r["quantitative_value"],
                "units": r["units"],
                "environment_or_population": r["environment_or_population"],
                "assumptions": json.loads(r["assumptions_json"] or "[]"),
                "applicability_conditions": json.loads(
                    r["applicability_conditions"] or "[]"
                ),
                "comparator": r["comparator"],
                "methodology": r["methodology"],
                "source_passage": r["source_passage"],
                "epistemic_class": r["epistemic_class"],
            }

        pass1_cap = max(1, (max_edges * 2) // 3)
        conn = self.store._connect()
        try:
            # Pass 1 query: strictly fetch UNLINKED limitation/counterexample/replication-failure claims
            # so every cycle makes forward progress instead of re-upserting the same newest rows!
            p1_rows = conn.execute(
                """
                SELECT sc.* FROM scientific_claims sc
                WHERE sc.lifecycle_state NOT IN ('rejected', 'superseded')
                  AND sc.predicate IN (
                      'limitation_or_failure_mode',
                      'counterexample_or_impossibility',
                      'replication_failure'
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM scientific_relationships sr
                      WHERE sr.source_type = 'ScientificClaim' AND sr.source_id = sc.claim_id
                  )
                ORDER BY sc.updated_at DESC
                LIMIT ?
                """,
                (pass1_cap * 2,),
            ).fetchall()

            # Pass 2 query: find subjects with claims from >= 2 distinct papers across the FULL claim store!
            multi_subjs = [
                r[0]
                for r in conn.execute(
                    """
                    SELECT lower(subject) AS lsub
                    FROM scientific_claims
                    WHERE lifecycle_state NOT IN ('rejected', 'superseded')
                      AND length(subject) >= 4
                      AND predicate IN (
                          'positive_empirical_finding',
                          'negative_empirical_finding',
                          'limitation_or_failure_mode',
                          'counterexample_or_impossibility',
                          'replication_failure'
                      )
                    GROUP BY lsub
                    HAVING COUNT(DISTINCT paper_hash) >= 2
                    ORDER BY COUNT(DISTINCT paper_hash) DESC
                    LIMIT 120
                    """
                ).fetchall()
            ]
            p2_rows = []
            if multi_subjs:
                ph = ",".join("?" for _ in multi_subjs)
                p2_rows = conn.execute(
                    f"""
                    SELECT * FROM scientific_claims
                    WHERE lifecycle_state NOT IN ('rejected', 'superseded')
                      AND lower(subject) IN ({ph})
                    ORDER BY updated_at DESC
                    LIMIT 1500
                    """,
                    multi_subjs,
                ).fetchall()
        except Exception:
            return {"claims_scanned": 0, "edges_created": 0, "by_type": {}}
        finally:
            conn.close()

        p1_claims = [_hydrate(r) for r in p1_rows]
        p2_claims = [_hydrate(r) for r in p2_rows]

        mechs = self.store.search_mechanisms("", limit=200)
        mech_by_key: dict[str, dict[str, Any]] = {}
        for m in mechs:
            if m.get("lifecycle_state") in ("rejected", "superseded"):
                continue
            for nm in [m["name"]] + list(m.get("aliases") or []):
                k = normalize_concept_key(nm)
                if len(k) >= 3:
                    mech_by_key[k] = m

        by_type: dict[str, int] = defaultdict(int)
        edges_created = 0

        # Pass 1: Author-stated limitations, failure modes, counterexamples -> LIMITS_APPLICABILITY_OF / COUNTEREXAMPLE_TO / FAILS_TO_REPLICATE
        for c in p1_claims:
            if edges_created >= pass1_cap:
                break
            pred = c["predicate"]
            skey = normalize_concept_key(c["subject"])
            if len(skey) < 3:
                continue
            target_mech = mech_by_key.get(skey)
            if not target_mech:
                blob = f" {normalize_concept_key(c['subject'])} {normalize_concept_key(c['object_outcome'])} "
                for mk, m in mech_by_key.items():
                    if len(mk) >= 6 and f" {mk} " in blob:
                        target_mech = m
                        break
            target_type = "FormalMechanism" if target_mech else "CanonicalConcept"
            target_id = (
                target_mech["mechanism_id"] if target_mech else f"subj:{skey[:60]}"
            )
            if pred == "counterexample_or_impossibility":
                rel_type = "COUNTEREXAMPLE_TO"
            elif pred == "replication_failure":
                rel_type = "FAILS_TO_REPLICATE"
            else:
                rel_type = "LIMITS_APPLICABILITY_OF"

            self.store.upsert_relationship(
                {
                    "source_type": "ScientificClaim",
                    "source_id": c["claim_id"],
                    "rel_type": rel_type,
                    "target_type": target_type,
                    "target_id": target_id,
                    "creation_method": "author_stated",
                    "verification_status": "candidate_available",
                    "verification_method": "structured_claim_extraction",
                    "conditions": c["applicability_conditions"]
                    or (
                        [f"env:{c['environment_or_population']}"]
                        if c["environment_or_population"]
                        else []
                    ),
                    "failure_conditions": [c["object_outcome"][:220]],
                    "derivation": (
                        f"Author-stated {pred} for '{c['subject']}' in paper '{c['paper_name']}': "
                        f"{c['object_outcome'][:220]}"
                    ),
                    "supporting_papers": [c["paper_hash"]],
                }
            )
            by_type[rel_type] += 1
            edges_created += 1

        # Pass 2: Cross-paper pairwise comparison on shared normalized subject across full claim store
        by_subject: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for c in p2_claims:
            skey = normalize_concept_key(c["subject"])
            if len(skey) >= 4:
                by_subject[skey].append(c)

        for skey, group in by_subject.items():
            if edges_created >= max_edges or len(group) < 2:
                continue
            # Keep at most 1 claim per paper per polarity to avoid quadratic blowup
            by_paper_pol: dict[tuple[str, str], dict[str, Any]] = {}
            for c in group:
                pol = _polarity(c["predicate"])
                if pol in ("positive", "negative"):
                    by_paper_pol.setdefault((c["paper_hash"], pol), c)
            pos_claims = [
                c for (_, pol), c in by_paper_pol.items() if pol == "positive"
            ]
            neg_claims = [
                c for (_, pol), c in by_paper_pol.items() if pol == "negative"
            ]

            # Opposing claims across distinct papers
            for pc in pos_claims[:4]:
                for nc in neg_claims[:4]:
                    if edges_created >= max_edges:
                        break
                    if pc["paper_hash"] == nc["paper_hash"]:
                        continue
                    compatible, reason = _regimes_compatible(pc, nc)
                    if not compatible:
                        if "Incompatible assumptions" in reason:
                            rel_type = "INCOMPATIBLE_ASSUMPTIONS"
                        else:
                            rel_type = "DIFFERENT_EXPERIMENTAL_REGIME"
                    elif (
                        pc["environment_or_population"]
                        and nc["environment_or_population"]
                    ):
                        rel_type = "EMPIRICALLY_DISAGREES_WITH"
                    else:
                        rel_type = "UNRESOLVED_TENSION"

                    self.store.upsert_relationship(
                        {
                            "source_type": "ScientificClaim",
                            "source_id": nc["claim_id"],
                            "rel_type": rel_type,
                            "target_type": "ScientificClaim",
                            "target_id": pc["claim_id"],
                            "creation_method": "semantic_candidate",
                            "verification_status": "candidate_available",
                            "verification_method": "scope_aware_claim_comparison",
                            "conditions": [
                                f"subject:{skey}",
                                f"scope_check:{reason}",
                                f"env_a:{nc['environment_or_population'] or 'unspecified'}",
                                f"env_b:{pc['environment_or_population'] or 'unspecified'}",
                            ],
                            "failure_conditions": [nc["object_outcome"][:200]],
                            "derivation": (
                                f"Cross-paper {rel_type} on '{skey}' ({reason}). "
                                f"Claim A ({nc['paper_name']}): {nc['object_outcome'][:150]} | "
                                f"Claim B ({pc['paper_name']}): {pc['object_outcome'][:150]}"
                            ),
                            "supporting_papers": [nc["paper_hash"], pc["paper_hash"]],
                        }
                    )
                    by_type[rel_type] += 1
                    edges_created += 1

            # Corroborating positive claims across distinct papers under compatible scope
            if len(pos_claims) >= 2 and edges_created < max_edges:
                c1, c2 = pos_claims[0], pos_claims[1]
                if c1["paper_hash"] != c2["paper_hash"]:
                    compatible, reason = _regimes_compatible(c1, c2)
                    if compatible:
                        self.store.upsert_relationship(
                            {
                                "source_type": "ScientificClaim",
                                "source_id": c1["claim_id"],
                                "rel_type": "SUPPORTS",
                                "target_type": "ScientificClaim",
                                "target_id": c2["claim_id"],
                                "creation_method": "semantic_candidate",
                                "verification_status": "candidate_available",
                                "verification_method": "scope_aware_claim_comparison",
                                "conditions": [
                                    f"subject:{skey}",
                                    f"scope_check:{reason}",
                                ],
                                "derivation": (
                                    f"Corroborating positive findings on '{skey}' across "
                                    f"'{c1['paper_name']}' and '{c2['paper_name']}'."
                                ),
                                "supporting_papers": [
                                    c1["paper_hash"],
                                    c2["paper_hash"],
                                ],
                            }
                        )
                        by_type["SUPPORTS"] += 1
                        edges_created += 1

        return {
            "claims_scanned": len(p1_claims) + len(p2_claims),
            "edges_created": edges_created,
            "by_type": dict(by_type),
        }
