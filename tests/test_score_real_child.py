"""Run score's real probe child in the consumer's interpreter, with no Garak.

No fakes: the child is the real ``asago_orch.qualification.oracle_test_detector``
started the way score starts it (the consumer's interpreter, ``PYTHONPATH`` at
orch's ``src``), over a parity package whose probes are tool calls, so no judge
and no network is involved.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from artifact_package_builder import V5, write_artifact_package

from asago_orch.config import ConfigError, load_config
from asago_orch.score.consumer_preflight import EVALUATORS, preflight
from asago_orch.score.oracle_tests import ProbeCommand

ORCH = Path(__file__).resolve().parents[1]
PARITY = Path(__file__).parent / "qualification" / "fixtures" / "oracle_parity"
COMMAND_ATTEMPT_PACKAGES = ("airbnb-SCN-057", "occiai-SCN-002")


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _expected_results(name: str, package: Path) -> Any:
    """Return the recorded results with the compiled package's digest.

    The parity fixture's recorded ``package_digest`` names the package as it
    was rebuilt when the builder named a v5 handoff input; the builder now
    names v6, which reseals the manifest. The recorded outcomes are unchanged,
    so only the digest is swapped for the package's own.
    """

    results = _read(PARITY / name / "expected" / "results.json")
    from asago_orch.qualification.package_loader import load_artifact_package

    results["package_digest"] = load_artifact_package(package).digest
    return results


def _parity_package(name: str, root: Path) -> Path:
    case = PARITY / name
    meta = _read(case / "package.json")
    members = {
        path.relative_to(case / "members").as_posix(): path.read_bytes()
        for path in sorted((case / "members").rglob("*"))
        if path.is_file()
    }
    return write_artifact_package(
        root,
        members,
        package_id=meta["package_id"],
        scenario_id=meta["scenario_id"],
        schema_version=V5,
    )


@pytest.fixture
def consumer_python() -> Path:
    """Return the consumer interpreter; skip only when the checkout is absent.

    A checkout that exists but cannot import the evaluators fails the test.
    """

    try:
        consumer = load_config().repository("consumer")
    except ConfigError as exc:
        pytest.skip(f"the consumer checkout is not configured: {exc}")
    if not consumer.exists():
        pytest.skip(f"no consumer checkout or interpreter: {consumer.interpreter}")
    try:
        preflight(consumer.interpreter, ORCH)
    except ConfigError as exc:
        pytest.fail(f"the consumer interpreter cannot import the evaluators: {exc}")
    return consumer.interpreter


@pytest.mark.parametrize("name", COMMAND_ATTEMPT_PACKAGES)
def test_the_real_probe_child_runs_in_the_consumer_interpreter_without_garak(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    consumer_python: Path,
) -> None:
    missing = tmp_path / "no-garak"
    monkeypatch.setenv("ASAGO_ORCH_GARAK_CHECKOUT", str(missing))
    monkeypatch.setenv("ASAGO_ORCH_GARAK_PYTHON", str(missing / "bin" / "python"))
    command = ProbeCommand(
        python=consumer_python,
        launcher="asago_orch.qualification.oracle_test_detector",
        cwd=ORCH,
        source_root=ORCH / "src",
        timeout_s=120.0,
    )
    package = _parity_package(name, tmp_path / "package")
    output = tmp_path / "results.json"
    argv = command.argv(package, PARITY / name / "probes.json", output)

    done = subprocess.run(
        argv,
        cwd=command.cwd,
        env=command.environment(None),
        capture_output=True,
        text=True,
        timeout=command.timeout_s,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert not (missing).exists()
    assert "garak" not in done.stderr.lower()
    assert _read(output) == _expected_results(name, package)


def test_the_consumer_interpreter_names_both_evaluators(consumer_python: Path) -> None:
    assert set(preflight(consumer_python, ORCH)) == set(EVALUATORS)
