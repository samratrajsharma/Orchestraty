"""orch uninstall, in an isolated state folder, with settings files of every agent that already
hold entries of other tools, a watched repository with a pre-push hook of its own, a workspace's
Antigravity hooks file, and cloud-branch shadows: everything Orchestraty added goes, the
backups come back where that loses nothing, other entries stay, and a second run changes
nothing."""
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from helpers import refuse_writes, symlinks_work
from orchestraty import cli, config, gitio, plugin, uninstall
from orchestraty.adapters import claude
from orchestraty.coordinator.lock import Lock, touch
from orchestraty.paths import State

CLAUDE_BEFORE = ('{\n    "model": "their-model",\n    "env": {"THEIRS": "1"},\n    "hooks": {"PreToolUse": [\n'
                 '        {"matcher": "Bash", "hooks": [{"type": "command", "command": "their-guard"}]}\n    ]}\n}\n')
CODEX_BEFORE = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "their-codex-hook"}]}]}}
PRE_PUSH = "#!/bin/sh\necho their pre-push\n"


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def snapshot(*paths):
    """Each path's bytes, or None when it is missing; for a folder, its files'."""
    out = {}
    for p in paths:
        p = Path(p)
        if p.is_dir():
            for f in sorted(p.rglob("*")):
                out[str(f)] = f.read_bytes() if f.is_file() else "dir"
        else:
            out[str(p)] = p.read_bytes() if p.exists() else None
    return out


@pytest.fixture
def scene(tmp_path, git, monkeypatch, capsys):
    """Orchestraty installed for every agent, with other tools' entries already there."""
    claude_settings = tmp_path / "claude-config" / "settings.json"
    claude_settings.parent.mkdir()
    claude_settings.write_text(CLAUDE_BEFORE, encoding="utf-8")
    codex_hooks = tmp_path / "codex-home" / "hooks.json"
    codex_hooks.parent.mkdir()
    codex_hooks.write_text(json.dumps(CODEX_BEFORE), encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    pre_push = repo / ".git" / "hooks" / "pre-push"
    pre_push.write_text(PRE_PUSH, encoding="utf-8")
    exclude = repo / ".git" / "info" / "exclude"
    exclude_before = exclude.read_bytes()
    monkeypatch.chdir(repo)
    assert cli.main(["init", "--yes"]) == 0                                   # Claude Code, the mod, the push line
    assert cli.main(["init", "--yes", "--agent", "codex", "--no-git-hooks"]) == 0
    assert cli.main(["init", "--yes", "--agent", "antigravity", "--no-git-hooks"]) == 0
    assert cli.main(["init", "--yes", "--agent", "antigravity", "--project", "--no-git-hooks"]) == 0
    assert cli.main(["config", "wake", "on"]) == 0
    state = State()
    shadow = Path(state.root) / "shadows" / "0123456789abcdef.git"
    shadow.mkdir(parents=True)
    (shadow / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    cfg = config.load(state)
    cfg["remote"] = {"some-repo": {"on": True, "remote": "origin", "patterns": ["claude/*"]}}
    config.save(state, cfg)
    # another tool adds an entry to Codex's file after orch init
    later = read(codex_hooks)
    later["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": "their-later-hook"}]})
    codex_hooks.write_text(json.dumps(later), encoding="utf-8")
    capsys.readouterr()
    return {"claude": claude_settings, "codex": codex_hooks, "repo": repo, "pre_push": pre_push, "exclude": exclude,
            "exclude_before": exclude_before, "antigravity": tmp_path / "home" / ".gemini" / "config" / "hooks.json",
            "workspace": repo / ".agents" / "hooks.json", "state": Path(state.root)}


def everything(scene):
    return snapshot(scene["claude"], scene["codex"], scene["antigravity"], scene["workspace"], scene["exclude"],
                    scene["repo"] / ".git" / "config", scene["repo"] / ".git" / "hooks", scene["state"])


def test_everything_orchestraty_added_goes_and_the_rest_stays(scene, git, capsys):
    s = scene
    script = str(Path(s["state"]) / "hooks" / "hook.py")
    assert json.dumps(script)[1:-1] in s["claude"].read_text(encoding="utf-8")          # as JSON writes it
    assert "orch-hooks" in git(s["repo"], "config", "core.hooksPath")
    assert cli.main(["uninstall", "--yes"]) == 0
    out = capsys.readouterr().out
    plan = out.split("Left as it is:")[0]
    assert plan.startswith("orch uninstall will:\n")
    for line in (f"Claude Code: put back {s['claude']} as it was before orch init",
                 f"Codex: take Orchestraty's entries out of {s['codex']}; it changed since orch init",
                 f"Antigravity: delete {s['antigravity']}, which orch init made",
                 f"Antigravity: delete {s['workspace']}, which orch init made",
                 f"git: take the line orch init added (/.agents/hooks.json) out of {s['exclude']}",
                 f"git: take the push line out of the hooks of {s['repo']}",
                 "cloud branches: remove their shadows", "then ask before removing the state folder"):
        assert line in plan, line
    assert "MCP: Orchestraty registered its server with no agent itself" in out
    # the backup came back as it was, byte for byte: its other entries, its formatting
    assert s["claude"].read_text(encoding="utf-8") == CLAUDE_BEFORE
    # Codex's file changed since: only Orchestraty's entries came out, with --yes
    assert read(s["codex"]) == {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "their-codex-hook"}]},
                                                    {"hooks": [{"type": "command", "command": "their-later-hook"}]}]}}
    assert not s["antigravity"].exists() and not s["workspace"].exists() and not (s["repo"] / ".agents").exists()
    assert s["exclude"].read_bytes() == s["exclude_before"]
    assert not (s["repo"] / ".git" / "orch-hooks").exists()
    assert "hookspath" not in git(s["repo"], "config", "--local", "--list").lower()
    assert s["pre_push"].read_text(encoding="utf-8") == PRE_PUSH
    assert git(s["repo"], "status", "--porcelain") == ""
    assert not s["state"].exists()
    # a second run finds nothing and changes nothing
    before = everything(s)
    assert cli.main(["uninstall", "--yes"]) == 0
    assert capsys.readouterr().out.startswith("Nothing of Orchestraty's is left to take out.")
    assert everything(s) == before


def test_keep_state_keeps_the_record_and_backups_and_a_second_run_changes_nothing(scene, capsys):
    s = scene
    assert cli.main(["uninstall", "--yes", "--keep-state"]) == 0
    out = capsys.readouterr().out
    assert f"keep the state folder {s['state']}" in out and "Removed the cloud branches' shadows" in out
    assert s["state"].is_dir() and (s["state"] / "backups").is_dir()
    assert not (s["state"] / "shadows").exists()
    assert all(not v["on"] for v in config.load(State())["remote"].values())          # cloud branches off
    assert s["claude"].read_text(encoding="utf-8") == CLAUDE_BEFORE
    before = everything(s)
    assert cli.main(["uninstall", "--yes", "--keep-state"]) == 0
    assert capsys.readouterr().out.startswith(f"Nothing of Orchestraty's is left to take out. Its state folder "
                                              f"{s['state']} is kept.")
    assert everything(s) == before


def test_a_file_changed_since_orch_init_is_put_back_only_when_asked(scene, capsys):
    s = scene
    asked = []

    def say_yes(question):
        asked.append(question)
        return True
    assert uninstall.run(State(), keep_state=True, ask=say_yes, out=lambda line: None) == 0
    assert asked[0] == "Go ahead?"
    assert asked[1] == f"Put back {s['codex']} as it was before orch init? The changes made to it since then are lost."
    assert read(s["codex"]) == CODEX_BEFORE                       # the later entry went with the backup, as asked
    assert asked[2:] == []                                         # --keep-state: no question about the state folder


def test_answering_no_changes_nothing(scene):
    s = scene
    before = everything(s)
    lines = []
    assert uninstall.run(State(), ask=lambda question: False, out=lines.append) == 1
    assert lines[0] == "orch uninstall will:" and lines[-1] == "Nothing changed."
    assert everything(s) == before


def test_the_state_folder_stays_when_the_answer_is_no(scene):
    s = scene
    answers = iter([True, False])                                   # go ahead; keep the state folder
    lines = []
    assert uninstall.run(State(), ask=lambda question: next(answers, False), out=lines.append) == 0
    assert f"Kept {s['state']}." in lines and s["state"].is_dir()
    assert s["claude"].read_text(encoding="utf-8") == CLAUDE_BEFORE


def test_the_plugin_is_uninstalled_with_claude_codes_own_command(tmp_path, state_root):
    state = State()
    (Path(state_root) / "hooks").mkdir(parents=True)
    plugin.write_switch(state, sys.executable, False)
    plugins = tmp_path / "claude-config" / "plugins"
    plugins.mkdir(parents=True)
    (plugins / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
        "orchestraty@orchestraty": [{"scope": "user", "installPath": "/x", "version": "1"},
                                    {"scope": "local", "installPath": "/x", "version": "1",
                                     "projectPath": str(tmp_path)}]}}), encoding="utf-8")
    ran, lines = [], []

    class Done:
        returncode, stdout, stderr = 0, "", ""

    def runner(argv, **kwargs):
        ran.append((argv, kwargs.get("cwd")))
        return Done()
    assert uninstall.run(state, keep_state=True, assume_yes=True, out=lines.append,
                         which=lambda name: "/bin/claude" if name == "claude" else None, runner=runner) == 0
    argv = ["/bin/claude", "plugin", "uninstall", "orchestraty@orchestraty", "--scope"]
    assert ran == [(argv + ["user"], None), (argv + ["local"], str(tmp_path))]
    assert plugin.read_switch(state) is None
    assert "Turned off the hooks of Claude Code's Orchestraty plugin." in lines
    lines.clear()                                                   # no claude command: the way to do it is shown
    assert uninstall.run(state, keep_state=True, assume_yes=True, out=lines.append, which=lambda name: None) == 0
    assert any("In Claude Code, run /plugin uninstall orchestraty@orchestraty." in line for line in lines)


def test_a_linked_settings_file_is_left_alone(tmp_path, state_root, capsys):
    if not symlinks_work(tmp_path):
        pytest.skip("symbolic links are not available here")
    real = tmp_path / "dotfiles" / "settings.json"
    real.parent.mkdir()
    state = State()
    real.write_text(json.dumps({"hooks": claude.hook_block(sys.executable, state.hook_script)}), encoding="utf-8")
    link = tmp_path / "claude-config" / "settings.json"
    link.parent.mkdir()
    os.symlink(real, link)
    before = real.read_bytes()
    assert cli.main(["uninstall", "--yes"]) == 1                            # its hooks stay: not finished
    out = capsys.readouterr().out
    assert f"{link} is a link, which orch uninstall does not replace" in out
    assert f"{link} still runs Orchestraty's hook script" in out and "did not finish" in out
    assert real.read_bytes() == before and link.is_symlink()


def test_empty_hooks_objects_do_not_hide_the_backup_or_make_work(tmp_path, state_root, repo, monkeypatch, capsys):
    claude_settings = tmp_path / "claude-config" / "settings.json"
    claude_settings.parent.mkdir()
    claude_settings.write_text('{"model": "x", "hooks": {}}\n', encoding="utf-8")
    codex_hooks = tmp_path / "codex-home" / "hooks.json"                     # never installed: nothing of ours
    codex_hooks.parent.mkdir()
    codex_hooks.write_text('{"hooks": {}}\n', encoding="utf-8")
    monkeypatch.chdir(repo)
    assert cli.main(["init", "--yes", "--no-git-hooks"]) == 0
    capsys.readouterr()
    assert cli.main(["uninstall", "--yes", "--keep-state"]) == 0
    out = capsys.readouterr().out
    assert f"Claude Code: put back {claude_settings} as it was before orch init" in out and "Codex" not in out
    assert claude_settings.read_text(encoding="utf-8") == '{"model": "x", "hooks": {}}\n'
    assert codex_hooks.read_text(encoding="utf-8") == '{"hooks": {}}\n'
    assert cli.main(["uninstall", "--yes", "--keep-state"]) == 0
    assert capsys.readouterr().out.startswith("Nothing of Orchestraty's is left to take out.")


def test_a_file_orch_init_wrote_is_found_where_it_was_written(tmp_path, state_root, monkeypatch, capsys):
    first = tmp_path / "codex-first"
    monkeypatch.setenv("CODEX_HOME", str(first))
    assert cli.main(["init", "--yes", "--agent", "codex", "--no-git-hooks"]) == 0
    assert config.load(State())["installed"] == [{"agent": "codex", "path": str(first / "hooks.json")}]
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-later"))             # moved since orch init
    capsys.readouterr()
    assert cli.main(["uninstall", "--yes"]) == 0
    assert f"Codex: delete {first / 'hooks.json'}" in capsys.readouterr().out
    assert not (first / "hooks.json").exists()


def test_a_settings_file_that_cannot_be_written_keeps_the_state_folder(tmp_path, state_root, repo, monkeypatch,
                                                                       capsys):
    settings = tmp_path / "claude-config" / "settings.json"
    settings.parent.mkdir()
    settings.write_text('{"theme": "dark"}\n', encoding="utf-8")
    monkeypatch.chdir(repo)
    assert cli.main(["init", "--yes", "--no-git-hooks"]) == 0
    installed = settings.read_bytes()
    blocked = refuse_writes(monkeypatch, settings)                          # read-only, or held by another program
    capsys.readouterr()
    assert cli.main(["uninstall", "--yes"]) == 1
    out = capsys.readouterr().out
    assert f"Could not: Claude Code: put back {settings}" in out and f"cannot write {settings}" in out
    assert f"Kept {state_root}: {settings} still runs its hook script" in out
    assert "Orchestraty is uninstalled" not in out and "did not finish" in out
    assert settings.read_bytes() == installed and sorted(os.listdir(settings.parent)) == ["settings.json"]
    assert (state_root / "hooks" / "hook.py").is_file()                     # the hooks still work
    blocked.clear()                                                          # once it can be written: a second run
    assert cli.main(["uninstall", "--yes"]) == 0
    assert settings.read_text(encoding="utf-8") == '{"theme": "dark"}\n'     # the backup from before orch init
    assert not state_root.exists()


def test_a_step_that_fails_keeps_the_state_folder(scene, monkeypatch, capsys):
    s = scene
    refuse_writes(monkeypatch, s["exclude"])
    assert cli.main(["uninstall", "--yes"]) == 1
    out = capsys.readouterr().out
    assert "Could not: git: take the line orch init added" in out
    assert f"Kept {s['state']}: a second run of orch uninstall needs its backups." in out
    assert s["state"].is_dir() and s["claude"].read_text(encoding="utf-8") == CLAUDE_BEFORE


@pytest.mark.parametrize("agent", ["codex", "all"])
def test_init_in_a_new_state_moves_push_hooks_outside_the_current_repository(
        tmp_path, state_root, repo, git, monkeypatch, capsys, agent):
    from orchestraty.capture import githooks

    old = tmp_path / "old state"
    original = repo / ".git" / "hooks" / "pre-push"
    original.write_text(PRE_PUSH, encoding="utf-8")
    original.chmod(0o755)
    monkeypatch.setenv("ORCH_HOME", str(old))
    monkeypatch.chdir(repo)
    assert cli.main(["init", "--agent", agent, "--yes"]) == 0

    monkeypatch.chdir(tmp_path / "cwd")
    monkeypatch.setenv("ORCH_HOME", str(state_root))
    assert cli.main(["init", "--agent", agent, "--yes"]) == 0
    target = tmp_path / "target.git"
    git(tmp_path, "init", "-q", "--bare", str(target))
    Path(State(str(old)).hook_script).unlink()
    assert githooks.missing_script(str(repo)) is None
    assert Path(githooks.hook_script(str(repo))).samefile(state_root / "hooks" / "hook.py")
    assert read(state_root / "config.json")["repos"] == [os.path.normpath(str(repo / ".git"))]
    assert "Moved the push line" in capsys.readouterr().out
    git(repo, "-c", "protocol.file.allow=always", "push", str(target), "main")

    assert cli.main(["uninstall", "--yes"]) == 0
    assert "git: take the push line out" in capsys.readouterr().out
    assert not githooks.installed(str(repo))
    assert original.read_text(encoding="utf-8") == PRE_PUSH


@pytest.mark.parametrize("leave_hook", ["skip-git-hooks", "different-owner"])
def test_state_move_leaves_a_push_hook_outside_its_scope(
        tmp_path, state_root, repo, monkeypatch, capsys, leave_hook):
    from orchestraty.capture import githooks

    old = tmp_path / "old state"
    monkeypatch.setenv("ORCH_HOME", str(old))
    monkeypatch.chdir(repo)
    assert cli.main(["init", "--agent", "codex", "--yes"]) == 0
    chain = Path(githooks.chain_folder(str(repo))) / "pre-push"
    flags = []
    if leave_hook == "skip-git-hooks":
        flags = ["--no-git-hooks"]
    else:
        other_script = State(str(tmp_path / "different state")).hook_script
        githooks.install(str(repo), sys.executable, other_script)
    before = chain.read_bytes()

    monkeypatch.chdir(tmp_path / "cwd")
    monkeypatch.setenv("ORCH_HOME", str(state_root))
    capsys.readouterr()
    assert cli.main(["init", "--agent", "codex", "--yes", *flags]) == 0
    assert chain.read_bytes() == before
    assert read(state_root / "config.json")["repos"] == []
    assert "Moved the push line" not in capsys.readouterr().out


def test_the_hooks_of_another_state_folder_come_out_too(tmp_path, state_root, repo, monkeypatch, capsys):
    settings = tmp_path / "claude-config" / "settings.json"
    settings.parent.mkdir()
    settings.write_text('{"theme": "dark"}\n', encoding="utf-8")
    monkeypatch.chdir(repo)
    old = tmp_path / "OneDrive" / "state"
    monkeypatch.setenv("ORCH_HOME", str(old))
    assert cli.main(["init", "--yes", "--no-git-hooks"]) == 0
    monkeypatch.setenv("ORCH_HOME", str(state_root))
    assert cli.main(["init", "--yes", "--no-git-hooks"]) == 0
    data = read(settings)                                     # both folders' hooks, as orch init left them before
    data["hooks"]["Stop"].insert(0, claude.hook_entry(sys.executable, str(old / "hooks" / "hook.py"), "Stop"))
    data["env"][claude.PLUGIN_DIRS] = (";" if os.name == "nt" else ":").join([str(old / "mod"),
                                                                              data["env"][claude.PLUGIN_DIRS]])
    settings.write_text(json.dumps(data), encoding="utf-8")
    capsys.readouterr()
    assert cli.main(["uninstall", "--yes"]) == 0
    assert f"with the hooks of the state folder {old}" in capsys.readouterr().out
    assert read(settings) == {"theme": "dark"} and not state_root.exists()


def test_codex_lines_of_another_state_folder_whose_hook_script_is_gone_come_out_too(tmp_path, state_root, monkeypatch,
                                                                                    capsys):
    hooks_json = tmp_path / "codex-home" / "hooks.json"
    old = tmp_path / "old state"                              # a space: on Windows its lines hold the short form
    monkeypatch.setenv("ORCH_HOME", str(old))
    assert cli.main(["init", "--yes", "--agent", "codex", "--no-git-hooks"]) == 0
    earlier = read(hooks_json)
    (old / "hooks" / "hook.py").unlink()                      # the folder stays
    monkeypatch.setenv("ORCH_HOME", str(state_root))
    assert cli.main(["init", "--yes", "--agent", "codex", "--no-git-hooks"]) == 0
    data = read(hooks_json)                                   # both folders' lines, as orch init left them before
    for event, entries in earlier["hooks"].items():
        data["hooks"][event] = entries + data["hooks"][event]
    hooks_json.write_text(json.dumps(data), encoding="utf-8")
    capsys.readouterr()
    assert cli.main(["uninstall", "--yes"]) == 0
    assert f"with the hooks of the state folder {old}" in capsys.readouterr().out
    assert not hooks_json.exists() and not state_root.exists()   # orch init made the file: nothing else in it


def test_the_exclude_line_for_claude_codes_project_settings_goes_too(repo, git, monkeypatch):
    monkeypatch.chdir(repo)
    exclude = repo / ".git" / "info" / "exclude"
    before = exclude.read_bytes()
    assert cli.main(["init", "--project", "--yes", "--no-git-hooks"]) == 0
    assert exclude.read_bytes() != before
    assert cli.main(["uninstall", "--yes"]) == 0
    assert exclude.read_bytes() == before and not (repo / ".claude").exists()
    assert git(repo, "status", "--porcelain") == ""


def test_a_linked_settings_file_that_runs_the_hook_script_keeps_the_state_folder(tmp_path, state_root, capsys):
    if not symlinks_work(tmp_path):
        pytest.skip("symbolic links are not available here")
    state = State()
    (state_root / "hooks").mkdir(parents=True)
    real = tmp_path / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_text(json.dumps({"hooks": claude.hook_block(sys.executable, state.hook_script)}), encoding="utf-8")
    link = tmp_path / "claude-config" / "settings.json"
    link.parent.mkdir()
    os.symlink(real, link)
    assert cli.main(["uninstall", "--yes"]) == 1
    out = capsys.readouterr().out
    assert f"{link} is a link" in out and f"Kept {state_root}: {link} still runs its hook script" in out
    assert state_root.is_dir()


def test_a_repository_git_refuses_is_said_and_keeps_the_state_folder(scene, monkeypatch, capsys):
    s = scene
    real = gitio.check_ownership

    def dubious(returncode, stderr, cwd):                   # as git says it of a folder another user owns
        if cwd and "repo" in Path(cwd).parts:
            returncode, stderr = 128, f"fatal: detected dubious ownership in repository at '{s['repo']}'\n"
        real(returncode, stderr, cwd)
    monkeypatch.setattr(gitio, "check_ownership", dubious)
    assert cli.main(["uninstall", "--yes"]) == 1
    out = capsys.readouterr().out
    assert f"Could not: git: take the push line out of the hooks of {s['repo']} (core.hooksPath" in out
    assert "(git's safe.directory check)" in out
    assert f"Kept {s['state']}: a second run of orch uninstall needs its backups." in out
    assert "did not finish" in out
    assert s["state"].is_dir() and s["claude"].read_text(encoding="utf-8") == CLAUDE_BEFORE


def test_keep_state_says_a_linked_file_still_runs_the_hook_script(tmp_path, state_root, capsys):
    if not symlinks_work(tmp_path):
        pytest.skip("symbolic links are not available here")
    state = State()
    (state_root / "hooks").mkdir(parents=True)
    real = tmp_path / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_text(json.dumps({"hooks": claude.hook_block(sys.executable, state.hook_script)}), encoding="utf-8")
    link = tmp_path / "claude-config" / "settings.json"
    link.parent.mkdir()
    os.symlink(real, link)
    assert cli.main(["uninstall", "--yes", "--keep-state"]) == 1
    out = capsys.readouterr().out
    assert "Nothing of Orchestraty's is left" not in out
    assert f"{link} still runs Orchestraty's hook script" in out and f"{link} is a link" in out
    assert f"Its state folder {state_root} is kept." in out and "did not finish" in out
    assert state_root.is_dir()


@pytest.fixture
def stuck(tmp_path, state_root, repo, monkeypatch, capsys):
    """Orchestraty installed, and a coordinator that holds its lock and does not stop."""
    settings = tmp_path / "claude-config" / "settings.json"
    settings.parent.mkdir()
    settings.write_text('{"theme": "dark"}\n', encoding="utf-8")
    monkeypatch.chdir(repo)
    assert cli.main(["init", "--yes", "--no-git-hooks"]) == 0
    state = State()
    (state_root / "coordinator.json").write_text(json.dumps({"pid": 4242}), encoding="utf-8")
    real = uninstall.stop_coordinator
    monkeypatch.setattr(uninstall, "stop_coordinator", lambda state, seconds=0.3: real(state, seconds))
    lock = Lock(state.lock)
    assert lock.acquire()
    capsys.readouterr()
    yield settings, lock
    lock.release()


@pytest.mark.parametrize("alive", [True, False], ids=["seen-running", "lock-held"])
def test_a_coordinator_that_does_not_stop_keeps_the_state_folder(stuck, state_root, alive, capsys):
    settings, lock = stuck
    if alive:                                                # its heartbeat is fresh: the plan stops it first
        touch(State().alive)
    assert cli.main(["uninstall", "--yes"]) == 1
    out = capsys.readouterr().out
    assert f"Kept {state_root}: the coordinator (pid 4242) did not stop" in out
    assert "did not finish" in out and "Removed" not in out
    for name in ("config.json", "backups", os.path.join("hooks", "hook.py")):
        assert (state_root / name).exists(), name
    assert settings.read_text(encoding="utf-8") == '{"theme": "dark"}\n'
    lock.release()                                            # once it has stopped: a second run
    assert cli.main(["uninstall", "--yes"]) == 0
    assert not state_root.exists()


@pytest.mark.parametrize("second", ["antigravity", "subfolder"])
def test_every_exclude_line_goes_after_two_project_inits(repo, git, monkeypatch, capsys, second):
    monkeypatch.chdir(repo)
    exclude = repo / ".git" / "info" / "exclude"
    before = exclude.read_bytes()
    assert cli.main(["init", "--project", "--yes", "--no-git-hooks"]) == 0
    if second == "antigravity":
        assert cli.main(["init", "--agent", "antigravity", "--project", "--yes", "--no-git-hooks"]) == 0
    else:
        (repo / "sub").mkdir()
        monkeypatch.chdir(repo / "sub")
        assert cli.main(["init", "--project", "--yes", "--no-git-hooks"]) == 0
    assert len(exclude.read_bytes().splitlines()) == len(before.splitlines()) + 2
    capsys.readouterr()
    assert cli.main(["uninstall", "--yes"]) == 0
    added = "/.agents/hooks.json" if second == "antigravity" else "/sub/.claude/settings.local.json"
    out = capsys.readouterr().out
    assert f"git: take the lines orch init added (/.claude/settings.local.json, {added}) out of" in out
    assert exclude.read_bytes() == before
    assert git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("twice", [False, True], ids=["one-init", "two-inits"])
@pytest.mark.parametrize("before", [b"# mine\nbuild/", None], ids=["no-last-newline", "no-file"])
def test_exclude_goes_back_byte_for_byte(repo, git, monkeypatch, before, twice):
    monkeypatch.chdir(repo)
    info = repo / ".git" / "info"
    exclude = info / "exclude"
    if before is None:                                       # as git init --template= leaves it
        shutil.rmtree(info)
    else:
        exclude.write_bytes(before)
    assert cli.main(["init", "--project", "--yes", "--no-git-hooks"]) == 0
    if twice:
        assert cli.main(["init", "--agent", "antigravity", "--project", "--yes", "--no-git-hooks"]) == 0
    assert b"/.claude/settings.local.json\n" in exclude.read_bytes()
    assert cli.main(["uninstall", "--yes"]) == 0
    if before is None:
        assert not exclude.exists() and not info.exists()
    else:
        assert exclude.read_bytes() == before
    assert git(repo, "status", "--porcelain") == ""


def test_a_push_line_whose_folder_is_gone_comes_out_too(scene, git, capsys):
    shutil.rmtree(scene["repo"] / ".git" / "orch-hooks")                   # core.hooksPath still names it
    assert cli.main(["uninstall", "--yes"]) == 0
    assert f"git: take the push line out of the hooks of {scene['repo']}" in capsys.readouterr().out
    assert "core.hookspath" not in git(scene["repo"], "config", "--local", "--list").lower()


def test_restore_deletes_a_file_orch_init_made_and_keeps_one_that_was_there(repo, git, monkeypatch, capsys):
    """A settings file orch init made holds nothing but its hooks: orch restore deletes it (in a
    worktree, nothing is left untracked) where it left {}. One that was there before stays."""
    monkeypatch.chdir(repo)
    user = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "settings.json"
    codex_hooks = Path(os.environ["CODEX_HOME"]) / "hooks.json"
    project = (repo / ".claude" / "settings.local.json", repo / ".agents" / "hooks.json")
    for argv in (["init", "--yes", "--no-git-hooks"], ["init", "--yes", "--project", "--no-git-hooks"],
                 ["init", "--yes", "--agent", "codex", "--no-git-hooks"],
                 ["init", "--yes", "--agent", "antigravity", "--project", "--no-git-hooks"]):
        assert cli.main(argv) == 0, argv
    assert all(p.exists() for p in (user, codex_hooks) + project)
    capsys.readouterr()
    for argv in (["restore", "--yes"], ["restore", "--yes", "--project"], ["restore", "--yes", "--agent", "codex"],
                 ["restore", "--yes", "--agent", "antigravity", "--project"]):
        assert cli.main(argv) == 0, argv
    out = capsys.readouterr().out
    assert out.count("which orch init made and which held nothing else") == 4, out
    assert not any(p.exists() for p in (user, codex_hooks) + project)
    assert not (repo / ".claude").exists() and not (repo / ".agents").exists()
    assert git(repo, "status", "--porcelain", "--untracked-files=all") == ""
    user.write_text("{}\n", encoding="utf-8")                                # the user's own, before orch init
    assert cli.main(["init", "--yes", "--no-git-hooks"]) == 0
    assert cli.main(["restore", "--yes"]) == 0
    assert user.read_text(encoding="utf-8") == "{}\n"


def test_uninstall_deletes_an_empty_file_an_earlier_restore_left(repo, git, monkeypatch, capsys):
    """An earlier orch restore left {} in files orch init made: orch uninstall deletes them. A {}
    the user makes after orch restore deleted the file is the user's, and stays."""
    from orchestraty.capture import install as hooks
    monkeypatch.chdir(repo)
    state = State()
    user = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "settings.json"
    project = repo / ".claude" / "settings.local.json"
    assert cli.main(["init", "--yes", "--no-git-hooks"]) == 0
    assert cli.main(["init", "--yes", "--project", "--no-git-hooks"]) == 0
    for path in (user, project):                                             # as orch restore did before
        hooks.backup(state, str(path), "uninstall")
        path.write_text("{}\n", encoding="utf-8")
    assert uninstall.run(state, keep_state=True, assume_yes=True, out=lambda line: None) == 0
    assert not user.exists() and not project.exists() and not (repo / ".claude").exists()
    assert git(repo, "status", "--porcelain", "--untracked-files=all") == ""
    assert cli.main(["init", "--yes", "--no-git-hooks"]) == 0
    assert cli.main(["restore", "--yes"]) == 0 and not user.exists()
    user.write_text("{}\n", encoding="utf-8")                                # the user's own now
    assert uninstall.run(state, keep_state=True, assume_yes=True, out=lambda line: None) == 0
    assert user.read_text(encoding="utf-8") == "{}\n"
