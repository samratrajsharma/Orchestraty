"""A team's records move back to custom refs when its Git host allows them again, and a record
another machine wrote in the records branch under this device's name is not written over."""

import json
from types import SimpleNamespace

import pytest

from orchestraty import config, doctor, remote, status
from orchestraty.team import checks, commands, store
from team_harness import BILLING, NS, REFUSE_HOOK, run_git, team  # noqa: F401 (fixture)

pytestmark = pytest.mark.heavy


def refuse_refs(remote):
    hook = remote / "hooks" / "pre-receive"
    hook.write_bytes(REFUSE_HOOK.encode("utf-8"))
    hook.chmod(0o755)
    return hook


def block(machine):
    (repo,) = status.collect(machine.state, now=machine.clock() / NS)["repositories"]
    return repo["team"]


def bob_reads(bob, tip):
    bob.clock.advance(150)
    bob.settle()
    team_block = block(bob)
    (writer,) = team_block["writers"]
    assert (writer["person"], writer["verdict"]) == ("alice", "admitted")
    (session,) = team_block["sessions"]
    assert (session["branch"], session["team"]["tip"]) == ("origin/feat/charge", tip)


def push_next(alice, n):
    alice.edit("A1", "pkg/billing.py", BILLING.replace("return amount", f"return amount + {n}"))
    alice.commit("A1", "adjust charge")
    tip = alice.push("A1")
    alice.settle()
    alice.clock.advance(4)
    alice.settle()
    return tip


def test_a_rejected_ref_recovers_on_the_next_record(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    hook = refuse_refs(team.remote)
    alice.team_on()
    bob.team_on()
    first = alice.push_work("A1", "feat/charge", "pkg/billing.py", BILLING.replace("currency)", "currency, tax)"))
    device = alice.device()["id"]
    source = f"refs/orchestraty/alice/{device}"
    fallback = run_git(team.remote, "rev-parse", store.BRANCH)
    assert run_git(team.remote, "for-each-ref", source) == ""
    assert block(alice)["store"] == "branch"
    bob_reads(bob, first)

    hook.unlink()
    second = push_next(alice, 2)
    assert block(alice)["store"] == "ref"
    assert block(alice)["sent"]["seq"] == 2
    assert run_git(team.remote, "rev-parse", store.BRANCH) == fallback
    assert run_git(team.remote, "ls-tree", "--name-only", source) == "record.json"
    bob_reads(bob, second)


def test_manual_push_can_restore_custom_refs_without_a_new_record(team, monkeypatch, capsys):  # noqa: F811
    alice, bob = team.alice, team.bob
    hook = refuse_refs(team.remote)
    alice.team_on()
    bob.team_on()
    first = alice.push_work("A1", "feat/charge", "pkg/billing.py", BILLING.replace("currency)", "currency, tax)"))
    device = alice.device()["id"]
    source = f"refs/orchestraty/alice/{device}"
    fallback = run_git(team.remote, "rev-parse", store.BRANCH)
    original = run_git(team.remote, "cat-file", "blob", f"{fallback}:records/alice/{device}.json")
    bob_reads(bob, first)
    args = SimpleNamespace(repo=str(alice.clone))
    monkeypatch.setattr(commands, "time", SimpleNamespace(time=lambda: team.clock() / NS, time_ns=team.clock))
    capsys.readouterr()

    assert commands.push(alice.state, args, None) == 0
    assert run_git(team.remote, "for-each-ref", source) == ""
    assert run_git(team.remote, "rev-parse", store.BRANCH) == fallback
    capsys.readouterr()

    hook.unlink()
    assert commands.push(alice.state, args, None) == 0
    assert "Record 1 " in capsys.readouterr().out
    assert block(alice)["store"] == "ref"
    assert run_git(team.remote, "cat-file", "blob", f"{source}:record.json") == original
    assert run_git(team.remote, "rev-parse", store.BRANCH) == fallback
    bob_reads(bob, first)


@pytest.mark.parametrize("refusal", ["hook", "hidden"])
def test_an_older_custom_ref_is_known_after_the_fallback_outbox_compacts(team, refusal):  # noqa: F811
    alice = team.alice
    alice.team_on()
    cfg = config.load(alice.state)
    cfg["team_compact_commits"] = 1
    config.save(alice.state, cfg)
    alice.push_work("A1", "feat/charge", "pkg/billing.py", BILLING.replace("currency)", "currency, tax)"))
    source = f"refs/orchestraty/alice/{alice.device()['id']}"
    old = run_git(team.remote, "rev-parse", source)
    if refusal == "hook":
        hook = refuse_refs(team.remote)
    else:
        run_git(team.remote, "config", "receive.hideRefs", "refs/orchestraty")

    push_next(alice, 2)
    assert block(alice)["store"] == "branch"
    assert run_git(team.remote, "rev-parse", source) == old
    shadow = remote.Shadow(alice.state, str(alice.clone / ".git"))
    assert run_git(shadow.path, "log", "-1", "--format=%s", store.OUTBOX.format("origin")).endswith(" (compacted)")

    if refusal == "hook":
        hook.unlink()
    else:
        run_git(team.remote, "config", "--unset", "receive.hideRefs")
    push_next(alice, 3)
    assert block(alice)["store"] == "ref"
    assert block(alice)["sent"]["seq"] == 3
    assert run_git(team.remote, "rev-parse", source) != old


def forge(team, path, **fields):  # noqa: F811
    """Change a record in the records branch with git's plumbing, as anyone who can push can."""
    record = dict(json.loads(run_git(team.remote, "cat-file", "blob", f"{store.BRANCH}:{path}")), **fields)
    data = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
    blob = run_git(team.remote, "hash-object", "-w", "--stdin", data=data)
    files = [line for line in run_git(team.remote, "ls-tree", "-r", store.BRANCH).splitlines() if not line.endswith("\t" + path)]
    person, device = path.split("/")[1:]
    inner = run_git(team.remote, "mktree", data=f"100644 blob {blob}\t{device}\n".encode())
    assert not files                                                              # alice's is the only one here
    tree = run_git(team.remote, "mktree", data=f"040000 tree {inner}\t{person}\n".encode())
    tree = run_git(team.remote, "mktree", data=f"040000 tree {tree}\trecords\n".encode())
    commit = run_git(team.remote, "commit-tree", tree, "-p", store.BRANCH, "-m", "a record", identity=(person, f"{person}@example.com"))
    run_git(team.remote, "update-ref", store.BRANCH, commit)
    return commit


def test_a_record_another_machine_wrote_in_the_branch_is_not_written_over(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    refuse_refs(team.remote)
    alice.team_on()
    bob.team_on()
    first = alice.push_work("A1", "feat/charge", "pkg/billing.py", BILLING.replace("currency)", "currency, tax)"))
    bob_reads(bob, first)
    device = alice.device()["id"]
    forged = forge(team, f"records/alice/{device}.json", seq=2 ** 53, sessions=[])
    bob.clock.advance(150)
    bob.settle()
    assert block(bob)["sessions"] == []                  # nothing tells the forged record from hers

    push_next(alice, 2)
    sent = block(alice)["sent"]
    assert not sent["ok"] and sent["error"] == f"held: {store.clash_message(device)}"
    assert run_git(team.remote, "rev-parse", store.BRANCH) == forged
    (problem,) = [(c.text, c.fix) for c in checks.checks(alice.state, str(alice.clone), doctor.ok, doctor.problem, doctor.note)
                  if c.kind == "fix"]
    assert problem[0].startswith("team: another machine writes records as this device") and "device --new" in problem[1]

    commands.device(alice.state, SimpleNamespace(new=True, label=None), None)      # what it says to do
    tip = push_next(alice, 3)
    assert block(alice)["sent"]["ok"]
    bob.clock.advance(150)
    bob.settle()
    (session,) = block(bob)["sessions"]
    assert (session["branch"], session["team"]["tip"]) == ("origin/feat/charge", tip)


def test_off_forget_takes_this_devices_record_out_of_the_records_branch(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    refuse_refs(team.remote)
    alice.team_on()
    bob.team_on()
    first = alice.push_work("A1", "feat/charge", "pkg/billing.py", BILLING.replace("currency)", "currency, tax)"))
    path = f"records/alice/{alice.device()['id']}.json"
    assert path in run_git(team.remote, "ls-tree", "-r", "--name-only", store.BRANCH).split()
    bob_reads(bob, first)

    args = SimpleNamespace(repo=str(alice.clone), forget=True, yes=True)
    assert commands.off(alice.state, args, lambda question, yes: True) == 0
    assert path not in run_git(team.remote, "ls-tree", "-r", "--name-only", store.BRANCH).split()
    assert run_git(team.remote, "log", "-1", "--format=%s", store.BRANCH) == (
        f"orchestraty records: alice/{alice.device()['id']} removed [skip ci]")
    assert not commands.team.settings(config.load(alice.state), str(alice.clone / ".git"))["on"]
    bob.clock.advance(150)
    bob.settle()
    assert block(bob)["sessions"] == []                  # the record is gone, so is her session


@pytest.mark.parametrize("fallback", [False, True], ids=["ref", "branch"])
def test_a_device_that_forgot_is_read_again_once_it_is_back(team, fallback):  # noqa: F811
    alice, bob = team.alice, team.bob
    if fallback:
        refuse_refs(team.remote)
    alice.team_on()
    bob.team_on()
    bob_reads(bob, alice.push_work("A1", "feat/charge", "pkg/billing.py", BILLING.replace("currency)", "currency, tax)")))
    assert commands.off(alice.state, SimpleNamespace(repo=str(alice.clone), forget=True, yes=True), lambda *a: True) == 0
    bob.clock.advance(150)
    bob.settle()
    assert block(bob)["sessions"] == []
    alice.team_on()
    bob_reads(bob, push_next(alice, 2))                  # its sequence goes on from the last one teammates read


def test_a_refused_forget_still_turns_sync_off(team, monkeypatch):  # noqa: F811
    alice = team.alice
    alice.team_on()
    alice.push_work("A1", "feat/charge", "pkg/billing.py", BILLING.replace("currency)", "currency, tax)"))
    common_dir = str(alice.clone / ".git")
    monkeypatch.setattr(commands.remote, "push_url", lambda *a: (_ for _ in ()).throw(remote.RemoteError("offline")))
    args = SimpleNamespace(repo=str(alice.clone), forget=True, yes=True)
    with pytest.raises(commands.Refused):
        commands.off(alice.state, args, lambda question, yes: True)
    assert not commands.team.settings(config.load(alice.state), common_dir)["on"]   # nothing more is sent
