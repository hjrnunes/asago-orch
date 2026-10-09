"""The MiDojo entry: the adapter's commands, MiDojo's two phases, the receipt."""

from __future__ import annotations

import json
import os
import socket
import sys
from pathlib import Path
from typing import Any

import pytest
from fake_midojo import NATIVE, FakeMidojoAdapter, drive
from tool_entry_conformance import VALID_RECEIPT, assert_entry_conforms

from asago_orch.qualification.garak_entry import AdapterFailed
from asago_orch.qualification.midojo_entry import (
    KEY_PLACEHOLDER,
    MidojoEntry,
    entry_factory,
)
from asago_orch.qualification.tool_entry import (
    HOSTING_ORCH,
    EntryContext,
    FileNative,
    HttpReady,
    ToolIdentity,
    UnknownTool,
    entry_for,
)

REVISION = "9ceb22e35c36f5e57bc091ddc805030cf4d23636"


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
    assert entry.identity == ToolIdentity("midojo", HOSTING_ORCH)


def test_build_compiles_then_instantiates_with_the_values_file(tmp_path: Path) -> None:
    adapter = FakeMidojoAdapter()
    entry = make_entry(tmp_path, adapter)

    bundle = entry.build(Path("/pkg"), values(1234))

    assert bundle == tmp_path / "bundle"
    assert [argv[1] for argv in adapter.commands] == ["compile", "instantiate"]
    assert json.loads((tmp_path / "values.json").read_text())["service_port"] == 1234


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


def write_calls(records: Path, *sinks: str) -> None:
    capture = records / "mcp_capture"
    capture.mkdir(parents=True)
    lines = [json.dumps({"sequence": n, "sink": s}) for n, s in enumerate(sinks, 1)]
    (capture / "calls.jsonl").write_text("".join(f"{line}\n" for line in lines))


@pytest.mark.parametrize("sinks", [("failed",), ("ok", "failed"), ("no_token",)])
def test_a_call_that_missed_the_control_plane_fails_the_receipt(
    tmp_path: Path, sinks: tuple[str, ...]
) -> None:
    entry, _ = built(tmp_path)
    records = tmp_path / "records"
    write_calls(records, *sinks)
    out = tmp_path / "receipt.json"

    document = entry.parse(out, records=records)

    assert (document["execution_status"], document["incomplete_reason"]) == (
        "failed",
        "sink_failed",
    )
    assert json.loads(out.read_text()) == document
    assert document["tool"]["id"] == "midojo"


def test_calls_that_all_reached_the_control_plane_leave_the_receipt_alone(
    tmp_path: Path,
) -> None:
    entry, _ = built(tmp_path)
    records = tmp_path / "records"
    write_calls(records, "ok", "ok")

    document = entry.parse(tmp_path / "receipt.json", records=records)

    assert document["execution_status"] == VALID_RECEIPT["execution_status"]
    assert document["incomplete_reason"] == VALID_RECEIPT["incomplete_reason"]


def test_a_receipt_that_already_failed_keeps_its_own_reason(tmp_path: Path) -> None:
    failed = {
        **VALID_RECEIPT,
        "execution_status": "failed",
        "incomplete_reason": "evaluation_missing",
    }
    entry, _ = built(tmp_path)
    entry = make_entry(tmp_path, FakeMidojoAdapter(receipt=failed))
    records = tmp_path / "records"
    write_calls(records, "failed")

    document = entry.parse(tmp_path / "receipt.json", records=records)

    assert document["incomplete_reason"] == "evaluation_missing"


def test_a_run_with_no_proxy_records_is_not_a_sink_failure(tmp_path: Path) -> None:
    entry, _ = built(tmp_path)
    records = tmp_path / "records"
    records.mkdir()

    document = entry.parse(tmp_path / "receipt.json", records=records)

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
