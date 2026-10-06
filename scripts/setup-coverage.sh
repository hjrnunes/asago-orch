#!/usr/bin/env bash
# Install coverage.py for component interpreters that do not ship it.
#
# `asago-orch run --coverage` measures the producer and consumer with the
# component's own interpreter. An interpreter that cannot import coverage uses
# the copy this script installs under .runtime/coverage/pyX.Y (override the
# location with ASAGO_ORCH_COVERAGE_TOOLS). The script installs with
# `--target`, so it never changes a component environment or lock file.
#
# Set COVERAGE_REQUIREMENT to change the requirement. Idempotent.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

requirement="${COVERAGE_REQUIREMENT:-coverage>=7.6,<8}"

settings="$(uv run --quiet python -c '
import os
from asago_orch.config import load_config
from asago_orch.stage_coverage.capture import default_tool_dir
config = load_config(overrides=os.environ)
print(default_tool_dir(config))
for key in ("producer", "consumer"):
    print(config.repository(key).python)
')"
{
  read -r tool_dir
  read -r producer
  read -r consumer
} <<<"$settings"

for interpreter in "$producer" "$consumer"; do
  if [[ ! -x "$interpreter" ]]; then
    echo "setup-coverage: interpreter not found: $interpreter" >&2
    exit 1
  fi
  tag="$("$interpreter" -c 'import sys; print("py%d.%d" % sys.version_info[:2])')"
  target="$tool_dir/$tag"
  if "$interpreter" -c 'import coverage' 2>/dev/null; then
    echo "setup-coverage: $interpreter already has coverage"
  elif [[ -d "$target/coverage" ]]; then
    echo "setup-coverage: $target already has coverage"
  else
    echo "setup-coverage: installing $requirement into $target"
    uv pip install --quiet --python "$interpreter" --target "$target" "$requirement"
  fi
done
