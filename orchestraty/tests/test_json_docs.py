"""docs/status-json.md and docs/events-json.md name every field orch status --json and
orch events --json give, and status-json.md no field they do not."""
import io
import json
import os
import re
import time
from pathlib import Path

import pytest

from helpers import spool_event
from orchestraty import claims, config, declarations, events, status
from orchestraty.capture.hook import take_slot
from orchestraty.coordinator import main as cmain
from orchestraty.delivery import slots
from orchestraty.paths import State

DOCS = Path(__file__).resolve().parents[1] / "docs"
ORIGINAL = "def charge(amount, currency):\n    return amount\n"
BROKEN = "def charge(amount):\n    return amount\n"
USES = "from a import charge\n\n\ndef use():\n    return charge(2, 'USD')\n"


@pytest.fixture
def state(state_root):
    return State(str(state_root))


def settle(c):
    for _ in range(3):
        c.step()
        c.livemap.indexes.wait(120)
        c._last_scan = None
    c.step()


def edit(state, c, sid, top, rel, text):
    (top / rel).write_text(text, encoding="utf-8")
    spool_event(state.root, sid, "PostToolUse", top, tool_name="Edit", file_path=str(top / rel))
    settle(c)


def tables(page):
    """{heading: [field]} from a docs page: the first cell of each table row that is a `name`."""
    out, heading = {}, None
    for line in (DOCS / page).read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            heading = line.lstrip("#").strip()
        m = re.match(r"^\| `([a-z0-9_]+)` \|", line)
        if m:
            out.setdefault(heading, []).append(m.group(1))
    return out


def test_the_event_docs_explain_when_a_note_can_be_written_twice():
    docs = (DOCS / "events-json.md").read_text(encoding="utf-8")
    assert "The same note ID can have more than one `note_written` event" in docs


def test_the_json_docs_name_every_field(state, repo, git, tmp_path):
    config.watch(state, str(repo / ".git"))
    wa, wb = tmp_path / "wt-a", tmp_path / "wt-b"
    git(repo, "worktree", "add", "-q", "-b", "feat-a", str(wa))
    git(repo, "worktree", "add", "-q", "-b", "feat-b", str(wb))
    for sid, top in (("A", wa), ("B", wb)):
        spool_event(state.root, sid, "SessionStart", top)
    c = cmain.Coordinator(state)
    try:
        c.step()
        assert c.livemap.indexes.wait(120)
        edit(state, c, "A", wa, "a.py", BROKEN)
        edit(state, c, "B", wb, "c.py", USES)
        declarations.append(state, "A", ["a.py"], ["a.py::charge"], "a line")
        claims.append_claim(state, "A", str(repo / ".git"), "symbol", "a.py::charge", "a.py", True, 30)
        declarations.append(state, "B", ["a.py"], [])                            # O7 with A's claim
        c.step()

        # orch status --json, with the coordinator running, in a pass that began two minutes ago
        Path(state.alive).write_bytes(b"%d" % (time.time() - 120))
        Path(state.info).write_text(json.dumps({"pid": os.getpid(), "started": time.time(), "version": "0"}),
                                    encoding="utf-8")
        data = status.collect(state)
        doc = tables("status-json.md")
        assert set(data) == set(doc["The object"])
        assert set(data["coordinator"]) == set(doc["`coordinator`"])
        [repository] = data["repositories"]
        assert set(repository) == set(doc["Repository"]) - {"team"}               # team only where it is on
        a = repository["sessions"][0]
        assert set(a) == set(doc["Session"]) and set(a["changes"]) == set(doc["`changes`"])
        assert set(a["changes"]["symbols"][0]) == set(doc["Symbol"]) and set(a["declared"][0]) == set(doc["`declared`"])
        assert set(a["claims"][0]) == set(doc["`claims`"])
        assert repository["overlaps"] and all(set(f) == set(doc["Overlap"]) for f in repository["overlaps"])
        assert "O7" in {f["rule"] for f in repository["overlaps"]}
        assert repository["merge_order"] and all(set(m) == set(doc["`merge_order`"]) for m in repository["merge_order"])
        assert set(repository["together"]) == set(doc["`together`"]) and repository["together"]["results"] == []
        assert set(repository["typescript"]) == set(doc["`typescript`"]) and repository["typescript"]["runs"] == []
        text = (DOCS / "status-json.md").read_text(encoding="utf-8")
        for f in repository["overlaps"]:
            assert f"| `{f['rule']}` " in text and all(f"`{k}`" in text for k in f["detail"])

        # orch events --json: everything that happens next, too
        assert take_slot(slots.next_slot(state, "B"))
        c.step()
        edit(state, c, "A", wa, "a.py", ORIGINAL)
        claims.append_release(state, str(repo / ".git"), target="a.py::charge")
        spool_event(state.root, "B", "SessionEnd", wb, reason="other")
        c.step()
    finally:
        c.close()
    out = io.StringIO()
    events.run(state, out, as_json=True)
    got = [json.loads(line) for line in out.getvalue().splitlines()]
    assert {e["event"] for e in got} == set(events.KINDS)
    page = (DOCS / "events-json.md").read_text(encoding="utf-8")
    assert set(tables("events-json.md")["Schema 1"]) >= {"schema", "id", "event", "time", "ts", "session"}
    for kind in events.KINDS:
        assert f"| `{kind}` |" in page
    for key in sorted({k for e in got for k in e}):
        assert f"`{key}`" in page, key


def test_the_branch_events_are_documented(state, repo, git, tmp_path):
    """branch_ready and branch_merged, each with a row, and every field and how they give named."""
    from orchestraty.know import merges
    config.watch(state, str(repo / ".git"))
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "-b", "feat", str(wt))
    spool_event(state.root, "A", "SessionStart", wt)
    c = cmain.Coordinator(state)
    try:
        settle(c)
        (wt / "c.py").write_text("x = 1\n", encoding="utf-8")
        git(wt, "add", "c.py")
        git(wt, "commit", "-q", "-m", "work")
        settle(c)
        git(repo, "merge", "-q", "--no-ff", "-m", "merged", "feat")
        settle(c)
    finally:
        c.close()
    out = io.StringIO()
    events.run(state, out, as_json=True)
    got = [e for e in map(json.loads, out.getvalue().splitlines()) if e["event"] in events.BRANCH_KINDS]
    assert [(e["event"], e["how"]) for e in got] == [("branch_ready", "merged"), ("branch_merged", "merge")]
    page = (DOCS / "events-json.md").read_text(encoding="utf-8")
    for kind in events.BRANCH_KINDS:
        assert f"| `{kind}` |" in page
    for key in sorted({k for e in got for k in e}):
        assert f"`{key}`" in page, key
    for how in merges.READY_HOW + merges.MERGED_HOW:
        assert f"`{how}`" in page, how


def test_the_team_block_is_documented_both_ways(state, repo, git, tmp_path, monkeypatch):
    """The team block's fields, each named in status-json.md and none named there that it lacks."""
    from test_team_cli import PEOPLE, POLICY
    from test_team_status import BOB, with_rows
    from orchestraty import cli
    from orchestraty.team import seal
    git(repo, "config", "user.email", "alice@example.com")
    bare = tmp_path / "origin.git"
    git(tmp_path, "clone", "-q", "--bare", str(repo), str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    for rel, text in ((".orchestraty/policy.yml", POLICY), (".orchestraty/people.yml", PEOPLE)):
        (repo / rel).parent.mkdir(exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
        git(repo, "add", rel)
    git(repo, "commit", "-q", "-m", "team files")
    git(repo, "push", "-q", "origin", "main")
    config.watch(state, str(repo / ".git"))
    monkeypatch.chdir(repo)
    assert cli.main(["team", "on", "--yes"]) == 0
    with_rows(state, repo, writers=[{"entries": [BOB]}], withheld=[seal.Withheld("sessions[].branch", "grammar", "1a2b3c4d")],
              sent=(1, "c" * 40, 900, 1, "pushed"))
    doc = tables("status-json.md")
    [repository] = status.collect(state, with_lines=True)["repositories"]
    t = repository["team"]
    assert set(repository) == set(doc["Repository"])
    assert set(t) == set(doc["`team`"]) and set(t["policy"]) == set(doc["`team.policy`"])
    assert set(t["me"]) == set(doc["`team.me`"]) and set(t["sent"]) == set(doc["`team.sent`"])
    assert set(t["withheld_24h"][0]) == set(doc["`team.withheld_24h`"])
    assert set(t["writers"][0]) == set(doc["Team writer"]) and set(t["writers"][0]["entries"][0]) == set(doc["Team writer entry"])
    from orchestraty.team import view
    assert set(t["fetch"]) == set(doc["`team.fetch`"])                         # orch team on's first fetch
    assert set(view.session_team(None, with_lines=True)) == set(doc["Team session"])
    claim = {"kind": "area", "target": "pkg", "file": "", "hard": 1, "since": 5_000_000_000, "until": 9_000_000_000}
    assert set(view.team_claim(claim)) == set(doc["Team claim"])


def test_the_repositories_not_watched_are_documented(state, tmp_path):
    entry = {"common_dir": str(tmp_path / "api" / ".git"), "name": "api", "folder": str(tmp_path / "api"), "sessions": 1}
    Path(state.root).mkdir(parents=True, exist_ok=True)
    Path(state.unwatched).write_text(json.dumps({"schema": 1, "repositories": [entry]}), encoding="utf-8")
    Path(state.alive).touch()
    [got] = status.collect(state)["unwatched"]
    assert set(got) == set(tables("status-json.md")["`unwatched`"])
