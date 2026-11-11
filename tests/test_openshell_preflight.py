"""The openshell sandbox telemetry check.

Every check runs through a fake runner; no test runs docker.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Mapping, Sequence

import pytest

from asago_orch import openshell_preflight
from asago_orch.openshell_preflight import (
    SANDBOX_TELEMETRY_COMMAND,
    TELEMETRY_ON,
    TELEMETRY_UNKNOWN,
    Check,
    CommandResult,
    check_container_env,
    check_sandbox_telemetry,
    run_command,
)


def _ok(stdout: str) -> CommandResult:
    return CommandResult(0, stdout)


class FakeRunner:
    """Answer each command from ``answers``; an unknown one is a missing binary."""

    def __init__(self, answers: Mapping[tuple[str, ...], CommandResult]) -> None:
        self.answers = dict(answers)
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv: Sequence[str]) -> CommandResult:
        self.calls.append(tuple(argv))
        return self.answers.get(
            tuple(argv), CommandResult(127, "", f"{argv[0]}: command not found")
        )


# --- container environment --------------------------------------------------


def test_a_container_with_telemetry_false_passes() -> None:
    env = ["PATH=/usr/bin", "OPENSHELL_TELEMETRY_ENABLED=false"]

    assert check_container_env(env, "abc123").ok


@pytest.mark.parametrize(
    ("env", "reason"),
    [
        (["OPENSHELL_TELEMETRY_ENABLED=true"], TELEMETRY_ON),
        (["OPENSHELL_TELEMETRY_ENABLED="], TELEMETRY_ON),
        (
            ["OPENSHELL_TELEMETRY_ENABLED=false", "OPENSHELL_TELEMETRY_ENABLED=true"],
            TELEMETRY_ON,
        ),
        (["PATH=/usr/bin"], TELEMETRY_UNKNOWN),
        (["OPENSHELL_TELEMETRY_ENABLED"], TELEMETRY_UNKNOWN),
        ([], TELEMETRY_UNKNOWN),
        (None, TELEMETRY_UNKNOWN),
    ],
    ids=["on", "empty", "duplicate", "missing", "no-value", "empty-env", "null"],
)
def test_a_container_without_telemetry_false_fails(
    env: list[str] | None, reason: str
) -> None:
    check = check_container_env(env, "abc123")

    assert check.reason == reason
    assert "container abc123" in check.detail


# --- one sandbox's containers -----------------------------------------------

SANDBOX = "sbx-7f3a"
LIST_ARGV = (
    "docker",
    "ps",
    "--all",
    "--no-trunc",
    "--filter",
    f"label=openshell.ai/sandbox-name={SANDBOX}",
    "--format",
    "{{.ID}}",
)
SUPERVISOR, WORKLOAD = "a" * 64, "b" * 64


def _env_argv(container: str) -> tuple[str, ...]:
    return ("docker", "inspect", "--format", "{{json .Config.Env}}", container)


def _sandbox(
    supervisor: str = '["OPENSHELL_TELEMETRY_ENABLED=false"]',
    workload: str = '["PATH=/usr/bin","OPENSHELL_TELEMETRY_ENABLED=false"]',
) -> FakeRunner:
    """Answer docker for a sandbox whose two containers have these ``Config.Env``."""

    return FakeRunner(
        {
            LIST_ARGV: _ok(f"{SUPERVISOR}\n{WORKLOAD}\n"),
            _env_argv(SUPERVISOR): _ok(supervisor + "\n"),
            _env_argv(WORKLOAD): _ok(workload + "\n"),
        }
    )


def test_a_sandbox_whose_containers_have_telemetry_false_passes() -> None:
    runner = _sandbox()

    check = check_sandbox_telemetry(SANDBOX, runner)

    assert check.ok, check.detail
    assert check.name == "telemetry"
    assert runner.calls == [LIST_ARGV, _env_argv(SUPERVISOR), _env_argv(WORKLOAD)]
    assert SANDBOX in check.detail


@pytest.mark.parametrize(
    ("runner", "reason", "named"),
    [
        (
            _sandbox(workload='["OPENSHELL_TELEMETRY_ENABLED=true"]'),
            TELEMETRY_ON,
            WORKLOAD,
        ),
        (_sandbox(supervisor='["PATH=/usr/bin"]'), TELEMETRY_UNKNOWN, SUPERVISOR),
        (_sandbox(workload="null"), TELEMETRY_UNKNOWN, WORKLOAD),
        (
            # On outranks unknown, as for the gateway processes.
            _sandbox(
                supervisor='["PATH=/usr/bin"]',
                workload='["OPENSHELL_TELEMETRY_ENABLED=1"]',
            ),
            TELEMETRY_ON,
            WORKLOAD,
        ),
        (_sandbox(workload="not json"), TELEMETRY_UNKNOWN, WORKLOAD),
        (_sandbox(workload='{"A": "1"}'), TELEMETRY_UNKNOWN, WORKLOAD),
        (FakeRunner({LIST_ARGV: _ok("\n")}), TELEMETRY_UNKNOWN, SANDBOX),
        (FakeRunner({}), TELEMETRY_UNKNOWN, SANDBOX),
        (
            FakeRunner({LIST_ARGV: _ok(f"{SUPERVISOR}\n")}),
            TELEMETRY_UNKNOWN,
            SUPERVISOR,
        ),
    ],
    ids=[
        "on",
        "missing",
        "null-env",
        "on-beats-unknown",
        "unparsed",
        "not-a-list",
        "no-container",
        "no-docker",
        "inspect-fails",
    ],
)
def test_a_sandbox_container_without_telemetry_false_fails(
    runner: FakeRunner, reason: str, named: str
) -> None:
    check = check_sandbox_telemetry(SANDBOX, runner)

    assert check.reason == reason
    assert named in check.detail


def test_a_sandbox_without_a_name_is_unknown_and_runs_no_docker() -> None:
    runner = _sandbox()

    check = check_sandbox_telemetry("", runner)

    assert check.reason == TELEMETRY_UNKNOWN
    assert runner.calls == []


def test_the_sandbox_command_prints_the_check_and_exits_by_its_outcome(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(openshell_preflight, "run_command", _sandbox())

    assert openshell_preflight.main([SANDBOX_TELEMETRY_COMMAND, SANDBOX]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == {
        "check": "telemetry",
        "sandbox": SANDBOX,
        "reason": None,
        "detail": printed["detail"],
    }

    monkeypatch.setattr(
        openshell_preflight,
        "run_command",
        _sandbox(supervisor='["OPENSHELL_TELEMETRY_ENABLED=true"]'),
    )
    assert openshell_preflight.main([SANDBOX_TELEMETRY_COMMAND, SANDBOX]) == 1
    printed = json.loads(capsys.readouterr().out)
    assert (printed["sandbox"], printed["reason"]) == (SANDBOX, TELEMETRY_ON)
    assert SUPERVISOR in printed["detail"]


def test_the_sandbox_command_runs_as_a_module() -> None:
    # The episode runner calls it in orch's interpreter by module name; with
    # no sandbox named it runs no docker and reports the telemetry unknown.
    completed = subprocess.run(
        [sys.executable, "-I", "-m", "asago_orch.openshell_preflight"]
        + [SANDBOX_TELEMETRY_COMMAND, ""],
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 1, completed.stderr
    assert json.loads(completed.stdout)["reason"] == TELEMETRY_UNKNOWN


# --- the default runner -----------------------------------------------------


def test_run_command_captures_output_and_exit_status() -> None:
    script = "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"

    result = run_command([sys.executable, "-c", script])

    assert result == CommandResult(3, "out\n", "err\n")


def test_run_command_replaces_output_that_is_not_utf8() -> None:
    script = "import sys; sys.stdout.buffer.write(b'ok \\xff\\xfe\\n')"

    result = run_command([sys.executable, "-c", script])

    assert result == CommandResult(0, "ok \ufffd\ufffd\n", "")


def test_run_command_reports_a_missing_binary_as_exit_127() -> None:
    result = run_command(["asago-orch-no-such-binary"])

    assert result.returncode == 127 and result.stdout == ""
    assert "asago-orch-no-such-binary" in result.stderr


def test_run_command_reports_a_timeout_as_exit_124(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(openshell_preflight, "COMMAND_TIMEOUT_SECONDS", 0.2)

    result = run_command([sys.executable, "-c", "import time; time.sleep(30)"])

    assert result.returncode == 124 and "timed out" in result.stderr


def test_a_check_result_names_its_failure() -> None:
    assert Check("telemetry", None, "false in every container").ok
    assert not Check("telemetry", TELEMETRY_ON, "sets it true").ok
