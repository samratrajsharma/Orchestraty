"""orch merge-plan: every open branch, what each changed, where they overlap, the order to merge them
in, and the check to run after each step. It advises; it never merges, rebases or runs anything."""
import json
import re
import shutil
import time
from contextlib import closing
from datetime import timedelta, timezone
from pathlib import Path

import pytest

from helpers import within_budget
from orchestraty import cli, config, together
from orchestraty.coordinator.record import Record
from orchestraty.know import digest, mergeplan, merges
from orchestraty.rules.overlap import Finding
from test_branches import TEAM_OPEN, TEST_CHARGE, World, change, teammates  # noqa: F401
from test_cloud import BROKEN, agent, fetch, origin, turn_on  # noqa: F401  (fixtures)
from test_review import sample_world

NS = 1_000_000_000
ZONE = timezone(timedelta(hours=5, minutes=30))


@pytest.fixture
def state(state_root):
    from orchestraty.paths import State
    return State(str(state_root))


@pytest.fixture
def world(state, repo, git, monkeypatch):
    monkeypatch.setattr(mergeplan, "ZONE", ZONE)
    return World(state, repo, git, monkeypatch)


def uses(world, changer, user, symbol, file, rule="O3"):
    """An open finding: a file the session `user` is changing uses what `changer` broke (O3) or removed (O4)."""
    f = Finding(f"{rule}|{symbol}|{changer}|{user}|{file}", rule, "strong", tuple(sorted((changer, user))),
                changer=changer, receiver=user, symbol=symbol, file=file)
    with closing(Record(world.state.record)) as rec:
        rec.put_finding(world.rid, f, time.time_ns())


def overlap(world, a, b, file):
    f = Finding(f"O1|{file}|{a}|{b}", "O1", "weak", tuple(sorted((a, b))), file=file)
    with closing(Record(world.state.record)) as rec:
        rec.put_finding(world.rid, f, time.time_ns())


def ready(world, sid, branch, ts):
    with closing(Record(world.state.record)) as rec:
        rec.db.execute("INSERT INTO changes (ts, kind, session_id, finding_key, ref) VALUES (?, ?, ?, ?, NULL)",
                       (ts, merges.READY, sid, json.dumps({"branch": branch, "commit": "", "how": "pushed"})))
        rec.db.commit()


def made(world):
    return mergeplan.collect(world.state, str(world.repo), now=1_800_000_000)


def order(data):
    return [[b["name"] for b in s["branches"]] for s in data["steps"]]


def chain(world):
    """z-pay breaks charge(), which m-bill uses; m-bill breaks bill(), which a-ship uses. A test calls charge()."""
    world.commit({"tests/test_charge.py": TEST_CHARGE})
    world.branch("z-pay", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    world.branch("m-bill", {"c.py": "from a import charge\n\n\ndef bill(total):\n    return charge(total)\n"},
                 symbols=[change("c.py::bill")])
    world.branch("a-ship", {"d.py": "from c import bill\n\n\ndef ship():\n    return bill(3)\n"},
                 symbols=[change("d.py::ship", "compatible", kind="added")])
    uses(world, "S-z-pay", "S-m-bill", "a.py::charge", "c.py")
    uses(world, "S-m-bill", "S-a-ship", "c.py::bill", "d.py")


# --------------------------------------------------------------------------------------- #
# The order
# --------------------------------------------------------------------------------------- #
CHAIN = """\
Merge plan for repo, into main: 3 open branches in 3 steps. It advises; you merge.

1. z-pay (Claude Code)
   changes 1 file: a.py
     charge in a.py: breaking (parameter currency removed), used by b.py::pay and tests/test_charge.py::test_charge
   then run your tests, at least tests/test_charge.py: they call what it changes
   then update m-bill before it merges: it uses charge in a.py, which z-pay changes

2. m-bill (Claude Code)
   changes 1 file: c.py
     bill in c.py: breaking (parameter currency removed), used by nothing here
   then run your tests (no test calls what it changes)
   then update a-ship before it merges: it uses bill in c.py, which m-bill changes

3. a-ship (Claude Code)
   changes 1 file: d.py
   then run your tests (no test calls what it changes)
"""


def test_a_chain_goes_in_the_order_its_branches_use_each_other(world):
    chain(world)
    data = made(world)
    assert order(data) == [["z-pay"], ["m-bill"], ["a-ship"]]                # not by name
    assert mergeplan.render(data) == CHAIN
    first = data["steps"][0]
    assert first["check"] == {"together": False, "command": "", "test_files": ["tests/test_charge.py"]}
    assert first["update"] == [{"key": "local:m-bill", "name": "m-bill",
                                "why": [{"of": {"key": "local:z-pay", "name": "z-pay"}, "uses": ["a.py::charge"],
                                         "based_on": False}]}]
    [b] = first["branches"]
    assert b["contracts"] == [{"symbol": "a.py::charge", "kind": "modified", "contract": "breaking",
                               "reasons": ["parameter currency removed"],
                               "used_by": ["b.py::pay", "tests/test_charge.py::test_charge"]}]
    assert mergeplan.render_short(data) == "1. z-pay\n2. m-bill\n3. a-ship\n"


def test_a_stack_merges_its_parent_first(world):
    world.branch("feat-base", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    world.branch("aa-top", {"e.py": "x = 1\n"}, start="feat-base")
    data = made(world)
    assert order(data) == [["feat-base"], ["aa-top"]]
    assert data["steps"][1]["branches"][0]["parent"] == {"key": "local:feat-base", "name": "feat-base"}
    assert data["steps"][0]["update"] == [{"key": "local:aa-top", "name": "aa-top", "why": [
        {"of": {"key": "local:feat-base", "name": "feat-base"}, "uses": [], "based_on": True}]}]
    assert "   then update aa-top before it merges: it is based on feat-base" in mergeplan.render(data).splitlines()


def test_a_cycle_is_one_step(world):
    world.branch("x-one", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    world.branch("y-two", {"b.py": "from a import charge\n\n\ndef pay(n):\n    return charge(n)\n"},
                 symbols=[change("b.py::pay")])
    world.branch("w-zero", {"z.txt": "z\n"})
    uses(world, "S-x-one", "S-y-two", "a.py::charge", "b.py")
    uses(world, "S-y-two", "S-x-one", "b.py::pay", "a.py")
    data = made(world)
    assert order(data) == [["w-zero"], ["x-one", "y-two"]]
    step = data["steps"][1]
    assert step["together"] and [w["name"] for w in step["why_together"]] == ["y-two", "x-one"]
    text = mergeplan.render(data)
    assert ("2. x-one and y-two, together: y-two uses charge in a.py, which x-one changes; x-one uses pay in b.py, "
            "which y-two changes. Merge them together, or agree first.") in text
    assert "   x-one changes 1 file: a.py" in text and "   y-two changes 1 file: b.py" in text
    assert mergeplan.short_lines(data) == ["1. w-zero", "2. x-one, together with y-two (or agree first)",
                                           "2. y-two, together with x-one (or agree first)"]


def test_independent_branches_fewer_overlaps_then_ready_earlier_then_by_name(world):
    for name, path in (("c-three", "c3.txt"), ("b-two", "b2.txt"), ("a-one", "a1.txt"), ("d-four", "d4.txt")):
        world.branch(name, {path: name + "\n"})
    overlap(world, "S-a-one", "S-b-two", "shared.txt")
    ready(world, "S-b-two", "b-two", 1_700_000_100 * NS)
    ready(world, "S-a-one", "a-one", 1_700_000_200 * NS)
    data = made(world)
    assert order(data) == [["c-three"], ["d-four"], ["b-two"], ["a-one"]]
    assert [s["branches"][0]["overlaps"] for s in data["steps"]] == [0, 0, 1, 1]
    assert data["steps"][2]["branches"][0]["ready"] == "2023-11-14T22:15:00Z"
    assert "3. b-two (Claude Code; ready Wed 15 Nov 03:45)" in mergeplan.render(data)


def test_a_teammates_branch_takes_its_place(state, repo, origin, agent, world):  # noqa: F811
    teammates(state, repo, agent, world)
    world.branch("feat-use", {"f.py": "from a import charge\n\n\ndef use():\n    return charge(1, 'EUR')\n"})
    uses(world, TEAM_OPEN, "S-feat-use", "a.py::charge", "f.py")
    data = made(world)
    assert order(data) == [["asha's feat/refunds"], ["feat-use"]]
    team = data["steps"][0]["branches"][0]
    assert (team["kind"], team["key"], team["branch"]) == ("team", TEAM_OPEN, "origin/feat/refunds")
    text = mergeplan.render(data)
    assert "1. asha's feat/refunds (a teammate's: Codex)" in text
    assert "   then update feat-use before it merges: it uses charge in a.py, which asha's feat/refunds changes" in text


def test_the_together_check_when_it_is_on(world):
    chain(world)
    together.save_settings(world.state, world.common_dir, on=True, command="pytest -q")
    data = made(world)
    assert data["together"] == {"on": True, "command": "pytest -q"}
    assert data["steps"][0]["check"] == {"together": True, "command": "pytest -q",
                                         "test_files": ["tests/test_charge.py"]}
    assert "   then run `pytest -q`, the together check's command for this repository" in mergeplan.render(data)
    together.save_settings(world.state, world.common_dir, on=False)
    off = made(world)
    assert off["together"] == {"on": False, "command": ""} and not off["steps"][0]["check"]["together"]


def test_a_merged_branch_is_left_out(world, git):
    chain(world)
    git(world.repo, "merge", "-q", "--no-ff", "-m", "merged", "a-ship")
    data = made(world)
    assert order(data) == [["z-pay"], ["m-bill"]]
    assert data["steps"][1]["update"] == []                                 # a-ship is in: nothing to update


def test_no_open_branch_and_one_that_cannot_be_read(world):
    data = made(world)
    assert data["steps"] == [] and mergeplan.render(data) == "No open branches in repo: nothing to merge into main.\n"


# --------------------------------------------------------------------------------------- #
# The commands
# --------------------------------------------------------------------------------------- #
MERGE_ORDER = """\
repo  ({common_dir})
  merge session S-m-bill first: session S-a-ship uses bill in c.py, which session S-m-bill changed.
  merge session S-z-pay first: session S-m-bill uses charge in a.py, which session S-z-pay changed.
"""


def test_orch_merge_order_keeps_its_output(world, capsys):
    chain(world)
    config.watch(world.state, world.common_dir)
    assert cli.main(["merge-order"]) == 0
    assert capsys.readouterr().out == MERGE_ORDER.format(common_dir=world.common_dir)


def test_orch_merge_plan_prints_text_short_or_json(world, capsys, monkeypatch):
    chain(world)
    assert cli.main(["merge-plan", "--repo", str(world.repo)]) == 0
    assert capsys.readouterr().out == CHAIN
    assert cli.main(["merge-plan", "--repo", str(world.repo), "--short"]) == 0
    assert capsys.readouterr().out == "1. z-pay\n2. m-bill\n3. a-ship\n"
    assert cli.main(["merge-plan", "--repo", str(world.repo), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == mergeplan.PLAN_SCHEMA == 1 and data["branches"] == 3 and data["as_of"].endswith("Z")
    monkeypatch.chdir(world.repo)
    assert cli.main(["merge-plan", "--short"]) == 0                         # the repository you are in
    assert capsys.readouterr().out.startswith("1. z-pay\n")


def test_it_merges_nothing_and_runs_nothing_but_git(world, monkeypatch):
    chain(world)
    before = world.git(world.repo, "for-each-ref", "--format=%(refname) %(objectname)")
    import subprocess
    real = subprocess.run

    def only_git(argv, *args, **kwargs):
        assert Path(argv[0]).name.lower().startswith("git"), argv
        return real(argv, *args, **kwargs)
    monkeypatch.setattr(subprocess, "run", only_git)
    made(world)
    assert world.git(world.repo, "for-each-ref", "--format=%(refname) %(objectname)") == before


def test_orch_merge_plan_refuses_what_it_cannot_read(state, tmp_path, capsys):
    assert cli.main(["merge-plan", "--repo", str(tmp_path / "nowhere")]) != 0
    assert "is not a folder" in capsys.readouterr().err


# --------------------------------------------------------------------------------------- #
# The digest
# --------------------------------------------------------------------------------------- #
def test_the_digest_gives_the_plan_when_two_or_more_branches_are_open(world):
    chain(world)
    config.watch(world.state, world.common_dir)
    made = digest.make(world.state, repo=str(world.repo))
    section = made.data["repositories"][0]["sections"]["merge_plan"]
    assert section == {"branches": 3, "items": [
        {"step": 1, "key": "local:z-pay", "name": "z-pay", "kind": "local", "together_with": []},
        {"step": 2, "key": "local:m-bill", "name": "m-bill", "kind": "local", "together_with": []},
        {"step": 3, "key": "local:a-ship", "name": "a-ship", "kind": "local", "together_with": []}]}
    assert "  merge plan for 3 open branches:\n    1. z-pay\n    2. m-bill\n    3. a-ship\n" in made.text()
    assert "**merge plan for 3 open branches**\n\n- 1. `z-pay`\n- 2. `m-bill`\n- 3. `a-ship`" in made.markdown()


def test_the_digest_says_nothing_of_one_open_branch(state, repo, git, monkeypatch):
    w = World(state, repo, git, monkeypatch)
    w.branch("only", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    config.watch(state, w.common_dir)
    made = digest.make(state, repo=str(repo))
    assert made.data["repositories"][0]["sections"]["merge_plan"] == {"branches": 0, "items": []}
    assert "merge plan" not in made.text()


def test_a_cycle_in_the_digest(world):
    world.branch("x-one", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    world.branch("y-two", {"b.py": "def pay(n):\n    return n\n"}, symbols=[change("b.py::pay")])
    uses(world, "S-x-one", "S-y-two", "a.py::charge", "b.py")
    uses(world, "S-y-two", "S-x-one", "b.py::pay", "a.py")
    config.watch(world.state, world.common_dir)
    text = digest.make(world.state, repo=str(world.repo)).text()
    assert ("    1. x-one, together with y-two (or agree first)\n    1. y-two, together with x-one (or agree first)\n"
            in text)


# --------------------------------------------------------------------------------------- #
# The budget
# --------------------------------------------------------------------------------------- #
@pytest.mark.heavy
def test_ten_open_branches_are_planned_within_two_seconds(state, tmp_path, git, monkeypatch, capsys):
    w = sample_world(state, tmp_path, git, monkeypatch)

    def measure():
        shutil.rmtree(Path(state.root) / "engine", ignore_errors=True)       # the first run builds the index
        times = []
        for _ in range(3):
            start = time.perf_counter()
            code = cli.main(["merge-plan", "--repo", str(w.repo), "--json"])
            times.append((time.perf_counter() - start) * 1000)
            data = json.loads(capsys.readouterr().out)
            assert code == 0 and data["branches"] == 10
        return max(times), 2000.0, ", ".join(f"{t:.0f} ms" for t in times)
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


def test_the_user_page_names_every_field_the_json_gives(state, repo, origin, world):  # noqa: F811
    turn_on(state, repo)
    fetch(state, repo)                                                      # the shadow, with the default branch
    chain(world)
    world.branch("zz-docs", {"docs.md": "x\n"}, start="z-pay")              # stacked on z-pay
    world.branch("x-one", {"x.py": "def x(n):\n    return n\n"}, symbols=[change("x.py::x")])
    world.branch("y-two", {"y.py": "def y(n):\n    return n\n"}, symbols=[change("y.py::y")])
    uses(world, "S-x-one", "S-y-two", "x.py::x", "y.py")
    uses(world, "S-y-two", "S-x-one", "y.py::y", "x.py")
    world.team(TEAM_OPEN, "feat/gone", "d" * 40, world.git(repo, "rev-parse", "main"))   # its tip cannot be read
    together.save_settings(state, world.common_dir, on=True, command="pytest -q")
    data = made(world)

    def keys(items):
        return set().union(*(set(x) for x in items))
    steps = data["steps"]
    bs = [b for s in steps for b in s["branches"]]
    named = [b["parent"] for b in bs if b["parent"]] + [w["of"] for s in steps for w in s["why_together"]] + [
        w["of"] for s in steps for u in s["update"] for w in u["why"]]
    seen = {"Top level": set(data), "The repository": set(data["repository"]), "A default branch": keys(data["defaults"]),
            "The together check": set(data["together"]), "A step": keys(steps),
            "Why they go together": keys(w for s in steps for w in s["why_together"]), "A branch": keys(bs),
            "A branch it names": keys(named), "A file": keys(f for b in bs for f in b["files"]),
            "A contract change": keys(c for b in bs for c in b["contracts"]),
            "The check after it": keys(s["check"] for s in steps),
            "A branch to update": keys(u for s in steps for u in s["update"]),
            "Why it updates": keys(w for s in steps for u in s["update"] for w in u["why"]),
            "A branch not read": keys(data["unread"])}
    page = documented("merge-plan.md")
    for heading, fields in seen.items():
        assert fields and set(page.get(heading, [])) == fields, heading
    assert set(page) == set(seen)
