"""Teammates' branches for the coordinator, as sessions of agent ``team`` (see ``team/sync.py``).

Each branch of the team remote that an admitted record names (its session's ``pushed`` ref) is
one session, whoever named it: two people on one branch are one session with both in
``people``, and a person's several devices fold into it. Entries of this machine's own device
never come here; the person's other devices do, as ``own``. The branch is read from the commits
the team fetch brought into the shadow. Its tip is the shadow's ref and its fork is found
from Git. The record supplies neither the fork nor the files. The comparison can use the
merge result so only work still missing from the default branch shows. It is worked out
once per (tip, default tip). At most ``team_max_sessions`` branches, the newest first.
"""
import hashlib
import time
from collections import namedtuple

from orchestraty import remote, sessionkinds
from orchestraty.coordinator.record import repo_key
from orchestraty.team import merged as merged_ladder
from orchestraty.team import store

TEAM_AGENT = sessionkinds.TEAM
MIN_PER_PASS = 2                 # teammates' branches compared in one pass at least (see settle's budget)
FACTS_SECONDS = 86400            # how long what was worked out stands: a trial merge's trees are in no ref of the
                                 # shadow, so they are written anew well before store.PRUNE_OLDER

TeamFacts = namedtuple("TeamFacts", "sid branch tip base view_base view_tip merged tip_time as_of "
                                    "people own writers agents task claims pending")


def session_id(common_dir, remote_name, branch):
    """A teammate's branch's session id: stable for the repository, remote and branch."""
    text = "\0".join((repo_key(common_dir), remote_name, "b", branch))
    return "team-" + hashlib.sha1(text.encode("utf-8", "surrogateescape")).hexdigest()[:12]


class TeamWork:
    def __init__(self, state):
        self.state = state
        self._facts = {}                # (shadow, remote, branch) -> ((tip, default tip), (fork, coverage))
        self._facts_until = 0           # when (seconds) they are all worked out again
        self.patch_ids = merged_ladder.PatchIds()
        self._ancestors = {}            # (shadow, older, newer) -> whether older is an ancestor of newer
        self._apart = {}                # common_dir -> {frozenset((team sid, local sid))}

    def relate(self, common_dir, team, heads):
        """{team sid: (contained_in, builds_on)}: the local sessions whose copy holds a teammate's
        tip (they go on from it), and those whose commits a teammate's branch builds on, which
        also covers a local copy behind on the same branch. Neither pair is compared: each copy
        holds the other's commits, and a naive base..tip would show one person's change as the
        other's. `team` is {sid: (tip, base)} and `heads` {local sid: its worktree's commit}.
        Asked in the shadow, which reads the user's objects, once per pair of commits."""
        shadow = remote.Shadow(self.state, common_dir)
        out, pairs = {}, set()
        for tsid, (tip, base) in sorted(team.items()):
            inside, on = [], []
            for lsid, head in sorted(heads.items()):
                if not tip or not head:
                    continue
                if self._ancestor(shadow, tip, head):
                    inside.append(lsid)
                elif self._ancestor(shadow, head, tip) and not (base and self._ancestor(shadow, head, base)):
                    on.append(lsid)
            out[tsid] = (inside, on)
            pairs.update(frozenset((tsid, lsid)) for lsid in inside + on)
        self._apart[common_dir] = pairs
        return out

    def apart(self, a, b):
        """Whether the rules leave a pair alone (one's copy holds the other's commits)."""
        pair = frozenset((a, b))
        return any(pair in pairs for pairs in self._apart.values())

    @staticmethod
    def evidence(sid):
        """What a teammate's branch was read from: its commits, for every pushed branch."""
        return "commits"

    def _ancestor(self, shadow, older, newer):
        key = (shadow.path, older, newer)
        if key not in self._ancestors:
            rc, _ = shadow.git(["merge-base", "--is-ancestor", older, newer]) if shadow.exists() else (1, "")
            self._ancestors[key] = rc == 0
        return self._ancestors[key]

    def settle(self, common_dir, remote_name, admitted, me, fetched, now, max_sessions=50, previous_base=None,
               budget=None):
        """{session id: TeamFacts} of the branches the admitted records name. `admitted` is
        TeamSync.records' list, `me` this machine's person, `fetched` the branch names the last
        team fetch brought (None before one did), `now` in seconds. A branch the shadow does not
        have is gone once a fetch asked for it, and pending until then. `previous_base` reads the
        fork previously found on this machine for a session and tip, including after a restart.
        With `budget` (seconds), branches still to compare once it has passed (and at least
        MIN_PER_PASS were) are pending this time, so they stay as they were until a later pass."""
        shadow = remote.Shadow(self.state, common_dir)
        default, heads = _refs(shadow, remote_name)
        if not default:
            return {}
        if now >= self._facts_until:
            self._facts.clear()
            self._facts_until = now + FACTS_SECONDS
        named = {}
        for person, device, _, verdict in admitted:
            record = verdict.record
            for e in record.sessions if record is not None else ():
                if e.pushed is not None and e.pushed.ref.startswith("refs/heads/"):
                    named.setdefault(e.pushed.ref[len("refs/heads/"):], []).append((person, device, e, record.written))
        out = {}
        started, compared = time.monotonic(), 0
        for branch, entries in named.items():
            sid = session_id(common_dir, remote_name, branch)
            tip, tip_time = heads.get(store.head_ref(remote_name, branch), ("", 0))
            due = bool(tip) and self._due(shadow, remote_name, branch, tip, default)
            deferred = (due and budget is not None and compared >= MIN_PER_PASS
                        and time.monotonic() - started >= budget)
            compared += due and not deferred
            base, how, view_base, view_tip = (
                self._commit_facts(shadow, remote_name, branch, sid, tip, default, previous_base)
                if tip and not deferred else ("", "", "", ""))
            ticket = next((e.ticket for _, _, e, _ in entries if e.ticket), "")
            line = next((e.line for _, _, e, _ in entries if e.line), "")
            out[sid] = TeamFacts(
                sid=sid, branch=branch, tip=tip, base=base, view_base=view_base, view_tip=view_tip,
                merged=how, tip_time=min(tip_time, int(now)),
                as_of=min(max(w for _, _, _, w in entries), int(now)),
                people=tuple(sorted({p for p, _, _, _ in entries if p != me})),
                own=any(p == me for p, _, _, _ in entries),
                writers=tuple({"person": p, "device": d, "session": e.id, "agent": e.agent, "state": e.state,
                               "turn": e.turn, "last_seen": min(e.last_seen, int(now))} for p, d, e, _ in entries),
                agents=tuple(sorted({e.agent for _, _, e, _ in entries})),
                task={k: v for k, v in (("ticket", ticket), ("line", line)) if v},
                claims=tuple((e.id, c) for _, _, e, _ in entries for c in e.claims),
                pending=deferred or not tip and (fetched is None or branch not in fetched))
        newest = sorted(out.values(), key=lambda f: (-max(f.as_of, f.tip_time), f.branch))[:max_sessions]
        return {f.sid: f for f in newest}

    def _due(self, shadow, remote_name, branch, tip, default):
        """Whether a branch's fork and remaining work are still to find for these tips."""
        known = self._facts.get((shadow.path, remote_name, branch))
        return known is None or known[0] != (tip, default)

    def _commit_facts(self, shadow, remote_name, branch, sid, tip, default, previous_base):
        """Find the fork and the remaining work once per (tip, default tip)."""
        key = (shadow.path, remote_name, branch)
        known = self._facts.get(key)
        if known is None or known[0] != (tip, default):
            rc, out = shadow.git(["merge-base", tip, default])
            base = out.strip() if rc == 0 else ""
            anchor = ""
            if known is not None and known[0][0] == tip:
                anchor = known[1][0]
            elif known is None and previous_base is not None:
                anchor = previous_base(sid, tip)
            # Once the branch is integrated its merge-base can become its own tip.
            if anchor and base and anchor != base and self._ancestor(shadow, anchor, base):
                base = anchor
            elif base == tip and tip != default:
                base = _fork_before_merge(shadow, tip, default) or base
            cover = merged_ladder.coverage(shadow, tip, default, base, self.patch_ids)
            known = ((tip, default), (base, cover.how, cover.view_base or base, cover.view_tip or tip))
            self._facts[key] = known
        return known[1]


def _fork_before_merge(shadow, tip, default):
    """Find the fork even if this machine first saw a branch after a non-fast-forward merge."""
    rc, history = shadow.git(["rev-list", "--first-parent", "--ancestry-path",
                              f"--max-count={merged_ladder.MAX_COMMITS}", f"{tip}..{default}"])
    commits = history.split() if rc == 0 else []
    if not commits:
        return ""
    rc, out = shadow.git(["merge-base", tip, commits[-1] + "^1"])
    return out.strip() if rc == 0 else ""


def _refs(shadow, remote_name):
    """The default branch's tip and {store.head_ref: (tip, time)} of the teammates' branches
    fetched, with one Git call."""
    if not shadow.exists():
        return "", {}
    default_ref = f"refs/orch/{remote_name}/HEAD"
    prefix = store.HEADS.format(remote_name) + "/"
    rc, out = shadow.git(["for-each-ref", "--format=%(refname)%00%(objectname)%00%(objecttype)%00%(committerdate:unix)",
                          default_ref, prefix])
    default, heads = "", {}
    for line in out.splitlines() if rc == 0 else ():
        ref, oid, kind, date = line.split("\0")
        if kind != "commit":
            continue
        if ref == default_ref:
            default = oid
        elif ref.startswith(prefix):
            heads[ref] = (oid, int(date) if date.isdigit() else 0)
    return default, heads
