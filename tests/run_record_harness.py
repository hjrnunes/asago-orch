"""Harness that drives ``RunRunner`` end to end and captures its run records.

The characterization tests in ``test_run_record_identity.py`` use it to pin the
bytes a run leaves on disk (``run.json``, every ``stage.json``, the stage logs)
and the documents the stage fingerprints hash. Only timestamps, durations,
process ids, the config digest and machine paths are normalized.

The pipeline is the five configured stages. ``discover`` and ``execute`` are
the real in-process stage classes with fake command runners. ``score`` is a
stand-in: the real score stage reads the gold directory, and these tests never
read it. Every path the harness reads lies under the ``tmp_path`` of the test.

``StandInStage`` speaks two dialects of the in-process stage interface (the
one that mutates the ledger and the one that returns a ``StageResult``) so the
same cases run before and after that interface changed.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import signal
import sys
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest import mock

import yaml
from config_keys import CONFIG_KEYS

from asago_orch.config import ConfigError, load_config
from asago_orch.pins import RepositoryPin, capture_pins, sha256_file
from asago_orch.run import RunRecord, RunRecordError, RunRunner, output_digest
from asago_orch.run import runner as runner_module
from asago_orch.run.discover import make_discover_runner
from asago_orch.run.execute import make_execute_runner
from asago_orch.run.interrupt import StageInterrupted
from asago_orch.run.record import OS_METADATA_NAMES

PYTHON = sys.executable
TARGET = "demo"
SNAPSHOT_DIRECTORY = Path(__file__).parent / "snapshots" / "run_records"
# Discover validates the runtime context against its schema, which fixes the
# digest as 64 lowercase hex characters.
PROFILE_DIGEST = "0" * 64

_TIME_KEYS = frozenset({"started_at", "ended_at", "created_at", "captured_at"})
_MASKED_KEYS = {
    "duration_s": "<duration>",
    "runner_pid": "<pid>",
    "config_digest": "<config-digest>",
    "fingerprint": "<fingerprint>",
}


def build_config(
    root: Path,
    *,
    items: Sequence[str] = ("A", "B", "C"),
    analytical_only: Sequence[str] = ("D",),
    failing: Sequence[str] = (),
    with_report: bool = False,
):
    """Write the repositories, target bundle, profiles and projects.yaml.

    ``with_report`` appends an in-process stage no registry supplies.
    """

    paths = {key: root / key for key in ("orch", "producer", "consumer", "target")}
    for path in paths.values():
        path.mkdir()
    garak_checkout = root / "garak" / "checkout"
    garak_checkout.mkdir(parents=True)
    garak_python = root / "garak" / "venv" / "bin" / "python"
    garak_python.parent.mkdir(parents=True)
    garak_python.write_text("", encoding="utf-8")
    profiles = paths["producer"] / "config" / "model-profiles.yaml"
    profiles.parent.mkdir()
    profiles.write_text(
        yaml.safe_dump(
            {
                "gemma4-oc": {
                    "base_url": "http://models.invalid",
                    "model": "m",
                    "api_key": "not-a-secret",
                },
                "judge-profile": {"base_url": "http://judge.invalid", "model": "j"},
            }
        ),
        encoding="utf-8",
    )
    bundle = root / "data" / "targets" / TARGET
    bundle.mkdir(parents=True)
    names = {
        "use_case": "use-case.txt",
        "risk_extraction": "risk-extraction.json",
        "sssom": "sssom.tsv",
        "qualification_facts": "qualification-facts.yaml",
        "runtime_contract": "runtime-contract.json",
    }
    for name in names.values():
        (bundle / name).write_text(f"bundle {name}\n", encoding="utf-8")
    (bundle / "target.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": "target-bundle-v1",
                "target": TARGET,
                "inputs": {key: f"{TARGET}/{name}" for key, name in names.items()},
                "discovery": {
                    "target_id": "mini-demo",
                    "authorization_scope_id": "demo-safe-local",
                    "read_only_operations": ["get_item"],
                    "mutating_operations": ["set_item"],
                    "mcp": {"port": 8888, "path": "/sse"},
                    "capture": {"query_source": "use_case"},
                },
            }
        ),
        encoding="utf-8",
    )
    document: dict[str, Any] = {
        "version": 1,
        "python_floor": ">=3.11",
        **CONFIG_KEYS,
        "gold_dir": "data/gold",
        "target_bundles": {"root": "data/targets"},
        "repositories": {
            key: {"package": key, "path": str(path), "interpreter": PYTHON}
            for key, path in paths.items()
        },
        "default_tools": ["garak"],
        "tools": {
            "garak": {
                "repository": "https://example.invalid/garak.git",
                "revision": "0" * 40,
                "adapter": "asago-bundle-garak",
                "checkout": str(garak_checkout),
                "interpreter": str(garak_python),
            }
        },
        "stages": _stages(items, analytical_only, failing),
    }
    if with_report:
        document["stages"].append(
            {"id": "report", "owner": "orch", "mode": "in_process", "reads": ["score"]}
        )
    path = root / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_default_like(path)


def load_default_like(path: Path):
    """Load a configuration as a run on the default one sees it.

    The snapshots characterize records that name no ``--config``; a run that
    names one adds ``--config`` to each launcher command line.
    """

    return dataclasses.replace(load_config(path), explicit_source=False)


def _stages(
    items: Sequence[str], analytical_only: Sequence[str], failing: Sequence[str]
) -> list[dict[str, Any]]:
    analytical = repr(
        yaml.safe_dump(
            {
                "observation": {
                    "assessment": {
                        "disposition": "analytical_only",
                        "reason": "no_observable_outcome",
                    }
                }
            }
        )
    )
    writes = [
        f"(scenarios / '{name}.yaml').write_text("
        f"{analytical if name in analytical_only else repr(name)})"
        for name in (*items, *analytical_only)
    ]
    writes.extend(
        f"(scenarios / '{name}.feature').write_text('Feature: {name}')"
        for name in (*items, *analytical_only)
    )
    generate = (
        "from pathlib import Path; "
        "scenarios=Path(r'{output_dir}')/'scenarios'; "
        "scenarios.mkdir(parents=True); " + "; ".join(writes)
    )
    author = (
        "import sys\nfrom pathlib import Path\nitem=Path(sys.argv[1])\n"
        f"if item.stem in {tuple(failing)!r}:\n    raise SystemExit(7)\n"
        "package=Path(r'{output_dir}')/item.stem\n"
        "package.mkdir()\n"
        "package.joinpath('manifest.json').write_text("
        "'{\"scenario_id\": \"' + item.stem + '\"}')"
    )
    return [
        {
            "id": "discover",
            "owner": "orch",
            "mode": "in_process",
            "target_inputs": [
                "use_case",
                "risk_extraction",
                "sssom",
                "qualification_facts",
                "runtime_contract",
            ],
            "settings": {
                "profiles_file": "config/model-profiles.yaml",
                "discovery_profile": "gemma4-oc",
                "capture_query_profile": "gemma4-oc",
            },
        },
        {
            "id": "generate",
            "owner": "producer",
            "mode": "subprocess",
            "reads": ["discover"],
            "argv": [PYTHON, "-c", generate],
        },
        {
            "id": "author",
            "owner": "consumer",
            "mode": "subprocess",
            "reads": ["generate"],
            "foreach": {
                "glob": "{input:generate}/scenarios/*.yaml",
                "pair_suffix": ".feature",
            },
            "argv": [PYTHON, "-c", author, "{item}"],
        },
        {
            "id": "execute",
            "owner": "orch",
            "mode": "in_process",
            "reads": ["author"],
            "settings": {
                "launcher": "asago_orch.qualification.run_fresh_package_live",
                "profile": "gemma4-oc",
                "profiles_file": "config/model-profiles.yaml",
                "item_timeout_s": 30,
            },
        },
        {
            "id": "score",
            "owner": "orch",
            "mode": "in_process",
            "reads": ["discover", "generate", "author", "execute"],
        },
    ]


def fixed_pins(config):
    """Pins that name no git state, so fingerprints do not depend on the host."""

    pins = capture_pins(config, captured_at="2026-01-01T00:00:00+00:00")
    repositories = {
        key: RepositoryPin(
            key=key,
            package=pin.package,
            path=pin.path,
            commit=str(index) * 40,
            branch="main",
            dirty=False,
        )
        for index, (key, pin) in enumerate(sorted(pins.repositories.items()), 1)
    }
    return dataclasses.replace(pins, repositories=repositories)


def _argument(argv: Sequence[str], flag: str) -> Path:
    return Path(argv[list(argv).index(flag) + 1])


def fake_discover_commands(
    *,
    start_exit: int = 0,
    discovery_exit: int = 0,
    capture_exit: int = 0,
    stop_exit: int = 0,
    interrupt_at: str | None = None,
    raise_at: str | None = None,
) -> Callable[[Sequence[str], Path, Path, float], int]:
    """Fake the lifecycle, scanner and capture commands of the discover stage."""

    def invoke(argv: Sequence[str], _cwd: Path, log_path: Path, _timeout: float) -> int:
        label = _discover_label(argv)
        with log_path.open("a", encoding="utf-8") as log:
            log.write(f"fake {label}\n")
        if label == interrupt_at:
            raise StageInterrupted(signal.SIGTERM)
        if label == raise_at:
            raise ValueError("fake command exploded")
        if label == "start-safe":
            return start_exit
        if label == "stop-safe":
            return stop_exit
        if label == "mcp":
            if discovery_exit:
                return discovery_exit
            output = _argument(argv, "--output-dir")
            output.mkdir(parents=True)
            (output / "execution-target-profile.json").write_text(
                json.dumps({"semantic_digest": PROFILE_DIGEST}), encoding="utf-8"
            )
        elif label == "capture":
            output = _argument(argv, "--output")
            output.mkdir(parents=True)
            if capture_exit:
                return capture_exit
            (output / "runtime-context.json").write_text(
                json.dumps(
                    {"state": {"seed": True}, "target_profile_digest": PROFILE_DIGEST}
                ),
                encoding="utf-8",
            )
        return 0

    return invoke


def _discover_label(argv: Sequence[str]) -> str:
    for label in ("start-safe", "verify-safe", "stop-safe"):
        if label in argv:
            return label
    if any("asago-target-scan" in part for part in argv):
        return "mcp"
    return "capture"


def fake_launcher(
    behaviors: Mapping[str, str] | None = None,
) -> Callable[[Sequence[str], Path, Path, float], int]:
    """Fake the execute launcher.

    A behavior is ``ok`` (default), ``crash`` (exit 2, no files), ``preflight``
    (a rejection file, exit 1), ``interrupt`` or ``explode`` (raise).
    """

    plan = dict(behaviors or {})

    def invoke(argv: Sequence[str], _cwd: Path, log_path: Path, _timeout: float) -> int:
        package = _argument(argv, "--package").name
        behavior = plan.get(package, "ok")
        with log_path.open("a", encoding="utf-8") as log:
            log.write(f"fake launcher {behavior}\n")
        if behavior == "interrupt":
            raise StageInterrupted(signal.SIGTERM)
        if behavior == "explode":
            raise RuntimeError("fake launcher exploded")
        if behavior == "crash":
            return 2
        run_dir = _argument(argv, "--run-dir")
        run_dir.mkdir()
        if behavior == "preflight":
            (run_dir / "preflight.json").write_text(
                json.dumps({"reason": "fake rejection"}), encoding="utf-8"
            )
            return 1
        (run_dir / "receipt.json").write_text(
            json.dumps(
                {
                    "status": "completed",
                    "package_digest": f"pkg-{package}",
                    "observation": {"outcome": "detected"},
                    "detectors": [{"detector": "Rubric", "outcome": "detected"}],
                }
            ),
            encoding="utf-8",
        )
        return 0

    return invoke


@dataclass
class StandInStage:
    """An in-process stage with the hooks of a real one and a scripted ending.

    ``behaviour`` is ``ok``, ``crash``, ``config``, ``interrupt`` (items and
    subprocesses reach the record) or ``bare_interrupt`` (nothing does).
    """

    behaviour: str = "ok"
    items: tuple[str, ...] = ("p1", "p2")
    profiles_file: Path | None = None
    hooks_raise: bool = False
    plan_error: bool = False
    fingerprint_repositories: tuple[str, ...] = ()
    plan_note: str = "stand-in note"
    calls: list[str] = field(default_factory=list)

    def fingerprint_inputs(self, stage) -> dict[str, Any]:
        if self.hooks_raise:
            raise ConfigError("stand-in inputs unavailable")
        return {"stand_in": "inputs-v1"}

    def fingerprint_profiles(self, stage) -> dict[str, tuple[str, Path]]:
        if self.hooks_raise:
            raise ConfigError("stand-in profiles unavailable")
        assert self.profiles_file is not None
        return {"judge": ("judge-profile", self.profiles_file)}

    def reuse_output(self, stage) -> tuple[str, str]:
        return "probes", "*/judge-*.json"

    def plan(self, stage, ledger) -> tuple[str, ...]:
        if self.plan_error:
            raise RunRecordError("input is unreadable")
        return ("stand-in", "<SCN-ID>")

    plan_argv = plan

    def _work(self, stage, ledger) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        self.calls.append(stage.id)
        output = ledger.stage_output_dir(stage.id)
        (output / "report.txt").write_text("stand-in report\n", encoding="utf-8")
        reply = output / "probes" / "p1" / "judge-1.json"
        reply.parent.mkdir(parents=True)
        reply.write_text('{"reply": 1}', encoding="utf-8")
        ledger.stage_log_path(stage.id).write_text("stand-in ran\n", encoding="utf-8")
        items = [{"id": name, "exit_code": 0, "log_path": None} for name in self.items]
        subprocesses = [{"kind": "probe", "argv": ["probe"], "exit_code": 0}]
        return items, subprocesses

    def _unexpected(self) -> None:
        if self.behaviour == "crash":
            raise RuntimeError("stand-in crashed")
        if self.behaviour == "config":
            raise ConfigError("stand-in misconfigured")
        if self.behaviour == "bare_interrupt":
            raise StageInterrupted(signal.SIGTERM)

    def __call__(self, stage, ledger) -> None:
        items, subprocesses = self._work(stage, ledger)
        self._unexpected()
        record = ledger.stage(stage.id)
        record.items = list(items)
        record.subprocesses = list(subprocesses)
        if self.behaviour == "interrupt":
            raise StageInterrupted(signal.SIGTERM)

    def run(self, stage, ledger):
        from asago_orch.run.stage_runner import StageFailure, StageResult

        items, subprocesses = self._work(stage, ledger)
        self._unexpected()
        result = StageResult(items=tuple(items), subprocesses=tuple(subprocesses))
        if self.behaviour == "interrupt":
            raise StageFailure(result, interrupted=StageInterrupted(signal.SIGTERM))
        return result


class FingerprintSpy:
    """Stand in for ``hashlib`` in the runner module and keep what it hashes."""

    def __init__(self) -> None:
        self.documents: list[tuple[str | None, bytes]] = []
        self.current: str | None = None

    def sha256(self, data: bytes = b""):
        self.documents.append((self.current, data))
        return hashlib.sha256(data)


@dataclass
class Recorded:
    """One run: its record, its result, and what the run raised."""

    run: RunRecord
    result: Any = None
    raised: str | None = None
    exception: BaseException | None = None


class Pipeline:
    """Build runs of the five-stage pipeline in one temporary directory."""

    def __init__(self, root: Path, **config_options: Any) -> None:
        self.root = root
        self.config = build_config(root, **config_options)
        self.bundle = self.config.target_bundle(TARGET)
        self.spy = FingerprintSpy()
        self.recorded: list[Recorded] = []

    def stand_in(self, behaviour: str = "ok", **options: Any) -> StandInStage:
        profiles = self.root / "producer" / "config" / "model-profiles.yaml"
        return StandInStage(behaviour, profiles_file=profiles, **options)

    def registry(
        self,
        *,
        discover: Mapping[str, Any] | None = None,
        launcher: Mapping[str, str] | None = None,
        score: Any = None,
    ) -> dict[str, Any]:
        return {
            "discover": make_discover_runner(
                self.config,
                self.bundle,
                command_runner=fake_discover_commands(**(discover or {})),
            ),
            "execute": make_execute_runner(
                self.config, self.bundle, command_runner=fake_launcher(launcher)
            ),
            "score": score if score is not None else self.stand_in(),
        }

    def new_run(
        self, run_id: str, *, reused_from: str | None = None, persist: bool = True
    ) -> RunRecord:
        return RunRecord.create(
            self.root / "runs",
            pins=fixed_pins(self.config),
            config_digest=sha256_file(self.config.source),
            stage_ids=[stage.id for stage in self.config.stages],
            run_id=run_id,
            reused_from=reused_from,
            target={"key": TARGET},
            persist=persist,
        )

    def runner(
        self, run: RunRecord, registry: Mapping[str, Any], **options: Any
    ) -> RunRunner:
        return RunRunner(
            self.config,
            run,
            in_process=registry,
            target_bundle=self.bundle,
            **options,
        )

    def go(
        self,
        run_id: str,
        registry: Mapping[str, Any] | None = None,
        *,
        reuse_from: str | None = None,
        launch_fault_at: int | None = None,
        runner_options: Mapping[str, Any] | None = None,
        **execute_options: Any,
    ) -> Recorded:
        """Execute a run, keeping whatever it raises."""

        run = self.new_run(run_id, reused_from=reuse_from)
        runner = self.runner(
            run,
            registry if registry is not None else self.registry(),
            **(runner_options or {}),
        )
        if reuse_from is not None:
            execute_options["reuse"] = self.root / "runs" / reuse_from
        recorded = Recorded(run)
        self.spy.current = run_id
        with (
            self._launch_fault(launch_fault_at),
            mock.patch.object(runner_module, "hashlib", self.spy),
        ):
            try:
                recorded.result = runner.execute(**execute_options)
            except BaseException as exc:  # noqa: BLE001 - the case records it
                recorded.raised = f"{type(exc).__name__}: {exc}"
                recorded.exception = exc
        self.recorded.append(recorded)
        return recorded

    def plan(self, registry: Mapping[str, Any]) -> list[dict[str, Any]]:
        run = self.new_run("planned", persist=False)
        planned = self.runner(run, registry).plan()
        return [dataclasses.asdict(outcome) for outcome in planned]

    @staticmethod
    def _launch_fault(at: int | None):
        if at is None:
            return nullcontext()
        calls = {"count": 0}
        real = runner_module.launch

        def faulty(*args: Any, **kwargs: Any) -> int:
            calls["count"] += 1
            if calls["count"] == at:
                raise StageInterrupted(signal.SIGTERM)
            return real(*args, **kwargs)

        return mock.patch.object(runner_module, "launch", faulty)

    def snapshot(self, **extra: Any) -> dict[str, Any]:
        """Return the normalized records of every run, plus ``extra`` values."""

        document: dict[str, Any] = {
            "runs": {
                item.run.run_id: self._capture(item)
                for item in self.recorded
                if item.run.persist
            },
            "fingerprints": [
                {"run": run_id, "document": json.loads(data)}
                for run_id, data in self.spy.documents
            ],
            **extra,
        }
        return self._normalise(document)

    def _capture(self, item: Recorded) -> dict[str, Any]:
        root = item.run.path
        stages: dict[str, Any] = {}
        for directory in sorted((root / "stages").iterdir()):
            record = json.loads((directory / "stage.json").read_text(encoding="utf-8"))
            self._check_fingerprint(item.run.run_id, record)
            stages[directory.name] = {
                "stage": record,
                "logs": {
                    path.relative_to(directory).as_posix(): path.read_text(
                        encoding="utf-8"
                    )
                    for path in sorted(directory.rglob("*.log"))
                    + sorted(directory.glob("log.txt"))
                },
            }
        return {
            "raised": item.raised,
            "result": _result_document(item.result),
            "run": json.loads((root / "run.json").read_text(encoding="utf-8")),
            "stages": stages,
            "files": sorted(
                path.relative_to(root).as_posix()
                for path in root.rglob("*")
                if path.is_file()
            ),
        }

    def _check_fingerprint(self, run_id: str, record: Mapping[str, Any]) -> None:
        recorded = record.get("fingerprint")
        if recorded is None:
            return
        digests = {
            hashlib.sha256(data).hexdigest()
            for owner, data in self.spy.documents
            if owner == run_id
        }
        assert recorded in digests, (run_id, record["id"])

    def _text(self, item: str) -> str:
        roots = sorted(
            {str(self.root), str(self.root.resolve())}, key=len, reverse=True
        )
        for root in roots:
            item = item.replace(root, "<ROOT>")
        item = item.replace(PYTHON, "<PYTHON>")
        return item.replace(str(Path(PYTHON).parent), "<PYTHON-BIN>")

    def _digest_map(self) -> dict[str, str]:
        """Map each digest that depends on a machine path to a stable one.

        A file that names the temporary root (the execute summary) hashes
        differently on every run. Its digest, and the tree digest of the
        directory that holds it, are replaced by the digest of the same
        content with the root normalized.
        """

        mapping: dict[str, str] = {}
        for item in self.recorded:
            if not item.run.persist:
                continue
            directories = [
                *item.run.path.glob("stages/*/output"),
                *item.run.path.glob("stages/*/reused-output"),
            ]
            for directory in directories:
                files: dict[str, str] = {}
                for path in sorted(directory.rglob("*")):
                    if not path.is_file() or path.name in OS_METADATA_NAMES:
                        continue
                    data = path.read_bytes()
                    stable = hashlib.sha256(
                        self._text(data.decode("utf-8")).encode("utf-8")
                    ).hexdigest()
                    mapping[hashlib.sha256(data).hexdigest()] = stable
                    files[path.relative_to(directory).as_posix()] = stable
                tree = json.dumps(files, separators=(",", ":"), sort_keys=True)
                mapping[output_digest(directory)["tree_sha256"]] = hashlib.sha256(
                    tree.encode()
                ).hexdigest()
        return mapping

    def _normalise(self, value: Any) -> Any:
        digests = self._digest_map()

        def text(item: str) -> str:
            return digests.get(item) or self._text(item)

        def walk(node: Any, key: str | None = None) -> Any:
            if key in _TIME_KEYS:
                return None if node is None else "<time>"
            if key in _MASKED_KEYS:
                return None if node is None else _MASKED_KEYS[key]
            if isinstance(node, dict):
                return {
                    text(str(name)): walk(child, name) for name, child in node.items()
                }
            if isinstance(node, list | tuple):
                return [walk(child) for child in node]
            if isinstance(node, str):
                return text(node)
            return node

        return walk(value)


def _result_document(result: Any) -> dict[str, Any] | None:
    if result is None:
        return None
    return {
        "selected": list(result.selected),
        "succeeded": list(result.succeeded),
        "failed": list(result.failed),
        "blocked": list(result.blocked),
        "reused": list(result.reused),
        "partial": list(result.partial),
        "outcomes": [dataclasses.asdict(outcome) for outcome in result.outcomes],
    }


def dump(document: Any) -> str:
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
