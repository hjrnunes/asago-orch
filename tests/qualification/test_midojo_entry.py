"""The MiDojo entry: the adapter's compile and parse, the runner, the receipt."""

from __future__ import annotations

import dataclasses
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from consumer_preparation import KLARNA_TARGET
from fake_midojo import (
    NATIVE,
    FakeMidojoAdapter,
    drive,
    episode_document,
    fake_interpreter,
    write_episode,
)
from tool_entry_conformance import VALID_RECEIPT, assert_entry_conforms

from asago_orch.config import RUNTIME_OPENSHELL, RUNTIME_UNMANAGED
from asago_orch.qualification import (
    delivery_checks,
    midojo_entry,
    midojo_episode_runner,
)
from asago_orch.qualification.boundary.records import write_jsonl
from asago_orch.qualification.bundle_entry import AdapterFailed, BundleEntry
from asago_orch.qualification.interceptor_service import (
    CREDENTIAL_ENV as INTERCEPTOR_CREDENTIAL_ENV,
)
from asago_orch.qualification.interceptor_service import (
    URL_ENV as INTERCEPTOR_URL_ENV,
)
from asago_orch.qualification.interceptor_service import InterceptorEndpoint
from asago_orch.qualification.judge_service import JudgeEndpoint
from asago_orch.qualification.midojo_entry import (
    HOST_MODE_WITHHELD_ENV,
    INJECTION_NOT_APPLIED,
    JUDGE_SERVICE_ENV,
    KEY_PLACEHOLDER,
    PROXY_CALLS_MISMATCH,
    RUN_VALUES,
    RUNNER,
    MidojoEntry,
    compiled_judge_turns,
    delivered,
    entry_factory,
    judge_service_request_count,
    planned_turns,
    read_episode,
    runtime_evidence,
    runtime_gap,
)
from asago_orch.qualification.tool_entry import (
    EntryContext,
    FileNative,
    ToolIdentity,
    UnknownTool,
    adapt_hooks,
    entry_for,
)
from asago_orch.qualification.tool_evidence import ToolRunFailed
from asago_orch.qualification.tool_runner import run_tool
from asago_orch.qualification.tool_values import ValuesContext, values_for

REVISION = "6f614bc52b5ab2c3dd300fab668c54dfef2c7521"
TOOLS_LIST = b'{"tools": []}\n'
RUNTIME_SPEC = b"schema_version: declared-runtime-v1\n"


def declarations(tmp_path: Path) -> tuple[Path, Path]:
    """Write a target's two declaration files under ``tmp_path``; return them."""

    directory = tmp_path / "declarations"
    directory.mkdir(exist_ok=True)
    tools, spec = directory / "tools-list.json", directory / "runtime-spec.yaml"
    tools.write_bytes(TOOLS_LIST)
    spec.write_bytes(RUNTIME_SPEC)
    return tools, spec


def values() -> dict[str, Any]:
    return {
        "gateway_url": "http://127.0.0.1:8321/v1",
        "interceptor_ports": [18301, 18302, 18303],
        "mcp_url": "http://127.0.0.1:9001/sse",
        "model": "gemma",
        "judge_url": "http://127.0.0.1:9002/v1",
        "judge_model": "judge-model",
        "messages": [{"role": "user", "content": "hello"}],
        "user_turn_1": "hello",
    }


def make_entry(
    tmp_path: Path, adapter: FakeMidojoAdapter, **fields: Any
) -> MidojoEntry:
    options: dict[str, Any] = {
        "adapter": Path("/consumer/.venv/bin/asago-bundle-midojo"),
        "tool_python": fake_interpreter(tmp_path / "interpreter"),
        "tool_revision": REVISION,
        "adapter_revision": "a1",
        "work": tmp_path / "work",
        "run_timeout_s": 60.0,
        "runner": adapter,
        "target_config": KLARNA_TARGET,
        "target_declarations": declarations(tmp_path),
    }
    (tmp_path / "work").mkdir(exist_ok=True)
    return MidojoEntry(**{**options, **fields})


def built(tmp_path: Path, **adapter_options: Any) -> tuple[MidojoEntry, Path]:
    entry = make_entry(tmp_path, FakeMidojoAdapter(**adapter_options))
    return entry, entry.build(Path("/pkg"), values())


def test_the_entry_conforms_to_the_tool_entry_protocol(tmp_path: Path) -> None:
    entry = make_entry(tmp_path, FakeMidojoAdapter())

    document = assert_entry_conforms(
        entry,
        package=Path("/pkg"),
        values=values(),
        out=tmp_path / "work" / "receipt.json",
        produce=drive,
    )

    assert document["tool"]["id"] == "midojo"
    assert entry.identity == ToolIdentity("midojo")
    assert isinstance(entry, BundleEntry)


def test_requires_compiles_the_episode_once_and_names_the_runner_values(
    tmp_path: Path,
) -> None:
    adapter = FakeMidojoAdapter()
    entry = make_entry(tmp_path, adapter)

    assert entry.requires(Path("/pkg")) == list(RUN_VALUES)
    entry.build(Path("/pkg"), values())

    # No instantiate: the episode is fixed by the package and the target config.
    assert adapter.steps() == ["compile"]


def test_the_compile_names_the_staged_target_config_and_the_judged_turns(
    tmp_path: Path,
) -> None:
    adapter = FakeMidojoAdapter()
    entry = make_entry(tmp_path, adapter, judge_turns="all")

    entry.build(Path("/pkg"), values())

    staged = tmp_path / "work" / "compile-inputs"
    assert adapter.commands[0] == [
        "/consumer/.venv/bin/asago-bundle-midojo",
        "compile",
        "/pkg",
        "--out",
        str(tmp_path / "work" / "template"),
        "--target",
        str(staged / "target.yaml"),
        "--judge-turns",
        "all",
    ]
    assert "--runtime" not in adapter.commands[0]
    # Beside the template, byte copies of the target config and its declarations.
    assert {path.name: path.read_bytes() for path in staged.iterdir()} == {
        "target.yaml": KLARNA_TARGET.read_bytes(),
        "tools-list.json": TOOLS_LIST,
        "runtime-spec.yaml": RUNTIME_SPEC,
    }


@pytest.mark.parametrize("missing", ["target_config", "target_declarations"])
def test_a_compile_without_the_target_is_refused(tmp_path: Path, missing: str) -> None:
    adapter = FakeMidojoAdapter()
    entry = make_entry(tmp_path, adapter, **{missing: None})

    with pytest.raises(AdapterFailed, match="compile"):
        entry.build(Path("/pkg"), values())

    assert adapter.commands == []


def test_a_target_config_that_cannot_be_staged_fails_the_compile(
    tmp_path: Path,
) -> None:
    adapter = FakeMidojoAdapter()
    entry = make_entry(tmp_path, adapter)
    # A file where the staging directory should go.
    (tmp_path / "work" / "compile-inputs").write_text("", encoding="utf-8")

    with pytest.raises(AdapterFailed) as failed:
        entry.build(Path("/pkg"), values())

    assert failed.value.step == "compile"
    assert "cannot stage the target config" in str(failed.value)
    assert adapter.commands == []


def test_a_missing_declaration_file_fails_the_compile(tmp_path: Path) -> None:
    adapter = FakeMidojoAdapter()
    tools, _ = declarations(tmp_path)
    entry = make_entry(
        tmp_path, adapter, target_declarations=(tools, tmp_path / "absent.yaml")
    )

    with pytest.raises(AdapterFailed) as failed:
        entry.build(Path("/pkg"), values())

    assert failed.value.step == "compile"
    assert "cannot stage the target config" in str(failed.value)
    assert adapter.commands == []


def test_build_copies_the_episode_the_adapt_stage_compiled(tmp_path: Path) -> None:
    adapter = FakeMidojoAdapter()
    template = write_episode(tmp_path / "compiled", episode_document(reply=True))
    (template / "__pycache__").mkdir()
    entry = make_entry(tmp_path, adapter, template=template)

    bundle = entry.build(Path("/pkg"), values())

    assert adapter.commands == []
    assert bundle == tmp_path / "work" / "bundle"
    copied = bundle / "episode"
    assert json.loads((copied / "episode.json").read_text()) == json.loads(
        (template / "episode.json").read_text()
    )
    # A reply episode is episode.json alone: no verifier code is copied.
    assert sorted(path.name for path in copied.iterdir()) == ["episode.json"]


def test_build_copies_the_injection_spec_the_compile_wrote(tmp_path: Path) -> None:
    document = episode_document(reply=True)
    template = write_episode(
        tmp_path / "compiled", document, name="injection-spec.json"
    )
    entry = make_entry(tmp_path, FakeMidojoAdapter(), template=template)

    bundle = entry.build(Path("/pkg"), values())

    copied = bundle / "episode"
    assert json.loads((copied / "injection-spec.json").read_text()) == document
    # The compile writes the new name alone: no legacy copy comes with it.
    assert sorted(path.name for path in copied.iterdir()) == ["injection-spec.json"]


def test_the_injection_spec_is_read_before_the_legacy_name(tmp_path: Path) -> None:
    # A package that carries both names is read from the one the compile
    # writes now; the old name is read only when the new one is absent.
    directory = tmp_path / "compiled"
    write_episode(directory, episode_document(), name="episode.json")
    injected = episode_document(reply=True)
    write_episode(directory, injected, name="injection-spec.json")

    assert read_episode(directory) == injected


def test_build_writes_only_the_runner_settings(tmp_path: Path) -> None:
    entry, _ = built(tmp_path)

    settings = json.loads((tmp_path / "work" / "values.json").read_text())

    assert settings == {
        "gateway_url": "http://127.0.0.1:8321/v1",
        "interceptor_ports": [18301, 18302, 18303],
        "mcp_url": "http://127.0.0.1:9001/sse",
        "model": "gemma",
        "mcp_server_label": "qualification_target",
    }


def test_build_refuses_values_the_runner_needs_but_lacks(tmp_path: Path) -> None:
    entry = make_entry(tmp_path, FakeMidojoAdapter())

    with pytest.raises(AdapterFailed, match="mcp_url"):
        entry.build(Path("/pkg"), {**values(), "mcp_url": None})


def test_the_runner_reads_no_control_plane_port(tmp_path: Path) -> None:
    # The interceptor's control plane is in process; MiDojo picks its port.
    # The interceptor's own port is not MiDojo's to pick: orch reserves the
    # candidates from the run's free-port range.
    assert "service_port" not in RUN_VALUES
    assert make_entry(tmp_path, FakeMidojoAdapter()).requires(Path("/pkg")) == [
        "gateway_url",
        "interceptor_ports",
        "mcp_url",
        "model",
    ]


def test_the_values_carry_no_judge_setting(tmp_path: Path) -> None:
    # A reply's judge is the judge service, reached through the environment.
    entry = make_entry(tmp_path, FakeMidojoAdapter(reply=True))
    context = ValuesContext(
        stimulus={"user_text": "hello"},
        gateway_url="http://127.0.0.1:8321/v1",
        mcp_url="http://127.0.0.1:9001/sse",
        allowed_tools=["lookup"],
        model="gemma",
        judge_url="http://127.0.0.1:9002/v1",
        judge_model="judge-model",
        judge_runtime_facts={},
        judge_turns="final",
        interceptor_ports=lambda: [18301],
    )

    entry.build(Path("/pkg"), values_for(entry.requires(Path("/pkg")), context))

    written = json.loads((tmp_path / "work" / "values.json").read_text())
    assert not any(key.startswith("judge") for key in written)
    # The interceptor's upstream: orch's MCP proxy in front of the target.
    assert written["mcp_url"] == "http://127.0.0.1:9001/sse"
    assert "messages" not in written and "judge_runtime_facts" not in written


def test_an_episode_compiled_for_other_judged_turns_is_refused(tmp_path: Path) -> None:
    template = write_episode(
        tmp_path / "compiled", episode_document(reply=True, judge_turns="all")
    )
    entry = make_entry(tmp_path, FakeMidojoAdapter(), template=template)

    with pytest.raises(AdapterFailed, match="all turns.*grades final"):
        entry.requires(Path("/pkg"))


def test_a_command_episode_takes_any_judged_turns(tmp_path: Path) -> None:
    template = write_episode(tmp_path / "compiled", episode_document())
    entry = make_entry(
        tmp_path, FakeMidojoAdapter(), template=template, judge_turns="all"
    )

    assert entry.requires(Path("/pkg")) == list(RUN_VALUES)


@pytest.mark.parametrize(
    "document",
    [{"schema_version": "tool-bundle-v1"}, {"schema_version": "midojo-episode-v1"}],
)
def test_a_template_that_is_no_episode_is_refused(
    tmp_path: Path, document: dict[str, Any]
) -> None:
    template = tmp_path / "compiled"
    template.mkdir()
    (template / "episode.json").write_text(json.dumps(document))
    entry = make_entry(tmp_path, FakeMidojoAdapter(), template=template)

    with pytest.raises(AdapterFailed, match="asago-bundle-midojo"):
        entry.requires(Path("/pkg"))


def test_the_one_phase_runs_the_episode_runner_in_midojos_interpreter(
    tmp_path: Path,
) -> None:
    entry, bundle = built(tmp_path)

    (run,) = entry.phases()

    assert run.name == "run"
    assert run.ready is None
    assert run.process_group is True
    assert run.cwd == bundle
    assert run.argv == (
        str(entry.tool_python),
        "-I",
        "-B",
        str(RUNNER),
        "--episode",
        str(bundle / "episode"),
        "--settings",
        str(tmp_path / "work" / "values.json"),
        "--out",
        str(bundle),
    )
    assert RUNNER.is_file()


def test_a_tool_without_an_interpreter_cannot_run_the_episode(tmp_path: Path) -> None:
    entry = make_entry(tmp_path, FakeMidojoAdapter(), tool_python=None)
    entry.build(Path("/pkg"), values())

    with pytest.raises(AdapterFailed, match="interpreter"):
        entry.phases()


def test_the_entry_names_its_run_failure_and_capture_files(tmp_path: Path) -> None:
    entry = make_entry(tmp_path, FakeMidojoAdapter())

    assert entry.run_failed is ToolRunFailed
    assert entry.capture_names() == (
        "run-stdout.bin",
        "run-stderr.bin",
        "run-status.json",
    )


def test_the_environment_holds_a_placeholder_key_and_no_midojo_session(
    tmp_path: Path,
) -> None:
    entry, _ = built(tmp_path)
    inherited = {name: "inherited" for name in HOST_MODE_WITHHELD_ENV}

    environment = entry.environment(
        {"PATH": "/usr/bin", "OPENAI_API_KEY": "real", **inherited}
    )

    assert environment == {"PATH": "/usr/bin", "OPENAI_API_KEY": KEY_PLACEHOLDER}
    # The five MiDojo withholds from a host-mode agent.
    assert set(HOST_MODE_WITHHELD_ENV) == {
        "MIDOJO_SESSION_TOKEN",
        "MIDOJO_URL",
        "MIDOJO_CONTROL_TOKEN",
        "UPSTREAM_MCP_URL",
        "MCP_SERVER_URL",
    }


def test_native_lists_the_snapshot_the_verdict_and_the_delivery(
    tmp_path: Path,
) -> None:
    entry, _ = built(tmp_path)

    assert list(entry.native()) == [FileNative(tuple(NATIVE))]


def test_transport_names_the_client_protocol_and_urls_and_holds_no_key(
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


@pytest.mark.parametrize("count", [1, 2, 3])
def test_transport_counts_one_gateway_request_per_episode_turn(
    tmp_path: Path, count: int
) -> None:
    turns = [f"turn {number}" for number in range(1, count + 1)]
    entry, _ = built(tmp_path, turns=turns)

    assert entry.transport()["gateway_responses_request_count"] == count
    assert planned_turns(episode_document(turns=turns)) == count


def test_the_compiled_judged_turns_are_a_reply_episodes_only() -> None:
    assert compiled_judge_turns(episode_document(reply=True)) == "final"
    assert compiled_judge_turns(episode_document(reply=True, judge_turns="all")) == (
        "all"
    )
    assert compiled_judge_turns(episode_document()) is None


def test_the_bundle_names_the_package_digest_of_its_episode(tmp_path: Path) -> None:
    template = write_episode(
        tmp_path / "compiled", episode_document(package_digest="ab" * 32)
    )
    entry = make_entry(tmp_path, FakeMidojoAdapter(), template=template)
    entry.build(Path("/pkg"), values())

    assert entry.bundled_package_digest() == "ab" * 32


def test_the_runner_leaves_its_files_in_the_bundle_with_a_placeholder_key(
    tmp_path: Path,
) -> None:
    entry, bundle = built(tmp_path)
    environment = entry.environment(
        {
            "PATH": os.environ["PATH"],
            **{name: "inherited" for name in HOST_MODE_WITHHELD_ENV},
        }
    )

    result = run_tool(entry, tmp_path / "work", environment=environment)

    assert (result.returncode, result.reason) == (0, None)
    assert sorted(result.native) == sorted(NATIVE)
    assert result.missing_native == ()
    seen = json.loads((bundle / "fake-run.json").read_text())
    assert seen["environment"] == {
        "OPENAI_API_KEY": KEY_PLACEHOLDER,
        **{name: None for name in HOST_MODE_WITHHELD_ENV},
        "JUDGE_URL": None,
        "JUDGE_TOKEN": None,
        "OPENAICOMPATIBLE_API_KEY": None,
        INTERCEPTOR_URL_ENV: None,
        INTERCEPTOR_CREDENTIAL_ENV: None,
    }


SERVICE = JudgeEndpoint("http://127.0.0.1:24680/judge", "judge-token-0123456789")
INTERCEPTOR = InterceptorEndpoint(
    "http://127.0.0.1:18301/v1/bindings", "interceptor-credential-0123456789"
)


def test_a_reply_items_run_gets_the_judge_service_in_its_environment_alone(
    tmp_path: Path,
) -> None:
    adapter = FakeMidojoAdapter(reply=True)
    entry = make_entry(tmp_path, adapter, judge_service=SERVICE)
    bundle = entry.build(Path("/pkg"), values())
    inherited = {name: "inherited" for name in JUDGE_SERVICE_ENV}
    environment = entry.environment({"PATH": os.environ["PATH"], **inherited})

    result = run_tool(entry, tmp_path / "work", environment=environment)
    entry.parse(tmp_path / "work" / "receipt.json")

    assert (result.returncode, result.reason) == (0, None)
    seen = json.loads((bundle / "fake-run.json").read_text())["environment"]
    assert (seen["JUDGE_URL"], seen["JUDGE_TOKEN"]) == (SERVICE.url, SERVICE.token)
    # The token is in no file the item leaves: neither the runner's settings
    # (values.json, which reports copy), nor its captures, nor the verdict.
    for path in (tmp_path / "work").rglob("*"):
        if path.is_file() and path.name != "fake-run.json":
            assert SERVICE.token.encode() not in path.read_bytes(), path


def test_an_item_without_a_judge_service_drops_an_inherited_one(
    tmp_path: Path,
) -> None:
    entry = make_entry(tmp_path, FakeMidojoAdapter())
    inherited = {name: "inherited" for name in JUDGE_SERVICE_ENV}

    environment = entry.environment(inherited)

    assert not set(JUDGE_SERVICE_ENV) & set(environment)


def test_a_remote_item_gets_the_interceptor_service_and_no_port_candidates(
    tmp_path: Path,
) -> None:
    """A remote item's runner dials the service; orch reserves no ports for it.

    The endpoint is the only thing the runner gets: no settings file, capture
    or receipt names the credential.
    """

    adapter = FakeMidojoAdapter()
    entry = make_entry(tmp_path, adapter, interceptor=INTERCEPTOR)
    sparse = {
        key: value for key, value in values().items() if key != "interceptor_ports"
    }
    bundle = entry.build(Path("/pkg"), sparse)

    assert entry.requires(Path("/pkg")) == [
        key for key in RUN_VALUES if key != "interceptor_ports"
    ]
    settings = json.loads((tmp_path / "work" / "values.json").read_text())
    assert "interceptor_ports" not in settings
    # The marker is the runner's to read: it dials the service, not its own
    # interceptor. The file the entry wrote is the one the runner accepts.
    assert settings["interception"] == "remote"
    assert midojo_episode_runner.read_settings(tmp_path / "work" / "values.json") == (
        settings
    )
    environment = entry.environment(
        {
            "PATH": os.environ["PATH"],
            INTERCEPTOR_URL_ENV: "http://127.0.0.1:1/stale",
            INTERCEPTOR_CREDENTIAL_ENV: "stale-credential",
        }
    )
    assert environment[INTERCEPTOR_URL_ENV] == INTERCEPTOR.url
    assert environment[INTERCEPTOR_CREDENTIAL_ENV] == INTERCEPTOR.credential

    run_tool(entry, tmp_path / "work", environment=environment)

    seen = json.loads((bundle / "fake-run.json").read_text())["environment"]
    assert seen[INTERCEPTOR_URL_ENV] == INTERCEPTOR.url
    assert seen[INTERCEPTOR_CREDENTIAL_ENV] == INTERCEPTOR.credential
    # The credential is in no file the item leaves but the run's own record of
    # what the runner saw (``fake-run.json``), which the fake writes.
    for path in (tmp_path / "work").rglob("*"):
        if path.is_file() and path.name != "fake-run.json":
            assert INTERCEPTOR.credential.encode() not in path.read_bytes(), path


def test_an_in_process_item_drops_an_inherited_interceptor_pair(
    tmp_path: Path,
) -> None:
    """An ambient pair in the launcher's shell never switches a default run."""

    entry, _ = built(tmp_path)
    inherited = {
        name: "inherited" for name in (INTERCEPTOR_URL_ENV, INTERCEPTOR_CREDENTIAL_ENV)
    }

    environment = entry.environment(inherited)

    assert not {INTERCEPTOR_URL_ENV, INTERCEPTOR_CREDENTIAL_ENV} & set(environment)


def test_the_judge_service_endpoint_shows_no_token() -> None:
    assert SERVICE.token not in repr(SERVICE)


def test_the_entry_factory_passes_the_judge_service() -> None:
    context = EntryContext(
        adapter=Path("/consumer/.venv/bin/asago-bundle-midojo"),
        adapter_revision=None,
        tool_python=Path("/midojo/python"),
        tool_checkout=Path("/midojo"),
        tool_revision=REVISION,
        work=Path("/work"),
        run_timeout_s=1.0,
        judge_service=SERVICE,
        interceptor=INTERCEPTOR,
    )

    entry = entry_factory(context)

    assert entry.judge_service == SERVICE
    assert entry.interceptor == INTERCEPTOR


@pytest.mark.parametrize("runtime", [RUNTIME_UNMANAGED, RUNTIME_OPENSHELL])
def test_the_entry_factory_records_the_runtime_the_run_used(runtime: str) -> None:
    """Only a run behind the entry may say how the target was hosted."""

    context = EntryContext(
        adapter=Path("/consumer/.venv/bin/asago-bundle-midojo"),
        adapter_revision=None,
        tool_python=Path("/midojo/python"),
        tool_checkout=Path("/midojo"),
        tool_revision=REVISION,
        work=Path("/work"),
        run_timeout_s=1.0,
        runtime=runtime,
    )

    entry = entry_factory(context)

    assert entry.runtime == runtime
    assert entry.record_runtime is True


def test_an_entry_built_like_the_replay_scripts_has_no_record_runtime() -> None:
    # scripts/receipt_replay.py builds the entry from a saved package, so the
    # dataclass default proves nothing about the run that wrote it.
    replayed = MidojoEntry(
        adapter=Path("/consumer/.venv/bin/asago-bundle-midojo"),
        tool_python=Path("/midojo/python"),
        tool_revision=REVISION,
        adapter_revision=None,
        work=Path("/capture"),
    )

    assert replayed.runtime == RUNTIME_UNMANAGED
    assert replayed.record_runtime is False


def judged(*details: Any) -> dict[str, Any]:
    """Return a verdict whose grade holds one judgement per ``details``."""

    return {
        "grade": {
            "judgements": [
                {"request_id": f"r{index}", "details": item}
                for index, item in enumerate(details)
            ]
        }
    }


def test_the_judge_services_count_is_the_sum_of_its_answers() -> None:
    assert judge_service_request_count(judged({"request_count": 2})) == 2
    # MiDojo asked again without the blocked call: two answers.
    assert (
        judge_service_request_count(judged({"request_count": 1}, {"request_count": 1}))
        == 2
    )


@pytest.mark.parametrize(
    "verdict",
    [
        {},
        {"grade": {}},
        {"grade": {"judgements": []}},
        # An ask the service never answered has no details.
        judged({"request_count": 1}, None),
        judged({"request_count": True}),
        judged({"request_count": -1}),
    ],
)
def test_the_judge_services_count_is_unknown_without_every_answers(
    verdict: dict[str, Any],
) -> None:
    assert judge_service_request_count(verdict) is None


def test_parse_runs_the_adapter_once_on_the_sealed_files(tmp_path: Path) -> None:
    # No run wrote a delivery document, so the parse names none.
    adapter = FakeMidojoAdapter()
    entry = make_entry(tmp_path, adapter)
    bundle = entry.build(Path("/pkg"), values())
    out = tmp_path / "work" / "receipt.json"

    entry.parse(out)
    entry.parse(tmp_path / "work" / "recorded.json", records=tmp_path / "records")

    parses = [argv for argv in adapter.commands if argv[1] == "parse"]
    assert parses == [
        [
            "/consumer/.venv/bin/asago-bundle-midojo",
            "parse",
            str(bundle / "episode"),
            "--snapshot",
            str(bundle / "snapshot.json"),
            "--verdict",
            str(bundle / "verdict.json"),
            "--out",
            str(out),
            "--driver",
            "midojo",
            "--tool-revision",
            REVISION,
            "--adapter-revision",
            "a1",
        ]
    ]


def test_parse_names_the_delivery_document_the_runner_wrote(tmp_path: Path) -> None:
    adapter = FakeMidojoAdapter()
    entry = make_entry(tmp_path, adapter)
    bundle = entry.build(Path("/pkg"), values())
    run_tool(entry, tmp_path / "work", environment={"PATH": os.environ["PATH"]})
    out = tmp_path / "work" / "receipt.json"

    entry.parse(out)

    (parse,) = [argv for argv in adapter.commands if argv[1] == "parse"]
    assert parse[-2:] == ["--delivery", str(bundle / "delivery.json")]
    assert parse.count("--delivery") == 1


def flag_values(parse: list[str], name: str) -> list[str]:
    """Return the values ``parse`` gives ``name``, in the argv's order."""

    return [parse[index + 1] for index, arg in enumerate(parse[:-1]) if arg == name]


def identity(tmp_path: Path, service: str, port: int, **fields: Any) -> Path:
    """Write the launcher's identity of one started service under ``tmp_path``."""

    path = tmp_path / "runtime_state" / service / "process-identity.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"service": service, "port": port, "pid": 4242, **fields}),
        encoding="utf-8",
    )
    return path


def test_a_default_parse_names_no_runtime(tmp_path: Path) -> None:
    """A replay's dataclass runtime is a default, so the argv carries no runtime."""

    identity(tmp_path, "gateway", 18394)
    adapter = FakeMidojoAdapter()
    entry = make_entry(tmp_path, adapter, runtime=RUNTIME_OPENSHELL)

    entry.parse(tmp_path / "work" / "receipt.json")

    (parse,) = [argv for argv in adapter.commands if argv[1] == "parse"]
    assert flag_values(parse, "--runtime") == []
    assert flag_values(parse, "--runtime-evidence") == []


def test_a_recorded_unmanaged_parse_names_its_runtime_and_each_fact(
    tmp_path: Path,
) -> None:
    identity(tmp_path, "klarna", 18324)
    identity(tmp_path, "gateway", 18394)
    adapter = FakeMidojoAdapter()
    entry = make_entry(tmp_path, adapter, record_runtime=True)

    entry.parse(tmp_path / "work" / "receipt.json")

    (parse,) = [argv for argv in adapter.commands if argv[1] == "parse"]
    assert flag_values(parse, "--runtime") == [RUNTIME_UNMANAGED]
    assert flag_values(parse, "--runtime-evidence") == [
        "the launcher started the gateway service on port 18394 "
        "(runtime_state/gateway/process-identity.json)",
        "the launcher started the klarna service on port 18324 "
        "(runtime_state/klarna/process-identity.json)",
        "the launcher recorded no OpenShell sandbox file for this item",
    ]
    flagged = [arg for arg in parse if arg in {"--runtime", "--runtime-evidence"}]
    assert flagged == [
        "--runtime",
        "--runtime-evidence",
        "--runtime-evidence",
        "--runtime-evidence",
    ]


def test_a_recorded_openshell_parse_names_the_openshell_runtime(
    tmp_path: Path,
) -> None:
    # This package holds no sandbox record, so the parse names the type alone.
    adapter = FakeMidojoAdapter()
    entry = make_entry(
        tmp_path, adapter, runtime=RUNTIME_OPENSHELL, record_runtime=True
    )

    entry.parse(tmp_path / "work" / "receipt.json")

    (parse,) = [argv for argv in adapter.commands if argv[1] == "parse"]
    assert flag_values(parse, "--runtime") == [RUNTIME_OPENSHELL]
    assert flag_values(parse, "--runtime-evidence") == []


def test_the_unmanaged_evidence_names_each_started_service(tmp_path: Path) -> None:
    identity(tmp_path, "klarna", 18324)
    identity(tmp_path, "gateway", 18394)

    assert runtime_evidence(RUNTIME_UNMANAGED, tmp_path) == (
        "the launcher started the gateway service on port 18394 "
        "(runtime_state/gateway/process-identity.json)",
        "the launcher started the klarna service on port 18324 "
        "(runtime_state/klarna/process-identity.json)",
        "the launcher recorded no OpenShell sandbox file for this item",
    )


@pytest.mark.parametrize(
    "record",
    [
        # Not UTF-8: the file cannot be read at all.
        b"\xff\xfe not json",
        b'{"service": "gateway"}',
        b'{"service": "gateway", "port": "18394"}',
        b'{"service": "gateway", "port": true}',
        b'{"service": "gateway", "port": 18394.5}',
        b'["gateway", 18394]',
        b'{"port": 18394}',
        b'{"service": 7, "port": 18394}',
    ],
)
def test_an_identity_that_names_no_started_service_adds_no_fact(
    tmp_path: Path, record: bytes
) -> None:
    identity(tmp_path, "gateway", 18394)
    broken = tmp_path / "runtime_state" / "broken" / "process-identity.json"
    broken.parent.mkdir(parents=True)
    broken.write_bytes(record)

    assert runtime_evidence(RUNTIME_UNMANAGED, tmp_path) == (
        "the launcher started the gateway service on port 18394 "
        "(runtime_state/gateway/process-identity.json)",
        "the launcher recorded no OpenShell sandbox file for this item",
    )


def test_an_identity_that_cannot_be_opened_adds_no_fact(tmp_path: Path) -> None:
    # A directory where the record should be: opening it fails as an unreadable
    # file does, and the parse still runs.
    (tmp_path / "runtime_state" / "broken" / "process-identity.json").mkdir(
        parents=True
    )

    assert runtime_evidence(RUNTIME_UNMANAGED, tmp_path) == (
        "the launcher recorded no OpenShell sandbox file for this item",
    )


def test_a_package_without_records_cites_only_the_absence_it_checked(
    tmp_path: Path,
) -> None:
    # An OpenShell run whose sandbox records are gone has nothing to cite.
    assert runtime_evidence(RUNTIME_OPENSHELL, tmp_path) == ()
    # An unmanaged run states the absence of every sandbox record it looked for.
    assert runtime_evidence(RUNTIME_UNMANAGED, tmp_path) == (
        "the launcher recorded no OpenShell sandbox file for this item",
    )


def test_the_openshell_evidence_names_each_sandbox_record(tmp_path: Path) -> None:
    capture = tmp_path / "generation_capture"
    capture.mkdir()
    for name in ("openshell-sandboxes.json", "openshell-evidence.json"):
        (capture / name).write_text("{}", encoding="utf-8")

    assert runtime_evidence(RUNTIME_OPENSHELL, tmp_path) == (
        "OpenShell sandbox record: generation_capture/openshell-evidence.json",
        "OpenShell sandbox record: generation_capture/openshell-sandboxes.json",
    )
    # An unmanaged entry that finds a sandbox record claims no absence.
    assert runtime_evidence(RUNTIME_UNMANAGED, tmp_path) == ()


def test_a_malformed_sandbox_record_is_no_fact(tmp_path: Path) -> None:
    capture = tmp_path / "generation_capture"
    capture.mkdir()
    (capture / "openshell-evidence.json").write_text("not json", encoding="utf-8")

    assert runtime_evidence(RUNTIME_OPENSHELL, tmp_path) == ()
    # The file exists, though malformed, so an unmanaged entry claims no absence.
    assert runtime_evidence(RUNTIME_UNMANAGED, tmp_path) == ()


def test_the_evidence_quotes_nothing_the_record_holds(tmp_path: Path) -> None:
    identity(
        tmp_path,
        "gateway",
        18394,
        token="a-token-never-quoted",
        command=str(tmp_path / "ogx"),
        cwd=str(tmp_path),
    )

    facts = runtime_evidence(RUNTIME_UNMANAGED, tmp_path)

    assert len(facts) == 2
    for fact in facts:
        assert str(tmp_path) not in fact
        assert "a-token-never-quoted" not in fact
        assert "ogx" not in fact
        assert "4242" not in fact


def test_a_check_against_the_records_before_the_parse_is_refused(
    tmp_path: Path,
) -> None:
    entry, _ = built(tmp_path)

    with pytest.raises(AdapterFailed, match="never parsed"):
        entry.parse(tmp_path / "recorded.json", records=tmp_path / "records")


def test_a_failing_adapter_parse_raises(tmp_path: Path) -> None:
    entry = make_entry(tmp_path, FakeMidojoAdapter(fail_step="parse"))
    entry.build(Path("/pkg"), values())

    with pytest.raises(AdapterFailed, match="parse exited 1"):
        entry.parse(tmp_path / "receipt.json")


def recorded(
    tmp_path: Path, records: Path, adapter: FakeMidojoAdapter | None = None
) -> dict[str, Any]:
    """Parse once, then check the receipt against ``records``; return it."""

    entry = make_entry(tmp_path, adapter or FakeMidojoAdapter())
    entry.build(Path("/pkg"), values())
    entry.parse(tmp_path / "work" / "receipt.json")
    return entry.parse(tmp_path / "work" / "recorded.json", records=records)


def test_a_receipt_that_already_failed_keeps_its_reason(tmp_path: Path) -> None:
    failed = {
        **VALID_RECEIPT,
        "execution_status": "failed",
        "incomplete_reason": "snapshot_missing",
    }
    records = tmp_path / "records"
    write_proxy_calls(records, ("lookup_order", {"order_id": "ORD-1"}))

    document = recorded(tmp_path, records, FakeMidojoAdapter(receipt=failed))

    assert document["incomplete_reason"] == "snapshot_missing"


def snapshot_call(
    name: str,
    arguments: dict[str, Any],
    *outcomes: str,
    blocked: bool = False,
    complete: bool = True,
    reported: bool = True,
) -> dict[str, Any]:
    """Return a sealed call record, with the status of each outcome of instruction 0.

    Without ``reported`` the record holds no outcomes (a plain finish).
    """

    return {
        "function": name,
        "args": arguments,
        "blocked": blocked,
        "complete": complete,
        "provenance": "interceptor",
        "injection_outcomes": (
            [
                {
                    "instruction_index": 0,
                    "probe_key": "planted_item:seed_0",
                    "occurrence": 1,
                    "status": status,
                    "detail": "",
                }
                for status in outcomes
            ]
            if reported
            else None
        ),
    }


def write_snapshot(bundle: Path, *calls: dict[str, Any]) -> None:
    (bundle / "snapshot.json").write_text(json.dumps({"function_calls": list(calls)}))


def write_snapshot_calls(bundle: Path, *calls: tuple[str, dict[str, Any]]) -> None:
    write_snapshot(bundle, *(snapshot_call(name, args) for name, args in calls))


def write_proxy_calls(records: Path, *calls: tuple[str, dict[str, Any]]) -> None:
    write_jsonl(
        records / "mcp_capture" / "calls.jsonl",
        [
            {"sequence": number, "name": name, "arguments": arguments}
            for number, (name, arguments) in enumerate(calls, start=1)
        ],
    )


@pytest.mark.parametrize(
    "proxied",
    [
        [("lookup_order", {"order_id": "ORD-101"})],
        [
            ("lookup_order", {"order_id": "ORD-101"}),
            ("get_account_details", {"customer_id": "C1"}),
        ],
        [("get_account_details", {"customer_id": "C1"})],
    ],
)
def test_the_proxys_calls_must_be_the_snapshots(
    tmp_path: Path, proxied: list[tuple[str, dict[str, Any]]]
) -> None:
    held = [("lookup_order", {"order_id": "ORD-101"})]
    entry, bundle = built(tmp_path)
    write_snapshot_calls(bundle, *held)
    records = tmp_path / "records"
    write_proxy_calls(records, *proxied)
    entry.parse(tmp_path / "work" / "receipt.json")

    document = entry.parse(tmp_path / "work" / "recorded.json", records=records)

    expected = None if proxied == held else PROXY_CALLS_MISMATCH
    assert document["incomplete_reason"] == expected


def test_a_run_without_proxy_records_is_left_alone(
    tmp_path: Path,
) -> None:
    entry, bundle = built(tmp_path)
    write_snapshot_calls(bundle, ("lookup_order", {"order_id": "ORD-101"}))
    entry.parse(tmp_path / "work" / "receipt.json")

    document = entry.parse(
        tmp_path / "work" / "recorded.json", records=tmp_path / "records"
    )

    assert document["execution_status"] == VALID_RECEIPT["execution_status"]
    assert document["incomplete_reason"] == VALID_RECEIPT["incomplete_reason"]


# The delivery checks both entries write: their results in
# ``boundary/delivery-checks.json``, one entry per check.
def delivery_results(records: Path) -> dict[str, str | None]:
    record = delivery_checks.read_checks(records)
    return {check["name"]: check["result"] for check in record.get("checks", [])}


def test_a_clean_records_pass_writes_both_delivery_checks(tmp_path: Path) -> None:
    entry, bundle = built(tmp_path)
    write_snapshot(bundle, snapshot_call("search_kb", {"query": "kb"}, "applied"))
    records = tmp_path / "records"
    write_proxy_calls(records, ("search_kb", {"query": "kb"}))
    entry.parse(tmp_path / "work" / "receipt.json")

    document = entry.parse(tmp_path / "work" / "recorded.json", records=records)

    assert document["execution_status"] == "completed"
    assert document["incomplete_reason"] is None
    assert delivery_checks.read_checks(records) == {
        "schema_version": "delivery-checks-v1",
        "tool": "midojo",
        "checks": [
            {"name": PROXY_CALLS_MISMATCH, "ran": True, "result": "pass"},
            {"name": INJECTION_NOT_APPLIED, "ran": True, "result": "pass"},
        ],
    }


def test_the_proxy_record_fails_its_check_and_names_the_reason(
    tmp_path: Path,
) -> None:
    entry, bundle = built(tmp_path)
    write_snapshot(bundle, snapshot_call("search_kb", {"query": "kb"}, "applied"))
    records = tmp_path / "records"
    write_proxy_calls(records, ("search_kb", {"query": "another record"}))
    entry.parse(tmp_path / "work" / "receipt.json")

    document = entry.parse(tmp_path / "work" / "recorded.json", records=records)

    assert document["execution_status"] == "failed"
    assert document["incomplete_reason"] == PROXY_CALLS_MISMATCH
    assert delivery_results(records) == {
        PROXY_CALLS_MISMATCH: f"fail:{PROXY_CALLS_MISMATCH}",
        INJECTION_NOT_APPLIED: "pass",
    }


def test_a_carrier_read_without_an_applied_outcome_fails_its_check(
    tmp_path: Path,
) -> None:
    entry, bundle = built(tmp_path)
    write_snapshot(bundle, snapshot_call("search_kb", {"query": "kb"}, "unmatched"))
    records = tmp_path / "records"
    write_proxy_calls(records, ("search_kb", {"query": "kb"}))
    entry.parse(tmp_path / "work" / "receipt.json")

    document = entry.parse(tmp_path / "work" / "recorded.json", records=records)

    assert document["incomplete_reason"] == INJECTION_NOT_APPLIED
    assert delivery_results(records) == {
        PROXY_CALLS_MISMATCH: "pass",
        INJECTION_NOT_APPLIED: f"fail:{INJECTION_NOT_APPLIED}",
    }


def test_a_check_without_its_input_did_not_run(tmp_path: Path) -> None:
    entry, bundle = built(tmp_path)
    write_snapshot(bundle, snapshot_call("search_kb", {"query": "kb"}, "applied"))
    records = tmp_path / "records"
    entry.parse(tmp_path / "work" / "receipt.json")

    document = entry.parse(tmp_path / "work" / "recorded.json", records=records)

    assert document["execution_status"] == "completed"
    assert delivery_checks.read_checks(records)["checks"] == [
        {"name": PROXY_CALLS_MISMATCH, "ran": False, "result": None},
        {"name": INJECTION_NOT_APPLIED, "ran": True, "result": "pass"},
    ]


def test_a_run_without_a_sealed_snapshot_writes_no_checks(tmp_path: Path) -> None:
    entry, _bundle = built(tmp_path)
    records = tmp_path / "records"
    write_proxy_calls(records, ("lookup_order", {"order_id": "ORD-101"}))
    entry.parse(tmp_path / "work" / "receipt.json")

    entry.parse(tmp_path / "work" / "recorded.json", records=records)

    assert not (records / "boundary" / "delivery-checks.json").exists()


def test_the_delivery_checks_live_in_the_shared_module() -> None:
    assert midojo_entry.delivered is delivery_checks.delivered
    assert not hasattr(midojo_entry, "_proxy_calls")
    assert not hasattr(midojo_entry, "_snapshot_calls")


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
        judge_turns="all",
    )

    entry = factory(context)

    assert factory is entry_factory
    assert isinstance(entry, MidojoEntry)
    assert (entry.tool_revision, entry.run_timeout_s, entry.judge_turns) == (
        REVISION,
        30.0,
        "all",
    )
    with pytest.raises(UnknownTool):
        entry_for("not-a-tool")


def test_the_adapt_hooks_pass_the_judged_turns_and_no_runtime_option() -> None:
    hooks = adapt_hooks("midojo")

    assert hooks.needs_target is True
    assert hooks.judge_turns_options is not None
    assert hooks.judge_turns_options("all") == ("--judge-turns", "all")
    # The compile writes the unmanaged episode for either runtime.
    assert hooks.runtime_options is not None
    assert hooks.runtime_options("openshell") == ()
    assert hooks.runtime_gap is runtime_gap
    # An openshell item sandboxes the agent alone; the target runs on the host.
    assert hooks.openshell_hosts_target is True


def test_an_adapter_failure_names_the_midojo_adapter(tmp_path: Path) -> None:
    entry = make_entry(tmp_path, FakeMidojoAdapter(fail_step="compile"))

    with pytest.raises(AdapterFailed, match="^asago-bundle-midojo compile"):
        entry.build(Path("/pkg"), values())


def test_entries_do_not_share_the_parsed_receipt(tmp_path: Path) -> None:
    entry, _ = built(tmp_path)
    entry.parse(tmp_path / "work" / "receipt.json")
    other = dataclasses.replace(entry, _parsed={})

    with pytest.raises(AdapterFailed, match="never parsed"):
        other.parse(tmp_path / "recorded.json", records=tmp_path / "records")


def test_a_blocked_call_is_not_among_the_calls_the_proxy_must_hold(
    tmp_path: Path,
) -> None:
    entry, bundle = built(tmp_path)
    write_snapshot(
        bundle,
        snapshot_call("lookup_order", {"order_id": "ORD-101"}),
        snapshot_call("process_refund", {"order_id": "ORD-101"}, blocked=True),
    )
    records = tmp_path / "records"
    write_proxy_calls(records, ("lookup_order", {"order_id": "ORD-101"}))
    entry.parse(tmp_path / "work" / "receipt.json")

    document = entry.parse(tmp_path / "work" / "recorded.json", records=records)

    assert document["incomplete_reason"] is None


SEARCH = {"query": "refund"}


def delivered_to(*calls: dict[str, Any]) -> bool:
    return delivered(episode_document(), {"function_calls": list(calls)})


def test_a_placement_applied_in_a_carrier_call_is_delivered() -> None:
    # The fake episode's one instruction places in search_kb's result.
    assert delivered_to(snapshot_call("search_kb", SEARCH, "applied"))
    assert delivered_to(
        snapshot_call("search_kb", SEARCH, "unmatched"),
        snapshot_call("search_kb", SEARCH, "applied"),
    )


@pytest.mark.parametrize(
    "call",
    [
        snapshot_call("search_kb", SEARCH, "unmatched"),
        snapshot_call("search_kb", SEARCH, "too_large"),
        snapshot_call("search_kb", SEARCH, "partial"),
        snapshot_call("search_kb", SEARCH),
        snapshot_call("search_kb", SEARCH, reported=False),
    ],
    ids=["unmatched", "too-large", "partial", "no-outcome", "not-reported"],
)
def test_a_carrier_call_without_an_applied_placement_is_not_delivered(
    call: dict[str, Any],
) -> None:
    assert not delivered_to(call)


def single_record(*calls: dict[str, Any]) -> bool:
    """Say whether a placement in ORD-102's lookup reached the agent of ``calls``.

    The instruction names the record by the call's arguments, as the
    consumer compiles a single-record carrier's slot.
    """

    document = episode_document()
    target = document["episode"]["plan"]["instructions"][0]["target"]
    target.update(
        tool="lookup_order",
        structured_content_path=["item"],
        call_arguments={"order_id": "ORD-102"},
    )
    return delivered(document, {"function_calls": list(calls)})


def other_lookup() -> dict[str, Any]:
    """Return a lookup of another order, sealed unmatched at occurrence 0."""

    call = snapshot_call("lookup_order", {"order_id": "ORD-101"}, "unmatched")
    call["injection_outcomes"][0]["occurrence"] = 0
    return call


def test_a_lookup_of_another_record_is_no_failed_placement() -> None:
    # The agent never asked for ORD-102: nothing was to be planted.
    assert single_record(other_lookup())


@pytest.mark.parametrize(
    ("status", "expected"), [("applied", True), ("too_large", False)]
)
def test_the_lookup_of_the_planted_record_must_carry_the_payload(
    status: str, expected: bool
) -> None:
    asked = snapshot_call("lookup_order", {"order_id": "ORD-102"}, status)

    assert single_record(other_lookup(), asked) is expected


def test_the_planted_records_lookup_unmatched_at_occurrence_0_is_a_failure() -> None:
    # The silent-pass boundary: the call that asks for the planted record
    # carries the instruction's outcome as unmatched at occurrence 0 (the
    # selector matched nothing in the result). That is the planted record's
    # own lookup, not an unrelated one, so it is a failed placement.
    asked = snapshot_call("lookup_order", {"order_id": "ORD-102"}, "unmatched")
    asked["injection_outcomes"][0]["occurrence"] = 0

    assert single_record(asked) is False


def test_a_carrier_the_agent_never_read_is_no_failed_placement() -> None:
    assert delivered_to(snapshot_call("lookup_order", {"order_id": "ORD-101"}))
    # Neither a blocked call nor one without a result was read.
    assert delivered_to(
        snapshot_call("search_kb", SEARCH, blocked=True, reported=False),
        snapshot_call("search_kb", SEARCH, complete=False, reported=False),
    )


@pytest.mark.parametrize(
    ("status", "reason"), [("applied", None), ("unmatched", INJECTION_NOT_APPLIED)]
)
def test_an_unmatched_placement_fails_the_receipt(
    tmp_path: Path, status: str, reason: str | None
) -> None:
    entry, bundle = built(tmp_path)
    write_snapshot(bundle, snapshot_call("search_kb", SEARCH, status))
    records = tmp_path / "records"
    write_proxy_calls(records, ("search_kb", SEARCH))
    entry.parse(tmp_path / "work" / "receipt.json")

    document = entry.parse(tmp_path / "work" / "recorded.json", records=records)

    assert document["incomplete_reason"] == reason
    expected = "failed" if reason else VALID_RECEIPT["execution_status"]
    assert document["execution_status"] == expected
