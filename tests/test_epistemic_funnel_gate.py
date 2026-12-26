"""Tests for the mechanically enforced 4-stage Epistemic Funnel Gate."""

import hashlib

import z3

from python.discovery import formal_trust
from python.discovery.audit_seal import ProvenanceClass
from python.discovery.epistemic_funnel_gate import (
    CapabilityEfficiencyTelemetry,
    FunnelDecision,
    FunnelStage,
    evaluate_epistemic_funnel,
)
from python.discovery.neurosymbolic_friction_loop import FormalAnchor
from python.discovery.preflight_data_gate import run_preflight_gate
from python.discovery.witness_corollary_audit import (
    CorollaryDerivationEvidence,
    WitnessCorollarySpec,
    audit_witness_corollaries,
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _valid_trust_evidence(fidelity="EQUIVALENT", lint_open=0, status="KERNEL_CHECKED", axioms=None):
    stmt_text = "theorem gold_gap (A B C : Complex) : volume_real (gap A B C) = sqrt 3 - pi / 2"
    stmt_sha = formal_trust.statement_sha256(stmt_text)
    return {
        "claim": "gold_gap area equals sqrt(3) - pi/2",
        "statement": {
            "text": stmt_text,
            "location": "lean/GoldGap.lean#L12",
            "sha256": stmt_sha,
        },
        "statement_audit": {
            "statement_sha256": stmt_sha,
            "fidelity": fidelity,
            "lint_open_unreviewed": lint_open,
        },
        "kernel_check": {
            "status": status,
            "toolchain": "leanprover/lean4:v4.14.0",
            "file_sha256": _sha("GoldGap.lean"),
            "statement_sha256": stmt_sha,
            "axioms": axioms if axioms is not None else ["propext", "Classical.choice", "Quot.sound"],
            "checker": "lean-ci-1",
        },
    }


def test_stage1_hygiene_failure_blocks_before_formalization():
    bad_preflight = run_preflight_gate(
        subject_id="leak-case",
        chosen_metric="auroc",
        label_counts={0: 80, 1: 20},
        train_record_ids=["r1", "r2"],
        eval_record_ids=["r2", "r3"],
    )
    receipt = evaluate_epistemic_funnel(
        "claim-leak",
        trust_evidence=_valid_trust_evidence(),
        preflight_report=bad_preflight,
        implicit_assumptions=["tangent disks have zero-measure intersection"],
        auditor_id="independent-auditor",
    )
    assert receipt.decision == FunnelDecision.BLOCKED_HYGIENE
    assert receipt.highest_stage_reached == FunnelStage.HYGIENE_PREFLIGHT
    assert receipt.stages_passed == ()


def test_stage2_z3_unsat_aborts_before_lean_certification():
    x = z3.Real("x")
    unsat_anchor = FormalAnchor.from_z3([x > 10, x < 0])
    receipt = evaluate_epistemic_funnel(
        "claim-unsat",
        trust_evidence=_valid_trust_evidence(),
        formal_anchor=unsat_anchor,
        implicit_assumptions=["x > 0"],
        auditor_id="independent-auditor",
    )
    assert receipt.decision == FunnelDecision.ABORTED_CHEAP_FALSIFICATION
    assert receipt.highest_stage_reached == FunnelStage.CHEAP_FALSIFICATION
    assert receipt.stages_passed == (FunnelStage.HYGIENE_PREFLIGHT,)


def test_stage3_blocks_kernel_checked_proof_with_weaker_fidelity_or_missing_assumptions():
    # 1. Even with KERNEL_CHECKED, WEAKER fidelity is blocked at Stage 3
    weaker_receipt = evaluate_epistemic_funnel(
        "claim-weaker",
        trust_evidence=_valid_trust_evidence(fidelity="WEAKER"),
        implicit_assumptions=["tangent disks have zero-measure intersection"],
        auditor_id="independent-auditor",
    )
    assert weaker_receipt.decision == FunnelDecision.BLOCKED_FIDELITY_OR_IMPLICIT_ASSUMPTIONS
    assert weaker_receipt.highest_stage_reached == FunnelStage.STATEMENT_FIDELITY

    # 2. Missing implicit assumptions (not declared and not confirmed) is blocked at Stage 3
    no_assump_receipt = evaluate_epistemic_funnel(
        "claim-implicit",
        trust_evidence=_valid_trust_evidence(),
        implicit_assumptions=[],
        no_implicit_assumptions_confirmed=False,
        auditor_id="independent-auditor",
    )
    assert no_assump_receipt.decision == FunnelDecision.BLOCKED_FIDELITY_OR_IMPLICIT_ASSUMPTIONS

    # 3. Vacuous witness corollary report is blocked at Stage 3
    stmt_sha = _valid_trust_evidence()["statement"]["sha256"]
    cor_sha = _sha("corollary")
    vacuous_witness = audit_witness_corollaries(
        "gold-gap",
        stmt_sha,
        [WitnessCorollarySpec("pos_area", "gap area > 0", cor_sha, required=True)],
        [CorollaryDerivationEvidence("pos_area", stmt_sha, False, {"status": "KERNEL_CHECKED"})],
    )
    vacuous_receipt = evaluate_epistemic_funnel(
        "claim-vacuous",
        trust_evidence=_valid_trust_evidence(),
        witness_report=vacuous_witness,
        no_implicit_assumptions_confirmed=True,
        auditor_id="independent-auditor",
    )
    assert vacuous_receipt.decision == FunnelDecision.BLOCKED_FIDELITY_OR_IMPLICIT_ASSUMPTIONS


def test_stage4_certifies_full_funnel_and_blocks_same_model_family():
    ev = _valid_trust_evidence()
    stmt_sha = ev["statement"]["sha256"]
    cor_sha = _sha("corollary area > 0")
    witness = audit_witness_corollaries(
        "gold-gap",
        stmt_sha,
        [WitnessCorollarySpec("pos_area", "gap area > 0", cor_sha, required=True)],
        [
            CorollaryDerivationEvidence(
                "pos_area",
                stmt_sha,
                True,
                {
                    "status": "KERNEL_CHECKED",
                    "toolchain": "leanprover/lean4:v4.14.0",
                    "file_sha256": _sha("Cor.lean"),
                    "statement_sha256": cor_sha,
                    "axioms": ["propext"],
                },
            )
        ],
    )

    # Same model family -> blocked at Stage 4
    same_fam = evaluate_epistemic_funnel(
        "gold-gap-same-fam",
        trust_evidence=ev,
        witness_report=witness,
        implicit_assumptions=["Tangent disks intersection has Lebesgue measure zero"],
        generator_id="mistral-gen",
        auditor_id="mistral-aud",
        generator_model_family="mistral",
        auditor_model_family="mistral",
    )
    assert same_fam.decision == FunnelDecision.BLOCKED_KERNEL_OR_AUDIT
    assert same_fam.audit_seal["overall_status"] == ProvenanceClass.SELF_REPORTED.value

    # Decoupled model family + independent auditor -> CERTIFIED
    certified = evaluate_epistemic_funnel(
        "gold-gap-certified",
        trust_evidence=ev,
        witness_report=witness,
        implicit_assumptions=["Tangent disks intersection has Lebesgue measure zero"],
        generator_id="mistral-gen",
        auditor_id="lean-independent-auditor",
        generator_model_family="mistral",
        auditor_model_family="qwen",
    )
    assert certified.decision == FunnelDecision.CERTIFIED
    assert certified.highest_stage_reached == FunnelStage.LEAN_KERNEL_CERTIFICATION
    assert certified.trust_rung == formal_trust.TrustRung.KERNEL_CHECKED.value
    assert certified.audit_seal["overall_status"] == ProvenanceClass.INDEPENDENTLY_AUDITED.value
    assert certified.audit_seal["promotable_as_verified"] is True
    assert len(certified.receipt_sha256) == 64


def test_capability_efficiency_telemetry_distinguishes_brute_force_from_learned_reuse():
    ev = _valid_trust_evidence()
    brute = CapabilityEfficiencyTelemetry(
        candidates_explored=500,
        tokens_consumed=2_000_000,
        reused_failure_lessons=0,
        self_review_revisions=0,
    )
    learned = CapabilityEfficiencyTelemetry(
        candidates_explored=10,
        tokens_consumed=25_000,
        reused_failure_lessons=4,
        self_review_revisions=2,
    )
    assert brute.is_brute_force_heavy is True
    assert learned.is_brute_force_heavy is False
    assert learned.reuse_ratio == 0.4

    receipt = evaluate_epistemic_funnel(
        "gold-gap-learned",
        trust_evidence=ev,
        no_implicit_assumptions_confirmed=True,
        generator_id="mistral-gen",
        auditor_id="lean-auditor",
        capability_telemetry=learned,
    )
    assert receipt.decision == FunnelDecision.CERTIFIED
    assert receipt.efficiency_telemetry["is_brute_force_heavy"] is False
    assert receipt.efficiency_telemetry["reused_failure_lessons"] == 4


def test_funnel_receipt_exports_from_discovery_and_packages_into_crpkg(tmp_path):
    import json
    from python.discovery import (
        AuditSeal,
        FunnelDecision as ExportedDecision,
        evaluate_epistemic_funnel as exported_evaluate,
    )
    from python.discovery.research_lifecycle import ActorRole, LifecycleService
    from python.discovery.research_package import export_package, import_package

    assert ExportedDecision is FunnelDecision
    assert AuditSeal is not None

    receipt = exported_evaluate(
        "gold-gap-crpkg",
        trust_evidence=_valid_trust_evidence(),
        implicit_assumptions=["Tangent disks intersection has zero Lebesgue measure"],
        generator_id="mistral-gen",
        auditor_id="lean-auditor",
        generator_model_family="mistral",
        auditor_model_family="qwen",
        capability_telemetry=CapabilityEfficiencyTelemetry(
            candidates_explored=5,
            tokens_consumed=12_000,
            reused_failure_lessons=2,
            self_review_revisions=1,
        ),
    )
    assert receipt.decision == FunnelDecision.CERTIFIED

    rel = "runs/funnel_receipt.json"
    receipt_path = tmp_path / rel
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(receipt.to_dict(), sort_keys=True, indent=2) + "\n").encode("utf-8")
    receipt_path.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()

    svc = LifecycleService()
    svc.create_project("funnel-demo", "FunnelReceipt package demo", template="benchmark")
    svc.submit_result("funnel-demo", "question.owner", True, "mistral-gen", ActorRole.AGENT)
    svc.submit_result(
        "funnel-demo",
        "question.statement",
        True,
        "lean-auditor",
        ActorRole.VERIFIER_TOOL,
        artifact_path=rel,
        sha256=sha,
    )
    data, manifest = export_package(svc, "funnel-demo", tmp_path)
    pkg = import_package(data)
    assert rel in pkg.summary()["artifacts"]
    assert json.loads(pkg.objects[sha].decode("utf-8"))["receipt_sha256"] == receipt.receipt_sha256
    assert manifest["audit_provenance"]["overall_status"] == ProvenanceClass.MIXED_UNAUDITED_CLAIMS.value
