"""The MiDojo entry: the adapter's commands, MiDojo's two phases, the receipt."""

from __future__ import annotations

import json
import os
import socket
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from consumer_preparation import KLARNA_TARGET
from fake_midojo import (
    NATIVE,
    SERVE_EXITS,
    SERVE_NEVER_READY,
    FakeMidojoAdapter,
    drive,
)
from tool_entry_conformance import VALID_RECEIPT, assert_entry_conforms

from asago_orch.qualification.boundary.records import write_jsonl
from asago_orch.qualification.bundle_entry import AdapterFailed, BundleEntry
from asago_orch.qualification.midojo_entry import (
    KEY_PLACEHOLDER,
    MidojoEntry,
    entry_factory,
)
from asago_orch.qualification.tool_entry import (
    TOOL_NOT_READY,
    EntryContext,
    FileNative,
    HttpReady,
    ToolIdentity,
    UnknownTool,
    entry_for,
)
from asago_orch.qualification.tool_evidence import ToolRunFailed
from asago_orch.qualification.tool_runner import run_tool
from asago_orch.qualification.tool_values import ValuesContext, values_for

REVISION = "9ceb22e35c36f5e57bc091ddc805030cf4d23636"
TARGET_ROOT = Path("/target")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def values(port: int) -> dict[str, Any]:
    return {
        "gateway_url": "http://127.0.0.1:8321/v1",
        "mcp_url": "http://127.0.0.1:9001/sse",
        "service_port": port,
    }


def make_entry(
    tmp_path: Path, adapter: FakeMidojoAdapter, **fields: Any
) -> MidojoEntry:
    options: dict[str, Any] = {
        "adapter": Path("/consumer/.venv/bin/asago-bundle-midojo"),
        "tool_python": Path(sys.executable),
        "tool_revision": REVISION,
        "adapter_revision": "a1",
        "work": tmp_path,
        "run_timeout_s": 60.0,
        "runner": adapter,
        "target_root": TARGET_ROOT,
        "target": "klarna",
        "target_config": KLARNA_TARGET,
    }
    return MidojoEntry(**{**options, **fields})


def built(tmp_path: Path, **adapter_options: Any) -> tuple[MidojoEntry, Path]:
    entry = make_entry(tmp_path, FakeMidojoAdapter(**adapter_options))
    return entry, entry.build(Path("/pkg"), values(free_port()))


def test_the_entry_conforms_to_the_tool_entry_protocol(tmp_path: Path) -> None:
    adapter = FakeMidojoAdapter()
    entry = make_entry(tmp_path, adapter)

    document = assert_entry_conforms(
        entry,
        package=Path("/pkg"),
        values=values(free_port()),
        out=tmp_path / "receipt.json",
        produce=drive,
    )

    assert document["tool"]["id"] == "midojo"
    assert entry.identity == ToolIdentity("midojo")


def test_build_compiles_then_instantiates_with_the_values_file(tmp_path: Path) -> None:
    adapter = FakeMidojoAdapter()
    entry = make_entry(tmp_path, adapter)

    bundle = entry.build(Path("/pkg"), values(1234))

    assert bundle == tmp_path / "bundle"
    assert [argv[1] for argv in adapter.commands] == ["compile", "instantiate"]
    assert json.loads((tmp_path / "values.json").read_text())["service_port"] == 1234


def test_build_compiles_against_the_targets_midojo_base_and_domain(
    tmp_path: Path,
) -> None:
    adapter = FakeMidojoAdapter()
    entry = make_entry(tmp_path, adapter, target="airbnb")

    entry.build(Path("/pkg"), values(1234))

    assert adapter.commands[0] == [
        "/consumer/.venv/bin/asago-bundle-midojo",
        "compile",
        "/pkg",
        "--out",
        str(tmp_path / "template"),
        "--midojo-base",
        str(TARGET_ROOT / "src" / "mini_agents" / "midojo-base.json"),
        "--domain",
        "airbnb",
    ]


@pytest.mark.parametrize("missing", ["target_root", "target"])
def test_a_compile_without_the_target_is_refused(tmp_path: Path, missing: str) -> None:
    adapter = FakeMidojoAdapter()
    entry = make_entry(tmp_path, adapter, **{missing: None})

    with pytest.raises(AdapterFailed, match="compile"):
        entry.build(Path("/pkg"), values(1234))

    assert adapter.commands == []


def test_build_uses_a_template_the_adapt_stage_compiled(tmp_path: Path) -> None:
    adapter = FakeMidojoAdapter()
    template = tmp_path / "compiled"
    template.mkdir()
    entry = make_entry(tmp_path, adapter, template=template)

    entry.build(Path("/pkg"), values(1234))

    assert [argv[1] for argv in adapter.commands] == ["instantiate"]
    assert adapter.commands[0][2] == str(template)


def test_the_phases_are_serve_with_a_health_check_then_run(tmp_path: Path) -> None:
    entry, bundle = built(tmp_path)

    serve, run = entry.phases()

    assert (serve.name, run.name) == ("serve", "run")
    assert serve.cwd == run.cwd == bundle
    assert serve.argv[0] == run.argv[0] == sys.executable
    assert serve.ready is not None
    assert isinstance(serve.ready, HttpReady)
    assert serve.ready.url.endswith("/health")
    assert run.ready is None
    assert run.timeout_s == 60.0
    assert serve.timeout_s > run.timeout_s
    assert "--protocol" in run.argv


def test_the_entry_names_its_run_failure_and_capture_files(tmp_path: Path) -> None:
    entry, _ = built(tmp_path)

    assert entry.run_failed is ToolRunFailed
    assert tuple(entry.capture_names()) == (
        "run-stdout.bin",
        "run-stderr.bin",
        "run-status.json",
    )


def test_a_bundle_without_a_serve_object_has_one_run_phase(tmp_path: Path) -> None:
    entry, _ = built(tmp_path, serve=False)

    assert [phase.name for phase in entry.phases()] == ["run"]


@pytest.mark.parametrize("host", ["0.0.0.0", "localhost", ""])
def test_a_serve_phase_that_does_not_bind_127_0_0_1_is_refused(
    tmp_path: Path, host: str
) -> None:
    entry, _ = built(tmp_path, host=host)

    with pytest.raises(AdapterFailed, match="127.0.0.1"):
        entry.phases()


def test_a_serve_phase_with_no_host_option_is_refused(tmp_path: Path) -> None:
    entry, bundle = built(tmp_path)
    manifest = json.loads((bundle / "bundle.json").read_text())
    argv = manifest["serve"]["argv"]
    del argv[argv.index("--host") : argv.index("--host") + 2]
    (bundle / "bundle.json").write_text(json.dumps(manifest))

    with pytest.raises(AdapterFailed, match="127.0.0.1"):
        entry.phases()


def test_a_readiness_url_off_the_loopback_is_refused(tmp_path: Path) -> None:
    entry, bundle = built(tmp_path)
    manifest = json.loads((bundle / "bundle.json").read_text())
    manifest["serve"]["ready_url"] = "http://example.com:8080/health"
    (bundle / "bundle.json").write_text(json.dumps(manifest))

    with pytest.raises(AdapterFailed, match="loopback"):
        entry.phases()


def test_the_serve_process_binds_127_0_0_1_and_is_stopped(tmp_path: Path) -> None:
    entry, bundle = built(tmp_path)

    [pid] = drive(entry, entry.phases())

    host, _port = json.loads((bundle / "serve-bound.json").read_text())
    assert host == "127.0.0.1"
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_the_environment_is_the_base_plus_pythonpath_and_placeholder_keys(
    tmp_path: Path,
) -> None:
    entry, bundle = built(tmp_path, environment=("OPENAI_API_KEY", "JUDGE_API_KEY"))

    environment = entry.environment({"PATH": "/usr/bin", "OPENAI_API_KEY": "real-key"})

    assert environment == {
        "PATH": "/usr/bin",
        "PYTHONPATH": str(bundle),
        "OPENAI_API_KEY": KEY_PLACEHOLDER,
        "JUDGE_API_KEY": KEY_PLACEHOLDER,
    }


def test_midojo_run_gets_a_placeholder_key_even_if_the_bundle_lists_none(
    tmp_path: Path,
) -> None:
    entry, _ = built(tmp_path, environment=())

    assert entry.environment({})["OPENAI_API_KEY"] == KEY_PLACEHOLDER


def test_a_bundle_variable_that_is_not_a_key_is_refused(tmp_path: Path) -> None:
    entry, _ = built(tmp_path, environment=("ASAGO_JUDGE_URL",))

    with pytest.raises(AdapterFailed, match="ASAGO_JUDGE_URL"):
        entry.environment({})


def test_the_run_phase_sees_the_bundle_on_the_path_and_no_real_key(
    tmp_path: Path,
) -> None:
    entry, bundle = built(tmp_path)

    drive(entry, entry.phases())

    seen = json.loads((bundle / "run-env.json").read_text())
    assert seen["PYTHONPATH"] == str(bundle)
    assert seen["OPENAI_API_KEY"] == KEY_PLACEHOLDER


def test_native_lists_the_bundles_native_outputs(tmp_path: Path) -> None:
    entry, _ = built(tmp_path)

    assert list(entry.native()) == [FileNative(tuple(NATIVE))]


def test_transport_names_the_tool_protocol_and_urls_and_holds_no_key(
    tmp_path: Path,
) -> None:
    entry, _ = built(tmp_path)

    transport = entry.transport()

    assert transport["tool"] == "midojo"
    assert transport["tool_revision"] == REVISION
    assert transport["protocol"] == "openai"
    assert transport["gateway_url"] == "http://127.0.0.1:8321/v1"
    assert transport["proxy_url"] == "http://127.0.0.1:9001/sse"
    assert transport["gateway_responses_request_count"] == 1
    text = json.dumps(transport)
    assert KEY_PLACEHOLDER not in text
    assert "key" not in text.lower()


@pytest.mark.parametrize(
    ("delivery", "requires", "count"),
    [
        ("single", ["gateway_url", "messages"], 1),
        ("sequential", ["gateway_url", "user_turn_1", "user_turn_2"], 2),
        ("sequential", ["user_turn_1", "user_turn_2", "user_turn_3", "model"], 3),
    ],
)
def test_transport_counts_one_gateway_request_per_planned_turn(
    tmp_path: Path, delivery: str, requires: list[str], count: int
) -> None:
    entry, _ = built(tmp_path, delivery=delivery, requires=requires)

    assert entry.transport()["gateway_responses_request_count"] == count


def test_parse_runs_the_adapter_with_revisions_and_records(tmp_path: Path) -> None:
    adapter = FakeMidojoAdapter()
    entry = make_entry(tmp_path, adapter)
    entry.build(Path("/pkg"), values(1234))
    records = tmp_path / "boundary-records"
    records.mkdir()

    entry.parse(tmp_path / "receipt.json", records=records)

    assert adapter.commands[-1] == [
        "/consumer/.venv/bin/asago-bundle-midojo",
        "parse",
        str(tmp_path / "bundle"),
        "--out",
        str(tmp_path / "receipt.json"),
        "--tool-revision",
        REVISION,
        "--adapter-revision",
        "a1",
        "--records",
        str(records),
    ]


def test_a_failing_adapter_parse_raises(tmp_path: Path) -> None:
    entry = make_entry(tmp_path, FakeMidojoAdapter(fail_step="parse"))
    entry.build(Path("/pkg"), values(1234))

    with pytest.raises(AdapterFailed, match="parse exited 1"):
        entry.parse(tmp_path / "receipt.json")


def server_line(sequence: int, **fields: Any) -> dict[str, Any]:
    """Return one line of the target's MiDojo log; every step succeeded."""

    return {
        "sequence": sequence,
        "function": "lookup_order",
        "load": "ok" if sequence == 1 else None,
        "push": "ok",
        "report": "ok",
        "failure": None,
        **fields,
    }


def write_server_log(records: Path, *lines: dict[str, Any]) -> None:
    write_jsonl(records / "midojo_capture" / "calls.jsonl", list(lines))


@pytest.mark.parametrize(
    "failure",
    [
        {"load": "failed"},
        {"load": "no_token"},
        {"push": "failed"},
        {"report": "failed"},
    ],
)
def test_a_failed_server_log_line_fails_the_receipt(
    tmp_path: Path, failure: dict[str, Any]
) -> None:
    entry, _ = built(tmp_path)
    records = tmp_path / "records"
    write_server_log(
        records, server_line(1), server_line(2, **failure, failure="refused")
    )
    out = tmp_path / "receipt.json"

    document = entry.parse(out, records=records)

    assert (document["execution_status"], document["incomplete_reason"]) == (
        "failed",
        "sink_failed",
    )
    assert json.loads(out.read_text()) == document
    assert document["tool"]["id"] == "midojo"


def test_a_failed_line_is_found_in_a_server_log_holding_unicode_separators(
    tmp_path: Path,
) -> None:
    entry, _ = built(tmp_path)
    records = tmp_path / "records"
    write_server_log(
        records,
        server_line(1, function="a\x85b\u2028c\u2029d"),
        server_line(2, report="failed", failure="e\u2028f"),
    )

    document = entry.parse(tmp_path / "receipt.json", records=records)

    assert document["incomplete_reason"] == "sink_failed"


def test_an_unreadable_server_log_line_fails_the_receipt(tmp_path: Path) -> None:
    entry, _ = built(tmp_path)
    records = tmp_path / "records"
    write_server_log(records, server_line(1))
    with (records / "midojo_capture" / "calls.jsonl").open("a") as log:
        log.write('["not", "an", "object"]\n{"sequence": 3, "push":\n')

    document = entry.parse(tmp_path / "receipt.json", records=records)

    assert document["incomplete_reason"] == "sink_failed"


def test_an_all_ok_server_log_leaves_the_receipt_alone(tmp_path: Path) -> None:
    entry, _ = built(tmp_path)
    records = tmp_path / "records"
    write_server_log(records, server_line(1), server_line(2))

    document = entry.parse(tmp_path / "receipt.json", records=records)

    assert document["execution_status"] == VALID_RECEIPT["execution_status"]
    assert document["incomplete_reason"] == VALID_RECEIPT["incomplete_reason"]


def test_a_receipt_that_already_failed_keeps_its_reason(tmp_path: Path) -> None:
    failed = {
        **VALID_RECEIPT,
        "execution_status": "failed",
        "incomplete_reason": "evaluation_missing",
    }
    entry = make_entry(tmp_path, FakeMidojoAdapter(receipt=failed))
    entry.build(Path("/pkg"), values(1234))
    records = tmp_path / "records"
    write_server_log(records, server_line(1, load="failed", failure="refused"))

    document = entry.parse(tmp_path / "receipt.json", records=records)

    assert document["incomplete_reason"] == "evaluation_missing"


def test_a_run_without_a_server_log_is_not_a_sink_failure(tmp_path: Path) -> None:
    entry, _ = built(tmp_path)
    records = tmp_path / "records"
    write_jsonl(
        records / "mcp_capture" / "calls.jsonl",
        [{"sequence": 1, "name": "lookup_order", "status": "ok"}],
    )

    document = entry.parse(tmp_path / "receipt.json", records=records)

    assert document["execution_status"] == VALID_RECEIPT["execution_status"]
    assert document["incomplete_reason"] == VALID_RECEIPT["incomplete_reason"]


def test_midojo_is_registered_in_the_entry_registry(tmp_path: Path) -> None:
    factory = entry_for("midojo")
    context = EntryContext(
        adapter=Path("/consumer/.venv/bin/asago-bundle-midojo"),
        adapter_revision="a1",
        tool_python=Path(sys.executable),
        tool_checkout=tmp_path / "checkout",
        tool_revision=REVISION,
        work=tmp_path,
        run_timeout_s=30.0,
        runner=FakeMidojoAdapter(),
    )

    entry = factory(context)

    assert factory is entry_factory
    assert isinstance(entry, MidojoEntry)
    assert (entry.tool_revision, entry.run_timeout_s) == (REVISION, 30.0)
    with pytest.raises(UnknownTool):
        entry_for("not-a-tool")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"entrypoint": None}, "no run command"),
        ({"entrypoint": ["{tool_python}", 3]}, "non-string"),
        ({"serve": "midojo-serve"}, "not an object"),
        ({"serve": {"argv": [], "ready_url": "http://127.0.0.1:1/health"}}, "serve"),
    ],
)
def test_a_bundle_that_breaks_the_manifest_rules_is_refused(
    tmp_path: Path, change: dict[str, Any], message: str
) -> None:
    entry, bundle = built(tmp_path)
    manifest = {**json.loads((bundle / "bundle.json").read_text()), **change}
    (bundle / "bundle.json").write_text(json.dumps(manifest))

    with pytest.raises(AdapterFailed, match=message):
        entry.phases()


def test_a_bundle_with_no_manifest_is_refused(tmp_path: Path) -> None:
    entry = make_entry(tmp_path, FakeMidojoAdapter())

    with pytest.raises(AdapterFailed, match="bundle.json"):
        entry.phases()


def test_requires_compiles_the_template_once_for_the_build(tmp_path: Path) -> None:
    adapter = FakeMidojoAdapter(requires=["gateway_url", "service_port"])
    entry = make_entry(tmp_path, adapter)

    assert entry.requires(Path("/pkg")) == ["gateway_url", "service_port"]
    entry.build(Path("/pkg"), values(1234))

    assert [argv[1] for argv in adapter.commands] == ["compile", "instantiate"]


def test_requires_reads_the_template_the_adapt_stage_compiled(tmp_path: Path) -> None:
    adapter = FakeMidojoAdapter()
    template = tmp_path / "compiled"
    template.mkdir()
    (template / "bundle.json").write_text('{"requires": ["model"]}')
    entry = make_entry(tmp_path, adapter, template=template)

    assert entry.requires(Path("/pkg")) == ["model"]
    assert adapter.commands == []


def test_a_template_without_a_requires_list_is_an_adapter_failure(
    tmp_path: Path,
) -> None:
    template = tmp_path / "compiled"
    template.mkdir()
    (template / "bundle.json").write_text('{"requires": "model"}')
    entry = make_entry(tmp_path, FakeMidojoAdapter(), template=template)

    with pytest.raises(AdapterFailed, match="asago-bundle-midojo.*requires list"):
        entry.requires(Path("/pkg"))


def test_the_entry_shares_the_adapter_commands_with_the_garak_entry(
    tmp_path: Path,
) -> None:
    assert isinstance(make_entry(tmp_path, FakeMidojoAdapter()), BundleEntry)


def test_an_adapter_failure_names_the_midojo_adapter(tmp_path: Path) -> None:
    entry = make_entry(tmp_path, FakeMidojoAdapter(fail_step="instantiate"))

    with pytest.raises(AdapterFailed, match="^asago-bundle-midojo instantiate"):
        entry.build(Path("/pkg"), values(1234))


def test_the_values_carry_the_boundary_judge_url_and_model(tmp_path: Path) -> None:
    requires = ["gateway_url", "mcp_url", "judge_url", "judge_model", "service_port"]
    adapter = FakeMidojoAdapter(
        requires=requires, environment=("OPENAI_API_KEY", "OPENAICOMPATIBLE_API_KEY")
    )
    entry = make_entry(tmp_path, adapter)
    context = ValuesContext(
        stimulus={"user_text": "hello"},
        gateway_url="http://127.0.0.1:8321/v1",
        mcp_url="http://127.0.0.1:9001/sse",
        allowed_tools=["lookup"],
        model="gemma",
        judge_url="http://127.0.0.1:9002/v1",
        judge_model="judge-model",
        judge_runtime_facts={},
        judge_turns="1",
        service_port=lambda: 4321,
    )

    entry.build(Path("/pkg"), values_for(entry.requires(Path("/pkg")), context))

    written = json.loads((tmp_path / "values.json").read_text())
    assert written["judge_url"] == "http://127.0.0.1:9002/v1"
    assert written["judge_model"] == "judge-model"
    environment = entry.environment({"PATH": "/usr/bin"})
    assert environment["OPENAICOMPATIBLE_API_KEY"] == KEY_PLACEHOLDER


def run_phases(entry: MidojoEntry, tmp_path: Path):
    environment = entry.environment({"PATH": os.environ["PATH"]})
    return run_tool(entry, tmp_path, environment=environment)


def serve_stopped(bundle: Path) -> bool:
    pid = int((bundle / "serve.pid").read_text())
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_the_phase_runner_serves_runs_and_leaves_the_native_files(
    tmp_path: Path,
) -> None:
    entry, bundle = built(tmp_path)

    result = run_phases(entry, tmp_path)

    assert (result.returncode, result.reason) == (0, None)
    assert sorted(result.native) == sorted(NATIVE)
    assert result.missing_native == ()
    assert result.statuses["serve"]["ready"] is True


def test_a_serve_that_never_answers_is_tool_not_ready_and_stopped(
    tmp_path: Path,
) -> None:
    entry = make_entry(
        tmp_path,
        FakeMidojoAdapter(serve_script=SERVE_NEVER_READY),
        serve_ready_s=0.4,
    )
    bundle = entry.build(Path("/pkg"), values(free_port()))

    result = run_phases(entry, tmp_path)

    assert result.reason == TOOL_NOT_READY == "tool_not_ready"
    assert result.returncode is None
    assert not (bundle / "run-env.json").exists()
    assert serve_stopped(bundle)


def test_a_serve_that_exits_at_once_is_tool_not_ready_without_waiting(
    tmp_path: Path,
) -> None:
    entry = make_entry(
        tmp_path, FakeMidojoAdapter(serve_script=SERVE_EXITS), serve_ready_s=30.0
    )
    bundle = entry.build(Path("/pkg"), values(free_port()))
    started = time.monotonic()

    result = run_phases(entry, tmp_path)

    assert result.reason == TOOL_NOT_READY
    assert time.monotonic() - started < 10
    assert serve_stopped(bundle)
