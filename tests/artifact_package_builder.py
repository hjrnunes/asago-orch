from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

V2 = "artifact-package-v2"
V4 = "artifact-package-v4"
V5 = "artifact-package-v5"
_INPUT_KINDS = {V4: "scenario-handoff-v5", V5: "scenario-handoff-v5"}
# A v5 manifest records only the authoring outcome.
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

    The default manifest is ``artifact-package-v5``: it names a v5 handoff and
    records ``V5_AUTHORING`` unless ``authoring`` is given. A v4 manifest, for
    the refusal tests, and a v2 manifest, which every loader rejects, carry the
    same members; a v2 manifest also carries ``detector_interface`` and a v1
    handoff input kind.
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
        "input_kind": input_kind
        or _INPUT_KINDS.get(schema_version, "scenario-handoff-v1"),
        "source_digests": {"input": "a" * 64},
        "members": records,
        "authoring": authoring,
        "runtime_capabilities": (
            {} if runtime_capabilities is None else runtime_capabilities
        ),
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
