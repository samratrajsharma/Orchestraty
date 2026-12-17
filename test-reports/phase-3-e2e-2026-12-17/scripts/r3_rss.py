"""Baseline memory of the coordinator with a tiny repository and two sessions (for comparison
with r1_engine.py's figure after pathological files)."""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h import Box, edit  # noqa: E402
box = Box("r3")
files = {"pay.py": "def charge(amount, currency):\n    return amount\n",
         "use.py": "from pay import charge\n\n\ndef checkout():\n    return charge(1, 'EUR')\n"}
top, (wa, wb) = box.repo(files=files, worktrees=("a", "b"))
box.init(cwd=top)
A, B = box.session("ma", wa), box.session("mb", wb)
A.start(); B.start()
edit(A, os.path.join(wa, "pay.py"), files["pay.py"].replace("(amount, currency)", "(amount, *, currency)"))
time.sleep(8)
pid = box.status().get("coordinator", {}).get("pid")
print("baseline:", " ".join(l.strip() for l in open(f"/proc/{pid}/status") if l.startswith(("VmRSS", "VmHWM", "Threads"))))
box.stop()
