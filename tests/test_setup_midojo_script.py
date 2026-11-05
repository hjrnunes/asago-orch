"""scripts/setup-midojo.sh plans the commands tools.midojo names, at one revision."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from asago_orch.config import load_config

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "setup-midojo.sh"
TOOL = load_config().tools["midojo"]
REVISION = TOOL.revision


def dry_run(
    home: Path,
    *flags: str,
    source: str | None = None,
    cwd: Path = REPO_ROOT,
) -> subprocess.CompletedProcess[str]:
    env = {
        key: os.environ[key]
        for key in ("PATH", "HOME", "TMPDIR", "UV_CACHE_DIR")
        if key in os.environ
    }
    env["ASAGO_ORCH_MIDOJO_CHECKOUT"] = str(home / "checkout")
    env["ASAGO_ORCH_MIDOJO_PYTHON"] = str(home / "venv" / "bin" / "python")
    if source is not None:
        env["MIDOJO_SOURCE"] = source
    return subprocess.run(
        ["bash", str(SCRIPT), "--dry-run", *flags],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=cwd,
    )


def planned(home: Path) -> list[str]:
    done = dry_run(home)
    assert done.returncode == 0, done.stderr
    return [line[2:] for line in done.stdout.splitlines() if line.startswith("+ ")]


def test_the_config_pins_midojo_to_a_full_sha() -> None:
    assert re.fullmatch(r"[0-9a-f]{40}", REVISION)
    assert TOOL.repository == "https://github.com/hjrnunes/midojo.git"


def test_the_script_holds_neither_the_url_nor_the_pin() -> None:
    text = SCRIPT.read_text(encoding="utf-8")

    assert REVISION not in text
    assert TOOL.repository not in text
    assert not re.findall(r"\b[0-9a-f]{40}\b", text)


def test_the_plan_clones_and_checks_out_the_configured_revision(
    tmp_path: Path,
) -> None:
    commands = planned(tmp_path / "midojo")

    checkout = tmp_path / "midojo" / "checkout"
    assert f"git clone --quiet {TOOL.repository} {checkout}" in commands
    assert f"git -C {checkout} checkout --detach {REVISION}" in commands


def test_the_plan_builds_a_python_312_environment_and_installs_openai_alone(
    tmp_path: Path,
) -> None:
    commands = planned(tmp_path / "midojo")

    venv = tmp_path / "midojo" / "venv"
    assert f"uv venv --python 3.12 {venv}" in commands
    [install] = [c for c in commands if c.startswith("uv pip install ")]
    assert f"--python {venv}/bin/python" in install
    checkout = tmp_path / "midojo" / "checkout"
    # The SDK's mcp extra: the host interceptor's MCP mirror runs on fastmcp.
    assert f" {checkout} {checkout}/interception/python-sdk[mcp] openai" in install
    assert install.endswith(" openai")


def test_the_plan_rebuilds_both_midojo_packages_from_the_checkout(
    tmp_path: Path,
) -> None:
    commands = planned(tmp_path / "midojo")

    [install] = [c for c in commands if c.startswith("uv pip install ")]
    assert "--reinstall-package midojo " in install
    assert "--reinstall-package midojo-sdk " in install


def test_the_plan_names_no_floating_revision_and_no_extra(tmp_path: Path) -> None:
    text = " ".join(planned(tmp_path / "midojo"))

    assert "latest" not in text
    assert "--extra" not in text
    assert "[suites]" not in text
    assert set(re.findall(r"\b[0-9a-f]{40}\b", text)) == {REVISION}


def test_the_plan_imports_the_modules_and_asks_serve_for_help(tmp_path: Path) -> None:
    commands = planned(tmp_path / "midojo")

    venv = tmp_path / "midojo" / "venv"
    assert (
        f'{venv}/bin/python -c "import midojo.injection_spec, '
        "midojo.interception_host, "
        "midojo.verifiers.judge, midojo_sdk.injection, midojo_sdk.mcp, "
        'midojo_sdk.rubric_judge, openshell, openai"' in commands
    )
    assert f"{venv}/bin/midojo-serve --help" in commands


def test_a_dry_run_creates_nothing_and_an_unknown_flag_is_refused(
    tmp_path: Path,
) -> None:
    home = tmp_path / "midojo"
    dry_run(home)
    refused = dry_run(home, "--bogus")

    assert not home.exists()
    assert refused.returncode == 2


def test_a_relative_source_names_the_callers_clone_not_the_checkouts(
    tmp_path: Path,
) -> None:
    """``MIDOJO_SOURCE=../midojo`` from a lane's checkout clones that clone.

    The script changes to the repository root before it plans the clone, so a
    relative source kept as it came would resolve against the root, not
    against the directory the caller ran it from.
    """

    caller = tmp_path / "workspace" / "asago-orch"
    caller.mkdir(parents=True)
    done = dry_run(tmp_path / "home", source="../midojo", cwd=caller)

    assert done.returncode == 0, done.stderr
    (clone,) = [line for line in done.stdout.splitlines() if "git clone " in line]
    # "+ git clone --quiet <source> <checkout>"
    source = clone.split()[4]
    expected = tmp_path / "workspace" / "midojo"
    assert os.path.realpath(source) == os.path.realpath(expected)
    assert Path(source).is_absolute()


def test_an_absolute_source_is_cloned_as_it_is(tmp_path: Path) -> None:
    clone = tmp_path / "elsewhere" / "midojo"
    done = dry_run(tmp_path / "home", source=str(clone), cwd=tmp_path)

    assert done.returncode == 0, done.stderr
    assert f"+ git clone --quiet {clone} {tmp_path / 'home' / 'checkout'}" in (
        done.stdout
    )
