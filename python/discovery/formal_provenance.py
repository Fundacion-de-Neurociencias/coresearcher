"""
python/discovery/formal_provenance.py - Provenance of formal verdicts (ADR-DISCOVERY-068).

Every EvaluationReport, ComparisonReport, ConsequenceReport and formalization-gate result carries a `provenance`
block: which engine and solver produced it, under which thresholds, from which exact input, with which output.

Digests use the EvidenceGraph convention of ADR-DISCOVERY-067, defined once here: SHA-256 of the canonical JSON
(sorted keys, no whitespace, UTF-8, non-JSON values through `str`). `input_sha256` covers the operation, the formal
object(s) and the request parameters; `output_sha256` covers the verdict body of the report (everything except the
provenance block itself). Two reports with the same input digest and threshold set must have the same output digest;
`coresearcher formal analyze` checks exactly that.

`timestamp`, `python` and `platform` are volatile: they describe the run, not the result, and are left out when two
records are compared (see VOLATILE_FIELDS).
"""

from __future__ import annotations

import hashlib
import json
import math
import platform
import struct
import sys
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from python.discovery import formal_thresholds

ENGINE = "coresearcher"
VOLATILE_FIELDS = ("timestamp", "python", "platform")


def canonical(data: Any) -> bytes:
    """Canonical JSON bytes (ADR-067 convention, shared with the evidence graph)."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


def sha256_canonical(data: Any) -> str:
    return hashlib.sha256(canonical(data)).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@lru_cache(maxsize=1)
def engine_version() -> str:
    """The installed coresearcher package version, else the version in pyproject.toml."""
    try:
        from importlib.metadata import PackageNotFoundError, version

        try:
            return version(ENGINE)
        except PackageNotFoundError:
            pass
    except ImportError:  # pragma: no cover
        pass
    try:
        import tomllib

        pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
        return str(tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"])
    except (OSError, KeyError, ValueError):
        return "unknown"


@lru_cache(maxsize=1)
def z3_version() -> Optional[str]:
    try:
        import z3

        return z3.get_version_string()
    except ImportError:
        return None


def build(
    operation: str,
    inputs: Dict[str, Any],
    output_body: Dict[str, Any],
    backend: Optional[str],
    formalizer: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """The provenance block of one formal result.

    `inputs` is the full request (formal objects and parameters); `output_body` is the report without provenance.
    The solver timeout is recorded whenever z3 could have been called; it is None for pure enumeration.
    """
    thresholds = formal_thresholds.active()
    record: Dict[str, Any] = {
        "engine": ENGINE,
        "engine_version": engine_version(),
        "operation": operation,
        "backend": backend,
        "z3_version": z3_version(),
        "solver_timeout_ms": thresholds.get("solver_timeout_ms") if backend in ("smt", "mixed") else None,
        "input_sha256": sha256_canonical({"operation": operation, **inputs}),
        "output_sha256": sha256_canonical(output_body),
        **thresholds.record(),
        "timestamp": utc_now(),
        "python": sys.version.split()[0],
        "platform": platform.system(),
    }
    if formalizer is not None:
        record["formalizer"] = formalizer
    return record


def comparable(provenance: Dict[str, Any]) -> Dict[str, Any]:
    """The provenance block without volatile fields."""
    return {k: v for k, v in provenance.items() if k not in VOLATILE_FIELDS}


class DeterminismTier(str, Enum):
    """Cross-platform reproducibility classification for serialized report payloads."""

    BIT_EXACT = "BIT_EXACT"
    CERTIFIED_BOUNDED = "CERTIFIED_BOUNDED"
    RAW_FLOAT_EXPOSED = "RAW_FLOAT_EXPOSED"


def float64_ieee754_hex(value: float) -> str:
    """Return canonical big-endian 16-char IEEE-754 binary64 hex, normalizing -0.0 to +0.0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Expected int or float for IEEE-754 encoding, got {type(value).__name__}.")
    fv = float(value)
    if not math.isfinite(fv):
        raise ValueError(f"Non-finite float cannot be bitwise-encoded: {value!r}")
    if fv == 0.0:
        fv = 0.0
    return struct.pack("!d", fv).hex()


def ieee754_hex_to_float64(hex_str: str) -> float:
    """Decode a 16-char big-endian IEEE-754 binary64 hex string back to a finite float."""
    s = hex_str.strip().lower()
    if len(s) != 16:
        raise ValueError(f"Expected 16-char IEEE-754 binary64 hex string, got length {len(s)}.")
    raw = bytes.fromhex(s)
    fv = struct.unpack("!d", raw)[0]
    if not math.isfinite(fv):
        raise ValueError(f"Decoded IEEE-754 value is non-finite: {fv!r}")
    return fv


def encode_bitwise_payload(data: Any) -> Any:
    """Recursively convert numbers into bit-exact cross-platform representations."""
    if isinstance(data, bool) or data is None or isinstance(data, (int, str)):
        return data
    if isinstance(data, Fraction):
        return {"__fraction__": [str(data.numerator), str(data.denominator)]}
    if isinstance(data, Decimal):
        if not data.is_finite():
            raise ValueError(f"Non-finite Decimal cannot be bitwise-encoded: {data!r}")
        return {"__decimal__": str(data)}
    if isinstance(data, float):
        fv = 0.0 if data == 0.0 else data
        return {"__ieee754_f64__": float64_ieee754_hex(fv), "hex": float.hex(fv)}
    if isinstance(data, Enum):
        return encode_bitwise_payload(data.value)
    if isinstance(data, dict):
        return {str(k): encode_bitwise_payload(v) for k, v in sorted(data.items(), key=lambda kv: str(kv[0]))}
    if isinstance(data, (list, tuple)):
        return [encode_bitwise_payload(v) for v in data]
    return str(data)


def canonical_bitwise(data: Any) -> bytes:
    """Canonical UTF-8 JSON bytes over bitwise-normalized values."""
    return canonical(encode_bitwise_payload(data))


def sha256_bitwise(data: Any) -> str:
    """SHA-256 digest of the bitwise-normalized canonical representation."""
    return sha256_bytes(canonical_bitwise(data))


def _scan_raw_floats(obj: Any, path: str, out: List[Tuple[str, float]]) -> None:
    if isinstance(obj, float):
        out.append((path or "$", obj))
        return
    if isinstance(obj, dict):
        for k, v in sorted(obj.items(), key=lambda kv: str(kv[0])):
            child = f"{path}.{k}" if path else str(k)
            _scan_raw_floats(v, child, out)
        return
    if isinstance(obj, (list, tuple)):
        for idx, v in enumerate(obj):
            _scan_raw_floats(v, f"{path}[{idx}]", out)


def audit_output_determinism(
    output_body: Dict[str, Any],
    *,
    exact_companion_keys: Sequence[str] = (
        "exact_values_str",
        "exact_ieee754_hex",
        "shewchuk_fsum",
        "interval_bounds",
        "lo",
        "hi",
        "exact_rational_str",
    ),
) -> Dict[str, Any]:
    """
    Classify whether `output_body` is bit-exact, interval/exact-companion bounded,
    or exposes raw IEEE-754 floats sensitive to cross-platform libm/reduction drift.
    """
    raw_floats: List[Tuple[str, float]] = []
    _scan_raw_floats(output_body, "", raw_floats)

    non_finite = [p for p, v in raw_floats if not math.isfinite(v)]
    all_keys: set[str] = set()

    def _collect_keys(node: Any) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                all_keys.add(str(k))
                _collect_keys(v)
        elif isinstance(node, (list, tuple)):
            for item in node:
                _collect_keys(item)

    _collect_keys(output_body)
    companions_present = sorted(k for k in exact_companion_keys if k in all_keys)

    if not raw_floats:
        tier = DeterminismTier.BIT_EXACT
    elif companions_present and not non_finite:
        tier = DeterminismTier.CERTIFIED_BOUNDED
    else:
        tier = DeterminismTier.RAW_FLOAT_EXPOSED

    bitwise_digest: Optional[str]
    try:
        bitwise_digest = sha256_bitwise(output_body)
    except ValueError:
        bitwise_digest = None

    return {
        "tier": tier.value,
        "raw_float_count": len(raw_floats),
        "raw_float_paths": [p for p, _ in raw_floats[:32]],
        "non_finite_paths": non_finite,
        "exact_companions_present": companions_present,
        "bitwise_sha256": bitwise_digest,
        "libm_sensitive_warning": tier == DeterminismTier.RAW_FLOAT_EXPOSED,
    }
