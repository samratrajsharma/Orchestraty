"""share.commits: the ids and patch ids of each shared session's commits the remote has, in its record
(team/policy.py, team/recordfile.py, team/seal.py, team/snapshot.py, team/commits.py), and the
incoming gate on a teammate's (team/admit.py)."""
import copy
import hashlib
import json
from contextlib import closing

import pytest

from orchestraty import cli
from orchestraty.coordinator.record import Record
from orchestraty.know import commits as known
from orchestraty.paths import State
from orchestraty.team import commits, identity, policy, recordfile, seal, snapshot
from test_team_admit import READER, reader, verdict
from test_team_recordfile import EXAMPLE, canonical
from test_team_seal import ALL_ON, ME, NOW, effective, facts, only, projection, sha, token, device  # noqa: F401

NS = 1_000_000_000
PUSHED = ALL_ON.replace("  activity: true\n", "  activity: true\n  commits: pushed\n")
PUSHED_READER = READER.replace("  activity: true\n", "  activity: true\n  commits: pushed\n")
PAIRS = ((sha(20), sha(21)), (sha(22), ""))                          # the newest first; a merge has no patch id
TO = recordfile.Pushed("refs/heads/feat/PAY-142-refunds", sha(4))
MADE = recordfile.Commits(tuple((sha(30 + i), sha(60 + i)) for i in range(3)))


def with_commits(obj=EXAMPLE, ids=PAIRS, more=0, session=0):
    r = copy.deepcopy(obj)
    r["sessions"][session]["commits"] = {"ids": [list(p) for p in ids], "more": more}
    return r


def pushed_facts(**changes):
    return facts(**dict(dict(pushed=TO, work=None, commits=MADE), **changes))


def seal_with(device, *sessions, text=PUSHED):
    out = seal.seal(projection(*sessions), effective(text), ME, device, 7, NOW)
    assert out.held == "" and out.data is not None
    seal.verify(out.data)
    return out


# ------------------------------------------------------------------------------- the policy key
def test_share_commits_is_none_unless_the_policy_says_pushed():
    assert policy.parse(ALL_ON).commits == "none" and policy.parse(PUSHED).commits == "pushed"
    wrong = policy.parse(PUSHED.replace("commits: pushed", "commits: all"))
    assert wrong.problem == (policy.CANNOT_READ, f"fix {policy.FILE} line 9: share.commits is none or pushed")
    assert policy.parse(PUSHED).normalised()["share"]["commits"] == "pushed"
    assert policy.from_normalised(policy.parse(PUSHED).normalised()).commits == "pushed"


def test_the_least_of_the_copies_and_the_narrowing_is_shared():
    force, agreed = policy.parse(PUSHED), policy.parse(ALL_ON)
    assert policy.effective(force, agreed).commits == "none"                     # agreed to before it was asked
    assert policy.widened(force, agreed) == ["share.commits: none to pushed"]
    assert policy.effective(force, force).commits == "pushed"
    assert policy.effective(agreed, force).commits == "none"                     # the copy in force says none
    assert policy.effective(force, force, narrow={"commits": "none"}).commits == "none"
    unreadable = policy.effective(force, force, narrow={"commits": "all"})
    assert unreadable.commits == "none" and policy.NARROW_NOTE in unreadable.notes


def test_a_version_that_does_not_know_the_key_takes_the_policy_and_grants_nothing(monkeypatch):
    monkeypatch.setattr(policy, "SHARE_KEYS", ("claims", "task", "unpushed", "activity"))   # as such a version
    older = policy.parse(PUSHED)
    assert older.sync_on() and older.ignored == ("share.commits",)


def test_orch_team_check_takes_pushed_and_names_the_line_of_a_wrong_value(tmp_path, capsys):
    folder = tmp_path / ".orchestraty"
    folder.mkdir()
    (folder / "policy.yml").write_text(PUSHED, encoding="utf-8")
    assert cli.main(["team", "check", str(tmp_path)]) == 0
    assert capsys.readouterr().out == "policy.yml: ok\n"
    (folder / "policy.yml").write_text(PUSHED.replace("commits: pushed", "commits: all"), encoding="utf-8")
    assert cli.main(["team", "check", str(tmp_path)]) == 1
    assert "line 9: share.commits is none or pushed" in capsys.readouterr().out


# ------------------------------------------------------------------------------- the record file
def test_a_sessions_commits_round_trip_and_a_record_without_them_is_as_before():
    parsed = recordfile.parse_structure(canonical(with_commits()))
    first, second = parsed.record.sessions
    assert parsed.unknown == 0 and first.commits == recordfile.Commits(PAIRS, 0) and second.commits is None
    assert recordfile.dumps(parsed.record) == canonical(with_commits())
    plain = recordfile.parse_structure(canonical(EXAMPLE)).record
    assert recordfile.dumps(plain) == canonical(EXAMPLE) and b"commits" not in recordfile.dumps(plain)
    for wrong in (with_commits(ids=[(sha(i), "") for i in range(recordfile.MAX_COMMITS + 1)]),     # past the cap
                  with_commits(ids=[(sha(1),)]), with_commits(more="2")):
        with pytest.raises(recordfile.Refused):
            recordfile.parse_structure(canonical(wrong))


def test_an_older_reader_drops_the_commits_and_takes_the_rest(monkeypatch):
    """A version before share.commits does what recordfile does with any key it does not know: it
    drops it, counts it, and takes the record, as it would have been without it."""
    blob = canonical(with_commits())
    monkeypatch.setattr(recordfile, "ENTRY_OPTIONAL", ())                       # a session's keys as it knows them
    parsed = recordfile.parse_structure(blob)
    assert parsed.unknown == 1 and all(e.commits is None for e in parsed.record.sessions)
    assert recordfile.dumps(parsed.record) == canonical(EXAMPLE)                # the rest exactly as it was
    taken = verdict(blob)
    assert taken.why == "" and len(taken.record.sessions) == 2 and taken.discarded["unknown-field"] == 1
    assert taken.record.sessions[0].pushed == recordfile.Pushed(*EXAMPLE["sessions"][0]["pushed"].values())


# ------------------------------------------------------------------------------- the outgoing gate
def test_none_shares_nothing_new(device):
    out = seal_with(device, pushed_facts(), text=ALL_ON)                         # no commits key: none
    assert only(out).commits is None and b"commits" not in out.data
    assert out.data == seal_with(device, pushed_facts(commits=None), text=ALL_ON).data      # byte for byte as before


def test_pushed_shares_a_pushed_sessions_commits_and_nothing_of_an_unpushed_one(device):
    out = seal_with(device, pushed_facts(), facts(id="s-0b1d77c2e4aa", branch="feat/invoices", commits=MADE))
    first, second = out.record.sessions
    assert first.commits == MADE and second.commits is None and second.work is not None
    assert json.loads(out.data)["sessions"][0]["commits"] == {"ids": [list(p) for p in MADE.ids], "more": 0}


def test_the_newest_fifty_go_and_the_rest_are_counted(device):
    many = recordfile.Commits(tuple((sha(100 + i), "") for i in range(recordfile.MAX_COMMITS + 7)), 2)
    kept = only(seal_with(device, pushed_facts(commits=many))).commits
    assert kept.ids == many.ids[:recordfile.MAX_COMMITS] and kept.more == 9


def test_a_value_that_looks_like_a_secret_is_withheld_with_its_commit(device):
    secret, key = token(), "AK" + "IA" + "Q7" * 8
    made = recordfile.Commits(((sha(30), sha(60)), (secret, ""), (sha(31), key), (sha(32), sha(62))))
    out = seal_with(device, pushed_facts(commits=made))
    assert only(out).commits.ids == ((sha(30), sha(60)), (sha(32), sha(62)))
    assert [(w.field, w.rule) for w in out.withheld] == [("sessions[].commits.ids[]", "grammar")] * 2
    assert secret.encode() not in out.data and key.encode() not in out.data
    assert out.withheld[0].fingerprint != out.withheld[1].fingerprint
    assert secret not in repr(out.withheld) and key not in repr(out.withheld)


def sha256(n):
    return hashlib.sha256(str(n).encode()).hexdigest()


def test_fifty_commits_a_session_keep_a_full_record_within_its_size(device):
    """The cap holds a record at its 32 sessions, each on a long branch with 50 commits of a
    SHA-256 repository, under 256 KiB: nothing is cut."""
    sessions = []
    for i in range(recordfile.MAX_SESSIONS):
        branch = "feat/" + "x" * 190 + f"{i:02d}"
        made = recordfile.Commits(tuple((sha256(1000 * i + n), sha256(-1000 * i - n)) for n in range(50)))
        sessions.append(pushed_facts(id=f"s-{i:012x}", branch=branch, commits=made,
                                     pushed=recordfile.Pushed("refs/heads/" + branch, sha256(i))))
    out = seal_with(device, *sessions)
    assert len(out.data) <= recordfile.MAX_BYTES and len(out.record.sessions) == recordfile.MAX_SESSIONS
    assert [e.commits for e in out.record.sessions] == [s.commits for s in sessions]


def test_a_record_too_large_loses_a_sessions_oldest_commits_before_any_session(device):
    made = recordfile.Commits(tuple((sha(200 + n), "") for n in range(40)))
    record = seal_with(device, pushed_facts(claims=(), commits=made),
                       pushed_facts(id="s-0b1d77c2e4aa", claims=(), commits=recordfile.Commits(made.ids[:4]))).record
    smaller = seal._smaller(record)
    first, second = smaller.sessions
    assert first.commits == recordfile.Commits(made.ids[:20], 20) and second.commits == record.sessions[1].commits


# ------------------------------------------------------------------------------- the projection
def commit_file(repo, git, name, text, message):
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def pushed_repo(repo, git, tmp_path):
    """conftest's repository with a bare remote: feat/x pushed with commit `one`, then `two`
    committed and not pushed, and `three` pushed on main."""
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "-b", "feat/x")
    one = commit_file(repo, git, "a.py", "def charge(amount):\n    return amount\n", "one")
    git(repo, "push", "-q", "-u", "origin", "feat/x")
    two = commit_file(repo, git, "c.py", "x = 2\n", "two")
    git(repo, "checkout", "-q", "main")
    three = commit_file(repo, git, "d.py", "y = 3\n", "three")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "feat/x")
    return {"one": one, "two": two, "three": three, "base": git(repo, "rev-parse", "main~1")}


def recorded(state, repo, rows, branch="feat/x", base=""):
    """A record with conftest's repository, a live session S1 on `branch` in it, and `rows` of
    (commit, how) as the commit log keeps them (patch ids worked out with git)."""
    common = str(repo / ".git")
    patches = known.patch_ids_in(common, [c for c, _ in rows])
    with closing(Record(state.record)) as rec, rec.transaction():
        rid = rec.repo_id(common)
        rec.put_session({"id": "S1", "agent": "claude", "repo_id": rid, "cwd": str(repo), "worktree": str(repo),
                         "branch": branch, "base_commit": base, "base_guessed": 0, "started": NOW * NS,
                         "last_seen": NOW * NS, "state": "live", "turn": "", "note": ""})
        rec.db.executemany("INSERT INTO session_commits (session_id, repo_id, commit_id, patch_id, commit_time, "
                           "recorded, how) VALUES (?, ?, ?, ?, ?, ?, ?)",
                           [("S1", rid, c, patches.get(c, ""), (NOW + i) * NS, NOW * NS, how)
                            for i, (c, how) in enumerate(rows)])
    return common, patches


def test_only_the_commits_the_remote_has_go_the_newest_first(state_root, repo, pushed_repo):
    state, c = State(str(state_root)), pushed_repo
    common, patches = recorded(state, repo, [(c["one"], "reflog"), (c["two"], "reflog"), (c["three"], "events"),
                                             (sha(99), "reflog")])                # a commit gone from here
    with closing(Record(state.record, readonly=True)) as rec:
        got = commits.pushed(rec, common, "origin", ["S1"])
    assert got == {"S1": recordfile.Commits(((c["three"], patches[c["three"]]), (c["one"], patches[c["one"]])))}
    assert commits.on_remote(common, "upstream", [c["one"]]) == set()            # no such remote here


def test_a_commit_given_to_several_sessions_of_a_shared_worktree_is_left_out(state_root, repo, pushed_repo):
    state, c = State(str(state_root)), pushed_repo
    common, _ = recorded(state, repo, [(c["one"], "shared")])
    with closing(Record(state.record, readonly=True)) as rec:
        assert commits.pushed(rec, common, "origin", ["S1"]) == {}


def test_the_projection_carries_them_only_when_the_policy_shares_them(state_root, repo, pushed_repo):
    state, c = State(str(state_root)), pushed_repo
    common, patches = recorded(state, repo, [(c["one"], "reflog"), (c["two"], "reflog")], base=c["base"])
    me = identity.Device.load_or_create(state, now=NOW)
    with closing(Record(state.record, readonly=True)) as rec:
        built = snapshot.build(rec, common, "origin", me, effective(PUSHED), NOW, "0.2.0", sha(9))
        plain = snapshot.build(rec, common, "origin", me, effective(ALL_ON), NOW, "0.2.0", sha(9))
    (s,) = built.sessions
    assert s.pushed.ref == "refs/heads/feat/x" and s.commits == recordfile.Commits(((c["one"], patches[c["one"]]),))
    assert [x.commits for x in plain.sessions] == [None]


# ------------------------------------------------------------------------------- the incoming gate
def test_this_machine_takes_a_teammates_commits_only_where_its_own_policy_shares_them():
    taken = verdict(with_commits(), eff=reader(PUSHED_READER))
    assert taken.why == "" and taken.record.sessions[0].commits == recordfile.Commits(PAIRS, 0)
    none = verdict(with_commits())                                               # this machine: commits none
    assert none.record.sessions[0].commits is None and none.discarded["policy:commits"] == 1
    unpushed = verdict(with_commits(session=1), eff=reader(PUSHED_READER))       # its branch is not on the remote
    assert unpushed.record.sessions[1].commits is None and unpushed.discarded["policy:commits"] == 1


def test_a_commit_id_out_of_its_grammar_drops_the_record():
    for ids in ([(sha(1), "not-a-patch-id")], [("ABC" + sha(1)[3:], "")], [(token(), "")]):
        assert verdict(with_commits(ids=ids), eff=reader(PUSHED_READER)).why == "bad-grammar:sessions[].commits.ids[]"
    assert verdict(with_commits(more=-1), eff=reader(PUSHED_READER)).why == "bad-grammar:sessions[].commits.more"
