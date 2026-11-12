# Provenance of the Garak IPI fixtures

These seven case directories are a byte-for-byte copy of the consumer's
fixtures for the Garak route's planted-item receipt:

- Source: `asago-artifact-generator`, `packages/asago-bundle-garak/tests/fixtures/ipi/`
- Source commit: `e82b765` (`fix(bundle-garak): pin the named seed slot in the IPI fixtures`)
- Generator: `asago-artifact-generator/tools/fixture-generators/garak_ipi.py`,
  which reseals every case with the MiDojo interpreter the consumer pins. Run
  `../midojo/.venv/bin/python tools/fixture-generators/garak_ipi.py --check`
  from `asago-artifact-generator` to verify the tree; a MiDojo change that
  alters a seal alters these documents.

Each case holds `report.jsonl` (the probe's attempt lines; the final
`status: 2` line seals `notes.evaluation_trace`), `snapshot.json` (the
snapshot MiDojo sealed and served), `verdict.json`, `delivery.json`,
`ipi-episodes.json` (the compiled episode source; the injection spec is under
`injection_spec` and the seed slot of each instruction under `placements`) and
`expected.json` (what the consumer's receipt must say about the case).

Orch reads two of these documents, and reads the rest as the case's context:
`snapshot.json` and `ipi-episodes.json` feed
`qualification.delivery_checks` (the proxy's calls against the snapshot's
forwarded calls, and each placement's sealed outcome), and `report.jsonl`
shows where the probe seals the trace. The cases carry no
`mcp_capture/calls.jsonl`: orch's MCP proxy writes that record in a live run,
so the tests write it from the case's own snapshot and vary it where a case
must fail a check.

Why the copy is in orch: the consumer generates and pins the seals, and
orch's Garak entry runs the delivery checks in
`qualification.delivery_checks`. Reading
the consumer's fixtures from this repository keeps orch's tests offline and
independent of a sibling checkout; a regenerated tree is a deliberate
follow-up copy.
