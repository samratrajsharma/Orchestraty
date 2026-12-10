"""The activity feed's text, executed with the dashboard's JavaScript."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from orchestraty.coordinator.record import Record
from orchestraty.paths import State
from orchestraty.ui import data
from test_ui_data import session_row

APP = Path(__file__).resolve().parents[1] / "orchestraty" / "ui" / "static" / "app.js"


def dashboard_value(state, expression):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is needed to run the dashboard script")
    script = r"""
const fs = require('node:fs')
const vm = require('node:vm')
const state = JSON.parse(fs.readFileSync(0, 'utf8'))
const app = fs.readFileSync(process.argv[1], 'utf8')
const sandbox = { document: { documentElement: { dataset: {} }, addEventListener () {} }, state }
const value = vm.runInNewContext(app + '\nObject.assign(ui, state); ' + process.argv[2], sandbox)
console.log(JSON.stringify(value))
"""
    result = subprocess.run([node, "-e", script, str(APP), expression], input=json.dumps(state), text=True,
                            capture_output=True, check=True, timeout=10)
    return json.loads(result.stdout)


def feed_items(state):
    return dashboard_value(state, "feedItems()")


def test_the_demo_tour_is_loaded_only_on_its_own_page():
    dashboard = dashboard_value({}, "urlsFor({name: 'home'}, true)")
    tour = dashboard_value({}, "urlsFor({name: 'demo'}, true)")

    assert "demo" not in dashboard
    assert tour["demo"] == "/api/demo"
    assert tour["findings"] == dashboard["findings"]


def test_a_prepared_push_line_is_listed_as_ready():
    [line] = feed_items({"push": {"push": [{"name": "wt-a", "session": "wt-a", "line": "Check the caller",
                                          "modified": "2026-12-06T12:00:00Z"}]}})
    assert line["text"] == "Push line ready for wt-a"
    assert line["note"] == "Check the caller"


def test_a_claim_deadline_shows_the_browsers_local_date(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    claim = {"id": 1, "target": "shop", "kind": "area", "until": "2026-11-13T22:42:57Z"}
    rendered, date, local_day = dashboard_value({"claim": claim}, """
(() => {
  h = (tag, attrs, ...children) => children.join(' ')
  const date = new Date(state.claim.until)
  const text = date.toLocaleString([], {year: 'numeric', month: 'short', day: 'numeric',
                                       hour: '2-digit', minute: '2-digit'})
  return [claimRow(state.claim, null), text, date.getDate()]
})()
""")
    assert local_day == 14
    assert f"until {date}" in rendered


def test_a_claim_note_names_the_target_in_activity(state_root, tmp_path):
    state = State(str(state_root))
    record = Record(state.record)
    try:
        with record.transaction():
            repo = record.repo_id(str(tmp_path / "repo" / ".git"))
            record.put_session(session_row("A", repo, str(tmp_path / "wt-a")))
            record.put_session(session_row("B", repo, str(tmp_path / "wt-b")))
            claim = record.add_claim(repo, "A", "area", "shop", "", False, 100, 200)
            record.add_note(f"claim|{claim}", "B", "edit", "notes/B/area/shop.json", "The claim note.", 110)
            record.end_claim(claim, 200, "released")
    finally:
        record.close()

    [line] = feed_items({"notes": data.notes_payload(state)})
    assert f"about the claim on shop/ (#{claim})" in line["text"]
    assert line["href"] == "#/claims"
