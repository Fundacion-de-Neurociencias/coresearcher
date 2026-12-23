"""Tests for Neuro-Symbolic Friction Loop, Typed Cognitive Memory, and .crpkg Witness Packaging."""

import hashlib

import pytest
import z3

from python.discovery.audit_seal import AuditSeal, AuditSealError, MetricClaim, ProvenanceClass
from python.discovery.cognitive_memory import (
    EpisodicMemory,
    GroundingStatus,
    JumpRationaleKind,
    OperationalConceptGrounding,
    SemanticMemory,
)
from python.discovery.neurosymbolic_friction_loop import (
    ModelSpec,
    NeuroSymbolicFrictionLoop,
)
from python.discovery.research_lifecycle import ActorRole, LifecycleService
from python.discovery.research_package import export_package, import_package
from python.discovery.sovereign_epistemic_bunker import EpistemicExpropriationBreach


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_airgap_blocks_cloud_endpoints_and_allows_local_ollama():
    local_gen = ModelSpec("qwen2.5-coder:7b", "qwen", endpoint_url="http://127.0.0.1:11434")
    local_aud = ModelSpec("llama3.2:3b", "llama", endpoint_url="http://localhost:11434")
    loop = NeuroSymbolicFrictionLoop(
        "sess-local",
        local_gen,
        local_aud,
        draft_fn=lambda p, a, rev: "draft",
        critic_fn=lambda h, a: {"unverified_assumptions": ["none"]},
    )
    assert loop.session_id == "sess-local"

    cloud_aud = ModelSpec("gpt-5", "openai", endpoint_url="https://api.openai.com/v1/chat/completions")
    with pytest.raises(EpistemicExpropriationBreach):
        NeuroSymbolicFrictionLoop(
            "sess-cloud",
            local_gen,
            cloud_aud,
            draft_fn=lambda p, a, rev: "draft",
            critic_fn=lambda h, a: {},
        )


def test_renders_verified_formally_block_before_unverified_assumptions():
    x = z3.Real("x")
    gen = ModelSpec("qwen2.5-coder:7b", "qwen")
    aud = ModelSpec("llama3.2:3b", "llama")
    loop = NeuroSymbolicFrictionLoop(
        "sess-render",
        gen,
        aud,
        draft_fn=lambda p, a, rev: f"H(z3={a.z3_status})",
        critic_fn=lambda h, a: {
            "unverified_assumptions": ["Linearity holds beyond sample range"],
            "methodological_flaws": [],
            "contradictions_with_anchor": [],
        },
    )
    res = loop.run(
        "Check threshold",
        [x > 0, x < 10],
        [("ACCEPT", "verified")],
        operator_id="scientist-1",
    )
    idx_verified = res.rendered_output.index("[0] VERIFICADO FORMALMENTE")
    idx_unverified = res.rendered_output.index("[1] HIPOTESIS Y SUPUESTOS NO VERIFICADOS")
    assert idx_verified < idx_unverified
    assert "Estado Z3: SAT" in res.rendered_output
    assert res.audit_seal["overall_status"] == ProvenanceClass.INDEPENDENTLY_AUDITED.value
    assert res.audit_seal["independently_audited_metrics"][0]["model_family"] == "llama"


def test_same_model_family_flags_blind_spot_and_downgrades_seal():
    x = z3.Int("x")
    gen = ModelSpec("qwen2.5-coder:7b", "qwen")
    aud_same_family = ModelSpec("qwen2.5-math:7b", "qwen")
    loop = NeuroSymbolicFrictionLoop(
        "sess-same-fam",
        gen,
        aud_same_family,
        draft_fn=lambda p, a, rev: "draft",
        critic_fn=lambda h, a: {"unverified_assumptions": ["assump-1"]},
    )
    res = loop.run("Check", [x >= 1], [("ACCEPT", "ok")])
    assert not res.final_audit.family_decoupled
    assert any("SAME_MODEL_FAMILY_BLIND_SPOT" in w for w in res.final_audit.warnings)
    assert res.audit_seal["overall_status"] == ProvenanceClass.SELF_REPORTED.value
    assert res.audit_seal["promotable_as_verified"] is False


def test_human_revision_triggers_z3_and_epistemic_reaudit_and_catches_contradiction():
    x = z3.Real("x")
    critic_calls = []

    def critic(hyp, anchor):
        critic_calls.append((hyp, anchor.z3_status))
        return {"unverified_assumptions": ["check boundary"]}

    def add_contradiction(note, existing):
        if "x < 0" in note:
            return [*existing, x < 0]
        return existing

    loop = NeuroSymbolicFrictionLoop(
        "sess-reaudit",
        ModelSpec("qwen2.5-coder:7b", "qwen"),
        ModelSpec("llama3.2:3b", "llama"),
        draft_fn=lambda p, a, rev: f"hyp-rev({rev})" if rev else "hyp-initial",
        critic_fn=critic,
    )
    res = loop.run(
        "Dose-response check",
        [x > 5],
        [
            ("REVISE", "Add constraint x < 0"),
            ("REJECT", "Contradiction caught by Z3 re-audit"),
        ],
        operator_id="dr-garcia",
        constraint_builder=add_contradiction,
    )
    assert res.re_audit_count == 1
    assert len(critic_calls) == 2  # initial + re-audit after REVISE
    assert res.final_anchor.z3_status == "UNSAT"
    assert any("Z3_UNSAT" in w for w in res.final_audit.warnings)
    assert res.final_status == "REJECTED"
    assert res.witness_dict["round_count"] == 2
    assert res.witness_dict["rounds"][1]["re_audited"] is True
    assert len(res.witness_dict["rounds"][1]["human_decision_sha256"]) == 64


def test_semantic_memory_blocks_self_reported_and_crpkg_embeds_witness(tmp_path):
    sem = SemanticMemory()
    self_seal = AuditSeal.build(
        "c-self",
        [MetricClaim("acc", 0.9, ProvenanceClass.SELF_REPORTED, "agent-1")],
    )
    with pytest.raises(AuditSealError, match="Cannot promote"):
        sem.promote("c-self", "unverified claim", self_seal)

    audited_seal = AuditSeal.build(
        "c-aud",
        [
            MetricClaim(
                "auroc",
                0.88,
                ProvenanceClass.INDEPENDENTLY_AUDITED,
                "agent-1",
                auditor_id="oracle-1",
                auditor_role="VERIFIER_TOOL",
                evidence_sha256=_sha("log"),
                model_family="llama",
            )
        ],
    )
    entry = sem.promote("c-aud", "audited invariant", audited_seal)
    assert entry.claim_id == "c-aud"

    # Export epistemic witness into a real .crpkg artifact
    ep = EpisodicMemory("sess-pkg")
    ep.record_round(
        hypothesis="H1",
        formal_anchor={"z3_status": "SAT", "anchor_sha256": _sha("a")},
        epistemic_audit={"family_decoupled": True},
        operator_id="dr-garcia",
        operator_decision="ACCEPT",
    )
    witness_rel = "runs/epistemic_witness.json"
    witness_sha = ep.write_witness_artifact(tmp_path / witness_rel)

    svc = LifecycleService()
    svc.create_project("neuro-pkg", "Neurosymbolic witness", template="benchmark")
    svc.submit_result("neuro-pkg", "question.owner", True, "agent-1", ActorRole.AGENT)
    svc.submit_result(
        "neuro-pkg",
        "question.statement",
        True,
        "oracle-1",
        ActorRole.VERIFIER_TOOL,
        artifact_path=witness_rel,
        sha256=witness_sha,
    )
    data, manifest = export_package(svc, "neuro-pkg", tmp_path)
    pkg = import_package(data)
    assert witness_rel in pkg.summary()["artifacts"]
    assert witness_sha in pkg.objects
    assert manifest["audit_provenance"]["overall_status"] == ProvenanceClass.MIXED_UNAUDITED_CLAIMS.value


def test_operational_grounding_gate_and_tamper_rejection():
    sem = SemanticMemory()
    audited_seal = AuditSeal.build(
        "c-rel",
        [
            MetricClaim(
                "residual_norm",
                0.01,
                ProvenanceClass.INDEPENDENTLY_AUDITED,
                "agent-1",
                auditor_id="oracle-1",
                auditor_role="VERIFIER_TOOL",
                evidence_sha256=_sha("z3-log"),
                model_family="llama",
            )
        ],
    )

    # Without grounding and without strict flag -> explicitly marked THEORETICAL_UNGROUNDED
    ungrounded = sem.promote("c-theory", "Formal invariance holds", audited_seal)
    assert ungrounded.grounding_status == GroundingStatus.THEORETICAL_UNGROUNDED.value
    assert ungrounded.operational_grounding is None

    # With strict operational grounding required -> refuses ungrounded formal claims
    with pytest.raises(AuditSealError, match="OperationalConceptGrounding is required"):
        sem.promote("c-strict-fail", "Formal invariance holds", audited_seal, require_operational_grounding=True)

    # Blank operational fields must fail loudly
    with pytest.raises(ValueError, match="must be non-empty"):
        OperationalConceptGrounding(
            concept_name="lorentz_clock_drift",
            observable_name=" ",
            measurement_protocol="atomic clock delta",
            discriminating_experiment="GPS satellite offset",
            falsifying_outcome="zero drift at orbital velocity",
        )

    # Tampered grounding SHA-256 must fail loudly
    grounding = OperationalConceptGrounding(
        concept_name="lorentz_clock_drift",
        observable_name="satellite_clock_offset_ns_per_day",
        measurement_protocol="Dual-frequency atomic clock residual against ground reference",
        discriminating_experiment="Compare GPS satellite clock rate with vs without relativistic correction",
        falsifying_outcome="Zero systematic drift (|offset| < 1 ns/day) across orbital altitudes",
        predicted_effect_direction="positive ~38,600 ns/day",
        verification_tier="RETROSPECTIVE_COHORT",
        estimated_cost_eur=250.0,
    )
    tampered = OperationalConceptGrounding(
        concept_name=grounding.concept_name,
        observable_name=grounding.observable_name,
        measurement_protocol=grounding.measurement_protocol,
        discriminating_experiment=grounding.discriminating_experiment,
        falsifying_outcome=grounding.falsifying_outcome,
        grounding_sha256="0" * 64,
    )
    with pytest.raises(AuditSealError, match="SHA-256 verification failed"):
        sem.promote("c-tampered", "Clock drift law", audited_seal, operational_grounding=tampered)

    grounded = sem.promote(
        "c-gps",
        "Clock drift law",
        audited_seal,
        operational_grounding=grounding,
        require_operational_grounding=True,
    )
    assert grounded.grounding_status == GroundingStatus.OPERATIONAL_GROUNDED.value
    assert grounded.operational_grounding is not None
    assert grounded.operational_grounding["grounding_sha256"] == grounding.grounding_sha256
    assert [e.claim_id for e in sem.list_grounded()] == ["c-gps"]
    assert [e.claim_id for e in sem.list_ungrounded()] == ["c-theory"]


def test_loop_captures_structured_expert_jump_priors_and_enforces_grounding():
    x = z3.Real("x")
    grounding = OperationalConceptGrounding(
        concept_name="scale_invariant_tau_ratio",
        observable_name="plasma_ptau217_to_abeta42_ratio",
        measurement_protocol="Mass-spec normalized assay across independent cohorts",
        discriminating_experiment="Cross-site holdout cohort ROC-AUC evaluation",
        falsifying_outcome="AUROC < 0.65 on external site cohort",
    )
    loop = NeuroSymbolicFrictionLoop(
        "sess-jump-priors",
        ModelSpec("qwen2.5-coder:7b", "qwen"),
        ModelSpec("llama3.2:3b", "llama"),
        draft_fn=lambda p, a, rev: f"H({rev or 'init'})",
        critic_fn=lambda h, a: {"unverified_assumptions": ["site batch invariance"]},
    )

    with pytest.raises(AuditSealError, match="OperationalConceptGrounding is required"):
        loop.run("Test law", [x > 0], [("ACCEPT", "ok")], require_operational_grounding=True)

    with pytest.raises(ValueError):
        loop.run(
            "Test law",
            [x > 0],
            [{"decision": "REVISE", "note": "bad kind", "jump_rationale": "NOT_A_REAL_KIND"}],
        )

    res = loop.run(
        "Test scale invariance",
        [x > 0],
        [
            {
                "decision": "REVISE",
                "note": "Enforce upper bound for assay saturation",
                "jump_rationale": JumpRationaleKind.SCALE_OR_REGIME_SHIFT,
                "invariant_hint": "ratio remains monotonic below saturation threshold x <= 10",
            },
            ("ACCEPT", "grounded and verified", JumpRationaleKind.OPERATIONAL_DEFINITION),
        ],
        operator_id="dr-menendez",
        constraint_builder=lambda note, existing: [*existing, x <= 10],
        operational_grounding=grounding,
        require_operational_grounding=True,
    )
    assert res.final_status == "ACCEPTED"
    assert res.grounding_status == GroundingStatus.OPERATIONAL_GROUNDED.value
    assert res.operational_grounding is not None
    assert len(res.expert_jump_priors) == 2
    assert res.expert_jump_priors[0]["jump_rationale"] == JumpRationaleKind.SCALE_OR_REGIME_SHIFT.value
    assert "saturation" in res.expert_jump_priors[0]["invariant_hint"]
    assert res.witness_dict["expert_jump_priors"] == list(res.expert_jump_priors)
    assert "OPERATIONAL_GROUNDED" in res.audit_seal["independently_audited_metrics"][0]["notes"]
