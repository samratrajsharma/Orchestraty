"""The story the end-to-end and privacy checks of orch why, trail, blame, review, merge-plan, brief
and digest run: three sessions on two machines (tests/team_harness.py). On alice's machine, A1 (Claude
Code) makes a breaking change to charge on feat/pay and A2 (Codex) works on feat/cart, a branch
stacked on feat/pay; on bob's, B1 changes pkg/refunds.py, which calls charge, and pushes feat/refunds-ui,
which alice's machine follows as a teammate's branch. Along the way: notes taken through the real hook
script, commits, a default changed on feat/pay that A2's changes use (S1), a label, and feat/pay
squash-merged into main.

Every event of alice's agents goes through the real hook script with a full payload, so whatever
text a payload can carry (a prompt, a tool's input and output, a command, a file's contents) is
there; `words` gives that text, and the commit messages and the comments written into each file."""
import os
import shutil
import time
import types
from pathlib import Path

import pytest

from helpers import codex, hook_payload, run_hook
from orchestraty import feedback
from orchestraty.capture import install
from orchestraty.coordinator.team import session_id
from team_harness import NS, POLICY, REFUNDS, Clock, Machine, _seed, run_git

TAX = "def charge(amount, currency, tax, rate=1):\n    return amount * rate + tax\n"       # tax required: breaking
RATE = TAX.replace("rate=1", "rate=2")                                                     # a default changed
CART = "from pkg.billing import charge\n\n\ndef total(amount):\n    return charge(amount, 'EUR', 0)\n"
RATES = "VAT = 0.2\n\n\ndef vat(amount):\n    return amount * VAT\n"                          # a new file
SLIP = REFUNDS + "\n\ndef slip(amount):\n    return 'refund ' + str(refund(amount))\n"
SHARING = POLICY + "share:\n  commits: pushed\n"

PLAIN = {"prompt": "add the tax", "old": "return amount", "new": "return amount + tax", "content": "",
         "command": "python -m pytest", "output": "1 passed", "patch": "the change", "file": "", "message": "work",
         "reason": "it broke the cart"}


@pytest.fixture
def team(tmp_path, git):
    """team_harness's two machines, alice and bob, on a clock that starts an hour before now: the
    hook script stamps its lines with the real time, and those of the day are the ones counted."""
    clock = Clock(time.time_ns() - 3600 * NS)
    remote = _seed(tmp_path)
    alice = Machine(tmp_path, "alice", "alice@example.com", remote, git, clock)
    bob = Machine(tmp_path, "bob", "bob@example.com", remote, git, clock)
    yield types.SimpleNamespace(remote=remote, alice=alice, bob=bob, clock=clock)
    alice.close()
    bob.close()


class Agents:
    """alice's agents: each event through the real hook script copied into her state folder, as orch
    init puts it, with the payload the agent sends."""

    def __init__(self, machine, words):
        self.m, self.words = machine, words
        self.script = Path(machine.state.root) / "hooks" / "hook.py"
        self.script.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(install.HOOK_SOURCE, self.script)
        self.env = dict(os.environ, ORCH_NO_COORDINATOR="1")
        self.handed = []                                          # (session, event, what the hook printed)
        self.sent = []                                            # each payload, as the agent sent it
        self.calls = 0

    def send(self, sid, event, **fields):
        top = self.m.worktrees[sid]
        agent = self.m.agents[sid]
        raw = codex(event, sid, top, **fields) if agent == "codex" else hook_payload(event, sid, top, **fields)
        self.sent.append(raw)
        proc = run_hook(self.script, [agent, event], raw, cwd=str(top), env=self.env)
        assert proc.returncode == 0, proc.stderr
        if proc.stdout.strip():
            self.handed.append((sid, event, proc.stdout))
        return proc.stdout

    def start(self, sid, branch, agent, start_point="origin/main"):
        top = self.m.folder / f"wt-{sid}"
        run_git(self.m.clone, "worktree", "add", "-q", "-b", branch, str(top), start_point)
        self.m.worktrees[sid], self.m.agents[sid] = top, agent
        self.send(sid, "SessionStart", source="startup")
        self.send(sid, "UserPromptSubmit", prompt=self.words["prompt"])
        return top

    def write(self, sid, rel, text):
        """The agent writes `text` (and the story's comment) to `rel`, as its edit tool does."""
        top = self.m.worktrees[sid]
        target = top / rel
        before = target.read_text(encoding="utf-8") if target.exists() else ""
        after = text + (f"\n# {self.words['file']}\n" if self.words["file"] else "")
        self.calls += 1
        use = f"toolu_{self.calls:04d}"
        if self.m.agents[sid] == "codex":
            head = "Update File" if before else "Add File"
            patch = (f"*** Begin Patch\n*** {head}: {rel}\n@@\n-{self.words['patch']}\n+{self.words['patch']}\n"
                     + "".join(f"+{line}\n" for line in after.splitlines()) + "*** End Patch")
            call = {"tool_name": "apply_patch", "tool_input": {"command": patch}, "tool_use_id": use}
            self.send(sid, "PreToolUse", **call)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(after, encoding="utf-8")
            return self.send(sid, "PostToolUse", tool_response={"output": self.words["output"]}, **call)
        call = {"tool_name": "Write" if not before else "Edit", "tool_use_id": use,
                "tool_input": ({"file_path": str(target), "content": self.words["content"] + after} if not before else
                               {"file_path": str(target), "old_string": self.words["old"],
                                "new_string": self.words["new"]})}
        self.send(sid, "PreToolUse", **call)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(after, encoding="utf-8")
        return self.send(sid, "PostToolUse", tool_response={"filePath": str(target), "originalFile": before,
                                                            "content": after, "output": self.words["output"]}, **call)

    def run(self, sid):
        """The agent runs a command: its input and output in the payload, as a shell tool's are."""
        self.calls += 1
        use = f"toolu_{self.calls:04d}"
        if self.m.agents[sid] == "codex":
            call = {"tool_name": "shell", "tool_input": {"command": ["bash", "-lc", self.words["command"]]},
                    "tool_use_id": use}
            self.send(sid, "PreToolUse", **call)
            return self.send(sid, "PostToolUse", tool_response={"output": self.words["output"]}, **call)
        call = {"tool_name": "Bash", "tool_input": {"command": self.words["command"], "description": self.words["prompt"]},
                "tool_use_id": use}
        self.send(sid, "PreToolUse", **call)
        return self.send(sid, "PostToolUse", tool_response={"stdout": self.words["output"], "stderr": self.words["output"],
                                                            "interrupted": False}, **call)

    def stop(self, sid):
        return self.send(sid, "Stop", stop_hook_active=False, last_assistant_message=self.words["output"])

    def commit(self, sid):
        top = self.m.worktrees[sid]
        run_git(top, "add", "-A")
        run_git(top, "commit", "-q", "-m", self.words["message"])
        return run_git(top, "rev-parse", "HEAD")


def common(machine):
    return str(machine.clone / ".git")


def story(team, words=None, run=None):
    """Play the story; returns what it made: the sessions' ids, their commits, the squash commit and
    alice's Agents (what the hook handed over). `run(argv)` runs orch on alice's machine: given, the
    merge plan is shown before the merge, as a person would look at it first."""
    words = dict(PLAIN, **(words or {}))
    alice, bob = team.alice, team.bob
    (alice.clone / ".orchestraty" / "policy.yml").write_text(SHARING, encoding="utf-8")
    run_git(alice.clone, "commit", "-q", "-a", "-m", words["message"])
    run_git(alice.clone, "push", "-q", "origin", "HEAD:main")
    alice.team_on()
    bob.team_on()
    slip = SLIP + (f"\n# {words['file']}\n" if words["file"] else "")
    b1 = bob.push_work("B1", "feat/refunds-ui", "pkg/refunds.py", slip, message=words["message"])
    agents = Agents(alice, words)
    agents.start("A1", "feat/pay", "claude")
    alice.settle()
    agents.write("A1", "pkg/billing.py", TAX)                    # tax required: refunds.py's call breaks
    agents.write("A1", "pkg/rates.py", RATES)
    agents.run("A1")
    one = agents.commit("A1")
    alice.push("A1", "-u")
    alice.settle()
    team.clock.advance(150)                                      # a team fetch is due: bob's branch comes in
    alice.settle()
    agents.start("A2", "feat/cart", "codex", start_point="feat/pay")
    alice.settle()
    agents.write("A2", "pkg/cart.py", CART)                      # the new form
    two = agents.commit("A2")
    alice.settle()
    agents.write("A1", "pkg/billing.py", RATE)                   # a default A2's cart.py relies on changes
    three = agents.commit("A1")
    alice.push("A1")
    alice.settle()
    agents.run("A1")                                             # each takes its notes with its next step
    agents.run("A2")
    agents.stop("A1")
    agents.stop("A2")
    alice.settle()
    team.clock.advance(150)
    alice.settle()
    record = alice.coordinator().record
    told = sorted({n["finding_key"] for n in record.notes(states=("delivered",))})
    assert told, "no note was taken"
    feedback.label(alice.state, told[0], "real", words["reason"])   # orch label's spool line
    alice.settle()
    if run is not None:
        run(["merge-plan", "--short", "--repo", str(alice.clone)])
    run_git(alice.clone, "pull", "-q", "--ff-only", "origin", "main")
    run_git(alice.clone, "merge", "-q", "--squash", "feat/pay")
    run_git(alice.clone, "commit", "-q", "-m", words["message"])
    squash = run_git(alice.clone, "rev-parse", "HEAD")
    run_git(alice.clone, "push", "-q", "origin", "HEAD:main")
    alice.settle()
    team.clock.advance(150)
    alice.settle()
    return types.SimpleNamespace(agents=agents, b1=b1, one=one, two=two, three=three, squash=squash, words=words,
                                 teammate=session_id(common(alice), "origin", "feat/refunds-ui"))
