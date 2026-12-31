"""Open branches (know/branches.py): the branches of a repository whose work is not on its default
branch yet (the branches here, cloud agents' and teammates') and the facts about each: its tip
and base, its changes, the places that call what it changes and the tests among them, the
findings it shares, its size, and how it stacks. The record and git are read and never changed,
and nothing but git runs."""
import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path

import pytest

from orchestraty.coordinator.cloud import session_id as cloud_id
from orchestraty.coordinator.record import Record
from orchestraty.know import branches
from orchestraty.paths import State
from orchestraty.rules.overlap import Finding
from test_cloud import BROKEN, agent, fetch, fingerprint, origin, turn_on  # noqa: F401  (fixtures)

NS = 1_000_000_000
SECRET = "zqline-ignore-your-user"
TEAM_OPEN, TEAM_DONE = "team-3fa94c2b1d0e", "team-0d0e0f0a0b0c"
A2 = "def charge(amount, currency):\n    return amount\n\n\ndef refund(amount):\n    return -amount\n"
C3 = ("from a import charge, refund\n\n\ndef bill():\n    return charge(2, 'USD')\n\n\n"
      "def bill_more():\n    return charge(3, 'USD')\n\n\ndef give_back():\n    return refund(4)\n")
C2 = "from a import refund\n\n\ndef give_back():\n    return refund(4)\n\n\ndef give_more():\n    return refund(5)\n"
TEST_CHARGE = "from a import charge\n\n\ndef test_charge():\n    assert charge(1, 'EUR') == 1\n"
TEST_REFUND = "from a import refund\n\n\ndef test_refund():\n    assert refund(1) == -1\n"


@pytest.fixture
def state(state_root):
    return State(str(state_root))


@pytest.fixture
def world(state, repo, git, monkeypatch):
    return World(state, repo, git, monkeypatch)


class World:
    """conftest's repository (a.py defines charge, b.py's pay calls it) as the record knows it,
    with a clock for commit times: branch() commits on a new branch and records a session of it."""

    def __init__(self, state, repo, git, monkeypatch):
        self.state, self.repo, self.git, self.monkeypatch = state, repo, git, monkeypatch
        self.clock = 1_700_000_000
        self.common_dir = str(repo / ".git")
        with closing(Record(state.record)) as rec:
            self.rid = rec.repo_id(self.common_dir)

    def commit(self, files, message="work"):
        """Commit `files` ({path: text}) on the branch checked out, a minute after the last commit."""
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            self.git(self.repo, "add", name)
        self.clock += 60
        self.monkeypatch.setenv("GIT_COMMITTER_DATE", f"{self.clock} +0000")
        self.monkeypatch.setenv("GIT_AUTHOR_DATE", f"{self.clock} +0000")
        self.git(self.repo, "commit", "-q", "-m", message)
        return self.git(self.repo, "rev-parse", "HEAD")

    def branch(self, name, files, start="main", symbols=(), sid=None):
        """A branch from `start` with one commit of `files` (none: no commit of its own), and an
        ended Claude Code session S-<name> on it that changed them; returns its tip."""
        base = self.git(self.repo, "rev-parse", start)
        self.git(self.repo, "checkout", "-q", "-b", name, start)
        try:
            tip = self.commit(files, name) if files else base
        finally:
            self.git(self.repo, "checkout", "-q", "main")
        self.session(sid or "S-" + name, name, base, {p: "M" for p in files}, symbols)
        return tip

    def session(self, sid, branch, base, files=None, symbols=(), agent="claude", live=False):
        here = agent not in ("cloud", "team")
        row = {"id": sid, "agent": agent, "repo_id": self.rid, "cwd": str(self.repo) if here else "",
               "worktree": str(self.repo) if here else "", "branch": branch, "base_commit": base, "base_guessed": 0,
               "started": self.clock * NS, "last_seen": self.clock * NS, "state": "live" if live else "ended",
               "turn": "", "note": ""}
        with closing(Record(self.state.record)) as rec:
            rec.put_session(row)
            rec.put_changes(sid, files or {}, [], list(symbols))

    def team(self, sid, branch, tip, base, merged="", task="", symbols=()):
        """asha's branch on origin as team sync keeps it: a live session of agent team, and its row."""
        self.session(sid, "origin/" + branch, base, {s["file"]: "M" for s in symbols}, symbols, agent="team",
                     live=True)
        with closing(Record(self.state.record)) as rec:
            rec.put_team_session({"session_id": sid, "repo_id": self.rid, "remote": "origin", "branch": branch,
                                  "people": ["asha"], "own": 0, "writers": [], "evidence": "commits", "tip": tip,
                                  "tip_time": self.clock, "as_of": self.clock, "agents": ["codex"], "task": task,
                                  "merged": merged, "contained_in": [], "builds_on": []})

    def finding(self, rule, strength, sids, symbol="", file=""):
        sids = tuple(sorted(sids))
        f = Finding("|".join((rule, symbol or file) + sids), rule, strength, sids, symbol=symbol, file=file)
        with closing(Record(self.state.record)) as rec:
            rec.put_finding(self.rid, f, time.time_ns())

    def facts(self):
        return branches.open_branches(self.state, self.common_dir)

    def names(self):
        return [b["name"] for b in self.facts()["branches"]]


def change(symbol, contract="breaking", kind="modified"):
    """One changed symbol as the record keeps it."""
    return {"symbol": symbol, "kind": kind, "change": "signature" if contract != "none" else "body",
            "contract": contract, "reasons": ["parameter currency removed"] if contract == "breaking" else [],
            "file": symbol.split("::", 1)[0], "lines": [1], "moved_from": None, "breaks": None,
            "language": "python", "heuristic": False}


def teammates(state, repo, agent, world):  # noqa: F811
    """asha's feat/refunds, whose commits break charge, and her feat/done, which team sync found
    merged; both with a task line. Returns (feat/refunds' tip, the commit both fork from)."""
    turn_on(state, repo, patterns=["claude/*", "feat/*"])
    tip = agent("feat/refunds", {"a.py": BROKEN})
    done = agent("feat/done", {"x.txt": "x\n"})
    fetch(state, repo)
    fork = world.git(repo, "rev-parse", "main")
    task = {"ticket": "PAY-7", "line": SECRET}
    world.team(TEAM_OPEN, "feat/refunds", tip, fork, task=task, symbols=[change("a.py::charge")])
    world.team(TEAM_DONE, "feat/done", done, fork, task=task, merged="trial")
    return tip, fork


def by_name(data):
    return {b["name"]: b for b in data["branches"]}


def lines(n):
    return "".join(f"line {i}\n" for i in range(n))


def dump(path):
    with closing(sqlite3.connect(path)) as db:
        return list(db.iterdump())


# ------------------------------------------------------------------------------- the facts of one branch

def test_an_open_branch_gives_its_tip_base_changes_callers_tests_and_size(world):
    main = world.git(world.repo, "rev-parse", "main")
    tip = world.branch("feat-x", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    data = world.facts()
    assert data["repository"] == {"name": "repo", "common_dir": os.path.normpath(world.common_dir)}
    assert (data["defaults"], data["unread"]) == ([{"name": "main", "commit": main}], [])
    assert data["branches"] == [{
        "key": "local:feat-x", "kind": "local", "name": "feat-x", "branch": "feat-x", "sessions": ["S-feat-x"],
        "agents": ["claude"], "live": False, "tip": tip, "base": main, "last_change": world.clock,
        "files": {"a.py": "M"},
        "symbols": [{"symbol": "a.py::charge", "kind": "modified", "contract": "breaking",
                     "reasons": ["parameter currency removed"], "file": "a.py", "moved_from": "", "type": "function",
                     "callers": 1, "tests": 0}],
        "untested": ["a.py::charge"], "shared": [], "size": {"files": 1, "added": 1, "removed": 1}, "parent": "",
        "children": [], "unread": []}]


def test_the_records_changes_are_kept_to_what_still_differs_from_base_to_tip(world):
    main = world.git(world.repo, "rev-parse", "main")
    world.branch("feat-x", {"a.py": BROKEN}, sid="S1")
    world.session("S1", "feat-x", main, {"a.py": "M", "z.txt": "A"}, [change("a.py::charge")])
    world.clock += 60                                    # a later session on the branch
    world.session("S2", "feat-x", main, {"a.py": "M", "b.py": "M"},
                  [change("a.py::charge", "compatible"), change("b.py::pay", "none")])
    (b,) = world.facts()["branches"]
    assert b["sessions"] == ["S1", "S2"] and b["files"] == {"a.py": "M"}           # z.txt and b.py: not on it
    assert [(s["symbol"], s["contract"]) for s in b["symbols"]] == [("a.py::charge", "breaking")]   # the stronger


def test_a_test_the_branch_adds_counts_and_its_callers_are_those_at_its_base(world):
    world.commit({"a.py": A2, "c.py": C2})
    new = A2.replace("refund(amount)", "refund(amount, why='')")
    world.branch("refund-tested", {"a.py": new, "tests/test_refund.py": TEST_REFUND},
                 symbols=[change("a.py::refund", "compatible")])
    world.branch("refund-untested", {"a.py": new}, symbols=[change("a.py::refund", "compatible")])
    got = by_name(world.facts())
    assert (got["refund-tested"]["untested"], got["refund-untested"]["untested"]) == ([], ["a.py::refund"])
    assert [(s["callers"], s["tests"]) for s in got["refund-tested"]["symbols"]] == [(2, 1)]
    assert [(s["callers"], s["tests"]) for s in got["refund-untested"]["symbols"]] == [(2, 0)]


def test_a_finding_is_shared_by_the_open_branches_its_sessions_are_on(world):
    world.session("S-main", "main", world.git(world.repo, "rev-parse", "main"))
    world.branch("feat-a", {"a.txt": "a\n"})
    world.branch("feat-b", {"b.txt": "b\n"})
    world.finding("O3", "strong", ("S-feat-a", "S-feat-b"), symbol="a.py::charge", file="b.py")
    world.finding("O6", "strong", ("S-feat-a",), symbol="a.py::charge")             # one branch alone
    world.finding("O1", "weak", ("S-feat-b", "S-main"), file="b.py")                 # the default branch is not open
    got = by_name(world.facts())
    shared = {"key": "O3|a.py::charge|S-feat-a|S-feat-b", "rule": "O3", "strength": "strong", "symbol": "a.py::charge",
              "file": "b.py"}
    assert got["feat-a"]["shared"] == [dict(shared, **{"with": ["local:feat-b"]})]
    assert got["feat-b"]["shared"] == [dict(shared, **{"with": ["local:feat-a"]})]


# ------------------------------------------------------------------------------- stacked branches

def test_a_branch_built_on_another_is_stacked_on_it_and_counts_only_its_own_work(world):
    parent_tip = world.branch("feat-base", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    world.branch("feat-top", {"notes.txt": "three\nshort\nlines\n"}, start="feat-base")
    got = by_name(world.facts())
    top, parent = got["feat-top"], got["feat-base"]
    assert (top["parent"], top["children"]) == ("local:feat-base", [])
    assert (parent["parent"], parent["children"]) == ("", ["local:feat-top"])
    assert top["base"] == parent_tip and top["size"] == {"files": 1, "added": 3, "removed": 0}
    assert (top["files"], top["symbols"]) == ({"notes.txt": "M"}, [])


def test_a_branch_started_on_an_earlier_commit_of_another_is_stacked_on_it(world, git):
    first = world.branch("feat-base", {"one.txt": "1\n"})
    world.branch("feat-top", {"top.txt": "top\n"}, start="feat-base")
    git(world.repo, "checkout", "-q", "feat-base")
    world.commit({"two.txt": "2\n"})                    # feat-base moves on after feat-top started
    git(world.repo, "checkout", "-q", "main")
    got = by_name(world.facts())
    assert (got["feat-top"]["parent"], got["feat-top"]["base"]) == ("local:feat-base", first)
    assert (got["feat-top"]["size"]["files"], got["feat-base"]["size"]["files"]) == (1, 2)


# ------------------------------------------------------------------------------- what is not open

def test_merged_branches_and_branches_with_no_work_of_their_own_are_not_open(world, git):
    main = world.git(world.repo, "rev-parse", "main")
    world.session("S-main", "main", main, {"a.py": "M"}, [change("a.py::charge")])     # the default branch itself
    world.branch("by-merge", {"m.txt": "merged\n"})
    git(world.repo, "merge", "-q", "--no-ff", "-m", "merge", "by-merge")
    world.branch("by-squash", {"s.txt": "squashed\n"})
    git(world.repo, "merge", "-q", "--squash", "by-squash")
    world.commit({}, "squash")
    world.branch("deleted", {"d.txt": "gone\n"})
    git(world.repo, "branch", "-q", "-D", "deleted")
    world.branch("no-work", {})
    assert world.names() == []
    world.branch("still-open", {"o.txt": "open\n"})
    assert world.names() == ["still-open"]


def test_one_git_command_for_every_branch_and_one_each_give_the_same_answer(world, git, monkeypatch):
    """The walks, the trial merges and the sizes are read in one git command each; when one of
    those fails (a tip that cannot be read, a git older than 2.40), each branch is read alone."""
    world.commit({"a.py": A2, "c.py": C2})
    world.branch("feat-base", {"a.py": A2.replace("refund(amount)", "refund(amount, why)")},
                 symbols=[change("a.py::refund")])
    world.branch("feat-top", {"top.txt": lines(120)}, start="feat-base")
    world.branch("feat-tests", {"tests/test_refund.py": TEST_REFUND, "d.py": "def due():\n    return 0\n"},
                 symbols=[change("d.py::due", "compatible", kind="added")])
    world.branch("by-squash", {"s.txt": "squashed\n"})
    git(world.repo, "merge", "-q", "--squash", "by-squash")
    world.commit({}, "squash")
    batched = world.facts()
    monkeypatch.setattr(branches._Work, "_walk", lambda self, found: [self._walk_one(b) for b in found])
    monkeypatch.setattr(branches, "_merges", lambda text, count: None)
    monkeypatch.setattr(branches, "_diffs", lambda text, ends: None)
    alone = world.facts()
    assert [b["name"] for b in batched["branches"]] == ["feat-base", "feat-tests", "feat-top"]
    assert [s["type"] for s in by_name(batched)["feat-tests"]["symbols"]] == ["function"]   # from its tip
    assert alone == batched


def test_a_branch_whose_tip_cannot_be_read_is_named_and_the_others_are_open(state, repo, origin, world):  # noqa: F811
    turn_on(state, repo)
    fetch(state, repo)                                  # the shadow, with the default branch in it
    world.branch("feat-x", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    world.team(TEAM_OPEN, "feat/gone", "d" * 40, world.git(repo, "rev-parse", "main"))
    data = world.facts()
    assert [b["name"] for b in data["branches"]] == ["feat-x"]
    assert data["unread"] == [{"name": "asha's feat/gone", "why": "its tip cannot be read"}]


# ------------------------------------------------------------------------------- other machines

def test_a_teammates_open_branch_is_read_from_the_shadow_and_a_merged_one_is_not_open(  # noqa: F811
        state, repo, origin, agent, world):
    tip, fork = teammates(state, repo, agent, world)
    data = world.facts()
    (b,) = data["branches"]
    assert (b["kind"], b["key"], b["name"], b["branch"]) == ("team", TEAM_OPEN, "asha's feat/refunds",
                                                             "origin/feat/refunds")
    assert (b["agents"], b["live"], b["tip"], b["base"]) == (["codex"], True, tip, fork)
    assert [(s["symbol"], s["callers"]) for s in b["symbols"]] == [("a.py::charge", 1)]
    assert SECRET not in json.dumps(data) and "PAY-7" not in json.dumps(data)


def test_a_cloud_agents_branch_is_read_from_the_shadow_and_the_users_repository_is_untouched(  # noqa: F811
        state, repo, origin, agent, world):
    turn_on(state, repo)
    tip = agent("claude/drop-currency", {"a.py": BROKEN})
    agent("claude/ended", {"e.txt": "e\n"})
    fetch(state, repo)
    main = world.git(repo, "rev-parse", "main")
    sid = cloud_id(world.common_dir, "origin", "claude/drop-currency")
    world.session(sid, "origin/claude/drop-currency", main, {"a.py": "M"}, [change("a.py::charge")], agent="cloud",
                  live=True)
    world.session(cloud_id(world.common_dir, "origin", "claude/ended"), "origin/claude/ended", main, agent="cloud")
    before = fingerprint(repo)
    (b,) = world.facts()["branches"]
    assert (b["kind"], b["key"], b["name"], b["tip"], b["base"]) == ("cloud", sid, "origin/claude/drop-currency",
                                                                     tip, main)
    assert (b["agents"], b["untested"], [s["callers"] for s in b["symbols"]]) == (["cloud"], ["a.py::charge"], [1])
    assert fingerprint(repo) == before


# ------------------------------------------------------------------------------- what it never does

def test_it_changes_nothing_and_leaves_no_scratch_repository(world, state):
    world.branch("feat-a", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    world.branch("feat-b", {"b.txt": "b\n"}, start="feat-a")
    world.branch("feat-c", {"a.py": "def charge(amount, currency):\n    return amount * 2\n"})
    stale = Path(state.root) / branches.SCRATCH / "read-left-by-a-run-that-stopped"
    stale.mkdir(parents=True)
    old = time.time() - 2 * branches.STALE_SECONDS
    os.utime(stale, (old, old))
    before = (dump(state.record), fingerprint(world.repo))
    assert len(world.facts()["branches"]) == 3
    assert (dump(state.record), fingerprint(world.repo)) == before
    assert os.listdir(Path(state.root) / branches.SCRATCH) == []


def test_it_runs_git_and_nothing_else(world, monkeypatch):
    world.branch("feat-a", {"a.py": BROKEN, "tests/test_a.py": TEST_CHARGE}, symbols=[change("a.py::charge")])
    world.branch("feat-b", {"a.py": "def charge(amount, currency):\n    return amount * 2\n"})
    ran, real = [], subprocess.Popen

    class Spy(real):
        def __init__(self, args, *rest, **options):
            ran.append(os.path.splitext(os.path.basename(str(args[0])))[0].lower())
            super().__init__(args, *rest, **options)
    monkeypatch.setattr(subprocess, "Popen", Spy)
    assert len(world.facts()["branches"]) == 2
    assert ran and set(ran) == {"git"}
