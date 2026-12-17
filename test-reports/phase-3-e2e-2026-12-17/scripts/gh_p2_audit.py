"""Real GitHub: everything Orchestraty left on the remote, read back with plain git into a bare
audit clone: every ref, the custom record refs (including the earlier run's), the records branch
and its history, each record's commit header and JSON, and a scan for anything personal."""
import json
import re
import subprocess

from gh_common import BASE, URL, machine, say

audit = BASE / "audit.git"
env = machine("auditor", "bob", shim=False).env


def git(*args, check=True):
    p = subprocess.run(["git", "-C", str(audit)] + list(args), env=env, capture_output=True, text=True, timeout=120)
    if check and p.returncode:
        raise SystemExit(f"git {args} failed: {p.stderr}")
    return p.stdout


if not audit.exists():
    subprocess.run(["git", "init", "-q", "--bare", str(audit)], env=env, check=True)
git("fetch", "-q", "--no-tags", URL, "+refs/*:refs/audit/*")
refs = git("for-each-ref", "--format=%(refname) %(objectname)", "refs/audit/").split("\n")
say("refs on GitHub now:\n  " + "\n  ".join(r for r in refs if r))
records = []
for line in filter(None, refs):
    ref, sha = line.split()
    if ref.startswith("refs/audit/orchestraty/"):
        records.append((ref, sha, "record.json"))
branch = "refs/audit/heads/orchestraty/records"
if git("rev-parse", "--verify", "--quiet", branch, check=False).strip():
    say("records branch history:\n" + git("log", "--format=%h %an <%ae> %ad | %s", "--date=iso-strict", branch))
    for path in git("ls-tree", "-r", "--name-only", branch).split():
        records.append((branch, path, path))
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
for ref, sha_or_path, path in records:
    rev = sha_or_path if path == "record.json" else branch
    header = git("cat-file", "commit", rev if path == "record.json" else
                 git("log", "-1", "--format=%H", branch, "--", path).strip()).split("\n\n")[0]
    data = git("show", f"{rev}:{path}")
    rec = json.loads(data)
    say(f"=== {ref if path == 'record.json' else path} ({len(data)} bytes)\n{header}\n"
        + json.dumps(rec, indent=1, sort_keys=True))
    found = sorted(set(m.group(0) for m in EMAIL.finditer(data + header)))
    say(f"    emails in record + commit: {found}; keys: {sorted(rec)}")
