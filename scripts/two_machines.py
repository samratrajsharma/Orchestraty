"""Run two Orchestraty machines against one local bare Git repository.

    python -B scripts/two_machines.py [--notes-only] [--keep] [--remote URL]

Each clone has its own Git identity, home, hook settings, state and coordinator. The
installed hook commands receive session and edit events on stdin. The coordinators
run on the wall clock and poll the team remote every minute. The run checks discovery
within 120 seconds of the push and note delivery through all three installed hooks. It also
checks recovery after a failed fetch and retirement after a merge that leaves the feature
branch on the remote. --notes-only skips the outage and merge. --remote takes an empty, private
throwaway repository that you own and can already reach with Git. The script seeds its default
branch and uses a local squash merge to test that the work is retired.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from real_day import agent_event
from smoke import (A_PY, A_PY_KEYWORD_ONLY, B_PY, NO_WINDOW, Session, SmokeError, Steps,
                   hook_commands, isolated_env, remove_tree, run, write)

ROOT = Path(__file__).resolve().parents[1]
BRANCH = "feat/charge"
SHOW_SECONDS = 120
RECOVERY_SECONDS = 180             # a failed one-minute poll backs off to two minutes
POLICY = "version: 1\nsync: on\nvisibility: private\npeople:\n  unlisted: refuse\n"
PEOPLE = """\
version: 1
people:
  - handle: alice
    emails: [alice@example.invalid]
  - handle: bob
    emails: [bob@example.invalid]
"""


def git(cwd, env, *args):
    return run(["git", "-c", "init.defaultBranch=main", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false",
                "-c", "core.hooksPath=" + env["ORCH_HOME"] + "/no-git-hooks", *args],
               env, cwd=cwd, timeout=30).stdout.decode("utf-8").strip()


def identify(repo, env, person):
    git(repo, env, "config", "user.name", person)
    git(repo, env, "config", "user.email", f"{person}@example.invalid")


class Machine:
    def __init__(self, folder, person, real_host=False):
        self.folder = folder
        self.person = person
        self.repo = folder / "repo"
        self.env = isolated_env(folder, os.pathsep.join(str(ROOT / part) for part in ("orchestraty", "engine")))
        gitconfig = folder / "gitconfig"
        write(gitconfig, "")
        self.env.update(GIT_CONFIG_GLOBAL=str(gitconfig), GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file",
                        GIT_TERMINAL_PROMPT="0", ORCH_NO_COORDINATOR="1",
                        APPDATA=str(folder / "appdata"), LOCALAPPDATA=str(folder / "localappdata"),
                        XDG_CONFIG_HOME=str(folder / "config"), XDG_STATE_HOME=str(folder / "state"),
                        TEMP=str(folder), TMP=str(folder), TMPDIR=str(folder))
        if real_host:
            del self.env["GIT_CONFIG_NOSYSTEM"]
            self.env["GIT_ALLOW_PROTOCOL"] = "file:https:ssh"
            self.env["GIT_CONFIG_GLOBAL"] = os.environ.get("GIT_CONFIG_GLOBAL", str(Path.home() / ".gitconfig"))
            self.env["GCM_INTERACTIVE"] = "never"
        self.state = Path(self.env["ORCH_HOME"])
        self.command = [sys.executable, "-m", "orchestraty"]

    def git(self, *args):
        return git(self.repo, self.env, *args)

    def orch(self, *args, check=True):
        return run(self.command + list(args), self.env, cwd=self.repo, timeout=15, check=check).stdout

    def install(self, remote, branch):
        git(self.folder, self.env, "clone", "-q", "--", remote, self.repo)
        identify(self.repo, self.env, self.person)
        self.git("checkout", "-q", "-b", branch)
        self.orch("init", "--agent", "claude", "--project", "--yes", "--no-git-hooks", "--no-mod")
        self.orch("team", "on", "--yes")
        path = self.state / "config.json"
        config = json.loads(path.read_text(encoding="utf-8"))
        config.update(level0_seconds=1, team_fetch_minutes=1)
        write(path, json.dumps(config, indent=2) + "\n")
        commands = hook_commands(self.repo / ".claude" / "settings.local.json")
        return Session(self.person, str(self.repo), commands, self.env)

    @contextmanager
    def coordinator(self):
        with (self.folder / "coordinator.out").open("wb") as output:
            proc = subprocess.Popen(self.command + ["coordinator", "run"], cwd=self.repo, env=self.env,
                                    stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                    creationflags=NO_WINDOW)
            try:
                yield
            finally:
                if proc.poll() is None:
                    try:
                        self.orch("coordinator", "stop", check=False)
                        proc.wait(10)
                    except (OSError, subprocess.TimeoutExpired):
                        proc.kill()
                        proc.wait()

    def status(self):
        return next(iter(json.loads(self.orch("status", "--json"))["repositories"]), {})

    def wait(self, what, check, started=None, seconds=SHOW_SECONDS):
        deadline = (time.monotonic() if started is None else started) + seconds
        while time.monotonic() < deadline:
            found = check()
            if found and time.monotonic() <= deadline:
                return found
            time.sleep(0.5)
        raise SmokeError(f"{self.person}: {what} did not happen within {seconds} s")


def seed_remote(folder, env, url=None):
    seed = folder / "seed"
    if url:
        if git(folder, env, "ls-remote", "--refs", "--", url):
            raise SmokeError("--remote needs an empty private repository")
        git(folder, env, "clone", "-q", "--", url, seed)
        if git(seed, env, "for-each-ref", "--count=1", "--format=%(refname)"):
            raise SmokeError("--remote needs an empty private repository")
    else:
        seed.mkdir()
        git(seed, env, "init", "-q")
    default_ref = git(seed, env, "symbolic-ref", "HEAD")
    identify(seed, env, "alice")
    for path, content in (("a.py", A_PY), ("b.py", B_PY), (".orchestraty/policy.yml", POLICY),
                          (".orchestraty/people.yml", PEOPLE)):
        write(seed / path, content)
    git(seed, env, "add", "-A")
    git(seed, env, "commit", "-q", "-m", "charge and its caller")
    if url:
        git(seed, env, "push", "-q", "--", url, f"HEAD:{default_ref}")
        advertised = git(seed, env, "ls-remote", "--symref", "--", url, "HEAD").splitlines()
        if f"ref: {default_ref}\tHEAD" not in advertised:
            raise SmokeError(f"the remote did not advertise {default_ref} as its default branch after seeding it")
        return url, default_ref
    remote = folder / "remote.git"
    git(folder, env, "clone", "-q", "--bare", seed.as_uri(), remote)
    return remote.as_uri(), default_ref


def commit_edit(alice, session, content, message):
    path = str(alice.repo / "a.py")
    session.before_edit(path)
    write(path, content)
    session.after_edit(path)
    alice.git("commit", "-q", "-am", message)
    return alice.git("rev-parse", "HEAD")


def teammate(repo):
    return next((s for s in repo.get("team", {}).get("sessions", []) if s["branch"] == "origin/" + BRANCH), {})


def shows_tip(repo, tip):
    row = teammate(repo)
    return row if row.get("team", {}).get("tip") == tip else None


def sent_after(machine, seq):
    sent = machine.status().get("team", {}).get("sent") or {}
    return sent if sent.get("ok") and sent["seq"] > seq else None


def merged(repo):
    team = repo.get("team", {})
    # A still names its branch, so an empty team list alone is not enough.
    return not teammate(repo) and any(
        w["person"] == "alice" and w["verdict"] == "admitted" and any(e["branch"] == BRANCH for e in w["entries"])
        for w in team.get("writers", []))


def old_callers(bob):
    """Start two sessions in distinct worktrees and report their old calls through the installed hooks."""
    callers = {}
    for agent in ("codex", "antigravity"):
        top = str(bob.folder / f"wt-{agent}")
        sid = f"bob-{agent}"
        agent_event(bob.env, agent, sid, top, "SessionStart")
        bob.wait(f"{agent} session registration", lambda: any(
            row["id"] == sid and row["agent"] == agent for row in bob.status().get("sessions", [])))
        name = f"{agent}_caller.py"
        path = os.path.join(top, name)
        write(path, B_PY)
        if agent == "codex":
            agent_event(bob.env, agent, sid, top, "PostToolUse", tool_name="apply_patch",
                        tool_input={"command": f"*** Begin Patch\n*** Add File: {name}\n*** End Patch\n"})
        else:
            agent_event(bob.env, agent, sid, top, "PostToolUse",
                        toolCall={"name": "write_file", "args": {"Path": path}})
        callers[agent] = (sid, top, name)
    return callers


def check_note(note, name):
    if f"teammate alice (branch {BRANCH}) changed the contract of charge" not in note or name not in note:
        raise SmokeError(f"bob's hook returned the wrong note for {name}: {note}")


def next_notes(bob, callers, steps):
    sid, top, name = callers["codex"]
    response = bob.wait("a Codex note for the caller", lambda: agent_event(
        bob.env, "codex", sid, top, "PostToolUse", tool_name="Bash"))
    check_note(response.get("hookSpecificOutput", {}).get("additionalContext", ""), name)
    steps.say("     codex PostToolUse " + json.dumps(response))
    agent_event(bob.env, "codex", sid, top, "SessionEnd")

    sid, top, name = callers["antigravity"]
    response = bob.wait("an Antigravity note for the caller", lambda: agent_event(
        bob.env, "antigravity", sid, top, "PreInvocation"))
    check_note((response.get("injectSteps") or [{}])[0].get("ephemeralMessage", ""), name)
    steps.say("     antigravity PreInvocation " + json.dumps(response))


def play(folder, steps, notes_only=False, url=None):
    with steps("one remote and two clones with their own team settings and hooks"):
        real_host = bool(url and not url.startswith("file://"))
        alice, bob = Machine(folder / "alice", "alice", real_host), Machine(folder / "bob", "bob", real_host)
        remote, default_ref = seed_remote(folder, alice.env, url)
        a = alice.install(remote, BRANCH)
        b = bob.install(remote, "feat/pay")
        for agent in ("codex", "antigravity"):
            bob.orch("init", "--agent", agent, "--yes", "--no-git-hooks")
            bob.git("worktree", "add", "-q", "-b", f"feat/{agent}", bob.folder / f"wt-{agent}")
        for m in (alice, bob):
            me = m.status()["team"]["me"]
            if not me["listed"] or me["person"] != m.person:
                raise SmokeError(f"{m.person}: status reported the wrong team identity: {me}")
    with alice.coordinator(), bob.coordinator():
        with steps("two sessions start through their installed hooks"):
            for m, s in ((alice, a), (bob, b)):
                s.start()
                m.wait("session registration", lambda: any(row["id"] == s.sid
                                                           for row in m.status().get("sessions", [])))
        with steps("two more sessions report old callers through their installed hooks"):
            callers = old_callers(bob)
        with steps(f"a pushed contract change appears in team status within {SHOW_SECONDS} s"):
            tip = commit_edit(alice, a, A_PY_KEYWORD_ONLY, "make currency keyword-only")
            started = time.monotonic()
            alice.git("push", "-q", "-u", "origin", BRANCH)
            branch = bob.wait("the pushed branch in orch status", lambda: shows_tip(bob.status(), tip), started)
            elapsed = time.monotonic() - started
            if branch["agent"] != "team" or branch["team"]["people"] != ["alice"]:
                raise SmokeError(f"status did not show alice as a teammate: {branch}")
            first = alice.wait("the first record to be sent", lambda: sent_after(alice, 0), started)
            steps.say(f"     alice's branch shown after {elapsed:.2f} s; her record went to the "
                      + {"ref": "custom ref", "branch": "orchestraty/records branch"}.get(
                          alice.status()["team"].get("store"), "unknown store"))
        with steps("bob's hook delivers the team note before editing the old caller"):
            caller = str(bob.repo / "b.py")
            note = bob.wait("a note for the caller", lambda: b.before_edit(caller))
            check_note(note, "b.py")
            steps.say("     " + note)
        with steps("bob's hooks deliver the team note with the next steps"):
            next_notes(bob, callers, steps)
        if notes_only:
            a.end()
            b.end()
            return
        with steps("bob loses access to the remote"):
            bob.git("remote", "set-url", "origin", (folder / "offline.git").as_uri())

            def failed_fetch():
                fetch = bob.status().get("team", {}).get("fetch") or {}
                return fetch.get("ok") is False and fetch["failures"] > 0

            bob.wait("a failed fetch", failed_fetch)
            steps.say("     bob's fetch failed while offline")
            next_tip = commit_edit(alice, a, A_PY_KEYWORD_ONLY.replace("return amount", "return amount + 1"),
                                   "adjust the charge")
            alice.git("push", "-q", "origin", BRANCH)

            alice.wait("the next record to be sent", lambda: sent_after(alice, first["seq"]))
            before_reconnecting = bob.status()
            if shows_tip(before_reconnecting, next_tip):
                raise SmokeError("bob saw the next push while the remote was offline")
            steps.say("     bob did not see alice's next push while offline")
            if not teammate(before_reconnecting):
                raise SmokeError("bob lost alice's branch while the remote was offline")
            steps.say("     bob still showed alice's branch while offline")
        with steps("bob reconnects and reads the next push"):
            started = time.monotonic()
            bob.git("remote", "set-url", "origin", remote)
            bob.wait("the next push in orch status", lambda: shows_tip(bob.status(), next_tip),
                     started, RECOVERY_SECONDS)
            steps.say(f"     bob saw alice's next push after reconnecting ({time.monotonic() - started:.2f} s)")
        with steps(f"a squash into {default_ref.removeprefix('refs/heads/')} retires the team session"):
            alice.git("fetch", "-q", "origin", default_ref)
            alice.git("checkout", "-q", "-B", "squash", "FETCH_HEAD")
            alice.git("merge", "-q", "--squash", BRANCH)
            alice.git("commit", "-q", "-m", "make currency keyword-only (squashed)")
            alice.git("push", "-q", "origin", f"HEAD:{default_ref}")
            bob.wait("the merged branch to disappear", lambda: merged(bob.status()))
            there = git(folder, alice.env, "ls-remote", remote, f"refs/heads/{BRANCH}").partition("\t")[0]
            if there != next_tip:
                raise SmokeError("alice's feature branch did not stay on the remote")
            steps.say("     alice's merged branch is gone from status")
        a.end()
        b.end()


def remote_argument(url):
    """Keep credentials out of HTTPS URLs passed to the runner and its logs."""
    if url.lower().startswith(("http://", "https://")):
        try:
            parsed = urlsplit(url)
            if (parsed.scheme == "https" and parsed.hostname and parsed.username is None
                    and not (parsed.query or parsed.fragment)):
                return url
        except ValueError:
            pass
        raise argparse.ArgumentTypeError("use an HTTPS clone URL without user information, queries or fragments")
    return url


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run two local clones through team sync.")
    parser.add_argument("--keep", action="store_true", help="keep the temporary folder and print its path")
    parser.add_argument("--notes-only", action="store_true", help="skip the outage and merge checks")
    parser.add_argument("--remote", metavar="URL", type=remote_argument, help="an empty private repository to run against")
    args = parser.parse_args(argv)
    folder = Path(tempfile.mkdtemp(prefix="orch-two-")).resolve()
    steps = Steps(say=lambda line: print(line, flush=True))
    try:
        play(folder, steps, notes_only=args.notes_only, url=args.remote)
    except (OSError, SmokeError, subprocess.TimeoutExpired) as exc:
        print(f"\nThe two-machine run failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if args.keep:
            print(f"Kept: {folder}")
        elif not remove_tree(folder):
            print(f"Could not delete all of {folder}.", file=sys.stderr)
    print(f"The two-machine run passed in {sum(seconds for _, seconds in steps.taken):.1f} s.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
