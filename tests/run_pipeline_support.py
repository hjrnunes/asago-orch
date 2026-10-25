"""A configuration with adapt and execute, a fake launcher, and runs over it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from adapt_support import FakeCompile
from stage_doubles import FunctionStage
from test_execute import TARGET, _author, _launcher
from test_execute_adapt import _variants

import asago_orch.__main__ as cli
from asago_orch.__main__ import build_parser, command_run
from asago_orch.run.adapt import make_adapt_runner
from asago_orch.run.execute import make_execute_runner

PACKAGES = ("SCN-1", "SCN-2")


class Pipeline:
    """A configuration, the runs over it, and the fake launcher calls."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.config = _variants(tmp_path, score=True)[1]
        self.calls: list[tuple[str, ...]] = []
        self.runs = tmp_path / "runs"

    def registry(self, config, bundle, **options: Any):
        # The run's selection, as the real registry hands it to both stages.
        tools = options.get("tools", ())
        return {
            "author": FunctionStage(_author(PACKAGES)),
            "adapt": make_adapt_runner(
                config, bundle, tools=tools, adapter_runner=FakeCompile()
            ),
            "execute": make_execute_runner(
                config,
                bundle,
                command_runner=_launcher(self.calls, {}),
                tools=tools,
            ),
        }

    def run(self, *extra: str) -> int:
        args = build_parser().parse_args(
            [
                "run",
                "--config",
                str(self.config.source),
                "--runs-dir",
                str(self.runs),
                "--target",
                TARGET,
                *extra,
            ]
        )
        return command_run(args)

    def document(self, run_id: str) -> dict[str, Any]:
        return json.loads((self.runs / run_id / "run.json").read_text())

    def stage_record(self, run_id: str, stage: str) -> dict[str, Any]:
        path = self.runs / run_id / "stages" / stage / "stage.json"
        return json.loads(path.read_text())


@pytest.fixture
def pipeline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Pipeline:
    built = Pipeline(tmp_path)
    monkeypatch.setattr(cli, "default_registry", built.registry)
    return built
