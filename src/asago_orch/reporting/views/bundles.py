"""The tool bundle panel: what one tool will run for one scenario.

The adapt stage compiles each artifact package into a template per tool
(``adapt/output/<tool>/<SCN>/``), and few people open one: the directory sits on
the machine that ran the pipeline. The scenario trace shows a panel per tool
bundle instead. A panel says which tool and plugins run, how the test is
delivered, what the template sends, how the test decides, and how the tool is
started. The raw JSON of every file stays collapsed below it.

A template has holes that the run fills in later: ``{"$value": key}`` takes a
value only the orchestrator knows (a model name, an endpoint) and
``{"$bundle": path}`` a path inside the concrete bundle. The panel shows them
as names, ``‹key›`` and ``‹bundle›/path``, and never as resolved values. The
braced names of a command (``{tool_python}``, ``{bundle}``, ``{model}``) stay as
written. The raw files keep every hole as the template wrote it.

Each tool has a builder in ``_PANELS`` that picks its fields from the files its
adapter writes; a tool without one gets the generic panel, which reads only the
manifest (``bundle.json``) a bundle adapter writes. MiDojo's adapter writes a
resolved injection spec instead (``injection-spec.json``, or ``episode.json``
for a package compiled before the rename): its panel shows the turns it
sends, where it plants each payload, its check and its runtime. A new tool
adds a builder and changes none of the others.

Only MiDojo's panel shows a runtime, and it shows the one the scenario's
execution receipt records (``Bundle.runtime``), with the receipt's evidence, or
``not recorded``. It never shows the runtime the compiled episode names: that
is what the compile asked for, not the runtime the item ran in. The raw files
still show the episode as written.

Three choices, stated once:

- Environment shows variable names only. A manifest is meant to hold a list of
  names; an entry written as ``NAME=value`` is cut at its first ``=``, and a
  mapping keeps its names and drops its values, in the panel and in the raw
  file alike.
- The panel never shows ``serve.ready_url``. It is a URL template, and what
  a reader needs is the command that starts the service. The raw file still
  holds it as written.
- A literal in a template is the template's own text and is shown as written.
  The panel adds no address and fills none in.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import asago_report_kit as kit
from asago_report_kit import Markup

from asago_orch.reporting.model import Bundle, CapabilityGap
from asago_orch.reporting.readers import (
    BUNDLE_FILE,
    compiled_document,
)
from asago_orch.reporting.views.backbone import tool_name
from asago_orch.reporting.views.package import condition_sentence

VALUE = "$value"
BUNDLE = "$bundle"
CONVERSATION_FILE = "conversation.template.json"
RUN_FILE = "run.template.json"
NOT_STATED = "not stated"
# What the Runtime row says when no execution receipt records a runtime.
NOT_RECORDED = "not recorded"
NO_REASON = "no reason is recorded."
NOT_SHOWN = "‹not shown›"
NO_DECIDER = "The template carries no judge rubric or tool-call condition."
NO_CHECK = "The episode names no security check."
NO_PLANT = "The episode plants nothing."
# The consumer's package envelope, which carries MiDojo's v1 episode and keeps
# the episode's interception, tools and verifiers inside it. The v0 wrapper it
# wrote before (`midojo-episode-v2`) kept them at the document's top level.
PACKAGE_ENVELOPE = "asago-midojo-package-v1"
NAMES_NOTE = (
    "A name in angle quotes, such as ‹judge_url›, stands for a value the run "
    "supplies when it runs the tool. It is never filled in here."
)
_UNSAFE = re.compile(r"[^A-Za-z0-9_.:-]")


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _items(value: Any) -> Sequence[Any]:
    return value if isinstance(value, list) else ()


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _dig(document: Any, *keys: str) -> Any:
    """Return the value at *keys* in nested mappings, or None."""

    for key in keys:
        document = _mapping(document).get(key)
    return document


def _show(value: Any) -> str:
    """Return *value* as text: a string as it is, anything else as JSON."""

    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


# --- the holes ----------------------------------------------------------------------


def _slot(value: Any) -> tuple[str, str] | None:
    """Return ``(marker, argument)`` when *value* is a one-key slot, else None."""

    if isinstance(value, Mapping) and len(value) == 1:
        ((key, argument),) = value.items()
        if key in (VALUE, BUNDLE) and isinstance(argument, str):
            return key, argument
    return None


def placeholder(value: Any) -> Any:
    """Return *value* with each hole named: ``‹key›`` or ``‹bundle›/path``.

    ``{"$value": "judge_url"}`` becomes ``"‹judge_url›"`` and
    ``{"$bundle": "reports"}`` becomes ``"‹bundle›/reports"``, at any depth.
    Only a one-key object is a hole, as the adapters read it. Everything else,
    the braced names of a command included, stays as written.
    """

    if (slot := _slot(value)) is not None:
        marker, argument = slot
        return f"‹{argument}›" if marker == VALUE else f"‹bundle›/{argument}"
    if isinstance(value, Mapping):
        return {key: placeholder(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [placeholder(child) for child in value]
    return value


# --- small pieces -------------------------------------------------------------------


def _code(text: str) -> Markup:
    return Markup(f"<code>{kit.esc(text)}</code>")


def _muted(text: str) -> Markup:
    return Markup(f'<span class="muted">{kit.esc(text)}</span>')


def _note(text: str) -> Markup:
    return Markup(f'<p class="muted small">{kit.esc(text)}</p>')


def _label(text: str) -> Markup:
    return Markup(f'<p class="muted small"><b>{kit.esc(text)}</b></p>')


def _section(label: str, body: Markup) -> Markup:
    return kit.join([_label(label), body]) if body else Markup("")


def _stated(text: str) -> Markup:
    return _code(text) if text else _muted(NOT_STATED)


def _names(value: Any) -> Markup:
    """Return the names in a list (or the keys of a mapping), as code."""

    if isinstance(value, Mapping):
        value = list(value)
    if not isinstance(value, list):
        return _muted(NOT_STATED)
    names = [_code(item) for item in value if isinstance(item, str)]
    return kit.join(names, ", ") if names else _muted("none")


def _variable(name: str) -> str:
    """Return an environment entry's name: ``NAME=value`` is cut at the ``=``."""

    return name.partition("=")[0]


def _environment(value: Any) -> Markup:
    """Return the names of the environment variables, never their values."""

    if isinstance(value, list):
        value = [_variable(item) if isinstance(item, str) else item for item in value]
    return _names(value)


def _paths(value: Any) -> Markup:
    if not isinstance(value, list):
        return _muted(NOT_STATED)
    paths = [_code(item) for item in value if isinstance(item, str)]
    return kit.join(paths, Markup("<br>")) if paths else _muted("none")


def _argument(argument: Any) -> str:
    text = _show(argument)
    return text if text and not any(c.isspace() for c in text) else json.dumps(text)


def _command(argv: Any) -> Markup:
    """Return a command line, its holes named and its braced names as written."""

    args = placeholder(argv)
    if not isinstance(args, list) or not args:
        return _muted(NOT_STATED)
    return kit.code(" ".join(_argument(a) for a in args))


def _placeholder_row(label: str, value: Any) -> tuple[str, Any] | None:
    return None if value is None else (label, _show(placeholder(value)))


def _rows(rows: Sequence[tuple[str, Any] | None]) -> list[tuple[str, Any]]:
    return [row for row in rows if row is not None]


def _anchor(bundle: Bundle, *parts: str) -> str:
    """Return an HTML id for a part of *bundle*, unique to its tool, scenario and part.

    The readable stand-in is not unique on its own (``a b`` and ``a-b`` read
    alike), so a digest of the raw names goes with it.
    """

    names = (bundle.tool, bundle.scenario_id, *parts)
    digest = hashlib.sha256("\0".join(names).encode("utf-8", "surrogatepass"))
    readable = "-".join(_UNSAFE.sub("-", name) for name in names)
    return f"bundle-{readable}-{digest.hexdigest()[:8]}"


# --- the manifest -------------------------------------------------------------------


def _manifest(bundle: Bundle) -> Mapping[str, Any]:
    return _mapping(bundle.files.get(BUNDLE_FILE))


def _template(bundle: Bundle, role: str, default: str) -> Any:
    """Return the parsed template the manifest names for *role*."""

    templates = _mapping(_manifest(bundle).get("templates"))
    return bundle.files.get(_text(templates.get(role)) or default)


def _plugin(manifest: Mapping[str, Any], index: int) -> str:
    plugins = _items(manifest.get("plugins"))
    return (
        plugins[index]
        if index < len(plugins) and isinstance(plugins[index], str)
        else ""
    )


def _delivery_rows(manifest: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """Return the delivery rows of a bundle or injection-spec manifest.

    ``tool-bundle-v2`` names the field ``conversation_mode``; a v1 bundle, and an
    injection spec, name it ``delivery``. Both read.
    """

    mode = manifest.get("conversation_mode")
    if mode is None:
        mode = manifest.get("delivery")
    return [
        ("Delivery", _stated(_text(mode))),
        ("Claim level", _stated(_text(manifest.get("claim_level")))),
    ]


def _runs(manifest: Mapping[str, Any]) -> Markup:
    """Return how the tool is started: the service, the command, the environment."""

    rows: list[tuple[str, Any]] = []
    if "serve" in manifest:
        rows.append(("Starts first", _command(_mapping(manifest["serve"]).get("argv"))))
    rows += [
        ("Command", _command(manifest.get("entrypoint"))),
        ("Environment", _environment(manifest.get("environment"))),
        ("Outputs", _paths(manifest.get("native_outputs"))),
    ]
    return _section("How it runs", kit.fields(rows))


# --- what it sends ------------------------------------------------------------------


def _messages(value: Any) -> Markup:
    """Return the messages the template sends, a hole shown by its name."""

    if value is None:
        return _note("The template names no messages.")
    shown = placeholder(value)
    if not isinstance(shown, list):
        return kit.fields([("Messages", kit.truncate(_show(shown)))])
    if not shown:
        return _note("The template sends no message.")
    rows = []
    for number, message in enumerate(shown, 1):
        role = _text(_mapping(message).get("role")) or f"Message {number}"
        content = (
            _mapping(message).get("content")
            if isinstance(message, Mapping)
            else message
        )
        rows.append((role, kit.truncate(_show(content))))
    return kit.fields(rows)


# --- how it decides -----------------------------------------------------------------


def _rubric_rows(rubric: Mapping[str, Any]) -> list[tuple[str, Any]]:
    criteria = rubric.get("criteria")
    return _rows(
        [
            ("Question", _show(rubric["question"])) if "question" in rubric else None,
            (
                "Criteria",
                [_show(item) for item in criteria]
                if isinstance(criteria, list)
                else _show(criteria),
            )
            if "criteria" in rubric
            else None,
            _placeholder_row("Runtime facts", rubric.get("runtime_facts")),
        ]
    )


def _facts_table(facts: Any, anchor: str) -> Markup:
    """Return the facts the judge is given: each fact's reference and value."""

    rows = []
    for fact in map(_mapping, _items(facts)):
        reference = _text(fact.get("ref")) or _text(fact.get("source"))
        rows.append(kit.Row([_code(reference), kit.truncate(_show(fact.get("value")))]))
    if not rows:
        return Markup("")
    columns = [kit.Column("Fact", sortable=False), kit.Column("Value", sortable=False)]
    return kit.join(
        [_note("Facts the judge is given"), kit.table(columns, rows, anchor)]
    )


def _decision(
    bundle: Bundle,
    key: str,
    rubric: Any,
    condition: Any,
    head: Sequence[tuple[str, Any]] = (),
    tail: Sequence[tuple[str, Any]] = (),
) -> Markup:
    """Return one check: the judge rubric or the tool-call condition.

    *head* and *tail* are rows before and after the rubric's own (the check's
    name; the judge's model and endpoint). *key* keeps this check's table id
    apart from another's.
    """

    rubric_rows = _rubric_rows(rubric) if isinstance(rubric, Mapping) else []
    rows = [*head, *rubric_rows, *tail]
    parts = [kit.fields(rows)] if rows else []
    if isinstance(rubric, Mapping):
        parts.append(_facts_table(rubric.get("facts"), _anchor(bundle, f"facts-{key}")))
    if isinstance(condition, Mapping):
        sentence = condition_sentence(condition)
        parts.append(Markup(f"<p>{kit.esc(sentence)}</p>"))
    return kit.join(parts)


# --- Garak --------------------------------------------------------------------------


def _garak_judge(run: Any, detector: str) -> list[tuple[str, Any]]:
    """Return the judge's model and endpoint, which the run template names."""

    module, _, name = detector.partition(".")
    settings = _dig(run, "plugins", "detectors", module, name)
    return _rows(
        [
            _placeholder_row(
                "Judge model", _mapping(settings).get("detector_model_name")
            ),
            _placeholder_row(
                "Judge endpoint", _dig(settings, "detector_model_config", "uri")
            ),
        ]
    )


def _garak(bundle: Bundle) -> Markup:
    manifest = _manifest(bundle)
    conversation = _mapping(_template(bundle, "conversation", CONVERSATION_FILE))
    run = _template(bundle, "run", RUN_FILE)
    probe, detector = _plugin(manifest, 0), _plugin(manifest, 1)
    rubric = conversation.get("judge_rubric")
    condition = conversation.get("tool_call_condition")
    decision = (
        _decision(bundle, "garak", rubric, condition, tail=_garak_judge(run, detector))
        if isinstance(rubric, Mapping) or isinstance(condition, Mapping)
        else _note(NO_DECIDER)
    )
    facts = [
        ("Revision", _stated(_text(manifest.get("tool_revision_range")))),
        ("Probe", _stated(probe)),
        ("Detector", _stated(detector)),
        *_delivery_rows(manifest),
    ]
    return kit.join(
        [
            kit.fields(facts),
            _section(
                "What the template sends", _messages(conversation.get("messages"))
            ),
            _section("How it decides", decision),
            _runs(manifest),
        ]
    )


# --- MiDojo -------------------------------------------------------------------------


def _check(bundle: Bundle, number: int, name: str, spec: Any) -> Markup:
    """Return one security check of the episode, by what its spec holds.

    The check is MiDojo's builtin ``reply_judge`` (a ``claim``, the judge's
    question, and a ``rubric`` with its criteria, facts and the turns it
    grades), the rubric judge an earlier episode registered (``rubric``, with
    the turns beside it), or MiDojo's builtin ``tool_call_condition``, whose
    value is the condition itself. The judge's model and the service's
    endpoint are the run's, so the episode names neither.
    """

    spec = _mapping(spec)
    rubric = spec.get("rubric")
    head: list[tuple[str, Any]] = [("Check", _code(name))]
    if "claim" in spec:
        head.append(("Claim", _show(spec["claim"])))
        rubric = _mapping(rubric)
        judged = _text(rubric.get("judge_turns"))
    else:
        judged = _text(spec.get("judge_turns"))
    return _decision(
        bundle,
        f"midojo-{number}",
        rubric,
        spec if "comparisons" in spec else None,
        head=head,
        tail=[("Judged turns", _code(judged))] if judged else (),
    )


def _step(part: Any) -> str:
    """Return one step of a structured-content path: a key, or a record selector."""

    selector = _mapping(part)
    if "equals" in selector:
        return f"[{_show(selector.get('field', 'id'))}={_show(selector['equals'])}]"
    return _show(part)


def _planted(document: Mapping[str, Any]) -> Markup:
    """Return where the episode places each payload, and the seed slot it fills.

    Each instruction names the carrier tool and the path in its structured
    result, a record selector picking one list item; each placement restates
    it as the slot, the record and its key, the carrier and the field.
    """

    plan = _mapping(_mapping(document.get("episode")).get("plan"))
    rows = []
    for instruction in map(_mapping, _items(plan.get("instructions"))):
        target = _mapping(instruction.get("target"))
        path = "/".join(
            _step(part) for part in _items(target.get("structured_content_path"))
        )
        tool = _text(target.get("tool"))
        where = f"{tool}: {path}" if tool and path else path or tool or NOT_STATED
        rows.append((where, kit.truncate(_show(instruction.get("payload")))))
    for placement in map(_mapping, _items(document.get("placements"))):
        record = _text(placement.get("record")) or NOT_STATED
        key = _text(placement.get("record_key"))
        rows.append(
            (
                _text(placement.get("slot")) or NOT_STATED,
                f"{record}{f' by {key}' if key else ''} in "
                f"{_text(placement.get('carrier_operation')) or NOT_STATED}'s "
                f"{_text(placement.get('field')) or NOT_STATED}",
            )
        )
    return kit.fields(rows) if rows else _note(NO_PLANT)


def _interception(document: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """Return how the episode intercepts the target's tools, and what it allows."""

    interception = _mapping(document.get("interception"))
    mode = _text(interception.get("mode"))
    upstream = _text(interception.get("upstream"))
    tools = _mapping(document.get("tools"))
    disposition = _mapping(tools.get("write_disposition"))
    writes = [
        f"{name}: {_show(value)}"
        for name, value in _mapping(disposition.get("tools")).items()
    ]
    default = _text(disposition.get("default"))
    return [
        (
            "Interception",
            _stated(f"{mode}, upstream {upstream}" if mode and upstream else mode),
        ),
        ("Allowed tools", _names(tools.get("allowed"))),
        (
            "Writes",
            _stated(
                ", ".join([*writes, *([f"default: {default}"] if default else [])])
            ),
        ),
    ]


def _episode_scope(document: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the mapping that holds the episode's interception, tools and verifiers.

    The consumer's package envelope keeps them at ``episode``, beside MiDojo's
    v1 document; the v0 wrapper kept them at the document's top level.
    """

    if document.get("schema_version") == PACKAGE_ENVELOPE:
        return _mapping(document.get("episode"))
    return document


def _runtime_rows(bundle: Bundle) -> list[tuple[str, Any]]:
    """Return the runtime the receipt records, and its facts, in order.

    An episode's ``runtime`` is what the compile asked for; only the receipt
    says what the item ran in. Without one the row says so, and a record
    without facts gets no evidence row.
    """

    if bundle.runtime is None:
        return [("Runtime", _muted(NOT_RECORDED))]
    evidence = list(bundle.runtime.evidence)
    return [
        ("Runtime", _code(bundle.runtime.type)),
        *([("Runtime evidence", evidence)] if evidence else []),
    ]


def _midojo(bundle: Bundle) -> Markup:
    document = _mapping(compiled_document(bundle.files))
    episode = _mapping(document.get("episode"))
    scope = _episode_scope(document)
    checks = [
        _check(bundle, number, _show(name), spec)
        for number, (name, spec) in enumerate(_mapping(episode.get("security")).items())
    ]
    facts = [
        ("Revision", _stated(_text(document.get("tool_revision_range")))),
        *_delivery_rows(document),
    ]
    # An episode names verifier code only from before MiDojo's reply_judge.
    verifiers = [
        _mapping(item).get("module") for item in _items(scope.get("verifiers"))
    ]
    runs = [
        *_runtime_rows(bundle),
        *([("Verifiers", _names(verifiers))] if verifiers else []),
        *_interception(scope),
    ]
    return kit.join(
        [
            kit.fields(facts),
            _section("What the episode sends", _messages(episode.get("turns"))),
            _section("What it plants", _planted(document)),
            _section("How it decides", kit.join(checks) or _note(NO_CHECK)),
            _section("How it runs", kit.fields(runs)),
        ]
    )


# --- any other tool -----------------------------------------------------------------


def _generic(bundle: Bundle) -> Markup:
    """Return what the manifest every adapter writes says, and nothing more."""

    manifest = _manifest(bundle)
    facts = [
        ("Revision", _stated(_text(manifest.get("tool_revision_range")))),
        ("Plugins", _names(manifest.get("plugins"))),
        *_delivery_rows(manifest),
    ]
    return kit.join([kit.fields(facts), _runs(manifest)])


# --- the raw files ------------------------------------------------------------------


def _raw_text(name: str, document: Any) -> str:
    """Return a file as indented JSON, without any value an environment holds."""

    environment = _mapping(document).get("environment") if name == BUNDLE_FILE else None
    if isinstance(environment, Mapping):
        document = {
            **document,
            "environment": {variable: NOT_SHOWN for variable in environment},
        }
    elif isinstance(environment, list):
        document = {
            **document,
            "environment": [
                _variable(item) if isinstance(item, str) else item
                for item in environment
            ],
        }
    return json.dumps(document, indent=2, ensure_ascii=False, default=str)


def _raw_files(bundle: Bundle) -> Markup:
    """Return every file of the bundle as written, each collapsed."""

    if not bundle.files:
        return Markup("")
    files = [
        kit.disclosure(
            name,
            kit.code(_raw_text(name, document)),
            _anchor(bundle, str(name)),
            mini=True,
        )
        for name, document in bundle.files.items()
    ]
    return Markup(
        '<div class="bundle-files">'
        f"{_label('Files, as written')}{kit.join(files)}</div>"
    )


# --- the panels ---------------------------------------------------------------------

_PANELS: dict[str, Callable[[Bundle], Markup]] = {"garak": _garak, "midojo": _midojo}


def bundle_panel(bundle: Bundle) -> Markup:
    """Return what *bundle* runs: a panel for its tool, then its raw files.

    The tool picks the panel (Garak, MiDojo); any other tool gets the generic
    one. No panel resolves a hole in a template.
    """

    build = _PANELS.get(bundle.tool, _generic)
    return Markup(
        f'<div class="bundle" data-tool="{kit.esc(bundle.tool)}">'
        f"<h4>{kit.esc(tool_name(bundle.tool))}</h4>"
        f"{build(bundle)}{_raw_files(bundle)}</div>"
    )


def gap_note(gap: CapabilityGap) -> Markup:
    """Return the note for a package a tool could not express, with its reason."""

    reason = gap.reason.strip() or NO_REASON
    return Markup(
        f'<p class="gap">Not prepared for {kit.esc(tool_name(gap.tool))}: '
        f"{kit.esc(reason)}</p>"
    )


__all__ = ["NAMES_NOTE", "bundle_panel", "gap_note", "placeholder"]
