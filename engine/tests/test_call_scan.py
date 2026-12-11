"""The call scan is what it always was: parsing._scan_function against the engine's earlier
implementation, kept here as it was, over real code and every kind of syntax node."""
import ast

import pytest

from orch_engine import parsing
from .test_tree_hash import _SNIPPETS, _corpus

_REF_CHILD_FIELDS = {}


# ---------------------------------------------------------------- the earlier implementation
def _ref_scan_function(node, pkg):
    """One walk over a function's BODY: its Call nodes in source order, each with the scope
    it is made in, its cyclomatic complexity, and its own scope. A nested function, lambda
    or class opens a scope of its own, so what it binds never changes what a name means
    outside it; comprehensions share their scope, so a name bound in one counts as local to
    it, which can only hide an edge."""
    root = parsing._Scope()
    for p in parsing._params(node.args):
        root.store(p)
    calls, c, operands = [], 1, {}
    stack = [(n, root) for n in node.body]
    while stack:
        n, sc = stack.pop()
        cls = n.__class__
        if cls is ast.Name:
            if n.ctx.__class__ is not ast.Load:
                sc.store(n.id)
            continue                                  # no child nodes besides its context
        if cls is ast.BinOp or cls is ast.UnaryOp:
            parsing._note_operand(n, operands)
        if cls is ast.Call:
            calls.append((n, sc))
        elif cls in parsing._BRANCHES:
            c += 1
            if cls is ast.ExceptHandler and n.name:
                sc.store(n.name)
        elif cls is ast.BoolOp:
            c += len(n.values) - 1
        elif cls is ast.comprehension:
            c += 1 + len(n.ifs)
        elif cls in parsing._SCOPES:
            if cls is not ast.Lambda:
                sc.store(n.name)
            inner = parsing._Scope(sc, is_class=cls is ast.ClassDef)
            if cls is not ast.ClassDef:
                for p in parsing._params(n.args):
                    inner.store(p)
            stack.extend((x, sc) for x in parsing._outer_parts(n))
            stack.extend((x, inner) for x in (n.body if isinstance(n.body, list) else [n.body]))
            continue
        elif cls in parsing._IMPORTS:
            for name, b in parsing._import_binds(n, pkg):
                if name != "*":
                    parsing._bind(sc.imports, name, b)
            continue
        elif cls is ast.Global:
            sc.glob.update(n.names)
            continue
        elif cls is ast.Nonlocal:
            sc.nonlocal_.update(n.names)
            continue
        elif cls is ast.MatchAs or cls is ast.MatchStar:
            if n.name:
                sc.store(n.name)
        elif cls is ast.MatchMapping:
            if n.rest:
                sc.store(n.rest)
        fields = _REF_CHILD_FIELDS.get(cls)
        if fields is None:
            fields = _REF_CHILD_FIELDS[cls] = tuple(f for f in cls._fields if f != "ctx")
        for f in fields:
            v = getattr(n, f, None)
            if v.__class__ is list:
                stack.extend((x, sc) for x in v if isinstance(x, ast.AST))
            elif isinstance(v, ast.AST):
                stack.append((v, sc))
    calls.sort(key=lambda pair: (pair[0].lineno, pair[0].col_offset))
    return calls, c, root, operands


# ---------------------------------------------------------------- what is compared
def _scope(sc):
    """A scope and the scopes around it, as plain values."""
    out = []
    while sc is not None:
        out.append((sc.is_class, sorted(sc.local), list(sc.imports.items()), sorted(sc.glob), sorted(sc.nonlocal_),
                    list(sc.stores.items())))
        sc = sc.parent
    return out


def _scanned(result):
    calls, c, root, operands = result
    return [(id(n), _scope(sc)) for n, sc in calls], c, _scope(root), sorted(operands.items())


def _functions(tree):
    return [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def test_every_function_scans_as_it_did():
    compared = 0
    for name, text in _corpus():
        for fn in _functions(ast.parse(text)):
            assert _scanned(parsing._scan_function(fn, ["pkg", "mod"])) == \
                _scanned(_ref_scan_function(fn, ["pkg", "mod"])), (name, fn.name, fn.lineno)
            compared += 1
    assert compared > 3000


@pytest.mark.parametrize("snippet", range(len(_SNIPPETS)))
def test_nested_scopes_and_every_statement_scan_as_they_did(snippet):
    text = "def outer(p, *a, k=1, **kw):\n" + "".join("    " + line + "\n" for line in _SNIPPETS[snippet].splitlines())
    try:
        tree = ast.parse(text)
    except SyntaxError:
        pytest.skip("this Python does not have that syntax")
    for fn in _functions(tree):
        assert _scanned(parsing._scan_function(fn, ["p"])) == _scanned(_ref_scan_function(fn, ["p"])), fn.name
