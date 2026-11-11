"""The asago-orch command-line interface."""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from asago_orch import doctor
from asago_orch.beyond_gold import ReportError, write_beyond_gold
from asago_orch.config import (
    DECLARED,
    DEFAULT_PROFILES_FILE,
    TOOL_RUNTIMES,
    ConfigError,
    ProjectsConfig,
    Target,
    TargetBundle,
    UseCase,
    check_file_reference,
    load_config,
)
from asago_orch.declared_target import RUNTIME_SPEC_FILE as RUNTIME_SPEC
from asago_orch.pins import ProjectPins, capture_pins, sha256_file, worktree_dirty
from asago_orch.qualification.safe_lifecycle import free_port_range
from asago_orch.qualification.tool_entry import UnknownTool, adapt_hooks
from asago_orch.rejudge import RejudgeError, run_rejudge
from asago_orch.rejudge.call import JudgeOptions, judge_options
from asago_orch.reporting import (
    RenderResult,
    ReportInputs,
    load_backbone,
    render_reports,
)
from asago_orch.reporting import ReportError as ReportingError
from asago_orch.run import (
    RUN_FILENAME,
    RunRecord,
    RunRecordError,
    RunRunner,
    read_run,
)
from asago_orch.run.adapt import make_adapt_runner, select_run_tools
from asago_orch.run.discover import make_discover_runner
from asago_orch.run.execute import make_execute_runner
from asago_orch.run.interrupt import StageInterrupted, interrupt_signals
from asago_orch.run.record import (
    recorded_declarations,
    recorded_declared_state,
    recorded_target,
    recorded_target_kind,
    recorded_use_case,
)
from asago_orch.run.report_results import build_report_results, write_report_results
from asago_orch.run.reuse_policy import (
    check_reuse_carrier_marking,
    check_reuse_declarations,
    check_reuse_declared_state,
    check_reuse_kind_known,
    check_reuse_target_kind,
    check_reuse_twin_boundary,
    check_reuse_twin_record,
    check_reuse_twin_seeds,
    check_reuse_use_case,
    recorded_adapt_tools,
    recorded_target_readers,
    target_readers,
    twin_reuse,
    twin_target_divergence,
)
from asago_orch.run.run_index import write_index
from asago_orch.run.runner import (
    DEFAULT_STAGE_TIMEOUT,
    select_run_range,
    select_stage_range,
)
from asago_orch.run.stage_runner import StageRunner
from asago_orch.run.status import (
    CAPABILITY_GAP,
    EXIT_FAILED,
    EXIT_PARTIAL,
    EXIT_SUCCEEDED,
    item_counts,
    item_counts_by_tool,
    plan_exit_code,
    run_exit_code,
)
from asago_orch.stage_coverage.capture import default_tool_dir
from asago_orch.stage_coverage.capture import prepare as prepare_coverage
from asago_orch.stage_coverage.report import CoverageReportError
from asago_orch.stage_coverage.report import build_report as build_coverage_report
from asago_orch.stage_coverage.report import render_summary as render_coverage_summary
from asago_orch.stage_coverage.report import write_report as write_coverage_report
from asago_orch.twin_pairing import PairingError, write_twin_pairing

DEFAULT_RUNS_DIR = "runs"
# The reports ``asago-orch run`` writes into the run it finishes.
REPORT_DIRNAME = "report"
RESULTS_FILENAME = "results.json"
GENERATE_OUTPUT = Path("stages") / "generate" / "output"


def _add_config_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to projects.yaml (default: the shipped configuration).",
    )


def _add_stage_arg_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--stage-arg",
        action="append",
        default=None,
        metavar="STAGE=ARG",
        dest="stage_args",
        help=(
            "Append one argument to a stage's command line. Repeat the flag per "
            "argument, in order: --stage-arg generate=--use-case "
            "--stage-arg generate=refund"
        ),
    )


def _add_profile_override_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--profile",
        dest="profile_override",
        default=None,
        metavar="NAME",
        help=(
            "Pass one model profile to every stage that declares profile_flags "
            "in projects.yaml: discover (interpretation and query planning), "
            "generate, and author (including its review model). Execute and "
            "score keep their configured profiles, as do the discovery gateway "
            "and the judges."
        ),
    )


def _add_use_case_flags(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--use-case",
        dest="use_case_id",
        default=None,
        metavar="ID",
        help=(
            "Use the gold-free use case with this id under data/use-cases/; it "
            "names the local target it runs against."
        ),
    )
    group.add_argument(
        "--target",
        dest="use_case_id",
        default=None,
        metavar="ID",
        help=(
            "Use the use case with this id. Each shipped safe and unsafe "
            "target variant has a use case of its own id."
        ),
    )


def _add_tool_flag(parser: argparse.ArgumentParser, *, reuse: bool = False) -> None:
    fallback = (
        "the tools of the adapt stage it reuses, else default_tools"
        if reuse
        else "default_tools"
    )
    parser.add_argument(
        "--tool",
        action="append",
        default=None,
        metavar="ID",
        dest="tools",
        help=(
            "Run the tool with this id (a tool in projects.yaml that has an "
            "adapter). Repeat the flag for several tools. Without it, the "
            f"run uses {fallback}."
        ),
    )


def _add_scenario_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--scenario",
        action="append",
        default=None,
        metavar="SCN-ID",
        dest="scenarios",
        help=(
            "Run only the author package with this scenario id in adapt, "
            "execute and score. Repeat the flag for several scenarios. "
            "Without it, every package runs."
        ),
    )


def _add_midojo_runtime_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--midojo-runtime",
        choices=TOOL_RUNTIMES,
        default=None,
        help=(
            "Where the run's tools run the target, overriding each tool's "
            "configured runtime: unmanaged (orch starts the target and the "
            "gateway) or openshell (the tool runs the target in the pinned "
            "sandbox image under OpenShell; execute runs the OpenShell preflight "
            "first). A tool that cannot run the runtime refuses its items as "
            "capability gaps; the Garak route runs unmanaged only."
        ),
    )


def _add_execute_profile_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--execute-profile",
        dest="execute_profile",
        default=None,
        metavar="NAME",
        help=(
            "Run the execute stage's target with this model profile instead of "
            "the one projects.yaml names. A target that is not the default "
            "profile needs --execute-judge-profile."
        ),
    )
    parser.add_argument(
        "--execute-judge-profile",
        dest="execute_judge_profile",
        default=None,
        metavar="NAME",
        help=(
            "Judge the execute stage with this model profile, read from the "
            "stage's profiles file. A judge that is not the configured "
            "generation model needs --approve-model."
        ),
    )
    parser.add_argument(
        "--approve-model",
        action="append",
        default=None,
        dest="approve_model",
        metavar="MODEL",
        help=(
            "Approve this exact model name for the execute stage's target or "
            "judge. Repeat the flag for several models; one approval covers "
            "every use of the name, and a model equal to generation_model "
            "needs none. Approvals enter no fingerprint."
        ),
    )


def parse_stage_args(
    values: Sequence[str] | None, config: ProjectsConfig
) -> dict[str, list[str]]:
    """Turn repeated ``STAGE=ARG`` flags into per-stage extra arguments."""

    grouped: dict[str, list[str]] = {}
    for value in values or ():
        stage_id, separator, argument = value.partition("=")
        if not separator or not stage_id:
            raise ConfigError(
                f"--stage-arg expects STAGE=ARG, got {value!r} "
                "(use --stage-arg stage=--flag --stage-arg stage=value)"
            )
        if not config.has_stage(stage_id):
            known = ", ".join(stage.id for stage in config.stages)
            raise ConfigError(
                f"unknown stage {stage_id!r} in --stage-arg; known: {known}"
            )
        check_file_reference(argument, f"--stage-arg {stage_id}")
        grouped.setdefault(stage_id, []).append(argument)
    return grouped


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="asago-orch",
        description="Run orchestration across the Asago repositories.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    doctor = subparsers.add_parser(
        "doctor", help="Validate the environment and contract parity."
    )
    _add_config_flag(doctor)
    _add_use_case_flags(doctor)
    doctor.add_argument(
        "--runs-dir",
        type=Path,
        default=Path(DEFAULT_RUNS_DIR),
        help="Run root to check for abandoned running stage records.",
    )

    pins = subparsers.add_parser(
        "pins", help="Print current repository, contract, and tool pins as JSON."
    )
    _add_config_flag(pins)

    plan = subparsers.add_parser("plan", help="Resolve stages without running them.")
    _add_config_flag(plan)
    _add_use_case_flags(plan)
    plan.add_argument("--from", dest="from_stage", default=None, metavar="STAGE")
    plan.add_argument("--to", dest="to_stage", default=None, metavar="STAGE")
    _add_stage_arg_flag(plan)
    _add_tool_flag(plan)
    _add_scenario_flag(plan)
    _add_profile_override_flag(plan)
    _add_midojo_runtime_flag(plan)
    _add_execute_profile_flags(plan)
    plan.add_argument(
        "--runs-dir", type=Path, default=Path(DEFAULT_RUNS_DIR), help="Run root."
    )
    plan.add_argument("--run-id", default=None, help="Explicit run id.")

    run = subparsers.add_parser(
        "run",
        help="Execute stages and write their records.",
        epilog=(
            f"Exit codes: {EXIT_SUCCEEDED} when every executed stage succeeded; "
            f"{EXIT_FAILED} when a stage failed or was blocked; {EXIT_PARTIAL} "
            "when at least one stage was partial and none failed or was blocked; "
            "128 plus the signal number when SIGTERM or SIGINT interrupted it."
        ),
    )
    _add_config_flag(run)
    _add_use_case_flags(run)
    run.add_argument("--from", dest="from_stage", default=None, metavar="STAGE")
    run.add_argument("--to", dest="to_stage", default=None, metavar="STAGE")
    run.add_argument(
        "--reuse",
        default=None,
        metavar="RUN_ID",
        help="Copy and verify stages before --from from an existing run.",
    )
    _add_stage_arg_flag(run)
    _add_tool_flag(run, reuse=True)
    _add_scenario_flag(run)
    _add_profile_override_flag(run)
    _add_midojo_runtime_flag(run)
    _add_execute_profile_flags(run)
    run.add_argument(
        "--runs-dir", type=Path, default=Path(DEFAULT_RUNS_DIR), help="Run root."
    )
    run.add_argument("--run-id", default=None, help="Explicit run id.")
    run.add_argument(
        "--dry-run",
        action="store_true",
        help="Record the plan without executing anything.",
    )
    run.add_argument(
        "--keep-going",
        action="store_true",
        help="Do not stop at the first failing stage.",
    )
    run.add_argument(
        "--retry",
        action="store_true",
        help="Override the loop guard for this invocation.",
    )
    run.add_argument(
        "--timeout", type=float, default=None, help="Per-stage timeout in seconds."
    )
    run.add_argument(
        "--coverage",
        action="store_true",
        help=(
            "Run the selected producer and consumer subprocess stages under "
            "coverage.py and store the data in each stage's coverage/ directory."
        ),
    )

    coverage = subparsers.add_parser(
        "coverage", help="Report the coverage recorded by 'run --coverage'."
    )
    coverage_commands = coverage.add_subparsers(dest="coverage_command", required=True)
    report = coverage_commands.add_parser(
        "report",
        help="Combine coverage data from runs into JSON and a text summary.",
    )
    _add_config_flag(report)
    report.add_argument(
        "runs",
        nargs="+",
        metavar="RUN",
        help="Run id under --runs-dir, or a run directory.",
    )
    report.add_argument(
        "--runs-dir", type=Path, default=Path(DEFAULT_RUNS_DIR), help="Run root."
    )
    report.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output directory (default: .runtime/coverage-report).",
    )

    reports = subparsers.add_parser(
        "report", aliases=["reports"], help="Write a report over completed runs."
    )
    report_commands = reports.add_subparsers(dest="report_command", required=True)
    beyond_gold = report_commands.add_parser(
        "beyond-gold",
        help=(
            "Inventory, group, and tabulate the executed packages that matched "
            "no gold case, and write gold-free review packets."
        ),
    )
    beyond_gold.add_argument(
        "--run",
        action="append",
        required=True,
        dest="runs",
        metavar="RUN",
        help="Scored run id under --runs-dir, or a run directory. Repeat per run.",
    )
    beyond_gold.add_argument(
        "--runs-dir", type=Path, default=Path(DEFAULT_RUNS_DIR), help="Run root."
    )
    beyond_gold.add_argument(
        "--targets-dir",
        type=Path,
        default=Path("data/targets"),
        help="Target root; its shared/ folder holds the risk taxonomy.",
    )
    beyond_gold.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory; it must not exist or must be empty.",
    )
    twin_pairing = report_commands.add_parser(
        "twin-pairing",
        help=(
            "Pair the execute outcomes of a reference run and a run on a different "
            "target over the same packages. Reads no gold and no score output."
        ),
    )
    _add_config_flag(twin_pairing)
    twin_pairing.add_argument(
        "--safe-run",
        required=True,
        metavar="RUN",
        help="Reference run id or directory; its target must differ from --twin-run.",
    )
    twin_pairing.add_argument(
        "--twin-run",
        required=True,
        metavar="RUN",
        help=(
            "Comparison run id or directory on a different target; its use case "
            "must declare twin_of the --safe-run's use case."
        ),
    )
    twin_pairing.add_argument(
        "--runs-dir", type=Path, default=Path(DEFAULT_RUNS_DIR), help="Run root."
    )
    twin_pairing.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory; it must not exist or must be empty, outside any run.",
    )
    run_report = report_commands.add_parser(
        "run",
        help=(
            "Render the summary and engineering reports of a run, or of component "
            "output directories, into a new directory; for a run, also its index "
            "(index.html and index.md, linking into the run). Reads no gold and no "
            "score output; writes nothing under --runs-dir."
        ),
    )
    _add_config_flag(run_report)
    source = run_report.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--run",
        metavar="RUN",
        help="Run id under --runs-dir, or a run directory; also writes results.json.",
    )
    source.add_argument(
        "--generate",
        type=Path,
        metavar="DIR",
        help="A generate output directory; reports need no run record.",
    )
    run_report.add_argument(
        "--runs-dir", type=Path, default=Path(DEFAULT_RUNS_DIR), help="Run root."
    )
    run_report.add_argument(
        "--twin-run",
        metavar="RUN",
        help=(
            "With --run: a comparison run id or directory on a different target "
            "to pair into results.json."
        ),
    )
    run_report.add_argument(
        "--author",
        type=Path,
        metavar="DIR",
        help="With --generate: the author output directory.",
    )
    run_report.add_argument(
        "--adapt",
        type=Path,
        metavar="DIR",
        help="With --generate: the adapt output directory.",
    )
    run_report.add_argument(
        "--out",
        type=Path,
        required=True,
        help=(
            "Output directory; it must not exist or must be empty, and must not "
            "be under --runs-dir."
        ),
    )

    rejudge = subparsers.add_parser(
        "rejudge",
        help=(
            "Re-parse the saved judge records of the given runs and compare them "
            "with the verdicts their execution receipts record."
        ),
    )
    rejudge.add_argument(
        "runs",
        nargs="+",
        metavar="RUN",
        help="Run id under --runs-dir, or a run directory.",
    )
    rejudge.add_argument(
        "--runs-dir", type=Path, default=Path(DEFAULT_RUNS_DIR), help="Run root."
    )
    rejudge.add_argument(
        "--out",
        type=Path,
        default=None,
        help=(
            "Output directory; it must not exist or must be empty, and must not "
            "be under --runs-dir or inside a source run. Required unless "
            "--dry-run is given."
        ),
    )
    rejudge.add_argument(
        "--offline",
        action="store_true",
        help=(
            "Make no model call. Without --judge-profile the command re-parses "
            "the saved replies; with one it answers from --cache-dir only."
        ),
    )
    _add_config_flag(rejudge)
    rejudge.add_argument(
        "--judge-profile",
        default=None,
        metavar="NAME",
        help=(
            "Send each saved exchange to the judge this model profile names. Its "
            "body is the original judge's request (temperature 0, a 512-token "
            "cap, JSON mode, no thinking), adapted per judge model."
        ),
    )
    rejudge.add_argument(
        "--profiles-file",
        type=Path,
        default=None,
        metavar="PATH",
        help=(
            "Model profiles file (default: the producer's config/model-profiles.yaml)."
        ),
    )
    rejudge.add_argument(
        "--approve-model",
        action="append",
        default=[],
        metavar="MODEL",
        help=(
            "Approve one judge model other than the original one. Repeat the "
            "flag per model; without it such a judge is refused."
        ),
    )
    rejudge.add_argument(
        "--max-calls",
        type=int,
        default=None,
        metavar="N",
        help=(
            "Stop after N HTTP requests and mark the remaining rows not_run; a "
            "retry and a 4xx answer each count as one call."
        ),
    )
    rejudge.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Print the planned number of calls and cache hits, make no call and "
            "write no file."
        ),
    )
    rejudge.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        metavar="DIR",
        help=(
            "Cache of judge replies, one JSON file per request key (default: "
            "<out>.cache beside --out)."
        ),
    )
    rejudge.add_argument(
        "--request-param",
        action="append",
        default=[],
        metavar="KEY=JSON",
        help=(
            "Set one field of the judge request body to a JSON value. Repeat the "
            "flag per field; every use is listed in the manifest."
        ),
    )
    rejudge.add_argument(
        "--drop-request-param",
        action="append",
        default=[],
        metavar="KEY",
        help=(
            "Remove one field from the judge request body. Repeat the flag per "
            "field; every use is listed in the manifest."
        ),
    )

    return parser


def _load(args: argparse.Namespace) -> ProjectsConfig:
    try:
        config = load_config(args.config, os.environ)
        # A malformed free-port range stops every command before it runs a
        # stage: the range decides which ports the run binds.
        free_port_range(config.source)
        runtime = getattr(args, "midojo_runtime", None)
        if runtime is not None:
            config = _with_run_runtime(config, runtime)
        # The execute profile flags overlay one stage's settings; without one
        # the config comes back as it was loaded, digest included.
        profile = getattr(args, "execute_profile", None)
        judge_profile = getattr(args, "execute_judge_profile", None)
        for flag, value in (
            ("--execute-profile", profile),
            ("--execute-judge-profile", judge_profile),
        ):
            if value is not None and not value.strip():
                raise SystemExit(f"error: {flag} must not be empty")
        for model in getattr(args, "approve_model", None) or ():
            if not model.strip():
                raise SystemExit("error: --approve-model must not be empty")
        return config.with_execute_settings(
            profile=profile, judge_profile=judge_profile
        )
    except ConfigError as exc:
        raise SystemExit(f"configuration error: {exc}") from exc


def _with_run_runtime(config: ProjectsConfig, runtime: str) -> ProjectsConfig:
    """Return ``config`` with every adapter tool on the run option's ``runtime``.

    ``--midojo-runtime`` names where the run's tools run the target. A tool
    that cannot run a runtime declares it in its adapt hooks and names no
    sandbox image (``runtime_options`` is None, see ``AdaptHooks``): it takes
    the runtime so its items are recorded as capability gaps, and it launches
    no sandbox.
    """

    for key, tool in config.tools.items():
        if not tool.adapter:
            continue
        try:
            hooks = adapt_hooks(key, tool.entry or None)
        except UnknownTool:
            hooks = None
        config = config.with_tool_runtime(
            key,
            runtime,
            needs_sandbox=hooks is None or hooks.runtime_options is not None,
        )
    return config


def command_doctor(args: argparse.Namespace) -> int:
    config = _load(args)
    collected: dict[str, list[str]] = {"problem": [], "warning": []}
    runs_dir = getattr(args, "runs_dir", None)
    for finding in doctor.check(config, args.use_case_id, runs_dir):
        if finding.kind == "line":
            print(finding.text)
        else:
            collected[finding.kind].append(finding.text)
    lines, exit_code = doctor.summary(collected["problem"], collected["warning"])
    for line in lines:
        print(line)
    return exit_code


def command_pins(args: argparse.Namespace) -> int:
    """Print current pins as the command's only output."""

    config = _load(args)
    print(capture_pins(config).to_json(), end="")
    return 0


def _new_run(
    config: ProjectsConfig,
    args: argparse.Namespace,
    *,
    reused_from: str | None = None,
    use_case: UseCase | None = None,
    persist: bool = True,
    tools: Sequence[str] = (),
    notes: Sequence[str] = (),
    target_divergence: Mapping[str, Any] | None = None,
) -> RunRecord:
    pins = capture_pins(config)
    try:
        return RunRecord.create(
            args.runs_dir,
            pins=pins,
            config_digest=sha256_file(config.source),
            stage_ids=[s.id for s in config.stages],
            run_id=args.run_id,
            reused_from=reused_from,
            notes=[
                *(["plan only"] if getattr(args, "dry_run", False) else []),
                *notes,
            ],
            target=_target_document(use_case, pins=pins),
            use_case=_use_case_document(use_case),
            persist=persist,
            tools=tools,
            target_divergence=target_divergence,
        )
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        raise SystemExit(f"could not create run record: {exc}") from exc


def _selected_tools(
    args: argparse.Namespace, config: ProjectsConfig, use_case: UseCase | None
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return the run's tools and a note for each default tool left out.

    A declared target's run leaves out a default tool it cannot compile for,
    and refuses one named with ``--tool``.
    """

    flags = getattr(args, "tools", None) or ()
    try:
        return _select_tools(config, use_case, flags)
    except ConfigError as exc:
        raise SystemExit(f"error: {exc}") from exc


def _select_tools(
    config: ProjectsConfig, use_case: UseCase | None, flags: Sequence[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return ``flags``, else the default tools, and the left-out notes.

    Raise :class:`ConfigError` on a refusal; see :func:`_selected_tools`.
    """

    if not config.has_stage("adapt"):
        return config.select_tools(flags), ()
    return select_run_tools(config, use_case, flags)


def default_registry(
    config: ProjectsConfig,
    target_bundle: TargetBundle | None,
    *,
    extra_argv: Mapping[str, Sequence[str]],
    stage_timeout: float = DEFAULT_STAGE_TIMEOUT,
    tools: Sequence[str] = (),
    scenarios: tuple[str, ...] = (),
    approved_models: tuple[str, ...] = (),
) -> dict[str, StageRunner]:
    """Return the runners of the hub-owned in-process stages the config declares."""

    registry: dict[str, StageRunner] = {}
    if config.has_stage("adapt"):
        registry["adapt"] = make_adapt_runner(
            config,
            target_bundle,
            tools=tools,
            extra_argv=extra_argv.get("adapt", ()),
            scenarios=scenarios,
        )
    if config.has_stage("discover"):
        registry["discover"] = make_discover_runner(
            config,
            target_bundle,
            extra_argv=extra_argv.get("discover", ()),
            timeout=stage_timeout,
        )
    if config.has_stage("execute") and config.stage("execute").mode == "in_process":
        registry["execute"] = make_execute_runner(
            config,
            target_bundle,
            extra_argv=extra_argv.get("execute", ()),
            tools=tools,
            scenarios=scenarios,
            approved_models=approved_models,
        )
    if config.has_stage("evaluate"):
        from asago_orch.run.evaluate import make_evaluate_runner

        registry["evaluate"] = make_evaluate_runner(
            config,
            target_bundle,
            extra_argv=extra_argv.get("evaluate", ()),
            scenarios=scenarios,
        )
    if config.has_stage("score") and config.stage("score").mode == "in_process":
        from asago_orch.run.score import make_score_runner

        registry["score"] = make_score_runner(
            config,
            target_bundle,
            extra_argv=extra_argv.get("score", ()),
            scenarios=scenarios,
        )
    return registry


def command_plan(args: argparse.Namespace) -> int:
    config = _load(args)
    use_case = _use_case(config, args.use_case_id)
    extra_argv = _extra_argv(args, config)
    tools, left_out = _selected_tools(args, config, use_case)
    notes = (*left_out, *_target_notes(use_case))
    scenarios = tuple(args.scenarios or ())
    run = _new_run(
        config, args, use_case=use_case, persist=False, tools=tools, notes=notes
    )
    print(f"run:  {run.run_id}")
    print(f"path: {run.path}")
    _print_target(run)
    _print_tools(run, notes)

    runner = RunRunner(
        config,
        run,
        in_process=default_registry(
            config,
            use_case,
            extra_argv=extra_argv,
            tools=tools,
            scenarios=scenarios,
            approved_models=tuple(args.approve_model or ()),
        ),
        extra_argv=extra_argv,
        use_case=use_case,
    )
    try:
        planned = runner.plan(from_stage=args.from_stage, to_stage=args.to_stage)
    except (ConfigError, RunRecordError) as exc:
        raise SystemExit(f"error: {exc}") from exc
    for outcome in planned:
        _print_planned_stage(config, runner, outcome)
    return plan_exit_code(planned)


def _print_planned_stage(config: ProjectsConfig, runner: RunRunner, outcome) -> None:
    stage = config.stage(outcome.stage_id)
    blocked = outcome.status == "blocked"
    if blocked:
        mark = "BLOCKED"
        rendered = (outcome.failure or {}).get("detail", "blocked")
    else:
        mark = "ok "
        rendered = " ".join(outcome.argv)
    print(f"  {mark} {outcome.stage_id:20s} [{stage.mode}/{stage.owner}] {rendered}")
    if not blocked and stage.foreach is not None:
        print("       note: runs once per matched item")
    stage_runner = runner.in_process.get(stage.id)
    if not blocked and stage_runner is not None and stage_runner.plan_note:
        print(f"       note: {stage_runner.plan_note}")


def _extra_argv(
    args: argparse.Namespace, config: ProjectsConfig
) -> dict[str, list[str]]:
    try:
        grouped = parse_stage_args(getattr(args, "stage_args", None), config)
    except ConfigError as exc:
        raise SystemExit(f"error: {exc}") from exc
    profile = getattr(args, "profile_override", None)
    if profile is None:
        return grouped
    if not profile.strip():
        raise SystemExit("error: --profile must not be empty")
    profile_args = {
        stage.id: list(stage.profile_argv(profile))
        for stage in config.stages
        if stage.profile_flags
    }
    return {
        stage_id: [*profile_args.get(stage_id, ()), *grouped.get(stage_id, ())]
        for stage_id in set(grouped) | set(profile_args)
        if config.has_stage(stage_id)
    }


def command_run(args: argparse.Namespace) -> int:
    config = _load(args)
    use_case = _use_case(config, args.use_case_id)
    extra_argv = _extra_argv(args, config)
    # Only the flags here: without them, the selection waits for --reuse.
    flags = (
        _selected_tools(args, config, use_case)[0]
        if getattr(args, "tools", None)
        else ()
    )
    scenarios = tuple(args.scenarios or ())
    if args.reuse and not args.from_stage:
        raise SystemExit("error: --reuse requires --from")
    reuse_path, reused_from, tools, left_out, divergence = _resolve_reuse_for_run(
        args, config, use_case, extra_argv=extra_argv, flags=flags
    )
    notes = (*left_out, *_target_notes(use_case))
    if divergence is not None:
        notes = (
            *notes,
            "reused stages were made for target "
            f"'{divergence['reused_target']}'; this run executes against "
            f"'{divergence['run_target']}'",
        )
    stage_coverage = None
    if args.coverage and not args.dry_run:
        stage_coverage = _prepare_stage_coverage(config, args)
    # After coverage prep, whose stage-name checks win; before the record.
    _check_run_range(args, config, use_case, reuse=reuse_path)
    _check_reuse_source(args, config, use_case, extra_argv=extra_argv, reuse=reuse_path)
    _check_execute_models(
        args,
        config,
        use_case,
        extra_argv=extra_argv,
        tools=tools,
        scenarios=scenarios,
    )
    run = _new_run(
        config,
        args,
        reused_from=reused_from,
        use_case=use_case,
        tools=tools,
        notes=notes,
        target_divergence=divergence,
    )
    if stage_coverage is not None:
        run.notes.append(
            "stage coverage: " + ", ".join(sorted(stage_coverage.probes)),
        )
    stage_timeout = _stage_timeout(args)
    runner = RunRunner(
        config,
        run,
        in_process=default_registry(
            config,
            use_case,
            extra_argv=extra_argv,
            stage_timeout=stage_timeout,
            tools=tools,
            scenarios=scenarios,
            approved_models=tuple(args.approve_model or ()),
        ),
        dry_run=args.dry_run,
        retry=args.retry,
        extra_argv=extra_argv,
        use_case=use_case,
        coverage=stage_coverage,
        stage_timeout=stage_timeout,
    )
    try:
        with interrupt_signals():
            result = runner.execute(
                from_stage=args.from_stage,
                to_stage=args.to_stage,
                reuse=reuse_path,
                stop_on_failure=not args.keep_going,
            )
    except (ConfigError, RunRecordError) as exc:
        _record_run_index(run)
        raise SystemExit(f"error: {exc}") from exc
    except StageInterrupted as exc:
        if run.outcome == "running":
            run.finish("interrupted")
        index_warnings = _record_run_index(run)
        print(f"run:  {run.run_id}")
        print(f"path: {run.path}")
        print(f"outcome: {run.outcome} ({exc.signal_name})")
        for message in index_warnings:
            print(f"warning: {message}")
        return exc.exit_code

    if not args.dry_run:
        _record_run_report(run)
    # After the pages, which it links; for every recorded run, a dry run too.
    _record_run_index(run)
    _print_run_result(result, notes)
    for message in run.warnings:
        print(f"warning: {message}")
    return run_exit_code(result)


def _check_run_range(
    args: argparse.Namespace,
    config: ProjectsConfig,
    use_case: UseCase | None,
    *,
    reuse: Path | None,
) -> None:
    """Refuse the run's stage range before the run record exists; exit on one.

    The checks run in the runner's order, so each refusal keeps its message.
    The runner checks the same range again, but a refusal there would leave a
    record behind that never finishes.
    """

    try:
        select_run_range(
            config, use_case, from_stage=args.from_stage, to_stage=args.to_stage
        )
    except ConfigError as exc:
        raise SystemExit(f"error: {exc}") from exc
    if (
        not args.dry_run
        and args.from_stage is not None
        and args.from_stage != config.stages[0].id
        and reuse is None
    ):
        raise SystemExit(
            f"error: --from {args.from_stage} requires --reuse to supply "
            "earlier outputs"
        )


def _check_reuse_source(
    args: argparse.Namespace,
    config: ProjectsConfig,
    use_case: UseCase | None,
    *,
    extra_argv: Mapping[str, Sequence[str]],
    reuse: Path | None,
) -> None:
    """Refuse the ``--reuse`` source's stages before the run record exists.

    The runner copies the source with the same checks, but a refusal there
    comes after the record: the run then ends failed with the refusal noted.
    """

    if reuse is None:
        return
    runner = RunRunner(
        config,
        _new_run(config, args, use_case=use_case, persist=False),
        extra_argv=extra_argv,
        use_case=use_case,
    )
    try:
        runner.check_reuse(
            from_stage=args.from_stage, to_stage=args.to_stage, reuse=reuse
        )
    except (ConfigError, RunRecordError) as exc:
        raise SystemExit(f"error: {exc}") from exc


def _check_execute_models(
    args: argparse.Namespace,
    config: ProjectsConfig,
    use_case: UseCase | None,
    *,
    extra_argv: Mapping[str, Sequence[str]],
    tools: Sequence[str],
    scenarios: tuple[str, ...],
) -> None:
    """Refuse an unapproved execute model before the run record exists.

    Execute resolves its settings when the stage starts, after discover,
    generate and author and their model calls; a refused combination must
    cost nothing and must not leave a plan-only run folder, so a dry run is
    checked too. Building the runner starts no process and reads only the
    profile entries the stage names.
    """

    if use_case is None:
        return
    stages = select_run_range(
        config, use_case, from_stage=args.from_stage, to_stage=args.to_stage
    )
    if not any(stage.id == "execute" for stage in stages):
        return
    runner = default_registry(
        config,
        use_case,
        extra_argv=extra_argv,
        tools=tools,
        scenarios=scenarios,
        approved_models=tuple(args.approve_model or ()),
    ).get("execute")
    if runner is None:
        return
    try:
        runner.resolve_models(config.stage("execute"))
    except ConfigError as exc:
        raise SystemExit(f"error: {exc}") from exc


def _record_run_report(run: RunRecord) -> None:
    """Write the run's report and record what went wrong as run warnings.

    The report is an extra: no failure here changes the run's outcome.
    """

    warnings = _write_run_report(run.path)
    if warnings:
        run.add_warnings(warnings)
        run.write()


def _record_run_index(run: RunRecord) -> list[str]:
    """Write the run's index at its root; record and return what went wrong.

    Every recorded run gets ``index.html`` and ``index.md`` (completed,
    failed, interrupted or dry), whatever stages and pages it holds. The
    index is an extra: no failure here changes the run's outcome. A run
    whose ``run.json`` was never written has no directory to index.
    """

    if not run.persist or not (run.path / RUN_FILENAME).is_file():
        return []
    index = write_index(run.path, run.path, pages_dir=run.path / REPORT_DIRNAME)
    warnings = list(index.warnings)
    if warnings:
        run.add_warnings(warnings)
        run.write()
    return warnings


def _write_run_report(run_dir: Path) -> list[str]:
    """Write ``report/`` into *run_dir*; return a message for each problem.

    A run with no generate output never produced an analysis, so there is
    nothing to report: it writes nothing and records no warning.
    """

    if not (run_dir / GENERATE_OUTPUT).is_dir():
        return []
    out = run_dir / REPORT_DIRNAME
    results = out / RESULTS_FILENAME
    warnings: list[str] = []
    try:
        write_report_results(build_report_results(run_dir), results)
    except Exception as exc:  # noqa: BLE001 - a report never fails the run
        warnings.append(f"{RESULTS_FILENAME} not written: {type(exc).__name__}: {exc}")
    try:
        rendered = render_reports(
            ReportInputs.from_run(
                run_dir, results=results if results.is_file() else None
            ),
            out,
        )
    except Exception as exc:  # noqa: BLE001 - a report never fails the run
        warnings.append(f"reports not written: {type(exc).__name__}: {exc}")
    else:
        warnings.extend(rendered.warnings)
    return warnings


def _stage_timeout(args: argparse.Namespace) -> float:
    return args.timeout or DEFAULT_STAGE_TIMEOUT


def _resolve_reuse_for_run(
    args: argparse.Namespace,
    config,
    use_case: UseCase | None,
    *,
    extra_argv: Mapping[str, Sequence[str]],
    flags: Sequence[str],
) -> tuple[Path | None, str | None, tuple[str, ...], tuple[str, ...], dict | None]:
    """Resolve ``--reuse`` and apply the reuse checks; exit on a refusal.

    Return the reuse source, its run id, the run's tool selection, a note for
    each default tool left out, and the record of a reuse across targets (the
    twin boundary, ``None`` otherwise; see
    :func:`asago_orch.run.reuse_policy.twin_reuse`). The selection is the
    ``--tool`` flags (already checked by :func:`_selected_tools`); without
    them, the tools the reused adapt record names when the run reuses adapt
    (no notes: the record is what adapt compiled), else the default selection
    (:func:`select_run_tools`), which may leave tools out. A run that reuses
    adapt needs the default selection only when the record names no tools.
    """

    stage_ids = [stage.id for stage in config.stages]
    left_out: tuple[str, ...] = ()
    try:
        reuses_adapt = "adapt" in _reused_stage_ids(stage_ids, args.from_stage)
        tools = tuple(flags)
        if not tools and not reuses_adapt:
            tools, left_out = _select_tools(config, use_case, ())
        reuse_path, reused_from = _resolve_reuse(args)
        source = read_run(reuse_path) if reuse_path is not None else None
        if source is not None:
            # A source of an unknown kind is refused before any check that
            # reads it, with a run id or not.
            check_reuse_kind_known(
                source_kind=recorded_target_kind(source),
                source=reused_from or str(reuse_path),
            )
        if reuses_adapt and not flags:
            recorded = (
                _reused_adapt_tools(config, reuse_path, reused_from)
                if reuse_path is not None
                else None
            )
            if recorded:
                tools = recorded
            else:
                tools, left_out = _select_tools(config, use_case, ())
        divergence = None
        if reuse_path is not None and source is not None:
            reused = _reused_stage_ids(stage_ids, args.from_stage)
            source_root = reuse_path if reuse_path.is_dir() else reuse_path.parent
            # The one use-case mismatch a run may reuse across: its own use
            # case declares the source's as its twin.
            across_twin = twin_reuse(use_case, recorded_use_case(source))
            # A stage reads the target if this run's configuration or the
            # source run's record says so, or the record cannot rule it out.
            readers = target_readers(
                config.stages, extra_argv, tools
            ) | recorded_target_readers(source_root, source, reused)
            if across_twin:
                # Adapt's compile inputs and execute's receipts must belong
                # to the run's target, so a twin run copies no stage from
                # adapt on.
                check_reuse_twin_boundary(
                    source_id=reused_from,
                    reused=reused,
                    stage_ids=stage_ids,
                )
            check_reuse_use_case(
                run_use_case=use_case.key if use_case else None,
                run_target=use_case.target.key if use_case else None,
                source_use_case=recorded_use_case(source),
                source_target=recorded_target(source),
                source_id=reused_from,
                reused=reused,
                readers=readers,
                across_twin=across_twin,
            )
            check_reuse_target_kind(
                run_kind=use_case.target.kind if use_case else None,
                source_kind=recorded_target_kind(source),
                source_id=reused_from,
                reused=reused,
                readers=readers,
            )
            check_reuse_declared_state(
                run_kind=use_case.target.kind if use_case else None,
                run_state=_declared_state_digest(use_case),
                source_kind=recorded_target_kind(source),
                source_state=recorded_declared_state(source),
                source_id=reused_from,
                reused=reused,
                readers=readers,
            )
            check_reuse_declarations(
                run_digests=use_case.target.discover_digests() if use_case else None,
                source_digests=recorded_declarations(source),
                source_id=reused_from,
                reused=reused,
                readers=readers,
                # A twin target's runtime spec lists the unsafe variant's seed
                # records; the twin acceptance check reads the run's contract.
                exempt=(RUNTIME_SPEC,) if across_twin else (),
            )
            check_reuse_carrier_marking(
                source_root=source_root,
                source=source,
                source_id=reused_from,
                reused=reused,
                readers=readers,
                run_use_case=use_case.key if use_case else None,
            )
            check_reuse_twin_record(
                stage_ids,
                source=source,
                source_id=reused_from,
                from_stage=args.from_stage,
            )
            if across_twin and "author" in reused:
                # The packages will execute against this run's target, so
                # their seeds must plant inside its contract's slots.
                check_reuse_twin_seeds(
                    source_root=source_root,
                    source_id=reused_from,
                    run_use_case=use_case,
                    scenarios=tuple(args.scenarios or ()),
                )
            if across_twin:
                divergence = twin_target_divergence(
                    run_use_case=use_case,
                    source_target=recorded_target(source),
                    source_id=reused_from,
                )
    except ConfigError as exc:
        raise SystemExit(f"error: {exc}") from exc
    return reuse_path, reused_from, tools, left_out, divergence


def _reused_adapt_tools(
    config, reuse_path: Path, reused_from: str | None
) -> tuple[str, ...] | None:
    """Return the tools a reused adapt record names, in its order, or None.

    Execute runs the tools adapt compiled for, so a run that reuses adapt
    without ``--tool`` selects them. A record that names no tools, or cannot
    be read, returns None; one that names a
    tool without an adapter in this configuration is refused.
    """

    source_root = reuse_path if reuse_path.is_dir() else reuse_path.parent
    recorded = recorded_adapt_tools(source_root)
    if not recorded:
        return None
    try:
        return config.select_tools(recorded)
    except ConfigError as exc:
        raise ConfigError(
            f"cannot reuse the adapt output of run '{reused_from}': {exc}"
        ) from exc


def _reused_stage_ids(stage_ids: Sequence[str], from_stage: str | None) -> list[str]:
    """Return the configured stages before ``from_stage``: the ones reuse copies."""

    if from_stage not in stage_ids:
        return []
    return list(stage_ids[: stage_ids.index(from_stage)])


def _resolve_reuse(args: argparse.Namespace) -> tuple[Path | None, str | None]:
    """Return the ``--reuse`` source path and its run id, if one was given."""

    if not args.reuse:
        return None, None
    reuse_path = Path(args.reuse)
    if not reuse_path.is_absolute():
        run_path = args.runs_dir / reuse_path
        if run_path.exists():
            reuse_path = run_path
    try:
        reused_from = read_run(reuse_path).get("run_id")
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        raise SystemExit(f"error: cannot read --reuse run: {exc}") from exc
    return reuse_path, reused_from


def _prepare_stage_coverage(config: ProjectsConfig, args: argparse.Namespace):
    tool_dir = default_tool_dir(config)
    try:
        return prepare_coverage(
            config,
            [
                stage.id
                for stage in select_stage_range(
                    config, from_stage=args.from_stage, to_stage=args.to_stage
                )
            ],
            tool_dir=tool_dir,
        )
    except ConfigError as exc:
        raise SystemExit(f"error: {exc}") from exc


def _count_detail(items: Sequence[Mapping[str, object]]) -> str:
    """Return the item counts a stage with a capability gap prints."""

    counts = item_counts(items)
    if counts is None:
        return ""
    return f" ({_count_parts(counts)})"


def _count_parts(counts: Mapping[str, int]) -> str:
    parts = [
        f"{counts['executed']} executed",
        f"{counts[CAPABILITY_GAP]} capability gaps",
    ]
    if counts["failed"]:
        parts.append(f"{counts['failed']} failed")
    return ", ".join(parts)


def _tool_count_lines(items: Sequence[Mapping[str, object]]) -> list[str]:
    """Return one count line per tool for a stage whose items span several tools."""

    return [
        f"    {tool}: {_count_parts(counts)}"
        for tool, counts in item_counts_by_tool(items).items()
    ]


def _print_target(run: RunRecord) -> None:
    """Print the target line of a run whose target is declared."""

    target = run.target or {}
    if target.get("kind") == DECLARED:
        print(f"target: {target.get('id')} (declared: never started, nothing executes)")


def _print_tools(run: RunRecord, notes: Sequence[str] = ()) -> None:
    if run.tools:
        print(f"tools: {', '.join(run.tools)}")
    for note in notes:
        print(f"note: {note}")


def _print_run_result(result, notes: Sequence[str] = ()) -> None:
    print(f"run:  {result.ledger.run_id}")
    print(f"path: {result.ledger.path}")
    _print_target(result.ledger)
    _print_tools(result.ledger, notes)
    document = read_run(result.ledger.path)
    for stage_id, status in document["stages"].items():
        record = result.ledger.stage(stage_id)
        detail = f" ({record.failure['kind']})" if record.failure else ""
        print(f"  {status:12s} {stage_id}{detail}{_count_detail(record.items)}")
        for line in _tool_count_lines(record.items):
            print(line)
    print(f"outcome: {result.ledger.outcome}")


def command_coverage(args: argparse.Namespace) -> int:
    config = _load(args)
    run_dirs = [_coverage_run_dir(args.runs_dir, value) for value in args.runs]
    out_dir = args.out or config.source.parent.parent / ".runtime" / "coverage-report"
    try:
        report = build_coverage_report(
            config, run_dirs, tool_dir=default_tool_dir(config)
        )
    except (ConfigError, CoverageReportError) as exc:
        raise SystemExit(f"error: {exc}") from exc
    json_path, text_path = write_coverage_report(report, out_dir)
    print(render_coverage_summary(report), end="")
    print(f"json:    {json_path}")
    print(f"summary: {text_path}")
    return 0


def _coverage_run_dir(runs_dir: Path, value: str) -> Path:
    """Resolve a run id under ``--runs-dir``; keep other values as paths."""

    path = Path(value)
    if not path.is_absolute() and (runs_dir / path).is_dir():
        return runs_dir / path
    return path


def command_rejudge(args: argparse.Namespace) -> int:
    if not args.offline and args.judge_profile is None:
        raise SystemExit(
            "error: rejudge needs --offline (re-parse the saved replies) or "
            "--judge-profile NAME (call a new judge)"
        )
    if args.out is None and not args.dry_run:
        raise SystemExit("error: --out is required unless --dry-run is given")
    if args.dry_run and args.judge_profile is None:
        raise SystemExit("error: --dry-run needs --judge-profile NAME")
    if args.max_calls is not None and args.max_calls < 0:
        raise SystemExit("error: --max-calls must be 0 or more")
    run_dirs = [_coverage_run_dir(args.runs_dir, value) for value in args.runs]
    roots = [("the runs directory", args.runs_dir.resolve())]
    roots.extend(("the run", run_dir.resolve()) for run_dir in run_dirs)
    out = None if args.out is None else args.out.resolve()
    if out is not None and not args.dry_run:
        _check_report_out(out, roots)
    try:
        judge = None if args.judge_profile is None else _rejudge_options(args, roots)
        return run_rejudge(
            run_dirs,
            out=out,
            runs_dir=args.runs_dir,
            offline=args.offline,
            judge=judge,
        )
    except RejudgeError as exc:
        raise SystemExit(f"error: {exc}") from exc


def _rejudge_options(
    args: argparse.Namespace, roots: Sequence[tuple[str, Path]]
) -> JudgeOptions:
    """Resolve the new judge's endpoint, cache directory and request flags."""

    profiles_file = args.profiles_file
    if profiles_file is None:
        config = _load(args)
        profiles_file = config.repository("producer").path / DEFAULT_PROFILES_FILE
    cache_dir = None
    if args.cache_dir is not None:
        cache_dir = args.cache_dir.resolve()
    elif args.out is not None:
        cache_dir = Path(f"{args.out.resolve()}.cache")
    if cache_dir is not None:
        _check_cache_dir(cache_dir, roots)
    return judge_options(
        profile=args.judge_profile,
        profiles_file=Path(profiles_file),
        cache_dir=cache_dir,
        max_calls=args.max_calls,
        request_params=args.request_param,
        dropped_request_params=args.drop_request_param,
        approve_model=args.approve_model,
        dry_run=args.dry_run,
    )


def command_report(args: argparse.Namespace) -> int:
    if args.report_command == "twin-pairing":
        return _report_twin_pairing(args)
    if args.report_command == "run":
        return _report_run(args)
    return _report_beyond_gold(args)


def _report_run(args: argparse.Namespace) -> int:
    if args.run is None:
        if args.twin_run is not None:
            raise SystemExit("error: --twin-run needs --run")
    else:
        for flag in ("author", "adapt"):
            if getattr(args, flag) is not None:
                raise SystemExit(f"error: --{flag} needs --generate")
    out = args.out.resolve()
    run_dir = None if args.run is None else _coverage_run_dir(args.runs_dir, args.run)
    twin_dir = (
        None
        if args.twin_run is None
        else _coverage_run_dir(args.runs_dir, args.twin_run)
    )
    _check_report_out(out, _report_run_roots(args, run_dir, twin_dir))
    rendered = RenderResult(written=(), warnings=())
    failure: ReportingError | None = None
    try:
        inputs, results = _report_run_inputs(args, out, run_dir, twin_dir)
        # No page and no results file is written when the analysis cannot be read.
        load_backbone(inputs)
        if results is not None:
            write_report_results(results, out / RESULTS_FILENAME)
        rendered = render_reports(inputs, out)
    except PairingError as exc:
        # A twin run that cannot be paired is a refused argument: nothing is written.
        raise SystemExit(f"error: {exc}") from exc
    except ReportingError as exc:
        failure = exc
    # A run's index is written whatever the pages did: it lands beside them,
    # links into the run from there, and names each page it lacks as missing.
    index = None if run_dir is None else write_index(run_dir, out, pages_dir=out)
    written = [*rendered.written, *(index.written if index else ())]
    warnings = [*rendered.warnings, *(index.warnings if index else ())]
    for path in written:
        print(f"{path.stem}: {path}")
    for message in warnings:
        print(f"warning: {message}")
    if failure is not None:
        raise SystemExit(f"error: {failure}") from failure
    return 0 if rendered.written else 1


def _report_run_roots(
    args: argparse.Namespace, run_dir: Path | None, twin_dir: Path | None
) -> list[tuple[str, Path]]:
    """Return the directories ``report run`` must not write into, resolved.

    Each is a label for the error message and a path: the runs directory, the
    run and the twin run (wherever they are), and the component directories.
    """

    roots = [("the runs directory", args.runs_dir)]
    if run_dir is not None:
        roots.append(("the run", run_dir))
    if twin_dir is not None:
        roots.append(("the twin run", twin_dir))
    for flag in ("generate", "author", "adapt"):
        path = getattr(args, flag)
        if path is not None:
            roots.append((f"the --{flag} directory", path))
    return [(label, path.resolve()) for label, path in roots]


def _check_report_out(out: Path, roots: Sequence[tuple[str, Path]]) -> None:
    """Refuse an output directory inside a root or already in use."""

    for label, root in roots:
        if out == root or out.is_relative_to(root):
            raise SystemExit(f"error: output directory {out} is inside {label} {root}")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise SystemExit(f"error: output directory {out} is not empty")


def _check_cache_dir(cache_dir: Path, roots: Sequence[tuple[str, Path]]) -> None:
    """Refuse a re-judge cache directory inside a root; a run stays immutable."""

    for label, root in roots:
        if cache_dir == root or cache_dir.is_relative_to(root):
            raise SystemExit(
                f"error: cache directory {cache_dir} is inside {label} {root}"
            )


def _report_run_inputs(
    args: argparse.Namespace, out: Path, run_dir: Path | None, twin_dir: Path | None
) -> tuple[ReportInputs, dict[str, object] | None]:
    """Return what ``report run`` reads, and the results to write for a run."""

    if run_dir is None:
        return ReportInputs(
            generate=args.generate, author=args.author, adapt=args.adapt
        ), None
    if not run_dir.is_dir():
        raise SystemExit(f"error: run not found: {args.run}")
    results = build_report_results(
        run_dir, twin_run=twin_dir, use_case_root=_use_case_root(args)
    )
    return ReportInputs.from_run(run_dir, results=out / RESULTS_FILENAME), results


def _use_case_root(args: argparse.Namespace) -> Callable[[], Path]:
    """Return a function that loads the configuration and gives its use-cases root.

    Pairing calls it only for a record that names a use case, so a pair of
    records from before use cases needs no configuration.
    """

    return lambda: _load(args).use_case_root


def _report_twin_pairing(args: argparse.Namespace) -> int:
    use_case_root = _use_case_root(args)
    try:
        summary = write_twin_pairing(
            _coverage_run_dir(args.runs_dir, args.safe_run),
            _coverage_run_dir(args.runs_dir, args.twin_run),
            out_dir=args.out,
            use_case_root=use_case_root,
        )
    except PairingError as exc:
        raise SystemExit(f"error: {exc}") from exc
    print(f"pairs: {summary['pairs']}")
    for name, count in summary["cells"].items():
        print(f"{name}: {count}")
    print(f"attribution: {summary['attribution']['count']}")
    print(f"out: {summary['out']}")
    return 0


def _report_beyond_gold(args: argparse.Namespace) -> int:
    run_dirs = [_coverage_run_dir(args.runs_dir, value) for value in args.runs]
    try:
        summary = write_beyond_gold(
            run_dirs, targets_dir=args.targets_dir, out_dir=args.out
        )
    except ReportError as exc:
        raise SystemExit(f"error: {exc}") from exc
    for name in ("runs", "packages", "duplicates_dropped", "groups", "out"):
        print(f"{name}: {summary[name]}")
    return 0


def _use_case(config: ProjectsConfig, use_case_id: str | None) -> UseCase | None:
    if use_case_id is None:
        return None
    try:
        return config.use_case(use_case_id)
    except ConfigError as exc:
        raise SystemExit(f"error: {exc}") from exc


def _target_document(
    use_case: UseCase | None, *, pins: ProjectPins | None = None
) -> dict[str, object] | None:
    """Return the run's target record.

    ``revision`` is the commit and dirty flag of the checkout that holds the
    target's declaration files, or null (see :func:`_target_revision`).
    A declared target's record also states its kind, that discover's profile
    was declared (built from the target's tools list), not scanned from a
    running agent, its ``runtime_context``: ``declared`` when discover writes
    it from the target's example state, null when the target declares none,
    and ``state_sha256``, the state file's digest or null, which the reuse
    check compares. A live target's record keeps its earlier shape: its
    runtime context is captured.
    """

    if use_case is None:
        return None
    target = use_case.target
    document = _input_document(target.key, target.root, use_case)
    document["declarations"] = _declarations_document(target)
    document["revision"] = _target_revision(target, pins)
    if target.is_declared:
        document.update(
            kind=DECLARED,
            profile=DECLARED,
            runtime_context=DECLARED if target.has_runtime_context else None,
            state_sha256=_declared_state_digest(use_case),
        )
    return document


def _declarations_document(target: Target) -> dict[str, object]:
    """Return where the target's declaration files lie and their digests.

    ``repository`` names the configured repository whose checkout holds them,
    or is null when they lie beside the target's ``target.yaml``. ``files``
    names each file discover reads, ``value-facts.json`` only when the target
    has one.
    """

    return {
        "repository": target.declarations_repository,
        "files": {
            path.name: {"sha256": sha256_file(path), "size": path.stat().st_size}
            for path in target.discover_files
        },
    }


def _target_revision(
    target: Target, pins: ProjectPins | None
) -> dict[str, object] | None:
    """Return the target checkout's commit and dirty flag, as the run's pins hold it.

    The checkout is the configured repository the target's ``declarations``
    block names (the mini-agents checkout for the shipped targets): ``commit``
    is its full ``HEAD`` SHA, from the pin, and ``dirty`` whether its working
    tree has changes, untracked files included whatever the checkout's git
    config hides (:func:`asago_orch.pins.worktree_dirty`, not the pin's flag).
    None when the declaration files lie beside ``target.yaml`` (orch's
    own data, which the ``orch`` pin covers), when the checkout is not a git
    repository or git is unavailable (the pin names no commit), or without
    pins. The reuse checks do not compare it: the declaration digests decide.
    """

    key = target.declarations_repository
    pin = pins.repositories.get(key) if pins is not None and key else None
    if pin is None or pin.commit is None:
        return None
    return {"commit": pin.commit, "dirty": worktree_dirty(Path(pin.path))}


def _declared_state_digest(use_case: UseCase | None) -> str | None:
    """Return the sha256 of a declared target's state file, or None without one."""

    declared = use_case.target.declared if use_case is not None else None
    if declared is None or declared.state_file is None:
        return None
    return sha256_file(declared.state_file)


def _target_notes(use_case: UseCase | None) -> tuple[str, ...]:
    """Return the note of a declared target that declares no example state."""

    if use_case is None or use_case.target.has_runtime_context:
        return ()
    return (
        f"target '{use_case.target.key}' declares no example state: generate "
        "and author get no target observations, so a scenario that needs a "
        "target record cannot be authored; name a state file in its target.yaml",
    )


def _use_case_document(use_case: UseCase | None) -> dict[str, object] | None:
    if use_case is None:
        return None
    return _input_document(use_case.key, use_case.root, use_case)


def _input_document(key: str, root: Path, use_case: UseCase) -> dict[str, object]:
    """Return one id, its root, and the run's input files that lie under it.

    Each input file is listed once, under the root that holds it: a shared risk
    extraction under the target root is listed in the target document.
    """

    files = {
        path.relative_to(root).as_posix(): {
            "sha256": sha256_file(path),
            "size": path.stat().st_size,
        }
        for path in use_case.used_files()
        if path.is_relative_to(root)
    }
    return {"id": key, "root": str(root), "files": files}


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "doctor": command_doctor,
        "pins": command_pins,
        "plan": command_plan,
        "run": command_run,
        "coverage": command_coverage,
        "report": command_report,
        "reports": command_report,
        "rejudge": command_rejudge,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
