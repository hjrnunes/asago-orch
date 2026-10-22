"""The run command takes one explicit target mode and records it on twin runs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from adapt_support import FakeCompile
from stage_doubles import FunctionStage
from test_execute import TARGET, _author, _launcher
from test_execute_adapt import _variants

import asago_orch.__main__ as cli
from asago_orch.__main__ import build_parser, command_run, default_registry
from asago_orch.config import load_config
from asago_orch.run.adapt import make_adapt_runner
from asago_orch.run.execute import make_execute_runner
from asago_orch.run.record import RunRecord
from asago_orch.run.runner import RunRunner

# The demo test target is not in the operator's safe-port allowlist.
pytestmark = pytest.mark.usefixtures("allowlist_demo_target")

PACKAGES = ("SCN-1", "SCN-2")


class Pipeline:
    """A configuration, a saved safe run over it, and the fake launcher calls."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.config = _variants(tmp_path, score=True)[1]
        self.calls: list[tuple[str, ...]] = []
        self.runs = tmp_path / "runs"

    def registry(self, config, bundle, **options: Any):
        mode = options.get("target_mode", "safe")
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
                target_mode=mode,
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


@pytest.fixture
def saved(pipeline: Pipeline) -> Pipeline:
    assert pipeline.run("--run-id", "safe-1", "--to", "execute") == 0
    pipeline.calls.clear()
    return pipeline


# --- the flag --------------------------------------------------------------


def test_run_defaults_to_the_safe_mode() -> None:
    assert build_parser().parse_args(["run"]).target_mode == "safe"


def test_run_takes_the_twin_mode() -> None:
    assert build_parser().parse_args(["run", "--target-mode", "twin"]).target_mode == (
        "twin"
    )


@pytest.mark.parametrize("value", ["unsafe", "TWIN", ""])
def test_run_refuses_any_other_mode(value: str) -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["run", "--target-mode", value])


@pytest.mark.parametrize("command", ["plan", "doctor", "pins"])
def test_only_run_has_the_flag(command: str) -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args([command, "--target-mode", "twin"])


def test_the_registry_hands_the_mode_to_execute(tmp_path: Path) -> None:
    config = _variants(tmp_path)[1]
    bundle = config.use_case(TARGET)

    safe = default_registry(config, bundle, extra_argv={})
    twin = default_registry(config, bundle, extra_argv={}, target_mode="twin")

    assert safe["execute"].target_mode == "safe"
    assert twin["execute"].target_mode == "twin"


# --- the run record --------------------------------------------------------


def test_a_safe_run_record_has_no_mode_key(saved: Pipeline) -> None:
    assert "target_mode" not in saved.document("safe-1")


def test_a_run_record_names_the_twin_mode_only_for_twin(tmp_path: Path) -> None:
    base = dict(
        path=tmp_path / "run",
        run_id="r",
        created_at="2026-01-01T00:00:00Z",
        config_digest=None,
        pins=type("Pins", (), {"to_document": lambda self: {}})(),
        stages=[],
        persist=False,
    )

    assert "target_mode" not in RunRecord(**base).to_document()
    assert "target_mode" not in RunRecord(**base, target_mode="safe").to_document()
    assert RunRecord(**base, target_mode="twin").to_document()["target_mode"] == "twin"


# --- a twin run ------------------------------------------------------------


TWIN = ("--target-mode", "twin", "--from", "adapt", "--reuse", "safe-1")


def test_a_twin_run_executes_the_saved_packages_with_the_flag(saved: Pipeline) -> None:
    assert saved.run("--run-id", "twin-1", *TWIN) == 0

    assert len(saved.calls) == len(PACKAGES)
    assert all(call[-2:] == ("--target-mode", "twin") for call in saved.calls)


def test_a_twin_run_stops_at_execute_by_default(saved: Pipeline) -> None:
    saved.run("--run-id", "twin-1", *TWIN)

    assert set(saved.document("twin-1")["stages"]) >= {"author", "adapt", "execute"}
    assert saved.document("twin-1")["stages"]["score"] == "not_attempted"


def test_a_twin_run_record_names_the_mode(saved: Pipeline) -> None:
    saved.run("--run-id", "twin-1", *TWIN)

    assert saved.document("twin-1")["target_mode"] == "twin"


def test_the_twin_fingerprint_differs_from_the_safe_fingerprint(
    saved: Pipeline,
) -> None:
    saved.run("--run-id", "twin-1", *TWIN)

    safe = saved.stage_record("safe-1", "execute")
    twin = saved.stage_record("twin-1", "execute")
    assert safe["fingerprint"] != twin["fingerprint"]
    assert "--target-mode" not in json.dumps(safe["argv"])
    assert "--target-mode twin" in json.dumps(twin["argv"])


def test_a_twin_run_leaves_the_safe_run_as_it_was(saved: Pipeline) -> None:
    before = (saved.runs / "safe-1" / "run.json").read_bytes()
    execute_before = (saved.runs / "safe-1" / "stages" / "execute").rglob("*")
    files = {p: p.read_bytes() for p in execute_before if p.is_file()}

    saved.run("--run-id", "twin-1", *TWIN)

    assert (saved.runs / "safe-1" / "run.json").read_bytes() == before
    assert files == {p: p.read_bytes() for p in files}


def test_a_twin_run_may_start_at_execute(saved: Pipeline) -> None:
    code = saved.run(
        "--run-id",
        "twin-1",
        "--target-mode",
        "twin",
        "--from",
        "execute",
        "--reuse",
        "safe-1",
    )

    assert code == 0
    assert len(saved.calls) == len(PACKAGES)


def test_a_twin_dry_run_records_the_mode_and_starts_nothing(saved: Pipeline) -> None:
    assert saved.run("--run-id", "twin-dry", "--dry-run", *TWIN) == 0

    assert saved.document("twin-dry")["target_mode"] == "twin"
    assert saved.calls == []


def test_a_twin_run_reuses_a_twin_run(saved: Pipeline) -> None:
    saved.run("--run-id", "twin-1", *TWIN)

    code = saved.run(
        "--run-id",
        "twin-2",
        "--target-mode",
        "twin",
        "--from",
        "execute",
        "--reuse",
        "twin-1",
    )

    assert code == 0
    assert saved.document("twin-2")["target_mode"] == "twin"


# --- refusals --------------------------------------------------------------


def _refused(pipeline: Pipeline, message: str, *extra: str) -> None:
    with pytest.raises(SystemExit, match=message):
        pipeline.run("--run-id", "refused", *extra)

    assert not (pipeline.runs / "refused").exists()
    assert pipeline.calls == []


def test_a_twin_run_without_from_is_refused(saved: Pipeline) -> None:
    _refused(
        saved,
        "error: --target-mode twin requires --from adapt or --from execute",
        "--target-mode",
        "twin",
    )


@pytest.mark.parametrize("stage", ["author"])
def test_a_twin_run_may_not_start_before_adapt(saved: Pipeline, stage: str) -> None:
    _refused(
        saved,
        f"error: --target-mode twin cannot start at '{stage}'; start at adapt",
        "--target-mode",
        "twin",
        "--from",
        stage,
        "--reuse",
        "safe-1",
    )


def test_a_twin_run_without_reuse_is_refused(saved: Pipeline) -> None:
    _refused(
        saved,
        "error: --target-mode twin requires --reuse",
        "--target-mode",
        "twin",
        "--from",
        "adapt",
    )


def test_a_twin_run_may_not_go_past_execute(saved: Pipeline) -> None:
    _refused(
        saved,
        "error: --target-mode twin stops at execute; --to score is refused",
        *TWIN,
        "--to",
        "score",
    )


def test_a_safe_run_may_not_reuse_the_execute_output_of_a_twin_run(
    saved: Pipeline,
) -> None:
    saved.run("--run-id", "twin-1", *TWIN)
    saved.calls.clear()

    _refused(
        saved,
        "error: cannot reuse run 'twin-1': its target mode is 'twin' and this "
        "run's is 'safe'",
        "--from",
        "score",
        "--reuse",
        "twin-1",
    )


def test_a_twin_run_may_not_reuse_the_execute_output_of_a_safe_run(
    saved: Pipeline,
) -> None:
    # The range check refuses a twin run that starts at score before the source
    # mode check can matter; the source check still guards the reuse path.
    _refused(
        saved,
        "error: --target-mode twin cannot start at 'score'",
        "--target-mode",
        "twin",
        "--from",
        "score",
        "--reuse",
        "safe-1",
    )


def test_a_safe_run_may_reuse_a_twin_run_before_execute(saved: Pipeline) -> None:
    saved.run("--run-id", "twin-1", *TWIN)

    code = saved.run(
        "--run-id",
        "safe-2",
        "--from",
        "execute",
        "--to",
        "execute",
        "--reuse",
        "twin-1",
    )

    assert code == 0
    assert "target_mode" not in saved.document("safe-2")
    assert all("--target-mode" not in call for call in saved.calls[len(PACKAGES) :])


# --- tools that run on the safe target only --------------------------------


SHIPPED = Path(__file__).resolve().parents[1] / "config" / "projects.yaml"
MIDOJO_BASE = b'{"schema_version": "mini-agents-midojo-base-v1", "targets": {}}\n'


def _shipped_twin(tmp_path: Path, *extra: str) -> int:
    args = build_parser().parse_args(
        ["run", "--config", str(SHIPPED), "--runs-dir", str(tmp_path / "runs")]
        + ["--target", "klarna", "--target-mode", "twin"]
        + ["--from", "adapt", "--reuse", "safe-1", *extra]
    )
    return command_run(args)


def test_a_twin_run_of_the_shipped_default_tools_is_refused(tmp_path: Path) -> None:
    with pytest.raises(
        SystemExit,
        match=r"^error: --target-mode twin cannot run midojo: it runs on the safe "
        r"target only; pass --tool garak$",
    ):
        _shipped_twin(tmp_path)

    assert not (tmp_path / "runs").exists()


def test_a_twin_run_of_the_shipped_config_with_tool_garak_passes_the_tool_check(
    tmp_path: Path,
) -> None:
    # No saved run exists here, so the run stops at reading --reuse: past the
    # tool check, which reads no run.
    with pytest.raises(SystemExit, match="error: cannot read --reuse run"):
        _shipped_twin(tmp_path, "--tool", "garak")


def _two_tools(config_path: Path) -> Path:
    """Write a copy of a test configuration that selects Garak and MiDojo."""

    document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    root = config_path.parent.parent
    checkout = root / "midojo" / "checkout"
    checkout.mkdir(parents=True)
    python = root / "midojo" / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    base = Path(document["repositories"]["target"]["path"]) / "src" / "mini_agents"
    base.mkdir(parents=True)
    (base / "midojo-base.json").write_bytes(MIDOJO_BASE)
    document["tools"]["midojo"] = {
        "repository": "https://example.invalid/midojo.git",
        "revision": "1" * 40,
        "adapter": "asago-bundle-midojo",
        "checkout": str(checkout),
        "interpreter": str(python),
    }
    document["default_tools"] = ["garak", "midojo"]
    path = config_path.with_name("two-tools.yaml")
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


@pytest.fixture
def both(pipeline: Pipeline) -> Pipeline:
    """A saved safe run of the default selection, Garak and MiDojo."""

    pipeline.config = load_config(_two_tools(pipeline.config.source))
    assert pipeline.run("--run-id", "safe-1", "--to", "execute") == 0
    assert pipeline.document("safe-1")["tools"] == ["garak", "midojo"]
    pipeline.calls.clear()
    return pipeline


def test_a_twin_run_of_the_default_selection_is_refused(both: Pipeline) -> None:
    _refused(
        both,
        r"error: --target-mode twin cannot run midojo: it runs on the safe target "
        r"only; pass --tool garak",
        *TWIN,
    )


def test_a_twin_run_with_tool_garak_runs_garak_alone(both: Pipeline) -> None:
    assert both.run("--run-id", "twin-1", *TWIN, "--tool", "garak") == 0

    assert both.document("twin-1")["tools"] == ["garak"]
    assert len(both.calls) == len(PACKAGES)
    assert all(call[-2:] == ("--target-mode", "twin") for call in both.calls)
    assert all("midojo" not in call for call in both.calls)


@pytest.mark.parametrize("tools", [(), ("--tool", "garak")])
def test_a_twin_run_may_not_reuse_an_adapt_output_that_holds_midojo(
    both: Pipeline, tools: tuple[str, ...]
) -> None:
    _refused(
        both,
        r"error: --target-mode twin cannot reuse the adapt output of run 'safe-1': "
        r"it compiled for midojo, which runs on the safe target only; start at "
        r"adapt with --tool garak",
        "--target-mode",
        "twin",
        "--from",
        "execute",
        "--reuse",
        "safe-1",
        *tools,
    )


# --- the tools of a reused adapt record ------------------------------------


REUSE_ADAPT = ("--from", "execute", "--to", "execute", "--reuse", "safe-1")


def _variant(config_path: Path, name: str, **changes: Any) -> Path:
    """Write a copy of a configuration with top-level keys replaced."""

    document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    document.update(changes)
    path = config_path.with_name(name)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def _with_budgets(config_path: Path, budgets: Any) -> Path:
    """Write a copy of a configuration whose execute stage has these budgets."""

    document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    for stage in document["stages"]:
        if stage["id"] == "execute":
            stage.setdefault("settings", {})["max_model_requests"] = budgets
    path = config_path.with_name("budgets.yaml")
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


@pytest.fixture
def fingerprints(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict]]:
    """Capture the in-process part of every stage fingerprint the runner hashes."""

    captured: list[tuple[str, dict]] = []
    real = RunRunner._in_process_fingerprint

    def spy(self: RunRunner, stage: Any) -> dict[str, Any]:
        document = real(self, stage)
        captured.append((stage.id, document))
        return document

    monkeypatch.setattr(RunRunner, "_in_process_fingerprint", spy)
    return captured


def _execute_fingerprint(fingerprints: list[tuple[str, dict]]) -> dict[str, Any]:
    return [document for stage, document in fingerprints if stage == "execute"][-1]


def test_a_reused_two_tool_adapt_record_selects_both_tools(
    pipeline: Pipeline, fingerprints: list[tuple[str, dict]]
) -> None:
    budgets = {"garak": 3, "midojo": 4}
    two = load_config(_with_budgets(_two_tools(pipeline.config.source), budgets))
    pipeline.config = two
    assert pipeline.run("--run-id", "safe-1", "--to", "execute") == 0
    pipeline.calls.clear()
    # The default selection now names Garak alone; the reused record decides.
    pipeline.config = load_config(
        _variant(two.source, "garak-default.yaml", default_tools=["garak"])
    )
    fingerprints.clear()

    assert pipeline.run("--run-id", "safe-2", *REUSE_ADAPT) == 0

    assert pipeline.document("safe-2")["tools"] == ["garak", "midojo"]
    document = _execute_fingerprint(fingerprints)
    assert "error" not in json.dumps(document)
    assert document["extra_inputs"]["tools"] == ["garak", "midojo"]
    assert document["extra_inputs"]["max_model_requests"] == budgets
    assert document["tools"] == {
        key: {
            "repository": two.tools[key].repository,
            "revision": two.tools[key].revision,
        }
        for key in ("garak", "midojo")
    }
    assert {_tool(call) for call in pipeline.calls} == {"garak", "midojo"}
    persisted = json.dumps(
        [pipeline.document("safe-2"), pipeline.stage_record("safe-2", "execute")]
    )
    assert "max_model_requests" not in persisted
    assert '"error"' not in persisted


def _tool(call: tuple[str, ...]) -> str:
    return call[call.index("--tool") + 1]


def test_a_reused_adapt_record_keeps_its_tool_order(both: Pipeline) -> None:
    # Adapt compiled for MiDojo first; the default selection names Garak first.
    assert (
        both.run(
            "--run-id",
            "reversed",
            "--to",
            "execute",
            "--tool",
            "midojo",
            "--tool",
            "garak",
        )
        == 0
    )
    both.calls.clear()

    code = both.run(
        "--run-id",
        "safe-2",
        "--from",
        "execute",
        "--to",
        "execute",
        "--reuse",
        "reversed",
    )

    assert code == 0
    assert both.document("safe-2")["tools"] == ["midojo", "garak"]
    assert [_tool(call) for call in both.calls] == ["midojo", "garak"] * len(PACKAGES)


def _without_default_tools(config_path: Path) -> Path:
    document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    del document["default_tools"]
    path = config_path.with_name("no-default-tools.yaml")
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def test_a_reuse_of_adapt_needs_no_default_tools(saved: Pipeline) -> None:
    saved.config = load_config(_without_default_tools(saved.config.source))

    assert saved.run("--run-id", "safe-2", *REUSE_ADAPT) == 0

    assert saved.document("safe-2")["tools"] == ["garak"]
    assert len(saved.calls) == len(PACKAGES)


def test_a_fresh_run_without_default_tools_is_refused(pipeline: Pipeline) -> None:
    pipeline.config = load_config(_without_default_tools(pipeline.config.source))

    _refused(
        pipeline,
        r"error: no tool selected: pass --tool or set default_tools",
        "--to",
        "execute",
    )


def test_a_reuse_by_run_document_selects_the_record_tools(saved: Pipeline) -> None:
    saved.config = load_config(_two_tools(saved.config.source))
    document = saved.runs / "safe-1" / "run.json"

    code = saved.run(
        "--run-id",
        "safe-2",
        "--from",
        "execute",
        "--to",
        "execute",
        "--reuse",
        str(document),
    )

    assert code == 0
    assert saved.document("safe-2")["tools"] == ["garak"]
    assert all("midojo" not in call for call in saved.calls)


def test_a_reused_garak_only_adapt_record_runs_garak_alone(
    saved: Pipeline, fingerprints: list[tuple[str, dict]]
) -> None:
    # safe-1 adapted for Garak alone; the default selection now names both.
    saved.config = load_config(_two_tools(saved.config.source))
    fingerprints.clear()

    assert saved.run("--run-id", "safe-2", *REUSE_ADAPT) == 0

    assert saved.document("safe-2")["tools"] == ["garak"]
    document = _execute_fingerprint(fingerprints)
    assert document["extra_inputs"]["tools"] == ["garak"]
    assert list(document["tools"]) == ["garak"]
    assert len(saved.calls) == len(PACKAGES)
    assert all("midojo" not in call for call in saved.calls)


def test_a_tool_flag_that_disagrees_with_the_reused_adapt_record_is_refused(
    saved: Pipeline,
) -> None:
    saved.config = load_config(_two_tools(saved.config.source))

    code = saved.run(
        "--run-id", "safe-2", *REUSE_ADAPT, "--tool", "garak", "--tool", "midojo"
    )

    assert code != 0
    assert saved.document("safe-2")["tools"] == ["garak", "midojo"]
    record = json.dumps(saved.stage_record("safe-2", "execute"))
    assert "the adapt record names 'garak' but the run selects 'garak, midojo'" in (
        record
    )
    assert saved.calls == []


def test_a_reused_adapt_record_naming_an_unconfigured_tool_is_refused(
    both: Pipeline,
) -> None:
    document = yaml.safe_load(both.config.source.read_text(encoding="utf-8"))
    del document["tools"]["midojo"]
    path = both.config.source.with_name("garak-only.yaml")
    path.write_text(
        yaml.safe_dump({**document, "default_tools": ["garak"]}), encoding="utf-8"
    )
    both.config = load_config(path)

    _refused(
        both,
        r"error: cannot reuse the adapt output of run 'safe-1': unknown tool "
        r"'midojo'",
        *REUSE_ADAPT,
    )


def test_a_fresh_run_without_tool_selects_the_default_tools(
    pipeline: Pipeline, fingerprints: list[tuple[str, dict]]
) -> None:
    pipeline.config = load_config(_two_tools(pipeline.config.source))

    assert pipeline.run("--run-id", "fresh", "--to", "execute") == 0

    assert pipeline.document("fresh")["tools"] == ["garak", "midojo"]
    document = _execute_fingerprint(fingerprints)
    assert document["extra_inputs"]["tools"] == ["garak", "midojo"]
    assert list(document["tools"]) == ["garak", "midojo"]
