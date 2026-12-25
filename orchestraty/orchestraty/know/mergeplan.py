"""The merge plan: every open branch of a repository, what each changed, where they overlap, the order
to merge them in, and the check to run after each step. It advises; the person merges. It never
merges, rebases or runs anything.

The open branches and their facts are know.branches': the sessions' branches here, cloud agents' and
teammates', whose work is not on the default branch yet. Their order:

* a branch based on another (stacked work) comes after it;
* a branch that changes something another uses comes before it: the rule orch merge-order gives
  (an open O3 or O4 finding, not latent: a file one is changing uses what the other broke or
  removed), made a full order across all open branches;
* branches that must each come before the other, by either rule, are one step: merge them
  together, or agree first;
* among the branches that can go next: the one with fewer overlaps first (the open findings it
  shares with other open branches), then the one ready earlier (know.merges: pushed, its session
  ended, or first seen), then by name.

Each step tells the branch, what it changes (its files, and its contract changes with the places
that call them), and what to do right after it: the together check's command when that is on for
the repository, else run your tests, naming the test files that call the functions it changes;
then which later branches to update before they merge, and why (they use what it changes, or they
are based on it).

It reads the record and git as know.branches does, changing neither, and runs no test, no check
and no command of the user's. It shows paths, functions, contracts, rule ids, sessions, agents,
branches, commit ids and times.
"""
import calendar
import os
import time
from datetime import datetime

from orchestraty import adapters, config, gitio, together
from orchestraty.coordinator.record import Record, repo_name
from orchestraty.delivery.notes import printable
from orchestraty.feedback import Refused
from orchestraty.know import branches, merges

PLAN_SCHEMA = 1
USES = ("O3", "O4")              # what orch merge-order orders by
CONTRACTS = ("breaking", "review")
MAX_NAMES = 6                    # names in one line of the text; --json has them all
MAX_NAME = 120
ZONE = None                      # a fixed time zone to tell times in instead of the computer's (tests)


def _iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


# ------------------------------------------------------------------------------- the plan
def collect(state, folder, now=None):
    """The merge plan of the repository holding `folder` (a git repository the record has)."""
    common_dir = _repository(state, folder)
    try:
        facts = branches.open_branches(state, common_dir, places=True)
    except (gitio.GitError, gitio.UntrustedRepositoryError, OSError) as exc:
        raise Refused(f"the branches of {repo_name(common_dir)} cannot be read: {exc}") from None
    return plan(state, facts, now)


def plan(state, facts, now=None):
    """The merge plan of the open branches `facts` (know.branches.open_branches' answer)."""
    now = time.time() if now is None else now
    cfg = config.load(state)
    common_dir = facts["repository"]["common_dir"]
    check = together.settings(cfg, common_dir)
    found, ready = [], {}
    if os.path.exists(state.record):
        record = Record(state.record, readonly=True)
        try:
            repo_id = record.known_repo(common_dir)
            found = [f for f in record.findings(repo_id)] if repo_id is not None else []
            recorded = merges.recorded(record)
        finally:
            record.close()
        for (sid, branch), got in recorded.items():
            if merges.READY in got:
                ready.setdefault((sid, branch), got[merges.READY][0])
    open_ = {b["key"]: b for b in facts["branches"]}
    owner = {sid: b["key"] for b in facts["branches"] for sid in b["sessions"]}
    uses = _uses(found, owner)
    edges = {k: set() for k in open_}
    for b in facts["branches"]:
        if b["parent"] in open_:
            edges[b["parent"]].add(b["key"])                # a parent before its children
    for (changer, user) in uses:
        edges[changer].add(user)                            # what is changed before what uses it
    when = {k: _ready(b, ready) for k, b in open_.items()}
    steps = _order(open_, edges, when)
    out = []
    for i, members in enumerate(steps, 1):
        later = [k for group in steps[i:] for k in group]
        out.append(_step(i, members, open_, uses, later, check, when, edges))
    return {"schema": PLAN_SCHEMA, "as_of": _iso(now), "repository": facts["repository"],
            "defaults": facts["defaults"],
            "together": {"on": check["on"] and bool(check["command"]), "command": check["command"] if check["on"] else ""},
            "branches": len(open_), "steps": out, "unread": facts["unread"]}


def _uses(found, owner):
    """{(changer's branch, user's branch): {symbol: rule}} from the open O3 and O4 findings between
    the sessions on two open branches."""
    out = {}
    for f in found:
        if f["rule"] not in USES or f["detail"].get("latent") or not (f["changer"] and f["receiver"]):
            continue
        a, b = owner.get(f["changer"]), owner.get(f["receiver"])
        if a and b and a != b:
            out.setdefault((a, b), {})[f["symbol"]] = f["rule"]
    return out


def _ready(b, ready):
    """When the branch was ready (seconds), the earliest of its sessions', or None."""
    times = [ts for sid in b["sessions"] for (s, branch), ts in ready.items() if s == sid and branch == b["branch"]]
    return min(times) / 1e9 if times else None


def _order(open_, edges, when):
    """[[branch key]]: the steps in order, a cycle of branches as one step."""
    groups = _cycles(sorted(open_), edges)
    of = {k: i for i, group in enumerate(groups) for k in group}
    after = {i: set() for i in range(len(groups))}
    for u, vs in edges.items():
        for v in vs:
            if of[u] != of[v]:
                after[of[u]].add(of[v])
    waiting = {i: 0 for i in after}
    for i, vs in after.items():
        for v in vs:
            waiting[v] += 1

    def rank(i):
        members = groups[i]
        shared = {f["key"] for k in members for f in open_[k]["shared"]}
        times = [when[k] for k in members if when[k] is not None]
        return (len(shared), min(times) if times else float("inf"), min(open_[k]["name"] for k in members), i)
    can = sorted((i for i, n in waiting.items() if n == 0), key=rank)
    out = []
    while can:
        i = can.pop(0)
        out.append(sorted(groups[i], key=lambda k: (open_[k]["name"], k)))
        for v in sorted(after[i]):
            waiting[v] -= 1
            if waiting[v] == 0:
                can.append(v)
        can.sort(key=rank)
    return out


def _cycles(nodes, edges):
    """The strongly connected groups of `nodes` (Tarjan's), each a list; a node alone is a group."""
    index, low, on, stack, out, counter = {}, {}, set(), [], [], [0]

    def visit(v):
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on.add(v)
        for w in sorted(edges.get(v, ())):
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in on:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            group = []
            while True:
                w = stack.pop()
                on.discard(w)
                group.append(w)
                if w == v:
                    break
            out.append(sorted(group))
    for v in nodes:
        if v not in index:
            visit(v)
    return out


def _step(i, members, open_, uses, later, check, when, edges):
    """One step of the plan: its branches, what they change, the check after it, the branches to update."""
    names = {k: b["name"] for k, b in open_.items()}
    out = {"step": i, "together": len(members) > 1, "why_together": [], "branches": [], "check": {}, "update": []}
    if len(members) > 1:
        for a in members:
            for b in members:
                if a != b and b in edges[a]:
                    if (a, b) in uses:
                        out["why_together"].append({"key": b, "name": names[b], "uses": sorted(uses[(a, b)]),
                                                    "of": {"key": a, "name": names[a]}, "based_on": False})
                    if open_[b]["parent"] == a:
                        out["why_together"].append({"key": b, "name": names[b], "uses": [],
                                                    "of": {"key": a, "name": names[a]}, "based_on": True})
    tests = set()
    for k in members:
        b = open_[k]
        contracts = [{"symbol": s["symbol"], "kind": s["kind"], "contract": s["contract"],
                      "reasons": list(s.get("reasons") or []), "used_by": list(s.get("used_by") or [])}
                     for s in b["symbols"] if s["contract"] in CONTRACTS or s["kind"] == "removed"]
        tests.update(t for s in b["symbols"] for t in s.get("test_files") or [])
        out["branches"].append({
            "key": k, "name": b["name"], "kind": b["kind"], "branch": b["branch"], "sessions": b["sessions"],
            "agents": b["agents"], "live": b["live"], "tip": b["tip"], "base": b["base"],
            "ready": _iso(when[k]) if when[k] is not None else None, "overlaps": len(b["shared"]),
            "parent": {"key": b["parent"], "name": names.get(b["parent"], b["parent"])} if b["parent"] else None,
            "files": [{"path": p, "status": st} for p, st in b["files"].items()], "contracts": contracts})
    on = check["on"] and bool(check["command"])
    out["check"] = {"together": on, "command": check["command"] if on else "", "test_files": sorted(tests)}
    for k in later:
        why = []
        for m in members:
            if (m, k) in uses:
                why.append({"of": {"key": m, "name": names[m]}, "uses": sorted(uses[(m, k)]), "based_on": False})
            if open_[k]["parent"] == m:
                why.append({"of": {"key": m, "name": names[m]}, "uses": [], "based_on": True})
        if why:
            out["update"].append({"key": k, "name": names[k], "why": why})
    return out


def _repository(state, folder):
    """The git folder of the repository holding `folder`, which the record must have."""
    path = os.path.abspath(folder)
    if not os.path.isdir(path):
        raise Refused(f"{path} is not a folder")
    try:
        info = gitio.worktree_info(path)
    except (gitio.GitError, gitio.UntrustedRepositoryError) as exc:
        raise Refused(str(exc)) from None
    if info is None:
        raise Refused(f"{path} is in no git repository: run it in one, or name one with --repo")
    known = False
    if os.path.exists(state.record):
        record = Record(state.record, readonly=True)
        try:
            known = record.known_repo(info["common_dir"]) is not None
        finally:
            record.close()
    if not known:
        raise Refused(f"the record has no session in {repo_name(info['common_dir'])}: it knows a repository once "
                      "an agent works in it while it is watched (orch watch)")
    return info["common_dir"]


# ------------------------------------------------------------------------------- the words
def _p(text, limit=MAX_NAME):
    return printable(text or "?", limit)


def _names(items, limit=MAX_NAMES):
    """a.py, b.py and c.py; past `limit`, how many more."""
    items = list(items)
    if not items:
        return ""
    if len(items) > limit:
        return ", ".join(items[:limit]) + f" and {len(items) - limit} more"
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _count(n, one, many=None):
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _symbol(symbol):
    """charge in a.py"""
    path, _, name = symbol.partition("::")
    return f"{_p(name)} in {_p(path)}" if name else _p(symbol)


def _agents(b):
    if b["kind"] == branches.CLOUD:
        return "a cloud agent"
    if b["kind"] == branches.TEAM:
        return "a teammate's" + (f": {', '.join(adapters.title(a) for a in b['agents'])}" if b["agents"] else "")
    return ", ".join(adapters.title(a) for a in b["agents"]) or "?"


def _changes(b, who=""):
    """The lines that say what a branch changes."""
    status = {"A": " (added)", "D": " (deleted)"}
    lines = [f"{who}changes {_count(len(b['files']), 'file')}: "
             + _names([_p(f["path"]) + status.get(f["status"], "") for f in b["files"]])] if b["files"] else [
        f"{who}changes no file the record names"]
    for c in b["contracts"]:
        verdict = "removed" if c["kind"] == "removed" else c["contract"]
        reasons = [_p(r, 80) for r in c["reasons"] if r != "removed"]
        line = f"{_symbol(c['symbol'])}: {verdict}" + (f" ({'; '.join(reasons)})" if reasons else "")
        line += (f", used by {_names([_p(u) for u in c['used_by']])}" if c["used_by"] else ", used by nothing here")
        lines.append("  " + line)
    return lines


def _because(w, subject="it"):
    """Why a branch goes after another: it is based on it, or it uses what it changes."""
    if w["based_on"]:
        return f"{subject} is based on {_p(w['of']['name'])}"
    return f"{subject} uses {_names([_symbol(s) for s in w['uses']])}, which {_p(w['of']['name'])} changes"


def _stamp(iso):
    """Wed 23 Dec 10:15, local time."""
    seconds = calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ"))
    t = datetime.fromtimestamp(seconds, ZONE) if ZONE is not None else datetime.fromtimestamp(seconds)
    return f"{t:%a} {t.day} {t:%b %H:%M}"


def render(data):
    """The merge plan as orch merge-plan prints it."""
    repo = _p(data["repository"]["name"])
    default = _p(data["defaults"][0]["name"]) if data["defaults"] else "the default branch"
    if not data["steps"]:
        return f"No open branches in {repo}: nothing to merge into {default}.\n" + _unread(data)
    lines = [f"Merge plan for {repo}, into {default}: {_count(data['branches'], 'open branch', 'open branches')} "
             f"in {_count(len(data['steps']), 'step')}. It advises; you merge."]
    for s in data["steps"]:
        lines.append("")
        bs = s["branches"]
        if s["together"]:
            lines.append(f"{s['step']}. {_names([_p(b['name']) for b in bs], limit=len(bs))}, together: "
                         + "; ".join(_because(w, _p(w["name"])) for w in s["why_together"])
                         + ". Merge them together, or agree first.")
            for b in bs:
                lines += ["   " + x for x in _changes(b, f"{_p(b['name'])} ")]
        else:
            b = bs[0]
            ready = f"; ready {_stamp(b['ready'])}" if b["ready"] else ""
            lines.append(f"{s['step']}. {_p(b['name'])} ({_agents(b)}{ready})")
            lines += ["   " + x for x in _changes(b)]
        lines.append("   then " + _check(s))
        for u in s["update"]:
            lines.append(f"   then update {_p(u['name'])} before it merges: " + "; ".join(_because(w) for w in u["why"]))
    return "\n".join(lines) + "\n" + _unread(data)


def _check(s):
    c = s["check"]
    if c["together"]:
        return f"run `{_p(c['command'], 200)}`, the together check's command for this repository"
    if c["test_files"]:
        return f"run your tests, at least {_names([_p(t) for t in c['test_files']])}: they call what it changes"
    return "run your tests (no test calls what it changes)"


def _unread(data):
    return "".join(f"Not read: {_p(u['name'])} ({_p(u['why'])}).\n" for u in data["unread"])


def short_lines(data):
    """One line per branch, in order: the merge plan as --short and the digest give it."""
    lines = []
    for s in data["steps"]:
        for b in s["branches"]:
            others = [_p(o["name"]) for o in s["branches"] if o["key"] != b["key"]]
            lines.append(f"{s['step']}. {_p(b['name'])}"
                         + (f", together with {_names(others)} (or agree first)" if others else ""))
    return lines


def render_short(data):
    if not data["steps"]:
        return render(data)
    return "\n".join(short_lines(data)) + "\n" + _unread(data)
