"""A ``tools.midojo`` entry loads, and doctor checks its checkout."""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path

import pytest
import yaml
from test_tool_selection import ADAPT_STAGE, BASE, _load

from asago_orch.doctor import check_tool

REPO_ROOT = Path(__file__).resolve().parents[1]


def _committed_midojo_revision() -> str:
    """The MiDojo revision the committed configuration pins, read from the file.

    Reading it keeps this module's fixture and the committed-config test in
    step with each re-pin.
    """

    document = yaml.safe_load(
        (REPO_ROOT / "config" / "projects.yaml").read_text(encoding="utf-8")
    )
    return document["tools"]["midojo"]["revision"]


REVISION = _committed_midojo_revision()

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


def test_the_committed_config_keeps_midojo_a_tool_but_not_a_default() -> None:
    from asago_orch.config import load_config

    loaded = load_config()

    assert loaded.default_tools == ("garak",)
    assert loaded.select_tools(()) == ("garak",)
    assert loaded.select_tools(("midojo",)) == ("midojo",)
    midojo = loaded.adapter_tool("midojo")
    assert midojo.adapter == "asago-bundle-midojo"
    assert midojo.revision == REVISION


# The ranges the consumer's MiDojo documents declare (injection-spec.json's
# tool_revision_range), as its compile names them: the consumer compiles
# every new document into its package envelope against one range, 2a794f3
# (TOOL_REVISION_RANGE), the first revision that reads the document's ID and
# covers the merge, result-record and reply-judge work the earlier ranges
# named. Recorded fixtures keep the range they were written with. Orch shows a
# document's range and evaluates none; the pin must contain each lower bound.
EPISODE_RANGES = (">=2a794f3",)
# The consumer module that names them, under its checkout. The compiler lives in
# the asago-injection-spec member; the MiDojo adapter's modules are shims that
# re-export the names, so the ranges are read from the module that declares them.
EPISODE_COMPILE = Path(
    "packages/asago-injection-spec/src/asago_injection_spec/injection_spec_compile.py"
)


def test_the_episode_ranges_are_the_ones_the_consumers_compile_declares() -> None:
    from asago_orch.config import ConfigError, load_config

    try:
        checkout = load_config().repository("consumer").path
    except ConfigError as exc:
        pytest.skip(f"the consumer checkout is not configured: {exc}")
    source = checkout / EPISODE_COMPILE
    if not source.is_file():
        pytest.skip(f"the consumer checkout has no MiDojo compile: {source}")

    declared = {
        node.targets[0].id: node.value.value
        for node in ast.parse(source.read_text(encoding="utf-8")).body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id.endswith("REVISION_RANGE")
        and isinstance(node.value, ast.Constant)
    }

    assert sorted(declared.values()) == sorted(EPISODE_RANGES), declared


@pytest.mark.parametrize("declared", EPISODE_RANGES)
def test_the_pinned_checkout_descends_from_every_episode_range(declared: str) -> None:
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
