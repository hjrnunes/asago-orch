from __future__ import annotations

import os
import shlex
from pathlib import Path

import pytest

from asago_orch.config import ConfigError, Stage
from asago_orch.gold_guard import GoldGuardError, GoldLeakError
from asago_orch.gold_policy import (
    names_gold,
    reads_gold,
    settings_name_gold,
    value_reaches_gold,
)
from asago_orch.run.record import RunRecordError
from asago_orch.run.status import blocked_kind


@pytest.mark.parametrize(
    ("stage_id", "expected"),
    [("score", True), ("generate", False), ("author", False), ("Score", False)],
)
def test_only_the_score_stage_reads_gold(stage_id: str, expected: bool) -> None:
    assert reads_gold(stage_id) is expected
    assert Stage(id=stage_id, owner="orch", mode="in_process", argv=()).reads_gold is (
        expected
    )


def test_names_gold_finds_the_placeholder_in_any_template() -> None:
    assert names_gold(["python", "--gold={gold}/answers"])
    assert not names_gold(["python", "data/gold"])
    assert not names_gold([])


@pytest.mark.parametrize(
    ("settings", "strings", "expected"),
    [
        ({"gold_sets": {}}, [], True),
        ({"path": "{gold}/x"}, ["{gold}/x"], True),
        ({"path": "data/gold"}, ["data/gold"], False),
        ({}, [], False),
    ],
)
def test_settings_name_gold(settings, strings, expected: bool) -> None:
    assert settings_name_gold(settings, strings) is expected


@pytest.mark.parametrize(
    ("value", "reaches"),
    [
        ("--gold={gold}/answers", True),
        ("/work/repo/data/gold/answer.yaml", True),
        ("data/gold/answer.yaml", True),
        ("../repo/data/gold", True),
        ("data/other.txt", False),
        ("/elsewhere/notes.txt", False),
        ("plain-value", False),
    ],
)
def test_value_reaches_gold(tmp_path: Path, value: str, reaches: bool) -> None:
    repo = tmp_path / "repo"
    gold = repo / "data" / "gold"
    gold.mkdir(parents=True)
    value = value.replace("/work/repo", str(repo))

    assert value_reaches_gold(value, gold, (repo, repo / "config")) is reaches


def test_value_reaches_gold_through_a_symlink(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    gold = repo / "data" / "gold"
    gold.mkdir(parents=True)
    (tmp_path / "link").symlink_to(gold)

    assert value_reaches_gold(str(tmp_path / "link" / "x"), gold, (repo,))


def _linked_gold(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Return a repository, its gold directory, and an outside link to gold."""

    repo = tmp_path / "repo"
    gold = repo / "data" / "gold"
    gold.mkdir(parents=True)
    link = tmp_path / "elsewhere" / "link"
    link.parent.mkdir()
    link.symlink_to(gold)
    return repo, gold, link


@pytest.mark.parametrize(
    "template",
    [
        "--input={link}",
        "--paths=a" + os.pathsep + "{link}",
        "x" + os.pathsep + "{link}",
        "{joined}",
        "{joined_option}",
        "python -c 'unbalanced {link}",
        'python "unbalanced {link}',
        "run --x=a" + os.pathsep + "b {link}/miniklarna",
    ],
)
def test_value_reaches_gold_through_a_link_inside_the_value(
    tmp_path: Path, template: str
) -> None:
    repo, gold, link = _linked_gold(tmp_path)
    value = template.format(
        link=link,
        joined=shlex.join(["python", "-m", "tool", "--out", "x y", str(link)]),
        joined_option=shlex.join(["python", "-m", "tool", f"--dir={link}"]),
    )

    assert value_reaches_gold(value, gold, (repo,))


def test_value_reaches_gold_through_a_relative_link_in_a_path_list(
    tmp_path: Path,
) -> None:
    repo, gold, _ = _linked_gold(tmp_path)
    (repo / "alias").symlink_to(gold)

    assert value_reaches_gold("bin" + os.pathsep + "alias", gold, (repo,))


@pytest.mark.parametrize(
    "template",
    [
        "--input={elsewhere}",
        "a" + os.pathsep + "{elsewhere}" + os.pathsep,
        "{joined}",
        "python -c 'unbalanced {elsewhere}",
        "--opt=",
        "a=b=c",
        os.pathsep,
    ],
)
def test_a_value_whose_paths_stay_outside_gold_does_not_reach_it(
    tmp_path: Path, template: str
) -> None:
    repo, gold, link = _linked_gold(tmp_path)
    value = template.format(
        elsewhere=link.parent,
        joined=shlex.join(["python", "-c", "print('x')", f"--out={link.parent}"]),
    )

    assert not value_reaches_gold(value, gold, (repo,))


@pytest.mark.parametrize(
    "template",
    ["a\x00b", "--x=a\x00b", "python -m tool {elsewhere}\x00", "{elsewhere}\x00"],
)
def test_a_value_with_a_nul_byte_is_checked_without_raising(
    tmp_path: Path, template: str
) -> None:
    repo, gold, link = _linked_gold(tmp_path)

    value = template.format(elsewhere=link.parent)

    assert not value_reaches_gold(value, gold, (repo,))


def test_a_nul_byte_does_not_hide_another_token_that_reaches_gold(
    tmp_path: Path,
) -> None:
    repo, gold, link = _linked_gold(tmp_path)

    assert value_reaches_gold(f"python a\x00b {link}", gold, (repo,))


@pytest.mark.parametrize("error", [OSError, ValueError])
@pytest.mark.parametrize("value", ["/elsewhere/notes.txt", "notes.txt"])
def test_a_value_that_cannot_be_resolved_does_not_reach_gold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str, error: type
) -> None:
    repo = tmp_path / "repo"
    gold = repo / "data" / "gold"
    gold.mkdir(parents=True)

    def unresolvable(self: Path, strict: bool = False) -> Path:
        raise error("cannot resolve")

    monkeypatch.setattr(Path, "resolve", unresolvable)

    assert not value_reaches_gold(value, gold, (repo,))


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (GoldLeakError("leak"), "gold_leak"),
        (GoldGuardError("guard"), "gold_guard"),
        (ConfigError("config"), "config"),
        (RunRecordError("missing"), "dependency"),
    ],
)
def test_blocked_kind(exc: Exception, kind: str) -> None:
    assert blocked_kind(exc) == kind
