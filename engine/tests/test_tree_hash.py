"""Body hashes are what they always were: parsing._tree_hash against the engine's earlier
implementation, kept here as it was, over real code and every kind of syntax node."""
import ast
import hashlib
import importlib.util
import sys

import pytest

from orch_engine import parsing

# ---------------------------------------------------------------- the earlier implementation
_REF_SKIP_FIELDS = frozenset(("kind", "type_comment"))
_REF_FIELDS = {}


def _ref_norm(node, out, skip):
    cls = node.__class__
    fields = _REF_FIELDS.get(cls)
    if fields is None:
        fields = _REF_FIELDS[cls] = tuple(f for f in cls._fields if f not in _REF_SKIP_FIELDS)
    out.append(cls.__name__ + "(")
    for name in fields:
        value = getattr(node, name, None)
        if value is None:
            continue
        if isinstance(value, ast.AST):
            if name == "ctx":
                out.append(value.__class__.__name__)
            else:
                out.append(name + "=")
                _ref_norm(value, out, skip)
        elif value.__class__ is list:
            if value:
                out.append(name + "=[")
                for item in value:
                    if not isinstance(item, ast.AST):
                        out.append(repr(item) + ",")
                    elif skip is None or id(item) not in skip:
                        _ref_norm(item, out, skip)
                        out.append(",")
                out.append("]")
        else:
            out.append(name + "=" + repr(value))
    out.append(")")


def _ref_digest(text):
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:16]


def _ref_tree_hash(nodes, skip=None, fallback=""):
    out = ["["]
    try:
        for item in nodes:
            if skip is None or id(item) not in skip:
                _ref_norm(item, out, skip)
                out.append(",")
    except RecursionError:
        return _ref_digest("text:" + "".join(fallback.split()))
    out.append("]")
    return _ref_digest("".join(out))


# ---------------------------------------------------------------- what is compared
_SNIPPETS = [
    # every statement and expression the parser makes, with lists of names, constants of each
    # kind, the u prefix (Constant.kind) and type comments
    '''
"""doc"""
from __future__ import annotations
import os.path as p, sys
from .. import x as y, z
from . import *
global_a, *rest = 1, 2, 3
b: int = 4
c: "list[int]"
b += 1; b -= -1; b **= 2
del b
assert c, "message"
x = u"unicode" + "text" + b"bytes".decode() + f"{x!r:>{10}} and {y=}" + rb"raw"
n = 1 + 2.5 - 3j * 0x10 // 7 % 2 @ m ** -1 << 1 >> 2 | 3 & 4 ^ ~5
t = (1,), [], {}, {1}, {1: 2, **d}, [*a, *b], (x for x in y if x if not x), {k: v for k, v in z}
s = a[1:2:3], a[::], a[i, j], a[...], None, True, False, ...
lam = lambda q, /, r=1, *s, t, u=2, **w: (q, r, s, t, u, w)
v = x if y else z
w = (yield), (yield x), await_ if 1 < 2 <= 3 != 4 is not None in [] not in () else 0
if (walrus := 10) > 5 and walrus or not walrus:
    pass
elif x:
    ...
else:
    raise ValueError("bad") from None
for i, j in enumerate(range(3)):
    continue
else:
    break_ = 1
while True:
    break
try:
    pass
except (A, B) as e:
    pass
except C:
    pass
else:
    pass
finally:
    pass
with open(p) as f, ctx() as (g, h):
    pass
def f(a, b: int = 1, /, c=2, *args: str, d, e=3, **kw) -> None:  # type: ignore
    """Doc of f."""
    global G
    nonlocal_ = 1
    def inner():
        nonlocal nonlocal_
        return nonlocal_
    return inner()
async def g():
    async with a as b:
        async for c in d:
            await e
    return [x async for x in y]
@decorator
@other.decorator(arg=1)
class K(Base, metaclass=Meta, **extra):
    """Doc of K."""
    attr: int = 0
    def m(self, *, k):
        return super().m(k=k)
''',
    '''
match command.split():
    case [action]:
        pass
    case [action, obj, *rest] if obj:
        pass
    case Point(x=0, y=0) | Point(1, 2):
        pass
    case {"key": value, **others}:
        pass
    case str() as text:
        pass
    case 1 | -2 | 3.0 | "s" | b"b" | None | True:
        pass
    case _:
        pass
''',
    '''
type Alias[T] = list[T]
def generic[T: int, *Ts, **P](x: T) -> T:
    return x
class Box[T]:
    pass
''',
    '''
try:
    pass
except* (ValueError, TypeError) as group:
    pass
''',
    'x = f"{a!r} {b:{width}.{precision}} {c=!s} {{literal}}"\n',
]

_STDLIB = ("ast", "typing", "dataclasses", "functools", "argparse", "inspect", "enum", "subprocess",
           "asyncio.base_events", "asyncio.tasks", "collections", "json.decoder", "re._parser", "textwrap",
           "unittest.mock", "email.message", "http.client", "logging", "tarfile", "configparser", "pydoc",
           "statistics", "fractions", "decimal", "_pydecimal", "difflib", "pathlib", "zipfile", "string")


def _corpus():
    texts = []
    for snippet in _SNIPPETS:
        try:
            ast.parse(snippet)                         # type params, except* and match need a new Python
        except SyntaxError:
            continue
        texts.append(("snippet", snippet))
    for name in _STDLIB:
        try:
            spec = importlib.util.find_spec(name)
        except ModuleNotFoundError:                    # re is one file, not a package, before Python 3.11
            continue
        if spec is not None and spec.origin and spec.origin.endswith(".py"):
            with open(spec.origin, encoding="utf-8") as fh:
                texts.append((name, fh.read()))
    import orch_engine
    root = orch_engine.__path__[0]
    import glob
    for path in sorted(glob.glob(root + "/*.py")):
        with open(path, encoding="utf-8") as fh:
            texts.append((path, fh.read()))
    return texts


def _bodies(tree):
    """(statements, skip) for every body the parser hashes, and a few it does not."""
    defs = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    yield tree.body, None
    yield tree.body, {id(d) for d in defs}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.body, None
            yield node.body[1:], None
        elif isinstance(node, (ast.If, ast.For, ast.While, ast.With, ast.Try)):
            yield node.body, {id(node.body[0])}


def test_every_body_hashes_as_it_did():
    corpus = _corpus()
    assert len(corpus) > 30
    compared = 0
    for name, text in corpus:
        tree = ast.parse(text, type_comments=True)
        for nodes, skip in _bodies(tree):
            assert parsing._tree_hash(nodes, skip, text) == _ref_tree_hash(nodes, skip, text), name
            compared += 1
    assert compared > 5000


def _nested(kind, n):
    if kind == "sum":
        return "x = " + " + ".join(["1"] * n) + "\n"
    if kind == "attribute":
        return "x = a" + ".b" * n + "\n"
    if kind == "call":
        return "x = f" + "()" * n + "\n"
    if kind == "not":
        return "x = " + "not " * n + "y\n"
    return "if a:\n    pass\n" + "elif a:\n    pass\n" * n


@pytest.mark.parametrize("kind", ["sum", "attribute", "call", "not", "elif"])
def test_a_tree_nested_past_the_recursion_limit_falls_back_where_it_did(kind):
    """The text hash stands in for a tree nested too deep to walk. Where that happens depends on
    the frames already on the stack; called from the same frame, both implementations fall back
    from the same depth on."""
    limit = sys.getrecursionlimit()
    fell_back = []
    for n in range(limit - 120, limit + 15):
        text = _nested(kind, n)
        try:
            tree = ast.parse(text)
        except (RecursionError, MemoryError, SyntaxError):
            continue                                   # too deep for the parser itself
        new, old = parsing._tree_hash(tree.body, None, text), _ref_tree_hash(tree.body, None, text)
        assert new == old, (kind, n)
        fell_back.append(new == _ref_digest("text:" + "".join(text.split())))
    assert fell_back and not fell_back[0] and fell_back[-1], kind      # both sides of the limit were seen


def _ref_statements(body):
    stack = list(body)
    while stack:
        s = stack.pop()
        yield s
        for attr in ("body", "orelse", "finalbody"):
            v = getattr(s, attr, None)
            if v.__class__ is list:
                stack.extend(v)
        for part in getattr(s, "handlers", ()) or getattr(s, "cases", ()):
            stack.extend(part.body)


def _ref_block_suites(node):
    suites = []
    for attr in ("body", "orelse", "finalbody"):
        v = getattr(node, attr, None)
        if isinstance(v, list):
            suites.append(v)
    if isinstance(node, ast.Try):
        for h in node.handlers:
            suites.append(h.body)
    return suites


def test_statements_and_their_suites_are_walked_as_they_were():
    """The statement walks, which now ask a class only for the suites it has, against the earlier
    implementation: every statement in the same order, every suite of every compound statement."""
    statements = 0
    for name, text in _corpus():
        tree = ast.parse(text)
        new, old = list(parsing._statements(tree.body)), list(_ref_statements(tree.body))
        assert [id(s) for s in new] == [id(s) for s in old], name
        for s in new:
            assert [id(x) for x in parsing._block_suites(s)] == [id(x) for x in _ref_block_suites(s)], (name, s)
        statements += len(new)
    assert statements > 20000


def test_signature_hashes_and_argument_shapes_are_what_they_were():
    """A signature's hash is the hash of its JSON with sorted keys, as json.dumps writes it; a
    call's argument shape counts its keywords as it did when it passes none."""
    import json
    sigs = shapes = 0
    for name, text in _corpus():
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                sig = (parsing._class_signature(node) if isinstance(node, ast.ClassDef)
                       else parsing._function_signature(node))
                assert parsing._sig_hash(sig) == _ref_digest(json.dumps(sig, sort_keys=True)), name
                sigs += 1
            elif isinstance(node, ast.Call):
                keywords = tuple(sorted(k.arg for k in node.keywords if k.arg is not None))
                assert parsing.arg_shape(node)[2:] == (keywords, any(k.arg is None for k in node.keywords)), name
                shapes += 1
    assert parsing._sig_hash({}) == "" and sigs > 3000 and shapes > 10000
