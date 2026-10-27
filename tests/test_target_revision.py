"""The run record names the commit of the target checkout a run started from.

A target whose ``declarations`` block names a configured repository reads its
declaration files from that checkout, so ``run.json``'s target record carries
``revision``: the checkout's full ``HEAD`` commit and whether its working tree
was dirty when the run started. A target without such a checkout (files beside
``target.yaml``, a directory that is not a git repository, git unavailable)
records a null revision, and the run goes on. The reports show the revision
beside the declaration digests. Reuse does not compare it: the digests decide.
Each checkout here is a git repository made in the test's own directory.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from test_execute import TARGET
from test_reuse_target import ScoredPipeline, _refuse, _saved
from use_case_fixtures import DECLARATION_FILES

from asago_orch.__main__ import _target_document, _target_revision
from asago_orch.config import load_config
from asago_orch.pins import capture_pins
from asago_orch.reporting.views.provenance import run_provenance
from asago_orch.run.report_results import build_report_results

# Where the declaration files lie inside the target checkout.
DECLARATIONS = "declarations/demo"
_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@e",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@e",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(path: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, **_GIT_ENV},
    )
    return completed.stdout.strip()


def _commit(path: Path, message: str) -> str:
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", message)
    return _git(path, "rev-parse", "HEAD")


class CheckoutPipeline(ScoredPipeline):
    """The scored pipeline whose target reads its declarations from a checkout.

    The target's tools list and runtime spec move into the configured
    ``target`` repository, as the shipped targets read the mini-agents
    checkout's own files; ``git`` makes that directory a repository.
    """

    def __init__(self, tmp_path: Path, *, git: bool = True) -> None:
        super().__init__(tmp_path)
        self.checkout = self.config.repository("target").path
        directory = self.checkout / DECLARATIONS
        directory.mkdir(parents=True)
        beside = self.config.target_root / TARGET
        for name in DECLARATION_FILES:
            shutil.move(beside / name, directory / name)
        manifest = beside / "target.yaml"
        entry = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        entry["declarations"] = {"repository": "target", "path": DECLARATIONS}
        manifest.write_text(yaml.safe_dump(entry), encoding="utf-8")
        self.config = load_config(self.config.source)
        self.head = None
        if git:
            _git(self.checkout, "init", "-q")
            self.head = _commit(self.checkout, "declarations")

    def revision(self, run_id: str):
        return self.document(run_id)["target"]["revision"]


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CheckoutPipeline:
    pipeline = CheckoutPipeline(tmp_path)
    _saved(pipeline, monkeypatch)
    return pipeline


# --- recording at run start -----------------------------------------------


def test_a_run_records_the_target_checkout_s_commit_beside_its_digests(
    checkout: CheckoutPipeline,
) -> None:
    target = checkout.document("src")["target"]

    assert target["revision"] == {"commit": checkout.head, "dirty": False}
    assert re.fullmatch(r"[0-9a-f]{40}", target["revision"]["commit"])
    assert target["declarations"]["repository"] == "target"
    assert set(target["declarations"]["files"]) == set(DECLARATION_FILES)
    # The revision is the target repository's pin, captured at the same start.
    pin = checkout.document("src")["pins"]["repositories"]["target"]
    assert (pin["commit"], pin["dirty"]) == (checkout.head, False)


@pytest.mark.parametrize("change", ["untracked", "modified"])
def test_a_dirty_target_checkout_records_dirty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    pipeline = CheckoutPipeline(tmp_path)
    if change == "untracked":
        (pipeline.checkout / "notes.txt").write_text("draft\n", encoding="utf-8")
    else:
        path = pipeline.checkout / DECLARATIONS / "runtime-spec.yaml"
        path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")

    _saved(pipeline, monkeypatch)

    assert pipeline.revision("src") == {"commit": pipeline.head, "dirty": True}


def test_an_untracked_file_is_dirty_even_when_git_config_hides_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = CheckoutPipeline(tmp_path)
    _git(pipeline.checkout, "config", "status.showUntrackedFiles", "no")
    (pipeline.checkout / "notes.txt").write_text("draft\n", encoding="utf-8")
    assert _git(pipeline.checkout, "status", "--porcelain") == ""

    _saved(pipeline, monkeypatch)

    assert pipeline.revision("src") == {"commit": pipeline.head, "dirty": True}
    # The repository pin keeps its configurable flag, which the stage
    # fingerprints read.
    pin = pipeline.document("src")["pins"]["repositories"]["target"]
    assert (pin["commit"], pin["dirty"]) == (pipeline.head, False)


def test_a_target_checkout_that_is_not_a_git_repository_records_null(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = _saved(CheckoutPipeline(tmp_path, git=False), monkeypatch)

    document = pipeline.document("src")
    assert document["outcome"] == "succeeded"
    assert document["target"]["revision"] is None
    assert document["target"]["declarations"]["repository"] == "target"


def test_a_target_whose_files_lie_beside_target_yaml_records_null(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = _saved(ScoredPipeline(tmp_path), monkeypatch)
    # Even when the directory beside target.yaml is in a git repository.
    _git(tmp_path, "init", "-q")
    _commit(tmp_path, "everything")
    assert pipeline.run_for(TARGET, "again") == 0

    for run_id in ("src", "again"):
        target = pipeline.document(run_id)["target"]
        assert target["declarations"]["repository"] is None
        assert target["revision"] is None


def test_without_git_the_revision_is_null(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = CheckoutPipeline(tmp_path)
    use_case = pipeline.config.use_case(TARGET)

    def unavailable(*_args: object, **_kwargs: object) -> None:
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "run", unavailable)
    pins = capture_pins(pipeline.config)

    document = _target_document(use_case, pins=pins)

    assert _target_revision(use_case.target, pins) is None
    assert document is not None and document["revision"] is None


def test_without_pins_the_revision_is_null(tmp_path: Path) -> None:
    pipeline = CheckoutPipeline(tmp_path)

    document = _target_document(pipeline.config.use_case(TARGET))

    assert document is not None and document["revision"] is None


# --- reports --------------------------------------------------------------


def _text(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def test_the_provenance_shows_the_revision_beside_the_declaration_digests(
    checkout: CheckoutPipeline,
) -> None:
    document = checkout.document("src")
    files = document["target"]["declarations"]["files"]

    text = _text(run_provenance(document))

    assert f"Target {TARGET}" in text
    assert "Declarations repository target" in text
    assert f"Checkout commit {checkout.head}" in text
    assert "Checkout dirty no" in text
    for name in DECLARATION_FILES:
        assert f"{name} {files[name]['sha256']}" in text


def test_the_provenance_shows_a_dirty_checkout(checkout: CheckoutPipeline) -> None:
    document = checkout.document("src")
    document["target"]["revision"]["dirty"] = True

    assert "Checkout dirty yes" in _text(run_provenance(document))


def test_the_provenance_names_a_target_without_a_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = _saved(ScoredPipeline(tmp_path), monkeypatch)

    text = _text(run_provenance(pipeline.document("src")))

    assert "Declarations repository beside target.yaml" in text
    assert "Checkout commit no git checkout" in text
    assert "Checkout dirty no git checkout" in text


# --- records from before the revision ---------------------------------------


def _drop_revision(pipeline: ScoredPipeline, run_id: str = "src") -> dict:
    path = pipeline.runs / run_id / "run.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    del document["target"]["revision"]
    path.write_text(json.dumps(document), encoding="utf-8")
    return document


def test_a_record_from_before_the_revision_still_reports(
    checkout: CheckoutPipeline,
) -> None:
    document = _drop_revision(checkout)

    text = _text(run_provenance(document))
    results = build_report_results(checkout.runs / "src")

    assert "Checkout commit not recorded" in text
    assert "Checkout dirty not recorded" in text
    assert results["target"] == TARGET


def test_a_record_from_before_the_revision_is_reused(
    checkout: CheckoutPipeline,
) -> None:
    _drop_revision(checkout)

    assert (
        checkout.run_for(TARGET, "resumed", "--from", "execute", "--reuse", "src") == 0
    )
    assert checkout.revision("resumed") == {"commit": checkout.head, "dirty": False}


# --- reuse ----------------------------------------------------------------


def test_a_source_at_another_commit_is_reused_when_the_digests_match(
    checkout: CheckoutPipeline,
) -> None:
    (checkout.checkout / "README.md").write_text("later\n", encoding="utf-8")
    later = _commit(checkout.checkout, "later")
    assert later != checkout.head

    assert (
        checkout.run_for(TARGET, "resumed", "--from", "execute", "--reuse", "src") == 0
    )

    resumed = checkout.document("resumed")
    assert resumed["stages"]["author"] == "reused"
    assert resumed["target"]["revision"] == {"commit": later, "dirty": False}
    assert checkout.revision("src") == {"commit": checkout.head, "dirty": False}


def test_a_source_from_a_dirty_checkout_is_reused_when_the_digests_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = CheckoutPipeline(tmp_path)
    notes = pipeline.checkout / "notes.txt"
    notes.write_text("draft\n", encoding="utf-8")
    _saved(pipeline, monkeypatch)
    assert pipeline.revision("src") == {"commit": pipeline.head, "dirty": True}
    notes.unlink()

    assert (
        pipeline.run_for(TARGET, "resumed", "--from", "execute", "--reuse", "src") == 0
    )
    resumed = pipeline.document("resumed")
    assert resumed["stages"]["author"] == "reused"
    assert resumed["target"]["revision"] == {"commit": pipeline.head, "dirty": False}


def test_a_source_at_another_commit_with_other_digests_is_refused(
    checkout: CheckoutPipeline,
) -> None:
    path = checkout.checkout / DECLARATIONS / "runtime-spec.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    _commit(checkout.checkout, "changed spec")

    _refuse(
        checkout,
        "its target's runtime-spec.yaml was sha256",
        "--from",
        "execute",
        "--reuse",
        "src",
        use_case=TARGET,
    )
