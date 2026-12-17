"""Whether anyone can read a repository without signing in: the anonymous-read probe.

An offline tool cannot know whether a repository is public. So the team policy must say
(``visibility``), and this probe looks for a contradiction: it asks the remote for its branch list
over https with no credentials at all. It runs only from ``orch team on`` and, once a week, from
the team fetch; never from a hook or from doctor, which show the last answer kept in
``shadows/<key>.team.json``.

* SSH URLs are mapped to the host's HTTPS repository URL. HTTP and HTTPS URLs keep their
  repository path and drop any user information, query or fragment. Local paths are skipped.
* git runs in an empty folder, with no user or system git config and no credential prompts.
  It uses only http and https, gives up a stalled transfer, and has 30 seconds.
* The answer is True when the branch list comes back, False when the remote asks for credentials
  or says there is no such repository, and None for anything else (no network, no answer, an
  unknown host, a URL not asked). None changes nothing.
* A proxy set in the environment can sign in for whoever asks through it (the git gateway of an
  agent's container does), so a branch list that came through one proves nothing: the same is
  asked again past the proxy, and that answer counts. When nothing answers there, it is None, and
  orch team on and doctor say so.
"""
import os
import re
import subprocess
import tempfile

from orchestraty import remote
from orchestraty.team import teamfile

TIMEOUT = 30
DIRECT_TIMEOUT = 10                 # past a proxy: where only the proxy reaches the host, nothing ever answers
PROXIES = ("http_proxy", "https_proxy", "all_proxy")             # curl's variables, in either case
WEEK = 7 * 24 * 3600
UNSURE = ("whether anyone can read this repository without signing in is not known: git goes through a proxy here, "
          "which may sign in for you; if anyone can, the policy must say visibility: public")
_HTTP = re.compile(r"(https?)://([^/\s]+)(/\S*)?", re.I)
_SSH = re.compile(r"(?:ssh|git\+ssh|ssh\+git)://([^/\s]+)(/\S+)", re.I)
_SCP = re.compile(r"(?:[^@/\s:]+@)?([A-Za-z0-9][A-Za-z0-9.-]*):(?!//)([^\s]+)")
_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]*(?::[0-9]{1,5})?")
_AZURE_SSH = {"ssh.dev.azure.com", "vs-ssh.visualstudio.com"}
_REFUSED = re.compile(r"unable to get password|Authentication failed|could not read Username|terminal prompts disabled|"
                      r"Repository not found|\b40[134]\b")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def https_form(url):
    """The URL the probe asks for `url`, without user name or token, or None when it is not asked."""
    url = (url or "").strip()
    m = _HTTP.fullmatch(remote._http_without_credentials(url))
    if m:
        return m[0] if _HOST.fullmatch(m[2]) else None
    m = _SSH.fullmatch(url)
    if m:
        host = m.group(1).rsplit("@", 1)[-1].split(":", 1)[0]          # an ssh port is no https port
        return _https(host, m.group(2))
    if "://" in url or url.startswith(("/", ".", "~")) or remote._DRIVE.match(url):
        return None
    m = _SCP.fullmatch(url)
    return _https(m.group(1), m.group(2)) if m else None


def _https(host, path):
    if not _HOST.fullmatch(host):
        return None
    path = re.split(r"[?#]", path, maxsplit=1)[0].lstrip("/")
    if host.lower() in _AZURE_SSH:
        version, *parts = path.split("/")
        if version != "v3" or len(parts) != 3 or any(part in ("", ".", "..") for part in parts):
            return None
        org, project, repo = parts
        return f"https://dev.azure.com/{org}/{project}/_git/{repo}"
    if host.lower() == "altssh.gitlab.com":
        host = "gitlab.com"
    path = "/" + path
    return f"https://{host}{path if path.endswith('.git') else path + '.git'}"


def anonymous_read(url, timeout=TIMEOUT):
    """True when anyone can list the repository's branches without credentials, False when the
    remote refuses, None when it cannot tell (or `url` is not asked)."""
    target = https_form(url)
    if target is None:
        return None
    answer = _ask(target, timeout)
    if answer is True and _proxied():
        answer = _ask(target, min(timeout, DIRECT_TIMEOUT), direct=True)
    return answer


def _proxied():
    return any(value and key.lower() in PROXIES for key, value in os.environ.items())


def _ask(target, timeout, direct=False):
    """One request for the branch list, past any proxy when `direct`."""
    argv = ["git", "-c", "credential.helper=", "-c", "core.askPass=", "-c", "credential.interactive=never",
            "-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=20", "ls-remote", "--heads", target]
    env = {key: value for key, value in remote.fetch_env().items()
           if not key.startswith("GIT_CONFIG") and not (direct and key.lower() in PROXIES)}
    env.update(GIT_ALLOW_PROTOCOL="http:https", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    try:
        with tempfile.TemporaryDirectory() as folder:
            env.update(GIT_CEILING_DIRECTORIES=folder, HOME=folder, USERPROFILE=folder, CURL_HOME=folder,
                       NETRC=os.path.join(folder, ".netrc"))
            proc = subprocess.run(argv, cwd=folder, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                  timeout=timeout, creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode == 0:
        return True
    return False if _REFUSED.search(proc.stderr.decode("utf-8", "replace")) else None


def check(shadow, url, now, timeout=TIMEOUT):
    """Ask now, and keep the answer and its time beside the shadow. Returns the answer."""
    answer = anonymous_read(url, timeout)
    kept = {"anonymous_read": answer, "checked": int(now)}
    if answer is None and _proxied():
        kept["proxy"] = True
    teamfile.update(shadow, probe=kept)
    return answer


def unsure(shadow):
    """Whether the last probe kept has no answer, asked where git goes through a proxy."""
    kept = teamfile.read(shadow).get("probe")
    return isinstance(kept, dict) and kept.get("anonymous_read") is None and kept.get("proxy") is True


def last(shadow):
    """(answer, when) of the last probe kept, (None, 0) before any."""
    kept = teamfile.read(shadow).get("probe")
    if not isinstance(kept, dict):
        return None, 0
    answer, when = kept.get("anonymous_read"), kept.get("checked")
    answer = answer if answer in (True, False) else None
    return answer, when if isinstance(when, int) and not isinstance(when, bool) else 0


def due(shadow, now):
    """Whether the weekly probe is due."""
    _, when = last(shadow)
    return not when or now - when >= WEEK
