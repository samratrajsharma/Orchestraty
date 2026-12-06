"""The activity feed's text, executed with the dashboard's JavaScript."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "orchestraty" / "ui" / "static" / "app.js"


def feed_items(state):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is needed to run the dashboard script")
    script = r"""
const fs = require('node:fs')
const vm = require('node:vm')
const state = JSON.parse(fs.readFileSync(0, 'utf8'))
const app = fs.readFileSync(process.argv[1], 'utf8')
const sandbox = { document: { documentElement: { dataset: {} }, addEventListener () {} }, state }
const items = vm.runInNewContext(app + '\nObject.assign(ui, state); feedItems()', sandbox)
console.log(JSON.stringify(items))
"""
    result = subprocess.run([node, "-e", script, str(APP)], input=json.dumps(state), text=True,
                            capture_output=True, check=True, timeout=10)
    return json.loads(result.stdout)


def test_a_prepared_push_line_is_listed_as_ready():
    [line] = feed_items({"push": {"push": [{"name": "wt-a", "session": "wt-a", "line": "Check the caller",
                                          "modified": "2026-12-06T12:00:00Z"}]}})
    assert line["text"] == "Push line ready for wt-a"
    assert line["note"] == "Check the caller"
