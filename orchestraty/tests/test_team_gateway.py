"""Team sync through a git gateway like the one of an agent's cloud container, which git reaches as
its proxy: it signs in for whoever asks, takes pushes of branches, and answers HTTP 403 to a push
of any other ref. Records then go to the records branch, and a private repository is not taken for
a public one."""
import gzip
import http.server
import os
import re
import socket
import subprocess
import threading
from types import SimpleNamespace

import pytest

import team_harness
from orchestraty import config, doctor, remote, status
from orchestraty.team import checks, commands, probe, store, sync, teamfile
from team_harness import BILLING, NS, run_git, team  # noqa: F401  (a fixture)

pytestmark = pytest.mark.heavy        # git-heavy: the quick Windows run in CI leaves it to the full run

TAX = BILLING.replace("currency)", "currency, tax)")


class Gateway(http.server.BaseHTTPRequestHandler):
    """git http-backend for the bare repositories of one folder, with no sign-in asked for. `takes`
    says which refs a push may name: any other push gets 403 and no word about the ref. `asked`
    keeps each request: a push's ref, another's path."""
    protocol_version = "HTTP/1.1"
    root, takes, asked = None, r"refs/heads/", []

    def handle(self):
        try:
            super().handle()
        except ConnectionError:                                       # git hangs up once it has its answer
            pass

    def log_message(self, *args):
        pass

    def do_GET(self):
        self._git(self._path(), b"")

    def _path(self):
        return re.sub(r"^https?://[^/]+", "", self.path)              # a proxy is asked for the whole URL

    def do_POST(self):
        path = self._path()
        if "chunked" in self.headers.get("Transfer-Encoding", ""):
            body = b""
            while size := int(self.rfile.readline().split(b";")[0], 16):
                body += self.rfile.read(size)
                self.rfile.readline()
            self.rfile.readline()
        else:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        if path.endswith("/git-receive-pack"):
            named = re.match(rb"[0-9a-f]{4}[0-9a-f]{40} [0-9a-f]{40} ([^\0\n]+)", body)
            ref = named.group(1).decode("utf-8") if named else ""
            type(self).asked.append(ref)
            if ref and not re.match(self.takes, ref):
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        else:
            type(self).asked.append(path)
        self._git(path, body)

    def _git(self, path, body):
        path, _, query = path.partition("?")
        env = dict(os.environ, GIT_PROJECT_ROOT=str(self.root), GIT_HTTP_EXPORT_ALL="1", PATH_INFO=path,
                   QUERY_STRING=query, REQUEST_METHOD=self.command, CONTENT_LENGTH=str(len(body)), REMOTE_USER="gateway",
                   CONTENT_TYPE=self.headers.get("Content-Type", ""), REMOTE_ADDR="127.0.0.1",
                   GIT_PROTOCOL=self.headers.get("Git-Protocol", ""))
        out = subprocess.run(["git", "http-backend"], input=body, env=env, capture_output=True).stdout
        head, _, payload = out.replace(b"\r\n\r\n", b"\n\n", 1).partition(b"\n\n")
        fields = dict(line.split(": ", 1) for line in head.decode("latin-1").splitlines() if ": " in line)
        self.send_response(int(fields.pop("Status", "200").split()[0]))
        for name, value in fields.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.fixture
def gateway(team, monkeypatch):  # noqa: F811
    """The machines' origin is now a host only the Gateway reaches: their git's proxy."""
    for name in ("HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    handler = type("OneGateway", (Gateway,), {"root": team.remote.parent, "asked": []})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{server.server_address[1]}")
    plain = team_harness.git_env
    monkeypatch.setattr(team_harness, "git_env", lambda *args, **kw: dict(plain(*args, **kw), GIT_ALLOW_PROTOCOL="file:http"))
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{closed.getsockname()[1]}/remote.git"
    for machine in (team.alice, team.bob):
        run_git(machine.clone, "remote", "set-url", "origin", url)
    yield SimpleNamespace(url=url, handler=handler, direct=f"http://127.0.0.1:{server.server_address[1]}/remote.git")
    server.shutdown()
    server.server_close()


def common(machine):
    return str(machine.clone / ".git")


def block(machine):
    (repo,) = status.collect(machine.state, now=machine.clock() / NS)["repositories"]
    return repo["team"]


def doctor_says(machine):
    return [(c.kind, c.text, c.fix) for c in checks.checks(machine.state, str(machine.clone), doctor.ok, doctor.problem,
                                                           doctor.note)]


def test_records_go_through_the_branch_when_only_branches_may_be_pushed(team, gateway):  # noqa: F811
    alice, bob = team.alice, team.bob
    alice.team_on()
    bob.team_on()
    run_git(alice.clone, "config", "--global", "push.negotiate", "true")       # a one-commit push has nothing to negotiate
    gateway.handler.asked.clear()
    tip = alice.push_work("A1", "feat/charge", "pkg/billing.py", TAX)
    device = alice.device()["id"]
    ref = f"refs/orchestraty/alice/{device}"
    pushed = [a for a in gateway.handler.asked if a.startswith("refs/")]
    assert pushed == ["refs/heads/feat/charge", ref, store.BRANCH]
    between = gateway.handler.asked[gateway.handler.asked.index("refs/heads/feat/charge") + 1:gateway.handler.asked.index(ref)]
    assert not [a for a in between if a.endswith("/git-upload-pack")]          # and did not
    assert run_git(team.remote, "ls-tree", "-r", "--name-only", store.BRANCH) == f"records/alice/{device}.json"
    assert block(alice)["store"] == "branch" and block(alice)["sent"]["ok"]
    assert any("origin refuses custom refs" in text for _, text, _ in doctor_says(alice))
    bob.clock.advance(150)
    bob.settle()
    (writer,), (session,) = block(bob)["writers"], block(bob)["sessions"]
    assert (writer["person"], writer["verdict"], writer["store"]) == ("alice", "admitted", "branch")
    assert (session["branch"], session["team"]["tip"]) == ("origin/feat/charge", tip)


def test_a_gateway_that_takes_no_record_at_all_is_a_failure_that_says_why(team, gateway):  # noqa: F811
    alice = team.alice
    alice.team_on()
    gateway.handler.takes = r"refs/heads/feat/"
    alice.push_work("A1", "feat/charge", "pkg/billing.py", TAX)
    kept = teamfile.read(remote.Shadow(alice.state, common(alice)))
    assert kept.get("store") in (None, "ref") and kept["push"]["failures"] == 1
    assert "HTTP 403" in kept["push"]["error"]
    sent = block(alice)["sent"]
    assert not sent["ok"] and sent["error"].startswith("failed: ") and "403" in sent["error"]
    gateway.handler.takes = r"refs/"                                            # allowed now: the next try sends it
    alice.clock.advance(sync.PUSH_RETRY_SECONDS + 1)
    alice.settle()
    assert block(alice)["sent"]["ok"] and block(alice)["store"] == "ref"


def test_a_record_ref_the_gateway_will_not_delete_is_named_with_the_command(team, gateway):  # noqa: F811
    alice = team.alice
    alice.team_on()
    gateway.handler.takes = r"refs/"
    alice.push_work("A1", "feat/charge", "pkg/billing.py", TAX)
    ref = f"refs/orchestraty/alice/{alice.device()['id']}"
    assert run_git(team.remote, "for-each-ref", "--format=%(refname)", "refs/orchestraty") == ref
    gateway.handler.takes = r"refs/heads/"
    with pytest.raises(commands.Refused, match=f"git push origin --delete {ref}"):
        commands.off(alice.state, SimpleNamespace(repo=str(alice.clone), forget=True, yes=True), lambda *a: True)
    assert not commands.team.settings(config.load(alice.state), common(alice))["on"]


def test_a_private_repository_behind_a_proxy_that_signs_in_is_not_called_public(team, gateway, capsys):  # noqa: F811
    alice = team.alice
    shadow = remote.Shadow(alice.state, common(alice))
    alice.team_on()                                                             # the branch list came back, to anyone
    assert probe.last(shadow)[0] is None and probe.unsure(shadow)
    assert f"Note: {probe.UNSURE}." in capsys.readouterr().out
    assert ("note", f"team policy: {probe.UNSURE}", "") in [(kind, text, fix or "") for kind, text, fix in doctor_says(alice)]
    alice.settle()
    assert alice.coordinator().team.sync_on(common(alice))
    assert probe.check(shadow, gateway.direct, now=60) is True                  # past the proxy, anyone can read this one
    assert probe.last(shadow)[0] is True and not probe.unsure(shadow)
