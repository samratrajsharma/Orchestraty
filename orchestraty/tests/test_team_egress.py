"""Send hostile local values through the real record transports and read back Git's bytes."""
import json
import os
import secrets
from pathlib import Path

import pytest

from helpers import run_hook
from orchestraty.capture import install
from orchestraty.team import store, sync, tasks
from team_harness import Clock, Machine, NS, _seed, run_git
from test_team_canaries import WIDE, canary, everything_on_the_remote

pytestmark = pytest.mark.heavy

DENIED = "restricted/original.py"
TASK = "Check the refund flow"
WORK = "feat/PAY-417-summary"


@pytest.fixture
def sender(tmp_path, git):
    bare = _seed(tmp_path)
    alice = Machine(tmp_path, "alice", "alice@example.com", bare, git, Clock())
    try:
        yield alice, bare
    finally:
        alice.close()


def seed_private_file(alice):
    original = alice.clone / DENIED
    original.parent.mkdir()
    original.write_text("def relocate(value):\n    return value * 12 - 4\n", encoding="utf-8")
    (alice.clone / ".orchestraty" / "policy.yml").write_text(WIDE + f"deny:\n  paths: [{DENIED}]\n", encoding="utf-8")
    run_git(alice.clone, "add", "-A")
    run_git(alice.clone, "commit", "-qm", "add the policy and source to move")
    run_git(alice.clone, "push", "-q", "origin", "HEAD:main")


def submit_prompt(alice, top, sid, marks):
    script = Path(alice.state.root) / "hooks" / "hook.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_bytes(Path(install.HOOK_SOURCE).read_bytes())
    transcript = Path(os.environ["HOME"]) / f"{marks['transcript-path']}.jsonl"
    transcript.parent.mkdir(exist_ok=True)
    transcript.write_text(json.dumps({"text": marks["transcript-text"]}) + "\n", encoding="utf-8")
    payload = {"session_id": sid, "hook_event_name": "UserPromptSubmit", "cwd": str(top),
               "prompt": marks["prompt"], "task": marks["task"], "task_line": marks["task"],
               "transcript_path": str(transcript), "home": str(transcript.parent / marks["home"])}
    proc = run_hook(script, ["claude", "UserPromptSubmit"], json.dumps(payload).encode(), cwd=str(top),
                    env=dict(os.environ, ORCH_HOME=alice.state.root, ORCH_CANARY=marks["environment"]))
    assert proc.returncode == 0, proc.stderr


def plant(alice, monkeypatch):
    marks = {key: canary(key) for key in ("prompt", "task", "transcript-path", "transcript-text", "home",
                                          "environment", "file-body", "commit-message", "confirmed-path")}
    marks.update({"branch-token": "gh" + "p_" + secrets.token_hex(18),
                  "path-key": "sk" + "_live_" + secrets.token_hex(12),
                  "symbol-key": "AK" + "IA" + secrets.token_hex(8).upper(),
                  "password": "password" + "=" + canary("pass"), "deny-path": DENIED})
    monkeypatch.setenv("ORCH_CANARY", marks["environment"])
    sid, hook_sid = "work", "private-local-session"
    top = alice.start(sid, WORK)
    hook_top = alice.start(hook_sid, "feat/hook-payload")
    alice.start("bad-branch", "feat/" + marks["branch-token"])
    alice.start("home-task", "feat/home-task")
    alice.settle()
    submit_prompt(alice, hook_top, hook_sid, marks)
    run_git(top, "mv", DENIED, "pkg/relocated.py")
    alice.edit(sid, "pkg/" + marks["path-key"] + ".py", "x = 1\n")
    alice.edit(sid, "pkg/" + marks["password"] + ".py", "x = 2\n")
    alice.edit(sid, "pkg/public.py", f"def shared():\n    return 5\n\ndef {marks['symbol-key']}():\n"
                                    f"    return 6  # {marks['file-body']}\n")
    tip = alice.commit(sid, marks["commit-message"])
    tasks.append(alice.state, sid, line=TASK, now=alice.clock() / NS)
    tasks.append(alice.state, "home-task", line=f"Review /home/{marks['confirmed-path']}/draft.py",
                 now=alice.clock() / NS)
    marks["session-id"] = hook_sid
    alice.settle()
    assert any(event["event"] == "UserPromptSubmit" for event in alice.coordinator().record.events(hook_sid))
    return tip, marks


@pytest.mark.parametrize("transport", ("ref", "branch"))
def test_record_objects_hold_only_shared_fields(sender, monkeypatch, transport):
    alice, bare = sender
    if transport == "branch":
        run_git(bare, "config", "receive.hideRefs", "refs/orchestraty")
    seed_private_file(alice)
    alice.team_on()
    tip, marks = plant(alice, monkeypatch)

    sent = sync.send(alice.state, str(alice.clone / ".git"), alice.clock() / NS, alice.clock())
    assert (sent.result, sent.store) == ("pushed", transport)
    device = alice.device()["id"]
    custom = run_git(bare, "for-each-ref", "--format=%(refname)", "refs/orchestraty")
    if transport == "branch":
        assert not custom
        ref, name = store.BRANCH, f"records/alice/{device}.json"
    else:
        ref, name = f"refs/orchestraty/alice/{device}", "record.json"
        assert custom == ref
    assert run_git(bare, "ls-tree", "-r", "--name-only", ref) == name

    all_bytes = everything_on_the_remote(bare)
    assert [field for field, value in marks.items() if value.encode() in all_bytes] == []
    data = json.loads(run_git(bare, "cat-file", "blob", f"{ref}:{name}"))
    assert set(data) == {"format", "writer", "seq", "written", "tool", "policy", "sessions"}
    assert data["writer"] == {"person": "alice", "device": device, "label": ""}
    sessions = {entry["branch"]: entry for entry in data["sessions"]}
    assert set(sessions) == {WORK, "feat/home-task", "feat/hook-payload"}
    session_fields = {"id", "agent", "state", "started", "last_seen", "ended", "turn", "branch", "base",
                      "pushed", "task", "claims", "work"}
    assert all(set(entry) == session_fields for entry in sessions.values())
    assert sessions["feat/home-task"]["task"] == {}
    assert sessions["feat/hook-payload"]["task"] == {}
    shown = sessions[WORK]
    assert shown["task"] == {"ticket": "PAY-417", "line": TASK}
    assert shown["pushed"] is None
    work = shown["work"]
    assert set(work) == {"tip", "files", "symbols", "more"}
    assert work["tip"] == tip and work["files"] == [["pkg/public.py", "A"], ["pkg/relocated.py", "A"]]
    assert [symbol["symbol"] for symbol in work["symbols"]] == ["pkg/public.py::shared"]
    assert set(work["symbols"][0]) == {"symbol", "kind", "change", "contract", "reasons", "breaks", "file", "lines",
                                      "moved_from"}
