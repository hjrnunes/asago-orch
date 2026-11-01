"""Tests for the free-port range orch draws its service ports from."""

from __future__ import annotations

from pathlib import Path

import pytest

from asago_orch.config import ConfigError
from asago_orch.qualification import safe_lifecycle
from asago_orch.qualification.safe_lifecycle import (
    FREE_PORT_RANGE,
    FREE_PORT_RANGE_ENV,
    free_port_range,
    select_free_port,
)

OVERLAY = "projects.local.yaml"


@pytest.fixture(autouse=True)
def no_range_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's own range out of every test here."""

    monkeypatch.delenv(FREE_PORT_RANGE_ENV, raising=False)


def _config(tmp_path: Path) -> Path:
    """Return a projects configuration path whose directory holds the overlay."""

    config = tmp_path / "config"
    config.mkdir()
    return config / "projects.yaml"


def _overlay(config: Path, document: str) -> None:
    (config.parent / OVERLAY).write_text(document + "\n", encoding="utf-8")


def test_the_shipped_range_is_the_default(tmp_path: Path) -> None:
    assert FREE_PORT_RANGE == (20000, 32767)
    assert free_port_range(_config(tmp_path)) == (20000, 32767)


def test_the_environment_variable_sets_the_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(FREE_PORT_RANGE_ENV, "18300-18399")

    assert free_port_range(_config(tmp_path)) == (18300, 18399)


def test_the_local_overlay_sets_the_range(tmp_path: Path) -> None:
    config = _config(tmp_path)
    _overlay(config, "free_port_range: [18300, 18399]")

    assert free_port_range(config) == (18300, 18399)


def test_the_local_overlay_accepts_the_low_high_text(tmp_path: Path) -> None:
    config = _config(tmp_path)
    _overlay(config, "free_port_range: 18300-18399")

    assert free_port_range(config) == (18300, 18399)


def test_the_environment_wins_over_the_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    _overlay(config, "free_port_range: [18300, 18399]")
    monkeypatch.setenv(FREE_PORT_RANGE_ENV, "18400-18499")

    assert free_port_range(config) == (18400, 18499)


def test_an_overlay_without_the_key_keeps_the_default(tmp_path: Path) -> None:
    config = _config(tmp_path)
    _overlay(config, "safe_gateway_port: 8321")

    assert free_port_range(config) == FREE_PORT_RANGE


@pytest.mark.parametrize(
    "value",
    [
        "abc",
        "18300",
        "18300 - 18399 - 19000",
        # Inverted.
        "18399-18300",
        # Below 1024 needs root.
        "80-2000",
        # Above the port numbers.
        "2000-65536",
        "",
    ],
)
def test_a_malformed_environment_range_names_the_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(FREE_PORT_RANGE_ENV, value)

    with pytest.raises(ConfigError) as raised:
        free_port_range(_config(tmp_path))

    assert FREE_PORT_RANGE_ENV in str(raised.value)


@pytest.mark.parametrize(
    "document",
    [
        "free_port_range: [18399, 18300]",
        "free_port_range: [80, 2000]",
        "free_port_range: [2000, 65536]",
        "free_port_range: [2000]",
        "free_port_range: [2000, 3000, 4000]",
        "free_port_range: abc",
    ],
)
def test_an_invalid_overlay_range_names_the_setting(
    tmp_path: Path, document: str
) -> None:
    config = _config(tmp_path)
    _overlay(config, document)

    with pytest.raises(ConfigError) as raised:
        free_port_range(config)

    assert "free_port_range" in str(raised.value)
    assert OVERLAY in str(raised.value)


def test_an_unreadable_overlay_is_refused_naming_the_file(tmp_path: Path) -> None:
    config = _config(tmp_path)
    _overlay(config, "free_port_range: [18300")

    with pytest.raises(ConfigError) as raised:
        free_port_range(config)

    assert OVERLAY in str(raised.value)


def test_select_free_port_draws_from_the_environment_range(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(FREE_PORT_RANGE_ENV, "18300-18302")

    port = select_free_port(available=lambda candidate: candidate == 18301)

    assert port == 18301


def test_select_free_port_keeps_the_safe_gateway_port_excluded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(FREE_PORT_RANGE_ENV, "8320-8322")

    port = select_free_port(excluded={8321}, available=lambda _candidate: True)

    assert port in {8320, 8322}


def test_select_free_port_prefers_an_explicit_range(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(FREE_PORT_RANGE_ENV, "18300-18399")

    port = select_free_port(port_range=(40000, 40002), available=lambda _port: True)

    assert 40000 <= port <= 40002


def test_select_free_port_reports_the_configured_range_it_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(FREE_PORT_RANGE_ENV, "18300-18301")

    with pytest.raises(RuntimeError, match="no free port in 18300-18301"):
        select_free_port(available=lambda _port: False)


def test_select_free_port_refuses_a_malformed_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(FREE_PORT_RANGE_ENV, "abc")

    with pytest.raises(ConfigError) as raised:
        select_free_port(available=lambda _port: True)

    assert FREE_PORT_RANGE_ENV in str(raised.value)


def test_the_lifecycle_names_the_setting_it_reads() -> None:
    assert safe_lifecycle.FREE_PORT_RANGE_ENV == "ASAGO_ORCH_FREE_PORT_RANGE"
