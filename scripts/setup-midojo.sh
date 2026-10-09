#!/usr/bin/env bash
# Build the pinned MiDojo checkout and interpreter used by the MiDojo tool.
#
# Creates $MIDOJO_HOME/{checkout,venv} (default .runtime/midojo): a clone of
# MiDojo checked out at the full revision below, and a Python 3.12 environment
# with the checkout, its core dependencies (openshell included), and openai.
# The `suites` extra is not installed: it pulls ogx, which the tool does not
# need. The checkout's uv.lock supplies the dependency versions, so a rebuild
# installs what the lock names.
#
# Usage: setup-midojo.sh [--dry-run]
#   --dry-run  print the commands that would run, one per line after "+ ", and
#              change nothing.
#
# Idempotent: an existing checkout at the revision and an existing environment
# are kept. Set MIDOJO_SOURCE to a local clone that already contains the
# revision to avoid a network fetch.
set -euo pipefail

repository="https://github.com/asago-ai/midojo.git"
revision="9ceb22e35c36f5e57bc091ddc805030cf4d23636"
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
home="${MIDOJO_HOME:-$root/.runtime/midojo}"
checkout="$home/checkout"
venv="$home/venv"
python="$venv/bin/python"
constraints="$home/constraints.txt"
source_url="${MIDOJO_SOURCE:-$repository}"

if [[ ! $revision =~ ^[0-9a-f]{40}$ ]]; then
  echo "setup-midojo: the revision must be a full 40-character SHA" >&2
  exit 1
fi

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
step uv pip install --quiet --python "$python" --constraints "$constraints" "$checkout" openai

step "$python" -c "import midojo, openshell, openai"
step "$venv/bin/midojo-serve" --help

if [[ $dry_run -eq 0 ]]; then
  "$venv/bin/midojo-serve" --help >/dev/null
  "$python" -c '
from importlib import metadata
import sys
print("python", sys.version.split()[0])
for name in ("midojo", "openshell", "openai"):
    print(name, metadata.version(name))
' | tee "$home/versions.txt"
  echo "checkout HEAD $(git -C "$checkout" rev-parse HEAD)" | tee -a "$home/versions.txt"
fi
