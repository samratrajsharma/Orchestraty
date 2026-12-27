"""share.commits on two machines, as the team tests run them (team_harness): with the key at none
nothing new goes; under pushed alice's record carries the ids of her session's commits the remote
has, never one it has not, bob's machine keeps them, and his orch blame names alice's session, agent
and branch once her branch is merged; and a version that does not know the key reads her record as
it always did."""
import json

import pytest

from orchestraty.coordinator.record import Record
from orchestraty.know import blame
from orchestraty.team import commands, recordfile
from team_harness import BILLING, POLICY, REFUNDS, run_git, team  # noqa: F401  (fixtures)
from test_team_notes_end_to_end import common, read_again, sid_of

pytestmark = pytest.mark.heavy        # git-heavy: the quick Windows run in CI leaves it to the full run

NS = 1_000_000_000
TAX = BILLING.replace("currency)", "currency, tax)")
SHARING = POLICY + "share:\n  commits: pushed\n"


def share_commits(team):
    """alice puts share.commits: pushed in the policy on the remote's default branch."""
    (team.alice.clone / ".orchestraty" / "policy.yml").write_text(SHARING, encoding="utf-8")
    run_git(team.alice.clone, "commit", "-q", "-a", "-m", "share commit ids")
    run_git(team.alice.clone, "push", "-q", "origin", "HEAD:main")


def started(team):
    """Both teammates on, bob's machine running, and alice's session A1 pushing feat/x: its commit."""
    team.alice.team_on()
    team.bob.team_on()
    team.bob.start("B1", "feat/b")
    team.bob.settle()
    return team.alice.push_work("A1", "feat/x", "pkg/billing.py", TAX)


def sent(team, machine):
    """The session entries of the record `machine` last sent, as the remote has it."""
    device = machine.device()["id"]
    blob = run_git(team.remote, "cat-file", "blob", f"refs/orchestraty/{machine.name}/{device}:record.json")
    return json.loads(blob)["sessions"]


def kept(machine):
    rec = Record(machine.state.record, readonly=True)
    try:
        return [dict(r) for r in rec.db.execute("SELECT * FROM team_commits ORDER BY commit_id")]
    finally:
        rec.close()


def test_none_shares_nothing_new(team):  # noqa: F811
    one = started(team)
    (entry,) = sent(team, team.alice)
    assert entry["pushed"]["tip"] == one and "commits" not in entry
    read_again(team, team.bob)
    assert kept(team.bob) == []


def test_pushed_shares_only_pushed_commits_and_bob_s_blame_names_alice_s_session(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    share_commits(team)
    one = started(team)
    (entry,) = sent(team, alice)
    assert [c for c, _ in entry["commits"]["ids"]] == [one] and entry["commits"]["more"] == 0
    alice.edit("A1", "pkg/refunds.py", REFUNDS + "\n\ndef again():\n    return 1\n")
    two = alice.commit("A1", "not pushed yet")
    alice.settle()
    would = commands.sealed_now(alice.state, common(alice), team.clock() / NS)
    (now,) = would.record.sessions
    assert [c for c, _ in now.commits.ids] == [one] and two not in would.data.decode("ascii")   # not on the remote
    read_again(team, bob)
    (row,) = kept(bob)
    assert (row["commit_id"], row["person"], row["agent"], row["branch"], row["session_id"], row["own"]) == (
        one, "alice", "claude", "origin/feat/x", sid_of(bob, "feat/x"), 0)
    run_git(alice.clone, "fetch", "-q", "origin")                                   # feat/x lands on main
    run_git(alice.clone, "merge", "-q", "--ff-only", "origin/feat/x")
    run_git(alice.clone, "push", "-q", "origin", "HEAD:main")
    run_git(bob.clone, "pull", "-q", "--ff-only", "origin", "main")
    read_again(team, bob)
    data = blame.collect(bob.state, str(bob.clone / "pkg" / "billing.py") + ":1", here=str(bob.clone))
    (made,) = data["commits"]
    (s,) = made["sessions"]                                                         # the branch's guess yields
    assert made["commit"] == one and (s["name"], s["agent"], s["kind"], s["branch"], s["tied"]) == (
        "alice's feat/x", "claude", "team", "origin/feat/x", "record")
    assert "alice's feat/x (Claude Code through team sync" in blame.render(data)


def test_a_version_that_does_not_know_the_key_reads_alice_s_record_as_before(team, monkeypatch):  # noqa: F811
    share_commits(team)
    started(team)
    assert "commits" in sent(team, team.alice)[0]
    monkeypatch.setattr(recordfile, "ENTRY_OPTIONAL", ())                           # bob's machine reads as one
    read_again(team, team.bob)
    rec = Record(team.bob.state.record, readonly=True)
    try:
        (writer,) = rec.team_writers(rec.known_repo(common(team.bob)))
        followed = rec.team_session(sid_of(team.bob, "feat/x"))
    finally:
        rec.close()
    assert writer["person"] == "alice" and writer["verdict"] == "admitted" and writer["why"] == "unknown-field 1"
    assert followed is not None and followed["people"] == ["alice"]                # her branch, followed as before
    assert kept(team.bob) == []
