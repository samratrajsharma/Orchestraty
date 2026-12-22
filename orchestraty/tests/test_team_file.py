"""shadows/<key>.team.json, which the coordinator's loop and its team threads all keep parts of.
On Windows a file another handle has open cannot be replaced, nor opened while it is replaced."""
import os
import subprocess
import threading
from types import SimpleNamespace

import pytest

from orchestraty.team import pushwatch, teamfile


@pytest.fixture
def shadow(tmp_path):
    return SimpleNamespace(team_path=str(tmp_path / "shadows" / "key.team.json"))


def refusing(times, real):
    """`real`, refused as Windows refuses a file in use, the first `times` calls."""
    left = [times]

    def call(*args):
        if left[0]:
            left[0] -= 1
            raise PermissionError(13, "The process cannot access the file because it is being used")
        return real(*args)
    call.left = left
    return call


def test_a_moment_in_use_is_waited_out(shadow, monkeypatch):
    teamfile.update(shadow, fetch={"ok": True})
    load, replace = refusing(3, teamfile._load), refusing(3, os.replace)
    monkeypatch.setattr(teamfile, "_load", load)
    monkeypatch.setattr(teamfile.os, "replace", replace)
    teamfile.update(shadow, push={"ok": True})
    assert load.left == [0] and replace.left == [0]
    assert teamfile.read(shadow) == {"fetch": {"ok": True}, "push": {"ok": True}}


def test_a_file_that_cannot_be_read_is_never_written_over(shadow, monkeypatch):
    # a read taken for an empty file would drop every other part: the reflog offsets, the store...
    teamfile.update(shadow, reflog={"last_handled": 5}, store="branch")
    monkeypatch.setattr(teamfile, "BUSY_SECONDS", 0.05)
    monkeypatch.setattr(teamfile, "_load", refusing(10 ** 6, teamfile._load))
    assert teamfile.read(shadow) == {}                                    # a reader that may take {}
    with pytest.raises(PermissionError):
        teamfile.read(shadow, strict=True)
    with pytest.raises(PermissionError):
        teamfile.update(shadow, push={"ok": True})
    monkeypatch.undo()
    assert teamfile.read(shadow) == {"reflog": {"last_handled": 5}, "store": "branch"}
    assert os.listdir(os.path.dirname(shadow.team_path)) == ["key.team.json"]         # no temporary file left


def test_threads_never_undo_each_others_parts(shadow):
    # the loop keeps the reflog offsets while the fetch thread and the push thread keep theirs
    teamfile.update(shadow, start=True)

    def keep(part):
        for n in range(150):
            teamfile.update(shadow, **{part: n})
    threads = [threading.Thread(target=keep, args=(part,)) for part in ("reflog", "fetch", "push")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert teamfile.read(shadow) == {"start": True, "reflog": 149, "fetch": 149, "push": 149}


def test_a_reader_holding_the_file_never_makes_a_write_or_a_read_fail(shadow):
    # what orch status, the loop's own reads or a virus scanner do; on Windows the real refusal
    teamfile.update(shadow, n=0)
    stop, seen = threading.Event(), []

    def reader():
        while not stop.is_set():
            try:
                with open(shadow.team_path, "rb") as fh:
                    fh.read()
            except OSError:
                pass                                    # opened while it was replaced: no matter here
    t = threading.Thread(target=reader)
    t.start()
    try:
        for n in range(1, 41):
            teamfile.update(shadow, n=n)
            seen.append(teamfile.read(shadow).get("n"))
    finally:
        stop.set()
        t.join()
    assert seen == list(range(1, 41))


PUSH_LINE = (b"0000000000000000000000000000000000000000 1111111111111111111111111111111111111111 "
             b"Alice <alice@example.com> %d +0000\tupdate by push\n")


def test_a_moment_the_team_file_cannot_be_read_is_no_first_look(tmp_path, shadow, monkeypatch):
    # {} there made the watch start over at the reflog's end, past the push: its record never went
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    log = repo / ".git" / "logs" / "refs" / "remotes" / "origin" / "feat"
    log.parent.mkdir(parents=True)
    log.write_bytes(b"")
    watch = pushwatch.PushWatch(shadow, str(repo / ".git"), "origin")
    assert watch.check(now=1000) is False                                  # its first look
    log.write_bytes(PUSH_LINE % 1001)
    monkeypatch.setattr(teamfile, "BUSY_SECONDS", 0.05)
    monkeypatch.setattr(teamfile, "_load", refusing(10 ** 6, teamfile._load))
    with pytest.raises(PermissionError):
        watch.check(now=1002)
    monkeypatch.undo()
    assert watch.check(now=1003) is True                                   # the push is still found
    assert watch.check(now=1004) is False
