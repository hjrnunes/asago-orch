#!/usr/bin/env bash
# Build the pinned Garak checkout and interpreter used by the execute stage.
#
# Reads tools.garak from config/projects.yaml (repository, ref, revision,
# checkout, interpreter, including their environment overrides). Idempotent:
# an existing checkout at the pinned revision and an existing environment are
# kept; the editable install is refreshed against config/garak-constraints.txt.
#
# Garak's InjectionSpecProbe imports MiDojo, so the environment also gets the
# `midojo` distribution and `midojo_sdk` from the pinned MiDojo checkout
# (`tools.midojo.checkout`), installed with MiDojo's own constraints. Run
# scripts/setup-midojo.sh first: this script does not clone or build MiDojo,
# so the two Python distributions agree with the checkout the MiDojo tool
# runs. `uv pip check` runs afterwards, so a garak constraint that fights
# MiDojo's dependencies fails the build instead of a run.
#
# Set GARAK_SOURCE to a local clone that already contains the revision to
# avoid a network fetch.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Where the caller ran the script: a relative GARAK_SOURCE names a clone of
# theirs, so resolve it before changing directory.
caller="$(pwd)"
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

midojo_settings="$(uv run --quiet python -c '
import os
from asago_orch.config import load_config
tool = load_config(overrides=os.environ).tools["midojo"]
for value in (tool.revision, tool.checkout):
    print(value or "")
')"
{
  read -r midojo_revision
  read -r midojo_checkout
} <<<"$midojo_settings"

for name in repository revision checkout interpreter; do
  if [[ -z "${!name}" ]]; then
    echo "setup-garak: tools.garak.$name is not configured" >&2
    exit 1
  fi
done
if [[ -z "$midojo_checkout" || -z "$midojo_revision" ]]; then
  echo "setup-garak: tools.midojo.checkout and tools.midojo.revision are not configured" >&2
  exit 1
fi

venv="$(dirname "$(dirname "$interpreter")")"
source="${GARAK_SOURCE:-$repository}"
# The fetch runs inside the checkout, so a relative local source must not stay
# relative: make it the caller's path. A URL stays a URL.
case "$source" in
  /* | *://* | *@*:*) ;;
  *) source="$caller/$source" ;;
esac
echo "setup-garak: source $source"
midojo_constraints="$(dirname "$midojo_checkout")/constraints.txt"

if [[ ! -d "$midojo_checkout/.git" ]]; then
  echo "setup-garak: $midojo_checkout is missing; run scripts/setup-midojo.sh first" >&2
  exit 1
fi
if [[ "$(git -C "$midojo_checkout" rev-parse --verify --quiet HEAD || true)" != "$midojo_revision" ]]; then
  echo "setup-garak: $midojo_checkout is not at tools.midojo.revision; run scripts/setup-midojo.sh first" >&2
  exit 1
fi
if [[ ! -f "$midojo_constraints" ]]; then
  echo "setup-garak: $midojo_constraints is missing; run scripts/setup-midojo.sh first" >&2
  exit 1
fi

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

# MiDojo first, so Garak's `midojo` extra requirement is already satisfied by
# the checkout's distributions rather than by PyPI's unrelated `midojo`.
uv pip install --quiet --python "$interpreter" \
  --constraints "$midojo_constraints" \
  --reinstall-package midojo --reinstall-package midojo-sdk \
  "$midojo_checkout" "$midojo_checkout/interception/python-sdk[mcp]"
uv pip install --quiet --python "$interpreter" \
  --constraints "$constraints" --editable "$checkout[midojo]"
uv pip check --python "$interpreter"

"$interpreter" -c '
import garak, midojo, midojo_sdk, openai
print("garak", garak.__version__, "midojo", midojo.__version__ if hasattr(midojo, "__version__") else "installed", "openai", openai.__version__)
'
echo "checkout HEAD $(git -C "$checkout" rev-parse HEAD)"
echo "midojo HEAD $(git -C "$midojo_checkout" rev-parse HEAD)"

