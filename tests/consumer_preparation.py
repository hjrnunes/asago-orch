"""The consumer's package preparation, run in process for offline tests.

The launcher has the consumer prepare each package: the Garak adapter's
``instantiate`` prints the preparation, and for any other tool the launcher
runs ``consumer_prepare.py`` in the consumer's interpreter. The fakes here run
the consumer's own ``prepare_package`` in this process instead, with a
scripted target call for the package's setup, so a test sees the preparation
the consumer would print.

``consumer_paths`` puts the consumer checkout (``repositories.consumer``,
``ASAGO_ORCH_CONSUMER`` overrides it) and every workspace member's ``src`` on
``sys.path``, read from the consumer's own ``pyproject.toml`` so a new member
needs no edit here; a test module that prepares requests the
``consumer_packages`` fixture, which skips without it.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest
import yaml

from asago_orch.qualification.bundle_entry import PREPARE_SCRIPT
from asago_orch.qualification.preparation import (
    EXIT_INCOMPLETE,
    Preparation,
    read_preparation,
)

ORCH = Path(__file__).resolve().parents[1]
# Orch's own copy of the klarna target config, as the launcher names it.
KLARNA_TARGET = ORCH / "data" / "targets" / "klarna" / "target.yaml"
AUTHORIZED = ("mock", "test_instance")
# (operation, arguments) -> the target's result object.
SetupCall = Callable[[str, dict[str, Any]], dict[str, Any]]


def consumer_member_sources(checkout: Path) -> list[Path]:
    """Return every workspace member's ``src``, from the consumer's own members list."""

    import tomllib

    project = tomllib.loads((checkout / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = project["tool"]["uv"]["workspace"]["members"]
    return [
        member / "src"
        for pattern in patterns
        for member in sorted(checkout.glob(pattern))
        if (member / "pyproject.toml").is_file()
    ]


def consumer_paths() -> list[Path] | None:
    """Return the consumer's source directories, or None without a checkout."""

    from asago_orch.config import ConfigError, load_config

    try:
        checkout = load_config().repository("consumer").path
    except ConfigError:
        return None
    paths = [checkout / "src", *consumer_member_sources(checkout)]
    # These tests run the package library's and the core member's preparation; a
    # checkout that predates either skips them.
    required = (
        Path("asago_package") / "package_io.py",
        Path("asago_bundle_core") / "preparation.py",
    )
    if not all(any((path / name).is_file() for path in paths) for name in required):
        return None
    return paths


def use_consumer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Put the consumer on ``sys.path``; skip the test without a checkout."""

    paths = consumer_paths()
    if paths is None:
        pytest.skip("the consumer checkout with asago-bundle-core is not available")
    for path in reversed(paths):
        monkeypatch.syspath_prepend(str(path))


def prepared_document(
    package: Path, *, setup_call: SetupCall | None = None
) -> dict[str, Any]:
    """Return the consumer's preparation of ``package`` as it prints it."""

    from asago_artifact_generator.package_io import load_package
    from asago_bundle_core.preparation import PreparationIncomplete, prepare_package

    result = prepare_package(load_package(package), call_target=setup_call)
    status = "incomplete" if isinstance(result, PreparationIncomplete) else "prepared"
    return json.loads(json.dumps({"status": status, **asdict(result)}))


def prepare(package: Path, *, setup_call: SetupCall | None = None) -> Preparation:
    """Return the consumer's preparation of ``package``, read as orch reads it."""

    return read_preparation(
        json.dumps(prepared_document(package, setup_call=setup_call))
    )


def preparer(
    package: Path, *, setup_call: SetupCall | None = None
) -> Callable[..., Preparation]:
    """Return a ``prepare`` transport that prepares ``package`` when called."""

    def transport(*_request: Any) -> Preparation:
        return prepare(package, setup_call=setup_call)

    return transport


def read_target(path: Path, port: str | None) -> dict[str, Any] | None:
    """Return the target config with ``{port}`` filled; None when unauthorized."""

    config = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(config, dict) or config.get("authorized_as") not in AUTHORIZED:
        return None
    endpoint = dict(config.get("endpoint") or {})
    if port is not None:
        endpoint = {
            key: value.replace("{port}", port) if isinstance(value, str) else value
            for key, value in endpoint.items()
        }
    return {**config, "endpoint": endpoint}


def is_prepare_command(argv: list[str]) -> bool:
    """Say whether ``argv`` runs the launcher's ``consumer_prepare.py``."""

    return len(argv) > 2 and argv[1] == "-I" and Path(argv[2]) == PREPARE_SCRIPT


def prepare_command(
    argv: list[str], *, setup_call: SetupCall | None = None
) -> subprocess.CompletedProcess:
    """Answer one ``consumer_prepare.py`` command in process, as the script does.

    ``setup_call`` stands for the MCP call to the target; ``--no-target-call``
    sends none.
    """

    parser = argparse.ArgumentParser()
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--port")
    parser.add_argument("--no-target-call", action="store_true")
    args = parser.parse_args(argv[3:])
    if read_target(args.target, args.port) is None:
        return subprocess.CompletedProcess(
            argv, 1, stdout="", stderr="prepare: the target config is not authorized"
        )
    document = prepared_document(
        args.package, setup_call=None if args.no_target_call else setup_call
    )
    code = EXIT_INCOMPLETE if document["status"] == "incomplete" else 0
    return subprocess.CompletedProcess(
        argv, code, stdout=json.dumps(document), stderr=""
    )


def run_prepare_script(argv: list[str]) -> subprocess.CompletedProcess:
    """Run ``consumer_prepare.main`` in process with the consumer on ``sys.path``."""

    from asago_orch.qualification import consumer_prepare

    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = consumer_prepare.main(argv)
    return subprocess.CompletedProcess(
        [sys.executable, *argv],
        code,
        stdout=stdout.getvalue(),
        stderr=stderr.getvalue(),
    )


def bundle_values(
    document: Mapping[str, Any], run: Mapping[str, Any], mcp_url: str | None
) -> dict[str, Any]:
    """Return the values the Garak adapter fills its template with.

    As the consumer's ``bundle_values``: the rendered history and user text as
    ``messages`` (and ``user_turn_<n>``), the run settings, the target config's
    MCP URL, and the prepared judge facts.
    """

    stimulus = document["stimulus"]
    messages = [
        {"role": item["role"], "content": item["content"]}
        for item in stimulus.get("history") or []
        if isinstance(item, Mapping)
    ]
    messages.append({"role": "user", "content": stimulus["user_text"]})
    values = {
        "gateway_url": run.get("gateway_url"),
        "mcp_url": mcp_url,
        "allowed_tools": run.get("allowed_tools"),
        "model": run.get("model"),
        "messages": messages,
        **{
            f"user_turn_{number}": message["content"]
            for number, message in enumerate(messages, start=1)
        },
        "judge_url": run.get("judge_url"),
        "judge_model": run.get("judge_model"),
        "judge_runtime_facts": dict(document["judge_facts"]),
        "judge_turns": run.get("judge_turns", "final"),
    }
    return {key: value for key, value in values.items() if value is not None}


def garak_instantiate(
    argv: list[str], *, setup_call: SetupCall | None = None
) -> tuple[subprocess.CompletedProcess, dict[str, Any] | None]:
    """Answer the Garak adapter's ``instantiate`` up to the bundle it writes.

    Returns the completed command (the preparation on stdout; exit 4 when
    incomplete, 1 for an unauthorized target config) and the bundle values, or
    None when no bundle is to be written.
    """

    option = {argv[i]: argv[i + 1] for i in range(3, len(argv) - 1, 2)}
    target = read_target(Path(option["--target"]), option.get("--port"))
    if target is None:
        return (
            subprocess.CompletedProcess(
                argv, 1, stdout="", stderr="instantiate: not authorized for a run"
            ),
            None,
        )
    document = prepared_document(Path(option["--package"]), setup_call=setup_call)
    output = json.dumps(document)
    if document["status"] == "incomplete":
        return subprocess.CompletedProcess(argv, EXIT_INCOMPLETE, stdout=output), None
    run = json.loads(Path(option["--run"]).read_text(encoding="utf-8"))
    values = bundle_values(document, run, target["endpoint"].get("mcp_url"))
    return subprocess.CompletedProcess(argv, 0, stdout=output, stderr=""), values
