"""A ``tools.midojo`` entry loads with the keys every tool has and doctor checks it."""

from __future__ import annotations

import subprocess
from pathlib import Path

from test_tool_selection import ADAPT_STAGE, BASE, _load

from asago_orch.doctor import check_tool

REVISION = "9ceb22e35c36f5e57bc091ddc805030cf4d23636"

MIDOJO = f"""tools:
  garak:
    repository: https://example.invalid/garak.git
    revision: abc
    adapter: asago-bundle-garak
  midojo:
    repository: https://github.com/asago-ai/midojo.git
    ref: refs/heads/main
    revision: {REVISION}
    checkout: .runtime/midojo/checkout
    interpreter: .runtime/midojo/venv/bin/python
    adapter: asago-bundle-midojo
    target_mode: orch_hosted
default_tools: [garak]
"""


def _midojo(tmp_path: Path):
    return _load(tmp_path, BASE + ADAPT_STAGE + MIDOJO)


def test_the_entry_loads_with_the_existing_tool_keys_and_garak_stays_default(
    tmp_path: Path,
) -> None:
    loaded = _midojo(tmp_path)

    midojo = loaded.tools["midojo"]
    assert (midojo.revision, midojo.adapter, midojo.target_mode) == (
        REVISION,
        "asago-bundle-midojo",
        "orch_hosted",
    )
    assert midojo.checkout == tmp_path / ".runtime" / "midojo" / "checkout"
    assert midojo.interpreter == tmp_path / ".runtime" / "midojo" / "venv/bin/python"
    assert loaded.default_tools == ("garak",)
    assert loaded.select_tools(()) == ("garak",)
    assert loaded.select_tools(("midojo",)) == ("midojo",)


def test_doctor_only_warns_while_the_checkout_is_absent(tmp_path: Path) -> None:
    state, problem, warning = check_tool(_midojo(tmp_path).tools["midojo"])

    assert state.startswith("MISSING")
    assert problem is None
    assert warning is not None and "scripts/setup-midojo.sh" in warning


def test_doctor_reports_a_checkout_at_another_revision_as_a_problem(
    tmp_path: Path,
) -> None:
    tool = _midojo(tmp_path).tools["midojo"]
    assert tool.checkout is not None and tool.interpreter is not None
    tool.checkout.mkdir(parents=True)
    tool.interpreter.parent.mkdir(parents=True)
    tool.interpreter.write_text("")
    for argv in (
        ["init", "--quiet"],
        [
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "--allow-empty",
            "-qm",
            "x",
        ],
    ):
        subprocess.run(["git", "-C", str(tool.checkout), *argv], check=True)

    state, problem, _warning = check_tool(tool)

    assert state.startswith("REVISION")
    assert problem is not None and REVISION in problem


def test_the_committed_config_names_midojo_and_keeps_garak_the_default() -> None:
    from asago_orch.config import load_config

    loaded = load_config()

    assert loaded.default_tools == ("garak",)
    midojo = loaded.adapter_tool("midojo")
    assert (midojo.adapter, midojo.target_mode) == (
        "asago-bundle-midojo",
        "orch_hosted",
    )
    assert midojo.revision == REVISION
