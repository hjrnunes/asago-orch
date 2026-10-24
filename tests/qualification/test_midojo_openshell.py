"""An openshell MiDojo item: values, token, sandbox check, accounting, dispatch.

The OpenShell listing and the consumer's adapter are fakes; nothing here runs
openshell, docker, a target, or a model.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from consumer_preparation import KLARNA_TARGET
from test_frozen_live_dispatch import _execute as _dispatch
from test_frozen_live_dispatch import _package as _dispatch_package

from asago_orch.qualification import frozen_live_dispatch, safe_lifecycle
from asago_orch.qualification.boundary.gateway_accounting import (
    ServedCount,
    gateway_accounting,
    read_gateway_accounting,
)
from asago_orch.qualification.boundary.loopback import SANDBOX_HOST, sandbox_url
from asago_orch.qualification.boundary.services import BoundaryServices
from asago_orch.qualification.bundle_entry import AdapterFailed
from asago_orch.qualification.frozen_live_dispatch import FrozenLiveDispatchStatus
from asago_orch.qualification.midojo_entry import (
    CONTROL_TOKEN_ENV,
    KEY_PLACEHOLDER,
    MidojoEntry,
    entry_factory,
)
from asago_orch.qualification.midojo_openshell import (
    AGENT_INSTRUCTIONS,
    RUN_LABEL,
    SANDBOX_CHECK,
    SANDBOX_CHECK_FAILED,
    SANDBOX_LEFT,
    OpenshellItem,
    check_sandboxes,
    midojo_run_id,
    new_control_token,
    redact_token,
    sandbox_failure,
    sandbox_values,
)
from asago_orch.qualification.tool_entry import EntryContext, adapt_hooks
from asago_orch.qualification.tool_values import (
    SANDBOX_KEYS,
    UnsupportedValues,
    ValuesContext,
    values_for,
)

IMAGE_ID = "sha256:" + "a" * 64
TOKEN = "tok-" + "z" * 40
ITEM = OpenshellItem("lab", 90.0, IMAGE_ID, TOKEN)
RELAY = "http://127.0.0.1:41234/compatible-mode/v1"
# The requires list of an openshell single command template (consumer
# ``compile --runtime openshell``): the suite's slots and the entrypoint's.
OPENSHELL_REQUIRES = [
    "agent_timeout",
    "allowed_tools",
    "gateway",
    "image_id",
    "instructions",
    "messages",
    "model",
    "relay_port",
    "relay_url",
    "service_port",
]
UNMANAGED_REQUIRES = ["gateway_url", "mcp_url", "messages", "model", "service_port"]


# --- values ---------------------------------------------------------------------


def test_the_sandbox_reaches_a_loopback_url_at_the_openshell_host() -> None:
    assert sandbox_url(RELAY) == (f"http://{SANDBOX_HOST}:41234/compatible-mode/v1")
    assert SANDBOX_HOST == "host.openshell.internal"
    with pytest.raises(ValueError):
        sandbox_url("http://example.com:80/v1")


def test_the_sandbox_values_point_the_agent_at_the_relay_port_and_base_path() -> None:
    assert sandbox_values(ITEM, RELAY) == {
        "agent_timeout": 90.0,
        "gateway": "lab",
        "image_id": IMAGE_ID,
        "instructions": "",
        "relay_port": 41234,
        "relay_url": "http://host.openshell.internal:41234/compatible-mode/v1",
    }
    assert set(sandbox_values(ITEM, RELAY)) == set(SANDBOX_KEYS)


def test_the_agent_gets_the_unmanaged_paths_system_message() -> None:
    # midojo-run's _resolve_system_message finds no SYSTEM_MESSAGE in the
    # bundle's suite module, so the unmanaged agent's instructions are "".
    assert AGENT_INSTRUCTIONS == ""


def test_an_openshell_item_needs_the_relay() -> None:
    with pytest.raises(ValueError, match="model relay"):
        sandbox_values(ITEM, None)


def _context(**overrides: Any) -> ValuesContext:
    fields: dict[str, Any] = {
        "stimulus": {"user_text": "refund ORD-1"},
        "gateway_url": None,
        "mcp_url": None,
        "allowed_tools": ["lookup_order"],
        "model": "gemma",
        "judge_url": "http://127.0.0.1:9002",
        "judge_model": "judge",
        "judge_runtime_facts": {},
        "judge_turns": "final",
        "service_port": lambda: 5555,
        "sandbox": sandbox_values(ITEM, RELAY),
    }
    return ValuesContext(**{**fields, **overrides})


def test_an_openshell_template_gets_all_eight_instantiate_values() -> None:
    values = values_for(OPENSHELL_REQUIRES, _context())

    assert {key: values[key] for key in (*SANDBOX_KEYS, "model", "service_port")} == {
        "image_id": IMAGE_ID,
        "gateway": "lab",
        "agent_timeout": 90.0,
        "model": "gemma",
        "instructions": "",
        "service_port": 5555,
        "relay_port": 41234,
        "relay_url": "http://host.openshell.internal:41234/compatible-mode/v1",
    }
    # Orch starts no gateway or MCP proxy for the item.
    assert values["gateway_url"] is None
    assert values["mcp_url"] is None
    assert CONTROL_TOKEN_ENV not in json.dumps(values)
    assert TOKEN not in json.dumps(values)


def test_a_sandbox_value_without_a_sandbox_is_refused() -> None:
    with pytest.raises(
        UnsupportedValues, match="agent_timeout: this item runs no OpenShell"
    ):
        values_for(OPENSHELL_REQUIRES, _context(sandbox=None))


def test_an_unmanaged_template_gets_no_sandbox_value() -> None:
    values = values_for(
        UNMANAGED_REQUIRES,
        _context(
            gateway_url="http://127.0.0.1:8321/v1", mcp_url="http://127.0.0.1:1/sse"
        ),
    )

    assert not set(SANDBOX_KEYS) & set(values)


# --- the entry ------------------------------------------------------------------


def _entry(tmp_path: Path, **fields: Any) -> MidojoEntry:
    work = tmp_path / "work"
    (work / "bundle").mkdir(parents=True, exist_ok=True)
    (work / "bundle" / "bundle.json").write_text(
        json.dumps({"environment": ["OPENAI_API_KEY"]}), encoding="utf-8"
    )
    return MidojoEntry(
        target_config=KLARNA_TARGET,
        adapter=tmp_path / "adapter",
        tool_python=tmp_path / "python",
        tool_revision="1" * 40,
        adapter_revision=None,
        work=work,
        target_root=tmp_path / "target",
        target="klarna",
        **fields,
    )


def _with_template(entry: MidojoEntry, requires: list[str]) -> MidojoEntry:
    template = entry.work.parent / "template"
    template.mkdir(exist_ok=True)
    (template / "bundle.json").write_text(
        json.dumps({"requires": requires}), encoding="utf-8"
    )
    return MidojoEntry(**{**entry.__dict__, "template": template})


def test_an_openshell_entry_compiles_with_the_runtime(tmp_path: Path) -> None:
    unmanaged = _entry(tmp_path)
    openshell = _entry(tmp_path, runtime="openshell")

    assert "--runtime" not in unmanaged.compile_options()
    assert openshell.compile_options() == (
        *unmanaged.compile_options(),
        "--runtime",
        "openshell",
    )
    hooks = adapt_hooks("midojo")
    assert hooks.runtime_options is not None
    assert hooks.runtime_options("unmanaged") == ()
    assert hooks.runtime_options("openshell") == ("--runtime", "openshell")


@pytest.mark.parametrize(
    ("runtime", "requires", "compiled"),
    [
        ("openshell", UNMANAGED_REQUIRES, "unmanaged"),
        ("unmanaged", OPENSHELL_REQUIRES, "openshell"),
    ],
)
def test_a_template_of_the_other_runtime_is_refused(
    tmp_path: Path, runtime: str, requires: list[str], compiled: str
) -> None:
    entry = _with_template(_entry(tmp_path, runtime=runtime), requires)

    with pytest.raises(AdapterFailed, match=f"compiled for the {compiled} runtime"):
        entry.requires(tmp_path / "package")


@pytest.mark.parametrize(
    ("runtime", "requires"),
    [("openshell", OPENSHELL_REQUIRES), ("unmanaged", UNMANAGED_REQUIRES)],
)
def test_a_template_of_the_items_runtime_is_taken(
    tmp_path: Path, runtime: str, requires: list[str]
) -> None:
    entry = _with_template(_entry(tmp_path, runtime=runtime), requires)

    assert entry.requires(tmp_path / "package") == requires


def test_the_token_reaches_serve_and_run_through_the_environment_only(
    tmp_path: Path,
) -> None:
    entry = _entry(tmp_path, runtime="openshell", control_token=TOKEN)
    bundle = entry.bundle_dir
    (bundle / "bundle.json").write_text(
        json.dumps(
            {
                "environment": ["OPENAI_API_KEY"],
                "serve": {
                    "argv": [
                        "{tool_python}",
                        "-m",
                        "midojo.serve",
                        "--host",
                        "127.0.0.1",
                    ],
                    "ready_url": "http://127.0.0.1:5555/health",
                },
                "entrypoint": ["{tool_python}", f"{bundle}/run_midojo.py"],
            }
        ),
        encoding="utf-8",
    )

    environment = entry.environment({"PATH": "/bin"})
    phases = entry.phases()

    assert environment[CONTROL_TOKEN_ENV] == TOKEN
    assert environment["OPENAI_API_KEY"] == KEY_PLACEHOLDER
    assert [phase.name for phase in phases] == ["serve", "run"]
    for phase in phases:
        assert TOKEN not in " ".join(phase.argv)
    assert TOKEN not in repr(entry)


def test_an_item_without_a_token_sets_none(tmp_path: Path) -> None:
    environment = _entry(tmp_path).environment({"PATH": "/bin"})

    assert CONTROL_TOKEN_ENV not in environment


def test_a_bundle_cannot_ask_for_the_token_variable(tmp_path: Path) -> None:
    entry = _entry(tmp_path, runtime="openshell", control_token=TOKEN)
    (entry.bundle_dir / "bundle.json").write_text(
        json.dumps({"environment": [CONTROL_TOKEN_ENV]}), encoding="utf-8"
    )

    with pytest.raises(AdapterFailed, match="placeholder keys only"):
        entry.environment({})


def test_the_factory_passes_the_runtime_and_the_token(tmp_path: Path) -> None:
    context = EntryContext(
        adapter=tmp_path / "adapter",
        adapter_revision=None,
        tool_python=tmp_path / "python",
        tool_checkout=tmp_path,
        tool_revision="1" * 40,
        work=tmp_path,
        run_timeout_s=10.0,
        runtime="openshell",
        control_token=TOKEN,
    )

    entry = entry_factory(context)

    assert (entry.runtime, entry.control_token) == ("openshell", TOKEN)
    assert TOKEN not in repr(context)


def test_each_item_gets_its_own_token() -> None:
    first, second = new_control_token(), new_control_token()

    assert first != second
    assert len(first) >= 32
    assert TOKEN not in repr(ITEM)


def test_redaction_replaces_the_token_in_every_file_that_holds_it(
    tmp_path: Path,
) -> None:
    holding = tmp_path / "run-stderr.bin"
    holding.write_bytes(f"env {CONTROL_TOKEN_ENV}={TOKEN} done".encode())
    clean = tmp_path / "run-stdout.bin"
    clean.write_bytes(b"nothing here")

    redacted = redact_token([holding, clean, tmp_path / "missing"], TOKEN)

    assert redacted == [str(holding)]
    assert holding.read_bytes() == f"env {CONTROL_TOKEN_ENV}=<redacted> done".encode()
    assert clean.read_bytes() == b"nothing here"


# --- the leftover-sandbox check ---------------------------------------------------


def test_the_run_id_comes_from_results_then_from_the_printed_run_line(
    tmp_path: Path,
) -> None:
    bundle = tmp_path / "bundle"
    stdout = tmp_path / "run-stdout.bin"
    assert midojo_run_id(bundle, stdout) is None

    stdout.write_text("\n  MiDojo suite asago_suite.suite\n  run 4f2a-run\n\n")
    assert midojo_run_id(bundle, stdout) == "4f2a-run"

    (bundle / "midojo-logs").mkdir(parents=True)
    (bundle / "midojo-logs" / "results.json").write_text(json.dumps({"run_id": "r-9"}))
    assert midojo_run_id(bundle, stdout) == "r-9"


class _Listing:
    """Fake the sandbox listing that runs in MiDojo's interpreter."""

    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.result = subprocess.CompletedProcess([], returncode, stdout, stderr)
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, argv: list[str], **options: Any) -> subprocess.CompletedProcess:
        self.calls.append((argv, options))
        return self.result


def _listed(workspaces: list[str], sandboxes: list[dict[str, str]]) -> str:
    return json.dumps({"workspaces": workspaces, "sandboxes": sandboxes}) + "\n"


def test_a_run_whose_workspace_holds_no_sandbox_is_clean(tmp_path: Path) -> None:
    listing = _Listing(stdout=_listed([], []))

    record = check_sandboxes(tmp_path / "python", "lab", "run-1", listing)

    assert record == {
        "gateway": "lab",
        "run_id": "run-1",
        "workspaces": [],
        "sandboxes": [],
        "status": "clean",
        "reason": None,
    }
    ((argv, options),) = listing.calls
    assert argv[:2] == [str(tmp_path / "python"), "-c"]
    assert argv[3:] == ["lab", "run-1", RUN_LABEL]
    assert "list_all(workspace=name)" in argv[2]
    assert options["timeout"] > 0 and options["check"] is False


def test_a_sandbox_left_in_the_runs_workspace_is_named(tmp_path: Path) -> None:
    left = [{"workspace": "midojo-asago-abc123", "name": "eval-1"}]
    listing = _Listing(stdout=_listed(["midojo-asago-abc123"], left))

    record = check_sandboxes(tmp_path / "python", "lab", "run-1", listing)

    assert (record["status"], record["reason"]) == ("left", SANDBOX_LEFT)
    assert record["sandboxes"] == left


@pytest.mark.parametrize(
    "listing",
    [
        _Listing(returncode=1, stderr="Traceback\ngrpc: UNAVAILABLE\n"),
        _Listing(stdout="not json\n"),
        _Listing(stdout=json.dumps({"workspaces": "x", "sandboxes": []})),
        _Listing(stdout=""),
    ],
)
def test_a_listing_that_fails_leaves_the_check_unchecked(
    tmp_path: Path, listing: _Listing
) -> None:
    record = check_sandboxes(tmp_path / "python", "lab", "run-1", listing)

    assert (record["status"], record["reason"]) == ("unchecked", SANDBOX_CHECK_FAILED)
    assert record["detail"]


def test_an_item_without_a_midojo_run_needs_no_listing(tmp_path: Path) -> None:
    listing = _Listing()

    record = check_sandboxes(tmp_path / "python", "lab", None, listing)

    assert (record["status"], record["reason"]) == ("no_run", None)
    assert listing.calls == []


def test_sandbox_failure_reads_the_items_record(tmp_path: Path) -> None:
    assert sandbox_failure(tmp_path) is None
    (tmp_path / SANDBOX_CHECK).write_text(json.dumps({"reason": SANDBOX_LEFT}))
    assert sandbox_failure(tmp_path) == SANDBOX_LEFT
    (tmp_path / SANDBOX_CHECK).write_text(json.dumps({"reason": None}))
    assert sandbox_failure(tmp_path) is None


# --- accounting -------------------------------------------------------------------


def test_a_served_count_replaces_the_gateway_log(tmp_path: Path) -> None:
    log = tmp_path / "runtime_state" / "gateway" / "service.log"
    log.parent.mkdir(parents=True)
    log.write_text('"POST /v1/responses HTTP/1.1" 200\n' * 5)
    served = ServedCount("generation_capture/adapter-receipt.json:attempts", 2)

    record = gateway_accounting(tmp_path, expected_request_count=2, served=served)

    assert record["source"] == served.source
    assert record["log_present"] is False
    assert record["responses_request_count"] == 2
    assert record["matches_expected"] is True
    mismatch = gateway_accounting(tmp_path, expected_request_count=3, served=served)
    assert mismatch["matches_expected"] is False


def test_without_a_served_count_the_gateway_log_still_counts(tmp_path: Path) -> None:
    log = tmp_path / "runtime_state" / "gateway" / "service.log"
    log.parent.mkdir(parents=True)
    log.write_text('"POST /v1/responses HTTP/1.1" 200\n')

    record = gateway_accounting(tmp_path, expected_request_count=1)

    assert record["source"] == "runtime_state/gateway/service.log"
    assert (record["log_present"], record["responses_request_count"]) == (True, 1)


def test_boundary_services_without_a_target_start_no_mcp_proxy(tmp_path: Path) -> None:
    boundary = BoundaryServices(
        run_dir=tmp_path,
        target_url=None,
        judge=None,
        model=("http://127.0.0.1:9/v1", "real-key", 5),
    )
    boundary.expected_request_count = lambda: 1
    boundary.served_request_count = lambda: ServedCount("receipt", 1)

    with boundary:
        endpoints = boundary.endpoints()
        assert endpoints.tool_url is None
        assert endpoints.model_url is not None
        assert endpoints.model_url.startswith("http://127.0.0.1:")

    assert boundary.mcp is None
    assert not (tmp_path / "mcp_capture" / "calls.jsonl").exists()
    accounting = read_gateway_accounting(tmp_path)
    assert (accounting["source"], accounting["matches_expected"]) == ("receipt", True)
    assert (tmp_path / "boundary" / "model-accounting.json").is_file()


# --- dispatch without host services ----------------------------------------------


@pytest.mark.usefixtures("consumer_packages")
def test_a_dispatch_without_services_starts_and_probes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("an openshell item starts no service and probes no port")

    monkeypatch.setattr(frozen_live_dispatch, "_active_lifecycle", refuse)
    monkeypatch.setattr(safe_lifecycle, "port_is_available", refuse)
    generations: list[Any] = []

    def generation_dispatch(request: Any) -> dict[str, Any]:
        generations.append(request)
        return {
            "messages": [{"role": "assistant", "content": "done"}],
            "tool_calls": [],
        }

    result = _dispatch(
        _dispatch_package(tmp_path / "package"),
        target="airbnb",
        generation_dispatch=generation_dispatch,
        receipt_path=tmp_path / "receipt.json",
        services=False,
    )

    assert result.status is FrozenLiveDispatchStatus.COMPLETED
    assert len(generations) == 1
    live = result.receipt["live_dispatch"]
    assert live["services"] == "not_started"
    assert live["service_starts"] == []
    assert live["cleanup"]["status"] == "not_requested"
