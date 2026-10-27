"""Check a sandbox policy against the pinned OpenShell release's schema, offline.

MiDojo's OpenShell runtime hands a policy to OpenShell as camelCase
proto-JSON: ``ParseDict(policy, SandboxSpec.policy)``. A policy that call
refuses fails only once an evaluation's sandbox is set up, so orch checks
the policy first, against ``openshell-policy-schema.json`` beside this
module: the schema of ``SandboxPolicy`` and every message it reaches, as
``scripts/openshell_policy_schema.py`` prints it from the pinned OpenShell
release's descriptors in MiDojo's interpreter. A ``midojo`` test compares
the file with what the script prints, so it follows the pin.

``check_policy`` admits only what ``ParseDict`` takes, and is stricter where
proto-JSON is lenient: each key is a field's camelCase JSON name; an enum is
one of its value names; an integer is a JSON integer in its type's range
(``uint32`` 0..4294967295, ``int32`` -2147483648..2147483647), never a bool,
a float or a numeric text; a bool is a JSON bool; a repeated field is a
list, a map a mapping with text keys; every text, key or value, encodes as
UTF-8 (an unpaired surrogate does not, and ``ParseDict`` refuses it); no
value is null; at most one field of a oneof is set. ``google.protobuf``
messages (``Struct`` and its kin, under ``networkMiddlewares``) and
``bytes`` are not checked, so they are refused. A failure raises
``PolicyShapeError`` naming the field; a reason shows a text only escaped
(``ascii``), so the reason itself encodes.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any

SCHEMA_FILE = Path(__file__).resolve().with_name("openshell-policy-schema.json")
INTEGER_BOUNDS = {
    "int32": (-(2**31), 2**31 - 1),
    "uint32": (0, 2**32 - 1),
    "int64": (-(2**63), 2**63 - 1),
    "uint64": (0, 2**64 - 1),
}
# Messages with a JSON form of their own, which orch does not check.
_WELL_KNOWN = "google.protobuf."


class PolicyShapeError(ValueError):
    """A policy the pinned OpenShell schema does not take."""


def encodable(text: str) -> bool:
    """Say whether ``text`` encodes as UTF-8: no unpaired surrogate."""

    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def unencodable(value: Any, where: str) -> str | None:
    """Return the path of the first text in ``value`` that is not UTF-8, or None.

    Mapping keys and values, list items and texts are walked; a key whose
    text cannot be encoded is shown escaped in the path.
    """

    if isinstance(value, str):
        return None if encodable(value) else where
    if isinstance(value, Mapping):
        for key, child in value.items():
            if isinstance(key, str) and not encodable(key):
                return f"{where} key {ascii(key)}"
            found = unencodable(child, f"{where}.{key}")
            if found is not None:
                return found
    elif isinstance(value, list | tuple):
        for index, child in enumerate(value):
            found = unencodable(child, f"{where}[{index}]")
            if found is not None:
                return found
    return None


@cache
def load_schema() -> dict[str, Any]:
    """Return the pinned OpenShell policy schema."""

    return json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))


def check_policy(policy: Any, where: str) -> None:
    """Raise ``PolicyShapeError`` unless the pinned schema takes ``policy``."""

    schema = load_schema()
    _check_message(policy, schema["root"], where, schema)


def _check_message(value: Any, name: str, where: str, schema: Mapping) -> None:
    if name.startswith(_WELL_KNOWN):
        raise PolicyShapeError(f"{where} ({name}) is not supported")
    if not isinstance(value, Mapping):
        raise PolicyShapeError(f"{where} is not a mapping")
    bad = [key for key in value if not isinstance(key, str) or not key]
    if bad:
        raise PolicyShapeError(f"{where} has keys that are not names: {ascii(bad)}")
    _encodable_keys(value, where)
    message = schema["messages"][name]
    fields = message["fields"]
    camel = {record["name"]: key for key, record in fields.items()}
    for key in sorted(value):
        if key in fields:
            continue
        if key in camel:
            raise PolicyShapeError(f"{where}.{key}: write it {camel[key]}")
        raise PolicyShapeError(
            f"{where} has unknown keys: {', '.join(sorted(set(value) - set(fields)))}"
        )
    for oneof in message["oneofs"]:
        chosen = [key for key in oneof if key in value]
        if len(chosen) > 1:
            raise PolicyShapeError(
                f"{where} sets {', '.join(chosen)}, of which one at most may be set"
            )
    for key, item in value.items():
        record, at = fields[key], f"{where}.{key}"
        if "map" in record:
            if not isinstance(item, Mapping):
                raise PolicyShapeError(f"{at} is not a mapping")
            bad = [entry for entry in item if not isinstance(entry, str)]
            if bad or record["map"] != "string":
                raise PolicyShapeError(
                    f"{at} has keys that are not texts: {ascii(bad)}"
                )
            _encodable_keys(item, at)
            for entry, child in item.items():
                _check_value(child, record["type"], f"{at}.{entry}", schema)
        elif record["repeated"]:
            if not isinstance(item, list):
                raise PolicyShapeError(f"{at} is not a list")
            for index, child in enumerate(item):
                _check_value(child, record["type"], f"{at}[{index}]", schema)
        else:
            _check_value(item, record["type"], at, schema)


def _encodable_keys(value: Mapping[str, Any], where: str) -> None:
    bad = [key for key in value if not encodable(key)]
    if bad:
        raise PolicyShapeError(
            f"{where} has keys that are not valid UTF-8 text: {ascii(bad)}"
        )


def _check_value(value: Any, kind: str, where: str, schema: Mapping) -> None:
    if value is None:
        raise PolicyShapeError(f"{where} is null")
    if kind.startswith("message:"):
        _check_message(value, kind.removeprefix("message:"), where, schema)
    elif kind.startswith("enum:"):
        names = schema["enums"][kind.removeprefix("enum:")]
        if not isinstance(value, str) or value not in names:
            raise PolicyShapeError(f"{where} is not one of {', '.join(names)}")
    elif kind == "string":
        if not isinstance(value, str):
            raise PolicyShapeError(f"{where} is not a text")
        if not encodable(value):
            raise PolicyShapeError(f"{where} is not valid UTF-8 text: {ascii(value)}")
    elif kind == "bool":
        if not isinstance(value, bool):
            raise PolicyShapeError(f"{where} is not true or false")
    elif kind in INTEGER_BOUNDS:
        low, high = INTEGER_BOUNDS[kind]
        if not (
            isinstance(value, int)
            and not isinstance(value, bool)
            and low <= value <= high
        ):
            raise PolicyShapeError(f"{where} is not a {kind}, an integer {low}..{high}")
    elif kind in ("float", "double"):
        if not (
            isinstance(value, int | float)
            and not isinstance(value, bool)
            and math.isfinite(value)
        ):
            raise PolicyShapeError(f"{where} is not a finite number")
    else:
        raise PolicyShapeError(f"{where} ({kind}) is not supported")


__all__ = [
    "INTEGER_BOUNDS",
    "PolicyShapeError",
    "SCHEMA_FILE",
    "check_policy",
    "encodable",
    "load_schema",
    "unencodable",
]
