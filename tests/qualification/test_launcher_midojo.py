"""The launcher starts a planted item's target plain; the tool places its seed."""

from __future__ import annotations

import json
from collections.abc import Callable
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

from asago_orch.qualification import frozen_live_dispatch
from asago_orch.qualification import run_fresh_package_live as fresh
from asago_orch.qualification.boundary import loopback
from asago_orch.qualification.boundary.services import (
    BoundaryEndpoints,
    BoundaryServices,
)
from asago_orch.qualification.interceptor_service import (
    InterceptorEndpoint,
    InterceptorServiceError,
)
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
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    *,
    poke: Callable[[Any], None] | None = None,
    **package_options: Any,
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
    package = _package(tmp_path / "package", **package_options)
    args = _arguments(tmp_path, package=package, run_dir=run_dir)
    args.tool = tool
    if poke is not None:
        poke(args)
    fresh._run(args)
    return run_dir, captured


@pytest.fixture
def midojo_registered(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # The launcher reads the entry's compiled template to decide whether the
    # executed bundle is the IPI episode; this stub names none.
    template = tmp_path / "template"
    template.mkdir()
    (template / "bundle.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        fresh,
        "make_entry",
        lambda tool, context, module=None: SimpleNamespace(
            identity=ToolIdentity(tool),
            capture_names=lambda: (),
            requires=lambda package: ["service_port"],
            compiled_template=lambda package: template,
        ),
    )


def test_a_midojo_item_starts_its_target_plain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, midojo_registered: None
) -> None:
    spy = _Spy(monkeypatch)

    run_dir, captured = _launch(tmp_path, monkeypatch, "midojo")

    # The MCP proxy stays in front of the target: the interceptor's upstream.
    assert spy.sinks == [None]
    (target_url,) = spy.target_urls
    assert target_url is not None and target_url.endswith("/sse")
    # No MiDojo control plane, so no port is fixed for one.
    (options,) = spy.capture_options
    assert "service_port" not in options
    # In-process interception stays the default: no service starts and the
    # entry dials nothing.
    assert options["interceptor"] is None
    assert not (run_dir / "interceptor_service").exists()
    (call,) = captured
    assert "midojo" not in call
    assert call["reserved_ports"] == ()


def test_a_garak_planted_item_runs_through_the_mcp_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, midojo_registered: None
) -> None:
    spy = _Spy(monkeypatch)

    _run_dir, captured = _launch(
        tmp_path, monkeypatch, "garak", delivery="planted_item"
    )

    assert spy.sinks == [None]
    (call,) = captured
    # A Gold-default item runs in process, so no interceptor service starts.
    (options,) = spy.capture_options
    assert options["interceptor"] is None
    # The Garak item's MiDojo probe places the seed through the interceptor,
    # as MiDojo's own runner does, so the target plants none.
    assert call["reserved_ports"] == ()


def test_a_garak_item_that_plants_nothing_starts_no_service_of_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, midojo_registered: None
) -> None:
    _run_dir, captured = _launch(tmp_path, monkeypatch, "garak")

    (call,) = captured
    # Only a planted item's payload goes in through the probe; any other
    # Garak item carries no seed, and its target plants none.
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


def test_the_values_choose_one_service_port_and_keep_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAGO_ORCH_FREE_PORT_RANGE", "18300-18399")
    asked: list[int] = []

    def choose(*, excluded: Any = ()) -> int:
        asked.append(len(asked))
        return 18310 + len(asked)

    monkeypatch.setattr(fresh, "select_free_port", choose)
    capture = fresh._LiveRunCapture.__new__(fresh._LiveRunCapture)
    capture.boundary = _BOUNDARY
    capture.entry = SimpleNamespace(requires=lambda package: ["service_port"])
    capture.package_dir = tmp_path
    capture.allowed_tools = []
    capture.model = "m"
    capture.profile = {"model": "judge"}
    capture.route = SimpleNamespace(judge_turns="final")
    capture.service_port = None
    request = SimpleNamespace(
        target_port=1,
        gateway_port=2,
        stimulus={"user_text": "hello"},
        model_url="http://127.0.0.1:2/v1",
        detection={},
    )

    first = capture._values(request)["service_port"]
    second = capture._values(request)["service_port"]

    assert first == second == 18311
    assert len(asked) == 1


def test_the_values_offer_interceptor_ports_from_the_free_port_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAGO_ORCH_FREE_PORT_RANGE", "18300-18399")
    asked: list[set[int]] = []

    def choose(*, excluded: Any = ()) -> int:
        asked.append(set(excluded))
        return 18300 + len(asked) - 1

    monkeypatch.setattr(fresh, "select_free_port", choose)
    capture = fresh._LiveRunCapture.__new__(fresh._LiveRunCapture)
    # The judge leg of the model relay serves on a port no endpoint URL names;
    # the candidates keep clear of it all the same.
    capture.boundary = BoundaryEndpoints(
        tool_url="http://127.0.0.1:9001/sse",
        judge_url="http://127.0.0.1:9002",
        ports=(9001, 9002, 9003),
    )
    capture.entry = SimpleNamespace(requires=lambda package: ["interceptor_ports"])
    capture.package_dir = tmp_path
    capture.allowed_tools = []
    capture.model = "m"
    capture.profile = {"model": "judge"}
    capture.route = SimpleNamespace(judge_turns="final")
    capture.service_port = None
    request = SimpleNamespace(
        target_port=1,
        gateway_port=2,
        stimulus={"user_text": "hello"},
        model_url="http://127.0.0.1:3/v1",
        detection={},
    )

    values = capture._values(request)

    # Three candidates, so the runner has retries if another process takes the
    # first; each is distinct and every port the run already uses is kept clear.
    assert values["interceptor_ports"] == [18300, 18301, 18302]
    assert all(1 <= port <= 18399 for port in values["interceptor_ports"])
    assert asked[0] == {1, 2, 9001, 9002, 9003}
    assert asked[1] == {1, 2, 9001, 9002, 9003, 18300}
    assert asked[2] == {1, 2, 9001, 9002, 9003, 18300, 18301}
    # A second read offers the same ports: the item's retry candidates do not
    # drift between the build and the run.
    assert capture._values(request)["interceptor_ports"] == values["interceptor_ports"]
    assert len(asked) == 3


def test_the_judge_service_keeps_clear_of_every_boundary_listener(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The judge service takes a free-port-range port of its own, so it must
    # know every boundary listener, not only the two legs its URL names.
    monkeypatch.setenv("ASAGO_ORCH_FREE_PORT_RANGE", "18300-18399")
    chosen = iter(range(18300, 18400))

    def choose(*, excluded: Any = (), **_options: Any) -> int:
        return next(chosen)

    monkeypatch.setattr(loopback, "select_free_port", choose)
    # The service always runs the Garak adapter, whatever tool runs the item:
    # this item's tool is MiDojo and the service still resolves ``garak``.
    resolved: list[str] = []
    garak = tmp_path / "garak-adapter"

    def configured_adapter(tool_id: str, config_path: Any = None) -> Any:
        resolved.append(tool_id)
        return (garak, None)

    monkeypatch.setattr(fresh, "configured_adapter", configured_adapter)
    with BoundaryServices(
        run_dir=tmp_path,
        target_url="http://127.0.0.1:8892/sse",
        judge=None,
        model=("https://gateway.example.test/v1", "gateway-credential-0000", None),
    ) as boundary:
        service = fresh._judge_service(
            SimpleNamespace(adapter=tmp_path / "adapter", config=None),
            SimpleNamespace(gateway_port=1, target_port=2),
            {"model": "m"},
            boundary,
            tmp_path,
        )

    assert resolved == ["garak"]
    assert service.adapter == garak
    assert set(service.excluded) == {1, 2, 18300, 18301, 18302, 18303}


def test_a_midojo_only_configuration_cannot_run_the_judge_service(
    tmp_path: Path,
) -> None:
    """A reply item needs the Garak adapter; a config without it names it.

    The judge service resolves ``tools.garak.adapter`` whatever tool runs the
    item, so a MiDojo-only configuration fails a reply MiDojo item with an
    error that names the Garak adapter, not a bare lookup failure.
    """

    from test_tool_selection import BASE

    midojo_only = tmp_path / "config" / "projects.yaml"
    midojo_only.parent.mkdir(parents=True)
    midojo_only.write_text(
        BASE
        + """tools:
  midojo:
    repository: https://example.invalid/midojo.git
    revision: abc
    adapter: asago-bundle-midojo
""",
        encoding="utf-8",
    )
    args = SimpleNamespace(adapter=tmp_path / "adapter", config=midojo_only)
    with BoundaryServices(
        run_dir=tmp_path,
        target_url="http://127.0.0.1:8892/sse",
        judge=None,
        model=("https://gateway.example.test/v1", "gateway-credential-0000", None),
    ) as boundary:
        with pytest.raises(ValueError, match="unknown tool 'garak'"):
            fresh._judge_service(
                args,
                SimpleNamespace(gateway_port=1, target_port=2),
                {"model": "m"},
                boundary,
                tmp_path,
            )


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


def test_remote_interception_needs_the_config_switch_an_episode_and_no_openshell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads: list[Any] = []

    def select(path: Any) -> Any:
        reads.append(path)
        return SimpleNamespace(midojo_interception="remote")

    monkeypatch.setattr(fresh, "_selected_config", select)
    args = SimpleNamespace(config="projects.yaml")

    assert fresh._remote_interception(args, openshell=None, episode=True) is True
    assert reads == ["projects.yaml"]
    # An openshell item keeps the fixed-port interceptor its policy names, and
    # an item with no episode has no interceptor at all: neither reads config.
    assert fresh._remote_interception(args, openshell=object(), episode=True) is False
    assert fresh._remote_interception(args, openshell=None, episode=False) is False
    assert reads == ["projects.yaml"]

    monkeypatch.setattr(
        fresh,
        "_selected_config",
        lambda path: SimpleNamespace(midojo_interception="in-process"),
    )
    assert fresh._remote_interception(args, openshell=None, episode=True) is False


def test_the_interceptor_service_keeps_clear_of_every_boundary_listener(
    tmp_path: Path,
) -> None:
    endpoints = BoundaryEndpoints(
        tool_url="http://127.0.0.1:9001/sse",
        judge_url="http://127.0.0.1:9002",
        ports=(9001, 9002, 9003),
    )
    validation = SimpleNamespace(route=SimpleNamespace(gateway_port=1, target_port=2))

    service = fresh._interceptor_service(
        SimpleNamespace(tool_python=str(tmp_path / "bin" / "python")),
        validation,
        SimpleNamespace(endpoints=lambda: endpoints),
        tmp_path / "run",
    )

    # The service's listener must not collide with the run's own listeners.
    assert set(service.excluded) == {1, 2, 9001, 9002, 9003}
    assert service.executable == tmp_path / "bin" / "midojo-intercept-serve"
    assert service.log_path == tmp_path / "run" / "interceptor_service" / "service.log"


def test_remote_interception_needs_the_tools_interpreter(tmp_path: Path) -> None:
    validation = SimpleNamespace(route=SimpleNamespace(gateway_port=1, target_port=2))
    boundary = SimpleNamespace(
        endpoints=lambda: BoundaryEndpoints(
            tool_url="http://127.0.0.1:9001/sse", judge_url=None, ports=()
        )
    )

    with pytest.raises(InterceptorServiceError, match="midojo-intercept-serve"):
        fresh._interceptor_service(
            SimpleNamespace(tool_python=None), validation, boundary, tmp_path / "run"
        )


def test_a_remote_item_starts_the_service_before_its_tool_and_stops_it_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, midojo_registered: None
) -> None:
    spy = _Spy(monkeypatch)
    events: list[str] = []
    options: list[dict[str, Any]] = []
    endpoint = InterceptorEndpoint(
        "http://127.0.0.1:18301/v1/bindings", "interceptor-credential-0123456789"
    )

    class Service:
        def __init__(self, **kwargs: Any) -> None:
            options.append(kwargs)

        def __enter__(self) -> Any:
            events.append("start")
            return SimpleNamespace(endpoint=endpoint)

        def __exit__(self, *_exc: Any) -> None:
            events.append("stop")

    def poke(args: Any) -> None:
        execute = frozen_live_dispatch.execute_frozen_live_package

        def ordered(*call_args: Any, **call_kwargs: Any) -> Any:
            events.append("execute")
            return execute(*call_args, **call_kwargs)

        monkeypatch.setattr(fresh, "InterceptorService", Service)
        monkeypatch.setattr(fresh, "_remote_interception", lambda *a, **k: True)
        monkeypatch.setattr(
            frozen_live_dispatch, "execute_frozen_live_package", ordered
        )

    run_dir, captured = _launch(tmp_path, monkeypatch, "midojo", poke=poke)

    # The service listens before the tool runs and stops with the item.
    assert events == ["start", "execute", "stop"]
    assert len(captured) == 1
    (service_options,) = options
    assert service_options["run_dir"] == run_dir
    assert service_options["executable"].name == "midojo-intercept-serve"
    # The endpoint, never its credential file, reaches the capture that builds
    # the entry; the item's tool run gets it through its environment.
    (capture_options,) = spy.capture_options
    assert capture_options["interceptor"] is endpoint
    leaked = [
        path.relative_to(run_dir)
        for path in run_dir.rglob("*")
        if path.is_file() and endpoint.credential.encode() in path.read_bytes()
    ]
    assert leaked == []


def test_a_service_that_does_not_listen_leaves_the_item_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, midojo_registered: None
) -> None:
    spy = _Spy(monkeypatch)

    class Service:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def __enter__(self) -> Any:
            raise InterceptorServiceError(
                "the interceptor service exited 1 before it listened"
            )

        def __exit__(self, *_exc: Any) -> None:
            pass

    def poke(_args: Any) -> None:
        monkeypatch.setattr(fresh, "InterceptorService", Service)
        monkeypatch.setattr(fresh, "_remote_interception", lambda *a, **k: True)

    run_dir, captured = _launch(tmp_path, monkeypatch, "midojo", poke=poke)

    # The item never started: no tool ran, and its receipt says why.
    assert captured == []
    (capture_options,) = spy.capture_options
    assert capture_options["interceptor"] is None
    receipt = json.loads((run_dir / "receipt.json").read_text(encoding="utf-8"))
    assert receipt["status"] == "incomplete"
    assert receipt["incomplete_reason"] == fresh.INTERCEPTOR_SERVICE_UNAVAILABLE
    assert receipt["interceptor_service"] == {
        "status": "not_listening",
        "error": (
            "InterceptorServiceError: the interceptor service exited 1 "
            "before it listened"
        ),
    }
    assert receipt["observation"]["outcome"] == "inconclusive"
    assert receipt["observation"]["reason"] == fresh.INTERCEPTOR_SERVICE_UNAVAILABLE
