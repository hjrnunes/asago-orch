"""The launcher feeds a MiDojo control plane for MiDojo items and only for them."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_run_fresh_package_live import (
    _BOUNDARY,
    _arguments,
    _package,
    _patch_execute,
    _patch_revision,
)

from asago_orch.qualification import run_fresh_package_live as fresh
from asago_orch.qualification.boundary.midojo_sink import MidojoSink
from asago_orch.qualification.tool_entry import ToolIdentity


class _Spy:
    """Record what `_run` hands to the boundary services and the capture."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sinks: list[Any] = []
        self.service_ports: list[Any] = []
        self.closed: list[Any] = []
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

        real_close = MidojoSink.close

        def close(sink: MidojoSink) -> None:
            spy.closed.append(sink)
            real_close(sink)

        monkeypatch.setattr(fresh, "BoundaryServices", Boundary)
        monkeypatch.setattr(fresh, "_LiveRunCapture", Capture)
        monkeypatch.setattr(MidojoSink, "close", close)


def _launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str) -> Path:
    _patch_execute(monkeypatch, [])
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
    return run_dir


@pytest.fixture
def midojo_registered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        fresh,
        "make_entry",
        lambda tool, context: SimpleNamespace(
            identity=ToolIdentity(tool, "orch_hosted"),
            requires=lambda package: ["service_port"],
        ),
    )


def test_a_midojo_item_runs_with_a_sink_on_the_service_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, midojo_registered: None
) -> None:
    spy = _Spy(monkeypatch)

    _launch(tmp_path, monkeypatch, "midojo")

    (sink,) = spy.sinks
    (port,) = spy.service_ports
    assert isinstance(sink, MidojoSink)
    assert isinstance(port, int)
    assert sink._client.base_url == f"http://127.0.0.1:{port}"
    assert spy.closed == [sink]


def test_a_garak_item_runs_without_a_sink_or_a_service_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, midojo_registered: None
) -> None:
    spy = _Spy(monkeypatch)

    _launch(tmp_path, monkeypatch, "garak")

    assert spy.sinks == [None]
    assert spy.service_ports == [None]
    assert spy.closed == []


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

    assert control is not None
    assert control.port == 18123
    assert taken == [{18021, 18088}]
    control.sink.close()


def test_a_tool_without_a_control_plane_gets_none() -> None:
    route = SimpleNamespace(gateway_port=1, target_port=2)

    assert fresh._control_plane("garak", route) is None


def test_the_values_use_the_port_the_sink_posts_to(tmp_path: Path) -> None:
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
