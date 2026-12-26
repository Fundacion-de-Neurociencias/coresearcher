"""
Tests for ADR-DISCOVERY-210 capabilities across core, API, and CLI:
1. Shewchuk math.fsum reduction determinism & 14,000-term non-associative cancellation bailout
2. Decision-threshold crossing detection near BIC-style cutoffs
3. formal_provenance bitwise encoding (float64 IEEE-754 hex, -0.0 normalization, DeterminismTier classification)
4. CDS-1 cross-platform conformance suite (DeterminismConformanceRunner + API/CLI parity)
5. Constructive Counterexample & Definition-Invariance Gate (CounterexampleStatementGate + API/CLI parity)
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from api.security import require_api_key
from api.server import app
from python.discovery import formal_provenance, formal_status
from python.discovery.counterexample_gate import (
    CounterexampleConstructivityKind,
    CounterexampleStatementGate,
    CounterexampleVerdict,
)
from python.discovery.determinism_conformance import (
    CDS1RunSpec,
    CDS1Verdict,
    DeterminismConformanceRunner,
)
from python.discovery.exactness_bailout_guard import (
    ExactnessBailoutGuard,
    ExactnessVerdict,
    ReductionDeterminismSpec,
)


def _sha(label: str) -> str:
    return formal_provenance.sha256_bytes(label.encode("utf-8"))


def test_14k_non_associative_reduction_bailout_and_threshold_crossing():
    # Naive left-to-right float64 sum drops all 14,000 tiny dyadic terms after 1e16
    values = [1e16] + [1.0 / 16384.0] * 14000 + [-1e16]
    spec = ReductionDeterminismSpec(
        audit_id="red-14k-cancel",
        values=values,
        decision_threshold=0.5,
        rel_tol=1e-12,
        abs_tol=1e-15,
    )
    report = ExactnessBailoutGuard.verify_reduction_determinism(spec)
    assert report.verdict == ExactnessVerdict.BAILOUT_TO_EXACT_PYTHON
    assert report.bailout_triggered is True
    assert report.fast_path_verified is False
    assert report.decision_threshold_crossed is True
    assert report.order_spread is not None and report.order_spread > 0.5
    assert report.shewchuk_fsum == pytest.approx(14000.0 / 16384.0)
    assert report.exact_values_str == ["875/1024"]
    assert report.exact_ieee754_hex == "3feb580000000000"

    # Reject mode turns bailout into hard refusal
    reject_report = ExactnessBailoutGuard.verify_reduction_determinism(
        ReductionDeterminismSpec(audit_id="red-14k-reject", values=values, reject_on_bailout=True)
    )
    assert reject_report.verdict == ExactnessVerdict.REJECTED_FAST_PATH_UNVERIFIED_MISMATCH

    # Clean dyadic sum passes without false bailout
    clean = ExactnessBailoutGuard.verify_reduction_determinism(
        ReductionDeterminismSpec(audit_id="red-clean", values=[0.5, 0.25, 1.25, 2.0])
    )
    assert clean.verdict == ExactnessVerdict.VERIFIED_FAST_PATH_WITHIN_BOUNDS
    assert clean.fast_path_verified is True
    assert clean.exact_ieee754_hex == "4010000000000000"


def test_formal_provenance_bitwise_encoding_and_tier_audit():
    assert formal_provenance.float64_ieee754_hex(-0.0) == "0000000000000000"
    assert formal_provenance.float64_ieee754_hex(0.0) == "0000000000000000"
    assert formal_provenance.ieee754_hex_to_float64("3ff0000000000000") == 1.0
    assert formal_provenance.sha256_bitwise({"x": -0.0}) == formal_provenance.sha256_bitwise({"x": 0.0})

    tier_exact = formal_provenance.audit_output_determinism({"exact_values_str": ["875/1024"], "count": 3})
    assert tier_exact["tier"] == formal_provenance.DeterminismTier.BIT_EXACT.value
    assert tier_exact["libm_sensitive_warning"] is False

    tier_bounded = formal_provenance.audit_output_determinism(
        {"score": 0.5, "lo": 0.49, "hi": 0.51, "exact_ieee754_hex": "3fe0000000000000"}
    )
    assert tier_bounded["tier"] == formal_provenance.DeterminismTier.CERTIFIED_BOUNDED.value

    tier_raw = formal_provenance.audit_output_determinism({"raw_score": 0.314159265})
    assert tier_raw["tier"] == formal_provenance.DeterminismTier.RAW_FLOAT_EXPOSED.value
    assert tier_raw["libm_sensitive_warning"] is True


def test_cds1_conformance_runner_and_api_cli_parity(tmp_path):
    report = DeterminismConformanceRunner.run(CDS1RunSpec(audit_id="cds1-unit"))
    assert report.verdict == CDS1Verdict.CDS1_CONFORMANT
    assert report.all_passed is True
    assert report.failed_cases == 0
    assert report.total_cases >= 96

    app.dependency_overrides[require_api_key] = lambda: "test-key"
    try:
        client = TestClient(app)
        resp = client.post("/api/discovery/formal/determinism-conformance", json={"audit_id": "cds1-parity"})
        assert resp.status_code == 200, resp.text
        api_data = resp.json()

        red_resp = client.post(
            "/api/discovery/formal/exactness-bailout-audit",
            json={
                "mode": "reduction",
                "audit_id": "api-reduction",
                "values": [1e16, 1.0 / 16384.0, -1e16],
            },
        )
        assert red_resp.status_code == 200, red_resp.text
        assert red_resp.json()["exact_ieee754_hex"] == formal_provenance.float64_ieee754_hex(1.0 / 16384.0)
    finally:
        app.dependency_overrides.pop(require_api_key, None)

    out_path = tmp_path / "cds1.json"
    spec_path = tmp_path / "cds1_spec.json"
    spec_path.write_text(json.dumps({"audit_id": "cds1-parity"}), encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "python.cli.main",
            "formal",
            "determinism-check",
            "--spec",
            str(spec_path),
            "--out",
            str(out_path),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    cli_data = json.loads(proc.stdout)
    assert cli_data["corpus_sha256"] == api_data["corpus_sha256"] == report.corpus_sha256
    assert cli_data["report_sha256"] == api_data["report_sha256"]


def _clean_counterexample_payload() -> dict:
    neg_sha = _sha("negated-conjecture")
    witness_payload = {"kirby_handlebody": "S4_exotic_candidate_W1", "intersection_form": [[0, 1], [1, 0]]}
    return {
        "audit_id": "ce-valid-1",
        "target_theorem_name": "ToyTopologicalConjecture",
        "require_kernel": True,
        "statement_equivalence": {
            "original_problem_id": "PROB-01",
            "original_statement_sha256": _sha("orig-conjecture"),
            "formalized_negation_sha256": neg_sha,
            "original_hypotheses": ["compact_smooth_4_manifold", "simply_connected"],
            "verified_witness_hypotheses": ["compact_smooth_4_manifold", "simply_connected"],
            "dropped_hypotheses": [],
            "weakened_ambient_space": False,
            "quantifier_flip_detected": False,
        },
        "witness": {
            "witness_id": "W-1",
            "constructivity_kind": CounterexampleConstructivityKind.LEAN_CONSTRUCTIVE_WITNESS.value,
            "witness_payload": witness_payload,
            "witness_sha256": formal_provenance.sha256_canonical(witness_payload),
            "independent_check_passed": True,
            "evaluator_summary": "Verified smooth atlas & simply-connected fundamental group pi_1=0 in Lean 4",
            "kernel_check": {
                "status": "KERNEL_CHECKED",
                "toolchain": "leanprover/lean4:v4.12.0",
                "file_sha256": _sha("lean-file"),
                "statement_sha256": neg_sha,
                "axioms": ["propext", "Classical.choice", "Quot.sound"],
            },
        },
    }


def test_counterexample_gate_accepts_verified_and_refuses_drift_sorry_and_fake_arithmetic(tmp_path):
    valid_payload = _clean_counterexample_payload()
    ok_rep = CounterexampleStatementGate.audit_payload(valid_payload)
    assert ok_rep.verdict == CounterexampleVerdict.VERIFIED_CONSTRUCTIVE_COUNTEREXAMPLE
    assert ok_rep.passed is True
    assert ok_rep.kernel_verified is True
    assert ok_rep.audit_seal is not None

    # 1. Statement drift / dropped hypothesis refusal
    drift_payload = _clean_counterexample_payload()
    drift_payload["statement_equivalence"]["dropped_hypotheses"] = ["simply_connected"]
    drift_rep = CounterexampleStatementGate.audit_payload(drift_payload)
    assert drift_rep.verdict == CounterexampleVerdict.REJECTED_STATEMENT_DRIFT_OR_DROPPED_HYPOTHESIS
    assert drift_rep.passed is False

    # 2. Lean sorryAx refusal
    sorry_payload = _clean_counterexample_payload()
    sorry_payload["witness"]["kernel_check"]["axioms"] = ["propext", "sorryAx"]
    sorry_rep = CounterexampleStatementGate.audit_payload(sorry_payload)
    assert sorry_rep.verdict == CounterexampleVerdict.REJECTED_NONCONSTRUCTIVE_OR_UNVERIFIED_WITNESS

    # 3. Non-constructive existential refusal
    noncon_payload = _clean_counterexample_payload()
    noncon_payload["require_kernel"] = False
    noncon_payload["witness"][
        "constructivity_kind"
    ] = CounterexampleConstructivityKind.PURE_EXISTENTIAL_UNWITNESSED.value
    noncon_payload["witness"]["kernel_check"] = None
    assert (
        CounterexampleStatementGate.audit_payload(noncon_payload).verdict
        == CounterexampleVerdict.REJECTED_NONCONSTRUCTIVE_OR_UNVERIFIED_WITNESS
    )

    # 4. Exact Python arithmetic catches wrapped arithmetic "counterexample" illusion
    fake_num = _clean_counterexample_payload()
    fake_num["require_kernel"] = False
    fake_num["witness"]["kernel_check"] = None
    fake_num["witness"]["constructivity_kind"] = CounterexampleConstructivityKind.EXPLICIT_EVALUABLE_TERM.value
    fake_num["witness"]["numeric_predicate_expr"] = "x * 21"
    fake_num["witness"]["numeric_samples"] = [{"x": 2432902008176640000}]
    fake_num["witness"]["expected_numeric_values"] = [-4249290049419214848]
    num_rep = CounterexampleStatementGate.audit_payload(fake_num)
    assert num_rep.verdict == CounterexampleVerdict.REJECTED_NONCONSTRUCTIVE_OR_UNVERIFIED_WITNESS

    # 5. Tampered witness_sha256 refusal
    tampered = _clean_counterexample_payload()
    tampered["witness"]["witness_sha256"] = _sha("tampered")
    assert (
        CounterexampleStatementGate.audit_payload(tampered).verdict
        == CounterexampleVerdict.REJECTED_TAMPERED_OR_INVALID_SPEC
    )

    # 6. API and CLI parity (valid pass exit 0 + drifted refusal exit EXIT_REFUSAL)
    app.dependency_overrides[require_api_key] = lambda: "test-key"
    try:
        client = TestClient(app)
        resp = client.post("/api/discovery/formal/counterexample-audit", json=valid_payload)
        assert resp.status_code == 200, resp.text
        api_data = resp.json()
    finally:
        app.dependency_overrides.pop(require_api_key, None)

    ce_spec = tmp_path / "ce_valid.json"
    ce_spec.write_text(json.dumps(valid_payload), encoding="utf-8")
    proc_ok = subprocess.run(
        [
            sys.executable,
            "-m",
            "python.cli.main",
            "formal",
            "counterexample",
            "--spec",
            str(ce_spec),
            "--require-kernel",
        ],
        capture_output=True,
        text=True,
    )
    assert proc_ok.returncode == 0, proc_ok.stderr
    assert json.loads(proc_ok.stdout)["sha256_receipt"] == api_data["sha256_receipt"]

    ce_drift = tmp_path / "ce_drift.json"
    ce_drift.write_text(json.dumps(drift_payload), encoding="utf-8")
    proc_bad = subprocess.run(
        [sys.executable, "-m", "python.cli.main", "formal", "counterexample", "--spec", str(ce_drift)],
        capture_output=True,
        text=True,
    )
    assert proc_bad.returncode == formal_status.EXIT_REFUSAL
