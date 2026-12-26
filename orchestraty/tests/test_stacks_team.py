"""Stacked work across people, on two machines (tests/team_harness.py): bob works on top of alice's
pushed branch; when alice changes a contract bob's changes use and pushes it, bob's agent hears to
update from her branch."""
import pytest

from helpers import spool_event
from orchestraty.coordinator.record import Record
from orchestraty.coordinator.team import session_id
from team_harness import BILLING, run_git, team  # noqa: F401  (fixtures)

pytestmark = pytest.mark.heavy        # git-heavy: the quick Windows run in CI leaves it to the full run

ANNOTATED = BILLING.replace("def charge(amount,", "def charge(amount: int,")     # a type changed: to review
USES = "from pkg.billing import charge\n\n\ndef bill():\n    return charge(3, 'EUR')\n"


def read_again(team, machine, seconds=150):  # noqa: F811
    team.clock.advance(seconds)
    machine.settle()


def test_a_teammates_branch_as_the_parent(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    alice.team_on()
    bob.team_on()
    alice.push_work("A1", "feat/x", "pkg/extra.py", "X = 1\n")
    read_again(team, bob)
    run_git(bob.clone, "fetch", "-q", "origin")
    top = bob.folder / "wt-B1"
    run_git(bob.clone, "worktree", "add", "-q", "-b", "mine", str(top), "origin/feat/x")   # bob builds on her branch
    bob.worktrees["B1"], bob.agents["B1"] = top, "claude"
    spool_event(bob.state.root, "B1", "SessionStart", top, ts=team.clock())
    bob.settle()
    bob.edit("B1", "pkg/bill.py", USES)
    bob.settle()
    parent = session_id(str(bob.clone / ".git"), "origin", "feat/x")
    rec = Record(bob.state.record, readonly=True)
    try:
        assert f"S2|{parent}|B1" in {f["key"] for f in rec.findings()}
    finally:
        rec.close()
    alice.edit("A1", "pkg/billing.py", ANNOTATED)
    changed = alice.commit("A1", "amount is an int")
    alice.push("A1")
    alice.settle()
    team.clock.advance(3)
    alice.settle()
    read_again(team, bob)
    rec = Record(bob.state.record, readonly=True)
    try:
        by_key = {f["key"]: f for f in rec.findings()}
        s1 = by_key[f"S1|pkg/billing.py::charge|{parent}|B1"]
        assert (s1["changer"], s1["receiver"], s1["detail"]["commits"]) == (parent, "B1", [changed])
        [note] = [n for n in rec.notes(session_id="B1") if n["finding_key"] == s1["key"]]
    finally:
        rec.close()
    assert note["text"].startswith("Orchestraty: This session builds on the work of teammate alice (branch feat/x), "
                                   "and that branch has moved on: in 1 commit your copy does not have")
    assert "Nobody on that branch is told from here" in note["text"]
