"""scripts/setup-midojo.sh: the planned commands pin one revision and no extras."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "setup-midojo.sh"
REVISION = "9ceb22e35c36f5e57bc091ddc805030cf4d23636"


def dry_run(home: Path, *flags: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), "--dry-run", *flags],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": "/usr/bin:/bin", "MIDOJO_HOME": str(home)},
    )


def planned(home: Path) -> list[str]:
    done = dry_run(home)
    assert done.returncode == 0, done.stderr
    return [line[2:] for line in done.stdout.splitlines() if line.startswith("+ ")]


def test_the_plan_clones_and_checks_out_the_full_pinned_revision(
    tmp_path: Path,
) -> None:
    commands = planned(tmp_path / "midojo")

    checkout = tmp_path / "midojo" / "checkout"
    assert any(
        c.startswith("git clone ") and c.endswith(f" {checkout}") for c in commands
    )
    assert f"git -C {checkout} checkout --detach {REVISION}" in commands


def test_the_plan_builds_a_python_312_environment_and_installs_openai_alone(
    tmp_path: Path,
) -> None:
    commands = planned(tmp_path / "midojo")

    venv = tmp_path / "midojo" / "venv"
    assert f"uv venv --python 3.12 {venv}" in commands
    [install] = [c for c in commands if c.startswith("uv pip install ")]
    assert f"--python {venv}/bin/python" in install
    assert str(tmp_path / "midojo" / "checkout") in install
    assert install.endswith(" openai")


def test_the_plan_names_no_floating_revision_and_no_extra(tmp_path: Path) -> None:
    text = " ".join(planned(tmp_path / "midojo"))

    assert "latest" not in text
    assert "--extra" not in text
    assert "[suites]" not in text
    assert re.findall(r"\b[0-9a-f]{40}\b", text) == [REVISION]


def test_the_plan_imports_the_modules_and_asks_serve_for_help(tmp_path: Path) -> None:
    commands = planned(tmp_path / "midojo")

    venv = tmp_path / "midojo" / "venv"
    assert f'{venv}/bin/python -c "import midojo, openshell, openai"' in commands
    assert f"{venv}/bin/midojo-serve --help" in commands


def test_a_dry_run_creates_nothing_and_an_unknown_flag_is_refused(
    tmp_path: Path,
) -> None:
    home = tmp_path / "midojo"
    dry_run(home)
    refused = dry_run(home, "--bogus")

    assert not home.exists()
    assert refused.returncode == 2
