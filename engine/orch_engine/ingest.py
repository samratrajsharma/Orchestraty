from __future__ import annotations
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.parse
from .models import RepoMeta

SKIP_DIRS = {".git", ".cache", ".orch_cache", "__pycache__", "node_modules", ".venv",
             "venv", "env", "ENV", "build", "dist", ".mypy_cache", ".pytest_cache",
             ".ruff_cache", "site-packages", ".ipynb_checkpoints", ".idea", ".vscode"}
CODE_EXTS = {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx",
             # tree-sitter languages (parsed when tree-sitter is installed, else indexed as text)
             ".go", ".java", ".rs", ".cs", ".rb", ".php", ".c", ".h", ".cc", ".cpp",
             ".cxx", ".hpp", ".hh", ".kt", ".kts", ".swift", ".scala"}
DOC_EXTS = {".md"}
CONFIG_EXTS = {".yaml", ".yml", ".toml", ".ini", ".cfg"}

CLONE_TIMEOUT = 900          # 15 min hard ceiling on a single clone attempt
FETCH_TIMEOUT = 240          # refreshing an existing clone is best-effort

# github.com/owner/repo  (+ optional scheme, www, .git, /tree/<branch>, /blob/<path>, ?query, #frag)
_URL_RE = re.compile(
    r"^(?:https?://)?(?P<auth>[^/@\s]+@)?(?:www\.)?"
    r"(?P<host>github\.com|gitlab\.com|bitbucket\.org)/"
    r"(?P<owner>[^/\s]+)/(?P<repo>[^/\s#?]+?)(?:\.git)?(?:[/#?].*)?$",
    re.IGNORECASE,
)

# an embedded token is kept for cloning but ignored when comparing two urls
_AUTH_RE = re.compile(r"^(https?://)[^/@\s]+@", re.IGNORECASE)


def is_git_source(src):
    """True for anything we should clone rather than read off disk."""
    s = (src or "").strip()
    return (s.startswith(("http://", "https://", "git@"))
            or s.endswith(".git")
            or bool(_URL_RE.match(s)))


# git transports we permit. Everything else - notably ext:: (runs an arbitrary shell
# command as the "transport") and file:// (local-repo read / SSRF) - is rejected. This
# is the RCE gate: is_git_source() lets "ext::sh -c ... .git" through because it ends in
# .git, so the real defence has to happen here, right before we hand a string to git.
_ALLOWED_GIT_SCHEMES = {"http", "https", "ssh", "git"}


def validate_git_url(url):
    """Return url if safe to clone; raise ValueError otherwise. Rejects argument
    injection (leading '-') and dangerous transports (ext::, file://, fd::, ...);
    allows http(s)/ssh/git and scp-style git@host:path."""
    u = (url or "").strip()
    if not u:
        raise ValueError("a repository URL is required")
    if u.startswith("-"):
        raise ValueError("invalid repository URL (starts with '-')")
    parsed = urllib.parse.urlparse(u)
    if parsed.scheme:
        if parsed.scheme.lower() not in _ALLOWED_GIT_SCHEMES:
            raise ValueError(
                "unsupported git transport %r - only https, ssh and git are allowed "
                "(ext:: and file:// are blocked for security)" % parsed.scheme)
    elif "@" in u and ":" in u.split("@", 1)[1]:
        pass                              # scp-like ssh syntax: git@host:org/repo.git
    else:
        raise ValueError("repository URL must use https, ssh, or git")
    return u


def normalize_git_url(url):
    """Canonicalise a pasted repo URL.

    Users paste all of these and every one of them used to be passed straight to
    `git clone`, where most of them fail:
        github.com/owner/repo                     (no scheme)
        https://github.com/owner/repo/            (trailing slash)
        https://github.com/owner/repo/tree/main   (copied from the branch view)
        https://github.com/owner/repo/blob/main/x.py
    All of the above normalise to https://github.com/owner/repo.git
    """
    u = (url or "").strip().rstrip("/")
    if u.startswith("git@"):
        return u
    m = _URL_RE.match(u)
    if m:
        return "https://%s%s/%s/%s.git" % (m.group("auth") or "", m.group("host").lower(),
                                           m.group("owner"), m.group("repo"))
    if u.startswith(("http://", "https://")) and not u.endswith(".git"):
        return u + ".git"
    return u


def name_from_url(url):
    m = _URL_RE.match((url or "").strip().rstrip("/"))
    if m:
        return m.group("repo")
    n = normalize_git_url(url).rstrip("/").split("/")[-1]
    n = n[:-4] if n.endswith(".git") else n
    return n or "repo"


def _assert_contained(path, root):
    """Raise unless `path` resolves inside `root`. The last line of defence against
    path traversal: anything about to be _rm()'d or cloned into must be provably inside
    the cache directory."""
    rp, rr = os.path.realpath(path), os.path.realpath(root)
    if rp != rr and os.path.commonpath([rp, rr]) != rr:
        raise RuntimeError("refusing a path outside the cache: %r" % (path,))


def _rm(path):
    """Delete a tree even when git has left read-only objects in it.

    On Windows `.git/objects/**` is read-only, so a plain shutil.rmtree raises
    PermissionError and leaves a half-clone on disk. That leftover is what made
    the next connect silently reuse a broken folder.
    """
    if not os.path.exists(path):
        return
    rp = os.path.realpath(path)
    # never delete a filesystem root or the user's home, whatever a caller passes
    if rp == os.path.dirname(rp) or rp == os.path.realpath(os.path.expanduser("~")):
        raise RuntimeError("refusing to delete a root/home path: %r" % (path,))
    def _fix(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception:
            pass
    try:
        shutil.rmtree(path, onexc=_fix)          # py >= 3.12
    except TypeError:
        shutil.rmtree(path, onerror=_fix)        # py < 3.12
    except Exception:
        pass


# Variables an outer git sets for the hooks it runs (or a caller sets by hand). Inherited, they
# point every command at that repository and index whatever folder it runs in.
INHERITED_GIT_VARIABLES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                           "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_PREFIX")


def _git_env():
    env = dict(os.environ)
    for name in INHERITED_GIT_VARIABLES:
        env.pop(name, None)
    env["GIT_TERMINAL_PROMPT"] = "0"   # fail fast instead of blocking on a login prompt
    env["GCM_INTERACTIVE"] = "never"   # don't pop the Windows credential dialog
    env["GIT_ASKPASS"] = "echo"
    env["GIT_CONFIG_NOSYSTEM"] = "0"
    # defence in depth: even if a bad URL reached git, restrict the transports it will use
    env["GIT_ALLOW_PROTOCOL"] = "http:https:ssh:git"
    return env


# ---------------- running git ----------------
# Options on every git command the engine runs. A repository's own config can name programs
# that even a read-only command starts: log.showSignature with gpg.program runs one on a plain
# `git log` over a signed commit, and core.fsmonitor on anything that reads the index. A command
# that diffs must also pass --no-ext-diff and --no-textconv, and one that compares the working
# copy's files (a diff against it, status, add) runs the filters that config names, which only a
# setting for each of them switches off (Orchestraty's gitio.Filters does); the engine runs none of
# these today. core.longpaths: deep paths blow past Windows' 260 chars.
GIT_SAFE_OPTIONS = ("-c", "log.showSignature=false", "-c", "core.fsmonitor=false", "-c", "core.longpaths=true")

_OWN_CLONE_ROOTS = set()        # <data_dir>/repos of every data folder this process cloned into
_CLONE_NAME = re.compile(r"^[0-9a-f]{16}$")      # _dest_for's folder names


class UntrustedRepositoryError(RuntimeError):
    """git refused a repository that another user owns (git's safe.directory check)."""


def _register_clone_root(repos):
    _OWN_CLONE_ROOTS.add(os.path.realpath(repos))


def own_clone(cwd):
    """The clone folder (<data_dir>/repos/<hash>) that `cwd` lies in, or "" when `cwd` is
    not inside a clone the engine made in this process."""
    if not cwd:
        return ""
    here = os.path.normcase(os.path.realpath(cwd))
    for root in _OWN_CLONE_ROOTS:
        try:
            rel = os.path.relpath(here, os.path.normcase(root))
        except ValueError:                        # another drive on Windows
            continue
        first = rel.split(os.sep)[0]
        if first not in (os.curdir, os.pardir) and _CLONE_NAME.match(first):
            return os.path.join(root, first)
    return ""


_NETWORK_COMMANDS = ("clone", "fetch")      # the engine's own clones, and nothing else


def git_command(args, cwd=None):
    """(argv, env) for one git command run in `cwd`.

    - No command but the engine's own clone and fetch may use the network. That rules out a
      repository's own config starting a program through a transport, as a partial clone's
      on-demand fetch of a missing object would (core.sshCommand on an ssh remote).
    - git's ownership check stays on for any path the user gives. Inside the engine's own
      clones, git is pointed at the clone's .git (GIT_DIR, GIT_WORK_TREE), so it never
      searches a parent folder, and the check is switched off (safe.directory=*) only when
      that .git is the clone's own folder."""
    env = _git_env()
    env["GIT_NO_LAZY_FETCH"] = "1"                 # git 2.44 and later
    if not (args and args[0] in _NETWORK_COMMANDS):
        env["GIT_ALLOW_PROTOCOL"] = "none"         # every transport refused, on older git too
    trust = []
    clone = own_clone(cwd)
    if clone:
        gitdir = os.path.join(clone, ".git")
        env["GIT_DIR"], env["GIT_WORK_TREE"] = gitdir, clone
        if os.path.isdir(gitdir) and not os.path.islink(gitdir):
            trust = ["-c", "safe.directory=*"]
    return ["git", *GIT_SAFE_OPTIONS, *trust, *args], env


_DUBIOUS = re.compile(r"dubious ownership in repository at '(.*)'")
_SAFE_DIR_LINE = re.compile(r"safe\.directory\s+(.+?)\s*$", re.M)


def _shell_quote(path):
    """A path in single quotes, which both PowerShell and POSIX shells take literally: a
    folder named x$(touch y) must never run anything when the command is pasted."""
    if os.name == "nt":
        return "'" + path.replace("'", "''") + "'"
    return "'" + path.replace("'", "'\\''") + "'"


def check_ownership(returncode, stderr, cwd):
    """Raise UntrustedRepositoryError when git refused to work because another user owns
    the repository. The message names the command the user can run if they trust the
    folder; the engine never runs it for them. git translates its own explanation, but not
    the safe.directory command it suggests, so that is what is matched."""
    text = stderr or ""
    if returncode == 0 or ("dubious ownership" not in text and "--add safe.directory" not in text):
        return
    m = _DUBIOUS.search(text) or _SAFE_DIR_LINE.search(text)
    where = m.group(1).strip("'\"") if m else os.path.abspath(cwd or os.curdir)
    raise UntrustedRepositoryError(
        "git refused to read the repository at %s because another user owns it (git's "
        "safe.directory check). If you trust this folder, run:\n"
        "    git config --global --add safe.directory %s\n"
        "The engine never changes this setting itself." % (where, _shell_quote(where)))


def _run_git(args, cwd=None, timeout=60):
    # encoding: git writes UTF-8; the locale default (cp1252 on Windows) crashed on the
    #   first non-ASCII author or message.
    argv, env = git_command(args, cwd)
    r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, env=env)
    check_ownership(r.returncode, r.stderr, cwd)
    return r


def _capture(args, cwd, timeout=20):
    """(returncode, stdout, stderr) - keeps the error instead of eating it."""
    try:
        r = _run_git(args, cwd=cwd, timeout=timeout)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except UntrustedRepositoryError:
        raise
    except FileNotFoundError:
        return 127, "", "git is not installed or not on PATH."
    except Exception as e:
        return 1, "", "%s: %s" % (type(e).__name__, e)


def _git(args, cwd):
    try:
        out = _run_git(args, cwd=cwd, timeout=15)
        if out.returncode == 0:
            return out.stdout.strip()
    except UntrustedRepositoryError:
        raise
    except Exception:
        pass
    return ""


def _canon(u):
    """Comparison form of a url: scheme/case/token/.git-insensitive, so re-connecting
    the same repo with a different token doesn't look like a different repo."""
    u = normalize_git_url(u).lower().replace("git@github.com:", "https://github.com/")
    return _AUTH_RE.sub(r"\1", u).rstrip("/")


def _probe(dest, url):
    """Classify an existing folder: ('ok' | 'mismatch' | 'broken' | 'error', detail).

    The distinction matters. 'broken' means there is no repo here and we may safely
    delete it. 'error' means a real repo IS here but the git CLI failed - deleting
    and re-cloning in that case destroys a perfectly good clone and then fails the
    same way on the fresh one. So 'error' reuses what is on disk."""
    dotgit = os.path.join(dest, ".git")
    if not (os.path.isdir(dotgit) or os.path.isfile(dotgit)):
        return "broken", "no .git directory"
    rc, head, err = _capture(["rev-parse", "HEAD"], dest)
    if rc != 0 or not head:
        return "error", err or "git rev-parse HEAD failed (rc=%d)" % rc
    rc, origin, err = _capture(["config", "--get", "remote.origin.url"], dest)
    if rc != 0 or not origin:
        return "error", err or "no remote.origin.url set"
    if _canon(origin) != _canon(url):
        return "mismatch", "this folder holds %s" % origin
    return "ok", ""


def _healthy_clone_of(dest, url):
    return _probe(dest, url)[0] == "ok"


def _refresh(dest):
    """Pull the latest commits into an existing clone. Best-effort: a failure here
    (offline, rate-limited) just means we index the cached copy."""
    try:
        _run_git(["fetch", "--depth", "200", "--no-tags", "origin"], cwd=dest, timeout=FETCH_TIMEOUT)
        br = _git(["rev-parse", "--abbrev-ref", "HEAD"], dest)
        if br and br != "HEAD":
            _run_git(["reset", "--hard", "origin/" + br], cwd=dest, timeout=60)
    except Exception:
        pass


# errors where retrying is pointless — bail immediately with a useful message
_FATAL = ("authentication failed", "could not read username", "permission denied",
          "403", "not found", "404", "does not exist", "access denied",
          "invalid username or password", "support for password authentication was removed")


def _hint(err):
    low = (err or "").lower()
    if any(k in low for k in ("authentication", "could not read username", "permission denied", "403")):
        return ("Authentication failed. For a private repo, put a token in the URL "
                "(https://<token>@github.com/owner/repo.git) or connect a local clone.")
    if any(k in low for k in ("not found", "404", "repository does not exist")):
        return "Repository not found — check the URL and that you have access."
    if "filename too long" in low:
        return ("A path in the repo is too long for Windows. Run "
                "`git config --system core.longpaths true` and retry.")
    if any(k in low for k in ("could not resolve host", "unable to access", "timed out",
                              "connection", "network", "ssl", "tls", "eof")):
        return "Network error reaching the remote — check your connection/VPN, then retry."
    return (err or "git failed without printing a reason")[:400]


def _dest_for(repos, url):
    """Destination folder for a clone, keyed on a hash of the canonical URL.

    SECURITY: the folder name is NEVER derived from attacker-controllable URL text.
    A URL like https://h/a\\..\\..\\Startup used to reach here via name_from_url
    (which split on '/' only, so a Windows backslash '..' segment survived) and make
    os.path.join resolve OUTSIDE the cache - a _rm() then deleted arbitrary folders and
    the clone wrote attacker files there. A sha1 hex digest cannot contain '..', '/' or
    '\\', so the destination is always inside `repos`. The human-readable name is kept
    in RepoMeta (see ingest()), not on disk. Hashing also makes the old basename-collision
    handling unnecessary: distinct repos hash to distinct folders automatically.
    """
    dest = os.path.join(repos, hashlib.sha1(_canon(url).encode("utf-8")).hexdigest()[:16])
    _assert_contained(dest, repos)
    return dest


def clone_or_local(source, data_dir):
    """Return an absolute path to a local working copy; clone git URLs on demand."""
    src = (source or "").strip()
    if is_git_source(src):
        url = validate_git_url(normalize_git_url(src))
        repos = os.path.join(data_dir, "repos")
        os.makedirs(repos, exist_ok=True)
        _register_clone_root(repos)
        dest = _dest_for(repos, url)

        if os.path.isdir(dest):
            state, detail = _probe(dest, url)
            if state == "ok":
                _refresh(dest)                   # cached, but bring it up to date
                return os.path.abspath(dest)
            if state == "error":
                # A real clone is sitting here and git is complaining about it. Use it.
                # Re-cloning would delete working code to chase an error that would
                # simply reappear on the new copy.
                sys.stderr.write("[orch] reusing %s despite a git error: %s\n" % (dest, detail))
                return os.path.abspath(dest)
            _rm(dest)                            # 'broken' / 'mismatch': safe to clear

        # progressively cheaper strategies: a shallow single-branch clone is what we
        # want, but some remotes/proxies choke on it — fall back rather than fail.
        strategies = [
            ["--depth", "200", "--single-branch", "--no-tags"],
            ["--depth", "1", "--single-branch", "--no-tags"],
            [],                                  # last resort: plain full clone
        ]
        last = ""
        for args in strategies:
            for _attempt in (1, 2):              # one retry absorbs transient blips
                try:
                    r = _run_git(["clone"] + args + ["--", url, dest], timeout=CLONE_TIMEOUT)
                except subprocess.TimeoutExpired:
                    _rm(dest)
                    raise RuntimeError(
                        "git clone timed out (15 min). The repo may be very large — "
                        "clone it locally and connect the folder path instead.")
                except FileNotFoundError:
                    raise RuntimeError("git is not installed or not on PATH.")
                if r.returncode == 0:
                    state, detail = _probe(dest, url)
                    if state in ("ok", "error"):
                        return os.path.abspath(dest)
                    last = "clone reported success but the result is unusable: %s" % detail
                else:
                    last = (r.stderr or r.stdout or "").strip() or \
                           "git exited with code %d and printed nothing" % r.returncode
                _rm(dest)                        # never leave a partial clone behind
                if any(k in last.lower() for k in _FATAL):
                    raise RuntimeError("git clone failed: " + _hint(last))
                time.sleep(1.5)
        raise RuntimeError("git clone failed: " + _hint(last))

    path = os.path.abspath(os.path.expanduser(src))
    if not os.path.isdir(path):
        raise FileNotFoundError("Not a directory: %s" % path)
    return path


def git_toplevel(path):
    """The top folder of the git working tree `path` belongs to, or "" when it is in none.
    Asks git (`rev-parse`) instead of looking for a .git folder, which a linked worktree
    doesn't have (its .git is a file)."""
    top = _git(["rev-parse", "--show-toplevel"], path)
    return os.path.normpath(top) if top else ""


def _same_path(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def repo_meta(path, name=None):
    top = git_toplevel(path)
    is_git = bool(top) and _same_path(top, path)      # the top of a work tree, not a subfolder
    commit = _git(["rev-parse", "HEAD"], path) if is_git else ""
    branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], path) if is_git else ""
    n = _git(["rev-list", "--count", "HEAD"], path) if is_git else ""
    return RepoMeta(
        name=name or os.path.basename(path.rstrip("/\\")) or path,
        path=path,
        commit=commit or "working-tree",
        branch=branch,
        is_git=is_git,
        n_commits=int(n) if n.isdigit() else 0,
    )


def posix_rel(abs_p, root):
    """The repo-relative id of a path: always POSIX ('pkg/sub/mod.py'), on every OS, so
    ids match git's paths, PR paths and the same repo indexed on another machine."""
    return os.path.relpath(abs_p, root).replace(os.sep, "/")


_IMPORT_CONFIGS = ("tsconfig.json", "jsconfig.json", "package.json")


def _is_import_config(name):
    return name in _IMPORT_CONFIGS or (name.startswith("tsconfig.") and name.endswith(".json"))


def _import_config_notes(rel, text):
    """A Not analysed entry when a tsconfig or jsconfig sets path aliases (paths, baseUrl)
    or a package.json declares workspaces: the resolver does not follow them, so cross-file
    calls through them get no edge. The file itself is never indexed."""
    if rel.rsplit("/", 1)[-1] == "package.json":
        if re.search(r'"workspaces"\s*:', text):
            return [{"path": rel, "reason": "workspace packages: cross-file calls between them are not resolved"}]
    elif re.search(r'"(paths|baseUrl)"\s*:', text):
        return [{"path": rel, "reason": "TypeScript path aliases (paths or baseUrl): cross-file calls "
                                        "through them are not resolved"}]
    return []


def _kind(rel):
    """'code', 'doc' or None for a repo-relative path, by extension."""
    ext = os.path.splitext(rel)[1].lower()
    if ext in CODE_EXTS:
        return "code"
    if ext in DOC_EXTS or ext in CONFIG_EXTS:
        return "doc"
    return None


def list_files(path, max_files=20000, not_analysed=None):
    """(code, docs) as sorted [(posix rel, abs)]. When a list is passed as `not_analysed`,
    every folder and link the walk skips is appended to it as {"path", "reason"}."""
    code, docs = [], []
    root_real = os.path.realpath(path)
    skipped = not_analysed if not_analysed is not None else []

    def _contained(p):
        rp = os.path.realpath(p)
        return rp == root_real or os.path.commonpath([rp, root_real]) == root_real

    # followlinks defaults to False, so os.walk won't DESCEND a symlinked dir - but a
    # symlinked FILE (evil.py -> /etc/passwd) would still be listed and later read back
    # to the caller / LLM. Skip any symlink, and any path whose realpath escapes the repo.
    for root, dirs, files in os.walk(path):
        kept = []
        for d in dirs:
            full = os.path.join(root, d)
            if d in SKIP_DIRS:
                if d != ".git":
                    skipped.append({"path": posix_rel(full, path) + "/", "reason": "skipped folder"})
            elif os.path.islink(full) or not _contained(full):
                skipped.append({"path": posix_rel(full, path),
                                "reason": "symlink" if os.path.islink(full) else "outside the repository"})
            else:
                kept.append(d)
        dirs[:] = kept
        for f in files:
            abs_p = os.path.join(root, f)
            if os.path.islink(abs_p) or not _contained(abs_p):
                skipped.append({"path": posix_rel(abs_p, path),
                                "reason": "symlink" if os.path.islink(abs_p) else "outside the repository"})
                continue
            if _is_import_config(f):
                try:
                    if os.path.getsize(abs_p) <= 1_000_000:
                        with open(abs_p, "r", encoding="utf-8", errors="replace") as fh:
                            skipped.extend(_import_config_notes(posix_rel(abs_p, path), fh.read()))
                except OSError:
                    pass
            kind = _kind(f)
            if kind == "code":
                code.append((posix_rel(abs_p, path), abs_p))
            elif kind == "doc":
                docs.append((posix_rel(abs_p, path), abs_p))
        if len(code) + len(docs) > max_files:
            import sys as _sys
            _sys.stderr.write("[orch] file cap (%d) hit in %s - indexing a partial repo; "
                              "raise list_files(max_files=) for very large repos\n"
                              % (max_files, path))
            skipped.append({"path": "", "reason": "file cap (%d) reached: the rest of the repo" % max_files})
            break
    code.sort()
    docs.sort()
    skipped.sort(key=lambda e: (e["path"], e["reason"]))
    return code, docs


def ingest(source, data_dir, not_analysed=None):
    """source -> (RepoMeta, list[(rel, abs)] code files, list[(rel, abs)] doc files)."""
    path = clone_or_local(source, data_dir)
    # for a URL the folder may be name-keyed; the display name comes from the url
    name = name_from_url(source) if is_git_source(source) else None
    meta = repo_meta(path, name=name)
    code, docs = list_files(path, not_analysed=not_analysed)
    return meta, code, docs


# ---------------- a commit, read from git's object store ----------------
# Reads any commit without checking it out: `ls-tree` lists its files and `cat-file --batch`
# reads them. No worktree, no archive and no write into the repository's .git, so a
# volunteer's repository is left exactly as it was; export-ignore attributes don't apply.
MAX_BLOB_BYTES = 2_000_000          # larger files are listed as not analysed, never parsed
_FULL_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


def _git_bytes(args, cwd, stdin=None, timeout=300):
    """(returncode, stdout bytes, stderr text) for a read-only git command. Bytes, so no
    locale decoding ever touches paths or file contents."""
    argv, env = git_command(args, cwd)
    env["GIT_OPTIONAL_LOCKS"] = "0"            # never take the index lock, never refresh it
    try:
        r = subprocess.run(argv, cwd=cwd, input=stdin, capture_output=True, timeout=timeout, env=env)
    except FileNotFoundError:
        return 127, b"", "git is not installed or not on PATH."
    err = r.stderr.decode("utf-8", "replace").strip()
    check_ownership(r.returncode, err, cwd)
    return r.returncode, r.stdout, err


def resolve_commit(path, ref):
    """The full SHA of the commit `ref` names in the repository at `path`. Raises ValueError
    for anything that isn't a commit (or looks like an option)."""
    ref = (ref or "").strip()
    if not ref or ref.startswith("-"):
        raise ValueError("invalid git ref: %r" % (ref,))
    rc, out, err = _git_bytes(["rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}"], path,
                              timeout=60)
    sha = out.decode("ascii", "replace").strip()
    if rc != 0 or not _FULL_SHA.match(sha):
        raise ValueError("not a commit in %s: %r%s" % (path, ref, (" (%s)" % err) if err else ""))
    return sha


def commit_files(path, sha, max_bytes=MAX_BLOB_BYTES, max_files=20000):
    """(code, docs, not_analysed) for commit `sha`: code and docs as sorted [(posix rel,
    blob sha)], chosen by the same rules as list_files, and not_analysed as
    [{"path", "reason"}] for symlinks, submodules, oversized files and skipped folders."""
    rc, out, err = _git_bytes(["ls-tree", "-r", "-z", "-l", "--full-tree", sha], path)
    if rc != 0:
        raise RuntimeError("git ls-tree failed for %s: %s" % (sha, err[:300]))
    code, docs, skipped, skipped_dirs, capped, configs = [], [], [], set(), False, []
    for record in out.split(b"\0"):
        if not record:
            continue
        meta, _, raw_path = record.partition(b"\t")
        parts = meta.split()
        if len(parts) != 4:
            continue
        mode, otype, obj, size = (p.decode("ascii", "replace") for p in parts)
        rel = raw_path.decode("utf-8", "replace")
        comps = rel.split("/")
        hit = next((i for i, c in enumerate(comps[:-1]) if c in SKIP_DIRS), None)
        if hit is not None:
            folder = "/".join(comps[:hit + 1]) + "/"
            if folder not in skipped_dirs:
                skipped_dirs.add(folder)
                skipped.append({"path": folder, "reason": "skipped folder"})
            continue
        if otype == "commit":
            skipped.append({"path": rel, "reason": "submodule"})
            continue
        if mode == "120000":
            skipped.append({"path": rel, "reason": "symlink"})
            continue
        if otype == "blob" and _is_import_config(comps[-1]) and size.isdigit() and int(size) <= 1_000_000:
            configs.append((rel, obj))
        kind = _kind(rel)
        if otype != "blob" or kind is None:
            continue
        if size.isdigit() and int(size) > max_bytes:
            skipped.append({"path": rel, "reason": "oversized (%s bytes)" % size})
            continue
        if len(code) + len(docs) >= max_files:
            if not capped:
                capped = True
                skipped.append({"path": "", "reason": "file cap (%d) reached: the rest of the commit" % max_files})
            continue
        (code if kind == "code" else docs).append((rel, obj))
    if configs:
        blobs = read_blobs(path, [sha for _, sha in configs])
        for rel, sha in configs:
            skipped.extend(_import_config_notes(rel, blob_text(blobs[sha])))
    code.sort()
    docs.sort()
    skipped.sort(key=lambda e: (e["path"], e["reason"]))
    return code, docs, skipped


def read_blobs(path, shas):
    """{blob sha: bytes} for the given blobs, in one `git cat-file --batch` call."""
    wanted = sorted(set(shas))
    if not wanted:
        return {}
    rc, out, err = _git_bytes(["cat-file", "--batch"], path, stdin="".join(s + "\n" for s in wanted).encode())
    if rc != 0:
        raise RuntimeError("git cat-file failed: %s" % err[:300])
    blobs, pos = {}, 0
    for sha in wanted:
        nl = out.index(b"\n", pos)
        header = out[pos:nl].split()
        if len(header) != 3 or header[0].decode() != sha:
            raise RuntimeError("unexpected git cat-file output for %s" % sha)
        size = int(header[2])
        blobs[sha] = out[nl + 1:nl + 1 + size]
        pos = nl + 1 + size + 1                    # the content is followed by one newline
    return blobs


def blob_text(data):
    """File text as the working-tree reader sees it: UTF-8 with replacement characters, and
    universal newlines (open() in text mode turns \\r\\n and \\r into \\n)."""
    return data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")


def ingest_commit(source, ref, data_dir, max_bytes=MAX_BLOB_BYTES):
    """(RepoMeta, code, docs, not_analysed) for commit `ref` of a git repository, read from
    its object store at the repository's top folder. code and docs are [(posix rel, blob sha)]."""
    path = clone_or_local(source, data_dir)
    top = git_toplevel(path)
    if not top:
        raise ValueError("not a git repository: %s" % path)
    sha = resolve_commit(top, ref)
    code, docs, skipped = commit_files(top, sha, max_bytes=max_bytes)
    full_ref = _git(["rev-parse", "--verify", "--quiet", "--symbolic-full-name", ref], top)  # ref checked above
    branch = full_ref[len("refs/heads/"):] if full_ref.startswith("refs/heads/") else ""
    n = _git(["rev-list", "--count", sha], top)
    name = name_from_url(source) if is_git_source(source) else None
    meta = RepoMeta(name=name or os.path.basename(top.rstrip("/\\")) or top, path=top, commit=sha,
                    branch=branch, is_git=True,
                    n_commits=int(n) if n.isdigit() else 0)
    return meta, code, docs, skipped
