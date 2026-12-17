"""The records branch, read: each writer's file under the commit that last changed it, found in one
walk of the branch's history, and no file read that is too large or past what is left of the 4 MiB
of records one fetch may read."""
import subprocess

import pytest

from orchestraty.team import recordfile, store
from team_harness import run_git


class Shadow:
    def __init__(self, path):
        self.path = str(path)

    def exists(self):
        return True

    def git(self, args, raw=False, env=None, data=None):
        proc = subprocess.run(["git", "-C", self.path] + args, input=data, capture_output=True)
        return proc.returncode, proc.stdout if raw else proc.stdout.decode("utf-8", "replace")


@pytest.fixture
def shadow(tmp_path, git):
    path = tmp_path / "shadow.git"
    git(tmp_path, "init", "-q", "--bare", str(path))
    return Shadow(path)


def commit(shadow, files, author, when, parent=""):
    """A commit of the records branch holding exactly `files` ({path: bytes}). Returns it."""
    folders = {}
    for path, data in files.items():
        _, person, name = path.split("/")
        blob = run_git(shadow.path, "hash-object", "-w", "--stdin", data=data)
        folders.setdefault(person, []).append(f"100644 blob {blob}\t{name}\n")
    people = [f"040000 tree {run_git(shadow.path, 'mktree', data=''.join(lines).encode())}\t{person}\n"
              for person, lines in folders.items()]
    records = run_git(shadow.path, "mktree", data="".join(people).encode())
    tree = run_git(shadow.path, "mktree", data=f"040000 tree {records}\trecords\n".encode())
    made = run_git(shadow.path, "commit-tree", tree, *(["-p", parent] if parent else []), "-m", "records",
                   identity=(author, f"{author}@example.com"), when=when)
    run_git(shadow.path, "update-ref", store.STORE.format("origin"), made)
    return made


def device(n):
    return f"{n:012x}"


@pytest.mark.parametrize("walk", [store.MAX_WALK, 2])
def test_each_file_is_read_under_the_commit_that_last_changed_it(shadow, monkeypatch, walk):
    monkeypatch.setattr(store, "MAX_WALK", walk)
    a, b = f"records/alice/{device(1)}.json", f"records/bob/{device(2)}.json"
    first = commit(shadow, {a: b"alice 1", b: b"bob 1"}, "alice", 100)
    second = commit(shadow, {a: b"alice 1", b: b"bob 2"}, "bob", 200, first)
    last = commit(shadow, {a: b"alice 1", b: b"bob 2", "records/not a handle/x.json": b"{}",
                           f"records/carol/{device(3)}.json": b"carol 1"}, "carol", 300, second)
    found = store.branch_writers(shadow, "origin")
    assert [(f.person, f.device, f.size) for f in found] == [
        ("alice", device(1), 7), ("bob", device(2), 5), ("carol", device(3), 7)]
    assert [f.time for f in found] == ([100, 200, 300] if walk > 2 else [0, 200, 300])     # older than the walk: last
    tips = [store.read_file(shadow, "origin", f, 1000) for f in found]
    assert tips == [(first, "alice@example.com", b"alice 1", ""), (second, "bob@example.com", b"bob 2", ""),
                    (last, "carol@example.com", b"carol 1", "")]


def test_a_file_past_the_bytes_left_or_over_256_kib_is_not_read(shadow):
    made = commit(shadow, {f"records/alice/{device(1)}.json": b"x" * 1000,
                           f"records/bob/{device(2)}.json": b" " * (recordfile.MAX_BYTES + 1)}, "alice", 100)
    small, large = store.branch_writers(shadow, "origin")
    assert store.read_file(shadow, "origin", small, 999) == (made, "alice@example.com", None, "cap:bytes")
    assert store.read_file(shadow, "origin", small, 1000).blob == b"x" * 1000
    assert store.read_file(shadow, "origin", large, 10 ** 9) == (made, "alice@example.com", None, "too-large")


def test_no_records_branch_means_no_writers(shadow):
    assert store.branch_writers(shadow, "origin") == []
