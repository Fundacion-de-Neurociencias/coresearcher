"""Tests for Cost-of-Verification / Refutation ROI and Self-Reported vs. Independently Audited Seal."""

import hashlib
import json
import math

import pytest

from python.discovery.audit_seal import (
    AuditSeal,
    AuditSealError,
    MetricClaim,
    ProvenanceClass,
    summarize_lifecycle_audit_provenance,
)
from python.discovery.research_budget_engine import (
    ResearchBudgetLedger,
    ResourceAllocationCost,
)
from python.discovery.research_lifecycle import ActorRole, LifecycleService
from python.discovery.research_package import PackageError, export_package, import_package
from python.discovery.verification_cost_ranker import (
    ConjectureCandidate,
    CostWeights,
    RefutationTestSpec,
    VerificationTier,
    rank_conjectures_by_refutation_roi,
    select_verification_portfolio,
)
from tests.test_research_package import build as build_package_project
from tests.test_research_package import repack


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- verification_cost_ranker


def test_ranks_by_marginal_refutation_roi_and_ignores_self_reported_optimism():
    in_silico = RefutationTestSpec(
        test_id="z3_counterexample",
        tier=VerificationTier.IN_SILICO_FORMAL,
        cost=ResourceAllocationCost(
            compute_tokens_cost=5_000,
            cohort_samples_requested=0,
            wet_lab_assay_euro_cost=0.0,
            time_units_required=1,
        ),
        expected_false_positive_elimination_rate=0.80,
    )
    wet_lab = RefutationTestSpec(
        test_id="wet_lab_elisa",
        tier=VerificationTier.WET_LAB_ASSAY,
        cost=ResourceAllocationCost(
            compute_tokens_cost=1_000,
            cohort_samples_requested=20,
            wet_lab_assay_euro_cost=2_000.0,
            time_units_required=48,
        ),
        expected_false_positive_elimination_rate=0.95,
    )

    c_cheap = ConjectureCandidate(
        conjecture_id="conj-fast-falsify",
        claim="Protein X binds motif Y under constraint Z",
        prior_plausibility=0.20,
        generator_id="gen-llm-v1",
        self_reported_confidence=0.92,  # high optimism gap -> warning, but must NOT boost ROI
        refutation_tests=[in_silico, wet_lab],
    )
    c_expensive = ConjectureCandidate(
        conjecture_id="conj-expensive-only",
        claim="Pathway A rescues phenotype B in vivo",
        prior_plausibility=0.20,
        generator_id="gen-llm-v1",
        self_reported_confidence=0.99,
        refutation_tests=[wet_lab],
    )

    ranked = rank_conjectures_by_refutation_roi([c_expensive, c_cheap])
    assert [r.conjecture_id for r in ranked] == ["conj-fast-falsify", "conj-expensive-only"]
    top = ranked[0]
    assert top.test_id == "z3_counterexample"
    assert top.tier == VerificationTier.IN_SILICO_FORMAL
    assert top.refutation_roi > ranked[1].refutation_roi
    assert top.optimism_gap_warning is not None
    assert "excluded from ROI ranking" in top.optimism_gap_warning


def test_self_reported_confidence_does_not_alter_roi():
    test = RefutationTestSpec(
        test_id="sim_check",
        tier=VerificationTier.IN_SILICO_SIMULATION,
        cost=ResourceAllocationCost(10_000, 0, 0.0, 2),
        expected_false_positive_elimination_rate=0.70,
    )
    c_low_self = ConjectureCandidate("c1", "claim 1", 0.30, "gen", [test], self_reported_confidence=0.35)
    c_high_self = ConjectureCandidate("c2", "claim 2", 0.30, "gen", [test], self_reported_confidence=0.99)

    r1, r2 = rank_conjectures_by_refutation_roi([c_low_self, c_high_self])
    assert r1.refutation_roi == pytest.approx(r2.refutation_roi)
    assert r1.marginal_refutation_cost == pytest.approx(r2.marginal_refutation_cost)


def test_portfolio_selection_enforces_budget_and_reports_bottlenecks():
    ledger = ResearchBudgetLedger(
        campaign_id="camp-1",
        total_compute_tokens=50_000,
        total_patient_samples_quota=15,
        total_wet_lab_budget_euros=1_000.0,
        total_time_units_hours=24,
    )
    c1 = ConjectureCandidate(
        conjecture_id="c1",
        claim="cheap cohort check",
        prior_plausibility=0.25,
        generator_id="g1",
        refutation_tests=[
            RefutationTestSpec(
                "cohort_10",
                VerificationTier.RETROSPECTIVE_COHORT,
                ResourceAllocationCost(5_000, 10, 200.0, 4),
                0.80,
            )
        ],
    )
    c2 = ConjectureCandidate(
        conjecture_id="c2",
        claim="exceeds remaining samples",
        prior_plausibility=0.25,
        generator_id="g1",
        refutation_tests=[
            RefutationTestSpec(
                "cohort_10_b",
                VerificationTier.RETROSPECTIVE_COHORT,
                ResourceAllocationCost(5_000, 10, 200.0, 4),
                0.75,
            )
        ],
    )
    c3 = ConjectureCandidate(
        conjecture_id="c3",
        claim="in silico fits remaining budget",
        prior_plausibility=0.30,
        generator_id="g1",
        refutation_tests=[
            RefutationTestSpec(
                "formal_1",
                VerificationTier.IN_SILICO_FORMAL,
                ResourceAllocationCost(2_000, 0, 0.0, 1),
                0.60,
            )
        ],
    )

    # Dry-run selection (charge_ledger=False) does not mutate caller's ledger
    portfolio = select_verification_portfolio([c1, c2, c3], ledger, charge_ledger=False)
    assert ledger.consumed_patient_samples == 0
    assert [p.conjecture_id for p in portfolio.selected] == ["c3", "c1"]
    assert [p.conjecture_id for p in portfolio.deferred] == ["c2"]
    assert portfolio.deferred[0].affordable is False
    assert "cohort samples quota" in portfolio.deferred[0].affordability_reason
    assert portfolio.remaining_budget["patient_samples"]["remaining"] == 5


def test_zero_refutation_yield_and_missing_tests_handled_cleanly():
    certain = ConjectureCandidate(
        conjecture_id="c_certain",
        claim="already prior 1.0",
        prior_plausibility=1.0,
        generator_id="g",
        refutation_tests=[
            RefutationTestSpec("t1", VerificationTier.IN_SILICO_FORMAL, ResourceAllocationCost(100, 0, 0.0, 1), 0.9)
        ],
    )
    no_tests = ConjectureCandidate(
        conjecture_id="c_empty",
        claim="no tests",
        prior_plausibility=0.5,
        generator_id="g",
        refutation_tests=[],
    )
    ranked = rank_conjectures_by_refutation_roi([no_tests, certain], weights=CostWeights())
    assert ranked[0].conjecture_id == "c_certain"
    assert ranked[0].expected_refutation_yield == 0.0
    assert math.isinf(ranked[0].marginal_refutation_cost)
    assert ranked[1].conjecture_id == "c_empty"
    assert not ranked[1].affordable


# --------------------------------------------------------------------------- audit_seal


def test_audit_seal_blocks_self_auditing_and_missing_evidence():
    with pytest.raises(AuditSealError, match="cannot equal generator_id"):
        MetricClaim(
            metric_name="hold_rate",
            value=0.78,
            provenance=ProvenanceClass.INDEPENDENTLY_AUDITED,
            generator_id="anthropic-agent",
            auditor_id="anthropic-agent",
            auditor_role="VERIFIER_TOOL",
            evidence_sha256=_sha("log"),
        )

    with pytest.raises(AuditSealError, match="auditor_role 'AGENT'"):
        MetricClaim(
            metric_name="hold_rate",
            value=0.78,
            provenance=ProvenanceClass.INDEPENDENTLY_AUDITED,
            generator_id="gen-1",
            auditor_id="gen-2",
            auditor_role="AGENT",
            evidence_sha256=_sha("log"),
        )

    with pytest.raises(AuditSealError, match="evidence_sha256"):
        MetricClaim(
            metric_name="hold_rate",
            value=0.78,
            provenance=ProvenanceClass.INDEPENDENTLY_AUDITED,
            generator_id="gen-1",
            auditor_id="external-lab",
            auditor_role="EXTERNAL_LAB",
            evidence_sha256="not-a-sha",
        )


def test_audit_seal_separates_self_reported_from_audited_and_gates_promotion():
    self_claim = MetricClaim(
        metric_name="phase1_success_rate",
        value=0.85,
        provenance=ProvenanceClass.SELF_REPORTED,
        generator_id="drug-gen-model",
    )
    audited_claim = MetricClaim(
        metric_name="in_vitro_ic50_nm",
        value=42.0,
        provenance=ProvenanceClass.INDEPENDENTLY_AUDITED,
        generator_id="drug-gen-model",
        auditor_id="cro-lab-01",
        auditor_role="EXTERNAL_LAB",
        evidence_sha256=_sha("cro-assay-report"),
    )

    mixed = AuditSeal.build("cand-001", [self_claim, audited_claim])
    assert mixed.overall_status == ProvenanceClass.MIXED_UNAUDITED_CLAIMS
    promotable, blockers = mixed.promote_to_verified()
    assert not promotable
    assert "phase1_success_rate" in blockers[0]

    # Round-trip & tamper detection
    payload = mixed.to_dict()
    restored = AuditSeal.from_dict(payload)
    assert restored.seal_sha256 == mixed.seal_sha256

    tampered = dict(payload, overall_status=ProvenanceClass.INDEPENDENTLY_AUDITED.value)
    with pytest.raises(AuditSealError, match="mismatch"):
        AuditSeal.from_dict(tampered)

    # Purely audited seal CAN promote
    clean = AuditSeal.build("cand-002", [audited_claim])
    assert clean.overall_status == ProvenanceClass.INDEPENDENTLY_AUDITED
    assert clean.promote_to_verified() == (True, [])


# --------------------------------------------------------------------------- .crpkg integration


def test_crpkg_carries_audit_provenance_and_rejects_tampering(tmp_path):
    svc = build_package_project(tmp_path)
    data, manifest = export_package(svc, "oracle", tmp_path)

    prov = manifest["audit_provenance"]
    assert prov["overall_status"] == ProvenanceClass.MIXED_UNAUDITED_CLAIMS.value
    assert len(prov["independently_audited_checks"]) > 0
    assert len(prov["self_reported_checks"]) > 0
    assert prov["self_audit_conflicts"] == []

    pkg = import_package(data)
    assert pkg.summary()["audit_provenance"] == prov
    assert "Audit provenance (Self-Reported vs Independently Audited)" in pkg.readme

    # Tampering with manifest audit_provenance must be refused on import
    def forge_provenance(members):
        m = json.loads(members["manifest.json"])
        m["audit_provenance"]["overall_status"] = ProvenanceClass.INDEPENDENTLY_AUDITED.value
        return {**members, "manifest.json": json.dumps(m).encode("utf-8")}

    with pytest.raises(PackageError, match="audit provenance"):
        import_package(repack(data, forge_provenance))


def test_lifecycle_provenance_flags_actor_conflict():
    svc = LifecycleService()
    svc.create_project("p1", "Conflict test", template="benchmark")
    svc.submit_result("p1", "question.owner", True, "same-actor", ActorRole.AGENT)
    svc.submit_result(
        "p1",
        "question.statement",
        True,
        "same-actor",
        ActorRole.HUMAN,
        artifact_path="runs/question.txt",
        sha256=_sha("question"),
    )
    prov = summarize_lifecycle_audit_provenance(svc.project_events("p1"))
    assert len(prov["self_audit_conflicts"]) == 1
    assert prov["self_audit_conflicts"][0]["check_id"] == "question.statement"
    assert prov["independently_audited_checks"] == []
