"""A teammate's branch stays as it was while the remote cannot be reached: a failed team fetch is
no damaged shadow, so nothing fetched is thrown away and the policy in force stays known."""
import pytest

from orchestraty import status
from team_harness import BILLING, NS, run_git, team  # noqa: F401 (fixture)

pytestmark = pytest.mark.heavy


def block(machine):
    (repo,) = status.collect(machine.state, now=machine.clock() / NS)["repositories"]
    return repo["team"]


def test_a_teammates_branch_stays_through_an_outage(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    alice.team_on()
    bob.team_on()
    tip = alice.push_work("A1", "feat/charge", "pkg/billing.py", BILLING.replace("currency)", "currency, tax)"))
    bob.clock.advance(150)
    bob.settle()
    assert [(s["branch"], s["team"]["tip"]) for s in block(bob)["sessions"]] == [("origin/feat/charge", tip)]
    run_git(bob.clone, "remote", "set-url", "origin", str(team.remote) + "-gone")        # out of reach
    for _ in range(2):
        bob.clock.advance(300)
        bob.settle()
    offline = block(bob)
    assert offline["fetch"]["ok"] is False
    assert [(s["branch"], s["team"]["tip"]) for s in offline["sessions"]] == [("origin/feat/charge", tip)]
    run_git(bob.clone, "remote", "set-url", "origin", str(team.remote))
