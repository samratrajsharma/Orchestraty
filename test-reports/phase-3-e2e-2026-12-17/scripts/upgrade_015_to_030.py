"""Upgrade path: 0.1.5 (PyPI) -> 0.3.0 (PyPI) -> back to 0.1.5, in a sandbox.

Uses the repository's smoke.py helpers for the sandbox and the scripted sessions.
"""
import json
import os
import sqlite3
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _where  # noqa: E402  (puts the repository's scripts/ folder on sys.path)
import smoke  # noqa: E402
from smoke import (A_PY_KEYWORD_ONLY, Session, hook_commands, install_wheel, isolated_env, make_repository,
                   make_venv, run, venv_file, wait_for_note, write)

SP = _where.SP
OLD = os.path.join(SP, "dl_015", "orchestraty-0.1.5-py3-none-any.whl")
NEW = os.path.join(SP, "dl_pypi", "orchestraty-0.3.0-py3-none-any.whl")


def schema(state):
    db = sqlite3.connect(f"file:{os.path.join(state, 'record.sqlite')}?mode=ro", uri=True)
    try:
        v = db.execute("PRAGMA user_version").fetchone()[0]
        tables = [r[0] for r in db.execute("select name from sqlite_master where type='table'")]
        counts = {}
        for t in ("sessions", "findings", "notes"):
            if t in tables:
                counts[t] = db.execute(f"select count(*) from {t}").fetchone()[0]
        meta = None
        if "meta" in tables:
            meta = db.execute("select * from meta").fetchall()
        return v, counts, meta
    finally:
        db.close()


def main():
    folder = os.path.realpath(tempfile.mkdtemp(prefix="orch-upgrade-", dir=os.path.join(SP, "tmp")))
    env = isolated_env(folder)
    venv = os.path.join(folder, "venv")
    python = make_venv(venv, env)
    orch = [venv_file(venv, "orch")]
    install_wheel(python, OLD, env)
    print("installed:", run(orch + ["--version"], env).stdout.decode().strip())
    repo, wt_a, wt_b = make_repository(folder, env)
    run(orch + ["init", "--yes", "--no-git-hooks"], env, cwd=repo)
    commands = hook_commands(os.path.join(env["CLAUDE_CONFIG_DIR"], "settings.json"))
    a = Session("up-a", wt_a, commands, env)
    b = Session("up-b", wt_b, commands, env)
    a.start(); b.start()
    a_py = os.path.join(wt_a, "a.py")
    a.before_edit(a_py); write(a_py, A_PY_KEYWORD_ONLY); a.after_edit(a_py)
    note = wait_for_note(b, os.path.join(wt_b, "b.py"), 120)
    print("0.1.5 note heard by B:", bool(note), note[:120])
    st = json.loads(run(orch + ["status", "--json"], env).stdout)
    print("0.1.5 status sessions:", len(st.get("sessions", [])) if isinstance(st, dict) else st)
    time.sleep(2)
    print("record under 0.1.5:", schema(env["ORCH_HOME"]))
    findings_old = run(orch + ["findings"], env, check=False).stdout.decode()
    print("0.1.5 findings:\n", findings_old[:600])

    # --- upgrade to 0.3.0, WITHOUT running orch init (the README says the coordinator restarts by itself)
    install_wheel(python, NEW, env)
    print("installed:", run(orch + ["--version"], env).stdout.decode().strip())
    t0 = time.monotonic()
    # keep sessions active so hooks run (the 0.1.5 hook script is still the one installed)
    for i in range(80):
        a.event("PostToolUse", tool_name="Bash", tool_use_id=f"t{i}", tool_input={"command": "ls"},
                tool_response={"stdout": "x"})
        try:
            v = schema(env["ORCH_HOME"])[0]
        except Exception as exc:  # record locked / mid-migration
            v = f"err {exc}"
        alive = os.path.join(env["ORCH_HOME"], "coordinator.json")
        if isinstance(v, int) and v >= 6:
            break
        time.sleep(1)
    print(f"after upgrade (no orch init): record schema={schema(env['ORCH_HOME'])} in {time.monotonic() - t0:.1f}s")
    st = run(orch + ["status"], env, check=False)
    print("0.3.0 status rc", st.returncode, st.stdout.decode()[:900], st.stderr.decode()[:300])
    doc = run(orch + ["doctor", "--no-index"], env, cwd=repo, check=False)
    print("0.3.0 doctor rc", doc.returncode, "\n", doc.stdout.decode()[-1500:])
    fnd = run(orch + ["findings"], env, check=False)
    print("0.3.0 findings rc", fnd.returncode, fnd.stdout.decode()[:600])
    # now the documented step
    ini = run(orch + ["init", "--yes", "--no-git-hooks"], env, cwd=repo, check=False)
    print("0.3.0 orch init rc", ini.returncode, ini.stdout.decode()[-600:])

    # --- downgrade back to 0.1.5
    run([python, "-m", "pip", "install", "--no-index", "--no-deps", "--no-cache-dir", "--force-reinstall",
         "--disable-pip-version-check", "--quiet", OLD], env)
    print("installed:", run(orch + ["--version"], env).stdout.decode().strip())
    time.sleep(3)
    st = run(orch + ["status"], env, check=False)
    print("downgraded status rc", st.returncode, (st.stdout + st.stderr).decode()[:900])
    doc = run(orch + ["doctor", "--no-index"], env, cwd=repo, check=False)
    print("downgraded doctor rc", doc.returncode, "\n", doc.stdout.decode()[-1500:], doc.stderr.decode()[-500:])
    b.event("PostToolUse", tool_name="Bash", tool_use_id="z", tool_input={"command": "ls"}, tool_response={})
    time.sleep(5)
    log = os.path.join(env["ORCH_HOME"], "coordinator.log")
    if os.path.exists(log):
        print("coordinator.log tail:\n", open(log, encoding="utf-8", errors="replace").read()[-1500:])
    print("record after downgrade attempt:", schema(env["ORCH_HOME"]))
    run(orch + ["coordinator", "stop"], env, check=False, timeout=120)
    print("FOLDER", folder)


if __name__ == "__main__":
    main()
