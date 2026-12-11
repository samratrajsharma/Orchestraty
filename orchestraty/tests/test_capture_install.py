"""Tests for the installer and the orch init / orch restore commands. Every settings file is
synthetic and lives in tmp_path."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import refuse_writes, spool_lines, symlinks_work
from orchestraty import cli
from orchestraty.capture import install as ins
from orchestraty.paths import State


@pytest.fixture
def state(state_root):
    return State(str(state_root))


@pytest.fixture
def settings(tmp_path):
    return tmp_path / "claude-config" / "settings.json"


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def our_hook(state, event):
    return {"type": "command", "command": sys.executable,
            "args": ["-S", "-I", state.hook_script, "claude", event], "timeout": ins.TIMEOUT_SECONDS}


def test_install_into_a_missing_settings_file(state, settings):
    changed, saved = ins.install(state, str(settings), sys.executable)
    assert changed and saved is None
    assert Path(state.hook_script).read_bytes() == Path(ins.HOOK_SOURCE).read_bytes()
    data = read(settings)
    assert list(data) == ["hooks"] and sorted(data["hooks"]) == sorted(ins.EVENTS)


def test_every_entry_is_in_exec_form_with_the_right_matcher(state, settings):
    ins.install(state, str(settings), sys.executable)
    hooks = read(settings)["hooks"]
    for event in ins.EVENTS:
        [entry] = hooks[event]
        assert entry["hooks"] == [our_hook(state, event)]
        assert entry.get("matcher") == ins.MATCHERS.get(event)
    assert hooks["PreToolUse"][0]["matcher"] == "Edit|Write|MultiEdit|NotebookEdit"
    assert hooks["PostToolUse"][0]["matcher"] == "*"
    assert os.path.isabs(hooks["Stop"][0]["hooks"][0]["command"])


def test_other_settings_and_hooks_are_kept_and_a_second_run_changes_nothing(state, settings):
    other = {"hooks": [{"type": "command", "command": "/usr/bin/true"}]}
    write(settings, {"model": "x", "env": {"A": "1"}, "hooks": {"Stop": [other], "Custom": [other]}})
    assert ins.install(state, str(settings), sys.executable)[0]
    first = settings.read_bytes()
    assert ins.install(state, str(settings), sys.executable) == (False, None)
    assert settings.read_bytes() == first
    data = read(settings)
    assert data["model"] == "x" and data["env"] == {"A": "1"}
    assert data["hooks"]["Custom"] == [other]
    assert data["hooks"]["Stop"][0] == other and len(data["hooks"]["Stop"]) == 2
    assert len(os.listdir(state.backups)) == 1                     # only the change was backed up


def test_an_older_entry_of_ours_is_replaced_not_doubled(state, settings):
    old = {"hooks": [{"type": "command", "command": sys.executable, "args": ["-S", state.hook_script, "claude"],
                      "timeout": 99}]}
    write(settings, {"hooks": {"Stop": [old], "PostToolUse": [old]}})
    ins.install(state, str(settings), sys.executable)
    hooks = read(settings)["hooks"]
    assert hooks["Stop"] == [{"hooks": [our_hook(state, "Stop")]}]
    assert len(hooks["PostToolUse"]) == 1


def test_the_file_is_backed_up_before_a_change(state, settings):
    write(settings, {"model": "before"})
    before = settings.read_bytes()
    changed, saved = ins.install(state, str(settings), sys.executable)
    assert changed and saved
    assert Path(saved, ins.BACKUP_NAME).read_bytes() == before
    source, reason = Path(saved, ins.BACKUP_SOURCE).read_text(encoding="utf-8").splitlines()
    assert os.path.normcase(source) == os.path.normcase(str(settings)) and reason == "install"


def test_uninstall_removes_only_ours(state, settings):
    other = {"hooks": [{"type": "command", "command": "/usr/bin/true"}]}
    write(settings, {"model": "x", "hooks": {"Stop": [other]}})
    ins.install(state, str(settings), sys.executable)
    changed, saved = ins.uninstall(state, str(settings))
    assert changed and saved
    assert read(settings) == {"model": "x", "hooks": {"Stop": [other]}}
    assert ins.uninstall(state, str(settings)) == (False, None)


def test_uninstall_drops_a_hooks_object_it_emptied(state, settings):
    write(settings, {"model": "x"})
    ins.install(state, str(settings), sys.executable)
    ins.uninstall(state, str(settings))
    assert read(settings) == {"model": "x"}


def test_restore_from_backup_puts_back_the_exact_file_from_before_install(state, settings):
    settings.parent.mkdir(parents=True)
    settings.write_bytes(b'{"model":  "original"}  ')               # odd spacing survives byte for byte
    original = settings.read_bytes()
    ins.install(state, str(settings), sys.executable)
    assert settings.read_bytes() != original
    folder, others = ins.restore_backup(state, str(settings))
    assert folder and others == [] and settings.read_bytes() == original
    assert ins.restore_backup(state, str(settings)) == (folder, [])   # the same one again, never a toggle
    assert settings.read_bytes() == original


def test_restore_from_backup_uses_the_last_install(state, settings):
    write(settings, {"model": "original"})
    ins.install(state, str(settings), sys.executable)
    ins.uninstall(state, str(settings))
    write(settings, {"model": "changed later"})
    ins.install(state, str(settings), sys.executable)
    ins.restore_backup(state, str(settings))
    assert read(settings) == {"model": "changed later"}


def test_restore_from_backup_without_one(state, settings):
    write(settings, {"model": "x"})
    assert ins.restore_backup(state, str(settings)) == (None, [])
    assert read(settings) == {"model": "x"}


@pytest.mark.parametrize("content", [b"{not json", b"[1, 2]", b"\xff\xfe"])
def test_a_settings_file_that_is_not_a_json_object_is_refused_and_left_alone(state, settings, content):
    settings.parent.mkdir(parents=True)
    settings.write_bytes(content)
    with pytest.raises(ins.Refused):
        ins.install(state, str(settings), sys.executable)
    assert settings.read_bytes() == content
    assert not os.path.exists(state.backups)


def test_a_bom_is_accepted(state, settings):
    settings.parent.mkdir(parents=True)
    settings.write_bytes(b"\xef\xbb\xbf" + json.dumps({"model": "x"}).encode())
    ins.install(state, str(settings), sys.executable)
    assert settings.read_bytes().startswith(b"\xef\xbb\xbf")                 # kept, as the file had it
    assert json.loads(settings.read_text(encoding="utf-8-sig"))["model"] == "x"


def test_a_linked_settings_file_or_folder_is_refused(state, tmp_path):
    if not symlinks_work(tmp_path):
        pytest.skip("symlinks are not available here")
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    (dotfiles / "settings.json").write_text("{}", encoding="utf-8")
    linked_folder = tmp_path / "linked-config"
    os.symlink(dotfiles, linked_folder, target_is_directory=True)
    with pytest.raises(ins.Refused):
        ins.install(state, str(linked_folder / "settings.json"), sys.executable)
    real = tmp_path / "real-config"
    real.mkdir()
    os.symlink(dotfiles / "settings.json", real / "settings.json")
    with pytest.raises(ins.Refused):
        ins.install(state, str(real / "settings.json"), sys.executable)
    assert (dotfiles / "settings.json").read_text(encoding="utf-8") == "{}"


def test_a_relative_missing_or_non_exe_python_is_refused(state, settings, tmp_path):
    bad = ["python", str(tmp_path / "no-python.exe")]
    if os.name == "nt":
        script = tmp_path / "python.cmd"
        script.write_text("", encoding="utf-8")
        bad.append(str(script))
    for python in bad:
        with pytest.raises(ins.Refused):
            ins.install(state, str(settings), python)
    assert not settings.exists()


def test_settings_path_choices(tmp_path, monkeypatch):
    project = tmp_path / "proj"
    assert ins.settings_path(project=str(project)) == str(project / ".claude" / "settings.local.json")
    assert ins.settings_path(claude_config=str(tmp_path / "cfg")) == str(tmp_path / "cfg" / "settings.json")
    assert ins.settings_path(environ={"CLAUDE_CONFIG_DIR": str(tmp_path / "env")}) == str(
        tmp_path / "env" / "settings.json")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    assert ins.settings_path(environ={}) == str(tmp_path / "home" / ".claude" / "settings.json")


def test_the_hook_interpreter_is_a_real_file():
    python = ins.hook_python()
    assert os.path.isabs(python) and os.path.isfile(python)


def test_the_installed_hook_runs_and_writes_one_spool_line(state, settings):
    ins.install(state, str(settings), sys.executable)
    hook = read(settings)["hooks"]["PostToolUse"][0]["hooks"][0]
    body = json.dumps({"session_id": "s-1", "hook_event_name": "PostToolUse", "tool_name": "Write",
                       "tool_input": {"file_path": "/w/a.py", "content": "x"}, "tool_use_id": "toolu_1"}).encode()
    proc = subprocess.run([hook["command"]] + hook["args"], input=body, capture_output=True, timeout=60)
    assert proc.returncode == 0 and proc.stdout == b"" and proc.stderr == b""
    [(name, line)] = spool_lines(state.spool)
    assert name == "s-1.jsonl" and line["tool_use_id"] == "toolu_1" and line["file_path"] == "/w/a.py"


# --------------------------------------------------------------------------------------- #
# The commands
# --------------------------------------------------------------------------------------- #
def test_orch_init_asks_and_without_a_terminal_changes_nothing(settings, capsys):
    assert cli.main(["init"]) == 1
    out = capsys.readouterr().out
    assert "--yes" in out and "never prompts" in out and str(settings) in out
    assert not settings.exists()


def test_orch_init_refuses_a_file_where_the_state_folder_goes(settings, state_root, capsys):
    state_root.parent.mkdir(parents=True, exist_ok=True)
    state_root.write_text("not a folder\n", encoding="utf-8")
    for argv in (["init", "--yes"], ["init", "--yes", "--agent", "codex"], ["init", "--yes", "--agent", "antigravity"]):
        assert cli.main(argv) == 2, argv
        err = capsys.readouterr().err
        assert f"the state folder {state_root} is a file, not a folder" in err and "ORCH_HOME" in err, err
    assert not settings.exists() and state_root.read_text(encoding="utf-8") == "not a folder\n"


def test_orch_init_keeps_the_mod_it_has_when_a_new_copy_cannot_be_made(settings, state, monkeypatch, capsys):
    assert cli.main(["init", "--yes"]) == 0
    register = os.path.join(state.mod, "hooks", "register.js")
    with open(register, "ab") as fh:
        fh.write(b"// an earlier version's copy\n")                   # so this init makes a new one
    before = open(register, "rb").read()

    def cannot(src, dst, *args, **kwargs):
        raise PermissionError(13, "Access is denied", dst)
    monkeypatch.setattr(ins.shutil, "copytree", cannot)
    capsys.readouterr()
    assert cli.main(["init", "--yes"]) == 2
    assert "the state folder" in capsys.readouterr().err
    assert open(register, "rb").read() == before                     # the copy it had is still there
    assert sorted(os.listdir(state.root)) == sorted(n for n in os.listdir(state.root) if ".orch-" not in n)


def test_orch_init_leaves_no_half_made_mod_when_the_copy_it_has_cannot_be_moved(settings, state, monkeypatch,
                                                                                capsys):
    assert cli.main(["init", "--yes"]) == 0
    register = os.path.join(state.mod, "hooks", "register.js")
    with open(register, "ab") as fh:
        fh.write(b"// an earlier version's copy\n")                   # so this init makes a new one
    before = open(register, "rb").read()
    real = os.replace

    def in_use(src, dst, *args, **kwargs):
        if os.fspath(src) == state.mod:                               # a folder in use, as Windows keeps it
            raise PermissionError(13, "The process cannot access the file", src)
        return real(src, dst, *args, **kwargs)
    monkeypatch.setattr(os, "replace", in_use)
    capsys.readouterr()
    assert cli.main(["init", "--yes"]) == 2
    assert "the copy it had is kept" in capsys.readouterr().err
    assert open(register, "rb").read() == before
    assert [n for n in os.listdir(state.root) if ".orch-" in n] == []


def test_orch_init_refuses_a_state_folder_it_cannot_write(settings, state, capsys):
    import stat
    assert cli.main(["init", "--yes", "--no-mod"]) == 0
    os.chmod(state.root, stat.S_IREAD | stat.S_IEXEC)
    os.chmod(state.hooks, stat.S_IREAD | stat.S_IEXEC)
    try:
        if os.access(state.root, os.W_OK):
            pytest.skip("this user writes in read-only folders")
        capsys.readouterr()
        assert cli.main(["init", "--yes"]) == 2
        assert f"the state folder {state.root} cannot be written" in capsys.readouterr().err
    finally:
        os.chmod(state.hooks, stat.S_IRWXU)
        os.chmod(state.root, stat.S_IRWXU)


def test_orch_init_yes_installs_and_reports(settings, state, capsys):
    assert cli.main(["init", "--yes"]) == 0
    assert sorted(read(settings)["hooks"]) == sorted(ins.EVENTS)
    assert "Installed in" in capsys.readouterr().out
    assert cli.main(["init", "--yes"]) == 0
    assert "Already installed" in capsys.readouterr().out


def test_orch_init_again_lists_only_what_it_changes_and_says_what_it_changed(settings, state, capsys):
    assert cli.main(["init", "--yes", "--no-git-hooks"]) == 0
    capsys.readouterr()
    with open(state.hook_script, "ab") as fh:
        fh.write(b"# another version's\n")                     # as after an upgrade
    assert cli.main(["init", "--yes", "--no-git-hooks"]) == 0
    out = capsys.readouterr().out
    plan = out.split("They run in", 1)[0]
    assert f"replace the hook script at {state.hook_script}, another version's, with this one's" in plan
    for unmade in ("add hooks for", "load Orchestraty's Claude Code mod", "is copied to"):
        assert unmade not in plan, (unmade, plan)
    assert "nothing changed" not in out and f"Replaced the hook script in {state.hook_script}" in out
    assert open(state.hook_script, "rb").read() == open(ins.HOOK_SOURCE, "rb").read()
    before = settings.read_bytes()
    assert cli.main(["init", "--yes", "--no-git-hooks"]) == 0
    out = capsys.readouterr().out
    assert "orch init will:" not in out and f"Already installed in {settings}; nothing changed." in out
    assert settings.read_bytes() == before
    assert cli.main(["init", "--yes", "--no-git-hooks", "--no-mod"]) == 0          # a real change: the mod goes
    out = capsys.readouterr().out
    assert f"take Orchestraty's Claude Code mod out of {settings}" in out and "is copied to" in out
    assert not ins.mod_in(read(settings), state.mod)


def test_orch_init_with_nothing_to_change_still_records_the_settings_file_it_used(settings, state, tmp_path,
                                                                                  monkeypatch, capsys):
    from orchestraty import config
    assert cli.main(["init", "--yes", "--no-git-hooks"]) == 0
    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.chdir(project)
    assert cli.main(["init", "--yes", "--no-git-hooks", "--project"]) == 0
    local = project / ".claude" / "settings.local.json"
    assert config.load(state)["settings"] == str(local)
    capsys.readouterr()
    assert cli.main(["init", "--yes", "--no-git-hooks"]) == 0                   # the user's file: as it was
    assert f"Already installed in {settings}; nothing changed." in capsys.readouterr().out
    assert config.load(state)["settings"] == str(settings)
    project_before = local.read_bytes()
    assert cli.main(["config", "wake", "on"]) == 0                            # it goes where the last init put hooks
    assert len(read(settings)["hooks"]["Stop"]) == 2 and local.read_bytes() == project_before


def test_orch_init_again_for_another_agent_says_what_it_changed(state, capsys):
    assert cli.main(["init", "--yes", "--agent", "codex", "--no-git-hooks"]) == 0
    capsys.readouterr()
    with open(state.hook_script, "ab") as fh:
        fh.write(b"# another version's\n")
    assert cli.main(["init", "--yes", "--agent", "codex", "--no-git-hooks"]) == 0
    out = capsys.readouterr().out
    assert "add hooks for" not in out and "is copied to" not in out
    assert "nothing changed" not in out and f"Replaced the hook script in {state.hook_script}" in out
    assert cli.main(["init", "--yes", "--agent", "codex", "--no-git-hooks"]) == 0
    assert "nothing changed" in capsys.readouterr().out


@pytest.mark.parametrize("bom, newline, indent", [(b"\xef\xbb\xbf", b"\r\n", b"    "), (b"", b"\r\n", b"\t"),
                                                  (b"\xef\xbb\xbf", b"\n", b"   ")])
def test_init_and_restore_keep_the_files_line_ends_indentation_and_bom(settings, state, bom, newline, indent):
    """orch init and orch restore write the user's file as it was written: its byte order mark,
    its line ends and the indentation it uses; restored, it is what it was, byte for byte."""
    nl, ind = newline.decode(), indent.decode()
    before = bom + (f'{{{nl}{ind}"model": "x",{nl}{ind}"env": {{{nl}{ind}{ind}"A": "1"{nl}{ind}}}{nl}}}{nl}'
                    .encode("utf-8"))
    settings.parent.mkdir(parents=True)
    settings.write_bytes(before)
    assert cli.main(["init", "--yes", "--no-git-hooks"]) == 0
    written = settings.read_bytes()
    assert written.startswith(bom + b"{" + newline + indent + b'"') and b"hooks" in written
    body = written[len(bom):]
    if newline == b"\r\n":
        assert body.count(b"\n") == body.count(b"\r\n")                       # no bare LF
    else:
        assert b"\r" not in body
    lines = body.decode("utf-8").splitlines()
    assert all(len(line) - len(line.lstrip(" \t")) == 0 or line.startswith(ind) for line in lines)
    assert all(line[:len(line) - len(line.lstrip(" \t"))].replace(ind, "") == "" for line in lines), lines[:5]
    assert cli.main(["restore", "--yes"]) == 0
    assert settings.read_bytes() == before


def test_a_codex_file_keeps_its_line_ends_and_indentation_too(state, capsys):
    from pathlib import Path as P
    hooks_json = P(os.environ["CODEX_HOME"]) / "hooks.json"
    hooks_json.parent.mkdir(parents=True)
    before = b'{\r\n    "hooks": {\r\n        "Stop": [\r\n            {"hooks": [{"type": "command", "command": "x"}]}\r\n        ]\r\n    }\r\n}\r\n'
    hooks_json.write_bytes(before)
    assert cli.main(["init", "--yes", "--agent", "codex", "--no-git-hooks"]) == 0
    written = hooks_json.read_bytes()
    assert written.count(b"\n") == written.count(b"\r\n") and written.startswith(b'{\r\n    "hooks": {\r\n        "')
    assert cli.main(["restore", "--yes", "--agent", "codex"]) == 0
    assert json.loads(hooks_json.read_bytes()) == json.loads(before)
    assert hooks_json.read_bytes().count(b"\n") == hooks_json.read_bytes().count(b"\r\n")


def test_orch_init_says_which_sessions_the_hooks_run_in(tmp_path, capsys):
    assert cli.main(["init", "--yes", "--claude-config", str(tmp_path / "profile")]) == 0
    out = capsys.readouterr().out
    assert f"session that uses the config folder {tmp_path / 'profile'}" in out
    assert "every Claude Code session of this user" not in out
    assert cli.main(["init", "--yes"]) == 0
    assert "every Claude Code session of this user" in capsys.readouterr().out


def test_orch_init_answers_from_a_terminal(settings, monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    assert cli.main(["init"]) == 0 and settings.exists()


def test_orch_init_print_changes_nothing(settings, state, capsys):
    assert cli.main(["init", "--print"]) == 0
    block = json.loads(capsys.readouterr().out)["hooks"]
    assert sorted(block) == sorted(ins.EVENTS)
    assert block["Stop"][0]["hooks"][0]["args"][2] == state.hook_script
    assert not settings.exists() and not os.path.exists(state.root)


def test_orch_init_project_writes_the_local_settings_of_this_folder(tmp_path, monkeypatch):
    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.chdir(project)
    assert cli.main(["init", "--project", "--yes"]) == 0
    assert (project / ".claude" / "settings.local.json").is_file()


def test_orch_init_refuses_bad_settings_with_exit_2(settings, capsys):
    settings.parent.mkdir(parents=True)
    settings.write_text("{oops", encoding="utf-8")
    assert cli.main(["init", "--yes"]) == 2
    assert "could not be read as JSON" in capsys.readouterr().err
    assert settings.read_text(encoding="utf-8") == "{oops"


def test_orch_restore_and_restore_from_backup(settings, capsys):
    write(settings, {"model": "x"})
    cli.main(["init", "--yes"])
    assert cli.main(["restore", "--yes"]) == 0
    assert read(settings) == {"model": "x"}
    assert "Removed" in capsys.readouterr().out
    assert cli.main(["restore", "--yes"]) == 0
    assert "nothing changed" in capsys.readouterr().out
    cli.main(["init", "--yes"])
    assert cli.main(["restore", "--from-backup", "--yes"]) == 0
    assert read(settings) == {"model": "x"}


def test_orch_restore_from_backup_without_a_backup(settings, capsys):
    write(settings, {"model": "x"})
    assert cli.main(["restore", "--from-backup", "--yes"]) == 1
    assert "No backup" in capsys.readouterr().out


def test_a_file_that_cannot_be_written_is_refused_and_no_copy_is_left(state, settings, monkeypatch):
    write(settings, {"model": "x"})
    before = settings.read_bytes()
    refuse_writes(monkeypatch, settings)
    with pytest.raises(ins.Refused, match="cannot write .*PermissionError.*read-only, or open in another program"):
        ins.install(state, str(settings), sys.executable)
    assert settings.read_bytes() == before
    assert sorted(os.listdir(settings.parent)) == ["settings.json"]          # no settings.json.orch-tmp


@pytest.mark.parametrize("command", [["init", "--yes"], ["restore", "--yes"], ["restore", "--from-backup", "--yes"]])
def test_orch_init_and_restore_say_when_the_settings_file_cannot_be_written(settings, monkeypatch, capsys, command):
    write(settings, {"model": "x"})
    if command[0] == "restore":
        assert cli.main(["init", "--yes"]) == 0
    before = settings.read_bytes()
    refuse_writes(monkeypatch, settings)
    capsys.readouterr()
    assert cli.main(command) == 2
    err = capsys.readouterr().err
    assert err.startswith(f"orch {command[0]}: cannot write {settings} (PermissionError)") and "Traceback" not in err
    assert settings.read_bytes() == before and sorted(os.listdir(settings.parent)) == ["settings.json"]


@pytest.mark.skipif(os.name != "nt", reason="elsewhere a read-only file can be replaced: renaming needs the folder")
def test_a_read_only_settings_file_on_windows(settings, capsys):
    import stat
    write(settings, {"model": "x"})
    os.chmod(settings, stat.S_IREAD)
    try:
        assert cli.main(["init", "--yes"]) == 2
        assert f"cannot write {settings}" in capsys.readouterr().err
        assert read(settings) == {"model": "x"} and sorted(os.listdir(settings.parent)) == ["settings.json"]
    finally:
        os.chmod(settings, stat.S_IREAD | stat.S_IWRITE)


def test_orch_init_project_offers_to_keep_the_local_settings_out_of_git(repo, git, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    assert cli.main(["init", "--project", "--yes", "--no-git-hooks"]) == 0
    assert "never committed or shared" in capsys.readouterr().out
    exclude = repo / ".git" / "info" / "exclude"
    assert exclude.read_text(encoding="utf-8").splitlines().count("/.claude/settings.local.json") == 1
    assert git(repo, "status", "--porcelain") == ""                          # out of git
    assert cli.main(["init", "--project", "--yes", "--no-git-hooks"]) == 0
    assert exclude.read_text(encoding="utf-8").splitlines().count("/.claude/settings.local.json") == 1


def test_an_exclude_that_cannot_be_written_is_said_and_init_goes_on(repo, git, monkeypatch, capsys):
    import stat
    monkeypatch.chdir(repo)
    exclude = repo / ".git" / "info" / "exclude"
    before = exclude.read_bytes()
    os.chmod(exclude, stat.S_IREAD)
    try:
        if os.access(exclude, os.W_OK):
            pytest.skip("this user can write a read-only file")
        assert cli.main(["init", "--project", "--yes", "--no-git-hooks"]) == 0
        out = capsys.readouterr().out
        assert f"Not added: {exclude} cannot be written (PermissionError)" in out
        assert "Watching repo" in out                                       # init went on
        assert exclude.read_bytes() == before
    finally:
        os.chmod(exclude, stat.S_IREAD | stat.S_IWRITE)


def test_orch_init_takes_out_the_hooks_and_mod_of_another_state_folder(tmp_path, settings, state, monkeypatch, capsys):
    old = tmp_path / "OneDrive" / "state"
    monkeypatch.setenv("ORCH_HOME", str(old))                                # before doctor's fix for a synced folder
    write(settings, {"model": "x"})
    assert cli.main(["init", "--yes"]) == 0
    monkeypatch.setenv("ORCH_HOME", state.root)
    capsys.readouterr()
    assert cli.main(["init", "--yes"]) == 0
    assert f"the hooks and the mod of the state folder {old}" in capsys.readouterr().out
    data = read(settings)
    scripts = {h["args"][2] for entries in data["hooks"].values() for e in entries for h in e["hooks"]}
    assert scripts == {state.hook_script}
    assert data["env"][ins.PLUGIN_DIRS] == state.mod
    assert old.is_dir()                                                      # that folder itself stays


def test_restore_from_backup_leaves_out_the_hooks_and_mod_of_another_state_folder(tmp_path, settings, state,
                                                                                 monkeypatch, capsys):
    old = tmp_path / "OneDrive" / "state"
    monkeypatch.setenv("ORCH_HOME", str(old))
    write(settings, {"model": "x"})
    assert cli.main(["init", "--yes", "--no-git-hooks"]) == 0
    monkeypatch.setenv("ORCH_HOME", state.root)
    assert cli.main(["init", "--yes", "--no-git-hooks"]) == 0         # the copy it took holds old's hooks and mod
    shutil.rmtree(old)                                                  # README: that folder can then be deleted
    capsys.readouterr()
    assert cli.main(["restore", "--from-backup", "--yes"]) == 0
    assert f"without the hooks and the mod of the state folder {old}" in capsys.readouterr().out
    assert read(settings) == {"model": "x"}                            # no hook left that runs a script that is gone


def test_only_the_shape_orch_init_writes_counts_as_another_state_folders(state):
    other = os.path.join(os.path.dirname(state.root), "elsewhere", "hooks", "hook.py")

    def settings(args):
        return {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": sys.executable, "args": args}]}]}}
    assert ins.other_states(settings(["-S", "-I", other, "claude", "Stop"]), state.hook_script) == [
        os.path.dirname(os.path.dirname(other))]
    assert ins.other_states(settings(["-S", "-I", state.hook_script, "claude", "Stop"]), state.hook_script) == []
    for args in (["-S", "-I", other, "codex", "Stop"], ["-S", other, "claude", "Stop"], ["-S", "-I", "hook.py", "claude"],
                 ["-S", "-I", other.replace("hook.py", "mine.py"), "claude", "Stop"]):
        assert ins.other_states(settings(args), state.hook_script) == [], args


def test_a_program_that_does_not_run_as_python_3_10_is_refused(state, settings, tmp_path):
    git = shutil.which("git")                  # a real program, absolute, an .exe on Windows: not a Python
    if git is None:
        pytest.skip("git not available on PATH")
    bad = [os.path.abspath(git)]
    if os.name != "nt":
        old = tmp_path / "python3.9"
        old.write_text("#!/bin/sh\nprintf 3.9\n", encoding="utf-8")
        os.chmod(old, 0o755)
        bad.append(str(old))
    for python in bad:
        with pytest.raises(ins.Refused, match="Python 3.10 or later"):
            ins.install(state, str(settings), python)
        with pytest.raises(ins.Refused, match="Python 3.10 or later"):
            ins.install_for_plugin(state, str(settings), python)
    assert not settings.exists()
    assert ins.python_version(sys.executable) == tuple(sys.version_info[:2])


def test_orch_init_refuses_an_empty_or_wrong_python_with_exit_2(settings, capsys):
    git = shutil.which("git")
    for python in ([""] + ([os.path.abspath(git)] if git else [])):
        for agent in ("claude", "codex"):
            assert cli.main(["init", "--agent", agent, "--yes", "--no-git-hooks", "--python", python]) == 2
            assert "orch init:" in capsys.readouterr().err
    assert not settings.exists() and not (Path(os.environ["CODEX_HOME"]) / "hooks.json").exists()


def test_orch_init_and_doctor_with_a_state_folder_named_in_japanese(settings, tmp_path, monkeypatch):
    from helpers import run_piped
    monkeypatch.setenv("ORCH_HOME", str(tmp_path / "state 日本"))
    code, out, err = run_piped(monkeypatch, ["init", "--yes", "--no-git-hooks"])
    assert code == 0 and b"Traceback" not in err
    assert "日本" in out.decode("utf-8") and sorted(read(settings)["hooks"]) == sorted(ins.EVENTS)
    code, out, err = run_piped(monkeypatch, ["doctor", "--no-index"])
    assert code in (0, 1) and b"Traceback" not in err and "日本" in out.decode("utf-8")


@pytest.mark.parametrize("hooks", [["x"], "x", {"Stop": "x"}, {"Stop": {"hooks": []}}])
def test_hooks_that_are_not_an_object_of_lists_are_refused_before_anything_is_written(tmp_path, hooks):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
    with pytest.raises(ins.Refused, match="fix it first"):
        ins.load_settings(str(settings))
    assert json.loads(settings.read_text(encoding="utf-8")) == {"hooks": hooks}
