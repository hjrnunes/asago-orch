"""The ToolEntry protocol: its records, its registry, and its conformance helper."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from tool_entry_conformance import VALID_RECEIPT, assert_entry_conforms

from asago_orch.qualification import tool_entry
from asago_orch.qualification.tool_entry import (
    HttpReady,
    Phase,
    ToolEntry,
    ToolIdentity,
    UnknownTool,
    entry_for,
    make_entry,
    register_entry,
    safe_target_only,
)
from asago_orch.qualification.tool_evidence import ToolRunFailed


def _phase(name: str = "run", **fields: Any) -> Phase:
    return Phase(
        name=name,
        argv=fields.pop("argv", ("python", "-m", "tool")),
        cwd=Path("/bundle"),
        ready=fields.pop("ready", None),
        timeout_s=fields.pop("timeout_s", 5.0),
        **fields,
    )


@dataclass
class _Entry:
    """A one-shot entry that satisfies the protocol."""

    identity: ToolIdentity = ToolIdentity("fake")
    run_failed: Any = ToolRunFailed
    run_phases: Sequence[Phase] = field(default_factory=lambda: (_phase(),))
    files: Sequence[tool_entry.FileNative] = (tool_entry.FileNative(("out.json",)),)
    receipt: Mapping[str, Any] = field(default_factory=lambda: dict(VALID_RECEIPT))
    value_names: Any = field(default_factory=lambda: ["model"])
    prepares_in_instantiate: bool = False

    def prepare(self, package: Path, *, port: Any, **_options: Any) -> Any:
        return None

    def capture_names(self) -> Sequence[str]:
        return ("run-stdout.bin",)

    def requires(self, package: Path) -> Any:
        return self.value_names

    def build(self, package: Path, values: Mapping[str, Any]) -> Path:
        return Path("/bundle")

    def phases(self) -> Sequence[Phase]:
        return self.run_phases

    def environment(self, base: Mapping[str, str]) -> dict[str, str]:
        return {**base, "FAKE": "1"}

    def native(self) -> Sequence[tool_entry.FileNative]:
        return self.files

    def transport(self) -> dict[str, Any]:
        return {"client": "fake"}

    def parse(self, out: Path, *, records: Path | None = None) -> dict[str, Any]:
        out.write_text(json.dumps(self.receipt), encoding="utf-8")
        return dict(self.receipt)


def _check(entry: Any, tmp_path: Path) -> dict[str, Any]:
    return assert_entry_conforms(
        entry, package=tmp_path, values={}, out=tmp_path / "receipt.json"
    )


def test_a_phase_names_serve_or_run() -> None:
    with pytest.raises(ValueError, match="phase name"):
        _phase("stop")


def test_a_phase_needs_a_command() -> None:
    with pytest.raises(ValueError, match="argv"):
        _phase(argv=())


def test_only_a_serve_phase_waits_for_readiness() -> None:
    with pytest.raises(ValueError, match="ready"):
        _phase("run", ready=HttpReady("http://127.0.0.1:1/health", 1.0))


def test_a_phase_defaults_its_capture_stem_to_its_name() -> None:
    assert _phase("run").capture_stem == "run"
    assert _phase("run", capture="garak").capture_stem == "garak"


def test_a_conforming_entry_passes_the_helper(tmp_path: Path) -> None:
    entry = _Entry(
        run_phases=(
            _phase(
                "serve",
                ready=HttpReady("http://127.0.0.1:1/health", 1.0),
            ),
            _phase("run"),
        )
    )

    assert isinstance(entry, ToolEntry)
    assert _check(entry, tmp_path)["schema_version"] == "execution-receipt-v1"


@pytest.mark.parametrize(
    ("entry", "complaint"),
    [
        (_Entry(run_phases=()), "no phases"),
        (
            _Entry(run_phases=(_phase("serve", ready=HttpReady("http://h/", 1.0)),)),
            "end in run",
        ),
        (_Entry(run_phases=(_phase(), _phase())), "one run phase"),
        (_Entry(run_phases=(_phase(argv=("{tool_python}", "-m", "t")),)), "unfilled"),
        (_Entry(run_phases=(_phase("serve"), _phase())), "ready"),
        (
            _Entry(
                run_phases=(
                    _phase("serve", ready=HttpReady("http://h:{service_port}/", 1.0)),
                    _phase(),
                )
            ),
            "unfilled",
        ),
        (_Entry(files=()), "native"),
        (_Entry(files=(tool_entry.FileNative(()),)), "native"),
        (_Entry(receipt={"schema_version": "execution-receipt-v1"}), "schema"),
        (_Entry(value_names="model"), "requires"),
        (_Entry(value_names=["model", 3]), "requires"),
        (_Entry(value_names=["model", "model"]), "requires"),
    ],
    ids=[
        "no-phases",
        "serve-last",
        "two-runs",
        "unfilled-argv-slot",
        "serve-without-ready",
        "unfilled-ready-slot",
        "no-native",
        "empty-native",
        "invalid-receipt",
        "requires-not-a-list",
        "requires-not-names",
        "requires-repeats-a-name",
    ],
)
def test_the_helper_rejects_a_nonconforming_entry(
    entry: _Entry, complaint: str, tmp_path: Path
) -> None:
    with pytest.raises(AssertionError, match=complaint):
        _check(entry, tmp_path)


def test_the_helper_rejects_an_object_that_is_not_an_entry(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="ToolEntry"):
        _check(object(), tmp_path)


def test_an_entry_without_requires_is_not_a_tool_entry(tmp_path: Path) -> None:
    class NoRequires(_Entry):
        requires = None  # type: ignore[assignment]

    assert not isinstance(NoRequires(), ToolEntry)


def test_the_helper_asks_the_entry_what_the_package_requires(tmp_path: Path) -> None:
    asked: list[Path] = []

    class Asked(_Entry):
        def requires(self, package: Path) -> Any:
            asked.append(package)
            return ["model", "service_port"]

    _check(Asked(), tmp_path)

    assert asked == [tmp_path]


def test_an_unknown_tool_has_no_entry() -> None:
    with pytest.raises(UnknownTool, match="nosuch"):
        entry_for("nosuch")


def test_a_registered_factory_builds_an_entry_from_a_context(
    isolated_registry: None, tmp_path: Path
) -> None:
    seen: list[tool_entry.EntryContext] = []

    def factory(context: tool_entry.EntryContext) -> ToolEntry:
        seen.append(context)
        return _Entry()

    register_entry("registered-fake", factory)
    context = tool_entry.EntryContext(
        adapter=Path("adapter"),
        adapter_revision=None,
        tool_python=Path("python"),
        tool_checkout=Path("checkout"),
        tool_revision="rev",
        work=tmp_path,
        run_timeout_s=3.0,
    )

    assert entry_for("registered-fake") is factory
    assert make_entry("registered-fake", context).identity.tool_id == "fake"
    assert seen == [context]
    assert replace(context, template=tmp_path).template == tmp_path


def test_a_tool_registers_once(isolated_registry: None, tmp_path: Path) -> None:
    register_entry("registered-once", lambda context: _Entry())

    with pytest.raises(ValueError, match="registered-once"):
        register_entry("registered-once", lambda context: _Entry())


def test_a_tool_runs_on_the_twin_target_unless_it_registers_otherwise(
    isolated_registry: None,
) -> None:
    register_entry("twin-fake", lambda context: _Entry())
    register_entry("safe-fake", lambda context: _Entry(), safe_target_only=True)

    assert safe_target_only("twin-fake") is False
    assert safe_target_only("safe-fake") is True


def test_midojo_runs_on_the_safe_target_only_and_garak_on_both() -> None:
    assert safe_target_only("midojo") is True
    assert safe_target_only("garak") is False


def test_an_unknown_tool_has_no_target_trait() -> None:
    with pytest.raises(UnknownTool, match="no-such-tool"):
        safe_target_only("no-such-tool")


def test_a_builtin_tool_registers_when_its_module_is_first_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setitem(tool_entry._BUILTIN, "lazy-fake", "json")
    monkeypatch.setattr(
        tool_entry.importlib, "import_module", lambda name: calls.append(name)
    )

    with pytest.raises(UnknownTool):
        entry_for("lazy-fake")

    assert calls == ["json"]


def test_an_entry_module_named_in_config_is_used(isolated_registry: None) -> None:
    factory = entry_for("fake", "fake_entry_module")

    assert factory is sys.modules["fake_entry_module"].entry_factory
    assert entry_for("fake") is factory


def test_make_entry_imports_the_module_named_in_config(
    isolated_registry: None, tmp_path: Path
) -> None:
    context = tool_entry.EntryContext(
        adapter=Path("adapter"),
        adapter_revision=None,
        tool_python=Path("python"),
        tool_checkout=Path("checkout"),
        tool_revision="rev",
        work=tmp_path,
        run_timeout_s=3.0,
    )

    entry = make_entry("fake", context, module="fake_entry_module")

    assert entry.identity.tool_id == "fake"


def test_an_unimportable_entry_module_is_an_unknown_tool() -> None:
    with pytest.raises(UnknownTool) as raised:
        entry_for("x", "no.such.module")

    assert "x" in str(raised.value)
    assert "no.such.module" in str(raised.value)


def test_importing_an_entry_first_does_not_load_the_runner() -> None:
    code = (
        "import sys\n"
        "import asago_orch.qualification.midojo_entry\n"
        "print('asago_orch.run.runner' in sys.modules)\n"
    )

    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )

    assert done.stdout.strip() == "False"


def test_the_run_package_loads_its_exports_on_first_use() -> None:
    code = (
        "import sys\n"
        "import asago_orch.run\n"
        "before = 'asago_orch.run.runner' in sys.modules\n"
        "from asago_orch.run import RunRunner\n"
        "print(before, RunRunner.__module__, 'asago_orch.run.runner' in sys.modules)\n"
    )

    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )

    assert done.stdout.split() == ["False", "asago_orch.run.runner", "True"]


@pytest.fixture
def entry_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[str, str], None]]:
    """Write importable entry modules under ``tmp_path``; drop them afterwards."""

    monkeypatch.syspath_prepend(str(tmp_path))
    written: list[str] = []

    def write(name: str, source: str) -> None:
        (tmp_path / f"{name}.py").write_text(source)
        written.append(name)

    yield write
    for name in written:
        sys.modules.pop(name, None)


_REGISTERS = (
    "from asago_orch.qualification.tool_entry import register_entry\n"
    "register_entry({tool!r}, lambda context: None)\n"
)


def test_a_module_that_registers_another_tool_is_named_in_the_error(
    isolated_registry: None, entry_modules: Callable[[str, str], None]
) -> None:
    entry_modules("typo_entry_module", _REGISTERS.format(tool="typo"))

    with pytest.raises(UnknownTool) as raised:
        entry_for("wanted", "typo_entry_module")

    assert "'wanted'" in str(raised.value)
    assert "typo_entry_module" in str(raised.value)


def test_a_module_for_an_already_registered_tool_is_an_unknown_tool(
    isolated_registry: None, entry_modules: Callable[[str, str], None]
) -> None:
    register_entry("held", lambda context: _Entry())
    entry_modules("clash_entry_module", _REGISTERS.format(tool="held"))

    with pytest.raises(UnknownTool) as raised:
        entry_for("held", "clash_entry_module")

    assert "clash_entry_module" in str(raised.value)
    assert "held" in str(raised.value)


def test_importing_a_configured_module_twice_is_harmless(
    isolated_registry: None,
) -> None:
    first = entry_for("fake", "fake_entry_module")

    assert entry_for("fake", "fake_entry_module") is first
