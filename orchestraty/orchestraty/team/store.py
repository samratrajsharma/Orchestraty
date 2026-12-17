"""Where this device's records go on the team remote, and the team fetch's reading of them.

**The outbox.** This device's chain for one repository lives in the shadow, under
``refs/orch-out/<remote>/record``. Each record is one commit whose tree holds only
``record.json``, made with git's plumbing in the shadow, so it goes into the shadow's own objects
and the user's repository is never written. The commit is named by the person's handle and git
email, dated in UTC and never signed. An unchanged published record or a matching pending
commit makes no new commit. A replacement keeps only already shared history. A chain of
``team_compact_commits`` commits, or one whose root is 30 days old, starts again from a root.

**The push** goes to ``refs/orchestraty/<person>/<device>`` on the team remote, as a connection of
its own that never prompts, with a lease on a value this device fetched or pushed. There is no push
before a team fetch has read the remote. After a push, the writer checks that readers can fetch the ref.
A remote value this device never wrote means another machine writes as this device (a copied
state folder): the outbox then stops until ``orch team device --new`` gives one of them its own.

**The records branch** is the fallback for a host that refuses custom refs (it hides them, or a
hook says no): ``refs/heads/orchestraty/records``, holding ``records/<person>/<device>.json`` for
each writer, in the same JSON. A writer switches to it after its first refusal and keeps that
choice beside the shadow; readers always read both stores, the higher seq winning. Each commit
says ``orchestraty records: <person>/<device> <seq> [skip ci]``, which the usual CI systems
honour, and the branch holds no project file for one that does not. A writer that finds more
than 100 commits there starts the history again with one commit per retained record, preserving
its author. Records older than four times ``team_stale_days`` are left out.

Callers hold the shadow's lock (``locked``), which the cloud fetch shares.
"""
import hashlib
import os
import time
from collections import namedtuple
from contextlib import contextmanager

from orchestraty import gitio, remote
from orchestraty.coordinator.lock import Lock
from orchestraty.team import grammar, identity, recordfile, seal, teamfile

OUTBOX = "refs/orch-out/{}/record"
RECORDS = "refs/orch-team/{}/records"
STORE = "refs/orch-team/{}/store"
HEADS = "refs/orch-team/{}/heads"
MAX_NAMED = 100                   # teammates' branches one fetch brings
MISSING_SECONDS = 3600            # a named branch the remote does not have is asked for again after this long
PRUNE_GROWTH = 20 * 1024          # KiB the shadow's own objects grow by before they are pruned
PRUNE_OLDER = "3.days.ago"        # what nothing refers to is kept this long (a trial merge's trees: coordinator/team.py)
MAX_WALK = 1000                   # commits of the records branch read for who last changed each file
BRANCH = "refs/heads/orchestraty/records"
BRANCH_NAME = BRANCH[len("refs/heads/"):]
BRANCH_COMPACT_COMMITS = 100      # past this, a writer starts a new history for the records branch
BRANCH_TRIES = 3
LOCK_WAIT = 30
COMPACT_COMMITS = 100
COMPACT_DAYS = 30
MAX_UNANSWERED = 20               # pushes of one device's record whose answer is not known that are remembered
DAY = 86400

Sent = namedtuple("Sent", "kind detail accepted", defaults=("",))  # accepted tip when a ref push could not be confirmed
Ref = namedtuple("Ref", "person device ref commit time")           # a writer's record ref, and when it was committed
File = namedtuple("File", "person device blob size commit author time")     # a writer's file in the records branch


class Busy(Exception):
    """Another fetch or push holds the shadow's lock."""


class Clash(Exception):
    """Another machine writes records as this device."""


@contextmanager
def locked(shadow, wait=LOCK_WAIT):
    """Hold the shadow's lock, waiting at most `wait` seconds for it. Raises Busy."""
    os.makedirs(shadow.folder, exist_ok=True)
    lock = Lock(shadow.lock_path)
    deadline = time.monotonic() + wait
    while not lock.acquire():
        if time.monotonic() >= deadline:
            raise Busy("another fetch or push holds the shadow")
        time.sleep(0.2)
    try:
        yield
    finally:
        lock.release()


def clash_message(device):
    return f"another machine writes as device {device}: run orch team device --new on one of them"


def branch_push_problem(pushed):
    """The message and fix for a refused records-branch push, if one was kept."""
    if not pushed.get("branch_refused") or pushed.get("ok"):
        return None
    message = f"the remote refused the push to {BRANCH_NAME}"
    if pushed.get("error"):
        message += f" ({pushed['error']})"
    fix = f"allow pushes to {BRANCH_NAME} on the team remote, then run orch team push"
    return message, fix + ". Allow force pushes on that branch if compaction is blocked"


def head_ref(remote_name, branch):
    """Where the shadow keeps a teammate's branch: under a digest of its name. A ref by that name
    could not take the place of a folder (feat, after feat/x), and Feat/x and feat/y would share
    one folder where the file system ignores case, so that git lists one of them wrongly."""
    return f"{HEADS.format(remote_name)}/{hashlib.sha1(branch.encode('utf-8')).hexdigest()}"


def refspecs(remote_name, names=()):
    """The team fetch's refspecs: the default branch, every writer's record ref, the records
    branch and the branches `names`, each by its whole name: `feat/x*` would bring every branch
    whose name starts with feat/x, which no record named."""
    out = [f"+HEAD:refs/orch/{remote_name}/HEAD", f"+refs/orchestraty/*:{RECORDS.format(remote_name)}/*",
           f"+refs/heads/orchestraty/records*:{STORE.format(remote_name)}*"]
    return out + [f"+refs/heads/{n}:{head_ref(remote_name, n)}" for n in sorted(names)]


def fetch_records(shadow, url, remote_name, now, names=None, ssh_configured=False):
    """Fetch the remote's default branch, every writer's record ref and the branches `names`
    ({branch: the tip its record names}) into the shadow, and keep how it went in the team file.
    True when it worked. git fetches nothing at all when one of them is not on the remote: then
    the remote's branches are listed, the shadow's copies of those that are gone are deleted, and
    the rest is fetched. A branch that was not there is not asked for again within an hour, unless
    its record names another tip. --prune touches only the refspecs' own destinations: never the
    cloud fetch's refs."""
    names, kept = dict(names or {}), teamfile.read(shadow).get("missing")
    missing = {n: [tip, at] for n, (tip, at) in (kept if isinstance(kept, dict) else {}).items()
               if names.get(n) == tip and 0 <= now - at < MISSING_SECONDS}

    def fetch():
        shadow.fetch_refspecs(url, refspecs(remote_name, names.keys() - missing.keys()),
                              ssh_configured=ssh_configured)

    def attempt():
        nonlocal missing
        try:
            fetch()
        except remote.NoBranch:
            there = shadow.heads(url, ssh_configured=ssh_configured)
            missing = {n: [tip, int(now)] for n, tip in names.items() if n not in there}
            for n in missing:
                shadow.git(["update-ref", "-d", head_ref(remote_name, n)])
            fetch()

    try:
        try:
            attempt()
        except remote.ShadowBroken:
            shadow.mark_broken(now)
            attempt()
    except (remote.RemoteError, remote.ShadowBroken, gitio.GitError, OSError) as exc:
        kept = teamfile.read(shadow).get("fetch") or {}
        teamfile.update(shadow, fetch=dict(kept, at=int(now), ok=False, error=remote._clean_error(str(exc))[:300],
                                           failures=int(kept.get("failures") or 0) + 1))
        return False
    kept = teamfile.read(shadow).get("fetch") or {}
    teamfile.update(shadow, fetch=dict(kept, at=int(now), ok=True, error="", failures=0, last_ok=int(now)),
                    missing=missing)
    return True


def tidy(shadow, now):
    """Once a day, prune what no ref of the shadow reaches any more, when its own objects grew by
    20 MiB since it was last pruned: finding out what is reachable walks the whole history, the
    user's objects too. True when it pruned. For before a fetch: the records read last are still
    there then, when the next ones are compared with them. Raises gitio.GitError or
    remote.ShadowBroken when it could not; the next try is a day later all the same."""
    kept = teamfile.read(shadow).get("pruned")
    kept = kept if isinstance(kept, dict) else {}
    if not shadow.exists() or 0 <= now - kept.get("at", -DAY) < DAY:
        return False
    size = shadow.size()
    before = min(size, kept.get("size", 0))               # less: the shadow was made afresh
    teamfile.update(shadow, pruned={"at": int(now), "size": before})
    if size - before < PRUNE_GROWTH:
        return False
    shadow.prune(PRUNE_OLDER)
    teamfile.update(shadow, pruned={"at": int(now), "size": shadow.size()})
    return True


def read_writers(shadow, remote_name):
    """[Ref] of the writers' record refs the last fetch brought, sorted. A ref there of any other
    depth, or whose person or device no writer could have, is not read at all."""
    if not shadow.exists():
        return []
    prefix = RECORDS.format(remote_name) + "/"
    rc, out = shadow.git(["for-each-ref", "--format=%(refname) %(objectname) %(committerdate:unix)", prefix])
    found = []
    for line in out.splitlines() if rc == 0 else []:
        ref, commit, time_ = line.split(" ")
        parts = ref[len(prefix):].split("/")
        if len(parts) == 2 and grammar.person(parts[0]) and grammar.device(parts[1]):
            found.append(Ref(parts[0], parts[1], ref, commit, int(time_) if time_.isdigit() else 0))
    return sorted(found)


def drop_unnamed(shadow, remote_name, names):
    """Delete the shadow's copies of the teammates' branches that no record names any more."""
    rc, out = shadow.git(["for-each-ref", "--format=%(refname)", HEADS.format(remote_name) + "/"]) \
        if shadow.exists() else (1, "")
    for ref in set(out.split() if rc == 0 else []) - {head_ref(remote_name, n) for n in names}:
        shadow.git(["update-ref", "-d", ref])


def branch_writers(shadow, remote_name):
    """[File] of the records in the records branch as last fetched, sorted: each file
    records/<person>/<device>.json with the commit that last changed it. A file of any other
    place or name is left out. No record is read."""
    tip = _rev(shadow, STORE.format(remote_name))
    if not tip:
        return []
    rc, out = shadow.git(["ls-tree", "-r", "-l", "-z", tip, "--", "records/"])
    changed, found = _last_changes(shadow, tip) if rc == 0 else {}, []
    for entry in out.split("\0") if rc == 0 else []:
        meta, tab, path = entry.partition("\t")
        fields, parts = meta.split(), path.split("/")
        if tab and len(fields) == 4 and fields[:2] == ["100644", "blob"] and _record_path(path):
            commit, author, when = changed.get(path, ("", "", 0))
            found.append(File(parts[1], parts[2][:-len(".json")], fields[2], int(fields[3]), commit, author, when))
    return sorted(found)


def _last_changes(shadow, tip):
    """{path: (commit, author email, time)} of the commit that last changed each file of the
    records branch, from one walk of its newest MAX_WALK commits."""
    rc, out = shadow.git(["log", "--first-parent", "-m", f"--max-count={MAX_WALK}", "--name-only",
                          "--format=%x01%H %ct %ae", tip])
    changed, commit = {}, None
    for line in out.splitlines() if rc == 0 else []:
        if line.startswith("\x01"):
            sha, when, author = line[1:].split(" ", 2)
            commit = (sha, author, int(when) if when.isdigit() else 0)
        elif line and commit is not None:
            changed.setdefault(line, commit)
    return changed


def read_file(shadow, remote_name, file, budget):
    """The admit.Tip of one File of branch_writers: its record's bytes, under the commit that last
    changed it; none, and why, when it is over 256 KiB or over `budget` bytes."""
    from orchestraty.team.admit import Tip
    commit, author = file.commit, file.author
    if not commit:                                       # changed before the commits branch_writers walked
        path = f"records/{file.person}/{file.device}.json"
        rc, log = shadow.git(["log", "-1", "--format=%H %ae", STORE.format(remote_name), "--", path])
        commit, _, author = log.strip().partition(" ") if rc == 0 else ("", "", "")
    if file.size > recordfile.MAX_BYTES:
        return Tip(commit, author, None, "too-large")
    if file.size > budget:
        return Tip(commit, author, None, "cap:bytes")
    rc, data = shadow.git(["cat-file", "blob", file.blob], raw=True)
    return Tip(commit, author, data, "") if rc == 0 else Tip(commit, author, None, "not-a-record")


def _rev(shadow, ref):
    if not shadow.exists():
        return ""
    rc, out = shadow.git(["rev-parse", "--verify", "--quiet", ref + "^{commit}"])
    return out.strip() if rc == 0 else ""


def _author(person, email, written):
    """Both stores write the same checked identity and UTC time into the commit."""
    if not grammar.person(person) or not identity.shareable_email(email):
        raise seal.SealError(identity.UNSAFE_EMAIL)
    stamp = f"{written} +0000"
    return {"GIT_AUTHOR_NAME": person, "GIT_COMMITTER_NAME": person, "GIT_AUTHOR_EMAIL": email,
            "GIT_COMMITTER_EMAIL": email, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}


def _file_record(shadow, name):
    """The record in the file git names `<commit>:<path>`, None for no file or no record of this format."""
    rc, data = shadow.git(["cat-file", "blob", name], raw=True)
    return _parsed(data) if rc == 0 else None


def _unanswered(kept):
    """The last record commits pushed to this device's ref with no answer that they landed."""
    commits = kept.get("unanswered")
    return [c for c in commits if grammar.sha(c)][1 - MAX_UNANSWERED:] if isinstance(commits, list) else []


def _parsed(data):
    try:
        return recordfile.parse_structure(data).record
    except recordfile.Refused:
        return None


def _record_path(path):
    parts = path.split("/")
    return (len(parts) == 3 and parts[0] == "records" and grammar.person(parts[1])
            and parts[2].endswith(".json") and grammar.device(parts[2][:-len(".json")]))


class BranchStore:
    """This device's record in the records branch, for a host that refuses custom refs."""

    def __init__(self, shadow, remote_name, person, device, email):
        self.shadow, self.remote_name = shadow, remote_name
        self.person, self.device, self.email = person, device, email
        self.seen = STORE.format(remote_name)          # the branch's tip at the last fetch
        self.path = f"records/{person}/{device}.json"

    def push(self, url, data, record, now, stale_days, ssh_configured=False):
        """Write the record's bytes as this writer's file on the branch and push it with a lease
        on the tip it was built on: a writer that pushed meanwhile makes it fetch and build again,
        at most three times. Returns a Sent (pushed, unchanged, stale, refused, denied, failed, or
        held: another machine wrote a record as this device that teammates would go on reading)."""
        try:
            seal.verify(data)
            names = _author(self.person, self.email, record.written)
            if (record.person, record.device) != (self.person, self.device) or recordfile.dumps(record) != data:
                raise seal.SealError("the record does not match the writer and the sealed bytes")
        except (seal.SealError, ValueError):
            return Sent("held", "the records branch write did not pass the outgoing checks")
        result = None
        for _ in range(BRANCH_TRIES):
            if not self._fetch_branch(url, ssh_configured):
                return Sent("failed", "the records branch could not be fetched")
            tip = _rev(self.shadow, self.seen)
            if tip and not self._record_tree(tip):
                return Sent("held", "the records branch contains files other than team records")
            if self._clashes(tip, data, record.seq):
                teamfile.update(self.shadow, clash={"device": self.device, "at": int(now)})
                return Sent("held", clash_message(self.device))
            commit = self._commit(tip, data, record, now, stale_days, names)
            result = self.shadow.push(url, commit, BRANCH, tip, ssh_configured=ssh_configured)
            if result.kind in ("new", "fast-forward", "forced", "up to date"):
                self.shadow.git(["update-ref", self.seen, commit])
                return Sent("pushed", "")
            if result.kind != "stale":
                return Sent(result.kind if result.kind in ("refused", "denied") else "failed", result.detail)
        return Sent("stale", result.detail if result else "")

    def forget(self, url, now, ssh_configured=False):
        """Take this writer's file out of the records branch, with a lease on the tip it was taken
        from (a writer that pushed meanwhile makes it fetch and try again, at most three times).
        Returns "removed", "absent" (not there), or why it was not taken out. Earlier commits keep
        it until the branch next compacts, as an unreferenced object stays until the host's gc."""
        result = None
        for _ in range(BRANCH_TRIES):
            if not self._fetch_branch(url, ssh_configured):
                return "the records branch could not be fetched"
            tip = _rev(self.shadow, self.seen)
            if not tip or self.shadow.git(["cat-file", "-e", f"{tip}:{self.path}"])[0] != 0:
                return "absent"
            if not self._record_tree(tip):
                return "the records branch contains files other than team records"
            email = self.email
            if not identity.shareable_email(email):    # the address already on its earlier commits
                email = self._out(["log", "-1", "--format=%ae", tip, "--", self.path])
            try:
                names = _author(self.person, email, now)
            except seal.SealError as exc:
                return str(exc)
            commit = self._without(tip, names)
            result = self.shadow.push(url, commit, BRANCH, tip, ssh_configured=ssh_configured)
            if result.kind in ("new", "fast-forward", "forced", "up to date"):
                self.shadow.git(["update-ref", self.seen, commit])
                return "removed"
            if result.kind != "stale":
                return f"{result.kind} ({result.detail})"
        return f"stale ({result.detail if result else ''})"

    def _without(self, tip, names):
        index = os.path.join(self.shadow.path, "orchestraty-records.index")
        env = {"GIT_INDEX_FILE": index}
        try:
            os.remove(index)
        except FileNotFoundError:
            pass
        try:
            self._out(["read-tree", tip], env=env)
            removal = f"0 {'0' * 40}\t{self.path}\n".encode()     # mode 0 takes the entry out
            self._out(["update-index", "--index-info"], env=env, data=removal)
            tree = self._out(["write-tree"], env=env)
            message = f"orchestraty records: {self.person}/{self.device} removed [skip ci]"
            return self._out(["commit-tree", "--no-gpg-sign", tree, "-p", tip, "-m", message], env=names)
        finally:
            if os.path.exists(index):
                os.remove(index)

    def _fetch_branch(self, url, ssh_configured):
        try:
            self.shadow.fetch_refspecs(url, [f"+{BRANCH}*:{self.seen}*"], ssh_configured=ssh_configured)
        except (remote.RemoteError, remote.ShadowBroken, gitio.GitError, OSError):
            return False
        return True

    def _clashes(self, tip, data, seq):
        """Whether this device's file on the branch is a record it never wrote: its records only go
        up in seq, so another one at the same seq or a higher one came from another machine. Written
        over, it would stay what teammates read last, and they would drop this device's own."""
        rc, there = self.shadow.git(["cat-file", "blob", f"{tip}:{self.path}"], raw=True) if tip else (1, b"")
        record = _parsed(there) if rc == 0 and there != data else None
        return record is not None and record.seq >= seq

    def _record_tree(self, tip):
        rc, listing = self.shadow.git(["ls-tree", "-r", "-z", tip])
        return rc == 0 and all(e.startswith("100644 blob ") and _record_path(e.partition("\t")[2])
                               for e in listing.split("\0") if e)

    def _commit(self, tip, data, record, now, stale_days, names):
        """Add this writer's file, keeping one commit per fresh record if compacting."""
        blob = self._out(["hash-object", "-w", "--stdin"], data=data)
        index = os.path.join(self.shadow.path, "orchestraty-records.index")
        env = {"GIT_INDEX_FILE": index}
        try:
            os.remove(index)
        except FileNotFoundError:
            pass
        try:
            limit = BRANCH_COMPACT_COMMITS + 1
            compact = bool(tip) and int(self._out(["rev-list", "--count", f"--max-count={limit}", tip])) == limit
            parent = "" if compact else tip
            self._out(["read-tree", parent or "--empty"], env=env)
            if compact:
                committer = {key: value for key, value in names.items() if key.startswith("GIT_COMMITTER_")}
                for path, kept, old, author in self._fresh(tip, now - 4 * stale_days * DAY):
                    # Readers get the author from the last commit changing this path.
                    parent = self._append(parent, path, kept, old, env, dict(author, **committer))
            return self._append(parent, self.path, blob, record, env, names)
        finally:
            if os.path.exists(index):
                os.remove(index)

    def _append(self, parent, path, blob, record, env, names):
        self._out(["update-index", "--add", "--cacheinfo", f"100644,{blob},{path}"], env=env)
        tree = self._out(["write-tree"], env=env)
        message = f"orchestraty records: {record.person}/{record.device} {record.seq} [skip ci]"
        return self._out(["commit-tree", "--no-gpg-sign", tree] + (["-p", parent] if parent else [])
                         + ["-m", message], env=names)

    def _fresh(self, tip, since):
        """The existing checked records and their authors that compaction can keep."""
        rc, out = self.shadow.git(["ls-tree", "-r", "-l", "-z", tip, "--", "records/"])
        for entry in out.split("\0") if rc == 0 else []:
            meta, tab, path = entry.partition("\t")
            fields = meta.split()
            if not tab or len(fields) != 4 or path == self.path or int(fields[3]) > recordfile.MAX_BYTES:
                continue
            rc, data = self.shadow.git(["cat-file", "blob", fields[2]], raw=True)
            if rc != 0:
                continue
            try:
                record = recordfile.parse_structure(data).record
                if record.written < since or path != f"records/{record.person}/{record.device}.json":
                    continue
                seal.verify(data)
                email = self._out(["log", "-1", "--format=%ae", tip, "--", path])
                names = _author(record.person, email, record.written)
            except (recordfile.Refused, seal.SealError):
                continue
            yield path, fields[2], record, names

    def _out(self, args, env=None, data=None):
        rc, out = self.shadow.git(args, env=env, data=data)
        if rc != 0:
            raise gitio.GitError(f"git {args[0]} failed in the shadow")
        return out.strip()


class Outbox:
    """This device's record chain for one repository and remote, in the shadow."""

    def __init__(self, shadow, remote_name, person, device, email):
        self.shadow, self.remote_name = shadow, remote_name
        self.person, self.device, self.email = person, device, email
        self.ref = OUTBOX.format(remote_name)
        self.dst = f"refs/orchestraty/{person}/{device}"
        self.seen = f"{RECORDS.format(remote_name)}/{person}/{device}"   # the remote's value at the last fetch

    # reading
    def tip(self):
        """This device's last record commit, "" before the first."""
        return self._commit(self.ref)

    def remote_tip(self):
        """The commit the remote had under this device's ref at the last fetch or push, "" for none."""
        return self._commit(self.seen)

    def parent(self):
        """The commit the next record goes on: this device's tip, when the remote has it or an
        older commit of its chain (or nothing); the remote's, when this device's chain was lost;
        none at first. Raises Clash, and keeps it, when the remote holds a record this device
        never wrote."""
        tip, there = self.tip(), self.remote_tip()
        if not there:
            return tip
        if not tip:
            return there
        kept = teamfile.read(self.shadow)
        # The older custom ref can stay on the host while the fallback outbox compacts. A push whose
        # answer was lost can have landed, and the record written after it does not go on it.
        own = [tip, kept.get("last_pushed"), kept.get("last_ref_pushed"), *_unanswered(kept)]
        if there in own or self._ancestor(there, tip):
            return tip
        teamfile.update(self.shadow, clash={"device": self.device, "at": int(time.time())})
        raise Clash(clash_message(self.device))

    def next_seq(self):
        """The seq the next record has: one more than the last this device wrote, 1 at first."""
        try:
            parent = self.parent()
        except Clash:
            parent = self.tip()
        return self._last_seq(parent) + 1

    def _last_seq(self, parent):
        """The highest seq known of this device's records: the parent's, the last one written here,
        and, when the chain is lost, its file's on the records branch. A teammate drops a record at
        or below the last seq it read, so a chain made anew must not start again at 1."""
        kept = teamfile.read(self.shadow).get("seq")
        known = [self._seq(parent), kept if grammar.seq(kept) else 0]
        branch = "" if parent else _rev(self.shadow, STORE.format(self.remote_name))
        there = _file_record(self.shadow, f"{branch}:records/{self.person}/{self.device}.json") if branch else None
        return max(known + [there.seq if there is not None else 0])

    def clashed(self):
        kept = teamfile.read(self.shadow).get("clash") or {}
        return kept.get("device") == self.device

    # writing
    def write(self, sealed, now, compact_commits=COMPACT_COMMITS):
        """Write a sealed record as the outbox's next commit. Reuse a published or matching
        pending commit when only `written` and `seq` differ. Raises seal.SealError, Clash, or
        gitio.GitError."""
        if sealed.data is None:
            raise seal.SealError(f"the record is held back: {sealed.held}")
        seal.verify(sealed.data)
        record = recordfile.parse_structure(sealed.data).record
        if (record.person, record.device) != (self.person, self.device):
            raise seal.SealError("the record names another writer")
        env = _author(self.person, self.email, record.written)
        self.shadow.ensure()
        previous = self.parent()
        before = self._record(previous) if previous else None
        parent = self._published()
        if before is not None and recordfile.content_key(before) == recordfile.content_key(record):
            if previous == parent or self._pending_matches(previous, parent, before):
                return None
        expected_seq = self._last_seq(previous) + 1
        if record.seq != expected_seq:
            raise seal.SealError(f"the record's seq is {record.seq}, not the next one ({expected_seq})")
        compact = bool(parent) and self._compaction_due(parent, now, compact_commits)
        blob = self._out(["hash-object", "-w", "--stdin"], data=sealed.data)
        tree = self._out(["mktree"], data=f"100644 blob {blob}\trecord.json\n".encode("ascii"))
        message = f"orchestraty record {record.seq}" + (" (compacted)" if compact else "")
        commit = self._out(["commit-tree", "--no-gpg-sign", tree] + (["-p", parent] if parent and not compact else [])
                           + ["-m", message], env=env)
        self._out(["update-ref", self.ref, commit])
        teamfile.update(self.shadow, seq=record.seq)
        return commit

    def _published(self):
        """Only an already shared record can be an ancestor of another outgoing record."""
        kept = teamfile.read(self.shadow)
        sent = kept.get("last_pushed")
        if kept.get("store") == "branch" and grammar.sha(sent):
            tip = self._commit(sent)
            record = self._record(tip) if tip else None
            if record is not None and (record.person, record.device) == (self.person, self.device):
                return tip
        return self.remote_tip()

    def _pending_matches(self, tip, published, record):
        """Reuse a pending write only if its parent, commit envelope and bytes are safe to send."""
        rc, raw = self.shadow.git(["cat-file", "commit", tip], raw=True)
        header, _, message = raw.partition(b"\n\n")
        tree, _, fields = header.partition(b"\n")
        who = f"{self.person} <{self.email}> {record.written} +0000".encode("ascii")
        own = b"author " + who + b"\ncommitter " + who
        subject = f"orchestraty record {record.seq}".encode("ascii")
        if (rc != 0 or not tree.startswith(b"tree ") or fields not in (own, b"parent " + published.encode() + b"\n" + own)
                or message not in (subject + b"\n", subject + b" (compacted)\n")):
            return False
        rc, listing = self.shadow.git(["ls-tree", "-z", tip])
        if rc != 0 or not listing.startswith("100644 blob ") or listing.partition("\t")[2] != "record.json\0":
            return False
        rc, data = self.shadow.git(["cat-file", "blob", f"{tip}:record.json"], raw=True)
        try:
            return rc == 0 and data == recordfile.dumps(record)
        except ValueError:
            return False

    def push(self, url, now=None, ssh_configured=False, read_url=None):
        """Push the outbox's tip to the remote with a lease. Returns a Sent: pushed, unchanged
        (the remote had it), stale (the remote's ref was not what the last fetch read: tried once
        more after reading it again), refused (the remote rejects or hides the ref, or denies the push),
        failed (no answer about the ref) or held (no team fetch yet, or another machine writes as this
        device)."""
        kept = teamfile.read(self.shadow)
        if not (kept.get("fetch") or {}).get("last_ok"):
            return Sent("held", "no team fetch has read the remote yet")
        if self.clashed():
            return Sent("held", clash_message(self.device))
        tip = self.tip()
        if not tip:
            return Sent("unchanged", "nothing written yet")
        teamfile.update(self.shadow, unanswered=[c for c in _unanswered(kept) if c != tip] + [tip])
        accepted = kept.get("last_ref_pushed")
        expected = self.remote_tip() or (accepted if grammar.sha(accepted) else "")
        for _ in range(2):
            result = self.shadow.push(url, self.ref, self.dst, expected, ssh_configured=ssh_configured)
            if result.kind in ("new", "fast-forward", "forced", "up to date"):
                kind = "unchanged" if result.kind == "up to date" else "pushed"
                return self._pushed(tip, kind, read_url or url, ssh_configured)
            if result.kind != "stale":
                return Sent("refused" if result.kind in ("refused", "denied") else "failed", result.detail)
            if not self._fetch_own(url, ssh_configured):
                return Sent("failed", "the record ref could not be read after a stale lease")
            try:
                self.parent()
            except Clash as exc:
                return Sent("stale", str(exc))
            # A host can hide an existing ref from pushes while fetches still see it.
            # An absence lease lets that host report the refusal without replacing the ref.
            fetched = self.remote_tip()
            expected = "" if fetched == expected else fetched
        return Sent("stale", result.detail)

    # plumbing
    def _pushed(self, tip, kind, url, ssh_configured):
        """Check the pushed ref from the reader's side and remember the accepted tip."""
        read = self._fetch_own(url, ssh_configured)
        seen = self.remote_tip() if read else ""
        if seen == tip:
            teamfile.update(self.shadow, store="ref", last_pushed=tip, last_ref_pushed=tip, unanswered=[])
            return Sent(kind, "")
        if not read:
            return Sent("failed", "the pushed record ref could not be read", tip)
        if not seen:
            return Sent("refused", "the pushed record ref was not advertised", tip)
        return Sent("stale", "the record ref changed after the push", tip)

    def _fetch_own(self, url, ssh_configured):
        try:
            self.shadow.fetch_refspecs(url, [f"+{self.dst}*:{self.seen}*"], ssh_configured=ssh_configured)
        except (remote.RemoteError, remote.ShadowBroken, gitio.GitError, OSError):
            return False
        return True

    def _compaction_due(self, parent, now, compact_commits):
        """Whether the chain ending at `parent` is long enough, or its root old enough, to start
        again: one git call, the commits' times newest first (the root's is the last)."""
        times = self._out(["log", "--format=%ct", f"--max-count={compact_commits}", parent]).split()
        if len(times) >= compact_commits:
            return True
        return bool(times) and int(times[-1]) < now - COMPACT_DAYS * DAY

    def _commit(self, ref):
        if not self.shadow.exists():
            return ""
        rc, out = self.shadow.git(["rev-parse", "--verify", "--quiet", ref + "^{commit}"])
        return out.strip() if rc == 0 else ""

    def _ancestor(self, older, newer):
        rc, _ = self.shadow.git(["merge-base", "--is-ancestor", older, newer])
        return rc == 0

    def _record(self, commit):
        return _file_record(self.shadow, f"{commit}:record.json")

    def _seq(self, commit):
        record = self._record(commit) if commit else None
        return record.seq if record is not None else 0

    def _out(self, args, env=None, data=None):
        rc, out = self.shadow.git(args, env=env, data=data)
        if rc != 0:
            raise gitio.GitError(f"git {args[0]} failed in the shadow")
        return out.strip()
