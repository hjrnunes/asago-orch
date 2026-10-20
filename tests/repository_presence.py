"""Skip a test whose sibling repository checkout is absent from this machine.

A checkout without the sibling repositories beside it cannot run the tests
that read them. Those tests call ``skip_unless_present`` with the repositories
they need; it skips only when a repository directory does not exist, so a
directory that lacks what the test checks still fails the test.
"""

from __future__ import annotations

from collections.abc import Iterable

import pytest
import yaml

from asago_orch.config import ProjectsConfig


def skip_unless_present(config: ProjectsConfig, keys: Iterable[str]) -> None:
    """Skip the calling test when any repository in ``keys`` has no directory.

    The reason names each missing repository, its resolved path, and the
    variable (``path_env`` in the configuration file) that overrides the path.
    """

    __tracebackhide__ = True
    missing = [
        config.repository(key)
        for key in dict.fromkeys(keys)
        if not config.repository(key).path.is_dir()
    ]
    if not missing:
        return
    path_envs = override_variables(config)
    pytest.skip(
        "; ".join(
            f"{repository.key} checkout absent at {repository.path} "
            f"(set {path_envs.get(repository.key) or 'no path_env'} to override)"
            for repository in missing
        )
    )


def override_variables(config: ProjectsConfig) -> dict[str, str | None]:
    """Map each repository key to its ``path_env`` in the configuration file."""

    document = yaml.safe_load(config.source.read_text(encoding="utf-8"))
    return {
        key: entry.get("path_env")
        for key, entry in (document.get("repositories") or {}).items()
    }
