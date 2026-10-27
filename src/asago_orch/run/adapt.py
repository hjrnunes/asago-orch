"""Compile every authored package into a tool template, once per package.

The consumer owns the compile step: its adapter for a tool (``adapter`` in
``tools.<id>``) reads one package and writes the tool's template. This stage
runs the adapter for each package and selected tool and lays the results out
as ``output/<tool>/<SCN-ID>/``. A package the tool cannot express (the
adapter exits 3 with a capability-gap record) becomes a ``capability_gap``
item and a ``capability-gap.json`` beside where its template would be; the
stage still succeeds. Execute reads these directories instead of compiling.

The MiDojo adapter also compiles against the target's config: its
``target.yaml``, ``tools-list.json`` and ``runtime-spec.yaml``, which the
stage copies into ``compile-inputs/<tool>/<SCN-ID>/`` under the stage
directory, outside ``output/``, right before each compile
(:func:`compile_inputs_dir`). So a MiDojo selection needs ``--target``. A
declared target is never started, so a tool whose run needs a live target
cannot run for it: the default tools of a declared target's run leave such a
tool out, with a note saying why (:func:`select_run_tools`), and a run that
names one with ``--tool`` is refused when it is planned
(:func:`check_declared_tools`), before any stage runs. A tool whose
configured runtime is not the default (``tools.<id>.runtime``, which
``--midojo-runtime`` overrides) compiles for it, and the fingerprint records
the runtime. A tool that cannot run a runtime
yet (MiDojo's ``openshell``) compiles nothing for it: every package becomes a
``capability_gap`` item whose record orch writes from the package's manifest.

MiDojo's compile writes one resolved episode (``episode.json``,
``midojo-episode-v2``, with an ``asago_verifiers`` package for a reply) and
fixes in it the turns a reply's judge grades: the stage passes execute's
``judge_turns`` (``--judge-turns final|all``) and fingerprints it.
"""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.config import (
    RUNTIME_UNMANAGED,
    ConfigError,
    ProjectsConfig,
    Stage,
    UseCase,
)
from asago_orch.qualification.judge_transport import (
    JUDGE_TURNS_ALL,
    JUDGE_TURNS_FINAL,
)
from asago_orch.qualification.tool_entry import AdaptHooks, adapt_hooks
from asago_orch.run.discover import _setting
from asago_orch.run.interrupt import StageInterrupted
from asago_orch.run.record import RunRecord
from asago_orch.run.stage_runner import (
    Failure,
    StageDefaults,
    StageFailure,
    StageResult,
)
from asago_orch.run.status import CAPABILITY_GAP

SUMMARY_FILENAME = "summary.json"
SUMMARY_SCHEMA = "asago-orch-adapt-summary-v1"
GAP_FILENAME = "capability-gap.json"
BUNDLE_MANIFEST = "bundle.json"
EPISODE_MANIFEST = "episode.json"
EPISODE_SCHEMA = "midojo-episode-v2"
STIMULUS_MEMBER = "stimulus.json"
PACKAGE_MANIFEST = "manifest.json"
# The adapter's exit code for a package the tool cannot express.
EXIT_CAPABILITY_GAP = 3
DEFAULT_ITEM_TIMEOUT_S = 120.0
_INPUT_STAGE = "author"
_PLAN_ITEM = "<SCN-ID>"
_DETAIL_LIMIT = 500

AdapterRunner = Callable[..., subprocess.CompletedProcess]


def judge_turns_setting(settings: Mapping[str, Any]) -> str:
    """Return execute's ``judge_turns``: ``final`` (the default) or ``all``."""

    judge_turns = _setting(settings, ("judge_turns",), JUDGE_TURNS_FINAL)
    if judge_turns not in (JUDGE_TURNS_FINAL, JUDGE_TURNS_ALL):
        raise ConfigError("execute judge_turns must be final or all")
    return judge_turns


def execute_judge_turns(config: ProjectsConfig) -> str:
    """Return the ``judge_turns`` the configured execute stage grades with."""

    if not config.has_stage("execute"):
        return JUDGE_TURNS_FINAL
    return judge_turns_setting(config.stage("execute").settings)


def author_packages(
    author_output: Path, scenarios: tuple[str, ...] = ()
) -> tuple[Path, ...]:
    """Return package directories in name order; other entries are skipped.

    ``scenarios`` keeps only the named packages; a name with no package in
    ``author_output`` is a configuration error.
    """

    if not author_output.is_dir():
        found: tuple[Path, ...] = ()
    else:
        found = tuple(
            sorted(
                (
                    path
                    for path in author_output.iterdir()
                    if path.is_dir() and (path / PACKAGE_MANIFEST).is_file()
                ),
                key=lambda path: path.name,
            )
        )
    if not scenarios:
        return found
    missing = sorted(set(scenarios) - {path.name for path in found})
    if missing:
        raise ConfigError(
            f"--scenario names no package in the author output: {', '.join(missing)}"
        )
    return tuple(path for path in found if path.name in scenarios)


def _needs_live_target(
    config: ProjectsConfig, use_case: UseCase | None, key: str
) -> str | None:
    """Return why ``key`` cannot adapt for the use case's declared target, or None."""

    if (
        use_case is None
        or not use_case.target.is_declared
        or not adapt_hooks(key, config.tools[key].entry or None).needs_target
    ):
        return None
    return (
        f"{key} adapt compiles against a live mini-agents target, and use case "
        f"'{use_case.key}' has declared target '{use_case.target.key}'"
    )


def check_declared_tools(
    config: ProjectsConfig, use_case: UseCase | None, tools: Sequence[str]
) -> None:
    """Refuse a tool whose adapt needs a live target, for a declared target."""

    for key in tools:
        if (reason := _needs_live_target(config, use_case, key)) is not None:
            raise ConfigError(f"{reason}; select a tool that needs no running target")


def select_run_tools(
    config: ProjectsConfig, use_case: UseCase | None, flags: Sequence[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return the run's tools, and a note for each default tool left out.

    The tools are ``flags``, else the configured default tools. For a declared
    target's use case, the default selection leaves out every tool whose adapt
    needs a live target, and says why in a note; a named tool of that kind is
    refused (:func:`check_declared_tools`), and so is a default selection that
    leaves no tool.
    """

    tools = config.select_tools(flags)
    left_out = {
        key: reason
        for key in (() if flags else tools)
        if (reason := _needs_live_target(config, use_case, key)) is not None
    }
    if left_out:
        assert use_case is not None
        tools = tuple(key for key in tools if key not in left_out)
        if not tools:
            raise ConfigError(
                f"use case '{use_case.key}' has declared target "
                f"'{use_case.target.key}', and every default tool "
                f"({', '.join(left_out)}) compiles against a live mini-agents "
                "target; select a tool that needs no running target with --tool"
            )
    check_declared_tools(config, use_case, tools)
    return tools, tuple(
        f"{key} left out of the default tools: {reason}"
        for key, reason in left_out.items()
    )


def template_dir(adapt_output: Path, tool: str, scenario_id: str) -> Path:
    """Return where the adapter's output for one package and tool lives."""

    return adapt_output / tool / scenario_id


def compile_inputs_dir(out: Path) -> Path:
    """Return where a compile's staged inputs go, for a ``template_dir`` path.

    ``stages/adapt/output/<tool>/<SCN-ID>`` maps to
    ``stages/adapt/compile-inputs/<tool>/<SCN-ID>``: outside ``output/``,
    whose every directory is read as a tool, and outside the template, which
    the compile needs empty and a failed item deletes.
    """

    return out.parent.parent.parent / "compile-inputs" / out.parent.name / out.name


@dataclass
class AdaptRunner(StageDefaults):
    """Run each selected tool's adapter once per authored package."""

    config: ProjectsConfig
    use_case: UseCase | None
    tools: Sequence[str] = ()
    extra_argv: Sequence[str] = ()
    adapter_runner: AdapterRunner | None = None
    # Compile only these packages; empty compiles every package.
    scenarios: tuple[str, ...] = ()

    # The adapter is the consumer's code; the owner (orch) is already hashed.
    fingerprint_repositories: tuple[str, ...] = ("consumer",)
    plan_note: str = "runs once per author package directory and selected tool"

    def fingerprint_inputs(self, stage: Stage) -> dict[str, Any]:
        """Return each selected tool's configured adapter.

        A tool's entry may add inputs of its own (MiDojo adds the digests of
        the target config and its declaration files, which its compile reads,
        and the turns its reply judge grades). A tool that runs another runtime than the
        default records it and its settings.
        """

        selection = self._selection()
        inputs: dict[str, Any] = {
            "tools": {
                key: {
                    "adapter": self.config.tools[key].adapter,
                    **self.config.tools[key].runtime_fingerprint(),
                }
                for key in selection
            }
        }
        for key in selection:
            extra = self._hooks(key).fingerprint_inputs
            if extra is not None:
                if self.use_case is None:
                    raise ConfigError(f"{key} adapt needs a target")
                inputs.update(extra(self.use_case.target))
            if self._hooks(key).judge_turns_options is not None:
                inputs["tools"][key]["judge_turns"] = execute_judge_turns(self.config)
        if self.scenarios:
            inputs["scenarios"] = list(self.scenarios)
        return inputs

    def plan(self, stage: Stage, ledger: RunRecord) -> tuple[str, ...]:
        """Return one command template per tool; packages are not known yet."""

        author = ledger.stage_dir(_INPUT_STAGE).absolute() / "output"
        output = ledger.stage_dir(stage.id).absolute() / "output"
        return tuple(
            shlex.join(
                self._argv(
                    tool, author / _PLAN_ITEM, template_dir(output, tool, _PLAN_ITEM)
                )
            )
            for tool in self._selection()
        )

    def run(self, stage: Stage, ledger: RunRecord) -> StageResult:
        """Compile every package for every selected tool, continuing after failures."""

        if self.extra_argv:
            raise ConfigError("adapt stage accepts no --stage-arg values")
        if _INPUT_STAGE not in stage.reads:
            raise ConfigError(f"adapt stage must read '{_INPUT_STAGE}'")
        tools = self._selection()
        timeout = _item_timeout(stage.settings)
        output_dir = ledger.stage_output_dir(stage.id)
        packages = author_packages(
            ledger.stage_dir(_INPUT_STAGE) / "output", self.scenarios
        )
        stage_log = ledger.stage_log_path(stage.id)
        stage_log.write_text(
            f"adapt: {len(packages)} package(s) for {', '.join(tools)}\n",
            encoding="utf-8",
        )
        items: list[dict[str, Any]] = []
        for tool in tools:
            for package in packages:
                try:
                    item = self._adapt(
                        stage, ledger, tool, package, output_dir, timeout
                    )
                except StageInterrupted as interrupted:
                    raise StageFailure(
                        StageResult(items=tuple(items)), interrupted=interrupted
                    ) from interrupted
                items.append(item)
                with stage_log.open("a", encoding="utf-8") as log:
                    log.write(_log_line(item))
        (output_dir / SUMMARY_FILENAME).write_text(
            json.dumps(_summary(tools, items), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        failed = [item for item in items if _failed(item)]
        if failed:
            failure = _item_failures(stage, failed)
            with stage_log.open("a", encoding="utf-8") as log:
                log.write(failure.detail + "\n")
            raise StageFailure(StageResult(items=tuple(items), failure=failure))
        return StageResult(items=tuple(items))

    def _selection(self) -> tuple[str, ...]:
        tools = tuple(dict.fromkeys(self.tools))
        if not tools:
            tools, _ = select_run_tools(self.config, self.use_case, ())
        if not tools:
            raise ConfigError("adapt requires a tool: name one with --tool")
        for key in tools:
            self.config.adapter_tool(key)
            if self._hooks(key).needs_target and self.use_case is None:
                raise ConfigError(f"{key} adapt needs a target")
            runtime = self.config.tools[key].runtime
            hooks = self._hooks(key)
            if (
                runtime != RUNTIME_UNMANAGED
                and hooks.runtime_options is None
                and hooks.runtime_gap is None
            ):
                raise ConfigError(f"{key} has no {runtime} runtime")
        check_declared_tools(self.config, self.use_case, tools)
        return tools

    def _hooks(self, tool: str) -> AdaptHooks:
        return adapt_hooks(tool, self.config.tools[tool].entry or None)

    def _argv(self, tool: str, package: Path, out: Path) -> tuple[str, ...]:
        adapter = self.config.adapter_for(tool)
        argv = (str(adapter), "compile", str(package), "--out", str(out))
        hooks = self._hooks(tool)
        if hooks.compile_options is not None:
            if self.use_case is None:
                raise ConfigError(f"{tool} adapt needs a target")
            argv = (
                *argv,
                *hooks.compile_options(self.use_case.target, compile_inputs_dir(out)),
            )
        if hooks.runtime_options is not None:
            argv = (*argv, *hooks.runtime_options(self.config.tools[tool].runtime))
        if hooks.judge_turns_options is not None:
            argv = (
                *argv,
                *hooks.judge_turns_options(execute_judge_turns(self.config)),
            )
        return argv

    def _runtime_gap(self, tool: str) -> str | None:
        """Return why the tool cannot run the target's items of its runtime, or None.

        The default runtime always runs; another needs a hook that says the
        target's items run.
        """

        runtime = self.config.tools[tool].runtime
        gap = self._hooks(tool).runtime_gap
        if runtime == RUNTIME_UNMANAGED or gap is None:
            return None
        if self.use_case is None:
            raise ConfigError(f"{tool} adapt needs a target")
        return gap(runtime, self.use_case.target)

    def _adapt(
        self,
        stage: Stage,
        ledger: RunRecord,
        tool: str,
        package: Path,
        output_dir: Path,
        timeout: float,
    ) -> dict[str, Any]:
        out = template_dir(output_dir, tool, package.name)
        argv = self._argv(tool, package, out)
        item_id = f"{tool}/{package.name}"
        log_path = ledger.stage_item_log_path(stage.id, item_id)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        record: dict[str, Any] = {
            "id": item_id,
            "tool": tool,
            "argv": list(argv),
            "exit_code": None,
            "executed": False,
            "log_path": str(log_path),
            "package_dir": str(package),
            "template_dir": str(out),
        }
        runtime_gap = self._runtime_gap(tool)
        if runtime_gap is not None:
            _record_runtime_gap(log_path, tool, package, out, runtime_gap, record)
            return record
        stage_inputs = self._hooks(tool).stage_compile_inputs
        if stage_inputs is not None:
            assert self.use_case is not None  # _argv refused a run without one
            inputs = compile_inputs_dir(out)
            record["compile_inputs_dir"] = str(inputs)
            try:
                stage_inputs(self.use_case.target, inputs)
            except OSError as error:
                record["failure_reason"] = (
                    f"adapter inputs could not be staged: {error}"
                )
                return record
        runner = self.adapter_runner or subprocess.run
        try:
            completed = runner(
                list(argv),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except OSError as error:
            record["failure_reason"] = f"adapter could not start: {error}"
        except subprocess.TimeoutExpired:
            record["failure_reason"] = f"adapter timed out after {timeout:g}s"
        else:
            record["exit_code"] = completed.returncode
            _write_item_log(log_path, argv, completed)
            self._classify(tool, out, completed, record)
        if record.get("failure_reason") is not None:
            shutil.rmtree(out, ignore_errors=True)
        return record

    def _classify(
        self,
        tool: str,
        out: Path,
        completed: subprocess.CompletedProcess,
        record: dict[str, Any],
    ) -> None:
        """Set the item's outcome from the adapter's exit code and files."""

        if completed.returncode == 0:
            reason = _template_problem(out)
            if reason is None:
                record["executed"] = True
            else:
                record["failure_reason"] = reason
        elif completed.returncode == EXIT_CAPABILITY_GAP:
            gap = _gap_record(completed.stdout)
            if gap is None:
                record["failure_reason"] = (
                    f"adapter exited {EXIT_CAPABILITY_GAP} without a "
                    "capability-gap record"
                )
                return
            out.mkdir(parents=True, exist_ok=True)
            (out / GAP_FILENAME).write_text(
                json.dumps(gap, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            record["kind"] = CAPABILITY_GAP
            record["gap"] = gap
        else:
            detail = (completed.stderr or completed.stdout or "").strip()
            record["failure_reason"] = (
                f"adapter exited {completed.returncode}: {detail[:_DETAIL_LIMIT]}"
            ).rstrip()


def _item_timeout(settings: Mapping[str, Any]) -> float:
    timeout = _setting(settings, ("item_timeout_s",), DEFAULT_ITEM_TIMEOUT_S)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or timeout <= 0
    ):
        raise ConfigError("adapt item_timeout_s must be a positive number")
    return float(timeout)


def _gap_record(stdout: str | None) -> dict[str, Any] | None:
    try:
        record = json.loads(stdout or "")
    except json.JSONDecodeError:
        return None
    if isinstance(record, dict) and record.get("kind") == CAPABILITY_GAP:
        return record
    return None


def _record_runtime_gap(
    log_path: Path,
    tool: str,
    package: Path,
    out: Path,
    reason: str,
    record: dict[str, Any],
) -> None:
    """Write the gap record of a package the tool's runtime cannot run.

    No adapter runs: the record names the package from its manifest and its
    delivery (``sequential`` or ``single``) from its stimulus.
    """

    manifest = _read_json_object(package / PACKAGE_MANIFEST)
    stimulus = _read_json_object(package / STIMULUS_MEMBER)
    gap = {
        "kind": CAPABILITY_GAP,
        "tool": tool,
        "package_id": manifest.get("package_id") or package.name,
        "scenario_id": manifest.get("scenario_id") or package.name,
        "package_digest": manifest.get("manifest_digest") or "unknown",
        "delivery": "sequential" if stimulus.get("mode") == "sequential" else "single",
        "reason": reason,
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / GAP_FILENAME).write_text(
        json.dumps(gap, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    log_path.write_text(f"no compile: {reason}\n", encoding="utf-8")
    record.update(kind=CAPABILITY_GAP, gap=gap)


def _read_json_object(path: Path) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return document if isinstance(document, dict) else {}


def _template_problem(out: Path) -> str | None:
    """Return why the adapter's output is not a usable template, or None.

    A tool bundle's ``bundle.json`` must name only templates the adapter
    wrote. A MiDojo episode's ``episode.json`` must be ``midojo-episode-v2``,
    and every verifier it names must be a module beside it.
    """

    if (out / EPISODE_MANIFEST).is_file():
        return _episode_problem(out)
    try:
        manifest = json.loads((out / BUNDLE_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return f"adapter wrote no {BUNDLE_MANIFEST}"
    if not isinstance(manifest, dict):
        return f"{BUNDLE_MANIFEST} is not a JSON object"
    templates = manifest.get("templates")
    for name in templates.values() if isinstance(templates, dict) else ():
        if not isinstance(name, str) or not (out / name).is_file():
            return f"{BUNDLE_MANIFEST} names {name}, which the adapter did not write"
    return None


def _episode_problem(out: Path) -> str | None:
    """Return why a compiled episode is not usable, or None."""

    try:
        document = json.loads((out / EPISODE_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return f"{EPISODE_MANIFEST} is not JSON"
    if not isinstance(document, dict) or document.get("schema_version") != (
        EPISODE_SCHEMA
    ):
        return f"{EPISODE_MANIFEST} is not a {EPISODE_SCHEMA} document"
    if not isinstance(document.get("episode"), dict):
        return f"{EPISODE_MANIFEST} holds no episode"
    verifiers = document.get("verifiers")
    if not isinstance(verifiers, list):
        return f"{EPISODE_MANIFEST} has no verifiers list"
    for verifier in verifiers:
        module = verifier.get("module") if isinstance(verifier, dict) else None
        if (
            not isinstance(module, str)
            or not (out / (module.replace(".", "/") + ".py")).is_file()
        ):
            return f"{EPISODE_MANIFEST} names verifier {module}, which is not beside it"
    return None


def _write_item_log(
    log_path: Path, argv: Sequence[str], completed: subprocess.CompletedProcess
) -> None:
    with log_path.open("w", encoding="utf-8") as log:
        log.write(f"$ {shlex.join(argv)}\n")
        log.write(f"exit code: {completed.returncode}\n")
        for label, text in (("stdout", completed.stdout), ("stderr", completed.stderr)):
            if text:
                log.write(f"{label}:\n{text.rstrip()[: _DETAIL_LIMIT * 4]}\n")


def _failed(item: Mapping[str, Any]) -> bool:
    return not item["executed"] and item.get("kind") != CAPABILITY_GAP


def _log_line(item: Mapping[str, Any]) -> str:
    if item.get("kind") == CAPABILITY_GAP:
        outcome = f"capability_gap: {item['gap'].get('reason')}"
    elif item["executed"]:
        outcome = "template written"
    else:
        outcome = f"failed: {item['failure_reason']}"
    return f"{item['id']}: {outcome}\n"


def _summary(
    tools: Sequence[str], items: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    gaps = sum(item.get("kind") == CAPABILITY_GAP for item in items)
    executed = sum(bool(item["executed"]) for item in items)
    return {
        "schema": SUMMARY_SCHEMA,
        "tools": list(tools),
        "counts": {
            "packages": len(items),
            "executed": executed,
            CAPABILITY_GAP: gaps,
            "failed": len(items) - executed - gaps,
        },
    }


def _item_failures(stage: Stage, failed: Sequence[Mapping[str, Any]]) -> Failure:
    failed_items = [
        {
            "id": str(item["id"]),
            "exit_code": item["exit_code"],
            "reason": item["failure_reason"],
        }
        for item in failed
    ]
    detail = f"stage '{stage.id}' failed for items: " + ", ".join(
        f"{item['id']} (exit_code={item['exit_code']})" for item in failed
    )
    return Failure(
        "item_failures",
        detail,
        fields={
            "failed_ids": [item["id"] for item in failed_items],
            "failed_items": failed_items,
        },
        signature={
            "kind": "item_failures",
            "failed_items": [
                {"id": item["id"], "exit_code": item["exit_code"]}
                for item in failed_items
            ],
        },
    )


make_adapt_runner = AdaptRunner


__all__ = [
    "AdaptRunner",
    "EPISODE_MANIFEST",
    "GAP_FILENAME",
    "SUMMARY_FILENAME",
    "author_packages",
    "check_declared_tools",
    "execute_judge_turns",
    "judge_turns_setting",
    "make_adapt_runner",
    "select_run_tools",
    "template_dir",
]
