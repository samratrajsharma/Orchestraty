"""The record goes with the user's own push: the coordinator sees git's "update by push" reflog line
(or, with reflogs off, the remote-tracking refs moving while FETCH_HEAD stays), waits 3 seconds and
pushes this device's record on a thread of its own. A push git refused, a fetch, or no push at all
sends nothing. The pre-push hook only names the remote and starts the coordinator, and only while
team sync is on somewhere; it runs no git and touches no network."""
import json
import os
import socket
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from orchestraty import remote, status
from orchestraty.capture import hook
from orchestraty.coordinator.record import Record
from orchestraty.team import commands, identity, seal, store, sync, teamfile
from team_harness import BILLING, NS, run_git, team  # noqa: F401  (fixtures)

pytestmark = pytest.mark.heavy        # git-heavy: the quick Windows run in CI leaves it to the full run

REFUSE_FEATURES = ("#!/bin/sh\n"
                   "while read old new ref; do\n"
                   "  case \"$ref\" in refs/heads/feat/*) echo \"no feature branches here\" >&2; exit 1;; esac\n"
                   "done\n"
                   "exit 0\n")


def common(machine):
    return str(machine.clone / ".git")


def fetch(machine):
    """The first team fetch: until one has read the remote, nothing is pushed."""
    shadow = remote.Shadow(machine.state, common(machine))
    assert store.fetch_records(shadow, remote.remote_url(common(machine), "origin"), "origin",
                               machine.clock() / NS)


def on_remote(team, machine):  # noqa: F811
    device = identity.Device.load(machine.state).id
    return run_git(team.remote, "for-each-ref", "--format=%(objectname)", f"refs/orchestraty/{machine.name}/{device}")


def pre_push_line(machine, top):
    """The line git's pre-push hook appends while team sync is on: it names the remote."""
    path = Path(machine.state.root) / "spool" / "git" / (time.strftime("%Y-%m-%d") + ".jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    line = {"ts": machine.clock(), "pid": 1, "agent": "git", "event": "pre-push", "cwd": str(top), "args": 2,
            "remote": "origin"}
    with open(path, "ab") as fh:
        fh.write(json.dumps(line).encode("utf-8") + b"\n")


def working(machine, sid="A1", branch="feat/refunds"):
    """Team sync on, a session that changed and committed charge, and a first team fetch."""
    machine.team_on()
    top = machine.start(sid, branch)
    machine.settle()
    fetch(machine)
    machine.edit(sid, "pkg/billing.py", BILLING.replace("currency)", "currency, tax)"))
    machine.commit(sid, "refunds: tax")
    machine.settle()
    return top


def sent_rows(machine):
    rec = Record(machine.state.record, readonly=True)
    try:
        return [r for repo in rec.repos() for r in rec.team_sent(repo["id"])]
    finally:
        rec.close()


def test_nothing_is_pushed_without_the_users_push(team):  # noqa: F811
    alice = team.alice
    working(alice)
    for _ in range(3):
        team.clock.advance(150)
        alice.settle()
    assert on_remote(team, alice) == "" and sent_rows(alice) == []


def test_a_successful_push_sends_the_record_within_seconds(team):  # noqa: F811
    alice = team.alice
    top = working(alice)
    pre_push_line(alice, top)
    alice.push("A1", "-u")
    alice.settle()
    assert on_remote(team, alice) == ""                                            # git push --all may go on: 3 s
    team.clock.advance(3)
    alice.settle()
    tip = on_remote(team, alice)
    record = json.loads(run_git(team.remote, "cat-file", "blob", f"{tip}:record.json"))
    assert record["sessions"][0]["pushed"]["ref"] == "refs/heads/feat/refunds"
    (row,) = sent_rows(alice)
    assert (row["result"], row["seq"], row["commit_id"], row["store"]) == ("pushed", 1, tip, "ref")


@pytest.mark.parametrize("failure", ["push", "readback"])
def test_a_failed_record_push_retries_without_switching_store(team, failure, monkeypatch):  # noqa: F811
    alice = team.alice
    working(alice)
    alice.push("A1", "-u")
    alice.settle()
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    with socket.socket() as offline:
        offline.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{offline.getsockname()[1]}/repo.git"
        run_git(alice.clone, "config", "remote.origin.pushurl", url if failure == "push" else team.url)
        if failure == "readback":
            run_git(alice.clone, "config", "remote.origin.url", url)
        team.clock.advance(sync.PUSH_SETTLE_SECONDS)
        alice.settle()

    (failed,) = sent_rows(alice)
    assert failed["result"].startswith("failed:") and failed["store"] == "ref"
    assert run_git(team.remote, "for-each-ref", store.BRANCH) == ""
    assert on_remote(team, alice) == (failed["commit_id"] if failure == "readback" else "")
    pushed = teamfile.read(remote.Shadow(alice.state, common(alice)))["push"]
    assert pushed["failures"] == 1 and store.branch_push_problem(pushed) is None
    run_git(alice.clone, "config", "--unset", "remote.origin.pushurl")
    if failure == "readback":
        run_git(alice.clone, "config", "remote.origin.url", team.url)
    team.clock.advance(sync.PUSH_RETRY_SECONDS - 1)
    alice.settle()
    assert len(sent_rows(alice)) == 1
    team.clock.advance(1)
    alice.settle()
    expected = "pushed" if failure == "push" else "unchanged"
    assert any((row["result"], row["store"], row["seq"], row["commit_id"]) ==
               (expected, "ref", failed["seq"], failed["commit_id"]) for row in sent_rows(alice))
    assert on_remote(team, alice) == failed["commit_id"]
    assert run_git(team.remote, "for-each-ref", store.BRANCH) == ""


def test_a_record_push_an_error_stopped_goes_again(team, monkeypatch):  # noqa: F811
    # on Windows a moment's refusal of the team file stopped the push with an error, and nothing
    # sent the record until the user's next push
    alice = team.alice
    working(alice)
    real, calls = sync.send, []

    def stopped_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise PermissionError(13, "The process cannot access the file because it is being used")
        return real(*args, **kwargs)
    monkeypatch.setattr(sync, "send", stopped_once)
    alice.push("A1", "-u")
    alice.settle()
    team.clock.advance(sync.PUSH_SETTLE_SECONDS)
    alice.settle()
    assert len(calls) == 1 and sent_rows(alice) == []
    team.clock.advance(sync.PUSH_RETRY_SECONDS - 1)
    alice.settle()
    assert len(calls) == 1
    team.clock.advance(1)
    alice.settle()
    (row,) = sent_rows(alice)
    assert len(calls) == 2 and row["result"] == "pushed" and on_remote(team, alice) == row["commit_id"]


def test_a_rejected_user_push_sends_nothing(team):  # noqa: F811
    alice = team.alice
    hook_file = Path(team.remote) / "hooks" / "pre-receive"
    hook_file.parent.mkdir(exist_ok=True)
    hook_file.write_bytes(REFUSE_FEATURES.encode("utf-8"))
    os.chmod(hook_file, 0o755)
    top = working(alice)
    pre_push_line(alice, top)
    with pytest.raises(AssertionError, match="no feature branches"):
        alice.push("A1", "-u")
    for _ in range(2):
        team.clock.advance(3)
        alice.settle()
    assert on_remote(team, alice) == "" and sent_rows(alice) == []


def test_git_fetch_alone_triggers_nothing(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    working(alice)
    bob.start("B1", "feat/invoices")
    bob.edit("B1", "pkg/invoices.py", "def total():\n    return 1\n")
    bob.commit("B1", "invoices")
    bob.push("B1", "-u")
    run_git(alice.clone, "fetch", "-q", "origin")                                   # fetch: lines, never push ones
    assert "fetch" in (alice.clone / ".git" / "logs" / "refs" / "remotes" / "origin" / "feat" / "invoices").read_text()
    for _ in range(2):
        team.clock.advance(3)
        alice.settle()
    assert on_remote(team, alice) == ""


def test_push_detected_without_the_push_line(team):  # noqa: F811
    alice = team.alice
    working(alice)
    alice.push("A1", "-u")                                                         # no hook line: the reflog says it
    assert not (Path(alice.state.root) / "spool" / "git").exists()
    alice.settle()
    team.clock.advance(3)
    alice.settle()
    assert on_remote(team, alice) != ""


def test_push_detected_with_reflogs_off(team):  # noqa: F811
    alice = team.alice
    run_git(alice.clone, "config", "core.logAllRefUpdates", "false")
    logs = alice.clone / ".git" / "logs" / "refs" / "remotes"
    if logs.exists():
        for path in sorted(logs.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        logs.rmdir()
    working(alice)
    alice.push("A1", "-u")
    assert not logs.exists()                                                       # git wrote no reflog
    alice.settle()
    team.clock.advance(3)
    alice.settle()
    assert on_remote(team, alice) != ""


def test_a_push_while_no_coordinator_ran_is_caught_up_on_start(team):  # noqa: F811
    alice = team.alice
    working(alice)
    alice.close()                                                                  # no coordinator runs
    alice.push("A1", "-u")
    alice.settle()                                                                 # the next one starts
    team.clock.advance(3)
    alice.settle()
    assert on_remote(team, alice) != ""


def test_a_coordinator_brought_up_for_a_push_leaves_soon(team):  # noqa: F811
    alice = team.alice
    alice.team_on()
    fetch(alice)
    run_git(alice.clone, "checkout", "-q", "-b", "feat/plain")
    run_git(alice.clone, "commit", "-q", "--allow-empty", "-m", "plain")
    run_git(alice.clone, "push", "-q", "-u", "origin", "feat/plain")
    c = alice.coordinator()
    c.step()
    assert c.busy()                                                                # the record is still to go
    team.clock.advance(3)
    alice.settle()
    assert not c.busy() and c.idle_after() == c.cfg["team_idle_seconds"]           # no agent session: a minute
    alice.start("A1", "feat/refunds")
    alice.settle()
    assert c.idle_after() == c.cfg["idle_seconds"]                                 # an agent's session: as ever


def test_a_push_by_hand_reaches_the_status_and_the_log(team, monkeypatch, capsys):  # noqa: F811
    alice = team.alice
    working(alice)
    monkeypatch.setattr(commands, "time", SimpleNamespace(time=lambda: team.clock() / NS, time_ns=team.clock,
                                                          strftime=time.strftime, gmtime=time.gmtime))
    args = SimpleNamespace(repo=str(alice.clone))
    assert commands.push(alice.state, args, None) == 0
    assert sent_rows(alice) == []                                                  # the coordinator writes the record
    alice.settle()
    (row,) = sent_rows(alice)
    assert (row["result"], row["seq"], row["commit_id"], row["store"]) == ("pushed", 1, on_remote(team, alice), "ref")
    assert row["ts"] == team.clock()
    (repo,) = status.collect(alice.state, now=team.clock() / NS)["repositories"]
    assert repo["team"]["sent"]["ok"] and repo["team"]["sent"]["seq"] == 1
    capsys.readouterr()
    assert commands.log(alice.state, args, None) == 0
    assert ": seq 1, 1 sessions, ref: pushed" in capsys.readouterr().out


def test_a_line_on_a_push_by_hand_is_checked_before_it_is_kept(team):  # noqa: F811
    alice = team.alice
    alice.settle()
    sent = sync.Outcome(common(alice), "origin", "ref", team.clock(), 4, "c" * 40, 900, 2, "pushed",
                        (seal.Withheld("sessions[].branch", "github-token", "1a2b3c4d"),))
    sync.tell(alice.state, sent)
    (line,) = (Path(alice.state.root) / "spool" / "orch").glob("*.jsonl")
    good = json.loads(line.read_text(encoding="utf-8"))
    assert sync.told(good) == sent
    for field, value in (("seq", "4"), ("seq", True), ("sessions", -1), ("at", 2 ** 63), ("store", "elsewhere"),
                         ("common_dir", ""), ("result", "x" * 5000), ("withheld", [["one", "two"]]), ("withheld", None)):
        assert sync.told(dict(good, **{field: value})) is None, field
    elsewhere = sync.told(dict(good, common_dir=str(Path(alice.state.root) / "not-watched")))
    sync.tell(alice.state, elsewhere)
    alice.settle()
    (row,) = sent_rows(alice)                                                      # only the watched repository's
    assert (row["seq"], row["withheld"]) == (4, 1) and alice.coordinator().bad_lines == 0


def git_lines(root):
    folder = Path(root) / "spool" / "git"
    return [json.loads(line) for path in sorted(folder.glob("*.jsonl")) for line in path.read_text().splitlines()]


def test_pre_push_starts_the_coordinator_only_when_team_is_enabled(tmp_path, monkeypatch):
    root = tmp_path / "state"
    root.mkdir()
    started = []
    monkeypatch.setattr(hook, "start_coordinator", lambda folder, now: started.append(folder) or True)
    monkeypatch.chdir(tmp_path)
    hook.git_event(str(root), b"pre-push", ["origin", "https://example.invalid/team.git"])
    assert "remote" not in git_lines(root)[-1] and started == []                   # as 0.1.1
    (root / "team").mkdir()
    (root / "team" / "enabled").write_bytes(b"")
    hook.git_event(str(root), b"post-commit", [])
    assert started == []                                                           # only a push
    hook.git_event(str(root), b"pre-push", ["origin", "https://example.invalid/team.git"])
    assert git_lines(root)[-1]["remote"] == "origin" and started == [str(root)]


def test_pre_push_hook_runs_no_git_and_no_network(tmp_path, monkeypatch):
    root = tmp_path / "state"
    (root / "team").mkdir(parents=True)
    (root / "team" / "enabled").write_bytes(b"")
    (root / "push").mkdir()
    started = []

    def refuse(*args, **kwargs):
        raise AssertionError(f"the hook ran a program or opened a socket: {args[:1]}")

    monkeypatch.setattr(hook, "start_coordinator", lambda folder, now: started.append(folder) or True)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    monkeypatch.chdir(tmp_path)
    hook.record(str(root), b"git", b"pre-push", ["git", "pre-push", "origin", "git@example.invalid:team.git"])
    assert git_lines(root)[-1]["remote"] == "origin" and started == [str(root)]


def test_failed_sends_back_off_to_an_hour():
    # 30 s after the first failure, doubling for each one after it, never more than an hour
    assert [sync.retry_seconds(n) for n in (None, 0, 1, 2, 3, 7, 8, 50)] == [30, 30, 30, 60, 120, 1920, 3600, 3600]
