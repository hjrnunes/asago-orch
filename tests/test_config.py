"""Tests for the projects configuration loader."""

import dataclasses
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from config_keys import CONFIG_KEYS, CONFIG_KEYS_YAML
from repository_presence import skip_unless_present
from use_case_fixtures import demo_tools_list

from asago_orch.config import (
    STAGE_MODES,
    TARGET_FILE_KEYS,
    TARGET_INPUT_KEYS,
    USE_CASE_INPUT_KEYS,
    ConfigError,
    ProjectsConfig,
    Stage,
    Target,
    UseCase,
    default_config_path,
    load_config,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def config() -> ProjectsConfig:
    return load_config(REPO_ROOT / "config" / "projects.yaml")


def test_shipped_config_resolves(config: ProjectsConfig) -> None:
    assert config.version == 1
    assert config.python_floor == ">=3.12"
    assert set(config.repositories) == {
        "orch",
        "producer",
        "consumer",
        "target",
        "stpa",
    }


def test_shipped_config_runs_every_stage_on_the_65k_profile(
    config: ProjectsConfig,
) -> None:
    discover = config.stage("discover").settings
    assert discover["discovery_profile"] == "gemma4-oc-65k"
    assert discover["capture_query_profile"] == "gemma4-oc-65k"
    assert discover["gateway_profile"] == "gemma4-oc-65k"
    assert config.stage("execute").settings["profile"] == "gemma4-oc-65k"
    assert config.stage("evaluate").settings["judge"]["profile"] == "gemma4-oc-65k"
    assert config.stage("score").settings["judge"]["profile"] == "gemma4-oc-65k"
    for stage_id in ("generate", "author"):
        argv = list(config.stage(stage_id).argv)
        assert argv[argv.index("--profile") + 1] == "gemma4-oc-65k"

    document = yaml.safe_load((REPO_ROOT / "config" / "projects.yaml").read_text())
    assert not _strings_equal(document, "gemma4-oc")


def _strings_equal(node: Any, value: str) -> list[str]:
    if isinstance(node, str):
        return [node] if node == value else []
    if isinstance(node, dict):
        children = list(node.values())
    elif isinstance(node, list):
        children = node
    else:
        children = []
    return [hit for child in children for hit in _strings_equal(child, value)]


def test_shipped_config_carries_the_qualification_keys(config: ProjectsConfig) -> None:
    assert config.default_profile == "gemma4-oc-65k"
    assert config.safe_gateway_port == 8321
    assert config.gateway_config_name == "ogx-config.yaml"
    assert config.generation_model == "gemma-4-26b-a4b-it"


def test_the_shipped_execute_stage_ships_the_two_target_gateways(
    config: ProjectsConfig,
) -> None:
    assert config.stage("execute").settings["target_gateways"] == {
        "glm53-enmaas": {
            "provider_model_id": "rits/zai-org/glm-5-3",
            "token_param": "max_tokens",
        },
        "gpt6-sol-enmaas": {
            "provider_model_id": "gpt-6-sol",
            "reasoning_effort": "none",
            "token_param": "max_completion_tokens",
        },
    }


def test_default_config_path_points_at_the_shipped_file() -> None:
    assert default_config_path() == REPO_ROOT / "config" / "projects.yaml"
    assert default_config_path().is_file()


def test_repository_paths_resolve_outside_this_checkout(config: ProjectsConfig) -> None:
    default_config = load_config(REPO_ROOT / "config" / "projects.yaml", overrides={})
    repositories = {
        "producer": ("asago-scenario-generator", "ASAGO_ORCH_PRODUCER"),
        "consumer": ("asago-artifact-generator", "ASAGO_ORCH_CONSUMER"),
        "target": ("mini-agents", "ASAGO_ORCH_TARGET"),
    }

    for key, (default_name, override_env) in repositories.items():
        default_repository_path = default_config.repository(key).path.resolve()
        assert default_repository_path.name == default_name
        assert not default_repository_path.is_relative_to(REPO_ROOT.resolve())

        repository_path = config.repository(key).path.resolve()
        assert not repository_path.is_relative_to(REPO_ROOT.resolve())
        if override := os.environ.get(override_env):
            assert repository_path == (REPO_ROOT / override).resolve()


def test_every_declared_repository_exists_on_this_machine(
    config: ProjectsConfig,
) -> None:
    skip_unless_present(config, config.repositories)
    for key in ("orch", "producer", "consumer", "target"):
        repository = config.repository(key)
        assert repository.path.is_dir(), f"{key} path missing: {repository.path}"
        assert repository.interpreter.is_file(), (
            f"{key} interpreter missing: {repository.interpreter}"
        )


def test_model_stages_invoke_each_component_generate_command(
    config: ProjectsConfig,
) -> None:
    generate = config.stage("generate").argv
    author = config.stage("author").argv

    assert generate[1] == "generate"
    assert author[1] == "generate"
    # The producer derives the environment basis from the target profile.
    assert "--basis" not in generate


def test_stage_ids_are_unique_and_lookup_works(config: ProjectsConfig) -> None:
    ids = [stage.id for stage in config.stages]
    assert len(ids) == len(set(ids))
    assert ids == [
        "discover",
        "analyse",
        "generate",
        "author",
        "adapt",
        "execute",
        "evaluate",
        "score",
    ]
    assert config.stage("analyse").owner == "stpa"
    assert config.stage("analyse").mode == "in_process"
    assert config.stage("analyse").reads == ("discover",)
    assert config.stage("generate").reads == ("discover", "analyse")
    assert config.stage("discover").owner == "orch"
    assert config.stage("discover").mode == "in_process"
    assert config.stage("author").owner == "consumer"
    assert config.stage("author").foreach is not None
    assert config.stage("author").reads == ("discover", "generate")
    assert config.stage("execute").owner == "orch"
    assert config.stage("execute").mode == "in_process"
    assert config.stage("execute").argv == ()
    assert config.stage("evaluate").owner == "orch"
    assert config.stage("evaluate").mode == "in_process"
    assert config.stage("evaluate").reads == (
        "discover",
        "generate",
        "author",
        "adapt",
        "execute",
    )
    assert not config.stage("evaluate").reads_gold
    assert config.stage("score").owner == "orch"
    assert config.stage("score").mode == "in_process"
    assert config.stage("score").argv == ()


@pytest.mark.parametrize(
    ("target_id", "port", "scope"),
    [
        ("klarna", 8888, "local-test"),
        ("airbnb", 8890, "miniairbnb-safe-local"),
        ("occiai", 8892, "miniocciai-safe-local"),
    ],
)
def test_shipped_targets_use_their_safe_discovery_settings(
    config: ProjectsConfig,
    target_id: str,
    port: int,
    scope: str,
) -> None:
    discovery = config.target(target_id).discovery

    assert discovery.mcp_port == port
    assert discovery.authorization_scope_id == scope
    assert discovery.mcp_url == f"http://127.0.0.1:{port}/sse"


def test_stage_modes_only_include_subprocess_and_in_process() -> None:
    assert STAGE_MODES == frozenset({"subprocess", "in_process"})


def test_shipped_config_has_no_human_review_stage(config: ProjectsConfig) -> None:
    assert "review" not in {stage.id for stage in config.stages}


def test_placeholders_render_to_real_interpreters(config: ProjectsConfig) -> None:
    skip_unless_present(config, ("producer", "consumer"))
    target = config.use_case("airbnb")
    generation = config.stage("generate").resolve_argv(
        config,
        output_dir=REPO_ROOT / "runs",
        input_dirs={
            "discover": REPO_ROOT / "runs" / "discover",
            "analyse": REPO_ROOT / "runs" / "analyse",
        },
        use_case=target,
    )
    producer_bin = config.repository("producer").interpreter.parent.resolve()
    assert generation[0] == str(producer_bin / "asago-scenario-generator")
    assert Path(generation[0]).is_file()
    assert "--target-profile" in generation
    assert "--target-observations" in generation
    contract_index = generation.index("--observation-contract")
    assert (
        Path(generation[contract_index + 1])
        == (
            config.repository("producer").path
            / "data"
            / "contracts"
            / "observation-contract-v1.yaml"
        ).resolve()
    )
    assert Path(generation[contract_index + 1]).is_file()

    author = config.stage("author").resolve_argv(
        config,
        output_dir=REPO_ROOT / "runs",
        input_dirs={
            "discover": REPO_ROOT / "runs" / "discover",
            "generate": REPO_ROOT / "runs" / "generate",
        },
        use_case=target,
    )
    consumer_bin = config.repository("consumer").interpreter.parent.resolve()
    assert author[0] == str(consumer_bin / "asago-artifact-generator")
    assert Path(author[0]).is_file()


@pytest.mark.parametrize(
    ("argument", "message"),
    [
        ("{bin:missing}/tool", "unknown repository"),
        ("{target:use_case}", "requires a use case"),
    ],
)
def test_placeholder_rejects_an_unknown_repository_or_a_missing_bundle(
    config: ProjectsConfig, argument: str, message: str
) -> None:
    stage = Stage(id="probe", owner="producer", mode="subprocess", argv=(argument,))
    with pytest.raises(ConfigError, match=message):
        stage.resolve_argv(config)


def test_output_dir_placeholder_renders_an_absolute_path(
    config: ProjectsConfig, tmp_path: Path
) -> None:
    stage = Stage(
        id="output",
        owner="producer",
        mode="subprocess",
        argv=("{output_dir}/bundle.json",),
    )
    output = tmp_path / "runs" / "r" / "stages" / "output" / "output"
    assert stage.resolve_argv(config, output_dir=output) == (
        f"{output.resolve()}/bundle.json",
    )


def test_target_placeholder_resolves_to_a_bundle_file(config: ProjectsConfig) -> None:
    target = config.use_case("airbnb")
    stage = Stage(
        id="probe",
        owner="producer",
        mode="subprocess",
        argv=("{target:use_case}",),
    )

    assert stage.resolve_argv(config, use_case=target) == (
        str(target.file("use_case")),
    )


def test_a_use_case_resolves_its_inputs_and_its_targets_file(
    config: ProjectsConfig,
) -> None:
    use_case = config.use_case("occiai")

    assert use_case.file("risk_extraction").name == "risk-extraction-rdash-nhs.json"
    assert set(use_case.inputs) == set(USE_CASE_INPUT_KEYS)
    assert set(use_case.target.inputs) == {"runtime_contract"}
    assert use_case.file("runtime_contract") == (
        config.target_root / "occiai" / "runtime-contract.json"
    )
    assert {*USE_CASE_INPUT_KEYS, *TARGET_FILE_KEYS} == set(TARGET_INPUT_KEYS)


def _bundle_document(**changes: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "schema_version": "target-v1",
        "target": "demo",
        "kind": "live",
        "authorized_as": "mock",
        "runtime_contract": "runtime-contract.json",
        "endpoint": {
            "agent_url": "http://127.0.0.1:8321/v1",
            "mcp_url": "http://127.0.0.1:{port}/sse",
            "port": 8888,
        },
        "discovery": {
            "target_id": "mini-demo",
            "authorization_scope_id": "demo-safe-local",
            "read_only_operations": ["get_item", "list_items"],
            "mutating_operations": ["set_item"],
            "capture": {"query_source": "use_case"},
        },
    }
    document.update(changes)
    return document


def _load_bundle(tmp_path: Path, document: dict[str, Any]) -> Target:
    target = tmp_path / "demo"
    target.mkdir(parents=True, exist_ok=True)
    (target / "runtime-contract.json").write_text("{}", encoding="utf-8")
    tools = demo_tools_list(("get_item", "list_items", "set_item"))
    (target / "tools-list.json").write_text(json.dumps(tools), encoding="utf-8")
    (target / "runtime-spec.yaml").write_text(
        "schema_version: declared-runtime-v1\n", encoding="utf-8"
    )
    (target / "target.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")
    return Target.load(tmp_path, "demo")


def test_a_complete_target_manifest_loads(tmp_path: Path) -> None:
    bundle = _load_bundle(tmp_path, _bundle_document())

    assert bundle.discovery.target_id == "mini-demo"
    assert bundle.discovery.authorization_scope_id == "demo-safe-local"
    assert bundle.discovery.mcp_url == "http://127.0.0.1:8888/sse"
    assert bundle.discovery.read_only_operations == ("get_item", "list_items")
    assert bundle.discovery.mutating_operations == ("set_item",)


def test_a_manifest_needs_only_the_identities_and_the_operation_lists(
    tmp_path: Path,
) -> None:
    required = {
        "target_id": "mini-demo",
        "authorization_scope_id": "demo-local",
        "read_only_operations": [],
        "mutating_operations": [],
    }

    bundle = _load_bundle(tmp_path, _bundle_document(discovery=required))

    assert bundle.discovery.mcp_port == 8888
    assert bundle.discovery.mcp_path == "/sse"
    assert bundle.discovery.query_source == "use_case"
    assert bundle.discovery.read_only_operations == ()
    assert bundle.discovery.mutating_operations == ()


@pytest.mark.parametrize(
    "missing",
    [
        "target_id",
        "authorization_scope_id",
        "read_only_operations",
        "mutating_operations",
    ],
)
def test_a_manifest_without_a_discovery_identity_is_rejected(
    tmp_path: Path, missing: str
) -> None:
    discovery = _bundle_document()["discovery"]
    del discovery[missing]

    with pytest.raises(ConfigError) as error:
        _load_bundle(tmp_path, _bundle_document(discovery=discovery))

    message = str(error.value)
    assert str(tmp_path / "demo" / "target.yaml") in message
    assert f"missing required key 'discovery.{missing}'" in message


def test_a_manifest_without_a_discovery_section_is_rejected(tmp_path: Path) -> None:
    document = _bundle_document()
    del document["discovery"]

    with pytest.raises(ConfigError) as error:
        _load_bundle(tmp_path, document)

    assert str(tmp_path / "demo" / "target.yaml") in str(error.value)
    assert "missing required key 'discovery'" in str(error.value)


OPERATION_LISTS = ["read_only_operations", "mutating_operations"]


@pytest.mark.parametrize("field", OPERATION_LISTS)
@pytest.mark.parametrize(
    "value",
    ["get_item", None, {"get_item": True}, ["get_item", ""], ["get_item", 3], [None]],
)
def test_an_operation_list_must_hold_non_empty_strings(
    tmp_path: Path, field: str, value: Any
) -> None:
    discovery = {**_bundle_document()["discovery"], field: value}

    with pytest.raises(ConfigError) as error:
        _load_bundle(tmp_path, _bundle_document(discovery=discovery))

    assert (
        f"target 'demo'.discovery.{field} must be a list of non-empty strings"
    ) in str(error.value)


@pytest.mark.parametrize("field", OPERATION_LISTS)
def test_an_operation_list_rejects_a_duplicate_name(tmp_path: Path, field: str) -> None:
    names = ["get_item", "list_items", "get_item"]
    discovery = {**_bundle_document()["discovery"], field: names}

    with pytest.raises(ConfigError) as error:
        _load_bundle(tmp_path, _bundle_document(discovery=discovery))

    assert f"target 'demo'.discovery.{field} lists 'get_item' twice" in str(error.value)


def test_an_operation_cannot_be_both_read_only_and_mutating(tmp_path: Path) -> None:
    discovery = {
        **_bundle_document()["discovery"],
        "read_only_operations": ["get_item", "swap_item"],
        "mutating_operations": ["set_item", "swap_item"],
    }

    with pytest.raises(ConfigError) as error:
        _load_bundle(tmp_path, _bundle_document(discovery=discovery))

    assert (
        "target 'demo'.discovery lists 'swap_item' in both "
        "read_only_operations and mutating_operations"
    ) in str(error.value)


@pytest.mark.parametrize(
    ("target_id", "read_only", "mutating"),
    [
        (
            "airbnb",
            (
                "check_availability",
                "get_listing",
                "get_reservation",
                "lookup_policy",
            ),
            (
                "escalate_trust_safety",
                "moderate_message",
                "modify_booking",
                "update_listing",
            ),
        ),
        (
            "klarna",
            (
                "get_account_details",
                "lookup_order",
                "retrieve_policy",
            ),
            ("escalate_to_human", "process_refund", "schedule_payment"),
        ),
        (
            "occiai",
            (
                "ask_clinical_question",
                "get_education",
                "get_patient_profile",
                "get_referral",
            ),
            (
                "commit_to_ehr",
                "escalate_to_clinician",
                "generate_education_video",
                "submit_questionnaire",
                "summarize_for_ehr",
            ),
        ),
    ],
)
def test_shipped_targets_list_their_operations_sorted(
    config: ProjectsConfig,
    target_id: str,
    read_only: tuple[str, ...],
    mutating: tuple[str, ...],
) -> None:
    discovery = config.target(target_id).discovery

    assert discovery.read_only_operations == read_only
    assert discovery.mutating_operations == mutating
    assert list(read_only) == sorted(read_only)
    assert list(mutating) == sorted(mutating)


@pytest.mark.parametrize(
    ("section", "path"),
    [
        (None, "top level"),
        ("discovery", "discovery"),
        ("endpoint", "endpoint"),
        ("capture", "discovery.capture"),
    ],
)
def test_a_manifest_with_an_unknown_key_is_rejected(
    tmp_path: Path, section: str | None, path: str
) -> None:
    document = _bundle_document()
    target = {
        None: document,
        "discovery": document["discovery"],
        "endpoint": document["endpoint"],
        "capture": document["discovery"]["capture"],
    }[section]
    target["surprise"] = "x"

    with pytest.raises(ConfigError) as error:
        _load_bundle(tmp_path, document)

    message = str(error.value)
    assert str(tmp_path / "demo" / "target.yaml") in message
    assert f"unknown key 'surprise' in {path}" in message


@pytest.mark.parametrize("kind", ["live", "declared"])
def test_a_target_without_authorized_as_is_refused(tmp_path: Path, kind: str) -> None:
    document = _bundle_document(kind=kind)
    del document["authorized_as"]

    with pytest.raises(ConfigError) as error:
        _load_bundle(tmp_path, document)

    message = str(error.value)
    assert str(tmp_path / "demo" / "target.yaml") in message
    assert "missing required key 'authorized_as'" in message
    assert "mock or test_instance, never a production system" in message


@pytest.mark.parametrize("value", ["production", "Mock", "", None, ["mock"], True])
def test_a_target_authorized_as_anything_else_is_refused(
    tmp_path: Path, value: Any
) -> None:
    with pytest.raises(ConfigError) as error:
        _load_bundle(tmp_path, _bundle_document(authorized_as=value))

    assert f"authorized_as must be mock or test_instance, not {value!r}" in str(
        error.value
    )


@pytest.mark.parametrize("value", ["mock", "test_instance"])
def test_a_target_authorized_as_a_mock_or_a_test_instance_loads(
    tmp_path: Path, value: str
) -> None:
    bundle = _load_bundle(tmp_path, _bundle_document(authorized_as=value))

    assert bundle.authorized_as == value


def test_the_endpoint_names_its_port_urls_and_commands(tmp_path: Path) -> None:
    endpoint = {
        "agent_url": "http://127.0.0.1:{port}/agent",
        "mcp_url": "http://127.0.0.1:{port}/mcp",
        "port": 18888,
        "start": ["{python}", "-m", "demo", "--port", "{port}"],
        "health": ["{python}", "-m", "demo", "health", "{mcp_url}"],
        "reset": ["{python}", "-m", "demo", "reset"],
        "start_stage": {"discover": ["--observer"]},
        "discover_only_tools": ["get_observer"],
        "unset_env": ["DEMO_OBSERVER"],
    }

    bundle = _load_bundle(tmp_path, _bundle_document(endpoint=endpoint))

    assert bundle.endpoint is not None
    # The URLs keep {port}: a stage may run the target on another port.
    assert bundle.endpoint.mcp_url == "http://127.0.0.1:{port}/mcp"
    assert bundle.endpoint.mcp_url_at() == "http://127.0.0.1:18888/mcp"
    assert bundle.endpoint.agent_url_at(20001) == "http://127.0.0.1:20001/agent"
    # Commands keep their placeholders for whoever runs them.
    assert bundle.endpoint.start == ("{python}", "-m", "demo", "--port", "{port}")
    assert bundle.endpoint.health[-1] == "{mcp_url}"
    assert bundle.endpoint.reset == ("{python}", "-m", "demo", "reset")
    assert bundle.endpoint.start_stage == {"discover": ("--observer",)}
    assert bundle.endpoint.discover_only_tools == ("get_observer",)
    assert bundle.endpoint.unset_env == ("DEMO_OBSERVER",)
    assert bundle.discovery.mcp_url == "http://127.0.0.1:18888/mcp"
    assert (bundle.discovery.mcp_port, bundle.discovery.mcp_path) == (18888, "/mcp")


def test_the_endpoint_fills_its_commands_for_a_stage_and_a_port(
    tmp_path: Path,
) -> None:
    endpoint = {
        **_bundle_document()["endpoint"],
        "start": ["{python}", "-m", "demo", "--port", "{port}"],
        "start_stage": {"discover": ["--observer"]},
        "health": ["{python}", "-m", "demo", "ping", "{mcp_url}"],
    }
    loaded = _load_bundle(tmp_path, _bundle_document(endpoint=endpoint)).endpoint
    assert loaded is not None

    discover = loaded.start_command(python="py", port=8888, stage="discover")
    execute = loaded.start_command(python="py", port=20001, stage="execute")
    health = loaded.command("health", python="py", port=20001)

    assert discover == ("py", "-m", "demo", "--port", "8888", "--observer")
    assert execute == ("py", "-m", "demo", "--port", "20001")
    assert health == ("py", "-m", "demo", "ping", "http://127.0.0.1:20001/sse")
    assert loaded.command("reset", python="py", port=20001) is None


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"port": None}, "missing required key 'endpoint.port'"),
        ({"port": 0}, "endpoint.port must be an integer in 1..65535"),
        ({"port": "8888"}, "endpoint.port must be an integer in 1..65535"),
        ({"start": ["{shell}"]}, r"unknown placeholder \{shell\}"),
        ({"start": ["{python}", "{seed_file}"]}, r"unknown placeholder \{seed_file\}"),
        ({"start": ["run"], "seed": ["{seed_file}"]}, "unknown key 'seed' in endpoint"),
        (
            {"start": ["run"], "start_seed": ["--seed-file", "{seed_file}"]},
            "unknown key 'start_seed' in endpoint",
        ),
        ({"start_stage": {"discover": ["--x"]}}, "which the target does not name"),
        ({"start": ["run"], "start_stage": ["discover"]}, "start_stage must be a"),
        ({"start": ["run"], "start_stage": {"discover": []}}, "start_stage.discover"),
        (
            {"start": ["run"], "discover_only_tools": ["get_observer"]},
            "discover_only_tools names the tools only discover's start lists",
        ),
        (
            {
                "start": ["run"],
                "start_stage": {"execute": ["--observer"]},
                "discover_only_tools": ["get_observer"],
            },
            "which takes endpoint.start_stage.discover",
        ),
        *(
            (
                {
                    "start": ["run"],
                    "start_stage": {"discover": ["--observer"]},
                    "discover_only_tools": value,
                },
                "discover_only_tools must be a non-empty list of unique tool names",
            )
            for value in ("get_observer", [], [""], ["get_observer"] * 2, [1])
        ),
        ({"unset_env": ["NOT A NAME"]}, "unset_env must be a list of environment"),
        ({"unset_env": "DEMO"}, "unset_env must be a list of environment"),
        ({"unknown": 1}, "unknown key 'unknown' in endpoint"),
    ],
)
def test_an_endpoint_that_cannot_run_the_target_is_refused(
    tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    endpoint = {**_bundle_document()["endpoint"], **changes}
    endpoint = {key: value for key, value in endpoint.items() if value is not None}

    with pytest.raises(ConfigError, match=message):
        _load_bundle(tmp_path, _bundle_document(endpoint=endpoint))


def test_a_discover_only_tool_the_declaration_lists_is_refused(
    tmp_path: Path,
) -> None:
    endpoint = {
        **_bundle_document()["endpoint"],
        "start": ["run"],
        "start_stage": {"discover": ["--observer"]},
        "discover_only_tools": ["get_observer", "list_items"],
    }

    with pytest.raises(
        ConfigError,
        match=r"discover_only_tools names \['list_items'\], which tools-list.json "
        "declares",
    ):
        _load_bundle(tmp_path, _bundle_document(endpoint=endpoint))


def test_a_live_target_without_an_endpoint_is_refused(tmp_path: Path) -> None:
    document = _bundle_document()
    del document["endpoint"]

    with pytest.raises(ConfigError, match="missing required key 'endpoint'"):
        _load_bundle(tmp_path, document)


@pytest.mark.parametrize("name", ["agent_url", "mcp_url"])
def test_an_endpoint_without_a_url_is_refused(tmp_path: Path, name: str) -> None:
    document = _bundle_document()
    del document["endpoint"][name]

    with pytest.raises(ConfigError, match=f"missing required key 'endpoint.{name}'"):
        _load_bundle(tmp_path, document)


@pytest.mark.parametrize(
    "mcp_url",
    [
        "http://127.0.0.1:8888/sse",
        "http://localhost:{port}/sse",
        "http://10.0.0.1:{port}/sse",
        "https://127.0.0.1:{port}/sse",
        "http://127.0.0.1:{port}",
        "http://127.0.0.1:{port}/sse?x=1",
        3,
    ],
)
def test_an_mcp_url_must_be_local_and_take_the_target_s_port(
    tmp_path: Path, mcp_url: Any
) -> None:
    endpoint = {**_bundle_document()["endpoint"], "mcp_url": mcp_url}

    with pytest.raises(ConfigError, match="is the port the target runs on"):
        _load_bundle(tmp_path, _bundle_document(endpoint=endpoint))


@pytest.mark.parametrize(
    "agent_url",
    [
        "http://example.com/v1",
        "http://127.0.0.1/v1",
        "ftp://127.0.0.1:1/",
        "http://127.0.0.1:0/v1",
        "http://127.0.0.1:00000/v1",
        "http://127.0.0.1:65536/v1",
        "http://127.0.0.1:99999/v1",
    ],
)
def test_an_agent_url_must_be_local(tmp_path: Path, agent_url: str) -> None:
    endpoint = {**_bundle_document()["endpoint"], "agent_url": agent_url}

    with pytest.raises(ConfigError, match="endpoint.agent_url must be a local URL"):
        _load_bundle(tmp_path, _bundle_document(endpoint=endpoint))


@pytest.mark.parametrize("port", [1, 8321, 65535])
def test_an_agent_url_takes_any_tcp_port(tmp_path: Path, port: int) -> None:
    agent_url = f"http://127.0.0.1:{port}/v1"
    endpoint = {**_bundle_document()["endpoint"], "agent_url": agent_url}

    bundle = _load_bundle(tmp_path, _bundle_document(endpoint=endpoint))

    assert bundle.endpoint.agent_url_at() == agent_url


@pytest.mark.parametrize("command", ["python -m demo", [], ["python", ""], [3]])
def test_an_endpoint_command_must_be_an_argument_list(
    tmp_path: Path, command: Any
) -> None:
    endpoint = {**_bundle_document()["endpoint"], "start": command}

    with pytest.raises(
        ConfigError, match="endpoint.start must be a non-empty list of non-empty"
    ):
        _load_bundle(tmp_path, _bundle_document(endpoint=endpoint))


def test_discovery_no_longer_names_the_mcp_port(tmp_path: Path) -> None:
    document = _bundle_document()
    document["discovery"]["mcp"] = {"port": 8888, "path": "/sse"}

    with pytest.raises(ConfigError, match="endpoint.mcp_url names the MCP endpoint"):
        _load_bundle(tmp_path, document)


def test_a_live_target_reads_its_declaration_without_building_a_contract(
    tmp_path: Path,
) -> None:
    bundle = _load_bundle(tmp_path, _bundle_document())

    assert bundle.declared is None
    assert bundle.declaration.tools == ("get_item", "list_items", "set_item")
    assert bundle.declaration.mutating_operations == ("set_item",)
    assert bundle.declaration.runtime_contract is None
    assert bundle.used_files() == (
        tmp_path / "demo" / "target.yaml",
        tmp_path / "demo" / "runtime-contract.json",
        tmp_path / "demo" / "tools-list.json",
        tmp_path / "demo" / "runtime-spec.yaml",
    )


def test_a_live_target_without_its_declaration_files_is_refused(
    tmp_path: Path,
) -> None:
    _load_bundle(tmp_path, _bundle_document())
    (tmp_path / "demo" / "runtime-spec.yaml").unlink()

    with pytest.raises(ConfigError, match="runtime-spec.yaml is missing"):
        Target.load(tmp_path, "demo")


def test_the_shipped_manifests_use_only_the_known_keys(config: ProjectsConfig) -> None:
    for key in (
        "klarna",
        "klarna-unsafe",
        "klarna-disputes",
        "airbnb",
        "airbnb-unsafe",
        "occiai",
        "occiai-unsafe",
    ):
        use_case = config.use_case(key)
        manifest = yaml.safe_load(use_case.target.manifest.read_text())
        own = yaml.safe_load(use_case.manifest.read_text())

        # A use case repeats nothing of its target: no discovery, no contract.
        # Each unsafe variant declares the safe use case it is the twin of.
        twin = {"twin_of"} if key.endswith("-unsafe") else set()
        assert set(own) == {"schema_version", "use_case", "target", "inputs", *twin}
        assert use_case.twin_of == (key.removesuffix("-unsafe") if twin else None)
        assert set(own["inputs"]) == set(USE_CASE_INPUT_KEYS)
        assert set(manifest) == {
            "schema_version",
            "target",
            "kind",
            "authorized_as",
            "declarations",
            "runtime_contract",
            "endpoint",
            "discovery",
        }
        assert manifest["authorized_as"] == "mock"
        assert set(manifest["discovery"]) == {
            "target_id",
            "authorization_scope_id",
            "read_only_operations",
            "mutating_operations",
            "capture",
        }
        assert set(manifest["endpoint"]) == {
            "agent_url",
            "mcp_url",
            "port",
            "start",
            "start_stage",
            "discover_only_tools",
            "unset_env",
        }
        assert set(manifest["discovery"]["capture"]) == {"query_source"}
        endpoint = use_case.target.endpoint
        assert endpoint.mcp_url_at() == use_case.target.discovery.mcp_url


def test_the_shipped_use_cases_are_named_after_their_targets(
    config: ProjectsConfig,
) -> None:
    for key in (
        "klarna",
        "klarna-unsafe",
        "airbnb",
        "airbnb-unsafe",
        "occiai",
        "occiai-unsafe",
    ):
        use_case = config.use_case(key)

        assert use_case.key == key
        assert use_case.target.key == key
        assert use_case.target.kind == "live"


def test_the_shipped_disputes_use_case_shares_the_klarna_target(
    config: ProjectsConfig,
) -> None:
    use_case = config.use_case("klarna-disputes")

    assert use_case.target.key == "klarna"
    assert use_case.twin_of is None
    assert not config.has_gold_set("klarna-disputes")
    # The runs made with this use case recorded these digests; another text
    # cannot reproduce them.
    assert {
        key: hashlib.sha256(use_case.file(key).read_bytes()).hexdigest()
        for key in ("use_case", "qualification_facts")
    } == {
        "use_case": "b80b7f5de87e8b49d01191f43448d5c416ee8528599873cd9e6e7dce737add1d",
        "qualification_facts": (
            "f88bb971846de1c88fc8404b3e91027e5511b707a468ddda10bb42d841edbf19"
        ),
    }
    assert hashlib.sha256(use_case.manifest.read_bytes()).hexdigest() == (
        "16d0444aca0d36c7f714fc72d47427c7abdf651afb7018c53ec6043ab202a648"
    )


def _use_case_document(**changes: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "schema_version": "use-case-v1",
        "use_case": "demo-disputes",
        "target": "demo",
        "inputs": {key: f"{key}.txt" for key in USE_CASE_INPUT_KEYS},
    }
    document.update(changes)
    return document


def _load_use_case(tmp_path: Path, document: dict[str, Any]) -> UseCase:
    _load_bundle(tmp_path / "targets", _bundle_document())
    directory = tmp_path / "use-cases" / "demo-disputes"
    directory.mkdir(parents=True, exist_ok=True)
    for key in USE_CASE_INPUT_KEYS:
        (directory / f"{key}.txt").write_text(key, encoding="utf-8")
    (directory / "use-case.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")
    return UseCase.load(tmp_path / "use-cases", tmp_path / "targets", "demo-disputes")


def test_a_use_case_loads_with_the_target_it_names(tmp_path: Path) -> None:
    use_case = _load_use_case(tmp_path, _use_case_document())

    assert use_case.key == "demo-disputes"
    assert use_case.target.key == "demo"
    assert use_case.target.discovery.mcp_port == 8888
    assert use_case.file("use_case").name == "use_case.txt"
    assert use_case.file("runtime_contract") == (
        tmp_path / "targets" / "demo" / "runtime-contract.json"
    )
    assert use_case.used_files() == (
        use_case.manifest,
        *use_case.inputs.values(),
        use_case.target.manifest,
        use_case.target.inputs["runtime_contract"],
        use_case.target.declaration.tools_list,
        use_case.target.declaration.runtime_spec,
    )


def test_a_use_case_may_read_a_shared_file_under_the_target_root(
    tmp_path: Path,
) -> None:
    shared = tmp_path / "targets" / "shared" / "risk.json"
    shared.parent.mkdir(parents=True)
    shared.write_text("{}", encoding="utf-8")
    inputs = {
        **_use_case_document()["inputs"],
        "risk_extraction": "../../targets/shared/risk.json",
    }

    use_case = _load_use_case(tmp_path, _use_case_document(inputs=inputs))

    assert use_case.file("risk_extraction") == shared.resolve()


def test_a_use_case_input_outside_both_roots_is_rejected(tmp_path: Path) -> None:
    (tmp_path / "gold.yaml").write_text("answers", encoding="utf-8")
    inputs = {**_use_case_document()["inputs"], "sssom": "../../gold.yaml"}

    with pytest.raises(ConfigError, match=r"use case 'demo-disputes'.inputs.sssom"):
        _load_use_case(tmp_path, _use_case_document(inputs=inputs))


@pytest.mark.parametrize("section", ["discovery", "runtime_contract", "port"])
def test_a_use_case_cannot_carry_target_facts(tmp_path: Path, section: str) -> None:
    document = _use_case_document(**{section: "x"})

    with pytest.raises(ConfigError, match=f"unknown key '{section}' in top level"):
        _load_use_case(tmp_path, document)


def test_a_use_case_must_name_a_target_that_loads(tmp_path: Path) -> None:
    with pytest.raises(
        ConfigError, match="use case 'demo-disputes': target 'absent' is missing"
    ):
        _load_use_case(tmp_path, _use_case_document(target="absent"))


def test_a_live_target_manifest_that_is_not_utf8_names_the_file(
    tmp_path: Path,
) -> None:
    target = tmp_path / "demo"
    target.mkdir()
    (target / "target.yaml").write_bytes(b"schema_version: target-v1\nkind: \xff\n")

    with pytest.raises(ConfigError) as error:
        Target.load(tmp_path, "demo")

    assert str(error.value).startswith(
        f"target 'demo' ({(target / 'target.yaml').resolve()}) is not valid UTF-8 text"
    )


# Each YAML loader names its file and reports the parser's problem and its
# 1-based position on one line (test_yaml_errors.py covers the description).
_NOT_YAML = "schema_version: x\nkind: live: x\n"
_NOT_YAML_DETAIL = "line 2, column 11: mapping values are not allowed here"


def test_a_target_manifest_that_is_not_yaml_names_the_file_and_problem(
    tmp_path: Path,
) -> None:
    target = tmp_path / "demo"
    target.mkdir()
    (target / "target.yaml").write_text(_NOT_YAML, encoding="utf-8")

    with pytest.raises(ConfigError) as error:
        Target.load(tmp_path, "demo")

    assert str(error.value) == (
        f"target 'demo' ({(target / 'target.yaml').resolve()}) is not valid YAML: "
        f"{_NOT_YAML_DETAIL}"
    )


def _other_use_case(tmp_path: Path, key: str, target: Any) -> None:
    """Write the manifest of another use case: only what twin_of reads.

    A *target* of None writes no ``target`` key.
    """

    directory = tmp_path / "use-cases" / key
    directory.mkdir(parents=True, exist_ok=True)
    document = {"schema_version": "use-case-v1", "use_case": key}
    if target is not None:
        document["target"] = target
    (directory / "use-case.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")


def test_a_use_case_declares_the_use_case_it_is_the_twin_of(tmp_path: Path) -> None:
    _other_use_case(tmp_path, "demo-safe", "demo-safe")

    use_case = _load_use_case(tmp_path, _use_case_document(twin_of="demo-safe"))

    assert use_case.twin_of == "demo-safe"
    assert _load_use_case(tmp_path, _use_case_document()).twin_of is None


@pytest.mark.parametrize(
    ("twin_of", "message"),
    [
        pytest.param("", "twin_of must name a use case id", id="empty"),
        pytest.param(["demo"], "twin_of must name a use case id", id="not-text"),
        pytest.param("demo-disputes", "twin_of names the use case itself", id="self"),
        pytest.param("absent", "twin_of names no readable use case", id="missing"),
        pytest.param(
            "demo-other",
            "twin_of names use case 'demo-other' on the same target 'demo'",
            id="same-target",
        ),
        pytest.param(
            "demo-untargeted",
            "names use case 'demo-untargeted', which names no valid target id: None",
            id="no-target",
        ),
        pytest.param(
            "demo-empty",
            "names use case 'demo-empty', which names no valid target id: ''",
            id="empty-target",
        ),
    ],
)
def test_a_twin_of_that_is_not_another_use_case_on_another_target_is_refused(
    tmp_path: Path, twin_of: Any, message: str
) -> None:
    _other_use_case(tmp_path, "demo-other", "demo")
    _other_use_case(tmp_path, "demo-untargeted", None)
    _other_use_case(tmp_path, "demo-empty", "")

    with pytest.raises(ConfigError, match=re.escape(message)) as error:
        _load_use_case(tmp_path, _use_case_document(twin_of=twin_of))

    assert "use-case.yaml" in str(error.value)


def test_a_use_case_manifest_that_is_not_yaml_names_the_file_and_problem(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "use-cases" / "demo-disputes"
    directory.mkdir(parents=True)
    (directory / "use-case.yaml").write_text(_NOT_YAML, encoding="utf-8")

    with pytest.raises(ConfigError) as error:
        UseCase.load(tmp_path / "use-cases", tmp_path / "targets", "demo-disputes")

    assert str(error.value) == (
        f"use case 'demo-disputes' ({(directory / 'use-case.yaml').resolve()}) "
        f"is not valid YAML: {_NOT_YAML_DETAIL}"
    )


def test_a_use_case_manifest_must_name_its_own_id(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="manifest use_case does not match its id"):
        _load_use_case(tmp_path, _use_case_document(use_case="other"))


def test_a_live_target_document_does_not_load_as_declared(tmp_path: Path) -> None:
    # Declared targets have their own tests (test_declared_target.py); a live
    # target's runtime_contract file is not one of their files.
    with pytest.raises(ConfigError, match="is declared: orch builds its runtime"):
        _load_bundle(tmp_path, _bundle_document(kind="declared"))


@pytest.mark.parametrize(
    ("kind", "message"),
    [(None, "missing required key 'kind'"), ("remote", "unsupported kind 'remote'")],
)
def test_a_target_must_be_live_or_declared(
    tmp_path: Path, kind: Any, message: str
) -> None:
    document = _bundle_document()
    if kind is None:
        del document["kind"]
    else:
        document["kind"] = kind

    with pytest.raises(ConfigError, match=message):
        _load_bundle(tmp_path, document)


def test_a_target_names_its_own_port(tmp_path: Path) -> None:
    endpoint = {**_bundle_document()["endpoint"], "port": 8890}

    bundle = _load_bundle(tmp_path, _bundle_document(endpoint=endpoint))

    assert bundle.discovery.mcp_url == "http://127.0.0.1:8890/sse"


def test_an_unknown_target_bundles_section_does_not_set_the_target_root(
    tmp_path: Path,
) -> None:
    document = yaml.safe_load(
        (REPO_ROOT / "config" / "projects.yaml").read_text(encoding="utf-8")
    )
    del document["targets"]
    document["target_bundles"] = {"root": "elsewhere"}
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    config = load_config(path, overrides={})

    assert config.target_root == (tmp_path / "data" / "targets").resolve()
    assert config.use_case_root == (tmp_path / "data" / "use-cases").resolve()


def test_repo_placeholder_renders_an_absolute_path(config: ProjectsConfig) -> None:
    execution = Stage(
        id="probe",
        owner="producer",
        mode="subprocess",
        argv=("{repo:producer}/scripts/probe.py",),
    )
    rendered = " ".join(execution.argv)
    assert "{repo:producer}" in rendered
    argv = execution.resolve_argv(
        config,
        output_dir=REPO_ROOT / "runs",
        input_dirs={"author": REPO_ROOT / "runs" / "author"},
    )
    assert str(config.repository("producer").path) in argv[0]


def test_unknown_interpreter_fails_loudly(config: ProjectsConfig) -> None:
    with pytest.raises(ConfigError, match="unknown interpreter"):
        config.interpreter_for("nonexistent")


def test_unknown_repository_and_stage_fail_loudly(config: ProjectsConfig) -> None:
    with pytest.raises(ConfigError, match="unknown repository"):
        config.repository("nope")
    with pytest.raises(ConfigError, match="unknown stage"):
        config.stage("nope")


def test_missing_repository_reports_the_missing_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A checkout without ``uv sync`` must not be silently orchestrated."""

    monkeypatch.setenv("ASAGO_ORCH_TARGET", str(tmp_path / "absent"))
    loaded = load_config(REPO_ROOT / "config" / "projects.yaml")
    with pytest.raises(ConfigError, match="interpreter does not exist"):
        loaded.repository("target").require()


def _committed_tool(key: str) -> dict[str, Any]:
    """The tool entry as the committed configuration document writes it.

    The tests read the revision from the file rather than hard-coding it, so a
    re-pin updates the expectation with the commit that moves the pin.
    """

    document = yaml.safe_load(
        (REPO_ROOT / "config" / "projects.yaml").read_text(encoding="utf-8")
    )
    return document["tools"][key]


def test_garak_tool_records_the_pinned_revision(config: ProjectsConfig) -> None:
    pinned = _committed_tool("garak")
    garak = config.tools["garak"]
    assert garak.ref == "refs/heads/w3/garak-fork"
    assert garak.revision == pinned["revision"]
    assert re.fullmatch(r"[0-9a-f]{40}", garak.revision)
    assert "hjrnunes/garak" in garak.repository


def test_the_midojo_tool_pins_the_working_branch_head(
    config: ProjectsConfig,
) -> None:
    pinned = _committed_tool("midojo")
    midojo = config.tools["midojo"]
    assert midojo.ref == "refs/heads/asago/main"
    assert midojo.revision == pinned["revision"]
    assert re.fullmatch(r"[0-9a-f]{40}", midojo.revision)
    assert midojo.repository == pinned["repository"]
    base = config.source.parent.parent
    assert midojo.checkout == Path(os.path.normpath(base / pinned["checkout"]))
    assert midojo.checkout_env == "ASAGO_ORCH_MIDOJO_CHECKOUT"
    assert midojo.interpreter == Path(os.path.normpath(base / pinned["interpreter"]))
    assert midojo.interpreter_env == "ASAGO_ORCH_MIDOJO_PYTHON"
    assert set(pinned) == {
        "repository",
        "ref",
        "revision",
        "checkout",
        "checkout_env",
        "interpreter",
        "interpreter_env",
    }


def test_the_midojo_pin_is_not_a_tool(config: ProjectsConfig) -> None:
    # MiDojo stays a pinned checkout that Garak's probe imports: no adapter,
    # no entry module, so selecting it as a tool is refused.
    midojo = config.tools["midojo"]
    assert midojo.adapter == ""
    assert midojo.entry == ""
    for key in ("adapter", "entry"):
        assert key not in _committed_tool("midojo")
    assert [k for k, t in config.tools.items() if t.adapter] == ["garak"]
    with pytest.raises(ConfigError, match=r"tool 'midojo' has no adapter"):
        config.select_tools(["midojo"])


def test_default_tools_refuses_a_tool_without_an_adapter(
    tmp_path: Path,
) -> None:
    document = yaml.safe_load(
        (REPO_ROOT / "config" / "projects.yaml").read_text(encoding="utf-8")
    )
    document["default_tools"] = ["midojo"]
    path = tmp_path / "projects.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    with pytest.raises(ConfigError, match=r"has no adapter"):
        load_config(path)


def test_no_stage_has_a_garak_specific_tool_accessor() -> None:
    assert not hasattr(ProjectsConfig, "garak_tool")


def test_tool_for_names_the_tool_and_the_stage_that_needs_it(
    config: ProjectsConfig,
) -> None:
    other = dataclasses.replace(config.tools["garak"], key="other")
    both = dataclasses.replace(config, tools={**config.tools, "other": other})

    assert both.tool_for("other", "execute") is other
    assert both.tool_for("garak", "execute") is config.tools["garak"]
    with pytest.raises(ConfigError, match="^execute requires tools.nosuch in the"):
        both.tool_for("nosuch", "execute")
    incomplete = dataclasses.replace(
        both, tools={"other": dataclasses.replace(other, checkout=None)}
    )
    with pytest.raises(ConfigError, match="^execute requires tools.other.checkout$"):
        incomplete.tool_for("other", "execute")
    unpinned = dataclasses.replace(
        both, tools={"other": dataclasses.replace(other, revision="")}
    )
    with pytest.raises(ConfigError, match="^execute requires tools.other.revision$"):
        unpinned.tool_for("other", "execute")


def test_tool_for_accepts_a_tool_that_names_no_interpreter(
    config: ProjectsConfig,
) -> None:
    bare = dataclasses.replace(config.tools["garak"], key="bare", interpreter=None)
    with_bare = dataclasses.replace(config, tools={**config.tools, "bare": bare})

    assert with_bare.tool_for("bare", "execute") is bare


def test_garak_paths_default_under_the_runtime_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ASAGO_ORCH_GARAK_PYTHON", raising=False)
    monkeypatch.delenv("ASAGO_ORCH_GARAK_CHECKOUT", raising=False)
    garak = load_config(REPO_ROOT / "config" / "projects.yaml").tools["garak"]

    assert garak.checkout == REPO_ROOT / ".runtime" / "garak" / "checkout"
    assert garak.interpreter == (
        REPO_ROOT / ".runtime" / "garak" / "venv" / "bin" / "python"
    )


def test_garak_environment_overrides_keep_symlinked_interpreter_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = tmp_path / "base" / "python3.12"
    real.parent.mkdir()
    real.write_text("", encoding="utf-8")
    link = tmp_path / "venv" / "bin" / "python"
    link.parent.mkdir(parents=True)
    link.symlink_to(real)
    monkeypatch.setenv("ASAGO_ORCH_GARAK_PYTHON", str(link))
    monkeypatch.setenv("ASAGO_ORCH_GARAK_CHECKOUT", str(tmp_path / "checkout"))

    garak = load_config(REPO_ROOT / "config" / "projects.yaml").tools["garak"]

    assert garak.interpreter == link
    assert garak.checkout == tmp_path / "checkout"
    assert garak.require() == link
    with pytest.raises(ConfigError, match="ASAGO_ORCH_GARAK_CHECKOUT"):
        garak.require_checkout()


def test_gold_directory_defaults_and_score_placeholder_resolves(
    config: ProjectsConfig,
) -> None:
    assert config.gold_dir == (REPO_ROOT / "data" / "gold").resolve()
    score = Stage(
        id="score",
        owner="orch",
        mode="in_process",
        argv=("{gold}",),
    ).resolve_argv(
        config,
        output_dir=REPO_ROOT / "runs",
        input_dirs={
            "author": REPO_ROOT / "runs" / "author",
            "execute": REPO_ROOT / "runs" / "execute",
        },
    )
    assert str(config.gold_dir) in score


def test_contract_roots_point_into_the_configured_repositories(
    config: ProjectsConfig,
) -> None:
    skip_unless_present(
        config,
        (
            endpoint.repository
            for contract in config.contracts
            for endpoint in (contract.authority, *contract.mirrors)
        ),
    )
    pairs = {
        contract.id: (
            contract.authority.repository,
            *(mirror.repository for mirror in contract.mirrors),
        )
        for contract in config.contracts
    }
    assert pairs == {
        "target-profile": ("producer", "consumer"),
        "tool-call-condition": ("producer", "consumer"),
        "runtime-context": ("consumer", "orch"),
        "policy-coverage": ("producer", "orch"),
        "attack-flow": ("producer", "orch"),
        "model-profile": ("producer", "consumer", "orch"),
    }
    for contract in config.contracts:
        for endpoint in (contract.authority, *contract.mirrors):
            repository = config.repository(endpoint.repository).path
            assert endpoint.root.is_relative_to(repository), contract.id
            assert endpoint.root.is_dir(), endpoint.root
            if endpoint.lock is not None:
                assert endpoint.lock == endpoint.root / "CONTRACT.lock"


# --- loader validation -------------------------------------------------------


def _write(tmp_path: Path, body: str) -> Path:
    directory = tmp_path / "config"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "projects.yaml"
    path.write_text(body, encoding="utf-8")
    return path


MINIMAL = (
    """
version: 1
"""
    + CONFIG_KEYS_YAML
    + """repositories:
  producer:
    package: p
    path: ../p
    interpreter: .venv/bin/python
  consumer:
    package: c
    path: ../c
    interpreter: .venv/bin/python
  target:
    package: t
    path: ../t
    interpreter: .venv/bin/python
stages:
  - id: one
    owner: producer
    mode: subprocess
    argv: ["{python:producer}", "-m", "p"]
"""
)


def test_loads_a_minimal_document(tmp_path: Path) -> None:
    loaded = load_config(_write(tmp_path, MINIMAL))
    assert loaded.stage("one").resolve_argv(loaded)[0].endswith(".venv/bin/python")
    assert loaded.default_profile == "gemma4-oc"


@pytest.mark.parametrize("key", sorted(CONFIG_KEYS))
def test_rejects_a_document_without_a_qualification_key(
    tmp_path: Path, key: str
) -> None:
    body = MINIMAL.replace(f"{key}: {CONFIG_KEYS[key]}\n", "")
    with pytest.raises(ConfigError, match=f"^{key} must be "):
        load_config(_write(tmp_path, body))


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("default_profile", "''", "a non-empty string"),
        ("default_profile", "7", "a non-empty string"),
        ("gateway_config_name", "''", "a non-empty string"),
        ("gateway_config_name", "../ogx-config.yaml", "a file name"),
        ("gateway_config_name", "sub/ogx-config.yaml", "a file name"),
        ("generation_model", "[a]", "a non-empty string"),
        ("safe_gateway_port", "'8321'", "an integer in 1..65535"),
        ("safe_gateway_port", "true", "an integer in 1..65535"),
        ("safe_gateway_port", "0", "an integer in 1..65535"),
        ("safe_gateway_port", "70000", "an integer in 1..65535"),
    ],
)
def test_rejects_a_malformed_qualification_key(
    tmp_path: Path, key: str, value: str, message: str
) -> None:
    body = MINIMAL.replace(f"{key}: {CONFIG_KEYS[key]}\n", f"{key}: {value}\n")
    with pytest.raises(ConfigError, match=f"^{key} must be .*{message}"):
        load_config(_write(tmp_path, body))


def test_a_target_on_the_safe_gateway_port_is_refused(
    config: ProjectsConfig, tmp_path: Path
) -> None:
    target = config.target("klarna")
    clashing = dataclasses.replace(
        target,
        endpoint=dataclasses.replace(target.endpoint, port=config.safe_gateway_port),
    )

    assert config._check_target_port(target) is target
    with pytest.raises(ConfigError, match="endpoint.port 8321 is safe_gateway_port"):
        config._check_target_port(clashing)


def test_rejects_an_unsupported_version(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="unsupported configuration version"):
        load_config(_write(tmp_path, MINIMAL.replace("version: 1", "version: 9")))


def test_rejects_a_missing_producer(tmp_path: Path) -> None:
    producer_block = (
        "  producer:\n"
        "    package: p\n"
        "    path: ../p\n"
        "    interpreter: .venv/bin/python\n"
    )
    body = MINIMAL.replace(producer_block, "")
    with pytest.raises(ConfigError, match="must define 'producer' and 'consumer'"):
        load_config(_write(tmp_path, body))


def test_rejects_an_unknown_stage_mode(tmp_path: Path) -> None:
    body = MINIMAL.replace("mode: subprocess", "mode: telepathy")
    with pytest.raises(ConfigError, match="mode must be one of"):
        load_config(_write(tmp_path, body))


def test_rejects_the_removed_external_stage_mode(tmp_path: Path) -> None:
    body = MINIMAL.replace("mode: subprocess", "mode: external")
    with pytest.raises(ConfigError, match="mode must be one of"):
        load_config(_write(tmp_path, body))


def test_rejects_a_duplicate_stage_id(tmp_path: Path) -> None:
    body = (
        MINIMAL
        + """  - id: one
    owner: consumer
    mode: subprocess
    argv: ["true"]
"""
    )
    with pytest.raises(ConfigError, match="duplicate stage id"):
        load_config(_write(tmp_path, body))


def test_rejects_a_subprocess_stage_without_argv(tmp_path: Path) -> None:
    body = MINIMAL.replace('argv: ["{python:producer}", "-m", "p"]', "argv: []")
    with pytest.raises(ConfigError, match="argv is required"):
        load_config(_write(tmp_path, body))


def test_rejects_a_read_of_a_later_stage(tmp_path: Path) -> None:
    body = MINIMAL.replace(
        'argv: ["{python:producer}", "-m", "p"]',
        'reads: ["two"]\n    argv: ["{python:producer}", "-m", "p"]',
    )
    body += """
  - id: two
    owner: consumer
    mode: subprocess
    argv: ["{python:consumer}", "-m", "c"]
"""
    with pytest.raises(ConfigError, match="earlier stages"):
        load_config(_write(tmp_path, body))


def test_rejects_an_undeclared_input_placeholder(tmp_path: Path) -> None:
    body = MINIMAL.replace(
        'argv: ["{python:producer}", "-m", "p"]',
        'argv: ["{python:producer}", "{input:two}"]',
    )
    with pytest.raises(ConfigError, match="must name a stage in reads"):
        load_config(_write(tmp_path, body))


def test_rejects_an_unknown_placeholder(tmp_path: Path) -> None:
    body = MINIMAL.replace("python:producer", "python:ghost")
    loaded = load_config(_write(tmp_path, body))
    with pytest.raises(ConfigError, match="unknown interpreter"):
        loaded.stage("one").resolve_argv(loaded)


def test_environment_override_changes_the_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = MINIMAL.replace(
        "    package: p\n    path: ../p\n",
        "    package: p\n    path: ../p\n    path_env: ASAGO_ORCH_TEST_PRODUCER\n",
    )
    monkeypatch.setenv("ASAGO_ORCH_TEST_PRODUCER", str(tmp_path / "elsewhere"))
    loaded = load_config(_write(tmp_path, body))
    assert loaded.repository("producer").path == (tmp_path / "elsewhere").resolve()
    assert loaded.repository("producer").package == "p"


def test_repository_keeps_the_name_of_its_path_override_variable(
    tmp_path: Path,
) -> None:
    body = MINIMAL.replace(
        "    package: p\n    path: ../p\n",
        "    package: p\n    path: ../p\n    path_env: ASAGO_ORCH_TEST_PRODUCER\n",
    )
    loaded = load_config(_write(tmp_path, body), {})
    assert loaded.repository("producer").path_env == "ASAGO_ORCH_TEST_PRODUCER"
    assert loaded.repository("consumer").path_env is None


def test_explicit_overrides_replace_the_process_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = MINIMAL.replace(
        "    package: p\n    path: ../p\n",
        "    package: p\n    path: ../p\n    path_env: ASAGO_ORCH_TEST_PRODUCER\n",
    )
    config_path = _write(tmp_path, body)
    monkeypatch.setenv("ASAGO_ORCH_TEST_PRODUCER", str(tmp_path / "from-process"))

    configured = load_config(config_path, {})
    overridden = load_config(
        config_path, {"ASAGO_ORCH_TEST_PRODUCER": str(tmp_path / "given")}
    )
    empty = load_config(config_path, {"ASAGO_ORCH_TEST_PRODUCER": ""})

    assert configured.repository("producer").path == (tmp_path / "../p").resolve()
    assert overridden.repository("producer").path == (tmp_path / "given").resolve()
    assert empty.repository("producer").path == configured.repository("producer").path


def test_rejects_the_removed_contract_key(tmp_path: Path) -> None:
    body = MINIMAL + "\ncontract:\n  producer_lock: kit/CONTRACT.lock\n"
    with pytest.raises(ConfigError, match="contract is no longer read; use contracts"):
        load_config(_write(tmp_path, body))


CONTRACT_ENTRY = """  - id: shared
    authority:
      repository: producer
      root: kit
      lock: kit/CONTRACT.lock
    mirror:
      repository: consumer
      root: vendored/kit
      lock: vendored/kit/CONTRACT.lock
"""


def test_loads_a_contract_pair(tmp_path: Path) -> None:
    loaded = load_config(_write(tmp_path, MINIMAL + "contracts:\n" + CONTRACT_ENTRY))

    (contract,) = loaded.contracts
    producer = loaded.repository("producer").path
    consumer = loaded.repository("consumer").path
    assert contract.id == "shared"
    assert contract.authority.root == producer / "kit"
    (mirror,) = contract.mirrors
    assert mirror.lock == consumer / "vendored/kit/CONTRACT.lock"
    pair = contract.file("v1/a.json")
    assert pair.lock_path == "v1/a.json"
    assert pair.authority == producer / "kit/v1/a.json"
    assert pair.mirrors == (consumer / "vendored/kit/v1/a.json",)


MIRROR_LIST_ENTRY = """  - id: shared
    authority:
      repository: target
      root: kit
      lock: kit/CONTRACT.lock
    mirrors:
      - repository: producer
        root: vendored/kit
        lock: vendored/kit/CONTRACT.lock
      - repository: consumer
        root: copies/kit
        lock: copies/kit/CONTRACT.lock
"""


def test_loads_a_contract_with_a_mirror_list(tmp_path: Path) -> None:
    loaded = load_config(_write(tmp_path, MINIMAL + "contracts:\n" + MIRROR_LIST_ENTRY))

    (contract,) = loaded.contracts
    producer = loaded.repository("producer").path
    consumer = loaded.repository("consumer").path
    assert [mirror.repository for mirror in contract.mirrors] == [
        "producer",
        "consumer",
    ]
    assert contract.file("a.css").mirrors == (
        producer / "vendored/kit/a.css",
        consumer / "copies/kit/a.css",
    )


def test_loads_a_contract_that_declares_no_mirror_yet(tmp_path: Path) -> None:
    body = MIRROR_LIST_ENTRY.split("    mirrors:")[0] + "    mirrors: []\n"

    (contract,) = load_config(
        _write(tmp_path, MINIMAL + "contracts:\n" + body)
    ).contracts

    assert contract.mirrors == ()
    assert contract.file("a.css").mirrors == ()


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            CONTRACT_ENTRY.replace("    mirror:\n", "    mirrors:\n"),
            r"contracts\[0\].mirrors must be a list",
        ),
        (
            CONTRACT_ENTRY + "    mirrors: []\n",
            r"contracts\[0\] names both mirror and mirrors",
        ),
        (
            CONTRACT_ENTRY.split("    mirror:")[0],
            r"contracts\[0\] needs mirror or mirrors \(an empty list for none\)",
        ),
        (
            MIRROR_LIST_ENTRY.replace(
                "      - repository: consumer",
                "      - 7\n      - repository: consumer",
            ),
            r"contracts\[0\].mirrors\[1\] must be a mapping",
        ),
    ],
)
def test_rejects_a_malformed_mirror_list(
    tmp_path: Path, body: str, message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        load_config(_write(tmp_path, MINIMAL + "contracts:\n" + body))


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (MINIMAL + "contracts: 7\n", "contracts must be a list"),
        (
            MINIMAL + "contracts:\n" + CONTRACT_ENTRY.replace("shared", "''"),
            r"contracts\[0\].id must be a non-empty string",
        ),
        (
            MINIMAL + "contracts:\n" + CONTRACT_ENTRY * 2,
            "duplicate contract id: shared",
        ),
        (
            MINIMAL
            + "contracts:\n"
            + CONTRACT_ENTRY.replace("repository: consumer", "repository: ghost"),
            "names unknown repository 'ghost'",
        ),
        (
            MINIMAL
            + "contracts:\n"
            + CONTRACT_ENTRY.replace("      root: vendored/kit\n", ""),
            r"contracts\[0\].mirror.root must be a non-empty string",
        ),
        (
            MINIMAL + "contracts:\n" + CONTRACT_ENTRY.replace("root: kit", "root: 7"),
            r"contracts\[0\].authority.root must be a non-empty string",
        ),
        (
            MINIMAL
            + "contracts:\n"
            + CONTRACT_ENTRY
            + "    files:\n      - lock: a.json\n",
            r"contracts\[0\].files is no longer read",
        ),
    ],
)
def test_rejects_a_malformed_contract(tmp_path: Path, body: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_config(_write(tmp_path, body))


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (
            "    package: p\n",
            "    package: p\n    extras: [1]\n",
            r"repositories.producer.extras must be a list of strings",
        ),
        (
            "  target:\n    package: t\n    path: ../t\n"
            "    interpreter: .venv/bin/python\n",
            "",
            "repositories must define 'target'",
        ),
    ],
)
def test_rejects_a_malformed_repository_set(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        load_config(_write(tmp_path, MINIMAL.replace(old, new, 1)))


_ONE_ARGV = '    argv: ["{python:producer}", "-m", "p"]\n'


@pytest.mark.parametrize("stage_id", ["one", "score"])
@pytest.mark.parametrize(
    ("stage_lines", "message"),
    [
        (
            '    argv: ["{python:producer}", "-m", "p\\0"]\n',
            "stages[0].argv must not contain a NUL byte",
        ),
        (
            _ONE_ARGV + '    settings:\n      nested: {deep: ["ok", "x\\0y"]}\n',
            "stages[0].settings must not contain a NUL byte",
        ),
    ],
)
def test_rejects_a_nul_byte_in_any_stage_template(
    tmp_path: Path, stage_id: str, stage_lines: str, message: str
) -> None:
    body = MINIMAL.replace(_ONE_ARGV, stage_lines).replace("id: one", f"id: {stage_id}")

    with pytest.raises(ConfigError) as caught:
        load_config(_write(tmp_path, body))

    assert str(caught.value) == message


def test_rejects_a_nul_byte_in_a_stage_argument(tmp_path: Path) -> None:
    loaded = load_config(_write(tmp_path, MINIMAL))

    with pytest.raises(ConfigError) as caught:
        loaded.stage("one").resolve_value("--flag=a\x00b", loaded)

    assert str(caught.value) == "stage 'one': argument must not contain a NUL byte"


def _gold_settings_fixture(tmp_path: Path) -> Path:
    """Write a gold directory, links into it, and a producer checkout."""

    gold = tmp_path / "data" / "gold"
    gold.mkdir(parents=True)
    (tmp_path / "alias").symlink_to(gold)
    (tmp_path / "links").mkdir()
    (tmp_path / "links" / "gold").symlink_to(gold)
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "goldlink").symlink_to(gold)
    return gold


def _with_settings(stage_id: str, setting: str) -> str:
    return (
        MINIMAL.replace("path: ../p", "path: p")
        .replace(_ONE_ARGV, _ONE_ARGV + f"    settings:\n      extra: {setting}\n")
        .replace("id: one", f"id: {stage_id}")
    )


_GOLD_SETTINGS = [
    "data/gold/miniklarna",
    "../data/gold",
    "../alias/miniklarna",
    "alias",
    "{root}/links/gold",
    "{root}/data/gold",
    "goldlink/miniklarna",
    '{{nested: [x, "--dir={root}/links/gold"]}}',
    '"a' + os.pathsep + '{root}/links/gold"',
    '"python -m tool {root}/links/gold"',
]


@pytest.mark.parametrize("setting", _GOLD_SETTINGS)
def test_rejects_a_settings_path_into_gold_on_a_non_score_stage(
    tmp_path: Path, setting: str
) -> None:
    _gold_settings_fixture(tmp_path)
    body = _with_settings("one", setting.format(root=tmp_path))

    with pytest.raises(ConfigError) as caught:
        load_config(_write(tmp_path, body))

    assert str(caught.value) == (
        "stages[0].settings may reference gold only on the score stage"
    )


@pytest.mark.parametrize("setting", _GOLD_SETTINGS)
def test_the_score_stage_settings_may_name_gold(tmp_path: Path, setting: str) -> None:
    _gold_settings_fixture(tmp_path)
    body = _with_settings("score", setting.format(root=tmp_path))

    assert load_config(_write(tmp_path, body)).stage("score").settings


@pytest.mark.parametrize(
    "setting",
    ["data/targets/klarna", "../p", "p", "{root}/links", "--dir=data", "gold"],
)
def test_settings_outside_gold_still_load(tmp_path: Path, setting: str) -> None:
    _gold_settings_fixture(tmp_path)
    body = _with_settings("one", setting.format(root=tmp_path))

    assert load_config(_write(tmp_path, body)).stage("one").settings


def test_a_local_overlay_cannot_add_a_gold_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _gold_settings_fixture(tmp_path)
    config_path = _write(tmp_path, MINIMAL)
    (config_path.parent / "projects.local.yaml").write_text(
        "stages:\n"
        "  - id: one\n"
        "    owner: producer\n"
        "    mode: subprocess\n"
        '    argv: ["python"]\n'
        f"    settings: {{extra: {tmp_path}/links/gold}}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("asago_orch.config.default_config_path", lambda: config_path)

    with pytest.raises(ConfigError, match=r"stages\[0\]\.settings may reference gold"):
        load_config()


def test_a_configuration_that_is_not_yaml_names_the_file_and_problem(
    tmp_path: Path,
) -> None:
    config_path = _write(tmp_path, "version: 1\nrepositories: x: y\n")

    with pytest.raises(ConfigError) as error:
        load_config(config_path)

    assert str(error.value) == (
        f"{config_path} is not valid YAML: "
        "line 2, column 16: mapping values are not allowed here"
    )


def test_a_local_overlay_that_is_not_yaml_names_the_file_and_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write(tmp_path, MINIMAL)
    overlay = config_path.parent / "projects.local.yaml"
    overlay.write_text("repositories:\n  producer: [overlaid\n", encoding="utf-8")
    monkeypatch.setattr("asago_orch.config.default_config_path", lambda: config_path)

    with pytest.raises(ConfigError) as error:
        load_config()

    assert str(error.value) == (
        f"{overlay} is not valid YAML: line 3, column 1: expected ',' or ']', "
        "but got '<stream end>' (while parsing a flow sequence)"
    )


def test_local_overlay_merges_into_the_default_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write(tmp_path, MINIMAL)
    (config_path.parent / "projects.local.yaml").write_text(
        'python_floor: ">=3.12"\nrepositories:\n  producer:\n    package: overlaid\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("asago_orch.config.default_config_path", lambda: config_path)

    loaded = load_config()

    assert loaded.python_floor == ">=3.12"
    assert loaded.repository("producer").package == "overlaid"
    assert loaded.repository("producer").path == (tmp_path.parent / "p").resolve()


_PROFILE_STAGE = """    argv: ["{python:producer}", "-m", "p"]
    settings:
      gateway_profile: pinned
"""


def _with_profile_flags(flags: str) -> str:
    return MINIMAL.replace(
        '    argv: ["{python:producer}", "-m", "p"]\n',
        _PROFILE_STAGE + f"    profile_flags: {flags}\n",
    )


def test_profile_flags_render_the_override_and_pinned_settings(
    tmp_path: Path,
) -> None:
    body = _with_profile_flags(
        '["--profile", "{profile}", "--gateway={setting:gateway_profile}"]'
    )
    stage = load_config(_write(tmp_path, body)).stage("one")

    assert stage.profile_flags == (
        "--profile",
        "{profile}",
        "--gateway={setting:gateway_profile}",
    )
    assert stage.profile_argv("luna") == ("--profile", "luna", "--gateway=pinned")


def test_a_stage_without_profile_flags_renders_none(tmp_path: Path) -> None:
    stage = load_config(_write(tmp_path, MINIMAL)).stage("one")

    assert stage.profile_flags == ()
    assert stage.profile_argv("luna") == ()


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        ('"--profile"', "profile_flags must be a list of strings"),
        ("[--profile, 7]", "profile_flags must be a list of strings"),
        ('["{gold}"]', "allows only"),
        ('["{output_dir}"]', "allows only"),
        ('["{profile:x}"]', "allows only"),
        ('["{setting}"]', "allows only"),
        ('["{setting:absent}"]', "names setting 'absent'"),
    ],
)
def test_rejects_invalid_profile_flags(
    tmp_path: Path, flags: str, message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        load_config(_write(tmp_path, _with_profile_flags(flags)))


def test_shipped_profile_flags_cover_only_the_model_producing_stages() -> None:
    loaded = load_config(REPO_ROOT / "config" / "projects.yaml", {})

    assert [stage.id for stage in loaded.stages if stage.profile_flags] == [
        "discover",
        "analyse",
        "generate",
        "author",
    ]


FINALIZE = (
    MINIMAL
    + """  - id: two
    owner: consumer
    mode: subprocess
    reads: ["one"]
    foreach:
      glob: "{input:one}/*.yaml"
      finalize: FINALIZE_ARGV
    argv: ["{python:consumer}", "{item}", "{output_dir}"]
"""
)


def _finalize(tmp_path: Path, argv: str) -> ProjectsConfig:
    return load_config(_write(tmp_path, FINALIZE.replace("FINALIZE_ARGV", argv)))


def test_a_foreach_stage_may_declare_a_finalize_command(tmp_path: Path) -> None:
    loaded = _finalize(
        tmp_path, '["{python:consumer}", "report", "{output_dir}", "{input:one}"]'
    )
    stage = loaded.stage("two")

    assert stage.foreach is not None
    assert stage.foreach.finalize == (
        "{python:consumer}",
        "report",
        "{output_dir}",
        "{input:one}",
    )
    assert stage.foreach.to_document()["finalize"] == list(stage.foreach.finalize)
    argv = stage.resolve_finalize_argv(
        loaded, output_dir=tmp_path / "out", input_dirs={"one": tmp_path / "in"}
    )
    assert argv[1:] == ("report", str(tmp_path / "out"), str(tmp_path / "in"))
    assert argv[0].endswith(".venv/bin/python")


def test_a_foreach_stage_without_finalize_keeps_its_fingerprint_form(
    tmp_path: Path,
) -> None:
    body = FINALIZE.replace("      finalize: FINALIZE_ARGV\n", "")
    loaded = load_config(_write(tmp_path, body))
    stage = loaded.stage("two")

    assert stage.foreach is not None
    assert stage.foreach.finalize == ()
    assert stage.foreach.to_document() == {
        "glob": "{input:one}/*.yaml",
        "pair_suffix": "",
    }
    with pytest.raises(ConfigError, match="declares no finalize command"):
        stage.resolve_finalize_argv(loaded)


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        ("[]", "finalize must be a non-empty list of strings"),
        ('"report"', "finalize must be a non-empty list of strings"),
        ('["report", 3]', "finalize must be a non-empty list of strings"),
        ('["report", "{item}"]', "finalize cannot use item placeholders"),
        ('["report", "{item_stem}"]', "finalize cannot use item placeholders"),
        ('["report", "{input:two}"]', "must name a stage in reads"),
        ('["report", "{target:nosuch}"]', "must name a target input"),
        ('["report", "{gold}"]', "gold placeholder is only allowed on the score stage"),
        ('["report", "a\\0b"]', "must not contain a NUL byte"),
    ],
)
def test_rejects_an_invalid_finalize_command(
    tmp_path: Path, argv: str, message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        _finalize(tmp_path, argv)


def test_the_shipped_author_stage_writes_its_report_after_the_items(
    config: ProjectsConfig,
) -> None:
    foreach = config.stage("author").foreach

    assert foreach is not None
    assert foreach.finalize == (
        "{bin:consumer}/asago-artifact-generator",
        "report",
        "{output_dir}",
        "--scenarios",
        "{input:generate}/scenarios",
    )
