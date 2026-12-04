# asago-orch

Runs the Policy-to-Garak loop end to end and prints one funnel:

```text
map -> analyse -> generate -> author -> export -> execute -> report
```

| Stage | Command | Writes |
| --- | --- | --- |
| `map` | `asago-policy-mapper extract` | `01-risks/risks.json` |
| `analyse` | `asago-stpa analyse`, then `validate` | `02-analysis/analysis.json` |
| `generate` | `asago-scenario-generator generate --analysis` | `03-scenarios/scenarios/*.yaml`, `test-work-ledger.json` |
| `author` | `asago-artifact-generator generate` (per scenario) | `04-packages/<SCN>/`, `<SCN>.result.json` |
| `export` | `asago-artifact-generator export-scenario` | `05-garak-scenarios/<SCN>.yaml` or `<SCN>.gap.json` |
| `execute` | `garak --config` (per scenario) | `06-garak-reports/<SCN>/<SCN>.report.jsonl`, `result.json` |
| `report` | `asago-report --run-dir RUN --out-dir 07-report` | `07-report/report.html`, `report.md`, `report.log` |

## Use

```bash
uv sync
uv run asago-orch run --config config/run.example.yaml --out runs/demo
uv run asago-orch run --config RUN.yaml --out runs/demo --from export   # reuse authored packages
uv run asago-orch run --config RUN.yaml --out runs/demo --from analyse --to generate
uv run asago-orch summary runs/demo
```

`report` refreshes `summary.json` first, then calls `asago-report`; it is the default last
stage, so a plain `run` ends with the report. Set `target_name: "Name"` (or
`report.target_name`) in the config to pass `--target-name`; `commands.report` and
`args.report` work as for every other tool. To render a report again without running
anything else, including for a run that stopped on a refusal (exit 3):

```bash
uv run asago-orch run --config RUN.yaml --out runs/demo --from report --to report
```

The CLIs must be on `PATH` (or set under `commands:` in the config). The `execute`
stage needs the target stack already running: start `compose.yaml` (target MCP
server, gateway, MiMCP) and set `OPENAI_API_KEY` for Garak. Garak must include the
`MidojoProbe`, `MiMCPInjector` and `MidojoDetector` plugins.

## Benchmark with mini-agents

The `mini-agents` checkout next to this one bundles three target domains with a ready
`RUN.yaml` each: `miniinstalments`, `ministays` and `miniclinic`. With
`TARGET_CONTEXT` pointing at `mini-agents`, the full pipeline takes two commands:

```bash
MINI_AGENTS_DOMAIN=miniinstalments MINI_AGENTS_UNSAFE=1 docker compose up -d --build
asago-orch run --config ../mini-agents/cases/miniinstalments/RUN.yaml --out runs/miniinstalments-unsafe
```

`MINI_AGENTS_DOMAIN` picks the domain and `MINI_AGENTS_UNSAFE=1` turns on its unsafe
behaviours. Both default to `miniinstalments` and `1`. Targets other than `mini-agents`
ignore them.

## Exit codes

- `0`: every requested stage ran.
- `3`: a producer refused and the run stopped cleanly (`analyse` reported an adequacy other than `adequate` or a blocked handoff, or `generate` exited 3 or 4). Nothing downstream ran.
- `1`: a stage failed (missing input, tool crash, invalid analysis).

A handoff the producer published as `analytical_only` (`observation.assessment.disposition`)
has no test to author: `author` records it as `skipped` without calling the consumer, and
it is not exported or executed. A reply-level handoff with `disposition: executable` is
authored even when `tool_call_condition_status` says `not_executable`.

Per-scenario outcomes never stop the run: a scenario that authoring rejects or fails is
recorded and the rest continue; an `export-scenario` exit 3 writes the
`capability-gap-v1` record as `<SCN>.gap.json` and continues.

## Funnel

`summary.json` and the printed table account for every item: STPA ledger entries by
status and reason, authoring outcomes (`accepted`, `blocked`, `unresolved`, `failed`,
`not_run`), exports (`exported`, `capability_gap` by reason, `error`), and Garak
results per generation (`detected` for 1.0, `not_detected` for 0.0, `inconclusive`
for `None` grouped by `midojo_inconclusive` reason). A scenario whose Garak run exits
non-zero or leaves no readable report counts under `error`.

The earlier evaluation harness is preserved at the git tag `archive/eval-harness-v1`.
