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
