"""Scaffold check: the development environment installs and imports."""

import asago_orch


def test_package_imports() -> None:
    assert asago_orch.__version__ == "0.1.0"
