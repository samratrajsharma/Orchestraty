"""Shared parts of the real-GitHub runs: machines built on scripts/two_machines.py's Machine,
pointed at the private test repository, with an optional shim for the anonymous-read probe."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _where  # noqa: E402  (puts the repository's scripts/ folder on sys.path)
import two_machines as tm  # noqa: E402
from smoke import run, write  # noqa: E402

URL = os.environ.get("ORCH_E2E_REMOTE", "")          # https URL of a private test repository you own
if not URL.startswith("https://"):
    raise SystemExit("set ORCH_E2E_REMOTE to the https URL of a private test repository you own")
TAG = os.environ.get("ORCH_E2E_TAG", "e2e-1217")          # prefix of every branch these runs push
SP = Path(_where.SP)
BASE = Path(os.environ.get("ORCH_E2E_GH_DIR") or (SP / "tmp" / "gh"))
BASE.mkdir(parents=True, exist_ok=True)
SHIM = BASE / "shim"

# The cloud container's git proxy adds credentials to every request for an attached repository, so
# the anonymous-read probe gets the branch list and calls a private repository public. The shim makes
# the probe answer what GitHub answers an anonymous request for a private repository: a refusal (False).
SHIM_CODE = '''\
import os
if os.environ.get("ORCH_E2E_PROBE_ANSWER") == "False":
    from orchestraty.team import probe as _probe
    def _refused(url, timeout=_probe.TIMEOUT):
        return False if _probe.https_form(url) else None
    _probe.anonymous_read = _refused
if os.environ.get("ORCH_E2E_403_REFUSED") == "1":
    # The proposed fix for the records-branch fallback: a push the host or a gateway answers with
    # HTTP 403 is a refusal of the ref, not a network failure, so the writer moves to the records branch.
    from orchestraty import remote as _remote
    _parse = _remote.parse_push
    def _parse_403(returncode, stdout, stderr, dst):
        result = _parse(returncode, stdout, stderr, dst)
        if result.kind == "failed" and "returned error: 403" in stderr:
            return _remote.PushResult("refused", "HTTP 403 from the host or a gateway")
        return result
    _remote.parse_push = _parse_403
'''


def say(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def machine(name, person, shim=True, refused_403=None):
    """A machine in BASE/<name> that runs Orchestraty from this checkout against the real host.
    shim: the probe answers False (see SHIM_CODE); refused_403: a 403 on a push counts as a refusal
    (default: the ORCH_E2E_403_REFUSED environment variable of this run)."""
    m = tm.Machine(BASE / name, person, real_host=True)
    if shim:
        write(SHIM / "sitecustomize.py", SHIM_CODE)
        m.env["PYTHONPATH"] = str(SHIM) + os.pathsep + m.env["PYTHONPATH"]
        m.env["ORCH_E2E_PROBE_ANSWER"] = "False"
        if refused_403 if refused_403 is not None else os.environ.get("ORCH_E2E_403_REFUSED") == "1":
            m.env["ORCH_E2E_403_REFUSED"] = "1"
    return m


def orch(m, *args, timeout=60):
    """(returncode, stdout+stderr) of one orch command in the machine's clone."""
    p = subprocess.run(m.command + list(args), cwd=m.repo, env=m.env, stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=timeout)
    return p.returncode, (p.stdout + p.stderr).decode("utf-8", "replace")


def ls_remote(env, pattern=None):
    args = ["ls-remote", "--", URL] + ([pattern] if pattern else [])
    out = tm.git(BASE, env, *args)
    return [line.split("\t")[::-1] for line in out.splitlines() if line.strip()]


def status(m):
    return m.status()


def dump(path, obj):
    write(path, json.dumps(obj, indent=2, sort_keys=True) + "\n")
