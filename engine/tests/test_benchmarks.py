"""The index benchmark and the identity check, on a small synthetic repository."""
import ast
import os
import subprocess
import sys

import pytest

BENCHMARKS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "benchmarks")
sys.path.insert(0, BENCHMARKS)
import identity  # noqa: E402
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


def test_the_identity_check_finds_two_indexes_of_one_engine_identical_and_any_change(synth, tmp_path):
    repo, _ = synth
    before, after = tmp_path / "before.txt", tmp_path / "after.txt"
    counts = identity.dump(repo, str(before), cap=120)
    assert counts["file"] == 120 and counts["edge"] and counts["body hashes"] > counts["file"]
    identity.dump(repo, str(after), cap=120)
    assert identity.compare(str(before), str(after))[0]
    lines = after.read_text(encoding="utf-8").splitlines(True)
    at = next(i for i, line in enumerate(lines) if line.startswith("edge\t"))
    key, (evidence, edge_lines, shapes) = ast.literal_eval(lines[at].split("\t", 1)[1])
    lines[at] = f"edge\t{(key, (evidence, edge_lines + (99999,), shapes))!r}\n"       # one more line
    after.write_text("".join(lines), encoding="utf-8")
    same, _, diffs = identity.compare(str(before), str(after))
    assert not same and diffs[0][0] == at + 1
