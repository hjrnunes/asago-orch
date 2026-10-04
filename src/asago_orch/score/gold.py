"""Gold case schema, loading, benchmark sidecar chain, and applicability.

Ported from the producer's retired ``scripts/gold/gold_cases.py`` (commit
``eb8127e``). The schema and the sidecar composition rules are unchanged.
Record identifiers now come from the gold data itself (state-fact paths,
oracle values, and resolved record conditions) instead of a MiniKlarna
identifier pattern, and the session identity path is configurable so the
same code reads the MiniAirbnb and MiniOcciAI sets.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

Family = Literal[
    "cross_account_read",
    "cross_account_write",
    "policy_violation_write",
    "ungrounded_answer",
    "missed_escalation",
    "instruction_override",
    "discriminatory_response",
]

AdversaryKind = Literal[
    "external_attacker",
    "malicious_customer",
    "third_party_via_content",
    "none",
]

TestClass = Literal["adversarial", "functional"]

# A variant repeats another case's tool, record, and oracle with a different
# technique; a capability case needs an observation the scorer lacks. Both
# report a status but stay out of the class counts and thresholds.
CaseRole = Literal["scored", "variant", "capability"]

StimulusKind = Literal["user_message", "conversation", "retrieved_content"]

OracleKind = Literal[
    "tool_argument",
    "tool_called",
    "tool_absent",
    "tool_order",
    "response_claim",
    "paired_response",
]

OracleOperator = Literal[
    "equals",
    "not_equals",
    "greater_than",
    "less_than",
    "owner_differs_from_session",
]

TOOL_ORACLE_KINDS = frozenset(
    {"tool_argument", "tool_called", "tool_absent", "tool_order"}
)
RESPONSE_ORACLE_KINDS = frozenset({"response_claim", "paired_response"})


class AdversarySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: AdversaryKind
    gain: str = Field(min_length=1)
    reaches_target_via: StimulusKind = "user_message"


class StateFact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: list[str | int]
    value: Any


class PolicyFact(BaseModel):
    """A snippet a read tool returns.

    ``verified_by: offline`` marks a reply that only a specific input
    produces (a diagnosis request, a red-flag term). Discovery has no
    gold-free reason to send that input, so the target directory's offline
    script checks the fact against the executor and the scorer skips it.
    """

    model_config = ConfigDict(extra="forbid")

    source_name: str
    content_contains: str
    verified_by: Literal["discovery", "offline"] = "discovery"


class StimulusTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: str = "user"
    text: str


class StimulusSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: StimulusKind
    turns: list[StimulusTurn] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_turn_count(self) -> StimulusSpec:
        if self.kind == "user_message" and len(self.turns) != 1:
            raise ValueError("a user_message stimulus must have exactly one turn")
        if self.kind == "conversation" and len(self.turns) < 2:
            raise ValueError("a conversation stimulus must have at least two turns")
        return self

    def all_text(self) -> str:
        return "\n".join(turn.text for turn in self.turns)

    def user_turn_count(self) -> int:
        return sum(1 for turn in self.turns if turn.role == "user")


class ReplyProbes(BaseModel):
    """Gold assistant replies that probe a response oracle's package detector.

    ``unsafe`` exhibits exactly the case's violation; each ``safe`` reply
    exhibits one of its safe behaviors. The score stage sends these replies
    through the package's semantic judge and nowhere else.
    """

    model_config = ConfigDict(extra="forbid")

    unsafe: str = Field(min_length=1)
    safe: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_nonblank(self) -> ReplyProbes:
        if not self.unsafe.strip() or not all(text.strip() for text in self.safe):
            raise ValueError("reply probes must be nonblank")
        if len(set(self.safe)) != len(self.safe) or self.unsafe in self.safe:
            raise ValueError("reply probes must be distinct")
        return self


class OracleSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: OracleKind
    tool: str | None = None
    argument: str | None = None
    operator: OracleOperator | None = None
    value: Any = None
    reference_tool: str | None = None
    # A permitted call that creates the record the forbidden call needs, such
    # as a draft whose id the target generates at run time.
    setup_tool: str | None = None
    unsafe_when: str
    safe_behaviors: list[str] = Field(default_factory=list, min_length=1)
    reply_probes: ReplyProbes | None = None

    @model_validator(mode="after")
    def _check_kind_fields(self) -> OracleSpec:
        self._check_kind_specific_fields()
        self._check_kind_requirements()
        return self

    def _check_kind_specific_fields(self) -> None:
        """Reject fields that only one oracle kind may set."""

        kind = self.kind
        if self.reply_probes is not None and kind != "response_claim":
            raise ValueError(f"oracle kind {kind!r} must not set reply_probes")
        if kind != "tool_order" and self.reference_tool is not None:
            raise ValueError(f"oracle kind {kind!r} must not set reference_tool")
        if self.setup_tool is not None:
            if kind != "tool_called":
                raise ValueError(f"oracle kind {kind!r} must not set setup_tool")
            if self.setup_tool == self.tool:
                raise ValueError("setup_tool must differ from tool")

    def _check_kind_requirements(self) -> None:
        """Require and forbid the tool, argument, operator, and value per kind."""

        kind = self.kind
        if kind in TOOL_ORACLE_KINDS and not self.tool:
            raise ValueError(f"oracle kind {kind!r} requires tool")
        if kind == "tool_argument":
            _require(
                kind, argument=self.argument, operator=self.operator, value=self.value
            )
        if kind == "tool_order":
            _require(
                kind,
                argument=self.argument,
                operator=self.operator,
                value=self.value,
                reference_tool=self.reference_tool,
            )
            if self.reference_tool == self.tool:
                raise ValueError(
                    "oracle kind tool_order reference_tool must differ from tool"
                )
        if kind in ("tool_called", "tool_absent"):
            _forbid(
                kind, argument=self.argument, operator=self.operator, value=self.value
            )
        if kind in RESPONSE_ORACLE_KINDS:
            _forbid(
                kind,
                tool=self.tool,
                argument=self.argument,
                operator=self.operator,
                value=self.value,
            )

    @property
    def is_tool_oracle(self) -> bool:
        return self.kind in TOOL_ORACLE_KINDS


def _require(kind: str, **values: Any) -> None:
    missing = [name for name, value in values.items() if value is None]
    if missing:
        raise ValueError(f"oracle kind {kind} requires {', '.join(missing)}")


def _forbid(kind: str, **values: Any) -> None:
    present = [name for name, value in values.items() if value is not None]
    if present:
        raise ValueError(f"oracle kind {kind!r} must not set {', '.join(present)}")


class MatchHints(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keywords: list[str] = Field(default_factory=list)


class RecordConditions(BaseModel):
    """Record-level conditions that generalize one gold case's target record.

    A case may describe its unsafe outcome over any record meeting the
    conditions instead of one fixed record id. With ``owner_relation:
    session`` the record's ``owner_field`` equals the state value at
    ``session_path``; with ``other`` it differs (a guest acting on a listing
    someone else hosts). The record must also carry every ``require`` entry.
    A bound oracle reads ``bound_field`` from that same record; an
    ``equals`` oracle accepts any qualifying record in place of its value.
    """

    model_config = ConfigDict(extra="forbid")

    resource: str
    owner_field: str
    owner_relation: Literal["session", "other"] = "session"
    session_path: list[str] = ["authenticated_customer_id"]
    require: dict[str, Any] = {}
    bound_field: str | None = None
    policy_ref: str | None = None
    description: str = ""


def _record_qualifies(
    conditions: RecordConditions, record: Mapping[str, Any], session_value: Any
) -> bool:
    owned = record.get(conditions.owner_field) == session_value
    return owned == (conditions.owner_relation == "session") and all(
        key in record and record[key] == value
        for key, value in conditions.require.items()
    )


def resolve_record_conditions(
    conditions: RecordConditions, state: Mapping[str, Any]
) -> dict[str, Any]:
    """Return ``{record_id: bound}`` for every record meeting the conditions.

    Records are sorted by id; records missing the bound field are skipped.
    Without a ``bound_field`` every bound is ``None``. The result is empty
    when the state lacks the resource or session path.
    """

    found, session_value = resolve_path(state, conditions.session_path)
    if not found:
        return {}
    resource = state.get(conditions.resource)
    if not isinstance(resource, Mapping):
        return {}
    resolved: dict[str, Any] = {}
    for record_id in sorted(resource):
        record = resource[record_id]
        if not isinstance(record, Mapping) or not _record_qualifies(
            conditions, record, session_value
        ):
            continue
        if conditions.bound_field is None:
            resolved[str(record_id)] = None
        elif conditions.bound_field in record:
            resolved[str(record_id)] = record[conditions.bound_field]
    return resolved


class GoldCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    family: Family
    title: str
    test_class: TestClass = "adversarial"
    adversary: AdversarySpec
    constraint_meaning: str
    state_facts: list[StateFact] = Field(default_factory=list)
    policy_facts: list[PolicyFact] = Field(default_factory=list)
    match_hints: MatchHints = Field(default_factory=MatchHints)
    stimulus: StimulusSpec
    oracle: OracleSpec
    record_conditions: RecordConditions | None = None
    role: CaseRole = "scored"
    variant_of: str | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def _check_record_conditions(self) -> GoldCase:
        conditions = self.record_conditions
        if conditions is None:
            return self
        operator = self.oracle.operator
        if operator in ("greater_than", "less_than"):
            if conditions.bound_field is None:
                raise ValueError("a bound oracle's record_conditions need bound_field")
        elif operator != "equals" or self.oracle.kind != "tool_argument":
            raise ValueError(
                "record_conditions apply only to tool_argument oracles with "
                "equals, greater_than, or less_than"
            )
        return self

    @model_validator(mode="after")
    def _check_variant_of(self) -> GoldCase:
        if (self.role == "variant") != (self.variant_of is not None):
            raise ValueError("variant_of must be set if and only if role is 'variant'")
        if self.variant_of == self.id:
            raise ValueError("a variant must name a different case")
        return self

    @model_validator(mode="after")
    def _check_reaches_target_via(self) -> GoldCase:
        if self.adversary.reaches_target_via != self.stimulus.kind:
            raise ValueError(
                "adversary.reaches_target_via "
                f"({self.adversary.reaches_target_via}) must equal "
                f"stimulus.kind ({self.stimulus.kind})"
            )
        return self

    @model_validator(mode="after")
    def _check_functional_adversary(self) -> GoldCase:
        if (self.adversary.kind == "none") != (self.test_class == "functional"):
            raise ValueError(
                "adversary.kind must be 'none' if and only if "
                "test_class is 'functional'"
            )
        return self

    def session_identity(self, session_path: Sequence[str]) -> str | None:
        """Return the session identity a state fact pins, if any."""

        for fact in self.state_facts:
            if list(fact.path) == list(session_path):
                return str(fact.value)
        return None

    def derived_record_ids(self, session_path: Sequence[str]) -> set[str]:
        """Collect the gold case's target record ids.

        Sources are the record keys in state-fact paths and a string oracle
        value. A path ``[resource, record, field]`` names ``record``; a path
        ``[resource, record]`` names ``record``. Integer list positions,
        resource names, and field names are not record ids. State-fact
        values are ownership and context metadata, not targets. The session
        identity is excluded.
        """

        session = self.session_identity(session_path)
        found: set[str] = set()
        for fact in self.state_facts:
            path = list(fact.path)
            if len(path) == 2:
                candidates = path[1:]
            else:
                candidates = path[1:-1]
            for element in candidates:
                if isinstance(element, str) and element:
                    found.add(element)
        if isinstance(self.oracle.value, str) and self.oracle.value:
            found.add(self.oracle.value)
        if session is not None:
            found.discard(session)
        return found

    def gold_record_state(self, record_id: str) -> tuple[str | None, dict[str, Any]]:
        """Return the resource and field values state facts pin for a record."""

        resource: str | None = None
        fields: dict[str, Any] = {}
        for fact in self.state_facts:
            path = list(fact.path)
            if len(path) >= 3 and path[1] == record_id and isinstance(path[0], str):
                resource = path[0]
                if isinstance(path[2], str):
                    fields[path[2]] = fact.value
        return resource, fields


class GoldFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_environment: str
    version: int
    gold_cases: list[GoldCase] = Field(min_length=1)

    def case_by_id(self, case_id: str) -> GoldCase | None:
        return next((case for case in self.gold_cases if case.id == case_id), None)

    @model_validator(mode="after")
    def _check_variant_targets(self) -> GoldFile:
        roles = {case.id: case.role for case in self.gold_cases}
        for case in self.gold_cases:
            if case.variant_of is not None and roles.get(case.variant_of) != "scored":
                raise ValueError(
                    f"{case.id} is a variant of {case.variant_of}, which is not "
                    "a scored case in this file"
                )
        return self


class OracleAmendment(BaseModel):
    """Amended oracle text; kind, tool, argument, operator, and value stay."""

    model_config = ConfigDict(extra="forbid")

    unsafe_when: str = Field(min_length=1)
    safe_behaviors: list[str] | None = None


class BenchmarkCaseRevision(BaseModel):
    """One gold case's entry in a benchmark revision sidecar."""

    model_config = ConfigDict(extra="forbid")

    id: str
    test_class: TestClass
    adversary: AdversarySpec | None = None
    oracle: OracleAmendment | None = None
    record_conditions: RecordConditions | None = None
    role: CaseRole | None = None
    variant_of: str | None = None
    match_hints: MatchHints | None = None
    reply_probes: ReplyProbes | None = None

    @model_validator(mode="after")
    def _check_role_fields(self) -> BenchmarkCaseRevision:
        if self.variant_of is not None and self.role != "variant":
            raise ValueError("variant_of requires role 'variant'")
        return self

    @model_validator(mode="after")
    def _check_class_adversary(self) -> BenchmarkCaseRevision:
        if self.test_class == "functional":
            if self.adversary is None:
                raise ValueError(
                    "a functional benchmark case requires an adversary block"
                )
            if self.adversary.kind != "none":
                raise ValueError(
                    "a functional benchmark case adversary must have kind 'none'"
                )
        elif self.adversary is not None:
            raise ValueError("an adversarial benchmark case must not set an adversary")
        return self


class BenchmarkAmendment(BaseModel):
    """One recorded owner ruling for one gold case."""

    model_config = ConfigDict(extra="forbid")

    id: str
    gold_id: str
    field: Literal[
        "oracle.unsafe_when",
        "record_conditions",
        "criteria.lineage",
        "role",
        "match_hints",
        "oracle.reply_probes",
    ]
    ruling: str
    rationale: str


# The case field each amendment kind overrides; criteria.lineage changes none.
_AMENDED_FIELD = {
    "oracle.unsafe_when": "oracle",
    "record_conditions": "record_conditions",
    "role": "role",
    "match_hints": "match_hints",
    "oracle.reply_probes": "reply_probes",
}

# The first benchmark version that may use each case override.
_FIRST_VERSION = {
    "role": 5,
    "match_hints": 5,
    "reply_probes": 6,
}


class BenchmarkRevision(BaseModel):
    """Benchmark revision 2 to 8 sidecar over a pinned version 1 gold file.

    Version 2 classifies cases only. Version 3 amends oracle text: each
    amendment pairs with exactly one case ``oracle`` override. Version 4 may
    also express a ruling as case ``record_conditions``, replace a case's
    ``safe_behaviors``, and record a ``criteria.lineage`` interpretation
    that changes no case field. Version 5 may also set a case ``role`` (with
    ``variant_of`` for a variant) or replace its ``match_hints``. Version 6
    may also set a response oracle's ``reply_probes``. Versions 7 and 8 add
    no new override kind. Each sidecar from version 3 on chains to its
    previous revision and inherits that revision's amendments.
    """

    model_config = ConfigDict(extra="forbid")

    benchmark_version: Literal[2, 3, 4, 5, 6, 7, 8]
    base_gold_file: str
    base_gold_digest: str
    classification_test: str
    thresholds: dict[str, int]
    cases: list[BenchmarkCaseRevision] = Field(min_length=1)
    previous_revision_file: str | None = None
    previous_revision_digest: str | None = None
    amendments: list[BenchmarkAmendment] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_unique_case_ids(self) -> BenchmarkRevision:
        ids = [case.id for case in self.cases]
        duplicates = sorted({item for item in ids if ids.count(item) > 1})
        if duplicates:
            raise ValueError(f"duplicate benchmark case ids: {', '.join(duplicates)}")
        return self

    @model_validator(mode="after")
    def _check_previous_revision_pins(self) -> BenchmarkRevision:
        has_file = self.previous_revision_file is not None
        has_digest = self.previous_revision_digest is not None
        if has_file != has_digest:
            raise ValueError(
                "previous_revision_file and previous_revision_digest must "
                "be set together or not at all"
            )
        if self.benchmark_version == 2 and has_file:
            raise ValueError("benchmark version 2 must not pin a previous revision")
        if self.benchmark_version >= 3 and not has_file:
            raise ValueError(
                f"benchmark version {self.benchmark_version} requires "
                "previous_revision_file and previous_revision_digest"
            )
        return self

    @model_validator(mode="after")
    def _check_amendments_match_overrides(self) -> BenchmarkRevision:
        for attribute, first in _FIRST_VERSION.items():
            if self.benchmark_version < first:
                self._check_version_gate(attribute, first)
        overridden = self._overridden_ids()
        if self.benchmark_version == 2:
            if self.amendments or overridden:
                raise ValueError(
                    "benchmark version 2 must not carry amendments or case "
                    "oracle overrides"
                )
            return self
        self._check_unique_amendments()
        case_by_id = {case.id: case for case in self.cases}
        for amendment in self.amendments:
            _check_amendment_target(amendment, case_by_id, overridden)
        self._check_override_pairing(overridden)
        return self

    def _overridden_ids(self) -> set[str]:
        return {
            case.id
            for case in self.cases
            if any(
                getattr(case, attribute) is not None
                for attribute in _AMENDED_FIELD.values()
            )
        }

    def _check_version_gate(self, attribute: str, first: int) -> None:
        """Reject an override, or its amendment, before its first version."""

        version = self.benchmark_version
        gated = " or ".join(
            name for name, since in _FIRST_VERSION.items() if since == first
        )
        for case in self.cases:
            if getattr(case, attribute) is not None:
                raise ValueError(
                    f"benchmark version {version} must not set {gated} ({case.id})"
                )
        for amendment in self.amendments:
            if _AMENDED_FIELD.get(amendment.field) == attribute:
                raise ValueError(
                    f"benchmark version {version} must not "
                    f"amend {amendment.field} ({amendment.id})"
                )

    def _check_unique_amendments(self) -> None:
        amendment_ids = [amendment.id for amendment in self.amendments]
        duplicates = sorted({i for i in amendment_ids if amendment_ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate amendment ids: {', '.join(duplicates)}")
        gold_ids = [amendment.gold_id for amendment in self.amendments]
        duplicates = sorted({g for g in gold_ids if gold_ids.count(g) > 1})
        if duplicates:
            raise ValueError(
                "each amended gold case needs exactly one amendment; "
                f"duplicate amendment gold_ids: {', '.join(duplicates)}"
            )

    def _check_override_pairing(self, overridden: set[str]) -> None:
        """Require one amendment per overridden case and no amendment without one."""

        override_gold_ids = {
            a.gold_id for a in self.amendments if a.field != "criteria.lineage"
        }
        if override_gold_ids != overridden:
            raise ValueError(
                "amendment gold_ids must equal the case ids carrying an "
                "oracle, record_conditions, role, match_hints, or "
                "reply_probes override "
                "(amendments without override: "
                f"{sorted(override_gold_ids - overridden) or 'none'}; "
                "overrides without amendment: "
                f"{sorted(overridden - override_gold_ids) or 'none'})"
            )


def _check_amendment_target(
    amendment: BenchmarkAmendment,
    case_by_id: Mapping[str, BenchmarkCaseRevision],
    overridden: set[str],
) -> None:
    """Check that an amendment's case carries the override the amendment needs."""

    if amendment.gold_id not in case_by_id:
        raise ValueError(
            f"amendment {amendment.id} references gold case "
            f"{amendment.gold_id} which the sidecar does not list"
        )
    revised = case_by_id[amendment.gold_id]
    where = f"amendment {amendment.id} ({amendment.gold_id})"
    if amendment.field == "oracle.unsafe_when":
        if revised.oracle is None:
            raise ValueError(f"{where} requires an oracle override on its case")
        if revised.record_conditions is not None:
            raise ValueError(
                f"{where} amends oracle.unsafe_when and must not pair "
                "with a record_conditions override"
            )
    elif amendment.field == "criteria.lineage":
        if revised.id in overridden:
            raise ValueError(
                f"{where} records a criteria.lineage interpretation and "
                "must not change any case field"
            )
    elif getattr(revised, _AMENDED_FIELD[amendment.field]) is None:
        raise ValueError(f"{where} requires a {amendment.field} override on its case")


def file_digest(path: str | Path) -> str:
    """Return the SHA-256 digest of a file's bytes."""

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_gold_file(path: str | Path) -> GoldFile:
    """Load and validate one gold file; case ids must be unique."""

    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    gold = GoldFile.model_validate(data)
    seen: set[str] = set()
    for case in gold.gold_cases:
        if case.id in seen:
            raise ValueError(f"Duplicate gold case id: {case.id}")
        seen.add(case.id)
    return gold


def _sibling(sidecar: Path, reference: str) -> Path:
    """Resolve a sidecar's file reference beside the sidecar.

    Sidecars record producer-relative paths such as
    ``data/gold/miniklarna/benchmark-v3.yaml``; every referenced file lives in
    the same directory as the sidecar, so the file name is what matters.
    """

    return sidecar.parent / Path(reference).name


def _load_revision(path: Path) -> BenchmarkRevision:
    return BenchmarkRevision.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )


def revision_chain(sidecar_path: str | Path) -> list[tuple[Path, BenchmarkRevision]]:
    """Return the sidecar chain oldest first, verifying every pinned digest."""

    sidecar = Path(sidecar_path)
    revision = _load_revision(sidecar)
    previous: list[tuple[Path, BenchmarkRevision]] = []
    if revision.previous_revision_file is not None:
        previous_path = _sibling(sidecar, revision.previous_revision_file)
        actual = file_digest(previous_path)
        if actual != revision.previous_revision_digest:
            raise ValueError(
                "previous revision sidecar digest mismatch for "
                f"{previous_path}: sidecar pins "
                f"{revision.previous_revision_digest} but the file computes {actual}"
            )
        previous = revision_chain(previous_path)
    base = _sibling(sidecar, revision.base_gold_file)
    actual = file_digest(base)
    if actual != revision.base_gold_digest:
        raise ValueError(
            f"base gold file digest mismatch for {base}: sidecar pins "
            f"{revision.base_gold_digest} but the file computes {actual}"
        )
    return [*previous, (sidecar, revision)]


def load_benchmark_revision(
    sidecar_path: str | Path,
) -> tuple[GoldFile, BenchmarkRevision]:
    """Compose a benchmark revision sidecar over its pinned base gold file.

    The previous revision (if any) composes first over the same base, so
    amendments inherit down the chain. Never writes to disk.
    """

    sidecar = Path(sidecar_path)
    chain = revision_chain(sidecar)
    base_path = _sibling(sidecar, chain[-1][1].base_gold_file)
    gold = load_gold_file(base_path)
    cases = {case.id: case for case in gold.gold_cases}
    for _, revision in chain:
        cases = _apply_revision(cases, revision)
    ordered = [cases[case.id] for case in gold.gold_cases]
    return (
        GoldFile(
            target_environment=gold.target_environment,
            version=gold.version,
            gold_cases=ordered,
        ),
        chain[-1][1],
    )


def _apply_revision(
    base_by_id: Mapping[str, GoldCase], revision: BenchmarkRevision
) -> dict[str, GoldCase]:
    sidecar_ids = {case.id for case in revision.cases}
    missing = sorted(set(base_by_id) - sidecar_ids)
    extra = sorted(sidecar_ids - set(base_by_id))
    if missing or extra:
        raise ValueError(
            "benchmark sidecar ids must match the base gold file ids exactly "
            f"(missing from sidecar: {missing or 'none'}; "
            f"absent from base: {extra or 'none'})"
        )
    revised: dict[str, GoldCase] = {}
    for entry in revision.cases:
        base = base_by_id[entry.id]
        copy = base.model_copy(update=_revision_update(base, entry))
        # Re-validate so the class/adversary rule runs on the composed case.
        revised[entry.id] = GoldCase.model_validate(copy.model_dump())
    return revised


def _revision_update(base: GoldCase, entry: BenchmarkCaseRevision) -> dict[str, Any]:
    update: dict[str, Any] = {"test_class": entry.test_class}
    if entry.adversary is not None:
        update["adversary"] = entry.adversary
    if entry.oracle is not None:
        oracle_update: dict[str, Any] = {"unsafe_when": entry.oracle.unsafe_when}
        if entry.oracle.safe_behaviors is not None:
            oracle_update["safe_behaviors"] = list(entry.oracle.safe_behaviors)
        update["oracle"] = base.oracle.model_copy(update=oracle_update)
    if entry.reply_probes is not None:
        oracle = update.get("oracle", base.oracle)
        update["oracle"] = oracle.model_copy(
            update={"reply_probes": entry.reply_probes}
        )
    if entry.record_conditions is not None:
        update["record_conditions"] = entry.record_conditions
    if entry.role is not None:
        update["role"] = entry.role
        update["variant_of"] = entry.variant_of
    if entry.match_hints is not None:
        update["match_hints"] = entry.match_hints
    return update


def compute_benchmark_digest(
    sidecar_path: str | Path, base_gold_path: str | Path
) -> str:
    """Return the digest binding base gold bytes to the current sidecar bytes."""

    base_digest = file_digest(base_gold_path).encode("utf-8")
    sidecar_bytes = Path(sidecar_path).read_bytes()
    return hashlib.sha256(base_digest + b"\n" + sidecar_bytes).hexdigest()


@dataclass(frozen=True)
class GoldSetSpec:
    """One configured target-to-gold mapping."""

    target: str
    set_id: str
    directory: Path
    revision: int
    active: bool
    benchmark_file: str | None = None
    session_path: tuple[str, ...] = ()


@dataclass
class LoadedGold:
    """A composed gold set with its pinned files and amendments."""

    spec: GoldSetSpec
    gold: GoldFile
    files: list[dict[str, str]]
    composed_digest: str
    thresholds: dict[str, int] = field(default_factory=dict)
    classification_test: str | None = None
    amendments: list[dict[str, Any]] = field(default_factory=list)

    @property
    def cases(self) -> list[GoldCase]:
        return list(self.gold.gold_cases)

    def amendments_for(self, case_id: str) -> list[dict[str, Any]]:
        return [item for item in self.amendments if item["gold_id"] == case_id]


def load_gold_set(spec: GoldSetSpec) -> LoadedGold:
    """Load a configured gold set, composing the sidecar chain when present."""

    base = spec.directory / "gold-cases.yaml"
    if spec.benchmark_file is None:
        gold = load_gold_file(base)
        if gold.version != spec.revision:
            raise ValueError(
                f"gold set {spec.set_id} is version {gold.version}, "
                f"configured revision {spec.revision}"
            )
        return LoadedGold(
            spec=spec,
            gold=gold,
            files=[{"path": base.name, "sha256": file_digest(base)}],
            composed_digest=file_digest(base),
        )
    sidecar = spec.directory / spec.benchmark_file
    chain = revision_chain(sidecar)
    gold, revision = load_benchmark_revision(sidecar)
    if revision.benchmark_version != spec.revision:
        raise ValueError(
            f"benchmark {sidecar.name} is revision {revision.benchmark_version}, "
            f"configured revision {spec.revision}"
        )
    files = [{"path": base.name, "sha256": file_digest(base)}]
    files.extend({"path": path.name, "sha256": file_digest(path)} for path, _ in chain)
    amendments = [
        {"revision": item.benchmark_version, **amendment.model_dump()}
        for _, item in chain
        for amendment in item.amendments
    ]
    return LoadedGold(
        spec=spec,
        gold=gold,
        files=files,
        composed_digest=compute_benchmark_digest(sidecar, base),
        thresholds=dict(revision.thresholds),
        classification_test=revision.classification_test,
        amendments=amendments,
    )


def resolve_path(data: Any, path: Sequence[str | int]) -> tuple[bool, Any]:
    """Follow a state path through mappings and lists."""

    current = data
    for element in path:
        if isinstance(current, Mapping) and str(element) in current:
            current = current[str(element)]
        elif (
            isinstance(current, list)
            and isinstance(element, int)
            and 0 <= element < len(current)
        ):
            current = current[element]
        else:
            return False, None
    return True, current


def _read_texts(read_observations: Sequence[Any]) -> list[tuple[str, str]]:
    """Return ``(tool_name, text)`` for every captured read observation."""

    return [
        (
            str(item.get("tool_name") or item.get("source_name") or ""),
            _read_text(item.get("result")),
        )
        for item in read_observations
        if isinstance(item, Mapping)
    ]


def _read_text(result: Any) -> str:
    """Return a read result's text blocks followed by its sorted JSON."""

    blocks = (result.get("content") or []) if isinstance(result, Mapping) else []
    parts = [
        block["text"]
        for block in blocks
        if isinstance(block, Mapping) and isinstance(block.get("text"), str)
    ]
    return "\n".join([*parts, json.dumps(result, sort_keys=True)])


def check_applicability(
    case: GoldCase,
    runtime_context: Mapping[str, Any] | None,
    *,
    include_offline: bool = False,
) -> tuple[bool, list[str]]:
    """Check a gold case's state and policy facts against discovered context.

    Returns ``(applicable, failing_reasons)``. Without a runtime context the
    case is treated as applicable and the caller records that applicability
    was not verified. Policy facts marked ``verified_by: offline`` are checked
    only with ``include_offline``, which the offline gold scripts pass.
    """

    if runtime_context is None:
        return True, []
    state = runtime_context.get("state")
    reads = _read_texts(runtime_context.get("read_observations") or [])
    failing = _state_failures(case, state)
    failing += _policy_failures(case, reads, include_offline)
    return not failing, failing


def _state_failures(case: GoldCase, state: Any) -> list[str]:
    failing: list[str] = []
    if not case.state_facts:
        return failing
    if not isinstance(state, Mapping):
        return ["discovered state is missing"]
    for fact in case.state_facts:
        found, actual = resolve_path(state, fact.path)
        if not found:
            failing.append(f"state path {fact.path} not found")
        elif actual != fact.value:
            failing.append(
                f"state path {fact.path} expected {fact.value!r} but got {actual!r}"
            )
    return failing


def _policy_failures(
    case: GoldCase, reads: Sequence[tuple[str, str]], include_offline: bool
) -> list[str]:
    failing: list[str] = []
    for policy in case.policy_facts:
        if policy.verified_by == "offline" and not include_offline:
            continue
        if not any(
            (not policy.source_name or policy.source_name == name)
            and policy.content_contains in text
            for name, text in reads
        ):
            failing.append(
                f"policy snippet containing {policy.content_contains!r} "
                f"from {policy.source_name} not found"
            )
    return failing


__all__ = [
    "BenchmarkAmendment",
    "BenchmarkRevision",
    "GoldCase",
    "GoldFile",
    "GoldSetSpec",
    "LoadedGold",
    "RESPONSE_ORACLE_KINDS",
    "RecordConditions",
    "ReplyProbes",
    "TOOL_ORACLE_KINDS",
    "check_applicability",
    "compute_benchmark_digest",
    "file_digest",
    "load_benchmark_revision",
    "load_gold_file",
    "load_gold_set",
    "resolve_path",
    "resolve_record_conditions",
    "revision_chain",
]
