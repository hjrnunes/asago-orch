from __future__ import annotations

from pathlib import Path
from typing import Any

from asago_orch.pins import capture_pins, sha256_file
from asago_orch.run import RunRecord


def create_run_record(
    config: Any, runs_root: Path, run_id: str | None = None, **options: Any
) -> RunRecord:
    return RunRecord.create(
        runs_root,
        pins=capture_pins(config),
        config_digest=sha256_file(config.source),
        stage_ids=[stage.id for stage in config.stages],
        run_id=run_id,
        **options,
    )
