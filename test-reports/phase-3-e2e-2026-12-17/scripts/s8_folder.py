"""Folder projects (no git), with watch_all on:
  1. what the snapshot copies into the state folder: a 0600 .env, a 0600 key, a symlink to a
     file outside the project; the modes of the copies;
  2. a named pipe (FIFO) in the folder: does the snapshot's open() block the coordinator?"""
import json
import os
import stat
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h import Box, edit, note_of, text, write  # noqa: E402

R = []


def check(name, ok, detail=""):
    R.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{str(detail)[:400]}]" if detail else ""), flush=True)


def modes(root):
    out = []
    for top, dirs, files in os.walk(root):
        for n in dirs + files:
            p = os.path.join(top, n)
            st = os.lstat(p)
            out.append((oct(stat.S_IMODE(st.st_mode)), "d" if stat.S_ISDIR(st.st_mode) else "f", os.path.relpath(p, root)))
    return out


box = Box("s8")
box.init(cwd=box.folder)
rc, out, err = box.orch("config", "track", "on")
check("orch config track on (watch_all)", rc == 0, out + err)
work = os.path.join(box.folder, "work")
outside = os.path.join(box.folder, "outside")
os.makedirs(outside)
write(os.path.join(outside, "secret.txt"), "OUTSIDE-SECRET-77\n")

# ---- 1. copies of private files
proj = os.path.join(work, "proj")
write(os.path.join(proj, "app.py"), "def f(x):\n    return x\n")
write(os.path.join(proj, ".env"), "API_KEY=sk-test-PRIVATE-ENV-4242\n")
os.chmod(os.path.join(proj, ".env"), 0o600)
write(os.path.join(proj, "deploy_key"), "-----BEGIN OPENSSH PRI" + "VATE KEY-----\nFAKEKEYDATA-9191\n")  # two parts: no file holds a key header
os.chmod(os.path.join(proj, "deploy_key"), 0o600)
os.symlink(os.path.join(outside, "secret.txt"), os.path.join(proj, "link.txt"))
S = box.session("f1", proj)
S.start()
edit(S, os.path.join(proj, "app.py"), "def f(x, y):\n    return x\n")
time.sleep(5)
folders = os.path.join(box.state, "folders")
found = {"env": [], "key": [], "outside": []}
for top, dirs, files in os.walk(folders):
    for n in files:
        p = os.path.join(top, n)
        try:
            data = open(p, "rb").read()
        except OSError:
            continue
        m = oct(stat.S_IMODE(os.stat(p).st_mode))
        if b"PRIVATE-ENV-4242" in data:
            found["env"].append((m, os.path.relpath(p, box.state)))
        if b"FAKEKEYDATA-9191" in data:
            found["key"].append((m, os.path.relpath(p, box.state)))
        if b"OUTSIDE-SECRET-77" in data:
            found["outside"].append((m, os.path.relpath(p, box.state)))
print("   copies:", json.dumps(found))
print("   state root mode:", oct(stat.S_IMODE(os.stat(box.state).st_mode)),
      "folders mode:", oct(stat.S_IMODE(os.stat(folders).st_mode)) if os.path.exists(folders) else None)
check("symlink to a file outside the project is not followed", not found["outside"], found["outside"])
loose = [c for c in found["env"] + found["key"] if c[0] not in ("0o600", "0o400")]
check("a 0600 .env / key is not copied with looser permissions", not loose, loose)
S.end()

# ---- 2. a FIFO in a folder project
proj2 = os.path.join(work, "proj2")
write(os.path.join(proj2, "app.py"), "def g(x):\n    return x\n")
os.mkfifo(os.path.join(proj2, "pipe"))
status_path = os.path.join(box.state, "status.json")
before = os.stat(status_path).st_mtime if os.path.exists(status_path) else 0
T = box.session("f2", proj2)
T.start()
edit(T, os.path.join(proj2, "app.py"), "def g(x, y):\n    return x\n")
# a git session elsewhere, to see whether the coordinator still works
top, (wa,) = box.repo(name="gitrepo", files={"a.py": "def a(x):\n    return x\n"}, worktrees=("a",))
G = box.session("g1", wa)
G.start()
edit(G, os.path.join(wa, "a.py"), "def a(x, y):\n    return x\n")
time.sleep(15)
st = box.status()
sessions = [s.get("id") or s.get("session") for r in st.get("repositories", []) for s in r.get("sessions", [])]
blob = json.dumps(st)
print("   status after 15 s:", blob[:300])
stuck = "g1" not in blob
log = box.log(4000)
check("coordinator keeps working with a FIFO in a folder project", not stuck, log[-1500:] if stuck else "")
# unblock: open the FIFO for writing, then close it (the reader sees EOF)
if stuck:
    fd = os.open(os.path.join(proj2, "pipe"), os.O_WRONLY | os.O_NONBLOCK)
    os.close(fd)
    time.sleep(10)
    st2 = box.status()
    check("after the FIFO is written to, the coordinator resumes", "g1" in json.dumps(st2), json.dumps(st2)[:300])
box.stop()
print(f"\n{sum(ok for _, ok in R)}/{len(R)} passed; box {box.folder}")
