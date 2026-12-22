"""Tests for Pre-Flight Dataset Hygiene, Honest Metric, Log Grounding, and Keep-Base-Model Gate."""

import hashlib

import pytest

from python.discovery.audit_seal import ProvenanceClass
from python.discovery.preflight_data_gate import (
    AdaptationDecision,
    PreflightStatus,
    check_metric_honesty,
    check_split_leakage,
    evaluate_baseline_gain,
    run_preflight_gate,
    verify_score_against_log,
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_split_leakage_catches_record_entity_and_hash_overlap():
    clean = check_split_leakage(
        train_record_ids=["r1", "r2"],
        eval_record_ids=["r3", "r4"],
        train_entity_ids=["p1", "p2"],
        eval_entity_ids=["p3", "p4"],
    )
    assert clean.passed

    entity_leak = check_split_leakage(
        train_record_ids=["r1", "r2"],
        eval_record_ids=["r3", "r4"],
        train_entity_ids=["p1", "p2"],
        eval_entity_ids=["p2", "p4"],  # patient p2 leaked across splits
    )
    assert not entity_leak.passed
    assert entity_leak.entity_overlap_count == 1
    assert entity_leak.sample_leaked_entities == ("p2",)

    hash_leak = check_split_leakage(
        train_record_ids=["r1"],
        eval_record_ids=["r2"],
        train_row_hashes=["h_abc"],
        eval_row_hashes=["h_abc"],
    )
    assert not hash_leak.passed
    assert hash_leak.row_hash_overlap_count == 1


def test_honest_metric_gate_rejects_raw_accuracy_on_imbalanced_data():
    rejected = check_metric_honesty("accuracy", {0: 950, 1: 50}, imbalance_threshold=0.20)
    assert not rejected.passed
    assert rejected.is_imbalanced
    assert rejected.minority_fraction == pytest.approx(0.05)
    assert "balanced_accuracy" in rejected.detail

    accepted = check_metric_honesty("auprc", {0: 950, 1: 50}, imbalance_threshold=0.20)
    assert accepted.passed

    balanced_ok = check_metric_honesty("accuracy", {0: 500, 1: 500}, imbalance_threshold=0.20)
    assert balanced_ok.passed
    assert not balanced_ok.is_imbalanced


def test_log_grounding_blocks_ungrounded_or_tampered_scores():
    log_text = "epoch=3\nbalanced_accuracy: 0.7421\n"
    log_sha = _sha(log_text)

    ok = verify_score_against_log("balanced_accuracy", 0.7421, log_text, expected_log_sha256=log_sha)
    assert ok.passed
    assert ok.logged_score == pytest.approx(0.7421)

    mismatch = verify_score_against_log("balanced_accuracy", 0.8900, log_text, expected_log_sha256=log_sha)
    assert not mismatch.passed
    assert "contradicts execution log" in mismatch.detail

    missing = verify_score_against_log("auroc", 0.81, log_text)
    assert not missing.passed
    assert "not found" in missing.detail

    bad_hash = verify_score_against_log("balanced_accuracy", 0.7421, log_text, expected_log_sha256="0" * 64)
    assert not bad_hash.passed
    assert "SHA-256" in bad_hash.detail


def test_keep_base_model_untouched_when_no_gain():
    # Higher is better (e.g. auroc): adapted <= baseline -> KEEP_BASE_MODEL
    no_gain = evaluate_baseline_gain(baseline_score=0.75, adapted_score=0.74, higher_is_better=True)
    assert not no_gain.beats_baseline
    assert no_gain.decision == AdaptationDecision.KEEP_BASE_MODEL

    # Lower is better (e.g. brier_score): adapted < baseline by at least min_delta -> PROMOTE_ADAPTED
    lower_better_ok = evaluate_baseline_gain(
        baseline_score=0.22, adapted_score=0.18, higher_is_better=False, min_delta=0.02
    )
    assert lower_better_ok.beats_baseline
    assert lower_better_ok.decision == AdaptationDecision.PROMOTE_ADAPTED


def test_run_preflight_gate_end_to_end_and_audit_seal():
    log_text = "step=final\nbalanced_accuracy=0.815\n"
    report = run_preflight_gate(
        subject_id="exp-001",
        chosen_metric="balanced_accuracy",
        label_counts={0: 900, 1: 100},
        train_record_ids=["r1", "r2"],
        eval_record_ids=["r3", "r4"],
        train_entity_ids=["p1", "p2"],
        eval_entity_ids=["p3", "p4"],
        claimed_score=0.815,
        execution_log_text=log_text,
        expected_log_sha256=_sha(log_text),
        baseline_score=0.720,
        higher_is_better=True,
        min_delta=0.02,
        generator_id="specializer-agent",
        auditor_id="independent-auditor",
        auditor_role="VERIFIER_TOOL",
    )
    assert report.status == PreflightStatus.PASS
    assert report.decision == AdaptationDecision.PROMOTE_ADAPTED
    assert report.audit_seal is not None
    assert report.audit_seal["overall_status"] == ProvenanceClass.INDEPENDENTLY_AUDITED.value
    assert report.audit_seal["promotable_as_verified"] is True

    # Same actor trying to audit -> downgraded to SELF_REPORTED (cannot promote)
    self_audited = run_preflight_gate(
        subject_id="exp-002",
        chosen_metric="balanced_accuracy",
        label_counts={0: 900, 1: 100},
        train_record_ids=["r1"],
        eval_record_ids=["r2"],
        claimed_score=0.815,
        execution_log_text=log_text,
        baseline_score=0.720,
        generator_id="specializer-agent",
        auditor_id="specializer-agent",
        auditor_role="VERIFIER_TOOL",
    )
    assert self_audited.audit_seal["overall_status"] == ProvenanceClass.SELF_REPORTED.value
    assert self_audited.audit_seal["promotable_as_verified"] is False


def test_run_preflight_gate_blocks_leakage_and_no_gain():
    leak_report = run_preflight_gate(
        subject_id="exp-leak",
        chosen_metric="auroc",
        label_counts={0: 80, 1: 20},
        train_record_ids=["r1", "r2"],
        eval_record_ids=["r2", "r3"],
    )
    assert leak_report.status == PreflightStatus.FAILED_LEAKAGE
    assert leak_report.decision == AdaptationDecision.BLOCKED_PREFLIGHT

    no_gain_report = run_preflight_gate(
        subject_id="exp-nogain",
        chosen_metric="auroc",
        label_counts={0: 80, 1: 20},
        train_record_ids=["r1"],
        eval_record_ids=["r2"],
        claimed_score=0.71,
        execution_log_text="auroc: 0.71\n",
        baseline_score=0.72,
    )
    assert no_gain_report.status == PreflightStatus.NO_GAIN_OVER_BASELINE
    assert no_gain_report.decision == AdaptationDecision.KEEP_BASE_MODEL
