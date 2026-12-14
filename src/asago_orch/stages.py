"""Run the chain of standalone CLIs into a fixed run-directory layout."""

from __future__ import annotations

import inspect
import json
import re
import shlex
import shutil
import sys
import time
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import yaml

from . import export_select, garak_runner, proc
from .garak_runner import AdaptiveConfig, parse_adaptive
from .proc import (
    AUTHOR_WORKERS_ENV,
    GENERATE_WORKERS_ENV,
    ProcessGroup,
    RuntimeEnv,
    format_elapsed,
    run_captured,
    worker_count,
)

STAGES = ("map", "analyse", "generate", "author", "export", "execute", "report")
LAYOUT = {
    "map": "01-risks",
    "analyse": "02-analysis",
    "generate": "03-scenarios",
    "author": "04-packages",
    "export": "05-garak-scenarios",
    "execute": "06-garak-reports",
    "report": "07-report",
}
TOOLS = {
    "policy_mapper": ["asago-policy-mapper", "extract"],
    "stpa": ["asago-stpa"],
    "scenario_generator": ["asago-scenario-generator", "generate"],
    "artifact_generator": ["asago-artifact-generator"],
    "garak": ["python", "-m", "garak"],
    "report": ["asago-report"],
}
STRATEGIES = garak_runner.STRATEGIES
EXIT_FAILED, EXIT_REFUSED = 1, 3


@dataclass(frozen=True)
class RunContext:
    """What one run owns: the environment captured at entry and its child processes."""

    env: RuntimeEnv
    group: ProcessGroup


def _env(ctx: RunContext | None) -> RuntimeEnv:
    return ctx.env if ctx else RuntimeEnv.from_environ()


class StageError(Exception):
    """A stage could not do its work; the run stops with an error."""


class Refused(Exception):
    """A producer refused to go on (typed exit); the run stops cleanly."""


def load_config(path: Path) -> dict:
    path = Path(path)
    cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    base = path.parent
    for key in (
        "use_case",
        "tools",
        "target_profile",
        "target_observations",
        "runtime_contract",
        "protected_data",
    ):
        if cfg.get(key):
            cfg[key] = str(base / cfg[key])
    for key in ("policy", "supporting"):
        cfg[key] = [str(base / p) for p in cfg.get(key) or []]
    garak = cfg.setdefault("garak", {})
    if garak.get("deployment"):
        garak["deployment"] = str(base / garak["deployment"])
    return cfg


def _argv(cfg: dict, tool: str, stage: str, *tail) -> list[str]:
    """Tool command (overridable under `commands`), then tail, then `args[stage]`."""
    cmd = cfg.get("commands", {}).get(tool, TOOLS[tool])
    cmd = shlex.split(cmd) if isinstance(cmd, str) else list(cmd)
    extra = (cfg.get("args") or {}).get(stage) or []
    return cmd + [str(t) for t in tail] + [str(a) for a in extra]


def _label(log: Path) -> str:
    stage = next((s for s, d in LAYOUT.items() if d == log.parent.name), log.parent.name)
    return stage if log.stem == stage else f"{stage} ({log.stem})"


def _call(
    argv: list[str], log: Path, quiet: bool = False, ctx: RunContext | None = None
) -> tuple[int, str, str]:
    log.parent.mkdir(parents=True, exist_ok=True)
    try:
        done = run_captured(
            argv,
            _label(log),
            log.parent,
            quiet_heartbeat=quiet,
            group=ctx.group if ctx else None,
            heartbeat=ctx.env.heartbeat_seconds if ctx else None,
        )
    except OSError as exc:
        log.write_text(f"$ {shlex.join(argv)}\n{exc}\n", encoding="utf-8")
        return 127, "", str(exc)
    log.write_text(
        f"$ {shlex.join(argv)}\nexit {done.returncode}\n--- stdout\n{done.stdout}"
        f"\n--- stderr\n{done.stderr}",
        encoding="utf-8",
    )
    return done.returncode, done.stdout, done.stderr


def _need(cfg: dict, *keys: str) -> None:
    missing = [k for k in keys if not cfg.get(k)]
    if missing:
        raise StageError(f"the run config needs: {', '.join(missing)}")


def _dir(out: Path, stage: str) -> Path:
    d = out / LAYOUT[stage]
    d.mkdir(parents=True, exist_ok=True)
    return d


def _map(cfg: dict, out: Path, ctx: RunContext | None = None) -> dict:
    _need(cfg, "policy")
    d = _dir(out, "map")
    argv = _argv(cfg, "policy_mapper", "map", *cfg["policy"], "--output", d)
    rc, _, _ = _call(argv, d / "map.log", ctx=ctx)
    produced = d / "risk-extraction.json"
    if rc or not produced.exists():
        raise StageError(f"map failed (exit {rc}); see {d / 'map.log'}")
    shutil.copyfile(produced, d / "risks.json")
    return {}


def _analyse(cfg: dict, out: Path, ctx: RunContext | None = None) -> dict:
    _need(cfg, "use_case")
    risks = out / LAYOUT["map"] / "risks.json"
    if not risks.exists():
        raise StageError(f"{risks} is missing; start at `map` or provide it")
    d = _dir(out, "analyse")
    tail = ["analyse", "--out", d, "--use-case", cfg["use_case"], "--risks", risks]
    if cfg.get("tools"):
        tail += ["--tools", cfg["tools"]]
        tail += ["--tools-completeness", cfg.get("tools_completeness", "complete")]
    for doc in cfg.get("supporting", []):
        tail += ["--supporting", doc]
    rc, _, _ = _call(_argv(cfg, "stpa", "analyse", *tail), d / "analyse.log", ctx=ctx)
    analysis = d / "analysis.json"
    if not analysis.exists():
        raise StageError(f"analyse wrote no analysis.json (exit {rc})")
    doc = json.loads(analysis.read_text(encoding="utf-8"))
    adequacy = (doc.get("run") or {}).get("adequacy")
    handoff = (doc.get("handoff") or {}).get("status")
    if adequacy != "adequate" or handoff == "blocked":
        raise Refused(f"analysis refused: adequacy={adequacy}, handoff={handoff}")
    if rc:
        raise StageError(f"analyse failed (exit {rc}); see {d / 'analyse.log'}")
    argv = _argv(cfg, "stpa", "validate", "validate", analysis)
    rc, _, _ = _call(argv, d / "validate.log", ctx=ctx)
    if rc:
        raise StageError(f"analysis.json has issues; see {d / 'validate.log'}")
    return {"adequacy": adequacy, "handoff": handoff}


def _generate(cfg: dict, out: Path, ctx: RunContext | None = None) -> dict:
    analysis = out / LAYOUT["analyse"] / "analysis.json"
    if not analysis.exists():
        raise StageError(f"{analysis} is missing; start at `analyse` or provide it")
    d = _dir(out, "generate")
    tail = ["--analysis", analysis, "--output-dir", d]
    for key in ("target_profile", "target_observations", "runtime_contract"):
        if cfg.get(key):
            tail += ["--" + key.replace("_", "-"), cfg[key]]
    given = (cfg.get("args") or {}).get("generate") or []
    if not any(str(a).split("=")[0] == "--max-workers" for a in given):
        workers = worker_count(
            cfg.get("generate_workers"),
            GENERATE_WORKERS_ENV,
            env_value=_env(ctx).generate_workers,
        )
        tail += ["--max-workers", workers]
    argv = _argv(cfg, "scenario_generator", "generate", *tail)
    rc, _, _ = _call(argv, d / "generate.log", ctx=ctx)
    if rc == 3:
        raise Refused("generate refused the analysis (exit 3); see test-work-ledger.json")
    if rc == 4:
        raise Refused("generate found nothing to realise (exit 4)")
    if rc:
        raise StageError(f"generate failed (exit {rc}); see {d / 'generate.log'}")
    return {}


def _analytical(doc) -> bool:
    assessment = ((doc or {}).get("observation") or {}).get("assessment") or {}
    return assessment.get("disposition") == "analytical_only"


def _duplicate_of(doc) -> str | None:
    dedup = doc.get("deduplication") if isinstance(doc, Mapping) else None
    if not isinstance(dedup, Mapping) or dedup.get("status") != "duplicate":
        return None
    canonical = dedup.get("duplicate_of")
    return canonical.strip() or None if isinstance(canonical, str) else None


def handoff_skip_reason(doc: Mapping) -> dict | None:
    """The result record for a handoff that needs no authoring, else None. Duplicate wins."""
    if not isinstance(doc, Mapping):
        return None
    if canonical := _duplicate_of(doc):
        return {
            "status": "skipped",
            "reason": "duplicate",
            "duplicate_of": canonical,
            "package": None,
        }
    if _analytical(doc):
        return {
            "status": "skipped",
            "reason": "analytical_only",
            "package": None,
            "review_status": None,
        }
    return None


def analytical_only(handoff: Path) -> bool:
    """True when the producer published the handoff as not executable (no test to author)."""
    return _analytical(yaml.safe_load(handoff.read_text(encoding="utf-8")))


def duplicate_of(handoff: Path) -> str | None:
    """The canonical scenario id when the producer marked the handoff a duplicate."""
    return _duplicate_of(yaml.safe_load(handoff.read_text(encoding="utf-8")))


def _blocked_findings(blocked: Path) -> str:
    """One line per unresolved requirement of a blocked plan: `name: reason`."""
    try:
        plan = json.loads(blocked.read_text(encoding="utf-8")).get("plan") or {}
    except (OSError, ValueError, AttributeError):
        return ""
    lines = [
        f"{u.get('name') or 'requirement'}: {str(u.get('reason') or '')[:240]}".rstrip(": ")
        for u in plan.get("unresolved_requirements") or []
        if isinstance(u, dict)
    ]
    return "; ".join(lines)[:1000]


def _authored(d: Path, scn: str) -> str | None:
    """Status of a finished, non-failed earlier result whose package (if any) is still there."""
    try:
        result = json.loads((d / f"{scn}.result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    status = result.get("status") if isinstance(result, dict) else None
    if status not in ("accepted", "rejected", "skipped"):
        return None
    if status == "accepted" and result.get("package") and not Path(result["package"]).is_dir():
        return None
    return status


def _author_one(cfg: dict, d: Path, handoff: Path, ctx: RunContext | None = None) -> str:
    scn = handoff.stem
    skip = handoff_skip_reason(yaml.safe_load(handoff.read_text(encoding="utf-8")))
    if skip:
        (d / f"{scn}.result.json").write_text(json.dumps(skip, indent=2), encoding="utf-8")
        return "skipped"
    observed = ["--target-observations", cfg.get("target_observations")]
    argv = _argv(
        cfg, "artifact_generator", "author", "generate", handoff,
        "--target-profile", cfg["target_profile"],
        "--runtime-contract", cfg["runtime_contract"],
        "--profile", cfg["author_profile"],
        "--output-dir", d, "--task-id", scn,
        *(observed if cfg.get("target_observations") else []),
    )  # fmt: skip
    rc, stdout, stderr = _call(argv, d / f"{scn}.log", quiet=True, ctx=ctx)
    result = {"status": "failed", "package": None, "review_status": None}
    for line in reversed(stdout.splitlines()):
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            result.update(parsed)
            break
    result.update(exit_code=rc, findings=stderr.strip()[-1000:])
    if result["status"] == "blocked" and not result["findings"]:
        result["findings"] = _blocked_findings(d / f"{scn}.blocked.json")
    (d / f"{scn}.result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result["status"]


def _author(cfg: dict, out: Path, ctx: RunContext | None = None) -> dict:
    _need(cfg, "target_profile", "runtime_contract", "author_profile")
    handoffs = sorted((out / LAYOUT["generate"] / "scenarios").glob("*.yaml"))
    if not handoffs:
        raise StageError("no scenario handoffs under 03-scenarios/scenarios/")
    d = _dir(out, "author")
    env = _env(ctx)
    force = str(cfg.get("author_force") or env.author_force)
    force = force.strip().lower() in ("1", "true", "yes")
    statuses = {} if force else {h.stem: _authored(d, h.stem) for h in handoffs}
    statuses = {scn: s for scn, s in statuses.items() if s}
    todo = [h for h in handoffs if h.stem not in statuses]
    workers = worker_count(
        cfg.get("author_workers"), AUTHOR_WORKERS_ENV, env_value=env.author_workers
    )
    interval, start = env.heartbeat_seconds, time.monotonic()
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        futures = {pool.submit(_author_one, cfg, d, h, ctx): h.stem for h in todo}
        pending = set(futures)
        while pending:
            _, pending = wait(pending, timeout=interval if interval > 0 else None)
            if pending:
                done = len(handoffs) - len(pending)
                print(
                    f"[orch] stage=author {done}/{len(handoffs)} done "
                    f"({min(workers, len(pending))} running, "
                    f"{format_elapsed(time.monotonic() - start)} elapsed)",
                    file=sys.stderr,
                    flush=True,
                )
        for future, scn in futures.items():
            statuses[scn] = future.result()
    except BaseException:
        pool.shutdown(wait=False, cancel_futures=True)
        (ctx.group if ctx else proc.DEFAULT_GROUP).stop_all()
        raise
    finally:
        pool.shutdown(wait=True)
    counts: dict[str, int] = {}
    for handoff in handoffs:
        status = statuses[handoff.stem]
        counts[status] = counts.get(status, 0) + 1
    return {"outcomes": counts}


def accepted_packages(out: Path) -> list[Path]:
    """Package directories that authoring accepted (or that predate a result file)."""
    root = out / LAYOUT["author"]
    found = []
    for manifest in sorted(root.glob("*/manifest.json")):
        result = root / f"{manifest.parent.name}.result.json"
        status = json.loads(result.read_text())["status"] if result.exists() else "accepted"
        if status == "accepted":
            found.append(manifest.parent)
    return found


def _export(cfg: dict, out: Path, ctx: RunContext | None = None) -> dict:
    if not (out / LAYOUT["author"]).is_dir():
        raise StageError("04-packages/ is missing; start at `author` or provide it")
    limit = cfg.get("max_per_cell", 0)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise StageError("max_per_cell must be an integer >= 0")
    d = _dir(out, "export")
    shutil.rmtree(d / export_select.CAPPED, ignore_errors=True)
    counts = {"exported": 0, "capability_gap": 0, "error": 0}
    for package in accepted_packages(out):
        scn = package.name
        target = d / f"{scn}.yaml"
        for stale in (target, d / f"{scn}.gap.json", d / f"{scn}.error.txt"):
            stale.unlink(missing_ok=True)
        tail = ["export-scenario", package, "--out", target]
        if cfg.get("protected_data"):
            tail += ["--protected-data", cfg["protected_data"]]
        argv = _argv(cfg, "artifact_generator", "export", *tail)
        rc, stdout, stderr = _call(argv, d / f"{scn}.export.log", ctx=ctx)
        if rc == 0:
            counts["exported"] += 1
        elif rc == 3:
            (d / f"{scn}.gap.json").write_text(stdout, encoding="utf-8")
            counts["capability_gap"] += 1
        else:
            (d / f"{scn}.error.txt").write_text(f"exit {rc}\n{stderr}", encoding="utf-8")
            counts["error"] += 1
    profile = export_select.find_profile(cfg.get("target_profile"), out)
    ledger = out / LAYOUT["generate"] / "test-work-ledger.json"
    summary = export_select.apply(d, ledger, profile, limit)
    if summary.capped_count:
        counts["capped"] = summary.capped_count
    return counts


_KEY_HINT = (
    "Set OPENAI_API_KEY; any non-empty placeholder such as OPENAI_API_KEY=unused "
    "suffices for an unauthenticated local gateway."
)


def _adaptive(cfg: dict, env: RuntimeEnv | None = None) -> AdaptiveConfig | None:
    """The garak.adaptive settings when adaptive attempts are on, checked up front."""
    try:
        adaptive = parse_adaptive((cfg.get("garak") or {}).get("adaptive"))
    except ValueError as exc:
        raise StageError(str(exc)) from exc
    if adaptive and adaptive.attacker_model_type == "openai.OpenAICompatible":
        env = env or RuntimeEnv.from_environ()
        if not env.openai_compatible_api_key:
            raise StageError("adaptive attacker needs OPENAICOMPATIBLE_API_KEY in the environment")
    return adaptive


def _execute(cfg: dict, out: Path, ctx: RunContext | None = None) -> dict:
    source = out / LAYOUT["export"]
    if not source.is_dir():
        raise StageError("05-garak-scenarios/ is missing; start at `export` or provide it")
    deployment = (cfg.get("garak") or {}).get("deployment")
    if not deployment:
        raise StageError("the run config needs: garak.deployment")
    base = yaml.safe_load(Path(deployment).read_text(encoding="utf-8")) or {}
    env = _env(ctx)
    adaptive = _adaptive(cfg, env)
    cmd = _argv(cfg, "garak", "execute")
    codes, reports = {}, []
    for scenario in sorted(source.glob("*.yaml")):
        target = _dir(out, "execute") / scenario.stem
        codes[scenario.stem] = garak_runner.run_scenario(
            cmd,
            base,
            scenario,
            target,
            adaptive,
            group=ctx.group if ctx else None,
            heartbeat=env.heartbeat_seconds,
        )
        reports.append((target / f"{scenario.stem}.report.jsonl").exists())
        if not reports[0] and len(reports) == 1:  # no report from the first scenario
            log = target / "garak.log"
            text = log.read_text(encoding="utf-8") if log.exists() else ""
            if not env.openai_api_key.strip() or re.search(
                r"OPENAI_API_KEY|ValueError|KeyError", text
            ):
                raise StageError(
                    f"garak wrote no report for {scenario.stem}; see {log}. {_KEY_HINT}"
                )
    if reports and not any(reports):
        raise StageError(
            f"garak wrote no report for any scenario; see garak.log in {_dir(out, 'execute')}/*/"
        )
    return {"exit_codes": codes}


def _report(cfg: dict, out: Path, ctx: RunContext | None = None) -> dict:
    from . import summary  # imported here: summary imports LAYOUT from this module

    summary.write(out)  # asago-report reads summary.json beside the stage directories
    d = _dir(out, "report")
    name = cfg.get("target_name") or (cfg.get("report") or {}).get("target_name")
    tail = ["--run-dir", out, "--out-dir", d] + (["--target-name", name] if name else [])
    rc, _, _ = _call(_argv(cfg, "report", "report", *tail), d / "report.log", ctx=ctx)
    if rc:
        raise StageError(f"report failed (exit {rc}); see {d / 'report.log'}")
    return {
        f: n for f, n in (("html", "report.html"), ("markdown", "report.md")) if (d / n).exists()
    }


FUNCS = {
    "map": _map, "analyse": _analyse, "generate": _generate,
    "author": _author, "export": _export, "execute": _execute, "report": _report,
}  # fmt: skip


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def initial_run_state(state: Mapping, selected: tuple[str, ...]) -> dict:
    """The state a run starts from; a stop recorded by a stage this run does not execute holds."""
    stopped = state.get("stopped")
    keep = stopped if stopped and stopped.get("stage") not in selected else None
    return {**state, "stages": dict(state.get("stages") or {}), "stopped": keep}


def advance_run_state(
    state: Mapping, stage: str, outcome: Mapping, started_at: str, finished_at: str | None
) -> dict:
    """A new run state with `stage` set to `outcome`; the input is not modified.

    No `finished_at` marks the stage as still running. A failed or refused outcome records
    `stopped`; any other outcome leaves the existing `stopped` as it was.
    """
    record = {**outcome, "started_at": started_at}
    if finished_at is not None:
        record["finished_at"] = finished_at
    new = {**state, "stages": {**(state.get("stages") or {}), stage: record}}
    if outcome.get("status") in ("failed", "refused"):
        new["stopped"] = {"stage": stage, "reason": outcome["reason"]}
    return new


def _invoke(fn, cfg: dict, out: Path, ctx: RunContext) -> dict:
    # Stage functions replaced by two-argument callables must keep working.
    if "ctx" in inspect.signature(fn).parameters:
        return fn(cfg, out, ctx=ctx)
    return fn(cfg, out)


def run(
    cfg: dict, out: Path, first: str = "map", last: str = "report", env: RuntimeEnv | None = None
) -> int:
    """Run stages first..last. Returns 0, 3 (clean refusal stop) or 1 (failure)."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    status_file = out / "run.json"
    state = json.loads(status_file.read_text()) if status_file.exists() else {}
    selected = STAGES[STAGES.index(first) : STAGES.index(last) + 1]
    state = initial_run_state(state, selected)
    code = 0
    with ProcessGroup() as group:
        ctx = RunContext(env or RuntimeEnv.from_environ(), group)
        for name in selected:
            started = _now()
            state = advance_run_state(state, name, {"status": "running"}, started, None)
            status_file.write_text(
                json.dumps(state, indent=2), encoding="utf-8"
            )  # summary reads it
            try:
                outcome = {"status": "ok", **_invoke(FUNCS[name], cfg, out, ctx)}
            except (Refused, StageError) as exc:
                refused = isinstance(exc, Refused)
                outcome = {"status": "refused" if refused else "failed", "reason": str(exc)}
                code = EXIT_REFUSED if refused else EXIT_FAILED
            state = advance_run_state(state, name, outcome, started, _now())
            if code:
                break
    status_file.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return code
