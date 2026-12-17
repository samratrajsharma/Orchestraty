"""F-08: orch status and orch doctor while the coordinator is blocked on a FIFO (s8b ran them after it cleared)."""
import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h import Box, edit, write  # noqa: E402
box = Box("s8c")
box.init(cwd=box.folder)
box.orch("config", "track", "on")
proj = os.path.join(box.folder, "work", "proj")
write(os.path.join(proj, "app.py"), "def g(x):\n    return x\n")
fifo = os.path.join(proj, "pipe")
os.mkfifo(fifo)
T = box.session("d1", proj)
T.start()
time.sleep(6)
def blocked():
    try:
        fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)   # succeeds only while a reader waits
    except OSError:
        return False
    os.close(fd)        # this unblocks the reader: check again after the commands below
    return True
# do not probe first (probing unblocks it): run the commands, then probe
t0 = time.monotonic(); rc, out, err = box.orch("status", timeout=60)
print(f"orch status rc={rc} {time.monotonic() - t0:.1f}s:", out.strip().splitlines()[0])
t0 = time.monotonic(); rc, out, err = box.orch("doctor", timeout=120)
print(f"orch doctor rc={rc} {time.monotonic() - t0:.1f}s:", [l for l in (out + err).splitlines() if "coordinator" in l or "problem" in l.lower()])
print("a reader was blocked on the FIFO while they ran:", blocked())
box.stop()
