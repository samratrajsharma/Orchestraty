"""git for the coordinator: read-only commands, with the engine's safety options and an
environment that cannot point git at another repository.

Commands go through the engine's ``git_command``: no network, no program a repository's own
config could start, and git's ownership check kept (a refusal raises the engine's
``UntrustedRepositoryError``). On top, the variables an outer git sets for its hooks
(``GIT_DIR``, ``GIT_INDEX_FILE`` and the rest) are removed, so a coordinator started from a
hook still reads the folder each command names.

A command that compares the working copy's files goes through ``Filters``: git may start a file's
filter program and a hook for that, which no option of its own switches off.

``remove_tree`` deletes a folder git wrote, whose object files git leaves read-only.
"""
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import time

from orch_engine.ingest import UntrustedRepositoryError, check_ownership, git_command

from orchestraty import files

INHERITED = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
             "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_PREFIX")
TIMEOUT = 30
NO_HOOKS = ("-c", "core.hooksPath=" + os.path.join(os.path.dirname(os.path.abspath(__file__)), "no-hooks"))   # not there
FILTERS_SECONDS = 300
MAX_CONFIG_BYTES = 1 << 20
_GIT_LFS = re.compile(r"git-lfs (?:clean|smudge|filter-process)(?: --skip)?(?: -- %f)?")
_FILTER_FAILED = re.compile(r"filter|subprocess|hung up", re.I)         # what git says then, one way or another

__all__ = ["Filters", "GitError", "UntrustedRepositoryError", "remove_tree", "run", "worktree_info"]


class GitError(Exception):
    """git failed, could not be started, or took too long."""

    def __init__(self, message, *, stderr="", returncode=None):
        super().__init__(message)
        self.stderr = stderr
        self.returncode = returncode          # None when git did not run to its end


def _env(env):
    for name in INHERITED:
        env.pop(name, None)
    env["GIT_OPTIONAL_LOCKS"] = "0"             # the agent may be using the index (git diff alone still refreshes it)
    env["LC_ALL"] = "C"                         # classify Git's diagnostics independent of the user's locale
    return env


def run(args, cwd, timeout=TIMEOUT, text=True, options=()):
    """stdout of one git command in `cwd`, with `options` of git's own before it. Raises GitError
    on a non-zero exit."""
    argv, env = git_command(list(args), cwd)
    argv[1:1] = options
    try:
        proc = subprocess.run(argv, cwd=cwd, capture_output=True, timeout=timeout, env=_env(env),
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError(f"git {args[0]}: {type(exc).__name__}") from exc
    stderr = proc.stderr.decode("utf-8", "replace")
    check_ownership(proc.returncode, stderr, cwd)
    if proc.returncode != 0:
        raise GitError(f"git {args[0]} exited {proc.returncode}: {stderr.strip()[:300]}", stderr=stderr,
                       returncode=proc.returncode)
    return proc.stdout.decode("utf-8", "replace") if text else proc.stdout


# ------------------------------------------------------------------------------- filter programs
class Filters:
    """The filter programs that configs name for worktrees, as far as git was asked. A git command
    that compares the working copy's files (``run`` is for those) starts, for a file whose times
    changed, the program its filter names: filter.<name>.clean or process, .gitattributes says which
    file has which filter. One that the repository's own config names does not run for Orchestraty:
    it would at every look, with nobody to ask. Those of the user's own config do, Git LFS as a rule,
    until one fails: then none runs for five minutes. A file with its filter off counts as it is on
    disk, so it may show as changed where its filter would have made it the same.

    A submodule has a config of its own, and git a process of its own to compare its files: tell the
    command to leave those alone (--ignore-submodules=dirty)."""

    def __init__(self):
        self._named = {}               # worktree -> (what its config files hold, when, the filters they name)
        self._failing = {}             # worktree -> until when every filter is off: one of the user's own fails

    def run(self, args, worktree, text=True):
        """stdout of a git command that compares the working copy's files. The repository's hooks do
        not run either: git diff writes the times of files it found unchanged to the index, whatever
        GIT_OPTIONAL_LOCKS says, and that calls post-index-change."""
        every = self._failing.get(worktree, 0) > time.monotonic()
        names = _configured(worktree, every=True) if every else self._own(worktree)
        try:
            return run(args, worktree, text=text, options=[*NO_HOOKS, *_off(names)])
        except GitError as exc:
            rest = _configured(worktree, every=True) if not every and _FILTER_FAILED.search(exc.stderr) else names
            if rest <= names:
                raise
        out = run(args, worktree, text=text, options=[*NO_HOOKS, *_off(rest)])
        self._failing[worktree] = time.monotonic() + FILTERS_SECONDS
        return out

    def off(self, worktree):
        """The options that keep a git command from running a filter the repository's own config names."""
        return _off(self._own(worktree))

    def _own(self, worktree):
        """The filters that the config of the repository holding `worktree` names a program for. git is
        asked when those files change, and say something of a filter, and else every five minutes (what
        they include may change too)."""
        said = _own_config(worktree)
        if said is not None and not any(b"filter" in data.lower() or b"include" in data.lower()
                                        or len(data) > MAX_CONFIG_BYTES for data in said):
            return set()
        said = said and [hashlib.sha256(data).digest() for data in said]
        kept, now = self._named.get(worktree), time.monotonic()
        if said is None or kept is None or kept[0] != said or now - kept[1] > FILTERS_SECONDS:
            kept = self._named[worktree] = (said, now, _configured(worktree))
        return kept[2]


def _off(names):
    if any("=" in name or not name.isprintable() for name in names):     # git would take it for another's
        raise GitError("the repository's config names a filter that cannot be switched off")
    return [option for name in sorted(names) for setting in ("clean=", "smudge=", "process=", "required=false")
            for option in ("-c", f"filter.{name}.{setting}")]


def _configured(worktree, every=False):
    """The filters that the repository's own config (this worktree's, and what they include, with it)
    names a program for, Git LFS's own commands left out; with `every`, those that any config names."""
    try:
        raw = run(["config", "--show-scope", "-z", "--get-regexp", r"^filter\..*\.(clean|smudge|process)$"], worktree,
                  text=False)
    except GitError as exc:
        if exc.returncode != 1:                                          # 1: there is none
            raise
        return set()
    parts = raw.decode("utf-8", "surrogateescape").split("\0")
    names = set()
    for scope, setting in zip(parts[0::2], parts[1::2]):
        key, _, program = setting.partition("\n")
        if every or (scope in ("local", "worktree") and program.strip() and not _GIT_LFS.fullmatch(program.strip())):
            names.add(key[len("filter."):key.rindex(".")])
    return names


def _own_config(worktree):
    """The bytes of the config files of the repository holding `worktree`: its own, this worktree's.
    None for a folder that is not a worktree's top."""
    git_dir = os.path.join(worktree, ".git")
    if not os.path.isdir(git_dir):                                       # a linked worktree's, or a submodule's
        link = (files.read_text(git_dir, 4096) or "").partition("gitdir:")[2].strip()
        if not link:
            return None
        git_dir = os.path.join(worktree, link)
    common = os.path.join(git_dir, (files.read_text(os.path.join(git_dir, "commondir"), 4096) or "").strip())
    out = []
    for path in (os.path.join(common, "config"), os.path.join(git_dir, "config.worktree")):
        try:
            out.append(files.read(path, MAX_CONFIG_BYTES))
        except OSError:
            out.append(b"")
    return out


def missing():
    """True when no git is on this computer's PATH (GitHub Desktop, for one, keeps its own off it):
    a checkout is then followed as a folder without git, and orch doctor says git is missing."""
    return shutil.which("git") is None


def _has_git_metadata(cwd):
    """Find checkout markers within the directories Git can search."""
    ceilings = {os.path.normcase(os.path.realpath(path))
                for path in os.environ.get("GIT_CEILING_DIRECTORIES", "").split(os.pathsep)
                if os.path.isabs(path)}
    folder = os.path.realpath(cwd)
    while True:
        try:
            os.lstat(os.path.join(folder, ".git"))
        except FileNotFoundError:
            pass
        else:
            return True
        parent = os.path.dirname(folder)
        if parent == folder or os.path.normcase(parent) in ceilings:
            return False
        folder = parent


def worktree_info(cwd):
    """{"top", "common_dir", "branch", "head"} for the worktree holding `cwd`, or None when
    `cwd` is not inside one. Paths are absolute and in this system's form; branch is "" when
    HEAD is detached, head is "" on a branch with no commit yet. A failed Git probe is
    distinct from a directory outside Git. Plain folders also work without Git installed."""
    if not cwd:
        return None
    try:
        if not stat.S_ISDIR(os.stat(cwd).st_mode):
            return None
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        raise GitError(f"Could not access {cwd}: {exc}") from exc
    try:
        out = run(["rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir"], cwd)
    except GitError as exc:
        outside = any(line.startswith("fatal: not a git repository (")
                      for line in exc.stderr.splitlines())
        if outside or isinstance(exc.__cause__, FileNotFoundError):
            try:
                if not _has_git_metadata(cwd):
                    return None
            except OSError:
                pass                          # cannot establish that the directory is outside Git
        raise GitError(f"Could not inspect Git worktree at {cwd}: {exc}", stderr=exc.stderr) from exc
    lines = out.splitlines()
    if len(lines) != 2 or not all(os.path.isabs(p) for p in lines):
        raise GitError(f"Could not inspect Git worktree at {cwd}: unexpected git rev-parse output")
    try:
        branch = run(["symbolic-ref", "-q", "--short", "HEAD"], cwd).strip()
    except GitError:
        branch = ""
    try:
        head = run(["rev-parse", "-q", "--verify", "HEAD^{commit}"], cwd).strip()
    except GitError:
        head = ""
    return {"top": os.path.normpath(lines[0]), "common_dir": os.path.normpath(lines[1]),
            "branch": branch, "head": head}


def remove_tree(path):
    """Delete a folder git wrote. Git leaves its object files read-only, and on Windows a
    read-only file cannot be deleted: such a file is made writable first."""
    def writable(func, name, exc):
        if func not in (os.unlink, os.remove, os.rmdir):
            raise exc
        os.chmod(name, stat.S_IWRITE)
        func(name)
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=writable)
    else:
        shutil.rmtree(path, onerror=lambda func, name, info: writable(func, name, info[1]))
