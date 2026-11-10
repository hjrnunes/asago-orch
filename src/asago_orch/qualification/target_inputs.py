"""Stage the target files a tool's compile reads, and describe them.

A compile that renders a package against a target reads the target's config
and its two declaration files (``tools-list.json``, ``runtime-spec.yaml``).
The files live in the target's manifest directory and its declarations
repository, so a compile gets byte copies of all three in one directory: the
adapt stage fills a directory per package, and an entry that compiles in its
own work directory fills one there. The copies keep their names, so a compile
reads ``target.yaml`` beside the two files it names, and the fingerprint
covers the sources' digests (a copy's digest is its source's).

MiDojo's episode compile and Garak's probe-source compile both read these
three files; this module is the one place that stages them. It also builds
the one compile option both entries pass besides the target: the turns a
reply's judge grades.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from asago_orch.config import ConfigError, Target
from asago_orch.pins import sha256_file

from .judge_transport import JUDGE_TURNS_ALL, JUDGE_TURNS_FINAL

# The files a compile reads from its target directory, under these names: the
# target config first, then its two declaration files.
TARGET_INPUTS = ("target.yaml", "tools-list.json", "runtime-spec.yaml")
# Where a direct entry stages them, under its work directory.
COMPILE_INPUTS = "compile-inputs"


def stage_target_config(
    manifest: Path, declarations: tuple[Path, Path], directory: Path
) -> Path:
    """Copy the target config and its declaration files into ``directory``.

    Return the copied ``target.yaml``. A copy a rerun left is overwritten.
    Raises ``OSError`` when a source cannot be read or ``directory`` cannot
    be written; each caller reports that as its own failure.
    """

    directory.mkdir(parents=True, exist_ok=True)
    for source, name in zip((manifest, *declarations), TARGET_INPUTS, strict=True):
        shutil.copyfile(source, directory / name)
    return directory / TARGET_INPUTS[0]


def compile_options(target_yaml: Path) -> tuple[str, ...]:
    """Return the options a ``compile`` takes for a staged target."""

    return ("--target", str(target_yaml))


def adapt_compile_options(target: Target | None, directory: Path) -> tuple[str, ...]:
    """Return the adapt stage's compile options for inputs staged in ``directory``.

    A run without a target config passes no ``--target``: the tool's compile
    then decides whether the package needs one.
    """

    if target is None:
        return ()
    return compile_options(directory / TARGET_INPUTS[0])


def stage_compile_inputs(target: Target | None, directory: Path) -> None:
    """Stage the target's config and declaration files for one adapt compile."""

    if target is None:
        return
    stage_target_config(target.manifest, target.declaration_files, directory)


def fingerprint_inputs(target: Target | None, tool: str) -> dict[str, str]:
    """Return the digests of the files a compile reads: the config and declarations.

    The staged files are byte copies, so the sources' digests are theirs.
    ``tool`` names the tool in the error, so a caller sees which compile
    could not read its target. A run without a target config reads no such
    file, so it adds no entry.
    """

    if target is None:
        return {}

    try:
        return {
            "target_config_sha256": sha256_file(target.manifest),
            **{
                f"{name}_sha256": digest
                for name, digest in target.declaration_digests().items()
            },
        }
    except OSError as error:
        raise ConfigError(
            f"{tool} adapt cannot read the target config {target.manifest} or "
            f"its declaration files: {error}"
        ) from None


def midojo_judge_turns_options(judge_turns: str) -> tuple[str, ...]:
    """Return the compile option of the turns a reply's judge grades."""

    if judge_turns not in (JUDGE_TURNS_FINAL, JUDGE_TURNS_ALL):
        raise ConfigError(f"judge_turns must be final or all, not {judge_turns!r}")
    return ("--judge-turns", judge_turns)


__all__ = [
    "COMPILE_INPUTS",
    "TARGET_INPUTS",
    "adapt_compile_options",
    "compile_options",
    "fingerprint_inputs",
    "midojo_judge_turns_options",
    "stage_compile_inputs",
    "stage_target_config",
]
