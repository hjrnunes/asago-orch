"""Offline tests for the one-line description of a YAML parse error."""

from __future__ import annotations

import pytest
import yaml

from asago_orch.yaml_errors import yaml_error_detail


def _error(text: str) -> yaml.YAMLError:
    with pytest.raises(yaml.YAMLError) as error:
        yaml.safe_load(text)
    return error.value


def test_a_marked_error_reports_the_problem_at_its_one_based_position() -> None:
    error = _error("schema_version: target-v2\nkind: live: x\n")

    assert yaml_error_detail(error) == (
        "line 2, column 11: mapping values are not allowed here"
    )


def test_a_marked_error_keeps_the_parser_context_on_the_same_line() -> None:
    error = _error("kind: [declared\n")

    assert str(error).count("\n") > 1
    assert yaml_error_detail(error) == (
        "line 2, column 1: expected ',' or ']', but got '<stream end>' "
        "(while parsing a flow sequence)"
    )


def test_the_detail_quotes_no_snippet_of_the_source() -> None:
    error = _error("secret: hunter2\nkind: live: x\n")

    detail = yaml_error_detail(error)

    assert "\n" not in detail
    assert "hunter2" not in detail
    assert "kind" not in detail


def test_an_error_without_a_position_falls_back_to_the_message_on_one_line() -> None:
    error = _error("a: \x07\n")

    assert not isinstance(error, yaml.MarkedYAMLError)
    assert "\n" in str(error)
    assert yaml_error_detail(error) == (
        "unacceptable character #x0007: special characters are not allowed "
        'in "<unicode string>", position 3'
    )


def test_a_plain_yaml_error_reports_its_message_on_one_line() -> None:
    assert yaml_error_detail(yaml.YAMLError("first\n  second")) == "first second"


def test_a_marked_error_without_a_mark_reports_its_problem_alone() -> None:
    error = yaml.MarkedYAMLError(problem="something\nbroke")

    assert yaml_error_detail(error) == "something broke"


def test_a_marked_error_without_a_problem_reports_its_context_and_mark() -> None:
    error = _error("kind: [declared\n")
    assert isinstance(error, yaml.MarkedYAMLError)
    error.problem = None
    error.problem_mark = None

    assert yaml_error_detail(error) == (
        "line 1, column 7: while parsing a flow sequence"
    )


def test_a_marked_error_that_reports_nothing_names_its_type() -> None:
    assert yaml_error_detail(yaml.MarkedYAMLError()) == "MarkedYAMLError"
