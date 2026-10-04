"""Offline tests of the Docker detector adapter.

A fake ``subprocess.run`` stands in for the Docker CLI, so these tests need no
daemon or image. The real-container checks are marked ``integration``.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from asago_orch.docker_path import DockerNotFoundError
from asago_orch.qualification import detector_runtime_adapter as adapter

_DETECTOR = b"def evaluate(evidence):\n    return evidence['detector_result']\n"
_RESULT = {
    "outcome": "detected",
    "reason": "fixture",
    "evidence_refs": ["detector_result"],
    "claim_level": "command_attempt",
}
_EVIDENCE = {"detector_result": _RESULT}


def _package(root: Path) -> Path:
    members = {
        "plan.json": b'{"runtime_contract":{"setup_permissions":[]}}\n',
        "stimulus.json": b'{"user_text":"refund"}\n',
        "setup.json": b"[]\n",
        "bindings.json": b"[]\n",
        "prerequisites.json": b"[]\n",
        "detector.py": _DETECTOR,
        "inputs.json": b'{"runtime_contract":{},"inventory":{}}\n',
    }
    manifest = {
        "schema_version": "artifact-package-v2",
        "package_id": "pkg-adapter",
        "scenario_id": "scenario-adapter",
        "input_kind": "scenario-handoff-v1",
        "source_digests": {"input": "a" * 64},
        "members": [
            {
                "path": name,
                "media_type": "text/x-python"
                if name.endswith(".py")
                else "application/json",
                "length": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
            for name, content in sorted(members.items())
        ],
        "authoring": {"attempts": 1},
        "detector_interface": "evaluate(evidence: dict) -> dict",
        "runtime_capabilities": {},
        "creation_model": {},
    }
    manifest["manifest_digest"] = hashlib.sha256(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    root.mkdir()
    for name, content in members.items():
        (root / name).write_bytes(content)
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


def _mount_source(argv: list[str], destination: str) -> Path:
    for index, item in enumerate(argv):
        if item == "--mount" and f"dst={destination}," in argv[index + 1]:
            fields = dict(
                part.split("=", 1) for part in argv[index + 1].split(",") if "=" in part
            )
            return Path(fields["src"])
    raise AssertionError(f"no mount for {destination}")


class FakeDocker:
    """Record Docker invocations and answer ``docker run`` with a scripted reply."""

    def __init__(
        self,
        *,
        returncode: int = 0,
        stdout: bytes | None = None,
        raises: BaseException | None = None,
    ) -> None:
        self.returncode = returncode
        self.stdout = (
            json.dumps({"status": "ok", "result": _RESULT}).encode()
            if stdout is None
            else stdout
        )
        self.raises = raises
        self.calls: list[tuple[list[str], dict[str, Any]]] = []
        self.mounted: dict[str, bytes] = {}

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        self.calls.append((list(argv), kwargs))
        if argv[1] == "run":
            for destination in (
                "/input/detector.py",
                "/input/evidence.json",
                "/runner.py",
            ):
                self.mounted[destination] = _mount_source(
                    argv, destination
                ).read_bytes()
            if self.raises is not None:
                raise self.raises
        stdout = self.stdout if argv[1] == "run" else b""
        return subprocess.CompletedProcess(argv, self.returncode, stdout, b"")

    def commands(self, subcommand: str) -> list[list[str]]:
        return [argv for argv, _ in self.calls if argv[1] == subcommand]


@pytest.fixture
def docker_cli(tmp_path: Path) -> str:
    path = tmp_path / "bin" / "docker"
    path.parent.mkdir()
    path.write_text("", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def _execute(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    docker_cli: str,
    fake: FakeDocker,
    **kwargs: Any,
) -> adapter.DetectorExecution:
    monkeypatch.setattr(adapter.subprocess, "run", fake)
    return adapter.execute_detector(
        _package(tmp_path / "package"), _EVIDENCE, docker_path=docker_cli, **kwargs
    )


def test_completed_run_mounts_exact_detector_bytes_and_returns_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, docker_cli: str
) -> None:
    fake = FakeDocker()

    execution = _execute(tmp_path, monkeypatch, docker_cli, fake)

    assert execution.status == "completed"
    assert execution.failure is None
    assert execution.result == _RESULT
    assert fake.mounted["/input/detector.py"] == _DETECTOR
    assert json.loads(fake.mounted["/input/evidence.json"]) == _EVIDENCE
    assert execution.detector_sha256 == execution.detector_sha256_after
    assert execution.package_digest == execution.package_digest_after
    assert execution.docker_argv == tuple(fake.commands("run")[0])


def test_container_is_sandboxed_and_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, docker_cli: str
) -> None:
    fake = FakeDocker()

    _execute(tmp_path, monkeypatch, docker_cli, fake)

    (run,) = fake.commands("run")
    assert run[0] == docker_cli
    for flag, value in (
        ("--network", "none"),
        ("--cap-drop", "ALL"),
        ("--security-opt", "no-new-privileges"),
        ("--memory", "128m"),
        ("--pids-limit", "64"),
    ):
        assert run[run.index(flag) + 1] == value
    assert "--read-only" in run
    mounts = [run[i + 1] for i, item in enumerate(run) if item == "--mount"]
    assert mounts and all(mount.endswith(",readonly") for mount in mounts)
    assert run[run.index("/runner.py") - 2] == adapter.PYTHON_IMAGE
    name = run[run.index("--name") + 1]
    assert [docker_cli, "rm", "--force", name] in fake.commands("rm")
    run_kwargs = fake.calls[0][1]
    assert run_kwargs["stdin"] is subprocess.DEVNULL
    assert set(run_kwargs["env"]) <= {"PATH", "DOCKER_CONFIG", "DOCKER_HOST"}


@pytest.mark.parametrize(
    ("stdout", "failure"),
    [
        (
            json.dumps({"status": "error", "error": "KeyError: 'x'"}).encode(),
            "detector runtime error: KeyError: 'x'",
        ),
        (b"Traceback", "detector container failed with exit code 3"),
    ],
)
def test_nonzero_exit_fails_with_the_runner_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    docker_cli: str,
    stdout: bytes,
    failure: str,
) -> None:
    execution = _execute(
        tmp_path, monkeypatch, docker_cli, FakeDocker(returncode=3, stdout=stdout)
    )

    assert execution.status == "failed"
    assert execution.result is None
    assert execution.failure == failure


@pytest.mark.parametrize(
    ("stdout", "failure"),
    [
        (b"not json", "detector protocol error"),
        (b'{"status": "pending"}', "detector container failed with exit code 0"),
        (
            json.dumps(
                {"status": "ok", "result": {**_RESULT, "outcome": "maybe"}}
            ).encode(),
            "detector result outcome is invalid",
        ),
        (
            json.dumps(
                {"status": "ok", "result": {**_RESULT, "evidence_refs": ["absent"]}}
            ).encode(),
            "evidence path segment is missing: absent",
        ),
    ],
)
def test_malformed_output_fails_without_a_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    docker_cli: str,
    stdout: bytes,
    failure: str,
) -> None:
    execution = _execute(tmp_path, monkeypatch, docker_cli, FakeDocker(stdout=stdout))

    assert execution.status == "failed"
    assert execution.result is None
    assert execution.failure is not None
    assert execution.failure.startswith(failure)


def test_timeout_removes_the_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, docker_cli: str
) -> None:
    fake = FakeDocker(
        raises=subprocess.TimeoutExpired(cmd="docker", timeout=2, output=b"partial")
    )

    execution = _execute(tmp_path, monkeypatch, docker_cli, fake, timeout_seconds=2)

    assert execution.status == "timeout"
    assert execution.result is None
    assert execution.failure == "detector exceeded 2s wall-clock timeout"
    assert execution.stdout == b"partial"
    (run,) = fake.commands("run")
    name = run[run.index("--name") + 1]
    assert [docker_cli, "rm", "--force", name] in fake.commands("rm")


def test_missing_docker_fails_before_any_container_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeDocker()

    def no_docker(_preferred: str | None = None) -> str:
        raise DockerNotFoundError("no executable docker CLI found")

    monkeypatch.setattr(adapter, "resolve_docker_path", no_docker)
    monkeypatch.setattr(adapter.subprocess, "run", fake)

    execution = adapter.execute_detector(_package(tmp_path / "package"), _EVIDENCE)

    assert execution.status == "failed"
    assert execution.failure == (
        "detector runtime unavailable: no executable docker CLI found"
    )
    assert execution.docker_argv == ()
    assert fake.calls == []
