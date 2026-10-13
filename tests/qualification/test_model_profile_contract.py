"""Orch's profile readers run the producer's ``model-profile`` contract.

``contracts/model-profile/model-profile-v1`` is a byte-for-byte copy of the
producer's field table, load cases and request cases. Two readers run them:
``read_profile_settings`` (gateway and judge) and the ``LLMClient`` that
``resolve_llm_client_from_profile`` builds. The producer and the consumer run
the same files against their own readers.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest
import yaml
from openai import RateLimitError
from pydantic import BaseModel

from asago_orch.qualification import model_profiles, model_runtime
from asago_orch.qualification.model_profiles import (
    ProfileFieldError,
    ProfileNotFoundError,
)
from asago_orch.qualification.model_runtime import (
    LLMClient,
    resolve_llm_client_from_profile,
)

ROOT = Path(__file__).resolve().parents[2] / "contracts/model-profile"
KIT = ROOT / "model-profile-v1"
BASE = {
    "base_url": "https://models.example.test/v1",
    "model": "m-1",
    "api_key": "key-1",
}
# The client's attribute for a field whose name differs.
ATTRIBUTE = {"headers": "headers"}


def _read(name: str) -> Any:
    return json.loads((KIT / name).read_text(encoding="utf-8"))


FIELDS: list[dict[str, Any]] = _read("fields.json")["fields"]
LOAD_CASES: list[dict[str, Any]] = _read("load-cases.json")["cases"]
_REQUESTS = _read("request-cases.json")
CALL_DEFAULTS: dict[str, Any] = _REQUESTS["call_defaults"]
REQUEST_CASES: list[dict[str, Any]] = _REQUESTS["cases"]
READERS = ("orch-gateway", "orch-client")


class Reply(BaseModel):
    answer: str = ""


class _Response:
    def __init__(self) -> None:
        message = type("M", (), {"content": '{"answer": "x"}'})()
        self.choices = [type("C", (), {"message": message, "finish_reason": "stop"})()]
        self.usage = type("U", (), {"prompt_tokens": 1, "completion_tokens": 1})()


def _default(row: dict[str, Any], reader: str) -> Any:
    return row["default"].get(reader, row["default"]["*"])


def expected_loaded(profile: dict[str, Any], reader: str) -> dict[str, Any]:
    out = {}
    for row in FIELDS:
        if reader in row["used_by"]:
            value = profile.get(row["name"])
            out[row["name"]] = _default(row, reader) if value is None else value
    return out


def load(
    tmp_path: Path, reader: str, profile: dict[str, Any], *, shape="flat", name="p"
):
    """Return ('loaded', view), ('rejected', error) or ('not_found', None)."""
    document = {"profiles": {"p": profile}} if shape == "nested" else {"p": profile}
    path = tmp_path / "profiles.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    try:
        if reader == "orch-gateway":
            return "loaded", model_profiles.read_profile_settings(path, name)
        with patch.object(model_runtime, "OpenAI"):
            client, _ = resolve_llm_client_from_profile(path, name)
        return "loaded", client
    except ProfileNotFoundError:
        return "not_found", None
    except ProfileFieldError as error:
        return "rejected", error


def loaded_view(reader: str, loaded: Any) -> dict[str, Any]:
    if reader == "orch-gateway":
        return dict(loaded)
    return {
        row["name"]: getattr(loaded, ATTRIBUTE.get(row["name"], row["name"]))
        for row in FIELDS
        if reader in row["used_by"]
    }


def _expect(case: dict[str, Any], reader: str) -> dict[str, Any]:
    return case["expect"].get(reader, case["expect"].get("*"))


def test_lock_pins_every_file_of_the_mirror() -> None:
    lock = json.loads((ROOT / "CONTRACT.lock").read_text(encoding="utf-8"))
    on_disk = {
        path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in ROOT.rglob("*")
        if path.is_file() and path.name != "CONTRACT.lock"
    }
    assert lock["files"] == on_disk
    assert (lock["authority"], lock["contract"], lock["version"]) == (
        "asago-scenario-generator",
        "model-profile",
        "model-profile-v1",
    )


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("case", LOAD_CASES, ids=lambda case: case["id"])
def test_load_case(case: dict[str, Any], reader: str, tmp_path: Path) -> None:
    outcome, result = load(
        tmp_path,
        reader,
        case["profile"],
        shape=case.get("file_shape", "flat"),
        name=case.get("lookup_name", "p"),
    )
    expect = _expect(case, reader)
    if "rejected" in expect:
        assert outcome == "rejected"
        assert result.field == expect["rejected"]
        for value in case["profile"].values():
            if isinstance(value, str) and len(value) > 3:
                assert value not in str(result)
    elif "not_found" in expect:
        assert outcome == "not_found"
    else:
        assert outcome == "loaded"
        assert loaded_view(reader, result) == expected_loaded(case["profile"], reader)


_VALID = [(row["name"], value) for row in FIELDS for value in row["valid"]]
_INVALID = [(row["name"], value) for row in FIELDS for value in row["invalid"]]


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("name,value", _VALID, ids=lambda item: str(item)[:30])
def test_valid_field_value_loads(
    name: str, value: Any, reader: str, tmp_path: Path
) -> None:
    profile = {**BASE, name: value}
    outcome, result = load(tmp_path, reader, profile)
    assert outcome == "loaded"
    assert loaded_view(reader, result) == expected_loaded(profile, reader)


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("name,value", _INVALID, ids=lambda item: str(item)[:30])
def test_invalid_field_value_is_rejected_by_name(
    name: str, value: Any, reader: str, tmp_path: Path
) -> None:
    outcome, result = load(tmp_path, reader, {**BASE, name: value})
    assert outcome == "rejected"
    assert result.field == name
    if isinstance(value, str) and len(value) > 3:
        assert value not in str(result)


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize(
    "name", [row["name"] for row in FIELDS if "orch-gateway" in row["required_by"]]
)
def test_absent_required_field_is_rejected_by_name(
    name: str, reader: str, tmp_path: Path
) -> None:
    profile = {key: value for key, value in BASE.items() if key != name}
    outcome, result = load(tmp_path, reader, profile)
    assert outcome == "rejected"
    assert result.field == name


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize(
    "name,value",
    [
        ("timeout", float("inf")),
        ("temperature", float("nan")),
        ("repetition_penalty", float("inf")),
    ],
    ids=lambda item: str(item),
)
def test_non_finite_number_is_rejected_by_name(
    name: str, value: float, reader: str, tmp_path: Path
) -> None:
    """JSON cannot carry infinity or NaN, so the contract's value lists omit them."""
    outcome, result = load(tmp_path, reader, {**BASE, name: value})
    assert outcome == "rejected"
    assert result.field == name


def normalized(kwargs: dict[str, Any]) -> dict[str, Any]:
    request = {key: value for key, value in kwargs.items() if key != "messages"}
    spec = request.get("response_format")
    if spec is not None:
        shown = {"type": spec["type"]}
        if spec["type"] == "json_schema":
            shown.update(
                name=spec["json_schema"]["name"], strict=spec["json_schema"]["strict"]
            )
        request["response_format"] = shown
    return request


def _rate_limit() -> RateLimitError:
    response = httpx.Response(
        429, request=httpx.Request("POST", "https://models.example.test")
    )
    return RateLimitError("rate limited", response=response, body=None)


def send(client: LLMClient, call: dict[str, Any]):
    outcomes: list[Any] = [_rate_limit()] if call["first_error"] else []
    create = MagicMock(side_effect=[*outcomes, _Response(), _Response()])
    client._client = MagicMock()
    client._client.chat.completions.create = create
    error = None
    try:
        client.complete(
            call["system"],
            call["user"],
            response_format=Reply if call["structured"] else None,
            max_completion_tokens=call["max_completion_tokens"],
            temperature=call["temperature"],
            allow_unvalidated=call["tolerant"],
        )
    except RateLimitError:
        error = "RateLimitError"
    return [normalized(item.kwargs) for item in create.call_args_list], error


@pytest.mark.parametrize("case", REQUEST_CASES, ids=lambda case: case["id"])
def test_request_case(case: dict[str, Any], tmp_path: Path) -> None:
    outcome, client = load(tmp_path, "orch-client", case["profile"])
    assert outcome == "loaded"
    requests, error = send(client, {**CALL_DEFAULTS, **case["call"]})
    expect = _expect(case, "orch-client")
    assert requests == expect["requests"]
    assert error == expect.get("error")


def test_field_table_names_the_client_attributes() -> None:
    client = LLMClient(**BASE)
    for row in FIELDS:
        if "orch-client" in row["used_by"]:
            assert hasattr(client, ATTRIBUTE.get(row["name"], row["name"])), row["name"]
