"""
Planted-defect, non-vacuity, and full-channel tests for SearchForkAuditor
(Roads Not Taken / Unmotivated 'Rabbit-in-Hat' Jump Detection):
- Genetically explained derivation vs. unmotivated 'minute-42 rabbit' jump
- Tampered fork_sha256, invalid witness SHA-256, dangling pivot, and cyclic DAG rejections
- Tautological fork restatement rejection
- Automatic fork recording in NeuroSymbolicFrictionLoop + EpisodicMemory
- .crpkg research_package search_fork_provenance embedding and tamper rejection
- FastAPI endpoint and CLI (`coresearcher formal search-forks`) parity
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys

import pytest
import z3
from fastapi.testclient import TestClient

from api.security import require_api_key
from api.server import app
from python.discovery.neurosymbolic_friction_loop import ModelSpec, NeuroSymbolicFrictionLoop
from python.discovery.research_lifecycle import ActorRole, LifecycleService
from python.discovery.research_package import PackageError, export_package, import_package
from python.discovery.search_fork_auditor import (
    ForkObstructionKind,
    ForkVerdict,
    PivotStepSpec,
    RoadNotTakenRecord,
    SearchForkAuditor,
    SearchForkAuditSpec,
)
from tests.test_research_package import build as build_package_project
from tests.test_research_package import repack


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_genetically_explained_vs_unmotivated_rabbit_jump():
    pivots = [
        PivotStepSpec(
            step_id="S0",
            description="Setup bounded operator T on Banach space",
            is_auxiliary_jump=False,
        ),
        PivotStepSpec(
            step_id="S1",
            description="Construct dual-compactness perturbation anchor K_eps",
            is_auxiliary_jump=True,
            parent_step_ids=("S0",),
            jump_rationale="BOUNDARY_CONSTRAINT",
        ),
        PivotStepSpec(
            step_id="S2",
            description="Conclude nontrivial closed invariant subspace",
            is_auxiliary_jump=False,
            parent_step_ids=("S1",),
        ),
    ]

    # 1. Without any RoadNotTakenRecord -> S1 is a 'rabbit out of a hat'
    rabbit_rep = SearchForkAuditor.audit(
        SearchForkAuditSpec(
            audit_id="rabbit-case",
            pivots=pivots,
            roads_not_taken=[],
            require_motivated_jumps=True,
        )
    )
    assert rabbit_rep.verdict == ForkVerdict.VERIFIED_UNMOTIVATED_JUMP
    assert rabbit_rep.passed is False
    assert rabbit_rep.unmotivated_jump_ids == ["S1"]
    assert rabbit_rep.motivational_coverage_ratio == 0.0

    # 2. With a valid closed fork motivating S1 -> GENETICALLY_EXPLAINED_DERIVATION
    fork = RoadNotTakenRecord(
        road_id="fork-direct-spectral",
        naive_approach="Apply direct spectral projection without compact perturbation",
        obstruction_kind=ForkObstructionKind.COUNTEREXAMPLE_WITNESS,
        obstruction_summary="Quasinilpotent shift has empty point spectrum; spectral projection collapses to {0}.",
        obstruction_witness_sha256=_sha("quasinilpotent-counterexample"),
        unblocked_pivot_id="S1",
    )
    explained_rep = SearchForkAuditor.audit(
        SearchForkAuditSpec(
            audit_id="explained-case",
            pivots=pivots,
            roads_not_taken=[fork],
            require_motivated_jumps=True,
        )
    )
    assert explained_rep.verdict == ForkVerdict.GENETICALLY_EXPLAINED_DERIVATION
    assert explained_rep.passed is True
    assert explained_rep.motivated_jump_count == 1
    assert explained_rep.motivational_coverage_ratio == 1.0
    assert explained_rep.story_outline[1]["motivated"] is True
    assert explained_rep.story_outline[1]["forks_leading_here"][0]["road_id"] == "fork-direct-spectral"


def test_planted_defects_broken_forks_cycles_tampering_and_tautology():
    # 1. Invalid witness SHA-256 fails on construction
    with pytest.raises(ValueError, match="64-char lowercase hex"):
        RoadNotTakenRecord(
            road_id="bad-sha",
            naive_approach="naive",
            obstruction_kind=ForkObstructionKind.Z3_UNSAT_CORE,
            obstruction_summary="unsat",
            obstruction_witness_sha256="not-a-sha",
            unblocked_pivot_id="S1",
        )

    # 2. Tampered fork_sha256 -> BROKEN_FORK_PROVENANCE
    p0 = PivotStepSpec("S0", "Root", is_auxiliary_jump=False)
    p1 = PivotStepSpec("S1", "Construct auxiliary bridge", is_auxiliary_jump=True, parent_step_ids=("S0",))
    tampered_fork = RoadNotTakenRecord(
        road_id="f-tamper",
        naive_approach="Direct bound",
        obstruction_kind=ForkObstructionKind.Z3_UNSAT_CORE,
        obstruction_summary="UNSAT core on x < 0 & x > 1",
        obstruction_witness_sha256=_sha("core"),
        unblocked_pivot_id="S1",
        fork_sha256="0" * 64,
    )
    rep_tamper = SearchForkAuditor.audit(SearchForkAuditSpec("tamper", [p0, p1], [tampered_fork]))
    assert rep_tamper.verdict == ForkVerdict.BROKEN_FORK_PROVENANCE
    assert rep_tamper.passed is False

    # 3. Cyclic parent_step_ids -> BROKEN_FORK_PROVENANCE
    c1 = PivotStepSpec("A", "Step A", is_auxiliary_jump=False, parent_step_ids=("B",))
    c2 = PivotStepSpec("B", "Step B", is_auxiliary_jump=False, parent_step_ids=("A",))
    rep_cycle = SearchForkAuditor.audit(SearchForkAuditSpec("cycle", [c1, c2], []))
    assert rep_cycle.verdict == ForkVerdict.BROKEN_FORK_PROVENANCE
    assert rep_cycle.passed is False

    # 4. Dangling unblocked_pivot_id -> BROKEN_FORK_PROVENANCE
    dangling_fork = RoadNotTakenRecord(
        road_id="f-dangling",
        naive_approach="Direct bound",
        obstruction_kind=ForkObstructionKind.GRAVEYARD_REFUTATION,
        obstruction_summary="Graveyard match",
        obstruction_witness_sha256=_sha("graveyard"),
        unblocked_pivot_id="DOES_NOT_EXIST",
    )
    rep_dangling = SearchForkAuditor.audit(SearchForkAuditSpec("dangling", [p0, p1], [dangling_fork]))
    assert rep_dangling.verdict == ForkVerdict.BROKEN_FORK_PROVENANCE

    # 5. Tautological fork restating pivot description -> BROKEN_FORK_PROVENANCE
    taut_fork = RoadNotTakenRecord(
        road_id="f-taut",
        naive_approach="Construct auxiliary bridge",
        obstruction_kind=ForkObstructionKind.EMPIRICAL_FAILURE,
        obstruction_summary="Same text",
        obstruction_witness_sha256=_sha("taut"),
        unblocked_pivot_id="S1",
    )
    rep_taut = SearchForkAuditor.audit(SearchForkAuditSpec("taut", [p0, p1], [taut_fork]))
    assert rep_taut.verdict == ForkVerdict.BROKEN_FORK_PROVENANCE


def test_friction_loop_records_search_forks_and_crpkg_verifies_them(tmp_path):
    x = z3.Real("x")
    loop = NeuroSymbolicFrictionLoop(
        "sess-forks",
        ModelSpec("qwen2.5-coder:7b", "qwen"),
        ModelSpec("llama3.2:3b", "llama"),
        draft_fn=lambda p, a, rev: "Repaired domain x > 0" if rev else "Unbounded linear fit x <= -1",
        critic_fn=lambda h, a: {
            "unverified_assumptions": [],
            "contradictions_with_anchor": ["Negative concentration impossible"] if "Unbounded" in h else [],
        },
    )
    res = loop.run(
        "Derive monotone concentration bound",
        [x > 0, x < -1],  # initial UNSAT forces a fork!
        [
            {
                "decision": "REVISE",
                "note": "Drop spurious upper bound x < -1 and enforce positive domain",
                "jump_rationale": "BOUNDARY_CONSTRAINT",
                "naive_approach": "Unbounded linear fit x <= -1",
                "obstruction_kind": "Z3_UNSAT_CORE",
                "obstruction_summary": "x > 0 and x < -1 are mutually UNSAT in Z3",
            },
            ("ACCEPT", "Verified after fork repair"),
        ],
        operator_id="dr-menendez",
        constraint_builder=lambda note, existing: [x > 0, x <= 10],
    )
    assert res.final_status == "ACCEPTED"
    assert res.search_fork_audit is not None
    assert res.search_fork_audit["verdict"] == ForkVerdict.GENETICALLY_EXPLAINED_DERIVATION.value
    assert res.search_fork_audit["motivated_jump_count"] == 1
    assert len(res.witness_dict["roads_not_taken"]) == 1

    # Package witness with roads_not_taken into .crpkg and verify provenance + tamper refusal
    witness_rel = "runs/epistemic_witness.json"
    witness_sha = loop.episodic.write_witness_artifact(tmp_path / witness_rel)
    svc: LifecycleService = build_package_project(tmp_path)
    svc.rework("oracle", "EXECUTION", "maintainer", "attach search-fork witness")
    svc.submit_result(
        "oracle",
        "execution.raw_outputs",
        True,
        "oracle-verifier",
        ActorRole.VERIFIER_TOOL,
        artifact_path=witness_rel,
        sha256=witness_sha,
    )
    pkg_bytes, manifest = export_package(svc, "oracle", tmp_path)
    assert "search_fork_provenance" in manifest
    assert manifest["search_fork_provenance"]["overall_status"] == ForkVerdict.GENETICALLY_EXPLAINED_DERIVATION.value
    assert manifest["search_fork_provenance"]["total_roads_not_taken"] == 1

    imported = import_package(pkg_bytes)
    assert "search_fork_provenance" in imported.summary()
    assert "## Search Forks (Roads Not Taken)" in imported.readme

    # Tampering with search_fork_provenance in manifest must be refused on import
    def tamper_fork_prov(members):
        m = json.loads(members["manifest.json"])
        m["search_fork_provenance"]["total_roads_not_taken"] = 999
        return {**members, "manifest.json": json.dumps(m).encode("utf-8")}

    with pytest.raises(PackageError, match="search fork provenance"):
        import_package(repack(pkg_bytes, tamper_fork_prov))


def test_api_and_cli_search_forks_parity(tmp_path):
    payload = {
        "audit_id": "api-cli-fork-test",
        "pivots": [
            {"step_id": "P0", "description": "Baseline assumption", "is_auxiliary_jump": False},
            {
                "step_id": "P1",
                "description": "Introduce invariant subspace perturbation",
                "is_auxiliary_jump": True,
                "parent_step_ids": ["P0"],
            },
        ],
        "roads_not_taken": [
            {
                "road_id": "R1",
                "naive_approach": "Direct eigenvalue decomposition",
                "obstruction_kind": "COUNTEREXAMPLE_WITNESS",
                "obstruction_summary": "Fails for quasinilpotent operators on infinite-dimensional Banach spaces",
                "obstruction_witness_sha256": _sha("cex"),
                "unblocked_pivot_id": "P1",
            }
        ],
        "require_motivated_jumps": True,
    }

    app.dependency_overrides[require_api_key] = lambda: "test-key"
    try:
        client = TestClient(app)
        resp = client.post("/api/discovery/formal/search-fork-audit", json=payload)
        assert resp.status_code == 200, resp.text
        api_data = resp.json()
    finally:
        app.dependency_overrides.pop(require_api_key, None)

    assert api_data["verdict"] == ForkVerdict.GENETICALLY_EXPLAINED_DERIVATION.value
    assert api_data["passed"] is True

    spec_file = tmp_path / "fork_spec.json"
    spec_file.write_text(json.dumps(payload), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-m", "python.cli.main", "formal", "search-forks", "--spec", str(spec_file)],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    cli_data = json.loads(proc.stdout)
    assert cli_data["sha256_receipt"] == api_data["sha256_receipt"]
