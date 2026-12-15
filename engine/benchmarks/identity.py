"""Whether two engines index a repository identically.

    python engine/benchmarks/identity.py dump REPO OUT [--cap 20000] [--engine DIR]
    python engine/benchmarks/identity.py compare BEFORE AFTER

``dump`` indexes REPO's HEAD as the first index does (orch_engine.pipeline.build_index_at,
nothing cached) and writes everything the index holds to OUT, one record a line, in the order
the engine made it: every field of every ParsedFile (its text as a SHA-256), every field of
every Symbol (call sites with their argument shapes, signature, body and signature hashes,
code), the module hashes, and the code graph: its nodes with their data, every edge in the
order it was added (outgoing and incoming), each calls, inherits and binds edge's evidence,
lines and argument shapes, the unresolved calls, what was not analysed, and the module
resolution. ``--engine`` names the folder that holds the orch_engine to run (default: this
checkout's).

``compare`` says whether two dumps hold the same records in the same order, and shows the
first that differ. Dicts are written in their insertion order, so an order the engine changed
counts as a difference. Run both dumps with the same PYTHONHASHSEED.
"""
import argparse
import dataclasses
import hashlib
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def _symbol(sym):
    return tuple((f.name, getattr(sym, f.name)) for f in dataclasses.fields(sym))


def _parsed(pf):
    out = []
    for f in dataclasses.fields(pf):
        value = getattr(pf, f.name)
        if f.name == "text":
            value = hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()
        elif f.name == "symbols":
            value = tuple(_symbol(s) for s in value)
        out.append((f.name, value))
    return tuple(out)


def records(idx):
    """("kind", record) for everything the index holds, in the engine's order."""
    yield "meta", (idx.meta.name, idx.meta.commit, idx.meta.branch, idx.meta.is_git, idx.meta.n_commits)
    for pf in idx.parsed_files:
        yield "file", _parsed(pf)
    g = idx.graph
    for nid, node in g.nodes.items():
        yield "node", (nid, node["type"], node["data"])
    for src, edges in g._out.items():
        yield "out", (src, tuple(edges))
    for dst, edges in g._in.items():
        yield "in", (dst, tuple(edges))
    for key, info in g._info.items():
        yield "edge", (key, info)
    for file, calls in g.unresolved.items():
        yield "unresolved", (file, tuple(calls))
    yield "graph not analysed", tuple(tuple(sorted(e.items())) for e in g.not_analysed)
    yield "resolution", g.resolution
    yield "not analysed", tuple(tuple(sorted(e.items())) for e in idx.not_analysed)


def dump(repo, out, cap=20_000):
    """Index `repo`'s HEAD and write its records to `out`. Returns {kind: count}."""
    from orch_engine import ingest
    from orch_engine.config import Config
    from orch_engine.pipeline import build_index_at
    counts = {}
    commit_files = ingest.commit_files
    ingest.commit_files = lambda *a, **k: commit_files(*a, **dict(k, max_files=cap))
    try:
        with tempfile.TemporaryDirectory(prefix="orch-identity-") as data:
            idx = build_index_at(repo, "HEAD", Config(data_dir=data, use_cache=False), use_cache=False)
    finally:
        ingest.commit_files = commit_files
    with open(out, "w", encoding="utf-8") as fh:
        for kind, record in records(idx):
            counts[kind] = counts.get(kind, 0) + 1
            fh.write(f"{kind}\t{record!r}\n")
    counts["symbols"] = sum(len(pf.symbols) for pf in idx.parsed_files)
    counts["body hashes"] = sum(1 for pf in idx.parsed_files for s in pf.symbols if s.body_hash) + \
        sum(1 for pf in idx.parsed_files if pf.module_hash)
    counts["call sites"] = sum(len(s.call_sites) for pf in idx.parsed_files for s in pf.symbols)
    return counts


def compare(before, after, show=5):
    """(identical, lines compared, [(line number, before, after)] of the first differences)."""
    diffs, n = [], 0
    with open(before, encoding="utf-8") as a, open(after, encoding="utf-8") as b:
        while True:
            x, y = a.readline(), b.readline()
            if not x and not y:
                break
            n += 1
            if x != y:
                diffs.append((n, x.rstrip("\n"), y.rstrip("\n")))
                if len(diffs) >= show:
                    break
    return not diffs, n, diffs


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("dump", help="index a repository and write its records")
    d.add_argument("repo")
    d.add_argument("out")
    d.add_argument("--cap", type=int, default=20_000, help="files indexed (the engine's cap)")
    d.add_argument("--engine", default=os.path.dirname(HERE), help="the folder that holds orch_engine")
    c = sub.add_parser("compare", help="compare two dumps")
    c.add_argument("before")
    c.add_argument("after")
    args = parser.parse_args(argv)
    if args.command == "dump":
        sys.path.insert(0, os.path.abspath(args.engine))
        import orch_engine
        counts = dump(args.repo, args.out, args.cap)
        print(f"engine {os.path.dirname(orch_engine.__file__)}, Python {sys.version.split()[0]}, "
              f"PYTHONHASHSEED={os.environ.get('PYTHONHASHSEED', 'random')}")
        print(", ".join(f"{v} {k}" for k, v in counts.items()))
        return 0
    same, n, diffs = compare(args.before, args.after)
    if same:
        print(f"identical: {n} records")
        return 0
    print(f"DIFFERENT: first differences of {n} records read")
    for line, x, y in diffs:
        print(f"record {line}:\n  before {x[:600]}\n  after  {y[:600]}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
