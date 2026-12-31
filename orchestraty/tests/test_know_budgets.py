"""The budgets of orch why, trail, blame, review, merge-plan, brief, digest and stats: each command,
against one large made-up record (70 sessions, 15,000 findings, 100,000 changes) of a repository
with 20 open branches, answers within the time its user page states."""
import json
import os
import statistics
import subprocess
import time
import types
import warnings

import pytest

from conftest import GIT_SWITCHES
from helpers import within_budget
from orchestraty import cli, config
from orchestraty.coordinator.record import Record
from orchestraty.know import merges
from orchestraty.paths import State
from orchestraty.rules.overlap import Finding

pytestmark = pytest.mark.heavy

NS = 1_000_000_000
HOUR = 3600
OPEN, MERGED = 20, 50                     # sessions on open branches, and on branches merged into main
MODULES = 40


def _git_env(home):
    empty = home / "gitconfig"
    empty.write_text("", encoding="utf-8")
    return dict(os.environ, GIT_CONFIG_GLOBAL=str(empty), GIT_CONFIG_SYSTEM=str(empty), GIT_CONFIG_NOSYSTEM="1",
                GIT_TERMINAL_PROMPT="0")


def _git(top, env, *args, data=None):
    proc = subprocess.run(["git"] + GIT_SWITCHES + list(args), cwd=top, input=data, capture_output=True, env=env,
                          timeout=300)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    return proc.stdout.decode("utf-8").strip()


def module(i, extra=""):
    return "".join(f"def f{i}_{j}(a, b{extra if j == 0 else ''}):\n    return a + b\n\n\n" for j in range(5))


class Stream:
    """A git fast-import stream: commits with their files inline, and the refs to them."""

    def __init__(self):
        self.parts, self.marks = [], 0

    def commit(self, ref, parent, files, when, message="work"):
        self.marks += 1
        msg = message.encode("utf-8")
        head = (f"commit {ref}\nmark :{self.marks}\nauthor Test <t@example.com> {when} +0000\n"
                f"committer Test <t@example.com> {when} +0000\ndata {len(msg)}\n").encode("utf-8") + msg + b"\n"
        if parent:
            head += f"from :{parent}\n".encode("utf-8")
        for path, text in files.items():
            body = text.encode("utf-8")
            head += f"M 100644 inline {path}\ndata {len(body)}\n".encode("utf-8") + body + b"\n"
        self.parts.append(head)
        return self.marks

    def reset(self, ref, mark):
        self.parts.append(f"reset {ref}\nfrom :{mark}\n\n".encode("utf-8"))

    def bytes(self):
        return b"".join(self.parts) + b"done\n"


def build(base):
    """The repository shop, with its history and branches, and a state folder whose record holds
    70 sessions of it, 15,000 findings, 100,000 changes, notes, labels and the commits each made."""
    now = int(time.time())
    t0 = now - 20 * HOUR
    env = _git_env(base)
    top = base / "shop"
    top.mkdir()
    _git(top, env, "init", "-q")
    s = Stream()
    files = {f"shop/m{i}.py": module(i) for i in range(MODULES)}
    files.update({f"shop/u{i}.py": f"from shop.m{i} import f{i}_1\n\n\ndef use{i}():\n    return f{i}_1(1, 2)\n"
                  for i in range(MODULES)})
    files.update({f"tests/test_m{i}.py": f"from shop.m{i} import f{i}_2\n\n\ndef test_{i}():\n    assert f{i}_2(1, 1)\n"
                  for i in range(10)})
    files["shop/__init__.py"] = ""
    files["shop/log.py"] = "LOG = []\n"
    tip = s.commit("refs/heads/main", None, files, t0 - 2 * HOUR, "the shop")
    log = ["LOG = []"]
    merged = {}
    for k in range(OPEN, OPEN + MERGED):                     # each merged session's commit, on main
        log.append(f"LOG.append({k})")
        tip = s.commit("refs/heads/main", tip, {"shop/log.py": "\n".join(log) + "\n",
                                                f"shop/m{k % MODULES}.py": module(k % MODULES) + f"# {k}\n"},
                       t0 + (k - OPEN) * 60)
        merged[k] = tip
        s.reset(f"refs/heads/done-{k}", tip)
    main_tip = tip
    opened = {}
    for i in range(OPEN):                                   # 20 open branches: 15 from main, 5 on another
        start = opened[i - 15][1] if i >= 15 else main_tip
        one = s.commit(f"refs/heads/feat-{i:02d}", start, {f"shop/m{i}.py": module(i, ", c")}, t0 + HOUR + i * 60)
        two = s.commit(f"refs/heads/feat-{i:02d}", one,
                       {f"shop/new{i}.py": f"from shop.m{(i + 1) % OPEN} import f{(i + 1) % OPEN}_0\n\n\n"
                                           f"def g{i}():\n    return f{(i + 1) % OPEN}_0(1, 2)\n"},
                       t0 + HOUR + i * 60 + 30)
        opened[i] = (one, two, start)
    _git(top, env, "fast-import", "--quiet", data=s.bytes())
    _git(top, env, "checkout", "-q", "-f", "main")
    shas = {}
    for line in _git(top, env, "for-each-ref", "--format=%(refname:short) %(objectname)").splitlines():
        name, sha = line.split()
        shas[name] = sha

    def rev(spec):
        return _git(top, env, "rev-parse", spec)
    state = State(str(base / "state"))
    state.make()
    common = str(top / ".git")
    config.watch(state, common)
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(common)
        sids = [f"S{n:02d}" for n in range(OPEN + MERGED)]
        for n, sid in enumerate(sids):
            branch = f"feat-{n:02d}" if n < OPEN else f"done-{n}"
            base_commit = (rev(f"feat-{n:02d}~2") if n < OPEN else rev(f"done-{n}~1"))
            rec.put_session({"id": sid, "agent": ("claude", "codex")[n % 2], "repo_id": rid,
                             "cwd": str(base / f"wt-{n}"), "worktree": str(base / f"wt-{n}"), "branch": branch,
                             "base_commit": base_commit, "base_guessed": 0, "started": (t0 + n * 60) * NS,
                             "last_seen": (now - HOUR) * NS, "state": "live" if n < OPEN else "ended", "turn": "",
                             "note": ""})
            if n < OPEN:
                rec.put_changes(sid, {f"shop/m{n}.py": "M", f"shop/new{n}.py": "A"}, [], [
                    {"symbol": f"shop/m{n}.py::f{n}_0", "kind": "modified", "change": "signature",
                     "contract": "breaking", "reasons": ["new required parameter c"], "file": f"shop/m{n}.py",
                     "lines": [1, 2], "moved_from": "", "language": "python"}])
                commits = [rev(f"feat-{n:02d}~1"), rev(f"feat-{n:02d}")]
                when = [t0 + HOUR + n * 60, t0 + HOUR + n * 60 + 30]
            else:
                rec.put_changes(sid, {"shop/log.py": "M"}, [], [])
                commits, when = [rev(f"done-{n}")], [t0 + (n - OPEN) * 60]
            for c, w in zip(commits, when):
                rec.db.execute("INSERT INTO session_commits (session_id, repo_id, commit_id, patch_id, commit_time, "
                               "recorded, how) VALUES (?, ?, ?, '', ?, ?, 'reflog')", (sid, rid, c, w * NS, w * NS))
            ready = (t0 + HOUR + n * 60 + 40) if n < OPEN else (t0 + (n - OPEN) * 60 + 5)
            rec.db.execute("INSERT INTO changes (ts, kind, session_id, finding_key, ref) VALUES (?, ?, ?, ?, NULL)",
                           (ready * NS, merges.READY, sid, json.dumps({"branch": branch, "commit": commits[-1],
                                                                       "how": "pushed"})))
            if n >= OPEN:
                rec.db.execute("INSERT INTO changes (ts, kind, session_id, finding_key, ref) VALUES (?, ?, ?, ?, NULL)",
                               ((ready + 600) * NS, merges.MERGED, sid,
                                json.dumps({"branch": branch, "commit": commits[-1], "how": "fast-forward",
                                            "into": "main"})))
        keys, live = [], []
        for i in range(OPEN - 1):                            # each open branch uses the next one's change
            j = i + 1
            f = Finding(f"O3|shop/m{j}.py::f{j}_0|{sids[j]}|{sids[i]}|shop/new{i}.py", "O3", "strong",
                        tuple(sorted((sids[j], sids[i]))), changer=sids[j], receiver=sids[i],
                        symbol=f"shop/m{j}.py::f{j}_0", file=f"shop/new{i}.py",
                        detail={"symbol": f"shop/m{j}.py::f{j}_0", "kind": "modified", "moved_to": "", "latent": False,
                                "reasons": ["new required parameter c"],
                                "uses": [{"symbol": f"shop/new{i}.py::g{i}", "lines": [5]}]})
            rec.put_finding(rid, f, (t0 + 2 * HOUR + i) * NS)
            live.append(f.key)
        n = 0
        while len(keys) + len(live) < 15_000:
            a, b = sids[n % 70], sids[(n * 7 + 3) % 70]
            b = sids[(n + 1) % 70] if a == b else b
            pair = tuple(sorted((a, b)))
            f = Finding(f"O1|shop/u{n % MODULES}.py|{pair[0]}|{pair[1]}|{n}", "O1", "weak", pair,
                        file=f"shop/u{n % MODULES}.py", detail={"file": f"shop/u{n % MODULES}.py"})
            rec.put_finding(rid, f, (t0 + (n % 60_000)) * NS)
            keys.append(f.key)
            n += 1
        for k, key in enumerate(keys[:-280]):                 # all but 280 resolved
            rec.resolve_finding(key, (t0 + 3 * HOUR + k % 30_000) * NS)
        n = 0
        while rec.last_change() < 100_000:                   # resolved, seen again, and resolved again
            key, ts = keys[(n * 13) % (len(keys) - 280)], (t0 + 4 * HOUR + n % 40_000) * NS
            row = rec.finding(key)
            rec.put_finding(rid, Finding(key, row["rule"], row["strength"], tuple(row["sessions"]),
                                         file=row["file"], detail=row["detail"]), ts)
            rec.resolve_finding(key, ts + NS)
            n += 1
        for m, key in enumerate(live + keys[:3000]):            # notes, delivered
            receiver = key.split("|")[3]
            rec.add_note(key, receiver, "next", f"slots/{receiver}/next-{m}.json", "Orchestraty: a note.",
                         (t0 + 2 * HOUR + m) * NS)
        rec.mark_written([x["id"] for x in rec.notes()], (t0 + 5 * HOUR) * NS)
        for slot in rec.slots_with(["written"]):
            rec.mark_delivered(slot, (t0 + 6 * HOUR) * NS)
        for m, key in enumerate(keys[:400]):
            rec.add_label(key, ("real", "harmless", "false")[m % 3], "", (t0 + 7 * HOUR + m) * NS)
        rows = []
        for n in range(OPEN, OPEN + MERGED):                 # the merged sessions' start, edit and end
            folder = str(base / f"wt-{n}")
            for d, event in ((0, "SessionStart"), (30, "PostToolUse"), (60, "SessionEnd")):
                rows.append(((t0 + n * 60 + d) * NS, "claude", event, sids[n], "Edit" if d == 30 else None,
                             f"m{n}-{d}", folder, os.path.join(folder, "shop", "log.py") if d == 30 else None))
        for m in range(20_000):                              # the open sessions' edits of the day
            sid = sids[m % OPEN]
            rows.append(((t0 + HOUR + m) * NS, "claude", "PostToolUse", sid, "Edit", f"t{m}",
                         str(base / f"wt-{m % OPEN}"), str(base / f"wt-{m % OPEN}" / f"shop/m{m % OPEN}.py")))
        rec.db.executemany("INSERT INTO events (ts, agent, event, session_id, tool_name, tool_use_id, cwd, file_path) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        assert rec.db.execute("SELECT COUNT(*) FROM findings").fetchone()[0] == 15_000
        assert rec.db.execute("SELECT COUNT(*) FROM changes").fetchone()[0] >= 100_000
        assert len(rec.sessions()) == 70
    rec.close()
    return types.SimpleNamespace(state=state, top=top, env=env, keys=keys, live=live, sids=sids)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return build(tmp_path_factory.mktemp("budgets"))


@pytest.fixture
def orch(world, monkeypatch, capsys):
    """orch on the large record, from the repository: (exit code, what it printed). run.processes:
    how many processes its last run started (git: these commands run nothing else)."""
    monkeypatch.setenv("ORCH_HOME", world.state.root)
    for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM"):
        monkeypatch.setenv(name, world.env[name])
    monkeypatch.chdir(world.top)
    started, real = [], subprocess.Popen

    class Spy(real):
        def __init__(self, args, *rest, **options):
            started.append(args)
            super().__init__(args, *rest, **options)
    monkeypatch.setattr(subprocess, "Popen", Spy)

    def run(*argv):
        capsys.readouterr()
        del started[:]
        code = cli.main(list(argv))
        run.processes = len(started)
        return code, capsys.readouterr().out
    return run


def git_start_ms():
    """How long a git process takes here to start and end: the median of nine git --version."""
    times = []
    for _ in range(9):
        began = time.perf_counter()
        subprocess.run(["git", "--version"], capture_output=True, check=True, timeout=60)
        times.append((time.perf_counter() - began) * 1000)
    return statistics.median(times)


def timed(orch, budget_ms, *argv, check=None):
    """within_budget's measure: the slowest of three runs of orch `argv`, after one to warm up (which
    builds the code graph of the repository's default branch once, for the commands that use it).

    A process takes far longer to start on Windows than on Linux or macOS: git about 40 ms on a CI
    machine, against a few, and orch brief runs 70 of them, orch review and merge-plan 53. There, as
    the plugin's timing test holds its hook to what it adds once Git Bash has started, each run is
    held to what it takes besides starting its git processes, and the whole times are left in the
    log as a warning."""
    def measure():
        code, out = orch(*argv)
        assert code == 0, out
        start = git_start_ms() if os.name == "nt" else 0.0
        times, held = [], []
        for _ in range(3):
            began = time.perf_counter()
            code, out = orch(*argv)
            took = (time.perf_counter() - began) * 1000
            assert code == 0
            times.append(took)
            held.append(took - orch.processes * start)
        if check is not None:
            check(out)
        text = f"orch {' '.join(argv)}: " + ", ".join(f"{t:.0f} ms" for t in times)
        if start:
            text += f", each with {orch.processes} git processes, which take {start:.0f} ms each to start here"
        return max(held), budget_ms, text
    times = within_budget(measure)
    if os.name == "nt":
        warnings.warn(UserWarning("Windows timings, " + times))
    return times


def test_orch_why_in_under_300_ms(orch, world):
    timed(orch, 300.0, "why", world.live[0], check=lambda out: world.live[0].split("|")[1] in out)
    timed(orch, 300.0, "why", "--json", check=lambda out: len(json.loads(out)["findings"]) == 5)


def test_orch_trail_of_a_day_in_under_3_seconds_and_one_session_in_under_1(orch, world):
    def every(out):
        assert len(json.loads(out)["repositories"][0]["sessions"]) == 70
    timed(orch, 3000.0, "trail", "--json", check=every)
    timed(orch, 3000.0, "trail")
    timed(orch, 1000.0, "trail", "--session", "S00", check=lambda out: "feat-00" in out)


def test_orch_blame_of_a_file_50_sessions_made_in_under_1_second(orch, world):
    def every(out):
        data = json.loads(out)
        assert len(data["commits"]) == 51 and sum(1 for c in data["commits"] if c["sessions"]) == 50
    timed(orch, 1000.0, "blame", "shop/log.py", "--json", check=every)


def test_orch_review_of_20_open_branches_in_under_2_seconds(orch, world):
    timed(orch, 2000.0, "review", "--json", check=lambda out: len(json.loads(out)["branches"]) == 20)


def test_orch_merge_plan_of_20_open_branches_in_under_2_seconds(orch, world):
    timed(orch, 2000.0, "merge-plan", "--json", check=lambda out: json.loads(out)["branches"] == 20)


def test_orch_brief_in_under_2_seconds(orch, world):
    def placed(out):
        data = json.loads(out)
        assert data["plan"]["steps"] >= 1 and [e["session"] for e in data["made_by"]] == ["S00"]
    timed(orch, 2000.0, "brief", "feat-00", "--json", check=placed)
    timed(orch, 2000.0, "brief", "feat-17")


def test_orch_digest_of_a_day_in_under_3_seconds(orch, world):
    def every(out):
        sections = json.loads(out)["repositories"][0]["sections"]
        assert sections["sessions"]["count"] == 70 and sections["merged"]["count"] == 50
    timed(orch, 3000.0, "digest", "--json", check=every)
    timed(orch, 3000.0, "digest")


def test_orch_stats_in_under_1_second(orch, world):
    def every(out):
        week = json.loads(out)["weeks"][0]
        assert week["findings"]["total"] == 15_000 and week["know"]["merged"] == 50
    timed(orch, 1000.0, "stats", "--json", check=every)
    timed(orch, 1000.0, "stats")
