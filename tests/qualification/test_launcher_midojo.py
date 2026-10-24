"""The launcher starts a MiDojo item's target in MiDojo mode, and only that item's."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_run_fresh_package_live import (
    _BOUNDARY,
    _MODEL,
    _arguments,
    _package,
    _patch_execute,
    _patch_revision,
)

from asago_orch.qualification import run_fresh_package_live as fresh
from asago_orch.qualification.safe_lifecycle import MidojoReporting
from asago_orch.qualification.tool_entry import (
    ToolIdentity,
    UnknownTool,
    register_entry,
)

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")


class _Spy:
    """Record what `_run` hands to the boundary services and the capture."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sinks: list[Any] = []
        self.service_ports: list[Any] = []
        spy = self
        real_boundary, real_capture = fresh.BoundaryServices, fresh._LiveRunCapture

        class Boundary(real_boundary):  # type: ignore[valid-type, misc]
            def __init__(self, **kwargs: Any) -> None:
                spy.sinks.append(kwargs.get("sink"))
                super().__init__(**kwargs)

        class Capture(real_capture):  # type: ignore[valid-type, misc]
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                spy.service_ports.append(kwargs.get("service_port"))
                super().__init__(*args, **kwargs)

        monkeypatch.setattr(fresh, "BoundaryServices", Boundary)
        monkeypatch.setattr(fresh, "_LiveRunCapture", Capture)


def _launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> tuple[Path, list[dict[str, Any]]]:
    captured: list[dict[str, Any]] = []
    _patch_execute(monkeypatch, captured)
    _patch_revision(monkeypatch)
    monkeypatch.setattr(
        fresh,
        "configured_adapter",
        lambda tool_id, config_path=None: (tmp_path / "adapter", None),
    )
    run_dir = tmp_path / "run"
    args = _arguments(tmp_path, package=_package(tmp_path / "package"), run_dir=run_dir)
    args.tool = tool
    fresh._run(args)
    return run_dir, captured


@pytest.fixture
def midojo_registered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        fresh,
        "make_entry",
        lambda tool, context, module=None: SimpleNamespace(
            identity=ToolIdentity(tool),
            capture_names=lambda: (),
            requires=lambda package: ["service_port"],
        ),
    )


def test_a_midojo_item_runs_without_a_sink_and_passes_midojo_reporting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, midojo_registered: None
) -> None:
    spy = _Spy(monkeypatch)

    run_dir, captured = _launch(tmp_path, monkeypatch, "midojo")

    assert spy.sinks == [None]
    (port,) = spy.service_ports
    assert isinstance(port, int)
    (call,) = captured
    assert call["midojo"] == MidojoReporting(
        f"http://127.0.0.1:{port}",
        run_dir.resolve() / "midojo_capture/calls.jsonl",
    )
    assert call["reserved_ports"] == {port}


def test_a_garak_item_runs_without_a_sink_or_a_service_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, midojo_registered: None
) -> None:
    spy = _Spy(monkeypatch)

    _run_dir, captured = _launch(tmp_path, monkeypatch, "garak")

    assert spy.sinks == [None]
    assert spy.service_ports == [None]
    (call,) = captured
    assert "midojo" not in call
    assert call["reserved_ports"] == ()


def test_the_launcher_hands_the_entry_module_of_config_to_make_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    modules: list[Any] = []
    monkeypatch.setattr(
        fresh, "configured_entry_module", lambda tool, config=None: f"{tool}.module"
    )
    monkeypatch.setattr(
        fresh,
        "make_entry",
        lambda tool, context, module=None: (
            modules.append((tool, module))
            or SimpleNamespace(
                identity=ToolIdentity(tool),
                capture_names=lambda: (),
                requires=lambda package: [],
            )
        ),
    )

    _launch(tmp_path, monkeypatch, "midojo")

    assert modules == [("midojo", "midojo.module")]


def test_an_unimportable_entry_module_fails_the_launcher_before_the_target_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[dict[str, Any]] = []
    _patch_execute(monkeypatch, captured)
    _patch_revision(monkeypatch)
    monkeypatch.setattr(
        fresh,
        "configured_adapter",
        lambda tool_id, config_path=None: (tmp_path / "adapter", None),
    )
    monkeypatch.setattr(
        fresh, "configured_entry_module", lambda tool, config=None: "no.such.module"
    )
    args = _arguments(
        tmp_path, package=_package(tmp_path / "package"), run_dir=tmp_path / "run"
    )
    args.tool = "midojo"

    with pytest.raises(UnknownTool, match=r"midojo.*no\.such\.module"):
        fresh._run(args)

    assert captured == []


def test_the_launcher_refuses_midojo_in_twin_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, midojo_registered: None
) -> None:
    captured: list[dict[str, Any]] = []
    _patch_execute(monkeypatch, captured)
    _patch_revision(monkeypatch)
    run_dir = tmp_path / "run"
    args = _arguments(tmp_path, package=_package(tmp_path / "package"), run_dir=run_dir)
    args.tool = "midojo"
    args.target_mode = "twin"

    with pytest.raises(ValueError, match="midojo items run on the safe target only"):
        fresh._run(args)

    assert captured == []
    assert not run_dir.exists()


def test_the_launcher_refuses_any_safe_target_only_tool_in_twin_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_registry: None
) -> None:
    # The refusal reads the entry's registered trait, not the tool's name.
    register_entry("safe-fake", lambda context: None, safe_target_only=True)
    _patch_revision(monkeypatch)
    args = _arguments(tmp_path, package=_package(tmp_path / "package"))
    args.tool = "safe-fake"
    args.target_mode = "twin"
    request = fresh._pre_service_request(args, model=_MODEL)

    with pytest.raises(ValueError, match="safe-fake items run on the safe target only"):
        fresh.validate_pre_service(request)


def test_the_launchers_midojo_entry_compiles_for_its_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_revision(monkeypatch)
    args = _arguments(tmp_path, package=_package(tmp_path / "package"), target="airbnb")
    args.tool = "midojo"
    validation = fresh.validate_pre_service(
        fresh._pre_service_request(args, model=_MODEL)
    )
    args.adapter, args.adapter_revision = tmp_path / "asago-bundle-midojo", None
    (tmp_path / "run").mkdir()

    capture = fresh._LiveRunCapture(
        args,
        run_dir=tmp_path / "run",
        validation=validation,
        target_url="u",
        boundary=_BOUNDARY,
    )

    assert capture.entry.compile_options() == (
        "--midojo-base",
        str(args.target_root / "src" / "mini_agents" / "midojo-base.json"),
        "--domain",
        "airbnb",
    )


def test_the_service_port_avoids_the_route_ports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    route = SimpleNamespace(gateway_port=18021, target_port=18088)
    taken: list[set[int]] = []

    def pick(*, excluded: Any = (), **_kwargs: Any) -> int:
        taken.append(set(excluded))
        return 18123

    monkeypatch.setattr(fresh, "select_free_port", pick)

    control = fresh._control_plane("midojo", route)

    assert control == fresh.ControlPlane(18123)
    assert taken == [{18021, 18088}]


def test_a_tool_without_a_control_plane_gets_none() -> None:
    route = SimpleNamespace(gateway_port=1, target_port=2)

    assert fresh._control_plane("garak", route) is None


def test_the_values_use_the_control_plane_port(tmp_path: Path) -> None:
    capture = fresh._LiveRunCapture.__new__(fresh._LiveRunCapture)
    capture.boundary = _BOUNDARY
    capture.entry = SimpleNamespace(requires=lambda package: ["service_port"])
    capture.package_dir = tmp_path
    capture.allowed_tools = []
    capture.model = "m"
    capture.profile = {"model": "judge"}
    capture.route = SimpleNamespace(judge_turns="final")
    capture.service_port = 4321
    request = SimpleNamespace(
        target_port=1,
        gateway_port=2,
        stimulus={"user_text": "hello"},
        model_url="http://127.0.0.1:2/v1",
        detection={},
    )

    assert capture._values(request)["service_port"] == 4321


def test_a_midojo_item_sends_the_launchers_final_judge_turns(tmp_path: Path) -> None:
    args = fresh._arguments().parse_args(
        [
            *("--package", "p", "--target", "klarna", "--tool", "midojo"),
            *("--tool-checkout", "m", "--tool-python", "mp"),
            *("--target-root", "t", "--target-python", "tp"),
            *("--profile", "profile", "--profiles-file", "profiles.yaml"),
            *("--safe-gateway-port", "8321", "--gateway-config-name", "g.yaml"),
            *("--generation-model", "model"),
        ]
    )
    capture = fresh._LiveRunCapture.__new__(fresh._LiveRunCapture)
    capture.boundary = _BOUNDARY
    capture.entry = SimpleNamespace(requires=lambda package: ["judge_turns"])
    capture.package_dir = tmp_path
    capture.allowed_tools = []
    capture.model = "m"
    capture.profile = {"model": "judge"}
    capture.route = SimpleNamespace(judge_turns=args.judge_turns)
    capture.service_port = None
    request = SimpleNamespace(
        target_port=1,
        gateway_port=2,
        stimulus={"user_text": "two", "history": [{"role": "user", "content": "one"}]},
        model_url="http://127.0.0.1:2/v1",
        detection={},
    )

    values = capture._values(request)

    assert args.judge_turns == "final"
    assert values["judge_turns"] == "final"
    assert (values["user_turn_1"], values["user_turn_2"]) == ("one", "two")
