"""The first index of a large repository, timed stage by stage.

    python engine/benchmarks/index_bench.py make REPO [--files 200000] [--seed 1]
    python engine/benchmarks/index_bench.py time REPO [--cap 20000] [--repeat 3] [--engine DIR]
    python engine/benchmarks/index_bench.py profile REPO [--cap 20000] [--top 25] [--engine DIR]

``make`` writes a synthetic repository with ``git fast-import``: one commit, nothing checked
out. Of its files 60% are Python modules (services/svcNNN/pkgNN/modNNN.py, with the packages'
__init__.py files), each importing functions of sibling modules and of other services' modules
and calling them, with a class and its methods; 20% are TypeScript components
(services/svcNNN/web/compNNN.ts) importing their siblings; 20% are JSON
(services/svcNNN/config/cfgNNN.json), which the engine lists and leaves out.

``time`` runs the first index of HEAD (orch_engine.pipeline.build_index_at, nothing cached): the
commit's files are listed, their blobs read from git's objects, decoded, parsed and bound into
the code graph. The engine reads at most ``--cap`` files of a commit, the first in path order.
Each stage is the time spent in the functions build_index_at calls for it; with ``--repeat``,
the best of the runs is shown. ``profile`` runs the first index under cProfile and shows the
top entries.

``--engine`` names the engine folder (the one that holds orch_engine) to time; the default is
the one this script is in, so another checkout's engine can be timed by the same script.
"""
import argparse
import os
import random
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SERVICES, PACKAGES, MODULES = 200, 20, 30       # 120,000 modules, 40,000 TypeScript and 40,000 JSON files
FUNCTIONS = 5                                   # functions in each module, besides its class
WHEN = "1700000000 +0000"


# ------------------------------------------------------------------------------ the repository
def _mod(s, p, m):
    return f"services.svc{s:03d}.pkg{p:02d}.mod{m:03d}"


def python_module(rng, s, p, m, layout):
    """The text of services/svcSSS/pkgPP/modMMM.py."""
    services, packages, modules = layout
    sibs = rng.sample([x for x in range(modules) if x != m], 3)
    other_pkg = (p + 1 + rng.randrange(packages - 1)) % packages
    other_mod = rng.randrange(modules)
    far = [((s + 1 + rng.randrange(4)) % services, rng.randrange(packages), rng.randrange(modules))
           for _ in range(2)]
    a, b, c = sibs
    lines = [f'"""{_mod(s, p, m)}: synthetic code for the index benchmark."""',
             "from __future__ import annotations",
             "",
             "import logging",
             "from dataclasses import dataclass",
             "",
             f"from {_mod(s, p, a)} import func_{a:03d}_0, func_{a:03d}_1",
             f"from services.svc{s:03d}.pkg{p:02d} import mod{b:03d}",
             f"from .mod{c:03d} import Handler{c:03d}",
             f"from ..pkg{other_pkg:02d}.mod{other_mod:03d} import func_{other_mod:03d}_2 as remote_{other_pkg}",
             ]
    for i, (fs, fp, fm) in enumerate(far):
        lines.append(f"from {_mod(fs, fp, fm)} import func_{fm:03d}_{i + 3}")
    lines += ["",
              "log = logging.getLogger(__name__)",
              f"LIMIT = {10 + m}",
              f'NAME = "svc{s:03d}-pkg{p:02d}-mod{m:03d}"',
              "",
              ""]
    for k in range(FUNCTIONS):
        args = "value: int, scale: float = 1.0" if k % 2 == 0 else "items, *, limit=LIMIT, **options"
        lines.append(f"def func_{m:03d}_{k}({args}){' -> float' if k % 2 == 0 else ''}:")
        if k == 0:
            lines.append(f'    """Scale `value` through mod{a:03d} and mod{b:03d}."""')
        if k % 2 == 0:
            far_s, far_p, far_m = far[k % 2]
            lines += [f"    total = func_{a:03d}_0(value) + 1",
                      "    for i in range(LIMIT):",
                      "        if i % 2 and total > 0:",
                      f"            total += mod{b:03d}.func_{b:03d}_1([i], limit=i)[0] * scale",
                      "        elif i % 3 == 0:",
                      f"            total -= func_{far_m:03d}_{3 + (k % 2)}(i)",
                      "        else:",
                      f"            total = remote_{other_pkg}(total, scale)",
                      "    try:",
                      f"        helper = Handler{c:03d}(NAME)",
                      "        total += helper.run({'value': total})",
                      "    except (ValueError, KeyError) as exc:",
                      '        log.warning("failed: %s", exc)',
                      "    return total * scale if scale else float(total)",
                      "", ""]
        else:
            lines += ["    out = []",
                      "    for n, item in enumerate(items):",
                      "        if item is None or n >= limit:",
                      "            continue",
                      f"        out.append(func_{m:03d}_{k - 1}(item, scale=options.get('scale', 1.0)))",
                      f"    out.extend(func_{a:03d}_1([x for x in out if x > 0], limit=limit))",
                      "    return sorted(out, key=lambda x: -x)",
                      "", ""]
    lines += ["@dataclass",
              f"class Config{m:03d}:",
              "    name: str",
              "    retries: int = 3",
              "",
              "",
              f"class Handler{m:03d}:",
              f'    """Runs mod{m:03d}\'s functions for one named job."""',
              "",
              "    retries = 3",
              "",
              "    def __init__(self, name: str, config=None):",
              "        self.name = name",
              f"        self.config = config or Config{m:03d}(name)",
              "        self.seen = {}",
              "",
              "    def run(self, payload: dict) -> float:",
              "        value = payload.get('value', 0)",
              "        for attempt in range(self.config.retries):",
              "            try:",
              "                return self.process(value, attempt)",
              "            except ValueError:",
              "                continue",
              f"        return func_{m:03d}_0(value)",
              "",
              "    def process(self, value, attempt=0):",
              "        key = (self.name, attempt)",
              "        if key not in self.seen:",
              f"            self.seen[key] = func_{m:03d}_1([value, attempt], limit=attempt + 1)",
              "        return sum(self.seen[key]) or 0.0",
              ""]
    return "\n".join(lines) + "\n"


def ts_component(rng, s, n, count):
    """The text of services/svcSSS/web/compNNN.ts."""
    a, b = rng.sample([x for x in range(count) if x != n], 2)
    return f"""// Component {n:03d} of service {s:03d}: synthetic code for the index benchmark.
import {{ render{a:03d}, format{a:03d} }} from "./comp{a:03d}";
import * as util{b:03d} from "./comp{b:03d}";

export interface Props{n:03d} {{
  id: number;
  name: string;
  tags?: string[];
}}

const PREFIX = "svc{s:03d}/comp{n:03d}";   // a "quoted" word and a /* fake comment */

/* Renders one item. The text 'render(' in a comment is not a call. */
export function render{n:03d}(props: Props{n:03d}): string {{
  const label = format{a:03d}(props.name);
  if (props.id > 10 && label.length > 0) {{
    return util{b:03d}.render{b:03d}({{ id: props.id - 1, name: `${{PREFIX}}:${{label}}` }});
  }}
  for (const tag of props.tags ?? []) {{
    console.log(tag, 'it\\'s a tag');
  }}
  return render{a:03d}({{ id: props.id, name: label }}) + "-" + PREFIX;
}}

export const format{n:03d} = (name: string): string => name.trim().toUpperCase();

export async function load{n:03d}(id: number): Promise<Props{n:03d}> {{
  const response = await fetch(`/api/comp{n:03d}/${{id}}`);
  return (await response.json()) as Props{n:03d};
}}

export class Widget{n:03d} {{
  private count = 0;

  constructor(private readonly name: string) {{}}

  update(delta: number): string {{
    this.count += delta > 0 ? delta : -delta;
    return this.render();
  }}

  render(): string {{
    // the label, counted
    return render{n:03d}({{ id: this.count, name: this.name }});
  }}
}}
"""


def json_config(rng, s, n):
    return (f'{{"service": "svc{s:03d}", "config": {n}, "enabled": {str(rng.random() < 0.5).lower()}, '
            f'"limits": {{"cpu": {rng.randrange(1, 8)}, "memory": "{rng.randrange(1, 16) * 256}Mi"}}, '
            f'"tags": ["a{n % 7}", "b{n % 11}"]}}\n')


def files(total=200_000, seed=1, packages=PACKAGES, modules=MODULES):
    """(path, text) for every file of the synthetic repository, about `total` of them: services
    of `packages` packages of `modules` modules each (at least 2 and 4), and a third as many
    TypeScript and JSON files."""
    services = max(2, round(total * 0.6 / (packages * modules)))
    layout = (services, packages, modules)
    per_service = packages * modules // 3        # TypeScript and JSON files of a service, each
    rng = random.Random(seed)
    yield "services/__init__.py", ""
    for s in range(services):
        base = f"services/svc{s:03d}"
        for n in range(per_service):
            yield f"{base}/config/cfg{n:03d}.json", json_config(rng, s, n)
        yield f"{base}/__init__.py", ""
        for p in range(packages):
            yield f"{base}/pkg{p:02d}/__init__.py", f'"""Package {p:02d} of service {s:03d}."""\n'
            for m in range(modules):
                yield f"{base}/pkg{p:02d}/mod{m:03d}.py", python_module(rng, s, p, m, layout)
        for n in range(per_service):
            yield f"{base}/web/comp{n:03d}.ts", ts_component(rng, s, n, per_service)


def make(repo, total=200_000, seed=1, packages=PACKAGES, modules=MODULES):
    """Write the synthetic repository at `repo` (a new folder): one commit on main, made with git
    fast-import, nothing checked out. Returns the number of files."""
    if os.path.exists(repo) and os.listdir(repo):
        raise SystemExit(f"{repo} exists and is not empty")
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    proc = subprocess.Popen(["git", "fast-import", "--quiet", "--done"], cwd=repo, stdin=subprocess.PIPE)
    message = b"synthetic repository for the index benchmark\n"
    head = (b"commit refs/heads/main\n"
            b"author Benchmark <benchmark@example.invalid> " + WHEN.encode() + b"\n"
            b"committer Benchmark <benchmark@example.invalid> " + WHEN.encode() + b"\n"
            b"data %d\n" % len(message) + message)
    out, count = [head], 0
    for path, text in files(total, seed, packages, modules):
        data = text.encode("utf-8")
        out.append(b"M 100644 inline %s\ndata %d\n%s\n" % (path.encode(), len(data), data))
        count += 1
        if len(out) >= 2000:
            proc.stdin.write(b"".join(out))
            out = []
    out.append(b"done\n")
    proc.stdin.write(b"".join(out))
    proc.stdin.close()
    if proc.wait() != 0:
        raise SystemExit("git fast-import failed")
    return count


# ------------------------------------------------------------------------------ the index
def use_engine(folder):
    """Import orch_engine from `folder` (the folder holding it), before any other."""
    sys.path.insert(0, os.path.abspath(folder))
    import orch_engine
    return os.path.dirname(orch_engine.__file__)


def _capped(cap):
    """Patch the engine to read at most `cap` files of a commit; returns what undoes it."""
    from orch_engine import ingest
    commit_files = ingest.commit_files
    ingest.commit_files = lambda *a, **k: commit_files(*a, **dict(k, max_files=cap))
    return lambda: setattr(ingest, "commit_files", commit_files)


def stages(repo, cap=20_000):
    """{stage: seconds} for one first index of HEAD, and the index's numbers. The index is
    orch_engine.pipeline.build_index_at's, nothing cached; each stage is the time spent in the
    functions it calls for it."""
    import tempfile
    from orch_engine import pipeline
    from orch_engine.config import Config
    t = dict.fromkeys(("list files (git ls-tree)", "read blobs (git cat-file)", "decode", "parse Python",
                       "parse TypeScript", "build graph"), 0.0)
    real = {name: getattr(pipeline, name) for name in ("ingest_commit", "read_blobs", "blob_text", "parse_file",
                                                        "build_graph")}

    def timed(name, stage):
        def run(*a, **k):
            mark = time.perf_counter()
            try:
                return real[name](*a, **k)
            finally:
                t[stage if not callable(stage) else stage(*a)] += time.perf_counter() - mark
        return run

    patches = {"ingest_commit": "list files (git ls-tree)", "read_blobs": "read blobs (git cat-file)",
               "blob_text": "decode", "build_graph": "build graph",
               "parse_file": lambda rel, *_: "parse Python" if rel.endswith(".py") else "parse TypeScript"}
    undo = _capped(cap)
    try:
        for name, stage in patches.items():
            setattr(pipeline, name, timed(name, stage))
        with tempfile.TemporaryDirectory(prefix="orch-bench-") as data:
            start = time.perf_counter()
            idx = pipeline.build_index_at(repo, "HEAD", Config(data_dir=data, use_cache=False), use_cache=False)
            t["total"] = time.perf_counter() - start
    finally:
        for name, fn in real.items():
            setattr(pipeline, name, fn)
        undo()
    parsed = idx.parsed_files
    counts = {"files": len(parsed), "python": sum(1 for p in parsed if p.language == "python"),
              "typescript": sum(1 for p in parsed if p.language == "typescript"),
              "symbols": sum(len(p.symbols) for p in parsed), "edges": idx.graph.stats()["edges"]}
    return t, counts


def time_index(repo, cap=20_000, repeat=1):
    """The best time of each stage over `repeat` first indexes."""
    best, counts = None, None
    for _ in range(repeat):
        t, counts = stages(repo, cap)
        best = t if best is None else {k: min(best[k], v) for k, v in t.items()}
    return best, counts


def profile(repo, cap=20_000, top=25):
    """cProfile's top entries (by own time and by cumulative time) for one first index."""
    import cProfile
    import io
    import pstats
    import tempfile
    from orch_engine.config import Config
    from orch_engine.pipeline import build_index_at
    undo = _capped(cap)
    try:
        with tempfile.TemporaryDirectory(prefix="orch-bench-") as data:
            prof = cProfile.Profile()
            prof.enable()
            build_index_at(repo, "HEAD", Config(data_dir=data, use_cache=False), use_cache=False)
            prof.disable()
    finally:
        undo()
    out = io.StringIO()
    for key in ("tottime", "cumulative"):
        pstats.Stats(prof, stream=out).sort_stats(key).print_stats(top)
    return out.getvalue()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    m = sub.add_parser("make", help="write the synthetic repository")
    m.add_argument("repo")
    m.add_argument("--files", type=int, default=200_000)
    m.add_argument("--seed", type=int, default=1)
    for name in ("time", "profile"):
        p = sub.add_parser(name, help=f"{name} the first index of the repository's HEAD")
        p.add_argument("repo")
        p.add_argument("--cap", type=int, default=20_000, help="files indexed (the engine's cap)")
        p.add_argument("--engine", default=os.path.dirname(HERE), help="the folder that holds orch_engine")
        if name == "time":
            p.add_argument("--repeat", type=int, default=1)
        else:
            p.add_argument("--top", type=int, default=25)
    args = parser.parse_args(argv)
    if args.command == "make":
        started = time.perf_counter()
        n = make(args.repo, args.files, args.seed)
        print(f"{n} files in {args.repo} ({time.perf_counter() - started:.1f} s)")
        return 0
    engine = use_engine(args.engine)
    print(f"engine: {engine} (Python {sys.version.split()[0]})")
    if args.command == "profile":
        print(profile(args.repo, args.cap, args.top))
        return 0
    t, counts = time_index(args.repo, args.cap, args.repeat)
    print(", ".join(f"{v} {k}" for k, v in counts.items()))
    for stage, seconds in t.items():
        per_file = f"{seconds / counts['files'] * 1000:7.3f} ms a file" if stage != "total" else ""
        print(f"{stage:28s} {seconds:8.2f} s  {per_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
