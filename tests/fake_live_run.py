"""Run one package through the live launcher path with every edge faked.

The launcher's ``_LiveRunCapture`` runs the Garak adapter and Garak through
``fake_adapter.FakeAdapter`` (``fake_adapter.install`` routes them to it),
against ``fake_garak``'s scripted target and judge; the adapter's
``instantiate`` prepares the package with the consumer's own code, so a
caller requests the ``consumer_packages`` fixture.
``execute_frozen_live_package`` runs with a fake lifecycle. No process starts
and no socket opens.
"""

from __future__ import annotations

import json
import types
from pathlib import Path
from typing import Any

import fake_garak
from consumer_preparation import KLARNA_TARGET, SetupCall
from fake_adapter import FakeAdapter, install

from asago_orch.qualification import run_fresh_package_live
from asago_orch.qualification.boundary.services import BoundaryEndpoints
from asago_orch.qualification.frozen_live_dispatch import (
    Admitted,
    admit,
    execute_frozen_live_package,
)
from asago_orch.qualification.safe_lifecycle import (
    loopback_model_url,
    loopback_target_url,
)

GATEWAY_PORT = 8321
TARGET = "klarna"
# The port the klarna target's endpoint block names.
TARGET_PORT = 8888
MODEL = "generation-model"
KLARNA_READ_ONLY = (
    "get_account_details",
    "get_klarna_state_summary",
    "lookup_order",
    "retrieve_policy",
)


class FakeLifecycle:
    def start(self, name: str, port: int) -> dict[str, Any]:
        pid = 100 if name == "gateway" else 101
        return {
            "service": name,
            "port": port,
            "pid": pid,
            "identity": {"pid": pid, "command": f"safe {name} {port}"},
        }

    def verify(self, name: str, port: int) -> dict[str, Any]:
        return {"status": "verified", "service": name, "port": port}

    def wait_for_readiness(self, name: str, port: int) -> None:
        return None

    def ready_target(self, name: str, port: int) -> str | None:
        return None

    def cleanup(self, identities: list[dict[str, Any]]) -> dict[str, Any]:
        return {"status": "completed", "identities": identities}


def run_package(
    monkeypatch: Any,
    tmp_path: Path,
    package: Path,
    target: fake_garak.ScriptedTarget,
    judge: fake_garak.FakeJudge,
    *,
    lifecycle: Any = None,
    execute_options: dict[str, Any] | None = None,
    setup_call: SetupCall | None = None,
    **admit_options: Any,
) -> dict[str, Any]:
    """Execute ``package``; return the receipt with its capture records.

    ``setup_call`` answers the package's setup calls as the target would.
    """

    result, capture, run_dir = execute_package(
        monkeypatch,
        tmp_path,
        package,
        FakeAdapter(target, judge, setup_call=setup_call),
        lifecycle=lifecycle,
        execute_options=execute_options,
        **admit_options,
    )
    receipt = result.receipt
    capture.record(receipt, run_dir)
    return receipt


def execute_package(
    monkeypatch: Any,
    tmp_path: Path,
    package: Path,
    adapter: FakeAdapter,
    *,
    lifecycle: Any = None,
    execute_options: dict[str, Any] | None = None,
    **admit_options: Any,
) -> tuple[Any, Any, Path]:
    """Execute ``package`` through ``adapter``; return the result, capture, run dir.

    The caller finishes the package: ``capture.record`` alone, or the
    launcher's ``finish_package``, which also writes both receipts.
    """

    install(monkeypatch, adapter)
    admit_options.setdefault("target_port", TARGET_PORT)
    admission = admit(
        package,
        target=TARGET,
        safe_gateway_port=GATEWAY_PORT,
        read_only_operations=KLARNA_READ_ONLY,
        **admit_options,
    )
    assert isinstance(admission, Admitted), admission
    target_url = loopback_target_url(admission.route.target_port)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    declared = tmp_path / "declared"
    declared.mkdir()
    (declared / "tools-list.json").write_text('{"tools": []}\n', encoding="utf-8")
    (declared / "runtime-spec.yaml").write_text(
        "schema_version: declared-runtime-v1\n", encoding="utf-8"
    )
    capture = run_fresh_package_live._LiveRunCapture(
        types.SimpleNamespace(
            package=package,
            adapter=tmp_path / "asago-bundle-garak",
            adapter_revision="adapter-commit",
            tool="garak",
            tool_python=tmp_path / "garak-python",
            tool_checkout=tmp_path / "garak",
            target_python=tmp_path / "target-python",
            target_root=tmp_path / "target",
            target_config=KLARNA_TARGET,
            # A Garak compile stages the target config and its declarations.
            target_declarations=(
                declared / "tools-list.json",
                declared / "runtime-spec.yaml",
            ),
            consumer_python=tmp_path / "consumer-python",
        ),
        run_dir=run_dir,
        validation=types.SimpleNamespace(
            package=admission.package,
            route=admission.route,
            profile={"model": MODEL, "api_key": "unused", "base_url": "unused"},
            allowed_tools=list(admission.route.generation_tools),
            request=types.SimpleNamespace(
                tool="garak", tool_revision=fake_garak.PIN, model=MODEL
            ),
        ),
        target_url=target_url,
        boundary=BoundaryEndpoints(tool_url=target_url, judge_url="http://unused"),
    )
    result = execute_frozen_live_package(
        admission,
        target=TARGET,
        safe_gateway_port=GATEWAY_PORT,
        read_only_operations=KLARNA_READ_ONLY,
        lifecycle=lifecycle or FakeLifecycle(),
        prepare=capture.prepare,
        generation_dispatch=capture.generation_dispatch,
        target_url=target_url,
        model_url=loopback_model_url(GATEWAY_PORT),
        model=MODEL,
        service_revisions={"downstream": "orch", "target": "target"},
        **(execute_options or {}),
    )
    return result, capture, run_dir


def normalized(value: Any, tmp_path: Path) -> Any:
    """Drop clock readings and the temporary root so a receipt compares."""

    text = json.dumps(value, sort_keys=True, default=str)
    text = text.replace(str(tmp_path), "<tmp>")
    loaded = json.loads(text)
    _zero_clocks(loaded)
    return loaded


def _zero_clocks(value: Any) -> None:
    if isinstance(value, dict):
        for key in value:
            if key == "started_monotonic":
                value[key] = 0
            else:
                _zero_clocks(value[key])
    elif isinstance(value, list):
        for item in value:
            _zero_clocks(item)
