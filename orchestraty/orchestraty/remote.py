"""Cloud agents' branches, at level 0: an agent that works elsewhere (in the cloud, or a
personal agent running coding tasks) pushes a branch, and Orchestraty compares that branch with
the live sessions here, through git alone.

Opt-in per watched repository, off by default (``orch remote on``). Its settings live in
config.json under ``remote``, keyed by the repository: the remote to fetch from (``origin``
unless named) and the branch patterns to follow (by default the prefixes agents push to:
``claude/*``, ``codex/*``, ``copilot/*``). A pattern is a refspec glob: one ``*`` at most.

The user's ``.git`` is never written. Each repository with the feature on gets a shadow: a
bare repository of Orchestraty's own, in the state folder (``shadows/<key>.git``), whose
``objects/info/alternates`` points at the user's object store, so a fetch downloads only what
the user's repository lacks. Fetches go into ``refs/orch/<remote>/<branch>`` there, with the
remote's default branch as ``refs/orch/<remote>/HEAD``, from the URL the user's repository has
for that remote. This and team sync are the only uses of the network, each only once the user has
turned it on: git runs with no terminal prompt and no askpass, ssh in batch mode, and a
timeout, so it never asks for credentials and never hangs.

The result of each fetch is kept beside the shadow (``shadows/<key>.json``), for ``orch
status``: when, whether it worked, and why not. A failure doubles the wait before the next
automatic try, up to an hour. If the user's garbage collection removes an object the shadow
relied on (an object it found in the user's store at fetch time), reading the shadow fails; the
shadow is then marked broken and fetched afresh.

The shadow can also fetch any list of refspecs (given to git on stdin), push one ref to a remote
with a lease, prune its own objects, and read one file at a fetched ref, never reading a file
larger than its reader takes. Team sync, in later versions, is built on these; for now only the
team policy reader calls them. A push, like a fetch, never prompts: it fails instead.
"""
import hashlib
import json
import os
import re
import subprocess
import time
from collections import namedtuple

from orch_engine.ingest import git_command

from orchestraty import config, gitio, sessionkinds
from orchestraty.coordinator.lock import Lock
from orchestraty.coordinator.record import repo_key

CLOUD_AGENT = sessionkinds.CLOUD
DEFAULT_REMOTE = "origin"
DEFAULT_PATTERNS = ("claude/*", "codex/*", "copilot/*")
REF_ROOT = "refs/orch"
FETCH_TIMEOUT = 120              # seconds one fetch may take
PUSH_TIMEOUT = 60                # seconds one push may take
PRUNE_TIMEOUT = 600              # seconds pruning the shadow's objects may take
PUSHED = ("new", "fast-forward", "forced", "up to date")        # PushResult kinds where the remote has our tip
MAX_BACKOFF_SECONDS = 3600
PROTOCOLS = "file:git:http:https:ssh"
_NO_HEAD = re.compile(r"couldn't find remote ref HEAD", re.I)
_NO_BRANCH = re.compile(r"couldn't find remote ref refs/heads/", re.I)
_DENIED = re.compile(r"\bHTTP 403\b|returned error: 403\b", re.I)
SOURCE = "orchestraty-source"    # the remote a fetch names: its URL is set in that git's environment only
# git's words for an object the shadow lacks. Not "Could not read from remote repository": that is
# git's line for any remote it cannot reach (an ssh failure, a missing path), and remaking the
# shadow then would throw away everything fetched, while offline.
_BROKEN = re.compile(r"could not read(?! from remote repository)|bad object|missing (?:blob|tree|commit)|"
                     r"unable to read|not a valid object|invalid object|corrupt", re.I)
_USERINFO = re.compile(r"(?<=://)[^/?#\s]+@")
_SCP_USERINFO = re.compile(r"(?<![\w@:/\\.%+-])[\w.%+-]+@(?=[A-Za-z0-9][A-Za-z0-9.-]*:)")
_HTTP_SCHEME = re.compile(r"https?://", re.I)
_HTTP_TAIL = re.compile(r"(https?://[^?#\s'\"<>]+)[?#][^\s'\"<>]*", re.I)
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class PushResult(namedtuple("PushResult", "kind detail")):
    """What a push of one ref came to: `kind` is new, fast-forward, forced, up to date (the
    remote has our tip), stale (the remote's ref was not what we expected), refused (the
    remote said no: a hidden ref, a hook), denied (an HTTP 403 for the push as a whole: some
    gateways answer so for a ref that is no branch), deleted or failed (no answer about the ref:
    the network, a credential, a timeout). `detail` is git's reason, with no user name or token."""

    @property
    def ok(self):
        return self.kind in PUSHED


_PUSH_FLAGS = {"*": "new", " ": "fast-forward", "+": "forced", "=": "up to date", "-": "deleted"}


def parse_push(returncode, stdout, stderr, dst):
    """The PushResult for the ref `dst` from what ``git push --porcelain`` printed."""
    for line in stdout.splitlines():
        flag, _, rest = line.partition("\t")
        refs, _, summary = rest.partition("\t")
        if len(flag) != 1 or refs.rpartition(":")[2] != dst:
            continue
        reason = summary[summary.rfind("(") + 1:-1] if summary.endswith(")") else ""
        if flag in _PUSH_FLAGS:
            return PushResult(_PUSH_FLAGS[flag], "" if flag != "-" else safe_url(reason))
        if flag == "!":
            return PushResult("stale" if reason == "stale info" else "refused", safe_url(reason or summary.strip("[]")))
    if returncode == 0:
        return PushResult("failed", "git said nothing about " + dst)
    return PushResult("denied" if _DENIED.search(stderr) else "failed",
                      _clean_error(stderr) if stderr.strip() else f"git exited with {returncode}")


class RemoteError(Exception):
    """A fetch, or a setting, that cannot be done; the message says why."""


class NoBranch(RemoteError):
    """A fetch named a branch the remote does not have, so git fetched nothing."""


class TooLarge(Exception):
    """A file in the shadow is larger than its reader takes, so it was not read."""

    def __init__(self, size):
        super().__init__(f"the file is {size} bytes")
        self.size = size


class ShadowBroken(Exception):
    """The shadow lacks an object it relied on: it must be fetched afresh."""


# ------------------------------------------------------------------------------- settings
def settings(cfg, common_dir):
    """{"on", "remote", "patterns"} for one repository, with the defaults."""
    table = cfg.get("remote") if isinstance(cfg.get("remote"), dict) else {}
    entry = table.get(repo_key(common_dir))
    entry = entry if isinstance(entry, dict) else {}
    name = entry.get("remote")
    patterns = entry.get("patterns")
    if not (isinstance(patterns, list) and all(isinstance(p, str) and p for p in patterns)):
        patterns = list(DEFAULT_PATTERNS)
    return {"on": entry.get("on") is True, "remote": name if isinstance(name, str) and name else DEFAULT_REMOTE,
            "patterns": patterns}


def save_settings(state, common_dir, **changes):
    """Change one repository's settings in config.json; returns them."""
    cfg = config.load(state)
    entry = settings(cfg, common_dir)
    entry.update(changes)
    table = dict(cfg["remote"])
    table[repo_key(common_dir)] = entry
    cfg["remote"] = table
    config.save(state, cfg)
    return entry


def valid_pattern(pattern):
    """Whether `pattern` can follow branches: a refspec glob under refs/heads/ (one '*' at most)."""
    if not pattern or pattern.startswith("-") or pattern.count("*") > 1:
        return False
    argv, env = git_command(["check-ref-format", "--refspec-pattern", "refs/heads/" + pattern])
    try:
        proc = subprocess.run(argv, env=env, capture_output=True, stdin=subprocess.DEVNULL, timeout=30,
                              creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def matches(branch, patterns):
    """Whether a branch name matches one of the patterns (a '*' spans '/', as in a refspec)."""
    for p in patterns:
        head, star, tail = p.partition("*")
        if (branch == p) if not star else (branch.startswith(head) and branch.endswith(tail)
                                           and len(branch) >= len(head) + len(tail)):
            return True
    return False


def broken_error(text):
    """Whether git's message says an object is missing (the shadow must be fetched afresh)."""
    return bool(text) and bool(_BROKEN.search(text))


def safe_url(url):
    """Remove URL user information and HTTP query strings and fragments from text."""
    return _SCP_USERINFO.sub("", _HTTP_TAIL.sub(r"\1", _USERINFO.sub("", url)))


def _http_without_credentials(url):
    """An HTTP or HTTPS URL without user information, query or fragment: what the anonymous-read
    probe asks. Fetches and pushes use the URL as configured."""
    scheme = _HTTP_SCHEME.match(url)
    if scheme is None:
        return url
    rest = re.split(r"[?#]", url[scheme.end():], maxsplit=1)[0]
    authority, slash, path = rest.partition("/")
    return scheme[0] + authority.rsplit("@", 1)[-1] + slash + path


# What git adds to every failure to reach a remote, after the line that says what went wrong.
_GENERIC = ("could not read from remote repository", "please make sure you have the correct access rights",
            "and the repository exists", "the remote end hung up unexpectedly")


def _clean_error(text):
    """The line of git's message that says what went wrong: the first that is not a warning, a
    hint or one of the lines git adds to every failure to reach a remote (its last line, "and the
    repository exists.", says nothing); else the first line."""
    lines = [line.strip() for line in safe_url(text or "").splitlines() if line.strip()]
    told = [line for line in lines if not line.lower().startswith(("warning:", "hint:"))
            and not any(generic in line.lower() for generic in _GENERIC)]
    return ((told or lines or ["git failed"])[0])[:300]


# ------------------------------------------------------------------------------- the remote
def remote_url(common_dir, name):
    """The URL the user's repository fetches `name` from (its insteadOf rules applied), as an
    absolute path for a local remote. Raises RemoteError when there is no such remote."""
    try:
        urls = gitio.run(["config", "--get-all", f"remote.{name}.url"], common_dir).splitlines()
    except gitio.GitError:
        urls = []
    if not urls or not urls[0].strip():
        raise RemoteError(f"the repository has no remote named {name}")
    try:
        url = gitio.run(["ls-remote", "--get-url", name], common_dir).strip() or urls[0].strip()
    except gitio.GitError:
        url = urls[0].strip()
    return _absolute(url, common_dir, name)


def push_url(common_dir, name):
    """The URL the user's own ``git push`` sends `name` to: its pushurl if it has one, with the
    pushInsteadOf and insteadOf rules applied, as an absolute path for a local remote. Raises
    RemoteError when there is no such remote."""
    try:
        urls = gitio.run(["config", "--get-all", f"remote.{name}.url"], common_dir).splitlines()
    except gitio.GitError:
        urls = []
    if not urls or not urls[0].strip():
        raise RemoteError(f"the repository has no remote named {name}")
    try:
        url = gitio.run(["remote", "get-url", "--push", name], common_dir).splitlines()[0].strip()
    except (gitio.GitError, IndexError):
        url = urls[0].strip()
    return _absolute(url, common_dir, name)


def _absolute(url, common_dir, name):
    """A remote's URL as git uses it, a relative local path made absolute from the main worktree.
    Credentials in an http(s) URL stay: git needs them to reach the remote. What is shown or kept
    goes through safe_url."""
    if url.startswith("-"):
        raise RemoteError(f"the URL of {name} starts with '-'")
    first = url.replace("\\", "/").split("/", 1)[0]
    local = not _SCHEME.match(url) and (_DRIVE.match(url) or ":" not in first)
    if local and not os.path.isabs(url):
        top = os.path.dirname(common_dir) if os.path.basename(common_dir) == ".git" else common_dir
        url = os.path.normpath(os.path.join(top, url))
    return url


def with_url(env, url, name=SOURCE):
    """`env` with remote.<name>.url set to `url` through git's environment config, after the
    GIT_CONFIG_COUNT entries it may already hold. The URL, and a token in it, then stays off the
    command line, which other programs on this computer can read."""
    env = dict(env)
    try:
        count = max(0, int(env.get("GIT_CONFIG_COUNT", "0")))
    except ValueError:
        count = 0
    env[f"GIT_CONFIG_KEY_{count}"] = f"remote.{name}.url"
    env[f"GIT_CONFIG_VALUE_{count}"] = url
    env["GIT_CONFIG_COUNT"] = str(count + 1)
    return env


def fetch_env(environ=None, ssh_configured=False):
    """The environment a fetch runs in: git never prompts, no askpass program runs, ssh runs
    in batch mode (unless the user set their own ssh command), only the usual transports are
    allowed, and git speaks English, since what it says is read (_failed, parse_push)."""
    env = dict(os.environ if environ is None else environ)
    for name in gitio.INHERITED:
        env.pop(name, None)
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="", SSH_ASKPASS="", SSH_ASKPASS_REQUIRE="never",
               GCM_INTERACTIVE="never", GIT_ALLOW_PROTOCOL=PROTOCOLS, GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
    if not (ssh_configured or env.get("GIT_SSH_COMMAND") or env.get("GIT_SSH")):
        env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes -o ConnectTimeout=20"
    return env


# ------------------------------------------------------------------------------- the shadow
class Shadow:
    """The shadow repository of one watched repository, and the files beside it."""

    def __init__(self, state, common_dir):
        self.common_dir = os.path.normpath(common_dir)
        key = hashlib.sha1(repo_key(common_dir).encode("utf-8", "surrogateescape")).hexdigest()[:16]
        self.folder = os.path.join(state.root, "shadows")
        self.path = os.path.join(self.folder, key + ".git")
        self.status_path = os.path.join(self.folder, key + ".json")
        self.lock_path = os.path.join(self.folder, key + ".lock")
        self.broken_path = os.path.join(self.folder, key + ".broken")
        self.team_path = os.path.join(self.folder, key + ".team.json")        # team sync's own, made only by it

    def exists(self):
        return os.path.isfile(os.path.join(self.path, "HEAD"))

    def create(self):
        """A new, empty shadow: a bare repository that reads the user's objects through
        objects/info/alternates. Our own settings keep it quiet (no reflogs, no automatic gc)."""
        os.makedirs(self.folder, exist_ok=True)
        if os.path.exists(self.path):
            gitio.remove_tree(self.path)
        gitio.run(["init", "--bare", "--quiet", "--template=", self.path], self.folder)
        alternates = os.path.join(self.path, "objects", "info", "alternates")
        os.makedirs(os.path.dirname(alternates), exist_ok=True)
        with open(alternates, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(os.path.join(self.common_dir, "objects").replace("\\", "/") + "\n")
        for key, value in (("core.logAllRefUpdates", "false"), ("gc.auto", "0"), ("maintenance.auto", "false"),
                           ("fetch.writeCommitGraph", "false")):
            gitio.run(["config", key, value], self.path)

    def mark_broken(self, now=None):
        """The shadow lacks an object it relied on: the next fetch makes it afresh, and is due now."""
        with open(self.broken_path, "w", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + "\n")
        kept = self.status()
        if kept:
            kept["next"] = time.time() if now is None else now
            self._write_status(kept)

    def broken(self):
        return os.path.exists(self.broken_path)

    def fetch(self, url, remote, patterns, ssh_configured=False, timeout=FETCH_TIMEOUT):
        """Fetch the matching branches and the default branch into refs/orch/<remote>/ (made
        afresh first when missing or broken, and once more when git finds an object missing
        on the way); prunes the branches the remote no longer has. Raises RemoteError with
        git's reason."""
        try:
            self._fetch(url, remote, patterns, ssh_configured, timeout)
        except ShadowBroken:
            self.mark_broken()
            self._fetch(url, remote, patterns, ssh_configured, timeout)

    def ensure(self):
        """The shadow, ready to fetch into: made afresh when it is missing or marked broken."""
        if not self.exists() or self.broken():
            self.create()
            try:
                os.remove(self.broken_path)
            except FileNotFoundError:
                pass
    def _options(self):
        """git's options for a command that talks to a remote: no hooks, no askpass program, no
        credential prompt, and a transfer that stalls is given up."""
        return ["-c", "log.showSignature=false", "-c", "core.fsmonitor=false", "-c", "core.longpaths=true",
                "-c", "core.hooksPath=" + os.path.join(self.path, "no-hooks"), "-c", "core.askPass=",
                "-c", "credential.interactive=never", "-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=30"]

    def _network(self, args, env, timeout, remote, data=None):
        """A git command that reaches the remote, from the shadow: no prompt, no hooks, a timeout.
        The remote is SOURCE, its URL set in `env` (with_url), so a token in it is on no command line."""
        extra = {"stdin": subprocess.DEVNULL} if data is None else {"input": data.encode("utf-8")}
        try:
            return subprocess.run(["git"] + self._options() + args, cwd=self.path, env=env, capture_output=True,
                                  timeout=timeout, creationflags=_NO_WINDOW, **extra)
        except subprocess.TimeoutExpired:
            raise RemoteError(f"no answer from {remote} within {timeout} seconds") from None
        except OSError as exc:
            raise RemoteError(f"git could not start: {type(exc).__name__}") from None

    def _failed(self, proc):
        """Raise for a fetch git ended with an error: ShadowBroken when an object is missing here."""
        err = proc.stderr.decode("utf-8", "replace")
        if broken_error(err) and not self.broken():
            raise ShadowBroken(_clean_error(err))
        raise (NoBranch if _NO_BRANCH.search(err) else RemoteError)(_clean_error(err))

    def _fetch(self, url, remote, patterns, ssh_configured, timeout):
        self.ensure()
        branches = [f"+refs/heads/{p}:{REF_ROOT}/{remote}/{p}" for p in patterns]
        env = with_url(fetch_env(ssh_configured=ssh_configured), url)
        proc = self._network(["fetch", "--no-tags", "--prune", "--no-recurse-submodules", "--quiet", SOURCE,
                              f"+HEAD:{REF_ROOT}/{remote}/HEAD"] + branches, env, timeout, remote)
        if proc.returncode != 0 and _NO_HEAD.search(proc.stderr.decode("utf-8", "replace")):
            # The remote's HEAD names a branch it does not have (a bare repository made with another
            # default): its main, else master, else its only branch stands for the default branch.
            listed = self._network(["ls-remote", "--heads", SOURCE], env, timeout, remote)
            heads = [line.partition("\trefs/heads/")[2] for line in listed.stdout.decode("utf-8", "replace").splitlines()]
            heads = [h for h in heads if h]
            default = next((h for h in ("main", "master") if h in heads), heads[0] if len(heads) == 1 else "")
            if listed.returncode != 0 or not default:
                raise RemoteError(f"{remote}'s HEAD names a branch it does not have; set it to its default branch "
                                  "there (git symbolic-ref HEAD refs/heads/<branch> in that repository)")
            proc = self._network(["fetch", "--no-tags", "--prune", "--no-recurse-submodules", "--quiet", SOURCE,
                                  f"+refs/heads/{default}:{REF_ROOT}/{remote}/HEAD"] + branches, env, timeout, remote)
        if proc.returncode != 0:
            self._failed(proc)

    def fetch_refspecs(self, url, refspecs, timeout=FETCH_TIMEOUT, ssh_configured=False):
        """Fetch `refspecs` from `url` in one connection, with the cloud fetch's options, the
        refspecs given on stdin (so a long list never meets a command line's limit). A refspec
        with a glob that matches nothing fetches nothing; one that names a missing ref exactly
        fails the whole fetch (NoBranch, for a branch). Pruning touches only these refspecs'
        destinations. Raises RemoteError with git's reason, or ShadowBroken."""
        self.ensure()
        env = with_url(fetch_env(ssh_configured=ssh_configured), url)
        proc = self._network(["fetch", "--stdin", "--no-tags", "--prune", "--no-recurse-submodules", "--quiet",
                              SOURCE], env, timeout, safe_url(url), data="".join(r + "\n" for r in refspecs))
        if proc.returncode != 0:
            self._failed(proc)

    def heads(self, url, timeout=FETCH_TIMEOUT, ssh_configured=False):
        """The names of the branches `url` has now. Raises RemoteError with git's reason, or
        ShadowBroken."""
        self.ensure()
        env = with_url(fetch_env(ssh_configured=ssh_configured), url)
        proc = self._network(["ls-remote", "--heads", SOURCE], env, timeout, safe_url(url))
        if proc.returncode != 0:
            self._failed(proc)
        lines = proc.stdout.decode("utf-8", "replace").splitlines()
        return {line.partition("\trefs/heads/")[2] for line in lines} - {""}

    def push(self, url, src, dst, expected, timeout=PUSH_TIMEOUT, ssh_configured=False):
        """Push `src` (a commit or a ref of the shadow) to the ref `dst` on `url`, only if the
        remote's `dst` is still `expected` ("" for not there yet): a forced update with a
        lease. It never prompts and runs no hook, follows no tag and pushes no submodule, whatever
        the user's git config says. Returns a PushResult."""
        args = ["-c", "push.gpgSign=false", "-c", "push.useForceIfIncludes=false", "-c", "push.negotiate=false",
                "push", "--porcelain", "--no-verify", "--no-follow-tags", "--no-recurse-submodules",
                f"--force-with-lease={dst}:{expected}", SOURCE, f"{src}:{dst}"]
        try:
            proc = self._network(args, with_url(fetch_env(ssh_configured=ssh_configured), url), timeout, "the remote")
        except RemoteError as exc:
            return PushResult("failed", str(exc))
        return parse_push(proc.returncode, proc.stdout.decode("utf-8", "replace"),
                          proc.stderr.decode("utf-8", "replace"), dst)

    def size(self):
        """How many KiB the shadow's own objects take."""
        rc, out = self._git(["count-objects", "-v"])
        counts = dict(line.split(": ", 1) for line in out.splitlines() if ": " in line) if rc == 0 else {}
        return sum(int(counts.get(name, 0)) for name in ("size", "size-pack"))

    def prune(self, older="now", timeout=PRUNE_TIMEOUT):
        """Drop the shadow's own objects that no ref of it reaches any more (an older record, a
        branch no longer followed), when they were last written before `older` (a date as git reads
        one). Only the shadow's object store is touched: what it reads from the user's repository
        through objects/info/alternates is never copied, moved or removed. Raises gitio.GitError,
        or ShadowBroken."""
        for args in (["repack", "-A", "-d", "-l", "-q", f"--unpack-unreachable={older}"],
                     ["prune", f"--expire={older}"]):
            rc, _ = self._git(args, timeout)
            if rc != 0:
                raise gitio.GitError(f"git {args[0]} failed in the shadow")

    # reading: local git only
    def _git(self, args, timeout=None, raw=False, env=None, data=None):
        """(returncode, stdout) of a git command in the shadow that needs no network; stdout is
        bytes when `raw`. `env` adds to git's environment and `data` is its input. Raises
        ShadowBroken when git says an object is missing."""
        argv, full = git_command(args, self.path)
        full.update(GIT_OPTIONAL_LOCKS="0", LC_ALL="C")      # broken_error reads git's English
        full.update(env or {})
        stdin = {"input": data} if data is not None else {"stdin": subprocess.DEVNULL}
        try:
            proc = subprocess.run(argv, cwd=self.path, env=full, capture_output=True, timeout=timeout or gitio.TIMEOUT,
                                  creationflags=_NO_WINDOW, **stdin)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise gitio.GitError(f"git {args[0]}: {type(exc).__name__}") from None
        err = proc.stderr.decode("utf-8", "replace")
        if proc.returncode != 0 and broken_error(err):
            raise ShadowBroken(_clean_error(err))
        return proc.returncode, proc.stdout if raw else proc.stdout.decode("utf-8", "replace")

    def git(self, args, raw=False, env=None, data=None):
        """(returncode, stdout) of a local git command in the shadow, for team sync's reads and
        record commits."""
        return self._git(args, raw=raw, env=env, data=data)

    def read_file(self, ref, path, max_bytes, with_id=False):
        """The bytes of the file `path` (a plain file, not a link or a folder) at `ref` in the
        shadow, or None when the shadow, the ref or such a file is not there; with `with_id`,
        (blob id, bytes). Raises TooLarge, without reading the file, when it is larger than
        `max_bytes`."""
        if not self.exists():
            return None
        rc, tip = self._git(["rev-parse", "--verify", "--quiet", ref + "^{commit}"])
        if rc != 0:
            return None
        rc, out = self._git(["ls-tree", "-l", "-z", tip.strip(), "--", path])
        if rc != 0:
            raise gitio.GitError("ls-tree failed in the shadow")
        for entry in out.split("\0"):
            meta, tab, name = entry.partition("\t")
            fields = meta.split()
            if tab and name == path and len(fields) == 4 and fields[0] in ("100644", "100755") and fields[1] == "blob":
                if int(fields[3]) > max_bytes:
                    raise TooLarge(int(fields[3]))
                rc, data = self._git(["cat-file", "blob", fields[2]], raw=True)
                if rc != 0:
                    raise gitio.GitError("cat-file failed in the shadow")
                return (fields[2], data) if with_id else data
        return None

    def refs(self, remote):
        """({branch: tip}, the default branch's tip or "") as last fetched."""
        if not self.exists():
            return {}, ""
        rc, out = self._git(["for-each-ref", "--format=%(objectname) %(refname)", f"{REF_ROOT}/{remote}/"])
        if rc != 0:
            raise gitio.GitError("for-each-ref failed in the shadow")
        prefix, branches, default = f"{REF_ROOT}/{remote}/", {}, ""
        for line in out.splitlines():
            sha, _, ref = line.partition(" ")
            if ref.startswith(prefix):
                name = ref[len(prefix):]
                if name == "HEAD":
                    default = sha
                else:
                    branches[name] = sha
        return branches, default

    def branch(self, tip, default):
        """{"base", "merged", "time"} for a branch tip: its merge base with the default
        branch, whether the default branch contains it, and its commit's time (seconds)."""
        rc, _ = self._git(["merge-base", "--is-ancestor", tip, default])
        if rc not in (0, 1):
            raise gitio.GitError("merge-base --is-ancestor failed in the shadow")
        rc_base, base = self._git(["merge-base", tip, default])
        rc_time, when = self._git(["show", "-s", "--format=%ct", tip])
        if rc_base != 0 or rc_time != 0:
            raise gitio.GitError("the branch's merge base or time cannot be read in the shadow")
        return {"base": base.strip(), "merged": rc == 0, "time": int(when.strip() or 0)}

    # the fetch status
    def status(self):
        try:
            with open(self.status_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def record(self, ok, error, now, interval_seconds, remote, url, branches=0):
        """Keep the result of one fetch; a failure doubles the wait before the next try."""
        old = self.status()
        failures = 0 if ok else int(old.get("failures") or 0) + 1
        wait = interval_seconds if ok else min(interval_seconds * 2 ** failures, MAX_BACKOFF_SECONDS)
        data = {"remote": remote, "url": safe_url(url), "at": now, "ok": ok, "error": "" if ok else safe_url(error),
                "failures": failures, "next": now + wait, "last_ok": now if ok else old.get("last_ok"),
                "branches": branches if ok else old.get("branches", 0)}
        self._write_status(data)
        return data

    def _write_status(self, data):
        os.makedirs(self.folder, exist_ok=True)
        tmp = self.status_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, self.status_path)

    def due(self, now):
        """Whether the next automatic fetch is due (never fetched, or its wait is over)."""
        nxt = self.status().get("next")
        return not isinstance(nxt, (int, float)) or now >= nxt


def fetch_now(state, common_dir, chosen, interval_seconds, now=None, wait=0.0):
    """Fetch one repository's cloud branches now (holding the shadow's lock, waiting up to
    `wait` seconds for it) and keep the result. Returns the result kept, or None when another
    fetch holds the lock."""
    shadow = Shadow(state, common_dir)
    os.makedirs(shadow.folder, exist_ok=True)
    lock = Lock(shadow.lock_path)
    deadline = time.monotonic() + wait
    while not lock.acquire():
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.2)
    try:
        url = ""
        try:
            url = remote_url(common_dir, chosen["remote"])
            ssh = _ssh_configured(common_dir)
            shadow.fetch(url, chosen["remote"], chosen["patterns"], ssh_configured=ssh)
            branches, _ = shadow.refs(chosen["remote"])
            n = sum(1 for b in branches if matches(b, chosen["patterns"]))
        except (RemoteError, gitio.GitError, gitio.UntrustedRepositoryError, ShadowBroken, OSError) as exc:
            return shadow.record(False, _clean_error(str(exc)), time.time() if now is None else now,
                                 interval_seconds, chosen["remote"], url)
        return shadow.record(True, "", time.time() if now is None else now, interval_seconds, chosen["remote"],
                             url, branches=n)
    finally:
        lock.release()


def _ssh_configured(common_dir):
    try:
        return bool(gitio.run(["config", "--get", "core.sshCommand"], common_dir).strip())
    except gitio.GitError:
        return False
