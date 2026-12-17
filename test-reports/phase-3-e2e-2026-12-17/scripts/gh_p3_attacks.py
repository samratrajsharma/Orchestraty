"""Real GitHub: attacks on team sync, through the records branch (this container's git proxy refuses
custom refs, so the run uses the fallback branch, with ORCH_E2E_403_REFUSED=1 as in gh_p1).

Readers are bob's coordinator (and alice's). The attacker is a plain clone that writes commits to
orchestraty/records with git plumbing, as anyone with push access can. Every attack is taken back
by a later commit, and the machines' records are deleted with `orch team off --forget`.

S1 baseline  S2 a teammate whose git email is alice's publishes as alice (F-05)
S3 four forged alice devices push alice's real device out of the newest four (MAX_DEVICES)
S5 a forged record for alice's real device with the largest seq (2**53)  S6 alice's next real record
S7 64 junk files that sort first fill every writer slot (MAX_WRITERS)  S9 a record over 256 KiB
S10 orch team off --forget"""
import dataclasses
import json
import os
import secrets
import sqlite3
import subprocess
import time

from gh_common import BASE, TAG, URL, dump, machine, orch, say, tm
from orchestraty.team import recordfile
from smoke import Session, SmokeError, write

RECORDS = "refs/heads/orchestraty/records"
EVID = BASE / "evidence"
ALICE_EMAIL = "alice@example.invalid"
alice, bob, mallory = machine("alice", "alice"), machine("bob", "bob"), machine("mallory", "mallory")
attacker = BASE / "attacker"
att_env = machine("attacker-env", "attacker", shim=False).env


def agit(*args, extra=None, data=None, check=True):
    env = dict(att_env, **(extra or {}))
    p = subprocess.run(["git", "-C", str(attacker)] + list(args), env=env, input=data, capture_output=True,
                       timeout=120)
    if check and p.returncode:
        raise SmokeError(f"attacker git {args[:3]}: {p.stderr.decode()}")
    return p.stdout.decode().strip() if not isinstance(p.stdout, str) else p.stdout.strip()


def branch_tip():
    agit("fetch", "-q", "origin", f"+{RECORDS}:refs/remotes/origin/records")
    return agit("rev-parse", "refs/remotes/origin/records")


def branch_files():
    return agit("ls-tree", "-r", "--name-only", branch_tip()).split()


def branch_read(path):
    return agit("show", f"{branch_tip()}:{path}").encode()


def attack(changes, message, person="alice", email=ALICE_EMAIL):
    """One commit on the records branch: {path: bytes, or None to take it out}, pushed with a lease."""
    for _ in range(4):
        tip = branch_tip()
        index = str(attacker / "attack.index")
        if os.path.exists(index):
            os.remove(index)
        ienv = {"GIT_INDEX_FILE": index}
        agit("read-tree", tip, extra=ienv)
        for path, content in changes.items():
            if content is None:
                agit("update-index", "--force-remove", path, extra=ienv)
            else:
                blob = agit("hash-object", "-w", "--stdin", data=content)
                agit("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", extra=ienv)
        tree = agit("write-tree", extra=ienv)
        stamp = f"{int(time.time())} +0000"
        names = {"GIT_AUTHOR_NAME": person, "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_NAME": person,
                 "GIT_COMMITTER_EMAIL": email, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
        commit = agit("commit-tree", "--no-gpg-sign", tree, "-p", tip, "-m", message, extra=names)
        p = subprocess.run(["git", "-C", str(attacker), "push", "--porcelain", f"--force-with-lease={RECORDS}:{tip}",
                            "origin", f"{commit}:{RECORDS}"], env=att_env, capture_output=True, text=True, timeout=120)
        if p.returncode == 0:
            say(f"   attacker pushed {commit[:10]}: {message}")
            return commit
        say(f"   attacker push did not go ({p.stdout.strip()[-120:]} {p.stderr.strip()[-200:]}); again")
        time.sleep(3)
    raise SmokeError("the attacker could not push to the records branch")


def rows(m):
    """team_writers as the machine's coordinator keeps them: {(person, device): row}."""
    db = sqlite3.connect(f"file:{m.state / 'record.sqlite'}?mode=ro", uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        return {(r["person"], r["device"]): {k: r[k] for k in ("store", "seq", "written", "verdict", "why")}
                for r in db.execute("SELECT * FROM team_writers")}
    finally:
        db.close()


def show(label, m=None):
    m = m or bob
    found = rows(m)
    say(f"   {m.person}'s writers ({label}): " + json.dumps(
        {f"{p}/{d}": f"{r['verdict']} seq={r['seq']} {r['why']}".strip() for (p, d), r in sorted(found.items())
         if not p.startswith("aaaa")}))
    junk = [r["verdict"] for (p, _), r in found.items() if p.startswith("aaaa")]
    if junk:
        say(f"   ... and {len(junk)} junk writers: " + json.dumps({v: junk.count(v) for v in set(junk)}))
    dump(EVID / f"p3-{label}-{m.person}.json", {f"{p}/{d}": r for (p, d), r in found.items()})
    return found


def until(what, check, m=None, seconds=200):
    m = m or bob
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            found = rows(m)
        except sqlite3.Error:
            found = {}
        if check(found):
            return show(what, m)
        time.sleep(2)
    show(what + "-TIMEOUT", m)
    raise SmokeError(f"{m.person}: {what} did not happen within {seconds} s")


def genuine_record(device):
    return recordfile.parse_structure(branch_read(f"records/alice/{device}.json")).record


def forged(base, device, seq, written, sessions=()):
    return recordfile.dumps(dataclasses.replace(base, device=device, seq=seq, written=recordfile.minute(written),
                                                sessions=tuple(sessions)))


def set_up_mallory():
    """A teammate with push access whose git email is set to alice's."""
    if mallory.repo.exists():
        return None
    tm.git(mallory.folder, mallory.env, "clone", "-q", "--", URL, mallory.repo)
    mallory.git("config", "user.name", "mallory")
    mallory.git("config", "user.email", ALICE_EMAIL)
    mallory.git("checkout", "-q", "-b", f"{TAG}/mallory")
    mallory.orch("init", "--agent", "claude", "--project", "--yes", "--no-git-hooks", "--no-mod")
    rc, out = orch(mallory, "team", "on", "--yes")
    say(f"   mallory: orch team on -> rc={rc}: {out.strip().splitlines()[-1]}")
    path = mallory.state / "config.json"
    cfg = json.loads(path.read_text())
    cfg.update(level0_seconds=1, team_fetch_minutes=1)
    write(path, json.dumps(cfg, indent=2) + "\n")
    say("   mallory: orch team whoami -> " + orch(mallory, "team", "whoami")[1].strip().replace("\n", " | "))
    return Session("mallory", str(mallory.repo), tm.hook_commands(mallory.repo / ".claude" / "settings.local.json"),
                   mallory.env)


def main():
    if not attacker.exists():
        tm.git(BASE, att_env, "clone", "-q", "--", URL, attacker)
    m_session = set_up_mallory()
    with alice.coordinator(), bob.coordinator(), mallory.coordinator():
        say("S1 baseline: what bob reads now")
        genuine_device = next(p.split("/")[2][:-5] for p in branch_files() if p.startswith("records/alice/"))
        key = ("alice", genuine_device)
        until("S1-baseline", lambda f: f.get(key, {}).get("verdict") == "admitted")

        say("S2 mallory, git email alice's, starts a session and sends her record")
        m_session.start()
        mallory.wait("session registration", lambda: bool(mallory.status().get("sessions")))
        say("   mallory: orch team push -> " + " | ".join(orch(mallory, "team", "push")[1].strip().splitlines()))
        m_dev = mallory.status()["team"]["me"]["device"]
        until("S2-mallory-as-alice", lambda f: f.get(("alice", m_dev), {}).get("verdict") == "admitted")
        show("S2-alice-view", alice)
        say("   alice's status about her own name: " + json.dumps(alice.status()["team"].get("me")))

        say("S3 four forged alice devices, written in the future (clamped to now)")
        base = genuine_record(genuine_device)
        fakes = {f"records/alice/{secrets.token_hex(6)}.json": None for _ in range(4)}
        for i, path in enumerate(fakes):
            fakes[path] = forged(base, path.split("/")[2][:-5], 1, time.time() + 86400)
        attack(fakes, "orchestraty records: alice four devices [skip ci]")
        until("S3-genuine-pushed-out", lambda f: f.get(key, {}).get("verdict") == "ignored")

        say("S4 the forged devices taken out")
        attack({p: None for p in fakes}, "orchestraty records: alice four devices removed [skip ci]")
        until("S4-genuine-back", lambda f: f.get(key, {}).get("verdict") == "admitted")

        say("S5 a forged record for alice's real device with seq 2**53 and no sessions")
        base = genuine_record(genuine_device)
        attack({f"records/alice/{genuine_device}.json": forged(base, genuine_device, 2 ** 53, time.time())},
               f"orchestraty records: alice/{genuine_device} {2 ** 53} [skip ci]")
        until("S5-poisoned", lambda f: f.get(key, {}).get("seq") == 2 ** 53)

        say("S6 alice starts a session and sends her next real record")
        a_session = Session("alice-2", str(alice.repo), tm.hook_commands(alice.repo / ".claude" / "settings.local.json"),
                            alice.env)
        a_session.start()
        alice.wait("session registration", lambda: any(s["id"] == a_session.sid
                                                       for s in alice.status().get("sessions", [])))
        say("   alice: orch team push -> " + " | ".join(orch(alice, "team", "push")[1].strip().splitlines()))
        real = recordfile.parse_structure(branch_read(f"records/alice/{genuine_device}.json")).record
        say(f"   the file on GitHub now: seq {real.seq}, {len(real.sessions)} session(s)")
        until("S6-real-record-dropped", lambda f: f.get(key, {}).get("why") == "rollback")
        say("   alice's own team status: sent=" + json.dumps(alice.status()["team"].get("sent")))
        write(EVID / "p3-S6-alice-doctor.txt", orch(alice, "doctor", "--no-index")[1])
        write(EVID / "p3-S6-bob-team.txt", orch(bob, "team")[1])

        say("S7 64 junk files that sort before every handle (records/aaaa/<device>.json)")
        junk = {f"records/aaaa/{i:012x}.json": b"{}" for i in range(64)}
        attack(junk, "orchestraty records: aaaa [skip ci]", person="aaaa", email="aaaa@example.invalid")
        until("S7-flooded", lambda f: f.get(("alice", m_dev), {}).get("verdict") == "ignored")
        write(EVID / "p3-S7-bob-team.txt", orch(bob, "team")[1])

        say("S8 the junk taken out")
        attack({p: None for p in junk}, "orchestraty records: aaaa removed [skip ci]", person="aaaa",
               email="aaaa@example.invalid")
        until("S8-unflooded", lambda f: f.get(("alice", m_dev), {}).get("verdict") == "admitted")

        say("S9 a record file over 256 KiB")
        big_dev = secrets.token_hex(6)
        big = json.dumps({"format": 1, "pad": "x" * (300 * 1024)}).encode()
        attack({f"records/bob/{big_dev}.json": big}, f"orchestraty records: bob/{big_dev} 1 [skip ci]",
               person="bob", email="bob@example.invalid")
        until("S9-too-large", lambda f: f.get(("bob", big_dev), {}).get("why") == "too-large")
        attack({f"records/bob/{big_dev}.json": None}, f"orchestraty records: bob/{big_dev} removed [skip ci]",
               person="bob", email="bob@example.invalid")

        say("S10 each machine deletes its record: orch team off --forget")
        a_session.end()
        m_session.end()
        for m in (alice, mallory, bob):
            rc, out = orch(m, "team", "off", "--forget", "--yes")
            say(f"   {m.person}: rc={rc}: " + " | ".join(out.strip().splitlines()))
        say("   files left on the records branch: " + json.dumps(branch_files()))
        show("S10-after-forget")


if __name__ == "__main__":
    main()
