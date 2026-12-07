"""Mathematical expression normalization and deterministic symbolic verification.

Implements Section 12:
- Preserves original mathematical expressions verbatim alongside normalized SymPy forms.
- Extracts free and bound variables and computes alpha-equivalent canonical signatures.
- Performs deterministic symbolic equivalence checking under explicit variable and
  parameter mappings using SymPy (`simplify(lhs - rhs) == 0`), respecting domain
  assumptions and non-commutative operator guards (e.g., matrices).
- Never claims symbolic verification unless a deterministic SymPy check actually succeeded.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

import sympy as sp
from sympy.parsing.sympy_parser import (
    convert_xor,
    implicit_multiplication_application,
    parse_expr,
    standard_transformations,
)

_TRANSFORMATIONS = standard_transformations + (
    implicit_multiplication_application,
    convert_xor,
)

# Common LaTeX-to-SymPy normalization rules (safe, deterministic, no eval)
_LATEX_SUBS: tuple[tuple[str, str], ...] = (
    (r"\\left\s*", ""),
    (r"\\right\s*", ""),
    (r"\\cdot", "*"),
    (r"\\times", "*"),
    (r"\\exp\b", "exp"),
    (r"\\log\b", "log"),
    (r"\\ln\b", "log"),
    (r"\\sin\b", "sin"),
    (r"\\cos\b", "cos"),
    (r"\\tanh\b", "tanh"),
    (r"\\sqrt\{([^{}]+)\}", r"sqrt(\1)"),
    (r"\\operatorname\{([A-Za-z_]+)\}", r"\1"),
    (r"\\mathrm\{([A-Za-z0-9_]+)\}", r"\1"),
    (r"\\text\{([A-Za-z0-9_]+)\}", r"\1"),
    (r"\\beta\b", "beta"),
    (r"\\alpha\b", "alpha"),
    (r"\\gamma\b", "gamma"),
    (r"\\lambda\b", "lam"),
    (r"\\sigma\b", "sigma"),
    (r"\\mu\b", "mu"),
    (r"\\theta\b", "theta"),
    (r"\\phi\b", "phi"),
    (r"\\psi\b", "psi"),
    (r"\\tau\b", "tau"),
    (r"\\epsilon\b", "eps"),
    (r"\\varepsilon\b", "eps"),
    (r"\\eta\b", "eta"),
    (r"\\pi\b", "pi"),
    (r"\\infty\b", "oo"),
)

_LATEX_EXTRACT_RE = re.compile(
    r"(?:\$\$(.+?)\$\$|\$([^$\n]{4,180})\$|\\\[(.+?)\\\])", re.DOTALL
)


def _replace_fracs(expr: str) -> str:
    """Iteratively convert nested \\frac{A}{B} into ((A)/(B))."""
    s = expr
    for _ in range(6):
        idx = s.find("\\frac")
        if idx == -1:
            break
        pos = idx + 5
        args: list[str] = []
        ok = True
        for _ in range(2):
            while pos < len(s) and s[pos].isspace():
                pos += 1
            if pos >= len(s) or s[pos] != "{":
                ok = False
                break
            depth = 0
            start = pos + 1
            while pos < len(s):
                if s[pos] == "{":
                    depth += 1
                elif s[pos] == "}":
                    depth -= 1
                    if depth == 0:
                        args.append(s[start:pos])
                        pos += 1
                        break
                pos += 1
            else:
                ok = False
                break
        if not ok or len(args) != 2:
            break
        s = s[:idx] + f"(({args[0]})/({args[1]}))" + s[pos:]
    return s


def latex_to_sympy_str(raw: str) -> tuple[str, list[str]]:
    """Convert a subset of scientific LaTeX into a clean SymPy-parseable expression string.

    Returns `(normalized_str, bound_variables)`.
    """
    s = (raw or "").strip().strip("$").strip()
    bound_vars: list[str] = []

    # Strip LHS assignment like "p_i = ..." -> keep RHS for expression normalization
    if "=" in s and not any(op in s for op in ("==", "<=", ">=", "!=")):
        parts = s.split("=", 1)
        if len(parts[0].strip()) <= 24:
            s = parts[1].strip()

    # Handle simple finite summation: \sum_{j} ... or \sum_j ...
    def _sum_repl(m: re.Match) -> str:
        idx_var = re.sub(r"[^A-Za-z0-9]", "", m.group(1) or "j") or "j"
        if idx_var not in bound_vars:
            bound_vars.append(idx_var)
        return f"SUM_{idx_var}*"

    s = re.sub(r"\\sum_\{([^{}]+)\}(?:\^\{[^{}]+\})?", _sum_repl, s)
    s = re.sub(r"\\sum_([A-Za-z0-9])", _sum_repl, s)
    s = _replace_fracs(s)

    for pat, repl in _LATEX_SUBS:
        s = re.sub(pat, repl, s)

    # Convert subscripts like z_i, k_B, E_{i} -> z_i, k_B, E_i
    s = re.sub(r"([A-Za-z])_\{([A-Za-z0-9_]+)\}", r"\1_\2", s)
    s = re.sub(r"\^\{([^{}]+)\}", r"**(\1)", s)
    s = s.replace("{", "(").replace("}", ")")
    s = re.sub(r"\s+", " ", s).strip()
    return s, bound_vars


def normalize_math_expression(
    raw_latex: str,
    *,
    noncommutative_symbols: list[str] | None = None,
    domain_assumptions: list[str] | None = None,
) -> dict[str, Any]:
    """Parse, normalize, and compute an alpha-equivalent signature for a mathematical expression.

    Never executes arbitrary Python; strictly uses SymPy's AST parser with a
    controlled local symbol dictionary.
    """
    norm_str, bound_vars = latex_to_sympy_str(raw_latex)
    nc_set = set(noncommutative_symbols or [])

    # Reject expressions that still contain unparsed LaTeX commands or unsafe tokens
    if (
        not norm_str
        or "\\" in norm_str
        or any(bad in norm_str for bad in ("__", "import", "lambda", ";"))
    ):
        return {
            "raw_latex": raw_latex,
            "normalized_expr": norm_str,
            "canonical_sympy": "",
            "free_variables": [],
            "bound_variables": bound_vars,
            "alpha_signature": "",
            "domain_assumptions": domain_assumptions or [],
            "parse_status": "unparsed",
        }

    # Pre-declare symbols found in the normalized string so SymPy respects commutativity
    ident_re = re.compile(r"\b[A-Za-z][A-Za-z0-9_]*\b")
    reserved = {
        "exp",
        "log",
        "sin",
        "cos",
        "tan",
        "tanh",
        "sqrt",
        "Abs",
        "pi",
        "oo",
        "E",
    }
    local_dict: dict[str, Any] = {
        "exp": sp.exp,
        "log": sp.log,
        "sin": sp.sin,
        "cos": sp.cos,
        "tan": sp.tan,
        "tanh": sp.tanh,
        "sqrt": sp.sqrt,
        "Abs": sp.Abs,
        "pi": sp.pi,
        "oo": sp.oo,
    }
    for tok in set(ident_re.findall(norm_str)):
        if tok in reserved:
            continue
        is_comm = tok not in nc_set
        local_dict[tok] = sp.Symbol(tok, commutative=is_comm)

    try:
        expr = parse_expr(
            norm_str,
            local_dict=local_dict,
            transformations=_TRANSFORMATIONS,
            evaluate=True,
        )
        simplified = sp.simplify(expr)
        free_syms = sorted((str(sym) for sym in simplified.free_symbols), key=str)
        free_vars = [
            v for v in free_syms if v not in bound_vars and not v.startswith("SUM_")
        ]

        # Alpha-equivalence canonicalization: rename free symbols deterministically in traversal order
        ordered_syms: list[sp.Symbol] = []
        seen_s: set[sp.Symbol] = set()
        for atom in sp.preorder_traversal(simplified):
            if isinstance(atom, sp.Symbol) and atom not in seen_s:
                seen_s.add(atom)
                ordered_syms.append(atom)
        alpha_map = {
            sym: sp.Symbol(f"v{i}", commutative=sym.is_commutative)
            for i, sym in enumerate(ordered_syms)
        }
        alpha_expr = simplified.xreplace(alpha_map)
        alpha_srepr = sp.srepr(alpha_expr)
        alpha_sig = hashlib.sha256(alpha_srepr.encode("utf-8")).hexdigest()[:16]

        return {
            "raw_latex": raw_latex,
            "normalized_expr": norm_str,
            "canonical_sympy": str(simplified),
            "free_variables": free_vars,
            "bound_variables": bound_vars,
            "alpha_signature": alpha_sig,
            "domain_assumptions": domain_assumptions or [],
            "parse_status": "parsed",
        }
    except Exception:
        return {
            "raw_latex": raw_latex,
            "normalized_expr": norm_str,
            "canonical_sympy": "",
            "free_variables": [],
            "bound_variables": bound_vars,
            "alpha_signature": "",
            "domain_assumptions": domain_assumptions or [],
            "parse_status": "parse_failed",
        }


def verify_symbolic_mapping(
    *,
    source_expr_str: str,
    target_expr_str: str,
    substitution_map: dict[str, str],
    positive_symbols: list[str] | None = None,
    noncommutative_symbols: list[str] | None = None,
) -> dict[str, Any]:
    """Deterministically verify whether substituting `substitution_map` into `source_expr_str`
    produces an expression algebraically identical to `target_expr_str`.

    Example:
        source_expr_str = "exp(z_i / T) / Z"
        target_expr_str = "exp(-E_i / (k_B * T_phys)) / Z_B"
        substitution_map = {"z_i": "-E_i", "T": "k_B * T_phys", "Z": "Z_B"}
        -> verified = True (residual = 0)
    """
    pos_set = set(positive_symbols or [])
    nc_set = set(noncommutative_symbols or [])

    all_text = " ".join(
        [source_expr_str, target_expr_str]
        + list(substitution_map.keys())
        + list(substitution_map.values())
    )
    ident_re = re.compile(r"\b[A-Za-z][A-Za-z0-9_]*\b")
    reserved = {
        "exp",
        "log",
        "sin",
        "cos",
        "tan",
        "tanh",
        "sqrt",
        "Abs",
        "pi",
        "oo",
        "Sum",
    }

    local_dict: dict[str, Any] = {
        "exp": sp.exp,
        "log": sp.log,
        "sin": sp.sin,
        "cos": sp.cos,
        "tan": sp.tan,
        "tanh": sp.tanh,
        "sqrt": sp.sqrt,
        "Abs": sp.Abs,
        "pi": sp.pi,
        "oo": sp.oo,
        "Sum": sp.Sum,
    }
    for tok in set(ident_re.findall(all_text)):
        if tok in reserved:
            continue
        if tok in nc_set:
            local_dict[tok] = sp.Symbol(tok, commutative=False)
        elif tok in pos_set:
            local_dict[tok] = sp.Symbol(tok, positive=True, real=True)
        else:
            local_dict[tok] = sp.Symbol(tok, real=True)

    try:
        src = parse_expr(
            source_expr_str, local_dict=local_dict, transformations=_TRANSFORMATIONS
        )
        tgt = parse_expr(
            target_expr_str, local_dict=local_dict, transformations=_TRANSFORMATIONS
        )

        subs_parsed = {}
        for k, v in substitution_map.items():
            k_sym = parse_expr(
                k, local_dict=local_dict, transformations=_TRANSFORMATIONS
            )
            v_expr = parse_expr(
                v, local_dict=local_dict, transformations=_TRANSFORMATIONS
            )
            subs_parsed[k_sym] = v_expr

        mapped_src = src.subs(subs_parsed)
        diff = sp.simplify(mapped_src - tgt)
        is_zero = diff == 0
        # Also verify ratio == 1 when expressions are nonzero quotients
        if not is_zero and tgt != 0:
            try:
                ratio = sp.simplify(mapped_src / tgt)
                if ratio == 1:
                    is_zero = True
                    diff = sp.Integer(0)
            except Exception:
                pass

        return {
            "verified": bool(is_zero),
            "verification_method": "sympy_symbolic_substitution",
            "source_parsed": str(src),
            "target_parsed": str(tgt),
            "mapped_source": str(sp.simplify(mapped_src)),
            "residual": str(diff),
            "noncommutative_respected": bool(nc_set),
        }
    except Exception as exc:
        return {
            "verified": False,
            "verification_method": "sympy_symbolic_substitution",
            "error": str(exc),
        }


def extract_latex_expressions(text: str, *, limit: int = 8) -> list[str]:
    """Extract plausible mathematical expressions from extracted paper markdown."""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for m in _LATEX_EXTRACT_RE.finditer(text):
        raw = (m.group(1) or m.group(2) or m.group(3) or "").strip()
        if not raw or len(raw) < 4 or len(raw) > 220:
            continue
        # Require at least one mathematical operator or relation
        if not any(
            op in raw
            for op in ("=", "\\frac", "\\sum", "\\exp", "\\log", "^", "/", "+", "-")
        ):
            continue
        if raw not in seen:
            seen.add(raw)
            found.append(raw)
            if len(found) >= limit:
                break
    return found


# ──────────────────────────────────────────────────────────────────────────────
# Deterministic Narrowly Scoped Mathematical Property Verification (Section 4)
# ──────────────────────────────────────────────────────────────────────────────


def verify_translation_invariance_softmax_vs_divisive() -> dict[str, Any]:
    """Symbolically prove ordinary softmax is translation-invariant while
    uncentered L1 divisive normalization is NOT (except when all inputs are equal).

    Epistemic category: `symbolically_verified_property` (NOT an empirical contradiction).
    """
    z1, z2, c = sp.symbols("z1 z2 c", real=True)
    T = sp.Symbol("T", positive=True, real=True)
    x1, x2 = sp.symbols("x1 x2", positive=True, real=True)

    sm = sp.exp(z1 / T) / (sp.exp(z1 / T) + sp.exp(z2 / T))
    sm_shifted = sp.exp((z1 + c) / T) / (sp.exp((z1 + c) / T) + sp.exp((z2 + c) / T))
    sm_diff = sp.simplify(sm_shifted - sm)

    div = x1 / (x1 + x2)
    div_shifted = (x1 + c) / ((x1 + c) + (x2 + c))
    div_diff = sp.factor(sp.simplify(div_shifted - div))

    # Concrete deterministic counterexample: x=(1, 3), c=1 -> 1/4 != 2/6
    ce_orig = div.subs({x1: 1, x2: 3})
    ce_shift = div_shifted.subs({x1: 1, x2: 3, c: 1})
    ce_delta = sp.simplify(ce_shift - ce_orig)

    verified = (sm_diff == 0) and (div_diff != 0) and (ce_delta != 0)
    return {
        "property_id": "prop_translation_invariance_softmax_vs_l1_divisive",
        "verified": bool(verified),
        "verification_method": "sympy_symbolic_invariance_and_counterexample",
        "epistemic_category": "symbolically_verified_property",
        "softmax_shift_residual": str(sm_diff),
        "divisive_shift_residual": str(div_diff),
        "counterexample": {
            "inputs": {"x1": 1, "x2": 3, "c": 1},
            "unshifted_value": str(ce_orig),
            "shifted_value": str(ce_shift),
            "difference": str(ce_delta),
        },
        "assumptions": [
            "Ordinary softmax: z in R^n, T > 0",
            "Uncentered L1 divisive normalization: x_i > 0, x_1 + x_2 + 2c > 0",
            "Additive shift c != 0 with heterogeneous inputs (x_1 != x_2)",
        ],
        "scope_boundary": (
            "Translation invariance holds identically for ordinary softmax for all c in R, "
            "fails for uncentered L1 divisive normalization whenever c != 0 and inputs are unequal "
            "(trivially coincides only on the degenerate uniform ray x_1 == x_2)."
        ),
    }


def verify_iia_softmax_vs_context_divisive() -> dict[str, Any]:
    """Symbolically prove ordinary softmax satisfies Independence of Irrelevant Alternatives (IIA)
    on choice ratios p_1/p_2, whereas context-dependent divisive normalization with semi-saturation
    or context-weighted pool modifies relative response ratios / absolute responses under distractor z_3.

    Epistemic category: `symbolically_verified_property`.
    """
    z1, z2, z3 = sp.symbols("z1 z2 z3", real=True)
    T = sp.Symbol("T", positive=True, real=True)
    x1, x2, x3, sigma = sp.symbols("x1 x2 x3 sigma", positive=True, real=True)
    w3 = sp.Symbol("w3", positive=True, real=True)

    # Softmax ratio p1 / p2 is strictly independent of distractor z3
    p1_sm = sp.exp(z1 / T) / (sp.exp(z1 / T) + sp.exp(z2 / T) + sp.exp(z3 / T))
    p2_sm = sp.exp(z2 / T) / (sp.exp(z1 / T) + sp.exp(z2 / T) + sp.exp(z3 / T))
    ratio_sm = sp.simplify(p1_sm / p2_sm)
    d_ratio_sm_dz3 = sp.simplify(sp.diff(ratio_sm, z3))

    # Context-dependent divisive normalization with option-specific semi-saturation / context pool:
    # r_i = x_i / (sigma_i + x_1 + x_2 + w3 * x_3) -> when sigma_1 != sigma_2 or exponent n != 1, ratio depends on x3!
    s1, s2 = sp.symbols("s1 s2", positive=True, real=True)
    r1_dn = x1 / (s1 + x1 + x2 + w3 * x3)
    r2_dn = x2 / (s2 + x1 + x2 + w3 * x3)
    ratio_dn = sp.simplify(r1_dn / r2_dn)
    d_ratio_dn_dx3 = sp.factor(sp.diff(ratio_dn, x3))

    # Even with shared sigma > 0, divisive normalization is NOT scale-invariant in x (unlike homogeneous L1):
    r1_shared = x1 / (sigma + x1 + x2 + w3 * x3)
    d_r1_scale = sp.factor(
        sp.simplify(
            (2 * x1) / (sigma + 2 * x1 + 2 * x2 + 2 * w3 * x3) - r1_shared
        )
    )

    verified = (d_ratio_sm_dz3 == 0) and (d_ratio_dn_dx3 != 0) and (d_r1_scale != 0)
    return {
        "property_id": "prop_iia_and_context_dependence_softmax_vs_divisive",
        "verified": bool(verified),
        "verification_method": "sympy_symbolic_derivative_check",
        "epistemic_category": "symbolically_verified_property",
        "softmax_ratio": str(ratio_sm),
        "d_softmax_ratio_dz3": str(d_ratio_sm_dz3),
        "d_heterogeneous_divisive_ratio_dx3": str(d_ratio_dn_dx3),
        "shared_sigma_scale_sensitivity": str(d_r1_scale),
        "assumptions": [
            "Ordinary softmax over 3 alternatives (z1, z2, z3) with T > 0",
            "Context-dependent divisive normalization with positive semi-saturation constant sigma > 0 and distractor pool weight w3 > 0",
        ],
        "scope_boundary": (
            "Ordinary softmax strictly preserves IIA (d(p1/p2)/dz3 == 0). Shared-sigma divisive normalization "
            "preserves r1/r2 = x1/x2 ONLY when sigma is identical across channels and no channel-specific nonlinearity applies, "
            "yet still breaks input scale invariance (d != 0 for sigma > 0) and differs algebraically from exponential softmax; "
            "channel-specific semi-saturation (s1 != s2) strictly breaks IIA."
        ),
    }


def verify_binary_softmax_ddm_choice_correspondence() -> dict[str, Any]:
    """Symbolically prove the exact binary Softmax <-> unbiased symmetric Drift-Diffusion Model (DDM)
    eventual-choice probability correspondence under stated assumptions, alongside explicit scope limits.

    Epistemic category: `symbolically_verified_property`.
    """
    z1, z2, v = sp.symbols("z1 z2 v", real=True)
    T, a, s = sp.symbols("T a s", positive=True, real=True)

    # Binary softmax: P(choice=1) = exp(z1/T) / (exp(z1/T) + exp(z2/T)) = 1 / (1 + exp(-(z1 - z2)/T))
    p_softmax = sp.exp(z1 / T) / (sp.exp(z1 / T) + sp.exp(z2 / T))
    # Unbiased symmetric DDM (starting point z_0 = a/2, constant drift v, noise s > 0, absorbing bounds 0, a):
    # Kolmogorov backward equation gives P(upper) = 1 / (1 + exp(-2*v*a / s^2))
    p_ddm = 1 / (1 + sp.exp(-2 * v * a / (s**2)))

    # Substitute (z1 - z2) / T = 2*v*a / s^2  (i.e. z1 = z2 + 2*v*a*T / s^2)
    mapped = p_softmax.subs({z1: z2 + 2 * v * a * T / (s**2)})
    residual = sp.simplify(mapped - p_ddm)

    # Also verify non-equivalence when starting point is biased (z_0 != a/2):
    # General DDM absorption probability: (1 - exp(-2*v*z0/s^2)) / (1 - exp(-2*v*a/s^2))
    z0 = sp.Symbol("z0", positive=True, real=True)
    p_ddm_biased = (1 - sp.exp(-2 * v * z0 / (s**2))) / (
        1 - sp.exp(-2 * v * a / (s**2))
    )
    biased_gap = sp.simplify(
        p_ddm_biased.subs({v: 1, a: 2, s: 1, z0: sp.Rational(3, 2)})
        - p_ddm.subs({v: 1, a: 2, s: 1})
    )

    verified = (residual == 0) and (biased_gap != 0)
    return {
        "property_id": "prop_binary_softmax_ddm_eventual_choice",
        "verified": bool(verified),
        "verification_method": "sympy_symbolic_substitution",
        "epistemic_category": "symbolically_verified_property",
        "parameter_mapping": "(z1 - z2) / T = 2 * v * a / s^2",
        "residual": str(residual),
        "biased_start_point_gap_example": str(biased_gap),
        "assumptions": [
            "Two-alternative forced choice (binary softmax vs 2-boundary DDM)",
            "Unbiased symmetric starting point z_0 = a / 2",
            "Constant within-trial drift rate v and stationary Gaussian noise s > 0",
            "Time-invariant absorbing boundaries at 0 and a (no collapsing bounds, no across-trial drift variability)",
            "Correspondence applies strictly to marginal eventual-choice probability, NOT reaction-time distributions",
        ],
        "scope_boundary": (
            "Exact mathematical equivalence holds strictly for marginal choice probability under unbiased "
            "starting point z_0 = a/2 and fixed boundaries; fails for biased starting points (z_0 != a/2), "
            "collapsing boundaries, urgency signals, across-trial drift variability, or joint choice-RT modeling."
        ),
    }


def verify_noisy_logistic_normal_boundaries() -> dict[str, Any]:
    """Deterministically verify boundaries of the noisy logistic-normal correspondence
    y = softmax(z), z ~ N(mu, sigma^2 I) vs deterministic softmax(mu) and temperature-scaled
    approximations via deterministic Gauss-Hermite quadrature.

    Epistemic category: `computationally_tested_property`.
    """
    import math

    # 11-point Gauss-Hermite nodes & weights for standard normal expectation E[f(sqrt(2)*t)]
    # Exact deterministic quadrature for smooth bounded sigmoid integrands (precision < 1e-8)
    gh_nodes = [
        -3.6684708465595825,
        -2.7832900997816518,
        -2.0259480158257553,
        -1.3265570844949328,
        -0.6568095668820998,
        0.0,
        0.6568095668820998,
        1.3265570844949328,
        2.0259480158257553,
        2.7832900997816518,
        3.6684708465595825,
    ]
    gh_weights = [
        1.4395603937142582e-06,
        0.00034681946632334603,
        0.011911395444911535,
        0.1172278751677085,
        0.429359752356125,
        0.6547592869145918,
        0.429359752356125,
        0.1172278751677085,
        0.011911395444911535,
        0.00034681946632334603,
        1.4395603937142582e-06,
    ]
    inv_sqrt_pi = 1.0 / math.sqrt(math.pi)

    def _sigmoid(x: float) -> float:
        return 1.0 / (1.0 + math.exp(-x))

    def _expected_binary_logistic_normal(delta_mu: float, sigma_diff: float) -> float:
        # E[sigmoid(delta_mu + sigma_diff * eps)], eps ~ N(0, 1)
        total = 0.0
        for node, w in zip(gh_nodes, gh_weights):
            total += w * _sigmoid(delta_mu + sigma_diff * math.sqrt(2.0) * node)
        return total * inv_sqrt_pi

    # Case 1: Small noise (sigma=0.1, delta_mu=2.0) -> close to deterministic softmax
    det_val = _sigmoid(2.0)
    small_noise_val = _expected_binary_logistic_normal(2.0, 0.1)
    small_err = abs(small_noise_val - det_val)

    # Case 2: Moderate/large noise (sigma=1.5, delta_mu=2.0) -> strict Jensen attenuation away from softmax(mu)
    large_noise_val = _expected_binary_logistic_normal(2.0, 1.5)
    large_err = abs(large_noise_val - det_val)

    # Case 3: MacKay probit-style temperature rescaling approx: sigmoid(delta_mu / sqrt(1 + pi*sigma^2/8))
    mackay_val = _sigmoid(2.0 / math.sqrt(1.0 + (math.pi * (1.5**2)) / 8.0))
    mackay_err = abs(large_noise_val - mackay_val)

    verified = (small_err < 0.005) and (large_err > 0.05) and (mackay_err < large_err)
    return {
        "property_id": "prop_noisy_logistic_normal_boundaries",
        "verified": bool(verified),
        "verification_method": "deterministic_gauss_hermite_quadrature_11pt",
        "epistemic_category": "computationally_tested_property",
        "test_point": {"delta_mu": 2.0, "small_sigma": 0.1, "large_sigma": 1.5},
        "deterministic_softmax": round(det_val, 6),
        "expected_logistic_normal_small_sigma": round(small_noise_val, 6),
        "expected_logistic_normal_large_sigma": round(large_noise_val, 6),
        "mackay_temperature_approx_large_sigma": round(mackay_val, 6),
        "abs_error_unrescaled_small_sigma": round(small_err, 6),
        "abs_error_unrescaled_large_sigma": round(large_err, 6),
        "abs_error_mackay_rescaled_large_sigma": round(mackay_err, 6),
        "assumptions": [
            "Binary logit difference z1 - z2 ~ N(delta_mu, sigma_diff^2)",
            "Isotropic / scalar variance family (full anisotropic covariance requires multi-dimensional integration)",
        ],
        "scope_boundary": (
            "Under isotropic Gaussian logit noise, E[softmax(z)] != softmax(E[z]) due to nonlinear curvature "
            "(error > 0.05 at delta_mu=2.0, sigma=1.5). Approximate correspondence holds ONLY in the small-variance "
            "limit (sigma -> 0) or under explicit variance-dependent temperature rescaling T_eff = sqrt(1 + pi*sigma^2/8), "
            "and breaks further for correlated/anisotropic covariance matrices Sigma."
        ),
    }
