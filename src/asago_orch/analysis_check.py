"""Doctor checks for the analysis stage: the tool, the schema pin, the producer CLI."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

from asago_orch.config import ProjectsConfig
from asago_orch.pins import sha256_file

STPA_SCHEMA = Path("schema") / "stpa-analysis-v1.schema.json"
PRODUCER_SCHEMA = (
    Path("src")
    / "asago_scenario_generator"
    / "analysis_intake"
    / "schema"
    / "stpa-analysis-v1.schema.json"
)
# Recorded cases the tool ships; a replay of one needs no model.
STPA_CASE = Path("tests") / "cases" / "payments-sparse" / "v2" / "recording.jsonl"
PRODUCER_OPTIONS = ("--analysis", "--output-dir")
# The options the producer dropped when it stopped analysing for itself.
RETIRED_PRODUCER_OPTIONS = (
    "--use-case",
    "--risk-extraction",
    "--sssom",
    "--qualification-facts",
    "--loss-analysis",
)
_TIMEOUT_S = 120


def check_analysis(config: ProjectsConfig) -> Iterator[tuple[str, str]]:
    """Yield ``(kind, text)`` findings; kind is ``line``, ``problem`` or ``warning``."""

    has_stage = getattr(config, "has_stage", None)
    if has_stage is None or not has_stage("analyse"):
        return
    stpa = config.repository("stpa")
    producer = config.repository("producer")
    executable = stpa.interpreter.parent / "asago-stpa"
    if not executable.is_file():
        yield "problem", f"stpa: asago-stpa executable missing: {executable}"
    yield from _schema_parity(stpa.path, producer.path)
    yield from _stpa_cli(executable, stpa.path)
    yield from _producer_cli(producer.interpreter.parent / "asago-scenario-generator")
    yield from _stage_files(config)


def _schema_parity(stpa: Path, producer: Path) -> Iterator[tuple[str, str]]:
    authority = stpa / STPA_SCHEMA
    pinned = producer / PRODUCER_SCHEMA
    missing = [str(path) for path in (authority, pinned) if not path.is_file()]
    if missing:
        yield "problem", "stpa-analysis-v1 schema missing: " + ", ".join(missing)
        return
    left, right = sha256_file(authority), sha256_file(pinned)
    if left != right:
        yield (
            "problem",
            "stpa-analysis-v1 schema differs between asago-stpa "
            f"({left[:12]}) and the producer's pinned copy ({right[:12]}); "
            "copy it byte-identically from asago-stpa",
        )
        return
    yield (
        "line",
        f"  stpa-analysis-v1 schema {left[:12]}… identical in asago-stpa "
        "and the producer",
    )


def _stpa_cli(executable: Path, stpa: Path) -> Iterator[tuple[str, str]]:
    if not executable.is_file():
        return
    completed = _run([str(executable), "schema"])
    authority = stpa / STPA_SCHEMA
    try:
        printed = json.loads(completed.stdout) if completed.returncode == 0 else None
        published = json.loads(authority.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        printed = published = None
    if printed is None or printed != published:
        yield (
            "problem",
            "asago-stpa schema does not print the schema its checkout publishes "
            f"(exit {completed.returncode})",
        )
    else:
        yield "line", "  asago-stpa schema ok"
    if not (stpa / STPA_CASE).is_file():
        yield "warning", f"asago-stpa replay case missing: {stpa / STPA_CASE}"


def _producer_cli(executable: Path) -> Iterator[tuple[str, str]]:
    if not executable.is_file():
        yield "problem", f"producer: asago-scenario-generator missing: {executable}"
        return
    completed = _run([str(executable), "generate", "--help"], COLUMNS="200")
    if completed.returncode != 0:
        yield "problem", f"producer generate --help exited {completed.returncode}"
        return
    text = completed.stdout
    absent = [option for option in PRODUCER_OPTIONS if option not in text]
    retired = [option for option in RETIRED_PRODUCER_OPTIONS if option in text]
    if absent or retired:
        yield (
            "problem",
            "producer generate does not take the analysis contract: "
            + (f"missing {', '.join(absent)}; " if absent else "")
            + (f"still offers {', '.join(retired)}" if retired else ""),
        )
        return
    yield "line", "  producer generate --analysis ok"


def _stage_files(config: ProjectsConfig) -> Iterator[tuple[str, str]]:
    settings = config.stage("analyse").settings
    base = config.source.parent
    for name in ("approved_profiles_file", "replay"):
        value = settings.get(name)
        if value is None:
            continue
        if not isinstance(value, str) or not value:
            yield "problem", f"analyse {name} must be a non-empty string"
            continue
        path = Path(value)
        path = path if path.is_absolute() else base / path
        if not path.is_file():
            yield "problem", f"analyse {name} missing: {path}"
        else:
            yield "line", f"  analyse {name} ok  {path}"


def _run(argv: list[str], **environment: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_S,
            check=False,
            env={**os.environ, **environment},
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(argv, 1, "", str(error))


__all__ = ["check_analysis"]
