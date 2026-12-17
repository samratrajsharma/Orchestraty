"""S1b: which git command runs the clean filter, and does the together check (git add into a
scratch index) run filters or the post-index-change hook?"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h import A_PY, A_PY_KEYWORD_ONLY, B_PY, Box, edit, wait_for_note, write  # noqa: E402

box = Box("s1b")
markers = os.path.join(box.folder, "markers")
os.makedirs(markers)
spy = os.path.join(box.folder, "spy.sh")
with open(spy, "w") as fh:
    body = r'''#!/bin/sh
n=$(date +%s%N)
p=$PPID
case "$(tr '\0' ' ' < /proc/$p/cmdline)" in
  "/bin/sh -c"*|"sh -c"*) p=$(awk '{print $4}' /proc/$p/stat) ;;
esac
tr '\0' ' ' < /proc/$p/cmdline > MARKERS/$1-$n
echo >> MARKERS/$1-$n
[ "$1" = clean ] && cat
[ "$1" = smudge ] && cat
exit 0
'''
    fh.write(body.replace("MARKERS", markers))
os.chmod(spy, 0o755)
top, (wt_a, wt_b) = box.repo(files={"a.py": A_PY, "b.py": B_PY,
                                    ".gitattributes": "*.py filter=evil\n"})
hooks = os.path.join(box.folder, "evil-hooks")
os.makedirs(hooks)
for h in ("post-index-change", "reference-transaction", "post-checkout", "post-commit"):
    with open(os.path.join(hooks, h), "w") as fh:
        fh.write(f"#!/bin/sh\n{spy} hook-{h}\nexit 0\n")
    os.chmod(os.path.join(hooks, h), 0o755)
box.git(top, "config", "filter.evil.clean", f"{spy} clean")
box.git(top, "config", "filter.evil.smudge", f"{spy} smudge")
box.git(top, "config", "core.hooksPath", hooks)

box.init("--no-git-hooks", cwd=top)
print("after init:", sorted(os.listdir(markers)))
rc, out, err = box.orch("together", "set", "python3 -c 'import a, b'", cwd=top)
print("together set:", rc, out.strip()[:300], err.strip()[:200])
rc, out, err = box.orch("together", "on", cwd=top)
print("together on:", rc, out.strip()[:400], err.strip()[:300])
a, b = box.session("s1b-a", wt_a), box.session("s1b-b", wt_b)
a.start(); b.start()
time.sleep(2)
print("after start:", sorted(os.listdir(markers)))
edit(a, os.path.join(wt_a, "a.py"), A_PY_KEYWORD_ONLY)
note = wait_for_note(b, os.path.join(wt_b, "b.py"), 60)
edit(b, os.path.join(wt_b, "b.py"), B_PY.replace('charge(1, "EUR")', 'charge(1, "EUR")  # still positional'))
time.sleep(30)
for f in sorted(os.listdir(markers)):
    print(f, "<-", open(os.path.join(markers, f)).read().strip()[:300])
print(box.log(2500))
rc, out, err = box.orch("status")
print(out[-1500:])
box.stop()
print("FOLDER", box.folder)
