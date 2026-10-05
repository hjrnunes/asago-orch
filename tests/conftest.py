from __future__ import annotations

import pytest


@pytest.fixture
def fixed_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the stage tests independent of the docker CLI installed on the host."""

    monkeypatch.setattr(
        "asago_orch.run.discover.resolve_docker_path",
        lambda preferred=None: preferred or "/usr/local/bin/docker",
    )
