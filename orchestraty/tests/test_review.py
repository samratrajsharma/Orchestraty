"""orch review: a repository's open branches (know/branches.py, whose own tests are in
test_branches.py), highest review risk first, each with the facts that put it there. The risk is
a fixed formula of facts about code, never about people; ties go to the oldest last change, then
the name."""
import json
import os
import re
import shutil
import time
from pathlib import Path

import pytest

from helpers import within_budget
from orchestraty import cli
from orchestraty.coordinator.cloud import session_id as cloud_id
from orchestraty.know import review
from test_branches import (A2, C2, C3, SECRET, TEAM_OPEN, TEST_CHARGE, World, by_name, change, lines,  # noqa: F401
                           state, teammates, world)
from test_cloud import BROKEN, agent, fetch, origin, turn_on  # noqa: F401  (fixtures)

TOP = Path(__file__).resolve().parents[2]
SAMPLE = TOP / "engine" / "sample_repo"


def ranked(world):
    return review.collect(world.state, str(world.repo))


def order(world):
    return [b["name"] for b in ranked(world)["branches"]]


def parts(b):
    """{fact: (count, points)} of the facts that count for a branch."""
    return {p["fact"]: (p["count"], p["points"]) for p in b["parts"] if p["count"]}


def output(capsys, *args):
    capsys.readouterr()
    code = cli.main(["review", *args])
    got = capsys.readouterr()
    return code, got.out, got.err


# ------------------------------------------------------------------------------- one fact at a time

def test_a_breaking_change_ranks_above_one_that_keeps_its_callers_working(world):
    world.branch("a-body", {"a.py": "def charge(amount, currency):\n    return amount * 1\n"},
                 symbols=[change("a.py::charge", "none")])
    world.branch("b-break", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    data = ranked(world)
    assert [b["name"] for b in data["branches"]] == ["b-break", "a-body"]
    first, second = data["branches"]
    assert first["why"] == "1 breaking change with 1 caller; 1 changed function no test calls"
    assert parts(first) == {"breaking": (1, 10), "breaking_callers": (1, 2), "untested": (1, 4)}
    assert (first["risk"], second["risk"]) == (16, 5)
    assert second["why"] == "1 changed function no test calls; 1 caller of the other code it changes"


def test_of_two_breaking_changes_the_one_with_more_callers_ranks_first(world):
    world.commit({"a.py": A2, "c.py": C3})        # charge: pay, bill and bill_more call it; refund: give_back
    world.branch("a-refund", {"a.py": A2.replace("refund(amount)", "refund(amount, why)")},
                 symbols=[change("a.py::refund")])
    world.branch("b-charge", {"a.py": A2.replace("charge(amount, currency)", "charge(amount)")},
                 symbols=[change("a.py::charge")])
    data = ranked(world)
    assert [b["name"] for b in data["branches"]] == ["b-charge", "a-refund"]
    assert [b["why"].split("; ")[0] for b in data["branches"]] == ["1 breaking change with 3 callers",
                                                                   "1 breaking change with 1 caller"]
    assert [b["risk"] for b in data["branches"]] == [10 + 3 * 2 + 4, 10 + 2 + 4]


def test_a_changed_function_no_test_calls_ranks_above_a_tested_one(world):
    world.commit({"a.py": A2, "c.py": C2, "tests/test_a.py": TEST_CHARGE})   # charge: pay and a test; refund: two
    world.branch("a-charge", {"a.py": A2.replace("currency):", "currency, tax=0):")},
                 symbols=[change("a.py::charge", "compatible")])
    world.branch("b-refund", {"a.py": A2.replace("refund(amount)", "refund(amount, why='')")},
                 symbols=[change("a.py::refund", "compatible")])
    data = ranked(world)
    assert [b["name"] for b in data["branches"]] == ["b-refund", "a-charge"]
    first, second = data["branches"]
    assert (first["untested"], second["untested"]) == (["a.py::refund"], [])
    assert first["symbols"][0]["callers"] == second["symbols"][0]["callers"] == 2
    assert (first["symbols"][0]["tests"], second["symbols"][0]["tests"]) == (0, 1)
    assert first["why"] == "1 changed function no test calls; 2 callers of the other code it changes"
    assert second["why"] == "2 callers of the other code it changes"


def test_a_removed_function_counts_as_breaking_and_never_as_untested(world):
    world.commit({"a.py": A2, "c.py": C2})
    world.branch("drop-refund", {"a.py": A2.split("\n\n\ndef refund")[0] + "\n"},
                 symbols=[change("a.py::refund", "breaking", kind="removed")])
    (b,) = ranked(world)["branches"]
    assert (b["untested"], b["why"], b["risk"]) == ([], "1 breaking change with 2 callers", 10 + 2 * 2)


def test_findings_shared_with_other_open_branches_count_by_their_strength(world):
    world.session("S-main", "main", world.git(world.repo, "rev-parse", "main"))
    for name in ("a-weak", "b-strong", "c-both", "d-medium"):
        world.branch(name, {f"{name}.txt": "one line\n"})
    world.finding("O3", "strong", ("S-b-strong", "S-c-both"), symbol="a.py::charge", file="b.py")
    world.finding("O1", "weak", ("S-c-both", "S-a-weak"), file="b.py")
    world.finding("O2", "medium", ("S-a-weak", "S-d-medium"), symbol="a.py::charge")
    world.finding("O6", "strong", ("S-d-medium",), symbol="a.py::charge")             # one branch alone
    world.finding("O3", "strong", ("S-b-strong", "S-main"), symbol="a.py::charge", file="b.py")   # not an open branch
    data = ranked(world)
    assert [(b["name"], b["risk"]) for b in data["branches"]] == [("c-both", 7), ("b-strong", 6), ("a-weak", 4),
                                                                   ("d-medium", 3)]
    both = data["branches"][0]
    assert both["why"] == "overlaps a-weak on b.py (weak); overlaps b-strong on charge() (strong)"
    assert parts(both) == {"shared_strong": (1, 6), "shared_weak": (1, 1)}
    assert [(f["rule"], f["with"]) for f in both["shared"]] == [
        ("O1", [{"key": "local:a-weak", "name": "a-weak"}]), ("O3", [{"key": "local:b-strong", "name": "b-strong"}])]


def test_a_bigger_branch_ranks_above_a_smaller_one(world):
    world.branch("a-small", {"small.txt": lines(10)})
    world.branch("b-big", {"big.txt": lines(250)})
    data = ranked(world)
    assert [(b["name"], b["risk"]) for b in data["branches"]] == [("b-big", 2), ("a-small", 0)]
    big, small = data["branches"]
    assert (big["size"], big["why"]) == ({"files": 1, "added": 250, "removed": 0}, "250 lines changed")
    assert small["why"] == "nothing the formula counts: no breaking change, shared finding or untested function"


def test_ties_go_to_the_oldest_last_change_then_by_name(world):
    world.branch("m-oldest", {"m.txt": "m\n"})
    at = world.clock
    world.branch("z-same", {"z.txt": "z\n"})
    world.clock = at                                  # a-same's commit gets the same time as z-same's
    world.branch("a-same", {"a.txt": "a\n"})
    data = ranked(world)
    assert [b["name"] for b in data["branches"]] == ["m-oldest", "a-same", "z-same"]
    assert {b["risk"] for b in data["branches"]} == {0}
    assert [b["last_change"] for b in data["branches"]] == [
        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) for t in (at, at + 60, at + 60)]


def test_a_branch_others_are_based_on_ranks_higher_and_theirs_says_to_review_it_first(world, capsys):
    world.branch("feat-base", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    world.branch("feat-top", {"notes.txt": "three\nshort\nlines\n"}, start="feat-base")
    data = ranked(world)
    assert [b["name"] for b in data["branches"]] == ["feat-base", "feat-top"]
    parent, top = data["branches"]
    assert (top["parent"], top["children"]) == ({"key": "local:feat-base", "name": "feat-base"}, [])
    assert (parent["parent"], parent["children"]) == (None, [{"key": "local:feat-top", "name": "feat-top"}])
    assert parts(parent)["based_on_it"] == (1, 5) and parent["risk"] == 10 + 2 + 4 + 5
    assert parent["why"] == "1 breaking change with 1 caller; 1 changed function no test calls; feat-top is based on it"
    code, out, _ = output(capsys, "--repo", str(world.repo))
    assert code == 0 and "   based on feat-base: review that first\n" in out
    assert out.index("1. feat-base  risk 21") < out.index("2. feat-top  risk 0")


# ------------------------------------------------------------------------------- what it says

def test_with_no_open_branch_it_says_so(world, capsys):
    world.session("S-main", "main", world.git(world.repo, "rev-parse", "main"), {"a.py": "M"},
                  [change("a.py::charge")])
    world.branch("no-work", {})
    code, out, _ = output(capsys, "--repo", str(world.repo))
    assert (code, out) == (0, "No open branches in repo: no session's branch has work that is not on main yet.\n")


def test_a_teammates_branch_is_named_by_person_and_branch_and_never_shows_its_task_line(  # noqa: F811
        state, repo, origin, agent, world, capsys):
    teammates(state, repo, agent, world)
    world.branch("feat-mine", {"b.py": "from a import charge\n\n\ndef pay():\n    return charge(9, 'EUR')\n"},
                 symbols=[change("b.py::pay", "none")])
    world.finding("O3", "strong", ("S-feat-mine", TEAM_OPEN), symbol="a.py::charge", file="b.py")
    got = by_name(ranked(world))
    assert sorted(got) == ["asha's feat/refunds", "feat-mine"]
    assert got["feat-mine"]["why"].startswith("overlaps asha's feat/refunds on charge() (strong)")
    code, text, _ = output(capsys, "--repo", str(repo))
    assert code == 0 and "asha's feat/refunds  risk" in text and "a teammate's branch (Codex)" in text
    code, raw, _ = output(capsys, "--repo", str(repo), "--json")
    assert code == 0 and json.loads(raw)["branches"]
    for out in (text, raw):
        assert SECRET not in out and "PAY-7" not in out and '"people"' not in out


def test_a_cloud_agents_branch_says_so(state, repo, origin, agent, world, capsys):  # noqa: F811
    turn_on(state, repo)
    agent("claude/drop-currency", {"a.py": BROKEN})
    fetch(state, repo)
    sid = cloud_id(world.common_dir, "origin", "claude/drop-currency")
    world.session(sid, "origin/claude/drop-currency", world.git(repo, "rev-parse", "main"), {"a.py": "M"},
                  [change("a.py::charge")], agent="cloud", live=True)
    code, out, _ = output(capsys, "--repo", str(repo))
    assert code == 0 and "1. origin/claude/drop-currency  risk 16\n" in out and "; a cloud agent's branch\n" in out


def test_a_branch_whose_tip_cannot_be_read_is_named_at_the_end(state, repo, origin, world, capsys):  # noqa: F811
    turn_on(state, repo)
    fetch(state, repo)
    world.branch("feat-x", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    world.team(TEAM_OPEN, "feat/gone", "d" * 40, world.git(repo, "rev-parse", "main"))
    code, out, _ = output(capsys, "--repo", str(repo))
    assert code == 0 and "1. feat-x  risk 16" in out
    assert out.endswith(review.FORMULA_LINE + "\nNot read: asha's feat/gone (its tip cannot be read).\n")


def test_the_json_carries_a_schema_utc_times_and_the_formula(world, capsys):
    world.branch("feat-x", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    code, raw, _ = output(capsys, "--repo", str(world.repo), "--json")
    data = json.loads(raw)
    assert code == 0 and data["schema"] == review.REVIEW_SCHEMA == 1
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", data["as_of"])
    assert data["formula"] == [{"fact": f, "points": p, "for": w} for f, p, w in review.FORMULA]
    assert data["defaults"] == [{"name": "main", "commit": world.git(world.repo, "rev-parse", "main")}]
    assert data["branches"][0]["last_change"] == time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(world.clock))
    assert data["repository"] == {"name": "repo", "common_dir": os.path.normpath(world.common_dir)}


def test_the_text_gives_each_branch_its_facts_and_ends_with_the_formula(world, capsys):
    world.branch("feat-x", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    code, out, _ = output(capsys, "--repo", str(world.repo))
    assert code == 0
    head, gap, first, why, facts, blank, formula = out.splitlines()
    assert (head, gap) == ("Open branches in repo, highest review risk first (the default branch: main):", "")
    assert first == "1. feat-x  risk 16"
    assert why == "   1 breaking change with 1 caller; 1 changed function no test calls"
    assert re.fullmatch(r"   tip [0-9a-f]{8}, base [0-9a-f]{8}; 1 file, \+1 -1 lines; last change "
                        r"\d{4}-\d\d-\d\d \d\d:\d\d; Claude Code \(1 session\)", facts)
    assert (blank, formula) == ("", review.FORMULA_LINE)


def test_it_names_branches_and_never_authors(world, capsys):
    world.branch("feat-x", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    for args in ([], ["--json"]):
        code, out, _ = output(capsys, "--repo", str(world.repo), *args)
        assert code == 0 and "feat-x" in out
        assert "t@example.com" not in out and "Test" not in out
        assert not re.search(r'"(author|email|people|person)', out)


def test_it_refuses_a_folder_it_cannot_review(state, tmp_path, git, capsys):
    plain, other = tmp_path / "plain", tmp_path / "other"
    plain.mkdir()
    other.mkdir()
    git(other, "init", "-q")
    for folder, said in ((tmp_path / "missing", "is not a folder"), (plain, "is in no git repository"),
                         (other, "the record has no session in other")):
        code, out, err = output(capsys, "--repo", str(folder))
        assert (code, out) == (2, "") and err.startswith("orch review: ") and said in err


# ------------------------------------------------------------------------------- the user page

DOCS = TOP / "orchestraty" / "docs"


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


def test_the_user_page_gives_the_formula_and_every_field_the_json_gives(world, capsys):
    world.branch("feat-a", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    world.branch("feat-b", {"b.txt": "b\n"}, start="feat-a")
    world.finding("O1", "weak", ("S-feat-a", "S-feat-b"), file="a.py")
    data = json.loads(output(capsys, "--repo", str(world.repo), "--json")[1])
    data["unread"] = [{"name": "feat-z", "why": "its tip cannot be read"}]          # as when a tip is gone
    seen = {"Top level": set(data), "A default branch": set(data["defaults"][0]),
            "A formula entry": set(data["formula"][0]), "A branch": set(), "A part": set(), "Its size": set(),
            "A file": set(), "A symbol": set(), "A shared finding": set(), "Another branch": set(),
            "A branch not read": set(data["unread"][0])}
    for b in data["branches"]:
        seen["A branch"] |= set(b)
        seen["Its size"] |= set(b["size"])
        for name, items in (("A part", b["parts"]), ("A file", b["files"]), ("A symbol", b["symbols"]),
                            ("A shared finding", b["shared"]), ("Another branch", b["children"])):
            for item in items:
                seen[name] |= set(item)
        for f in b["shared"]:
            for other in f["with"]:
                seen["Another branch"] |= set(other)
    page = documented("review.md")
    for heading, fields in seen.items():
        assert fields and set(page.get(heading, [])) == fields, heading
    assert page["The formula"] == [fact for fact, _, _ in review.FORMULA]
    text = (DOCS / "review.md").read_text(encoding="utf-8")
    for fact, points, words in review.FORMULA:
        assert f"| `{fact}` | {points} | {words} |" in text, fact


# ------------------------------------------------------------------------------- the budget

def sample_world(state, tmp_path, git, monkeypatch):
    """A copy of the engine's sample repository with ten open branches, one stacked on another,
    each with a session whose changes the record has, and findings between some of them."""
    path = tmp_path / "sample"
    shutil.copytree(SAMPLE, path)
    git(path, "init", "-q")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "base")
    w = World(state, path, git, monkeypatch)
    read = {name: (path / name).read_text(encoding="utf-8") for name in ("data.py", "losses.py", "model.py",
                                                                         "infer.py", "api.py", "train.py")}

    def edit(name, old, new):
        assert old in read[name]
        return {name: read[name].replace(old, new)}
    w.branch("prep-size", edit("data.py", "def preprocess(image):", "def preprocess(image, size):"),
             symbols=[change("data.py::preprocess")])
    w.branch("load-mode", edit("data.py", "def load_image(path):", "def load_image(path, mode):"),
             symbols=[change("data.py::load_image")])
    w.branch("focal-alpha", edit("losses.py", "gamma=2.0):", "gamma=2.0, alpha=0.25):"),
             symbols=[change("losses.py::focal_loss", "compatible")])
    w.branch("ce-weights", edit("losses.py", "def cross_entropy(preds, targets):",
                                "def cross_entropy(preds, targets, weights):"),
             symbols=[change("losses.py::cross_entropy")])
    w.branch("predict-batch", edit("model.py", "def predict(self, image_tensor):",
                                   "def predict(self, image_tensor, n):"),
             symbols=[change("model.py::Detector.predict")])
    post = w.branch("post-threshold", edit("infer.py", "def postprocess(boxes):", "def postprocess(boxes, at=0.5):"),
                    symbols=[change("infer.py::postprocess", "compatible")])
    w.branch("api-health", {"api.py": read["api.py"] + "\n\ndef health():\n    return 'ok'\n"},
             symbols=[change("api.py::health", "compatible", kind="added")])
    w.branch("train-schedule", edit("train.py", "lr=1e-4):", "lr=1e-4, schedule=None):"),
             symbols=[change("train.py::train", "compatible")])
    w.branch("readme", {"README.md": lines(120)})
    w.git(path, "checkout", "-q", "post-threshold")
    w.git(path, "checkout", "-q", "-b", "post-more")
    w.commit({"tests/test_infer.py": "from infer import postprocess\n\n\ndef test_post():\n"
                                     "    assert postprocess([]) == []\n"}, "post-more")
    w.git(path, "checkout", "-q", "main")
    w.session("S-post-more", "post-more", post, {"tests/test_infer.py": "A"},
              [change("tests/test_infer.py::test_post", "compatible", kind="added")])
    w.finding("O1", "weak", ("S-prep-size", "S-load-mode"), file="data.py")
    w.finding("O3", "strong", ("S-predict-batch", "S-post-threshold"), symbol="model.py::Detector.predict",
              file="infer.py")
    w.finding("O2", "medium", ("S-focal-alpha", "S-ce-weights"), symbol="losses.py::focal_loss")
    return w


@pytest.mark.heavy
def test_ten_open_branches_of_the_sample_repository_are_ranked_within_two_seconds(state, tmp_path, git,
                                                                                    monkeypatch, capsys):
    w = sample_world(state, tmp_path, git, monkeypatch)
    data = ranked(w)
    assert len(data["branches"]) == 10 and data["unread"] == []
    got = by_name(data)
    assert got["post-more"]["parent"]["name"] == "post-threshold"
    assert got["prep-size"]["symbols"][0]["callers"] == 2
    assert got["focal-alpha"]["untested"] == ["losses.py::focal_loss"]

    def measure():
        shutil.rmtree(Path(state.root) / "engine", ignore_errors=True)       # the first run builds the index
        times = []
        for _ in range(3):
            start = time.perf_counter()
            code = cli.main(["review", "--repo", str(w.repo), "--json"])
            times.append((time.perf_counter() - start) * 1000)
            assert code == 0 and len(json.loads(capsys.readouterr().out)["branches"]) == 10
        return max(times), 2000.0, ", ".join(f"{t:.0f} ms" for t in times)
    within_budget(measure)
