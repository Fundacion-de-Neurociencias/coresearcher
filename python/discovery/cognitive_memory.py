"""
python/discovery/cognitive_memory.py - Typed Cognitive Memory (Working, Episodic, Semantic) & Epistemic Witness.

Implements the Artificial Cognitive Systems (ACS) memory separation for CoResearcher:
1. WorkingMemory:
   Immediate session state (active hypothesis, current FormalAnchor / Z3 constraints,
   and pending operator revisions). Ephemeral per session.
2. EpisodicMemory:
   Immutable, append-only log of audited rounds (`FormalAnchor`, `auditoria_epistemica`,
   operator decision, and `human_decision_sha256`). Serializes deterministically to
   canonical JSON (`epistemic_witness.json`) for `.crpkg` packaging (`research_package.py`).
3. SemanticMemory:
   Verified invariants and accepted claims. Promotion into `SemanticMemory` is strictly
   gated by `AuditSeal.promote_to_verified()` so un-audited or self-reported claims
   never pollute long-term semantic knowledge.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from python.discovery.audit_seal import AuditSeal, AuditSealError
from python.discovery.formal_provenance import canonical
from python.discovery.search_fork_auditor import (
    ForkObstructionKind,
    PivotStepSpec,
    RoadNotTakenRecord,
    SearchForkAuditor,
    SearchForkAuditReport,
    SearchForkAuditSpec,
)

WITNESS_SCHEMA = "coresearcher.epistemic_witness/v1"
GROUNDING_SCHEMA = "coresearcher.operational_grounding/v1"


class GroundingStatus(str, Enum):
    THEORETICAL_UNGROUNDED = "THEORETICAL_UNGROUNDED"
    OPERATIONAL_GROUNDED = "OPERATIONAL_GROUNDED"


class JumpRationaleKind(str, Enum):
    """Structured expert intuition category behind an abductive or revision jump."""

    SYMMETRY_OR_INVARIANCE = "SYMMETRY_OR_INVARIANCE"
    SCALE_OR_REGIME_SHIFT = "SCALE_OR_REGIME_SHIFT"
    CAUSAL_MECHANISM = "CAUSAL_MECHANISM"
    MEASUREMENT_ARTIFACT = "MEASUREMENT_ARTIFACT"
    BOUNDARY_CONSTRAINT = "BOUNDARY_CONSTRAINT"
    OPERATIONAL_DEFINITION = "OPERATIONAL_DEFINITION"


def _sha256_canonical(data: Any) -> str:
    return hashlib.sha256(canonical(data)).hexdigest()


@dataclass(frozen=True)
class OperationalConceptGrounding:
    """Binds a formal concept or invariant to a discriminating observable and falsifier."""

    concept_name: str
    observable_name: str
    measurement_protocol: str
    discriminating_experiment: str
    falsifying_outcome: str
    predicted_effect_direction: str = "non_zero"
    verification_tier: str = "RETROSPECTIVE_COHORT"
    estimated_cost_eur: Optional[float] = None
    grounding_sha256: str = ""

    def __post_init__(self) -> None:
        required = {
            "concept_name": self.concept_name,
            "observable_name": self.observable_name,
            "measurement_protocol": self.measurement_protocol,
            "discriminating_experiment": self.discriminating_experiment,
            "falsifying_outcome": self.falsifying_outcome,
        }
        for field_name, val in required.items():
            if not str(val).strip():
                raise ValueError(f"{field_name} must be non-empty for OperationalConceptGrounding.")
        if self.estimated_cost_eur is not None and self.estimated_cost_eur < 0:
            raise ValueError("estimated_cost_eur cannot be negative.")
        expected = self.compute_sha256()
        if not self.grounding_sha256:
            object.__setattr__(self, "grounding_sha256", expected)

    def _payload(self) -> Dict[str, Any]:
        return {
            "schema": GROUNDING_SCHEMA,
            "concept_name": self.concept_name,
            "observable_name": self.observable_name,
            "measurement_protocol": self.measurement_protocol,
            "discriminating_experiment": self.discriminating_experiment,
            "falsifying_outcome": self.falsifying_outcome,
            "predicted_effect_direction": self.predicted_effect_direction,
            "verification_tier": self.verification_tier,
            "estimated_cost_eur": self.estimated_cost_eur,
        }

    def compute_sha256(self) -> str:
        return _sha256_canonical(self._payload())

    def verify_integrity(self) -> bool:
        return self.grounding_sha256 == self.compute_sha256()

    def to_dict(self) -> Dict[str, Any]:
        data = self._payload()
        data["grounding_sha256"] = self.grounding_sha256
        return data


@dataclass
class WorkingMemory:
    """Immediate session context for an active reasoning/falsification loop."""

    session_id: str
    active_hypothesis: str = ""
    active_constraints: List[str] = field(default_factory=list)
    latest_z3_verdict: Optional[Dict[str, Any]] = None
    revision_count: int = 0

    def update(
        self,
        hypothesis: str,
        constraints: Optional[List[str]] = None,
        z3_verdict: Optional[Dict[str, Any]] = None,
        increment_revision: bool = False,
    ) -> None:
        self.active_hypothesis = hypothesis
        if constraints is not None:
            self.active_constraints = list(constraints)
        if z3_verdict is not None:
            self.latest_z3_verdict = dict(z3_verdict)
        if increment_revision:
            self.revision_count += 1


@dataclass(frozen=True)
class EpisodicEvent:
    """One audited reasoning + human-decision round in EpisodicMemory."""

    round_index: int
    timestamp: str
    hypothesis: str
    formal_anchor: Dict[str, Any]
    epistemic_audit: Dict[str, Any]
    operator_id: str
    operator_decision: str  # "ACCEPT" | "REJECT" | "REVISE"
    operator_input: str
    human_decision_sha256: str
    re_audited: bool = False
    jump_rationale: Optional[str] = None
    invariant_hint: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class EpisodicMemory:
    """Append-only episodic trace of audited sessions, exportable as an epistemic witness."""

    def __init__(self, session_id: str) -> None:
        if not session_id.strip():
            raise ValueError("session_id must be non-empty.")
        self.session_id = session_id
        self._events: List[EpisodicEvent] = []
        self._forks: List[RoadNotTakenRecord] = []
        self._latest_fork_audit: Optional[Dict[str, Any]] = None

    @property
    def events(self) -> Tuple[EpisodicEvent, ...]:
        return tuple(self._events)

    @property
    def roads_not_taken(self) -> Tuple[RoadNotTakenRecord, ...]:
        return tuple(self._forks)

    def record_fork(
        self,
        *,
        road_id: str,
        naive_approach: str,
        obstruction_kind: Union[ForkObstructionKind, str],
        obstruction_summary: str,
        obstruction_witness_sha256: str,
        unblocked_pivot_id: str,
    ) -> RoadNotTakenRecord:
        """Record a closed search branch ('road not taken') that forced a pivot."""
        kind = (
            obstruction_kind
            if isinstance(obstruction_kind, ForkObstructionKind)
            else ForkObstructionKind(str(obstruction_kind).strip().upper())
        )
        record = RoadNotTakenRecord(
            road_id=road_id,
            naive_approach=naive_approach,
            obstruction_kind=kind,
            obstruction_summary=obstruction_summary,
            obstruction_witness_sha256=obstruction_witness_sha256,
            unblocked_pivot_id=unblocked_pivot_id,
        )
        self._forks.append(record)
        return record

    def audit_search_forks(
        self,
        pivots: List[PivotStepSpec],
        *,
        require_motivated_jumps: bool = True,
    ) -> SearchForkAuditReport:
        """Audit the session's derivation pivots against its recorded roads not taken."""
        report = SearchForkAuditor.audit(
            SearchForkAuditSpec(
                audit_id=f"{self.session_id}-forks",
                pivots=pivots,
                roads_not_taken=list(self._forks),
                require_motivated_jumps=require_motivated_jumps,
            )
        )
        self._latest_fork_audit = report.to_dict()
        return report

    def record_round(
        self,
        *,
        hypothesis: str,
        formal_anchor: Dict[str, Any],
        epistemic_audit: Dict[str, Any],
        operator_id: str,
        operator_decision: str,
        operator_input: str = "",
        re_audited: bool = False,
        timestamp: Optional[str] = None,
        jump_rationale: Optional[Union[JumpRationaleKind, str]] = None,
        invariant_hint: str = "",
    ) -> EpisodicEvent:
        if operator_decision not in ("ACCEPT", "REJECT", "REVISE"):
            raise ValueError("operator_decision must be 'ACCEPT', 'REJECT', or 'REVISE'.")
        rationale_val: Optional[str] = None
        if jump_rationale is not None:
            rationale_val = (
                jump_rationale.value
                if isinstance(jump_rationale, JumpRationaleKind)
                else JumpRationaleKind(str(jump_rationale).strip().upper()).value
            )
        hint_val = str(invariant_hint).strip()

        ts = timestamp or datetime.now(timezone.utc).isoformat(timespec="seconds")
        decision_payload: Dict[str, Any] = {
            "session_id": self.session_id,
            "round_index": len(self._events),
            "timestamp": ts,
            "operator_id": operator_id,
            "operator_decision": operator_decision,
            "operator_input": operator_input,
            "formal_anchor_sha256": formal_anchor.get("anchor_sha256", ""),
        }
        if rationale_val is not None:
            decision_payload["jump_rationale"] = rationale_val
        if hint_val:
            decision_payload["invariant_hint"] = hint_val
        decision_sha = _sha256_canonical(decision_payload)
        event = EpisodicEvent(
            round_index=len(self._events),
            timestamp=ts,
            hypothesis=hypothesis,
            formal_anchor=dict(formal_anchor),
            epistemic_audit=dict(epistemic_audit),
            operator_id=operator_id,
            operator_decision=operator_decision,
            operator_input=operator_input,
            human_decision_sha256=decision_sha,
            re_audited=re_audited,
            jump_rationale=rationale_val,
            invariant_hint=hint_val,
        )
        self._events.append(event)
        return event

    def extract_expert_jump_priors(self) -> List[Dict[str, Any]]:
        """Return structured human jump rationales and invariant hints recorded across rounds."""
        priors: List[Dict[str, Any]] = []
        for ev in self._events:
            if ev.jump_rationale is not None or ev.invariant_hint:
                priors.append(
                    {
                        "round_index": ev.round_index,
                        "operator_id": ev.operator_id,
                        "operator_decision": ev.operator_decision,
                        "jump_rationale": ev.jump_rationale,
                        "invariant_hint": ev.invariant_hint,
                        "operator_input": ev.operator_input,
                        "human_decision_sha256": ev.human_decision_sha256,
                    }
                )
        return priors

    def to_witness_dict(self) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "schema": WITNESS_SCHEMA,
            "session_id": self.session_id,
            "round_count": len(self._events),
            "rounds": [e.to_dict() for e in self._events],
            "expert_jump_priors": self.extract_expert_jump_priors(),
            "roads_not_taken": [f.to_dict() for f in self._forks],
        }
        if self._latest_fork_audit is not None:
            body["search_fork_audit"] = dict(self._latest_fork_audit)
        body["witness_sha256"] = _sha256_canonical(body)
        return body

    def write_witness_artifact(self, path: Path) -> str:
        """Write canonical epistemic witness JSON to `path` and return its file SHA-256."""
        witness = self.to_witness_dict()
        raw = canonical(witness) + b"\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class SemanticEntry:
    """A verified invariant or claim promoted into SemanticMemory."""

    claim_id: str
    statement: str
    audit_seal_sha256: str
    promoted_at: str
    grounding_status: str = GroundingStatus.THEORETICAL_UNGROUNDED.value
    operational_grounding: Optional[Dict[str, Any]] = None


class SemanticMemory:
    """Long-term verified knowledge store; refuses un-audited or self-reported claims."""

    def __init__(self) -> None:
        self._entries: Dict[str, SemanticEntry] = {}

    @property
    def entries(self) -> Dict[str, SemanticEntry]:
        return dict(self._entries)

    def promote(
        self,
        claim_id: str,
        statement: str,
        seal: AuditSeal,
        promoted_at: Optional[str] = None,
        operational_grounding: Optional[OperationalConceptGrounding] = None,
        require_operational_grounding: bool = False,
    ) -> SemanticEntry:
        if not seal.verify_integrity():
            raise AuditSealError("Cannot promote claim: AuditSeal integrity verification failed.")
        promotable, blockers = seal.promote_to_verified()
        if not promotable:
            raise AuditSealError(
                "Cannot promote unverified or self-reported claim to SemanticMemory: " + "; ".join(blockers)
            )
        if operational_grounding is not None:
            if not operational_grounding.verify_integrity():
                raise AuditSealError("Cannot promote claim: OperationalConceptGrounding SHA-256 verification failed.")
            grounding_status = GroundingStatus.OPERATIONAL_GROUNDED.value
            grounding_dict: Optional[Dict[str, Any]] = operational_grounding.to_dict()
        else:
            if require_operational_grounding:
                raise AuditSealError(
                    "Cannot promote claim: OperationalConceptGrounding is required when require_operational_grounding=True."
                )
            grounding_status = GroundingStatus.THEORETICAL_UNGROUNDED.value
            grounding_dict = None

        ts = promoted_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
        entry = SemanticEntry(
            claim_id=claim_id,
            statement=statement,
            audit_seal_sha256=seal.seal_sha256,
            promoted_at=ts,
            grounding_status=grounding_status,
            operational_grounding=grounding_dict,
        )
        self._entries[claim_id] = entry
        return entry

    def list_grounded(self) -> List[SemanticEntry]:
        """Return entries bound to an operational observable and falsifying experiment."""
        return [e for e in self._entries.values() if e.grounding_status == GroundingStatus.OPERATIONAL_GROUNDED.value]

    def list_ungrounded(self) -> List[SemanticEntry]:
        """Return formally audited entries that lack operational experimental grounding."""
        return [e for e in self._entries.values() if e.grounding_status == GroundingStatus.THEORETICAL_UNGROUNDED.value]
