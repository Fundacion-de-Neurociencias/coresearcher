"""
python/discovery/neurosymbolic_friction_loop.py - Neuro-Symbolic Friction & Re-Audit Loop.

Combines deterministic formal anchoring (Z3) with decoupled adversarial LLM critique
and closed-loop human oversight:
1. Zero-Egress Sovereignty:
   Validates any configured LLM endpoint against `AirGapVerificationGate`
   (`sovereign_epistemic_bunker.py`) so local endpoints (e.g. `http://127.0.0.1:11434`)
   are allowed while cloud harvesters are blocked.
2. Mandatory Formal Anchor (`[0] VERIFICADO FORMALMENTE`):
   Computes or accepts a `FormalAnchor` (Z3 verdict + verified facts + SHA-256) and
   passes it as immutable input to the adversarial critic, preventing the LLM from
   re-debating axioms already settled deterministically on CPU.
3. Model-Family Decoupling:
   Checks `auditor_model.model_family != generator_model.model_family`; if the same
   model family is used for both draft and critique, flags `SAME_MODEL_FAMILY_BLIND_SPOT`
   and prevents claiming independent family-decoupled auditing.
4. Closed Re-Audit Loop on Human Revision:
   When the operator selects `REVISE` and adds a constraint or correction, the loop
   re-runs Z3 AND re-runs `epistemic_audit` before accepting the revised conclusion,
   recording every round in `EpisodicMemory` with `human_decision_sha256`.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

import z3

from python.discovery.audit_seal import AuditSeal, AuditSealError, MetricClaim, ProvenanceClass
from python.discovery.cognitive_memory import (
    EpisodicMemory,
    GroundingStatus,
    JumpRationaleKind,
    OperationalConceptGrounding,
    WorkingMemory,
)
from python.discovery.formal_provenance import canonical
from python.discovery.search_fork_auditor import ForkObstructionKind, PivotStepSpec
from python.discovery.sovereign_epistemic_bunker import AirGapVerificationGate

LOOP_SCHEMA = "coresearcher.neurosymbolic_friction_loop/v1"


@dataclass(frozen=True)
class ModelSpec:
    model_id: str
    model_family: str
    endpoint_url: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.model_id.strip() or not self.model_family.strip():
            raise ValueError("model_id and model_family must be non-empty.")


@dataclass(frozen=True)
class FormalAnchor:
    """Immutable deterministic Z3 verdict passed as mandatory input to the LLM critic."""

    z3_status: str  # "SAT" | "UNSAT" | "UNKNOWN"
    verified_facts: Tuple[str, ...]
    smt_sha256: str
    anchor_sha256: str

    @classmethod
    def from_z3(
        cls,
        constraints: Sequence[z3.BoolRef],
        verified_facts: Optional[Sequence[str]] = None,
    ) -> "FormalAnchor":
        solver = z3.Solver()
        for c in constraints:
            solver.add(c)
        check = solver.check()
        if check == z3.sat:
            status = "SAT"
        elif check == z3.unsat:
            status = "UNSAT"
        else:
            status = "UNKNOWN"

        smt_text = solver.to_smt2()
        smt_sha = hashlib.sha256(smt_text.encode("utf-8")).hexdigest()
        facts = tuple(verified_facts) if verified_facts is not None else tuple(str(c) for c in constraints)
        anchor_payload = {
            "z3_status": status,
            "verified_facts": list(facts),
            "smt_sha256": smt_sha,
        }
        anchor_sha = hashlib.sha256(canonical(anchor_payload)).hexdigest()
        return cls(
            z3_status=status,
            verified_facts=facts,
            smt_sha256=smt_sha,
            anchor_sha256=anchor_sha,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "z3_status": self.z3_status,
            "verified_facts": list(self.verified_facts),
            "smt_sha256": self.smt_sha256,
            "anchor_sha256": self.anchor_sha256,
        }


@dataclass(frozen=True)
class EpistemicAuditOutput:
    unverified_assumptions: Tuple[str, ...]
    methodological_flaws: Tuple[str, ...]
    contradictions_with_anchor: Tuple[str, ...]
    family_decoupled: bool
    warnings: Tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "unverified_assumptions": list(self.unverified_assumptions),
            "methodological_flaws": list(self.methodological_flaws),
            "contradictions_with_anchor": list(self.contradictions_with_anchor),
            "family_decoupled": self.family_decoupled,
            "warnings": list(self.warnings),
        }


def render_with_friction(
    hypothesis: str,
    anchor: FormalAnchor,
    audit: EpistemicAuditOutput,
) -> str:
    """Explicitly render [0] VERIFICADO FORMALMENTE before unverified assumptions."""
    lines: List[str] = [
        "[0] VERIFICADO FORMALMENTE (Anclaje Z3 determinista)",
        f"  - Estado Z3: {anchor.z3_status} (smt_sha256={anchor.smt_sha256[:12]}...)",
    ]
    if anchor.verified_facts:
        for fact in anchor.verified_facts:
            lines.append(f"  - [OK] {fact}")
    else:
        lines.append("  - (sin restricciones formales registradas)")

    lines.append("")
    lines.append("[1] HIPOTESIS Y SUPUESTOS NO VERIFICADOS (Critica Adversarial)")
    lines.append(f"  - Hipotesis: {hypothesis}")
    for assumption in audit.unverified_assumptions:
        lines.append(f"  - [SUPUESTO] {assumption}")
    for flaw in audit.methodological_flaws:
        lines.append(f"  - [FALLO METODOLOGICO] {flaw}")
    for contra in audit.contradictions_with_anchor:
        lines.append(f"  - [CONTRADICCION CON Z3] {contra}")
    for warn in audit.warnings:
        lines.append(f"  - [ADVERTENCIA] {warn}")
    return "\n".join(lines)


# Callable signatures for injectable generator & critic (local Ollama or deterministic test doubles)
DraftFn = Callable[[str, FormalAnchor, Optional[str]], str]
CriticFn = Callable[[str, FormalAnchor], Dict[str, Any]]
ConstraintBuilderFn = Callable[[str, Sequence[z3.BoolRef]], Sequence[z3.BoolRef]]


@dataclass(frozen=True)
class LoopResult:
    session_id: str
    final_status: str  # "ACCEPTED" | "REJECTED" | "MAX_REVISIONS_REACHED"
    final_hypothesis: str
    final_anchor: FormalAnchor
    final_audit: EpistemicAuditOutput
    rendered_output: str
    re_audit_count: int
    audit_seal: Dict[str, Any]
    witness_dict: Dict[str, Any]
    grounding_status: str = GroundingStatus.THEORETICAL_UNGROUNDED.value
    operational_grounding: Optional[Dict[str, Any]] = None
    expert_jump_priors: Tuple[Dict[str, Any], ...] = field(default_factory=tuple)
    search_fork_audit: Optional[Dict[str, Any]] = None


DecisionInput = Union[
    Tuple[str, str],
    Tuple[str, str, Optional[Union[JumpRationaleKind, str]]],
    Dict[str, Any],
]


def _parse_decision_item(
    item: DecisionInput,
) -> Tuple[str, str, Optional[Union[JumpRationaleKind, str]], str, Dict[str, str]]:
    if isinstance(item, dict):
        extra = {
            "naive_approach": str(item.get("naive_approach", "")),
            "obstruction_kind": str(item.get("obstruction_kind", "")),
            "obstruction_summary": str(item.get("obstruction_summary", "")),
        }
        return (
            str(item.get("decision", "")),
            str(item.get("note", "")),
            item.get("jump_rationale"),
            str(item.get("invariant_hint", "")),
            extra,
        )
    if len(item) == 2:
        return item[0], item[1], None, "", {}
    if len(item) == 3:
        return item[0], item[1], item[2], "", {}
    raise ValueError("Decision entry must be a (decision, note) tuple, 3-tuple, or dict.")


class NeuroSymbolicFrictionLoop:
    """Orchestrates Z3 anchoring, model-family-decoupled critique, and closed-loop human revision."""

    def __init__(
        self,
        session_id: str,
        generator_model: ModelSpec,
        auditor_model: ModelSpec,
        draft_fn: DraftFn,
        critic_fn: CriticFn,
        airgap_gate: Optional[AirGapVerificationGate] = None,
        max_revisions: int = 5,
    ) -> None:
        self.session_id = session_id
        self.generator_model = generator_model
        self.auditor_model = auditor_model
        self.draft_fn = draft_fn
        self.critic_fn = critic_fn
        self.gate = airgap_gate or AirGapVerificationGate()
        self.max_revisions = max_revisions
        self.working = WorkingMemory(session_id=session_id)
        self.episodic = EpisodicMemory(session_id=session_id)

        for spec in (generator_model, auditor_model):
            if spec.endpoint_url:
                self.gate.verify_target_endpoint(spec.endpoint_url)

    def _run_audit(self, hypothesis: str, anchor: FormalAnchor) -> EpistemicAuditOutput:
        raw = self.critic_fn(hypothesis, anchor)
        same_family = (
            self.generator_model.model_family.strip().lower() == self.auditor_model.model_family.strip().lower()
        )
        warnings: List[str] = list(raw.get("warnings", []))
        if same_family:
            warnings.append(
                f"SAME_MODEL_FAMILY_BLIND_SPOT: generator and auditor share model_family "
                f"{self.generator_model.model_family!r}."
            )
        if anchor.z3_status == "UNSAT":
            warnings.append("Z3_UNSAT: formal constraints are mutually inconsistent.")

        return EpistemicAuditOutput(
            unverified_assumptions=tuple(raw.get("unverified_assumptions", [])),
            methodological_flaws=tuple(raw.get("methodological_flaws", [])),
            contradictions_with_anchor=tuple(raw.get("contradictions_with_anchor", [])),
            family_decoupled=not same_family,
            warnings=tuple(warnings),
        )

    def run(
        self,
        prompt: str,
        initial_constraints: Sequence[z3.BoolRef],
        decisions: Sequence[DecisionInput],
        *,
        operator_id: str = "operator",
        constraint_builder: Optional[ConstraintBuilderFn] = None,
        operational_grounding: Optional[OperationalConceptGrounding] = None,
        require_operational_grounding: bool = False,
    ) -> LoopResult:
        """Execute the loop given a sequence of operator decisions.

        Each decision entry may be `(decision, note)`, `(decision, note, jump_rationale)`,
        or a dict with keys `decision`, `note`, optional `jump_rationale`, and `invariant_hint`.
        Every `"REVISE"` updates constraints, re-evaluates Z3, re-runs the adversarial
        audit, and records the round in `EpisodicMemory`.
        """
        if operational_grounding is not None:
            if not operational_grounding.verify_integrity():
                raise AuditSealError("OperationalConceptGrounding SHA-256 verification failed.")
            grounding_status = GroundingStatus.OPERATIONAL_GROUNDED.value
            grounding_dict: Optional[Dict[str, Any]] = operational_grounding.to_dict()
        else:
            if require_operational_grounding:
                raise AuditSealError("OperationalConceptGrounding is required when require_operational_grounding=True.")
            grounding_status = GroundingStatus.THEORETICAL_UNGROUNDED.value
            grounding_dict = None

        constraints: List[z3.BoolRef] = list(initial_constraints)
        anchor = FormalAnchor.from_z3(constraints)
        hypothesis = self.draft_fn(prompt, anchor, None)
        audit = self._run_audit(hypothesis, anchor)
        self.working.update(hypothesis, [str(c) for c in constraints], anchor.to_dict())

        re_audit_count = 0
        final_status = "MAX_REVISIONS_REACHED"
        pivots: List[PivotStepSpec] = [
            PivotStepSpec(
                step_id="init",
                description=hypothesis,
                is_auxiliary_jump=False,
                parent_step_ids=(),
                verified_deductively=(anchor.z3_status != "UNSAT"),
            )
        ]

        for idx, decision_item in enumerate(decisions):
            decision_raw, note, jump_rationale, invariant_hint, fork_meta = _parse_decision_item(decision_item)
            decision = decision_raw.strip().upper()
            if decision == "S":
                decision = "ACCEPT"
            elif decision == "N":
                decision = "REJECT"

            if decision in ("ACCEPT", "REJECT"):
                self.episodic.record_round(
                    hypothesis=hypothesis,
                    formal_anchor=anchor.to_dict(),
                    epistemic_audit=audit.to_dict(),
                    operator_id=operator_id,
                    operator_decision=decision,
                    operator_input=note,
                    re_audited=(re_audit_count > 0),
                    jump_rationale=jump_rationale,
                    invariant_hint=invariant_hint,
                )
                final_status = "ACCEPTED" if decision == "ACCEPT" else "REJECTED"
                break

            if decision == "REVISE":
                prev_hypothesis = hypothesis
                prev_anchor = anchor
                prev_audit = audit
                self.episodic.record_round(
                    hypothesis=hypothesis,
                    formal_anchor=anchor.to_dict(),
                    epistemic_audit=audit.to_dict(),
                    operator_id=operator_id,
                    operator_decision="REVISE",
                    operator_input=note,
                    re_audited=(re_audit_count > 0),
                    jump_rationale=jump_rationale,
                    invariant_hint=invariant_hint,
                )
                if re_audit_count >= self.max_revisions:
                    final_status = "MAX_REVISIONS_REACHED"
                    break

                if constraint_builder is not None:
                    constraints = list(constraint_builder(note, constraints))
                anchor = FormalAnchor.from_z3(constraints)
                hypothesis = self.draft_fn(prompt, anchor, note)
                audit = self._run_audit(hypothesis, anchor)
                re_audit_count += 1
                next_step_id = f"rev-{re_audit_count}"
                rationale_str = (
                    jump_rationale.value
                    if isinstance(jump_rationale, JumpRationaleKind)
                    else (str(jump_rationale).strip().upper() if jump_rationale is not None else None)
                )
                if pivots and not pivots[-1].verified_deductively:
                    pivots.pop()
                parent_ids: Tuple[str, ...] = (pivots[-1].step_id,) if pivots else ()
                pivots.append(
                    PivotStepSpec(
                        step_id=next_step_id,
                        description=hypothesis,
                        is_auxiliary_jump=True,
                        parent_step_ids=parent_ids,
                        verified_deductively=(anchor.z3_status != "UNSAT"),
                        jump_rationale=rationale_str,
                    )
                )

                obs_summary = fork_meta.get("obstruction_summary") or ""
                obs_kind = fork_meta.get("obstruction_kind") or ""
                if not obs_summary:
                    if prev_anchor.z3_status == "UNSAT":
                        obs_summary = "Prior constraint set was Z3 UNSAT."
                        obs_kind = obs_kind or ForkObstructionKind.Z3_UNSAT_CORE.value
                    elif prev_audit.contradictions_with_anchor:
                        obs_summary = "; ".join(prev_audit.contradictions_with_anchor)
                        obs_kind = obs_kind or ForkObstructionKind.COUNTEREXAMPLE_WITNESS.value
                    elif prev_audit.methodological_flaws:
                        obs_summary = "; ".join(prev_audit.methodological_flaws)
                        obs_kind = obs_kind or ForkObstructionKind.EMPIRICAL_FAILURE.value
                    elif note.strip():
                        obs_summary = note.strip()
                        obs_kind = obs_kind or ForkObstructionKind.EMPIRICAL_FAILURE.value

                if obs_summary:
                    self.episodic.record_fork(
                        road_id=f"fork-{re_audit_count}",
                        naive_approach=fork_meta.get("naive_approach") or prev_hypothesis,
                        obstruction_kind=obs_kind or ForkObstructionKind.EMPIRICAL_FAILURE,
                        obstruction_summary=obs_summary,
                        obstruction_witness_sha256=prev_anchor.anchor_sha256,
                        unblocked_pivot_id=next_step_id,
                    )

                self.working.update(
                    hypothesis,
                    [str(c) for c in constraints],
                    anchor.to_dict(),
                    increment_revision=True,
                )
            else:
                raise ValueError(f"Unsupported operator decision: {decision_raw!r}")

        rendered = render_with_friction(hypothesis, anchor, audit)
        fork_report = self.episodic.audit_search_forks(pivots, require_motivated_jumps=False)
        witness_dict = self.episodic.to_witness_dict()
        jump_priors = tuple(witness_dict.get("expert_jump_priors", ()))

        if audit.family_decoupled and anchor.z3_status != "UNSAT":
            claim = MetricClaim(
                metric_name="neurosymbolic_audit_passed",
                value=(final_status == "ACCEPTED"),
                provenance=ProvenanceClass.INDEPENDENTLY_AUDITED,
                generator_id=self.generator_model.model_id,
                auditor_id=self.auditor_model.model_id,
                auditor_role="VERIFIER_TOOL",
                evidence_sha256=witness_dict["witness_sha256"],
                model_family=self.auditor_model.model_family,
                notes=f"z3_status={anchor.z3_status}, re_audits={re_audit_count}, grounding={grounding_status}",
            )
        else:
            claim = MetricClaim(
                metric_name="neurosymbolic_audit_passed",
                value=(final_status == "ACCEPTED"),
                provenance=ProvenanceClass.SELF_REPORTED,
                generator_id=self.generator_model.model_id,
                model_family=self.generator_model.model_family,
                notes=(
                    f"family_decoupled={audit.family_decoupled}, z3_status={anchor.z3_status}, "
                    f"grounding={grounding_status}"
                ),
            )
        seal_dict = AuditSeal.build(self.session_id, [claim]).to_dict()

        return LoopResult(
            session_id=self.session_id,
            final_status=final_status,
            final_hypothesis=hypothesis,
            final_anchor=anchor,
            final_audit=audit,
            rendered_output=rendered,
            re_audit_count=re_audit_count,
            audit_seal=seal_dict,
            witness_dict=witness_dict,
            grounding_status=grounding_status,
            operational_grounding=grounding_dict,
            expert_jump_priors=jump_priors,
            search_fork_audit=fork_report.to_dict(),
        )
