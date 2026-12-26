"""
python/discovery/complexity_seam_and_barrier_gate.py - Cross-Lemma Quantifier Seam, Barrier Evasion & Streaming Transcript Gate (ADR-DISCOVERY-213).

Closes four critical verification gaps exposed by long-horizon multi-LLM complexity proofs
(such as claimed separations `NEXP != TC^0` or `P != NP` synthesized across GBs of search logs):
1. Cross-Section Parameter & Quantifier Seam Auditor (Z3 + Circuit Regime Lattice):
   Detects silent mismatches when Lemma i proves a result under a narrower regime
   (e.g., fixed depth d=2, unit weights, uniform DLOGTIME, or `EXISTS_D_FORALL_S`) than Lemma j
   consumes downstream (`ARBITRARY_CONST_D`, `EXPONENTIAL_WEIGHTS`, `NON_UNIFORM_POLY`), and checks
   explicit Z3 entailment across producer guarantees -> consumer preconditions.
2. Asymptotic Scaling & Hidden-Constant Crossover Gate:
   Flags claims where hidden depth/parameter constants `C(d)` grow faster than the claimed
   savings term `S(n, d)` across test regimes (`ASYMPTOTIC_ILLUSION_AT_CROSSOVER`).
3. Mandatory Barrier Evasion Witness Accounting:
   For major complexity separations (`NEXP_NEQ_TC0`, `NEXP_NEQ_ACC0`, `P_NEQ_NP`, `EXP_NEQ_P_POLY`,
   `VP_NEQ_VNP`), requires explicit step-linked evasion accounts for Relativization,
   Razborov-Rudich Natural Proofs (largeness or constructivity breach), and Algebrization.
4. Streaming Multi-Model JSONL Log & Ad-Hoc Patch Transcript Auditor:
   Streams transcript JSONL files line-by-line (O(1) RAM per line) to detect refutations followed
   by ad-hoc premise patches lacking obstruction witnesses, and LLM-only "LGTM" acceptances
   lacking Lean/Z3/SymPy verification.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import sympy as sp
from sympy.parsing.sympy_parser import parse_expr, standard_transformations

from python.discovery.audit_seal import AuditSeal, MetricClaim, ProvenanceClass
from python.discovery.formal_provenance import sha256_canonical

SEAM_BARRIER_SCHEMA = "coresearcher.complexity_seam_and_barrier_gate/v1"


class ComplexityAuditVerdict(str, Enum):
    VERIFIED_SEAMS_AND_BARRIERS = "VERIFIED_SEAMS_AND_BARRIERS"
    REJECTED_SEAM_QUANTIFIER_OR_REGIME_DRIFT = "REJECTED_SEAM_QUANTIFIER_OR_REGIME_DRIFT"
    REJECTED_BARRIER_EVASION_UNACCOUNTED = "REJECTED_BARRIER_EVASION_UNACCOUNTED"
    REJECTED_ASYMPTOTIC_CROSSOVER_ILLUSION = "REJECTED_ASYMPTOTIC_CROSSOVER_ILLUSION"
    REJECTED_TRANSCRIPT_AD_HOC_PATCH_OR_UNVERIFIED = "REJECTED_TRANSCRIPT_AD_HOC_PATCH_OR_UNVERIFIED"
    REJECTED_INVALID_SPEC = "REJECTED_INVALID_SPEC"


_DEPTH_ORDER: Dict[str, int] = {
    "FIXED_D2": 1,
    "FIXED_BOUNDED_D": 2,
    "ARBITRARY_CONST_D": 3,
    "POLYLOG_D": 4,
    "UNBOUNDED_D": 5,
}

_WEIGHT_ORDER: Dict[str, int] = {
    "UNIT_MAJORITY": 1,
    "SMALL_INT_WEIGHTS": 2,
    "POLYNOMIAL_WEIGHTS": 3,
    "QUASIPOLYNOMIAL_WEIGHTS": 4,
    "EXPONENTIAL_WEIGHTS": 5,
}

_UNIFORMITY_ORDER: Dict[str, int] = {
    "DLOGTIME_UNIFORM": 1,
    "P_UNIFORM": 2,
    "LOGSPACE_UNIFORM": 2,
    "NON_UNIFORM_POLY": 3,
}

_SEPARATION_REQUIRED_BARRIERS: Dict[str, Tuple[str, ...]] = {
    "NEXP_NEQ_TC0": ("RELATIVIZATION", "NATURAL_PROOFS", "ALGEBRIZATION"),
    "NEXP_NEQ_ACC0": ("RELATIVIZATION", "NATURAL_PROOFS", "ALGEBRIZATION"),
    "P_NEQ_NP": ("RELATIVIZATION", "NATURAL_PROOFS", "ALGEBRIZATION"),
    "EXP_NEQ_P_POLY": ("RELATIVIZATION", "NATURAL_PROOFS", "ALGEBRIZATION"),
    "VP_NEQ_VNP": ("ALGEBRIZATION",),
}


@dataclass(frozen=True)
class LemmaContractSpec:
    lemma_id: str
    provides_class: str = "TC0"
    depth_regime: str = "ARBITRARY_CONST_D"
    weight_regime: str = "POLYNOMIAL_WEIGHTS"
    uniformity: str = "NON_UNIFORM_POLY"
    quantifier_scope: str = "FORALL_D_EXISTS_EPS"
    uses_lemmas: Tuple[str, ...] = ()
    required_depth_regime: Optional[str] = None
    required_weight_regime: Optional[str] = None
    required_uniformity: Optional[str] = None
    required_quantifier_scope: Optional[str] = None
    z3_variables: Tuple[str, ...] = ()
    producer_z3_guarantees: Tuple[str, ...] = ()
    consumer_z3_preconditions: Tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "LemmaContractSpec":
        return cls(
            lemma_id=str(payload.get("lemma_id", "")),
            provides_class=str(payload.get("provides_class", "TC0")),
            depth_regime=str(payload.get("depth_regime", "ARBITRARY_CONST_D")),
            weight_regime=str(payload.get("weight_regime", "POLYNOMIAL_WEIGHTS")),
            uniformity=str(payload.get("uniformity", "NON_UNIFORM_POLY")),
            quantifier_scope=str(payload.get("quantifier_scope", "FORALL_D_EXISTS_EPS")),
            uses_lemmas=tuple(str(u) for u in (payload.get("uses_lemmas") or ())),
            required_depth_regime=(
                str(payload["required_depth_regime"]) if payload.get("required_depth_regime") is not None else None
            ),
            required_weight_regime=(
                str(payload["required_weight_regime"]) if payload.get("required_weight_regime") is not None else None
            ),
            required_uniformity=(
                str(payload["required_uniformity"]) if payload.get("required_uniformity") is not None else None
            ),
            required_quantifier_scope=(
                str(payload["required_quantifier_scope"])
                if payload.get("required_quantifier_scope") is not None
                else None
            ),
            z3_variables=tuple(str(v) for v in (payload.get("z3_variables") or ())),
            producer_z3_guarantees=tuple(str(e) for e in (payload.get("producer_z3_guarantees") or ())),
            consumer_z3_preconditions=tuple(str(e) for e in (payload.get("consumer_z3_preconditions") or ())),
        )


@dataclass(frozen=True)
class BarrierEvasionSpec:
    target_separation: str
    non_relativizing_step_id: Optional[str] = None
    relativization_mechanism: str = ""
    natural_proof_step_id: Optional[str] = None
    evades_largeness: bool = False
    evades_constructivity: bool = False
    natural_proof_mechanism: str = ""
    non_algebrizing_step_id: Optional[str] = None
    algebrization_mechanism: str = ""

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "BarrierEvasionSpec":
        return cls(
            target_separation=str(payload.get("target_separation", "")),
            non_relativizing_step_id=(
                str(payload["non_relativizing_step_id"]) if payload.get("non_relativizing_step_id") else None
            ),
            relativization_mechanism=str(payload.get("relativization_mechanism", "")),
            natural_proof_step_id=(
                str(payload["natural_proof_step_id"]) if payload.get("natural_proof_step_id") else None
            ),
            evades_largeness=bool(payload.get("evades_largeness", False)),
            evades_constructivity=bool(payload.get("evades_constructivity", False)),
            natural_proof_mechanism=str(payload.get("natural_proof_mechanism", "")),
            non_algebrizing_step_id=(
                str(payload["non_algebrizing_step_id"]) if payload.get("non_algebrizing_step_id") else None
            ),
            algebrization_mechanism=str(payload.get("algebrization_mechanism", "")),
        )


@dataclass(frozen=True)
class AsymptoticScalingClaimSpec:
    hidden_constant_expr: str  # Expression in (d, n, W), e.g. "2**(2**d)"
    savings_factor_expr: str  # Expression in (d, n, W), e.g. "2**(n**(1/Integer(4)))"
    test_depths: Tuple[int, ...] = (2, 3, 4, 6)
    test_n_values: Tuple[int, ...] = (16, 64, 256, 1024)

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "AsymptoticScalingClaimSpec":
        return cls(
            hidden_constant_expr=str(payload.get("hidden_constant_expr", "1")),
            savings_factor_expr=str(payload.get("savings_factor_expr", "n")),
            test_depths=tuple(int(d) for d in (payload.get("test_depths") or (2, 3, 4, 6))),
            test_n_values=tuple(int(n) for n in (payload.get("test_n_values") or (16, 64, 256, 1024))),
        )


@dataclass(frozen=True)
class ComplexityProofAuditSpec:
    audit_id: str
    claim_title: str
    lemmas: Tuple[LemmaContractSpec, ...]
    barrier_evasion: Optional[BarrierEvasionSpec] = None
    asymptotic_scaling: Optional[AsymptoticScalingClaimSpec] = None
    transcript_records: Tuple[Dict[str, Any], ...] = ()
    transcript_jsonl_path: Optional[str] = None
    reject_on_ad_hoc_patches: bool = True
    generator_id: Optional[str] = None
    auditor_id: Optional[str] = None

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "ComplexityProofAuditSpec":
        be = payload.get("barrier_evasion")
        asc = payload.get("asymptotic_scaling")
        return cls(
            audit_id=str(payload.get("audit_id", "complexity-seam-213")),
            claim_title=str(payload.get("claim_title", "")),
            lemmas=tuple(LemmaContractSpec.from_dict(dict(lm)) for lm in (payload.get("lemmas") or ())),
            barrier_evasion=BarrierEvasionSpec.from_dict(dict(be)) if isinstance(be, dict) else None,
            asymptotic_scaling=AsymptoticScalingClaimSpec.from_dict(dict(asc)) if isinstance(asc, dict) else None,
            transcript_records=tuple(dict(r) for r in (payload.get("transcript_records") or ())),
            transcript_jsonl_path=(
                str(payload["transcript_jsonl_path"]) if payload.get("transcript_jsonl_path") else None
            ),
            reject_on_ad_hoc_patches=bool(payload.get("reject_on_ad_hoc_patches", True)),
            generator_id=str(payload["generator_id"]) if payload.get("generator_id") else None,
            auditor_id=str(payload["auditor_id"]) if payload.get("auditor_id") else None,
        )


@dataclass(frozen=True)
class ComplexityProofAuditReport:
    audit_id: str
    claim_title: str
    verdict: ComplexityAuditVerdict
    passed: bool
    seam_findings: Tuple[Dict[str, Any], ...]
    barrier_findings: Tuple[str, ...]
    asymptotic_findings: Tuple[Dict[str, Any], ...]
    transcript_summary: Optional[Dict[str, Any]]
    blocking_reasons: Tuple[str, ...]
    audit_seal: Optional[Dict[str, Any]]
    sha256_receipt: str
    schema: str = SEAM_BARRIER_SCHEMA

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": self.schema,
            "audit_id": self.audit_id,
            "claim_title": self.claim_title,
            "verdict": self.verdict.value,
            "passed": self.passed,
            "seam_findings": list(self.seam_findings),
            "barrier_findings": list(self.barrier_findings),
            "asymptotic_findings": list(self.asymptotic_findings),
            "transcript_summary": self.transcript_summary,
            "blocking_reasons": list(self.blocking_reasons),
            "audit_seal": self.audit_seal,
            "sha256_receipt": self.sha256_receipt,
        }


def _check_z3_seam(
    producer: LemmaContractSpec,
    consumer: LemmaContractSpec,
) -> Optional[str]:
    """Check in Z3 whether producer_z3_guarantees entail consumer_z3_preconditions."""
    if not consumer.consumer_z3_preconditions:
        return None
    if not producer.producer_z3_guarantees:
        return (
            f"Seam {producer.lemma_id} -> {consumer.lemma_id}: consumer declares Z3 preconditions "
            f"{list(consumer.consumer_z3_preconditions)} but producer provides no formal guarantees."
        )
    try:
        import z3
    except ImportError:
        return "Z3 solver unavailable for seam entailment check."

    all_vars = sorted(set(producer.z3_variables) | set(consumer.z3_variables) | {"d", "W", "n", "eps_inv"})
    env = {v: z3.Int(v) for v in all_vars}
    allowed = {"d", "W", "n", "eps_inv", *all_vars}

    def _parse_z3(expr_str: str) -> Any:
        # Restrict evaluation to arithmetic inequalities over Z3 Ints (zero builtins)
        if "__" in expr_str or "import" in expr_str or "lambda" in expr_str:
            raise ValueError(f"Disallowed construct in Z3 expression: {expr_str!r}")
        local = dict(env)
        return eval(expr_str, {"__builtins__": {}}, local)  # noqa: S307

    try:
        s = z3.Solver()
        s.set("timeout", 1500)
        prod_clauses = [_parse_z3(e) for e in producer.producer_z3_guarantees]
        cons_clauses = [_parse_z3(e) for e in consumer.consumer_z3_preconditions]
        # Refute implication: find assignment where producer holds AND consumer fails
        s.add(z3.And(*prod_clauses))
        s.add(z3.Not(z3.And(*cons_clauses)))
        res = s.check()
        if res == z3.sat:
            m = s.model()
            cex = {k: m.eval(v, model_completion=True).as_long() for k, v in env.items() if k in allowed}
            return (
                f"Seam {producer.lemma_id} -> {consumer.lemma_id}: Z3 refuted entailment; "
                f"producer guarantees do not satisfy consumer preconditions (counterexample={cex})."
            )
        if res != z3.unsat:
            return f"Seam {producer.lemma_id} -> {consumer.lemma_id}: Z3 seam check returned UNKNOWN."
    except Exception as exc:
        return f"Seam {producer.lemma_id} -> {consumer.lemma_id}: Z3 evaluation failed ({exc})."
    return None


def _audit_lemma_seams(lemmas: Tuple[LemmaContractSpec, ...]) -> List[Dict[str, Any]]:
    by_id = {lm.lemma_id: lm for lm in lemmas}
    findings: List[Dict[str, Any]] = []

    for cons in lemmas:
        for pid in cons.uses_lemmas:
            if pid not in by_id:
                findings.append(
                    {
                        "producer": pid,
                        "consumer": cons.lemma_id,
                        "kind": "DANGLING_LEMMA_DEPENDENCY",
                        "detail": f"Consumer {cons.lemma_id} cites missing lemma {pid!r}.",
                    }
                )
                continue
            prod = by_id[pid]

            if cons.required_depth_regime is not None:
                p_rank = _DEPTH_ORDER.get(prod.depth_regime, 0)
                r_rank = _DEPTH_ORDER.get(cons.required_depth_regime, 99)
                if p_rank < r_rank or p_rank == 0:
                    findings.append(
                        {
                            "producer": pid,
                            "consumer": cons.lemma_id,
                            "kind": "DEPTH_REGIME_DRIFT",
                            "detail": (
                                f"{pid} delivers depth_regime={prod.depth_regime!r} (rank {p_rank}) "
                                f"which does not cover consumer requirement {cons.required_depth_regime!r} (rank {r_rank})."
                            ),
                        }
                    )

            if cons.required_weight_regime is not None:
                p_rank = _WEIGHT_ORDER.get(prod.weight_regime, 0)
                r_rank = _WEIGHT_ORDER.get(cons.required_weight_regime, 99)
                if p_rank < r_rank or p_rank == 0:
                    findings.append(
                        {
                            "producer": pid,
                            "consumer": cons.lemma_id,
                            "kind": "WEIGHT_REGIME_DRIFT",
                            "detail": (
                                f"{pid} delivers weight_regime={prod.weight_regime!r} (rank {p_rank}) "
                                f"which does not cover consumer requirement {cons.required_weight_regime!r} (rank {r_rank})."
                            ),
                        }
                    )

            if cons.required_uniformity is not None:
                p_rank = _UNIFORMITY_ORDER.get(prod.uniformity, 0)
                r_rank = _UNIFORMITY_ORDER.get(cons.required_uniformity, 99)
                if p_rank < r_rank or p_rank == 0:
                    findings.append(
                        {
                            "producer": pid,
                            "consumer": cons.lemma_id,
                            "kind": "UNIFORMITY_WEAKENING_DRIFT",
                            "detail": (
                                f"{pid} delivers uniformity={prod.uniformity!r} which cannot silently upgrade "
                                f"to {cons.required_uniformity!r} (e.g., uniform lower bound != non-uniform C/poly)."
                            ),
                        }
                    )

            if (
                cons.required_quantifier_scope is not None
                and prod.quantifier_scope.strip() != cons.required_quantifier_scope.strip()
            ):
                findings.append(
                    {
                        "producer": pid,
                        "consumer": cons.lemma_id,
                        "kind": "QUANTIFIER_SCOPE_MISMATCH",
                        "detail": (
                            f"{pid} quantifier_scope={prod.quantifier_scope!r} != "
                            f"consumer required_quantifier_scope={cons.required_quantifier_scope!r}."
                        ),
                    }
                )

            z3_msg = _check_z3_seam(prod, cons)
            if z3_msg is not None:
                findings.append(
                    {
                        "producer": pid,
                        "consumer": cons.lemma_id,
                        "kind": "Z3_PRECONDITION_ENTAILMENT_FAILED",
                        "detail": z3_msg,
                    }
                )

    return findings


def _audit_barrier_evasion(
    barrier: BarrierEvasionSpec,
    lemma_ids: set[str],
) -> List[str]:
    reasons: List[str] = []
    target = barrier.target_separation.strip().upper()
    required = _SEPARATION_REQUIRED_BARRIERS.get(target, ("RELATIVIZATION", "NATURAL_PROOFS", "ALGEBRIZATION"))

    if "RELATIVIZATION" in required:
        if not barrier.non_relativizing_step_id or barrier.non_relativizing_step_id not in lemma_ids:
            reasons.append(
                f"RELATIVIZATION barrier unaccounted for {target}: `non_relativizing_step_id` must name a lemma in the proof DAG."
            )
        if not barrier.relativization_mechanism.strip():
            reasons.append(f"RELATIVIZATION barrier mechanism is empty for {target}.")

    if "NATURAL_PROOFS" in required:
        if not barrier.natural_proof_step_id or barrier.natural_proof_step_id not in lemma_ids:
            reasons.append(
                f"NATURAL_PROOFS barrier unaccounted for {target}: `natural_proof_step_id` must name a lemma in the proof DAG."
            )
        if not (barrier.evades_largeness or barrier.evades_constructivity):
            reasons.append(
                f"NATURAL_PROOFS barrier violation for {target}: must prove breach of largeness or constructivity "
                "(Razborov-Rudich)."
            )
        if not barrier.natural_proof_mechanism.strip():
            reasons.append(f"NATURAL_PROOFS evasion mechanism is empty for {target}.")

    if "ALGEBRIZATION" in required:
        if not barrier.non_algebrizing_step_id or barrier.non_algebrizing_step_id not in lemma_ids:
            reasons.append(
                f"ALGEBRIZATION barrier unaccounted for {target}: `non_algebrizing_step_id` must name a lemma in the proof DAG."
            )
        if not barrier.algebrization_mechanism.strip():
            reasons.append(f"ALGEBRIZATION evasion mechanism is empty for {target}.")

    return reasons


def _audit_asymptotic_scaling(scaling: AsymptoticScalingClaimSpec) -> List[Dict[str, Any]]:
    d_sym, n_sym, W_sym = sp.symbols("d n W", positive=True)
    ns = {
        "d": d_sym,
        "n": n_sym,
        "W": W_sym,
        "exp": sp.exp,
        "log": sp.log,
        "sqrt": sp.sqrt,
        "Integer": sp.Integer,
        "Rational": sp.Rational,
    }
    for expr_s in (scaling.hidden_constant_expr, scaling.savings_factor_expr):
        if "__" in expr_s or "import" in expr_s or "lambda" in expr_s:
            raise ValueError(f"Disallowed construct in scaling expression: {expr_s!r}")

    const_expr = parse_expr(
        scaling.hidden_constant_expr,
        local_dict=ns,
        global_dict={"__builtins__": {}},
        transformations=standard_transformations,
    )
    sav_expr = parse_expr(
        scaling.savings_factor_expr,
        local_dict=ns,
        global_dict={"__builtins__": {}},
        transformations=standard_transformations,
    )

    findings: List[Dict[str, Any]] = []
    # Check practical regimes (small/moderate n, increasing constant depth d):
    # if hidden constant C(d) overtakes claimed savings factor across every tested n at target depth -> flag
    for d_val in scaling.test_depths:
        dominated_all_n = True
        ratios: List[float] = []
        for n_val in scaling.test_n_values:
            subs = {d_sym: sp.Integer(d_val), n_sym: sp.Integer(n_val), W_sym: sp.Integer(n_val**2)}
            c_num = float(sp.N(const_expr.subs(subs), 30))
            s_num = float(sp.N(sav_expr.subs(subs), 30))
            ratio = c_num / max(s_num, 1e-30)
            ratios.append(ratio)
            if ratio < 1.0:
                dominated_all_n = False
        if dominated_all_n:
            findings.append(
                {
                    "kind": "ASYMPTOTIC_ILLUSION_AT_CROSSOVER",
                    "depth_d": d_val,
                    "tested_n": list(scaling.test_n_values),
                    "constant_to_savings_ratios": [round(r, 4) if r < 1e12 else float("inf") for r in ratios],
                    "detail": (
                        f"Hidden constant C(d={d_val})={scaling.hidden_constant_expr} dominates "
                        f"claimed savings {scaling.savings_factor_expr} across all tested n={list(scaling.test_n_values)}."
                    ),
                }
            )
    return findings


def stream_audit_transcript_records(
    records: Iterable[Dict[str, Any]],
) -> Dict[str, Any]:
    """Stream multi-model proof-log records in O(1) memory per event."""
    total_events = 0
    models: set[str] = set()
    refutations_by_lemma: Dict[str, int] = {}
    pending_unrefuted_counterexample: set[str] = set()
    forks_documented = 0
    ad_hoc_patches: List[Dict[str, Any]] = []
    llm_only_acceptances: List[Dict[str, Any]] = []
    hasher = hashlib.sha256()

    for idx, rec in enumerate(records):
        total_events += 1
        model = str(rec.get("model", "unknown"))
        models.add(model)
        ev_type = str(rec.get("event_type", "")).strip().upper()
        lemma_id = str(rec.get("lemma_id", ""))
        hasher.update(json.dumps(rec, sort_keys=True, default=str).encode("utf-8"))

        if ev_type in ("COUNTEREXAMPLE_FOUND", "REFUTED", "UNSAT"):
            refutations_by_lemma[lemma_id] = refutations_by_lemma.get(lemma_id, 0) + 1
            pending_unrefuted_counterexample.add(lemma_id)
        elif ev_type == "ROAD_NOT_TAKEN_RECORDED":
            forks_documented += 1
            pending_unrefuted_counterexample.discard(lemma_id)
        elif ev_type in ("LEMMA_REVISED", "AD_HOC_PREMISE_PATCH", "PREMISE_ADDED"):
            has_witness = bool(rec.get("obstruction_witness_sha256"))
            if lemma_id in pending_unrefuted_counterexample and not has_witness:
                ad_hoc_patches.append(
                    {
                        "event_index": idx,
                        "lemma_id": lemma_id,
                        "model": model,
                        "reason": "Lemma modified after counterexample/refutation without obstruction witness or closed search fork.",
                    }
                )
            elif has_witness:
                forks_documented += 1
                pending_unrefuted_counterexample.discard(lemma_id)
        elif ev_type in ("ACCEPT", "PROOF_ACCEPTED", "LGTM"):
            verifier = str(rec.get("verified_by", rec.get("oracle", ""))).strip().lower()
            if verifier not in ("lean4", "lean", "z3", "sympy", "formal_trust", "kernel"):
                llm_only_acceptances.append(
                    {
                        "event_index": idx,
                        "lemma_id": lemma_id,
                        "model": model,
                        "verified_by": verifier or "llm_self_report",
                    }
                )

    total_ref = sum(refutations_by_lemma.values())
    return {
        "total_events": total_events,
        "distinct_models": sorted(models),
        "total_refutations": total_ref,
        "forks_documented": forks_documented,
        "ad_hoc_patches_after_refutation": len(ad_hoc_patches),
        "ad_hoc_patch_details": ad_hoc_patches[:16],
        "llm_only_acceptances": len(llm_only_acceptances),
        "llm_only_acceptance_details": llm_only_acceptances[:16],
        "stream_digest_sha256": hasher.hexdigest(),
    }


def _stream_jsonl_file(path_str: str) -> Iterable[Dict[str, Any]]:
    p = Path(path_str)
    if not p.is_file():
        raise FileNotFoundError(f"Transcript JSONL file not found: {path_str}")
    with p.open("r", encoding="utf-8") as fh:
        for line_no, raw in enumerate(fh, start=1):
            clean = raw.strip()
            if not clean:
                continue
            obj = json.loads(clean)
            if not isinstance(obj, dict):
                raise ValueError(f"Transcript JSONL line {line_no} is not a JSON object.")
            yield obj


class ComplexitySeamAndBarrierAuditor:
    """Audits multi-lemma complexity proofs across quantifier seams, barriers, scaling, and streaming logs."""

    @staticmethod
    def audit(spec: ComplexityProofAuditSpec) -> ComplexityProofAuditReport:
        if not spec.audit_id.strip():
            raise ValueError("audit_id must be non-empty.")

        try:
            seam_findings = _audit_lemma_seams(spec.lemmas)
            lemma_ids = {lm.lemma_id for lm in spec.lemmas}
            barrier_findings = (
                _audit_barrier_evasion(spec.barrier_evasion, lemma_ids) if spec.barrier_evasion is not None else []
            )
            asymp_findings = (
                _audit_asymptotic_scaling(spec.asymptotic_scaling) if spec.asymptotic_scaling is not None else []
            )

            transcript_summary: Optional[Dict[str, Any]] = None
            if spec.transcript_jsonl_path is not None:
                transcript_summary = stream_audit_transcript_records(_stream_jsonl_file(spec.transcript_jsonl_path))
            elif spec.transcript_records:
                transcript_summary = stream_audit_transcript_records(spec.transcript_records)
        except Exception as exc:
            msg = f"Invalid complexity audit specification: {exc}"
            return ComplexityProofAuditReport(
                audit_id=spec.audit_id,
                claim_title=spec.claim_title,
                verdict=ComplexityAuditVerdict.REJECTED_INVALID_SPEC,
                passed=False,
                seam_findings=(),
                barrier_findings=(),
                asymptotic_findings=(),
                transcript_summary=None,
                blocking_reasons=(msg,),
                audit_seal=None,
                sha256_receipt=sha256_canonical({"audit_id": spec.audit_id, "err": msg}),
            )

        blocking: List[str] = []
        for sf in seam_findings:
            blocking.append(sf["detail"])
        blocking.extend(barrier_findings)
        for af in asymp_findings:
            blocking.append(af["detail"])

        transcript_failed = False
        if transcript_summary is not None:
            if spec.reject_on_ad_hoc_patches and transcript_summary["ad_hoc_patches_after_refutation"] > 0:
                transcript_failed = True
                blocking.append(
                    f"Transcript contains {transcript_summary['ad_hoc_patches_after_refutation']} ad-hoc premise patch(es) "
                    "immediately following counterexample refutation without documented obstruction witnesses."
                )
            if transcript_summary["llm_only_acceptances"] > 0:
                transcript_failed = True
                blocking.append(
                    f"Transcript contains {transcript_summary['llm_only_acceptances']} LLM-only acceptance(s) "
                    "without formal oracle (Lean4/Z3/SymPy) verification."
                )

        if seam_findings:
            verdict = ComplexityAuditVerdict.REJECTED_SEAM_QUANTIFIER_OR_REGIME_DRIFT
            passed = False
        elif barrier_findings:
            verdict = ComplexityAuditVerdict.REJECTED_BARRIER_EVASION_UNACCOUNTED
            passed = False
        elif asymp_findings:
            verdict = ComplexityAuditVerdict.REJECTED_ASYMPTOTIC_CROSSOVER_ILLUSION
            passed = False
        elif transcript_failed:
            verdict = ComplexityAuditVerdict.REJECTED_TRANSCRIPT_AD_HOC_PATCH_OR_UNVERIFIED
            passed = False
        else:
            verdict = ComplexityAuditVerdict.VERIFIED_SEAMS_AND_BARRIERS
            passed = True

        gen_id = (spec.generator_id or "complexity-proof-proposer").strip() or "complexity-proof-proposer"
        aud_id = (spec.auditor_id or "complexity-seam-and-barrier-gate").strip() or "complexity-seam-and-barrier-gate"
        evidence_sha = sha256_canonical(
            {
                "seams": seam_findings,
                "barriers": barrier_findings,
                "asymptotic": asymp_findings,
                "transcript": transcript_summary,
            }
        )
        if aud_id != gen_id:
            claim = MetricClaim(
                metric_name="complexity_seam_and_barrier_verified",
                value=1.0 if passed else 0.0,
                provenance=ProvenanceClass.INDEPENDENTLY_AUDITED,
                generator_id=gen_id,
                auditor_id=aud_id,
                auditor_role="VERIFIER_TOOL",
                evidence_sha256=evidence_sha,
            )
        else:
            claim = MetricClaim(
                metric_name="complexity_seam_and_barrier_verified",
                value=1.0 if passed else 0.0,
                provenance=ProvenanceClass.SELF_REPORTED,
                generator_id=gen_id,
            )
        seal_dict = AuditSeal.build(subject_id=spec.audit_id, claims=[claim]).to_dict()
        receipt_body = {
            "audit_id": spec.audit_id,
            "verdict": verdict.value,
            "blocking": blocking,
            "evidence_sha": evidence_sha,
        }
        return ComplexityProofAuditReport(
            audit_id=spec.audit_id,
            claim_title=spec.claim_title,
            verdict=verdict,
            passed=passed,
            seam_findings=tuple(seam_findings),
            barrier_findings=tuple(barrier_findings),
            asymptotic_findings=tuple(asymp_findings),
            transcript_summary=transcript_summary,
            blocking_reasons=tuple(blocking),
            audit_seal=seal_dict,
            sha256_receipt=sha256_canonical(receipt_body),
        )

    @staticmethod
    def audit_payload(payload: Dict[str, Any]) -> ComplexityProofAuditReport:
        return ComplexitySeamAndBarrierAuditor.audit(ComplexityProofAuditSpec.from_dict(payload))
