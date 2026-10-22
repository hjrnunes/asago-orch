"""One-line descriptions of YAML parse errors for configuration load errors.

``str()`` of a ``yaml.MarkedYAMLError`` spans several lines and quotes a
snippet of the source file. A loader's error instead names the file itself
and adds this description: the parser's problem, its context phrase (such as
``while parsing a flow sequence``) and the 1-based line and column, on one
line, so the message carries no file contents beyond what the parser reports.
The module imports nothing from ``asago_orch`` so that the configuration
loader and the qualification tooling can both use it.
"""

from __future__ import annotations

import yaml


class InvalidYAMLError(ValueError):
    """A file is not valid YAML; the message names it and the parser's detail.

    A caller that redacts its other errors may pass this message through: it
    carries the file path and what ``yaml_error_detail`` reports, nothing more.
    """


def _one_line(text: str) -> str:
    return " ".join(text.split())


def yaml_error_detail(exc: yaml.YAMLError) -> str:
    """Describe a YAML error on one line, with its 1-based line and column.

    A marked error reads ``line L, column C: <problem> (<context>)``. An
    error without a position, or one that reports no problem, falls back to
    the parser's own message collapsed to one line.
    """

    if not isinstance(exc, yaml.MarkedYAMLError):
        return _one_line(str(exc)) or type(exc).__name__
    problem = exc.problem or exc.context or exc.note
    detail = _one_line(problem) if problem else type(exc).__name__
    if exc.problem and exc.context:
        detail = f"{detail} ({_one_line(exc.context)})"
    mark = exc.problem_mark if exc.problem_mark is not None else exc.context_mark
    if mark is None:
        return detail
    return f"line {mark.line + 1}, column {mark.column + 1}: {detail}"


__all__ = ["InvalidYAMLError", "yaml_error_detail"]
