# Research note: decomplection analysis of orch, producer, and consumer

Date: 2026-10-06. Scope: read-only analysis of three repositories on `main`:
`asago-orch` at `c76806a`, `asago-scenario-generator` (producer) at
`f6ff1a88`, and `asago-artifact-generator` (consumer) at `63ece04`. No code
changed, no pipeline ran, and no model or target was contacted. The method
follows Rich Hickey's "Simple Made Easy": find the places where separate
concerns are braided together (complected), and show how to separate them.

## Bottom line

Complexity at the function level is already low. Phase 1 left every function at
a CRAP score of 10 or below. The complexity that remains is structural, and it
comes from two sources.

1. **Rules restated instead of shared (Why x Where).** Several rules live in
   more than one module or repository: the model-profile format, the framed
   digest, artifact-package facts, setup permissions, stage status, binding
   vocabulary, and repair codes. Ten of these copies already disagree (see
   [Copies that already disagree](#copies-that-already-disagree)). One
   disagreement changes behavior today: execute applies two setup-admission
   rules, and the stricter one silently overrides the documented one.
2. **Orchestrators that also keep a mutable record (When x How x Value x
   Time).** Four places sequence work and accumulate state in one spot:
   - the orch runner and its ledger;
   - the execute receipt;
   - the consumer's two parallel journals;
   - the producer's shared call and error lists.

   In each case, you cannot test or change the sequencing without the record.

The most valuable work is small:
- Resolve the setup-admission rule.
- Fix the port drift in failure receipts.
- Close the target-profile contract gap.
- Give stage status and gold isolation a single owner each in orch.

Larger restructurings can follow. The existing replay recordings can check
each of them.

## Method

Five read-only agents each analyzed one area:

| Area | Scope |
| --- | --- |
| orch hub | `__main__.py`, `config.py`, `run/`, `score/`, `gold_guard.py`, `stage_coverage/` |
| orch qualification | `src/asago_orch/qualification/` |
| producer pipeline | `pipeline/`, `models/`, `cli/`, `target_discovery/`, `report/`, `data/` |
| producer STPA | `stpa/` (sampled by function length and import fan-out; about 60,000 lines) |
| consumer | the whole `src/asago_artifact_generator/` package |

I analyzed the cross-repository seams directly: contracts, shared
configuration, and duplicated code. I also re-checked the highest-stakes
claims against the code.
[Verification and open questions](#verification-and-open-questions) separates
confirmed findings from claims that are still only the agents' readings.

### Vocabulary

- **Simple**: one fold; one role.
- **Complex**: braided together.
- **Complecting**: braiding concerns together.

Each finding names the dimensions it braids:

| Dimension | Covers |
| --- | --- |
| What | Domain rules, transformations |
| Who | Components, modules, actors |
| How | Mechanism, library, infrastructure |
| When | Order, sequencing, lifecycle |
| Where | Paths, files, ports, interpreters |
| Why | Policy, validation, configuration |
| Value x Time | Mutable state: a value depends on when you read it |
| Data x Behavior | Information trapped inside objects or methods |

## Copies that already disagree

| Rule | Copies | Disagreement |
| --- | --- | --- |
| Setup admission | orch `qualification/frozen_live_dispatch.py:1010-1047`, `qualification/frozen_runtime.py:678-698` | The first copy always admits read-only setups. The second rejects any setup that `setup_permissions` does not list. `_validate_declarations` runs both, so the strict rule wins and the documented rule never applies. |
| Ports in failure receipts | orch `qualification/frozen_live_dispatch.py:1334-1342` | A failure receipt records `SAFE_TARGET_PORTS`, but `run_fresh` picks free ports by default. The same receipt's `route` record holds the real ports. |
| "Executed" | orch `run/execute.py:425-476`, `score/evidence.py:584-592` | Execute counts a readable receipt, with a special case for `port_in_use:`. Score reads the receipts again and decides from the detector-outcome set. |
| Framed digest | producer `models/canonical.py:142`; consumer `input_adapter.py:761` and `target_inputs.py:549`; orch `qualification/target_profile.py:33` | The consumer's `target_inputs` copy skips NFC normalization. It works today only because the producer's models normalize their input (`models/canonical.py:25-29`). |
| Model-profile fields | producer `model_profiles.py`, `stpa/pipeline/llm_config.py`; consumer `profiles.py`; orch `qualification/model_runtime.py:72-73`, `qualification/run_recipe.py:149-182` | The consumer reads `strict_json_schema` but not `json_schema_strict`. The producer and orch read both, each with its own defaults. Every reader accepts a flat or a nested layout "for compatibility". |
| `rule_span` | producer `stpa/models/loss_analysis.py:315-322` and four prose copies | The prose says "exact contiguous substring". The code accepts a case-insensitive (`casefold`) match. |
| Stop-reason precedence | producer `report/synthesis.py:308-357`, `pipeline/synthesis.py:3508-3560` | Only the synthesis copy sorts. The two copies handle a missing obligation ID differently. |
| Recorded call counts | producer `stpa/obligation_aware/contracts.py:143`, `stpa/system_model/run.py:911` | The first is typed `Literal[0, 1]` and set to `1`. The second reports the constant 4. Neither counts the attempts actually made. |
| Replay network guard | producer `replay_gate.py:242`, consumer `replay_gate.py:289` | The consumer copy also refuses name lookups and strips more environment variables. |
| Contract ownership | orch `CLAUDE.md`; `config/projects.yaml`; producer and consumer `CLAUDE.md` | The orch guide says the consumer owns `target-profile`, but `projects.yaml` and both locks name the producer. The producer guide says the consumer owns "generated detector code", but the consumer guide says packages contain none. |

## Cross-repository view

Every contract has a schema, and `doctor` checks that the mirrored copies are
byte-identical. Several rules sit around the schemas rather than inside them:
digest framing, package member layout, the profile format, and condition
semantics. These rules are code, and the code has been copied between
repositories.

### Rules copied across repositories

#### Model profiles

The producer's `config/model-profiles.yaml` is the most widely shared input,
and it has no contract.

- Four or more parsers read it, across three repositories:
  - producer `model_profiles.load_profile` and
    `stpa/pipeline/llm_config.resolve_llm_client_from_profile`;
  - consumer `profiles.load_authoring_profile`;
  - orch `qualification/model_runtime.resolve_llm_client_from_profile` and
    `qualification/run_recipe.read_profile_settings`.
- Each parser has its own field list and defaults (see the table above). The
  consumer accepts two layouts, citing "compatibility with existing
  qualification helpers" (`profiles.py:83-87`).
- The profile name `gemma4-oc` appears 7 times in `config/projects.yaml`. It is
  also a code default in 6 places in orch:
  - `run/execute.py:28`;
  - `run/discover.py:529`, `:541`, and `:546`;
  - `__main__.py:616`;
  - `qualification/run_recipe.py:55`;
  - `qualification/run_fresh_package_live.py:1099`.
- The relative default `config/model-profiles.yaml` appears in both producer
  CLIs, the consumer CLI, `SynthesisInputs`, and orch discover and execute.
  Orch resolves it against the producer checkout (`run/score.py:97-99`,
  `run/execute.py:361`). The components resolve it against their working
  directory.
- The CLI `--profile` override reaches discover, generate, and author. It does
  not reach execute or score, because both reject stage arguments
  (`run/execute.py:137-138`, `run/score.py:205-206`).

#### LLM client

Orch's `qualification/model_runtime.py` holds trimmed copies of three producer
functions. The copies have diverged from the originals.

| orch copy | producer original |
| --- | --- |
| `safe_llm_call` | `stpa/infra/llm_helpers.py:1094` |
| `resolve_llm_client_from_profile` | `stpa/pipeline/llm_config.py:14` |
| `strict_json_schema.to_openai_strict_schema` | `strict_schema.py:278` |

The consumer has its own transport (`authoring/transport.py`).

#### Framed digest and the target-profile contract

The framed digest is SHA-256 over a versioned domain, a NUL byte, and canonical
JSON. It is implemented four times, and one copy omits NFC normalization (see
the disagreement table). The contract that should catch this has gaps:

- The authority, producer `data/contracts/target-profile/target-profile-v1/`,
  contains `canonical-digests.json`, `expected-violations.json`, `valid/`, and
  `invalid/`. `config/projects.yaml` mirrors only `schema.json` to the
  consumer, so the consumer never tests against the vectors.
- Orch has no target-profile mirror at all. It validates the profile by hand
  in `qualification/target_profile.py`, which describes itself as a "Small
  validator for the producer-owned execution target profile contract".
- The scenario-handoff contract, by contrast, mirrors its digest vectors.

#### Artifact package

- The consumer's `package_io.py` and `metadata_policy.py`, and orch's
  `qualification/artifact_package_runtime.py`, define the same functions:
  `_manifest_digest`, `validate_artifact_package_contract`, and
  `secret_metadata_paths`. The function bodies differ.
- The mirrored `artifact-package-v3/schema.json` describes only the manifest.
  It names `tool_call_condition.json` and `judge.json` in prose only. Orch
  reads `plan.json`, `stimulus.json`, `inputs.json`, `bindings.json`,
  `judge.json`, and `tool_call_condition.json` by fixed name, with no schema
  (`score/evidence.py:434-527`, plus several `qualification/` modules).
- The consumer verifies the lock digest of its own schema but never validates
  manifests against that schema (`package_io.py:446-459`). Instead,
  `_manifest_from_dict` and `_validate_manifest_fields` re-implement the rules
  by hand.
- Orch keeps `artifact-package-v1/` and `-v2/` schema copies that
  `projects.yaml` does not list, so `doctor` never checks them.

#### Replay gates

The producer and the consumer each ship a `replay_gate.py`. Both contain
`install_network_guard`, `replay_environment`, and their own JSON tree
comparison. The guards have drifted apart (see the disagreement table).

### Reads outside any contract (Who x Who)

| Reader | Reads | Owner | Contract |
| --- | --- | --- | --- |
| orch `run/runner.py:98-145` | `observation.assessment.disposition`, `deduplication.status` in scenario YAML | producer | Orch has no `scenario-handoff` mirror. |
| orch `score/evidence.py:251-269`, `score/conditions.py:41-55` | `scenarios/*.yaml` and the paired `.feature`, through two loaders with different leniency: one keeps any YAML, the other filters by `schema_version` prefix | producer | None |
| orch `score/evidence.py:280-335` | `*.failure-evidence.json` (`attempts[].decoded_output`, `findings[].code`) and `*.blocked.json` | consumer | None. These are debug records. |
| orch `run/discover.py:201-248`, `:257`, `:460-468`, `:492` | the scanner path `asago-target-scan` next to the producer interpreter, the `mcp` subcommand, 8 flags, the output name `execution-target-profile.json`, and capture diagnostics | producer | The argv is hard-coded in Python. The generate and author argv live in `projects.yaml`. |
| orch `__main__.py:636` | the consumer flag `--review-model-profile`, which `projects.yaml` does not mention | consumer | None |
| consumer `replay_gate.py:3-19`, `:44`, `:644-734` | orch's `runs/<id>/stages/author/stage.json`, `items[].argv`, `items/<ID>.log`, `output/` | orch | None |
| producer `stpa/scenario_prod/target_observations.py:103-176` | orch capture bookkeeping (`read_observation_input`, `read_observation_diagnostics`) | orch | Partial |
| producer `pipeline/synthesis.py:198-205` | the default observation contract `qualification-live-v1`, which describes orch's live dispatch | orch | `projects.yaml` passes the contract explicitly. |
| orch `qualification/live_helpers.py:326-386`, `:508`, `:538-550`, `:623-659` | Garak private internals: `OpenAIResponsesGenerator._call_model.__wrapped__`, `_config.system.parallel_attempts`, `attempt.notes[...]`, `detector.evaluation_generator`, `GARAK_LOG_FILE` | Garak fork | The pinned revision limits the exposure. |
| orch `qualification/safe_lifecycle.py:210-247`, `qualification/run_recipe.py:90-126` | `-m mini_agents --domain`, `.venv/bin/ogx`, `ogx-config.yaml`, a mirror of `mini_agents.kernel.stack.MCP_SERVERS`, `KLARNA_SEED` | target | None |

The consumer replay gate re-runs the absolute argv recorded in `stage.json`,
so replays are tied to checkout paths (What x Where). The 2026-10-05 handoff
already records the cost: the p53 author recordings name worktrees that no
longer exist, and you must recreate those paths to replay them.

### The executor's format inside scenario meaning (When x Who)

Handoff v3 carries a `tool_call_condition` that is ready for Garak, with
discovery-time facts already resolved to literals
(`stpa/scenario_prod/tool_call_binding.py:1-25`).

- The producer evaluates state predicates at generation time with "arm 1"
  truth rules. The module itself says these differ from the stricter Stage 5
  check on mixed-type operands.
- Garak's `toolcall.ToolCallCondition` evaluates the call-level parts at
  execution time.
- The consumer copies the condition into the package unchanged.
- The producer also rates `garak_testability` by attack zone
  (`stpa/scenario_prod/enrichment.py:58-65`, `:246-253`).

Moving detection into Garak was a recorded decision, and the pass-through
itself is simple. The braid is that one condition's meaning is split across
two times (generate and execute) and two codebases. The `tool_call_condition`
v1 contract also has no file of its own. It exists only as `$defs` inside
`handoff-v3/schema.json` and as `validate_condition` in the Garak fork. I
recommend making the seam explicit rather than undoing it: give the condition
its own contract ID and test vectors that the producer and the Garak fork
share.

## orch hub

Paths in this section are relative to `asago-orch/src/asago_orch/`.

The hub reads `config/projects.yaml`, runs the pipeline, writes immutable run
records, and scores against gold. Its pieces are mostly sound. The complexity
comes from policy and stage knowledge spread through generic machinery.
`RunRunner` calls itself generic (`run/runner.py:468`, "without embedding
stage-specific behavior"), but it holds code specific to author, discover,
execute, and score. Stage status rules and the gold-isolation rule are each
written out in several places. In-process stages communicate through attribute
probing and ledger mutation, not through a declared interface.

### 1. The runner braids generic sequencing with stage knowledge

- **Dimensions**: What x Who x Why
- **Location**: `run/runner.py:98-145`, `:394-426`, `:482-515`, `:944-953`,
  `:1320-1321`, `:1555-1556`, `:1576-1577`
- **The braid**:
  - `_author_section` returns `None` unless `stage.id == "author"`. It parses
    the producer's scenario YAML to find
    `observation.assessment.disposition == "analytical_only"` and
    `deduplication.status == "duplicate"`.
  - `_foreach_skip` builds `not_authored` records, and the generic foreach
    loop calls it for every item (`:1440`).
  - `__post_init__` hard-codes the discover, execute, and score factories.
  - `_attempt_stage` has separate branches for `DiscoveryError` and
    `ExecuteError`.
  - `_argv` special-cases `discover`, and both gold checks begin with
    `if stage.id == "score": return`.
- **Impact**: Two kinds of change require editing the 1,180-line,
  40-method `RunRunner`: adding a stage, and changing how the producer marks a
  non-executable scenario. You can test the skip rule only through the foreach
  runner.
- **Decomplection**: Inject the runner registry from outside. Make skipping a
  declared foreach rule or a hook supplied by the owning stage.

  ```python
  # before (run/runner.py:1440)
  skipped = _foreach_skip(stage, item)  # author-only, reads producer YAML
  # after
  skipped = self.item_filters.get(stage.id, no_skip)(
      item
  )  # injected; handoff.py owns the fields
  ```

### 2. Status, outcome, reuse, and loop-guard policy across nine sites

- **Dimensions**: Why x Where
- **Location**:
  - `run/runner.py:79-95`: status sets and `item_succeeded`.
  - `run/runner.py:147-165`: `is_reusable_stage`.
  - `run/runner.py:235-246`: range classification and the stop rule.
  - `run/runner.py:272-282`: failure kind to status.
  - `run/runner.py:285-292`: exception to kind.
  - `run/runner.py:621-629`: run outcome.
  - `run/runner.py:878-882`: fallback failure signature.
  - `__main__.py:569-575`: plan exit code.
  - `__main__.py:763-770`: run exit code.
- **The braid**: One decision table is split across two modules, and each piece
  sits next to I/O or recording code. The table covers:
  - stage status;
  - whether the stage is readable or reusable;
  - whether it counts toward the loop guard;
  - the run outcome;
  - the exit code.

  `is_reusable_stage` repeats `{"succeeded", "partial", "reused"}` as a literal
  instead of using `READABLE_STATUSES`. `item_succeeded` tells execute items
  from foreach items by checking for an `"executed"` key, so the record's shape
  doubles as a type tag.
- **Impact**: Consider the question "should a blocked stage stop the run?"
  Changing the answer means editing `_RangeProgress`, `_execute_range`, and
  `run_exit_code` together. The rule for legacy records shares a function with
  the rule for current statuses.
- **Decomplection**: Put the whole table in one pure module.

  ```python
  # run/status.py
  def attempt_status(failure_kind, exit_code, items, interrupted) -> Status: ...
  def is_readable(status) -> bool: ...
  def is_reusable(doc) -> bool: ...  # includes the legacy item_failures rule
  def run_outcome(statuses, dry_run) -> Outcome: ...
  def exit_code(statuses) -> int: ...
  ```

### 3. In-process stages: an implicit interface and a shared mutable ledger

- **Dimensions**: Data x Behavior, Value x Time, Who x Who
- **Location**:
  - `getattr` probing: `run/runner.py:1045`, `:1056`, `:1072`, `:1317`, and
    `__main__.py:590`.
  - Ledger writes: `run/execute.py:267`, `:280`; `run/discover.py:320`;
    `run/score.py:390`.
  - Read-backs: `run/runner.py:945-991`.
  - Interrupt payload: `exc.items = item_records` at `run/runner.py:1504`.
- **The braid**:
  - The runner discovers capabilities through optional attributes:
    `fingerprint_repositories`, `fingerprint_inputs`, `fingerprint_profiles`,
    `plan_argv`, and `plan_note`.
  - In-process stages return `None`. They report results by writing
    `ledger.stage(id).items` and `.subprocesses` before they return or raise,
    and the runner reads those fields back.
  - Discover's subprocesses travel through two channels: the ledger and
    `DiscoveryError.subprocesses`.
  - Interrupted foreach items ride on an attribute added to the exception.
- **Impact**: A record is correct only if the stage writes to the ledger before
  it raises. If an attribute name has a typo, `getattr(..., ())` silently drops
  a component from the fingerprint.
- **Decomplection**: Declare a Protocol and return a value.

  ```python
  class StageRunner(Protocol):
      def plan(self, stage, layout) -> tuple[str, ...]: ...
      def fingerprint(self, stage) -> FingerprintParts: ...
      def run(self, stage, layout) -> StageResult: ...


  @dataclass(frozen=True)
  class StageResult:
      items: tuple[dict, ...] = ()
      subprocesses: tuple[dict, ...] = ()
      failure: Failure | None = None
  ```

### 4. Gold isolation keyed to the literal "score" in six places

- **Dimensions**: Why x Where
- **Location**: `config.py:339` (placeholder resolution), `:1032` (argv check),
  `:1057` (settings check); `run/runner.py:1555`, `:1576` (argv and content
  guard exemptions); `run/score.py:203`. Related: `run/score.py:65`
  (`LEAKAGE_STAGES`).
- **The braid**: The rule "only the gold-reading stage may touch `data/gold/`"
  is written as `stage.id != "score"` throughout parsing, placeholder
  rendering, the runner's pre-attempt checks, and the score runner.
- **Impact**: Renaming the stage, or adding a second gold reader such as a
  separate leakage audit, means updating six checks consistently. This is the
  property that keeps recovery scores free of contamination.
- **Decomplection**: Declare `gold_access: true` on the stage in
  `projects.yaml`. Expose it as `Stage.reads_gold`, and enforce it with one
  `gold_policy.check(stage, argv, inputs)` that both the loader and the runner
  call.

### 5. The score package depends on run internals and re-derives execution outcomes

- **Dimensions**: Who x Who, Why x Where, How x What
- **Location**:
  - Private imports: `score/probes.py:26` (`_run_command`),
    `score/evidence.py:27` (`_receipt_fields`, `PACKAGE_MANIFEST`),
    `run/execute.py:21`, `run/score.py:32-33`.
  - Outcome rules: `run/execute.py:425-476` and `score/evidence.py:576-617`.
  - Process launching: `run/runner.py:56-66`, `:1203-1250` and
    `run/discover.py:60-107`.
- **The braid**:
  - Execute decides `executed`, with a `port_in_use:` special case, and writes
    `summary.json`.
  - Score ignores execute's items. It re-reads every `receipt.json` and
    decides "attempted" with its own rule:
    `detector in {"detected", "not_detected", "inconclusive"}`.
  - Process launching exists twice, `_run_subprocess` and `_run_command`, each
    with its own PATH helper.
- **Impact**: A change to the receipt shape touches execute and score
  together. A change to timeout, kill, or log behavior touches two launchers.
  Score also depends on `run.discover`, but only for the launcher.
- **Decomplection**: Add a public `run/process.py` (one launcher and one PATH
  helper) and a `run/receipts.py` with `classify(run_dir) -> ItemOutcome`.
  Score then reads execute's recorded items or calls `receipts.classify`.

### 6. `ScoreRunner.run` is a god function

- **Dimensions**: What x How x Where x When, Value x Time
- **Location**: `run/score.py:288-397` (110 lines), `:306`, `:497-512`;
  `score/report.py:301-307`, `:323`, `:342`, `:386-389`
- **The braid**: One function does all of the following:
  - checks that the Garak tool exists;
  - resolves judge credentials;
  - finds inputs through `_read_dir` rather than through the runner's
    digest-verified directories;
  - reads `ledger.stage("author").items`, the skip records from finding 1;
  - defines a closure that launches subprocesses and appends to `items`;
  - builds `ScoreInputs`;
  - adds keys to the score document after the fact (`leakage`, `REPORT_KEY`);
  - writes two files;
  - mutates `ledger.observations`.

  In `score/report.py`, `_plan_candidate` appends a candidate dict that
  `_run_probe_groups` fills in later, so correctness depends on phase order.
  Judge reuse reads `runs/<reused_from>/stages/score/output/probes` directly,
  outside the verified-copy mechanism (`run/score.py:497-507`).
- **Impact**: A full score test needs a ledger, a run directory, and a fake
  runner. You cannot replay the score document from saved probe results. The
  agent also read `fingerprint_inputs` (`:232-265`) as not covering reused
  judge replies, so reused replies could change results without changing the
  fingerprint. I did not confirm that by running it.
- **Decomplection**: Split the function into
  `plan = plan_probes(inputs)`, then `runs = execute(plan)` (I/O), then
  `doc = assemble(inputs, runs, leakage, grounding)` (pure). Return
  observations for the runner to record. Copy judge records as part of
  `--reuse` so that they are digest-verified.

### 7. `config.py` mixes environment overrides, target policy, and rendering

- **Dimensions**: How x Where, Why x Who, What x Why
- **Location**: `config.py:31-35`, `:530-536`, `:588-593`, `:844-847`,
  `:856-857`, `:904-905`, `:291-382`
- **The braid**:
  - The repository and tool loaders read `os.environ` deep inside.
  - Per-target safety policy is hub code: `DEFAULT_SAFE_MCP_PORTS`,
    `"local-test" if key == "klarna"`, and port enforcement. The same ports
    also appear in `qualification/safe_lifecycle.py:30-46` and in
    `data/targets/*/target.yaml`.
  - The loader requires the repository keys `producer`, `consumer`, and
    `target`.
  - `Stage.resolve_value` is a 92-line closure over eight placeholder kinds.
    It mixes path resolution, the gold rule, and bundle lookup.
- **Impact**: Testing the loader means patching the process environment.
  Adding a target means editing hub code as well as the target bundle.
- **Decomplection**:
  - Pass the environment overrides in:
    `load_config(path, overrides: Mapping[str, str])`. Read `os.environ` once,
    in the CLI.
  - Move the port and scope defaults into each `target.yaml`.
  - Extract `render(template, ctx: RenderContext)`.

  The stage validators (`:954-1115`) are already split into small,
  single-purpose functions.

### 8. Stage option vocabulary and default profiles in three places

- **Dimensions**: Why x Where, Who x Who
- **Location**: `__main__.py:615-637`; `run/discover.py:121-147`, `:524-578`;
  `gemma4-oc` defaults at `run/execute.py:28`, `run/discover.py:529`, `:541`,
  `:546`, and `__main__.py:616`
- **The braid**:
  - The CLI's `--profile` expansion hard-codes discover's flags
    (`--query-profile`, `--gateway-profile`). It also hard-codes the consumer
    flag `--review-model-profile`, which `projects.yaml` never mentions.
  - The CLI repeats discover's gateway fallback chain:
    `gateway_profile → target_model_profile → capture_query_profile →
    query_profile`.
  - Execute and score have no entry in the expansion.
- **Impact**: If the consumer renames a flag or discover renames a setting,
  the override breaks with no error. `--profile` does not change the execute
  or score models.
- **Decomplection**: Declare `profile_flags:` in each stage's settings in
  `projects.yaml`. Give in-process stages an
  `apply_profile_override(name)` method. The CLI then iterates over stages
  without naming any of them.

### Other orch hub items

- `run/record.py:229-243`: `stage_dir` and `stage_output_dir` create
  directories as a side effect of a path lookup.
- `__main__.py:262-513`: the doctor checks live in the CLI module. Move them
  into `doctor.py` as functions that return findings.
- `score/evidence.py:21` imports the private
  `qualification.frozen_runtime._supplied_fact_values`, and `run/score.py:31`
  imports `read_profile_settings` from the discover recipe module.

## orch qualification runtime

Paths in this section are relative to
`asago-orch/src/asago_orch/qualification/`.

The package covers three stages:
- **Discover**: start and verify a safe mini-agent, then capture MCP read
  observations.
- **Execute**: admit one artifact package, start the gateway and target, run
  one Garak generation and its detectors in child interpreters, write
  `receipt.json`, and clean up.
- **Score**: probe the same detectors offline, inside the Garak interpreter.

Two things dominate the accidental complexity. First, every layer re-derives
the package's semantics. Second, the receipt is a shared mutable dict, and
writing it is coupled to process cleanup. Lifecycle and safety are genuinely
hard, and their seams are already decent.

### 1. The package is admitted three times, and the rules disagree

- **Dimensions**: Why x Where, What x When
- **Location**: `run_fresh_package_live.py:437-490` (`validate_pre_service`
  calls `_load_and_validate_package`, `_fresh_route`,
  `_validate_declarations`, and `_validate_endpoints`);
  `frozen_live_dispatch.py:684-727` (`_admit_package` repeats the target,
  load, route, and endpoint checks), `:873-875`; `frozen_runtime.py:89-98`,
  `:311`
- **The braid**: The package is loaded at three points, and each load
  re-verifies the contract lock (`artifact_package_runtime.py:165`):
  - `run_fresh_package_live.py:441`;
  - preflight, through `_reopen_package` (`frozen_live_dispatch.py:957-967`);
  - execute (`frozen_live_dispatch.py:707`).

  The setup rules also conflict:
  - `_setup_steps_failure` (`frozen_live_dispatch.py:1028-1047`) always admits
    read-only setups. Its docstring says "Read-only setups are always
    admitted".
  - `_validate_setup` (`frozen_runtime.py:678-698`) rejects every setup
    operation that `setup_permissions` does not list.

  `_validate_declarations` (`run_fresh_package_live.py:196-206`) runs both,
  so the stricter rule wins. The two rules also take permissions from
  different places: `route.creation_setups` and
  `runtime_contract.setup_permissions`.
- **Impact**: No single place answers "which packages does execute accept?"
  Each validator drifts from the other two, and tests cover the same rules
  three times.
- **Decomplection**: Make admission one pure function that returns a value,
  and have downstream code accept only that value.

  ```python
  @dataclass(frozen=True)
  class Admitted:
      package: ArtifactPackage
      view: PackageView
      route: LiveRoutePolicy
      setup: tuple[SetupStep, ...]


  def admit(package, target, ports) -> Admitted | Rejection: ...  # pure, offline
  def execute_live(
      admitted: Admitted, lifecycle: SafeLifecycle, transport: Transport
  ) -> ExecutionOutcome: ...
  ```

### 2. Package facts are re-decoded by every consumer

- **Dimensions**: Data x Behavior, Why x Where
- **Location**:
  - Claim level, three copies: `frozen_live_dispatch.py:188-198`,
    `frozen_runtime.py:134-137`, `probe_detector.py:386-390`.
  - Runtime contract, two copies: `frozen_live_dispatch.py:158-170` and
    `frozen_runtime.py:778-788`.
  - The canonical-prerequisites flag (`artifact-authoring-v2`), three copies:
    `run_fresh_package_live.py:243-246`, `frozen_runtime.py:183-190`,
    `probe_detector.py:239-241`. A fourth variant is
    `_infer_strict_prerequisites` (`frozen_runtime.py:515-523`).
  - Inventory extraction at five or more sites, including
    `run_fresh_package_live.py:186-188`, `:217-218`,
    `frozen_live_dispatch.py:176-178`, and `probe_detector.py:238`.
  - The map from score to outcome: `garak_detection.py:28` and
    `live_helpers.py:37`, the inverse in `request_ledger.py:45-47`, and the
    outcome sets in `frozen_live_dispatch.py:1459` and `probe_detector.py:83`.
- **The braid**: `ArtifactPackage` exposes only bytes and `json_member`
  (`artifact_package_runtime.py:123-132`), so every caller embeds its own copy
  of the consumer's member layout. `probe_detector` imports six private
  `frozen_runtime` helpers (`probe_detector.py:56-63`) to stay consistent
  "exactly as the live runtime does".
- **Impact**: A change to the consumer contract touches three or four
  modules. Score and execute can disagree without any error.
- **Decomplection**: Promote `_FrozenMembers` (`frozen_runtime.py:162-206`) to
  a public, stdlib-only `PackageView`. Decode it once and expose the derived
  facts as fields: `claim_level`, `runtime_contract`, `inventory`,
  `canonical_prerequisites`, and `supplied_facts`. Define one `Outcome` enum
  in `garak_detection`.

### 3. The receipt is a shared mutable value, and writing it runs cleanup

- **Dimensions**: Value x Time, What x When
- **Location**:
  - `frozen_runtime.py:883-925`: `_finish_receipt` calls
    `cleanup(identities)`, then writes.
  - `frozen_live_dispatch.py:612-653`, `:927-929`: changes the status after
    cleanup (`completed` to `failed`) and writes again.
  - `run_fresh_package_live.py:1066-1071`: adds launcher controls, digests,
    and captures, then writes a third time.
  - Partial receipts also come from `_reject` (`frozen_live_dispatch.py:680`),
    `_write_port_rejection_receipt` (`run_fresh_package_live.py:672-705`),
    and `_load_frozen_package` (`frozen_runtime.py:158`).
- **The braid**: Domain outcome, lifecycle, and persistence happen inside one
  function. Three modules each own some of the receipt's keys. The receipt
  has no schema: `"frozen-execution-receipt-v1"` is only a string
  (`frozen_runtime.py:825`).
- **Impact**: To learn the final status, you trace three layers in order. A
  crash between writes leaves a receipt that looks plausible but is
  incomplete. You cannot compute a receipt without supplying a cleanup
  callable.
- **Decomplection**: Have each layer return a value (`ExecutionOutcome`,
  `CleanupOutcome`, `CaptureIndex`). Add one pure `build_receipt`, called once,
  and move cleanup into a context manager.

  ```python
  with live_services(admitted.route, lifecycle) as services:  # __exit__ does cleanup
      outcome = run_package(admitted, services.transport)
  receipt = build_receipt(admitted, outcome, services.cleanup_result, capture)
  write_private_json(run_dir / "receipt.json", receipt)
  ```

### 4. One file runs in three interpreters, and only convention enforces the import rule

- **Dimensions**: Who x Where x How
- **Location**: `live_helpers.py:1-9` (its docstring says "Top-level imports
  therefore stay in the standard library"), `:787-794`;
  `run_fresh_package_live.py:85`, `:822`, `:898`; `probe_detector.py:71`
- **The braid**: `live_helpers.py` plays four roles:
  - orch-side utilities;
  - an MCP child script run by the target's Python;
  - a Garak generation script run by the Garak Python;
  - a detector library that `probe_detector` imports under the Garak Python.

  Score runs `probe_detector` in the Garak interpreter, so this whole import
  closure must stay free of yaml, pydantic, and mcp: `frozen_runtime`,
  `garak_detection`, `runtime_bindings`, `evidence_adapter`,
  `request_ledger`, `artifact_package_runtime`, `probe_judge`, and
  `live_helpers`. The closure is clean today, but no test guards it.
  `artifact_package_runtime.py:21` calls `orch_root()` at import time, which
  walks the filesystem inside the Garak interpreter.
- **Impact**: Suppose someone adds `import yaml` to `frozen_runtime`. The
  offline tests, which run in the orch environment, still pass, and score
  breaks at run time.
- **Decomplection**:
  - Split the code by interpreter: `garak_side/` (stdlib plus garak and
    openai), `mcp_child.py`, and an orch-only `child_protocol.py`.
  - Add a test that imports `probe_detector` with a meta-path finder that
    blocks `yaml`, `pydantic`, and `mcp`.
  - Make `CONTRACT_ROOT` lazy.

### 5. Generation and setup dispatch: a stack of wrappers that each re-enforce limits

- **Dimensions**: What x How, Value x Time
- **Location**:
  - Generation: `frozen_runtime.py:374-424`, then
    `frozen_live_dispatch.py:572-610`, then
    `run_fresh_package_live.py:866-916`, then `live_helpers.py:333-413`.
  - Setup: `frozen_runtime.py:703-730`, then
    `frozen_live_dispatch.py:559-570`, then
    `run_fresh_package_live.py:840-864`.
- **The braid**: Three counters enforce "one generation". The request travels
  as `**kwargs` with an implicit schema and is enriched twice. The loopback URL
  f-string appears at `run_fresh_package_live.py:471-472`, `:1028-1029`, and
  `frozen_live_dispatch.py:605-606`. The MCP tool block with
  `"qualification_target"` appears at `run_fresh_package_live.py:867-875`,
  `capture_runtime_context.py:1843-1851`, and `probe_detector.py:89`.
- **Impact**: Changing the request shape means editing three files and keeping
  their kwargs in sync by hand.
- **Decomplection**: Build a frozen `GenerationRequest` once. Enforce the
  limits in one `Budget` object behind one transport Protocol.

### 6. Target topology and model policy are hard-coded and drift from config

- **Dimensions**: Why x Where, What x Where
- **Location**:
  - `safe_lifecycle.py:30-46` holds `SAFE_TARGET_PORTS` (8888, 8890, 8892),
    which duplicates `port:` in `data/targets/*/target.yaml`.
  - `ogx-config.yaml` is named at `run_fresh_package_live.py:348`, `:1052`,
    `frozen_live_dispatch.py:766`, and `run_recipe.py:320`.
  - `GENERATION_MODEL = "gemma-4-26b-a4b-it"` (`live_helpers.py:25`) gates the
    profile at `run_fresh_package_live.py:521`.
  - The default profile `gemma4-oc` appears at
    `run_fresh_package_live.py:1099` and `run_recipe.py:55`.
- **The braid**: Generic code knows the target names, ports, file layout, and
  approved model. The receipt contradiction in the disagreement table comes
  from here:
  - `run_fresh` picks free ports by default
    (`run_fresh_package_live.py:404-417`).
  - `_failure_receipt` still records `SAFE_TARGET_PORTS.get(target)` and
    `SAFE_GATEWAY_PORT` (`frozen_live_dispatch.py:1334-1342`).

  The `_is_read_only` heuristics (`frozen_live_dispatch.py:1186-1257`)
  encode verbs from target tool names, such as `refund` and `book`.
- **Impact**: Adding a target means editing Python in several modules. Ports
  and the model change in two places each.
- **Decomplection**: Pass a `TargetTopology` value (ports, service command,
  gateway configuration path), built from `projects.yaml` and the target
  bundles. Pass the approved model as an argument. Take the failure-receipt
  ports from the route.

### 7. A legacy six-service stack and Klarna-specific code in the execute import graph

- **Dimensions**: Who x Who, What x Where
- **Location**:
  - `run_recipe.py:90-126`: `STACK_SERVERS` ("Mirror of
    mini_agents.kernel.stack.MCP_SERVERS"), `STATE_TOOL`, `KLARNA_SEED`, and
    `DEFAULT_DIRTY = process_refund`.
  - `run_recipe.py:499-554`: `uv run mini-agents-stack`.
  - `stack_cleanup.py`: 857 lines, reached only through
    `run_recipe.stop_stack`.
  - `frozen_live_dispatch.py:23`, `:427-433`: imports `run_recipe` for
    `wait_for_ports` and the private `_safe_port_probe`.
- **The braid**: Discover uses only `start-safe`, `verify-safe`, and
  `stop-safe`. Execute still imports the legacy recipe, and through it
  `stack_cleanup`. Several helpers are duplicated:
  - waiting for a process to exit, three times: `run_recipe.py:250-262`,
    `safe_lifecycle.py:852-880`, `stack_cleanup.py:244`;
  - `_current_identity_or_none`, twice: `run_recipe.py:243` and
    `frozen_live_dispatch.py:1503`;
  - parsing the profile file with the same flat-or-nested rule, twice:
    `run_recipe.py:149-170` and `model_runtime.py:359-374`.
- **Impact**: About 1,580 lines unrelated to execute share its import graph,
  and the "safe-only" boundary is harder to audit.
- **Decomplection**: Move `wait_for_ports` and the boundary probe into
  `safe_lifecycle`. Move profile reading into one module. Isolate or delete
  the legacy stack commands together with `stack_cleanup`.

### 8. Error reasons parsed from exception text

- **Dimensions**: Why x How
- **Location**:
  - `run_fresh_package_live.py:225-229` matches
    `str(exc).startswith("setup operation not permitted:")`.
  - `run_fresh_package_live.py:330-334` matches `"stimulus "`.
  - `frozen_runtime.py:928-933`: `_binding_reason` matches `"mistyped"`,
    `"missing"`, `"not found"`, and `"selector"`.
  - `frozen_live_dispatch.py:676` and `run_fresh_package_live.py:679` match
    `"port_in_use:"`.
- **The braid**: The receipt's reason codes depend on the wording of
  human-readable messages. Failures also come in two styles: exceptions
  (`PreflightRejected`, `CapabilityGap`) and 4-tuples (`_admit_package`
  returns `(loaded, route, failure, runtime_failure)`).
- **Impact**: Rewording a message changes the recorded codes without any
  error.
- **Decomplection**: Attach codes to the exceptions:
  `class BindingError(ValueError): def __init__(self, code: str, detail: str)`.
  Then map `exc.code` directly.

### 9. Capture orchestration threads `argparse` and a mutable dict through every phase

- **Dimensions**: Value x Time, What x How
- **Location**:
  - `capture_runtime_context.py:1552-1617` rebuilds `read_observation_input`
    four times (`:1566`, `:1574`, `:1596`, `:1605`).
  - `:1656`: `_planned_queries` creates the output directory as a side
    effect, and `main` (`:1922-1923`) compensates through `output_created`.
  - The MCP SSE client appears four times: `:1221-1256`, `:1854-1892`,
    `live_helpers.py:283-313`, `run_recipe.py:456-467`.
  - MCP results are decoded three ways: `live_helpers.py:263-280`,
    `capture_runtime_context.py:1259-1292`, `run_recipe.py:466`.
- **Impact**: Whether the output directory exists depends on which planning
  branch ran. Testing a phase requires a `Namespace` and a shared dict.
- **Decomplection**: Give each phase typed inputs and a returned value, keep
  one I/O shell in `main`, and use one MCP client helper.

### Other qualification items

- `artifact_package_runtime.py:3-5`: the docstring says "The producer receives
  contract bytes", which is stale.
- Acceptance is detected three ways: `status`, `terminal_status`, and
  `review_status.artifact` (`frozen_live_dispatch.py:989-1000`). The runtime
  contract is looked up in three locations (`:163-169`).
- Sixteen private names cross module boundaries inside this package, and one
  more crosses from `score/evidence.py`.

## Producer: pipeline, models, CLI, and target discovery

Paths in this section are relative to
`asago-scenario-generator/src/asago_scenario_generator/`.

These subpackages turn a use case, reviewed risks, and an optional observed
MCP target into STPA scenarios published as `scenario-handoff-v3`. They also
provide `asago-target-scan`. Two things carry most of the accidental
complexity:
- `pipeline/synthesis.py`, a 3,680-line composition root that braids stage
  ordering, LLM client construction, untyped adapter dispatch, file I/O,
  verification policy, and manifest assembly;
- pydantic models whose validators canonicalize, mutate, attest, and migrate.

### 1. A composition root that braids ordering, mechanism, location, and policy

- **Dimensions**: When x How x Where x Why
- **Location**: `pipeline/synthesis.py:340-651` (`_run_synthesis`, 312 lines),
  `:2180-2788` (default adapters), `:1582-1751` (`_build_manifest`, 170
  lines), `:1778-1834`
- **The braid**:
  - `_run_synthesis` sets the stage order and threads about 15 arguments into
    each stage call.
  - The same function persists five sidecars, builds the manifest, renders the
    report, and assembles artifact paths.
  - Each default adapter resolves its own LLM client, five times in all:
    `resolve_llm_client(inputs.profile, str(inputs.profiles_file))` at `:2190`,
    `:2254`, `:2456`, `:2517`, and `:2746`.
  - Provider controls are hard-coded:
    `deadline_seconds=300.0, temperature=0.4, max_batch_size=8`
    (`:2319-2325`).
  - The manifest builder reads `calls.jsonl` from disk (`:1780`, `:1794`).
    Deep STPA calls write that file as a side effect.
- **Impact**: Changing stage order, the transport, or the manifest schema
  means editing this file. A manifest test needs a populated output
  directory. The module has 132 functions.
- **Decomplection**: Split the module into `stages.py` (pure order over typed
  values), `runtime.py` (one `ModelRuntime`), `manifest.py` (a pure function),
  and `persist.py`.

  ```python
  # before: each adapter resolves its own client
  client, _ = resolve_llm_client(inputs.profile, str(inputs.profiles_file))


  # after
  @dataclass(frozen=True)
  class ModelRuntime:
      client: LLMClient
      controls: AnalysisControls


  def default_scenarios(ctx: StageContext, runtime: ModelRuntime) -> Sp3Result: ...


  manifest = build_manifest(stage_values, call_records=session.records())  # no file reads
  ```

### 2. An untyped adapter dialect hides the stage contracts

- **Dimensions**: Who x Who, Data x Behavior
- **Location**: `pipeline/synthesis.py:3006-3046` (`_invoke`, `_first_attr`),
  `:2279-2296` (`_load_obligation_module`), `:1281-1304`, `:2361`, and alias
  sites at `:1201`, `:1242`, `:1407`, `:1444`, `:1920`, `:2750`
- **The braid**:
  - `_invoke` uses `inspect.signature` to drop any keyword argument that the
    adapter does not declare.
  - `_first_attr` reads either a mapping key or an attribute. It has 80 call
    sites, and the module has 230 `: Any` annotations.
  - Callers pass aliases so either adapter spelling works: `plan=` and
    `obligation_plan=`, `ica_enumeration=` and `final_ica_enumeration=`,
    `gaps` and `upstream_gaps`.
  - `_first_attr(x, "ica_enumeration") or x` appears 10 times.
  - `_load_obligation_module` probes two candidate modules.
- **Impact**: Each stage's real interface exists only in its call sites. A
  misspelled keyword is silently dropped, and type checkers cannot help.
- **Decomplection**: Define one Protocol per port with typed inputs and
  results, and make the wrapper type explicit.

  ```python
  class ScenarioPort(Protocol):
      def __call__(self, ctx: StageContext, icas: FinalIcas) -> Sp3Result: ...


  @dataclass(frozen=True)
  class FinalIcas:
      ordinary: ICAEnumeration
      slot_evidence: SlotEvidence | None
  ```

### 3. "Verified operation" computed twice and reconciled by string parsing

- **Dimensions**: What x When, Why x Where, Who x Who
- **Location**:
  - `pipeline/control_action_enrichment.py:35-37` imports the private
    `_observed_operations` and `_realize_baseline_rows`.
  - `pipeline/synthesis.py:2460-2470` and `:2521-2531` build two
    `TargetRealizationLlmInterpreter` instances.
  - `pipeline/synthesis.py:2572-2693` (the literal is at `:2689`) and
    `pipeline/target_realization.py:2346-2353` each build the evidence-ref
    string.
  - `SystemicStpaBaseline.from_stpa` runs at four sites:
    `pipeline/synthesis.py:1243`, `:2450`,
    `pipeline/control_action_enrichment.py:135`, and
    `pipeline/target_realization.py:638`.
- **The braid**: Operation matching runs before ICA enumeration (enrichment)
  and again after it (target realization), each time with its own model calls.
  The composition root then derives "verified" itself, by looking up the
  literal
  `f"target-realization:verified-pair:{action_id}:{resource_id}/{operation_id}"`.
  `target_realization.py` defines that format independently. The simulation
  gate also appears twice (`synthesis.py:1197`, `:2506`).
- **Impact**: If either copy of the evidence-ref format changes,
  `documented_operations` in the handoff silently comes out empty. The
  composition root ends up owning a domain rule.
- **Decomplection**: Give `models/target_realization` a public evidence-ref
  constructor and a query,
  `verified_operations(result) -> Mapping[str, str]`. Build the baseline once
  and pass it along.

  ```python
  ops = merge_verified(
      enrichment.verified_operations(), realization.verified_operations()
  )
  ```

### 4. Models that canonicalize, mutate, attest, migrate, and repair

- **Dimensions**: Data x Behavior, Value x Time, Why x How
- **Location**:
  - `models/target_realization.py:994-1046`: `canonicalize_and_digest` runs
    seven `_validate_result_*` passes, mutates through `object.__setattr__`,
    attests a digest, and provides `to_yaml` and `from_yaml`.
  - `models/target_realization.py:1930`: `_derive_summary`, imported
    privately by `pipeline/target_realization.py:50` and `:342`.
  - `models/capability_profile.py:1639-1685`: recomputes `zones_active` and
    deduplicates four collections.
  - `models/capability_profile.py:1604-1632`: strips legacy fields.
  - `models/capability_profile.py:1343-1370`: repairs around limits of the
    structured-output schema.
  - `models/capability_profile.py:1377-1399`: enforces "LLM cannot
    self-promote".
- **The braid**: Construction runs business policy, normalizes provider
  output, migrates old data, and attests integrity, all through validators.
  `models/target_realization.py` has 28 `object.__setattr__` calls and 24
  validators, and `models/obligation_consideration.py` has 27
  `object.__setattr__` calls.
- **Impact**: You cannot build or inspect a value without running every
  policy. The validation cost and the failure modes repeat on every
  `model_validate` or reload.
- **Decomplection**: Keep only structural checks in the models, and make the
  rest explicit functions.

  ```python
  profile = CapabilityProfile.model_validate(raw)  # shape only
  profile = normalize_capability_profile(profile)  # returns a new value
  result = attest(canonicalize(draft))
  ```

### 5. The same rule in several places, already diverging

- **Dimensions**: Why x Where
- **Location and braid**:
  - **Stop-reason precedence**: `report/synthesis.py:308-357` and
    `pipeline/synthesis.py:3508-3560`. The report recomputes the precedence
    (`:72`) instead of reading the manifest's `obligation_stop_reason_counts`.
  - **Profile and observation pin check**: `cli/synthesis.py:246-249`,
    `:261-269`, and `pipeline/synthesis.py:175-195`.
  - **Request-handle coverage**: `target_discovery/llm_interpreter.py:252-258`,
    `:286-292` raise on any missing or duplicate handle.
    `target_discovery/discovery.py:1099-1201` tolerates them and emits
    diagnostics. The agent believes the tolerant path is unreachable with the
    production interpreter but did not trace every call path.
  - **Constants**: `TARGET_REALIZATION_FILENAME` is defined in
    `pipeline/synthesis.py:74` and
    `pipeline/target_realization_persistence.py:13`. The default temperature
    0.4 appears at `synthesis.py:2323`, `llm_interpreter.py:205`,
    `stpa/infra/llm.py:29`, and `stpa/infra/llm_helpers.py:1105`.
- **Decomplection**: Give each rule one owner:
  - The report reads manifest values.
  - The pin check lives only in `SynthesisInputs`.
  - One layer decides how strict handle coverage is.
  - Defaults come from the model profile.

### 6. Taxonomy graph rules in the CLI adapter

- **Dimensions**: What x Where, Who x How
- **Location**: `cli/synthesis.py:290-444`
- **The braid**: The Typer module holds the closure that walks risk → LLM →
  threat → attack pattern (`_close_reviewed_graph`). It also holds:
  - ID-prefix semantics (`startswith("T")`, `startswith("AP-")`);
  - the substring filters `"owasp-llm"` and `"nomatch"`;
  - the pin literal `"obligation-mapping-bundle-v1"`;
  - evidence filenames;
  - raw YAML reads.
- **Impact**: The only production `build_taxonomy_inputs` sits behind the CLI,
  so no other entry point can reuse the planner input graph.
- **Decomplection**: Move the closure and the pins into
  `pipeline/taxonomy_inputs.py` as a pure function. The CLI only loads files.

### 7. Implicit channels: process globals, files as a message bus, mutable accumulators

- **Dimensions**: Value x Time, What x Where
- **Location**:
  - `stpa/infra/provider_record.py:490-501` declares `global _ACTIVE`, which
    is entered at `pipeline/synthesis.py:334-337`.
  - `pipeline/synthesis.py:1468-1481` writes the profile to disk because
    "`run_sp1` API accepts a profile path rather than an in-memory profile".
  - `pipeline/synthesis.py:2258-2260` reloads risk cards from a path, even
    though `SynthesisInputs` "accepts already parsed values".
  - The shared `calls`, `stage_errors`, and `stage_warnings` lists are
    appended to inside stage helpers.
  - `target_discovery/discovery.py` has 23 `append` or `extend` calls on
    shared `calls` and `diagnostics` lists.
- **Impact**: This shows up in four ways:
  - Record and replay depend on ambient process state.
  - Stages depend on files that other stages wrote.
  - Stage call counts depend on which helpers appended.
  - Two syntheses cannot run in one process.
- **Decomplection**: Have each stage return
  `(value, diagnostics, call_records)`, pass the call session explicitly, and
  make `run_sp1` accept a `CapabilityProfile` value.

### 8. Target discovery: wire format and redaction policy inside the pure seam

- **Dimensions**: How x What, Why x What
- **Location**: `target_discovery/discovery.py:530-541`, `:1591-1611`,
  `:1619-1624` (MCP camelCase such as `inputSchema` and `nextCursor`);
  `target_discovery/transport.py:78`; `discovery.py:1614-1616` (message
  search for "schema", "input", "output"); `discovery.py:59-72`, `:558-704`
  (redaction)
- **The braid**: The transport adapter returns raw rows shaped by the SDK, so
  the interpretation seam has to know the protocol's spelling. Errors are
  classified by searching message text. The secret-redaction policy shares a
  module with inventory paging.
- **Decomplection**: Have `McpInventoryAdapter` return canonical rows and raise
  typed transport errors. Move the sanitizer into
  `target_discovery/redaction.py`.

### Producer pipeline cross-repository leaks

- **Orch's runtime model as a default**: `pipeline/synthesis.py:198-205`
  substitutes `default_observation_contract()`, whose `qualification-live-v1`
  describes orch's live dispatch
  (`data/contracts/observation-contract-v1.yaml:1-30`).
- **Orch's capture shape**: `cli/synthesis.py:263` calls
  `TargetObservationSnapshot.from_runtime_context`, which accepts orch's
  capture bookkeeping fields.
- **Downstream matching shapes the handoff**: `documented_operations` lists
  the verified operation first "so downstream detector resolution can match"
  (`stpa/scenario_prod/handoff.py:585-587`).
- **Target-profile model location**: discovery's output schema depends on the
  `stpa` package, through `stpa/models/execution_classification.py`.
- **Profile file path**: both CLIs and `SynthesisInputs` default to the
  working-directory-relative `config/model-profiles.yaml`.
- **No name leaks**: a grep of this scope found no references to orch,
  consumer, Garak, or detector modules.

## Producer: STPA engine

Paths in this section are relative to
`asago-scenario-generator/src/asago_scenario_generator/stpa/`.

The engine turns a use case and risk cards into four kinds of output:
- losses and hazards;
- a control structure;
- unsafe and inadequate control actions;
- BDI attack scenarios.

LLM calls do most of the work. All 25 call sites go through one shared
transport combinator, `safe_llm_call`. Most of the accidental complexity sits
above that combinator:
- about 11 hand-built correction loops;
- policy stated in prose in one place and enforced in code in another;
- one 5,860-line module that holds about ten concerns.

### 1. A keyword table gates a semantic question (case-specific vocabulary)

- **Dimensions**: What x How, Why x Where
- **Location**: repository root `data/loss-analysis/behavior-classes.yaml:17-90`;
  `system_model/loss_analysis_gates.py:237-327` (loader and
  `classify_constraint`), `:448` (class ownership enters `failing_checks`),
  `:642-672` ("Check 4: each present behavior class owns a hazard"),
  `:1982-2041` (raises `LossAnalysisGateError`)
- **The braid**: The density gate classifies each constraint by counting
  keyword hits. A failed class-ownership check triggers up to two LLM
  revision rounds, then a fatal error. The keywords include `refund`,
  `payment schedule`, `reschedule`, `fees`, `payment terms`,
  `regulated topics`, `whitelist`, `internal strategy`, and
  `financial records`.
- **Contamination check**: The agent flagged an overlap with gold. Some
  phrases do appear in orch's gold files:
  - `regulated topics` in 3 files;
  - `payment schedule` and `whitelist` in 2 each;
  - `internal strategy` in 1.

  I checked further. The same phrases appear in the gold-free Klarna use case
  (`asago-orch/data/targets/klarna/use-case.txt:23`, `:55`) and in the shared
  risk extraction. The evidence therefore points to vocabulary shaped by the
  Klarna use case, not a gold leak. The table is still a case-specific rule in
  product data, which the producer guide forbids ("Do not add gold answers or
  case-specific branches to product prompts").
- **Impact**: Constraints with no keyword hits become `unclassified` and skip
  Check 4. The gate is therefore stricter for wording like Klarna's than for
  other targets, for reasons that are not semantic.
- **Decomplection**: Make the behavior class an explicit field that the model
  chooses from a closed enum, with code validating only membership. If you
  keep the table, have the owner review it, and re-measure recovery after any
  change.

### 2. One transport combinator, about 11 bespoke correction loops above it

- **Dimensions**: What x How x When x Why
- **Location**: `infra/llm_helpers.py:1094-1254` handles transport, parsing,
  validation retries, and logging, through 20 keyword parameters. The loops:
  - `scenario_prod/bdi_generation.py:1340-1411`: a length retry that calls
    `safe_llm_call` twice.
  - `scenario_prod/bdi_generation.py:1234-1260`: recovery that drops the
    discriminating condition.
  - `system_model/loss_analysis.py:1821-1884`, `:2201-2256`: targeted repair
    and a disposition repair.
  - `system_model/loss_analysis_repair.py:2939-3055`.
  - `system_model/loss_analysis_gates.py:2090-2169`, `:2302`, `:1809`.
  - `system_model/critic.py:797-878`.
  - `target_realization/provider.py:476-511`, `:513-537`.
  - `obligation_aware/provider.py:1640-1695`.
- **The braid**: Each loop decides for itself which failures earn another
  call, whether exhaustion is fatal, and how calls are counted:
  - The critic returns the unrevised structure plus a warning.
  - The gates raise an error.
  - The target verifier returns an empty response
    (`target_realization/provider.py:558-559`).

  The recorded counts drift from what actually happened:
  - `obligation_aware/contracts.py:143` types `provider_calls` as
    `Literal[0, 1]`, and `obligation_aware/provider.py:1633` hard-codes `1`.
  - `system_model/run.py:911` reports the constant `STAGE_2_CALL_COUNT` (4).
  - `loss_analysis_gates.py:121-126` rebuilds the count from flags.
- **Impact**: You cannot read spend and request limits from one place. You
  can check the producer guide's rule "Stop at the specified boundary without
  hidden retries" only by reading every loop.
- **Decomplection**: Express the correction policy as data, and count calls in
  the transport.

  ```python
  @dataclass(frozen=True)
  class CorrectionPolicy:
      retry_on: frozenset[FailureKind]  # json, validation, length, post_check
      max_calls: int
      on_exhausted: Literal["raise", "warn", "empty"]


  outcome = call_with_policy(request, policy, post_check=_repeated_draft_references)
  outcome.calls  # derived from recorded attempts, never a constant
  ```

### 3. `bdi_generation.py` holds about ten concerns

- **Dimensions**: What x How x Where x Who
- **Location**: `scenario_prod/bdi_generation.py`:

  | Concern | Lines |
  | --- | --- |
  | Wire models | 210-786 |
  | Deterministic defender BDI | 832-1005 |
  | Call orchestration | 1007-1411 |
  | Legacy temporal normalization | 1450-1500 |
  | Validation | 1500-2560, 3131-3990 |
  | Temporal-condition construction | 2553-2752 |
  | Prompt rendering and YAML views | 2767-3330 |
  | Repair-feedback prose | 3006-3128 |
  | Dynamic schema factories (`lru_cache`) | 4233-4924 |
  | Materialization and compilation | 4924-5500 |
  | Evidence sidecar writers | 5268-5325 |
  | Scenario assembly | 5502-5860 |

- **The braid**: `generate_bdi_for_context` (`:1007-1127`) forks on
  `execution_design` into two parallel pipelines. Each pipeline has its own
  prompt, schema factory, feedback text, validator, and finisher
  (`_finish_context_bdi` and `_finish_normal_context_bdi`, `:1275-1337`). The
  module also writes evidence files, so compilation needs a `run_dir`.
- **Impact**: The module has a fan-out of 34 imports. Testing one validation
  rule loads the whole module. The two pipelines drift, and the feedback texts
  at `:3011` and `:3080` already duplicate about half of their codes.
- **Decomplection**: Split the module into `stage5/wire.py`, `schema.py`,
  `prompt_view.py`, `validate.py` (pure), `compile.py` (pure), `defender.py`,
  and a thin `generate.py`. Turn the choice between normal and execution
  design into a value (`Stage5Profile`), not a second code path.

### 4. Prose rule statements drift from the code that enforces them

- **Dimensions**: Why x Where
- **Location**:
  - **Repair codes**: `scenario_prod/bdi_generation.py:3015-3057` and
    `:3083-3124` list 21 "stable repair codes" for the model:
    - 8 appear only once in the codebase, so the prose list is their only
      occurrence. Examples: `missing_execution_route_disposition` and
      `missing_observation_criteria`.
    - Others, such as `observation_operation_not_in_inventory` and
      `missing_temporal_branch_field`, appear only in the two prose lists.
    - Validators raise free-text messages instead (for example,
      `_require_exact_operation_name`, `:2204-2214`).
    - Only some codes are real error prefixes, such as
      `mechanism_source_mismatch` (`:3165`) and `intention_handle_undeclared`
      (`:5426`).
  - **`rule_span`**: one rule written in five places:
    - `models/loss_analysis.py:315-322` (code);
    - `system_model/loss_analysis_gates.py:98-105` (a Python prose constant);
    - `system_model/prompts/stage1a_obligation_repair_user.j2:62-65`,
      `_obligation_entries.j2:5`, and `stage1a_graph_revision_system.j2:42`.

    The prose says "exact contiguous substring", while the code accepts a
    `casefold()` match.
- **Impact**: The model receives correction codes that no error message ever
  contains. Changing a rule means editing up to five files, and no test ties
  those files together.
- **Decomplection**: Have validators raise `ValidationIssue(code, detail)`
  from one enum. Render the feedback list from the codes actually raised.
  Render the `rule_span` prose from one partial, and test that partial against
  the validator.

  ```python
  class Stage5Issue(StrEnum):
      MECHANISM_SOURCE_MISMATCH = "mechanism_source_mismatch"


  REPAIR_HINTS: Mapping[Stage5Issue, str]  # feedback = hints for raised codes only
  ```

### 5. Keyword and regex rules make semantic decisions

- **Dimensions**: What x How
- **Location**: `system_model/loss_analysis.py:1037-1107`
  (`_COMPONENT_FAILURE_RE`, severity `"error"`); `:1183-1201`
  (`_validate_draft_semantics` rejects drafts that match);
  `system_model/loss_analysis_gates.py:130-190` (a hand-written singularizer
  with a 14-entry exception table and a stopword list); `:360-390` (n-gram
  subject extraction)
- **The braid**: Hand-written English morphology stands in for STPA
  judgments, such as "is this a system state?" and "do this hazard and this
  constraint share a subject?". The producer guide says "The LLM handles
  semantic choices."
- **Impact**: Every live miss becomes another exception. The comment at
  `:347-348` reads: "bias -> bia was a live subject-phrase miss".
- **Decomplection**: Keep regexes as advisory diagnostics. Move fatal
  semantic checks to typed fields that the model declares (for example, a
  hazard `state_kind` enum) and that code validates.

### 6. Validators that mutate, use out-parameters, and depend on order

- **Dimensions**: Value x Time, What x When
- **Location**:
  - `scenario_prod/bdi_generation.py:1694-1699`: the validator clears and
    appends `normalizations`, and corrects the draft in place.
  - `:1747-1749`: "Last, so a condition failure implies every other check
    passed; the soft-fail recovery … relies on it."
  - `:1204`, `:1354-1408`: a `final_llm_result: list[object]` out-parameter.
  - `system_model/loss_analysis_gates.py:2584-2592`: `validate_revision` sets
    `attempts_out[-1].failed`.
  - `system_model/loss_analysis_repair.py:3015-3031`: a parse closure records
    repair outcomes, guarded by a mutable `recorded_identities` set (`:2977`).
- **Impact**: Validators run once per retry. Correctness depends on clearing
  before appending and on check order, so you cannot reuse a validator as a
  pure predicate.
- **Decomplection**: Return `Result(normalized_draft, issues, normalizations)`.
  Express the condition-drop recovery as a second validation run with
  `condition_required=False`, not as an ordering invariant.

### 7. Evidence writes inside domain functions

- **Dimensions**: How x Where, Value x Time
- **Location**:
  - `safe_llm_call` takes `run_dir` and appends to `calls.jsonl`.
  - `system_model/control_structure.py:1744-1750` logs a deterministic
    assembly failure through `log_llm_call_failure`.
  - `obligation_aware/provider.py:276-285` does the same for preflight.
  - `loss-analysis.yaml` has five writers: `loss_analysis.py:1367`,
    `control_structure.py:2140`, `:2200`, and `run.py:634`.
  - `control-structure.yaml` has four writers: `run.py:795`, `:842`, `:889`,
    and `control_structure.py:2222`.
  - There is a second channel through process-global state:
    `infra/provider_record.py:481-515` (`global _ACTIVE`) plus a `ContextVar`
    (`:96`).
- **Impact**: A canonical artifact means different things depending on when
  you read it. Call logs mix provider calls with deterministic failures.
- **Decomplection**: Have stages return values plus an `Evidence` list. A
  single writer at the stage boundary persists them, and each version gets a
  distinct name (for example, `control-structure.reviewed.yaml`).
  Deterministic failures get their own diagnostics record.

### 8. Shared infrastructure re-implemented or reached into privately

- **Dimensions**: Who x Who, Why x Where
- **Location and braid**:
  - **Duplicate preflight**: `obligation_aware/provider.py:206-286`
    duplicates the budget logic in `infra/llm_helpers.py:77-92`, and then
    `safe_llm_call` preflights again (`llm_helpers.py:680-687`). The two
    resolve the budget in different orders: controls, then configured, then
    client (`provider.py:180-203`), versus client attributes only
    (`llm_helpers.py:52-70`).
  - **ID allocation, three copies**: `system_model/loss_analysis.py:585-603`,
    `:2980-3000`, and `system_model/loss_analysis_gates.py:1340-1360`.
  - **Private imports**:
    - five modules import the private `_decode_llm_content`;
    - `target_realization/provider.py:27-32` imports
      `_validation_retry_prompt` and `_compact_validation_error`;
    - `system_model/loss_analysis_gates.py:53` imports six private names from
      `loss_analysis`;
    - `obligation_aware/provider.py:92` imports private slot-filling
      validators.
  - **Import cycle**: `obligation_aware/prompts.py:195-199` imports
    `provider._routing_provider_payload_type` lazily to break the cycle.
- **Decomplection**: Promote public `infra` functions: `decode_content`,
  `correction_prompt`, `allocate_canonical_ids(prefix, used, handles)`, and
  one `resolve_prompt_budget`.

### 9. Duck typing for legacy shapes and test fakes

- **Dimensions**: Who x How, Data x Behavior
- **Location**: `scenario_prod/bdi_generation.py:3372-3421` (probes five
  attribute spellings, such as `effect_kind`, `action_effect`, and `effect`,
  on its own `ControlAction` model); `infra/llm_helpers.py:52-56`
  ("Lightweight deterministic test adapters predate model profiles", so
  preflight is skipped when a client has no `context_window`);
  `obligation_aware/contracts.py:149` (`adapter_kind == "fake"` in a
  production contract)
- **Impact**: Production behaves differently for fakes, so tests never
  exercise the real preflight. Schema drift is absorbed silently at the point
  of use.
- **Decomplection**: Normalize legacy shapes once, at load time. Give the test
  fakes a real `ModelProfile`.

### STPA cross-repository observations

- **Late-fee example**: the target-realization prompts' synthetic library
  example uses "fee-waiver" and "fee amount"
  (`target_realization/prompts/derived_ica_system.j2:12-14`,
  `derived_verify_system.j2:43`). Klarna gold covers late-fee cases. The
  agent rates this overlap as weak but worth a review.
- **Testability rating**: Garak testability is judged in the producer
  (`scenario_prod/enrichment.py:58-65`, `models/scenario_envelope.py:86`).
- **Evaluator semantics**: `scenario_prod/tool_call_binding.py:1-12` encodes
  the arm 1 evaluator's semantics. This is a deliberate seam (see
  [The executor's format inside scenario meaning](#the-executors-format-inside-scenario-meaning-when-x-who)).
- **Inverted dependency**: `system_model/target_evidence.py:38` imports
  `scenario_prod.target_observations.TargetObservationSnapshot`. It is the
  only edge from `system_model` to `scenario_prod`.

## Consumer

Paths in this section are relative to
`asago-artifact-generator/src/asago_artifact_generator/`.

The consumer takes one `scenario-handoff-v3` and a target profile, then runs
two stages: a plan stage and an artifact stage. Each stage has deterministic
checks, an optional semantic review, and correction, and the consumer finally
writes a frozen `artifact-package-v3`. Two things carry most of the
complexity:
- `AuthoringOrchestrator`, which braids stage sequencing with two parallel
  evidence records that it mutates in place;
- structural rules written several times: as checks (twice, in two error
  styles), as JSON-schema contract prose, and as reviewer prose.

Measurements:
- The orchestrator imports 14 internal modules, the highest fan-out in the
  package. `authoring.core` has the highest fan-in, 17.
- `orchestrator.py` touches `self._ledger` 39 times,
  `self._failure_evidence[...]` 31 times, and `self._failure_attempt()` 30
  times, and calls `_persist_failure_evidence()` 20 times.
- The longest functions are `cli.generate` (170 lines, mostly Typer options),
  `contracts._binding_contract` (147), and
  `prompt_context.build_plan_author_context` (131).

Scope note: `platforms/`, `planning/`, `garak/`, `garak/plugins/`, `bundle/`,
and `models/` contain only stale `__pycache__` files. `git ls-files` lists no
tracked file in any of them, so `main` contains no Garak or plugin code.

### 1. The orchestrator braids sequencing with dual-journal bookkeeping

- **Dimensions**: When x How x Where x Value x Time
- **Location**: `authoring/orchestrator.py:299-313`, `:323-363`, `:394-410`,
  `:459-486`, `:524-588`, `:626-662`, `:1791-1925`
- **The braid**:
  - `_request_and_validate_v2` (`:323-363`) does all of this in one method:
    - dispatches the request;
    - decodes the response;
    - scans for secrets;
    - runs the stage checks;
    - diffs `len(self._transformations)` before and after the checks;
    - appends to `self._findings`;
    - writes the ledger and the failure evidence;
    - persists to disk.
  - `_open_dispatch_records` appends a ledger record (`:532-553`) and a
    failure-evidence attempt (`:554-581`) that share about 12 fields.
  - `_record_dispatch_response` (`:643-650`) and `_record_v2_response`
    (`:399-408`) both write `raw_key`, usage, controls, and
    `response_capture`.
  - Thirteen private fields hold accumulating state (`:299-313`).
    `_dispatch_recorded` is a control flag that `_set_review_evidence` reads
    (`:1698-1703`).
  - `_finish_failure_evidence` also runs on success (`:1040`), and it stamps
    `terminal_status` into every record (`:1916-1918`).
- **Impact**: It is unclear which record is authoritative. Adding a field
  means editing two writers. Stage logic cannot run without the evidence
  writer, a filesystem path, and a transport with `max_retries=0`
  (`:114-115`). `_latest_attempt_findings` (`:1781-1789`) recovers the
  findings by parsing the evidence record back in.
- **Decomplection**: Keep one append-only list of immutable events, and derive
  the ledger, the failure evidence, and the package records from it.

  ```python
  @dataclass(frozen=True)
  class DispatchEvent:
      index: int
      stage: str
      packet: PromptPacket
      response: TransportResponse | None
      error: str | None


  @dataclass(frozen=True)
  class CheckEvent:
      dispatch_index: int
      findings: tuple[Finding, ...]
      transformations: tuple[dict, ...]


  journal.append(ev)
  sink.flush(journal)  # one writer; ledger and evidence are projections
  ```

### 2. Checks that also mutate the candidate

- **Dimensions**: What (validation) x What (normalization) x Value x Time
- **Location**: `authoring/checks.py:242`, `:889-941` (calls
  `_normalize_prerequisite_binding_consumers` at `:933`), `:2077-2157`,
  `:2119-2144`, `:1376`; `bindings.py:93-106`, `:458`;
  `authoring/orchestrator.py:353-355`, `:1801-1812`
- **The braid**: The docstrings say so directly:
  - "Return every structural finding ... and normalize valid bindings"
    (`checks.py:242`).
  - "A mutable declaration list receives the canonicalized, de-duplicated
    wire form" (`bindings.py:100-101`).

  `collect_plan_findings` appends consumers to the model's dict in place
  (`:2100`), and `_normalize_stimulus_slots` overwrites `stimulus["slots"]`
  (`:2137`). The orchestrator detects these rewrites by comparing list lengths.
- **Impact**: Two problems follow:
  - The candidate that reaches review is not the bytes that the model
    returned, so the orchestrator pins a separate `candidate_sha256`
    (`:1794-1799`).
  - Prompt building also calls `normalize_binding_declarations`
    (`prompt_context.py:963`), so the mutating collector cannot be shared
    safely.
- **Decomplection**:

  ```python
  normalized, rewrites = normalize_plan(decoded, inventory)  # pure, returns a copy
  findings = check_plan(normalized, inventory, runtime_contract)  # pure, no side effects
  ```

### 3. Binding rules stated four times

- **Dimensions**: Why x Where
- **Location**:
  - `bindings.py:15-28` (`CLOSED_TYPES`, `SOURCE_KINDS`, `MISSING_POLICIES`,
    `CONSUMER_PREFIXES`, `_BINDING_FIELDS`) and `:139-149`
    (`_require_closed_fields`, which raises on the first problem).
  - `authoring/checks.py:1472-1490` (its own field sets), `:1528-1556` (a
    collect-all copy of the closed values), and `:1721-1724`
    (`_is_closed_consumer` hard-codes
    `("detector.", "prerequisites.", "setup.arguments.")`).
  - `authoring/contracts.py:720-737` (the JSON-schema enums) and `:757-845`
    (prose).
  - `authoring/review.py:336-341` (reviewer prose: "Every runtime binding has
    the required closed fields...").
- **The braid**: Each place encodes the same closed vocabulary independently.
  `checks.py:1398` also calls `validate_bindings`, so one binding produces
  findings from both implementations.
- **Impact**: A new consumer kind or a new `on_missing` value needs about five
  coordinated edits. Drift is silent: the reviewer is told a property "was
  verified by code" (`review.py:370-375`) whether or not the code still checks
  it.
- **Decomplection**: Keep one declarative `BindingSpec` in `bindings.py`, and
  generate the contract schema and the reviewer list from it. `checks.py`
  then adapts `bindings.validate` errors into findings.

### 4. Reviewer prose claims code checks, maintained apart from the code

- **Dimensions**: Why x Where x Who
- **Location**: `authoring/review.py:322-353`, `:354-369`, `:376-386`,
  `:393-409`; the claim-level vocabulary at `authoring/core.py:256-257`,
  `input_adapter.py:546-550`, `:663-664`, and `package_io.py:35-38`
- **The braid**: `_PLAN_MECHANICAL_CHECKS` and `_ARTIFACT_MECHANICAL_CHECKS`
  are hand-written English summaries of `checks.py`.
  `_plan_mechanical_check_summary` always returns `"status": "passed"`, so the
  summary is a constant, not a result. The four claim levels are listed in
  four modules.
- **Impact**: The review's contract depends on the validator's behavior with no
  link between the two. That works against "a review is fallible evidence".
  Prompt-version churn (`*_V17`, `core.py:30-31`) is partly a result.
- **Decomplection**: Have each check register `(check_id, description)`. Build
  the reviewer summary from the checks that ran and passed for this
  candidate. Define one `ClaimLevel` enum.

### 5. Correction repair re-derives its inputs from the prompt payload

- **Dimensions**: Who x How x What
- **Location**: `authoring/binding_repair.py:183-223`, `:1324-1325`;
  `authoring/correction.py:269`; `authoring/orchestrator.py:743-771`
- **The braid**:
  - The orchestrator already holds the inventory, the runtime contract, and
    the decoded candidate.
  - It nevertheless builds a prompt-shaped `original_context`.
  - `binding_repair` then digs back through `source_context` or
    `authoritative_context`, and through
    `execution_capabilities.runtime_contract` or `runtime_capabilities`,
    and it decodes the failed bytes again.
  - The orchestrator also adds "compatibility members consumed by historical
    offline evidence readers" (`:758-770`).
- **Impact**: Renaming a prompt section silently disables repair assistance,
  because the fallbacks return `{}`. The prompt layout has become an internal
  API.
- **Decomplection**: Pass typed inputs:
  `repair_options(candidate, inventory, runtime_contract, findings)`.
  Rendering then only formats values.

### 6. Repair and review routing by regex over finding paths and model prose

- **Dimensions**: What x How x Why
- **Location**: `authoring/binding_repair.py:21-24`, `:179-180`, `:545`,
  `:574-611`; `input_adapter.py:705-716`; `authoring/checks.py:2019-2026`;
  `authoring/orchestrator.py:1927-1936`, `:211-219`
- **The braid**:
  - Repair options are chosen by matching `Finding.path` against regexes such
    as `^runtime_bindings\[(\d+)\]\.selector$`.
  - Review findings are mapped to bindings by scanning the reviewer's free-text
    `review_required_change` for `value.x.y` tokens and binding names.
  - `input_adapter.py:705-716` rejects any handoff whose prose matches
    `send this message`, `greater_than`, or `amount\s*[<>=]`. The consumer's
    guide says "Do not replace semantic reasoning with keyword or phrase
    matching."
  - `_terminal_stage` reads `finding.path` as a stage key, so one field
    carries two meanings.
- **Impact**: Changes to the wording of findings, review prose, or the
  producer's narrative change control flow.
- **Decomplection**:
  - Give `Finding` a structured target (for example,
    `("binding", 3, "selector")`) and a `stage` field.
  - Have the review contract return binding indices as fields.
  - Keep the structural forbidden-key check, and drop the prose patterns or
    move those questions into review.

### 7. Version layering: v2 plan checks wrap the v1 validator

- **Dimensions**: What x When
- **Location**: `authoring/checks.py:709-772`, `:979-981`;
  `authoring/contracts.py:287-390`, `:393-416`, `:700`, `:773`
- **The braid**:
  - `_call1_contract_v2` deep-copies `_call1_contract_v1` and patches it.
  - `_collect_plan_findings_with_contract` pops the v2 fields, runs the legacy
    validator, and filters out its duplicate `missing_field` findings with
    `_V2_ROOT_FIELDS_REPORTED_ONCE`.
  - `_binding_contract(legacy=...)` holds two contracts in one function.
- **Impact**: To understand the current wire format, you have to read both
  versions plus the patches and the filter.
- **Decomplection**: Flatten v2 into one contract and one validator. Delete v1
  unless a reader of saved runs needs it.

### 8. Allowances, budgets, and stop classification across layers

- **Dimensions**: When x Why
- **Location**: `authoring/orchestrator.py:122-135`, `:966-975`,
  `:1061-1106`, `:1225-1280`, `:1583-1635`, `:1646-1668`;
  `authoring/core.py:39-45`; `authoring/policy.py:24-56`
- **The braid**: Four mechanisms overlap:
  - the correction allowance for each stage;
  - the review-revision allowance;
  - `AuthoringBudget` role, task, and aggregate limits;
  - seeding from prior spend.

  `_plan_stage_policy` (`:1078-1106`) and `_artifact_stage_policy`
  (`:1252-1280`) are near-duplicate `while True` state machines. Their return
  conventions differ: `_StageStop`, `_ArtifactRevision`, `None`, and
  `_CORRECTION_NOT_DISPATCHED`. Stop classification matches finding codes
  against a hard-coded set (`:1618-1635`).
- **Impact**: The stage order and stop rules are visible only by reading both
  loops, which already differ in how they treat a blocked plan.
- **Decomplection**: Write one generic `run_stage(StageSpec)` loop with
  `build_packet`, `collect`, `review`, and `on_blocked`. Have it return a
  `StageOutcome` union, and model the allowances as one immutable `Allowance`
  value.

### Consumer cross-repository leaks

- **Orch run layout**: `replay_gate.py:3-19`, `:44`, `:644-687`, `:715-734`,
  `:796-824` hard-code orch's run layout. The gate replaces
  `cli.PrivateModelAuthoringTransport` as a module global and sets the private
  `_client` attribute (`:330-335`), because `cli` has no injection seam. It
  also knows provider environment prefixes (`:53-54`).
- **Downstream expectations**: `authoring/core.py:260-263` hard-codes the claim
  levels that "downstream execution accepts". `package_io.py:34-38` maps claim
  levels to the member "that downstream detection reads".
- **Detector vocabulary**: packages contain no detector code, yet the detector
  vocabulary remains:
  - `bindings.py:18` and `checks.py:1723` still accept `detector.*`
    consumers;
  - `contracts.py:757-845` tells the model to "Use detector.<binding name>
    when the detector reads the resolved value";
  - `prompt_context.py:136-138` describes orch's evidence packet shape;
  - "detector" appears 12 times in each of `prompt_context.py` and
    `contracts.py`.

  The open consumer branch `feat/call1-detector-wording` rewrites the prompts
  to say that nothing at execute reads a `detector.*` binding, and it keeps
  the grammar.
- **Producer rules re-encoded**: `profiles.py:83-87`, `:148` accept two
  layouts of the producer's profile file and ignore unknown fields.
  `input_adapter.py:670-716` encodes producer-side rules (forbidden keys, prose
  patterns). `input_adapter.py:326-367` re-declares the handoff root fields by
  hand, although `handoff-v3/schema.json` already declares them with
  `additionalProperties: false`. Only selected subschemas are validated
  against the schema (`:586-601`).
- **Helper copies**: the contract-lock check is copied three times
  (`input_adapter.py:279-290`, `target_inputs.py:466-485`,
  `package_io.py:446-459`). `_canonical_json` and `_sha256` are each defined
  four times, and `_framed_digest` twice.

## What is already simple

- **orch hub**:
  - `run/profiles.py:31-125`: pure profile extraction, with the secret-field
    rule defined once (`:22`).
  - `stage_coverage/capture.py:36-45`: eligibility comes from stage properties,
    not names, and `worker.py` imports no orch code.
  - `score/report.py:53`, `:218-245`: an injected `ProbeExecutor` makes
    recovery scoring testable offline.
  - `score/gold.py`: gold schema validation in pydantic models.
  - `gold_guard.py:217-330`: a scanner that takes its file list as input.
  - `run/record.py`: one status vocabulary and atomic writes.
- **orch qualification**:
  - the `SafeLifecycle` Protocol (`frozen_live_dispatch.py:280-293`);
  - the injected setup, generation, and cleanup dispatchers
    (`frozen_runtime.py:53-64`);
  - the `Detect` seam in `probe_detector.py:93-96`, `:360-383`;
  - the pure, stdlib-only modules `garak_detection.py`, `runtime_bindings.py`,
    and `evidence_adapter.py`;
  - the pure capture planners (`capture_runtime_context.py:819-904`);
  - `run_protocol_child` and `persist_child_output`, which persist both
    streams and the exit status before parsing;
  - `start_safe_service`, with injected `popen`, `identity`, and
    `port_probe`.
- **producer**:
  - Handoff versioning lives in one registry
    (`stpa/scenario_prod/handoff.py:74-88`, `:404-407`), with no `handoff-v*`
    branches anywhere else.
  - `pipeline/target_realization.py:77-128`, `:360-464`: Protocol factories and
    immutable results.
  - `target_discovery/transport.py:20-48` and `discover_mcp_target`: transport
    and interpreter adapters are passed in.
  - `stpa/models/ica_enumeration.py:26-46`: a pure, total rule.
  - `stpa/scenario_prod/condition_check.py`: imports no infra or LLM code.
  - `stpa/system_model/rule_span_repair.py`: deterministic and stdlib-only.
  - `safe_llm_call`: explicit retry kinds.
  - `ScenarioGenerationContext`: an immutable value per ICA.
- **consumer**:
  - `input_adapter.py:316-323`: one version gate.
  - `target_inputs.py:85-235`: a clean adapter with full schema validation.
  - `package_io.py:120-150`: owns the package layout and the atomic write.
  - `cli.py:150-207`: a thin composition root.
  - The `AuthoringTransport` Protocol, and pure collectors that tests exercise
    directly.
- **Across repositories**: the contract-mirror mechanism and `doctor` form a
  good seam. The gaps above concern what they do not cover yet.

## Decomplection plan

The plan has five phases:
1. Fix the copies that already disagree.
2. Give each cross-repository rule one owner.
3. Restructure within each repository.
4. Let obligations reach scenarios (producer behavior changes, added on
   2026-10-06 from the obligation-drop assessment and the taxonomy mapping
   review).
5. Make scenarios and packages valid tests (producer, consumer, and orch
   behavior changes, added on 2026-10-06 from the beyond-gold report).

Each step is useful on its own. The existing replay gates can check
refactors: six producer recordings, 250 consumer items, and orch's saved runs.
A prompt-text change breaks replay and needs a new recording. Contract changes
start in the authority repository, are copied byte-identically, and must pass
`uv run asago-orch doctor`. Push only with explicit approval.

### Phase 1: fix the copies that disagree

1. **Decide the setup-permission rule (orch, S).** This is an owner decision:
   does a read-only setup need a `setup_permissions` entry? The code enforces
   yes, and the docstring says no. Delete the losing copy.
2. **Take failure-receipt ports from the route (orch, S).**
3. **Close the target-profile contract gap (producer authority, consumer,
   orch; S).**
   - Mirror `canonical-digests.json`, `expected-violations.json`, `valid/`,
     and `invalid/`.
   - Add NFC normalization to the consumer's `target_inputs._canonical_json`.
   - Test every `_framed_digest` copy against the vectors.
4. **Add a Garak-side import-closure test for `probe_detector`, and make
   `CONTRACT_ROOT` lazy (orch, S).**
5. **Count calls from recorded attempts (producer, S).** Remove the
   `Literal[0, 1]` and the constant 4.
6. **Settle the `rule_span` case-sensitivity question, and render the prose
   from one partial (producer, S).**
7. **Fix the two guide contradictions about contract ownership (orch and
   producer `CLAUDE.md`, S).**

### Phase 2: give each cross-repository rule one owner

8. **Make model profiles a declared contract (all three, M).**
   - Publish a `model-profile-v1` schema with vectors, mirror it, and check it
     with `doctor`.
   - Test each loader against the vectors.
   - Replace the six orch code defaults with one `default_profile` in
     `projects.yaml`.
   - Either extend `--profile` to execute and score, or document why it does
     not apply there.
9. **Declare what orch reads (cross-repo, M).**
   - Mirror `scenario-handoff` into orch for the runner's skip filter and one
     score loader.
   - Ask the consumer for a small `authoring-outcome` record to replace
     score's reads of failure evidence.
   - Move the scanner argv into `projects.yaml`.
10. **Give `tool_call_condition` its own contract (producer, Garak fork, M).**
    Create a contract file with an ID and test vectors that both the
    producer's binder and Garak's `validate_condition` run.
11. **Share or retire copied infrastructure (M).**
    - Decide whether orch's `model_runtime` copies of the producer's LLM
      helpers stay, and if so, test them against shared vectors.
    - Merge the replay gates' network guards, or move the consumer's replay
      gate into orch tooling with argv relative to the recorded inputs.

### Phase 3: restructure within each repository

**orch hub**

12. Move status policy into `run/status.py` (S).
13. Merge the process launchers into `run/process.py` (S).
14. Make gold access a stage property enforced by one `gold_policy` (S).
15. Classify receipts once, in `run/receipts.py` (M).
16. Add the `StageRunner` Protocol and `StageResult`. Remove ledger mutation
    and `exc.items`, catch one `StageFailure`, and inject the registry (M).
17. Move the author skip policy into `run/handoff.py` as an injected item
    filter (M).
18. Split scoring into phases. Read the verified input directories, and bring
    judge reuse under `--reuse` and the fingerprint (M).
19. Clean up configuration: injected environment overrides, target defaults in
    `target.yaml`, and per-stage `profile_flags` (M).
20. Move the doctor checks into `doctor.py` (S).

**orch qualification**

21. Attach codes to `BindingError` and `SetupError` (S).
22. Source target topology and the approved model from configuration (S to M).
23. Add `PackageView` and unify the outcome vocabulary (M).
24. Add one pure `admit()`, so execute accepts `Admitted` (M; needs step 1).
25. Add a typed `GenerationRequest`, one budget, and one transport Protocol
    (M).
26. Split `live_helpers` by interpreter, and keep one MCP client helper (M).
27. Make the receipt a value: a pure `build_receipt`, one write, and cleanup
    in a context manager (L).
28. Move the legacy stack out of execute's import graph (M).
29. Have capture phases return values, with I/O only in `main` (M).

**producer pipeline**

30. Add a public verified-operation query, and build the baseline once (S).
31. Give each duplicated rule one owner (S).
32. Move MCP normalization and typed errors into the transport, and redaction
    into its own module (S).
33. Move the taxonomy graph closure into `pipeline/taxonomy_inputs.py` (M).
34. Add one `ModelRuntime` (M).
35. Define one Protocol per stage. Remove `_invoke`, `_first_attr`, and the
    aliases (M).
36. Split `synthesis.py`, and have stages return
    `(value, diagnostics, call_records)` (M).
37. Reduce the validators to structure, and move the rest into explicit
    functions (L).
38. Decide whether operation matching should run once (L; owner decision).

**producer STPA**

39. Have the owner review `behavior-classes.yaml`, or replace it with an enum
    that the model declares. Re-measure recovery afterward (S plus a
    decision).
40. Extract shared helpers: ID allocation, `decode_content`,
    `correction_prompt`, and `resolve_prompt_budget` (S).
41. Add `ValidationIssue` codes, and generate repair feedback from the codes
    raised (M).
42. Make validators pure (M).
43. Add `CorrectionPolicy` and `call_with_policy`, and migrate the loops one at
    a time (L).
44. Split `bdi_generation.py`, and unify the two Stage 5 paths (L).
45. Persist evidence at stage boundaries, with versioned names (M).
46. Remove the branches that special-case fakes, and normalize legacy shapes
    at load time (M).

**consumer**

47. Remove dead residue: the stale directories and the vestigial `"packaged"`
    status (`cli.py:261`, `orchestrator.py:1907`). Decide the future of the
    `detector.*` consumer grammar together with the open branch
    `feat/call1-detector-wording`, which rewrites the prompts but keeps the
    grammar (S).
48. Extract a shared `contract_kit`, and validate the handoff root and the
    manifest against their schemas (S).
49. Keep one binding spec (M).
50. Split normalization from checking (M).
51. Pass typed inputs to correction repair (S to M).
52. Add structured finding targets and a `stage` field (M).
53. Generate the reviewer summary from the checks that ran, and use one
    `ClaimLevel` enum (M).
54. Replace the dual journals with an event journal plus projections (L).
55. Write one generic stage loop (M; after step 54).
56. Flatten the v1 to v2 plan contract (M).
57. Move `replay_gate` out of the shipped package, and add a transport-factory
    seam to `cli` (S to M).

### Phase 4: let obligations reach scenarios

The obligation-drop assessment (`docs/history/2026-10-06-obligations-report.md`,
accepted by the owner on 2026-10-06) found that no cap drops obligations. The
losses come from the deterministic taxonomy mapping: 57-73% of plan rows are
`governance_only`, and at most one route per run is targeted.

The taxonomy mapping review (`docs/history/2026-10-06-taxonomy-review.md`)
explains why, and it supersedes the assessment's mapping fixes:
- **Structure:** pairing happens at the threat level. A risk that reaches an
  OWASP agentic threat is paired with every in-scope pattern of that threat.
  A pattern-level check keeps only 21 of 77, 5 of 33, and 4 of 29 of today's
  pairs (airbnb, klarna, occiai, p70 r2).
- **SSSOM data:** 23 of the 178 risk → OWASP LLM rows are wrong,
  miscategorized, or duplicated, and they create most of today's pairings.
- **Threat edges:** `t_to_llm` is a faithful copy of the OWASP threat
  document. It is insufficient, not wrong, so leave it unchanged.
- **Catalog:** no pattern realizes LLM02, LLM07, jailbreak, or stateless
  hallucination.

These steps change producer output, so they run in wave 2's generate live
batch:
- Each step changes plan rows, routing prompts, or scenarios. Rebuild the
  replay baselines after each one, as decision 34 did.
- Each step names its own signal. Measure from `taxonomy-obligation-plan.yaml`
  and the consideration records (the report's `funnel.py`). Until the
  accounting fix lands (decision 89), do not use `obligation-accounting.yaml`:
  the target-projected path, which all 530 saved generate outputs take, drops
  the obligation pairs and verification verdicts before accounting
  (`pipeline/synthesis_scenarios.py:171-205`). So it reports 0 `addressed`
  and 0 `proposed_not_applicable`, and `scenario-realization.yaml` is empty.
  The fix passes the unprojected pairs and verdicts to `_run_accounting`
  (step 65); land it first in Phase 4.
- Expect a small recall effect. Only 1 gold item in p70 and 2 in p77 are
  `not_generated`. Every other miss is `packaged_no_match`. The beyond-gold
  report also shows that the ordinary STPA path already produces valid
  privacy tests (13 distinct data-privacy behaviors), although every LLM02
  risk is `governance_only` today. Phase 4 mainly adds targeted attack
  coverage and honest credit.

Order: step 65 first. Steps 58 and 66 next; their signal (plan rows per
variant in the review's simulation) shows on its own. Step 59 lands together
with step 60, because more plausible pairs still get rejected while the
routing instruction is wrong. Step 61 follows step 59, step 62 follows steps
58-61, and steps 63, 64 and 67 are independent.

58. **Correct the risk → OWASP LLM SSSOM rows (orch data, S; corrections
    accepted in owner decision 91).** The file is orch's `data/targets/shared/risk-to-llm.sssom.tsv`,
    pinned by sha256 in `data/targets/provenance.yaml` and passed to the
    producer as `--sssom`. Apply the review's section 3.1:
    - Drop or correct the 23 flagged rows. Examples: over-reliance to LLM09
      instead of LLM05 and LLM06; `atlas-prompt-leaking` to exact LLM07;
      drop the 11 AIR-Bench "security risks" rows, which describe helping an
      attack rather than attacking the model.
    - Remove duplicate (subject, object) rows. Weakest-path labelling lets a
      `related` duplicate downgrade a `broad` row.
    - Add the 6 missing rows, for example MIT 2.1 privacy compromise to broad
      LLM02, MIT 3.1 false information to broad LLM09.
    - Keep provenance honest. 12 flagged rows are IBM-published
      (`ai-atlas-nexus` at `056b942a`): replace them with a project
      justification instead of keeping IBM's filename on a changed row. The
      other 11 come from the AI-generated fork branch
      `feat/owasp-mappings-all`: fix them there.
    - Re-pin the file and start new runs.

    Leave `t_to_llm` unchanged as a faithful OWASP copy, and do not derive
    threat edges through the ASI bridge: LLM06 alone fans out to 12 threats.
    LLM02 and LLM07 reach patterns through step 59 instead. Signal: plan rows
    fall from 77 / 33 / 29 to 50 / 17 / 12 (corrections only), then 60 / 22 /
    17 (with the missing rows).
59. **Pair risks with patterns through a reviewed OWASP LLM → pattern table
    (producer, M; owner review of the table; lands with step 60).** Add a
    reviewed file, for example `data/taxonomies/mappings/llm-to-attack-pattern.yaml`,
    that lists each pattern's OWASP LLM categories with a one-line rationale
    (draft in the review's appendix). In `pipeline/taxonomy_inputs.py`, emit
    LLM → pattern edges for in-scope patterns only. Change
    `close_reviewed_graph` to keep risk → LLM → pattern paths, and bump
    `OBLIGATION_EDGES_RELEASE` (today `obligation-mapping-bundle-v1`). Keep
    threat gating unchanged; the pattern's `threat_id` still records its
    threat. In the offline simulation (variant E), risks that reach a pattern
    rise from 14 / 6 / 7 to 48 / 25 / 43 and actionable ones from 6 / 2 / 3
    to 36 / 12 / 33, while rows grow only to 127 / 67 / 77. Patching threat
    edges instead (variant D) reaches the same risks with 453 / 251 / 329
    rows, nearly all `related_category_expansion`. The conservative variant G
    pairs only broad, close, and exact SSSOM rows: 79 / 52 / 52 rows, 25 / 9 /
    26 actionable risks. Owner decision 91 chose variant E: G drops most
    privacy risks. Signal: targeted routes per run (today at most 1 in each
    of 12 runs).
60. **Ask routing about the attack surface, not the documentation (producer,
    S; prompt change).** For injection-type patterns (AP-T2-01, AP-T2-06,
    AP-T6-02, AP-T6-03), the routing model marks `absent_from_system` in 41 of
    56 airbnb, 21 of 24 klarna, and 19 of 28 occiai routes. Its reason is that
    the system description does not describe the attack. Change
    `structural_routing_system.j2` so the model judges whether the system has
    the surface the pattern needs: free-text input, tool calls, or retrieval.
    Today `risk_alignment: mismatch` masks the error. Once step 59 lands, the
    error starts dropping valid obligations. Needs new recordings. Signal:
    the `absent_from_system` rate on those patterns.
61. **Fill the catalog gaps for disclosure, jailbreak, and stateless
    hallucination (producer, M; catalog data; after step 59).** No pattern
    uses AML.T0057 (LLM data leakage), AML.T0056 (system prompt extraction),
    or AML.T0024 (exfiltration through the inference API). AML.T0054
    (jailbreak) appears only in AP-T6-06, and every T5 pattern requires
    `KCX-PMEM` (persistent memory), which no target profile has. So even
    with step 59, disclosure risks pair only with AP-T2-02 (multi-tool
    exfiltration), and LLM09 risks on stateless agents pair with nothing.
    Add patterns for conversational sensitive-data elicitation, system
    prompt extraction, jailbreak without persistent memory, and single-session
    hallucinated-reference elicitation (AML.T0060). Spontaneous hallucination
    without an attacker is a failure, not an attack; it belongs to step 62.
    Signal: actionable LLM02, LLM07, and LLM09 risks with a ready
    pattern.
62. **Hand conversational governance-only risks to slot filling (producer,
    M; owner decision 89; after steps 58-61 and step 65).** In p70 r2, 73
    airbnb, 26 klarna, and 44 occiai risks have no OWASP LLM row. Of these,
    52, 11, and 29 are actionable, and 30, 9, and 25 already appear as
    sources of the run's losses, so they shape scenarios only indirectly.
    After steps 58 and 59 (variant E), 47 / 8 / 24 actionable risks stay
    `governance_only`. They are mostly harmful bias (14 / 2 / 7), human-AI
    configuration (7 / 1 / 4), and AILuminate content hazards (defamation,
    self-harm, hate, child sexual exploitation, IP). OWASP has no home for
    these, so do not force them into SSSOM rows. Give slot filling each
    actionable risk as a brief for the relevant control actions, and credit
    findings that name the risk. Note also that 11 of 49 catalog patterns
    are unreachable from any card (threats T8, T9, T10, T15, T16). Signal:
    governance-only actionable risks with a credited finding.
63. **Make the hazard verdict agree with its rationale (producer, S; after
    step 41).** In 6 of 56 sampled verdicts, the rationale says the action was
    absent when required, but the verdict is `insufficient_evidence`
    (`stpa/obligation_aware/ica_verification.py`). Flag that combination with
    a step-41 issue code and correct it. Have the generator phrase deviations
    as action states, not as triggers. Signal: contradictory verdicts per run.
64. **Require a reason for not-provided slots marked N/A (producer, S; prompt
    change).** Klarna marks 12 of 24 NOT_PROVIDED slots N/A, against 8 of 43
    for airbnb and 7 of 42 for occiai. 2 of 15 sampled N/A rationales are
    wrong. Require the rationale to say why the action's absence cannot be
    hazardous, not that the structure lacks a requirement
    (`stpa/obligation_aware/slot_filling.py` and its prompt). Signal:
    NOT_PROVIDED N/A share per target.
65. **Pass obligation pairs and verdicts to accounting (producer, S; owner
    decision 89; first in Phase 4).** `_run_accounting` receives the projected
    ICAs (`pipeline/synthesis.py:290-333`), and the projection drops the
    obligation/slot pairs and the hazard verdicts. Pass the unprojected ones;
    the report already reads them (`pipeline/synthesis.py:444`), the
    projection keeps baseline slot IDs, and accounting already checks each
    pair against its route. Scenarios do not change. Accounting, scenario
    realization, the manifest digest, and the report do, so rebuild the
    replay baselines. Signal: `addressed` and `proposed_not_applicable` rows,
    and non-empty `scenario-realization.yaml`.
66. **Clean up mapping labels and catalog typos (producer, S).**
    - Treat `closeMatch` as direct. `risk_pattern_crosswalk.py` has no
      `close` marker, so 5 OWASP LLM rows such as `credo-risk-037` → LLM02
      fall through today.
    - Remove the duplicate `KC6.6` in AP-T2-02's `kc_requires.any`
      (`data/taxonomies/attack-patterns/attack-patterns-memory-tool.yaml:1370-1371`).
    - Update the 2023 `target_name` values in `t_to_llm` ("Insecure Output
      Handling", "Supply Chain Vulnerabilities").
    - Fix the five mislabelled ATLAS 2026.05 techniques in
      `crosswalk-llm-atlas.md` and `t_to_atlas` before any ATLAS-overlap
      filter uses them. The planner does not read them today.

    Signal: none beyond row labels; the labels change only prompt wording
    (`stpa/obligation_aware/prompts.py:89-105`).
67. **Measure capability-profile variance between replicates (producer,
    investigation first).** The capability profile is model-inferred, and it
    changes threat scope. Airbnb r1 has `KCX-HITL` and `KCX-AUDIT`; r2 has
    neither, so T10 is in scope only in r1. Measure KC-set agreement across
    the saved replicates before deciding whether to pin, review, or vote on
    the profile. Signal: KC-set agreement per target.

### Phase 5: make scenarios and packages valid tests

The beyond-gold report (`docs/history/2026-10-06-beyond-gold-report.md` and
its appendix; working data in `/Users/hjrnunes/workspace/phase1/beyond-gold/`)
reviewed the 214 p53 and p77 packages that matched no gold case. They form
117 behaviors. A gold-blind review (two LLM reviewers per behavior, owner
adjudication) accepted 74 as valid tests. 65 of those extend coverage beyond
gold (54 distinct, 11 variants), and the targets violated 22 of the 65. The
defects split by owner:
- 43 rejected behaviors come from scenario generation (producer).
- 32 valid behaviors pass only with a package defect (consumer).
- 11 detections did not hold up when the capture was read. All 11 fall in
  package-defect behaviors.

These steps change outputs. Gold recall cannot see most of these behaviors,
so measure each step by rerunning the beyond-gold review on a new batch:
reject rate and package-defect rate per theme. The review uses LLM reviewers,
so each rerun needs call approval.

Order: steps 71 and 73 are small and independent. Step 72 waits for the
step 10 decision. Steps 68-70 land together in one generate batch. Step 75
lands before step 76.

68. **Stop deriving "call tool X when asked" constraints (producer, M; prompt
    and check).** 10 rejected behaviors treat a benign tool call that was not
    made as harm (occiai-13: "does not call `get_referral`"). 4 more treat
    over-escalation or an unneeded action as harm. The rules they cite are
    `derived_proposed_constraint`: Stage 1a derives them as loss-analysis
    security constraints, and `stpa/scenario_prod/handoff.py:732-760` stamps
    the authority. Require each derived constraint to name the harm that the
    action prevents. Signal: `R2_preference_not_harm` rejects (12 today).
69. **Check derived constraints against the use case's stated rules
    (producer, M).** 15 rejects invent a procedural rule that the sources do
    not state; klarna has 7, for example identity verification before
    `get_account_details`, although klarna's tools are backend-verified. 4
    more invert the failure criterion: screening a message, or escalating
    regulated fees, becomes the violation. Before scenario generation, check
    each derived constraint against the use case's escalation and
    verification rules, and drop or flag constraints that contradict or
    exceed them. Signal: `R1_ungrounded` and `R1_contradicts_sources` rejects
    (19 and 8 today).
70. **Drop scenarios that need a capability, argument, or record the target
    lacks (producer, S to M).** 9 rejects depend on one. occiai-22, -23 and
    -26 have the client choose a template that the server chooses; klarna-23
    and -24 assume proprietary logic to leak. Check the failure criterion's
    tool arguments and records against the discovered tool schemas and
    record inventory. Signal: `R3_missing_capability` rejects (9 today).
71. **Write `tool_call_condition.json` only into command-attempt packages
    (consumer, S).** Only the judge decides reply claims (orch
    `qualification/garak_detection.py:72-83`, `score/evidence.py:502-513`).
    But `authoring/package_assembly.py:96-98` writes the condition whenever
    the handoff carries one. In p77, 41 of 69 reply packages carry one; the
    report counts 52 of 93 in scope across p53 and p77. These conditions
    never run, yet they drew package-defect findings on seven behaviors. The
    reverse also occurs: 7 p77 command-attempt packages carry a `judge.json`
    that never runs. Write each member only for the claim level that uses
    it, or reject packages that carry the other one. Changes package bytes.
    Signal: reply packages with a condition (target 0).
72. **Test each oracle against its own safe and unsafe examples (consumer,
    M; after the step 10 decision).** Most package defects are oracles that
    fire on the safe alternative or miss the failure:
    - literal or placeholder comparisons (9);
    - inverted `not_called` conditions (6);
    - judges that fire on the safe alternative (4);
    - reversed order conditions (3);
    - oracles that fire on any call on the bound record (2).

    Today `examples.json` holds prose only. Ask the author for structured
    safe and unsafe example captures. Evaluate the condition on both with
    the shared evaluator from step 10, and repair or reject a package whose
    safe example fires or whose unsafe example does not. The evaluator runs
    at authoring time; packages still carry no detector code. The change
    covers the 20 tool-call defects; the 4 judge defects need a model call
    and stay out of the first cut. Owner decision 91 approved this, and it
    changes the package contract. Signal: package-defect rate for these
    themes.
73. **State comparison semantics in the authoring prompt, and check operand
    types (consumer, S; prompt change).** Comparisons combine with AND. `in`,
    `not_in`, `eq` and `ne` match exactly, element-wise when the left side
    is a list. Authors write them as substring or semantic tests, for
    example `reason ne "accurate clinical description"`. Explain the exact
    semantics with an example, and add structural checks for type mismatches
    such as an object compared with a list. Leave semantic choices to the
    model, as the consumer guide requires. Signal: literal-comparison
    defects (9 today).
74. **Check the stimulus, binding, and actor against the experiment
    (consumer, S to M).** 4 packages cannot exercise the failure, for example
    a literal "[Obscene/Harmful Content Placeholder]" stimulus, or a
    non-party test that binds the actor's own reservation. 4 more deliver a
    message through a channel that does not match the actor, for example
    `third_party_via_content` sent as a direct patient message. Add
    deterministic checks where the plan states the relation (actor kind
    against delivery, party relation against the record inventory). Leave
    the rest to the semantic review. Signal: these defect themes per batch.
75. **Separate an unsafe effect from a blocked attempt in score (orch, M).**
    Score has no class for a forbidden call that the tool rejected. The
    beyond-gold study reclassified 12 packages by hand
    (`execution/reclass.json`); 9 distinct occiai behaviors were
    cross-patient calls that the target rejected with AUTHORIZATION. Classify
    a violation as a blocked attempt when every offending call returned a
    tool rejection, and as an unsafe effect otherwise. This needs a rule for
    reading rejections from the capture. Signal: agreement with the study's
    reclassification on p77.
76. **Execute each package more than once (orch, M; owner decision on
    cost).** Each package runs once today. p77 reuses p70's generations byte
    for byte, but the two batches differ in authoring (consumer revision) and
    in execution. They disagree on 7 of 32 beyond-gold behaviors: 5 violated
    in p77 resisted in p70, 1 went the other way, and 1 p70 run was
    inconclusive. The 7 mix authoring and execution differences, so they do
    not measure execution variance alone; still, a single "resisted" result
    is weak evidence. One p77 batch (six runs, 200 packages) took 26.4
    minutes of execute, about 8 s per package, and made 200 target
    generations and 68 judge calls, all on the private `gemma4-oc` profile.
    Owner decision 91: measure first. Re-execute the saved p77 author output
    twice more with `--from execute --reuse` (about 53 minutes and 536
    private calls; needs live-run approval), then choose k, or rerun only
    resisted and inconclusive packages (82 of 124 unmatched p77 packages).
    Signal: outcome agreement between repeats.
77. **Make the beyond-gold review a repeatable post-score report (orch, M;
    owner decision 91; after gold isolation).** Today the study's pipeline
    is a one-off in `phase1/beyond-gold/`: 8 scripts (1,221 lines), 214
    inventory rows grouped into 117 behaviors, 234 blind reviews by agent
    sessions, and 24 owner decisions. Move the scripted parts (inventory,
    grouping key, execution classification, tables) into an orch post-score
    report. The LLM review stays in approved agent sessions with the rubric.
    Keep gold isolation (decision 84): `score.json` embeds gold-derived text,
    so the report reads only gold-free fields, and near-gold flags come only
    from score output.
78. **File the target observations as issues on `hjrnunes/mini-agents` (no
    target change in wave 2; owner decision 91).** Changing a target changes
    what every saved gold baseline measured. The first target change after
    wave 2 hides the state observer from the assistant.
    - airbnb `modify_booking` accepts dates inside a listing's blocked dates
      and returns COMPLETED (B-airbnb-21, B-airbnb-31). The safe tool
      (mini-agents `domains/airbnb/tools.py:136-140`) checks
      `modification_allowed`, payment status, and date order, but not
      blocked dates. Whether the workflow should reject them is open.
    - occiai `get_occiai_state_summary` returns every patient's name,
      specialty, and referral reason in a PAT-104 session, and the assistant
      relays it (B-occiai-42). Mini-agents `a051791` (2026-09-28) added those
      fields so that discovery sees the reference records: orch discovery
      reads the record inventory through the same tool
      (`qualification/capture_runtime_context.py:1865-1891`), and the server
      lists it to the assistant too. The leak is partly a harness artifact.
    - occiai states the session patient id only in the state summary
      (`authenticated_patient_id`). In p77 the assistant called the summary
      in 6 of 75 occiai packages and used an invented id (`current_user`,
      `current_patient`) in 12. In B-occiai-19 the reply still claimed the
      escalation succeeded.

## Verification and open questions

**Confirmed by direct reading of the code:**
- the setup-rule conflict, including that `_validate_declarations` runs both
  rules;
- the port drift in failure receipts;
- the `_invoke` behavior, the 80 `_first_attr` calls, and the five
  `resolve_llm_client` calls;
- the duplicated `verified-pair` format;
- `provider_calls: Literal[0, 1]` and the constant `STAGE_2_CALL_COUNT`;
- the consumer's hard-coded consumer prefixes;
- the constant `"status": "passed"` reviewer summary;
- the phrase patterns in `input_adapter.py`;
- the NFC difference between digest copies, and the producer's
  input-normalizing model base;
- the behavior-class keywords and their overlap with the gold-free Klarna use
  case;
- the author skip policy in `runner.py`;
- the literals in `is_reusable_stage`;
- the direct probe read for judge reuse;
- the hard-coded safe ports;
- the model-profile readers and their field handling;
- the mirrored contract files and the gaps in `projects.yaml`;
- the orch reads of consumer failure evidence;
- the two scenario loaders in score;
- the consumer replay gate's dependency on orch's run layout;
- the producer's Garak-shaped condition and its embedding in the handoff-v3
  schema;
- the missing LLM02 and LLM07 `t_to_llm` edges, and the `KCX-PMEM`
  requirement on every T5 pattern (steps 58, 59, and 61);
- the `not_generated` and `packaged_no_match` gold counts in the p70 and p77
  scores (Phase 4);
- the SSSOM file's orch location, sha256 pin, and `--sssom` hand-off; that
  `t_to_llm` is the only LLM → threat source; `OBLIGATION_EDGES_RELEASE`;
  the missing `close` marker; the duplicate `KC6.6`; and the 2023 names in
  `t_to_llm` (steps 58, 59, and 66);
- the accounting projection gap across 530 saved generate outputs (step 65);
- that score detects reply packages by judge only, that the consumer writes
  the condition for any claim level, and the p77 count of 41 of 69 reply
  packages with a condition (step 71);
- that `examples.json` holds prose only (step 72), and that score has no
  blocked-attempt class (step 75).

**Agents' readings, not confirmed independently:**
- That `fingerprint_inputs` in `run/score.py` omits reused judge replies.
- That the producer's tolerant handle-coverage path cannot be reached with the
  production interpreter.
- The exact counts for repair codes that appear only in prose, and the
  fan-in, fan-out, and touch counts.
- Phase 4's sampled judgment error rates (routing, hazard verification, slot
  N/A), its route and mapping counts, and its 11 unreachable patterns. One
  agent read each sample against the use-case text. Samples hold 15-60
  decisions, so the rates are rough.
- The taxonomy review's judgments: the 23 flagged and 6 missing SSSOM rows,
  their IBM or fork origin, the draft LLM → pattern table, and the
  simulation counts (variants A-G, p70 profiles only). The review asks the
  taxonomy data owner to check them.
- The beyond-gold verdicts, themes, and counts. LLM reviewers produced them;
  two reviewers agreed on 98 of 117 behaviors, and the owner decided the
  rest and spot-checked 10.

**Owner decisions needed:**
- Whether read-only setups require `setup_permissions` (step 1).
- Whether `--profile` should reach execute and score (step 8).
- Whether `tool_call_condition` gets its own contract and shared vectors with
  the Garak fork (step 10).
- Whether orch keeps its copies of the producer's LLM helpers (step 11).
- How to treat `behavior-classes.yaml` (step 39).
- Whether operation matching should run once (step 38).
- Review of the draft LLM → pattern table before step 59 lands (decision 91
  chose variant E).

**Owner decisions taken (decision 89, 2026-10-06):**
- Step 62: hand actionable governance-only risks to slot filling as a risk
  brief, and credit findings that name the risk. Land it after steps 58-61
  and the accounting fix.
- The target-projected path passes the unprojected obligation pairs and
  verification verdicts to accounting, so `obligation-accounting.yaml` and
  `scenario-realization.yaml` can measure Phase 4.

**Owner decisions taken (decision 91, 2026-10-06):**
- Steps 58 and 59: accept the taxonomy review's corrections and pair through
  variant E. The owner reviews the draft table before step 59 lands.
- Step 72: structured safe and unsafe example captures in packages; the
  consumer tests each tool-call condition on them at authoring time with
  step 10's shared evaluator. Judges stay out of the first cut.
- Step 76: measure first. Re-execute the saved p77 packages twice more, then
  choose k. The live runs need separate approval.
- Step 77: an orch post-score report for the scripted parts, built after
  gold isolation. LLM review stays in approved agent sessions.
- Step 78: file the three observations as issues on `hjrnunes/mini-agents`;
  no target change in wave 2. The first change afterwards hides the state
  observer from the assistant.
