"""compose: whether git's three-way merge takes two sides' changes to one file without a conflict."""
from orchestraty.rules.compose import compose

BASE = "a\nb\nc\nd\ne\nf\n"


def test_changes_apart_compose():
    assert compose(BASE, BASE.replace("b\n", "B\n"), BASE.replace("e\n", "E\n"))


def test_changes_to_one_line_or_next_to_each_other_do_not():
    assert not compose(BASE, BASE.replace("c\n", "C\n"), BASE.replace("c\n", "X\n"))
    assert not compose(BASE, BASE.replace("c\n", "C\n"), BASE.replace("d\n", "D\n"))        # adjoining, as in git
    assert not compose(BASE, BASE.replace("c\n", "c\nnew\n"), BASE.replace("d\n", "D\n"))   # an insert next to it


def test_identical_sides_and_an_unchanged_side_compose():
    changed = BASE.replace("c\n", "C\n")
    assert compose(BASE, changed, changed)
    assert compose(BASE, changed, BASE)
