"""Real GitHub: the scenario of scripts/two_machines.py, on the existing private test repository.

Changes from the script, all forced by the repository not being empty: branches carry a TAG prefix;
main already holds `charge(amount, *, currency)`, so alice's contract change adds a required keyword
`region`; the run starts from main as it is (no seed commit). The probe shim (gh_common) answers what
GitHub answers an anonymous request for a private repository. Machines and refs are kept for the
later runs (gh_p2_audit.py, gh_p3_attacks.py, gh_p3b_attacks.py). Nothing deletes them: this
container's git proxy refuses branch deletions (see the report's section 10)."""
import json
import os
import time

from gh_common import BASE, TAG, URL, dump, ls_remote, machine, orch, say, tm  # first: puts scripts/ on sys.path
from smoke import SmokeError, Steps, write

BRANCH = tm.BRANCH = os.environ.get("ORCH_E2E_BRANCH", f"{TAG}/charge")  # teammate(), merged(), check_note() read it
A_REGION = "def charge(amount, *, currency, region):\n    return amount + 1\n"
A_REGION_NEXT = A_REGION.replace("amount + 1", "amount + 2")
EVIDENCE = BASE / "evidence"


def snap(name, m):
    dump(EVIDENCE / f"{name}.json", m.status())


def main():
    steps = Steps(say=lambda line: print(time.strftime("%H:%M:%S"), line, flush=True))
    alice, bob = machine("alice", "alice"), machine("bob", "bob")
    with steps("two clones of the GitHub repository with their own team settings and hooks"):
        head = tm.git(BASE, alice.env, "ls-remote", "--symref", "--", URL, "HEAD").splitlines()
        default_ref = head[0].split()[1] if head and head[0].startswith("ref: ") else "refs/heads/main"
        steps.say(f"     remote HEAD -> {default_ref}; refs before: {len(ls_remote(alice.env))}")
        a = alice.install(URL, BRANCH)
        b = bob.install(URL, f"{TAG}/pay")
        for agent in ("codex", "antigravity"):
            bob.orch("init", "--agent", agent, "--yes", "--no-git-hooks")
            bob.git("worktree", "add", "-q", "-b", f"{TAG}/{agent}", bob.folder / f"wt-{agent}")
        for m in (alice, bob):
            me = m.status()["team"]["me"]
            if not me["listed"] or me["person"] != m.person:
                raise SmokeError(f"{m.person}: status reported the wrong team identity: {me}")
        snap("bob-0-installed", bob)
    with alice.coordinator(), bob.coordinator():
        with steps("two sessions start through their installed hooks"):
            for m, s in ((alice, a), (bob, b)):
                s.start()
                m.wait("session registration", lambda: any(row["id"] == s.sid
                                                           for row in m.status().get("sessions", [])))
        with steps("two more sessions report old callers through their installed hooks"):
            callers = tm.old_callers(bob)
        with steps("bob's view of the 16-day-old record before alice pushes (90 s)"):
            time.sleep(90)
            snap("bob-1-before-push", bob)
            team = bob.status().get("team", {})
            steps.say("     writers: " + json.dumps([{k: w.get(k) for k in ("person", "device", "verdict")}
                                                     for w in team.get("writers", [])]))
            steps.say("     team sessions: " + json.dumps(team.get("sessions", []))[:600])
        with steps(f"a pushed contract change appears in team status within {tm.SHOW_SECONDS} s"):
            tip = tm.commit_edit(alice, a, A_REGION, "require a region")
            started = time.monotonic()
            alice.git("push", "-q", "-u", "origin", BRANCH)
            pushed = time.monotonic() - started
            branch = bob.wait("the pushed branch in orch status", lambda: tm.shows_tip(bob.status(), tip), started)
            elapsed = time.monotonic() - started
            if branch["agent"] != "team" or branch["team"]["people"] != ["alice"]:
                raise SmokeError(f"status did not show alice as a teammate: {branch}")
            first = alice.wait("the first record to be sent", lambda: tm.sent_after(alice, 0), started)
            store = alice.status()["team"].get("store")
            steps.say(f"     git push took {pushed:.2f} s; bob showed alice's branch after {elapsed:.2f} s; "
                      f"alice's record went to the {store}; sent: {json.dumps(first)}")
            steps.say("     remote records now: " + json.dumps(ls_remote(alice.env, "refs/orchestraty/*")))
            snap("bob-2-after-push", bob)
            snap("alice-2-after-push", alice)
            write(EVIDENCE / "alice-preview.txt", orch(alice, "team", "preview")[1])
        with steps("bob's hook delivers the team note before editing the old caller"):
            caller = str(bob.repo / "b.py")
            note = bob.wait("a note for the caller", lambda: b.before_edit(caller))
            tm.check_note(note, "b.py")
            steps.say("     " + note)
        with steps("bob's hooks deliver the team note with the next steps"):
            tm.next_notes(bob, callers, steps)
        with steps("bob loses access to the remote"):
            bob.git("remote", "set-url", "origin", (bob.folder / "offline.git").as_uri())

            def failed_fetch():
                fetch = bob.status().get("team", {}).get("fetch") or {}
                return fetch.get("ok") is False and fetch["failures"] > 0

            bob.wait("a failed fetch", failed_fetch)
            steps.say("     bob's fetch failed while offline: "
                      + json.dumps(bob.status().get("team", {}).get("fetch")))
            next_tip = tm.commit_edit(alice, a, A_REGION_NEXT, "adjust the charge")
            alice.git("push", "-q", "origin", BRANCH)
            alice.wait("the next record to be sent", lambda: tm.sent_after(alice, first["seq"]))
            before = bob.status()
            if tm.shows_tip(before, next_tip):
                raise SmokeError("bob saw the next push while the remote was offline")
            if not tm.teammate(before):
                raise SmokeError("bob lost alice's branch while the remote was offline")
            steps.say("     bob did not see the next push, and still showed alice's branch")
        with steps("bob reconnects and reads the next push"):
            started = time.monotonic()
            bob.git("remote", "set-url", "origin", URL)
            bob.wait("the next push in orch status", lambda: tm.shows_tip(bob.status(), next_tip),
                     started, tm.RECOVERY_SECONDS)
            steps.say(f"     bob saw alice's next push after reconnecting ({time.monotonic() - started:.2f} s)")
        with steps(f"a squash into {default_ref.removeprefix('refs/heads/')} retires the team session"):
            alice.git("fetch", "-q", "origin", default_ref)
            alice.git("checkout", "-q", "-B", f"{TAG}/squash", "FETCH_HEAD")
            alice.git("merge", "-q", "--squash", BRANCH)
            alice.git("commit", "-q", "-m", f"require a region ({TAG} squash)")
            started = time.monotonic()
            alice.git("push", "-q", "origin", f"HEAD:{default_ref}")
            bob.wait("the merged branch to disappear", lambda: tm.merged(bob.status()))
            there = tm.git(BASE, alice.env, "ls-remote", URL, f"refs/heads/{BRANCH}").partition("\t")[0]
            if there != next_tip:
                raise SmokeError("alice's feature branch did not stay on the remote")
            steps.say(f"     alice's merged branch left bob's status after {time.monotonic() - started:.2f} s")
            snap("bob-3-after-squash", bob)
            alice.git("checkout", "-q", BRANCH)
        a.end()
        b.end()
    total = sum(seconds for _, seconds in steps.taken)
    say(f"The real-GitHub two-machine run passed in {total:.1f} s.")
    dump(EVIDENCE / "p1-steps.json", steps.taken)


if __name__ == "__main__":
    main()
