"""The records branch, refs/heads/orchestraty/records: where this device's record goes when the host
refuses custom refs (it hides them, or a hook says no), switched to on a refusal.
Each writer is one file, records/<person>/<device>.json; every commit says [skip ci]; two writers
racing both land; the branch compacts; and readers read both stores, the higher seq winning."""
import json
from dataclasses import replace

import pytest

from orchestraty import __version__, remote, status
from orchestraty.coordinator.record import Record
from orchestraty.coordinator.team import session_id
from orchestraty.team import recordfile, store, sync, teamfile
from team_harness import (BILLING, HOST_BRANCH_REFUSALS, NS, REFUSE_HOOK, Machine, publish_raw, refusal_hook,
                          refusing_remote, run_git, team)  # noqa: F401

pytestmark = pytest.mark.heavy        # git-heavy: the quick Windows run in CI leaves it to the full run

TAX = BILLING.replace("currency)", "currency, tax)")
BRANCH = "refs/heads/orchestraty/records"


def common(machine):
    return str(machine.clone / ".git")


def shadow_of(machine):
    return remote.Shadow(machine.state, common(machine))


def writers(machine):
    rec = Record(machine.state.record, readonly=True)
    try:
        return {(w["person"], w["device"]): w for w in rec.team_writers(rec.repo_id(common(machine)))}
    finally:
        rec.close()


def sent(machine):
    rec = Record(machine.state.record, readonly=True)
    try:
        return [r for repo in rec.repos() for r in rec.team_sent(repo["id"])]
    finally:
        rec.close()


def on(remote_path, tmp_path, team):  # noqa: F811
    """alice and bob, as ann and ben, on a remote of the team's repository that refuses custom refs."""
    ann = Machine(tmp_path, "ann", "alice@example.com", remote_path, team.alice.git, team.clock)
    ben = Machine(tmp_path, "ben", "bob@example.com", remote_path, team.alice.git, team.clock)
    return ann, ben


def falls_back(remote_path, tmp_path, team):  # noqa: F811
    ann, ben = on(remote_path, tmp_path, team)
    try:
        ann.team_on()
        ann.push_work("A1", "feat/x", "pkg/billing.py", TAX)
        device = ann.device()["id"]
        assert run_git(remote_path, "ls-tree", "-r", "--name-only", BRANCH) == f"records/alice/{device}.json"
        assert run_git(remote_path, "for-each-ref", "refs/orchestraty") == ""
        assert teamfile.read(shadow_of(ann))["store"] == "branch"
        (row,) = sent(ann)
        assert (row["result"], row["store"]) == ("pushed", "branch")
        ben.team_on()
        ben.settle()
        ben.settle()
        found = writers(ben)[("alice", device)]
        assert (found["verdict"], found["store"]) == ("admitted", "branch")
        rec = Record(ben.state.record, readonly=True)
        try:
            live = rec.session(session_id(common(ben), "origin", "feat/x"))
        finally:
            rec.close()
        assert live is not None and live["state"] == "live"                        # read like any record
    finally:
        ann.close()
        ben.close()


def test_a_host_hiding_custom_refs_falls_back_to_the_branch(team, refusing_remote, tmp_path):  # noqa: F811
    falls_back(refusing_remote.hidden, tmp_path, team)


def test_a_pre_receive_refusal_falls_back_too(team, refusing_remote, tmp_path):  # noqa: F811
    falls_back(refusing_remote.hook, tmp_path, team)


@pytest.mark.parametrize("message", [
    pytest.param("deny updating a hidden ref", id="gitlab-hidden"),
    pytest.param("GitLab: The default branch of a project cannot be deleted.", id="gitlab-default-branch"),
    *(pytest.param(message, id=host) for host, message in HOST_BRANCH_REFUSALS.items()),
])
def test_host_rejection_falls_back_on_the_first_push(team, message, monkeypatch):  # noqa: F811
    hook = team.remote / "hooks" / "pre-receive"
    script = refusal_hook("refs/orchestraty/*", message)
    hook.write_bytes(script.encode("utf-8"))
    hook.chmod(0o755)
    alice = team.alice
    alice.team_on()
    pushes, parse_push = [], remote.parse_push

    def observed(code, stdout, stderr, dst):
        result = parse_push(code, stdout, stderr, dst)
        pushes.append((dst, result.kind, stderr))
        return result

    monkeypatch.setattr(remote, "parse_push", observed)
    outcome = sync.send(alice.state, common(alice), team.clock() / NS, team.clock())
    device = alice.device()["id"]
    ref = f"refs/orchestraty/alice/{device}"
    assert [(dst, kind) for dst, kind, _ in pushes] == [(ref, "refused"), (BRANCH, "new")]
    assert any(line.rstrip() == "remote: " + message for line in pushes[0][2].splitlines())
    assert (outcome.result, outcome.store, outcome.seq) == ("pushed", "branch", 1)
    assert run_git(team.remote, "for-each-ref", ref) == ""
    assert run_git(team.remote, "ls-tree", "-r", "--name-only", BRANCH) == f"records/alice/{device}.json"


@pytest.mark.parametrize("setting", ["receive.hideRefs", "uploadpack.hideRefs"])
def test_hidden_repo_ref_falls_back_on_the_first_push(team, setting, monkeypatch):  # noqa: F811
    run_git(team.remote, "config", setting, "refs/orchestraty")
    alice = team.alice
    alice.team_on()
    pushes, push = [], store.Outbox.push

    def observed(outbox, *args, **kwargs):
        result = push(outbox, *args, **kwargs)
        pushes.append(result.kind)
        return result

    monkeypatch.setattr(store.Outbox, "push", observed)
    outcome = sync.send(alice.state, common(alice), team.clock() / NS, team.clock())
    device = alice.device()["id"]
    ref = f"refs/orchestraty/alice/{device}"
    assert pushes == ["refused"]
    assert (outcome.result, outcome.store, outcome.seq) == ("pushed", "branch", 1)
    assert run_git(team.remote, "ls-tree", "-r", "--name-only", BRANCH) == f"records/alice/{device}.json"
    stored = run_git(team.remote, "for-each-ref", "--format=%(objectname)", ref)
    advertised = run_git(alice.clone, "ls-remote", team.url, ref)
    if setting == "receive.hideRefs":
        assert stored == advertised == ""
    else:
        assert stored == outcome.commit and advertised == ""
        assert teamfile.read(shadow_of(alice))["last_ref_pushed"] == stored
        run_git(team.remote, "config", "--unset", setting)
        retried = sync.send(alice.state, common(alice), team.clock() / NS, team.clock(), retry_ref=True)
        assert (retried.result, retried.store, retried.seq) == ("unchanged", "ref", 1)


@pytest.mark.parametrize("fallback", [False, True])
def test_a_secret_shaped_git_email_never_becomes_commit_metadata(team, refusing_remote, tmp_path, fallback):  # noqa: F811
    remote_path = refusing_remote.hidden if fallback else team.remote
    alice = Machine(tmp_path, "sender", "alice@example.com", remote_path, team.alice.git, team.clock)
    try:
        alice.team_on()
        secret = "pass" + "word=" + "example" + "0384@unit.invalid"
        run_git(alice.clone, "config", "user.email", secret)
        result = sync.send(alice.state, common(alice), team.clock() / NS, team.clock())
        refs = run_git(remote_path, "for-each-ref", "--format=%(objectname)", "refs/orchestraty", BRANCH)
        for tip in refs.splitlines():
            assert secret not in run_git(remote_path, "cat-file", "commit", tip)
        assert result.result.startswith("held:") and secret not in result.result
        assert not refs
    finally:
        alice.close()


def test_the_fallback_does_not_publish_a_tree_with_project_files(team, refusing_remote, tmp_path):  # noqa: F811
    remote_path = refusing_remote.hidden
    project = run_git(remote_path, "rev-parse", "refs/heads/main")
    run_git(remote_path, "update-ref", BRANCH, project)
    alice = Machine(tmp_path, "sender", "alice@example.com", remote_path, team.alice.git, team.clock)
    try:
        alice.team_on()
        result = sync.send(alice.state, common(alice), team.clock() / NS, team.clock())
        assert run_git(remote_path, "rev-parse", BRANCH) == project
        assert result.result.startswith("held:") and "records branch" in result.result
    finally:
        alice.close()


def test_two_writers_race_on_the_branch_and_both_land(team, refusing_remote, tmp_path, monkeypatch):  # noqa: F811
    hook = refusing_remote.hook
    ann, ben = on(hook, tmp_path, team)
    try:
        for m in (ann, ben):
            m.team_on()
            teamfile.update(shadow_of(m), store="branch")
        ann.push_work("A1", "feat/x", "pkg/billing.py", TAX)
        alices = run_git(hook, "cat-file", "blob", f"{BRANCH}:records/alice/{ann.device()['id']}.json")
        real = store.BranchStore._fetch_branch
        late = {"first": True}

        def stale_once(self, url, ssh_configured):
            if late["first"] and self.person == "bob":     # bob builds on what he last saw, while the branch moves
                late["first"] = False
                tip = run_git(hook, "rev-parse", BRANCH)
                moved = run_git(hook, "commit-tree", tip + "^{tree}", "-p", tip, "-m", "another writer [skip ci]",
                                identity=("alice", "alice@example.com"))
                run_git(hook, "update-ref", BRANCH, moved)
                return True
            return real(self, url, ssh_configured)

        monkeypatch.setattr(store.BranchStore, "_fetch_branch", stale_once)
        ben.push_work("B1", "feat/z", "pkg/zed.py", "Z = 1\n")
        assert not late["first"]
        files = run_git(hook, "ls-tree", "-r", "--name-only", BRANCH).splitlines()
        assert files == sorted([f"records/alice/{ann.device()['id']}.json", f"records/bob/{ben.device()['id']}.json"])
        assert run_git(hook, "cat-file", "blob", f"{BRANCH}:records/alice/{ann.device()['id']}.json") == alices
        (row,) = sent(ben)
        assert (row["result"], row["store"]) == ("pushed", "branch")
    finally:
        ann.close()
        ben.close()


def test_store_commit_messages_carry_skip_ci(team, refusing_remote, tmp_path):  # noqa: F811
    ann, ben = on(refusing_remote.hidden, tmp_path, team)
    try:
        ann.team_on()
        ann.push_work("A1", "feat/x", "pkg/billing.py", TAX)
        ann.push_work("A2", "feat/y", "pkg/other.py", "Y = 1\n")
        device = ann.device()["id"]
        messages = run_git(refusing_remote.hidden, "log", "--format=%s", BRANCH).splitlines()
        assert messages == [f"orchestraty records: alice/{device} 2 [skip ci]",
                            f"orchestraty records: alice/{device} 1 [skip ci]"]
        tree = run_git(refusing_remote.hidden, "ls-tree", "-r", "--name-only", BRANCH)
        assert tree == f"records/alice/{device}.json"                              # no project file to build
    finally:
        ann.close()
        ben.close()


def test_readers_merge_ref_and_branch_writers(team):  # noqa: F811
    alice, bob = team.alice, team.bob
    alice.team_on()
    bob.team_on()
    alice.push_work("A1", "feat/x", "pkg/billing.py", TAX)                       # seq 1, under its ref
    hook = team.remote / "hooks" / "pre-receive"
    hook.write_bytes(REFUSE_HOOK.encode("utf-8"))
    hook.chmod(0o755)
    alice.push_work("A2", "feat/y", "pkg/other.py", "Y = 1\n")                     # seq 2 goes there
    hook.unlink()
    bob.push_work("B1", "feat/z", "pkg/zed.py", "Z = 1\n")                         # bob, under his ref
    team.clock.advance(150)
    bob.settle()
    carol = Machine(team.alice.folder.parent, "carol", "carol@example.com", team.remote, alice.git, team.clock)
    try:
        carol.team_on()
        carol.settle()
        seen = writers(carol)
        a = seen[("alice", alice.device()["id"])]
        assert (a["store"], a["seq"], a["verdict"]) == ("branch", 2, "admitted")   # the higher seq wins
        b = seen[("bob", bob.device()["id"])]
        assert (b["store"], b["verdict"]) == ("ref", "admitted")
    finally:
        carol.close()


def test_branch_store_compacts(team, refusing_remote, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(store, "BRANCH_COMPACT_COMMITS", 2)
    ann, ben = on(refusing_remote.hook, tmp_path, team)
    try:
        ann.team_on()
        old = {"format": 1, "writer": {"person": "carol", "device": "0123456789ab", "label": ""}, "seq": 1,
               "written": 1_700_000_040, "tool": "0.2.0", "policy": "8700e80478cb061e9f565612ee55378cfbddc448",
               "sessions": []}                                                     # far older than 4 x 14 days
        blob = run_git(refusing_remote.hook, "hash-object", "-w", "--stdin",
                       data=(json.dumps(old, sort_keys=True, separators=(",", ":")) + "\n").encode())
        tree = run_git(refusing_remote.hook, "mktree", data=f"100644 blob {blob}\t0123456789ab.json\n".encode())
        tree = run_git(refusing_remote.hook, "mktree", data=f"040000 tree {tree}\tcarol\n".encode())
        tree = run_git(refusing_remote.hook, "mktree", data=f"040000 tree {tree}\trecords\n".encode())
        first = run_git(refusing_remote.hook, "commit-tree", tree, "-m", "orchestraty records: carol/0123456789ab 1 "
                        "[skip ci]", identity=("carol", "carol@example.com"))
        run_git(refusing_remote.hook, "update-ref", BRANCH, first)
        for n in range(3):                                                         # the third finds more than 2
            ann.push_work(f"A{n}", f"feat/n{n}", f"pkg/n{n}.py", f"N = {n}\n")
        count = int(run_git(refusing_remote.hook, "rev-list", "--count", BRANCH))
        assert count <= 2
        root = run_git(refusing_remote.hook, "rev-list", "--max-parents=0", BRANCH)
        assert root != first                                                      # an orphan commit started again
        files = run_git(refusing_remote.hook, "ls-tree", "-r", "--name-only", BRANCH).splitlines()
        assert files == [f"records/alice/{ann.device()['id']}.json"]                # carol's old record went
        assert publish_raw
    finally:
        ann.close()
        ben.close()


def _seed_records(remote_path, tip, clock):
    """Use one fast-import to build a history of records from Bob's other device."""
    device = "0123456789ab"
    now = recordfile.minute(clock() / NS)
    policy = run_git(remote_path, "rev-parse", "main:.orchestraty/policy.yml")
    record = recordfile.Record("bob", device, "", 1, now, __version__, policy)
    commands = bytearray()
    for seq in range(1, 101):
        message = f"orchestraty records: bob/{device} {seq} [skip ci]\n"
        data = recordfile.dumps(replace(record, seq=seq))
        commands.extend(f"commit {BRANCH}\ncommitter bob <bob@example.com> {now} +0000\n"
                        f"data {len(message)}\n{message}".encode())
        if seq == 1:
            commands.extend(f"from {tip}\n".encode())
        commands.extend(f"M 100644 inline records/bob/{device}.json\ndata {len(data)}\n".encode())
        commands.extend(data)
        commands.extend(b"\n")
    run_git(remote_path, "fast-import", "--quiet", data=bytes(commands) + b"done\n")
    return device


def test_compaction_keeps_what_a_teammate_fetched_before(team, refusing_remote, tmp_path):  # noqa: F811
    remote_path = refusing_remote.hook
    ann, ben = on(remote_path, tmp_path, team)
    try:
        ann.team_on()
        ann.push_work("A1", "feat/x", "pkg/billing.py", TAX)
        device = ann.device()["id"]
        tip = run_git(remote_path, "rev-parse", BRANCH)
        bob_device = _seed_records(remote_path, tip, team.clock)
        before = run_git(remote_path, "rev-parse", BRANCH)
        assert run_git(remote_path, "rev-list", "--count", before) == "101"
        bob_path = f"records/bob/{bob_device}.json"
        before_blob = run_git(remote_path, "rev-parse", f"{before}:{bob_path}")

        ben.team_on()
        ben.settle()
        assert writers(ben)[("alice", device)]["seq"] == 1
        seen = writers(ben)[("bob", bob_device)]
        assert (seen["store"], seen["seq"], seen["verdict"]) == ("branch", 100, "admitted")

        ann.push_work("A2", "feat/y", "pkg/other.py", "Y = 1\n")
        after = run_git(remote_path, "rev-parse", BRANCH)
        assert run_git(remote_path, "rev-list", "--count", after) == "2"
        assert run_git(remote_path, "rev-list", "--max-parents=0", after) != tip
        subjects = run_git(remote_path, "log", "--format=%s", after).splitlines()
        assert all(subject.endswith(" [skip ci]") for subject in subjects)
        files = run_git(remote_path, "ls-tree", "-r", "--name-only", after).splitlines()
        assert files == [f"records/alice/{device}.json", bob_path]
        assert run_git(remote_path, "rev-parse", f"{after}:{bob_path}") == before_blob
        assert run_git(remote_path, "log", "-1", "--format=%ae %ce", after, "--", bob_path) == (
            "bob@example.com alice@example.com")

        team.clock.advance(150)
        ben.settle()
        current = writers(ben)
        assert (current[("alice", device)]["seq"], current[("alice", device)]["verdict"]) == (2, "admitted")
        assert (current[("bob", bob_device)]["seq"], current[("bob", bob_device)]["verdict"]) == (100, "admitted")
        assert current[("bob", bob_device)]["commit_id"] != seen["commit_id"]
        (repo,) = status.collect(ben.state)["repositories"]
        assert {row["branch"] for row in repo["team"]["sessions"]} == {"origin/feat/x", "origin/feat/y"}
    finally:
        ann.close()
        ben.close()
