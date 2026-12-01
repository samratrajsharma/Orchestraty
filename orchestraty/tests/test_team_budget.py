"""Teammates' branches are compared within a budget per coordinator pass, so a pass stays short and
local agents' events are not kept waiting while many branches are compared after the default
branch moves; a branch not compared in this pass stays as it was until a later one."""
import time
from types import SimpleNamespace

from orchestraty.coordinator import team as cteam


def admitted(branches):
    sessions = tuple(SimpleNamespace(pushed=SimpleNamespace(ref=f"refs/heads/{b}", tip="t" + b), id=f"s-{i}",
                                     ticket="", line="", agent="claude", state="live", turn="", last_seen=100,
                                     claims=())
                     for i, b in enumerate(branches))
    record = SimpleNamespace(sessions=sessions, written=100)
    return [("alice", "7f3a9c2e41b0", None, SimpleNamespace(record=record))]


def test_branches_not_compared_within_the_budget_wait_for_a_later_pass(tmp_path, monkeypatch):
    branches = [f"feat/b{n}" for n in range(6)]
    tips = {b: ("tip-" + b, 100) for b in branches}
    monkeypatch.setattr(cteam, "_refs", lambda shadow, remote_name: ("default-1", tips))
    compared = []

    def slow_facts(self, shadow, remote_name, branch, sid, tip, default, previous_base):
        key = (shadow.path, remote_name, branch)
        known = self._facts.get(key)
        if known is None or known[0] != (tip, default):
            time.sleep(0.2)                                # a merge-base and a trial merge
            compared.append(branch)
            self._facts[key] = ((tip, default), ("base", "", "base", tip))
        return self._facts[key][1]

    monkeypatch.setattr(cteam.TeamWork, "_commit_facts", slow_facts)
    work = cteam.TeamWork(SimpleNamespace(root=str(tmp_path)))
    monkeypatch.setattr(cteam.remote, "Shadow", lambda state, common_dir: SimpleNamespace(path=str(tmp_path)))
    started = time.monotonic()
    first = work.settle("c", "origin", admitted(branches), "bob", set(branches), 200, budget=0.3)
    assert time.monotonic() - started < 1.0                # not all six: 1.2 s of comparing
    assert 2 <= len(compared) < 6
    assert {f.branch for f in first.values() if f.pending} == set(branches) - set(compared)
    for _ in range(5):
        work.settle("c", "origin", admitted(branches), "bob", set(branches), 200, budget=0.3)
    assert sorted(compared) == sorted(branches)            # each compared once, over later passes
    full = work.settle("c", "origin", admitted(branches), "bob", set(branches), 200)
    assert not any(f.pending for f in full.values())
