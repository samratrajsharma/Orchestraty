"""Regression tests for what the real-GitHub attack run showed: a teammate's record that was capped
once (verdict ignored) is dropped as a "rollback" when the cap lifts, though nobody changed it, and
a writer whose ref is gone stays in team_writers with its last verdict. Run from the repository with
orchestraty/tests on the path (see the report's appendix)."""
from orchestraty.coordinator.record import Record
from team_harness import BILLING, publish_raw, run_git, team  # noqa: F401  (team is a fixture)

TAX = BILLING.replace("currency)", "currency, tax)")


def writers(machine):
    rec = Record(machine.state.record, readonly=True)
    try:
        return {(w["person"], w["device"]): w for w in rec.team_writers(rec.repo_id(str(machine.clone / ".git")))}
    finally:
        rec.close()


def flood_then_lift(team):
    alice, bob = team.alice, team.bob
    alice.team_on()
    alice.push_work("A1", "feat/refunds", "pkg/billing.py", TAX)
    bob.team_on()
    bob.settle()
    device = alice.device()["id"]
    assert writers(bob)[("alice", device)]["verdict"] == "admitted"
    junk = [f"{i:012x}" for i in range(64)]
    for d in junk:                                        # 64 writers whose handle sorts before alice's
        publish_raw(team.remote, "aaaa", d, b"{}", "aaaa@example.com")
    team.clock.advance(150)
    bob.settle()
    assert writers(bob)[("alice", device)]["verdict"] == "ignored"          # capped: expected
    for d in junk:
        run_git(team.remote, "update-ref", "-d", f"refs/orchestraty/aaaa/{d}")
    team.clock.advance(150)
    bob.settle()
    return writers(bob), device


def test_a_capped_record_is_admitted_again_when_the_cap_lifts(team):  # noqa: F811
    rows, device = flood_then_lift(team)
    row = rows[("alice", device)]
    assert (row["verdict"], row["why"]) == ("admitted", ""), row


def test_a_writer_whose_ref_is_gone_leaves_team_writers(team):  # noqa: F811
    rows, _ = flood_then_lift(team)
    assert not [key for key in rows if key[0] == "aaaa"], sorted(rows)[:3]
