"""Nothing a hook payload or a commit message carries reaches what this work shows. A marker of its
own goes in every place a payload can carry text (the prompt, each tool's input and output, the
commands, the files' contents) and in every commit message; the story of tests/know_story.py is
played with them; then no marker may show in orch why, trail, blame, review, merge-plan, brief,
digest, stats or events, as text or --json, in the digest's daily file, in the MCP tools' answers,
in the dashboard's endpoints, in the team records on the remote or in the record itself (but for
the label's reason, which is the user's own words and stays in their record)."""
import json
import time
from pathlib import Path

import pytest

from know_story import common, story, team  # noqa: F401  (fixtures)
from orchestraty import cli
from orchestraty.coordinator.record import Record
from orchestraty.know import digest
from orchestraty.mcp import tools
from orchestraty.ui import know as ui_know, plans as ui_plans
from team_harness import NS, run_git

pytestmark = pytest.mark.heavy        # two machines, git and the coordinator: the full run's

PLACES = ("prompt", "old", "new", "content", "command", "output", "patch", "file", "message", "reason")
MARKS = {place: f"QZ{place.upper()}7731" for place in PLACES}


@pytest.fixture
def marked(team, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ORCH_HOME", team.alice.state.root)

    def run(argv):
        with monkeypatch.context() as m:
            m.setattr(time, "time", lambda: team.clock() / NS)
            assert cli.main(argv) == 0
    s = story(team, words=MARKS, run=run)
    s.team, s.alice, s.bob = team, team.alice, team.bob
    return s


def test_the_markers_were_there_to_leak(marked):
    s = marked
    sent = b"".join(s.agents.sent).decode("utf-8")
    assert [p for p in ("prompt", "old", "new", "content", "command", "output", "patch") if MARKS[p] not in sent] == []
    log = run_git(s.alice.clone, "log", "--all", "--format=%B")
    assert MARKS["message"] in log and MARKS["file"] in (s.alice.worktrees["A2"] / "pkg" / "cart.py").read_text(
        encoding="utf-8")
    rec = Record(s.alice.state.record, readonly=True)
    try:
        assert [r["why"] for r in rec.db.execute("SELECT why FROM labels")] == [MARKS["reason"]]
    finally:
        rec.close()


def test_no_marker_shows_in_anything_this_work_shows(marked, capsys, monkeypatch):
    s = marked
    alice = s.alice
    clone, wa1, wa2 = str(alice.clone), str(alice.worktrees["A1"]), str(alice.worktrees["A2"])
    run_git(alice.clone, "fetch", "-q", "origin")
    look = alice.folder / "bob-view"
    run_git(alice.clone, "worktree", "add", "-q", "--detach", str(look), "origin/feat/refunds-ui")
    rec = Record(alice.state.record, readonly=True)
    try:
        keys = sorted(f["key"] for f in rec.findings(states=None))
        sids = sorted(x["id"] for x in rec.sessions())
    finally:
        rec.close()
    shown = {}

    def orch(where, *argv):
        monkeypatch.chdir(where)
        capsys.readouterr()
        code = cli.main(list(argv))
        got = capsys.readouterr()
        shown["orch " + " ".join(argv)] = f"{code}\n{got.out}\n{got.err}"

    for form in ([], ["--json"]):
        orch(clone, "why", *form)
        for key in keys:
            orch(clone, "why", key, *form)
        orch(clone, "trail", "--repo", clone, *form)
        orch(clone, "trail", "--all", *form)
        for sid in sids:
            orch(clone, "trail", "--session", sid, *form)
        orch(clone, "blame", "pkg/billing.py", *form)
        orch(clone, "blame", "pkg/billing.py::charge", *form)
        orch(wa1, "blame", "pkg/billing.py::charge", *form)
        orch(wa2, "blame", "pkg/cart.py", *form)
        orch(str(look), "blame", "pkg/refunds.py", *form)
        orch(clone, "review", *form)
        orch(clone, "merge-plan", *form)
        orch(wa2, "brief", *form)
        orch(wa1, "brief", *form)
        orch(clone, "brief", "origin/feat/refunds-ui", *form)
        orch(clone, "digest", *form)
        orch(clone, "stats", *form)
        orch(clone, "events", "--once", *form)
    orch(clone, "merge-plan", "--short")
    orch(clone, "digest", "--markdown")
    orch(clone, "stats", "--summary")
    assert all(text.startswith("0\n") for text in shown.values()), [k for k, v in shown.items() if v[:2] != "0\n"]

    written = digest.write_daily(alice.state, digest.today(time.time()))           # the daily file, for today
    shown["the daily digest file"] = Path(written).read_text(encoding="utf-8")

    for folder in (wa1, wa2):
        for name, args in (("why", {}), ("branch_brief", {}), ("provenance", {"path": "pkg/billing.py", "line": 1}),
                           ("provenance", {"path": "pkg/billing.py", "symbol": "charge"})):
            try:
                answer, text = tools.call(alice.state, folder, name, args)
                shown[f"mcp {name} {args} in {folder}"] = json.dumps(answer) + text
            except tools.ToolError as exc:
                shown[f"mcp {name} {args} in {folder}"] = str(exc)
        for key in keys:
            try:
                answer, text = tools.call(alice.state, folder, "why", {"finding": key})
                shown[f"mcp why {key} in {folder}"] = json.dumps(answer) + text
            except tools.ToolError as exc:
                shown[f"mcp why {key} in {folder}"] = str(exc)

    for key in keys:
        shown[f"GET /api/why/{key}"] = json.dumps(ui_know.why_answer(alice.state, key))
    for sid in sids:
        shown[f"GET /api/trail?session={sid}"] = json.dumps(ui_know.trail_answer(alice.state, {"session": sid}))
    shown["GET /api/review"] = json.dumps(ui_plans.review_answer(alice.state))
    shown["GET /api/merge-plan"] = json.dumps(ui_plans.plan_answer(alice.state))
    shown["GET /api/digest"] = json.dumps(ui_plans.digest_answer(alice.state, {}))

    for machine in (alice, s.bob):
        device = machine.device()["id"]
        shown[f"{machine.name}'s team record"] = run_git(s.team.remote, "cat-file", "blob",
                                                         f"refs/orchestraty/{machine.name}/{device}:record.json")
    leaks = {name: [p for p in PLACES if MARKS[p] in text] for name, text in shown.items()}
    assert {name: found for name, found in leaks.items() if found} == {}
    assert len(shown) >= 70                                    # every command, form and folder above


def test_the_records_keep_no_marker_but_the_users_own_reason(marked):
    s = marked
    for machine, allowed in ((s.alice, {"reason"}), (s.bob, set())):
        data = b"".join(p.read_bytes() for p in Path(machine.state.record).parent.glob(Path(machine.state.record).name + "*"))
        assert {p for p in PLACES if MARKS[p].encode("ascii") in data} <= allowed, machine.name
