"""The standalone two-machine scenario uses installed hooks and running coordinators."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.heavy

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "two_machines.py"


@pytest.fixture(scope="module")
def two_machines(tmp_path_factory):
    if shutil.which("git") is None:
        pytest.skip("git not available on PATH")
    folder = tmp_path_factory.mktemp("two-machines")
    env = dict(os.environ, TEMP=str(folder), TMP=str(folder), TMPDIR=str(folder))
    result = subprocess.run([sys.executable, "-B", str(SCRIPT)], cwd=folder, env=env, capture_output=True,
                            text=True, encoding="utf-8", timeout=600)
    print(result.stdout, end="")
    return result


def test_pushed_contract_reaches_bobs_status_and_hook(two_machines):
    assert two_machines.returncode == 0, two_machines.stdout + two_machines.stderr
    shown = re.search(r"alice's branch shown after (\d+\.\d+) s", two_machines.stdout)
    assert shown and float(shown.group(1)) <= 120
    assert "teammate alice (branch feat/charge) changed the contract of charge" in two_machines.stdout


def test_bob_recovers_after_an_outage_and_stops_showing_the_merge(two_machines):
    assert two_machines.returncode == 0, two_machines.stdout + two_machines.stderr
    output = two_machines.stdout
    assert "bob's fetch failed while offline" in output
    assert "bob did not see alice's next push while offline" in output
    assert "bob saw alice's next push after reconnecting" in output
    assert "alice's merged branch is gone from status" in output
