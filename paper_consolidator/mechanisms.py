"""Formal scientific mechanism layer, 25-primitive seed library, and composition discovery.

Implements Sections 10, 11, 13, and 17:
- 25 extensible seed scientific primitives (Section 11).
- Structured `FormalMechanism` records with explicit inputs, outputs, parameters,
  equations, assumptions, constraints, invariants, computational operations,
  directed composition graphs, and applicability boundaries.
- Deterministic SymPy-verified mappings (e.g., Softmax <-> Boltzmann under explicit
  energy/temperature parameter mapping and assumptions) clearly separated from
  structural analogies and LLM-proposed candidates.
- Configurable fundamentality heuristic F(m) = w1*D + w2*C + w3*R + w4*V - w5*A.
- Formal vs heuristic mechanism composition finder (`find_compositions`).
"""

from __future__ import annotations

import math
import re
from typing import Any

from paper_consolidator import FUNDAMENTALITY_RANKING_VERSION
from paper_consolidator.config import ConsolidatorConfig
from paper_consolidator.math_norm import (
    normalize_math_expression,
    verify_binary_softmax_ddm_choice_correspondence,
    verify_iia_softmax_vs_context_divisive,
    verify_noisy_logistic_normal_boundaries,
    verify_symbolic_mapping,
    verify_translation_invariance_softmax_vs_divisive,
)
from paper_consolidator.ontology_loader import load_yaml_list
from paper_consolidator.store import ConsolidationStore, stable_id

# Section 11: Extensible seed library of 25 mathematical & computational primitives
SEED_SCIENTIFIC_PRIMITIVES: list[dict[str, Any]] = [
    {
        "primitive_id": "prim_arithmetic_algebraic",
        "name": "Arithmetic and Algebraic Transformation",
        "category": "algebra",
        "description": "Pointwise or symbolic arithmetic, polynomial, or rational algebraic manipulation.",
        "input_signature": "numeric_or_symbolic_expression",
        "output_signature": "transformed_expression",
        "invariants": ["field_axioms_on_domain"],
        "formal_template": "y = f_alg(x; theta)",
    },
    {
        "primitive_id": "prim_function_composition",
        "name": "Function Composition",
        "category": "composition",
        "description": "Sequential chaining of operators g o f where codomain(f) is compatible with domain(g).",
        "input_signature": "f: A -> B, g: B -> C",
        "output_signature": "(g o f): A -> C",
        "invariants": ["associativity", "type_domain_compatibility"],
        "formal_template": "(g o f)(x) = g(f(x))",
    },
    {
        "primitive_id": "prim_exponential_family_norm",
        "name": "Exponential-Family Normalization",
        "category": "probability_and_physics",
        "description": "Exponentiate scaled scores/energies and normalize by the partition function onto the probability simplex.",
        "input_signature": "real_vector_scores_or_energies, positive_scale_or_temperature",
        "output_signature": "probability_distribution_on_simplex",
        "invariants": [
            "nonnegative_probabilities",
            "sum_equals_one",
            "shift_invariance",
        ],
        "formal_template": "p_i = exp(s_i / tau) / sum_j exp(s_j / tau)",
    },
    {
        "primitive_id": "prim_linear_transformation",
        "name": "Linear Transformation",
        "category": "linear_algebra",
        "description": "Affine or linear map y = W x (+ b) preserving superposition over vector spaces.",
        "input_signature": "vector_x_in_R^d, operator_W_in_R^(m x d)",
        "output_signature": "vector_y_in_R^m",
        "invariants": [
            "linearity_superposition",
            "non_commutativity_of_matrix_products",
        ],
        "formal_template": "y = W * x + b",
    },
    {
        "primitive_id": "prim_weighted_aggregation",
        "name": "Weighted Aggregation",
        "category": "aggregation",
        "description": "Combine multiple values via normalized or unnormalized weights (expectations, attention pooling, convex combinations).",
        "input_signature": "values_v_i, weights_w_i",
        "output_signature": "aggregated_value",
        "invariants": ["convex_hull_preservation_when_weights_on_simplex"],
        "formal_template": "y = sum_i w_i * v_i",
    },
    {
        "primitive_id": "prim_optimization",
        "name": "Optimization",
        "category": "optimization",
        "description": "Select parameters minimizing or maximizing an objective subject to feasible constraints.",
        "input_signature": "objective_L(theta), feasible_set_Omega",
        "output_signature": "optimal_or_stationary_theta*",
        "invariants": ["feasibility_membership"],
        "formal_template": "theta* = argmin_{theta in Omega} L(theta)",
    },
    {
        "primitive_id": "prim_gradient_update",
        "name": "Gradient-Based Update",
        "category": "optimization",
        "description": "Iterative parameter update following (preconditioned/stochastic) first-order derivatives.",
        "input_signature": "params_theta_t, gradient_g_t, step_size_eta",
        "output_signature": "params_theta_{t+1}",
        "invariants": ["local_descent_under_smoothness_and_small_eta"],
        "formal_template": "theta_{t+1} = theta_t - eta * g_t",
    },
    {
        "primitive_id": "prim_fixed_point_iteration",
        "name": "Fixed-Point Iteration",
        "category": "dynamical_systems",
        "description": "Repeated application x_{t+1} = T(x_t) converging to x* = T(x*) under contraction conditions.",
        "input_signature": "initial_state_x0, operator_T",
        "output_signature": "fixed_point_x*",
        "invariants": ["banach_uniqueness_under_contraction"],
        "formal_template": "x_{t+1} = T(x_t)",
    },
    {
        "primitive_id": "prim_state_transition",
        "name": "State Transition",
        "category": "dynamical_systems",
        "description": "Deterministic or stochastic evolution s_{t+1} ~ P(. | s_t, a_t) of system state.",
        "input_signature": "state_s_t, optional_action_or_input_a_t",
        "output_signature": "next_state_s_{t+1}",
        "invariants": ["markov_property_when_memoryless"],
        "formal_template": "s_{t+1} = F(s_t, u_t, eps_t)",
    },
    {
        "primitive_id": "prim_stochastic_sampling",
        "name": "Stochastic Sampling",
        "category": "probability_and_physics",
        "description": "Draw realizations from a probability distribution or stochastic differential process.",
        "input_signature": "probability_distribution_or_kernel",
        "output_signature": "random_sample_x",
        "invariants": ["distribution_fidelity_or_asymptotic_stationarity"],
        "formal_template": "x ~ p(x | theta)",
    },
    {
        "primitive_id": "prim_conditional_probability",
        "name": "Conditional Probability",
        "category": "probability_and_physics",
        "description": "Conditioning a joint measure on observed events or covariates p(Y | X = x).",
        "input_signature": "joint_distribution_p(X,Y), observation_x",
        "output_signature": "conditional_distribution_p(Y|X=x)",
        "invariants": ["kolmogorov_probability_axioms"],
        "formal_template": "p(y | x) = p(x, y) / p(x)",
    },
    {
        "primitive_id": "prim_bayesian_update",
        "name": "Bayesian Update",
        "category": "probability_and_physics",
        "description": "Update prior belief p(theta) using likelihood p(D|theta) into posterior p(theta|D).",
        "input_signature": "prior_p(theta), likelihood_p(D|theta)",
        "output_signature": "posterior_p(theta|D)",
        "invariants": ["posterior_normalization", "coherence_under_sequential_updates"],
        "formal_template": "p(theta | D) = p(D | theta) * p(theta) / Z(D)",
    },
    {
        "primitive_id": "prim_graph_traversal",
        "name": "Graph Traversal",
        "category": "graphs_and_search",
        "description": "Structured exploration of vertices and edges (BFS, DFS, shortest paths, bounded neighborhoods).",
        "input_signature": "graph_G=(V,E), start_nodes",
        "output_signature": "visited_subgraph_or_paths",
        "invariants": ["reachability_soundness"],
        "formal_template": "traverse(G, s, depth_bound)",
    },
    {
        "primitive_id": "prim_message_passing",
        "name": "Message Passing",
        "category": "graphs_and_search",
        "description": "Iterative local exchange and aggregation of messages across neighbors in a graph or factor graph.",
        "input_signature": "graph_G, node_states_h_v, edge_features",
        "output_signature": "updated_node_states_h'_v",
        "invariants": ["permutation_equivariance"],
        "formal_template": "h_v^{(t+1)} = U(h_v^{(t)}, AGG_{u in N(v)} M(h_v, h_u, e_{uv}))",
    },
    {
        "primitive_id": "prim_information_transfer",
        "name": "Information Transfer",
        "category": "information_theory",
        "description": "Transmission, compression, or divergence minimization of information across channels or representations.",
        "input_signature": "source_distribution_or_signal, channel_or_encoder",
        "output_signature": "encoded_or_transferred_signal",
        "invariants": [
            "data_processing_inequality",
            "nonnegative_kl_and_mutual_information",
        ],
        "formal_template": "I(X; Y) = D_KL(p(X,Y) || p(X)p(Y))",
    },
    {
        "primitive_id": "prim_feedback_control",
        "name": "Feedback and Control",
        "category": "control",
        "description": "Closed-loop regulation computing control inputs from observed state error relative to a setpoint.",
        "input_signature": "state_estimate_x_t, reference_r_t",
        "output_signature": "control_signal_u_t",
        "invariants": ["lyapunov_stability_under_gain_bounds"],
        "formal_template": "u_t = K(r_t - y_t)",
    },
    {
        "primitive_id": "prim_constraint_satisfaction",
        "name": "Constraint Satisfaction",
        "category": "logic_and_constraints",
        "description": "Assign variables satisfying a set of hard logical, algebraic, or resource constraints.",
        "input_signature": "variables_V, domains_D, constraints_C",
        "output_signature": "feasible_assignment_or_unsat",
        "invariants": ["all_constraints_satisfied"],
        "formal_template": "forall c in C: c(assignment) = True",
    },
    {
        "primitive_id": "prim_conservation",
        "name": "Conservation",
        "category": "physics_and_invariants",
        "description": "Preservation of a conserved scalar or tensor quantity (mass, energy, probability mass, flux) across transitions.",
        "input_signature": "state_trajectory_x(t), conserved_functional_Q",
        "output_signature": "invariant_quantity_Q(x(t))=const",
        "invariants": ["dQ_dt_equals_zero"],
        "formal_template": "dQ/dt = 0",
    },
    {
        "primitive_id": "prim_symmetry_invariance",
        "name": "Symmetry and Invariance",
        "category": "physics_and_invariants",
        "description": "Equivariance or invariance of an operator under a transformation group G.",
        "input_signature": "group_action_g_in_G, operator_f",
        "output_signature": "invariant_or_equivariant_output",
        "invariants": ["f(g.x) = f(x) or g'.f(x)"],
        "formal_template": "f(T_g(x)) = T'_g(f(x))",
    },
    {
        "primitive_id": "prim_recurrence",
        "name": "Recurrence",
        "category": "dynamical_systems",
        "description": "Inductive or temporal recurrence defining step t in terms of prior states h_{t-1}, ..., h_{t-k}.",
        "input_signature": "sequence_x_t, hidden_state_h_{t-1}",
        "output_signature": "updated_state_h_t",
        "invariants": ["causal_temporal_ordering"],
        "formal_template": "h_t = R(h_{t-1}, x_t)",
    },
    {
        "primitive_id": "prim_search",
        "name": "Search",
        "category": "graphs_and_search",
        "description": "Systematic or heuristic exploration of a hypothesis, state, or solution space.",
        "input_signature": "search_space_S, goal_or_heuristic_h",
        "output_signature": "solution_or_best_candidate",
        "invariants": ["admissibility_optimality_when_applicable"],
        "formal_template": "search(S, transition, heuristic)",
    },
    {
        "primitive_id": "prim_projection",
        "name": "Projection",
        "category": "linear_algebra",
        "description": "Idempotent mapping of an object onto a subspace, manifold, or quantized/feasible set.",
        "input_signature": "point_x, target_set_or_subspace_C",
        "output_signature": "projected_point_Pi_C(x)",
        "invariants": ["idempotence_Pi(Pi(x))=Pi(x)", "target_membership"],
        "formal_template": "Pi_C(x) = argmin_{y in C} ||x - y||",
    },
    {
        "primitive_id": "prim_decomposition",
        "name": "Decomposition",
        "category": "linear_algebra",
        "description": "Factorization of a complex operator, matrix, tensor, or distribution into simpler structured components.",
        "input_signature": "composite_object_M",
        "output_signature": "factor_tuple_(F_1, ..., F_k)",
        "invariants": ["reconstruction_fidelity"],
        "formal_template": "M = F_1 * F_2 * ... * F_k",
    },
    {
        "primitive_id": "prim_approximation",
        "name": "Approximation",
        "category": "numerical_analysis",
        "description": "Controlled surrogate replacing an intractable operator or distribution within bounded error.",
        "input_signature": "exact_target_f, approximation_family_F",
        "output_signature": "surrogate_f_hat_with_error_bound",
        "invariants": ["error_bound_valid_on_domain"],
        "formal_template": "||f - f_hat|| <= epsilon",
    },
    {
        "primitive_id": "prim_verification",
        "name": "Verification",
        "category": "logic_and_constraints",
        "description": "Formal, symbolic, cryptographic, or empirical check validating whether a claim or invariant holds.",
        "input_signature": "candidate_claim_or_artifact, specification_or_evidence",
        "output_signature": "verification_verdict_and_certificate",
        "invariants": ["soundness_of_certificate"],
        "formal_template": "verify(claim, spec) -> {verified, refuted, inconclusive}",
    },
]


def compute_fundamentality_with_breakdown(
    *,
    verified_domains: list[str],
    candidate_domains: list[str] | None = None,
    computational_operations: list[str],
    confirmed_supporting: int,
    provisional_supporting: int = 0,
    verification_status: str,
    ambiguity_score: float = 0.0,
    config: ConsolidatorConfig | None = None,
) -> tuple[float, dict[str, Any]]:
    """Configurable retrieval heuristic F(m) = w1*D + w2*C + w3*R + w4*V - w5*A (Section 8 & 17).

    Protects fundamentality scores from unverified contamination:
    - Confirmed supporting sources and verified domains carry full weight.
    - Provisional supporting sources and candidate domains are discounted (0.25x)
      and reported separately in the exposed breakdown.
    - Treated strictly as an experimental retrieval heuristic, NOT scientific truth.
    """
    cfg = config or ConsolidatorConfig()
    v_doms = sorted({d for d in verified_domains if d})
    c_doms = sorted({d for d in (candidate_domains or []) if d and d not in v_doms})
    effective_domains = len(v_doms) + 0.25 * len(c_doms)
    d = min(1.0, effective_domains / 4.0)

    c = min(1.0, len(computational_operations) / 4.0)
    effective_support = max(0, int(confirmed_supporting)) + 0.25 * max(
        0, int(provisional_supporting)
    )
    # Continuous log-scaled reusability reduces artificial integer ties while remaining bounded in [0, 1]
    r = min(1.0, math.log1p(effective_support) / math.log1p(25.0))
    v_map = {
        "symbolically_verified": 1.0,
        "verified_conditional": 0.85,
        "computationally_tested": 0.75,
        "candidate_available": 0.35,
        "processed_unresolved": 0.15,
        "rejected": 0.0,
    }
    v = v_map.get(verification_status, 0.25)
    a = max(0.0, min(1.0, ambiguity_score))
    score = (
        cfg.w_domain_diversity * d
        + cfg.w_compositional * c
        + cfg.w_reusability * r
        + cfg.w_verification * v
        - cfg.w_ambiguity_penalty * a
    )
    final_score = round(max(0.0, min(1.0, score)), 4)
    breakdown = {
        "ranking_version": FUNDAMENTALITY_RANKING_VERSION,
        "comparable_only_within_version": True,
        "score": final_score,
        "components": {
            "domain_diversity_D": round(d, 4),
            "compositional_C": round(c, 4),
            "reusability_R": round(r, 4),
            "verification_V": round(v, 4),
            "ambiguity_penalty_A": round(a, 4),
        },
        "weighted_contributions": {
            "domain_diversity": round(cfg.w_domain_diversity * d, 4),
            "compositional": round(cfg.w_compositional * c, 4),
            "reusability": round(cfg.w_reusability * r, 4),
            "verification": round(cfg.w_verification * v, 4),
            "ambiguity_penalty": round(-cfg.w_ambiguity_penalty * a, 4),
        },
        "weights": {
            "w_domain_diversity": cfg.w_domain_diversity,
            "w_compositional": cfg.w_compositional,
            "w_reusability": cfg.w_reusability,
            "w_verification": cfg.w_verification,
            "w_ambiguity_penalty": cfg.w_ambiguity_penalty,
        },
        "support_accounting": {
            "confirmed_supporting_sources": max(0, int(confirmed_supporting)),
            "provisional_supporting_sources": max(0, int(provisional_supporting)),
            "effective_support": round(effective_support, 3),
            "provisional_discount_multiplier": 0.25,
            "verified_domains": v_doms,
            "candidate_domains": c_doms,
            "operations_count": len(computational_operations),
        },
        "notice": (
            f"Experimental retrieval ranking heuristic ({FUNDAMENTALITY_RANKING_VERSION}); "
            "NOT an objective measure of scientific truth. Do NOT compare scores across "
            "different ranking_version releases as though on an invariant scale."
        ),
    }
    return final_score, breakdown


def compute_fundamentality_score(
    *,
    applicable_domains: list[str],
    computational_operations: list[str],
    supporting_count: int,
    verification_status: str,
    ambiguity_score: float = 0.0,
    config: ConsolidatorConfig | None = None,
) -> float:
    """Backward-compatible wrapper returning the scalar heuristic score F(m)."""
    is_verified = verification_status in (
        "symbolically_verified",
        "verified_conditional",
        "computationally_tested",
    )
    score, _ = compute_fundamentality_with_breakdown(
        verified_domains=applicable_domains if is_verified else [],
        candidate_domains=[] if is_verified else applicable_domains,
        computational_operations=computational_operations,
        confirmed_supporting=supporting_count if is_verified else 0,
        provisional_supporting=0 if is_verified else supporting_count,
        verification_status=verification_status,
        ambiguity_score=ambiguity_score,
        config=config,
    )
    return score


class MechanismEngine:
    """Manages formal scientific mechanisms, primitives, symbolic mappings, and compositions."""

    def __init__(
        self, store: ConsolidationStore, config: ConsolidatorConfig | None = None
    ) -> None:
        self.store = store
        self.config = config or ConsolidatorConfig()

    def seed_primitives(self) -> int:
        primitives_data = load_yaml_list(
            "primitives.yaml", "primitives", SEED_SCIENTIFIC_PRIMITIVES
        )
        for p in primitives_data:
            self.store.upsert_primitive(p)
        return len(primitives_data)

    def seed_representative_mechanisms(self) -> dict[str, Any]:
        """Seed representative formal mechanisms covering Section 21 vertical slice cases,
        including deterministic SymPy verification of Softmax <-> Boltzmann mapping."""
        self.seed_primitives()

        mechanisms: list[dict[str, Any]] = [
            {
                "mechanism_id": "mech_exp_family_softmax",
                "name": "Softmax Exponential-Family Normalization",
                "aliases": [
                    "Softmax",
                    "Softmax Distribution",
                    "Temperature-Scaled Softmax",
                    "Gibbs Softmax",
                    "Normalized Exponential",
                ],
                "description": (
                    "Maps a real-valued score/logit vector z and positive temperature T onto the "
                    "probability simplex via exponentiation and partition-sum normalization."
                ),
                "canonical_concept_id": stable_id("cc", "softmax distribution"),
                "input_types": ["real_vector z in R^n", "positive_scalar T > 0"],
                "output_types": ["probability_distribution p in Delta^(n-1)"],
                "parameters": [
                    {
                        "name": "T",
                        "domain": "R_>0",
                        "role": "temperature / inverse sharpness",
                    }
                ],
                "equations": [
                    r"p_i = \frac{\exp(z_i / T)}{\sum_j \exp(z_j / T)}",
                ],
                "assumptions": [
                    "Fixed finite set of alternatives with real-valued utilities/logits z_i",
                    "Positive finite temperature T > 0",
                    "Finite non-zero partition sum Z = sum_j exp(z_j / T)",
                    "Independence of irrelevant alternatives (IIA) holds under standard softmax",
                ],
                "constraints": ["T > 0", "sum_i p_i = 1", "p_i >= 0"],
                "invariants": [
                    "Nonnegative probabilities (p_i > 0 for finite z_i)",
                    "Unit sum conservation (sum_i p_i = 1)",
                    "Translation / shift invariance of scores: softmax(z + c*1) = softmax(z)",
                    "Pairwise odds ratio invariance: p_i / p_k = exp((z_i - z_k)/T)",
                ],
                "computational_operations": [
                    "shift_by_max_for_numerical_stability",
                    "scale_by_inverse_temperature",
                    "exponentiate",
                    "sum_partition_constant",
                    "divide_by_normalization_constant",
                ],
                "composition_graph": {
                    "kind": "sequential_dag",
                    "nodes": [
                        {
                            "id": "n1",
                            "primitive": "prim_arithmetic_algebraic",
                            "op": "z_scaled = (z - max(z)) / T",
                        },
                        {
                            "id": "n2",
                            "primitive": "prim_exponential_family_norm",
                            "op": "p = exp(z_scaled) / sum(exp(z_scaled))",
                        },
                    ],
                    "edges": [{"from": "n1", "to": "n2", "data": "scaled_logits"}],
                },
                "complexity": "O(n) time, O(n) space",
                "applicable_domains": [
                    "machine_learning",
                    "information_theory",
                    "statistical_physics",
                    "decision_theory",
                ],
                "known_limitations": [
                    "Cannot produce exact zero probabilities without sparsemax/entmax modifications",
                    "Sensitive to temperature scaling and logit saturation (vanishing gradients when T -> 0)",
                    "Quadratic O(N^2) attention cost when applied across sequence-length pairwise scores",
                ],
                "verification_status": "symbolically_verified",
                "primitives": [
                    "prim_exponential_family_norm",
                    "prim_arithmetic_algebraic",
                    "prim_symmetry_invariance",
                ],
            },
            {
                "mechanism_id": "mech_boltzmann_distribution",
                "name": "Boltzmann (Gibbs) Equilibrium Normalization",
                "aliases": [
                    "Boltzmann Distribution",
                    "Gibbs Distribution",
                    "Canonical Ensemble Distribution",
                    "Boltzmann Weighting",
                ],
                "description": (
                    "Canonical statistical-mechanics probability distribution weighting microstates by "
                    "negative energy divided by thermal energy k_B * T_phys, normalized by partition function Z."
                ),
                "canonical_concept_id": stable_id("cc", "boltzmann distribution"),
                "input_types": [
                    "energy_spectrum E in R^n",
                    "positive_temperature T_phys > 0",
                    "boltzmann_constant k_B > 0",
                ],
                "output_types": [
                    "equilibrium_probability_distribution P in Delta^(n-1)"
                ],
                "parameters": [
                    {
                        "name": "T_phys",
                        "domain": "R_>0",
                        "role": "absolute thermodynamic temperature",
                    },
                    {"name": "k_B", "domain": "R_>0", "role": "Boltzmann constant"},
                ],
                "equations": [
                    r"P_i = \frac{\exp(-E_i / (k_B T_{phys}))}{\sum_j \exp(-E_j / (k_B T_{phys}))}",
                ],
                "assumptions": [
                    "System is in thermal equilibrium with a heat reservoir at temperature T_phys > 0",
                    "Microstate energies E_i are well-defined and bounded below",
                    "Canonical partition function Z = sum_j exp(-E_j / (k_B T_phys)) is finite",
                    "Maximum-entropy distribution subject to fixed expected energy <E>",
                ],
                "constraints": ["T_phys > 0", "k_B > 0", "sum_i P_i = 1", "P_i >= 0"],
                "invariants": [
                    "Nonnegative probabilities",
                    "Probability mass conservation (sum_i P_i = 1)",
                    "Energy zero-point shift invariance: E_i -> E_i + E_0 leaves P_i unchanged",
                    "Maximizes Gibbs-Shannon entropy for fixed mean energy",
                ],
                "computational_operations": [
                    "negate_energy",
                    "scale_by_inverse_thermal_energy",
                    "exponentiate",
                    "sum_partition_function",
                    "normalize_by_Z",
                ],
                "composition_graph": {
                    "kind": "sequential_dag",
                    "nodes": [
                        {
                            "id": "n1",
                            "primitive": "prim_arithmetic_algebraic",
                            "op": "beta_E = -E / (k_B * T_phys)",
                        },
                        {
                            "id": "n2",
                            "primitive": "prim_exponential_family_norm",
                            "op": "P = exp(beta_E) / sum(exp(beta_E))",
                        },
                    ],
                    "edges": [
                        {
                            "from": "n1",
                            "to": "n2",
                            "data": "dimensionless_negative_energies",
                        }
                    ],
                },
                "complexity": "O(|S|) exact; intractable for exponential state spaces (requires MCMC/VI approximation)",
                "applicable_domains": [
                    "statistical_physics",
                    "energy_based_models",
                    "machine_learning",
                    "optimization",
                ],
                "known_limitations": [
                    "Exact partition function Z is #P-hard / intractable for large coupled spin or neural energy systems",
                    "Requires thermal equilibrium; invalid for non-equilibrium driven dynamics without modification",
                ],
                "verification_status": "symbolically_verified",
                "primitives": [
                    "prim_exponential_family_norm",
                    "prim_conservation",
                    "prim_symmetry_invariance",
                ],
            },
            {
                "mechanism_id": "mech_drift_diffusion_decision",
                "name": "Drift-Diffusion Evidence Accumulation (DDM)",
                "aliases": ["Drift-Diffusion Model", "DDM", "Ratcliff Diffusion Model"],
                "description": (
                    "Sequential-sampling stochastic evidence-accumulation mechanism modeling two-choice "
                    "perceptual/cognitive decisions and reaction time distributions via bounded Brownian motion with drift."
                ),
                "canonical_concept_id": stable_id(
                    "cc", "drift diffusion decision model"
                ),
                "input_types": [
                    "drift_rate v in R",
                    "diffusion_noise s > 0",
                    "boundary_separation a > 0",
                    "starting_point z in (0,a)",
                ],
                "output_types": [
                    "choice_outcome in {upper, lower}",
                    "first_passage_reaction_time t_RT > 0",
                ],
                "parameters": [
                    {
                        "name": "v",
                        "domain": "R",
                        "role": "mean evidence accumulation rate",
                    },
                    {
                        "name": "a",
                        "domain": "R_>0",
                        "role": "decision threshold separation",
                    },
                    {
                        "name": "s",
                        "domain": "R_>0",
                        "role": "within-trial Gaussian noise std",
                    },
                ],
                "equations": [
                    r"dx = v \, dt + s \, dW_t",
                ],
                "assumptions": [
                    "Two-alternative forced-choice task with absorbing decision boundaries at 0 and a",
                    "Continuous Markovian evidence accumulation with Gaussian white noise dW_t",
                    "Additive non-decision motor/encoding latency t_0",
                ],
                "constraints": ["0 < z < a", "s > 0"],
                "invariants": [
                    "Speed-accuracy trade-off controlled monotonically by boundary separation a",
                    "Scale invariance of (v, a, z, s) up to common positive multiplier",
                ],
                "computational_operations": [
                    "state_transition_sde_step",
                    "stochastic_gaussian_increment",
                    "absorbing_boundary_stopping_check",
                ],
                "composition_graph": {
                    "kind": "recurrent_stopping_loop",
                    "nodes": [
                        {
                            "id": "n1",
                            "primitive": "prim_stochastic_sampling",
                            "op": "dW ~ N(0, dt)",
                        },
                        {
                            "id": "n2",
                            "primitive": "prim_state_transition",
                            "op": "x_{t+dt} = x_t + v*dt + s*dW",
                        },
                        {
                            "id": "n3",
                            "primitive": "prim_constraint_satisfaction",
                            "op": "stop if x <= 0 or x >= a",
                        },
                    ],
                    "edges": [
                        {"from": "n1", "to": "n2", "data": "noise_increment"},
                        {"from": "n2", "to": "n3", "data": "evidence_state"},
                        {"from": "n3", "to": "n1", "data": "continue_loop_if_interior"},
                    ],
                },
                "complexity": "O(T / dt) simulation or truncated infinite-series first-passage density",
                "applicable_domains": [
                    "cognitive_neuroscience",
                    "decision_theory",
                    "mathematics_and_probability",
                ],
                "known_limitations": [
                    "Not a generative data-synthesis model (distinct from score-based generative diffusion models!)",
                    "Standard form assumes constant drift within a trial and only two decision bounds",
                ],
                "verification_status": "verified_conditional",
                "primitives": [
                    "prim_state_transition",
                    "prim_stochastic_sampling",
                    "prim_recurrence",
                ],
            },
            {
                "mechanism_id": "mech_generative_score_diffusion",
                "name": "Score-Based Generative Reverse Diffusion (DDPM / Reverse SDE)",
                "aliases": [
                    "Generative Diffusion Model",
                    "DDPM",
                    "Denoising Diffusion",
                    "Score-Based Generative Model",
                ],
                "description": (
                    "Deep generative mechanism pairing a fixed forward Gaussian noising process with a "
                    "learned neural score/denoising reverse Markov chain or reverse-time SDE."
                ),
                "canonical_concept_id": stable_id("cc", "generative diffusion model"),
                "input_types": [
                    "isotropic_gaussian_noise x_T in R^d",
                    "noise_schedule beta_1..T",
                    "optional_conditioning c",
                ],
                "output_types": ["generated_data_sample x_0 in R^d"],
                "parameters": [
                    {
                        "name": "beta_t",
                        "domain": "(0, 1)",
                        "role": "forward variance schedule",
                    },
                    {
                        "name": "eps_theta",
                        "domain": "neural_network",
                        "role": "learned noise/score predictor",
                    },
                ],
                "equations": [
                    r"q(x_t | x_{t-1}) = N(x_t; \sqrt{1-\beta_t} x_{t-1}, \beta_t I)",
                ],
                "assumptions": [
                    "Forward marginal converges to tractable isotropic Gaussian prior N(0, I)",
                    "Neural score estimator accurately approximates grad_x log p_t(x) along trajectory",
                    "Small discretization step sizes or valid ODE/SDE solver for reverse sampling",
                ],
                "constraints": ["0 < beta_t < 1", "T >= 1"],
                "invariants": [
                    "Variational ELBO / weighted denoising score-matching training bound",
                ],
                "computational_operations": [
                    "sample_prior_noise",
                    "iterative_score_network_evaluation",
                    "reverse_denoising_transition",
                ],
                "composition_graph": {
                    "kind": "recurrent_reverse_chain",
                    "nodes": [
                        {
                            "id": "n1",
                            "primitive": "prim_stochastic_sampling",
                            "op": "x_T ~ N(0, I)",
                        },
                        {
                            "id": "n2",
                            "primitive": "prim_approximation",
                            "op": "eps_hat = eps_theta(x_t, t, c)",
                        },
                        {
                            "id": "n3",
                            "primitive": "prim_state_transition",
                            "op": "x_{t-1} = reverse_step(x_t, eps_hat, beta_t)",
                        },
                    ],
                    "edges": [
                        {"from": "n1", "to": "n2", "data": "noisy_latent"},
                        {"from": "n2", "to": "n3", "data": "predicted_noise_or_score"},
                        {"from": "n3", "to": "n2", "data": "t <- t - 1"},
                    ],
                },
                "complexity": "O(T * C_net) inference steps; accelerated via DDIM/DPM-Solver",
                "applicable_domains": [
                    "machine_learning",
                    "computer_vision",
                    "generative_modeling",
                ],
                "known_limitations": [
                    "Slow iterative sampling without distillation or high-order ODE solvers",
                    "Distinct from cognitive Drift-Diffusion decision models despite sharing SDE ancestry",
                ],
                "verification_status": "verified_conditional",
                "primitives": [
                    "prim_stochastic_sampling",
                    "prim_state_transition",
                    "prim_approximation",
                    "prim_recurrence",
                ],
            },
            {
                "mechanism_id": "mech_bnn_quantization_ste",
                "name": "Binarized Neural Network Quantization & Straight-Through Estimator",
                "aliases": [
                    "Binarized Neural Network",
                    "BNN",
                    "Binary Weight Quantization",
                    "XNOR-Net",
                ],
                "description": (
                    "Projects real-valued weights/activations to {-1, +1} via sign() for bitwise XNOR-popcount "
                    "inference while backpropagating gradients through a clipped Straight-Through Estimator (STE)."
                ),
                "canonical_concept_id": stable_id("cc", "binarized neural network"),
                "input_types": ["input_activations x", "latent_real_weights w_r"],
                "output_types": ["binarized_layer_output y"],
                "parameters": [
                    {
                        "name": "w_r",
                        "domain": "[-1, 1]^d",
                        "role": "clipped latent real-valued weights",
                    }
                ],
                "equations": [
                    r"w_b = \operatorname{sign}(w_r)",
                ],
                "assumptions": [
                    "Full-precision latent accumulator weights maintained during training",
                    "Straight-Through Estimator surrogate gradient approximates zero a.e. derivative of sign()",
                ],
                "constraints": ["w_b in {-1, +1}"],
                "invariants": [
                    "Idempotent binary projection sign(sign(w)) = sign(w)",
                    "32x theoretical weight memory compression vs FP32",
                ],
                "computational_operations": [
                    "sign_projection_to_binary",
                    "xnor_popcount_linear_dot_product",
                    "ste_surrogate_gradient_update",
                ],
                "composition_graph": {
                    "kind": "forward_backward_graph",
                    "nodes": [
                        {
                            "id": "n1",
                            "primitive": "prim_projection",
                            "op": "w_b = sign(w_r), a_b = sign(a)",
                        },
                        {
                            "id": "n2",
                            "primitive": "prim_linear_transformation",
                            "op": "y = XNOR_POPCOUNT(w_b, a_b)",
                        },
                        {
                            "id": "n3",
                            "primitive": "prim_gradient_update",
                            "op": "w_r <- clip(w_r - eta * g_STE, -1, 1)",
                        },
                    ],
                    "edges": [
                        {"from": "n1", "to": "n2", "data": "binary_tensors"},
                        {"from": "n2", "to": "n3", "data": "loss_gradient"},
                    ],
                },
                "complexity": "O(n * d / 64) bitwise operations per matrix multiply on 64-bit hardware",
                "applicable_domains": [
                    "machine_learning",
                    "edge_computing",
                    "hardware_acceleration",
                ],
                "known_limitations": [
                    "Information bottleneck and accuracy degradation on complex tasks without scaling factors or batch norm",
                    "STE introduces gradient mismatch bias relative to discrete objective",
                ],
                "verification_status": "verified_conditional",
                "primitives": [
                    "prim_projection",
                    "prim_linear_transformation",
                    "prim_gradient_update",
                    "prim_approximation",
                ],
            },
            {
                "mechanism_id": "mech_scaled_dot_product_attention",
                "name": "Scaled Dot-Product Attention",
                "aliases": ["Attention", "Self-Attention", "Transformer Attention"],
                "description": (
                    "Computes pairwise compatibility scores Q K^T / sqrt(d_k), applies softmax exponential-family "
                    "normalization, and aggregates value vectors V."
                ),
                "canonical_concept_id": stable_id("cc", "scaled dot product attention"),
                "input_types": [
                    "queries Q in R^(n x d_k)",
                    "keys K in R^(m x d_k)",
                    "values V in R^(m x d_v)",
                ],
                "output_types": ["context_vectors O in R^(n x d_v)"],
                "parameters": [
                    {
                        "name": "d_k",
                        "domain": "Z_>0",
                        "role": "key dimension scaling factor",
                    }
                ],
                "equations": [
                    r"\operatorname{Attn}(Q, K, V) = \operatorname{softmax}(Q K^T / \sqrt{d_k}) V",
                ],
                "assumptions": [
                    "d_k > 0",
                    "Well-scaled query/key variance so dot products do not saturate softmax",
                ],
                "constraints": ["attention_weights_row_stochastic"],
                "invariants": [
                    "Output rows lie in convex hull of value vectors V",
                    "Permutation equivariance without positional encoding",
                ],
                "computational_operations": [
                    "bilinear_score_projection",
                    "softmax_exponential_normalization",
                    "weighted_value_aggregation",
                ],
                "composition_graph": {
                    "kind": "sequential_dag",
                    "nodes": [
                        {
                            "id": "n1",
                            "primitive": "prim_linear_transformation",
                            "op": "S = (Q K^T) / sqrt(d_k)",
                        },
                        {
                            "id": "n2",
                            "primitive": "prim_exponential_family_norm",
                            "op": "A = softmax(S, axis=-1)",
                        },
                        {
                            "id": "n3",
                            "primitive": "prim_weighted_aggregation",
                            "op": "O = A * V",
                        },
                    ],
                    "edges": [
                        {"from": "n1", "to": "n2", "data": "compatibility_scores"},
                        {"from": "n2", "to": "n3", "data": "probability_distribution"},
                    ],
                },
                "complexity": "O(n * m * d_k + n * m * d_v)",
                "applicable_domains": [
                    "machine_learning",
                    "natural_language_processing",
                    "computer_vision",
                ],
                "known_limitations": [
                    "Quadratic memory/time in sequence length without FlashAttention or sparse/linear approximations"
                ],
                "verification_status": "verified_conditional",
                "primitives": [
                    "prim_linear_transformation",
                    "prim_exponential_family_norm",
                    "prim_weighted_aggregation",
                    "prim_function_composition",
                ],
            },
            {
                "mechanism_id": "mech_divisive_normalization",
                "name": "Context-Dependent Divisive Normalization",
                "aliases": [
                    "Divisive Normalization",
                    "Canonical Divisive Normalization",
                    "Uncentered L1 Divisive Normalization",
                ],
                "description": (
                    "Canonical neural and choice-theoretic normalization scaling each nonnegative drive x_i "
                    "by a context-dependent pool sum plus semi-saturation constant sigma: r_i = x_i / (sigma + sum_j w_j x_j)."
                ),
                "canonical_concept_id": stable_id("cc", "divisive normalization"),
                "input_types": [
                    "nonnegative_drive_vector x in R_>=0^n",
                    "semi_saturation sigma >= 0",
                    "pool_weights w in R_>0^n",
                ],
                "output_types": ["normalized_response r in [0, 1]^n"],
                "parameters": [
                    {
                        "name": "sigma",
                        "domain": "R_>=0",
                        "role": "semi-saturation constant",
                    },
                    {"name": "w_j", "domain": "R_>0", "role": "context pool weights"},
                ],
                "equations": [r"r_i = \frac{x_i}{\sigma + \sum_j w_j x_j}"],
                "assumptions": [
                    "Nonnegative driving inputs x_i >= 0 and positive denominator sigma + sum_j w_j x_j > 0",
                    "NOT translation-invariant under uniform additive shifts x_i -> x_i + c (for c != 0, heterogeneous x)",
                    "Breaks scale invariance whenever semi-saturation sigma > 0",
                ],
                "constraints": ["x_i >= 0", "sigma >= 0", "sigma + sum_j w_j x_j > 0"],
                "invariants": [
                    "Bounded output 0 <= r_i <= 1 when w_i >= 1",
                    "Sublinear saturation as driving pool grows",
                ],
                "computational_operations": [
                    "weighted_context_pool_summation",
                    "semi_saturation_addition",
                    "elementwise_division",
                ],
                "composition_graph": {
                    "kind": "sequential_dag",
                    "nodes": [
                        {
                            "id": "n1",
                            "primitive": "prim_weighted_aggregation",
                            "op": "D = sigma + sum_j w_j x_j",
                        },
                        {
                            "id": "n2",
                            "primitive": "prim_normalization",
                            "op": "r_i = x_i / D",
                        },
                    ],
                    "edges": [
                        {"from": "n1", "to": "n2", "data": "context_denominator"}
                    ],
                },
                "complexity": "O(n) per normalization pool",
                "applicable_domains": [
                    "computational_neuroscience",
                    "decision_theory",
                    "machine_learning",
                ],
                "known_limitations": [
                    "Not invariant to additive shifts of inputs (unlike ordinary softmax)",
                    "Channel-specific semi-saturation breaks Independence of Irrelevant Alternatives (IIA)",
                ],
                "verification_status": "verified_conditional",
                "primitives": [
                    "prim_weighted_aggregation",
                    "prim_normalization",
                ],
            },
            {
                "mechanism_id": "mech_logistic_normal",
                "name": "Noisy Logistic-Normal Simplex Mechanism",
                "aliases": [
                    "Logistic-Normal Distribution",
                    "Noisy Logit Softmax",
                    "Gaussian Logit Softmax",
                ],
                "description": (
                    "Stochastic simplex mechanism mapping Gaussian-perturbed logits z ~ N(mu, Sigma) "
                    "through softmax y = softmax(z); captures correlated option noise and variance-induced "
                    "probability attenuation relative to deterministic softmax(mu)."
                ),
                "canonical_concept_id": stable_id("cc", "logistic normal distribution"),
                "input_types": [
                    "mean_logit_vector mu in R^n",
                    "covariance Sigma in S_+^n",
                ],
                "output_types": ["random_probability_vector y in Delta^(n-1)"],
                "parameters": [
                    {"name": "mu", "domain": "R^n", "role": "mean logit vector"},
                    {
                        "name": "Sigma",
                        "domain": "S_+^n",
                        "role": "logit noise covariance",
                    },
                ],
                "equations": [
                    r"z \sim \mathcal{N}(\mu, \Sigma), \quad y_i = \frac{\exp(z_i)}{\sum_j \exp(z_j)}"
                ],
                "assumptions": [
                    "Latent logits follow multivariate Gaussian distribution z ~ N(mu, Sigma)",
                    "Expectation E[softmax(z)] != softmax(mu) in general due to nonlinear Jensen curvature",
                    "Temperature-rescaled probit/MacKay approximation applies only to restricted isotropic/scalar variance families",
                ],
                "constraints": ["Sigma positive semidefinite"],
                "invariants": [
                    "Samplewise simplex membership y_i > 0, sum_i y_i = 1",
                    "Recovers deterministic softmax(mu) in the zero-variance limit Sigma -> 0",
                ],
                "computational_operations": [
                    "gaussian_logit_sampling",
                    "softmax_exponential_normalization",
                    "monte_carlo_or_quadrature_expectation",
                ],
                "composition_graph": {
                    "kind": "sequential_dag",
                    "nodes": [
                        {
                            "id": "n1",
                            "primitive": "prim_sampling",
                            "op": "z ~ N(mu, Sigma)",
                        },
                        {
                            "id": "n2",
                            "primitive": "prim_exponential_family_norm",
                            "op": "y = softmax(z)",
                        },
                    ],
                    "edges": [{"from": "n1", "to": "n2", "data": "noisy_logits"}],
                },
                "complexity": "O(n) per sample; expectation analytically intractable in closed form",
                "applicable_domains": [
                    "statistics",
                    "machine_learning",
                    "decision_theory",
                ],
                "known_limitations": [
                    "No closed-form analytic expectation E[softmax(z)] for general Sigma",
                    "Unrescaled softmax(mu) diverges substantially from E[softmax(z)] at moderate/high logit variance",
                ],
                "verification_status": "computationally_tested",
                "primitives": [
                    "prim_sampling",
                    "prim_exponential_family_norm",
                    "prim_approximation",
                ],
            },
        ]

        # Persist mechanisms, normalized math expressions, dependencies, and INSTANTIATES_PRIMITIVE links
        for m in mechanisms:
            score, breakdown = compute_fundamentality_with_breakdown(
                verified_domains=m["applicable_domains"],
                candidate_domains=[],
                computational_operations=m["computational_operations"],
                confirmed_supporting=len(m.get("source_entities", [])) + 2,
                provisional_supporting=0,
                verification_status=m["verification_status"],
                ambiguity_score=0.05,
                config=self.config,
            )
            m["fundamentality_score"] = score
            m["fundamentality_breakdown"] = breakdown
            m["ranking_version"] = FUNDAMENTALITY_RANKING_VERSION
            m["origin_type"] = (
                "symbolically_verified"
                if m["verification_status"] == "symbolically_verified"
                else (
                    "computationally_tested"
                    if m["verification_status"] == "computationally_tested"
                    else "manually_seeded"
                )
            )
            mid = self.store.upsert_mechanism(m)
            if m.get("canonical_concept_id"):
                self.store.add_dependency(
                    "CanonicalConcept",
                    m["canonical_concept_id"],
                    "FormalMechanism",
                    mid,
                )
            for eq in m.get("equations", []):
                norm = normalize_math_expression(
                    eq, domain_assumptions=m.get("assumptions", [])
                )
                norm["mechanism_id"] = mid
                self.store.upsert_math_expression(norm)
            for pid in m.get("primitives", []):
                self.store.upsert_relationship(
                    {
                        "rel_type": "INSTANTIATES_PRIMITIVE",
                        "source_type": "FormalMechanism",
                        "source_id": mid,
                        "target_type": "ScientificPrimitive",
                        "target_id": pid,
                        "conditions": m.get("assumptions", [])[:3],
                        "derivation": f"{m['name']} instantiates primitive {pid}.",
                        "creation_method": "human_reviewed",
                        "verification_status": "verified_conditional",
                        "verification_method": "structural_specification",
                    }
                )

        # Deterministic SymPy symbolic verification: Softmax <-> Boltzmann mapping!
        sym_check = verify_symbolic_mapping(
            source_expr_str="exp(z_i / T) / Z",
            target_expr_str="exp(-E_i / (k_B * T_phys)) / Z_B",
            substitution_map={
                "z_i": "-E_i",
                "T": "k_B * T_phys",
                "Z": "Z_B",
            },
            positive_symbols=["T", "k_B", "T_phys", "Z", "Z_B"],
        )
        sym_verified = bool(sym_check.get("verified"))

        self.store.upsert_relationship(
            {
                "rel_type": "MATHEMATICALLY_EQUIVALENT_TO",
                "source_type": "FormalMechanism",
                "source_id": "mech_exp_family_softmax",
                "target_type": "FormalMechanism",
                "target_id": "mech_boltzmann_distribution",
                "conditions": [
                    "Finite discrete state/alternative set i in {1..n}",
                    "Positive temperature T > 0 and T_phys > 0 with Boltzmann constant k_B > 0",
                    "Finite non-zero partition constant Z = sum_j exp(z_j / T) = sum_j exp(-E_j / (k_B T_phys))",
                    "Thermal equilibrium interpretation applies to physical Boltzmann sense; Softmax does not require physical equilibrium",
                ],
                "variable_mapping": {
                    "z_i (logit/score)": "-E_i (negative microstate energy)",
                    "p_i (softmax probability)": "P_i (equilibrium state probability)",
                    "Z (softmax denominator)": "Z_B (canonical partition function)",
                },
                "parameter_mapping": {
                    "T (softmax temperature)": "k_B * T_phys (thermal energy scale)",
                    "1 / T": "beta = 1 / (k_B * T_phys) (inverse temperature)",
                },
                "preserved_invariants": [
                    "Nonnegative probabilities on simplex Delta^(n-1)",
                    "Probability conservation (sum_i p_i = sum_i P_i = 1)",
                    "Additive shift invariance (z_i + c <-> E_i - c)",
                    "Pairwise probability ratio depends only on score/energy differences",
                ],
                "failure_conditions": [
                    "Divergent partition function on infinite state spaces",
                    "Non-positive temperature T <= 0 (limiting argmax / ground-state degeneracy)",
                    "Non-equilibrium physical systems where Boltzmann equilibrium fails despite formal softmax use",
                ],
                "derivation": (
                    "Substituting z_i = -E_i and T = k_B * T_phys into p_i = exp(z_i/T) / sum_j exp(z_j/T) "
                    "algebraically yields P_i = exp(-E_i/(k_B*T_phys)) / sum_j exp(-E_j/(k_B*T_phys)) "
                    f"(SymPy residual: {sym_check.get('residual', 'n/a')})."
                ),
                "creation_method": "symbolically_verified"
                if sym_verified
                else "semantic_candidate",
                "verification_status": "symbolically_verified"
                if sym_verified
                else "candidate_available",
                "verification_method": sym_check.get(
                    "verification_method", "sympy_symbolic_substitution"
                ),
            }
        )

        # Explicitly distinguish Drift-Diffusion (cognitive) from Generative Diffusion (ML):
        # They share SDE ancestry (STRUCTURALLY_ANALOGOUS_TO / NOT equivalent!)
        self.store.upsert_relationship(
            {
                "rel_type": "STRUCTURALLY_ANALOGOUS_TO",
                "source_type": "FormalMechanism",
                "source_id": "mech_drift_diffusion_decision",
                "target_type": "FormalMechanism",
                "target_id": "mech_generative_score_diffusion",
                "conditions": [
                    "Both employ stochastic differential equations with drift + Gaussian diffusion terms",
                    "NOT mathematically or functionally equivalent: DDM solves a first-passage decision problem; generative diffusion learns a reverse-time score flow for sampling",
                ],
                "preserved_invariants": [
                    "Continuous stochastic diffusion trajectory (Ito SDE family)"
                ],
                "failure_conditions": [
                    "Conflating perceptual decision boundaries with generative denoising score estimation",
                    "Assuming identical training objectives or inference semantics",
                ],
                "derivation": (
                    "Shared mathematical parent (Ito stochastic diffusion SDE), but distinct boundary "
                    "conditions, objectives, inputs, outputs, and scientific domains."
                ),
                "creation_method": "human_reviewed",
                "verification_status": "verified_conditional",
                "verification_method": "structural_disambiguation",
            }
        )

        # Composition relationship: Scaled Dot-Product Attention COMPOSES_WITH Softmax
        self.store.upsert_relationship(
            {
                "rel_type": "COMPOSES_WITH",
                "source_type": "FormalMechanism",
                "source_id": "mech_exp_family_softmax",
                "target_type": "FormalMechanism",
                "target_id": "mech_scaled_dot_product_attention",
                "conditions": [
                    "Input score matrix rows S_i in R^m match Softmax real-vector input type",
                    "Softmax simplex output A_i in Delta^(m-1) feeds convex Weighted Aggregation with V",
                ],
                "preserved_invariants": [
                    "Row-stochastic weights preserve convex hull of value vectors V"
                ],
                "derivation": "Attention composes Linear Bilinear Projection -> Softmax Normalization -> Weighted Aggregation.",
                "creation_method": "human_reviewed",
                "verification_status": "verified_conditional",
                "verification_method": "type_signature_composition",
            }
        )

        # Deterministic Section-4 Narrowly Scoped Mathematical Property Verifications
        math_verifications = self.verify_and_record_narrow_math_properties()

        return {
            "primitives_seeded": len(SEED_SCIENTIFIC_PRIMITIVES),
            "mechanisms_seeded": len(mechanisms),
            "softmax_boltzmann_sympy_verified": sym_verified,
            "sympy_check": sym_check,
            "narrow_math_verifications": math_verifications,
        }

    def verify_and_record_narrow_math_properties(
        self,
        *,
        corpus_papers: dict[str, list[str]] | None = None,
    ) -> dict[str, Any]:
        """Run deterministic symbolic/computational verifications for narrowly scoped
        mathematical relationships (Section 4) and persist them with explicit scope boundaries.

        Distinguishes symbolically/computationally verified mathematical properties from
        empirical contradictions — never manufactures direct empirical conflicts.
        """
        cp = corpus_papers or {}
        ti = verify_translation_invariance_softmax_vs_divisive()
        iia = verify_iia_softmax_vs_context_divisive()
        ddm = verify_binary_softmax_ddm_choice_correspondence()
        ln = verify_noisy_logistic_normal_boundaries()

        recorded = 0
        # 1. Translation invariance: Softmax vs Uncentered L1 Divisive Normalization
        if ti["verified"]:
            self.store.upsert_relationship(
                {
                    "rel_type": "COUNTEREXAMPLE_TO",
                    "source_type": "FormalMechanism",
                    "source_id": "mech_divisive_normalization",
                    "target_type": "FormalMechanism",
                    "target_id": "mech_exp_family_softmax",
                    "conditions": ti["assumptions"]
                    + ["epistemic_category:symbolically_verified_property"],
                    "preserved_invariants": [
                        "Ordinary softmax satisfies exact additive shift invariance (residual=0)"
                    ],
                    "failure_conditions": [
                        ti["scope_boundary"],
                        f"Deterministic counterexample at x=(1,3), c=1: unshifted={ti['counterexample']['unshifted_value']} vs shifted={ti['counterexample']['shifted_value']} (delta={ti['counterexample']['difference']})",
                    ],
                    "derivation": (
                        "[symbolically_verified_property — mathematical invariance contrast, NOT an empirical contradiction] "
                        f"SymPy proves softmax(z+c)-softmax(z) == {ti['softmax_shift_residual']}, whereas "
                        f"uncentered L1 divisive normalization shift residual == {ti['divisive_shift_residual']} != 0."
                    ),
                    "supporting_papers": cp.get("divisive_normalization", []),
                    "creation_method": "symbolically_verified",
                    "verification_status": "symbolically_verified",
                    "verification_method": ti["verification_method"],
                }
            )
            recorded += 1

        # 2. Context-dependent divisive normalization vs ordinary softmax (IIA / scale sensitivity)
        if iia["verified"]:
            self.store.upsert_relationship(
                {
                    "rel_type": "INCOMPATIBLE_ASSUMPTIONS",
                    "source_type": "FormalMechanism",
                    "source_id": "mech_divisive_normalization",
                    "target_type": "FormalMechanism",
                    "target_id": "mech_exp_family_softmax",
                    "conditions": iia["assumptions"]
                    + ["epistemic_category:symbolically_verified_property"],
                    "preserved_invariants": [
                        f"Softmax ratio p1/p2 = {iia['softmax_ratio']} has d/dz3 = {iia['d_softmax_ratio_dz3']} (IIA)"
                    ],
                    "failure_conditions": [
                        iia["scope_boundary"],
                        f"Heterogeneous semi-saturation d(r1/r2)/dx3 = {iia['d_heterogeneous_divisive_ratio_dx3']}",
                    ],
                    "derivation": (
                        "[symbolically_verified_property — mathematical assumption contrast, NOT an empirical contradiction] "
                        "Ordinary softmax enforces strict Independence of Irrelevant Alternatives (IIA), whereas "
                        "context-dependent divisive normalization introduces semi-saturation scale dependence and "
                        "context-pool coupling (breaking IIA under channel-specific semi-saturation)."
                    ),
                    "supporting_papers": cp.get("divisive_normalization", []),
                    "creation_method": "symbolically_verified",
                    "verification_status": "symbolically_verified",
                    "verification_method": iia["verification_method"],
                }
            )
            recorded += 1

        # 3. Exact binary Softmax <-> unbiased symmetric DDM eventual-choice correspondence + strict boundary
        if ddm["verified"]:
            self.store.upsert_relationship(
                {
                    "rel_type": "MATHEMATICALLY_EQUIVALENT_TO",
                    "source_type": "FormalMechanism",
                    "source_id": "mech_exp_family_softmax",
                    "target_type": "FormalMechanism",
                    "target_id": "mech_drift_diffusion_decision",
                    "conditions": ddm["assumptions"]
                    + ["epistemic_category:symbolically_verified_property"],
                    "parameter_mapping": {
                        "(z1 - z2) / T": "2 * v * a / s^2",
                    },
                    "preserved_invariants": [
                        "Exact marginal eventual-choice probability P(upper) = 1 / (1 + exp(-2va/s^2))"
                    ],
                    "failure_conditions": [
                        ddm["scope_boundary"],
                        f"Biased start point z0=3a/4 produces nonzero gap: {ddm['biased_start_point_gap_example']}",
                    ],
                    "derivation": (
                        "[symbolically_verified_property] Substituting (z1-z2)/T = 2*v*a/s^2 into binary softmax "
                        f"recovers the unbiased symmetric DDM upper-boundary absorption probability with SymPy residual = {ddm['residual']}."
                    ),
                    "supporting_papers": cp.get("drift_diffusion", []),
                    "creation_method": "symbolically_verified",
                    "verification_status": "symbolically_verified",
                    "verification_method": ddm["verification_method"],
                }
            )
            self.store.upsert_relationship(
                {
                    "rel_type": "LIMITS_APPLICABILITY_OF",
                    "source_type": "FormalMechanism",
                    "source_id": "mech_drift_diffusion_decision",
                    "target_type": "FormalMechanism",
                    "target_id": "mech_exp_family_softmax",
                    "conditions": ddm["assumptions"]
                    + ["epistemic_category:symbolically_verified_property"],
                    "failure_conditions": [ddm["scope_boundary"]],
                    "derivation": (
                        "[symbolically_verified_property — mathematical scope boundary, NOT an empirical contradiction] "
                        "Binary Softmax <-> DDM equivalence is restricted strictly to unbiased starting point z_0=a/2, "
                        "fixed boundaries, constant drift, and marginal choice probabilities (excluding reaction times)."
                    ),
                    "supporting_papers": cp.get("drift_diffusion", []),
                    "creation_method": "symbolically_verified",
                    "verification_status": "symbolically_verified",
                    "verification_method": ddm["verification_method"],
                }
            )
            recorded += 2

        # 4. Noisy Logistic-Normal correspondence boundaries under restricted mapping families
        if ln["verified"]:
            self.store.upsert_relationship(
                {
                    "rel_type": "APPROXIMATES_UNDER",
                    "source_type": "FormalMechanism",
                    "source_id": "mech_logistic_normal",
                    "target_type": "FormalMechanism",
                    "target_id": "mech_exp_family_softmax",
                    "conditions": ln["assumptions"]
                    + [
                        "epistemic_category:computationally_tested_property",
                        "Small-variance limit sigma -> 0 or MacKay temperature rescaling T_eff = sqrt(1 + pi*sigma^2/8)",
                    ],
                    "failure_conditions": [
                        ln["scope_boundary"],
                        f"At delta_mu=2.0, sigma=1.5: deterministic softmax={ln['deterministic_softmax']} vs E[logistic-normal]={ln['expected_logistic_normal_large_sigma']} (abs error={ln['abs_error_unrescaled_large_sigma']})",
                    ],
                    "derivation": (
                        "[computationally_tested_property — deterministic quadrature boundary, NOT an empirical contradiction] "
                        f"11-point Gauss-Hermite quadrature verifies small-sigma error={ln['abs_error_unrescaled_small_sigma']} "
                        f"vs large-sigma unrescaled error={ln['abs_error_unrescaled_large_sigma']} "
                        f"(reduced to {ln['abs_error_mackay_rescaled_large_sigma']} under MacKay temperature rescaling)."
                    ),
                    "supporting_papers": cp.get("logistic_normal", []),
                    "creation_method": "computationally_tested",
                    "verification_status": "computationally_tested",
                    "verification_method": ln["verification_method"],
                }
            )
            self.store.upsert_relationship(
                {
                    "rel_type": "LIMITS_APPLICABILITY_OF",
                    "source_type": "FormalMechanism",
                    "source_id": "mech_logistic_normal",
                    "target_type": "FormalMechanism",
                    "target_id": "mech_exp_family_softmax",
                    "conditions": ln["assumptions"]
                    + ["epistemic_category:computationally_tested_property"],
                    "failure_conditions": [ln["scope_boundary"]],
                    "derivation": (
                        "[computationally_tested_property — mathematical approximation boundary] "
                        "Unrescaled softmax(E[z]) does not equal E[softmax(z)] for noisy logistic-normal logits "
                        "outside the small-variance regime or explicitly rescaled isotropic families."
                    ),
                    "supporting_papers": cp.get("logistic_normal", []),
                    "creation_method": "computationally_tested",
                    "verification_status": "computationally_tested",
                    "verification_method": ln["verification_method"],
                }
            )
            recorded += 2

        return {
            "recorded_relationships": recorded,
            "translation_invariance_verified": ti["verified"],
            "iia_context_divisive_verified": iia["verified"],
            "binary_softmax_ddm_verified": ddm["verified"],
            "noisy_logistic_normal_verified": ln["verified"],
        }

    def recompute_all_fundamentality(self) -> dict[str, Any]:
        """Migrate all active FormalMechanisms onto the current FUNDAMENTALITY_RANKING_VERSION
        so incompatible ranking versions are never mixed side-by-side.
        """
        if not self.store.available():
            return {"recomputed": 0, "ranking_version": FUNDAMENTALITY_RANKING_VERSION}
        conn = self.store._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM formal_mechanisms WHERE coalesce(lifecycle_state, 'current') NOT IN ('rejected', 'superseded')"
            ).fetchall()
        finally:
            conn.close()

        recomputed = 0
        scores: list[float] = []
        with self.store.transaction():
            for r in rows:
                m = self.store._hydrate_mechanism(r)
                cc = (
                    self.store.get_canonical_by_id(m["canonical_concept_id"])
                    if m.get("canonical_concept_id")
                    else None
                )
                is_verified = m["verification_status"] in (
                    "symbolically_verified",
                    "verified_conditional",
                    "computationally_tested",
                )
                sup_cnt = (
                    cc["supporting_papers_count"]
                    if cc
                    else max(len(m["source_entities"]), 2 if is_verified else 1)
                )
                confirmed_sup = sup_cnt if is_verified else 0
                provisional_sup = 0 if is_verified else sup_cnt
                verified_doms = m["applicable_domains"] if is_verified else []
                cand_doms = [] if is_verified else m["applicable_domains"]
                amb = cc["ambiguity_score"] if cc else (0.05 if is_verified else 0.1)

                score, breakdown = compute_fundamentality_with_breakdown(
                    verified_domains=verified_doms,
                    candidate_domains=cand_doms,
                    computational_operations=m["computational_operations"],
                    confirmed_supporting=confirmed_sup,
                    provisional_supporting=provisional_sup,
                    verification_status=m["verification_status"],
                    ambiguity_score=amb,
                    config=self.config,
                )
                m["fundamentality_score"] = score
                m["fundamentality_breakdown"] = breakdown
                m["ranking_version"] = FUNDAMENTALITY_RANKING_VERSION
                self.store.upsert_mechanism(m)
                scores.append(score)
                recomputed += 1

        distinct_scores = len(set(scores))
        return {
            "recomputed": recomputed,
            "ranking_version": FUNDAMENTALITY_RANKING_VERSION,
            "distinct_scores": distinct_scores,
            "min_score": min(scores) if scores else 0.0,
            "max_score": max(scores) if scores else 0.0,
        }

    def link_paper_to_mechanisms(
        self,
        *,
        paper_hash: str,
        concepts: list[dict[str, Any]],
        algorithms: list[dict[str, Any]],
        summary_md: str = "",
        logic_md: str = "",
    ) -> int:
        """Detect known formal mechanisms and primitives referenced in a consolidated paper."""
        text_blob = " ".join(
            [
                summary_md[:3000],
                logic_md[:3000],
                " ".join(
                    c.get("name", "") + " " + c.get("definition", "")
                    for c in concepts[:40]
                ),
                " ".join(a.get("name", "") for a in algorithms[:20]),
            ]
        ).lower()

        linked = 0
        # Match against existing formal mechanisms with strict disambiguating keyword checks
        rules: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = [
            (
                "mech_exp_family_softmax",
                ("softmax", "normalized exponential", "gibbs softmax"),
                (
                    "logit",
                    "probability",
                    "temperature",
                    "attention",
                    "cross-entropy",
                    "distribution",
                    "classifier",
                ),
            ),
            (
                "mech_boltzmann_distribution",
                (
                    "boltzmann distribution",
                    "gibbs distribution",
                    "boltzmann weighting",
                    "canonical ensemble",
                    "boltzmann machine",
                ),
                (
                    "energy",
                    "partition",
                    "temperature",
                    "hamiltonian",
                    "equilibrium",
                    "statistical",
                ),
            ),
            (
                "mech_drift_diffusion_decision",
                ("drift-diffusion", "drift diffusion model", "ratcliff diffusion"),
                (
                    "decision",
                    "reaction time",
                    "boundary",
                    "evidence",
                    "choice",
                    "accumulator",
                    "cognitive",
                ),
            ),
            (
                "mech_generative_score_diffusion",
                (
                    "denoising diffusion",
                    "ddpm",
                    "score-based generative",
                    "latent diffusion",
                    "diffusion model",
                ),
                (
                    "denoising",
                    "noise",
                    "generative",
                    "reverse",
                    "score",
                    "image",
                    "sample",
                ),
            ),
            (
                "mech_bnn_quantization_ste",
                ("binarized neural network", "binary neural network", "xnor-net"),
                (
                    "binary",
                    "quantiz",
                    "xnor",
                    "popcount",
                    "1-bit",
                    "straight-through",
                    "weights",
                ),
            ),
            (
                "mech_scaled_dot_product_attention",
                (
                    "scaled dot-product attention",
                    "self-attention",
                    "multi-head attention",
                ),
                ("query", "key", "value", "transformer", "softmax", "attention"),
            ),
        ]

        for mid, triggers, ctx_clues in rules:
            if any(tr in text_blob for tr in triggers) and any(
                cl in text_blob for cl in ctx_clues
            ):
                mech = self.store.get_mechanism(mid)
                if not mech:
                    continue
                matched_entities = [
                    c["name"]
                    for c in concepts
                    if any(tr in (c.get("name") or "").lower() for tr in triggers)
                ][:6]
                mech["source_entities"] = list(
                    dict.fromkeys(mech["source_entities"] + matched_entities)
                )
                is_ver = mech["verification_status"] in (
                    "symbolically_verified",
                    "verified_conditional",
                    "computationally_tested",
                )
                cc = (
                    self.store.get_canonical_by_id(mech["canonical_concept_id"])
                    if mech.get("canonical_concept_id")
                    else None
                )
                sup_cnt = (
                    cc["supporting_papers_count"]
                    if cc
                    else max(len(mech["source_entities"]), 2 if is_ver else 1)
                )
                score, breakdown = compute_fundamentality_with_breakdown(
                    verified_domains=mech["applicable_domains"] if is_ver else [],
                    candidate_domains=[] if is_ver else mech["applicable_domains"],
                    computational_operations=mech["computational_operations"],
                    confirmed_supporting=sup_cnt if is_ver else 0,
                    provisional_supporting=0 if is_ver else sup_cnt,
                    verification_status=mech["verification_status"],
                    ambiguity_score=cc["ambiguity_score"]
                    if cc
                    else (0.05 if is_ver else 0.1),
                    config=self.config,
                )
                mech["fundamentality_score"] = score
                mech["fundamentality_breakdown"] = breakdown
                mech["ranking_version"] = FUNDAMENTALITY_RANKING_VERSION
                self.store.upsert_mechanism(mech)
                self.store.upsert_relationship(
                    {
                        "rel_type": "USES_MECHANISM",
                        "source_type": "Paper",
                        "source_id": paper_hash,
                        "target_type": "FormalMechanism",
                        "target_id": mid,
                        "supporting_papers": [paper_hash],
                        "derivation": f"Paper {paper_hash} matches mechanism triggers and domain context for {mech['name']}.",
                        "creation_method": "semantic_candidate",
                        "verification_status": "candidate_available",
                        "verification_method": "context_gated_mechanism_matcher",
                    }
                )
                linked += 1
        return linked

    def find_compositions(self, goal: str, *, limit: int = 8) -> dict[str, Any]:
        """Identify formally typed vs heuristic mechanism compositions for a scientific goal."""
        mechs = self.store.search_mechanisms(goal, limit=max(6, limit))
        all_mechs = self.store.search_mechanisms("", limit=50)
        comp_rels = self.store.get_relationships(
            rel_types=["COMPOSES_WITH", "INSTANTIATES_PRIMITIVE"], limit=50
        )

        formal_compositions: list[dict[str, Any]] = []
        heuristic_suggestions: list[dict[str, Any]] = []

        # 1. Formally recorded COMPOSES_WITH edges touching relevant mechanisms
        relevant_ids = {m["mechanism_id"] for m in mechs}
        mech_by_id = {m["mechanism_id"]: m for m in all_mechs}

        for r in comp_rels:
            if r["rel_type"] != "COMPOSES_WITH":
                continue
            if (
                not relevant_ids
                or r["source_id"] in relevant_ids
                or r["target_id"] in relevant_ids
            ):
                src = mech_by_id.get(r["source_id"])
                tgt = mech_by_id.get(r["target_id"])
                formal_compositions.append(
                    {
                        "composition_kind": "formally_typed_composition",
                        "verification_status": r["verification_status"],
                        "creation_method": r["creation_method"],
                        "steps": [
                            {
                                "mechanism_id": r["source_id"],
                                "name": src["name"] if src else r["source_id"],
                            },
                            {
                                "mechanism_id": r["target_id"],
                                "name": tgt["name"] if tgt else r["target_id"],
                            },
                        ],
                        "conditions": r["conditions"],
                        "preserved_invariants": r["preserved_invariants"],
                        "derivation": r["derivation"],
                    }
                )

        # 2. Check internal composition_graph DAGs of matched mechanisms
        for m in mechs[:4]:
            cg = m.get("composition_graph") or {}
            if cg.get("nodes"):
                formal_compositions.append(
                    {
                        "composition_kind": "internal_primitive_composition",
                        "verification_status": m["verification_status"],
                        "mechanism_id": m["mechanism_id"],
                        "mechanism_name": m["name"],
                        "graph_kind": cg.get("kind", "dag"),
                        "nodes": cg.get("nodes", []),
                        "edges": cg.get("edges", []),
                        "assumptions": m.get("assumptions", []),
                        "invariants": m.get("invariants", []),
                    }
                )

        # 3. Heuristic type-compatibility composition candidates (explicitly labeled heuristic!)
        def _type_words(types_list: list[str]) -> set[str]:
            words = set()
            for t in types_list:
                for w in re.findall(r"[a-z]+", t.lower()):
                    if w in (
                        "probability",
                        "distribution",
                        "vector",
                        "real",
                        "simplex",
                        "sample",
                        "latent",
                        "score",
                        "energy",
                        "tensor",
                    ):
                        words.add(w)
            return words

        seen_pairs: set[tuple[str, str]] = set()
        for m1 in mechs[:5]:
            out_w = _type_words(m1.get("output_types", []))
            if not out_w:
                continue
            for m2 in all_mechs:
                if m1["mechanism_id"] == m2["mechanism_id"]:
                    continue
                pair = (m1["mechanism_id"], m2["mechanism_id"])
                if pair in seen_pairs:
                    continue
                in_w = _type_words(m2.get("input_types", []))
                overlap = sorted(out_w & in_w)
                if overlap:
                    seen_pairs.add(pair)
                    heuristic_suggestions.append(
                        {
                            "composition_kind": "heuristic_type_compatible_suggestion",
                            "verification_status": "candidate_available",
                            "steps": [
                                {
                                    "mechanism_id": m1["mechanism_id"],
                                    "name": m1["name"],
                                    "outputs": m1["output_types"],
                                },
                                {
                                    "mechanism_id": m2["mechanism_id"],
                                    "name": m2["name"],
                                    "inputs": m2["input_types"],
                                },
                            ],
                            "shared_type_interface": overlap,
                            "caveat": (
                                "Heuristic interface match only — verify domain assumptions, dimensionality, "
                                "and invariant preservation before composing."
                            ),
                        }
                    )
                    if len(heuristic_suggestions) >= limit:
                        break

        return {
            "goal": goal,
            "matched_mechanisms": [
                {
                    "mechanism_id": m["mechanism_id"],
                    "name": m["name"],
                    "fundamentality_score": m["fundamentality_score"],
                    "verification_status": m["verification_status"],
                }
                for m in mechs[:limit]
            ],
            "formal_compositions": formal_compositions[:limit],
            "heuristic_suggestions": heuristic_suggestions[:limit],
            "coverage_note": (
                f"Searched {len(all_mechs)} consolidated formal mechanisms and {len(SEED_SCIENTIFIC_PRIMITIVES)} "
                "seed scientific primitives. Corpus-wide mechanism extraction is incremental and ongoing."
            ),
        }
