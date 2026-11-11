"""Check that the consumer's interpreter can import the probe evaluators.

Score's probe child runs in the consumer's interpreter and checks each probe
with the condition evaluator and MiDojo's rubric judge, after it resolves the
package's bindings with the binding rules. The evaluator is the shared
``asago_handoff`` one, the rules and the package values are the ``asago-package``
library member's, and the binding declarations are ``bundle-core``'s;
``preflight`` imports those modules in the consumer interpreter before any probe
is planned, so an environment that lacks one fails the stage with a configuration
error instead of a probe error per package. It also returns the sha256 of each
module's file: the evaluators and the binding rules are what the score depends
on, so their hashes go into the stage fingerprint. The evaluator, the library
and the judge are files the consumer's workspace installs, not paths in the
consumer's own tree, so a new ``asago-handoff``, ``asago-package`` or
``midojo-spec`` revision changes them.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from asago_orch.config import ConfigError
from asago_orch.qualification.child_protocol import child_environment

EVALUATORS = (
    "asago_handoff.condition_eval",
    "midojo_spec.rubric_judge",
    "asago_package.binding_rules",
    "asago_bundle_core.bindings",
)
TIMEOUT_SECONDS = 60.0
_STDERR_TAIL = 400
_FAILED = "FAILED "
# Runs under ``-I``: the consumer package must come from the interpreter's own
# site-packages, as it does for the probe child's evaluators.
_SCRIPT = f"""
import hashlib, importlib, json, sys
hashes = {{}}
for name in sys.argv[1:]:
    try:
        module = importlib.import_module(name)
        path = module.__file__
        with open(path, "rb") as stream:
            hashes[name] = hashlib.sha256(stream.read()).hexdigest()
    except Exception as exc:
        print({_FAILED!r} + name, file=sys.stderr)
        print(type(exc).__name__ + ": " + str(exc), file=sys.stderr)
        sys.exit(1)
print(json.dumps(hashes, sort_keys=True))
"""


def preflight(interpreter: Path, cwd: Path) -> dict[str, str]:
    """Return ``{module: sha256 of its file}`` for each evaluator module.

    Raises ``ConfigError`` when the interpreter cannot start, times out, exits
    non-zero or names a module it cannot import.
    """

    try:
        completed = subprocess.run(
            [str(interpreter), "-I", "-c", _SCRIPT, *EVALUATORS],
            cwd=cwd,
            env=child_environment(),
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise _failure(
            interpreter, ", ".join(EVALUATORS), f"timed out after {TIMEOUT_SECONDS}s"
        ) from None
    except OSError as exc:
        raise _failure(interpreter, ", ".join(EVALUATORS), str(exc)) from exc
    if completed.returncode != 0:
        module, detail = _failed_module(completed.stderr)
        raise _failure(interpreter, module, detail)
    try:
        hashes = json.loads(completed.stdout)
    except json.JSONDecodeError:
        hashes = None
    if not isinstance(hashes, dict) or set(hashes) != set(EVALUATORS):
        raise _failure(
            interpreter,
            ", ".join(EVALUATORS),
            f"unreadable preflight output: {completed.stdout[-_STDERR_TAIL:]!r}",
        )
    return {module: hashes[module] for module in EVALUATORS}


def _failed_module(stderr: str) -> tuple[str, str]:
    """Return the module the script named and the stderr tail after it."""

    lines = stderr.strip().splitlines()
    if lines and lines[0].startswith(_FAILED):
        return lines[0][len(_FAILED) :], "\n".join(lines[1:])[-_STDERR_TAIL:]
    return ", ".join(EVALUATORS), stderr.strip()[-_STDERR_TAIL:]


def _failure(interpreter: Path, module: str, detail: str) -> ConfigError:
    return ConfigError(
        f"consumer interpreter {interpreter} cannot import {module}: {detail}"
    )
