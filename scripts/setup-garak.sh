#!/usr/bin/env bash
# Build the pinned Garak checkout and interpreter used by the execute stage.
#
# Reads tools.garak from config/projects.yaml (repository, ref, revision,
# checkout, interpreter, including their environment overrides). Idempotent:
# an existing checkout at the pinned revision and an existing environment are
# kept; the editable install is refreshed against config/garak-constraints.txt.
#
# Set GARAK_SOURCE to a local clone that already contains the revision to
# avoid a network fetch.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

python_version="3.12"
constraints="$root/config/garak-constraints.txt"

settings="$(uv run --quiet python -c '
import os
from asago_orch.config import load_config
tool = load_config(overrides=os.environ).tools["garak"]
for value in (tool.repository, tool.ref, tool.revision, tool.checkout, tool.interpreter):
    print(value or "")
')"
{
  read -r repository
  read -r ref
  read -r revision
  read -r checkout
  read -r interpreter
} <<<"$settings"

for name in repository revision checkout interpreter; do
  if [[ -z "${!name}" ]]; then
    echo "setup-garak: tools.garak.$name is not configured" >&2
    exit 1
  fi
done

venv="$(dirname "$(dirname "$interpreter")")"
source="${GARAK_SOURCE:-$repository}"

if [[ ! -d "$checkout/.git" ]]; then
  echo "setup-garak: creating checkout at $checkout"
  mkdir -p "$checkout"
  git -C "$checkout" init --quiet
  git -C "$checkout" remote add origin "$repository"
fi
git -C "$checkout" remote set-url origin "$repository"

if ! git -C "$checkout" cat-file -e "$revision^{commit}" 2>/dev/null; then
  echo "setup-garak: fetching $revision from $source"
  if [[ -n "$ref" ]] && git -C "$checkout" fetch --quiet "$source" "$ref" 2>/dev/null; then
    :
  else
    git -C "$checkout" fetch --quiet "$source" "$revision"
  fi
fi

# Garak derives its version from the nearest tag (setuptools-scm), so fetch
# tags when the revision has none reachable.
if ! git -C "$checkout" describe --tags "$revision" >/dev/null 2>&1; then
  git -C "$checkout" fetch --quiet --tags "$source" || true
fi

current="$(git -C "$checkout" rev-parse --verify --quiet HEAD || true)"
if [[ "$current" != "$revision" ]]; then
  if [[ -n "$current" && -n "$(git -C "$checkout" status --porcelain)" ]]; then
    echo "setup-garak: $checkout has local changes; refusing to switch revisions" >&2
    exit 1
  fi
  git -C "$checkout" checkout --quiet --detach "$revision"
fi

if [[ ! -x "$interpreter" ]]; then
  echo "setup-garak: creating environment at $venv"
  uv venv --quiet --python "$python_version" "$venv"
fi
uv pip install --quiet --python "$interpreter" \
  --constraints "$constraints" --editable "$checkout"

"$interpreter" -c 'import garak, openai; print("garak", garak.__version__, "openai", openai.__version__)'
echo "checkout HEAD $(git -C "$checkout" rev-parse HEAD)"
