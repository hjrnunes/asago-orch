# Orchestration design

This document describes the current `asago-orch` design. The hub provides the
pipeline boundary without taking ownership of component semantics.

## Pipeline and ownership

The full pipeline is every stage the use case's inputs support:

```text
discover → generate → author → adapt → execute → evaluate [→ score]
```

`score` is development support: the plan includes it only when the use case
has a gold set, a mapping entry for its id in the `score` stage's
`settings.gold_sets`. A missing `gold_sets`, an absent id, or a `null` entry
means no gold set. A mapping entry with `active: false` still counts: `score`
runs and reports the set as supplemental, without thresholds. Without a gold
set, the plan ends at `evaluate`. In `run.json`, `stages.score` is
`not_planned` and `not_planned.score` is `no_gold_set`, even when `--to` ends
the range earlier; other stages left out by range selection or an earlier
failure stay `not_attempted`. `--to score` or
`--from score` fails before any stage runs, naming the use case.

A use case whose target is declared (decisions D404 to D407: an agent that is
not built yet) plans

```text
discover → generate → author → adapt → evaluate
```

`execute` is `not_planned` with the reason `declared_target`, and so is `score`
when the use case has a gold set (`no_gold_set` otherwise). The default range
and any range that spans `execute` leave it out; `--from execute` or
`--to execute` fails before any stage runs, naming the use case and the
reason. A stage that reads an unplanned stage runs without its output. A
default tool whose compile needs a live target (MiDojo) is left out of a
declared use case's default tools, with a run note saying why; naming one
with `--tool` is refused (see Targets).

The hub owns order, stage selection, subprocess invocation, in-process runner
boundaries, run records, output verification, execution, and scoring seams.
The producer owns scenario meaning. The consumer owns concrete artifacts. The
target repository owns the local mini-agent systems under test.

`discover` starts only the selected safe target with the orch
`asago_orch.qualification.run_recipe` module, runs the producer-owned
`asago-target-scan` command, and uses the
`asago_orch.qualification.capture_runtime_context` module before it stops the
target. It keeps `discovery/` and `capture/` evidence and publishes top-level
`execution-target-profile.json` and `runtime-context.json`; model profile
settings are stage configuration. The consumer owns the `runtime-context-v1`
contract and checks the file against the schema before it reads it; orch
mirrors the contract in `contracts/runtime-context/`. The schema carries no
`schema_version` field, because the producer's parser rejects unknown
top-level keys; the version lives in the schema file name and the lock.
`generate` invokes the producer, which publishes `scenario-handoff-v5`
handoffs and a report with a hazard view. `author` invokes the consumer once
per sorted `scenarios/<SCN-ID>.yaml` handoff and checks the paired `.feature`
file. Before each invocation it applies the stage's item filter and records a
`skipped` item, with the filter's reason as `skip_reason` and its label in the
stage log, instead of running the consumer: a duplicate
(`deduplication.status: duplicate`, which wins over the other marks), an
`analytical_only` assessment, or a `command_attempt` whose
`tool_call_condition_status.status` is not `bound` (a handoff without the block
counts as not bound). The claim level is `safe_observable_outcome.claim_level`,
and only `command_attempt` is filtered, because the consumer's authoring gate
refuses only that claim level; a `reply` handoff is authored whatever its
condition status. The filter reads the same handoff fields as that gate and
adds no override, and the consumer gate stays the authority.
`adapt`, `execute`, `evaluate`, and `score` belong to the hub.

`adapt` is an in-process runner that compiles each author package into the
selected tool's template. For each package and selected tool it runs the
consumer's adapter (`tools.<id>.adapter`, a bare name resolved beside the
consumer interpreter) as `<adapter> compile <package> --out
stages/adapt/output/<tool>/<SCN-ID>`, in directory-name order, with a per-item
timeout (`item_timeout_s`, default 120 s). Exit 0 must leave `bundle.json`
and the template files it names, or, for MiDojo, `episode.json`
(the consumer's `asago-midojo-package-v1` envelope, whose `episode` member
is MiDojo's v1 episode document), which names no verifier. MiDojo's compile
reads the target's config: adapt copies its `target.yaml`, `tools-list.json`
and `runtime-spec.yaml` into `stages/adapt/compile-inputs/<tool>/<SCN-ID>`,
outside `output/`, right before the compile, and passes that `target.yaml`
as `--target`; the fingerprint holds the three files' digests. The compile
also takes execute's `judge_turns` (`--judge-turns`), and a tool runtime the
tool cannot run for the target (MiDojo's `openshell` for a target whose
`runtime.openshell` block makes no OpenShell runtime) makes every package a
capability gap without a compile; MiDojo's compile takes no runtime option,
since orch gives the episode runner an openshell item's runtime. Exit 3 is a
capability gap: the tool cannot express the package. The adapter prints the
gap record on stdout; adapt keeps it as `capability-gap.json` in the item's
directory and records a `capability_gap` item. Any other exit, a missing
adapter, a timeout, or an unusable template fails the item and removes its
partial output. The stage writes `summary.json` with the counts of packages,
executed, `capability_gap`, and failed items. Tools come only from `--tool`
(repeatable, `run` and `plan`), else, for a run that reuses adapt, the tools
the reused adapt record names, else `default_tools` in the configuration; no
tool is chosen on the run's behalf, and a configuration with an `adapt` stage
and none of the three is a configuration error (`no tool selected: pass --tool
or set default_tools`). The shipped `default_tools` is `[garak]`, so a run
without `--tool` adapts and executes every package with Garak alone; pass
`--tool midojo` to run MiDojo, which an OpenShell run requires because Garak's
route has no OpenShell runtime. Known-vulnerable variants are ordinary second target
ids; their endpoint commands and declaration paths live entirely in target
configuration (see [Qualification](qualification.md#twin-targets)). The selection lands in
`run.json` `tools`. Each tool's
`tools.<id>.entry` names the module that registers orch's entry for it, and
`tools.<id>.condition_vectors` names its copy of the tool-call-condition
contract, whose `CONTRACT.lock` references the producer's (see
[Qualification](qualification.md)).

`execute` is an in-process runner that invokes the orch
`asago_orch.qualification.run_fresh_package_live` module once per (tool, author
package) item: package by package in directory-name order, each package's tools
in selection order. A package is an author output directory that contains
`manifest.json`; unresolved scenarios leave only failure evidence and are not
executed. Before the first item it writes `stages/execute/output/manifest.json`
(`asago-orch-execute-manifest-v1`), which lists every (tool, scenario) item and
its plan, so an interrupted stage still names the items it did not reach. Each
invocation receives the package, the selected target id, a new run directory
`stages/execute/output/<tool>/<SCN-ID>/`, the model profile and producer-owned
profiles file, the target checkout and interpreter, the tool id, its pinned
checkout and revision, and its interpreter when the tool names one. It runs
with the orch interpreter and checkout as its working directory, with a
per-item timeout. A run selected with `--config` passes that file to each invocation, so
the launcher resolves the adapter, its revision, the tool pin, and the target's
read-only operations from the same configuration that `adapt` used; a run on
the default configuration passes nothing and the launcher loads the default,
overlay included. The launcher owns preflight, the gateway and target
lifecycle, the tool's generation, detection, and `receipt.json`; the hub starts
no service for this stage.

An item counts as executed when it produced a readable `receipt.json`,
whatever its detector outcome. The item record (`id` `<tool>/<SCN-ID>`, `tool`)
adds the receipt's execution status, detector outcome, judge verdict or reason,
each detector's outcome (`detector_outcomes`), the package digest, and the
receipt SHA-256; missing receipt fields are `null`. An item without a receipt
is an item failure that records the preflight rejection reason when
`preflight.json` exists. The stage runs every item and writes `summary.json`
(`asago-orch-execute-summary-v2`) with the per-item records, `counts`
(`packages`, then `items` and the other counts of items) and `counts_by_tool`,
then `comparison.json`, which compares the tools' verdicts per scenario. If
any item's run did not complete, it records `failure.kind=item_run_failed` and
the stage is `failed`, because a run is only usable when every item completed;
an item that completed with an inconclusive grade is not a failure. Zero
packages is a success with an empty summary. An execute output without
`manifest.json` is the old layout, one tool per run and one directory per
scenario (`stages/execute/output/<SCN-ID>/`), and still reads; `docs/qualification.md`,
"Execute output", describes both layouts, the summary, and the comparison.

When `execute` reads `adapt` (the shipped configuration), it passes the
launcher `--template stages/adapt/output/<tool>/<SCN-ID>`, and the launcher
builds the item's run from that template (Garak's adapter instantiates it;
MiDojo's episode is copied as compiled) instead of compiling the package
itself. The
consumer, not orch, prepares the package for the run (its setup against the
target, bindings, prerequisites and rendered stimulus): the Garak adapter's
`instantiate` does it, and for any other tool the launcher runs the
consumer's preparation in the consumer's interpreter (`docs/qualification.md`,
"Package preparation"). Execute
runs every tool the adapt record names, one item per (tool, package) (see
`docs/qualification.md`, "Execute output"). A package whose adapt item is
a capability gap becomes an `execute` item `{id, tool, kind: capability_gap,
executed: false, gap}`: no launcher runs, no service starts, and no run
directory exists for it. A package with neither a template nor a gap record
(its adapt item failed) is an item failure that names the missing template.
`summary.json` counts gaps in `counts.capability_gap` and in each tool's
`counts_by_tool` entry; a gap is neither executed nor failed. A configuration whose
`execute` does not read `adapt` keeps the launcher compile and runs its one
selected tool.

After the launcher returns, execute projects `receipt.json`
(`frozen-execution-receipt-v1`) to the tool-neutral `execution-receipt-v2`
and writes it beside the receipt as `execution-receipt.json`. The consumer owns
that contract, and its `asago_bundle_core` ships the spec orch writes through.
It holds the
tool and package identity, the execution and runtime status, the native
capture files with their digests, and one entry in `attempts` per attempt:
the generation request count, the per-turn requests and replies (`turns`), the
result, the observed tool calls, the detections, and the judge. When the
boundary services recorded the package, `mcp_capture/calls.jsonl` supplies the
tool calls and `boundary/gateway-accounting.json` the request count. Score,
the item records, evaluate, and the beyond-gold inventory read execution
evidence from `execution-receipt.json`; for a run saved before execute wrote
it, they read the same projection of `receipt.json`. The receipt SHA-256 in every record
stays the digest of `receipt.json`.

`evaluate` reads the run through `execute`, makes no target call, and writes
gold-free package, model-attempt, and condition-grounding summaries to
`evaluate.json` (`asago-orch-evaluate-v2`). Each package carries one execution
per tool of the execute stage and the tools' agreement, and the document
carries the tool comparison of its packages that have execute items, computed
by the code that writes execute's `comparison.json`. Score and the beyond-gold
report take the packages from evaluate and recompute their per-tool execution
and the comparison from execute's receipts, so a recorded document's stale
rows are never copied.
An `asago-orch-evaluate-v1` document from before evaluate knew several tools
still loads (`docs/scoring.md`, "The evaluate document"). It also
runs each `command_attempt` and `reply` package's own oracle on the unsafe and
safe examples in its `examples.json`, through `oracle_test_detector` in the
consumer's interpreter as score does, and records an `oracle_check` per
package (`docs/scoring.md`, "Oracle checks on a package's own examples").
Reply packages need its `judge` setting; without it they are not checked and
no model is contacted. `--from evaluate --reuse <run>` re-evaluates a saved
execution without target calls, reusing the source run's saved judge replies.
For a declared target there is no execute output. Each package's
`executions` holds one entry per tool adapt compiled for (the run's selected
tools when there is no adapt record), each with `status: not_attempted` (the
status `evaluate-v2.schema.json` adds for a run that planned no execute) and
`reason: declared_target`, no attempt, `model_attempt: not_executed` and no
receipt, so the layout is the one a live run has. Every package's
`comparison` is `no_verdict`, the document's `comparison` lists those tools
and no scenario with every count 0, `model_tool_attempt` counts 0 executed
per tool. Grounding reads state paths from `runtime-context.json`: with
declared state, `condition_grounding` re-checks them against the state
discover wrote and has `status: declared`
(`score.conditions.declared_grounding`), and the report rows say the state was
declared, not observed; without it, `condition_grounding` has `status:
not_observed` (`score.conditions.unobserved_grounding`). Oracle checks run as
usual: they need no target.

`scripts/setup-garak.sh` builds the Garak runtime under the gitignored
`.runtime/garak/` from `tools.garak`: a checkout of the pinned revision of the
`hjrnunes/garak` fork (branch `w3/garak-fork`) and a Python 3.12 environment
with Garak installed editable under `config/garak-constraints.txt`. The Garak
child process imports only `garak` and `openai`; the orch qualification package
uses the orch environment's locked `openai` dependency for model calls.

The `qualification` package starts and stops a live target only as its target
config's `endpoint` block says, through `target_launch`, `safe_lifecycle` and
`run_recipe`. The `execute` stage launcher manages its own services.

The qualification package under `src/asago_orch/qualification/` owns the
runtime implementation used by these stages. It includes safe lifecycle and
capture, artifact-package validation, live dispatch, Garak compatibility,
evidence and judge handling, runtime bindings, cleanup, and offline detector
probing. The producer remains the authority for scenario semantics, the target
scanner, and `config/model-profiles.yaml`; the consumer is the authority for
the artifact-package, execution-receipt, and runtime-context contracts.

## Configuration and pins

`config/projects.yaml` declares repositories, interpreters, tools, stage
owners, commands, stage reads, and, for each shared contract orch copies, the
authority and mirror roots and their locks. An entry names one mirror
(`mirror:`) or a list of mirrors (`mirrors:`), and an empty list while no
repository copies the contract yet; a contract an installed package ships has
no entry at all. `doctor` reads the file list from the locks (the union of all
of them, so a file one side adds and another lacks is reported) and checks each
mirror's bytes and the digests recorded by every lock. The producer is the authority for
the report kit, the report helpers, styles, script, and `stage-summary-v1`
schema; it ships as the `asago-report-kit` workspace member
(`asago_report_kit`), which orch and the consumer declare by name and resolve
by path, so neither keeps a copy. The producer owns `policy-coverage`
(`policy-coverage.json`, which its generate report writes), and orch keeps the
schemas of versions 1 and 2 in `contracts/policy-coverage/`. The producer
also owns `attack-flow` (the Attack Flow tree it writes per hazard under
`report/attack-flow/`), mirrored in `contracts/attack-flow/`. The target
manifest's authority (mini-agents) ships no lock, so the orch mirror's lock
names its files and doctor takes each authority digest from the file itself.
Consumer-owned `artifact-package`, `capability-gap` and `runtime-contract` live
in the consumer's `asago-package` library, and `execution-receipt` and
`tool-bundle` in `asago-bundle-core`; `midojo-delivery` lives in
`asago-injection-spec`. Orch installs those libraries and reads and stamps
through them, so it keeps no mirror of them and no `contracts:` entry names
them. The shared core ships `scenario-handoff` to the consumer, and orch keeps
no copy of it either. `path_env`
entries and the optional gitignored `config/projects.local.yaml` support local
checkout layouts.

At run creation, the hub captures each repository's path, commit, branch, and
dirty state. The run also records the configuration digest, contract-lock
digests, and configured tool revisions. A dirty owner repository contributes a
SHA-256 digest of `git diff HEAD` to each owned stage's attempt fingerprint.
Discover and execute also fingerprint the producer-owned model-profile file
that their qualification subprocesses read.

A run takes one use case, and the use case names one target. Both are
gold-free, pinned inputs. `data/use-cases/<id>/use-case.yaml` (`use-case-v1`)
accepts only the keys `schema_version`, `use_case` (its own id), `target` (a
target id), the optional `twin_of` (the use case, on another target, this one
is the twin of; twin pairing pairs only such runs), and `inputs`, which maps `use_case`, `risk_extraction`, `sssom`,
and `qualification_facts` (decision D405: the qualification facts belong to the
use case) to files. An input path is relative to the use-case directory and
must stay under the use-case root or the target root, so a use case can read
the shared files in `data/targets/shared/`. A use case names no port and
repeats nothing of its target. `klarna`, `airbnb`, and `occiai` are use cases
named after their targets. The producer continues to derive loss analysis and
capability profiles.

Every `target.yaml` states `authorized_as`: `mock` (a stand-in built for
testing) or `test_instance` (a test deployment of a real system), the field and
values the consumer's adapters read. Runs make real writes, so the loader
refuses a target without it or with any other value, and `asago-orch run`
exits before any stage. `config.require_authorized` reads the field from the
file again where a process starts the target: `run_recipe start` (and every
`TargetLaunch.from_config`) and the execute launcher refuse the target with
`refusing to run the target: ...` before anything runs. Every target is described
by a `tools-list.json` and a `runtime-spec.yaml` beside its `target.yaml`
(below). `data/targets/<id>/target.yaml` (`target-v2`) of `kind: live` accepts
only the keys `schema_version`, `target` (its own id),
`kind`, `authorized_as`, `runtime_contract` (a file in the target directory),
`endpoint`, and `discovery`. A `kind: declared` target is described below.
`endpoint` says where the running target answers and how it runs, in the
shape the consumer's adapters read, and it is all orch knows about running
the target (`asago_orch.config.TargetEndpoint`,
`asago_orch.qualification.target_launch`). `mcp_url`
(`http://127.0.0.1:{port}/<path>`) is the URL discover scans and captures;
`agent_url` is a loopback URL (for the mini-agents, the safe gateway's
Responses API); `port` is the port discover runs the target on, and execute
fills `{port}` with a free loopback port for each item (a port equal to
`safe_gateway_port` is refused). The optional `start`, `health` and `reset`
are argument lists, as is each entry of `start_stage` (the arguments `start`
takes in one stage, by stage id); `discover_only_tools` names the tools the
target lists only when discover starts it, which needs `start_stage.discover`
and excludes every declared tool; `unset_env` names the variables the target
never inherits from orch's environment. The commands' placeholders are
`{python}` (the target repository's interpreter), `{port}` and `{mcp_url}`.
Without `health` the target serves once its port accepts a connection; without
`reset` a fresh start is its reset. Orch seeds no target: a package's seed
reaches the target only through the tool that runs the item. The mini-agents
name `start`, `start_stage.discover: [--state-summary]` (discover's capture
reads the state-summary observer, which they list only on request),
`discover_only_tools: [get_<domain>_state_summary]` and
`unset_env: [MINI_AGENTS_STATE_SUMMARY]`, so execute's target keeps the
observer hidden and, since discover's published profile leaves the named
observer out, no later stage's inventory lists it either. `discovery` requires
`target_id`, `authorization_scope_id`, `read_only_operations`, and
`mutating_operations` and accepts `capture` (`query_source`); it no longer
reads `mcp`. Each operation list holds unique,
non-empty operation names, sorted; the two lists share no name.
`read_only_operations` names the operations that the target serves without
changing state, and `mutating_operations` names the rest. When a package
inventory carries no read-only annotation for an operation, execute treats the
operation as read-only only if the target lists its exact name in
`read_only_operations`; execute treats every other unannotated operation as
state-changing and never reads `mutating_operations`. A live target's
`tools-list.json` and `runtime-spec.yaml` lie beside its `target.yaml`, or in
the directory its optional `declarations` block (`repository`, a configured
repository key, and `path`, a relative directory inside that checkout) names;
the loader refuses an unknown repository, a path that leaves the checkout, and
a missing directory, naming the repository's `path_env`. The mini-agents
targets name `repository: target` and
`src/mini_agents/declarations/<domain>/safe`, so the files are the target
checkout's own and orch keeps no copy. The directory may also hold
`value-facts.json` (`declared_target.VALUE_FACTS_FILE`), facts about the tools'
argument values that orch does not read: discover passes it to the scanner as
`--value-facts`, on a live and a declared target alike, and a target without
it scans, fingerprints and records as before (`Target.discover_files` are the
two files plus this one when present; `Target.declaration_files`, which the
MiDojo compile stages, stay the two). Discover's fingerprint inputs carry
`declarations` (each file's sha256 by name; a declared target's
`declared_files` list it by path), `run.json`'s target record carries
`declarations` (`repository` and `files`, each with `sha256` and `size`) and,
beside it, `revision`: `{"commit": <full HEAD SHA>, "dirty": <bool>}` of the
checkout the `declarations` block names, read when the run starts: `commit`
from that repository's pin, and `dirty` true when `git status --porcelain
--untracked-files=normal` lists anything, so untracked files count even when
the checkout's `status.showUntrackedFiles` hides them (the pin's own `dirty`
follows that config and feeds the stage fingerprints). `revision` is `null` when the target has no such
checkout: its files lie beside `target.yaml` (orch's own data, which the
`orch` pin covers), the directory is not a git repository, or git is
unavailable; the run goes on either way. A record from before the key has no
`revision`, and its readers and the reports take it as not recorded. `run`
refuses to reuse a stage that read the target from a source whose
recorded declaration files differ (`check_reuse_declarations`; a file one side
names and the other does not differs, so a record from before value facts is
refused once the target has them, since its discover scanned without them,
and kept while the target has none; a record from before the key is read from
the copies its `target.files` lists, and a record with neither is refused,
since nothing shows what its discover scanned or that it marked carriers).
Across the twin boundary, `runtime-spec.yaml` is exempt from the comparison
(the twin target's spec names the unsafe variant's seed records by design);
the seed acceptance check reads the run's contract instead (see Resume by
verified copy). The
digests gate the declarations: a source made at another target commit, or
from a dirty checkout, is reused when every recorded declaration digest
matches, and the new run records its own `revision`. A copied discover output
must also hold `carrier-marking.json` with `status: applied`
(`check_reuse_carrier_marking`): reuse copies the target profile byte for
byte, so a profile published before discover marked carriers would reach
generate with every `attacker_influence` `unknown`. The refusal is not a
re-mark: marking the copy would change an output its source's digest records
and unpair the runtime context bound to the profile's digest. The copied
output carries the producing run's evidence, so a reuse chain is judged at its
end.
`asago-orch doctor` fails when an operation the declaration
classifies is in neither list, a listed operation is not declared, or a list
disagrees with the declaration's class, and checks that the target's
`runtime_contract` file is the one the consumer's builder makes from its
runtime spec (`scripts/gen_runtime_contracts.py` writes it). The loader
rejects a missing required key or an unknown key and names the manifest file
and the key.

A declared target (`kind: declared`, `src/asago_orch/declared_target.py`) is
a planned agent. Its `target.yaml` accepts only `schema_version`, `target`,
`kind`, `authorized_as`, an optional `state`, and `discovery` with `target_id`
and `authorization_scope_id`; it names
no runtime contract, no endpoint, and no operation lists. Beside it, `tools-list.json` is the agent's MCP
`tools/list` result (or a list of pages), the file `asago-target-scan file
--tools-list` reads, and `runtime-spec.yaml` (`declared-runtime-v1`) holds
`seed_slots` (`id`, `carrier_operation`, `field`, `writable_by`,
`content_kind`, `max_chars`, optional `records`, `mode` and `record_key`: for
a field inside a list of records, the list item property whose value is the
record's id, copied into the contract only when stated), optional
`delivery` and `limits`, and `operations` (`read_only`, `mutating`) for the
tools whose annotations carry neither `readOnlyHint` nor `destructiveHint`. A
pre-v3 spec may still name one `controller`, which the loader reads as a
one-element `writable_by` list; a spec that states both is refused.
`readOnlyHint: true` classifies a tool read-only; any other hint classifies it
mutating. The loader builds the target's `artifact-runtime-contract-v3` from
the spec and `data/targets/shared/runtime-contract.json` with the consumer's
builder, `asago_package.declared_runtime_contract.declared_runtime_contract` (the
consumer's `packages/asago-package` workspace member), which
`runtime_contract.ConsumerContractBuilder` runs in the consumer's interpreter
(`repositories.consumer.interpreter`; offline, one process per distinct spec),
and checks it against the mirrored schema. A declared slot lists the records the spec names, or the
placeholder `planned-record`, because the consumer plants text only in a
listed record, so an empty list would leave every indirect scenario
unauthored. Any problem fails the load, naming the file and the problem. The
target's `runtime_contract` input is `runtime-spec.yaml`, the file the
contract is built from, so stage records hash it.

A declared target's example state (decision D408) is the file its `state` key
names in the target directory (`state.yaml` in the example), YAML or JSON:
the records the planned agent will hold and its scalar session values, so
that generate and author have facts to bind scenarios to, as a live target's
captured state gives them. At the top, a mapping is a collection (record id
to record, each record a mapping) and any other value is a session value (a
string, number, boolean or null), which is how captured `runtime-context-v1`
state reads and how the consumer turns it into facts
(`asago_artifact_generator.target_inputs._facts`: one `state:<key>` fact per
top-level key, and a `state:<key>:records` fact of each collection's record
ids). The loader (`declared_target.read_state`) refuses a list at the top, a
non-mapping record, a non-string key, a non-JSON value, a non-finite number,
an empty state and a top-level `audit_log`, which the producer and the
consumer drop as capture telemetry. With state, every record a slot names
must be a record of one of its collections, or the load fails naming the
slot, the record and both files; a slot that names none keeps
`planned-record`, because nothing declares which collection its carrier
reads. The state file is one of the target's declared files, so discover's
fingerprint hashes it, and it is a `target_bundle` input of every stage whose
`live_target_args` pass the runtime context (generate and author), so their
fingerprints hash it too.
`--use-case <id>`, or `--target <id>` for the use case of that id, resolves
`{target:<key>}` placeholders to absolute paths: `runtime_contract` from the
target, every other key from the use case. The stages read whichever they
need. Discover takes the target config, its port, the MCP URL,
the discovery identity and the seed slots' carriers from the target, and the
capture query from the use case. For a declared target, discover runs only
`asago-target-scan file --tools-list <tools-list.json>` with the options a live
scan gets, marks the carriers the runtime spec's slots name, and writes the
built contract to its output as `runtime-contract.json`; `{target:runtime_contract}`
resolves to that file. With declared state, discover also writes it as
`runtime-context.json` (`declared_target.declared_runtime_context`: the state,
no reads, and the published profile's `semantic_digest`, checked against the
mirrored schema), and generate and author receive it as
`--target-observations` exactly as for a live target; the producer and the
consumer cannot tell it from captured state, by design, so its provenance
lives in `run.json`. Without state, a stage's `live_target_args` (generate's
and author's `--target-observations`) are dropped with their values, and
`run` and `plan` print, and `run.json` `notes` keep, that a scenario needing
a target record cannot be authored without declared state. A declared
use case's default tools leave out a tool whose adapt hooks register
`needs_target` (MiDojo), and `run` and `plan` print, and `run.json` `notes`
keep, `<tool> left out of the default tools: <reason>`; a default selection
with nothing left, or such a tool named with `--tool`, is refused when the run
is planned (`run.adapt.select_run_tools`). The shipped default (`[garak]`)
leaves nothing out. A run that reuses adapt without
`--tool` takes the reused adapt record's tools instead, with no note. Execute passes the target id as the launcher's `--target`,
and adapt stages the target's config for MiDojo's `--target`. Score selects the gold set by the
use-case id. `run.json` records `use_case` and `target`: each names its id, its
root, and the digest of every input file under that root, so a shared file
under `data/targets/shared/` appears under `target`. A declared target's
record adds `kind: declared`, `profile: declared` (discover's profile was
declared, not scanned), `runtime_context`: `declared` when discover writes
it from the declared state (not captured), `null` without state, and
`state_sha256`, the state file's digest or `null`; a record
without `kind` names a live target, whose runtime context is captured. `run`
and `plan` print the declared target, and the run reports label it. A record written before
use cases has no `use_case` key, and readers take its `target.id`, the key of
a bundle that was both, as the use case and the target. Old records are never
rewritten.

## Run records and immutability

The hub creates a new run directory for every invocation:

```text
runs/<run-id>/
  run.json
  inputs/
  stages/<stage>/
    stage.json
    output/
    log.txt
  report/
```

`report/` holds the run reports, which `run` writes once, when it creates the
run (see Run reports). The hub writes `run.json` and `stage.json` atomically. A
stage record keeps its resolved command, declared inputs, output tree digest,
timing, status, and typed failure. Foreach stages record each item as `{id, argv, exit_code,
log_path}` and continue after item failures; `execute` items add receipt
fields and `executed`. An item with `kind: capability_gap` (adapt and
execute) is neither a success nor a failure. When any item is a gap, the stage
record adds `counts: {executed, capability_gap, failed}`, and `run` prints them
beside the status (`succeeded    execute (1 executed, 2 capability gaps)`).

A subprocess stage names some inputs by placeholder: `{target:<key>}` (a
use-case or target file, the runtime contract among them) and
`{repo:<key>}/<path>` (a file in a checkout, such as the producer's
observation contract and model profiles). Each process reads such a file when
it starts, and author starts one per scenario, so a checkout that moved while
a stage ran (a merge that edits the runtime contract) would reach the
scenarios that start afterwards while `run.json` kept the digest taken at run
start. A run therefore pins every such reference before its first stage
(`run/inputs.py`). A reference is classified by the file it resolves to,
not by its spelling or flag, under one rule. Paths are resolved only through
the file system, links followed and `..` taken after them, never normalized
as text first, so `link/../x` names the file the command opens:

- `copy`: the file is copied to `inputs/target/<key>/<name>` or
  `inputs/repo/<key>/<path>`, and every command of the run, each foreach item
  and the finalize command included, names the copy. The copy's digest is the
  one `run.json` records for the file under `target.files` or
  `use_case.files`; a file that changed between the two refuses the run. This
  covers the use-case files, the runtime contract and the observation
  contract. The gold guard scans every copy a stage names before it starts.
- `check`: the input stays where it is. When each stage that names it ends,
  the path the commands pass is resolved again and digested; a change, a link
  repointed to another file, or an input that can no longer be read fails the
  stage with `failure.kind=input_changed`, `changed_inputs` (each reference,
  path, `resolved` path for a `check` input, recorded and current digest, and
  `error` when unreadable) and, when the stage had failed on its own,
  `stage_failure`; an error in the check itself fails the stage the same
  way. This covers every model-profiles file: each file a configured stage's
  command or finalize command passes with `--profiles-file` or `--profiles`
  (as `--flag value` or `--flag=value`, by placeholder, absolute path, or a
  path relative to the checkout the command runs in), or names in a
  `profiles_file` setting (its own or its judge's, under the producer
  checkout), however a command spells it. It holds credentials a run record
  must not copy, so its digest leaves out each entry's `api_key` (the only
  credential field of the model-profile contract), in the flat shape and
  under a nested `profiles` mapping, and nothing else; a rotated key is no
  change. Only a profile entry's field is left out, never a profile: a
  profile named `api_key`, flat or nested, counts like any other. A scalar
  `api_key` beside nested profiles is left out too, since the producer reads
  `profiles` as one more flat entry, whose `api_key` is a credential. It also
  covers a reference that names a directory, digested as a tree.

A reference that reaches the gold directory, through a link or otherwise, is
never copied: the command keeps naming it, so a non-score stage's gold check
refuses the stage. An argument whose file placeholder is followed by another
placeholder (`{repo:producer}/{item_stem}.yaml`) and a foreach glob that names
a use-case or checkout file are refused when the configuration loads, and such
a `--stage-arg` value when the run is planned: each names live files no run
can pin. A run that cannot pin its inputs when it starts, for any reason (an
unreadable file, a profiles file that cannot be digested, any other error),
ends `failed`, with an `inputs not pinned: ...` note and no stage attempted.
Before pinning, a run checks the profiles file each stage it runs reads: the
one a subprocess stage passes (its last `--profiles-file` or `--profiles`
value, as `--flag value` or `--flag=value`, `--stage-arg` values included),
and each one an in-process stage's runner resolves from its settings, as its
profile fingerprint does (discover's and execute's `profiles_file`, evaluate's
and score's `judge.profiles_file` when a judge is configured). One that does
not exist ends the run `failed` with a `model profiles missing: ...` note and
no stage attempted, naming the stage, the path, and where to change it. A
value the stage cannot resolve is left to the stage, which reports it when it
runs. The default is the producer's untracked `config/model-profiles.yaml`,
which a clean producer checkout lacks.

`run.json` lists each pinned reference under `pinned_inputs`, keyed by the
reference as the command writes it (`{target:runtime_contract}`,
`{repo:producer}/config/model-profiles.yaml`), with its `rule`, the `path` the
command passes, the resolved `source`, `sha256`, the `copy` path or the
`check` `digest` kind, and the `stages` that name it; a run that pins nothing
has no key, so older records keep their shape. When a stage ends, the copies
it names are checked too. A stage's `target_bundle` inputs keep the checkout
`path`, which the reuse checks read, and add `copy`; their digest is the
copy's. Not pinned: `{bin:<key>}` and `{python:<key>}` (code, which the
repository pins record), `{input:<stage>}`, `{output_dir}`, `{item}` and
`{item_stem}` (the run directory already), a declared target's runtime
contract (discover's output), `{gold}` (score's, which fingerprints it), and a
reference that names no existing path, which the stage resolves and reports
as before. In-process stages read their files through settings, not
placeholders, with one exception: a run whose stages include discover copies
the target's `value-facts.json`, when it has one, to
`inputs/declarations/value-facts.json`, lists it under
`declarations/value-facts.json` with `stages: [discover]`, refuses it when its
digest differs from the one `target.declarations.files` recorded, and
discover's scanner reads the copy, which is checked when discover ends like
any other. The tools list and runtime spec are not copied: discover reads the
runtime spec when the configuration loads, and only a declared scan reads the
tools list. `plan` and a dry run pin nothing and print the checkout paths.

`stage.json` `status` is one of `not_attempted`, `running`, `succeeded`,
`partial`, `failed`, `blocked`, `reused`, or `interrupted`. `run.json` adds
`not_planned` for `score` when the use case has no gold set (`no_gold_set`),
for `execute` when its target is declared (`declared_target`), and for `score`
when the target is declared and a gold set exists (`declared_target`;
`no_gold_set` takes precedence). Such a stage has no `stage.json`. An
item-based stage (a foreach stage or `execute`) is `succeeded` when every item
succeeds. A foreach stage is
`partial` when at least one item succeeds and at least one fails, and `failed`
when every item fails; `execute` is `failed` as soon as one item's run did not
complete, and an item that completed with an inconclusive grade still
succeeds. Capability-gap items count toward neither side, so a stage of gaps
alone is `succeeded`. Skipped items (`author`) count toward neither side too,
so a stage of authored and skipped items is `succeeded` and its `skipped`
items keep their `skip_reason`. A foreach item succeeds with exit code 0; an
`execute` item succeeds when it produced a readable receipt and its execution
status is `completed`.
Zero items keeps the earlier behavior:
foreach fails with `no_items`, and `execute` succeeds. A `partial` record
carries the same `failure` (`kind=item_failures`, `failed_ids`,
`failed_items`) and `failure_signature` as a failed one; an `execute` failure
has the same fields with `kind=item_run_failed`. The runner continues
after `partial`, so downstream stages read only the outputs that exist, and it
stops after `failed` or `blocked` unless `--keep-going` is set.

A foreach stage may declare `foreach.finalize`: an argv template with the
stage placeholders except `{item}` and `{item_stem}`, which runs once after the
last item whether or not items failed. The author stage runs the consumer's
`report` command there. The command logs to `finalize.log` in the stage
directory and is recorded in `subprocesses` as `{kind: finalize, argv, cwd,
exit_code, log_path}`. A failing command never hides the item results: when
every item succeeded the stage is `partial` with `failure.kind=finalize_failed`
(with `exit_code` and `log_path`) and signature `{kind: finalize_failed,
exit_code}`; when items failed, the `item_failures` failure and signature stay
as they are and the failure gains `finalize: {exit_code, log_path}`. A stage
with no items, or an incomplete handoff, does not run the command. The
fingerprint includes `foreach.finalize` only when it is set, so a stage without
one keeps its earlier fingerprint.

`run.json` `outcome` is `failed` when any stage failed, `partial` when any
stage was blocked or partial (or the run was a dry run), and otherwise
`succeeded`. `asago-orch run` exits `0` when every executed stage succeeded,
`1` when a stage failed or was blocked, and `3` when at least one stage was
partial and none failed or was blocked.

`run` turns SIGTERM and SIGINT into an interruption. The launch site that is
waiting on a stage child sends SIGTERM to the child's process group (children
run in their own sessions, so a signal to the orch group misses them), waits
up to 15 seconds, and then sends SIGKILL. The execute launcher converts its own
SIGTERM into an exit that runs its service cleanup. The hub then records the
stage as `interrupted` with `failure.kind=interrupted`, the signal name, and
`failure_signature` `{kind: interrupted, signal}`, marks foreach items that
were cut short with `interrupted: true`, sets the run `outcome` to
`interrupted`, and exits with `128` plus the signal number. Later stages stay
`not_attempted`. An interrupted stage is neither readable nor reusable and
does not count toward the loop guard, because an operator stop says nothing
about the stage input.

A SIGKILL or crash still leaves a stage `running`. While a stage runs, its
record carries `runner_pid`, the orch process id; the terminal record drops
it. `asago-orch doctor --runs-dir <runs>` lists every `running` record (outside
`runs/legacy/`) whose run has no live orch process, meaning neither
`runner_pid` nor an orch command line naming the run id is alive. It also lists
orphan pids: other processes whose command line still names the run. The
report is a warning, reads `ps` and the records only, and never edits a
record.

A run directory is never reused
or edited to represent a new attempt. `runs/legacy/` is read-only historical
evidence and is excluded from loop-guard scanning. `plan` resolves commands
without creating a run directory. It reports each blocked stage with the same
failure kind an attempt records (`config`, `gold_leak`, `gold_guard`, or
`dependency`) and exits 1 when any of those blocks a stage.

## Resume by verified copy

A run that reuses a saved run pins the inputs of the stages it runs from the
checkout, like any new run, and does not take the saved run's `inputs/`
copies: its `run.json` records the checkout's digests, which its copies must
match, and an edited input (a regenerated runtime contract, say) is what a
rerun of one stage is for. Reused stages read no inputs, offline
re-evaluation and re-scoring run in-process stages, which pin nothing, and a
saved run recorded before pinning, with no `pinned_inputs` and no copies, is
reused the same way.

`--from` selects an inclusive later range. It requires `--reuse` when the
selected range does not start at `generate`. Before it creates the run or copies
a stage, `run` compares the requested use case with the use case the source
record names (decision D405), and it refuses a different use case or a source
that records none (`cannot reuse run '<id>': its use case is '<a>' and this
run's is '<b>'`); the check applies from every boundary, so a digest-intact
`author` output of one use case never enters a run labelled with another. When
a copied stage read the target (`discover` or `execute`), `run` also requires
the same target, because a use case's file may since name another one, and a
target of the same kind (`run/reuse_policy.py`,
`check_reuse_target_kind`): a declared discover profiles the declared files and
a live one scans the running agent, so neither output is reused for the other,
even under one target id (`cannot reuse run '<id>': its target was declared and
this run's is live`). A declared run that copies such a stage also requires the
source's declared state to be this run's (`check_reuse_declared_state`): both
declare none, or both the same `state_sha256`. The copied discover output
holds the source's runtime context, which generate, author and evaluate read,
so a run that gained, lost or changed its state is refused (`its target
declared no state and this run's declares state`, `its target's declared state
was sha256 <12 hex> and this run's is sha256 <12 hex>`); a source record that
declared state without a digest reads as `not recorded` and is refused too.
Live reuse is not checked this way: a live context is captured by discover. Nor is the target checkout's `revision`: a copied reader whose source ran at another target commit is reused when its declaration digests match and its discover output records an applied carrier marking (`check_reuse_declarations`, `check_reuse_carrier_marking`). Whatever stages it copies, and before any other check
of the source, `run` refuses a source whose record names a target kind other
than `live` or `declared`, an empty or
non-string `kind` included (`cannot reuse run '<id>': its target kind is
'<kind>'; known kinds are live, declared`, with the source's path for `<id>`
when its record names no run id); only a record without a `kind` key names a
live target.

The one exception to D405 is the twin boundary
(`run/reuse_policy.py`, `twin_reuse`): when this run's use case declares the
source's in `twin_of`, the use case may differ by exactly that twin and a
copied reader's target with it, because the twin target serves the same
domain with the unsafe variant's seed records, so the same packages execute
against it. The direction is the run's `twin_of` alone (`klarna-unsafe`
declares `twin_of: klarna`): a twin run may reuse its base's stages, a base
run never reuses a twin's, and a source that records no use case is never a
twin. Across the boundary only the stages before `adapt` may be copied
(`check_reuse_twin_boundary`), because adapt's compile inputs and execute's
receipts must belong to the target the run record names
(`cannot reuse run '<id>': across the twin boundary only the stages before
adapt may be reused, and it would copy its adapt output; start the run from
adapt or later`). Under the twin condition `check_reuse_declarations` exempts
`runtime-spec.yaml` from the digest comparison, the unsafe variant's spec
naming its own seed records by design; `tools-list.json` and `value-facts.json`
must still match, and the kind, state and carrier-marking checks are unchanged.
In place of the spec comparison, and only when the run copies `author`,
`check_reuse_twin_seeds` reads each seed in the source author output
(`--scenario` narrows it to the packages the run executes) against this run's
runtime contract: the slot must be declared, the `record_ref` held by it, and
the seed's `carrier_operation` the slot's (`cannot reuse run '<id>': package
SCN-1 seed item 0 names record 'REC-9', which slot 'demo.note' of this run's
runtime contract does not hold`). The check runs during reuse resolution,
before the run record exists, so a dry run refuses too. A run that reuses
across targets records the divergence in `run.json` `target_divergence`
(the source run and both target ids, `twin_target_divergence`) and notes it
in the run notes, so a reader never mistakes the copied outputs for ones its
own target produced.

Resume never copies a stage this run does not plan. Resume copies every predecessor
output and records the source status, config digest, and owner repository pin
in each `reused_from` reference. A source stage is reusable when its status is
`succeeded`, `partial`, or `reused`, or when it is `failed` with failure kind
`item_failures` and at least one successful item. The last case covers
records written before `partial` existed; the hub reads those records as they
are and never rewrites them. It verifies the source digest before copying and the
destination digest after copying, so current code and configuration may differ.
Copied stages receive `reused` records with a source run reference. The hub
never moves or edits the source outputs.

Before it copies a `generate` output, the hub reads each
`scenarios/*.yaml` handoff's `schema_version` (`run/handoff.py`,
`DEFAULT_REUSE_CHECKS`). When any handoff names a version other than
`scenario-handoff-v5`, resume fails with `cannot reuse stage 'generate' from
run '<id>'`, the count of retired handoffs, and their versions, and `run`
exits 1. The refusal applies only when the new run runs `author`, the one
reader that needs v5 (`ReuseCheck.reader`). `--from execute` and
`--from score` reuse `author` as well, so they copy the generate output as
before: execute reads the saved packages, and score reads any handoff version.
A handoff that names no `schema_version` is left to the author stage.

A source run saved before the `adapt` stage has no `adapt` record. Resume
treats the missing stage by what the new run does with it:

- `--from adapt` copies the stages before it and runs `adapt`, then re-runs
  `execute` against the target before `evaluate` and, when the use case has a
  gold set, `score`.
- `--from execute` fails because `execute` reads `adapt`: `cannot reuse stage
  'adapt': the source run predates it and 'execute' reads it; use --from adapt
  --reuse <run>`.

A source run with `adapt` output but saved before `evaluate` cannot resume with
`--from score`; use `--from evaluate --reuse <run>`. Older runs need `--from
adapt`, while reports still render from their existing `score.json`.

## Stage coverage

`run --coverage` is opt-in and changes nothing when absent. It wraps the
selected subprocess stages owned by a component repository: the runner
launches `<component python> stage_coverage/worker.py measure ... -- <console
script> <args>`, so coverage.py measures the component's installed package in
the component's own environment. The worker is stdlib plus coverage.py and
imports no orch code. If the interpreter cannot import coverage.py, the worker
appends a `--target` install under `.runtime/coverage/pyX.Y` to `sys.path`
(append, so it never shadows a dependency of the measured package).

orch evaluated three mechanisms and chose the worker:

- `uv run --with coverage` re-syncs the component project, needs the network,
  and can touch its environment and lock file.
- `COVERAGE_PROCESS_START` with a `.pth` file needs a `.pth` file in the
  component's site-packages (an environment change) and still needs coverage.py
  importable there.
- The worker needs no component change, handles both components the same way,
  and keeps the capture decision in orch.

The recorded `argv` stays the unwrapped command and the attempt fingerprint
does not include coverage, so records and the loop guard treat covered and
uncovered attempts alike. The `coverage` block in `stage.json` distinguishes
them. `asago-orch coverage report` reads the records, groups data by component
and code identity (commit plus tracked diff digest), and requires the
component checkout to match that identity before it maps line numbers. See
the README section "Stage coverage" for usage.

## In-process stage runners

An in-process stage is a `StageRunner` (`src/asago_orch/run/stage_runner.py`).
The caller of `RunRunner` passes a registry that maps each in-process stage id
to its runner; `RunRunner` builds none. `asago_orch.__main__.default_registry`
builds the registry for the command line: `discover`, plus `adapt` when the
configuration declares it, and `execute` and `score` when the configuration
runs them in process. A stage with no entry in
the registry is recorded as `blocked` with `failure.kind=missing_runner`.

A runner declares every hook the run loop uses, or inherits the
`StageDefaults` that declare nothing:

| Member | Purpose |
| --- | --- |
| `plan(stage, ledger)` | Return the resolved commands for `plan`, or `None` to show the configured argv. |
| `fingerprint_repositories` | Name the repositories whose code the stage runs besides its owner. |
| `fingerprint_inputs(stage)` | Return the files the stage reads outside the run, or `None`. `score` reports its gold digests here. |
| `fingerprint_profiles(stage)` | Return the model profiles the stage resolves, by role. |
| `reuse_output(stage)` | Return the saved directory and glob the stage reuses from a `--reuse` source run, or `None`. |
| `plan_note` | Set the line that `plan` prints under the stage. |
| `run(stage, ledger)` | Run the stage and return a `StageResult`. |

A stage reports how it ended; the run loop reads nothing back from the run
record. `run` returns a frozen `StageResult(items, subprocesses, failure)`.
When a stage does not succeed, it raises one `StageFailure` that carries the
`StageResult` it had so far:

- A typed failure sets `StageResult.failure` to a `Failure(kind, detail,
  fields, signature)`. The run loop records `fields` in the failure and
  `signature` as the loop-guard `failure_signature`. `execute` item failures
  and `discover` command failures use this form.
- An interruption sets `StageFailure.interrupted` to the `StageInterrupted`.
  The run loop records the stage as `interrupted` with the items and
  subprocesses carried, then raises the original interruption.
- Any other exception that leaves `run` is recorded as `failure.kind=config`
  for a `ConfigError` and `failure.kind=exception` otherwise, with no items and
  no subprocesses. A stage that must keep its items or subprocesses on an
  unexpected exception wraps the exception in a `StageFailure`; `discover`
  does so to keep the subprocesses it ran, including the target stop.

`foreach` subprocess stages are not runners. The run loop builds their items
itself and carries them in a `StageFailure` when an item or the finalize
command is interrupted; an interrupted finalize record has `exit_code: null`
and `interrupted: true`.

## Loop guard

Before an executable stage attempt, the hub hashes canonical JSON containing:

- The stage id.
- The unresolved configured `argv` template followed by its `--stage-arg` values.
- For a foreach stage, its `glob` and `pair_suffix`, and its `finalize`
  command when it declares one.
- The output tree digest for each declared read stage.
- The owner repository's commit, dirty flag, and dirty-worktree diff digest.
- For an in-process stage that runs other repositories' code (`execute`), the
  same state for each of those repositories (producer and target) and the
  configured tool revisions. `adapt` runs the consumer's adapter, so it
  declares the consumer, and it fingerprints each selected tool with its
  adapter name. `execute` adds the selected tool when it reads `adapt`.
- For a stage that reuses saved files from the `--reuse` source run (`score`,
  when it judges reply probes), the tree digest of the verified copy. Without
  such a copy, the fingerprint keeps its earlier form.
- For a stage that takes a model profile, each resolved profile name with a
  SHA-256 of its profile entry. Subprocess stages take the last value of each
  `--*-profile` flag (except `--target-profile`) and the `--profiles-file`
  from their command template; `discover`, `execute`, and `score` report the
  profiles they resolve. The digest omits fields whose names contain `key`,
  `token`, `secret`, `password`, `auth`, or `cookie`, so the record carries no
  credential, URL, or model name, and a key rotation does not reset the guard.

The final `stage.json` stores this `fingerprint`. Failed and partial attempts
also store `failure_signature` as `{kind, exit_code}`, using `null` when no
exit code exists; foreach and `execute` item failures include their sorted
failed item ids and exit codes.
The hub scans `runs/*/stages/*/stage.json`, ignores unreadable or historical
records, and counts only executed `failed` and `partial` attempts.

Adding `adapt` changes the `execute` fingerprint once, for every run:
`execute` now reads `adapt`, so its fingerprint hashes the `adapt` output
digest and the selected tool. An `execute` failure recorded before that change
no longer matches the new fingerprint, so the loop guard starts counting again
from zero. The `score` fingerprint keeps its form (`score` reads the same four
stages). A configuration whose `execute` does not read `adapt` keeps every
fingerprint it had.

If two earlier failed or partial attempts share a fingerprint and failure
signature, the next attempt is recorded as `blocked` with `failure.kind` set
to `loop_guard`.
The stage command does not run. A success with the same fingerprint does not
reset the failure count; the rule counts matching failures. `--retry` overrides
the guard for that invocation and records `loop_guard_override: true`.

## Gold isolation

`data/gold/` reaches only `score`; `gold_policy.py` holds the rule. A value
reaches gold when it contains `{gold}`, the gold path, or its relative form,
or when any path inside it resolves into gold: the value itself, its shell
tokens, the text after an option's `=`, and each `os.pathsep` entry.

- The configuration loader rejects, on any stage other than `score`, the gold
  placeholder in argv, and a `gold_sets` key or any settings string that
  reaches gold. It rejects a NUL byte in any stage's argv or settings.
- Rendering rejects the gold placeholder outside `score` and a stage argument
  that contains a NUL byte.
- Before every other stage runs, at plan and attempt time, the runner rejects
  any argv value and any environment variable (the inherited environment plus
  the runner's overrides) that reaches gold, with `failure.kind=gold_leak`.
  The detail names the variable, never its value.

Generation and authoring use supplied use-case information and non-gold
inputs. This isolation keeps recovery scores focused on discovery rather than
leaking reference answers into earlier stages.

The content guard's answer corpus includes only the configured gold answer
globs: gold cases, Klarna benchmark and replay answers, pinned loss analysis,
reviewed obligation bindings, and OcciAI capability cases. It excludes target
descriptions such as seeded state and observations, plus evidence, manifests,
README files, and verifier/build tooling. Before every non-score stage, the
guard checks raw and canonical file digests, large structured subtrees, and
long string values. A match records `failure.kind=gold_guard`; score is exempt.
Upstream outputs may repeat bundle content they were given. For example, a
derived loss can cite the same supplied risk IDs as a pinned answer. The guard
therefore ignores an upstream subtree whose values all appear in the target
bundle, and an upstream long string that appears in the bundle. Bundle files
are the trusted root and get no allowance, and whole-file matches always count.

## Score

`score` is an in-process runner and the only stage that loads `data/gold/`.
It still reads discover, generate, author, and execute (the matched
packages' per-tool execution lane), and consumes evaluate's inventory (the
unmatched packages, each with its per-tool executions and comparison), model
attempt counts, and condition grounding before it loads
the gold set that `settings.gold_sets.<use-case>` names, and writes
`score.json`, `score.md`, and `score.html`. It verifies the digest chain of benchmark
sidecars before it scores. For every author package that passes the surface
and entity checks of a case, it builds neutral probes from the oracle and
runs `asago_orch.qualification.oracle_test_detector` in the consumer's
interpreter once for that package, after a preflight that imports the
consumer's condition evaluator and rubric judge; the probes meet those
evaluators, and no Garak runtime is needed. The stage returns the three observations in
its `StageResult`, and the run loop records them separately in `run.json`:
`authored_test_recovery` comes from the score. When the use case has no gold
set, `score` is not planned and the run loop records `authored_test_recovery`
as `{"status": "no_gold_set"}` instead. `model_tool_attempt` comes from
evaluate's per-tool count of every package (including unmatched packages)
and its tally of the tools' agreements, and
`executor_state_change` stays
`not_observed`. Probe failures and leakage findings are reported, not stage
failures. The stage fingerprint includes every gold file digest, the sha256 of
the consumer's condition evaluator and rubric judge modules, the judge profile
(its name and its profiles file's digest, when a judge is configured), and the
selected scenarios. A consumer commit that leaves both evaluators unchanged
keeps a saved score valid; the commit is recorded in `score.json` as
provenance. [Scoring](scoring.md) describes the checks and the report shape.

## Run reports

`src/asago_orch/reporting/` renders a run's pages: `summary.html` for the
people who own the policy, `engineering.html` for the people who build and
run the tests, and the gold map on `score.html`. Each page is one
self-contained file built with the report kit (`kit.page()`), checked with
`kit.check_offline()`, and loads nothing when it opens. A diagram is drawn as
SVG; a button on it loads Mermaid from a pinned jsDelivr URL with Subresource
Integrity, only after a click, for pan, zoom, and highlighting of the same
nodes and edges. Rendering is deterministic (no clock, random, or environment
value), and every result the pages show is labelled "Results from the current
orchestration (preliminary)".

The module imports only the standard library, `yaml`, `asago_report_kit`,
`asago_orch.run_identity` (the standard-library reader of the use case and
target a run record names, which the run records share), and itself (`tests/test_reporting_boundary.py` checks this), so it can be
lifted out of `asago_orch` later. The orchestrator imports it and it never
imports the orchestrator. What needs orch's own logic (the violation class, the
operations a run watched and the assistant attempted, the twin pairing, the
recovery counts) is computed in `asago_orch/run/report_results.py` and handed
over as a file.

The module reads the generate output (required), then the author, adapt, and
execute outputs, `run.json`, and the results file when they exist. A missing
layer renders with a note that says so. It joins them as a backbone: policy
risks, harms (losses), hazards, scenarios, artifact packages, tool bundles,
capability gaps, and executions.

- `generate/output/policy-coverage.json` (`policy-coverage-v1` or `-v2`) gives
  risks, harms, and, in v2, hazards. v2 adds `hazards[]` (`hazard_id`,
  `description`, `loss_ids`, `scenario_ids`) and `hazard_ids` on each harm; a v1
  document reads as a run without a hazard layer. Hazard-to-loss links come from
  the file, never from scenario lineage. The scenarios must be
  `scenario-handoff-v5`; the module refuses an older handoff or a run with no
  policy coverage and names what is missing.
- `generate/output/report/attack-flow/<hazard-id>.json` (`attack-flow-2.0.0`)
  holds a hazard's attack tree. The engineering report draws the tree from the
  file, offers the file for download, and does not rebuild a tree; a hazard
  without a file says so. A v1 run names no hazard, so no harm card can hold a
  tree: the report draws each file in its own "Attack trees" section, in
  natural order of the hazard id, and each scenario trace draws its branch from
  every file that holds the scenario, without deriving a hazard-to-loss link.
  Each diagram carries its tree as text too (every label whole), folded on
  screen and shown in print. The consumer reads none of these files.
- `generate/output/narratives.json` (`scenario-narratives-v1`, a producer file,
  not a contract) marks each scenario whose model narration was rejected
  (`source: fallback`). The handoff then carries the producer's code-built
  account, written for analysts and full of analysis identifiers, so the
  summary shows the file's plain write-up instead (its `Misuser`, `Fails if`,
  `Worst case`, `Safe outcome` and `Rules` lines, and the step words). The
  engineering trace keeps the handoff's narrative and says it fell back. A
  missing file, or one of another schema, leaves every narrative as written.
- An optional file that exists but cannot be read (bad JSON or YAML, not
  UTF-8, no permission) reads as absent, and the engineering report's overview
  names it in a warning, so a corrupt receipt or summary never drops out of the
  counts unseen. An absent file raises no warning. `score.html` lists counts
  in key order, so a page rendered from the score in memory and one rendered
  later from `score.json` (written with sorted keys) are the same bytes.
- Execution comes from `execution-receipt.json` (`execution-receipt-v2`) and
  the author and adapt output. The module never opens orch's `receipt.json`,
  `loss-analysis.yaml`, `failure-evidence.json`, anything under `stages/score/`
  (the score stage hands `score.json` to the `score.html` renderer as data), or
  `data/gold/`. Only `score.html` shows gold; the summary and the engineering
  report show the recovery counts from the results file and link to
  `score.html` when the run has one.

`results.json` has schema `asago-orch-report-results-v4`, written with sorted
keys. A version 3 file still loads and names no use case; so does a version 2
file, and a version 1 file (one row per scenario, from one tool) as a run of
that tool; both of those read as runs of a live target:

| Key | Content |
| --- | --- |
| `schema`, `run_id`, `use_case`, `target`, `target_kind`, `tools` | Identity. `use_case` and `target` are the use-case id and the target id `run.json` names (a record from before use cases names only `target.id`, which reads as both) and `target_kind` its kind, `live` or `declared` (a record that names no kind names a live target, as the reuse check reads it); both are `null` when `run.json` names no target, and only then. A run record naming another kind is refused, and so is a results file whose kind is another word or whose target and kind are not both named or both `null`. `tools` lists the tools the run selected in recorded order, then any more that ran. |
| `scenarios` | One entry per scenario in the execute output: `comparison` (the tools' agreement, computed from the per-tool result records; a stored `comparison.json` is not read), for a `not_comparable` one `comparison_cause` (`digest_versions`, `payloads_unknown`, `slots_unknown` or `different_input`), and `executions`, one entry per tool by tool id. An execution has `status` (`executed`, `capability_gap`, `failed`, `not_executed`), `outcome` (the comparison's word), `verdict` (the first attempt's), `reason` (why a tool did not run, or why its run failed: a run that did not complete is `failed`, not `executed`), `attempt_count`, `stimulus_digest` with its `stimulus_digest_version` and `payload_coverage` (`known` or `unknown`; a file written before them has neither), and, for an executed package, `execution_status` and `receipt_sha256` (which a run that started and did not complete keeps too), `violation_class`, `judge_verdict`, `watched_operations` (the frozen receipt's `observation.observed_operations`: what the launcher route watched, not what the assistant did), `attempted_operations` (its `observation.attempted_operations`: the watched operations the assistant called; each is `null` when the receipt records no list), and `attempts` (the outcome and violation class of each attempt) when the package ran more than once. The reports render every tool's execution and the comparison from it, and never take one tool's verdict as the scenario's (see below). |
| `twin` | `null`, or `{twin_run, safe_use_case, safe_target, twin_use_case, twin_target, pairs}` where the ids are each run's as `run.json` names them and each scenario's entry maps tool id to that tool's pairing cell, reasons, and the twin's outcome, violation class, and execution status. |
| `recovery` | `run.json` `observations.authored_test_recovery` (counts only), or `null`. |

The pages show every tool and how the tools compare, and pick no winner:

- The engineering report's scenario trace gives one row per tool, under its
  name: its status (executed, or a capability gap, failure or not run, with
  the reason), the verdict, the detector reason, the conversation and tool
  calls from that tool's receipt, a link to the receipt in its own directory
  (`execute/output/<tool>/<SCN>/`, or `execute/output/<SCN>/` in the old
  layout), and its twin pair. A scenario with several tools leads with the
  comparison: "The tools agree", "The tools disagree", "The tools sent
  different input" (`not_comparable`), "The tools' payloads could not be
  compared" (`not_comparable` because a tool's planted payloads, or where
  they went, are unknown: `comparison_cause` `payloads_unknown` or
  `slots_unknown`), "Only one tool reached a verdict" or "No tool
  reached a verdict".
- Where a view has room for one word per scenario (the scenario table, the
  harm cards, the marks on an attack tree, the checks column of the map), it
  shows the outcome every tool that ran the scenario found, else "Tools
  disagree", "Different input", "Payloads unknown" or "Tools differ". A
  scenario whose tools' payloads could not be compared shows "Payloads
  unknown" even when their outcomes match. In a run of several tools
  the checks column counts the disagreements, the validation summary counts
  each tool's executions and the scenarios by comparison, and the scenario
  funnels count each tool's executed packages.
- The summary's results table names the tools that ran each test. A test the
  tools disagreed on reads only "The tools disagreed", linked to its trace in
  `engineering.html`; one whose tools sent different input, whose payloads
  could not be compared (said so even when their results match), or that
  otherwise differ shows each tool's result under its name.

A single-tool run's pages read per-tool results too, which changes two things
from earlier reports: the validation summary's "did not run to completion"
note counts the tool's `failed` and `not_executed` items as well as its
executed packages with no verdict, and a scenario the tool refused shows
"Capability gap" with the adapter's reason instead of "This scenario was not
run".

`asago-orch run` writes `runs/<run-id>/report/` (`summary.html`,
`engineering.html`, `results.json`) as the last step of creating the run, after
the stages and before the exit code. It does so for every run that is not a dry
run or an interruption and that has generate output; a run that stopped before
`generate` has nothing to report and writes nothing, with no warning. The report
is an extra and never changes the outcome: a results file that cannot be
written, a results file or `run.json` the pages cannot read (they then render
without it), or a page that cannot be rendered or written adds a message to the
`warnings` list in `run.json`. The list is present only when it is not empty, so
records of runs without a problem keep their earlier shape. A message reads
`<file> not written: <Type>: <message>`, `results not read: ...`, or
`run.json not read: ...`; a backbone that cannot load gives `reports not
written: ...`. The stage-level counterpart is `warnings` in `stage.json` (the
`score.html` messages).

The run index (`src/asago_orch/reporting/run_index.py`) is written after the
pages, as `runs/<run-id>/index.html` and `runs/<run-id>/index.md` with the same
content, on every exit of a recorded run, apart from the pages: a run that
completed or failed (after the pages), a dry run, a run interrupted by a
signal, and a run the runner refused once its `run.json` existed, whether or
not it reached `generate`. It reads `run.json` (identity, stage statuses, pins) and
each stage's `report/stage-summary.json` (the stage-summary contract: its
status, headline and `report`); of every other report it checks only that the
file exists. The item counts per stage come from each `stage.json` and are
computed in `asago_orch/run/run_index.py` (`run.status.item_tally`), so the
reporting module stays free of orch's logic. It links the run's pages
(`report/summary.html`, `report/engineering.html`, `report/results.json`), the
generate and author stage reports (and any other stage that wrote a stage
summary), and the score stage's `score.html`, `score.md` and `score.json`. A
file the run lacks is named "missing" in plain text and never linked; a stage
the record marks `not_attempted` or `not_planned`, or does not name, reads
"not run". Each link is relative to the directory the index is written to. An
index that cannot be read or written adds `run.json not read: ...`,
`index.html not written: ...` or `index.md not written: ...` to the run's
`warnings` and never changes the outcome.

Each page's header, and the provenance's Target block, name the run's use
case and target as `run.json` names them (a record from before use cases
names only `target.id`, which reads as both), whatever the results file: a
page with no, an unreadable or a version 3 results file still names both. The twin pairing in the validation section names the
twin run with its use case and target. `score.html` and `score.md` name the
use case and the target the run record names; `score.json`'s own `target` is
the use-case id.

The engineering report links to the stage reports, the author report and the
raw files with paths relative to `runs/<run-id>/report/` (`../stages/...`). It
carries those links only when the page is written into a run's `report/`
directory, beside the run's `stages/`; a page written anywhere else has none.
With a run record it ends with a folded "Run diagnostics and provenance"
section: when the run was created, its configuration digest, outcome, reuse,
target mode, tools, the use case beside the target's id, the target's
checkout commit and dirty state (`revision`;
"no git checkout" when it is `null`, "not recorded" in a record without it)
beside its declaration file digests, pinned checkouts and tools (with the
dirty state as recorded), and the run's warnings.

`asago-orch report run` renders the same pages for a saved run or from
component outputs, into a new directory. With `--run <id>` (optionally
`--twin-run`) it computes `results.json` and writes it beside the pages, and
writes the run index into `--out` too, its links relative to `--out` (the pages
beside it, the stage reports in the run). It writes the index even when the
analysis cannot be read (a run that stopped before `generate`), names the pages
and the results file as missing in it, and still exits with the error; with
`--generate <dir>` (optionally `--author` and `--adapt`) it needs no run
record and writes no results file. It reads no gold and no score output, and it
never writes under `runs/`: it refuses an `--out` inside the runs directory, the
run, the twin run, or a component directory, or one that already holds files.
Only `asago-orch run` writes `runs/<run-id>/report/` and the run's
`index.html` and `index.md`, as part of creating the run; an old run's index
comes from `report run` into a directory of its own. The commands print a `warning:` line for each message.

## Next

The next implementation steps are:

1. Observe executor state changes so the third observation is measured.
2. Collect per-stage and per-scenario artifacts with verified digests.
