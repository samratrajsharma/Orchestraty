"""Teammates' records, read: the team fetch brings every writer's ref and the branches records name
into the shadow (at the coordinator's start, every team_fetch_minutes and right after its own
push), and each record goes through the incoming gate into team_writers. This device's own
record is skipped and the person's other devices are read. A record held back by one read's
limits is admitted again once they allow. A failed fetch keeps what was read and waits longer;
the fetch prunes nothing of the cloud fetch's."""
import os
from dataclasses import replace

import pytest

from orchestraty import config, remote, status
from orchestraty.coordinator.record import Record
from orchestraty.team import admit, identity, recordfile, store, teamfile, view
from team_harness import BILLING, NS, Machine, publish_raw, run_git, team  # noqa: F401  (fixtures)

pytestmark = pytest.mark.heavy        # git-heavy: the quick Windows run in CI leaves it to the full run

TAX = BILLING.replace("currency)", "currency, tax)")
DEVICE = "0123456789ab"


def common(machine):
    return str(machine.clone / ".git")


def writers(machine):
    rec = Record(machine.state.record, readonly=True)
    try:
        return {(w["person"], w["device"]): w for w in rec.team_writers(rec.repo_id(common(machine)))}
    finally:
        rec.close()


def fetched(machine):
    return teamfile.read(remote.Shadow(machine.state, common(machine))).get("fetch") or {}


def shadow_refs(machine, prefix):
    rc, out = remote.Shadow(machine.state, common(machine)).git(["for-each-ref", "--format=%(refname)", prefix])
    return out.split()


def publish_fallback(remote_path, record, parent="", when=None):
    """Make one fallback tip with the writer's payload, as a new root or an append."""
    oid = run_git(remote_path, "hash-object", "-w", "--stdin", data=recordfile.dumps(record))
    for mode, kind, name in (("100644", "blob", DEVICE + ".json"), ("040000", "tree", "alice"),
                             ("040000", "tree", "records")):
        oid = run_git(remote_path, "mktree", data=f"{mode} {kind} {oid}\t{name}\n".encode("ascii"))
    tip = run_git(remote_path, "commit-tree", oid, *(["-p", parent] if parent else []),
                  "-m", "record after fetch" if parent else "fallback record",
                  identity=("alice", "alice@example.com"), when=when)
    run_git(remote_path, "update-ref", store.BRANCH, tip)
    return tip


@pytest.mark.parametrize("change", ["append", "compact", "same-seq-edit"])
def test_fallback_reader_keeps_an_admitted_record_only_when_the_bytes_match(team, change):  # noqa: F811
    bob = team.bob
    written = recordfile.minute(team.clock() / NS)
    base = run_git(team.remote, "rev-parse", "refs/heads/main")
    policy = run_git(team.remote, "rev-parse", base + ":.orchestraty/policy.yml")
    entry = recordfile.Entry("s-123456789abc", "claude", "live", written, written, 0, "", "feat/work", base)
    record = recordfile.Record("alice", DEVICE, "", 3, written, "0.2.0", policy, (entry,))
    before = publish_fallback(team.remote, record)
    bob.team_on()
    bob.settle()
    row = writers(bob)[("alice", DEVICE)]
    assert (row["seq"], row["verdict"], row["commit_id"]) == (3, "admitted", before)

    if change == "same-seq-edit":
        record = replace(record, sessions=(replace(entry, branch="feat/rewritten"),))
    if change == "compact":
        after = run_git(team.remote, "commit-tree", before + "^{tree}", "-m", "compacted record",
                        identity=("alice", "alice@example.com"))
        run_git(team.remote, "update-ref", store.BRANCH, after)
    else:
        after = publish_fallback(team.remote, record, parent=before)
    assert after != before
    team.clock.advance(150)
    bob.settle()
    row = writers(bob)[("alice", DEVICE)]
    if change == "same-seq-edit":
        assert (row["verdict"], row["why"], row["entries"]) == ("dropped", "rollback", [])
        bob.close()                                                              # A rejected copy cannot reset the sequence.
        bob.settle()
        row = writers(bob)[("alice", DEVICE)]
        assert (row["verdict"], row["why"]) == ("dropped", "rollback")
        publish_fallback(team.remote, replace(record, sessions=()), parent=after)
        team.clock.advance(150)
        bob.settle()
        row = writers(bob)[("alice", DEVICE)]
        assert (row["verdict"], row["why"]) == ("dropped", "rollback")
    else:
        assert (row["seq"], row["verdict"], row["why"]) == (3, "admitted", "")
        assert row["entries"][0]["branch"] == "feat/work"
        assert row["commit_id"] == (after if change == "compact" else before)


def test_bob_reads_alices_record_after_one_fetch(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    alice.team_on()
    alice.push_work("A1", "feat/refunds", "pkg/billing.py", TAX)
    bob.team_on()
    bob.settle()                                                                   # a fetch at its start
    device = alice.device()["id"]
    row = writers(bob)[("alice", device)]
    assert row["verdict"] == "admitted" and row["store"] == "ref"
    assert [(e["agent"], e["branch"], e["pushed"]) for e in row["entries"]] == [("claude", "feat/refunds", True)]
    status = fetched(bob)
    assert status["ok"] is True and status["writers"] == 1
    assert shadow_refs(bob, "refs/orch-team/origin/heads/") == [store.head_ref("origin", "feat/refunds")]


def test_own_device_skipped_own_other_device_read(team, tmp_path):  # noqa: F811
    alice = team.alice
    alice.team_on()
    alice.push_work("A1", "feat/refunds", "pkg/billing.py", TAX)
    laptop = Machine(tmp_path, "laptop", "alice@example.com", team.remote, alice.git, team.clock)
    try:
        laptop.team_on()                                                           # alice again, another device
        laptop.settle()
        here, there = alice.device()["id"], laptop.device()["id"]
        assert here != there
        assert writers(laptop)[("alice", here)]["verdict"] == "admitted"            # your work on another machine
        team.clock.advance(150)
        alice.settle()
        assert ("alice", here) not in writers(alice)                               # this device's own: skipped
    finally:
        laptop.close()


def test_a_ref_that_is_not_a_record_is_reported(team):  # noqa: F811
    bob = team.bob
    code = run_git(team.remote, "rev-parse", "main")                               # a code commit, not a record
    run_git(team.remote, "update-ref", "refs/orchestraty/alice/0123456789ab", code)
    bob.team_on()
    bob.settle()
    row = writers(bob)[("alice", "0123456789ab")]
    assert (row["verdict"], row["why"]) == ("dropped", "not-a-record")


def test_offline_keeps_last_state_and_backs_off(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    alice.team_on()
    alice.push_work("A1", "feat/refunds", "pkg/billing.py", TAX)
    bob.team_on()
    bob.settle()
    device = alice.device()["id"]
    assert writers(bob)[("alice", device)]["verdict"] == "admitted"
    away = str(team.remote) + ".away"
    os.rename(team.remote, away)                                                    # the remote cannot be read
    try:
        team.clock.advance(150)
        bob.settle()
        status = fetched(bob)
        assert status["ok"] is False and status["failures"] == 1 and status["error"]
        assert status["next"] - status["at"] >= 2 * 120                             # it waits longer
        assert writers(bob)[("alice", device)]["verdict"] == "admitted"            # what was read stays
    finally:
        os.rename(away, team.remote)
    team.clock.advance(status["next"] - status["at"])
    bob.settle()
    status = fetched(bob)
    assert status["ok"] is True and status["failures"] == 0


def test_fetch_due_within_two_and_a_half_minutes(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    alice.team_on()
    bob.team_on()
    bob.settle()
    first = fetched(bob)
    assert 0.8 * 120 <= first["next"] - first["at"] <= 1.2 * 120                    # two minutes, give or take a fifth
    alice.push_work("A1", "feat/refunds", "pkg/billing.py", TAX)
    team.clock.advance(150 - 3)                                                     # push_work moved it 3 s on
    bob.settle()
    assert fetched(bob)["at"] > first["at"]
    assert ("alice", alice.device()["id"]) in writers(bob)


def test_team_fetch_never_prunes_cloud_refs(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    run_git(alice.clone, "push", "-q", "origin", "main:refs/heads/claude/fix-tax")  # a cloud agent's branch
    remote.save_settings(bob.state, common(bob), on=True, remote="origin", patterns=["claude/*"])
    chosen = remote.settings(config.load(bob.state), common(bob))
    assert remote.fetch_now(bob.state, common(bob), chosen, 300)["ok"]
    assert "refs/orch/origin/claude/fix-tax" in shadow_refs(bob, "refs/orch/origin/")
    bob.team_on()
    bob.settle()
    assert fetched(bob)["ok"] is True
    assert "refs/orch/origin/claude/fix-tax" in shadow_refs(bob, "refs/orch/origin/")


def test_named_branch_missing_on_remote_does_not_fail_the_fetch(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    alice.team_on()
    alice.push_work("A1", "feat/refunds", "pkg/billing.py", TAX)
    alice.push_work("A2", "feat/invoices", "pkg/invoices.py", "def total():\n    return 1\n")
    run_git(team.remote, "update-ref", "-d", "refs/heads/feat/refunds")           # gone, though the record names it
    bob.team_on()
    bob.settle()
    assert fetched(bob)["ok"] is True
    assert shadow_refs(bob, "refs/orch-team/origin/heads/") == [store.head_ref("origin", "feat/invoices")]
    shadow = remote.Shadow(bob.state, common(bob))
    outbox = store.Outbox(shadow, "origin", "bob", identity.Device.load(bob.state).id, "bob@example.com")
    assert outbox.remote_tip() == ""                                               # bob has sent nothing yet
    assert NS


# One read takes at most 64 writers and four devices a person: a record past either is ignored,
# not judged, so the record admitted before it must pass again once the limit allows. The tests
# lower the limit to three writers; only newer records in alice's own name come before hers.
FILLER = [f"{n:012x}" for n in range(3)]
FORGED = [f"f0000000000{n}" for n in range(4)]              # four more devices of alice's


@pytest.fixture
def three_writers(monkeypatch):
    monkeypatch.setattr(admit, "MAX_WRITERS", len(FILLER))
    monkeypatch.setattr(admit, "MAX_FETCH_BYTES", len(FILLER) * recordfile.MAX_BYTES)


def a_record(team, device=DEVICE, seq=3, ahead=0):
    """alice's record of `device`, written now (or `ahead` seconds later), with one live session."""
    written = recordfile.minute(team.clock() / NS + ahead)
    base = run_git(team.remote, "rev-parse", "refs/heads/main")
    policy = run_git(team.remote, "rev-parse", base + ":.orchestraty/policy.yml")
    entry = recordfile.Entry("s-123456789abc", "claude", "live", written, written, 0, "", "feat/work", base)
    return recordfile.Record("alice", device, "", seq, written, "0.2.0", policy, (entry,))


def publish_alice(team, record, when=None):
    """alice's record as her ref, committed when it was written unless `when` says otherwise."""
    return publish_raw(team.remote, "alice", record.device, recordfile.dumps(record), "alice@example.com",
                       record.written if when is None else when)


def branch_tip(team, tree, parent):
    tip = run_git(team.remote, "commit-tree", tree, "-p", parent, "-m", "records",
                  identity=("alice", "alice@example.com"), when=team.clock() / NS)
    run_git(team.remote, "update-ref", store.BRANCH, tip)
    return tip


def fill(team, where, parent="", data=b"{}", devices=FILLER):
    """Newer records of alice's other devices, each holding `data`: as record refs, or added to
    the records branch on top of `parent`. Returns the branch's new tip ("" for refs)."""
    team.clock.advance(60)
    if where == "ref":
        for device in devices:
            publish_raw(team.remote, "alice", device, data, "alice@example.com", team.clock() / NS)
        return ""

    def tree(lines):
        return run_git(team.remote, "mktree", data="".join(lines).encode("ascii"))

    blob = run_git(team.remote, "hash-object", "-w", "--stdin", data=data)
    hers = run_git(team.remote, "ls-tree", parent + ":records/alice").splitlines()
    alice = tree([f"{line}\n" for line in hers] + [f"100644 blob {blob}\t{device}.json\n" for device in devices])
    records = tree([f"040000 tree {alice}\talice\n"])
    return branch_tip(team, tree([f"040000 tree {records}\trecords\n"]), parent)


def empty(team, devices=FILLER):
    for device in devices:
        run_git(team.remote, "update-ref", "-d", f"refs/orchestraty/alice/{device}")


def read_again(team):
    team.clock.advance(150)
    team.bob.settle()
    return writers(team.bob)[("alice", DEVICE)]


@pytest.mark.parametrize("where", ["ref", "branch"])
def test_a_record_past_the_writer_limit_is_admitted_again_once_the_limit_allows(team, three_writers, where):  # noqa: F811
    bob = team.bob
    record = a_record(team)
    admitted = (publish_alice(team, record) if where == "ref"
                else publish_fallback(team.remote, record, when=record.written))
    bob.team_on()
    bob.settle()
    assert writers(bob)[("alice", DEVICE)]["verdict"] == "admitted"

    filled = fill(team, where, admitted)
    row = read_again(team)
    assert (row["verdict"], row["why"], row["seq"]) == ("ignored", "cap:writers", 3)          # not read
    assert {writers(bob)[("alice", device)]["verdict"] for device in FILLER} == {"dropped"}

    if where == "ref":
        empty(team)
    else:
        branch_tip(team, run_git(team.remote, "rev-parse", admitted + "^{tree}"), filled)
    row = read_again(team)
    assert (row["verdict"], row["why"], row["seq"], row["commit_id"]) == ("admitted", "", 3, admitted)
    assert [e["branch"] for e in row["entries"]] == ["feat/work"]


def test_a_record_that_moves_to_the_records_branch_past_the_writer_limit_is_admitted_again(team, three_writers):  # noqa: F811
    bob = team.bob
    record = a_record(team)
    publish_alice(team, record)
    bob.team_on()
    bob.settle()
    assert writers(bob)[("alice", DEVICE)]["store"] == "ref"

    run_git(team.remote, "update-ref", "-d", f"refs/orchestraty/alice/{DEVICE}")   # the same record, on the branch
    moved = publish_fallback(team.remote, record, when=record.written)
    filled = fill(team, "branch", moved)
    row = read_again(team)
    assert (row["verdict"], row["seq"]) == ("ignored", 3)

    branch_tip(team, run_git(team.remote, "rev-parse", moved + "^{tree}"), filled)
    row = read_again(team)
    assert (row["verdict"], row["why"], row["seq"], row["commit_id"]) == ("admitted", "", 3, moved)
    assert row["store"] == "branch"


def test_a_device_past_the_four_device_limit_is_admitted_again_once_the_limit_allows(team):  # noqa: F811
    bob = team.bob
    admitted = publish_alice(team, a_record(team))
    bob.team_on()
    bob.settle()
    for device in FORGED:                                                       # newer: written a day ahead
        publish_alice(team, a_record(team, device=device, seq=1, ahead=86_400))
    row = read_again(team)
    assert (row["verdict"], row["why"], row["seq"]) == ("ignored", "cap:devices", 3)
    assert {writers(bob)[("alice", device)]["verdict"] for device in FORGED} == {"admitted"}

    empty(team, FORGED)
    row = read_again(team)
    assert (row["verdict"], row["why"], row["seq"], row["commit_id"]) == ("admitted", "", 3, admitted)


@pytest.mark.parametrize("planted", ["before", "during"])
def test_an_older_record_stays_dropped_through_the_writer_limit(team, three_writers, planted):  # noqa: F811
    bob, start = team.bob, team.clock() / NS
    publish_alice(team, a_record(team))
    bob.team_on()
    bob.settle()
    assert writers(bob)[("alice", DEVICE)]["verdict"] == "admitted"
    if planted == "before":
        publish_alice(team, a_record(team, seq=2))
        row = read_again(team)
        assert (row["verdict"], row["why"]) == ("dropped", "rollback")
    fill(team, "ref")
    assert read_again(team)["verdict"] == "ignored"
    if planted == "during":
        publish_alice(team, a_record(team, seq=2), when=start)
        assert read_again(team)["verdict"] == "ignored"

    empty(team)
    row = read_again(team)
    assert (row["verdict"], row["why"], row["seq"]) == ("dropped", "rollback", 3)


@pytest.mark.parametrize("planted", ["before", "during"])
def test_an_edit_at_the_same_seq_stays_dropped_through_the_size_limit(team, three_writers, monkeypatch, planted):  # noqa: F811
    """Past 4 MiB a tip is not read, though its commit is known: the row keeps the one admitted."""
    monkeypatch.setattr(admit, "MAX_WRITERS", 64)
    bob, start = team.bob, team.clock() / NS
    publish_alice(team, a_record(team))
    bob.team_on()
    bob.settle()
    if planted == "before":
        publish_alice(team, a_record(team, ahead=60))                       # seq 3 again, other bytes
        assert read_again(team)["why"] == "rollback"
    fill(team, "ref", data=b" " * recordfile.MAX_BYTES)                     # they take all that one read may
    if planted == "during":
        publish_alice(team, a_record(team, ahead=60), when=start)
    row = read_again(team)
    assert (row["verdict"], row["why"]) == ("ignored", "cap:bytes")

    empty(team)
    row = read_again(team)
    assert (row["verdict"], row["why"], row["seq"]) == ("dropped", "rollback", 3)


def test_an_ignored_row_naming_a_tip_never_read_does_not_let_an_older_record_through(team):  # noqa: F811
    """0.3.0 kept in an ignored row the commit of a tip past the 4 MiB limit, never read."""
    bob = team.bob
    older = publish_alice(team, a_record(team, seq=2))
    bob.team_on()
    bob.settle()
    publish_alice(team, a_record(team))
    row = read_again(team)
    assert (row["verdict"], row["seq"]) == ("admitted", 3)

    run_git(team.remote, "update-ref", f"refs/orchestraty/alice/{DEVICE}", older)    # back to seq 2
    rec = Record(bob.state.record)
    try:
        rec.put_team_writer(dict(row, verdict="ignored", why="cap 1", commit_id=older, written=0, entries=[]))
    finally:
        rec.close()
    row = read_again(team)
    assert (row["verdict"], row["why"], row["seq"]) == ("dropped", "rollback", 3)


def team_status(machine):
    block = status.collect(machine.state, now=machine.clock() / NS)["repositories"][0]["team"]
    return [(w["person"], w["device"], w["verdict"]) for w in block["writers"]], "\n".join(view.lines(block))


def test_a_writer_whose_record_is_gone_is_not_listed_and_its_seq_still_holds(team):  # noqa: F811
    bob, ref = team.bob, f"refs/orchestraty/alice/{DEVICE}"
    older = publish_alice(team, a_record(team, seq=2))
    admitted = publish_alice(team, a_record(team))
    bob.team_on()
    bob.settle()
    assert team_status(bob)[0] == [("alice", DEVICE, "admitted")]

    run_git(team.remote, "update-ref", "-d", ref)                   # orch team off --forget, or an admin's clean-up
    row = read_again(team)
    assert (row["verdict"], row["why"], row["seq"], row["commit_id"], row["entries"]) == ("gone", "", 3, admitted, [])
    writers_shown, text = team_status(bob)
    assert writers_shown == [] and "alice" not in text
    read = row["read"]
    assert read_again(team)["read"] == read                         # said once, not at every fetch

    run_git(team.remote, "update-ref", ref, older)                  # an older record in its place
    row = read_again(team)
    assert (row["verdict"], row["why"], row["seq"]) == ("dropped", "rollback", 3)
    run_git(team.remote, "update-ref", "-d", ref)
    assert read_again(team)["verdict"] == "gone"

    publish_alice(team, a_record(team, seq=4))
    row = read_again(team)
    assert (row["verdict"], row["seq"]) == ("admitted", 4)


def test_the_same_record_back_after_it_was_gone_is_admitted(team):  # noqa: F811
    bob, ref = team.bob, f"refs/orchestraty/alice/{DEVICE}"
    admitted = publish_alice(team, a_record(team))
    bob.team_on()
    bob.settle()
    run_git(team.remote, "update-ref", "-d", ref)
    assert read_again(team)["verdict"] == "gone"
    run_git(team.remote, "update-ref", ref, admitted)
    row = read_again(team)
    assert (row["verdict"], row["seq"], row["commit_id"]) == ("admitted", 3, admitted)


def test_a_writer_of_the_remote_synced_before_is_not_listed(team):  # noqa: F811
    bob = team.bob
    publish_alice(team, a_record(team))
    bob.team_on()
    bob.settle()
    rec = Record(bob.state.record)
    try:
        row = writers(bob)[("alice", DEVICE)]
        rec.put_team_writer(dict(row, remote="old", person="carol"))
    finally:
        rec.close()
    assert team_status(bob)[0] == [("alice", DEVICE, "admitted")]
