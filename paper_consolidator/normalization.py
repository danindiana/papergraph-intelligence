"""Lexical normalization, noise suppression, and acronym extraction utilities.

Addresses:
- Empty-string and single-character variable super-hubs ('', 'e', 'T', 'N', ...)
- Short substring-collision super-hubs ('TIO', 'ENT', 'TIN', 'INT', 'PRE', ...)
- Plural/case/Unicode/parenthetical acronym variants ('Binarized Neural Network'
  vs 'Binarized Neural Network (BNN)' vs 'Binarized Neural Networks')
- Preservation of meaningful short scientific identifiers (KL, EM, RL, BNN, LBA, ...)
"""

from __future__ import annotations

import re
import unicodedata

# Mathematical symbol names that appear in parentheses as variable notation (NOT acronyms!)
MATH_SYMBOL_NAMES: frozenset[str] = frozenset(
    {
        "alpha",
        "beta",
        "gamma",
        "delta",
        "epsilon",
        "varepsilon",
        "zeta",
        "eta",
        "theta",
        "vartheta",
        "iota",
        "kappa",
        "lambda",
        "mu",
        "nu",
        "xi",
        "omicron",
        "pi",
        "rho",
        "varrho",
        "sigma",
        "varsigma",
        "tau",
        "upsilon",
        "phi",
        "varphi",
        "chi",
        "psi",
        "omega",
        "nabla",
        "partial",
        "infty",
        "eps",
        "lam",
        "var",
    }
)

# Meaningful short scientific/mathematical acronyms & operators to preserve
SHORT_SCIENTIFIC_WHITELIST: frozenset[str] = frozenset(
    {
        "AI",
        "ML",
        "DL",
        "RL",
        "SL",
        "UL",
        "KL",
        "JS",
        "EM",
        "VI",
        "ELBO",
        "NN",
        "BN",
        "LN",
        "CN",
        "GN",
        "CNN",
        "RNN",
        "GNN",
        "MLP",
        "BNN",
        "SNN",
        "PINN",
        "VAE",
        "GAN",
        "LLM",
        "VLM",
        "MDP",
        "POMDP",
        "SGD",
        "LBFGS",
        "BFGS",
        "ADAM",
        "DDM",
        "LBA",
        "SDE",
        "ODE",
        "PDE",
        "SVD",
        "PCA",
        "ICA",
        "NMF",
        "FFT",
        "DFT",
        "MCMC",
        "HMC",
        "NUTS",
        "SMC",
        "GP",
        "RKHS",
        "SVM",
        "KNN",
        "LDA",
        "QDA",
        "LP",
        "QP",
        "SDP",
        "MILP",
        "MIP",
        "SAT",
        "SMT",
        "CSP",
        "NP",
        "PSPACE",
        "QR",
        "LU",
        "EVD",
        "Cholesky",
        "DCT",
        "DWT",
        "FIR",
        "IIR",
        "PID",
        "LQR",
        "MPC",
        "DNA",
        "RNA",
        "ATP",
        "EEG",
        "fMRI",
        "MEG",
        "LTP",
        "LTD",
        "STDP",
        "CPU",
        "GPU",
        "TPU",
        "DRAM",
        "SRAM",
        "NVM",
        "SSD",
        "HDD",
        "NVMe",
        "ZNS",
        "TLS",
        "SSL",
        "AES",
        "RSA",
        "ECC",
        "LWE",
        "RLWE",
        "FHE",
        "ZKP",
        "OAuth",
        "PAC",
        "VC",
        "MAP",
        "MLE",
        "MI",
        "SNR",
        "MSE",
        "MAE",
        "RMSE",
        "AUC",
        "ROC",
        "KV",
        "MoE",
        "LoRA",
        "RAG",
        "CoT",
        "DPO",
        "PPO",
        "GRPO",
        "RLHF",
        "STE",
        "QAT",
        "PTQ",
    }
)

# High-frequency lexical substring-collision traps and overly generic concept hubs
LEXICAL_NOISE_HUBS: frozenset[str] = frozenset(
    {
        "",
        "tio",
        "ent",
        "tin",
        "int",
        "pre",
        "ain",
        "mod",
        "sta",
        "ini",
        "nal",
        "ion",
        "ing",
        "ate",
        "ter",
        "pro",
        "con",
        "res",
        "set",
        "map",
        "end",
        "all",
        "one",
        "two",
        "use",
        "new",
        "old",
        "key",
        "val",
        "var",
        "num",
        "max",
        "min",
        "sum",
        "avg",
        "std",
        "err",
        "out",
        "inp",
        "arg",
        "ret",
        "def",
        "ref",
        "fig",
        "tab",
        "sec",
        "eq",
        "eqn",
        "alg",
        "thm",
        "lem",
        "cor",
        "prop",
        "ex",
        "eg",
        "neural network operations",
        "model",
        "models",
        "method",
        "methods",
        "system",
        "systems",
        "data",
        "dataset",
        "datasets",
        "algorithm",
        "algorithms",
        "network",
        "networks",
        "layer",
        "layers",
        "function",
        "functions",
        "parameter",
        "parameters",
        "weight",
        "weights",
        "input",
        "output",
        "state",
        "value",
        "values",
        "vector",
        "matrix",
        "tensor",
        "space",
        "time",
        "error",
        "loss",
        "cost",
        "score",
        "rate",
        "size",
        "step",
        "node",
        "edge",
        "graph",
        "tree",
        "path",
        "list",
        "array",
        "table",
        "frame",
        "block",
        "field",
        "point",
        "result",
        "results",
        "paper",
        "study",
        "approach",
        "framework",
        "architecture",
        "performance",
        "throughput",
        "latency",
        "accuracy",
        "efficiency",
        "training",
        "testing",
        "evaluation",
        "experiment",
        "experiments",
        "analysis",
        "process",
        "operation",
        "operations",
        "component",
        "module",
        "feature",
        "features",
        "representation",
        "information",
        "knowledge",
        "learning",
        "optimization",
    }
)

_PARENS_ACRONYM_RE = re.compile(
    r"^(?P<base>.+?)\s*\(\s*(?P<acr>[A-Za-z0-9][A-Za-z0-9\-/+]{1,14})\s*\)\s*$"
)
_LATEX_DECORATION_RE = re.compile(r"\$[^$]{1,24}\$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*")
_UPPER_ACRONYM_RE = re.compile(r"^[A-Z][A-Z0-9\-]{1,10}$")

_STOPWORDS = frozenset(
    {
        "the",
        "of",
        "and",
        "in",
        "to",
        "a",
        "an",
        "for",
        "with",
        "on",
        "by",
        "at",
        "from",
        "as",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "this",
        "that",
        "these",
        "those",
        "it",
        "its",
        "or",
        "vs",
        "via",
        "using",
        "based",
        "over",
        "under",
        "between",
        "into",
        "through",
        "about",
    }
)


def unicode_clean(text: str) -> str:
    """NFKC normalize and collapse whitespace/dashes."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", text)
    s = s.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def strip_latex_decorations(name: str) -> str:
    """Remove trailing inline LaTeX symbol tags like 'Memory Enhancement ($ME$)'."""
    s = unicode_clean(name)
    # Remove parenthetical LaTeX math tags like ($ME$) or (M_t)
    s = re.sub(r"\s*\(\s*\$[^$]{1,24}\$\s*\)\s*$", "", s)
    s = _LATEX_DECORATION_RE.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


def extract_base_and_acronym(name: str) -> tuple[str, str | None]:
    """Split 'Binarized Neural Network (BNN)' -> ('Binarized Neural Network', 'BNN').

    Never treats Greek letter names or mathematical variable symbols like (beta),
    (Phi), (theta), (rho), (kappa), (x_t) as scientific acronyms.
    """
    cleaned = strip_latex_decorations(name)
    m = _PARENS_ACRONYM_RE.match(cleaned)
    if m:
        base = m.group("base").strip()
        acr = m.group("acr").strip()
        acr_low = acr.lower()
        # Reject Greek/math variable symbols in parentheses (strip them from base, return None acronym)
        if acr_low in MATH_SYMBOL_NAMES or re.match(r"^[a-zA-Z]_[a-zA-Z0-9]+$", acr):
            return base, None
        # Only accept true acronyms: at least 2 chars, predominantly uppercase or alphanumeric abbreviation,
        # and not a single lowercase word or variable symbol
        if (
            len(base) >= 4
            and len(acr) >= 2
            and not acr.islower()
            and sum(1 for ch in acr if ch.isupper()) >= 2
        ):
            return base, acr
    return cleaned, None


def are_expanded_names_compatible(name_a: str, name_b: str) -> tuple[bool, float, str]:
    """Conservative scientific compatibility check between two expanded concept names.

    Returns (compatible, similarity, reason).
    - Accepts exact normalized match (e.g. 'Binarized Neural Network' vs 'Binarized Neural Networks')
    - Accepts close morphological/stem variants (e.g. 'Spike Neural Network' vs 'Spiking Neural Network',
      'Binarized Neural Network' vs 'Binary Neural Network')
    - Strictly REJECTS unrelated expansions sharing an acronym ('Reinforcement Learning' vs
      'Responsiveness Level', 'Reward Model' vs 'Risk Management Action',
      'Implicit Neural Representation' vs 'Incremental Noise Ratio') or subset specialization
      ('Softmax Policy Mirror Ascent' vs 'Softmax Distribution').
    """
    key_a = normalize_concept_key(name_a)
    key_b = normalize_concept_key(name_b)
    if not key_a or not key_b:
        return False, 0.0, "empty_key"
    if key_a == key_b:
        return True, 1.0, "normalized_exact"

    toks_a = [t for t in key_a.split() if t not in _STOPWORDS]
    toks_b = [t for t in key_b.split() if t not in _STOPWORDS]
    if not toks_a or not toks_b:
        return False, 0.0, "no_informative_tokens"

    # Reordered exact token set (e.g. 'Implicit Neural Representation' vs 'Neural Implicit Representation')
    if set(toks_a) == set(toks_b):
        return True, 0.95, "token_permutation_exact"

    # Morphological root matching for same-length multi-word phrases
    # (e.g., 'spike neural network' <-> 'spiking neural network', 'binarized neural network' <-> 'binary neural network')
    def _stem_root(tok: str) -> str:
        for suf in (
            "ization",
            "ising",
            "izing",
            "ized",
            "ised",
            "ing",
            "ed",
            "ary",
            "al",
            "ic",
        ):
            if len(tok) > len(suf) + 2 and tok.endswith(suf):
                return tok[: -len(suf)]
        return tok

    if len(toks_a) == len(toks_b) and len(toks_a) >= 2:
        roots_a = [_stem_root(t) for t in toks_a]
        roots_b = [_stem_root(t) for t in toks_b]
        if roots_a == roots_b:
            return True, 0.92, "morphological_variant"
        # Allow minor prefix match (e.g. spik[e] vs spik[ing], binar[ized] vs binar[y]) on at most 1 token
        # when all other tokens match identically
        exact_pos = sum(1 for a, b in zip(toks_a, toks_b) if a == b)
        if exact_pos == len(toks_a) - 1:
            for a, b in zip(toks_a, toks_b):
                if a != b:
                    common = 0
                    for ca, cb in zip(a, b):
                        if ca == cb:
                            common += 1
                        else:
                            break
                    if common >= 4 and common / max(len(a), len(b)) >= 0.55:
                        return True, 0.9, "prefix_morphological_variant"

    # Compute Jaccard strictly for reporting incompatibility (never auto-merge!)
    set_a, set_b = set(toks_a), set(toks_b)
    jacc = len(set_a & set_b) / float(len(set_a | set_b))
    return False, round(jacc, 3), "incompatible_expanded_names"


def is_pure_acronym(name: str) -> bool:
    s = unicode_clean(name)
    return bool(_UPPER_ACRONYM_RE.match(s))


def compute_initials(phrase: str) -> str:
    """Compute initials for acronym compatibility checks (e.g., 'Binarized Neural Network' -> 'BNN')."""
    tokens = [t for t in _TOKEN_RE.findall(phrase) if t.lower() not in _STOPWORDS]
    return "".join(t[0].upper() for t in tokens if t)


def singularize_token(token: str) -> str:
    """Conservative singularization for concept names (networks -> network, matrices -> matrix)."""
    if len(token) <= 3:
        return token
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if (
        token.endswith("ices")
        and len(token) > 5
        and token in ("matrices", "indices", "vertices")
    ):
        return token[:-4] + "ix" if token != "vertices" else "vertex"
    if (
        token.endswith("ses")
        and len(token) > 5
        and (token.endswith(("processes", "losses", "classes")))
    ):
        return token[:-2]
    if token.endswith("s") and not token.endswith(("ss", "us", "is", "as", "os")):
        return token[:-1]
    return token


def normalize_concept_key(name: str) -> str:
    """Produce a stable canonical lookup key for inexpensive candidate generation.

    'Binarized Neural Network (BNN)' -> 'binarized neural network'
    'Binarized Neural Networks'      -> 'binarized neural network'
    'Drift–Diffusion Model'          -> 'drift diffusion model'
    """
    base, _ = extract_base_and_acronym(name)
    low = base.lower().replace("-", " ").replace("_", " ")
    tokens = [singularize_token(t) for t in _NON_ALNUM_RE.split(low) if t]
    # Remove leading articles
    while tokens and tokens[0] in ("a", "an", "the"):
        tokens.pop(0)
    return " ".join(tokens)


def informative_tokens(text: str) -> list[str]:
    """Extract informative lowercase stemmed-ish tokens for overlap scoring."""
    low = unicode_clean(text).lower()
    out: list[str] = []
    for raw in _NON_ALNUM_RE.split(low):
        if len(raw) < 2 or raw in _STOPWORDS:
            continue
        out.append(singularize_token(raw))
    return out


def is_lexical_noise(name: str, *, degree: int | None = None) -> tuple[bool, str]:
    """Return (True, reason) if a concept name is a lexical noise hub or invalid entity.

    Preserves meaningful short scientific identifiers from SHORT_SCIENTIFIC_WHITELIST.
    """
    raw = unicode_clean(name)
    if not raw:
        return True, "empty_name"
    if len(raw) == 1:
        return True, "single_char_variable"
    if raw in SHORT_SCIENTIFIC_WHITELIST or raw.upper() in SHORT_SCIENTIFIC_WHITELIST:
        # Still guard against extreme substring-collision hubs if degree is huge
        if degree is not None and degree > 15000 and len(raw) <= 3:
            return True, "extreme_short_hub"
        return False, ""
    low = raw.lower()
    if low in LEXICAL_NOISE_HUBS:
        return True, "generic_or_substring_hub"
    if len(raw) == 2 and not raw.isupper():
        return True, "two_char_non_acronym"
    # Pure punctuation or numbers
    if not any(ch.isalpha() for ch in raw):
        return True, "non_alphabetic"
    # Mathematical variable pattern like x_i, W_1, \theta, alpha_k
    if re.match(r"^[\\]?[a-zA-Z](?:_[a-zA-Z0-9{}]+|\^[a-zA-Z0-9{}]+)?$", raw):
        return True, "bare_math_variable"
    if degree is not None and degree > 5000 and len(raw.split()) == 1 and len(raw) <= 5:
        return True, "high_degree_short_hub"
    return False, ""


def is_valid_lexical_match_term(term: str) -> bool:
    """Strict gate for newly generated Neo4j lexical relationships (MENTIONS/REFERS_TO/IMPLEMENTS)."""
    noisy, _ = is_lexical_noise(term)
    if noisy:
        return False
    raw = unicode_clean(term)
    # Require >= 4 chars unless explicitly whitelisted scientific acronym
    return not (
        len(raw) < 4
        and raw not in SHORT_SCIENTIFIC_WHITELIST
        and raw.upper() not in SHORT_SCIENTIFIC_WHITELIST
    )


def word_boundary_contains(haystack: str, needle: str) -> bool:
    """Token/word-boundary aware match replacing naive substring CONTAINS."""
    if not haystack or not needle:
        return False
    raw = unicode_clean(needle)
    if not is_valid_lexical_match_term(raw):
        return False
    flags = 0 if is_pure_acronym(raw) else re.IGNORECASE
    pattern = r"(?<![A-Za-z0-9_])" + re.escape(raw) + r"(?![A-Za-z0-9_])"
    return bool(re.search(pattern, haystack, flags))
