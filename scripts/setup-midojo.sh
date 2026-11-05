#!/usr/bin/env bash
# Build the pinned MiDojo checkout and interpreter used by the MiDojo tool.
#
# Reads tools.midojo from config/projects.yaml (repository, revision, checkout,
# interpreter, including their environment overrides ASAGO_ORCH_MIDOJO_CHECKOUT
# and ASAGO_ORCH_MIDOJO_PYTHON). It clones MiDojo to the checkout path at the
# full revision and builds a Python 3.12 environment at the interpreter's path
# with the checkout, its core dependencies (openshell included), its
# interception SDK with its `mcp` extra (midojo-sdk: the injection plan an
# episode holds, and the MCP mirror MiDojo's host interceptor serves, on
# fastmcp), and openai. The `suites` extra is not installed: it pulls ogx, which the tool
# does not need. The checkout's uv.lock supplies the dependency versions, so a
# rebuild installs what the lock names, and both MiDojo packages are
# reinstalled from the checkout, so an existing environment moves to a new
# revision with it.
#
# Usage: setup-midojo.sh [--dry-run]
#   --dry-run  print the commands that would run, one per line after "+ ", and
#              change nothing.
#
# Idempotent: an existing checkout at the revision and an existing environment
# are kept; the MiDojo packages in it are rebuilt from the checkout. Set MIDOJO_SOURCE to a local clone that already contains the
# revision to avoid a network fetch.
set -euo pipefail

python_version="3.12"

dry_run=0
case "${1:-}" in
  "") ;;
  --dry-run) dry_run=1 ;;
  *)
    echo "usage: setup-midojo.sh [--dry-run]" >&2
    exit 2
    ;;
esac
if [[ $# -gt 1 ]]; then
  echo "usage: setup-midojo.sh [--dry-run]" >&2
  exit 2
fi

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Where the caller ran the script: a relative MIDOJO_SOURCE names a clone of
# theirs, so resolve it before changing directory.
caller="$(pwd)"
cd "$root"

settings="$(uv run --quiet python -c '
import os
from asago_orch.config import load_config
tool = load_config(overrides=os.environ).tools["midojo"]
for value in (tool.repository, tool.revision, tool.checkout, tool.interpreter):
    print(value or "")
')"
{
  read -r repository
  read -r revision
  read -r checkout
  read -r python
} <<<"$settings"

for name in repository revision checkout python; do
  if [[ -z "${!name}" ]]; then
    echo "setup-midojo: tools.midojo.$name is not configured" >&2
    exit 1
  fi
done
if [[ ! $revision =~ ^[0-9a-f]{40}$ ]]; then
  echo "setup-midojo: tools.midojo.revision must be a full 40-character SHA" >&2
  exit 1
fi

home="$(dirname "$checkout")"
venv="$(dirname "$(dirname "$python")")"
constraints="$home/constraints.txt"
source_url="${MIDOJO_SOURCE:-$repository}"
# The clone commands run inside the checkout, so a relative local source must
# not stay relative: make it the caller's path. A URL stays a URL.
case "$source_url" in
  /* | *://* | *@*:*) ;;
  *) source_url="$caller/$source_url" ;;
esac

# Print the command in dry-run mode; run it otherwise.
step() {
  if [[ $dry_run -eq 0 ]]; then
    "$@"
    return
  fi
  local shown="" word
  for word in "$@"; do
    [[ $word == *[[:space:]]* ]] && word="\"$word\""
    shown+="$word "
  done
  printf '+ %s\n' "${shown% }"
}

# Dry-run plans every step; a real run skips what is already in place.
needed() {
  [[ $dry_run -eq 1 ]] || ! "$@"
}

has_checkout() { [[ -d "$checkout/.git" ]]; }
at_revision() { [[ "$(git -C "$checkout" rev-parse --verify --quiet HEAD || true)" == "$revision" ]]; }
has_venv() { [[ -x "$python" ]]; }

[[ $dry_run -eq 1 ]] || mkdir -p "$home"

if needed has_checkout; then
  step git clone --quiet "$source_url" "$checkout"
fi
if needed at_revision; then
  if [[ $dry_run -eq 0 ]]; then
    if [[ -n "$(git -C "$checkout" status --porcelain)" ]]; then
      echo "setup-midojo: $checkout has local changes; refusing to switch revisions" >&2
      exit 1
    fi
    git -C "$checkout" cat-file -e "$revision^{commit}" 2>/dev/null ||
      git -C "$checkout" fetch --quiet "$source_url" "$revision"
  fi
  step git -C "$checkout" checkout --detach "$revision"
fi

if needed has_venv; then
  step uv venv --python "$python_version" "$venv"
fi

if [[ $dry_run -eq 1 ]]; then
  echo "+ (cd $checkout && uv export --frozen --no-hashes --no-dev --no-emit-project --no-emit-workspace --all-extras --no-annotate --no-header --color never > $constraints)"
else
  (cd "$checkout" && uv export --frozen --no-hashes --no-dev --no-emit-project --no-emit-workspace --all-extras --no-annotate --no-header --color never --quiet) >"$constraints"
fi
step uv pip install --quiet --python "$python" --constraints "$constraints" \
  --reinstall-package midojo --reinstall-package midojo-sdk \
  "$checkout" "$checkout/interception/python-sdk[mcp]" openai

step "$python" -c "import midojo.injection_spec, midojo.interception_host, midojo.verifiers.judge, midojo_sdk.injection, midojo_sdk.mcp, midojo_sdk.rubric_judge, openshell, openai"
step "$venv/bin/midojo-serve" --help

if [[ $dry_run -eq 0 ]]; then
  "$venv/bin/midojo-serve" --help >/dev/null
  "$python" -c '
from importlib import metadata
import sys
print("python", sys.version.split()[0])
for name in ("midojo", "midojo-sdk", "fastmcp", "openshell", "openai"):
    print(name, metadata.version(name))
' | tee "$home/versions.txt"
  echo "checkout HEAD $(git -C "$checkout" rev-parse HEAD)" | tee -a "$home/versions.txt"
fi
