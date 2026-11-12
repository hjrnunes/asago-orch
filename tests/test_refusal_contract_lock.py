"""Doctor names a contract mirror whose lock is of another version.

Each lock of a shared contract names the version of the contract it lists.
A mirror that carries a future lock, listing ``v9/...`` files and naming
another version, is an input this orch cannot check: the file findings name
paths alone, so doctor also reports the two recorded versions, naming the
mirror, its version and the authority's.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml
from config_keys import CONFIG_KEYS

from asago_orch.__main__ import build_parser, command_doctor

AUTHORITY_VERSION = "kit-v1"
MIRROR_VERSION = "kit-v9"
FILES = {"v1/schema.json": b"{}\n", "v1/valid/a.json": b'{"a": 1}\n'}
V9_FILES = {"v9/schema.json": b"{}\n", "v9/valid/a.json": b'{"a": 1}\n'}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _kit(root: Path, files: dict[str, bytes], version: str) -> None:
    """Write a contract root holding *files* and a lock naming *version*.

    The same shape ``test_doctor`` builds: the lock lists every file it
    holds, by its digest, and names the contract version it is a lock of.
    """

    for relative, data in files.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_bytes(data)
    root.mkdir(parents=True, exist_ok=True)
    (root / "CONTRACT.lock").write_text(
        json.dumps({"schema_version": version, "files": _digests(files)}),
        encoding="utf-8",
    )


def _digests(files: dict[str, bytes]) -> dict[str, str]:
    return {name: _sha(data) for name, data in files.items()}


def _config(tmp_path: Path, *, interpreter: str | None = "python") -> Path:
    """Return a config whose kit contract has a consumer mirror.

    ``interpreter`` None leaves the repositories empty: doctor then reports
    them as problems, which a test of the contract findings alone ignores.
    """

    if interpreter is not None:
        for key in ("producer", "consumer", "target"):
            path = tmp_path / key
            path.mkdir(exist_ok=True)
            (path / "python").write_text("", encoding="utf-8")
    document = {
        "version": 1,
        **CONFIG_KEYS,
        "repositories": {
            key: {
                "package": key,
                "path": str(tmp_path / key),
                "interpreter": interpreter or str(tmp_path / key / "python"),
            }
            for key in ("producer", "consumer", "target")
        },
        "contracts": [
            {
                "id": "kit",
                "authority": {
                    "repository": "producer",
                    "root": "data/kit",
                    "lock": "data/kit/CONTRACT.lock",
                },
                "mirror": {
                    "repository": "consumer",
                    "root": "vendored/kit",
                    "lock": "vendored/kit/CONTRACT.lock",
                },
            }
        ],
        "stages": [{"id": "s", "owner": "orch", "mode": "subprocess", "argv": ["x"]}],
    }
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def _doctor(config_path: Path, tmp_path: Path) -> int:
    args = build_parser().parse_args(
        [
            "doctor",
            "--config",
            str(config_path),
            "--runs-dir",
            str(tmp_path / "runs"),
        ]
    )
    return command_doctor(args)


def test_doctor_names_the_versions_of_a_mirror_lock_of_another_schema(
    tmp_path: Path, capsys
) -> None:
    _kit(tmp_path / "producer/data/kit", FILES, AUTHORITY_VERSION)
    _kit(tmp_path / "consumer/vendored/kit", V9_FILES, MIRROR_VERSION)

    assert _doctor(_config(tmp_path), tmp_path) == 1

    output = capsys.readouterr().out
    # The finding names the mirror, its version and the authority's.
    assert (
        f"contract kit: lock schema_version {MIRROR_VERSION!r} "
        f"(kit consumer mirror) differs from {AUTHORITY_VERSION!r} (authority)"
    ) in output
    assert "contract kit: DIFFERS" in output
    # The file findings keep naming the paths, as they did before.
    authority = tmp_path / "producer/data/kit"
    mirror = tmp_path / "consumer/vendored/kit"
    assert "kit consumer mirror lock has no digest for v1/schema.json" in output
    assert f"kit: consumer mirror file missing: {mirror / 'v1/schema.json'}" in output
    assert "kit authority lock has no digest for v9/schema.json" in output
    assert f"kit: authority file missing: {authority / 'v9/schema.json'}" in output


def test_doctor_reports_no_version_finding_when_the_locks_agree(
    tmp_path: Path, capsys
) -> None:
    _kit(tmp_path / "producer/data/kit", FILES, AUTHORITY_VERSION)
    _kit(tmp_path / "consumer/vendored/kit", FILES, AUTHORITY_VERSION)

    assert _doctor(_config(tmp_path, interpreter=None), tmp_path) == 1

    output = capsys.readouterr().out
    # The repositories report problems of their own, but the contract is ok
    # and no version finding appears.
    assert "contract kit: ok (2 files; producer authority, consumer mirror)" in output
    assert "lock schema_version" not in output
