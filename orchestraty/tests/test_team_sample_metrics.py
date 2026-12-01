"""Count sample calls and expected calls at the same granularity."""
from team_sample import run
from team_sample.catalog import Scenario


def finding(key, rule, file, evidence="commits", counted=True):
    return {"scenario": "sample", "key": key, "rule": rule, "file": file, "evidence": evidence, "counted": counted}


def test_precision_counts_unexpected_calls_and_each_labelled_cell_once():
    sample = Scenario("sample", {})
    oracle = {("sample", "commits"): [("O2", "a.py", "harmless"), ("O3", "b.py", "real"),
                                      ("O4", "b.py", "false"), ("O7", "c.py", "real")]}
    rows = [finding("one", "O2", "a.py"), finding("two", "O2", "a.py"), finding("three", "O3", "b.py"),
            finding("four", "O4", "b.py"), finding("five", "O5", "b.py"),
            finding("six", "O7", "c.py", counted=False), dict(finding("other", "O2", "a.py"), scenario="other")]
    score = run.metrics(rows, oracle, [sample])
    assert (score["findings"], score["expected"], score["false_alarms"]) == (4, 2, 2)
    assert (score["precision_strict"], score["precision_lenient"], score["recall"]) == (1 / 4, 1 / 2, 1 / 2)
    assert score["misses"] == [("sample", "O7", "c.py")]
    assert score["by_rule"]["O2"]["findings"] == 1
    assert score["by_rule"]["O5"]["unlabelled"] == 1
    assert score["by_rule"]["O6"]["precision_strict"] is None
    assert score["by_rule"]["O6"]["recall"] is None
    assert score["by_rule"]["O7"]["precision_strict"] is None
    assert score["by_rule"]["O7"]["recall"] == 0


def test_evidence_is_part_of_the_oracle_key():
    sample = Scenario("sample", {})
    oracle = {("sample", "commits"): [("O3", "a.py", "real")], ("sample", "import"): [("O3", "a.py", "real")]}
    score = run.metrics([finding("import", "O3", "a.py", evidence="import")], oracle, [sample])
    assert score["expected"] == 2
    assert score["recall"] == 1 / 2
    assert score["misses"] == [("sample", "O3", "a.py")]
