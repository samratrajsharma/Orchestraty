"""orch blame: from lines of a file, or from a change to a function's contract, back to the session,
agent and task that made it, with real commits."""
import json
import os
import re
import subprocess
import time
from datetime import timedelta, timezone
from pathlib import Path

import pytest

from conftest import GIT_SWITCHES
from helpers import within_budget
from orchestraty import cli
from orchestraty.coordinator.record import Record
from orchestraty.know import blame, commits, merges
from orchestraty.paths import State
from orchestraty.rules.overlap import Finding

NS = 1_000_000_000
ZONE = timezone(timedelta(hours=5, minutes=30))
PEOPLE = ("t@example.com", "Test")                   # the fixture's author and committer: never shown


@pytest.fixture
def state(state_root):
    return State(str(state_root))


@pytest.fixture(autouse=True)
def zone(monkeypatch):
    monkeypatch.setattr(blame, "ZONE", ZONE)


def commit(git, top, files, message="work"):
    """Write `files` ({path: text, or None to delete}) in the worktree `top`, commit them, and return
    the commit."""
    for path, text in files.items():
        full = Path(top) / path
        if text is None:
            full.unlink()
        else:
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(text, encoding="utf-8")
    git(top, "add", "-A")
    git(top, "commit", "-q", "-m", message)
    return git(top, "rev-parse", "HEAD")


def session(rec, rid, sid, agent, branch, top, state="ended"):
    rec.put_session({"id": sid, "agent": agent, "repo_id": rid, "cwd": str(top), "worktree": str(top),
                     "branch": branch, "base_commit": "", "base_guessed": 0, "started": NS, "last_seen": 2 * NS,
                     "state": state, "turn": "", "note": ""})


def made(rec, rid, sid, top, *shas, how="reflog"):
    """Record that the session made these commits, with their patch ids, as the coordinator does."""
    patch = commits.patch_ids_in(str(top), list(shas))
    for i, sha in enumerate(shas):
        rec.db.execute("INSERT INTO session_commits (session_id, repo_id, commit_id, patch_id, commit_time, recorded, "
                       "how) VALUES (?, ?, ?, ?, ?, ?, ?)", (sid, rid, sha, patch.get(sha, ""), (3 + i) * NS, 9 * NS,
                                                            how))


def ranged(rec, rid, sid, top, base, tip):
    rec.db.execute("INSERT INTO session_ranges (session_id, repo_id, base, tip, patch_id, recorded) VALUES "
                   "(?, ?, ?, ?, ?, ?)", (sid, rid, base, tip, commits.range_patch_id(str(top), base, tip), 9 * NS))


def no_people(*forms):
    for form in forms:
        assert not [p for p in PEOPLE if p in form], form


# --------------------------------------------------------------------------------------- #
# Lines
# --------------------------------------------------------------------------------------- #
def test_lines_from_two_sessions_and_one_made_outside_any(state, repo, git):
    base = git(repo, "rev-parse", "HEAD")                              # made outside any session
    first = commit(git, repo, {"a.py": "def charge(amount, currency):\n    return amount\n\n\ndef refund():\n"
                                       "    return 0\n"})
    second = commit(git, repo, {"a.py": "def charge(amount, currency):\n    return amount\n\n\ndef refund():\n"
                                        "    return 0\n\n\ndef total():\n    return 1\n"})
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(str(repo / ".git"))
        session(rec, rid, "A1b2c3d4e5", "claude", "main", repo)
        session(rec, rid, "B2c3d4e5f6", "codex", "main", repo)
        made(rec, rid, "A1b2c3d4e5", repo, first)
        made(rec, rid, "B2c3d4e5f6", repo, second)
        rec.put_confirmed("A1b2c3d4e5", "SHOP-12", "TASK-LINE", NS)
    rec.close()
    data = blame.collect(state, "a.py", here=str(repo), with_lines=True)
    assert data["schema"] == blame.BLAME_SCHEMA == 1 and data["of"] == "lines" and data["path"] == "a.py"
    assert data["repository"]["branch"] == "main" and data["repository"]["head"] == second
    assert [(r["start"], r["end"], r["commit"]) for r in data["ranges"]] == [(1, 2, base), (3, 6, first),
                                                                             (7, 10, second)]
    by = {c["commit"]: c for c in data["commits"]}
    assert by[base]["sessions"] == []
    [a] = by[first]["sessions"]
    assert (a["session"], a["agent"], a["kind"], a["branch"], a["how"], a["tied"], a["its_commit"], a["ticket"],
            a["task"]) == ("A1b2c3d4e5", "claude", "agent", "main", "made", "reflog", first, "SHOP-12", "TASK-LINE")
    assert by[second]["sessions"][0]["session"] == "B2c3d4e5f6"
    text = blame.render(data)
    assert text.splitlines()[:4] == ["a.py, on main:", "  1-2   " + base[:12], "  3-6   " + first[:12],
                                     "  7-10  " + second[:12]]
    assert f"{base[:12]} (" in text and "): not made in a session Orchestraty saw" in text
    assert "main (Claude Code, session A1b2c3d4), made in its worktree" in text
    assert '  task: SHOP-12 "TASK-LINE"' in text
    plain = blame.collect(state, "a.py:3-4", here=str(repo))
    assert [(r["start"], r["end"]) for r in plain["ranges"]] == [(3, 4)] and "task" not in plain["commits"][0][
        "sessions"][0]
    assert blame.render(plain).startswith("a.py, lines 3-4, on main:\n")
    no_people(text, json.dumps(data), blame.render(plain))
    assert "return amount" not in text + json.dumps(data)                  # never a line's content


def test_a_rebased_and_a_cherry_picked_commit(state, repo, git, tmp_path):
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "-b", "feat", str(wt))
    mine = commit(git, wt, {"r.py": "def r():\n    return 1\n"})          # the session's own commit
    commit(git, repo, {"m.py": "x = 1\n"})                                 # main moves on
    git(wt, "rebase", "-q", "main")                                        # rebased outside the session
    copied = git(wt, "rev-parse", "HEAD")
    side = tmp_path / "side"
    git(repo, "worktree", "add", "-q", "-b", "side", str(side))
    theirs = commit(git, side, {"s.py": "def s():\n    return 2\n"})
    commit(git, repo, {"n.py": "y = 2\n"})                                 # main moves on again
    git(repo, "cherry-pick", theirs)                                       # onto main, outside a session
    picked = git(repo, "rev-parse", "HEAD")
    assert mine != copied and theirs != picked
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(str(repo / ".git"))
        session(rec, rid, "R1", "claude", "feat", wt)
        session(rec, rid, "P1", "codex", "side", side)
        made(rec, rid, "R1", wt, mine)
        made(rec, rid, "P1", side, theirs)
    rec.close()
    rebased = blame.collect(state, str(wt / "r.py"), here=str(tmp_path))
    [s] = rebased["commits"][0]["sessions"]
    assert (rebased["commits"][0]["commit"], s["session"], s["how"], s["its_commit"]) == (copied, "R1", "rebased",
                                                                                         mine)
    assert f"feat (Claude Code, session R1), rebased from its commit {mine[:12]}" in blame.render(rebased)
    cherry = blame.collect(state, "s.py", here=str(repo))
    [s] = cherry["commits"][0]["sessions"]
    assert (cherry["commits"][0]["commit"], s["session"], s["how"], s["its_commit"]) == (picked, "P1",
                                                                                        "cherry-picked", theirs)
    assert f"cherry-picked from its commit {theirs[:12]}" in blame.render(cherry)


def test_a_rebase_merged_branch_is_rebased(state, repo, git, tmp_path):
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "-b", "feat", str(wt))
    mine = commit(git, wt, {"r.py": "def r():\n    return 1\n"})
    commit(git, repo, {"m.py": "x = 1\n"})
    git(repo, "cherry-pick", mine)                                         # as a host's rebase merge copies it
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(str(repo / ".git"))
        session(rec, rid, "R1", "claude", "feat", wt)
        made(rec, rid, "R1", wt, mine)
        rec.db.execute("INSERT INTO changes (ts, kind, session_id, finding_key, ref) VALUES (?, ?, ?, ?, NULL)",
                       (5 * NS, merges.MERGED, "R1", json.dumps({"branch": "feat", "commit": mine, "how": "rebase",
                                                                  "into": "main"})))
    rec.close()
    [s] = blame.collect(state, "r.py", here=str(repo))["commits"][0]["sessions"]
    assert (s["how"], s["its_commit"]) == ("rebased", mine)


def test_a_squash_merged_branch(state, repo, git, tmp_path):
    fork = git(repo, "rev-parse", "HEAD")
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "-b", "sq", str(wt))
    one = commit(git, wt, {"q.py": "def q():\n    return 1\n"})
    two = commit(git, wt, {"q.py": "def q():\n    return 1\n\n\ndef w():\n    return 2\n"})
    git(repo, "merge", "-q", "--squash", "sq")
    git(repo, "commit", "-q", "-m", "squashed")
    squashed = git(repo, "rev-parse", "HEAD")
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(str(repo / ".git"))
        session(rec, rid, "S1", "codex", "sq", wt)
        made(rec, rid, "S1", wt, one, two)
        ranged(rec, rid, "S1", wt, fork, two)
    rec.close()
    data = blame.collect(state, "q.py", here=str(repo))
    assert [r["commit"] for r in data["ranges"]] == [squashed]
    [s] = data["commits"][0]["sessions"]
    assert (s["session"], s["how"], s["its_commit"]) == ("S1", "squashed", two)
    assert "sq (Codex, session S1), part of a squash merge of its branch" in blame.render(data)


def test_lines_not_committed_yet_and_a_file_with_no_history(state, repo, git):
    (repo / "a.py").write_text("def charge(amount, currency):\n    return amount\n# more\n", encoding="utf-8")
    data = blame.collect(state, "a.py", here=str(repo))
    assert [(r["start"], r["end"], r["commit"]) for r in data["ranges"]][-1] == (3, 3, None)
    assert blame.render(data).splitlines()[2] == "  3    not committed yet"
    (repo / "new.py").write_text("x = 1\n", encoding="utf-8")
    fresh = blame.collect(state, "new.py", here=str(repo))
    assert (fresh["history"], fresh["ranges"], fresh["commits"]) == (False, [], [])
    assert blame.render(fresh) == "new.py: no commit on main has this file yet: nothing to blame.\n"
    git(repo, "rm", "-q", "b.py")                                          # gone from the working copy
    gone = blame.collect(state, "b.py", here=str(repo))
    assert gone["history"] and len(gone["ranges"]) == 1


# --------------------------------------------------------------------------------------- #
# A function's contract
# --------------------------------------------------------------------------------------- #
CHARGE = "def charge(amount{}):\n    return amount * 2\n\n\ndef other():\n    return 1\n"


def history_repo(state, repo, git):
    """A function added, changed twice, renamed, moved to another file and removed, by sessions
    and outside them. Returns the commits, oldest first."""
    added = commit(git, repo, {"calc.py": CHARGE.format("")})
    body = commit(git, repo, {"calc.py": CHARGE.format("").replace("* 2", "* 3")})        # body only: no change
    once = commit(git, repo, {"calc.py": CHARGE.format(", currency").replace("* 2", "* 3")})
    twice = commit(git, repo, {"calc.py": CHARGE.format(", currency, rate=1").replace("* 2", "* 3")})
    renamed = commit(git, repo, {"calc.py": CHARGE.format(", currency, rate=1").replace("* 2", "* 3").replace(
        "def charge", "def bill")})
    moved = commit(git, repo, {"calc.py": "def other():\n    return 1\n",
                               "billing.py": "def bill(amount, currency, rate=1):\n    return amount * 3\n\n\n"
                                             "def keep():\n    return 0\n"})
    removed = commit(git, repo, {"billing.py": "def keep():\n    return 0\n"})
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(str(repo / ".git"))
        session(rec, rid, "A1", "claude", "main", repo)
        session(rec, rid, "B2", "codex", "main", repo)
        made(rec, rid, "A1", repo, added, body, once, removed)
        made(rec, rid, "B2", repo, twice, moved)
        rec.put_finding(rid, Finding("O3|calc.py::charge|A1|B2|b.py", "O3", "strong", ("A1", "B2"), changer="A1",
                                     receiver="B2", symbol="calc.py::charge", file="b.py"), 4 * NS)
        rec.put_finding(rid, Finding("O4|billing.py::bill|A1|B2|c.py", "O4", "strong", ("A1", "B2"), changer="A1",
                                     receiver="B2", symbol="billing.py::bill", file="c.py"), 5 * NS)
        rec.put_finding(rid, Finding("O3|calc.py::charge|B2|A1|d.py", "O3", "medium", ("A1", "B2"), changer="B2",
                                     receiver="A1", symbol="calc.py::charge", file="d.py"), 6 * NS)
        rec.resolve_finding("O3|calc.py::charge|A1|B2|b.py", 7 * NS)
    rec.close()
    return added, body, once, twice, renamed, moved, removed


def test_a_function_renamed_removed_moved_and_changed_twice(state, repo, git):
    added, body, once, twice, renamed, moved, removed = history_repo(state, repo, git)
    data = blame.collect(state, "billing.py::bill", here=str(repo))
    assert (data["of"], data["symbol"], data["exists"], data["complete"], data["limited"]) == (
        "function", "billing.py::bill", False, True, False)
    assert [(c["commit"], c["change"], c["symbol"], c["was"], c["contract"]) for c in data["changes"]] == [
        (removed, "removed", None, "billing.py::bill", "breaking"),
        (moved, "moved", "billing.py::bill", "calc.py::bill", "review"),
        (renamed, "renamed", "calc.py::bill", "calc.py::charge", "breaking"),
        (twice, "signature", "calc.py::charge", "calc.py::charge", "compatible"),
        (once, "signature", "calc.py::charge", "calc.py::charge", "breaking"),
        (added, "added", "calc.py::charge", None, "compatible")]                 # the body change is not one
    by = {c["commit"]: c for c in data["changes"]}
    assert [s["session"] for s in by[removed]["sessions"]] == ["A1"] and by[renamed]["sessions"] == []
    assert [f["key"] for f in by[removed]["findings"]] == ["O4|billing.py::bill|A1|B2|c.py"]
    assert [(f["key"], f["open"]) for f in by[once]["findings"]] == [("O3|calc.py::charge|A1|B2|b.py", False)]
    assert [f["key"] for f in by[twice]["findings"]] == ["O3|calc.py::charge|B2|A1|d.py"]   # B2's: its change
    assert by[once]["reasons"] and by[twice]["reasons"]
    text = blame.render(data)
    lines = text.splitlines()
    assert lines[0] == "billing.py::bill, on main: its contract, newest first (it is not there now):"
    assert lines[1].startswith(f"  {removed[:12]}  ") and lines[1].endswith("  removed (breaking)")
    assert "  moved from calc.py::bill to billing.py::bill (review)" in text
    assert "  renamed from calc.py::charge to calc.py::bill (breaking)" in text
    assert "      caused: strong O4 billing.py::bill -> c.py (removed), still open" in lines
    assert by[added]["findings"] == []                                     # adding it causes none
    assert "      not made in a session Orchestraty saw" in lines
    assert lines[-2].endswith("  added") and lines[-1] == "      main (Claude Code, session A1), made in its worktree"
    old = blame.collect(state, "calc.py::charge", here=str(repo))
    assert [(c["commit"], c["change"], c["symbol"]) for c in old["changes"]] == [
        (renamed, "renamed", "calc.py::bill"), (twice, "signature", "calc.py::charge"),
        (once, "signature", "calc.py::charge"), (added, "added", "calc.py::charge")]
    cut = blame.collect(state, "billing.py::bill", here=str(repo), limit=2)
    assert [c["change"] for c in cut["changes"]] == ["removed", "moved"]
    assert (cut["complete"], cut["limited"]) == (False, True)
    assert blame.render(cut).splitlines()[-1] == f"  (cut after {cut['walked']} commits: --limit)"
    no_people(text, json.dumps(data))


def test_a_rename_that_keeps_the_old_name_bound(state, repo, git):
    added = commit(git, repo, {"keep.py": "def charge(amount):\n    return amount\n"})
    renamed = commit(git, repo, {"keep.py": "def bill(amount):\n    return amount\n\n\ncharge = bill\n"})
    new = blame.collect(state, "keep.py::bill", here=str(repo))
    assert [(c["commit"], c["change"], c["was"], c["contract"]) for c in new["changes"]] == [
        (renamed, "renamed", "keep.py::charge", "none"), (added, "added", None, "compatible")]  # calls still work
    old = blame.collect(state, "keep.py::charge", here=str(repo))
    [change, first] = old["changes"]
    assert (change["change"], change["symbol"], change["was"], first["change"]) == (
        "renamed", "keep.py::bill", "keep.py::charge", "added")
    assert change["reasons"] == ["renamed to bill, kept under its old name"]


def test_a_function_on_the_branch_now_and_one_never_there(state, repo, git):
    history_repo(state, repo, git)
    here = blame.collect(state, "calc.py::other", here=str(repo))
    assert here["exists"] and [c["change"] for c in here["changes"]] == ["added"]
    none = blame.collect(state, "calc.py::nothing", here=str(repo))
    assert (none["exists"], none["changes"], none["complete"]) == (False, [], True)
    assert blame.render(none) == "calc.py::nothing: no commit on main that was read has it.\n"
    first = blame.collect(state, "a.py::charge", here=str(repo))           # in the repository's first commit
    assert [c["change"] for c in first["changes"]] == ["added"] and first["changes"][0]["parent"] is None


# --------------------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------------------- #
def test_orch_blame_prints_text_or_json(state, repo, git, capsys, monkeypatch):
    history_repo(state, repo, git)
    monkeypatch.chdir(repo)
    assert cli.main(["blame", "calc.py:1-2"]) == 0
    assert capsys.readouterr().out.startswith("calc.py, lines 1-2, on main:\n")
    assert cli.main(["blame", "billing.py::bill", "--json", "--limit", "1"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == 1 and [c["change"] for c in data["changes"]] == ["removed"] and data["limited"]
    assert cli.main(["blame", "calc.py", "--json"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)["of"] == "lines" and "task" not in out
    no_people(out)


def test_orch_blame_refuses_what_it_cannot_read(state, repo, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(repo)
    assert cli.main(["blame", "a.py:9"]) != 0
    assert "a.py has only 2 lines" in capsys.readouterr().err
    assert cli.main(["blame", "a.py:3-1"]) != 0
    assert "a range goes up" in capsys.readouterr().err
    assert cli.main(["blame", str(tmp_path)]) != 0
    assert "is a folder" in capsys.readouterr().err
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.py").write_text("x = 1\n", encoding="utf-8")
    assert cli.main(["blame", str(outside / "x.py")]) != 0
    assert "is in no git repository" in capsys.readouterr().err
    assert cli.main(["blame", "::nothing"]) != 0
    assert "name a function as path::name" in capsys.readouterr().err
    assert cli.main(["blame", "web/app.ts::start"]) != 0
    assert "is not a Python file" in capsys.readouterr().err
    assert cli.main(["blame", "a.py", "--limit", "-1"]) != 0
    capsys.readouterr()


# --------------------------------------------------------------------------------------- #
# The budgets
# --------------------------------------------------------------------------------------- #
def fast_import(top, commits_):
    """Write commits into the repository `top` in one git fast-import: [(path, text)] each, oldest
    first, on main. Returns their ids, oldest first."""
    parts, when = [], 1_800_000_000
    for i, (path, text) in enumerate(commits_):
        data = text.encode("utf-8")
        parts.append(b"commit refs/heads/main\nmark :%d\ncommitter Test <t@example.com> %d +0000\ndata 1\nc\n"
                     % (i + 1, when + i * 60))
        if i:
            parts.append(b"from :%d\n" % i)
        parts.append(b"M 100644 inline %s\ndata %d\n%s\n" % (path.encode(), len(data), data))
    marks = Path(top) / ".git" / "marks"
    env = dict(os.environ, GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="t@example.com")
    subprocess.run(["git"] + GIT_SWITCHES + ["fast-import", "--quiet", f"--export-marks={marks}"], cwd=top,
                   input=b"".join(parts), check=True, env=env, timeout=300)
    got = dict(line.split() for line in marks.read_text(encoding="ascii").splitlines())
    marks.unlink()
    return [got[f":{i + 1}"] for i in range(len(commits_))]


@pytest.mark.heavy
def test_a_2000_line_file_in_under_2_seconds(state, git, tmp_path):
    top = tmp_path / "big"
    top.mkdir()
    git(top, "init", "-q")
    lines, versions = [], []
    for c in range(40):
        lines += [f"value_{c}_{n} = {n}" for n in range(50)]
        versions.append(("big.py", "\n".join(lines) + "\n"))
    shas = fast_import(top, versions)
    git(top, "reset", "-q", "--hard", "main")
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(str(top / ".git"))
        for s in range(4):
            session(rec, rid, f"S{s}", "claude", "main", top)
        patch = commits.patch_ids_in(str(top), shas)
        for i, sha in enumerate(shas[:30]):
            rec.db.execute("INSERT INTO session_commits VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (f"S{i % 4}", rid, sha, patch.get(sha, ""), i * NS, i * NS, "reflog"))
    rec.close()

    def measure():
        started = time.perf_counter()
        data = blame.collect(state, "big.py", here=str(top))
        blame.render(data), json.dumps(data)
        took = (time.perf_counter() - started) * 1000
        assert data["ranges"][-1]["end"] == 2000 and len(data["commits"]) == 40
        assert sum(1 for c in data["commits"] if c["sessions"]) == 30
        return took, 2000.0, f"blaming a 2,000-line file of 40 commits took {took:.0f} ms"
    within_budget(measure)


@pytest.mark.heavy
def test_a_functions_history_over_200_commits_in_under_5_seconds(state, git, tmp_path):
    top = tmp_path / "long"
    top.mkdir()
    git(top, "init", "-q")
    rest = "".join(f"\n\ndef helper_{n}(x, y=2):\n    total = x + y\n    return total * {n}\n" for n in range(60))
    versions = []
    for c in range(200):
        params = "a, b" + (", c=1" if (c // 10) % 2 else "")             # its signature changes every 10 commits
        versions.append(("long.py", f"def target({params}):\n    return a + {c}\n" + rest))
    fast_import(top, versions)
    git(top, "reset", "-q", "--hard", "main")

    def measure():
        started = time.perf_counter()
        data = blame.collect(state, "long.py::target", here=str(top))
        blame.render(data), json.dumps(data)
        took = (time.perf_counter() - started) * 1000
        assert data["walked"] == 200 and data["complete"]
        assert [c["change"] for c in data["changes"]] == ["signature"] * 19 + ["added"]
        return took, 5000.0, f"the contract history of a function over 200 commits took {took:.0f} ms"
    within_budget(measure)


def long_history(git, top, count):
    """A repository whose long.py has `count` commits, the signature of its target() changing every
    10 of them."""
    top.mkdir()
    git(top, "init", "-q")
    fast_import(top, [("long.py", f"def target(a, b{', c=1' if (c // 10) % 2 else ''}):\n    return a + {c}\n")
                      for c in range(count)])
    git(top, "reset", "-q", "--hard", "main")


def test_a_functions_history_reads_the_versions_of_its_file_together(state, git, tmp_path, monkeypatch):
    """The walk reads the versions of the function's file CHUNK in one git cat-file, not each in a
    git process of its own: over 130 commits, 10 git processes in all, against 136 when it read
    them one by one. Each takes tens of milliseconds to start on Windows."""
    long_history(git, tmp_path / "long", 130)
    ran, real = [], subprocess.Popen

    class Spy(real):
        def __init__(self, args, *rest, **options):
            ran.append(" ".join(str(a) for a in args))
            super().__init__(args, *rest, **options)
    monkeypatch.setattr(subprocess, "Popen", Spy)
    data = blame.collect(state, "long.py::target", here=str(tmp_path / "long"))
    assert data["walked"] == 130 and data["complete"]
    assert [c["change"] for c in data["changes"]] == ["signature"] * 12 + ["added"]
    assert len(ran) <= 15, ran


def test_versions_that_cannot_be_read_together_are_read_one_by_one(state, git, tmp_path, monkeypatch):
    """When a read of several versions fails (git cat-file stops at an object it cannot give), the
    walk reads each of them alone as it comes to it, and tells the same history."""
    long_history(git, tmp_path / "long", 30)
    want = blame.collect(state, "long.py::target", here=str(tmp_path / "long"))
    real = blame.read_blobs

    def only_alone(top, blobs):
        if len(set(blobs)) > 1:
            raise RuntimeError("unexpected git cat-file output")
        return real(top, blobs)
    monkeypatch.setattr(blame, "read_blobs", only_alone)
    got = blame.collect(state, "long.py::target", here=str(tmp_path / "long"))
    assert got["walked"] == want["walked"] == 30 and got["complete"]
    assert got["changes"] == want["changes"]
    assert [c["change"] for c in got["changes"]] == ["signature", "signature", "added"]


# --------------------------------------------------------------------------------------- #
# The user page
# --------------------------------------------------------------------------------------- #
DOCS = Path(__file__).resolve().parents[1] / "docs"


def documented(page):
    """{heading: [field]} from a docs page: the first cell of each table row that is a `name`."""
    out, heading = {}, None
    for line in (DOCS / page).read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            heading = line.lstrip("#").strip()
        m = re.match(r"^\| `([a-z0-9_]+)` \|", line)
        if m:
            out.setdefault(heading, []).append(m.group(1))
    return out


def test_the_user_page_names_every_field_the_json_gives(state, repo, git):
    history_repo(state, repo, git)
    rec = Record(state.record)
    with rec.transaction():
        rec.put_confirmed("A1", "SHOP-12", "TASK-LINE", NS)
    rec.close()
    lines = blame.collect(state, "calc.py", here=str(repo), with_lines=True)
    history = blame.collect(state, "billing.py::bill", here=str(repo), with_lines=True)

    def keys(items):
        return set().union(*(set(x) for x in items))
    sessions = [s for c in lines["commits"] for s in c["sessions"]] + [s for c in history["changes"]
                                                                       for s in c["sessions"]]
    seen = {"The lines of a file": set(lines), "The repository": set(lines["repository"]),
            "The lines asked for": set(lines["lines"]), "A range": keys(lines["ranges"]),
            "A commit": keys(lines["commits"]), "A session": keys(sessions), "A function's history": set(history),
            "A change": keys(history["changes"]),
            "A finding it caused": keys(f for c in history["changes"] for f in c["findings"])}
    page = documented("blame.md")
    for heading, fields in seen.items():
        assert fields and set(page.get(heading, [])) == fields, heading
    assert set(page) == set(seen)
    text = (DOCS / "blame.md").read_text(encoding="utf-8")
    for word in (blame.MADE, blame.REBASED, blame.CHERRY_PICKED, blame.SQUASHED, *blame.CHANGES):
        assert f"`{word}`" in text, word
