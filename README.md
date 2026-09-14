# asago-orch

Campaign orchestration for the Asago adversarial-evaluation pipeline.

One campaign drives three separately versioned repositories end to end:

| Repository | Role |
| --- | --- |
| [`asago-scenario-generator`](../../redhat/hjrnunes/asago-scenario-generator) | Producer. Discovers an MCP target profile and generates source-pinned scenarios and an execution bundle. |
| [`asago-artifact-generator`](../../redhat/hjrnunes/asago-artifact-generator) | Consumer. Verifies a bundle and compiles target-facing Garak cases. |
| [`mini-agents`](../mini-agents) | System under test. Six MCP SSE servers plus an OGX Responses runtime, graded through a JSON ledger. |

A campaign answers one question: for this target, which scenarios generated,
which compiled, which ran, and what did the target's ledger do?

## Status

Scaffold only. The repository holds the environment, the layout, and the
[orchestration design](docs/orchestration-design.md). No campaign code exists
yet.

## Setup

```bash
uv sync
uv run pytest
```

asago-orch orchestrates the other repositories by invoking their commands in
their own environments. It does not share a virtual environment with them: each
is a separate distribution with its own lock file. All four repositories share a
Python floor of 3.11, so no interpreter barrier remains.

## Documentation

- [`docs/orchestration-design.md`](docs/orchestration-design.md) — pipeline
  stages, ownership boundary, cross-repository contracts, runtime topology,
  and the proposed campaign ledger.
