import json
import sys
from pathlib import Path

import pytest
import yaml

STUB = Path(__file__).parent / "stub.py"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A config, a behaviour file and a call log for the stub tools."""
    behaviour = tmp_path / "behaviour.json"
    log = tmp_path / "calls.log"
    log.touch()
    monkeypatch.setenv("STUB_CFG", str(behaviour))
    monkeypatch.setenv("STUB_LOG", str(log))

    def stub(name):
        return [sys.executable, str(STUB), name]

    (tmp_path / "deploy.yaml").write_text(
        yaml.safe_dump({"plugins": {"target_type": "openai.OpenAIResponsesGenerator"}})
    )
    cfg_path = tmp_path / "run.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "policy": ["policy.md"],
                "use_case": "use_case.md",
                "target_profile": "tp.json",
                "runtime_contract": "rc.json",
                "author_profile": "p",
                "garak": {"deployment": "deploy.yaml"},
                "commands": {
                    "policy_mapper": stub("mapper"),
                    "stpa": stub("stpa"),
                    "scenario_generator": stub("generator"),
                    "artifact_generator": stub("artifact"),
                    "garak": stub("garak"),
                    "report": stub("report"),
                },
            }
        )
    )

    class Env:
        config = cfg_path
        out = tmp_path / "run"

        @staticmethod
        def behave(**kw):
            behaviour.write_text(json.dumps(kw))

        @staticmethod
        def calls():
            return log.read_text().splitlines()

    Env.behave()
    return Env
