"""
python/discovery/verification_cost_ranker.py - Cost-of-Verification & Marginal Refutation ROI Engine.

Generation of candidate conjectures is cheap; determining which ones are real is where
budget, cohort samples, and time are spent. This module ranks conjecture candidates by the
marginal cost of refuting false hypotheses:

    expected_refutation_yield = (1 - prior_plausibility) * expected_false_positive_elimination_rate
    effective_cost            = weighted sum of compute, cohort samples, wet-lab euros, and time
    refutation_roi            = expected_refutation_yield / effective_cost
    marginal_refutation_cost  = effective_cost / expected_refutation_yield

Epistemic rules:
- Generator `self_reported_confidence` is recorded as metadata only and NEVER inflates
  `refutation_roi` or bypasses verification.
- Integrates directly with `ResearchBudgetLedger` and `ResourceAllocationCost`
  (`python/discovery/research_budget_engine.py`) for hard budget-constrained selection.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional, Sequence

from python.discovery.research_budget_engine import (
    ResearchBudgetLedger,
    ResourceAllocationCost,
)


class VerificationTier(str, Enum):
    IN_SILICO_FORMAL = "IN_SILICO_FORMAL"
    IN_SILICO_SIMULATION = "IN_SILICO_SIMULATION"
    RETROSPECTIVE_COHORT = "RETROSPECTIVE_COHORT"
    WET_LAB_ASSAY = "WET_LAB_ASSAY"
    PROSPECTIVE_TRIAL = "PROSPECTIVE_TRIAL"


@dataclass(frozen=True)
class CostWeights:
    """Weights converting heterogeneous ResourceAllocationCost into a scalar cost unit (EUR-equivalent)."""

    euro_per_compute_token: float = 0.0001
    euro_per_cohort_sample: float = 25.0
    euro_per_wet_lab_euro: float = 1.0
    euro_per_time_hour: float = 15.0
    min_effective_cost: float = 1e-6

    def __post_init__(self) -> None:
        for name in (
            "euro_per_compute_token",
            "euro_per_cohort_sample",
            "euro_per_wet_lab_euro",
            "euro_per_time_hour",
        ):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be non-negative.")
        if self.min_effective_cost <= 0:
            raise ValueError("min_effective_cost must be strictly positive.")


@dataclass(frozen=True)
class RefutationTestSpec:
    """A concrete verification/falsification protocol applicable to a conjecture."""

    test_id: str
    tier: VerificationTier
    cost: ResourceAllocationCost
    expected_false_positive_elimination_rate: float
    description: str = ""

    def __post_init__(self) -> None:
        if not self.test_id.strip():
            raise ValueError("test_id must be non-empty.")
        if not (0.0 <= self.expected_false_positive_elimination_rate <= 1.0):
            raise ValueError("expected_false_positive_elimination_rate must be in [0.0, 1.0].")
        if (
            self.cost.compute_tokens_cost < 0
            or self.cost.cohort_samples_requested < 0
            or self.cost.wet_lab_assay_euro_cost < 0
            or self.cost.time_units_required < 0
        ):
            raise ValueError("ResourceAllocationCost fields must be non-negative.")


@dataclass
class ConjectureCandidate:
    """A candidate claim awaiting verification/refutation."""

    conjecture_id: str
    claim: str
    prior_plausibility: float
    generator_id: str
    refutation_tests: List[RefutationTestSpec] = field(default_factory=list)
    self_reported_confidence: Optional[float] = None
    domain: str = "general"
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.conjecture_id.strip():
            raise ValueError("conjecture_id must be non-empty.")
        if not (0.0 <= self.prior_plausibility <= 1.0):
            raise ValueError("prior_plausibility must be in [0.0, 1.0].")
        if self.self_reported_confidence is not None and not (0.0 <= self.self_reported_confidence <= 1.0):
            raise ValueError("self_reported_confidence must be in [0.0, 1.0] when provided.")


@dataclass(frozen=True)
class RankedVerificationPlan:
    """A conjecture paired with its optimal refutation test and economic metrics."""

    conjecture_id: str
    claim: str
    generator_id: str
    test_id: Optional[str]
    tier: Optional[VerificationTier]
    prior_plausibility: float
    self_reported_confidence: Optional[float]
    expected_refutation_yield: float
    effective_cost: float
    refutation_roi: float
    marginal_refutation_cost: float
    affordable: bool
    affordability_reason: str
    optimism_gap_warning: Optional[str] = None
    cost_breakdown: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "conjecture_id": self.conjecture_id,
            "claim": self.claim,
            "generator_id": self.generator_id,
            "test_id": self.test_id,
            "tier": self.tier.value if self.tier else None,
            "prior_plausibility": self.prior_plausibility,
            "self_reported_confidence": self.self_reported_confidence,
            "expected_refutation_yield": round(self.expected_refutation_yield, 6),
            "effective_cost": round(self.effective_cost, 6),
            "refutation_roi": round(self.refutation_roi, 6),
            "marginal_refutation_cost": (
                None if math.isinf(self.marginal_refutation_cost) else round(self.marginal_refutation_cost, 6)
            ),
            "affordable": self.affordable,
            "affordability_reason": self.affordability_reason,
            "optimism_gap_warning": self.optimism_gap_warning,
            "cost_breakdown": self.cost_breakdown,
        }


@dataclass(frozen=True)
class PortfolioSelection:
    """Budget-constrained selection of conjectures to verify next."""

    selected: List[RankedVerificationPlan]
    deferred: List[RankedVerificationPlan]
    total_expected_refutations: float
    total_effective_cost: float
    remaining_budget: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "selected": [p.to_dict() for p in self.selected],
            "deferred": [p.to_dict() for p in self.deferred],
            "total_expected_refutations": round(self.total_expected_refutations, 6),
            "total_effective_cost": round(self.total_effective_cost, 6),
            "remaining_budget": self.remaining_budget,
        }


def compute_effective_cost(
    cost: ResourceAllocationCost,
    weights: Optional[CostWeights] = None,
    ledger: Optional[ResearchBudgetLedger] = None,
    scarcity_weighted: bool = False,
) -> float:
    """Compute scalar effective cost for a ResourceAllocationCost.

    When `scarcity_weighted=True` and `ledger` is supplied, each resource term is scaled by
    `total / max(1, remaining)` so scarce resources (e.g., remaining patient samples) naturally
    dominate the cost calculation.
    """
    w = weights or CostWeights()
    if scarcity_weighted and ledger is not None:
        token_scale = ledger.total_compute_tokens / max(1, ledger.remaining_compute_tokens)
        sample_scale = ledger.total_patient_samples_quota / max(1, ledger.remaining_patient_samples)
        euro_scale = ledger.total_wet_lab_budget_euros / max(1.0, ledger.remaining_wet_lab_euros)
        rem_hours = max(1, ledger.total_time_units_hours - ledger.consumed_time_units_hours)
        time_scale = ledger.total_time_units_hours / rem_hours
    else:
        token_scale = sample_scale = euro_scale = time_scale = 1.0

    raw = (
        cost.compute_tokens_cost * w.euro_per_compute_token * token_scale
        + cost.cohort_samples_requested * w.euro_per_cohort_sample * sample_scale
        + cost.wet_lab_assay_euro_cost * w.euro_per_wet_lab_euro * euro_scale
        + cost.time_units_required * w.euro_per_time_hour * time_scale
    )
    return max(w.min_effective_cost, raw)


def _optimism_warning(candidate: ConjectureCandidate) -> Optional[str]:
    if candidate.self_reported_confidence is None:
        return None
    gap = candidate.self_reported_confidence - candidate.prior_plausibility
    if gap >= 0.30:
        return (
            f"Self-reported confidence ({candidate.self_reported_confidence:.2f}) exceeds "
            f"audited prior plausibility ({candidate.prior_plausibility:.2f}) by {gap:.2f}; "
            "self-reported score excluded from ROI ranking."
        )
    return None


def evaluate_test_for_candidate(
    candidate: ConjectureCandidate,
    test: RefutationTestSpec,
    weights: Optional[CostWeights] = None,
    ledger: Optional[ResearchBudgetLedger] = None,
    scarcity_weighted: bool = False,
) -> RankedVerificationPlan:
    """Evaluate a single (candidate, refutation_test) pair."""
    false_prior = 1.0 - candidate.prior_plausibility
    expected_yield = false_prior * test.expected_false_positive_elimination_rate
    eff_cost = compute_effective_cost(test.cost, weights=weights, ledger=ledger, scarcity_weighted=scarcity_weighted)
    roi = expected_yield / eff_cost
    marginal_cost = (eff_cost / expected_yield) if expected_yield > 0.0 else math.inf

    if ledger is not None:
        affordable, reason = ledger.can_afford(test.cost)
        if affordable and (
            ledger.consumed_time_units_hours + test.cost.time_units_required > ledger.total_time_units_hours
        ):
            affordable = False
            rem_h = max(0, ledger.total_time_units_hours - ledger.consumed_time_units_hours)
            reason = f"Insufficient time budget: requested {test.cost.time_units_required}h, " f"remaining {rem_h}h"
    else:
        affordable, reason = True, "No budget ledger constraint"

    return RankedVerificationPlan(
        conjecture_id=candidate.conjecture_id,
        claim=candidate.claim,
        generator_id=candidate.generator_id,
        test_id=test.test_id,
        tier=test.tier,
        prior_plausibility=candidate.prior_plausibility,
        self_reported_confidence=candidate.self_reported_confidence,
        expected_refutation_yield=expected_yield,
        effective_cost=eff_cost,
        refutation_roi=roi,
        marginal_refutation_cost=marginal_cost,
        affordable=affordable,
        affordability_reason=reason,
        optimism_gap_warning=_optimism_warning(candidate),
        cost_breakdown=test.cost.to_dict(),
    )


def rank_conjectures_by_refutation_roi(
    candidates: Iterable[ConjectureCandidate],
    weights: Optional[CostWeights] = None,
    ledger: Optional[ResearchBudgetLedger] = None,
    scarcity_weighted: bool = False,
) -> List[RankedVerificationPlan]:
    """Rank conjecture candidates by highest marginal refutation ROI.

    For each candidate, selects its highest-ROI affordable test (or highest-ROI overall if
    no test is affordable, marked `affordable=False`).
    """
    best_plans: List[RankedVerificationPlan] = []
    for candidate in candidates:
        if not candidate.refutation_tests:
            best_plans.append(
                RankedVerificationPlan(
                    conjecture_id=candidate.conjecture_id,
                    claim=candidate.claim,
                    generator_id=candidate.generator_id,
                    test_id=None,
                    tier=None,
                    prior_plausibility=candidate.prior_plausibility,
                    self_reported_confidence=candidate.self_reported_confidence,
                    expected_refutation_yield=0.0,
                    effective_cost=math.inf,
                    refutation_roi=0.0,
                    marginal_refutation_cost=math.inf,
                    affordable=False,
                    affordability_reason="No refutation tests specified for candidate.",
                    optimism_gap_warning=_optimism_warning(candidate),
                    cost_breakdown=None,
                )
            )
            continue

        evaluated = [
            evaluate_test_for_candidate(
                candidate, t, weights=weights, ledger=ledger, scarcity_weighted=scarcity_weighted
            )
            for t in candidate.refutation_tests
        ]
        # Prefer affordable tests first, then highest refutation_roi, lowest effective_cost, test_id.
        evaluated.sort(key=lambda p: (not p.affordable, -p.refutation_roi, p.effective_cost, p.test_id or ""))
        best_plans.append(evaluated[0])

    best_plans.sort(key=lambda p: (not p.affordable, -p.refutation_roi, p.effective_cost, p.conjecture_id))
    return best_plans


def _clone_ledger(ledger: ResearchBudgetLedger) -> ResearchBudgetLedger:
    return ResearchBudgetLedger(
        campaign_id=ledger.campaign_id,
        total_compute_tokens=ledger.total_compute_tokens,
        consumed_compute_tokens=ledger.consumed_compute_tokens,
        total_patient_samples_quota=ledger.total_patient_samples_quota,
        consumed_patient_samples=ledger.consumed_patient_samples,
        total_wet_lab_budget_euros=ledger.total_wet_lab_budget_euros,
        consumed_wet_lab_euros=ledger.consumed_wet_lab_euros,
        total_time_units_hours=ledger.total_time_units_hours,
        consumed_time_units_hours=ledger.consumed_time_units_hours,
    )


def select_verification_portfolio(
    candidates: Sequence[ConjectureCandidate],
    ledger: ResearchBudgetLedger,
    weights: Optional[CostWeights] = None,
    scarcity_weighted: bool = False,
    max_candidates: Optional[int] = None,
    charge_ledger: bool = False,
) -> PortfolioSelection:
    """Greedily select the highest-ROI affordable verification plans within `ledger` limits."""
    working = ledger if charge_ledger else _clone_ledger(ledger)
    remaining_candidates = list(candidates)
    selected: List[RankedVerificationPlan] = []
    total_yield = 0.0
    total_cost = 0.0

    while remaining_candidates:
        if max_candidates is not None and len(selected) >= max_candidates:
            break
        ranked = rank_conjectures_by_refutation_roi(
            remaining_candidates,
            weights=weights,
            ledger=working,
            scarcity_weighted=scarcity_weighted,
        )
        top = ranked[0]
        if not top.affordable or top.test_id is None:
            break
        chosen_cand = next(c for c in remaining_candidates if c.conjecture_id == top.conjecture_id)
        chosen_test = next(t for t in chosen_cand.refutation_tests if t.test_id == top.test_id)
        working.charge(chosen_test.cost)
        selected.append(top)
        total_yield += top.expected_refutation_yield
        total_cost += top.effective_cost
        remaining_candidates.remove(chosen_cand)

    deferred = rank_conjectures_by_refutation_roi(
        remaining_candidates,
        weights=weights,
        ledger=working,
        scarcity_weighted=scarcity_weighted,
    )
    return PortfolioSelection(
        selected=selected,
        deferred=deferred,
        total_expected_refutations=total_yield,
        total_effective_cost=total_cost,
        remaining_budget=working.to_dict(),
    )
