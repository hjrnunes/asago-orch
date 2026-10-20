"""The layout rules the reports' views need beyond the kit's stylesheet.

The views emit a few lists and rows the kit leaves unstyled (a harm's policy
risks, a hazard's tests, the stage strip, the layer notes). Every page that
draws them passes ``PAGE_CSS`` to ``kit.page(..., extra_css=PAGE_CSS)``. The
rules use the kit's color tokens only; ``kit.page`` refuses a literal color.
"""

from __future__ import annotations

PAGE_CSS = (
    # A harm's policy risks: one row per risk, the risk chip then its tags.
    "ul.risks{list-style:none;margin:4px 0 10px;padding:0}"
    "ul.risks li{display:flex;flex-wrap:wrap;gap:4px 6px;align-items:center;"
    "margin:5px 0}"
    # The tests under a hazard or a harm: one ruled line per test.
    "ul.tests{list-style:none;margin:6px 0;padding:0}"
    "ul.tests li{display:flex;flex-wrap:wrap;gap:4px 10px;align-items:baseline;"
    "padding:5px 0;border-bottom:1px solid var(--line)}"
    "ul.tests li:last-child{border-bottom:0}"
    # The policy risks that reached no test: one ruled line per risk.
    "ul.uncovered{list-style:none;margin:6px 0 14px;padding:0}"
    "ul.uncovered li{padding:6px 0;border-bottom:1px solid var(--line)}"
    "ul.uncovered li:last-child{border-bottom:0}"
    # The stage strip: a row of stage chips.
    "ul.stages{list-style:none;display:flex;flex-wrap:wrap;gap:8px;margin:10px 0;"
    "padding:0}"
    "ul.stages li{display:inline-flex;align-items:center;gap:8px;padding:4px 10px;"
    "border:1px solid var(--line);border-radius:999px;background:var(--panel);"
    "font-size:14px}"
    # The notes about layers a run lacks.
    "ul.layers{margin:10px 0;padding-left:20px;color:var(--muted);font-size:14px}"
    "ul.layers li{margin:3px 0}"
    # The sentence that opens a page.
    "p.lead{font-size:17px;margin:12px 0;max-width:78ch}"
    # The governing rule beside the failure criterion in a scenario's lineage.
    ".beside{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:8px 0}"
    ".beside>div{border:1px solid var(--line);border-radius:6px;padding:6px 12px;"
    "background:var(--surface)}"
    ".beside p{margin:4px 0}"
    "@media (max-width:760px){.beside{grid-template-columns:1fr}}"
    # Sub-headings inside a panel (what the test sends, how it decides).
    "h4{font-size:14.5px;margin:14px 0 4px}"
    # A table cell holding a few lines (harms, hazards) keeps them apart.
    "td .stack{display:flex;flex-direction:column;gap:2px}"
)
