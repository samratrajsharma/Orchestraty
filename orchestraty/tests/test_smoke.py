"""The smoke scenario of scripts/smoke.py, from the source tree: what CI runs on the built wheel
with the installed orch, here with python -m orchestraty. Two scripted sessions, played through
the hook entries orch init installs, with a real coordinator that the first hook starts; the
second session hears of the first one's change before it edits."""
import importlib.util
import json
import os
import sys
from pathlib import Path

from orchestraty.coordinator.lock import Lock

ROOT = Path(__file__).resolve().parents[2]


def load_smoke():
    spec = importlib.util.spec_from_file_location("orch_smoke", ROOT / "scripts" / "smoke.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_init_in_the_smoke_folder_does_not_watch_its_enclosing_repository(repo):
    smoke = load_smoke()
    folder = repo / "smoke"
    folder.mkdir()
    env = smoke.isolated_env(str(folder), pythonpath=os.pathsep.join([str(ROOT / "orchestraty"), str(ROOT / "engine")]))

    smoke.run([sys.executable, "-m", "orchestraty", "init", "--agent", "codex", "--yes", "--no-git-hooks"],
              env, cwd=folder)

    config = json.loads(Path(env["ORCH_HOME"], "config.json").read_text(encoding="utf-8"))
    assert config["repos"] == []


def test_the_smoke_scenario_reaches_a_note(tmp_path):
    smoke = load_smoke()
    folder = tmp_path / "smoke"
    folder.mkdir()
    env = smoke.isolated_env(str(folder), pythonpath=os.pathsep.join([str(ROOT / "orchestraty"), str(ROOT / "engine")]))
    said = []
    steps = smoke.Steps(say=said.append)
    note = smoke.smoke([sys.executable, "-m", "orchestraty"], str(folder), env, steps)
    assert "changed the contract of charge in a.py: parameter currency can no longer be passed by position" in note
    assert "b.py uses it: pay (line 5)" in note
    assert [name for name, _ in steps.taken] == [
        "orch --version", "orch init --print", "a repository with two worktrees", "orch init --yes",
        "two sessions start (the first hook starts the coordinator)",
        "session A changes the contract of charge in a.py", "session B hears of it before it edits b.py",
        "orch doctor"]
    assert "     No problems found." in said
    lock = Lock(os.path.join(env["ORCH_HOME"], "coordinator.lock"))
    assert lock.acquire()                                      # no coordinator left running
    lock.release()
    assert not os.path.exists(os.path.join(str(tmp_path), "state"))       # the test's own state folder untouched


def load_real_day():
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        spec = importlib.util.spec_from_file_location("orch_real_day", ROOT / "scripts" / "real_day.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    return module


def test_a_step_that_breaks_otherwise_is_one_line_not_a_traceback(tmp_path, monkeypatch, capsys):
    """A timeout or an error that is not a SmokeError says the run failed, in a line, and the
    temporary folder still goes."""
    import subprocess
    import tempfile
    wheel = tmp_path / "orchestraty-0-py3-none-any.whl"
    wheel.write_bytes(b"not a wheel")
    made = []
    real_mkdtemp = tempfile.mkdtemp

    def mkdtemp(prefix=""):
        made.append(real_mkdtemp(prefix=prefix, dir=str(tmp_path)))
        return made[-1]
    for name, module, said in (("smoke", load_smoke(), "The smoke test failed: TimeoutExpired: "),
                               ("real_day", load_real_day(), "The day did not go as it should: TimeoutExpired: ")):
        def stuck(*args, **kwargs):
            raise subprocess.TimeoutExpired(["python", "-m", "venv"], 600)
        monkeypatch.setattr(module, "make_venv", stuck)
        monkeypatch.setattr(module.tempfile, "mkdtemp", mkdtemp)
        assert module.main([str(wheel)]) == 1, name
        err = capsys.readouterr().err
        assert said in err and "timed out after 600 seconds" in err and "Traceback" not in err, err
        assert not os.path.exists(made[-1])
