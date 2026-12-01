"""The standalone two-machine scenario uses installed hooks and running coordinators."""
import json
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


def hook_output(two_machines, agent, event):
    assert two_machines.returncode == 0, two_machines.stdout + two_machines.stderr
    prefix = f"     {agent} {event} "
    lines = [line[len(prefix):] for line in two_machines.stdout.splitlines() if line.startswith(prefix)]
    assert len(lines) == 1, f"expected one {agent} {event} response"
    return json.loads(lines[0])


def test_codex_gets_the_team_note_with_its_post_tool_use_result(two_machines):
    response = hook_output(two_machines, "codex", "PostToolUse")
    assert set(response) == {"hookSpecificOutput"}
    specific = response["hookSpecificOutput"]
    assert set(specific) == {"hookEventName", "additionalContext"}
    assert specific["hookEventName"] == "PostToolUse"
    assert "teammate alice (branch feat/charge) changed the contract of charge" in specific["additionalContext"]
    assert "codex_caller.py" in specific["additionalContext"]


def test_antigravity_gets_the_team_note_before_its_next_invocation(two_machines):
    response = hook_output(two_machines, "antigravity", "PreInvocation")
    assert set(response) == {"injectSteps"}
    (step,) = response["injectSteps"]
    assert set(step) == {"ephemeralMessage"}
    assert "teammate alice (branch feat/charge) changed the contract of charge" in step["ephemeralMessage"]
    assert "antigravity_caller.py" in step["ephemeralMessage"]


def test_bob_recovers_after_an_outage_and_stops_showing_the_merge(two_machines):
    assert two_machines.returncode == 0, two_machines.stdout + two_machines.stderr
    output = two_machines.stdout
    assert "bob's fetch failed while offline" in output
    assert "bob did not see alice's next push while offline" in output
    assert "bob still showed alice's branch while offline" in output
    assert "bob saw alice's next push after reconnecting" in output
    assert "alice's merged branch is gone from status" in output
