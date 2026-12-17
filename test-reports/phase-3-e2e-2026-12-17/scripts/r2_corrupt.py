"""Breaking Orchestraty's own files:
  a. orch init with a malformed Claude settings.json, and with settings.json a symlink;
  b. garbage lines appended to a spool file while the coordinator runs;
  c. kill -9 of the coordinator in the middle of activity, then restart: record integrity;
  d. record.sqlite replaced by garbage: what orch status, orch doctor and a session do."""
import json
import os
import signal
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h import Box, edit, wait_for_note, write  # noqa: E402


def say(*a):
    print(*a, flush=True)


# ---- a. settings.json malformed / symlinked
box = Box("r2a")
cfg = box.env["CLAUDE_CONFIG_DIR"]
os.makedirs(cfg, exist_ok=True)
write(os.path.join(cfg, "settings.json"), '{"theme": "dark", "hooks": {"PreToolUse": [ broken')
rc, out, err = box.orch("init", "--yes", cwd=box.folder)
after = open(os.path.join(cfg, "settings.json")).read()
say(f"a1 malformed settings.json: orch init rc={rc}; file kept as it was: {after.startswith('{\"theme\": \"dark\", \"hooks\": {\"PreToolUse\": [ broken')}")
say("   ", (out + err).strip().replace("\n", " | ")[:400])
box2 = Box("r2b")
cfg2 = box2.env["CLAUDE_CONFIG_DIR"]
os.makedirs(cfg2, exist_ok=True)
real = os.path.join(box2.folder, "dotfiles", "claude-settings.json")
write(real, '{"theme": "light"}\n')
os.symlink(real, os.path.join(cfg2, "settings.json"))
rc, out, err = box2.orch("init", "--yes", cwd=box2.folder)
link = os.path.join(cfg2, "settings.json")
say(f"a2 symlinked settings.json: orch init rc={rc}; still a symlink: {os.path.islink(link)}; "
    f"target has hooks: {'hooks' in open(real).read()}; theme kept: {'light' in open(link).read()}")
say("   ", (out + err).strip().replace("\n", " | ")[:400])
rc, out, err = box2.orch("uninstall", "--yes", cwd=box2.folder)
say(f"   after uninstall: still a symlink: {os.path.islink(link)}; target: {open(real).read().strip()[:120]}")

# ---- b, c, d: one sandbox with two sessions
box = Box("r2")
files = {"pay.py": "def charge(amount, currency):\n    return amount\n",
         "use.py": "from pay import charge\n\n\ndef checkout():\n    return charge(1, 'EUR')\n"}
top, (wa, wb) = box.repo(files=files, worktrees=("a", "b"))
box.init(cwd=top)
A, B = box.session("ka", wa), box.session("kb", wb)
A.start()
B.start()
time.sleep(2)
spool = os.path.join(box.state, "spool", "claude", "ka.jsonl")
with open(spool, "ab") as fh:
    fh.write(b"\x00\xff garbage not json\n{\"half\": \n" + b"[" * 100000 + b"\n" + b"{}" * 10 + b"\n")
edit(A, os.path.join(wa, "notes.txt"), "x\n")
time.sleep(3)
st = box.status()
say(f"b  garbage spool lines: coordinator {st.get('coordinator', {}).get('running')}; sessions seen: "
    f"{sorted(s.get('id') for r in st.get('repositories', []) for s in r.get('sessions', []))}")
pid = st.get("coordinator", {}).get("pid")
# c. kill -9 in the middle of a burst of edits
for i in range(30):
    edit(A, os.path.join(wa, f"f{i}.py"), f"def f{i}(x):\n    return x\n")
    if i == 15 and pid:
        os.kill(pid, signal.SIGKILL)
say(f"c  killed coordinator pid {pid} mid-burst")
db = os.path.join(box.state, "record.sqlite")
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
say("   integrity after kill:", con.execute("pragma integrity_check").fetchone()[0])
con.close()
edit(A, os.path.join(wa, "pay.py"), files["pay.py"].replace("(amount, currency)", "(amount, *, currency)"))
n = wait_for_note(B, os.path.join(wb, "use.py"), 60)
st = box.status()
say(f"   after restart: coordinator pid {st.get('coordinator', {}).get('pid')}, note delivered: {bool(n)}")
rc, out, err = box.orch("doctor")
say("   doctor:", [l for l in out.splitlines() if l.startswith(("problem", "fail", "warn", "error"))][:5] or "no problems line")
# d. record.sqlite replaced by garbage
box.stop()
for suffix in ("", "-wal", "-shm"):
    try:
        os.unlink(db + suffix)
    except FileNotFoundError:
        pass
write(db, "this is not a database\n" * 100)
rc, out, err = box.orch("status")
say(f"d  orch status rc={rc}:", (out + err).strip().replace("\n", " | ")[:300])
rc, out, err = box.orch("doctor")
say(f"   orch doctor rc={rc}:", [l for l in (out + err).splitlines() if "record" in l.lower()][:4])
C = box.session("kc", wa)
t0 = time.monotonic()
C.start()
say(f"   a session start with a garbage record: hook took {time.monotonic() - t0:.2f}s")
time.sleep(5)
rc, out, err = box.orch("status")
say(f"   orch status after a session start rc={rc}:", (out + err).strip().replace("\n", " | ")[:300])
say("   log tail:", box.log(800).replace("\n", " | ")[-800:])
box.stop()
