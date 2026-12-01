"""The weekly visibility probe runs with the team fetch: a repository made public without a policy
change stops team sync until the policy says public (and agrees to share there)."""
import pytest

from orchestraty import remote
from orchestraty.team import probe, teamfile
from team_harness import team  # noqa: F401 (fixture)

pytestmark = pytest.mark.heavy


def test_the_weekly_probe_runs_with_the_team_fetch_and_stops_sharing(team, monkeypatch):  # noqa: F811
    alice = team.alice
    alice.team_on()
    common_dir = str(alice.clone / ".git")
    shadow = remote.Shadow(alice.state, common_dir)
    alice.settle()
    assert alice.coordinator().team.sync_on(common_dir)
    asked = []
    monkeypatch.setattr(probe, "https_form", lambda url: "https://git.example.invalid/acme/app.git")
    monkeypatch.setattr(probe, "anonymous_read", lambda url, timeout=probe.TIMEOUT: asked.append(url) or True)
    teamfile.update(shadow, probe={"anonymous_read": False, "checked": 1})          # a week and more ago
    alice.coordinator().team.fetch_now(common_dir, "origin", 120, alice.clock())
    assert asked and probe.last(shadow)[0] is True
    alice.settle()
    assert not alice.coordinator().team.sync_on(common_dir)                          # public now: nothing is sent
    asked.clear()
    alice.coordinator().team.fetch_now(common_dir, "origin", 120, alice.clock())
    assert not asked                                                                 # not again within the week
