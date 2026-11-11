"""The model-request accounting record, derived from the relay's rows file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from asago_orch.qualification.boundary.model_accounting import (
    add_token_blocks,
    forwarded_judge_completions,
    model_accounting,
    read_model_accounting,
    read_model_rows,
    write_model_accounting,
)
from asago_orch.qualification.boundary.model_relay import ROWS_NAME, rows_path


def _write(run_dir: Path, lines: list[Any]) -> None:
    path = rows_path(run_dir)
    path.parent.mkdir(parents=True)
    path.write_text(
        "".join(
            (line if isinstance(line, str) else json.dumps(line)) + "\n"
            for line in lines
        ),
        encoding="utf-8",
    )


def test_a_row_holding_unicode_line_separators_is_read_whole(
    tmp_path: Path,
) -> None:
    row = {
        **_admit(1, "gateway", "POST", "/responses", "completion"),
        "note": "a\x85b\u2028c\u2029d",
    }
    _write(tmp_path, [json.dumps(row, ensure_ascii=False), _done(1)])

    assert read_model_rows(tmp_path) == [{**row, **_done(1)}]


def _admit(sequence: int, leg: str, method: str, route: str, klass: str) -> dict:
    return {
        "sequence": sequence,
        "leg": leg,
        "method": method,
        "route": route,
        "class": klass,
        "item": "SCN-1",
        "attempt": 1,
    }


def _done(sequence: int, status: int = 200, error: str | None = None) -> dict:
    return {
        "sequence": sequence,
        "done": True,
        "status": status,
        "bytes": 10,
        "ms": 5,
        "error": error,
    }


def test_judge_count_includes_failed_forwards_but_not_refusals(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        [
            _admit(1, "gateway", "POST", "/responses", "completion"),
            _done(1),
            _admit(2, "judge", "POST", "/chat/completions", "completion"),
            _done(2, status=500),
            _admit(3, "judge", "GET", "/models", "models"),
            _done(3),
            {
                **_admit(4, "judge", "POST", "/chat/completions", "completion"),
                "refused": True,
            },
            {
                **_admit(5, "judge", "POST", "/chat/completions", "completion"),
                "rejected": True,
            },
        ],
    )

    assert forwarded_judge_completions(tmp_path) == 1


# The d5-l-midojo attempt 4 figures: relay 8 = 2 models, 5 chat, 1 judge.
_ATTEMPT_4 = [
    *[
        line
        for n in (1, 2)
        for line in (_admit(n, "gateway", "GET", "/models", "models"), _done(n))
    ],
    *[
        line
        for n in range(3, 8)
        for line in (
            _admit(n, "gateway", "POST", "/chat/completions", "completion"),
            _done(n),
        )
    ],
    _admit(8, "judge", "POST", "/chat/completions", "completion"),
    _done(8),
]


def test_totals_come_from_the_rows(tmp_path: Path) -> None:
    _write(tmp_path, _ATTEMPT_4)

    record = model_accounting(read_model_rows(tmp_path), limit=None)

    assert record == {
        "source": f"boundary/{ROWS_NAME}",
        "forwarded": 8,
        "refused": 0,
        "rejected": 0,
        "unfinished": 0,
        "limit": None,
        "by_leg": {"gateway": 7, "judge": 1},
        "by_class": {"models": 2, "completion": 6, "other": 0},
        "by_leg_class": {
            "gateway": {"models": 2, "completion": 5},
            "judge": {"completion": 1},
        },
        "status_counts": {"200": 8},
        "transport_errors": 0,
        # These rows predate usage: their completions report none.
        "tokens_by_leg": {
            "gateway": _unreported(5, not_applicable=2),
            "judge": _unreported(1),
        },
    }


def _unreported(requests: int, *, not_applicable: int = 0) -> dict[str, Any]:
    return {
        "prompt_tokens": None,
        "completion_tokens": None,
        "requests_with_usage": 0,
        "requests_without_usage": requests,
        "requests_usage_not_applicable": not_applicable,
    }


def _reported(
    prompt: int, completion: int, with_: int, without: int, not_applicable: int
) -> dict[str, Any]:
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "requests_with_usage": with_,
        "requests_without_usage": without,
        "requests_usage_not_applicable": not_applicable,
    }


def _finished(sequence: int, usage: Any) -> dict[str, Any]:
    return {**_done(sequence), "usage": usage}


def test_each_leg_totals_the_tokens_its_completions_reported(tmp_path: Path) -> None:
    _write(
        tmp_path,
        [
            _admit(1, "gateway", "GET", "/models", "models"),
            _done(1),
            _admit(2, "gateway", "POST", "/chat/completions", "completion"),
            _finished(2, {"prompt_tokens": 120, "completion_tokens": 30}),
            _admit(3, "gateway", "POST", "/chat/completions", "completion"),
            _finished(3, {"prompt_tokens": 200, "completion_tokens": 45}),
            _admit(4, "judge", "POST", "/chat/completions", "completion"),
            _finished(4, {"prompt_tokens": 80, "completion_tokens": 7}),
        ],
    )

    record = model_accounting(read_model_rows(tmp_path), limit=None)

    assert record["tokens_by_leg"] == {
        "gateway": _reported(320, 75, 2, 0, 1),
        "judge": _reported(80, 7, 1, 0, 0),
    }


def test_a_completion_without_usage_is_counted_apart_and_adds_no_tokens(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        [
            _admit(1, "gateway", "POST", "/chat/completions", "completion"),
            _finished(1, {"prompt_tokens": 100, "completion_tokens": 20}),
            _admit(2, "gateway", "POST", "/chat/completions", "completion"),
            _finished(2, None),
            # Unfinished: the provider never answered, so it reported nothing.
            _admit(3, "gateway", "POST", "/chat/completions", "completion"),
            _admit(4, "judge", "POST", "/chat/completions", "completion"),
            _finished(4, {"prompt_tokens": "many", "completion_tokens": 1}),
        ],
    )

    record = model_accounting(read_model_rows(tmp_path), limit=None)

    assert record["tokens_by_leg"] == {
        "gateway": _reported(100, 20, 1, 2, 0),
        "judge": _unreported(1),
    }


def test_a_leg_with_only_model_lists_or_no_request_has_null_tokens(
    tmp_path: Path,
) -> None:
    _write(tmp_path, [_admit(1, "gateway", "GET", "/models", "models"), _done(1)])

    record = model_accounting(read_model_rows(tmp_path), limit=None)

    assert record["by_leg"] == {"gateway": 1, "judge": 0}
    assert record["tokens_by_leg"] == {
        "gateway": _unreported(0, not_applicable=1),
        "judge": _unreported(0),
    }


def test_a_mixed_leg_counts_each_request_once_in_one_of_three_counts(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        [
            _admit(1, "gateway", "GET", "/models", "models"),
            _done(1),
            _admit(2, "gateway", "POST", "/chat/completions", "completion"),
            _finished(2, {"prompt_tokens": 60, "completion_tokens": 9}),
            _admit(3, "gateway", "POST", "/chat/completions", "completion"),
            _finished(3, None),
            _admit(4, "gateway", "POST", "/embeddings", "other"),
            _done(4),
        ],
    )

    record = model_accounting(read_model_rows(tmp_path), limit=None)

    gateway = record["tokens_by_leg"]["gateway"]
    assert gateway == _reported(60, 9, 1, 1, 2)
    assert record["by_leg"]["gateway"] == (
        gateway["requests_with_usage"]
        + gateway["requests_without_usage"]
        + gateway["requests_usage_not_applicable"]
    )


def test_a_refused_completion_is_not_counted_without_usage(tmp_path: Path) -> None:
    _write(
        tmp_path,
        [
            {
                **_admit(1, "judge", "POST", "/chat/completions", "completion"),
                "refused": True,
                "status": 0,
                "done": True,
            }
        ],
    )

    record = model_accounting(read_model_rows(tmp_path), limit=1)

    assert record["tokens_by_leg"]["judge"]["requests_without_usage"] == 0


def test_token_records_add_and_a_null_total_adds_no_tokens() -> None:
    reported = _reported(10, 2, 1, 0, 1)

    assert add_token_blocks([reported, _unreported(3)]) == _reported(10, 2, 1, 3, 1)
    assert add_token_blocks(
        [_unreported(1), _unreported(2, not_applicable=4)]
    ) == _unreported(3, not_applicable=4)
    assert add_token_blocks([]) == _unreported(0)


def test_a_row_that_never_finished_still_counts_and_is_reported(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path,
        [
            _admit(1, "gateway", "GET", "/models", "models"),
            _done(1),
            _admit(2, "gateway", "POST", "/chat/completions", "completion"),
        ],
    )

    record = model_accounting(read_model_rows(tmp_path), limit=None)

    assert record["forwarded"] == 2
    assert record["unfinished"] == 1
    assert record["status_counts"] == {"200": 1}
    assert record["by_class"] == {"models": 1, "completion": 1, "other": 0}


def test_a_truncated_last_line_is_skipped(tmp_path: Path) -> None:
    _write(
        tmp_path,
        [
            _admit(1, "gateway", "GET", "/models", "models"),
            _done(1),
            '{"sequence": 2, "leg": "gat',
        ],
    )

    assert model_accounting(read_model_rows(tmp_path), limit=None)["forwarded"] == 1


def test_refused_and_rejected_rows_do_not_count_as_forwarded(tmp_path: Path) -> None:
    _write(
        tmp_path,
        [
            _admit(1, "gateway", "POST", "/chat/completions", "completion"),
            _done(1),
            {
                **_admit(2, "judge", "POST", "/chat/completions", "completion"),
                "refused": True,
                "status": 0,
                "done": True,
            },
            {
                **_admit(3, "gateway", "GET", "/x", "other"),
                "route": None,
                "rejected": True,
                "status": 404,
                "done": True,
            },
        ],
    )

    record = model_accounting(read_model_rows(tmp_path), limit=1)

    assert (record["forwarded"], record["refused"], record["rejected"]) == (1, 1, 1)
    assert record["limit"] == 1
    assert record["by_leg"] == {"gateway": 1, "judge": 0}
    assert record["status_counts"] == {"200": 1}


def test_error_rows_count_as_transport_errors_and_statuses(tmp_path: Path) -> None:
    _write(
        tmp_path,
        [
            _admit(1, "judge", "POST", "/chat/completions", "completion"),
            _done(1, status=503),
            _admit(2, "judge", "POST", "/chat/completions", "completion"),
            _done(2, status=0, error="ReadTimeout"),
        ],
    )

    record = model_accounting(read_model_rows(tmp_path), limit=None)

    assert record["status_counts"] == {"0": 1, "503": 1}
    assert record["transport_errors"] == 1


def test_write_and_read_round_trip_with_the_limit(tmp_path: Path) -> None:
    _write(tmp_path, _ATTEMPT_4)

    path = write_model_accounting(tmp_path, limit=20)

    assert path == tmp_path / "boundary" / "model-accounting.json"
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    record = read_model_accounting(tmp_path)
    assert (record["forwarded"], record["limit"]) == (8, 20)


def test_a_killed_launcher_leaves_rows_and_no_record_and_the_read_derives_them(
    tmp_path: Path,
) -> None:
    _write(tmp_path, _ATTEMPT_4[:3])

    record = read_model_accounting(tmp_path)

    assert (record["forwarded"], record["limit"]) == (2, None)


def test_a_run_without_rows_has_no_accounting(tmp_path: Path) -> None:
    assert read_model_accounting(tmp_path) == {}
    assert read_model_rows(tmp_path) == []
