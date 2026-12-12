"""Identifier classification and the PGIS resolution envelope (§7, §8).

Exact-identity resolution and natural-language discovery are different operations
with different epistemic weight, and a research agent must never be unable to
tell which one answered it. This module supplies the vocabulary both for the
identifier namespaces actually present in the deployed stores and for the
response envelope that reports how a request was resolved.

Nothing here touches a database; it is pure classification so it can be unit
tested deterministically.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Any

SCHEMA_VERSION = "1.0.0"

# ── Resolution modes (§7) ────────────────────────────────────────────────────

RESOLUTION_EXACT_ID = "exact_id"
RESOLUTION_DISCOVERY = "discovery"
RESOLUTION_SUPERSEDED = "superseded_id"
RESOLUTION_NONE = "none"

# ── Status classifications (§8) ──────────────────────────────────────────────

STATUS_OK = "ok"
STATUS_NOT_FOUND = "NOT_FOUND"
STATUS_AMBIGUOUS = "AMBIGUOUS"
STATUS_SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
STATUS_SOURCE_UNVERIFIED = "SOURCE_UNVERIFIED"
STATUS_STALE_SESSION = "STALE_SESSION"
STATUS_INVALID_ARGUMENT = "INVALID_ARGUMENT"
STATUS_PARTIAL_RESULT = "PARTIAL_RESULT"
STATUS_TIMEOUT = "TIMEOUT"
STATUS_INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
STATUS_INTERNAL_ERROR = "INTERNAL_ERROR"

ERROR_STATUSES = frozenset(
    {
        STATUS_NOT_FOUND,
        STATUS_AMBIGUOUS,
        STATUS_SOURCE_UNAVAILABLE,
        STATUS_SOURCE_UNVERIFIED,
        STATUS_STALE_SESSION,
        STATUS_INVALID_ARGUMENT,
        STATUS_TIMEOUT,
        STATUS_INSUFFICIENT_EVIDENCE,
        STATUS_INTERNAL_ERROR,
    }
)

#: Statuses under which the response carries no usable result, so legacy
#: clients reading only `found` must see False. AMBIGUOUS and PARTIAL_RESULT
#: are deliberately excluded: they still return real records, and forcing
#: `found: False` there would hide a correct discovery answer.
NO_RESULT_STATUSES = frozenset(
    {
        STATUS_NOT_FOUND,
        STATUS_SOURCE_UNAVAILABLE,
        STATUS_STALE_SESSION,
        STATUS_INVALID_ARGUMENT,
        STATUS_TIMEOUT,
        STATUS_INTERNAL_ERROR,
    }
)

# ── Identifier namespaces actually present in the deployed stores ────────────
#
# Verified 2026-12-11 against consolidation.db / papers.db by sampling each
# primary key column. `entity_type` is the coarse family used for dispatch.

_HEX = "[0-9a-f]"


@dataclass(frozen=True)
class Namespace:
    name: str
    entity_type: str
    pattern: re.Pattern[str]
    description: str
    #: True when an identifier in this namespace cannot denote a real stored
    #: entity, however well-formed it looks.
    unresolvable_by_construction: bool = False


NAMESPACES: tuple[Namespace, ...] = (
    Namespace(
        "canonical_concept",
        "concept",
        re.compile(rf"^cc_{_HEX}{{8,32}}$"),
        "CanonicalConcept.canonical_id",
    ),
    Namespace(
        "concept_sense",
        "sense",
        re.compile(rf"^sense_{_HEX}{{8,32}}$"),
        "ConceptSense.sense_id",
    ),
    Namespace(
        "scientific_claim",
        "claim",
        re.compile(rf"^clm_{_HEX}{{8,32}}$"),
        "ScientificClaim.claim_id",
    ),
    Namespace(
        "scientific_relationship",
        "relationship",
        re.compile(rf"^srel_{_HEX}{{8,32}}$"),
        "ScientificRelationship.rel_id",
    ),
    Namespace(
        "math_expression",
        "expression",
        re.compile(rf"^expr_{_HEX}{{8,32}}$"),
        "MathExpression.expr_id",
    ),
    Namespace(
        "anomaly_report",
        "anomaly",
        re.compile(rf"^anom_{_HEX}{{8,32}}$"),
        "AnomalyReport.report_id",
    ),
    Namespace(
        "revision",
        "revision",
        re.compile(rf"^rev_{_HEX}{{8,32}}$"),
        "RevisionHistory.revision_id",
    ),
    Namespace(
        "formal_mechanism",
        "mechanism",
        re.compile(r"^mech_[a-z0-9_]{3,80}$"),
        "FormalMechanism.mechanism_id (mech_mined_<hex> or mech_<slug>)",
    ),
    Namespace(
        "scientific_primitive",
        "primitive",
        re.compile(r"^prim_[a-z0-9_]{3,80}$"),
        "ScientificPrimitive.primitive_id",
    ),
    Namespace(
        "paper_hash",
        "paper",
        re.compile(rf"^{_HEX}{{16}}$"),
        "Paper.paper_hash (bare 16-hex digest)",
    ),
    # Synthesized relationship target from paper_consolidator.claims Pass 1.
    # Looks like an identifier and is stored in `target_id`, but no row with
    # such a key exists in canonical_concepts. Must never resolve.
    Namespace(
        "synthetic_subject_target",
        "synthetic",
        re.compile(r"^subj:.{1,80}$", re.DOTALL),
        "Synthetic LIMITS_APPLICABILITY_OF target; not a stored entity",
        unresolvable_by_construction=True,
    ),
)

#: Whitespace marks the input as a phrase, which is a legitimate discovery
#: query rather than a mistyped identifier.
_FREE_TEXT_HINT = re.compile(r"\s")

#: Characters permitted anywhere in an identifier. A whitespace-free token
#: containing anything else is a malformed identifier, not a search phrase:
#: no scientific concept name is a single unspaced token full of punctuation.
_ID_SAFE = re.compile(r"^[A-Za-z0-9_\-.:+/()]+$")


@dataclass
class IdentifierClass:
    """The outcome of classifying a caller-supplied string."""

    raw: str
    #: Namespace matched exactly, if any.
    namespace: Namespace | None = None
    #: True when the input looks like it was *meant* as an identifier.
    identifier_shaped: bool = False
    #: Set when identifier_shaped but no namespace pattern matched.
    malformed_reason: str = ""

    @property
    def entity_type(self) -> str:
        return self.namespace.entity_type if self.namespace else ""

    @property
    def namespace_name(self) -> str:
        return self.namespace.name if self.namespace else ""

    @property
    def unresolvable_by_construction(self) -> bool:
        return bool(self.namespace and self.namespace.unresolvable_by_construction)


#: Namespace prefixes, used to decide that an input was *intended* as an
#: identifier even when the rest of it does not validate.
_KNOWN_PREFIXES = ("cc_", "sense_", "clm_", "srel_", "expr_", "anom_", "rev_", "mech_", "prim_", "subj:")


def classify_identifier(raw: str) -> IdentifierClass:
    """Classify a caller string as an exact identifier, malformed, or free text.

    The distinction matters because `cc_3b75cb9520e3d5e8` handed to a lexical
    concept search matches the acronym "CC" and returns confident nonsense.
    Anything identifier-shaped must be resolved by exact lookup or fail.
    """
    s = (raw or "").strip()
    if not s:
        return IdentifierClass(raw=s, identifier_shaped=False)

    lowered = s.lower()
    for ns in NAMESPACES:
        if ns.pattern.match(lowered):
            return IdentifierClass(raw=s, namespace=ns, identifier_shaped=True)

    # Prefix present but body invalid -> the caller meant an identifier.
    for prefix in _KNOWN_PREFIXES:
        if lowered.startswith(prefix):
            return IdentifierClass(
                raw=s,
                identifier_shaped=True,
                malformed_reason=(
                    f"'{s}' uses the reserved '{prefix}' identifier prefix but does not match "
                    f"that namespace's required form"
                ),
            )

    # A bare hex run of the wrong length is a mistyped paper hash, not a query.
    if re.fullmatch(rf"{_HEX}{{8,64}}", lowered) and not _FREE_TEXT_HINT.search(s):
        return IdentifierClass(
            raw=s,
            identifier_shaped=True,
            malformed_reason=(
                f"'{s}' is a bare hex string of length {len(s)}; paper hashes are exactly 16 hex characters"
            ),
        )

    # A whitespace-free token carrying characters no identifier may contain is a
    # malformed identifier, not a query. Returning ranked lexical matches for it
    # would be indistinguishable from a successful lookup.
    if not _FREE_TEXT_HINT.search(s) and not _ID_SAFE.match(s):
        return IdentifierClass(
            raw=s,
            identifier_shaped=True,
            malformed_reason=(
                f"'{s}' is a single token containing characters that no PGIS identifier "
                f"namespace permits, and is not a natural-language query"
            ),
        )

    return IdentifierClass(raw=s, identifier_shaped=False)


# ── Response envelope (§8) ───────────────────────────────────────────────────


@dataclass
class ResolutionEnvelope:
    """Shared metadata describing *how* a tool answered, not just what it found."""

    tool_name: str
    server_version: str
    requested_identifier: str = ""
    resolution_mode: str = RESOLUTION_NONE
    resolved_identifier: str = ""
    status: str = STATUS_OK
    fallback_used: bool = False
    identifier_namespace: str = ""
    evidence_status: str = ""
    data_watermark: str = ""
    manifest_version: str = ""
    truncated: bool = False
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    warnings: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)

    def warn(self, msg: str) -> ResolutionEnvelope:
        if msg not in self.warnings:
            self.warnings.append(msg)
        return self

    def limit(self, msg: str) -> ResolutionEnvelope:
        if msg not in self.limitations:
            self.limitations.append(msg)
        return self

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "tool_name": self.tool_name,
            "server_version": self.server_version,
            "schema_version": SCHEMA_VERSION,
            "manifest_version": self.manifest_version,
            "resolution_mode": self.resolution_mode,
            "requested_identifier": self.requested_identifier,
            "resolved_identifier": self.resolved_identifier,
            "identifier_namespace": self.identifier_namespace,
            "status": self.status,
            "fallback_used": self.fallback_used,
            "evidence_status": self.evidence_status,
            "data_watermark": self.data_watermark,
            "truncated": self.truncated,
            "warnings": list(self.warnings),
            "limitations": list(self.limitations),
        }


def apply_envelope(payload: dict[str, Any], env: ResolutionEnvelope) -> dict[str, Any]:
    """Merge an envelope into a tool payload without clobbering tool-specific keys.

    `found` is kept in sync with `status` so existing clients that only read
    `found` cannot see a positive result for a NOT_FOUND status.
    """
    out = dict(payload)
    out.update(env.to_dict())
    if env.status in NO_RESULT_STATUSES:
        out["found"] = False
    elif "found" not in out:
        out["found"] = True
    return out
