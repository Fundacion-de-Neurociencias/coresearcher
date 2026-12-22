"""Tests for Neuro-Symbolic Friction Loop, Typed Cognitive Memory, and .crpkg Witness Packaging."""

import hashlib

import pytest
import z3

from python.discovery.audit_seal import AuditSeal, AuditSealError, MetricClaim, ProvenanceClass
from python.discovery.cognitive_memory import EpisodicMemory, SemanticMemory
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
