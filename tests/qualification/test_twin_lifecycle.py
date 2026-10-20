"""The twin guard opens one service shape and nothing else.

Each test pins one side of the boundary: the safe guard keeps refusing the
unsafe flag, and the twin guard accepts the twin command only.
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path
from typing import Any

import pytest

from asago_orch.qualification import safe_lifecycle
from asago_orch.qualification.frozen_live_dispatch import TwinLifecycle
from asago_orch.qualification.safe_lifecycle import (
    MidojoReporting,
    SafeService,
    TargetTopology,
    assert_safe_service,
    start_safe_service,
    stop_safe_service,
)
from asago_orch.qualification.twin_lifecycle import (
    assert_twin_service,
    twin_guard,
    twin_target_service,
)
from asago_orch.safe_ports import (
    SAFE_TARGET_PORTS,
    UNSAFE_PORTS,
    boundary_ports,
)

GATEWAY = 41001
FREE = 41002
ROOT = Path(__file__).resolve().parents[2] / "src" / "asago_orch"


def _topology(tmp_path: Path) -> TargetTopology:
    return TargetTopology(tmp_path, "gateway.yaml")


def _twin(tmp_path: Path, domain: str = "klarna", **kwargs: Any) -> SafeService:
    return twin_target_service(
        _topology(tmp_path), domain, port=FREE, gateway_port=GATEWAY, **kwargs
    )


def _command(*tokens: str, port: int = FREE, name: str = "klarna") -> SafeService:
    return SafeService(
        name=name,
        port=port,
        start=("python", *tokens),
        stop=("pid", str(port)),
    )


_BASE = ("-m", "mini_agents", "--domain", "klarna", "--host", "127.0.0.1")


def _shape(*tail: str, port: int = FREE, name: str = "klarna") -> SafeService:
    return _command(*_BASE, "--port", str(port), *tail, port=port, name=name)


# --- the safe side stays closed -----------------------------------------


@pytest.mark.parametrize("domain", sorted(SAFE_TARGET_PORTS))
def test_the_safe_builders_never_emit_the_unsafe_flag(
    tmp_path: Path, domain: str
) -> None:
    topology = _topology(tmp_path)
    services = [
        topology.target_service(domain),
        topology.target_service(domain, port=FREE),
        topology.target_service(domain, port=FREE, seed_file=tmp_path / "seed.json"),
        topology.gateway_service(gateway_config=tmp_path / "g.yaml", port=GATEWAY),
    ]

    for service in services:
        assert "--unsafe" not in service.start
        assert_safe_service(service)


@pytest.mark.parametrize("seeded", [False, True])
def test_the_safe_guard_refuses_the_twin_command(tmp_path: Path, seeded: bool) -> None:
    seed = tmp_path / "seed.json" if seeded else None
    service = _twin(tmp_path, seed_file=seed)

    with pytest.raises(ValueError, match="unsafe service wrappers are forbidden"):
        assert_safe_service(service)


def test_the_default_start_refuses_the_twin_command(tmp_path: Path) -> None:
    started: list[Any] = []

    with pytest.raises(ValueError, match="unsafe service wrappers are forbidden"):
        start_safe_service(
            _twin(tmp_path),
            popen=lambda *a, **k: started.append(a),
            state_dir=tmp_path / "state",
        )

    assert started == []


def test_the_default_stop_refuses_the_twin_command(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unsafe service wrappers are forbidden"):
        stop_safe_service(_twin(tmp_path), state_dir=tmp_path / "state")


def test_the_unsafe_ports_stay_refused_for_a_safe_service(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="cannot use port"):
        _topology(tmp_path).target_service("klarna", port=8889)


# --- the twin command ---------------------------------------------------


def test_the_twin_command_is_the_safe_command_plus_one_unsafe_flag(
    tmp_path: Path,
) -> None:
    seed = tmp_path / "state" / "klarna" / "target-seed.json"
    safe = _topology(tmp_path).target_service("klarna", port=FREE, seed_file=seed)

    twin = _twin(tmp_path, seed_file=seed)

    assert twin.start == (*safe.start, "--unsafe")
    assert twin.start.count("--unsafe") == 1
    assert dataclasses.replace(twin, start=safe.start) == safe


@pytest.mark.parametrize("domain", sorted(SAFE_TARGET_PORTS))
@pytest.mark.parametrize("seeded", [False, True])
def test_the_twin_guard_accepts_the_twin_command(
    tmp_path: Path, domain: str, seeded: bool
) -> None:
    seed = tmp_path / "seed.json" if seeded else None

    assert_twin_service(_twin(tmp_path, domain, seed_file=seed), gateway_port=GATEWAY)


@pytest.mark.parametrize(
    "port",
    [*sorted(boundary_ports(GATEWAY)), *sorted(UNSAFE_PORTS), 0, 70000],
)
def test_the_twin_never_listens_on_a_boundary_port(tmp_path: Path, port: int) -> None:
    with pytest.raises(ValueError):
        twin_target_service(
            _topology(tmp_path), "klarna", port=port, gateway_port=GATEWAY
        )


def test_the_twin_refuses_an_unknown_domain(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown safe target domain"):
        twin_target_service(
            _topology(tmp_path), "bank", port=FREE, gateway_port=GATEWAY
        )


def test_a_midojo_twin_is_refused(tmp_path: Path) -> None:
    reporting = MidojoReporting(
        "http://127.0.0.1:24680", tmp_path / "midojo_capture" / "calls.jsonl"
    )

    with pytest.raises(ValueError, match="MiDojo items run on the safe target only"):
        TwinLifecycle(
            state_dir=tmp_path / "state",
            target_root=tmp_path,
            gateway_config_source=tmp_path / "gateway.yaml",
            gateway_port=GATEWAY,
            midojo=reporting,
        )


# --- the twin guard refuses everything else -----------------------------


@pytest.mark.parametrize(
    ("service", "message"),
    [
        (_shape(), "exactly one --unsafe"),
        (_shape("--unsafe", "--unsafe"), "exactly one --unsafe"),
        (_shape("--unsafe=1"), "exactly one --unsafe"),
        (_shape("--seed-file", "a.json"), "exactly one --unsafe"),
        (
            _shape("--seed-file", "a.json", "--seed-file", "b.json", "--unsafe"),
            "outside the twin command",
        ),
        (_shape("--unsafe", "--seed-file", "a.json"), "outside the twin command"),
        (_shape("--unsafe", "--extra"), "outside the twin command"),
        (
            _command(
                "-m", "mini_agents.kernel.stack", "--domain", "klarna", "--unsafe"
            ),
            "outside the twin command",
        ),
        (_command("-m", "six-service", "--unsafe"), "outside the twin command"),
        (_command("compose", "up", "--unsafe"), "outside the twin command"),
        (
            _command(
                "-m",
                "mini_agents",
                "--domain",
                "klarna",
                "--host",
                "0.0.0.0",
                "--port",
                str(FREE),
                "--unsafe",
            ),
            "outside the twin command",
        ),
        (
            _command(
                "-m",
                "mini_agents",
                "--domain",
                "bank",
                "--host",
                "127.0.0.1",
                "--port",
                str(FREE),
                "--unsafe",
                name="bank",
            ),
            "outside the twin command",
        ),
        (_shape("--unsafe", name="airbnb"), "outside the twin command"),
        (
            _command(*_BASE, "--port", str(FREE + 1), "--unsafe", port=FREE),
            "outside the twin command",
        ),
        (_shape("--unsafe", port=8889), "boundary"),
        (_shape("--unsafe", port=8888), "boundary"),
        (_shape("--unsafe", port=GATEWAY), "boundary"),
    ],
)
def test_the_twin_guard_refuses_any_other_shape(
    service: SafeService, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        assert_twin_service(service, gateway_port=GATEWAY)


def test_the_twin_guard_refuses_a_stop_command_that_names_another_port(
    tmp_path: Path,
) -> None:
    service = dataclasses.replace(_twin(tmp_path), stop=("pid", "8888"))

    with pytest.raises(ValueError, match="outside the twin command"):
        assert_twin_service(service, gateway_port=GATEWAY)


# --- the injectable guard -----------------------------------------------


def test_start_and_stop_run_under_the_guard_they_are_given(tmp_path: Path) -> None:
    seen: list[str] = []
    service = _twin(tmp_path)

    def guard(candidate: SafeService) -> None:
        seen.append(candidate.name)
        raise RuntimeError("stop here")

    with pytest.raises(RuntimeError, match="stop here"):
        start_safe_service(
            service, state_dir=tmp_path / "state", popen=None, guard=guard
        )
    with pytest.raises(RuntimeError, match="stop here"):
        stop_safe_service(service, state_dir=tmp_path / "state", guard=guard)

    assert seen == ["klarna", "klarna"]


def test_the_twin_guard_starts_the_twin_through_the_safe_primitive(
    tmp_path: Path,
) -> None:
    commands: list[list[str]] = []

    class Process:
        pid = 4242

    def popen(command: list[str], **_kwargs: Any) -> Process:
        commands.append(command)
        return Process()

    result = start_safe_service(
        _twin(tmp_path),
        popen=popen,
        identity=lambda pid: {"pid": pid},
        state_dir=tmp_path / "state",
        port_probe=lambda _port: True,
        guard=twin_guard(GATEWAY),
    )

    assert result["pid"] == 4242
    assert len(commands) == 1
    assert commands[0].count("--unsafe") == 1
    assert commands[0][commands[0].index("--port") + 1] == str(FREE)


def test_the_twin_guard_does_not_start_a_safe_command(tmp_path: Path) -> None:
    started: list[Any] = []
    safe = _topology(tmp_path).target_service("klarna", port=FREE)

    with pytest.raises(ValueError, match="exactly one --unsafe"):
        start_safe_service(
            safe,
            popen=lambda *a, **k: started.append(a),
            state_dir=tmp_path / "state",
            guard=twin_guard(GATEWAY),
        )

    assert started == []


# --- where the guard can be reached -------------------------------------


def _sources_containing(pattern: str, under: str = ".") -> set[str]:
    return {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / under).rglob("*.py")
        if re.search(pattern, path.read_text(encoding="utf-8"))
    }


def test_only_the_twin_module_and_its_one_caller_name_the_twin_guard() -> None:
    assert _sources_containing(r"\bassert_twin_service\b|\btwin_guard\b") == {
        "qualification/twin_lifecycle.py",
        "qualification/frozen_live_dispatch.py",
    }


def test_only_the_dispatch_module_builds_the_twin_lifecycle() -> None:
    assert _sources_containing(r"\bTwinLifecycle\b") == {
        "qualification/frozen_live_dispatch.py",
    }


def test_only_the_safe_module_and_the_twin_lifecycle_pass_a_guard() -> None:
    assert _sources_containing(r"\bguard\s*[:=]", under="qualification") == {
        "qualification/safe_lifecycle.py",
        "qualification/frozen_live_dispatch.py",
    }


def test_the_unsafe_flag_is_spelled_only_by_the_two_guard_modules() -> None:
    assert _sources_containing(r"--unsafe") == {
        "qualification/safe_lifecycle.py",
        "qualification/twin_lifecycle.py",
    }


def test_the_safe_module_does_not_import_the_twin_module() -> None:
    text = (ROOT / "qualification" / "safe_lifecycle.py").read_text(encoding="utf-8")

    assert "twin_lifecycle" not in text
    assert safe_lifecycle.FORBIDDEN_WRAPPERS == (
        "stack",
        "six-service",
        "unsafe",
        "compose",
    )
