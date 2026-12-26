"""
python/cli/formal.py - `coresearcher formal run | analyze | doctor` (ADR-DISCOVERY-068).

Two phases, after the tool design of Google's Open Agentic Science Engine (OASE, Apache 2.0):

    coresearcher formal run --hypothesis H.json [--rival R.json] [--consequence "..."] --out raw/formal
      -> raw/formal/<name>.request.json    the request, including the formalizer messages when prose is given
      -> raw/formal/<name>.response.json   the raw formalizer outputs and the reports computed at run time
      -> raw/formal/<name>.meta.json       sidecar: outputs[{path, sha256, bytes}], parameters, relays, versions
      stdout: the three paths, nothing else

    coresearcher formal analyze raw/formal/<name>.meta.json
      -> raw/formal/<name>.analysis.json   source_sha256, threshold_set, metrics, verdict, mandatory_relays
      stdout: the analysis path and one summary line

`run` performs the non-deterministic act (the formalizer call, when prose is given) and records it. `analyze` is
offline and deterministic: it checks every output checksum, re-runs the gate from the stored raw outputs and z3 or
enumeration from the stored formal object, and compares its result with the run's, report by report. Network access
is refused while it runs. It never replaces a differing `.analysis.json` (exit 9) unless `--overwrite` is given.

Statement checks use the same two phases (ADR-DISCOVERY-080): `formal fidelity --spec S.json` (paper range vs formal
range) and `formal lean-lint --file F.lean` (junk-value findings) write the same three records, and `formal analyze`
re-derives them offline. `formal manuscript --dir D` (ADR-DISCOVERY-082) audits the LaTeX sources of one manuscript:
the citation gate and the import obligations of ADR-077, with the same three records and the same offline analysis.
`formal trust --evidence E.json` grades claims on the trust ladder and prints the result.

`coresearcher formal doctor` reports which capabilities are present: z3, a Lean toolchain, a formalizer model.

Exit codes: 0 decided; 3 artifact missing, malformed or checksum mismatch; 4 threshold unresolved; 7 formalizer
endpoint unreachable; 8 capability missing; 9 invalid input or refusal to overwrite; 10 UNDECIDED (solver);
11 formalization ambiguous or failed; 12 analysis does not reproduce the run; 13 BLOCKED because the frozen
acceptance criteria (`--freeze`) or the evaluated hypothesis changed since the freeze (ADR-DISCOVERY-085).

Every hypothesis run and analysis also carries `obligation_ledger` in its sidecar and analysis record: the ADR-076
ledger of the evaluation (fidelity, vacuity, each claim, each cited result's use, each consequence), rolled up by the
weakest link onto the trust ladder (ADR-DISCOVERY-085).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from python.discovery import formal_pipeline, formal_provenance, formal_status, formal_thresholds, formal_trust
from python.discovery.formal_status import FormalStatus

TOOL = "coresearcher"
SIDECAR_SCHEMA = "coresearcher.formal.sidecar/v1"
ANALYSIS_SCHEMA = "coresearcher.formal.analysis/v1"
# Fields of an analysis record that describe the run of `analyze`, not its result (OASE _VOLATILE_ANALYSIS_FIELDS).
VOLATILE_ANALYSIS_FIELDS = (
    "timestamp",
    "written_by",
    "work_order_id",
    "cli_integrity",
    "env_version",
    "capability_state",
)


class CliError(Exception):
    def __init__(self, message: str, code: int):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# Environment stamps and capabilities
# ---------------------------------------------------------------------------


def env_version() -> Dict[str, Any]:
    return {
        "python": sys.version.split()[0],
        "z3": formal_provenance.z3_version(),
        "platform": sys.platform,
    }


def cli_integrity() -> Optional[str]:
    """`git describe --dirty --always` of the engine checkout, when it is one. A stamp, not science."""
    try:
        out = subprocess.run(
            ["git", "describe", "--dirty", "--always"],
            cwd=Path(__file__).resolve().parents[2],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip() or None


def _lean_binary() -> Optional[str]:
    return shutil.which("lean") or shutil.which("lake")


def capability_state() -> Dict[str, str]:
    state = {"z3": "available" if formal_provenance.z3_version() else "unavailable"}
    state["lean"] = "available" if _lean_binary() else "unavailable"
    has_model = bool(os.getenv("FORMALIZER_MODEL") or os.getenv("FORMALIZER_GATE_MODELS"))
    state["formalizer"] = "configured" if has_model else "unconfigured"
    return state


def formalizer_clients() -> Dict[str, Any]:
    """Clients for the configured formalizer model(s); empty when none is configured (the request is then BLOCKED)."""
    from python.discovery.formalizer import ChatClient

    names = [m.strip() for m in os.getenv("FORMALIZER_GATE_MODELS", "").split(",") if m.strip()]
    if names:
        return {name: ChatClient(model=name) for name in names}
    if not os.getenv("FORMALIZER_MODEL"):
        return {}
    client = ChatClient()
    return {client.model: client}


@contextlib.contextmanager
def offline() -> Iterator[None]:
    """Refuses every network connection while phase 2 runs: analyze must reach nothing but the files it was given."""

    def refuse(*_args, **_kwargs):
        raise CliError("formal analyze is offline; a network connection was attempted.", formal_status.EXIT_REFUSAL)

    saved = (socket.socket.connect, socket.socket.connect_ex, socket.create_connection)
    socket.socket.connect, socket.socket.connect_ex, socket.create_connection = refuse, refuse, refuse
    try:
        yield
    finally:
        socket.socket.connect, socket.socket.connect_ex, socket.create_connection = saved


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8", newline="\n")


def _read_json(path: Path, what: str) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise CliError(f"{what} not found: {path}", formal_status.EXIT_ARTIFACT) from exc
    except (OSError, ValueError) as exc:
        raise CliError(f"{what} is not readable JSON: {path} ({exc})", formal_status.EXIT_ARTIFACT) from exc


def _output_entry(path: Path) -> Dict[str, Any]:
    data = path.read_bytes()
    return {"path": path.name, "sha256": formal_provenance.sha256_bytes(data), "bytes": len(data)}


def _thresholds_from_flags(flags: List[str]) -> formal_thresholds.ThresholdSet:
    base = formal_thresholds.active()
    overrides: Dict[str, Any] = {}
    for item in flags or []:
        key, sep, raw = item.partition("=")
        if not sep:
            raise CliError(f"--threshold expects KEY=VALUE, got {item!r}.", formal_status.EXIT_REFUSAL)
        try:
            overrides[key.strip()] = json.loads(raw)
        except ValueError:
            overrides[key.strip()] = raw
    if not overrides:
        return base
    try:
        return base.with_overrides(overrides, "flag", "command-line --threshold overrides")
    except formal_thresholds.ThresholdError as exc:
        raise CliError(str(exc), formal_status.EXIT_THRESHOLD) from exc


def _exit_for(response: Dict[str, Any]) -> int:
    status = FormalStatus(response["formal_status"])
    return formal_status.exit_code(status, response.get("_exception"))


# ---------------------------------------------------------------------------
# formal run
# ---------------------------------------------------------------------------


def _request_from_args(args: argparse.Namespace) -> Dict[str, Any]:
    prose = args.prose
    if args.prose_file:
        prose = Path(args.prose_file).read_text(encoding="utf-8")
    hypothesis = _read_json(Path(args.hypothesis), "hypothesis") if args.hypothesis else None
    try:
        return formal_pipeline.make_request(
            hypothesis=hypothesis,
            prose=prose,
            hypothesis_id=args.hypothesis_id,
            variable_schema=_read_json(Path(args.variable_schema), "variable schema") if args.variable_schema else None,
            rivals=[_read_json(Path(p), "rival") for p in args.rival or []],
            consequences=list(args.consequence or []),
            observations=_read_json(Path(args.observations), "observations") if args.observations else [],
            max_examples=args.max_examples,
            backend=args.backend,
            samples=args.samples,
            include_lean=args.lean,
            default_probes=args.default_probes,
            claim_evidence=_read_json(Path(args.claim_evidence), "claim evidence") if args.claim_evidence else None,
            citations=_citations_from_args(args),
            fidelity_spec=_read_json(Path(args.fidelity_spec), "fidelity spec") if args.fidelity_spec else None,
            freeze=_freeze_from_args(args),
        )
    except ValueError as exc:
        raise CliError(str(exc), formal_status.EXIT_REFUSAL) from exc


def _citations_from_args(args: argparse.Namespace) -> Optional[List[Dict[str, Any]]]:
    """Uses of cited results (ADR-083), resolved against the registry store now and stored inline in the request."""
    if not getattr(args, "citations", None):
        return None
    from python.cli.registry import DEFAULT_STORE
    from python.discovery import cited_registry, hypothesis_ledger

    items = _read_json(Path(args.citations), "citations")
    if not isinstance(items, list):
        raise CliError("--citations expects a JSON list.", formal_status.EXIT_REFUSAL)
    try:
        store = Path(args.registry) if args.registry else cited_registry.default_store() or DEFAULT_STORE
        registry = cited_registry.Registry(store) if any("entry" not in i for i in items) else None
        return hypothesis_ledger.resolve_citations(items, registry)
    except (cited_registry.RegistryError, ValueError, TypeError) as exc:
        raise CliError(str(exc), formal_status.EXIT_REFUSAL) from exc


def _freeze_from_args(args: argparse.Namespace) -> Optional[Dict[str, Any]]:
    """A frozen-criteria reference (ADR-085) with its record, so `formal analyze` re-verifies it offline."""
    if not getattr(args, "freeze", None):
        return None
    from python.cli.freeze import DEFAULT_STORE
    from python.discovery import freeze_service

    try:
        store = freeze_service.FreezeStore(
            Path(args.freeze_store) if args.freeze_store else freeze_service.default_store() or DEFAULT_STORE
        )
        return store.reference(args.freeze, args.freeze_sha256)
    except freeze_service.FreezeError as exc:
        raise CliError(str(exc), formal_status.EXIT_REFUSAL) from exc


def _trust_block(request: Dict[str, Any], response: Dict[str, Any]) -> Dict[str, Any]:
    """Per-claim trust rungs, their relay and the obligation ledger (ADR-085), for the sidecar and the analysis record
    (never inside the response)."""
    from python.discovery import hypothesis_ledger

    claim_trust = formal_trust.for_response(request, response)
    ledger = hypothesis_ledger.for_response(request, response, claim_trust)
    return {"claim_trust": claim_trust, "relays": formal_trust.relays(claim_trust), "obligation_ledger": ledger}


def run(args: argparse.Namespace, clients: Optional[Dict[str, Any]] = None) -> int:
    """Phase 1. `clients` is injectable for tests; by default the configured formalizer model(s) are used."""
    return _record_run(_request_from_args(args), args, "formal run", clients)


def fidelity(args: argparse.Namespace) -> int:
    """Phase 1 of a statement-fidelity check: paper range vs formal range of one theorem."""
    spec = _read_json(Path(args.spec), "fidelity spec")
    values = _read_json(Path(args.integer_values), "integer values") if args.integer_values else None
    try:
        request = formal_pipeline.make_fidelity_request(spec, values)
    except ValueError as exc:
        raise CliError(str(exc), formal_status.EXIT_REFUSAL) from exc
    return _record_run(request, args, "formal fidelity")


def lean_lint(args: argparse.Namespace) -> int:
    """Phase 1 of a junk-value lint of one Lean statement file."""
    path = Path(args.file)
    try:
        source = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise CliError(f"Lean file not found: {path}", formal_status.EXIT_ARTIFACT) from exc
    reviews = _read_json(Path(args.reviews), "reviews") if args.reviews else []
    return _record_run(formal_pipeline.make_lint_request(source, path.name, reviews), args, "formal lean-lint")


def manuscript(args: argparse.Namespace) -> int:
    """Phase 1 of a manuscript audit: citation gate and import obligations over a directory of LaTeX sources."""
    from python.discovery import manuscript_audit

    root = Path(args.dir)
    if not root.is_dir():
        raise CliError(f"Manuscript directory not found: {root}", formal_status.EXIT_ARTIFACT)
    files = {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8", errors="replace")
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.suffix in manuscript_audit.SOURCE_SUFFIXES
    }
    if not files:
        raise CliError(f"No .tex, .bib or .bbl sources under {root}", formal_status.EXIT_REFUSAL)
    registry = _read_json(Path(args.registry), "cited-result registry") if args.registry else []
    status = _read_json(Path(args.manuscript_status), "manuscript status") if args.manuscript_status else {}
    collection = None
    if args.collection:
        collection = sorted(p.name for p in Path(args.collection).iterdir() if p.is_dir())
    try:
        request = formal_pipeline.make_manuscript_request(files, registry, status, collection, args.claim or "")
    except ValueError as exc:
        raise CliError(str(exc), formal_status.EXIT_REFUSAL) from exc
    return _record_run(request, args, "formal manuscript")


def trust(args: argparse.Namespace) -> int:
    """Grades each claim in an evidence file (one object or a list) on the trust ladder; prints JSON. Exit 0 or 9."""
    data = _read_json(Path(args.evidence), "trust evidence")
    items = data if isinstance(data, list) else [data]
    try:
        assessments = [formal_trust.assess(item) for item in items]
    except ValueError as exc:
        raise CliError(str(exc), formal_status.EXIT_REFUSAL) from exc
    print(
        json.dumps(
            {"claim_trust": assessments, "mandatory_relays": formal_trust.relays(assessments)},
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def search_forks(args: argparse.Namespace) -> int:
    """Audits derivation pivots against closed search forks ('roads not taken') to flag unmotivated jumps."""
    from python.discovery.search_fork_auditor import ForkVerdict, SearchForkAuditor, SearchForkAuditSpec

    raw = _read_json(Path(args.spec), "search-fork spec")
    if args.require_motivated:
        raw = {**raw, "require_motivated_jumps": True}
    try:
        spec = SearchForkAuditSpec.from_dict(raw)
        report = SearchForkAuditor.audit(spec)
    except ValueError as exc:
        raise CliError(str(exc), formal_status.EXIT_REFUSAL) from exc

    output = report.to_dict()
    if args.out:
        _write_json(Path(args.out), output)
    print(json.dumps(output, indent=2, ensure_ascii=False))
    if report.verdict == ForkVerdict.BROKEN_FORK_PROVENANCE:
        return formal_status.EXIT_REFUSAL
    if not report.passed:
        return 1
    return 0


def exactness_bailout(args: argparse.Namespace) -> int:
    """Verifies fast numeric/compiled results against exact Python arithmetic with automatic bailout."""
    from python.discovery.exactness_bailout_guard import ExactnessBailoutGuard, ExactnessVerdict

    raw = _read_json(Path(args.spec), "exactness bailout spec")
    if not isinstance(raw, dict):
        raise CliError("exactness bailout spec must be a JSON object", formal_status.EXIT_REFUSAL)
    if args.reject_on_bailout:
        raw = {**raw, "reject_on_bailout": True}
    try:
        report = ExactnessBailoutGuard.audit(raw)
    except (TypeError, ValueError) as exc:
        raise CliError(str(exc), formal_status.EXIT_REFUSAL) from exc

    output = report.to_dict()
    if args.out:
        _write_json(Path(args.out), output)
    print(json.dumps(output, indent=2, ensure_ascii=False))
    if report.verdict in (
        ExactnessVerdict.REJECTED_FAST_PATH_UNVERIFIED_MISMATCH,
        ExactnessVerdict.INVALID_OR_NONFINITE_INPUT,
    ):
        return formal_status.EXIT_REFUSAL
    return 0


def determinism_check(args: argparse.Namespace) -> int:
    """Runs the CDS-1 cross-platform numeric & bitwise determinism conformance suite."""
    from python.discovery.determinism_conformance import CDS1RunSpec, DeterminismConformanceRunner

    payload: Dict[str, Any] = {}
    if getattr(args, "spec", None):
        raw = _read_json(Path(args.spec), "CDS-1 spec")
        if not isinstance(raw, dict):
            raise CliError("CDS-1 spec must be a JSON object", formal_status.EXIT_REFUSAL)
        payload = raw
    try:
        report = DeterminismConformanceRunner.run(CDS1RunSpec.from_dict(payload))
    except (TypeError, ValueError) as exc:
        raise CliError(str(exc), formal_status.EXIT_REFUSAL) from exc

    output = report.to_dict()
    if args.out:
        _write_json(Path(args.out), output)
    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0 if report.all_passed else formal_status.EXIT_REFUSAL


def counterexample(args: argparse.Namespace) -> int:
    """Audits a claimed constructive counterexample for witness soundness and statement invariance."""
    from python.discovery.counterexample_gate import CounterexampleStatementGate

    raw = _read_json(Path(args.spec), "counterexample audit spec")
    if not isinstance(raw, dict):
        raise CliError("counterexample audit spec must be a JSON object", formal_status.EXIT_REFUSAL)
    if args.require_kernel:
        raw = {**raw, "require_kernel": True}
    try:
        report = CounterexampleStatementGate.audit_payload(raw)
    except (TypeError, ValueError) as exc:
        raise CliError(str(exc), formal_status.EXIT_REFUSAL) from exc

    output = report.to_dict()
    if args.out:
        _write_json(Path(args.out), output)
    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0 if report.passed else formal_status.EXIT_REFUSAL


def residual_equiv(args: argparse.Namespace) -> int:
    """Audits claimed equation/model reductions for omitted symbolic residuals and degenerate examples."""
    from python.discovery.residual_equivalence_gate import ResidualEquivalenceAuditor

    raw = _read_json(Path(args.spec), "residual equivalence spec")
    if not isinstance(raw, dict):
        raise CliError("residual equivalence spec must be a JSON object", formal_status.EXIT_REFUSAL)
    try:
        report = ResidualEquivalenceAuditor.audit_payload(raw)
    except (TypeError, ValueError) as exc:
        raise CliError(str(exc), formal_status.EXIT_REFUSAL) from exc

    output = report.to_dict()
    if args.out:
        _write_json(Path(args.out), output)
    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0 if report.passed else formal_status.EXIT_REFUSAL


def state_update_equiv(args: argparse.Namespace) -> int:
    """Audits differential return & state-mutation equivalence between reference and refactored kernels."""
    from python.discovery.state_update_equivalence import StateUpdateEquivalenceAuditor

    raw = _read_json(Path(args.spec), "state-update equivalence spec")
    if not isinstance(raw, dict):
        raise CliError("state-update equivalence spec must be a JSON object", formal_status.EXIT_REFUSAL)
    try:
        report = StateUpdateEquivalenceAuditor.audit_payload(raw)
    except (TypeError, ValueError) as exc:
        raise CliError(str(exc), formal_status.EXIT_REFUSAL) from exc

    output = report.to_dict()
    if args.out:
        _write_json(Path(args.out), output)
    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0 if report.passed else formal_status.EXIT_REFUSAL


def spec_first_check(args: argparse.Namespace) -> int:
    """Enforces Spec-First & Anti-Swarm-Bloat pre-flight contract before multi-agent launches."""
    from python.discovery.epistemic_funnel_gate import SwarmExecutionContract, verify_spec_first_swarm

    raw = _read_json(Path(args.spec), "swarm execution contract")
    if not isinstance(raw, dict):
        raise CliError("swarm execution contract must be a JSON object", formal_status.EXIT_REFUSAL)
    try:
        output = verify_spec_first_swarm(SwarmExecutionContract.from_dict(raw))
    except (TypeError, ValueError) as exc:
        raise CliError(str(exc), formal_status.EXIT_REFUSAL) from exc

    if args.out:
        _write_json(Path(args.out), output)
    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0 if output["passed"] else formal_status.EXIT_REFUSAL


def complexity_seam(args: argparse.Namespace) -> int:
    """Audits complexity proof seams, barrier evasion accounts, asymptotic crossovers, and streaming transcripts."""
    from python.discovery.complexity_seam_and_barrier_gate import ComplexitySeamAndBarrierAuditor

    raw = _read_json(Path(args.spec), "complexity seam audit spec")
    if not isinstance(raw, dict):
        raise CliError("complexity seam audit spec must be a JSON object", formal_status.EXIT_REFUSAL)
    if args.transcript:
        raw = {**raw, "transcript_jsonl_path": str(args.transcript)}
    try:
        report = ComplexitySeamAndBarrierAuditor.audit_payload(raw)
    except (TypeError, ValueError, FileNotFoundError) as exc:
        raise CliError(str(exc), formal_status.EXIT_REFUSAL) from exc

    output = report.to_dict()
    if args.out:
        _write_json(Path(args.out), output)
    print(json.dumps(output, indent=2, ensure_ascii=False))
    return 0 if report.passed else formal_status.EXIT_REFUSAL


def _record_run(
    request: Dict[str, Any], args: argparse.Namespace, subcommand: str, clients: Optional[Dict[str, Any]] = None
) -> int:
    """Computes a request and writes its request, response and sidecar records."""
    thresholds = _thresholds_from_flags(args.threshold)
    if request["input_kind"] == "prose":
        from python.discovery.formalizer import build_messages

        request["formalizer_messages"] = build_messages(request["prose"], request["variable_schema"])
        if clients is None:
            try:
                clients = formalizer_clients()
            except ValueError:
                clients = {}
    name = args.name or f"F-{formal_provenance.sha256_canonical(request)[:12]}"
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    paths = {kind: out / f"{name}.{kind}.json" for kind in ("request", "response", "meta")}
    if paths["meta"].exists() and not args.overwrite:
        raise CliError(
            f"{paths['meta']} already exists; choose another --name or --out, or pass --overwrite.",
            formal_status.EXIT_REFUSAL,
        )
    started = formal_provenance.utc_now()
    with formal_thresholds.using(thresholds):
        response = formal_pipeline.compute(request, clients=clients)
        threshold_record = thresholds.record()
    exception = response.pop("_exception", None)
    _write_json(paths["request"], request)
    _write_json(paths["response"], response)
    endpoint = None
    if request["input_kind"] == "prose":
        endpoint = (os.getenv("FORMALIZER_BASE_URL") or "http://localhost:11434/v1").rstrip("/")
    warnings = [response["reason"]] if response["reason"] else []
    trust_block = _trust_block(request, response)
    relays = response["mandatory_relays"] + trust_block["relays"]
    sidecar = {
        "schema": SIDECAR_SCHEMA,
        "tool": TOOL,
        "subcommand": subcommand,
        "work_order_id": os.getenv("CORESEARCHER_WORK_ORDER") or None,
        "cli_version": formal_provenance.engine_version(),
        "cli_integrity": cli_integrity(),
        "env_version": env_version(),
        "interpreter": sys.executable,
        "endpoint": endpoint,
        "parameters": {
            k: v
            for k, v in request.items()
            if k
            not in (
                "hypothesis",
                "rivals",
                "formalizer_messages",
                "source",
                "spec",
                "claim_evidence",
                "files",
                "registry",
                "citations",
                "fidelity_spec",
                "freeze",
            )
        },
        **threshold_record,
        "timestamp": started,
        "completed": formal_provenance.utc_now(),
        "outputs": [_output_entry(paths["request"]), _output_entry(paths["response"])],
        "formal_status": response["formal_status"],
        "warnings": warnings + [r["message"] for r in relays],
        "mandatory_relays": relays,
        "claim_trust": trust_block["claim_trust"],
        "capability_state": capability_state(),
    }
    if trust_block["obligation_ledger"] is not None:
        sidecar["obligation_ledger"] = trust_block["obligation_ledger"]
    _write_json(paths["meta"], sidecar)
    for kind in ("request", "response", "meta"):
        print(paths[kind])
    if response["formal_status"] != FormalStatus.DECIDED.value:
        print(f"{response['formal_status']}: {response['reason']}", file=sys.stderr)
    return formal_status.exit_code(FormalStatus(response["formal_status"]), exception)


# ---------------------------------------------------------------------------
# formal analyze
# ---------------------------------------------------------------------------


def _strip_volatile(data: Any) -> Any:
    """Recursively drops the volatile provenance fields, so two records compare on what they found."""
    if isinstance(data, dict):
        return {
            k: _strip_volatile(v)
            for k, v in data.items()
            if k not in VOLATILE_ANALYSIS_FIELDS and k not in formal_provenance.VOLATILE_FIELDS
        }
    if isinstance(data, list):
        return [_strip_volatile(v) for v in data]
    return data


def comparable(record: Dict[str, Any]) -> Dict[str, Any]:
    return _strip_volatile(record)


def _compare_with_run(run_response: Dict[str, Any], response: Dict[str, Any]) -> Dict[str, Any]:
    """Report-by-report comparison of the run's response and the recomputed one, on comparable fields."""
    mismatches: List[str] = []
    if run_response.get("formal_status") != response["formal_status"]:
        mismatches.append(
            f"formal_status: run {run_response.get('formal_status')} != analyze {response['formal_status']}"
        )
    try:
        before = formal_pipeline.report_digests(run_response)
    except (KeyError, TypeError) as exc:
        raise CliError(f"The run's response is not a formal response ({exc}).", formal_status.EXIT_ARTIFACT) from exc
    after = formal_pipeline.report_digests(response)
    if [d["report"] for d in before] != [d["report"] for d in after]:
        mismatches.append("The set of reports differs between run and analyze.")
    for b, a in zip(before, after):
        for key in ("input_sha256", "output_sha256", "threshold_set"):
            if b[key] != a[key]:
                mismatches.append(f"{b['report']}.{key}: run {b[key]} != analyze {a[key]}")
    same_bytes = formal_provenance.canonical(
        comparable(_without_exception(run_response))
    ) == formal_provenance.canonical(comparable(_without_exception(response)))
    if not same_bytes and not mismatches:
        mismatches.append("The responses differ outside the report digests.")
    return {
        "reproduces_run": not mismatches,
        "reports_compared": len(after),
        "mismatches": mismatches,
    }


def _without_exception(response: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in response.items() if k != "_exception"}


def _resolve_meta(target: str) -> Path:
    path = Path(target)
    if path.name.endswith(".meta.json"):
        return path
    for suffix in (".response.json", ".request.json", ".analysis.json"):
        if path.name.endswith(suffix):
            return path.with_name(path.name[: -len(suffix)] + ".meta.json")
    return path.with_name(path.name + ".meta.json")


def analyze(args: argparse.Namespace) -> int:
    """Phase 2: offline, deterministic re-analysis of a stored run."""
    meta_path = _resolve_meta(args.target)
    sidecar = _read_json(meta_path, "sidecar")
    if not isinstance(sidecar, dict) or sidecar.get("schema") != SIDECAR_SCHEMA:
        raise CliError(f"{meta_path} is not a coresearcher formal sidecar.", formal_status.EXIT_ARTIFACT)
    files: Dict[str, Path] = {}
    for entry in sidecar.get("outputs", []):
        path = meta_path.parent / entry["path"]
        if not path.is_file():
            raise CliError(f"Declared output {path} is missing.", formal_status.EXIT_ARTIFACT)
        digest = formal_provenance.sha256_bytes(path.read_bytes())
        if digest != entry["sha256"]:
            raise CliError(
                f"{path.name} does not match its recorded sha256 ({digest} != {entry['sha256']}); it changed since run.",
                formal_status.EXIT_ARTIFACT,
            )
        files[path.name.rsplit(".", 2)[-2]] = path
    if set(files) != {"request", "response"}:
        raise CliError(f"{meta_path} must declare a request and a response output.", formal_status.EXIT_ARTIFACT)
    request = _read_json(files["request"], "request")
    run_response = _read_json(files["response"], "response")
    thresholds = _thresholds_from_flags(args.threshold)
    stored = run_response.get("formalizer") or {}
    if request.get("input_kind") == "prose" and not stored.get("raw_outputs"):
        raise CliError(
            "The run stored no formalizer outputs (it did not reach the gate); there is nothing to re-analyze offline.",
            formal_status.EXIT_ARTIFACT,
        )
    with formal_thresholds.using(thresholds), offline():
        response = formal_pipeline.compute(
            request, clients=None, raw_outputs=stored.get("raw_outputs"), specs=stored.get("specs")
        )
    exception = response.pop("_exception", None)
    comparison = _compare_with_run(run_response, response)
    trust_block = _trust_block(request, response)
    comparison["thresholds_match_run"] = sidecar.get("thresholds_applied") == thresholds.applied()
    record: Dict[str, Any] = {
        "record_type": "analysis",
        "schema": ANALYSIS_SCHEMA,
        "source": files["response"].name,
        "source_sha256": formal_provenance.sha256_bytes(files["response"].read_bytes()),
        "request": files["request"].name,
        "request_sha256": formal_provenance.sha256_bytes(files["request"].read_bytes()),
        "sidecar": meta_path.name,
        "cli_version": formal_provenance.engine_version(),
        "cli_integrity": cli_integrity(),
        "env_version": env_version(),
        "timestamp": formal_provenance.utc_now(),
        **thresholds.record(),
        "metrics": formal_pipeline.metrics(response),
        "formal_status": response["formal_status"],
        "verdict": formal_pipeline.verdict(response),
        "assessment": {
            "formal_status": response["formal_status"],
            "reason": response["reason"],
            **comparison,
        },
        "mandatory_relays": response["mandatory_relays"] + trust_block["relays"],
        "claim_trust": trust_block["claim_trust"],
        **({"obligation_ledger": trust_block["obligation_ledger"]} if trust_block["obligation_ledger"] else {}),
        "reports": response["reports"],
        "formalization_gate": response["formalization_gate"],
        "lean": response["lean"],
        "written_by": os.getenv("CORESEARCHER_AGENT") or "unattributed",
        "work_order_id": os.getenv("CORESEARCHER_WORK_ORDER") or None,
        "capability_state": capability_state(),
    }
    out = Path(args.out) if args.out else meta_path.with_name(meta_path.name[: -len(".meta.json")] + ".analysis.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists() and not args.overwrite:
        existing = None
        with contextlib.suppress(OSError, ValueError):
            existing = json.loads(out.read_text(encoding="utf-8"))
        if isinstance(existing, dict) and comparable(existing) == comparable(
            json.loads(json.dumps(record, default=str))
        ):
            print(out)
            print(f"{out.name} already holds an identical analysis; left as it is.", file=sys.stderr)
            return _analysis_exit(response, comparison, exception)
        who = existing.get("written_by", "an earlier run") if isinstance(existing, dict) else "an unreadable file"
        raise CliError(
            f"{out} already holds a different analysis (by {who}). Write this one elsewhere with --out and compare "
            "the two, or pass --overwrite if replacing it is what you mean. Two verdicts that disagree are evidence; "
            "one silently replaced is not.",
            formal_status.EXIT_REFUSAL,
        )
    _write_json(out, record)
    print(out)
    flat = [f"{k}={v}" for k, v in record["verdict"].items() if not isinstance(v, dict)]
    lint = record["verdict"].get("lean_lint")
    if lint:
        flat += [f"lean_lint.{k}={v}" for k, v in lint.items()]
    audit = record["verdict"].get("manuscript_audit")
    if audit:
        flat += [f"manuscript_audit.{k}={v}" for k, v in audit.items()]
    summary = ", ".join(flat) or "no verdict"
    print(f"{record['formal_status']} ({summary}); reproduces_run={comparison['reproduces_run']}")
    return _analysis_exit(response, comparison, exception)


def _analysis_exit(response: Dict[str, Any], comparison: Dict[str, Any], exception) -> int:
    if not comparison["reproduces_run"] and comparison["thresholds_match_run"]:
        print("The analysis does not reproduce the run under the same thresholds.", file=sys.stderr)
        return formal_status.EXIT_NOT_REPRODUCED
    return formal_status.exit_code(FormalStatus(response["formal_status"]), exception)


# ---------------------------------------------------------------------------
# formal doctor
# ---------------------------------------------------------------------------


def doctor(args: argparse.Namespace) -> int:
    """Which formal capabilities are present. Exit 0 when z3 works (offline analysis is possible), else 8."""
    report: Dict[str, Any] = {"cli_version": formal_provenance.engine_version(), "env_version": env_version()}
    z3_ok = False
    try:
        import z3

        solver = z3.Solver()
        x = z3.Real("x")
        solver.add(x > 0, x < 1)
        z3_ok = solver.check() == z3.sat
        report["z3"] = {"status": "available" if z3_ok else "broken", "version": z3.get_version_string()}
    except ImportError as exc:
        report["z3"] = {"status": "unavailable", "detail": str(exc)}
    lean = _lean_binary()
    if lean:
        try:
            out = subprocess.run([lean, "--version"], capture_output=True, text=True, timeout=30)
            version = (out.stdout or out.stderr).strip().splitlines()[0] if (out.stdout or out.stderr) else ""
        except (OSError, subprocess.SubprocessError) as exc:
            version = f"could not run: {type(exc).__name__}"
        report["lean"] = {
            "status": "available",
            "binary": lean,
            "version": version,
            "note": "Theorems are still NOT_KERNEL_CHECKED until compiled against Mathlib (formal_lean.py).",
        }
    else:
        report["lean"] = {"status": "unavailable", "note": "Lean theorems stay NOT_KERNEL_CHECKED."}
    models = [m.strip() for m in os.getenv("FORMALIZER_GATE_MODELS", "").split(",") if m.strip()]
    if os.getenv("FORMALIZER_MODEL"):
        models = models or [os.environ["FORMALIZER_MODEL"]]
    from python.discovery.formalizer import prompt_fingerprint

    formalizer: Dict[str, Any] = {
        "status": "configured" if models else "unconfigured",
        "models": models,
        "base_url": (os.getenv("FORMALIZER_BASE_URL") or "http://localhost:11434/v1").rstrip("/"),
        **prompt_fingerprint(),
    }
    if not models:
        formalizer["note"] = "Prose requests are BLOCKED; formal objects are still evaluated."
    if args.probe and models:
        import httpx

        try:
            httpx.get(f"{formalizer['base_url']}/models", timeout=5).raise_for_status()
            formalizer["endpoint"] = "reachable"
        except Exception as exc:  # Any transport or HTTP failure.
            formalizer["endpoint"] = f"unreachable ({type(exc).__name__})"
    report["formalizer"] = formalizer
    try:
        thresholds = formal_thresholds.active()
        override = formal_thresholds.find_override_file()
        report["thresholds"] = {
            **thresholds.record(),
            "override_file": str(override) if override else None,
        }
    except formal_thresholds.ThresholdError as exc:
        report["thresholds"] = {"status": "blocked", "detail": str(exc)}
    report["relay_codes"] = sorted(formal_status.RELAY_CODES)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if z3_ok else formal_status.EXIT_DEPENDENCY


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------


def add_parser(subparsers) -> None:
    p_formal = subparsers.add_parser("formal", help="Formal hypotheses: two-phase run/analyze with provenance")
    sub = p_formal.add_subparsers(dest="formal_command")

    p_run = sub.add_parser("run", help="Phase 1: formalize (if prose) and evaluate; write request, response, sidecar")
    source = p_run.add_mutually_exclusive_group(required=True)
    source.add_argument("--hypothesis", help="Formal hypothesis JSON file")
    source.add_argument("--prose", help="Hypothesis in prose (calls the formalizer and the self-consistency gate)")
    source.add_argument("--prose-file", help="File with the hypothesis in prose")
    p_run.add_argument("--hypothesis-id", default="H", help="Id given to a formalized hypothesis")
    p_run.add_argument("--variable-schema", help="JSON file with the variables the formalizer must use")
    p_run.add_argument("--rival", action="append", help="Rival formal hypothesis JSON file (repeatable)")
    p_run.add_argument("--consequence", action="append", help="Predicate to check for entailment (repeatable)")
    p_run.add_argument("--observations", help="JSON file with a list of observations")
    p_run.add_argument("--max-examples", type=int, default=5)
    p_run.add_argument("--backend", default="auto", choices=("auto", "enumeration", "smt"))
    p_run.add_argument("--samples", type=int, default=None, help="Formalizer samples (default: gate_samples)")
    p_run.add_argument("--lean", action="store_true", help="Also state each consequence as a Lean 4 theorem")
    p_run.add_argument(
        "--default-probes",
        action="store_true",
        help="Also probe generic trivial witnesses (variables at zero or at a bound); advisory, never a verdict",
    )
    p_run.add_argument("--claim-evidence", help="JSON file mapping a claim to its audit, kernel check, reproductions")
    p_run.add_argument(
        "--citations",
        help="JSON list of cited-result uses: {entry_id | entry, version, conventions, context, source} (ADR-083)",
    )
    p_run.add_argument("--registry", help="Registry store for --citations (default: CORESEARCHER_REGISTRY_PATH)")
    p_run.add_argument("--fidelity-spec", help="Fidelity spec JSON: the prose's range vs the formal range (ADR-070)")
    p_run.add_argument("--freeze", help="Id of the frozen acceptance criteria this run must match (ADR-085)")
    p_run.add_argument("--freeze-sha256", help="The SHA-256 the freeze must have (default: the stored one)")
    p_run.add_argument("--freeze-store", help="Freeze store (default: CORESEARCHER_FREEZE_PATH or .coresearcher/)")
    p_run.add_argument("--threshold", action="append", help="Override a threshold for this run: KEY=VALUE")
    p_run.add_argument("--out", default=os.path.join("raw", "formal"), help="Output directory")
    p_run.add_argument("--name", default=None, help="Artifact base name (default: digest of the request)")
    p_run.add_argument("--overwrite", action="store_true", help="Replace an existing run with the same name")

    p_an = sub.add_parser("analyze", help="Phase 2: offline, deterministic re-analysis of a stored run")
    p_an.add_argument("target", help="The run's .meta.json (or its base path)")
    p_an.add_argument("--threshold", action="append", help="Re-analyze under a changed threshold: KEY=VALUE")
    p_an.add_argument("--out", default=None, help="Analysis path (default: next to the sidecar)")
    p_an.add_argument("--overwrite", action="store_true", help="Replace a differing existing analysis")

    def _two_phase(p) -> None:
        p.add_argument("--threshold", action="append", help="Override a threshold for this run: KEY=VALUE")
        p.add_argument("--out", default=os.path.join("raw", "formal"), help="Output directory")
        p.add_argument("--name", default=None, help="Artifact base name (default: digest of the request)")
        p.add_argument("--overwrite", action="store_true", help="Replace an existing run with the same name")

    p_fid = sub.add_parser("fidelity", help="Phase 1: paper range vs formal range of a theorem (ADR-070, ADR-080)")
    p_fid.add_argument("--spec", required=True, help="Fidelity spec JSON: theorem, parameters, paper, lean, ...")
    p_fid.add_argument("--integer-values", help="JSON {param: [values]} for a cross-check through compare")
    _two_phase(p_fid)

    p_lint = sub.add_parser("lean-lint", help="Phase 1: junk-value lint of a Lean statement file (ADR-070, ADR-080)")
    p_lint.add_argument("--file", required=True, help="Lean source file")
    p_lint.add_argument("--reviews", help="JSON list of {theorem, kind, line, note} review notes")
    _two_phase(p_lint)

    p_ms = sub.add_parser(
        "manuscript", help="Phase 1: citation gate and import obligations of a LaTeX manuscript (ADR-077, ADR-082)"
    )
    p_ms.add_argument("--dir", required=True, help="Directory holding the manuscript's .tex, .bib and .bbl sources")
    p_ms.add_argument("--registry", help="JSON list of cited results with hypotheses as literal phrases")
    p_ms.add_argument("--manuscript-status", help="JSON {manuscript: status} of withdrawn or corrected companions")
    p_ms.add_argument("--collection", help="Directory whose subdirectories are the collection's manuscripts")
    p_ms.add_argument("--claim", help="The manuscript's main claim, for the trust-ladder view")
    _two_phase(p_ms)

    p_trust = sub.add_parser("trust", help="Grade claims on the trust ladder from recorded evidence (ADR-080)")
    p_trust.add_argument("--evidence", required=True, help="JSON evidence object, or a list of them")

    p_sf = sub.add_parser(
        "search-forks",
        help="Audit derivation pivots against closed search forks ('roads not taken') for unmotivated jumps",
    )
    p_sf.add_argument("--spec", required=True, help="JSON SearchForkAuditSpec file")
    p_sf.add_argument("--require-motivated", action="store_true", help="Fail if any auxiliary jump lacks a closed fork")
    p_sf.add_argument("--out", default=None, help="Optional output JSON report path")

    p_eb = sub.add_parser(
        "exactness-bailout",
        help="Verify fast numeric/compiled results against exact Python arithmetic with automatic bailout",
    )
    p_eb.add_argument("--spec", required=True, help="JSON exactness spec (expression, linear fit, or reduction)")
    p_eb.add_argument(
        "--reject-on-bailout",
        action="store_true",
        help="Reject rather than recover when the fast path requires exact bailout",
    )
    p_eb.add_argument("--out", default=None, help="Optional output JSON report path")

    p_dc = sub.add_parser(
        "determinism-check",
        help="Run the CDS-1 bitwise & numeric determinism conformance suite across reduction, IEEE-754, and intervals",
    )
    p_dc.add_argument("--spec", default=None, help="Optional JSON CDS1RunSpec filter file")
    p_dc.add_argument("--out", default=None, help="Optional output JSON report path")

    p_ce = sub.add_parser(
        "counterexample",
        help="Audit a claimed counterexample for constructive witness soundness and statement invariance",
    )
    p_ce.add_argument("--spec", required=True, help="JSON CounterexampleAuditSpec file")
    p_ce.add_argument("--require-kernel", action="store_true", help="Require verified Lean kernel_check record")
    p_ce.add_argument("--out", default=None, help="Optional output JSON report path")

    p_re = sub.add_parser(
        "residual-equiv",
        help="Audit claimed equation reductions for omitted symbolic residuals and degenerate examples",
    )
    p_re.add_argument("--spec", required=True, help="JSON EquivalenceReductionSpec file")
    p_re.add_argument("--out", default=None, help="Optional output JSON report path")

    p_su = sub.add_parser(
        "state-update-equiv",
        help="Audit differential return and state-mutation equivalence between reference and refactored routines",
    )
    p_su.add_argument("--spec", required=True, help="JSON StateUpdateEquivalenceSpec file")
    p_su.add_argument("--out", default=None, help="Optional output JSON report path")

    p_sf2 = sub.add_parser(
        "spec-first-check",
        help="Audit Spec-First & Anti-Swarm-Bloat contract before multi-agent execution",
    )
    p_sf2.add_argument("--spec", required=True, help="JSON SwarmExecutionContract file")
    p_sf2.add_argument("--out", default=None, help="Optional output JSON report path")

    p_cs = sub.add_parser(
        "complexity-seam",
        help="Audit complexity proof lemma seams, barrier evasion accounting, scaling crossovers, and transcripts",
    )
    p_cs.add_argument("--spec", required=True, help="JSON ComplexityProofAuditSpec file")
    p_cs.add_argument("--transcript", default=None, help="Optional JSONL transcript file to stream-audit")
    p_cs.add_argument("--out", default=None, help="Optional output JSON report path")

    p_doc = sub.add_parser("doctor", help="Report z3, Lean and formalizer availability and the thresholds in force")
    p_doc.add_argument("--probe", action="store_true", help="Also contact the formalizer endpoint")


def main(args: argparse.Namespace) -> int:
    commands = {
        "run": run,
        "analyze": analyze,
        "doctor": doctor,
        "fidelity": fidelity,
        "lean-lint": lean_lint,
        "manuscript": manuscript,
        "trust": trust,
        "search-forks": search_forks,
        "exactness-bailout": exactness_bailout,
        "determinism-check": determinism_check,
        "counterexample": counterexample,
        "residual-equiv": residual_equiv,
        "state-update-equiv": state_update_equiv,
        "spec-first-check": spec_first_check,
        "complexity-seam": complexity_seam,
    }
    if not getattr(args, "formal_command", None):
        print(
            "usage: coresearcher formal {run,analyze,fidelity,lean-lint,manuscript,trust,search-forks,exactness-bailout,determinism-check,counterexample,residual-equiv,state-update-equiv,spec-first-check,complexity-seam,doctor} ...",
            file=sys.stderr,
        )
        return 2
    try:
        return commands[args.formal_command](args)
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.code
    except formal_thresholds.ThresholdError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return formal_status.EXIT_THRESHOLD
