"""Run sequencing and persistent stage records.

The exports load on first use (PEP 562): the runner imports the qualification
package, and a qualification module that imports ``asago_orch.run.<module>``
must not drag the runner in behind it.
"""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, str] = {
    "DiscoverRunner": "asago_orch.run.discover",
    "DiscoveryError": "asago_orch.run.discover",
    "make_discover_runner": "asago_orch.run.discover",
    "RUN_FILENAME": "asago_orch.run.record",
    "RUN_OUTCOMES": "asago_orch.run.record",
    "RUN_SCHEMA_VERSION": "asago_orch.run.record",
    "STAGE_FILENAME": "asago_orch.run.record",
    "STAGE_STATUSES": "asago_orch.run.record",
    "ObservationSet": "asago_orch.run.record",
    "RunRecord": "asago_orch.run.record",
    "RunRecordError": "asago_orch.run.record",
    "StageRecord": "asago_orch.run.record",
    "new_run_id": "asago_orch.run.record",
    "output_digest": "asago_orch.run.record",
    "read_run": "asago_orch.run.record",
    "sha256_file": "asago_orch.run.record",
    "RunResult": "asago_orch.run.runner",
    "RunRunner": "asago_orch.run.runner",
    "StageOutcome": "asago_orch.run.runner",
}


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted([*globals(), *_EXPORTS])


__all__ = sorted(_EXPORTS)
