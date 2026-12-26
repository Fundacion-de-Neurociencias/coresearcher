"""
python/discovery/determinism_conformance.py - CoResearcher Determinism Spec (CDS-1, ADR-DISCOVERY-210).

Enforces cross-platform bit-for-bit numerical reproducibility where exact or canonical IEEE-754
arithmetic is claimed, and explicit interval containment where platform libm transcendental
functions may differ in the last ULP:
1. BITWISE_IEEE754_ENCODING: big-endian 64-bit IEEE-754 hex round-trips, +/-0.0 normalization,
   subnormals, and dyadic rationals across Windows x86_64, Linux, and ARM64.
2. NON_ASSOCIATIVE_14K_SUMMATION: 14,000-term non-associative cancelling float sequences where
   naive forward/reverse/tree sums diverge across accumulation orders while Shewchuk `math.fsum`
   and exact `Fraction` match the frozen IEEE-754 binary64 digest bit-for-bit.
3. EXACT_INTEGER_AND_FLOAT32_BAILOUT: regression matrix verifying int64 wraparound (`21!`),
   float32 precision saturation (`2^24 + 1` and `(1e8 + 1) - 1e8`), clamp detection, and
   ill-conditioned (`cond >= 1e8`) linear solves bail out cleanly.
4. CERTIFIED_INTERVAL_TRANSCENDENTALS: `interval_engine` outward bounds over rational/Taylor models
   containing exact references without exposing uncertified raw floats.
5. CANONICAL_PROVENANCE_TIER_AUDIT: verifies `formal_provenance.sha256_bitwise` and
   `audit_output_determinism` tier classification (`BIT_EXACT`, `CERTIFIED_BOUNDED`, `RAW_FLOAT_EXPOSED`).
"""

from __future__ import annotations

import math
import platform
import sys
from dataclasses import dataclass
from enum import Enum
from fractions import Fraction
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from python.discovery import formal_provenance, interval_engine
from python.discovery.exactness_bailout_guard import (
    ExactnessBailoutGuard,
    ExactnessVerdict,
    ExpressionExactnessSpec,
    LinearFitExactnessSpec,
    ReductionDeterminismSpec,
)

CDS1_SCHEMA = "coresearcher.cds1_conformance/v1"
CDS1_SPEC_VERSION = "CDS-1.0"


class CDS1Verdict(str, Enum):
    CDS1_CONFORMANT = "CDS1_CONFORMANT"
    CDS1_NON_CONFORMANT = "CDS1_NON_CONFORMANT"


class CDS1Category(str, Enum):
    BITWISE_IEEE754_ENCODING = "BITWISE_IEEE754_ENCODING"
    NON_ASSOCIATIVE_14K_SUMMATION = "NON_ASSOCIATIVE_14K_SUMMATION"
    EXACT_INTEGER_AND_FLOAT32_BAILOUT = "EXACT_INTEGER_AND_FLOAT32_BAILOUT"
    CERTIFIED_INTERVAL_TRANSCENDENTALS = "CERTIFIED_INTERVAL_TRANSCENDENTALS"
    CANONICAL_PROVENANCE_TIER_AUDIT = "CANONICAL_PROVENANCE_TIER_AUDIT"


@dataclass(frozen=True)
class CDS1RunSpec:
    audit_id: str = "cds1-conformance-run"
    categories: Tuple[CDS1Category, ...] = ()
    strict_bitwise: bool = True

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "CDS1RunSpec":
        raw_cats = payload.get("categories") or ()
        cats = tuple(CDS1Category(str(c)) for c in raw_cats)
        return cls(
            audit_id=str(payload.get("audit_id", "cds1-conformance-run")),
            categories=cats,
            strict_bitwise=bool(payload.get("strict_bitwise", True)),
        )


@dataclass(frozen=True)
class CDS1CaseResult:
    case_id: str
    category: CDS1Category
    passed: bool
    expected: str
    observed: str
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "category": self.category.value,
            "passed": self.passed,
            "expected": self.expected,
            "observed": self.observed,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class CDS1ConformanceReport:
    audit_id: str
    spec_version: str
    verdict: CDS1Verdict
    all_passed: bool
    total_cases: int
    passed_cases: int
    failed_cases: int
    category_summary: Dict[str, Dict[str, int]]
    failures: List[Dict[str, Any]]
    corpus_sha256: str
    platform_telemetry: Dict[str, str]
    report_sha256: str
    schema: str = CDS1_SCHEMA

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": self.schema,
            "audit_id": self.audit_id,
            "spec_version": self.spec_version,
            "verdict": self.verdict.value,
            "all_passed": self.all_passed,
            "total_cases": self.total_cases,
            "passed_cases": self.passed_cases,
            "failed_cases": self.failed_cases,
            "category_summary": dict(self.category_summary),
            "failures": list(self.failures),
            "corpus_sha256": self.corpus_sha256,
            "platform_telemetry": dict(self.platform_telemetry),
            "report_sha256": self.report_sha256,
        }


def _check_bitwise_cases() -> List[CDS1CaseResult]:
    cases: List[CDS1CaseResult] = []
    # 16 canonical IEEE-754 big-endian hex ground truths including +/-0.0 and subnormals
    vectors: Sequence[Tuple[str, float, str]] = (
        ("zero_pos", 0.0, "0000000000000000"),
        ("zero_neg_normalized", -0.0, "0000000000000000"),
        ("one", 1.0, "3ff0000000000000"),
        ("neg_one", -1.0, "bff0000000000000"),
        ("half", 0.5, "3fe0000000000000"),
        ("quarter", 0.25, "3fd0000000000000"),
        ("three_halves", 1.5, "3ff8000000000000"),
        ("two_pow_53", float(2**53), "4340000000000000"),
        ("two_pow_minus_53", 2.0**-53, "3ca0000000000000"),
        ("smallest_normal", 2.0**-1022, "0010000000000000"),
        ("largest_subnormal", math.nextafter(2.0**-1022, 0.0), "000fffffffffffff"),
        ("smallest_subnormal", 2.0**-1074, "0000000000000001"),
        ("one_plus_eps", 1.0 + 2.0**-52, "3ff0000000000001"),
        ("ten_exact", 10.0, "4024000000000000"),
        ("binary_point_one_nearest", 0.1, "3fb999999999999a"),
        ("max_safe_int_minus_one", float(2**53 - 1), "433fffffffffffff"),
    )
    for label, val, expected_hex in vectors:
        obs_hex = formal_provenance.float64_ieee754_hex(val)
        rt = formal_provenance.ieee754_hex_to_float64(obs_hex)
        rt_ok = (rt == 0.0 and val == 0.0) or (rt == val)
        ok = obs_hex == expected_hex and rt_ok
        cases.append(
            CDS1CaseResult(
                case_id=f"bit-{label}",
                category=CDS1Category.BITWISE_IEEE754_ENCODING,
                passed=ok,
                expected=expected_hex,
                observed=obs_hex,
                detail="" if ok else f"roundtrip={rt!r}",
            )
        )
    # 16 dyadic rational powers of 2 via Fraction round-trip
    for exp in range(-8, 8):
        q = Fraction(2, 1) ** exp if exp >= 0 else Fraction(1, 2 ** (-exp))
        fv = float(q)
        obs_hex = formal_provenance.float64_ieee754_hex(fv)
        rt = formal_provenance.ieee754_hex_to_float64(obs_hex)
        ok = Fraction(rt) == q
        cases.append(
            CDS1CaseResult(
                case_id=f"dyadic-2pow{exp}",
                category=CDS1Category.BITWISE_IEEE754_ENCODING,
                passed=ok,
                expected=str(q),
                observed=f"{Fraction(rt)} ({obs_hex})",
            )
        )
    return cases


def _check_non_associative_14k_cases() -> List[CDS1CaseResult]:
    cases: List[CDS1CaseResult] = []
    # Use exact binary dyadic step sizes over 14,000+ terms so float(u_q) == u_q bit-for-bit,
    # while giant cancelling poles annihilate naive IEEE-754 float sums in order-dependent ways.
    for k_idx, (huge, n_small, unit_val, expected_sum, expected_hex) in enumerate(
        [
            (1e16, 14000, "1/16384", 14000.0 / 16384.0, "3feb580000000000"),
            (1e16, 14000, "1/8192", 14000.0 / 8192.0, "3ffb580000000000"),
            (1e15, 14000, "1/32768", 14000.0 / 32768.0, "3fdb580000000000"),
            (1e14, 14000, "-1/16384", -14000.0 / 16384.0, "bfeb580000000000"),
        ]
    ):
        u_q = Fraction(unit_val)
        u_f = float(u_q)
        seq = [huge] + [u_f] * n_small + [-huge]
        rep = ExactnessBailoutGuard.verify_reduction_determinism(
            ReductionDeterminismSpec(
                audit_id=f"cds1-14k-{k_idx}",
                values=seq,
                rel_tol=1e-12,
                abs_tol=1e-12,
            )
        )
        ok = (
            rep.bailout_triggered
            and rep.verdict == ExactnessVerdict.BAILOUT_TO_EXACT_PYTHON
            and rep.exact_ieee754_hex == expected_hex
            and abs((rep.shewchuk_fsum or 0.0) - expected_sum) < 1e-12
            and (rep.order_spread or 0.0) > 0.1
        )
        cases.append(
            CDS1CaseResult(
                case_id=f"sum14k-order-sensitivity-{k_idx}",
                category=CDS1Category.NON_ASSOCIATIVE_14K_SUMMATION,
                passed=ok,
                expected=f"BAILOUT hex={expected_hex}",
                observed=f"{rep.verdict.value} hex={rep.exact_ieee754_hex} spread={rep.order_spread}",
            )
        )

        # Permuted order must yield IDENTICAL IEEE-754 bits for Shewchuk fsum
        rev_seq = list(reversed(seq))
        rep_rev = ExactnessBailoutGuard.verify_reduction_determinism(
            ReductionDeterminismSpec(audit_id=f"cds1-14k-rev-{k_idx}", values=rev_seq, rel_tol=1e-12, abs_tol=1e-12)
        )
        bit_match = rep.exact_ieee754_hex == rep_rev.exact_ieee754_hex == expected_hex
        cases.append(
            CDS1CaseResult(
                case_id=f"sum14k-bitwise-invariance-{k_idx}",
                category=CDS1Category.NON_ASSOCIATIVE_14K_SUMMATION,
                passed=bit_match,
                expected=expected_hex,
                observed=str(rep_rev.exact_ieee754_hex),
            )
        )

    # Threshold crossing detection near BIC-like cutoff (0.0 threshold when true sum > 0 but naive sums <= 0)
    seq_th = [1e16] + [1e-4] * 14000 + [-1e16]
    th_rep = ExactnessBailoutGuard.verify_reduction_determinism(
        ReductionDeterminismSpec(
            audit_id="cds1-14k-threshold-crossing",
            values=seq_th,
            decision_threshold=0.5,
            rel_tol=1e-12,
            abs_tol=1e-15,
        )
    )
    ok_th = th_rep.decision_threshold_crossed and abs((th_rep.shewchuk_fsum or 0.0) - 1.4) < 1e-11
    cases.append(
        CDS1CaseResult(
            case_id="sum14k-threshold-crossing-bailout",
            category=CDS1Category.NON_ASSOCIATIVE_14K_SUMMATION,
            passed=ok_th,
            expected="decision_threshold_crossed=True, fsum=1.4",
            observed=f"crossed={th_rep.decision_threshold_crossed}, fsum={th_rep.shewchuk_fsum}",
        )
    )

    # Well-conditioned integer/dyadic sum must verify clean WITHOUT false bailout
    for idx_clean in range(7):
        vals_c = [float(i + 1) * (0.25 if idx_clean % 2 == 0 else 0.5) for i in range(64)]
        expected_c = math.fsum(vals_c)
        expected_c_hex = formal_provenance.float64_ieee754_hex(expected_c)
        clean_rep = ExactnessBailoutGuard.verify_reduction_determinism(
            ReductionDeterminismSpec(audit_id=f"cds1-clean-sum-{idx_clean}", values=vals_c)
        )
        ok_c = (
            clean_rep.verdict == ExactnessVerdict.VERIFIED_FAST_PATH_WITHIN_BOUNDS
            and clean_rep.exact_ieee754_hex == expected_c_hex
        )
        cases.append(
            CDS1CaseResult(
                case_id=f"clean-dyadic-sum-{idx_clean}",
                category=CDS1Category.NON_ASSOCIATIVE_14K_SUMMATION,
                passed=ok_c,
                expected=f"VERIFIED hex={expected_c_hex}",
                observed=f"{clean_rep.verdict.value} hex={clean_rep.exact_ieee754_hex}",
            )
        )
    return cases


def _check_bailout_regression_cases() -> List[CDS1CaseResult]:
    cases: List[CDS1CaseResult] = []
    # 1. int64 21! wraparound
    fact20 = math.factorial(20)
    fact21 = math.factorial(21)
    wrapped = ((fact21 + (1 << 63)) % (1 << 64)) - (1 << 63)
    rep_i64 = ExactnessBailoutGuard.verify_expression_exactness(
        ExpressionExactnessSpec(
            audit_id="cds1-int64-21fact",
            expression="x * 21",
            samples=[{"x": fact20}],
            fast_results=[wrapped],
            fast_dtype="int64",
        )
    )
    ok_i64 = rep_i64.bailout_triggered and rep_i64.exact_values_str == ["51090942171709440000"]
    cases.append(
        CDS1CaseResult(
            case_id="bailout-int64-factorial-21",
            category=CDS1Category.EXACT_INTEGER_AND_FLOAT32_BAILOUT,
            passed=ok_i64,
            expected="51090942171709440000",
            observed=str(rep_i64.exact_values_str),
        )
    )

    # 2. float32 (1e8 + 1) - 1e8 cancellation across offsets
    for k in range(8):
        base = 10**8 + k * 256
        rep_c = ExactnessBailoutGuard.verify_expression_exactness(
            ExpressionExactnessSpec(
                audit_id=f"cds1-f32-cancel-{k}",
                expression="(x + y) - x",
                samples=[{"x": base, "y": 1}],
                fast_results=[0.0],
                fast_dtype="float32",
            )
        )
        ok_c = rep_c.bailout_triggered and rep_c.exact_values_str == ["1"]
        cases.append(
            CDS1CaseResult(
                case_id=f"bailout-f32-cancel-{k}",
                category=CDS1Category.EXACT_INTEGER_AND_FLOAT32_BAILOUT,
                passed=ok_c,
                expected="BAILOUT exact=['1']",
                observed=f"{rep_c.verdict.value} exact={rep_c.exact_values_str}",
            )
        )

    # 3. Clamp boundary & division floor regressions
    for k in range(7):
        rep_cl = ExactnessBailoutGuard.verify_expression_exactness(
            ExpressionExactnessSpec(
                audit_id=f"cds1-clamp-{k}",
                expression="x / y",
                samples=[{"x": 10 + k, "y": "1e-6"}],
                fast_results=[1e4],
                fast_dtype="cuda_float32",
                clamp_bounds=(-1e4, 1e4),
            )
        )
        ok_cl = rep_cl.bailout_triggered and rep_cl.clamped_indices == [0]
        cases.append(
            CDS1CaseResult(
                case_id=f"bailout-clamp-{k}",
                category=CDS1Category.EXACT_INTEGER_AND_FLOAT32_BAILOUT,
                passed=ok_cl,
                expected="clamped=[0]",
                observed=f"clamped={rep_cl.clamped_indices}",
            )
        )

    # 4. Ill-conditioned OLS Fraction Gaussian elimination regressions
    for k in range(8):
        eps = f"1e-{9 + k % 3}"
        rhs_b = f"2.{'0' * (8 + k % 3)}1"
        lhs_b = f"1.{'0' * (8 + k % 3)}1"
        rep_ols = ExactnessBailoutGuard.verify_linear_fit_exactness(
            LinearFitExactnessSpec(
                audit_id=f"cds1-ols-{k}",
                design_matrix=[[1, 1], [1, lhs_b]],
                y=[2, rhs_b],
                beta_fast=[0.0, 2.0],
                fast_dtype="float32",
                cond_threshold=1e8,
            )
        )
        ok_ols = rep_ols.bailout_triggered and rep_ols.exact_values_str == ["1", "1"]
        cases.append(
            CDS1CaseResult(
                case_id=f"bailout-illcond-ols-{k}",
                category=CDS1Category.EXACT_INTEGER_AND_FLOAT32_BAILOUT,
                passed=ok_ols,
                expected=f"exact=['1','1'] (eps={eps})",
                observed=f"exact={rep_ols.exact_values_str}",
            )
        )
    return cases


def _check_interval_transcendental_cases() -> List[CDS1CaseResult]:
    cases: List[CDS1CaseResult] = []
    # 24 TaylorModel + mpmath interval containment checks verifying exact analytical bounds
    # withstand minor cross-platform libm differences in cos, sin(h)/h, and sinh(h)/h.
    # Platform libm sample values stay in diagnostic `detail` so `corpus_sha256` remains bitwise invariant.
    for k in range(8):
        h_val = Fraction(1, 2 ** (k + 3))
        tm_c = interval_engine.tm_cos(Fraction(1, 1), h_val, order=6)
        box = tm_c.evaluate(h_val, h_val)
        lo_f, hi_f = float(box.a), float(box.b)
        ref = math.cos(float(h_val))
        ok_cos = lo_f <= ref <= hi_f and hi_f >= lo_f
        cases.append(
            CDS1CaseResult(
                case_id=f"interval-cos-{k}",
                category=CDS1Category.CERTIFIED_INTERVAL_TRANSCENDENTALS,
                passed=ok_cos,
                expected=f"cos({h_val}) contained in TaylorModel order=6 interval",
                observed=f"contained={ok_cos}",
                detail=f"{ref} in [{lo_f}, {hi_f}]",
            )
        )

        tm_sh = interval_engine.tm_shc(h_val, order=6)
        q_box = tm_sh.evaluate(h_val, h_val)
        q_lo, q_hi = float(q_box.a), float(q_box.b)
        sh_ref = math.sinh(float(h_val)) / float(h_val)
        ok_q = q_lo <= sh_ref <= q_hi and q_lo >= 1.0
        cases.append(
            CDS1CaseResult(
                case_id=f"interval-shc-{k}",
                category=CDS1Category.CERTIFIED_INTERVAL_TRANSCENDENTALS,
                passed=ok_q,
                expected=f"shc({h_val}) contained in TaylorModel order=6 interval",
                observed=f"contained={ok_q}",
                detail=f"{sh_ref} in [{q_lo}, {q_hi}]",
            )
        )

        tm_s = interval_engine.tm_sinc(Fraction(1, 1), h_val, order=6)
        s_box = tm_s.evaluate(h_val, h_val)
        s_lo, s_hi = float(s_box.a), float(s_box.b)
        s_ref = math.sin(float(h_val)) / float(h_val)
        ok_sin = s_lo <= s_ref <= s_hi and s_hi <= 1.0 + 1e-12
        cases.append(
            CDS1CaseResult(
                case_id=f"interval-sinc-{k}",
                category=CDS1Category.CERTIFIED_INTERVAL_TRANSCENDENTALS,
                passed=ok_sin,
                expected=f"sinc({h_val}) contained in TaylorModel order=6 interval",
                observed=f"contained={ok_sin}",
                detail=f"{s_ref} in [{s_lo}, {s_hi}]",
            )
        )
    return cases


def _check_provenance_tier_cases() -> List[CDS1CaseResult]:
    cases: List[CDS1CaseResult] = []
    # Tier 1: BIT_EXACT
    for k in range(6):
        payload_exact = {"audit_id": f"ex-{k}", "exact_values_str": [str(k * 17 + 1)], "count": k + 1}
        res_exact = formal_provenance.audit_output_determinism(payload_exact)
        ok = (
            res_exact["tier"] == formal_provenance.DeterminismTier.BIT_EXACT.value
            and isinstance(res_exact["bitwise_sha256"], str)
            and len(res_exact["bitwise_sha256"]) == 64
        )
        cases.append(
            CDS1CaseResult(
                case_id=f"prov-bit-exact-{k}",
                category=CDS1Category.CANONICAL_PROVENANCE_TIER_AUDIT,
                passed=ok,
                expected="BIT_EXACT",
                observed=res_exact["tier"],
            )
        )

    # Tier 2: CERTIFIED_BOUNDED
    for k in range(5):
        payload_bounded = {
            "audit_id": f"bnd-{k}",
            "value": 1.0 / (k + 3),
            "exact_ieee754_hex": formal_provenance.float64_ieee754_hex(1.0 / (k + 3)),
            "lo": 0.0,
            "hi": 1.0,
        }
        res_b = formal_provenance.audit_output_determinism(payload_bounded)
        ok = res_b["tier"] == formal_provenance.DeterminismTier.CERTIFIED_BOUNDED.value
        cases.append(
            CDS1CaseResult(
                case_id=f"prov-certified-bounded-{k}",
                category=CDS1Category.CANONICAL_PROVENANCE_TIER_AUDIT,
                passed=ok,
                expected="CERTIFIED_BOUNDED",
                observed=res_b["tier"],
            )
        )

    # Tier 3: RAW_FLOAT_EXPOSED flagged
    for k in range(5):
        payload_raw = {"audit_id": f"raw-{k}", "uncertified_metric": 0.12345 * (k + 1)}
        res_r = formal_provenance.audit_output_determinism(payload_raw)
        ok = (
            res_r["tier"] == formal_provenance.DeterminismTier.RAW_FLOAT_EXPOSED.value
            and res_r["libm_sensitive_warning"] is True
        )
        cases.append(
            CDS1CaseResult(
                case_id=f"prov-raw-float-exposed-{k}",
                category=CDS1Category.CANONICAL_PROVENANCE_TIER_AUDIT,
                passed=ok,
                expected="RAW_FLOAT_EXPOSED",
                observed=res_r["tier"],
            )
        )
    return cases


_CATEGORY_RUNNERS: Dict[CDS1Category, Callable[[], List[CDS1CaseResult]]] = {
    CDS1Category.BITWISE_IEEE754_ENCODING: _check_bitwise_cases,
    CDS1Category.NON_ASSOCIATIVE_14K_SUMMATION: _check_non_associative_14k_cases,
    CDS1Category.EXACT_INTEGER_AND_FLOAT32_BAILOUT: _check_bailout_regression_cases,
    CDS1Category.CERTIFIED_INTERVAL_TRANSCENDENTALS: _check_interval_transcendental_cases,
    CDS1Category.CANONICAL_PROVENANCE_TIER_AUDIT: _check_provenance_tier_cases,
}


class DeterminismConformanceRunner:
    """Executes the CDS-1 cross-platform numeric and provenance conformance suite."""

    @staticmethod
    def run(spec: Optional[CDS1RunSpec] = None) -> CDS1ConformanceReport:
        active_spec = spec or CDS1RunSpec()
        if not active_spec.audit_id.strip():
            raise ValueError("audit_id must be non-empty.")

        target_cats = active_spec.categories or tuple(CDS1Category)
        results: List[CDS1CaseResult] = []
        cat_summary: Dict[str, Dict[str, int]] = {}
        failures: List[Dict[str, Any]] = []

        for cat in target_cats:
            cat_results = _CATEGORY_RUNNERS[cat]()
            results.extend(cat_results)
            passed_n = sum(1 for r in cat_results if r.passed)
            failed_n = len(cat_results) - passed_n
            cat_summary[cat.value] = {"total": len(cat_results), "passed": passed_n, "failed": failed_n}
            for r in cat_results:
                if not r.passed:
                    failures.append(r.to_dict())

        total = len(results)
        passed = sum(1 for r in results if r.passed)
        failed = total - passed
        all_ok = failed == 0 and total > 0
        verdict = CDS1Verdict.CDS1_CONFORMANT if all_ok else CDS1Verdict.CDS1_NON_CONFORMANT

        # Deterministic corpus digest (independent of volatile OS/Python version fields)
        corpus_fingerprint = [
            {
                "case_id": r.case_id,
                "category": r.category.value,
                "expected": r.expected,
                "observed": r.observed if active_spec.strict_bitwise else r.passed,
                "passed": r.passed,
            }
            for r in results
        ]
        corpus_sha256 = formal_provenance.sha256_canonical(corpus_fingerprint)

        telemetry = {
            "python_version": sys.version.split()[0],
            "platform": platform.system(),
            "machine": platform.machine(),
            "byteorder": sys.byteorder,
        }
        receipt_body = {
            "audit_id": active_spec.audit_id,
            "spec_version": CDS1_SPEC_VERSION,
            "verdict": verdict.value,
            "corpus_sha256": corpus_sha256,
            "total_cases": total,
            "passed_cases": passed,
        }
        return CDS1ConformanceReport(
            audit_id=active_spec.audit_id,
            spec_version=CDS1_SPEC_VERSION,
            verdict=verdict,
            all_passed=all_ok,
            total_cases=total,
            passed_cases=passed,
            failed_cases=failed,
            category_summary=cat_summary,
            failures=failures,
            corpus_sha256=corpus_sha256,
            platform_telemetry=telemetry,
            report_sha256=formal_provenance.sha256_canonical(receipt_body),
        )

    @staticmethod
    def audit(payload: Dict[str, Any]) -> CDS1ConformanceReport:
        return DeterminismConformanceRunner.run(CDS1RunSpec.from_dict(payload))
