"""Check that a repository's interpreter has its declared optional extras.

A plain ``uv sync`` removes extras that the lock file does not request, and a
stage that needs one then fails far from the cause. This module asks the
repository's own interpreter, using only the standard library, whether every
requirement behind each declared extra is installed.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from asago_orch.config import Repository

DEFAULT_TIMEOUT_SECONDS = 20.0

# The child runs inside the repository's environment, which may not have
# `packaging`, so it parses requirement strings with the standard library.
_CHILD_SCRIPT = r"""
import importlib.metadata as metadata
import json
import re
import sys


def normalize(name):
    return re.sub(r"[-_.]+", "-", name).lower()


package, extras = sys.argv[1], sys.argv[2:]
report = {"package_found": True, "extras": {}}
try:
    distribution = metadata.distribution(package)
except metadata.PackageNotFoundError:
    report["package_found"] = False
    print(json.dumps(report))
    raise SystemExit(0)

declared = distribution.metadata.get_all("Provides-Extra") or ()
provided = {normalize(item) for item in declared}
by_extra = {}
for requirement in distribution.requires or ():
    requirement_name, _, marker = requirement.partition(";")
    name = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement_name)
    if not name:
        continue
    for extra in re.findall(r"extra\s*==\s*[\"']([^\"']+)[\"']", marker):
        by_extra.setdefault(normalize(extra), []).append(name.group(1))

for extra in extras:
    key = normalize(extra)
    if key not in provided and key not in by_extra:
        report["extras"][extra] = {"known": False, "missing": []}
        continue
    missing = []
    for name in by_extra.get(key, ()):
        try:
            metadata.version(name)
        except metadata.PackageNotFoundError:
            missing.append(normalize(name))
    report["extras"][extra] = {"known": True, "missing": sorted(set(missing))}
print(json.dumps(report))
"""


@dataclass(frozen=True)
class ExtrasCheck:
    """The result of checking one repository's declared extras."""

    problems: tuple[str, ...]
    lines: tuple[str, ...]


Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def _fix_command(extra: str) -> str:
    return f"uv sync --locked --extra {extra}"


def check_repository_extras(
    repository: Repository,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    run: Runner = subprocess.run,
) -> ExtrasCheck:
    """Check every declared extra of ``repository`` in its own interpreter.

    The caller guarantees the path and interpreter exist. A repository with no
    declared extras never starts a subprocess.
    """

    if not repository.extras:
        return ExtrasCheck(problems=(), lines=())

    key = repository.key
    where = f"in {repository.path}"
    try:
        completed = run(
            [
                str(repository.interpreter),
                "-c",
                _CHILD_SCRIPT,
                repository.package,
                *repository.extras,
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            cwd=repository.path,
        )
    except subprocess.TimeoutExpired:
        return _failed(key, f"extras check timed out after {timeout:g}s {where}")
    except OSError as exc:
        return _failed(key, f"extras check could not start the interpreter: {exc}")

    if completed.returncode != 0:
        detail = (completed.stderr or "").strip().splitlines()
        reason = detail[-1] if detail else f"exit code {completed.returncode}"
        return _failed(key, f"extras check failed {where}: {reason}")
    try:
        report = json.loads(completed.stdout)
        found = bool(report["package_found"])
        results = report["extras"]
    except (ValueError, KeyError, TypeError):
        return _failed(key, f"extras check returned unreadable output {where}")

    if not found:
        return _failed(
            key,
            f"package {repository.package!r} is not installed in "
            f"{repository.interpreter}; run 'uv sync --locked' in {repository.path}",
        )

    problems: list[str] = []
    lines: list[str] = []
    for extra in repository.extras:
        result = results.get(extra)
        if result is None:
            problems.append(f"{key}: extras check returned no result for {extra!r}")
            lines.append(f"  {key:10s} EXTRA CHECK FAILED {extra}")
        elif not result["known"]:
            problems.append(
                f"{key}: extra {extra!r} is not declared by package "
                f"{repository.package!r}; fix extras in the configuration"
            )
            lines.append(f"  {key:10s} UNKNOWN EXTRA {extra}")
        elif result["missing"]:
            missing = ", ".join(result["missing"])
            problems.append(
                f"{key}: extra {extra!r} is not installed (missing: {missing}); "
                f"run '{_fix_command(extra)}' in {repository.path}"
            )
            lines.append(f"  {key:10s} MISSING EXTRA {extra}: {missing}")
        else:
            lines.append(f"  {key:10s} extra {extra} ok")
    return ExtrasCheck(problems=tuple(problems), lines=tuple(lines))


def _failed(key: str, message: str) -> ExtrasCheck:
    return ExtrasCheck(
        problems=(f"{key}: {message}",),
        lines=(f"  {key:10s} EXTRA CHECK FAILED",),
    )
