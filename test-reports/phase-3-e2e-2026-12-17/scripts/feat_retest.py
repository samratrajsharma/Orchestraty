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
box = Box("retest")
top, (wa, wb) = box.repo(files=files, worktrees=("a", "b"))
box.init(cwd=top)
A, B = box.session("ra", wa), box.session("rb", wb)
A.start()
B.start()

# ---- O5: both add the same new route POST /users (different handlers)
route_a = files["api.py"] + "\n\n@app.post('/users')\ndef make_user_a():\n    return 1\n"
route_b = files["api.py"] + "\n\n@app.post('/users')\ndef make_user_b():\n    return 2\n"
edit(A, f"{wa}/api.py", route_a)
edit(B, f"{wb}/api.py", route_b)
st = box.wait("o5", 30, lambda: (lambda s: s if "O5" in json.dumps(s) else None)(box.status()))
check("O5 finding in status when both add POST /users", bool(st), "" if st else json.dumps(box.status())[:300])
time.sleep(1)
na = note_of(A.event("PostToolUse", tool_name="Bash", tool_use_id="y1", tool_input={"command": "ls"}, tool_response={}))
nb = note_of(B.event("PostToolUse", tool_name="Bash", tool_use_id="y2", tool_input={"command": "ls"}, tool_response={}))
check("O5 note names the route POST /users", "/users" in (na + nb), (na[:300], nb[:300]))
print("   A:", na[:300].replace("\n", " "))
print("   B:", nb[:300].replace("\n", " "))

# ---- steer: strong finding (breaking change) on use.py, which has no claim
rc, out, err = box.orch("config", "steer", "on")
check("orch config steer on", rc == 0, out + err)
edit(A, f"{wa}/pay.py", open(f"{wa}/pay.py").read().replace("def charge(amount, currency)", "def charge(amount, *, currency)"))
time.sleep(4)
raw = B._edit("PreToolUse", f"{wb}/use.py")
d = json.loads(raw or b"{}").get("hookSpecificOutput", {})
check("steer on: strong note stops B's edit of use.py (deny)", d.get("permissionDecision") == "deny", text(raw)[:400])
raw2 = B._edit("PreToolUse", f"{wb}/use.py")
d2 = json.loads(raw2 or b"{}").get("hookSpecificOutput", {})
print("   second attempt:", d2.get("permissionDecision"), text(raw2)[:200])
box.orch("config", "steer", "off")

# ---- together: shared() changed at its first line by A and its last line by B
rc, out, err = box.orch("together", "set", "python3 check.py", cwd=top)
rc2, out2, err2 = box.orch("together", "on", cwd=top)
check("orch together set + on", rc == 0 and rc2 == 0, out + err + out2 + err2)
body = open(f"{wa}/pay.py").read()
edit(A, f"{wa}/pay.py", body.replace("    a = x\n", "    a = x * 2\n"))
edit(A, f"{wa}/tests/test_a.py", "from pay import shared\n\n\ndef test_a():\n    assert shared(2) == 4\n")
body_b = open(f"{wb}/pay.py").read()
edit(B, f"{wb}/pay.py", body_b.replace("    return a\n", "    return a + 1\n"))
edit(B, f"{wb}/tests/test_b.py", "from pay import shared\n\n\ndef test_b():\n    assert shared(2) == 3\n")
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

# ---- push line casing (feat_solo looked for 'Orchestraty')
bare = os.path.join(box.folder, "remote.git")
box.git(box.folder, "init", "-q", "--bare", bare)
box.git(wa, "remote", "add", "up", bare)
box.git(wa, "add", "-A")
box.git(wa, "commit", "-q", "-m", "a's work")
time.sleep(4)
p = subprocess.run(["git", "push", "--dry-run", "up", "repo-a"], cwd=wa, env=box.env, capture_output=True)
check("push line printed (lower-case 'orchestraty:'), push not blocked",
      p.returncode == 0 and b"orchestraty:" in p.stderr.lower(), text(p.stderr)[-300:])

box.stop()
print(f"\n{sum(ok for _, ok in R)}/{len(R)} passed; box {box.folder}")
