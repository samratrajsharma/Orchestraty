"""Parsed files and code graphs for the live map.

* ``ParseCache``: the engine's parse of one file, keyed by (path, blob id), so every worktree
  and session of a repository shares one parse of the same content.
* ``BaseIndexes``: the engine's index of a whole commit (``build_index_at``, read from git's
  objects), built once per (repository, commit) on a thread of its own, since a cold build can
  take minutes on a large repository; until it is ready only file- and function-level rules run.
  A commit read from a bare repository (the shadow of cloud branches) goes through the same
  engine readers, ``index_from_objects``. The engine reads at most ``CAP`` files of a commit;
  a commit with more is read by ``choose``: the files the sessions change first, then the
  files that look like they import them, then their folders and areas, then the rest in path
  order. Such an index is built again, at most every ``REBUILD_SECONDS``, when sessions change
  files outside what it was built for.
* ``view``: a session's code graph, the base commit's parsed files with the session's changed
  files put in (``overlay``), for finding who calls what in that session's copy of the code.
"""
import hashlib
import itertools
import logging
import os
import posixpath
import queue
import re
import subprocess
import threading
import time
from collections import OrderedDict

from orch_engine import collector
from orch_engine.config import Config
from orch_engine.graph import build_graph
from orch_engine.ingest import _git_bytes, blob_text, commit_files, read_blobs, resolve_commit
from orch_engine.models import RepoMeta
from orch_engine.parsing import parse_file
from orch_engine.pipeline import RepoIndex, build_index_at

CAP = 20000                   # the files of a commit the engine reads (commit_files' max_files)
REBUILD_SECONDS = 60          # a capped index is built again for files outside it at most this often
MAX_MODULES = 50              # changed modules whose importers are looked for in one build
CODE_GLOBS = ("*.py", "*.pyi", "*.js", "*.jsx", "*.mjs", "*.cjs", "*.ts", "*.tsx")
_INDEX_NAMES = ("__init__", "index")    # a package's own file: the package is what is imported


def is_bare(path):
    """Whether `path` is a bare repository (a git directory with no worktree)."""
    return (os.path.isfile(os.path.join(path, "HEAD")) and os.path.isdir(os.path.join(path, "objects"))
            and not os.path.exists(os.path.join(path, ".git")))


def index_from_objects(git_dir, commit, config):
    """The engine's index of `commit` in the bare repository `git_dir`, read the way
    build_index_at reads a commit (its files listed, then read from the object store), which
    needs a worktree's top folder; nothing is cached on disk."""
    sha = resolve_commit(git_dir, commit)
    code, docs, not_analysed = commit_files(git_dir, sha)
    files = code + docs
    blobs = read_blobs(git_dir, [blob for _, blob in files])
    meta = RepoMeta(name=os.path.basename(git_dir.rstrip("/\\")), path=git_dir, commit=sha, is_git=True)
    with collector.paused():                        # see orch_engine.collector
        parsed = [parse_file(rel, None, text=blob_text(blobs[blob])) for rel, blob in files]
        return RepoIndex(meta, parsed, build_graph(parsed), config, not_analysed)


def area(path):
    """The area a file belongs to: the first two folders of its path ("" for a top-level file)."""
    return "/".join(path.split("/")[:-1][:2])


def _module_words(wanted):
    """(name, parent folder or "") for each changed code file, as an import of it names it:
    `from billing.invoices import total` holds both "invoices" and "billing". A package's own
    file (__init__.py, index.ts) stands for its folder. JavaScript and TypeScript imports name
    a path, so only the name is asked for."""
    out = []
    for path in sorted(wanted):
        if not path.endswith(tuple(g[1:] for g in CODE_GLOBS)):
            continue
        folder, name = posixpath.split(path)
        stem, parent = name.rsplit(".", 1)[0], posixpath.basename(folder)
        if stem in _INDEX_NAMES:
            stem, parent = parent, posixpath.basename(posixpath.dirname(folder))
        if len(stem) < 3:
            continue
        out.append((stem, parent if path.endswith((".py", ".pyi")) else ""))
        if len(out) >= MAX_MODULES:
            break
    return out


def importers(source, sha, wanted, blob_of, limit):
    """The files of commit `sha` (other than `wanted`) that look like they import one of the
    changed modules in `wanted`: one `git grep` for their names as words, then each hit read
    for its parent folder's name too. At most `limit` hits are read."""
    pairs = _module_words(wanted)
    if not pairs:
        return set()
    args = ["grep", "-l", "-z", "-I", "-w", "-F", "--no-color"]
    for word in sorted({name for name, _ in pairs}):
        args += ["-e", word]
    try:
        rc, out, _ = _git_bytes(args + [sha, "--"] + list(CODE_GLOBS), source, timeout=120)
    except (subprocess.TimeoutExpired, OSError):       # only an order: without it, the rest decides
        return set()
    if rc not in (0, 1):                                  # 1: no file names them
        return set()
    found = [entry.decode("utf-8", "replace").split(":", 1)[-1] for entry in out.split(b"\0") if entry]
    found = [p for p in found if p in blob_of and p not in wanted][:limit]
    if not found:
        return set()
    texts = read_blobs(source, [blob_of[p] for p in found])
    names = re.compile(r"\b(%s)\b" % "|".join(re.escape(n) for n in sorted({n for n, _ in pairs}, key=len,
                                                                                    reverse=True)))
    parents = {}
    for name, parent in pairs:
        parents.setdefault(name, set()).add(parent)
    hits = set()
    for path in found:
        text = blob_text(texts[blob_of[path]])
        for name in set(names.findall(text)):
            if any(not p or re.search(r"\b%s\b" % re.escape(p), text) for p in parents[name]):
                hits.add(path)
                break
    return hits


def choose(source, sha, code, docs, wanted, cap):
    """(code, docs) of a commit with more than `cap` of them: the `cap` to read, in path order.
    First the files sessions changed and the __init__.py of their packages, then the files that
    look like they import a changed module, then the files beside the changed ones, then the
    rest of their areas, then the rest (code before docs)."""
    folders = {posixpath.dirname(p) for p in wanted}
    packages = set()
    for folder in folders:
        while folder:
            packages.add(folder + "/__init__.py")
            folder = posixpath.dirname(folder)
    areas = {area(p) for p in wanted}
    hits = importers(source, sha, wanted, dict(code), 2 * cap) if wanted else set()

    def rank(path, is_doc):
        if path in wanted or path in packages:
            return 0
        if path in hits:
            return 1
        if posixpath.dirname(path) in folders:
            return 2
        if area(path) in areas:
            return 3
        return 5 if is_doc else 4
    ranked = sorted([((rank(e[0], False), e[0]), e, False) for e in code]
                    + [((rank(e[0], True), e[0]), e, True) for e in docs])[:cap]
    return (sorted(e for _, e, is_doc in ranked if not is_doc), sorted(e for _, e, is_doc in ranked if is_doc))


def build_commit(source, commit, config, wanted=frozenset(), previous=None, cap=None):
    """(RepoIndex, capped) for `commit` in the repository at `source` (a worktree or a bare
    repository). A commit with at most `cap` code and doc files is indexed whole, as before.
    One with more is indexed by `choose`, around the paths in `wanted`; the parses of
    `previous` (an index of the same commit) are kept, and nothing is cached on disk."""
    cap = CAP if cap is None else cap
    bare = is_bare(source)
    sha = resolve_commit(source, commit)
    code, docs, not_analysed = commit_files(source, sha, max_files=10 ** 9)
    total = len(code) + len(docs)
    if total <= cap:
        return (index_from_objects(source, sha, config) if bare
                else build_index_at(source, commit, config, use_cache=True)), False
    code, docs = choose(source, sha, code, docs, wanted, cap)
    files = code + docs
    kept = {pf.file: pf for pf in previous.parsed_files} if previous is not None else {}
    unread = [(rel, blob) for rel, blob in files if rel not in kept]
    blobs = read_blobs(source, [blob for _, blob in unread])
    not_analysed.append({"path": "", "reason": f"file cap ({cap}) reached: {total - len(files)} files outside "
                                               "the areas sessions change are not analysed"})
    meta = RepoMeta(name=os.path.basename(source.rstrip("/\\")), path=source, commit=sha, is_git=True)
    with collector.paused():                        # see orch_engine.collector
        fresh = {rel: parse_file(rel, None, text=blob_text(blobs[blob])) for rel, blob in unread}
        parsed = [kept[rel] if rel in kept else fresh[rel] for rel, _ in files]
        return RepoIndex(meta, parsed, build_graph(parsed), config, not_analysed), True


def blob_id(data):
    """git's blob id for these bytes (as git hash-object computes it, without filters)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class ParseCache:
    """ParsedFile per (posix path, blob id), least recently used first out."""

    def __init__(self, limit=4000):
        self.limit = limit
        self._items = OrderedDict()
        self.hits = self.misses = 0

    def get(self, path, data, blob=None):
        key = (path, blob or blob_id(data))
        pf = self._items.get(key)
        if pf is not None:
            self._items.move_to_end(key)
            self.hits += 1
            return pf
        self.misses += 1
        pf = parse_file(path, None, text=blob_text(data))
        self._items[key] = pf
        if len(self._items) > self.limit:
            self._items.popitem(last=False)
        return pf

    def known(self, path, blob):
        return (path, blob) in self._items

    def put(self, path, blob, pf):
        self._items[(path, blob)] = pf


class BaseIndexes:
    """Indexes of whole commits, built on one background thread and kept for the most
    recently used commits."""

    def __init__(self, data_dir, log=None, keep=6):
        self.config = Config(data_dir=data_dir, use_cache=True)
        self.state_root = os.path.dirname(os.path.abspath(data_dir))
        self.log = log or logging.getLogger("orchestraty.coordinator")
        self.keep = keep
        self._ready = OrderedDict()            # (repo key, commit) -> RepoIndex
        self._failed = {}                      # (repo key, commit) -> reason
        self._queued = set()
        self._fresh = []                       # keys finished since take_fresh()
        self._wanted = {}                      # (repo key, commit) -> paths sessions changed from it
        self._capped = {}                      # (repo key, commit) -> (paths it was built for, when): capped ones
        self.clock = time.monotonic
        self._serial = itertools.count(1)      # each index built gets the next: caches over it know it changed
        self._lock = threading.Lock()
        self._queue = queue.Queue()
        self._thread = None

    def get(self, repo_key, commit, worktree):
        """The index, or None while it is being built (the build is started if needed)."""
        key = (repo_key, commit)
        with self._lock:
            idx = self._ready.get(key)
            if idx is not None:
                self._ready.move_to_end(key)
                capped = key in self._capped
            elif key in self._failed or key in self._queued or not commit:
                return None
            else:
                self._queued.add(key)
        if idx is not None:
            if capped:
                self._rebuild_if_due(key, worktree)
            return idx
        self._queue.put((key, worktree))
        self._start()
        return None

    def want(self, repo_key, commit, worktree, paths):
        """Note the paths a session changed from `commit`: a commit with more files than the
        engine reads is indexed around them (built again when they leave its index)."""
        key = (repo_key, commit)
        if not commit or not paths:
            return
        with self._lock:
            have = self._wanted.setdefault(key, set())
            if set(paths) <= have:
                return
            have.update(paths)
        self._rebuild_if_due(key, worktree)

    def _rebuild_if_due(self, key, worktree):
        with self._lock:
            built = self._capped.get(key)
            if (built is None or key in self._queued or self._wanted.get(key, set()) <= built[0]
                    or (built[0] and self.clock() - built[1] < REBUILD_SECONDS)):   # the first area goes at once
                return
            self._queued.add(key)
        self._queue.put((key, worktree))
        self._start()

    def _start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._work, name="base-index", daemon=True)
            self._thread.start()

    def failed(self, repo_key, commit):
        with self._lock:
            return self._failed.get((repo_key, commit))

    def forget_failures(self, repo_key):
        """Let the failed builds of a repository be tried again (its shadow was fetched afresh)."""
        with self._lock:
            for key in [k for k in self._failed if k[0] == repo_key]:
                del self._failed[key]

    def take_fresh(self):
        """Keys of the indexes finished since the last call."""
        with self._lock:
            fresh, self._fresh = self._fresh, []
        return fresh

    def wait(self, timeout=None):
        """Block until every queued build is done (for tests)."""
        done = threading.Event()
        self._queue.put((None, done))
        self._start()
        return done.wait(timeout)

    def _work(self):
        while True:
            key, worktree = self._queue.get()
            if key is None:
                worktree.set()                 # a wait() marker
                continue
            with self._lock:
                wanted = frozenset(self._wanted.get(key, ()))
                previous = self._ready.get(key)
            capped = False
            try:
                if key[1].startswith("snap:"):               # a folder project's snapshot
                    from orch_engine.pipeline import build_index
                    from orchestraty.livemap import snapshots
                    idx = build_index(snapshots.tree(self.state_root, worktree, key[1]), self.config, use_cache=True,
                                      register=False)
                else:
                    idx, capped = build_commit(worktree, key[1], self.config, wanted, previous)
            except Exception as exc:          # untrusted folder, a commit gone, ...
                with self._lock:
                    if previous is None:
                        self._failed[key] = f"{type(exc).__name__}: {exc}"[:300]
                    elif key in self._capped:   # a rebuild: the index there stays, and it is tried again later
                        self._capped[key] = (self._capped[key][0], self.clock())
                    self._queued.discard(key)
                self.log.warning("no index of %s at %s: %s", worktree, key[1][:12], exc)
                continue
            idx.serial = next(self._serial)
            with self._lock:
                self._ready[key] = idx
                self._ready.move_to_end(key)
                self._queued.discard(key)
                self._fresh.append(key)
                if capped:
                    self._capped[key] = (wanted, self.clock())
                else:
                    self._capped.pop(key, None)
                while len(self._ready) > self.keep:
                    gone, _ = self._ready.popitem(last=False)
                    self._capped.pop(gone, None)
                    self._wanted.pop(gone, None)
            self.log.info("index of %s at %s ready (%d files%s)", os.path.basename(worktree), key[1][:12],
                          len(idx.parsed_files), ", capped: the areas sessions change first" if capped else "")


def overlay(base_index, changed):
    """A session's copy of the code: the base commit's parsed files, with each changed path
    replaced by its ParsedFile (or removed, for None)."""
    files = {pf.file: pf for pf in base_index.parsed_files}
    for path, pf in changed.items():
        if pf is None:
            files.pop(path, None)
        else:
            files[path] = pf
    return list(files.values())


def view(base_index, changed):
    """A session's code graph, built over its copy of the code (overlay)."""
    return build_graph(overlay(base_index, changed))
