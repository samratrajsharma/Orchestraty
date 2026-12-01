"""The records branch is read within the same limits as record refs: at most 64 writers, and the
4 MiB of records a fetch may read in all, shared with the refs."""
import subprocess

from orchestraty.team import admit, store


class Shadow:
    def __init__(self, path):
        self.path = str(path)

    def exists(self):
        return True

    def git(self, args, raw=False, env=None, data=None):
        proc = subprocess.run(["git", "-C", self.path] + args, input=data, capture_output=True)
        return proc.returncode, proc.stdout if raw else proc.stdout.decode("utf-8", "replace")


def branch_with(tmp_path, files):
    path = tmp_path / "shadow.git"
    subprocess.run(["git", "init", "-q", "--bare", str(path)], check=True)
    shadow = Shadow(path)
    lines = []
    for name, data in files.items():
        _, blob = shadow.git(["hash-object", "-w", "--stdin"], data=data)
        lines.append(f"100644 blob {blob.strip()}\t{name}\n")
    import os
    env = dict(os.environ, GIT_INDEX_FILE=str(tmp_path / "index"))
    subprocess.run(["git", "-C", str(path), "update-index", "--add", "--index-info"], input="".join(lines).encode(),
                   env=env, check=True)
    tree = subprocess.run(["git", "-C", str(path), "write-tree"], env=env, capture_output=True, text=True,
                          check=True).stdout
    env = ["-c", "user.name=a", "-c", "user.email=a@example.com"]
    proc = subprocess.run(["git", "-C", str(path)] + env + ["commit-tree", tree.strip(), "-m", "records"],
                          capture_output=True, text=True, check=True)
    shadow.git(["update-ref", store.STORE.format("origin"), proc.stdout.strip()])
    return shadow


def test_no_more_than_64_writers_are_read(tmp_path):
    files = {f"records/p{n:02d}/{n:012x}.json": b"{}" for n in range(70)}
    out = store.read_branch_writers(branch_with(tmp_path, files), "origin")
    assert len(out) == 70
    assert sum(1 for _, _, tip in out if tip.why == "cap") == 70 - admit.MAX_WRITERS
    assert all(tip.blob is None and tip.commit == "" for _, _, tip in out if tip.why == "cap")


def test_the_byte_budget_is_shared_with_the_refs(tmp_path):
    files = {f"records/p{n}/{n:012x}.json": b"x" * 1000 for n in range(5)}
    out = store.read_branch_writers(branch_with(tmp_path, files), "origin", budget=2500)
    assert [tip.why for _, _, tip in out] == ["", "", "cap", "cap", "cap"]
