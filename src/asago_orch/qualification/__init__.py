"""Qualification runtime, discovery, and detector tooling."""

import os
from pathlib import Path


def orch_root() -> Path:
    """Return the explicit orch checkout root for qualification resources.

    The stage subprocesses run with the checkout as their working directory.
    ``ASAGO_ORCH_ROOT`` supports installed-package and operator invocations
    that start elsewhere; the config sentinel prevents a package-location
    depth assumption.
    """

    override = os.environ.get("ASAGO_ORCH_ROOT")
    if override:
        root = Path(override).expanduser().resolve()
        if (root / "config" / "projects.yaml").is_file():
            return root
        raise RuntimeError(f"ASAGO_ORCH_ROOT is not an orch checkout: {root}")

    candidates = [Path.cwd(), *Path.cwd().parents]
    source = Path(__file__).resolve()
    candidates.extend(source.parents)
    for candidate in dict.fromkeys(candidates):
        if (candidate / "config" / "projects.yaml").is_file():
            return candidate
    raise RuntimeError(
        "could not locate the orch checkout; run from asago-orch or set ASAGO_ORCH_ROOT"
    )


__all__ = ["orch_root"]
