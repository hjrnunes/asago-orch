#!/usr/bin/env bash
# Build the pinned mini-agents sandbox image the MiDojo tool runs the target in.
#
# Reads tools.midojo.image from config/projects.yaml (revision, dockerfile,
# tag) and the target checkout from repositories.target (its path_env
# override ASAGO_ORCH_TARGET included). The build context is `git archive` of
# the revision, so the checkout's working tree and branch do not matter. The
# old record is removed first, and the image is built under the pinned tag
# with `-candidate` appended. It is smoke-checked offline (`--network none`):
# it must run as a non-root user and import mini_agents. Only then does it get
# the pinned tag. The build is recorded in image.json beside the
# MiDojo checkout (ASAGO_ORCH_MIDOJO_CHECKOUT moves it), and a line is
# appended to versions.txt there; doctor compares image.json with the pin.
#
# Usage: setup-midojo-image.sh [--dry-run]
#   --dry-run  check that the source holds the revision and its Dockerfile,
#              print the commands that would run, one per line after "+ ", and
#              run no docker command.
#
# Set MIDOJO_IMAGE_SOURCE to another local clone of mini-agents that contains
# the revision to build from it instead of the target checkout.
set -euo pipefail

dry_run=0
case "${1:-}" in
  "") ;;
  --dry-run) dry_run=1 ;;
  *)
    echo "usage: setup-midojo-image.sh [--dry-run]" >&2
    exit 2
    ;;
esac
if [[ $# -gt 1 ]]; then
  echo "usage: setup-midojo-image.sh [--dry-run]" >&2
  exit 2
fi

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Where the caller ran the script: a relative MIDOJO_IMAGE_SOURCE names a
# clone of theirs, so resolve it before changing directory.
caller="$(pwd)"
cd "$root"

settings="$(uv run --quiet python -c '
import os
from asago_orch.config import load_config
config = load_config(overrides=os.environ)
tool = config.tools["midojo"]
image = tool.image
pinned = (image.revision, image.dockerfile, image.tag) if image else ("", "", "")
for value in (*pinned, tool.image_record, config.repositories["target"].path):
    print(value or "")
')"
{
  read -r revision
  read -r dockerfile
  read -r tag
  read -r record
  read -r target
} <<<"$settings"

for name in revision dockerfile tag; do
  if [[ -z "${!name}" ]]; then
    echo "setup-midojo-image: tools.midojo.image.$name is not configured" >&2
    exit 1
  fi
done
if [[ ! $revision =~ ^[0-9a-f]{40}$ ]]; then
  echo "setup-midojo-image: tools.midojo.image.revision must be a full 40-character SHA" >&2
  exit 1
fi

source_dir="${MIDOJO_IMAGE_SOURCE:-$target}"
# The archive runs from this directory, so a relative local source must not
# stay relative: make it the caller's path.
[[ $source_dir == /* ]] || source_dir="$caller/$source_dir"
home="$(dirname "$record")"
versions="$home/versions.txt"

if ! git -C "$source_dir" cat-file -e "$revision^{commit}" 2>/dev/null; then
  echo "setup-midojo-image: revision $revision is not in $source_dir;" \
    "fetch it there or set MIDOJO_IMAGE_SOURCE to a clone that has it" >&2
  exit 1
fi
if ! git -C "$source_dir" cat-file -e "$revision:$dockerfile" 2>/dev/null; then
  echo "setup-midojo-image: $dockerfile is missing at $revision in $source_dir" >&2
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

# Build under a candidate tag and give the image the pinned tag only after
# every check passes, so a rejected build never carries the pin.
candidate="$tag-candidate"
archive=(git -C "$source_dir" archive --format=tar "$revision")
build=(docker build --file "$dockerfile" --tag "$candidate"
  --label "org.opencontainers.image.revision=$revision" -)
offline=(docker run --rm --network none)
user_id=("${offline[@]}" --entrypoint id "$candidate" -u)
import_check=("${offline[@]}" --entrypoint python "$candidate" -c "import mini_agents")
image_id=(docker image inspect --format "{{.Id}}" "$candidate")
docker_version=(docker version --format "{{.Server.Version}}")
pin=(docker tag "$candidate" "$tag")
untag=(docker image rm "$candidate")

if [[ $dry_run -eq 1 ]]; then
  echo "+ rm -f $record"
  echo "+ ${archive[*]} | ${build[*]}"
  step "${user_id[@]}"
  step "${import_check[@]}"
  step "${image_id[@]}"
  step "${docker_version[@]}"
  step "${pin[@]}"
  step "${untag[@]}"
  echo "+ (write $record and append a line to $versions)"
  exit 0
fi

# The old record stops matching the pin before anything can change the image.
rm -f "$record"

"${archive[@]}" | "${build[@]}"

uid="$("${user_id[@]}")"
if [[ ! $uid =~ ^[0-9]+$ || $uid -eq 0 ]]; then
  echo "setup-midojo-image: $tag runs as user id '$uid'; the sandbox needs a non-root user" >&2
  exit 1
fi
"${import_check[@]}"

id="$("${image_id[@]}")"
version="$("${docker_version[@]}")"
built_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

"${pin[@]}"
"${untag[@]}" >/dev/null

mkdir -p "$home"
uv run --quiet python -c '
import sys
from pathlib import Path
from asago_orch.sandbox_image import RECORD_KEYS, write_image_record
write_image_record(Path(sys.argv[1]), dict(zip(RECORD_KEYS, sys.argv[2:], strict=True)))
' "$record" "$tag" "$id" "$revision" "$dockerfile" "$built_at" "$version"
echo "image $tag $id mini-agents $revision $dockerfile" | tee -a "$versions"
