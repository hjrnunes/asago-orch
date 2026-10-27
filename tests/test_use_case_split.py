"""A second use case on a shipped target plans every stage through execute.

The use case names its target; the target config, its port, the seed slots'
carriers and the launcher's ``--target`` come from that target,
so a second use case on klarna plans exactly as klarna does, apart from its own
inputs. The tests plan offline with the shipped stage list and targets; only
the use-case root and the repositories are moved into ``tmp_path``.
"""

from __future__ import annotations

import json
import shlex
import shutil
from pathlib import Path

import pytest
import yaml
from use_case_fixtures import write_use_case

from asago_orch.__main__ import main
from asago_orch.config import load_config
from asago_orch.run.record import recorded_target, recorded_use_case

REPO_ROOT = Path(__file__).resolve().parents[1]
SHIPPED = REPO_ROOT / "config" / "projects.yaml"
STAGES = ("discover", "generate", "author", "adapt", "execute")


def _config(tmp_path: Path) -> Path:
    """Write the shipped config with tmp repositories and a tmp use-case root.

    The use-case root holds ``klarna-disputes`` and ``airbnb-disputes`` beside
    copies of the shipped ``klarna`` and ``airbnb`` use cases.
    """

    document = yaml.safe_load(SHIPPED.read_text(encoding="utf-8"))
    for key, entry in document["repositories"].items():
        path = tmp_path / "repositories" / key
        path.mkdir(parents=True)
        entry["path"] = str(path)
        entry.pop("path_env", None)
    document["targets"] = {"root": str(REPO_ROOT / "data" / "targets")}
    document["use_cases"] = {"root": "data/use-cases"}
    data = tmp_path / "data"
    shipped = load_config(SHIPPED)
    for key in ("klarna", "airbnb"):
        use_case = shipped.use_case(key)
        declarations = use_case.target.declaration.tools_list.parent
        relative = declarations.relative_to(shipped.repository("target").path.resolve())
        shutil.copytree(declarations, tmp_path / "repositories" / "target" / relative)
        contents = {
            name: path.read_text("utf-8") for name, path in use_case.inputs.items()
        }
        write_use_case(data, key, target=key, contents=contents)
        write_use_case(data, f"{key}-disputes", target=key)
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def _plan(config: Path, use_case: str, capsys, *flags: str) -> dict[str, list[str]]:
    """Plan ``use_case`` through execute; return each stage's commands."""

    code = main(
        [
            "plan",
            "--config",
            str(config),
            *(flags or ("--use-case", use_case)),
            "--to",
            "execute",
            "--runs-dir",
            str(config.parent.parent / "runs"),
            "--run-id",
            "planned",
        ]
    )
    output = capsys.readouterr().out
    assert code == 0, output
    commands: dict[str, list[str]] = {}
    for line in output.splitlines():
        parts = line.split(maxsplit=3)
        if len(parts) == 4 and parts[0] == "ok":
            commands[parts[1]] = shlex.split(parts[3])
    assert tuple(commands) == STAGES, output
    return commands


def _value(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


@pytest.fixture
def config(tmp_path: Path) -> Path:
    return _config(tmp_path)


@pytest.mark.parametrize(
    ("use_case", "target", "port"),
    [("klarna-disputes", "klarna", "8888"), ("airbnb-disputes", "airbnb", "8890")],
)
def test_a_second_use_case_plans_through_execute_against_its_target(
    config: Path, capsys, use_case: str, target: str, port: str
) -> None:
    commands = _plan(config, use_case, capsys)

    discover = commands["discover"]
    assert _value(discover, "--target-config") == str(
        REPO_ROOT / "data" / "targets" / target / "target.yaml"
    )
    assert _value(discover, "--port") == port
    assert _value(discover, "--server-url") == f"http://127.0.0.1:{port}/sse"
    assert _value(discover, "--query-text-file") == str(
        config.parent.parent / "data" / "use-cases" / use_case / "use-case.txt"
    )
    assert _value(commands["execute"], "--target") == target
    assert _value(commands["author"], "--runtime-contract") == str(
        REPO_ROOT / "data" / "targets" / target / "runtime-contract.json"
    )
    use_case_dir = config.parent.parent / "data" / "use-cases" / use_case
    generate = commands["generate"]
    assert _value(generate, "--use-case") == f"@{use_case_dir / 'use-case.txt'}"
    assert _value(generate, "--qualification-facts") == str(
        use_case_dir / "qualification-facts.yaml"
    )


@pytest.mark.parametrize("target", ["klarna", "airbnb"])
def test_a_second_use_case_differs_from_its_targets_own_only_in_its_inputs(
    config: Path, capsys, target: str
) -> None:
    own = _plan(config, target, capsys)
    second = _plan(config, f"{target}-disputes", capsys)

    def normalized(commands: dict[str, list[str]], use_case: str):
        return {
            stage: [part.replace(f"/use-cases/{use_case}/", "/<UC>/") for part in argv]
            for stage, argv in commands.items()
        }

    assert normalized(second, f"{target}-disputes") == normalized(own, target)


def test_target_selects_the_use_case_of_that_id(config: Path, capsys) -> None:
    by_use_case = _plan(config, "klarna", capsys)

    assert _plan(config, "klarna", capsys, "--target", "klarna") == by_use_case


def test_a_run_record_names_the_use_case_and_its_target(config: Path, capsys) -> None:
    runs = config.parent.parent / "runs"
    code = main(
        [
            "run",
            "--config",
            str(config),
            "--use-case",
            "klarna-disputes",
            "--to",
            "execute",
            "--dry-run",
            "--runs-dir",
            str(runs),
            "--run-id",
            "dry",
        ]
    )
    capsys.readouterr()

    assert code == 0
    document = json.loads((runs / "dry" / "run.json").read_text(encoding="utf-8"))
    assert document["use_case"]["id"] == "klarna-disputes"
    assert set(document["use_case"]["files"]) == {
        "klarna-disputes/use-case.yaml",
        "klarna-disputes/use-case.txt",
        "klarna-disputes/risk-extraction.json",
        "klarna-disputes/sssom.tsv",
        "klarna-disputes/qualification-facts.yaml",
    }
    assert document["target"]["id"] == "klarna"
    assert set(document["target"]["files"]) == {
        "klarna/target.yaml",
        "klarna/runtime-contract.json",
    }
    # The target checkout may carry value facts beside the two.
    assert set(document["target"]["declarations"]["files"]) - {"value-facts.json"} == {
        "tools-list.json",
        "runtime-spec.yaml",
    }


def test_both_flags_together_are_refused(config: Path, capsys) -> None:
    with pytest.raises(SystemExit):
        main(
            [
                "plan",
                "--config",
                str(config),
                "--use-case",
                "klarna-disputes",
                "--target",
                "klarna",
            ]
        )

    assert "not allowed with argument" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("document", "use_case", "target"),
    [
        (
            {"use_case": {"id": "klarna-disputes"}, "target": {"id": "klarna"}},
            "klarna-disputes",
            "klarna",
        ),
        # A record from before use cases names only the bundle key.
        ({"target": {"id": "klarna"}}, "klarna", "klarna"),
        ({"target": None}, None, None),
        ({"use_case": None, "target": {"id": "klarna"}}, None, "klarna"),
    ],
)
def test_a_run_record_reads_its_use_case_and_target(
    document: dict, use_case: str | None, target: str | None
) -> None:
    assert recorded_use_case(document) == use_case
    assert recorded_target(document) == target
