"""The state folder is for its user alone, and folder projects' secrets are not copied into it."""
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import spool_event
from orchestraty import config, doctor, files
from orchestraty.capture import install
from orchestraty.coordinator import main as cmain
from orchestraty.livemap import index, snapshots
from orchestraty.livemap import map as livemap
from orchestraty.paths import State
from orchestraty.team import policy

posix = pytest.mark.skipif(os.name == "nt", reason="Windows keeps a folder's rights in an access list")
KEPT = {"a.py": "def charge(amount):\n    return amount\n", "web/app.ts": "export const a = 1\n",
        "README.md": "# shop\n", "settings.toml": "[tool]\n", "package.json": '{"workspaces": ["web"]}\n'}
NOT_KEPT = {".env": "API_KEY=sk-not-a-real-key\n", "deploy_key": "a private key\n", "certs/site.pem": "a certificate\n",
            ".aws/tool.py": "KEY = 'not a real one'\n", "credentials.json": '{"token": "none"}\n', "data.csv": "1,2\n",
            ".env.local.toml": "key = 1\n"}


@pytest.fixture
def state(state_root):
    return State(str(state_root))


@pytest.fixture
def folder(tmp_path):
    top = tmp_path / "shop"
    for rel, text in {**KEPT, **NOT_KEPT}.items():
        path = top.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    return top


def copies(state):
    """The texts of every file under the state folder's folders/, its JSON files left out."""
    found = []
    for top, _, names in os.walk(os.path.join(state.root, "folders")):
        for name in names:
            path = os.path.join(top, name)
            if os.path.basename(top).startswith("tree-") or not name.endswith(".json"):
                with open(path, encoding="utf-8") as fh:
                    found.append(fh.read())
    return found


def test_of_a_folder_project_only_what_is_read_again_is_copied(state, folder):
    base = snapshots.take(state.root, str(folder))
    tree = snapshots.tree(state.root, str(folder), base)
    assert sorted(copies(state)) == sorted(list(KEPT.values()) * 2)                # an object and the tree's file each
    assert sorted(os.listdir(tree)) == ["README.md", "a.py", "package.json", "settings.toml", "web"]
    (folder / ".env").write_text("API_KEY=sk-another-one\n", encoding="utf-8")    # seen to change all the same
    (folder / "data.csv").unlink()
    assert snapshots.changed_files(state.root, str(folder), base) == {".env": "M", "data.csv": "D"}


def test_code_among_secrets_is_listed_as_not_compared(state, folder):
    base = snapshots.take(state.root, str(folder))
    (folder / ".aws" / "tool.py").write_text("def key(name):\n    return name\n", encoding="utf-8")
    cache = index.ParseCache()
    for _ in range(2):
        before, head, _, unread = livemap._parses(cache, {}, str(folder), base, {".aws/tool.py": "M", "a.py": "M"},
                                                  state_root=state.root)
        assert unread == {".aws/tool.py": livemap.NOT_READ} and before[".aws/tool.py"] is None
        assert [s.name for s in before["a.py"].symbols] == ["charge"]


def test_the_names_of_secrets_are_those_team_sync_never_shares():
    """One list, read in two ways: the policy's path globs and one expression."""
    none = policy.Policy()
    for rel in [*KEPT, *NOT_KEPT, "a/.ENV", "x/.env.d/y.py", "prod.env", "a.envy", "my.pem.py", "id_rsa", "id_rsa.pub",
                "a/.ssh/config", "terraform.tfstate.backup", "key", "a.key", "keys/a", ".npmrc", "x.npmrc"]:
        assert files.usually_secret(rel) == none.path_denied(rel), rel


def test_what_earlier_versions_copied_is_deleted_once(state, folder, monkeypatch):
    with monkeypatch.context() as earlier:
        earlier.setattr(snapshots, "_read_again", lambda rel: True)
        base = snapshots.take(state.root, str(folder))
        snapshots.tree(state.root, str(folder), base)
    assert NOT_KEPT[".env"] in copies(state)
    config.watch(state, str(folder))
    spool_event(state.root, "s", "SessionStart", folder)
    open(state.stop, "w").close()
    monkeypatch.setattr(cmain, "_remove", lambda path: None)                       # the request to stop stays
    assert cmain.run(state, scan_seconds=0.01) == cmain.OK
    assert sorted(copies(state)) == sorted(KEPT.values())
    blobs = snapshots.blob_ids(state.root, str(folder), base, ["a.py"])
    assert snapshots.read_blobs(state.root, blobs.values()) == {blobs["a.py"]: KEPT["a.py"].encode()}
    assert snapshots.changed_files(state.root, str(folder), base) == {}
    assert os.path.exists(os.path.join(snapshots.tree(state.root, str(folder), base), "web", "app.ts"))
    monkeypatch.setattr(snapshots, "_read_again", None)                            # not looked at again
    snapshots.tidy(state.root)


def test_nothing_is_deleted_while_a_snapshot_cannot_be_opened(state, folder, monkeypatch):
    with monkeypatch.context() as earlier:
        earlier.setattr(snapshots, "_read_again", lambda rel: True)
        base = snapshots.take(state.root, str(folder))
    had = sorted(copies(state))
    (listed,) = Path(state.root, "folders", "projects").glob("*/snap-*.json")
    away = listed.rename(listed.with_name("away.json"))
    listed.mkdir()                                                                 # stands for one held open
    with pytest.raises(OSError):
        snapshots.tidy(state.root)
    assert sorted(copies(state)) == had
    listed.rmdir()
    away.rename(listed)
    (listed.parent / "snap-damaged.json").write_text("{", encoding="utf-8")
    snapshots.tidy(state.root)
    assert sorted(copies(state)) == sorted(KEPT.values())
    assert snapshots.changed_files(state.root, str(folder), base) == {}


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


@posix
def test_the_state_folder_opens_for_its_user_only(state, folder):
    install.check_state_folder(state)
    assert mode(state.root) == 0o700
    os.chmod(state.root, 0o755)                                                    # as 0.3.0 made it
    assert state.open_to_others()
    said = [c.text for c in doctor.checks(state, str(folder), index=False) if "its rights let other users" in c.text]
    assert len(said) == 1
    config.save(state, config.load(state))
    assert mode(state.root) == 0o700 and not state.open_to_others()
    os.chmod(state.root, 0o755)
    child = subprocess.run([sys.executable, "-c", "from orchestraty.coordinator.main import run; from orchestraty.paths "
                            "import State; s = State(); open(s.stop, 'w').close(); run(s)"], timeout=60)
    assert child.returncode == 0 and mode(state.root) == 0o700
    blob = snapshots.blob_ids(state.root, str(folder), snapshots.take(state.root, str(folder)), ["a.py"])["a.py"]
    assert mode(snapshots._object(state.root, blob)) == 0o600
