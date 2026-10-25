"""What orch adds for an item that runs the target in OpenShell.

An ``openshell`` item has its tool create one sandbox per evaluation from the
pinned sandbox image; the target and its gateway (OGX) run inside it. Orch
starts no target, gateway or MCP proxy for it. It keeps the model relay and
the judge proxy on loopback, which the sandbox reaches as
``host.openshell.internal``, and the tool's control plane on its loopback
port. MiDojo's episode runner runs the ``unmanaged`` runtime only, so a MiDojo
openshell item is a capability gap (``midojo_entry.runtime_gap``) and none
of this runs for it; these pieces were built for MiDojo's earlier
``midojo-run`` path and serve a tool whose runner supplies the runtime.

This module holds the item's own pieces:

- ``OpenshellItem``: the run's OpenShell gateway, the agent timeout, the image
  ID the run's preflight resolved, and the item's control token.
- ``sandbox_values``: the six sandbox values the bundle's template requires.
- ``run_timeout`` and ``item_timeout``: how long the item's ``run`` phase and
  its whole launcher may take, from the agent timeout and the planned turns.
- ``check_sandboxes``: after the item, list the sandboxes left in the
  workspace of the item's MiDojo run, through the OpenShell SDK in MiDojo's
  interpreter. A sandbox left is ``openshell_sandbox_left``.
- ``redact_token``: replace the control token in the files the item captured.
"""

from __future__ import annotations

import json
import re
import secrets
import subprocess
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .boundary.loopback import sandbox_url

# The system message the agent gets. On the unmanaged path midojo-run sends
# MiDojo's ``_resolve_system_message`` of the suite module as ``instructions``,
# and the bundle's suite module (``asago_suite.suite``) defines no
# ``SYSTEM_MESSAGE``, so the agent gets the empty string. An openshell item
# hands the sandbox's agent command the same one.
AGENT_INSTRUCTIONS = ""
SANDBOX_LEFT = "openshell_sandbox_left"
SANDBOX_CHECK_FAILED = "openshell_sandbox_check_failed"
# The run's process group outlived the SIGKILL grace: a MiDojo process may
# still use a sandbox or write a capture, so neither check can be trusted.
RUN_GROUP_ALIVE = "openshell_run_group_alive"
SANDBOX_CHECK = "openshell-sandboxes.json"
# The suffix of a capture's redacted copy, written when the raw capture may
# still have a writer (``detach_redacted``).
REDACTED_SUFFIX = ".redacted"
# The label MiDojo puts on the OpenShell workspace of each of its runs.
RUN_LABEL = "midojo.run-id"
LIST_TIMEOUT_SECONDS = 60.0
# What one openshell run spends besides its agent's turns. MiDojo waits up to
# 120 s for the sandbox to be ready, 120 s for its deletion and 120 s for the
# run's workspace to drain, and up to 15 s for the sandbox's log sync; then it
# grades (a reply package's judge included), and run_midojo.py reads the run
# and the evaluation back, up to 30 s each. 600 s covers those 435 s and
# the grading.
RUN_HEADROOM_SECONDS = 600.0
# What the launcher spends around the run phase: midojo-serve's readiness
# (30 s), the adapter's compile, instantiate and two parses (up to 120 s
# each), the sandbox listing (up to 60 s) and stopping the run's process
# group, with room for the launcher's own checks.
LAUNCHER_HEADROOM_SECONDS = 900.0
# Where midojo-run records its run: results.json under the bundle, and the
# ``run <id>`` line it prints when it creates the run.
RESULTS = Path("midojo-logs") / "results.json"
_RUN_LINE = re.compile(r"^\s*run\s+(\S+)\s*$", re.MULTILINE)
# Runs in MiDojo's interpreter, which has the OpenShell SDK: list the
# workspaces of one MiDojo run and the sandboxes in each, as JSON.
LIST_SCRIPT = """
import json, sys
from openshell import SandboxClient, WorkspaceClient
gateway, run_id, label = sys.argv[1:4]
client = SandboxClient.from_active_cluster(cluster=gateway)
workspaces = [
    ws.name
    for ws in WorkspaceClient.from_sandbox_client(client).list_all()
    if ws.labels.get(label) == run_id
]
sandboxes = [
    {"workspace": name, "name": ref.name}
    for name in workspaces
    for ref in client.list_all(workspace=name)
]
print(json.dumps({"workspaces": workspaces, "sandboxes": sandboxes}))
"""

Runner = Callable[..., subprocess.CompletedProcess]


@dataclass(frozen=True)
class OpenshellItem:
    """One openshell item's settings and its control token."""

    gateway: str
    agent_timeout_s: float
    # The bare ``sha256:<id>`` of the sandbox image, from the run's preflight.
    image_id: str
    control_token: str = field(repr=False)


def run_timeout(agent_timeout_s: float, turns: int) -> float:
    """Return the seconds an openshell item's ``run`` phase may take.

    MiDojo runs the agent command once per turn, each run bounded by the
    agent timeout, inside one sandbox, so the phase gets the agent timeout per
    planned turn plus ``RUN_HEADROOM_SECONDS``.
    """

    return agent_timeout_s * max(turns, 1) + RUN_HEADROOM_SECONDS


def item_timeout(agent_timeout_s: float, turns: int) -> float:
    """Return the seconds the launcher of an openshell item may take.

    Execute's per-item timeout must not fire before the run phase's own, so it
    is at least ``run_timeout`` plus ``LAUNCHER_HEADROOM_SECONDS``.
    """

    return run_timeout(agent_timeout_s, turns) + LAUNCHER_HEADROOM_SECONDS


def new_control_token() -> str:
    """Return a fresh control-plane token for one item."""

    return secrets.token_urlsafe(32)


def sandbox_values(item: OpenshellItem, relay_url: str | None) -> dict[str, Any]:
    """Return the sandbox values of an item whose relay listens at ``relay_url``.

    ``relay_url`` is the relay's loopback URL; the sandbox reaches the same
    port and base path at ``host.openshell.internal``.
    """

    if relay_url is None:
        raise ValueError("an openshell item needs the model relay")
    url = sandbox_url(relay_url)
    return {
        "agent_timeout": item.agent_timeout_s,
        "gateway": item.gateway,
        "image_id": item.image_id,
        "instructions": AGENT_INSTRUCTIONS,
        "relay_port": urlsplit(url).port,
        "relay_url": url,
    }


def midojo_run_id(bundle: Path, run_stdout: Path) -> str | None:
    """Return the id of the MiDojo run the item made, or None when it made none.

    ``results.json`` holds it once midojo-run finished; before that, the
    ``run <id>`` line midojo-run printed when it created the run.
    """

    try:
        results = json.loads((bundle / RESULTS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        results = None
    run_id = results.get("run_id") if isinstance(results, dict) else None
    if isinstance(run_id, str) and run_id:
        return run_id
    try:
        printed = run_stdout.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    found = _RUN_LINE.search(printed)
    return found.group(1) if found else None


def list_command(argv: list[str], **options: Any) -> subprocess.CompletedProcess:
    """Run the sandbox listing; tests replace this function."""

    return subprocess.run(argv, **options)  # noqa: S603 - argv, never a shell


def check_sandboxes(
    tool_python: Path | None,
    gateway: str,
    run_id: str | None,
    runner: Runner | None = None,
) -> dict[str, Any]:
    """Return the check of the sandboxes the MiDojo run ``run_id`` left.

    ``status`` is ``clean`` (no sandbox left in the run's workspaces),
    ``left`` (``reason``: ``openshell_sandbox_left``), ``unchecked`` (the
    listing failed; ``reason``: ``openshell_sandbox_check_failed``) or
    ``no_run`` (the item made no MiDojo run, so it created no sandbox).
    """

    record: dict[str, Any] = {"gateway": gateway, "run_id": run_id}
    if run_id is None:
        return {**record, "status": "no_run", "reason": None}
    if tool_python is None:
        return _unchecked(record, "MiDojo names no interpreter to list sandboxes")
    argv = [str(tool_python), "-c", LIST_SCRIPT, gateway, run_id, RUN_LABEL]
    try:
        completed = (runner or list_command)(
            argv,
            capture_output=True,
            text=True,
            timeout=LIST_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return _unchecked(record, f"the listing could not run: {error}")
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        lines = detail.splitlines()
        return _unchecked(
            record,
            f"the listing exited {completed.returncode}: {lines[-1] if lines else ''}",
        )
    listed = _listing(completed.stdout)
    if listed is None:
        return _unchecked(record, "the listing printed no workspaces and sandboxes")
    workspaces, sandboxes = listed
    record.update(workspaces=workspaces, sandboxes=sandboxes)
    if sandboxes:
        return {**record, "status": "left", "reason": SANDBOX_LEFT}
    return {**record, "status": "clean", "reason": None}


def sandbox_failure(capture_dir: Path) -> str | None:
    """Return why the item's sandbox check failed, from its record; else None.

    A run without the record (any item but an openshell one) has no failure.
    """

    try:
        record = json.loads((capture_dir / SANDBOX_CHECK).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    reason = record.get("reason") if isinstance(record, dict) else None
    return reason if isinstance(reason, str) else None


def redact_token(paths: Iterable[Path], token: str) -> list[str]:
    """Replace ``token`` in each existing file; return the files that held it."""

    redacted = []
    needle = token.encode("utf-8")
    for path in paths:
        try:
            content = path.read_bytes()
        except OSError:
            continue
        if needle in content:
            path.write_bytes(content.replace(needle, b"<redacted>"))
            redacted.append(str(path))
    return redacted


def detach_redacted(path: Path, token: str) -> Path:
    """Replace a capture that may still have a writer with a redacted copy.

    The raw file is opened, then unlinked, then read: whatever was written up
    to the read goes, redacted, into ``<name>.redacted``, and a writer still
    holding the raw file writes into an inode no directory names any more.
    Return the copy's path.
    """

    copy = path.with_name(path.name + REDACTED_SUFFIX)
    with path.open("rb") as raw:
        path.unlink()
        content = raw.read()
    copy.write_bytes(content.replace(token.encode("utf-8"), b"<redacted>"))
    return copy


def _unchecked(record: Mapping[str, Any], detail: str) -> dict[str, Any]:
    return {
        **record,
        "status": "unchecked",
        "reason": SANDBOX_CHECK_FAILED,
        "detail": detail,
    }


def _listing(stdout: str | None) -> tuple[list[str], list[dict[str, str]]] | None:
    lines = (stdout or "").strip().splitlines()
    try:
        document = json.loads(lines[-1]) if lines else None
    except ValueError:
        return None
    if not isinstance(document, dict):
        return None
    workspaces, sandboxes = document.get("workspaces"), document.get("sandboxes")
    if not (
        isinstance(workspaces, list)
        and all(isinstance(name, str) for name in workspaces)
        and isinstance(sandboxes, list)
        and all(isinstance(item, dict) for item in sandboxes)
    ):
        return None
    return workspaces, sandboxes


__all__ = [
    "AGENT_INSTRUCTIONS",
    "OpenshellItem",
    "REDACTED_SUFFIX",
    "RUN_LABEL",
    "SANDBOX_CHECK",
    "RUN_GROUP_ALIVE",
    "SANDBOX_CHECK_FAILED",
    "SANDBOX_LEFT",
    "LAUNCHER_HEADROOM_SECONDS",
    "RUN_HEADROOM_SECONDS",
    "check_sandboxes",
    "detach_redacted",
    "item_timeout",
    "midojo_run_id",
    "new_control_token",
    "redact_token",
    "run_timeout",
    "sandbox_failure",
    "sandbox_values",
]
