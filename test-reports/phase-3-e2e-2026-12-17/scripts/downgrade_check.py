"""After upgrade_015_to_030.py: run with the upgrade sandbox folder as the argument."""
import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _where  # noqa: E402  (puts the repository's scripts/ folder on sys.path)
from smoke import Session, hook_commands, isolated_env, run, venv_file
F = sys.argv[1]
env = isolated_env(F)
orch = [venv_file(os.path.join(F, "venv"), "orch")]
print(run(orch + ["--version"], env).stdout.decode().strip())
print(run(orch + ["coordinator", "stop"], env, check=False, timeout=120).stdout.decode()[-300:])
commands = hook_commands(os.path.join(env["CLAUDE_CONFIG_DIR"], "settings.json"))
a = Session("up-a", os.path.join(F, "wt-a"), commands, env)
for i in range(12):
    a.event("PostToolUse", tool_name="Bash", tool_use_id=f"d{i}", tool_input={"command": "ls"}, tool_response={})
    time.sleep(1)
st = run(orch + ["status"], env, check=False)
print("status rc", st.returncode, (st.stdout + st.stderr).decode()[:700])
doc = run(orch + ["doctor", "--no-index"], env, cwd=os.path.join(F, "repo"), check=False)
print("doctor:", "\n".join(l for l in doc.stdout.decode().splitlines() if l.startswith(("fix", "  ", "      ->"))))
log = os.path.join(env["ORCH_HOME"], "coordinator.log")
print("log tail:", open(log, encoding="utf-8", errors="replace").read()[-1200:] if os.path.exists(log) else "(no log)")
print(sorted(os.listdir(env["ORCH_HOME"])))
run(orch + ["coordinator", "stop"], env, check=False, timeout=120)
