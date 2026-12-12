"""Dynamic corpus-wide FormalMechanism miner (G_1/G_2 -> G_3).

Organically grows the formal mechanism layer beyond the curated seed mechanisms
by identifying recurring mathematical/computational structures across consolidated
papers, matching them to the 25 seed scientific primitives, attaching parsed SymPy
equations and inferred domain boundaries, and recording them strictly as
`candidate_available` (never claiming symbolic verification without proof).
"""

from __future__ import annotations

import logging
from typing import Any

from paper_consolidator.config import ConsolidatorConfig
from paper_consolidator.mechanisms import compute_fundamentality_with_breakdown
from paper_consolidator.normalization import (
    MATH_SYMBOL_NAMES,
    informative_tokens,
    is_lexical_noise,
)
from paper_consolidator.store import ConsolidationStore, stable_id

logger = logging.getLogger("paper_consolidator.mechanism_miner")

# Keyword-to-primitive signatures for automatically grounding mined mechanisms
_PRIMITIVE_CUES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "prim_exponential_family_norm",
        ("softmax", "boltzmann", "gibbs", "partition function", "log-sum-exp"),
    ),
    (
        "prim_linear_transformation",
        ("linear", "affine", "matrix", "projection", "convolution", "bilinear"),
    ),
    (
        "prim_weighted_aggregation",
        (
            "attention",
            "pooling",
            "weighted sum",
            "expectation",
            "aggregation",
            "mixture",
        ),
    ),
    (
        "prim_gradient_update",
        ("gradient", "sgd", "adam", "backprop", "momentum", "descent", "ascent"),
    ),
    (
        "prim_optimization",
        (
            "argmin",
            "argmax",
            "minimize",
            "maximize",
            "lagrangian",
            "convex",
            "objective",
        ),
    ),
    (
        "prim_fixed_point_iteration",
        ("fixed point", "contraction", "bellman", "iterative", "power iteration"),
    ),
    (
        "prim_stochastic_sampling",
        ("monte carlo", "mcmc", "sampling", "langevin", "gibbs sampling", "stochastic"),
    ),
    (
        "prim_bayesian_update",
        (
            "bayesian",
            "posterior",
            "prior",
            "variational",
            "elbo",
            "evidence lower bound",
        ),
    ),
    (
        "prim_message_passing",
        (
            "message passing",
            "belief propagation",
            "gnn",
            "graph neural",
            "neighbor aggregation",
        ),
    ),
    (
        "prim_information_transfer",
        (
            "kl divergence",
            "mutual information",
            "entropy",
            "cross-entropy",
            "bottleneck",
        ),
    ),
    (
        "prim_feedback_control",
        ("control", "feedback", "pid", "lqr", "mpc", "regulat", "policy"),
    ),
    (
        "prim_projection",
        ("quantiz", "binariz", "projection", "clip", "threshold", "proximal"),
    ),
    (
        "prim_decomposition",
        (
            "svd",
            "eigendecomposition",
            "factorization",
            "low-rank",
            "lora",
            "cholesky",
            "pca",
        ),
    ),
    (
        "prim_approximation",
        (
            "surrogate",
            "distillation",
            "taylor",
            "variational",
            "sketch",
            "approximation",
        ),
    ),
    (
        "prim_recurrence",
        ("recurrent", "lstm", "gru", "state space", "ssm", "mamba", "autoregressive"),
    ),
    (
        "prim_search",
        (
            "beam search",
            "mcts",
            "a*",
            "branch and bound",
            "heuristic search",
            "tree search",
        ),
    ),
    (
        "prim_verification",
        ("verify", "certificate", "formal proof", "soundness", "smt", "zero-knowledge"),
    ),
)

_MECHANISM_CUES: frozenset[str] = frozenset(
    {
        "algorithm",
        "mechanism",
        "normalization",
        "regularization",
        "attention",
        "diffusion",
        "quantization",
        "distillation",
        "optimization",
        "inference",
        "sampling",
        "factorization",
        "decomposition",
        "estimator",
        "accumulator",
        "propagation",
        "projection",
        "pooling",
        "embedding",
        "routing",
        "gating",
        "scheduling",
        "compaction",
        "compression",
        "coding",
        "transform",
        "filter",
        "kernel",
        "divergence",
        "loss",
        "update",
        "iteration",
        "control",
    }
)


def infer_primitives_for_text(text: str) -> list[str]:
    low = (text or "").lower()
    matched: list[str] = []
    for pid, cues in _PRIMITIVE_CUES:
        if any(c in low for c in cues):
            matched.append(pid)
    return matched[:5]


class MechanismMiner:
    """Discovers candidate FormalMechanism records from consolidated G_2 concepts & equations."""

    def __init__(
        self, store: ConsolidationStore, config: ConsolidatorConfig | None = None
    ) -> None:
        self.store = store
        self.config = config or ConsolidatorConfig()

    def mine_candidate_mechanisms(
        self,
        *,
        min_supporting_papers: int = 3,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Promote high-support, mechanism-typed canonical concepts into candidate FormalMechanisms."""
        conn = self.store._connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM canonical_concepts
                WHERE supporting_papers_count >= ?
                  AND length(definition) >= 35
                ORDER BY supporting_papers_count DESC, domain_diversity DESC
                LIMIT ?
                """,
                (min_supporting_papers, limit * 4),
            ).fetchall()
            candidates = [self.store._hydrate_canonical(r) for r in rows]
        finally:
            conn.close()

        mined = 0
        linked_prims = 0
        with self.store.transaction():
            for cc in candidates:
                if mined >= limit:
                    break
                name = cc["preferred_name"]
                noisy, _ = is_lexical_noise(name)
                if noisy:
                    continue
                # Never mine Greek math-symbol collision artifacts (e.g., '(beta)', '(alpha)')
                if any(f"({g})" in name.lower() for g in MATH_SYMBOL_NAMES):
                    continue
                toks = set(informative_tokens(name + " " + cc["definition"]))
                prims = infer_primitives_for_text(name + " " + cc["definition"])
                if not prims and not (toks & _MECHANISM_CUES):
                    continue

                existing = self.store.get_mechanism(name)
                if existing and existing["verification_status"] in (
                    "symbolically_verified",
                    "verified_conditional",
                ):
                    continue

                mid = stable_id("mech_mined", cc["normalized_key"])
                f_score, breakdown = compute_fundamentality_with_breakdown(
                    verified_domains=[],
                    candidate_domains=cc["disciplines"] or ["general"],
                    computational_operations=prims,
                    confirmed_supporting=0,
                    provisional_supporting=cc["supporting_papers_count"],
                    verification_status="candidate_available",
                    ambiguity_score=cc["ambiguity_score"],
                    config=self.config,
                )
                self.store.upsert_mechanism(
                    {
                        "mechanism_id": mid,
                        "name": name,
                        "aliases": cc["aliases"][:12],
                        "description": cc["definition"],
                        "canonical_concept_id": cc["canonical_id"],
                        "applicable_domains": cc["disciplines"] or ["general"],
                        "computational_operations": prims,
                        "source_entities": cc["source_entities"][:15],
                        "assumptions": [
                            (
                                "Automatically mined candidate mechanism from consolidated papers; "
                                "verify formal preconditions and domain boundaries against source passages."
                            )
                        ],
                        "known_limitations": [
                            "Mined from paper-local definitions without independent symbolic proof."
                        ],
                        "verification_status": "candidate_available",
                        "origin_type": "auto_mined_candidate",
                        "lifecycle_state": "provisional",
                        "fundamentality_score": f_score,
                        "fundamentality_breakdown": breakdown,
                    }
                )
                self.store.add_dependency(
                    "CanonicalConcept",
                    cc["canonical_id"],
                    "FormalMechanism",
                    mid,
                )
                for pid in prims:
                    self.store.upsert_relationship(
                        {
                            "rel_type": "INSTANTIATES_PRIMITIVE",
                            "source_type": "FormalMechanism",
                            "source_id": mid,
                            "target_type": "ScientificPrimitive",
                            "target_id": pid,
                            "supporting_papers": cc["supporting_papers"][:8],
                            "derivation": f"Mined mechanism '{name}' matches primitive '{pid}' cues across {cc['supporting_papers_count']} paper(s).",
                            "creation_method": "semantic_candidate",
                            "verification_status": "candidate_available",
                            "verification_method": "corpus_mechanism_miner",
                        }
                    )
                    linked_prims += 1
                mined += 1

        if mined > 0:
            self.store.log_activity(
                "mechanism_mining",
                f"Mined {mined} candidate FormalMechanism(s) with {linked_prims} primitive link(s).",
                {"mined": mined, "primitive_links": linked_prims},
            )
        return {"mined_mechanisms": mined, "primitive_links": linked_prims}
