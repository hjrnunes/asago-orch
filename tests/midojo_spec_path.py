"""MiDojo's spec source, for tests that run its rubric judge in this process.

A run imports the judge (``midojo_spec.rubric_judge``) in the consumer's
interpreter, where the consumer's workspace installs it from the pinned
``midojo-spec``. The tests that call ``oracle_check.detect`` here instead
prepend the spec's source from MiDojo's runtime checkout (``tools.midojo``,
``ASAGO_ORCH_MIDOJO_CHECKOUT`` overrides its path) and skip when that checkout
is absent or predates the judge.

``use_midojo_spec`` is the ``midojo_spec`` fixture in ``conftest.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

SPEC = Path("packages") / "midojo-spec" / "src"


def midojo_spec_source() -> Path | None:
    """Return the spec source directory, or None without a checkout that has it."""

    from asago_orch.config import ConfigError, load_config

    try:
        tool = load_config().tools["midojo"]
    except (ConfigError, KeyError):
        return None
    if tool.checkout is None:
        return None
    source = tool.checkout / SPEC
    if not (source / "midojo_spec" / "rubric_judge.py").is_file():
        return None
    return source


def use_midojo_spec(monkeypatch: pytest.MonkeyPatch) -> None:
    """Put MiDojo's spec on ``sys.path``; skip the test without its checkout."""

    source = midojo_spec_source()
    if source is None:
        pytest.skip("MiDojo's spec checkout with the rubric judge is not available")
    monkeypatch.syspath_prepend(str(source))
