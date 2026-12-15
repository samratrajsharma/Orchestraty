"""orch status, orch watch and orch unwatch."""
import json
import os
import time
from pathlib import Path

import pytest

from helpers import spool_event
from orchestraty import cli, config, status
from orchestraty.coordinator import main as cmain
from orchestraty.coordinator.lock import touch
from orchestraty.paths import State


@pytest.fixture
def state(state_root):
    return State(str(state_root))


def record_sessions(state, repo, *events):
    start = time.time_ns()
    for i, (sid, event, cwd) in enumerate(events):
        spool_event(state.root, sid, event, cwd, ts=start + i * 1000)     # distinct, increasing times
    c = cmain.Coordinator(state)
    try:
        c.step()
    finally:
        c.close()


def test_nothing_watched_and_no_coordinator(state):
    data = status.collect(state, now=1796896800)                    # 2026-12-10 10:00 UTC
    assert data == {"schema": 1, "as_of": "2026-12-10T10:00:00Z", "coordinator": {"running": False},
                    "repositories": [], "unwatched": []}
    text = status.render(data)
    assert "not running" in text and "No repository is watched" in text


def test_repositories_not_watched_are_named_while_the_coordinator_runs(state, repo, tmp_path):
    other = tmp_path / "api"
    entry = {"common_dir": str(other / ".git"), "name": "api", "folder": str(other), "sessions": 2}
    Path(state.root).mkdir(parents=True, exist_ok=True)
    Path(state.unwatched).write_text(json.dumps({"schema": 1, "repositories": [entry]}), encoding="utf-8")
    assert status.collect(state)["unwatched"] == []          # a coordinator that stopped counts nothing
    Path(state.alive).touch()
    data = status.collect(state)
    assert data["unwatched"] == [entry]
    text = status.render(data)
    assert "Not watched, so these sessions are not compared:" in text
    assert f'api: 2 sessions. To watch it: orch watch "{other}"' in text
    config.watch(state, str(other / ".git"))                 # watched since: no longer named
    assert status.collect(state)["unwatched"] == []


def test_sessions_of_a_watched_repository(state, repo, git, tmp_path):
    config.watch(state, str(repo / ".git"))
    git(repo, "worktree", "add", "-q", "-b", "feat-b", str(tmp_path / "wt-b"))
    record_sessions(state, repo, ("s-main", "SessionStart", repo), ("s-b", "SessionStart", tmp_path / "wt-b"),
                    ("s-b", "UserPromptSubmit", tmp_path / "wt-b"), ("s-old", "SessionStart", repo),
                    ("s-old", "SessionEnd", repo))
    data = status.collect(state)
    [r] = data["repositories"]
    assert r["name"] == "repo"
    assert [s["id"] for s in r["sessions"]] == ["s-main", "s-b"]          # live ones only
    b = r["sessions"][1]
    assert b["branch"] == "feat-b" and b["turn"] == "working" and b["base_guessed"] is False
    assert b["base_commit"] == git(repo, "rev-parse", "HEAD") and b["seconds_since_last_event"] < 60
    assert len(status.collect(state, include_ended=True)["repositories"][0]["sessions"]) == 3
    text = status.render(data)
    assert "repo  (" in text and "s-main" in text and "feat-b" in text and "working" in text
    assert "wt-b" in text


def test_a_running_coordinator_is_reported(state):
    os.makedirs(state.root)
    touch(state.alive)
    with open(state.info, "w", encoding="utf-8") as fh:
        json.dump({"pid": os.getpid(), "started": time.time() - 30, "version": "x"}, fh)   # a live process
    c = status.collect(state)["coordinator"]
    assert c["running"] and c["pid"] == os.getpid() and c["since"].endswith("Z")
    assert f"running (pid {os.getpid()}" in status.render(status.collect(state))
    os.utime(state.alive, (time.time() - 60, time.time() - 60))
    assert status.collect(state)["coordinator"] == {"running": False}


def test_coordinator_start_is_shown_in_local_time(monkeypatch):
    since = "2026-11-13T11:42:57Z"
    local = time.struct_time((2026, 11, 13, 17, 12, 57, 4, 317, 0))
    monkeypatch.setattr(time, "localtime", lambda seconds: local)
    data = {"coordinator": {"running": True, "pid": 4242, "since": since}, "repositories": []}

    assert "since 2026-11-13 17:12:57" in status.render(data)
    assert data["coordinator"]["since"] == since


def test_status_uses_the_local_calendar_date_for_deadlines(monkeypatch):
    monkeypatch.setattr(time, "localtime", lambda seconds: time.gmtime(seconds + 5 * 3600 + 30 * 60))
    before_midnight = "2026-11-13T18:15:00Z"
    after_midnight = "2026-11-13T22:42:57Z"
    declaration = {"paths": ["a.py"], "symbols": [], "task": "", "until": after_midnight}
    claim = {"id": 1, "target": "b.py", "kind": "file", "hard": False, "until": after_midnight}
    cloud = {"remote": "origin", "on": True, "patterns": [], "fetch": {
        "at": before_midnight, "next": after_midnight, "ok": True, "branches": 1,
    }}
    assert "until 2026-11-14 04:12" in status._declared_line(declaration)
    assert "until 2026-11-14 04:12" in status._claim_line(claim)
    [_, fetch] = status._cloud_lines(cloud)
    assert "last fetch 2026-11-13 23:45" in fetch
    assert "next at 2026-11-14 04:12" in fetch
    assert declaration["until"] == claim["until"] == cloud["fetch"]["next"] == after_midnight


def test_status_reads_without_creating_a_record(state, repo):
    config.watch(state, str(repo / ".git"))
    data = status.collect(state)
    assert data["repositories"][0]["sessions"] == []
    assert not os.path.exists(state.record)
    assert "no live sessions" in status.render(data)


def test_orch_status_json(state, repo, capsys):
    config.watch(state, str(repo / ".git"))
    record_sessions(state, repo, ("s1", "SessionStart", repo))
    assert cli.main(["status", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == 1 and data["repositories"][0]["sessions"][0]["id"] == "s1"
    assert cli.main(["status"]) == 0
    assert "s1" in capsys.readouterr().out


def test_orch_watch_and_unwatch(state, repo, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    assert cli.main(["watch"]) == 0
    assert "Watching repo" in capsys.readouterr().out
    assert config.is_watched(config.load(state), str(repo / ".git"))
    assert cli.main(["watch", str(repo)]) == 0
    assert "Already watching" in capsys.readouterr().out
    assert cli.main(["unwatch"]) == 0
    assert config.load(state)["repos"] == []
    plain = tmp_path / "plain"
    plain.mkdir()
    assert cli.main(["watch", str(plain)]) == 0                   # a folder without git is followed too
    assert "a folder without git" in capsys.readouterr().out
    assert config.is_watched(config.load(state), str(plain))
    os.makedirs(os.path.expanduser("~"), exist_ok=True)
    assert cli.main(["watch", os.path.expanduser("~")]) == 2       # never the home folder
    assert "the home folder" in capsys.readouterr().err


def test_orch_watch_takes_a_files_repository_and_names_the_repository(state, repo, git, tmp_path, capsys):
    wt = tmp_path / "wt-feature"
    git(repo, "worktree", "add", "-q", "-b", "feat", str(wt))
    assert cli.main(["watch", str(wt)]) == 0                                  # a linked worktree
    assert f"Watching repo ({repo / '.git'})." in capsys.readouterr().out
    assert cli.main(["watch", str(wt / "a.py")]) == 0                         # a file in it
    assert capsys.readouterr().out == "Already watching repo.\n"
    assert cli.main(["unwatch", str(repo / "b.py")]) == 0
    assert f"No longer watching {repo / '.git'}." in capsys.readouterr().out
    assert config.load(state)["repos"] == []
    loose = tmp_path / "loose.txt"
    loose.write_text("x\n", encoding="utf-8")
    assert cli.main(["watch", str(loose)]) == 2
    assert f"{loose} is a file outside any git repository: name the folder to follow" in capsys.readouterr().err
    assert cli.main(["watch", str(tmp_path / "nothere")]) == 2
    assert f"{tmp_path / 'nothere'} does not exist" in capsys.readouterr().err
    assert config.load(state)["repos"] == []


def test_orch_init_watches_the_repository_it_runs_in(state, repo, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    assert cli.main(["init", "--yes"]) == 0
    assert "Watching repo" in capsys.readouterr().out
    assert config.is_watched(config.load(state), str(repo / ".git"))
    assert os.path.isfile(state.launch)


def test_a_damaged_config_means_the_defaults(state):
    os.makedirs(state.root)
    with open(state.config, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    assert config.load(state) == config.DEFAULTS
    with open(state.config, "w", encoding="utf-8") as fh:
        json.dump({"repos": ["relative/path", 5, os.path.abspath("x")], "idle_seconds": True,
                   "session_timeout": "soon"}, fh)
    cfg = config.load(state)
    assert cfg["repos"] == [os.path.abspath("x")]
    assert cfg["idle_seconds"] == config.DEFAULTS["idle_seconds"]
    assert cfg["session_timeout"] == config.DEFAULTS["session_timeout"]


JAPANESE = "日本"


def test_orch_status_findings_and_events_write_any_name_to_a_pipe(state, repo, git, tmp_path, monkeypatch):
    from helpers import run_piped
    config.watch(state, str(repo / ".git"))
    wt = tmp_path / f"wt ünï {JAPANESE}"
    git(repo, "worktree", "add", "-q", "-b", "feat-jp", str(wt))
    record_sessions(state, repo, ("s-jp", "SessionStart", wt), ("s-jp", "UserPromptSubmit", wt))
    for argv in (["status"], ["status", "--all"], ["findings", "--all"], ["events"], ["claims"], ["merge-order"]):
        code, out, err = run_piped(monkeypatch, argv)
        assert code == 0 and b"Traceback" not in err, argv
        out.decode("utf-8")                                          # UTF-8 through a pipe or a file
    assert JAPANESE in run_piped(monkeypatch, ["status"])[1].decode("utf-8")


def test_json_is_ascii_whatever_the_names(state, repo, git, tmp_path, monkeypatch):
    from helpers import run_piped
    config.watch(state, str(repo / ".git"))
    wt = tmp_path / f"wt {JAPANESE}"
    git(repo, "worktree", "add", "-q", "-b", "feat-jp", str(wt))
    record_sessions(state, repo, ("s-jp", "SessionStart", wt))
    for argv in (["status", "--json"], ["findings", "--json"], ["stats", "--json"], ["events", "--json"]):
        code, out, _ = run_piped(monkeypatch, argv)
        assert code == 0 and out.isascii(), argv                     # the same bytes in every encoding
        [json.loads(line) for line in out.splitlines()] if argv[0] == "events" else json.loads(out)
    data = json.loads(run_piped(monkeypatch, ["status", "--json"])[1])
    assert data["repositories"][0]["sessions"][0]["worktree"] == str(wt)


def test_a_together_result_with_a_replacement_character_goes_through_a_pipe(state, repo, tmp_path, monkeypatch):
    import sys
    from helpers import run_piped
    from orchestraty import together, usercommand
    config.watch(state, str(repo / ".git"))
    record_sessions(state, repo, ("A", "SessionStart", repo), ("B", "SessionStart", repo))
    script = tmp_path / "check.py"                   # a test run that printed a replacement character itself
    script.write_text('import sys\nsys.stdout.buffer.write("test_caf\\ufffd FAILED: caf\\ufffd != cafe\\n".encode())\n'
                      'sys.exit(1)\n', encoding="utf-8")
    ran = usercommand.run(f'"{sys.executable}" "{script}"', str(tmp_path), 60)
    line = together.first_failing_line(ran["last_lines"])
    assert "�" in line
    together.save_settings(state, str(repo / ".git"), command="python -m pytest -q", on=True)
    together.save_result(state, {"repo": str(repo / ".git"), "sessions": ["A", "B"], "result": "fails together",
                                 "alone": {"A": {"exit_code": 0}, "B": {"exit_code": 0}}, "first_failing_line": line})
    code, out, err = run_piped(monkeypatch, ["status"])
    assert code == 0 and b"Traceback" not in err
    assert "together it fails: test_caf� FAILED" in out.decode("utf-8")


def test_a_coordinator_killed_a_moment_ago_is_not_running(state_root):
    import subprocess
    import sys
    from orchestraty.paths import State
    st = State(str(state_root))
    os.makedirs(st.root, exist_ok=True)
    proc = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
    gone = int(proc.stdout)                                   # that process has ended
    with open(st.alive, "w", encoding="utf-8") as fh:        # ...but its heartbeat is fresh
        fh.write("x")
    with open(st.info, "w", encoding="utf-8") as fh:
        json.dump({"pid": gone, "started": time.time(), "version": "x"}, fh)
    assert status._coordinator(st, time.time())["running"] is False
    with open(st.info, "w", encoding="utf-8") as fh:
        json.dump({"pid": os.getpid(), "started": time.time(), "version": "x"}, fh)
    assert status._coordinator(st, time.time())["running"] is True
    assert status.process_gone(gone) is True and status.process_gone(os.getpid()) is False


def test_one_other_function_is_said_in_the_singular():
    def changes(n):
        return {"files": {"d.py": "M"}, "unattributed": [],
                "symbols": [{"symbol": f"d.py::f{i}", "kind": "modified", "contract": "none", "reasons": []}
                            for i in range(n)]}
    assert status._summary(changes(1)) == "files: d.py; 1 other function changed"
    assert status._summary(changes(2)) == "files: d.py; 2 other functions changed"
