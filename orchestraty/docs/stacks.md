# Stacked work

Agents build on each other's unmerged branches: one session starts from another's commits, before that work is merged. Orchestraty watches such stacks. When the branch a session builds on changes in a way that matters to it, its agent hears, and the branch it builds on shows that it has a child.

```bash
orch config stacks          # on by default
orch config stacks off      # stop following stacks
orch config stacks on
```

`orch config` lists it beside steer, wake, track and digest, and `orch doctor` says whether it is on.

## When a session builds on another

A session here (the child) builds on another (the parent) when its base commit, where it started, is on the parent's own work: on the parent's branch, past where the parent left the default branch, and not on the default branch itself. The parent is a live session here, a teammate's branch (`orch team on`) or a cloud agent's (`orch remote on`). Two sessions on one branch, or in one folder, are one line of work, not a stack. Once the parent is merged into the default branch, by a merge, a fast-forward, a squash or a rebase (as [`orch events`](events-json.md) logs it), the stack is over: S1 and S2 end, and the rules run again at once.

## The rules

| Rule | Fires when | Strength |
| --- | --- | --- |
| S1 | the branch a session builds on moved on past what the session's copy holds, and changed the contract of a function the session's changes use, or one it changes too | medium |
| S2 | another session builds on this session's branch | weak |

They go through the same findings, notes and delivery as the other rules, under the same silence rule: one note per finding per session, notes kept to their length, and no note at all for a weak finding.

**S1** reads the parent's commits that the child's copy does not have: from the newest commit both hold to the parent's tip. It looks at the contract changes those commits make, rated as a session's own change is rated: a change that breaks callers or is worth a review, a removal, a move. One counts when the child's changes use that function (a call or an inheritance in a file the child is changing, in its own copy of the code), or when the child changes that function too. The child's agent gets one note with its next step: which function, how its contract changed, in which commits, where the child uses it, and what to do: update from the parent (merge its branch in, or rebase onto it), then check those uses.

```text
Orchestraty: This session builds on the work of another Claude Code session (worktree wt-a, branch feat-a), and that branch has moved on: in 1 commit your copy does not have (5be1c0d2e3f4), it changed the contract of charge in a.py: default of currency changed. Your changes use it: use in c.py (line 5). Update from that branch before you go on (merge it into yours, or rebase onto it), then check these uses against the new form. Static calls inside functions only; calls at module level and dynamic calls are not analysed.
```

For a teammate's branch the note names them by their handle and the branch, and says that nobody on that branch is told from here.

S1 does not fire:

- when the parent only moved on with work the child does not use or change;
- once the child has updated from the parent: its copy holds those commits, and the finding is resolved;
- once the parent is merged into the default branch, a squash or a rebase included;
- when another rule already gives the pair a finding on that function, such as an O3 for a breaking change one of the child's calls runs into: that finding says it.

**S2** says only that a branch builds on this one: it shows in `orch status` (`weak    S2  3f9c2a1b builds on 7d21e0c4 (feat-b on feat-a)`, the two sessions by the start of their ids) and in `orch why` for the parent's session, never as a note.

## No note about a change both copies share

The child's copy already has the parent's work up to its base, and more once it updates from the parent. So a change of the parent's that the child's copy has is no change between them. Without stacks, the other rules could tell the child of it as one its copy does not show (for a function made async, say, which every call runs into), or tell the parent that the child's use of the new form uses its change. With stacks on, an O2, O3 or O4 between a parent and its child about a function both copies have the very same way, and an O1 about a file both copies have byte for byte, is dropped. Each copy is the session's working copy for the files it changed, and its base commit for the others. When the parent changed a function before the child started and again since, the other rules would measure all of it from where the parent started, part of which the child's copy has: such an O2, or an O3 or O4 of the parent's change, is dropped too, and S1 tells the child what its copy lacks. This holds once the parent is merged as well, since the child's copy still has what it built on.

With `orch config stacks off`, there is no S1 or S2, and a parent and its child are compared as any two sessions.

## What it reads

The coordinator reads git, read-only, where the commits are: in the repository for a parent here, in the shadow repository for a teammate's or a cloud agent's branch. Every answer is kept by the commit and blob ids it is about, which never change, so a pass asks git again only about what moved: which commit is an ancestor of which, the parent's commits a child lacks (at most 200), the contract changes they make, and the commits that changed each function. Nothing is written to the repository; the findings are kept in the record like any other.

`orch why` explains an S1 or S2 like any finding: [why.md](why.md). Their fields in `orch status --json` are in [status-json.md](status-json.md).
