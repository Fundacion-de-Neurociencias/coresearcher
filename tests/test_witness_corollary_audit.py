"""Tests for Witness Corollary Audit (preventing vacuous formalizations)."""

import hashlib

from python.discovery.audit_seal import ProvenanceClass
from python.discovery.witness_corollary_audit import (
    CorollaryDerivationEvidence,
    WitnessAuditVerdict,
    WitnessCorollarySpec,
    audit_witness_corollaries,
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _kernel_check(statement_sha: str, axioms=None, status="KERNEL_CHECKED"):
    return {
        "status": status,
        "toolchain": "leanprover/lean4:v4.14.0",
        "file_sha256": _sha("SchanuelCorollaries.lean"),
        "statement_sha256": statement_sha,
        "axioms": list(axioms) if axioms is not None else ["propext", "Classical.choice", "Quot.sound"],
    }


def test_schanuel_witness_corollaries_all_verified():
    schanuel_sha = _sha("theorem schanuel_conjecture ...")
    c1_sha = _sha("theorem e_pi_alg_indep ...")
    c2_sha = _sha("theorem e_plus_pi_transcendental ...")

    specs = [
        WitnessCorollarySpec("e_pi_indep", "Algebraic independence of e and pi", c1_sha, required=True),
        WitnessCorollarySpec("e_plus_pi", "Transcendence of e + pi", c2_sha, required=True),
    ]
    derivs = [
        CorollaryDerivationEvidence("e_pi_indep", schanuel_sha, True, _kernel_check(c1_sha)),
        CorollaryDerivationEvidence("e_plus_pi", schanuel_sha, True, _kernel_check(c2_sha)),
    ]

    report = audit_witness_corollaries(
        "schanuel-claim-01",
        schanuel_sha,
        specs,
        derivs,
        generator_id="openai-prover",
        auditor_id="independent-lean-checker",
        auditor_role="VERIFIER_TOOL",
    )
    assert report.verdict == WitnessAuditVerdict.COROLLARIES_VERIFIED
    assert report.statement_audit_outcome == "PASS"
    assert report.verified_corollaries == ("e_pi_indep", "e_plus_pi")
    assert report.failed_corollaries == ()
    assert report.audit_seal["overall_status"] == ProvenanceClass.INDEPENDENTLY_AUDITED.value


def test_sorry_axiom_or_bypass_marks_theorem_vacuous_relative_to_intent():
    schanuel_sha = _sha("theorem schanuel_conjecture ...")
    c1_sha = _sha("theorem e_plus_pi_transcendental ...")
    specs = [WitnessCorollarySpec("e_plus_pi", "Transcendence of e + pi", c1_sha, required=True)]

    # 1. Uses sorryAx -> rejected
    r_sorry = audit_witness_corollaries(
        "schanuel-sorry",
        schanuel_sha,
        specs,
        [CorollaryDerivationEvidence("e_plus_pi", schanuel_sha, True, _kernel_check(c1_sha, axioms=["sorryAx"]))],
    )
    assert r_sorry.verdict == WitnessAuditVerdict.VACUOUS_RELATIVE_TO_INTENT
    assert r_sorry.statement_audit_outcome == "VACUOUS_RELATIVE_TO_INTENT"
    assert "sorryAx" in r_sorry.failed_corollaries[0]["reasons"][0]

    # 2. Bypasses target theorem (uses_target_theorem=False) -> rejected
    r_bypass = audit_witness_corollaries(
        "schanuel-bypass",
        schanuel_sha,
        specs,
        [CorollaryDerivationEvidence("e_plus_pi", schanuel_sha, False, _kernel_check(c1_sha))],
    )
    assert r_bypass.verdict == WitnessAuditVerdict.VACUOUS_RELATIVE_TO_INTENT
    assert "bypass" in r_bypass.failed_corollaries[0]["reasons"][0]

    # 3. Missing corollary derivation -> rejected
    r_missing = audit_witness_corollaries("schanuel-missing", schanuel_sha, specs, [])
    assert r_missing.verdict == WitnessAuditVerdict.VACUOUS_RELATIVE_TO_INTENT


def test_optional_corollary_missing_gives_partial_not_vacuous():
    schanuel_sha = _sha("theorem schanuel_conjecture ...")
    c1_sha = _sha("theorem e_plus_pi_transcendental ...")
    c2_sha = _sha("theorem two_pow_e_irrational ...")

    specs = [
        WitnessCorollarySpec("e_plus_pi", "Transcendence of e + pi", c1_sha, required=True),
        WitnessCorollarySpec("two_pow_e", "Irrationality of 2^e", c2_sha, required=False),
    ]
    derivs = [CorollaryDerivationEvidence("e_plus_pi", schanuel_sha, True, _kernel_check(c1_sha))]

    report = audit_witness_corollaries("schanuel-partial", schanuel_sha, specs, derivs)
    assert report.verdict == WitnessAuditVerdict.PARTIAL_NONREQUIRED_MISSING
    assert report.statement_audit_outcome == "PASS"
    assert report.verified_corollaries == ("e_plus_pi",)
    assert len(report.failed_corollaries) == 1
