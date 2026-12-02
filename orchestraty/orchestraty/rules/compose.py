"""Whether two sessions' changes to one file merge without a conflict, by git's rule.

git's three-way merge takes both sides' changes when the base lines each side changed neither
overlap nor adjoin (two hunks with no unchanged line between them conflict); two sides that made
the same change merge too. O2 uses it: two sessions that changed one function on lines apart have
made changes that compose, and git will take both. Lines are compared as text; the diff is
difflib's, not git's, so on an unusual change the two can disagree, and only towards a conflict
that git would not see: the finding then stays.
"""
import difflib


def _changed(base, side):
    """The base line ranges [start, end] (closed: an insertion is [i, i]) one side changed."""
    matcher = difflib.SequenceMatcher(None, base, side, autojunk=False)
    return [(i1, i2) for tag, i1, i2, _, _ in matcher.get_opcodes() if tag != "equal"]


def compose(base, ours, theirs):
    """Whether git would merge `ours` and `theirs` (texts) over `base` without a conflict."""
    if ours == theirs or ours == base or theirs == base:
        return True
    a, b = base.splitlines(True), ours.splitlines(True)
    mine, other = _changed(a, b), _changed(a, theirs.splitlines(True))
    return not any(i1 <= k2 and k1 <= i2 for i1, i2 in mine for k1, k2 in other)
