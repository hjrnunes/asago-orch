import os
import subprocess
import sys
import time

import pytest

from asago_orch import proc


def py(code):
    return [sys.executable, "-c", code]


def test_heartbeat_goes_to_stderr_only(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv(proc.HEARTBEAT_ENV, "0.05")
    (tmp_path / "a.txt").write_text("x")
    done = proc.run_captured(py("import time; time.sleep(0.4); print('out')"), "generate", tmp_path)
    captured = capsys.readouterr()
    assert done.stdout == "out\n" and done.returncode == 0
    assert captured.out == ""
    assert "[orch] stage=generate still running (0m00s elapsed, 1 files in" in captured.err


def test_zero_disables_heartbeat(monkeypatch, capsys):
    monkeypatch.setenv(proc.HEARTBEAT_ENV, "0")
    proc.run_captured(py("import time; time.sleep(0.2)"), "map")
    assert capsys.readouterr().err == ""


def test_invalid_value_falls_back_to_default(monkeypatch, capsys):
    monkeypatch.setenv(proc.HEARTBEAT_ENV, "soon")
    assert proc.heartbeat_seconds() == proc.DEFAULT_HEARTBEAT
    assert "invalid" in capsys.readouterr().err


def test_format_elapsed():
    assert proc.format_elapsed(5) == "0m05s"
    assert proc.format_elapsed(240) == "4m00s"
    assert proc.format_elapsed(3720) == "1h02m00s"


def test_large_output_is_captured_exactly(monkeypatch):
    monkeypatch.setenv(proc.HEARTBEAT_ENV, "0.05")
    code = (
        "import sys\n"
        "sys.stdout.write('o' * 300000 + '\\nend-o\\n')\n"
        "sys.stderr.write('e' * 300000 + '\\nend-e\\n')\n"
        "sys.exit(7)"
    )
    done = proc.run_captured(py(code), "author")
    assert done.stdout == "o" * 300000 + "\nend-o\n"
    assert done.stderr == "e" * 300000 + "\nend-e\n"
    assert done.returncode == 7


def test_keyboard_interrupt_terminates_child(monkeypatch, tmp_path):
    monkeypatch.setenv(proc.HEARTBEAT_ENV, "0.05")
    pidfile = tmp_path / "pid"
    code = f"import os, time; open({str(pidfile)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    real = subprocess.Popen.communicate

    def interrupt(self, *a, **kw):
        deadline = time.time() + 10
        while not pidfile.exists() or not pidfile.read_text():
            assert time.time() < deadline
            time.sleep(0.01)
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess.Popen, "communicate", interrupt)
    with pytest.raises(KeyboardInterrupt):
        proc.run_captured(py(code), "execute")
    monkeypatch.setattr(subprocess.Popen, "communicate", real)
    pid = int(pidfile.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
