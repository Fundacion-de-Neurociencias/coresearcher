"""
python/discovery/epistemic_funnel_gate.py - Mechanically Enforced 4-Stage Epistemic Funnel.

Enforces the ordering and invariants documented in
`docs/architecture/EPISTEMIC_PIPELINE_PRINCIPLES.md`:

1. HYGIENE_PREFLIGHT:
   If a `PreflightReport` is attached and its status is not `PASS`, halts immediately
   (`BLOCKED_HYGIENE`) without running downstream formalization.
2. CHEAP_FALSIFICATION:
   Checks fast deterministic Z3 consistency (`FormalAnchor.z3_status != "UNSAT"`) and
   optional `RankedVerificationPlan` affordability. If Z3 refutes the claim (`UNSAT`),
   aborts immediately (`ABORTED_CHEAP_FALSIFICATION`) before spending Lean 4 or lab budget.
3. STATEMENT_FIDELITY:
   Requires:
   - Explicit accounting of human-compressed implicit assumptions (`implicit_assumptions`
     non-empty OR `no_implicit_assumptions_confirmed=True`).
   - Statement audit fidelity in `("EQUIVALENT", "STRONGER")` with `lint_open_unreviewed == 0`.
   - If a `WitnessAuditReport` is attached, `verdict != VACUOUS_RELATIVE_TO_INTENT`.
   Any failure halts with `BLOCKED_FIDELITY_OR_IMPLICIT_ASSUMPTIONS` even if a Lean
   kernel check was provided.
4. LEAN_KERNEL_CERTIFICATION:
   Verifies `formal_trust.assess(trust_evidence)` reaches `KERNEL_CHECKED` or
   `INDEPENDENTLY_REPRODUCED`, and wraps the verdict in an `AuditSeal` enforcing
   independent auditor identity and model-family decoupling (when `model_family` is set).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional, Sequence, Tuple

from python.discovery import formal_trust
from python.discovery.audit_seal import AuditSeal, MetricClaim, ProvenanceClass
from python.discovery.formal_provenance import canonical
from python.discovery.neurosymbolic_friction_loop import FormalAnchor
from python.discovery.preflight_data_gate import PreflightReport, PreflightStatus
from python.discovery.verification_cost_ranker import RankedVerificationPlan
from python.discovery.witness_corollary_audit import WitnessAuditReport, WitnessAuditVerdict

FUNNEL_SCHEMA = "coresearcher.epistemic_funnel/v1"
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class FunnelStage(str, Enum):
    HYGIENE_PREFLIGHT = "HYGIENE_PREFLIGHT"
    CHEAP_FALSIFICATION = "CHEAP_FALSIFICATION"
    STATEMENT_FIDELITY = "STATEMENT_FIDELITY"
    LEAN_KERNEL_CERTIFICATION = "LEAN_KERNEL_CERTIFICATION"


class FunnelDecision(str, Enum):
    CERTIFIED = "CERTIFIED"
    BLOCKED_HYGIENE = "BLOCKED_HYGIENE"
    BLOCKED_UNSPECIFIED_SWARM_OR_BUDGET = "BLOCKED_UNSPECIFIED_SWARM_OR_BUDGET"
    ABORTED_CHEAP_FALSIFICATION = "ABORTED_CHEAP_FALSIFICATION"
    BLOCKED_FIDELITY_OR_IMPLICIT_ASSUMPTIONS = "BLOCKED_FIDELITY_OR_IMPLICIT_ASSUMPTIONS"
    BLOCKED_KERNEL_OR_AUDIT = "BLOCKED_KERNEL_OR_AUDIT"


@dataclass(frozen=True)
class SwarmExecutionContract:
    """Pre-flight Spec-First & budget contract preventing un-specified brute-force swarm launches."""

    spec_sha256: str = ""
    spec_summary: str = ""
    planned_agents: int = 1
    planned_subagents: int = 0
    max_budget_usd: float = 0.0
    estimated_cost_usd: float = 0.0
    max_agents_allowed: int = 8
    frozen_acceptance_criteria: Tuple[str, ...] = ()
    swarm_justification: str = ""

    def __post_init__(self) -> None:
        if self.planned_agents < 1:
            raise ValueError("planned_agents must be >= 1.")
        if self.planned_subagents < 0:
            raise ValueError("planned_subagents must be >= 0.")
        if self.max_agents_allowed < 1:
            raise ValueError("max_agents_allowed must be >= 1.")
        if self.max_budget_usd < 0.0 or self.estimated_cost_usd < 0.0:
            raise ValueError("budget and estimated cost must be non-negative.")

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "SwarmExecutionContract":
        return cls(
            spec_sha256=str(payload.get("spec_sha256", "")),
            spec_summary=str(payload.get("spec_summary", "")),
            planned_agents=int(payload.get("planned_agents", 1)),
            planned_subagents=int(payload.get("planned_subagents", 0)),
            max_budget_usd=float(payload.get("max_budget_usd", 0.0)),
            estimated_cost_usd=float(payload.get("estimated_cost_usd", 0.0)),
            max_agents_allowed=int(payload.get("max_agents_allowed", 8)),
            frozen_acceptance_criteria=tuple(str(c) for c in (payload.get("frozen_acceptance_criteria") or ())),
            swarm_justification=str(payload.get("swarm_justification", "")),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "spec_sha256": self.spec_sha256,
            "spec_summary": self.spec_summary,
            "planned_agents": self.planned_agents,
            "planned_subagents": self.planned_subagents,
            "total_agents": self.planned_agents + self.planned_subagents,
            "max_budget_usd": self.max_budget_usd,
            "estimated_cost_usd": self.estimated_cost_usd,
            "max_agents_allowed": self.max_agents_allowed,
            "frozen_acceptance_criteria": list(self.frozen_acceptance_criteria),
            "swarm_justification": self.swarm_justification,
        }


def verify_spec_first_swarm(contract: SwarmExecutionContract) -> Dict[str, Any]:
    """Validate Spec-First & Anti-Swarm-Bloat contract before multi-agent or costly execution."""
    total_agents = contract.planned_agents + contract.planned_subagents
    is_swarm_or_multi = total_agents > 1 or contract.estimated_cost_usd > 0.0
    blockers: List[str] = []

    has_valid_spec = bool(contract.spec_sha256 and _HEX64.match(contract.spec_sha256.strip()))
    if is_swarm_or_multi and not has_valid_spec:
        blockers.append(
            "Spec-First gate blocked multi-agent/costly execution: a valid 64-hex `spec_sha256` written contract is required before launching agents."
        )
    if is_swarm_or_multi and not contract.frozen_acceptance_criteria:
        blockers.append(
            "Spec-First gate blocked execution: at least one explicit entry in `frozen_acceptance_criteria` is required."
        )
    if is_swarm_or_multi and contract.max_budget_usd <= 0.0:
        blockers.append("Spec-First budget gate blocked execution: explicit `max_budget_usd > 0` ceiling is required.")
    if contract.max_budget_usd > 0.0 and contract.estimated_cost_usd > contract.max_budget_usd:
        blockers.append(
            f"Budget ceiling exceeded: estimated_cost_usd={contract.estimated_cost_usd:.2f} > max_budget_usd={contract.max_budget_usd:.2f}."
        )
    if total_agents > contract.max_agents_allowed and not contract.swarm_justification.strip():
        blockers.append(
            f"Anti-Swarm-Bloat gate blocked {total_agents} total agents (ceiling={contract.max_agents_allowed}) "
            "without explicit `swarm_justification` proving why a Spec + 2-agent pipeline is insufficient."
        )

    passed = len(blockers) == 0
    payload = {
        "schema": "coresearcher.spec_first_swarm_gate/v1",
        "passed": passed,
        "verdict": (
            "APPROVED_SPEC_FIRST_EXECUTION" if passed else FunnelDecision.BLOCKED_UNSPECIFIED_SWARM_OR_BUDGET.value
        ),
        "total_agents": total_agents,
        "has_valid_spec_sha256": has_valid_spec,
        "contract": contract.to_dict(),
        "blockers": blockers,
    }
    payload["sha256_receipt"] = hashlib.sha256(canonical(payload)).hexdigest()
    return payload


@dataclass(frozen=True)
class CapabilityEfficiencyTelemetry:
    """Separates brute-force compute scale from learned capability and self-review."""

    candidates_explored: int = 1
    tokens_consumed: int = 0
    reused_failure_lessons: int = 0
    self_review_revisions: int = 0

    def __post_init__(self) -> None:
        if self.candidates_explored < 1:
            raise ValueError("candidates_explored must be >= 1.")
        if self.tokens_consumed < 0 or self.reused_failure_lessons < 0 or self.self_review_revisions < 0:
            raise ValueError("telemetry counts must be non-negative.")

    @property
    def is_brute_force_heavy(self) -> bool:
        return self.candidates_explored >= 100 and self.reused_failure_lessons == 0

    @property
    def reuse_ratio(self) -> float:
        return round(self.reused_failure_lessons / self.candidates_explored, 6)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "candidates_explored": self.candidates_explored,
            "tokens_consumed": self.tokens_consumed,
            "reused_failure_lessons": self.reused_failure_lessons,
            "self_review_revisions": self.self_review_revisions,
            "is_brute_force_heavy": self.is_brute_force_heavy,
            "reuse_ratio": self.reuse_ratio,
        }


@dataclass(frozen=True)
class FunnelReceipt:
    claim_id: str
    decision: FunnelDecision
    highest_stage_reached: FunnelStage
    stages_passed: Tuple[FunnelStage, ...]
    blockers: Tuple[str, ...]
    implicit_assumptions: Tuple[str, ...]
    trust_rung: Optional[str]
    audit_seal: Optional[Dict[str, Any]]
    receipt_sha256: str
    efficiency_telemetry: Optional[Dict[str, Any]] = None
    schema: str = FUNNEL_SCHEMA

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": self.schema,
            "claim_id": self.claim_id,
            "decision": self.decision.value,
            "highest_stage_reached": self.highest_stage_reached.value,
            "stages_passed": [s.value for s in self.stages_passed],
            "blockers": list(self.blockers),
            "implicit_assumptions": list(self.implicit_assumptions),
            "trust_rung": self.trust_rung,
            "audit_seal": self.audit_seal,
            "efficiency_telemetry": self.efficiency_telemetry,
            "receipt_sha256": self.receipt_sha256,
        }


def _build_receipt(
    claim_id: str,
    decision: FunnelDecision,
    highest: FunnelStage,
    passed: List[FunnelStage],
    blockers: List[str],
    implicit_assumptions: Tuple[str, ...],
    trust_rung: Optional[str],
    audit_seal: Optional[Dict[str, Any]],
    efficiency_telemetry: Optional[Dict[str, Any]] = None,
) -> FunnelReceipt:
    payload = {
        "schema": FUNNEL_SCHEMA,
        "claim_id": claim_id,
        "decision": decision.value,
        "highest_stage_reached": highest.value,
        "stages_passed": [s.value for s in passed],
        "blockers": blockers,
        "implicit_assumptions": list(implicit_assumptions),
        "trust_rung": trust_rung,
        "audit_seal": audit_seal,
        "efficiency_telemetry": efficiency_telemetry,
    }
    digest = hashlib.sha256(canonical(payload)).hexdigest()
    return FunnelReceipt(
        claim_id=claim_id,
        decision=decision,
        highest_stage_reached=highest,
        stages_passed=tuple(passed),
        blockers=tuple(blockers),
        implicit_assumptions=implicit_assumptions,
        trust_rung=trust_rung,
        audit_seal=audit_seal,
        receipt_sha256=digest,
        efficiency_telemetry=efficiency_telemetry,
    )


def evaluate_epistemic_funnel(
    claim_id: str,
    *,
    trust_evidence: Dict[str, Any],
    preflight_report: Optional[PreflightReport] = None,
    formal_anchor: Optional[FormalAnchor] = None,
    verification_plan: Optional[RankedVerificationPlan] = None,
    witness_report: Optional[WitnessAuditReport] = None,
    implicit_assumptions: Optional[Sequence[str]] = None,
    no_implicit_assumptions_confirmed: bool = False,
    generator_id: str = "generator",
    auditor_id: Optional[str] = None,
    auditor_role: str = "VERIFIER_TOOL",
    generator_model_family: Optional[str] = None,
    auditor_model_family: Optional[str] = None,
    capability_telemetry: Optional[CapabilityEfficiencyTelemetry] = None,
    swarm_contract: Optional[SwarmExecutionContract] = None,
    enforce_spec_first: bool = False,
) -> FunnelReceipt:
    """Enforce the 4-stage verification funnel and return a sealed FunnelReceipt."""
    if not claim_id.strip():
        raise ValueError("claim_id must be non-empty.")

    telemetry_dict = capability_telemetry.to_dict() if capability_telemetry is not None else None
    assumptions = tuple(a.strip() for a in (implicit_assumptions or []) if a and a.strip())
    passed: List[FunnelStage] = []

    # --- Stage 1: HYGIENE_PREFLIGHT (including Spec-First & Anti-Swarm-Bloat gate) ---
    if preflight_report is not None and preflight_report.status != PreflightStatus.PASS:
        return _build_receipt(
            claim_id,
            FunnelDecision.BLOCKED_HYGIENE,
            FunnelStage.HYGIENE_PREFLIGHT,
            passed,
            [f"Stage 1 failed: preflight_report.status={preflight_report.status.value}"],
            assumptions,
            None,
            None,
            efficiency_telemetry=telemetry_dict,
        )

    if swarm_contract is not None:
        swarm_chk = verify_spec_first_swarm(swarm_contract)
        if not swarm_chk["passed"]:
            return _build_receipt(
                claim_id,
                FunnelDecision.BLOCKED_UNSPECIFIED_SWARM_OR_BUDGET,
                FunnelStage.HYGIENE_PREFLIGHT,
                passed,
                list(swarm_chk["blockers"]),
                assumptions,
                None,
                None,
                efficiency_telemetry=telemetry_dict,
            )
    elif enforce_spec_first and capability_telemetry is not None and capability_telemetry.is_brute_force_heavy:
        return _build_receipt(
            claim_id,
            FunnelDecision.BLOCKED_UNSPECIFIED_SWARM_OR_BUDGET,
            FunnelStage.HYGIENE_PREFLIGHT,
            passed,
            [
                "Stage 1 blocked brute-force/swarm execution (`is_brute_force_heavy=True`) "
                "without an approved SwarmExecutionContract (`spec_sha256` + `max_budget_usd`)."
            ],
            assumptions,
            None,
            None,
            efficiency_telemetry=telemetry_dict,
        )

    passed.append(FunnelStage.HYGIENE_PREFLIGHT)

    # --- Stage 2: CHEAP_FALSIFICATION ---
    stage2_blockers: List[str] = []
    if formal_anchor is not None and formal_anchor.z3_status == "UNSAT":
        stage2_blockers.append("Stage 2 aborted: Z3 FormalAnchor is UNSAT (claim refuted cheaply).")
    if verification_plan is not None and not verification_plan.affordable:
        stage2_blockers.append(
            f"Stage 2 aborted: verification plan not affordable ({verification_plan.affordability_reason})."
        )
    if stage2_blockers:
        return _build_receipt(
            claim_id,
            FunnelDecision.ABORTED_CHEAP_FALSIFICATION,
            FunnelStage.CHEAP_FALSIFICATION,
            passed,
            stage2_blockers,
            assumptions,
            None,
            None,
        )
    passed.append(FunnelStage.CHEAP_FALSIFICATION)

    # --- Stage 3: STATEMENT_FIDELITY & DECOMPRESSED ASSUMPTIONS ---
    stage3_blockers: List[str] = []
    if not assumptions and not no_implicit_assumptions_confirmed:
        stage3_blockers.append(
            "Stage 3 blocked: implicit human assumptions must be explicitly listed or "
            "no_implicit_assumptions_confirmed=True must be set."
        )

    audit = trust_evidence.get("statement_audit")
    if not isinstance(audit, dict):
        stage3_blockers.append("Stage 3 blocked: trust_evidence.statement_audit is missing.")
    else:
        fidelity = audit.get("fidelity")
        if fidelity not in formal_trust.AUDIT_ACCEPTS:
            stage3_blockers.append(
                f"Stage 3 blocked: statement_audit.fidelity={fidelity!r} not in {list(formal_trust.AUDIT_ACCEPTS)}."
            )
        open_lint = audit.get("lint_open_unreviewed")
        if open_lint != 0:
            stage3_blockers.append(f"Stage 3 blocked: statement_audit.lint_open_unreviewed={open_lint!r} (must be 0).")

    if witness_report is not None and witness_report.verdict == WitnessAuditVerdict.VACUOUS_RELATIVE_TO_INTENT:
        stage3_blockers.append("Stage 3 blocked: witness_report.verdict is VACUOUS_RELATIVE_TO_INTENT.")

    if stage3_blockers:
        return _build_receipt(
            claim_id,
            FunnelDecision.BLOCKED_FIDELITY_OR_IMPLICIT_ASSUMPTIONS,
            FunnelStage.STATEMENT_FIDELITY,
            passed,
            stage3_blockers,
            assumptions,
            None,
            None,
        )
    passed.append(FunnelStage.STATEMENT_FIDELITY)

    # --- Stage 4: LEAN_KERNEL_CERTIFICATION & AUDIT SEAL ---
    assessment = formal_trust.assess(trust_evidence)
    rung = assessment.get("rung")
    stage4_blockers: List[str] = []

    if rung not in (
        formal_trust.TrustRung.KERNEL_CHECKED.value,
        formal_trust.TrustRung.INDEPENDENTLY_REPRODUCED.value,
    ):
        stage4_blockers.append(
            f"Stage 4 blocked: trust rung is {rung!r}; requires KERNEL_CHECKED or INDEPENDENTLY_REPRODUCED "
            f"(stopped_by={assessment.get('stopped_by')})."
        )

    same_family = (
        generator_model_family is not None
        and auditor_model_family is not None
        and generator_model_family.strip().lower() == auditor_model_family.strip().lower()
    )
    if same_family:
        stage4_blockers.append(f"Stage 4 blocked: generator and auditor share model_family {generator_model_family!r}.")

    stmt_sha = (trust_evidence.get("statement") or {}).get("sha256")
    if (
        not stage4_blockers
        and auditor_id
        and auditor_id.strip() != generator_id.strip()
        and auditor_role != "AGENT"
        and isinstance(stmt_sha, str)
    ):
        claim = MetricClaim(
            metric_name="epistemic_funnel_certified",
            value=True,
            provenance=ProvenanceClass.INDEPENDENTLY_AUDITED,
            generator_id=generator_id,
            auditor_id=auditor_id,
            auditor_role=auditor_role,
            evidence_sha256=stmt_sha,
            model_family=auditor_model_family,
            notes=f"rung={rung}",
        )
    else:
        claim = MetricClaim(
            metric_name="epistemic_funnel_certified",
            value=False,
            provenance=ProvenanceClass.SELF_REPORTED,
            generator_id=generator_id,
            model_family=generator_model_family,
            notes=f"rung={rung}; blockers={stage4_blockers or ['missing independent auditor']}",
        )
        if not stage4_blockers:
            stage4_blockers.append("Stage 4 blocked: independent auditor_id distinct from generator_id is required.")

    seal = AuditSeal.build(claim_id, [claim])
    if stage4_blockers:
        return _build_receipt(
            claim_id,
            FunnelDecision.BLOCKED_KERNEL_OR_AUDIT,
            FunnelStage.LEAN_KERNEL_CERTIFICATION,
            passed,
            stage4_blockers,
            assumptions,
            rung,
            seal.to_dict(),
        )

    passed.append(FunnelStage.LEAN_KERNEL_CERTIFICATION)
    return _build_receipt(
        claim_id,
        FunnelDecision.CERTIFIED,
        FunnelStage.LEAN_KERNEL_CERTIFICATION,
        passed,
        [],
        assumptions,
        rung,
        seal.to_dict(),
        efficiency_telemetry=telemetry_dict,
    )
