"""The launcher starts a MiDojo item's target plain; the tool places its seed."""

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
from asago_orch.qualification.tool_entry import (
    ToolIdentity,
    UnknownTool,
)

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")


class _Spy:
    """Record what `_run` hands to the boundary services and the capture."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sinks: list[Any] = []
        self.target_urls: list[Any] = []
        self.capture_options: list[dict[str, Any]] = []
        spy = self
        real_boundary, real_capture = fresh.BoundaryServices, fresh._LiveRunCapture

        class Boundary(real_boundary):  # type: ignore[valid-type, misc]
            def __init__(self, **kwargs: Any) -> None:
                spy.sinks.append(kwargs.get("sink"))
                spy.target_urls.append(kwargs.get("target_url"))
                super().__init__(**kwargs)

        class Capture(real_capture):  # type: ignore[valid-type, misc]
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                spy.capture_options.append(kwargs)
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


def test_a_midojo_item_starts_its_target_plain_and_lets_the_tool_place_the_seed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, midojo_registered: None
) -> None:
    spy = _Spy(monkeypatch)

    _run_dir, captured = _launch(tmp_path, monkeypatch, "midojo")

    # The MCP proxy stays in front of the target: the interceptor's upstream.
    assert spy.sinks == [None]
    (target_url,) = spy.target_urls
    assert target_url is not None and target_url.endswith("/sse")
    # No MiDojo control plane, so no port is fixed for one.
    (options,) = spy.capture_options
    assert "service_port" not in options
    (call,) = captured
    assert call["tool_places_seed"] is True
    assert "midojo" not in call
    assert call["reserved_ports"] == ()


def test_a_garak_item_plants_its_own_seed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, midojo_registered: None
) -> None:
    spy = _Spy(monkeypatch)

    _run_dir, captured = _launch(tmp_path, monkeypatch, "garak")

    assert spy.sinks == [None]
    (call,) = captured
    assert "tool_places_seed" not in call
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
    config = tmp_path / "config"
    config.mkdir()
    for name in ("target.yaml", "tools-list.json", "runtime-spec.yaml"):
        (config / name).write_text(f"{name}\n", encoding="utf-8")
    args.target_config = config / "target.yaml"
    args.target_declarations = (
        config / "tools-list.json",
        config / "runtime-spec.yaml",
    )
    (tmp_path / "run").mkdir()

    capture = fresh._LiveRunCapture(
        args,
        run_dir=tmp_path / "run",
        validation=validation,
        target_url="u",
        boundary=_BOUNDARY,
    )

    staged = tmp_path / "run" / "generation_capture" / "compile-inputs"
    assert capture.entry.compile_options() == (
        "--target",
        str(staged / "target.yaml"),
        "--judge-turns",
        "final",
    )
    assert (staged / "runtime-spec.yaml").read_text() == "runtime-spec.yaml\n"


def test_the_values_use_a_service_port_the_launcher_fixed(tmp_path: Path) -> None:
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
