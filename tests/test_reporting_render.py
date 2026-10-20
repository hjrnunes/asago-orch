"""The reporting entry point: render_reports and the two L0 pages."""

from __future__ import annotations

import itertools
import re
from pathlib import Path

import pytest
from reporting_support import V1, V2, write_component_tree

import asago_orch.reporting.render as render
from asago_orch import report_kit as kit
from asago_orch.reporting import ReportError, ReportInputs, load_backbone, load_results
from asago_orch.reporting.engineering import render_engineering
from asago_orch.reporting.render import RenderResult, render_reports
from asago_orch.reporting.summary import render_summary
from asago_orch.run.report_results import build_report_results, write_report_results

# Words the summary keeps out; the pages write none of them.
PIPELINE_TERMS = re.compile(
    r"\b(?:ICA|UCA|oracle|detector|package|packages|claim level)\b|unsafe control "
    r"action|\b(?:CL|PM)-\d",
    re.IGNORECASE,
)


def _main(page: str) -> str:
    """Return the text inside ``<main>``, without tags."""

    body = re.search(r"<main>(.*)</main>", page, re.DOTALL)
    assert body, "the page has no <main>"
    return re.sub(r"<[^>]+>", " ", body.group(1))


def _layers(page: str) -> set[str]:
    """Return the layers the page notes as missing."""

    return set(re.findall(r'data-layer="([a-z-]+)"', page))


def test_render_reports_writes_both_pages(tmp_path: Path) -> None:
    inputs = write_component_tree(tmp_path / "run-1", with_execute=True)

    result = render_reports(inputs, tmp_path / "out")

    assert isinstance(result, RenderResult)
    assert result.warnings == ()
    assert result.written == (
        tmp_path / "out" / "summary.html",
        tmp_path / "out" / "engineering.html",
    )
    for path in result.written:
        text = path.read_text(encoding="utf-8")
        assert text.startswith("<!DOCTYPE html>")
        kit.check_offline(text)


def test_render_reports_creates_the_output_directory(tmp_path: Path) -> None:
    inputs = write_component_tree(tmp_path / "run-1")

    render_reports(inputs, tmp_path / "deep" / "out")

    assert (tmp_path / "deep" / "out" / "summary.html").is_file()


def test_the_pages_are_deterministic(tmp_path: Path) -> None:
    inputs = write_component_tree(tmp_path / "run-1")

    render_reports(inputs, tmp_path / "a")
    render_reports(inputs, tmp_path / "b")

    for name in ("summary.html", "engineering.html"):
        assert (tmp_path / "a" / name).read_bytes() == (
            tmp_path / "b" / name
        ).read_bytes()


def test_the_headers_name_the_run_the_record_names(tmp_path: Path) -> None:
    inputs = write_component_tree(tmp_path / "run-7")

    render_reports(inputs, tmp_path / "out")

    for name in ("summary.html", "engineering.html"):
        page = (tmp_path / "out" / name).read_text(encoding="utf-8")
        assert "<b>run-7</b>" in page


def test_a_backbone_that_cannot_load_raises_and_writes_nothing(tmp_path: Path) -> None:
    inputs = ReportInputs(
        generate=tmp_path / "run-1" / "stages" / "generate" / "output"
    )

    with pytest.raises(ReportError, match="policy-coverage.json"):
        render_reports(inputs, tmp_path / "out")

    assert not (tmp_path / "out").exists()


def test_a_page_that_fails_to_render_is_a_warning_and_the_other_page_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> str:
        raise RuntimeError("the map has no columns")

    monkeypatch.setattr(render, "render_summary", broken)
    inputs = write_component_tree(tmp_path / "run-1")

    result = render_reports(inputs, tmp_path / "out")

    assert result.warnings == (
        "summary.html not written: RuntimeError: the map has no columns",
    )
    assert result.written == (tmp_path / "out" / "engineering.html",)
    assert not (tmp_path / "out" / "summary.html").exists()
    assert (tmp_path / "out" / "engineering.html").is_file()


def test_the_engineering_page_failing_leaves_the_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> str:
        raise kit.KitError("a funnel does not foot")

    monkeypatch.setattr(render, "render_engineering", broken)
    inputs = write_component_tree(tmp_path / "run-1")

    result = render_reports(inputs, tmp_path / "out")

    assert result.warnings == (
        "engineering.html not written: KitError: a funnel does not foot",
    )
    assert result.written == (tmp_path / "out" / "summary.html",)


def test_both_pages_failing_gives_two_warnings_and_writes_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> str:
        raise ValueError("nope")

    monkeypatch.setattr(render, "render_summary", broken)
    monkeypatch.setattr(render, "render_engineering", broken)
    inputs = write_component_tree(tmp_path / "run-1")

    result = render_reports(inputs, tmp_path / "out")

    assert result.written == ()
    assert [warning.split(" not written")[0] for warning in result.warnings] == [
        "summary.html",
        "engineering.html",
    ]


def test_an_unreadable_results_file_is_a_warning_and_both_pages_still_render(
    tmp_path: Path,
) -> None:
    root = tmp_path / "run-1"
    write_component_tree(root)
    results = root / "report" / "results.json"
    results.parent.mkdir()
    results.write_text("{not json", encoding="utf-8")

    result = render_reports(
        ReportInputs.from_run(root, results=results), tmp_path / "out"
    )

    assert len(result.written) == 2
    assert [warning.split(":")[0] for warning in result.warnings] == [
        "results not read"
    ]
    assert "ReportError" in result.warnings[0]


def test_an_unreadable_run_record_is_a_warning_and_both_pages_still_render(
    tmp_path: Path,
) -> None:
    root = tmp_path / "run-1"
    inputs = write_component_tree(root)
    (root / "run.json").write_text("[1, 2]", encoding="utf-8")

    result = render_reports(inputs, tmp_path / "out")

    assert len(result.written) == 2
    assert [warning.split(":")[0] for warning in result.warnings] == [
        "run.json not read"
    ]


def test_without_a_run_record_the_engineering_page_says_so(tmp_path: Path) -> None:
    root = tmp_path / "run-1"
    inputs = write_component_tree(root)
    (root / "run.json").unlink()
    inputs = ReportInputs(generate=inputs.generate)

    result = render_reports(inputs, tmp_path / "out")

    assert result.warnings == ()
    engineering = (tmp_path / "out" / "engineering.html").read_text(encoding="utf-8")
    assert 'data-layer="run-record"' in engineering


def test_a_page_sits_in_a_run_only_in_the_report_directory_beside_its_stages(
    tmp_path: Path,
) -> None:
    root = tmp_path / "run-1"
    write_component_tree(root)
    (tmp_path / "elsewhere" / "report").mkdir(parents=True)

    assert render.sits_in_run(root / "report")
    assert render.sits_in_run(root / "report" / ".." / "report")
    assert not render.sits_in_run(tmp_path / "out")
    assert not render.sits_in_run(root / "pages")
    # A directory named report needs the run's stages beside it.
    assert not render.sits_in_run(tmp_path / "elsewhere" / "report")


def test_the_engineering_page_links_into_the_run_only_from_its_report_directory(
    tmp_path: Path,
) -> None:
    root = tmp_path / "run-1"
    inputs = write_component_tree(root, with_execute=True)

    render_reports(inputs, root / "report")
    render_reports(inputs, tmp_path / "out")

    inside = (root / "report" / "engineering.html").read_text(encoding="utf-8")
    outside = (tmp_path / "out" / "engineering.html").read_text(encoding="utf-8")
    assert 'href="../stages/' in inside
    assert 'href="../' not in outside


# --- the optional inputs, in every combination ---------------------------------------

LAYERS = ("author", "adapt", "execute", "results", "attack_flow")
COMBINATIONS = list(itertools.product((True, False), repeat=len(LAYERS)))


def _tree(
    tmp_path: Path, present: dict[str, bool], coverage_version: str = V2
) -> ReportInputs:
    root = tmp_path / "run-1"
    write_component_tree(
        root,
        coverage_version=coverage_version,
        with_author=present["author"],
        with_adapt=present["adapt"],
        with_execute=present["execute"],
        with_attack_flow=present["attack_flow"],
    )
    results = None
    if present["results"]:
        results = write_report_results(
            build_report_results(root), root / "report" / "results.json"
        )
    return ReportInputs.from_run(root, results=results)


@pytest.mark.parametrize(
    "flags",
    COMBINATIONS,
    ids=lambda flags: (
        "+".join(name for name, on in zip(LAYERS, flags, strict=True) if on)
        or "generate-only"
    ),
)
def test_both_pages_render_for_every_combination_of_missing_optional_inputs(
    tmp_path: Path, flags: tuple[bool, ...]
) -> None:
    present = dict(zip(LAYERS, flags, strict=True))
    inputs = _tree(tmp_path, present)

    result = render_reports(inputs, tmp_path / "out")

    assert result.warnings == ()
    assert [path.name for path in result.written] == [
        "summary.html",
        "engineering.html",
    ]
    summary = result.written[0].read_text(encoding="utf-8")
    engineering = result.written[1].read_text(encoding="utf-8")
    absent = {layer.replace("_", "-") for layer in LAYERS if not present[layer]}
    # The engineering page notes every layer that is missing, and only those.
    assert _layers(engineering) == absent
    # The summary notes the layers it shows: not execution, results or the trees.
    assert _layers(summary) == absent & {"author", "adapt"}
    assert not PIPELINE_TERMS.search(_main(summary))


@pytest.mark.parametrize(
    "flags",
    [(True,) * len(LAYERS), (False,) * (len(LAYERS) - 1) + (True,)],
    ids=["v1+all", "v1+attack_flow"],
)
def test_a_v1_run_with_attack_flow_files_renders_its_trees_in_every_case(
    tmp_path: Path, flags: tuple[bool, ...]
) -> None:
    present = dict(zip(LAYERS, flags, strict=True))
    inputs = _tree(tmp_path, present, coverage_version=V1)

    result = render_reports(inputs, tmp_path / "out")

    assert result.warnings == ()
    summary, engineering = (path.read_text(encoding="utf-8") for path in result.written)
    absent = {layer.replace("_", "-") for layer in LAYERS if not present[layer]}
    assert _layers(engineering) == absent
    assert _layers(summary) == absent & {"author", "adapt"}
    # The coverage predates hazards: the trees sit in their own section.
    assert '<section id="attack-trees">' in engineering
    assert engineering.count('<figure class="dg" id="tree-') == 2
    assert '<section id="attack-trees">' not in summary
    assert '<figure class="dg"' not in summary
    assert not PIPELINE_TERMS.search(_main(summary))
    for page in (summary, engineering):
        kit.check_offline(page)


def test_the_missing_layer_notes_say_what_the_page_lacks(tmp_path: Path) -> None:
    inputs = write_component_tree(
        tmp_path / "run-1",
        with_author=False,
        with_adapt=False,
        with_attack_flow=False,
    )

    render_reports(inputs, tmp_path / "out")

    summary = _main((tmp_path / "out" / "summary.html").read_text(encoding="utf-8"))
    assert "No ready-to-run tests were found" in summary
    assert "No tool-specific tests were found" in summary
    engineering = _main(
        (tmp_path / "out" / "engineering.html").read_text(encoding="utf-8")
    )
    assert "stages/author/output" in engineering
    assert "stages/adapt/output" in engineering
    assert "stages/execute/output" in engineering
    assert "No results file" in engineering
    assert "No Attack Flow files" in engineering


# --- the renderers -------------------------------------------------------------------


def test_the_renderers_return_pages_that_pass_the_offline_check(tmp_path: Path) -> None:
    backbone = load_backbone(write_component_tree(tmp_path / "run-1", scenarios=4))

    summary = render_summary(backbone, None, identity=[("Run", "run-1")])
    engineering = render_engineering(
        backbone, None, identity=[("Run", "run-1")], run=None
    )

    for page in (summary, engineering):
        assert isinstance(page, str)
        kit.check_offline(page)
    assert 'data-audience="end user"' in summary
    assert 'data-audience="developer"' in engineering


def test_the_summary_headline_counts_the_analysis_and_the_tests(tmp_path: Path) -> None:
    backbone = load_backbone(write_component_tree(tmp_path / "run-1", scenarios=4))

    metrics = kit.read_metrics(render_summary(backbone, None, identity=[]))

    assert metrics["overview.risks-reached"]["of"] == str(backbone.risk_count)
    assert metrics["overview.tests-written"]["value"] == "4"


def test_results_do_not_change_the_summary_headline(tmp_path: Path) -> None:
    root = tmp_path / "run-1"
    inputs = write_component_tree(root, with_execute=True)
    backbone = load_backbone(inputs)
    results = load_results(
        write_report_results(build_report_results(root), root / "results.json")
    )

    with_results = render_summary(backbone, results, identity=[])
    without = render_summary(backbone, None, identity=[])

    # Results add their own section and change nothing else on the page.
    added = re.search(r'<section id="results">.*?</section>', with_results, re.DOTALL)
    assert added is not None
    assert with_results.replace(added[0], "") == without
