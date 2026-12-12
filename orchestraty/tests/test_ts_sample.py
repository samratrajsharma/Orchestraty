"""The labelled sample of TypeScript contract findings (tests/ts_sample): session A changes the
exported API of a small TypeScript shop, session B edits a file of it, and the oracle, written
before the first run, says which findings B's file should get. Played twice: with the source
fallback, and with the compiler (the pinned TypeScript in tests/fixtures/ts, which CI installs
with npm ci; skipped without it, unless ORCH_TS_REQUIRED is set). Each scenario is a test of its
own, one a path still gets wrong is expected to fail (and fails the run once it passes), no
finding about TypeScript may be strong, and precision and recall must stay at or above the floors
pinned at the last measurement, for the first forty scenarios (the first fixes were made from
them), for the twelve held out from those fixes, and for the twenty of the second round (common
refactors none of those covers), apart. Run with -s for the tables."""
import os

import pytest

from ts_sample import catalog, run
from ts_sample.oracle import ORACLE

pytestmark = pytest.mark.heavy        # git-heavy: the quick Windows run in CI leaves it to the full run

# What each path still gets wrong, and why.
_HELD_OUT = {
    "H3.result_passed_on": "a result is followed into arithmetic and members, not into the function it is passed to",
    "H4.input_read_only": "a required property added to an input counts in every file that imports the input, "
                          "though one that only reads it does not break",
}
_SECOND = {
    "J1.moved_star": "an export gone from a module counts as removed, though export * still exports it",
    "J2.reexport_broken": "a named re-export of a removed export is not a use",
    "J3.return_nullable": "a return type that may now be undefined is a change for review only",
    "J5.made_async": "a return type that is now a Promise is a change for review only",
    "J6.async_condition": "a return type that is now a Promise is a change for review only",
    "J12.rest_parameter": "a parameter made a rest parameter is a change for review only",
    "J13.getter": "a method made a getter is a change for review only",
    "J16.result_returned": "a result is followed into arithmetic and members, not out of a return",
    "J20.strict_equal": "a result compared with === is not counted",
}
WRONG = {"fallback": dict(_HELD_OUT, **_SECOND, **{"R3.return_inferred": "the return type is not written in the source"}),
         "compiler": dict(_HELD_OUT, **_SECOND)}
GROUPS = {"first forty": catalog.SCENARIOS, "held out": catalog.HELD_OUT, "second round": catalog.SECOND}
# Pinned at the last measurement. The first forty: every finding right, 18 of the 19 expected found
# with the fallback, all 19 with the compiler. Held out: 8 of the 9 findings right, 8 of the 9
# expected found, on both paths. The second round: 4 of the 5 findings right, 4 of the 12
# expected found, on both paths.
FLOORS = {("fallback", "first forty"): {"precision": 1.0, "recall": 18 / 19},
          ("compiler", "first forty"): {"precision": 1.0, "recall": 1.0},
          ("fallback", "held out"): {"precision": 8 / 9, "recall": 8 / 9},
          ("compiler", "held out"): {"precision": 8 / 9, "recall": 8 / 9},
          ("fallback", "second round"): {"precision": 4 / 5, "recall": 4 / 12},
          ("compiler", "second round"): {"precision": 4 / 5, "recall": 4 / 12}}


@pytest.fixture(scope="module", params=["fallback", "compiler"])
def played(request, tmp_path_factory):
    path = request.param
    if path == "compiler" and not run.TSC.exists():
        if os.environ.get("ORCH_TS_REQUIRED"):
            raise RuntimeError(f"ORCH_TS_REQUIRED is set but {run.TSC} is missing: run npm ci in tests/fixtures/ts")
        pytest.skip("no pinned TypeScript compiler: run npm ci in tests/fixtures/ts")
    with run.isolated(tmp_path_factory.mktemp(f"ts-sample-{path}"), compiler=path == "compiler") as tmp:
        return path, run.run(catalog.ALL, tmp)


@pytest.mark.parametrize("sid", [s.id for s in catalog.ALL])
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


@pytest.mark.parametrize("group", GROUPS)
def test_precision_and_recall_hold_their_floors(played, group):
    path, result = played
    print(f"\n{group}:\n" + run.table({path: result}, GROUPS[group]))
    figures = run.metrics(result["rows"], GROUPS[group])
    for name, floor in FLOORS[(path, group)].items():
        assert figures[name] >= floor - 1e-9, (name, figures[name], floor)
