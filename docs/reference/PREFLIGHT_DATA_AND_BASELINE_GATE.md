# Pre-Flight Data Hygiene, Cost-of-Verification, & Audit Seal

This reference documents three complementary modules in `python/discovery/` that enforce epistemic and economic rigor before scaling ML or biomedical hypotheses:

1. **`preflight_data_gate.py`** (`coresearcher.preflight_gate/v1`)
2. **`verification_cost_ranker.py`**
3. **`audit_seal.py`** (`coresearcher.audit_seal/v1`, integrated with `.crpkg` in `research_package.py`)

---

## 1. Pre-Flight Data Hygiene & Baseline Gate (`preflight_data_gate.py`)

Entrypoint: `run_preflight_gate(...) -> PreflightReport`

| Gate | Function | Failure Status | Rule |
| :--- | :--- | :--- | :--- |
| **Split Leakage** | `check_split_leakage` | `FAILED_LEAKAGE` | Refuses any overlap of `record_id`, `entity_id` (e.g. `patient_id`), or `row_hash` between train and eval splits. |
| **Honest Metric** | `check_metric_honesty` | `FAILED_MISLEADING_METRIC` | When `minority_fraction < imbalance_threshold` (default `0.20`), refuses `accuracy` / `raw_accuracy` / `acc` and recommends `balanced_accuracy`, `auroc`, `auprc`, `f1_macro`, `mcc`, `brier_score`. |
| **Log Grounding** | `verify_score_against_log` | `FAILED_UNGROUNDED_SCORE` | Verifies claimed score against the numeric value parsed from `execution_log_text` (and checks `expected_log_sha256` if given). |
| **Keep Base Model** | `evaluate_baseline_gain` | `NO_GAIN_OVER_BASELINE` | Compares adapted score vs. `baseline_score` (respecting `higher_is_better` and `min_delta`). Returns `AdaptationDecision.KEEP_BASE_MODEL` if there is no verified gain. |

### AuditSeal Integration
When `generator_id` and `claimed_score` are provided:
* `ProvenanceClass.INDEPENDENTLY_AUDITED` is issued **only** when `log_grounding.passed` is `True`, `auditor_id` is distinct from `generator_id`, and `auditor_role != "AGENT"`.
* Otherwise, the metric is tagged `ProvenanceClass.SELF_REPORTED` and cannot be promoted as verified evidence.

---

## 2. Cost-of-Verification & Marginal Refutation ROI (`verification_cost_ranker.py`)

Ranks `ConjectureCandidate`s by how many false hypotheses a `RefutationTestSpec` is expected to eliminate per unit of effective cost:

$$\text{expected\_refutation\_yield} = (1 - \text{prior\_plausibility}) \times \text{expected\_false\_positive\_elimination\_rate}$$

$$\text{refutation\_roi} = \frac{\text{expected\_refutation\_yield}}{\text{effective\_cost}}$$

* `self_reported_confidence` never inflates `refutation_roi`; gaps $\ge 0.30$ above `prior_plausibility` emit `optimism_gap_warning`.
* `select_verification_portfolio(...)` greedily selects affordable `(candidate, test)` pairs within `ResearchBudgetLedger` limits (`compute_tokens`, `patient_samples`, `wet_lab_euros`, `time_hours`).

---

## 3. Self-Reported vs. Independently Audited Seal (`audit_seal.py` & `.crpkg`)

* `MetricClaim` and `AuditSeal` enforce strict separation between `SELF_REPORTED` and `INDEPENDENTLY_AUDITED` metrics with canonical SHA-256 sealing (`seal_sha256`).
* `research_package.py` embeds `audit_provenance` (via `summarize_lifecycle_audit_provenance(events)`) in every exported `.crpkg` `manifest.json` and `README.md`, and `import_package(...)` rejects any package whose `audit_provenance` does not match its replayed `events.jsonl`.

---

## 4. Witness Corollary Audit (`witness_corollary_audit.py`)

Entrypoint: `audit_witness_corollaries(...) -> WitnessAuditReport`

* Prevents formalizations from passing `KERNEL_CHECKED` with a weakened or vacuous statement (e.g., claiming Schanuel's conjecture without being able to derive algebraic independence of $e, \pi$ or transcendence of $e + \pi$).
* Validates every `WitnessCorollarySpec` against `formal_trust.kernel_check_reasons` (`KERNEL_CHECKED`, permitted axioms only, matching `statement_sha256`) and requires `uses_target_theorem=True` with matching `target_theorem_sha256`.
* Any failed required corollary sets `verdict = WitnessAuditVerdict.VACUOUS_RELATIVE_TO_INTENT` and `statement_audit_outcome = "VACUOUS_RELATIVE_TO_INTENT"`.

---

## 5. Operational Concept Grounding & Expert Jump Capture (`cognitive_memory.py` & `neurosymbolic_friction_loop.py`)

* `SemanticMemory.promote(...)` separates formally audited but empirically ungrounded claims (`GroundingStatus.THEORETICAL_UNGROUNDED`) from claims linked to an SHA-256-sealed `OperationalConceptGrounding` (`GroundingStatus.OPERATIONAL_GROUNDED` with observable, measurement protocol, discriminating experiment, and falsifying outcome), and supports `require_operational_grounding=True`.
* `EpisodicMemory` and `NeuroSymbolicFrictionLoop` capture structured `JumpRationaleKind` categories and `invariant_hint` priors during human `REVISE` / `ACCEPT` jumps inside `.crpkg`-ready `epistemic_witness.json` artifacts.

---

## 6. Search-Fork Provenance & Unmotivated-Jump ("Rabbit-in-Hat") Auditor (`search_fork_auditor.py`)

* `RoadNotTakenRecord` binds each abandoned search path (`naive_approach` $\to$ `obstruction_kind` + `obstruction_witness_sha256` $\to$ `unblocked_pivot_id`) with canonical SHA-256 sealing (`fork_sha256`).
* `SearchForkAuditor.audit(...)` checks DAG acyclicity, witness integrity, and non-tautological motivation, flagging unmotivated auxiliary pivots as `VERIFIED_UNMOTIVATED_JUMP` and emitting a chronologically ordered `story_outline`.
* Integrated into `NeuroSymbolicFrictionLoop` (automatic fork recording on `REVISE` obstructions), `research_package.py` (`.crpkg` `search_fork_provenance` manifest verification), REST (`POST /api/discovery/formal/search-fork-audit`), and CLI (`coresearcher formal search-forks`).

---

## 7. Exactness Bailout Guard (`exactness_bailout_guard.py`)

Entrypoints:
- `ExactnessBailoutGuard.verify_expression_exactness(ExpressionExactnessSpec) -> ExactnessBailoutReport`
- `ExactnessBailoutGuard.verify_linear_fit_exactness(LinearFitExactnessSpec) -> ExactnessBailoutReport`
- `ExactnessBailoutGuard.audit(payload) -> ExactnessBailoutReport`

* Enforces the rule that no fast numeric or compiled optimization (`cuda`, `float32`, fixed-width `int32`/`int64`, clamped Torch AST, or floating-point OLS) may emit a final result without a verified range/conditioning/precision proof or automatic bailout to exact Python arithmetic (`int`, `fractions.Fraction`, high-precision `decimal.Decimal`).
* Detects fixed-width integer wraparound (e.g. `21!` wrapping negative in signed 64-bit), `float32` catastrophic cancellation, silent `clamp_bounds` saturation, ill-conditioned linear design matrices (`cond >= cond_threshold`), and non-finite inputs (`INVALID_OR_NONFINITE_INPUT`).
* Exposed via REST (`POST /api/discovery/formal/exactness-bailout-audit`) and CLI (`coresearcher formal exactness-bailout`).
* Supports `ReductionDeterminismSpec` (`mode="reduction"` / `verify_reduction_determinism`): compares IEEE-754 accumulation orders (forward, reverse, sorted magnitude, pairwise tree) against exact **Shewchuk `math.fsum`** and `Fraction`, emitting canonical `!d` IEEE-754 hex representations and flagging decision-threshold crossings (`decision_threshold_crossed`).

---

## 8. Cross-Platform Bitwise Provenance (`formal_provenance.py`) & `CDS-1` (`determinism_conformance.py`)

* `formal_provenance.py` provides opt-in additive helpers `float64_ieee754_hex`, `sha256_bitwise`, and `audit_output_determinism(...)` classifying report outputs into `BIT_EXACT`, `CERTIFIED_BOUNDED`, or `RAW_FLOAT_EXPOSED` without breaking existing `output_sha256` contracts.
* `DeterminismConformanceRunner.run(...)` executes the `CDS-1.0` corpus across IEEE-754 binary64 encoding, 14k-term non-associative cancelling sums, exact bailout regressions, certified `TaylorModel` interval bounds, and provenance tiering (`POST /api/discovery/formal/determinism-conformance`, `coresearcher formal determinism-check`).

---

## 9. Constructive Counterexample & Definition-Invariance Gate (`counterexample_gate.py`)

* `CounterexampleStatementGate.audit(...)` separates verified constructive counterexamples (`VERIFIED_CONSTRUCTIVE_COUNTEREXAMPLE`) from definition-drifted negations (`REJECTED_STATEMENT_DRIFT_OR_DROPPED_HYPOTHESIS`), non-constructive stubs / unverified Lean `sorryAx` claims / exact-arithmetic falsifications (`REJECTED_NONCONSTRUCTIVE_OR_UNVERIFIED_WITNESS`), and tampered witness hashes (`REJECTED_TAMPERED_OR_INVALID_SPEC`).
* Exposed via REST (`POST /api/discovery/formal/counterexample-audit`) and CLI (`coresearcher formal counterexample`).

---

## 10. Residual-Equivalence & Non-Degenerate Probe Gate (`residual_equivalence_gate.py`)

* `ResidualEquivalenceAuditor.audit(...)` parses original vs. reduced equations (plus optional rewrite substitutions) in SymPy, computes exact residual $R = \mathrm{simplify}(\mathrm{orig} - \mathrm{red})$, detects omitted singular-perturbation / higher-order derivative terms (`singular_perturbation_dropped`), checks whether all submitted validation examples lie on $\{R = 0\}$ (`confounded_special_case_claim`), and automatically synthesizes a non-degenerate counterexample (e.g. anharmonic curvature) handed off to `CounterexampleStatementGate`.
* Exposed via REST (`POST /api/discovery/formal/residual-equivalence-audit`) and CLI (`coresearcher formal residual-equiv`).

---

## 11. Differential State-Update Completeness (`state_update_equivalence.py`) & Spec-First Anti-Swarm Gate (`epistemic_funnel_gate.py`)

* `StateUpdateEquivalenceAuditor.audit(...)` compares a reference scientific routine and refactored candidate via static Python AST-to-SymPy analysis across both `return` slots and state-mutation targets (`state["grad"]`, `+=`, `atom.fx`), catching `REJECTED_RETURN_MATCH_STATE_MISMATCH` when returns agree but a computed term is dropped from the state update, as well as `unconsumed_candidate_terms` (`POST /api/discovery/formal/state-update-equivalence`, `coresearcher formal state-update-equiv`).
* `verify_spec_first_swarm(...)` and `evaluate_epistemic_funnel(..., swarm_contract=..., enforce_spec_first=True)` enforce a frozen `spec_sha256`, `frozen_acceptance_criteria`, and hard `max_budget_usd` / `max_agents_allowed` bounds at Stage 1 (`BLOCKED_UNSPECIFIED_SWARM_OR_BUDGET`; `POST /api/discovery/formal/spec-first-swarm-audit`, `coresearcher formal spec-first-check`).

---

## 12. Complexity Quantifier Seam, Barrier Evasion & Streaming Transcript Gate (`complexity_seam_and_barrier_gate.py`)

* `ComplexitySeamAndBarrierAuditor.audit(...)` inspects multi-lemma separation proofs across four dimensions:
  1. Cross-lemma regime & quantifier seams in Z3 + lattice rank checks (`FIXED_D2` vs `ARBITRARY_CONST_D`, `DLOGTIME_UNIFORM` vs `NON_UNIFORM_POLY`, `UNIT_MAJORITY` vs `EXPONENTIAL_WEIGHTS`, quantifier alternation, Z3 entailment).
  2. Explicit step-linked evasion accounting for Relativization, Razborov–Rudich Natural Proofs, and Algebrization (`REJECTED_BARRIER_EVASION_UNACCOUNTED`).
  3. Asymptotic hidden-constant crossover checks (`REJECTED_ASYMPTOTIC_CROSSOVER_ILLUSION`) when $C(d)$ dominates savings across tested scales.
  4. O(1)-RAM line-by-line JSONL transcript streaming (`stream_audit_transcript_records`) catching ad-hoc premise patches after refutations and LLM-only acceptances lacking formal oracles (`POST /api/discovery/formal/complexity-seam-audit`, `coresearcher formal complexity-seam`).

