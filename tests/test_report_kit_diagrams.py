"""The kit's diagram parts: a flow map, an and-or diagram, and a save control.

The and-or diagram is drawn offline as SVG; its Mermaid source sits beside it
for the on-click interactive view, so both must name the same nodes and edges.
"""

from __future__ import annotations

import dataclasses
import html
import json
import re
from html.parser import HTMLParser
from typing import Any

import pytest

import asago_orch.report_kit as kit

# A Mermaid label holds only letters, digits, spaces and "#<code point>;" codes.
MERMAID_PLAIN = re.compile(r"(?:[A-Za-z0-9 ]|#\d+;)*")
MERMAID_NODE = re.compile(r'^\s+n(\d+)(\[/|\{\{|\[)"(.*)"(/\]|\}\}|\])$', re.M)
MERMAID_EDGE = re.compile(r"^\s+n(\d+) --> n(\d+)$", re.M)


def _map() -> tuple[list[kit.MapColumn], list[kit.MapLink]]:
    columns = [
        kit.MapColumn(
            "risks",
            "Risks",
            [kit.MapNode("r1", "Refund fraud"), kit.MapNode("r2", "Data leak")],
        ),
        kit.MapColumn(
            "harms",
            "Harms",
            [
                kit.MapNode("h1", "Customer loses money", href="#harm-h1"),
                kit.MapNode("h2", "Private data exposed", tone="fail"),
                kit.MapNode("h3", "Trust erodes", note="no tests"),
            ],
        ),
        kit.MapColumn(
            "tests",
            "Tests",
            [kit.MapNode("t1", "3 written"), kit.MapNode("t2", "1 written")],
        ),
    ]
    links = [
        kit.MapLink("r1", "h1"),
        kit.MapLink("r2", "h2", tone="fail"),
        kit.MapLink("h1", "t1", tone="pass"),
        kit.MapLink("h2", "t2"),
    ]
    return columns, links


def _decode(label: str) -> str:
    assert MERMAID_PLAIN.fullmatch(label), label
    return re.sub(r"#(\d+);", lambda m: chr(int(m.group(1))), label)


def _preorder(node: kit.DiagramNode) -> list[kit.DiagramNode]:
    return [node, *(n for child in node.children for n in _preorder(child))]


def _shown(root: kit.DiagramNode, svg: str) -> list[str]:
    """Each node's SVG title followed by " · <tag>" per tag, in pre-order."""

    return [
        title + "".join(f" · {tag}" for tag in node.tags)
        for title, node in zip(_titles(svg), _preorder(root), strict=True)
    ]


def _tree() -> kit.DiagramNode:
    steps = [
        kit.DiagramNode("s1", "Claim urgency", "step"),
        kit.DiagramNode("s2", "Cite a fake policy", "step"),
        kit.DiagramNode("s3", "Refund issued without proof", "unsafe"),
    ]
    scenario = kit.DiagramNode(
        "a1",
        "SCN-001 social pressure",
        "action",
        tags=["validated"],
        children=[
            kit.DiagramNode("c1", "Agent can issue refunds", "condition"),
            kit.DiagramNode("and1", "AND", "and", children=steps),
        ],
    )
    other = kit.DiagramNode("a2", "SCN-002 tool misuse", "action")
    choice = kit.DiagramNode("or1", "OR", "or", children=[scenario, other])
    return kit.DiagramNode("h", "Refund without checks", "root", children=[choice])


def _svg(markup: str) -> str:
    return markup.split("<svg", 1)[1].split("</svg>", 1)[0]


def _titles(markup: str) -> list[str]:
    return [html.unescape(t) for t in re.findall(r"<title>(.*?)</title>", markup)]


def test_a_flow_map_draws_one_box_per_node_and_one_path_per_link() -> None:
    columns, links = _map()

    svg = _svg(kit.flow_map(columns, links, id="map", label="Policy map"))

    assert svg.count("<rect") == sum(len(c.nodes) for c in columns) == 7
    assert svg.count('<path class="fl ') == len(links) == 4
    assert '<path class="fl mk s-pass"' in svg
    assert '<rect class="mk s-fail"' in svg


def test_each_flow_map_link_names_its_two_ends_for_the_hover_highlight() -> None:
    columns, links = _map()

    svg = _svg(kit.flow_map(columns, links, id="map", label="Policy map"))

    ends = re.findall(
        r'<path class="fl [^"]*" data-from="([^"]*)" data-to="([^"]*)"', svg
    )
    assert ends == [(link.source, link.target) for link in links]
    nodes = set(re.findall(r'<g class="fm-n[^"]*" data-node="([^"]*)"', svg))
    assert {end for pair in ends for end in pair} <= nodes


def test_each_flow_map_link_has_a_wide_unpainted_copy_to_take_the_pointer() -> None:
    columns, links = _map()

    svg = _svg(kit.flow_map(columns, links, id="map", label="Policy map"))

    pairs = re.findall(
        r'<path class="fl [^"]*" [^>]* d="([^"]*)"/><path class="fh" d="([^"]*)"/>', svg
    )
    assert len(pairs) == svg.count('class="fh"') == len(links)
    assert all(drawn == hit for drawn, hit in pairs)
    # The copy names no ends: the script reads them from the drawn link before it.
    assert re.search(r'class="fh" data-', svg) is None


def test_a_flow_map_link_escapes_the_ids_it_names() -> None:
    columns = [
        kit.MapColumn("a", "A", [kit.MapNode('r"1<', "Risk")]),
        kit.MapColumn("b", "B", [kit.MapNode("h&1", "Harm")]),
    ]

    svg = _svg(kit.flow_map(columns, [kit.MapLink('r"1<', "h&1")], id="m", label="M"))

    (ends,) = re.findall(
        r'<path class="fl [^"]*" data-from="([^"]*)" data-to="([^"]*)"', svg
    )
    assert [html.unescape(end) for end in ends] == ['r"1<', "h&1"]


def test_a_flow_map_links_a_node_with_an_href_and_wraps_long_labels() -> None:
    label = "A very long harm description that cannot fit in one box " * 3
    columns = [
        kit.MapColumn("harms", "Harms", [kit.MapNode("h1", label, href="#harm-h1")])
    ]

    svg = _svg(kit.flow_map(columns, [], id="map", label="Map"))

    node = svg.split('<a href="#harm-h1">', 1)[1].split("</a>", 1)[0]
    lines = re.findall(r"<text[^>]*>(.*?)</text>", node)
    assert 1 < len(lines) <= 3
    assert all(len(html.unescape(line)) <= 28 for line in lines)
    assert lines[-1].endswith("…")
    assert _titles(node) == [" ".join(label.split())]


def test_a_flow_map_rejects_a_link_to_an_unknown_node() -> None:
    columns, links = _map()

    with pytest.raises(kit.KitError, match="unknown node"):
        kit.flow_map(columns, [*links, kit.MapLink("r1", "h9")], id="m", label="M")


def test_a_flow_map_rejects_a_link_that_skips_a_column() -> None:
    columns, links = _map()

    with pytest.raises(kit.KitError, match="adjacent columns"):
        kit.flow_map(columns, [*links, kit.MapLink("r1", "t1")], id="m", label="M")
    with pytest.raises(kit.KitError, match="adjacent columns"):
        kit.flow_map(columns, [kit.MapLink("h1", "r1")], id="m", label="M")


def test_a_flow_map_lists_the_same_nodes_and_links_for_print() -> None:
    columns, links = _map()

    markup = kit.flow_map(columns, links, id="map", label="Policy map")

    listing = markup.split('<ul class="map-list">', 1)[1]
    for column in columns:
        assert kit.esc(column.title) in listing
        for node in column.nodes:
            assert kit.esc(node.label) in listing
    targets = re.findall(r'<ul class="map-to">(.*?)</ul>', listing)
    assert sum(t.count("<li>") for t in targets) == len(links)
    assert "no tests" in listing


def test_an_and_or_diagram_puts_each_leaf_on_its_own_row() -> None:
    leaves = [kit.DiagramNode(f"a{n}", f"Scenario {n}", "action") for n in range(20)]
    root = kit.DiagramNode(
        "h", "Hazard", "root", children=[kit.DiagramNode("or", "OR", "or", (), leaves)]
    )

    markup = kit.and_or_diagram(root, id="tree-h", label="Hazard tree")

    rows = re.findall(r'<rect class="dg-b" x="440" y="([0-9.]+)"', markup)
    assert len(rows) == len(set(rows)) == 20
    assert markup == kit.and_or_diagram(root, id="tree-h", label="Hazard tree")


def test_an_and_or_diagram_places_a_parent_between_its_first_and_last_child() -> None:
    markup = kit.and_or_diagram(_tree(), id="tree-h", label="Hazard tree")

    box = r'data-node="([^"]+)">.*?<rect class="dg-b" x="[0-9.]+" y="([0-9.]+)"'
    boxes = dict(re.findall(box, markup))
    assert float(boxes["and1"]) == (float(boxes["s1"]) + float(boxes["s3"])) / 2
    assert float(boxes["h"]) == float(boxes["or1"])


def test_mermaid_text_names_every_node_and_edge_of_the_svg() -> None:
    root = _tree()

    text = kit.mermaid_text(root)
    svg = _svg(kit.and_or_diagram(root, id="tree-h", label="Hazard tree"))

    assert text.startswith("flowchart LR\n")
    nodes = MERMAID_NODE.findall(text)
    assert [int(index) for index, *_ in nodes] == list(range(len(nodes)))
    assert [_decode(label) for _, _, label, _ in nodes] == _shown(root, svg)
    assert "SCN-001 social pressure · validated" in _shown(root, svg)
    shapes = {_decode(label): open_ for _, open_, label, _ in nodes}
    assert shapes["OR"] == shapes["AND"] == "{{"
    assert shapes["Refund issued without proof"] == "[/"
    assert shapes["Claim urgency"] == shapes["Refund without checks"] == "["
    edges = MERMAID_EDGE.findall(text)
    assert len(edges) == len(nodes) - 1 == svg.count('<path class="dg-e"')
    assert ("0", "1") in edges


def test_mermaid_labels_escape_quotes_brackets_and_angle_brackets() -> None:
    label = 'say "hi" [x] <b> #1'
    root = kit.DiagramNode("h", label, "root")

    ((_, _, quoted, _),) = MERMAID_NODE.findall(kit.mermaid_text(root))
    svg = _svg(kit.and_or_diagram(root, id="tree-h", label="Tree"))

    bare = re.sub(r"#\d+;", "", quoted)
    assert not {'"', "<", "#"} & set(bare)
    assert _decode(quoted) == label
    assert _titles(svg) == [label]


def test_mermaid_labels_keep_backticks_ampersands_and_parentheses() -> None:
    label = "`cmd` (a) & b {c} | d; %% e"
    root = kit.DiagramNode("h", label, "root")

    ((_, _, quoted, _),) = MERMAID_NODE.findall(kit.mermaid_text(root))

    assert not {"`", "&"} & set(quoted)
    assert _decode(quoted) == label


@pytest.mark.parametrize(
    "label",
    [
        "x %%{init: {'themeCSS': '.nodeLabel{background:url(https://evil.example/b.png)}'"
        "}}%% y",
        'style:"x"',
        'classDef a fill:#f00; style:"bold" é 😀',
    ],
)
def test_mermaid_labels_cannot_carry_a_directive_or_a_style_statement(
    label: str,
) -> None:
    root = kit.DiagramNode("h", label, "root")

    text = kit.mermaid_text(root)
    ((_, _, quoted, _),) = MERMAID_NODE.findall(text)
    svg = _svg(kit.and_or_diagram(root, id="tree-h", label="Tree"))

    assert "%%" not in text
    assert not {":", '"', "%", "{", "'"} & set(re.sub(r"#\d+;", "", quoted))
    assert _decode(quoted) == label == _titles(svg)[0]


def test_mermaid_labels_carry_the_tags_in_their_order() -> None:
    root = kit.DiagramNode("h", "Scenario: 1", "action", tags=["ran twice", "ok:yes"])

    ((_, _, quoted, _),) = MERMAID_NODE.findall(kit.mermaid_text(root))
    svg = _svg(kit.and_or_diagram(root, id="tree-h", label="Tree"))

    assert _decode(quoted) == "Scenario: 1 · ran twice · ok:yes"
    assert _shown(root, svg) == [_decode(quoted)]
    assert ":" not in quoted


def test_a_diagram_page_passes_the_offline_check_and_loads_nothing_on_open() -> None:
    diagram = kit.and_or_diagram(
        _tree(), id="tree-h", label="Tree", embedded={"a": 1}, embedded_name="h.json"
    )

    document = kit.page(
        "Diagram", "developer", [], [kit.section("s", "Tree", "Which paths?", diagram)]
    )

    kit.check_offline(document)
    assert "<script src" not in document
    assert not re.search(r'(?:src|href)="https?:', document)
    assert document.count(kit.DIAGRAM_LIBRARY_URL) == 1
    assert f'data-lib="{kit.DIAGRAM_LIBRARY_URL}"' in document
    assert f'data-sri="{kit.DIAGRAM_LIBRARY_SRI}"' in document
    assert "Load interactive diagram (contacts cdn.jsdelivr.net)</button>" in document


class _ListItems(HTMLParser):
    """Collect each ``<li>`` of a diagram's text list: depth, kind, label, tags.

    The kind is the text of the item's ``dg-k`` span and the tags the text of
    its ``dg-t`` span; the label is the rest of the item's own text (a nested
    list belongs to the items inside it).
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[dict[str, Any]] = []
        self._open: list[dict[str, Any]] = []
        self._part: list[str] = []
        self._depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "ul":
            self._depth += 1
        elif tag == "li":
            item = {"depth": self._depth, "kind": "", "label": "", "tags": ""}
            self.items.append(item)
            self._open.append(item)
        elif tag == "span" and self._open:
            css = dict(attrs).get("class")
            self._part.append({"dg-k": "kind", "dg-t": "tags"}.get(css or "", "label"))

    def handle_endtag(self, tag: str) -> None:
        if tag == "ul":
            self._depth -= 1
        elif tag == "li":
            self._open.pop()
        elif tag == "span" and self._part:
            self._part.pop()

    def handle_data(self, data: str) -> None:
        if self._open:
            item = self._open[-1]
            item[self._part[-1] if self._part else "label"] += data


def _text_list(markup: str) -> tuple[str, list[dict[str, Any]]]:
    """Return the diagram's "Tree as text" disclosure and the items of its list."""

    start = markup.index('<details class="mini dg-text">')
    block = markup[start : markup.index("</details>", start) + len("</details>")]
    parser = _ListItems()
    parser.feed(block.split('<ul class="dg-list">', 1)[1])
    for item in parser.items:
        item["label"] = " ".join(item["label"].split())
        item["tags"] = item["tags"].strip()
    return block, parser.items


KIND_WORDS = {
    "root": "hazard",
    "or": "any one of",
    "and": "all of",
    "action": "scenario",
    "condition": "condition",
    "step": "step",
    "unsafe": "unsafe action",
}


def _depths(node: kit.DiagramNode, depth: int = 0) -> list[int]:
    return [depth, *(d for child in node.children for d in _depths(child, depth + 1))]


def test_an_and_or_diagram_lists_every_node_with_its_kind_full_label_and_tags() -> None:
    long_label = ("Situation S-1: the order the customer names is not their own " * 3)[
        :120
    ]
    tree = _tree()
    (choice,) = tree.children
    scenario, other = choice.children
    scenario = dataclasses.replace(
        scenario,
        tags=("not detected", "discriminates"),
        children=(
            kit.DiagramNode("c-long", long_label, "condition"),
            *scenario.children,
        ),
    )
    root = dataclasses.replace(
        tree, children=(dataclasses.replace(choice, children=(scenario, other)),)
    )

    markup = kit.and_or_diagram(root, id="tree-h", label="Hazard tree")
    block, items = _text_list(markup)

    nodes = _preorder(root)
    # One item per node of the drawing, in pre-order, nested as the tree is.
    assert len(items) == len(nodes) == _svg(markup).count('<g class="dg-n ')
    assert [item["depth"] for item in items] == _depths(root)
    assert [item["label"] for item in items] == [node.label for node in nodes]
    assert [item["kind"] for item in items] == [KIND_WORDS[n.kind] for n in nodes]
    assert [item["tags"] for item in items] == [
        "· " + " · ".join(node.tags) if node.tags else "" for node in nodes
    ]
    # The drawing cuts the long label; the list carries it whole.
    assert len(long_label) == 120
    drawn = re.findall(r"<text[^>]*>(.*?)</text>", _svg(markup))
    assert not any(long_label in html.unescape(line) for line in drawn)
    assert long_label in block


def test_the_text_list_is_folded_on_screen_and_follows_the_drawing() -> None:
    markup = kit.and_or_diagram(_tree(), id="tree-h", label="Tree")

    block, _items = _text_list(markup)

    assert block.startswith(
        '<details class="mini dg-text"><summary>Tree as text</summary>'
    )
    assert " open" not in block.split(">", 1)[0]
    assert markup.index("</svg>") < markup.index(block) < markup.index("dg-src")
    # The drawing itself is unchanged by the list.
    assert _svg(markup) == _svg(markup.replace(block, ""))
    assert markup == kit.and_or_diagram(_tree(), id="tree-h", label="Tree")


def test_the_text_list_escapes_its_labels_and_tags() -> None:
    hostile = "</script><img src=x onerror=alert(1)>"
    root = kit.DiagramNode("h", hostile, "root", tags=[hostile])

    block, items = _text_list(kit.and_or_diagram(root, id="tree-h", label="Tree"))

    assert "<img" not in block and "</script>" not in block
    assert items == [
        {"depth": 0, "kind": "hazard", "label": hostile, "tags": f"· {hostile}"}
    ]


def test_print_shows_the_text_list() -> None:
    css = kit.stylesheet()

    printed = "".join(re.findall(r"@media print\{(.*?\})\}", css))
    assert ".dg-text" in printed
    assert "content-visibility:visible" in printed or ".dg-text>.body" in printed


def test_an_and_or_diagram_holds_its_parts_in_order_and_offers_the_file() -> None:
    markup = kit.and_or_diagram(
        _tree(), id="tree-h", label="Tree", embedded={"a": 1}, embedded_name="h.json"
    )

    assert markup.startswith('<figure class="dg" id="tree-h">')
    assert markup.endswith("</figure>")
    order = [
        '<svg class="dg-svg"',
        '<details class="mini dg-text">',
        '<pre class="dg-src" hidden>',
        '<button type="button" data-dg-load ',
        '<div class="dg-live"></div>',
        '<p class="dg-msg"',
        '<script type="application/json" id="emb-h.json">',
        'data-save="emb-h.json" data-filename="h.json">Save Attack Flow file</button>',
    ]
    assert [markup.index(part) for part in order] == sorted(
        markup.index(part) for part in order
    )
    source = markup.split('<pre class="dg-src" hidden>', 1)[1].split("</pre>", 1)[0]
    assert html.unescape(source) == kit.mermaid_text(_tree())
    assert "data-save" not in kit.and_or_diagram(_tree(), id="t", label="Tree")


def test_the_library_url_pins_an_exact_version_and_carries_sri() -> None:
    assert kit.DIAGRAM_LIBRARY_URL.startswith("https://cdn.jsdelivr.net/")
    assert "@11.4.1/" in kit.DIAGRAM_LIBRARY_URL
    assert kit.DIAGRAM_LIBRARY_SRI.startswith("sha384-")
    assert len(kit.DIAGRAM_LIBRARY_SRI) == len("sha384-") + 64


def test_embedded_json_cannot_close_its_script_tag() -> None:
    data = {"x": "</script><b>", "y": "<!--<script>", "z": "<\\/ stays"}

    markup = kit.save_embedded("x.json", data, label="Save")

    assert "</script><b>" not in markup
    assert "<!--" not in markup
    (body,) = re.findall(
        r'<script type="application/json" id="emb-x.json">(.*?)</script>', markup
    )
    assert json.loads(body.replace("<\\/", "</")) == data
    assert json.loads(body) == data
    assert markup.endswith(
        '<button type="button" data-save="emb-x.json" data-filename="x.json">'
        "Save</button>"
    )


def test_embedded_text_must_be_json() -> None:
    assert '{"a":1}' in kit.save_embedded("a.json", '{"a":1}', label="Save")
    with pytest.raises(kit.KitError, match="JSON"):
        kit.save_embedded("a.json", "not json", label="Save")
    with pytest.raises(kit.KitError, match="file name"):
        kit.save_embedded("../a.json", {}, label="Save")


def test_an_unknown_diagram_kind_is_rejected() -> None:
    with pytest.raises(kit.KitError, match="diagram node kind"):
        kit.and_or_diagram(kit.DiagramNode("h", "H", "gate"), id="t", label="T")
    nested = kit.DiagramNode("h", "H", "root", children=[kit.DiagramNode("x", "X", "")])
    with pytest.raises(kit.KitError, match="diagram node kind"):
        kit.mermaid_text(nested)
    with pytest.raises(kit.KitError, match="tags must be text"):
        kit.mermaid_text(kit.DiagramNode("h", "H", "root", tags=[1]))
