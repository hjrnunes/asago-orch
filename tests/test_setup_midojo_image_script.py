"""scripts/setup-midojo-image.sh builds tools.midojo.image from a git archive.

Fake ``git`` and ``docker`` executables on PATH log their arguments, so no
test reads a real checkout or builds a real image.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from asago_orch.config import ToolImage, load_config
from asago_orch.sandbox_image import RECORD_KEYS, check_image_record

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "setup-midojo-image.sh"


def _pinned_image() -> ToolImage:
    image = load_config().tools["midojo"].image
    assert image is not None
    return image


IMAGE = _pinned_image()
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
  archive) printf 'archive of %s' "$5" ;;
  *) exit 99 ;;
esac
"""

FAKE_DOCKER = f"""#!/usr/bin/env bash
echo "docker $*" >>"$FAKE_LOG"
case "$1" in
  build) cat >"$FAKE_CONTEXT" ;;
  run)
    if [[ " $* " == *" --entrypoint id "* ]]; then echo "${{FAKE_UID:-1500}}"; fi
    ;;
  image) echo {IMAGE_ID} ;;
  version) echo 29.4.0 ;;
  *) exit 99 ;;
esac
"""


def _executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def run_script(
    tmp_path: Path, *flags: str, **fakes: str
) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    _executable(bin_dir / "git", FAKE_GIT)
    _executable(bin_dir / "docker", FAKE_DOCKER)
    (tmp_path / "source").mkdir(exist_ok=True)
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
        MIDOJO_IMAGE_SOURCE=str(tmp_path / "source"),
        **fakes,
    )
    return subprocess.run(
        ["bash", str(SCRIPT), *flags],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=REPO_ROOT,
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


def test_the_plan_builds_the_archive_of_the_revision_with_the_pinned_tag(
    tmp_path: Path,
) -> None:
    commands = planned(tmp_path)

    source = tmp_path / "source"
    assert commands[0] == (
        f"git -C {source} archive --format=tar {IMAGE.revision} | "
        f"docker build --file {IMAGE.dockerfile} --tag {IMAGE.tag} "
        f"--label org.opencontainers.image.revision={IMAGE.revision} -"
    )


def test_the_plan_smoke_checks_offline_and_records_the_build(tmp_path: Path) -> None:
    commands = planned(tmp_path)

    offline = "docker run --rm --network none"
    assert f"{offline} --entrypoint id {IMAGE.tag} -u" in commands
    assert (
        f'{offline} --entrypoint python {IMAGE.tag} -c "import mini_agents"' in commands
    )
    assert f"docker image inspect --format {{{{.Id}}}} {IMAGE.tag}" in commands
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
    docker = calls(tmp_path, "docker ")
    assert docker[0].startswith(f"docker build --file {IMAGE.dockerfile} ")
    assert docker[1:3] == [
        f"docker run --rm --network none --entrypoint id {IMAGE.tag} -u",
        f"docker run --rm --network none --entrypoint python {IMAGE.tag} "
        "-c import mini_agents",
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
    done = run_script(tmp_path, FAKE_UID="0")

    assert done.returncode == 1
    assert "needs a non-root user" in done.stderr
    assert not (tmp_path / "midojo" / "image.json").exists()
