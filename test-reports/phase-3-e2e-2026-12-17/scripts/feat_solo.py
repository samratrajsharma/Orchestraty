"""Features, end to end, one sandbox: overlap rules O1-O6 and routes, same folder, claims (soft and
hard), steer, wake, push line, merge order, handoff/resume, together (fails together), findings,
label, stats, feedback, missed, restore and uninstall."""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h import Box, edit, note_of, text, wait_for_note, write  # noqa: E402

R = []


def check(name, ok, detail=""):
    R.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{str(detail)[:300]}]" if detail and not ok else ""), flush=True)


box = Box("feat")
files = {
    "pay.py": "def charge(amount, currency):\n    return amount\n\n\ndef total(items):\n    return sum(items)\n\n\n"
              "def gone(x):\n    return x\n\n\ndef shared(x):\n    return x\n",
    "use.py": "from pay import charge, gone, total\n\n\ndef checkout():\n    return charge(1, 'EUR') + gone(2) + total([1])\n",
    "api.py": "from fastapi import FastAPI\napp = FastAPI()\n\n\n@app.get('/users/{uid}')\ndef user(uid: int):\n    return uid\n",
    "notes.txt": "hello\n",
    "tests/test_merge.py": "from pay import shared\n\n\ndef test_shared():\n    assert shared(2) == 2\n",
}
top, (wa, wb, wc) = box.repo(files=files, worktrees=("a", "b", "c"))
box.init(cwd=top)  # with the push line offered (git hooks), --yes
A, B, C = box.session("fa", wa), box.session("fb", wb), box.session("fc", wc)
for s in (A, B, C):
    s.start()

# O3 + O6: breaking change in A, caller in B's file
edit(A, f"{wa}/pay.py", files["pay.py"].replace("def charge(amount, currency)", "def charge(amount, *, currency)"))
n = wait_for_note(B, f"{wb}/use.py", 30)
check("O3 strong: B told before editing use.py", "charge" in n and "currency" in n, n)
n2 = B.before_edit(f"{wb}/use.py")
check("silence rule: the same note is not repeated", n2 == "", n2)
# O4: A removes gone(), still used by C's file
edit(A, f"{wa}/pay.py", open(f"{wa}/pay.py").read().replace("def gone(x):\n    return x\n\n\n", ""))
n = wait_for_note(C, f"{wc}/use.py", 30)
check("O4/O3 strong: C told gone() was removed (or charge) before editing use.py", "gone" in n or "charge" in n, n)
# O1 weak: same non-code file in A and B -> no note to anyone
edit(A, f"{wa}/notes.txt", "a\n")
nb, _ = edit(B, f"{wb}/notes.txt", "b\n")
time.sleep(3)
st = box.status()
rules = [f["rule"] for r in st.get("repositories", []) for f in r.get("findings", r.get("overlaps", []))]
check("O1 weak: same file in two sessions shows in status, no note", "O1" in json.dumps(st) and nb == "", (rules, nb))
# O2 medium: same function changed in both A and B
edit(A, f"{wa}/pay.py", open(f"{wa}/pay.py").read().replace("return sum(items)", "return sum(items) + 0"))
edit(B, f"{wb}/pay.py", open(f"{wb}/pay.py").read().replace("return sum(items)", "return sum(items) * 1"))
time.sleep(3)
nxt_a = note_of(A.event("PostToolUse", tool_name="Bash", tool_use_id="x1", tool_input={"command": "ls"}, tool_response={}))
nxt_b = note_of(B.event("PostToolUse", tool_name="Bash", tool_use_id="x2", tool_input={"command": "ls"}, tool_response={}))
check("O2 medium: both told the same function changed", "total" in (nxt_a + nxt_b), (nxt_a[:200], nxt_b[:200]))
# O5: same route changed in both
edit(A, f"{wa}/api.py", files["api.py"].replace("return uid", "return uid + 1"))
edit(C, f"{wc}/api.py", files["api.py"].replace("return uid", "return -uid"))
time.sleep(4)
na = note_of(A.event("PostToolUse", tool_name="Bash", tool_use_id="x3", tool_input={"command": "ls"}, tool_response={}))
nc = note_of(C.event("PostToolUse", tool_name="Bash", tool_use_id="x4", tool_input={"command": "ls"}, tool_response={}))
check("O5 strong: same HTTP route GET /users/{uid} told", "/users/{uid}" in (na + nc), (na[:300], nc[:300]))
# O6 at end of turn for A
stop = text(A.event("Stop", stop_hook_active=False))
check("O6: A hears at Stop that callers are left behind", "left" in stop or "still use" in stop, stop[:300])
# same folder: a second session in A's worktree
A2 = box.session("fa2", wa)
A2.start()
time.sleep(3)
n = note_of(A2.event("PostToolUse", tool_name="Bash", tool_use_id="x5", tool_input={"command": "ls"}, tool_response={}))
check("same folder: told to use a worktree", "worktree" in n, n[:300])
A2.end()
# claims
rc, out, err = box.orch("claim", "tests/test_merge.py", "--session", "fc", cwd=wc)
check("orch claim (soft)", rc == 0, out + err)
time.sleep(3)
n = B.before_edit(f"{wb}/tests/test_merge.py")
check("soft claim: B told before editing the claimed file", "claim" in n.lower(), n[:300])
rc, out, err = box.orch("claim", "api.py", "--hard", "--session", "fc", cwd=wc)
time.sleep(3)
raw = B._edit("PreToolUse", f"{wb}/api.py")
d = json.loads(raw or b"{}").get("hookSpecificOutput", {})
check("hard claim: B's edit asks its user (permissionDecision ask)", d.get("permissionDecision") == "ask", raw[:300])
rc, out, err = box.orch("claims")
check("orch claims lists both", out.count("#") >= 2 or "api.py" in out, out[:300])
# steer: strong note stops the edit
box.orch("config", "steer", "on")
edit(C, f"{wc}/pay.py", open(f"{wc}/pay.py").read().replace("def shared(x)", "def shared(x, y)"))
time.sleep(4)
raw = A._edit("PreToolUse", f"{wa}/tests/test_merge.py")
d = json.loads(raw or b"{}").get("hookSpecificOutput", {})
check("steer on: a strong note stops the edit (deny)", d.get("permissionDecision") == "deny", raw[:400])
box.orch("config", "steer", "off")
# wake
rc, out, err = box.orch("config", "wake", "on")
settings = json.load(open(os.path.join(box.env["CLAUDE_CONFIG_DIR"], "settings.json")))
check("wake on installs an asyncRewake Stop hook", "Wake" in json.dumps(settings.get("hooks", {}).get("Stop", [])), out)
box.orch("config", "wake", "off")
# push line: commit A's work and dry-run push to a bare remote
bare = os.path.join(box.folder, "remote.git")
box.git(box.folder, "init", "-q", "--bare", bare)
box.git(wa, "remote", "add", "up", bare) if "up" not in box.git(wa, "remote") else None
box.git(wa, "add", "-A")
box.git(wa, "commit", "-q", "-m", "a's work")
time.sleep(4)
p = subprocess.run(["git", "push", "--dry-run", "up", "repo-a"], cwd=wa, env=box.env, capture_output=True)
check("push line printed at git push, push not blocked", p.returncode == 0 and b"Orchestraty" in p.stderr,
      (p.returncode, p.stderr[-400:]))
print("   push line:", text(p.stderr).strip().splitlines()[-1][:300] if p.stderr else "")
rc, out, err = box.orch("merge-order", cwd=top)
check("orch merge-order answers", rc == 0 and "merge" in out.lower(), out[:300])
print("   ", out.strip()[:300])
rc, out, err = box.orch("handoff", "--session", "fa", cwd=wa)
check("orch handoff packages the session", rc == 0, out[-300:] + err)
hid = next((w for w in out.split() if len(w) >= 6 and w.isalnum()), "")
import re
m = re.search(r"orch resume ([A-Za-z0-9-]+)", out)
if m:
    rc, out2, err2 = box.orch("resume", m.group(1), "--agent", "claude", "--dry-run", cwd=wa)
    check("orch resume --dry-run says what would run", rc == 0 and "worktree add" in out2, out2[:400] + err2)
else:
    check("orch handoff printed a resume command", False, out[-400:])
# together: pass alone, fail together
box.orch("together", "set", "python3 -m pytest -q -p no:cacheprovider tests", cwd=top)
box.orch("together", "on", cwd=top)
edit(B, f"{wb}/tests/test_merge.py", "from pay import shared\n\n\ndef test_shared():\n    assert shared(2) == 2\n\n\n"
                                    "def test_b():\n    assert shared(3) == 3\n")
edit(C, f"{wc}/pay.py", open(f"{wc}/pay.py").read().replace("def shared(x, y):\n    return x", "def shared(x, y=0):\n    return x"))
edit(B, f"{wb}/pay.py", open(f"{wb}/pay.py").read().replace("def shared(x):\n    return x", "def shared(x):\n    return x * 1"))
deadline = time.monotonic() + 90
tog = ""
while time.monotonic() < deadline:
    rc, out, err = box.orch("status", cwd=top)
    if "together check" in out and ("fail" in out.split("together check", 1)[1] or "pass" in out.split("together check", 1)[1]):
        tog = out.split("together check", 1)[1][:400]
        break
    time.sleep(3)
check("together check ran and reported", bool(tog), tog)
print("   together:", tog.replace("\n", " | ")[:300])
# feedback commands
rc, out, err = box.orch("findings")
check("orch findings lists numbered findings", rc == 0 and "#" in out, out[:300])
rc, out, err = box.orch("label", "1", "real", "--why", "test")
check("orch label 1 real", rc == 0, out + err)
rc, out, err = box.orch("missed", "a test of missed")
check("orch missed", rc == 0, out + err)
rc, out, err = box.orch("stats")
check("orch stats", rc == 0, out[:200] + err)
rc, out, err = box.orch("feedback", "--help")
check("orch feedback exists", rc == 0, err)
# restore/uninstall keep other hooks
sp = os.path.join(box.env["CLAUDE_CONFIG_DIR"], "settings.json")
s = json.load(open(sp))
s.setdefault("hooks", {}).setdefault("PreToolUse", []).append({"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]})
s["theme"] = "dark"
json.dump(s, open(sp, "w"))
box.stop()
rc, out, err = box.orch("restore", "--yes")
s2 = json.load(open(sp))
check("orch restore removes ours, keeps the user's hook and settings",
      "echo mine" in json.dumps(s2) and "hook.py" not in json.dumps(s2.get("hooks", {})) and s2.get("theme") == "dark",
      json.dumps(s2)[:400])
rc, out, err = box.orch("uninstall", "--yes")
check("orch uninstall runs", rc == 0, out[-300:] + err)
check("state folder gone after uninstall --yes", not os.path.exists(box.state) or not os.listdir(box.state),
      os.listdir(box.state) if os.path.exists(box.state) else "")
hp = box.git(top, "config", "--get", "core.hooksPath", check=False)
check("core.hooksPath taken out by uninstall", hp == "", hp)
print(f"\n{sum(ok for _, ok in R)}/{len(R)} passed")
print("FOLDER", box.folder)
