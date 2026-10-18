"""Write each target's runtime contract from the shared base and the manifest mirror.

The mirror's seed schema supplies every slot's ``max_chars``. Run from the orch
checkout after the target manifest mirror changes:

    uv run python scripts/gen_runtime_contracts.py          # rewrite the files
    uv run python scripts/gen_runtime_contracts.py --check  # exit 1 on drift
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from asago_orch.runtime_contract import (  # noqa: E402
    runtime_contract_drift,
    write_runtime_contracts,
)
from asago_orch.target_manifest import (  # noqa: E402
    read_manifest,
    read_seed_text_limit,
)

TARGETS_DIR = ROOT / "data" / "targets"
MANIFEST = ROOT / "contracts" / "target-manifest" / "tool-manifest.json"
SEED_SCHEMA = MANIFEST.with_name("seed.schema.json")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="report drift, write nothing"
    )
    args = parser.parse_args(argv)
    manifest = read_manifest(MANIFEST)
    max_chars = read_seed_text_limit(SEED_SCHEMA)
    files = {
        key: TARGETS_DIR / key / "runtime-contract.json"
        for key in sorted(manifest.targets)
    }
    shared = TARGETS_DIR / "shared"
    if args.check:
        problems = runtime_contract_drift(shared, manifest, files, max_chars=max_chars)
        for problem in problems:
            print(problem)
        return 1 if problems else 0
    for path in write_runtime_contracts(shared, manifest, files, max_chars=max_chars):
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
