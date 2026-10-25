"""Discover starts the target with its state summary listed; execute does not.

mini-agents leaves ``get_<domain>_state_summary`` out of ``tools/list`` unless
the server starts with ``--state-summary`` or ``MINI_AGENTS_STATE_SUMMARY=1``.
The klarna target config's endpoint block adds the flag to ``start`` in the
discover stage only (``start_stage``) and names the variable in ``unset_env``.
The scanner profiles only listed tools and capture selects its state observer
from that profile, so a target started without the flag leaves capture no
observer to read. These tests start the configured mini-agents checkout's safe
klarna server on a free loopback port, once from the lifecycle command
discover builds and once through the lifecycle execute's live dispatch builds,
from the shipped klarna target config, and run capture's observer selection
and state read against it. The profile is the klarna fixture cut down to the
tools the server lists, as a scan of that server leaves it. No model is called
and nothing leaves ``127.0.0.1``; the tests skip when the target's environment
is absent.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from asago_orch.config import load_config
from asago_orch.qualification import run_recipe
from asago_orch.qualification.capture_runtime_context import (
    author_context,
    capture_target,
    select_state_observer,
)
from asago_orch.qualification.frozen_live_dispatch import _active_lifecycle
from asago_orch.qualification.mcp_child import list_tool_records, mcp_session
from asago_orch.qualification.safe_lifecycle import (
    SafeService,
    current_identity_or_none,
    loopback_target_url,
    port_is_listening,
    select_free_port,
    start_safe_service,
    stop_safe_service,
    wait_for_ports,
    wait_for_stopped_process,
)
from asago_orch.qualification.target_launch import TargetLaunch
from asago_orch.run.discover import DiscoverRunner

CONFIG = load_config(None, os.environ)
TARGET = CONFIG.repository("target")
DOMAIN = "klarna"
# The variable mini-agents also lists the observer under.
STATE_SUMMARY_ENV = "MINI_AGENTS_STATE_SUMMARY"
OBSERVER = f"get_{DOMAIN}_state_summary"
FIXTURE_PROFILE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "profiles" / f"{DOMAIN}.json"
)
READY_SECONDS = 60.0
NO_OBSERVER = (
    "automatic capture requires exactly one verified zero-argument state observer"
)

pytestmark = pytest.mark.skipif(
    not (TARGET.path / ".venv" / "bin" / "python").is_file(),
    reason=f"the target's environment is absent at {TARGET.path}/.venv",
)


def _discover_service(state_dir: Path, port: int) -> SafeService:
    """Build the target service from the lifecycle command discover runs."""

    target = CONFIG.target(DOMAIN)
    command = DiscoverRunner._lifecycle_command(
        "start",
        target=SimpleNamespace(
            manifest=target.manifest, discovery=SimpleNamespace(mcp_port=port)
        ),
        orch_python=Path("python"),
        target_repository=TARGET,
        lifecycle_dir=state_dir,
    )
    module = command.index("asago_orch.qualification.run_recipe")
    args = run_recipe.build_parser().parse_args(command[module + 1 :])
    return run_recipe._target_service(args)


@contextmanager
def _serving(service: SafeService, state_dir: Path) -> Iterator[str]:
    """Start ``service`` through the safe lifecycle and yield its MCP URL."""

    start_safe_service(service, state_dir=state_dir, log_path=state_dir / "log")
    try:
        wait_for_ports([service.port], timeout=READY_SECONDS, probe=port_is_listening)
        yield loopback_target_url(service.port)
    finally:
        stop_safe_service(
            service,
            state_dir=state_dir,
            current_identity=current_identity_or_none,
            wait=lambda pid: wait_for_stopped_process(pid, timeout=10.0),
        )


@contextmanager
def _execute_serving(
    state_dir: Path, port: int, environment: dict[str, str]
) -> Iterator[str]:
    """Start the target through execute's lifecycle and yield its MCP URL.

    ``_active_lifecycle`` is the factory ``execute_frozen_live_package`` uses;
    its start, readiness wait, verification and cleanup run as a dispatch
    session runs them for the target. Only the gateway is left out.
    """

    route = SimpleNamespace(
        scenario_id="SCN-STATE-SUMMARY",
        gateway_port=CONFIG.safe_gateway_port,
        target_domain=DOMAIN,
        target_port=port,
        seed=None,
    )
    lifecycle = _active_lifecycle(
        None,
        route=route,  # type: ignore[arg-type]
        state_dir=state_dir,
        target=TargetLaunch.from_config(
            CONFIG.target(DOMAIN).manifest, root=TARGET.path, python=TARGET.interpreter
        ),
        gateway_config_source=TARGET.path / CONFIG.gateway_config_name,
        environment=environment,
    )
    started = lifecycle.start(DOMAIN, port)
    try:
        lifecycle.wait_for_readiness(DOMAIN, port)
        lifecycle.verify(DOMAIN, port)
        yield loopback_target_url(port)
    finally:
        assert lifecycle.cleanup([started])["complete"]


async def _listed_tools(url: str) -> set[str]:
    async with mcp_session(url) as session:
        return {tool["name"] for tool in await list_tool_records(session)}


def _scanned_profile(listed: set[str]) -> dict[str, Any]:
    """Return the fixture profile restricted to the tools the server lists."""

    profile = copy.deepcopy(json.loads(FIXTURE_PROFILE.read_text("utf-8")))
    for member in ("resources", "interpretations"):
        profile[member] = [
            item for item in profile[member] if item["tool_name"] in listed
        ]
    return profile


def _capture_state(url: str) -> dict[str, Any]:
    """Select the observer from the scanned profile and read the state."""

    profile = _scanned_profile(asyncio.run(_listed_tools(url)))
    resource = select_state_observer(profile)
    capture = asyncio.run(
        capture_target(
            url,
            resource["tool_name"],
            expected_state_tool={
                "name": resource["tool_name"],
                "description": resource.get("description", ""),
                "parameters": resource["input_schema"],
            },
        )
    )
    return author_context(capture)["state"]


def test_capture_reads_the_state_of_the_target_discover_starts(
    tmp_path: Path,
) -> None:
    port = select_free_port()
    service = _discover_service(tmp_path / "lifecycle", port)
    assert "--state-summary" in service.start
    assert STATE_SUMMARY_ENV in service.unset_env

    with _serving(service, tmp_path) as url:
        state = _capture_state(url)

    assert state["orders"]


def test_the_target_execute_starts_keeps_the_state_summary_hidden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Neither the operator's shell nor the environment execute hands its
    # lifecycle (the gateway's) may list it for the agent under test.
    monkeypatch.setenv(STATE_SUMMARY_ENV, "1")
    port = select_free_port()
    service = TargetLaunch.from_config(
        CONFIG.target(DOMAIN).manifest, root=TARGET.path, python=TARGET.interpreter
    ).service(port=port, stage="execute")
    assert "--state-summary" not in service.start
    assert STATE_SUMMARY_ENV in service.unset_env

    with _execute_serving(tmp_path, port, {STATE_SUMMARY_ENV: "1"}) as url:
        listed = asyncio.run(_listed_tools(url))
        assert OBSERVER not in listed
        with pytest.raises(ValueError, match=NO_OBSERVER):
            select_state_observer(_scanned_profile(listed))
