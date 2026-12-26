"""
Tests for Differential & State-Update Completeness Gate (`state_update_equivalence.py`)
and Pre-Flight Spec-First & Anti-Swarm-Bloat Gate (`epistemic_funnel_gate.py`) (ADR-DISCOVERY-212):
1. Uni-Dock-Rattle state-mutation boundary bug: returns both exact derivatives dE_bond and dE_vdw,
   but drops dE_vdw when updating state["grad"] -> REJECTED_RETURN_MATCH_STATE_MISMATCH
2. Valid refactored vector/loop implementation updating exact state["grad"] and return -> EQUIVALENT_RETURN_AND_STATE_UPDATES
3. Unconsumed intermediate computed term detection -> REJECTED_UNCONSUMED_COMPUTED_TERM
4. Spec-First Anti-Swarm-Bloat blocking 128-agent brute-force swarm without spec/budget and allowing 2-agent spec-first run
5. Stage 1 epistemic_funnel_gate enforcement + REST API & CLI parity
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys

from fastapi.testclient import TestClient

from api.security import require_api_key
from api.server import app
from python.discovery import (
    CapabilityEfficiencyTelemetry,
    FunnelDecision,
    FunnelStage,
    StateEquivalenceVerdict,
    StateUpdateEquivalenceAuditor,
    SwarmExecutionContract,
    evaluate_epistemic_funnel,
    formal_status,
    verify_spec_first_swarm,
)


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _unidock_ref_code() -> str:
    return """
def compute_and_update(x, y, state):
    dE_bond = 2 * x + y
    dE_vdw = 3 * y**2
    state["grad"] = state["grad"] + dE_bond + dE_vdw
    return dE_bond, dE_vdw
"""


def _unidock_buggy_fast_code() -> str:
    return """
def compute_and_update_fast(x, y, state):
    dE_bond = x + x + y
    dE_vdw = 3 * (y * y)
    # Deliberate omission of dE_vdw in atom gradient update (returns still pass!)
    state["grad"] += dE_bond
    return dE_bond, dE_vdw
"""


def _unidock_fixed_fast_code() -> str:
    return """
def compute_and_update_fast(x, y, state):
    total_grad_step = 2 * x + y + 3 * (y * y)
    state["grad"] += total_grad_step
    return x + x + y, 3 * y**2
"""


def test_unidock_rattle_catches_return_match_but_state_update_omission():
    buggy_rep = StateUpdateEquivalenceAuditor.audit_payload(
        {
            "audit_id": "unidock-omitted-grad",
            "claim_title": "Fast gradient kernel omits vdw term during state mutation",
            "reference_code": _unidock_ref_code(),
            "candidate_code": _unidock_buggy_fast_code(),
            "state_targets": ["state['grad']"],
        }
    )
    assert buggy_rep.verdict == StateEquivalenceVerdict.REJECTED_RETURN_MATCH_STATE_MISMATCH
    assert buggy_rep.passed is False
    assert buggy_rep.return_equivalent is True
    assert buggy_rep.state_updates_equivalent is False
    assert buggy_rep.return_matches_but_state_diverges is True
    assert "y**2" in buggy_rep.state_deltas["state['grad']"]
    assert buggy_rep.audit_seal is not None and buggy_rep.audit_seal["promotable_as_verified"] is True

    fixed_rep = StateUpdateEquivalenceAuditor.audit_payload(
        {
            "audit_id": "unidock-fixed-grad",
            "claim_title": "Verified fast kernel preserves return and state mutation",
            "reference_code": _unidock_ref_code(),
            "candidate_code": _unidock_fixed_fast_code(),
            "state_targets": ["state['grad']"],
        }
    )
    assert fixed_rep.verdict == StateEquivalenceVerdict.EQUIVALENT_RETURN_AND_STATE_UPDATES
    assert fixed_rep.passed is True
    assert fixed_rep.return_equivalent is True
    assert fixed_rep.state_updates_equivalent is True
    assert fixed_rep.state_deltas["state['grad']"] == "0"


def test_bounded_loop_equivalence_and_unconsumed_intermediate_detection():
    # Exact unrolled loop equivalence
    loop_rep = StateUpdateEquivalenceAuditor.audit_payload(
        {
            "audit_id": "loop-vs-closed-form",
            "reference_code": """
def ref_acc(x, state):
    for i in range(3):
        state['energy'] += x
    return state['energy']
""",
            "candidate_code": """
def fast_acc(x, state):
    state['energy'] = state['energy'] + 3 * x
    return state['energy']
""",
            "state_targets": ["state['energy']"],
        }
    )
    assert loop_rep.verdict == StateEquivalenceVerdict.EQUIVALENT_RETURN_AND_STATE_UPDATES
    assert loop_rep.passed is True

    # Identical state mutation on output, but candidate computes an unused derivative `dead_term`
    dead_rep = StateUpdateEquivalenceAuditor.audit_payload(
        {
            "audit_id": "unconsumed-term",
            "reference_code": "def ref_k(x):\n    return 2 * x\n",
            "candidate_code": "def cand_k(x):\n    dead_term = x**3\n    return 2 * x\n",
            "strict_unconsumed_intermediates": True,
        }
    )
    assert dead_rep.verdict == StateEquivalenceVerdict.REJECTED_UNCONSUMED_COMPUTED_TERM
    assert dead_rep.unconsumed_candidate_terms == ("dead_term",)


def test_spec_first_anti_swarm_bloat_gate_in_funnel():
    # Brute-force 128-subagent swarm without written spec or budget cap is blocked at Stage 1
    bad_swarm = SwarmExecutionContract(
        spec_sha256="",
        spec_summary="Just vibe-build a pong game with 128 agents",
        planned_agents=1,
        planned_subagents=128,
        max_budget_usd=0.0,
        estimated_cost_usd=8000.0,
        frozen_acceptance_criteria=(),
    )
    chk_bad = verify_spec_first_swarm(bad_swarm)
    assert chk_bad["passed"] is False
    assert chk_bad["verdict"] == FunnelDecision.BLOCKED_UNSPECIFIED_SWARM_OR_BUDGET.value
    assert len(chk_bad["blockers"]) >= 3

    # Well-specified 2-agent contract ($36 vs $50 budget) passes
    good_contract = SwarmExecutionContract(
        spec_sha256=_sha("ping-pong-formal-spec-v1"),
        spec_summary="Written architecture & invariant contract before launching generator + verifier",
        planned_agents=2,
        planned_subagents=0,
        max_budget_usd=50.0,
        estimated_cost_usd=36.0,
        frozen_acceptance_criteria=("ball_conservation", "score_monotonicity"),
    )
    chk_good = verify_spec_first_swarm(good_contract)
    assert chk_good["passed"] is True

    # Stage 1 blocks inside evaluate_epistemic_funnel BEFORE touching Z3/Lean
    receipt_blocked = evaluate_epistemic_funnel(
        "swarm-unbounded",
        trust_evidence={},
        swarm_contract=bad_swarm,
    )
    assert receipt_blocked.decision == FunnelDecision.BLOCKED_UNSPECIFIED_SWARM_OR_BUDGET
    assert receipt_blocked.highest_stage_reached == FunnelStage.HYGIENE_PREFLIGHT

    # enforce_spec_first=True also blocks brute-force telemetry without contract
    receipt_bf = evaluate_epistemic_funnel(
        "brute-force-no-contract",
        trust_evidence={},
        capability_telemetry=CapabilityEfficiencyTelemetry(candidates_explored=500, reused_failure_lessons=0),
        enforce_spec_first=True,
    )
    assert receipt_bf.decision == FunnelDecision.BLOCKED_UNSPECIFIED_SWARM_OR_BUDGET


def test_api_and_cli_state_update_and_spec_first_parity(tmp_path):
    su_payload = {
        "audit_id": "api-cli-unidock",
        "reference_code": _unidock_ref_code(),
        "candidate_code": _unidock_buggy_fast_code(),
        "state_targets": ["state['grad']"],
    }
    sf_payload = {
        "spec_sha256": _sha("written-spec"),
        "planned_agents": 2,
        "planned_subagents": 0,
        "max_budget_usd": 50.0,
        "estimated_cost_usd": 36.0,
        "frozen_acceptance_criteria": ["invariant_a"],
    }

    app.dependency_overrides[require_api_key] = lambda: "test-key"
    try:
        client = TestClient(app)
        resp_su = client.post("/api/discovery/formal/state-update-equivalence", json=su_payload)
        assert resp_su.status_code == 200, resp_su.text
        api_su = resp_su.json()

        resp_sf = client.post("/api/discovery/formal/spec-first-swarm-audit", json=sf_payload)
        assert resp_sf.status_code == 200, resp_sf.text
        api_sf = resp_sf.json()
    finally:
        app.dependency_overrides.pop(require_api_key, None)

    assert api_su["verdict"] == StateEquivalenceVerdict.REJECTED_RETURN_MATCH_STATE_MISMATCH.value
    assert api_sf["passed"] is True

    su_file = tmp_path / "su.json"
    su_file.write_text(json.dumps(su_payload), encoding="utf-8")
    proc_su = subprocess.run(
        [sys.executable, "-m", "python.cli.main", "formal", "state-update-equiv", "--spec", str(su_file)],
        capture_output=True,
        text=True,
    )
    assert proc_su.returncode == formal_status.EXIT_REFUSAL
    assert json.loads(proc_su.stdout)["sha256_receipt"] == api_su["sha256_receipt"]

    sf_file = tmp_path / "sf.json"
    sf_file.write_text(json.dumps(sf_payload), encoding="utf-8")
    proc_sf = subprocess.run(
        [sys.executable, "-m", "python.cli.main", "formal", "spec-first-check", "--spec", str(sf_file)],
        capture_output=True,
        text=True,
    )
    assert proc_sf.returncode == 0, proc_sf.stderr
    assert json.loads(proc_sf.stdout)["sha256_receipt"] == api_sf["sha256_receipt"]
