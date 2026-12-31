"""orch ui's Why and timeline: the endpoints ui/know.py answers (/api/why/<key>, /api/trail), under
the server's own rules, and the files that draw them (know-why-trail.js and .css), served and
loaded from the page. A task line shows only where the dashboard shows one today."""
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import quote

from orchestraty import team
from orchestraty.coordinator.record import Record
from orchestraty.ui import know, server as ui_server
from test_ui_data import O3, O6, filled  # noqa: F401  (fixtures)
from test_ui_server import STATIC, ask, srv, state, team_scene  # noqa: F401  (fixtures)

S = 1_000_000_000
SECRET = "zqline-only-on-the-team-card"
TEAM = "team-3fa94c2b1d0e"


def get(srv, path):
    code, headers, body = ask(srv, "GET", path)
    return code, headers, json.loads(body) if body else None


# ------------------------------------------------------------------------------- /api/why/<key>

def test_why_gives_the_finding_as_orch_why_does(srv, state, filled):
    code, headers, out = get(srv, "/api/why/" + quote(O3.key, safe=""))
    assert code == 200 and out["schema"] == 1 and out["key"] == O3.key
    e = out["why"]
    assert (e["rule"], e["rule_name"], e["strength"], e["state"], e["number"]) == (
        "O3", "a breaking change used in a file another session is changing", "strong", "open", None)
    assert e["change"]["symbol"] == "a.py::charge" and e["change"]["reasons"] == ["parameter currency removed"]
    assert [(s["id"], s["role"], s["name"]) for s in e["sessions"]] == [("A", "changer", "feat-a"),
                                                                        ("B", "receiver", "feat-b")]
    assert [(w["what"], w["file"], w["line"], w["in"]) for w in e["where"]] == [("use", "c.py", 5, "use")]
    events = [h["event"] for h in e["history"]]
    assert {"finding_opened", "note_written", "note_delivered"} <= set(events)
    assert e["settle"].startswith("Update these calls in c.py")
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", out["as_of"])


def test_an_unknown_key_is_a_404_with_a_schema(srv, state, filled):
    for path in ("/api/why/nothing", "/api/why/", "/api/why/" + quote("O3|a.py::charge|A|B", safe="")):
        code, _, out = get(srv, path)
        assert code == 404 and out == {"schema": 1, "error": "no such finding"}, path


# ------------------------------------------------------------------------------- /api/trail

def test_trail_tells_the_session_s_story_in_time_order(srv, state, filled):
    code, _, out = get(srv, "/api/trail?session=A")
    assert code == 200 and out["schema"] == 1
    t = out["trail"]
    assert t["session"]["session"] == "A" and t["session"]["agent"] == "claude" and t["since"] is None
    kinds = [st["kind"] for st in t["story"]]
    assert kinds[0] == "started" and "edits" in kinds and "finding_opened" in kinds and "note" in kinds
    [edits] = [st for st in t["story"] if st["kind"] == "edits"]
    assert edits["edits"] == 3 and edits["files"] == [{"path": "a.py", "edits": 3}]
    times = [st["time"] for st in t["story"]]
    assert times == sorted(times)
    later = get(srv, "/api/trail?session=A&since=" + quote("1970-01-01T00:04:30.000Z", safe=""))[2]["trail"]
    assert later["since"] == "1970-01-01T00:04:30Z"
    assert all(st["time"] >= "1970-01-01T00:04:30Z" for st in later["story"]) and len(later["story"]) < len(t["story"])
    assert get(srv, "/api/trail?session=A&since=270")[2]["trail"]["story"] == later["story"]      # seconds too


def test_trail_refuses_what_it_cannot_answer(srv, state, filled):
    for path, code, said in (("/api/trail", 400, "session must name a session"),
                             ("/api/trail?session=", 400, "session must name a session"),
                             ("/api/trail?session=A&since=yesterday", 400, "since must be a UTC time"),
                             ("/api/trail?session=A&since=" + str(int(time.time()) + 3600), 400, "after now"),
                             ("/api/trail?session=nobody", 404, "no such session")):
        got, _, out = get(srv, path)
        assert got == code and out["schema"] == 1 and said in out["error"], path


# ------------------------------------------------------------------------------- the server's rules

def test_both_answers_are_cached_with_an_etag_and_never_stored(srv, state, filled):
    for path in ("/api/why/" + quote(O6.key, safe=""), "/api/trail?session=B"):
        code, headers, body = ask(srv, "GET", path)
        assert code == 200 and headers["cache-control"] == "no-store" and headers["content-security-policy"] == ui_server.CSP
        tag = headers["etag"]
        again, more, empty = ask(srv, "GET", path, {"If-None-Match": tag})
        assert again == 304 and empty == b"" and more["etag"] == tag, path
    for path in ("/api/why/x", "/api/trail?session=A"):
        assert ask(srv, "GET", path, cookie=False)[0] == 403                          # the link's cookie
        assert ask(srv, "GET", path, {"Host": "evil.example:80"})[0] == 403         # this computer only


def test_the_answers_leave_out_the_time_they_were_made_from_their_etag(state, filled):
    one = know.why_answer(state, O3.key, now=1_800_000_000)[1]
    two = know.why_answer(state, O3.key, now=1_800_000_007)[1]
    tag = lambda p: ui_server._etag(ui_server._dump(ui_server._without(p, ui_server.VOLATILE)), weak=True)  # noqa: E731
    assert one["as_of"] != two["as_of"] and tag(one) == tag(two)


def test_nothing_is_written_and_no_finding_gets_a_number(srv, state, filled):
    before, stamp = Path(state.record).read_bytes(), os.stat(state.record).st_mtime_ns
    for path in ("/api/why/" + quote(O3.key, safe=""), "/api/why/nothing", "/api/trail?session=A",
                 "/api/trail?session=B&since=100"):
        assert ask(srv, "GET", path)[0] in (200, 404)
    assert Path(state.record).read_bytes() == before and os.stat(state.record).st_mtime_ns == stamp
    assert not Path(state.numbers).exists()


def test_without_a_record_none_is_made(srv, state):
    assert get(srv, "/api/why/x")[0] == 404 and get(srv, "/api/trail?session=A")[0] == 404
    assert not os.path.exists(state.record)


# ------------------------------------------------------------------------------- task lines

def test_a_teammate_s_line_stays_on_the_team_card_and_no_task_line_is_in_either_answer(srv, state, team_scene):
    common, sid = team_scene
    rec = Record(state.record)
    try:
        with rec.transaction():
            row = rec.team_session(sid)
            rec.put_team_session(dict(row, task={"ticket": "PAY-7", "line": SECRET}))
            rec.put_confirmed("receiver", "PAY-8", SECRET + "-own", 3 * S)
            rec.add_declaration("receiver", ["b.py"], [], SECRET + "-declared", 3 * S, 2 ** 62)
    finally:
        rec.close()
    key = f"O3|a.py::charge|{sid}|receiver|b.py"
    for path in ("/api/why/" + quote(key, safe=""), "/api/trail?session=" + sid, "/api/trail?session=receiver"):
        code, _, body = ask(srv, "GET", path)
        assert code == 200 and SECRET.encode() not in body, path
    why = json.loads(ask(srv, "GET", "/api/why/" + quote(key, safe=""))[2])["why"]
    assert all("task" not in s for s in why["sessions"]) and [s["ticket"] for s in why["sessions"]] == ["PAY-7", "PAY-8"]
    status = ask(srv, "GET", "/api/status")[2]
    assert SECRET.encode() in status                       # where the page shows it today: the team card


def test_a_teammate_s_branch_has_no_timeline_while_team_sync_is_off(srv, state, team_scene):
    common, sid = team_scene
    assert get(srv, "/api/trail?session=" + sid)[0] == 200
    team.save_settings(state, common, on=False)
    code, _, out = get(srv, "/api/trail?session=" + sid)
    assert code == 404 and out["error"] == "no such session"
    assert get(srv, "/api/sessions/" + sid)[0] == 404                       # as its own view


# ------------------------------------------------------------------------------- the page's files

def test_the_new_files_are_served_with_the_page_s_headers_and_loaded_from_it_with_one_line_each(srv):
    for path, ctype in (("/know-why-trail.js", "text/javascript"), ("/know-why-trail.css", "text/css")):
        code, headers, body = ask(srv, "GET", path)
        assert code == 200 and headers["content-type"].startswith(ctype)
        assert headers["content-security-policy"] == ui_server.CSP and headers["x-content-type-options"] == "nosniff"
        assert body == (STATIC / path[1:]).read_bytes()
        assert ask(srv, "GET", path, {"If-None-Match": headers["etag"]})[0] == 304
        assert ask(srv, "GET", path, cookie=False)[0] == 403
    page = (STATIC / "index.html").read_text(encoding="utf-8").splitlines()
    assert page.count('<link rel="stylesheet" href="/know-why-trail.css">') == 1
    assert page.count('<script src="/know-why-trail.js"></script>') == 1
    assert page.index('<script src="/know-why-trail.js"></script>') == page.index('<script src="/app.js"></script>') + 1


def test_the_new_files_keep_to_the_page_s_rules():
    js = (STATIC / "know-why-trail.js").read_text(encoding="utf-8")
    css = (STATIC / "know-why-trail.css").read_text(encoding="utf-8")
    for text in (js, css):
        assert not re.findall(r"(?:https?:)?//[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text) and "@import" not in text
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js and "style" not in js
    assert "'use strict'" in js and "fetch(" not in js                              # app.js's load does the asking
    assert set(re.findall(r"""['"](/api/[a-z/]+[?a-z=]*)""", js)) == {"/api/why/", "/api/trail?session="}
    assert "url(" not in css and "font-family" not in css and "font-weight" not in css
    assert not re.findall(r"#[0-9A-Fa-f]{3,8}\b|rgba?\(", css)                      # app.css's colours only
    for wrapped in ("urlsFor = function", "overlapView = function", "sessionView = function", "overlapRow = function"):
        assert wrapped in js
