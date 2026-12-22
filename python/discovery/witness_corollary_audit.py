"""
python/discovery/witness_corollary_audit.py - Witness Corollary Audit for Formal Theorems.

A formal theorem (e.g., Schanuel's conjecture) can pass a proof-assistant kernel check
(`KERNEL_CHECKED`) while silently formalizing a weakened or vacuous statement that fails
to imply the concrete mathematical consequences it is supposed to unlock (e.g., the
transcendence of e + pi and e * pi).

This module audits whether a pinned formal theorem (`theorem_statement_sha256`) actually
derives its registered witness corollaries in the kernel:
- Every required `WitnessCorollarySpec` must have a matching `CorollaryDerivationEvidence`.
- Each corollary's `kernel_check` is validated by `formal_trust.kernel_check_reasons`
  (requiring `status == "KERNEL_CHECKED"`, valid `toolchain` and `file_sha256`, matching
  `statement_sha256`, and `axioms` strictly within `formal_trust.PERMITTED_AXIOMS`).
- The derivation must explicitly depend on `theorem_statement_sha256` (`uses_target_theorem=True`),
  preventing bypasses or vacuous stubs.
- Any failure marks the theorem `VACUOUS_RELATIVE_TO_INTENT` (compatible with
  `trust_ladder.py` ADR-DISCOVERY-081).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from python.discovery import formal_trust
from python.discovery.audit_seal import AuditSeal, MetricClaim, ProvenanceClass
from python.discovery.formal_provenance import canonical

AUDIT_SCHEMA = "coresearcher.witness_corollary_audit/v1"
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class WitnessAuditVerdict(str, Enum):
    COROLLARIES_VERIFIED = "COROLLARIES_VERIFIED"
    VACUOUS_RELATIVE_TO_INTENT = "VACUOUS_RELATIVE_TO_INTENT"
    PARTIAL_NONREQUIRED_MISSING = "PARTIAL_NONREQUIRED_MISSING"


@dataclass(frozen=True)
class WitnessCorollarySpec:
    """A concrete mathematical consequence that a faithful formalization must derive."""

    corollary_id: str
    description: str
    statement_sha256: str
    required: bool = True

    def __post_init__(self) -> None:
        if not self.corollary_id.strip():
            raise ValueError("corollary_id must be non-empty.")
        if not _HEX64.match(self.statement_sha256):
            raise ValueError("statement_sha256 must be a 64-char lowercase hex SHA-256.")


@dataclass(frozen=True)
class CorollaryDerivationEvidence:
    """Recorded kernel-checked derivation of one witness corollary from the target theorem."""

    corollary_id: str
    target_theorem_sha256: str
    uses_target_theorem: bool
    kernel_check: Dict[str, Any]


@dataclass(frozen=True)
class WitnessAuditReport:
    theorem_id: str
    theorem_statement_sha256: str
    verdict: WitnessAuditVerdict
    statement_audit_outcome: str
    verified_corollaries: Tuple[str, ...]
    failed_corollaries: Tuple[Dict[str, Any], ...]
    audit_seal: Optional[Dict[str, Any]]
    report_sha256: str
    schema: str = AUDIT_SCHEMA

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": self.schema,
            "theorem_id": self.theorem_id,
            "theorem_statement_sha256": self.theorem_statement_sha256,
            "verdict": self.verdict.value,
            "statement_audit_outcome": self.statement_audit_outcome,
            "verified_corollaries": list(self.verified_corollaries),
            "failed_corollaries": list(self.failed_corollaries),
            "audit_seal": self.audit_seal,
            "report_sha256": self.report_sha256,
        }


def audit_witness_corollaries(
    theorem_id: str,
    theorem_statement_sha256: str,
    witness_specs: Sequence[WitnessCorollarySpec],
    derivations: Iterable[CorollaryDerivationEvidence],
    *,
    generator_id: Optional[str] = None,
    auditor_id: Optional[str] = None,
    auditor_role: str = "VERIFIER_TOOL",
) -> WitnessAuditReport:
    """Audit whether a formal theorem derives all required witness corollaries."""
    if not theorem_id.strip():
        raise ValueError("theorem_id must be non-empty.")
    if not _HEX64.match(theorem_statement_sha256):
        raise ValueError("theorem_statement_sha256 must be a 64-char lowercase hex SHA-256.")
    if not witness_specs:
        raise ValueError("witness_specs must contain at least one WitnessCorollarySpec.")

    by_id: Dict[str, CorollaryDerivationEvidence] = {}
    for d in derivations:
        by_id[d.corollary_id] = d

    verified: List[str] = []
    failed: List[Dict[str, Any]] = []
    required_failed = False

    for spec in witness_specs:
        ev = by_id.get(spec.corollary_id)
        if ev is None:
            reasons = ["no derivation evidence recorded for witness corollary"]
        else:
            reasons = []
            if ev.target_theorem_sha256 != theorem_statement_sha256:
                reasons.append("derivation.target_theorem_sha256 does not match the audited theorem_statement_sha256")
            if not ev.uses_target_theorem:
                reasons.append("derivation does not depend on the target theorem (bypass/stub)")
            reasons.extend(
                formal_trust.kernel_check_reasons(
                    ev.kernel_check,
                    spec.statement_sha256,
                    what=f"corollary[{spec.corollary_id}].kernel_check",
                )
            )

        if reasons:
            if spec.required:
                required_failed = True
            failed.append(
                {
                    "corollary_id": spec.corollary_id,
                    "required": spec.required,
                    "reasons": reasons,
                }
            )
        else:
            verified.append(spec.corollary_id)

    if required_failed:
        verdict = WitnessAuditVerdict.VACUOUS_RELATIVE_TO_INTENT
        outcome = "VACUOUS_RELATIVE_TO_INTENT"
    elif failed:
        verdict = WitnessAuditVerdict.PARTIAL_NONREQUIRED_MISSING
        outcome = "PASS"
    else:
        verdict = WitnessAuditVerdict.COROLLARIES_VERIFIED
        outcome = "PASS"

    seal_dict: Optional[Dict[str, Any]] = None
    if generator_id:
        pass_rate = len(verified) / len(witness_specs)
        if auditor_id and auditor_id.strip() != generator_id.strip() and auditor_role != "AGENT":
            claim = MetricClaim(
                metric_name="witness_corollary_pass_rate",
                value=round(pass_rate, 6),
                provenance=ProvenanceClass.INDEPENDENTLY_AUDITED,
                generator_id=generator_id,
                auditor_id=auditor_id,
                auditor_role=auditor_role,
                evidence_sha256=theorem_statement_sha256,
                notes=f"verdict={verdict.value}",
            )
        else:
            claim = MetricClaim(
                metric_name="witness_corollary_pass_rate",
                value=round(pass_rate, 6),
                provenance=ProvenanceClass.SELF_REPORTED,
                generator_id=generator_id,
                notes=f"verdict={verdict.value} (no independent auditor)",
            )
        seal_dict = AuditSeal.build(theorem_id, [claim]).to_dict()

    payload = {
        "schema": AUDIT_SCHEMA,
        "theorem_id": theorem_id,
        "theorem_statement_sha256": theorem_statement_sha256,
        "verdict": verdict.value,
        "statement_audit_outcome": outcome,
        "verified_corollaries": verified,
        "failed_corollaries": failed,
        "audit_seal": seal_dict,
    }
    report_sha = hashlib.sha256(canonical(payload)).hexdigest()

    return WitnessAuditReport(
        theorem_id=theorem_id,
        theorem_statement_sha256=theorem_statement_sha256,
        verdict=verdict,
        statement_audit_outcome=outcome,
        verified_corollaries=tuple(verified),
        failed_corollaries=tuple(failed),
        audit_seal=seal_dict,
        report_sha256=report_sha,
    )
