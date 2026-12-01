"""Measure the new cases against their labels without tuning the overlap rules."""
import pytest

from team_sample import catalog, other_cases, python_cases, run


def oracle(cases):
    labelled = {}
    for scenario, _, _, candidates in cases:
        for rule, file, label in candidates:
            evidence = "local" if rule == "O6" else "commits"
            labelled.setdefault((scenario.id, evidence), []).append((rule, file, label))
    return labelled


def test_extension_has_its_own_labelled_cases():
    cases = (*python_cases.CASES, *other_cases.CASES)
    ids = [case.id for case, _, _, _ in cases]
    assert len(ids) >= 30 and len(ids) == len(set(ids))
    assert set(ids).isdisjoint(s.id for s in catalog.SCENARIOS)
    assert {label for _, label, _, _ in cases} == set(run.LABELS)
    for scenario, label, reason, candidates in cases:
        assert reason and len(reason.splitlines()) == 1
        assert len({(rule, file) for rule, file, _ in candidates}) == len(candidates)
        assert all(rule in run.COUNTED and tag in run.LABELS and file for rule, file, tag in candidates)
        assert (label == "real") == any(tag == "real" for _, _, tag in candidates)
        assert scenario.local_o6 == any(rule == "O6" for rule, _, _ in candidates)


@pytest.mark.heavy
@pytest.mark.parametrize("cases", [python_cases.CASES, other_cases.CASES], ids=["python", "routes-plans-o6"])
def test_measure_labelled_extension(tmp_path_factory, cases):
    scenarios = [scenario for scenario, _, _, _ in cases]
    expected = oracle(cases)
    with run.isolated(tmp_path_factory.mktemp("team-extra")) as tmp:
        rows = run.run(scenarios, tmp)
    figures = run.metrics(rows, expected, scenarios)
    print("\n" + run.table(rows, expected, scenarios))
    assert figures["real"] + len(figures["misses"]) == figures["expected"]
