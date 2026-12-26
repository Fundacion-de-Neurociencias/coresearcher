"""
Tests for ResidualEquivalenceAuditor (ADR-DISCOVERY-211):
1. Schrödinger-to-classical Hamilton-Jacobi reduction omitting the Bohm/Madelung quantum potential
   Q = -hbar^2/(2*m) * R''(x)/R(x):
   - Detects omitted residual R != 0 and singular perturbation drop (hbar^2 * d^2R/dx^2)
   - Detects that all submitted plane-wave / constant-amplitude examples vanish on R == 0 (confounded special cases)
   - Synthesizes an anharmonic/curved non-degenerate counterexample verified through CounterexampleStatementGate
2. Genuine exact equivalence (via rewrite_substitutions expanding derivatives accurately) -> EXACT_SYMBOLIC_EQUIVALENCE
3. Scoped conditional reduction explicitly declaring R(x) = 1 -> VALID_CONDITIONAL_REDUCTION
4. Polynomial / viscous singular perturbation (viscous Burgers vs inviscid Burgers) with Z3 counterexample synthesis
5. FastAPI endpoint and CLI (`coresearcher formal residual-equiv`) parity
"""

from __future__ import annotations

import json
import subprocess
import sys

from fastapi.testclient import TestClient

from api.security import require_api_key
from api.server import app
from python.discovery import formal_status
from python.discovery.counterexample_gate import CounterexampleVerdict
from python.discovery.residual_equivalence_gate import (
    ResidualEquivalenceAuditor,
    ResidualEquivalenceVerdict,
)


def _schrodinger_classical_claim_payload() -> dict:
    return {
        "audit_id": "schrodinger-madelung-gap",
        "claim_title": "Schrodinger equation equals classical Hamilton-Jacobi for all potentials",
        "independent_vars": ["x"],
        "function_symbols": ["R", "S", "V"],
        "auxiliary_parameters": ["m", "E"],
        "singular_perturbation_params": ["hbar"],
        # Quantum Hamilton-Jacobi equation = classical Hamilton-Jacobi + quantum potential -(hbar^2/(2m))*R''/R
        "original_lhs": "Derivative(S(x), x)**2/(2*m) + V(x) - hbar**2*Derivative(R(x), (x, 2))/(2*m*R(x)) - E",
        "reduced_lhs": "Derivative(S(x), x)**2/(2*m) + V(x) - E",
        "submitted_examples": [
            {
                "example_id": "ex-plane-wave",
                "description": "Free plane wave has constant amplitude R(x) = 1, where quantum potential Q = 0.",
                "substitutions": {"R(x)": "1"},
            },
            {
                "example_id": "ex-linear-envelope",
                "description": "Linear amplitude R(x) = a*x + b has R''(x) = 0, so Q = 0.",
                "substitutions": {"R(x)": "2*x + 3"},
            },
        ],
        "exact_equivalence_claimed": True,
        "claimed_scope": "general",
    }


def test_schrodinger_madelung_omitted_quantum_potential_and_complicit_examples():
    payload = _schrodinger_classical_claim_payload()
    report = ResidualEquivalenceAuditor.audit_payload(payload)

    assert report.verdict == ResidualEquivalenceVerdict.REJECTED_OMITTED_RESIDUAL_TERM
    assert report.passed is False
    assert report.equivalent_in_general is False
    assert report.residual_is_zero is False
    assert "hbar**2" in report.omitted_residual_term
    assert "R(x)" in report.omitted_residual_term
    assert report.max_original_deriv_order == 2
    assert report.max_reduced_deriv_order == 1
    assert report.singular_perturbation_dropped is True
    assert report.submitted_examples_count == 2
    assert report.submitted_examples_all_degenerate is True
    assert report.confounded_special_case_claim is True
    assert report.non_degenerate_counterexample is not None
    assert report.non_degenerate_counterexample["residual_at_witness"] != "0"
    assert report.counterexample_gate_report is not None
    assert (
        report.counterexample_gate_report["verdict"] == CounterexampleVerdict.VERIFIED_CONSTRUCTIVE_COUNTEREXAMPLE.value
    )
    assert report.audit_seal is not None and report.audit_seal["promotable_as_verified"] is True


def test_exact_rewrite_equivalence_and_valid_conditional_reduction():
    # Genuine exact identity after expanding polar substitution u(x) = f(x)*g(x)
    exact_payload = {
        "audit_id": "exact-leibniz-identity",
        "claim_title": "Exact product rule reduction",
        "independent_vars": ["x"],
        "function_symbols": ["u", "f", "g"],
        "original_lhs": "Derivative(u(x), x)",
        "reduced_lhs": "f(x)*Derivative(g(x), x) + g(x)*Derivative(f(x), x)",
        "rewrite_substitutions": {"u(x)": "f(x)*g(x)"},
        "exact_equivalence_claimed": True,
    }
    exact_rep = ResidualEquivalenceAuditor.audit_payload(exact_payload)
    assert exact_rep.verdict == ResidualEquivalenceVerdict.EXACT_SYMBOLIC_EQUIVALENCE
    assert exact_rep.passed is True
    assert exact_rep.residual_is_zero is True
    assert exact_rep.equivalent_in_general is True
    assert exact_rep.omitted_residual_term == "0"

    # Scoped conditional claim explicitly assuming constant amplitude R(x) = 1
    cond_payload = _schrodinger_classical_claim_payload()
    cond_payload["audit_id"] = "schrodinger-conditional"
    cond_payload["exact_equivalence_claimed"] = False
    cond_payload["claimed_scope"] = "conditional"
    cond_payload["claimed_degeneracy_conditions"] = ["R(x) = 1"]
    cond_rep = ResidualEquivalenceAuditor.audit_payload(cond_payload)
    assert cond_rep.verdict == ResidualEquivalenceVerdict.VALID_CONDITIONAL_REDUCTION
    assert cond_rep.passed is True
    assert cond_rep.equivalent_in_general is False


def test_viscous_singular_perturbation_and_z3_algebraic_witness():
    # Algebraic polynomial identity omission: claims (x + eps*y)**2 == x**2
    alg_payload = {
        "audit_id": "alg-eps-drop",
        "claim_title": "Dropping O(eps) polynomial terms in general identity",
        "independent_vars": ["x", "y"],
        "singular_perturbation_params": ["eps"],
        "original_lhs": "(x + eps*y)**2",
        "reduced_lhs": "x**2",
        "submitted_examples": [
            {"example_id": "ex-y0", "description": "Zero perturbation y=0", "substitutions": {"y": "0"}}
        ],
        "exact_equivalence_claimed": True,
    }
    alg_rep = ResidualEquivalenceAuditor.audit_payload(alg_payload)
    assert alg_rep.verdict == ResidualEquivalenceVerdict.REJECTED_OMITTED_RESIDUAL_TERM
    assert alg_rep.singular_perturbation_dropped is True
    assert alg_rep.confounded_special_case_claim is True
    assert alg_rep.non_degenerate_counterexample is not None
    assert alg_rep.non_degenerate_counterexample["probe_kind"] == "Z3_EXACT_RATIONAL_WITNESS"


def test_api_and_cli_residual_equivalence_parity(tmp_path):
    bad_payload = _schrodinger_classical_claim_payload()
    good_payload = {
        "audit_id": "exact-chain-rule",
        "independent_vars": ["x"],
        "function_symbols": ["g"],
        "original_lhs": "Derivative(exp(g(x)), x)",
        "reduced_lhs": "exp(g(x))*Derivative(g(x), x)",
    }

    app.dependency_overrides[require_api_key] = lambda: "test-key"
    try:
        client = TestClient(app)
        resp_bad = client.post("/api/discovery/formal/residual-equivalence-audit", json=bad_payload)
        assert resp_bad.status_code == 200, resp_bad.text
        api_bad = resp_bad.json()

        resp_good = client.post("/api/discovery/formal/residual-equivalence-audit", json=good_payload)
        assert resp_good.status_code == 200, resp_good.text
        api_good = resp_good.json()
    finally:
        app.dependency_overrides.pop(require_api_key, None)

    assert api_bad["verdict"] == ResidualEquivalenceVerdict.REJECTED_OMITTED_RESIDUAL_TERM.value
    assert api_good["verdict"] == ResidualEquivalenceVerdict.EXACT_SYMBOLIC_EQUIVALENCE.value

    bad_file = tmp_path / "schrodinger_bad.json"
    bad_file.write_text(json.dumps(bad_payload), encoding="utf-8")
    proc_bad = subprocess.run(
        [sys.executable, "-m", "python.cli.main", "formal", "residual-equiv", "--spec", str(bad_file)],
        capture_output=True,
        text=True,
    )
    assert proc_bad.returncode == formal_status.EXIT_REFUSAL
    assert json.loads(proc_bad.stdout)["sha256_receipt"] == api_bad["sha256_receipt"]

    good_file = tmp_path / "exact_good.json"
    good_file.write_text(json.dumps(good_payload), encoding="utf-8")
    proc_good = subprocess.run(
        [sys.executable, "-m", "python.cli.main", "formal", "residual-equiv", "--spec", str(good_file)],
        capture_output=True,
        text=True,
    )
    assert proc_good.returncode == 0, proc_good.stderr
    assert json.loads(proc_good.stdout)["sha256_receipt"] == api_good["sha256_receipt"]
