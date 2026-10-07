"""Tests for the doctor check of declared optional extras.

Each test builds a fake interpreter and fake installed distributions under
``tmp_path``. Nothing depends on a real checkout's virtual environment.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from config_keys import CONFIG_KEYS

from asago_orch.__main__ import build_parser, command_doctor
from asago_orch.config import Repository
from asago_orch.extras_check import check_repository_extras


def _install(site: Path, name: str, *, requires=(), extras=()) -> None:
    dist_info = site / f"{name.replace('-', '_')}-1.0.dist-info"
    dist_info.mkdir(parents=True)
    lines = ["Metadata-Version: 2.1", f"Name: {name}", "Version: 1.0"]
    lines += [f"Provides-Extra: {extra}" for extra in extras]
    lines += [f"Requires-Dist: {requirement}" for requirement in requires]
    (dist_info / "METADATA").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _interpreter(tmp_path: Path, site: Path) -> Path:
    script = tmp_path / "fake-python"
    script.write_text(
        f'#!/bin/sh\nPYTHONPATH="{site}" exec "{sys.executable}" "$@"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _repository(tmp_path: Path, site: Path, extras=("scan",)) -> Repository:
    checkout = tmp_path / "checkout"
    checkout.mkdir(exist_ok=True)
    return Repository(
        key="producer",
        package="fakepkg",
        path=checkout,
        interpreter=_interpreter(tmp_path, site),
        extras=tuple(extras),
    )


@pytest.fixture
def site(tmp_path: Path) -> Path:
    path = tmp_path / "site"
    path.mkdir()
    return path


def test_satisfied_extra_passes(tmp_path: Path, site: Path) -> None:
    _install(
        site,
        "fakepkg",
        extras=["scan"],
        requires=['fakedep-alpha>=1; extra == "scan"', "fakedep-base"],
    )
    _install(site, "fakedep-alpha")

    result = check_repository_extras(_repository(tmp_path, site))

    assert result.problems == ()
    assert result.lines == ("  producer   extra scan ok",)


def test_missing_requirement_names_extra_distribution_and_fix(
    tmp_path: Path, site: Path
) -> None:
    _install(
        site,
        "fakepkg",
        extras=["scan"],
        requires=[
            "fakedep_alpha[cli]>=1 ; python_version >= '3.9' and extra == 'scan'",
            'fakedep-beta; extra == "scan"',
            'fakedep-other; extra == "unrelated"',
        ],
    )
    _install(site, "fakedep-beta")

    repository = _repository(tmp_path, site)
    result = check_repository_extras(repository)

    assert len(result.problems) == 1
    problem = result.problems[0]
    assert "producer" in problem
    assert "'scan'" in problem
    assert "fakedep-alpha" in problem
    assert "fakedep-beta" not in problem
    assert "fakedep-other" not in problem
    assert f"'uv sync --locked --extra scan' in {repository.path}" in problem
    assert "MISSING EXTRA scan: fakedep-alpha" in result.lines[0]


def test_unknown_extra_is_a_problem(tmp_path: Path, site: Path) -> None:
    _install(site, "fakepkg", extras=["scan"], requires=[])

    result = check_repository_extras(_repository(tmp_path, site, extras=("nope",)))

    assert len(result.problems) == 1
    assert "'nope'" in result.problems[0]
    assert "not declared" in result.problems[0]


def test_unknown_package_is_a_problem(tmp_path: Path, site: Path) -> None:
    result = check_repository_extras(_repository(tmp_path, site))

    assert len(result.problems) == 1
    assert "'fakepkg' is not installed" in result.problems[0]


def test_extra_name_comparison_normalizes_case_and_separators(
    tmp_path: Path, site: Path
) -> None:
    _install(
        site,
        "fakepkg",
        extras=["Target_Discovery"],
        requires=['fakedep-alpha; extra == "target-discovery"'],
    )
    _install(site, "fakedep-alpha")

    result = check_repository_extras(
        _repository(tmp_path, site, extras=("target-discovery",))
    )

    assert result.problems == ()


def test_no_extras_never_starts_a_subprocess(tmp_path: Path, site: Path) -> None:
    def forbidden(*args, **kwargs):
        raise AssertionError("subprocess started")

    result = check_repository_extras(
        _repository(tmp_path, site, extras=()), run=forbidden
    )

    assert result.problems == ()
    assert result.lines == ()


def test_timeout_is_a_problem(tmp_path: Path, site: Path) -> None:
    def hang(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    result = check_repository_extras(_repository(tmp_path, site), run=hang)

    assert len(result.problems) == 1
    assert "timed out" in result.problems[0]


def test_child_failure_reports_the_last_stderr_line(tmp_path: Path, site: Path) -> None:
    def crash(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, "", "Traceback\nboom\n")

    result = check_repository_extras(_repository(tmp_path, site), run=crash)

    assert len(result.problems) == 1
    assert "extras check failed" in result.problems[0]
    assert result.problems[0].endswith("boom")


def test_unreadable_child_output_is_a_problem(tmp_path: Path, site: Path) -> None:
    def garbled(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, "not json", "")

    result = check_repository_extras(_repository(tmp_path, site), run=garbled)

    assert len(result.problems) == 1
    assert "unreadable" in result.problems[0]


def test_unstartable_interpreter_is_a_problem(tmp_path: Path, site: Path) -> None:
    def refuse(command, **kwargs):
        raise OSError("no such interpreter")

    result = check_repository_extras(_repository(tmp_path, site), run=refuse)

    assert result.problems == (
        "producer: extras check could not start the interpreter: no such interpreter",
    )


def test_extra_without_a_child_result_is_a_problem(tmp_path: Path, site: Path) -> None:
    def silent(command, **kwargs):
        stdout = '{"package_found": true, "extras": {}}'
        return subprocess.CompletedProcess(command, 0, stdout, "")

    result = check_repository_extras(_repository(tmp_path, site), run=silent)

    assert result.problems == ("producer: extras check returned no result for 'scan'",)
    assert result.lines == ("  producer   EXTRA CHECK FAILED scan",)


def _doctor_config(tmp_path: Path, site: Path) -> Path:
    checkout = tmp_path / "checkout"
    checkout.mkdir(exist_ok=True)
    document = {
        "version": 1,
        **CONFIG_KEYS,
        "repositories": {
            "producer": {
                "package": "fakepkg",
                "path": str(checkout),
                "interpreter": str(_interpreter(tmp_path, site)),
                "extras": ["scan"],
            },
            **{
                key: {
                    "package": key,
                    "path": str(checkout),
                    "interpreter": sys.executable,
                }
                for key in ("consumer", "target")
            },
        },
        "contracts": [],
        "stages": [
            {"id": "probe", "owner": "producer", "mode": "subprocess", "argv": ["true"]}
        ],
    }
    config_path = tmp_path / "projects.yaml"
    config_path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return config_path


def test_doctor_fails_when_a_declared_extra_is_missing(
    tmp_path: Path, site: Path, capsys
) -> None:
    _install(
        site, "fakepkg", extras=["scan"], requires=['fakedep-alpha; extra == "scan"']
    )
    args = build_parser().parse_args(
        ["doctor", "--config", str(_doctor_config(tmp_path, site))]
    )

    assert command_doctor(args) == 1

    output = capsys.readouterr().out
    assert "MISSING EXTRA scan: fakedep-alpha" in output
    assert "uv sync --locked --extra scan" in output


def test_doctor_passes_when_a_declared_extra_is_installed(
    tmp_path: Path, site: Path, capsys
) -> None:
    _install(
        site, "fakepkg", extras=["scan"], requires=['fakedep-alpha; extra == "scan"']
    )
    _install(site, "fakedep-alpha")
    args = build_parser().parse_args(
        ["doctor", "--config", str(_doctor_config(tmp_path, site))]
    )

    command_doctor(args)

    output = capsys.readouterr().out
    assert "extra scan ok" in output
    assert "EXTRA" not in output
    assert "extra 'scan'" not in output
