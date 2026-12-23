"""
python/discovery/search_fork_auditor.py - Search-Fork Provenance & Unmotivated-Jump ("Rabbit-in-Hat") Auditor (ADR-DISCOVERY-208).

Addresses Terence Tao's Open Explanation Invariant for AI-generated proofs and discoveries:
a formally verified 5-page proof can still be genetically opaque ("pulling a rabbit out of
a hat") if it omits the backtracking forks and dead-end obstructions that forced each auxiliary
lemma or representation shift.

Contracts:
- RoadNotTakenRecord:
    Records (naive_approach -> obstruction_kind + obstruction_witness_sha256 -> unblocked_pivot_id)
    with canonical SHA-256 integrity (`fork_sha256`).
- PivotStepSpec:
    Represents a step in the winning derivation DAG (`is_auxiliary_jump=True` marks non-obvious
    auxiliary constructions, lemmas, or representation switches that require genetic motivation).
- SearchForkAuditor.audit(spec):
    Validates DAG acyclicity, reference integrity, witness SHA-256 integrity, and non-triviality.
    Flags any unmotivated auxiliary pivot as `VERIFIED_UNMOTIVATED_JUMP` (`passed=False`).
    Builds `story_outline` ordering each fork (failed naive road -> witness -> motivated pivot).
- summarize_search_forks_from_objects(objects):
    Scans `.crpkg` packaged objects for `epistemic_witness/v1` (with `roads_not_taken`) and
    `search_fork_audit/v1` artifacts to embed tamper-evident `search_fork_provenance`.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from python.discovery.formal_provenance import canonical

FORK_AUDIT_SCHEMA = "coresearcher.search_fork_audit/v1"
FORK_RECORD_SCHEMA = "coresearcher.road_not_taken/v1"
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _sha256_canonical(payload: Any) -> str:
    return hashlib.sha256(canonical(payload)).hexdigest()


class ForkObstructionKind(str, Enum):
    Z3_UNSAT_CORE = "Z3_UNSAT_CORE"
    COUNTEREXAMPLE_WITNESS = "COUNTEREXAMPLE_WITNESS"
    GRAVEYARD_REFUTATION = "GRAVEYARD_REFUTATION"
    ANTI_EPICYCLE_REJECTION = "ANTI_EPICYCLE_REJECTION"
    EMPIRICAL_FAILURE = "EMPIRICAL_FAILURE"
    ASYMPTOTIC_BARRIER = "ASYMPTOTIC_BARRIER"


class ForkVerdict(str, Enum):
    GENETICALLY_EXPLAINED_DERIVATION = "GENETICALLY_EXPLAINED_DERIVATION"
    VERIFIED_UNMOTIVATED_JUMP = "VERIFIED_UNMOTIVATED_JUMP"
    BROKEN_FORK_PROVENANCE = "BROKEN_FORK_PROVENANCE"
    TRIVIAL_LINEAR_CHAIN = "TRIVIAL_LINEAR_CHAIN"


@dataclass(frozen=True)
class RoadNotTakenRecord:
    """One closed search branch that motivated an auxiliary pivot or representation shift."""

    road_id: str
    naive_approach: str
    obstruction_kind: ForkObstructionKind
    obstruction_summary: str
    obstruction_witness_sha256: str
    unblocked_pivot_id: str
    fork_sha256: str = ""

    def __post_init__(self) -> None:
        if not self.road_id.strip():
            raise ValueError("road_id must be non-empty.")
        if not self.naive_approach.strip():
            raise ValueError("naive_approach must be non-empty.")
        if not self.obstruction_summary.strip():
            raise ValueError("obstruction_summary must be non-empty.")
        if not self.unblocked_pivot_id.strip():
            raise ValueError("unblocked_pivot_id must be non-empty.")
        if not _HEX64.match(self.obstruction_witness_sha256):
            raise ValueError("obstruction_witness_sha256 must be a valid 64-char lowercase hex SHA-256.")
        if not isinstance(self.obstruction_kind, ForkObstructionKind):
            object.__setattr__(
                self, "obstruction_kind", ForkObstructionKind(str(self.obstruction_kind).strip().upper())
            )
        if not self.fork_sha256:
            object.__setattr__(self, "fork_sha256", self.compute_sha256())

    def _payload(self) -> Dict[str, Any]:
        return {
            "schema": FORK_RECORD_SCHEMA,
            "road_id": self.road_id,
            "naive_approach": self.naive_approach,
            "obstruction_kind": self.obstruction_kind.value,
            "obstruction_summary": self.obstruction_summary,
            "obstruction_witness_sha256": self.obstruction_witness_sha256,
            "unblocked_pivot_id": self.unblocked_pivot_id,
        }

    def compute_sha256(self) -> str:
        return _sha256_canonical(self._payload())

    def verify_integrity(self) -> bool:
        return bool(_HEX64.match(self.fork_sha256)) and self.fork_sha256 == self.compute_sha256()

    def to_dict(self) -> Dict[str, Any]:
        data = self._payload()
        data["fork_sha256"] = self.fork_sha256
        return data

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "RoadNotTakenRecord":
        kind_raw = payload.get("obstruction_kind", "")
        kind = (
            kind_raw
            if isinstance(kind_raw, ForkObstructionKind)
            else ForkObstructionKind(str(kind_raw).strip().upper())
        )
        return cls(
            road_id=str(payload.get("road_id", "")),
            naive_approach=str(payload.get("naive_approach", "")),
            obstruction_kind=kind,
            obstruction_summary=str(payload.get("obstruction_summary", "")),
            obstruction_witness_sha256=str(payload.get("obstruction_witness_sha256", "")),
            unblocked_pivot_id=str(payload.get("unblocked_pivot_id", "")),
            fork_sha256=str(payload.get("fork_sha256", "")),
        )


@dataclass(frozen=True)
class PivotStepSpec:
    """One step in the winning derivation DAG."""

    step_id: str
    description: str
    is_auxiliary_jump: bool = True
    parent_step_ids: Tuple[str, ...] = field(default_factory=tuple)
    verified_deductively: bool = True
    jump_rationale: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.step_id.strip():
            raise ValueError("step_id must be non-empty.")
        if not self.description.strip():
            raise ValueError("description must be non-empty.")
        if not isinstance(self.parent_step_ids, tuple):
            object.__setattr__(self, "parent_step_ids", tuple(str(p) for p in self.parent_step_ids))

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["parent_step_ids"] = list(self.parent_step_ids)
        return d

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "PivotStepSpec":
        return cls(
            step_id=str(payload.get("step_id", "")),
            description=str(payload.get("description", "")),
            is_auxiliary_jump=bool(payload.get("is_auxiliary_jump", True)),
            parent_step_ids=tuple(str(p) for p in (payload.get("parent_step_ids") or ())),
            verified_deductively=bool(payload.get("verified_deductively", True)),
            jump_rationale=payload.get("jump_rationale"),
        )


@dataclass(frozen=True)
class SearchForkAuditSpec:
    """Input specification for SearchForkAuditor.audit."""

    audit_id: str
    pivots: List[PivotStepSpec]
    roads_not_taken: List[RoadNotTakenRecord] = field(default_factory=list)
    require_motivated_jumps: bool = True

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "SearchForkAuditSpec":
        pivots = [
            p if isinstance(p, PivotStepSpec) else PivotStepSpec.from_dict(dict(p))
            for p in (payload.get("pivots") or ())
        ]
        roads = [
            r if isinstance(r, RoadNotTakenRecord) else RoadNotTakenRecord.from_dict(dict(r))
            for r in (payload.get("roads_not_taken") or ())
        ]
        return cls(
            audit_id=str(payload.get("audit_id", "search-fork-audit")),
            pivots=pivots,
            roads_not_taken=roads,
            require_motivated_jumps=bool(payload.get("require_motivated_jumps", True)),
        )


@dataclass(frozen=True)
class SearchForkAuditReport:
    """Deterministic audit report separating motivated discoveries from unmotivated 'rabbit-in-hat' jumps."""

    audit_id: str
    verdict: ForkVerdict
    passed: bool
    total_pivots: int
    auxiliary_jump_count: int
    motivated_jump_count: int
    unmotivated_jump_ids: List[str]
    roads_not_taken_count: int
    motivational_coverage_ratio: float
    story_outline: List[Dict[str, Any]]
    blocking_reasons: List[str]
    sha256_receipt: str
    schema: str = FORK_AUDIT_SCHEMA

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": self.schema,
            "audit_id": self.audit_id,
            "verdict": self.verdict.value,
            "passed": self.passed,
            "total_pivots": self.total_pivots,
            "auxiliary_jump_count": self.auxiliary_jump_count,
            "motivated_jump_count": self.motivated_jump_count,
            "unmotivated_jump_ids": list(self.unmotivated_jump_ids),
            "roads_not_taken_count": self.roads_not_taken_count,
            "motivational_coverage_ratio": self.motivational_coverage_ratio,
            "story_outline": list(self.story_outline),
            "blocking_reasons": list(self.blocking_reasons),
            "sha256_receipt": self.sha256_receipt,
        }


def _has_cycle(pivots: Sequence[PivotStepSpec]) -> bool:
    adj: Dict[str, Tuple[str, ...]] = {p.step_id: p.parent_step_ids for p in pivots}
    state: Dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done

    def dfs(node: str) -> bool:
        st = state.get(node, 0)
        if st == 1:
            return True
        if st == 2:
            return False
        state[node] = 1
        for parent in adj.get(node, ()):
            if dfs(parent):
                return True
        state[node] = 2
        return False

    return any(dfs(p.step_id) for p in pivots if state.get(p.step_id, 0) == 0)


class SearchForkAuditor:
    """Audits whether every auxiliary jump in a proof/discovery is genetically motivated by closed search forks."""

    @staticmethod
    def audit(spec: SearchForkAuditSpec) -> SearchForkAuditReport:
        if not spec.audit_id.strip():
            raise ValueError("audit_id must be non-empty.")

        blocking: List[str] = []
        if not spec.pivots:
            blocking.append("SearchForkAuditSpec requires at least one pivot step.")
            body = {"audit_id": spec.audit_id, "verdict": ForkVerdict.BROKEN_FORK_PROVENANCE.value}
            return SearchForkAuditReport(
                audit_id=spec.audit_id,
                verdict=ForkVerdict.BROKEN_FORK_PROVENANCE,
                passed=False,
                total_pivots=0,
                auxiliary_jump_count=0,
                motivated_jump_count=0,
                unmotivated_jump_ids=[],
                roads_not_taken_count=len(spec.roads_not_taken),
                motivational_coverage_ratio=0.0,
                story_outline=[],
                blocking_reasons=blocking,
                sha256_receipt=_sha256_canonical(body),
            )

        by_id: Dict[str, PivotStepSpec] = {}
        for p in spec.pivots:
            if p.step_id in by_id:
                blocking.append(f"Duplicate pivot step_id: {p.step_id!r}.")
            by_id[p.step_id] = p

        for p in spec.pivots:
            for parent_id in p.parent_step_ids:
                if parent_id == p.step_id:
                    blocking.append(f"Pivot {p.step_id!r} references itself as parent.")
                elif parent_id not in by_id:
                    blocking.append(f"Pivot {p.step_id!r} references unknown parent_step_id {parent_id!r}.")
            if not p.verified_deductively:
                blocking.append(f"Pivot {p.step_id!r} is not deductively verified.")

        if not blocking and _has_cycle(spec.pivots):
            blocking.append("Pivot parent_step_ids form a cycle; derivation graph must be acyclic.")

        roads_by_id: Set[str] = set()
        forks_for_pivot: Dict[str, List[RoadNotTakenRecord]] = defaultdict(list)
        for r in spec.roads_not_taken:
            if r.road_id in roads_by_id:
                blocking.append(f"Duplicate road_id: {r.road_id!r}.")
            roads_by_id.add(r.road_id)
            if not r.verify_integrity():
                blocking.append(f"RoadNotTakenRecord {r.road_id!r} failed fork_sha256 integrity check.")
            if r.unblocked_pivot_id not in by_id:
                blocking.append(
                    f"RoadNotTakenRecord {r.road_id!r} points to unknown unblocked_pivot_id {r.unblocked_pivot_id!r}."
                )
            else:
                target_pivot = by_id[r.unblocked_pivot_id]
                if r.naive_approach.strip().lower() == target_pivot.description.strip().lower():
                    blocking.append(
                        f"RoadNotTakenRecord {r.road_id!r} restates pivot {target_pivot.step_id!r} identically without a distinct fork."
                    )
                forks_for_pivot[r.unblocked_pivot_id].append(r)

        if blocking:
            aux_count = sum(1 for p in spec.pivots if p.is_auxiliary_jump)
            body = {
                "audit_id": spec.audit_id,
                "verdict": ForkVerdict.BROKEN_FORK_PROVENANCE.value,
                "blocking": blocking,
            }
            return SearchForkAuditReport(
                audit_id=spec.audit_id,
                verdict=ForkVerdict.BROKEN_FORK_PROVENANCE,
                passed=False,
                total_pivots=len(spec.pivots),
                auxiliary_jump_count=aux_count,
                motivated_jump_count=0,
                unmotivated_jump_ids=[],
                roads_not_taken_count=len(spec.roads_not_taken),
                motivational_coverage_ratio=0.0,
                story_outline=[],
                blocking_reasons=blocking,
                sha256_receipt=_sha256_canonical(body),
            )

        aux_pivots = [p for p in spec.pivots if p.is_auxiliary_jump]
        motivated_count = 0
        unmotivated_ids: List[str] = []
        for p in aux_pivots:
            if forks_for_pivot.get(p.step_id):
                motivated_count += 1
            else:
                unmotivated_ids.append(p.step_id)
                blocking.append(
                    f"Unmotivated auxiliary jump {p.step_id!r} ('rabbit out of a hat'): "
                    "verified deductively, but no closed RoadNotTakenRecord motivates why this pivot was needed."
                )

        aux_count = len(aux_pivots)
        coverage = round(motivated_count / aux_count, 4) if aux_count > 0 else 1.0

        if aux_count == 0 and not spec.roads_not_taken:
            verdict = ForkVerdict.TRIVIAL_LINEAR_CHAIN
            passed = True
        elif unmotivated_ids:
            verdict = ForkVerdict.VERIFIED_UNMOTIVATED_JUMP
            passed = not spec.require_motivated_jumps
        else:
            verdict = ForkVerdict.GENETICALLY_EXPLAINED_DERIVATION
            passed = True

        story_outline: List[Dict[str, Any]] = []
        for p in spec.pivots:
            linked_forks = [
                {
                    "road_id": f.road_id,
                    "naive_approach": f.naive_approach,
                    "obstruction_kind": f.obstruction_kind.value,
                    "obstruction_summary": f.obstruction_summary,
                    "obstruction_witness_sha256": f.obstruction_witness_sha256,
                    "fork_sha256": f.fork_sha256,
                }
                for f in forks_for_pivot.get(p.step_id, [])
            ]
            story_outline.append(
                {
                    "step_id": p.step_id,
                    "description": p.description,
                    "is_auxiliary_jump": p.is_auxiliary_jump,
                    "parent_step_ids": list(p.parent_step_ids),
                    "jump_rationale": p.jump_rationale,
                    "motivated": (not p.is_auxiliary_jump) or bool(linked_forks),
                    "forks_leading_here": linked_forks,
                }
            )

        receipt_body = {
            "schema": FORK_AUDIT_SCHEMA,
            "audit_id": spec.audit_id,
            "verdict": verdict.value,
            "passed": passed,
            "aux_count": aux_count,
            "motivated_count": motivated_count,
            "unmotivated_ids": unmotivated_ids,
            "road_hashes": sorted(r.fork_sha256 for r in spec.roads_not_taken),
        }
        return SearchForkAuditReport(
            audit_id=spec.audit_id,
            verdict=verdict,
            passed=passed,
            total_pivots=len(spec.pivots),
            auxiliary_jump_count=aux_count,
            motivated_jump_count=motivated_count,
            unmotivated_jump_ids=unmotivated_ids,
            roads_not_taken_count=len(spec.roads_not_taken),
            motivational_coverage_ratio=coverage,
            story_outline=story_outline,
            blocking_reasons=blocking,
            sha256_receipt=_sha256_canonical(receipt_body),
        )


def summarize_search_forks_from_objects(objects: Dict[str, bytes]) -> Optional[Dict[str, Any]]:
    """Inspect packaged `.crpkg` object blobs for search-fork provenance or witness artifacts."""
    total_roads = 0
    motivated_jumps = 0
    unmotivated_jumps = 0
    audit_verdicts: List[str] = []
    fork_hashes: List[str] = []

    for sha in sorted(objects):
        raw = objects[sha]
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue

        schema = doc.get("schema")
        if schema == "coresearcher.epistemic_witness/v1":
            roads = doc.get("roads_not_taken")
            fork_audit = doc.get("search_fork_audit")
            if isinstance(roads, list) and roads:
                total_roads += len(roads)
                for r in roads:
                    if isinstance(r, dict) and isinstance(r.get("fork_sha256"), str):
                        fork_hashes.append(r["fork_sha256"])
                if isinstance(fork_audit, dict) and "verdict" in fork_audit:
                    audit_verdicts.append(str(fork_audit["verdict"]))
                    motivated_jumps += int(fork_audit.get("motivated_jump_count", 0))
                    unmotivated_jumps += len(fork_audit.get("unmotivated_jump_ids", []))
                else:
                    audit_verdicts.append(ForkVerdict.GENETICALLY_EXPLAINED_DERIVATION.value)
                    motivated_jumps += len(roads)
            elif isinstance(fork_audit, dict) and "verdict" in fork_audit:
                audit_verdicts.append(str(fork_audit["verdict"]))
                motivated_jumps += int(fork_audit.get("motivated_jump_count", 0))
                unmotivated_jumps += len(fork_audit.get("unmotivated_jump_ids", []))
        elif schema == FORK_AUDIT_SCHEMA and "verdict" in doc:
            audit_verdicts.append(str(doc["verdict"]))
            total_roads += int(doc.get("roads_not_taken_count", 0))
            motivated_jumps += int(doc.get("motivated_jump_count", 0))
            unmotivated_jumps += len(doc.get("unmotivated_jump_ids", []))
            if isinstance(doc.get("sha256_receipt"), str):
                fork_hashes.append(doc["sha256_receipt"])

    if not audit_verdicts and total_roads == 0:
        return None

    if ForkVerdict.BROKEN_FORK_PROVENANCE.value in audit_verdicts:
        overall = ForkVerdict.BROKEN_FORK_PROVENANCE.value
    elif ForkVerdict.VERIFIED_UNMOTIVATED_JUMP.value in audit_verdicts or unmotivated_jumps > 0:
        overall = ForkVerdict.VERIFIED_UNMOTIVATED_JUMP.value
    elif total_roads > 0 or ForkVerdict.GENETICALLY_EXPLAINED_DERIVATION.value in audit_verdicts:
        overall = ForkVerdict.GENETICALLY_EXPLAINED_DERIVATION.value
    else:
        overall = ForkVerdict.TRIVIAL_LINEAR_CHAIN.value

    return {
        "overall_status": overall,
        "total_roads_not_taken": total_roads,
        "motivated_jumps": motivated_jumps,
        "unmotivated_jumps": unmotivated_jumps,
        "audit_verdicts": sorted(set(audit_verdicts)),
        "fork_hashes": sorted(set(fork_hashes)),
    }
