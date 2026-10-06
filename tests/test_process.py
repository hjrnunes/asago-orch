"""Tests for the shared child-process launcher."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from asago_orch.run.process import launch, prepend_interpreter_bin, run_command


@pytest.mark.parametrize(
    ("interpreter", "path", "drop_all", "expected"),
    [
        (
            "/repo/.venv/bin/python",
            "/usr/bin:/bin",
            True,
            "/repo/.venv/bin:/usr/bin:/bin",
        ),
        (
            "/repo/.venv/bin/python",
            "/repo/.venv/bin:/usr/bin",
            False,
            "/repo/.venv/bin:/usr/bin",
        ),
        (
            "/repo/.venv/bin/python",
            "/repo/.venv/bin:/usr/bin",
            True,
            "/repo/.venv/bin:/usr/bin",
        ),
        ("python3", "/usr/bin:/bin", False, "/usr/bin:/bin"),
        ("python3", "::/usr/bin", True, "::/usr/bin"),
        (Path("/v/bin/python"), "::/usr/bin:", True, "/v/bin:/usr/bin"),
        ("/v/bin/python", "/v/bin:/usr/bin:/v/bin", True, "/v/bin:/usr/bin"),
        ("/v/bin/python", "/v/bin:/usr/bin:/v/bin", False, "/v/bin:/usr/bin:/v/bin"),
        ("/v/bin/python", "", False, "/v/bin"),
    ],
)
def test_prepend_interpreter_bin(interpreter, path, drop_all, expected) -> None:
    assert prepend_interpreter_bin(interpreter, path, drop_all=drop_all) == expected


def test_launch_writes_output_to_the_log_and_returns_the_exit_code(
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "log.txt"
    with log_path.open("w", encoding="utf-8") as log:
        code = launch(
            [sys.executable, "-c", "import os, sys; print(os.getcwd()); sys.exit(3)"],
            cwd=tmp_path,
            env={"PATH": "/usr/bin:/bin"},
            log=log,
            timeout=30,
        )
    assert code == 3
    assert log_path.read_text(encoding="utf-8").strip() == str(tmp_path.resolve())


def test_launch_stops_the_child_and_reraises_on_timeout(tmp_path: Path) -> None:
    with (tmp_path / "log.txt").open("w", encoding="utf-8") as log:
        with pytest.raises(subprocess.TimeoutExpired):
            launch(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                cwd=tmp_path,
                env={},
                log=log,
                timeout=0.2,
            )


def test_run_command_appends_the_command_output_and_exit_code(
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "log.txt"
    log_path.write_text("earlier\n", encoding="utf-8")
    code = run_command(
        [sys.executable, "-c", "import os; print(os.environ['ONLY'])"],
        tmp_path,
        log_path,
        30,
        {"ONLY": "replaced"},
    )
    assert code == 0
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "earlier"
    assert lines[1].startswith(f"$ {sys.executable} -c ")
    assert lines[2:] == ["replaced", "exit code: 0"]


def test_run_command_reports_a_timeout(tmp_path: Path) -> None:
    log_path = tmp_path / "log.txt"
    code = run_command(
        [sys.executable, "-c", "import time; time.sleep(30)"], tmp_path, log_path, 0.2
    )
    assert code == -1
    assert log_path.read_text(encoding="utf-8").endswith(
        "command timed out after 0.2s\n"
    )


def test_run_command_reports_a_command_that_cannot_start(tmp_path: Path) -> None:
    log_path = tmp_path / "log.txt"
    missing = tmp_path / "missing" / "python"
    code = run_command([missing, "-V"], tmp_path, log_path, 5)
    assert code == -1
    assert log_path.read_text(encoding="utf-8").splitlines() == [
        f"$ {missing} -V",
        f"could not start command: [Errno 2] No such file or directory: '{missing}'",
    ]
