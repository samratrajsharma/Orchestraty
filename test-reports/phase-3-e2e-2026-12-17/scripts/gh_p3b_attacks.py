"""Real GitHub, attacks continued (gh_p3_attacks.py stopped at S4, where bob's machine kept alice's
real record out as a "rollback" after the forged devices were taken out; see the report).
Each machine starts a new session first, since a coordinator with no live session exits when idle.
S5 seq poisoning  S6 alice's next real record, read by bob and by a new reader (a second bob device)
S7 64 junk writers  S8 junk out  S9 a record over 256 KiB  S10 orch team off --forget"""
import json
import secrets
import time

from gh_common import BASE, TAG, URL, machine, orch, say, tm
from gh_p3_attacks import (EVID, alice, attack, bob, branch_files, branch_read, forged, genuine_record, mallory,
                           rows, show, until)
from orchestraty.team import recordfile
from smoke import Session, write

fresh = machine("bob-fresh", "bob")


def session(m, sid):
    s = Session(sid, str(m.repo), tm.hook_commands(m.repo / ".claude" / "settings.local.json"), m.env)
    s.start()
    m.wait("session registration", lambda: any(r["id"] == sid for r in m.status().get("sessions", [])))
    return s


def main():
    files = branch_files()
    genuine_device = "f958eae167e3"
    m_dev = mallory.status()["team"]["me"]["device"]
    key = ("alice", genuine_device)
    say("records branch files: " + json.dumps(files))
    with alice.coordinator(), bob.coordinator(), mallory.coordinator():
        live = {m.person: session(m, f"{m.person}-2") for m in (alice, bob, mallory)}
        show("S4b-bob-restarted")

        say("S5 a forged record for alice's real device with seq 2**53 and no sessions")
        base = genuine_record(genuine_device)
        say(f"   the real file before: seq {base.seq}, {len(base.sessions)} session(s)")
        attack({f"records/alice/{genuine_device}.json": forged(base, genuine_device, 2 ** 53, time.time())},
               f"orchestraty records: alice/{genuine_device} {2 ** 53} [skip ci]")
        until("S5-poisoned", lambda f: f.get(key, {}).get("seq") == 2 ** 53 and f[key]["verdict"] == "admitted")

        say("S6 alice sends her next real record (she has a live session)")
        say("   alice: orch team push -> " + " | ".join(orch(alice, "team", "push")[1].strip().splitlines()))
        real = recordfile.parse_structure(branch_read(f"records/alice/{genuine_device}.json")).record
        say(f"   the file on GitHub now: seq {real.seq}, {len(real.sessions)} session(s), by alice's machine")
        until("S6-real-record-dropped", lambda f: f.get(key, {}).get("why") == "rollback"
              and f[key]["seq"] == 2 ** 53)
        say("   alice's own team status: sent=" + json.dumps(alice.status()["team"].get("sent")))
        show("S6-alice-view", alice)
        write(EVID / "p3-S6-alice-team.txt", orch(alice, "team")[1])
        write(EVID / "p3-S6-alice-doctor.txt", orch(alice, "doctor", "--no-index")[1])
        write(EVID / "p3-S6-bob-team.txt", orch(bob, "team")[1])
        say("   a new reader (a second bob device) joins")
        f_session = fresh.install(URL, f"{TAG}/pay-fresh")
        with fresh.coordinator():
            f_session.start()
            until("S6-new-reader", lambda f: f.get(key, {}).get("verdict") == "admitted", m=fresh)
            f_session.end()

        say("S7 64 junk files that sort before every handle (records/aaaa/<device>.json)")
        junk = {f"records/aaaa/{i:012x}.json": b"{}" for i in range(64)}
        attack(junk, "orchestraty records: aaaa [skip ci]", person="aaaa", email="aaaa@example.invalid")
        until("S7-flooded", lambda f: f.get(key, {}).get("verdict") == "ignored"
              and f.get(("alice", m_dev), {}).get("verdict") == "ignored")
        write(EVID / "p3-S7-bob-team.txt", orch(bob, "team")[1])
        show("S7-alice-view", alice)

        say("S8 the junk taken out")
        attack({p: None for p in junk}, "orchestraty records: aaaa removed [skip ci]", person="aaaa",
               email="aaaa@example.invalid")
        until("S8-unflooded", lambda f: f.get(("alice", m_dev), {}).get("verdict") not in (None, "ignored"))

        say("S9 a record file over 256 KiB")
        big_dev = secrets.token_hex(6)
        big = json.dumps({"format": 1, "pad": "x" * (300 * 1024)}).encode()
        attack({f"records/bob/{big_dev}.json": big}, f"orchestraty records: bob/{big_dev} 1 [skip ci]",
               person="bob", email="bob@example.invalid")
        until("S9-too-large", lambda f: f.get(("bob", big_dev), {}).get("why") == "too-large")
        attack({f"records/bob/{big_dev}.json": None}, f"orchestraty records: bob/{big_dev} removed [skip ci]",
               person="bob", email="bob@example.invalid")

        say("S10 each machine deletes its record: orch team off --forget")
        for s in live.values():
            s.end()
        for m in (alice, mallory, bob, fresh):
            rc, out = orch(m, "team", "off", "--forget", "--yes")
            say(f"   {m.person} ({m.folder.name}): rc={rc}: " + " | ".join(out.strip().splitlines()))
        say("   files left on the records branch: " + json.dumps(branch_files()))


if __name__ == "__main__":
    main()
