"""Canonical scientific entity resolution and concept sense disambiguation.

Implements Sections 6 & 7:
- Preserves paper-local G_1 concepts intact; maps them via reversible
  INSTANCE_OF / ALIAS_OF / CANDIDATE_SAME_AS / HAS_SENSE assignments.
- Distinguishes SameEntity(a,b) from SimilarEntity(a,b) and RelatedEntity(a,b).
- Prevents polysemy absorption (e.g., drift-diffusion vs generative diffusion,
  biological memory consolidation vs inference-serving consolidation,
  biological replay vs OAuth/security replay attacks) and acronym collisions
  (e.g., LBA: Linear Ballistic Accumulator vs Logical Block Addressing vs
  Lattice-Based Cryptography).
- Candidate generation is strictly indexed and bounded (never O(N^2)).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any

import httpx

from paper_consolidator.config import ConsolidatorConfig
from paper_consolidator.normalization import (
    are_expanded_names_compatible,
    compute_initials,
    extract_base_and_acronym,
    informative_tokens,
    is_lexical_noise,
    is_pure_acronym,
    normalize_concept_key,
    unicode_clean,
)
from paper_consolidator.ontology_loader import load_yaml_list
from paper_consolidator.store import ConsolidationStore, stable_id

logger = logging.getLogger("paper_consolidator.resolver")

# Discipline keyword signatures for lightweight CPU-only domain detection
DISCIPLINE_KEYWORDS: dict[str, frozenset[str]] = {
    "cognitive_neuroscience": frozenset(
        {
            "neuron",
            "neural",
            "hippocamp",
            "cortex",
            "synap",
            "sleep",
            "slow-wave",
            "consolidation",
            "decision",
            "reaction",
            "response",
            "drift",
            "accumulator",
            "evidence",
            "perceptual",
            "cognitive",
            "behaviour",
            "behavior",
            "brain",
            "memory",
            "engram",
            "replay",
            "sharp-wave",
            "ripple",
            "eeg",
            "fmri",
            "psycholog",
        }
    ),
    "machine_learning": frozenset(
        {
            "gradient",
            "backprop",
            "backpropagation",
            "neural",
            "transformer",
            "attention",
            "softmax",
            "logit",
            "loss",
            "quantization",
            "binarized",
            "bnn",
            "sgd",
            "adam",
            "diffusion",
            "denoising",
            "score-matching",
            "ddpm",
            "generative",
            "latent",
            "reinforcement",
            "policy",
            "q-learning",
            "experience",
            "distillation",
            "llm",
            "kv-cache",
            "inference",
            "serving",
            "batching",
            "fine-tuning",
            "training",
        }
    ),
    "statistical_physics": frozenset(
        {
            "boltzmann",
            "gibbs",
            "hamiltonian",
            "energy",
            "temperature",
            "partition",
            "entropy",
            "thermodynamic",
            "equilibrium",
            "ising",
            "spin",
            "free-energy",
            "canonical",
            "ensemble",
            "statistical",
            "mechanics",
            "fokker-planck",
            "langevin",
            "brownian",
            "diffusion",
            "heat",
            "fick",
        }
    ),
    "systems_and_storage": frozenset(
        {
            "ssd",
            "nvme",
            "flash",
            "ftl",
            "block",
            "logical",
            "address",
            "addressing",
            "lba",
            "l2p",
            "zns",
            "storage",
            "disk",
            "sector",
            "page",
            "database",
            "compaction",
            "lsm",
            "serving",
            "scheduling",
            "throughput",
            "latency",
            "cluster",
            "gpu",
            "memory-pool",
            "consolidation",
            "server",
            "virtualization",
        }
    ),
    "security_and_cryptography": frozenset(
        {
            "attack",
            "replay",
            "nonce",
            "token",
            "oauth",
            "authentication",
            "protocol",
            "cryptograph",
            "cipher",
            "lattice",
            "lwe",
            "rlwe",
            "signature",
            "handshake",
            "adversary",
            "mitm",
            "anti-replay",
            "tls",
            "jwt",
            "session",
            "credential",
            "post-quantum",
            "security",
        }
    ),
    "mathematics_and_probability": frozenset(
        {
            "theorem",
            "lemma",
            "manifold",
            "stochastic",
            "sde",
            "ode",
            "pde",
            "markov",
            "martingale",
            "brownian",
            "measure",
            "probability",
            "distribution",
            "simplex",
            "exponential",
            "convex",
            "optimization",
            "eigenvalue",
            "operator",
            "hilbert",
        }
    ),
    "finance_and_economics": frozenset(
        {
            "financial",
            "accounting",
            "subsidiary",
            "balance",
            "sheet",
            "merger",
            "portfolio",
            "market",
            "utility",
            "choice",
            "logit",
            "multinomial",
            "price",
        }
    ),
}

# Explicit disambiguation ontology for high-value ambiguous scientific terms & acronyms
# Prevents polysemy absorption and ensures multi-sense returns when context is ambiguous.
SEED_AMBIGUOUS_SENSES: list[dict[str, Any]] = [
    # 1. Diffusion (Section 3.2, 7)
    {
        "term": "Diffusion",
        "canonical_key": "drift diffusion decision model",
        "preferred_name": "Drift-Diffusion Decision Model",
        "aliases": [
            "Drift-Diffusion Model",
            "Drift-Diffusion Model (DDM)",
            "DDM",
            "Ratcliff Diffusion Model",
        ],
        "acronym_expansions": ["DDM: Drift-Diffusion Model"],
        "discipline": "cognitive_neuroscience",
        "definition": "Sequential-sampling stochastic evidence-accumulation model of two-alternative forced-choice decision-making and reaction time distributions.",
        "mechanism_summary": "Continuous noisy evidence x(t) drifts at rate v with diffusion noise s until hitting upper/lower decision boundaries a or 0.",
        "inputs_outputs": "Inputs: stimulus drift rate v, noise s, starting bias z, boundary separation a -> Outputs: choice probability and RT distribution.",
        "governing_assumptions": "Constant or piecewise-constant drift rate; stationary Gaussian noise; absorbing decision boundaries.",
        "related_terms": [
            "reaction time",
            "two-alternative forced choice",
            "evidence accumulation",
            "decision boundary",
            "ratcliff",
            "sequential sampling",
            "cognitive",
            "neuroscience",
        ],
        "disambiguation_clues": [
            "drift rate",
            "reaction time",
            "decision boundary",
            "forced choice",
            "ratcliff",
            "accumulator",
            "ddm",
            "perceptual decision",
        ],
    },
    {
        "term": "Diffusion",
        "canonical_key": "generative diffusion model",
        "preferred_name": "Generative Diffusion Model",
        "aliases": [
            "Denoising Diffusion Probabilistic Model",
            "DDPM",
            "Score-Based Generative Model",
            "Diffusion Model",
        ],
        "acronym_expansions": ["DDPM: Denoising Diffusion Probabilistic Model"],
        "discipline": "machine_learning",
        "definition": "Deep generative model that learns to reverse a progressive Gaussian noising Markov chain or SDE via score estimation or denoising.",
        "mechanism_summary": "Forward process corrupts data x_0 -> x_T with Gaussian noise; neural network predicts noise/score to reverse x_T -> x_0.",
        "inputs_outputs": "Inputs: isotropic Gaussian noise x_T, optional conditioning c -> Outputs: synthetic sample x_0 from learned data distribution.",
        "governing_assumptions": "Smooth data manifold score estimable by neural network; small discretization steps in reverse SDE/Markov chain.",
        "related_terms": [
            "denoising",
            "score matching",
            "ddpm",
            "reverse sde",
            "noise schedule",
            "latent diffusion",
            "image generation",
            "unet",
        ],
        "disambiguation_clues": [
            "denoising",
            "ddpm",
            "score matching",
            "generative",
            "reverse process",
            "noise prediction",
            "fid",
            "sampling steps",
            "unet",
        ],
    },
    {
        "term": "Diffusion",
        "canonical_key": "physical diffusion",
        "preferred_name": "Physical Diffusion (Fickian Transport)",
        "aliases": ["Fickian Diffusion", "Molecular Diffusion", "Thermal Diffusion"],
        "acronym_expansions": [],
        "discipline": "statistical_physics",
        "definition": "Macroscopic transport of mass, particles, or heat down a concentration or temperature gradient governed by Fick's laws / the heat equation.",
        "mechanism_summary": "Flux J = -D grad(c); concentration evolves via dc/dt = D laplacian(c).",
        "inputs_outputs": "Inputs: initial spatial concentration field c(x,0), diffusivity D -> Outputs: spatiotemporal density c(x,t).",
        "governing_assumptions": "Continuum limit; local equilibrium; linear flux-gradient response (Fick's law).",
        "related_terms": [
            "fick",
            "concentration gradient",
            "diffusivity",
            "heat equation",
            "mass transport",
            "particle flux",
        ],
        "disambiguation_clues": [
            "fick",
            "concentration",
            "diffusivity",
            "flux",
            "molecular",
            "thermal",
            "transport",
        ],
    },
    {
        "term": "Diffusion",
        "canonical_key": "stochastic diffusion process",
        "preferred_name": "Stochastic Diffusion Process (Ito / Fokker-Planck)",
        "aliases": ["Ito Diffusion", "Diffusion Process", "Fokker-Planck Diffusion"],
        "acronym_expansions": ["SDE: Stochastic Differential Equation"],
        "discipline": "mathematics_and_probability",
        "definition": "Continuous-time Markov process with continuous sample paths solving an Ito SDE dX_t = mu(X_t,t)dt + sigma(X_t,t)dW_t.",
        "mechanism_summary": "Infinitesimal generator L combines first-order drift and second-order diffusion tensor; transition density solves Fokker-Planck PDE.",
        "inputs_outputs": "Inputs: drift mu, diffusion coefficient sigma, initial measure -> Outputs: path measure / transition semigroup.",
        "governing_assumptions": "Lipschitz and linear-growth regularity conditions for strong SDE solutions; Brownian filtration.",
        "related_terms": [
            "ito",
            "sde",
            "brownian motion",
            "wiener process",
            "fokker-planck",
            "markov",
            "generator",
            "martingale",
        ],
        "disambiguation_clues": [
            "ito",
            "wiener",
            "fokker-planck",
            "kolmogorov",
            "semigroup",
            "brownian",
            "stochastic differential",
        ],
    },
    # 2. Consolidation (Section 3.2, 7)
    {
        "term": "Consolidation",
        "canonical_key": "biological memory consolidation",
        "preferred_name": "Biological Memory Consolidation",
        "aliases": [
            "Memory Consolidation",
            "Systems Memory Consolidation",
            "Synaptic Consolidation",
        ],
        "acronym_expansions": [],
        "discipline": "cognitive_neuroscience",
        "definition": "Neurobiological process stabilizing labile short-term memories into durable long-term representations via synaptic plasticity and hippocampal-neocortical reorganization.",
        "mechanism_summary": "Synaptic protein synthesis and sleep-associated sharp-wave ripple reactivation transfer traces from hippocampus to neocortex.",
        "inputs_outputs": "Inputs: newly encoded hippocampal traces -> Outputs: stabilized, integrated neocortical long-term memory.",
        "governing_assumptions": "Plasticity windows, sleep/quiescent reactivation periods, complementary learning systems.",
        "related_terms": [
            "hippocampus",
            "neocortex",
            "sleep",
            "synaptic plasticity",
            "ltp",
            "engram",
            "reactivation",
            "systems consolidation",
        ],
        "disambiguation_clues": [
            "hippocamp",
            "neocort",
            "synap",
            "sleep",
            "engram",
            "ltp",
            "neuroscien",
            "biological",
            "memory trace",
        ],
    },
    {
        "term": "Consolidation",
        "canonical_key": "inference serving consolidation",
        "preferred_name": "Inference-Serving Consolidation",
        "aliases": [
            "Serving Consolidation",
            "GPU Workload Consolidation",
            "Model Serving Consolidation",
        ],
        "acronym_expansions": [],
        "discipline": "systems_and_storage",
        "definition": "Systems scheduling technique that co-locates, packs, or multiplexes LLM/ML inference workloads onto fewer accelerators to increase GPU utilization and reduce cost.",
        "mechanism_summary": "Monitors request arrival rates and KV-cache/memory footprint to pack multiple models or replicas onto shared GPUs while meeting SLOs.",
        "inputs_outputs": "Inputs: inference request streams, latency SLOs, GPU memory budgets -> Outputs: consolidated placement and batching schedule.",
        "governing_assumptions": "Predictable latency/memory interference models; acceptable tail-latency isolation under co-location.",
        "related_terms": [
            "gpu",
            "kv-cache",
            "slo",
            "batching",
            "serving",
            "utilization",
            "autoscaling",
            "replica",
            "throughput",
        ],
        "disambiguation_clues": [
            "serving",
            "gpu",
            "slo",
            "throughput",
            "latency",
            "replica",
            "workload",
            "cluster",
            "batching",
            "inference engine",
        ],
    },
    {
        "term": "Consolidation",
        "canonical_key": "database consolidation",
        "preferred_name": "Database Consolidation",
        "aliases": [
            "Storage Consolidation",
            "DB Consolidation",
            "Multi-Tenant Database Consolidation",
        ],
        "acronym_expansions": [],
        "discipline": "systems_and_storage",
        "definition": "Aggregation of multiple database instances, schemas, or storage tables onto shared hardware or unified storage tiers to minimize administrative and hardware overhead.",
        "mechanism_summary": "Multi-tenant placement, compaction, and resource governance across shared database servers.",
        "inputs_outputs": "Inputs: database workloads, IOPS/storage footprints -> Outputs: consolidated multi-tenant deployment.",
        "governing_assumptions": "Tenant isolation policies and workload complementarity.",
        "related_terms": [
            "database",
            "sql",
            "multi-tenant",
            "compaction",
            "storage",
            "iops",
            "schema",
        ],
        "disambiguation_clues": [
            "database",
            "multi-tenant",
            "table",
            "schema",
            "iops",
            "sql",
            "compaction",
        ],
    },
    {
        "term": "Consolidation",
        "canonical_key": "financial consolidation",
        "preferred_name": "Financial Consolidation",
        "aliases": ["Accounting Consolidation", "Corporate Consolidation"],
        "acronym_expansions": [],
        "discipline": "finance_and_economics",
        "definition": "Combining financial statements of a parent entity and its subsidiaries into a single unified economic reporting statement.",
        "mechanism_summary": "Aggregates assets, liabilities, revenues, and eliminates intercompany transactions.",
        "inputs_outputs": "Inputs: subsidiary ledgers -> Outputs: consolidated financial statement.",
        "governing_assumptions": "Controlling financial interest and consistent accounting standards (GAAP/IFRS).",
        "related_terms": [
            "subsidiary",
            "balance sheet",
            "accounting",
            "ifrs",
            "gaap",
            "intercompany",
        ],
        "disambiguation_clues": [
            "financial",
            "accounting",
            "subsidiary",
            "balance sheet",
            "ifrs",
            "gaap",
            "merger",
        ],
    },
    # 3. Replay (Section 3.2)
    {
        "term": "Replay",
        "canonical_key": "biological memory replay",
        "preferred_name": "Biological Neural / Hippocampal Replay",
        "aliases": ["Hippocampal Replay", "Neural Replay", "Sleep Replay"],
        "acronym_expansions": ["SWR: Sharp-Wave Ripple"],
        "discipline": "cognitive_neuroscience",
        "definition": "Time-compressed reactivation of sequential neural firing patterns during sleep or quiet wakefulness supporting memory consolidation and planning.",
        "mechanism_summary": "Place-cell firing sequences recur during hippocampal sharp-wave ripples (150-250 Hz) in forward or reverse order.",
        "inputs_outputs": "Inputs: prior behavioral firing trajectories -> Outputs: time-compressed cortical-hippocampal sequence reactivation.",
        "governing_assumptions": "Recurrent CA3 attractor dynamics and neuromodulatory state transitions during rest/sleep.",
        "related_terms": [
            "hippocampus",
            "place cell",
            "sharp-wave ripple",
            "sleep",
            "consolidation",
            "reactivation",
            "theta",
        ],
        "disambiguation_clues": [
            "hippocamp",
            "place cell",
            "ripple",
            "sleep",
            "reactivation",
            "neuro",
            "cortex",
            "biological",
        ],
    },
    {
        "term": "Replay",
        "canonical_key": "experience replay",
        "preferred_name": "Experience Replay (Reinforcement & Continual Learning)",
        "aliases": [
            "Prioritized Experience Replay",
            "Selective Sample Replay",
            "Selective Sample Replay (SSR)",
            "Generative Replay",
            "Replay Buffer",
        ],
        "acronym_expansions": [
            "PER: Prioritized Experience Replay",
            "SSR: Selective Sample Replay",
        ],
        "discipline": "machine_learning",
        "definition": "Machine learning technique storing past transitions or exemplars in a buffer and resampling them during gradient updates to break correlation and mitigate catastrophic forgetting.",
        "mechanism_summary": "Stores tuples (s, a, r, s') or past task samples in buffer D; samples minibatches uniformly or by TD-error priority.",
        "inputs_outputs": "Inputs: online experience stream, buffer capacity -> Outputs: decorrelated training minibatches.",
        "governing_assumptions": "Off-policy validity (or importance-sampling correction); stationary transition dynamics.",
        "related_terms": [
            "replay buffer",
            "catastrophic forgetting",
            "dqn",
            "off-policy",
            "continual learning",
            "td-error",
            "sample replay",
        ],
        "disambiguation_clues": [
            "buffer",
            "forgetting",
            "dqn",
            "off-policy",
            "continual",
            "reinforcement",
            "sample replay",
            "minibatch",
            "td-error",
        ],
    },
    {
        "term": "Replay",
        "canonical_key": "security replay attack",
        "preferred_name": "Cryptographic / OAuth Token-Replay Attack & Anti-Replay Protection",
        "aliases": [
            "Replay Attack",
            "Token-Replay Attack",
            "OAuth Replay Attack",
            "Anti-Replay Protection",
            "Routing Replay",
        ],
        "acronym_expansions": [],
        "discipline": "security_and_cryptography",
        "definition": "Network security attack where an adversary intercepts and retransmits valid authentication tokens, packets, or signed messages to impersonate a legitimate party, mitigated via nonces, timestamps, or sequence windows.",
        "mechanism_summary": "Attacker captures valid credential/packet m and replays m; defender checks monotonic sequence number or single-use nonce store.",
        "inputs_outputs": "Inputs: intercepted protocol message/token -> Outputs: unauthorized acceptance unless blocked by freshness check.",
        "governing_assumptions": "Synchronized clocks, unique nonces, or stateful replay-window tracking at verifier.",
        "related_terms": [
            "nonce",
            "oauth",
            "token",
            "anti-replay",
            "authentication",
            "adversary",
            "mitm",
            "tls",
            "packet",
        ],
        "disambiguation_clues": [
            "nonce",
            "oauth",
            "token",
            "attack",
            "anti-replay",
            "adversary",
            "authentication",
            "security",
            "tls",
            "packet",
            "credential",
        ],
    },
    # 4. LBA acronym collision (Section 3.3)
    {
        "term": "LBA",
        "canonical_key": "linear ballistic accumulator",
        "preferred_name": "Linear Ballistic Accumulator (LBA)",
        "aliases": ["Linear Ballistic Accumulator", "LBA Model"],
        "acronym_expansions": ["LBA: Linear Ballistic Accumulator"],
        "discipline": "cognitive_neuroscience",
        "definition": "Evidence-accumulation model of multi-alternative decision-making with independent linear noiseless accumulators whose drift rates and starting points vary across trials.",
        "mechanism_summary": "Each choice accumulator i rises linearly from U(0, A) at drift d_i ~ N(v_i, s) until reaching threshold b; first accumulator wins.",
        "inputs_outputs": "Inputs: drift means v_i, start-point upper bound A, threshold b, non-decision time t0 -> Outputs: closed-form choice RT density.",
        "governing_assumptions": "No within-trial diffusion noise; independent race among response accumulators.",
        "related_terms": [
            "evidence accumulation",
            "reaction time",
            "decision",
            "accumulator",
            "brown and heathcote",
            "cognitive",
            "choice",
        ],
        "disambiguation_clues": [
            "ballistic",
            "accumulator",
            "reaction time",
            "decision",
            "drift",
            "threshold",
            "cognitive",
            "brown",
            "heathcote",
        ],
    },
    {
        "term": "LBA",
        "canonical_key": "logical block addressing",
        "preferred_name": "Logical Block Addressing (LBA)",
        "aliases": ["Logical Block Addressing", "LBA Indirection", "LBA Space"],
        "acronym_expansions": [
            "LBA: Logical Block Addressing",
            "L2P: Logical-to-Physical Mapping",
        ],
        "discipline": "systems_and_storage",
        "definition": "Linear block-index addressing scheme used by host operating systems and storage controllers (SSD/NVMe/HDD) to map logical block indices to physical media pages via an FTL/L2P table.",
        "mechanism_summary": "Host issues read/write(LBA, count); flash translation layer resolves LBA -> physical page address via L2P indirection.",
        "inputs_outputs": "Inputs: logical block address integer -> Outputs: physical flash/disk sector location.",
        "governing_assumptions": "Fixed logical block granularity (e.g., 512B/4KB); FTL indirection consistency.",
        "related_terms": [
            "ssd",
            "nvme",
            "ftl",
            "l2p",
            "zns",
            "indirection",
            "sector",
            "block",
            "storage",
            "flash",
        ],
        "disambiguation_clues": [
            "block",
            "address",
            "ssd",
            "nvme",
            "ftl",
            "l2p",
            "zns",
            "indirection",
            "flash",
            "disk",
            "sector",
            "storage",
        ],
    },
    {
        "term": "LBA",
        "canonical_key": "lattice based authentication cryptography",
        "preferred_name": "Lattice-Based Cryptography / Authentication (LBA)",
        "aliases": ["Lattice-Based Authentication", "Lattice-Based Cryptography"],
        "acronym_expansions": ["LBA: Lattice-Based Authentication"],
        "discipline": "security_and_cryptography",
        "definition": "Post-quantum cryptographic primitives and authentication protocols whose security reduces to hard lattice problems such as LWE, RLWE, or SIS.",
        "mechanism_summary": "Constructs challenge-response or key-exchange protocols over noisy linear relations modulo q.",
        "inputs_outputs": "Inputs: public lattice matrix A, secret short vector s, error e -> Outputs: authenticated transcript / post-quantum key.",
        "governing_assumptions": "Worst-case hardness of SVP/LWE/SIS against quantum adversaries.",
        "related_terms": [
            "lattice",
            "lwe",
            "rlwe",
            "post-quantum",
            "cryptography",
            "authentication",
            "sis",
        ],
        "disambiguation_clues": [
            "lattice",
            "lwe",
            "rlwe",
            "post-quantum",
            "cryptograph",
            "sis",
            "authentication",
            "key exchange",
        ],
    },
    # 5. Binarized Neural Network (Section 3.1)
    {
        "term": "BNN",
        "canonical_key": "binarized neural network",
        "preferred_name": "Binarized Neural Network (BNN)",
        "aliases": [
            "Binarized Neural Network",
            "Binarized Neural Network (BNN)",
            "Binarized Neural Networks",
            "Binary Neural Network",
            "Binary Neural Networks",
        ],
        "acronym_expansions": ["BNN: Binarized Neural Network"],
        "discipline": "machine_learning",
        "definition": "Quantized deep neural network constraining weights and/or activations to binary values {-1, +1}, enabling XNOR-popcount arithmetic and trained via Straight-Through Estimators (STE).",
        "mechanism_summary": "Sign quantization maps real parameters/activations to {-1, +1}; matrix multiply reduces to bitwise XNOR + bitcount; STE approximates gradient.",
        "inputs_outputs": "Inputs: input features, latent real weights -> Outputs: low-bitwidth inference predictions.",
        "governing_assumptions": "Latent full-precision accumulator weights during training; bounded gradient mismatch from STE.",
        "related_terms": [
            "binary weight",
            "xnor",
            "popcount",
            "quantization",
            "straight-through estimator",
            "1-bit",
            "sign function",
        ],
        "disambiguation_clues": [
            "binarized",
            "binary neural",
            "xnor",
            "popcount",
            "quantiz",
            "1-bit",
            "straight-through",
            "ste",
            "weights",
        ],
    },
    {
        "term": "BNN",
        "canonical_key": "bayesian neural network",
        "preferred_name": "Bayesian Neural Network (BNN)",
        "aliases": [
            "Bayesian Neural Network",
            "Bayesian Neural Network (BNN)",
            "Bayesian Neural Networks",
        ],
        "acronym_expansions": ["BNN: Bayesian Neural Network"],
        "discipline": "machine_learning",
        "definition": "Probabilistic neural network placing a prior distribution over weights and inferring a posterior distribution for epistemic uncertainty quantification.",
        "mechanism_summary": "Computes or approximates p(w|D) via variational inference, Laplace approximation, or MCMC and marginalizes predictions over weight samples.",
        "inputs_outputs": "Inputs: prior p(w), data D, query x -> Outputs: predictive distribution p(y|x,D) with epistemic uncertainty.",
        "governing_assumptions": "Specified weight prior; tractable posterior approximation (VI/MCMC/Laplace).",
        "related_terms": [
            "bayesian",
            "posterior",
            "prior",
            "variational",
            "uncertainty",
            "elbo",
            "mcmc",
            "laplace",
        ],
        "disambiguation_clues": [
            "bayesian",
            "posterior",
            "prior",
            "uncertainty",
            "variational",
            "elbo",
            "mcmc",
            "kl divergence",
        ],
    },
    # 6. Softmax & Boltzmann (Section 3.5, 10, 12)
    {
        "term": "Softmax",
        "canonical_key": "softmax distribution",
        "preferred_name": "Softmax Distribution / Normalization",
        "aliases": [
            "Softmax",
            "Softmax Distribution",
            "Softmax Function",
            "Gibbs Softmax",
            "Boltzmann-Gibbs Softmax",
            "Normalized Exponential",
        ],
        "acronym_expansions": [],
        "discipline": "machine_learning",
        "definition": "Exponential-family normalization mapping a real-valued score/logit vector z and positive temperature T onto the probability simplex: p_i = exp(z_i/T) / sum_j exp(z_j/T).",
        "mechanism_summary": "Exponentiates temperature-scaled scores and divides by partition sum Z = sum_j exp(z_j/T).",
        "inputs_outputs": "Inputs: real vector z in R^n, temperature T > 0 -> Outputs: categorical probability vector p in Delta^(n-1).",
        "governing_assumptions": "Finite normalization constant; positive temperature T > 0; fixed alternative utilities (independence of irrelevant alternatives).",
        "related_terms": [
            "logit",
            "temperature",
            "cross-entropy",
            "categorical",
            "simplex",
            "partition function",
            "attention",
            "boltzmann",
        ],
        "disambiguation_clues": [
            "softmax",
            "logit",
            "temperature",
            "attention",
            "cross-entropy",
            "categorical",
            "simplex",
        ],
    },
    {
        "term": "Boltzmann",
        "canonical_key": "boltzmann distribution",
        "preferred_name": "Boltzmann (Gibbs) Distribution",
        "aliases": [
            "Boltzmann Distribution",
            "Gibbs Distribution",
            "Canonical Ensemble Distribution",
            "Boltzmann-Gibbs Distribution",
        ],
        "acronym_expansions": [],
        "discipline": "statistical_physics",
        "definition": "Equilibrium probability distribution over microstates with energies E_i at temperature T_phys: P_i = exp(-E_i / (k_B T_phys)) / sum_j exp(-E_j / (k_B T_phys)).",
        "mechanism_summary": "Assigns probability proportional to Boltzmann factor exp(-beta * E_i) normalized by canonical partition function Z(beta).",
        "inputs_outputs": "Inputs: state energies E_i, temperature T_phys > 0, Boltzmann constant k_B > 0 -> Outputs: equilibrium state probabilities P_i.",
        "governing_assumptions": "Thermal equilibrium with heat bath; finite canonical partition function Z; positive absolute temperature.",
        "related_terms": [
            "energy",
            "partition function",
            "gibbs",
            "canonical ensemble",
            "temperature",
            "entropy",
            "free energy",
            "softmax",
        ],
        "disambiguation_clues": [
            "boltzmann",
            "gibbs",
            "energy",
            "partition function",
            "hamiltonian",
            "equilibrium",
            "thermodynamic",
            "canonical ensemble",
        ],
    },
]


# Explicit negative identity constraints seeded for known acronym/polysemy collisions (Section 3)
SEED_NEGATIVE_CONSTRAINTS: list[dict[str, Any]] = [
    {
        "constraint_type": "CANNOT_LINK",
        "entity_a_key": "reinforcement learning",
        "entity_b_key": "responsiveness level",
        "entity_a_label": "Reinforcement Learning (RL)",
        "entity_b_label": "Responsiveness Level (RL)",
        "shared_acronym": "RL",
        "rationale": "Unrelated concepts sharing only the acronym RL (machine learning paradigm vs responsiveness metric).",
    },
    {
        "constraint_type": "CANNOT_LINK",
        "entity_a_key": "reward model",
        "entity_b_key": "risk management action",
        "entity_a_label": "Reward Model (RM)",
        "entity_b_label": "Risk Management Action (RM)",
        "shared_acronym": "RM",
        "rationale": "Unrelated concepts sharing acronym RM (RLHF preference scoring model vs safety/risk governance action).",
    },
    {
        "constraint_type": "CANNOT_LINK",
        "entity_a_key": "reward model",
        "entity_b_key": "risk management",
        "entity_a_label": "Reward Model (RM)",
        "entity_b_label": "Risk Management (RM)",
        "shared_acronym": "RM",
        "rationale": "Unrelated concepts sharing acronym RM.",
    },
    {
        "constraint_type": "CANNOT_LINK",
        "entity_a_key": "implicit neural representation",
        "entity_b_key": "incremental noise ratio",
        "entity_a_label": "Implicit Neural Representation (INR)",
        "entity_b_label": "Incremental Noise Ratio (INR)",
        "shared_acronym": "INR",
        "rationale": "Unrelated concepts sharing acronym INR (continuous coordinate neural field vs noise ratio metric).",
    },
    {
        "constraint_type": "INCOMPATIBLE_SENSE",
        "entity_a_key": "drift diffusion decision model",
        "entity_b_key": "generative diffusion model",
        "entity_a_label": "Drift-Diffusion Decision Model (DDM)",
        "entity_b_label": "Generative Diffusion Model (DDPM)",
        "shared_acronym": "",
        "rationale": "Cognitive perceptual decision first-passage model vs deep generative score-based reverse diffusion.",
    },
    {
        "constraint_type": "INCOMPATIBLE_SENSE",
        "entity_a_key": "biological memory replay",
        "entity_b_key": "security replay attack",
        "entity_a_label": "Biological Neural / Hippocampal Replay",
        "entity_b_label": "Cryptographic / OAuth Token-Replay Attack",
        "shared_acronym": "",
        "rationale": "Hippocampal sharp-wave ripple reactivation vs network authentication credential replay.",
    },
    {
        "constraint_type": "INCOMPATIBLE_SENSE",
        "entity_a_key": "biological memory consolidation",
        "entity_b_key": "inference serving consolidation",
        "entity_a_label": "Biological Memory Consolidation",
        "entity_b_label": "Inference-Serving Consolidation",
        "shared_acronym": "",
        "rationale": "Neurobiological synaptic/systems memory stabilization vs GPU workload co-location.",
    },
    {
        "constraint_type": "CANNOT_LINK",
        "entity_a_key": "process reward model",
        "entity_b_key": "probabilistic regression model",
        "entity_a_label": "Process Reward Model (PRM)",
        "entity_b_label": "Probabilistic Regression Model (PRM)",
        "shared_acronym": "PRM",
        "rationale": "Step-level RLHF reasoning reward model vs statistical probabilistic regression.",
    },
    {
        "constraint_type": "CANNOT_LINK",
        "entity_a_key": "process reward model",
        "entity_b_key": "perturbation random masking",
        "entity_a_label": "Process Reward Model (PRM)",
        "entity_b_label": "Perturbation Random Masking (PRM)",
        "shared_acronym": "PRM",
        "rationale": "Unrelated mechanisms sharing acronym PRM.",
    },
    {
        "constraint_type": "CANNOT_LINK",
        "entity_a_key": "symbolic regression",
        "entity_b_key": "super resolution",
        "entity_a_label": "Symbolic Regression (SR)",
        "entity_b_label": "Super-Resolution (SR)",
        "shared_acronym": "SR",
        "rationale": "Unrelated tasks sharing acronym SR.",
    },
    {
        "constraint_type": "CANNOT_LINK",
        "entity_a_key": "decision transformer",
        "entity_b_key": "distance transform",
        "entity_a_label": "Decision Transformer (DT)",
        "entity_b_label": "Distance Transform (DT)",
        "shared_acronym": "DT",
        "rationale": "Sequence-modeling offline RL architecture vs geometric distance transform.",
    },
    {
        "constraint_type": "CANNOT_LINK",
        "entity_a_key": "contrastive divergence",
        "entity_b_key": "chamfer distance",
        "entity_a_label": "Contrastive Divergence (CD)",
        "entity_b_label": "Chamfer Distance (CD)",
        "shared_acronym": "CD",
        "rationale": "Energy-based model training objective vs point-cloud metric sharing acronym CD.",
    },
]


def infer_disciplines(text: str) -> list[str]:
    """Infer likely scientific disciplines from text using bounded keyword scoring."""
    tokens = set(informative_tokens(text))
    low = (text or "").lower()
    scores: list[tuple[int, str]] = []
    for disc, kws in DISCIPLINE_KEYWORDS.items():
        hits = sum(1 for kw in kws if kw in tokens or kw in low)
        if hits >= 2:
            scores.append((hits, disc))
    scores.sort(reverse=True)
    return [d for _, d in scores[:3]]


def _token_jaccard(a: str, b: str) -> float:
    sa = set(informative_tokens(a))
    sb = set(informative_tokens(b))
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / float(len(sa | sb))


@dataclass
class ResolutionOutcome:
    status: str  # resolved_exact | resolved_disambiguated | ambiguous_multiple_senses | candidate_similar | new_canonical | skipped_noise
    canonical_id: str | None = None
    sense_id: str = ""
    relation_type: str = "INSTANCE_OF"
    confidence: float = 0.0
    match_method: str = ""
    candidate_senses: list[dict[str, Any]] | None = None
    noise_reason: str = ""


class EntityResolver:
    """Indexed, conservative canonical concept resolver and sense disambiguator."""

    def __init__(
        self, store: ConsolidationStore, config: ConsolidatorConfig | None = None
    ) -> None:
        self.store = store
        self.config = config or ConsolidatorConfig()

    def seed_disambiguation_ontology(self) -> dict[str, int]:
        """Idempotently seed canonical concepts and multi-sense disambiguation records
        from `configs/ontologies/disambiguation_senses.yaml` (with built-in fallback)."""
        senses_data = load_yaml_list(
            "disambiguation_senses.yaml", "senses", SEED_AMBIGUOUS_SENSES
        )
        seeded_cc = 0
        seeded_senses = 0
        term_sense_counts: dict[str, int] = {}
        for item in senses_data:
            nt = item["term"].strip().lower()
            term_sense_counts[nt] = term_sense_counts.get(nt, 0) + 1

        for item in senses_data:
            nt = item["term"].strip().lower()
            is_amb = term_sense_counts.get(nt, 1) > 1
            cid = stable_id("cc", item["canonical_key"])
            self.store.upsert_canonical_concept(
                {
                    "canonical_id": cid,
                    "preferred_name": item["preferred_name"],
                    "normalized_key": item["canonical_key"],
                    "aliases": item["aliases"],
                    "acronym_expansions": item.get("acronym_expansions", []),
                    "disciplines": [item["discipline"]],
                    "definition": item["definition"],
                    "distinguishing_characteristics": item.get(
                        "disambiguation_clues", []
                    ),
                    "disambiguation_context": item.get("mechanism_summary", ""),
                    "verification_status": "verified_conditional",
                    "processing_state": "verified_conditional",
                    "ambiguity_score": 0.65 if is_amb else 0.1,
                }
            )
            seeded_cc += 1
            self.store.upsert_concept_sense(
                {
                    "sense_id": stable_id("sense", f"{nt}::{cid}"),
                    "term": item["term"],
                    "normalized_term": nt,
                    "canonical_id": cid,
                    "discipline": item["discipline"],
                    "mechanism_summary": item["mechanism_summary"],
                    "inputs_outputs": item["inputs_outputs"],
                    "governing_assumptions": item["governing_assumptions"],
                    "related_terms": item["related_terms"],
                    "disambiguation_clues": item["disambiguation_clues"],
                    "verification_status": "verified_conditional",
                }
            )
            seeded_senses += 1

        seeded_constraints = 0
        for nc in SEED_NEGATIVE_CONSTRAINTS:
            if self.store.add_identity_constraint(**nc):
                seeded_constraints += 1

        return {
            "canonical_concepts_seeded": seeded_cc,
            "senses_seeded": seeded_senses,
            "negative_constraints_seeded": seeded_constraints,
        }

    def resolve_and_assign(
        self,
        *,
        source_name: str,
        definition: str = "",
        paper_hash: str = "",
        context_text: str = "",
        neighbor_concepts: list[str] | None = None,
        degree: int | None = None,
    ) -> ResolutionOutcome:
        """Resolve a paper-local concept to a canonical concept or sense safely.

        Never merges across incompatible disciplines/senses; creates
        CANDIDATE_SAME_AS when identity is uncertain rather than merging.
        """
        raw = unicode_clean(source_name)
        noisy, reason = is_lexical_noise(raw, degree=degree)
        if noisy:
            return ResolutionOutcome(status="skipped_noise", noise_reason=reason)

        base_name, acronym = extract_base_and_acronym(raw)
        norm_key = normalize_concept_key(raw)
        if not norm_key:
            return ResolutionOutcome(
                status="skipped_noise", noise_reason="empty_normalized_key"
            )

        full_ctx = " ".join(
            [
                raw,
                definition or "",
                (context_text or "")[:1200],
                " ".join(neighbor_concepts or []),
            ]
        )
        inferred_discs = infer_disciplines(full_ctx)
        bare_acronym = is_pure_acronym(raw) or (
            len(norm_key.split()) == 1 and len(norm_key) <= 4
        )

        # 1. Check multi-sense registry conservatively:
        #    - For bare acronyms / single ambiguous head terms (e.g. 'Diffusion', 'LBA', 'RL', 'RM', 'INR'),
        #      require strong contextual disambiguation or return HAS_SENSE candidates without merging.
        #    - For expanded phrases (e.g. 'Reinforcement Learning (RL)', 'Softmax Policy Mirror Ascent'),
        #      NEVER allow a shared acronym or shared head word to override an incompatible expanded name!
        sense_candidates = self._find_matching_senses(
            raw, base_name, acronym, norm_key, bare_acronym=bare_acronym
        )
        if sense_candidates:
            compatible_senses: list[dict[str, Any]] = []
            incompatible_senses: list[dict[str, Any]] = []
            for sc in sense_candidates:
                sc_cc = self.store.get_canonical_by_id(sc["canonical_id"])
                sc_key = (
                    sc_cc["normalized_key"]
                    if sc_cc
                    else normalize_concept_key(sc["preferred_name"])
                )
                if self.store.has_negative_constraint(norm_key, sc_key):
                    incompatible_senses.append(sc)
                    continue
                if bare_acronym:
                    compatible_senses.append(sc)
                else:
                    names_to_check = [sc["preferred_name"]] + (
                        sc_cc.get("aliases", []) if sc_cc else []
                    )
                    if any(
                        are_expanded_names_compatible(base_name, n)[0]
                        for n in names_to_check
                    ):
                        compatible_senses.append(sc)
                    else:
                        incompatible_senses.append(sc)

            if not bare_acronym and not compatible_senses and incompatible_senses:
                if acronym:
                    for inc in incompatible_senses[:2]:
                        inc_key = normalize_concept_key(inc["preferred_name"])
                        if inc_key and inc_key != norm_key:
                            self.store.add_identity_constraint(
                                constraint_type="INCOMPATIBLE_SENSE",
                                entity_a_key=norm_key,
                                entity_b_key=inc_key,
                                entity_a_label=raw,
                                entity_b_label=inc["preferred_name"],
                                shared_acronym=acronym,
                                rationale=f"Auto-separated incompatible expanded names sharing acronym '{acronym}'.",
                            )
                sense_candidates = []

            elif compatible_senses:
                best_sense, best_score, second_score = self._score_senses(
                    compatible_senses, full_ctx, inferred_discs
                )
                multi_ok = (
                    len(compatible_senses) > 1
                    and best_score >= 2.5
                    and (best_score - second_score) >= 1.2
                )
                single_ok = len(compatible_senses) == 1 and (
                    not bare_acronym or best_score >= 2.2
                )
                if best_sense is not None and (multi_ok or single_ok):
                    cid = best_sense["canonical_id"]
                    cc_existing = self.store.get_canonical_by_id(cid)
                    self.store.upsert_canonical_concept(
                        {
                            "canonical_id": cid,
                            "preferred_name": best_sense["preferred_name"],
                            "normalized_key": cc_existing["normalized_key"]
                            if cc_existing
                            else norm_key,
                            "aliases": [raw],
                            "acronym_expansions": [f"{acronym}: {base_name}"]
                            if acronym
                            else [],
                            "disciplines": [best_sense["discipline"]] + inferred_discs,
                            "supporting_papers": [paper_hash] if paper_hash else [],
                            "source_entities": [raw],
                        }
                    )
                    self.store.upsert_concept_assignment(
                        {
                            "source_concept_name": raw,
                            "normalized_source_name": norm_key,
                            "canonical_id": cid,
                            "sense_id": best_sense["sense_id"],
                            "relation_type": "INSTANCE_OF",
                            "confidence": round(min(0.95, 0.65 + 0.06 * best_score), 3),
                            "match_method": "context_disambiguated_sense",
                            "evidence_papers": [paper_hash] if paper_hash else [],
                            "creation_method": "semantic_candidate",
                            "verification_status": "verified_conditional",
                        }
                    )
                    return ResolutionOutcome(
                        status="resolved_disambiguated",
                        canonical_id=cid,
                        sense_id=best_sense["sense_id"],
                        relation_type="INSTANCE_OF",
                        confidence=round(min(0.95, 0.65 + 0.06 * best_score), 3),
                        match_method="context_disambiguated_sense",
                        candidate_senses=compatible_senses,
                    )

                for sc in compatible_senses[:4]:
                    self.store.upsert_concept_assignment(
                        {
                            "source_concept_name": raw,
                            "normalized_source_name": norm_key,
                            "canonical_id": sc["canonical_id"],
                            "sense_id": sc["sense_id"],
                            "relation_type": "HAS_SENSE",
                            "confidence": 0.45,
                            "match_method": "ambiguous_sense_candidate",
                            "evidence_papers": [paper_hash] if paper_hash else [],
                            "creation_method": "semantic_candidate",
                            "verification_status": "candidate_available",
                        }
                    )
                return ResolutionOutcome(
                    status="ambiguous_multiple_senses",
                    relation_type="HAS_SENSE",
                    confidence=0.45,
                    match_method="ambiguous_sense_candidate",
                    candidate_senses=compatible_senses,
                )

        # 2. Exact normalized key lookup (bounded indexed lookup)
        exact_matches = self.store.get_canonical_by_key(norm_key)
        if exact_matches:
            # Check domain/definition compatibility to prevent accidental polysemy absorption
            best_cc, compat_score, incompatible = self._pick_compatible_canonical(
                exact_matches,
                definition=definition,
                inferred_discs=inferred_discs,
                full_ctx=full_ctx,
            )
            if best_cc is not None and not incompatible:
                cid = best_cc["canonical_id"]
                rel = (
                    "ALIAS_OF"
                    if raw.lower() != best_cc["preferred_name"].lower()
                    else "INSTANCE_OF"
                )
                self.store.upsert_canonical_concept(
                    {
                        "canonical_id": cid,
                        "preferred_name": best_cc["preferred_name"],
                        "normalized_key": norm_key,
                        "aliases": [raw],
                        "acronym_expansions": [f"{acronym}: {base_name}"]
                        if acronym
                        else [],
                        "disciplines": inferred_discs,
                        "definition": definition,
                        "supporting_papers": [paper_hash] if paper_hash else [],
                        "source_entities": [raw],
                    }
                )
                self.store.upsert_concept_assignment(
                    {
                        "source_concept_name": raw,
                        "normalized_source_name": norm_key,
                        "canonical_id": cid,
                        "relation_type": rel,
                        "confidence": round(min(0.95, 0.78 + 0.15 * compat_score), 3),
                        "match_method": "normalized_exact_compatible",
                        "evidence_papers": [paper_hash] if paper_hash else [],
                        "creation_method": "semantic_candidate",
                        "verification_status": "verified_conditional",
                    }
                )
                return ResolutionOutcome(
                    status="resolved_exact",
                    canonical_id=cid,
                    relation_type=rel,
                    confidence=round(min(0.95, 0.78 + 0.15 * compat_score), 3),
                    match_method="normalized_exact_compatible",
                )

            # Same normalized string, incompatible domain! Create distinct sense + canonical concept!
            disc_tag = inferred_discs[0] if inferred_discs else "general"
            new_cid = stable_id("cc", f"{norm_key}::{disc_tag}")
            self.store.upsert_canonical_concept(
                {
                    "canonical_id": new_cid,
                    "preferred_name": f"{base_name} ({disc_tag.replace('_', ' ')})",
                    "normalized_key": norm_key,
                    "aliases": [raw],
                    "acronym_expansions": [f"{acronym}: {base_name}"]
                    if acronym
                    else [],
                    "disciplines": inferred_discs or [disc_tag],
                    "definition": definition,
                    "supporting_papers": [paper_hash] if paper_hash else [],
                    "source_entities": [raw],
                    "ambiguity_score": 0.6,
                    "verification_status": "candidate_available",
                }
            )
            # Register senses for both old and new canonicals so future lookups surface ambiguity
            for cc in (
                exact_matches[0],
                {
                    "canonical_id": new_cid,
                    "preferred_name": base_name,
                    "disciplines": [disc_tag],
                    "definition": definition,
                },
            ):
                self.store.upsert_concept_sense(
                    {
                        "term": base_name,
                        "normalized_term": norm_key,
                        "canonical_id": cc["canonical_id"],
                        "discipline": (cc.get("disciplines") or ["general"])[0],
                        "mechanism_summary": (cc.get("definition") or "")[:300],
                        "supporting_papers": [paper_hash] if paper_hash else [],
                    }
                )
            self.store.upsert_concept_assignment(
                {
                    "source_concept_name": raw,
                    "normalized_source_name": norm_key,
                    "canonical_id": new_cid,
                    "relation_type": "INSTANCE_OF",
                    "confidence": 0.72,
                    "match_method": "domain_split_new_sense",
                    "evidence_papers": [paper_hash] if paper_hash else [],
                    "creation_method": "semantic_candidate",
                    "verification_status": "candidate_available",
                }
            )
            return ResolutionOutcome(
                status="resolved_disambiguated",
                canonical_id=new_cid,
                relation_type="INSTANCE_OF",
                confidence=0.72,
                match_method="domain_split_new_sense",
            )

        # 3. Bounded candidate search for near-variants (morphological/alias variants)
        candidates = self.store.search_canonical_concepts(base_name, limit=8)
        for cand in candidates:
            if self.store.has_negative_constraint(norm_key, cand["normalized_key"]):
                continue

            names_to_check = [cand["preferred_name"]] + list(cand.get("aliases", []))
            compat_ok, compat_sim, compat_reason = False, 0.0, ""
            for n in names_to_check:
                ok, sim, rsn = are_expanded_names_compatible(base_name, n)
                if ok and sim > compat_sim:
                    compat_ok, compat_sim, compat_reason = True, sim, rsn

            if compat_ok:
                cand_discs = set(cand.get("disciplines") or [])
                in_discs = set(inferred_discs)
                def_sim = _token_jaccard(definition, cand.get("definition", ""))
                if (
                    cand_discs
                    and in_discs
                    and not (cand_discs & in_discs)
                    and def_sim < 0.12
                ):
                    continue
                cid = cand["canonical_id"]
                self.store.upsert_canonical_concept(
                    {
                        "canonical_id": cid,
                        "preferred_name": cand["preferred_name"],
                        "normalized_key": cand["normalized_key"],
                        "aliases": [raw],
                        "acronym_expansions": [f"{acronym}: {base_name}"]
                        if acronym
                        else [],
                        "disciplines": inferred_discs,
                        "supporting_papers": [paper_hash] if paper_hash else [],
                        "source_entities": [raw],
                    }
                )
                self.store.upsert_concept_assignment(
                    {
                        "source_concept_name": raw,
                        "normalized_source_name": norm_key,
                        "canonical_id": cid,
                        "relation_type": "ALIAS_OF",
                        "confidence": round(min(0.94, compat_sim), 3),
                        "match_method": f"compatible_{compat_reason}",
                        "evidence_papers": [paper_hash] if paper_hash else [],
                        "creation_method": "semantic_candidate",
                        "verification_status": "verified_conditional",
                    }
                )
                return ResolutionOutcome(
                    status="resolved_exact",
                    canonical_id=cid,
                    relation_type="ALIAS_OF",
                    confidence=round(min(0.94, compat_sim), 3),
                    match_method=f"compatible_{compat_reason}",
                )

            # Check strong similarity WITHOUT auto-merging -> CANDIDATE_SAME_AS!
            name_sim = _token_jaccard(base_name, cand["preferred_name"])
            def_sim = _token_jaccard(definition, cand.get("definition", ""))
            disc_ok = (
                not inferred_discs
                or not cand.get("disciplines")
                or bool(set(inferred_discs) & set(cand["disciplines"]))
            )
            if disc_ok and (name_sim >= 0.65 or (name_sim >= 0.45 and def_sim >= 0.35)):
                # Optional bounded LLM adjudication if explicitly enabled
                adjudicated_same = False
                if self.config.llm_enabled:
                    adjudicated_same = self._llm_adjudicate_same(raw, definition, cand)

                # Even LLM adjudication creates an LLM-proposed candidate, NOT irreversible verified merge
                cid = cand["canonical_id"]
                self.store.upsert_concept_assignment(
                    {
                        "source_concept_name": raw,
                        "normalized_source_name": norm_key,
                        "canonical_id": cid,
                        "relation_type": "CANDIDATE_SAME_AS",
                        "confidence": round(max(name_sim, def_sim), 3),
                        "match_method": "llm_adjudicated_candidate"
                        if adjudicated_same
                        else "lexical_definition_candidate",
                        "evidence_papers": [paper_hash] if paper_hash else [],
                        "creation_method": "llm_proposed"
                        if adjudicated_same
                        else "semantic_candidate",
                        "verification_status": "candidate_available",
                    }
                )
                # Also create its own canonical concept so nothing is merged prematurely
                own_cid = stable_id("cc", norm_key)
                self.store.upsert_canonical_concept(
                    {
                        "canonical_id": own_cid,
                        "preferred_name": base_name
                        if not acronym
                        else f"{base_name} ({acronym})",
                        "normalized_key": norm_key,
                        "aliases": [raw],
                        "acronym_expansions": [f"{acronym}: {base_name}"]
                        if acronym
                        else [],
                        "disciplines": inferred_discs,
                        "definition": definition,
                        "supporting_papers": [paper_hash] if paper_hash else [],
                        "source_entities": [raw],
                        "verification_status": "candidate_available",
                    }
                )
                self.store.upsert_concept_assignment(
                    {
                        "source_concept_name": raw,
                        "normalized_source_name": norm_key,
                        "canonical_id": own_cid,
                        "relation_type": "INSTANCE_OF",
                        "confidence": 0.9,
                        "match_method": "self_canonical_preserved",
                        "evidence_papers": [paper_hash] if paper_hash else [],
                        "creation_method": "semantic_candidate",
                        "verification_status": "candidate_available",
                    }
                )
                return ResolutionOutcome(
                    status="candidate_similar",
                    canonical_id=own_cid,
                    relation_type="CANDIDATE_SAME_AS",
                    confidence=round(max(name_sim, def_sim), 3),
                    match_method="lexical_definition_candidate",
                )

        # 4. Create new canonical concept record
        new_cid = stable_id("cc", norm_key)
        pref_name = base_name if not acronym else f"{base_name} ({acronym})"
        self.store.upsert_canonical_concept(
            {
                "canonical_id": new_cid,
                "preferred_name": pref_name,
                "normalized_key": norm_key,
                "aliases": [raw],
                "acronym_expansions": [f"{acronym}: {base_name}"] if acronym else [],
                "disciplines": inferred_discs,
                "definition": definition,
                "supporting_papers": [paper_hash] if paper_hash else [],
                "source_entities": [raw],
                "verification_status": "candidate_available",
                "processing_state": "candidate_available",
            }
        )
        self.store.upsert_concept_assignment(
            {
                "source_concept_name": raw,
                "normalized_source_name": norm_key,
                "canonical_id": new_cid,
                "relation_type": "INSTANCE_OF",
                "confidence": 0.9,
                "match_method": "new_canonical_created",
                "evidence_papers": [paper_hash] if paper_hash else [],
                "creation_method": "semantic_candidate",
                "verification_status": "candidate_available",
            }
        )
        # If this concept has an acronym like "Foo Bar Baz (FBB)", also index the acronym sense!
        if acronym and len(acronym) >= 2:
            initials = compute_initials(base_name)
            if initials.startswith(acronym[0].upper()) or len(acronym) <= 6:
                self.store.upsert_concept_sense(
                    {
                        "term": acronym,
                        "normalized_term": acronym.lower(),
                        "canonical_id": new_cid,
                        "discipline": inferred_discs[0]
                        if inferred_discs
                        else "general",
                        "mechanism_summary": definition[:280],
                        "related_terms": informative_tokens(base_name)[:8],
                        "disambiguation_clues": informative_tokens(
                            base_name + " " + definition
                        )[:10],
                        "supporting_papers": [paper_hash] if paper_hash else [],
                    }
                )
        return ResolutionOutcome(
            status="new_canonical",
            canonical_id=new_cid,
            relation_type="INSTANCE_OF",
            confidence=0.9,
            match_method="new_canonical_created",
        )

    def resolve_query_term(self, term: str, *, context: str = "") -> dict[str, Any]:
        """Read-friendly concept resolution for PGIS `resolve_concept` tool.

        Returns multiple candidate senses whenever a term is ambiguous rather
        than silently collapsing to a broad high-degree hub.
        """
        raw = unicode_clean(term)
        noisy, reason = is_lexical_noise(raw)
        base_name, acronym = extract_base_and_acronym(raw)
        norm_key = normalize_concept_key(raw)

        senses = self._find_matching_senses(raw, base_name, acronym, norm_key)
        inferred_discs = infer_disciplines(f"{raw} {context}") if context else []

        if senses:
            ranked_senses = []
            for s in senses:
                score = self._score_single_sense(s, f"{raw} {context}", inferred_discs)
                ranked_senses.append((score, s))
            ranked_senses.sort(key=lambda x: x[0], reverse=True)
            ambiguous = len(ranked_senses) > 1 and (
                not context or (ranked_senses[0][0] - ranked_senses[1][0]) < 1.5
            )
            return {
                "query": raw,
                "normalized_key": norm_key,
                "is_lexical_noise": noisy,
                "noise_reason": reason or None,
                "ambiguous": ambiguous,
                "resolution_status": "ambiguous_multiple_senses"
                if ambiguous
                else "disambiguated",
                "senses": [
                    {
                        **s,
                        "context_match_score": round(sc, 3),
                    }
                    for sc, s in ranked_senses
                ],
                "canonical_matches": self.store.search_canonical_concepts(
                    base_name, limit=6
                ),
                "note": (
                    "Multiple distinct scientific senses exist for this term; inspect discipline, "
                    "mechanism_summary, and governing_assumptions rather than conflating senses."
                    if ambiguous
                    else "Disambiguated using supplied context or unique sense match."
                ),
            }

        canonicals = self.store.search_canonical_concepts(base_name or raw, limit=8)
        assignments = self.store.get_assignments_for_source(raw)
        return {
            "query": raw,
            "normalized_key": norm_key,
            "is_lexical_noise": noisy,
            "noise_reason": reason or None,
            "ambiguous": len(canonicals) > 1
            and canonicals[0]["normalized_key"] != norm_key,
            "resolution_status": "resolved_canonical"
            if canonicals
            else "unresolved_in_consolidation_layer",
            "senses": [],
            "canonical_matches": canonicals,
            "source_assignments": assignments,
        }

    def _find_matching_senses(
        self,
        raw: str,
        base_name: str,
        acronym: str | None,
        norm_key: str,
        *,
        bare_acronym: bool = False,
    ) -> list[dict[str, Any]]:
        seen_ids: set[str] = set()
        found: list[dict[str, Any]] = []

        def _add(items: list[dict[str, Any]]) -> None:
            for item in items:
                if item["sense_id"] not in seen_ids:
                    seen_ids.add(item["sense_id"])
                    found.append(item)

        for probe in filter(
            None, {raw.lower(), base_name.lower(), norm_key, (acronym or "").lower()}
        ):
            _add(self.store.get_senses_for_term(probe))

        if not found and (bare_acronym or len(norm_key.split()) <= 3):
            toks = re.findall(r"[A-Za-z0-9]+", raw.lower())
            for tok in toks:
                if tok in (
                    "diffusion",
                    "consolidation",
                    "replay",
                    "lba",
                    "bnn",
                    "rl",
                    "rm",
                    "inr",
                ):
                    _add(self.store.get_senses_for_term(tok))
        return found

    def _score_single_sense(
        self, sense: dict[str, Any], full_ctx: str, inferred_discs: list[str]
    ) -> float:
        low = full_ctx.lower()
        score = 0.0
        pref_low = sense.get("preferred_name", "").lower()
        if pref_low and pref_low in low:
            score += 4.0
        for clue in sense.get("disambiguation_clues", []):
            if clue.lower() in low:
                score += 1.2
        for rt in sense.get("related_terms", []):
            if rt.lower() in low:
                score += 0.8
        if sense.get("discipline") and sense["discipline"] in inferred_discs:
            score += 1.5
        return score

    def _score_senses(
        self, senses: list[dict[str, Any]], full_ctx: str, inferred_discs: list[str]
    ) -> tuple[dict[str, Any] | None, float, float]:
        scored = [
            (self._score_single_sense(s, full_ctx, inferred_discs), s) for s in senses
        ]
        scored.sort(key=lambda x: x[0], reverse=True)
        if not scored:
            return None, 0.0, 0.0
        best_score, best_sense = scored[0]
        second_score = scored[1][0] if len(scored) > 1 else 0.0
        return best_sense, best_score, second_score

    def _pick_compatible_canonical(
        self,
        matches: list[dict[str, Any]],
        *,
        definition: str,
        inferred_discs: list[str],
        full_ctx: str,
    ) -> tuple[dict[str, Any] | None, float, bool]:
        best_cc = None
        best_score = -1.0
        for cc in matches:
            cc_discs = set(cc.get("disciplines") or [])
            in_discs = set(inferred_discs)
            def_sim = _token_jaccard(definition, cc.get("definition") or "")
            # Hard guard: mutually exclusive disciplines with near-zero definition overlap
            if cc_discs and in_discs and not (cc_discs & in_discs) and def_sim < 0.12:
                continue
            score = def_sim + (0.4 if (cc_discs & in_discs) else 0.0)
            if score > best_score:
                best_score = score
                best_cc = cc
        if best_cc is None:
            return None, 0.0, True
        return best_cc, max(0.0, best_score), False

    def _llm_adjudicate_same(
        self, source_name: str, source_def: str, candidate: dict[str, Any]
    ) -> bool:
        """Optional bounded local/LAN Ollama adjudication (strictly off by default)."""
        ctrl = self.store.get_control()
        if (
            int(ctrl.get("llm_calls_last_hour", 0))
            >= self.config.llm_max_calls_per_hour
        ):
            return False
        prompt = (
            "Determine if these two scientific concepts denote the SAME canonical scientific entity "
            '(not merely similar or related). Reply ONLY with JSON: {"same_entity": true|false}.\n'
            f"Concept A: {source_name} — {source_def[:300]}\n"
            f"Concept B: {candidate['preferred_name']} — {(candidate.get('definition') or '')[:300]}\n"
        )
        try:
            r = httpx.post(
                f"{self.config.ollama_url}/api/generate",
                json={
                    "model": self.config.ollama_model,
                    "prompt": prompt,
                    "stream": False,
                    "options": {"temperature": 0.0, "num_predict": 40},
                },
                timeout=self.config.llm_timeout_s,
            )
            r.raise_for_status()
            txt = r.json().get("response", "")
            self.store.update_control(
                llm_calls_total=int(ctrl.get("llm_calls_total", 0)) + 1,
                llm_calls_last_hour=int(ctrl.get("llm_calls_last_hour", 0)) + 1,
            )
            m = re.search(r"\{.*?\}", txt, re.DOTALL)
            if m:
                parsed = json.loads(m.group(0))
                return bool(parsed.get("same_entity", False))
        except Exception as exc:
            logger.debug("Optional LLM adjudication skipped: %s", exc)
        return False
