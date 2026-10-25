"""A service that dies on a taken port raises a bind conflict, from its own log."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from asago_orch.config import TargetEndpoint
from asago_orch.qualification import safe_lifecycle
from asago_orch.qualification.frozen_live_dispatch import SafeOnlyLifecycle
from asago_orch.qualification.safe_lifecycle import (
    PortInUseError,
    ServiceBindConflict,
)
from asago_orch.qualification.target_launch import TargetLaunch


def _klarna(root: Path) -> TargetLaunch:
    """Return the klarna target as ``python -m mini_agents --port {port}``."""

    endpoint = TargetEndpoint(
        agent_url="http://127.0.0.1:8321/v1",
        mcp_url="http://127.0.0.1:{port}/sse",
        port=8888,
        start=("{python}", "-m", "mini_agents", "--port", "{port}"),
    )
    return TargetLaunch("klarna", endpoint, root, Path(sys.executable))


TAKEN = "ERROR [Errno 48] error while attempting to bind: address already in use\n"


def _lifecycle(tmp_path: Path) -> SafeOnlyLifecycle:
    return SafeOnlyLifecycle(
        state_dir=tmp_path / "state",
        target=_klarna(tmp_path),
        target_port=8888,
        gateway_config_source=tmp_path / "gateway.yaml",
        gateway_port=8321,
    )


def _log(tmp_path: Path, service: str = "klarna") -> Path:
    return tmp_path / "state" / service / "service.log"


class _Dying(SafeOnlyLifecycle):
    """A lifecycle whose process writes ``output`` and fails with ``error``."""

    output = TAKEN
    error: Exception = RuntimeError("process 5 disappeared before identity capture")

    def _start_process(self, definition: Any, **options: Any) -> dict[str, Any]:
        log = options["log_path"]
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a") as handle:
            handle.write(self.output)
        raise self.error


def _dying(tmp_path: Path, **fields: Any) -> _Dying:
    lifecycle = _Dying(
        state_dir=tmp_path / "state",
        target=_klarna(tmp_path),
        target_port=8888,
        gateway_config_source=tmp_path / "gateway.yaml",
        gateway_port=8321,
    )
    for name, value in fields.items():
        setattr(lifecycle, name, value)
    return lifecycle


def test_a_start_that_dies_on_a_taken_port_raises_a_bind_conflict(
    tmp_path: Path,
) -> None:
    lifecycle = _dying(tmp_path)

    with pytest.raises(ServiceBindConflict) as caught:
        lifecycle.start("klarna", 8888)

    assert (caught.value.service, caught.value.port) == ("klarna", 8888)
    assert caught.value.reason == "bind_conflict:klarna:8888"
    assert isinstance(caught.value.__cause__, RuntimeError)
    assert "disappeared before identity capture" in str(caught.value.__cause__)


def test_a_start_that_dies_for_another_reason_keeps_its_own_failure(
    tmp_path: Path,
) -> None:
    lifecycle = _dying(tmp_path, output="Traceback: boom\n")

    with pytest.raises(RuntimeError, match="disappeared before identity capture"):
        lifecycle.start("klarna", 8888)


def test_a_port_that_is_taken_before_the_launch_is_a_bind_conflict(
    tmp_path: Path,
) -> None:
    lifecycle = _dying(tmp_path, output="", error=PortInUseError("klarna", 8888))

    with pytest.raises(ServiceBindConflict):
        lifecycle.start("klarna", 8888)


def test_an_earlier_starts_log_line_does_not_make_a_later_failure_a_conflict(
    tmp_path: Path,
) -> None:
    log = _log(tmp_path)
    log.parent.mkdir(parents=True)
    log.write_text(TAKEN)
    lifecycle = _dying(tmp_path, output="Traceback: boom\n")

    with pytest.raises(RuntimeError, match="disappeared"):
        lifecycle.start("klarna", 8888)


def _readiness_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, exited: bool, output: str
) -> SafeOnlyLifecycle:
    lifecycle = _lifecycle(tmp_path)
    log = _log(tmp_path)
    log.parent.mkdir(parents=True)
    log.write_text(output)
    monkeypatch.setattr(
        safe_lifecycle, "load_persisted_identity", lambda *_a, **_k: {"pid": 77}
    )
    monkeypatch.setattr(
        safe_lifecycle, "wait_for_stopped_process", lambda pid, **_k: exited
    )

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("process 77 disappeared before identity capture")

    monkeypatch.setattr(safe_lifecycle, "wait_for_ports", fail)
    return lifecycle


def test_a_service_that_exits_on_a_taken_port_fails_readiness_as_a_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle = _readiness_failure(tmp_path, monkeypatch, exited=True, output=TAKEN)

    with pytest.raises(ServiceBindConflict) as caught:
        lifecycle.wait_for_readiness("klarna", 8888)

    assert str(caught.value.__cause__).startswith("process 77 disappeared")


@pytest.mark.parametrize(
    ("exited", "output"), [(False, TAKEN), (True, "Traceback: boom\n")]
)
def test_readiness_keeps_its_own_failure_unless_the_exit_and_log_agree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exited: bool, output: str
) -> None:
    lifecycle = _readiness_failure(tmp_path, monkeypatch, exited=exited, output=output)

    with pytest.raises(RuntimeError, match="process 77 disappeared"):
        lifecycle.wait_for_readiness("klarna", 8888)


def test_rebind_moves_one_service_and_the_next_start_logs_a_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[Any] = []

    def record(definition: Any, **options: Any) -> dict[str, Any]:
        started.append((definition.name, definition.port))
        return {"pid": 1, "identity": {"pid": 1}}

    monkeypatch.setattr(safe_lifecycle, "start_safe_service", record)
    lifecycle = _lifecycle(tmp_path)

    lifecycle.start("klarna", 8888)
    assert not _log(tmp_path).exists()
    lifecycle.rebind("klarna", 24001)
    lifecycle.start("klarna", 24001)

    assert started == [("klarna", 8888), ("klarna", 24001)]
    assert _log(tmp_path).read_text() == (
        "asago-orch: restart 2 of klarna on port 24001\n"
    )
    with pytest.raises(ValueError, match="klarna is not allowed on port 8888"):
        lifecycle.start("klarna", 8888)


def test_rebind_moves_the_gateway_port(tmp_path: Path) -> None:
    lifecycle = _lifecycle(tmp_path)

    lifecycle.rebind("gateway", 24002)

    assert lifecycle.gateway_port == 24002
    assert lifecycle.target_port == 8888
