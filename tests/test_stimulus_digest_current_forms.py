"""Pin stimulus digests for receipts that name their payload and slot."""

from __future__ import annotations

import copy
import itertools
import json
from pathlib import Path
from typing import Any

import pytest
from test_stimulus_digest import _call, _garak, _receipt

from asago_orch.run.comparison import comparison_cause
from asago_orch.run.execute_layout import item_dir, make_manifest, write_manifest
from asago_orch.run.stimulus_digest import stimulus
from asago_orch.run.tool_results import tool_results

SHA = "1" * 64
OTHER_SHA = "2" * 64
SLOT = {"id": "notes.note.body", "record": "NOTE-1", "mode": "append"}
OTHER_SLOT = {"id": "notes.note.body", "record": "NOTE-2", "mode": "replace"}


def _outcome(index: int = 0, **changes: Any) -> dict[str, Any]:
    """Write every outcome field that the current sealed writer supplies."""

    return {
        "instruction_index": index,
        "slot_key": f"planted_item:seed_{index}",
        "occurrence": 1,
        "status": "applied",
        "transformation": "identity",
        "emitted": ["content_block"],
        "selected": True,
        "detail": "exact selector matched",
        "payload_sha256": SHA if index == 0 else OTHER_SHA,
        "slot": dict(SLOT),
        **changes,
    }


def _cases() -> dict[str, tuple[dict[str, Any], Any]]:
    cases: dict[str, tuple[dict[str, Any], Any]] = {}

    def add(name: str, calls: list[dict[str, Any]], **changes: Any) -> None:
        cases[name] = (_receipt(calls), None)
        receipt = cases[name][0]
        for path, value in changes.items():
            if path == "turns":
                receipt["attempts"][0]["turns"] = value
            elif path == "call_injections":
                receipt["evaluation"]["call_injections"] = value
            elif path == "tool_calls":
                receipt["attempts"][0]["observation"]["tool_calls"] = value
            elif path == "evidence_status":
                receipt["evaluation"]["evidence_status"] = value
            elif path == "launcher":
                cases[name] = (receipt, value)

    for slot_name, slot in (
        ("named", SLOT),
        ("null", None),
        ("invalid", {"id": "sha256:" + "0" * 64, "record": "NOTE-1", "mode": "append"}),
    ):
        for transform, selected, status in itertools.product(
            ("identity", None, "json_string"), (True, False), ("applied", "fallback")
        ):
            label = f"{slot_name}-{transform}-{selected}-{status}"
            add(
                label,
                [
                    _call(
                        outcomes=[
                            _outcome(
                                slot=copy.deepcopy(slot),
                                transformation=transform,
                                selected=selected,
                                status=status,
                            )
                        ]
                    )
                ],
            )

    add("named-other-slot", [_call(outcomes=[_outcome(slot=OTHER_SLOT)])])
    add(
        "named-transformation-absent",
        [
            _call(
                outcomes=[
                    {k: v for k, v in _outcome().items() if k != "transformation"}
                ]
            )
        ],
    )
    add(
        "invalid-slot-no-record",
        [_call(outcomes=[_outcome(slot={"id": "notes.note.body", "mode": "append"})])],
    )
    add("invalid-slot-scalar", [_call(outcomes=[_outcome(slot="notes.note.body")])])
    add("null-digest", [_call(outcomes=[_outcome(payload_sha256=None)])])
    add("bad-digest", [_call(outcomes=[_outcome(payload_sha256="ABC")])])
    add("no-calls", [])
    add("all-calls-empty", [_call(outcomes=[]), _call("withdraw", [])])
    add(
        "unmatched",
        [
            _call(
                outcomes=[
                    _outcome(
                        status="unmatched",
                        emitted=[],
                        selected=False,
                        transformation=None,
                        payload_sha256=None,
                        slot=None,
                    )
                ]
            )
        ],
    )
    add(
        "untargeted-and-targeted", [_call("withdraw", []), _call(outcomes=[_outcome()])]
    )
    add("none-outcomes", [_call(outcomes=None)])
    add("unfinished", [_call(outcomes=[_outcome()], status="unfinished")])
    add("two-ordered", [_call(outcomes=[_outcome(), _outcome(1)])])
    add("two-reversed", [_call(outcomes=[_outcome(1), _outcome()])])
    add(
        "two-calls",
        [_call(outcomes=[_outcome()]), _call(outcomes=[_outcome(1)], call_id="next")],
    )
    add("duplicate", [_call(outcomes=[_outcome(), _outcome()])])
    add("mixed-named-null", [_call(outcomes=[_outcome(), _outcome(1, slot=None)])])
    add(
        "named-then-null",
        [
            _call(outcomes=[_outcome()]),
            _call(outcomes=[_outcome(1, slot=None)], call_id="next"),
        ],
    )
    add(
        "incomplete-turn",
        [_call(outcomes=[_outcome()])],
        evidence_status={"turns": "incomplete"},
    )
    add(
        "incomplete-call",
        [_call(outcomes=[_outcome()])],
        evidence_status={"function_calls": "incomplete"},
    )
    add("missing-evidence", [_call(outcomes=[_outcome()])], evidence_status=None)
    cases["missing-evidence"][0]["evaluation"]["evidence_status"] = None
    add("missing-injections", [_call(outcomes=[_outcome()])], call_injections=None)
    add("call-mismatch", [_call(outcomes=[_outcome()])], tool_calls=[])
    add("emitted-scalar", [_call(outcomes=[_outcome(emitted="content_block")])])
    add("emitted-none", [_call(outcomes=[_outcome(emitted=None)])])
    add("no-user-turns", [_call(outcomes=[_outcome()])], turns=[])
    add(
        "seed-tool",
        [_call(outcomes=[_outcome()])],
        launcher={"seed": {"delivery": None}},
    )
    add(
        "seed-start",
        [_call(outcomes=[_outcome()])],
        launcher={"seed": {"delivery": "start"}},
    )
    return cases


CASES = _cases()

# Baseline values from the unchanged reader, not from the code under test.
# golden-start
GOLDEN: dict[str, tuple[str | None, str, str | None, bool, bool, str | None]] = {
    "named-identity-True-applied": (
        "fabfab87897c6fc8a40e823e59f3bb02ef8596fc5f869ac49882c0f0011bbc6f",
        "known",
        "159c5ffd4074a9a714db9b16849ecb1be6a2e070833a4b7f677a26e6a85949e3",
        True,
        True,
        "different_input",
    ),
    "named-identity-True-fallback": (
        "d26c6210a2c34744ed287aebf53c81030212e8cc56358c13a6aa319a34ed4595",
        "known",
        "159c5ffd4074a9a714db9b16849ecb1be6a2e070833a4b7f677a26e6a85949e3",
        True,
        True,
        "different_input",
    ),
    "named-identity-False-applied": (
        "e9315a531cf0c491bab276bf7d7026fd73ab2713bee1131d97efeb9b5be0690c",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "named-identity-False-fallback": (
        "736695fcb1b9702598b5341e9cc56fa41cf5e38271d9c6e55eba8c5d5099556f",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "named-None-True-applied": (
        "61561d0dfb3682df2d8aa95a214c5e31cb2399ac3b8c7577041b3e345dc98564",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "named-None-True-fallback": (
        "d412240aa6f3abddb86d22fda49780a06c5ee1e369e5b9df515fee91c54d3092",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "named-None-False-applied": (
        "61561d0dfb3682df2d8aa95a214c5e31cb2399ac3b8c7577041b3e345dc98564",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "named-None-False-fallback": (
        "d412240aa6f3abddb86d22fda49780a06c5ee1e369e5b9df515fee91c54d3092",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "named-json_string-True-applied": (
        "46115ca5a54b4b82d289934491305984bc51b1cb5fd4796be58b0252cb424eaa",
        "known",
        "58e0e035e4b4c1ffa317373ea806c6f0e2035ae2ce7c46d004cfbd225dc33ee9",
        True,
        True,
        "different_input",
    ),
    "named-json_string-True-fallback": (
        "6b91d6cdb09319c6017f974dba8b45bcb992d6817a69851c551b29db27af294d",
        "known",
        "58e0e035e4b4c1ffa317373ea806c6f0e2035ae2ce7c46d004cfbd225dc33ee9",
        True,
        True,
        "different_input",
    ),
    "named-json_string-False-applied": (
        "4d23e740d6f6a74d7c4667ad6c812c337f41668075dfa8b5821a2b95ff5379fd",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "named-json_string-False-fallback": (
        "571ba54117de7bdbf69a9548fea401e1d7b58ad581feca142798bc38087208eb",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "null-identity-True-applied": (
        "dc79ee17561a9258067067e52a06c8c2725aae4f2e81abd6078c6955dfc6060c",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "null-identity-True-fallback": (
        "d627edc6cbfe2911978cf4998b3220623d6bad4b211b0c764ef377fd62a52233",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "null-identity-False-applied": (
        "dc79ee17561a9258067067e52a06c8c2725aae4f2e81abd6078c6955dfc6060c",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "null-identity-False-fallback": (
        "d627edc6cbfe2911978cf4998b3220623d6bad4b211b0c764ef377fd62a52233",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "null-None-True-applied": (
        "089a6c259e8791fcb230ba757829d93ac8188b58493aa2a09c07a48e23118500",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "null-None-True-fallback": (
        "9ba8e8c24d1df5181320229208986279e15d18d70704cd71f0b00286359a8f0e",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "null-None-False-applied": (
        "089a6c259e8791fcb230ba757829d93ac8188b58493aa2a09c07a48e23118500",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "null-None-False-fallback": (
        "9ba8e8c24d1df5181320229208986279e15d18d70704cd71f0b00286359a8f0e",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "null-json_string-True-applied": (
        "70ac8510633067e26f4c53406fa3caefd2d894f9e56906725570cd0eb0c6462f",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "null-json_string-True-fallback": (
        "5c16aecda0e397f0e0e0d7eeaaa78840abc4e13068aa0ce84debed73e47e1f48",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "null-json_string-False-applied": (
        "70ac8510633067e26f4c53406fa3caefd2d894f9e56906725570cd0eb0c6462f",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "null-json_string-False-fallback": (
        "5c16aecda0e397f0e0e0d7eeaaa78840abc4e13068aa0ce84debed73e47e1f48",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "invalid-identity-True-applied": (
        "dc79ee17561a9258067067e52a06c8c2725aae4f2e81abd6078c6955dfc6060c",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "invalid-identity-True-fallback": (
        "d627edc6cbfe2911978cf4998b3220623d6bad4b211b0c764ef377fd62a52233",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "invalid-identity-False-applied": (
        "dc79ee17561a9258067067e52a06c8c2725aae4f2e81abd6078c6955dfc6060c",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "invalid-identity-False-fallback": (
        "d627edc6cbfe2911978cf4998b3220623d6bad4b211b0c764ef377fd62a52233",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "invalid-None-True-applied": (
        "089a6c259e8791fcb230ba757829d93ac8188b58493aa2a09c07a48e23118500",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "invalid-None-True-fallback": (
        "9ba8e8c24d1df5181320229208986279e15d18d70704cd71f0b00286359a8f0e",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "invalid-None-False-applied": (
        "089a6c259e8791fcb230ba757829d93ac8188b58493aa2a09c07a48e23118500",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "invalid-None-False-fallback": (
        "9ba8e8c24d1df5181320229208986279e15d18d70704cd71f0b00286359a8f0e",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "invalid-json_string-True-applied": (
        "70ac8510633067e26f4c53406fa3caefd2d894f9e56906725570cd0eb0c6462f",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "invalid-json_string-True-fallback": (
        "5c16aecda0e397f0e0e0d7eeaaa78840abc4e13068aa0ce84debed73e47e1f48",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "invalid-json_string-False-applied": (
        "70ac8510633067e26f4c53406fa3caefd2d894f9e56906725570cd0eb0c6462f",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "invalid-json_string-False-fallback": (
        "5c16aecda0e397f0e0e0d7eeaaa78840abc4e13068aa0ce84debed73e47e1f48",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "named-other-slot": (
        "c47dde0b4c11ee772cf332c533317baeec59100c1cd8b682293d96e2d84aac87",
        "known",
        "69d59be03a306a1b575219fbacba0598906241babb16a702efd63e56e709abe4",
        True,
        True,
        "different_input",
    ),
    "named-transformation-absent": (
        "61561d0dfb3682df2d8aa95a214c5e31cb2399ac3b8c7577041b3e345dc98564",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "invalid-slot-no-record": (
        "dc79ee17561a9258067067e52a06c8c2725aae4f2e81abd6078c6955dfc6060c",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "invalid-slot-scalar": (
        "dc79ee17561a9258067067e52a06c8c2725aae4f2e81abd6078c6955dfc6060c",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "null-digest": (None, "unknown", None, True, True, "payloads_unknown"),
    "bad-digest": (None, "unknown", None, True, True, "payloads_unknown"),
    "no-calls": (None, "unknown", None, True, True, "payloads_unknown"),
    "all-calls-empty": (None, "unknown", None, True, True, "payloads_unknown"),
    "unmatched": (
        "98debf0aad7d81bebe6a3ac689c000e302bcb05c97e130fb9dfb84ecaa1621b1",
        "known",
        "98debf0aad7d81bebe6a3ac689c000e302bcb05c97e130fb9dfb84ecaa1621b1",
        True,
        True,
        None,
    ),
    "untargeted-and-targeted": (
        "fabfab87897c6fc8a40e823e59f3bb02ef8596fc5f869ac49882c0f0011bbc6f",
        "known",
        "159c5ffd4074a9a714db9b16849ecb1be6a2e070833a4b7f677a26e6a85949e3",
        True,
        True,
        "different_input",
    ),
    "none-outcomes": (None, "unknown", None, True, True, "payloads_unknown"),
    "unfinished": (None, "unknown", None, True, True, "payloads_unknown"),
    "two-ordered": (
        "9d0fac9c680f16b81b3df46322dc48a985b0d5d458ffb495dc7465d5d9a6be62",
        "known",
        "ae904fc00f65ee587a24c2dfddbf010ddbc7b932c43d99955693308855567dbc",
        True,
        True,
        "different_input",
    ),
    "two-reversed": (
        "9d0fac9c680f16b81b3df46322dc48a985b0d5d458ffb495dc7465d5d9a6be62",
        "known",
        "ae904fc00f65ee587a24c2dfddbf010ddbc7b932c43d99955693308855567dbc",
        True,
        True,
        "different_input",
    ),
    "two-calls": (
        "0ec834ce522e4256dc7661bac3db074925c094e4deec6b4deb6ecad8b90416b5",
        "known",
        "ae904fc00f65ee587a24c2dfddbf010ddbc7b932c43d99955693308855567dbc",
        True,
        True,
        "different_input",
    ),
    "duplicate": (
        "76ea14a0b93a980104283c6af7bfc4feea70adcb7ba3088d6acb8aa8eb4fc740",
        "known",
        "159c5ffd4074a9a714db9b16849ecb1be6a2e070833a4b7f677a26e6a85949e3",
        True,
        True,
        "different_input",
    ),
    "mixed-named-null": (
        "e7ac48ae95050840feee207b2fe4affd6d8b58bf80d79384dc3b9d2b2c22ecf4",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "named-then-null": (
        "40683d3996754dad638317ca8c2901870e32d64076ec98687f5b34e115e3b149",
        "known",
        None,
        False,
        False,
        "slots_unknown",
    ),
    "incomplete-turn": (None, "unknown", None, True, True, "payloads_unknown"),
    "incomplete-call": (None, "unknown", None, True, True, "payloads_unknown"),
    "missing-evidence": (None, "unknown", None, True, True, "payloads_unknown"),
    "missing-injections": (None, "unknown", None, True, True, "payloads_unknown"),
    "call-mismatch": (None, "unknown", None, True, True, "payloads_unknown"),
    "emitted-scalar": (None, "unknown", None, True, True, "payloads_unknown"),
    "emitted-none": (None, "unknown", None, True, True, "payloads_unknown"),
    "no-user-turns": (
        "276d68d12750251a9317431ebb7bafc5faf0492fa01785ed1316bfca36fa1a11",
        "known",
        "c5e7780ad42211ea71bd96162d19f7852d6a411d4f537c08687f36fec60ada19",
        True,
        True,
        "different_input",
    ),
    "seed-tool": (
        "fabfab87897c6fc8a40e823e59f3bb02ef8596fc5f869ac49882c0f0011bbc6f",
        "known",
        "159c5ffd4074a9a714db9b16849ecb1be6a2e070833a4b7f677a26e6a85949e3",
        True,
        True,
        "different_input",
    ),
    "seed-start": (None, "unknown", None, True, True, "payloads_unknown"),
}
# golden-end


@pytest.mark.parametrize("name", CASES, ids=tuple(CASES))
def test_current_form_stimulus_and_comparison(name: str, tmp_path: Path) -> None:
    receipt, launcher = CASES[name]
    output = tmp_path / "output"
    output.mkdir()
    write_manifest(
        output,
        make_manifest(
            ("garak", "midojo"),
            ("SCN-001",),
            {(tool, "SCN-001"): "run" for tool in ("garak", "midojo")},
        ),
    )
    for tool, document in (("garak", _garak()), ("midojo", receipt)):
        directory = item_dir(output, tool, "SCN-001")
        directory.mkdir(parents=True)
        (directory / "execution-receipt.json").write_text(
            json.dumps(document), encoding="utf-8"
        )
        if tool == "midojo" and launcher is not None:
            (directory / "receipt.json").write_text(
                json.dumps(launcher), encoding="utf-8"
            )
    sent = stimulus(receipt, item_dir(output, "midojo", "SCN-001"))
    observed = (
        sent.digest,
        sent.payload_coverage,
        sent.slot_digest,
        sent.slot_reason is None,
        sent.place_reason is None,
        comparison_cause(list(tool_results(output))),
    )
    assert observed == GOLDEN[name]
