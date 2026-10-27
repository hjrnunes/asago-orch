"""The openshell preflight's checks, its config pin, and doctor's report of it.

Every check runs through a fake runner; no test runs openshell, pgrep, ps, or
docker.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from test_midojo_config import IMAGE_TAG, MIDOJO, _image_block, _record
from test_tool_selection import ADAPT_STAGE, BASE, _load

from asago_orch import openshell_preflight
from asago_orch.config import ConfigError, load_config
from asago_orch.doctor import Finding, check_tool_openshell, check_tools
from asago_orch.openshell_preflight import (
    GATEWAY_UNREACHABLE,
    IMAGE_MISMATCH,
    IMAGE_MISSING,
    SANDBOX_TELEMETRY_COMMAND,
    TELEMETRY_ON,
    TELEMETRY_UNKNOWN,
    VERSION_MISMATCH,
    Check,
    CommandResult,
    check_container_env,
    check_gateway,
    check_image,
    check_sandbox_telemetry,
    check_telemetry,
    check_version,
    run_command,
    run_preflight,
)

IMAGE_ID = "sha256:" + "e" * 64
STATUS = (
    "Server Status\n\n  Gateway: openshell\n  Server: https://localhost:17670\n"
    "  Status: Connected\n  Version: 0.1.2\n"
)
PS_HEADER = "  PID   TT  STAT      TIME COMMAND\n"
GATEWAY = "/opt/homebrew/opt/openshell/bin/openshell-gateway"

STATUS_ARGV = ("openshell", "status")
VERSION_ARGV = ("openshell", "--version")
PGREP_ARGV = ("pgrep", "-f", "bin/openshell-gateway$")
INSPECT_ARGV = ("docker", "image", "inspect", "--format", "{{.Id}}", IMAGE_TAG)


def _ps(pid: str = "6878") -> tuple[str, ...]:
    return ("ps", "eww", "-p", pid)


def _ps_output(*env: str, pid: str = "6878") -> str:
    return f"{PS_HEADER} {pid}   ??  S      0:01.00 {GATEWAY} {' '.join(env)}\n"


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


def _ok(stdout: str) -> CommandResult:
    return CommandResult(0, stdout)


def _healthy(**overrides: CommandResult) -> FakeRunner:
    answers = {
        STATUS_ARGV: _ok(STATUS),
        VERSION_ARGV: _ok("openshell 0.1.2\n"),
        PGREP_ARGV: _ok("6878\n"),
        _ps(): _ok(_ps_output("HOME=/Users/x", "OPENSHELL_TELEMETRY_ENABLED=false")),
        INSPECT_ARGV: _ok(IMAGE_ID + "\n"),
    }
    names = {
        "status": STATUS_ARGV,
        "version": VERSION_ARGV,
        "pgrep": PGREP_ARGV,
        "ps": _ps(),
        "inspect": INSPECT_ARGV,
    }
    answers.update({names[key]: value for key, value in overrides.items()})
    return FakeRunner(answers)


OPENSHELL_LINE = '    openshell_version: "0.1.2"\n'


def _config(tmp_path: Path, extra: str = OPENSHELL_LINE, image: bool = True):
    block = (_image_block() if image else "") + extra
    body = MIDOJO.replace(
        "    adapter: asago-bundle-midojo\n",
        "    adapter: asago-bundle-midojo\n" + block,
    )
    return _load(tmp_path, BASE + ADAPT_STAGE + body)


def _tool(tmp_path: Path):
    return _config(tmp_path).tools["midojo"]


# --- config -----------------------------------------------------------------


def test_the_version_pin_loads(tmp_path: Path) -> None:
    loaded = _config(tmp_path)

    assert loaded.tools["midojo"].openshell_version == "0.1.2"
    assert loaded.tools["garak"].openshell_version == ""


def test_a_tool_without_the_pin_has_none(tmp_path: Path) -> None:
    assert _config(tmp_path, extra="").tools["midojo"].openshell_version == ""


@pytest.mark.parametrize(
    "line",
    [
        "    openshell_version: 0.1\n",  # YAML reads a float
        "    openshell_version: 1\n",
        "    openshell_version: ''\n",
        "    openshell_version: '0.1'\n",
        "    openshell_version: 'v0.1.2'\n",
        "    openshell_version: '0.1.2 '\n",
        "    openshell_version: '>=0.1.2'\n",
        "    openshell_version: [0.1.2]\n",
        "    openshell_version:\n",
    ],
)
def test_a_malformed_version_pin_is_refused(tmp_path: Path, line: str) -> None:
    with pytest.raises(ConfigError, match="openshell_version must be an exact release"):
        _config(tmp_path, extra=line)


def test_a_version_pin_with_a_prerelease_suffix_loads(tmp_path: Path) -> None:
    loaded = _config(tmp_path, extra="    openshell_version: '0.2.0-rc.1'\n")

    assert loaded.tools["midojo"].openshell_version == "0.2.0-rc.1"


def test_a_version_pin_with_a_prerelease_and_build_loads(tmp_path: Path) -> None:
    loaded = _config(tmp_path, extra="    openshell_version: '0.2.0-rc.1+build.2'\n")

    assert loaded.tools["midojo"].openshell_version == "0.2.0-rc.1+build.2"


def test_a_version_pin_needs_the_image_pin(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="openshell_version needs tools.midojo.image"):
        _config(tmp_path, image=False)


def test_the_committed_config_pins_openshell() -> None:
    assert load_config().tools["midojo"].openshell_version == "0.1.2"


# --- gateway ----------------------------------------------------------------


def test_a_connected_gateway_passes() -> None:
    assert check_gateway(_healthy()).ok


def test_a_connected_status_with_colour_codes_passes() -> None:
    coloured = STATUS.replace("Connected", "\x1b[32mConnected\x1b[0m")

    assert check_gateway(_healthy(status=_ok(coloured))).ok


@pytest.mark.parametrize(
    ("result", "detail"),
    [
        (CommandResult(1, "", "error: connection refused"), "connection refused"),
        (CommandResult(127, "", "openshell: not found"), "exited 127"),
        (_ok(STATUS.replace("Connected", "Disconnected")), "does not report"),
        (_ok("Server Status\n"), "does not report"),
        (CommandResult(1, STATUS), "exited 1"),
    ],
    ids=["refused", "missing", "disconnected", "no-status", "nonzero"],
)
def test_a_gateway_that_is_not_connected_is_unreachable(
    result: CommandResult, detail: str
) -> None:
    check = check_gateway(_healthy(status=result))

    assert check.reason == GATEWAY_UNREACHABLE
    assert detail in check.detail


# --- version ----------------------------------------------------------------


def test_the_pinned_version_passes() -> None:
    check = check_version("0.1.2", _healthy())

    assert check.ok and check.value == "0.1.2"


def test_a_prerelease_and_build_version_passes_its_pin() -> None:
    pinned = "0.2.0-rc.1+build.2"

    check = check_version(pinned, _healthy(version=_ok(f"openshell {pinned}\n")))

    assert check.ok and check.value == pinned


@pytest.mark.parametrize(
    ("result", "detail"),
    [
        (_ok("openshell 0.1.3\n"), "openshell 0.1.3, pinned 0.1.2"),
        (_ok("openshell 0.1.20\n"), "openshell 0.1.20, pinned 0.1.2"),
        (_ok("openshell 0.1.2-dev\n"), "openshell 0.1.2-dev, pinned 0.1.2"),
        (_ok("openshell\n"), "printed no version"),
        (CommandResult(127, "", "openshell: not found"), "exited 127"),
    ],
    ids=["newer", "longer", "suffixed", "no-version", "missing"],
)
def test_another_version_is_a_mismatch(result: CommandResult, detail: str) -> None:
    check = check_version("0.1.2", _healthy(version=result))

    assert check.reason == VERSION_MISMATCH
    assert detail in check.detail


# --- telemetry --------------------------------------------------------------


def test_telemetry_false_in_the_gateway_process_passes() -> None:
    runner = _healthy()

    check = check_telemetry(runner)

    assert check.ok
    assert runner.calls == [PGREP_ARGV, _ps()]


@pytest.mark.parametrize("value", ["true", "1", "False", ""])
def test_telemetry_set_to_anything_but_false_is_on(value: str) -> None:
    ps = _ok(_ps_output(f"OPENSHELL_TELEMETRY_ENABLED={value}"))

    check = check_telemetry(_healthy(ps=ps))

    assert check.reason == TELEMETRY_ON
    assert f"OPENSHELL_TELEMETRY_ENABLED={value}" in check.detail


@pytest.mark.parametrize(
    ("overrides", "detail"),
    [
        ({"pgrep": CommandResult(1, "")}, "no gateway process matches"),
        ({"pgrep": CommandResult(127, "", "pgrep: not found")}, "no gateway process"),
        ({"pgrep": _ok("not-a-pid\n")}, "no gateway process"),
        ({"ps": CommandResult(1, PS_HEADER)}, "ps eww -p 6878 exited 1"),
        ({"ps": _ok(_ps_output("HOME=/Users/x"))}, "does not set"),
        # ps shows no environment for another user's process.
        ({"ps": _ok(_ps_output())}, "does not set"),
        (
            {"ps": _ok(_ps_output("XOPENSHELL_TELEMETRY_ENABLED=false"))},
            "does not set",
        ),
    ],
    ids=[
        "no-process",
        "no-pgrep",
        "garbled-pid",
        "ps-fails",
        "variable-missing",
        "no-environment",
        "other-variable",
    ],
)
def test_telemetry_that_cannot_be_read_is_unknown(
    overrides: dict[str, CommandResult], detail: str
) -> None:
    check = check_telemetry(_healthy(**overrides))

    assert check.reason == TELEMETRY_UNKNOWN
    assert detail in check.detail


def test_every_gateway_process_must_have_telemetry_off() -> None:
    runner = _healthy(pgrep=_ok("6878\n7001\n"))
    runner.answers[_ps("7001")] = _ok(
        _ps_output("OPENSHELL_TELEMETRY_ENABLED=true", pid="7001")
    )

    check = check_telemetry(runner)

    assert check.reason == TELEMETRY_ON and "7001" in check.detail


def test_a_process_with_telemetry_on_outranks_one_that_is_unknown() -> None:
    runner = _healthy(pgrep=_ok("6878\n7001\n"), ps=_ok(_ps_output()))
    runner.answers[_ps("7001")] = _ok(
        _ps_output("OPENSHELL_TELEMETRY_ENABLED=true", pid="7001")
    )

    assert check_telemetry(runner).reason == TELEMETRY_ON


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


# --- image ------------------------------------------------------------------


def test_the_recorded_image_returns_its_bare_id(tmp_path: Path) -> None:
    _record(tmp_path)

    check = check_image(_tool(tmp_path), _healthy())

    assert check.ok
    assert check.value == IMAGE_ID


def test_no_record_is_a_missing_image_and_docker_is_not_run(tmp_path: Path) -> None:
    runner = _healthy()

    check = check_image(_tool(tmp_path), runner)

    assert check.reason == IMAGE_MISSING and "no record at" in check.detail
    assert runner.calls == []


def test_a_record_for_another_pin_is_a_missing_image(tmp_path: Path) -> None:
    _record(tmp_path, revision="0" * 40)

    check = check_image(_tool(tmp_path), _healthy())

    assert check.reason == IMAGE_MISSING and "has revision" in check.detail


@pytest.mark.parametrize(
    "image_id", [f"asago-mini-agents-sandbox@{IMAGE_ID}", "e" * 64, "sha256:abc"]
)
def test_a_recorded_id_that_is_not_bare_is_a_missing_image(
    tmp_path: Path, image_id: str
) -> None:
    _record(tmp_path, image_id=image_id)

    check = check_image(_tool(tmp_path), _healthy())

    assert check.reason == IMAGE_MISSING and "not a bare" in check.detail


def test_a_tag_docker_does_not_have_is_a_missing_image(tmp_path: Path) -> None:
    _record(tmp_path)
    absent = CommandResult(1, "", f"Error: No such image: {IMAGE_TAG}")

    check = check_image(_tool(tmp_path), _healthy(inspect=absent))

    assert check.reason == IMAGE_MISSING and "No such image" in check.detail


def test_a_missing_docker_is_a_missing_image(tmp_path: Path) -> None:
    _record(tmp_path)
    runner = _healthy()
    del runner.answers[INSPECT_ARGV]

    check = check_image(_tool(tmp_path), runner)

    assert check.reason == IMAGE_MISSING and "exited 127" in check.detail


@pytest.mark.parametrize("found", ["sha256:" + "f" * 64, ""])
def test_a_tag_on_another_image_is_a_mismatch(tmp_path: Path, found: str) -> None:
    _record(tmp_path)

    check = check_image(_tool(tmp_path), _healthy(inspect=_ok(found + "\n")))

    assert check.reason == IMAGE_MISMATCH
    assert f"recorded {IMAGE_ID}" in check.detail


def test_a_tool_without_an_image_pin_has_a_missing_image(tmp_path: Path) -> None:
    garak = _config(tmp_path).tools["garak"]

    assert check_image(garak, _healthy()).reason == IMAGE_MISSING


# --- the whole preflight ----------------------------------------------------


def test_a_healthy_preflight_passes_every_check_and_gives_the_image_id(
    tmp_path: Path,
) -> None:
    _record(tmp_path)

    preflight = run_preflight(_tool(tmp_path), _healthy())

    assert [c.name for c in preflight.checks] == [
        "gateway",
        "version",
        "telemetry",
        "image",
    ]
    assert preflight.ok and preflight.failures == ()
    assert preflight.image_id == IMAGE_ID


def test_a_failed_check_does_not_stop_the_others(tmp_path: Path) -> None:
    _record(tmp_path)

    preflight = run_preflight(
        _tool(tmp_path), _healthy(status=CommandResult(1, "", "refused"))
    )

    assert [c.reason for c in preflight.checks] == [
        GATEWAY_UNREACHABLE,
        None,
        None,
        None,
    ]
    assert not preflight.ok and preflight.image_id is None


def test_without_any_binary_every_check_fails_with_its_reason(tmp_path: Path) -> None:
    _record(tmp_path)

    preflight = run_preflight(_tool(tmp_path), FakeRunner({}))

    assert [c.reason for c in preflight.checks] == [
        GATEWAY_UNREACHABLE,
        VERSION_MISMATCH,
        TELEMETRY_UNKNOWN,
        IMAGE_MISSING,
    ]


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


# --- doctor -----------------------------------------------------------------


def test_doctor_reports_a_healthy_preflight_as_lines(tmp_path: Path) -> None:
    _record(tmp_path)

    findings = list(check_tool_openshell(_tool(tmp_path), _healthy()))

    assert [f.kind for f in findings] == ["line"] * 4
    assert findings[0] == Finding(
        "line", "tool midojo     openshell gateway   ok  connected"
    )
    assert findings[3].text.endswith(f"ok  {IMAGE_TAG} is {IMAGE_ID}")


def test_doctor_reports_each_failed_check_as_a_warning(tmp_path: Path) -> None:
    _record(tmp_path)
    runner = _healthy(
        status=CommandResult(1, "", "refused"),
        version=_ok("openshell 0.2.0\n"),
        ps=_ok(_ps_output("OPENSHELL_TELEMETRY_ENABLED=true")),
        inspect=_ok("sha256:" + "f" * 64),
    )

    findings = list(check_tool_openshell(_tool(tmp_path), runner))

    warnings = [f.text for f in findings if f.kind == "warning"]
    assert [f.kind for f in findings if f.kind != "line"] == ["warning"] * 4
    for reason, warning in zip(
        (GATEWAY_UNREACHABLE, VERSION_MISMATCH, TELEMETRY_ON, IMAGE_MISMATCH),
        warnings,
        strict=True,
    ):
        assert warning.startswith("tool midojo: openshell preflight ")
        assert reason in warning
    assert "tool midojo     openshell gateway   openshell_gateway_unreachable" in [
        f.text for f in findings
    ]


def test_doctor_only_warns_when_openshell_and_docker_are_absent(
    tmp_path: Path,
) -> None:
    # conftest replaces the default runner with one where every binary is
    # missing; doctor uses it when given none.
    _record(tmp_path)

    findings = list(check_tool_openshell(_tool(tmp_path)))

    assert {f.kind for f in findings} == {"line", "warning"}
    assert len([f for f in findings if f.kind == "warning"]) == 4


def test_doctor_tool_check_never_makes_the_preflight_a_problem(
    tmp_path: Path,
) -> None:
    findings = list(check_tools(_config(tmp_path)))

    # The test config's adapter is absent, a problem of its own.
    assert not [f for f in findings if f.kind == "problem" and "openshell" in f.text]
    assert any("openshell preflight gateway failed" in f.text for f in findings)


def test_doctor_skips_the_preflight_for_a_tool_without_a_version_pin(
    tmp_path: Path,
) -> None:
    runner = _healthy()
    loaded = _config(tmp_path, extra="")

    assert list(check_tool_openshell(loaded.tools["midojo"], runner)) == []
    assert list(check_tool_openshell(loaded.tools["garak"], runner)) == []
    assert runner.calls == []


def test_a_check_result_names_its_failure() -> None:
    assert Check("gateway", None, "connected").ok
    assert not Check("gateway", GATEWAY_UNREACHABLE, "refused").ok
