"""Why alice's record push failed on GitHub: the record push from the shadow, as Orchestraty runs
it, with the global git config of the machine (push.negotiate=true here), and the same push with
push.negotiate=false, and a plain push of the same commit from the clone. Each goes to a test ref
under refs/<TAG>/, deleted at the end."""
import glob
import os
import subprocess

from gh_common import TAG, URL, machine, say
from orchestraty import remote

alice = machine("alice", "alice")
shadow = glob.glob(str(alice.state / "shadows" / "*.git"))[0]
commit = subprocess.run(["git", "-C", shadow, "rev-parse", "refs/orch-out/origin/record"], capture_output=True,
                        text=True, env=alice.env).stdout.strip()
say("record commit in the shadow:", commit, "| global config:", alice.env.get("GIT_CONFIG_GLOBAL"))
opts = ["-c", "log.showSignature=false", "-c", "core.fsmonitor=false", "-c", "core.longpaths=true",
        "-c", "core.hooksPath=" + os.path.join(shadow, "no-hooks"), "-c", "core.askPass=",
        "-c", "credential.interactive=never", "-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=30"]


def push(label, cwd, extra, dst, source=remote.SOURCE, env=None):
    env = env or remote.with_url(remote.fetch_env(alice.env), URL)
    argv = (["git"] + opts + extra + ["-c", "push.gpgSign=false", "-c", "push.useForceIfIncludes=false", "push",
            "--porcelain", "--no-verify", "--no-follow-tags", "--no-recurse-submodules",
            f"--force-with-lease={dst}:", source, f"{commit}:{dst}"])
    p = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
    say(f"[{label}] rc={p.returncode}\n  stdout: {p.stdout.strip()!r}\n  stderr: {p.stderr.strip()!r}")
    print("  parsed:", remote.parse_push(p.returncode, p.stdout, p.stderr, dst))
    return p.returncode


made = []
for label, extra in (("shadow, as Orchestraty pushes (global push.negotiate=true)", []),
                     ("shadow, -c push.negotiate=false", ["-c", "push.negotiate=false"])):
    dst = f"refs/{TAG}/negotiate-{len(made)}"
    push(label, shadow, extra, dst)
    made.append(dst)
dst = f"refs/{TAG}/negotiate-clone"
push("alice's clone, plain push to origin (global push.negotiate=true)", alice.repo, [], dst, source="origin",
     env=alice.env)
made.append(dst)
there = subprocess.run(["git", "ls-remote", URL, f"refs/{TAG}/*"], capture_output=True, text=True,
                       env=alice.env).stdout
say("test refs on GitHub:\n" + there)
for dst in made:
    subprocess.run(["git", "push", "-q", "origin", f":{dst}"], cwd=alice.repo, env=alice.env, capture_output=True)
say("after deleting them:", repr(subprocess.run(["git", "ls-remote", URL, f"refs/{TAG}/*"], capture_output=True,
                                              text=True, env=alice.env).stdout))
