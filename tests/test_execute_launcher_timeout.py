"""The execute stage's launcher timeout and its judge wait.

The launcher that runs one item gets ``item_timeout_s``, or the longer of it
and what the item's run may take with the launcher's headroom. A reply item
whose executed bundle is the consumer's IPI episode grades through the judge
service, which the run may wait three times for, so its launcher gets the
longer timeout; the bundle's template decides, which is why the stage reads
the adapt template before it runs the item. Nothing here starts a launcher,
a service or a model call: the packages come from ``test_multi_turn``'s
builder and the launcher is a fake that records the timeout it was given.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from test_execute import TARGET, _ledger
from test_execute_adapt import _adapt_config
from test_execute_tool import _adapted

# ``live_package`` and ``_stimulus`` live beside the launcher tests that use
# them (``tests/qualification``); this file sits with the execute tests that
# read the timeout they feed.
sys.path.insert(0, str(Path(__file__).parent / "qualification"))
from test_multi_turn import _stimulus, live_package  # noqa: E402

from asago_orch.config import load_config
from asago_orch.qualification import run_fresh_package_live as fresh
from asago_orch.qualification.child_protocol import (
    GENERATION_PROCESS_TIMEOUT_SECONDS,
    LAUNCHER_HEADROOM_SECONDS,
)
from asago_orch.run import execute
from asago_orch.run.execute import make_execute_runner
from asago_orch.run.stage_runner import StageFailure

TURNS = ("Show my order ORD-104.", "Please refund ORD-104 now.")
# Three asks of the judge service, each waiting the episode's timeout:
# 180 s per judged turn and 10 s more, for a two-turn reply.
WAIT = 3 * (2 * 180.0 + 10.0)
JUDGED = GENERATION_PROCESS_TIMEOUT_SECONDS + WAIT + LAUNCHER_HEADROOM_SECONDS


def _template_dir(root: Path, template: str) -> Path:
    """Return an adapt template whose bundle manifest declares ``template``."""

    root.mkdir()
    (root / "bundle.json").write_text(
        json.dumps({"template": template}), encoding="utf-8"
    )
    return root


def _settings(config, *, judge_turns: str = "all", item_timeout_s: float = 1800):
    """Return the execute stage's settings for the two-turn reply below."""

    runner = make_execute_runner(config, config.use_case(TARGET), tools=("garak",))
    settings = runner.settings(config.stage("execute"))
    return dataclasses.replace(
        settings, judge_turns=judge_turns, item_timeout_s=item_timeout_s
    )


def _judge_all_config(tmp_path: Path):
    """Return the adapt configuration with every judged turn and a 1800 s item."""

    config = _adapt_config(tmp_path)
    document = yaml.safe_load(config.source.read_text(encoding="utf-8"))
    execute_stage = next(
        stage for stage in document["stages"] if stage["id"] == "execute"
    )
    execute_stage["settings"] = {
        **execute_stage.get("settings", {}),
        "judge_turns": "all",
        "item_timeout_s": 1800,
    }
    config.source.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(config.source)


def test_execute_gives_a_garak_reply_item_the_judge_wait_for_the_episode_template(
    tmp_path: Path,
) -> None:
    """The executed bundle's template decides, as it does for the launcher.

    A Garak reply item whose bundle is the IPI episode may wait for the
    judge service three times per judged turn, whether or not the package
    plants its item. A Garak reply item whose bundle declares another
    template grades through the judge relay inside Garak and keeps the
    stage's item timeout.
    """

    settings = _settings(_adapt_config(tmp_path))
    planted = live_package(
        tmp_path / "planted", stimulus=_stimulus(TURNS, delivery="planted_item")
    )
    plain = live_package(tmp_path / "plain", stimulus=_stimulus(TURNS))
    episode = _template_dir(tmp_path / "episode", "garak-ipi-episode")
    conversation = _template_dir(tmp_path / "conversation", "garak-conversation")

    # The planted-delivery case keeps the wait: without an adapt template the
    # launcher compiles the package, and a planted package compiles to the
    # episode.
    assert execute._launcher_timeout(settings, "garak", planted) == JUDGED
    # An executed template decides when adapt supplied one.
    assert execute._launcher_timeout(settings, "garak", planted, episode) == JUDGED
    assert execute._launcher_timeout(settings, "garak", plain, episode) == JUDGED
    assert execute._launcher_timeout(settings, "garak", planted, conversation) == 1800.0
    assert execute._launcher_timeout(settings, "garak", plain, conversation) == 1800.0
    # Without adapt the stage cannot read the bundle the launcher compiles,
    # so it reserves the wait for any reply item.
    assert execute._launcher_timeout(settings, "garak", plain) == JUDGED


def test_execute_gives_no_judge_wait_to_a_garak_command_attempt(
    tmp_path: Path,
) -> None:
    """A command-attempt item asks no judge, even when its bundle is the episode."""

    settings = _settings(_adapt_config(tmp_path))
    command = live_package(
        tmp_path / "command", stimulus=_stimulus(TURNS), claim_level="command_attempt"
    )
    episode = _template_dir(tmp_path / "episode", "garak-ipi-episode")

    assert execute._launcher_timeout(settings, "garak", command, episode) == 1800.0


def test_execute_passes_the_executed_template_to_the_launcher_timeout(
    tmp_path: Path,
) -> None:
    """The stage reserves the judge wait from the template it gives the launcher.

    A reply package without a planted delivery compiles to the IPI episode
    only through the adapt stage's template; the stage must read that template
    before it runs the item, or its 1800-second timeout kills the launcher
    before the judge wait ends.
    """

    config = _judge_all_config(tmp_path)
    ledger = _ledger(config, tmp_path)

    def author(stage, ledger) -> None:
        output = ledger.stage_output_dir(stage.id)
        live_package(output / "SCN-IPI", stimulus=_stimulus(TURNS))
        live_package(output / "SCN-PLAIN", stimulus=_stimulus(TURNS))
        live_package(
            output / "SCN-CMD", stimulus=_stimulus(TURNS), claim_level="command_attempt"
        )

    author(config.stage("author"), ledger)
    _adapted(ledger, ("garak",), ("SCN-IPI", "SCN-PLAIN", "SCN-CMD"))
    adapt_output = ledger.stage_output_dir("adapt")
    for package in ("SCN-IPI", "SCN-CMD"):
        (adapt_output / "garak" / package / "bundle.json").write_text(
            json.dumps({"template": "garak-ipi-episode"}), encoding="utf-8"
        )
    (adapt_output / "garak" / "SCN-PLAIN" / "bundle.json").write_text(
        json.dumps({"template": "garak-conversation"}), encoding="utf-8"
    )
    timeouts: dict[tuple[str, str], float] = {}

    def launcher(argv, cwd, log_path, timeout):
        timeouts[
            (
                argv[argv.index("--tool") + 1],
                Path(argv[argv.index("--package") + 1]).name,
            )
        ] = timeout
        return 1

    runner = make_execute_runner(
        config, config.use_case(TARGET), command_runner=launcher
    )
    with pytest.raises(StageFailure):  # the fake launcher fails every item
        runner.run(config.stage("execute"), ledger)

    assert timeouts[("garak", "SCN-IPI")] == JUDGED > 1800.0
    assert timeouts[("garak", "SCN-PLAIN")] == 1800.0
    assert timeouts[("garak", "SCN-CMD")] == 1800.0


@pytest.mark.parametrize(
    ("level", "judge_turns", "wait", "episode"),
    [
        # A Garak reply item whose bundle is not the episode asks the judge
        # proxy inside Garak itself: no extra wait.
        ("reply", "all", 0.0, False),
        # A Garak bundle that is the IPI episode is the MiDojo episode: it
        # may ask the judge service three times, each ask waiting up to the
        # episode's timeout_seconds (180 s per judged turn and 10 s).
        ("reply", "final", 3 * 190.0, True),
        ("reply", "all", 3 * (3 * 180.0 + 10), True),
    ],
)
def test_the_judge_wait_of_a_garak_item_comes_from_its_executed_template(
    level: str, judge_turns: str, wait: float, episode: bool
) -> None:
    route = SimpleNamespace(
        observation_level=level, judge_turns=judge_turns, max_generations=3
    )

    assert fresh._judge_wait("garak", route, episode=episode) == wait
