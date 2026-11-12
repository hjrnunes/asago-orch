"""A compiled package of another version is refused by name.

A MiDojo adapter's compile writes the consumer's package envelope
(``asago-midojo-package-v1``) into ``injection-spec.json``. A compile from a
future consumer may name ``asago-midojo-package-v9``: the adapt stage, which
runs the compile, refuses that document, naming the file, the version it
holds and the one the runner reads.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from config_keys import CONFIG_KEYS
from run_record_builder import create_run_record

from asago_orch.config import ProjectsConfig, load_config
from asago_orch.qualification.midojo_package import ENVELOPE_SCHEMA
from asago_orch.run.adapt import make_adapt_runner
from asago_orch.run.stage_runner import StageFailure

# The envelope version a future consumer may write.
FUTURE_SCHEMA = "asago-midojo-package-v9"


def _config(tmp_path: Path) -> ProjectsConfig:
    """Return a config with an author and an adapt stage, one tool, no target."""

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
            },
        ],
    }
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(path)


def _ledger_with_package(config: ProjectsConfig, tmp_path: Path) -> Any:
    """Return a run whose author output holds one package directory."""

    ledger = create_run_record(config, tmp_path / "runs", "run")
    package = ledger.stage_output_dir("author") / "SCN-001"
    package.mkdir(parents=True)
    (package / "manifest.json").write_text(
        json.dumps({"scenario_id": "SCN-001"}), encoding="utf-8"
    )
    return ledger


def _future_document() -> dict[str, Any]:
    """Return a package document that names a future envelope version."""

    return {
        "schema_version": FUTURE_SCHEMA,
        "episode": {
            "schema_version": "midojo-injection-spec-v1",
            "turns": ["hello"],
            "verifiers": [],
        },
    }


class FutureCompile:
    """Stand in for the adapter's compile, writing the future document."""

    def __call__(self, argv: list[str], **options: Any) -> Any:
        out = Path(argv[argv.index("--out") + 1])
        out.mkdir(parents=True)
        (out / "injection-spec.json").write_text(
            json.dumps(_future_document()), encoding="utf-8"
        )
        return subprocess.CompletedProcess(argv, 0)


def test_the_adapt_stage_refuses_a_compiled_package_of_another_version(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    ledger = _ledger_with_package(config, tmp_path)
    runner = make_adapt_runner(
        config, None, tools=("garak",), adapter_runner=FutureCompile()
    )

    with pytest.raises(StageFailure) as raised:
        runner.run(config.stage("adapt"), ledger)

    # The item's reason names the file, the version it holds and the one the
    # runner reads; the compiled document is removed with the failed item.
    item = raised.value.result.items[0]
    assert item["failure_reason"] == (
        f"injection-spec.json names schema version {FUTURE_SCHEMA!r}; "
        f"the runner reads {ENVELOPE_SCHEMA}"
    )
    assert not (ledger.stage_output_dir("adapt") / "garak" / "SCN-001").exists()
