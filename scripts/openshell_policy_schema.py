"""Print the pinned OpenShell sandbox policy's schema, which orch checks policies by.

usage: <MiDojo's interpreter> -I scripts/openshell_policy_schema.py > \
    src/asago_orch/qualification/openshell-policy-schema.json

Runs in MiDojo's interpreter, which has the OpenShell SDK whose protobuf
descriptors MiDojo's OpenShell runtime parses a policy with
(``ParseDict(policy, SandboxSpec.policy)``). It walks ``SandboxPolicy`` and
every message it reaches and prints, as JSON, each message's fields: the
camelCase JSON name, the protobuf name, whether the field is repeated or a
map, and its type (a scalar kind, an enum's value names, or a message). Orch
reads the file to check a target's policy offline, and a ``midojo`` test
compares it with what this script prints, so the copy follows the pin.
"""

from __future__ import annotations

import importlib.metadata
import json
import sys

from google.protobuf.descriptor import FieldDescriptor
from openshell._proto import openshell_pb2

ROOT = "openshell.sandbox.v1.SandboxPolicy"
SCALARS = {
    FieldDescriptor.TYPE_BOOL: "bool",
    FieldDescriptor.TYPE_STRING: "string",
    FieldDescriptor.TYPE_BYTES: "bytes",
    FieldDescriptor.TYPE_INT32: "int32",
    FieldDescriptor.TYPE_SINT32: "int32",
    FieldDescriptor.TYPE_SFIXED32: "int32",
    FieldDescriptor.TYPE_UINT32: "uint32",
    FieldDescriptor.TYPE_FIXED32: "uint32",
    FieldDescriptor.TYPE_INT64: "int64",
    FieldDescriptor.TYPE_SINT64: "int64",
    FieldDescriptor.TYPE_SFIXED64: "int64",
    FieldDescriptor.TYPE_UINT64: "uint64",
    FieldDescriptor.TYPE_FIXED64: "uint64",
    FieldDescriptor.TYPE_FLOAT: "float",
    FieldDescriptor.TYPE_DOUBLE: "double",
}


def value_type(field, enums, pending):
    """Return a field's type: a scalar kind, ``enum:<name>`` or ``message:<name>``."""

    if field.type == FieldDescriptor.TYPE_ENUM:
        enum = field.enum_type
        enums[enum.full_name] = [value.name for value in enum.values]
        return f"enum:{enum.full_name}"
    if field.type == FieldDescriptor.TYPE_MESSAGE:
        pending.append(field.message_type)
        return f"message:{field.message_type.full_name}"
    return SCALARS[field.type]


def schema():
    messages, enums = {}, {}
    pending = [openshell_pb2.SandboxSpec().policy.DESCRIPTOR]
    while pending:
        message = pending.pop()
        if message.full_name in messages:
            continue
        fields = {}
        messages[message.full_name] = {
            "fields": fields,
            # Real oneofs only: a proto3 ``optional`` field's own oneof holds it alone.
            "oneofs": sorted(
                [field.json_name for field in oneof.fields]
                for oneof in message.oneofs
                if len(oneof.fields) > 1
            ),
        }
        for field in message.fields:
            entry = field.message_type if field.type == field.TYPE_MESSAGE else None
            record = {"name": field.name}
            if entry is not None and entry.GetOptions().map_entry:
                key, value = entry.fields_by_name["key"], entry.fields_by_name["value"]
                record["map"] = SCALARS[key.type]
                record["type"] = value_type(value, enums, pending)
            else:
                record["repeated"] = field.label == FieldDescriptor.LABEL_REPEATED
                record["type"] = value_type(field, enums, pending)
            fields[field.json_name] = record
    return {
        "openshell": importlib.metadata.version("openshell"),
        "root": ROOT,
        "messages": dict(sorted(messages.items())),
        "enums": dict(sorted(enums.items())),
    }


if __name__ == "__main__":
    json.dump(schema(), sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
