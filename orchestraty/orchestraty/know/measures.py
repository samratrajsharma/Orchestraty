"""What orch stats measures of this work, week by week: whether people merge in the order Orchestraty
gives, whether the time from a branch being ready to being merged falls, and whether labels rise
while reports of false notes stay rare.

From the record: the branches merged (know.merges, the first branch_merged of each session's
branch), each one's time from ready to merged, the labels given (each finding's latest in the week,
as orch stats counts them) and how many said false, and the reports of missed notes. From one small
file in the state folder, ``know.json``, which this machine keeps and never sends anywhere: the last
100 orders orch review and orch merge-plan showed (when, which command, the repository and the
branches' keys in that order, a merge plan's step being one place), and when orch why and orch
trail answered (the last 1,000 times of each).

A branch counts as merged in the order shown when an order of the file placed it, and every branch
the latest such order before its merge put ahead of it had merged by then. An order of one branch
is not kept: there was nothing to choose. Facts about the work, never about people: the file holds
no name of anyone, no command line and no text, and the counts say nothing of who.
"""
import json
import os
import statistics
import time

from orchestraty import sessionkinds
from orchestraty.coordinator.record import repo_key
from orchestraty.know import merges

FILE = "know.json"
SCHEMA = 1
MAX_ORDERS = 100                 # the orders orch review and orch merge-plan showed, the latest kept
MAX_RUNS = 1000                  # the times orch why and orch trail answered, the latest kept, each
SHOWN_BY = ("review", "merge-plan")
RUNS = ("why", "trail")
NS = 1_000_000_000


def path(state):
    return os.path.join(state.root, FILE)


def read(state):
    """{"orders": [...], "runs": {command: [seconds]}} as the file holds them; empty ones when it is
    not there or cannot be read."""
    out = {"orders": [], "runs": {c: [] for c in RUNS}}
    try:
        with open(path(state), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return out
    if not isinstance(data, dict):
        return out
    for o in data.get("orders") if isinstance(data.get("orders"), list) else ():
        if (isinstance(o, dict) and isinstance(o.get("at"), int) and o.get("by") in SHOWN_BY
                and isinstance(o.get("repository"), str) and isinstance(o.get("order"), list)
                and all(isinstance(g, list) and all(isinstance(k, str) for k in g) for g in o["order"])):
            out["orders"].append({"at": o["at"], "by": o["by"], "repository": o["repository"], "order": o["order"]})
    runs = data.get("runs") if isinstance(data.get("runs"), dict) else {}
    for c in RUNS:
        out["runs"][c] = [t for t in runs.get(c) or () if isinstance(t, int) and not isinstance(t, bool)]
    return out


def _write(state, data):
    """Write the file whole (a file of its own, then replaced), so a reader never sees half of it."""
    state.make()
    target = path(state)
    tmp = f"{target}.{os.getpid()}.orch-tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(dict(data, schema=SCHEMA), fh, separators=(",", ":"), sort_keys=True)
        os.replace(tmp, target)                       # closed first: Windows replaces no open file
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def shown(state, by, repository, order, now=None):
    """Keep an order orch review (`by` "review") or orch merge-plan ("merge-plan") showed for the
    repository whose git folder is `repository`: [[branch key, ...], ...], the first place first. One
    of fewer than two branches is not kept. Never raises: a state folder that cannot be written
    keeps nothing."""
    order = [list(g) for g in order if g]
    if by not in SHOWN_BY or sum(len(g) for g in order) < 2:
        return
    now = int(time.time() if now is None else now)
    try:
        data = read(state)
        data["orders"] = (data["orders"] + [{"at": now, "by": by, "repository": repository, "order": order}])[-MAX_ORDERS:]
        _write(state, data)
    except OSError:
        pass


def ran(state, command, now=None):
    """Count one answer of orch why or orch trail (`command`). Never raises."""
    if command not in RUNS:
        return
    now = int(time.time() if now is None else now)
    try:
        data = read(state)
        data["runs"][command] = (data["runs"][command] + [now])[-MAX_RUNS:]
        _write(state, data)
    except OSError:
        pass


def review_order(data):
    """The order orch review --json gives: each branch a place of its own, the highest risk first."""
    return [[b["key"]] for b in data.get("branches") or []]


def plan_order(data):
    """The order orch merge-plan --json gives: each step one place, its branches together."""
    return [[b["key"] for b in s["branches"]] for s in data.get("steps") or []]


# ------------------------------------------------------------------------------- the weeks
def branches(record):
    """[{"key", "repository", "ready", "merged"}] of every branch the record has seen merged, its key
    as orch review and orch merge-plan give it ("local:<branch>" for a branch here, the session id for
    a cloud agent's or a teammate's), its repository's key, and the first times (seconds) one of its
    sessions' branch was ready and merged (ready None when it was not recorded)."""
    repos = {r["id"]: repo_key(r["common_dir"]) for r in record.repos()}
    sessions = {s["id"]: s for s in record.sessions()}
    out = {}
    for (sid, branch), got in merges.recorded(record).items():
        s = sessions.get(sid)
        if s is None or merges.MERGED not in got:
            continue
        key = sid if s["agent"] in sessionkinds.REMOTE else "local:" + branch
        b = out.setdefault((repos.get(s["repo_id"], ""), key), {"key": key, "repository": repos.get(s["repo_id"], ""),
                                                               "ready": None, "merged": None})
        merged = got[merges.MERGED][0] / NS
        b["merged"] = merged if b["merged"] is None else min(b["merged"], merged)
        if merges.READY in got:
            ready = got[merges.READY][0] / NS
            b["ready"] = ready if b["ready"] is None else min(b["ready"], ready)
    return sorted(out.values(), key=lambda b: (b["merged"], b["repository"], b["key"]))


def in_order(b, merged, orders):
    """Whether branch `b` merged in the order last shown before its merge: True or False, or None
    when no order kept placed it. `merged` is branches()' list, `orders` the file's."""
    placed = [o for o in orders if repo_key(o["repository"]) == b["repository"] and o["at"] <= b["merged"]
              and any(b["key"] in g for g in o["order"])]
    if not placed:
        return None
    order = max(placed, key=lambda o: o["at"])["order"]
    at = next(i for i, g in enumerate(order) if b["key"] in g)
    when = {x["key"]: x["merged"] for x in merged if x["repository"] == b["repository"]}
    return all(k in when and when[k] <= b["merged"] for g in order[:at] for k in g)


def week(lo, hi, merged, ledger, latest, missed):
    """This work's part of one week of orch stats, from `lo` to `hi` (seconds): `merged` is
    branches()' list, `ledger` read()'s, `latest` {finding key: its latest verdict in the week} and
    `missed` the week's reports of missed notes."""
    these = [b for b in merged if lo <= b["merged"] < hi]
    placed = [in_order(b, merged, ledger["orders"]) for b in these]
    waits = sorted(b["merged"] - b["ready"] for b in these if b["ready"] is not None and b["merged"] >= b["ready"])
    return {"merged": len(these), "ordered": sum(1 for p in placed if p is not None),
            "in_order": sum(1 for p in placed if p),
            "ready_to_merged_s": {"measured": len(waits), "median": round(statistics.median(waits)) if waits else None,
                                  "p90": round(_percentile(waits, 90)) if waits else None},
            "labels": {"given": len(latest), "false": sum(1 for v in latest.values() if v == "false")},
            "missed": missed,
            "runs": {c: sum(1 for t in ledger["runs"][c] if lo <= t < hi) for c in RUNS}}


def summary(k):
    """The week's part as orch stats --summary keeps it: counts only, built field by field."""
    wait = k["ready_to_merged_s"]
    return {"merged": int(k["merged"]), "ordered": int(k["ordered"]), "in_order": int(k["in_order"]),
            "ready_to_merged_s": {"measured": int(wait["measured"]),
                                  "median": None if wait["median"] is None else int(wait["median"]),
                                  "p90": None if wait["p90"] is None else int(wait["p90"])},
            "labels": {"given": int(k["labels"]["given"]), "false": int(k["labels"]["false"])},
            "missed": int(k["missed"]), "runs": {c: int(k["runs"][c]) for c in RUNS}}


def _percentile(sorted_values, p):
    """The nearest-rank percentile of a sorted list, as orch stats takes its others."""
    return sorted_values[max(0, -(-p * len(sorted_values) // 100) - 1)]


def span(seconds):
    """A time, in words: 40 min, 3 h 10 min, 2 days 5 h."""
    minutes = int(round(seconds / 60))
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} h" + (f" {minutes} min" if minutes else "")
    days, hours = divmod(hours, 24)
    return f"{days} days" + (f" {hours} h" if hours else "")


def lines(k):
    """The week's part in orch stats' text, as its other lines are set."""
    wait = k["ready_to_merged_s"]
    runs = k["runs"]
    return [f"  merged      {k['merged']} branch" + ("" if k["merged"] == 1 else "es")
            + (f"; {k['in_order']} of the {k['ordered']} placed in an order orch review or orch merge-plan showed "
               "merged in it" if k["ordered"] else (": none placed in an order shown" if k["merged"] else "")),
            "  to merge    " + (f"median {span(wait['median'])} from ready to merged, 90th percentile "
                                f"{span(wait['p90'])} (over {wait['measured']})" if wait["measured"] else
                                "no branch both ready and merged"),
            f"  asked       orch why {_times(runs['why'])}, orch trail {_times(runs['trail'])}"]


def _times(n):
    return {0: "not once", 1: "once", 2: "twice"}.get(n, f"{n} times")
