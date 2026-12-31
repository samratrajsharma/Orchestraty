"""orch stats' part for review and merging: the orders orch review and orch merge-plan showed and the
answers of orch why and orch trail, kept in the state folder's know.json; and, week by week from
the record, the branches merged, how many in the order shown, and the time from ready to merged."""
import json
import os
import time
from pathlib import Path

import pytest

from orchestraty import cli, stats
from orchestraty.coordinator.record import Record
from orchestraty.know import measures, merges, mergeplan, review, trail, why
from orchestraty.paths import State

NS = 1_000_000_000
HOUR = 3600
NOW = 1_798_000_000                        # seconds
COMMON = "/work/shop/.git"


@pytest.fixture
def state(state_root):
    return State(str(state_root))


def ledger(state):
    return json.loads(Path(measures.path(state)).read_text(encoding="utf-8"))


# ------------------------------------------------------------------------------- the file
def test_an_order_shown_is_kept_whole_and_the_file_holds_the_last_100(state):
    measures.shown(state, "review", COMMON, [["local:a"], ["local:b"]], now=NOW)
    measures.shown(state, "merge-plan", COMMON, [["local:a", "s-cloud"], ["local:b"]], now=NOW + 1)
    data = ledger(state)
    assert data["schema"] == 1
    assert data["orders"] == [{"at": NOW, "by": "review", "repository": COMMON, "order": [["local:a"], ["local:b"]]},
                              {"at": NOW + 1, "by": "merge-plan", "repository": COMMON,
                               "order": [["local:a", "s-cloud"], ["local:b"]]}]
    for n in range(120):
        measures.shown(state, "review", COMMON, [[f"local:{n}"], ["local:z"]], now=NOW + 10 + n)
    orders = ledger(state)["orders"]
    assert len(orders) == 100 and orders[0]["order"][0] == ["local:20"] and orders[-1]["order"][0] == ["local:119"]
    assert os.listdir(state.root) == [measures.FILE]                      # written whole: no file of its own left


def test_an_order_of_one_branch_is_not_kept_nor_one_of_another_command(state):
    measures.shown(state, "review", COMMON, [["local:a"]], now=NOW)
    measures.shown(state, "review", COMMON, [[], ["local:a"]], now=NOW)
    measures.shown(state, "brief", COMMON, [["local:a"], ["local:b"]], now=NOW)
    assert not Path(measures.path(state)).exists()


def test_why_and_trail_answers_are_counted_and_the_last_1000_kept(state):
    for n in range(1003):
        measures.ran(state, "why", now=NOW + n)
    measures.ran(state, "trail", now=NOW)
    measures.ran(state, "status", now=NOW)                               # not counted
    runs = ledger(state)["runs"]
    assert set(runs) == {"why", "trail"} and len(runs["why"]) == 1000 and runs["why"][0] == NOW + 3
    assert runs["trail"] == [NOW]


@pytest.mark.parametrize("text", ["", "{", "[]", '{"orders": 3, "runs": []}',
                                  '{"orders": [{"at": "x", "by": "review", "repository": "/r", "order": [["a"]]},'
                                  ' {"at": 1, "by": "nobody", "repository": "/r", "order": [["a"]]},'
                                  ' {"at": 1, "by": "review", "repository": "/r", "order": ["a"]}],'
                                  ' "runs": {"why": [1, "2", true, 3]}}'])
def test_a_file_that_cannot_be_read_counts_for_what_it_holds_in_shape(state, text):
    state.make()
    Path(measures.path(state)).write_text(text, encoding="utf-8")
    got = measures.read(state)
    assert got["orders"] == [] and got["runs"]["trail"] == []
    assert got["runs"]["why"] == ([1, 3] if "runs" in text and "why" in text else [])
    measures.ran(state, "trail", now=NOW)                                # and the next answer writes it again
    assert measures.read(state)["runs"]["trail"] == [NOW]


def test_a_state_folder_that_cannot_be_written_keeps_nothing_and_raises_nothing(state):
    os.makedirs(measures.path(state))                                    # a folder where the file goes
    measures.shown(state, "review", COMMON, [["local:a"], ["local:b"]], now=NOW)
    measures.ran(state, "why", now=NOW)
    assert os.path.isdir(measures.path(state)) and os.listdir(state.root) == [measures.FILE]
    assert measures.read(state) == {"orders": [], "runs": {"why": [], "trail": []}}


def test_the_file_holds_keys_times_and_the_repository_folder_only(state):
    measures.shown(state, "merge-plan", COMMON, [["local:feat/a"], ["S-cloud-1"]], now=NOW)
    measures.ran(state, "why", now=NOW)
    measures.ran(state, "trail", now=NOW)
    data = ledger(state)
    assert set(data) == {"schema", "orders", "runs"} and set(data["orders"][0]) == {"at", "by", "repository", "order"}
    strings = set()

    def walk(x):
        if isinstance(x, dict):
            strings.update(x)
            [walk(v) for v in x.values()]
        elif isinstance(x, list):
            [walk(v) for v in x]
        elif isinstance(x, str):
            strings.add(x)
    walk(data)
    assert strings == {"schema", "orders", "runs", "at", "by", "repository", "order", "merge-plan", COMMON,
                       "local:feat/a", "S-cloud-1", "why", "trail"}


# ------------------------------------------------------------------------------- the record
def session(rec, rid, sid, branch, agent="claude"):
    rec.put_session({"id": sid, "agent": agent, "repo_id": rid, "cwd": f"/work/{sid}", "worktree": f"/work/{sid}",
                     "branch": branch, "base_commit": "c0", "base_guessed": 0, "started": (NOW - 9 * HOUR) * NS,
                     "last_seen": NOW * NS, "state": "ended", "turn": "", "note": ""})


def branch_event(rec, sid, at, kind, branch, **data):
    rec.db.execute("INSERT INTO changes (ts, kind, session_id, finding_key, ref) VALUES (?, ?, ?, ?, NULL)",
                   (int(at * NS), kind, sid, json.dumps(dict(data, branch=branch), sort_keys=True)))


def merged_world(state):
    """Four branches of one repository merged in the last day: feat-a, then the cloud agent's, then
    feat-b, then feat-d, which no order placed. An order shown before them had feat-a, feat-b and the
    cloud agent's branch in that order, so the cloud agent's merged ahead of its turn."""
    rec = Record(state.record)
    with rec.transaction():
        rid = rec.repo_id(COMMON)
        session(rec, rid, "SA", "feat-a")
        session(rec, rid, "SA2", "feat-a")                                # a second session on the same branch
        session(rec, rid, "SB", "feat-b")
        session(rec, rid, "SC", "claude/fix-1", agent="cloud")
        session(rec, rid, "SD", "feat-d")
        branch_event(rec, "SA", NOW - 8 * HOUR, merges.READY, "feat-a", how="pushed", commit="a" * 40)
        branch_event(rec, "SA2", NOW - 7 * HOUR, merges.READY, "feat-a", how="pushed", commit="a" * 40)
        branch_event(rec, "SA", NOW - 6 * HOUR, merges.MERGED, "feat-a", how="merge", commit="a" * 40, into="main")
        branch_event(rec, "SA2", NOW - 6 * HOUR, merges.MERGED, "feat-a", how="merge", commit="a" * 40, into="main")
        branch_event(rec, "SC", NOW - 5 * HOUR, merges.READY, "claude/fix-1", how="seen", commit="c" * 40)
        branch_event(rec, "SC", NOW - 4 * HOUR, merges.MERGED, "claude/fix-1", how="squash", commit="c" * 40,
                     into="main")
        branch_event(rec, "SB", NOW - 6 * HOUR, merges.READY, "feat-b", how="pushed", commit="b" * 40)
        branch_event(rec, "SB", NOW - 3 * HOUR, merges.MERGED, "feat-b", how="fast-forward", commit="b" * 40,
                     into="main")
        branch_event(rec, "SD", NOW - 2 * HOUR, merges.MERGED, "feat-d", how="unknown", commit="d" * 40,
                     into="main")                                        # never seen ready
        branch_event(rec, "SB", NOW - 20 * 24 * HOUR, merges.READY, "feat-old", how="pushed", commit="e" * 40)
    rec.close()
    measures.shown(state, "review", COMMON, [["local:feat-a"], ["local:feat-b"], ["SC"]], now=NOW - 9 * HOUR)
    measures.shown(state, "review", "/elsewhere/.git", [["local:feat-b"], ["local:feat-a"]], now=NOW - 7 * HOUR)


def test_the_branches_merged_with_their_first_ready_and_merged(state):
    merged_world(state)
    rec = Record(state.record, readonly=True)
    try:
        got = measures.branches(rec)
    finally:
        rec.close()
    key = os.path.normcase(os.path.normpath(COMMON))
    assert got == [{"key": "local:feat-a", "repository": key, "ready": NOW - 8 * HOUR, "merged": NOW - 6 * HOUR},
                   {"key": "SC", "repository": key, "ready": NOW - 5 * HOUR, "merged": NOW - 4 * HOUR},
                   {"key": "local:feat-b", "repository": key, "ready": NOW - 6 * HOUR, "merged": NOW - 3 * HOUR},
                   {"key": "local:feat-d", "repository": key, "ready": None, "merged": NOW - 2 * HOUR}]


def test_merged_in_the_order_shown_or_not_and_the_time_to_merge(state):
    merged_world(state)
    data = stats.collect(state, now=NOW)
    k = data["weeks"][0]["know"]
    assert k["merged"] == 4 and k["ordered"] == 3 and k["in_order"] == 2   # the cloud agent's came before feat-b
    assert k["ready_to_merged_s"] == {"measured": 3, "median": 2 * HOUR, "p90": 3 * HOUR}
    assert k["runs"] == {"why": 0, "trail": 0} and k["labels"] == {"given": 0, "false": 0} and k["missed"] == 0
    assert data["weeks"][0]["know"] == stats.collect(state, now=NOW)["weeks"][0]["know"]     # the same every time
    text = stats.render(data)
    assert "  merged      4 branches; 2 of the 3 placed in an order orch review or orch merge-plan showed merged in it" in text
    assert "  to merge    median 2 h from ready to merged, 90th percentile 3 h (over 3)" in text
    assert "  asked       orch why not once, orch trail not once" in text


def test_the_latest_order_before_a_merge_is_the_one_it_is_held_to(state):
    merged_world(state)
    measures.shown(state, "merge-plan", COMMON, [["local:feat-a"], ["SC"], ["local:feat-b"]], now=NOW - 5 * HOUR)
    measures.shown(state, "review", COMMON, [["local:feat-b"], ["local:feat-d"]], now=NOW - 1 * HOUR)   # after: not used
    k = stats.collect(state, now=NOW)["weeks"][0]["know"]
    assert k["ordered"] == 3 and k["in_order"] == 3


def test_a_week_counts_its_own_merges_runs_and_labels(state):
    merged_world(state)
    measures.ran(state, "why", now=NOW - 1 * HOUR)
    measures.ran(state, "why", now=NOW - 2 * HOUR)
    measures.ran(state, "trail", now=NOW - 8 * 24 * HOUR)                # the week before
    rec = Record(state.record)
    with rec.transaction():
        for key, verdict, ts in (("k1", "real", NOW - HOUR), ("k2", "false", NOW - HOUR),
                                 ("k2", "real", NOW - HOUR + 1), ("k3", "false", NOW - 2 * HOUR)):
            rec.db.execute("INSERT INTO labels (finding_key, verdict, why, ts) VALUES (?, ?, ?, ?)",
                           (key, verdict, "", int(ts * NS)))
        rec.db.execute("INSERT INTO missed (ts, text) VALUES (?, ?)", (int((NOW - HOUR) * NS), "x"))
    rec.close()
    weeks = stats.collect(state, days=14, now=NOW)["weeks"]
    assert weeks[0]["know"]["runs"] == {"why": 2, "trail": 0} and weeks[1]["know"]["runs"] == {"why": 0, "trail": 1}
    assert weeks[0]["know"]["labels"] == {"given": 3, "false": 1}       # each finding's latest: k2 is real now
    assert weeks[0]["know"]["missed"] == 1 and weeks[1]["know"]["merged"] == 0
    assert "  asked       orch why twice, orch trail not once" in stats.render(stats.collect(state, days=14, now=NOW))
    assert "  merged      0 branches\n" in stats.render(stats.collect(state, days=14, now=NOW))


def test_the_summary_keeps_the_part_as_counts_only(state):
    merged_world(state)
    summary = stats.summary(stats.collect(state, now=NOW))
    assert summary["weeks"][0]["know"] == {"merged": 4, "ordered": 3, "in_order": 2,
                                           "ready_to_merged_s": {"measured": 3, "median": 7200, "p90": 10800},
                                           "labels": {"given": 0, "false": 0}, "missed": 0,
                                           "runs": {"why": 0, "trail": 0}}
    text = json.dumps(summary)
    assert "feat" not in text and "SC" not in text and "shop" not in text


def test_without_a_record_or_a_file(state):
    data = stats.collect(state, now=NOW)
    assert data["weeks"][0]["know"]["merged"] == 0 and data["weeks"][0]["know"]["ready_to_merged_s"]["median"] is None
    text = stats.render(data)
    assert "  merged      0 branches\n" in text and "  to merge    no branch both ready and merged" in text
    assert not Path(measures.path(state)).exists()                       # orch stats writes nothing


@pytest.mark.parametrize("seconds,words", [(59, "1 min"), (40 * 60, "40 min"), (3 * HOUR + 600, "3 h 10 min"),
                                           (2 * HOUR, "2 h"), (53 * HOUR, "2 days 5 h"), (72 * HOUR, "3 days")])
def test_a_time_in_words(seconds, words):
    assert measures.span(seconds) == words


# ------------------------------------------------------------------------------- the commands
def test_orch_review_and_merge_plan_keep_the_order_they_show(state, monkeypatch, capsys, tmp_path):
    repository = {"name": "shop", "common_dir": COMMON}
    monkeypatch.setattr(review, "collect", lambda st, folder: {
        "repository": repository, "branches": [{"key": "local:b"}, {"key": "SC"}]})
    monkeypatch.setattr(review, "render", lambda data: "review\n")
    monkeypatch.setattr(mergeplan, "collect", lambda st, folder: {
        "repository": repository, "steps": [{"branches": [{"key": "local:a"}, {"key": "local:b"}]},
                                            {"branches": [{"key": "SC"}]}]})
    monkeypatch.setattr(mergeplan, "render", lambda data: "plan\n")
    monkeypatch.setattr(mergeplan, "render_short", lambda data: "short\n")
    assert cli.main(["review", "--repo", str(tmp_path)]) == 0
    assert cli.main(["merge-plan", "--repo", str(tmp_path), "--short"]) == 0
    assert capsys.readouterr().out == "review\nshort\n"
    orders = ledger(state)["orders"]
    assert [(o["by"], o["repository"], o["order"]) for o in orders] == [
        ("review", COMMON, [["local:b"], ["SC"]]), ("merge-plan", COMMON, [["local:a", "local:b"], ["SC"]])]
    assert abs(orders[0]["at"] - time.time()) < 60


def test_orch_why_and_trail_are_counted_when_they_answer(state, monkeypatch, capsys):
    monkeypatch.setattr(why, "collect", lambda st, finding, here, with_lines: {"x": 1})
    monkeypatch.setattr(why, "render", lambda data: "why\n")
    monkeypatch.setattr(trail, "collect", lambda st, here, since, everywhere, with_lines: {"x": 1})
    monkeypatch.setattr(trail, "render", lambda data: "trail\n")
    assert cli.main(["why"]) == 0 and cli.main(["why", "--json"]) == 0 and cli.main(["trail"]) == 0
    runs = ledger(state)["runs"]
    assert len(runs["why"]) == 2 and len(runs["trail"]) == 1

    def refused(*args, **kwargs):
        raise why.Refused("no such finding")
    monkeypatch.setattr(why, "collect", refused)
    assert cli.main(["why", "nope"]) != 0                                # a refusal is no answer
    assert len(ledger(state)["runs"]["why"]) == 2
    capsys.readouterr()
