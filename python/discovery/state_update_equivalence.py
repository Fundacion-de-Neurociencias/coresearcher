"""
python/discovery/state_update_equivalence.py - Differential & State-Update Completeness Gate (ADR-DISCOVERY-212).

Inspired by the Uni-Dock-Rattle experiment (Hang Zheng et al.): when refactoring numerical or
scientific kernels for speed, checking only pure return values is insufficient—an optimization
can return exact intermediate derivatives while silently omitting one contribution when mutating
an output buffer or state accumulator (e.g. an atom's gradient update).

This module performs static Python AST-to-SymPy symbolic execution over a reference scientific
routine and a refactored candidate routine (plus optional single-routine completeness auditing):
1. Return-Value Equivalence: verifies every return slot/dict key symbolically satisfies
   `simplify(ref_ret - cand_ret) == 0`.
2. State-Mutation Boundary Equivalence: tracks all assignments and augmented mutations
   (`+=`, `-=`, `*=`, `/=`) to declared state targets (subscripts like `state["grad"]`,
   attributes like `atom.fx`, or mutated accumulator objects), catching
   `REJECTED_RETURN_MATCH_STATE_MISMATCH` whenever returns match but state updates diverge.
3. Unconsumed Computed-Term Detection: traces dataflow backward from mutated state targets and
   return values to flag computed derivatives/terms (`unconsumed_intermediates`) silently dropped
   before state update or return.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

import sympy as sp

from python.discovery.audit_seal import AuditSeal, MetricClaim, ProvenanceClass
from python.discovery.formal_provenance import sha256_canonical

STATE_EQUIV_SCHEMA = "coresearcher.state_update_equivalence/v1"


class StateEquivalenceVerdict(str, Enum):
    EQUIVALENT_RETURN_AND_STATE_UPDATES = "EQUIVALENT_RETURN_AND_STATE_UPDATES"
    REJECTED_RETURN_MATCH_STATE_MISMATCH = "REJECTED_RETURN_MATCH_STATE_MISMATCH"
    REJECTED_RETURN_MISMATCH = "REJECTED_RETURN_MISMATCH"
    REJECTED_MISSING_OR_EXTRA_STATE_TARGET = "REJECTED_MISSING_OR_EXTRA_STATE_TARGET"
    REJECTED_UNCONSUMED_COMPUTED_TERM = "REJECTED_UNCONSUMED_COMPUTED_TERM"
    REJECTED_UNSUPPORTED_OR_INVALID_AST = "REJECTED_UNSUPPORTED_OR_INVALID_AST"


@dataclass(frozen=True)
class StateUpdateEquivalenceSpec:
    audit_id: str
    claim_title: str
    reference_code: str
    candidate_code: str
    state_targets: Tuple[str, ...] = ()
    strict_unconsumed_intermediates: bool = True
    generator_id: Optional[str] = None
    auditor_id: Optional[str] = None

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "StateUpdateEquivalenceSpec":
        return cls(
            audit_id=str(payload.get("audit_id", "state-equiv-212")),
            claim_title=str(payload.get("claim_title", "")),
            reference_code=str(payload.get("reference_code", "")),
            candidate_code=str(payload.get("candidate_code", "")),
            state_targets=tuple(str(t) for t in (payload.get("state_targets") or ())),
            strict_unconsumed_intermediates=bool(payload.get("strict_unconsumed_intermediates", True)),
            generator_id=str(payload["generator_id"]) if payload.get("generator_id") else None,
            auditor_id=str(payload["auditor_id"]) if payload.get("auditor_id") else None,
        )


@dataclass(frozen=True)
class StateUpdateEquivalenceReport:
    audit_id: str
    claim_title: str
    verdict: StateEquivalenceVerdict
    passed: bool
    return_equivalent: bool
    state_updates_equivalent: bool
    return_matches_but_state_diverges: bool
    checked_state_targets: Tuple[str, ...]
    missing_state_targets: Tuple[str, ...]
    extra_state_targets: Tuple[str, ...]
    return_deltas: Dict[str, str]
    state_deltas: Dict[str, str]
    unconsumed_reference_terms: Tuple[str, ...]
    unconsumed_candidate_terms: Tuple[str, ...]
    reference_effects: Dict[str, Any]
    candidate_effects: Dict[str, Any]
    blocking_reasons: Tuple[str, ...]
    audit_seal: Optional[Dict[str, Any]]
    sha256_receipt: str
    schema: str = STATE_EQUIV_SCHEMA

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": self.schema,
            "audit_id": self.audit_id,
            "claim_title": self.claim_title,
            "verdict": self.verdict.value,
            "passed": self.passed,
            "return_equivalent": self.return_equivalent,
            "state_updates_equivalent": self.state_updates_equivalent,
            "return_matches_but_state_diverges": self.return_matches_but_state_diverges,
            "checked_state_targets": list(self.checked_state_targets),
            "missing_state_targets": list(self.missing_state_targets),
            "extra_state_targets": list(self.extra_state_targets),
            "return_deltas": dict(self.return_deltas),
            "state_deltas": dict(self.state_deltas),
            "unconsumed_reference_terms": list(self.unconsumed_reference_terms),
            "unconsumed_candidate_terms": list(self.unconsumed_candidate_terms),
            "reference_effects": dict(self.reference_effects),
            "candidate_effects": dict(self.candidate_effects),
            "blocking_reasons": list(self.blocking_reasons),
            "audit_seal": self.audit_seal,
            "sha256_receipt": self.sha256_receipt,
        }


_SAFE_SYMPY_FUNCS: Dict[str, Any] = {
    "exp": sp.exp,
    "sin": sp.sin,
    "cos": sp.cos,
    "tan": sp.tan,
    "tanh": sp.tanh,
    "cosh": sp.cosh,
    "sinh": sp.sinh,
    "sqrt": sp.sqrt,
    "log": sp.log,
    "abs": sp.Abs,
    "Abs": sp.Abs,
}


def _target_key(node: ast.AST, env: Dict[str, sp.Expr]) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_target_key(node.value, env)}.{node.attr}"
    if isinstance(node, ast.Subscript):
        base = _target_key(node.value, env)
        idx = node.slice
        if isinstance(idx, ast.Constant):
            return f"{base}[{idx.value!r}]"
        if isinstance(idx, ast.Name) and idx.id in env and isinstance(env[idx.id], (sp.Integer, sp.Number)):
            return f"{base}[{int(env[idx.id])}]"
        return f"{base}[{ast.unparse(idx)}]"
    raise ValueError(f"Unsupported assignment target AST: {ast.dump(node)}")


def _sanitized_state_symbol(key: str) -> sp.Symbol:
    safe = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in key)
    return sp.Symbol(f"init__{safe}", real=True)


def _eval_ast_sympy(
    node: ast.AST,
    env: Dict[str, sp.Expr],
    state_effects: Dict[str, sp.Expr],
) -> Any:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool):
            return sp.Integer(1 if node.value else 0)
        if isinstance(node.value, int):
            return sp.Integer(node.value)
        if isinstance(node.value, float):
            return sp.nsimplify(node.value, rational=True)
        raise ValueError(f"Unsupported constant type in symbolic kernel: {type(node.value).__name__}")
    if isinstance(node, ast.Name):
        if node.id in env:
            return env[node.id]
        return sp.Symbol(node.id, real=True)
    if isinstance(node, (ast.Subscript, ast.Attribute)):
        key = _target_key(node, env)
        if key in state_effects:
            return state_effects[key]
        return _sanitized_state_symbol(key)
    if isinstance(node, ast.UnaryOp):
        val = _eval_ast_sympy(node.operand, env, state_effects)
        if isinstance(node.op, ast.UAdd):
            return val
        if isinstance(node.op, ast.USub):
            return -val
        raise ValueError(f"Unsupported unary op: {type(node.op).__name__}")
    if isinstance(node, ast.BinOp):
        lt = _eval_ast_sympy(node.left, env, state_effects)
        rt = _eval_ast_sympy(node.right, env, state_effects)
        if isinstance(node.op, ast.Add):
            return lt + rt
        if isinstance(node.op, ast.Sub):
            return lt - rt
        if isinstance(node.op, ast.Mult):
            return lt * rt
        if isinstance(node.op, ast.Div):
            return lt / rt
        if isinstance(node.op, ast.Pow):
            return lt**rt
        raise ValueError(f"Unsupported binary op: {type(node.op).__name__}")
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id in _SAFE_SYMPY_FUNCS and len(node.args) == 1:
            return _SAFE_SYMPY_FUNCS[node.func.id](_eval_ast_sympy(node.args[0], env, state_effects))
        if isinstance(node.func, ast.Attribute) and node.func.attr in _SAFE_SYMPY_FUNCS and len(node.args) == 1:
            return _SAFE_SYMPY_FUNCS[node.func.attr](_eval_ast_sympy(node.args[0], env, state_effects))
        raise ValueError(f"Unsupported function call in symbolic kernel: {ast.unparse(node)}")
    if isinstance(node, (ast.Tuple, ast.List)):
        return tuple(_eval_ast_sympy(elt, env, state_effects) for elt in node.elts)
    if isinstance(node, ast.Dict):
        out: Dict[str, Any] = {}
        for k, v in zip(node.keys, node.values):
            if k is None or not isinstance(k, ast.Constant):
                raise ValueError("Returned dict keys must be string/integer constants.")
            out[str(k.value)] = _eval_ast_sympy(v, env, state_effects)
        return out
    raise ValueError(f"Unsupported AST node: {type(node).__name__}")


def _collect_local_names(node: ast.AST) -> Set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _extract_symbolic_effects(code: str) -> Dict[str, Any]:
    mod = ast.parse(code)
    fn_defs = [n for n in mod.body if isinstance(n, ast.FunctionDef)]
    if len(fn_defs) != 1:
        raise ValueError("Code snippet must contain exactly one top-level Python function definition.")
    fn = fn_defs[0]

    env: Dict[str, sp.Expr] = {}
    for arg in fn.args.args:
        env[arg.arg] = sp.Symbol(arg.arg, real=True)

    state_effects: Dict[str, sp.Expr] = {}
    mutated_keys: List[str] = []
    # Dataflow graph: local variable -> set of local/input names read when defining it
    local_deps: Dict[str, Set[str]] = {}
    local_defs_order: List[str] = []
    sink_reads: Set[str] = set()
    return_val: Any = None
    has_return = False

    def _apply_aug(lhs: sp.Expr, op: ast.operator, rhs: sp.Expr) -> sp.Expr:
        if isinstance(op, ast.Add):
            return lhs + rhs
        if isinstance(op, ast.Sub):
            return lhs - rhs
        if isinstance(op, ast.Mult):
            return lhs * rhs
        if isinstance(op, ast.Div):
            return lhs / rhs
        raise ValueError(f"Unsupported augmented assignment op: {type(op).__name__}")

    def _exec_stmts(stmts: Sequence[ast.stmt]) -> None:
        nonlocal return_val, has_return
        for stmt in stmts:
            if (
                isinstance(stmt, ast.Expr)
                and isinstance(stmt.value, ast.Constant)
                and isinstance(stmt.value.value, str)
            ):
                continue  # docstring
            if isinstance(stmt, ast.Assign):
                if len(stmt.targets) != 1:
                    raise ValueError("Chained assignments are not supported.")
                tgt = stmt.targets[0]
                rhs_val = _eval_ast_sympy(stmt.value, env, state_effects)
                reads = _collect_local_names(stmt.value)
                if isinstance(tgt, ast.Name):
                    env[tgt.id] = rhs_val
                    local_deps[tgt.id] = set(reads)
                    if tgt.id not in local_defs_order:
                        local_defs_order.append(tgt.id)
                elif isinstance(tgt, (ast.Subscript, ast.Attribute)):
                    key = _target_key(tgt, env)
                    state_effects[key] = sp.simplify(rhs_val)
                    if key not in mutated_keys:
                        mutated_keys.append(key)
                    sink_reads.update(reads)
                elif (
                    isinstance(tgt, (ast.Tuple, ast.List))
                    and isinstance(rhs_val, tuple)
                    and len(tgt.elts) == len(rhs_val)
                ):
                    for sub_t, sub_v in zip(tgt.elts, rhs_val):
                        if not isinstance(sub_t, ast.Name):
                            raise ValueError("Tuple unpacking supports local variable names only.")
                        env[sub_t.id] = sub_v
                        local_deps[sub_t.id] = set(reads)
                        if sub_t.id not in local_defs_order:
                            local_defs_order.append(sub_t.id)
                else:
                    raise ValueError(f"Unsupported assignment target: {ast.dump(tgt)}")
            elif isinstance(stmt, ast.AugAssign):
                rhs_val = _eval_ast_sympy(stmt.value, env, state_effects)
                reads = _collect_local_names(stmt.value)
                tgt = stmt.target
                if isinstance(tgt, ast.Name):
                    prev = env.get(tgt.id, sp.Symbol(tgt.id, real=True))
                    env[tgt.id] = sp.simplify(_apply_aug(prev, stmt.op, rhs_val))
                    local_deps.setdefault(tgt.id, set()).update(reads)
                    if tgt.id not in local_defs_order:
                        local_defs_order.append(tgt.id)
                elif isinstance(tgt, (ast.Subscript, ast.Attribute)):
                    key = _target_key(tgt, env)
                    prev = state_effects.get(key, _sanitized_state_symbol(key))
                    state_effects[key] = sp.simplify(_apply_aug(prev, stmt.op, rhs_val))
                    if key not in mutated_keys:
                        mutated_keys.append(key)
                    sink_reads.update(reads)
                else:
                    raise ValueError(f"Unsupported AugAssign target: {ast.dump(tgt)}")
            elif isinstance(stmt, ast.For):
                if (
                    isinstance(stmt.target, ast.Name)
                    and isinstance(stmt.iter, ast.Call)
                    and isinstance(stmt.iter.func, ast.Name)
                    and stmt.iter.func.id == "range"
                    and 1 <= len(stmt.iter.args) <= 2
                ):
                    args_i = [int(sp.Integer(_eval_ast_sympy(a, env, state_effects))) for a in stmt.iter.args]
                    rng = range(args_i[0]) if len(args_i) == 1 else range(args_i[0], args_i[1])
                    if len(list(rng)) > 16:
                        raise ValueError("Bounded unrolling supports at most 16 loop iterations.")
                    loop_var = stmt.target.id
                    for idx_val in rng:
                        env[loop_var] = sp.Integer(idx_val)
                        _exec_stmts(stmt.body)
                    env.pop(loop_var, None)
                else:
                    raise ValueError("Only constant-bounded `for i in range(...)` loops are supported.")
            elif isinstance(stmt, ast.Return):
                if stmt.value is not None:
                    return_val = _eval_ast_sympy(stmt.value, env, state_effects)
                    sink_reads.update(_collect_local_names(stmt.value))
                has_return = True
                break
            else:
                raise ValueError(f"Unsupported AST statement: {type(stmt).__name__}")

    _exec_stmts(fn.body)

    # Backward transitive closure from sinks (mutated state + return) to detect unconsumed locals
    live_locals: Set[str] = set()
    frontier = set(sink_reads)
    while frontier:
        cur = frontier.pop()
        if cur in live_locals:
            continue
        live_locals.add(cur)
        frontier |= local_deps.get(cur, set())

    unconsumed = tuple(name for name in local_defs_order if name not in live_locals)

    def _canonicalize_return(rv: Any) -> Dict[str, sp.Expr]:
        if not has_return or rv is None:
            return {}
        if isinstance(rv, dict):
            return {str(k): sp.simplify(v) for k, v in rv.items()}
        if isinstance(rv, tuple):
            return {f"[{i}]": sp.simplify(v) for i, v in enumerate(rv)}
        return {"return": sp.simplify(rv)}

    ret_map = _canonicalize_return(return_val)
    return {
        "function_name": fn.name,
        "return_map": ret_map,
        "state_map": {k: state_effects[k] for k in mutated_keys},
        "mutated_keys": tuple(mutated_keys),
        "unconsumed_terms": unconsumed,
    }


def _symbolically_equal(lhs: sp.Expr, rhs: sp.Expr) -> Tuple[bool, str]:
    diff = sp.simplify(sp.together(lhs - rhs))
    return (diff == 0), str(diff)


class StateUpdateEquivalenceAuditor:
    """Audits differential return & state-mutation equivalence between reference and refactored routines."""

    @staticmethod
    def audit(spec: StateUpdateEquivalenceSpec) -> StateUpdateEquivalenceReport:
        if not spec.audit_id.strip():
            raise ValueError("audit_id must be non-empty.")

        try:
            ref_res = _extract_symbolic_effects(spec.reference_code)
            cand_res = _extract_symbolic_effects(spec.candidate_code)
        except Exception as exc:
            msg = f"AST / symbolic extraction failed: {exc}"
            return StateUpdateEquivalenceReport(
                audit_id=spec.audit_id,
                claim_title=spec.claim_title,
                verdict=StateEquivalenceVerdict.REJECTED_UNSUPPORTED_OR_INVALID_AST,
                passed=False,
                return_equivalent=False,
                state_updates_equivalent=False,
                return_matches_but_state_diverges=False,
                checked_state_targets=spec.state_targets,
                missing_state_targets=(),
                extra_state_targets=(),
                return_deltas={},
                state_deltas={},
                unconsumed_reference_terms=(),
                unconsumed_candidate_terms=(),
                reference_effects={},
                candidate_effects={},
                blocking_reasons=(msg,),
                audit_seal=None,
                sha256_receipt=sha256_canonical({"audit_id": spec.audit_id, "err": msg}),
            )

        # 1. Compare return values
        ref_ret = ref_res["return_map"]
        cand_ret = cand_res["return_map"]
        ret_keys = sorted(set(ref_ret) | set(cand_ret))
        ret_deltas: Dict[str, str] = {}
        return_ok = True
        for k in ret_keys:
            if k not in ref_ret or k not in cand_ret:
                return_ok = False
                ret_deltas[k] = "MISSING_RETURN_SLOT"
            else:
                eq, diff_str = _symbolically_equal(ref_ret[k], cand_ret[k])
                ret_deltas[k] = diff_str
                if not eq:
                    return_ok = False

        # 2. Compare state mutation targets
        ref_st = ref_res["state_map"]
        cand_st = cand_res["state_map"]
        declared = set(spec.state_targets)
        all_targets = sorted(declared | set(ref_st) | set(cand_st))
        missing_targets = tuple(t for t in sorted(declared | set(ref_st)) if t not in cand_st)
        extra_targets = tuple(t for t in sorted(cand_st) if declared and t not in declared and t not in ref_st)

        state_deltas: Dict[str, str] = {}
        state_ok = not missing_targets and not extra_targets
        for t in all_targets:
            r_expr = ref_st.get(t, _sanitized_state_symbol(t))
            c_expr = cand_st.get(t, _sanitized_state_symbol(t))
            eq, diff_str = _symbolically_equal(r_expr, c_expr)
            state_deltas[t] = diff_str
            if not eq:
                state_ok = False

        unconsumed_ref = ref_res["unconsumed_terms"]
        unconsumed_cand = cand_res["unconsumed_terms"]
        blocking: List[str] = []

        if not return_ok:
            bad_r = {k: v for k, v in ret_deltas.items() if v != "0"}
            blocking.append(f"Return expression(s) diverge between reference and candidate: {bad_r}.")
        if missing_targets:
            blocking.append(f"Candidate failed to update required state target(s): {list(missing_targets)}.")
        if extra_targets:
            blocking.append(f"Candidate mutated undeclared state target(s): {list(extra_targets)}.")
        if not state_ok:
            bad_s = {k: v for k, v in state_deltas.items() if v != "0"}
            if bad_s:
                blocking.append(f"State update mismatch across mutation boundary: {bad_s}.")
        if spec.strict_unconsumed_intermediates and (unconsumed_ref or unconsumed_cand):
            if unconsumed_cand:
                blocking.append(
                    f"Candidate computes intermediate variable(s) never consumed by return or state update: {list(unconsumed_cand)}."
                )
            if unconsumed_ref:
                blocking.append(
                    f"Reference computes intermediate variable(s) never consumed by return or state update: {list(unconsumed_ref)}."
                )

        ret_match_state_div = bool(return_ok and (not state_ok))
        if (
            return_ok
            and state_ok
            and (not spec.strict_unconsumed_intermediates or (not unconsumed_ref and not unconsumed_cand))
        ):
            verdict = StateEquivalenceVerdict.EQUIVALENT_RETURN_AND_STATE_UPDATES
            passed = True
        elif not return_ok:
            verdict = StateEquivalenceVerdict.REJECTED_RETURN_MISMATCH
            passed = False
        elif ret_match_state_div:
            verdict = StateEquivalenceVerdict.REJECTED_RETURN_MATCH_STATE_MISMATCH
            passed = False
        elif missing_targets or extra_targets:
            verdict = StateEquivalenceVerdict.REJECTED_MISSING_OR_EXTRA_STATE_TARGET
            passed = False
        else:
            verdict = StateEquivalenceVerdict.REJECTED_UNCONSUMED_COMPUTED_TERM
            passed = False

        ref_eff_str = {
            "return": {k: str(v) for k, v in ref_ret.items()},
            "state": {k: str(v) for k, v in ref_st.items()},
        }
        cand_eff_str = {
            "return": {k: str(v) for k, v in cand_ret.items()},
            "state": {k: str(v) for k, v in cand_st.items()},
        }

        gen_id = (spec.generator_id or "fast-refactor-agent").strip() or "fast-refactor-agent"
        aud_id = (spec.auditor_id or "state-update-equivalence-gate").strip() or "state-update-equivalence-gate"
        witness_sha = sha256_canonical(
            {
                "ref_effects": ref_eff_str,
                "cand_effects": cand_eff_str,
                "ret_deltas": ret_deltas,
                "state_deltas": state_deltas,
            }
        )
        if aud_id != gen_id:
            claim = MetricClaim(
                metric_name="state_update_equivalence",
                value=1.0 if passed else 0.0,
                provenance=ProvenanceClass.INDEPENDENTLY_AUDITED,
                generator_id=gen_id,
                auditor_id=aud_id,
                auditor_role="VERIFIER_TOOL",
                evidence_sha256=witness_sha,
            )
        else:
            claim = MetricClaim(
                metric_name="state_update_equivalence",
                value=1.0 if passed else 0.0,
                provenance=ProvenanceClass.SELF_REPORTED,
                generator_id=gen_id,
            )
        seal_dict = AuditSeal.build(subject_id=spec.audit_id, claims=[claim]).to_dict()
        receipt_body = {
            "audit_id": spec.audit_id,
            "verdict": verdict.value,
            "ret_deltas": ret_deltas,
            "state_deltas": state_deltas,
            "unconsumed_cand": list(unconsumed_cand),
        }
        return StateUpdateEquivalenceReport(
            audit_id=spec.audit_id,
            claim_title=spec.claim_title,
            verdict=verdict,
            passed=passed,
            return_equivalent=return_ok,
            state_updates_equivalent=state_ok,
            return_matches_but_state_diverges=ret_match_state_div,
            checked_state_targets=tuple(all_targets),
            missing_state_targets=missing_targets,
            extra_state_targets=extra_targets,
            return_deltas=ret_deltas,
            state_deltas=state_deltas,
            unconsumed_reference_terms=unconsumed_ref,
            unconsumed_candidate_terms=unconsumed_cand,
            reference_effects=ref_eff_str,
            candidate_effects=cand_eff_str,
            blocking_reasons=tuple(blocking),
            audit_seal=seal_dict,
            sha256_receipt=sha256_canonical(receipt_body),
        )

    @staticmethod
    def audit_payload(payload: Dict[str, Any]) -> StateUpdateEquivalenceReport:
        return StateUpdateEquivalenceAuditor.audit(StateUpdateEquivalenceSpec.from_dict(payload))
