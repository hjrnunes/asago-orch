"""Run diagnostics and provenance: what the run record says about the run itself.

A developer who doubts a page asks when the run was made, from which
configuration, checkouts and target revision, whether it reused an earlier
run, and what went wrong around it. The run record (``run.json``) answers
that; this view says it as recorded and folds it away, at the end of the page.
Each value shows as the record wrote it, and a value the record lacks shows as
"not recorded". The paths of the checkouts on the machine that ran the
pipeline stay out.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from asago_orch import report_kit as kit
from asago_orch.report_kit import Markup
from asago_orch.run_identity import recorded_target, recorded_use_case

NOT_RECORDED = "not recorded"
# What the run record leaves out when the run targets the safe target.
DEFAULT_MODE = "safe (the run record names no mode)"
NO_WARNINGS = "The run recorded no warnings."
# A record whose target revision is null: the target has no git checkout.
NO_CHECKOUT = "no git checkout"
# A record whose declarations name no repository: the files lie beside target.yaml.
BESIDE_TARGET = "beside target.yaml"
REPOSITORY_COLUMNS = (
    kit.Column("Repository"),
    kit.Column("Package"),
    kit.Column("Branch"),
    kit.Column("Commit"),
    kit.Column("Dirty"),
)
_DECLARATION_COLUMNS = (kit.Column("Declaration file"), kit.Column("SHA-256"))
TOOL_COLUMNS = (
    kit.Column("Tool"),
    kit.Column("Repository"),
    kit.Column("Pinned revision"),
    kit.Column("Checked out"),
)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return value if isinstance(value, str) and value else NOT_RECORDED


def _dirty(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    return NOT_RECORDED


def _tools(value: Any) -> str:
    names = (
        [name for name in value if isinstance(name, str)]
        if isinstance(value, list)
        else []
    )
    return ", ".join(names) if names else NOT_RECORDED


def target_revision(run: Mapping[str, Any]) -> tuple[str, str]:
    """Return the target checkout's commit and dirty state, as words to show.

    A record from before the revision was recorded has no ``revision`` key and
    reads "not recorded"; a null revision is a target without a git checkout.
    """

    target = _mapping(run.get("target"))
    if "revision" not in target:
        return NOT_RECORDED, NOT_RECORDED
    revision = target.get("revision")
    if isinstance(revision, Mapping):
        return _text(revision.get("commit")), _dirty(revision.get("dirty"))
    return NO_CHECKOUT, NO_CHECKOUT


def repository_rows(pins: Mapping[str, Any]) -> list[list[str]]:
    """Return one row per pinned checkout, in ``REPOSITORY_COLUMNS`` order."""

    return [
        [
            str(name),
            _text(pin.get("package")),
            _text(pin.get("branch")),
            _text(pin.get("commit")),
            _dirty(pin.get("dirty")),
        ]
        for name, pin in (
            (n, _mapping(p)) for n, p in _mapping(pins.get("repositories")).items()
        )
    ]


def tool_rows(pins: Mapping[str, Any]) -> list[list[str]]:
    """Return one row per pinned tool, in ``TOOL_COLUMNS`` order."""

    return [
        [
            str(name),
            _text(pin.get("repository")),
            _text(pin.get("revision")),
            _text(pin.get("checkout_commit")),
        ]
        for name, pin in (
            (n, _mapping(p)) for n, p in _mapping(pins.get("tools")).items()
        )
    ]


def _facts(run: Mapping[str, Any]) -> Markup:
    mode = run.get("target_mode")
    return kit.fields(
        [
            ("Created at", _text(run.get("created_at"))),
            ("Configuration digest", _text(run.get("config_digest"))),
            ("Outcome", _text(run.get("outcome"))),
            ("Reused from", _text(run.get("reused_from"))),
            ("Target mode", _text(mode) if mode is not None else DEFAULT_MODE),
            ("Tools", _tools(run.get("tools"))),
        ]
    )


def _target(run: Mapping[str, Any]) -> Markup:
    """Return the use case and the target's checkout revision, then its digests.

    The use case is the one the record names; a record from before use cases
    names only ``target.id``, which reads as both. A record from before the
    revision was recorded has no ``revision`` key and shows "not recorded"; a
    null revision is a target without a git checkout.
    """

    target = _mapping(run.get("target"))
    declarations = target.get("declarations")
    repository = _mapping(declarations).get("repository")
    commit, dirty = target_revision(run)
    facts = kit.fields(
        [
            ("Use case", _text(recorded_use_case(run))),
            ("Target", _text(recorded_target(run))),
            (
                "Declarations repository",
                BESIDE_TARGET
                if isinstance(declarations, Mapping) and repository is None
                else _text(repository),
            ),
            ("Checkout commit", commit),
            ("Checkout dirty", dirty),
        ]
    )
    files = _mapping(_mapping(declarations).get("files"))
    if not files:
        return kit.join(
            [
                facts,
                Markup(
                    '<p class="muted small">No declaration digests are recorded.</p>'
                ),
            ]
        )
    rows = [
        kit.Row([str(name), _text(_mapping(entry).get("sha256"))])
        for name, entry in sorted(files.items())
    ]
    return kit.join(
        [
            facts,
            kit.table(
                _DECLARATION_COLUMNS,
                rows,
                "run-target-declarations",
                caption="Declaration files",
            ),
        ]
    )


def _repositories(pins: Mapping[str, Any]) -> Markup:
    rows = repository_rows(pins)
    if not rows:
        return Markup('<p class="muted small">No repository pins are recorded.</p>')
    return kit.table(
        REPOSITORY_COLUMNS,
        [kit.Row(row) for row in rows],
        "run-pins-repositories",
        caption="Checkouts",
    )


def _tool_pins(pins: Mapping[str, Any]) -> Markup:
    rows = tool_rows(pins)
    if not rows:
        return Markup('<p class="muted small">No tool pins are recorded.</p>')
    return kit.table(
        TOOL_COLUMNS, [kit.Row(row) for row in rows], "run-pins-tools", caption="Tools"
    )


def _warnings(run: Mapping[str, Any]) -> Markup:
    warnings = run.get("warnings")
    items = (
        [w for w in warnings if isinstance(w, str)]
        if isinstance(warnings, list)
        else []
    )
    if not items:
        return Markup(f'<p class="muted small">{kit.esc(NO_WARNINGS)}</p>')
    lines = kit.join(Markup(f"<li>{kit.esc(item)}</li>") for item in items)
    return Markup(f"<ul>{lines}</ul>")


def run_provenance(run: Mapping[str, Any] | None) -> Markup:
    """Return the run's diagnostics and provenance, folded; nothing without a record.

    It gives when the run was created, the digest of its configuration, its
    outcome, the run it reused, its target mode and tools, the use case
    beside the target, the target's checkout commit and
    dirty state beside its declaration file digests, the pinned checkouts
    (repository, revision and dirty state, as recorded) and tools, and the
    warnings the run recorded.
    """

    if run is None:
        return Markup("")
    pins = _mapping(run.get("pins"))
    body = kit.join(
        [
            _facts(run),
            Markup("<h4>Target</h4>"),
            _target(run),
            Markup("<h4>Pins</h4>"),
            _repositories(pins),
            _tool_pins(pins),
            Markup("<h4>Warnings</h4>"),
            _warnings(run),
        ]
    )
    return kit.disclosure(
        "Show the run record's diagnostics and provenance",
        body,
        id="run-provenance",
        level="provenance",
    )


__all__ = [
    "NOT_RECORDED",
    "REPOSITORY_COLUMNS",
    "TOOL_COLUMNS",
    "repository_rows",
    "run_provenance",
    "target_revision",
    "tool_rows",
]
