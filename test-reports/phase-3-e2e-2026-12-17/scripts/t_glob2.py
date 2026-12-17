"""Team fetch glob amplification, clean run: the remote holds 40 unrelated branches x0..x39 (about
400 KB of random hex each); alice's record names her branch "x". bob's team fetch uses the refspec
+refs/heads/x*:...: how many branches, and how many bytes, land in bob's shadow repository?"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _where  # noqa: E402  (puts the repository's scripts/ folder on sys.path)
import two_machines as tm  # noqa: E402
from smoke import A_PY, A_PY_KEYWORD_ONLY, B_PY, write  # noqa: E402

SP = Path(_where.SP)
folder = Path(os.path.realpath(tempfile.mkdtemp(prefix="glob2-", dir=SP / "tmp")))
PEOPLE = ("version: 1\npeople:\n  - handle: alice\n    emails: [alice@example.invalid]\n"
          "  - handle: bob\n    emails: [bob@example.invalid]\n")
POLICY = "version: 1\nsync: on\nvisibility: private\npeople:\n  unlisted: refuse\n"
N, SIZE = 40, 200_000


def say(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def shadow_numbers(m):
    shadows = list((m.state / "shadows").glob("*.git"))
    if not shadows:
        return 0, 0
    refs = subprocess.run(["git", "--git-dir", str(shadows[0]), "for-each-ref", "--format=%(refname)",
                           "refs/orch-team/"], capture_output=True, text=True).stdout.split()
    du = subprocess.run(["du", "-sk", str(shadows[0])], capture_output=True, text=True).stdout.split()[0]
    return len([r for r in refs if "/heads/" in r]), int(du)


s = folder / "seed"
s.mkdir()
env = tm.isolated_env(folder / "seedenv")
tm.git(s, env, "init", "-q")
tm.identify(s, env, "alice")
for p, c in (("a.py", A_PY), ("b.py", B_PY), (".orchestraty/policy.yml", POLICY), (".orchestraty/people.yml", PEOPLE)):
    write(s / p, c)
tm.git(s, env, "add", "-A")
tm.git(s, env, "commit", "-q", "-m", "base")
remote = folder / "remote.git"
tm.git(folder, env, "clone", "-q", "--bare", s.as_uri(), remote)

alice = tm.Machine(folder / "alice", "alice")
bob = tm.Machine(folder / "bob", "bob")
a = alice.install(remote.as_uri(), "x")
b = bob.install(remote.as_uri(), "feat/pay")
# the sibling branches arrive AFTER bob cloned, so his own repository does not hold them
plain = folder / "plain"
tm.git(folder, env, "clone", "-q", remote.as_uri(), plain)
tm.identify(plain, env, "alice")
for i in range(N):
    tm.git(plain, env, "checkout", "-q", "-B", f"x{i}", "origin/main")
    write(plain / f"big{i}.bin", os.urandom(SIZE).hex())
    tm.git(plain, env, "add", "-A")
    tm.git(plain, env, "commit", "-q", "-m", f"x{i}")
tm.git(plain, env, "push", "-q", "origin", *[f"x{i}" for i in range(N)])
say(f"remote: {N} branches x0..x{N - 1} pushed after the installs, {SIZE * 2 // 1000} KB of hex each")
with alice.coordinator(), bob.coordinator():
    a.start()
    b.start()
    time.sleep(3)
    say("bob's shadow before:", shadow_numbers(bob))
    path = str(alice.repo / "a.py")
    a.before_edit(path)
    write(path, A_PY_KEYWORD_ONLY)
    a.after_edit(path)
    alice.git("add", "a.py")
    alice.git("commit", "-q", "-m", "currency keyword-only")
    alice.git("push", "-q", "-u", "origin", "x")
    t0 = time.monotonic()
    peak = (0, 0)
    note = ""
    while time.monotonic() - t0 < 300:
        heads, kb = shadow_numbers(bob)
        if heads > peak[0] or kb > peak[1]:
            peak = (max(heads, peak[0]), max(kb, peak[1]))
            say(f"  t+{time.monotonic() - t0:.0f}s bob's shadow: {heads} teammate-branch refs, {kb} KiB")
        if not note:
            note = b.before_edit(str(bob.repo / "b.py"))
            if note:
                say(f"  t+{time.monotonic() - t0:.0f}s bob's note: {note[:160]}")
        if note and time.monotonic() - t0 > 200:
            break
        time.sleep(2)
    heads, kb = shadow_numbers(bob)
    say(f"peak: {peak[0]} refs, {peak[1]} KiB; now: {heads} refs, {kb} KiB")
    log = (bob.state / "logs" / "coordinator.log").read_text(errors="replace")
    say("bob's team fetch lines:", [l[20:200] for l in log.splitlines() if "team fetch" in l][-4:])
print("folder", folder)
