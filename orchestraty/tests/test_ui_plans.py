"""orch ui's Review, Merge plan and Digest views: ui/plans.py's GET /api/review, /api/merge-plan and
/api/digest?day=, and the page's know-plans.js and know-plans.css."""
import json
import os
import re
import shutil
import subprocess
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest

from orchestraty import config, together
from orchestraty.coordinator.record import Record
from orchestraty.know import digest, mergeplan, review
from orchestraty.ui import data, plans, server as ui_server
from test_branches import World, change
from test_cloud import BROKEN
from test_digest import DAY, MORNING, SECRETS, ZONE, busy_day, fingerprint
from test_mergeplan import chain, uses
from test_ui_server import STATIC, ask, srv, state  # noqa: F401  (fixtures)

STAMP = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"
NOTHING = {"together": False, "command": "", "test_files": []}


@pytest.fixture
def world(state, repo, git, monkeypatch):
    """conftest's repository, watched, as test_branches' World keeps it in the record."""
    w = World(state, repo, git, monkeypatch)
    config.watch(state, w.common_dir)
    return w


@pytest.fixture
def zone(monkeypatch):
    monkeypatch.setattr(digest, "ZONE", ZONE)


def get(srv, path):
    code, _, body = ask(srv, "GET", path)
    return code, json.loads(body)


def timeless(data):
    """An answer without the times it was made at, which change by the second."""
    if isinstance(data, dict):
        return {k: timeless(v) for k, v in data.items() if k != "as_of"}
    if isinstance(data, list):
        return [timeless(v) for v in data]
    return data


def order(r):
    return [[b["name"] for b in s["branches"]] for s in r["steps"]]


def cycle(world):
    """x-one and y-two each use what the other changes; w-zero shares nothing."""
    world.branch("x-one", {"a.py": BROKEN}, symbols=[change("a.py::charge")])
    world.branch("y-two", {"b.py": "from a import charge\n\n\ndef pay(n):\n    return charge(n)\n"},
                 symbols=[change("b.py::pay")])
    world.branch("w-zero", {"z.txt": "z\n"})
    uses(world, "S-x-one", "S-y-two", "a.py::charge", "b.py")
    uses(world, "S-y-two", "S-x-one", "b.py::pay", "a.py")


# ------------------------------------------------------------------------------- Review
def test_review_gives_orch_review_of_each_watched_repository(srv, world):
    chain(world)
    code, got = get(srv, "/api/review")
    assert code == 200 and got["schema"] == 1 and re.fullmatch(STAMP, got["as_of"])
    [r] = got["repositories"]
    assert timeless(r) == timeless(review.collect(world.state, str(world.repo)))      # orch review --json
    assert r["repository"] == {"name": "repo", "common_dir": world.common_dir}
    assert [(b["rank"], b["name"], b["risk"]) for b in r["branches"]] == [(1, "m-bill", 26), (2, "z-pay", 20),
                                                                           (3, "a-ship", 10)]   # not the merge order
    assert r["branches"][1]["why"] == "1 breaking change with 2 callers; overlaps m-bill on charge() (strong)"
    assert [f["points"] for f in r["formula"]] == [w for _, w, _ in review.FORMULA]


# ------------------------------------------------------------------------------- Merge plan
def test_the_merge_plan_gives_its_steps_in_order_each_with_its_check(srv, world):
    chain(world)
    code, got = get(srv, "/api/merge-plan")
    assert code == 200 and got["schema"] == 1 and re.fullmatch(STAMP, got["as_of"])
    [r] = got["repositories"]
    assert timeless(r) == timeless(mergeplan.collect(world.state, str(world.repo)))  # orch merge-plan --json
    assert order(r) == [["z-pay"], ["m-bill"], ["a-ship"]] and r["branches"] == 3
    assert [s["check"] for s in r["steps"]] == [dict(NOTHING, test_files=["tests/test_charge.py"]), NOTHING, NOTHING]
    assert [[u["name"] for u in s["update"]] for s in r["steps"]] == [["m-bill"], ["a-ship"], []]


def test_each_step_s_check_is_the_together_check_while_it_is_on(srv, world):
    chain(world)
    together.save_settings(world.state, world.common_dir, on=True, command="pytest -q")
    [r] = get(srv, "/api/merge-plan")[1]["repositories"]
    assert r["together"] == {"on": True, "command": "pytest -q"}
    assert {s["check"]["command"] for s in r["steps"]} == {"pytest -q"} and all(s["check"]["together"] for s in r["steps"])


def test_a_cycle_in_the_merge_plan_is_one_step_merged_together(srv, world):
    cycle(world)
    [r] = get(srv, "/api/merge-plan")[1]["repositories"]
    assert order(r) == [["w-zero"], ["x-one", "y-two"]] and r["branches"] == 3
    step = r["steps"][1]
    assert step["step"] == 2 and step["together"]
    assert [(w["name"], w["of"]["name"], w["uses"]) for w in step["why_together"]] == [
        ("y-two", "x-one", ["a.py::charge"]), ("x-one", "y-two", ["b.py::pay"])]
    assert step["check"] == NOTHING and step["update"] == []
    assert not r["steps"][0]["together"]


# ------------------------------------------------------------------------------- no open branch
def test_a_repository_with_no_open_branches(srv, world):
    world.branch("idle", {})                              # a session's branch with no work of its own
    [r] = get(srv, "/api/review")[1]["repositories"]
    assert r["repository"]["name"] == "repo" and r["branches"] == [] and "error" not in r
    [p] = get(srv, "/api/merge-plan")[1]["repositories"]
    assert p["steps"] == [] and p["branches"] == 0 and "error" not in p


def test_no_record_and_a_folder_project_give_no_repository(srv, state, tmp_path):
    for path in ("/api/review", "/api/merge-plan"):
        code, got = get(srv, path)
        assert code == 200 and got["schema"] == 1 and got["repositories"] == []
    assert not os.path.exists(state.record)                                         # none is made
    folder = tmp_path / "notes"
    folder.mkdir()
    config.watch(state, str(folder))
    with closing(Record(state.record)) as rec:
        rec.repo_id(str(folder))                                                    # a folder project: no branches
    assert get(srv, "/api/review")[1]["repositories"] == [] == get(srv, "/api/merge-plan")[1]["repositories"]


def test_the_repositories_are_the_dashboard_s(state, tmp_path, git):
    def made(name):
        path = tmp_path / name
        path.mkdir()
        git(path, "init", "-q")
        return str(path / ".git")
    shop, tools, gone = made("shop"), made("tools"), str(tmp_path / "gone" / ".git")
    with closing(Record(state.record)) as rec:
        for common_dir in (shop, tools):
            rec.repo_id(common_dir)
    config.watch(state, tools)
    config.watch(state, gone)                                                       # listed, never in the record
    assert plans.repositories(state) == [(tools, "tools")]                          # shop is not watched
    cfg = config.load(state)
    cfg["watch_all"] = True
    config.save(state, cfg)
    assert plans.repositories(state) == [(tools, "tools"), (shop, "shop")]          # listed first, as orch status


def test_one_repository_that_cannot_be_read_is_named_with_why(srv, world, monkeypatch):
    chain(world)

    def broken(state, folder, now=None):
        raise RuntimeError("the engine stopped")
    monkeypatch.setattr(review, "collect", broken)
    code, got = get(srv, "/api/review")
    assert code == 200 and got["repositories"] == [
        {"repository": {"name": "repo", "common_dir": world.common_dir},
         "error": "the branches of repo cannot be read (RuntimeError)"}]           # never the exception's words
    assert get(srv, "/api/merge-plan")[1]["repositories"][0]["steps"]               # the others as they are


def test_a_repository_git_refuses_is_named_with_git_s_reason(srv, state, tmp_path, git):
    bare = tmp_path / "bare.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    with closing(Record(state.record)) as rec:
        rec.repo_id(str(bare))
    config.watch(state, str(bare))
    [r] = get(srv, "/api/review")[1]["repositories"]
    assert r["repository"]["common_dir"] == str(bare) and "error" in r and r["error"]


# ------------------------------------------------------------------------------- caching, links, writing
def test_each_answer_is_cached_with_an_etag_and_never_stored(srv, world):
    chain(world)
    for path in ("/api/review", "/api/merge-plan", "/api/digest", "/api/digest?day=" + digest.today().isoformat()):
        code, headers, body = ask(srv, "GET", path)
        assert code == 200 and headers["cache-control"] == "no-store" and headers["content-security-policy"] == ui_server.CSP
        assert headers["content-type"] == "application/json; charset=utf-8"
        tag = headers["etag"]
        again, more, empty = ask(srv, "GET", path, {"If-None-Match": tag})
        assert again == 304 and empty == b"" and more["etag"] == tag, path
        assert ask(srv, "GET", path, cookie=False)[0] == 403                          # the link's cookie
        assert ask(srv, "GET", path, {"Host": "evil.example:80"})[0] == 403         # this computer only


def test_the_answers_leave_out_the_time_they_were_made_from_their_etag(world):
    chain(world)
    tag = lambda p: ui_server._etag(ui_server._dump(ui_server._without(p, ui_server.VOLATILE)), weak=True)  # noqa: E731
    for answer in (lambda now: plans.review_answer(world.state, now), lambda now: plans.plan_answer(world.state, now),
                   lambda now: plans.digest_answer(world.state, {}, now)):
        one, two = answer(1_800_000_000)[1], answer(1_800_000_007)[1]
        assert one["as_of"] != two["as_of"] and tag(one) == tag(two)


def test_nothing_is_written_and_no_finding_gets_a_number(srv, world):
    chain(world)
    world.finding("O3", "strong", ["S-z-pay", "S-m-bill"], symbol="a.py::charge", file="c.py")   # an open risk
    before, stamp = fingerprint(world.state), os.stat(world.state.record).st_mtime_ns
    for path in ("/api/review", "/api/merge-plan", "/api/digest", "/api/digest?day=2026-12-01"):
        assert ask(srv, "GET", path)[0] == 200
    assert fingerprint(world.state) == before and os.stat(world.state.record).st_mtime_ns == stamp
    assert not Path(world.state.numbers).exists()
    scratch = Path(world.state.root) / "branches"                                   # the git reads' scratch repositories
    assert not scratch.exists() or not list(scratch.iterdir())


# ------------------------------------------------------------------------------- Digest
def words(line):
    return "".join(p["text"] for p in line)


def test_the_digest_of_a_day_is_orch_digest_s_in_its_own_words(state, tmp_path, zone):
    busy_day(state, tmp_path)
    before = fingerprint(state)
    code, got = plans.digest_answer(state, {"day": DAY.isoformat()}, now=MORNING)
    assert code == 200 and got["schema"] == 1 and got["day"] == "2026-12-23" and not got["empty"]
    assert got["days"] == [(DAY + timedelta(days=1) - timedelta(days=n)).isoformat() for n in range(8)]
    assert got["title"] == "Digest of Wednesday 23 December 2026" and got["unplaced"] == 1
    made = digest.make(state, day=DAY, now=MORNING, numbered=False)
    assert timeless(got["digest"]) == timeless(made.data)                           # orch digest --day --json
    lines = []                                                                      # the words, as orch digest prints them
    for r in got["repositories"]:
        if not r["quiet"]:
            lines += ["", r["name"] + (": nothing happened." if r["nothing"] else "")]
            for s in r["sections"]:
                lines += ["  " + words(s["summary"]) + ":"] + ["    " + words(item) for item in s["items"]]
    assert lines == made.text().splitlines()[1:len(lines) + 1]
    risks = next(s for s in got["repositories"][0]["sections"] if s["name"] == "risks")
    assert [words(i) for i in risks["items"]][0].startswith("strong O4 e.py::old")   # no number
    named = [p["text"] for s in got["repositories"][0]["sections"] for p in s["summary"] + sum(s["items"], []) if p["name"]]
    assert "feat/refunds" in named and "a.py::charge -> b.py" in named              # names, shown as code
    text = json.dumps(got)
    assert not [s for s in SECRETS if s in text]                                    # no reason, report or note text
    assert fingerprint(state) == before and not Path(state.numbers).exists()        # read, never written


def test_a_day_with_no_digest_says_nothing_happened(state, tmp_path, zone):
    config.watch(state, str(tmp_path / "shop" / ".git"))
    code, got = plans.digest_answer(state, {"day": "2026-12-20"}, now=MORNING)
    assert code == 200 and got["empty"] and got["nothing"] == "Nothing happened on Sunday 20 December 2026 in shop."
    assert got["repositories"] == [{"name": "shop", "common_dir": str(tmp_path / "shop" / ".git"), "quiet": True,
                                    "nothing": False, "sections": []}]
    assert not os.path.exists(state.record)
    busy_day(state, tmp_path, name="tools")
    got = plans.digest_answer(state, {"day": "2026-12-18"}, now=MORNING)[1]       # before anything in the record
    quiet = {r["name"]: (r["quiet"], r["nothing"], [s["name"] for s in r["sections"]]) for r in got["repositories"]}
    assert not got["empty"] and quiet == {"shop": (True, False, []), "tools": (False, True, ["risks"])}


def test_the_digest_is_today_s_unless_a_day_is_asked_for(srv, state, tmp_path):
    config.watch(state, str(tmp_path / "shop" / ".git"))
    today = digest.today()
    code, got = get(srv, "/api/digest")
    assert code == 200 and got["day"] == today.isoformat() == got["days"][0] and len(got["days"]) == 8
    assert got["days"][-1] == (today - timedelta(days=7)).isoformat()
    assert get(srv, "/api/digest?day=" + got["days"][3])[1]["day"] == got["days"][3]
    for day in ("yesterday", "2026-02-30", (today + timedelta(days=1)).isoformat()):
        code, refused = get(srv, "/api/digest?day=" + day)
        assert code == 400 and refused["schema"] == 1 and refused["error"].startswith("day ")


# ------------------------------------------------------------------------------- the page
def test_the_new_files_are_served_with_the_page_s_headers_and_loaded_from_it_with_one_line_each(srv):
    for path, ctype in (("/know-plans.js", "text/javascript"), ("/know-plans.css", "text/css")):
        code, headers, body = ask(srv, "GET", path)
        assert code == 200 and headers["content-type"].startswith(ctype) and headers["cache-control"] == "no-cache"
        assert headers["content-security-policy"] == ui_server.CSP and headers["x-content-type-options"] == "nosniff"
        assert body == (STATIC / path[1:]).read_bytes()
        assert ask(srv, "GET", path, {"If-None-Match": headers["etag"]})[0] == 304
        assert ask(srv, "GET", path, cookie=False)[0] == 403
    page = (STATIC / "index.html").read_text(encoding="utf-8").splitlines()
    assert page.count('<link rel="stylesheet" href="/know-plans.css">') == 1
    assert page.count('<script src="/know-plans.js"></script>') == 1
    js = page.index('<script src="/know-plans.js"></script>')
    assert page.index('<script src="/app.js"></script>') < js and page[js + 1] == "</body>"   # after app.js: it adds to it


def test_the_new_files_keep_to_the_page_s_rules():
    js = (STATIC / "know-plans.js").read_text(encoding="utf-8")
    css = (STATIC / "know-plans.css").read_text(encoding="utf-8")
    for text in (js, css):
        assert not re.findall(r"(?:https?:)?//[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text) and "@import" not in text
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js and "style" not in js
    assert "'use strict'" in js and "fetch(" not in js and "post(" not in js     # app.js's load asks; nothing is sent
    assert set(re.findall(r"""['"](/api/[a-z-]+)""", js)) == {"/api/review", "/api/merge-plan", "/api/digest"}
    assert "url(" not in css and "font-family" not in css and "font-weight" not in css
    assert not re.findall(r"#[0-9A-Fa-f]{3,8}\b|rgba?\(|hsla?\(", css)              # app.css's colours only
    for wrapped in ("parseRoute = function", "urlsFor = function", "homeView = function"):
        assert wrapped in js
    entries = re.findall(r"\['([a-z-]+)', '([A-Za-z ]+)', '([a-z]+)', null\]", js)   # one each in the navigation
    assert [(page, text) for page, text, _ in entries] == [("review", "Review"), ("merge-plan", "Merge plan"),
                                                           ("digest", "Digest")]
    assert js.count("PAGES.push(") == 1 and all(f"  {icon}: '" in js for _, _, icon in entries)


# ------------------------------------------------------------------------------- the views, run
SCRIPT = r"""
const fs = require('node:fs')
const vm = require('node:vm')
const given = JSON.parse(fs.readFileSync(0, 'utf8'))
const context = vm.createContext({ document: { documentElement: { dataset: {} }, addEventListener () {} },
  location: { hash: given.hash }, URLSearchParams, given })
for (const file of process.argv.slice(1, 3)) vm.runInContext(fs.readFileSync(file, 'utf8'), context, { filename: file })
const BLOCK = ['div', 'p', 'li', 'ul', 'section', 'h1', 'h2', 'h3', 'details', 'summary']
context.text = (tag, attrs, ...kids) => {
  const t = kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false).join('')
  return BLOCK.includes(tag) ? '\n' + t + '\n' : t
}
const value = vm.runInContext('h = text; icon = () => ""; Object.assign(ui, given.ui);\n' + process.argv[3], context)
console.log(JSON.stringify(value === undefined ? null : value))
"""


def page(expression, ui=None, hash=""):
    """`expression`'s value on the page app.js and know-plans.js make, loaded as the browser loads
    them, with `ui` given and the address at `hash`; h() makes text, and icons are left out."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is needed to run the dashboard script")
    result = subprocess.run([node, "-e", SCRIPT, str(STATIC / "app.js"), str(STATIC / "know-plans.js"), expression],
                            input=json.dumps({"ui": ui or {}, "hash": hash}), encoding="utf-8", capture_output=True,
                            timeout=20)                     # node writes UTF-8, whatever Windows' code page
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def view(hash, ui):
    """The text of the view at `hash`, a block element on a line of its own."""
    return re.sub(r"\n+", "\n", page("ui.route = parseRoute(); homeView().join('')", ui, hash)).strip()


def shown(state):
    return {"status": data.status_payload(state)}


def test_the_three_views_join_the_navigation_and_have_their_routes():
    pages = page("PAGES.map((p) => p.slice(0, 2))")
    assert pages[-3:] == [["review", "Review"], ["merge-plan", "Merge plan"], ["digest", "Digest"]]
    assert [p[0] for p in pages[:-3]] == ["home", "projects", "sessions", "overlaps", "activity", "claims", "merge"]
    route = "[parseRoute().name, parseRoute().params.get('day')]"
    assert page(route, hash="#/merge-plan") == ["merge-plan", None]
    assert page(route, hash="#/digest?day=2026-12-20") == ["digest", "2026-12-20"]
    assert page(route, hash="#/review") == ["review", None]
    assert page(route, hash="#/nowhere") == ["home", None]                        # app.js's own routes as they were
    assert page("[parseRoute().name, parseRoute().id]", hash="#/session/S-1") == ["session", "S-1"]


def test_the_views_read_their_endpoint_through_the_page_s_cache_at_most_every_fifteen_seconds():
    ask_for = "urlsFor({ name: %r, params: new URLSearchParams(%r) }, false)"
    calls = page("[" + ", ".join([ask_for % ("review", ""), ask_for % ("review", ""), "(ui.dirty = true, " +
                                  ask_for % ("review", "") + ")"]) + "]", {"dirty": False})
    assert calls == [{"review": "/api/review"}, {}, {"review": "/api/review"}]  # again on a refresh
    assert page(ask_for % ("merge-plan", ""), {"dirty": False}) == {"plan": "/api/merge-plan"}
    assert page(ask_for % ("digest", "day=2026-12-20")) == {"digest": "/api/digest?day=2026-12-20"}
    for day in ("day=2999-01-01", "day=friday", ""):                                # a day to come, or none: today's
        assert page(ask_for % ("digest", day)) == {"digest": "/api/digest"}
    assert page(ask_for % ("home", ""))["findings"] == "/api/findings?state=all"   # app.js's own as they were


def test_the_review_view_gives_the_order_with_its_reasons(world):
    chain(world)
    got = plans.review_answer(world.state)[1]
    text = view("#/review", dict(shown(world.state), review=got))
    [r] = got["repositories"]
    for b in r["branches"]:
        assert f"\n{b['rank']}\n{b['name']}\n{b['why']}\ntip {b['tip'][:8]}, base {b['base'][:8]}; " in text
        assert f"; Claude Code (1 session)\nRisk {b['risk']}\n" in text
    assert text.index("\nm-bill\n") < text.index("\nz-pay\n") < text.index("\na-ship\n")
    assert "\nHow the risk is counted\n10 for each breaking change it makes (a removed function or class counts)\n" in text
    assert text.startswith("Review\nThe open branches, highest review risk first, with the facts that put each there. "
                           "It shows; you decide.\nCopy orch review\nrepo\n3\n")


def test_the_merge_plan_view_gives_each_step_with_its_check(world):
    chain(world)
    text = view("#/merge-plan", dict(shown(world.state), plan=plans.plan_answer(world.state)[1]))
    assert text.startswith("Merge plan\nThe order to merge the open branches in, and what to check after each step. "
                           "It advises; you merge.\nCopy orch merge-plan\nrepo\n3\nInto main: 3 open branches in 3 steps.\n")
    assert ("\n1\nz-pay\nClaude Code\nchanges 1 file: a.py\ncharge in a.py: breaking (parameter currency removed), used "
            "by b.py::pay and tests/test_charge.py::test_charge\nThen run your tests, at least tests/test_charge.py: "
            "they call what it changes.\nThen update m-bill before it merges: it uses charge in a.py, which z-pay "
            "changes.\nFirst\n2\nm-bill\n") in text
    assert text.endswith("\n3\na-ship\nClaude Code\nchanges 1 file: d.py\nThen run your tests (no test calls what it "
                         "changes).")


def test_the_merge_plan_view_gives_a_cycle_as_one_step_together(world):
    cycle(world)
    text = view("#/merge-plan", dict(shown(world.state), plan=plans.plan_answer(world.state)[1]))
    assert "\nInto main: 3 open branches in 2 steps.\n1\nw-zero\n" in text
    assert ("\n2\nx-one and y-two, together\ny-two uses charge in a.py, which x-one changes; x-one uses pay in b.py, "
            "which y-two changes. Merge them together, or agree first.\nx-one changes 1 file: a.py\n") in text
    assert "\ny-two changes 1 file: b.py\n" in text
    assert text.endswith("\nThen run your tests (no test calls what it changes).\nTogether")


def test_the_views_of_a_repository_with_no_open_branches_and_of_one_not_read(world):
    ui = dict(shown(world.state), review=plans.review_answer(world.state)[1], plan=plans.plan_answer(world.state)[1])
    assert view("#/review", ui).endswith("\nrepo\n0\nNo open branches\nNo session’s branch has work that is not on main "
                                         "yet.")
    assert view("#/merge-plan", ui).endswith("\nrepo\n0\nNo open branches\nNothing to merge into main: no session’s "
                                             "branch has work that is not on it yet.")
    ui["review"]["repositories"] = [{"repository": {"name": "repo", "common_dir": world.common_dir},
                                     "error": "the branches of repo cannot be read (RuntimeError)"}]
    assert view("#/review", ui).endswith("\nCopy orch review\nrepo\nthe branches of repo cannot be read (RuntimeError)")
    assert view("#/merge-plan", shown(world.state)) == (                           # before the answer: the head only
        "Merge plan\nThe order to merge the open branches in, and what to check after each step. It advises; you "
        "merge.\nCopy orch merge-plan")


def test_the_digest_view_gives_the_day_asked_for_and_the_days_it_offers(state, tmp_path, zone):
    busy_day(state, tmp_path)
    got = plans.digest_answer(state, {"day": DAY.isoformat()}, now=MORNING)[1]
    text = view("#/digest?day=2026-12-23", dict(shown(state), digest=got))
    assert text.startswith("Digest\nOne summary of a day of the sessions’ work, in place of many pings. The same as "
                           "orch digest.\nTodayYesterday")
    assert ("\nCopy orch digest --day 2026-12-23\nDigest of Wednesday 23 December 2026, from 00:00 to 24:00, local "
            "time.\nshop\n5 sessions worked\nfix/tax (Codex), 00:15 to 11:00 (10 hours 45 minutes), still live\n") in text
    assert "\n2 risks still open now (1 strong, 1 medium)\nstrong O4 e.py::old -> f.py (removed) between" in text  # no number
    assert text.endswith("\n1 missed-note report named no session the record has.") and "#1" not in text
    today = view("#/digest", dict(shown(state), digest=got))                      # today's is asked for: not this one
    assert "Digest of" not in today and today.endswith("\nCopy orch digest --day 2026-12-24")


def test_the_digest_view_of_a_day_with_no_digest(state, tmp_path, zone):
    config.watch(state, str(tmp_path / "shop" / ".git"))
    with closing(Record(state.record)) as rec:
        rec.repo_id(str(tmp_path / "shop" / ".git"))
    got = plans.digest_answer(state, {"day": "2026-12-20"}, now=MORNING)[1]
    text = view("#/digest?day=2026-12-20", dict(shown(state), digest=got))
    assert text.endswith("\nCopy orch digest --day 2026-12-20\nDigest of Sunday 20 December 2026\nNothing happened on "
                         "Sunday 20 December 2026 in shop.")
