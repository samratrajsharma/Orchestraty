"""A filter program that a repository's own config names (.gitattributes picks it) is not started by
Orchestraty looking at the working copy, nor are its hooks. The user's own filters are."""
import itertools
import os
import subprocess

import pytest

from orchestraty import gitio, handoff, together
from orchestraty.livemap import changes
from orchestraty.team import checks

TEXT = "def charge(amount):\n    return amount\n"
times = itertools.count(1_700_000_000)          # git reads a file again once its time is another one


@pytest.fixture
def marker(tmp_path):
    return tmp_path / "ran.txt"


@pytest.fixture
def program(marker):
    """A filter's command that says it ran, then gives the file back as it is."""
    return f"echo ran >> '{marker.as_posix()}'; cat"


@pytest.fixture
def filtered(repo, git):
    """The repository with two .py files, the filter named `own` for both."""
    for name in ("same.py", "edited.py"):
        (repo / name).write_text(TEXT, encoding="utf-8", newline="\n")
    (repo / ".gitattributes").write_text("same.py filter=own\nedited.py filter=own\n", encoding="utf-8", newline="\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "filtered files")
    return repo


def touch(worktree):
    os.utime(worktree / "same.py", (next(times),) * 2)


def look(worktree, filters=None):
    """What changed after one file was edited and the other only written again, as it was."""
    touch(worktree)
    (worktree / "edited.py").write_text(TEXT + "# edited\n", encoding="utf-8", newline="\n")
    return changes.changed_files(str(worktree), "HEAD", filters)


def plain_git_runs_it(top, marker, worktree=None):
    """The control: git's own diff starts the program, looking at `top` after a change in `worktree`."""
    look(worktree or top)
    touch(worktree or top)
    subprocess.run(["git", "diff", "HEAD"], cwd=top, capture_output=True)
    ran = marker.exists()
    marker.unlink(missing_ok=True)
    touch(worktree or top)
    return ran


def test_no_hook_runs_when_git_notes_the_times_of_unchanged_files(repo, git, marker):
    (repo / "same.py").write_text(TEXT, encoding="utf-8", newline="\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "a file")
    hook = add_hook(repo, marker)
    touch(repo)
    subprocess.run(["git", "diff", "HEAD"], cwd=repo, capture_output=True, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    assert marker.exists(), hook                                             # the control
    marker.unlink()
    touch(repo)
    assert changes.changed_files(str(repo), "HEAD") == {} and not marker.exists()


def add_hook(repo, marker):
    hook = repo / ".git" / "hooks" / "post-index-change"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\necho hook >> '{marker.as_posix()}'\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    return hook


@pytest.mark.parametrize("where", ["config", "included", "worktree"])
def test_a_filter_of_the_repositorys_own_config_does_not_run(filtered, git, tmp_path, marker, program, where):
    top = filtered
    if where == "worktree":                                          # one linked worktree's own config file
        top = tmp_path / "linked"
        git(filtered, "worktree", "add", "-q", "-b", "linked", str(top))
        git(filtered, "config", "extensions.worktreeConfig", "true")
        git(top, "config", "--worktree", "filter.own.clean", program)
    elif where == "included":
        git(filtered, "config", "--file", str(filtered / ".git" / "more"), "filter.own.clean", program)
        git(filtered, "config", "include.path", "more")
    else:
        git(filtered, "config", "filter.own.clean", program)
    git(filtered, "config", "filter.own.required", "true")
    assert plain_git_runs_it(top, marker)
    assert look(top) == {"edited.py": "M"} and not marker.exists()


def test_a_filter_added_later_does_not_run_either(filtered, git, marker, program, monkeypatch):
    filters, asked = gitio.Filters(), []
    configured = gitio._configured
    monkeypatch.setattr(gitio, "_configured", lambda *a, **kw: asked.append(a) or configured(*a, **kw))
    assert look(filtered, filters) == {"edited.py": "M"} and asked == []     # the config says nothing of a filter
    git(filtered, "config", "filter.own.process", program)
    for _ in range(3):
        assert look(filtered, filters) == {"edited.py": "M"} and not marker.exists()
    assert len(asked) == 1                                                   # git is asked once for what the config says
    git(filtered, "config", "--unset", "filter.own.process")
    assert filters.off(str(filtered)) == []


def test_a_handoff_and_the_team_check_start_no_filter(filtered, git, marker, program):
    git(filtered, "config", "filter.own.clean", program)
    look(filtered)
    assert handoff._git(str(filtered))[1] == ["edited.py"]
    policy = filtered / ".orchestraty" / "policy.yml"
    policy.parent.mkdir()
    policy.write_text("version: 1\n", encoding="utf-8", newline="\n")
    (filtered / ".git" / "info").mkdir(exist_ok=True)
    (filtered / ".git" / "info" / "attributes").write_text("*.yml filter=own\n", encoding="utf-8", newline="\n")
    git(filtered, "hash-object", str(policy))
    assert marker.exists()                                                   # the control: git's own starts it
    marker.unlink()
    assert len(checks._working_blob(str(filtered / ".git"), str(filtered))) == 40 and not marker.exists()


@pytest.fixture
def nested(filtered, git, program):
    """The repository `filtered`, as a submodule of another one, its filter in its own config."""
    outer = filtered.parent / "outer"
    outer.mkdir()
    git(outer, "init", "-q", "-b", "main")
    (outer / "a.py").write_text(TEXT, encoding="utf-8", newline="\n")
    filtered.rename(outer / "lib")
    git(outer, "-c", "advice.addEmbeddedRepo=false", "add", "-A")
    git(outer, "commit", "-q", "-m", "the library, as a submodule")
    git(outer / "lib", "config", "filter.own.clean", program)
    return outer


def test_a_submodules_own_filter_does_not_run(nested, git, tmp_path, marker):
    lib, common = nested / "lib", str(nested / ".git")
    assert plain_git_runs_it(nested, marker, lib)
    assert changes.changed_files(str(nested), "HEAD") == {}                  # what it holds is its own repository's
    assert handoff._git(str(nested))[1] == ["lib"]                           # but not committed, whose hand over it is
    tree = snapshot(nested, git, tmp_path / "one")
    assert git(nested, "rev-parse", "HEAD^{tree}").strip() == tree and not marker.exists()

    git(lib, "config", "filter.own.clean", "")
    git(lib, "commit", "-q", "-a", "-m", "another commit of the library")
    git(lib, "config", "filter.own.clean", "false")
    (nested / "a.py").write_text(TEXT + "# more\n", encoding="utf-8", newline="\n")
    assert changes.changed_files(str(nested), "HEAD") == {"a.py": "M", "lib": "M"}
    tree = snapshot(nested, git, tmp_path / "two")
    git(nested, "commit", "-q", "-a", "-m", "both")
    assert git(nested, "rev-parse", "HEAD^{tree}").strip() == tree
    env = together._env(str(tmp_path / "two"), common)
    assert together._git(["cat-file", "-e", tree], str(nested), env)[0] == 0


def test_a_submodules_folder_that_is_gone_is_gone_from_the_snapshot(nested, git, tmp_path):
    gitio.remove_tree(str(nested / "lib"))
    assert changes.changed_files(str(nested), "HEAD") == {"lib": "D"}
    tree = snapshot(nested, git, tmp_path / "one")
    git(nested, "commit", "-q", "-a", "-m", "without it")
    assert git(nested, "rev-parse", "HEAD^{tree}").strip() == tree


def snapshot(worktree, git, scratch):
    """The tree of the together check's snapshot of a working copy."""
    for part in ("info", "pack"):
        (scratch / "objects" / part).mkdir(parents=True)
    base = git(worktree, "rev-parse", "HEAD").strip()
    return together.snapshot(str(worktree), base, str(worktree / ".git"), str(scratch))[1]


def test_the_together_check_starts_neither_filters_nor_hooks(filtered, git, tmp_path, marker, program):
    git(filtered, "config", "filter.own.clean", program)
    git(filtered, "config", "filter.own.smudge", program)
    add_hook(filtered, marker)
    assert plain_git_runs_it(filtered, marker)
    tree = snapshot(filtered, git, tmp_path / "scratch")
    together.unpack(tree, str(filtered), str(filtered / ".git"), str(tmp_path / "scratch"), str(tmp_path / "out"))
    assert (tmp_path / "out" / "edited.py").read_text(encoding="utf-8").endswith("# edited\n")
    assert not marker.exists()


def test_the_users_own_filter_still_decides_what_changed(filtered, git, marker, program):
    """The same filter in the user's config: it runs, as it does for every git command of theirs."""
    git(filtered, "config", "--global", "filter.own.clean", "sed -e '/# noise/d'")
    (filtered / "same.py").write_text(TEXT + "# noise\n", encoding="utf-8", newline="\n")
    assert changes.changed_files(str(filtered), "HEAD") == {}
    git(filtered, "config", "filter.own.clean", program)             # the repository's own takes its place: neither runs
    assert changes.changed_files(str(filtered), "HEAD") == {"same.py": "M"} and not marker.exists()


@pytest.mark.parametrize("setting", ["clean", "process"])
def test_a_filter_of_the_user_that_fails_does_not_stop_the_comparison(filtered, git, setting, monkeypatch):
    """Git LFS as its installer sets it up (required), then taken off the computer."""
    git(filtered, "config", "--global", f"filter.own.{setting}", "no-such-program-here")
    git(filtered, "config", "--global", "filter.own.required", "true")
    started, filters = [], gitio.Filters()
    run = gitio.run
    monkeypatch.setattr(gitio, "run", lambda args, *a, **kw: started.append(args[0]) or run(args, *a, **kw))
    assert look(filtered, filters) == {"edited.py": "M"}
    assert started == ["diff", "config", "diff", "ls-files"]
    started.clear()
    assert look(filtered, filters) == {"edited.py": "M"}
    assert started == ["config", "diff", "ls-files"]                         # not tried again at once


def test_git_lfs_set_up_in_the_repository_stays_on(repo, git):
    for setting, command in (("clean", "git-lfs clean -- %f"), ("smudge", "git-lfs smudge --skip -- %f"),
                             ("process", "git-lfs filter-process")):
        git(repo, "config", f"filter.lfs.{setting}", command)
    assert gitio.Filters().off(str(repo)) == []
    git(repo, "config", "filter.lfs.clean", "git-lfs clean -- %f; touch x")
    assert "filter.lfs.process=" in gitio.Filters().off(str(repo))


def test_a_filter_whose_name_git_would_misread_is_refused(repo, git):
    git(repo, "config", "filter.a=b.clean", "cat")
    with pytest.raises(gitio.GitError, match="cannot be switched off"):
        changes.changed_files(str(repo), "HEAD")
