"""A commit with more files than the engine reads: its index holds what the sessions change,
the files that import it, their folders and areas, and then the rest in path order."""
import time

import pytest

from helpers import spool_event
from orch_engine.config import Config
from orch_engine.ingest import commit_files
from orchestraty import config
from orchestraty.coordinator import main as cmain
from orchestraty.livemap import index
from orchestraty.livemap.map import LiveMap
from orchestraty.paths import State

FILES = {
    **{f"aa/f{i}.py": f"def f{i}():\n    return {i}\n" for i in range(1, 6)},
    "mm/__init__.py": "",
    "mm/noise.py": "def noise():\n    return 'billing'\n",                  # names it, imports nothing
    "mm/user.py": "from zz.billing import total\n\n\ndef run():\n    return total(1)\n",
    "zz/__init__.py": "",
    "zz/billing.py": "def total(x):\n    return x\n",
    "zz/tax.py": "def tax(x):\n    return x\n",
}
BROKEN = "def total(x, rate):\n    return x * rate\n"


@pytest.fixture
def state(state_root):
    return State(str(state_root))


@pytest.fixture
def big(tmp_path, git):
    """A repository of 11 files, which is "large" once the cap is lowered below that."""
    path = tmp_path / "big"
    for rel, text in FILES.items():
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_text(text, encoding="utf-8")
    git(path, "init", "-q")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "base")
    return path


def files_of(idx):
    return sorted(pf.file for pf in idx.parsed_files)


def test_choose_takes_the_changed_files_their_importers_and_their_folders_first(big, git):
    sha = git(big, "rev-parse", "HEAD")
    code, docs, _ = commit_files(str(big), sha, max_files=10 ** 9)
    chosen, _ = index.choose(str(big), sha, code, docs, {"zz/billing.py"}, 4)
    assert [p for p, _ in chosen] == ["mm/user.py", "zz/__init__.py", "zz/billing.py", "zz/tax.py"]
    # mm/noise.py names billing but not zz: no import of it, so it waits with the rest
    chosen, _ = index.choose(str(big), sha, code, docs, {"zz/billing.py"}, 5)
    assert [p for p, _ in chosen][0] == "aa/f1.py"
    chosen, _ = index.choose(str(big), sha, code, docs, set(), 4)       # nothing changed yet: path order
    assert [p for p, _ in chosen] == ["aa/f1.py", "aa/f2.py", "aa/f3.py", "aa/f4.py"]


def test_a_search_for_importers_that_times_out_only_loses_the_importers(big, git, monkeypatch):
    import subprocess

    def stalled(*args, **kwargs):
        raise subprocess.TimeoutExpired("git grep", 120)
    monkeypatch.setattr(index, "_git_bytes", stalled)
    sha = git(big, "rev-parse", "HEAD")
    code, docs, _ = commit_files(str(big), sha, max_files=10 ** 9)
    chosen, _ = index.choose(str(big), sha, code, docs, {"zz/billing.py"}, 4)
    assert [p for p, _ in chosen] == ["aa/f1.py", "zz/__init__.py", "zz/billing.py", "zz/tax.py"]


def test_a_bare_repository_is_scoped_the_same_way(big, git, tmp_path):
    """Cloud agents' branches are read from a bare shadow repository: the same choice applies."""
    bare = tmp_path / "shadow.git"
    git(tmp_path, "clone", "-q", "--bare", str(big), str(bare))
    sha = git(big, "rev-parse", "HEAD")
    config = Config(data_dir=str(tmp_path / "engine"), use_cache=False)
    idx, capped = index.build_commit(str(bare), sha, config, frozenset({"zz/billing.py"}), cap=4)
    assert capped and files_of(idx) == ["mm/user.py", "zz/__init__.py", "zz/billing.py", "zz/tax.py"]


def test_a_commit_within_the_cap_is_indexed_whole(big, git, tmp_path):
    sha = git(big, "rev-parse", "HEAD")
    idx, capped = index.build_commit(str(big), sha, Config(data_dir=str(tmp_path / "engine"), use_cache=False))
    assert not capped and len(idx.parsed_files) == len(FILES)


def test_a_commit_is_parsed_and_bound_with_the_cycle_collector_paused(big, git, tmp_path, monkeypatch):
    """See orch_engine.collector: a capped commit and a whole one of a bare repository alike."""
    import gc
    seen = []
    for name in ("parse_file", "build_graph"):
        monkeypatch.setattr(index, name, lambda *a, _real=getattr(index, name), **k: (seen.append(gc.isenabled()),
                                                                                       _real(*a, **k))[1])
    bare = tmp_path / "shadow.git"
    git(tmp_path, "clone", "-q", "--bare", str(big), str(bare))
    sha = git(big, "rev-parse", "HEAD")
    config = Config(data_dir=str(tmp_path / "engine"), use_cache=False)
    gc.enable()
    assert index.build_commit(str(bare), sha, config, frozenset({"zz/billing.py"}), cap=4)[1]
    assert not index.build_commit(str(bare), sha, config)[1]
    assert len(seen) == (4 + 1) + (len(FILES) + 1) and not any(seen)     # parses, then the graph, twice
    assert gc.isenabled()


def test_the_index_follows_what_sessions_change(big, git, state, monkeypatch):
    monkeypatch.setattr(index, "CAP", 6)
    lm = LiveMap(state)
    base = git(big, "rev-parse", "HEAD")
    lm.track({"id": "a", "agent": "claude", "worktree": str(big), "cwd": str(big), "base_commit": base}, "repo")
    lm.refresh("a")
    assert lm.indexes.wait(120)
    first = lm.indexes.get("repo", base, str(big))
    assert files_of(first) == ["aa/f1.py", "aa/f2.py", "aa/f3.py", "aa/f4.py", "aa/f5.py", "mm/__init__.py"]
    [cap] = [e["reason"] for e in first.not_analysed if e["reason"].startswith("file cap")]
    assert cap == "file cap (6) reached: 5 files outside the areas sessions change are not analysed"

    # the session breaks zz/billing.py's total: its first area is read at once, with total's importer
    (big / "zz" / "billing.py").write_text(BROKEN, encoding="utf-8")
    lm.refresh("a")
    assert lm.indexes.wait(120)
    second = lm.indexes.get("repo", base, str(big))
    assert files_of(second) == ["aa/f1.py", "aa/f2.py", "mm/user.py", "zz/__init__.py", "zz/billing.py",
                                "zz/tax.py"]
    assert second.serial > first.serial
    assert {pf.file: pf for pf in second.parsed_files}["aa/f1.py"] is \
        {pf.file: pf for pf in first.parsed_files}["aa/f1.py"]          # kept, not parsed again
    assert "mm/user.py::run" in set(lm.graph("a").callers("zz/billing.py::total"))

    # a change in another place waits for REBUILD_SECONDS, then the index follows it too
    (big / "mm" / "noise.py").write_text("def noise():\n    return 'nothing'\n", encoding="utf-8")
    lm.refresh("a")
    assert lm.indexes.wait(120)
    assert lm.indexes.get("repo", base, str(big)) is second
    later = time.monotonic() + index.REBUILD_SECONDS + 1
    lm.indexes.clock = lambda: later
    lm.graph("a")                                                     # any read of the index starts it
    assert lm.indexes.wait(120)
    third = lm.indexes.get("repo", base, str(big))
    assert third is not second and {"mm/noise.py", "zz/billing.py", "mm/user.py"} <= set(files_of(third))


@pytest.fixture
def two(state, big, git, tmp_path, monkeypatch):
    """The large repository, watched, with two worktrees and a hooked session in each."""
    monkeypatch.setattr(index, "CAP", 6)
    config.watch(state, str(big / ".git"))
    wa, wb = tmp_path / "wt-a", tmp_path / "wt-b"
    git(big, "worktree", "add", "-q", "-b", "feat-a", str(wa))
    git(big, "worktree", "add", "-q", "-b", "feat-b", str(wb))
    spool_event(state.root, "A", "SessionStart", wa)
    spool_event(state.root, "B", "SessionStart", wb)
    c = cmain.Coordinator(state)
    c.step()
    assert c.livemap.indexes.wait(120)
    yield c, wa, wb
    c.close()


def edit(state, c, sid, top, rel, text):
    path = top / rel
    path.write_text(text, encoding="utf-8")
    spool_event(state.root, sid, "PostToolUse", top, tool_name="Edit", file_path=str(path))
    c.step()
    c.livemap.indexes.wait(120)
    c._last_scan = None
    c.step()
    c.livemap.indexes.wait(120)
    c._last_scan = None
    c.step()


def test_a_breaking_change_is_found_past_the_cap(state, two):
    """Neither zz/billing.py nor mm/user.py is among the first files in path order: the
    sessions' changes bring them in, and B hears about A's breaking change."""
    c, wa, wb = two
    edit(state, c, "A", wa, "zz/billing.py", BROKEN)
    edit(state, c, "B", wb, "mm/user.py", "from zz.billing import total\n\n\ndef run():\n    return total(2)\n")
    o3 = [f for f in c.record.findings() if f["rule"] == "O3" and not f["detail"].get("latent")]
    assert [(f["changer"], f["receiver"], f["file"]) for f in o3] == [("A", "B", "mm/user.py")]
