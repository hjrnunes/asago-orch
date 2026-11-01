"""Gateway accounting: the Responses requests the gateway's own log records."""

from __future__ import annotations

import json
from pathlib import Path

from asago_orch.qualification.boundary import gateway_accounting as accounting

_HEADER = (
    "INFO     2026-10-08T01:00:36.603647Z  ogx.cli.stack.run:222 Listening on"
    "   category=cli host= port=55847\n"
    "         - responses\n"
)


def _line(method: str, path: str, status: int) -> str:
    return (
        f"INFO     2026-10-08T01:00:40.763180Z  127.0.0.1:55931 - "
        f'"{method} {path} HTTP/1.1" {status}  category=server              \n'
    )


def _folded_line(method: str, path: str, status: int, *, port: int = 61754) -> str:
    """One access line as the gateway folds it when it logs to a "terminal".

    The gateway's logger reports an 80-column terminal when a console
    variable (`FORCE_COLOR`, for one) is set, and Rich then folds and pads
    every record to that width. The shape below is copied from a live log.
    """

    first = f'INFO     2026-11-01T12:55:05.525389Z  127.0.0.1:{port} - "{method} {path}'
    continuation = "         " + f'HTTP/1.1" {status}  category=server'
    return f"{first:<80}\n{continuation:<80}\n"


def _write_log(run_dir: Path, text: str) -> Path:
    path = run_dir / "runtime_state" / "gateway" / "service.log"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_parse_counts_each_responses_post_and_its_status() -> None:
    text = (
        _HEADER
        + _line("POST", "/v1/responses", 200)
        + "DEBUG    some wrapped detail mentioning POST /v1/responses\n"
        + _line("POST", "/v1/responses", 500)
        + _line("GET", "/v1/responses/resp_1", 200)
        + _line("GET", "/v1/models", 200)
        + _line("POST", "/v1/responses", 200)
    )

    parsed = accounting.parse_gateway_log(text)

    assert parsed == {
        "responses_request_count": 3,
        "responses_status_counts": {"200": 2, "500": 1},
        "other_request_count": 2,
    }


def test_parse_counts_an_access_line_that_folds_across_two_lines() -> None:
    text = _HEADER + _folded_line("POST", "/v1/responses", 200)

    parsed = accounting.parse_gateway_log(text)

    assert parsed == {
        "responses_request_count": 1,
        "responses_status_counts": {"200": 1},
        "other_request_count": 0,
    }


def test_parse_counts_folded_and_unfolded_requests_not_a_folded_models_get() -> None:
    text = (
        _HEADER
        + _folded_line("POST", "/v1/responses", 200)
        + _line("POST", "/v1/responses", 200)
        + _folded_line("GET", "/v1/models", 200, port=61755)
    )

    parsed = accounting.parse_gateway_log(text)

    assert parsed == {
        "responses_request_count": 2,
        "responses_status_counts": {"200": 2},
        "other_request_count": 1,
    }


def test_parse_of_a_log_without_requests_counts_zero() -> None:
    assert accounting.parse_gateway_log(_HEADER) == {
        "responses_request_count": 0,
        "responses_status_counts": {},
        "other_request_count": 0,
    }


def test_record_checks_the_expected_request_count(tmp_path: Path) -> None:
    _write_log(tmp_path, _HEADER + _line("POST", "/v1/responses", 200) * 3)

    record = accounting.gateway_accounting(tmp_path, expected_request_count=3)

    assert record == {
        "source": "runtime_state/gateway/service.log",
        "log_present": True,
        "responses_request_count": 3,
        "responses_status_counts": {"200": 3},
        "other_request_count": 0,
        "expected_request_count": 3,
        "matches_expected": True,
        "enforced": True,
    }


def test_a_mismatch_is_recorded_not_raised(tmp_path: Path) -> None:
    _write_log(tmp_path, _HEADER + _line("POST", "/v1/responses", 200) * 2)

    record = accounting.gateway_accounting(tmp_path, expected_request_count=1)

    assert record["responses_request_count"] == 2
    assert record["matches_expected"] is False


def test_a_missing_log_cannot_match_an_expected_count(tmp_path: Path) -> None:
    record = accounting.gateway_accounting(tmp_path, expected_request_count=1)

    assert record["responses_request_count"] is None
    assert record["matches_expected"] is False


def test_a_run_without_a_generation_or_a_log_records_unknowns(tmp_path: Path) -> None:
    record = accounting.gateway_accounting(tmp_path, expected_request_count=None)

    assert record["log_present"] is False
    assert record["responses_request_count"] is None
    assert record["expected_request_count"] is None
    assert record["matches_expected"] is None
    assert record["enforced"] is False


def test_write_puts_the_record_under_boundary(tmp_path: Path) -> None:
    _write_log(tmp_path, _HEADER + _line("POST", "/v1/responses", 200))

    path = accounting.write_gateway_accounting(tmp_path, expected_request_count=1)

    assert path == tmp_path / "boundary" / "gateway-accounting.json"
    assert json.loads(path.read_text())["matches_expected"] is True
    assert path.stat().st_mode & 0o777 == 0o600
    assert accounting.read_gateway_accounting(tmp_path)["matches_expected"] is True


def test_reading_an_unwritten_record_returns_an_empty_one(tmp_path: Path) -> None:
    assert accounting.read_gateway_accounting(tmp_path) == {}
