from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

V5 = "artifact-package-v1"
V9 = "artifact-package-v9"
_INPUT_KINDS = {V5: "scenario-handoff-v1", V9: "scenario-handoff-v1"}
# A current manifest records only the authoring outcome.
V5_AUTHORING = {
    "status": "accepted",
    "terminal_status": "accepted",
    "review_status": {"artifact": "accepted"},
}


def _media_type(name: str) -> str:
    if name.endswith(".py"):
        return "text/x-python"
    if name.endswith(".json"):
        return "application/json"
    return "application/octet-stream"


def write_artifact_package(
    root: Path,
    members: dict[str, bytes],
    *,
    package_id: str = "pkg-1",
    scenario_id: str = "scenario-1",
    authoring: dict[str, Any] | None = None,
    creation_model: dict[str, Any] | None = None,
    runtime_capabilities: dict[str, Any] | None = None,
    schema_version: str = V5,
    input_kind: str | None = None,
) -> Path:
    """Write ``members`` and a digest-sealed manifest under a new ``root``.

    The default manifest is ``artifact-package-v1``: it names a scenario
    handoff and records ``V5_AUTHORING`` unless ``authoring`` is given. A v9
    manifest, for the refusal tests, carries the same members.
    """

    if authoring is None:
        authoring = V5_AUTHORING if schema_version == V5 else {"attempts": 1}
    records = [
        {
            "path": name,
            "media_type": _media_type(name),
            "length": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }
        for name, content in sorted(members.items())
    ]
    manifest = {
        "schema_version": schema_version,
        "package_id": package_id,
        "scenario_id": scenario_id,
        "input_kind": input_kind or _INPUT_KINDS[schema_version],
        "source_digests": {"input": "a" * 64},
        "members": records,
        "authoring": authoring,
        "runtime_capabilities": (
            {} if runtime_capabilities is None else runtime_capabilities
        ),
        "creation_model": {} if creation_model is None else creation_model,
    }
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
