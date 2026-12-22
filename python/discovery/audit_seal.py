"""
python/discovery/audit_seal.py - Explicit Self-Reported vs. Independently Audited Seal.

Prevents generator-reported optimism (e.g., self-reported hold rates or unverified
success rates) from propagating as independently audited or clinical evidence.

Rules:
- Every metric claim is tagged either `SELF_REPORTED` or `INDEPENDENTLY_AUDITED`.
- `INDEPENDENTLY_AUDITED` requires:
    1. non-empty `auditor_id` strictly distinct from `generator_id`,
    2. `auditor_role` not equal to `"AGENT"` (a generator agent cannot certify itself),
    3. a valid 64-hex `evidence_sha256` pointing to the underlying verification artifact/log.
- Any violation raises `AuditSealError`.
- Lifecycle events (used by `.crpkg` research packages) are summarized into an
  `audit_provenance` block separating `AGENT` self-reported checks from `VERIFIER_TOOL`
  and `HUMAN` independent audits, flagging any actor-overlap conflict.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional, Tuple

from python.discovery.formal_provenance import canonical

SEAL_SCHEMA = "coresearcher.audit_seal/v1"
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_INDEPENDENT_ROLES = ("VERIFIER_TOOL", "HUMAN", "EXTERNAL_LAB", "INDEPENDENT_ORACLE")


class ProvenanceClass(str, Enum):
    SELF_REPORTED = "SELF_REPORTED"
    INDEPENDENTLY_AUDITED = "INDEPENDENTLY_AUDITED"
    MIXED_UNAUDITED_CLAIMS = "MIXED_UNAUDITED_CLAIMS"
    UNDECLARED = "UNDECLARED"


class AuditSealError(ValueError):
    """Raised when a claim attempts to masquerade as independently audited or a seal is tampered."""


@dataclass(frozen=True)
class MetricClaim:
    """A single reported or audited metric attached to a conjecture, verdict, or package."""

    metric_name: str
    value: Any
    provenance: ProvenanceClass
    generator_id: str
    auditor_id: Optional[str] = None
    auditor_role: Optional[str] = None
    evidence_sha256: Optional[str] = None
    model_family: Optional[str] = None
    notes: str = ""

    def __post_init__(self) -> None:
        if not self.metric_name.strip():
            raise AuditSealError("metric_name must be non-empty.")
        if not self.generator_id.strip():
            raise AuditSealError("generator_id must be non-empty.")
        if self.provenance not in (ProvenanceClass.SELF_REPORTED, ProvenanceClass.INDEPENDENTLY_AUDITED):
            raise AuditSealError(
                f"MetricClaim provenance must be SELF_REPORTED or INDEPENDENTLY_AUDITED, got {self.provenance!r}."
            )
        if self.provenance == ProvenanceClass.INDEPENDENTLY_AUDITED:
            if not self.auditor_id or not self.auditor_id.strip():
                raise AuditSealError(f"Metric {self.metric_name!r} claims INDEPENDENTLY_AUDITED without an auditor_id.")
            if self.auditor_id.strip() == self.generator_id.strip():
                raise AuditSealError(
                    f"Metric {self.metric_name!r}: auditor_id ({self.auditor_id!r}) cannot equal "
                    f"generator_id ({self.generator_id!r}); self-auditing is not independent."
                )
            if self.auditor_role == "AGENT":
                raise AuditSealError(
                    f"Metric {self.metric_name!r}: auditor_role 'AGENT' cannot issue an independent audit."
                )
            if self.auditor_role is not None and self.auditor_role not in _INDEPENDENT_ROLES:
                raise AuditSealError(
                    f"Metric {self.metric_name!r}: auditor_role {self.auditor_role!r} is not an independent role."
                )
            if not self.evidence_sha256 or not _HEX64.match(self.evidence_sha256):
                raise AuditSealError(
                    f"Metric {self.metric_name!r} claims INDEPENDENTLY_AUDITED without a valid 64-hex evidence_sha256."
                )

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["provenance"] = self.provenance.value
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MetricClaim":
        return cls(
            metric_name=data["metric_name"],
            value=data["value"],
            provenance=ProvenanceClass(data["provenance"]),
            generator_id=data["generator_id"],
            auditor_id=data.get("auditor_id"),
            auditor_role=data.get("auditor_role"),
            evidence_sha256=data.get("evidence_sha256"),
            model_family=data.get("model_family"),
            notes=data.get("notes", ""),
        )


def _compute_seal_sha256(
    subject_id: str,
    self_reported: List[MetricClaim],
    independently_audited: List[MetricClaim],
    overall_status: ProvenanceClass,
) -> str:
    payload = {
        "schema": SEAL_SCHEMA,
        "subject_id": subject_id,
        "overall_status": overall_status.value,
        "self_reported_metrics": [m.to_dict() for m in self_reported],
        "independently_audited_metrics": [m.to_dict() for m in independently_audited],
    }
    return hashlib.sha256(canonical(payload)).hexdigest()


@dataclass(frozen=True)
class AuditSeal:
    """Cryptographically sealed separation of self-reported vs. independently audited claims."""

    subject_id: str
    self_reported_metrics: Tuple[MetricClaim, ...] = field(default_factory=tuple)
    independently_audited_metrics: Tuple[MetricClaim, ...] = field(default_factory=tuple)
    overall_status: ProvenanceClass = ProvenanceClass.UNDECLARED
    seal_sha256: str = ""
    schema: str = SEAL_SCHEMA

    @classmethod
    def build(cls, subject_id: str, claims: Iterable[MetricClaim]) -> "AuditSeal":
        if not subject_id.strip():
            raise AuditSealError("subject_id must be non-empty.")
        self_rep: List[MetricClaim] = []
        ind_aud: List[MetricClaim] = []
        for c in claims:
            if c.provenance == ProvenanceClass.SELF_REPORTED:
                self_rep.append(c)
            else:
                ind_aud.append(c)

        self_rep.sort(key=lambda m: (m.metric_name, m.generator_id))
        ind_aud.sort(key=lambda m: (m.metric_name, m.auditor_id or ""))

        if ind_aud and not self_rep:
            status = ProvenanceClass.INDEPENDENTLY_AUDITED
        elif ind_aud and self_rep:
            status = ProvenanceClass.MIXED_UNAUDITED_CLAIMS
        elif self_rep:
            status = ProvenanceClass.SELF_REPORTED
        else:
            status = ProvenanceClass.UNDECLARED

        digest = _compute_seal_sha256(subject_id, self_rep, ind_aud, status)
        return cls(
            subject_id=subject_id,
            self_reported_metrics=tuple(self_rep),
            independently_audited_metrics=tuple(ind_aud),
            overall_status=status,
            seal_sha256=digest,
        )

    def promote_to_verified(self) -> Tuple[bool, List[str]]:
        """Gate checking whether this seal permits promotion to verified/clinical evidence."""
        reasons: List[str] = []
        if not self.independently_audited_metrics:
            reasons.append("No independently audited metrics are recorded.")
        if self.self_reported_metrics:
            names = [m.metric_name for m in self.self_reported_metrics]
            reasons.append(f"Un-audited self-reported metrics cannot be promoted as verified evidence: {names}.")
        return (len(reasons) == 0), reasons

    def verify_integrity(self) -> bool:
        expected = _compute_seal_sha256(
            self.subject_id,
            list(self.self_reported_metrics),
            list(self.independently_audited_metrics),
            self.overall_status,
        )
        return self.seal_sha256 == expected

    def to_dict(self) -> Dict[str, Any]:
        promotable, blockers = self.promote_to_verified()
        return {
            "schema": self.schema,
            "subject_id": self.subject_id,
            "overall_status": self.overall_status.value,
            "promotable_as_verified": promotable,
            "promotion_blockers": blockers,
            "self_reported_metrics": [m.to_dict() for m in self.self_reported_metrics],
            "independently_audited_metrics": [m.to_dict() for m in self.independently_audited_metrics],
            "seal_sha256": self.seal_sha256,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AuditSeal":
        if not isinstance(data, dict) or data.get("schema") != SEAL_SCHEMA:
            raise AuditSealError("Invalid or unsupported AuditSeal schema.")
        self_rep = tuple(MetricClaim.from_dict(m) for m in data.get("self_reported_metrics", []))
        ind_aud = tuple(MetricClaim.from_dict(m) for m in data.get("independently_audited_metrics", []))
        status = ProvenanceClass(data["overall_status"])
        seal = cls(
            subject_id=data["subject_id"],
            self_reported_metrics=self_rep,
            independently_audited_metrics=ind_aud,
            overall_status=status,
            seal_sha256=data.get("seal_sha256", ""),
        )
        if not seal.verify_integrity():
            raise AuditSealError("AuditSeal integrity check failed: seal_sha256 mismatch.")
        return seal


def summarize_lifecycle_audit_provenance(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Derive an explicit Self-Reported vs. Independently Audited summary from lifecycle events."""
    agent_actors: set[str] = set()
    latest_by_check: Dict[str, Dict[str, Any]] = {}

    for event in events:
        if event.get("type") != "result_submitted":
            continue
        payload = event.get("payload", {})
        check_id = payload.get("check_id")
        if not check_id:
            continue
        role = payload.get("role", "AGENT")
        actor = str(payload.get("actor", "")).strip()
        if role == "AGENT" and actor:
            agent_actors.add(actor)
        latest_by_check[check_id] = {
            "check_id": check_id,
            "role": role,
            "actor": actor,
            "passed": bool(payload.get("passed")),
        }

    self_reported_checks: List[Dict[str, Any]] = []
    independently_audited_checks: List[Dict[str, Any]] = []
    self_audit_conflicts: List[Dict[str, Any]] = []

    for check_id in sorted(latest_by_check):
        entry = latest_by_check[check_id]
        role = entry["role"]
        actor = entry["actor"]
        if role == "AGENT":
            self_reported_checks.append(entry)
        elif role in ("VERIFIER_TOOL", "HUMAN"):
            if actor and actor in agent_actors:
                self_audit_conflicts.append({**entry, "reason": "auditor_matches_agent_actor"})
            else:
                independently_audited_checks.append(entry)
        else:
            self_reported_checks.append(entry)

    if independently_audited_checks and not self_reported_checks and not self_audit_conflicts:
        status = ProvenanceClass.INDEPENDENTLY_AUDITED.value
    elif independently_audited_checks and (self_reported_checks or self_audit_conflicts):
        status = ProvenanceClass.MIXED_UNAUDITED_CLAIMS.value
    elif self_reported_checks or self_audit_conflicts:
        status = ProvenanceClass.SELF_REPORTED.value
    else:
        status = ProvenanceClass.UNDECLARED.value

    summary_payload = {
        "schema": SEAL_SCHEMA,
        "overall_status": status,
        "self_reported_checks": self_reported_checks,
        "independently_audited_checks": independently_audited_checks,
        "self_audit_conflicts": self_audit_conflicts,
    }
    summary_payload["provenance_sha256"] = hashlib.sha256(canonical(summary_payload)).hexdigest()
    return summary_payload
