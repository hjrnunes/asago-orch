# Asago code review across orchestration and generators

Review date: 2026-10-11. Status: findings and recommendations; fixes have not been implemented.

The current implementations contain seven supported bugs affecting request budgets, credential redaction, package executability, scenario coverage, configuration propagation, target reuse, and correction handling. The most valuable simplifications are to centralize physical-request accounting, share executable binding conformance cases, and separate normalization and repair decisions from their side effects.

This review covers `asago-orch`, `asago-scenario-generator`, and `asago-artifact-generator`, including the consumer's tool adapters. It examines the current code against documented behavior and contracts, rather than reviewing a diff against an earlier commit. The intended audience is the maintainers choosing the next fixes and refactoring work.

## Reviewed revisions and scope

| Repository | Reviewed commit |
| --- | --- |
| asago-orch | `f5ff7623e1cb7b04aa426c8b25d6623d11088930` |
| asago-scenario-generator | `effd911be4c17a4907d6d933df6a3367ce95dc51` |
| asago-artifact-generator | `b6536a74d2caa89289c2d480bd107f7ccf10d994` |

The review traced orchestration and reuse, execution configuration and evidence, scenario deduplication and discovery sanitization, authoring validation and transport, and adapter boundaries. It used each repository's `CLAUDE.md`, architecture documentation, contracts, implementation, and deterministic tests. Local source links below refer to those reviewed checkouts; line numbers may move after fixes.

Reproductions used synthetic inputs, existing test fixtures, and mocked providers or stage runners. No live model requests or attacks were executed. The findings establish the identified code paths and acceptance failures; they do not claim that historical live runs encountered every trigger. No implementation files or saved run records were changed.

## Behavior and contract findings

P1 means a high-priority correctness issue. P2 means a defect that should be fixed through the normal development queue. Priority describes impact under the stated trigger, not evidence that an incident has already occurred.

### F1 Service tier fallback exceeds authoring request caps

**Priority P1. Owner: artifact generator.**

When the provider returns HTTP 429 and a fallback service tier is configured, `_create` calls `_send` again without reserving another request through `retry_gate`. The additional dispatch is also absent from the retry accounting used by the budget. Aggregate, task, and author caps can therefore be exceeded.

An offline orchestrator reproduction set all three limits to one and supplied a scripted 429 followed by a valid plan. It produced `budget_exhausted` only before the next logical stage, after sending **two HTTP requests while recording one dispatch**. `last_retries` remained empty.

Source: [transport.py:218](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/transport.py:218).

**Fix:** Route every physical request, including tier fallback, through one reservation and accounting operation. Preserve the reason for the additional request separately from its budget charge.

**Regression coverage:** With one request available, a 429 must not dispatch a fallback. With two available, both requests must be counted. Cover fallback followed by a retryable transport error so the two retry mechanisms cannot combine to bypass the cap.

### F2 Discovery redaction preserves authorization credentials

**Priority P2. Owner: scenario generator.**

The sensitive-text regular expression consumes only the first whitespace-delimited token after an authorization key. For a value containing an authentication scheme, it removes the scheme and leaves the credential:

```text
Input:  Header Authorization: Bearer EXAMPLE_ONLY_TOKEN
Output: Header Authorization: [REDACTED] EXAMPLE_ONLY_TOKEN
```

A full offline discovery reproduction supplied that description in a synthetic MCP `tools/list` response. The token remained in both the resulting target profile and the rendered interpretation prompt. This demonstrates exposure if a tool description contains such a credential; it does not establish that a current target actually returns one.

Source: [redaction.py:20](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/target_discovery/redaction.py:20). The sanitized tool description flows through [discovery.py:440](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/target_discovery/discovery.py:440) into interpretation requests.

**Fix:** Redact the complete authorization value, including the credential following a scheme.

**Regression coverage:** Exercise bearer and basic authorization values through discovery and actual prompt rendering. Assert that the synthetic credential is absent from both the profile and the prompt, rather than checking only for the presence of `[REDACTED]`.

### F3 Authoring accepts stimulus slots that execution rejects

**Priority P2. Owner: artifact generator, with orch conformance coverage.**

Authoring slot checks inspect final `stimulus.user_text` and binding-name membership, but do not enforce all of execution's rules. Two counterexamples pass both complete plan and artifact validators:

- An undeclared `{{undeclared_account}}` in an earlier sequential history message.
- A final-text `{{order}}` placeholder whose declared binding has `expected_type="object"` and selects an entire object.

Orch rejects these as `undeclared slot: undeclared_account` and `non-scalar slot value: order`, respectively. Authoring can therefore accept a candidate that cannot execute, after its correction opportunities have passed.

Sources: [checks.py:671](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/checks.py:671) and [frozen_runtime.py:840](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/qualification/frozen_runtime.py:840).

**Fix:** Validate placeholders in every plan and artifact turn and require scalar bindings for interpolation. Use one stimulus-text iterator so final text and history receive the same checks.

**Regression coverage:** Run both counterexamples through authoring and execution validation. Add valid scalar bindings used only in history to ensure the fix preserves supported conversations.

### F4 Deduplication merges functional and adversarial scenarios

**Priority P2. Owner: scenario generator.**

Deduplication groups scenarios by control lineage, operation, claim level, discriminating comparisons, and constraints, but omits scenario kind. The production path passes functional and adversarial scenarios into this grouping together.

Two fully validated reply-level scenarios with the same control path demonstrate the loss. With a default adversarial shape, functional `SCN-001` becomes canonical and adversarial `SCN-002` becomes its duplicate. Giving the adversarial scenario a validated shape reverses the winner and discards the functional scenario instead.

These scenarios require different stimuli: the consumer authors ordinary legitimate requests for functional scenarios and adversarial pressure for adversarial scenarios. Orch unconditionally skips marked duplicates, so one distinct test disappears before authoring. The documented exclusion of attack shape from the key does not establish equivalence between functional and adversarial kinds.

Sources: [deduplication.py:128](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/stpa/scenario_prod/deduplication.py:128), [run.py:494](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/stpa/scenario_prod/run.py:494), and [handoff.py:49](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/run/handoff.py:49).

**Fix:** Partition internal deduplication groups by scenario kind. This need not change the persisted key contract unless the public identity is intentionally revised.

**Regression coverage:** Mixed functional and adversarial scenarios must retain one canonical per kind under both default and validated attack shapes. Existing deduplication within each kind should remain intact.

### F5 Execution drops adapter overrides from the selected configuration

**Priority P2. Owner: orch.**

Adapt resolves its adapter from the selected projects configuration. The execution launcher instead calls `load_config(overrides=os.environ)` without the caller's configuration path. Its command line carries neither the resolved adapter nor the selected configuration, so `--config` overrides can be lost between stages.

An offline reproduction loaded a temporary projects configuration selecting `/private/tmp/review-custom-garak-adapter`. The launcher's resolver selected the default consumer checkout's `asago-bundle-garak` instead. Neither the temporary configuration nor the custom adapter appeared in the composed launcher arguments.

Consequently, a template can be compiled with one adapter and instantiated or parsed with another. The same default-configuration lookup pattern also appears in the launcher's read-only operation resolution and deserves coverage in the fix.

Sources: [run_fresh_package_live.py:1196](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/qualification/run_fresh_package_live.py:1196) and [run_fresh_package_live.py:222](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/qualification/run_fresh_package_live.py:222).

**Fix:** Resolve adapter identity, revision, and required target policy once in the parent and pass them explicitly, or propagate the selected configuration consistently to the child.

**Regression coverage:** Use a custom configuration with a distinct adapter and consumer checkout. Assert that adapt and execute select the same adapter and record the same intended provenance.

### F6 Reuse does not verify target identity

**Priority P2. Owner: orch.**

Reuse checks safe-versus-twin compatibility but never compares the source run's target identity with the requested target. Stage copying verifies output digests, which establish integrity but do not establish that the outputs belong to the selected target.

An offline CLI reproduction using existing fake stage runners created a Klarna source run, then resumed it with `--target airbnb --from adapt --reuse safe-1`. Both commands exited successfully. The new run was labelled Airbnb while reusing the Klarna author output. The reproduction establishes missing admission validation; it did not execute those packages against a live Airbnb target.

This permits incompatible discovery, packages, or receipts to enter a differently labelled execution or scoring run. Later checks may reject some combinations, but target identity should be enforced before reuse.

Sources: [__main__.py:575](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/__main__.py:575) and [runner.py:714](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/run/runner.py:714).

**Fix:** Compare the requested target with the recorded source target before creating or copying the resumed run. Define explicit handling for older records that lack target identity.

**Regression coverage:** Refuse cross-target reuse from authoring, adaptation, execution, and scoring boundaries. Preserve same-target reuse and the documented safe-to-twin reuse of stages before execute.

### F7 Invalid prerequisite bindings bypass correction through a crash

**Priority P2. Owner: artifact generator.**

Prerequisite normalization calls `by_name.get(binding_name)` before checking that `binding_name` is a string. A model-produced JSON array or object therefore raises `TypeError` instead of producing a structural finding.

```python
collect_plan_findings_v2(
    {"runtime_bindings": [], "prerequisites": [{"binding": []}]},
    {},
    {},
)
# TypeError: unhashable type: 'list'
```

The exception escapes the ordinary findings path and becomes `authoring_crashed`, so the configured correction opportunity is lost.

Sources: [checks.py:2134](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/checks.py:2134) and [orchestrator.py:432](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/orchestrator.py:432).

**Fix:** Validate the type before dictionary lookup and let the existing prerequisite validator return the finding.

**Regression coverage:** Exercise list and object values through the orchestrator's correction path, rather than testing the helper alone.

## Structural review and simplification opportunities

These are design recommendations, separate from the confirmed defects. The dominant remaining complexity is duplicated boundary policy and transformations hidden inside validation or parsing. The existing stage and adapter interfaces provide useful foundations; the following changes strengthen them.

### Centralize dispatch and request accounting

**Concerns coupled:** retry policy, provider mechanics, and budget state.

The consumer's `_create` and `_send` implement independent paths for additional requests. Their accounting differs, as F1 demonstrates. Introduce one physical-dispatch boundary that reserves budget, sends the request, and records the attempt. Tier fallback and transport retry should decide whether to request another dispatch through that boundary.

Keep logical stage calls distinct from physical HTTP attempts in the evidence. This separation makes request caps testable without reproducing every stage's control flow and prevents a future fallback mechanism from silently escaping accounting.

### Share binding conformance cases across repositories

**Concerns coupled:** executable policy and repository location.

The consumer and orch independently implement binding declarations, schema traversal, value selection, placeholders, and type checks. Byte-identical contract files cannot detect differences between those implementations. F3 is one example. Another is array traversal: orch's declaration schema walker can accept a path through array `items` that its value selector cannot execute, while the consumer rejects that traversal.

Sources: [orch runtime_bindings.py:275](/Users/hjrnunes/workspace/hjrnunes/asago-orch/src/asago_orch/qualification/runtime_bindings.py:275) and [consumer bindings.py:882](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/bindings.py:882).

Add consumer-owned executable binding cases to the artifact contract and exercise them in both repositories. Cover declaration acceptance, selection, missing values, types, final-text slots, and history slots. Keep authoring-only repair suggestions separate from executable rules. This preserves repository ownership without requiring a shared runtime package.

### Make normalization explicit and validation pure

**Concerns coupled:** candidate transformation, validation, and evidence timing.

Consumer checks mutate nested bindings and add prerequisite consumers while collecting findings. Artifact checks can normalize the already accepted plan again. Transformation recording depends on remembering the length of a mutable list and slicing additions after validation.

Sources: [checks.py:940](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/checks.py:940) and [orchestrator.py:1471](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-artifact-generator/src/asago_artifact_generator/authoring/orchestrator.py:1471).

Have normalization return a candidate and its transformations explicitly, then run pure checks against that candidate. Preserve the raw response separately and freeze or independently copy the accepted plan at the stage boundary. Artifact checks should read that accepted plan without changing it. This makes evidence provenance and the rule that accepted plans remain fixed easier to enforce.

### Extract producer repair decisions from callbacks and journals

**Concerns coupled:** semantic repair decisions, call lifecycle, and persistence.

The producer's `parse_repair` parses, merges, validates, invokes cleanup, and appends a verdict to an outer mutable list. The caller then infers what happened from whether that callback ran. Warnings and repair records are updated across these phases.

Source: [loss_analysis_repair.py:3693](/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator/src/asago_scenario_generator/stpa/system_model/loss_analysis_repair.py:3693).

First extract a pure decision returning the merged draft, proposed and applied changes, warnings, and terminal verdict. Let the stage runner record those values explicitly after the decision. Then separate wire-format recovery and persistence if useful. Keep permitted edits explicit for each repair category; a generic repair framework would add scope without resolving the demonstrated coupling.

## Suggested implementation order

1. Fix F1 request accounting and F2 credential redaction, with deterministic reproductions converted into regression tests.
2. Fix F3 and F7 in consumer validation and add binding conformance cases exercised by orch.
3. Fix F4 scenario grouping and F5 configuration propagation in their owning repositories.
4. Add the F6 target-identity reuse guard, including compatibility behavior for older records.
5. Separate consumer normalization from validation, preserving accepted-plan and evidence behavior.
6. Extract the producer's pure repair decision and preserve replay behavior around the new boundary.

Each step can deliver independently. Contract changes must originate in their authority, be mirrored byte-identically, and pass `asago-orch doctor`. Existing immutable runs should remain unchanged; any later live verification should create new runs under the applicable approval and request limits.

## Validation results and limits

| Check | Result |
| --- | --- |
| Orch deterministic suite | 3,051 passed, 3 skipped |
| Orch Ruff lint | Passed |
| Orch Ruff format check | 222 files already formatted |
| Producer focused deduplication, redaction, and condition-binding tests | 80 passed |
| Consumer focused authoring, sequential, retry, and binding tests | 134 passed |
| Consumer bundle core tests | 113 passed |
| Consumer Garak adapter tests | 91 passed |
| Consumer MiDojo adapter tests | 2,470 passed, 18 skipped |
| Orch contract and environment doctor | Passed with the warnings below |

The producer and consumer main suites were sampled through the focused tests above; they were not run in full. The consumer adapter suites were run separately, as required by that repository. Passing existing tests does not negate the reproduced gaps, which are not covered by those tests.

Initial sandboxed test runs failed where deterministic tests needed local loopback sockets. Reruns with local permissions produced the passing counts above. No live provider or target was contacted.

Doctor verified all configured contract mirrors and reported two environment warnings: the optional MiDojo runtime is absent from this orch checkout, and 18 historical stage records still say `running` without a live orch process. These are environment and saved-record observations, not additional code findings; the records were left unchanged.
