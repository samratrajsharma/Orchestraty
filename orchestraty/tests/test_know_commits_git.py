"""Commits linked to sessions, with real commits: the coordinator reads each worktree's HEAD
reflog and each cloud agent's branch, and know.commits says which session made a commit and
which commits a session made, after an amend, a rebase, a cherry-pick or a squash merge, and
after the worktree and the branch are gone."""
import time

import pytest

from helpers import spool_event
from orchestraty import config, remote
from orchestraty.coordinator import main as cmain
from orchestraty.know import commits
from orchestraty.paths import State

pytestmark = pytest.mark.heavy        # git-heavy: the quick Windows run in CI leaves it to the full run
NS = 1_000_000_000


@pytest.fixture
def state(state_root):
    return State(str(state_root))


def settle(c):
    """Let the coordinator catch up, as its loop would."""
    for _ in range(3):
        c.step()
        c.livemap.indexes.wait(120)
        c.cloud.wait(120)
        c._last_scan = None
    c.step()


def start(state, sid, top, agent="claude", ago=0):
    """A session `sid` of `agent` in `top`, started `ago` seconds before now."""
    when = time.time_ns() - ago * NS
    spool_event(state.root, sid, "SessionStart", top, agent=agent, ts=when)
    spool_event(state.root, sid, "UserPromptSubmit", top, agent=agent, ts=when)


def coordinator(state, repo):
    config.watch(state, str(repo / ".git"))
    return cmain.Coordinator(state)


def worktree(git, repo, tmp_path, name, branch):
    top = tmp_path / name
    git(repo, "worktree", "add", "-q", "-b", branch, str(top))
    return top


def commit(git, top, rel, text, *flags):
    (top / rel).write_text(text, encoding="utf-8")
    git(top, "add", rel)
    git(top, "commit", "-q", *flags, "-m", f"change {rel}")
    return git(top, "rev-parse", "HEAD")


def made(c, sid):
    return [link.commit for link in commits.commits_of(c.record, sid)]


def test_a_plain_commit_is_linked_to_its_session(state, repo, git, tmp_path):
    top = worktree(git, repo, tmp_path, "wt-a", "feat-a")
    start(state, "A", top)
    c = coordinator(state, repo)
    try:
        settle(c)
        one = commit(git, top, "c.py", "X = 1\n")
        settle(c)
        [link] = commits.commits_of(c.record, "A")
        assert (link.commit, link.how) == (one, "reflog") and len(link.patch_id) == 40
        assert abs(link.commit_time - time.time_ns()) < 600 * NS
        [m] = commits.sessions_of(c.record, one)
        assert (m.session, m.agent, m.branch, m.kind, m.matched) == ("A", "claude", "feat-a", "agent", "commit")
        assert commits.range_of(c.record, "A").tip == one
    finally:
        c.close()


def test_an_amend_keeps_both_commits_and_the_range_follows_the_new_one(state, repo, git, tmp_path):
    top = worktree(git, repo, tmp_path, "wt-a", "feat-a")
    start(state, "A", top)
    c = coordinator(state, repo)
    try:
        settle(c)
        first = commit(git, top, "c.py", "X = 1\n")
        settle(c)
        amended = commit(git, top, "c.py", "X = 2\n", "--amend")
        settle(c)
        assert made(c, "A") == [first, amended]
        assert [m.session for m in commits.sessions_of(c.record, amended)] == ["A"]
        assert commits.range_of(c.record, "A").tip == amended
    finally:
        c.close()


def test_a_rebase_records_each_pick(state, repo, git, tmp_path):
    top = worktree(git, repo, tmp_path, "wt-a", "feat-a")
    start(state, "A", top)
    c = coordinator(state, repo)
    try:
        settle(c)
        before = [commit(git, top, "c.py", "X = 1\n"), commit(git, top, "d.py", "Y = 1\n")]
        commit(git, repo, "e.py", "Z = 1\n")                                  # main moves on, in no session
        git(top, "rebase", "-q", "main")
        picks = git(top, "rev-list", "--reverse", "main..HEAD").split()
        settle(c)
        assert made(c, "A") == before + picks
        old, new = commits.commits_of(c.record, "A")[0], commits.commits_of(c.record, "A")[2]
        assert old.patch_id == new.patch_id                                   # the same change, after the rebase
        assert [m.matched for m in commits.sessions_of(c.record, picks[0])] == ["commit"]
        assert [m.matched for m in commits.sessions_of(c.record, before[0])] == ["commit"]   # the old one still answers
    finally:
        c.close()


def test_a_cherry_pick_elsewhere_is_matched_by_patch_id(state, repo, git, tmp_path):
    top = worktree(git, repo, tmp_path, "wt-a", "feat-a")
    start(state, "A", top)
    c = coordinator(state, repo)
    try:
        settle(c)
        one = commit(git, top, "c.py", "X = 1\n")
        settle(c)
        commit(git, repo, "e.py", "Z = 1\n")                                  # main moves on, in no session
        git(repo, "cherry-pick", one)                                         # and the commit is picked onto it
        picked = git(repo, "rev-parse", "HEAD")
        settle(c)
        assert picked != one and made(c, "A") == [one]
        [m] = commits.sessions_of(c.record, picked, str(repo / ".git"))
        assert (m.session, m.matched, m.commit) == ("A", "patch", one)
        assert commits.sessions_of(c.record, picked) == []                    # without git, no patch id to match
    finally:
        c.close()


def test_a_squash_merge_is_matched_by_the_sessions_range(state, repo, git, tmp_path):
    top = worktree(git, repo, tmp_path, "wt-a", "feat-a")
    start(state, "A", top)
    c = coordinator(state, repo)
    try:
        settle(c)
        commit(git, top, "c.py", "X = 1\n")
        tip = commit(git, top, "d.py", "Y = 1\n")
        settle(c)
        git(repo, "merge", "-q", "--squash", "feat-a")
        git(repo, "commit", "-q", "-m", "feat-a, squashed")
        squash = git(repo, "rev-parse", "HEAD")
        [m] = commits.sessions_of(c.record, squash, str(repo / ".git"))
        assert (m.session, m.matched, m.commit) == ("A", "range", tip)
    finally:
        c.close()


def test_two_sessions_in_one_worktree(state, repo, git, tmp_path):
    top = worktree(git, repo, tmp_path, "wt-ab", "feat-ab")
    start(state, "A", top, ago=300)
    start(state, "B", top, agent="codex", ago=300)                          # both quiet since they started
    c = coordinator(state, repo)
    try:
        settle(c)
        spool_event(state.root, "A", "PostToolUse", top, tool_name="Bash")     # A runs the commit
        one = commit(git, top, "c.py", "X = 1\n")
        settle(c)
        assert (made(c, "A"), made(c, "B")) == ([one], [])
        assert commits.commits_of(c.record, "A")[0].how == "events"
        spool_event(state.root, "A", "PostToolUse", top, tool_name="Bash")
        spool_event(state.root, "B", "PostToolUse", top, agent="codex", tool_name="Bash")
        two = commit(git, top, "d.py", "Y = 1\n")                              # both busy: whose cannot be told
        settle(c)
        assert (made(c, "A"), made(c, "B")) == ([one, two], [two])
        assert [(m.session, m.shared) for m in commits.sessions_of(c.record, two)] == [("A", True), ("B", True)]
    finally:
        c.close()


def test_a_worktree_removed_after_its_commits_still_answers(state, repo, git, tmp_path):
    top = worktree(git, repo, tmp_path, "wt-a", "feat-a")
    start(state, "A", top)
    c = coordinator(state, repo)
    try:
        settle(c)
        one = commit(git, top, "c.py", "X = 1\n")
        spool_event(state.root, "A", "SessionEnd", top)
        settle(c)
        git(repo, "worktree", "remove", "--force", str(top))
        git(repo, "branch", "-D", "feat-a")
        settle(c)
        assert made(c, "A") == [one]
        [m] = commits.sessions_of(c.record, one)
        assert (m.session, m.branch, m.matched) == ("A", "feat-a", "commit")
    finally:
        c.close()


@pytest.fixture
def origin(repo, git, tmp_path):
    path = tmp_path / "origin.git"
    git(tmp_path, "clone", "-q", "--bare", str(repo), str(path))
    git(repo, "remote", "add", "origin", str(path))
    return path


def test_a_cloud_agents_branch_records_its_commits_not_on_the_default_branch(state, repo, git, origin, tmp_path):
    clone = tmp_path / "agent-clone"
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    git(clone, "checkout", "-q", "-b", "claude/x")
    pushed = [commit(git, clone, "c.py", "X = 1\n"), commit(git, clone, "d.py", "Y = 1\n")]
    git(clone, "push", "-q", "origin", "claude/x")
    config.watch(state, str(repo / ".git"))
    remote.save_settings(state, str(repo / ".git"), on=True)
    chosen = remote.settings(config.load(state), str(repo / ".git"))
    assert remote.fetch_now(state, str(repo / ".git"), chosen, 300)["ok"]
    c = cmain.Coordinator(state)
    try:
        settle(c)
        [cloud] = [s for s in c.record.sessions() if s["agent"] == "cloud" and s["state"] == "live"]
        assert sorted(made(c, cloud["id"])) == sorted(pushed)
        assert {link.how for link in commits.commits_of(c.record, cloud["id"])} == {"branch"}
        [m] = commits.sessions_of(c.record, pushed[1])
        assert (m.session, m.kind, m.agent, m.branch) == (cloud["id"], "cloud", "cloud", "origin/claude/x")
        assert commits.range_of(c.record, cloud["id"]).tip == pushed[1]
    finally:
        c.cloud.wait(120)
        c.close()
