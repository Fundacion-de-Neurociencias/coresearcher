"""
Unit, API, and CLI parity tests for ExactnessBailoutGuard (ADR-DISCOVERY-209):
- Signed int64 wraparound on 21! triggering exact Python int bailout
- float32 catastrophic cancellation ((1e8 + 1) - 1e8 == 0.0) vs exact Decimal/Fraction
- Well-conditioned fast path passing VERIFIED_FAST_PATH_WITHIN_BOUNDS
- Silent GPU/Torch clamping saturation detection and reject_on_bailout enforcement
- Ill-conditioned OLS matrix exact Fraction Gaussian elimination bailout and NaN refusal
- FastAPI REST endpoint and CLI (`coresearcher formal exactness-bailout`) parity
"""

from __future__ import annotations

import json
import math
import subprocess
import sys

import numpy as np
import pytest
from fastapi.testclient import TestClient

from api.security import require_api_key
from api.server import app
from python.discovery import formal_status
from python.discovery.exactness_bailout_guard import (
    ExactnessBailoutGuard,
    ExactnessVerdict,
    ExpressionExactnessSpec,
    LinearFitExactnessSpec,
)


def test_int64_factorial_wraparound_triggers_exact_python_bailout():
    fact20 = math.factorial(20)
    fact21 = math.factorial(21)
    wrapped_int64 = ((fact21 + (1 << 63)) % (1 << 64)) - (1 << 63)
    assert wrapped_int64 < 0

    spec = ExpressionExactnessSpec(
        audit_id="int64-21-factorial",
        expression="x * 21",
        samples=[{"x": fact20}],
        fast_results=[wrapped_int64],
        fast_dtype="int64",
    )
    report = ExactnessBailoutGuard.verify_expression_exactness(spec)

    assert report.verdict == ExactnessVerdict.BAILOUT_TO_EXACT_PYTHON
    assert report.fast_path_verified is False
    assert report.bailout_triggered is True
    assert report.overflow_indices == [0]
    assert report.exact_values_str == ["51090942171709440000"]


def test_float32_cancellation_bailout_and_well_conditioned_pass():
    cancelled_f32 = float(np.float32(1e8) + np.float32(1.0) - np.float32(1e8))
    assert cancelled_f32 == 0.0

    bad_spec = ExpressionExactnessSpec(
        audit_id="f32-cancellation",
        expression="(x + y) - x",
        samples=[{"x": 100000000, "y": 1}],
        fast_results=[cancelled_f32],
        fast_dtype="float32",
    )
    bad_report = ExactnessBailoutGuard.verify_expression_exactness(bad_spec)
    assert bad_report.verdict == ExactnessVerdict.BAILOUT_TO_EXACT_PYTHON
    assert bad_report.bailout_triggered is True
    assert bad_report.exact_values_float == pytest.approx([1.0])

    good_spec = ExpressionExactnessSpec(
        audit_id="clean-poly",
        expression="x**2 + 3*y - 5",
        samples=[{"x": 2, "y": 4}, {"x": -3, "y": 1}],
        fast_results=[11.0, 7.0],
        fast_dtype="float64",
    )
    good_report = ExactnessBailoutGuard.verify_expression_exactness(good_spec)
    assert good_report.verdict == ExactnessVerdict.VERIFIED_FAST_PATH_WITHIN_BOUNDS
    assert good_report.fast_path_verified is True
    assert good_report.bailout_triggered is False


def test_silent_clamp_saturation_detected_and_rejectable():
    spec_recover = ExpressionExactnessSpec(
        audit_id="torch-clamp-hit",
        expression="x / y",
        samples=[{"x": 10, "y": "1e-6"}, {"x": 6, "y": 2}],
        fast_results=[1e4, 3.0],
        fast_dtype="cuda_float32",
        clamp_bounds=(-1e4, 1e4),
        reject_on_bailout=False,
    )
    recover_report = ExactnessBailoutGuard.verify_expression_exactness(spec_recover)
    assert recover_report.verdict == ExactnessVerdict.BAILOUT_TO_EXACT_PYTHON
    assert recover_report.clamped_indices == [0]
    assert recover_report.bailout_triggered is True
    assert recover_report.exact_values_float[0] == pytest.approx(1e7)

    spec_reject = ExpressionExactnessSpec(
        audit_id="torch-clamp-reject",
        expression="x / y",
        samples=[{"x": 10, "y": "1e-6"}],
        fast_results=[1e4],
        fast_dtype="cuda_float32",
        clamp_bounds=(-1e4, 1e4),
        reject_on_bailout=True,
    )
    reject_report = ExactnessBailoutGuard.verify_expression_exactness(spec_reject)
    assert reject_report.verdict == ExactnessVerdict.REJECTED_FAST_PATH_UNVERIFIED_MISMATCH
    assert reject_report.fast_path_verified is False


def test_ill_conditioned_linear_fit_fraction_bailout_and_nan_rejection():
    design = [[1, 1], [1, "1.0000000001"]]
    y = [2, "2.0000000001"]
    spec = LinearFitExactnessSpec(
        audit_id="ill-cond-ols",
        design_matrix=design,
        y=y,
        beta_fast=[0.0, 2.0],
        fast_dtype="float32",
        cond_threshold=1e8,
    )
    report = ExactnessBailoutGuard.verify_linear_fit_exactness(spec)
    assert report.verdict == ExactnessVerdict.BAILOUT_TO_EXACT_PYTHON
    assert report.bailout_triggered is True
    assert report.condition_number is not None and report.condition_number >= 1e8
    assert report.exact_values_str == ["1", "1"]
    assert report.exact_values_float == pytest.approx([1.0, 1.0])

    nan_input_spec = ExpressionExactnessSpec(
        audit_id="nonfinite-input",
        expression="x + 1",
        samples=[{"x": float("nan")}],
        fast_results=[1.0],
        fast_dtype="float32",
    )
    nan_input_report = ExactnessBailoutGuard.verify_expression_exactness(nan_input_spec)
    assert nan_input_report.verdict == ExactnessVerdict.INVALID_OR_NONFINITE_INPUT
    assert nan_input_report.blocking_reasons

    nan_fast_spec = ExpressionExactnessSpec(
        audit_id="nonfinite-fast",
        expression="x + 1",
        samples=[{"x": 1}],
        fast_results=[float("nan")],
        fast_dtype="float32",
    )
    nan_fast_report = ExactnessBailoutGuard.verify_expression_exactness(nan_fast_spec)
    assert nan_fast_report.verdict == ExactnessVerdict.BAILOUT_TO_EXACT_PYTHON
    assert nan_fast_report.overflow_indices == [0]
    assert nan_fast_report.exact_values_str == ["2"]


def test_api_and_cli_exactness_bailout_parity(tmp_path):
    payload = {
        "kind": "expression",
        "audit_id": "api-cli-bailout-test",
        "expression": "(x + y) - x",
        "samples": [{"x": 100000000, "y": 1}],
        "fast_results": [0.0],
        "fast_dtype": "float32",
    }

    app.dependency_overrides[require_api_key] = lambda: "test-key"
    try:
        client = TestClient(app)
        resp = client.post("/api/discovery/formal/exactness-bailout-audit", json=payload)
        assert resp.status_code == 200, resp.text
        api_data = resp.json()
    finally:
        app.dependency_overrides.pop(require_api_key, None)

    assert api_data["verdict"] == ExactnessVerdict.BAILOUT_TO_EXACT_PYTHON.value
    assert api_data["exact_values_str"] == ["1"]

    spec_file = tmp_path / "bailout_spec.json"
    spec_file.write_text(json.dumps(payload), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "python.cli.main", "formal", "exactness-bailout", "--spec", str(spec_file)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    cli_data = json.loads(proc.stdout)
    assert cli_data["sha256_receipt"] == api_data["sha256_receipt"]

    proc_reject = subprocess.run(
        [
            sys.executable,
            "-m",
            "python.cli.main",
            "formal",
            "exactness-bailout",
            "--spec",
            str(spec_file),
            "--reject-on-bailout",
        ],
        capture_output=True,
        text=True,
    )
    assert proc_reject.returncode == formal_status.EXIT_REFUSAL
    reject_data = json.loads(proc_reject.stdout)
    assert reject_data["verdict"] == ExactnessVerdict.REJECTED_FAST_PATH_UNVERIFIED_MISMATCH.value
