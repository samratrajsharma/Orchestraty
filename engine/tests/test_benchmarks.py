"""The index benchmark, on a small synthetic repository."""
import os
import subprocess
import sys

import pytest

BENCHMARKS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "benchmarks")
sys.path.insert(0, BENCHMARKS)
import index_bench  # noqa: E402


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    repo = str(tmp_path_factory.mktemp("synth") / "repo")
    return repo, index_bench.make(repo, total=200, seed=3, packages=2, modules=6)


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout


def test_the_synthetic_repository_is_one_commit_with_nothing_checked_out(synth):
    repo, n = synth
    listed = git(repo, "ls-tree", "-r", "--name-only", "HEAD").split()
    assert len(listed) == n and git(repo, "rev-list", "--count", "HEAD").strip() == "1"
    share = {ext: sum(p.endswith(ext) for p in listed) / n for ext in (".py", ".ts", ".json")}
    assert 0.55 < share[".py"] < 0.7 and 0.15 < share[".ts"] < 0.25 and 0.15 < share[".json"] < 0.25, share
    assert os.listdir(repo) == [".git"]


def test_its_modules_parse_and_bind_to_each_other(synth):
    repo, _ = synth
    t, counts = index_bench.time_index(repo, cap=120)
    assert counts["files"] == 120 and counts["python"] > 60 and counts["typescript"] > 10, counts
    assert counts["edges"] > counts["symbols"]
    assert list(t) == ["list files (git ls-tree)", "read blobs (git cat-file)", "decode", "parse Python",
                       "parse TypeScript", "build graph", "total"]
    from orch_engine.config import Config
    from orch_engine.pipeline import build_index_at
    idx = build_index_at(repo, "HEAD", Config(data_dir=str(os.path.dirname(repo)), use_cache=False), use_cache=False)
    assert not [pf.file for pf in idx.parsed_files if pf.error]
    evidence = {idx.graph.edge_info(s, d)["evidence"] for s, d, _ in idx.graph.all_edges("calls")}
    assert {"same_file", "import", "import_alias", "module_attr", "self_method", "constructor",
            "instance"} <= evidence, evidence

