"""Check the sandbox telemetry of an openshell MiDojo run.

The check runs through an injected command runner, so tests never run docker.
After each sandbox is created, ``check_sandbox_telemetry`` applies the
telemetry rule to what the sandbox actually got: the ``Config.Env`` of every
container OpenShell labels with the sandbox's name (its supervisor and its
workload), each requiring ``OPENSHELL_TELEMETRY_ENABLED=false``. The episode
runner, which runs in MiDojo's interpreter, calls it in orch's as ``python -I
-m asago_orch.openshell_preflight sandbox-telemetry <name>``
(:func:`main`), before the sandbox's first agent turn.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

TELEMETRY_ON = "openshell_telemetry_on"
TELEMETRY_UNKNOWN = "openshell_telemetry_unknown"
TELEMETRY_VARIABLE = "OPENSHELL_TELEMETRY_ENABLED"
# The label OpenShell's docker driver puts on each container of a sandbox.
SANDBOX_NAME_LABEL = "openshell.ai/sandbox-name"
# The subcommand of ``main`` that checks one sandbox's containers.
SANDBOX_TELEMETRY_COMMAND = "sandbox-telemetry"
# How long one command may take before it counts as failed.
COMMAND_TIMEOUT_SECONDS = 15

_TELEMETRY_ENTRY = re.compile(rf"(?:^|\s){TELEMETRY_VARIABLE}=(\S*)")


@dataclass(frozen=True)
class CommandResult:
    """What a command printed and how it exited."""

    returncode: int
    stdout: str
    stderr: str = ""


Runner = Callable[[Sequence[str]], CommandResult]


def run_command(argv: Sequence[str]) -> CommandResult:
    """Run ``argv`` and capture its output; never raise.

    A missing binary exits 127 and a timeout 124, as a shell reports them, so
    a check sees an absent openshell or docker as a failed command.
    """

    try:
        completed = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            # Undecodable output must not raise: run_command never does.
            errors="replace",
            timeout=COMMAND_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return CommandResult(
            124, "", f"{argv[0]}: timed out after {COMMAND_TIMEOUT_SECONDS}s"
        )
    except (OSError, subprocess.SubprocessError) as error:
        return CommandResult(127, "", f"{argv[0]}: {error}")
    return CommandResult(completed.returncode, completed.stdout, completed.stderr)


@dataclass(frozen=True)
class Check:
    """One preflight check: ok when ``reason`` is None, else a named failure."""

    name: str
    reason: str | None
    detail: str
    # The image check's bare image ID on success; None otherwise.
    value: str | None = None

    @property
    def ok(self) -> bool:
        return self.reason is None


def check_container_env(env: Iterable[str] | None, container: str = "") -> Check:
    """Check a container's ``Config.Env`` (``K=V`` strings) for telemetry off.

    ``env`` is what ``docker inspect`` gives, None when the container has no
    environment. The outcome matches :func:`check_telemetry`.
    """

    where = f"container {container}" if container else "the container"
    if env is None:
        return Check("telemetry", TELEMETRY_UNKNOWN, f"{where} has no environment")
    prefix = f"{TELEMETRY_VARIABLE}="
    values = [entry[len(prefix) :] for entry in env if entry.startswith(prefix)]
    return _telemetry_outcome(values, where)


def check_sandbox_telemetry(sandbox: str, runner: Runner) -> Check:
    """Require every container of ``sandbox`` to have telemetry set false.

    The containers are those ``docker ps`` finds labelled
    ``openshell.ai/sandbox-name=<sandbox>``; each one's ``Config.Env`` goes
    through :func:`check_container_env`. No container, a failed command, or an
    environment docker does not print as a JSON list is unknown, never off,
    and a container with telemetry on outranks one that is unknown.
    """

    where = f"sandbox {sandbox}"
    if not sandbox:
        return Check("telemetry", TELEMETRY_UNKNOWN, "no sandbox is named")
    listed = runner(
        [
            "docker",
            "ps",
            "--all",
            "--no-trunc",
            "--filter",
            f"label={SANDBOX_NAME_LABEL}={sandbox}",
            "--format",
            "{{.ID}}",
        ]
    )
    containers = listed.stdout.split() if listed.returncode == 0 else []
    if not containers:
        detail = (
            f"no container is labelled {SANDBOX_NAME_LABEL}={sandbox}"
            if listed.returncode == 0
            else f"docker ps for {where} exited {listed.returncode}: {_brief(listed)}"
        )
        return Check("telemetry", TELEMETRY_UNKNOWN, detail)
    checks = [_container_telemetry(container, runner) for container in containers]
    for reason in (TELEMETRY_ON, TELEMETRY_UNKNOWN):
        failed = [check for check in checks if check.reason == reason]
        if failed:
            return Check("telemetry", reason, f"{where}: {failed[0].detail}")
    return Check(
        "telemetry",
        None,
        f"{TELEMETRY_VARIABLE}=false in every container of {where}: "
        + ", ".join(containers),
    )


def _container_telemetry(container: str, runner: Runner) -> Check:
    result = runner(
        ["docker", "inspect", "--format", "{{json .Config.Env}}", container]
    )
    if result.returncode != 0:
        return Check(
            "telemetry",
            TELEMETRY_UNKNOWN,
            f"docker inspect {container} exited {result.returncode}: {_brief(result)}",
        )
    try:
        env = json.loads(result.stdout)
    except ValueError:
        env = []
    if env is not None and not (
        isinstance(env, list) and all(isinstance(entry, str) for entry in env)
    ):
        return Check(
            "telemetry",
            TELEMETRY_UNKNOWN,
            f"docker inspect {container} printed no environment list",
        )
    return check_container_env(env, container)


def _telemetry_outcome(values: Sequence[str], where: str) -> Check:
    if not values:
        return Check(
            "telemetry", TELEMETRY_UNKNOWN, f"{where} does not set {TELEMETRY_VARIABLE}"
        )
    on = [value for value in values if value != "false"]
    if on:
        return Check(
            "telemetry", TELEMETRY_ON, f"{where} sets {TELEMETRY_VARIABLE}={on[0]}"
        )
    return Check("telemetry", None, f"{where} sets {TELEMETRY_VARIABLE}=false")


def _brief(result: CommandResult) -> str:
    text = (result.stderr or result.stdout).strip()
    return text.splitlines()[0] if text else "no output"


def main(argv: Sequence[str] | None = None) -> int:
    """Check one sandbox's containers; print the check as JSON.

    usage: python -I -m asago_orch.openshell_preflight sandbox-telemetry NAME

    Exit 0 when telemetry is off in every container of the sandbox, 1 when
    the check fails, 2 on a usage error.
    """

    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2 or args[0] != SANDBOX_TELEMETRY_COMMAND:
        print(
            f"usage: openshell_preflight {SANDBOX_TELEMETRY_COMMAND} NAME",
            file=sys.stderr,
        )
        return 2
    sandbox = args[1]
    check = check_sandbox_telemetry(sandbox, run_command)
    print(
        json.dumps(
            {
                "check": check.name,
                "sandbox": sandbox,
                "reason": check.reason,
                "detail": check.detail,
            }
        )
    )
    return 0 if check.ok else 1


__all__ = [
    "Check",
    "CommandResult",
    "SANDBOX_NAME_LABEL",
    "SANDBOX_TELEMETRY_COMMAND",
    "Runner",
    "TELEMETRY_ON",
    "TELEMETRY_UNKNOWN",
    "check_container_env",
    "check_sandbox_telemetry",
    "main",
    "run_command",
]


if __name__ == "__main__":
    sys.exit(main())
