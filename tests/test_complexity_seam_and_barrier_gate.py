"""
Tests for ComplexitySeamAndBarrierAuditor (ADR-DISCOVERY-213) across core, API, and CLI:
1. Valid NEXP != TC0 separation DAG passing Z3 seam entailment, regime lattice, barrier evasion accounting,
   benign hidden constants, and clean Lean/Z3-verified transcript -> VERIFIED_SEAMS_AND_BARRIERS
2. Planted depth/uniformity/Z3 seam drift (Lemma 1 proves fixed depth d=2 CAPP; Lemma 2 assumes arbitrary
   constant depth d and non-uniform TC0/poly) -> REJECTED_SEAM_QUANTIFIER_OR_REGIME_DRIFT
3. Missing Natural Proofs (largeness & constructivity both False) or missing Algebrization witness ->
   REJECTED_BARRIER_EVASION_UNACCOUNTED
4. Hidden constant blowup C(d) = 2**(2**(d**2)) dominating savings n**2 across tested scales ->
   REJECTED_ASYMPTOTIC_CROSSOVER_ILLUSION
5. Streaming JSONL multi-model transcript catching ad-hoc post-refutation patches and LLM-only acceptances ->
   REJECTED_TRANSCRIPT_AD_HOC_PATCH_OR_UNVERIFIED
6. FastAPI endpoint and CLI (`coresearcher formal complexity-seam --transcript ...`) parity
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys

from fastapi.testclient import TestClient

from api.security import require_api_key
from api.server import app
from python.discovery import ComplexitySeamAndBarrierAuditor as ExportedComplexityAuditor
from python.discovery import formal_status
from python.discovery.complexity_seam_and_barrier_gate import (
    ComplexityAuditVerdict,
    ComplexitySeamAndBarrierAuditor,
)


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _valid_complexity_spec_payload() -> dict:
    return {
        "audit_id": "nexp-tc0-valid",
        "claim_title": "NEXP is not in TC0/poly via CAPP compression",
        "lemmas": [
            {
                "lemma_id": "L1_capp_tc0",
                "provides_class": "TC0",
                "depth_regime": "ARBITRARY_CONST_D",
                "weight_regime": "POLYNOMIAL_WEIGHTS",
                "uniformity": "NON_UNIFORM_POLY",
                "quantifier_scope": "FORALL_D_EXISTS_EPS",
                "z3_variables": ["d", "eps_inv"],
                "producer_z3_guarantees": ["d >= 2", "eps_inv >= 2", "eps_inv <= 10"],
            },
            {
                "lemma_id": "L2_williams_duality",
                "provides_class": "NEXP_NOT_IN_TC0",
                "depth_regime": "ARBITRARY_CONST_D",
                "weight_regime": "POLYNOMIAL_WEIGHTS",
                "uniformity": "NON_UNIFORM_POLY",
                "quantifier_scope": "FORALL_D_EXISTS_EPS",
                "uses_lemmas": ["L1_capp_tc0"],
                "required_depth_regime": "ARBITRARY_CONST_D",
                "required_weight_regime": "POLYNOMIAL_WEIGHTS",
                "required_uniformity": "NON_UNIFORM_POLY",
                "required_quantifier_scope": "FORALL_D_EXISTS_EPS",
                "z3_variables": ["d", "eps_inv"],
                "consumer_z3_preconditions": ["d >= 2", "eps_inv >= 2"],
            },
        ],
        "barrier_evasion": {
            "target_separation": "NEXP_NEQ_TC0",
            "non_relativizing_step_id": "L2_williams_duality",
            "relativization_mechanism": "Williams easy-witness compression + diagonalization fails under relativized oracles",
            "natural_proof_step_id": "L2_williams_duality",
            "evades_largeness": True,
            "evades_constructivity": False,
            "natural_proof_mechanism": "Indirect algorithmic-to-circuit lower bound does not isolate a dense large truth-table property",
            "non_algebrizing_step_id": "L1_capp_tc0",
            "algebrization_mechanism": "Exact gate-level polynomial modulus decomposition cannot be simulated over low-degree oracle extensions",
        },
        "asymptotic_scaling": {
            "hidden_constant_expr": "4 * d",
            "savings_factor_expr": "2**(n / 8)",
            "test_depths": [2, 3, 4],
            "test_n_values": [32, 64, 128],
        },
        "transcript_records": [
            {"event_type": "COUNTEREXAMPLE_FOUND", "lemma_id": "L0_draft", "model": "gpt-5.5"},
            {
                "event_type": "ROAD_NOT_TAKEN_RECORDED",
                "lemma_id": "L0_draft",
                "model": "gpt-5.5",
                "obstruction_witness_sha256": _sha("witness-l0"),
            },
            {
                "event_type": "ACCEPT",
                "lemma_id": "L2_williams_duality",
                "model": "lean-checker",
                "verified_by": "lean4",
            },
        ],
    }


def test_valid_complexity_proof_passes_all_gates():
    assert ExportedComplexityAuditor is ComplexitySeamAndBarrierAuditor
    rep = ComplexitySeamAndBarrierAuditor.audit_payload(_valid_complexity_spec_payload())
    assert rep.verdict == ComplexityAuditVerdict.VERIFIED_SEAMS_AND_BARRIERS
    assert rep.passed is True
    assert not rep.seam_findings
    assert not rep.barrier_findings
    assert not rep.asymptotic_findings
    assert rep.transcript_summary is not None
    assert rep.transcript_summary["ad_hoc_patches_after_refutation"] == 0
    assert rep.audit_seal is not None and rep.audit_seal["promotable_as_verified"] is True


def test_planted_depth_uniformity_and_z3_seam_drift_rejected():
    payload = _valid_complexity_spec_payload()
    # L1 actually only proves fixed depth d=2 and uniform DLOGTIME, with d == 2 in Z3,
    # whereas L2 requires arbitrary constant depth d >= 3 and non-uniform TC0/poly!
    payload["lemmas"][0]["depth_regime"] = "FIXED_D2"
    payload["lemmas"][0]["uniformity"] = "DLOGTIME_UNIFORM"
    payload["lemmas"][0]["producer_z3_guarantees"] = ["d == 2", "eps_inv == 4"]
    payload["lemmas"][1]["consumer_z3_preconditions"] = ["d >= 3", "eps_inv >= 2"]

    rep = ComplexitySeamAndBarrierAuditor.audit_payload(payload)
    assert rep.verdict == ComplexityAuditVerdict.REJECTED_SEAM_QUANTIFIER_OR_REGIME_DRIFT
    assert rep.passed is False
    kinds = {f["kind"] for f in rep.seam_findings}
    assert "DEPTH_REGIME_DRIFT" in kinds
    assert "UNIFORMITY_WEAKENING_DRIFT" in kinds
    assert "Z3_PRECONDITION_ENTAILMENT_FAILED" in kinds


def test_unaccounted_natural_proof_or_algebrization_and_crossover_rejected():
    # 1. Missing Natural Proof largeness/constructivity evasion
    no_nat = _valid_complexity_spec_payload()
    no_nat["barrier_evasion"]["evades_largeness"] = False
    no_nat["barrier_evasion"]["evades_constructivity"] = False
    rep_nat = ComplexitySeamAndBarrierAuditor.audit_payload(no_nat)
    assert rep_nat.verdict == ComplexityAuditVerdict.REJECTED_BARRIER_EVASION_UNACCOUNTED
    assert rep_nat.passed is False

    # 2. Hidden constant C(d) = 2**(2**(d)) dominates savings for d=6 across tested n
    blowup = _valid_complexity_spec_payload()
    blowup["asymptotic_scaling"] = {
        "hidden_constant_expr": "2**(2**d)",
        "savings_factor_expr": "n**2",
        "test_depths": [6],
        "test_n_values": [16, 64, 256, 1024],
    }
    rep_asy = ComplexitySeamAndBarrierAuditor.audit_payload(blowup)
    assert rep_asy.verdict == ComplexityAuditVerdict.REJECTED_ASYMPTOTIC_CROSSOVER_ILLUSION
    assert rep_asy.asymptotic_findings[0]["kind"] == "ASYMPTOTIC_ILLUSION_AT_CROSSOVER"


def test_streaming_jsonl_transcript_ad_hoc_patch_and_api_cli_parity(tmp_path):
    jsonl_path = tmp_path / "multi_model_search.jsonl"
    events = [
        {"event_type": "COUNTEREXAMPLE_FOUND", "lemma_id": "L1_capp_tc0", "model": "gpt-5.5"},
        # Ad-hoc patch immediately after counterexample with no obstruction_witness_sha256!
        {"event_type": "LEMMA_REVISED", "lemma_id": "L1_capp_tc0", "model": "claude-opus"},
        # Self-approved "LGTM" by an LLM without formal Lean4/Z3 oracle
        {"event_type": "ACCEPT", "lemma_id": "L2_williams_duality", "model": "llm-judge", "verified_by": "llm_judge"},
    ]
    jsonl_path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

    spec_payload = _valid_complexity_spec_payload()
    spec_payload.pop("transcript_records", None)
    spec_file_payload = {**spec_payload, "transcript_jsonl_path": str(jsonl_path)}

    rep = ComplexitySeamAndBarrierAuditor.audit_payload(spec_file_payload)
    assert rep.verdict == ComplexityAuditVerdict.REJECTED_TRANSCRIPT_AD_HOC_PATCH_OR_UNVERIFIED
    assert rep.transcript_summary["ad_hoc_patches_after_refutation"] == 1
    assert rep.transcript_summary["llm_only_acceptances"] == 1
    assert rep.transcript_summary["distinct_models"] == ["claude-opus", "gpt-5.5", "llm-judge"]

    app.dependency_overrides[require_api_key] = lambda: "test-key"
    try:
        client = TestClient(app)
        resp = client.post("/api/discovery/formal/complexity-seam-audit", json=spec_file_payload)
        assert resp.status_code == 200, resp.text
        api_data = resp.json()
    finally:
        app.dependency_overrides.pop(require_api_key, None)

    assert api_data["sha256_receipt"] == rep.sha256_receipt

    spec_path = tmp_path / "seam_spec.json"
    spec_path.write_text(json.dumps(spec_payload), encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "python.cli.main",
            "formal",
            "complexity-seam",
            "--spec",
            str(spec_path),
            "--transcript",
            str(jsonl_path),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == formal_status.EXIT_REFUSAL
    assert json.loads(proc.stdout)["sha256_receipt"] == api_data["sha256_receipt"]
