"""The overlap rules in the coordinator: findings opened, refreshed, resolved, and shown."""
import json
import os
from pathlib import Path

import pytest

from helpers import spool_event
from orchestraty import config, status
from orchestraty.coordinator import main as cmain
from orchestraty.delivery import slots
from orchestraty.paths import State

BROKEN = "def charge(amount):\n    return amount\n"
USES = "from a import charge\n\n\ndef use():\n    return charge(2, 'USD')\n"


@pytest.fixture
def state(state_root):
    return State(str(state_root))


@pytest.fixture
def two(state, repo, git, tmp_path):
    """A watched repository with two worktrees, a hooked session in each, and a coordinator
    that has seen both."""
    config.watch(state, str(repo / ".git"))
    wa, wb = tmp_path / "wt-a", tmp_path / "wt-b"
    git(repo, "worktree", "add", "-q", "-b", "feat-a", str(wa))
    git(repo, "worktree", "add", "-q", "-b", "feat-b", str(wb))
    spool_event(state.root, "A", "SessionStart", wa)
    spool_event(state.root, "B", "SessionStart", wb)
    c = cmain.Coordinator(state)
    c.step()
    assert c.livemap.indexes.wait(120)
    yield c, wa, wb
    c.close()


def edit(state, c, sid, top, rel, text):
    path = top / rel
    path.write_text(text, encoding="utf-8")
    spool_event(state.root, sid, "PostToolUse", top, tool_name="Edit", file_path=str(path))
    c.step()
    c.livemap.indexes.wait(120)
    c._last_scan = None                     # the next step refreshes every session again
    c.step()


def keys(c, states=("open",), latent=False):
    """Finding keys; by default only those about files a session is changing."""
    return {f["key"] for f in c.record.findings(states=states) if bool(f["detail"].get("latent")) == latent}


def test_a_breaking_change_and_its_use_in_another_session(state, two):
    c, wa, wb = two
    edit(state, c, "A", wa, "a.py", BROKEN)
    assert keys(c) == {"O6|a.py::charge|A"}                       # b.py's caller left behind
    assert keys(c, latent=True) == {"O3|a.py::charge|A|B|b.py"}  # B's copy calls it, untouched yet
    edit(state, c, "B", wb, "c.py", USES)
    assert keys(c) == {"O6|a.py::charge|A", "O3|a.py::charge|A|B|c.py"}
    [o3] = [f for f in c.record.findings() if f["rule"] == "O3" and not f["detail"]["latent"]]
    assert (o3["changer"], o3["receiver"], o3["file"], o3["strength"]) == ("A", "B", "c.py", "strong")
    assert o3["detail"]["uses"] == [{"symbol": "c.py::use", "lines": [5]}]
    assert o3["detail"]["reasons"] == ["parameter currency removed"]


def test_new_findings_are_reported_once(state, two):
    c, wa, wb = two
    edit(state, c, "A", wa, "a.py", BROKEN)
    assert [f.key for f in c.new_findings] in ([], ["O6|a.py::charge|A"])
    seen = keys(c)
    assert seen
    c._last_scan = None
    c._dirty_repos.add(c.sessions["A"]["repo_id"])                # the rules run again over the same changes
    c.step()
    assert c.new_findings == [] and keys(c) == seen


def test_a_finding_that_stops_holding_is_resolved(state, two):
    c, wa, wb = two
    edit(state, c, "A", wa, "a.py", BROKEN)
    edit(state, c, "B", wb, "c.py", USES)
    assert "O3|a.py::charge|A|B|c.py" in keys(c)
    os.remove(wb / "c.py")                                        # B drops the use
    c._last_scan = None
    c.step()
    assert "O3|a.py::charge|A|B|c.py" not in keys(c)
    assert "O3|a.py::charge|A|B|c.py" in keys(c, states=("resolved",))
    edit(state, c, "A", wa, "a.py", "def charge(amount, currency):\n    return amount\n")   # A reverts
    assert keys(c) == set()


KEYWORD_ONLY = "def charge(amount, *, currency):\n    return amount\n"
BY_NAME = "from a import charge\n\n\ndef use():\n    return charge(2, currency='USD')\n"


def test_a_call_changed_in_place_opens_and_resolves_its_finding(state, two):
    """A call that changes its form inside a function already changed, on the same lines,
    is worked out again: the finding opens, and resolves when the call is fixed."""
    c, wa, wb = two
    key = "O3|a.py::charge|A|B|c.py"
    edit(state, c, "A", wa, "a.py", KEYWORD_ONLY)
    edit(state, c, "B", wb, "c.py", BY_NAME)
    assert key not in keys(c)                                     # by name works with the new form
    edit(state, c, "B", wb, "c.py", USES)                         # same function, same lines, by position
    assert key in keys(c)
    [o3] = [f for f in c.record.findings() if f["key"] == key]
    assert o3["strength"] == "strong"
    edit(state, c, "B", wb, "c.py", BY_NAME)                      # fixed in place
    assert key not in keys(c)
    assert key in keys(c, states=("resolved",))


HALF_DONE = "def charge(amount, currency):\n    return (\n"


def _session_of(state, sid):
    [s] = [s for r in status.collect(state)["repositories"] for s in r["sessions"] if s["id"] == sid]
    return s


def test_a_file_caught_mid_edit_makes_no_finding(state, two):
    c, wa, wb = two
    edit(state, c, "A", wa, "a.py", HALF_DONE)
    edit(state, c, "B", wb, "c.py", USES)
    assert keys(c) == set() and keys(c, latent=True) == set()            # not O4 "removed", not O6
    assert _session_of(state, "A")["changes"]["not_compared"] == {"a.py": "does not parse"}
    assert "not compared: a.py (does not parse)" in status.render(status.collect(state))


def test_a_finding_holds_while_its_file_is_caught_mid_edit(state, two):
    c, wa, wb = two
    edit(state, c, "A", wa, "a.py", BROKEN)
    edit(state, c, "B", wb, "c.py", USES)
    before = {"O6|a.py::charge|A", "O3|a.py::charge|A|B|c.py"}
    assert keys(c) == before
    edit(state, c, "A", wa, "a.py", BROKEN + "\nfoo = (\n")            # A half way through its next edit
    assert keys(c) == before and keys(c, states=("resolved",)) == set()
    edit(state, c, "B", wb, "c.py", "from a import charge\n\n\ndef use():\n    return charge(2, 'USD'\n")   # B too
    assert keys(c) == before


def test_a_file_grown_too_large_makes_no_finding(state, two, monkeypatch):
    from orchestraty.livemap import map as livemap_map
    monkeypatch.setattr(livemap_map, "MAX_BLOB_BYTES", 200)
    c, wa, wb = two
    edit(state, c, "A", wa, "a.py", "def charge(amount, currency):\n    return amount\n" + "# more\n" * 40)
    edit(state, c, "B", wb, "c.py", USES)
    assert keys(c) == set() and keys(c, latent=True) == set()
    assert "not compared: a.py (too large)" in status.render(status.collect(state))


def test_a_restarted_coordinator_keeps_the_findings_and_their_notes(state, two):
    """orch coordinator stop (the upgrade step) and a restart forget nothing: every live
    session keeps the files it changed, its findings stay open and no note is taken back."""
    c, wa, wb = two
    edit(state, c, "A", wa, "a.py", BROKEN)
    edit(state, c, "B", wb, "c.py", USES)
    before, latent = keys(c), keys(c, latent=True)
    assert {"O6|a.py::charge|A", "O3|a.py::charge|A|B|c.py"} <= before
    last = c.record.last_change()
    c.close()
    again = cmain.Coordinator(state)
    try:
        again.step()
        assert again.livemap.indexes.wait(120)
        again._last_scan = None
        again.step()
        assert keys(again) == before and keys(again, latent=True) == latent
        assert [x["kind"] for x in again.record.change_log(after_id=last)
                if x["kind"] in ("finding_resolved", "note_withdrawn")] == []
        assert again.livemap.views["A"].files == {"a.py": "M"} and again.record.changes("A")[0] == {"a.py": "M"}
        assert again.record.changes("B")[0] == {"c.py": "A"}
    finally:
        again.close()


def test_findings_wait_while_a_graph_is_being_built(state, two, monkeypatch):
    c, wa, wb = two
    edit(state, c, "A", wa, "a.py", BROKEN)
    edit(state, c, "B", wb, "c.py", USES)
    before = keys(c)
    monkeypatch.setattr(c.livemap, "graph", lambda sid: None)       # as if rebuilding
    monkeypatch.setattr(c.livemap, "base_graph", lambda sid: None)
    c._last_scan = None
    c._dirty_repos.add(c.sessions["A"]["repo_id"])
    c.step()
    assert keys(c) == before                                      # kept, not resolved


def test_an_ended_session_takes_its_findings_with_it_but_not_its_changes(state, two):
    # B's findings end with B; the changes it left in its worktree stay on the map as a
    # plain-git session, so the overlap they make with A's change is still seen.
    c, wa, wb = two
    edit(state, c, "A", wa, "a.py", BROKEN)
    edit(state, c, "B", wb, "c.py", USES)
    spool_event(state.root, "B", "SessionEnd", wb, reason="other")
    c.step()
    c.livemap.indexes.wait(120)
    c.step()
    assert not [k for k in keys(c) | keys(c, latent=True) if "|B|" in k or k.endswith("|B")]
    [plain] = [s for s in c.record.sessions(states=("live",)) if s["agent"] == "git"]
    assert os.path.normcase(plain["worktree"]) == os.path.normcase(str(wb))
    assert keys(c) == {"O6|a.py::charge|A", f"O3|a.py::charge|A|{plain['id']}|c.py"}


@pytest.mark.parametrize("receiver_rebuilding", [False, True], ids=["ready", "rebuilding"])
def test_worktree_takeover_replaces_a_queued_plain_git_warning(state, two, monkeypatch, receiver_rebuilding):
    c, wa, wb = two
    edit(state, c, "A", wa, "a.py", "def charge(amount, *, currency):\n    return amount\n")
    edit(state, c, "B", wb, "c.py", USES)
    spool_event(state.root, "A", "SessionEnd", wa, reason="clear")
    c.step()

    [plain] = [s for s in c.record.sessions(states=("live",)) if s["agent"] == "git"]
    old_key = f"O3|a.py::charge|{plain['id']}|B|c.py"
    slot = Path(slots.edit_slot(state, "B", str(wb / "c.py")))
    [old_note] = [n for n in c.record.notes(finding_key=old_key, session_id="B") if n["kind"] == "edit"]
    assert old_note["text"] in json.loads(slot.read_bytes())["hookSpecificOutput"]["additionalContext"]

    last = c.record.last_change()
    spool_event(state.root, "A2", "SessionStart", wa, source="clear")
    (wa / "a.py").write_text(BROKEN, encoding="utf-8")
    spool_event(state.root, "A2", "PostToolUse", wa, tool_name="Edit", file_path=str(wa / "a.py"))
    c.cfg["level0_seconds"] = 3600
    with monkeypatch.context() as waiting:
        if receiver_rebuilding:
            graph = c.livemap.graph
            waiting.setattr(c.livemap, "graph", lambda sid: None if sid == "B" else graph(sid))
        c.step()

    assert c.record.session(plain["id"])["state"] == "ended"
    assert c.record.finding(old_key)["state"] == "resolved"
    assert c.record.note(old_note["id"])["state"] == "withdrawn"
    assert not any(event["kind"] == "finding_opened" and event["finding_key"].startswith("O1|")
                   for event in c.record.change_log(after_id=last))
    if receiver_rebuilding:
        assert not slot.exists()
        c._dirty_repos.add(c.sessions["B"]["repo_id"])
        c.step()

    [finding] = [f for f in c.record.findings() if f["rule"] == "O3" and f["file"] == "c.py"]
    assert (finding["changer"], finding["receiver"]) == ("A2", "B")
    [note] = [n for n in c.record.notes(finding_key=finding["key"], session_id="B") if n["kind"] == "edit"]
    assert note["text"] in json.loads(slot.read_bytes())["hookSpecificOutput"]["additionalContext"]
    assert "parameter currency removed" in note["text"]


def test_the_same_function_in_both_and_the_same_file(state, two):
    c, wa, wb = two
    edit(state, c, "A", wa, "a.py", "def charge(amount, currency):\n    return amount * 2\n")
    edit(state, c, "B", wb, "a.py", "def charge(amount, currency):\n    return amount * 3\n")
    assert keys(c) == {"O1|a.py|A|B", "O2|a.py::charge|A|B"}


def test_status_lists_the_overlaps_strongest_first(state, two):
    c, wa, wb = two
    edit(state, c, "A", wa, "a.py", BROKEN)
    edit(state, c, "B", wb, "c.py", USES)
    data = status.collect(state)
    overlaps = data["repositories"][0]["overlaps"]
    assert [o["rule"] for o in overlaps] == ["O3", "O6"]
    text = status.render(data)
    assert "overlaps:" in text
    assert "strong  O3  charge (a.py): breaking change in A, used in c.py by B" in text
    assert "strong  O6  charge (a.py): 1 caller left behind by A" in text


PRICE = ("def price(amount):\n    amount = round(amount)\n    fee = 1\n    tax = 0\n    total = amount + fee + tax\n"
         "    return total\n")


@pytest.fixture
def priced(state, repo, git, tmp_path):
    """As `two`, with a longer function in the base commit."""
    (repo / "pricing.py").write_text(PRICE, encoding="utf-8")
    git(repo, "add", "pricing.py")
    git(repo, "commit", "-qm", "pricing")
    config.watch(state, str(repo / ".git"))
    wa, wb = tmp_path / "wt-a", tmp_path / "wt-b"
    git(repo, "worktree", "add", "-q", "-b", "feat-a", str(wa))
    git(repo, "worktree", "add", "-q", "-b", "feat-b", str(wb))
    spool_event(state.root, "A", "SessionStart", wa)
    spool_event(state.root, "B", "SessionStart", wb)
    c = cmain.Coordinator(state)
    c.step()
    assert c.livemap.indexes.wait(120)
    yield c, wa, wb
    c.close()


def test_edits_to_one_function_that_git_merges_cleanly_are_no_o2(state, priced):
    c, wa, wb = priced
    edit(state, c, "A", wa, "pricing.py", PRICE.replace("round(amount)", "round(amount, 2)"))
    edit(state, c, "B", wb, "pricing.py", PRICE.replace("return total", "return total * 2"))
    assert keys(c) == {"O1|pricing.py|A|B"}                       # both touch the file; the edits compose
    edit(state, c, "B", wb, "pricing.py", PRICE.replace("round(amount)", "int(amount)"))
    assert keys(c) == {"O1|pricing.py|A|B", "O2|pricing.py::price|A|B"}   # now the same line


def test_the_same_edit_in_both_composes(state, priced):
    c, wa, wb = priced
    both = PRICE.replace("fee = 1", "fee = 2")
    edit(state, c, "A", wa, "pricing.py", both)
    edit(state, c, "B", wb, "pricing.py", both)
    assert keys(c) == {"O1|pricing.py|A|B"}


def test_the_very_same_file_is_no_o2_whatever_each_session_started_from(state, repo, git, tmp_path):
    # a worktree's commit fast-forwarded into the main checkout: the main checkout's session started
    # a commit before the worktree's did, and both now hold the very same file
    (repo / "pricing.py").write_text(PRICE, encoding="utf-8")
    git(repo, "add", "pricing.py")
    git(repo, "commit", "-qm", "pricing")
    config.watch(state, str(repo / ".git"))
    spool_event(state.root, "M", "SessionStart", repo)
    wa = tmp_path / "wt-a"
    git(repo, "worktree", "add", "-q", "-b", "feat-a", str(wa))
    limited = "LIMIT = 3\n\n\n" + PRICE
    (wa / "pricing.py").write_text(limited, encoding="utf-8")
    git(wa, "commit", "-qam", "a limit")
    spool_event(state.root, "A", "SessionStart", wa)
    c = cmain.Coordinator(state)
    try:
        c.step()
        assert c.livemap.indexes.wait(120)
        better = limited.replace("fee = 1", "fee = 2")
        edit(state, c, "A", wa, "pricing.py", better)
        git(wa, "commit", "-qam", "better")
        git(repo, "merge", "-q", "--ff-only", "feat-a")
        edit(state, c, "M", repo, "pricing.py", better)
        assert keys(c) == {"O1|pricing.py|A|M"}
        edit(state, c, "M", repo, "pricing.py", better.replace("tax = 0", "tax = 1"))
        assert keys(c) == {"O1|pricing.py|A|M", "O2|pricing.py::price|A|M"}      # two versions again
    finally:
        c.close()


def test_an_import_of_a_removed_function_breaks_even_with_no_call(state, two):
    c, wa, wb = two
    edit(state, c, "A", wa, "a.py", "def other():\n    return 1\n")                      # charge is removed
    edit(state, c, "B", wb, "c.py", "from a import charge\n\n\ndef helper():\n    return 1\n")
    assert "O4|a.py::charge|A|B|c.py" in keys(c)
    [o4] = [f for f in c.record.findings() if f["key"] == "O4|a.py::charge|A|B|c.py"]
    assert o4["detail"]["uses"] == [{"symbol": "c.py", "lines": [1]}]


def test_a_function_moved_without_a_re_export_breaks_its_old_imports(state, two):
    c, wa, wb = two
    (wa / "pay.py").write_text("def charge(amount, currency):\n    return amount\n", encoding="utf-8")
    edit(state, c, "A", wa, "a.py", "")                                                      # moved to pay.py
    edit(state, c, "B", wb, "c.py", "from a import charge\n\n\ndef use():\n    return charge(1, 'EUR')\n")
    assert "O3|a.py::charge|A|B|c.py" in keys(c)
    [o3] = [f for f in c.record.findings() if f["key"] == "O3|a.py::charge|A|B|c.py"]
    assert o3["detail"]["moved_to"] == "pay.py::charge" and "no longer importable from a.py" in o3["detail"]["reasons"]


def test_a_move_with_a_re_export_breaks_nothing(state, two):
    c, wa, wb = two
    (wa / "pay.py").write_text("def charge(amount, currency):\n    return amount\n", encoding="utf-8")
    edit(state, c, "A", wa, "a.py", "from pay import charge  # noqa: F401\n")              # still importable
    edit(state, c, "B", wb, "c.py", "from a import charge\n\n\ndef use():\n    return charge(1, 'EUR')\n")
    assert not [k for k in keys(c) | keys(c, latent=True) if k.startswith(("O3|", "O4|"))]
