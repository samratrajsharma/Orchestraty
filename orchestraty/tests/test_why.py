"""orch why: the evidence behind a finding, explained from what the record holds, without ever
writing to it."""
import ast
import json
import os
import re
import sqlite3
import time
from pathlib import Path

import pytest

from helpers import piped, within_budget
from orchestraty import cli, feedback, stats, together
from orchestraty.coordinator.record import Record
from orchestraty.know import why
from orchestraty.paths import State
from orchestraty.rules.overlap import Finding

NS = 1_000_000_000
A, B, T = "A1b2c3d4-aaaa", "B5e6f7a8-bbbb", "team-7f3a9c2e41b0"
REPO = "/w/repo/.git"
RULES_PY = Path(why.__file__).resolve().parents[1] / "rules" / "overlap.py"
DOCS = Path(__file__).resolve().parents[1] / "docs"
CHARGE = ["parameter amount renamed to total"]
TASK = "refunds in cents, for the March release"
MINE = "rename the amount everywhere"

KEYS = {
    "O1": f"O1|c.py|{A}|{B}",
    "O2": f"O2|m.py::f|{A}|{B}",
    "O3": f"O3|a.py::charge|{A}|{B}|c.py",
    "O4": f"O4|a.py::refund|{A}|{B}|c.py",
    "O5": f"O5|POST /refunds|{A}|{B}",
    "O6": f"O6|a.py::charge|{A}",
    "O7": f"O7|m.py::f|{A}|{B}",
    "W1": f"W1|/w/wt-shared|{A}|{B}",
}
TS = f"O3|web/pay.ts::pay|{A}|{B}|web/cart.ts"
LATENT = f"O3|a.py::charge|{A}|{B}|d.py"
TEAM_KEY = f"O3|a.py::charge|{A}|{T}|r.py"


@pytest.fixture
def state(state_root):
    return State(str(state_root))


def session(rec, rid, sid, agent, branch, t, top="", live=True):
    rec.put_session({"id": sid, "agent": agent, "repo_id": rid, "cwd": top, "worktree": top, "branch": branch,
                     "base_commit": "c0ffee", "base_guessed": 0, "started": t - 3600 * NS, "last_seen": t,
                     "state": "live" if live else "ended", "turn": "", "note": ""})


def findings(t):
    """One finding of each rule between A and B, a TypeScript one, a latent one and one with a
    teammate's branch, each first seen a minute after the one before."""
    uses = {"uses": [{"symbol": "c.py::use", "lines": [5, 9]}], "latent": False, "moved_to": ""}
    out = [
        Finding(KEYS["O1"], "O1", "weak", (A, B), file="c.py", detail={"file": "c.py"}),
        Finding(KEYS["O2"], "O2", "medium", (A, B), symbol="m.py::f", file="m.py",
                detail={"symbol": "m.py::f", "kinds": {A: "modified", B: "modified"}}),
        Finding(KEYS["O3"], "O3", "strong", (A, B), changer=A, receiver=B, symbol="a.py::charge", file="c.py",
                detail=dict(uses, symbol="a.py::charge", kind="modified", reasons=CHARGE)),
        Finding(KEYS["O4"], "O4", "strong", (A, B), changer=A, receiver=B, symbol="a.py::refund", file="c.py",
                detail={"symbol": "a.py::refund", "kind": "removed", "moved_to": "", "latent": False, "reasons": [],
                        "uses": [{"symbol": "c.py::undo", "lines": [12]}]}),
        Finding(KEYS["O5"], "O5", "strong", (A, B), symbol="app.py::create", file="app.py",
                detail={"method": "POST", "path": "/refunds", "framework": "fastapi", "changes": {
                    A: {"kind": "added", "handler": "app.py::create", "file": "app.py", "line": 7, "from": "",
                        "to": ""},
                    B: {"kind": "changed", "handler": "app.py::create", "file": "app.py", "line": 9, "from": "",
                        "to": "PUT /refunds"}}}),
        Finding(KEYS["O6"], "O6", "strong", (A,), changer=A, symbol="a.py::charge", file="a.py",
                detail={"symbol": "a.py::charge", "kind": "modified", "reasons": CHARGE,
                        "left": [{"symbol": "b.py::pay", "file": "b.py", "lines": [5]}]}),
        Finding(KEYS["O7"], "O7", "medium", (A, B), symbol="m.py::f", file="m.py",
                detail={"what": "m.py::f", "kind": "symbol", "how": {A: "declared", B: "claimed"}}),
        Finding(KEYS["W1"], "W1", "medium", (A, B), file="", detail={"worktree": "/w/wt-shared"}),
        Finding(TS, "O3", "medium", (A, B), changer=A, receiver=B, symbol="web/pay.ts::pay", file="web/cart.ts",
                detail={"symbol": "web/pay.ts::pay", "kind": "modified", "moved_to": "", "latent": False,
                        "reasons": ["parameter total added"], "language": "typescript", "heuristic": True,
                        "evidence": "import", "source": "./pay", "uses": [{"symbol": "web/cart.ts", "lines": [3]}]}),
        Finding(LATENT, "O3", "strong", (A, B), changer=A, receiver=B, symbol="a.py::charge", file="d.py",
                detail=dict(uses, symbol="a.py::charge", kind="modified", reasons=CHARGE, latent=True,
                            uses=[{"symbol": "d.py::later", "lines": [2]}])),
        Finding(TEAM_KEY, "O3", "strong", (A, T), changer=A, receiver=T, symbol="a.py::charge", file="r.py",
                detail=dict(uses, symbol="a.py::charge", kind="modified", reasons=CHARGE, evidence="commits",
                            uses=[{"symbol": "r.py::refund", "lines": [12]}])),
    ]
    return [(f, t - (len(out) - i) * 60 * NS) for i, f in enumerate(out)]


def fill(state, repo=REPO):
    """A record as the coordinator leaves it: two sessions here, a teammate's branch, a finding of
    each rule, notes written and taken, a label, and what A declared and claimed."""
    t = time.time_ns()
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(repo)
        session(rec, rid, A, "claude", "feat-a", t, "/w/wt-a")
        session(rec, rid, B, "codex", "feat-b", t, "/w/wt-b")
        session(rec, rid, T, "team", "origin/feat/refunds", t)
        rec.put_team_session({"session_id": T, "repo_id": rid, "remote": "origin", "branch": "origin/feat/refunds",
                              "people": ["asha"], "own": 0, "writers": [], "evidence": "commits", "tip": "abc",
                              "tip_time": 1, "as_of": 1, "agents": ["claude"],
                              "task": {"ticket": "PAY-12", "line": TASK}, "merged": "", "contained_in": [],
                              "builds_on": []})
        rec.put_changes(A, {"a.py": "M", "m.py": "M", "c.py": "M"}, [], [
            {"symbol": "a.py::charge", "kind": "modified", "change": "signature", "contract": "breaking",
             "reasons": CHARGE, "file": "a.py", "lines": [1, 3], "moved_from": "", "language": "python"},
            {"symbol": "m.py::f", "kind": "modified", "change": "body", "contract": "none", "reasons": [],
             "file": "m.py", "lines": [3, 8], "moved_from": "", "language": "python"}])
        rec.put_changes(B, {"m.py": "M", "c.py": "A"}, [], [
            {"symbol": "m.py::f", "kind": "modified", "change": "body", "contract": "none", "reasons": [],
             "file": "m.py", "lines": [4, 9], "moved_from": "", "language": "python"}])
        rec.add_declaration(A, ["a.py"], ["a.py::charge"], MINE, t - 7200 * NS, t + 3600 * NS)
        rec.add_claim(rid, A, "symbol", "m.py::f", "m.py", True, t - 7200 * NS, t + 3600 * NS)
        rec.put_confirmed(B, "PAY-7", "the checkout page", t - 7200 * NS)
        for f, seen in findings(t):
            rec.put_finding(rid, f, seen)
        rec.add_note(KEYS["O3"], B, "edit", "slots/b/edit.json", "a note's text", t - 50 * NS)
        written = rec.notes(finding_key=KEYS["O3"])[0]["id"]
        rec.mark_written([written], t - 49 * NS)
        rec.mark_delivered("slots/b/edit.json", t - 40 * NS)
        rec.add_label(KEYS["O3"], "real", "it broke checkout", t - 30 * NS)
    rec.close()
    return t


def explain(state, ref, **kwargs):
    data = why.collect(state, ref, **kwargs)
    assert data["schema"] == 1 and len(data["findings"]) == 1
    return data["findings"][0], why.render(data)


def text_of(capsys, *args, tty=False, monkeypatch=None):
    """(exit code, stdout, stderr) of orch why; with `tty`, on what says it is a terminal."""
    capsys.readouterr()
    if tty:
        out = piped(encoding="utf-8", tty=True)
        with monkeypatch.context() as patched:
            patched.setattr("sys.stdout", out)
            code = cli.main(["why", *args])
        out.flush()
        return code, out.buffer.getvalue().decode("utf-8"), capsys.readouterr().err
    code = cli.main(["why", *args])
    got = capsys.readouterr()
    return code, got.out, got.err


def sections(text):
    """The seven headings of a full explanation, in the order the text has them."""
    names = ("What was found", "The change", "The sessions", "Where they meet", "What happened since",
             "What would settle it", "How to label it")
    return [line for line in text.splitlines() if line in names]


# ------------------------------------------------------------------------------- the rules
def test_every_rule_the_rules_can_give_has_its_text():
    given = set()
    for path in (RULES_PY, RULES_PY.with_name("stacks.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        given |= {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                  and re.fullmatch(r"[OWS]\d+", n.value)}
        given |= {n.values[0].value.split("|", 1)[0] for n in ast.walk(tree) if isinstance(n, ast.JoinedStr)
                  and n.values and isinstance(n.values[0], ast.Constant)
                  and re.match(r"[OWS]\d+\|", n.values[0].value)}
    assert given == {"O1", "O2", "O3", "O4", "O5", "O6", "O7", "W1", "S1", "S2"}
    assert set(why.RULES) == given == set(stats.RULES)
    for rule, (name, means) in why.RULES.items():
        assert name and means and not means.endswith("."), rule


SITES = {
    "O1": ["c.py"],
    "O2": ["m.py:3  f, as feat-a has it", "m.py:4  f, as feat-b has it"],
    "O3": ["c.py:5  in use, in the copy of feat-b", "c.py:9  in use, in the copy of feat-b"],
    "O4": ["c.py:12  in undo, in the copy of feat-b"],
    "O5": ["app.py:7  the route, handled by create, in the copy of feat-a",
           "app.py:9  the route, handled by create, in the copy of feat-b"],
    "O6": ["b.py:5  in pay, as the base commit has it"],
    "O7": ["f in m.py"],
    "W1": ["/w/wt-shared"],
}
SETTLE = {
    "O1": "Nothing for this alone",
    "O2": "Agree on one version of f in m.py before either is merged.",
    "O3": "Update these calls in c.py (passing it by position works with both forms). Or merge feat-a first:",
    "O4": "Update these uses in c.py. Or merge feat-a first:",
    "O5": "Agree on the route's method and path before either is merged.",
    "O6": "Update these callers, or say why they need no change.",
    "O7": "Agree on who changes f in m.py before either goes on.",
    "W1": "Give one of the two a worktree of its own (git worktree add <folder> -b <branch>).",
}
STRENGTH = {"O1": "weak: two sessions changing one file may never meet in it", "O2": "medium: both changed it",
            "O3": "strong: each use comes from the engine's resolved calls", "O4": "strong: each use comes from",
            "O5": "strong: only a route the engine is sure of counts", "O6": "strong: the callers come from",
            "O7": "medium: it compares what each session said it will change", "W1": "medium: in one folder"}


@pytest.mark.parametrize("rule", sorted(KEYS))
def test_each_rule_is_explained_in_seven_parts(state, rule):
    fill(state)
    e, text = explain(state, KEYS[rule], with_lines=True)
    assert (e["rule"], e["rule_name"], e["rule_means"]) == (rule,) + why.RULES[rule]
    assert e["strength_why"][0].startswith(STRENGTH[rule]) and not e["latent"]
    assert sections(text) == ["What was found", "The change", "The sessions", "Where they meet",
                              "What happened since", "What would settle it", "How to label it"]
    meet = text.split("Where they meet\n", 1)[1].split("What happened since", 1)[0]
    assert [line.strip() for line in meet.splitlines()] == SITES[rule]
    assert e["settle"].startswith(SETTLE[rule]) and e["settle"] in text
    assert e["label_with"] == f'orch label {e["number"]} real|harmless|false [--why "..."]'
    assert e["label_with"] in text
    names = [s["name"] for s in e["sessions"]]
    assert names == (["feat-a"] if rule == "O6" else ["feat-a", "feat-b"])
    assert e["history"][0]["event"] == "finding_opened" and e["state"] == "open"
    assert "a note's text" not in text and "a note's text" not in json.dumps(e)      # never a note's text


def test_once_the_branch_that_made_the_change_is_merged_it_says_so_not_merge_it_first(state):
    t = fill(state)
    o3, _ = explain(state, KEYS["O3"])
    assert o3["settle"].endswith("Or merge feat-a first: feat-b uses charge in a.py, which feat-a changed.")
    rec = Record(state.record)
    with rec.transaction():                        # as the coordinator logs a squash merge of feat-a
        rec.db.execute("INSERT INTO changes (ts, kind, session_id, finding_key, ref) VALUES (?, ?, ?, ?, NULL)",
                       (t, "branch_merged", A, json.dumps({"branch": "feat-a", "commit": "f" * 40, "how": "squash",
                                                          "into": "main"})))
    rec.close()
    o3, text = explain(state, KEYS["O3"])
    assert o3["settle"] == ("Update these calls in c.py (passing it by position works with both forms). feat-a is "
                            "merged already: feat-b needs this before it merges.")
    assert "merge feat-a first" not in text


def test_the_change_says_the_kind_the_contract_and_the_reasons(state):
    fill(state)
    e, text = explain(state, KEYS["O3"])
    c = e["change"]
    assert (c["symbol"], c["file"], c["kind"], c["contract"], c["reasons"]) == (
        "a.py::charge", "a.py", "modified", "breaking", CHARGE)
    assert "charge in a.py: modified, its contract breaking (parameter amount renamed to total)." in text
    assert "judged by how each call passes its arguments" in text
    removed, _ = explain(state, KEYS["O4"])
    assert removed["change"]["kind"] == "removed" and removed["settle"].startswith("Update these uses")
    route, text = explain(state, KEYS["O5"])
    assert route["change"]["route"] == "POST /refunds"
    assert [(b["kind"], b["to"]) for b in route["change"]["by"]] == [("added", ""), ("changed", "PUT /refunds")]
    assert "feat-b: changed to PUT /refunds" in text


def test_a_moved_function_says_where_it_moved(state):
    t = fill(state)
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(REPO)
        rec.put_finding(rid, Finding(f"O4|a.py::charge|{A}|{B}|e.py", "O4", "strong", (A, B), changer=A, receiver=B,
                                     symbol="a.py::charge", file="e.py",
                                     detail={"symbol": "a.py::charge", "kind": "moved", "moved_to": "pay.py::charge",
                                             "latent": False, "reasons": [],
                                             "uses": [{"symbol": "e.py::go", "lines": [4]}]}), t)
    rec.close()
    e, text = explain(state, f"O4|a.py::charge|{A}|{B}|e.py")
    assert e["change"]["moved_to"] == "pay.py::charge" and "It moved to charge in pay.py." in text


def test_a_typescript_finding_says_it_is_a_heuristic(state):
    fill(state)
    e, text = explain(state, TS)
    assert e["heuristic"] and e["strength"] == "medium"
    assert e["strength_why"][0].startswith("medium, never strong, for TypeScript")
    assert "calls are not resolved (a heuristic)" in text
    assert e["where"] == [{"what": "import", "file": "web/cart.ts", "line": 3, "in": "", "session": B}]
    assert "web/cart.ts:3  imports it, in the copy of feat-b" in text


def test_a_latent_finding_says_why_it_is_latent_and_what_settles_it(state):
    fill(state)
    e, text = explain(state, LATENT)
    assert e["latent"] and len(e["strength_why"]) == 2
    assert e["strength_why"][1].startswith("latent: feat-b is not changing d.py, which uses it")
    assert e["settle"].startswith("Nothing until feat-b edits d.py: it is told before its first edit there")
    assert text.splitlines()[0].endswith("open, latent: a.py::charge -> d.py")


# ------------------------------------------------------------------------------- the sessions
def test_the_sessions_say_their_agent_branch_kind_and_what_they_declared(state):
    fill(state)
    e, text = explain(state, KEYS["O7"])
    a, b = e["sessions"]
    assert (a["agent"], a["branch"], a["name"], a["kind"], a["live"], a["worktree"]) == (
        "claude", "feat-a", "feat-a", "here", True, "/w/wt-a")
    assert [(d["paths"], d["symbols"]) for d in a["declared"]] == [(["a.py"], ["a.py::charge"])]
    assert [(c["kind"], c["target"], c["hard"], c["informs"]) for c in a["claimed"]] == [
        ("symbol", "m.py::f", True, False)]
    assert "  feat-a, a Claude Code session here, live" in text and "  feat-b, a Codex session here, live" in text
    assert "    claimed f in m.py, hard until" in text
    assert b["ticket"] == "PAY-7" and "task" not in b and "task" not in a["declared"][0]
    assert "the checkout page" not in text and MINE not in text                       # without lines: no words


def test_a_teammates_task_line_is_in_the_text_and_in_json_only_with_lines(state, capsys, monkeypatch):
    fill(state)
    code, out, _ = text_of(capsys, TEAM_KEY, tty=True, monkeypatch=monkeypatch)
    assert code == 0
    assert "  is affected: asha's feat/refunds, a teammate's branch (their agent: Claude Code), live" in out
    assert "    ticket PAY-12" in out and f'    task: "{TASK}"' in out
    assert f'task: "{MINE}"' in out                                    # A's own declaration, on a terminal
    code, out, _ = text_of(capsys, TEAM_KEY)                           # piped: no task line
    assert code == 0 and TASK not in out and "PAY-12" in out and MINE not in out
    code, out, _ = text_of(capsys, TEAM_KEY, "--json")
    team = json.loads(out)["findings"][0]["sessions"][1]
    assert code == 0 and TASK not in out and MINE not in out and "task" not in team
    assert (team["kind"], team["name"], team["ticket"], team["agents"]) == (
        "team", "asha's feat/refunds", "PAY-12", ["claude"])
    code, out, _ = text_of(capsys, TEAM_KEY, "--json", "--with-lines")
    data = json.loads(out)["findings"][0]
    assert code == 0 and data["sessions"][1]["task"] == TASK and data["sessions"][0]["declared"][0]["task"] == MINE


# ------------------------------------------------------------------------------- what happened since
def test_the_history_says_each_note_written_taken_the_label_and_the_together_check(state, capsys, monkeypatch):
    fill(state)
    together.save_result(state, {"repo": REPO, "findings": [KEYS["O3"]], "sessions": [A, B], "command": "pytest -q",
                                 "timeout": 600, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                 "result": "fails together", "conflicts": [], "alone": {}, "together": {},
                                 "first_failing_line": "FAILED test_pay.py::test_total - secret output",
                                 "error": ""})
    e, text = explain(state, KEYS["O3"])
    assert [h["event"] for h in e["history"]] == ["finding_opened", "note_written", "note_delivered", "labelled",
                                                  "together_checked"]
    assert e["history"][1]["session"] == B and e["history"][1]["note_kind"] == "edit"
    assert e["history"][4]["result"] == "fails together" and "why" not in e["history"][3]
    assert all(h["time"].endswith("Z") for h in e["history"])
    for said in ("first seen", "note written for feat-b, before its next edit of c.py",
                 "delivered: feat-b took the note", "labelled real",
                 "together check of feat-a and feat-b: each passes alone; together it fails", "still holds"):
        assert said in text, said
    assert "pytest" not in text + json.dumps(e) and "secret output" not in text + json.dumps(e)
    code, out, _ = text_of(capsys, KEYS["O3"], tty=True, monkeypatch=monkeypatch)
    assert code == 0 and 'labelled real: "it broke checkout"' in out          # the reason only for a person
    code, out, _ = text_of(capsys, KEYS["O3"], "--json")
    assert code == 0 and "it broke checkout" not in out


def test_a_withdrawn_note_is_in_the_history(state):
    t = fill(state)
    rec = Record(state.record)
    with rec.transaction():
        rec.add_note(KEYS["O4"], B, "next", "slots/b/next.json", "x", t - 20 * NS)
        note = rec.notes(finding_key=KEYS["O4"])[0]["id"]
        rec.mark_written([note], t - 19 * NS)
        rec.set_note_state(note, "withdrawn", t - 10 * NS)
    rec.close()
    e, text = explain(state, KEYS["O4"])
    assert [(h["event"], h.get("session")) for h in e["history"]] == [
        ("finding_opened", None), ("note_written", B), ("note_withdrawn", B)]
    assert "note written for feat-b, with its next step" in text
    assert "note for feat-b withdrawn before it was taken" in text
    assert "; 1 note written, 1 withdrawn." in why.render({"asked": None, "findings": [e]})


def test_a_resolved_finding_says_when_it_stopped_holding(state):
    t = fill(state)
    rec = Record(state.record)
    with rec.transaction():
        rec.resolve_finding(KEYS["O2"], t + NS)
    rec.close()
    e, text = explain(state, KEYS["O2"])
    assert e["state"] == "resolved" and e["resolved"].endswith("Z")
    assert [h["event"] for h in e["history"]] == ["finding_opened", "finding_resolved"]
    assert e["settle"] == "Nothing: it no longer holds."
    assert "resolved: it stopped holding" in text and "  no longer holds" in text and "still holds" not in text
    assert text.splitlines()[0].startswith(f"#{e['number']}  O2 medium, resolved: ")


def test_a_finding_seen_again_after_it_was_resolved(state):
    t = fill(state)
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(REPO)
        rec.resolve_finding(KEYS["O1"], t + NS)
        rec.put_finding(rid, Finding(KEYS["O1"], "O1", "weak", (A, B), file="c.py", detail={"file": "c.py"}),
                        t + 2 * NS)
    rec.close()
    e, text = explain(state, KEYS["O1"])
    assert [(h["event"], h.get("again")) for h in e["history"]] == [
        ("finding_opened", False), ("finding_resolved", None), ("finding_opened", True)]
    assert "seen again" in text and e["state"] == "open"


# ------------------------------------------------------------------------------- which finding
def test_a_number_from_orch_findings_names_it(state, capsys):
    fill(state)
    capsys.readouterr()
    assert cli.main(["findings", "--json"]) == 0
    listed = {f["key"]: f["number"] for f in json.loads(capsys.readouterr().out)["findings"]}
    code, out, _ = text_of(capsys, str(listed[KEYS["O3"]]))
    assert code == 0 and out.startswith(f"#{listed[KEYS['O3']]}  O3 strong, open: a.py::charge -> c.py")


def test_a_number_older_than_24_hours_is_refused_with_the_existing_message(state, capsys):
    fill(state)
    old = feedback.number(state, [KEYS["O3"]], time.time() - 25 * 3600)[KEYS["O3"]]
    code, out, err = text_of(capsys, str(old))
    assert code == 2 and out == ""
    assert err.strip() == (f"orch why: no finding has the number {old} from the last 24 hours: run orch findings, "
                           "then give its number or its key")
    code, _, err = text_of(capsys, "O3|nothing|like|this")
    assert code == 2 and err.strip() == "orch why: no finding has the key O3|nothing|like|this"


def test_with_no_finding_the_newest_open_ones_of_the_repository_here(state, tmp_path, capsys):
    here = tmp_path / "cwd"                                # a folder project: the folder orch runs in
    (here / "sub").mkdir()
    fill(state, repo=str(here))
    t = time.time_ns()
    rec = Record(state.record)
    with rec.transaction():
        rec.resolve_finding(KEYS["W1"], t)
        other = rec.repo_id("/w/other/.git")
        rec.put_finding(other, Finding(f"O1|x.py|{A}|{B}", "O1", "weak", (A, B), file="x.py",
                                       detail={"file": "x.py"}), t)
    rec.close()
    data = why.collect(state, here=str(here / "sub"))
    keys = [e["key"] for e in data["findings"]]
    assert keys == [TEAM_KEY, TS, KEYS["O7"], KEYS["O6"], KEYS["O5"]]     # newest first, at most five
    assert LATENT not in keys and data["repository"]["common_dir"] == str(here)
    code, out, _ = text_of(capsys)
    paragraphs = [p for p in out.strip().split("\n\n")]
    assert code == 0 and len(paragraphs) == 6 and paragraphs[-1].startswith("orch why <number> says all of one")
    first = paragraphs[0]
    assert first.startswith(f"#{data['findings'][0]['number']} O3 strong: a.py::charge -> r.py.")
    assert "feat-a changed it (parameter amount renamed to total), and asha's feat/refunds uses it at r.py:12" in first
    assert f"Label it: orch label {data['findings'][0]['number']} real|harmless|false." in first
    assert TASK not in out
    numbers = feedback.number(state, keys)
    assert [numbers[k] for k in keys] == [e["number"] for e in data["findings"]]   # as orch label takes them


def test_with_no_finding_in_a_git_repository(state, repo, capsys, monkeypatch):
    from orchestraty import gitio
    fill(state, repo=gitio.worktree_info(str(repo))["common_dir"])
    monkeypatch.chdir(repo)
    code, out, _ = text_of(capsys, "--json")
    data = json.loads(out)
    assert code == 0 and data["repository"]["name"] == "repo" and len(data["findings"]) == 5


def test_with_no_finding_and_nothing_open(state, tmp_path, capsys):
    fill(state, repo="/w/elsewhere/.git")
    rec = Record(state.record)
    with rec.transaction():
        rec.repo_id(str(tmp_path / "cwd"))
    rec.close()
    code, out, _ = text_of(capsys)
    assert code == 0 and out.startswith("No open findings in cwd.")


def test_outside_any_repository_or_project_it_says_so(state, tmp_path, capsys, monkeypatch):
    fill(state)
    (tmp_path / "nowhere").mkdir()
    monkeypatch.chdir(tmp_path / "nowhere")
    code, out, err = text_of(capsys)
    assert code == 2 and out == "" and "is in no repository or folder project the record has" in err


# ------------------------------------------------------------------------------- read-only, json, docs
def dump(path):
    db = sqlite3.connect(path)
    try:
        return list(db.iterdump())
    finally:
        db.close()


def test_it_never_writes_to_the_record(state, tmp_path, capsys, monkeypatch):
    fill(state, repo=str(tmp_path / "cwd"))
    before = dump(state.record)
    for args in ([], ["--json"], [KEYS["O3"]], [KEYS["O3"], "--json", "--with-lines"], [LATENT], ["1"]):
        code, _, _ = text_of(capsys, *args)
        assert code == 0, args
    text_of(capsys, KEYS["O5"], tty=True, monkeypatch=monkeypatch)
    assert dump(state.record) == before


def test_json_gives_the_same_facts_with_a_schema_and_utc_times(state, capsys):
    fill(state)
    code, out, _ = text_of(capsys, KEYS["O3"], "--json")
    data = json.loads(out)
    assert code == 0 and data["schema"] == why.WHY_SCHEMA == 1 and data["as_of"].endswith("Z")
    e = data["findings"][0]
    assert e["first_seen"].endswith("Z") and e["last_seen"].endswith("Z") and e["resolved"] is None
    assert e["where"] == [{"what": "use", "file": "c.py", "line": 5, "in": "use", "session": B},
                          {"what": "use", "file": "c.py", "line": 9, "in": "use", "session": B}]
    assert data["repository"] == {"name": "repo", "common_dir": os.path.normpath(REPO)}   # as the record keeps it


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


def test_docs_name_every_field_json_gives(state, capsys):
    fill(state)
    together.save_result(state, {"repo": REPO, "findings": [KEYS["O1"]], "sessions": [A, B], "at":
                                 time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "result": "conflict",
                                 "conflicts": ["c.py"]})
    page = documented("why.md")
    seen = {"Top level": set(), "A finding": set(), "The change": set(), "What each session did": set(),
            "A session": set(), "What a session declared": set(), "What a session claimed": set(),
            "Where they meet": set(), "What happened since": set()}
    for key in list(KEYS.values()) + [TS, LATENT, TEAM_KEY]:
        code, out, _ = text_of(capsys, key, "--json", "--with-lines")
        data = json.loads(out)
        seen["Top level"] |= set(data)
        for e in data["findings"]:
            seen["A finding"] |= set(e)
            seen["The change"] |= set(e["change"])
            for b in e["change"]["by"]:
                seen["What each session did"] |= set(b)
            for s in e["sessions"]:
                seen["A session"] |= set(s)
                for d in s["declared"]:
                    seen["What a session declared"] |= set(d)
                for c in s["claimed"]:
                    seen["What a session claimed"] |= set(c)
            for w in e["where"]:
                seen["Where they meet"] |= set(w)
            for h in e["history"]:
                seen["What happened since"] |= set(h)
    for heading, fields in seen.items():
        assert fields <= set(page.get(heading, [])), (heading, sorted(fields - set(page.get(heading, []))))
        assert set(page.get(heading, [])) <= fields, (heading, sorted(set(page.get(heading, [])) - fields))


# ------------------------------------------------------------------------------- the budget
def big_record(state, here):
    """15,000 findings and 100,000 changes, made with the record's own API."""
    t0 = 1_798_000_000 * NS
    sessions = [f"S{i:03d}-{'x' * 8}" for i in range(100)]
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(str(here))
        for i, sid in enumerate(sessions):
            session(rec, rid, sid, "claude", f"feat-{i}", t0, f"{here}/wt{i}")
        keys = []
        for n in range(15_000):
            a, b = sessions[n % 100], sessions[(n * 7 + 1) % 100]
            b = sessions[(n + 1) % 100] if a == b else b
            f = Finding(f"O3|m{n % 300}.py::f{n}|{a}|{b}|u{n % 50}.py", "O3", "strong", (a, b), changer=a,
                        receiver=b, symbol=f"m{n % 300}.py::f{n}", file=f"u{n % 50}.py",
                        detail={"symbol": f"m{n % 300}.py::f{n}", "kind": "modified", "moved_to": "",
                                "uses": [{"symbol": f"u{n % 50}.py::g{n}", "lines": [3, 8]}], "latent": n % 4 == 0,
                                "reasons": ["parameter x renamed to y"]})
            rec.put_finding(rid, f, t0 + n * NS)
            keys.append(f.key)
            rec.add_note(f.key, b, "edit", f"slots/{b}/edit-{n % 20}.json", "t", t0 + n * NS)
        rec.mark_written([n["id"] for n in rec.notes()], t0 + 20_000 * NS)
        for slot in rec.slots_with(["written"])[:1500]:
            rec.mark_delivered(slot, t0 + 21_000 * NS)
        n = 0
        while rec.last_change() < 100_000:                 # resolved, then seen again
            key, ts = keys[(n * 13) % 15_000], t0 + (30_000 + n) * NS
            rec.resolve_finding(key, ts)
            row = rec.finding(key)
            rec.put_finding(rid, Finding(key, row["rule"], row["strength"], tuple(row["sessions"]),
                                         changer=row["changer"], receiver=row["receiver"], symbol=row["symbol"],
                                         file=row["file"], detail=row["detail"]), ts + 1)
            n += 1
        assert rec.db.execute("SELECT COUNT(*) FROM findings").fetchone()[0] == 15_000
        assert rec.db.execute("SELECT COUNT(*) FROM changes").fetchone()[0] >= 100_000
    rec.close()
    return keys


def test_orch_why_answers_within_its_budget_on_a_large_record(state, tmp_path, capsys):
    keys = big_record(state, tmp_path / "cwd")            # the folder orch runs in

    def measure(args):
        def once():
            capsys.readouterr()
            started = time.perf_counter()
            assert cli.main(["why", *args]) == 0
            took = (time.perf_counter() - started) * 1000
            assert capsys.readouterr().out
            return took
        once()
        times = [once() for _ in range(3)]
        return max(times), 300.0, " ".join(f"{x:.1f}" for x in times) + " ms"
    within_budget(lambda: measure([keys[1]]))
    within_budget(lambda: measure([]))
    within_budget(lambda: measure(["--json"]))
