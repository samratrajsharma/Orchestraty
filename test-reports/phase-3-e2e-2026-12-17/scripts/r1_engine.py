"""Breaking the engine through a session's own files: pathological Python a session writes, then a
normal breaking change. The coordinator must stay up and still deliver the normal note.
Cases: a 60k-term expression chain (deep AST), 3000 nested lists, 30k one-line functions
(about 1 MB), 10k-deep call chain f0->f1->..., a file of NUL bytes and invalid UTF-8, a file of
1.99 MB, a class with 5000 bases, and a 900-level nested def (syntax error expected)."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h import Box, edit, wait_for_note  # noqa: E402

CASES = {
    "chain.py": "def f(a):\n    return " + "+".join(["a"] * 60000) + "\n",
    "nested.py": "X = " + "[" * 3000 + "]" * 3000 + "\n",
    "many.py": "".join(f"def g{i}(x, y=1):\n    return x\n" for i in range(30000)),
    "deep.py": "".join(f"def f{i}(x):\n    return f{i + 1}(x)\n\n" for i in range(10000)) + "def f10000(x):\n    return x\n",
    "binary.py": "\x00\x01\xff\xfe" * 1000,
    "big.py": "# " + "x" * 1_990_000 + "\n",
    "bases.py": "class K(" + ",".join(f"B{i}" for i in range(5000)) + "):\n    pass\n",
    "defs.py": "".join("    " * i + f"def d{i}():\n" for i in range(900)) + "    " * 900 + "pass\n",
}
box = Box("r1")
files = {"pay.py": "def charge(amount, currency):\n    return amount\n",
         "use.py": "from pay import charge\n\n\ndef checkout():\n    return charge(1, 'EUR')\n"}
top, (wa, wb) = box.repo(files=files, worktrees=("a", "b"))
box.init(cwd=top)
A, B = box.session("ea", wa), box.session("eb", wb)
A.start()
B.start()
t0 = time.monotonic()
for name, body in CASES.items():
    p = os.path.join(wa, name)
    if name == "binary.py":
        A.before_edit(p)
        open(p, "wb").write(body.encode("latin-1"))
        A.after_edit(p)
    else:
        edit(A, p, body)
print(f"wrote {len(CASES)} pathological files in {time.monotonic() - t0:.1f}s", flush=True)
time.sleep(10)
st = box.status()
print("coordinator after them:", st.get("coordinator"), flush=True)
t1 = time.monotonic()
edit(A, os.path.join(wa, "pay.py"), files["pay.py"].replace("(amount, currency)", "(amount, *, currency)"))
n = wait_for_note(B, os.path.join(wb, "use.py"), 120)
print(f"normal O3 note after pathological files: {'yes' if n else 'NO'} in {time.monotonic() - t1:.1f}s: {n[:160]}", flush=True)
log = box.log(6000)
bad = [l for l in log.splitlines() if any(w in l for w in ("Traceback", "Error", "ERROR", "WARNING", "crash"))]
print("log problems:", len(bad))
for l in bad[:25]:
    print("  ", l[:300])
import resource
print("coordinator status:", box.status().get("coordinator"))
pid = (box.status().get("coordinator") or {}).get("pid")
if pid:
    try:
        rss = [l for l in open(f"/proc/{pid}/status") if l.startswith(("VmRSS", "VmHWM", "Threads"))]
        print("coordinator memory:", " ".join(x.strip() for x in rss))
    except OSError as e:
        print("no /proc:", e)
box.stop()
print("box", box.folder)
