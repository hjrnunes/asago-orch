"""Shared pytest setup.

This file must exist: pytest's rootdir-based import mode puts ``tests/`` on
``sys.path`` because of it, which lets the test modules import the shared
builders (``artifact_package_builder``, ``run_record_builder``).
"""

import os
import sys
from collections.abc import Iterator
from pathlib import Path

import network_guard
import pytest


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Block every outbound socket except loopback and Unix sockets."""

    network_guard.install(monkeypatch)


@pytest.fixture(autouse=True)
def no_openshell_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep doctor's openshell preflight from running openshell, ps, or docker.

    Every command fails as a missing binary would, so doctor reports the
    preflight as warnings. A test that imports ``run_command`` by name at
    module level keeps the real function.
    """

    from asago_orch import openshell_preflight

    def offline(argv):
        return openshell_preflight.CommandResult(
            127, "", f"{argv[0]}: not run in tests"
        )

    monkeypatch.setattr(openshell_preflight, "run_command", offline)


@pytest.fixture
def isolated_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep a fake entry module's registration, and its import, out of other tests.

    Isolates the tool registries (``_FACTORIES``, ``_ADAPT`` and
    ``_NEEDS_INTERPRETER``), makes
    ``tests/qualification/fake_entry_module`` importable, and drops it from
    ``sys.modules`` before and after the test. Another test module registers
    its own ``"fake"`` for the whole session, so it is not carried in.
    """

    from asago_orch.qualification import tool_entry

    # Import built-ins while the real registries are installed. Otherwise a
    # built-in first loaded inside this fixture registers only in the temporary
    # copies, while its cached module cannot register it again after teardown.
    for tool_id in tool_entry._BUILTIN:
        tool_entry.entry_for(tool_id)

    kept = {k: v for k, v in tool_entry._FACTORIES.items() if k != "fake"}
    monkeypatch.setattr(tool_entry, "_FACTORIES", kept)
    monkeypatch.setattr(tool_entry, "_ADAPT", dict(tool_entry._ADAPT))
    monkeypatch.setattr(
        tool_entry, "_NEEDS_INTERPRETER", set(tool_entry._NEEDS_INTERPRETER) - {"fake"}
    )
    monkeypatch.syspath_prepend(str(Path(__file__).parent / "qualification"))
    sys.modules.pop("fake_entry_module", None)
    yield
    sys.modules.pop("fake_entry_module", None)


@pytest.fixture
def consumer_src(monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put the consumer checkout's ``src`` and every workspace member on ``sys.path``.

    The checkout is ``repositories.consumer`` of ``config/projects.yaml``
    (``ASAGO_ORCH_CONSUMER`` overrides it). The members come from the
    consumer's own ``pyproject.toml``, so a new member needs no edit here.
    Skips when the checkout is absent or predates the shared rubric judge
    (``authoring/rubric_judge.py``).
    """

    from consumer_preparation import consumer_member_sources

    from asago_orch.config import ConfigError, load_config

    try:
        checkout = load_config().repository("consumer").path
    except ConfigError as exc:
        pytest.skip(f"the consumer checkout is not configured: {exc}")
    source = checkout / "src"
    judge = source / "asago_artifact_generator" / "authoring" / "rubric_judge.py"
    if not judge.is_file():
        pytest.skip(f"the consumer checkout has no shared rubric judge: {judge}")
    for path in reversed([source, *consumer_member_sources(checkout)]):
        monkeypatch.syspath_prepend(str(path))
    return source


@pytest.fixture
def consumer_packages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Put the consumer and its ``asago-bundle-core`` on ``sys.path``.

    Package preparation and the probes' offline bindings run the consumer's
    own code (``consumer_preparation``). Skips when the checkout is absent.
    """

    from consumer_preparation import use_consumer

    use_consumer(monkeypatch)


@pytest.fixture
def midojo_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Put MiDojo's SDK on ``sys.path``, for the tests that run its rubric judge.

    The judge is ``midojo_sdk.rubric_judge``, which the consumer's workspace
    installs. Skips when the MiDojo runtime checkout is absent or predates it.
    """

    from midojo_sdk_path import use_midojo_sdk

    use_midojo_sdk(monkeypatch)


@pytest.fixture(autouse=True)
def no_judge_retry_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the judge's retry after a transport error from sleeping in tests."""

    from asago_orch.qualification import judge_transport

    monkeypatch.setattr(judge_transport, "RETRY_DELAY_SECONDS", 0.0)


# Set to 1 to fail, not skip, a ``midojo`` test whose runtime is absent: the
# merge check runs ``-m midojo`` with it, so a missing runtime cannot pass.
REQUIRE_MIDOJO = "ASAGO_ORCH_REQUIRE_MIDOJO"


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):
    """Report a skipped ``midojo`` test as failed when ``REQUIRE_MIDOJO`` is 1."""

    outcome = yield
    report = outcome.get_result()
    if (
        os.environ.get(REQUIRE_MIDOJO) == "1"
        and report.skipped
        and not hasattr(report, "wasxfail")
        and item.get_closest_marker("midojo") is not None
    ):
        reason = report.longrepr[-1] if isinstance(report.longrepr, tuple) else ""
        report.outcome = "failed"
        report.longrepr = f"{REQUIRE_MIDOJO}=1 but the test skipped: {reason}"


# Shared fixtures that a test module requests by name.
from declared_support import real_contract_builder  # noqa: E402, F401
