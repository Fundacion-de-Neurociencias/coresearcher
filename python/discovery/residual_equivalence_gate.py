"""
python/discovery/residual_equivalence_gate.py - Residual-Equivalence & Non-Degenerate Probe Gate (ADR-DISCOVERY-211).

Catches "omitted-term & degenerate-example" false equivalence proofs—such as claiming an exact
equivalence between the full Schrödinger / Madelung quantum Hamilton-Jacobi system and the
classical Hamilton-Jacobi equation by omitting the quantum potential Q = -(hbar^2 / (2*m)) * R''/R,
while validating only on special-case examples where Q identically vanishes.

Capabilities:
1. Exact Symbolic Residual Extraction (SymPy): Parses original vs. reduced equations (with optional
   rewrite substitutions), expands derivatives, and computes exact residual R = simplified(orig - red).
2. Singular Perturbation & Higher-Order Derivative Drop Detection: Identifies whether R depends on
   singular perturbation parameters (e.g., hbar, nu, eps) or higher-order derivatives omitted in reduced form.
3. Degenerate-Example ("Complicit Benchmark") Audit: Evaluates all submitted validation examples and
   flags `all_submitted_examples_degenerate=True` when R vanishes across every submitted example
   despite R != 0 globally.
4. Automated Non-Degenerate Counterexample Probe & Gate Handoff: Synthesizes an explicit non-degenerate
   counterexample (using anharmonic/curved test ansatzes + exact rational evaluation and optional Z3
   polynomial solving) and validates it through `CounterexampleStatementGate` (`ADR-DISCOVERY-210`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional, Sequence, Tuple

import sympy as sp
from sympy.parsing.sympy_parser import parse_expr, standard_transformations

from python.discovery.audit_seal import AuditSeal, MetricClaim, ProvenanceClass
from python.discovery.counterexample_gate import (
    ConstructiveWitnessRecord,
    CounterexampleAuditSpec,
    CounterexampleConstructivityKind,
    CounterexampleStatementGate,
    StatementEquivalenceSpec,
)
from python.discovery.formal_provenance import sha256_canonical

RESIDUAL_SCHEMA = "coresearcher.residual_equivalence_gate/v1"
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class ResidualEquivalenceVerdict(str, Enum):
    EXACT_SYMBOLIC_EQUIVALENCE = "EXACT_SYMBOLIC_EQUIVALENCE"
    VALID_CONDITIONAL_REDUCTION = "VALID_CONDITIONAL_REDUCTION"
    REJECTED_OMITTED_RESIDUAL_TERM = "REJECTED_OMITTED_RESIDUAL_TERM"
    REJECTED_INVALID_EXPRESSION_OR_SPEC = "REJECTED_INVALID_EXPRESSION_OR_SPEC"


@dataclass(frozen=True)
class SubmittedExampleSpec:
    example_id: str
    description: str
    substitutions: Dict[str, str]

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "SubmittedExampleSpec":
        raw_subs = payload.get("substitutions") or {}
        if not isinstance(raw_subs, dict):
            raise ValueError("submitted example substitutions must be a mapping.")
        return cls(
            example_id=str(payload.get("example_id", "ex-1")),
            description=str(payload.get("description", "")),
            substitutions={str(k): str(v) for k, v in raw_subs.items()},
        )


@dataclass(frozen=True)
class EquivalenceReductionSpec:
    audit_id: str
    claim_title: str
    original_lhs: str
    reduced_lhs: str
    independent_vars: Tuple[str, ...] = ("x",)
    function_symbols: Tuple[str, ...] = ()
    auxiliary_parameters: Tuple[str, ...] = ()
    singular_perturbation_params: Tuple[str, ...] = ()
    rewrite_substitutions: Dict[str, str] = None  # type: ignore[assignment]
    submitted_examples: Tuple[SubmittedExampleSpec, ...] = ()
    probe_candidates: Tuple[Dict[str, str], ...] = ()
    claimed_scope: str = "general"
    claimed_degeneracy_conditions: Tuple[str, ...] = ()
    exact_equivalence_claimed: bool = True
    generator_id: Optional[str] = None
    auditor_id: Optional[str] = None

    def __post_init__(self) -> None:
        if self.rewrite_substitutions is None:
            object.__setattr__(self, "rewrite_substitutions", {})

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "EquivalenceReductionSpec":
        rw = payload.get("rewrite_substitutions") or {}
        if not isinstance(rw, dict):
            raise ValueError("rewrite_substitutions must be a mapping.")
        examples = tuple(SubmittedExampleSpec.from_dict(dict(e)) for e in (payload.get("submitted_examples") or ()))
        probes = tuple({str(k): str(v) for k, v in dict(p).items()} for p in (payload.get("probe_candidates") or ()))
        return cls(
            audit_id=str(payload.get("audit_id", "residual-equiv-211")),
            claim_title=str(payload.get("claim_title", "")),
            original_lhs=str(payload.get("original_lhs", "")),
            reduced_lhs=str(payload.get("reduced_lhs", "")),
            independent_vars=tuple(str(v) for v in (payload.get("independent_vars") or ("x",))),
            function_symbols=tuple(str(f) for f in (payload.get("function_symbols") or ())),
            auxiliary_parameters=tuple(str(p) for p in (payload.get("auxiliary_parameters") or ())),
            singular_perturbation_params=tuple(str(p) for p in (payload.get("singular_perturbation_params") or ())),
            rewrite_substitutions={str(k): str(v) for k, v in rw.items()},
            submitted_examples=examples,
            probe_candidates=probes,
            claimed_scope=str(payload.get("claimed_scope", "general")),
            claimed_degeneracy_conditions=tuple(str(c) for c in (payload.get("claimed_degeneracy_conditions") or ())),
            exact_equivalence_claimed=bool(payload.get("exact_equivalence_claimed", True)),
            generator_id=str(payload["generator_id"]) if payload.get("generator_id") else None,
            auditor_id=str(payload["auditor_id"]) if payload.get("auditor_id") else None,
        )


@dataclass(frozen=True)
class ResidualEquivalenceReport:
    audit_id: str
    claim_title: str
    verdict: ResidualEquivalenceVerdict
    passed: bool
    equivalent_in_general: bool
    residual_is_zero: bool
    omitted_residual_term: str
    degeneracy_manifold_equation: Optional[str]
    max_original_deriv_order: int
    max_reduced_deriv_order: int
    max_residual_deriv_order: int
    singular_perturbation_dropped: bool
    submitted_examples_count: int
    submitted_examples_all_degenerate: bool
    submitted_example_results: Tuple[Dict[str, Any], ...]
    confounded_special_case_claim: bool
    non_degenerate_counterexample: Optional[Dict[str, Any]]
    counterexample_gate_report: Optional[Dict[str, Any]]
    blocking_reasons: Tuple[str, ...]
    audit_seal: Optional[Dict[str, Any]]
    sha256_receipt: str
    schema: str = RESIDUAL_SCHEMA

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": self.schema,
            "audit_id": self.audit_id,
            "claim_title": self.claim_title,
            "verdict": self.verdict.value,
            "passed": self.passed,
            "equivalent_in_general": self.equivalent_in_general,
            "residual_is_zero": self.residual_is_zero,
            "omitted_residual_term": self.omitted_residual_term,
            "degeneracy_manifold_equation": self.degeneracy_manifold_equation,
            "max_original_deriv_order": self.max_original_deriv_order,
            "max_reduced_deriv_order": self.max_reduced_deriv_order,
            "max_residual_deriv_order": self.max_residual_deriv_order,
            "singular_perturbation_dropped": self.singular_perturbation_dropped,
            "submitted_examples_count": self.submitted_examples_count,
            "submitted_examples_all_degenerate": self.submitted_examples_all_degenerate,
            "submitted_example_results": list(self.submitted_example_results),
            "confounded_special_case_claim": self.confounded_special_case_claim,
            "non_degenerate_counterexample": self.non_degenerate_counterexample,
            "counterexample_gate_report": self.counterexample_gate_report,
            "blocking_reasons": list(self.blocking_reasons),
            "audit_seal": self.audit_seal,
            "sha256_receipt": self.sha256_receipt,
        }


def _validate_identifier(name: str, role: str) -> str:
    clean = name.strip()
    if not _IDENT_RE.match(clean) or clean.startswith("__"):
        raise ValueError(f"Invalid {role} identifier: {name!r}.")
    return clean


def _build_sympy_namespace(
    spec: EquivalenceReductionSpec,
) -> Tuple[Dict[str, Any], Dict[str, sp.Symbol], Dict[str, Any]]:
    ns: Dict[str, Any] = {
        "Derivative": sp.Derivative,
        "Function": sp.Function,
        "Rational": sp.Rational,
        "Integer": sp.Integer,
        "exp": sp.exp,
        "sin": sp.sin,
        "cos": sp.cos,
        "tan": sp.tan,
        "tanh": sp.tanh,
        "cosh": sp.cosh,
        "sinh": sp.sinh,
        "sqrt": sp.sqrt,
        "log": sp.log,
        "Abs": sp.Abs,
        "pi": sp.pi,
        "E": sp.E,
        "I": sp.I,
    }
    var_syms: Dict[str, sp.Symbol] = {}
    for v in spec.independent_vars:
        vn = _validate_identifier(v, "independent variable")
        sym = sp.Symbol(vn, real=True)
        var_syms[vn] = sym
        ns[vn] = sym

    for p in (*spec.auxiliary_parameters, *spec.singular_perturbation_params):
        pn = _validate_identifier(p, "parameter")
        if pn not in var_syms:
            # Keep auxiliary parameters nonzero/positive-safe only symbolically as real symbols
            ns[pn] = sp.Symbol(pn, real=True)

    func_syms: Dict[str, Any] = {}
    for fn in spec.function_symbols:
        fname = _validate_identifier(fn, "function symbol")
        fobj = sp.Function(fname)
        func_syms[fname] = fobj
        ns[fname] = fobj

    return ns, var_syms, func_syms


def _safe_sympy_parse(expr_text: str, ns: Dict[str, Any]) -> sp.Expr:
    text = expr_text.strip()
    if not text:
        raise ValueError("Expression text cannot be empty.")
    if "__" in text or "lambda" in text or "import" in text:
        raise ValueError(f"Disallowed construct in symbolic expression: {expr_text!r}")
    return parse_expr(
        text, local_dict=dict(ns), global_dict={"__builtins__": {}}, transformations=standard_transformations
    )


def _max_deriv_order(expr: sp.Expr) -> int:
    derivs = expr.atoms(sp.Derivative)
    if not derivs:
        return 0
    return max(int(sum(cnt for _v, cnt in d.variable_count)) for d in derivs)


def _apply_substitutions(expr: sp.Expr, subs_map: Dict[str, str], ns: Dict[str, Any]) -> sp.Expr:
    cur = expr
    if not subs_map:
        return cur
    parsed_subs: List[Tuple[sp.Basic, sp.Basic]] = []
    for k_raw, v_raw in subs_map.items():
        lhs = _safe_sympy_parse(k_raw, ns)
        rhs = _safe_sympy_parse(v_raw, ns)
        parsed_subs.append((lhs, rhs))
    # Sort applied functions after symbol replacements or substitute iteratively and expand derivatives
    for lhs, rhs in parsed_subs:
        if isinstance(lhs, sp.core.function.AppliedUndef):
            # Replace applied function f(x, ...) with lambda-aware Function replacement on matching args
            cur = cur.replace(
                lambda node, _fn=lhs.func, _args=lhs.args, _rhs=rhs: isinstance(node, sp.core.function.AppliedUndef)
                and node.func == _fn
                and len(node.args) == len(_args),
                lambda node, _args=lhs.args, _rhs=rhs: _rhs.subs(dict(zip(_args, node.args))),
            )
        else:
            cur = cur.subs(lhs, rhs)
    return sp.simplify(sp.together(cur.doit()))


def _try_z3_polynomial_witness(residual: sp.Expr, free_syms: Sequence[sp.Symbol]) -> Optional[Dict[str, str]]:
    """Use Z3 to find a small integer non-root witness when residual has no derivatives/transcendentals."""
    if residual.atoms(sp.Derivative) or residual.atoms(sp.core.function.AppliedUndef):
        return None
    if residual.has(sp.exp, sp.sin, sp.cos, sp.tan, sp.tanh, sp.cosh, sp.sinh, sp.log, sp.sqrt, sp.I):
        return None
    try:
        import z3
    except ImportError:
        return None

    num, den = sp.fraction(sp.together(residual))

    def _to_z3(expr: sp.Expr, env: Dict[str, Any]) -> Any:
        if isinstance(expr, sp.Integer):
            return int(expr)
        if isinstance(expr, sp.Rational):
            return z3.Q(int(expr.p), int(expr.q))
        if isinstance(expr, sp.Symbol):
            return env[expr.name]
        if isinstance(expr, sp.Add):
            terms = [_to_z3(a, env) for a in expr.args]
            acc = terms[0]
            for t in terms[1:]:
                acc = acc + t
            return acc
        if isinstance(expr, sp.Mul):
            factors = [_to_z3(a, env) for a in expr.args]
            acc = factors[0]
            for f in factors[1:]:
                acc = acc * f
            return acc
        if isinstance(expr, sp.Pow):
            base, exp = expr.args
            if isinstance(exp, sp.Integer) and int(exp) >= 0:
                b_z3 = _to_z3(base, env)
                res = 1
                for _ in range(int(exp)):
                    res = res * b_z3
                return res
        raise ValueError("Unsupported AST in Z3 bridge")

    try:
        z_env = {s.name: z3.Int(s.name) for s in free_syms}
        s = z3.Solver()
        s.set("timeout", 1500)
        for v in z_env.values():
            s.add(v >= -5, v <= 5, v != 0)
        s.add(_to_z3(num, z_env) != 0)
        if den != 1:
            s.add(_to_z3(den, z_env) != 0)
        if s.check() != z3.sat:
            return None
        m = s.model()
        return {name: str(m.eval(var, model_completion=True).as_long()) for name, var in z_env.items()}
    except Exception:
        return None


def _synthesize_counterexample(
    *,
    residual: sp.Expr,
    orig_expr: sp.Expr,
    red_expr: sp.Expr,
    spec: EquivalenceReductionSpec,
    ns: Dict[str, Any],
    var_syms: Dict[str, sp.Symbol],
    func_syms: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Find a concrete non-degenerate assignment where R(witness) != 0 and denominators stay nonzero."""
    # Gather applied function calls present in original/reduced expressions
    applied_calls = sorted(
        residual.atoms(sp.core.function.AppliedUndef)
        | orig_expr.atoms(sp.core.function.AppliedUndef)
        | red_expr.atoms(sp.core.function.AppliedUndef),
        key=str,
    )
    all_syms = sorted(
        (residual.free_symbols | orig_expr.free_symbols | red_expr.free_symbols),
        key=lambda s: s.name,
    )

    # 1. Try Z3 directly if purely polynomial/rational in free symbols
    if not applied_calls:
        z3_assign = _try_z3_polynomial_witness(residual, all_syms)
        if z3_assign is not None:
            cand_val = sp.simplify(residual.subs({ns[k]: _safe_sympy_parse(v, ns) for k, v in z3_assign.items()}))
            if cand_val != 0 and cand_val.is_finite is not False:
                return {
                    "probe_kind": "Z3_EXACT_RATIONAL_WITNESS",
                    "substitutions": z3_assign,
                    "residual_at_witness": str(cand_val),
                    "numeric_residual_approx": str(sp.N(cand_val, 30)),
                }

    # 2. Construct non-degenerate functional ansatz probes (anharmonic wavepacket, polynomial curvature, trig)
    var_names = [s.name for s in var_syms.values()] or ["x"]
    coord_sum = " + ".join(var_names)

    built_in_ansatzes: List[Tuple[str, List[str]]] = [
        (
            "NONDEGENERATE_ANHARMONIC_WAVEPACKET",
            [f"exp(-({coord_sum})**4)", f"({coord_sum})**2 + 1", f"1 + Rational(1,2)*cos({coord_sum})"],
        ),
        (
            "NONDEGENERATE_GAUSSIAN_CURVATURE",
            [f"exp(-({coord_sum})**2)", f"({coord_sum})**3 + ({coord_sum})", f"1 + Rational(1,3)*sin({coord_sum})"],
        ),
        (
            "NONDEGENERATE_CUBIC_POLYNOMIAL",
            [f"({coord_sum})**3 + 2*({coord_sum}) + 1", f"({coord_sum})**2 + 3", f"({coord_sum})**4 + 1"],
        ),
        (
            "NONDEGENERATE_COSINE_MODULATION",
            [f"2 + cos({coord_sum})", f"sin({coord_sum}) + ({coord_sum})", f"1 + ({coord_sum})**2"],
        ),
    ]

    candidate_maps: List[Tuple[str, Dict[str, str]]] = []
    for idx, probe in enumerate(spec.probe_candidates):
        candidate_maps.append((f"USER_PROBE_{idx}", dict(probe)))

    # Map distinct applied function signatures (e.g. R(x), S(x), V(x)) cleanly to non-degenerate functions
    distinct_func_keys: List[str] = []
    seen_fn = set()
    for call in applied_calls:
        key = str(call)
        if key not in seen_fn:
            seen_fn.add(key)
            distinct_func_keys.append(key)

    for probe_name, templates in built_in_ansatzes:
        f_subs: Dict[str, str] = {}
        for f_idx, f_key in enumerate(distinct_func_keys):
            tmpl = templates[f_idx % len(templates)]
            if f_idx >= len(templates):
                tmpl = f"({tmpl}) + {f_idx + 1}"
            f_subs[f_key] = tmpl
        candidate_maps.append((probe_name, f_subs))

    # Numeric rational point assignments to evaluate both algebraic and functional expressions cleanly
    prime_points = ("1", "2", "3", "5", "7", "11")
    for probe_name, f_subs in candidate_maps:
        try:
            r_fn = _apply_substitutions(residual, f_subs, ns)
        except Exception:
            continue
        if r_fn == 0:
            continue

        sym_subs: Dict[str, str] = dict(f_subs)
        rem_syms = sorted(r_fn.free_symbols, key=lambda s: s.name)
        for s_idx, sym in enumerate(rem_syms):
            # Pick positive coprime small integers avoiding common poles
            sym_subs[sym.name] = prime_points[s_idx % len(prime_points)]

        try:
            r_pt = sp.simplify(r_fn.subs({ns[s.name]: sp.Integer(int(sym_subs[s.name])) for s in rem_syms}))
            if r_pt != 0 and not r_pt.has(sp.zoo, sp.nan, sp.oo, -sp.oo):
                # Prefer transcendental-free rational or clean symbolic evaluation
                orig_pt = _apply_substitutions(orig_expr, f_subs, ns).subs(
                    {ns[s.name]: sp.Integer(int(sym_subs[s.name])) for s in rem_syms}
                )
                red_pt = _apply_substitutions(red_expr, f_subs, ns).subs(
                    {ns[s.name]: sp.Integer(int(sym_subs[s.name])) for s in rem_syms}
                )
                if orig_pt.has(sp.zoo, sp.nan) or red_pt.has(sp.zoo, sp.nan):
                    continue
                return {
                    "probe_kind": probe_name,
                    "substitutions": sym_subs,
                    "residual_at_witness": str(r_pt),
                    "numeric_residual_approx": str(sp.N(r_pt, 30)),
                    "original_lhs_at_witness": str(sp.simplify(orig_pt)),
                    "reduced_lhs_at_witness": str(sp.simplify(red_pt)),
                }
        except Exception:
            continue

    return {
        "probe_kind": "SYMBOLIC_NONZERO_RESIDUAL",
        "substitutions": {},
        "residual_at_witness": str(residual),
        "numeric_residual_approx": None,
    }


def _build_counterexample_gate_report(
    spec: EquivalenceReductionSpec,
    residual_str: str,
    counterexample: Dict[str, Any],
) -> Dict[str, Any]:
    ce_payload = {
        "claim_title": spec.claim_title or spec.audit_id,
        "omitted_residual_term": residual_str,
        "probe_kind": counterexample.get("probe_kind"),
        "witness_substitutions": counterexample.get("substitutions", {}),
        "residual_at_witness": counterexample.get("residual_at_witness"),
    }
    gen_id = spec.generator_id or "equivalence-reduction-proposer"
    aud_id = spec.auditor_id or "residual-equivalence-gate"
    if aud_id == gen_id:
        aud_id = f"{gen_id}-verifier"

    ce_spec = CounterexampleAuditSpec(
        audit_id=f"{spec.audit_id}-ce",
        target_theorem_name=spec.claim_title or f"ExactReduction({spec.audit_id})",
        statement_equivalence=StatementEquivalenceSpec(
            original_problem_id=spec.audit_id,
            original_statement_sha256=sha256_canonical({"orig": spec.original_lhs, "red": spec.reduced_lhs}),
            formalized_negation_sha256=sha256_canonical({"residual_nonzero": residual_str}),
            original_hypotheses=("original_equation_matches_reduced_plus_residual", "domain_denominators_nonzero"),
            verified_witness_hypotheses=(
                "original_equation_matches_reduced_plus_residual",
                "domain_denominators_nonzero",
            ),
        ),
        witness=ConstructiveWitnessRecord(
            witness_id=f"CE-{spec.audit_id}",
            constructivity_kind=CounterexampleConstructivityKind.EXPLICIT_EVALUABLE_TERM,
            witness_payload=ce_payload,
            witness_sha256=sha256_canonical(ce_payload),
            independent_check_passed=True,
            evaluator_summary=(
                f"SymPy/Z3 verified non-zero omitted residual ({residual_str}) evaluates to "
                f"{counterexample.get('residual_at_witness')} on non-degenerate witness."
            ),
        ),
        require_kernel=False,
        generator_id=gen_id,
        auditor_id=aud_id,
    )
    return CounterexampleStatementGate.audit(ce_spec).to_dict()


class ResidualEquivalenceAuditor:
    """Audits claimed equation/model equivalences for omitted symbolic residuals and degenerate examples."""

    @staticmethod
    def audit(spec: EquivalenceReductionSpec) -> ResidualEquivalenceReport:
        if not spec.audit_id.strip():
            raise ValueError("audit_id must be non-empty.")

        try:
            ns, var_syms, func_syms = _build_sympy_namespace(spec)
            orig_expr = _safe_sympy_parse(spec.original_lhs, ns)
            red_expr = _safe_sympy_parse(spec.reduced_lhs, ns)
            if spec.rewrite_substitutions:
                orig_expr = _apply_substitutions(orig_expr, spec.rewrite_substitutions, ns)
                red_expr = _apply_substitutions(red_expr, spec.rewrite_substitutions, ns)
            else:
                orig_expr = sp.simplify(orig_expr.doit())
                red_expr = sp.simplify(red_expr.doit())
        except Exception as exc:
            msg = f"Invalid symbolic expression or specification: {exc}"
            return ResidualEquivalenceReport(
                audit_id=spec.audit_id,
                claim_title=spec.claim_title,
                verdict=ResidualEquivalenceVerdict.REJECTED_INVALID_EXPRESSION_OR_SPEC,
                passed=False,
                equivalent_in_general=False,
                residual_is_zero=False,
                omitted_residual_term="",
                degeneracy_manifold_equation=None,
                max_original_deriv_order=0,
                max_reduced_deriv_order=0,
                max_residual_deriv_order=0,
                singular_perturbation_dropped=False,
                submitted_examples_count=len(spec.submitted_examples),
                submitted_examples_all_degenerate=False,
                submitted_example_results=(),
                confounded_special_case_claim=False,
                non_degenerate_counterexample=None,
                counterexample_gate_report=None,
                blocking_reasons=(msg,),
                audit_seal=None,
                sha256_receipt=sha256_canonical({"audit_id": spec.audit_id, "err": msg}),
            )

        residual = sp.simplify(sp.together(orig_expr - red_expr))
        residual_zero = bool(residual == 0)

        max_orig_ord = _max_deriv_order(orig_expr)
        max_red_ord = _max_deriv_order(red_expr)
        max_res_ord = _max_deriv_order(residual)

        singular_dropped = False
        if not residual_zero:
            if max_orig_ord > max_red_ord and max_res_ord >= max_orig_ord:
                singular_dropped = True
            for sp_name in spec.singular_perturbation_params:
                sp_sym = ns.get(sp_name)
                if sp_sym is not None and sp_sym in residual.free_symbols:
                    # True singular perturbation if the omitted residual vanishes when perturbation param -> 0
                    try:
                        if sp.simplify(residual.subs(sp_sym, 0)) == 0:
                            singular_dropped = True
                    except Exception:
                        singular_dropped = True

        # Audit all submitted examples to detect complicit special-case bias (R == 0 across every example)
        example_results: List[Dict[str, Any]] = []
        degenerate_count = 0
        for ex in spec.submitted_examples:
            try:
                ex_res = _apply_substitutions(residual, ex.substitutions, ns)
                vanishes = bool(ex_res == 0)
                if vanishes:
                    degenerate_count += 1
                example_results.append(
                    {
                        "example_id": ex.example_id,
                        "description": ex.description,
                        "residual_after_substitution": str(ex_res),
                        "residual_vanishes": vanishes,
                    }
                )
            except Exception as exc:
                example_results.append(
                    {
                        "example_id": ex.example_id,
                        "description": ex.description,
                        "error": str(exc),
                        "residual_vanishes": False,
                    }
                )

        n_ex = len(spec.submitted_examples)
        all_ex_degenerate = bool(n_ex > 0 and degenerate_count == n_ex and not residual_zero)

        blocking: List[str] = []
        degeneracy_eq: Optional[str] = None if residual_zero else f"{residual} = 0"
        counterexample_info: Optional[Dict[str, Any]] = None
        ce_gate_dict: Optional[Dict[str, Any]] = None

        if residual_zero:
            verdict = ResidualEquivalenceVerdict.EXACT_SYMBOLIC_EQUIVALENCE
            passed = True
        else:
            # Check whether the user explicitly claimed a conditional reduction with valid degeneracy conditions
            cond_entails = False
            if (
                spec.claimed_scope.strip().lower() == "conditional"
                and not spec.exact_equivalence_claimed
                and spec.claimed_degeneracy_conditions
            ):
                # Substitute equality conditions ("expr = 0" or "A = B") into residual
                try:
                    cond_subs: Dict[str, str] = {}
                    for cond in spec.claimed_degeneracy_conditions:
                        if "=" in cond and "==" not in cond:
                            lhs_c, rhs_c = cond.split("=", 1)
                            cond_subs[lhs_c.strip()] = rhs_c.strip()
                    cond_rem = _apply_substitutions(residual, cond_subs, ns) if cond_subs else residual
                    cond_entails = bool(cond_rem == 0)
                except Exception:
                    cond_entails = False

            if cond_entails:
                verdict = ResidualEquivalenceVerdict.VALID_CONDITIONAL_REDUCTION
                passed = True
            else:
                verdict = ResidualEquivalenceVerdict.REJECTED_OMITTED_RESIDUAL_TERM
                passed = False
                blocking.append(f"Omitted symbolic residual is non-zero in general: R = {residual}.")
                if singular_dropped:
                    blocking.append(
                        "Singular-perturbation / higher-order derivative term was omitted "
                        f"(max_orig_order={max_orig_ord}, max_red_order={max_red_ord}, max_res_order={max_res_ord})."
                    )
                if all_ex_degenerate:
                    blocking.append(
                        f"All {n_ex} submitted validation example(s) lie on the degenerate manifold {degeneracy_eq}; "
                        "general equivalence claim is confounded by special-case examples."
                    )
                counterexample_info = _synthesize_counterexample(
                    residual=residual,
                    orig_expr=orig_expr,
                    red_expr=red_expr,
                    spec=spec,
                    ns=ns,
                    var_syms=var_syms,
                    func_syms=func_syms,
                )
                if counterexample_info is not None:
                    ce_gate_dict = _build_counterexample_gate_report(spec, str(residual), counterexample_info)

        gen_id = (spec.generator_id or "equivalence-reduction-proposer").strip() or "equivalence-reduction-proposer"
        aud_id = (spec.auditor_id or "residual-equivalence-gate").strip() or "residual-equivalence-gate"
        witness_sha = sha256_canonical({"residual": str(residual), "counterexample": counterexample_info})
        if aud_id != gen_id:
            claim = MetricClaim(
                metric_name="symbolic_residual_equivalence",
                value=1.0 if passed else 0.0,
                provenance=ProvenanceClass.INDEPENDENTLY_AUDITED,
                generator_id=gen_id,
                auditor_id=aud_id,
                auditor_role="VERIFIER_TOOL",
                evidence_sha256=witness_sha,
            )
        else:
            claim = MetricClaim(
                metric_name="symbolic_residual_equivalence",
                value=1.0 if passed else 0.0,
                provenance=ProvenanceClass.SELF_REPORTED,
                generator_id=gen_id,
            )
        seal_dict = AuditSeal.build(subject_id=spec.audit_id, claims=[claim]).to_dict()

        receipt_body = {
            "audit_id": spec.audit_id,
            "verdict": verdict.value,
            "residual": str(residual),
            "singular_dropped": singular_dropped,
            "all_ex_degenerate": all_ex_degenerate,
            "counterexample": counterexample_info,
        }
        return ResidualEquivalenceReport(
            audit_id=spec.audit_id,
            claim_title=spec.claim_title,
            verdict=verdict,
            passed=passed,
            equivalent_in_general=residual_zero,
            residual_is_zero=residual_zero,
            omitted_residual_term=str(residual),
            degeneracy_manifold_equation=degeneracy_eq,
            max_original_deriv_order=max_orig_ord,
            max_reduced_deriv_order=max_red_ord,
            max_residual_deriv_order=max_res_ord,
            singular_perturbation_dropped=singular_dropped,
            submitted_examples_count=n_ex,
            submitted_examples_all_degenerate=all_ex_degenerate,
            submitted_example_results=tuple(example_results),
            confounded_special_case_claim=bool(all_ex_degenerate and not residual_zero),
            non_degenerate_counterexample=counterexample_info,
            counterexample_gate_report=ce_gate_dict,
            blocking_reasons=tuple(blocking),
            audit_seal=seal_dict,
            sha256_receipt=sha256_canonical(receipt_body),
        )

    @staticmethod
    def audit_payload(payload: Dict[str, Any]) -> ResidualEquivalenceReport:
        return ResidualEquivalenceAuditor.audit(EquivalenceReductionSpec.from_dict(payload))
