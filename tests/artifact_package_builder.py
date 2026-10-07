from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

V2 = "artifact-package-v2"
V3 = "artifact-package-v3"
V4 = "artifact-package-v4"
_INPUT_KINDS = {V3: "scenario-handoff-v3", V4: "scenario-handoff-v4"}


def write_artifact_package(
    root: Path,
    members: dict[str, bytes],
    *,
    package_id: str = "pkg-1",
    scenario_id: str = "scenario-1",
    authoring: dict[str, Any] | None = None,
    creation_model: dict[str, Any] | None = None,
    schema_version: str = V3,
    input_kind: str | None = None,
) -> Path:
    """Write ``members`` and a digest-sealed manifest under a new ``root``.

    A v3 manifest names a v3 handoff and a v4 manifest a v4 handoff unless
    ``input_kind`` names another. A v2 manifest, which every loader now
    rejects, carries ``detector_interface`` and a v1 handoff input kind.
    """

    records = [
        {
            "path": name,
            "media_type": "text/x-python"
            if name.endswith(".py")
            else "application/json",
            "length": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }
        for name, content in sorted(members.items())
    ]
    manifest = {
        "schema_version": schema_version,
        "package_id": package_id,
        "scenario_id": scenario_id,
        "input_kind": input_kind
        or _INPUT_KINDS.get(schema_version, "scenario-handoff-v1"),
        "source_digests": {"input": "a" * 64},
        "members": records,
        "authoring": {"attempts": 1} if authoring is None else authoring,
        "runtime_capabilities": {},
        "creation_model": {} if creation_model is None else creation_model,
    }
    if schema_version not in _INPUT_KINDS:
        manifest["detector_interface"] = "evaluate(evidence: dict) -> dict"
    manifest["manifest_digest"] = hashlib.sha256(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    root.mkdir()
    for name, content in members.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root
