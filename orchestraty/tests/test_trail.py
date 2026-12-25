"""orch trail: what each agent did, session by session and day by day, from the record alone."""
import hashlib
import json
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from helpers import within_budget
from orchestraty import cli, config
from orchestraty.claims import note_key as claim_note_key
from orchestraty.coordinator.record import Record
from orchestraty.know import digest, merges, trail
from orchestraty.paths import State
from orchestraty.rules.overlap import Finding

NS = 1_000_000_000
MINUTE = 60 * NS
ZONE = timezone(timedelta(hours=5, minutes=30))     # not UTC, and not on the hour: times are local
DAY = date(2026, 12, 23)                             # a Wednesday
WORDS = ("TASK-WORDS-A", "CONFIRMED-LINE", "TEAM-LINE", "HANDOFF-TASK", "NOTE-TEXT", "MISSED-WORDS")


@pytest.fixture
def state(state_root):
    return State(str(state_root))


@pytest.fixture(autouse=True)
def zone(monkeypatch):
    monkeypatch.setattr(trail, "ZONE", ZONE)
    monkeypatch.setattr(digest, "ZONE", ZONE)


def at(hour, minute=0, day=DAY):
    """A local time of `day`, in ns."""
    return int(datetime(day.year, day.month, day.day, hour, minute, tzinfo=ZONE).timestamp()) * NS


NOW = at(18) / NS                                    # when the trail is read: 18:00 on DAY
BEFORE = DAY - timedelta(days=1)


def session(rec, rid, sid, agent, branch, top, started, last_seen, state="live", note=""):
    rec.put_session({"id": sid, "agent": agent, "repo_id": rid, "cwd": str(top or ""), "worktree": str(top or ""),
                     "branch": branch, "base_commit": "c0" * 20, "base_guessed": 0, "started": started,
                     "last_seen": last_seen, "state": state, "turn": "", "note": note})


def event(rec, sid, ts, name, top, path=None):
    rec.add_event({"ts": ts, "agent": "claude", "event": name, "session_id": sid, "cwd": str(top),
                   "tool_name": "Edit" if path else None, "file_path": str(Path(top) / path) if path else None})


def delivered(rec, key, sid, kind, ts):
    rec.add_note(key, sid, kind, f"notes/{sid}/{kind}.json", "Orchestraty: NOTE-TEXT", ts - MINUTE, ts - 2 * MINUTE)
    rec.db.execute("UPDATE notes SET state = 'delivered', written = ?, delivered = ? WHERE finding_key = ? AND "
                   "session_id = ? AND kind = ?", (ts - MINUTE, ts, key, sid, kind))


def committed(rec, rid, sid, commit, ts, how="reflog"):
    rec.db.execute("INSERT INTO session_commits (session_id, repo_id, commit_id, patch_id, commit_time, recorded, how) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?)", (sid, rid, commit, "", ts, ts + MINUTE, how))


def branch_event(rec, sid, ts, kind, branch, **data):
    rec.db.execute("INSERT INTO changes (ts, kind, session_id, finding_key, ref) VALUES (?, ?, ?, ?, NULL)",
                   (ts, kind, sid, json.dumps(dict(data, branch=branch), sort_keys=True, separators=(",", ":"))))


def handoff(state, packet_id, sid, made):
    folder = Path(state.root) / "handoffs"
    folder.mkdir(parents=True, exist_ok=True)
    packet = {"schema": 1, "id": packet_id, "made": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(made / NS)),
              "session": {"id": sid}, "task": {"text": "HANDOFF-TASK", "from": "user"}, "tests": None}
    (folder / f"{packet_id}.json").write_text(json.dumps(packet), encoding="utf-8")


A_TIP, A_FIRST = "a1" * 20, "a0" * 20
C_TIP = "c4" * 20


def busy(state, repo, tmp_path):
    """A record with one busy DAY in the repository `repo`: every kind of session, with commits,
    notes, findings, claims, declarations, a handoff and merges. Returns its common folder."""
    common = str(repo / ".git")
    config.watch(state, common)
    wa, wb, wg = (tmp_path / f"wt-{x}" for x in ("a", "b", "g"))
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(common)
        session(rec, rid, "A1", "claude", "feat/refunds", wa, at(9), at(9))
        session(rec, rid, "B2", "codex", "fix/tax", wb, at(8), at(11))
        session(rec, rid, "G3", "git", "chore/docs", wg, at(14), at(15, 30), note="plain git")
        session(rec, rid, "C4", "cloud", "origin/claude/fix-login", "", at(8), at(16, 20))
        session(rec, rid, "T5", "team", "origin/feat/search", "", at(8), at(17, 5))
        session(rec, rid, "OLD", "claude", "feat/old", tmp_path / "wt-old", at(8, day=BEFORE - timedelta(days=1)),
                at(9, day=BEFORE - timedelta(days=1)), "ended")
        rec.put_team_session({"session_id": "T5", "repo_id": rid, "remote": "origin", "branch": "feat/search",
                              "people": ["asha"], "own": 0, "writers": [], "evidence": "commits", "tip": "t5" * 20,
                              "tip_time": at(17, 5) // NS, "as_of": at(17, 6) // NS, "agents": ["codex"],
                              "task": {"ticket": "SHOP-7", "line": "TEAM-LINE"}, "merged": ""})
        rec.put_team_planned("T5", [{"kind": "file", "target": "search.py", "file": "search.py", "hard": False,
                                     "since": at(16), "until": at(20), "note_key": "tclaim|x"}])
        rec.put_confirmed("A1", "SHOP-12", "CONFIRMED-LINE", at(9, 1))
        rec.add_declaration("A1", ["a.py", "c.py"], ["a.py::charge"], "TASK-WORDS-A", at(9, 5), at(11, 5))
        event(rec, "A1", at(9), "SessionStart", wa)
        event(rec, "A1", at(9, 10), "PostToolUse", wa, "a.py")
        event(rec, "A1", at(9, 20), "PostToolUse", wa, "a.py")
        event(rec, "A1", at(10, 20), "PostToolUse", wa, "c.py")             # acts on the note about c.py
        event(rec, "A1", at(12, 38), "Stop", wa)
        event(rec, "B2", at(8), "SessionStart", wb)
        event(rec, "B2", at(11), "PostToolUse", wb, "b.py")
        rec.put_changes("A1", {"a.py": "M", "c.py": "A"}, ["notes.txt"], [
            {"symbol": "a.py::charge", "kind": "modified", "change": "signature", "contract": "breaking",
             "reasons": ["a parameter removed"], "file": "a.py", "lines": [1, 4], "moved_from": ""},
            {"symbol": "a.py::refund", "kind": "removed", "change": "", "contract": "breaking", "reasons": [],
             "file": "a.py", "lines": [6, 9], "moved_from": ""},
            {"symbol": "a.py::helper", "kind": "modified", "change": "body", "contract": "none", "reasons": [],
             "file": "a.py", "lines": [11, 12], "moved_from": ""}])
        f1 = Finding("O3|a.py::charge|A1|B2|b.py", "O3", "strong", ("A1", "B2"), changer="A1", receiver="B2",
                     symbol="a.py::charge", file="b.py", detail={"uses": [{"symbol": "b.py::pay", "lines": [3]}]})
        f2 = Finding("O1|c.py|A1|B2", "O1", "medium", ("A1", "B2"), file="c.py")
        f3 = Finding("O3|a.py::total|A1|B2|z.py", "O3", "strong", ("A1", "B2"), changer="A1", receiver="B2",
                     symbol="a.py::total", file="z.py", detail={"latent": True})
        rec.put_finding(rid, f1, at(10, 5))
        rec.put_finding(rid, f2, at(10, 10))
        rec.put_finding(rid, f3, at(10, 11))
        rec.resolve_finding(f1.key, at(11, 30))
        delivered(rec, f1.key, "B2", "edit", at(10, 6))
        delivered(rec, f2.key, "A1", "next", at(10, 12))
        claim = rec.add_claim(rid, "A1", "file", "a.py", "a.py", True, at(10, 28), at(14))
        delivered(rec, claim_note_key(claim), "B2", "edit", at(10, 30))
        rec.add_claim(rid, "B2", "area", "src", "", False, at(10, 40), at(10, 50))   # a folder, expired
        committed(rec, rid, "A1", A_FIRST, at(10, 15))
        committed(rec, rid, "A1", A_TIP, at(12, 30))
        branch_event(rec, "A1", at(12, 31), merges.READY, "feat/refunds", commit=A_TIP, how="pushed")
        session(rec, rid, "A1", "claude", "feat/refunds", wa, at(9), at(12, 38), "ended", note="ended: clear")
        branch_event(rec, "A1", at(14, 2), merges.MERGED, "feat/refunds", commit=A_TIP, how="merge",
                     into="origin/main")
        committed(rec, rid, "C4", C_TIP, at(16, 20), how="branch")
        branch_event(rec, "C4", at(8), merges.READY, "origin/claude/fix-login", commit=C_TIP, how="seen")
        branch_event(rec, "C4", at(16, 40), merges.MERGED, "origin/claude/fix-login", commit=C_TIP, how="squash",
                     into="origin/HEAD")
        session(rec, rid, "C4", "cloud", "origin/claude/fix-login", "", at(8), at(16, 20), "ended",
                note="merged into the default branch")
        rec.db.execute("UPDATE changes SET ts = ? WHERE session_id = 'C4' AND kind = 'session_ended'", (at(16, 40),))
    rec.close()
    handoff(state, "3f2a1c", "A1", at(12, 35))
    handoff(state, "9b8c7d", "OLD", at(10, day=BEFORE - timedelta(days=1)))
    return common


def fingerprint(state):
    """Every row the record holds, to show it was not written to."""
    rec = Record(state.record, readonly=True)
    try:
        h = hashlib.sha256()
        for (table,) in rec.db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"):
            for row in rec.db.execute(f"SELECT * FROM {table} ORDER BY rowid"):
                h.update(repr(tuple(row)).encode())
        return h.hexdigest()
    finally:
        rec.close()


# --------------------------------------------------------------------------------------- #
# The sessions of a day
# --------------------------------------------------------------------------------------- #
BUSY = """\
Trail of the last 24 hours, since Tue 22 Dec 18:00, for repo:

asha's feat/search (team sync: Codex, session T5)
  first seen 08:00, latest commit 17:05, still followed
  task: SHOP-7
  1 claim:
    search.py, from 16:00 until 20:00 (shared by their record: it only informs here)

fix/tax (Codex, session B2), in wt-b
  08:00 to 11:00 (3 hours), still live
  2 notes, none acted on:
    at 10:06, about strong O3 a.py::charge -> b.py with feat/refunds
    at 10:30, about a claim on a.py by feat/refunds
  2 findings:
    strong O3 a.py::charge -> b.py with feat/refunds: found 10:05, resolved 11:30
    medium O1 c.py with feat/refunds: found 10:10, still open
  1 claim:
    the folder src/, from 10:40 until 10:50

origin/claude/fix-login (a cloud agent, session C4)
  first seen 08:00, latest commit 16:20, ended 16:40: merged into the default branch
  1 commit:
    c4c4c4c4c4c4 at 16:20, on its branch
  its branch: ready at 08:00 (first seen), merged at 16:40 into origin/HEAD (squash), 8 hours 40 minutes after it was ready

feat/refunds (Claude Code, session A1), in wt-a
  09:00 to 12:38 (3 hours 38 minutes), ended: clear
  task: SHOP-12
  changed 2 files: a.py and c.py (added)
  1 more file changed in its worktree may be another session's: notes.txt
  2 contract changes: a.py::charge (breaking) and a.py::refund (removed)
  2 commits:
    a0a0a0a0a0a0 at 10:15, in its worktree
    a1a1a1a1a1a1 at 12:30, in its worktree
  1 note, 1 acted on:
    at 10:12, about medium O1 c.py with fix/tax, acted on
  2 findings:
    strong O3 a.py::charge -> b.py with fix/tax: found 10:05, resolved 11:30
    medium O1 c.py with fix/tax: found 10:10, still open
  1 claim:
    a.py, hard, from 10:28 until 14:00, ended 12:38 (session ended)
  1 declaration:
    a.py and c.py (charge), from 09:05 until 11:05
  1 handoff: 3f2a1c at 12:35
  its branch: ready at 12:31 (pushed), merged at 14:02 into origin/main (merge), 1 hour 31 minutes after it was ready

chore/docs (plain git, session G3), in wt-g
  14:00 to 15:30 (1 hour 30 minutes), still live
"""


def test_a_session_with_commits_notes_and_a_merge(state, repo, tmp_path):
    busy(state, repo, tmp_path)
    before = fingerprint(state)
    data = trail.collect(state, here=str(repo), now=NOW)
    assert fingerprint(state) == before                                   # read, never written
    assert trail.render(data) == BUSY
    assert data["schema"] == trail.TRAIL_SCHEMA == 1
    assert data["as_of"] == "2026-12-23T12:30:00Z"                          # 18:00 at +05:30, in UTC
    assert data["window"] == {"start": "2026-12-22T12:30:00Z", "end": "2026-12-23T12:30:00Z", "since": False}
    [r] = data["repositories"]
    assert (r["name"], r["common_dir"]) == ("repo", os.path.normpath(str(repo / ".git")))
    assert [s["session"] for s in r["sessions"]] == ["T5", "B2", "C4", "A1", "G3"]   # by start, then name
    a1 = r["sessions"][3]
    assert (a1["name"], a1["agent"], a1["kind"], a1["branch"], a1["worktree"]) == (
        "feat/refunds", "claude", "agent", "feat/refunds", str(tmp_path / "wt-a"))
    assert (a1["started"], a1["ended"], a1["ended_why"], a1["live"], a1["last_event"], a1["latest_commit"]) == (
        "2026-12-23T03:30:00Z", "2026-12-23T07:08:00Z", "ended: clear", False, "2026-12-23T07:08:00Z", None)
    assert a1["ticket"] == "SHOP-12" and "task" not in a1                  # a task line: only with with_lines
    assert a1["files"] == [{"path": "a.py", "status": "M"}, {"path": "c.py", "status": "A"}]
    assert a1["unattributed"] == ["notes.txt"]
    assert a1["contracts"] == [{"symbol": "a.py::charge", "kind": "modified", "change": "signature",
                                "contract": "breaking"},
                               {"symbol": "a.py::refund", "kind": "removed", "change": "", "contract": "breaking"}]
    assert a1["commits"] == [{"commit": A_FIRST, "time": "2026-12-23T04:45:00Z", "how": "reflog"},
                             {"commit": A_TIP, "time": "2026-12-23T07:00:00Z", "how": "reflog"}]
    [note] = a1["notes"]
    assert (note["kind"], note["delivered"], note["acted_on"], note["claim"]) == (
        "next", "2026-12-23T04:42:00Z", True, None)
    assert note["finding"] == {"key": "O1|c.py|A1|B2", "rule": "O1", "strength": "medium", "what": "c.py",
                               "with": [{"session": "B2", "name": "fix/tax"}]}
    assert [(f["rule"], f["role"], f["open"], f["resolved"]) for f in a1["findings"]] == [
        ("O3", "changer", False, "2026-12-23T06:00:00Z"), ("O1", "", True, None)]      # the latent one left out
    assert a1["claims"] == [{"claim": 1, "kind": "file", "target": "a.py", "file": "a.py", "hard": True,
                             "since": "2026-12-23T04:58:00Z", "until": "2026-12-23T08:30:00Z",
                             "ended": "2026-12-23T07:08:00Z", "why": "session ended", "informs": False}]
    assert a1["declarations"] == [{"paths": ["a.py", "c.py"], "symbols": ["a.py::charge"],
                                   "since": "2026-12-23T03:35:00Z", "until": "2026-12-23T05:35:00Z"}]
    assert a1["handoffs"] == [{"handoff": "3f2a1c", "made": "2026-12-23T07:05:00Z"}]
    assert a1["branches"] == [{"branch": "feat/refunds",
                               "ready": {"time": "2026-12-23T07:01:00Z", "how": "pushed", "commit": A_TIP},
                               "merged": {"time": "2026-12-23T08:32:00Z", "how": "merge", "commit": A_TIP,
                                          "into": "origin/main"}, "seconds": 5460}]
    for form in (trail.render(data), json.dumps(data)):
        assert not [w for w in WORDS if w in form]                        # no task line, note text or handoff task


STORY = """\
feat/refunds (Claude Code, session A1), in wt-a, repo:
  09:00 to 12:38 (3 hours 38 minutes), ended: clear
  task: SHOP-12 "CONFIRMED-LINE"
  changed 2 files: a.py and c.py (added)
  1 more file changed in its worktree may be another session's: notes.txt
  2 contract changes: a.py::charge (breaking) and a.py::refund (removed)
  its branch: ready at 12:31 (pushed), merged at 14:02 into origin/main (merge), 1 hour 31 minutes after it was ready

Wednesday 23 December 2026
  09:00  started
  09:05  declared a.py and c.py (charge) until 11:05; task: "TASK-WORDS-A"
  09:10  edited a.py (2 edits, until 09:20)
  10:05  overlap found: strong O3 a.py::charge -> b.py with fix/tax
  10:10  overlap found: medium O1 c.py with fix/tax
  10:12  note about medium O1 c.py with fix/tax, acted on
  10:15  commit a0a0a0a0a0a0, in its worktree
  10:20  edited c.py
  10:28  claimed a.py (hard) until 14:00
  11:30  overlap resolved: strong O3 a.py::charge -> b.py with fix/tax
  12:30  commit a1a1a1a1a1a1, in its worktree
  12:31  ready (pushed) at a1a1a1a1a1a1
  12:35  handoff 3f2a1c
  12:38  ended: clear
  12:38  claim on a.py ended (session ended)
  14:02  merged into origin/main (merge) at a1a1a1a1a1a1
"""


def test_a_sessions_story_in_time_order(state, repo, tmp_path):
    busy(state, repo, tmp_path)
    before = fingerprint(state)
    data = trail.story(state, "A1", now=NOW, with_lines=True)
    assert fingerprint(state) == before
    assert trail.render_story(data) == STORY
    assert (data["schema"], data["as_of"], data["since"]) == (1, "2026-12-23T12:30:00Z", None)
    assert data["repository"] == {"name": "repo", "common_dir": os.path.normpath(str(repo / ".git"))}
    assert data["session"]["task"] == "CONFIRMED-LINE"
    assert [x["kind"] for x in data["story"]] == [
        "started", "declared", "edits", "finding_opened", "finding_opened", "note", "commit", "edits", "claimed",
        "finding_resolved", "commit", "ready", "handoff", "ended", "claim_ended", "merged"]
    edits = data["story"][2]
    assert edits == {"kind": "edits", "time": "2026-12-23T03:40:00Z", "until": "2026-12-23T03:50:00Z", "edits": 2,
                     "files": [{"path": "a.py", "edits": 2}]}
    assert data["story"][-1] == {"kind": "merged", "time": "2026-12-23T08:32:00Z", "branch": "feat/refunds",
                                 "how": "merge", "commit": A_TIP, "into": "origin/main"}
    later = trail.story(state, "A1", since=at(12) / NS, now=NOW)           # from 12:00 on
    assert [x["kind"] for x in later["story"]] == ["commit", "ready", "handoff", "ended", "claim_ended", "merged"]
    assert later["since"] == "2026-12-23T06:30:00Z" and "task" not in later["session"]
    assert "Nothing in its story since" in trail.render_story(trail.story(state, "A1", since=at(15) / NS, now=NOW))
    b2 = trail.story(state, "B2", now=NOW)
    [claimed] = [x for x in b2["story"] if x["kind"] == "claimed"]
    assert (claimed["claim_kind"], claimed["target"], claimed["informs"]) == ("area", "src", False)
    assert "  10:40  claimed the folder src/ until 10:50" in trail.render_story(b2).splitlines()


def test_a_teammates_branch(state, repo, tmp_path):
    busy(state, repo, tmp_path)
    data = trail.collect(state, here=str(repo), now=NOW)
    t5 = data["repositories"][0]["sessions"][0]
    assert (t5["session"], t5["kind"], t5["agent"], t5["name"], t5["branch"], t5["worktree"]) == (
        "T5", "team", "team", "asha's feat/search", "origin/feat/search", "")
    assert (t5["agents"], t5["ticket"], t5["live"], t5["latest_commit"], t5["last_event"]) == (
        ["codex"], "SHOP-7", True, "2026-12-23T11:35:00Z", None)
    assert "task" not in t5                                               # a teammate's line: only with with_lines
    assert t5["claims"] == [{"claim": None, "kind": "file", "target": "search.py", "file": "search.py", "hard": False,
                             "since": "2026-12-23T10:30:00Z", "until": "2026-12-23T14:30:00Z", "ended": None,
                             "why": "", "informs": True}]
    assert trail.collect(state, here=str(repo), now=NOW, with_lines=True)["repositories"][0]["sessions"][0][
        "task"] == "TEAM-LINE"
    told = trail.story(state, "T5", now=NOW)
    assert [x["kind"] for x in told["story"]] == ["started", "claimed"]
    assert trail.render_story(told).splitlines()[-2:] == [
        "  08:00  first seen", "  16:00  claimed search.py until 20:00 (shared by their record: it only informs here)"]


def test_a_cloud_agents_branch(state, repo, tmp_path):
    busy(state, repo, tmp_path)
    data = trail.collect(state, here=str(repo), now=NOW)
    c4 = data["repositories"][0]["sessions"][2]
    assert (c4["session"], c4["kind"], c4["agent"], c4["branch"], c4["worktree"], c4["live"]) == (
        "C4", "cloud", "cloud", "origin/claude/fix-login", "", False)
    assert (c4["started"], c4["latest_commit"], c4["ended"], c4["ended_why"]) == (
        "2026-12-23T02:30:00Z", "2026-12-23T10:50:00Z", "2026-12-23T11:10:00Z", "merged into the default branch")
    assert c4["commits"] == [{"commit": C_TIP, "time": "2026-12-23T10:50:00Z", "how": "branch"}]
    assert [(b["ready"]["how"], b["merged"]["how"], b["merged"]["into"]) for b in c4["branches"]] == [
        ("seen", "squash", "origin/HEAD")]
    told = trail.story(state, "C4", now=NOW)
    assert [x["kind"] for x in told["story"]] == ["started", "ready", "commit", "ended", "merged"]
    assert trail.render_story(told).splitlines()[-5:] == [
        "  08:00  first seen", "  08:00  ready (first seen) at c4c4c4c4c4c4",
        "  16:20  commit c4c4c4c4c4c4, on its branch",
        "  16:40  ended: merged into the default branch", "  16:40  merged into origin/HEAD (squash) at c4c4c4c4c4c4"]


def test_an_ended_session_whose_worktree_is_gone(state, repo, git, tmp_path, monkeypatch):
    common = str(repo / ".git")
    config.watch(state, common)
    wt = tmp_path / "wt-gone"
    git(repo, "worktree", "add", "-q", "-b", "feat/gone", str(wt))
    (wt / "d.py").write_text("x = 1\n", encoding="utf-8")
    git(wt, "add", "d.py")
    git(wt, "commit", "-q", "-m", "d")
    tip = git(wt, "rev-parse", "HEAD")
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(common)
        session(rec, rid, "D6", "claude", "feat/gone", wt, at(9), at(9))
        event(rec, "D6", at(9), "SessionStart", wt)
        event(rec, "D6", at(9, 30), "PostToolUse", wt, "d.py")
        event(rec, "D6", at(9, 31), "PostToolUse", wt, "sub/e.py")
        event(rec, "D6", at(9, 32), "PostToolUse", tmp_path, "elsewhere.txt")   # outside its worktree
        rec.put_changes("D6", {"d.py": "A"}, [], [])
        committed(rec, rid, "D6", tip, at(9, 40))
        session(rec, rid, "D6", "claude", "feat/gone", wt, at(9), at(10), "ended")
        branch_event(rec, "D6", at(10), merges.READY, "feat/gone", commit=tip, how="ended")
        branch_event(rec, "D6", at(11), merges.MERGED, "feat/gone", commit=tip, how="fast-forward", into="main")
    rec.close()
    seen = (trail.collect(state, everywhere=True, now=NOW), trail.story(state, "D6", now=NOW))
    git(repo, "worktree", "remove", "--force", str(wt))
    git(repo, "branch", "-q", "-D", "feat/gone")
    assert not wt.exists()

    def no_git(*args, **kwargs):
        raise AssertionError("orch trail ran a command")
    monkeypatch.setattr("subprocess.run", no_git)
    monkeypatch.setattr("subprocess.Popen", no_git)
    again = (trail.collect(state, everywhere=True, now=NOW), trail.story(state, "D6", now=NOW))
    assert again == seen                                                  # all from the record
    d6 = again[0]["repositories"][0]["sessions"][0]
    assert (d6["files"], d6["commits"][0]["commit"], d6["branches"][0]["merged"]["how"]) == (
        [{"path": "d.py", "status": "A"}], tip, "fast-forward")
    [edits] = [x for x in again[1]["story"] if x["kind"] == "edits"]
    assert edits["files"] == [{"path": "d.py", "edits": 1}, {"path": "sub/e.py", "edits": 1},
                              {"path": os.path.normpath(str(tmp_path / "elsewhere.txt")), "edits": 1}]
    assert "edited d.py, sub/e.py and " in trail.render_story(again[1])


def test_a_window_with_nothing_in_it(state, repo, tmp_path):
    assert trail.render(trail.collect(state, here=str(repo), now=NOW)) == (
        "No session was active in repo in the last 24 hours.\n")                  # no record at all
    busy(state, repo, tmp_path)
    later = NOW + 3 * DAY_SECONDS
    data = trail.collect(state, here=str(repo), now=later)
    assert [r["sessions"] for r in data["repositories"]] == [[]]
    assert trail.render(data) == "No session was active in repo in the last 24 hours.\n"
    assert trail.render(trail.collect(state, everywhere=True, now=later)) == (
        "No session was active in any repository the record has in the last 24 hours.\n")
    assert trail.collect(state, everywhere=True, now=later)["repositories"] == []
    since = trail.collect(state, here=str(repo), since=later - 3600, now=later)
    assert trail.render(since) == "No session was active in repo since Sat 26 Dec 17:00.\n"


DAY_SECONDS = 86400


def test_since_and_every_repository(state, repo, git, tmp_path):
    busy(state, repo, tmp_path)
    other = str(tmp_path / "tools" / ".git")
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(other)
        session(rec, rid, "Z9", "codex", "fix/lint", tmp_path / "wt-z", at(17), at(17, 30))
        quiet = rec.repo_id(str(tmp_path / "quiet" / ".git"))
        session(rec, quiet, "Q1", "codex", "old", tmp_path / "wt-q", at(9, day=BEFORE), at(10, day=BEFORE), "ended")
    rec.close()
    data = trail.collect(state, everywhere=True, now=NOW)
    assert [(r["name"], [s["session"] for s in r["sessions"]]) for r in data["repositories"]] == [
        ("repo", ["T5", "B2", "C4", "A1", "G3"]), ("tools", ["Z9"])]         # the quiet one is left out
    text = trail.render(data)
    assert text.startswith("Trail of the last 24 hours, since Tue 22 Dec 18:00, for every repository the record "
                           "has:\n\nrepo\n\n  asha's feat/search (team sync: Codex, session T5)\n")
    assert "\ntools\n\n  fix/lint (Codex, session Z9), in wt-z\n    17:00 to 17:30 (30 minutes), still live\n" in text
    since = trail.collect(state, here=str(repo), since=at(14) / NS, now=NOW)
    assert since["window"] == {"start": "2026-12-23T08:30:00Z", "end": "2026-12-23T12:30:00Z", "since": True}
    assert [s["session"] for s in since["repositories"][0]["sessions"]] == ["T5", "C4", "A1", "G3"]   # A1: merged then
    assert trail.render(since).startswith("Trail since Wed 23 Dec 14:00, for repo:\n")
    with pytest.raises(trail.Refused):
        trail.collect(state, here=str(repo), since=NOW + 60, now=NOW)


def test_task_lines_only_for_people(state, repo, tmp_path):
    busy(state, repo, tmp_path)
    plain = trail.collect(state, here=str(repo), now=NOW)
    lines = trail.collect(state, here=str(repo), now=NOW, with_lines=True)
    for form in (json.dumps(plain), trail.render(plain), json.dumps(trail.story(state, "A1", now=NOW))):
        assert not [w for w in WORDS if w in form]
    shown = json.dumps(lines) + trail.render(lines)
    assert all(w in shown for w in ("TASK-WORDS-A", "CONFIRMED-LINE", "TEAM-LINE"))
    assert not [w for w in ("HANDOFF-TASK", "NOTE-TEXT") if w in shown]   # never: a handoff's task, a note's text


def test_orch_trail_prints_text_json_or_a_story(state, repo, tmp_path, capsys, monkeypatch):
    busy(state, repo, tmp_path)
    monkeypatch.setattr(trail.time, "time", lambda: NOW)
    assert cli.main(["trail", "--repo", str(repo)]) == 0
    assert capsys.readouterr().out == BUSY
    assert cli.main(["trail", "--repo", str(repo), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == 1 and "task" not in json.dumps(data)
    assert cli.main(["trail", "--repo", str(repo), "--json", "--with-lines"]) == 0
    assert "CONFIRMED-LINE" in capsys.readouterr().out
    assert cli.main(["trail", "--session", "A"]) == 0                     # its first characters
    assert capsys.readouterr().out.startswith("feat/refunds (Claude Code, session A1), in wt-a, repo:\n")
    assert cli.main(["trail", "--session", "A1", "--json"]) == 0
    assert [x["kind"] for x in json.loads(capsys.readouterr().out)["story"]][:2] == ["started", "declared"]
    assert cli.main(["trail", "--all", "--since", "2h"]) == 0
    assert capsys.readouterr().out.startswith("Trail since Wed 23 Dec 16:00, for every repository the record has:")


def test_orch_trail_refuses_what_it_cannot_read(state, repo, tmp_path, capsys, monkeypatch):
    busy(state, repo, tmp_path)
    assert cli.main(["trail", "--session", "ZZ"]) != 0
    assert "no session ZZ in the record" in capsys.readouterr().err
    assert cli.main(["trail", "--repo", str(repo), "--since", "yesterday"]) != 0
    assert "--since takes a time" in capsys.readouterr().err
    assert cli.main(["trail", "--repo", str(tmp_path / "nowhere")]) != 0
    assert "is not a folder" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["trail", "--all", "--session", "A1"])                  # one scope at a time
    capsys.readouterr()


# --------------------------------------------------------------------------------------- #
# The budgets
# --------------------------------------------------------------------------------------- #
def big_day(state, tmp_path):
    """A day of 20 sessions and 50,000 events in one repository, with findings, notes and commits."""
    common = str(tmp_path / "shop" / ".git")
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(common)
        tops = {f"S{i:02d}": tmp_path / f"wt-{i:02d}" for i in range(20)}
        for i, (sid, top) in enumerate(tops.items()):
            session(rec, rid, sid, "claude", f"feat/{i:02d}", top, at(0, 1), at(17, 58), "ended" if i % 2 else "live")
            rec.put_changes(sid, {f"f{n}.py": "M" for n in range(i, i + 30)}, [], [])
            for n in range(25):
                committed(rec, rid, sid, f"{i:02d}{n:02d}" * 10, at(1) + n * 30 * MINUTE)
        rows = []
        for n in range(50_000):
            sid = f"S{n % 20:02d}"
            ts = at(0, 1) + n * (64_000 * NS // 50_000)
            rows.append((ts, "claude", "PostToolUse", sid, "Edit", f"t{n}", str(tops[sid]),
                         str(tops[sid] / f"f{n % 40}.py")))
        rec.db.executemany("INSERT INTO events (ts, agent, event, session_id, tool_name, tool_use_id, cwd, file_path) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        for i in range(60):
            a, b = f"S{i % 20:02d}", f"S{(i + 1) % 20:02d}"
            f = Finding(f"O1|f{i % 40}.py|{a}|{b}|{i}", "O1", ("strong", "medium", "weak")[i % 3],
                        tuple(sorted((a, b))), file=f"f{i % 40}.py")
            rec.put_finding(rid, f, at(1) + i * MINUTE)
            if i % 2:
                rec.resolve_finding(f.key, at(12) + i * MINUTE)
            delivered(rec, f.key, b, "next", at(2) + i * MINUTE)
            rec.add_claim(rid, a, "file", f"f{i % 40}.py", f"f{i % 40}.py", False, at(3) + i * MINUTE, at(5))
            branch_event(rec, a, at(16) + i * MINUTE, merges.READY, f"feat/{i % 20:02d}", commit="ab" * 20,
                         how="pushed")
    rec.close()
    return common


@pytest.mark.heavy
def test_a_day_of_20_sessions_and_50000_events_in_under_a_second(state, tmp_path):
    big_day(state, tmp_path)

    def measure():
        started = time.perf_counter()
        data = trail.collect(state, everywhere=True, now=NOW)
        trail.render(data), json.dumps(data)
        took = (time.perf_counter() - started) * 1000
        assert len(data["repositories"][0]["sessions"]) == 20
        assert sum(len(s["notes"]) for s in data["repositories"][0]["sessions"]) == 60
        return took, 1000.0, f"the trail of a day of 20 sessions and 50,000 events took {took:.0f} ms"
    within_budget(measure)


@pytest.mark.heavy
def test_one_sessions_story_in_under_300_ms(state, tmp_path):
    big_day(state, tmp_path)

    def measure():
        started = time.perf_counter()
        data = trail.story(state, "S07", now=NOW)
        trail.render_story(data), json.dumps(data)
        took = (time.perf_counter() - started) * 1000
        assert sum(x["edits"] for x in data["story"] if x["kind"] == "edits") == 2500
        return took, 300.0, f"the story of a session of 2,500 events took {took:.0f} ms"
    within_budget(measure)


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


def test_the_user_page_names_every_field_the_json_gives(state, repo, tmp_path):
    busy(state, repo, tmp_path)
    data = trail.collect(state, here=str(repo), now=NOW, with_lines=True)
    told = trail.story(state, "A1", now=NOW, with_lines=True)
    sessions = data["repositories"][0]["sessions"]

    def keys(items):
        return set().union(*(set(x) for x in items))

    def every(field):
        return [x for s in sessions for x in s[field]]
    branches = every("branches")
    seen = {"Top level": set(data), "The window": set(data["window"]), "A repository": set(data["repositories"][0]),
            "A session": keys(sessions), "A file": keys(every("files")), "A contract change": keys(every("contracts")),
            "A commit": keys(every("commits")), "A note": keys(every("notes")),
            "A claim a note is about": keys(n["claim"] for n in every("notes") if n["claim"]),
            "A finding": keys(every("findings")),
            "Another session in it": keys(o for f in every("findings") for o in f["with"]),
            "A claim": keys(every("claims")), "A declaration": keys(every("declarations")),
            "A handoff": keys(every("handoffs")), "A branch": keys(branches),
            "Ready": keys(b["ready"] for b in branches if b["ready"]),
            "Merged": keys(b["merged"] for b in branches if b["merged"]),
            "A story": set(told), "Its repository": set(told["repository"]), "A step": keys(told["story"]),
            "A file edited": keys(f for x in told["story"] if x["kind"] == "edits" for f in x["files"])}
    assert {x["kind"] for x in told["story"]} == set(trail.STEPS)              # every kind of step is there
    assert keys(n["finding"] for n in every("notes") if n["finding"]) < seen["A finding"]
    page = documented("trail.md")
    for heading, fields in seen.items():
        assert fields and set(page.get(heading, [])) == fields, heading
    assert set(page) == set(seen)
    text = (DOCS / "trail.md").read_text(encoding="utf-8")
    assert "`" + "`, `".join(trail.STEPS) + "`" in text                       # the steps, named in their order
