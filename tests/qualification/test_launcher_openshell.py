"""The launcher's hosting of an openshell item.

A MiDojo openshell item sandboxes the agent alone: the launcher refuses it
as a capability gap when the target's runtime block cannot make MiDojo's
OpenShell runtime, and otherwise starts the target, the gateway and the MCP
proxy on the host as for an unmanaged item. An item whose tool runs the
target itself in the sandbox starts none of them: the tests that run that
hosting give MiDojo the hooks of such a tool
(``fake_midojo.allow_openshell``). The live dispatch, the tool's phases, and
the OpenShell listing are fakes; no test runs OpenShell, docker, a target,
or a model.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_launcher_midojo
from fake_midojo import allow_openshell
from test_launcher_midojo import _launch
from test_launcher_model_relay import _capture_stub
from test_midojo_openshell import (
    IMAGE_ID,
    ITEM,
    OPENSHELL_REQUIRES,
    RELAY,
    TOKEN,
)
from test_run_fresh_package_live import _arguments, _argv
from test_shipped_openshell_blocks import MINI_AGENTS_TARGETS

from asago_orch.qualification import run_fresh_package_live as fresh
from asago_orch.qualification import tool_entry
from asago_orch.qualification.boundary.gateway_accounting import (
    ServedCount,
    write_gateway_accounting,
)
from asago_orch.qualification.boundary.services import BoundaryEndpoints
from asago_orch.qualification.midojo_openshell import (
    RUN_HEADROOM_SECONDS,
    SANDBOX_CHECK,
    SANDBOX_LEFT,
    SANDBOX_TELEMETRY,
)
from asago_orch.qualification.tool_entry import ToolIdentity
from asago_orch.qualification.tool_evidence import ToolRunFailed
from asago_orch.qualification.tool_runner import ToolRun
from asago_orch.run.execution_receipt import EXECUTION_RECEIPT_FILENAME

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")

OPENSHELL_FLAGS = {
    "tool_runtime": "openshell",
    "openshell_gateway": "lab",
    "openshell_agent_timeout": 90.0,
    "openshell_image_id": IMAGE_ID,
}


# --- the item's settings ----------------------------------------------------------


def _request(tool: str = "midojo") -> Any:
    return SimpleNamespace(tool=tool, entry_module=None)


@pytest.fixture
def openshell_capable(monkeypatch: pytest.MonkeyPatch) -> None:
    allow_openshell(monkeypatch)


@pytest.fixture
def blockless(monkeypatch: pytest.MonkeyPatch) -> None:
    """Strip the configured targets' runtime block, as a target without one has."""

    configured = fresh.configured_target
    monkeypatch.setattr(
        fresh,
        "configured_target",
        lambda target, config=None: dataclasses.replace(
            configured(target, config), runtime={}
        ),
    )


@pytest.mark.usefixtures("blockless")
def test_a_midojo_item_of_a_target_without_a_runtime_block_is_a_capability_gap() -> (
    None
):
    args = SimpleNamespace(**OPENSHELL_FLAGS, target="klarna", config=None)

    with pytest.raises(
        fresh.CapabilityGap, match="'klarna' cannot make one: the target has no"
    ) as gap:
        fresh._openshell_item(args, _request())

    assert str(gap.value).startswith("capability_gap:")


def test_a_midojo_item_of_a_target_with_a_runtime_block_hosts_the_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    targets: list[Any] = []
    monkeypatch.setattr(
        fresh, "configured_target", lambda target, config: targets.append(target)
    )
    monkeypatch.setitem(
        tool_entry._ADAPT,
        "midojo",
        dataclasses.replace(
            tool_entry.adapt_hooks("midojo"), runtime_gap=lambda runtime, target: None
        ),
    )
    args = SimpleNamespace(**OPENSHELL_FLAGS, target="klarna", config=None)

    item = fresh._openshell_item(args, _request())

    assert targets == ["klarna"]
    assert item is not None and item.hosts_target is True
    assert (item.gateway, item.image_id) == ("lab", IMAGE_ID)


@pytest.mark.parametrize("target", MINI_AGENTS_TARGETS)
def test_a_mini_agents_targets_openshell_item_is_admitted(target: str) -> None:
    """The shipped block makes the runtime: MiDojo's own hooks admit the item."""

    args = SimpleNamespace(**OPENSHELL_FLAGS, target=target, config=None)

    item = fresh._openshell_item(args, _request())

    assert item is not None and item.hosts_target is True
    assert (item.gateway, item.image_id) == ("lab", IMAGE_ID)


@pytest.mark.usefixtures("blockless")
def test_the_launcher_records_a_midojo_openshell_item_as_a_capability_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_entry: None
) -> None:
    run_dir, captured = _launch_openshell(tmp_path, monkeypatch)

    # Nothing started: the item was refused before its preflight.
    assert captured == []
    preflight = json.loads((run_dir / "preflight.json").read_text())
    assert preflight["status"] == "rejected"
    assert preflight["rejection"]["kind"] == "capability_gap"
    assert "no runtime.openshell block" in preflight["rejection"]["reason"]


def test_an_unmanaged_item_has_no_openshell_settings() -> None:
    args = SimpleNamespace(tool_runtime="unmanaged")

    assert fresh._openshell_item(args, _request()) is None


@pytest.mark.usefixtures("openshell_capable")
def test_an_openshell_item_takes_its_settings_and_a_fresh_token() -> None:
    args = SimpleNamespace(**OPENSHELL_FLAGS)

    first = fresh._openshell_item(args, _request())
    second = fresh._openshell_item(args, _request())

    assert first is not None and second is not None
    assert (first.gateway, first.agent_timeout_s, first.image_id) == (
        "lab",
        90.0,
        IMAGE_ID,
    )
    assert first.control_token and first.control_token != second.control_token


def test_a_tool_without_an_openshell_runtime_is_refused() -> None:
    with pytest.raises(ValueError, match="garak has no openshell runtime"):
        fresh._openshell_item(SimpleNamespace(**OPENSHELL_FLAGS), _request("garak"))


@pytest.mark.usefixtures("openshell_capable")
@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"openshell_gateway": None}, "needs --openshell-gateway"),
        ({"openshell_agent_timeout": None}, "needs --openshell-gateway"),
        ({"openshell_image_id": None}, "needs --openshell-gateway"),
        ({"openshell_image_id": "asago:728b731"}, "bare sha256"),
        ({"openshell_image_id": "asago@" + IMAGE_ID}, "bare sha256"),
    ],
)
def test_missing_or_malformed_settings_are_refused(
    override: dict[str, Any], message: str
) -> None:
    args = SimpleNamespace(**{**OPENSHELL_FLAGS, **override})

    with pytest.raises(ValueError, match=message):
        fresh._openshell_item(args, _request())


def test_the_launcher_takes_the_runtime_flags(tmp_path: Path) -> None:
    base = _argv(tmp_path, package=tmp_path)
    parser = fresh._arguments()

    assert parser.parse_args(base).tool_runtime == "unmanaged"
    args = parser.parse_args(
        [
            *base,
            *("--tool-runtime", "openshell", "--openshell-gateway", "lab"),
            *("--openshell-agent-timeout", "90", "--openshell-image-id", IMAGE_ID),
        ]
    )
    assert (args.tool_runtime, args.openshell_agent_timeout) == ("openshell", 90.0)
    for bad in ("0", "-1", "nan", "inf", "x"):
        with pytest.raises(SystemExit):
            parser.parse_args([*base, "--openshell-agent-timeout", bad])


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


# --- which services start -----------------------------------------------------------


class _Spy:
    """Record what ``_run`` hands to the boundary services and the capture."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.boundary: list[dict[str, Any]] = []
        self.capture: list[dict[str, Any]] = []
        self.served: Any = None
        spy = self
        real_boundary, real_capture = fresh.BoundaryServices, fresh._LiveRunCapture

        class Boundary(real_boundary):  # type: ignore[valid-type, misc]
            def __init__(self, **kwargs: Any) -> None:
                spy.boundary.append(kwargs)
                super().__init__(**kwargs)

            def __exit__(self, *exc: Any) -> None:
                spy.served = self.served_request_count
                super().__exit__(*exc)

        class Capture(real_capture):  # type: ignore[valid-type, misc]
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                spy.capture.append(kwargs)
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(fresh, "BoundaryServices", Boundary)
        monkeypatch.setattr(fresh, "_LiveRunCapture", Capture)


def _launch_openshell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Launch a MiDojo item as ``_launch`` does, with the openshell flags."""

    def arguments(tmp_path: Path, **kwargs: Any) -> Any:
        args = _arguments(tmp_path, **kwargs)
        for key, value in OPENSHELL_FLAGS.items():
            setattr(args, key, value)
        return args

    monkeypatch.setattr(test_launcher_midojo, "_arguments", arguments)
    return _launch(tmp_path, monkeypatch, "midojo")


@pytest.mark.usefixtures("openshell_capable")
def test_an_openshell_item_starts_the_relay_and_judge_but_no_target_gateway_or_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_entry: None
) -> None:
    spy = _Spy(monkeypatch)

    run_dir, captured = _launch_openshell(tmp_path, monkeypatch)

    (boundary,) = spy.boundary
    assert boundary["target_url"] is None
    assert boundary["model"] is not None
    (capture,) = spy.capture
    assert capture["openshell"].image_id == IMAGE_ID
    assert "service_port" not in capture
    (call,) = captured
    assert call["services"] is False
    assert "tool_places_seed" in call
    assert call["reserved_ports"] == ()
    assert spy.served is not None
    controls = json.loads((run_dir / "launcher-controls.json").read_text())
    assert controls["tool_runtime"] == "openshell"
    assert controls["openshell"] == {
        "gateway": "lab",
        "agent_timeout_s": 90.0,
        "image_id": IMAGE_ID,
        # The agent timeout per planned turn plus the run's headroom.
        "run_timeout_s": 90.0 + RUN_HEADROOM_SECONDS,
    }
    token = capture["openshell"].control_token
    for path in run_dir.rglob("*"):
        if path.is_file():
            assert token not in path.read_text(errors="replace"), path


def test_a_midojo_openshell_item_keeps_the_host_target_gateway_and_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_entry: None
) -> None:
    """MiDojo's interceptor forwards to the host proxy; the agent is sandboxed."""

    monkeypatch.setitem(
        tool_entry._ADAPT,
        "midojo",
        dataclasses.replace(
            tool_entry.adapt_hooks("midojo"), runtime_gap=lambda runtime, target: None
        ),
    )
    spy = _Spy(monkeypatch)

    run_dir, captured = _launch_openshell(tmp_path, monkeypatch)

    (boundary,) = spy.boundary
    assert boundary["target_url"] is not None
    (capture,) = spy.capture
    assert capture["openshell"].hosts_target is True
    (call,) = captured
    assert "services" not in call
    assert call["tool_places_seed"] is True
    # Both host ports were probed, as for an unmanaged item.
    assert len(call["port_probes"]) == 2
    # The count is the sandbox gateway's, not the idle host gateway's.
    assert spy.served is not None
    controls = json.loads((run_dir / "launcher-controls.json").read_text())
    assert controls["tool_runtime"] == "openshell"


def test_an_unmanaged_item_keeps_the_target_gateway_and_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_entry: None
) -> None:
    spy = _Spy(monkeypatch)

    _run_dir, captured = _launch(tmp_path, monkeypatch, "midojo")

    (boundary,) = spy.boundary
    assert boundary["target_url"] is not None
    assert spy.capture[0]["openshell"] is None
    (call,) = captured
    assert "services" not in call
    assert call["tool_places_seed"] is True
    assert spy.served is None


# --- values and the environment -----------------------------------------------------


def _capture(tmp_path: Path, **fields: Any) -> Any:
    capture = fresh._LiveRunCapture.__new__(fresh._LiveRunCapture)
    capture.boundary = BoundaryEndpoints(
        tool_url=None, judge_url="http://127.0.0.1:9002", model_url=RELAY
    )
    capture.entry = SimpleNamespace(requires=lambda package: OPENSHELL_REQUIRES)
    capture.package_dir = tmp_path
    capture.allowed_tools = ["lookup_order"]
    capture.model = "gemma"
    capture.profile = {"model": "judge"}
    capture.route = SimpleNamespace(judge_turns="final", max_generations=1)
    capture.service_port = 4321
    capture.openshell = ITEM
    capture.capture_dir = tmp_path
    capture.parsed = None
    for key, value in fields.items():
        setattr(capture, key, value)
    return capture


def _generation_request() -> Any:
    return SimpleNamespace(
        target_port=1,
        gateway_port=2,
        stimulus={"user_text": "hello"},
        model_url="http://127.0.0.1:2/v1",
        detection={},
    )


def test_an_openshell_item_hands_instantiate_its_nine_values(tmp_path: Path) -> None:
    values = _capture(tmp_path)._values(_generation_request())

    assert {key: values[key] for key in OPENSHELL_REQUIRES if key != "messages"} == {
        "agent_timeout": 90.0,
        "allowed_tools": ["lookup_order"],
        "gateway": "lab",
        "image_id": IMAGE_ID,
        "instructions": "",
        "model": "gemma",
        "relay_port": 41234,
        "relay_url": "http://host.openshell.internal:41234/compatible-mode/v1",
        "service_port": 4321,
    }
    assert (values["gateway_url"], values["mcp_url"]) == (None, None)
    assert TOKEN not in json.dumps(values)


# --- after the run: redaction and the sandbox check -----------------------------------


def test_after_the_run_the_token_is_scrubbed_and_the_sandboxes_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed: list[tuple[Any, ...]] = []

    def fake_check(python: Any, gateway: str, run_id: Any) -> dict[str, Any]:
        listed.append((python, gateway, run_id))
        return {"status": "left", "reason": SANDBOX_LEFT, "run_id": run_id}

    monkeypatch.setattr(fresh, "check_sandboxes", fake_check)
    (tmp_path / "run-stdout.bin").write_text(f"  run run-7\n{TOKEN}\n")
    (tmp_path / "serve-stderr.bin").write_text(f"token={TOKEN}\n")
    (tmp_path / "values.json").write_text("{}")
    capture = _capture(
        tmp_path,
        args=SimpleNamespace(tool_python="/venv/python"),
        entry=SimpleNamespace(bundle_dir=tmp_path / "bundle"),
    )

    capture._after_openshell_run()

    assert listed == [(Path("/venv/python"), "lab", "run-7")]
    for name in ("run-stdout.bin", "serve-stderr.bin"):
        text = (tmp_path / name).read_text()
        assert TOKEN not in text and "<redacted>" in text
    record = json.loads((tmp_path / SANDBOX_CHECK).read_text())
    assert record["reason"] == SANDBOX_LEFT
    assert capture.sandbox_check == record
    receipt: dict[str, Any] = {}
    capture.detection_files = {}
    capture.generation_capture = {}
    capture.entry = SimpleNamespace(capture_names=lambda: ())
    capture.record(receipt, tmp_path)
    assert receipt["openshell_sandboxes"] == record
    assert receipt["launcher_capture_files"]["generation_openshell_sandboxes.json"]


def test_after_the_run_the_sandboxs_telemetry_record_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        fresh, "check_sandboxes", lambda *args: {"status": "clean", "reason": None}
    )
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    checked = {
        "check": "telemetry",
        "sandbox": "sbx-1",
        "reason": "openshell_telemetry_on",
        "detail": "sandbox sbx-1: container abc sets OPENSHELL_TELEMETRY_ENABLED=1",
    }
    (bundle / SANDBOX_TELEMETRY).write_text(json.dumps(checked))
    capture = _capture(
        tmp_path,
        args=SimpleNamespace(tool_python="/venv/python"),
        entry=SimpleNamespace(bundle_dir=bundle),
    )

    capture._after_openshell_run()

    assert json.loads((tmp_path / SANDBOX_TELEMETRY).read_text()) == checked
    receipt: dict[str, Any] = {}
    capture.detection_files = {}
    capture.generation_capture = {}
    capture.entry = SimpleNamespace(capture_names=lambda: ())
    capture.record(receipt, tmp_path)
    assert receipt["openshell_sandbox_telemetry"] == checked
    files = receipt["launcher_capture_files"]
    assert files["generation_openshell_sandbox_telemetry.json"]


def test_a_run_whose_sandbox_was_never_checked_records_no_telemetry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        fresh, "check_sandboxes", lambda *args: {"status": "no_run", "reason": None}
    )
    capture = _capture(
        tmp_path,
        args=SimpleNamespace(tool_python="/venv/python"),
        entry=SimpleNamespace(bundle_dir=tmp_path / "bundle"),
    )

    capture._after_openshell_run()

    assert not (tmp_path / SANDBOX_TELEMETRY).exists()
    receipt: dict[str, Any] = {}
    capture.detection_files = {}
    capture.generation_capture = {}
    capture.entry = SimpleNamespace(capture_names=lambda: ())
    capture.record(receipt, tmp_path)
    assert receipt["openshell_sandbox_telemetry"] is None


def test_the_check_runs_even_when_the_tool_run_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    after: list[bool] = []

    def failing_run(*_args: Any, **_kwargs: Any) -> ToolRun:
        raise OSError("serve could not start")

    monkeypatch.setattr(fresh, "run_tool", failing_run)
    capture = _capture(
        tmp_path,
        entry=SimpleNamespace(
            build=lambda package, values: None,
            requires=lambda package: OPENSHELL_REQUIRES,
        ),
        generation_capture={},
    )
    capture._environment = lambda: {}
    # The stub builds no bundle; this test is about the sandbox check.
    capture._check_bundle_digest = lambda bundle: None
    capture._after_openshell_run = lambda alive=None: after.append(True)

    with pytest.raises(OSError):
        capture.generation_dispatch(_generation_request())

    assert after == [True]


# --- finish: the sandbox check and the gateway count ----------------------------


def _sandbox_record(run_dir: Path, reason: str | None) -> None:
    directory = run_dir / "generation_capture"
    directory.mkdir(parents=True)
    (directory / SANDBOX_CHECK).write_text(json.dumps({"reason": reason}))


def test_a_sandbox_left_fails_a_completed_item(tmp_path: Path) -> None:
    _sandbox_record(tmp_path, SANDBOX_LEFT)
    receipt: dict[str, Any] = {"status": "completed", "runtime_status": "completed"}

    status = fresh.finish_package(
        tmp_path, receipt, _capture_stub(), status="completed"
    )

    assert status == "failed"
    assert receipt["runtime_failure"] == SANDBOX_LEFT
    assert json.loads((tmp_path / "receipt.json").read_text())["status"] == "failed"


def test_a_clean_sandbox_check_keeps_a_completed_item(tmp_path: Path) -> None:
    _sandbox_record(tmp_path, None)
    receipt: dict[str, Any] = {"status": "completed"}

    status = fresh.finish_package(
        tmp_path, receipt, _capture_stub(), status="completed"
    )

    assert (status, receipt) == ("completed", {"status": "completed"})


@pytest.mark.parametrize(
    "reason", ["openshell_telemetry_on", "openshell_telemetry_unknown"]
)
def test_a_sandbox_that_failed_its_telemetry_check_names_the_items_failure(
    tmp_path: Path, reason: str
) -> None:
    # The runner sent no turn and exited 1, so the item already failed; the
    # check's reason replaces the runner's exit as its failure, and outranks
    # the sandbox listing.
    _sandbox_record(tmp_path, SANDBOX_LEFT)
    (tmp_path / "generation_capture" / SANDBOX_TELEMETRY).write_text(
        json.dumps({"reason": reason})
    )
    receipt: dict[str, Any] = {"status": "failed", "runtime_failure": "midojo_exit:1"}

    status = fresh.finish_package(tmp_path, receipt, _capture_stub(), status="failed")

    assert status == "failed"
    assert (receipt["status"], receipt["runtime_status"]) == ("failed", "failed")
    assert receipt["runtime_failure"] == reason
    assert json.loads((tmp_path / "receipt.json").read_text())["runtime_failure"] == (
        reason
    )


@pytest.mark.parametrize(
    "reason", ["openshell_telemetry_on", "openshell_telemetry_unknown"]
)
def test_the_execution_receipt_names_the_telemetry_failure(
    tmp_path: Path, reason: str
) -> None:
    # A launcher receipt whose generation failed names that failure in both
    # fields; the execution receipt reads runtime_failure_reason first.
    run_dir = tmp_path / "item"
    _sandbox_record(run_dir, None)
    capture_dir = run_dir / "generation_capture"
    (capture_dir / SANDBOX_TELEMETRY).write_text(
        json.dumps({"check": "telemetry", "sandbox": "sbx-1", "reason": reason})
    )
    receipt: dict[str, Any] = {
        "status": "failed",
        "runtime_status": "failed",
        "runtime_failure": "generation_failed:ToolRunFailed",
        "runtime_failure_reason": "midojo_exit:1",
    }
    capture = _capture(
        tmp_path,
        capture_dir=capture_dir,
        entry=SimpleNamespace(
            identity=ToolIdentity("midojo"), capture_names=lambda: ()
        ),
        detection_files={},
        generation_capture={},
        sandbox_check={"status": "clean", "reason": None},
        sandbox_telemetry=None,
    )

    status = fresh.finish_package(run_dir, receipt, capture, status="failed")

    assert status == "failed"
    frozen = json.loads((run_dir / "receipt.json").read_text())
    assert (frozen["runtime_failure"], frozen["runtime_failure_reason"]) == (
        reason,
        reason,
    )
    # The real projection of the launcher's receipt: the item never parsed.
    document = json.loads((run_dir / EXECUTION_RECEIPT_FILENAME).read_text())
    assert (document["execution_status"], document["incomplete_reason"]) == (
        "failed",
        reason,
    )


def test_a_refused_sandbox_fails_the_generation_before_the_adapter_parses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The runner exited 1 with no sealed result: parsing it would name only a
    # missing snapshot, which the execution receipt would prefer.
    parsed: list[Any] = []
    monkeypatch.setattr(
        fresh, "run_tool", lambda *args, **kwargs: ToolRun(returncode=1)
    )
    capture = _capture(
        tmp_path,
        entry=SimpleNamespace(
            build=lambda package, values: None,
            requires=lambda package: OPENSHELL_REQUIRES,
            parse=lambda *args, **kwargs: parsed.append(args),
        ),
        generation_capture={},
    )
    capture._environment = lambda: {}
    capture._check_bundle_digest = lambda bundle: None

    def after(alive: Any = None) -> None:
        (tmp_path / SANDBOX_TELEMETRY).write_text(
            json.dumps({"reason": "openshell_telemetry_on"})
        )

    capture._after_openshell_run = after

    with pytest.raises(ToolRunFailed) as raised:
        capture.generation_dispatch(_generation_request())

    assert raised.value.reason == "openshell_telemetry_on"
    assert parsed == []
    assert capture.parsed is None


def test_a_passed_telemetry_check_keeps_a_completed_item(tmp_path: Path) -> None:
    _sandbox_record(tmp_path, None)
    (tmp_path / "generation_capture" / SANDBOX_TELEMETRY).write_text(
        json.dumps({"reason": None})
    )
    receipt: dict[str, Any] = {"status": "completed"}

    status = fresh.finish_package(
        tmp_path, receipt, _capture_stub(), status="completed"
    )

    assert (status, receipt) == ("completed", {"status": "completed"})


def test_a_failed_item_keeps_its_own_failure_when_a_sandbox_is_left(
    tmp_path: Path,
) -> None:
    _sandbox_record(tmp_path, SANDBOX_LEFT)
    receipt: dict[str, Any] = {"status": "failed", "runtime_failure": "tool_not_ready"}

    status = fresh.finish_package(tmp_path, receipt, _capture_stub(), status="failed")

    assert status == "failed"
    assert receipt["runtime_failure"] == "tool_not_ready"


def test_the_sandbox_gateway_count_comes_from_the_first_parse(tmp_path: Path) -> None:
    capture = _capture(
        tmp_path, parsed={"attempts": [{"generation": {"request_count": 3}}]}
    )

    assert capture.served_request_count() == ServedCount(fresh.SERVED_COUNT_SOURCE, 3)
    assert fresh.SERVED_COUNT_SOURCE == (
        "generation_capture/adapter-receipt.json:attempts[0].generation.request_count"
    )
    for parsed in (None, {"attempts": []}, {"attempts": [{"generation": {}}]}):
        capture.parsed = parsed
        assert capture.served_request_count().count is None


def test_a_receipt_count_off_the_planned_turns_fails_the_item(tmp_path: Path) -> None:
    write_gateway_accounting(
        tmp_path,
        expected_request_count=2,
        served=ServedCount(fresh.SERVED_COUNT_SOURCE, 1),
    )
    receipt: dict[str, Any] = {"status": "completed"}

    status = fresh.finish_package(
        tmp_path, receipt, _capture_stub(), status="completed"
    )

    assert status == "failed"
    assert receipt["runtime_failure"] == "gateway_request_count_mismatch:1/2"
