"""The labelled sample of TypeScript contract findings (tests/ts_sample): session A changes the
exported API of a small TypeScript shop, session B edits a file of it, and the oracle, written
before the first run, says which findings B's file should get. Played twice: with the source
fallback, and with the compiler (the pinned TypeScript in tests/fixtures/ts, which CI installs
with npm ci; skipped without it, unless ORCH_TS_REQUIRED is set). Each scenario is a test of its
own, one a path still gets wrong is expected to fail (and fails the run once it passes), no
finding about TypeScript may be strong, and precision and recall must stay at or above the floors
pinned at the last measurement. Run with -s for the table."""
import os

import pytest

from ts_sample import catalog, run
from ts_sample.oracle import ORACLE

pytestmark = pytest.mark.heavy        # git-heavy: the quick Windows run in CI leaves it to the full run

# What each path still gets wrong, and why.
_BOTH = {
    "P4.reordered": "parameters are compared by position: a reorder reads as types changed, for review",
    "P5.swapped": "parameters are compared by position: from and to swapped read as no change",
    "P7.type_kind": "a parameter's type changed from string to number is for review",
    "R1.return_kind_arithmetic": "a return type changed is for review, whatever the caller does with the result",
    "E4.alias_kept": "export { collect as charge } is looked up among local declarations and imports only, "
                     "not exports: charge reads as removed",
    "C2.method_not_called": "a change to one method counts in every file that uses the class",
    "V3.overload_removed_not_called": "an overload removed counts in every file that uses the function, "
                                      "whatever its calls pass",
    "Y2.input_required": "a change to an input interface reaches the files that import it, not the callers of "
                         "the function that takes it",
}
WRONG = {"fallback": dict(_BOTH, **{"R3.return_inferred": "the return type is not written in the source"}),
         "compiler": dict(_BOTH, **{"R3.return_inferred": "a return type changed is for review"})}
# Pinned at the first measurement: on both paths 13 of the 16 findings are right, 13 of the 19 found.
FLOORS = {"fallback": {"precision": 13 / 16, "recall": 13 / 19}, "compiler": {"precision": 13 / 16, "recall": 13 / 19}}


@pytest.fixture(scope="module", params=["fallback", "compiler"])
def played(request, tmp_path_factory):
    path = request.param
    if path == "compiler" and not run.TSC.exists():
        if os.environ.get("ORCH_TS_REQUIRED"):
            raise RuntimeError(f"ORCH_TS_REQUIRED is set but {run.TSC} is missing: run npm ci in tests/fixtures/ts")
        pytest.skip("no pinned TypeScript compiler: run npm ci in tests/fixtures/ts")
    with run.isolated(tmp_path_factory.mktemp(f"ts-sample-{path}"), compiler=path == "compiler") as tmp:
        return path, run.run(catalog.SCENARIOS, tmp)


@pytest.mark.parametrize("sid", [s.id for s in catalog.SCENARIOS])
def test_scenario(played, sid, request):
    path, result = played
    if sid in WRONG[path]:
        request.applymarker(pytest.mark.xfail(reason=WRONG[path][sid], strict=True))
    found = sorted((rule, file) for scenario, rule, file in run.cells(result["rows"]) if scenario == sid)
    assert found == sorted(ORACLE[sid])


def test_each_run_took_its_path_and_no_finding_is_strong(played):
    path, result = played
    assert set(result["sources"].values()) == {path}
    assert [row for row in result["rows"] if row["strength"] == "strong"] == []


def test_precision_and_recall_hold_their_floors(played):
    path, result = played
    print("\n" + run.table({path: result}, catalog.SCENARIOS))
    figures = run.metrics(result["rows"], catalog.SCENARIOS)
    for name, floor in FLOORS[path].items():
        assert figures[name] >= floor - 1e-9, (name, figures[name], floor)
