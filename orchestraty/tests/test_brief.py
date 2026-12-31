"""orch brief: a short summary of one branch, with its sources, for its pull request: who made it
(its commits by session), what it changes and how many places call each changed function, its
overlaps with the other open branches and how each was settled, and what is still open, each with
the number orch why takes. Under 40 lines; lists cut as notes cut them; it posts nothing."""
import json
import os
import re
from contextlib import closing
from pathlib import Path

import pytest

from orchestraty import cli, feedback
from orchestraty.coordinator.record import Record
from orchestraty.know import branches, brief, commits, mergeplan
from orchestraty.rules.overlap import Finding
from test_branches import SECRET, TEAM_OPEN, World, change, dump, state, teammates, world  # noqa: F401
from test_cloud import agent, fetch, fingerprint, origin, turn_on  # noqa: F401  (fixtures)

NS = 1_000_000_000
MINUTE = 60 * NS
DOCS = Path(__file__).resolve().parents[1] / "docs"
BROKEN = "def charge(amount):\n    return amount\n"
HELPER = "def helper():\n    return 1\n"


def made(world, sid, commit, how="reflog"):
    """The record ties `commit` to session `sid`, as the coordinator's commit log does."""
    with closing(Record(world.state.record)) as rec:
        rec.db.execute("INSERT INTO session_commits VALUES (?, ?, ?, '', ?, ?, ?)",
                       (sid, world.rid, commit, world.clock * NS, world.clock * NS, how))


def two_sessions(world, line="refunds in euros"):
    """feat: S-one (Claude Code) breaks charge in one commit, S-two (Codex) adds c.py in the next;
    S-one's user confirmed its task with orch team task. Returns (base, S-one's commit, S-two's)."""
    base = world.git(world.repo, "rev-parse", "main")
    world.git(world.repo, "checkout", "-q", "-b", "feat")
    one = world.commit({"a.py": BROKEN}, "one")
    two = world.commit({"c.py": HELPER}, "two")
    world.git(world.repo, "checkout", "-q", "main")
    world.session("S-one", "feat", base, {"a.py": "M"}, [change("a.py::charge")], live=True)
    world.session("S-two", "feat", base, {"c.py": "A"}, [], agent="codex")
    made(world, "S-one", one)
    made(world, "S-two", two)
    with closing(Record(world.state.record)) as rec:
        rec.put_confirmed("S-one", "PAY-12", line, world.clock * NS)
    return base, one, two


def markdown(world, *args):
    return brief.render(brief.collect(world.state, str(world.repo), *args))


def section(text, heading):
    """The lines under `### heading`, up to the next blank line."""
    lines = text.splitlines()
    start = lines.index(f"### {heading}") + 1
    end = next((i for i in range(start, len(lines)) if not lines[i]), len(lines))
    return lines[start:end]


def output(capsys, *args):
    capsys.readouterr()
    code = cli.main(["brief", *args])
    got = capsys.readouterr()
    return code, got.out, got.err


def short(commit):
    return f"`{commit[:8]}`"


def delivered(rec, key, sid, ts):
    rec.add_note(key, sid, "next", f"notes/{sid}/next.json", "Orchestraty: NOTE-TEXT", ts - MINUTE, ts - 2 * MINUTE)
    rec.db.execute("UPDATE notes SET state = 'delivered', written = ?, delivered = ? WHERE finding_key = ? AND "
                   "session_id = ?", (ts - MINUTE, ts, key, sid))


def finding(world, rule, strength, sids, at, symbol="", file="", changer="", receiver="", detail=None):
    sids = tuple(sorted(sids))
    f = Finding("|".join((rule, symbol or file) + sids), rule, strength, sids, changer=changer, receiver=receiver,
                symbol=symbol, file=file, detail=detail or {})
    with closing(Record(world.state.record)) as rec:
        rec.put_finding(world.rid, f, at)
    return f.key


# ------------------------------------------------------------------------------- who made it

def test_a_branch_made_by_two_sessions_names_each_with_its_agent_commits_and_your_own_task_line(world):
    base, one, two = two_sessions(world)
    text = markdown(world, "feat")
    lines = text.splitlines()
    assert lines[0] == "## Brief of `feat`"
    assert lines[1].startswith(f"In `repo`: 2 commits from its base {short(base)} to its tip {short(two)}, 2 files, "
                               "+3 -1 lines; from the record and git at ")
    assert section(text, "Made by") == [
        f"- session `S-one`, Claude Code here, live: 1 commit, {short(one)}; ticket `PAY-12`; task `refunds in euros`",
        f"- session `S-two`, Codex here: 1 commit, {short(two)}"]
    assert section(text, "Changes") == [
        f"- `a.py` modified ({short(one)}): `charge` breaking change (parameter currency removed), 1 caller",
        f"- `c.py` added ({short(two)}): `helper` added"]
    data = brief.collect(world.state, str(world.repo), "feat")
    assert [(e["session"], e["agent"], [c["commit"] for c in e["commits"]], e["ticket"], e["line"])
            for e in data["made_by"]] == [("S-one", "claude", [one], "PAY-12", "refunds in euros"),
                                          ("S-two", "codex", [two], "", "")]
    assert data["unmatched"] == [] and data["branch"]["commits"] == 2


def test_a_rebased_copy_of_a_sessions_commit_is_still_that_sessions(world):
    base, one, two = two_sessions(world)
    world.git(world.repo, "checkout", "-q", "-b", "again", "main")
    world.git(world.repo, "cherry-pick", one)                     # the same change, another commit
    copy = world.git(world.repo, "rev-parse", "HEAD")
    world.git(world.repo, "checkout", "-q", "main")
    patch = commits.patch_ids_in(world.common_dir, [one])[one]          # the patch id the commit log keeps
    with closing(Record(world.state.record)) as rec:
        rec.db.execute("UPDATE session_commits SET patch_id = ? WHERE commit_id = ?", (patch, one))
    assert section(markdown(world, "again"), "Made by") == [
        f"- session `S-one`, Claude Code here, live, on `feat`: 1 commit, {short(copy)} (a copy); ticket `PAY-12`; "
        "task `refunds in euros`"]


def test_a_branch_no_session_made_is_briefed_from_git_alone(world):
    world.git(world.repo, "checkout", "-q", "-b", "loner")
    tip = world.commit({"z.py": HELPER}, "loner's work")
    world.git(world.repo, "checkout", "-q", "main")
    text = markdown(world, "loner")
    assert section(text, "Made by") == [f"- no session Orchestraty saw made this branch: 1 commit, {short(tip)}"]
    assert section(text, "Changes") == [f"- `z.py` added ({short(tip)}): `helper` added"]
    assert section(text, "Overlaps with other open branches") == ["- none: no finding with another open branch"]
    assert section(text, "Still open") == ["- nothing: no finding of its sessions is open"]
    data = brief.collect(world.state, str(world.repo), "loner")
    assert (data["made_by"], data["unmatched"], data["branch"]["key"]) == ([], [tip], "local:loner")
    assert data["plan"] is None and "merge plan" not in text            # the plan holds sessions' branches


def test_a_squashed_branch_no_session_made_is_merged_and_a_revision_names_no_branch(world, capsys):
    world.git(world.repo, "checkout", "-q", "-b", "loner")
    world.commit({"z.py": HELPER}, "loner's work")
    world.git(world.repo, "checkout", "-q", "main")
    world.git(world.repo, "merge", "-q", "--squash", "loner")
    world.commit({}, "squashed")
    code, out, _ = output(capsys, "loner", "--repo", str(world.repo))
    assert code == 0 and "holds no work that is not on `main` yet: there is nothing to brief." in out
    code, _, err = output(capsys, "loner~1", "--repo", str(world.repo))
    assert code == 2 and "no branch loner~1 in repo" in err


def test_commits_no_session_made_beside_a_sessions_are_named(world):
    base, one, two = two_sessions(world)
    world.git(world.repo, "checkout", "-q", "feat")
    three = world.commit({"d.txt": "d\n"}, "by hand")
    world.git(world.repo, "checkout", "-q", "main")
    assert section(markdown(world, "feat"), "Made by")[-1] == (
        f"- 1 commit no session Orchestraty saw made: {short(three)}")


# ------------------------------------------------------------------------------- task lines

def test_a_teammates_task_line_shows_only_with_with_lines(state, repo, origin, agent, world, capsys):  # noqa: F811
    tip, fork = teammates(state, repo, agent, world)
    made(world, TEAM_OPEN, tip, how="branch")
    code, out, _ = output(capsys, "origin/feat/refunds", "--repo", str(repo))
    assert code == 0
    assert section(out, "Made by") == [
        f"- session `team-3fa`, `asha's feat/refunds`, a teammate's branch (Codex): 1 commit, {short(tip)}; ticket "
        "`PAY-7`"]
    assert SECRET not in out
    code, out, _ = output(capsys, "feat/refunds", "--repo", str(repo), "--json")      # its name on the remote
    assert code == 0 and SECRET not in out and "line" not in json.loads(out)["made_by"][0]
    code, out, _ = output(capsys, "origin/feat/refunds", "--repo", str(repo), "--with-lines")
    assert section(out, "Made by")[0].endswith(f"; ticket `PAY-7`; task `{SECRET}`")
    code, out, _ = output(capsys, "origin/feat/refunds", "--repo", str(repo), "--json", "--with-lines")
    assert json.loads(out)["made_by"][0]["line"] == SECRET


# ------------------------------------------------------------------------------- overlaps and what is open

def overlapping(world):
    """feat (two_sessions) with two other open branches and a session on main: an O3 still open
    with other, whose note was not acted on; an O2 with third, settled: its note acted on, resolved,
    labelled real (and its reason never shown); an O6 of feat's alone; an open O3 with a session on
    no open branch; and a latent O3, which counts nowhere."""
    base, one, two = two_sessions(world)
    world.branch("other", {"b.py": "from a import charge\n\n\ndef pay():\n    return charge(1, 'USD')\n"})
    world.branch("third", {"a.py": "def charge(amount, currency):\n    return amount * 2\n"})
    world.session("S-main", "main", base)
    t = world.clock * NS
    still = finding(world, "O3", "strong", ("S-one", "S-other"), t, "a.py::charge", "b.py", "S-one", "S-other")
    settled = finding(world, "O2", "medium", ("S-two", "S-third"), t + MINUTE, "a.py::charge")
    alone = finding(world, "O6", "strong", ("S-one",), t + 2 * MINUTE, "a.py::charge", changer="S-one",
                    detail={"left": [{"symbol": "b.py::pay", "file": "b.py", "lines": [5]}]})
    elsewhere = finding(world, "O3", "strong", ("S-main", "S-one"), t + 3 * MINUTE, "a.py::charge", "d.py",
                        "S-one", "S-main")
    latent = finding(world, "O3", "strong", ("S-one", "S-third"), t + 4 * MINUTE, "a.py::charge", "e.py", "S-one",
                     "S-third", detail={"latent": True})
    with closing(Record(world.state.record)) as rec:
        delivered(rec, still, "S-other", t + 5 * MINUTE)                    # never acted on
        delivered(rec, settled, "S-two", t + 6 * MINUTE)
        rec.add_event({"ts": t + 7 * MINUTE, "agent": "codex", "event": "PostToolUse", "session_id": "S-two",
                       "cwd": str(world.repo), "tool_name": "Edit", "file_path": str(world.repo / "a.py")})
        rec.resolve_finding(settled, t + 8 * MINUTE)
        rec.add_label(settled, "real", "REASON-NEVER-SHOWN", t + 9 * MINUTE)
    return {"still": still, "settled": settled, "alone": alone, "elsewhere": elsewhere, "latent": latent}


def test_its_place_in_the_merge_plan_is_the_one_orch_merge_plan_gives(world):
    overlapping(world)
    steps = [[b["key"] for b in s["branches"]] for s in mergeplan.collect(world.state, str(world.repo))["steps"]]
    data = brief.collect(world.state, str(world.repo), "feat")
    where = next(i for i, keys in enumerate(steps, 1) if "local:feat" in keys)
    assert data["plan"] == {"step": where, "steps": 3, "together": [],
                            "after": [{"key": k, "name": k.split(":", 1)[1]} for keys in steps[:where - 1] for k in keys],
                            "update": [{"key": "local:other", "name": "other"}]}       # other uses what feat breaks
    assert steps.index(["local:other"]) > where - 1
    line = markdown(world, "feat").splitlines()[2]
    assert line.startswith(f"In the merge plan: step {where} of 3, ")
    assert line.endswith("; then update `other` before it merges.")


@pytest.mark.parametrize("plan,words", [
    ({"step": 1, "steps": 1, "after": [], "together": [], "update": []}, "In the merge plan: step 1 of 1."),
    ({"step": 1, "steps": 3, "after": [], "together": [], "update": [{"key": "k", "name": "fix/b"}]},
     "In the merge plan: step 1 of 3, first; then update `fix/b` before it merges."),
    ({"step": 2, "steps": 2, "after": [{"key": "a", "name": "feat/a"}], "together": [{"key": "c", "name": "feat/c"}],
      "update": [{"key": "d", "name": "d"}, {"key": "e", "name": "e"}]},
     "In the merge plan: step 2 of 2, after `feat/a`, together with `feat/c` (merge them together, or agree first); "
     "then update `d`, `e` before they merge."),
    ({"step": 8, "steps": 8, "after": [{"key": str(n), "name": f"b{n}"} for n in range(7)], "together": [],
      "update": []},
     "In the merge plan: step 8 of 8, after `b0`, `b1`, `b2`, `b3`, `b4`, `b5` and 1 more.")])
def test_the_place_in_one_sentence(plan, words):
    assert brief._plan_words(plan) == words


def test_overlaps_with_other_open_branches_say_how_each_was_settled(world):
    keys = overlapping(world)
    data = brief.collect(world.state, str(world.repo), "feat")
    number = {o["key"]: o["number"] for o in data["overlaps"] + data["open"]}
    text = brief.render(data)
    assert section(text, "Overlaps with other open branches") == [
        f"- #{number[keys['still']]} strong O3, `a.py::charge -> b.py` with `other` (session `S-other`): still open; "
        "1 note delivered, not acted on",
        f"- #{number[keys['settled']]} medium O2, `a.py::charge` with `third` (session `S-third`): resolved "
        f"{data['overlaps'][1]['resolved'][:10]} {data['overlaps'][1]['resolved'][11:16]} UTC; 1 note delivered, "
        "acted on; labelled real"]
    assert "REASON-NEVER-SHOWN" not in text + json.dumps(data) and "NOTE-TEXT" not in text + json.dumps(data)
    assert [(o["key"], o["state"], o["notes"], o["label"]) for o in data["overlaps"]] == [
        (keys["still"], "open", {"delivered": 1, "acted_on": 0}, ""),
        (keys["settled"], "resolved", {"delivered": 1, "acted_on": 1}, "real")]
    assert keys["latent"] not in number


def test_what_is_still_open_has_the_number_orch_why_takes(world):
    keys = overlapping(world)
    data = brief.collect(world.state, str(world.repo), "feat")
    assert [o["key"] for o in data["open"]] == [keys["elsewhere"], keys["alone"], keys["still"]]
    lines = section(brief.render(data), "Still open")
    n = {o["key"]: o["number"] for o in data["open"]}
    assert lines == [
        f"- #{n[keys['elsewhere']]} strong O3, `a.py::charge -> d.py`: `orch why {n[keys['elsewhere']]}`",
        f"- #{n[keys['alone']]} strong O6, `a.py::charge: 1 caller left behind`: `orch why {n[keys['alone']]}`",
        f"- #{n[keys['still']]} strong O3, `a.py::charge -> b.py` with `other` (session `S-other`): "
        f"`orch why {n[keys['still']]}`"]
    for key, number in n.items():                                       # the numbers orch why and orch label take
        assert feedback.target(world.state, str(number))["key"] == key


# ------------------------------------------------------------------------------- sources, length, cuts

def test_every_line_names_its_source(world):
    overlapping(world)
    text = markdown(world, "feat")
    items = [line for line in text.splitlines() if line.startswith("- ")]
    assert items
    for line in items:
        assert re.search(r"#\d+ |session `[^`]+`|`[0-9a-f]{8}`", line), line
    assert re.search(r"base `[0-9a-f]{8}` to its tip `[0-9a-f]{8}`", text.splitlines()[1])


def test_a_big_branch_stays_under_40_lines_and_its_lists_are_cut_as_notes_cut_them(world):
    base = world.git(world.repo, "rev-parse", "main")
    world.git(world.repo, "checkout", "-q", "-b", "big")
    tips = []
    for i in range(9):
        code = "".join(f"def f{j}(x):\n    return x\n\n\n" for j in range(8))
        tips.append(world.commit({f"m{i}.py": code, f"n{i}.txt": "n\n"}, f"part {i}"))
    world.git(world.repo, "checkout", "-q", "main")
    for i, tip in enumerate(tips):
        world.session(f"S-big-{i}", "big", base)
        made(world, f"S-big-{i}", tip)
    t = world.clock * NS
    for i in range(9):
        world.branch(f"other-{i}", {f"o{i}.txt": "o\n"})
        finding(world, "O1", "weak", ("S-big-0", f"S-other-{i}"), t + i, file=f"m{i}.py")
    data = brief.collect(world.state, str(world.repo), "big")
    text = brief.render(data)
    lines = text.splitlines()
    assert len(lines) < brief.MAX_LINES
    assert section(text, "Made by")[-1] == "- and 3 more sessions"
    assert section(text, "Changes")[-1] == "- and 12 more files"
    assert section(text, "Overlaps with other open branches")[-1] == "- and 3 more overlaps"
    assert section(text, "Still open")[-1] == "- and 3 more open findings"
    assert section(text, "Changes")[0].endswith(", `f5` added and 2 more")      # six functions, then how many more
    assert (len(data["made_by"]), len(data["files"]), len(data["overlaps"]), len(data["open"])) == (9, 18, 9, 9)


def test_a_name_from_git_is_never_read_as_markup():
    assert brief._code("a`b") == "``a`b``" and brief._code("`x`") == "`` `x` ``"
    assert brief._code("[x](http://e) @someone") == "`[x](http://e) @someone`"


# ------------------------------------------------------------------------------- the branch asked for

def test_the_branch_checked_out_is_briefed_and_a_stacked_one_names_its_parent(world, capsys):
    base, one, two = two_sessions(world)
    up = world.branch("up", {"u.txt": "u\n"}, start="feat")
    made(world, "S-up", up)
    world.git(world.repo, "checkout", "-q", "up")
    code, out, _ = output(capsys, "--repo", str(world.repo))
    assert code == 0 and out.splitlines()[0] == "## Brief of `up`"
    assert out.splitlines()[1].startswith(f"In `repo`: 1 commit from its base {short(two)} to its tip {short(up)}")
    assert out.splitlines()[2] == (f"Built on `feat`: its own work starts after {short(two)}. "
                                   "In the merge plan: step 2 of 2, after `feat`.")
    assert section(out, "Made by") == [f"- session `S-up`, Claude Code here: 1 commit, {short(up)}"]
    assert section(out, "Changes") == [f"- `u.txt` added ({short(up)})"]


def test_what_it_refuses_and_a_merged_branch(world, capsys):
    two_sessions(world)
    for args, said in ((["main"], "main is the default branch"), (["nope"], "no branch nope in repo")):
        code, _, err = output(capsys, *args, "--repo", str(world.repo))
        assert code == 2 and said in err
    world.git(world.repo, "checkout", "-q", "--detach", "main")
    code, _, err = output(capsys, "--repo", str(world.repo))
    assert code == 2 and "HEAD is detached here" in err
    world.git(world.repo, "checkout", "-q", "main")
    world.git(world.repo, "merge", "-q", "--no-edit", "feat")
    code, out, _ = output(capsys, "feat", "--repo", str(world.repo))
    tip = world.git(world.repo, "rev-parse", "feat")
    assert code == 0 and out == (f"## Brief of `feat`\n`feat` (tip {short(tip)}) holds no work that is not on "
                                 "`main` yet: there is nothing to brief.\n")


def test_it_changes_nothing_and_leaves_no_scratch_repository(world, state):  # noqa: F811
    overlapping(world)
    brief.collect(world.state, str(world.repo), "feat")                 # its numbers given once
    before = (dump(state.record), fingerprint(world.repo))
    text = markdown(world, "feat")
    assert text and (dump(state.record), fingerprint(world.repo)) == before
    assert os.listdir(Path(state.root) / branches.SCRATCH) == []


# ------------------------------------------------------------------------------- --json and its page

def test_json_has_a_schema_utc_times_and_its_page_names_every_field(world, capsys):
    overlapping(world)
    code, out, _ = output(capsys, "feat", "--repo", str(world.repo), "--json")
    data = json.loads(out)
    assert code == 0 and data["schema"] == brief.BRIEF_SCHEMA == 1
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", data["as_of"])
    page = (DOCS / "brief.md").read_text(encoding="utf-8")
    tables = _tables(page)
    assert set(data) == tables["The object"]
    assert set(data["branch"]) == tables["The branch"]
    assert set().union(*(set(e) for e in data["made_by"])) == tables["A session that made it"]
    assert set(data["made_by"][0]["commits"][0]) == tables["A commit it made"]
    assert set(data["files"][0]) == tables["A file"]
    assert set(data["files"][0]["symbols"][0]) == tables["A function or class"]
    assert set(data["overlaps"][0]) == tables["An overlap"]
    assert set(data["overlaps"][0]["with"][0]) == tables["Another open branch"]
    assert set(data["overlaps"][0]["notes"]) == tables["Its notes"]
    assert set(data["open"][0]) == tables["An open finding"]
    assert set(data["plan"]) == tables["Its place in the merge plan"]
    assert set(data["plan"]["update"][0]) == tables["A branch in the plan"]


def _tables(page):
    """{section heading: {the fields its table names}} of a docs page."""
    out, heading = {}, None
    for line in page.splitlines():
        if line.startswith("### "):
            heading = line[4:].strip()
        elif heading and line.startswith("| `"):
            out.setdefault(heading, set()).add(line.split("`")[1])
    return out

