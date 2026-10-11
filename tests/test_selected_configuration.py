"""One projects configuration governs adapt and the execute launcher.

A run selected with ``--config`` compiles each template with the adapter that
configuration names. The launcher the execute stage starts must then read that
same configuration, or it would run and parse the template with another adapter.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest
import yaml
from adapt_support import FakeCompile
from stage_doubles import FunctionStage
from test_execute import TARGET, _author, _launcher, _ledger
from test_execute_adapt import _adapt_config

from asago_orch.config import ProjectsConfig, load_config
from asago_orch.qualification import run_fresh_package_live as fresh
from asago_orch.run import RunRunner
from asago_orch.run.adapt import make_adapt_runner
from asago_orch.run.execute import make_execute_runner

CUSTOM_REVISION = "2" * 40
CUSTOM_OPERATIONS = frozenset({"custom_read"})
LAUNCHER_ARGUMENTS_FROM = 3  # python, -m, module


def _custom_config(tmp_path: Path) -> ProjectsConfig:
    """Return a configuration whose adapter, consumer, and target policy differ."""

    base = _adapt_config(tmp_path)
    document = yaml.safe_load(base.source.read_text(encoding="utf-8"))
    consumer = tmp_path / "custom-consumer"
    (consumer / "bin").mkdir(parents=True)
    document["repositories"]["consumer"].update(
        path=str(consumer), interpreter=str(consumer / "bin" / "python")
    )
    document["tools"]["garak"].update(
        adapter="custom-adapter", revision=CUSTOM_REVISION
    )
    manifest = tmp_path / "data" / "targets" / TARGET / "target.yaml"
    entry = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    entry["discovery"]["read_only_operations"] = sorted(CUSTOM_OPERATIONS)
    manifest.write_text(yaml.safe_dump(entry), encoding="utf-8")
    path = base.source.with_name("custom.yaml")
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(path)


def _run_pipeline(config: ProjectsConfig, tmp_path: Path):
    """Run author, adapt, and execute over fakes; return the ledger and calls."""

    ledger = _ledger(config, tmp_path)
    bundle = config.target_bundle(TARGET)
    calls: list[tuple[str, ...]] = []
    result = RunRunner(
        config,
        ledger,
        target_bundle=bundle,
        in_process={
            "author": FunctionStage(_author(("SCN-1",))),
            "adapt": make_adapt_runner(config, bundle, adapter_runner=FakeCompile()),
            "execute": make_execute_runner(
                config, bundle, command_runner=_launcher(calls, {})
            ),
        },
    ).execute()
    assert result.succeeded == ("author", "adapt", "execute")
    return ledger, calls


def _launcher_arguments(call: tuple[str, ...], *, drop: tuple[str, ...] = ()) -> Any:
    argv = list(call[LAUNCHER_ARGUMENTS_FROM:])
    for flag in drop:
        index = argv.index(flag)
        del argv[index : index + 2]
    return fresh._arguments().parse_args(argv)


@pytest.fixture
def revisions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fresh, "git_revision", lambda path: f"rev:{Path(path).name}")


def test_adapt_and_execute_select_the_same_adapter_and_revision(
    tmp_path: Path, revisions: None
) -> None:
    config = _custom_config(tmp_path)
    ledger, calls = _run_pipeline(config, tmp_path)

    adapted = Path(ledger.stage("adapt").items[0]["argv"][0])
    args = _launcher_arguments(calls[0])
    adapter, revision = fresh.configured_adapter(args.tool, args.config)

    assert adapted == config.adapter_for("garak")
    assert adapted.name == "custom-adapter"
    assert adapter == adapted
    assert revision == "rev:custom-consumer"


def test_the_launcher_reads_the_tool_pin_of_the_selected_configuration(
    tmp_path: Path,
) -> None:
    _, calls = _run_pipeline(_custom_config(tmp_path), tmp_path)
    args = _launcher_arguments(calls[0], drop=("--tool-revision",))

    request = fresh._pre_service_request(args, model="model")

    assert request.tool_revision == CUSTOM_REVISION


def test_the_launcher_reads_the_read_only_operations_of_the_selected_configuration(
    tmp_path: Path,
) -> None:
    _, calls = _run_pipeline(_custom_config(tmp_path), tmp_path)
    args = _launcher_arguments(calls[0])

    request = fresh._pre_service_request(args, model="model")

    assert request.read_only_operations == CUSTOM_OPERATIONS
    assert fresh.configured_read_only_operations(args.target, args.config) == (
        CUSTOM_OPERATIONS
    )


def test_a_run_on_the_default_configuration_adds_no_config_flag(
    tmp_path: Path,
) -> None:
    unnamed = dataclasses.replace(_custom_config(tmp_path), explicit_source=False)

    _, calls = _run_pipeline(unnamed, tmp_path)

    assert "--config" not in calls[0]
    assert _launcher_arguments(calls[0]).config is None


def test_a_loaded_configuration_records_whether_the_caller_named_it(
    tmp_path: Path,
) -> None:
    named = _custom_config(tmp_path)

    assert named.explicit_source is True
    assert load_config(overrides={}).explicit_source is False
