# Epistemic Pipeline Principles & The 4-Stage Verification Funnel

CoResearcher separates **cheap generation / human intuition** from **verified knowledge** through an ordered 4-stage funnel (`python/discovery/epistemic_funnel_gate.py`).
The core rule: **never pay the cost of Lean 4 formalization or wet-lab experiments on a claim that can be refuted in milliseconds, and never accept a `KERNEL_CHECKED` proof whose formalization is unfaithful to the original problem.**

```mermaid
flowchart LR
    S1["1. Hygiene & Pre-Flight\n(preflight_data_gate.py)"] -->|PASS| S2["2. Cheap Falsification\n(Z3 FormalAnchor + ROI)"]
    S2 -->|NOT UNSAT| S3["3. Fidelity & Corollaries\n(statement_fidelity + witness_corollary_audit)"]
    S3 -->|EQUIVALENT/STRONGER + Implicit Assumptions| S4["4. Kernel & AuditSeal\n(formal_trust + audit_seal + .crpkg)"]
```

---

## Principle-to-Module Matrix

| Stage | Epistemic Principle | Enforcing Module | Silent Failure Mode Blocked |
| :--- | :--- | :--- | :--- |
| **1. Hygiene & Pre-Flight** | Clean splits, honest metrics, log-grounded scores, beat baseline | `preflight_data_gate.py` | Train/test leakage, raw accuracy on imbalanced data, ungrounded scores, no-gain adaptation |
| **2. Cheap Falsification** | Falsify fast at lowest marginal cost before scaling | `verification_cost_ranker.py`, `neurosymbolic_friction_loop.py` (`FormalAnchor`) | Spending Lean/wet-lab budget on Z3-inconsistent (`UNSAT`) or low-ROI claims |
| **3. Formalization Fidelity** | Decompress human intuition; verify the formal statement matches intent | `statement_fidelity.py`, `lean_junk_lint.py`, `witness_corollary_audit.py` | `WEAKER` formalizations, `x/0` junk values, `VACUOUS_RELATIVE_TO_INTENT` theorems, unstated assumptions |
| **4. Kernel & Independent Seal** | No self-certification; separate generator from independent auditor | `formal_trust.py`, `trust_ladder.py`, `audit_seal.py`, `research_package.py` | `sorryAx` / hidden axioms, `SELF_REPORTED` metrics promoted as verified, same-model-family blind spots |

---

## Operational Decision Rule

1. **Empirical / ML claims** must pass Stage 1 (`PreflightStatus.PASS`) before entering Stage 2.
2. **Any formal or neuro-symbolic claim** must survive Stage 2 (`z3_status != "UNSAT"`) before committing to Lean 4.
3. **Human intuition decompression**: Every human-originated conjecture must explicitly list its implicit assumptions (or confirm `no_implicit_assumptions_confirmed=True`) at Stage 3.
4. **Promotion to verified knowledge**: Only claims reaching Stage 4 (`KERNEL_CHECKED` or `INDEPENDENTLY_REPRODUCED`, with `AuditSeal` `INDEPENDENTLY_AUDITED` and decoupled `model_family` when LLM-assisted) may be promoted to `SemanticMemory` (`cognitive_memory.py`) or published as verified `.crpkg` findings.

---

## Compute Advantage $\neq$ Epistemic Capability

Exploring 10,000 candidates by brute-force sampling (*computational advantage*) is not the same as improving scientific reasoning (*epistemic capability*). CoResearcher distinguishes the two via:
* **Self-review & failure diagnosis** (`failure_engine.py`, `neurosymbolic_friction_loop.py`): detecting *why* an approach failed rather than silently retrying.
* **Learning from defeated hypotheses** (`defeated_hypotheses_graveyard.py`, `cognitive_memory.py`): reusing prior refutations and constraints so future rounds do not repeat dead ends.
* **Compute-normalized telemetry** (`CapabilityEfficiencyTelemetry` in `epistemic_funnel_gate.py`): recording `candidates_explored`, `tokens_consumed`, `reused_failure_lessons`, and `self_review_revisions` so brute-force scaling (`is_brute_force_heavy`) is never mistaken for genuine capability gain (`capability_regression.py`).
* **Pre-Flight Spec-First & Anti-Swarm-Bloat Gate** (`SwarmExecutionContract`, `verify_spec_first_swarm` in `epistemic_funnel_gate.py`): blocks multi-agent or parallel subagent spawns lacking a SHA-256-sealed written specification (`spec_sha256`), `frozen_acceptance_criteria`, and an explicit `max_budget_usd` ceiling (`BLOCKED_UNSPECIFIED_SWARM_OR_BUDGET`).

