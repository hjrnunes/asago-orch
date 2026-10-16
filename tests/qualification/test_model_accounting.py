"""The model-request accounting record, derived from the relay's rows file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from asago_orch.qualification.boundary.model_accounting import (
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
    }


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
