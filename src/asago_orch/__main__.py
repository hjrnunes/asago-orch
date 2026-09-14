"""The asago-orch command line.

Subcommands:

``doctor``  Validate the environment: checkouts, interpreters, contract parity.
``pins``    Capture or verify repository, contract, and interface pins.
``plan``    Resolve every stage without running anything.
``run``     Execute a campaign and write its ledger.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from asago_orch.campaign import CampaignLedger, CampaignRunner, read_ledger
from asago_orch.config import ConfigError, ProjectsConfig, load_config
from asago_orch.pins import (
    PinError,
    capture_pins,
    read_pins,
    sha256_file,
    verify_pins,
    write_pins,
)

DEFAULT_RUNS_DIR = "runs"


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
            "argument, in order: --stage-arg scenario_generation=--use-case "
            "--stage-arg scenario_generation=refund"
        ),
    )


def parse_stage_args(
    values: Sequence[str] | None, config: ProjectsConfig
) -> dict[str, list[str]]:
    """Turn repeated ``STAGE=ARG`` flags into per-stage extra arguments.

    Fails closed on a malformed flag or an unknown stage id, so a typo cannot
    silently drop an argument.
    """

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
        description="Campaign orchestration across the Asago repositories.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    doctor = subparsers.add_parser(
        "doctor", help="Validate the environment and contract parity."
    )
    _add_config_flag(doctor)

    pins = subparsers.add_parser("pins", help="Capture or verify pins.")
    _add_config_flag(pins)
    pins.add_argument(
        "--output",
        type=Path,
        default=Path("config/projects.lock"),
        help="Where to write the pin document.",
    )
    pins.add_argument(
        "--verify",
        nargs="?",
        const=Path("config/projects.lock"),
        type=Path,
        default=None,
        help=(
            "Verify a pin document instead of writing one "
            "(default: config/projects.lock)."
        ),
    )

    plan = subparsers.add_parser("plan", help="Resolve stages without running them.")
    _add_config_flag(plan)
    plan.add_argument("--only", nargs="*", default=None, help="Stage ids to include.")
    _add_stage_arg_flag(plan)
    plan.add_argument(
        "--runs-dir", type=Path, default=Path(DEFAULT_RUNS_DIR), help="Ledger root."
    )
    plan.add_argument("--campaign-id", default=None, help="Explicit campaign id.")

    run = subparsers.add_parser("run", help="Execute a campaign and write its ledger.")
    _add_config_flag(run)
    run.add_argument("--only", nargs="*", default=None, help="Stage ids to run.")
    _add_stage_arg_flag(run)
    run.add_argument(
        "--runs-dir", type=Path, default=Path(DEFAULT_RUNS_DIR), help="Ledger root."
    )
    run.add_argument("--campaign-id", default=None, help="Explicit campaign id.")
    run.add_argument(
        "--dry-run",
        action="store_true",
        help="Record the plan and the ledger without executing anything.",
    )
    run.add_argument(
        "--keep-going",
        action="store_true",
        help="Do not stop at the first failing stage.",
    )
    run.add_argument(
        "--timeout", type=float, default=None, help="Per-stage timeout in seconds."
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
    for key, repository in sorted(config.repositories.items()):
        if not repository.path.is_dir():
            problems.append(f"{key}: path missing: {repository.path}")
            print(f"  {key:10s} MISSING PATH {repository.path}")
        elif not repository.interpreter.is_file():
            problems.append(f"{key}: interpreter missing: {repository.interpreter}")
            print(f"  {key:10s} MISSING VENV {repository.interpreter}")
        else:
            print(f"  {key:10s} ok  {repository.path}")

    producer_lock = config.producer_contract_lock
    consumer_lock = config.consumer_contract_lock
    if (
        producer_lock
        and consumer_lock
        and producer_lock.is_file()
        and consumer_lock.is_file()
    ):
        producer_digest = sha256_file(producer_lock)
        consumer_digest = sha256_file(consumer_lock)
        if producer_digest == consumer_digest:
            print(f"contract kit: identical ({producer_digest[:12]}…)")
        else:
            problems.append(
                "contract kit differs between producer and consumer: "
                f"{producer_digest[:12]}… vs {consumer_digest[:12]}…"
            )
            print("contract kit: DIFFERS")
    else:
        problems.append("contract lock file missing in producer or consumer")

    problems.extend(_check_upstream_lock(config, warnings))

    for key, tool in sorted(config.tools.items()):
        state = "ok" if tool.interpreter else "interpreter not configured"
        print(f"tool {key:10s} {tool.revision[:12]}… {state}")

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


def _check_upstream_lock(config: ProjectsConfig, warnings: list[str]) -> list[str]:
    """Verify the consumer's vendored contract against its recorded upstream pin.

    ``UPSTREAM.lock`` names the producer revision the consumer vendored and the
    digest of the producer's contract lock at that revision. Recomputing the
    digest proves the vendored copy is that pinned revision, not a later edit.

    A differing digest is a hard problem: the two repositories disagree about
    the contract bytes. A matching digest with a moved producer checkout is a
    warning: the bytes still agree, but bundles may carry newer semantics.
    """

    upstream = config.consumer_upstream_lock
    producer_lock = config.producer_contract_lock
    if upstream is None or not upstream.is_file():
        return ["consumer UPSTREAM.lock is missing"]
    if producer_lock is None or not producer_lock.is_file():
        return ["producer contract lock is missing"]

    try:
        document = json.loads(upstream.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"consumer UPSTREAM.lock is not valid JSON: {exc}"]

    recorded = document.get("contract_lock_sha256")
    live = sha256_file(producer_lock)
    revision = str(document.get("revision", ""))[:12]
    if recorded != live:
        recorded_prefix = str(recorded)[:12]
        print(f"upstream pin: MISMATCH ({recorded_prefix}… vs {live[:12]}…)")
        return [
            "producer contract lock does not match the consumer's pinned "
            f"upstream digest: recorded {recorded}, live {live}"
        ]
    print(f"upstream pin: producer contract matches revision {revision}…")

    producer_commit = _git_commit(config, "producer")
    if producer_commit and revision and not producer_commit.startswith(revision):
        print(
            f"upstream pin: producer at {producer_commit[:12]}… (vendored {revision}…)"
        )
        warnings.append(
            f"producer checkout is at {producer_commit[:12]}… but the consumer "
            f"vendored revision {revision}…; the contract bytes match, so "
            "compilation still works, but the repositories are not aligned"
        )
    return []


def _git_commit(config: ProjectsConfig, key: str) -> str | None:
    repository = config.repositories.get(key)
    if repository is None or not repository.path.is_dir():
        return None
    try:
        completed = subprocess.run(
            ["git", "-C", str(repository.path), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return completed.stdout.strip() if completed.returncode == 0 else None


def command_pins(args: argparse.Namespace) -> int:
    config = _load(args)
    if args.verify is not None:
        try:
            recorded = read_pins(args.verify)
        except PinError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        problems = verify_pins(recorded, config)
        if problems:
            print(f"{len(problems)} pin problem(s):")
            for problem in problems:
                print(f"  - {problem}")
            return 1
        print(f"pins verified against {args.verify}")
        return 0

    pins = capture_pins(config)
    try:
        written = write_pins(pins, args.output)
    except OSError as exc:
        print(f"error: could not write {args.output}: {exc}", file=sys.stderr)
        return 1
    print(f"pins written to {written}")
    for key, pin in sorted(pins.repositories.items()):
        commit = (pin.commit or "no commit")[:12]
        dirty = " (dirty)" if pin.dirty else ""
        print(f"  {key:10s} {commit}{dirty}")
    return 0


def _new_ledger(
    config: ProjectsConfig, args: argparse.Namespace, stage_ids: Sequence[str] | None
) -> CampaignLedger:
    pins = capture_pins(config)
    selected = stage_ids if stage_ids is not None else [s.id for s in config.stages]
    try:
        return CampaignLedger.create(
            args.runs_dir,
            pins=pins,
            stage_ids=selected,
            campaign_id=args.campaign_id,
            notes=["plan only"] if getattr(args, "dry_run", False) else [],
        )
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        raise SystemExit(f"could not create campaign ledger: {exc}") from exc


def command_plan(args: argparse.Namespace) -> int:
    config = _load(args)
    # Validate every argument before creating the ledger, so a rejected flag
    # leaves no campaign directory behind.
    extra_argv = _extra_argv(args, config)
    ledger = _new_ledger(config, args, args.only)
    print(f"campaign: {ledger.campaign_id}")
    print(f"ledger:   {ledger.path}")

    runner = CampaignRunner(config, ledger, extra_argv=extra_argv)
    for outcome in runner.plan(args.only):
        stage = config.stage(outcome.id)
        if outcome.status == "blocked":
            mark = "BLOCKED"
            rendered = outcome.failure_detail or outcome.failure_code or "blocked"
        else:
            mark = "ok "
            rendered = " ".join(outcome.argv)
        print(f"  {mark} {outcome.id:20s} [{stage.mode}/{stage.owner}] {rendered}")
    return 0


def _extra_argv(
    args: argparse.Namespace, config: ProjectsConfig
) -> dict[str, list[str]]:
    try:
        return parse_stage_args(getattr(args, "stage_args", None), config)
    except ConfigError as exc:
        raise SystemExit(f"error: {exc}") from exc


def command_run(args: argparse.Namespace) -> int:
    config = _load(args)
    extra_argv = _extra_argv(args, config)
    ledger = _new_ledger(config, args, args.only)
    runner = CampaignRunner(
        config,
        ledger,
        dry_run=args.dry_run,
        extra_argv=extra_argv,
        log=lambda message: print(f"  {message}"),
        **({"stage_timeout": args.timeout} if args.timeout else {}),
    )
    result = runner.run(args.only, stop_on_failure=not args.keep_going)

    print(f"campaign: {result.ledger.campaign_id}")
    print(f"ledger:   {result.ledger.path}")
    document = read_ledger(result.ledger.path)
    for record in document["stages"]:
        detail = f" ({record['failure_detail']})" if record["failure_detail"] else ""
        print(f"  {record['status']:12s} {record['id']}{detail}")
    print(f"outcome: {result.ledger.outcome}")
    return 0 if result.ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "doctor": command_doctor,
        "pins": command_pins,
        "plan": command_plan,
        "run": command_run,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
