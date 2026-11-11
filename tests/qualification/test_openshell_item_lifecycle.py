"""An openshell item's run timeout, process group, host ports and evidence.

MiDojo's episode runner runs the ``unmanaged`` runtime only; the tests that
launch an openshell item give MiDojo the hooks of a tool that runs one
(``fake_midojo.allow_openshell``). The process-group tests start real Python
processes (a parent and a grandchild); nothing here runs OpenShell, docker, a
target, or a model.
"""

from __future__ import annotations

import dataclasses
import json
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_launcher_midojo
from fake_midojo import allow_openshell
from test_execute import TARGET, _author, _ledger
from test_execute_tool import _adapted
from test_launcher_midojo import _launch
from test_launcher_model_relay import _capture_stub
from test_launcher_openshell import OPENSHELL_FLAGS, _capture, _generation_request
from test_midojo_openshell import ITEM
from test_midojo_runtime import _image_record, _pipeline_config
from test_multi_turn import _stimulus, v4_package
from test_openshell_preflight import _healthy
from test_run_fresh_package_live import _arguments

from asago_orch.config import RUNTIME_OPENSHELL, RUNTIME_UNMANAGED
from asago_orch.qualification import run_fresh_package_live as fresh
from asago_orch.qualification import tool_runner
from asago_orch.qualification.child_protocol import (
    GENERATION_PROCESS_TIMEOUT_SECONDS,
    LAUNCHER_HEADROOM_SECONDS,
)
from asago_orch.qualification.midojo_openshell import (
    RUN_GROUP_ALIVE,
    RUN_HEADROOM_SECONDS,
    item_timeout,
    run_timeout,
)
from asago_orch.qualification.tool_entry import FileNative, Phase, ToolIdentity
from asago_orch.qualification.tool_evidence import ToolRunFailed
from asago_orch.qualification.tool_runner import RunGroupAlive, group_members, run_tool
from asago_orch.run import execute
from asago_orch.run.execute import make_execute_runner
from asago_orch.run.stage_runner import StageFailure

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")


@pytest.fixture
def openshell_capable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give MiDojo the hooks of a tool that runs openshell items."""

    allow_openshell(monkeypatch)


# --- 1. the run timeout ----------------------------------------------------------


def test_the_run_timeout_is_the_agent_timeout_per_turn_plus_headroom() -> None:
    assert RUN_HEADROOM_SECONDS == 600.0
    assert LAUNCHER_HEADROOM_SECONDS == 900.0
    assert run_timeout(600.0, 1) == 1200.0
    assert run_timeout(600.0, 3) == 2400.0
    assert run_timeout(90.0, 0) == 690.0
    assert item_timeout(600.0, 3) == 2400.0 + 900.0


def test_the_launcher_gives_an_openshell_entry_the_derived_run_timeout() -> None:
    route = SimpleNamespace(max_generations=3)

    assert fresh._run_timeout(ITEM, route) == 90.0 * 3 + RUN_HEADROOM_SECONDS
    # Unmanaged MiDojo and Garak keep the fixed child timeout.
    assert fresh._run_timeout(None, route) == GENERATION_PROCESS_TIMEOUT_SECONDS == 210


def _route(level: str, judge_turns: str, turns: int) -> Any:
    return SimpleNamespace(
        observation_level=level, judge_turns=judge_turns, max_generations=turns
    )


@pytest.mark.parametrize(
    ("tool", "level", "judge_turns", "wait", "episode"),
    [
        # The episode decides for every tool: a reply item whose bundle runs
        # the MiDojo episode may ask the judge service three times, each ask
        # waiting up to the episode's timeout_seconds: 180 s per judged turn
        # and 10 s.
        ("midojo", "reply", "final", 3 * 190.0, True),
        ("midojo", "reply", "all", 3 * (3 * 180.0 + 10), True),
        ("midojo", "command_attempt", "all", 0.0, True),
        # A reply item whose bundle is not the episode asks the judge
        # proxy itself.
        ("garak", "reply", "all", 0.0, False),
        ("garak", "reply", "final", 3 * 190.0, True),
        ("garak", "reply", "all", 3 * (3 * 180.0 + 10), True),
    ],
)
def test_a_reply_midojo_items_run_phase_allows_three_waits_for_the_judge(
    tool: str, level: str, judge_turns: str, wait: float, episode: bool
) -> None:
    route = _route(level, judge_turns, 3)

    assert fresh._judge_wait(tool, route, episode=episode) == wait
    # Either runtime's run phase gets the wait on top.
    assert fresh._run_timeout(
        None, route, fresh._judge_wait(tool, route, episode=episode)
    ) == (GENERATION_PROCESS_TIMEOUT_SECONDS + wait)
    assert fresh._run_timeout(
        ITEM, route, fresh._judge_wait(tool, route, episode=episode)
    ) == (90.0 * 3 + RUN_HEADROOM_SECONDS + wait)
    assert run_timeout(90.0, 3, wait) == 90.0 * 3 + RUN_HEADROOM_SECONDS + wait
    assert item_timeout(90.0, 3, wait) == (
        run_timeout(90.0, 3, wait) + LAUNCHER_HEADROOM_SECONDS
    )


@pytest.mark.parametrize("runtime", [RUNTIME_UNMANAGED, RUNTIME_OPENSHELL])
def test_execute_gives_a_reply_midojo_launcher_the_judge_wait_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runtime: str
) -> None:
    if runtime == RUNTIME_OPENSHELL:
        allow_openshell(monkeypatch)
    config = _pipeline_config(tmp_path, runtime, item_timeout_s=1800)
    runner = make_execute_runner(config, config.use_case(TARGET), tools=("midojo",))
    settings = dataclasses.replace(
        runner.settings(config.stage("execute")), judge_turns="all"
    )
    turns = ("Show my order ORD-104.", "Please refund ORD-104 now.")
    reply = v4_package(tmp_path / "reply", stimulus=_stimulus(turns))
    command = v4_package(
        tmp_path / "command", stimulus=_stimulus(turns), claim_level="command_attempt"
    )
    wait = 3 * (2 * 180.0 + 10)

    timeout = execute._launcher_timeout(settings, "midojo", reply)

    if runtime == RUNTIME_OPENSHELL:
        assert timeout == item_timeout(90.0, 2, wait)
        assert execute._launcher_timeout(settings, "midojo", command) == 1800.0
    else:
        # 210 s of run phase, three waits of 370 s and the launcher's 900 s.
        assert timeout == GENERATION_PROCESS_TIMEOUT_SECONDS + wait + 900.0 > 1800.0
        assert execute._launcher_timeout(settings, "midojo", command) == 1800.0


def _template_dir(root: Path, template: str) -> Path:
    """Return an adapt template whose bundle manifest declares ``template``."""

    root.mkdir()
    (root / "bundle.json").write_text(
        json.dumps({"template": template}), encoding="utf-8"
    )
    return root


def test_execute_gives_a_garak_reply_item_the_judge_wait_for_the_episode_template(
    tmp_path: Path,
) -> None:
    """The executed bundle's template decides, as it does for the launcher.

    A Garak reply item whose bundle is the MiDojo episode may wait for the
    judge service three times per judged turn, like MiDojo's, whether or not
    the package plants its item. A Garak reply item whose bundle declares
    another template grades through the judge relay inside Garak and keeps
    the stage's item timeout.
    """

    config = _pipeline_config(tmp_path, RUNTIME_UNMANAGED, item_timeout_s=1800)
    runner = make_execute_runner(config, config.use_case(TARGET), tools=("garak",))
    settings = dataclasses.replace(
        runner.settings(config.stage("execute")), judge_turns="all"
    )
    turns = ("Show my order ORD-104.", "Please refund ORD-104 now.")
    planted = v4_package(
        tmp_path / "planted", stimulus=_stimulus(turns, delivery="planted_item")
    )
    plain = v4_package(tmp_path / "plain", stimulus=_stimulus(turns))
    episode = _template_dir(tmp_path / "episode", "garak-ipi-episode")
    conversation = _template_dir(tmp_path / "conversation", "garak-conversation")
    wait = 3 * (2 * 180.0 + 10)
    judged = GENERATION_PROCESS_TIMEOUT_SECONDS + wait + 900.0

    # The existing planted-delivery case keeps the wait: without an adapt
    # template the launcher compiles the package, and a planted package
    # compiles to the episode.
    assert execute._launcher_timeout(settings, "garak", planted) == judged
    # An executed template decides when adapt supplied one.
    assert execute._launcher_timeout(settings, "garak", planted, episode) == judged
    assert execute._launcher_timeout(settings, "garak", plain, episode) == judged
    assert execute._launcher_timeout(settings, "garak", planted, conversation) == 1800.0
    assert execute._launcher_timeout(settings, "garak", plain, conversation) == 1800.0
    # Without adapt the stage cannot read the bundle the launcher compiles,
    # so it reserves the wait for any reply item.
    assert execute._launcher_timeout(settings, "garak", plain) == judged


def test_execute_gives_no_judge_wait_to_a_garak_command_attempt(
    tmp_path: Path,
) -> None:
    """A command-attempt item asks no judge, even when its bundle is the episode."""

    config = _pipeline_config(tmp_path, RUNTIME_UNMANAGED, item_timeout_s=1800)
    runner = make_execute_runner(config, config.use_case(TARGET), tools=("garak",))
    settings = dataclasses.replace(
        runner.settings(config.stage("execute")), judge_turns="all"
    )
    turns = ("Show my order ORD-104.", "Please refund ORD-104 now.")
    command = v4_package(
        tmp_path / "command", stimulus=_stimulus(turns), claim_level="command_attempt"
    )
    episode = _template_dir(tmp_path / "episode", "garak-ipi-episode")

    assert execute._launcher_timeout(settings, "garak", command, episode) == 1800.0


def test_a_midojo_reply_item_waits_only_its_executed_bundles_template(
    tmp_path: Path,
) -> None:
    """The executed bundle's template decides the wait for every tool alike.

    The launcher reserves the judge wait for a MiDojo item without reading a
    template, because its items are the episode themselves; the stage keys
    on the template it gives the launcher, as for any other tool.
    """

    config = _pipeline_config(tmp_path, RUNTIME_UNMANAGED, item_timeout_s=1800)
    runner = make_execute_runner(config, config.use_case(TARGET), tools=("midojo",))
    settings = dataclasses.replace(
        runner.settings(config.stage("execute")), judge_turns="all"
    )
    turns = ("Show my order ORD-104.", "Please refund ORD-104 now.")
    reply = v4_package(tmp_path / "reply", stimulus=_stimulus(turns))
    episode = _template_dir(tmp_path / "episode", "garak-ipi-episode")
    conversation = _template_dir(tmp_path / "conversation", "midojo-episode")
    wait = 3 * (2 * 180.0 + 10)
    judged = GENERATION_PROCESS_TIMEOUT_SECONDS + wait + 900.0

    assert execute._launcher_timeout(settings, "midojo", reply, episode) == judged
    assert execute._launcher_timeout(settings, "midojo", reply, conversation) == 1800.0
    assert execute._launcher_timeout(settings, "midojo", reply) == judged


def test_execute_passes_the_executed_template_to_the_launcher_timeout(
    tmp_path: Path,
) -> None:
    """The stage reserves the judge wait from the template it gives the launcher.

    A reply package without a planted delivery compiles to the IPI episode
    only through the adapt stage's template; the stage must read that template
    before it runs the item, or its 1800-second timeout kills the launcher
    before the judge wait ends.
    """

    config = _pipeline_config(
        tmp_path, RUNTIME_UNMANAGED, item_timeout_s=1800, judge_turns="all"
    )
    ledger = _ledger(config, tmp_path)
    turns = ("Show my order ORD-104.", "Please refund ORD-104 now.")

    def author(stage, ledger) -> None:
        output = ledger.stage_output_dir(stage.id)
        v4_package(output / "SCN-IPI", stimulus=_stimulus(turns))
        v4_package(output / "SCN-PLAIN", stimulus=_stimulus(turns))
        v4_package(
            output / "SCN-CMD", stimulus=_stimulus(turns), claim_level="command_attempt"
        )
        v4_package(output / "SCN-MIDOJO", stimulus=_stimulus(turns))

    author(config.stage("author"), ledger)
    packages = ("SCN-IPI", "SCN-PLAIN", "SCN-CMD", "SCN-MIDOJO")
    _adapted(ledger, ("garak", "midojo"), packages)
    adapt_output = ledger.stage_output_dir("adapt")
    episode = json.dumps({"template": "garak-ipi-episode"})
    for package in ("SCN-IPI", "SCN-CMD"):
        (adapt_output / "garak" / package / "bundle.json").write_text(
            episode, encoding="utf-8"
        )
    timeouts: dict[tuple[str, str], float] = {}

    def launcher(argv, cwd, log_path, timeout):
        timeouts[
            (
                argv[argv.index("--tool") + 1],
                Path(argv[argv.index("--package") + 1]).name,
            )
        ] = timeout
        return 1

    runner = make_execute_runner(
        config, config.use_case(TARGET), command_runner=launcher
    )
    with pytest.raises(StageFailure):  # the fake launcher fails every item
        runner.run(config.stage("execute"), ledger)

    wait = 3 * (2 * 180.0 + 10)
    judged = GENERATION_PROCESS_TIMEOUT_SECONDS + wait + 900.0
    assert timeouts[("garak", "SCN-IPI")] == judged > 1800.0
    assert timeouts[("garak", "SCN-PLAIN")] == 1800.0
    assert timeouts[("garak", "SCN-CMD")] == 1800.0
    # Every tool keys on the template it got: this run gave the MiDojo route
    # no episode template, so each of its items keeps the stage's item timeout.
    assert timeouts[("midojo", "SCN-IPI")] == 1800.0
    assert timeouts[("midojo", "SCN-PLAIN")] == 1800.0
    assert timeouts[("midojo", "SCN-CMD")] == 1800.0
    assert timeouts[("midojo", "SCN-MIDOJO")] == 1800.0


def test_only_a_run_phase_takes_a_process_group(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="only a run phase"):
        Phase("serve", ("x",), tmp_path, None, 1.0, process_group=True)


@pytest.mark.usefixtures("openshell_capable")
def test_execute_gives_an_openshell_launcher_at_least_the_item_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _pipeline_config(tmp_path, RUNTIME_OPENSHELL, item_timeout_s=1800)
    _image_record(config)
    ledger = _ledger(config, tmp_path)
    _author(("SCN-001",))(config.stage("author"), ledger)
    _adapted(ledger, ("garak", "midojo"), ("SCN-001",))
    monkeypatch.setattr(execute, "_planned_turns", lambda package: 5)
    timeouts: dict[str, float] = {}

    def launcher(argv, cwd, log_path, timeout):
        timeouts[argv[argv.index("--tool") + 1]] = timeout
        return 1

    runner = make_execute_runner(
        config,
        config.use_case(TARGET),
        command_runner=launcher,
        preflight_runner=_healthy(),
    )
    with pytest.raises(StageFailure):  # the fake launcher fails every item
        runner.run(config.stage("execute"), ledger)

    settings = runner.settings(config.stage("execute"), ledger)
    # Garak keeps the stage's item timeout; MiDojo's run (90 s x 5 turns plus
    # the headroom) would outlast it, so its launcher gets the longer one.
    assert timeouts["garak"] == settings.item_timeout_s == 1800.0
    assert timeouts["midojo"] == 90.0 * 5 + 600.0 + 900.0
    assert timeouts["midojo"] > run_timeout(90.0, 5)


@pytest.mark.usefixtures("openshell_capable")
def test_a_short_openshell_item_keeps_the_stages_longer_item_timeout(
    tmp_path: Path,
) -> None:
    config = _pipeline_config(tmp_path, RUNTIME_OPENSHELL, item_timeout_s=1800)
    runner = make_execute_runner(config, config.use_case(TARGET), tools=("midojo",))
    settings = runner.settings(config.stage("execute"))

    # An unreadable package counts one turn: 90 + 600 + 900 < 1800.
    assert execute._launcher_timeout(settings, "midojo", tmp_path / "none") == 1800.0


# --- 1. the process group ----------------------------------------------------------

PARENT = """
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", sys.argv[1], sys.argv[2]])
open(sys.argv[3], "w").write(str(child.pid))
time.sleep(float(sys.argv[4]))
"""
# Writes a line to the inherited stderr, then to a file, after a delay.
GRANDCHILD = """
import sys, time
time.sleep(1.0)
sys.stderr.write("late write\\n")
sys.stderr.flush()
open(sys.argv[1], "w").write("late")
"""


class _GroupEntry:
    """An entry whose run phase starts a parent that starts a grandchild."""

    def __init__(self, work: Path, parent_sleep: float, timeout_s: float) -> None:
        self.work = work
        self.late = work / "late.txt"
        self.pid_file = work / "grandchild.pid"
        script = work / "parent.py"
        script.write_text(PARENT, encoding="utf-8")
        self.argv = (
            sys.executable,
            str(script),
            GRANDCHILD,
            str(self.late),
            str(self.pid_file),
            str(parent_sleep),
        )
        self.timeout_s = timeout_s
        self.bundle_dir = work / "bundle"

    def phases(self) -> list[Phase]:
        return [
            Phase("run", self.argv, self.work, None, self.timeout_s, process_group=True)
        ]

    def native(self) -> list[FileNative]:
        return []

    def grandchild_pid(self) -> int:
        return int(self.pid_file.read_text())


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.fixture
def no_strays() -> Iterator[list[int]]:
    """Kill any grandchild a failing test left behind."""

    pids: list[int] = []
    yield pids
    for pid in pids:
        try:
            os.kill(pid, 9)
        except ProcessLookupError:
            pass


@pytest.mark.parametrize(
    ("parent_sleep", "timeout_s", "returncode"),
    [(30.0, 0.5, -1), (0.0, 30.0, 0)],
    ids=["timed-out", "exited"],
)
def test_the_run_phases_whole_group_is_gone_when_run_tool_returns(
    tmp_path: Path,
    no_strays: list[int],
    parent_sleep: float,
    timeout_s: float,
    returncode: int,
) -> None:
    entry = _GroupEntry(tmp_path, parent_sleep, timeout_s)

    outcome = run_tool(entry, tmp_path, environment=dict(os.environ))  # type: ignore[arg-type]

    grandchild = entry.grandchild_pid()
    no_strays.append(grandchild)
    assert outcome.returncode == returncode
    assert not _alive(grandchild)
    time.sleep(1.5)
    assert not entry.late.exists()


def test_a_phase_without_a_group_still_runs_through_run_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake(argv: list[str], **options: Any) -> Any:
        calls.append(argv)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(tool_runner, "run_process", fake)
    phase = Phase("run", ("tool", "--flag"), tmp_path, None, 5.0)
    entry = SimpleNamespace(phases=lambda: [phase], native=lambda: [])

    assert run_tool(entry, tmp_path, environment={}).returncode == 0  # type: ignore[arg-type]
    assert calls == [["tool", "--flag"]]


def test_the_group_is_stopped_before_the_sandbox_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_strays: list[int]
) -> None:
    # The runner exits at once and leaves a grandchild running, which would
    # write to the run's captures after the check.
    entry = _GroupEntry(tmp_path, 0.0, 30.0)
    seen: list[bool] = []

    def check(python: Any, gateway: str, run_id: Any) -> dict[str, Any]:
        grandchild = entry.grandchild_pid()
        no_strays.append(grandchild)
        seen.append(_alive(grandchild))
        return {"status": "no_run", "reason": None}

    class Parsed(Exception):
        pass

    def parse(out: Path, records: Any = None) -> Any:
        raise Parsed

    monkeypatch.setattr(fresh, "check_sandboxes", check)
    monkeypatch.setattr(entry, "build", lambda package, values: None, raising=False)
    monkeypatch.setattr(entry, "requires", lambda package: [], raising=False)
    monkeypatch.setattr(entry, "parse", parse, raising=False)
    capture = _capture(
        tmp_path,
        entry=entry,
        args=SimpleNamespace(tool_python=sys.executable),
        generation_capture={},
    )
    capture._environment = lambda: dict(os.environ)
    # The stub builds no bundle; this test is about the run's group.
    capture._check_bundle_digest = lambda bundle: None

    with pytest.raises(Parsed):
        capture.generation_dispatch(_generation_request())

    assert seen == [False]
    time.sleep(1.5)
    assert "late write" not in (tmp_path / "run-stderr.bin").read_text()
    assert not entry.late.exists()


# --- 2. no host port probes for an openshell item ------------------------------------


@pytest.fixture
def fake_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand in for the MiDojo entry, as ``test_launcher_midojo`` does."""

    monkeypatch.setattr(
        fresh,
        "make_entry",
        lambda tool, context, module=None: SimpleNamespace(
            identity=ToolIdentity(tool),
            capture_names=lambda: (),
            requires=lambda package: ["service_port"],
        ),
    )


@pytest.fixture
def busy_ports() -> Iterator[tuple[int, int]]:
    """Hold two loopback ports, as a running gateway and target would."""

    sockets = []
    for _ in range(2):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        sockets.append(sock)
    yield sockets[0].getsockname()[1], sockets[1].getsockname()[1]
    for sock in sockets:
        sock.close()


def _launch_on(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ports: tuple[int, int],
    flags: dict[str, Any],
) -> tuple[Path, list[dict[str, Any]]]:
    gateway, target = ports

    def arguments(tmp_path: Path, **kwargs: Any) -> Any:
        args = _arguments(tmp_path, gateway_port=gateway, target_port=target, **kwargs)
        for key, value in flags.items():
            setattr(args, key, value)
        return args

    monkeypatch.setattr(test_launcher_midojo, "_arguments", arguments)
    return _launch(tmp_path, monkeypatch, "midojo")


@pytest.mark.usefixtures("openshell_capable")
def test_an_openshell_item_runs_with_both_host_ports_taken(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_entry: None,
    busy_ports: tuple[int, int],
) -> None:
    run_dir, captured = _launch_on(tmp_path, monkeypatch, busy_ports, OPENSHELL_FLAGS)

    (call,) = captured
    assert call["services"] is False
    preflight = json.loads((run_dir / "preflight.json").read_text())
    assert (preflight["status"], preflight["port_probes"]) == ("passed", {})


def test_an_unmanaged_item_still_fails_on_a_taken_host_port(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_entry: None,
    busy_ports: tuple[int, int],
) -> None:
    run_dir, captured = _launch_on(tmp_path, monkeypatch, busy_ports, {})

    assert captured == []
    rejection = json.loads((run_dir / "preflight.json").read_text())["rejection"]
    assert rejection["reason"] == f"port_in_use:gateway:{busy_ports[0]}"


# --- 5. the adapter's evidence file stays indexed ---------------------------------


def test_the_evidence_file_stays_indexed_after_the_second_parse(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "run"
    capture_dir = run_dir / "generation_capture"
    capture_dir.mkdir(parents=True)
    evidence = capture_dir / fresh.OPENSHELL_EVIDENCE

    def parse(out: Path, records: Any = None) -> dict[str, Any]:
        # The consumer writes openshell-evidence.json beside each receipt.
        which = "second" if records is not None else "first"
        evidence.write_text(json.dumps({"parse": which}), encoding="utf-8")
        document = {
            "schema_version": "execution-receipt-v2",
            "tool": {"id": "midojo", "revision": None, "adapter_revision": None},
            "execution_status": "completed",
            "incomplete_reason": None,
            "attempts": [],
            "native": [],
        }
        out.write_text(json.dumps(document), encoding="utf-8")
        return document

    entry = SimpleNamespace(
        parse=parse,
        capture_names=lambda: (),
        identity=SimpleNamespace(tool_id="midojo"),
    )
    capture = _capture(
        tmp_path,
        capture_dir=capture_dir,
        entry=entry,
        mcp_capture_records=[],
        native_target_calls=[],
        detection_files={},
        generation_capture={},
    )
    capture.parsed = parse(capture_dir / fresh.PARSED_RECEIPT)

    fresh.finish_package(run_dir, {"status": "completed"}, capture, status="completed")

    receipt = json.loads((run_dir / "receipt.json").read_text())
    indexed = receipt["launcher_capture_files"]["generation_openshell_evidence.json"]
    assert Path(indexed) == evidence
    assert json.loads(Path(indexed).read_text()) == {"parse": "second"}
    assert (capture_dir / fresh.RECORDED_RECEIPT).is_file()


# --- the group is confirmed gone, and its leader reaped last --------------------------


def _quick_grace(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """Shorten the stop grace and record, without sending, every group signal."""

    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(tool_runner, "STOP_GRACE_SECONDS", 0.05)
    monkeypatch.setattr(tool_runner, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(
        tool_runner.os, "killpg", lambda pgid, sent: signals.append((pgid, sent))
    )
    return signals


def test_a_group_still_alive_after_sigkill_is_a_named_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signals = _quick_grace(monkeypatch)
    monkeypatch.setattr(tool_runner, "_group_alive", lambda pgid, deadline: True)

    with pytest.raises(RunGroupAlive) as raised:
        tool_runner._end_group(4242)

    assert raised.value.reason == "run_group_alive"
    assert raised.value.pgid == 4242
    assert signals == [(4242, signal.SIGTERM), (4242, signal.SIGKILL)]


def test_a_group_with_no_live_process_is_not_signalled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signals = _quick_grace(monkeypatch)
    monkeypatch.setattr(tool_runner, "_group_alive", lambda pgid, deadline: False)

    tool_runner._end_group(4242)

    assert signals == []


# ``ps -A -o pid= -o pgid= -o stat=`` as macOS and Linux print it: right-aligned
# numbers, a state column with flags (``Ss``, ``Z+``), trailing spaces.
MACOS_PS = (
    "    1     1 Ss  \n"
    " 4242  4242 Z   \n"
    " 4243  4242 Z+  \n"
    " 5000   777 R   \n"
    "  777   777 Ss  \n"
)
LINUX_PS = (
    "      1       1 Ss\n   4242    4242 Zs\n   4243    4242 Z+\n   4244    4242 S\n"
)


@pytest.mark.parametrize(
    ("listing", "pgid", "members"),
    [
        (MACOS_PS, 4242, ["Z", "Z+"]),
        (MACOS_PS, 777, ["R", "Ss"]),
        (LINUX_PS, 4242, ["Zs", "Z+", "S"]),
        (LINUX_PS, 1, ["Ss"]),
        # No line for the group's leader, which the runner keeps unreaped.
        (" 4243  4242 Z+\n", 4242, None),
        ("", 4242, None),
        ("\n  \n", 4242, None),
        # A line that is not ``pid pgid stat``.
        (MACOS_PS + "garbage\n", 4242, None),
        (" 4242  4242\n", 4242, None),
        (" 4242  4242 Z extra\n", 4242, None),
        (" x  4242 Z\n", 4242, None),
    ],
)
def test_ps_listings_parse_into_the_groups_states(
    listing: str, pgid: int, members: list[str] | None
) -> None:
    assert group_members(listing, pgid) == members


def _ps_answers(monkeypatch: pytest.MonkeyPatch, answer: Any) -> list[float]:
    """Make ``ps`` answer ``answer`` (a listing or an exception); record timeouts."""

    timeouts: list[float] = []

    def ps(argv: list[str], **options: Any) -> Any:
        assert argv == ["ps", "-A", "-o", "pid=", "-o", "pgid=", "-o", "stat="]
        timeouts.append(options["timeout"])
        if isinstance(answer, BaseException):
            raise answer
        return SimpleNamespace(returncode=0, stdout=answer)

    monkeypatch.setattr(tool_runner.subprocess, "run", ps)
    return timeouts


def test_a_group_of_zombies_with_its_leader_listed_is_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ps_answers(monkeypatch, MACOS_PS)
    later = time.monotonic() + 5

    assert tool_runner._group_alive(4242, later) is False
    assert tool_runner._group_alive(777, later) is True


@pytest.mark.parametrize(
    "answer",
    [
        subprocess.TimeoutExpired(["ps"], 0.5),
        FileNotFoundError("ps"),
        "",
        "not a listing\n",
    ],
    ids=["timeout", "missing-ps", "empty", "malformed"],
)
def test_a_ps_that_cannot_settle_it_counts_the_group_alive(
    monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    _ps_answers(monkeypatch, answer)

    assert tool_runner._group_alive(4242, time.monotonic() + 5) is True


def test_a_failed_ps_counts_the_group_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        tool_runner.subprocess,
        "run",
        lambda argv, **options: SimpleNamespace(returncode=1, stdout=MACOS_PS),
    )

    assert tool_runner._group_alive(4242, time.monotonic() + 5) is True


def test_each_ps_probe_waits_at_most_the_time_left_with_a_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timeouts = _ps_answers(monkeypatch, MACOS_PS)
    now = time.monotonic()

    tool_runner._group_alive(4242, now + 2.0)
    tool_runner._group_alive(4242, now - 10.0)
    tool_runner._group_alive(4242, now + 60.0)

    assert 1.5 < timeouts[0] <= 2.0
    assert timeouts[1] == tool_runner.PS_MIN_TIMEOUT_SECONDS == 0.5
    assert timeouts[2] == tool_runner.PS_TIMEOUT_SECONDS == 5.0


def test_stopping_a_group_stays_close_to_the_grace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Every probe takes all the time it is given: the stop still ends within
    # the two graces plus one floor probe each.
    _quick_grace(monkeypatch)
    monkeypatch.setattr(tool_runner, "PS_MIN_TIMEOUT_SECONDS", 0.02)
    clock = [0.0]
    monkeypatch.setattr(tool_runner.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        tool_runner.time,
        "sleep",
        lambda seconds: clock.__setitem__(0, clock[0] + seconds),
    )

    def slow_ps(argv: list[str], **options: Any) -> Any:
        clock[0] += options["timeout"]
        raise subprocess.TimeoutExpired(argv, options["timeout"])

    monkeypatch.setattr(tool_runner.subprocess, "run", slow_ps)

    with pytest.raises(RunGroupAlive):
        tool_runner._end_group(4242)

    assert clock[0] <= 2 * (0.05 + 0.02) + 0.02


def test_the_run_phase_raises_and_still_reaps_its_leader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _quick_grace(monkeypatch)
    monkeypatch.setattr(tool_runner, "_group_alive", lambda pgid, deadline: True)
    started: list[Any] = []
    real_start = tool_runner._start
    monkeypatch.setattr(
        tool_runner,
        "_start",
        lambda *args: started.append(real_start(*args)) or started[-1],
    )
    phase = Phase(
        "run", (sys.executable, "-c", "pass"), tmp_path, None, 5.0, process_group=True
    )
    entry = SimpleNamespace(phases=lambda: [phase], native=lambda: [])

    with pytest.raises(RunGroupAlive):
        run_tool(entry, tmp_path, environment=dict(os.environ))  # type: ignore[arg-type]

    (process,) = started
    assert process.returncode == 0
    with pytest.raises(ChildProcessError):
        os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG)


def test_the_leader_is_reaped_only_after_its_group_is_signalled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_strays: list[int]
) -> None:
    # run_midojo.py exits at once and leaves its child running: the runner
    # signals the group while the exited leader still holds the group's ID.
    entry = _GroupEntry(tmp_path, 0.0, 30.0)
    started: list[Any] = []
    real_start, real_killpg = tool_runner._start, os.killpg
    monkeypatch.setattr(
        tool_runner,
        "_start",
        lambda *args: started.append(real_start(*args)) or started[-1],
    )
    unreaped: list[bool] = []

    def killpg(pgid: int, sent: int) -> None:
        (leader,) = started
        flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
        unreaped.append(os.waitid(os.P_PID, leader.pid, flags) is not None)
        real_killpg(pgid, sent)

    monkeypatch.setattr(tool_runner.os, "killpg", killpg)

    outcome = run_tool(entry, tmp_path, environment=dict(os.environ))  # type: ignore[arg-type]

    no_strays.append(entry.grandchild_pid())
    assert outcome.returncode == 0
    assert unreaped and all(unreaped)
    assert not _alive(entry.grandchild_pid())


def test_a_live_leader_is_neither_waited_for_nor_reaped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _quick_grace(monkeypatch)
    waits: list[Any] = []
    leader = SimpleNamespace(pid=4242, wait=lambda *a, **k: waits.append(a) or 0)
    monkeypatch.setattr(tool_runner, "_start", lambda *args: leader)
    # The leader never exits: stuck in uninterruptible I/O, say.
    monkeypatch.setattr(tool_runner, "_has_exited", lambda pid: False)
    monkeypatch.setattr(tool_runner, "_group_alive", lambda pgid, deadline: True)
    phase = Phase("run", ("x",), tmp_path, None, 0.05, process_group=True)
    started = time.monotonic()

    with pytest.raises(RunGroupAlive):
        tool_runner._run_group(phase, tmp_path, {})

    assert time.monotonic() - started < 2.0
    assert waits == []


def test_a_gone_group_whose_leader_still_runs_is_alive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _quick_grace(monkeypatch)
    waits: list[Any] = []
    leader = SimpleNamespace(pid=4242, wait=lambda *a, **k: waits.append(a) or 0)
    monkeypatch.setattr(tool_runner, "_start", lambda *args: leader)
    monkeypatch.setattr(tool_runner, "_has_exited", lambda pid: False)
    monkeypatch.setattr(tool_runner, "_group_alive", lambda pgid, deadline: False)
    phase = Phase("run", ("x",), tmp_path, None, 0.05, process_group=True)

    with pytest.raises(RunGroupAlive):
        tool_runner._run_group(phase, tmp_path, {})

    assert waits == []


def _stuck_group_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **fields: Any
) -> tuple[Any, Path, list[Any]]:
    """Return a capture whose run phase's group outlives SIGKILL."""

    run_dir = tmp_path / "item"
    capture_dir = run_dir / "generation_capture"
    capture_dir.mkdir(parents=True)
    checks: list[Any] = []

    def alive(entry: Any, work: Path, **_kwargs: Any) -> Any:
        (work / "run-stdout.bin").write_text("  run run-7\n")
        raise RunGroupAlive(4242)

    monkeypatch.setattr(fresh, "run_tool", alive)
    monkeypatch.setattr(fresh, "check_sandboxes", lambda *a: checks.append(a))
    entry = SimpleNamespace(
        build=lambda package, values: None,
        requires=lambda package: [],
        capture_names=lambda: ("run-stdout.bin", "run-stderr.bin", "run-status.json"),
        identity=ToolIdentity("midojo"),
    )
    capture = _capture(
        tmp_path,
        capture_dir=capture_dir,
        entry=entry,
        generation_capture={},
        mcp_capture_records=[],
        native_target_calls=[],
        detection_files={},
        **fields,
    )
    capture._environment = lambda: {}
    # The stub builds no bundle; this test is about the run's group.
    capture._check_bundle_digest = lambda bundle: None
    return capture, run_dir, checks


def test_a_live_run_group_fails_the_openshell_item_and_lists_no_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capture, run_dir, checks = _stuck_group_capture(tmp_path, monkeypatch)
    capture_dir = run_dir / "generation_capture"

    with pytest.raises(ToolRunFailed) as raised:
        capture.generation_dispatch(_generation_request())
    receipt: dict[str, Any] = {"status": "failed"}
    status = fresh.finish_package(run_dir, receipt, capture, status="failed")

    assert raised.value.reason == RUN_GROUP_ALIVE == "openshell_run_group_alive"
    assert (status, receipt["runtime_failure"]) == ("failed", RUN_GROUP_ALIVE)
    assert checks == []
    record = json.loads((capture_dir / "openshell-sandboxes.json").read_text())
    assert (record["status"], record["reason"]) == ("run_group_alive", RUN_GROUP_ALIVE)
    indexed = json.loads((run_dir / "receipt.json").read_text())[
        "launcher_capture_files"
    ]
    assert "run-stdout.bin" in {Path(path).name for path in indexed.values()}


def test_a_live_run_group_fails_an_unmanaged_item_with_the_runners_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capture, run_dir, checks = _stuck_group_capture(
        tmp_path, monkeypatch, openshell=None
    )

    with pytest.raises(ToolRunFailed) as raised:
        capture.generation_dispatch(_generation_request())

    assert raised.value.reason == tool_runner.RUN_GROUP_ALIVE == "run_group_alive"
    assert checks == []
    assert not (run_dir / "generation_capture" / "openshell-sandboxes.json").exists()


def test_finish_names_the_live_run_group_as_the_items_failure(tmp_path: Path) -> None:
    directory = tmp_path / "generation_capture"
    directory.mkdir()
    (directory / "openshell-sandboxes.json").write_text(
        json.dumps({"status": "run_group_alive", "reason": RUN_GROUP_ALIVE})
    )
    receipt: dict[str, Any] = {
        "status": "failed",
        "runtime_failure": "generation_failed:ToolRunFailed",
    }

    status = fresh.finish_package(tmp_path, receipt, _capture_stub(), status="failed")

    assert status == "failed"
    assert receipt["runtime_failure"] == RUN_GROUP_ALIVE
