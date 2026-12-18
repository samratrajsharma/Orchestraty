"""orch doctor's team checks, for the repository doctor runs in: offline, from what ``orch team on``
and team sync's fetches kept. Doctor never fetches, pushes or runs the anonymous-read probe; it
shows the probe's last answer.

Where team sync is off, check a policy asking to share on the locally known remote default branch.
Where it is on: the git email; the policy in force (it reads, its
version and deny kinds are known, sync, visibility and public_sync agree); the people file and
whether it lists you; what the effective policy shares and who can read it; the last probe
against the policy's visibility; a policy that now allows
more than you agreed to; a working copy of the policy that differs from the one in force; the
secret scanner's self-test; a credential helper or ssh command set in the repository's own config,
which Orchestraty's fetches and pushes do not use; a shallow or partial clone; how a push is seen
(git's reflog, or the remote-tracking refs where there is none); the records branch where the
host refuses custom refs; a git too old for merge-tree; another machine writing as this device;
the last push and fetch; other devices that share under your name, and one device that shares
under two; teammates one read had no room for; and records sealed under another policy.
"""
import os
import time

from orchestraty import config, gitio, remote, team
from orchestraty.coordinator.record import Record
from orchestraty.team import identity, merged, people, policy, probe, pushwatch, recordfile, scan, store, teamfile, view

DAY = 86400


def checks(state, cwd, ok, problem, note):
    """The team checks for the repository holding `cwd`, made with doctor's ok, problem and note."""
    try:
        info = gitio.worktree_info(cwd)
    except (gitio.GitError, gitio.UntrustedRepositoryError):
        return
    if not info:
        return
    common_dir, top = info["common_dir"], info["top"]
    chosen = team.settings(config.load(state), common_dir)
    name = chosen["remote"]
    shadow = remote.Shadow(state, common_dir)
    if not chosen["on"]:
        force = _local_policy(common_dir, name)
        if force is not None and force.sync:
            off = _policy_problem(force, probe.last(shadow)[0])
            if off:
                yield problem(f"team policy: {off[0]}", off[1])
            else:
                yield note("team sync is off here (orch team on shows what the policy would share)")
        return
    try:
        email = identity.my_email(common_dir)
    except identity.NoEmail as exc:
        yield problem("team: no git email is set for this repository, so team sync stays off there", exc.fix)
        email = None
    try:
        force = policy.in_force(shadow, name)
    except (gitio.GitError, remote.ShadowBroken):
        force = None
    if force is None:
        yield problem(f"team policy: none is known on {name}'s default branch", "orch team on reads it again")
        return
    agreed = policy.from_normalised(chosen["consented"]) if chosen["consented"] else None
    answer, _ = probe.last(shadow)
    effective = policy.effective(force, agreed, chosen["narrow"], chosen["never_branches"], anonymous_read=answer)
    if probe.unsure(shadow) and effective.visibility == "private":
        yield note(f"team policy: {probe.UNSURE}")
    off = _policy_problem(effective, answer)
    if off:
        yield problem(f"team policy: {off[0]}", off[1])
    else:
        yield ok(f"team policy: in force on {name}'s default branch ({force.blob[:7]}), {effective.visibility}")
    for text in force.notes:
        yield note(f"team policy: {text}")
    for key in force.ignored:
        yield note(f"team policy: {key} is not a setting this version knows, so it grants nothing")
    yield from _people(shadow, name, email, effective, problem, note, ok)
    widened = policy.widened(force, agreed) if agreed is not None else []
    if widened:
        yield note(f"team policy: it now allows more than you agreed to ({'; '.join(widened)}): orch team on to "
                   "review it")
    mine = _working_blob(common_dir, top)
    if mine and force.blob and mine != force.blob:
        yield note("team policy: the copy in your working copy differs from the one in force; it counts once it is "
                   "merged into the default branch")
    failed = scan.self_test()
    if failed:
        yield problem(f"secret scanner: its self-test fails ({'; '.join(failed)})",
                      "reinstall Orchestraty: pipx reinstall orchestraty (or uv tool install --reinstall orchestraty)")
    else:
        yield ok("secret scanner: its self-test passes")
    local = _local_config(common_dir)
    if local:
        yield note(f"team: {' and '.join(local)} set in this repository's own config, which Orchestraty's fetches and "
                   "pushes do not use; set it in your global git config if they need it")
    if _git_out(["rev-parse", "--is-shallow-repository"], common_dir) == "true":
        yield note("team: a shallow clone, so a teammate's branch may need history this clone lacks")
    if _git_out(["config", "--get", f"remote.{name}.promisor"], common_dir) == "true":
        yield note("team: a partial clone, so reading a teammate's branch may lack objects this clone has not fetched")
    yield from _sync(state, shadow, common_dir, name, force, problem, note, ok)
    yield from _writers(state, shadow, common_dir, name, email, note)


def _sync(state, shadow, common_dir, name, force, problem, note, ok):
    """How pushes are seen, where records go, and how the last push and fetch went."""
    kept = teamfile.read(shadow)
    if not pushwatch._reflogs_on(common_dir):
        yield note(f"team: git keeps no reflog for {name}'s branches here (core.logAllRefUpdates is false, or a "
                   "reftable repository), so a push is seen from the remote-tracking refs moving; a fetch at the "
                   "same moment can hide one, and orch team push sends the record by hand")
    if kept.get("store") == "branch":
        yield note(f"team: {name} refuses custom refs, so records go to the branch orchestraty/records, each commit "
                   "marked [skip ci]; a CI that ignores the marker can leave the branch out, for GitHub Actions with "
                   "on: push: branches-ignore: [orchestraty/records]")
    if not merged.merge_tree_works():
        yield note("team: this git is older than 2.38 (no merge-tree --write-tree), so a squash-merged teammate's "
                   "branch is found by its patch id only")
    try:
        device = identity.Device.load(state)
    except identity.DeviceError:
        device = None
    clash = device is not None and (kept.get("clash") or {}).get("device") == device.id
    if clash:
        yield problem(f"team: another machine writes records as this device ({device.id}), so this one sends none",
                      "orch team device --new on one of them")
    pushed = kept.get("push") or {}
    branch_problem = store.branch_push_problem(pushed)
    if branch_problem:
        message, fix = branch_problem
        yield problem(f"team: {message}", fix)
    elif pushed and not pushed.get("ok") and not clash:
        yield problem(f"team: the last record push failed ({pushed.get('error') or 'no reason given'})",
                      "orch team push tries again; a credential that asks for a password or a touch cannot be used "
                      "by it")
    fetched = kept.get("fetch") or {}
    if fetched and not fetched.get("ok"):
        yield note(f"team: the last team fetch failed ({fetched.get('error') or 'no reason given'}); teammates' "
                   "records as last read stand")
    elif fetched.get("ok"):
        yield ok(f"team: last read {name} ({int(fetched.get('writers') or 0)} writers)")
    others = _other_policies(shadow, name, force.blob if force is not None else "")
    if others:
        yield note(f"team: {others} teammates' records were sealed under another policy than the one in force; "
                   "they follow theirs until their default branch is fetched again")


def _writers(state, shadow, common_dir, name, email, note, now=None):
    """Whose name each device's record is in, from the records as last read: they are not signed, so
    one written in your name looks like yours to everyone but you."""
    if not os.path.exists(state.record):
        return
    rec = Record(state.record, readonly=True)
    try:
        rows = [w for w in rec.team_writers(rec.known_repo(common_dir)) if w["remote"] == name]
    finally:
        rec.close()
    since = (time.time() if now is None else now) - config.load(state)["team_stale_days"] * DAY
    people_of = {}
    for w in rows:
        if w["verdict"] == "admitted" and w["written"] >= since:
            people_of.setdefault(w["device"], {})[w["person"]] = w["written"]
    try:
        device = identity.Device.load(state)
        me = identity.who_am_i(view.people_in_force(shadow, name) or people.People.empty(), email).person if email else ""
    except (identity.DeviceError, people.Error):
        device, me = None, ""
    own = device.id if device is not None else ""
    others = [f"{d} (last {time.strftime('%Y-%m-%d %H:%M', time.gmtime(names[me]))} UTC)"
              for d, names in sorted(people_of.items()) if me in names and d != own]
    if others:
        yield note(f"team: {len(others)} other device{'s share' if len(others) > 1 else ' shares'} as {me}: "
                   f"{', '.join(others)}; one that is not yours means someone else writes in your name")
    for d, names in sorted(people_of.items()):
        if len(names) > 1:
            yield note(f"team: one device ({d}) shares as {' and as '.join(sorted(names))}: a handle that changed, or "
                       "one person writing in another's name")
    full = sorted({w["person"] for w in rows if w["verdict"] == "ignored" and w["why"] in ("cap:writers", "cap:bytes")})
    if full:
        yield note(f"team: the last read had no room for the records of {', '.join(full)}; orch status says which limit")


def _other_policies(shadow, name, blob, limit=64):
    """How many writers' last records name another policy blob than `blob`."""
    if not blob:
        return 0
    n = 0
    for writer in store.read_writers(shadow, name)[:limit]:
        rc, data = shadow.git(["cat-file", "blob", f"{writer.ref}:record.json"], raw=True)
        try:
            record = recordfile.parse_structure(data).record if rc == 0 and len(data) <= recordfile.MAX_BYTES else None
        except recordfile.Refused:
            record = None
        if record is not None and record.policy != blob:
            n += 1
    return n


def _people(shadow, name, email, effective, problem, note, ok):
    try:
        folks = view.people_in_force(shadow, name)
    except people.Error as exc:
        yield problem(f"people file: it cannot be read ({exc}), so team sync stays off", "fix .orchestraty/people.yml")
        return
    folks = folks if folks is not None else people.People.empty()
    if email is None:
        return
    me = identity.who_am_i(folks, email)
    if me.listed:
        yield ok(f"people file: you are {me.person}")
    elif effective.unlisted == "refuse":
        yield problem("people file: you are not in .orchestraty/people.yml, and the policy shares only for the people "
                      "it lists", "add yourself to .orchestraty/people.yml (orch team whoami prints the lines)")
        return
    else:
        yield note(f"people file: you are not in .orchestraty/people.yml, so you share as {me.person}; orch team "
                   "whoami prints the lines to add")
    if effective.sync_on() and identity.shareable_email(email, effective):
        for text in view.sharing_lines(name, effective.visibility, view.share_fields(effective)):
            yield note(text)


def _working_blob(common_dir, top):
    """The blob id of the working copy's policy file, or "" when it has none."""
    path = os.path.join(top, *policy.FILE.split("/"))
    if not os.path.isfile(path):
        return ""
    try:
        return gitio.run(["hash-object", "--", path], common_dir, options=gitio.Filters().off(top)).strip()
    except gitio.GitError:
        return ""


def _local_policy(common_dir, name):
    """Read a bounded policy blob from the user's last known default branch without fetching."""
    ref = f"refs/remotes/{name}/HEAD"
    entry = _git_out(["ls-tree", "-l", ref, "--", policy.FILE], common_dir).split()
    if (len(entry) == 5 and entry[0] in ("100644", "100755") and entry[1] == "blob"
            and entry[3].isdigit() and int(entry[3]) <= policy.MAX_BYTES and entry[4] == policy.FILE):
        try:
            return policy.parse(gitio.run(["cat-file", "blob", entry[2]], common_dir, text=False))
        except gitio.GitError:
            pass
    return None


def _policy_problem(force, anonymous_read):
    off = force.off()
    if anonymous_read is True:
        if off == policy.NO_VISIBILITY:
            return ("anyone can read this repository without signing in, but the policy does not declare it public",
                    policy.PROBE_PUBLIC[1])
        if off is None and force.visibility == "private":
            return policy.PROBE_PUBLIC
    return off


def _local_config(common_dir):
    found = []
    if _git_out(["config", "--local", "--get-regexp", r"^credential\."], common_dir):
        found.append("a credential helper")
    if _git_out(["config", "--local", "--get", "core.sshCommand"], common_dir):
        found.append("core.sshCommand")
    return found


def _git_out(args, cwd):
    try:
        return gitio.run(args, cwd).strip()
    except gitio.GitError:
        return ""
