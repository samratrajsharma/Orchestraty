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


def run_script(folder, *args):
    env = dict(os.environ, TEMP=str(folder), TMP=str(folder), TMPDIR=str(folder))
    return subprocess.run([sys.executable, "-B", str(SCRIPT), *args], cwd=folder, env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=600)


@pytest.fixture(scope="module", params=["local", "remote"])
def two_machines(tmp_path_factory, request):
    if shutil.which("git") is None:
        pytest.skip("git not available on PATH")
    folder = tmp_path_factory.mktemp("two-machines")
    args = []
    default = "main"
    if request.param == "remote":
        default = "trunk"
        bare = folder / "remote.git"
        env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        subprocess.run(["git", "init", "--bare", f"--initial-branch={default}", "-q", str(bare)],
                       cwd=folder, env=env, capture_output=True, check=True, timeout=30)
        args = ["--remote", bare.as_uri()]
    result = run_script(folder, "--keep", *args)
    print(result.stdout, end="")
    if result.returncode == 0:
        assert f"a squash into {default} retires the team session" in result.stdout
    return result


def test_pushed_contract_reaches_bobs_status_and_hook(two_machines):
    assert two_machines.returncode == 0, two_machines.stdout + two_machines.stderr
    shown = re.search(r"alice's branch shown after (\d+\.\d+) s", two_machines.stdout)
    assert shown and float(shown.group(1)) <= 120
    assert re.search(r"her record went to the (custom ref|orchestraty/records branch)", two_machines.stdout)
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


def test_remote_run_refuses_a_repository_with_existing_refs(tmp_path, repo, git):
    bare = tmp_path / "existing.git"
    git(tmp_path, "clone", "-q", "--bare", str(repo), str(bare))
    before = git(bare, "show-ref")
    result = run_script(tmp_path, "--remote", bare.as_uri())
    assert result.returncode == 1
    assert "--remote needs an empty private repository" in result.stderr
    assert git(bare, "show-ref") == before


@pytest.mark.parametrize("url", [
    "https://name:sample@forge.example/owner/repo.git",
    "https://forge.example/owner/repo.git?access_token=sample",
    "http://forge.example/owner/repo.git",
])
def test_remote_run_rejects_unsafe_http_urls(tmp_path, url):
    result = run_script(tmp_path, "--remote", url)
    assert result.returncode == 2
    assert "use an HTTPS clone URL without user information, queries or fragments" in result.stderr
    assert url not in result.stderr


def test_remote_run_uses_owner_git_settings_and_temporary_state(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    from two_machines import Machine

    gitconfig = tmp_path / "owner.gitconfig"
    gitconfig.write_text("[credential]\n\thelper = manager\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    real = Machine(tmp_path / "remote-mode", "alice", real_host=True)
    local = Machine(tmp_path / "local-mode", "bob")
    assert real.env["GIT_CONFIG_GLOBAL"] == str(gitconfig)
    assert (real.env["GIT_TERMINAL_PROMPT"], real.env["GCM_INTERACTIVE"]) == ("0", "never")
    assert real.state == tmp_path / "remote-mode" / "state"
    assert local.env["GIT_CONFIG_GLOBAL"] == str(tmp_path / "local-mode" / "gitconfig")
    assert local.env["GIT_ALLOW_PROTOCOL"] == "file"
