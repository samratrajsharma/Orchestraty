"""S6: the orch ui server, attacked with raw HTTP: missing cookie, wrong Host (DNS rebinding),
cross-site POST without the header or with a foreign Origin, simple-request content types,
traversal, smuggling, header injection, connection floods."""
import http.client
import os
import re
import socket
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h import A_PY_KEYWORD_ONLY, ORCH, Box, edit, wait_for_note  # noqa: E402

box = Box("s6")
top, (wt_a, wt_b) = box.repo()
box.init("--no-git-hooks", cwd=top)
a, b = box.session("s6-a", wt_a), box.session("s6-b", wt_b)
a.start(); b.start()
edit(a, os.path.join(wt_a, "a.py"), A_PY_KEYWORD_ONLY)
wait_for_note(b, os.path.join(wt_b, "b.py"), 30)

PORT = 47999
ui = subprocess.Popen(ORCH + ["ui", "--no-browser", "--port", str(PORT)], env=box.env, stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT)
line = ui.stdout.readline().decode()
token = re.search(r"token=([A-Za-z0-9_-]+)", line).group(1)
print("ui printed:", line.strip()[:60] + "...")
HOST = f"127.0.0.1:{PORT}"
results = []


def raw(data, read=65536):
    s = socket.create_connection(("127.0.0.1", PORT), timeout=10)
    s.sendall(data)
    out = b""
    try:
        while True:
            chunk = s.recv(read)
            if not chunk:
                break
            out += chunk
    except socket.timeout:
        pass
    s.close()
    return out


def req(method, path, headers=None, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    for k, v in (headers or {}).items():
        c.putheader(k, v)
    if body is not None:
        c.putheader("Content-Length", str(len(body)))
    c.endheaders(body)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, dict(r.getheaders()), data


def check(name, got, want):
    ok = got == want if not callable(want) else want(got)
    results.append((name, ok, got))
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {got}")


# 1. no cookie, wrong token, wrong host
check("GET / no cookie -> 403", req("GET", "/", {"Host": HOST})[0], 403)
check("GET /api/status no cookie -> 403", req("GET", "/api/status", {"Host": HOST})[0], 403)
check("GET /?token=wrong -> 403", req("GET", "/?token=" + "A" * 43, {"Host": HOST})[0], 403)
check("HEAD /?token=<real> does not redeem -> 403", req("HEAD", "/?token=" + token, {"Host": HOST})[0], 403)
check("GET /?token=<real> with Host evil.example -> 403", req("GET", "/?token=" + token, {"Host": "evil.example"})[0], 403)
check("Host 127.0.0.1:PORT. (trailing dot) -> 403", req("GET", "/?token=" + token, {"Host": HOST + "."})[0], 403)
check("two Host headers -> 403", req("GET", "/?token=" + token, {"Host": HOST, "host": "evil.example"})[0], 403)
# 2. redeem
st, hd, _ = req("GET", "/?token=" + token, {"Host": HOST})
check("redeem -> 303", st, 303)
cookie = hd.get("Set-Cookie", "")
print("   Set-Cookie flags:", re.sub(r"=[^;]+", "=<secret>", cookie, count=1))
cval = cookie.split(";")[0]
check("second redeem in another browser -> 403", req("GET", "/?token=" + token, {"Host": HOST})[0], 403)
C = {"Host": HOST, "Cookie": "junk={bad json; " + cval + "; other=1"}
st, hd, body = req("GET", "/api/status", C)
check("GET /api/status with cookie (and junk cookies) -> 200", st, 200)
check("api answer no-store", hd.get("Cache-Control"), "no-store")
check("CSP present", "default-src 'self'" in hd.get("Content-Security-Policy", ""), True)
st, hd, body = req("GET", "/api/status", {"Host": "localhost:%d" % PORT, "Cookie": cval})
check("Host localhost:PORT accepted", st, 200)
# 3. writes
J = {"Content-Type": "application/json"}
body = b'{"steer":"on"}'
check("POST /api/config without X-Orch-UI -> 403", req("POST", "/api/config", {**C, **J}, body)[0], 403)
check("POST with X-Orch-UI, no Origin -> 403", req("POST", "/api/config", {**C, **J, "X-Orch-UI": "1"}, body)[0], 403)
check("POST with Origin evil -> 403",
      req("POST", "/api/config", {**C, **J, "X-Orch-UI": "1", "Origin": "http://evil.example"}, body)[0], 403)
check("POST with Origin http://127.0.0.1:other-port -> 403",
      req("POST", "/api/config", {**C, **J, "X-Orch-UI": "1", "Origin": "http://127.0.0.1:8080"}, body)[0], 403)
check("POST text/plain (CORS simple request) -> 415",
      req("POST", "/api/config", {**C, "Content-Type": "text/plain", "X-Orch-UI": "1", "Origin": "http://" + HOST}, body)[0], 415)
check("OPTIONS preflight gets no CORS allow", "Access-Control-Allow-Origin" not in req("OPTIONS", "/api/config", {**C, "Origin": "http://evil.example", "Access-Control-Request-Method": "POST"})[1], True)
st, hd, data = req("POST", "/api/config", {**C, **J, "X-Orch-UI": "1", "Origin": "http://" + HOST}, body)
check("POST proper -> 200", st, 200)
req("POST", "/api/config", {**C, **J, "X-Orch-UI": "1", "Origin": "http://" + HOST}, b'{"steer":"off"}')
check("POST body 5000 bytes -> 413",
      req("POST", "/api/label", {**C, **J, "X-Orch-UI": "1", "Origin": "http://" + HOST}, b'{"x":"' + b"a" * 5000 + b'"}')[0], 413)
check("POST watch arbitrary folder -> 404",
      req("POST", "/api/watch", {**C, **J, "X-Orch-UI": "1", "Origin": "http://" + HOST}, b'{"common_dir":"/etc"}')[0], 404)
check("POST claim on /etc/passwd -> 400/404",
      req("POST", "/api/claims", {**C, **J, "X-Orch-UI": "1", "Origin": "http://" + HOST},
          b'{"session":"s6-b","target":"/etc/passwd"}')[0], lambda s: s in (400, 404))
# 4. traversal and injection
for p in ["/../../etc/passwd", "/%2e%2e/%2e%2e/etc/passwd", "//etc/passwd", "/app.js/..%2f..%2fserver.py",
          "/static/../server.py", "/app.js%00.html", "/index.html"]:
    st, hd, data = req("GET", p, C)
    check(f"GET {p} -> 404", st, 404)
st, hd, data = req("GET", "/api/sessions/..%2F..%2F..%2Fetc%2Fpasswd", C)
check("session id traversal -> 404", st, 404)
st, hd, data = req("GET", "/api/findings/%27%20OR%201%3D1%20--", C)
check("finding key SQL-ish -> 404", st, 404)
st, hd, data = req("GET", "/api/notes?session=%27%20OR%20%271%27%3D%271", C)
check("notes session SQL-ish -> 200 and empty", (st, b'"notes":[]' in data), (200, True))
resp = raw(f"GET /?token=x%0d%0aSet-Cookie:%20pwn=1 HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode())
check("CRLF in query not reflected as header", b"\r\nSet-Cookie: pwn" not in resp, True)
resp = raw(f"GET /api/status HTTP/1.1\r\nHost: {HOST}\r\nCookie: {cval}\r\nContent-Length: 5\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\nGET /api/health HTTP/1.1\r\nHost: {HOST}\r\n\r\n".encode())
check("CL+TE smuggling: second request without cookie is refused", resp.count(b"HTTP/1.1 200") <= 1, True)
resp = raw(b"GET /\r\n\r\n")
check("HTTP/0.9 gets nothing", resp, b"")
# 5. connection flood (slowloris-ish): 600 idle connections, then a real request
socks = []
for i in range(600):
    try:
        s = socket.create_connection(("127.0.0.1", PORT), timeout=5)
        s.sendall(b"GET / HTTP/1.1\r\nHost: " + HOST.encode() + b"\r\n")
        socks.append(s)
    except OSError as exc:
        print("flood stopped at", i, exc)
        break
t0 = time.monotonic()
try:
    st = req("GET", "/api/health", C)[0]
except Exception as exc:
    st = f"{type(exc).__name__}"
check(f"real request while {len(socks)} idle connections are open", st, 200)
print(f"   answered in {time.monotonic() - t0:.2f}s; threads in ui process:",
      len(os.listdir(f"/proc/{ui.pid}/task")))
for s in socks:
    s.close()
ui.terminate()
ui.wait(10)
box.stop()
fails = [r for r in results if not r[1]]
print(f"\n{len(results) - len(fails)}/{len(results)} passed")
for f in fails:
    print("FAILED:", f)
print("FOLDER", box.folder)
