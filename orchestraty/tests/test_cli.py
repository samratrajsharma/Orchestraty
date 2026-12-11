import os
import subprocess
import sys
from pathlib import Path

import pytest

from orchestraty import __version__
from orchestraty.cli import main

PACKAGE_ROOT = Path(__file__).resolve().parents[1]


def test_version_flag_prints_the_version(capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"orch {__version__}"


def test_no_arguments_prints_help_and_succeeds(capsys):
    assert main([]) == 0
    assert "usage: orch" in capsys.readouterr().out


def test_unknown_argument_fails():
    with pytest.raises(SystemExit) as exit_info:
        main(["--no-such-flag"])
    assert exit_info.value.code == 2


def test_runs_as_a_module():
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    result = subprocess.run([sys.executable, "-m", "orchestraty", "--version"], cwd=PACKAGE_ROOT,
                            capture_output=True, text=True, env=env, timeout=60)
    assert result.returncode == 0
    assert result.stdout.strip() == f"orch {__version__}"


def test_a_record_that_cannot_be_read_is_one_line_not_a_traceback(tmp_path, capsys):
    state = tmp_path / "state"
    state.mkdir()
    (state / "record.sqlite").write_bytes(b"GARBAGE!" * 512)
    for argv in (["status"], ["status", "--json"], ["findings", "--all"], ["events"]):
        assert main(argv) == 1, argv
        err = capsys.readouterr().err
        assert err.startswith("orch: the record ") and "cannot be read (file is not a database)" in err, err
        assert err.endswith("; orch doctor says what to do\n") and err.count("\n") == 1


def test_a_pipe_gets_utf_8_and_a_terminal_keeps_its_encoding():
    from helpers import piped
    from orchestraty.cli import safe_output
    text = "wt " + chr(0x65E5) + chr(0x672C) + " " + chr(0xFFFD) + chr(10)
    pipe, terminal, terminal_err = piped(), piped(tty=True), piped(tty=True)
    safe_output(((pipe, "replace"), (terminal, "replace"), (terminal_err, "backslashreplace")))
    for stream in (pipe, terminal, terminal_err):
        stream.write(text)
        stream.flush()
    assert pipe.buffer.getvalue() == text.encode("utf-8")
    assert terminal.encoding == "cp1252" and terminal.buffer.getvalue() == text.encode("cp1252", "replace")
    assert terminal_err.buffer.getvalue() == text.encode("cp1252", "backslashreplace")


def test_no_console_and_a_closed_stream_are_left_alone():
    from helpers import piped
    from orchestraty.cli import safe_output
    closed = piped()
    closed.close()
    safe_output(((None, "replace"), (closed, "replace")))     # pythonw has no stdout; neither raises


def test_a_relative_orch_home_is_refused(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORCH_HOME", "relstate")
    assert main(["status"]) == 2
    err = capsys.readouterr().err
    assert "ORCH_HOME is 'relstate', a relative path" in err and os.path.abspath("relstate") in err
    assert not (tmp_path / "relstate").exists()
    monkeypatch.setenv("ORCH_HOME", "~/orch-state-x")               # ~ is expanded, so it is absolute
    from orchestraty import paths
    assert paths.relative_override() == ""


def test_days_runs_from_one_to_ten_years(capsys):
    for bad in ("0", "3651", "99999999999", "x"):
        with pytest.raises(SystemExit):
            main(["stats", "--days", bad])
        assert "from 1 to 3650" in capsys.readouterr().err


class FromNul:
    """Standard input redirected from NUL, as Windows has it: a character device, so isatty() is
    true, but no console; reading it ends at once."""

    def __init__(self, fh):
        self.fh = fh

    def isatty(self):
        return True

    def fileno(self):
        return self.fh.fileno()

    def readline(self, *args):
        return ""

    read = readline


def test_input_redirected_from_nul_is_no_terminal_to_ask_in(monkeypatch, capsys, tmp_path):
    from orchestraty import cli

    def asked(*args):
        raise AssertionError("orch asked a question with no terminal to answer it in")
    monkeypatch.setattr(cli, "_console", lambda fd: False, raising=False)     # as Windows says of NUL
    monkeypatch.setattr("builtins.input", asked)
    with open(os.devnull, "r", encoding="utf-8") as null:
        monkeypatch.setattr(sys, "stdin", FromNul(null))
        assert main(["init"]) == 1
        assert "No terminal to ask in: run again with --yes to go ahead." in capsys.readouterr().out
        assert main(["feedback", "--days", "1"]) == 0
        assert "No terminal to type a comment in" in capsys.readouterr().err
        assert not cli.terminal_input()
    monkeypatch.setattr(cli, "_console", lambda fd: True)
    with open(os.devnull, "r", encoding="utf-8") as null:
        monkeypatch.setattr(sys, "stdin", FromNul(null))
        assert cli.terminal_input()                                            # a console: asked there


@pytest.mark.skipif(os.name != "nt", reason="NUL counts as a terminal on Windows only")
def test_orch_asks_nothing_with_its_input_from_nul(tmp_path):
    from orchestraty.capture import install
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=install.launch_lines()[1])   # installed or not
    result = subprocess.run([sys.executable, "-m", "orchestraty", "init", "--no-git-hooks"], stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, env=env, timeout=120, cwd=tmp_path)
    assert result.returncode == 1, result.stderr
    assert "No terminal to ask in" in result.stdout and "[y/N]" not in result.stdout
