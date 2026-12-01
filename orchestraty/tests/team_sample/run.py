"""The runner of the labelled sample: every scenario on one shared remote and one pair of
machines (tests/team_harness.py), and one row per finding bob's machine makes about alice's
branch. Alice's side is plain git and her record, written as her machine writes it, so a
scenario costs bob's coordinator only: one pass that starts his session (and reads the end of
the scenario before it), his edits, one team fetch after her push. Between scenarios his
session ends, his worktree goes and her branch is deleted.

    rows = run(scenarios, tmp)

A finding counts for the metrics when its rule carries a note (O2 to O7) and, if latent, once its
note was delivered before bob's first edit of the file. Only cases that test the effect of
teammate caller updates also count bob's local O6, which has no second session.
"""
import contextlib
import json
import os
import shutil
from collections import Counter
from pathlib import Path

import pytest

from helpers import spool_event
from orchestraty import __version__, config, declarations, remote
from orchestraty.capture.hook import take_slot
from orchestraty.coordinator.record import Record
from orchestraty.coordinator.team import session_id
from orchestraty.delivery import slots
from team_harness import NS, Clock, Machine, publish_raw, run_git
from team_sample import catalog

COUNTED = ("O2", "O3", "O4", "O5", "O6", "O7")
LABELS = ("real", "harmless", "false")
FETCH = 150                      # seconds on the shared clock: one team fetch interval
SECOND_DEVICE = "a1b2c3d4e5f6"   # alice's other machine (control two_devices)


@contextlib.contextmanager
def isolated(tmp):
    """A module-wide run, with its own state, home, agent config and git config folders, so
    nothing reaches the real ones (the per-test isolation is not set up yet when it runs)."""
    tmp = Path(tmp)
    empty = tmp / "gitconfig"
    empty.write_text("", encoding="utf-8")
    (tmp / "cwd").mkdir()
    with pytest.MonkeyPatch.context() as mp:
        for name, sub in (("ORCH_HOME", "orch-home"), ("HOME", "home"), ("USERPROFILE", "home"),
                          ("CLAUDE_CONFIG_DIR", "claude-config"), ("CODEX_HOME", "codex-home")):
            mp.setenv(name, str(tmp / sub))
        mp.setenv("GIT_CONFIG_GLOBAL", str(empty))
        mp.setenv("GIT_CONFIG_SYSTEM", str(empty))
        mp.setenv("GIT_CONFIG_NOSYSTEM", "1")
        mp.setenv("ORCH_NO_COORDINATOR", "1")
        mp.chdir(tmp / "cwd")
        yield tmp


def seed(tmp):
    """The shop on a new bare remote: tests/fixtures/team_shop, committed on main."""
    src = tmp / "seed"
    shutil.copytree(catalog.FIXTURE, src)
    run_git(src, "init", "-q")
    run_git(src, "add", "-A")
    run_git(src, "commit", "-q", "-m", "the shop", identity=("owner", "owner@example.com"))
    bare = tmp / "remote.git"
    run_git(tmp, "clone", "-q", "--bare", str(src), str(bare))
    return bare


class Sample:
    def __init__(self, tmp):
        self.tmp, self.clock = Path(tmp), Clock()
        self.remote = seed(self.tmp)
        self.alice = Machine(self.tmp, "alice", "alice@example.com", self.remote, None, self.clock)
        self.bob = Machine(self.tmp, "bob", "bob@example.com", self.remote, None, self.clock)
        self.alice.team_on()                             # her device; her coordinator never runs here
        self.bob.team_on()
        self.common = str(self.bob.clone / ".git")
        self.device = self.alice.device()["id"]
        self.main = run_git(self.remote, "rev-parse", "main")
        self.policy = run_git(self.remote, "rev-parse", "main:.orchestraty/policy.yml")
        self.seq, self.count = {}, 0

    def close(self):
        self.alice.close()
        self.bob.close()

    # alice: plain git, and her record as her machine writes it
    def alice_push(self, branch, files, start="origin/main"):
        clone = self.alice.clone
        run_git(clone, "fetch", "-q", "origin")
        run_git(clone, "checkout", "-q", "-B", branch, start)
        for rel, body in files.items():
            path = clone / rel
            if body is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(body.encode("utf-8"))
        run_git(clone, "add", "-A")
        run_git(clone, "commit", "-q", "-m", f"work on {branch}")
        run_git(clone, "push", "-q", "origin", branch)
        return run_git(clone, "rev-parse", "HEAD"), run_git(clone, "merge-base", "HEAD", "origin/main")

    def publish(self, entries, device=None):
        device = device or self.device
        self.seq[device] = self.seq.get(device, 0) + 1
        now = self.clock() // NS // 60 * 60                # the record keeps minutes
        record = {"format": 1, "policy": self.policy, "seq": self.seq[device], "tool": __version__,
                  "writer": {"device": device, "label": "", "person": "alice"}, "written": now,
                  "sessions": [dict(e, last_seen=now, started=now) for e in entries]}
        publish_raw(self.remote, "alice", device,
                    (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"),
                    "alice@example.com")

    def entry(self, branch, tip, base, claims=()):
        now = self.clock() // NS // 60 * 60
        self.count += 1
        return {"agent": "claude", "base": base, "branch": branch, "ended": 0, "id": "s-%012x" % self.count,
                "pushed": {"ref": f"refs/heads/{branch}", "tip": tip}, "state": "live", "task": {}, "turn": "",
                "work": None, "claims": [{"kind": k, "target": t, "file": f, "hard": False, "since": now,
                                          "until": now + 3600} for k, t, f in claims]}

    # bob: a session on his machine, his coordinator, and what it found
    def bob_start(self, sid, branch, start="origin/main", agent="claude"):
        """A session in a new worktree; its first pass also reads the end of the scenario before."""
        bob = self.bob
        run_git(bob.clone, "fetch", "-q", "origin")
        top = bob.folder / f"wt-{sid}"
        run_git(bob.clone, "worktree", "add", "-q", "-b", branch, str(top), start)
        bob.worktrees[sid], bob.agents[sid] = top, agent
        spool_event(bob.state.root, sid, "SessionStart", top, agent=agent, ts=self.clock())
        self.fetch()
        return top

    def fetch(self):
        self.clock.advance(FETCH)
        self.bob.settle()

    def worktree(self, sid):
        rec = Record(self.bob.state.record, readonly=True)
        try:
            return rec.session(sid)["worktree"]
        finally:
            rec.close()

    def rows(self, scenario, sid, branch):
        team = session_id(self.common, "origin", branch)
        rec = Record(self.bob.state.record, readonly=True)
        try:
            if scenario.control not in ("merged", "deleted"):
                followed = rec.session(team)
                assert followed is not None and followed["state"] == "live", f"{scenario.id}: team branch was not read"
            found = [f for f in rec.findings() if (team in f["sessions"] and sid in f["sessions"])
                     or (scenario.local_o6 and f["rule"] == "O6" and tuple(f["sessions"]) == (sid,))]
            notes = rec.notes(session_id=sid)
        finally:
            rec.close()
        out = []
        for f in found:
            mine = [n for n in notes if n["finding_key"] == f["key"]]
            delivered = sorted(n["kind"] for n in mine if n["state"] == "delivered")
            ready = sorted(n["kind"] for n in mine if n["state"] in ("written", "delivered"))
            latent = bool(f["detail"].get("latent"))
            evidence = "local" if f["rule"] == "O6" else f["detail"].get("evidence", "commits")
            out.append({"scenario": scenario.id, "key": f["key"], "rule": f["rule"], "file": f["file"],
                        "strength": f["strength"], "evidence": evidence, "symbol": f["symbol"],
                        "detail": f["detail"], "latent": latent, "delivered_kind": (delivered or ready or [None])[0],
                        "counted": f["rule"] in COUNTED and (not latent or bool(delivered))})
        return out

    def play(self, s):
        """One scenario: bob's session and edits, alice's branch and record, one fetch."""
        n = self.count + 1
        sid, branch = f"B{n}", (f"claude/s{n}" if s.control == "cloud" else f"feat/s{n}")
        bob, start, gone = self.bob, "origin/main", [branch]
        if s.control == "cloud":
            remote.save_settings(bob.state, self.common, on=True, remote="origin", patterns=["claude/*"])
        if s.control == "checkout":                       # alice first; bob goes on from her tip
            tip, base = self.alice_push(branch, s.change)
            self.publish([self.entry(branch, tip, base)])
            start = f"origin/{branch}"
        top = self.bob_start(sid, f"bob/s{n}", start, s.agent)
        if s.control == "stacked":                        # bob's pushed commit, which alice builds on
            for rel, body in s.bob_commit.items():
                bob.edit(sid, rel, body)
            run_git(top, "add", "-A")
            run_git(top, "commit", "-q", "-m", "bob's work")
            run_git(top, "push", "-q", "origin", f"bob/s{n}")
            gone.append(f"bob/s{n}")
        for rel, body in s.edits.items():
            bob.edit(sid, rel, body)
        if s.declare:
            declarations.append(bob.state, sid, list(s.declare), [], "", now=self.clock() / NS)
        if s.control != "checkout":
            tip, base = self.alice_push(branch, s.change, f"origin/bob/s{n}" if s.control == "stacked" else "origin/main")
            entry = self.entry(branch, tip, base, s.claims)
            self.publish([entry])
            if s.control == "two_devices":
                self.publish([dict(entry, id="s-%012x" % (self.count + 10_000))], device=SECOND_DEVICE)
        if s.control == "merged":
            run_git(self.remote, "update-ref", "refs/heads/main", tip)
        if s.control == "deleted":
            run_git(self.remote, "update-ref", "-d", f"refs/heads/{branch}")
            gone.remove(branch)
        if s.control == "cloud":
            assert remote.fetch_now(bob.state, self.common, remote.settings(config.load(bob.state), self.common),
                                    300)["ok"]
        self.fetch()
        if s.take:                                        # bob's hook, before his first edit of that file
            take_slot(slots.edit_slot(bob.state, sid, os.path.join(self.worktree(sid), *s.take.split("/"))))
            bob.settle()
        rows = self.rows(s, sid, branch)
        # the end of the scenario: read by bob's next session's first pass
        spool_event(bob.state.root, sid, "SessionEnd", top, agent=s.agent, ts=self.clock())
        for b in gone:
            run_git(self.remote, "update-ref", "-d", f"refs/heads/{b}")
        if s.control == "merged":
            run_git(self.remote, "update-ref", "refs/heads/main", self.main)
        if s.control == "two_devices":
            run_git(self.remote, "update-ref", "-d", f"refs/orchestraty/alice/{SECOND_DEVICE}")
        if s.control == "cloud":
            remote.save_settings(bob.state, self.common, on=False, remote="origin", patterns=["claude/*"])
        self.publish([])
        try:
            run_git(bob.clone, "worktree", "remove", "--force", str(top))
        except AssertionError as exc:
            # Windows can hold the empty directory after Git removed all its files and registration.
            if os.name != "nt" or "Permission denied" not in str(exc) or not top.is_dir() or any(top.iterdir()):
                raise
        return rows


def run(scenarios, tmp):
    """Every scenario in turn, on one sample; the rows of all."""
    sample = Sample(tmp)
    try:
        with pytest.MonkeyPatch.context() as mp:
            # The sample reads the record directly. The dashboard copy adds file writes to every pass.
            mp.setattr(sample.bob.coordinator(), "write_status", lambda force=False: False)
            rows = []
            for s in scenarios:
                rows += sample.play(s)
            return rows
    finally:
        sample.close()


# ------------------------------------------------------------------------------ labels and metrics
def labelled(rows, oracle):
    """The counted rows, each with its label from the oracle, or "unlabelled"."""
    out = []
    for r in rows:
        if not r["counted"]:
            continue
        expected = oracle.get((r["scenario"], r["evidence"])) or []
        match = [label for rule, file, label in expected if (rule, file) == (r["rule"], r["file"])]
        out.append(dict(r, label=match[0] if match else "unlabelled"))
    return out


def check(rows, oracle):
    """What fails the sample, each naming its scenario: a finding the oracle does not hold, and a
    strong finding it labels false."""
    problems = []
    for r in labelled(rows, oracle):
        if r["label"] == "unlabelled":
            problems.append(f"{r['scenario']}: {r['rule']} {r['file']} ({r['strength']}) is not in the oracle")
        elif r["label"] == "false" and r["strength"] == "strong":
            problems.append(f"{r['scenario']}: {r['rule']} {r['file']} is strong and labelled false")
    return problems


def _cell(row):
    return row["scenario"], row["evidence"], row["rule"], row["file"]


def _score(labels, expected):
    by = Counter(labels)
    total = sum(by.values())
    return {"findings": total, "expected": expected, "real": by["real"], "harmless": by["harmless"],
            "false": by["false"], "unlabelled": by["unlabelled"], "false_alarms": by["false"] + by["unlabelled"],
            "precision_strict": by["real"] / total if total else None,
            "precision_lenient": (by["real"] + by["harmless"]) / total if total else None,
            "recall": by["real"] / expected if expected else None}


def metrics(rows, oracle, scenarios):
    """Score one scenario/evidence/rule/file cell once, as in the oracle. Unexpected calls
    count against precision. Only real expectations enter recall. No denominator gives None."""
    ids = {s.id for s in scenarios}
    observed = {_cell(r): r["label"] for r in labelled(rows, oracle) if r["scenario"] in ids}
    expected = {(sid, evidence, rule, file) for (sid, evidence), labels in oracle.items() if sid in ids
                for rule, file, label in labels if label == "real"}
    result = _score(observed.values(), len(expected))
    result["scenarios"] = len(ids)
    result["by_rule"] = {rule: _score((label for key, label in observed.items() if key[2] == rule),
                                      sum(key[2] == rule for key in expected)) for rule in COUNTED}
    result["misses"] = [(sid, rule, file) for sid, _, rule, file in sorted(expected - observed.keys())]
    return result


def table(rows, oracle, scenarios):
    """The figures overall and per rule, and the cases that disagreed with the labels."""
    m = metrics(rows, oracle, scenarios)
    lines = [f"team sample: {m['scenarios']} scenarios, {m['findings']} cells counted",
             "rule       real harmless false unexpected expected  strict lenient  recall"]
    for rule, score in [("all", m), *m["by_rule"].items()]:
        counts = "".join(f"{score[key]:>{width}}" for key, width in
                         (("real", 6), ("harmless", 9), ("false", 6), ("unlabelled", 11), ("expected", 9)))
        rates = [score[key] for key in ("precision_strict", "precision_lenient", "recall")]
        lines.append(f"{rule:<8}{counts}" + "".join(f"{('N/A' if rate is None else f'{rate:.3f}'):>8}" for rate in rates))
    ids = {s.id for s in scenarios}
    for row in labelled(rows, oracle):
        if row["scenario"] in ids and row["label"] != "real":
            lines.append(f"{row['label']}: " + json.dumps(row, sort_keys=True))
    for sid, rule, file in m["misses"]:
        lines.append(f"missed: {sid} {rule} {file}")
        for row in rows:
            if (row["scenario"], row["rule"], row["file"]) == (sid, rule, file):
                lines.append("  observed: " + json.dumps(row, sort_keys=True))
    return "\n".join(lines)
