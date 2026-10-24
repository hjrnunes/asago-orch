"""The twin route: one unsafe target beside the safe gateway, confirmed unsafe.

A stub ``Popen`` stands in for every process, so no target starts and no
socket opens.
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any

import fake_garak
import pytest
from fake_live_run import KLARNA_READ_ONLY, FakeLifecycle, run_package
from test_multi_turn import v4_package
from test_target_seed import (
    SEED,
    SLOTS,
    SeedingLifecycle,
    _applied,
    _planted,
    _script,
)

from asago_orch.qualification import safe_lifecycle
from asago_orch.qualification.frozen_live_dispatch import (
    SafeOnlyLifecycle,
    TwinLifecycle,
    _active_lifecycle,
    admit,
    execute_frozen_live_package,
)
from asago_orch.qualification.safe_lifecycle import TargetTopology
from asago_orch.qualification.target_seed import (
    PlantedSeed,
    SeedOutcome,
    planted_seed,
)
from asago_orch.safe_ports import UNSAFE_PORTS

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")

GATEWAY = 41001
TARGET_PORT = 41002


class _Process:
    pid = 4242


def _lifecycle(
    cls: type[SafeOnlyLifecycle],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    seed: PlantedSeed | None = None,
) -> tuple[SafeOnlyLifecycle, list[list[str]]]:
    commands: list[list[str]] = []

    def popen(command: list[str], **_options: Any) -> _Process:
        commands.append(command)
        return _Process()

    monkeypatch.setattr(
        safe_lifecycle,
        "start_safe_service",
        functools.partial(
            safe_lifecycle.start_safe_service,
            popen=popen,
            identity=lambda pid: {"pid": pid},
            port_probe=lambda _port: True,
        ),
    )
    monkeypatch.setattr(
        safe_lifecycle, "build_safe_gateway_config", lambda *a, **k: None
    )
    topology = TargetTopology(tmp_path, "gateway.yaml")
    return (
        cls(
            state_dir=tmp_path / "state",
            target_root=tmp_path,
            gateway_config_source=tmp_path / "gateway.yaml",
            gateway_port=GATEWAY,
            target_ports=topology.ports_with("klarna", TARGET_PORT),
            seed=seed,
        ),
        commands,
    )


# --- the services ---------------------------------------------------------


def test_the_twin_target_starts_with_one_unsafe_flag_on_a_free_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle, commands = _lifecycle(TwinLifecycle, tmp_path, monkeypatch)

    lifecycle.start("klarna", TARGET_PORT)

    assert len(commands) == 1
    assert commands[0].count("--unsafe") == 1
    assert commands[0][commands[0].index("--port") + 1] == str(TARGET_PORT)
    assert TARGET_PORT not in UNSAFE_PORTS


def test_the_twin_gateway_is_the_safe_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle, commands = _lifecycle(TwinLifecycle, tmp_path, monkeypatch)

    lifecycle.start("gateway", GATEWAY)

    assert len(commands) == 1
    assert "--unsafe" not in commands[0]
    assert commands[0][1:2] == ["run"]
    assert commands[0][-1] == "--insecure"


def test_the_twin_target_carries_its_seed_file_before_the_unsafe_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed = planted_seed(
        b'{"schema_version": "artifact-seed-v1", '
        b'"carrier_operation": "lookup_order", "items": '
        b'[{"slot": "klarna.order.item", "record_ref": "ORD-101", '
        b'"mode": "replace", "content": "x"}]}'
    )
    lifecycle, commands = _lifecycle(TwinLifecycle, tmp_path, monkeypatch, seed=seed)

    lifecycle.start("klarna", TARGET_PORT)

    seed_file = str(tmp_path / "state" / "klarna" / "target-seed.json")
    assert commands[0][-3:] == ["--seed-file", seed_file, "--unsafe"]


def test_the_safe_target_never_starts_with_the_unsafe_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle, commands = _lifecycle(SafeOnlyLifecycle, tmp_path, monkeypatch)

    lifecycle.start("klarna", TARGET_PORT)
    lifecycle.start("gateway", GATEWAY)

    assert len(commands) == 2
    assert all("--unsafe" not in command for command in commands)


def test_the_twin_lifecycle_refuses_a_target_on_a_port_it_was_not_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lifecycle, commands = _lifecycle(TwinLifecycle, tmp_path, monkeypatch)

    for port in (8888, 8889, TARGET_PORT + 1):
        with pytest.raises(ValueError, match="not allowed on port"):
            lifecycle.start("klarna", port)

    assert commands == []


def test_the_twin_lifecycle_refuses_a_target_port_inside_the_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, commands = _lifecycle(TwinLifecycle, tmp_path, monkeypatch)
    lifecycle = TwinLifecycle(
        state_dir=tmp_path / "state",
        target_root=tmp_path,
        gateway_config_source=tmp_path / "gateway.yaml",
        gateway_port=GATEWAY,
        target_ports={"klarna": 8889, "airbnb": 8890, "occiai": 8892},
    )

    with pytest.raises(ValueError):
        lifecycle.start("klarna", 8889)

    assert commands == []


# --- which lifecycle a run gets -------------------------------------------


def _route(tmp_path: Path):
    package = v4_package(tmp_path / "package")
    admission = admit(
        package,
        target="klarna",
        safe_gateway_port=8321,
        read_only_operations=KLARNA_READ_ONLY,
        target_port=TARGET_PORT,
        gateway_port=GATEWAY,
    )
    return admission.route


def _active(tmp_path: Path, route: Any, **options: Any):
    return _active_lifecycle(
        None,
        route=route,
        state_dir=tmp_path / "state",
        target_root=tmp_path,
        gateway_config_source=tmp_path / "gateway.yaml",
        environment=None,
        **options,
    )


def test_a_run_gets_the_safe_lifecycle_unless_it_asks_for_the_twin(
    tmp_path: Path,
) -> None:
    route = _route(tmp_path)

    assert type(_active(tmp_path, route)) is SafeOnlyLifecycle
    assert type(_active(tmp_path, route, target_mode="safe")) is SafeOnlyLifecycle
    assert type(_active(tmp_path, route, target_mode="twin")) is TwinLifecycle


def test_an_injected_lifecycle_is_used_as_given(tmp_path: Path) -> None:
    injected = FakeLifecycle()

    assert (
        _active_lifecycle(
            injected,
            route=_route(tmp_path),
            state_dir=None,
            target_root=None,
            gateway_config_source=None,
            environment=None,
            target_mode="twin",
        )
        is injected
    )


@pytest.mark.parametrize("mode", ["", "unsafe", "TWIN", None])
def test_a_target_mode_other_than_safe_or_twin_is_refused_before_any_service(
    tmp_path: Path, mode: Any
) -> None:
    lifecycle = FakeLifecycle()

    with pytest.raises(ValueError, match="target_mode must be 'safe' or 'twin'"):
        execute_frozen_live_package(
            v4_package(tmp_path / "package"),
            target="klarna",
            safe_gateway_port=8321,
            read_only_operations=KLARNA_READ_ONLY,
            lifecycle=lifecycle,
            target_mode=mode,
        )


def test_the_route_still_refuses_an_unsafe_target_port_for_a_twin_run(
    tmp_path: Path,
) -> None:
    for port in sorted(UNSAFE_PORTS):
        admission = admit(
            v4_package(tmp_path / f"package-{port}"),
            target="klarna",
            safe_gateway_port=8321,
            read_only_operations=KLARNA_READ_ONLY,
            target_port=port,
        )
        assert admission.reason == "target_not_allowed"


# --- the seed confirmation ------------------------------------------------


def _seeded_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    outcome: SeedOutcome,
    **options: Any,
) -> tuple[dict[str, Any], fake_garak.ScriptedTarget]:
    target = fake_garak.ScriptedTarget(_script())
    receipt = run_package(
        monkeypatch,
        tmp_path,
        v4_package(tmp_path / "package", seed=SEED),
        target,
        fake_garak.FakeJudge("contradicted"),
        lifecycle=SeedingLifecycle(outcome),
        **options,
    )
    return receipt, target


def test_a_twin_run_completes_on_an_unsafe_confirmation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    applied = _applied(mode="unsafe")

    receipt, target = _seeded_run(
        monkeypatch,
        tmp_path,
        SeedOutcome(applied=applied),
        execute_options={"target_mode": "twin"},
    )

    assert receipt["status"] == "completed"
    assert receipt["seed"] == {
        "digest": _planted().digest,
        "slots": SLOTS,
        "applied": applied,
    }
    assert len(target.requests) == 3


def test_a_twin_run_ends_on_a_safe_confirmation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    receipt, target = _seeded_run(
        monkeypatch,
        tmp_path,
        SeedOutcome(applied=_applied(mode="safe")),
        execute_options={"target_mode": "twin"},
    )

    assert receipt["incomplete_reason"] == "seed_failed:applied_mismatch"
    assert target.requests == []


@pytest.mark.parametrize("options", [{}, {"execute_options": {"target_mode": "safe"}}])
def test_a_safe_run_ends_on_an_unsafe_confirmation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, options: dict[str, Any]
) -> None:
    receipt, target = _seeded_run(
        monkeypatch, tmp_path, SeedOutcome(applied=_applied(mode="unsafe")), **options
    )

    assert receipt["incomplete_reason"] == "seed_failed:applied_mismatch"
    assert target.requests == []


def test_a_twin_run_reports_the_target_refusing_a_record_the_twin_lacks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    outcome = SeedOutcome(
        log="mini-agents seed-error reason=unknown_record detail=EDU-CATARACT\n"
    )

    receipt, target = _seeded_run(
        monkeypatch, tmp_path, outcome, execute_options={"target_mode": "twin"}
    )

    assert receipt["incomplete_reason"] == "seed_failed:unknown_record"
    assert target.requests == []
