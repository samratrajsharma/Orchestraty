"""Cloud agents' branches: the settings, the shadow repository's fetch (never a credential
prompt; a failure is kept, and the wait doubles), and orch remote."""
import errno
import http.server
import json
import os
import stat
import subprocess
import threading
import time

import pytest

from orchestraty import cli, config, remote
from orchestraty.paths import State


@pytest.fixture
def state(state_root):
    return State(str(state_root))


@pytest.fixture
def origin(repo, git, tmp_path):
    """The user's repository gets a remote, origin: a local bare repository."""
    path = tmp_path / "origin.git"
    git(tmp_path, "clone", "-q", "--bare", str(repo), str(path))
    git(repo, "remote", "add", "origin", str(path))
    return path


@pytest.fixture
def agent(origin, git, tmp_path):
    """A cloud agent's own clone of origin: push(branch, {file: text}) pushes a branch from main."""
    clone = tmp_path / "agent-clone"
    git(tmp_path, "clone", "-q", str(origin), str(clone))

    def push(branch, files, start="origin/main"):
        git(clone, "fetch", "-q", "origin")
        git(clone, "checkout", "-q", "-B", branch, start)
        for name, text in files.items():
            (clone / name).write_text(text, encoding="utf-8")
            git(clone, "add", name)
        git(clone, "commit", "-q", "-m", f"work on {branch}")
        git(clone, "push", "-q", "--force", "origin", f"HEAD:refs/heads/{branch}")
        return git(clone, "rev-parse", "HEAD")
    return push


def turn_on(state, repo, **changes):
    config.watch(state, str(repo / ".git"))
    return remote.save_settings(state, str(repo / ".git"), on=True, **changes)


def fetch(state, repo):
    chosen = remote.settings(config.load(state), str(repo / ".git"))
    return remote.fetch_now(state, str(repo / ".git"), chosen, 300)


class _AsksForCredentials(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="x"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def test_no_credential_prompt_and_an_unreachable_remote_is_a_recorded_failure(state, repo, origin, git):
    env = remote.fetch_env({"PATH": "/bin", "GIT_DIR": "/x"})
    assert (env["GIT_TERMINAL_PROMPT"], env["GIT_ASKPASS"], env["SSH_ASKPASS"], env["GCM_INTERACTIVE"]) == ("0", "", "",
                                                                                                         "never")
    assert "BatchMode=yes" in env["GIT_SSH_COMMAND"] and "GIT_DIR" not in env
    assert "GIT_SSH_COMMAND" not in remote.fetch_env({"PATH": "/bin"}, ssh_configured=True)
    server = http.server.HTTPServer(("127.0.0.1", 0), _AsksForCredentials)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        git(repo, "remote", "set-url", "origin", f"http://127.0.0.1:{server.server_port}/repo.git")
        turn_on(state, repo)
        started = time.monotonic()
        first = fetch(state, repo)                                       # asks for a password: git must not wait
        assert time.monotonic() - started < 60
    finally:
        server.shutdown()
        server.server_close()
    assert first["ok"] is False and first["failures"] == 1 and first["error"]
    assert first["next"] - first["at"] == 600                            # the wait doubles after a failure
    git(repo, "remote", "set-url", "origin", str(origin.parent / "no-such-remote.git"))
    second = fetch(state, repo)
    assert (second["ok"], second["failures"], second["next"] - second["at"]) == (False, 2, 1200)
    shadow = remote.Shadow(state, str(repo / ".git"))
    assert not shadow.due(time.time())                                   # no retry before then
    git(repo, "remote", "set-url", "origin", f"http://user:secret-token@127.0.0.1:{server.server_port}/repo.git")
    assert "secret-token" not in json.dumps(fetch(state, repo))


def test_a_shadow_whose_files_git_left_read_only_is_made_afresh(state, repo, origin, agent, monkeypatch):
    agent("claude/a", {"a.py": "x = 1\n"})
    turn_on(state, repo)
    assert fetch(state, repo)["ok"]
    shadow = remote.Shadow(state, str(repo / ".git"))
    files = [os.path.join(top, name) for top, _, names in os.walk(shadow.path) for name in names]
    assert any(not os.stat(f).st_mode & stat.S_IWRITE for f in files)            # git's objects
    real_unlink = os.unlink

    def unlink_as_windows_does(path, *, dir_fd=None):                            # a read-only file stays
        if not os.stat(path, dir_fd=dir_fd, follow_symlinks=False).st_mode & stat.S_IWRITE:
            raise PermissionError(errno.EACCES, "Access is denied", path)
        real_unlink(path, dir_fd=dir_fd)
    monkeypatch.setattr(os, "unlink", unlink_as_windows_does)
    leftover = os.path.join(shadow.path, "leftover")
    open(leftover, "w").close()
    shadow.mark_broken()
    again = fetch(state, repo)
    assert again["ok"] and again["branches"] == 1, again["error"]
    assert not shadow.broken() and not os.path.exists(leftover)


def test_orch_remote_on_off_patterns_and_fetch(state, repo, origin, agent, capsys):
    assert cli.main(["remote", "on", "--repo", str(repo), "--yes"]) == 2              # not watched yet
    assert "not watched" in capsys.readouterr().err
    config.watch(state, str(repo / ".git"))
    assert cli.main(["remote", "on", "--repo", str(repo), "--remote", "upstream", "--yes"]) == 2
    assert "no remote named upstream" in capsys.readouterr().err
    assert cli.main(["remote", "on", "--repo", str(repo)]) == 1                        # no terminal to ask in
    assert "Nothing changed." in capsys.readouterr().out
    assert cli.main(["remote", "fetch", "--repo", str(repo)]) == 2                     # off
    assert cli.main(["remote", "on", "--repo", str(repo), "--yes"]) == 0
    out = capsys.readouterr().out
    assert "fetch from origin" in out and "Your .git is not changed." in out
    assert remote.settings(config.load(state), str(repo / ".git"))["on"] is True
    assert cli.main(["remote", "patterns", "add", "agent-*/work", "--repo", str(repo)]) == 0
    assert cli.main(["remote", "patterns", "add", "two*stars*", "--repo", str(repo)]) == 2
    assert cli.main(["remote", "patterns", "remove", "copilot/*", "--repo", str(repo)]) == 0
    capsys.readouterr()
    assert cli.main(["remote", "patterns", "--repo", str(repo)]) == 0
    assert capsys.readouterr().out.split() == ["claude/*", "codex/*", "agent-*/work"]
    agent("agent-7/work", {"b.py": "x = 7\n"})
    assert cli.main(["remote", "fetch", "--repo", str(repo)]) == 0
    assert "ok, 1 branch(es) match" in capsys.readouterr().out
    assert cli.main(["remote", "--repo", str(repo)]) == 0
    assert "Cloud branches of repo: on. Remote: origin." in capsys.readouterr().out
    assert cli.main(["remote", "off", "--repo", str(repo)]) == 0
    assert remote.settings(config.load(state), str(repo / ".git"))["on"] is False


def test_patterns_and_urls():
    assert remote.matches("claude/fix-x", ["claude/*"]) and remote.matches("claude/a/b", ["claude/*"])
    assert not remote.matches("claudex/y", ["claude/*"]) and remote.matches("main", ["main"])
    assert remote.matches("agent-7/work", ["agent-*/work"]) and not remote.matches("agent-7/play", ["agent-*/work"])
    assert remote.valid_pattern("claude/*") and not remote.valid_pattern("a*b*") and not remote.valid_pattern("-x")
    assert not remote.valid_pattern("has space/*") and not remote.valid_pattern("")
    assert remote.safe_url("https://me:token@example.com/r.git") == "https://example.com/r.git"
    assert remote.settings({}, "/r/.git") == {"on": False, "remote": "origin", "patterns": ["claude/*", "codex/*",
                                                                                            "copilot/*"]}


@pytest.mark.parametrize("configured", [
    "https://name:sample%40value@dev.azure.com/org/project/_git/repo",
    "https://org@dev.azure.com/org/project/_git/repo",                  # Azure's own clone URL names the account
    "https://name@bitbucket.org/workspace/repo.git",
    "https://org.visualstudio.com/project/_git/repo",
    "git@ssh.dev.azure.com:v3/org/project/repo",
    "org@vs-ssh.visualstudio.com:v3/org/project/repo",
    "ssh://git@altssh.gitlab.com:443/group/subgroup/repo.git",
])
def test_fetch_and_push_urls_are_the_configured_ones(configured, monkeypatch):
    # git needs a URL's user name or token to reach the remote as the user does: they stay
    monkeypatch.setattr(remote.gitio, "run", lambda args, cwd: configured + "\n")
    assert remote.remote_url("/project/.git", "origin") == configured
    assert remote.push_url("/project/.git", "origin") == configured


def test_the_shadow_reaches_the_remote_with_its_credentials_and_shows_none(state, monkeypatch):
    url = "https://name:sample-token@dev.azure.com/org/project/_git/repo"
    dst = "refs/orchestraty/alice/device"
    shadow = remote.Shadow(state, "/project/.git")
    monkeypatch.setattr(shadow, "ensure", lambda: None)
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs.get("env") or {}))
        return subprocess.CompletedProcess(argv, 0, f"=\tHEAD:{dst}\t[up to date]\n".encode(), b"")

    monkeypatch.setattr(subprocess, "run", run)
    shadow.fetch(url, "origin", [])
    shadow.fetch_refspecs(url, ["HEAD:refs/orch/origin/HEAD"])
    assert shadow.push(url, "HEAD", dst, "").kind == "up to date"
    assert len(calls) == 3
    for argv, env in calls:              # git gets the URL as configured, through its environment, never its argv
        assert remote.SOURCE in argv and not any("sample-token" in a for a in argv)
        n = int(env["GIT_CONFIG_COUNT"]) - 1
        assert (env[f"GIT_CONFIG_KEY_{n}"], env[f"GIT_CONFIG_VALUE_{n}"]) == (f"remote.{remote.SOURCE}.url", url)
    assert "sample-token" not in json.dumps(shadow.record(False, f"could not reach '{url}'", 60, 300, "origin", url))


@pytest.mark.parametrize("url, shown", [
    ("https://name:sample@bitbucket.org/workspace/repo.git?access_token=sample#sample",
     "https://bitbucket.org/workspace/repo.git"),
    ("org@vs-ssh.visualstudio.com:v3/org/project/repo", "vs-ssh.visualstudio.com:v3/org/project/repo"),
    ("ssh://name@ssh.dev.azure.com:22/v3/org/project/repo", "ssh://ssh.dev.azure.com:22/v3/org/project/repo"),
])
def test_remote_status_and_push_reasons_hide_url_credentials(state, url, shown):
    shadow = remote.Shadow(state, "/project/.git")
    status = shadow.record(False, f"could not reach '{url}'", 60, 300, "origin", url)
    assert shadow.status() == status
    assert status["url"] == shown and status["error"] == f"could not reach '{shown}'"
    dst = "refs/orchestraty/alice/device"
    result = remote.parse_push(1, f"!\tHEAD:{dst}\t[remote rejected] (refused at {url})\n", "", dst)
    assert result == remote.PushResult("refused", f"refused at {shown}")


def test_an_unreachable_remote_is_no_broken_shadow_and_keeps_what_was_fetched(state, repo, origin, agent, git):
    turn_on(state, repo)
    assert fetch(state, repo)["ok"] is True
    shadow = remote.Shadow(state, str(repo / ".git"))
    before = git(shadow.path, "for-each-ref", "--format=%(refname) %(objectname)", "refs/orch/")
    assert "refs/orch/origin/HEAD" in before
    git(repo, "remote", "set-url", "origin", str(origin.parent / "gone.git"))     # unreachable: git says it
    assert fetch(state, repo)["ok"] is False                                   # "Could not read from remote"
    assert not shadow.broken()
    assert fetch(state, repo)["ok"] is False                                   # still offline: nothing made afresh
    assert git(shadow.path, "for-each-ref", "--format=%(refname) %(objectname)", "refs/orch/") == before


def test_a_failed_fetch_shows_the_line_that_says_what_went_wrong(state, repo, origin, git):
    gone = origin.parent / "no-such-remote.git"
    git(repo, "remote", "set-url", "origin", str(gone))
    turn_on(state, repo)
    error = fetch(state, repo)["error"]
    assert "does not appear to be a git repository" in error and str(gone) in error, error
    # git's message, line by line: what went wrong comes first; its lines for every failed remote,
    # warnings and hints are not it
    ssh = ("Warning: Permanently added 'github.com' (ED25519) to the list of known hosts.\r\n"
           "git@github.com: Permission denied (publickey).\r\nfatal: Could not read from remote repository.\n\n"
           "Please make sure you have the correct access rights\nand the repository exists.\n")
    assert remote._clean_error(ssh) == "github.com: Permission denied (publickey)."  # no user name shown
    https = ("remote: Repository not found.\n"
             "fatal: repository 'https://tok@github.com/o/r.git/' not found\n")
    assert remote._clean_error(https) == "remote: Repository not found."
    assert remote._clean_error("hint: use --force\nerror: failed to push some refs\n") == \
        "error: failed to push some refs"
    assert remote._clean_error("fatal: Could not read from remote repository.\n") == \
        "fatal: Could not read from remote repository."
    assert remote._clean_error("") == "git failed"


def test_only_a_missing_object_counts_as_a_broken_shadow():
    assert not remote.broken_error("ssh: connect to host github.com port 22: Network is unreachable\n"
                                   "fatal: Could not read from remote repository.")
    assert not remote.broken_error("fatal: 'gone.git' does not appear to be a git repository\n"
                                   "fatal: Could not read from remote repository.")
    for text in ("error: Could not read 3f2a9c1e4b\nfatal: bad object HEAD", "fatal: missing blob 3f2a9c1e",
                 "error: unable to read sha1 file of a.py", "fatal: loose object 3f2a is corrupt"):
        assert remote.broken_error(text), text


class _WantsTheToken(http.server.BaseHTTPRequestHandler):
    """Asks for credentials, and notes the Authorization header git sends back."""
    seen = []

    def do_GET(self):
        auth = self.headers.get("Authorization")
        if auth:
            type(self).seen.append(auth)
            self.send_response(404)
        else:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="x"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def test_a_token_in_the_url_reaches_git_but_never_its_command_line(state, repo, git, monkeypatch):
    import base64
    import subprocess
    server = http.server.HTTPServer(("127.0.0.1", 0), _WantsTheToken)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    calls, run = [], subprocess.run

    def spy(argv, **kwargs):
        calls.append((list(argv), dict(kwargs.get("env") or {})))
        return run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")                  # an entry of the user's own stays
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "user.name")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "someone")
    _WantsTheToken.seen = []
    try:
        git(repo, "remote", "add", "origin", f"http://user:secret-token@127.0.0.1:{server.server_port}/repo.git")
        turn_on(state, repo)
        kept = fetch(state, repo)
    finally:
        server.shutdown()
        server.server_close()
    fetches = [(argv, env) for argv, env in calls if "fetch" in argv]
    assert fetches
    for argv, env in fetches:
        assert not any("secret-token" in a for a in argv) and remote.SOURCE in argv
        assert (env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"], env["GIT_CONFIG_COUNT"]) == ("user.name", "someone", "2")
        assert env["GIT_CONFIG_KEY_1"] == f"remote.{remote.SOURCE}.url" and "secret-token" in env["GIT_CONFIG_VALUE_1"]
    assert "Basic " + base64.b64encode(b"user:secret-token").decode() in _WantsTheToken.seen
    assert kept["ok"] is False and "secret-token" not in json.dumps(kept)


def test_with_url_counts_after_the_entries_already_there():
    env = remote.with_url({"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "a.b", "GIT_CONFIG_VALUE_0": "1",
                           "GIT_CONFIG_KEY_1": "c.d", "GIT_CONFIG_VALUE_1": "2"}, "https://h/r.git")
    assert (env["GIT_CONFIG_COUNT"], env["GIT_CONFIG_KEY_2"], env["GIT_CONFIG_VALUE_2"]) == (
        "3", f"remote.{remote.SOURCE}.url", "https://h/r.git")
    assert env["GIT_CONFIG_KEY_0"] == "a.b" and remote.with_url({}, "x")["GIT_CONFIG_COUNT"] == "1"


def test_a_remote_whose_head_names_a_missing_branch_still_gives_its_branches(state, repo, git, tmp_path, agent):
    # a bare repository made with master as its default, to which only main and a cloud branch were pushed
    dangling = tmp_path / "dangling.git"
    git(tmp_path, "-c", "init.defaultBranch=master", "init", "-q", "--bare", str(dangling))
    git(repo, "push", "-q", str(dangling), "HEAD:refs/heads/main")
    tip = agent("claude/x", {"x.py": "x = 1\n"})
    git(tmp_path / "agent-clone", "push", "-q", str(dangling), "HEAD:refs/heads/claude/x")
    git(repo, "remote", "set-url", "origin", str(dangling))
    turn_on(state, repo)
    kept = fetch(state, repo)
    assert kept["ok"] is True, kept
    branches, default = remote.Shadow(state, str(repo / ".git")).refs("origin")
    assert branches["claude/x"] == tip and default == git(repo, "rev-parse", "HEAD")


def test_a_dangling_head_with_no_main_or_master_says_how_to_fix_it(state, repo, git, tmp_path):
    dangling = tmp_path / "odd.git"
    git(tmp_path, "-c", "init.defaultBranch=master", "init", "-q", "--bare", str(dangling))
    git(repo, "push", "-q", str(dangling), "HEAD:refs/heads/one", "HEAD:refs/heads/two")
    git(repo, "remote", "add", "origin", str(dangling))
    turn_on(state, repo)
    kept = fetch(state, repo)
    assert kept["ok"] is False and "HEAD names a branch it does not have" in kept["error"]
