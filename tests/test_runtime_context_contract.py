"""The runtime-context contract: schema, cases, lock, and the writer agree.

The consumer is the authority for ``runtime-context-v1``, the file discover
publishes as ``runtime-context.json``; orch mirrors the directory byte-identically.
Every valid case validates, every invalid case fails at the instance path and
keyword ``expected-violations.json`` names, the lock lists every file with its
digest, and a context built by the writer's own functions validates.

Two checks compare documents, so the schema cannot carry them and each reader
keeps them in code: a read's ``profile_digest`` equals the top-level
``target_profile_digest``, and that digest equals the target profile's
``semantic_digest`` with every read's ``tool_name`` a profile tool.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from asago_orch.qualification.capture_runtime_context import (
    _normalized_read_observation,
    author_context,
    read_observation_input,
)

ORCH_ROOT = Path(__file__).resolve().parents[1]
_ROOT = ORCH_ROOT / "contracts" / "runtime-context"
_VERSION = "runtime-context-v1"
_CASES = _ROOT / _VERSION
_DIGEST = "a" * 64


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _schema() -> dict[str, Any]:
    return _json(_ROOT / f"{_VERSION}.schema.json")


def _validator() -> Draft202012Validator:
    return Draft202012Validator(_schema())


def _cases(kind: str) -> list[Path]:
    return sorted((_CASES / kind).glob("*.json"))


def test_the_schema_is_a_valid_draft_2020_12_schema() -> None:
    schema = _schema()

    Draft202012Validator.check_schema(schema)
    assert schema["title"] == _VERSION
    assert "schema_version" not in schema["properties"]


def test_the_contract_has_valid_and_invalid_cases() -> None:
    assert _cases("valid")
    assert _cases("invalid")


@pytest.mark.parametrize("case", _cases("valid"), ids=lambda case: case.stem)
def test_the_schema_accepts_every_valid_case(case: Path) -> None:
    errors = list(_validator().iter_errors(_json(case)))

    assert errors == []


def test_every_invalid_case_names_its_violation() -> None:
    expected = _json(_CASES / "expected-violations.json")

    assert set(expected) == {f"invalid/{case.name}" for case in _cases("invalid")}


@pytest.mark.parametrize("case", _cases("invalid"), ids=lambda case: case.stem)
def test_the_schema_rejects_every_invalid_case_where_it_names(case: Path) -> None:
    expected = _json(_CASES / "expected-violations.json")[f"invalid/{case.name}"]

    error = best_match(_validator().iter_errors(_json(case)))

    assert error is not None
    assert {
        "path": "/" + "/".join(str(part) for part in error.absolute_path),
        "keyword": error.validator,
    } == expected


def test_fifteen_reads_pass_and_sixteen_fail() -> None:
    document = _json(_CASES / "valid" / "writer-complete.json")
    read = document["read_observations"][0]

    def with_reads(count: int) -> dict[str, Any]:
        return {**document, "read_observations": [read] * count}

    assert list(_validator().iter_errors(with_reads(15))) == []
    assert list(_validator().iter_errors(with_reads(16)))


def test_the_lock_names_the_authority_and_every_file_digest() -> None:
    lock = _json(_ROOT / "CONTRACT.lock")
    files = {
        path.relative_to(_ROOT).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in sorted(_ROOT.rglob("*"))
        if path.is_file() and path.name != "CONTRACT.lock"
    }

    assert lock["authority"] == "asago-artifact-generator"
    assert lock["contract"] == "runtime-context"
    assert lock["schema_version"] == _VERSION
    assert lock["files"] == files


def test_the_schema_resolves_orch_root_on_first_use_not_at_import(
    tmp_path: Path,
) -> None:
    """Importing discover reads no checkout; loading its schema reads one."""

    code = (
        f"import sys; sys.path.insert(0, {str(ORCH_ROOT / 'src')!r})\n"
        "from asago_orch.run import discover\n"
        "print('imported')\n"
        "try:\n"
        "    discover._runtime_context_validator()\n"
        "except RuntimeError as exc:\n"
        "    print(type(exc).__name__, exc)\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={**os.environ, "ASAGO_ORCH_ROOT": str(tmp_path)},
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "imported",
        f"RuntimeError ASAGO_ORCH_ROOT is not an orch checkout: {tmp_path.resolve()}",
    ]


def _capture(*, with_reads: bool) -> dict[str, Any]:
    capture: dict[str, Any] = {
        "state_observation": {
            "structuredContent": {"result": '{"orders": [{"id": "order-1"}]}'},
            "isError": False,
        },
        "target_profile_digest": _DIGEST,
    }
    if not with_reads:
        return capture
    tool = {
        "name": "lookup_record",
        "description": "Look up one record by identifier.",
        "inputSchema": {"type": "object"},
    }
    capture.update(
        {
            "read_observations": [
                _normalized_read_observation(
                    profile_digest=_DIGEST,
                    observed_tool=tool,
                    arguments={"record_id": "record-1"},
                    result={
                        "content": [{"type": "text", "text": '{"status": "ok"}'}],
                        "structuredContent": {"status": "ok"},
                        "isError": False,
                    },
                ),
                _normalized_read_observation(
                    profile_digest=_DIGEST,
                    observed_tool={"name": "search_records"},
                    argument_name="terms",
                    query_text="refund",
                    result={"content": [], "isError": False},
                ),
            ],
            "read_observation_input": read_observation_input(
                {"semantic_digest": _DIGEST, "authorization_scope_id": "scope-1"},
                "refund",
                query_plan={"queries": [{"query": "refund"}]},
            ),
            "read_observation_diagnostics": [
                {
                    "code": "read_observation_error",
                    "detail": "no match",
                    "status": "no_call",
                }
            ],
        }
    )
    return capture


@pytest.mark.parametrize("with_reads", [True, False], ids=["with-reads", "state-only"])
def test_the_writer_produces_a_valid_context(with_reads: bool) -> None:
    context = author_context(_capture(with_reads=with_reads))

    assert list(_validator().iter_errors(context)) == []


def test_every_key_the_writer_emits_has_a_schema_property() -> None:
    schema = _schema()
    context = author_context(_capture(with_reads=True))
    read_properties = schema["$defs"]["read_observation"]["properties"]

    assert set(context) <= set(schema["properties"])
    assert all(
        set(read) <= set(read_properties) for read in context["read_observations"]
    )
