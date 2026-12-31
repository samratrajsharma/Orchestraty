"""The MCP tools that answer from know/, for the agent of the session that asks:

* ``why``: the evidence behind a note this session got, as orch why gives it (know/why.py): for
  the finding it names by its key, or for the finding of its latest note. Only a finding the
  session is part of; any other is refused.
* ``provenance``: for a line (or lines) of a file, or for a function, the commits that changed it
  lately, newest first, the sessions and agents that made them (know/commits.py, as orch blame
  says it), and the findings those sessions' changes to it caused; for a function, the latest
  changes to its contract too.
* ``branch_brief``: the brief of the session's own branch (know/brief.py), for its agent to put in
  the pull request's description.

They answer as the other tools do (mcp/tools.py): for the session the server's folder (or
``session``) names, from the record, read-only, and git. Every name from the record or git (a
file, a function, a branch, a folder, a finding's key) is cleaned as notes clean them before a
sentence is made of it, so no session's words reach another; and never a task line (the session's
own included), a label's reason, a note's text, a commit message, a diff or an author. Nothing is
written: the findings get no number, as orch why and orch brief give them in a terminal (the key
says which). Each answer is bounded: its text at MAX_TEXT characters, cut at a line with a last
line saying so, each list at MAX_LIST entries with how many more, and its structured content at
MAX_JSON characters.
"""
import json
import os
import time

from orchestraty import feedback
from orchestraty.delivery import notes as templates
from orchestraty.feedback import Refused
from orchestraty.know import blame, brief, why as explaining

NS = 1_000_000_000
MAX_TEXT = 9000                 # an answer's text, at most: as a note slot's, which Claude Code shows whole
MAX_JSON = 30000                # its structured content, at most, as JSON
MAX_LIST = 20                   # entries of a list in an answer; the rest are counted
MAX_SPAN = 200                  # lines provenance takes at once
MAX_LINE = 10_000_000
CUT = "(cut here to fit one answer: the same command in a terminal says it all)"
SENTENCES = ("rule_name", "rule_means", "strength_why", "settle", "what", "name", "result", "unread", "coverage")


# ------------------------------------------------------------------------------- cleaning
def _clean(value, key=""):
    """A value from know/ as an agent sees it: every name cleaned as notes clean them (a reason as
    a reason, a folder with its separators, a route as notes show one, a finding's key as the
    other tools show it); the sentences, which are made of cleaned names, without their control
    characters."""
    from orchestraty.mcp import tools
    if key == "repository" and isinstance(value, dict):                 # its folder's name: a name, not ours
        return {k: tools._folder(v) if k == "common_dir" else templates.clean(v, 300) for k, v in value.items()}
    if isinstance(value, dict):
        return {k: _clean(v, k) for k, v in value.items()}               # the keys are know/'s own
    if isinstance(value, list):
        return [_clean(v, key) for v in value]
    if not isinstance(value, str):
        return value
    if key in SENTENCES:
        return templates.printable(value, 600)
    if key == "key":
        return tools._key_text(value)
    if key in ("route", "from", "to"):
        return tools._route(value)
    if key == "reasons":
        return templates.clean_reason(value)
    if key in ("worktree", "cwd", "common_dir"):
        return tools._folder(value)
    return templates.clean(value, 300)


def _clean_row(f):
    """A finding of the record with its names cleaned: what every sentence about it is made of."""
    from orchestraty.mcp import tools
    return dict(f, symbol=templates.clean(f.get("symbol") or "", 300), file=templates.clean(f.get("file") or "", 300),
                detail=tools._detail(f["rule"], f.get("detail") or {}))


def _part(f, me):
    """Whether the session `me` is part of the finding `f`."""
    return me["id"] in (f.get("sessions") or []) or me["id"] in (f.get("changer"), f.get("receiver"))


def _cap(items, limit=MAX_LIST):
    """(the first `limit` items, how many more)."""
    return items[:limit], max(0, len(items) - limit)


def _bounded(data, text):
    """(data, text) within the answer's limits: the text at MAX_TEXT characters, cut at a line
    with a last line saying so; the structured content's longest lists halved until its JSON fits
    MAX_JSON, which data["cut"] then says."""
    if len(text) > MAX_TEXT:
        head = text[:MAX_TEXT - len(CUT) - 1]
        head = head[:head.rfind("\n")] if "\n" in head else head
        text = head + "\n" + CUT
        data["cut"] = True
    while len(json.dumps(data)) > MAX_JSON:
        longest = _longest(data)
        if longest is None:
            break
        holder, k = longest
        holder[k] = holder[k][:len(holder[k]) // 2]
        data["cut"] = True
    return data, text


def _longest(value, holder=None, k=None):
    """(the container, the key or index) of the list in `value` whose JSON is longest, None for none."""
    best, size = None, 0
    stack = [(value, None, None)]
    while stack:
        v, h, key = stack.pop()
        if isinstance(v, list) and h is not None and len(v) > 1:
            n = len(json.dumps(v))
            if n > size:
                best, size = (h, key), n
        items = v.items() if isinstance(v, dict) else enumerate(v) if isinstance(v, list) else ()
        for sub_k, sub in items:
            if isinstance(sub, (dict, list)):
                stack.append((sub, v, sub_k))
    return best


def _when(iso):
    """A UTC time as an answer says it: 2026-12-26 16:10 UTC."""
    return iso[:10] + " " + iso[11:16] + " UTC" if iso else "?"


def _who(s):
    """A session that made a commit, in a line: its id, its agent and branch, and how it made it."""
    agent = templates.AGENTS.get(s.get("agent"), s.get("agent") or "?")
    where = f"branch {s['branch']}" if s.get("branch") else "no branch"
    if s.get("kind") == "team":
        return f"session {s['session'][:8]} ({s['name']}, a teammate's branch), {s['how']}"
    if s.get("kind") == "cloud":
        return f"session {s['session'][:8]} (the cloud agent's {where}), {s['how']}"
    return f"session {s['session'][:8]} ({agent}, {where}), {s['how']}"


# ------------------------------------------------------------------------------- why
def why(ws, args):
    """The evidence behind a note this session got, as orch why gives it."""
    from orchestraty.mcp import tools
    me = ws.caller()
    if ws.repo_id is None:
        raise tools.ToolError("The record knows no finding of this repository yet.")
    ref = (args.get("finding") or "").strip()
    if ref:
        f = _finding(ws, ref)
        if not _part(f, me):
            raise tools.ToolError(f"The finding {tools._key(f)} is not about this session: why explains only the "
                                  "findings this session is part of (my_overlaps lists them, each with its key).")
        note = _latest_note(ws, me, f["key"])
    else:
        note, f = _latest(ws, me)
    e = _clean(explaining.for_agent(ws.state, f, _clean_row, ws.now))
    left = {}
    e["where"], left["places"] = _cap(e["where"])
    if len(e["history"]) > MAX_LIST:                    # its first event, and the latest ones
        left["events"] = len(e["history"]) - MAX_LIST
        e["history"] = e["history"][:1] + e["history"][-(MAX_LIST - 1):]
    for s in e["sessions"]:
        s["declared"], _ = _cap(s["declared"], 6)
        s["claimed"], _ = _cap(s["claimed"], 6)
    told = (f"The latest note this session got ({note['kind']}, {_when(note['delivered'])}) is about this "
            "finding.\n") if note and not ref else ""
    text = told + explaining.agent_text(e).rstrip("\n")
    said = [f"{n} more {what}" for what, n in (("places", left.get("places", 0)), ("earlier events",
                                                                                  left.get("events", 0))) if n]
    if said:
        text += "\n(" + " and ".join(said) + " are left out of this answer.)"
    data = {"session": me["id"], "asked": tools._key(f) if ref else "", "note": note, "finding": e,
            "more": {"places": left.get("places", 0), "events": left.get("events", 0)},
            "coordinator": ws.coordinator()}
    return _bounded(data, text)


def _finding(ws, ref):
    """The finding of this repository whose key is `ref`, as the record keeps it or as the tools
    show it (cleaned)."""
    from orchestraty.mcp import tools
    f = ws.record.finding(ref)
    if f is not None and f["repo_id"] == ws.repo_id:
        return f
    for f in ws.record.findings(repo_id=ws.repo_id, states=None):
        if tools._key(f) == ref:
            return f
    raise tools.ToolError(f"No finding of this repository has the key {tools._key_text(ref)}: my_overlaps lists "
                          "this session's findings, each with its key.")


def _delivered(ws, me):
    """This session's notes that reached it, the latest first."""
    notes = [n for n in ws.record.notes(session_id=me["id"]) if n["state"] == "delivered"]
    return sorted(notes, key=lambda n: (n["delivered"] or n["written"] or 0, n["id"]), reverse=True)


def _note(n):
    """A note as an answer gives it: its kind and when it reached the session, never its text."""
    at = n["delivered"] or n["written"]
    return {"kind": n["kind"], "delivered": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at / NS)) if at else ""}


def _latest(ws, me):
    """(the latest note about a finding that reached this session, its finding)."""
    from orchestraty.mcp import tools
    for n in _delivered(ws, me):
        f = ws.record.finding(n["finding_key"])
        if f is not None and f["repo_id"] == ws.repo_id:
            return _note(n), f
    raise tools.ToolError("No note about a finding has reached this session yet. Pass `finding`, a finding's key as "
                          "my_overlaps gives it, to ask about one this session is part of.")


def _latest_note(ws, me, key):
    return next((_note(n) for n in _delivered(ws, me) if n["finding_key"] == key), None)


# ------------------------------------------------------------------------------- provenance
def provenance(ws, args):
    """Who changed a line, some lines or a function lately, and the findings those changes caused."""
    from orchestraty.mcp import tools
    path = ws.path(args["path"])
    symbol = ws.symbol(args["symbol"], path) if args.get("symbol") else None
    line, end = args.get("line"), args.get("end")
    if symbol and line is not None:
        raise tools.ToolError("Give a line (and end, for a range) or a function, not both.")
    if end is not None and line is None:
        raise tools.ToolError("end goes with line: the range is from line to end.")
    if not symbol and line is None:
        raise tools.ToolError("Name a line of the file (line, and end for a range) or a function in it (symbol): "
                              "provenance says who changed it lately.")
    end = line if end is None else end
    if line is not None and (end < line or end - line + 1 > MAX_SPAN):
        raise tools.ToolError(f"A range goes up from line to end, and is at most {MAX_SPAN} lines.")
    if symbol:
        path = symbol.split("::", 1)[0]
    contract = []
    try:
        if symbol:
            history = blame.collect(ws.state, symbol, here=ws.top, limit=MAX_LIST, now=ws.now)
            contract = history["changes"]
            span = _span(ws.top, path, symbol)
            lines = (blame.collect(ws.state, f"{path}:{span[0]}-{span[1]}", here=ws.top, now=ws.now)
                     if span else {"ranges": [], "commits": []})
            held = [symbol]
        else:
            span = None
            lines = blame.collect(ws.state, f"{path}:{line}" + (f"-{end}" if end != line else ""), here=ws.top,
                                  now=ws.now)
            held = _holding(ws.top, path, line, end)
    except Refused as exc:
        raise tools.ToolError(templates.printable(exc, 600).rstrip(".") + ".") from None
    commits = sorted(lines["commits"], key=lambda c: c["time"] or "", reverse=True)       # the latest first
    for c in commits:
        c["lines"] = [[r["start"], r["end"]] for r in lines["ranges"] if r["commit"] == c["commit"]]
    makers = {s["session"] for c in commits + contract for s in c["sessions"]}
    found = {f["key"]: f for c in contract for f in c.get("findings", [])}
    for f in blame.findings_caused(ws.state, ws.top, held, makers) if held and makers else []:
        found.setdefault(f["key"], f)
    for f in found.values():                            # in a few words, made of cleaned names
        row = ws.record.finding(f["key"]) if ws.record is not None else None
        f["what"] = feedback.what(_clean_row(row)) if row is not None else ""
    uncommitted = [[r["start"], r["end"]] for r in lines["ranges"] if not r["commit"]]
    if lines.get("history") is False:                   # a file no commit has: all of it is new
        start, stop = (line, end) if line is not None else (span or (None, None))
        uncommitted = [[start, stop]] if start else []
    commits, more_commits = _cap(commits)
    contract, more_changes = _cap(contract, 6)
    findings, more_findings = _cap(sorted(found.values(), key=lambda f: (not f["open"], f["key"])))
    data = _clean({"path": path, "symbol": symbol or "", "lines": {"start": line, "end": end} if line else None,
                   "functions": held, "commits": [_commit(c) for c in commits], "uncommitted": uncommitted,
                   "contract": [_change(c) for c in contract], "findings": [_found(f) for f in findings],
                   "more": {"commits": more_commits, "changes": more_changes, "findings": more_findings},
                   "coverage": templates.COVERAGE})
    return _bounded(data, _provenance_text(data))


def _span(top, path, symbol):
    """(first line, last line) of a function or class as the worktree's copy of its file has it,
    None when the file or the function is not there."""
    pf = _parsed(top, path)
    found = [s for s in (pf.symbols if pf is not None else []) if s.id == symbol]
    return (found[0].start_line, found[0].end_line) if found else None


def _holding(top, path, line, end):
    """The functions and classes the worktree's copy of a file has around the lines from `line` to
    `end`: those whose lines meet them, innermost first."""
    pf = _parsed(top, path)
    held = [s for s in (pf.symbols if pf is not None else []) if s.start_line <= end and line <= s.end_line]
    return [s.id for s in sorted(held, key=lambda s: (s.end_line - s.start_line, s.id))]


def _parsed(top, path):
    """The engine's parse of a Python file as the worktree has it, None for none."""
    from orch_engine.ingest import MAX_BLOB_BYTES
    from orchestraty.livemap.index import ParseCache
    full = os.path.join(top, *path.split("/"))
    if not path.endswith(".py") or not os.path.isfile(full):
        return None
    try:
        with open(full, "rb") as fh:
            data = fh.read(MAX_BLOB_BYTES + 1)
    except OSError:
        return None
    if len(data) > MAX_BLOB_BYTES:
        return None
    pf = ParseCache(limit=1).get(path, data)
    return None if pf.error else pf


def _commit(c):
    return {"commit": c["commit"], "time": c["time"], "lines": c["lines"],
            "sessions": [_maker(s) for s in c["sessions"]]}


def _maker(s):
    """A session that made a commit: its id, agent, branch and kind, and how (never a task line)."""
    return {"session": s["session"], "name": s["name"], "agent": s["agent"], "kind": s["kind"], "branch": s["branch"],
            "how": s["how"]}


def _change(c):
    return {"commit": c["commit"], "time": c["time"], "change": c["change"], "symbol": c["symbol"] or "",
            "was": c["was"] or "", "contract": c["contract"], "reasons": list(c["reasons"][:3]),
            "sessions": [_maker(s) for s in c["sessions"]]}


def _found(f):
    return {"key": f["key"], "rule": f["rule"], "strength": f["strength"], "what": f["what"], "open": f["open"],
            "with": list(f["with"])}


def _provenance_text(d):
    what = (f"{d['symbol'].split('::', 1)[1]} in {d['path']}" if d["symbol"] else
            f"{d['path']} line {d['lines']['start']}" + (f"-{d['lines']['end']}" if d["lines"]["end"] !=
                                                         d["lines"]["start"] else ""))
    inside = (f" (in {', '.join(s.split('::', 1)[1] for s in d['functions'][:3])})"
              if d["functions"] and not d["symbol"] else "")
    out = [f"{what}{inside}: the commits that changed it lately, newest first, as your worktree has it."]
    for c in d["commits"]:
        made = "; ".join(_who(s) for s in c["sessions"]) or blame.NOT_SEEN
        out.append(f"- {c['commit'][:12]}, {_when(c['time'])}: {made}")
    if d["more"]["commits"]:
        out.append(f"- and {d['more']['commits']} more commits")
    if d["uncommitted"]:
        out.append("- not committed yet: lines " + ", ".join(f"{a}-{b}" if a != b else str(a)
                                                           for a, b in d["uncommitted"][:6]))
    if not d["commits"] and not d["uncommitted"]:
        out.append("- no commit of this branch changed it")
    if d["symbol"]:
        out.append("Its contract, the latest changes first:")
        for c in d["contract"]:
            how = c["change"] + (f", {c['contract']}" if c["contract"] else "")
            why = f" ({'; '.join(c['reasons'])})" if c["reasons"] else ""
            made = "; ".join(_who(s) for s in c["sessions"]) or blame.NOT_SEEN
            out.append(f"- {c['commit'][:12]}, {_when(c['time'])}: {how}{why}: {made}")
        if not d["contract"]:
            out.append("- no commit of this branch changed its contract")
    out.append("The findings those changes caused:" if d["findings"] else "No finding came of those changes.")
    for f in d["findings"]:
        others = f" with session {', '.join(s[:8] for s in f['with'])}" if f["with"] else ""
        out.append(f"- {f['strength']} {f['rule']}, {f['what']}{others}: {'open' if f['open'] else 'resolved'} "
                   f"(why takes its key {f['key']})")
    if d["more"]["findings"]:
        out.append(f"- and {d['more']['findings']} more findings")
    out.append(f"Who made a commit is matched by its id, or by its change after a rebase, a cherry-pick or a squash. "
               f"{d['coverage']}")
    return "\n".join(templates.printable(line) for line in out)


# ------------------------------------------------------------------------------- branch_brief
def branch_brief(ws, args):
    """The brief of the session's own branch, for its pull request's description."""
    from orchestraty.mcp import tools
    me = ws.caller()
    branch = str(me.get("branch") or "")
    if not branch or branch == "HEAD":
        raise tools.ToolError("This session's worktree has no branch checked out (HEAD is detached): a brief is of "
                              "a branch.")
    folder = me["worktree"] if me.get("worktree") and os.path.isdir(me["worktree"]) else (ws.top or ws.folder)
    try:
        data = brief.collect(ws.state, folder, branch, with_lines=False, now=ws.now, numbered=False)
    except Refused as exc:
        raise tools.ToolError(templates.printable(exc, 600).rstrip(".") + ".") from None
    for e in data["made_by"]:
        e.pop("line", None)                             # no task line, the session's own included
    for o in data["overlaps"] + data["open"]:           # in a few words, made of cleaned names
        row = ws.record.finding(o["key"])
        if row is not None:
            o["what"] = feedback.what(_clean_row(row))
    data = _clean(data)
    text = brief.render(data).rstrip("\n")
    more = {}
    for name in ("made_by", "unmatched", "files", "overlaps", "open"):
        data[name], more[name] = _cap(data[name])
    for name in ("after", "together", "update") if data.get("plan") else ():
        data["plan"][name], more["plan." + name] = _cap(data["plan"][name])
    for f in data["files"]:
        f["symbols"], _ = _cap(f["symbols"], 6)
        f["commits"], _ = _cap(f["commits"], 6)
    data["more"] = more
    data["session"] = me["id"]
    return _bounded(data, text)


# ------------------------------------------------------------------------------- the tools
def tools(session, path, read_only):
    """The three tools' entries for tools/list (mcp/tools.py adds them to its own): `session`, `path`
    and `read_only` are the schema parts and annotations the other tools use."""
    line = {"type": "integer", "minimum": 1, "maximum": MAX_LINE}
    return [
        {"name": "why", "title": "Why this note?", "handler": why,
         "description": "The evidence behind a note this session got, as orch why gives it: the rule and why it has "
                        "its strength, the change, the sessions, where they meet (file and line), what happened "
                        "since, and what would settle it. For the finding a key names (my_overlaps gives each "
                        "one's), or for this session's latest note. Only a finding this session is part of.",
         "inputSchema": {"type": "object", "properties": {
             "finding": {"type": "string", "minLength": 1, "maxLength": feedback.MAX_KEY,
                         "description": "The finding's key, as my_overlaps or check_before_edit gives it. Leave it "
                                        "out for the finding of the latest note this session got."},
             "session": session}, "additionalProperties": False},
         "annotations": read_only},
        {"name": "provenance", "title": "Who changed this lately?", "handler": provenance,
         "description": "For a line (or lines) of a file, or for a function in it: the commits that changed it lately, "
                        "newest first, the sessions and agents that made them, and the findings those changes caused; "
                        "for a function, the latest changes to its contract too. As your worktree has the file.",
         "inputSchema": {"type": "object", "properties": {
             "path": path,
             "line": dict(line, description="A line of the file, counted from 1."),
             "end": dict(line, description=f"The last line of a range from line (at most {MAX_SPAN} lines)."),
             "symbol": {"type": "string", "minLength": 1, "maxLength": 200,
                        "description": "A function or class in the file instead of a line: its name (Class.method) "
                                       "or full id (path::name)."},
             "session": session}, "required": ["path"], "additionalProperties": False},
         "annotations": read_only},
        {"name": "branch_brief", "title": "Brief of my branch", "handler": branch_brief,
         "description": "A short Markdown summary of this session's own branch, with its sources, to put in its pull "
                        "request's description: the sessions and agents that made its commits, its files and "
                        "contract changes with how many places call each, its overlaps with the other open branches "
                        "and how each was settled, and what is still open. No task line is in it.",
         "inputSchema": {"type": "object", "properties": {"session": session}, "additionalProperties": False},
         "annotations": read_only},
    ]
