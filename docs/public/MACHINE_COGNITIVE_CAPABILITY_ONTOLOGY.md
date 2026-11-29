# Machine Cognitive Capability Ontology (MCCO v1)

**Status:** Public Specification  
**Date:** 2026-11-28  
**Scope:** Domain-agnostic taxonomy for classifying machine-executable cognitive functions, verification truth tiers, and agency modes across open scientific platforms.

---

## 1. Purpose

Modern machine reasoning systems do not think through conscious introspection; they execute formal deductive compilation, combinatorial search, and invariant-constrained computation coupled with statistical proposals. Classifying capabilities solely by software directory or engineering module obscures **what cognitive process a machine actually executes**, **how strongly it is grounded**, and **where open scientific bottlenecks remain**.

The **Machine Cognitive Capability Ontology (MCCO v1)** indexes every scientific capability along four orthogonal axes:

$$\text{Capability}(m) = \bigl(\text{Stratum \& Function } (C_1\dots C_8,\; F_1\dots F_4),\; \text{Agency Mode},\; \text{Executable Truth Tier } (T_1\dots T_5),\; \text{Sovereignty Scope}\bigr)$$

---

## 2. Three Cognitive Strata

### Stratum I — Demonstrated Deductive & Constrained Reasoning Loops

| ID | Cognitive Function | Machine Mechanism | Operational Limit |
| :--- | :--- | :--- | :--- |
| `C1` | **Curry-Howard Deductive Compilation & Exact Decision** | Dependent type-checking (`Lean 4`), SMT decision (`Z3`), exact symbolic algebra, and interval arithmetic | Validates syntactic derivation from declared axioms; does not prove semantic intent |
| `C2` | **Long-Horizon Formal Proof Search (System-2)** | Recursive goal decomposition, tree search (BFS/MCTS), critic-guided lemma libraries, and budgeted execution | Sampling vs. kernel verification latency and working-state synchronization |
| `C3` | **Cross-Domain Synthesis & Auxiliary Object Construction** | Structural isomorphism mapping, amortized spectral/cost functionals, and multi-hypothesis recombination | Proposing genuinely novel mathematical abstractions autonomously |
| `C4` | **Human-Opaque Verifiable Computation Management** | Topological irreducibility scoring, geodesic proof compression, and contestability cards | Compressing valid opaque proofs into minimal human-readable principles |
| `C5` | **Invariant-Constrained Physical & Causal Reasoning** | Symmetries, conservation laws, dimensional analysis, and causal DAG vetoes over statistical proposals | Discovering unknown physical laws directly from raw continuous trajectories |

### Stratum II — Translation, Exploration & Institutional Memory Loops

| ID | Cognitive Function | Machine Mechanism | Operational Limit |
| :--- | :--- | :--- | :--- |
| `C6` | **Autoformalization & Semantic-to-Logic Drift Control** | Prose-to-formal translation with self-consistency and structural equivalence auditing | Fragility on unstandardized definitions outside curated corpora |
| `C7` | **Discrete Combinatorial & Empirical Exploration** | Exact finite-width Boolean/spectral probes, statistical assumption auditing, and cohort replication | Exponential scaling limits on classical hardware |
| `C8` | **Epistemic Memory, Transactional Ontology & Lineage** | Hash-chained ledgers, transactional ontology updates with blast-radius checks, dependency retraction, and DOI provenance | Maintaining zero-drift alignment across distributed repositories |

### Stratum III — Open Frontier Capabilities

| ID | Frontier Function | Core Scientific Challenge |
| :--- | :--- | :--- |
| `F1` | **Semantic Specification Grounding** | Testing whether a fresh formal definition excludes degenerate "monster" models and captures intended mathematical meaning |
| `F2` | **Metamathematical Barrier Meta-Reasoning** | Diagnosing why whole proof-technique classes fail (relativization, natural proofs, algebrization) and routing around obstructions |
| `F3` | **Invariant-Oriented Conceptual Compression (MDL / GRIT)** | Discovering reusable intermediate definitions $D^*$ that maximize Minimum Description Length reduction across proof DAGs |
| `F4` | **Active Counterexample Falsification** | Searching finite structured domains in boundary-first order to refute universal claims before investing proof-search compute |

---

## 3. Five Executable Truth Tiers (`T1`–`T5`)

Every capability declares the strongest epistemic grounding it actually executes:

- **`T5` (`KERNEL_OR_EXACT_DECIDER`):** Irrefutable verification over the concrete artifact (dependent type-checker kernel, SMT solver, exact symbolic algebra, exact rational or interval arithmetic).
- **`T4` (`DETERMINISTIC_STRUCTURAL_AUDITOR`):** Exact deterministic static analysis, AST/DAG auditing, statistical $z$-space checks, or boundary-first finite-scope search on real inputs.
- **`T3` (`EMPIRICAL_OR_SUBSTRATE_GROUNDED`):** Executes against concrete empirical datasets, truth tables, experiment databases, or external physical/simulation substrates.
- **`T2` (`CALLER_SUPPLIED_METRIC_EVALUATOR`):** Applies deterministic math over pre-summarized scores, graphs, or embeddings supplied by the caller.
- **`T1` (`LEGACY_SCAFFOLD_OR_SCRIPTED`):** Early prototypes, keyword heuristics, or canned test fixtures; strictly barred from serving as formal evidence.

---

## 4. Three Agency Modes

- **`Auditor`:** Evaluates an artifact, claim, or trace and returns typed findings or a veto.
- **`Oracle`:** Produces a deterministic decision, reward signal, or transactional plan with a cryptographic receipt.
- **`Generator`:** Proposes or recombines candidate hypotheses, lemmas, or counterexamples for downstream verification.

---

## 5. Open Platform Coverage (`Fundacion-de-Neurociencias/coresearcher`)

The open-source CoResearcher platform implements the **Stratum II (`C8`)** institutional memory, provenance, and transactional ontology core:

| Public Component | Cognitive Function | Truth Tier | Agency Mode | Role |
| :--- | :--- | :---: | :---: | :--- |
| `python/knowledge/ontology_plan_engine.py` | `C8` | `T4` | `Oracle` | Terraform-style `plan -> apply -> rollback` ontology engine with epistemic blast-radius quantification and offline proof re-verification |
| `python/observer/` (`git_scanner`, `ledger_normalizer`, `scientific_ledger`, `zenodo_publisher`) | `C8` | `T4` | `Oracle` | Git-native scientific activity ledger, lineage normalization, and Zenodo DOI publication metadata |
| `api/` Core Platform & OpenAPI Contract | `C8` | `T4` | `Oracle` | Language-neutral REST contract, API-key security primitives, and extension registry |
