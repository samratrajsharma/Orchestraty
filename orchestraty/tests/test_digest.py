"""orch digest: a plain summary of a day from the record alone, and the daily file the coordinator
writes while orch config digest is on."""
import hashlib
import json
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from helpers import within_budget
from orchestraty import cli, config, doctor, gitio
from orchestraty.claims import note_key as claim_note_key
from orchestraty.coordinator import main as cmain
from orchestraty.coordinator.record import Record
from orchestraty.know import digest, merges
from orchestraty.paths import State
from orchestraty.rules.overlap import Finding

NS = 1_000_000_000
MINUTE = 60 * NS
ZONE = timezone(timedelta(hours=5, minutes=30))     # not UTC, and not on the hour: days are local days
DAY = date(2026, 12, 23)                             # a Wednesday
SECRETS = ("REASON-ONE", "REASON-TWO", "REASON-THREE", "MISSED-WORDS", "MISSED-ELSEWHERE", "NOTE-TEXT")


@pytest.fixture
def state(state_root):
    return State(str(state_root))


@pytest.fixture(autouse=True)
def zone(monkeypatch):
    monkeypatch.setattr(digest, "ZONE", ZONE)


def at(hour, minute=0, day=DAY, second=0):
    """A local time of `day`, in ns."""
    return int(datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=ZONE).timestamp()) * NS


MIDNIGHT = at(0, day=DAY + timedelta(days=1))          # the end of DAY
MORNING = at(9, day=DAY + timedelta(days=1)) / NS      # when the digest of DAY is read


def session(rec, rid, sid, agent, branch, top, started, last_seen, state="live"):
    rec.put_session({"id": sid, "agent": agent, "repo_id": rid, "cwd": str(top), "worktree": str(top),
                     "branch": branch, "base_commit": "c0", "base_guessed": 0, "started": started,
                     "last_seen": last_seen, "state": state, "turn": "", "note": ""})


def event(rec, sid, ts, name, top, path=None):
    rec.add_event({"ts": ts, "agent": "claude", "event": name, "session_id": sid, "cwd": str(top),
                   "tool_name": "Edit" if path else None, "file_path": str(top / path) if path else None})


def delivered(rec, key, sid, kind, ts, text="Orchestraty: NOTE-TEXT"):
    rec.add_note(key, sid, kind, f"notes/{sid}/{kind}.json", text, ts - MINUTE, ts - 2 * MINUTE)
    rec.db.execute("UPDATE notes SET state = 'delivered', written = ?, delivered = ? WHERE finding_key = ? AND "
                   "session_id = ? AND kind = ?", (ts - MINUTE, ts, key, sid, kind))


def committed(rec, rid, sid, commit, ts, how="reflog"):
    rec.db.execute("INSERT INTO session_commits (session_id, repo_id, commit_id, patch_id, commit_time, recorded, how) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?)", (sid, rid, commit, "", ts, ts + MINUTE, how))


def branch_event(rec, sid, ts, kind, branch, **data):
    rec.db.execute("INSERT INTO changes (ts, kind, session_id, finding_key, ref) VALUES (?, ?, ?, ?, NULL)",
                   (ts, kind, sid, json.dumps(dict(data, branch=branch), sort_keys=True, separators=(",", ":"))))


def busy_day(state, tmp_path, name="shop", prefix=""):
    """A record with one busy DAY in the repository `name`: every kind of session, findings found
    and resolved (and some that do not count), notes delivered and acted on, labels and reports.
    Its sessions' ids start with `prefix`."""
    common = str(tmp_path / name / ".git")
    A1, B2, G3, C4, T5, OLD = (prefix + x for x in ("A1", "B2", "G3", "C4", "T5", "OLD"))
    config.watch(state, common)
    wa, wb, wg, wo = (tmp_path / f"{name}-{x}" for x in ("a", "b", "g", "old"))
    before = DAY - timedelta(days=1)
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(common)
        session(rec, rid, A1, "claude", "feat/refunds", wa, at(9), at(12, 38), "ended")
        session(rec, rid, B2, "codex", "fix/tax", wb, at(23, day=before), at(11), "live")
        session(rec, rid, G3, "git", "chore/docs", wg, at(14), at(15, 30), "live")
        session(rec, rid, C4, "cloud", "claude/fix-login", "", at(8, day=before), at(16, 20), "live")
        session(rec, rid, T5, "team", "feat/search", "", at(8, day=before), at(17, 5), "live")
        session(rec, rid, OLD, "claude", "feat/old", wo, at(8, day=before), at(18, day=before), "ended")
        rec.put_team_session({"session_id": T5, "repo_id": rid, "remote": "origin", "branch": "feat/search",
                              "people": ["asha"], "own": 0, "writers": [], "evidence": "", "tip": "c5",
                              "tip_time": at(17, 5) // NS, "as_of": at(17, 6) // NS, "merged": ""})
        event(rec, A1, at(9), "SessionStart", wa)
        event(rec, A1, at(10), "PostToolUse", wa, "a.py")
        event(rec, A1, at(12, 38), "Stop", wa)
        event(rec, B2, at(23, 30, day=before), "PostToolUse", wb, "x.py")
        event(rec, B2, at(0, 15), "PostToolUse", wb, "x.py")
        event(rec, B2, at(10, 20), "PostToolUse", wb, "b.py")          # acts on the note about charge
        event(rec, B2, at(11), "Stop", wb)
        event(rec, OLD, at(17, day=before), "PostToolUse", wo, "e.py")
        f1 = Finding(f"O3|a.py::charge|{A1}|{B2}|b.py", "O3", "strong", (A1, B2), changer=A1, receiver=B2,
                     symbol="a.py::charge", file="b.py", detail={"uses": [{"symbol": "b.py::pay", "lines": [3]}]})
        f2 = Finding(f"O1|c.py|{A1}|{B2}", "O1", "medium", (A1, B2), file="c.py")
        f3 = Finding(f"O2|d.py::total|{A1}|{B2}", "O2", "weak", (A1, B2), symbol="d.py::total", file="d.py")
        f4 = Finding(f"O3|a.py::refund|{A1}|{B2}|z.py", "O3", "strong", (A1, B2), changer=A1, receiver=B2,
                     symbol="a.py::refund", file="z.py", detail={"latent": True})
        f5 = Finding(f"O4|e.py::old|{OLD}|{B2}|f.py", "O4", "strong", tuple(sorted((B2, OLD))), changer=OLD, receiver=B2,
                     symbol="e.py::old", file="f.py")
        f6 = Finding(f"O1|e.py|{OLD}|{B2}", "O1", "medium", tuple(sorted((B2, OLD))), file="e.py")
        rec.put_finding(rid, f5, at(9, day=before))
        rec.put_finding(rid, f6, at(10, day=before))
        rec.resolve_finding(f6.key, at(9, 30))
        rec.put_finding(rid, f1, at(10, 5))
        rec.put_finding(rid, f2, at(10, 10))
        rec.put_finding(rid, f3, at(10, 20))
        rec.put_finding(rid, f4, at(10, 25))
        rec.resolve_finding(f1.key, at(11, 30))
        delivered(rec, f1.key, B2, "edit", at(10, 6))
        delivered(rec, f2.key, A1, "next", at(10, 12))
        claim = rec.add_claim(rid, A1, "file", "a.py", "a.py", False, at(10, 28), at(14))
        delivered(rec, claim_note_key(claim), B2, "edit", at(10, 30))
        delivered(rec, f5.key, B2, "next", at(9, day=before) + MINUTE)              # the day before
        rec.add_note(f6.key, B2, "stop", f"notes/{B2}/stop.json", "Orchestraty: NOTE-TEXT", at(10), at(10))
        rec.db.execute("UPDATE notes SET state = 'delivered' WHERE finding_key = ?", (f6.key,))   # already heard
        rec.add_label(f1.key, "real", "REASON-ONE", at(12))
        rec.add_label(f1.key, "harmless", "REASON-TWO", at(12, 5))                  # the latest counts
        rec.add_label(f2.key, "false", "REASON-THREE", at(13))
        rec.add_label(f5.key, "real", "REASON-ONE", at(12, day=before))
        rec.add_missed(at(13, 30), B2, "MISSED-WORDS")
        rec.add_missed(at(14), "", "MISSED-ELSEWHERE")              # orch missed outside a session
        committed(rec, rid, A1, "a1" * 20, at(10, 15))
        committed(rec, rid, A1, "a2" * 20, at(12, 30))
        committed(rec, rid, C4, "c4" * 20, at(16, 20), "branch")
        committed(rec, rid, OLD, "e0" * 20, at(17, day=before))                     # the day before
        branch_event(rec, A1, at(12, 31), merges.READY, "feat/refunds", commit="a2" * 20, how="pushed")
        branch_event(rec, A1, at(14, 2), merges.MERGED, "feat/refunds", commit="a2" * 20, how="merge",
                     into="origin/main")
        branch_event(rec, C4, at(16, 40), merges.MERGED, "claude/fix-login", commit="c4" * 20, how="squash",
                     into="origin/HEAD")                                            # merged before it was ready
        branch_event(rec, OLD, at(18, day=before), merges.READY, "feat/old", commit="e0" * 20, how="ended")
        branch_event(rec, OLD, at(19, day=before), merges.MERGED, "feat/old", commit="e0" * 20, how="fast-forward",
                     into="main")                                                   # the day before
    rec.close()
    return common


def small_day(state, tmp_path):
    """A record with one session that worked on DAY in the watched repository shop."""
    common = str(tmp_path / "shop" / ".git")
    config.watch(state, common)
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(common)
        session(rec, rid, "A1", "claude", "feat/refunds", tmp_path / "wa", at(9), at(12, 38), "ended")
        event(rec, "A1", at(9), "SessionStart", tmp_path / "wa")
        event(rec, "A1", at(12, 38), "Stop", tmp_path / "wa")
    rec.close()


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
# A busy day
# --------------------------------------------------------------------------------------- #
BUSY = """\
Digest of Wednesday 23 December 2026, for shop:

shop
  5 sessions worked:
    fix/tax (Codex), 00:15 to 11:00 (10 hours 45 minutes), still live
    feat/refunds (Claude Code), 09:00 to 12:38 (3 hours 38 minutes), ended
    chore/docs (plain git), 14:00 to 15:30 (1 hour 30 minutes), still live
    claude/fix-login (a cloud agent), latest commit at 16:20
    asha's search (team sync), latest commit at 17:05
  3 commits by 2 sessions:
    feat/refunds (Claude Code): 2 commits, 10:15 to 12:30
    claude/fix-login (a cloud agent): 1 commit, at 16:20
  2 branches merged (1 merge, 1 squash):
    feat/refunds (Claude Code) at 14:02 into origin/main (merge), 1 hour 31 minutes after it was ready
    claude/fix-login (a cloud agent) at 16:40 into origin/HEAD (squash)
  3 overlaps found (1 strong, 1 medium, 1 weak), 2 resolved:
    medium O1 e.py between fix/tax and feat/old: found Tue 22 Dec 10:00, resolved 09:30
    strong O3 a.py::charge -> b.py between feat/refunds and fix/tax: found 10:05, resolved 11:30
    medium O1 c.py between feat/refunds and fix/tax: found 10:10
    weak O2 d.py::total between feat/refunds and fix/tax: found 10:20
  3 notes delivered, 1 acted on:
    to fix/tax (Codex) at 10:06, about strong O3 a.py::charge -> b.py between feat/refunds and fix/tax, acted on
    to feat/refunds (Claude Code) at 10:12, about medium O1 c.py between feat/refunds and fix/tax
    to fix/tax (Codex) at 10:30, about a claim on a.py by feat/refunds
  2 risks still open now (1 strong, 1 medium):
    #1 strong O4 e.py::old -> f.py (removed) between fix/tax and feat/old, since Tue 22 Dec 09:00
    #2 medium O1 c.py between feat/refunds and fix/tax, since 10:10
  2 labels given (1 harmless, 1 false):
    harmless: strong O3 a.py::charge -> b.py between feat/refunds and fix/tax, at 12:05
    false: medium O1 c.py between feat/refunds and fix/tax, at 13:00
  1 missed-note report:
    about fix/tax at 13:30

1 missed-note report named no session the record has.

The numbers are those orch findings gives; they hold for 24 hours, and orch label <number> takes them.
"""


def test_a_busy_day(state, tmp_path):
    busy_day(state, tmp_path)
    before = fingerprint(state)
    made = digest.make(state, day=DAY, now=MORNING)
    assert made.text() == BUSY
    assert fingerprint(state) == before                               # read, never written
    for form in (made.text(), made.markdown(), json.dumps(made.data)):
        assert not [s for s in SECRETS if s in form]                  # no reason, report or note text
    numbers = json.loads(Path(state.numbers).read_text(encoding="utf-8"))["numbers"]
    assert [(e["n"], e["key"]) for e in numbers] == [(1, "O4|e.py::old|OLD|B2|f.py"), (2, "O1|c.py|A1|B2")]
    assert digest.make(state, day=DAY, now=MORNING + 60).text() == BUSY    # the numbers hold


def test_the_json_of_a_busy_day(state, tmp_path):
    common = busy_day(state, tmp_path)
    data = digest.make(state, day=DAY, now=MORNING).data
    assert data["schema"] == digest.DIGEST_SCHEMA == 1
    assert data["as_of"] == "2026-12-24T03:30:00Z"                      # 09:00 at +05:30, in UTC
    assert data["window"] == {"start": "2026-12-22T18:30:00Z", "end": "2026-12-23T18:30:00Z", "day": "2026-12-23"}
    assert data["missed_without_session"] == 1
    [repo] = data["repositories"]
    assert (repo["name"], repo["common_dir"], repo["quiet"]) == ("shop", os.path.normpath(common), False)
    s = repo["sections"]
    assert list(s) == ["sessions", "commits", "merged", "overlaps", "notes", "risks", "merge_plan", "labels",
                       "missed"]
    assert (s["commits"]["count"], s["commits"]["sessions"]) == (3, 2)
    assert s["commits"]["items"][0] == {"session": "A1", "name": "feat/refunds", "agent": "claude",
                                        "branch": "feat/refunds", "count": 2,
                                        "commits": [{"commit": "a1" * 20, "time": "2026-12-23T04:45:00Z",
                                                     "how": "reflog"},
                                                    {"commit": "a2" * 20, "time": "2026-12-23T07:00:00Z",
                                                     "how": "reflog"}]}
    assert s["merged"]["count"] == 2
    assert s["merged"]["by_how"] == {"merge": 1, "fast-forward": 0, "squash": 1, "rebase": 0, "unknown": 0}
    assert s["merged"]["items"][0] == {"session": "A1", "name": "feat/refunds", "agent": "claude",
                                       "branch": "feat/refunds", "how": "merge", "into": "origin/main",
                                       "commit": "a2" * 20, "at": "2026-12-23T08:32:00Z",
                                       "ready": "2026-12-23T07:01:00Z", "seconds": 5460}
    assert (s["merged"]["items"][1]["ready"], s["merged"]["items"][1]["seconds"]) == (None, None)
    assert s["merge_plan"] == {"branches": 0, "items": []}             # its repository is not a git one
    assert s["sessions"]["count"] == 5
    first = s["sessions"]["items"][0]
    assert first == {"session": "B2", "kind": "agent", "agent": "codex", "name": "fix/tax", "branch": "fix/tax",
                     "start": "2026-12-22T18:45:00Z", "end": "2026-12-23T05:30:00Z", "seconds": 38700, "live": True}
    assert [(x["session"], x["kind"]) for x in s["sessions"]["items"]] == [
        ("B2", "agent"), ("A1", "agent"), ("G3", "plain_git"), ("C4", "cloud"), ("T5", "team")]
    assert s["sessions"]["items"][3]["start"] is None and s["sessions"]["items"][3]["seconds"] is None
    assert (s["overlaps"]["found"], s["overlaps"]["resolved"]) == (3, 2)
    assert s["overlaps"]["by_strength"] == {"strong": 1, "medium": 1, "weak": 1}
    charge = s["overlaps"]["items"][1]
    assert charge["key"] == "O3|a.py::charge|A1|B2|b.py" and charge["what"] == "a.py::charge -> b.py"
    assert charge["sessions"] == [{"session": "A1", "name": "feat/refunds"}, {"session": "B2", "name": "fix/tax"}]
    assert (charge["found"], charge["resolved"], charge["open"]) == ("2026-12-23T04:35:00Z", "2026-12-23T06:00:00Z",
                                                                     False)
    assert s["overlaps"]["items"][0]["found"] is None                    # found before the day
    notes = s["notes"]
    assert (notes["delivered"], notes["acted_on"], notes["acted_minutes"]) == (3, 1, 30)
    assert [x["acted_on"] for x in notes["items"]] == [True, False, False]
    assert notes["items"][2]["finding"] is None
    assert notes["items"][2]["claim"] == {"key": notes["items"][2]["claim"]["key"], "target": "a.py",
                                          "session": "A1", "name": "feat/refunds"}
    assert [(x["number"], x["key"]) for x in s["risks"]["items"]] == [(1, "O4|e.py::old|OLD|B2|f.py"),
                                                                      (2, "O1|c.py|A1|B2")]
    assert s["risks"]["by_strength"] == {"strong": 1, "medium": 1}
    assert s["risks"]["items"][0]["first_seen"] == "2026-12-22T03:30:00Z"
    assert s["labels"]["by_verdict"] == {"real": 0, "harmless": 1, "false": 1}
    assert [(x["key"], x["verdict"]) for x in s["labels"]["items"]] == [("O3|a.py::charge|A1|B2|b.py", "harmless"),
                                                                        ("O1|c.py|A1|B2", "false")]
    assert s["missed"] == {"count": 1, "items": [{"at": "2026-12-23T08:00:00Z", "session": "B2", "name": "fix/tax"}]}
    assert "why" not in json.dumps(s["labels"]) and "text" not in json.dumps(s)


def test_the_markdown_of_a_busy_day(state, tmp_path):
    busy_day(state, tmp_path)
    md = digest.make(state, day=DAY, now=MORNING).markdown()
    lines = md.splitlines()
    assert lines[:3] == ["# Digest of Wednesday 23 December 2026", "",
                         "For shop, from 00:00 to 24:00, local time. Made on Thursday 24 December 2026 at 09:00."]
    assert "## shop" in lines and "**5 sessions worked**" in lines
    assert "- `fix/tax` (Codex), 00:15 to 11:00 (10 hours 45 minutes), still live" in lines
    assert "- `asha's search` (team sync), latest commit at 17:05" in lines
    assert "**3 commits by 2 sessions**" in lines and "**2 branches merged (1 merge, 1 squash)**" in lines
    assert ("- `feat/refunds` (Claude Code) at 14:02 into `origin/main` (merge), 1 hour 31 minutes after it was "
            "ready") in lines
    assert ("- #1 strong O4 `e.py::old -> f.py (removed)` between `fix/tax` and `feat/old`, since Tue 22 Dec 09:00"
            in lines)
    assert "- to `fix/tax` (Codex) at 10:30, about a claim on `a.py` by `feat/refunds`" in lines
    assert lines[-1] == ("The numbers are those `orch findings` gives; they hold for 24 hours, and "
                         "`orch label <number>` takes them.")
    assert md.endswith("\n") and "\r" not in md


def test_names_from_the_record_cannot_make_markup_or_lines(state, tmp_path):
    common = str(tmp_path / "sh*p_[1]" / ".git")
    config.watch(state, common)
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(common)
        session(rec, rid, "A1", "claude", "feat/a", tmp_path / "wa", at(9), at(10))
        session(rec, rid, "B2", "claude", "feat/`b`\n# not a heading", tmp_path / "wb", at(9), at(10))
        rec.put_finding(rid, Finding("O1|x|A1|B2", "O1", "strong", ("A1", "B2"), file="a`b`.py\n# not a heading"),
                        at(9, 30))
    rec.close()
    made = digest.make(state, day=DAY, now=MORNING)
    md = made.markdown().splitlines()
    assert "## sh\\*p\\_\\[1\\]" in md and md[2].startswith("For sh\\*p\\_\\[1\\], from 00:00")
    assert "- strong O1 ``a`b`.py?# not a heading`` between `feat/a` and `feat/?b????not?a?heading`: found 09:30" in md
    text = made.text().splitlines()
    assert "sh*p_[1]" in text
    assert "    strong O1 a`b`.py?# not a heading between feat/a and feat/?b????not?a?heading: found 09:30" in text
    assert not [line for line in md + text if line.startswith("# not")]


# --------------------------------------------------------------------------------------- #
# Quiet days, plurals and windows
# --------------------------------------------------------------------------------------- #
def test_a_quiet_day_says_so_in_one_line(state, tmp_path):
    assert digest.make(state, day=DAY, now=MORNING).text() == (
        "Nothing happened on Wednesday 23 December 2026: no repository is watched (orch watch in one).\n")
    assert not os.path.exists(state.root)                         # a digest makes nothing
    config.watch(state, str(tmp_path / "shop" / ".git"))
    assert not os.path.exists(state.record)
    assert digest.make(state, day=DAY, now=MORNING).text() == "Nothing happened on Wednesday 23 December 2026 in shop.\n"
    busy_day(state, tmp_path, name="tools")
    other = DAY - timedelta(days=5)                     # before anything in the record
    made = digest.make(state, day=other, now=MORNING)
    assert made.text().count("\n") > 1                  # the risks open now are still said ...
    assert "\nshop\n" not in made.text() and "\ntools: nothing happened.\n" in made.text()
    assert "Nothing happened in shop." in made.text()
    assert made.markdown().splitlines()[0] == "# Digest of Friday 18 December 2026"
    assert [r["quiet"] for r in made.data["repositories"]] == [True, True]


def test_a_quiet_day_with_nothing_open_is_one_line_in_every_form(state, tmp_path):
    common = str(tmp_path / "shop" / ".git")
    config.watch(state, common)
    rec = Record(state.record)
    with rec.transaction():
        rec.repo_id(common)
    rec.close()
    made = digest.make(state, day=DAY, now=MORNING)
    assert made.text() == "Nothing happened on Wednesday 23 December 2026 in shop.\n"
    assert made.markdown() == "# Digest of Wednesday 23 December 2026\n\nNothing happened on Wednesday 23 December " \
                              "2026 in shop.\n"
    assert made.data["repositories"][0]["sections"]["sessions"] == {"count": 0, "items": []}


def test_counts_take_the_right_plural():
    assert [digest.count(n, "session") for n in (0, 1, 2)] == ["0 sessions", "1 session", "2 sessions"]
    assert digest.count(2, "repository", "repositories") == "2 repositories"
    assert [digest.duration(s) for s in (0, 59, 60, 61 * 60, 2 * 3600, 2 * 3600 + 120)] == [
        "under a minute", "under a minute", "1 minute", "1 hour 1 minute", "2 hours", "2 hours 2 minutes"]


def test_one_of_each_is_said_in_the_singular(state, tmp_path):
    common = str(tmp_path / "shop" / ".git")
    config.watch(state, common)
    wa, wb = tmp_path / "wa", tmp_path / "wb"
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(common)
        session(rec, rid, "A1", "claude", "feat/a", wa, at(9), at(10, 1), "ended")
        session(rec, rid, "B2", "claude", "feat/b", wb, at(9), at(9, 30), "ended")
        event(rec, "A1", at(9), "SessionStart", wa)
        event(rec, "A1", at(10, 1), "Stop", wa)
        f = Finding("O1|c.py|A1|B2", "O1", "strong", ("A1", "B2"), file="c.py")
        rec.put_finding(rid, f, at(9, 10))
        delivered(rec, f.key, "A1", "next", at(9, 20))
        rec.add_label(f.key, "real", "REASON-ONE", at(9, 40))
        rec.add_missed(at(9, 50), "A1", "MISSED-WORDS")
    rec.close()
    text = digest.make(state, day=DAY, now=MORNING).text()
    for line in ("  1 session worked:", "    feat/a (Claude Code), 09:00 to 10:01 (1 hour 1 minute), ended",
                 "  1 overlap found (1 strong):", "  1 note delivered, none acted on:",
                 "  1 risk still open now (1 strong):", "  1 label given (1 real):", "  1 missed-note report:"):
        assert line in text.splitlines(), line
    assert "    feat/b (Claude Code)" not in text                                    # no event that day


def test_an_overlap_resolved_and_found_again_says_so(state, tmp_path):
    common = str(tmp_path / "shop" / ".git")
    config.watch(state, common)
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(common)
        session(rec, rid, "A1", "claude", "feat/a", tmp_path / "wa", at(9), at(18))
        session(rec, rid, "B2", "claude", "feat/b", tmp_path / "wb", at(9), at(18))
        f = Finding("O1|c.py|A1|B2", "O1", "medium", ("A1", "B2"), file="c.py")
        g = Finding("O1|d.py|A1|B2", "O1", "weak", ("A1", "B2"), file="d.py")
        rec.put_finding(rid, f, at(10))
        rec.resolve_finding(f.key, at(11))
        rec.put_finding(rid, f, at(12))                               # found again, open since
        rec.put_finding(rid, g, at(9, day=DAY - timedelta(days=1)))
        rec.resolve_finding(g.key, at(9, 30))
        rec.put_finding(rid, g, at(10, 30))                           # found again ...
        rec.resolve_finding(g.key, at(13))                            # ... and resolved again
    rec.close()
    made = digest.make(state, day=DAY, now=MORNING)
    assert made.text().splitlines()[2:6] == [
        "shop",
        "  1 overlap found (1 medium), 2 resolved:",
        "    weak O1 d.py between feat/a and feat/b: found Tue 22 Dec 09:00, resolved 13:00",
        "    medium O1 c.py between feat/a and feat/b: found 10:00, resolved 11:00, found again 12:00"]
    items = made.data["repositories"][0]["sections"]["overlaps"]["items"]
    assert [(x["found"], x["resolved"], x["found_again"], x["open"]) for x in items] == [
        (None, "2026-12-23T07:30:00Z", None, False),
        ("2026-12-23T04:30:00Z", "2026-12-23T05:30:00Z", "2026-12-23T06:30:00Z", True)]


def test_several_repositories(state, tmp_path):
    busy_day(state, tmp_path, name="shop")
    busy_day(state, tmp_path, name="tools", prefix="t")
    for name in ("docs", "site"):
        config.watch(state, str(tmp_path / name / ".git"))
    made = digest.make(state, day=DAY, now=MORNING)
    text = made.text()
    assert text.startswith("Digest of Wednesday 23 December 2026, for the 4 watched repositories:\n")
    assert text.index("\nshop\n") < text.index("\ntools\n")
    assert text.count("5 sessions worked:") == 2
    assert "Nothing happened in docs and site." in text
    assert "2 missed-note reports named no session the record has." in text
    assert [r["name"] for r in made.data["repositories"]] == ["shop", "tools", "docs", "site"]
    numbers = [x["number"] for r in made.data["repositories"] for x in r["sections"]["risks"]["items"]]
    assert numbers == [1, 2, 3, 4]                          # one numbering across them, as orch findings has


def test_a_repository_left_out_of_the_watch_list_is_left_out(state, tmp_path):
    busy_day(state, tmp_path, name="shop")
    common = busy_day(state, tmp_path, name="tools", prefix="t")
    config.unwatch(state, common)
    text = digest.make(state, day=DAY, now=MORNING).text()
    assert "tools" not in text and text.startswith("Digest of Wednesday 23 December 2026, for shop:")


def test_the_last_24_hours_and_since(state, tmp_path):
    busy_day(state, tmp_path)
    late = (MIDNIGHT - 6 * 60 * MINUTE) / NS           # 18:00 on DAY
    made = digest.make(state, now=late)
    assert made.data["window"] == {"start": "2026-12-22T12:30:00Z", "end": "2026-12-23T12:30:00Z", "day": None}
    text = made.text()
    assert text.startswith("Digest of the last 24 hours, since Tue 22 Dec 18:00, for shop:\n")
    assert "    fix/tax (Codex), Tue 22 Dec 23:30 to Wed 23 Dec 11:00 (11 hours 30 minutes), still live" in text
    assert "  2 risks still open (1 strong, 1 medium):" in text           # at the end of the window: no "now"
    since = digest.make(state, since=at(12) / NS, now=late).text()
    assert since.startswith("Digest since Wed 23 Dec 12:00, for shop:\n")
    assert "  4 sessions worked:" in since and "    fix/tax (Codex)" not in since
    assert "    feat/refunds (Claude Code), Wed 23 Dec 12:38 to Wed 23 Dec 12:38 (under a minute), ended" in since
    assert "  2 labels given (1 harmless, 1 false):" in since and "overlaps" not in since
    with pytest.raises(digest.Refused, match="after now"):
        digest.make(state, since=late + 60, now=late)
    with pytest.raises(digest.Refused, match="after today"):
        digest.make(state, day=DAY + timedelta(days=2), now=late)


def test_the_day_parser():
    assert digest.parse_day(" 2026-12-23 ") == DAY
    for bad in ("2026-13-01", "23-12-2026", "yesterday", "20261223", "2026-12-23T00:00"):
        with pytest.raises(digest.Refused, match="YYYY-MM-DD"):
            digest.parse_day(bad)


def test_days_are_local_days(state, tmp_path, monkeypatch):
    busy_day(state, tmp_path)
    monkeypatch.setattr(digest, "ZONE", timezone.utc)   # 00:15 at +05:30 is 18:45 the day before in UTC
    data = digest.make(state, day=DAY, now=MORNING).data
    assert data["window"] == {"start": "2026-12-23T00:00:00Z", "end": "2026-12-24T00:00:00Z", "day": "2026-12-23"}
    b2 = next(x for x in data["repositories"][0]["sections"]["sessions"]["items"] if x["session"] == "B2")
    assert (b2["start"], b2["end"]) == ("2026-12-23T04:50:00Z", "2026-12-23T05:30:00Z")


# --------------------------------------------------------------------------------------- #
# orch digest
# --------------------------------------------------------------------------------------- #
def test_orch_digest_prints_text_json_or_markdown(state, tmp_path, capsys):
    busy_day(state, tmp_path)
    assert cli.main(["digest", "--day", "2026-12-23"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Digest of Wednesday 23 December 2026, for shop:\n") and "5 sessions worked" in out
    assert cli.main(["digest", "--day", "2026-12-23", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == 1 and data["window"]["day"] == "2026-12-23" and data["as_of"].endswith("Z")
    assert cli.main(["digest", "--day", "2026-12-23", "--markdown"]) == 0
    assert capsys.readouterr().out.startswith("# Digest of Wednesday 23 December 2026\n")
    assert cli.main(["digest", "--since", "1d"]) == 0
    assert capsys.readouterr().out.startswith("Digest since ")
    assert cli.main(["digest"]) == 0
    assert capsys.readouterr().out.startswith(("Digest of the last 24 hours", "Nothing happened in the last 24 hours"))


def test_orch_digest_refuses_what_it_cannot_read(state, tmp_path, capsys):
    for args, said in ((["--day", "23/12/2026"], "--day takes a date as YYYY-MM-DD"),
                       (["--since", "soon"], "--since"),
                       (["--day", "2999-01-01"], "after today"),
                       (["--repo", str(tmp_path / "nowhere")], "is not a folder"),
                       (["--repo", str(tmp_path)], "no git repository and no folder project")):
        assert cli.main(["digest", *args]) == 2, args
        err = capsys.readouterr().err
        assert err.startswith("orch digest: ") and said in err, (args, err)
    with pytest.raises(SystemExit):
        cli.main(["digest", "--day", "2026-12-23", "--since", "1d"])
    with pytest.raises(SystemExit):
        cli.main(["digest", "--json", "--markdown"])


def test_orch_digest_for_one_repository(state, repo, git, tmp_path, capsys):
    busy_day(state, tmp_path, name="shop")
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(gitio.worktree_info(str(repo))["common_dir"])
        session(rec, rid, "R1", "claude", "feat/here", repo, at(9), at(10), "ended")
        event(rec, "R1", at(9, 5), "SessionStart", repo)
    rec.close()
    (repo / "sub").mkdir()
    assert cli.main(["digest", "--day", "2026-12-23", "--repo", str(repo / "sub")]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"Digest of Wednesday 23 December 2026, for {repo.name}:\n")
    assert "feat/here (Claude Code), 09:05 to 09:05 (under a minute), ended" in out and "shop" not in out
    assert "named no session" not in out                    # a report with no session is no one repository's
    assert cli.main(["digest", "--day", "2026-12-23", "--repo", str(repo), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [r["name"] for r in data["repositories"]] == [repo.name] and data["missed_without_session"] is None
    folder = tmp_path / "plain"
    (folder / "deep").mkdir(parents=True)
    rec = Record(state.record)
    with rec.transaction():
        rec.repo_id(str(folder))                            # a folder project: the record keeps its folder
    rec.close()
    assert cli.main(["digest", "--day", "2026-12-23", "--repo", str(folder / "deep")]) == 0
    assert capsys.readouterr().out == "Nothing happened on Wednesday 23 December 2026 in plain.\n"


# --------------------------------------------------------------------------------------- #
# The daily file
# --------------------------------------------------------------------------------------- #
def switch(state, on):
    cfg = config.load(state)
    cfg["digest"] = on
    config.save(state, cfg)


def test_the_switch_is_off_by_default_and_beside_the_others(state, capsys):
    assert config.DEFAULTS["digest"] is False and config.load(state)["digest"] is False
    assert cli.main(["config"]) == 0
    assert "digest: off" in capsys.readouterr().out
    assert cli.main(["config", "digest", "on"]) == 0
    out = capsys.readouterr().out
    assert "digest: on" in out and os.path.join(state.root, "digests") in out and "last 30" in out
    assert config.load(state)["digest"] is True
    assert cli.main(["config", "digest"]) == 0
    assert capsys.readouterr().out.strip().startswith("digest: on")
    assert cli.main(["config", "digest", "off"]) == 0
    assert "digest: off" in capsys.readouterr().out and config.load(state)["digest"] is False


def test_the_coordinator_writes_the_day_before_once_after_midnight(state, tmp_path):
    small_day(state, tmp_path)
    switch(state, True)
    now = [MIDNIGHT - 60 * NS]                                   # 23:59 on DAY
    c = cmain.Coordinator(state, now_ns=lambda: now[0])
    try:
        c.step()
        folder = Path(state.root) / "digests"
        assert sorted(p.name for p in folder.iterdir()) == ["2026-12-22.md"]   # the day before DAY: quiet
        now[0] = MIDNIGHT + 30 * NS                              # 00:00:30, the next day
        c.step()
        path = folder / "2026-12-23.md"
        text = path.read_text(encoding="utf-8")
        assert text.startswith("# Digest of Wednesday 23 December 2026\n") and "**1 session worked**" in text
        assert "- `feat/refunds` (Claude Code), 09:00 to 12:38 (3 hours 38 minutes), ended" in text
        assert "Made on Thursday 24 December 2026 at 00:00." in text
        path.write_text("kept\n", encoding="utf-8")
        now[0] += 3600 * NS
        c.step()
        assert path.read_text(encoding="utf-8") == "kept\n"     # written once
    finally:
        c.close()
    c = cmain.Coordinator(state, now_ns=lambda: now[0])           # a coordinator started later that day
    try:
        c.step()
        assert path.read_text(encoding="utf-8") == "kept\n"
        assert sorted(p.name for p in folder.iterdir()) == ["2026-12-22.md", "2026-12-23.md"]
        now[0] = MIDNIGHT + (24 * 3600 - 60) * NS                  # 23:59 the next day: nothing for today
        c.step()
        assert sorted(p.name for p in folder.iterdir()) == ["2026-12-22.md", "2026-12-23.md"]
        now[0] = MIDNIGHT + 24 * 3600 * NS + NS                    # just after the next midnight
        c.step()
        assert (folder / "2026-12-24.md").read_text(encoding="utf-8").startswith(
            "# Digest of Thursday 24 December 2026\n")
    finally:
        c.close()
    assert not [p for p in folder.iterdir() if p.name.endswith(".orch-tmp")]


def test_the_daily_files_are_kept_to_30(state):
    folder = Path(state.root) / "digests"
    folder.mkdir(parents=True)
    first = date(2026, 11, 1)
    for i in range(31):
        (folder / f"{(first + timedelta(days=i)).isoformat()}.md").write_text("old\n", encoding="utf-8")
    (folder / "notes.txt").write_text("mine\n", encoding="utf-8")
    (folder / "2026-10-01.md.bak").write_text("mine\n", encoding="utf-8")
    assert digest.write_daily(state, DAY, now=MORNING) == str(folder / "2026-12-23.md")
    names = sorted(p.name for p in folder.iterdir())
    kept = [n for n in names if re.fullmatch(r"\d{4}-\d\d-\d\d\.md", n)]
    assert len(kept) == 30 and kept[0] == "2026-11-03.md" and kept[-1] == "2026-12-23.md"
    assert "notes.txt" in names and "2026-10-01.md.bak" in names
    assert digest.write_daily(state, DAY, now=MORNING) is None          # there already


def test_off_writes_nothing(state, tmp_path):
    small_day(state, tmp_path)
    now = [MIDNIGHT + 30 * NS]
    c = cmain.Coordinator(state, now_ns=lambda: now[0])
    try:
        c.step()
        assert not os.path.exists(os.path.join(state.root, "digests"))
        switch(state, True)                                       # turned on during the day ...
        c.reload_config()
        now[0] += 60 * NS
        c.step()
        assert os.listdir(os.path.join(state.root, "digests")) == ["2026-12-23.md"]   # ... the day before's at once
        switch(state, False)
        c.reload_config()
        now[0] += 24 * 3600 * NS
        c.step()
        assert os.listdir(os.path.join(state.root, "digests")) == ["2026-12-23.md"]
    finally:
        c.close()


def test_a_digest_that_cannot_be_written_stays_out_of_the_coordinators_way(state, tmp_path):
    switch(state, True)
    Path(state.root).mkdir(parents=True, exist_ok=True)
    (Path(state.root) / "digests").write_text("a file where the folder goes\n", encoding="utf-8")
    now = [MIDNIGHT + 30 * NS]
    c = cmain.Coordinator(state, now_ns=lambda: now[0])
    try:
        c.step()                                                  # logged, not raised
        c.step()
    finally:
        c.close()


def test_doctor_says_where_the_daily_files_are(state, tmp_path):
    def notes():
        return [line for line in doctor_lines(state, tmp_path) if "daily digest" in line]
    assert notes() == []
    switch(state, True)
    [line] = notes()
    assert line.startswith("note  daily digest: on") and os.path.join(state.root, "digests") in line
    assert "none written yet" in line
    digest.write_daily(state, DAY, now=MORNING)
    [line] = notes()
    assert "the latest is 2026-12-23.md" in line


def doctor_lines(state, cwd):
    lines = []

    class Out:
        def write(self, text):
            lines.append(text)

        def flush(self):
            pass
    doctor.run(state, str(cwd), out=Out(), index=False)
    return "".join(lines).splitlines()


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


PLAN = {"branches": 2, "steps": [{"step": 1, "branches": [{"key": "local:feat/a", "name": "feat/a", "kind": "local"},
                                                         {"key": "local:feat/b", "name": "feat/b", "kind": "local"}]}]}


def test_the_user_page_names_every_field_the_json_gives(state, tmp_path, monkeypatch):
    busy_day(state, tmp_path)
    monkeypatch.setattr(digest, "_plan", lambda state, common_dir, now: PLAN)     # as know.mergeplan gives it
    data = digest.make(state, day=DAY, now=MORNING).data
    [repo] = data["repositories"]
    s = repo["sections"]

    def keys(items, less=()):
        return set().union(*(set(x) for x in items)) - set(less)
    finding = set(next(x["finding"] for x in s["notes"]["items"] if x["finding"]))
    seen = {"Top level": set(data), "The window": set(data["window"]), "A repository": set(repo),
            "The sessions section": set(s["sessions"]), "A session": keys(s["sessions"]["items"]),
            "The commits section": set(s["commits"]), "A session's commits": keys(s["commits"]["items"]),
            "A commit": keys(c for x in s["commits"]["items"] for c in x["commits"]),
            "The merged section": set(s["merged"]), "A branch merged": keys(s["merged"]["items"]),
            "The overlaps section": set(s["overlaps"]), "An overlap": keys(s["overlaps"]["items"], finding),
            "The notes section": set(s["notes"]), "A note": keys(s["notes"]["items"]),
            "A claim": keys(x["claim"] for x in s["notes"]["items"] if x["claim"]),
            "The risks section": set(s["risks"]), "A risk": keys(s["risks"]["items"], finding),
            "The labels section": set(s["labels"]), "A label": keys(s["labels"]["items"], finding),
            "The missed section": set(s["missed"]), "A report": keys(s["missed"]["items"]),
            "The merge plan section": set(s["merge_plan"]), "A branch in the plan": keys(s["merge_plan"]["items"]),
            "A finding": finding, "A session it is between": keys(x for f in s["overlaps"]["items"]
                                                                  for x in f["sessions"])}
    for items in (s["overlaps"]["items"], s["risks"]["items"], s["labels"]["items"],
                  [x["finding"] for x in s["notes"]["items"] if x["finding"]]):
        assert all(finding <= set(x) for x in items)
    page = documented("digest.md")
    for heading, fields in seen.items():
        assert fields and set(page.get(heading, [])) == fields, heading
    assert set(page) == set(seen)
    text = (DOCS / "digest.md").read_text(encoding="utf-8")
    assert "`" + "`, `".join(s) + "`" in text                     # the sections, named in their order
    assert [f.__name__ for f in digest.SECTIONS] == ["sessions_worked", "commits_made", "branches_merged",
                                                     "overlaps_found", "notes_delivered", "risks_open", "merge_plan",
                                                     "labels_given", "missed_reports"]


# --------------------------------------------------------------------------------------- #
# The budget
# --------------------------------------------------------------------------------------- #
@pytest.mark.heavy
def test_a_day_of_20_sessions_and_50000_events_in_under_a_second(state, tmp_path):
    common = str(tmp_path / "shop" / ".git")
    config.watch(state, common)
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(common)
        tops = {f"S{i:02d}": tmp_path / f"wt-{i:02d}" for i in range(20)}
        for i, (sid, top) in enumerate(tops.items()):
            session(rec, rid, sid, "claude", f"feat/{i:02d}", top, at(0, 1), at(23, 58), "ended" if i % 2 else "live")
        rows = []
        for n in range(50_000):
            sid = f"S{n % 20:02d}"
            ts = at(0, 1) + n * (86_000 * NS // 50_000)
            rows.append((ts, "claude", "PostToolUse", sid, "Edit", f"t{n}", str(tops[sid]),
                         str(tops[sid] / f"f{n % 40}.py")))
        rec.db.executemany("INSERT INTO events (ts, agent, event, session_id, tool_name, tool_use_id, cwd, file_path) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        for i in range(60):
            a, b = f"S{i % 20:02d}", f"S{(i + 1) % 20:02d}"
            f = Finding(f"O1|f{i % 40}.py|{a}|{b}|{i}", "O1", ("strong", "medium", "weak")[i % 3], tuple(sorted((a, b))),
                        file=f"f{i % 40}.py")
            rec.put_finding(rid, f, at(1) + i * MINUTE)
            if i % 2:
                rec.resolve_finding(f.key, at(12) + i * MINUTE)
            delivered(rec, f.key, b, "next", at(2) + i * MINUTE)
            rec.add_label(f.key, "real", "REASON-ONE", at(13) + i * MINUTE)
            rec.add_missed(at(14) + i * MINUTE, a, "MISSED-WORDS")
    rec.close()

    def measure():
        started = time.perf_counter()
        made = digest.make(state, day=DAY, now=MORNING)
        made.text(), made.markdown(), json.dumps(made.data)
        took = (time.perf_counter() - started) * 1000
        assert made.data["repositories"][0]["sections"]["sessions"]["count"] == 20
        assert made.data["repositories"][0]["sections"]["notes"]["delivered"] == 60
        return took, 1000.0, f"the digest of a day of 20 sessions and 50,000 events took {took:.0f} ms"
    within_budget(measure)
