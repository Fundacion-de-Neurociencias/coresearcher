"""
python/discovery/counterexample_gate.py - Constructive Counterexample & Definition-Invariance Gate (ADR-DISCOVERY-210).

Prevents unverified or statement-drifted "breakthrough counterexample" claims (such as claiming a
counterexample to a famous mathematical conjecture without independent kernel verification or after
silently formalizing a weakened statement):
1. Constructive Explicit Witness: demands concrete witness payload + independent evaluation check
   (rejecting `PURE_EXISTENTIAL_UNWITNESSED` stubs, tampered SHA-256 hashes, and Lean kernel runs
   with `sorryAx` or unauthorized axioms via `formal_trust.kernel_check_reasons`).
2. Statement / Definition Invariance: validates SHA-256 binding between original problem statement
   and formalized negation, refuses `dropped_hypotheses`, `weakened_ambient_space`,
   `quantifier_flip_detected`, and missing `original_hypotheses` satisfaction, plus optional Lean
   bi-implication `equivalence_kernel_check`.
3. Optional Built-in Exact Numeric Counterexample Cross-Check: if `numeric_predicate_expr` and
   `numeric_samples` are provided, evaluates them using exact Python arithmetic (`ExactnessBailoutGuard`)
   so arithmetic/wraparound illusions cannot masquerade as counterexamples.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from python.discovery import formal_trust
from python.discovery.audit_seal import AuditSeal, MetricClaim, ProvenanceClass
from python.discovery.exactness_bailout_guard import ExactnessBailoutGuard, ExpressionExactnessSpec
from python.discovery.formal_provenance import sha256_canonical

COUNTEREXAMPLE_SCHEMA = "coresearcher.counterexample_gate/v1"
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class CounterexampleConstructivityKind(str, Enum):
    EXPLICIT_EVALUABLE_TERM = "EXPLICIT_EVALUABLE_TERM"
    FINITE_SAT_MODEL = "FINITE_SAT_MODEL"
    KIRBY_TOPOLOGICAL_INVARIANT_CERT = "KIRBY_TOPOLOGICAL_INVARIANT_CERT"
    LEAN_CONSTRUCTIVE_WITNESS = "LEAN_CONSTRUCTIVE_WITNESS"
    PURE_EXISTENTIAL_UNWITNESSED = "PURE_EXISTENTIAL_UNWITNESSED"


class CounterexampleVerdict(str, Enum):
    VERIFIED_CONSTRUCTIVE_COUNTEREXAMPLE = "VERIFIED_CONSTRUCTIVE_COUNTEREXAMPLE"
    REJECTED_STATEMENT_DRIFT_OR_DROPPED_HYPOTHESIS = "REJECTED_STATEMENT_DRIFT_OR_DROPPED_HYPOTHESIS"
    REJECTED_NONCONSTRUCTIVE_OR_UNVERIFIED_WITNESS = "REJECTED_NONCONSTRUCTIVE_OR_UNVERIFIED_WITNESS"
    REJECTED_TAMPERED_OR_INVALID_SPEC = "REJECTED_TAMPERED_OR_INVALID_SPEC"


@dataclass(frozen=True)
class StatementEquivalenceSpec:
    original_problem_id: str
    original_statement_sha256: str
    formalized_negation_sha256: str
    original_hypotheses: Tuple[str, ...]
    verified_witness_hypotheses: Tuple[str, ...]
    dropped_hypotheses: Tuple[str, ...] = ()
    weakened_ambient_space: bool = False
    quantifier_flip_detected: bool = False
    equivalence_kernel_check: Optional[Dict[str, Any]] = None

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "StatementEquivalenceSpec":
        eq_kc = payload.get("equivalence_kernel_check")
        return cls(
            original_problem_id=str(payload.get("original_problem_id", "")),
            original_statement_sha256=str(payload.get("original_statement_sha256", "")),
            formalized_negation_sha256=str(payload.get("formalized_negation_sha256", "")),
            original_hypotheses=tuple(str(h) for h in (payload.get("original_hypotheses") or ())),
            verified_witness_hypotheses=tuple(str(h) for h in (payload.get("verified_witness_hypotheses") or ())),
            dropped_hypotheses=tuple(str(h) for h in (payload.get("dropped_hypotheses") or ())),
            weakened_ambient_space=bool(payload.get("weakened_ambient_space", False)),
            quantifier_flip_detected=bool(payload.get("quantifier_flip_detected", False)),
            equivalence_kernel_check=dict(eq_kc) if isinstance(eq_kc, dict) else None,
        )


@dataclass(frozen=True)
class ConstructiveWitnessRecord:
    witness_id: str
    constructivity_kind: CounterexampleConstructivityKind
    witness_payload: Dict[str, Any]
    independent_check_passed: bool
    evaluator_summary: str
    witness_sha256: Optional[str] = None
    kernel_check: Optional[Dict[str, Any]] = None
    numeric_predicate_expr: Optional[str] = None
    numeric_samples: Optional[List[Dict[str, Any]]] = None
    expected_numeric_values: Optional[List[Any]] = None

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "ConstructiveWitnessRecord":
        kc = payload.get("kernel_check")
        num_samples = payload.get("numeric_samples")
        exp_num = payload.get("expected_numeric_values")
        w_sha = payload.get("witness_sha256")
        return cls(
            witness_id=str(payload.get("witness_id", "")),
            constructivity_kind=CounterexampleConstructivityKind(
                str(payload.get("constructivity_kind", CounterexampleConstructivityKind.EXPLICIT_EVALUABLE_TERM.value))
            ),
            witness_payload=dict(payload.get("witness_payload") or {}),
            independent_check_passed=bool(payload.get("independent_check_passed", False)),
            evaluator_summary=str(payload.get("evaluator_summary", "")),
            witness_sha256=str(w_sha) if w_sha is not None else None,
            kernel_check=dict(kc) if isinstance(kc, dict) else None,
            numeric_predicate_expr=(
                str(payload["numeric_predicate_expr"]) if payload.get("numeric_predicate_expr") is not None else None
            ),
            numeric_samples=[dict(s) for s in num_samples] if isinstance(num_samples, list) else None,
            expected_numeric_values=list(exp_num) if isinstance(exp_num, list) else None,
        )


@dataclass(frozen=True)
class CounterexampleAuditSpec:
    audit_id: str
    target_theorem_name: str
    statement_equivalence: StatementEquivalenceSpec
    witness: ConstructiveWitnessRecord
    require_kernel: bool = False
    generator_id: Optional[str] = None
    auditor_id: Optional[str] = None

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "CounterexampleAuditSpec":
        return cls(
            audit_id=str(payload.get("audit_id", "counterexample-audit-210")),
            target_theorem_name=str(payload.get("target_theorem_name", "")),
            statement_equivalence=StatementEquivalenceSpec.from_dict(dict(payload.get("statement_equivalence") or {})),
            witness=ConstructiveWitnessRecord.from_dict(dict(payload.get("witness") or {})),
            require_kernel=bool(payload.get("require_kernel", False)),
            generator_id=str(payload["generator_id"]) if payload.get("generator_id") else None,
            auditor_id=str(payload["auditor_id"]) if payload.get("auditor_id") else None,
        )


@dataclass(frozen=True)
class CounterexampleAuditReport:
    audit_id: str
    target_theorem_name: str
    verdict: CounterexampleVerdict
    passed: bool
    statement_equivalence_verified: bool
    witness_verified: bool
    kernel_verified: bool
    missing_hypotheses: Tuple[str, ...]
    blocking_reasons: Tuple[str, ...]
    witness_sha256: str
    audit_seal: Optional[Dict[str, Any]]
    sha256_receipt: str
    schema: str = COUNTEREXAMPLE_SCHEMA

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": self.schema,
            "audit_id": self.audit_id,
            "target_theorem_name": self.target_theorem_name,
            "verdict": self.verdict.value,
            "passed": self.passed,
            "statement_equivalence_verified": self.statement_equivalence_verified,
            "witness_verified": self.witness_verified,
            "kernel_verified": self.kernel_verified,
            "missing_hypotheses": list(self.missing_hypotheses),
            "blocking_reasons": list(self.blocking_reasons),
            "witness_sha256": self.witness_sha256,
            "audit_seal": self.audit_seal,
            "sha256_receipt": self.sha256_receipt,
        }


def _build_report(
    *,
    spec: CounterexampleAuditSpec,
    verdict: CounterexampleVerdict,
    eq_ok: bool,
    witness_ok: bool,
    kernel_ok: bool,
    missing_hyps: Tuple[str, ...],
    blocking: List[str],
    computed_witness_sha: str,
) -> CounterexampleAuditReport:
    passed = verdict == CounterexampleVerdict.VERIFIED_CONSTRUCTIVE_COUNTEREXAMPLE
    gen_id = (spec.generator_id or "counterexample-proposer").strip() or "counterexample-proposer"
    aud_id = (spec.auditor_id or "counterexample-statement-gate").strip() or "counterexample-statement-gate"
    if passed and aud_id != gen_id:
        claim = MetricClaim(
            metric_name="counterexample_verified",
            value=1.0,
            provenance=ProvenanceClass.INDEPENDENTLY_AUDITED,
            generator_id=gen_id,
            auditor_id=aud_id,
            auditor_role="VERIFIER_TOOL",
            evidence_sha256=computed_witness_sha,
        )
    else:
        claim = MetricClaim(
            metric_name="counterexample_verified",
            value=1.0 if passed else 0.0,
            provenance=ProvenanceClass.SELF_REPORTED,
            generator_id=gen_id,
            notes="Not independently verified or actor overlap detected.",
        )
    seal = AuditSeal.build(subject_id=spec.audit_id, claims=[claim])
    seal_dict = seal.to_dict()
    receipt_body = {
        "audit_id": spec.audit_id,
        "target_theorem_name": spec.target_theorem_name,
        "verdict": verdict.value,
        "witness_sha256": computed_witness_sha,
        "blocking": list(blocking),
    }
    return CounterexampleAuditReport(
        audit_id=spec.audit_id,
        target_theorem_name=spec.target_theorem_name,
        verdict=verdict,
        passed=passed,
        statement_equivalence_verified=eq_ok,
        witness_verified=witness_ok,
        kernel_verified=kernel_ok,
        missing_hypotheses=missing_hyps,
        blocking_reasons=tuple(blocking),
        witness_sha256=computed_witness_sha,
        audit_seal=seal_dict,
        sha256_receipt=sha256_canonical(receipt_body),
    )


class CounterexampleStatementGate:
    """Audits constructive counterexamples for witness soundness and statement/hypothesis invariance."""

    @staticmethod
    def audit(spec: CounterexampleAuditSpec) -> CounterexampleAuditReport:
        if not spec.audit_id.strip():
            raise ValueError("audit_id must be non-empty.")
        if not spec.target_theorem_name.strip():
            raise ValueError("target_theorem_name must be non-empty.")

        eq = spec.statement_equivalence
        w = spec.witness
        computed_witness_sha = sha256_canonical(w.witness_payload)

        tamper_reasons: List[str] = []
        if not eq.original_problem_id.strip():
            tamper_reasons.append("original_problem_id must be non-empty.")
        if not _HEX64.match(eq.original_statement_sha256):
            tamper_reasons.append("original_statement_sha256 must be a valid 64-char SHA-256 hex digest.")
        if not _HEX64.match(eq.formalized_negation_sha256):
            tamper_reasons.append("formalized_negation_sha256 must be a valid 64-char SHA-256 hex digest.")
        if not w.witness_id.strip():
            tamper_reasons.append("witness.witness_id must be non-empty.")
        if w.witness_sha256 is not None and w.witness_sha256 != computed_witness_sha:
            tamper_reasons.append(
                f"witness_sha256 mismatch: declared {w.witness_sha256}, computed {computed_witness_sha}."
            )
        if tamper_reasons:
            return _build_report(
                spec=spec,
                verdict=CounterexampleVerdict.REJECTED_TAMPERED_OR_INVALID_SPEC,
                eq_ok=False,
                witness_ok=False,
                kernel_ok=False,
                missing_hyps=(),
                blocking=tamper_reasons,
                computed_witness_sha=computed_witness_sha,
            )

        # 1. Statement & Definition Invariance Audit
        drift_reasons: List[str] = []
        verified_set = set(eq.verified_witness_hypotheses)
        missing_hyps = tuple(h for h in eq.original_hypotheses if h not in verified_set)
        if not eq.original_hypotheses:
            drift_reasons.append("original_hypotheses must list the theorem's hypotheses explicitly.")
        if missing_hyps:
            drift_reasons.append(f"Counterexample does not verify original hypotheses: {list(missing_hyps)}.")
        if eq.dropped_hypotheses:
            drift_reasons.append(f"Formalized negation dropped required hypotheses: {list(eq.dropped_hypotheses)}.")
        if eq.weakened_ambient_space:
            drift_reasons.append("Formalized negation weakened ambient space/category relative to original statement.")
        if eq.quantifier_flip_detected:
            drift_reasons.append("Quantifier flip / scope distortion detected between original and negated statements.")
        if eq.equivalence_kernel_check is not None:
            kc_reasons = formal_trust.kernel_check_reasons(
                eq.equivalence_kernel_check,
                eq.equivalence_kernel_check.get("statement_sha256"),
                what="equivalence_kernel_check",
            )
            if kc_reasons:
                drift_reasons.append(f"Statement equivalence Lean kernel check failed: {'; '.join(kc_reasons)}.")

        if drift_reasons:
            return _build_report(
                spec=spec,
                verdict=CounterexampleVerdict.REJECTED_STATEMENT_DRIFT_OR_DROPPED_HYPOTHESIS,
                eq_ok=False,
                witness_ok=False,
                kernel_ok=False,
                missing_hyps=missing_hyps,
                blocking=drift_reasons,
                computed_witness_sha=computed_witness_sha,
            )

        # 2. Constructive Witness & Independent Evaluation Audit
        witness_reasons: List[str] = []
        kernel_ok = False
        if w.constructivity_kind == CounterexampleConstructivityKind.PURE_EXISTENTIAL_UNWITNESSED:
            witness_reasons.append(
                "Pure existential claim without constructive witness cannot pass counterexample gate."
            )
        if not w.witness_payload:
            witness_reasons.append("witness_payload must contain the concrete counterexample object/witness data.")
        if not w.independent_check_passed:
            witness_reasons.append("independent_check_passed must be True (unverified counterexample claim).")
        if not w.evaluator_summary.strip():
            witness_reasons.append("evaluator_summary must document the independent checker result.")

        if w.numeric_predicate_expr is not None:
            if not w.numeric_samples or w.expected_numeric_values is None:
                witness_reasons.append(
                    "numeric_predicate_expr requires non-empty numeric_samples and expected_numeric_values."
                )
            else:
                ex_rep = ExactnessBailoutGuard.verify_expression_exactness(
                    ExpressionExactnessSpec(
                        audit_id=f"{spec.audit_id}-exact-witness",
                        expression=w.numeric_predicate_expr,
                        samples=w.numeric_samples,
                        fast_results=w.expected_numeric_values,
                        fast_dtype="float64",
                        reject_on_bailout=True,
                    )
                )
                if not ex_rep.fast_path_verified:
                    witness_reasons.append(
                        f"Exact Python arithmetic refuted numeric witness ({ex_rep.verdict.value}): "
                        + "; ".join(ex_rep.blocking_reasons)
                    )

        must_check_kernel = (
            spec.require_kernel
            or w.constructivity_kind == CounterexampleConstructivityKind.LEAN_CONSTRUCTIVE_WITNESS
            or w.kernel_check is not None
        )
        if must_check_kernel:
            if w.kernel_check is None:
                witness_reasons.append("Lean kernel_check record is required for kernel verification.")
            else:
                kc_err = formal_trust.kernel_check_reasons(
                    w.kernel_check,
                    eq.formalized_negation_sha256,
                    what="witness.kernel_check",
                )
                if kc_err:
                    witness_reasons.append(f"Witness Lean kernel check failed: {'; '.join(kc_err)}.")
                else:
                    kernel_ok = True

        if witness_reasons:
            return _build_report(
                spec=spec,
                verdict=CounterexampleVerdict.REJECTED_NONCONSTRUCTIVE_OR_UNVERIFIED_WITNESS,
                eq_ok=True,
                witness_ok=False,
                kernel_ok=kernel_ok,
                missing_hyps=(),
                blocking=witness_reasons,
                computed_witness_sha=computed_witness_sha,
            )

        return _build_report(
            spec=spec,
            verdict=CounterexampleVerdict.VERIFIED_CONSTRUCTIVE_COUNTEREXAMPLE,
            eq_ok=True,
            witness_ok=True,
            kernel_ok=kernel_ok,
            missing_hyps=(),
            blocking=[],
            computed_witness_sha=computed_witness_sha,
        )

    @staticmethod
    def audit_payload(payload: Dict[str, Any]) -> CounterexampleAuditReport:
        return CounterexampleStatementGate.audit(CounterexampleAuditSpec.from_dict(payload))
