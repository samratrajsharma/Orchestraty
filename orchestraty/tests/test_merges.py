"""When a session's branch was ready and when its work reached the default branch: branch_ready
and branch_merged in the record's change log, once each, as the coordinator first sees them."""
import logging
import time
from pathlib import Path

import pytest

from helpers import spool_event
from orchestraty import config, events, remote
from orchestraty.coordinator import main as cmain
from orchestraty.coordinator.cloud import session_id as cloud_id
from orchestraty.coordinator.record import Record
from orchestraty.know import merges
from orchestraty.paths import State
from test_cloud import fingerprint

NS = 1_000_000_000


@pytest.fixture
def state(state_root):
    return State(str(state_root))


@pytest.fixture
def origin(repo, git, tmp_path):
    """origin: a bare repository the user's repository fetches from and pushes to, as a clone
    would have it (origin/HEAD names origin/main)."""
    path = tmp_path / "origin.git"
    git(tmp_path, "clone", "-q", "--bare", str(repo), str(path))
    git(repo, "remote", "add", "origin", str(path))
    git(repo, "fetch", "-q", "origin")
    git(repo, "remote", "set-head", "origin", "main")
    return path


@pytest.fixture
def host(origin, git, tmp_path):
    """Where pull requests are merged: a clone of origin that pushes its main back."""
    path = tmp_path / "host"
    git(tmp_path, "clone", "-q", str(origin), str(path))

    def merge(*how, branch="feat"):
        git(path, "fetch", "-q", "origin")
        git(path, "checkout", "-q", "main")
        git(path, "reset", "-q", "--hard", "origin/main")
        if how == ("--squash",):
            git(path, "merge", "-q", "--squash", f"origin/{branch}")
            git(path, "commit", "-q", "-m", "squashed")
        elif how == ("--rebase",):
            fork = git(path, "merge-base", "main", f"origin/{branch}")
            git(path, "cherry-pick", f"{fork}..origin/{branch}")
        else:
            git(path, "merge", "-q", *how, "-m", "merged", f"origin/{branch}")
        git(path, "push", "-q", "origin", "main")
        return git(path, "rev-parse", "HEAD")
    merge.path = path
    return merge


def commit(git, top, name, text, message="work"):
    (top / name).write_text(text, encoding="utf-8")
    git(top, "add", name)
    git(top, "commit", "-q", "-m", message)
    return git(top, "rev-parse", "HEAD")


def settle(c, rounds=2):
    """Full passes: the level-0 timer is due at each."""
    for _ in range(rounds):
        c._last_scan = None
        c.step()
        c.livemap.indexes.wait(120)
        c.cloud.wait(120)
    c._last_scan = None
    c.step()


def got(c):
    """(event, session, how, into, commit) of the branch events, in order (`c`: a coordinator or a record)."""
    return [(e["event"], e["session"], e.get("how"), e.get("into"), e.get("commit"))
            for e in events.read(getattr(c, "record", c)) if e["event"] in events.BRANCH_KINDS]


@pytest.fixture
def scene(state, repo, origin, git, tmp_path):
    """Session A works in worktree wt, on branch feat from main."""
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "-b", "feat", str(wt))
    config.watch(state, str(repo / ".git"))
    spool_event(state.root, "A", "SessionStart", wt)
    c = cmain.Coordinator(state)
    settle(c)
    assert c.sessions["A"]["branch"] == "feat"
    yield c, wt
    c.cloud.wait(120)
    c.close()


def test_a_merge_commit(repo, git, scene, host):
    c, wt = scene
    tip = commit(git, wt, "c.py", "x = 1\n")
    git(wt, "push", "-q", "origin", "feat")
    settle(c)
    assert got(c) == [("branch_ready", "A", "pushed", None, tip)]
    host("--no-ff")
    git(repo, "fetch", "-q", "origin")
    settle(c)
    assert got(c) == [("branch_ready", "A", "pushed", None, tip), ("branch_merged", "A", "merge", "origin/main", tip)]
    ready, merged = [e for e in events.read(c.record) if e["event"] in events.BRANCH_KINDS]
    assert ready["ts"] <= merged["ts"] and (merged["branch"], merged["agent"]) == ("feat", "claude")
    assert merged["worktree"] == c.record.session("A")["worktree"]
    assert events.render(merged).endswith(f"branch merged     A feat into origin/main (merge) at {tip[:12]}")
    settle(c)
    assert len(got(c)) == 2                                     # once each


def test_a_fast_forward(repo, git, scene, host):
    c, wt = scene
    tip = commit(git, wt, "c.py", "x = 1\n")
    git(wt, "push", "-q", "origin", "feat")
    settle(c)
    assert host("--ff-only") == tip
    git(repo, "fetch", "-q", "origin")
    settle(c)
    assert got(c) == [("branch_ready", "A", "pushed", None, tip),
                      ("branch_merged", "A", "fast-forward", "origin/main", tip)]


def test_a_squash_merge(repo, git, scene, host):
    c, wt = scene
    commit(git, wt, "c.py", "x = 1\n")
    tip = commit(git, wt, "d.py", "y = 2\n")
    git(wt, "push", "-q", "origin", "feat")
    settle(c)
    host("--squash")
    git(repo, "fetch", "-q", "origin")
    settle(c)
    assert got(c)[1:] == [("branch_merged", "A", "squash", "origin/main", tip)]


def test_a_rebase_merge(repo, git, scene, host):
    c, wt = scene
    commit(git, wt, "c.py", "x = 1\n")
    tip = commit(git, wt, "d.py", "y = 2\n")
    git(wt, "push", "-q", "origin", "feat")
    settle(c)
    commit(git, host.path, "e.py", "z = 3\n", "elsewhere")          # main moves first: the commits are copies
    git(host.path, "push", "-q", "origin", "main")
    host("--rebase")
    git(repo, "fetch", "-q", "origin")
    settle(c)
    assert got(c)[1:] == [("branch_merged", "A", "rebase", "origin/main", tip)]


def test_changes_edited_on_the_way_in_are_merged_but_not_said_how(repo, git, scene, host):
    c, wt = scene
    commit(git, wt, "c.py", "x = 1\n")
    tip = commit(git, wt, "d.py", "y = 2\n")
    git(wt, "push", "-q", "origin", "feat")
    settle(c)
    git(host.path, "fetch", "-q", "origin")
    git(host.path, "merge", "-q", "--squash", "origin/feat")
    commit(git, host.path, "e.py", "z = 3\n", "squashed, with more")    # one commit: the branch's and another
    git(host.path, "push", "-q", "origin", "main")
    git(repo, "fetch", "-q", "origin")
    settle(c)
    assert got(c)[1:] == [("branch_merged", "A", "unknown", "origin/main", tip)]


def test_a_branch_pushed_twice_is_ready_once(repo, git, scene):
    c, wt = scene
    first = commit(git, wt, "c.py", "x = 1\n")
    git(wt, "push", "-q", "origin", "feat")
    settle(c)
    commit(git, wt, "c.py", "x = 2\n")
    git(wt, "push", "-q", "origin", "feat")
    settle(c)
    assert got(c) == [("branch_ready", "A", "pushed", None, first)]


def test_a_push_of_an_older_commit_is_not_ready(repo, git, scene):
    c, wt = scene
    older = commit(git, wt, "c.py", "x = 1\n")
    tip = commit(git, wt, "c.py", "x = 2\n")
    git(wt, "push", "-q", "origin", f"{older}:refs/heads/feat")
    settle(c)
    assert got(c) == []                                         # the branch is not there yet as it is
    git(wt, "push", "-q", "origin", "feat")
    settle(c)
    assert got(c) == [("branch_ready", "A", "pushed", None, tip)]


def test_a_branch_never_pushed_is_ready_when_its_session_ended(state, repo, git, scene):
    c, wt = scene
    tip = commit(git, wt, "c.py", "x = 1\n")
    settle(c)
    assert got(c) == []
    ended = time.time_ns()
    spool_event(state.root, "A", "SessionEnd", wt, ts=ended)
    settle(c)
    assert got(c) == [("branch_ready", "A", "ended", None, tip)]
    [ready] = [e for e in events.read(c.record) if e["event"] == "branch_ready"]
    assert ready["ts"] == ended == c.record.session("A")["last_seen"]
    git(repo, "merge", "-q", "--no-ff", "-m", "merged", "feat")     # the ended session's branch is still followed
    settle(c)
    assert got(c)[1:] == [("branch_merged", "A", "merge", "main", tip)]


def test_a_session_with_no_commit_of_its_own_is_never_ready(state, repo, git, scene):
    c, wt = scene
    spool_event(state.root, "A", "SessionEnd", wt)
    settle(c)
    commit(git, repo, "e.py", "z = 3\n", "elsewhere")
    settle(c)
    assert got(c) == []


def test_merged_before_it_was_ready(repo, git, scene):
    c, wt = scene
    tip = commit(git, wt, "c.py", "x = 1\n")
    settle(c)
    git(repo, "merge", "-q", "--ff-only", "feat")
    settle(c)
    assert got(c) == [("branch_ready", "A", "merged", None, tip), ("branch_merged", "A", "fast-forward", "main", tip)]
    ready, merged = [e for e in events.read(c.record) if e["event"] in events.BRANCH_KINDS]
    assert ready["ts"] == merged["ts"]


def test_the_default_branch_moving_without_a_merge(repo, git, scene, host):
    c, wt = scene
    tip = commit(git, wt, "c.py", "x = 1\n")
    git(wt, "push", "-q", "origin", "feat")
    settle(c)
    commit(git, host.path, "e.py", "z = 3\n", "elsewhere")
    git(host.path, "push", "-q", "origin", "main")
    git(repo, "fetch", "-q", "origin")
    commit(git, repo, "f.py", "w = 4\n", "here")
    settle(c)
    git(repo, "merge", "-q", "-m", "together", "origin/main")
    settle(c)
    assert got(c) == [("branch_ready", "A", "pushed", None, tip)]
    git(wt, "merge", "-q", "-m", "up to date", "main")             # the branch takes the default branch in
    settle(c)
    assert got(c) == [("branch_ready", "A", "pushed", None, tip)]


def test_a_branch_moved_back_onto_the_default_branch_is_no_merge(repo, git, scene):
    c, wt = scene
    commit(git, wt, "c.py", "x = 1\n")
    settle(c)
    git(wt, "reset", "-q", "--hard", "main")                      # its work dropped, the default branch unmoved
    settle(c)
    assert got(c) == []
    tip = commit(git, wt, "d.py", "y = 2\n")
    git(repo, "merge", "-q", "--ff-only", "feat")
    settle(c)
    assert got(c) == [("branch_ready", "A", "merged", None, tip), ("branch_merged", "A", "fast-forward", "main", tip)]


@pytest.mark.parametrize("merge, catch_up, how", [("--rebase", ("rebase", "-q"), "rebase"),
                                                  ("--no-ff", ("reset", "-q", "--hard"), "merge")])
def test_a_branch_moved_onto_its_own_merge_is_merged(repo, git, scene, host, merge, catch_up, how):
    c, wt = scene
    commit(git, wt, "c.py", "x = 1\n")
    tip = commit(git, wt, "d.py", "y = 2\n")
    git(wt, "push", "-q", "origin", "feat")
    settle(c)
    commit(git, host.path, "e.py", "z = 3\n", "elsewhere")
    git(host.path, "push", "-q", "origin", "main")
    host(merge)
    git(wt, "fetch", "-q", "origin")                               # the agent catches up before anyone looks:
    git(wt, *catch_up, "origin/main")                              # its branch is the default branch's now
    assert git(wt, "rev-parse", "HEAD") == git(repo, "rev-parse", "origin/main")
    settle(c)
    assert got(c)[1:] == [("branch_merged", "A", how, "origin/main", tip)]


def test_new_commits_merged_before_the_next_look(repo, git, scene):
    c, wt = scene
    commit(git, wt, "c.py", "x = 1\n")
    settle(c)
    tip = commit(git, wt, "d.py", "y = 2\n")
    git(repo, "merge", "-q", "--ff-only", "feat")
    settle(c)
    assert got(c) == [("branch_ready", "A", "merged", None, tip), ("branch_merged", "A", "fast-forward", "main", tip)]


def test_a_branch_reset_onto_a_default_branch_that_moved_on_is_no_merge(repo, git, scene):
    c, wt = scene
    commit(git, repo, "e.py", "z = 3\n", "elsewhere")              # main moves past the session's base
    commit(git, wt, "c.py", "x = 1\n")
    settle(c)
    git(wt, "reset", "-q", "--hard", "main")
    settle(c)
    assert got(c) == []
    commit(git, repo, "f.py", "w = 4\n", "more")                   # still no merge when main moves on
    settle(c)
    assert got(c) == []
    git(wt, "reset", "-q", "--hard", "main")
    tip = commit(git, wt, "d.py", "y = 2\n")
    git(repo, "merge", "-q", "--ff-only", "feat")
    settle(c)
    assert got(c) == [("branch_ready", "A", "merged", None, tip), ("branch_merged", "A", "fast-forward", "main", tip)]


def test_a_merge_made_while_the_coordinator_was_off_is_found_at_its_next_pass(state, repo, git, scene, host):
    c, wt = scene
    tip = commit(git, wt, "c.py", "x = 1\n")
    git(wt, "push", "-q", "origin", "feat")
    settle(c)
    c.close()
    host("--no-ff")
    git(repo, "fetch", "-q", "origin")
    spool_event(state.root, "A", "SessionEnd", wt)
    later = cmain.Coordinator(state)
    try:
        later.step()
        assert got(later) == [("branch_ready", "A", "pushed", None, tip),
                              ("branch_merged", "A", "merge", "origin/main", tip)]
        settle(later)
        assert len(got(later)) == 2
    finally:
        later.close()


def test_a_session_that_ended_while_the_coordinator_was_off_is_ready_and_merged(state, repo, git, scene):
    c, wt = scene
    tip = commit(git, wt, "c.py", "x = 1\n")
    settle(c)
    c.close()
    ended = time.time_ns()
    spool_event(state.root, "A", "SessionEnd", wt, ts=ended)
    git(repo, "merge", "-q", "--no-ff", "-m", "merged", "feat")
    later = cmain.Coordinator(state)
    try:
        settle(later)
        assert got(later) == [("branch_ready", "A", "ended", None, tip), ("branch_merged", "A", "merge", "main", tip)]
    finally:
        later.close()


def test_a_branch_deleted_before_its_merge_was_seen_stays_unmerged(state, repo, git, scene, host):
    c, wt = scene
    tip = commit(git, wt, "c.py", "x = 1\n")
    git(wt, "push", "-q", "origin", "feat")
    settle(c)
    host("--no-ff")
    spool_event(state.root, "A", "SessionEnd", wt)
    git(repo, "worktree", "remove", str(wt))
    git(repo, "branch", "-q", "-D", "feat")
    settle(c)
    git(repo, "fetch", "-q", "origin")
    settle(c)
    assert got(c) == [("branch_ready", "A", "pushed", None, tip)]


def test_a_session_on_the_default_branch_is_not_followed(state, repo, git, scene):
    c, wt = scene
    spool_event(state.root, "M", "SessionStart", repo)
    settle(c)
    assert c.sessions["M"]["branch"] == "main"
    commit(git, repo, "e.py", "z = 3\n", "on main")
    git(repo, "push", "-q", "origin", "main")
    spool_event(state.root, "M", "SessionEnd", repo)
    settle(c)
    assert got(c) == []


def test_a_trial_merge_writes_nothing_into_the_repository(state, repo, git, scene, host):
    c, wt = scene
    commit(git, wt, "c.py", "x = 1\n")
    tip = commit(git, wt, "d.py", "y = 2\n")
    git(wt, "push", "-q", "origin", "feat")
    settle(c)
    host("--squash")
    git(repo, "fetch", "-q", "origin")
    before = fingerprint(repo)
    calls = c.merges.git_calls
    settle(c)
    assert got(c)[1:] == [("branch_merged", "A", "squash", "origin/main", tip)]
    assert c.merges.git_calls > calls + 1                       # the trial merge, and the patch ids
    assert fingerprint(repo) == before
    assert not (Path(state.root) / merges.FOLDER).exists()      # the scratch store is gone with the pass


def test_the_per_pass_budget(state, repo, git, scene, tmp_path):
    c, wt = scene
    other = tmp_path / "wt2"
    git(repo, "worktree", "add", "-q", "-b", "other", str(other))
    spool_event(state.root, "B", "SessionStart", other)
    settle(c)                                                   # B's work is what it commits from now on
    commit(git, wt, "c.py", "x = 1\n")
    commit(git, other, "d.py", "y = 2\n")
    git(wt, "push", "-q", "origin", "feat")
    git(other, "push", "-q", "origin", "other")
    settle(c)
    assert {e[1] for e in got(c)} == {"A", "B"}
    c.cfg["level0_seconds"] = 3600                              # a pass is due only when a test says so
    calls, looks = c.merges.git_calls, c.merges.looks
    settle(c, rounds=4)                                         # nothing moved: no git call, nothing looked at
    assert (c.merges.git_calls, c.merges.looks) == (calls, looks)
    commit(git, wt, "c.py", "x = 2\n")                          # one tip moved
    c.step()                                                    # not due: the level-0 timer has not run out
    assert (c.merges.git_calls, c.merges.looks) == (calls, looks)
    c._last_scan = None
    c.step()
    assert (c.merges.git_calls, c.merges.looks) == (calls + 1, looks + 1)
    settle(c, rounds=3)
    assert (c.merges.git_calls, c.merges.looks) == (calls + 1, looks + 1)


def test_a_cloud_agents_branch(state, repo, origin, git, tmp_path, host):
    clone = tmp_path / "agent-clone"
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    git(clone, "checkout", "-q", "-b", "claude/drop-currency")
    tip = commit(git, clone, "c.py", "x = 1\n")
    git(clone, "push", "-q", "origin", "claude/drop-currency")
    config.watch(state, str(repo / ".git"))
    remote.save_settings(state, str(repo / ".git"), on=True)

    def fetch():
        chosen = remote.settings(config.load(state), str(repo / ".git"))
        assert remote.fetch_now(state, str(repo / ".git"), chosen, 300)["ok"]

    fetch()
    c = cmain.Coordinator(state)
    try:
        settle(c, rounds=3)
        sid = cloud_id(str(repo / ".git"), "origin", "claude/drop-currency")
        session = c.record.session(sid)
        assert (session["agent"], session["branch"], session["state"]) == (
            "cloud", "origin/claude/drop-currency", "live")
        assert got(c) == [("branch_ready", sid, "seen", None, tip)]
        [ready] = [e for e in events.read(c.record) if e["event"] == "branch_ready"]
        assert ready["ts"] == session["started"]
        host("--no-ff", branch="claude/drop-currency")
        fetch()
        settle(c, rounds=3)
        assert got(c) == [("branch_ready", sid, "seen", None, tip), ("branch_merged", sid, "merge", "origin/HEAD", tip)]
        assert c.record.session(sid)["state"] == "ended"
    finally:
        c.cloud.wait(120)
        c.close()


@pytest.mark.parametrize("merge, how", [("--no-ff", "merge"), ("--squash", "squash")])
def test_a_teammates_branch(state, repo, git, merge, how):
    """A teammate's branch (agent team) is ready when first seen; the team code finds it merged
    and ends its session, and how is worked out in the shadow."""
    common = str(repo / ".git")
    config.watch(state, common)
    fork = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "theirs")
    commit(git, repo, "c.py", "x = 1\n")
    tip = commit(git, repo, "d.py", "y = 2\n")
    git(repo, "checkout", "-q", "main")
    shadow = remote.Shadow(state, common)
    shadow.create()
    git(Path(shadow.path), "update-ref", "refs/orch/origin/HEAD", fork)
    now, sid = time.time_ns(), "team-0123456789ab"
    session = {"id": sid, "agent": "team", "repo_id": None, "cwd": "", "worktree": "", "branch": "origin/theirs",
               "base_commit": fork, "base_guessed": 0, "started": now - 60 * NS, "last_seen": now - 60 * NS,
               "state": "live", "turn": "", "note": ""}
    rec = Record(state.record)
    try:
        session["repo_id"] = rec.repo_id(common)
        row = {"session_id": sid, "repo_id": session["repo_id"], "remote": "origin", "branch": "theirs", "people": [],
               "own": 0, "writers": [], "evidence": "commits", "tip": tip, "tip_time": now // NS - 60,
               "as_of": now // NS - 60, "agents": ["codex"], "task": "", "merged": "", "contained_in": [],
               "builds_on": []}
        with rec.transaction():
            rec.put_session(session)
            rec.put_team_session(row)
        watch, cfg = merges.Watch(state, rec, logging.getLogger("test"), now), config.load(state)
        watch.step({sid: session}, cfg, now)
        assert got(rec) == [("branch_ready", sid, "seen", None, tip)]
        assert [e["ts"] for e in events.read(rec) if e["event"] == "branch_ready"] == [session["started"]]
        if merge == "--squash":
            git(repo, "merge", "-q", "--squash", "theirs")
            git(repo, "commit", "-q", "-m", "squashed")
        else:
            git(repo, "merge", "-q", merge, "-m", "merged", "theirs")
        git(Path(shadow.path), "update-ref", "refs/orch/origin/HEAD", git(repo, "rev-parse", "HEAD"))
        with rec.transaction():
            rec.put_session(dict(session, state="ended", note="merged into the default branch"))
            rec.put_team_session(dict(row, merged="ancestor" if merge == "--no-ff" else "merge-tree"))
        watch.step({}, cfg, now + NS)
        assert got(rec) == [("branch_ready", sid, "seen", None, tip), ("branch_merged", sid, how, "origin/HEAD", tip)]
        watch.step({}, cfg, now + 2 * NS)
        assert len(got(rec)) == 2
    finally:
        rec.close()
