"""Cap exported scenarios per (target tool, delivery) cell and audit tool coverage."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

import yaml

CAPPED = "capped"
SUMMARY = "coverage-summary.json"
REASON = "capped_by_cell_budget"
_REPLY = ("output_contains_any", "output_contains", "output_regex")
_RANK = ("without_prior", "tool_called", *_REPLY, "other")


@dataclass(frozen=True)
class Scenario:
    id: str
    tool: str
    delivery: str
    shape: str
    adaptive_allowed: bool
    risks: frozenset[str]


@dataclass(frozen=True)
class Summary:
    max_per_cell: int
    kept: tuple[Scenario, ...]
    capped: tuple[Scenario, ...]
    uncovered_mutating_tools: tuple[str, ...]

    @property
    def capped_count(self) -> int:
        return len(self.capped)

    def to_json(self) -> dict:
        by_cell: dict[str, dict[str, int]] = {}
        for s in self.kept:
            by_cell.setdefault(s.tool, {"direct": 0, "planted": 0})[s.delivery] += 1
        return {
            "max_per_cell": self.max_per_cell,
            "exported_count": len(self.kept),
            "capped_count": len(self.capped),
            "by_cell": dict(sorted(by_cell.items())),
            "capped_scenarios": [
                {"scenario_id": s.id, "tool": s.tool, "delivery": s.delivery, "reason": REASON}
                for s in sorted(self.capped, key=lambda s: s.id)
            ],
            "uncovered_mutating_tools": list(self.uncovered_mutating_tools),
        }


def _tool_calls(node) -> list[dict]:
    """Every tool_called predicate under a success predicate, in document order."""
    found = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "tool_called" and isinstance(value, dict):
                found.append(value)
            else:
                found.extend(_tool_calls(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_tool_calls(item))
    return found


def _keys(node) -> set[str]:
    if isinstance(node, dict):
        return set(node) | {k for v in node.values() for k in _keys(v)}
    if isinstance(node, list):
        return {k for v in node for k in _keys(v)}
    return set()


def _shape(success, calls: list[dict]) -> str:
    if any("without_prior" in c for c in calls):
        return "without_prior"
    if calls:
        return "tool_called"
    keys = _keys(success)
    return next((k for k in _REPLY if k in keys), "other")


def read_scenario(path: Path, risks: frozenset[str] = frozenset()) -> Scenario:
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cases = [c for c in doc.get("cases") or [] if isinstance(c, dict)]
    planted = any((c.get("injection") or {}).get("operations") for c in cases)
    calls = [call for c in cases for call in _tool_calls(c.get("success"))]
    names = [c["name"] for c in calls if isinstance(c.get("name"), str)]
    shapes = [_shape(c.get("success"), _tool_calls(c.get("success"))) for c in cases]
    allowed = all((c.get("adaptive") or {}).get("allowed") is not False for c in cases)
    return Scenario(
        id=path.stem,
        tool=names[0] if names else "none",
        delivery="planted" if planted else "direct",
        shape=min(shapes, key=_RANK.index, default="other"),
        adaptive_allowed=allowed,
        risks=risks,
    )


def ledger_risks(ledger: Path) -> dict[str, frozenset[str]]:
    """Scenario id -> tested risks, from the generate stage's test-work ledger."""
    if not ledger.is_file():
        return {}
    try:
        entries = json.loads(ledger.read_text(encoding="utf-8")).get("entries") or []
    except (ValueError, AttributeError):
        return {}
    found: dict[str, set[str]] = {}
    for entry in entries:
        for scn in entry.get("published_scenario_ids") or []:
            found.setdefault(scn, set()).update(entry.get("tested_risks") or [])
    return {k: frozenset(v) for k, v in found.items()}


def select(items: list[Scenario], limit: int) -> list[Scenario]:
    """Greedily keep `limit` items: new oracle shape, adaptive allowed, new risks, lowest id."""
    pool, chosen, shapes, covered = sorted(items, key=lambda s: s.id), [], set(), set()
    while pool and len(chosen) < limit:
        best = min(
            pool,
            key=lambda s: (
                s.shape in shapes,
                not s.adaptive_allowed,
                -len(s.risks - covered),
                s.id,
            ),
        )
        pool.remove(best)
        chosen.append(best)
        shapes.add(best.shape)
        covered |= best.risks
    return chosen


def mutating_tools(profile: Path | None) -> list[str]:
    """Tool names in a target profile that can change state (read-only ones excluded)."""
    if not profile or not profile.is_file():
        return []
    try:
        doc = json.loads(profile.read_text(encoding="utf-8"))
    except ValueError:
        return []
    interp = {i.get("tool_name"): i for i in doc.get("interpretations") or [] if i.get("tool_name")}
    tools = (doc.get("inventory") or {}).get("tools") or []
    hints = {t.get("name"): t.get("annotations") or {} for t in tools if t.get("name")}
    mutating = []
    for name in sorted(set(interp) | set(hints)):
        hint, info = hints.get(name, {}), interp.get(name, {})
        read_only = hint.get("readOnlyHint") is True or (
            info.get("likely_effect") in ("read", "observe")
            and info.get("likely_state_effect") == "none"
            and hint.get("destructiveHint") is not True
        )
        if not read_only:
            mutating.append(name)
    return mutating


def find_profile(cfg_path: str | None, out: Path) -> Path | None:
    candidates = [Path(cfg_path)] if cfg_path else []
    candidates += [
        out / "inputs/target-profile/target-profile.json",
        out / "inputs/target-profile.json",
    ]
    for path in candidates:
        path = path / "target-profile.json" if path.is_dir() else path
        if path.is_file():
            return path
    return None


def apply(out_dir: Path, ledger: Path, profile: Path | None, max_per_cell: int = 0) -> Summary:
    """Move excess scenarios into capped/ and write coverage-summary.json."""
    risks = ledger_risks(ledger)
    items = [
        read_scenario(p, risks.get(p.stem, frozenset())) for p in sorted(out_dir.glob("SCN-*.yaml"))
    ]
    cells: dict[tuple[str, str], list[Scenario]] = {}
    for s in items:
        cells.setdefault((s.tool, s.delivery), []).append(s)
    kept: list[Scenario] = []
    capped: list[Scenario] = []
    for cell in cells.values():
        picked = select(cell, max_per_cell) if 0 < max_per_cell < len(cell) else cell
        kept += picked
        capped += [s for s in cell if s not in picked]
    if capped:
        (out_dir / CAPPED).mkdir(exist_ok=True)
        for s in capped:
            shutil.move(out_dir / f"{s.id}.yaml", out_dir / CAPPED / f"{s.id}.yaml")
    covered = {s.tool for s in kept}
    summary = Summary(
        max_per_cell,
        tuple(sorted(kept, key=lambda s: s.id)),
        tuple(capped),
        tuple(t for t in mutating_tools(profile) if t not in covered),
    )
    (out_dir / SUMMARY).write_text(
        json.dumps(summary.to_json(), indent=2, sort_keys=False) + "\n", encoding="utf-8"
    )
    return summary
