"""The asago-orch command-line interface."""

from __future__ import annotations

import argparse
import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

from asago_orch.config import ConfigError, ProjectsConfig, Tool, load_config
from asago_orch.extras_check import check_repository_extras
from asago_orch.gold_guard import GoldGuard
from asago_orch.pins import capture_pins, sha256_file
from asago_orch.run import RunRecord, RunRecordError, RunRunner, abandoned, read_run
from asago_orch.run.interrupt import StageInterrupted, interrupt_signals
from asago_orch.run.runner import select_stage_range
from asago_orch.stage_coverage.capture import default_tool_dir
from asago_orch.stage_coverage.capture import prepare as prepare_coverage
from asago_orch.stage_coverage.report import CoverageReportError
from asago_orch.stage_coverage.report import build_report as build_coverage_report
from asago_orch.stage_coverage.report import render_summary as render_coverage_summary
from asago_orch.stage_coverage.report import write_report as write_coverage_report

DEFAULT_RUNS_DIR = "runs"

# `run` exit codes. 2 stays free because argparse uses it for usage errors.
EXIT_SUCCEEDED = 0
EXIT_FAILED = 1
EXIT_PARTIAL = 3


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
            "Use one producer model profile for discovery interpretation, query "
            "planning, generation, and authoring. Execute, gateway, and judges "
            "keep their configured profiles."
        ),
    )


def _add_target_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--target",
        dest="target_id",
        default=None,
        metavar="ID",
        help="Use the gold-free input bundle for a local target.",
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
    _add_target_flag(doctor)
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
    _add_target_flag(plan)
    plan.add_argument("--from", dest="from_stage", default=None, metavar="STAGE")
    plan.add_argument("--to", dest="to_stage", default=None, metavar="STAGE")
    _add_stage_arg_flag(plan)
    _add_profile_override_flag(plan)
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
    _add_target_flag(run)
    run.add_argument("--from", dest="from_stage", default=None, metavar="STAGE")
    run.add_argument("--to", dest="to_stage", default=None, metavar="STAGE")
    run.add_argument(
        "--reuse",
        default=None,
        metavar="RUN_ID",
        help="Copy and verify stages before --from from an existing run.",
    )
    _add_stage_arg_flag(run)
    _add_profile_override_flag(run)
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

    return parser


def _load(args: argparse.Namespace) -> ProjectsConfig:
    try:
        return load_config(args.config)
    except ConfigError as exc:
        raise SystemExit(f"configuration error: {exc}") from exc


def command_doctor(args: argparse.Namespace) -> int:
    config = _load(args)
    problems: list[str] = []
    warnings: list[str] = []

    print(f"config: {config.source}")
    print(f"python floor: {config.python_floor}")
    _doctor_repositories(config, problems)
    problems.extend(_check_contract_parity(config))
    _doctor_tools(config, problems, warnings)
    _doctor_target_bundle(config, args.target_id, problems)
    runs_dir = getattr(args, "runs_dir", None)
    if runs_dir is not None:
        _doctor_abandoned(runs_dir, warnings)

    if warnings:
        print(f"\n{len(warnings)} warning(s):")
        for warning in warnings:
            print(f"  - {warning}")
    if problems:
        print(f"\n{len(problems)} problem(s):")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("\nenvironment ok")
    return 0


def _doctor_repositories(config: ProjectsConfig, problems: list[str]) -> None:
    for key, repository in sorted(config.repositories.items()):
        if not repository.path.is_dir():
            problems.append(f"{key}: path missing: {repository.path}")
            print(f"  {key:10s} MISSING PATH {repository.path}")
        elif not repository.interpreter.is_file():
            problems.append(f"{key}: interpreter missing: {repository.interpreter}")
            print(f"  {key:10s} MISSING VENV {repository.interpreter}")
        else:
            print(f"  {key:10s} ok  {repository.path}")
            extras = check_repository_extras(repository)
            problems.extend(extras.problems)
            for line in extras.lines:
                print(line)


def _doctor_tools(
    config: ProjectsConfig, problems: list[str], warnings: list[str]
) -> None:
    for key, tool in sorted(config.tools.items()):
        state, problem, warning = _check_tool(tool)
        if problem:
            problems.append(problem)
        if warning:
            warnings.append(warning)
        print(f"tool {key:10s} {tool.revision[:12]}… {state}")


def _doctor_bundle_files(
    config: ProjectsConfig, target_id: str | None, problems: list[str]
) -> tuple[tuple[Path, ...], str]:
    """Return the bundle files the gold guard checks and their label."""

    if target_id:
        try:
            bundle = config.target_bundle(target_id)
        except ConfigError as exc:
            problems.append(str(exc))
            return (), "all"
        return bundle.all_files(), bundle.key
    if config.target_bundle_root.is_dir():
        files = tuple(
            sorted(
                path for path in config.target_bundle_root.rglob("*") if path.is_file()
            )
        )
        return files, "all"
    return (), "all"


def _doctor_target_bundle(
    config: ProjectsConfig, target_id: str | None, problems: list[str]
) -> None:
    bundle_files, bundle_label = _doctor_bundle_files(config, target_id, problems)
    if not bundle_files:
        return
    guard = GoldGuard.from_config(config)
    matches = guard.scan(bundle_files)
    print(f"target bundle: {bundle_label} ({len(bundle_files)} files)")
    if matches:
        for match in matches:
            problems.append(match.detail(guard.gold_dir))
        print(f"gold guard: {len(matches)} match(es)")
    else:
        print(f"gold guard: clean ({len(guard.corpus_files)} answer files checked)")


def _doctor_abandoned(runs_dir: Path, warnings: list[str]) -> None:
    stale = abandoned.find_abandoned_stages(runs_dir)
    print(f"abandoned stage records: {len(stale)} (left unchanged)")
    for item in stale:
        orphans = (
            f"; orphan pids {', '.join(str(pid) for pid in item.orphan_pids)}"
            if item.orphan_pids
            else ""
        )
        print(
            f"  {item.run_id}/{item.stage_id} running, no live orch process "
            f"(last written {item.last_written}{orphans})"
        )
    if stale:
        warnings.append(
            f"{len(stale)} stage record(s) say running with no live orch "
            "process; their runs were killed (start a new run instead of "
            "editing them, and stop any orphan pids listed above)"
        )


def _check_tool(tool: Tool) -> tuple[str, str | None, str | None]:
    """Return a tool's display state, a problem, and a warning."""

    missing = []
    if tool.interpreter is None or not tool.interpreter.is_file():
        missing.append(f"interpreter {tool.interpreter or '(not configured)'}")
    if tool.checkout is not None and not tool.checkout.is_dir():
        missing.append(f"checkout {tool.checkout}")
    if missing:
        detail = "; ".join(missing)
        return (
            f"MISSING {detail}",
            None,
            f"tool {tool.key}: missing {detail} (run scripts/setup-{tool.key}.sh; "
            "required by the stages that use it)",
        )
    if tool.checkout is not None and tool.revision:
        head = _git_head(tool.checkout)
        if head != tool.revision:
            return (
                f"REVISION {head or 'unknown'}",
                f"tool {tool.key}: checkout {tool.checkout} is at "
                f"{head or 'an unknown revision'}, expected {tool.revision}",
                None,
            )
    return f"ok  {tool.interpreter}", None, None


def _git_head(repository: Path) -> str | None:
    try:
        completed = subprocess.run(
            ["git", "-C", str(repository), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout.strip() if completed.returncode == 0 else None


def _check_contract_parity(config: ProjectsConfig) -> list[str]:
    """Check every configured authority/mirror file pair and lock digest."""

    problems: list[str] = []
    if not config.contracts:
        print("contracts: none configured")
        return ["no shared contracts configured"]

    for contract in config.contracts:
        authority_lock = contract.authority.lock
        mirror_lock = contract.mirror.lock
        authority_document = _read_contract_lock(
            authority_lock,
            f"{contract.id} authority",
            problems,
        )
        mirror_document = _read_contract_lock(
            mirror_lock,
            f"{contract.id} mirror",
            problems,
        )
        contract_problems = len(problems)

        for file in contract.files:
            authority_digest = _lock_file_digest(
                authority_document,
                file.lock_path,
                f"{contract.id} authority",
                problems,
            )
            mirror_digest = _lock_file_digest(
                mirror_document,
                file.lock_path,
                f"{contract.id} mirror",
                problems,
            )
            if not file.authority.is_file():
                problems.append(
                    f"{contract.id}: authority file missing: {file.authority}"
                )
                continue
            if not file.mirror.is_file():
                problems.append(f"{contract.id}: mirror file missing: {file.mirror}")
                continue

            authority_file_digest = sha256_file(file.authority)
            mirror_file_digest = sha256_file(file.mirror)
            if authority_file_digest != mirror_file_digest:
                problems.append(
                    f"{contract.id}: mirror file differs for {file.lock_path}: "
                    f"{file.authority} vs {file.mirror}"
                )
            if authority_digest != authority_file_digest:
                problems.append(
                    f"{contract.id}: authority lock digest mismatch for "
                    f"{file.lock_path}: recorded {authority_digest}, "
                    f"live {authority_file_digest}"
                )
            if mirror_digest != mirror_file_digest:
                problems.append(
                    f"{contract.id}: mirror lock digest mismatch for "
                    f"{file.lock_path}: recorded {mirror_digest}, "
                    f"live {mirror_file_digest}"
                )
            if (
                authority_digest is not None
                and mirror_digest is not None
                and authority_digest != mirror_digest
            ):
                problems.append(
                    f"{contract.id}: mirror lock digest differs for "
                    f"{file.lock_path}: {authority_digest} vs {mirror_digest}"
                )

        if len(problems) == contract_problems:
            print(
                f"contract {contract.id}: ok ({len(contract.files)} files; "
                f"{contract.authority.repository} authority, "
                f"{contract.mirror.repository} mirror)"
            )
        else:
            print(f"contract {contract.id}: DIFFERS")
    return problems


def _read_contract_lock(
    path: Path,
    label: str,
    problems: list[str],
) -> dict[str, object]:
    """Read one lock document without allowing malformed data to escape."""

    if not path.is_file():
        problems.append(f"{label} lock file missing: {path}")
        return {}
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        problems.append(f"{label} lock file is invalid: {path} ({exc})")
        return {}
    if not isinstance(document, dict):
        problems.append(f"{label} lock file must contain a JSON object: {path}")
        return {}
    return document


def _lock_file_digest(
    document: dict[str, object],
    path: str,
    label: str,
    problems: list[str],
) -> str | None:
    files = document.get("files")
    if not isinstance(files, dict):
        problems.append(f"{label} lock has no files mapping")
        return None
    digest = files.get(path)
    if not isinstance(digest, str):
        problems.append(f"{label} lock has no digest for {path}")
        return None
    return digest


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
    target_bundle=None,
    persist: bool = True,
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
            notes=["plan only"] if getattr(args, "dry_run", False) else [],
            target=_target_document(target_bundle),
            persist=persist,
        )
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        raise SystemExit(f"could not create run record: {exc}") from exc


def command_plan(args: argparse.Namespace) -> int:
    config = _load(args)
    target_bundle = _target_bundle(config, args.target_id)
    extra_argv = _extra_argv(args, config)
    run = _new_run(config, args, target_bundle=target_bundle, persist=False)
    print(f"run:  {run.run_id}")
    print(f"path: {run.path}")

    runner = RunRunner(
        config,
        run,
        extra_argv=extra_argv,
        target_bundle=target_bundle,
    )
    try:
        planned = runner.plan(from_stage=args.from_stage, to_stage=args.to_stage)
    except (ConfigError, RunRecordError) as exc:
        raise SystemExit(f"error: {exc}") from exc
    for outcome in planned:
        stage = config.stage(outcome.stage_id)
        if outcome.status == "blocked":
            mark = "BLOCKED"
            rendered = (outcome.failure or {}).get("detail", "blocked")
        else:
            mark = "ok "
            rendered = " ".join(outcome.argv)
        print(
            f"  {mark} {outcome.stage_id:20s} [{stage.mode}/{stage.owner}] {rendered}"
        )
        if outcome.status != "blocked" and stage.foreach is not None:
            print("       note: runs once per matched item")
        plan_note = getattr(runner.in_process.get(stage.id), "plan_note", None)
        if outcome.status != "blocked" and plan_note:
            print(f"       note: {plan_note}")
    return int(
        any(
            outcome.status == "blocked"
            and (outcome.failure or {}).get("kind") == "config"
            for outcome in planned
        )
    )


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
    gateway_profile = "gemma4-oc"
    if config.has_stage("discover"):
        settings = config.stage("discover").settings
        gateway_profile = str(
            settings.get("gateway_profile")
            or settings.get("target_model_profile")
            or settings.get("capture_query_profile")
            or settings.get("query_profile")
            or gateway_profile
        )
    profile_args = {
        "discover": [
            "--profile",
            profile,
            "--query-profile",
            profile,
            "--gateway-profile",
            gateway_profile,
        ],
        "generate": ["--profile", profile],
        "author": ["--profile", profile, "--review-model-profile", profile],
    }
    return {
        stage_id: [*profile_args.get(stage_id, ()), *grouped.get(stage_id, ())]
        for stage_id in set(grouped) | set(profile_args)
        if config.has_stage(stage_id)
    }


def command_run(args: argparse.Namespace) -> int:
    config = _load(args)
    target_bundle = _target_bundle(config, args.target_id)
    extra_argv = _extra_argv(args, config)
    if args.reuse and not args.from_stage:
        raise SystemExit("error: --reuse requires --from")
    reuse_path, reused_from = _resolve_reuse(args)
    stage_coverage = None
    if args.coverage and not args.dry_run:
        stage_coverage = _prepare_stage_coverage(config, args)
    run = _new_run(
        config,
        args,
        reused_from=reused_from,
        target_bundle=target_bundle,
    )
    if stage_coverage is not None:
        run.notes.append(
            "stage coverage: " + ", ".join(sorted(stage_coverage.probes)),
        )
    runner = RunRunner(
        config,
        run,
        dry_run=args.dry_run,
        retry=args.retry,
        extra_argv=extra_argv,
        target_bundle=target_bundle,
        coverage=stage_coverage,
        **({"stage_timeout": args.timeout} if args.timeout else {}),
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
        raise SystemExit(f"error: {exc}") from exc
    except StageInterrupted as exc:
        if run.outcome == "running":
            run.finish("interrupted")
        print(f"run:  {run.run_id}")
        print(f"path: {run.path}")
        print(f"outcome: {run.outcome} ({exc.signal_name})")
        return exc.exit_code

    _print_run_result(result)
    return run_exit_code(result)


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


def _print_run_result(result) -> None:
    print(f"run:  {result.ledger.run_id}")
    print(f"path: {result.ledger.path}")
    document = read_run(result.ledger.path)
    for stage_id, status in document["stages"].items():
        record = result.ledger.stage(stage_id)
        detail = f" ({record.failure['kind']})" if record.failure else ""
        print(f"  {status:12s} {stage_id}{detail}")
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


def run_exit_code(result) -> int:
    """Map a run result to the documented ``asago-orch run`` exit code."""

    if result.failed or result.blocked:
        return EXIT_FAILED
    if result.partial:
        return EXIT_PARTIAL
    return EXIT_SUCCEEDED


def _target_bundle(config: ProjectsConfig, target_id: str | None):
    if target_id is None:
        return None
    try:
        return config.target_bundle(target_id)
    except ConfigError as exc:
        raise SystemExit(f"error: {exc}") from exc


def _target_document(target_bundle) -> dict[str, object] | None:
    if target_bundle is None:
        return None
    files = {
        target_bundle.relative_path(path): {
            "sha256": sha256_file(path),
            "size": path.stat().st_size,
        }
        for path in target_bundle.used_files()
    }
    return {
        "id": target_bundle.key,
        "root": str(target_bundle.root),
        "files": files,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "doctor": command_doctor,
        "pins": command_pins,
        "plan": command_plan,
        "run": command_run,
        "coverage": command_coverage,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
