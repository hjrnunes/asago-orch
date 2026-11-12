"""Execute records each item's model tokens per role and totals them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from test_execute import _launcher
from test_execute_model_cap import _runner
from test_execute_tool import _two_tool_run

from asago_orch.qualification.boundary.model_relay import rows_path
from asago_orch.run.execute import SUMMARY_FILENAME

# One (leg, usage) pair per completion request; None is an answer without usage.
_Requests = list[tuple[str, dict[str, int] | None]]


def _write_rows(run_dir: Path, requests: _Requests) -> None:
    lines: list[dict[str, Any]] = [
        {"sequence": 1, "leg": "gateway", "class": "models"},
        {"sequence": 1, "done": True, "status": 200},
    ]
    for sequence, (leg, usage) in enumerate(requests, start=2):
        lines += [
            {"sequence": sequence, "leg": leg, "class": "completion"},
            {"sequence": sequence, "done": True, "status": 200, "usage": usage},
        ]
    path = rows_path(run_dir)
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))


def _metered_launcher(calls: list[tuple[str, ...]], rows: dict[str, _Requests]):
    """Fake the launcher and leave the relay's rows for each named item."""

    inner = _launcher(calls, {})

    def invoke(argv: tuple[str, ...], cwd: Path, log_path: Path, timeout: float):
        code = inner(argv, cwd, log_path, timeout)
        tool = argv[argv.index("--tool") + 1] if "--tool" in argv else "garak"
        item = f"{tool}/{Path(argv[argv.index('--package') + 1]).name}"
        if item in rows:
            _write_rows(Path(argv[argv.index("--run-dir") + 1]), rows[item])
        return code

    return invoke


def _usage(prompt: int, completion: int) -> dict[str, int]:
    return {"prompt_tokens": prompt, "completion_tokens": completion}


def _block(
    requests: int, prompt: int | None, completion: int | None, with_: int, without: int
) -> dict[str, Any]:
    # Each item's rows open with one model list, which reports no usage.
    return {
        "requests": requests,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "requests_with_usage": with_,
        "requests_without_usage": without,
        "requests_usage_not_applicable": requests - with_ - without,
    }


def _summary(ledger: Any) -> dict[str, Any]:
    return json.loads(
        (ledger.stage_output_dir("execute") / SUMMARY_FILENAME).read_text()
    )


_ROWS = {
    "garak/SCN-001": [
        ("gateway", _usage(300, 40)),
        ("gateway", _usage(350, 60)),
        ("judge", _usage(90, 5)),
    ],
    "fakebench/SCN-001": [
        ("gateway", _usage(500, 80)),
        ("judge", _usage(120, 9)),
        ("judge", _usage(130, 11)),
    ],
    "garak/SCN-002": [("gateway", _usage(200, 20)), ("judge", None)],
    "fakebench/SCN-002": [("gateway", None), ("judge", None)],
}


def test_each_garak_and_fakebench_item_records_its_tokens_per_role(
    tmp_path: Path,
) -> None:
    runner, stage, ledger = _two_tool_run(
        tmp_path, ("SCN-001", "SCN-002"), _metered_launcher([], _ROWS)
    )

    result = runner.run(stage, ledger)

    items = {item["id"]: item for item in result.items}
    assert items["garak/SCN-001"]["model_tokens"] == {
        "agent": _block(3, 650, 100, 2, 0),
        "judge": _block(1, 90, 5, 1, 0),
    }
    assert items["fakebench/SCN-001"]["model_tokens"] == {
        "agent": _block(2, 500, 80, 1, 0),
        "judge": _block(2, 250, 20, 2, 0),
    }
    assert items["garak/SCN-001"]["model_requests"] == 4


def test_a_request_without_usage_is_counted_apart_never_as_zero_tokens(
    tmp_path: Path,
) -> None:
    runner, stage, ledger = _two_tool_run(
        tmp_path, ("SCN-001", "SCN-002"), _metered_launcher([], _ROWS)
    )

    result = runner.run(stage, ledger)

    items = {item["id"]: item for item in result.items}
    assert items["garak/SCN-002"]["model_tokens"] == {
        "agent": _block(2, 200, 20, 1, 0),
        "judge": _block(1, None, None, 0, 1),
    }
    assert items["fakebench/SCN-002"]["model_tokens"] == {
        "agent": _block(2, None, None, 0, 1),
        "judge": _block(1, None, None, 0, 1),
    }


def test_the_summary_totals_tokens_per_role_for_the_stage_and_each_tool(
    tmp_path: Path,
) -> None:
    runner, stage, ledger = _two_tool_run(
        tmp_path, ("SCN-001", "SCN-002"), _metered_launcher([], _ROWS)
    )

    runner.run(stage, ledger)

    summary = _summary(ledger)
    assert summary["counts"]["model_tokens"] == {
        "agent": _block(9, 1350, 200, 4, 1),
        "judge": _block(5, 340, 25, 3, 2),
    }
    assert summary["counts_by_tool"]["garak"]["model_tokens"] == {
        "agent": _block(5, 850, 120, 3, 0),
        "judge": _block(2, 90, 5, 1, 1),
    }
    assert summary["counts_by_tool"]["fakebench"]["model_tokens"] == {
        "agent": _block(4, 500, 80, 1, 1),
        "judge": _block(3, 250, 20, 2, 1),
    }
    assert summary["counts"]["model_requests"] == 14


def test_a_tool_whose_requests_all_lack_usage_totals_null_tokens(
    tmp_path: Path,
) -> None:
    rows = {"garak/SCN-001": [("gateway", None), ("gateway", None)]}
    runner, stage, ledger = _runner(tmp_path, ("SCN-001",), _metered_launcher([], rows))

    runner.run(stage, ledger)

    assert _summary(ledger)["counts"]["model_tokens"] == {
        "agent": _block(3, None, None, 0, 2),
        # A role with no request reported no usage: null, not zero.
        "judge": _block(0, None, None, 0, 0),
    }


def test_a_stage_without_model_rows_records_no_tokens(tmp_path: Path) -> None:
    runner, stage, ledger = _runner(tmp_path, ("SCN-001",), _metered_launcher([], {}))

    result = runner.run(stage, ledger)

    assert "model_tokens" not in result.items[0]
    assert "model_tokens" not in _summary(ledger)["counts"]


def test_a_role_with_only_a_model_list_has_null_tokens_not_zero(
    tmp_path: Path,
) -> None:
    # The agent's only request is the model list every item's rows open with.
    rows = {"garak/SCN-001": [("judge", _usage(70, 3))]}
    runner, stage, ledger = _runner(tmp_path, ("SCN-001",), _metered_launcher([], rows))

    result = runner.run(stage, ledger)

    assert result.items[0]["model_tokens"] == {
        "agent": _block(1, None, None, 0, 0),
        "judge": _block(1, 70, 3, 1, 0),
    }
    agent = _summary(ledger)["counts"]["model_tokens"]["agent"]
    assert (agent["prompt_tokens"], agent["requests_usage_not_applicable"]) == (
        None,
        1,
    )
