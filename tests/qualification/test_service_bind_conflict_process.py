"""A real process that dies on a taken port is reported as a bind conflict."""

from __future__ import annotations

import functools
import sys
from pathlib import Path

import pytest

from asago_orch.config import TargetEndpoint
from asago_orch.qualification import safe_lifecycle
from asago_orch.qualification.frozen_live_dispatch import SafeOnlyLifecycle
from asago_orch.qualification.safe_lifecycle import ServiceBindConflict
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


DYING_TARGET = """\
import sys
sys.stderr.write("[Errno 48] error while binding: address already in use\\n")
sys.exit(1)
"""


def test_a_target_that_exits_on_a_taken_port_fails_readiness_as_a_conflict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "target"
    (root / "mini_agents").mkdir(parents=True)
    (root / "mini_agents" / "__init__.py").write_text("")
    (root / "mini_agents" / "__main__.py").write_text(DYING_TARGET)
    monkeypatch.setattr(
        safe_lifecycle,
        "start_safe_service",
        functools.partial(
            safe_lifecycle.start_safe_service, port_probe=lambda _port: True
        ),
    )
    lifecycle = SafeOnlyLifecycle(
        state_dir=tmp_path / "state",
        target=_klarna(root),
        target_port=8888,
        gateway_config_source=tmp_path / "gateway.yaml",
        gateway_port=8321,
    )

    try:
        lifecycle.start("klarna", 8888)
    except ServiceBindConflict:
        return
    with pytest.raises(ServiceBindConflict) as caught:
        lifecycle.wait_for_readiness("klarna", 8888)

    assert isinstance(caught.value.__cause__, RuntimeError)
