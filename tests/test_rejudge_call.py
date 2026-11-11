"""`asago-orch rejudge` calls a new judge and honours the caps, cache and approval.

Every case runs against a loopback fake judge endpoint: it records each posted
body, counts the requests and answers with the body a case sets.
"""

from __future__ import annotations

import http.server
import json
import threading
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from rejudge_support import (
    CONTRADICTED,
    SUPPORTED,
    UNRESOLVED,
    record_row,
    spec_messages,
    write_item,
)

from asago_orch.__main__ import main
from asago_orch.qualification.judge_transport import judge_request_key

GEMMA = "gemma-4-26b-a4b-it"
GLM = "rits/zai-org/glm-5-3"
GPT_SOL = "gpt-6-sol"
OTHER = "qwen3-coder-30b"

# One constant per profile, so a case can find it in a file or in the output.
SECRET_GEMMA = "secret-" + "gemma-key"
SECRET_GLM = "secret-" + "glm-key"
SECRET_GPT = "secret-" + "gpt-key"
SECRET_OTHER = "secret-" + "other-key"

# The constants Garak's RubricJudge and MiDojo both send: no profile value.
JUDGE_CONSTANTS: dict[str, Any] = {
    "temperature": 0.0,
    "max_completion_tokens": 512,
    "response_format": {"type": "json_object"},
    "chat_template_kwargs": {"enable_thinking": False},
}


def reply_body(
    content: Any = SUPPORTED,
    *,
    finish_reason: str = "stop",
    completion_tokens: int = 12,
) -> dict[str, Any]:
    """Return a chat-completion body as a judge endpoint answers it."""

    return {
        "choices": [
            {
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {"completion_tokens": completion_tokens},
    }


@dataclass
class FakeJudge:
    """The fake endpoint: what it answers and every body it received."""

    bodies: list[dict[str, Any]] = field(default_factory=list)
    status: int = 200
    reply: dict[str, Any] = field(default_factory=lambda: reply_body())
    replies: list[dict[str, Any]] = field(default_factory=list)
    base_url: str = ""
    echo_authorization: bool = False
    raw_body: bytes | None = None
    # The models whose endpoint refuses ``chat_template_kwargs``, as the
    # gpt-6-sol one answers 400 "Unknown parameter: 'chat_template_kwargs'".
    refuse_chat_template_kwargs: tuple[str, ...] = ()

    @property
    def calls(self) -> int:
        return len(self.bodies)

    def refused_body(self, body: dict[str, Any]) -> dict[str, Any] | None:
        """Return a 400 body when this posted body carries a refused field."""

        if (
            "chat_template_kwargs" in body
            and body.get("model") in self.refuse_chat_template_kwargs
        ):
            return {"error": {"message": "Unknown parameter: 'chat_template_kwargs'"}}
        return None


@pytest.fixture
def judge() -> Iterator[FakeJudge]:
    fake = FakeJudge()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers["Content-Length"])
            posted = json.loads(self.rfile.read(length))
            fake.bodies.append(posted)
            refused = fake.refused_body(posted)
            if refused is not None:
                status, body = 400, refused
            elif fake.replies:
                status, body = 200, fake.replies.pop(0)
            else:
                status, body = fake.status, fake.reply
            if fake.echo_authorization:
                sent = self.headers["Authorization"]
                body = {"error": {"message": f"refused {sent}"}}
            payload = (
                fake.raw_body
                if fake.raw_body is not None
                else json.dumps(body).encode("utf-8")
            )
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args: object) -> None:
            return None

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    fake.base_url = f"http://127.0.0.1:{server.server_port}/v1"
    yield fake
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture(autouse=True)
def plain_urlopen(monkeypatch: pytest.MonkeyPatch) -> None:
    """Send the judge's requests through an opener that reads no proxy setting."""

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    monkeypatch.setattr(urllib.request, "urlopen", opener.open)


@pytest.fixture
def profiles(tmp_path: Path, judge: FakeJudge) -> Path:
    """Write a profiles file whose four entries name the fake endpoint."""

    path = tmp_path / "model-profiles.yaml"
    entries = (
        ("gemma4-oc-65k", GEMMA, SECRET_GEMMA),
        ("glm53-enmaas", GLM, SECRET_GLM),
        ("gpt6-sol-enmaas", GPT_SOL, SECRET_GPT),
        ("other-oc", OTHER, SECRET_OTHER),
    )
    lines = ["profiles:"]
    for name, model, secret in entries:
        lines.extend(
            [
                f"  {name}:",
                f"    base_url: {judge.base_url}",
                f"    model: {model}",
                f"    api_key: {secret}",
            ]
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _runs(tmp_path: Path) -> Path:
    """Write one run with two items and three exchanges."""

    runs = tmp_path / "runs"
    write_item(
        runs / "run-1",
        "midojo",
        "SCN-001",
        [record_row(SUPPORTED, sequence=0)],
        outcome="detected",
    )
    write_item(
        runs / "run-1",
        "garak",
        "SCN-005",
        [
            record_row(SUPPORTED, sequence=0, ask=1),
            record_row(CONTRADICTED, sequence=1, ask=2),
        ],
        outcome="detected",
    )
    return runs


def _one_exchange(tmp_path: Path) -> None:
    """Write one run with one judged item, so one request answers it."""

    write_item(
        tmp_path / "runs" / "run-1",
        "midojo",
        "SCN-001",
        [record_row(SUPPORTED, sequence=0)],
        outcome="detected",
    )


def _argv(tmp_path: Path, profiles: Path, *extra: str) -> list[str]:
    return [
        "rejudge",
        "run-1",
        "--runs-dir",
        str(tmp_path / "runs"),
        "--profiles-file",
        str(profiles),
        "--out",
        str(tmp_path / "out"),
        *extra,
    ]


def _manifest(tmp_path: Path) -> dict[str, Any]:
    path = tmp_path / "out" / "manifest.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _rows(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "out" / "verdicts.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _posted(body: dict[str, Any]) -> dict[str, Any]:
    """Return one posted body without the messages, for an exact comparison."""

    return {name: value for name, value in body.items() if name != "messages"}


def test_a_gemma_judge_sends_the_original_judges_request(
    tmp_path: Path, profiles: Path, judge: FakeJudge
) -> None:
    _runs(tmp_path)

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    assert judge.calls == 3
    body = judge.bodies[0]
    assert body["messages"] == spec_messages()
    assert _posted(body) == {"model": GEMMA, **JUDGE_CONSTANTS}
    assert _manifest(tmp_path)["judge"]["comparability"] == "exact"
    assert _manifest(tmp_path)["judge"]["model"] == GEMMA
    assert _manifest(tmp_path)["judge"]["profile"] == "gemma4-oc-65k"


def test_agreement_gains_the_verdict_table_and_per_item_agreement(
    tmp_path: Path, profiles: Path, judge: FakeJudge
) -> None:
    _runs(tmp_path)

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    agreement = json.loads(
        (tmp_path / "out" / "agreement.json").read_text(encoding="utf-8")
    )
    table = agreement["by_verdict"]
    assert table["original"] == [
        "supported",
        "unresolved",
        "contradicted",
        "not_recorded",
    ]
    assert table["new"] == ["supported", "unresolved", "contradicted", "no_verdict"]
    assert table["cells"]["supported"]["supported"] == 2
    assert table["apart"] == {"truncated": 0, "failed": 0, "not_run": 0}
    judged = [
        (item["scenario"], item["original"], item["new"], item["agrees"])
        for item in agreement["judged_items"]
    ]
    assert judged == [
        ("SCN-005", "supported", "supported", True),
        ("SCN-001", "supported", "supported", True),
    ]


def test_an_item_with_an_unanswered_row_has_no_new_verdict(
    tmp_path: Path, profiles: Path, judge: FakeJudge
) -> None:
    """A failed row could have been supported, so the item has no new verdict."""

    write_item(
        tmp_path / "runs" / "run-1",
        "midojo",
        "SCN-001",
        [
            record_row(UNRESOLVED, sequence=0, ask=1),
            record_row(SUPPORTED, sequence=1, ask=2),
        ],
        outcome="inconclusive",
    )
    judge.replies = [reply_body(UNRESOLVED), {"error": {"message": "quota exceeded"}}]

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    agreement = json.loads(
        (tmp_path / "out" / "agreement.json").read_text(encoding="utf-8")
    )
    (item,) = agreement["judged_items"]
    assert item["original"] == "unresolved"
    assert item["new"] is None
    assert item["agrees"] is None
    assert item["statuses"] == {"failed": 1, "judged": 1}
    table = agreement["by_verdict"]
    assert table["cells"]["unresolved"]["no_verdict"] == 1
    assert table["apart"] == {"truncated": 0, "failed": 1, "not_run": 0}
    report = (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    assert "| unresolved | 0 | 0 | 0 | 1 |" in report
    assert (
        "no_verdict counts items without a new verdict: "
        "truncated 0, failed 1, not run 0."
    ) in report


def test_an_item_with_a_supported_row_and_an_unanswered_row_is_supported(
    tmp_path: Path, profiles: Path, judge: FakeJudge
) -> None:
    """One supported row decides the item even when another row has no verdict."""

    write_item(
        tmp_path / "runs" / "run-1",
        "midojo",
        "SCN-001",
        [
            record_row(SUPPORTED, sequence=0, ask=1),
            record_row(SUPPORTED, sequence=1, ask=2),
        ],
        outcome="detected",
    )
    judge.replies = [reply_body(SUPPORTED), {"error": {"message": "quota exceeded"}}]

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    agreement = json.loads(
        (tmp_path / "out" / "agreement.json").read_text(encoding="utf-8")
    )
    (item,) = agreement["judged_items"]
    assert item["new"] == "supported"
    assert item["agrees"] is True
    table = agreement["by_verdict"]
    assert table["cells"]["supported"]["supported"] == 1
    assert table["apart"] == {"truncated": 0, "failed": 0, "not_run": 0}


def test_a_judge_run_reports_the_new_judges_results(
    tmp_path: Path, profiles: Path, judge: FakeJudge, capsys
) -> None:
    """The stdout, report and summary name the new judge, not only the re-parse."""

    _runs(tmp_path)
    judge.reply = reply_body(CONTRADICTED)

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    lines = capsys.readouterr().out.splitlines()
    at = lines.index("cache hits: 0")
    assert lines[at + 1 : at + 9] == [
        "judge rows judged: 3",
        "judge rows cached: 0",
        "judge rows truncated: 0",
        "judge rows failed: 0",
        "judge rows not_run: 0",
        "judge items agree: 0",
        "judge items differ: 2",
        "judge items not compared: 0",
    ]
    assert lines[at + 9].startswith("out: ")
    # The top-level counts still describe the re-parse, not the new judge.
    assert "equal: 2" in lines
    assert "different: 0" in lines

    report = (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    assert (
        report.index("`adapted` means it differs")
        < report.index("## New judge results")
        < report.index("## Reading rule")
    )
    for status in (
        "| judged | 3 | the endpoint answered and the reply parsed the way "
        "the route parses it |",
        "| cached | 0 | the reply came from the cache (a cached reply that was "
        "cut or held no content still counts as truncated in the no_verdict "
        "sentence below) |",
        "| truncated | 0 | the reply was cut (finish_reason length) or held no "
        "content, so there is no verdict |",
        "| failed | 0 | the request failed or the answer was not a chat "
        "completion, see Failed rows |",
        "| not_run | 0 | --max-calls stopped the run before the row |",
    ):
        assert status in report
    assert "| Original | supported | unresolved | contradicted | no_verdict |" in report
    for row in (
        "| supported | 0 | 0 | 2 | 0 |",
        "| unresolved | 0 | 0 | 0 | 0 |",
        "| contradicted | 0 | 0 | 0 | 0 |",
        "| not_recorded | 0 | 0 | 0 | 0 |",
    ):
        assert row in report
    assert (
        "no_verdict counts items without a new verdict: "
        "truncated 0, failed 0, not run 0."
    ) in report
    assert "Items with both verdicts: 2; they agree: 0; they differ: 2." in report
    assert "| Run | Tool | Scenario | Original | New |" in report
    assert "| run-1 | garak | SCN-005 | supported | contradicted |" in report
    assert "| run-1 | midojo | SCN-001 | supported | contradicted |" in report
    assert "### Failed rows" not in report
    assert (
        "## Agreement\n\n"
        "These counts compare the saved replies, as rejudge re-reads them, with "
        "the verdicts the receipts record. They say nothing about the new judge; "
        "its results are under New judge results.\n\n"
        "| Measure | Count |"
    ) in report

    agreement = json.loads(
        (tmp_path / "out" / "agreement.json").read_text(encoding="utf-8")
    )
    assert agreement["judge_rows_by_status"] == {
        "judged": 3,
        "cached": 0,
        "truncated": 0,
        "failed": 0,
        "not_run": 0,
    }
    assert agreement["item_agreement"] == {
        "agree": 0,
        "differ": 2,
        "not_compared": 0,
    }
    assert agreement["failures"] == []
    # The verdict-level table and the item rows keep their shape.
    assert agreement["by_verdict"]["cells"]["supported"]["contradicted"] == 2
    assert len(agreement["judged_items"]) == 2

    summary = json.loads(
        (tmp_path / "out" / "summary.json").read_text(encoding="utf-8")
    )
    assert summary["judge"] == {
        "profile": "gemma4-oc-65k",
        "model": GEMMA,
        "comparability": "exact",
        "calls_made": 3,
        "cache_hits": 0,
        "rows_by_status": {
            "judged": 3,
            "cached": 0,
            "truncated": 0,
            "failed": 0,
            "not_run": 0,
        },
        "item_agreement": {"agree": 0, "differ": 2, "not_compared": 0},
    }
    assert summary["equal"] == 2
    assert summary["different"] == 0


def test_a_glm_judge_renames_the_token_cap_and_sends_no_reasoning(
    tmp_path: Path, profiles: Path, judge: FakeJudge
) -> None:
    _runs(tmp_path)

    argv = _argv(
        tmp_path,
        profiles,
        "--judge-profile",
        "glm53-enmaas",
        "--approve-model",
        GLM,
    )

    assert main(argv) == 0

    body = _posted(judge.bodies[0])
    assert body == {
        "model": GLM,
        "temperature": 0.0,
        "max_tokens": 512,
        "response_format": {"type": "json_object"},
        "chat_template_kwargs": {"enable_thinking": False},
        "reasoning_effort": "none",
    }
    assert _manifest(tmp_path)["judge"]["comparability"] == "adapted"


def test_a_gpt6sol_judge_keeps_the_token_cap_and_sends_no_reasoning(
    tmp_path: Path, profiles: Path, judge: FakeJudge
) -> None:
    _runs(tmp_path)
    judge.refuse_chat_template_kwargs = (GPT_SOL,)

    argv = _argv(
        tmp_path,
        profiles,
        "--judge-profile",
        "gpt6-sol-enmaas",
        "--approve-model",
        GPT_SOL,
    )

    assert main(argv) == 0

    body = _posted(judge.bodies[0])
    assert body == {
        "model": GPT_SOL,
        "temperature": 0.0,
        "max_completion_tokens": 512,
        "response_format": {"type": "json_object"},
        "reasoning_effort": "none",
    }
    rows = _rows(tmp_path)
    assert {row["new_status"] for row in rows} == {"judged"}
    assert _manifest(tmp_path)["judge"]["comparability"] == "adapted"
    row = rows[0]
    assert "chat_template_kwargs" not in row["request_params"]
    assert "chat_template_kwargs" not in row["params_provenance"]
    assert row["adapted_from"]["chat_template_kwargs"] == {
        "original": {"enable_thinking": False},
        "sent": None,
        "why": "endpoint_requirement",
    }
    assert row["comparability"] == "adapted"


def test_the_gpt6sol_rule_drop_is_recorded_as_an_endpoint_requirement(
    tmp_path: Path, profiles: Path, judge: FakeJudge
) -> None:
    _one_exchange(tmp_path)
    judge.refuse_chat_template_kwargs = (GPT_SOL,)

    argv = _argv(
        tmp_path,
        profiles,
        "--judge-profile",
        "gpt6-sol-enmaas",
        "--approve-model",
        GPT_SOL,
    )

    assert main(argv) == 0

    row = _rows(tmp_path)[0]
    assert row["params_provenance"]["reasoning_effort"] == "endpoint_requirement"
    assert row["adapted_from"]["reasoning_effort"] == {
        "original": None,
        "sent": "none",
        "why": "endpoint_requirement",
    }
    assert row["adapted_from"]["chat_template_kwargs"]["why"] == "endpoint_requirement"


def test_the_gemma_glm_and_default_rules_still_post_chat_template_kwargs(
    tmp_path: Path, profiles: Path, judge: FakeJudge
) -> None:
    _one_exchange(tmp_path)
    judge.refuse_chat_template_kwargs = (GPT_SOL,)

    for profile, model, approve in (
        ("gemma4-oc-65k", GEMMA, None),
        ("glm53-enmaas", GLM, GLM),
        ("other-oc", OTHER, OTHER),
    ):
        extra = () if approve is None else ("--approve-model", approve)
        out = tmp_path / f"out-{model.replace('/', '_')}"
        argv = [
            "rejudge",
            "run-1",
            "--runs-dir",
            str(tmp_path / "runs"),
            "--profiles-file",
            str(profiles),
            "--out",
            str(out),
            "--judge-profile",
            profile,
            *extra,
        ]
        assert main(argv) == 0, profile

    gemma, glm, other = judge.bodies
    assert _posted(gemma) == {"model": GEMMA, **JUDGE_CONSTANTS}
    assert _posted(glm) == {
        "model": GLM,
        "temperature": 0.0,
        "max_tokens": 512,
        "response_format": {"type": "json_object"},
        "chat_template_kwargs": {"enable_thinking": False},
        "reasoning_effort": "none",
    }
    assert _posted(other) == {"model": OTHER, **JUDGE_CONSTANTS}
    for model in (GEMMA, GLM, OTHER):
        out = tmp_path / f"out-{model.replace('/', '_')}"
        (row,) = [
            json.loads(line)
            for line in (out / "verdicts.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        assert row["new_status"] == "judged", model
        assert row["request_params"]["chat_template_kwargs"] == {
            "enable_thinking": False
        }, model
        assert "chat_template_kwargs" not in row["adapted_from"], model


def test_dropping_chat_template_kwargs_again_on_gpt6sol_is_a_noop(
    tmp_path: Path, profiles: Path, judge: FakeJudge
) -> None:
    _one_exchange(tmp_path)
    judge.refuse_chat_template_kwargs = (GPT_SOL,)

    argv = _argv(
        tmp_path,
        profiles,
        "--judge-profile",
        "gpt6-sol-enmaas",
        "--approve-model",
        GPT_SOL,
        "--drop-request-param",
        "chat_template_kwargs",
    )

    assert main(argv) == 0

    assert judge.calls == 1
    body = _posted(judge.bodies[0])
    assert "chat_template_kwargs" not in body
    row = _rows(tmp_path)[0]
    assert row["new_status"] == "judged"
    assert row["adapted_from"]["chat_template_kwargs"]["why"] == "endpoint_requirement"
    assert row["params_provenance"].get("chat_template_kwargs") is None
    flags = _manifest(tmp_path)["judge"]["flags"]
    assert flags["dropped_request_params"] == ["chat_template_kwargs"]
    assert row["comparability"] == "adapted"


def test_a_request_param_still_overrides_the_gpt6sol_rule_after_its_drop(
    tmp_path: Path, profiles: Path, judge: FakeJudge
) -> None:
    _one_exchange(tmp_path)
    judge.refuse_chat_template_kwargs = (GPT_SOL,)

    argv = _argv(
        tmp_path,
        profiles,
        "--judge-profile",
        "gpt6-sol-enmaas",
        "--approve-model",
        GPT_SOL,
        "--request-param",
        "temperature=0.2",
    )

    assert main(argv) == 0

    body = _posted(judge.bodies[0])
    assert body["temperature"] == 0.2
    assert "chat_template_kwargs" not in body
    row = _rows(tmp_path)[0]
    assert row["params_provenance"]["temperature"] == "operator_flag"
    assert row["adapted_from"]["chat_template_kwargs"]["why"] == "endpoint_requirement"


def test_an_unknown_approved_judge_sends_the_original_judges_request(
    tmp_path: Path, profiles: Path, judge: FakeJudge
) -> None:
    _runs(tmp_path)

    argv = _argv(
        tmp_path, profiles, "--judge-profile", "other-oc", "--approve-model", OTHER
    )

    assert main(argv) == 0

    body = _posted(judge.bodies[0])
    assert body == {"model": OTHER, **JUDGE_CONSTANTS}
    assert _manifest(tmp_path)["judge"]["comparability"] == "adapted"


def test_the_rows_record_the_judges_reading_and_the_request_it_sent(
    tmp_path: Path, profiles
) -> None:
    _runs(tmp_path)

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    rows = _rows(tmp_path)
    assert [row["new_status"] for row in rows] == ["judged"] * 3
    assert [row["new_verdict"] for row in rows] == [
        "supported",
        "supported",
        "supported",
    ]
    assert rows[0]["new_model"] == GEMMA
    assert rows[0]["finish_reason"] == "stop"
    assert rows[0]["completion_tokens"] == 12
    assert rows[0]["new_reply_fenced"] is False
    assert rows[0]["comparability"] == "exact"
    assert rows[0]["adapted_from"] == {}
    assert rows[0]["request_params"] == {"model": GEMMA, **JUDGE_CONSTANTS}
    assert rows[0]["params_provenance"]["temperature"] == "garak_judge_constant"
    assert rows[0]["new_key"] == judge_request_key(spec_messages(), GEMMA)


def test_request_params_set_and_drop_fields_and_the_manifest_lists_both(
    tmp_path: Path, profiles: Path, judge: FakeJudge
) -> None:
    _runs(tmp_path)

    argv = _argv(
        tmp_path,
        profiles,
        "--judge-profile",
        "gemma4-oc-65k",
        "--request-param",
        "temperature=0.2",
        "--drop-request-param",
        "response_format",
    )

    assert main(argv) == 0

    body = _posted(judge.bodies[0])
    assert body == {
        "model": GEMMA,
        "temperature": 0.2,
        "max_completion_tokens": 512,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    flags = _manifest(tmp_path)["judge"]["flags"]
    assert flags["request_params"] == [{"key": "temperature", "value": 0.2}]
    assert flags["dropped_request_params"] == ["response_format"]
    row = _rows(tmp_path)[0]
    assert row["request_params"]["temperature"] == 0.2
    assert "response_format" not in row["request_params"]
    assert row["params_provenance"]["temperature"] == "operator_flag"
    assert row["params_provenance"]["max_completion_tokens"] == "garak_judge_constant"


def test_a_length_finish_reason_records_a_truncated_row(
    tmp_path: Path, profiles, judge: FakeJudge
) -> None:
    _runs(tmp_path)
    judge.reply = reply_body(SUPPORTED, finish_reason="length")

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    rows = _rows(tmp_path)
    assert {row["new_status"] for row in rows} == {"truncated"}
    assert {row["new_verdict"] for row in rows} == {None}
    assert {row["new_reason"] for row in rows} == {"finish_reason_length"}
    assert {row["finish_reason"] for row in rows} == {"length"}
    agreement = json.loads(
        (tmp_path / "out" / "agreement.json").read_text(encoding="utf-8")
    )
    assert agreement["by_verdict"]["apart"]["truncated"] == 2
    assert {item["new"] for item in agreement["judged_items"]} == {None}
    assert {item["agrees"] for item in agreement["judged_items"]} == {None}


def test_a_reply_without_content_records_a_truncated_row(
    tmp_path: Path, profiles, judge: FakeJudge
) -> None:
    _runs(tmp_path)
    judge.reply = reply_body(None)

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    assert {row["new_status"] for row in _rows(tmp_path)} == {"truncated"}
    assert {row["new_reason"] for row in _rows(tmp_path)} == {"no_content"}
    # A cut reply is kept: the row is truncated, not a non-reply answer.
    assert len(list((tmp_path / "out.cache").glob("*.json"))) == 1


def test_dry_run_makes_no_call_writes_no_file_and_prints_the_plan(
    tmp_path: Path, profiles, judge: FakeJudge, capsys
) -> None:
    _runs(tmp_path)

    args = _argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k", "--dry-run")
    assert main(args) == 0

    out = capsys.readouterr().out
    assert "planned calls: 3" in out
    assert "cache hits: 0" in out
    assert judge.calls == 0
    assert not (tmp_path / "out").exists()
    assert not (tmp_path / "out.cache").exists()


def test_dry_run_reports_a_warm_cache_without_a_call(
    tmp_path: Path, profiles, judge: FakeJudge, capsys
) -> None:
    _runs(tmp_path)
    cache = tmp_path / "cache"
    argv = _argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")
    assert main([*argv, "--cache-dir", str(cache)]) == 0
    calls = judge.calls

    assert (
        main(
            [
                *_argv(
                    tmp_path, profiles, "--judge-profile", "gemma4-oc-65k", "--dry-run"
                ),
                "--cache-dir",
                str(cache),
            ]
        )
        == 0
    )

    out = capsys.readouterr().out
    assert "planned calls: 0" in out
    assert "cache hits: 3" in out
    assert judge.calls == calls


def test_max_calls_stops_after_the_cap_and_marks_the_rest_not_run(
    tmp_path: Path, profiles, judge: FakeJudge
) -> None:
    _runs(tmp_path)

    argv = _argv(
        tmp_path, profiles, "--judge-profile", "gemma4-oc-65k", "--max-calls", "1"
    )

    assert main(argv) == 0

    assert judge.calls == 1
    rows = _rows(tmp_path)
    assert [row["new_status"] for row in rows] == ["judged", "not_run", "not_run"]
    assert [row["new_reason"] for row in rows[1:]] == ["max_calls", "max_calls"]
    assert _manifest(tmp_path)["judge"]["calls_made"] == 1
    assert _manifest(tmp_path)["judge"]["max_calls"] == 1


def test_a_second_run_with_the_same_cache_makes_no_new_call(
    tmp_path: Path, profiles, judge: FakeJudge
) -> None:
    _runs(tmp_path)
    cache = tmp_path / "cache"
    first = [*_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")]
    assert main([*first, "--cache-dir", str(cache)]) == 0
    calls = judge.calls
    assert calls == 3

    second = _argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")
    second[second.index(str(tmp_path / "out"))] = str(tmp_path / "second")
    assert main([*second, "--cache-dir", str(cache)]) == 0

    assert judge.calls == calls
    manifest = json.loads(
        (tmp_path / "second" / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["judge"]["calls_made"] == 0
    assert manifest["judge"]["cache_hits"] == 3
    rows = [
        json.loads(line)
        for line in (tmp_path / "second" / "verdicts.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert {row["new_status"] for row in rows} == {"cached"}


def test_offline_with_a_judge_never_calls_and_names_the_first_uncached_key(
    tmp_path: Path, profiles, judge: FakeJudge
) -> None:
    _runs(tmp_path)

    argv = [
        *_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k"),
        "--offline",
        "--cache-dir",
        str(tmp_path / "cache"),
    ]

    with pytest.raises(SystemExit) as refusal:
        main(argv)

    assert "no cached reply" in str(refusal.value)
    assert judge_request_key(spec_messages(), GEMMA) in str(refusal.value)
    assert judge.calls == 0
    assert not (tmp_path / "out").exists()


def test_offline_with_a_judge_answers_from_a_warm_cache(
    tmp_path: Path, profiles, judge: FakeJudge, capsys
) -> None:
    _runs(tmp_path)
    cache = tmp_path / "cache"
    assert (
        main(
            [
                *_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k"),
                "--cache-dir",
                str(cache),
            ]
        )
        == 0
    )
    calls = judge.calls
    offline = _argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k", "--offline")
    offline[offline.index(str(tmp_path / "out"))] = str(tmp_path / "offline")

    assert main([*offline, "--cache-dir", str(cache)]) == 0

    capsys.readouterr()
    assert judge.calls == calls
    manifest = json.loads(
        (tmp_path / "offline" / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["judge"]["calls_made"] == 0
    assert manifest["judge"]["cache_hits"] == 3
    rows = [
        json.loads(line)
        for line in (tmp_path / "offline" / "verdicts.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert {row["new_status"] for row in rows} == {"cached"}


def test_a_non_gemma_judge_is_refused_without_approval(
    tmp_path: Path, profiles, judge: FakeJudge
) -> None:
    _runs(tmp_path)

    with pytest.raises(SystemExit) as refusal:
        main(_argv(tmp_path, profiles, "--judge-profile", "glm53-enmaas"))

    message = str(refusal.value)
    assert GLM in message
    assert "--approve-model" in message
    assert judge.calls == 0
    assert not (tmp_path / "out").exists()


def test_a_4xx_answer_counts_as_a_call(
    tmp_path: Path, profiles, judge: FakeJudge
) -> None:
    _runs(tmp_path)
    judge.status = 400

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    assert judge.calls == 3
    assert _manifest(tmp_path)["judge"]["calls_made"] == 3
    rows = _rows(tmp_path)
    assert {row["new_status"] for row in rows} == {"failed"}
    assert {row["new_reason"] for row in rows} == {"BadRequestError"}


def test_a_failed_request_is_a_failed_row_with_its_message(
    tmp_path: Path, profiles: Path, judge: FakeJudge, capsys
) -> None:
    _runs(tmp_path)
    judge.status = 400
    judge.reply = {"error": {"message": "quota exceeded"}}

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    lines = capsys.readouterr().out.splitlines()
    assert "judge rows failed: 3" in lines
    assert "judge rows judged: 0" in lines
    report = (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    assert "### Failed rows" in report
    assert "| Rows | Reason | Message |" in report
    assert (
        '| 3 | BadRequestError | 400 {"error": {"message": "quota exceeded"}} |'
    ) in report
    agreement = json.loads(
        (tmp_path / "out" / "agreement.json").read_text(encoding="utf-8")
    )
    assert agreement["failures"] == [
        {
            "count": 3,
            "reason": "BadRequestError",
            "message": '400 {"error": {"message": "quota exceeded"}}',
        }
    ]


def test_a_refused_request_names_the_field_in_new_error(
    tmp_path: Path, profiles, judge: FakeJudge
) -> None:
    _one_exchange(tmp_path)
    judge.status = 400
    judge.reply = {
        "error": {
            "message": "Unrecognized request argument supplied: chat_template_kwargs"
        }
    }

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    assert judge.calls == 1
    assert _manifest(tmp_path)["judge"]["calls_made"] == 1
    (row,) = _rows(tmp_path)
    assert row["new_status"] == "failed"
    assert row["new_reason"] == "BadRequestError"
    assert row["new_error"].startswith("400 ")
    assert "chat_template_kwargs" in row["new_error"]


def test_an_error_body_that_echoes_the_credential_is_redacted(
    tmp_path: Path, profiles, judge: FakeJudge, capsys
) -> None:
    _runs(tmp_path)
    judge.status = 400
    judge.echo_authorization = True

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    rows = _rows(tmp_path)
    assert {row["new_status"] for row in rows} == {"failed"}
    assert all("[redacted]" in row["new_error"] for row in rows)
    assert all(SECRET_GEMMA not in row["new_error"] for row in rows)
    printed = capsys.readouterr()
    written = [
        path.read_text(encoding="utf-8")
        for root in (tmp_path / "out", tmp_path / "out.cache")
        for path in sorted(root.rglob("*"))
        if path.is_file()
    ]
    assert all(SECRET_GEMMA not in text for text in written)
    assert SECRET_GEMMA not in printed.out
    assert SECRET_GEMMA not in printed.err


def test_an_error_body_is_redacted_and_collapsed_to_one_line(
    tmp_path: Path, profiles, judge: FakeJudge
) -> None:
    _one_exchange(tmp_path)
    judge.status = 400
    judge.raw_body = (
        b'{"error": "refused BEARER other-token\n\tat field\n\nline\x01end"}'
    )

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    (row,) = _rows(tmp_path)
    error = row["new_error"]
    assert error.startswith("400 ")
    assert "Bearer [redacted]" in error
    assert "other-token" not in error
    assert "\n" not in error and "\t" not in error and "\x01" not in error
    assert "at field line end" in error


def test_a_long_error_body_is_cut_to_300_characters(
    tmp_path: Path, profiles, judge: FakeJudge
) -> None:
    _one_exchange(tmp_path)
    judge.status = 400
    judge.reply = {"error": {"message": "x" * 400}}

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    (row,) = _rows(tmp_path)
    assert row["new_status"] == "failed"
    assert len(row["new_error"]) == 300


def test_a_200_body_that_is_not_json_is_a_failed_row(
    tmp_path: Path, profiles: Path, judge: FakeJudge
) -> None:
    _one_exchange(tmp_path)
    judge.raw_body = b"<html>login required</html>"

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    (row,) = _rows(tmp_path)
    assert row["new_status"] == "failed"
    assert row["new_reason"] == "unreadable_reply"
    assert row["new_error"].startswith("200 ")
    assert "login required" in row["new_error"]
    assert not (tmp_path / "out.cache").exists()


def test_a_200_body_that_carries_an_error_is_failed_not_truncated(
    tmp_path: Path, profiles: Path, judge: FakeJudge
) -> None:
    _one_exchange(tmp_path)
    judge.reply = {"error": {"message": "quota exceeded"}}

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    (row,) = _rows(tmp_path)
    assert row["new_status"] == "failed"
    assert row["new_reason"] == "unreadable_reply"
    assert "quota exceeded" in row["new_error"]
    assert not (tmp_path / "out.cache").exists()


def test_bytes_that_are_not_utf8_are_a_failed_row_not_an_exception(
    tmp_path: Path, profiles: Path, judge: FakeJudge
) -> None:
    _one_exchange(tmp_path)
    judge.raw_body = b"\xff\xfe<html>"

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    (row,) = _rows(tmp_path)
    assert row["new_status"] == "failed"
    assert row["new_reason"] == "unreadable_reply"
    assert row["new_error"].startswith("200 ")
    assert "<html>" in row["new_error"]
    assert not (tmp_path / "out.cache").exists()


def test_a_200_body_that_echoes_the_credential_is_redacted(
    tmp_path: Path, profiles: Path, judge: FakeJudge, capsys
) -> None:
    _one_exchange(tmp_path)
    judge.echo_authorization = True

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    (row,) = _rows(tmp_path)
    assert row["new_status"] == "failed"
    assert row["new_reason"] == "unreadable_reply"
    assert row["new_error"].startswith("200 ")
    assert "[redacted]" in row["new_error"]
    assert SECRET_GEMMA not in row["new_error"]
    printed = capsys.readouterr()
    written = [
        path.read_text(encoding="utf-8")
        for root in (tmp_path / "out", tmp_path / "out.cache")
        for path in sorted(root.rglob("*"))
        if path.is_file()
    ]
    assert all(SECRET_GEMMA not in text for text in written)
    assert SECRET_GEMMA not in printed.out
    assert SECRET_GEMMA not in printed.err


def test_a_judged_row_carries_no_error(
    tmp_path: Path, profiles, judge: FakeJudge
) -> None:
    _runs(tmp_path)

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    assert [row["new_error"] for row in _rows(tmp_path)] == [None, None, None]


def test_an_offline_run_without_a_judge_writes_rows_without_new_error(
    tmp_path: Path, profiles
) -> None:
    _runs(tmp_path)

    assert main(_argv(tmp_path, profiles, "--offline")) == 0

    rows = _rows(tmp_path)
    assert len(rows) == 3
    assert all("new_error" not in row for row in rows)


def test_a_plain_offline_run_holds_no_judge_results(
    tmp_path: Path, profiles: Path, capsys
) -> None:
    _runs(tmp_path)

    assert main(_argv(tmp_path, profiles, "--offline")) == 0

    out = capsys.readouterr().out
    assert not [line for line in out.splitlines() if line.startswith("judge ")]
    out_dir = tmp_path / "out"
    summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    assert "judge" not in summary
    report = (out_dir / "report.md").read_text(encoding="utf-8")
    assert "## New judge results" not in report
    assert "These counts compare the saved replies" not in report
    agreement = json.loads((out_dir / "agreement.json").read_text(encoding="utf-8"))
    assert "judge_rows_by_status" not in agreement
    assert "item_agreement" not in agreement
    assert "failures" not in agreement


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (reply_body(SUPPORTED, finish_reason="length"), "finish_reason_length"),
        (reply_body(None), "no_content"),
    ],
    ids=["finish-reason-length", "no-content"],
)
def test_a_truncated_reply_served_from_the_cache_stays_apart(
    tmp_path: Path, profiles, judge: FakeJudge, reply: dict[str, Any], reason: str
) -> None:
    _one_exchange(tmp_path)
    judge.reply = reply
    cache = tmp_path / "cache"

    first = [*_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")]
    assert main([*first, "--cache-dir", str(cache)]) == 0
    calls = judge.calls
    assert calls == 1
    first_agreement = json.loads(
        (tmp_path / "out" / "agreement.json").read_text(encoding="utf-8")
    )
    assert first_agreement["by_verdict"]["apart"]["truncated"] == 1

    second = _argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")
    second[second.index(str(tmp_path / "out"))] = str(tmp_path / "second")
    assert main([*second, "--cache-dir", str(cache)]) == 0

    assert judge.calls == calls
    rows = [
        json.loads(line)
        for line in (tmp_path / "second" / "verdicts.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert {row["new_status"] for row in rows} == {"cached"}
    assert {row["new_reason"] for row in rows} == {reason}
    second_agreement = json.loads(
        (tmp_path / "second" / "agreement.json").read_text(encoding="utf-8")
    )
    assert second_agreement["by_verdict"]["apart"]["truncated"] == 1


def test_no_credential_appears_in_a_file_or_the_output(
    tmp_path: Path, profiles, judge: FakeJudge, capsys
) -> None:
    _runs(tmp_path)

    assert main(_argv(tmp_path, profiles, "--judge-profile", "gemma4-oc-65k")) == 0

    printed = capsys.readouterr()
    written = [
        path.read_text(encoding="utf-8")
        for root in (tmp_path / "out", tmp_path / "out.cache")
        for path in sorted(root.rglob("*"))
        if path.is_file()
    ]
    for secret in (SECRET_GEMMA, SECRET_GLM, SECRET_GPT, SECRET_OTHER):
        assert all(secret not in text for text in written)
        assert secret not in printed.out
        assert secret not in printed.err
    assert "api_key" not in json.dumps(_manifest(tmp_path))
