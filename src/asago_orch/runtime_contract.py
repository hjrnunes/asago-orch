"""Build a target's runtime contract with the consumer's builder, and check it.

A target's ``artifact-runtime-contract-v3`` is the shared base contract
(``data/targets/shared/runtime-contract.json``) with the deliveries, limits and
seed slots of the target's ``runtime-spec.yaml`` applied
(``asago_orch.declared_target``). The shared base is the builder's input, not a
contract document: it carries no envelope, and the builder stamps the contract
it emits. The consumer owns that builder,
``asago_package.declared_runtime_contract.declared_runtime_contract`` from its
``packages/asago-package`` workspace member, beside the contract it builds; orch
keeps no copy of it. :class:`ConsumerContractBuilder` runs it in the consumer's
own interpreter (``repositories.consumer.interpreter``): the consumer is a
separate distribution with its own lock, and the builder needs no network.

A live target keeps its contract in the file its ``target.yaml`` names; doctor
and the tests check that file against the one the builder returns
(:func:`runtime_contract_drift`). ``scripts/gen_runtime_contracts.py`` writes
it. A declared target's contract is built when it loads.
:func:`runtime_contract_violation` reads a contract through the installed spec set
``asago_package`` carries, then words a schema fault as a JSON pointer.
"""

from __future__ import annotations

import functools
import json
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from asago_contracts_core import (
    ENVELOPE_FIELD,
    ContractEnvelopeError,
    InvalidDocumentError,
    UnknownFieldError,
)
from asago_package.contract_kit import contract_dir
from asago_package.runtime_contract_spec import (
    VERSION,
    VERSIONS,
    read_runtime_contract,
)
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

PLANTED_ITEM = "planted_item"
# The carrier finds a policy document by words in its body, so planted text is
# appended to the body; replacing the body could stop the carrier returning it.
APPEND_CONTENT_KINDS = frozenset({"policy_document"})
RUNTIME_CONTRACT_VERSION = VERSION
_VIOLATION_MESSAGE_LIMIT = 200
# Seconds the consumer's interpreter may take to import and run the builder.
BUILD_TIMEOUT_S = 60.0
_STDERR_LIMIT = 500
# Reads one JSON request on stdin and writes the contract as JSON on stdout.
_BUILD_SCRIPT = """\
import json, sys
from asago_package.declared_runtime_contract import declared_runtime_contract
request = json.load(sys.stdin)
contract = declared_runtime_contract(
    request["base"],
    seed_slots=request["seed_slots"],
    delivery=request["delivery"],
    limits=request["limits"],
)
json.dump(contract, sys.stdout)
"""


class RuntimeContractBuildError(ValueError):
    """The consumer's builder could not run or returned no contract."""


class ContractBuilder(Protocol):
    """Build a runtime contract from a base and a target's declared parts."""

    def __call__(
        self,
        base: Mapping[str, Any],
        *,
        seed_slots: Sequence[Mapping[str, Any]],
        delivery: Sequence[str] | None,
        limits: Mapping[str, int] | None,
    ) -> dict[str, Any]: ...


class ConsumerContractBuilder:
    """Run the consumer's ``declared_runtime_contract`` in its interpreter.

    The arguments travel as one JSON document on stdin, and the contract comes
    back on stdout. A result is kept per interpreter and request, so loading
    the same target again starts no second process.
    """

    def __init__(self, python: str | Path) -> None:
        self.python = str(python)

    def __call__(
        self,
        base: Mapping[str, Any],
        *,
        seed_slots: Sequence[Mapping[str, Any]],
        delivery: Sequence[str] | None,
        limits: Mapping[str, int] | None,
    ) -> dict[str, Any]:
        try:
            request = json.dumps(
                {
                    "base": base,
                    "seed_slots": list(seed_slots),
                    "delivery": None if delivery is None else list(delivery),
                    "limits": None if limits is None else dict(limits),
                },
                sort_keys=True,
                allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            # A YAML-only value, such as an unquoted date, has no JSON form.
            raise RuntimeContractBuildError(
                f"the runtime contract's parts are not JSON: {exc}"
            ) from None
        return json.loads(_build(self.python, request))


@functools.cache
def _build(python: str, request: str) -> str:
    """Return the contract text the consumer's builder writes for ``request``."""

    try:
        completed = subprocess.run(
            # -I keeps the caller's environment and directory off the path, so
            # the consumer's installed package is the one imported.
            [python, "-I", "-c", _BUILD_SCRIPT],
            input=request,
            capture_output=True,
            text=True,
            timeout=BUILD_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeContractBuildError(
            f"cannot run the consumer's runtime contract builder with {python}: {exc}"
        ) from None
    if completed.returncode != 0:
        detail = completed.stderr.strip()[-_STDERR_LIMIT:]
        raise RuntimeContractBuildError(
            f"the consumer's runtime contract builder ({python}) exited with code "
            f"{completed.returncode}: {detail}"
        )
    try:
        contract = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeContractBuildError(
            f"the consumer's runtime contract builder ({python}) wrote no JSON: {exc}"
        ) from None
    if not isinstance(contract, dict):
        raise RuntimeContractBuildError(
            f"the consumer's runtime contract builder ({python}) wrote no JSON object"
        )
    return completed.stdout


def default_mode(content_kind: str) -> str:
    """Return how planted text of ``content_kind`` is written into its field."""

    return "append" if content_kind in APPEND_CONTENT_KINDS else "replace"


@functools.cache
def _contract_validator(
    version: str = RUNTIME_CONTRACT_VERSION,
) -> Draft202012Validator:
    """Load one installed runtime-contract schema once, on first use.

    The consumer owns the contract, and ``asago_package`` carries it, so orch
    validates against the library's copy rather than a mirror of its own. Each
    version words its own faults: a v2 contract says ``controller`` where a v3
    contract says ``writable_by``.
    """

    path = contract_dir("runtime-contract") / version / "schema.json"
    return Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))


def _document_version(document: Any) -> str:
    """Return the installed version the document reads as, else the current one.

    The envelope selects the spec, as it does for the reader; a bare document
    names its version in ``schema_version``. Anything else falls back to the
    version orch writes today.
    """

    if not isinstance(document, Mapping):
        return RUNTIME_CONTRACT_VERSION
    envelope = document.get(ENVELOPE_FIELD)
    version = envelope.get("version") if isinstance(envelope, Mapping) else None
    if version not in VERSIONS:
        version = document.get("schema_version")
    return version if version in VERSIONS else RUNTIME_CONTRACT_VERSION


def _payload(document: Any) -> Any:
    """Return ``document`` without its envelope, which the schema does not declare."""

    if not isinstance(document, Mapping) or not isinstance(
        document.get(ENVELOPE_FIELD), Mapping
    ):
        return document
    return {key: value for key, value in document.items() if key != ENVELOPE_FIELD}


def _schema_violation(document: Any) -> str | None:
    """Return the hand-wording of the first schema violation, or ``None``."""

    validator = _contract_validator(_document_version(document))
    error = best_match(validator.iter_errors(_payload(document)))
    if error is None:
        return None
    pointer = "/" + "/".join(str(part) for part in error.absolute_path)
    return (
        f"{pointer} fails {error.validator}: {error.message[:_VIOLATION_MESSAGE_LIMIT]}"
    )


def runtime_contract_violation(document: Any) -> str | None:
    """Return the first violation of a runtime contract, or ``None``.

    The document is read through the installed spec set first, so an unsupported
    version (which lists the supported ones), an unknown ``requires`` entry, a
    mismatched ``spec_digest`` or a field outside the schema is refused with the
    reader's own wording. A schema fault keeps this module's wording:
    ``<json pointer> fails <keyword>: <message>``.
    """

    try:
        read_runtime_contract(document)
    except (InvalidDocumentError, UnknownFieldError) as error:
        return _schema_violation(document) or str(error)
    except ContractEnvelopeError as error:
        return str(error)
    return None


def render_runtime_contract(contract: Mapping[str, Any]) -> str:
    """Return the canonical text of a runtime contract file."""

    return json.dumps(contract, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def runtime_contract_drift(
    key: str, path: Path, expected: Mapping[str, Any]
) -> str | None:
    """Return the problem of a contract file that differs from ``expected``, or None."""

    try:
        actual = path.read_text(encoding="utf-8")
    except OSError:
        return f"target '{key}': runtime contract is missing: {path}"
    if actual == render_runtime_contract(expected):
        return None
    return (
        f"target '{key}': runtime contract differs from the one its runtime spec "
        "builds; run scripts/gen_runtime_contracts.py"
    )


def read_base(shared_dir: Path) -> dict[str, Any]:
    """Return the shared base contract that every target's contract extends."""

    document = json.loads((shared_dir / "runtime-contract.json").read_text("utf-8"))
    if not isinstance(document, dict):
        raise ValueError("the shared runtime contract must be a JSON object")
    return document
