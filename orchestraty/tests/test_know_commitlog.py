"""know.commitlog: the coordinator's reading of each worktree's HEAD reflog, on reflog files
written by hand: only whole lines, only commits git made there while the session was live, a
last read once a session ends, nothing lost when the record cannot be written, and the cost of a
pass with nothing new. With real commits: test_know_commits_git.py."""
import logging
import time

from helpers import within_budget
from orchestraty.coordinator.record import Record
from orchestraty.know import commitlog, commits

NS = 1_000_000_000
OLD, ONE, TWO, THREE = "0" * 40, "1" * 40, "2" * 40, "3" * 40


def reflog_line(old, new, when, message):
    return f"{old} {new} Some One <one@example.com> {when} +0100\t{message}\n".encode("utf-8")


def worktree(tmp_path, name="wt"):
    """A folder laid out as a worktree whose git folder is .git: what the reader needs of it."""
    top = tmp_path / name
    (top / ".git" / "logs").mkdir(parents=True)
    return top


def session(sid, top, started, agent="claude", state="live", last_seen=None):
    return {"id": sid, "agent": agent, "repo_id": 1, "cwd": str(top), "worktree": str(top), "branch": "feat",
            "base_commit": OLD, "base_guessed": 0, "started": started * NS,
            "last_seen": (last_seen if last_seen is not None else started) * NS, "state": state, "turn": "",
            "note": ""}


def fake_patch_ids(git_dir, made):
    return {c: "p" + c[1:] for c in made}


def new_log():
    return commitlog.CommitLog(patch_ids=fake_patch_ids, range_patch_id=lambda git_dir, base, tip: "r" + tip[1:])


def a_record(tmp_path, top):
    rec = Record(str(tmp_path / "state" / "record.sqlite"))
    rec.repo_id(str(top / ".git"))
    return rec


def test_only_commits_made_while_the_session_was_live_and_only_whole_lines(tmp_path):
    top = worktree(tmp_path)
    reflog = top / ".git" / "logs" / "HEAD"
    t0 = 1_798_000_000
    reflog.write_bytes(reflog_line(OLD, ONE, t0 - 60, "commit: before the session")       # not its commit
                       + reflog_line(ONE, TWO, t0 + 10, "commit: first")
                       + reflog_line(TWO, TWO, t0 + 20, "checkout: moving from feat to feat")
                       + reflog_line(TWO, THREE, t0 + 30, "commit (amend): first, again")[:-25])  # half written
    rec = a_record(tmp_path, top)
    log, sessions = new_log(), {"S": session("S", top, t0)}
    try:
        assert log.record_pass(rec, sessions, {}, (t0 + 40) * NS) == {"S"}   # S's branch moved on
        assert [(c.commit, c.patch_id, c.how) for c in commits.commits_of(rec, "S")] == [(TWO, "p" + TWO[1:], "reflog")]
        assert log.record_pass(rec, sessions, {}, (t0 + 45) * NS) == set()   # nothing new
        with open(reflog, "ab") as fh:                              # git finishes the line
            fh.write(reflog_line(TWO, THREE, t0 + 30, "commit (amend): first, again")[-25:])
        assert log.record_pass(rec, sessions, {}, (t0 + 50) * NS) == {"S"}
        made = commits.commits_of(rec, "S")
        assert [c.commit for c in made] == [TWO, THREE]
        assert made[1].commit_time == (t0 + 30) * NS
        assert commits.range_of(rec, "S").tip == THREE              # the range follows its latest commit
    finally:
        rec.close()


def test_what_counts_as_a_commit_made_there():
    made = [b"commit: x", b"commit (initial): x", b"commit (amend): x", b"commit (merge): x", b"cherry-pick: x",
            b"revert: Revert x", b"am: x", b"rebase (pick): x", b"rebase -i (pick): x", b"rebase (reword): x",
            b"rebase (squash): x", b"rebase (fixup): x", b"rebase (continue): x", b"pull --rebase (pick): x",
            b"merge feat/x-1: Merge made by the 'ort' strategy.", b"pull: Merge made by the 'ort' strategy."]
    moved = [b"checkout: moving from a to b", b"reset: moving to HEAD~1", b"rebase (start): checkout main",
             b"rebase (finish): returning to refs/heads/x", b"merge feat: Fast-forward", b"pull: Fast-forward",
             b"branch: Created from HEAD", b"clone: from /x", b"commit", b""]
    assert all(commitlog.made_a_commit(m) for m in made)
    assert not any(commitlog.made_a_commit(m) for m in moved)


def test_a_line_that_is_not_a_reflog_line_is_passed_over(tmp_path):
    top = worktree(tmp_path)
    t0 = 1_798_000_000
    (top / ".git" / "logs" / "HEAD").write_bytes(b"garbage\n" + b"\xff\xfe not utf-8\t commit: x\n"
                                                 + reflog_line(OLD, "z" * 40, t0 + 1, "commit: x")
                                                 + reflog_line(OLD, ONE, t0 + 2, "commit: y"))
    rec = a_record(tmp_path, top)
    try:
        new_log().record_pass(rec, {"S": session("S", top, t0)}, {}, (t0 + 9) * NS)
        assert [c.commit for c in commits.commits_of(rec, "S")] == [ONE]
    finally:
        rec.close()


def test_a_session_that_ended_gets_its_last_commits_and_no_later_ones(tmp_path):
    top = worktree(tmp_path)
    reflog = top / ".git" / "logs" / "HEAD"
    t0 = 1_798_000_000
    reflog.write_bytes(b"")
    rec = a_record(tmp_path, top)
    log, s = new_log(), session("S", top, t0)
    try:
        log.record_pass(rec, {"S": s}, {}, (t0 + 1) * NS)
        reflog.write_bytes(reflog_line(OLD, ONE, t0 + 5, "commit: last one")
                           + reflog_line(ONE, TWO, t0 + 99, "commit: later"))
        s.update(state="ended", last_seen=(t0 + 6) * NS)            # it ended before the coordinator's next look
        log.record_pass(rec, {}, {}, (t0 + 100) * NS)
        assert [c.commit for c in commits.commits_of(rec, "S")] == [ONE]
    finally:
        rec.close()


def test_a_pass_that_cannot_write_the_record_reads_the_same_lines_again(tmp_path, caplog):
    top = worktree(tmp_path)
    t0 = 1_798_000_000
    (top / ".git" / "logs" / "HEAD").write_bytes(reflog_line(OLD, ONE, t0 + 1, "commit: x"))
    rec = a_record(tmp_path, top)
    reader = Record(rec.path, readonly=True)                       # writes are refused here
    log = commitlog.CommitLog(patch_ids=fake_patch_ids, range_patch_id=lambda *a: "",
                              log=logging.getLogger("orchestraty.test"))
    sessions = {"S": session("S", top, t0)}
    try:
        with caplog.at_level(logging.ERROR, logger="orchestraty.test"):
            log.record_pass(reader, sessions, {}, (t0 + 2) * NS)  # the coordinator's pass goes on
        assert "could not be recorded" in caplog.text and commits.commits_of(rec, "S") == []
        log.record_pass(rec, sessions, {}, (t0 + 3) * NS)
        assert [c.commit for c in commits.commits_of(rec, "S")] == [ONE]
    finally:
        reader.close()
        rec.close()


def test_a_pass_with_no_new_reflog_lines_takes_under_5_ms_a_live_session(tmp_path):
    t0 = 1_798_000_000
    sessions, tops = {}, []
    for i in range(20):
        top = worktree(tmp_path, f"wt-{i}")
        (top / ".git" / "logs" / "HEAD").write_bytes(b"".join(
            reflog_line(OLD, f"{i:02d}{n:038d}", t0 + n, "commit: work") for n in range(200)))
        sessions[f"S{i}"] = session(f"S{i}", top, t0)
        tops.append(top)
    rec = a_record(tmp_path, tops[0])
    log = new_log()
    try:
        log.record_pass(rec, sessions, {}, (t0 + 300) * NS)            # the first look reads them all
        assert len(commits.commits_of(rec, "S3")) == 200

        def measure():
            passes = 50
            began = time.perf_counter()
            for _ in range(passes):
                log.record_pass(rec, sessions, {}, (t0 + 300) * NS)
            ms = (time.perf_counter() - began) * 1000 / passes / len(sessions)
            return ms, 5.0, f"{ms:.4f} ms a live session a pass"
        within_budget(measure)
    finally:
        rec.close()
