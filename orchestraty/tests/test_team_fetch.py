"""What one team fetch brings and keeps: the branches teammates' records name, each by its whole
name, and none of the others; one that is gone from the remote is not asked for again at every
fetch; and the shadow is pruned once it grew. And who is read when more write than one read takes."""
import os
import time
from pathlib import Path

import pytest

from orchestraty import remote
from orchestraty.paths import State
from orchestraty.team import admit, people, policy, recordfile, store, sync, teamfile, view
from team_harness import BILLING, NS, publish_raw, run_git, team  # noqa: F401  (fixtures)

DAY = 86400
TAX = BILLING.replace("currency)", "currency, tax)")


@pytest.fixture
def origin(tmp_path, repo, git):
    path = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", str(path))
    git(repo, "remote", "add", "origin", str(path))
    git(repo, "push", "-q", "origin", "HEAD:refs/heads/main")
    git(path, "symbolic-ref", "HEAD", "refs/heads/main")
    return path


@pytest.fixture
def shadow(state_root, repo):
    return remote.Shadow(State(state_root), str(repo / ".git"))


def branch(origin, name, text):
    """A branch on the remote with one commit of its own, whose one file holds `text`. Its tip."""
    blob = run_git(origin, "hash-object", "-w", "--stdin", data=text.encode("utf-8"))
    tree = run_git(origin, "mktree", data=f"100644 blob {blob}\tnew.txt\n".encode("utf-8"))
    tip = run_git(origin, "commit-tree", tree, "-p", "main", "-m", name, identity=("alice", "alice@example.com"))
    run_git(origin, "update-ref", f"refs/heads/{name}", tip)
    run_git(origin, "pack-refs", "--all")                  # names that differ in case only can then be beside each other
    return tip


def held(shadow, names):
    """{branch: its tip in the shadow} of those of `names` the shadow has."""
    found = {}
    for name in names:
        rc, out = shadow.git(["rev-parse", "--verify", "--quiet", store.head_ref("origin", name)])
        if rc == 0:
            found[name] = out.strip()
    return found


@pytest.fixture
def listings(monkeypatch):
    """How often the remote's branches were listed."""
    asked, heads = [], remote.Shadow.heads
    monkeypatch.setattr(remote.Shadow, "heads", lambda self, *a, **k: asked.append(1) or heads(self, *a, **k))
    return asked


def test_a_branch_whose_name_only_starts_like_a_named_one_is_not_fetched(shadow, origin, listings):
    tip, sibling = branch(origin, "x", "x\n"), branch(origin, "x1", "x1\n")
    assert store.fetch_records(shadow, str(origin), "origin", 1000, {"x": tip})
    assert held(shadow, ("x", "x1")) == {"x": tip}
    assert shadow.git(["cat-file", "-e", tip])[0] == 0 and shadow.git(["cat-file", "-e", sibling])[0] != 0
    assert listings == []                                  # every branch was there: one connection


def test_a_branch_the_remote_lost_is_asked_for_again_in_an_hour_or_for_another_tip(shadow, origin, listings):
    a, b = branch(origin, "feat/a", "a\n"), branch(origin, "feat/b", "b\n")
    names = {"feat/a": a, "feat/b": b}
    assert store.fetch_records(shadow, str(origin), "origin", 1000, names)
    run_git(origin, "update-ref", "-d", "refs/heads/feat/a")
    for now in (1120, 1240, 4600):
        assert store.fetch_records(shadow, str(origin), "origin", now, names)
        assert held(shadow, names) == {"feat/b": b} and len(listings) == 1
    assert store.fetch_records(shadow, str(origin), "origin", 4800, names) and len(listings) == 2
    again = branch(origin, "feat/a", "a, again\n")                           # pushed anew: its record says so
    assert store.fetch_records(shadow, str(origin), "origin", 4920, dict(names, **{"feat/a": again}))
    assert held(shadow, names) == {"feat/a": again, "feat/b": b} and len(listings) == 2
    assert teamfile.read(shadow)["missing"] == {}


def test_a_fetch_that_fails_keeps_what_was_read(shadow, origin):
    tip = branch(origin, "feat/a", "a\n")
    assert store.fetch_records(shadow, str(origin), "origin", 1000, {"feat/a": tip})
    away = Path(str(origin) + ".away")
    origin.rename(away)
    assert not store.fetch_records(shadow, str(origin), "origin", 1120, {"feat/a": tip})
    assert held(shadow, ("feat/a",)) == {"feat/a": tip} and teamfile.read(shadow)["fetch"]["failures"] == 1
    away.rename(origin)
    assert store.fetch_records(shadow, str(origin), "origin", 1240, {"feat/a": tip})


def test_a_branch_takes_the_place_of_a_folder(shadow, origin):
    inner = branch(origin, "feat/x", "x\n")
    assert store.fetch_records(shadow, str(origin), "origin", 1000, {"feat/x": inner})
    run_git(origin, "update-ref", "-d", "refs/heads/feat/x")
    outer = branch(origin, "feat", "feat\n")
    assert store.fetch_records(shadow, str(origin), "origin", 1120, {"feat": outer, "feat/x": inner})
    assert held(shadow, ("feat", "feat/x")) == {"feat": outer}


def test_branches_in_folders_that_differ_in_case_only_are_told_apart(shadow, origin):
    """On Windows and macOS git would keep both in one folder, and list the second under the
    first one's name: the teammate's branch would count as gone."""
    tips = {name: branch(origin, name, name + "\n") for name in ("Feature/login", "feature/signup", "feature/Login")}
    for now in (1000, 1120):
        assert store.fetch_records(shadow, str(origin), "origin", now, tips)
        store.drop_unnamed(shadow, "origin", tips)
        assert held(shadow, tips) == tips


def test_branches_no_record_names_any_more_are_dropped(shadow, origin):
    tips = {name: branch(origin, name, name + "\n") for name in ("feat/a", "feat/b")}
    assert store.fetch_records(shadow, str(origin), "origin", 1000, tips)
    shadow.git(["update-ref", "refs/orch-team/origin/heads/feat/a", tips["feat/a"]])      # where 0.3.0 kept it
    store.drop_unnamed(shadow, "origin", {"feat/b": tips["feat/b"]})
    rc, out = shadow.git(["for-each-ref", "--format=%(refname)", "refs/orch-team/origin/heads/"])
    assert out.split() == [store.head_ref("origin", "feat/b")]


def test_the_shadow_is_pruned_once_it_grew(shadow, origin, monkeypatch):
    kept = branch(origin, "feat/a", "kept\n")
    dropped = branch(origin, "feat/b", os.urandom(8000).hex())
    assert store.fetch_records(shadow, str(origin), "origin", 1000, {"feat/a": kept, "feat/b": dropped})
    store.drop_unnamed(shadow, "origin", {"feat/a": kept})
    old = time.time() - 4 * DAY
    for path in (Path(shadow.path) / "objects").rglob("*"):
        if path.is_file():
            os.utime(path, (old, old))
    rc, recent = shadow.git(["hash-object", "-w", "--stdin"], data=b"what a trial merge wrote\n")
    now = time.time()
    assert store.tidy(shadow, now) is False and shadow.git(["cat-file", "-e", dropped])[0] == 0      # it is small
    monkeypatch.setattr(store, "PRUNE_GROWTH", 1)
    assert store.tidy(shadow, now + DAY - 60) is False                      # looked at less than a day ago
    assert store.tidy(shadow, now + DAY + 60) is True
    assert shadow.git(["cat-file", "-e", dropped])[0] != 0
    assert shadow.git(["cat-file", "-e", kept])[0] == 0 and shadow.git(["cat-file", "-e", recent.strip()])[0] == 0
    assert store.tidy(shadow, now + 2 * DAY + 120) is False                 # it has not grown since


def test_a_shadow_that_cannot_be_pruned_is_tried_again_a_day_later(shadow, origin, monkeypatch):
    assert store.fetch_records(shadow, str(origin), "origin", 1000)
    monkeypatch.setattr(store, "PRUNE_GROWTH", 0)
    tries = []

    def fails(self, older):
        tries.append(older)
        raise remote.ShadowBroken("missing blob")
    monkeypatch.setattr(remote.Shadow, "prune", fails)
    with pytest.raises(remote.ShadowBroken):
        store.tidy(shadow, 5000)
    assert store.tidy(shadow, 5120) is False and len(tries) == 1


# ------------------------------------------------------------------------------- who is read

PEOPLE = people.People.parse("version: 1\npeople:\n" + "".join(
    f"  - handle: {name}\n    emails: [{name}@example.com]\n" for name in ("alice", "bob", "carol")))
SHARE = policy.parse("version: 1\nsync: on\nvisibility: private\n")
REFUSE = policy.parse("version: 1\nsync: on\nvisibility: private\npeople:\n  unlisted: refuse\n")


def test_each_persons_newest_device_is_read_before_anyones_second():
    times = {("alice", f"{n:012x}"): 1000 + n for n in range(70)}           # a person with 70 devices
    times.update({("bob", "b" * 12): 10, ("bob", "c" * 12): 20, ("unlisted-0a1b2c3d", "d" * 12): 5000,
                  ("carol", "e" * 12): 9_999_999})                          # dated after now: no newer than now
    order = admit.reading_order(times, PEOPLE, 2000)
    assert order[:3] == [("carol", "e" * 12), ("alice", f"{69:012x}"), ("bob", "c" * 12)]
    assert order[3:5] == [("alice", f"{68:012x}"), ("bob", "b" * 12)]
    assert order[5:8] == [("alice", f"{67:012x}"), ("alice", f"{66:012x}"), ("unlisted-0a1b2c3d", "d" * 12)]
    assert order[8:] == [("alice", f"{n:012x}") for n in range(65, -1, -1)]


@pytest.mark.parametrize("where", ["ref", "branch"])
def test_writers_nobody_could_admit_take_no_place(monkeypatch, where):
    """70 records of aaaa, whom people.yml does not list, and one of alice's: hers is read."""
    read = []

    def tip(shadow, *args):
        read.append(args[0] if where == "ref" else (args[1].person, args[1].device))
        return admit.Tip("c" * 40, "alice@example.com", b"{}", "")
    monkeypatch.setattr(admit, "read_tip", tip)
    monkeypatch.setattr(store, "read_file", tip)
    made = [("aaaa", f"{n:012x}") for n in range(70)] + [("alice", "a" * 12), ("unlisted-0a1b2c3d", "d" * 12)]
    found = ([store.Ref(p, d, (p, d), "c" * 40, 100) for p, d in made], []) if where == "ref" else \
        ([], [store.File(p, d, "b" * 40, 2, "c" * 40, "x@example.com", 100) for p, d in made])
    tips, stores = sync.read_in_turn(None, "origin", *found, PEOPLE, SHARE, 1000)
    assert read == [("alice", "a" * 12), ("unlisted-0a1b2c3d", "d" * 12)]
    assert {t.why for (p, _), t in tips.items() if p == "aaaa"} == {"unlisted"} and len(tips) == 72
    assert set(stores.values()) == {where}
    read.clear()
    tips, _ = sync.read_in_turn(None, "origin", *found, PEOPLE, REFUSE, 1000)
    assert read == [("alice", "a" * 12)] and tips["unlisted-0a1b2c3d", "d" * 12].why == "unlisted"


def test_no_more_than_64_writers_and_4_mib_are_read(monkeypatch):
    blob = b"x" * recordfile.MAX_BYTES
    monkeypatch.setattr(admit, "read_tip", lambda shadow, ref, budget: (
        admit.Tip("c" * 40, "", blob, "") if budget >= len(blob) else admit.Tip("c" * 40, "", None, "cap:bytes")))
    names = [f"p{n:02d}" for n in range(70)]
    folks = people.People.parse("version: 1\npeople:\n" + "".join(
        f"  - handle: {name}\n    emails: [{name}@example.com]\n" for name in names))
    refs = [store.Ref(name, "a" * 12, name, "c" * 40, 100 + n) for n, name in enumerate(names)]
    tips, _ = sync.read_in_turn(None, "origin", refs, [], folks, SHARE, 1000)
    newest = [tips[name, "a" * 12].why for name in reversed(names)]
    assert newest == [""] * 16 + ["cap:bytes"] * 48 + ["cap:writers"] * 6


def test_a_writer_in_both_stores_is_read_by_its_higher_seq(monkeypatch):
    def sealed(seq):
        return recordfile.dumps(recordfile.Record("alice", "a" * 12, "", seq, 0, "0.3.1", "c" * 40, ()))
    monkeypatch.setattr(admit, "read_tip", lambda shadow, ref, budget: admit.Tip("r" * 40, "", sealed(ref), ""))
    monkeypatch.setattr(store, "read_file", lambda shadow, name, file, budget: admit.Tip("f" * 40, "", sealed(file.size), ""))
    for in_ref, in_branch, where in ((4, 3, "ref"), (3, 4, "branch"), (3, 3, "ref")):
        tips, stores = sync.read_in_turn(None, "origin", [store.Ref("alice", "a" * 12, in_ref, "r" * 40, 5)],
                                         [store.File("alice", "a" * 12, "b" * 40, in_branch, "f" * 40, "", 9)], PEOPLE,
                                         SHARE, 1000)
        assert stores == {("alice", "a" * 12): where}


# ------------------------------------------------------------------------------- what status says

def writer(person, device, verdict="dropped", why="unlisted", where="ref"):
    return {"person": person, "device": device, "label": "", "store": where, "written": "", "verdict": verdict,
            "why": why, "entries": []}


def left_out(writers):
    block = {"on": True, "remote": "origin", "me": None, "sent": None, "withheld_24h": [], "fetch": None, "sessions": [],
             "policy": {"blob": "", "visibility": "", "why": "off", "fix": "", "widened": [], "sync": False},
             "writers": writers}
    return [line.strip() for line in view.lines(block) if line.startswith(("    dropped: ", "    ignored: "))]


def test_status_says_which_limit_left_a_record_out_and_counts_the_same_ones_together():
    assert left_out([writer("aaaa", f"{n:012x}") for n in range(70)]) == [
        "dropped: 70 records of aaaa (aaaa is not in people.yml)"]
    assert left_out([writer("alice", "a" * 12, "ignored", "cap:writers"), writer("alice", "b" * 12, "ignored", "cap:devices"),
                     writer("alice", "c" * 12, "ignored", "cap:bytes", "branch"), writer("bob", "", "ignored", "cap 1")]) == [
        f"ignored: refs/orchestraty/alice/{'a' * 12} (past the 64 writers one read takes)",
        f"ignored: refs/orchestraty/alice/{'b' * 12} (four of alice's devices have newer records)",
        f"ignored: records/alice/{'c' * 12}.json on orchestraty/records (past the 4 MiB one read takes)",
        "ignored: bob's record (past one read's limits)"]


# ------------------------------------------------------------------------------- on two machines

@pytest.mark.heavy
def test_bob_reads_alice_past_a_crowd_nobody_lists(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    alice.team_on()
    alice.push_work("A1", "x", "pkg/billing.py", TAX)
    sibling = run_git(team.remote, "commit-tree", "main^{tree}", "-p", "main", "-m", "sibling",
                      identity=("eve", "eve@example.com"))
    run_git(team.remote, "update-ref", "refs/heads/x1", sibling)
    for n in range(admit.MAX_WRITERS):
        publish_raw(team.remote, "aaaa", f"{n:012x}", b"{}", "aaaa@example.com", team.clock() / NS)
    bob.team_on()
    bob.settle()
    shadow = remote.Shadow(bob.state, str(bob.clone / ".git"))
    assert [s["branch"] for s in bob.coordinator().sessions.values() if s["agent"] == "team"] == ["origin/x"]
    assert shadow.git(["cat-file", "-e", sibling])[0] != 0
