"""Replay recorded packages through parse and compose, and compare.

Orch's refactors must not move a tool's ``execution-receipt.json``. This
script re-derives that receipt for every recorded Garak and MiDojo package
under ``runs/`` with the current code and the configured adapters, and keeps a
digest of each:

    B=.runtime/receipt-replay/<short rev>
    uv run python scripts/receipt_replay.py record --out $B
    uv run python scripts/receipt_replay.py check --baseline $B

``record`` writes ``baseline.jsonl`` (one line per package: path, status,
sha256, size) and ``baseline.json`` (the revisions it ran against). ``check``
recomputes each baseline package and prints ``same``, ``changed``,
``unparsed`` and ``missing`` counts; it exits 1 when a package changed, a
package that parsed in the baseline no longer does, a baseline package is
missing, or no package was found the same. It first warns when the consumer's
revision or dirty flag differs from the one in ``baseline.json``, since the
consumer's adapter, not orch, may then explain a change; the exit code does
not depend on the warning.

Both execute layouts are read. A run whose execute output holds
``manifest.json`` keeps each package in ``output/<tool>/<SCN>/``; an older
run keeps it in ``output/<SCN>/``, or in ``output/<tool>/<SCN>/`` when only
one tool ran. A Garak baseline key is always the
old-layout path (``<run>/stages/execute/output/<SCN>``), so a package that
moved to the per-tool layout is compared with the digest recorded before it
moved; a MiDojo package's key keeps its ``midojo/`` directory, which has no
old layout to compare with.

Runs are immutable records: each package is copied into a temporary
directory and the copy is parsed, so nothing is written under ``--runs``.
A package today's adapter cannot parse (an older bundle format) is recorded
as ``unparsed`` with the adapter's error; that is not a failure.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from asago_orch.config import load_config  # noqa: E402
from asago_orch.qualification.bundle_entry import BundleEntry  # noqa: E402
from asago_orch.qualification.child_protocol import write_private_json  # noqa: E402
from asago_orch.qualification.garak_entry import GarakEntry  # noqa: E402
from asago_orch.qualification.midojo_entry import MidojoEntry  # noqa: E402
from asago_orch.run.execute_layout import (  # noqa: E402
    MANIFEST_FILENAME,
    item_dir,
    read_manifest,
)
from asago_orch.run.execution_receipt import compose, stamped  # noqa: E402

TOOLS = ("garak", "midojo")
OUTPUT = Path("stages/execute/output")
CAPTURE = "generation_capture"
RECORDED_RECEIPT = "adapter-receipt-recorded.json"
EXECUTION_RECEIPT = "execution-receipt.json"
BASELINE_LINES = "baseline.jsonl"
BASELINE_META = "baseline.json"
# A consumer commit message that marks the fix giving each proxy-recorded call
# the turn it ran in (asago-jpcb).
JPCB_MESSAGE = "give each proxy-recorded call the turn"
LISTED_CHANGES = 10
ERROR_LIMIT = 500


@dataclass(frozen=True)
class Configured:
    """What the selected configuration says about the tools under replay."""

    adapters: Mapping[str, Path]
    consumer: Path
    revisions: Mapping[str, str]

    @property
    def garak_revision(self) -> str:
        return self.revisions.get("garak", "")


def load_configured(config_path: Path | None) -> Configured:
    config = load_config(config_path, os.environ)
    tools = {name: tool for name in TOOLS if (tool := config.tools.get(name))}
    return Configured(
        adapters={name: config.adapter_for(name) for name in tools},
        consumer=config.repository("consumer").path,
        revisions={name: tool.revision for name, tool in tools.items()},
    )


def find_packages(runs: Path) -> list[Path]:
    """Return every replayable package of a known tool under ``runs``."""

    found = []
    for run in sorted(runs.iterdir()) if runs.is_dir() else []:
        output = run / OUTPUT
        if run.name == "legacy" or not output.is_dir():
            continue
        for package in _output_packages(output):
            if is_replayable(package):
                found.append(package)
    return found


def _output_packages(output: Path) -> list[Path]:
    """Return the package directories of one execute output, either layout."""

    manifest = read_manifest(output)
    if manifest is None:
        packages = []
        for child in sorted(output.iterdir()):
            if child.is_dir() and child.name in TOOLS:
                packages.extend(sorted(child.iterdir()))
            else:
                packages.append(child)
        return packages
    tools = [tool for tool in manifest["tools"] if tool in TOOLS]
    return [
        item_dir(output, tool, scenario)
        for tool in tools
        for scenario in manifest["scenarios"]
    ]


def layout_tool(package: Path) -> str | None:
    """Return the tool directory around a package in the per-tool layout."""

    output = package.parent.parent
    if (output / MANIFEST_FILENAME).is_file() and package.parent.name in TOOLS:
        return package.parent.name
    return None


def package_key(runs: Path, package: Path) -> str:
    """Return the baseline key of a package: its old-layout path under ``runs``.

    Only a Garak package has an old layout to compare with: a per-tool Garak
    package is keyed by the path it held before the layout moved. A MiDojo
    package keeps its ``midojo/`` directory.
    """

    if layout_tool(package) == "garak":
        package = package.parent.parent / package.name
    return package.relative_to(runs).as_posix()


def package_at(runs: Path, key: str) -> Path:
    """Return where the package of a baseline key is now, in either layout."""

    old = runs / key
    if (old.parent / MANIFEST_FILENAME).is_file():
        return item_dir(old.parent, "garak", old.name)
    return old


def is_replayable(package: Path) -> bool:
    """Return whether a package holds the bundle and launcher receipt parse reads.

    ``values.json`` is not required: a Garak package executed from an adapt
    stage's template keeps the values in the template and never writes one.
    """

    capture = package / CAPTURE
    present = (capture / "bundle").is_dir() and (package / "receipt.json").is_file()
    return present and recorded_tool(package) in (*TOOLS, None)


def recorded_tool(package: Path) -> str | None:
    """Return the recorded receipt's tool id, or None when it cannot be read."""

    document = _read_object(package / CAPTURE / RECORDED_RECEIPT)
    tool = document.get("tool") if document else None
    return tool.get("id") if isinstance(tool, dict) else None


def _read_object(path: Path) -> dict[str, Any] | None:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) else None


def replay_package(package: Path, key: str, configured: Configured) -> dict[str, Any]:
    """Parse and compose one package's copy; return its baseline line."""

    try:
        digest, size = _replay(package, configured)
    except Exception as exc:  # noqa: BLE001 - any failure is this package's result
        message = f"{type(exc).__name__}: {exc}"
        return {"package": key, "status": "unparsed", "error": message[:ERROR_LIMIT]}
    return {"package": key, "status": "parsed", "sha256": digest, "size": size}


def _replay(package: Path, configured: Configured) -> tuple[str, int]:
    recorded = _read_object(package / CAPTURE / RECORDED_RECEIPT)
    tool = (recorded or {}).get("tool")
    if not isinstance(tool, dict) or not tool.get("revision"):
        raise ValueError("no recorded adapter receipt names the tool revision")
    name = str(tool.get("id") or "")
    adapter = configured.adapters.get(name)
    if adapter is None:
        raise ValueError(f"the package's tool {name!r} is not one this replay reads")
    with tempfile.TemporaryDirectory(prefix="receipt-replay-") as scratch:
        copy = Path(scratch).resolve() / package.name
        shutil.copytree(package, copy, symlinks=True)
        capture = copy / CAPTURE
        entry = _entry(
            name,
            adapter=adapter,
            tool_python=Path(sys.executable),  # parse never runs the tool
            tool_revision=str(tool["revision"]),
            adapter_revision=tool.get("adapter_revision") or None,
            work=capture,
        )
        parsed = _parse(entry, copy, capture)
        frozen = json.loads((copy / "receipt.json").read_text(encoding="utf-8"))
        document = compose(parsed, frozen, copy, parsed_dir=capture)
        written = Path(scratch).resolve() / "out" / EXECUTION_RECEIPT
        write_private_json(written, stamped(document))
        content = written.read_bytes()
    return hashlib.sha256(content).hexdigest(), len(content)


def _entry(name: str, **options: Any) -> BundleEntry:
    """Return the entry that parses ``name``'s adapter output."""

    if name == "midojo":
        return MidojoEntry(**options)
    return GarakEntry(**options)


def _parse(entry: BundleEntry, package: Path, capture: Path) -> dict[str, Any]:
    """Parse the copy; a MiDojo entry parses once, then checks its records."""

    if isinstance(entry, MidojoEntry):
        entry.parse(capture / RECORDED_RECEIPT)
        return entry.parse(capture / RECORDED_RECEIPT, records=package)
    return entry.parse(capture / RECORDED_RECEIPT, records=package)


def replay_all(
    runs: Path, keys: list[str], configured: Configured, jobs: int
) -> list[dict[str, Any] | None]:
    """Replay each key's package; None marks a package no longer replayable."""

    def one(key: str) -> dict[str, Any] | None:
        package = package_at(runs, key)
        return (
            replay_package(package, key, configured) if is_replayable(package) else None
        )

    results = []
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        for index, result in enumerate(pool.map(one, keys), start=1):
            results.append(result)
            if index % 100 == 0:
                print(f"replayed {index}/{len(keys)}", file=sys.stderr, flush=True)
    return results


def _git(repository: Path, *args: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(repository), *args],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def consumer_state(consumer: Path) -> tuple[str | None, bool]:
    """Return the consumer checkout's revision and whether tracked files differ."""

    # Tracked changes only: untracked files do not change the adapter.
    dirty = bool(_git(consumer, "status", "--porcelain", "-uno"))
    return _git(consumer, "rev-parse", "HEAD"), dirty


def consumer_drift(baseline: Path, consumer: Path) -> str | None:
    """Return a warning when the consumer is not as the baseline recorded it.

    A moved consumer changes the adapter, so a difference in the counts may
    come from it and not from orch. A baseline without ``baseline.json`` has
    nothing to compare and gives no warning.
    """

    meta = _read_object(baseline / BASELINE_META)
    if meta is None:
        return None
    recorded = (meta.get("consumer_revision"), bool(meta.get("consumer_dirty")))
    current = consumer_state(consumer)
    if recorded == current:
        return None

    def describe(state: tuple[str | None, bool]) -> str:
        return f"{state[0]}{' (dirty)' if state[1] else ''}"

    return (
        f"warning: consumer revision differs: baseline {describe(recorded)}, "
        f"now {describe(current)}"
    )


def record(args: argparse.Namespace) -> int:
    configured = load_configured(args.config)
    runs = args.runs.resolve()
    packages = find_packages(runs)
    keys = [package_key(runs, package) for package in packages]
    lines = [line for line in replay_all(runs, keys, configured, args.jobs) if line]
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / BASELINE_LINES).write_text(
        "".join(json.dumps(line, sort_keys=True) + "\n" for line in lines),
        encoding="utf-8",
    )
    consumer = configured.consumer
    revision, dirty = consumer_state(consumer)
    meta = {
        "orch_revision": _git(ROOT, "rev-parse", "HEAD"),
        "consumer_revision": revision,
        "consumer_dirty": dirty,
        "garak_revision": configured.garak_revision,
        "jpcb_in_consumer": bool(
            _git(consumer, "log", "--grep", JPCB_MESSAGE, "--format=%H", "-1")
        ),
        "package_count": len(lines),
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    (args.out / BASELINE_META).write_text(
        json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    unparsed = sum(line["status"] == "unparsed" for line in lines)
    print(f"recorded {len(lines)} packages ({unparsed} unparsed) in {args.out}")
    print(f"jpcb_in_consumer {str(meta['jpcb_in_consumer']).lower()}")
    return 0


def check(args: argparse.Namespace) -> int:
    configured = load_configured(args.config)
    runs = args.runs.resolve()
    baseline = [
        json.loads(line)
        for line in (args.baseline / BASELINE_LINES).read_text("utf-8").splitlines()
        if line.strip()
    ]
    keys = [line["package"] for line in baseline]
    results = replay_all(runs, keys, configured, args.jobs)
    counts = {"same": 0, "changed": 0, "unparsed": 0, "missing": 0}
    changed: list[str] = []
    for then, now in zip(baseline, results, strict=True):
        if now is None:
            counts["missing"] += 1
        elif then["status"] == "unparsed" and now["status"] == "unparsed":
            counts["unparsed"] += 1
        elif (then["status"], then.get("sha256")) == (now["status"], now.get("sha256")):
            counts["same"] += 1
        else:
            counts["changed"] += 1
            changed.append(f"{then['package']} ({then['status']} -> {now['status']})")
    drift = consumer_drift(args.baseline, configured.consumer)
    if drift:
        print(drift)
    for name, count in counts.items():
        print(f"{name} {count}")
    for path in changed[:LISTED_CHANGES]:
        print(f"changed: {path}")
    # A check that verified nothing (a wrong --runs) must not pass.
    failed = counts["changed"] or counts["missing"] or not counts["same"]
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name, handler, flag, help_text in (
        ("record", record, "--out", "directory that receives the baseline"),
        ("check", check, "--baseline", "directory of a recorded baseline"),
    ):
        command = sub.add_parser(name)
        command.set_defaults(handler=handler)
        command.add_argument(flag, type=Path, required=True, help=help_text)
        command.add_argument("--runs", type=Path, default=Path("runs"))
        command.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
        command.add_argument("--config", type=Path, default=None)
    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
