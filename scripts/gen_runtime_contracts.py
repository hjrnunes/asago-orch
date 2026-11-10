"""Write each live target's runtime contract from its runtime spec.

The consumer's builder applies the ``runtime-spec.yaml`` beside each live
target's ``target.yaml`` to the shared base, and the contract is written to the
file the target names. Run from the orch checkout after a target's declaration
files or the shared base change:

    uv run python scripts/gen_runtime_contracts.py          # rewrite the files
    uv run python scripts/gen_runtime_contracts.py --check  # exit 1 on drift
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from asago_orch.config import ProjectsConfig, load_config  # noqa: E402
from asago_orch.declared_target import build_runtime_contract  # noqa: E402
from asago_orch.runtime_contract import (  # noqa: E402
    render_runtime_contract,
    runtime_contract_drift,
)


def main(argv: list[str] | None = None, config: ProjectsConfig | None = None) -> int:
    """Write or check the contracts; ``config`` defaults to the shipped one."""

    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="report drift, write nothing"
    )
    args = parser.parse_args(argv)
    config = config if config is not None else load_config()
    build = config.contract_builder()
    problems = []
    for manifest in sorted(config.target_root.glob("*/target.yaml")):
        target = config.target(manifest.parent.name)
        if target.is_declared:
            continue
        contract = build_runtime_contract(target.declaration, build)
        path = target.inputs["runtime_contract"]
        if args.check:
            problem = runtime_contract_drift(target.key, path, contract)
            if problem is not None:
                problems.append(problem)
            continue
        path.write_text(render_runtime_contract(contract), encoding="utf-8")
        print(f"wrote {path}")
    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
