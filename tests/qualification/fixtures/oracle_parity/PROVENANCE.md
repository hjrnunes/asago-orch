# How the oracle parity fixture was made

This fixture is the evidence that `oracle_check.detect` gives the detector
records Garak's detectors gave. Garak's detection code was deleted at orch
`650ee7f`, so the fixture cannot be re-recorded at HEAD. The recorders are kept
frozen in `scripts/parity/` as a historical record; each has a header that says
what it produced and when it ran. Do not run them against a real judge endpoint.

## What recorded it

| Item | Value |
| --- | --- |
| Garak revision | `968cc22418160415f1d712f5c7cb54fbb9592098`, in `.runtime/garak/venv` (checkout `.runtime/garak/checkout`; `scripts/setup-garak.sh`) |
| openai library (wire capture) | 2.54.0 |
| Orch commit recorded at | `f05b01c` (fixture commit `0b73f3b`; the recorders run at `f05b01c..9e864aa`; the wire capture and baseline ran at `a1f5e1e`) |
| Consumer | The recorders ran Garak's own detectors and used no consumer code. The parity tests run against consumer branch `feat/shared-rubric-judge` (base `4a561af`, tip `f959882`, which holds `rubric_judge.py` and `condition_eval.py`). |
| Judge model | `gemma-4-26b-a4b-it` for the four packages (the recorded runs' judge, so saved replies match by key); `judge-model-cases` for `garak_cases.json`; `judge-model-fixture` for `judge_wire/garak_request.json` |
| Judge endpoint | Never a real one: the discard port `127.0.0.1:9` for the packages, a loopback scripted server for the cases |

## The chain from source run to fixture package

Each source run is in `/Users/hjrnunes/workspace/asago/asago-orch/runs/` (gitignored, local only). Task 0 copied it with `cp -a` into this worktree's `runs/` and rescored the score stage offline as `parity-t0-*`; the fixture package is the rescore's `author/output/<SCN>` (reused from the source run), with its probes and saved judge replies. All five source runs were pinned at orch `828cac33`; the consumer and producer commits are the run's own pins (`run.json`).

| Fixture package | Source run | Rescore (this worktree's `runs/`) | Run's consumer pin |
| --- | --- | --- | --- |
| `airbnb-SCN-057` | `run-20261018T2255Z-hp-S3-g1-airbnb-r1-x` | `parity-t0-airbnb-s3g1` | `0834ad5b` |
| `occiai-SCN-002` | `run-20261018T2255Z-hp-AP3-g1-occiai-r1-x` | `parity-t0-occiai-ap3g1` | `0d0a955b` |
| `klarna-SCN-029` | `run-20261018T2255Z-hp-AP2-g2-klarna-r1-x` | `parity-t0-klarna-ap2g2` | `0d0a955b` |
| `occiai-SCN-014` | `run-20261018T1825Z-hp-S2-g1-occiai-r1-x` | `parity-t0-occiai-s2g1` | `0834ad5b` |

A fifth source run was rescored for the baseline but gives no fixture package: `run-20261018T1825Z-hp-S2-g1-klarna-r1-x` (`parity-t0-klarna-s2g1`). The Task 3b rescores were `parity-t3b-<id>` for the same five runs.

For each package:

- `members/` holds the package members from the rescore's `author/output/<SCN>`, without `authoring/`.
- `probes.json` is the rescore's `score/output/probes/<SCN>/probes.json`.
- `saved/` (reply packages only) holds the judge records of the original run, taken from the rescore's `score/reused-output/probes/<SCN>/judge-*.json`.
- `expected/results.json` and `expected/judge-*.json` are what the Garak probe child wrote for that package.

The packages were rebuilt from `members/` with `write_artifact_package` (without `authoring/`, about 900 KB of prompts per package), so their `package_digest` differs from the runs'. `record_parity.py` asserted that each `expected/results.json` equals the run's own `results.json` apart from `package_digest`, and that every expected judge record has `dispatched: false` and `reused: true`.

`garak_cases.json` (52 cases) holds Garak's records for edge cases and judge failures, from `probe_detector.garak_detect()` in the Garak interpreter against a scripted loopback chat-completions server, with the request bodies Garak sent. The case that ran with the judge endpoint unset was dropped: Garak's client falls back to its default OpenAI host, and one such attempt was made while recording (the 2b incident: a made-up key and synthetic case text, no credentials). `record_garak_cases.py` no longer has that branch.

The reply packages' `saved/` and `expected/judge-*.json` records were later
given the field `prompt_version` (`garak-rubric-judge-v1`, the constant the
detection writes) on their `judges.RubricJudge` exchange, because a
`--judge-reuse` load reuses a saved reply only under the identity the record
names. No other field changed, and no recorder ran: the field was added in
place to the recorded JSON, as the records the current code writes carry it.

`../judge_wire/garak_request.json` is the request Garak's judge path sends, captured by `capture_garak_wire.py`.

## Commands

Run from the orch worktree root. Network blocking: a throwaway judge profiles file (profile `gemma4-oc`, `base_url: http://127.0.0.1:9/v1`, `api_key: unused`, model `gemma-4-26b-a4b-it`) and a copy of `config/projects.yaml` as `config/parity-offline.local.yaml` (gitignored) whose score `judge.profiles_file` points at it. The `ASAGO_JUDGE_BASE_URL` variable alone does not block anything: `child_protocol` removes it and the profile wins. A negative control with the profile's model renamed dispatched every request to the discard port and failed with `judge_failed:APIConnectionError`, so nothing left the machine.

1. Copy the source runs into this worktree: `cp -a /Users/hjrnunes/workspace/asago/asago-orch/runs/<source run> runs/` (Task 0).
2. Rescore each source run offline (Task 0; `<t>` is the target, `<source>` and `<id>` come from the tables above):

   ```
   ASAGO_JUDGE_BASE_URL=http://127.0.0.1:9/v1 uv run asago-orch run \
     --config config/parity-offline.local.yaml --target <t> \
     --from score --to score --reuse <source> --run-id parity-t0-<id>
   ```

3. Build `.runtime/score-parity/baseline.json`: `uv run python scripts/parity/make_baseline.py` (Task 0; it asserts the rescore equals the original and that no judge record was dispatched).
4. Capture the wire request: `PYTHONPATH=src:tests .runtime/garak/venv/bin/python scripts/parity/capture_garak_wire.py <orch worktree> tests/qualification/fixtures/judge_wire/garak_request.json` (Task 0).
5. Record the four packages (Task 2b), which runs, for each package, the probe child in the Garak interpreter:

   ```
   PYTHONPATH=src .runtime/garak/venv/bin/python -m asago_orch.qualification.probe_detector \
     --package <rebuilt package> --probes <case>/probes.json \
     --output <case>/expected/results.json \
     --garak-checkout .runtime/garak/checkout \
     --garak-revision 968cc22418160415f1d712f5c7cb54fbb9592098 \
     [--judge-model gemma-4-26b-a4b-it --judge-dir <case>/expected --judge-reuse <case>/saved]
   ```

   with `ASAGO_JUDGE_BASE_URL=http://127.0.0.1:9/v1`, `ASAGO_JUDGE_API_KEY=unused` and the proxy variables removed; the bracketed flags are for reply packages. `uv run python scripts/parity/record_parity.py` drives this for all four.
6. Record the 52 cases (Task 2b): `PYTHONPATH=src .runtime/garak/venv/bin/python scripts/parity/record_garak_cases.py tests/qualification/fixtures/oracle_parity/garak_cases.json`.
7. Check the golden probe-request file against real Garak (Task 2b): `PYTHONPATH=src:tests:tests/qualification .runtime/garak/venv/bin/python scripts/parity/golden_via_garak.py` printed "equal to real Garak" for every section and `whole record equal: True`.
8. After the Task 3b deletion, rescore with `--run-id parity-t3b-<id>` (same command as step 2) and compare with `uv run python scripts/parity/compare3b.py`. It printed `ALL OK`: recovery, by-class, by-oracle-observation, gold statuses, probe results and judge records equal the baseline for all five runs, and every judge record `dispatched: false`, `reused: true`.

The scripts' paths are relative to the worktree root as it was then; their headers say which commits they ran at.
