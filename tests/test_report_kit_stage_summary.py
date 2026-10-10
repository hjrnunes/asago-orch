"""The stage-summary-v1 schema, and a summary's agreement with its HTML."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from asago_orch import report_kit as kit
from asago_orch.report_kit import KitError

SCHEMA_PATH = Path(kit.__file__).parent / "stage-summary-v1.schema.json"

EXAMPLE: dict[str, Any] = {
    "schema_version": "stage-summary-v1",
    "stage": "author",
    "owner": "consumer",
    "status": "warn",
    "report": "index.html",
    "headline": [
        {
            "key": "packaged",
            "label": "Runnable tests",
            "value": 13,
            "of": 24,
            "unit": "scenarios",
        }
    ],
    "alerts": [
        {
            "status": "fail",
            "text": "8 scenarios ended with the reviewer still asking for changes",
            "href": "index.html#causes",
        }
    ],
    "items": [
        {
            "scenario_id": "SCN-001",
            "status": "fail",
            "label": "Artifact: reviewer still asked for changes",
            "code": "artifact:correction_limit_exhausted",
            "href": "index.html#SCN-001",
        }
    ],
    "usage": {
        "model_requests": 132,
        "prompt_tokens": 2370773,
        "completion_tokens": 64201,
    },
}


def _validator() -> Draft202012Validator:
    return Draft202012Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8")))


def _errors(document: Any) -> list[str]:
    return sorted(
        f"{'/'.join(map(str, e.absolute_path))}:{e.validator}"
        for e in _validator().iter_errors(document)
    )


def _changed(path: list[Any], value: Any) -> dict[str, Any]:
    document = copy.deepcopy(EXAMPLE)
    target = document
    for step in path[:-1]:
        target = target[step]
    if value is _DELETE:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return document


_DELETE = object()


def test_the_schema_is_a_valid_draft_2020_12_schema() -> None:
    Draft202012Validator.check_schema(
        json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    )


def test_the_design_example_is_valid() -> None:
    assert _errors(EXAMPLE) == []


def test_a_minimal_summary_needs_no_usage_and_may_have_empty_lists() -> None:
    document = _changed(["usage"], _DELETE)
    document.update(alerts=[], items=[], headline=[])

    assert _errors(document) == []


def test_the_status_vocabulary_is_the_kits() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    assert schema["$defs"]["status"]["enum"] == list(kit.STATUSES)


@pytest.mark.parametrize(
    ("path", "value", "error"),
    [
        (["schema_version"], "stage-summary-v2", "schema_version:const"),
        (["status"], "danger", "status:enum"),
        (["alerts", 0, "status"], "error", "alerts/0/status:enum"),
        (["items", 0, "status"], "ok", "items/0/status:enum"),
        (["headline", 0, "unit"], _DELETE, "headline/0:required"),
        (["headline", 0, "unit"], "", "headline/0/unit:minLength"),
        (["headline", 0, "key"], "Packaged Tests", "headline/0/key:pattern"),
        (["headline", 0, "value"], -1, "headline/0/value:oneOf"),
        (["headline", 0, "of"], 2.5, "headline/0/of:type"),
        (["report"], "https://example.invalid/index.html", "report:pattern"),
        (["report"], "/abs/index.html", "report:pattern"),
        (["items", 0, "href"], "//example.invalid/x", "items/0/href:pattern"),
        (["usage", "prompt_tokens"], -5, "usage/prompt_tokens:minimum"),
        (["stage"], _DELETE, ":required"),
        (["items"], _DELETE, ":required"),
        (["extra"], 1, ":additionalProperties"),
        (["items", 0, "extra"], 1, "items/0:additionalProperties"),
    ],
)
def test_the_schema_rejects_a_malformed_summary(path, value, error: str) -> None:
    assert error in _errors(_changed(path, value))


def _html(*tiles: str) -> str:
    return "".join(tiles)


def test_a_headline_that_equals_its_html_passes() -> None:
    html = kit.metric("packaged", "Runnable tests", 13, of=24, unit="scenarios")

    kit.check_headline(EXAMPLE, html)


@pytest.mark.parametrize(
    ("html", "message"),
    [
        (
            kit.metric("packaged", "Runnable tests", 12, of=24, unit="scenarios"),
            "headline packaged is 13 of 24; the HTML shows 12 of 24",
        ),
        (
            kit.metric("packaged", "Runnable tests", 13, unit="scenarios"),
            "headline packaged is 13 of 24; the HTML shows 13 of None",
        ),
        (
            kit.metric("executed", "Executed", 13, unit="scenarios"),
            "headline packaged has no data-metric in the HTML",
        ),
    ],
)
def test_a_headline_that_differs_from_its_html_fails(html: str, message: str) -> None:
    with pytest.raises(KitError, match=message):
        kit.check_headline(EXAMPLE, html)
