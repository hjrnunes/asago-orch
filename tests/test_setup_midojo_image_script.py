"""scripts/setup-midojo-image.sh builds tools.midojo.image from a git archive.

Fake ``git`` and ``docker`` executables on PATH log their arguments, and a
``FAKE_FAIL_*`` variable makes one of their steps fail, so no test reads a
real checkout or builds a real image.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from asago_orch.config import ToolImage, load_config
from asago_orch.sandbox_image import RECORD_KEYS, check_image_record

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "setup-midojo-image.sh"


def _pinned_image() -> ToolImage:
    image = load_config().tools["midojo"].image
    assert image is not None
    return image


IMAGE = _pinned_image()
CANDIDATE = f"{IMAGE.tag}-candidate"
IMAGE_ID = "sha256:" + "f" * 64

FAKE_GIT = """#!/usr/bin/env bash
echo "git $*" >>"$FAKE_LOG"
if [[ $1 != -C ]]; then exec "$REAL_GIT" "$@"; fi
case "$3" in
  cat-file)
    case "$5" in
      *"^{commit}") [[ -z ${FAKE_NO_REVISION:-} ]] ;;
      *) [[ -z ${FAKE_NO_DOCKERFILE:-} ]] ;;
    esac
    ;;
  archive)
    [[ -z ${FAKE_FAIL_ARCHIVE:-} ]] || exit 1
    printf 'archive of %s' "$5"
    ;;
  *) exit 99 ;;
esac
"""

FAKE_DOCKER = f"""#!/usr/bin/env bash
echo "docker $*" >>"$FAKE_LOG"
case "$1 $2" in
  build*)
    cat >"$FAKE_CONTEXT"
    [[ -z ${{FAKE_FAIL_BUILD:-}} ]]
    ;;
  run*)
    if [[ " $* " == *" --entrypoint id "* ]]; then echo "${{FAKE_UID:-1500}}"; fi
    if [[ " $* " == *" --entrypoint python "* ]]; then
      [[ -z ${{FAKE_FAIL_IMPORT:-}} ]]
    fi
    ;;
  "image inspect")
    [[ -z ${{FAKE_FAIL_INSPECT:-}} ]] || exit 1
    echo {IMAGE_ID}
    ;;
  "image rm") echo "Untagged: $3" ;;
  version*)
    [[ -z ${{FAKE_FAIL_VERSION:-}} ]] || exit 1
    echo 29.4.0
    ;;
  tag*) ;;
  *) exit 99 ;;
esac
"""


def _executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def run_script(
    tmp_path: Path,
    *flags: str,
    source_override: bool = True,
    cwd: Path = REPO_ROOT,
    source: str | None = None,
    **fakes: str,
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    _executable(bin_dir / "git", FAKE_GIT)
    _executable(bin_dir / "docker", FAKE_DOCKER)
    (tmp_path / "source").mkdir(exist_ok=True)
    source_env = {"MIDOJO_IMAGE_SOURCE": source or str(tmp_path / "source")}
    if not source_override:
        source_env = {"ASAGO_ORCH_TARGET": str(tmp_path / "target")}
    env = {
        key: os.environ[key]
        for key in ("HOME", "TMPDIR", "UV_CACHE_DIR")
        if key in os.environ
    }
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        REAL_GIT=subprocess.check_output(["which", "git"], text=True).strip(),
        FAKE_LOG=str(tmp_path / "calls.log"),
        FAKE_CONTEXT=str(tmp_path / "context.tar"),
        ASAGO_ORCH_MIDOJO_CHECKOUT=str(tmp_path / "midojo" / "checkout"),
        **source_env,
        **fakes,
    )
    return subprocess.run(
        ["bash", str(SCRIPT), *flags],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=cwd,
    )


def calls(tmp_path: Path, prefix: str) -> list[str]:
    """Return the logged calls that start with ``prefix``."""

    log = tmp_path / "calls.log"
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return [line for line in lines if line.startswith(prefix)]


def planned(tmp_path: Path) -> list[str]:
    done = run_script(tmp_path, "--dry-run")
    assert done.returncode == 0, done.stderr
    return [line[2:] for line in done.stdout.splitlines() if line.startswith("+ ")]


def test_the_config_pins_the_image_to_a_full_target_sha() -> None:
    assert re.fullmatch(r"[0-9a-f]{40}", IMAGE.revision)
    assert IMAGE.dockerfile == "Dockerfile.sandbox"
    assert IMAGE.tag == f"asago-mini-agents-sandbox:{IMAGE.revision[:7]}"


def test_the_script_holds_neither_the_tag_nor_the_pin() -> None:
    text = SCRIPT.read_text(encoding="utf-8")

    assert IMAGE.revision not in text
    assert IMAGE.tag not in text
    assert not re.findall(r"\b[0-9a-f]{40}\b", text)


def _valid_record(tmp_path: Path) -> Path:
    path = tmp_path / "midojo" / "image.json"
    path.parent.mkdir(parents=True)
    record = {
        "tag": IMAGE.tag,
        "image_id": "sha256:" + "0" * 64,
        "revision": IMAGE.revision,
        "dockerfile": IMAGE.dockerfile,
        "built_at": "2026-10-20T12:00:00Z",
        "docker_version": "29.4.0",
    }
    path.write_text(json.dumps(record), encoding="utf-8")
    assert check_image_record(IMAGE, path).built
    return path


def test_a_relative_image_source_names_the_callers_clone(tmp_path: Path) -> None:
    """``MIDOJO_IMAGE_SOURCE=../clone`` names the caller's clone, not the root's.

    The script changes to the repository root before it reads the clone, so a
    relative source kept as it came would resolve against the root.
    """

    caller = tmp_path / "workspace" / "asago-orch"
    caller.mkdir(parents=True)
    done = run_script(tmp_path, "--dry-run", cwd=caller, source="../source")

    assert done.returncode == 0, done.stderr
    (archive,) = [line for line in done.stdout.splitlines() if " archive " in line]
    # "+ git -C <source> archive --format=tar <revision> | ..."
    used = archive.split()[3]
    expected = tmp_path / "workspace" / "source"
    assert os.path.realpath(used) == os.path.realpath(expected)
    assert Path(used).is_absolute()


def test_the_plan_removes_the_record_then_builds_the_archive_as_a_candidate(
    tmp_path: Path,
) -> None:
    commands = planned(tmp_path)

    source = tmp_path / "source"
    assert commands[:2] == [
        f"rm -f {tmp_path / 'midojo' / 'image.json'}",
        f"git -C {source} archive --format=tar {IMAGE.revision} | "
        f"docker build --file {IMAGE.dockerfile} --tag {CANDIDATE} "
        f"--label org.opencontainers.image.revision={IMAGE.revision} -",
    ]


def test_the_plan_gives_the_pinned_tag_only_after_every_check(
    tmp_path: Path,
) -> None:
    commands = planned(tmp_path)

    assert commands[-3:-1] == [
        f"docker tag {CANDIDATE} {IMAGE.tag}",
        f"docker image rm {CANDIDATE}",
    ]


def test_the_plan_smoke_checks_offline_and_records_the_build(tmp_path: Path) -> None:
    commands = planned(tmp_path)

    offline = "docker run --rm --network none"
    assert f"{offline} --entrypoint id {CANDIDATE} -u" in commands
    assert (
        f'{offline} --entrypoint python {CANDIDATE} -c "import mini_agents"' in commands
    )
    assert f"docker image inspect --format {{{{.Id}}}} {CANDIDATE}" in commands
    home = tmp_path / "midojo"
    assert commands[-1] == (
        f"(write {home}/image.json and append a line to {home}/versions.txt)"
    )


def test_a_dry_run_checks_the_source_but_runs_no_docker_and_creates_nothing(
    tmp_path: Path,
) -> None:
    planned(tmp_path)

    source = tmp_path / "source"
    assert calls(tmp_path, "git -C ") == [
        f"git -C {source} cat-file -e {IMAGE.revision}^{{commit}}",
        f"git -C {source} cat-file -e {IMAGE.revision}:{IMAGE.dockerfile}",
    ]
    assert calls(tmp_path, "docker ") == []
    assert not (tmp_path / "midojo").exists()


def test_without_an_override_the_target_checkout_is_the_source(
    tmp_path: Path,
) -> None:
    done = run_script(tmp_path, source_override=False)

    assert done.returncode == 0, done.stderr
    target = tmp_path / "target"
    assert calls(tmp_path, "git -C ") == [
        f"git -C {target} cat-file -e {IMAGE.revision}^{{commit}}",
        f"git -C {target} cat-file -e {IMAGE.revision}:{IMAGE.dockerfile}",
        f"git -C {target} archive --format=tar {IMAGE.revision}",
    ]


def test_a_revision_absent_from_the_source_is_refused(tmp_path: Path) -> None:
    done = run_script(tmp_path, "--dry-run", FAKE_NO_REVISION="1")

    assert done.returncode == 1
    assert f"revision {IMAGE.revision} is not in {tmp_path / 'source'}" in done.stderr
    assert "MIDOJO_IMAGE_SOURCE" in done.stderr
    assert calls(tmp_path, "docker ") == []


def test_a_dockerfile_absent_at_the_revision_is_refused(tmp_path: Path) -> None:
    done = run_script(tmp_path, FAKE_NO_DOCKERFILE="1")

    assert done.returncode == 1
    assert (
        f"{IMAGE.dockerfile} is missing at {IMAGE.revision} in {tmp_path / 'source'}"
        in done.stderr
    )
    assert calls(tmp_path, "docker ") == []


def test_an_unknown_flag_is_refused(tmp_path: Path) -> None:
    done = run_script(tmp_path, "--bogus")

    assert done.returncode == 2
    assert not (tmp_path / "calls.log").exists()


def test_a_build_streams_the_archive_to_docker_and_smoke_checks_it(
    tmp_path: Path,
) -> None:
    done = run_script(tmp_path)

    assert done.returncode == 0, done.stderr
    context = (tmp_path / "context.tar").read_text(encoding="utf-8")
    assert context == f"archive of {IMAGE.revision}"
    assert calls(tmp_path, "docker ") == [
        f"docker build --file {IMAGE.dockerfile} --tag {CANDIDATE} "
        f"--label org.opencontainers.image.revision={IMAGE.revision} -",
        f"docker run --rm --network none --entrypoint id {CANDIDATE} -u",
        f"docker run --rm --network none --entrypoint python {CANDIDATE} "
        "-c import mini_agents",
        f"docker image inspect --format {{{{.Id}}}} {CANDIDATE}",
        "docker version --format {{.Server.Version}}",
        f"docker tag {CANDIDATE} {IMAGE.tag}",
        f"docker image rm {CANDIDATE}",
    ]


def test_a_build_writes_image_json_that_matches_the_pin(tmp_path: Path) -> None:
    done = run_script(tmp_path)

    assert done.returncode == 0, done.stderr
    record_path = tmp_path / "midojo" / "image.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert tuple(record) == RECORD_KEYS
    assert {key: record[key] for key in RECORD_KEYS if key != "built_at"} == {
        "tag": IMAGE.tag,
        "image_id": IMAGE_ID,
        "revision": IMAGE.revision,
        "dockerfile": IMAGE.dockerfile,
        "docker_version": "29.4.0",
    }
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", record["built_at"])
    assert check_image_record(IMAGE, record_path).built


def test_a_build_appends_its_line_to_versions_txt(tmp_path: Path) -> None:
    versions = tmp_path / "midojo" / "versions.txt"
    versions.parent.mkdir()
    versions.write_text("midojo 0.1.0\n", encoding="utf-8")

    done = run_script(tmp_path)

    assert done.returncode == 0, done.stderr
    assert versions.read_text(encoding="utf-8").splitlines() == [
        "midojo 0.1.0",
        f"image {IMAGE.tag} {IMAGE_ID} mini-agents {IMAGE.revision} {IMAGE.dockerfile}",
    ]


def test_an_image_that_runs_as_root_is_refused_and_not_recorded(
    tmp_path: Path,
) -> None:
    record = _valid_record(tmp_path)

    done = run_script(tmp_path, FAKE_UID="0")

    assert done.returncode == 1
    assert "needs a non-root user" in done.stderr
    assert not record.exists()
    assert not calls(tmp_path, "docker tag ")


@pytest.mark.parametrize(
    "failure",
    [
        "FAKE_FAIL_ARCHIVE",
        "FAKE_FAIL_BUILD",
        "FAKE_FAIL_IMPORT",
        "FAKE_FAIL_INSPECT",
        "FAKE_FAIL_VERSION",
    ],
)
def test_a_failed_step_leaves_no_record_and_never_applies_the_pinned_tag(
    tmp_path: Path, failure: str
) -> None:
    record = _valid_record(tmp_path)

    done = run_script(tmp_path, **{failure: "1"})

    assert done.returncode != 0
    assert not check_image_record(IMAGE, record).built
    assert not calls(tmp_path, "docker tag ")
    assert all(IMAGE.tag + " " not in f"{call} " for call in calls(tmp_path, "docker "))
    assert list(record.parent.glob(".image.json.*")) == []
