"""
python/discovery/preflight_data_gate.py - Pre-Flight Dataset Hygiene, Honest Metric, & Baseline Gate.

Prevents silent ML/empirical prototyping failures before training or scaling:
1. Split Leakage Check:
   Detects record-ID or entity/group (e.g., patient_id) overlap between train and
   validation/test splits.
2. Honest Metric Gate (Imbalance Guard):
   Detects class imbalance (`minority_fraction < imbalance_threshold`, default 0.20)
   and refuses misleading `accuracy` / `raw_accuracy` in favor of imbalance-aware metrics
   (`balanced_accuracy`, `auroc`, `auprc`, `f1_macro`, `mcc`, `brier_score`, etc.).
3. Log-Grounded Score Verification:
   Verifies that any claimed metric score matches the value recorded in the actual
   execution log (and checks `execution_log_sha256` when supplied), blocking ungrounded
   agent claims.
4. Keep-Base-Model-Untouched Gate:
   Compares adapted/fine-tuned/new-hypothesis performance against the untouched base
   model (respecting `higher_is_better` and `min_delta`). Recommends `KEEP_BASE_MODEL`
   when there is no verified gain, preventing wasted downstream compute/lab budget.

Integrates with `AuditSeal` (`python/discovery/audit_seal.py`) so verified gate results
carry cryptographic provenance (`INDEPENDENTLY_AUDITED` when checked by an independent
auditor against a hashed execution log, never self-certified by the generator).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional, Tuple

from python.discovery.audit_seal import AuditSeal, MetricClaim, ProvenanceClass
from python.discovery.formal_provenance import canonical

GATE_SCHEMA = "coresearcher.preflight_gate/v1"

MISLEADING_IMBALANCE_METRICS: frozenset[str] = frozenset({"accuracy", "raw_accuracy", "acc"})
HONEST_IMBALANCE_METRICS: Tuple[str, ...] = (
    "balanced_accuracy",
    "auroc",
    "auprc",
    "roc_auc",
    "pr_auc",
    "f1_macro",
    "f1_weighted",
    "mcc",
    "matthews_corrcoef",
    "brier_score",
)


class PreflightStatus(str, Enum):
    PASS = "PASS"
    FAILED_LEAKAGE = "FAILED_LEAKAGE"
    FAILED_MISLEADING_METRIC = "FAILED_MISLEADING_METRIC"
    FAILED_UNGROUNDED_SCORE = "FAILED_UNGROUNDED_SCORE"
    NO_GAIN_OVER_BASELINE = "NO_GAIN_OVER_BASELINE"


class AdaptationDecision(str, Enum):
    PROMOTE_ADAPTED = "PROMOTE_ADAPTED"
    KEEP_BASE_MODEL = "KEEP_BASE_MODEL"
    BLOCKED_PREFLIGHT = "BLOCKED_PREFLIGHT"


@dataclass(frozen=True)
class LeakageReport:
    passed: bool
    record_overlap_count: int
    entity_overlap_count: int
    row_hash_overlap_count: int
    sample_leaked_records: Tuple[str, ...] = field(default_factory=tuple)
    sample_leaked_entities: Tuple[str, ...] = field(default_factory=tuple)
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "record_overlap_count": self.record_overlap_count,
            "entity_overlap_count": self.entity_overlap_count,
            "row_hash_overlap_count": self.row_hash_overlap_count,
            "sample_leaked_records": list(self.sample_leaked_records),
            "sample_leaked_entities": list(self.sample_leaked_entities),
            "detail": self.detail,
        }


@dataclass(frozen=True)
class MetricHonestyReport:
    passed: bool
    chosen_metric: str
    is_imbalanced: bool
    minority_fraction: Optional[float]
    imbalance_threshold: float
    recommended_metrics: Tuple[str, ...] = HONEST_IMBALANCE_METRICS
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "chosen_metric": self.chosen_metric,
            "is_imbalanced": self.is_imbalanced,
            "minority_fraction": (round(self.minority_fraction, 6) if self.minority_fraction is not None else None),
            "imbalance_threshold": self.imbalance_threshold,
            "recommended_metrics": list(self.recommended_metrics),
            "detail": self.detail,
        }


@dataclass(frozen=True)
class LogGroundingReport:
    passed: bool
    claimed_score: Optional[float]
    logged_score: Optional[float]
    execution_log_sha256: Optional[str]
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "claimed_score": self.claimed_score,
            "logged_score": self.logged_score,
            "execution_log_sha256": self.execution_log_sha256,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class BaselineComparisonReport:
    beats_baseline: bool
    decision: AdaptationDecision
    baseline_score: float
    adapted_score: float
    delta: float
    min_delta: float
    higher_is_better: bool
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "beats_baseline": self.beats_baseline,
            "decision": self.decision.value,
            "baseline_score": self.baseline_score,
            "adapted_score": self.adapted_score,
            "delta": round(self.delta, 6),
            "min_delta": self.min_delta,
            "higher_is_better": self.higher_is_better,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class PreflightReport:
    subject_id: str
    status: PreflightStatus
    decision: AdaptationDecision
    leakage: LeakageReport
    metric_honesty: MetricHonestyReport
    log_grounding: Optional[LogGroundingReport]
    baseline_comparison: Optional[BaselineComparisonReport]
    audit_seal: Optional[Dict[str, Any]]
    report_sha256: str
    schema: str = GATE_SCHEMA

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": self.schema,
            "subject_id": self.subject_id,
            "status": self.status.value,
            "decision": self.decision.value,
            "leakage": self.leakage.to_dict(),
            "metric_honesty": self.metric_honesty.to_dict(),
            "log_grounding": self.log_grounding.to_dict() if self.log_grounding else None,
            "baseline_comparison": self.baseline_comparison.to_dict() if self.baseline_comparison else None,
            "audit_seal": self.audit_seal,
            "report_sha256": self.report_sha256,
        }


def check_split_leakage(
    train_record_ids: Iterable[str],
    eval_record_ids: Iterable[str],
    train_entity_ids: Optional[Iterable[str]] = None,
    eval_entity_ids: Optional[Iterable[str]] = None,
    train_row_hashes: Optional[Iterable[str]] = None,
    eval_row_hashes: Optional[Iterable[str]] = None,
    sample_limit: int = 5,
) -> LeakageReport:
    """Check for record, entity/group, or exact row-hash leakage between train and eval splits."""
    train_rec = {str(x) for x in train_record_ids}
    eval_rec = {str(x) for x in eval_record_ids}
    rec_overlap = sorted(train_rec & eval_rec)

    ent_overlap: List[str] = []
    if train_entity_ids is not None and eval_entity_ids is not None:
        ent_overlap = sorted({str(x) for x in train_entity_ids} & {str(x) for x in eval_entity_ids})

    hash_overlap: List[str] = []
    if train_row_hashes is not None and eval_row_hashes is not None:
        hash_overlap = sorted({str(x) for x in train_row_hashes} & {str(x) for x in eval_row_hashes})

    passed = not (rec_overlap or ent_overlap or hash_overlap)
    if passed:
        detail = "No record, entity, or row-hash leakage detected between train and eval splits."
    else:
        parts = []
        if rec_overlap:
            parts.append(f"{len(rec_overlap)} shared record_id(s)")
        if ent_overlap:
            parts.append(f"{len(ent_overlap)} shared entity_id(s)")
        if hash_overlap:
            parts.append(f"{len(hash_overlap)} shared row_hash(es)")
        detail = "Split leakage detected: " + ", ".join(parts) + "."

    return LeakageReport(
        passed=passed,
        record_overlap_count=len(rec_overlap),
        entity_overlap_count=len(ent_overlap),
        row_hash_overlap_count=len(hash_overlap),
        sample_leaked_records=tuple(rec_overlap[:sample_limit]),
        sample_leaked_entities=tuple(ent_overlap[:sample_limit]),
        detail=detail,
    )


def check_metric_honesty(
    chosen_metric: str,
    label_counts: Dict[Any, int],
    imbalance_threshold: float = 0.20,
) -> MetricHonestyReport:
    """Reject misleading raw accuracy when class distribution is imbalanced."""
    if not chosen_metric or not chosen_metric.strip():
        raise ValueError("chosen_metric must be non-empty.")
    if not (0.0 < imbalance_threshold < 0.5):
        raise ValueError("imbalance_threshold must be in (0.0, 0.5).")
    if not label_counts:
        raise ValueError("label_counts must be non-empty.")
    if any(v < 0 for v in label_counts.values()):
        raise ValueError("label_counts values must be non-negative.")

    total = sum(label_counts.values())
    if total == 0:
        raise ValueError("label_counts total must be > 0.")

    nonzero_counts = [v for v in label_counts.values() if v > 0]
    minority_fraction = (min(nonzero_counts) / total) if len(nonzero_counts) > 1 else 0.0
    is_imbalanced = minority_fraction < imbalance_threshold
    metric_norm = chosen_metric.strip().lower()

    if is_imbalanced and metric_norm in MISLEADING_IMBALANCE_METRICS:
        return MetricHonestyReport(
            passed=False,
            chosen_metric=metric_norm,
            is_imbalanced=True,
            minority_fraction=minority_fraction,
            imbalance_threshold=imbalance_threshold,
            detail=(
                f"Metric {chosen_metric!r} is misleading under class imbalance "
                f"(minority_fraction={minority_fraction:.3f} < {imbalance_threshold:.2f}). "
                f"Use one of: {', '.join(HONEST_IMBALANCE_METRICS[:5])}."
            ),
        )

    return MetricHonestyReport(
        passed=True,
        chosen_metric=metric_norm,
        is_imbalanced=is_imbalanced,
        minority_fraction=minority_fraction,
        imbalance_threshold=imbalance_threshold,
        detail=f"Metric {chosen_metric!r} accepted (minority_fraction={minority_fraction:.3f}).",
    )


def verify_score_against_log(
    metric_name: str,
    claimed_score: float,
    execution_log_text: str,
    expected_log_sha256: Optional[str] = None,
    tolerance: float = 1e-6,
) -> LogGroundingReport:
    """Verify that `claimed_score` matches the numeric value recorded in `execution_log_text`."""
    actual_sha = hashlib.sha256(execution_log_text.encode("utf-8")).hexdigest()
    if expected_log_sha256 is not None and actual_sha != expected_log_sha256:
        return LogGroundingReport(
            passed=False,
            claimed_score=claimed_score,
            logged_score=None,
            execution_log_sha256=actual_sha,
            detail="Execution log SHA-256 does not match expected_log_sha256.",
        )

    pattern = re.compile(
        rf"\b{re.escape(metric_name.strip())}\b\s*[:=]\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)",
        re.IGNORECASE,
    )
    matches = pattern.findall(execution_log_text)
    if not matches:
        return LogGroundingReport(
            passed=False,
            claimed_score=claimed_score,
            logged_score=None,
            execution_log_sha256=actual_sha,
            detail=f"Metric {metric_name!r} not found in execution log; claim is ungrounded.",
        )

    logged = float(matches[-1])
    if abs(logged - claimed_score) > tolerance:
        return LogGroundingReport(
            passed=False,
            claimed_score=claimed_score,
            logged_score=logged,
            execution_log_sha256=actual_sha,
            detail=(
                f"Claimed {metric_name}={claimed_score} contradicts execution log "
                f"value {logged} (tolerance={tolerance})."
            ),
        )

    return LogGroundingReport(
        passed=True,
        claimed_score=claimed_score,
        logged_score=logged,
        execution_log_sha256=actual_sha,
        detail=f"Claimed {metric_name}={claimed_score} verified against execution log.",
    )


def evaluate_baseline_gain(
    baseline_score: float,
    adapted_score: float,
    higher_is_better: bool = True,
    min_delta: float = 0.0,
) -> BaselineComparisonReport:
    """Enforce the 'keep base model untouched' rule when adaptation yields no verified gain."""
    if min_delta < 0:
        raise ValueError("min_delta must be non-negative.")
    delta = (adapted_score - baseline_score) if higher_is_better else (baseline_score - adapted_score)
    beats = delta > min_delta if min_delta == 0.0 else delta >= min_delta

    if beats:
        return BaselineComparisonReport(
            beats_baseline=True,
            decision=AdaptationDecision.PROMOTE_ADAPTED,
            baseline_score=baseline_score,
            adapted_score=adapted_score,
            delta=delta,
            min_delta=min_delta,
            higher_is_better=higher_is_better,
            detail=f"Adapted candidate beats baseline by {delta:.6f} (min_delta={min_delta}).",
        )

    return BaselineComparisonReport(
        beats_baseline=False,
        decision=AdaptationDecision.KEEP_BASE_MODEL,
        baseline_score=baseline_score,
        adapted_score=adapted_score,
        delta=delta,
        min_delta=min_delta,
        higher_is_better=higher_is_better,
        detail=(f"No gain over base model (delta={delta:.6f}, required>{min_delta}); " "keep base model untouched."),
    )


def run_preflight_gate(
    subject_id: str,
    chosen_metric: str,
    label_counts: Dict[Any, int],
    train_record_ids: Iterable[str],
    eval_record_ids: Iterable[str],
    *,
    train_entity_ids: Optional[Iterable[str]] = None,
    eval_entity_ids: Optional[Iterable[str]] = None,
    train_row_hashes: Optional[Iterable[str]] = None,
    eval_row_hashes: Optional[Iterable[str]] = None,
    imbalance_threshold: float = 0.20,
    claimed_score: Optional[float] = None,
    execution_log_text: Optional[str] = None,
    expected_log_sha256: Optional[str] = None,
    baseline_score: Optional[float] = None,
    higher_is_better: bool = True,
    min_delta: float = 0.0,
    generator_id: Optional[str] = None,
    auditor_id: Optional[str] = None,
    auditor_role: str = "VERIFIER_TOOL",
) -> PreflightReport:
    """Execute the complete Pre-Flight Dataset Hygiene, Honest Metric, Log Grounding, and Baseline Gate."""
    leakage = check_split_leakage(
        train_record_ids=train_record_ids,
        eval_record_ids=eval_record_ids,
        train_entity_ids=train_entity_ids,
        eval_entity_ids=eval_entity_ids,
        train_row_hashes=train_row_hashes,
        eval_row_hashes=eval_row_hashes,
    )
    honesty = check_metric_honesty(
        chosen_metric=chosen_metric,
        label_counts=label_counts,
        imbalance_threshold=imbalance_threshold,
    )

    grounding: Optional[LogGroundingReport] = None
    if claimed_score is not None and execution_log_text is not None:
        grounding = verify_score_against_log(
            metric_name=chosen_metric,
            claimed_score=claimed_score,
            execution_log_text=execution_log_text,
            expected_log_sha256=expected_log_sha256,
        )

    baseline_cmp: Optional[BaselineComparisonReport] = None
    if baseline_score is not None and claimed_score is not None:
        baseline_cmp = evaluate_baseline_gain(
            baseline_score=baseline_score,
            adapted_score=claimed_score,
            higher_is_better=higher_is_better,
            min_delta=min_delta,
        )

    if not leakage.passed:
        status = PreflightStatus.FAILED_LEAKAGE
        decision = AdaptationDecision.BLOCKED_PREFLIGHT
    elif not honesty.passed:
        status = PreflightStatus.FAILED_MISLEADING_METRIC
        decision = AdaptationDecision.BLOCKED_PREFLIGHT
    elif grounding is not None and not grounding.passed:
        status = PreflightStatus.FAILED_UNGROUNDED_SCORE
        decision = AdaptationDecision.BLOCKED_PREFLIGHT
    elif baseline_cmp is not None and not baseline_cmp.beats_baseline:
        status = PreflightStatus.NO_GAIN_OVER_BASELINE
        decision = AdaptationDecision.KEEP_BASE_MODEL
    else:
        status = PreflightStatus.PASS
        decision = baseline_cmp.decision if baseline_cmp is not None else AdaptationDecision.PROMOTE_ADAPTED

    seal_dict: Optional[Dict[str, Any]] = None
    if generator_id and claimed_score is not None:
        if (
            grounding is not None
            and grounding.passed
            and grounding.execution_log_sha256
            and auditor_id
            and auditor_id.strip() != generator_id.strip()
            and auditor_role != "AGENT"
        ):
            claim = MetricClaim(
                metric_name=honesty.chosen_metric,
                value=claimed_score,
                provenance=ProvenanceClass.INDEPENDENTLY_AUDITED,
                generator_id=generator_id,
                auditor_id=auditor_id,
                auditor_role=auditor_role,
                evidence_sha256=grounding.execution_log_sha256,
                notes=f"Preflight status={status.value}",
            )
        else:
            claim = MetricClaim(
                metric_name=honesty.chosen_metric,
                value=claimed_score,
                provenance=ProvenanceClass.SELF_REPORTED,
                generator_id=generator_id,
                notes=f"Preflight status={status.value} (un-audited or missing independent log grounding)",
            )
        seal_dict = AuditSeal.build(subject_id, [claim]).to_dict()

    payload = {
        "schema": GATE_SCHEMA,
        "subject_id": subject_id,
        "status": status.value,
        "decision": decision.value,
        "leakage": leakage.to_dict(),
        "metric_honesty": honesty.to_dict(),
        "log_grounding": grounding.to_dict() if grounding else None,
        "baseline_comparison": baseline_cmp.to_dict() if baseline_cmp else None,
        "audit_seal": seal_dict,
    }
    digest = hashlib.sha256(canonical(payload)).hexdigest()

    return PreflightReport(
        subject_id=subject_id,
        status=status,
        decision=decision,
        leakage=leakage,
        metric_honesty=honesty,
        log_grounding=grounding,
        baseline_comparison=baseline_cmp,
        audit_seal=seal_dict,
        report_sha256=digest,
    )
