"""What one team fetch brings and keeps: the branches teammates' records name, each by its whole
name, and none of the others; one that is gone from the remote is not asked for again at every
fetch; and the shadow is pruned once it grew."""
import os
import time
from pathlib import Path

import pytest

from orchestraty import remote
from orchestraty.paths import State
from orchestraty.team import store, teamfile
from team_harness import run_git

DAY = 86400


@pytest.fixture
def origin(tmp_path, repo, git):
    path = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", str(path))
    git(repo, "remote", "add", "origin", str(path))
    git(repo, "push", "-q", "origin", "HEAD:refs/heads/main")
    git(path, "symbolic-ref", "HEAD", "refs/heads/main")
    return path


@pytest.fixture
def shadow(state_root, repo):
    return remote.Shadow(State(state_root), str(repo / ".git"))


def branch(origin, name, text):
    """A branch on the remote with one commit of its own, whose one file holds `text`. Its tip."""
    blob = run_git(origin, "hash-object", "-w", "--stdin", data=text.encode("utf-8"))
    tree = run_git(origin, "mktree", data=f"100644 blob {blob}\tnew.txt\n".encode("utf-8"))
    tip = run_git(origin, "commit-tree", tree, "-p", "main", "-m", name, identity=("alice", "alice@example.com"))
    run_git(origin, "update-ref", f"refs/heads/{name}", tip)
    run_git(origin, "pack-refs", "--all")                  # names that differ in case only can then be beside each other
    return tip


def held(shadow, names):
    """{branch: its tip in the shadow} of those of `names` the shadow has."""
    found = {}
    for name in names:
        rc, out = shadow.git(["rev-parse", "--verify", "--quiet", store.head_ref("origin", name)])
        if rc == 0:
            found[name] = out.strip()
    return found


@pytest.fixture
def listings(monkeypatch):
    """How often the remote's branches were listed."""
    asked, heads = [], remote.Shadow.heads
    monkeypatch.setattr(remote.Shadow, "heads", lambda self, *a, **k: asked.append(1) or heads(self, *a, **k))
    return asked


def test_a_branch_whose_name_only_starts_like_a_named_one_is_not_fetched(shadow, origin, listings):
    tip, sibling = branch(origin, "x", "x\n"), branch(origin, "x1", "x1\n")
    assert store.fetch_records(shadow, str(origin), "origin", 1000, {"x": tip})
    assert held(shadow, ("x", "x1")) == {"x": tip}
    assert shadow.git(["cat-file", "-e", tip])[0] == 0 and shadow.git(["cat-file", "-e", sibling])[0] != 0
    assert listings == []                                  # every branch was there: one connection


def test_a_branch_the_remote_lost_is_asked_for_again_in_an_hour_or_for_another_tip(shadow, origin, listings):
    a, b = branch(origin, "feat/a", "a\n"), branch(origin, "feat/b", "b\n")
    names = {"feat/a": a, "feat/b": b}
    assert store.fetch_records(shadow, str(origin), "origin", 1000, names)
    run_git(origin, "update-ref", "-d", "refs/heads/feat/a")
    for now in (1120, 1240, 4600):
        assert store.fetch_records(shadow, str(origin), "origin", now, names)
        assert held(shadow, names) == {"feat/b": b} and len(listings) == 1
    assert store.fetch_records(shadow, str(origin), "origin", 4800, names) and len(listings) == 2
    again = branch(origin, "feat/a", "a, again\n")                           # pushed anew: its record says so
    assert store.fetch_records(shadow, str(origin), "origin", 4920, dict(names, **{"feat/a": again}))
    assert held(shadow, names) == {"feat/a": again, "feat/b": b} and len(listings) == 2
    assert teamfile.read(shadow)["missing"] == {}


def test_a_fetch_that_fails_keeps_what_was_read(shadow, origin):
    tip = branch(origin, "feat/a", "a\n")
    assert store.fetch_records(shadow, str(origin), "origin", 1000, {"feat/a": tip})
    away = Path(str(origin) + ".away")
    origin.rename(away)
    assert not store.fetch_records(shadow, str(origin), "origin", 1120, {"feat/a": tip})
    assert held(shadow, ("feat/a",)) == {"feat/a": tip} and teamfile.read(shadow)["fetch"]["failures"] == 1
    away.rename(origin)
    assert store.fetch_records(shadow, str(origin), "origin", 1240, {"feat/a": tip})


def test_a_branch_takes_the_place_of_a_folder(shadow, origin):
    inner = branch(origin, "feat/x", "x\n")
    assert store.fetch_records(shadow, str(origin), "origin", 1000, {"feat/x": inner})
    run_git(origin, "update-ref", "-d", "refs/heads/feat/x")
    outer = branch(origin, "feat", "feat\n")
    assert store.fetch_records(shadow, str(origin), "origin", 1120, {"feat": outer, "feat/x": inner})
    assert held(shadow, ("feat", "feat/x")) == {"feat": outer}


def test_branches_in_folders_that_differ_in_case_only_are_told_apart(shadow, origin):
    """On Windows and macOS git would keep both in one folder, and list the second under the
    first one's name: the teammate's branch would count as gone."""
    tips = {name: branch(origin, name, name + "\n") for name in ("Feature/login", "feature/signup", "feature/Login")}
    for now in (1000, 1120):
        assert store.fetch_records(shadow, str(origin), "origin", now, tips)
        store.drop_unnamed(shadow, "origin", tips)
        assert held(shadow, tips) == tips


def test_branches_no_record_names_any_more_are_dropped(shadow, origin):
    tips = {name: branch(origin, name, name + "\n") for name in ("feat/a", "feat/b")}
    assert store.fetch_records(shadow, str(origin), "origin", 1000, tips)
    shadow.git(["update-ref", "refs/orch-team/origin/heads/feat/a", tips["feat/a"]])      # where 0.3.0 kept it
    store.drop_unnamed(shadow, "origin", {"feat/b": tips["feat/b"]})
    rc, out = shadow.git(["for-each-ref", "--format=%(refname)", "refs/orch-team/origin/heads/"])
    assert out.split() == [store.head_ref("origin", "feat/b")]


def test_the_shadow_is_pruned_once_it_grew(shadow, origin, monkeypatch):
    kept = branch(origin, "feat/a", "kept\n")
    dropped = branch(origin, "feat/b", os.urandom(8000).hex())
    assert store.fetch_records(shadow, str(origin), "origin", 1000, {"feat/a": kept, "feat/b": dropped})
    store.drop_unnamed(shadow, "origin", {"feat/a": kept})
    old = time.time() - 4 * DAY
    for path in (Path(shadow.path) / "objects").rglob("*"):
        if path.is_file():
            os.utime(path, (old, old))
    rc, recent = shadow.git(["hash-object", "-w", "--stdin"], data=b"what a trial merge wrote\n")
    now = time.time()
    assert store.tidy(shadow, now) is False and shadow.git(["cat-file", "-e", dropped])[0] == 0      # it is small
    monkeypatch.setattr(store, "PRUNE_GROWTH", 1)
    assert store.tidy(shadow, now + DAY - 60) is False                      # looked at less than a day ago
    assert store.tidy(shadow, now + DAY + 60) is True
    assert shadow.git(["cat-file", "-e", dropped])[0] != 0
    assert shadow.git(["cat-file", "-e", kept])[0] == 0 and shadow.git(["cat-file", "-e", recent.strip()])[0] == 0
    assert store.tidy(shadow, now + 2 * DAY + 120) is False                 # it has not grown since


def test_a_shadow_that_cannot_be_pruned_is_tried_again_a_day_later(shadow, origin, monkeypatch):
    assert store.fetch_records(shadow, str(origin), "origin", 1000)
    monkeypatch.setattr(store, "PRUNE_GROWTH", 0)
    tries = []

    def fails(self, older):
        tries.append(older)
        raise remote.ShadowBroken("missing blob")
    monkeypatch.setattr(remote.Shadow, "prune", fails)
    with pytest.raises(remote.ShadowBroken):
        store.tidy(shadow, 5000)
    assert store.tidy(shadow, 5120) is False and len(tries) == 1
