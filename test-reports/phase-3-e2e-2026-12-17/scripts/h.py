"""A small harness over the repository's smoke.py helpers: one sandbox per scenario, the PyPI
0.3.0 wheel installed in a shared venv, scripted Claude Code / Codex / Antigravity sessions
through the hook entries orch init installed. Nothing outside the sandbox is touched."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _where  # noqa: E402  (puts the repository's scripts/ folder on sys.path)
import smoke  # noqa: E402
from smoke import (A_PY, A_PY_KEYWORD_ONLY, B_PY, GIT, Session, hook_commands, isolated_env,  # noqa: E402,F401
                   make_repository, note_of, run, venv_file, wait_for_note, write)

SP = _where.SP
VENV = os.path.join(SP, "venv030")
ORCH = [os.path.join(VENV, "bin", "orch")]
PY = os.path.join(VENV, "bin", "python")


def text(b):
    return b.decode("utf-8", "replace") if isinstance(b, bytes) else str(b)


class Box:
    def __init__(self, name, keep=True):
        os.makedirs(os.path.join(SP, "tmp"), exist_ok=True)
        self.folder = os.path.realpath(tempfile.mkdtemp(prefix=f"box-{name}-", dir=os.path.join(SP, "tmp")))
        self.env = isolated_env(self.folder)
        self.state = self.env["ORCH_HOME"]
        self.keep = keep

    # --- running orch
    def orch(self, *args, cwd=None, check=False, timeout=300, data=None):
        proc = run(ORCH + [str(a) for a in args], self.env, cwd=cwd, check=check, timeout=timeout, data=data)
        return proc.returncode, text(proc.stdout), text(proc.stderr)

    def init(self, *extra, cwd=None, agent=None):
        args = ["init", "--yes"] + (["--agent", agent] if agent else []) + list(extra)
        rc, out, err = self.orch(*args, cwd=cwd or self.folder)
        if rc != 0:
            raise RuntimeError(f"orch init failed: {out}{err}")
        return out

    def commands(self):
        return hook_commands(os.path.join(self.env["CLAUDE_CONFIG_DIR"], "settings.json"))

    def session(self, sid, cwd):
        return Session(sid, cwd, self.commands(), self.env)

    def stop(self):
        self.orch("coordinator", "stop", timeout=120)

    # --- git helpers
    def git(self, cwd, *args, check=True):
        proc = run(GIT + list(args), self.env, cwd=cwd, check=check)
        return text(proc.stdout).strip()

    def repo(self, name="repo", files=None, worktrees=("a", "b")):
        top = os.path.join(self.folder, name)
        os.makedirs(top)
        self.git(top, "init", "-q")
        for rel, body in (files or {"a.py": A_PY, "b.py": B_PY}).items():
            write(os.path.join(top, rel), body)
        self.git(top, "add", "-A")
        self.git(top, "commit", "-q", "-m", "base")
        trees = []
        for w in worktrees:
            tree = os.path.join(self.folder, f"{name}-wt-{w}")
            self.git(top, "worktree", "add", "-q", "-b", f"{name}-{w}", tree)
            trees.append(tree)
        return top, trees

    # --- reading state
    def status(self):
        rc, out, err = self.orch("status", "--json")
        try:
            return json.loads(out)
        except ValueError:
            return {"_rc": rc, "_out": out, "_err": err}

    def record(self, sql, args=()):
        db = sqlite3.connect(f"file:{os.path.join(self.state, 'record.sqlite')}?mode=ro", uri=True, timeout=10)
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()

    def log(self, n=3000):
        out = []
        for root, _, files in os.walk(os.path.join(self.state, "logs")):
            for f in files:
                p = os.path.join(root, f)
                out.append(f"--- {p}\n" + open(p, encoding="utf-8", errors="replace").read()[-n:])
        return "\n".join(out)

    def wait(self, what, seconds, check, every=0.25):
        deadline = time.monotonic() + seconds
        while True:
            found = check()
            if found:
                return found
            if time.monotonic() > deadline:
                return None
            time.sleep(every)

    def du(self):
        total = 0
        for root, _, files in os.walk(self.state):
            for f in files:
                try:
                    total += os.lstat(os.path.join(root, f)).st_size
                except OSError:
                    pass
        return total


def edit(session, path, body):
    """A full edit as Claude Code makes it: PreToolUse (note returned), write, PostToolUse."""
    note = session.before_edit(path)
    write(path, body)
    after = session.after_edit(path)
    return note, after


def hook_raw(box, agent, event, payload_bytes, timeout=60):
    """Run the installed hook script directly with raw bytes on stdin; (rc, stdout, stderr, seconds)."""
    script = os.path.join(box.state, "hooks", "hook.py")
    t0 = time.monotonic()
    proc = subprocess.run([PY, "-S", "-I", script, agent, event], input=payload_bytes, capture_output=True,
                          env=box.env, timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr, time.monotonic() - t0
