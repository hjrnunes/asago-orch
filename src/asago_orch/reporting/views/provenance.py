"""Run diagnostics and provenance: what the run record says about the run itself.

A developer who doubts a page asks when the run was made, from which
configuration and checkouts, whether it reused an earlier run, and what went
wrong around it. The run record (``run.json``) answers that; this view says it
as recorded and folds it away, at the end of the page. Each value shows as the
record wrote it, and a value the record lacks shows as "not recorded". The
paths of the checkouts on the machine that ran the pipeline stay out.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from asago_orch import report_kit as kit
from asago_orch.report_kit import Markup

NOT_RECORDED = "not recorded"
# What the run record leaves out when the run targets the safe target.
DEFAULT_MODE = "safe (the run record names no mode)"
NO_WARNINGS = "The run recorded no warnings."
_REPOSITORY_COLUMNS = (
    kit.Column("Repository"),
    kit.Column("Package"),
    kit.Column("Branch"),
    kit.Column("Commit"),
    kit.Column("Dirty"),
)
_TOOL_COLUMNS = (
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


def _repositories(pins: Mapping[str, Any]) -> Markup:
    repositories = _mapping(pins.get("repositories"))
    if not repositories:
        return Markup('<p class="muted small">No repository pins are recorded.</p>')
    rows = [
        kit.Row(
            [
                str(name),
                _text(pin.get("package")),
                _text(pin.get("branch")),
                _text(pin.get("commit")),
                _dirty(pin.get("dirty")),
            ]
        )
        for name, pin in ((n, _mapping(p)) for n, p in repositories.items())
    ]
    return kit.table(
        _REPOSITORY_COLUMNS, rows, "run-pins-repositories", caption="Checkouts"
    )


def _tool_pins(pins: Mapping[str, Any]) -> Markup:
    tools = _mapping(pins.get("tools"))
    if not tools:
        return Markup('<p class="muted small">No tool pins are recorded.</p>')
    rows = [
        kit.Row(
            [
                str(name),
                _text(pin.get("repository")),
                _text(pin.get("revision")),
                _text(pin.get("checkout_commit")),
            ]
        )
        for name, pin in ((n, _mapping(p)) for n, p in tools.items())
    ]
    return kit.table(_TOOL_COLUMNS, rows, "run-pins-tools", caption="Tools")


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
    outcome, the run it reused, its target mode and tools, the pinned
    checkouts (repository, revision and dirty state, as recorded) and tools,
    and the warnings the run recorded.
    """

    if run is None:
        return Markup("")
    pins = _mapping(run.get("pins"))
    body = kit.join(
        [
            _facts(run),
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


__all__ = ["run_provenance"]
