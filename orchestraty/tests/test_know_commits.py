"""know.commits: which session made a commit, and which commits a session made, matched by
commit id, then by patch id (a rebase, a cherry-pick), then by the patch id of a session's whole
range (a squash merge), on records written by hand. With real commits:
test_know_commits_git.py."""
from orchestraty.coordinator.record import Record
from orchestraty.know import commits
from test_know_commits_record import schema_6_record

NS = 1_000_000_000
OLD, ONE, TWO, THREE = "0" * 40, "1" * 40, "2" * 40, "3" * 40


def put(rec, sid, agent="claude", branch="feat", state="ended"):
    rec.put_session({"id": sid, "agent": agent, "repo_id": 1, "cwd": "", "worktree": "", "branch": branch,
                     "base_commit": OLD, "base_guessed": 0, "started": NS, "last_seen": 2 * NS, "state": state,
                     "turn": "", "note": ""})


def test_sessions_of_matches_by_commit_then_patch_id_then_range_and_says_how(tmp_path):
    rec = Record(str(tmp_path / "record.sqlite"))
    try:
        put(rec, "A", "claude", "feat/a")
        put(rec, "B", "codex", "feat/b")
        put(rec, "cloud-1", "cloud", "origin/claude/x")
        db = rec.db
        db.execute("INSERT INTO session_commits VALUES ('A', 1, ?, 'pa', ?, 5, 'reflog')", (ONE, 3 * NS))
        db.execute("INSERT INTO session_commits VALUES ('B', 1, ?, 'pa', ?, 6, 'shared')", (TWO, 4 * NS))
        db.execute("INSERT INTO session_commits VALUES ('cloud-1', 1, ?, 'pc', ?, 7, 'branch')", (THREE, 4 * NS))
        db.execute("INSERT INTO session_ranges VALUES ('A', 1, ?, ?, 'ra', 8)", (OLD, ONE))
        [by_id] = commits.sessions_of(rec, ONE)                      # A made it: B's copy is not asked about
        assert (by_id.session, by_id.agent, by_id.branch, by_id.kind, by_id.matched, by_id.how, by_id.commit) == (
            "A", "claude", "feat/a", "agent", "commit", "reflog", ONE)
        copies = commits.sessions_of(rec, "4" * 40, patch_id="pa")   # a rebased or cherry-picked copy
        assert [(m.session, m.matched, m.commit, m.how, m.shared) for m in copies] == [
            ("A", "patch", ONE, "reflog", False), ("B", "patch", TWO, "shared", True)]
        [squash] = commits.sessions_of(rec, "5" * 40, patch_id="ra")  # a squash merge of A's branch
        assert (squash.session, squash.matched, squash.commit) == ("A", "range", ONE)
        [cloud] = commits.sessions_of(rec, THREE)
        assert (cloud.kind, cloud.agent, cloud.branch) == ("cloud", "cloud", "origin/claude/x")
        assert commits.sessions_of(rec, "6" * 40, patch_id="nothing") == []
        assert commits.sessions_of(rec, "6" * 40, patch_id="") == []      # a merge has no patch id: no match
        found = commits.sessions_of_commits(rec, [ONE, "4" * 40], patch_ids={"4" * 40: "pa"})
        assert [m.session for m in found[ONE]] == ["A"] and [m.session for m in found["4" * 40]] == ["A", "B"]
        [first] = commits.commits_of(rec, "A")
        assert (first.commit, first.patch_id, first.commit_time, first.recorded, first.how) == (ONE, "pa", 3 * NS, 5,
                                                                                            "reflog")
    finally:
        rec.close()


def test_an_older_record_answers_nothing(tmp_path):
    path = tmp_path / "record.sqlite"
    schema_6_record(path)
    reader = Record(str(path), readonly=True)                        # schema 6: no table, no error
    try:
        assert commits.commits_of(reader, "A") == [] and commits.range_of(reader, "A") is None
        assert commits.sessions_of(reader, ONE) == [] and commits.sessions_of(reader, ONE, patch_id="p") == []
    finally:
        reader.close()
