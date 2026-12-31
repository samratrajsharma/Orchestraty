"""Team sync's part of the coordinator: the record goes with the user's own push, and teammates'
records are read from the remote every few minutes.

On the level-0 timer, and every step for two minutes after git's pre-push hook ran, the
coordinator looks for the user's push in git's reflog (``pushwatch``). A push sets this device's
record push 3 seconds later, so a ``git push --all`` can finish; each further push moves it on.
The push then runs on a thread of its own, under the shadow's lock (waiting at most 30 seconds):
the record is sealed, checked again, written to the outbox and pushed with a lease. Nothing
new, and a remote that has it already, sends nothing. What each push came to goes back to the
coordinator, which keeps it in the record (``team_sent``, and ``team_withheld`` for what was
withheld). At most one record commit goes per user push; the record is never written on a
change of the live map.

The team fetch runs on a thread too, at the coordinator's start, every ``team_fetch_minutes``
(a fifth more or less, so teammates' coordinators do not fetch in step), right after this
device's own push, and only while the coordinator runs. It brings every writer's record ref and
the branches records name; when it finds names it did not bring, it fetches those at once. A
failed fetch keeps what was read and waits twice as long each time, up to an hour. Reading,
which needs no network, takes each record through the incoming gate (only when its tip
changed) and keeps every writer in ``team_writers``; this device's own record is skipped.
"""
import json
import queue
import random
import threading
from collections import namedtuple

from orchestraty import config, feedback, gitio, remote, team
from orchestraty.team import admit, commands, identity, people, probe, pushwatch, recordfile, seal, store, teamfile, view
from orchestraty.team import commits as teamcommits

NS = 1_000_000_000
PUSH_SETTLE_SECONDS = 3             # after a push, before the record goes: git push --all may go on
ARM_SECONDS = 120                   # after the pre-push hook's line, the reflog is read every step this long
PUSH_RETRY_SECONDS = 30            # a failed send (or one an error stopped) goes again after this long,
                                   # doubled each failure in a row
JITTER = 0.2                        # each fetch interval is a fifth longer or shorter, at random
MAX_BACKOFF_SECONDS = 3600
SENT = "team-sent"                  # orch team push's line in orch's own spool
MAX_WITHHELD = 1000                 # items one such line carries

Outcome = namedtuple("Outcome", "common_dir remote store ts seq commit size sessions result withheld")


def tell(state, o):
    """Append what a record push by hand came to, for the coordinator, the record's only writer, to
    keep as it keeps its own (team_sent)."""
    feedback.append_line(state, SENT, o.ts / NS, at=o.ts, common_dir=o.common_dir, remote=o.remote, store=o.store,
                         seq=o.seq, commit=o.commit, bytes=o.size, sessions=o.sessions, result=o.result,
                         withheld=[list(w) for w in o.withheld[:MAX_WITHHELD]])


def told(line):
    """The Outcome one such line carries, checked, or None for a line of any other shape."""
    texts = [line.get(key) for key in ("common_dir", "remote", "store", "commit", "result")]
    numbers = [line.get(key) for key in ("at", "seq", "bytes", "sessions")]
    withheld = line.get("withheld")
    if not all(isinstance(t, str) and len(t) <= 4096 for t in texts) or not texts[0] or texts[2] not in ("ref", "branch"):
        return None
    if not all(isinstance(n, int) and not isinstance(n, bool) and 0 <= n < 2 ** 63 for n in numbers):
        return None
    if not isinstance(withheld, list) or len(withheld) > MAX_WITHHELD or not all(
            isinstance(w, list) and len(w) == 3 and all(isinstance(t, str) and len(t) <= 200 for t in w) for w in withheld):
        return None
    common_dir, remote_name, where, commit, result = texts
    at, seq, size, sessions = numbers
    return Outcome(common_dir, remote_name, where, at, seq, commit, size, sessions, result,
                   tuple(seal.Withheld(*w) for w in withheld))


def send(state, common_dir, now, now_ns, retry_ref=False):
    """Seal, write and push this device's record of a repository now, under the shadow's lock.
    An Outcome, or None when there was nothing to send (team sync off here, or nothing new
    and the remote has it). A manual push can retry custom refs even with the same record.
    Raises store.Busy when another fetch or push holds the shadow."""
    cfg = config.load(state)
    chosen = team.settings(cfg, common_dir)
    if not chosen["on"]:
        return None
    shadow = remote.Shadow(state, common_dir)

    def outcome(result, sealed=None, commit=""):
        rec = sealed.record if sealed is not None else None
        return Outcome(common_dir, chosen["remote"], teamfile.read(shadow).get("store") or "ref", now_ns,
                       rec.seq if rec else 0, commit, len(sealed.data) if sealed is not None and sealed.data else 0,
                       len(rec.sessions) if rec else 0, result, tuple(sealed.withheld) if sealed is not None else ())

    with store.locked(shadow):
        try:
            email = identity.my_email(common_dir)
            sealed = commands.sealed_now(state, common_dir, now, email=email)
        except (commands.Refused, identity.NoEmail) as exc:
            return outcome(f"held: {exc}")
        if sealed.data is None:
            return outcome(f"held: {sealed.held}", sealed)
        outbox = store.Outbox(shadow, chosen["remote"], sealed.record.person, sealed.record.device, email)
        try:
            commit = outbox.write(sealed, now, cfg["team_compact_commits"])
        except (store.Clash, seal.SealError) as exc:
            return outcome(f"held: {exc}", sealed)
        tip = commit or outbox.tip()
        kept = teamfile.read(shadow)
        already_sent = commit is None and tip == kept.get("last_pushed")
        if not tip or (already_sent and not (retry_ref and kept.get("store") == "branch")):
            return None                                  # nothing new, and the remote has it
        if commit is None:
            # Reusing an outbox commit keeps its original sequence and bytes.
            rc, data = shadow.git(["cat-file", "blob", f"{tip}:record.json"], raw=True)
            try:
                record = recordfile.parse_structure(data).record if rc == 0 else None
            except recordfile.Refused:
                record = None
            if record is None:
                return outcome("failed: the outbox's last record cannot be read", sealed, tip)
            sealed = sealed._replace(data=data, record=record)
        try:
            url = remote.push_url(common_dir, chosen["remote"])
            read_url = remote.remote_url(common_dir, chosen["remote"])
        except remote.RemoteError as exc:
            return outcome(f"failed: {exc}", sealed, tip)
        ssh = remote._ssh_configured(common_dir)
        sent = outbox.push(url, now, ssh, read_url=read_url)
        updates = {"last_ref_pushed": sent.accepted} if sent.accepted else {}
        if sent.kind == "refused":
            if already_sent:
                if updates:
                    teamfile.update(shadow, **updates)
                return None                              # the fallback already holds this record
            last_ref = sent.accepted or outbox.remote_tip() or kept.get("last_ref_pushed")
            updates.update(store="branch", last_ref_pushed=last_ref)
            branch = store.BranchStore(shadow, chosen["remote"], sealed.record.person, sealed.record.device, email)
            sent = branch.push(url, sealed.data, sealed.record, now, cfg["team_stale_days"], ssh)
            if sent.kind in ("pushed", "unchanged"):
                updates["last_pushed"] = tip
            elif sent.kind == "denied":                  # a branch too: the host takes no push now, whatever the ref
                sent = sent._replace(kind="failed")
                updates.pop("store")
        kept = teamfile.read(shadow).get("push") or {}
        ok = sent.kind in ("pushed", "unchanged")
        pushed = {"at": int(now), "ok": ok, "error": "" if ok else sent.detail[:300],
                  "failures": 0 if ok else int(kept.get("failures") or 0) + 1}
        if updates.get("store") == "branch" and sent.kind == "refused":
            pushed["branch_refused"] = True
        teamfile.update(shadow, push=pushed, **updates)
        result = sent.kind if ok or not sent.detail else f"{sent.kind}: {sent.detail}"
        return outcome(result, sealed, tip)


def _admitted_before(row):
    """What a row keeps that judges no record this time (ignored, or gone): the store and commit of
    the record admitted last, no commit when the one before it was dropped."""
    return {"store": row["store"], "commit_id": row["commit_id"] if row["verdict"] != "dropped" else ""}


def _seq(tip):
    """The seq a tip's record says, 0 for one that cannot be read."""
    try:
        return recordfile.parse_structure(tip.blob).record.seq if tip.blob is not None else 0
    except recordfile.Refused:
        return 0


def _previous_seq(shadow, person, device, tip, transport, previous):
    """The sequence to beat, unless Git still holds the exact record we already admitted. A writer
    ignored past one read's limits, or gone for a while, keeps naming the record admitted before it,
    if any (see records); its commit counts with that record's seq only, as 0.3.0 kept there a tip
    it had not read."""
    seq = previous["seq"]
    if previous["verdict"] != "admitted" and not (previous["verdict"] in ("ignored", "gone") and previous["commit_id"]):
        return seq
    if tip.commit == previous["commit_id"] and (previous["verdict"] == "admitted" or _seq(tip) == seq):
        return 0
    if "branch" in (transport, previous["store"]) and _seq(tip) == seq and previous["commit_id"]:
        # Compaction and a return to custom refs can change the commit while keeping its record.
        path = f"records/{person}/{device}.json" if previous["store"] == "branch" else "record.json"
        try:
            rc, old = shadow.git(["cat-file", "blob", f"{previous['commit_id']}:{path}"], raw=True)
        except (gitio.GitError, remote.ShadowBroken):
            return seq
        if rc == 0 and old == tip.blob:
            return 0
    return seq


def read_in_turn(shadow, remote_name, refs, files, folks, effective, now):
    """({(person, device): its Tip}, {(person, device): "ref" or "branch"}) of the writers one fetch
    brought: their record refs (store.read_writers) and their files in the records branch
    (store.branch_writers). One in both counts once, its higher seq winning. At most 64 writers
    and 4 MiB are read, in admit.reading_order."""
    refs, files = {(r.person, r.device): r for r in refs}, {(f.person, f.device): f for f in files}
    times = {key: max(w[key].time for w in (refs, files) if key in w) for key in refs.keys() | files.keys()}
    tips, stores, writers, budget = {}, {}, admit.MAX_WRITERS, admit.MAX_FETCH_BYTES
    for key in admit.reading_order(times, folks, now):
        ref, file = refs.get(key), files.get(key)
        stores[key] = "ref" if ref is not None else "branch"
        if not admit.could_admit(key[0], folks, effective):
            tips[key] = admit.Tip("", "", None, "unlisted")
            continue
        if not writers:
            tips[key] = admit.Tip("", "", None, "cap:writers")
            continue
        writers -= 1
        if ref is not None:
            tips[key] = admit.read_tip(shadow, ref.ref, budget)
            budget -= len(tips[key].blob or b"")
        if file is not None:
            tip = store.read_file(shadow, remote_name, file, budget)
            budget -= len(tip.blob or b"")
            if ref is None or _seq(tip) > _seq(tips[key]):
                tips[key], stores[key] = tip, "branch"
    return tips, stores


def retry_seconds(failures):
    """How long a failed send waits before it goes again: 30 seconds, doubled for each failure in a
    row before it, at most an hour, so a device offline for a day tries some thirty times."""
    failures = failures if isinstance(failures, int) and failures > 0 else 1
    return min(PUSH_RETRY_SECONDS * 2 ** min(failures - 1, 20), MAX_BACKOFF_SECONDS)


class TeamSync:
    """Team sync's work for the coordinator: each repository's push watch, and this device's
    record push on a thread once the user pushed. Made only once a repository has team sync on,
    so a solo user's coordinator never has one."""

    def __init__(self, state, log, now_ns):
        self.state, self.log, self.now_ns = state, log, now_ns
        self._watches = {}              # common_dir -> PushWatch
        self._due = {}                  # common_dir -> when (ns) this device's record goes
        self._armed = {}                # common_dir -> until when (ns) the reflog is read every step
        self._threads = {}              # (what, common_dir) -> its thread
        self._outcomes = queue.Queue()
        self._started = set()           # repositories whose first team fetch this coordinator made
        self._fetch_now = set()         # repositories whose team fetch is due at once
        self._errors = {}               # common_dir -> record pushes an error stopped, in a row
        self._names = {}                # common_dir -> {branch the last admitted records name: the tip they say}
        self._gates = {}                # common_dir -> (key, people, effective, me, device)
        self._read = {}                 # common_dir -> (what was read, [(person, device, Tip, Admitted)])
        self._stores = {}               # common_dir -> {(person, device): "ref" or "branch"}
        self.fetched = set()            # repositories whose fetch finished since the coordinator looked

    def arm(self, common_dir, now):
        """git's pre-push hook ran: read the reflog every step for a while."""
        self._armed[common_dir] = now + ARM_SECONDS * NS

    def look(self, common_dir, remote_name, now):
        """Look for the user's push to the team remote. One found sets the record push 3 s on."""
        watch = self._watches.get(common_dir)
        if watch is None or watch.remote != remote_name:
            watch = pushwatch.PushWatch(remote.Shadow(self.state, common_dir), common_dir, remote_name)
            self._watches[common_dir] = watch
        try:
            pushed = watch.check()
        except OSError as exc:
            self.log.warning("the reflog of %s, or its team file, could not be read: %s", common_dir, exc)
            return False
        if pushed:
            self._due[common_dir] = now + PUSH_SETTLE_SECONDS * NS
            self.log.info("a push to %s from %s: its record goes in %d s", remote_name, common_dir,
                          PUSH_SETTLE_SECONDS)
        return pushed

    def tick(self, repos, now):
        """Every step: read the reflog of the repositories armed, and push where due. `repos`
        is {common_dir: remote name} of those with team sync on."""
        for common_dir, until in list(self._armed.items()):
            if until < now or common_dir not in repos:
                del self._armed[common_dir]
            else:
                self.look(common_dir, repos[common_dir], now)
        for common_dir in list(self._due):
            if common_dir not in repos:
                del self._due[common_dir]
            else:
                self.push_if_due(common_dir, now)

    def push_if_due(self, common_dir, now):
        """Start the record push on its thread when it is due and none is running."""
        due = self._due.get(common_dir)
        if due is None or now < due or self._running("push", common_dir):
            return False
        del self._due[common_dir]
        thread = threading.Thread(target=self._push, args=(common_dir, now), name="team-push", daemon=True)
        self._threads[("push", common_dir)] = thread
        thread.start()
        return True

    def _push(self, common_dir, now):
        try:
            outcome = send(self.state, common_dir, now / NS, now)
        except store.Busy:
            self._due.setdefault(common_dir, self.now_ns() + PUSH_RETRY_SECONDS * NS)
            return
        except Exception:                                    # never let a push take the coordinator down
            self.log.exception("sending the team record of %s failed", common_dir)
            errors = self._errors[common_dir] = self._errors.get(common_dir, 0) + 1
            self._due.setdefault(common_dir, self.now_ns() + retry_seconds(errors) * NS)   # not only at the next push
            return
        self._errors.pop(common_dir, None)
        if outcome is not None:
            self.log.info("team record of %s: %s (seq %d)", common_dir, outcome.result, outcome.seq)
            self._outcomes.put(outcome)
            if outcome.result == "pushed":
                self._fetch_now.add(common_dir)              # read again at once: the lease rests on it
            elif outcome.result.partition(":")[0] == "failed":
                failures = (teamfile.read(remote.Shadow(self.state, common_dir)).get("push") or {}).get("failures")
                self._due.setdefault(common_dir, self.now_ns() + retry_seconds(failures) * NS)

    # the team fetch
    def fetch_if_due(self, common_dir, remote_name, interval_seconds, now):
        """Start the team fetch on its thread when one is due and none is running: at this
        coordinator's start, after this device's push, or when the last one said. True if started."""
        if self._running("fetch", common_dir):
            return False
        if common_dir in self._started and common_dir not in self._fetch_now:
            due = (teamfile.read(remote.Shadow(self.state, common_dir)).get("fetch") or {}).get("next")
            if isinstance(due, (int, float)) and now / NS < due:
                return False
        self._started.add(common_dir)
        self._fetch_now.discard(common_dir)
        thread = threading.Thread(target=self._fetch, args=(common_dir, remote_name, interval_seconds, now),
                                  name="team-fetch", daemon=True)
        self._threads[("fetch", common_dir)] = thread
        thread.start()
        return True

    def fetch_now(self, common_dir, remote_name, interval_seconds, now):
        """The team fetch, here and now (orch team fetch), as the thread would make it."""
        self._fetch(common_dir, remote_name, interval_seconds, now)

    def _fetch(self, common_dir, remote_name, interval_seconds, now):
        shadow = remote.Shadow(self.state, common_dir)
        try:
            with store.locked(shadow):
                self._tidy(shadow, common_dir, now)
                ok, writers = self._fetch_once(shadow, common_dir, remote_name, now)
                kept = teamfile.read(shadow).get("fetch") or {}
                failures = int(kept.get("failures") or 0)
                wait = (interval_seconds * random.uniform(1 - JITTER, 1 + JITTER) if ok
                        else min(interval_seconds * 2 ** failures, MAX_BACKOFF_SECONDS))
                teamfile.update(shadow, fetch=dict(kept, next=now / NS + wait,
                                                   writers=writers if ok else kept.get("writers", 0)))
        except store.Busy:
            self._fetch_now.add(common_dir)
        except Exception:                                    # never let a fetch take the coordinator down
            if self.log is None:
                raise
            self.log.exception("the team fetch of %s failed", common_dir)
        finally:
            self.fetched.add(common_dir)

    def _tidy(self, shadow, common_dir, now):
        """Once a day, see whether the shadow needs pruning; one that cannot be pruned stays as it is."""
        try:
            pruned = store.tidy(shadow, now / NS)
        except (gitio.GitError, remote.ShadowBroken, OSError) as exc:
            if self.log is not None:
                self.log.warning("the shadow of %s could not be pruned: %s", common_dir, exc)
            return
        if pruned and self.log is not None:
            self.log.info("the shadow of %s was pruned", common_dir)

    def _fetch_once(self, shadow, common_dir, remote_name, now):
        """One fetch, and a second one for branches it found named and did not bring. (ok, writers)."""
        try:
            url = remote.remote_url(common_dir, remote_name)
        except remote.RemoteError as exc:
            kept = teamfile.read(shadow).get("fetch") or {}
            teamfile.update(shadow, fetch=dict(kept, at=int(now / NS), ok=False, error=str(exc)[:300],
                                               failures=int(kept.get("failures") or 0) + 1))
            return False, 0
        ssh = remote._ssh_configured(common_dir)
        names = self._names.get(common_dir, {})
        if not store.fetch_records(shadow, url, remote_name, now / NS, names, ssh):
            return False, 0
        found = self._named(shadow, common_dir, remote_name, now)
        if found.keys() - names.keys() and not store.fetch_records(shadow, url, remote_name, now / NS, found, ssh):
            return False, 0
        store.drop_unnamed(shadow, remote_name, found)
        self._names[common_dir] = found
        if probe.https_form(url) and probe.due(shadow, now / NS):
            probe.check(shadow, url, now / NS)          # weekly: a repository made public stops the sharing
        if self.log is not None:
            self.log.info("team fetch of %s: %d writers, %d branches named", common_dir,
                          len(store.read_writers(shadow, remote_name)), len(found))
        return True, len(store.read_writers(shadow, remote_name))

    def _named(self, shadow, common_dir, remote_name, now):
        """{branch: the tip its newest record says} of the branches the records just fetched name,
        as the incoming gate admits them: of at most 100, those named by the newest records."""
        records = [v.record for _, _, _, v in self._admitted(shadow, common_dir, remote_name, now, {})
                   if v.record is not None]
        found = {}
        for record in sorted(records, key=lambda r: -r.written):
            for e in record.sessions:
                if e.pushed is not None and e.pushed.ref.startswith("refs/heads/"):
                    found.setdefault(e.pushed.ref[len("refs/heads/"):], e.pushed.tip)
        return dict(list(found.items())[:store.MAX_NAMED])

    # reading
    def records(self, record, common_dir, remote_name, now):
        """[(person, device, Tip, Admitted)] of the writers last fetched, this device left out,
        through the incoming gate. Records are read again only when a tip, the policy or the
        people file changed; each writer's row in team_writers is kept then, with the commits
        their records name (team.commits), and the row of one whose record is no longer on the
        remote says gone, so that it is not listed and its seq still holds. No network."""
        shadow = remote.Shadow(self.state, common_dir)
        gate = self._gate(shadow, common_dir, remote_name)
        if gate is None:
            return []
        refs = store.read_writers(shadow, remote_name)
        seen = (gate[0], tuple(refs), store._rev(shadow, store.STORE.format(remote_name)))
        kept = self._read.get(common_dir)
        if kept is not None and kept[0] == seen:
            return kept[1]
        repo_id = record.repo_id(common_dir)
        rows = {(w["person"], w["device"]): w for w in record.team_writers(repo_id) if w["remote"] == remote_name}
        previous = {key: w for key, w in rows.items() if w["seq"]}
        out = self._admitted(shadow, common_dir, remote_name, now, previous, refs)
        stores = self._stores.get(common_dir, {})
        me = gate[3].person
        with record.transaction():
            teamcommits.keep(record, repo_id, common_dir, remote_name, me, out, now)
            for person, device, tip, verdict in out:
                key = (person, device)
                row = admit.writer_row(repo_id, remote_name, person, device, tip, verdict, now / NS,
                                       stores.get(key, "ref"))
                if verdict.record is None and key in previous:
                    row["seq"] = previous[key]["seq"]     # A rejected tip cannot lower the sequence to beat.
                    if row["verdict"] == "ignored":       # Past one read's limits: keep naming what was admitted.
                        row.update(_admitted_before(previous[key]))
                record.put_team_writer(row)
            read = {(person, device) for person, device, _, _ in out}
            for key, before in rows.items():
                if key not in read and before["verdict"] != "gone":
                    record.put_team_writer(dict(before, **_admitted_before(before), verdict="gone", why="",
                                                entries=[], read=now))
        self._read[common_dir] = (seen, out)
        return out

    def me(self, common_dir):
        """This machine's person for a repository, as its records were last read ("" before)."""
        gate = self._gates.get(common_dir)
        return gate[3].person if gate is not None else ""

    def sync_on(self, common_dir):
        """Whether the effective policy lets team sync run in a repository, as last read."""
        gate = self._gates.get(common_dir)
        return gate is not None and not gate[2].off()

    def fetched_names(self, common_dir):
        """The branches the last team fetch of this coordinator asked for, None before one worked."""
        return self._names.get(common_dir)

    def _admitted(self, shadow, common_dir, remote_name, now, previous, refs=None):
        gate = self._gate(shadow, common_dir, remote_name)
        if gate is None:
            return []
        _, folks, eff, me, device = gate
        refs = store.read_writers(shadow, remote_name) if refs is None else refs
        others = [[w for w in found if (w.person, w.device) != (me.person, device.id)]
                  for found in (refs, store.branch_writers(shadow, remote_name))]
        tips, stores = read_in_turn(shadow, remote_name, *others, folks, eff, now / NS)
        self._stores[common_dir] = stores
        last_seqs = {(p, d): _previous_seq(shadow, p, d, tips[(p, d)], stores[(p, d)], row)
                     for (p, d), row in previous.items() if (p, d) in tips}
        return admit.admit_all([(p, d, t) for (p, d), t in sorted(tips.items())], folks, eff, last_seqs, now / NS,
                               admit.exists_in(shadow, f"refs/orch/{remote_name}/HEAD"))

    def _gate(self, shadow, common_dir, remote_name):
        """(key, people, effective policy, me, device) for reading a repository's records: worked
        out again when the default branch as fetched or the repository's team settings change."""
        rc, head = shadow.git(["rev-parse", "--verify", "--quiet", f"refs/orch/{remote_name}/HEAD"]) \
            if shadow.exists() else (1, "")
        cfg = config.load(self.state)
        key = (head.strip() if rc == 0 else "", json.dumps(team.settings(cfg, common_dir), sort_keys=True),
               probe.last(shadow)[0])
        kept = self._gates.get(common_dir)
        if kept is not None and kept[0] == key:
            return kept
        try:
            _, _, _, _, eff = commands.effective_for(self.state, common_dir, cfg)
            folks = view.people_in_force(shadow, remote_name) or people.People.empty()
            me = identity.who_am_i(folks, identity.my_email(common_dir))
            device = identity.Device.load(self.state)
        except (identity.NoEmail, identity.DeviceError, people.Error, commands.Refused):
            return None
        if device is None:
            return None
        gate = (key, folks, eff, me, device)
        self._gates[common_dir] = gate
        return gate

    def outcomes(self):
        """What the push threads came to since the last call, for the coordinator to keep."""
        out = []
        while True:
            try:
                out.append(self._outcomes.get_nowait())
            except queue.Empty:
                return out

    def pending(self):
        """Whether a record push is due or running."""
        return bool(self._due) or any(t.is_alive() for t in self._threads.values())

    def _running(self, what, common_dir):
        thread = self._threads.get((what, common_dir))
        return thread is not None and thread.is_alive()

    def wait(self, timeout=None):
        """Wait for the running threads (tests)."""
        for thread in list(self._threads.values()):
            thread.join(timeout)
