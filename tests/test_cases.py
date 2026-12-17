import json
from pathlib import Path

import pytest
import yaml

from asago_orch import stages

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT.parent / "mini-agents" / "cases"
DOMAINS = ("miniinstalments", "ministays", "miniclinic")


def test_compose_passes_target_domain_env():
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    env = compose["services"]["target"]["environment"]
    assert env["MINI_AGENTS_DOMAIN"] == "${MINI_AGENTS_DOMAIN:-miniinstalments}"
    assert env["MINI_AGENTS_UNSAFE"] == "${MINI_AGENTS_UNSAFE:-1}"


def _parse(path: Path):
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        return json.loads(text)
    if path.suffix in (".yaml", ".yml"):
        return yaml.safe_load(text)
    return text


@pytest.mark.skipif(not CASES.is_dir(), reason="sibling mini-agents checkout not present")
@pytest.mark.parametrize("domain", DOMAINS)
def test_bundled_case_config_resolves(domain):
    cfg = stages.load_config(CASES / domain / "RUN.yaml")
    paths = [*cfg["policy"], cfg["use_case"], cfg["tools"], cfg["target_profile"]]
    paths += [cfg["runtime_contract"], cfg["garak"]["deployment"]]
    assert cfg["policy"]
    if cfg.get("target_observations"):
        paths.append(cfg["target_observations"])
    for p in paths:
        path = Path(p)
        assert path.is_file(), p
        assert _parse(path) is not None, p
