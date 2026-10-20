"""Offline tests for running only the scenarios named with --scenario."""

from __future__ import annotations

from pathlib import Path

import pytest
from adapt_support import FakeCompile, adapt_config, ledger_with_packages
from test_execute import TARGET, _config
from test_score import _config as _score_config

from asago_orch.config import ConfigError
from asago_orch.run.adapt import author_packages, make_adapt_runner
from asago_orch.run.execute import make_execute_runner
from asago_orch.run.score import make_score_runner

PACKAGES = ("SCN-001", "SCN-002", "SCN-003")


@pytest.fixture(autouse=True)
def _no_consumer_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    """Score's fingerprint asks the consumer interpreter; these configs have none."""

    monkeypatch.setattr(
        "asago_orch.run.score.preflight", lambda interpreter, cwd: {"module": "0" * 64}
    )


def _author_output(tmp_path: Path) -> Path:
    config = adapt_config(tmp_path)
    return ledger_with_packages(config, tmp_path, PACKAGES).stage_output_dir("author")


def test_without_scenarios_every_package_is_returned(tmp_path: Path) -> None:
    output = _author_output(tmp_path)

    assert [path.name for path in author_packages(output)] == list(PACKAGES)


def test_named_scenarios_return_only_those_packages(tmp_path: Path) -> None:
    output = _author_output(tmp_path)

    chosen = author_packages(output, scenarios=("SCN-003", "SCN-001"))

    assert [path.name for path in chosen] == ["SCN-001", "SCN-003"]


def test_a_named_scenario_missing_from_the_author_output_is_a_config_error(
    tmp_path: Path,
) -> None:
    output = _author_output(tmp_path)

    with pytest.raises(ConfigError, match="SCN-009"):
        author_packages(output, scenarios=("SCN-009",))


def test_adapt_compiles_only_the_named_scenarios(tmp_path: Path) -> None:
    config = adapt_config(tmp_path)
    ledger = ledger_with_packages(config, tmp_path, PACKAGES)
    runner = make_adapt_runner(
        config,
        None,
        tools=("garak",),
        adapter_runner=FakeCompile(),
        scenarios=("SCN-002",),
    )

    result = runner.run(config.stage("adapt"), ledger)

    assert [item["id"] for item in result.items] == ["garak/SCN-002"]


def test_the_scenario_selection_enters_the_fingerprint_only_when_given(
    tmp_path: Path,
) -> None:
    for name in ("adapt", "execute", "score"):
        (tmp_path / name).mkdir()
    adapt = adapt_config(tmp_path / "adapt")
    execute = _config(tmp_path / "execute")
    score = _score_config(tmp_path / "score")
    cases = (
        (adapt, "adapt", lambda **kw: make_adapt_runner(adapt, None, **kw)),
        (
            execute,
            "execute",
            lambda **kw: make_execute_runner(
                execute, execute.target_bundle(TARGET), **kw
            ),
        ),
        (
            score,
            "score",
            lambda **kw: make_score_runner(score, score.target_bundle(TARGET), **kw),
        ),
    )
    for config, stage_id, make in cases:
        stage = config.stage(stage_id)
        plain = make().fingerprint_inputs(stage)
        assert "scenarios" not in plain
        assert make(scenarios=()).fingerprint_inputs(stage) == plain
        chosen = make(scenarios=("SCN-002",)).fingerprint_inputs(stage)
        assert chosen["scenarios"] == ["SCN-002"]
        assert {k: v for k, v in chosen.items() if k != "scenarios"} == plain
