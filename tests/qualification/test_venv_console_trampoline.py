"""A venv console script that uv wrote as a /bin/sh trampoline keeps its identity.

uv writes a console script as a ``/bin/sh`` trampoline, not a
``#!<python>`` shebang, when the venv's interpreter path is too long for a
shebang line. The shell then execs the interpreter on the script, so the
process's command changes after its identity is captured. The launcher runs
such a script through its venv's interpreter instead; every other command
starts as written, and the identity check stays exactly as strict.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

from asago_orch.config import TargetEndpoint
from asago_orch.qualification import safe_lifecycle
from asago_orch.qualification.frozen_live_dispatch import SafeOnlyLifecycle
from asago_orch.qualification.safe_lifecycle import (
    SafeService,
    launch_command,
    select_free_port,
    verify_persisted_identity,
)
from asago_orch.qualification.target_launch import TargetLaunch

# Directories that make a venv's interpreter path longer than any shebang line
# uv writes (127 bytes on Linux, 512 on macOS).
LONG_PARTS = ("d" * 100,) * 6

# What uv writes for an interpreter it can name in place.
_UV_HEADER = "#!/bin/sh\n'''exec' {interpreter} \"$0\" \"$@\"\n' '''\n"
# What uv writes in a relocatable venv (``uv venv --relocatable``).
UV_RELOCATABLE_HEADER = (
    "#!/bin/sh\n"
    '\'\'\'exec\' "$(dirname -- "$(realpath -- "$0")")"/\'python\' "$0" "$@"\n'
    "' '''\n"
)

# A gateway that serves on the port its config names until it is stopped.
SERVING_OGX = """\
# -*- coding: utf-8 -*-
import re
import socket
import sys

config = open(sys.argv[2], encoding="utf-8").read()
port = int(re.search(r"^  port: (\\d+)$", config, re.M).group(1))
server = socket.socket()
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(("127.0.0.1", port))
server.listen()
while True:
    server.accept()[0].close()
"""


def _shell_quoted(value: str) -> str:
    """Quote ``value`` as uv does: one quoted word, ``'`` as ``'"'"'``."""

    return "'" + value.replace("'", "'\"'\"'") + "'"


def uv_header(interpreter: str | Path) -> str:
    return _UV_HEADER.format(interpreter=_shell_quoted(str(interpreter)))


def _venv(root: Path) -> Path:
    venv = root / ".venv"
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True
    )
    return venv


@pytest.fixture
def long_venv(tmp_path: Path) -> Path:
    """A real venv under a path too long for its interpreter's shebang line."""

    root = tmp_path.joinpath(*LONG_PARTS) / "checkout"
    root.mkdir(parents=True)
    return _venv(root)


def _script(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def _target(root: Path) -> TargetLaunch:
    endpoint = TargetEndpoint(
        agent_url="http://127.0.0.1:8321/v1",
        mcp_url="http://127.0.0.1:{port}/sse",
        port=8888,
        start=("{python}", "-m", "mini_agents", "--port", "{port}"),
    )
    return TargetLaunch("klarna", endpoint, root, Path(sys.executable))


def _gateway_lifecycle(root: Path, state_dir: Path) -> tuple[SafeOnlyLifecycle, int]:
    config = root / "ogx-config.yaml"
    config.write_text("connectors: []\n", encoding="utf-8")
    gateway_port = select_free_port()
    lifecycle = SafeOnlyLifecycle(
        state_dir=state_dir,
        target=_target(root),
        gateway_config_source=config,
        gateway_port=gateway_port,
        target_port=select_free_port(excluded=(gateway_port,)),
    )
    return lifecycle, gateway_port


@contextlib.contextmanager
def _stopped_at_exit(lifecycle: SafeOnlyLifecycle, started: dict):
    """Stop the started service through cleanup, or kill it when cleanup refuses."""

    try:
        yield
    finally:
        cleanup = lifecycle.cleanup([started["identity"]])
        if cleanup["status"] != "completed":
            with contextlib.suppress(ProcessLookupError):
                os.kill(started["pid"], signal.SIGKILL)
            safe_lifecycle.wait_for_stopped_process(started["pid"])


def test_a_gateway_whose_ogx_is_a_uv_trampoline_starts_and_verifies(
    long_venv: Path, tmp_path: Path
) -> None:
    root = long_venv.parent
    python = long_venv / "bin" / "python"
    ogx = _script(long_venv / "bin" / "ogx", uv_header(python) + SERVING_OGX)
    lifecycle, port = _gateway_lifecycle(root, tmp_path / "state")

    started = lifecycle.start("gateway", port)
    with _stopped_at_exit(lifecycle, started):
        lifecycle.wait_for_readiness("gateway", port)
        verified = lifecycle.verify("gateway", port)

    assert len(f"#!{python}\n") > 512
    assert started["identity"]["command"].startswith(f"{python} {ogx} run ")
    assert verified["status"] == "verified"
    assert verified["listener_pid"] in (None, started["pid"])


def test_a_shell_script_that_execs_after_launch_still_fails_verification(
    long_venv: Path, tmp_path: Path
) -> None:
    root = long_venv.parent
    go = tmp_path / "go"
    # Not uv's trampoline: it waits for ``go``, then execs the venv's python.
    _script(
        long_venv / "bin" / "ogx",
        "#!/bin/sh\n"
        f"while [ ! -e {_shell_quoted(str(go))} ]; do sleep 0.05; done\n"
        f"exec {_shell_quoted(str(long_venv / 'bin' / 'python'))} "
        "-c 'import time; time.sleep(60)'\n",
    )
    lifecycle, port = _gateway_lifecycle(root, tmp_path / "state")

    started = lifecycle.start("gateway", port)
    with _stopped_at_exit(lifecycle, started):
        assert started["identity"]["command"].startswith("/bin/sh ")
        assert lifecycle.verify("gateway", port)["status"] == "verified"
        go.write_text("")
        deadline = time.monotonic() + 10
        while safe_lifecycle.capture_process_identity(started["pid"])[
            "command"
        ].startswith("/bin/sh "):
            assert time.monotonic() < deadline, "the script never exec'd"
            time.sleep(0.05)
        with pytest.raises(RuntimeError, match="safe identity verification failed"):
            lifecycle.verify("gateway", port)


def test_a_uv_trampoline_launches_through_the_interpreter_it_names(
    long_venv: Path,
) -> None:
    python = long_venv / "bin" / "python"
    ogx = _script(long_venv / "bin" / "ogx", uv_header(python) + "pass\n")

    assert launch_command((str(ogx), "run", "c.yaml")) == (
        str(python),
        str(ogx),
        "run",
        "c.yaml",
    )


def test_a_relative_uv_trampoline_resolves_against_the_service_cwd(
    long_venv: Path, tmp_path: Path
) -> None:
    root = long_venv.parent
    python = long_venv / "bin" / "python"
    _script(long_venv / "bin" / "ogx", uv_header(python) + "pass\n")
    command = (".venv/bin/ogx", "run")

    assert launch_command(command, cwd=root) == (str(python), *command)
    assert launch_command(command, cwd=tmp_path) == command


def test_a_relocatable_uv_trampoline_launches_through_its_own_venv_python(
    long_venv: Path,
) -> None:
    ogx = _script(long_venv / "bin" / "ogx", UV_RELOCATABLE_HEADER + "pass\n")

    assert launch_command((str(ogx), "run")) == (
        str(Path(os.path.realpath(ogx)).parent / "python"),
        str(ogx),
        "run",
    )


def test_a_uv_trampoline_with_a_quoted_path_names_the_unquoted_interpreter(
    tmp_path: Path,
) -> None:
    venv = _venv(tmp_path / "it's a checkout")
    python = venv / "bin" / "python"
    ogx = _script(venv / "bin" / "ogx", uv_header(python) + "pass\n")

    assert "'\"'\"'" in ogx.read_text(encoding="utf-8")
    assert launch_command((str(ogx),)) == (str(python), str(ogx))


def _unchanged(long_venv: Path, header: str) -> bool:
    ogx = _script(long_venv / "bin" / "ogx", header + "pass\n")
    command = (str(ogx), "run")
    return launch_command(command) == command


def test_a_generic_shell_command_starts_as_written(long_venv: Path) -> None:
    command = ("/bin/sh", "-c", f"exec {long_venv}/bin/python -c pass")

    assert launch_command(command) == command
    assert launch_command(("ogx", "run")) == ("ogx", "run")
    assert launch_command(()) == ()


@pytest.mark.parametrize(
    "header",
    [
        pytest.param(
            '#!/bin/sh\nexec \'{python}\' "$0" "$@"\n', id="plain-exec-script"
        ),
        pytest.param(
            "#!/bin/sh\necho hi\n'''exec' '{python}' \"$0\" \"$@\"\n' '''\n",
            id="command-before-the-exec",
        ),
        pytest.param(
            "#!/bin/sh\n'''exec' '{python}' \"$0\" \"$@\"; echo hi\n' '''\n",
            id="command-after-the-exec",
        ),
        pytest.param(
            "#!/bin/sh\n'''exec' {python} \"$0\" \"$@\"\n' '''\n",
            id="unquoted-interpreter",
        ),
        pytest.param(
            "#!/bin/sh\n'''exec' '{python}' \"$@\"\n' '''\n", id="script-not-passed"
        ),
        pytest.param(
            "#!/bin/bash\n'''exec' '{python}' \"$0\" \"$@\"\n' '''\n",
            id="another-shell",
        ),
        pytest.param(
            "#!/bin/sh\n'''exec' '{python}' \"$0\" \"$@\"\n", id="no-python-close"
        ),
    ],
)
def test_a_shell_script_that_is_not_uv_s_trampoline_starts_as_written(
    long_venv: Path, header: str
) -> None:
    python = str(long_venv / "bin" / "python")

    assert _unchanged(long_venv, header.replace("{python}", python))


def test_a_trampoline_whose_interpreter_is_outside_its_venv_starts_as_written(
    long_venv: Path, tmp_path: Path
) -> None:
    other = _venv(tmp_path / "other")

    assert _unchanged(long_venv, uv_header(other / "bin" / "python"))
    assert _unchanged(long_venv, uv_header(sys.executable))
    assert _unchanged(long_venv, uv_header(long_venv / "bin" / ".." / "python"))
    assert _unchanged(long_venv, uv_header(long_venv / "bin" / "missing-python"))


def test_a_trampoline_naming_another_program_in_its_venv_starts_as_written(
    long_venv: Path,
) -> None:
    other = _script(long_venv / "bin" / "tool", "#!/bin/sh\n")

    assert _unchanged(long_venv, uv_header(other))
    assert _unchanged(long_venv, uv_header(long_venv / "bin" / "activate"))


def test_a_trampoline_outside_a_venv_starts_as_written(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    python = bin_dir / "python"
    python.symlink_to(sys.executable)
    ogx = _script(bin_dir / "ogx", uv_header(python) + "pass\n")

    assert launch_command((str(ogx),)) == (str(ogx),)


_KLARNA = SafeService(name="klarna", port=8888, start=("ogx",), stop=("identity",))


def _identity(command: str, **fields: object) -> dict[str, object]:
    return {
        "pid": 4321,
        "ppid": 1,
        "owner": "me",
        "command": command,
        "cwd": "/checkout",
        "start_time": "Wed Oct 28 23:00:00 2026",
        "exists": True,
        **fields,
    }


def _verify(tmp_path: Path, stored: dict, current: dict) -> str:
    safe_lifecycle._write_json_atomic(
        tmp_path / "klarna" / "process-identity.json",
        {"service": "klarna", "port": 8888, "pid": 4321, "identity": stored},
    )
    result = verify_persisted_identity(
        _KLARNA, state_dir=tmp_path, current_identity=lambda _pid: current
    )
    return result["status"]


SHELL = "/bin/sh /v/bin/ogx run c.yaml --insecure"
INTERPRETER = "/v/bin/python /v/bin/ogx run c.yaml --insecure"


@pytest.mark.parametrize(
    "current",
    [
        pytest.param(_identity(INTERPRETER), id="shell-exec-d-the-interpreter"),
        pytest.param(_identity("/bin/sh -c sleep 60"), id="another-shell-command"),
    ],
)
def test_a_shell_process_that_changed_its_command_does_not_verify(
    tmp_path: Path, current: dict
) -> None:
    assert _verify(tmp_path, _identity(SHELL), current) == "identity_mismatch"


@pytest.mark.parametrize(
    "current",
    [
        pytest.param(
            _identity("/v/bin/python /v/bin/ogx run other.yaml --insecure"),
            id="argv",
        ),
        pytest.param(_identity(INTERPRETER, cwd="/elsewhere"), id="cwd"),
        pytest.param(
            _identity(INTERPRETER, start_time="Wed Oct 28 23:00:01 2026"),
            id="start-time",
        ),
    ],
)
def test_an_interpreter_launched_service_still_needs_every_field_to_match(
    tmp_path: Path, current: dict
) -> None:
    stored = _identity(INTERPRETER)

    assert _verify(tmp_path, stored, dict(stored)) == "verified"
    assert _verify(tmp_path, stored, current) == "identity_mismatch"


def _console_script_wheel(directory: Path) -> Path:
    info = "demo_cli-0.1.dist-info"
    files = {
        "demo_cli/__init__.py": "def main():\n    pass\n",
        f"{info}/METADATA": "Metadata-Version: 2.1\nName: demo-cli\nVersion: 0.1\n",
        f"{info}/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: test\n"
            "Root-Is-Purelib: true\nTag: py3-none-any\n"
        ),
        f"{info}/entry_points.txt": "[console_scripts]\ndemo = demo_cli:main\n",
    }
    wheel = directory / "demo_cli-0.1-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
        record = "".join(f"{name},,\n" for name in [*files, f"{info}/RECORD"])
        archive.writestr(f"{info}/RECORD", record)
    return wheel


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is not installed")
def test_uv_writes_the_trampoline_these_tests_reproduce(tmp_path: Path) -> None:
    root = tmp_path.joinpath(*LONG_PARTS) / "checkout"
    root.mkdir(parents=True)
    environment = {
        **os.environ,
        "UV_CACHE_DIR": str(tmp_path / "uv-cache"),
        "UV_OFFLINE": "1",
        "UV_PYTHON_DOWNLOADS": "never",
        "UV_NO_CONFIG": "1",
    }
    for key in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT"):
        environment.pop(key, None)
    venv = root / ".venv"
    python = venv / "bin" / "python"
    for command in (
        ["uv", "venv", "--quiet", "--python", sys.executable, str(venv)],
        [
            "uv",
            "pip",
            "install",
            "--quiet",
            "--python",
            str(python),
            str(_console_script_wheel(tmp_path)),
        ],
    ):
        subprocess.run(command, check=True, cwd=tmp_path, env=environment)
    demo = venv / "bin" / "demo"

    assert demo.read_text(encoding="utf-8").startswith(uv_header(python))
    assert launch_command((str(demo),)) == (str(python), str(demo))
