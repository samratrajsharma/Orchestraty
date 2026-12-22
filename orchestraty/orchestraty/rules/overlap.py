"""The overlap rules: how the changes of two live sessions on one repository touch.

| Rule | Fires when                                                              | Strength |
|------|-------------------------------------------------------------------------|----------|
| O1   | both sessions changed the same file                                     | weak     |
| O2   | both changed the same function or class                                 | medium   |
| O3   | one made a breaking change to X, and a file the other is changing uses X | strong   |
| O4   | one removed (or renamed) X, and a file the other is changing still uses X | strong   |
| O5   | both changed the same HTTP route (its method and path): each added,     | strong   |
|      | removed it, or changed its method or path                               |          |
| O6   | one made a breaking change to X, and callers of X that no session has   | strong   |
|      | updated are left behind                                                 |          |
| W1   | two sessions with hooks work in the same worktree (the same working     | medium   |
|      | folder, whichever subfolder each started in)                            |          |
| O7   | the work two sessions declared (the MCP tool ``declare``) or claimed    | medium   |
|      | (``orch claim``) overlaps                                               |          |

Two sessions in one worktree share its files, so what each of them did to a function cannot be
told apart: between them O1 runs on the files each edited, and O2 to O5 do not. W1 says
they share the folder; a plain-git session (no hooks) neither gets nor causes one.

Uses come from the code graphs the engine builds: a call resolved with evidence (an import,
the same file, a typed receiver, ...) or an inheritance, never a match by name alone. A use
counts only when the change can break it: the classifier says which calls each breaking
reason breaks (a parameter renamed breaks the calls that pass it by name, not those that pass
it by position), and the engine records how each call passes its arguments; an inheritance
always counts. A finding gives the reasons its uses run into first. A use counts for O3 and
O4 in the other session's own copy of the code. In a file that session is
changing it is a finding; in any other file that uses it, the finding is latent: not shown as
an overlap, but it gives the session its note before its first edit of that file (at most
MAX_LATENT files per change and session). O6 looks at the callers the base commit had, and a
caller counts as updated when a live session changed it so that, in that session's own copy
of the code, its calls no longer run into the breaking reasons, judged only by what a call
written for the new form could not do (pass a name that is gone, leave out a new parameter,
pass more arguments by position than the new signature takes). A use left of a removed
function always breaks. Where a call's arguments cannot tell the old form from the new (a
reorder, a change of binding, a function made async), the change of the caller counts; so does
it while that copy's graph is not known. Calls made at module level, outside any function, are not seen.

For TypeScript (``orch ts on``), the changes are those of a module's exports (``livemap.typescript``)
and a use needs import evidence: a file of the other session's copy that imports the export (or
a module re-exporting it) and names it, in a way the change can break (a change to one method of
a class counts only in a file that names that method); an export removed also breaks a file that
re-exports it by name. Which of those uses are calls is not resolved, so an O3 or O4 about
TypeScript is medium, never strong, and says so (``heuristic``); O6 does not run for it.

O5 compares the routes of each session's copy of the code with its base commit's
(``livemap.routes``: FastAPI, Flask and Django routes, from the engine). A route is one app's
method and pattern: two apps' routes never meet, and /refunds/{rid} and /refunds/{ref} are one
route. A route whose method or path changed counts under both its old and its new one. Only a route the engine is sure of
(``exact``: every part of its path a literal, and its chain up to an app known) counts, on both
sides: a heuristic route never makes this strong finding. When both sessions changed the function
that handles a route O5 is about, O2 stays silent on that function: the O5 finding says it.

O7 compares what each session said it will change, not what it changed: a declared path, a
claimed file or folder (a path covers the files below it), and a declared or claimed function
or class (``path::name``; a bare name a declaration of several files gave is not compared, and
a declared file whose functions the declaration names stands for those functions only). Two
items overlap when one path is the other or holds it, unless both name functions and those
differ. The finding is about the narrower item, the function where there is one, and
says how each session named it: ``claimed`` over ``declared``; where a session named a broader
item (a claimed folder holding a declared file), the finding names that item too.

Across people, a teammate's branch (a session of agent ``team``: no working copy here) is one
of ``others``. Two of them are never compared with each other, and a pair ``apart`` says one
holds the other's commits is not compared at all. A teammate's change is checked where this
machine's sessions use it (O3 and O4), strong when it was read from the branch's commits and
medium when only their record says it (``evidence``); it gives no O6 here, since their own
machine tells their agent of the callers they left. This machine's change is checked in a
teammate's copy only where they are changing the file: a latent use has nobody here to tell.
W1 never runs for them (no shared folder), and O7 compares this machine's declarations and
claims with their claims. With no teammates, every rule is as in Phase 1.

Every finding has a stable key, so the coordinator can tell a new finding from one it already
knows, and one that stopped holding.
"""
import os
from dataclasses import dataclass, field

from orch_engine.routes import EXACT

from orchestraty.livemap import contracts
from orchestraty.livemap.contracts import breaking_reasons

WEAK, MEDIUM, STRONG = "weak", "medium", "strong"
MAX_LATENT = 100
BREAKING = "breaking"
CHANGED_KINDS = ("modified", "moved", "removed")


@dataclass
class Finding:
    key: str
    rule: str
    strength: str
    sessions: tuple            # every session involved, sorted
    changer: str = ""          # the session whose change it is (O3, O4, O6)
    receiver: str = ""         # the session that must hear first (O3, O4: the user of X)
    symbol: str = ""
    file: str = ""
    detail: dict = field(default_factory=dict)

    def as_dict(self):
        return {"key": self.key, "rule": self.rule, "strength": self.strength, "sessions": list(self.sessions),
                "changer": self.changer, "receiver": self.receiver, "symbol": self.symbol, "file": self.file,
                "detail": self.detail}


def _file_of(symbol):
    return symbol.split("::", 1)[0]


def _uses(graph, target):
    """{user symbol: (sorted lines, call shapes)} for the calls to `target` and the classes
    inheriting it. The shapes say how each call passes its arguments; None when some use is
    not a Python call with recorded arguments (an inheritance, a call from JS)."""
    out = {}
    if graph is None or target not in graph.nodes:
        return out
    for etype in ("calls", "inherits"):
        for user in graph.predecessors(target, etype):
            if user == target:
                continue
            info = graph.edge_info(user, target, etype)
            lines, shapes = out.get(user, (set(), []))
            lines.update(info.get("lines", []))
            out[user] = (lines, shapes + info["args"] if shapes is not None and info.get("args") else None)
    return {u: (sorted(lines), shapes) for u, (lines, shapes) in out.items()}


def _gone_from(view, change):
    """Whether a moved top-level function or class is bound no more in the module it left (no
    re-export there) in the changing session's copy: an import of it from there fails."""
    if change.kind != "moved" or not change.moved_from or change.language != "python":
        return False
    old_file, _, qual = change.moved_from.partition("::")
    if "." in qual or old_file not in (view.head or {}):
        return False                                     # a method (its class is imported), or not read
    pf = view.head[old_file]
    if pf is None:
        return True                                      # the module itself is gone
    return (qual not in pf.bindings and qual not in getattr(pf, "assigned", ())
            and not any(s.qualname == qual for s in pf.symbols))


def _importers(graph, target):
    """{file: sorted lines} of the files that import `target` by name (from m import name)."""
    if graph is None or target not in graph.nodes:
        return {}
    return {f: sorted(graph.edge_info(f, target, "binds").get("lines", []))
            for f in graph.predecessors(target, "binds")}


def _breaking_uses(change, graph, target):
    """[(user symbol, sorted lines, the breaking reasons it runs into)] for the uses of `target`
    that `change` can break: every use, with no reasons, when the change does not say which
    calls it breaks."""
    out = []
    for use, (lines, shapes) in sorted(_uses(graph, target).items()):
        why = breaking_reasons(change.breaks, shapes) if change.breaks else []
        if change.breaks and not why:
            continue                      # each of its calls passes its arguments in a way that still works
        out.append((use, lines, why))
    return out


def _changed_callers(views):
    """{symbol as the base commit has it: [(session id, its name in that session's copy)]} for every
    function or class a live session modified, moved or removed."""
    out = {}
    for sid, v in sorted(views.items()):
        for k, c in v.symbols.items():
            if c.kind in CHANGED_KINDS:
                out.setdefault(c.moved_from or k, []).append((sid, k))
    return out


def _new_signature(view, change):
    """(signature, kind) of what `change` made, from the changing session's own parse, or None."""
    pf = (view.head or {}).get(change.file)
    for s in (pf.symbols if pf is not None else ()):
        if s.id == change.symbol:
            return s.signature, s.kind
    return None


def _visible(change, new):
    """The breaking reasons, each with only the conditions a call written for the new form cannot
    meet, so a copy's call that meets one still breaks: a name passed that is gone or renamed, a new
    parameter left out, a keyword **kwargs no longer takes, and more arguments by position than the
    new signature takes. A reorder, a parameter added before others, one removed from the middle
    or a change of binding cannot be told from a call's arguments; neither can a reason that
    breaks every call. `new`: the new (signature, kind), or None."""
    room = contracts.positional_room(*new) if new else None
    out = {}
    for reason, conditions in (change.breaks or {}).items():
        keep = [c for c in conditions if c[0] in ("name", "missing", "keywords")
                or (c[0] == "positional" and room is not None and c[1] > room)]
        if keep:
            out[reason] = keep
    return out


def _still_breaks(change, visible, copy, caller, old_name):
    """Whether `caller` still uses what `change` broke in one session's copy (`copy`: (graph, [_uses
    dict per name])): any use of a removed function, also one left calling its old name there;
    else a use whose calls meet a visible condition."""
    graph, uses = copy
    if change.kind == "removed":
        if any(found.get(caller) is not None for found in uses):
            return True
        file = caller.split("::")[0]
        return any(c == caller and called.rsplit(".", 1)[-1] == old_name
                   for c, called, _, _ in getattr(graph, "unresolved", {}).get(file, ()))
    for found in uses:
        use = found.get(caller)
        if use is not None and breaking_reasons(visible, use[1]):
            return True
    return False


def _updated(change, visible, copies, copy_of, old_name):
    """Whether a session that changed this caller (`copies`: [(sid, its name there)]) updated it: in
    its own copy the caller no longer breaks. While that copy's graph is not known, or when the
    change cannot be seen in a call's arguments, the session's change of the caller counts."""
    for sid, name in copies:
        copy = copy_of(sid) if change.kind == "removed" or visible else None
        if copy is None or not _still_breaks(change, visible, copy, name, old_name):
            return True
    return False


def _reasons(change, why):
    """The change's reasons for one finding: the breaking reasons its uses run into, then the
    reasons that break no call; all of them, in order, when the change does not say which
    calls it breaks."""
    if not change.breaks:
        return list(change.reasons)
    return [r for r in change.reasons if r in why] + [r for r in change.reasons if r not in change.breaks]


def same_file(a, b, views):
    va, vb = views[a], views[b]
    for path in sorted(set(va.files) & set(vb.files)):
        yield Finding(f"O1|{path}|{a}|{b}", "O1", WEAK, (a, b), symbol="", file=path, detail={"file": path})


def one_folder(a, b, views):
    """Whether two sessions work in the same worktree."""
    wa, wb = views[a].worktree, views[b].worktree
    return bool(wa) and os.path.normcase(os.path.normpath(wa)) == os.path.normcase(os.path.normpath(wb))


def same_folder(a, b, views):
    """W1: two sessions with hooks in one worktree. The key names the folder and both sessions."""
    folder = views[a].worktree
    yield Finding(f"W1|{folder}|{a}|{b}", "W1", MEDIUM, (a, b), symbol="", file="", detail={"worktree": folder})


def _by_origin(symbols):
    """{the symbol as the base commit has it: its change}: a moved function under the name it had,
    so that one session's edit of it where it was meets the other's move."""
    return {c.moved_from or k: c for k, c in symbols.items()}


def both_changed(a, b, views):
    """{a function as the base commit has it (one session may have moved it): (how a changed it, how b did)}."""
    sa, sb = _by_origin(views[a].symbols), _by_origin(views[b].symbols)
    return {sym: (sa[sym].kind, sb[sym].kind) for sym in sorted(set(sa) & set(sb))
            if sa[sym].kind in CHANGED_KINDS and sb[sym].kind in CHANGED_KINDS}


def same_function(a, b, views, composes=None):
    """O2. Not when both changed the function's file from the same base on lines git merges without a
    conflict, nor when both now have the very same file (`composes(a, b, path)`, None when not
    known): the changes compose, O1 says both touched the file, and whether they work together the
    together check can tell, where it is on."""
    for sym, (in_a, in_b) in both_changed(a, b, views).items():
        if composes is not None and composes(a, b, _file_of(sym)) is True:
            continue
        yield Finding(f"O2|{sym}|{a}|{b}", "O2", MEDIUM, (a, b), symbol=sym, file=_file_of(sym),
                      detail={"symbol": sym, "kinds": {a: in_a, b: in_b}})


def _route_change(change, route):
    """What one session did to the route `route` (the one under the finding's method and path)."""
    out = {"kind": change.kind, "handler": route["handler"], "file": route["file"], "line": route["line"],
           "from": "", "to": ""}
    if change.kind == "changed":
        if route is change.to:
            out["from"] = f"{change.route['method']} {change.route['path']}"
        else:
            out["to"] = f"{change.to['method']} {change.to['path']}"
    return out


def same_route(a, b, routes):
    """O5: both sessions changed the same route (one app's method and pattern: the same URLs, whatever
    each named its captures), each as sure of it as can be.
    routes(sid) gives that session's livemap.routes.RouteView, or None while it is not known.
    The key keeps a "|" in a path out of its separators."""
    ra, rb = routes(a), routes(b)
    if ra is None or rb is None:
        return
    for key in sorted(set(ra.touched) & set(rb.touched)):
        (ca, route_a), (cb, route_b) = ra.touched[key], rb.touched[key]
        changed_routes = (ca.route, ca.to, cb.route, cb.to)
        if any(route["confidence"] != EXACT for route in changed_routes if route is not None):
            continue
        _, method, pattern = key
        yield Finding(f"O5|{method} {pattern.replace('|', '%7C')}|{a}|{b}", "O5", STRONG, (a, b),
                      symbol=route_a["handler"], file=route_a["file"],
                      detail={"method": method, "path": route_a["path"], "framework": route_a["framework"],
                              "changes": {a: _route_change(ca, route_a), b: _route_change(cb, route_b)}})


def _ts_uses(change, sym, imports):
    """({file: [{"symbol": file, "lines"}]}, {file: the breaking reasons its uses run into}) for the
    files that import a TypeScript export and use it in a way `change` can break: every use, with
    no reasons, when the change does not say which uses it breaks."""
    module, name = sym.split("::", 1)
    if imports is None or name == "*":
        return {}, {}
    removed = change.kind == "removed"                   # a re-export by name breaks as well
    if not change.breaks:
        found = imports.uses(module, name, removed=removed)
        return {path: [{"symbol": path, "lines": lines}] for path, lines in found.items()}, {p: set() for p in found}
    lines, why = {}, {}
    for reason, conditions in change.breaks.items():
        for path, found in imports.uses(module, name, conditions, removed=removed).items():
            lines.setdefault(path, set()).update(found)
            why.setdefault(path, set()).add(reason)
    return {path: [{"symbol": path, "lines": sorted(found)}] for path, found in sorted(lines.items())}, why


def contract_uses(changer, user, views, graphs, ts_uses=None, latent=True):
    """O3 and O4: what `changer` broke or removed, used in `user`'s copy of the code; latent
    where `user` is not changing the file (only with `latent`: a teammate's branch has nobody
    here to tell before an edit). ts_uses(sid): that session's TypeScript imports, or None
    (TypeScript contracts off, or not known yet)."""
    allow_latent = latent
    files = set(views[user].files)
    graph, imports = None, None
    for sym, change in sorted(views[changer].symbols.items()):
        gone = _gone_from(views[changer], change)            # moved, and not importable where it was
        if change.contract != BREAKING and not gone:
            continue
        target = change.moved_from or sym                    # where the other session's code finds it
        removed = change.kind == "removed"
        typescript = change.language == "typescript"
        by_file, why = {}, {}
        if typescript:
            if imports is None and ts_uses is not None:
                imports = ts_uses(user)
            by_file, why = _ts_uses(change, target, imports)
        else:
            if graph is None:
                graph = graphs(user)
                if graph is None:
                    graph = False
            if graph is False:
                continue
            uses = ([(u, lines, []) for u, (lines, _) in sorted(_uses(graph, target).items())] if gone
                    else _breaking_uses(change, graph, target))
            for use, lines, hit in uses:
                by_file.setdefault(_file_of(use), []).append({"symbol": use, "lines": lines})
                why.setdefault(_file_of(use), set()).update(hit)
            if removed or gone:                              # from m import name fails as the file loads
                for path, lines in _importers(graph, target).items():
                    if path not in by_file:
                        by_file[path], why[path] = [{"symbol": path, "lines": lines}], set()
        latent_left = MAX_LATENT
        for path, uses in sorted(by_file.items(), key=lambda kv: (kv[0] not in files, kv[0])):
            latent = path not in files
            if latent:
                if latent_left <= 0 or not allow_latent:
                    continue
                latent_left -= 1
            rule = "O4" if removed else "O3"
            reasons = _reasons(change, why[path])
            if gone:
                reasons.append(f"no longer importable from {_file_of(target)}")
            detail = {"symbol": target, "kind": change.kind, "moved_to": sym if change.moved_from else "",
                      "uses": uses, "latent": latent, "reasons": reasons}
            if typescript:
                detail.update(language="typescript", heuristic=True, evidence="import",
                              source="source" if change.heuristic else "compiler")
            yield Finding(f"{rule}|{target}|{changer}|{user}|{path}", rule, MEDIUM if typescript else STRONG,
                          tuple(sorted((changer, user))), changer=changer, receiver=user, symbol=target, file=path,
                          detail=detail)


def left_behind(changer, views, base_graphs, graphs=None):
    """O6: callers of what `changer` broke that no live session has updated: changed so that, in
    its own copy of the code, their calls no longer break."""
    graph = base_graphs(changer)
    if graph is None:
        return
    changed = _changed_callers(views)
    for sym, change in sorted(views[changer].symbols.items()):
        if change.contract != BREAKING or change.language == "typescript":
            continue
        target = change.moved_from or sym
        names = (target, sym) if sym != target else (target,)
        visible = _visible(change, _new_signature(views[changer], change))
        old_name = target.split("::")[-1].rsplit(".", 1)[-1]
        memo = {}

        def copy_of(sid, names=names, memo=memo):
            if sid not in memo:
                g = graphs(sid) if graphs is not None else None
                memo[sid] = None if g is None else (g, [_uses(g, n) for n in names])
            return memo[sid]
        left, why = [], set()
        for use, lines, hit in _breaking_uses(change, graph, target):
            if not _updated(change, visible, changed.get(use, ()), copy_of, old_name):
                left.append({"symbol": use, "file": _file_of(use), "lines": lines})
                why.update(hit)
        if left:
            yield Finding(f"O6|{target}|{changer}", "O6", STRONG, (changer,), changer=changer, symbol=target,
                          file=_file_of(target),
                          detail={"symbol": target, "kind": change.kind, "reasons": _reasons(change, why),
                                  "left": left})


def _within(path, folder):
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _meet(x, y):
    """The narrower of two planned items when they overlap, else None. An item: {"path", "symbol",
    "how", "kind"}; a function's path is its file."""
    if x["symbol"] and y["symbol"]:
        return x if x["symbol"] == y["symbol"] else None
    if _within(x["path"], y["path"]):
        return x if x["symbol"] or not y["symbol"] else y
    if _within(y["path"], x["path"]):
        return y if y["symbol"] or not x["symbol"] else x
    return None


def _same_item(x, y):
    return (x["path"], x["symbol"]) == (y["path"], y["symbol"])


def declared_work(a, b, planned):
    """O7: the items `a` and `b` both declared or claimed. `planned`: {session id: [item]}. Each
    session is named by one of its items that met: a claimed one over a declared one, then the
    item the finding is about. Where that item is broader (a claimed folder that holds a declared
    file, say), the finding keeps it in ``named``, so its notes can say what that session named."""
    met = {}
    for x in planned.get(a, ()):
        for y in planned.get(b, ()):
            item = _meet(x, y)
            if item is None:
                continue
            named = met.setdefault(item["symbol"] or item["path"], (item, {}))[1]
            for sid, z in ((a, x), (b, y)):
                rank = (z["how"] == "claimed", _same_item(z, item))
                if sid not in named or rank > (named[sid]["how"] == "claimed", _same_item(named[sid], item)):
                    named[sid] = z
    for what, (item, named) in sorted(met.items()):
        detail = {"what": what, "kind": "symbol" if item["symbol"] else "path",
                  "how": {sid: named[sid]["how"] for sid in (a, b)}}
        until = {sid: z["until"] for sid, z in named.items() if z.get("until")}
        if until:                                        # a teammate's claim: when it ends, for the note
            detail["until"] = until
        broader = {sid: {"kind": z.get("kind") or ("symbol" if z["symbol"] else "path"), "path": z["path"],
                         "symbol": z["symbol"]} for sid, z in named.items() if not _same_item(z, item)}
        if broader:
            detail["named"] = broader
        yield Finding(f"O7|{what}|{a}|{b}", "O7", MEDIUM, (a, b), symbol=item["symbol"], file=item["path"],
                      detail=detail)


def evaluate(views, graphs, base_graphs, hooked=None, planned=None, routes=None, ts_uses=None,
             others=frozenset(), apart=None, evidence=None, composes=None):
    """Every finding among the sessions of one repository.

    views: {session id: SessionView}; graphs(sid) and base_graphs(sid) give that session's code
    graph and its base commit's graph, or None while they are not ready (then the rules that
    need them wait, and the rest still run). hooked: the sessions whose agent's hooks deliver
    notes, the only ones W1 is about (None: W1 does not run). planned: {session id: [item]},
    what each declared or claimed, for O7 (None: O7 does not run). routes(sid): that session's
    route changes, or None while they are not known, for O5 (None: O5 does not run).
    ts_uses(sid): that session's TypeScript imports, for O3 and O4 about TypeScript.
    others: teammates' sessions: never compared with each other, no O6 of their own, never the
    receiver of a latent finding. apart(a, b): a pair not to compare (one's copy holds the
    other's commits). evidence(sid): "commits" or "record"; a record-only changer's O3 and O4
    are medium. composes(a, b, path): whether two sessions' changes to a file merge without a
    conflict, for O2."""
    out = {}
    ids = sorted(views)

    def compared(a, b):
        return not ((a in others and b in others) or (apart is not None and apart(a, b)))
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if not compared(a, b):
                continue
            shared = one_folder(a, b, views)
            found = list(same_file(a, b, views))
            if not shared:
                by_route = list(same_route(a, b, routes)) if routes is not None else []
                handlers = {c["handler"] for f in by_route for c in f.detail["changes"].values()}
                found += [f for f in same_function(a, b, views, composes)
                          if f.symbol not in handlers]                                    # O5 says it
                found += by_route
            elif hooked is not None and a in hooked and b in hooked:
                found += same_folder(a, b, views)
            if planned:
                found += declared_work(a, b, planned)
            for f in found:
                out[f.key] = f
        for b in ids:
            if b != a and compared(a, b) and not one_folder(a, b, views):
                for f in contract_uses(a, b, views, graphs, ts_uses, latent=b not in others):
                    out[f.key] = _from_teammate(f, evidence) if a in others else f
        if a not in others:                         # a teammate's machine tells them of their callers
            for f in left_behind(a, views, base_graphs, graphs):
                out[f.key] = f
    return [out[k] for k in sorted(out)]


def _from_teammate(f, evidence):
    """A teammate's change: say what it was read from; only their record says it: medium."""
    seen = evidence(f.changer) if evidence is not None else "commits"
    if "evidence" not in f.detail:                  # TypeScript's own evidence (its imports) stays
        f.detail["evidence"] = seen
    if seen == "record":
        f.strength = MEDIUM
    return f
