"""orch why, trail, blame, review, merge-plan, brief and digest end to end: the story of
tests/know_story.py (two local agents and a teammate's branch, through edits, a breaking contract
change, notes, commits, a stacked branch and a squash merge), then each command must agree with the
record and with the others: the same sessions, commits, findings, notes, merge and order."""
import json
import time

import pytest

from know_story import common, story, team  # noqa: F401  (fixtures)
from orchestraty import cli, stats
from orchestraty.coordinator.record import Record
from orchestraty.know import blame, brief, digest, measures, merges, mergeplan, review, trail, why
from team_harness import run_git

pytestmark = pytest.mark.heavy        # two machines, git and the coordinator: the full run's

NS = 1_000_000_000


@pytest.fixture
def told(team, monkeypatch):  # noqa: F811
    """The story played, orch pointed at alice's state folder, and the record as it ends. orch runs
    on the story's clock, which alice's coordinator keeps its times by."""
    monkeypatch.setenv("ORCH_HOME", team.alice.state.root)

    def run(argv):
        with monkeypatch.context() as m:
            m.setattr(time, "time", lambda: team.clock() / NS)
            assert cli.main(argv) == 0
    s = story(team, run=run)
    s.team, s.alice, s.bob = team, team.alice, team.bob
    s.run = run
    rec = Record(team.alice.state.record, readonly=True)
    try:
        s.rid = rec.known_repo(common(team.alice))
        s.sessions = {x["id"]: dict(x) for x in rec.sessions(repo_id=s.rid)}
        s.findings = {f["key"]: f for f in rec.findings(s.rid, states=None)}
        s.notes = [dict(n) for n in rec.notes()]
        s.commits = [dict(r) for r in rec.db.execute("SELECT * FROM session_commits ORDER BY commit_time, commit_id")]
        s.labels = [dict(r) for r in rec.db.execute("SELECT * FROM labels ORDER BY ts")]
        s.merged = merges.recorded(rec)
    finally:
        rec.close()
    return s


def delivered(s, sid=None):
    return [n for n in s.notes if n["state"] == "delivered" and (sid is None or n["session_id"] == sid)]


def opened(s):
    return {k for k, f in s.findings.items() if f["state"] == "open" and not f["detail"].get("latent")}


def made(s, sid):
    """The session's commits, as the record has them (sorted: two can share a commit second)."""
    return sorted(c["commit_id"] for c in s.commits if c["session_id"] == sid)


def cli_json(capsys, *argv):
    capsys.readouterr()
    assert cli.main([*argv, "--json"]) == 0
    return json.loads(capsys.readouterr().out)


# ------------------------------------------------------------------------------- the story itself
def test_the_story_leaves_in_the_record_what_it_did(told):
    s = told
    assert {x["id"]: (x["agent"], x["branch"]) for x in s.sessions.values()} == {
        "A1": ("claude", "feat/pay"), "A2": ("codex", "feat/cart"), s.teammate: ("team", "origin/feat/refunds-ui")}
    assert {k.split("|")[0] for k in s.findings} == {"O3", "O6", "S1", "S2"}
    assert {k: s.findings[k]["state"] for k in s.findings if k[:2] in ("S1", "S2")} == {
        "S1|pkg/billing.py::charge|A1|A2": "resolved", "S2|A1|A2": "resolved"}          # the stack is over
    assert opened(s) == {f"O3|pkg/billing.py::charge|A1|{s.teammate}|pkg/refunds.py", "O6|pkg/billing.py::charge|A1"}
    assert {(n["session_id"], n["finding_key"].split("|")[0]) for n in delivered(s)} == {
        ("A1", "O3"), ("A1", "O6"), ("A2", "S1")}
    assert not [n for n in s.notes if n["state"] in ("pending", "written")]            # nothing false waits
    assert made(s, "A1") == sorted([s.one, s.three]) and made(s, "A2") == [s.two]
    (how, into) = (s.merged[("A1", "feat/pay")][merges.MERGED][1]["how"],
                   s.merged[("A1", "feat/pay")][merges.MERGED][1]["into"])
    assert (how, into) == ("squash", "origin/main")
    assert [(lab["finding_key"], lab["verdict"]) for lab in s.labels] == [
        (f"O3|pkg/billing.py::charge|A1|{s.teammate}|pkg/refunds.py", "real")]


# ------------------------------------------------------------------------------- what happened
def test_why_trail_and_digest_tell_the_findings_notes_commits_and_merge_the_record_has(told, capsys, monkeypatch):
    s = told
    clone = str(s.alice.clone)
    monkeypatch.chdir(clone)                                   # orch why with no finding: the repository here
    shown = cli_json(capsys, "why")
    assert {f["key"] for f in shown["findings"]} == opened(s)                         # the open ones, latent aside
    for f in shown["findings"]:
        row = s.findings[f["key"]]
        assert (f["rule"], f["strength"], f["state"]) == (row["rule"], row["strength"], row["state"])
        assert {x["id"] for x in f["sessions"]} == set(row["sessions"])
        assert sum(1 for h in f["history"] if h["event"] == "note_delivered") == len(
            [n for n in delivered(s) if n["finding_key"] == f["key"]])
    numbers = {f["key"]: f["number"] for f in shown["findings"]}
    s1 = why.collect(s.alice.state, "S1|pkg/billing.py::charge|A1|A2")["findings"][0]
    assert (s1["state"], s1["settle"]) == ("resolved", "Nothing: it no longer holds.")

    walked = cli_json(capsys, "trail", "--repo", clone)
    (repo,) = walked["repositories"]
    by = {x["session"]: x for x in repo["sessions"]}
    assert set(by) == set(s.sessions)
    for sid, x in by.items():
        assert sorted(c["commit"] for c in x["commits"]) == made(s, sid)
        assert sorted(n["finding"]["key"] for n in x["notes"]) == sorted(n["finding_key"] for n in delivered(s, sid))
        assert {f["key"] for f in x["findings"]} == {k for k, f in s.findings.items() if sid in f["sessions"]}
    (pay,) = by["A1"]["branches"]
    merged_ts, merged_detail = s.merged[("A1", "feat/pay")][merges.MERGED]
    assert (pay["merged"]["how"], pay["merged"]["commit"]) == (merged_detail["how"], merged_detail["commit"])

    day = cli_json(capsys, "digest", "--repo", clone)
    (rd,) = day["repositories"]
    sec = rd["sections"]
    assert {x["session"] for x in sec["sessions"]["items"]} == set(by)
    assert {x["session"]: sorted(c["commit"] for c in x["commits"]) for x in sec["commits"]["items"]} == {
        sid: made(s, sid) for sid in ("A1", "A2")}
    assert [(x["session"], x["how"], x["commit"]) for x in sec["merged"]["items"]] == [
        ("A1", "squash", merged_detail["commit"])]
    assert {x["key"] for x in sec["overlaps"]["items"]} == set(s.findings)
    assert sorted((x["note"], x["session"], x["finding"]["key"]) for x in sec["notes"]["items"]) == sorted(
        (n["id"], n["session_id"], n["finding_key"]) for n in delivered(s))
    assert sec["notes"]["delivered"] == len(delivered(s)) and sec["notes"]["acted_on"] == sum(
        1 for x in repo["sessions"] for n in x["notes"] if n["acted_on"])
    assert {x["key"]: x["number"] for x in sec["risks"]["items"]} == numbers          # the same numbers as why's
    assert [(x["key"], x["verdict"]) for x in sec["labels"]["items"]] == [
        (lab["finding_key"], lab["verdict"]) for lab in s.labels]


# ------------------------------------------------------------------------------- what is open
def test_review_merge_plan_brief_and_digest_order_the_same_open_branches(told, capsys):
    s = told
    clone = str(s.alice.clone)
    ranked = cli_json(capsys, "review", "--repo", clone)
    planned = cli_json(capsys, "merge-plan", "--repo", clone)
    keys = {"local:feat/cart", s.teammate}                     # feat/pay is merged: open no more
    assert {b["key"] for b in ranked["branches"]} == keys
    in_plan = {b["key"]: b for st in planned["steps"] for b in st["branches"]}
    assert set(in_plan) == keys and planned["branches"] == 2
    for b in ranked["branches"]:
        assert (b["tip"], b["base"], b["sessions"]) == (in_plan[b["key"]]["tip"], in_plan[b["key"]]["base"],
                                                        in_plan[b["key"]]["sessions"])
    order = [[b["key"] for b in st["branches"]] for st in planned["steps"]]

    briefed = cli_json(capsys, "brief", "feat/cart", "--repo", clone)
    where = next(i for i, step in enumerate(order, 1) if "local:feat/cart" in step)
    assert briefed["plan"]["step"] == where and briefed["plan"]["steps"] == len(order)
    assert [x["key"] for x in briefed["plan"]["after"]] == [k for step in order[:where - 1] for k in step]
    tied = {c["commit"]: e["session"] for e in briefed["made_by"] for c in e["commits"]}
    assert tied == {s.one: "A1", s.two: "A2"}                  # feat/cart holds A1's first commit and A2's
    assert briefed["unmatched"] == [] and briefed["open"] == [] and briefed["overlaps"] == []

    day = cli_json(capsys, "digest", "--repo", clone)
    plan = day["repositories"][0]["sections"]["merge_plan"]
    assert [(x["step"], x["key"]) for x in plan["items"]] == [(i, k) for i, step in enumerate(order, 1) for k in step]


def test_blame_names_the_session_the_record_has_for_each_commit_a_squash_and_a_teammates_too(told):
    s = told
    alice = s.alice
    on_main = blame.collect(alice.state, str(alice.clone / "pkg" / "billing.py"), here=str(alice.clone))
    (c,) = on_main["commits"]
    assert c["commit"] == s.squash
    assert [(x["session"], x["how"]) for x in c["sessions"]] == [("A1", "squashed")]       # its whole range, squashed
    cart = blame.collect(alice.state, str(alice.worktrees["A2"] / "pkg" / "cart.py"), here=str(alice.worktrees["A2"]))
    assert [(x["commit"], [y["session"] for y in x["sessions"]]) for x in cart["commits"]] == [(s.two, ["A2"])]
    run_git(alice.clone, "fetch", "-q", "origin")
    look = alice.folder / "bob-view"
    run_git(alice.clone, "worktree", "add", "-q", "--detach", str(look), "origin/feat/refunds-ui")
    theirs = blame.collect(alice.state, str(look / "pkg" / "refunds.py") + ":7-8", here=str(look))
    (b,) = theirs["commits"]
    (who,) = b["sessions"]
    assert (b["commit"], who["session"], who["tied"], who["name"]) == (s.b1, s.teammate, "record",
                                                                       "bob's feat/refunds-ui")


# ------------------------------------------------------------------------------- what is measured
def test_orch_stats_counts_the_merge_in_the_order_shown_and_the_answers(told, capsys, monkeypatch):
    s = told
    clone = str(s.alice.clone)
    monkeypatch.chdir(clone)
    for argv in (["why"], ["trail", "--repo", clone], ["why", "--json"]):
        s.run(argv)
    capsys.readouterr()
    k = stats.collect(s.alice.state)["weeks"][0]["know"]
    assert (k["merged"], k["ordered"], k["in_order"]) == (1, 1, 1)                # merge-plan put feat/pay first
    assert k["runs"] == {"why": 2, "trail": 1} and k["labels"] == {"given": 1, "false": 0}
    (order,) = measures.read(s.alice.state)["orders"]
    assert order["by"] == "merge-plan" and order["order"][0] == ["local:feat/pay"]
    ready_ts = s.merged[("A1", "feat/pay")][merges.READY][0]
    merged_ts = s.merged[("A1", "feat/pay")][merges.MERGED][0]
    assert k["ready_to_merged_s"]["median"] == round((merged_ts - ready_ts) / NS)
