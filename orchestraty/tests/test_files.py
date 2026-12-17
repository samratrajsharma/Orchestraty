"""Reading a project's own files: regular files only, and never waiting for one. A named pipe, a
device or a socket in a project stops neither its session nor any other."""
import os
import socket
import threading

import pytest

from helpers import spool_event
from orchestraty import config, files
from orchestraty.coordinator import main as cmain
from orchestraty.livemap import snapshots
from orchestraty.livemap.map import LiveMap
from orchestraty.paths import State

CHARGE = "def charge(amount, currency):\n    return amount\n"

with_pipes = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="this system has no named pipes in folders")


def in_time(run, seconds=30):
    """What `run()` returns, from a thread of its own: a read that waits for ever fails the test
    instead of the whole run."""
    out = {}

    def body():
        try:
            out["value"] = run()
        except BaseException as exc:        # noqa: BLE001 - raised again in the test's own thread
            out["error"] = exc
    thread = threading.Thread(target=body, daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), f"still waiting after {seconds} s"
    if "error" in out:
        raise out["error"]
    return out["value"]


def test_a_file_is_read_up_to_one_byte_past_the_limit(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"0123456789")
    assert files.read(str(path), 20) == b"0123456789"
    assert files.read(str(path), 4) == b"01234"                                # longer than 4: the file is larger
    assert files.read_text(str(path), 10) == "0123456789" and files.read_text(str(path), 9) is None


def test_text_is_utf_8_with_one_kind_of_line_end(tmp_path):
    path = tmp_path / "a.ts"
    path.write_bytes("é\r\nb\rc\n".encode("utf-8"))
    assert files.read_text(str(path), 100) == "é\nb\nc\n"
    path.write_bytes("é".encode("latin-1"))
    assert files.read_text(str(path), 100) is None and files.read_text(str(tmp_path / "none"), 100) is None


@pytest.mark.parametrize("what", ["a folder", "nothing", "a device"])
def test_what_is_no_regular_file_is_refused(tmp_path, what):
    path = {"a folder": str(tmp_path), "nothing": str(tmp_path / "none"), "a device": os.devnull}[what]
    with pytest.raises(OSError):
        files.read(path, 10)


@with_pipes
def test_a_named_pipe_is_refused_without_waiting_also_behind_a_link(tmp_path):
    os.mkfifo(tmp_path / "pipe")
    os.symlink(tmp_path / "pipe", tmp_path / "link")
    for name in ("pipe", "link"):
        with pytest.raises(OSError):
            in_time(lambda name=name: files.read(str(tmp_path / name), 10))


@with_pipes
def test_a_path_that_becomes_a_pipe_after_it_was_looked_at_is_refused_without_waiting(tmp_path, monkeypatch):
    os.mkfifo(tmp_path / "pipe")
    (tmp_path / "file").write_text("x", encoding="utf-8")
    as_it_was = os.stat(tmp_path / "file")
    monkeypatch.setattr(files.os, "stat", lambda path: as_it_was)
    with pytest.raises(OSError):
        in_time(lambda: files.read(str(tmp_path / "pipe"), 10))


# ------------------------------------------------------------------ the projects
@with_pipes
def test_pipes_and_sockets_in_a_folder_project_are_left_out(state_root, tmp_path):
    folder = tmp_path / "shop"
    folder.mkdir()
    (folder / "a.py").write_text(CHARGE, encoding="utf-8")
    os.mkfifo(folder / "events")
    os.mkfifo(folder / "b.py")                                  # whatever it is called
    server = socket.socket(socket.AF_UNIX)
    try:
        here = os.getcwd()
        os.chdir(folder)                                        # a socket's path may be 104 characters at most
        server.bind("ipc")
        os.chdir(here)
        root = str(state_root)
        base = in_time(lambda: snapshots.take(root, str(folder)))
        assert list(snapshots.manifest(root, str(folder), base)) == ["a.py"]
        assert in_time(lambda: snapshots.changed_files(root, str(folder), base)) == {}
        os.remove(folder / "a.py")
        os.mkfifo(folder / "a.py")                              # a file the snapshot holds, now a pipe: gone
        assert in_time(lambda: snapshots.changed_files(root, str(folder), base)) == {"a.py": "D"}
    finally:
        server.close()


@with_pipes
def test_a_tracked_file_that_became_a_pipe_is_not_compared(repo, git, state_root):
    lm = LiveMap(State(str(state_root)))
    lm.track({"id": "a", "agent": "claude", "worktree": str(repo), "cwd": str(repo),
              "base_commit": git(repo, "rev-parse", "HEAD")}, "repo-key")
    os.remove(repo / "a.py")
    os.mkfifo(repo / "a.py")
    in_time(lambda: lm.refresh("a"))
    assert lm.views["a"].files == {"a.py": "M"} and lm.views["a"].symbols == {}
    assert lm.views["a"].not_compared == {"a.py": "not readable"}


@with_pipes
def test_a_pipe_in_one_project_does_not_stop_the_sessions_of_another(repo, state_root, tmp_path):
    state = State(str(state_root))
    config.set_watch_all(state, True)
    folder = tmp_path / "shop"
    folder.mkdir()
    (folder / "a.py").write_text(CHARGE, encoding="utf-8")
    os.mkfifo(folder / "events")
    spool_event(state.root, "piped", "SessionStart", folder)
    spool_event(state.root, "plain", "SessionStart", repo)

    def run():
        c = cmain.Coordinator(state)
        try:
            c.step()
            (folder / "a.py").write_text(CHARGE + "\n\ndef tax():\n    return 2\n", encoding="utf-8")
            spool_event(state.root, "piped", "PostToolUse", folder, tool_name="Edit", file_path=str(folder / "a.py"))
            c.step()
            return {s["id"]: c.record.changes(s["id"])[0] for s in c.record.sessions()}
        finally:
            c.close()
    assert in_time(run, 120) == {"piped": {"a.py": "M"}, "plain": {}}
