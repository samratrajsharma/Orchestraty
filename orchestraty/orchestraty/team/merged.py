"""How much of a teammate's branch is already on the default branch.

Compare the result of a trial merge with the current default tree. A historical fork lets the
comparison find work brought back by a revert, even when the branch tip is still an ancestor.
If only part of the work is outstanding, compare the default commit with the result of the trial.
When a trial conflicts or cannot run, look for stable patches and their reverses in a bounded
history. A shared prefix can supply a better base for the remaining work.

All of it runs in the shadow and uses only local Git objects.
"""
import functools
import re
import subprocess
from collections import namedtuple

from orchestraty import gitio

MAX_COMMITS = 500
Coverage = namedtuple("Coverage", "how view_base view_tip")
# Git swaps the a/ and b/ prefixes with -R. A real revert uses the original order.
PATCH_FLAGS = ["--no-ext-diff", "--no-textconv", "--no-color", "--no-prefix"]


@functools.lru_cache(maxsize=1)
def merge_tree_works():
    """Whether this git has merge-tree --write-tree (2.38 or later)."""
    try:
        out = gitio.run(["--version"], ".")
    except (gitio.GitError, OSError, subprocess.SubprocessError):
        return False
    m = re.search(r"(\d+)\.(\d+)", out)
    return bool(m) and (int(m.group(1)), int(m.group(2))) >= (2, 38)


def merged(shadow, tip, default, base, patch_ids):
    """How the branch counts as merged. An empty string means there is work left."""
    return coverage(shadow, tip, default, base, patch_ids).how


def coverage(shadow, tip, default, base, patch_ids):
    """A merge reason or the two endpoints of an outstanding change, when known."""
    if tip == default:
        return Coverage("ancestor", "", "")
    rc, _ = shadow.git(["merge-base", "--is-ancestor", tip, default])
    ancestor = rc == 0
    if ancestor and (not base or base == tip):
        return Coverage("ancestor", "", "")
    can_merge = merge_tree_works()
    choose_base = can_merge and bool(base) and patch_ids.can_choose_base(shadow)
    if can_merge and (choose_base or not ancestor):
        trial = _trial(shadow, tip, default, base if choose_base else "", ancestor, patch_ids)
        if trial is not None:
            return trial
    if base:
        prefix, undone = _applied(shadow, tip, default, base, patch_ids)
        if prefix == tip:
            return Coverage("ancestor" if ancestor else "patch-id", "", "")
        if prefix != base:
            if choose_base:
                trial = _trial(shadow, tip, default, prefix, ancestor, patch_ids)
                if trial is not None:
                    return trial
            if not ancestor or undone:
                return Coverage("", prefix, tip)
        if undone:
            return Coverage("", base, tip)
    # History can still show that changes landed when redundant merging conflicts with a later edit.
    return Coverage("ancestor" if ancestor else "", "", "")


def _trial(shadow, tip, default, base, ancestor, patch_ids):
    argv = ["merge-tree", "--write-tree", "--no-messages"]
    if base:
        argv.append("--merge-base=" + base)
    rc, out = shadow.git(argv + [default, tip])
    parts = out.split()
    if rc != 0 or not parts:
        return None
    tree = patch_ids.default_tree(shadow, default)
    if not tree:
        return None
    if parts[0] == tree:
        return Coverage("ancestor" if ancestor else "merge-tree", "", "")
    return Coverage("", default, parts[0])


def _whole_patch(shadow, base, tip, reverse=False):
    left, right = (tip, base) if reverse else (base, tip)
    rc, diff = shadow.git(["diff"] + PATCH_FLAGS + [left, right], raw=True)
    if rc != 0 or not diff:
        return ""
    rc, out = shadow.git(["patch-id", "--stable"], data=diff)
    parts = out.split()
    return parts[0] if rc == 0 and parts else ""


def _applied(shadow, tip, default, base, patch_ids):
    """The longest applied prefix and whether a newer reverse patch undid work."""
    history = patch_ids.since(shadow, default, base)
    if not history:
        return base, False
    whole_on = history.get(_whole_patch(shadow, base, tip), MAX_COMMITS)
    whole_off = history.get(_whole_patch(shadow, base, tip, reverse=True), MAX_COMMITS)
    if whole_on == 0:
        return tip, False
    whole_prefix = tip if whole_on < whole_off else base
    whole_undone = whole_off < whole_on
    span = f"{base}..{tip}"
    rc, out = shadow.git(["rev-list", "--first-parent", "--reverse", f"--max-count={MAX_COMMITS + 1}", span])
    commits = out.split() if rc == 0 else []
    if not commits or len(commits) > MAX_COMMITS:
        return whole_prefix, whole_undone
    forward = _patches(shadow, ["--first-parent", span])
    reverse = _patches(shadow, ["--first-parent", "-R", span])
    if forward is None or reverse is None:
        return whole_prefix, whole_undone
    prefix, contiguous, undone = base, True, False
    for commit in commits:
        patch = forward.get(commit)
        if patch:
            # A squash applies the whole branch, but a later revert may undo just one commit.
            on = min(whole_on, history.get(patch, MAX_COMMITS))
            off = min(whole_off, history.get(reverse.get(commit), MAX_COMMITS))
            contiguous = contiguous and on < off
            undone = undone or off < on
        if contiguous:
            prefix = commit
    return prefix, undone


def _patches(shadow, span):
    rc, log = shadow.git(["log", "-p", "--format=commit %H"] + PATCH_FLAGS + span, raw=True)
    if rc != 0:
        return None
    if not log:
        return {}
    rc, out = shadow.git(["patch-id", "--stable"], data=log)
    if rc != 0:
        return None
    return {parts[1]: parts[0] for parts in (line.split() for line in out.splitlines()) if len(parts) == 2}


class PatchIds:
    """The default tree and recent patch evidence shared by a repository's branches."""

    def __init__(self):
        self._kept = {}                 # shadow path -> (default tip, {commit: patch id})
        self._trees = {}                # shadow path -> (default tip, tree)
        self._ranges = {}               # shadow path -> (default tip, by fork)
        self._choose_base = None

    def can_choose_base(self, shadow):
        if self._choose_base is None:
            _, help_text = shadow.git(["merge-tree", "-h"])
            self._choose_base = any(option in help_text for option in ("--merge-base", "--[no-]merge-base"))
        return self._choose_base

    def default_tree(self, shadow, default):
        tip, tree = self._trees.get(shadow.path, ("", ""))
        if tip != default:
            rc, out = shadow.git(["rev-parse", default + "^{tree}"])
            tree = out.strip() if rc == 0 else ""
            if tree:
                self._trees[shadow.path] = (default, tree)
        return tree

    def since(self, shadow, default, base):
        """Patch IDs newest first as positions, restricted to history since this fork."""
        tip, ranges = self._ranges.get(shadow.path, ("", {}))
        if tip != default:
            ranges = {}
            self._ranges[shadow.path] = (default, ranges)
        if base not in ranges:
            rc, out = shadow.git(["rev-list", "--topo-order", f"--max-count={MAX_COMMITS}", f"{base}..{default}"])
            known = self.of(shadow, default) if rc == 0 and out.strip() else {}
            history = {}
            for at, commit in enumerate(out.split() if rc == 0 else ()):
                if commit in known:
                    history.setdefault(known[commit], at)
            ranges[base] = history
        return ranges[base]

    def of(self, shadow, default):
        """{commit: patch id} for the newest 500 commits of `default` that change something."""
        tip, ids = self._kept.get(shadow.path, ("", {}))
        if tip == default:
            return ids
        older = bool(tip) and shadow.git(["merge-base", "--is-ancestor", tip, default])[0] == 0
        span = [f"{tip}..{default}"] if older else [f"--max-count={MAX_COMMITS}", default]
        new = _patches(shadow, ["--topo-order"] + span)
        if new is None:
            return {}
        ids = dict(ids, **new) if older else new
        if older and len(ids) > MAX_COMMITS:
            rc, out = shadow.git(["rev-list", "--topo-order", f"--max-count={MAX_COMMITS}", default])
            newest = set(out.split()) if rc == 0 else set(ids)
            ids = {c: p for c, p in ids.items() if c in newest}
        self._kept[shadow.path] = (default, ids)
        return ids
