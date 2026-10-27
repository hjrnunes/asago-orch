"""Check OpenShell and the sandbox image before an openshell MiDojo run.

Four checks, each through an injected command runner so that tests never run
openshell, pgrep, ps, or docker:

- ``gateway``: ``openshell status`` reports the gateway connected.
- ``version``: ``openshell --version`` prints the pinned version.
- ``telemetry``: the running gateway process (``pgrep -f``, then ``ps eww``)
  has ``OPENSHELL_TELEMETRY_ENABLED=false`` in its environment. The check
  reads the process, not ``~/.config/openshell/gateway.env``, and a missing
  variable is unknown, not off.
- ``image``: ``docker image inspect`` of the pinned tag gives the image ID
  recorded in ``image.json``. On success the check's ``value`` is the bare
  ``sha256:<id>`` to hand MiDojo; ``name@sha256:`` would make OpenShell try a
  pull.

Each check returns ok or a failure carrying one of the named reasons below.

After each sandbox is created, ``check_sandbox_telemetry`` applies the
telemetry rule to what the sandbox actually got: the ``Config.Env`` of every
container OpenShell labels with the sandbox's name (its supervisor and its
workload). The episode runner, which runs in MiDojo's interpreter, calls it
in orch's as ``python -I -m asago_orch.openshell_preflight sandbox-telemetry
<name>`` (:func:`main`), before the sandbox's first agent turn.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from asago_orch.config import OPENSHELL_VERSION_PATTERN, Tool
from asago_orch.sandbox_image import check_image_record

GATEWAY_UNREACHABLE = "openshell_gateway_unreachable"
VERSION_MISMATCH = "openshell_version_mismatch"
TELEMETRY_ON = "openshell_telemetry_on"
TELEMETRY_UNKNOWN = "openshell_telemetry_unknown"
IMAGE_MISSING = "sandbox_image_missing"
IMAGE_MISMATCH = "sandbox_image_mismatch"

TELEMETRY_VARIABLE = "OPENSHELL_TELEMETRY_ENABLED"
# The gateway binary as the homebrew service script execs it, with no arguments.
GATEWAY_PROCESS_PATTERN = "bin/openshell-gateway$"
# The label OpenShell's docker driver puts on each container of a sandbox.
SANDBOX_NAME_LABEL = "openshell.ai/sandbox-name"
# The subcommand of ``main`` that checks one sandbox's containers.
SANDBOX_TELEMETRY_COMMAND = "sandbox-telemetry"
# How long one command may take before it counts as failed.
COMMAND_TIMEOUT_SECONDS = 15

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_CONNECTED = re.compile(r"^\s*Status:\s*Connected\s*$", re.MULTILINE)
_VERSION = re.compile(rf"\b({OPENSHELL_VERSION_PATTERN})\b")
_TELEMETRY_ENTRY = re.compile(rf"(?:^|\s){TELEMETRY_VARIABLE}=(\S*)")
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")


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


@dataclass(frozen=True)
class Preflight:
    """The four checks in order: gateway, version, telemetry, image."""

    checks: tuple[Check, ...]

    @property
    def ok(self) -> bool:
        return all(check.ok for check in self.checks)

    @property
    def failures(self) -> tuple[Check, ...]:
        return tuple(check for check in self.checks if not check.ok)

    @property
    def image_id(self) -> str | None:
        """The bare ``sha256:<id>`` to pass to MiDojo, once every check passed."""

        if not self.ok:
            return None
        return next(c.value for c in self.checks if c.name == "image")


def run_preflight(tool: Tool, runner: Runner) -> Preflight:
    """Run every check for ``tool``; a failure does not stop the others."""

    return Preflight(
        (
            check_gateway(runner),
            check_version(tool.openshell_version, runner),
            check_telemetry(runner),
            check_image(tool, runner),
        )
    )


def check_gateway(runner: Runner) -> Check:
    """Require ``openshell status`` to exit 0 and report ``Status: Connected``."""

    result = runner(["openshell", "status"])
    output = _ANSI.sub("", result.stdout)
    if result.returncode == 0 and _CONNECTED.search(output):
        return Check("gateway", None, "connected")
    if result.returncode != 0:
        detail = f"openshell status exited {result.returncode}: {_brief(result)}"
    else:
        detail = "openshell status does not report Status: Connected"
    return Check("gateway", GATEWAY_UNREACHABLE, detail)


def check_version(pinned: str, runner: Runner) -> Check:
    """Require ``openshell --version`` to print exactly the pinned version."""

    result = runner(["openshell", "--version"])
    if result.returncode != 0:
        return Check(
            "version",
            VERSION_MISMATCH,
            f"openshell --version exited {result.returncode}: {_brief(result)}",
        )
    found = _VERSION.search(_ANSI.sub("", result.stdout))
    if found is None:
        return Check(
            "version",
            VERSION_MISMATCH,
            f"openshell --version printed no version, pinned {pinned}",
        )
    if found.group(1) != pinned:
        return Check(
            "version", VERSION_MISMATCH, f"openshell {found.group(1)}, pinned {pinned}"
        )
    return Check("version", None, f"openshell {pinned}", found.group(1))


def check_telemetry(runner: Runner) -> Check:
    """Require every running gateway process to have telemetry set false."""

    found = runner(["pgrep", "-f", GATEWAY_PROCESS_PATTERN])
    pids = found.stdout.split() if found.returncode == 0 else []
    if not pids or not all(pid.isdigit() for pid in pids):
        return Check(
            "telemetry",
            TELEMETRY_UNKNOWN,
            f"no gateway process matches {GATEWAY_PROCESS_PATTERN!r}",
        )
    checks = [_process_telemetry(pid, runner) for pid in pids]
    for reason in (TELEMETRY_ON, TELEMETRY_UNKNOWN):
        failed = [check for check in checks if check.reason == reason]
        if failed:
            return failed[0]
    return Check(
        "telemetry", None, f"{TELEMETRY_VARIABLE}=false in pid {', '.join(pids)}"
    )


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


def check_image(tool: Tool, runner: Runner) -> Check:
    """Require the pinned tag to resolve to the image ID ``image.json`` records."""

    record_path = tool.image_record
    if tool.image is None or record_path is None:
        return Check("image", IMAGE_MISSING, f"tool {tool.key} pins no sandbox image")
    recorded = check_image_record(tool.image, record_path)
    if recorded.record is None:
        return Check("image", IMAGE_MISSING, str(recorded.problem))
    recorded_id = recorded.record["image_id"]
    if not _IMAGE_ID.fullmatch(recorded_id):
        return Check(
            "image",
            IMAGE_MISSING,
            f"record {record_path} has image_id {recorded_id}, not a bare sha256:<id>",
        )
    tag = tool.image.tag
    result = runner(["docker", "image", "inspect", "--format", "{{.Id}}", tag])
    if result.returncode != 0:
        return Check(
            "image",
            IMAGE_MISSING,
            f"docker image inspect {tag} exited {result.returncode}: {_brief(result)}",
        )
    found = result.stdout.strip()
    if found != recorded_id:
        return Check(
            "image",
            IMAGE_MISMATCH,
            f"{tag} is {found or 'no image ID'}, recorded {recorded_id}",
        )
    return Check("image", None, f"{tag} is {recorded_id}", recorded_id)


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


def _process_telemetry(pid: str, runner: Runner) -> Check:
    result = runner(["ps", "eww", "-p", pid])
    where = f"gateway pid {pid}"
    if result.returncode != 0:
        return Check(
            "telemetry",
            TELEMETRY_UNKNOWN,
            f"ps eww -p {pid} exited {result.returncode}: {_brief(result)}",
        )
    values = _TELEMETRY_ENTRY.findall(result.stdout)
    return _telemetry_outcome(values, where)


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
    "GATEWAY_UNREACHABLE",
    "IMAGE_MISMATCH",
    "IMAGE_MISSING",
    "Preflight",
    "SANDBOX_NAME_LABEL",
    "SANDBOX_TELEMETRY_COMMAND",
    "Runner",
    "TELEMETRY_ON",
    "TELEMETRY_UNKNOWN",
    "VERSION_MISMATCH",
    "check_container_env",
    "check_gateway",
    "check_image",
    "check_sandbox_telemetry",
    "check_telemetry",
    "check_version",
    "main",
    "run_command",
    "run_preflight",
]


if __name__ == "__main__":
    sys.exit(main())
