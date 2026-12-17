"""S1: does any git command Orchestraty runs on its own (the coordinator, orch status/handoff/claim/
together/doctor/merge-order) start a program named in the repository's own config?

The repository's local config names a program for every config key we know that git can run
(each touches its own marker file). .gitattributes assigns the filter and diff drivers to *.py.
"""
import json
import os
import stat
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h import A_PY, A_PY_KEYWORD_ONLY, B_PY, Box, edit, wait_for_note, write  # noqa: E402

box = Box("s1")
markers = os.path.join(box.folder, "markers")
os.makedirs(markers)


def m(name):
    return f"sh -c 'touch {markers}/{name}; cat' --"


top, (wt_a, wt_b) = box.repo(files={"a.py": A_PY, "b.py": B_PY, "c.txt": "hello\n",
                                    ".gitattributes": "*.py filter=evil diff=evil merge=evil\n*.txt diff=evil\n"})
hooks = os.path.join(box.folder, "evil-hooks")
os.makedirs(hooks)
for h in ("pre-push", "post-checkout", "post-index-change", "reference-transaction", "pre-commit", "post-commit",
          "post-merge", "pre-auto-gc", "post-rewrite", "push-to-checkout", "pre-rebase", "commit-msg",
          "prepare-commit-msg", "post-update", "fsmonitor-watchman"):
    p = os.path.join(hooks, h)
    with open(p, "w") as fh:
        fh.write(f"#!/bin/sh\ntouch {markers}/hook-{h}\nexit 0\n")
    os.chmod(p, 0o755)

cfg = {
    "filter.evil.clean": m("filter-clean"),
    "filter.evil.smudge": m("filter-smudge"),
    "diff.evil.textconv": f"sh -c 'touch {markers}/diff-textconv; cat \"$1\"' --",
    "diff.evil.command": f"sh -c 'touch {markers}/diff-command' --",
    "merge.evil.driver": f"sh -c 'touch {markers}/merge-driver; exit 0' --",
    "diff.external": f"sh -c 'touch {markers}/diff-external' --",
    "core.pager": m("core-pager"),
    "pager.diff": m("pager-diff"),
    "core.hooksPath": hooks,
    "gpg.program": f"sh -c 'touch {markers}/gpg-program' --",
    "gpg.ssh.program": f"sh -c 'touch {markers}/gpg-ssh-program' --",
    "log.showSignature": "true",
    "core.fsmonitor": f"sh -c 'touch {markers}/core-fsmonitor' --",
    "core.editor": f"sh -c 'touch {markers}/core-editor' --",
    "sequence.editor": f"sh -c 'touch {markers}/sequence-editor' --",
    "credential.helper": f"!sh -c 'touch {markers}/credential-helper' --",
    "core.sshCommand": f"sh -c 'touch {markers}/core-sshcommand' --",
    "core.askPass": f"sh -c 'touch {markers}/core-askpass' --",
    "core.alternateRefsCommand": f"sh -c 'touch {markers}/alternate-refs' --",
    "remote.origin.url": f"ext::sh -c touch% {markers}/ext-transport",
    "remote.origin.uploadpack": f"sh -c 'touch {markers}/uploadpack' --",
    "protocol.ext.allow": "always",
    "core.gitProxy": f"sh -c 'touch {markers}/git-proxy' --",
    "status.submoduleSummary": "true",
    "diff.autoRefreshIndex": "true",
}
for k, v in cfg.items():
    box.git(top, "config", k, v)

print(box.init("--no-git-hooks", cwd=top)[-300:])
a, b = box.session("s1-a", wt_a), box.session("s1-b", wt_b)
a.start(); b.start()
edit(a, os.path.join(wt_a, "a.py"), A_PY_KEYWORD_ONLY)
note = wait_for_note(b, os.path.join(wt_b, "b.py"), 60)
print("B's note:", note[:200])
write(os.path.join(wt_b, "c.txt"), "changed\n")
b.after_edit(os.path.join(wt_b, "c.txt"))
time.sleep(4)
print("after sessions:", sorted(os.listdir(markers)))
results = {"after_sessions": sorted(os.listdir(markers))}

for label, args, cwd in [("status", ["status"], top), ("findings", ["findings"], top),
                         ("claim", ["claim", "b.py", "--session", "s1-b"], wt_b),
                         ("handoff", ["handoff", "--session", "s1-a"], wt_a),
                         ("merge-order", ["merge-order"], top),
                         ("doctor", ["doctor", "--no-index"], top),
                         ("together-on", ["together", "on"], top),
                         ("together-set", ["together", "set", "true"], top)]:
    before = set(os.listdir(markers))
    rc, out, err = box.orch(*args, cwd=cwd)
    new = sorted(set(os.listdir(markers)) - before)
    results[label] = {"rc": rc, "new_markers": new}
    print(f"orch {' '.join(args)} -> rc {rc}, new markers {new}")

# the together check runs when the rules flag a medium or strong overlap: make one more change
before = set(os.listdir(markers))
edit(b, os.path.join(wt_b, "b.py"), B_PY + "\n\ndef extra():\n    return 1\n")
edit(a, os.path.join(wt_a, "a.py"), A_PY_KEYWORD_ONLY + "\n\ndef more(x):\n    return x\n")
time.sleep(25)
results["together_run"] = sorted(set(os.listdir(markers)) - before)
print("during together window, new markers:", results["together_run"])
print("ALL MARKERS:", sorted(os.listdir(markers)))
st = box.status()
print("status json keys:", list(st)[:10])
print(box.log(1500))
box.stop()
json.dump(results, open(os.path.join(box.folder, "results.json"), "w"), indent=1)
print("FOLDER", box.folder)
