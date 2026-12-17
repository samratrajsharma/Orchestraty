"""What the anonymous-read probe answers from this cloud container (its git proxy adds credentials):
for the private test repository (ORCH_E2E_REMOTE), its scp form, a public repository and a missing one."""
import time

from gh_common import URL
from orchestraty.team import probe

host_path = URL.split("://", 1)[1]
owner = host_path.split("/")[1]
for url in (URL,                                                              # private
            "git@github.com:" + host_path.split("/", 1)[1],                   # the same, scp form
            "https://github.com/samratrajsharma/Orchestraty.git",             # public
            f"https://github.com/{owner}/does-not-exist-e2e-1217.git"):       # missing
    t = time.monotonic()
    print(f"{url:70} -> {probe.anonymous_read(url)!r}  ({time.monotonic() - t:.1f} s)")
