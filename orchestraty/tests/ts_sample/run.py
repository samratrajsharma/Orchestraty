"""The runner of the TypeScript sample: every scenario in turn, on one repository of the shop and
one coordinator, with TypeScript contracts on and either the compiler (the pinned TypeScript of
tests/fixtures/ts) or the source fallback (no compiler found). A scenario starts sessions A and B
in worktrees of their own from the shop's commit, writes A's files and then B's as their edit
events say, waits for both sessions' TypeScript runs, and keeps one row per finding between the
two. Then both sessions end and their worktrees go. The base commit is the same for every
scenario, so the compiler declares it once.

    rows = run(scenarios, tmp, compiler=True)

A row counts for the metrics when its rule is O2, O3 or O4 and it is about a file B is changing
(not latent): the oracle's cells. Precision is the share of the cells found that the oracle
expects; recall, the share of the oracle's cells found.
"""
import contextlib
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from helpers import spool_event
from orchestraty import config
from orchestraty.coordinator import main as cmain
from orchestraty.livemap import typescript
from orchestraty.paths import State
from ts_sample import catalog
from ts_sample.oracle import ORACLE

COUNTED = ("O2", "O3", "O4")
BIN = Path(__file__).resolve().parents[1] / "fixtures" / "ts" / "node_modules" / ".bin"
TSC = BIN / ("tsc.cmd" if os.name == "nt" else "tsc")
GIT_SWITCHES = ["-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false",
                "-c", "maintenance.auto=false", "-c", "gc.auto=0"]


@contextlib.contextmanager
def isolated(tmp, compiler):
    """A module-wide run with its own state, home, agent config and git config folders (the
    per-test isolation is not set up yet when it runs), and the compiler on PATH or none at all."""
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
        mp.setenv("GIT_CEILING_DIRECTORIES", str(tmp.parent))
        mp.setenv("ORCH_NO_COORDINATOR", "1")
        if compiler:
            mp.setenv("PATH", str(BIN) + os.pathsep + os.environ.get("PATH", ""))
        else:
            mp.setattr(typescript, "compiler", lambda worktree: None)
        mp.chdir(tmp / "cwd")
        yield tmp


def git(cwd, *args):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="t@example.com")
    proc = subprocess.run(["git"] + GIT_SWITCHES + list(args), cwd=cwd, capture_output=True, env=env, timeout=120)
    if proc.returncode != 0:
        raise AssertionError(f"git {args} failed: {proc.stderr.decode('utf-8', 'replace')}")
    return proc.stdout.decode("utf-8").strip()


class Sample:
    def __init__(self, tmp):
        self.tmp = Path(tmp)
        self.repo = self.tmp / "shop"
        shutil.copytree(catalog.FIXTURE, self.repo)
        git(self.repo, "init", "-q")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "the shop")
        self.state = State(str(self.tmp / "orch-home"))
        config.watch(self.state, str(self.repo / ".git"))
        typescript.save_settings(self.state, str(self.repo / ".git"), on=True, timeout=120)
        self.c = cmain.Coordinator(self.state)
        self.c.write_status = lambda force=False: False      # the sample reads the record itself

    def close(self):
        self.c.close()

    def write(self, sid, top, files):
        for rel, body in files.items():
            path = top / rel
            if body is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(body.encode("utf-8"))
            spool_event(self.state.root, sid, "PostToolUse", top, tool_name="Edit", file_path=str(path))
        self.c.step()

    def settle(self, sids):
        """Until both sessions' TypeScript runs are done for what they hold now."""
        for _ in range(1200):
            self.c.livemap.indexes.wait(120)
            self.c._last_scan = None
            self.c.step()
            if not self.c.livemap.ts.busy() and all(s in typescript.runs(self.state) for s in sids):
                break
            time.sleep(0.05)
        for _ in range(2):
            self.c._last_scan = None
            self.c.step()

    def play(self, n, s):
        a, b = f"A{n}", f"B{n}"
        tops = {a: self.tmp / f"wt-a{n}", b: self.tmp / f"wt-b{n}"}
        for sid, top in tops.items():
            git(self.repo, "worktree", "add", "-q", "-b", f"s{n}-{sid}", str(top))
            spool_event(self.state.root, sid, "SessionStart", top)
        self.c.step()
        assert self.c.livemap.indexes.wait(120)
        self.write(a, tops[a], s.change)
        self.write(b, tops[b], s.edits)
        self.settle((a, b))
        source = typescript.runs(self.state)[a]["source"]
        rows = []
        for f in self.c.record.findings():
            if set(f["sessions"]) != {a, b}:
                continue
            d = f["detail"]
            rows.append({"scenario": s.id, "rule": f["rule"], "file": f["file"], "strength": f["strength"],
                         "symbol": f["symbol"], "latent": bool(d.get("latent")), "reasons": list(d.get("reasons", [])),
                         "source": d.get("source", ""), "counted": f["rule"] in COUNTED and not d.get("latent")})
        for sid, top in tops.items():
            spool_event(self.state.root, sid, "SessionEnd", top)
            git(self.repo, "worktree", "remove", "--force", str(top))
        self.c.step()
        return source, rows


def run(scenarios, tmp):
    """Every scenario in turn on one sample: {"sources": {scenario id: A's run source}, "rows"}."""
    sample = Sample(tmp)
    try:
        sources, rows = {}, []
        for n, s in enumerate(scenarios, 1):
            sources[s.id], found = sample.play(n, s)
            rows += found
        return {"sources": sources, "rows": rows}
    finally:
        sample.close()


# ------------------------------------------------------------------------------ metrics
def cells(rows):
    return {(r["scenario"], r["rule"], r["file"]) for r in rows if r["counted"]}


def expected(scenarios):
    return {(s.id, rule, file) for s in scenarios for rule, file in ORACLE[s.id]}


def metrics(rows, scenarios):
    """Each scenario, rule and file once, for the rows of these scenarios. A cell found that the
    oracle does not hold is false; one it holds that is not found, missed."""
    ids = {s.id for s in scenarios}
    found, wanted = {c for c in cells(rows) if c[0] in ids}, expected(scenarios)
    right = found & wanted
    return {"scenarios": len(scenarios), "expected": len(wanted), "found": len(found), "right": len(right),
            "false": sorted(found - wanted), "missed": sorted(wanted - found),
            "precision": len(right) / len(found) if found else None,
            "recall": len(right) / len(wanted) if wanted else None,
            "scenarios_right": sum(1 for s in scenarios if {c for c in found if c[0] == s.id}
                                   == {c for c in wanted if c[0] == s.id})}


def table(results, scenarios):
    """Markdown: the figures for each path ({path: run's result}), then each scenario's cells."""
    lines = ["| path | scenarios right | findings expected | found | right | false | missed | precision | recall |",
             "|---|---|---|---|---|---|---|---|---|"]
    for path, result in results.items():
        m = metrics(result["rows"], scenarios)
        rate = (lambda x: "n/a" if x is None else f"{x:.2f}")
        lines.append(f"| {path} | {m['scenarios_right']} of {m['scenarios']} | {m['expected']} | {m['found']} | "
                     f"{m['right']} | {len(m['false'])} | {len(m['missed'])} | {rate(m['precision'])} | "
                     f"{rate(m['recall'])} |")
    lines += ["", "| scenario | expected | " + " | ".join(results) + " |", "|---|---|" + "---|" * len(results)]
    for s in scenarios:
        wanted = sorted((r, f) for r, f in ORACLE[s.id])
        row = [s.id, ", ".join(f"{r} {f}" for r, f in wanted) or "nothing"]
        for result in results.values():
            found = sorted((c[1], c[2]) for c in cells(result["rows"]) if c[0] == s.id)
            if found == wanted:
                row.append("right")
            else:
                extra = [f"false {r} {f}" for r, f in found if (r, f) not in wanted]
                gone = [f"missed {r} {f}" for r, f in wanted if (r, f) not in found]
                row.append(", ".join(extra + gone))
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)
