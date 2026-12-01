"""A teammate's published branch follows the changes that are still missing on main."""

import pytest

from orchestraty import events, status
from orchestraty.coordinator.record import Record
from team_harness import BILLING, REFUNDS, run_git, team  # noqa: F401  (fixture)

pytestmark = pytest.mark.heavy

BRANCH = "feat/changes"
TAX = BILLING.replace("currency)", "currency, tax)")
REGION = REFUNDS.replace("refund(amount)", "refund(amount, region)")


def start(team):
    team.alice.team_on()
    team.bob.team_on()
    team.bob.settle()


def shown(team):
    """Read through a normal team fetch and the same status as the CLI."""
    team.clock.advance(150)
    team.bob.settle()
    (repo,) = status.collect(team.bob.state)["repositories"]
    return repo["team"]["sessions"]


def row(machine, sid):
    record = Record(machine.state.record, readonly=True)
    try:
        return record.session(sid)
    finally:
        record.close()


def push_main(alice):
    run_git(alice.clone, "push", "-q", "origin", "HEAD:main")


def test_merged_branch_reappears_only_when_its_change_is_reverted(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    start(team)
    tip = alice.push_work("A1", BRANCH, "pkg/billing.py", TAX)
    (live,) = shown(team)
    sid = live["id"]
    assert live["changes"]["files"] == {"pkg/billing.py": "M"}

    (alice.clone / "unrelated.txt").write_text("unrelated work\n", encoding="utf-8")
    run_git(alice.clone, "add", "unrelated.txt")
    run_git(alice.clone, "commit", "-qm", "unrelated work on main")
    unrelated = run_git(alice.clone, "rev-parse", "HEAD")
    run_git(alice.clone, "merge", "--no-ff", "--no-edit", f"origin/{BRANCH}")
    merge = run_git(alice.clone, "rev-parse", "HEAD")
    assert run_git(alice.clone, "rev-parse", "HEAD^2") == tip
    push_main(alice)
    assert shown(team) == []
    ended = row(bob, sid)
    assert ended["state"] == "ended" and ended["note"].startswith("merged into the default branch")

    run_git(alice.clone, "revert", "--no-edit", unrelated)
    push_main(alice)
    assert shown(team) == []
    bob.close()                                              # the fork must still be known after a restart

    run_git(alice.clone, "revert", "--no-edit", "-m", "1", merge)
    revert = run_git(alice.clone, "rev-parse", "HEAD")
    push_main(alice)
    (live,) = shown(team)
    assert (live["id"], live["team"]["tip"]) == (sid, tip)
    assert live["changes"]["files"] == {"pkg/billing.py": "M"}
    assert live["note"] == "" and row(bob, sid)["state"] == "live"

    run_git(alice.clone, "revert", "--no-edit", revert)
    push_main(alice)
    assert shown(team) == []
    assert row(bob, sid)["state"] == "ended"


def test_first_read_after_a_merge_revert_finds_the_work(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    alice.team_on()
    tip = alice.push_work("A1", BRANCH, "pkg/billing.py", TAX)
    run_git(alice.clone, "merge", "--no-ff", "--no-edit", f"origin/{BRANCH}")
    run_git(alice.clone, "revert", "--no-edit", "-m", "1", "HEAD")
    push_main(alice)

    bob.team_on()
    (live,) = shown(team)
    assert live["team"]["tip"] == tip
    assert live["changes"]["files"] == {"pkg/billing.py": "M"}


def test_partial_cherry_pick_shows_only_the_remaining_change(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    start(team)
    alice.start("A1", BRANCH)
    alice.settle()
    alice.edit("A1", "pkg/billing.py", TAX)
    first = alice.commit("A1", "require tax")
    alice.edit("A1", "pkg/refunds.py", REGION)
    second = alice.commit("A1", "require a region for refunds")
    assert alice.push("A1", "-u") == second
    alice.settle()
    team.clock.advance(3)
    alice.settle()
    (live,) = shown(team)
    sid = live["id"]
    assert live["changes"]["files"] == {"pkg/billing.py": "M", "pkg/refunds.py": "M"}

    run_git(alice.clone, "cherry-pick", "-x", first)
    assert run_git(alice.clone, "rev-parse", "HEAD") != first
    push_main(alice)
    (live,) = shown(team)
    assert (live["id"], live["team"]["tip"]) == (sid, second)
    assert live["changes"]["files"] == {"pkg/refunds.py": "M"}
    assert [s["symbol"] for s in live["changes"]["symbols"]] == ["pkg/refunds.py::refund"]

    run_git(alice.clone, "cherry-pick", "-x", second)
    assert run_git(alice.clone, "rev-parse", "HEAD") != second
    push_main(alice)
    assert shown(team) == []
    ended = row(bob, sid)
    assert ended["state"] == "ended" and ended["note"].startswith("merged into the default branch")


def test_deleting_an_unmerged_branch_keeps_the_ended_reason(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    start(team)
    main = run_git(team.remote, "rev-parse", "refs/heads/main")
    alice.push_work("A1", BRANCH, "pkg/billing.py", TAX)
    (live,) = shown(team)
    sid = live["id"]
    run_git(team.remote, "update-ref", "-d", f"refs/heads/{BRANCH}")
    assert run_git(team.remote, "rev-parse", "refs/heads/main") == main

    for _ in range(2):
        assert shown(team) == []
        ended = row(bob, sid)
        assert (ended["state"], ended["note"]) == ("ended", "the branch is gone")
    record = Record(bob.state.record, readonly=True)
    try:
        (event,) = [e for e in events.read(record) if e["session"] == sid and e["event"] == "session_ended"]
    finally:
        record.close()
    assert event["ended"] == "the branch is gone"
