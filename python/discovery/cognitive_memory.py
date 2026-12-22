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
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from python.discovery.audit_seal import AuditSeal, AuditSealError
from python.discovery.formal_provenance import canonical

WITNESS_SCHEMA = "coresearcher.epistemic_witness/v1"


def _sha256_canonical(data: Any) -> str:
    return hashlib.sha256(canonical(data)).hexdigest()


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

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class EpisodicMemory:
    """Append-only episodic trace of audited sessions, exportable as an epistemic witness."""

    def __init__(self, session_id: str) -> None:
        if not session_id.strip():
            raise ValueError("session_id must be non-empty.")
        self.session_id = session_id
        self._events: List[EpisodicEvent] = []

    @property
    def events(self) -> Tuple[EpisodicEvent, ...]:
        return tuple(self._events)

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
    ) -> EpisodicEvent:
        if operator_decision not in ("ACCEPT", "REJECT", "REVISE"):
            raise ValueError("operator_decision must be 'ACCEPT', 'REJECT', or 'REVISE'.")
        ts = timestamp or datetime.now(timezone.utc).isoformat(timespec="seconds")
        decision_payload = {
            "session_id": self.session_id,
            "round_index": len(self._events),
            "timestamp": ts,
            "operator_id": operator_id,
            "operator_decision": operator_decision,
            "operator_input": operator_input,
            "formal_anchor_sha256": formal_anchor.get("anchor_sha256", ""),
        }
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
        )
        self._events.append(event)
        return event

    def to_witness_dict(self) -> Dict[str, Any]:
        body = {
            "schema": WITNESS_SCHEMA,
            "session_id": self.session_id,
            "round_count": len(self._events),
            "rounds": [e.to_dict() for e in self._events],
        }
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
    ) -> SemanticEntry:
        if not seal.verify_integrity():
            raise AuditSealError("Cannot promote claim: AuditSeal integrity verification failed.")
        promotable, blockers = seal.promote_to_verified()
        if not promotable:
            raise AuditSealError(
                "Cannot promote unverified or self-reported claim to SemanticMemory: " + "; ".join(blockers)
            )
        ts = promoted_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
        entry = SemanticEntry(
            claim_id=claim_id,
            statement=statement,
            audit_seal_sha256=seal.seal_sha256,
            promoted_at=ts,
        )
        self._entries[claim_id] = entry
        return entry
