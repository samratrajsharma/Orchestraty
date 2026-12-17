"""Real GitHub, no shim: what `orch team on` does in a cloud container whose git proxy adds
credentials, on the private test repository."""
import json

from gh_common import TAG, URL, machine, orch, say, tm

m = machine("p0-bob", "bob", shim=False)
if not m.repo.exists():
    tm.git(m.folder, m.env, "clone", "-q", "--", URL, m.repo)
    tm.identify(m.repo, m.env, "bob")
    m.git("checkout", "-q", "-b", f"{TAG}/probe-check")
    say("init:", orch(m, "init", "--agent", "claude", "--project", "--yes", "--no-git-hooks", "--no-mod")[0])
rc, out = orch(m, "team", "on", "--yes")
say(f"orch team on --yes -> rc={rc}\n{out}")
rc, out = orch(m, "status", "--json")
team = (json.loads(out)["repositories"] or [{}])[0].get("team")
say("status team block:", json.dumps(team, indent=1)[:3000])
rc, out = orch(m, "doctor")
say(f"orch doctor -> rc={rc}\n{out[-3000:]}")
rc, out = orch(m, "team", "--help")
say(out[:1500])
