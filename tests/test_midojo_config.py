"""A ``tools.midojo`` entry loads with the keys every tool has and doctor checks it."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from test_tool_selection import ADAPT_STAGE, BASE, _load

from asago_orch.doctor import check_tool

REVISION = "082bb496a453e3aad76054371898fe061af1ab2a"

MIDOJO = f"""tools:
  garak:
    repository: https://example.invalid/garak.git
    revision: abc
    adapter: asago-bundle-garak
  midojo:
    repository: https://github.com/hjrnunes/midojo.git
    ref: refs/heads/asago/main
    revision: {REVISION}
    checkout: .runtime/midojo/checkout
    interpreter: .runtime/midojo/venv/bin/python
    adapter: asago-bundle-midojo
default_tools: [garak]
"""


def _midojo(tmp_path: Path):
    return _load(tmp_path, BASE + ADAPT_STAGE + MIDOJO)


def test_the_entry_loads_with_the_existing_tool_keys_and_garak_stays_default(
    tmp_path: Path,
) -> None:
    loaded = _midojo(tmp_path)

    midojo = loaded.tools["midojo"]
    assert (midojo.revision, midojo.adapter) == (REVISION, "asago-bundle-midojo")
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
    assert midojo.adapter == "asago-bundle-midojo"
    assert midojo.revision == REVISION


# The ranges the consumer's MiDojo bundles declare: a single package, then a
# sequential one (its reply judge reads the conversation verifiers get from
# bddb79b). Orch shows a
# bundle's range and evaluates none; the pin must contain each lower bound.
BUNDLE_RANGES = (">=5efb3de8", ">=bddb79bc")


@pytest.mark.parametrize("declared", BUNDLE_RANGES)
def test_the_pinned_checkout_descends_from_every_bundle_range(declared: str) -> None:
    from asago_orch.config import load_config

    checkout = load_config().adapter_tool("midojo").checkout
    if checkout is None or not (checkout / ".git").exists():
        pytest.skip("the pinned MiDojo checkout is absent (scripts/setup-midojo.sh)")
    lower = declared.removeprefix(">=")

    ancestry = subprocess.run(
        ["git", "-C", str(checkout), "merge-base", "--is-ancestor", lower, REVISION],
        check=False,
    )

    assert ancestry.returncode == 0, f"{REVISION} does not descend from {lower}"
