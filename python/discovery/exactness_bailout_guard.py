"""
python/discovery/exactness_bailout_guard.py - Fast-Path Exactness, Range & Bailout Guard (ADR-DISCOVERY-209).

Enforces the invariant: no fast numeric or compiled optimization (GPU/CUDA, float32,
fixed-width int32/int64, clamped Torch AST, or ill-conditioned floating-point OLS)
may emit a final result without either:
  1. a verified range/conditioning/precision proof against exact arithmetic, OR
  2. an automatic bailout to exact Python arithmetic (`int`, `fractions.Fraction`, `Decimal`).

Catches:
- Fixed-width integer wraparound / overflow (e.g., 21! overflowing int64 into negatives).
- float32 / float64 catastrophic cancellation (e.g., (1e8 + 1) - 1e8 collapsing to 0 in float32).
- Silent expression clamping in GPU/JIT evaluators (values hitting clamp ceilings or divisor guards).
- Ill-conditioned linear least-squares fits (verified via exact Fraction Gaussian elimination).
"""

from __future__ import annotations

import ast
import hashlib
import math
from dataclasses import dataclass
from decimal import Decimal, localcontext
from enum import Enum
from fractions import Fraction
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np

from python.discovery.formal_provenance import canonical, float64_ieee754_hex

GUARD_SCHEMA = "coresearcher.exactness_bailout_guard/v1"
INT32_MIN, INT32_MAX = -(2**31), 2**31 - 1
INT64_MIN, INT64_MAX = -(2**63), 2**63 - 1
IEEE754_FLOAT32_SAFE_INT_MAX = 2**24
IEEE754_FLOAT64_SAFE_INT_MAX = 2**53


def _sha256_canonical(payload: Any) -> str:
    return hashlib.sha256(canonical(payload)).hexdigest()


class ExactnessVerdict(str, Enum):
    VERIFIED_FAST_PATH_WITHIN_BOUNDS = "VERIFIED_FAST_PATH_WITHIN_BOUNDS"
    BAILOUT_TO_EXACT_PYTHON = "BAILOUT_TO_EXACT_PYTHON"
    REJECTED_FAST_PATH_UNVERIFIED_MISMATCH = "REJECTED_FAST_PATH_UNVERIFIED_MISMATCH"
    INVALID_OR_NONFINITE_INPUT = "INVALID_OR_NONFINITE_INPUT"


def _to_fraction(val: Union[int, float, Fraction, Decimal, str]) -> Fraction:
    if isinstance(val, bool):
        raise ValueError("Boolean is not a numeric value.")
    if isinstance(val, Fraction):
        return val
    if isinstance(val, int):
        return Fraction(val, 1)
    if isinstance(val, Decimal):
        if not val.is_finite():
            raise ValueError(f"Non-finite Decimal value: {val!r}")
        return Fraction(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError(f"Non-finite float value: {val!r}")
        return Fraction(str(val))
    if isinstance(val, str):
        s = val.strip()
        if not s:
            raise ValueError("Empty numeric string.")
        return Fraction(s)
    raise ValueError(f"Unsupported numeric value: {val!r}")


def _eval_decimal_high_prec(
    node: ast.AST,
    env: Dict[str, Union[int, float, Fraction, Decimal, str]],
    prec: int = 60,
) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = prec

        def _ev(n: ast.AST) -> Decimal:
            if isinstance(n, ast.Expression):
                return _ev(n.body)
            if isinstance(n, ast.Constant):
                if isinstance(n.value, bool) or not isinstance(n.value, (int, float)):
                    raise ValueError(f"Unsupported constant: {n.value!r}")
                if isinstance(n.value, float) and not math.isfinite(n.value):
                    raise ValueError(f"Non-finite constant: {n.value!r}")
                return Decimal(str(n.value))
            if isinstance(n, ast.Name):
                if n.id not in env:
                    raise ValueError(f"Unknown variable {n.id!r}")
                v = env[n.id]
                if isinstance(v, str):
                    v = _to_fraction(v)
                if isinstance(v, Fraction):
                    return Decimal(v.numerator) / Decimal(v.denominator)
                if isinstance(v, Decimal):
                    return v
                if isinstance(v, float) and not math.isfinite(v):
                    raise ValueError(f"Non-finite variable {n.id!r}={v!r}")
                return Decimal(str(v))
            if isinstance(n, ast.UnaryOp):
                val = _ev(n.operand)
                if isinstance(n.op, ast.UAdd):
                    return val
                if isinstance(n.op, ast.USub):
                    return -val
                raise ValueError(f"Unsupported unary operator: {type(n.op).__name__}")
            if isinstance(n, ast.BinOp):
                lt = _ev(n.left)
                rt = _ev(n.right)
                if isinstance(n.op, ast.Add):
                    return lt + rt
                if isinstance(n.op, ast.Sub):
                    return lt - rt
                if isinstance(n.op, ast.Mult):
                    return lt * rt
                if isinstance(n.op, ast.Div):
                    if rt == 0:
                        raise ZeroDivisionError("Exact division by zero.")
                    return lt / rt
                if isinstance(n.op, ast.FloorDiv):
                    if rt == 0:
                        raise ZeroDivisionError("Exact floor division by zero.")
                    return lt // rt
                if isinstance(n.op, ast.Mod):
                    if rt == 0:
                        raise ZeroDivisionError("Exact modulo by zero.")
                    return lt % rt
                if isinstance(n.op, ast.Pow):
                    return lt**rt
                raise ValueError(f"Unsupported binary operator: {type(n.op).__name__}")
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
                fn = n.func.id
                if len(n.args) == 1:
                    x = _ev(n.args[0])
                    if fn in ("z", "identity"):
                        return x
                    if fn == "abs":
                        return abs(x)
                    if fn == "sign":
                        return Decimal(1) if x > 0 else (Decimal(-1) if x < 0 else Decimal(0))
                    if fn == "relu":
                        return x if x > 0 else Decimal(0)
                    if fn == "sqrt":
                        if x < 0:
                            raise ValueError("sqrt of negative number.")
                        return x.sqrt()
                    if fn == "exp":
                        return x.exp()
                    if fn == "log1p":
                        if x <= Decimal(-1):
                            raise ValueError("log1p domain error (x <= -1).")
                        return (Decimal(1) + x).ln()
                    if fn == "signed_log1p":
                        sgn = Decimal(1) if x > 0 else (Decimal(-1) if x < 0 else Decimal(0))
                        return sgn * (Decimal(1) + abs(x)).ln()
                    if fn == "tanh":
                        if x > Decimal(80):
                            return Decimal(1)
                        if x < Decimal(-80):
                            return Decimal(-1)
                        e2 = (Decimal(2) * x).exp()
                        return (e2 - Decimal(1)) / (e2 + Decimal(1))
                    if fn == "sigmoid":
                        if x > Decimal(120):
                            return Decimal(1)
                        if x < Decimal(-120):
                            return Decimal(0)
                        return Decimal(1) / (Decimal(1) + (-x).exp())
                    if fn == "softplus":
                        if x > Decimal(80):
                            return x
                        return (Decimal(1) + x.exp()).ln()
                    if fn == "gauss":
                        return (Decimal("-0.5") * x * x).exp()
                    if fn in ("sin", "cos"):
                        xf = float(x)
                        if not math.isfinite(xf):
                            raise ValueError(f"Non-finite argument to {fn}")
                        return Decimal(str(math.sin(xf) if fn == "sin" else math.cos(xf)))
                elif len(n.args) == 2:
                    a0 = _ev(n.args[0])
                    a1 = _ev(n.args[1])
                    if fn == "max":
                        return a0 if a0 >= a1 else a1
                    if fn == "min":
                        return a0 if a0 <= a1 else a1
                    if fn == "gauss":
                        if a1 == 0:
                            raise ZeroDivisionError("gauss width cannot be zero.")
                        u = a0 / abs(a1)
                        return (Decimal("-0.5") * u * u).exp()
            raise ValueError(f"Unsupported AST construct in exact evaluator: {ast.dump(n)}")

        return _ev(node)


def _try_eval_exact_rational(
    node: ast.AST,
    env: Dict[str, Union[int, float, Fraction, Decimal]],
) -> Optional[Union[int, Fraction]]:
    """Evaluate purely rational/integer AST expressions exactly using int/Fraction; return None if transcendental."""

    def _ev(n: ast.AST) -> Optional[Union[int, Fraction]]:
        if isinstance(n, ast.Expression):
            return _ev(n.body)
        if isinstance(n, ast.Constant):
            if isinstance(n.value, bool) or not isinstance(n.value, (int, float)):
                raise ValueError(f"Unsupported constant: {n.value!r}")
            if isinstance(n.value, int):
                return n.value
            return _to_fraction(n.value)
        if isinstance(n, ast.Name):
            if n.id not in env:
                raise ValueError(f"Unknown variable {n.id!r}")
            v = env[n.id]
            if isinstance(v, int) and not isinstance(v, bool):
                return v
            return _to_fraction(v)
        if isinstance(n, ast.UnaryOp):
            val = _ev(n.operand)
            if val is None:
                return None
            if isinstance(n.op, ast.UAdd):
                return val
            if isinstance(n.op, ast.USub):
                return -val
            raise ValueError(f"Unsupported unary operator: {type(n.op).__name__}")
        if isinstance(n, ast.BinOp):
            lt = _ev(n.left)
            rt = _ev(n.right)
            if lt is None or rt is None:
                return None
            if isinstance(n.op, ast.Add):
                return lt + rt
            if isinstance(n.op, ast.Sub):
                return lt - rt
            if isinstance(n.op, ast.Mult):
                return lt * rt
            if isinstance(n.op, ast.Div):
                if rt == 0:
                    raise ZeroDivisionError("Exact division by zero.")
                return _to_fraction(lt) / _to_fraction(rt)
            if isinstance(n.op, ast.FloorDiv):
                if rt == 0:
                    raise ZeroDivisionError("Exact floor division by zero.")
                return lt // rt
            if isinstance(n.op, ast.Mod):
                if rt == 0:
                    raise ZeroDivisionError("Exact modulo by zero.")
                return lt % rt
            if isinstance(n.op, ast.Pow):
                if isinstance(rt, int) or (isinstance(rt, Fraction) and rt.denominator == 1):
                    exp_i = int(rt)
                    if exp_i >= 0:
                        if exp_i > 256:
                            raise ValueError("Exponent exceeds safe rational bound (>256).")
                        return lt**exp_i
                    if lt == 0:
                        raise ZeroDivisionError("Zero raised to negative power.")
                    return _to_fraction(lt) ** exp_i
                return None
            raise ValueError(f"Unsupported binary operator: {type(n.op).__name__}")
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            fn = n.func.id
            if len(n.args) == 1:
                x = _ev(n.args[0])
                if x is None:
                    return None
                if fn in ("z", "identity"):
                    return x
                if fn == "abs":
                    return abs(x)
                if fn == "sign":
                    return 1 if x > 0 else (-1 if x < 0 else 0)
                if fn == "relu":
                    return x if x > 0 else 0
                return None
            if len(n.args) == 2:
                a0 = _ev(n.args[0])
                a1 = _ev(n.args[1])
                if a0 is None or a1 is None:
                    return None
                if fn == "max":
                    return a0 if a0 >= a1 else a1
                if fn == "min":
                    return a0 if a0 <= a1 else a1
                return None
        return None

    return _ev(node)


def _solve_linear_fraction(A: List[List[Fraction]], b: List[Fraction]) -> List[Fraction]:
    """Exact Gaussian elimination with partial pivoting over Q (Fraction)."""
    m = len(A)
    aug = [list(row) + [rhs] for row, rhs in zip(A, b)]
    for col in range(m):
        pivot_row = max(range(col, m), key=lambda r: abs(aug[r][col]))
        if aug[pivot_row][col] == 0:
            raise ValueError("Singular normal-equation matrix in exact Fraction solver.")
        aug[col], aug[pivot_row] = aug[pivot_row], aug[col]
        piv = aug[col][col]
        for j in range(col, m + 1):
            aug[col][j] /= piv
        for r in range(m):
            if r == col or aug[r][col] == 0:
                continue
            factor = aug[r][col]
            for j in range(col, m + 1):
                aug[r][j] -= factor * aug[col][j]
    return [aug[i][m] for i in range(m)]


def _exact_ols_fraction(X_rows: Sequence[Sequence[float]], y_vals: Sequence[float]) -> List[Fraction]:
    """Solve (X^T X) beta = X^T y over exact rationals (Fraction)."""
    n = len(X_rows)
    p = len(X_rows[0])
    X_q = [[_to_fraction(v) for v in row] for row in X_rows]
    y_q = [_to_fraction(v) for v in y_vals]
    XtX = [[Fraction(0) for _ in range(p)] for _ in range(p)]
    Xty = [Fraction(0) for _ in range(p)]
    for i in range(n):
        row = X_q[i]
        yi = y_q[i]
        for j in range(p):
            Xty[j] += row[j] * yi
            for k in range(j, p):
                XtX[j][k] += row[j] * row[k]
    for j in range(p):
        for k in range(j):
            XtX[j][k] = XtX[k][j]
    return _solve_linear_fraction(XtX, Xty)


@dataclass(frozen=True)
class ExpressionExactnessSpec:
    audit_id: str
    expression: str
    samples: List[Dict[str, Union[int, float]]]
    fast_results: List[Union[int, float]]
    fast_dtype: str = "float64"  # "int32" | "int64" | "float32" | "float64"
    clamp_bounds: Optional[Tuple[float, float]] = None
    rel_tol: float = 1e-9
    abs_tol: float = 1e-12
    reject_on_bailout: bool = False

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "ExpressionExactnessSpec":
        cb = payload.get("clamp_bounds")
        clamp = (float(cb[0]), float(cb[1])) if isinstance(cb, (list, tuple)) and len(cb) == 2 else None
        return cls(
            audit_id=str(payload.get("audit_id", "expr-exactness-209")),
            expression=str(payload.get("expression", "")),
            samples=[dict(s) for s in (payload.get("samples") or ())],
            fast_results=list(payload.get("fast_results") or ()),
            fast_dtype=str(payload.get("fast_dtype", "float64")),
            clamp_bounds=clamp,
            rel_tol=float(payload.get("rel_tol", 1e-9)),
            abs_tol=float(payload.get("abs_tol", 1e-12)),
            reject_on_bailout=bool(payload.get("reject_on_bailout", False)),
        )


@dataclass(frozen=True)
class LinearFitExactnessSpec:
    audit_id: str
    design_matrix: List[List[float]]
    y: List[float]
    beta_fast: List[float]
    fast_dtype: str = "float64"
    cond_threshold: float = 1e8
    rel_tol: float = 1e-5
    reject_on_bailout: bool = False

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "LinearFitExactnessSpec":
        return cls(
            audit_id=str(payload.get("audit_id", "linear-fit-exactness-209")),
            design_matrix=[list(r) for r in (payload.get("design_matrix") or ())],
            y=list(payload.get("y") or ()),
            beta_fast=list(payload.get("beta_fast") or ()),
            fast_dtype=str(payload.get("fast_dtype", "float64")),
            cond_threshold=float(payload.get("cond_threshold", 1e8)),
            rel_tol=float(payload.get("rel_tol", 1e-5)),
            reject_on_bailout=bool(payload.get("reject_on_bailout", False)),
        )


@dataclass(frozen=True)
class ReductionDeterminismSpec:
    """Audit floating-point sum/reduction order sensitivity against Shewchuk math.fsum & exact Fraction."""

    audit_id: str
    values: List[Union[int, float, Fraction, Decimal, str]]
    fast_sum: Optional[float] = None
    fast_dtype: str = "float64"
    decision_threshold: Optional[float] = None
    rel_tol: float = 1e-12
    abs_tol: float = 1e-15
    reject_on_bailout: bool = False

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "ReductionDeterminismSpec":
        fs = payload.get("fast_sum")
        dt = payload.get("decision_threshold")
        return cls(
            audit_id=str(payload.get("audit_id", "reduction-determinism-210")),
            values=list(payload.get("values") or ()),
            fast_sum=float(fs) if fs is not None else None,
            fast_dtype=str(payload.get("fast_dtype", "float64")),
            decision_threshold=float(dt) if dt is not None else None,
            rel_tol=float(payload.get("rel_tol", 1e-12)),
            abs_tol=float(payload.get("abs_tol", 1e-15)),
            reject_on_bailout=bool(payload.get("reject_on_bailout", False)),
        )


def _pairwise_float_sum(vals: Sequence[float]) -> float:
    n = len(vals)
    if n == 0:
        return 0.0
    if n <= 8:
        acc = 0.0
        for v in vals:
            acc += v
        return acc
    mid = n // 2
    return _pairwise_float_sum(vals[:mid]) + _pairwise_float_sum(vals[mid:])


@dataclass(frozen=True)
class ExactnessBailoutReport:
    """Audited result guaranteeing exact range/conditioning verification or exact Python bailout."""

    audit_id: str
    verdict: ExactnessVerdict
    fast_path_verified: bool
    bailout_triggered: bool
    fast_dtype: str
    max_relative_error: Optional[float]
    max_absolute_error: Optional[float]
    condition_number: Optional[float]
    clamped_indices: List[int]
    overflow_indices: List[int]
    exact_values_str: List[str]
    exact_values_float: List[float]
    blocking_reasons: List[str]
    sha256_receipt: str
    schema: str = GUARD_SCHEMA
    shewchuk_fsum: Optional[float] = None
    exact_ieee754_hex: Optional[str] = None
    order_spread: Optional[float] = None
    decision_threshold_crossed: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": self.schema,
            "audit_id": self.audit_id,
            "verdict": self.verdict.value,
            "fast_path_verified": self.fast_path_verified,
            "bailout_triggered": self.bailout_triggered,
            "fast_dtype": self.fast_dtype,
            "max_relative_error": self.max_relative_error,
            "max_absolute_error": self.max_absolute_error,
            "condition_number": self.condition_number,
            "clamped_indices": list(self.clamped_indices),
            "overflow_indices": list(self.overflow_indices),
            "exact_values_str": list(self.exact_values_str),
            "exact_values_float": list(self.exact_values_float),
            "blocking_reasons": list(self.blocking_reasons),
            "shewchuk_fsum": self.shewchuk_fsum,
            "exact_ieee754_hex": self.exact_ieee754_hex,
            "order_spread": self.order_spread,
            "decision_threshold_crossed": self.decision_threshold_crossed,
            "sha256_receipt": self.sha256_receipt,
        }


class ExactnessBailoutGuard:
    """Audits fast numeric/compiled computations and triggers exact Python bailout on range or precision drift."""

    @staticmethod
    def verify_expression_exactness(spec: ExpressionExactnessSpec) -> ExactnessBailoutReport:
        if not spec.audit_id.strip():
            raise ValueError("audit_id must be non-empty.")
        if not spec.expression.strip() or not spec.samples or len(spec.samples) != len(spec.fast_results):
            msg = "ExpressionExactnessSpec requires non-empty expression and equal-length samples and fast_results."
            return ExactnessBailoutReport(
                audit_id=spec.audit_id,
                verdict=ExactnessVerdict.INVALID_OR_NONFINITE_INPUT,
                fast_path_verified=False,
                bailout_triggered=False,
                fast_dtype=spec.fast_dtype,
                max_relative_error=None,
                max_absolute_error=None,
                condition_number=None,
                clamped_indices=[],
                overflow_indices=[],
                exact_values_str=[],
                exact_values_float=[],
                blocking_reasons=[msg],
                sha256_receipt=_sha256_canonical({"audit_id": spec.audit_id, "err": msg}),
            )

        try:
            tree = ast.parse(spec.expression.strip(), mode="eval")
        except SyntaxError as exc:
            msg = f"Invalid expression syntax: {exc.msg}"
            return ExactnessBailoutReport(
                audit_id=spec.audit_id,
                verdict=ExactnessVerdict.INVALID_OR_NONFINITE_INPUT,
                fast_path_verified=False,
                bailout_triggered=False,
                fast_dtype=spec.fast_dtype,
                max_relative_error=None,
                max_absolute_error=None,
                condition_number=None,
                clamped_indices=[],
                overflow_indices=[],
                exact_values_str=[],
                exact_values_float=[],
                blocking_reasons=[msg],
                sha256_receipt=_sha256_canonical({"audit_id": spec.audit_id, "err": msg}),
            )

        dtype = spec.fast_dtype.strip().lower()
        clamped: List[int] = []
        overflowed: List[int] = []
        exact_strs: List[str] = []
        exact_floats: List[float] = []
        blocking: List[str] = []
        max_rel = 0.0
        max_abs = 0.0
        mismatch_found = False

        for idx, (sample, fast_val) in enumerate(zip(spec.samples, spec.fast_results)):
            if isinstance(fast_val, bool) or not isinstance(fast_val, (int, float)):
                blocking.append(f"Sample {idx}: fast_result {fast_val!r} is non-numeric.")
                return ExactnessBailoutReport(
                    audit_id=spec.audit_id,
                    verdict=ExactnessVerdict.INVALID_OR_NONFINITE_INPUT,
                    fast_path_verified=False,
                    bailout_triggered=False,
                    fast_dtype=spec.fast_dtype,
                    max_relative_error=None,
                    max_absolute_error=None,
                    condition_number=None,
                    clamped_indices=[],
                    overflow_indices=[],
                    exact_values_str=[],
                    exact_values_float=[],
                    blocking_reasons=blocking,
                    sha256_receipt=_sha256_canonical({"audit_id": spec.audit_id, "err": blocking}),
                )

            try:
                exact_rat = _try_eval_exact_rational(tree, sample)
                if exact_rat is not None:
                    exact_str = str(exact_rat)
                    with localcontext() as ctx:
                        ctx.prec = 60
                        if isinstance(exact_rat, int):
                            exact_dec = Decimal(exact_rat)
                        else:
                            exact_dec = Decimal(exact_rat.numerator) / Decimal(exact_rat.denominator)
                else:
                    exact_dec = _eval_decimal_high_prec(tree, sample, prec=60)
                    exact_str = str(exact_dec)
            except Exception as exc:
                blocking.append(f"Sample {idx}: exact evaluation error ({exc}).")
                return ExactnessBailoutReport(
                    audit_id=spec.audit_id,
                    verdict=ExactnessVerdict.INVALID_OR_NONFINITE_INPUT,
                    fast_path_verified=False,
                    bailout_triggered=False,
                    fast_dtype=spec.fast_dtype,
                    max_relative_error=None,
                    max_absolute_error=None,
                    condition_number=None,
                    clamped_indices=[],
                    overflow_indices=[],
                    exact_values_str=[],
                    exact_values_float=[],
                    blocking_reasons=blocking,
                    sha256_receipt=_sha256_canonical({"audit_id": spec.audit_id, "err": blocking}),
                )

            exact_strs.append(exact_str)
            try:
                ef = float(exact_dec)
                exact_floats.append(ef if math.isfinite(ef) else math.copysign(float("inf"), ef))
            except OverflowError:
                exact_floats.append(float("inf") if exact_dec > 0 else float("-inf"))

            if isinstance(fast_val, float) and not math.isfinite(fast_val):
                overflowed.append(idx)
                mismatch_found = True
                blocking.append(f"Sample {idx}: fast_result is non-finite ({fast_val!r}).")
                continue

            if spec.clamp_bounds is not None:
                lo_c, hi_c = spec.clamp_bounds
                if float(fast_val) <= lo_c + 1e-12 or float(fast_val) >= hi_c - 1e-12:
                    clamped.append(idx)
                    mismatch_found = True
                    blocking.append(
                        f"Sample {idx}: fast_result {fast_val} hit clamp boundary [{lo_c}, {hi_c}]; silent clamping suspected."
                    )

            if dtype == "int32" and (exact_dec < INT32_MIN or exact_dec > INT32_MAX):
                overflowed.append(idx)
                mismatch_found = True
                blocking.append(f"Sample {idx}: exact value {exact_str} overflows int32 range.")
            elif dtype == "int64" and (exact_dec < INT64_MIN or exact_dec > INT64_MAX):
                overflowed.append(idx)
                mismatch_found = True
                blocking.append(f"Sample {idx}: exact value {exact_str} overflows int64 range.")
            elif dtype == "float32" and exact_rat is not None and isinstance(exact_rat, int):
                if abs(exact_rat) > IEEE754_FLOAT32_SAFE_INT_MAX:
                    overflowed.append(idx)
                    mismatch_found = True
                    blocking.append(f"Sample {idx}: exact integer {exact_str} exceeds float32 exactness bound (2^24).")

            with localcontext() as ctx:
                ctx.prec = 60
                fast_dec = Decimal(str(fast_val))
                abs_err_dec = abs(fast_dec - exact_dec)
                denom_dec = max(Decimal(1), abs(exact_dec))
                rel_err_dec = abs_err_dec / denom_dec
                abs_err = float(abs_err_dec)
                rel_err = float(rel_err_dec)

            max_abs = max(max_abs, abs_err)
            max_rel = max(max_rel, rel_err)
            if abs_err > spec.abs_tol and rel_err > spec.rel_tol:
                mismatch_found = True
                blocking.append(
                    f"Sample {idx}: fast_result={fast_val} diverges from exact={exact_str} "
                    f"(rel_err={rel_err:.3e} > tol={spec.rel_tol:.3e})."
                )

        if mismatch_found or clamped or overflowed:
            verdict = (
                ExactnessVerdict.REJECTED_FAST_PATH_UNVERIFIED_MISMATCH
                if spec.reject_on_bailout
                else ExactnessVerdict.BAILOUT_TO_EXACT_PYTHON
            )
            fast_ok = False
            bailout = True
        else:
            verdict = ExactnessVerdict.VERIFIED_FAST_PATH_WITHIN_BOUNDS
            fast_ok = True
            bailout = False

        body = {
            "audit_id": spec.audit_id,
            "verdict": verdict.value,
            "fast_dtype": spec.fast_dtype,
            "clamped": clamped,
            "overflow": overflowed,
            "exact_strs": exact_strs,
        }
        return ExactnessBailoutReport(
            audit_id=spec.audit_id,
            verdict=verdict,
            fast_path_verified=fast_ok,
            bailout_triggered=bailout,
            fast_dtype=spec.fast_dtype,
            max_relative_error=round(max_rel, 15),
            max_absolute_error=round(max_abs, 15),
            condition_number=None,
            clamped_indices=clamped,
            overflow_indices=overflowed,
            exact_values_str=exact_strs,
            exact_values_float=exact_floats,
            blocking_reasons=blocking,
            sha256_receipt=_sha256_canonical(body),
        )

    @staticmethod
    def verify_linear_fit_exactness(spec: LinearFitExactnessSpec) -> ExactnessBailoutReport:
        if not spec.audit_id.strip():
            raise ValueError("audit_id must be non-empty.")
        if not spec.design_matrix or not spec.y or len(spec.design_matrix) != len(spec.y):
            msg = "LinearFitExactnessSpec requires non-empty design_matrix and matching y."
            return ExactnessBailoutReport(
                audit_id=spec.audit_id,
                verdict=ExactnessVerdict.INVALID_OR_NONFINITE_INPUT,
                fast_path_verified=False,
                bailout_triggered=False,
                fast_dtype=spec.fast_dtype,
                max_relative_error=None,
                max_absolute_error=None,
                condition_number=None,
                clamped_indices=[],
                overflow_indices=[],
                exact_values_str=[],
                exact_values_float=[],
                blocking_reasons=[msg],
                sha256_receipt=_sha256_canonical({"audit_id": spec.audit_id, "err": msg}),
            )

        X_arr = np.asarray(spec.design_matrix, dtype=np.float64)
        y_arr = np.asarray(spec.y, dtype=np.float64)
        b_arr = np.asarray(spec.beta_fast, dtype=np.float64)
        if (
            X_arr.ndim != 2
            or y_arr.ndim != 1
            or b_arr.ndim != 1
            or X_arr.shape[1] != b_arr.shape[0]
            or not (np.all(np.isfinite(X_arr)) and np.all(np.isfinite(y_arr)) and np.all(np.isfinite(b_arr)))
        ):
            msg = "Design matrix, y, or beta_fast has invalid shape or non-finite entries."
            return ExactnessBailoutReport(
                audit_id=spec.audit_id,
                verdict=ExactnessVerdict.INVALID_OR_NONFINITE_INPUT,
                fast_path_verified=False,
                bailout_triggered=False,
                fast_dtype=spec.fast_dtype,
                max_relative_error=None,
                max_absolute_error=None,
                condition_number=None,
                clamped_indices=[],
                overflow_indices=[],
                exact_values_str=[],
                exact_values_float=[],
                blocking_reasons=[msg],
                sha256_receipt=_sha256_canonical({"audit_id": spec.audit_id, "err": msg}),
            )

        cond = float(np.linalg.cond(X_arr))
        blocking: List[str] = []
        if not math.isfinite(cond):
            cond = float("inf")

        try:
            exact_q = _exact_ols_fraction(spec.design_matrix, spec.y)
        except Exception as exc:
            msg = f"Exact Fraction linear solve failed: {exc}"
            blocking.append(msg)
            return ExactnessBailoutReport(
                audit_id=spec.audit_id,
                verdict=ExactnessVerdict.INVALID_OR_NONFINITE_INPUT,
                fast_path_verified=False,
                bailout_triggered=False,
                fast_dtype=spec.fast_dtype,
                max_relative_error=None,
                max_absolute_error=None,
                condition_number=cond if math.isfinite(cond) else None,
                clamped_indices=[],
                overflow_indices=[],
                exact_values_str=[],
                exact_values_float=[],
                blocking_reasons=blocking,
                sha256_receipt=_sha256_canonical({"audit_id": spec.audit_id, "err": msg}),
            )

        exact_strs = [str(q) for q in exact_q]
        exact_floats = [float(q) for q in exact_q]
        max_abs = 0.0
        max_rel = 0.0
        for bf, eq in zip(b_arr.tolist(), exact_q):
            ae = abs(bf - float(eq))
            re_val = ae / max(1.0, abs(float(eq)))
            max_abs = max(max_abs, ae)
            max_rel = max(max_rel, re_val)

        need_bailout = False
        if cond >= spec.cond_threshold:
            need_bailout = True
            blocking.append(
                f"Design matrix condition number {cond:.3e} >= threshold {spec.cond_threshold:.3e}; "
                "catastrophic cancellation risk requires exact Fraction bailout."
            )
        if max_rel > spec.rel_tol:
            need_bailout = True
            blocking.append(
                f"Fast-path beta diverges from exact Fraction OLS (max_rel_err={max_rel:.3e} > tol={spec.rel_tol:.3e})."
            )

        if need_bailout:
            verdict = (
                ExactnessVerdict.REJECTED_FAST_PATH_UNVERIFIED_MISMATCH
                if spec.reject_on_bailout
                else ExactnessVerdict.BAILOUT_TO_EXACT_PYTHON
            )
            fast_ok = False
            bailout = True
        else:
            verdict = ExactnessVerdict.VERIFIED_FAST_PATH_WITHIN_BOUNDS
            fast_ok = True
            bailout = False

        body = {
            "audit_id": spec.audit_id,
            "verdict": verdict.value,
            "cond": round(cond, 4) if math.isfinite(cond) else "inf",
            "exact_strs": exact_strs,
        }
        return ExactnessBailoutReport(
            audit_id=spec.audit_id,
            verdict=verdict,
            fast_path_verified=fast_ok,
            bailout_triggered=bailout,
            fast_dtype=spec.fast_dtype,
            max_relative_error=round(max_rel, 15),
            max_absolute_error=round(max_abs, 15),
            condition_number=cond if math.isfinite(cond) else None,
            clamped_indices=[],
            overflow_indices=[],
            exact_values_str=exact_strs,
            exact_values_float=exact_floats,
            blocking_reasons=blocking,
            sha256_receipt=_sha256_canonical(body),
        )

    @staticmethod
    def verify_reduction_determinism(spec: ReductionDeterminismSpec) -> ExactnessBailoutReport:
        """
        Audit IEEE-754 summation non-associativity against Shewchuk exact `math.fsum` and exact `Fraction`.
        Detects accumulation-order divergence and boundary crossings near `decision_threshold`.
        """
        if not spec.audit_id.strip():
            raise ValueError("audit_id must be non-empty.")
        if not spec.values:
            msg = "ReductionDeterminismSpec requires a non-empty values sequence."
            return ExactnessBailoutReport(
                audit_id=spec.audit_id,
                verdict=ExactnessVerdict.INVALID_OR_NONFINITE_INPUT,
                fast_path_verified=False,
                bailout_triggered=False,
                fast_dtype=spec.fast_dtype,
                max_relative_error=None,
                max_absolute_error=None,
                condition_number=None,
                clamped_indices=[],
                overflow_indices=[],
                exact_values_str=[],
                exact_values_float=[],
                blocking_reasons=[msg],
                sha256_receipt=_sha256_canonical({"audit_id": spec.audit_id, "err": msg}),
            )

        fracts: List[Fraction] = []
        f_vals: List[float] = []
        blocking: List[str] = []
        for idx, raw_v in enumerate(spec.values):
            try:
                q = _to_fraction(raw_v)
                fv = float(q)
                if not math.isfinite(fv):
                    raise ValueError(f"Float conversion non-finite at index {idx}.")
            except Exception as exc:
                msg = f"Element {idx}: {exc}"
                blocking.append(msg)
                return ExactnessBailoutReport(
                    audit_id=spec.audit_id,
                    verdict=ExactnessVerdict.INVALID_OR_NONFINITE_INPUT,
                    fast_path_verified=False,
                    bailout_triggered=False,
                    fast_dtype=spec.fast_dtype,
                    max_relative_error=None,
                    max_absolute_error=None,
                    condition_number=None,
                    clamped_indices=[],
                    overflow_indices=[],
                    exact_values_str=[],
                    exact_values_float=[],
                    blocking_reasons=blocking,
                    sha256_receipt=_sha256_canonical({"audit_id": spec.audit_id, "err": msg}),
                )
            fracts.append(q)
            f_vals.append(fv)

        exact_q = sum(fracts, Fraction(0, 1))
        exact_str = str(exact_q)
        fsum_val = math.fsum(f_vals)
        if not math.isfinite(fsum_val):
            msg = f"Canonical Shewchuk fsum overflowed float64 ({fsum_val!r})."
            blocking.append(msg)
            return ExactnessBailoutReport(
                audit_id=spec.audit_id,
                verdict=ExactnessVerdict.BAILOUT_TO_EXACT_PYTHON,
                fast_path_verified=False,
                bailout_triggered=True,
                fast_dtype=spec.fast_dtype,
                max_relative_error=float("inf"),
                max_absolute_error=float("inf"),
                condition_number=None,
                clamped_indices=[],
                overflow_indices=[0],
                exact_values_str=[exact_str],
                exact_values_float=[float("inf") if exact_q > 0 else float("-inf")],
                blocking_reasons=blocking,
                sha256_receipt=_sha256_canonical({"audit_id": spec.audit_id, "exact": exact_str, "overflow": True}),
            )

        ieee_hex = float64_ieee754_hex(fsum_val)
        fwd_sum = 0.0
        for v in f_vals:
            fwd_sum += v
        rev_sum = 0.0
        for v in reversed(f_vals):
            rev_sum += v
        abs_sorted_sum = 0.0
        for v in sorted(f_vals, key=abs):
            abs_sorted_sum += v
        desc_abs_sum = 0.0
        for v in sorted(f_vals, key=abs, reverse=True):
            desc_abs_sum += v
        tree_sum = _pairwise_float_sum(f_vals)

        order_sums = [fwd_sum, rev_sum, abs_sorted_sum, desc_abs_sum, tree_sum]
        finite_orders = [s for s in order_sums if math.isfinite(s)]
        order_spread = (
            (max(finite_orders) - min(finite_orders)) if len(finite_orders) == len(order_sums) else float("inf")
        )

        fast_val = float(spec.fast_sum) if spec.fast_sum is not None else fwd_sum
        overflowed: List[int] = []
        need_bailout = False

        with localcontext() as ctx:
            ctx.prec = 60
            exact_dec = Decimal(exact_q.numerator) / Decimal(exact_q.denominator)
            if not math.isfinite(fast_val):
                overflowed.append(0)
                need_bailout = True
                abs_err = float("inf")
                rel_err = float("inf")
                blocking.append(f"Fast reduction sum is non-finite ({fast_val!r}); exact bailout triggered.")
            else:
                fast_dec = Decimal(str(fast_val))
                abs_err = float(abs(exact_dec - fast_dec))
                denom = max(Decimal(1), abs(exact_dec))
                rel_err = float(abs(exact_dec - fast_dec) / denom)
                if abs_err > spec.abs_tol and rel_err > spec.rel_tol:
                    need_bailout = True
                    blocking.append(
                        f"Reduction fast_sum={fast_val!r} diverges from exact sum {fsum_val!r} "
                        f"(rel_err={rel_err:.3e}, abs_err={abs_err:.3e})."
                    )

        spread_tol = max(spec.abs_tol, spec.rel_tol * max(1.0, abs(fsum_val)))
        if not math.isfinite(order_spread) or order_spread > spread_tol:
            need_bailout = True
            blocking.append(
                f"Floating-point reduction non-associativity spread ({order_spread:.3e}) exceeds "
                f"tolerance ({spread_tol:.3e}); canonical Shewchuk fsum / Fraction bailout required."
            )

        threshold_crossed = False
        if spec.decision_threshold is not None:
            th = spec.decision_threshold
            exact_side = fsum_val >= th
            if any(not math.isfinite(s) or (s >= th) != exact_side for s in (*order_sums, fast_val)):
                threshold_crossed = True
            elif math.isfinite(fast_val) and math.isfinite(order_spread):
                if abs(fast_val - th) <= max(order_spread, abs(fast_val - fsum_val)) and abs(fast_val - fsum_val) > 0.0:
                    threshold_crossed = True
            if threshold_crossed:
                need_bailout = True
                blocking.append(
                    f"Summation order drift threatens decision threshold {th!r} "
                    f"(fsum={fsum_val!r}, fast={fast_val!r}, spread={order_spread:.3e})."
                )

        if need_bailout:
            verdict = (
                ExactnessVerdict.REJECTED_FAST_PATH_UNVERIFIED_MISMATCH
                if spec.reject_on_bailout
                else ExactnessVerdict.BAILOUT_TO_EXACT_PYTHON
            )
            fast_ok = False
            bailout = True
        else:
            verdict = ExactnessVerdict.VERIFIED_FAST_PATH_WITHIN_BOUNDS
            fast_ok = True
            bailout = False

        body = {
            "audit_id": spec.audit_id,
            "verdict": verdict.value,
            "exact_str": exact_str,
            "ieee754_hex": ieee_hex,
        }
        return ExactnessBailoutReport(
            audit_id=spec.audit_id,
            verdict=verdict,
            fast_path_verified=fast_ok,
            bailout_triggered=bailout,
            fast_dtype=spec.fast_dtype,
            max_relative_error=round(rel_err, 15) if math.isfinite(rel_err) else None,
            max_absolute_error=round(abs_err, 15) if math.isfinite(abs_err) else None,
            condition_number=None,
            clamped_indices=[],
            overflow_indices=overflowed,
            exact_values_str=[exact_str],
            exact_values_float=[fsum_val],
            blocking_reasons=blocking,
            sha256_receipt=_sha256_canonical(body),
            shewchuk_fsum=fsum_val,
            exact_ieee754_hex=ieee_hex,
            order_spread=order_spread if math.isfinite(order_spread) else None,
            decision_threshold_crossed=threshold_crossed,
        )

    @staticmethod
    def audit(payload: Dict[str, Any]) -> ExactnessBailoutReport:
        mode = str(payload.get("mode", payload.get("kind", ""))).strip().lower()
        if mode == "linear_fit" or ("design_matrix" in payload and "beta_fast" in payload):
            return ExactnessBailoutGuard.verify_linear_fit_exactness(LinearFitExactnessSpec.from_dict(payload))
        if mode == "reduction" or "values" in payload:
            return ExactnessBailoutGuard.verify_reduction_determinism(ReductionDeterminismSpec.from_dict(payload))
        return ExactnessBailoutGuard.verify_expression_exactness(ExpressionExactnessSpec.from_dict(payload))
