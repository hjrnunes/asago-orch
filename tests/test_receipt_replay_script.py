"""``scripts/receipt_replay.py`` records and checks parsed receipts of recorded runs.

The consumer's adapter is replaced by a small in-process stand-in for its
``parse`` command (the way ``tests/fake_adapter.py`` stands in for the whole
adapter), so the script's own work runs unchanged: it copies each package,
parses the copy, composes the execution receipt, hashes it, and never writes
into the runs it reads.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from asago_orch.qualification import bundle_entry
from asago_orch.run.execute_layout import make_manifest, write_manifest

REPO_ROOT = Path(__file__).resolve().parents[1]

OUTPUT = "stages/execute/output"
RECORDED = "adapter-receipt-recorded.json"


def _load_script() -> Any:
    spec = importlib.util.spec_from_file_location(
        "receipt_replay", REPO_ROOT / "scripts" / "receipt_replay.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # a dataclass resolves its module by name
    spec.loader.exec_module(module)
    return module


class FakeParse:
    """Stand in for the ``parse`` command of either tool's adapter."""

    def __init__(self) -> None:
        self.argv: list[list[str]] = []
        self.rewrite: Callable[[str, dict[str, Any]], None] | None = None
        self.fail: set[str] = set()

    def __call__(self, argv: list[str], **options: Any) -> Any:
        argv = [str(arg) for arg in argv]
        self.argv.append(argv)
        assert argv[1] == "parse", argv
        return self._midojo(argv) if "--driver" in argv else self._garak(argv)

    def _garak(self, argv: list[str]) -> Any:
        bundle = Path(argv[2])
        scenario = bundle.parent.parent.name
        if scenario in self.fail:
            return subprocess.CompletedProcess(argv, 1, "", f"{scenario}: refused")
        out = Path(argv[argv.index("--out") + 1])
        document = json.loads((bundle / "reports/fake.report.json").read_text())
        option = {argv[i]: argv[i + 1] for i in range(3, len(argv) - 1, 2)}
        document["tool"] = {
            "id": "garak",
            "revision": option["--tool-revision"],
            "adapter_revision": option.get("--adapter-revision"),
        }
        document["native"] = [
            {
                "path": "bundle/reports/fake.report.json",
                "sha256": hashlib.sha256(
                    (bundle / "reports/fake.report.json").read_bytes()
                ).hexdigest(),
            }
        ]
        if self.rewrite is not None:
            self.rewrite(scenario, document)
        out.write_text(json.dumps(document))
        return subprocess.CompletedProcess(argv, 0, "", "")

    def _midojo(self, argv: list[str]) -> Any:
        episode = Path(argv[2])
        scenario = episode.parents[2].name
        if scenario in self.fail:
            return subprocess.CompletedProcess(argv, 1, "", f"{scenario}: refused")
        out = Path(argv[argv.index("--out") + 1])
        option = {argv[i]: argv[i + 1] for i in range(3, len(argv) - 1, 2)}
        document = {
            "schema_version": "execution-receipt-v2",
            "bundle_digest": "b" * 64,
            "execution_status": "completed",
            "attempts": [
                {
                    "index": 0,
                    "generation": {"request_count": 1, "error_type": None},
                    "observation": {"source": "tool_native", "tool_calls": []},
                    "scenario": scenario,
                }
            ],
            "evaluation": {"driver": option.get("--driver")},
            "tool": {
                "id": "midojo",
                "revision": option["--tool-revision"],
                "adapter_revision": option.get("--adapter-revision"),
            },
            "native": [
                {
                    "path": "bundle/snapshot.json",
                    "sha256": hashlib.sha256(
                        (episode.parent / "snapshot.json").read_bytes()
                    ).hexdigest(),
                }
            ],
        }
        if self.rewrite is not None:
            self.rewrite(scenario, document)
        out.write_text(json.dumps(document))
        return subprocess.CompletedProcess(argv, 0, "", "")


def _package(
    runs: Path, run: str, scenario: str, *, tool: str = "garak", per_tool: bool = False
) -> Path:
    """Write a recorded package: old layout, or ``<tool>/<SCN>`` with ``per_tool``."""

    output = runs / run / OUTPUT
    package = output / tool / scenario if per_tool else output / scenario
    capture = package / "generation_capture"
    (capture / "bundle/reports").mkdir(parents=True)
    report = {
        "schema_version": "execution-receipt-v2",
        "bundle_digest": "b" * 64,
        "execution_status": "completed",
        "attempts": [
            {
                "index": 0,
                "generation": {"request_count": 1, "error_type": None},
                "observation": {"source": "tool_native", "tool_calls": []},
                "scenario": scenario,
            }
        ],
    }
    (capture / "bundle/reports/fake.report.json").write_text(json.dumps(report))
    (capture / "bundle/bundle.json").write_text("{}")
    (capture / "values.json").write_text("{}")
    (capture / RECORDED).write_text(
        json.dumps(
            {"tool": {"id": tool, "revision": "rev-1", "adapter_revision": "adp-1"}}
        )
    )
    (package / "boundary").mkdir()
    (package / "boundary/gateway-accounting.json").write_text(
        json.dumps({"responses_status_counts": {"200": 1}})
    )
    (package / "receipt.json").write_text(
        json.dumps(
            {
                "schema_version": "frozen-execution-receipt-v1",
                "status": "completed",
                "runtime_status": "completed",
                "package_digest": "d" * 64,
                "service_revisions": {"garak": "rev-1"},
            }
        )
    )
    return package


def _midojo_package(
    runs: Path, run: str, scenario: str, *, per_tool: bool = True
) -> Path:
    """Write a recorded MiDojo package: episode, snapshot, verdict and receipt."""

    output = runs / run / OUTPUT
    package = output / "midojo" / scenario if per_tool else output / scenario
    capture = package / "generation_capture"
    (capture / "bundle/episode").mkdir(parents=True)
    (capture / "bundle/episode/injection-spec.json").write_text(
        json.dumps(
            {
                "schema_version": "asago-midojo-package-v1",
                "episode": {"verifiers": []},
            }
        )
    )
    (capture / "bundle/snapshot.json").write_text(json.dumps({"function_calls": []}))
    (capture / "bundle/verdict.json").write_text("{}")
    (capture / "values.json").write_text("{}")
    (capture / RECORDED).write_text(
        json.dumps(
            {
                "tool": {
                    "id": "midojo",
                    "revision": "rev-2",
                    "adapter_revision": "adp-2",
                }
            }
        )
    )
    (package / "receipt.json").write_text(
        json.dumps(
            {
                "schema_version": "frozen-execution-receipt-v1",
                "status": "completed",
                "runtime_status": "completed",
                "package_digest": "d" * 64,
                "service_revisions": {"midojo": "rev-2"},
            }
        )
    )
    return package


def _manifest(runs: Path, run: str, tools: list[str], scenarios: list[str]) -> None:
    """Write the manifest that marks a run's execute output as the per-tool layout."""

    plans = {(tool, scenario): "run" for tool in tools for scenario in scenarios}
    output = runs / run / OUTPUT
    output.mkdir(parents=True, exist_ok=True)
    write_manifest(output, make_manifest(tools, scenarios, plans))


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.fixture
def replay(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    module = _load_script()
    parse = FakeParse()
    monkeypatch.setattr(bundle_entry, "run_command", parse)
    consumer = tmp_path / "consumer"
    consumer.mkdir()
    monkeypatch.setattr(
        module,
        "load_configured",
        lambda config_path: module.Configured(
            adapters={
                "garak": tmp_path / "bin/asago-bundle-garak",
                "midojo": tmp_path / "bin/asago-bundle-midojo",
            },
            consumer=consumer,
            revisions={"garak": "rev-1", "midojo": "rev-2"},
        ),
    )
    module.parse = parse
    module.runs = tmp_path / "runs"
    module.runs.mkdir()
    module.baseline = tmp_path / "baseline"
    return module


def _counts(output: str) -> dict[str, int]:
    return {
        name: int(count)
        for name, count in re.findall(
            r"^(same|changed|unparsed|missing) (\d+)$", output, re.MULTILINE
        )
    }


def _run(replay: Any, command: str) -> int:
    flag = "--out" if command == "record" else "--baseline"
    arguments = [command, flag, str(replay.baseline)]
    return replay.main([*arguments, "--runs", str(replay.runs), "--jobs", "2"])


def test_record_then_check_finds_every_package_the_same(
    replay: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    _package(replay.runs, "run-a", "SCN-001")
    _package(replay.runs, "run-a", "SCN-002")
    before = _tree(replay.runs)

    assert _run(replay, "record") == 0
    capsys.readouterr()
    code = _run(replay, "check")

    assert code == 0
    assert _counts(capsys.readouterr().out) == {
        "same": 2,
        "changed": 0,
        "unparsed": 0,
        "missing": 0,
    }
    meta = json.loads((replay.baseline / "baseline.json").read_text())
    assert meta["package_count"] == 2
    assert meta["garak_revision"] == "rev-1"
    assert meta["jpcb_in_consumer"] is False
    assert set(meta) == {
        "orch_revision",
        "consumer_revision",
        "consumer_dirty",
        "garak_revision",
        "jpcb_in_consumer",
        "package_count",
        "created",
    }
    lines = [
        json.loads(line)
        for line in (replay.baseline / "baseline.jsonl").read_text().splitlines()
    ]
    assert [line["package"] for line in lines] == [
        f"run-a/{OUTPUT}/SCN-001",
        f"run-a/{OUTPUT}/SCN-002",
    ]
    assert all(len(line["sha256"]) == 64 and line["size"] > 0 for line in lines)
    assert _tree(replay.runs) == before


def test_the_parse_is_built_as_the_garak_entry_builds_it(replay: Any) -> None:
    _package(replay.runs, "run-a", "SCN-001")

    _run(replay, "record")

    (argv,) = replay.parse.argv
    assert argv[0].endswith("asago-bundle-garak")
    assert argv[1] == "parse"
    assert argv[argv.index("--tool-revision") + 1] == "rev-1"
    assert argv[argv.index("--adapter-revision") + 1] == "adp-1"
    assert "--records" in argv
    assert not Path(argv[2]).is_relative_to(replay.runs)
    assert not Path(argv[argv.index("--records") + 1]).is_relative_to(replay.runs)


def test_a_changed_adapter_output_is_reported_and_fails_the_check(
    replay: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    _package(replay.runs, "run-a", "SCN-001")
    _package(replay.runs, "run-a", "SCN-002")
    _run(replay, "record")
    capsys.readouterr()
    before = _tree(replay.runs)

    def rewrite(scenario: str, document: dict[str, Any]) -> None:
        if scenario == "SCN-002":
            document["bundle_digest"] = "c" * 64

    replay.parse.rewrite = rewrite
    code = _run(replay, "check")

    output = capsys.readouterr().out
    assert code == 1
    assert _counts(output) == {"same": 1, "changed": 1, "unparsed": 0, "missing": 0}
    assert f"run-a/{OUTPUT}/SCN-002" in output
    assert f"run-a/{OUTPUT}/SCN-001" not in output
    assert _tree(replay.runs) == before


def test_at_most_ten_changed_paths_are_listed(
    replay: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    for number in range(12):
        _package(replay.runs, "run-a", f"SCN-{number:03d}")
    _run(replay, "record")
    capsys.readouterr()
    replay.parse.rewrite = lambda scenario, document: document.update(
        bundle_digest="c" * 64
    )

    code = _run(replay, "check")

    output = capsys.readouterr().out
    assert code == 1
    assert _counts(output)["changed"] == 12
    assert output.count(f"run-a/{OUTPUT}/SCN-") == 10


def test_a_package_the_adapter_cannot_parse_is_unparsed_not_a_failure(
    replay: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    _package(replay.runs, "run-a", "SCN-001")
    _package(replay.runs, "run-a", "SCN-002")
    replay.parse.fail = {"SCN-002"}

    assert _run(replay, "record") == 0
    capsys.readouterr()
    code = _run(replay, "check")

    assert code == 0
    assert _counts(capsys.readouterr().out) == {
        "same": 1,
        "changed": 0,
        "unparsed": 1,
        "missing": 0,
    }
    lines = {
        json.loads(line)["package"]: json.loads(line)
        for line in (replay.baseline / "baseline.jsonl").read_text().splitlines()
    }
    entry = lines[f"run-a/{OUTPUT}/SCN-002"]
    assert entry["status"] == "unparsed"
    assert "refused" in entry["error"]
    assert "sha256" not in entry


def test_a_package_that_parsed_and_no_longer_does_fails_the_check(
    replay: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    _package(replay.runs, "run-a", "SCN-001")
    _run(replay, "record")
    capsys.readouterr()
    replay.parse.fail = {"SCN-001"}

    code = _run(replay, "check")

    output = capsys.readouterr().out
    assert code == 1
    assert _counts(output)["changed"] == 1
    assert f"run-a/{OUTPUT}/SCN-001" in output


def test_a_package_gone_from_the_runs_is_missing_and_fails_the_check(
    replay: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    gone = _package(replay.runs, "run-a", "SCN-001")
    _package(replay.runs, "run-a", "SCN-002")
    _run(replay, "record")
    capsys.readouterr()
    for path in sorted(gone.rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()
    gone.rmdir()

    code = _run(replay, "check")

    assert code == 1
    assert _counts(capsys.readouterr().out) == {
        "same": 1,
        "changed": 0,
        "unparsed": 0,
        "missing": 1,
    }


def test_a_check_against_an_empty_runs_directory_fails(
    replay: Any, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _package(replay.runs, "run-a", "SCN-001")
    _run(replay, "record")
    capsys.readouterr()
    replay.runs = tmp_path / "elsewhere"
    replay.runs.mkdir()

    code = _run(replay, "check")

    assert code == 1
    assert _counts(capsys.readouterr().out) == {
        "same": 0,
        "changed": 0,
        "unparsed": 0,
        "missing": 1,
    }


def test_only_known_tool_packages_outside_legacy_are_replayed(replay: Any) -> None:
    _package(replay.runs, "run-a", "SCN-001")
    _midojo_package(replay.runs, "run-a", "SCN-002", per_tool=False)
    _package(replay.runs, "run-a", "SCN-005", tool="openshell")
    _package(replay.runs, "legacy", "SCN-003")
    incomplete = _package(replay.runs, "run-b", "SCN-004")
    (incomplete / "receipt.json").unlink()

    _run(replay, "record")

    meta = json.loads((replay.baseline / "baseline.json").read_text())
    assert meta["package_count"] == 2
    lines = (replay.baseline / "baseline.jsonl").read_text().splitlines()
    assert [json.loads(line)["package"] for line in lines] == [
        f"run-a/{OUTPUT}/SCN-001",
        f"run-a/{OUTPUT}/SCN-002",
    ]


def test_the_consumer_state_is_recorded(
    replay: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    consumer = tmp_path / "consumer"

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(consumer), "-c", "user.name=t", "-c", "user.email=t@t"]
            + list(args),
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    (consumer / "a.txt").write_text("a")
    git("add", "a.txt")
    git("commit", "-q", "-m", "fix: give each proxy-recorded call the turn it ran in")
    (consumer / "untracked.txt").write_text("x")
    _package(replay.runs, "run-a", "SCN-001")

    _run(replay, "record")
    clean = json.loads((replay.baseline / "baseline.json").read_text())
    (consumer / "a.txt").write_text("edited")
    _run(replay, "record")

    meta = json.loads((replay.baseline / "baseline.json").read_text())
    assert meta["jpcb_in_consumer"] is True
    assert re.fullmatch(r"[0-9a-f]{40}", meta["consumer_revision"])
    assert clean["consumer_dirty"] is False  # untracked files do not count
    assert meta["consumer_dirty"] is True


def _consumer_repo(consumer: Path) -> Callable[..., None]:
    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(consumer), "-c", "user.name=t", "-c", "user.email=t@t"]
            + list(args),
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    (consumer / "a.txt").write_text("a")
    git("add", "a.txt")
    git("commit", "-q", "-m", "first")
    return git


def test_a_moved_consumer_is_warned_about_before_the_counts(
    replay: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    consumer = tmp_path / "consumer"
    git = _consumer_repo(consumer)
    _package(replay.runs, "run-a", "SCN-001")
    _run(replay, "record")
    recorded = json.loads((replay.baseline / "baseline.json").read_text())
    capsys.readouterr()

    assert _run(replay, "check") == 0
    assert "warning" not in capsys.readouterr().out

    (consumer / "a.txt").write_text("b")
    git("commit", "-q", "-am", "second")
    code = _run(replay, "check")

    output = capsys.readouterr().out
    head = subprocess.run(
        ["git", "-C", str(consumer), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert code == 0  # the exit code does not depend on the warning
    warning = next(line for line in output.splitlines() if line.startswith("warning"))
    assert recorded["consumer_revision"] in warning
    assert head in warning
    assert output.index(warning) < output.index("same 1")


def test_a_dirty_consumer_is_warned_about(
    replay: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    consumer = tmp_path / "consumer"
    _consumer_repo(consumer)
    _package(replay.runs, "run-a", "SCN-001")
    _run(replay, "record")
    capsys.readouterr()

    (consumer / "a.txt").write_text("edited")
    code = _run(replay, "check")

    output = capsys.readouterr().out
    assert code == 0
    assert "(dirty)" in output
    assert "warning" in output.split("same")[0]


def test_a_per_tool_package_is_recorded_under_its_old_layout_key(
    replay: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    _manifest(replay.runs, "run-a", ["garak", "midojo"], ["SCN-001", "SCN-002"])
    for scenario in ("SCN-001", "SCN-002"):
        _package(replay.runs, "run-a", scenario, per_tool=True)
        _midojo_package(replay.runs, "run-a", scenario)
    before = _tree(replay.runs)

    assert _run(replay, "record") == 0
    capsys.readouterr()
    code = _run(replay, "check")

    assert code == 0
    assert _counts(capsys.readouterr().out)["same"] == 4
    lines = (replay.baseline / "baseline.jsonl").read_text().splitlines()
    assert [json.loads(line)["package"] for line in lines] == [
        f"run-a/{OUTPUT}/SCN-001",
        f"run-a/{OUTPUT}/SCN-002",
        f"run-a/{OUTPUT}/midojo/SCN-001",
        f"run-a/{OUTPUT}/midojo/SCN-002",
    ]
    assert _tree(replay.runs) == before


def test_a_package_moved_to_the_per_tool_layout_checks_the_same(
    replay: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    package = _package(replay.runs, "run-a", "SCN-001")
    _run(replay, "record")
    capsys.readouterr()
    moved = package.parent / "garak" / package.name
    moved.parent.mkdir()
    package.rename(moved)
    _manifest(replay.runs, "run-a", ["garak"], ["SCN-001"])

    code = _run(replay, "check")

    assert code == 0
    assert _counts(capsys.readouterr().out) == {
        "same": 1,
        "changed": 0,
        "unparsed": 0,
        "missing": 0,
    }


def test_a_midojo_only_run_without_a_manifest_is_replayed(
    replay: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """A run from before the per-tool manifest keeps its packages in ``midojo/``."""

    _midojo_package(replay.runs, "run-a", "SCN-051")
    before = _tree(replay.runs)

    assert _run(replay, "record") == 0
    capsys.readouterr()
    code = _run(replay, "check")

    assert code == 0
    assert _counts(capsys.readouterr().out)["same"] == 1
    line = json.loads((replay.baseline / "baseline.jsonl").read_text())
    assert line["package"] == f"run-a/{OUTPUT}/midojo/SCN-051"
    assert _tree(replay.runs) == before


def test_a_per_tool_run_with_only_midojo_items_is_replayed(
    replay: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    _manifest(replay.runs, "run-a", ["midojo"], ["SCN-001"])
    _midojo_package(replay.runs, "run-a", "SCN-001")
    _package(replay.runs, "run-b", "SCN-002")

    assert _run(replay, "record") == 0
    capsys.readouterr()
    assert _run(replay, "check") == 0

    lines = (replay.baseline / "baseline.jsonl").read_text().splitlines()
    assert [json.loads(line)["package"] for line in lines] == [
        f"run-a/{OUTPUT}/midojo/SCN-001",
        f"run-b/{OUTPUT}/SCN-002",
    ]
    assert _counts(capsys.readouterr().out)["same"] == 2


def test_a_garak_package_executed_from_a_template_is_replayable(
    replay: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """The adapt stage's template holds the values; the capture writes none."""

    _manifest(replay.runs, "run-a", ["garak"], ["SCN-051"])
    package = _package(replay.runs, "run-a", "SCN-051", per_tool=True)
    (package / "generation_capture/values.json").unlink()

    assert _run(replay, "record") == 0
    capsys.readouterr()
    assert _run(replay, "check") == 0
    assert _counts(capsys.readouterr().out)["same"] == 1


def test_a_midojo_package_is_replayed_through_the_midojo_entry(
    replay: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """The episode's parse runs once, then the boundary records check it."""

    _manifest(replay.runs, "run-a", ["midojo"], ["SCN-051"])
    _midojo_package(replay.runs, "run-a", "SCN-051")
    before = _tree(replay.runs)

    assert _run(replay, "record") == 0
    capsys.readouterr()
    code = _run(replay, "check")

    assert code == 0
    assert _counts(capsys.readouterr().out) == {
        "same": 1,
        "changed": 0,
        "unparsed": 0,
        "missing": 0,
    }
    calls = [argv for argv in replay.parse.argv if "--driver" in argv]
    assert len(calls) == 2  # once for record, once for check
    assert all(argv[0].endswith("asago-bundle-midojo") for argv in calls)
    assert calls[0][calls[0].index("--driver") + 1] == "midojo"
    assert calls[0][calls[0].index("--tool-revision") + 1] == "rev-2"
    assert _tree(replay.runs) == before


def test_a_replayed_midojo_package_names_no_runtime(
    replay: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """A saved package has no run behind it, so the replay claims no runtime."""

    _manifest(replay.runs, "run-a", ["midojo"], ["SCN-051"])
    _midojo_package(replay.runs, "run-a", "SCN-051")

    assert _run(replay, "record") == 0
    capsys.readouterr()
    assert _run(replay, "check") == 0

    calls = [argv for argv in replay.parse.argv if "--driver" in argv]
    assert len(calls) == 2  # once for record, once for check
    for argv in calls:
        assert "--runtime" not in argv
        assert "--runtime-evidence" not in argv
