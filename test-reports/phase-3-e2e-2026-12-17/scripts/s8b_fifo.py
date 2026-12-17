"""Follow-up to s8: with a FIFO in a followed folder project, does the coordinator hang again on
each pass, what do orch status / orch doctor say meanwhile, and does orch coordinator stop work?"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h import Box, edit, write  # noqa: E402

box = Box("s8b")
box.init(cwd=box.folder)
box.orch("config", "track", "on")
proj = os.path.join(box.folder, "work", "proj")
write(os.path.join(proj, "app.py"), "def g(x):\n    return x\n")
fifo = os.path.join(proj, "pipe")
os.mkfifo(fifo)
T = box.session("q1", proj)
T.start()
edit(T, os.path.join(proj, "app.py"), "def g(x, y):\n    return x\n")


def as_of():
    try:
        return json.load(open(os.path.join(box.state, "status.json"))).get("as_of")
    except (OSError, ValueError):
        return None


def unblock():
    try:
        fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
        os.close(fd)
        return True
    except OSError:
        return False              # no reader waiting


for round_ in range(4):
    a = as_of()
    time.sleep(8)
    b = as_of()
    waiting = unblock()
    print(f"round {round_}: status.json as_of {a} -> {b}; a reader was blocked on the FIFO: {waiting}", flush=True)
time.sleep(1)
t0 = time.monotonic()
rc, out, err = box.orch("status", timeout=60)
print(f"orch status rc={rc} in {time.monotonic() - t0:.1f}s:", out.strip().splitlines()[:3])
t0 = time.monotonic()
rc, out, err = box.orch("doctor", timeout=120)
print(f"orch doctor rc={rc} in {time.monotonic() - t0:.1f}s:", (out + err).strip()[-600:])
t0 = time.monotonic()
rc, out, err = box.orch("coordinator", "stop", timeout=120)
print(f"orch coordinator stop rc={rc} in {time.monotonic() - t0:.1f}s:", (out + err).strip()[-300:])
os.unlink(fifo)
print("log tail:\n" + box.log(1500))
