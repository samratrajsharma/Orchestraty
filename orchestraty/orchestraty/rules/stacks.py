"""The rules of stacked work: a session whose base is on another open branch builds on that work.

| Rule | Fires when                                                                | Strength |
|------|---------------------------------------------------------------------------|----------|
| S1   | the branch a session builds on moved on past what the session's copy holds, | medium   |
|      | and changed the contract of a function the session's changes use, or one |          |
|      | the session changes too                                                   |          |
| S2   | another session builds on this session's branch                           | weak     |

A session (the child) builds on another (the parent) when the child's base commit is on the
parent's branch and not on the default branch: it was started from the parent's unmerged work.
The parent is a live session here, a teammate's branch or a cloud agent's branch; the child is a
session here, with a working copy.

S1 reads the parent's commits that the child's copy does not have (from the newest commit both
hold to the parent's tip) and the contract changes they make, as the live map rates a session's
change: breaking or to review, a removal, a move. One counts when the child's changes use that
function (a call or an inheritance from a file the child is changing, in the child's own copy of
the code) or when the child changes that function too. The finding names the function, the
commits that changed it, and what to do: update from the parent. It does not fire when the
parent only moved on with work the child does not touch, once the child has updated from the
parent (its copy holds those commits), once the parent is merged into the default branch (by a
merge, a fast-forward, a squash or a rebase: the stack is over, and S2 ends too), or when another
rule already gives the pair a finding on that function: that finding says it.

S2 says only that a branch builds on this one: status, as weak findings are, never a note.

Stacked work also keeps the other rules from a false note: the parent's change that the child's
copy already has (it was started after that commit, or has updated since) is no change between
them. So an O2, O3 or O4 between a parent and its child, about a function both copies now have
the very same way (the same signature and body, or both without it), is dropped: the child built
on that change, or took it in; and so is an O1 about a file both copies have byte for byte. Each
copy is the session's working copy for the files it changed, and its base commit for the others.
When the parent changed a function before the newest commit both hold and again after it, an O2,
or an O3 or O4 of the parent's change, measures from the parent's base what the child's copy
partly has: it is dropped too, and S1 tells what the child's copy lacks. Both hold once the
parent is merged as well: the child's copy still has what it built on.
"""
from dataclasses import dataclass, field

from orchestraty.rules.overlap import CHANGED_KINDS, MEDIUM, WEAK, Finding, _file_of, _uses

PAIRED = ("O2", "O3", "O4")         # the rules whose finding a stacked pair's shared change can make false
CONTRACTS = ("breaking", "review")


@dataclass
class Stack:
    """One child on its parent's branch, as git says it now.

    base: the child's base commit, on the parent's branch; head: the commit the child's copy is
    at; tip: the parent's tip; shared: the newest commit both hold; commits: the parent's commits
    the child's copy lacks, oldest first; changes: {function as the shared commit has it: {"kind",
    "contract", "reasons", "moved_to", "commits"}}, the contract changes those commits make;
    same(symbol): whether the two copies have that function the very same way, and same_file(path)
    that file byte for byte; built_on(symbol): whether the child's copy already holds part of the
    parent's change of that function, all of the rest committed on the parent's branch (None: not
    known); over: the parent is merged into the default branch, so the pair gives no S1 or S2."""
    child: str
    parent: str
    base: str
    head: str
    tip: str
    shared: str
    commits: list = field(default_factory=list)
    changes: dict = field(default_factory=dict)
    same: object = None
    same_file: object = None
    built_on: object = None
    over: bool = False
    child_branch: str = ""
    parent_branch: str = ""


def _between(f, stack):
    return set(f.sessions) == {stack.child, stack.parent}


def already_shared(found, stacks):
    """The findings without those about a change both copies of a stacked pair already share."""
    out = []
    for f in found:
        stack = next((s for s in stacks if f.rule in PAIRED + ("O1",) and _between(f, s)), None)
        if stack is not None and f.rule in PAIRED and stack.same is not None and f.symbol \
                and stack.same(f.symbol) is True:
            continue                                   # the child built on it, or took it in
        if stack is not None and f.rule in PAIRED and f.symbol and stack.built_on is not None \
                and (f.rule == "O2" or f.changer == stack.parent) and stack.built_on(f.symbol) is True:
            continue                                   # the child built on part of it: S1 tells the rest
        if stack is not None and f.rule == "O1" and stack.same_file is not None and stack.same_file(f.file) is True:
            continue                                   # one file in both copies
        out.append(f)
    return out


def children(stacks):
    """S2: a child builds on the parent's branch, for the parent's status."""
    for s in stacks:
        if s.over:
            continue
        yield Finding(f"S2|{s.parent}|{s.child}", "S2", WEAK, tuple(sorted((s.parent, s.child))), symbol="", file="",
                      detail={"parent": s.parent, "child": s.child, "base": s.base, "branch": s.child_branch,
                              "on": s.parent_branch})


def parent_moved(stacks, views, graphs, found):
    """S1: the parent moved on and changed the contract of a function the child's changes use or
    change too, unless another finding already gives the pair one on that function."""
    for s in stacks:
        if s.over or not s.commits or not s.changes or s.child not in views:
            continue
        told = {f.symbol for f in found if _between(f, s) and f.symbol}
        view = views[s.child]
        mine = {c.moved_from or k for k, c in view.symbols.items() if c.kind in CHANGED_KINDS}
        files = set(view.files)
        graph = None
        for symbol, change in sorted(s.changes.items()):
            if symbol in told or (change.get("moved_to") and change["moved_to"] in told):
                continue
            if change["contract"] not in CONTRACTS and change["kind"] not in ("removed", "moved"):
                continue
            if graph is None:
                graph = graphs(s.child)
                graph = False if graph is None else graph
            uses = []
            if graph is not False:
                for use, (lines, _) in sorted(_uses(graph, symbol).items()):
                    if _file_of(use) in files:
                        uses.append({"symbol": use, "lines": lines})
            changes_it = symbol in mine
            if not uses and not changes_it:
                continue
            yield Finding(f"S1|{symbol}|{s.parent}|{s.child}", "S1", MEDIUM, tuple(sorted((s.parent, s.child))),
                          changer=s.parent, receiver=s.child, symbol=symbol, file=_file_of(symbol),
                          detail={"symbol": symbol, "kind": change["kind"], "contract": change["contract"],
                                  "reasons": list(change["reasons"]), "moved_to": change.get("moved_to") or "",
                                  "commits": list(change["commits"]), "tip": s.tip, "shared": s.shared,
                                  "uses": uses, "changes_it": changes_it, "branch": s.parent_branch,
                                  "latent": False})


def switch_lines(on):
    """What orch config stacks on|off says after the change."""
    if on:
        return ["A session whose base is on another open branch hears when that branch changes the contract of a "
                "function its changes use (S1); orch status shows that a branch builds on the parent's (S2)."]
    return ["Stacked work is not followed: no S1 or S2, and a parent and its child are compared as any two sessions."]


def doctor_line(on):
    """What orch doctor says of stacked work."""
    if on:
        return ("stacked work: on; a session built on another open branch is told when that branch changes a "
                "contract its changes use (orch config stacks off turns it off)")
    return "stacked work: off; orch config stacks on tells a session built on another open branch when it changes"


def evaluate(found, stacks, views, graphs):
    """The findings of the other rules for one repository, with stacked work's: those false for a
    stacked pair dropped, then each pair's S2, and its S1 for what another finding does not say."""
    kept = already_shared(found, stacks)
    out = {f.key: f for f in kept}
    for f in children(stacks):
        out[f.key] = f
    for f in parent_moved(stacks, views, graphs, kept):
        out[f.key] = f
    return [out[k] for k in sorted(out)]
