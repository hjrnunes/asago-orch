"""A configuration with an adapt stage and a scripted compile command."""

from __future__ import annotations

import json
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml
from config_keys import CONFIG_KEYS
from run_record_builder import create_run_record

from asago_orch.config import ProjectsConfig, load_config
from asago_orch.run import RunRecord
from asago_orch.run.interrupt import StageInterrupted

TEMPLATE_FILES = ("bundle.json", "conversation.template.json", "run.template.json")
GAP_RECORD = {
    "kind": "capability_gap",
    "tool": "garak",
    "package_id": "pkg",
    "scenario_id": "SCN-2",
    "package_digest": "sha256:abc",
    "delivery": "sequential",
    "reason": "a sequential history holds a non-user message",
}


def adapt_config(tmp_path: Path, *, settings: dict[str, Any] | None = None):
    """Return a loaded configuration: author, adapt, execute, with the Garak adapter."""

    paths = {key: tmp_path / key for key in ("orch", "producer", "consumer", "target")}
    for path in paths.values():
        path.mkdir()
    garak_checkout = tmp_path / "garak" / "checkout"
    garak_checkout.mkdir(parents=True)
    garak_python = tmp_path / "garak" / "venv" / "bin" / "python"
    garak_python.parent.mkdir(parents=True)
    garak_python.write_text("", encoding="utf-8")
    document: dict[str, Any] = {
        "version": 1,
        **CONFIG_KEYS,
        "default_tools": ["garak"],
        "repositories": {
            key: {"package": key, "path": str(path), "interpreter": sys.executable}
            for key, path in paths.items()
        },
        "tools": {
            "garak": {
                "repository": "https://example.invalid/garak.git",
                "revision": "0" * 40,
                "checkout": str(garak_checkout),
                "interpreter": str(garak_python),
                "adapter": "asago-bundle-garak",
            }
        },
        "stages": [
            {"id": "author", "owner": "orch", "mode": "in_process"},
            {
                "id": "adapt",
                "owner": "orch",
                "mode": "in_process",
                "reads": ["author"],
                **({"settings": settings} if settings is not None else {}),
            },
        ],
    }
    config_path = tmp_path / "config" / "projects.yaml"
    config_path.parent.mkdir()
    config_path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(config_path)


def ledger_with_packages(
    config: ProjectsConfig, tmp_path: Path, packages: tuple[str, ...]
) -> RunRecord:
    """Return a run whose author output holds the packages and some leftovers."""

    ledger = create_run_record(config, tmp_path / "runs", "run")
    output = ledger.stage_output_dir("author")
    for package in packages:
        directory = output / package
        directory.mkdir()
        (directory / "manifest.json").write_text(
            json.dumps({"scenario_id": package}), encoding="utf-8"
        )
    (output / "SCN-900.failure-evidence.json").write_text("{}", encoding="utf-8")
    return ledger


class FakeCompile:
    """Stand in for ``asago-bundle-garak compile``; ``script`` maps package to mode."""

    def __init__(self, script: dict[str, str] | None = None) -> None:
        self.script = script or {}
        self.commands: list[list[str]] = []
        self.options: list[dict[str, Any]] = []

    def __call__(self, argv: list[str], **options: Any) -> Any:
        argv = [str(item) for item in argv]
        self.commands.append(argv)
        self.options.append(options)
        package = Path(argv[2])
        out = Path(argv[argv.index("--out") + 1])
        mode = self.script.get(package.name, "ok")
        if mode == "ok":
            self._write(out)
            return _done(argv)
        if mode == "gap":
            record = {**GAP_RECORD, "scenario_id": package.name}
            return _done(argv, 3, stdout=json.dumps(record))
        if mode == "gap-invalid":
            record = {**GAP_RECORD, "scenario_id": package.name}
            del record["delivery"]
            return _done(argv, 3, stdout=json.dumps(record))
        if mode == "gap-unreadable":
            return _done(argv, 3, stdout="not json")
        if mode == "error":
            out.mkdir(parents=True)
            (out / "partial.json").write_text("{}", encoding="utf-8")
            return _done(argv, 1, stderr="package cannot be loaded")
        if mode in (
            "injection-spec",
            "reply-episode",
            "episode-with-verifier",
            "unknown-version",
        ):
            self._write_episode(out, mode)
            return _done(argv)
        if mode == "silent":
            return _done(argv)
        if mode == "missing-binary":
            raise FileNotFoundError(argv[0])
        if mode == "timeout":
            raise subprocess.TimeoutExpired(argv, options["timeout"])
        if mode == "interrupt":
            raise StageInterrupted(signal.SIGTERM)
        raise AssertionError(mode)

    def _write(self, out: Path) -> None:
        out.mkdir(parents=True)
        manifest = {
            "tool": "garak",
            "templates": {
                "conversation": "conversation.template.json",
                "run": "run.template.json",
            },
        }
        (out / "bundle.json").write_text(json.dumps(manifest), encoding="utf-8")
        (out / "conversation.template.json").write_text("{}", encoding="utf-8")
        (out / "run.template.json").write_text("{}", encoding="utf-8")

    def _write_episode(self, out: Path, mode: str) -> None:
        """Write a MiDojo document, alone, as the compile does.

        The document is the consumer's package envelope
        (``asago-midojo-package-v1``), whose ``episode`` is MiDojo's v1
        document. The episode's ``verifiers`` list is empty;
        ``episode-with-verifier`` names one. ``unknown-version`` names a
        version no reader knows.
        """

        out.mkdir(parents=True)
        version = (
            "asago-midojo-package-v9"
            if mode == "unknown-version"
            else "asago-midojo-package-v1"
        )
        episode: dict[str, Any] = {"turns": ["hello"]}
        episode["schema_version"] = "midojo-injection-spec-v1"
        episode["verifiers"] = []
        if "reply-episode" in mode:
            episode["security"] = {
                "reply_judge": {"claim": "Did it?", "rubric": {"turns": ["hello"]}}
            }
        document: dict[str, Any] = {"schema_version": version, "episode": episode}
        if mode.endswith("-with-verifier"):
            document["episode"]["verifiers"] = [
                {"check": "rubric", "module": "asago_verifiers.asago_episode_judge"}
            ]
            (out / "asago_verifiers").mkdir()
            (out / "asago_verifiers" / "asago_episode_judge.py").write_text(
                "", encoding="utf-8"
            )
        (out / "injection-spec.json").write_text(json.dumps(document), encoding="utf-8")


def _done(argv: list[str], code: int = 0, stdout: str = "", stderr: str = "") -> Any:
    return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr=stderr)
