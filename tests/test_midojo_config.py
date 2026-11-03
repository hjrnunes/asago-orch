"""A ``tools.midojo`` entry and its image pin load, and doctor checks them."""

from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path

import pytest
import yaml
from test_tool_selection import ADAPT_STAGE, BASE, _load

from asago_orch.config import ConfigError, ToolImage
from asago_orch.doctor import Finding, check_tool, check_tool_image
from asago_orch.sandbox_image import check_image_record, write_image_record

REPO_ROOT = Path(__file__).resolve().parents[1]


def _committed_midojo_revision() -> str:
    """The MiDojo revision the committed configuration pins, read from the file.

    Reading it keeps this module's fixture and the committed-config test in
    step with each re-pin.
    """

    document = yaml.safe_load(
        (REPO_ROOT / "config" / "projects.yaml").read_text(encoding="utf-8")
    )
    return document["tools"]["midojo"]["revision"]


REVISION = _committed_midojo_revision()

MIDOJO = f"""tools:
  garak:
    repository: https://example.invalid/garak.git
    revision: abc
    adapter: asago-bundle-garak
  midojo:
    repository: https://github.com/hjrnunes/midojo.git
    ref: refs/heads/asago/main
    revision: {REVISION}
    checkout: .runtime/midojo/checkout
    interpreter: .runtime/midojo/venv/bin/python
    adapter: asago-bundle-midojo
default_tools: [garak]
"""


def _midojo(tmp_path: Path):
    return _load(tmp_path, BASE + ADAPT_STAGE + MIDOJO)


def test_the_entry_loads_with_the_existing_tool_keys_and_garak_stays_default(
    tmp_path: Path,
) -> None:
    loaded = _midojo(tmp_path)

    midojo = loaded.tools["midojo"]
    assert (midojo.revision, midojo.adapter) == (REVISION, "asago-bundle-midojo")
    assert midojo.checkout == tmp_path / ".runtime" / "midojo" / "checkout"
    assert midojo.interpreter == tmp_path / ".runtime" / "midojo" / "venv/bin/python"
    assert loaded.default_tools == ("garak",)
    assert loaded.select_tools(()) == ("garak",)
    assert loaded.select_tools(("midojo",)) == ("midojo",)


def test_doctor_only_warns_while_the_checkout_is_absent(tmp_path: Path) -> None:
    state, problem, warning = check_tool(_midojo(tmp_path).tools["midojo"])

    assert state.startswith("MISSING")
    assert problem is None
    assert warning is not None and "scripts/setup-midojo.sh" in warning


def test_doctor_reports_a_checkout_at_another_revision_as_a_problem(
    tmp_path: Path,
) -> None:
    tool = _midojo(tmp_path).tools["midojo"]
    assert tool.checkout is not None and tool.interpreter is not None
    tool.checkout.mkdir(parents=True)
    tool.interpreter.parent.mkdir(parents=True)
    tool.interpreter.write_text("")
    for argv in (
        ["init", "--quiet"],
        [
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "--allow-empty",
            "-qm",
            "x",
        ],
    ):
        subprocess.run(["git", "-C", str(tool.checkout), *argv], check=True)

    state, problem, _warning = check_tool(tool)

    assert state.startswith("REVISION")
    assert problem is not None and REVISION in problem


def test_the_committed_config_keeps_midojo_a_tool_but_not_a_default() -> None:
    from asago_orch.config import load_config

    loaded = load_config()

    assert loaded.default_tools == ("garak",)
    assert loaded.select_tools(()) == ("garak",)
    assert loaded.select_tools(("midojo",)) == ("midojo",)
    midojo = loaded.adapter_tool("midojo")
    assert midojo.adapter == "asago-bundle-midojo"
    assert midojo.revision == REVISION


# The ranges the consumer's MiDojo documents declare (injection-spec.json's
# tool_revision_range), as its compile names them: the consumer compiles
# every new document into its package envelope against one range, 2a794f3
# (TOOL_REVISION_RANGE), the first revision that reads the document's ID and
# covers the merge, result-record and reply-judge work the earlier ranges
# named. Recorded fixtures keep the range they were written with. Orch shows a
# document's range and evaluates none; the pin must contain each lower bound.
EPISODE_RANGES = (">=2a794f3",)
# The consumer module that names them, under its checkout. The compiler lives in
# the asago-injection-spec member; the MiDojo adapter's modules are shims that
# re-export the names, so the ranges are read from the module that declares them.
EPISODE_COMPILE = Path(
    "packages/asago-injection-spec/src/asago_injection_spec/injection_spec_compile.py"
)


def test_the_episode_ranges_are_the_ones_the_consumers_compile_declares() -> None:
    from asago_orch.config import ConfigError, load_config

    try:
        checkout = load_config().repository("consumer").path
    except ConfigError as exc:
        pytest.skip(f"the consumer checkout is not configured: {exc}")
    source = checkout / EPISODE_COMPILE
    if not source.is_file():
        pytest.skip(f"the consumer checkout has no MiDojo compile: {source}")

    declared = {
        node.targets[0].id: node.value.value
        for node in ast.parse(source.read_text(encoding="utf-8")).body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id.endswith("REVISION_RANGE")
        and isinstance(node.value, ast.Constant)
    }

    assert sorted(declared.values()) == sorted(EPISODE_RANGES), declared


@pytest.mark.parametrize("declared", EPISODE_RANGES)
def test_the_pinned_checkout_descends_from_every_episode_range(declared: str) -> None:
    from asago_orch.config import load_config

    checkout = load_config().adapter_tool("midojo").checkout
    if checkout is None or not (checkout / ".git").exists():
        pytest.skip("the pinned MiDojo checkout is absent (scripts/setup-midojo.sh)")
    lower = declared.removeprefix(">=")

    ancestry = subprocess.run(
        ["git", "-C", str(checkout), "merge-base", "--is-ancestor", lower, REVISION],
        check=False,
    )

    assert ancestry.returncode == 0, f"{REVISION} does not descend from {lower}"


IMAGE_REVISION = "eaea0d2dca0bf7c228ef50a8adbf57c370d389c6"
IMAGE_TAG = "asago-mini-agents-sandbox:eaea0d2"


def _with_image(tmp_path: Path, block: str):
    body = MIDOJO.replace(
        "    adapter: asago-bundle-midojo\n",
        "    adapter: asago-bundle-midojo\n" + block,
    )
    return _load(tmp_path, BASE + ADAPT_STAGE + body)


def _image_block(**values: str) -> str:
    fields = {"revision": IMAGE_REVISION, "tag": IMAGE_TAG, **values}
    return "    image:\n" + "".join(
        f"      {key}: {value!r}\n" for key, value in fields.items()
    )


def test_an_image_block_loads_with_the_default_dockerfile(tmp_path: Path) -> None:
    loaded = _with_image(tmp_path, _image_block())

    midojo = loaded.tools["midojo"]
    assert midojo.image == ToolImage(
        revision=IMAGE_REVISION, tag=IMAGE_TAG, dockerfile="Dockerfile.sandbox"
    )
    assert midojo.image_record == tmp_path / ".runtime" / "midojo" / "image.json"
    assert loaded.tools["garak"].image is None
    assert loaded.tools["garak"].image_record is None


def test_an_image_block_keeps_a_named_dockerfile(tmp_path: Path) -> None:
    loaded = _with_image(tmp_path, _image_block(dockerfile="docker/Sandbox"))

    image = loaded.tools["midojo"].image
    assert image is not None and image.dockerfile == "docker/Sandbox"


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"revision": "5f6fe51"}, "revision must be a full 40-character SHA"),
        ({"revision": "Z" * 40}, "revision must be a full 40-character SHA"),
        ({"revision": IMAGE_REVISION.upper()}, "revision must be a full"),
        ({"tag": ""}, "tag must be a non-empty string"),
        ({"tag": "  "}, "tag must be a non-empty string"),
        ({"dockerfile": ""}, "dockerfile must be a non-empty path relative"),
        ({"dockerfile": "/abs/Dockerfile"}, "dockerfile must be a non-empty path"),
        ({"digest": "sha256:x"}, "unknown keys: digest"),
    ],
)
def test_a_malformed_image_block_is_refused(
    tmp_path: Path, values: dict[str, str], message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        _with_image(tmp_path, _image_block(**values))


@pytest.mark.parametrize(
    ("block", "message"),
    [
        (f"    image:\n      revision: {IMAGE_REVISION}\n", "tag must be a non-empty"),
        (f"    image:\n      tag: {IMAGE_TAG}\n", "revision must be a full"),
    ],
)
def test_an_image_block_without_a_tag_or_revision_is_refused(
    tmp_path: Path, block: str, message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        _with_image(tmp_path, block)


def test_an_image_block_needs_the_tool_checkout(tmp_path: Path) -> None:
    body = (
        BASE
        + ADAPT_STAGE
        + MIDOJO.replace("    checkout: .runtime/midojo/checkout\n", "").replace(
            "    adapter: asago-bundle-midojo\n",
            "    adapter: asago-bundle-midojo\n" + _image_block(),
        )
    )

    with pytest.raises(ConfigError, match="image needs the tool's checkout"):
        _load(tmp_path, body)


def test_the_committed_config_pins_the_sandbox_image() -> None:
    from asago_orch.config import load_config

    loaded = load_config()

    assert loaded.tools["midojo"].image == ToolImage(
        revision=IMAGE_REVISION, tag=IMAGE_TAG, dockerfile="Dockerfile.sandbox"
    )
    assert loaded.tools["garak"].image is None


def _record(tmp_path: Path, **values: object) -> Path:
    record = {
        "tag": IMAGE_TAG,
        "image_id": "sha256:" + "e" * 64,
        "revision": IMAGE_REVISION,
        "dockerfile": "Dockerfile.sandbox",
        "built_at": "2026-10-21T12:00:00Z",
        "docker_version": "29.4.0",
        **values,
    }
    path = tmp_path / ".runtime" / "midojo" / "image.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def _imaged(tmp_path: Path):
    return _with_image(tmp_path, _image_block()).tools["midojo"]


def test_doctor_reports_an_image_whose_record_matches_the_pin_as_built(
    tmp_path: Path,
) -> None:
    _record(tmp_path)

    findings = list(check_tool_image(_imaged(tmp_path)))

    assert findings == [
        Finding("line", f"tool midojo     image {IMAGE_TAG} built (sha256:{'e' * 64})")
    ]


def test_doctor_only_warns_while_the_image_is_not_built(tmp_path: Path) -> None:
    findings = list(check_tool_image(_imaged(tmp_path)))

    assert [f.kind for f in findings] == ["line", "warning"]
    assert findings[0].text == f"tool midojo     image {IMAGE_TAG} MISSING"
    assert "no record at" in findings[1].text
    assert "scripts/setup-midojo-image.sh" in findings[1].text


@pytest.mark.parametrize(
    ("values", "detail"),
    [
        ({"tag": "asago-mini-agents-sandbox:0000000"}, "has tag"),
        ({"revision": "0" * 40}, "has revision"),
        ({"dockerfile": "Dockerfile"}, "has dockerfile"),
        ({"image_id": ""}, "lacks a non-empty string image_id"),
        ({"image_id": "  "}, "lacks a non-empty string image_id"),
        ({"image_id": {"id": "sha256:x"}}, "lacks a non-empty string image_id"),
        ({"built_at": 20261021}, "lacks a non-empty string built_at"),
        ({"docker_version": None}, "lacks a non-empty string docker_version"),
    ],
)
def test_doctor_warns_when_the_record_does_not_match_the_pin(
    tmp_path: Path, values: dict[str, object], detail: str
) -> None:
    _record(tmp_path, **values)

    findings = list(check_tool_image(_imaged(tmp_path)))

    assert findings[0].text.endswith("MISSING")
    assert findings[1].kind == "warning" and detail in findings[1].text


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        # Past Python's integer digit limit: json raises a plain ValueError.
        '{"image_id": ' + "1" * 5000 + "}",
        # Nested past the recursion limit: json raises RecursionError.
        "[" * 100_000 + "]" * 100_000,
        "\udcff",
    ],
    ids=["malformed", "huge-int", "deep", "bad-utf8"],
)
def test_doctor_warns_on_an_unreadable_record(tmp_path: Path, text: str) -> None:
    path = _record(tmp_path)
    path.write_bytes(text.encode("utf-8", "surrogateescape"))

    findings = list(check_tool_image(_imaged(tmp_path)))

    assert [f.kind for f in findings] == ["line", "warning"]
    assert "unreadable record" in findings[1].text


def test_doctor_warns_on_a_record_that_is_not_an_object(tmp_path: Path) -> None:
    path = _record(tmp_path)
    path.write_text("[]", encoding="utf-8")

    findings = list(check_tool_image(_imaged(tmp_path)))

    assert findings[1].kind == "warning" and "not a JSON object" in findings[1].text


def test_write_image_record_replaces_the_record_whole(tmp_path: Path) -> None:
    path = _record(tmp_path, tag="old")
    image = _imaged(tmp_path).image
    assert image is not None
    record = json.loads(path.read_text(encoding="utf-8")) | {"tag": IMAGE_TAG}

    write_image_record(path, record)

    assert json.loads(path.read_text(encoding="utf-8")) == record
    assert check_image_record(image, path).built
    assert sorted(p.name for p in path.parent.iterdir()) == ["image.json"]


def test_a_failed_write_keeps_the_old_record_and_leaves_no_temporary_file(
    tmp_path: Path,
) -> None:
    path = _record(tmp_path)
    before = path.read_text(encoding="utf-8")

    with pytest.raises(TypeError):
        write_image_record(path, {"tag": object()})  # type: ignore[dict-item]

    assert path.read_text(encoding="utf-8") == before
    assert sorted(p.name for p in path.parent.iterdir()) == ["image.json"]


def test_check_image_record_returns_the_matching_record(tmp_path: Path) -> None:
    path = _record(tmp_path)
    image = _imaged(tmp_path).image
    assert image is not None

    checked = check_image_record(image, path)

    assert checked.built
    assert checked.record is not None and checked.record["tag"] == IMAGE_TAG


def test_doctor_reports_nothing_for_a_tool_without_an_image(tmp_path: Path) -> None:
    assert list(check_tool_image(_midojo(tmp_path).tools["garak"])) == []
    assert list(check_tool_image(_midojo(tmp_path).tools["midojo"])) == []
