"""Re-test of the four feature checks that failed in feat_solo.py, with scenarios that match what
each feature is documented to do:
  O5: both sessions add the same HTTP route (a body-only change is O2 by design);
  steer: a strong finding on a file that has no claim;
  together: each passes alone and fails together, lines far apart so git merges them;
  push line: the hook prints 'orchestraty:' in lower case."""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h import Box, edit, note_of, text, wait_for_note  # noqa: E402

R = []


def check(name, ok, detail=""):
    R.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{str(detail)[:400]}]" if detail else ""), flush=True)


FILLER = "".join(f"    step{i} = {i}\n" for i in range(12))
files = {
    "pay.py": "def charge(amount, currency):\n    return amount\n\n\n"
              "def shared(x):\n    a = x\n" + FILLER + "    return a\n",
    "use.py": "from pay import charge\n\n\ndef checkout():\n    return charge(1, 'EUR')\n",
    "api.py": "from fastapi import FastAPI\napp = FastAPI()\n\n\n@app.get('/users/{uid}')\ndef user(uid: int):\n    return uid\n",
    "check.py": "import glob, importlib.util, sys\nsys.path.insert(0, '.')\nbad = 0\n"
                "for path in sorted(glob.glob('tests/test_*.py')):\n"
                "    spec = importlib.util.spec_from_file_location(path[:-3].replace('/', '.'), path)\n"
                "    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
                "    for name in dir(mod):\n"
                "        if name.startswith('test_'):\n"
                "            try:\n                getattr(mod, name)()\n"
                "            except AssertionError:\n                print('FAILED', path, name); bad += 1\n"
                "sys.exit(1 if bad else 0)\n",
    "tests/test_base.py": "from pay import shared\n\n\ndef test_base():\n    assert shared(0) == 0\n",
}
box = Box("together2")
top, (wa, wb) = box.repo(files=files, worktrees=("a", "b"))
box.init(cwd=top)
A, B = box.session("t2a", wa), box.session("t2b", wb)
A.start()
B.start()

# ---- together: shared() changed at its first line by A and its last line by B
rc, out, err = box.orch("together", "set", "python3 check.py", cwd=top)
rc2, out2, err2 = box.orch("together", "on", cwd=top)
check("orch together set + on", rc == 0 and rc2 == 0, out + err + out2 + err2)
# A: breaking change to charge, its own caller updated (A alone passes)
edit(A, f"{wa}/pay.py", open(f"{wa}/pay.py").read().replace("def charge(amount, currency)", "def charge(amount, *, currency)"))
edit(A, f"{wa}/use.py", open(f"{wa}/use.py").read().replace("charge(1, 'EUR')", "charge(1, currency='EUR')"))
# B: a new caller with the old form, and its test (B alone passes)
edit(B, f"{wb}/shop.py", "from pay import charge\n\n\ndef buy():\n    return charge(2, 'USD')\n")
edit(B, f"{wb}/tests/test_shop.py", "from shop import buy\n\n\ndef test_buy():\n    assert buy() == 2\n")
results = os.path.join(box.state, "together", "results.json")
deadline = time.monotonic() + 150
got = None
while time.monotonic() < deadline:
    if os.path.exists(results):
        try:
            data = json.load(open(results))
        except ValueError:
            data = None
        if data:
            got = data
            if "fails together" in json.dumps(data):
                break
    time.sleep(3)
check("together check: 'fails together' recorded", got is not None and "fails together" in json.dumps(got),
      json.dumps(got)[:600] if got else "no results.json")
rc, out, err = box.orch("status", cwd=top)
part = out.split("together check", 1)[1][:500] if "together check" in out else out[-500:]
print("   status:", part.replace("\n", " | "))
na = note_of(A.event("PostToolUse", tool_name="Bash", tool_use_id="y3", tool_input={"command": "ls"}, tool_response={}))
nb = note_of(B.event("PostToolUse", tool_name="Bash", tool_use_id="y4", tool_input={"command": "ls"}, tool_response={}))
check("together: a session hears that it fails together", "together" in (na + nb).lower(), (na[:300], nb[:300]))
print("   A:", na[:400].replace("\n", " "))
print("   B:", nb[:400].replace("\n", " "))

box.stop()
print(f"\n{sum(ok for _, ok in R)}/{len(R)} passed; box {box.folder}")
