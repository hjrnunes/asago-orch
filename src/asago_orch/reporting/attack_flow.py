"""Attack Flow trees: a hazard's bundle as the kit's and-or diagram.

The producer writes one Attack Flow 2.0.0 bundle (STIX 2.1, attack-tree scope)
per hazard. Edges run from child to parent: an ``effect_refs`` list names the
object an action or operator leads to, and an ``on_true_refs`` list names the
action a condition belongs to. ``flow_tree`` reads those edges back into a
tree, top down:

- the root is the action the OR operator points at (the hazard);
- under it sits the OR, and under the OR one action per scenario, in natural
  order of the scenario id (the name's prefix before ``:``);
- under a scenario sits its AND, which holds the scenario's conditions in file
  order and then its steps in time order, ending in the unsafe control action.

The file points each condition at the scenario's action and only the step
chain at the AND, because the Attack Flow renderers fold an operator into the
action it leads to. Drawn as written, the AND would seem to cover the unsafe
control action alone, so the tree folds the same way: one AND over everything
the scenario needs. An AND left with a single child (an everyday-use check with
no conditions) is dropped and the child hangs from the scenario. A scenario
without an AND in the file keeps its conditions directly under it.

Each step's name repeats its scenario's id ("SCN-007 unsafe control action:
..."), which reads as a second scenario under the first. The tree drops that
prefix from a step's label ("Unsafe control action: ...", "Step 2: ...") and
keeps the rest of the producer's words.

A reference to nothing, a cycle, or an ambiguous shape (two ORs, two ANDs on one
scenario, a chain that forks) is a ``ReportError``: the view says the hazard
could not be drawn and goes on. The bundle is never changed.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from asago_orch.report_kit import DiagramNode
from asago_orch.reporting.errors import ReportError
from asago_orch.reporting.readers import natural_key

_ACTION = "attack-action"
_OPERATOR = "attack-operator"
_CONDITION = "attack-condition"
_TYPES = (_ACTION, _OPERATOR, _CONDITION)
# The reference lists that make a tree: child to parent.
_EDGES = ("effect_refs", "on_true_refs")


def _no_tags(_scenario_id: str) -> Sequence[str]:
    return ()


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _scenario_of(name: str) -> str:
    """Return the scenario id a scenario action is named for (before the ``:``)."""

    return name.partition(":")[0].strip()


def _check_acyclic(edges: Mapping[str, Sequence[str]]) -> None:
    """Raise ReportError when following *edges* from some object returns to it."""

    done: set[str] = set()
    for first in edges:
        if first in done:
            continue
        path, visiting = [first], {first}
        todo = [iter(edges[first])]
        while todo:
            for target in todo[-1]:
                if target in visiting:
                    raise ReportError(f"the Attack Flow file has a cycle at {target}")
                if target not in done:
                    path.append(target)
                    visiting.add(target)
                    todo.append(iter(edges[target]))
                    break
            else:
                todo.pop()
                finished = path.pop()
                visiting.discard(finished)
                done.add(finished)


class _Flow:
    """The attack objects of one bundle, indexed by id and by what they point at.

    Building one checks that every reference resolves and that the references
    hold no cycle, so a walk over them ends.
    """

    def __init__(self, bundle: Mapping[str, Any]) -> None:
        objects = bundle.get("objects") if isinstance(bundle, Mapping) else None
        if not isinstance(objects, list):
            raise ReportError("the Attack Flow file has no objects list")
        self.objects: dict[str, Mapping[str, Any]] = {}
        for item in objects:
            if not isinstance(item, Mapping) or item.get("type") not in _TYPES:
                continue
            object_id = item.get("id")
            if not isinstance(object_id, str) or not object_id:
                raise ReportError(f"an {item['type']} has no id")
            if object_id in self.objects:
                raise ReportError(f"the id {object_id} appears twice")
            self.objects[object_id] = item
        # target id -> the ids that name it, per kind of edge, in file order.
        self._effects: dict[str, list[str]] = {}
        self._truths: dict[str, list[str]] = {}
        edges: dict[str, list[str]] = {}
        for object_id, item in self.objects.items():
            edges[object_id] = []
            for key, into in zip(_EDGES, (self._effects, self._truths), strict=True):
                for target in self._refs(object_id, item, key):
                    if target not in self.objects:
                        raise ReportError(
                            f"{object_id} names unknown object {target} in {key}"
                        )
                    into.setdefault(target, []).append(object_id)
                    edges[object_id].append(target)
        _check_acyclic(edges)

    @staticmethod
    def _refs(object_id: str, item: Mapping[str, Any], key: str) -> list[str]:
        refs = item.get(key)
        if refs is None:
            return []
        if not isinstance(refs, list) or not all(isinstance(r, str) for r in refs):
            raise ReportError(f"{object_id}: {key} is not a list of ids")
        return refs

    def effect_of(self, operator: Mapping[str, Any]) -> Mapping[str, Any]:
        """Return the one action *operator* leads to, or raise ReportError."""

        targets = self._refs(operator["id"], operator, "effect_refs")
        found = self.objects[targets[0]] if len(targets) == 1 else None
        if found is None or found["type"] != _ACTION:
            raise ReportError(
                f"{operator['id']} must lead to exactly one action, not {targets}"
            )
        return found

    # --- what points at an object --------------------------------------------------

    def effects_into(self, target: str, kind: str) -> list[Mapping[str, Any]]:
        """Return the objects of *kind* whose ``effect_refs`` name *target*."""

        return [
            self.objects[i]
            for i in self._effects.get(target, ())
            if self.objects[i]["type"] == kind
        ]

    def conditions_on(self, action: str) -> list[Mapping[str, Any]]:
        """Return the conditions whose ``on_true_refs`` name *action*, in file order."""

        return [
            self.objects[i]
            for i in self._truths.get(action, ())
            if self.objects[i]["type"] == _CONDITION
        ]

    def gate(self, action: str, operator: str) -> Mapping[str, Any] | None:
        """Return the one *operator* ("AND", "OR") that leads to *action*, or None."""

        found = [
            o
            for o in self.effects_into(action, _OPERATOR)
            if o.get("operator") == operator
        ]
        if len(found) > 1:
            raise ReportError(f"more than one {operator} operator leads to {action}")
        return found[0] if found else None


def _node(
    item: Mapping[str, Any],
    label: str,
    kind: str,
    children: Sequence[DiagramNode] = (),
    tags: Sequence[str] = (),
) -> DiagramNode:
    return DiagramNode(
        item["id"], label, kind, tuple(str(t) for t in tags), tuple(children)
    )


def _name(item: Mapping[str, Any]) -> str:
    return _text(item.get("name")) or _text(item.get("description")) or item["id"]


def _step_label(name: str, scenario_id: str) -> str:
    """Return a step's *name* without the scenario id it starts with."""

    rest = name.removeprefix(f"{scenario_id} ") if scenario_id else name
    if rest == name or not rest:
        return name
    return rest[0].upper() + rest[1:]


def _chain(flow: _Flow, gate: Mapping[str, Any], scenario_id: str) -> list[DiagramNode]:
    """Return the step chain into *gate* in time order; the last is the unsafe one.

    The chain runs backwards from the action that names the AND, one action at a
    time, until none names the action reached.
    """

    def before(target: str) -> Mapping[str, Any] | None:
        found = flow.effects_into(target, _ACTION)
        if len(found) > 1:
            raise ReportError(f"more than one action leads to {target}")
        return found[0] if found else None

    chain = []
    step = before(gate["id"])
    while step is not None:
        chain.append(step)
        step = before(step["id"])
    chain.reverse()
    return [
        _node(
            item,
            _step_label(_name(item), scenario_id),
            "unsafe" if index == len(chain) - 1 else "step",
        )
        for index, item in enumerate(chain)
    ]


def _scenario_node(
    flow: _Flow, action: Mapping[str, Any], tags: Callable[[str], Sequence[str]]
) -> DiagramNode:
    name = _name(action)
    scenario_id = _scenario_of(name)
    children = [
        _node(c, _text(c.get("description")) or _name(c), "condition")
        for c in flow.conditions_on(action["id"])
    ]
    gate = flow.gate(action["id"], "AND")
    if gate is not None:
        children += _chain(flow, gate, scenario_id)
        if len(children) > 1:
            children = [_node(gate, "AND", "and", children)]
    return _node(action, name, "action", children, tags(scenario_id))


def flow_tree(
    bundle: Mapping[str, Any], *, tags: Callable[[str], Sequence[str]] = _no_tags
) -> DiagramNode:
    """Return the and-or tree of *bundle*, a hazard's Attack Flow file.

    ``tags(scenario_id)`` gives the marks a scenario node carries (validation
    marks in the engineering report); the other nodes carry none. A tree that
    cannot be read raises :class:`~asago_orch.reporting.ReportError`.
    """

    flow = _Flow(bundle)
    ors = [
        o
        for o in flow.objects.values()
        if o["type"] == _OPERATOR and o.get("operator") == "OR"
    ]
    if not ors:
        raise ReportError("the Attack Flow file has no OR operator")
    if len(ors) > 1:
        raise ReportError("the Attack Flow file has more than one OR operator")
    (choice,) = ors
    root = flow.effect_of(choice)
    scenarios = sorted(
        flow.effects_into(choice["id"], _ACTION),
        key=lambda a: (natural_key(_scenario_of(_name(a))), a["id"]),
    )
    branches = [_scenario_node(flow, action, tags) for action in scenarios]
    return _node(root, _name(root), "root", [_node(choice, "OR", "or", branches)])


def scenario_branch(tree: DiagramNode, scenario_id: str) -> DiagramNode | None:
    """Return *tree* cut down to one scenario: the root, the OR and that scenario.

    None when the tree holds no scenario of that id.
    """

    for choice in tree.children:
        if choice.kind != "or":
            continue
        kept = tuple(
            child
            for child in choice.children
            if child.kind == "action" and _scenario_of(child.label) == scenario_id
        )
        if kept:
            return dataclasses.replace(
                tree, children=(dataclasses.replace(choice, children=kept),)
            )
    return None


__all__ = ["flow_tree", "scenario_branch"]
