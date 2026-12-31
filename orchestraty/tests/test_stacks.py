"""Stacked work: a session whose base is on another open branch hears when that branch moves on and
changes a contract its changes use (S1), the parent shows that a branch builds on it (S2), and a
change both copies share gives no note."""
import pytest

from helpers import spool_event
from test_cloud import agent, origin  # noqa: F401  (fixtures)
from orchestraty import cli, config, stats, status
from orchestraty.coordinator import main as cmain
from orchestraty.delivery import notes as templates
from orchestraty.know import why
from orchestraty.paths import State

DEFAULTED = "def charge(amount, currency='EUR'):\n    return amount\n"
REVIEWED = "def charge(amount, currency='USD'):\n    return amount\n"          # a default changed: to review
USES = "from a import charge\n\n\ndef use():\n    return charge(2)\n"


@pytest.fixture
def state(state_root):
    return State(str(state_root))


def commit(git, top, files, message="work"):
    for rel, text in files.items():
        (top / rel).write_text(text, encoding="utf-8")
    git(top, "add", "-A")
    git(top, "commit", "-q", "-m", message)
    return git(top, "rev-parse", "HEAD")


def settle(c, rounds=3):
    for _ in range(rounds):
        c.step()
        c.livemap.indexes.wait(120)
        c._last_scan = None
    c.step()


def edit(state, c, sid, top, rel, text):
    (top / rel).write_text(text, encoding="utf-8")
    spool_event(state.root, sid, "PostToolUse", top, tool_name="Edit", file_path=str(top / rel))
    settle(c)


@pytest.fixture
def stack(state, repo, git, tmp_path):
    """A watched repository whose main has charge(amount, currency='EUR'); A, a session on feat-a with
    one commit of its own; B, a session started from feat-a's commit on feat-b, whose c.py calls
    charge; and a coordinator that has seen both."""
    commit(git, repo, {"a.py": DEFAULTED})
    config.watch(state, str(repo / ".git"))
    wa, wb = tmp_path / "wt-a", tmp_path / "wt-b"
    git(repo, "worktree", "add", "-q", "-b", "feat-a", str(wa))
    spool_event(state.root, "A", "SessionStart", wa)
    c = cmain.Coordinator(state)
    settle(c)                                                           # A starts on main's commit
    first = commit(git, wa, {"x.py": "X = 1\n"}, "feat-a's own work")
    git(repo, "worktree", "add", "-q", "-b", "feat-b", str(wb), "feat-a")
    spool_event(state.root, "B", "SessionStart", wb)
    settle(c)
    assert c.sessions["B"]["base_commit"] == first != c.sessions["A"]["base_commit"]
    edit(state, c, "B", wb, "c.py", USES)
    yield c, wa, wb
    c.close()


def found(c, rule=None, states=("open",)):
    return {f["key"]: f for f in c.record.findings(states=states) if rule is None or f["rule"] == rule}


def notes(c, sid="B", rule="S1"):
    return [n for n in c.record.notes(session_id=sid) if n["finding_key"].startswith(rule + "|")]


def test_a_parent_changing_a_contract_the_child_uses_tells_the_child_once(state, git, stack):
    c, wa, wb = stack
    assert set(found(c)) == {"S2|A|B"}                                 # B builds on feat-a: status only
    changed = commit(git, wa, {"a.py": REVIEWED}, "a new default")
    edit(state, c, "A", wa, "a.py", REVIEWED)
    s1 = found(c, "S1")["S1|a.py::charge|A|B"]
    assert (s1["strength"], s1["changer"], s1["receiver"], s1["file"]) == ("medium", "A", "B", "a.py")
    d = s1["detail"]
    assert (d["commits"], d["contract"], d["reasons"], d["changes_it"]) == ([changed], "review",
                                                                           ["default of currency changed"], False)
    assert d["uses"] == [{"symbol": "c.py::use", "lines": [5]}]
    [note] = notes(c)
    assert (note["kind"], note["session_id"]) == ("next", "B")
    assert note["text"].startswith(
        "Orchestraty: This session builds on the work of another Claude Code session (worktree wt-a, branch feat-a), "
        f"and that branch has moved on: in 1 commit your copy does not have ({changed[:12]}), it changed the contract "
        "of charge in a.py: default of currency changed. Your changes use it: use in c.py (line 5). Update from that "
        "branch before you go on (merge it into yours, or rebase onto it), then check these uses against the new "
        "form.")
    assert notes(c, "A") == [] and notes(c, "A", "S2") == [] and notes(c, "B", "S2") == []   # weak: no note
    c._dirty_repos.add(c.sessions["A"]["repo_id"])
    settle(c)
    assert len(notes(c)) == 1                                          # once


def test_a_parent_committing_the_change_it_made_tells_the_child_at_the_next_pass(state, git, stack):
    """As agents work: the parent changes the contract in its copy, and commits it later. The commit
    changes no file and comes with no other event, and the child still hears at the next pass."""
    c, wa, wb = stack
    edit(state, c, "A", wa, "a.py", REVIEWED)                          # in A's copy only, not committed
    assert set(found(c)) == {"S2|A|B"} and notes(c) == []
    git(wa, "commit", "-q", "-am", "a new default")
    c.step()
    assert "S1|a.py::charge|A|B" in found(c, "S1")
    [note] = notes(c)
    assert (note["kind"], note["session_id"]) == ("next", "B")


def test_unrelated_parent_commits_tell_nothing(state, git, stack):
    c, wa, wb = stack
    commit(git, wa, {"y.py": "def other():\n    return 1\n"}, "unrelated")
    edit(state, c, "A", wa, "y.py", "def other():\n    return 1\n")
    assert set(found(c)) == {"S2|A|B"} and notes(c) == []


def test_the_child_updated_from_its_parent_resolves_it_and_hears_nothing_false(state, git, stack):
    c, wa, wb = stack
    commit(git, wa, {"a.py": REVIEWED}, "a new default")
    edit(state, c, "A", wa, "a.py", REVIEWED)
    assert "S1|a.py::charge|A|B" in found(c)
    git(wb, "merge", "-q", "--no-edit", "feat-a")                       # B takes its parent's work in
    spool_event(state.root, "B", "PostToolUse", wb, tool_name="Edit", file_path=str(wb / "c.py"))
    settle(c)
    assert "S1|a.py::charge|A|B" in found(c, "S1", states=("resolved",))
    assert set(found(c)) == {"S2|A|B"}                                 # and no O2 about the change both now have
    assert "a.py" in c.livemap.views["B"].files                         # B's copy shows the merged change as its own


def test_a_breaking_change_the_child_already_has_is_no_finding(state, repo, git, tmp_path):
    """The existing rules gave a stacked child a false note: its parent's change, made before the child
    started, read as one its copy does not show (here, charge made async, which every call runs into)."""
    config.watch(state, str(repo / ".git"))
    wa, wb = tmp_path / "wt-a", tmp_path / "wt-b"
    git(repo, "worktree", "add", "-q", "-b", "feat-a", str(wa))
    spool_event(state.root, "A", "SessionStart", wa)
    c = cmain.Coordinator(state)
    try:
        settle(c)
        commit(git, wa, {"a.py": "async def charge(amount, currency):\n    return amount\n",
                         "b.py": "from a import charge\n\n\nasync def pay():\n    return await charge(1, 'EUR')\n"})
        spool_event(state.root, "A", "PostToolUse", wa, tool_name="Edit", file_path=str(wa / "a.py"))
        git(repo, "worktree", "add", "-q", "-b", "feat-b", str(wb), "feat-a")
        spool_event(state.root, "B", "SessionStart", wb)
        settle(c)
        edit(state, c, "B", wb, "c.py", "from a import charge\n\n\nasync def use():\n    return await charge(2, 'USD')\n")
        assert set(found(c)) == {"S2|A|B"}                             # no O3: B's copy has the async charge
        assert [n for n in c.record.notes() if n["finding_key"].startswith("O3|")] == []
        config.save(state, dict(config.load(state), stacks=False))      # off: compared as any two sessions
        c.reload_config()
        c._dirty_repos.add(c.sessions["A"]["repo_id"])
        settle(c)
        assert "O3|a.py::charge|A|B|c.py" in found(c) and "S2|A|B" not in found(c)
    finally:
        c.close()


def test_a_breaking_change_another_rule_tells_is_no_s1(state, git, stack):
    c, wa, wb = stack
    broken = "def charge(amount):\n    return amount\n"                 # currency removed: c.py's call breaks
    edit(state, c, "B", wb, "c.py", USES.replace("charge(2)", "charge(2, 'EUR')"))
    commit(git, wa, {"a.py": broken}, "currency goes")
    edit(state, c, "A", wa, "a.py", broken)
    keys = found(c)
    assert "O3|a.py::charge|A|B|c.py" in keys and "S1|a.py::charge|A|B" not in keys   # O3 says it


def test_a_merged_parent_is_no_stack(state, repo, git, stack):
    c, wa, wb = stack
    commit(git, wa, {"a.py": REVIEWED}, "a new default")
    edit(state, c, "A", wa, "a.py", REVIEWED)
    assert "S1|a.py::charge|A|B" in found(c)
    git(repo, "merge", "-q", "--no-edit", "feat-a")                     # feat-a is in main now
    c._dirty_repos.add(c.sessions["A"]["repo_id"])
    settle(c)
    assert not [k for k in found(c) if k.startswith(("S1|", "S2|"))]


TAXED = "def charge(amount, currency, tax, rate=1):\n    return amount * rate + tax\n"   # tax required: breaking
RATED = TAXED.replace("rate=1", "rate=2")                                               # then a default changed
NEW_FORM = "from a import charge\n\n\ndef use():\n    return charge(2, 'EUR', 0)\n"


@pytest.fixture
def built_on(state, repo, git, tmp_path):
    """A breaks charge on feat-a and commits it; B starts from that commit and its c.py calls the new
    form, while b.py, which B does not change, calls the old one, in B's copy as in A's."""
    config.watch(state, str(repo / ".git"))
    wa, wb = tmp_path / "wt-a", tmp_path / "wt-b"
    git(repo, "worktree", "add", "-q", "-b", "feat-a", str(wa))
    spool_event(state.root, "A", "SessionStart", wa)
    c = cmain.Coordinator(state)
    settle(c)
    commit(git, wa, {"a.py": TAXED}, "tax required")
    edit(state, c, "A", wa, "a.py", TAXED)
    git(repo, "worktree", "add", "-q", "-b", "feat-b", str(wb), "feat-a")
    spool_event(state.root, "B", "SessionStart", wb)
    settle(c)
    edit(state, c, "B", wb, "c.py", NEW_FORM)
    yield c, wa, wb
    c.close()


def between(keys):
    return [k for k in keys if k.split("|")[0] in ("O2", "O3", "O4") and "|A|B|" in k + "|"]


def test_a_parent_changing_again_what_the_child_built_on_tells_s1_and_no_o3_of_what_it_has(state, git, built_on):
    """The parent's first change is in the child's copy, its second (a default) is not. The O3 of the
    first, measured from the parent's base, told the child its copy did not show what it does show,
    and kept the S1 of the second from it."""
    c, wa, wb = built_on
    assert set(found(c)) == {"S2|A|B"} | {k for k in found(c) if k.startswith("O6|")}
    changed = commit(git, wa, {"a.py": RATED}, "a new default")
    edit(state, c, "A", wa, "a.py", RATED)
    keys = found(c, states=None)
    assert between(keys) == []
    s1 = keys["S1|a.py::charge|A|B"]
    assert (s1["detail"]["commits"], s1["detail"]["contract"], s1["detail"]["reasons"], s1["detail"]["uses"]) == (
        [changed], "review", ["default of rate changed"], [{"symbol": "c.py::use", "lines": [5]}])
    assert [n["finding_key"] for n in c.record.notes(session_id="B")] == ["S1|a.py::charge|A|B"]


def test_a_parent_squash_merged_ends_the_stack_and_the_child_still_hears_nothing_false(state, repo, git, built_on):
    c, wa, wb = built_on
    commit(git, wa, {"a.py": RATED}, "a new default")
    edit(state, c, "A", wa, "a.py", RATED)
    assert "S1|a.py::charge|A|B" in found(c)
    git(repo, "merge", "-q", "--squash", "feat-a")
    git(repo, "commit", "-q", "-m", "feat-a, squashed")
    settle(c)                                                           # the merge alone runs the rules again
    assert c.merges.merged("A", "feat-a")                                # as orch events logs it: a squash
    keys = found(c)
    assert not [k for k in keys if k.startswith(("S1|", "S2|"))]       # the stack is over
    assert between(found(c, states=None)) == []                         # and B's copy still has what it built on
    assert [n["finding_key"] for n in c.record.notes(session_id="B")] == ["S1|a.py::charge|A|B"]


def test_a_function_the_child_changes_too_is_told_when_the_two_changes_compose(state, repo, git, tmp_path):
    """No O2 when the two changes of a function merge cleanly, so S1 tells the child that its base
    moved under the function it changes too."""
    long = "def charge(amount, currency='EUR'):\n    total = amount\n    #\n    #\n    #\n    return total\n"
    commit(git, repo, {"a.py": long})
    config.watch(state, str(repo / ".git"))
    wa, wb = tmp_path / "wt-a", tmp_path / "wt-b"
    git(repo, "worktree", "add", "-q", "-b", "feat-a", str(wa))
    spool_event(state.root, "A", "SessionStart", wa)
    c = cmain.Coordinator(state)
    try:
        settle(c)
        commit(git, wa, {"x.py": "X = 1\n"}, "feat-a's own work")
        git(repo, "worktree", "add", "-q", "-b", "feat-b", str(wb), "feat-a")
        spool_event(state.root, "B", "SessionStart", wb)
        settle(c)
        edit(state, c, "B", wb, "a.py", long.replace("return total", "return total + 0"))     # the body
        changed = commit(git, wa, {"a.py": long.replace("'EUR'", "'USD'")}, "a new default")  # the signature
        edit(state, c, "A", wa, "a.py", long.replace("'EUR'", "'USD'"))
        keys = found(c)
        assert "O2|a.py::charge|A|B" not in keys
        d = keys["S1|a.py::charge|A|B"]["detail"]
        assert (d["changes_it"], d["uses"], d["commits"]) == (True, [], [changed])
        [note] = notes(c)
        assert "Your changes change it too. Update from that branch" in note["text"]
        assert "then check your change of it against the new form" in note["text"]
    finally:
        c.close()


def test_orch_review_shows_the_stack_as_parent_and_children_not_as_a_shared_finding(state, repo, git, stack):
    from orchestraty.know import review
    c, wa, wb = stack
    commit(git, wb, {}, "feat-b's own work")                            # c.py, committed: a tip of its own
    spool_event(state.root, "B", "PostToolUse", wb, tool_name="Edit", file_path=str(wb / "c.py"))
    settle(c)
    assert "S2|A|B" in found(c)
    data = review.collect(state, str(repo))
    by_branch = {b["branch"]: b for b in data["branches"]}
    a, b = by_branch["feat-a"], by_branch["feat-b"]
    assert [k["key"] for k in a["children"]] == [b["key"]] and b["parent"]["key"] == a["key"]
    assert not [f for f in a["shared"] + b["shared"] if f["rule"] == "S2"]


def test_a_cloud_agents_branch_as_the_parent(state, repo, git, tmp_path, origin, agent):  # noqa: F811
    from orchestraty.coordinator.cloud import session_id as cloud_id
    from test_cloud import fetch, turn_on

    def settle_cloud(c):
        for _ in range(3):
            c.step()
            c.livemap.indexes.wait(120)
            c.cloud.wait(120)
            c._last_scan = None
        c.step()
    turn_on(state, repo)
    agent("claude/x", {"x.py": "X = 1\n"})                              # the cloud agent's first commit
    git(repo, "fetch", "-q", "origin")
    wb = tmp_path / "wt-b"
    git(repo, "worktree", "add", "-q", "-b", "feat-b", str(wb), "origin/claude/x")   # B builds on it
    spool_event(state.root, "B", "SessionStart", wb)
    c = cmain.Coordinator(state)
    try:
        assert fetch(state, repo)["ok"]
        settle_cloud(c)
        edit(state, c, "B", wb, "c.py", "from a import charge\n\n\ndef use():\n    return charge(2, 'USD')\n")
        settle_cloud(c)
        parent = cloud_id(str(repo / ".git"), "origin", "claude/x")
        assert f"S2|{parent}|B" in found(c)
        changed = agent("claude/x", {"a.py": "def charge(amount: int, currency):\n    return amount\n"},
                        start="claude/x")                               # a type changed: to review
        assert fetch(state, repo)["ok"]
        settle_cloud(c)
        s1 = found(c, "S1")[f"S1|a.py::charge|{parent}|B"]
        assert (s1["changer"], s1["receiver"], s1["detail"]["commits"]) == (parent, "B", [changed])
        [note] = notes(c)
        assert note["text"].startswith("Orchestraty: This session builds on the work of the cloud branch "
                                       "origin/claude/x, and that branch has moved on: in 1 commit your copy does not "
                                       f"have ({changed[:12]}), it changed the contract of charge in a.py")
    finally:
        c.cloud.wait(120)
        c.close()


def test_the_switch(state, git, stack, capsys):
    c, wa, wb = stack
    assert config.load(state)["stacks"] is True                          # on by default
    assert cli.main(["config"]) == 0
    assert "stacks: on" in capsys.readouterr().out.splitlines()
    assert cli.main(["config", "stacks", "off"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("stacks: off\nStacked work is not followed") and config.load(state)["stacks"] is False
    c.reload_config()
    commit(git, wa, {"a.py": REVIEWED}, "a new default")
    edit(state, c, "A", wa, "a.py", REVIEWED)
    assert not [k for k in found(c) if k.startswith(("S1|", "S2|"))]
    assert cli.main(["config", "stacks", "on"]) == 0
    capsys.readouterr()
    c.reload_config()
    c._dirty_repos.add(c.sessions["A"]["repo_id"])
    settle(c)
    assert "S1|a.py::charge|A|B" in found(c)
    from orchestraty import doctor
    lines = [check.text for check in doctor.checks(state, str(wb), index=False)]
    assert any(line.startswith("stacked work: on") for line in lines)


def test_status_why_and_stats_count_the_new_rules(state, git, stack, capsys):
    c, wa, wb = stack
    commit(git, wa, {"a.py": REVIEWED}, "a new default")
    edit(state, c, "A", wa, "a.py", REVIEWED)
    data = status.collect(state)
    lines = [status._overlap_line(f) for repo in data["repositories"] for f in repo["overlaps"]]
    assert "weak    S2  B builds on A (feat-b on feat-a)" in lines
    assert "medium  S1  charge (a.py): change to review in 1 commit of A that B, built on it, does not have" in lines
    week = stats.collect(state)["weeks"][-1]
    assert (week["findings"]["by_rule"]["S1"], week["findings"]["by_rule"]["S2"]) == (1, 1)
    explained = why.collect(state, "S1|a.py::charge|A|B", with_lines=False)
    [e] = explained["findings"]
    assert (e["rule"], e["rule_name"]) == ("S1", "the branch it builds on changed a contract it uses")
    assert e["settle"].startswith("Update feat-b from feat-a: merge that branch into it, or rebase onto it")
    text = why.render(explained)
    assert "In 1 commit of the branch it builds on that its copy lacks: " in text
    s2 = why.collect(state, "S2|A|B")["findings"][0]
    assert s2["what"] == "feat-b builds on feat-a" and s2["strength_why"][0].startswith("weak: it says only")


def test_the_note_keeps_within_its_length(state):
    long = "f" * 200
    finding = {"key": "S1|a.py::x|A|B", "rule": "S1", "symbol": f"{long}.py::{long}", "file": f"{long}.py",
               "detail": {"kind": "modified", "contract": "breaking", "reasons": [f"parameter {long} removed"] * 9,
                          "commits": ["a" * 40] * 50, "uses": [{"symbol": f"{long}.py::{long}", "lines": list(range(40))}]
                          * 30, "changes_it": True}}
    parent = {"agent": "claude", "worktree": "/w/" + long, "branch": long}
    text = templates.parent_moved(finding, parent)
    assert len(text) <= templates.MAX_NOTE and text.endswith(templates.COVERAGE)
    team = templates.parent_moved(finding, {"agent": "team", "branch": "origin/feat/x", "people": ["asha"]})
    assert len(team) <= templates.MAX_NOTE and "teammate asha (branch feat/x)" in team
    assert "Nobody on that branch is told from here" in team or team.endswith(templates.COVERAGE)


def test_orch_config_lists_stacks_beside_the_others(state, capsys):
    assert cli.main(["config"]) == 0
    assert capsys.readouterr().out.splitlines() == ["steer: off", "wake: off", "track: off", "stacks: on",
                                                    "digest: off"]
