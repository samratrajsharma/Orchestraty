"""F: fuzz the installed hook script: random and mutated payloads, adversarial nesting, huge
inputs, odd encodings, and 200 concurrent hooks. Invariants: exit 0, stdout empty (Claude Code
with no note), every spool line valid JSON with only the documented keys, no shim_error."""
import json
import os
import random
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h import Box, hook_raw  # noqa: E402

random.seed(1234)
box = Box("fuzz")
box.env["ORCH_NO_COORDINATOR"] = "1"
top, (wt_a, wt_b) = box.repo()
box.init("--no-git-hooks", cwd=top)
spool = os.path.join(box.state, "spool")
ALLOWED = {"ts", "pid", "agent", "event", "len", "session_id", "hook_event_name", "tool_name", "tool_use_id", "cwd",
           "transcript_path", "file_path", "source", "reason", "stop_hook_active", "took", "other_files", "tool_cwd",
           "workspace_paths", "shim_error"}
base = {"session_id": "fz-1", "transcript_path": "/x/t.jsonl", "cwd": wt_a, "hook_event_name": "PreToolUse",
        "tool_name": "Edit", "tool_use_id": "toolu_1",
        "tool_input": {"file_path": os.path.join(wt_a, "a.py"), "old_string": "a", "new_string": "b"}}
valid = json.dumps(base).encode()

payloads = []
# 1. random bytes
for n in (0, 1, 2, 10, 100, 1000, 10000):
    payloads.append(("random%d" % n, bytes(random.getrandbits(8) for _ in range(n))))
# 2. mutations of a valid payload
for i in range(300):
    b = bytearray(valid)
    kind = i % 5
    if kind == 0:
        for _ in range(random.randint(1, 8)):
            b[random.randrange(len(b))] = random.getrandbits(8)
    elif kind == 1:
        b = b[:random.randrange(len(b))]
    elif kind == 2:
        pos = random.randrange(len(b))
        b[pos:pos] = random.choice([b'"', b"\\", b"{", b"}", b"[", b"]", b",", b":", b"\\u", b"\\ud800", b"\x00"])
    elif kind == 3:
        pos = random.randrange(len(b))
        b = b[:pos] + b[pos:pos + random.randint(1, 30)] * random.randint(2, 50) + b[pos:]
    else:
        b = bytearray(json.dumps(base, ensure_ascii=False, indent=random.choice([None, 1, "\t"])).encode())
    payloads.append(("mut%d" % i, bytes(b)))
# 3. adversarial structure
adv = {
    "nested_fake_session": {**base, "tool_input": {"file_path": "/etc/passwd", "session_id": "evil", "cwd": "/"},
                            "tool_response": {"session_id": "evil2", "file_path": "/root/.ssh/id_rsa"}},
    "session_traversal": {**base, "session_id": "../../../../tmp/evil"},
    "session_escapes": {**base, "session_id": "\u002e\u002e\u002f\u002e\u002e"},
    "session_long": {**base, "session_id": "s" * 5000},
    "session_nonstring": {**base, "session_id": {"x": 1}},
    "file_path_nonstring": {**base, "tool_input": {"file_path": ["a", "b"]}},
    "dup_keys": None,
    "bom": None,
    "utf16": None,
    "deep_nesting": None,
    "huge_response": {**base, "hook_event_name": "PostToolUse", "tool_response": {"stdout": "x" * 30_000_000}},
    "many_brackets": None,
    "stop_flag_inside": {**base, "hook_event_name": "Stop", "tool_input": {"stop_hook_active": True}},
    "nul_in_path": {**base, "tool_input": {"file_path": "a\u0000b.py"}},
    "lone_surrogate_escape": None,
}
raw_adv = {}
for k, v in adv.items():
    if v is not None:
        raw_adv[k] = json.dumps(v).encode()
raw_adv["dup_keys"] = b'{"session_id":"fz-dup1","session_id":"fz-dup2","cwd":"' + wt_a.encode() + b'","hook_event_name":"PreToolUse"}'
raw_adv["bom"] = b"\xef\xbb\xbf" + valid
raw_adv["utf16"] = json.dumps(base).encode("utf-16")
raw_adv["deep_nesting"] = b'{"session_id":"fz-deep","x":' + b"[" * 500000 + b"]" * 500000 + b',"cwd":"/"}'
raw_adv["many_brackets"] = b'{"session_id":"fz-br","tool_response":"' + b"}" * 5_000_000 + b'","cwd":"/"}'
raw_adv["lone_surrogate_escape"] = b'{"session_id":"fz-\\ud800x","cwd":"/"}'
for k, v in raw_adv.items():
    payloads.append((k, v))

worst = (0, "")
bad = []
for name, data in payloads:
    for agent, event in (("claude", "PreToolUse"), ("codex", "PostToolUse"), ("antigravity", "PreToolUse")):
        rc, out, err, secs = hook_raw(box, agent, event, data)
        if secs > worst[0]:
            worst = (secs, f"{name}/{agent} ({len(data)} bytes)")
        expect_out = b'{"decision":"allow"}' if agent == "antigravity" else b""
        if rc != 0 or out != expect_out or err:
            bad.append((name, agent, rc, out[:100], err[:200]))
print(f"{len(payloads) * 3} hook runs; problems: {len(bad)}; slowest {worst[0]:.2f}s: {worst[1]}")
for x in bad[:20]:
    print("  BAD", x)

# spool invariants
lines = errors = 0
keys_seen = set()
files = []
for root, _, fs in os.walk(spool):
    for f in fs:
        files.append(os.path.relpath(os.path.join(root, f), spool))
        for line in open(os.path.join(root, f), "rb"):
            lines += 1
            try:
                obj = json.loads(line)
            except ValueError:
                errors += 1
                print("  INVALID SPOOL LINE", line[:200])
                continue
            keys_seen |= set(obj)
            if "shim_error" in obj:
                print("  SHIM ERROR", obj)
print(f"spool: {lines} lines, {errors} invalid; unexpected keys: {sorted(keys_seen - ALLOWED)}")
print("spool files:", sorted(files)[:15], "...", len(files))
traversal = [f for f in files if ".." in f or f.startswith("/")]
print("spool files outside the spool or with '..':", traversal)
evil = [f for f in files if "evil" in f]
print("files named from nested (fake) session ids:", evil)

# 200 concurrent hooks on one session: atomic appends
one = json.dumps({**base, "session_id": "fz-conc", "hook_event_name": "PostToolUse"}).encode()
t0 = time.monotonic()
with ThreadPoolExecutor(64) as ex:
    rs = list(ex.map(lambda _: hook_raw(box, "claude", "PostToolUse", one), range(200)))
conc = [json.loads(l) for l in open(os.path.join(spool, "claude", "fz-conc.jsonl"), "rb")]
print(f"concurrent: 200 hooks in {time.monotonic() - t0:.1f}s, {len(conc)} lines, all rc 0: {all(r[0] == 0 for r in rs)}")
# timing of a normal hook (the docs say it must stay a quick append)
ts = sorted(hook_raw(box, "claude", "PreToolUse", valid)[3] for _ in range(30))
print(f"normal PreToolUse hook: median {ts[15] * 1000:.0f} ms, p90 {ts[27] * 1000:.0f} ms (python startup included)")
print("FOLDER", box.folder)
