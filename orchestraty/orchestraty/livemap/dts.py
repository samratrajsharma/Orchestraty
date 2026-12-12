"""The exported API of a TypeScript module, read from a declaration file (``.d.ts``, the
compiler's output) or, as the fallback, from ``.ts`` source, and compared between two
versions of the code. Standard library only; nothing is run.

``read(text, source=False)`` gives a module: ``{"exports": {name: declaration}, "imports":
{local name: [specifier, imported name]}, "stars": [specifiers], "locals": {name: declaration}}``
(locals: what it declares without exporting it). A declaration is a plain
dict (functions with their signatures, classes, interfaces, type aliases, variables, enums,
namespaces, re-exports); a signature is its parameters (name, optional, rest, type) and return
type, and a type keeps its text (tokens joined by spaces, so formatting never matters), its
members when it is an object type, its signature when it is a function type, and its members
when it is a union. Reading source skips function bodies and initializers; types not written
there are not known, and nothing is said about them.

``compare(old, new, inputs)`` says what changed in one module's exports, each export rated:

* breaking: an export removed; a parameter removed or made required (a required one added);
  parameters reordered, or a new one placed before the others (calls pass arguments by
  position; names say which parameter is which); a parameter that took an array made a rest
  parameter of the same array; an overload removed; a property or method removed from an
  exported interface, object type or class, or a method made a property that cannot be called
  (a getter) and the reverse; a required property added to an interface used as an input
  (``inputs``: a parameter's type names it), which changes the functions that take it too
  (``taking``); an enum member removed; a class made abstract; a return type that is now a
  Promise (a function made async), or that may now be undefined or null;
* review: a return type changed (but from one kind of value to another, below); a type changed
  or narrowed (a union that lost members), where it can be told; a required property added to
  an interface not known to be an input; a property made optional or read-only; a base class or
  an export's kind changed;
* compatible: an optional parameter, a new export, an optional property, an enum member added;
  a parameter made optional, or its union type widened; a parameter made a rest parameter of
  its own type.

A type changed from one kind of value to another (``string`` to ``number``; a kind is a
primitive, a literal of one or a union of those) is breaking for a parameter or a property of
an input; for a function's return type, it breaks the calls whose result meets arithmetic or a
comparison with a number, ``===`` with a literal of the old kind, a member the new kind lacks
(``f() * 2``, ``f() === 0``, ``f().length``), or goes on unchanged to where the new kind is
not taken (``return f()``, ``const n: number = f()``, a function of the same file whose
parameter there takes the old kind). A return type that may now be undefined breaks the same
calls, and those whose result is used through any member (``f().toString()``, not ``f()?.x``).

For each breaking reason it also says which uses it can break (``breaks``), as conditions that
``tsimports`` checks in each file that uses the export: a change to one member of a class, an
interface, an enum or a namespace breaks only the files that name that member; a return type's
kind, only the calls whose result meets what the old kind takes; a parameter's kind, only the
calls that pass it.
"""
import re

BREAKING, REVIEW, COMPATIBLE, NONE = "breaking", "review", "compatible", "none"
_RANK = {NONE: 0, COMPATIBLE: 1, REVIEW: 2, BREAKING: 3}
_ID = re.compile(r"[A-Za-z_$\u0080-￿][\w$\u0080-￿]*")
_NUM = re.compile(r"(?:0[xXbBoO][0-9a-fA-F_]+|\d[\d_]*(?:\.[\d_]*)?(?:[eE][+-]?\d+)?|\.\d[\d_]*(?:[eE][+-]?\d+)?)n?")
_REGEX_AFTER_PUNCT = set("(,=:[!&|?{};+-*%>~^") | {"=>"}       # not "<": "</" closes a JSX tag
_REGEX_AFTER_WORD = {"return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void", "throw",
                     "yield", "await", "instanceof"}
_STARTS = {"export", "import", "function", "class", "interface", "type", "const", "let", "var", "enum",
           "declare", "namespace", "module", "abstract", "async", "default"}
_CONTINUES = set("|&,.?:=<([{+-*/%!~^") | {"=>", "...", "?.", "extends", "keyof", "typeof", "in", "of", "is",
                                            "as", "new", "infer", "readonly", "unique", "satisfies"}
_MODIFIERS = {"public", "private", "protected", "readonly", "static", "abstract", "override", "declare",
              "async", "accessor"}
_OPEN = {"(": ")", "[": "]", "{": "}"}
_TIGHT_AFTER = {"(", "[", "<", ".", "...", "?.", "@", "#"}
_TIGHT_BEFORE = {")", "]", ">", ",", ";", ".", "?", ":", "?.", "!"}


def worst(*verdicts):
    return max(verdicts, key=lambda v: _RANK[v]) if verdicts else NONE


# ------------------------------------------------------------------------------ tokens
def _string_end(text, i, quote):
    j, n = i + 1, len(text)
    while j < n:
        c = text[j]
        if c == "\\":
            j += 2
        elif c == quote:
            return j + 1
        elif c == "\n":
            return j
        else:
            j += 1
    return n


def _template_end(text, i):
    j, n = i + 1, len(text)
    while j < n:
        c = text[j]
        if c == "\\":
            j += 2
        elif c == "`":
            return j + 1
        elif c == "$" and j + 1 < n and text[j + 1] == "{":
            j = _expression_end(text, j + 2)
        else:
            j += 1
    return n


def _expression_end(text, j):
    """Just past the "}" that closes a template's ${ expression."""
    depth, n = 1, len(text)
    while j < n:
        c = text[j]
        if c in "'\"":
            j = _string_end(text, j, c)
            continue
        if c == "`":
            j = _template_end(text, j)
            continue
        if text.startswith("//", j):
            k = text.find("\n", j)
            j = n if k < 0 else k
            continue
        if text.startswith("/*", j):
            k = text.find("*/", j + 2)
            j = n if k < 0 else k + 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return n


def _regex_end(text, i):
    j, n, in_class = i + 1, len(text), False
    while j < n:
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == "\n":
            return i + 1                     # not a regular expression: a division
        if in_class:
            in_class = c != "]"
        elif c == "[":
            in_class = True
        elif c == "/":
            j += 1
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            return j
        j += 1
    return i + 1


def tokens(text, source=False):
    """[(kind, value, line)]: kind is "id", "str" (a string or template literal), "num", "re"
    (a regular expression, in source) or "p" (punctuation: one character, or "=>", "...",
    "?."). Comments and whitespace are dropped. A quote that does not close on its line (an
    apostrophe in JSX text, or a string being typed) is punctuation; a block comment that never
    closes leaves a "/*" token at the end."""
    out, i, n, line = [], 0, len(text), 1
    while i < n:
        c = text[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c in " \t\r\f\v﻿ ":
            i += 1
            continue
        if c == "/" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "/":
                k = text.find("\n", i)
                i = n if k < 0 else k
                continue
            if nxt == "*":
                k = text.find("*/", i + 2)
                if k < 0:
                    out.append(("p", "/*", line))
                end = n if k < 0 else k + 2
                line += text.count("\n", i, end)
                i = end
                continue
            if source and nxt != ">":                            # "/>" ends a JSX tag
                prev = out[-1] if out else None
                if prev is None or (prev[0] == "p" and prev[1] in _REGEX_AFTER_PUNCT) or (
                        prev[0] == "id" and prev[1] in _REGEX_AFTER_WORD):
                    end = _regex_end(text, i)
                    if end > i + 1:
                        out.append(("re", text[i:end], line))
                        i = end
                        continue
        if c in "'\"":
            end = _string_end(text, i, c)
            if end - i < 2 or text[end - 1] != c:
                out.append(("p", c, line))
                i += 1
                continue
            out.append(("str", text[i:end], line))
            line += text.count("\n", i, end)
            i = end
            continue
        if c == "`":
            end = _template_end(text, i)
            out.append(("str", text[i:end], line))
            line += text.count("\n", i, end)
            i = end
            continue
        m = _ID.match(text, i)
        if m:
            out.append(("id", m.group(), line))
            i = m.end()
            continue
        if c.isdigit() or (c == "." and i + 1 < n and text[i + 1].isdigit()):
            m = _NUM.match(text, i)
            end = m.end() if m and m.end() > i else i + 1
            out.append(("num", text[i:end], line))
            i = end
            continue
        for p in ("...", "=>", "?."):
            if text.startswith(p, i) and not (p == "?." and i + 2 < n and text[i + 2].isdigit()):
                out.append(("p", p, line))
                i += len(p)
                break
        else:
            out.append(("p", c, line))
            i += 1
    return out


def balanced(toks):
    """Whether source's brackets match and its template literals and comments close, as in code
    that parses. A file caught mid-edit often has one left open, and what it exports cannot then
    be read: the rest of the file would look like the inside of a function."""
    stack = []
    for kind, v, _line in toks:
        if kind == "str" and v[0] == "`" and (len(v) < 2 or v[-1] != "`") or kind == "p" and v == "/*":
            return False
        if kind == "p" and v in _OPEN:
            stack.append(_OPEN[v])
        elif kind == "p" and v in (")", "]", "}") and (not stack or stack.pop() != v):
            return False
    return not stack


def text_of(toks):
    """A type's text from its tokens: canonical (formatting never matters) and readable."""
    out = []
    for k, (_, v, _line) in enumerate(toks):
        if out and not (out[-1] in _TIGHT_AFTER or v in _TIGHT_BEFORE or (v in ("(", "[", "<") and toks[k - 1][0] == "id")):
            out.append(" ")
        out.append(v)
    return "".join(out).strip()


# ------------------------------------------------------------------------------ reading
class _Reader:
    def __init__(self, toks, source):
        self.t, self.n, self.source = toks, len(toks), source

    def v(self, i):
        return self.t[i][1] if i < self.n else None

    def k(self, i):
        return self.t[i][0] if i < self.n else None

    def line(self, i):
        return self.t[i][2] if i < self.n else (self.t[-1][2] if self.t else 1)

    def close(self, i):
        """Just past the bracket matching the one at i."""
        depth = 0
        while i < self.n:
            kind, v = self.t[i][0], self.t[i][1]
            if kind == "p":
                if v in _OPEN:
                    depth += 1
                elif v in (")", "]", "}"):
                    depth -= 1
                    if depth == 0:
                        return i + 1
            i += 1
        return self.n

    def close_angle(self, i):
        """Just past the ">" matching the "<" at i (types: generics only)."""
        depth = 0
        while i < self.n:
            v = self.t[i][1] if self.t[i][0] == "p" else None
            if v == "<":
                depth += 1
            elif v == ">":
                depth -= 1
                if depth == 0:
                    return i + 1
            elif v in _OPEN:
                i = self.close(i)
                continue
            elif v in (")", "]", "}", ";"):
                return i
            i += 1
        return self.n

    def new_statement(self, i):
        """Whether token i starts a new statement on a new line (source without semicolons)."""
        return (i < self.n and i > 0 and self.t[i][2] > self.t[i - 1][2] and self.k(i) == "id"
                and self.v(i) in _STARTS and not (self.k(i - 1) == "p" and self.v(i - 1) in _CONTINUES)
                and self.v(i - 1) not in _CONTINUES)

    def statement_end(self, i, stop_brace=False):
        """Index of the end of a statement from i: past its ";", or at the next statement on a new
        line, or at a "}" closing the block it is in."""
        while i < self.n:
            kind, v = self.t[i][0], self.t[i][1]
            if kind == "p":
                if v == ";":
                    return i + 1
                if v in _OPEN:
                    i = self.close(i)
                    if stop_brace and v == "{":
                        return i
                    continue
                if v in (")", "]", "}"):
                    return i
            if self.new_statement(i):
                return i
            i += 1
        return i

    def member_start(self, i):
        """Whether token i starts a new member on a new line (a class written without semicolons)."""
        return (i > 0 and self.t[i][2] > self.t[i - 1][2] and self.v(i - 1) not in _CONTINUES
                and (self.k(i) in ("id", "str", "num") or self.v(i) in ("[", "#", "@")))

    # ---- types
    def type_end(self, i, stops=(",", ")", "]", "}", ";", "="), body=False, newline=False):
        """End index of the type starting at i (depth 0): at one of `stops`, or where a new
        statement (with `newline`, a new member) starts on a new line. With `body`, a "{" after
        a complete type starts a function body; where a type is expected, "{" starts an object
        type."""
        start, expecting = i, True
        while i < self.n:
            kind, v = self.t[i][0], self.t[i][1]
            if i > start and (self.new_statement(i) or (newline and self.member_start(i))):
                return i
            if kind == "p":
                if v == "{":
                    if not expecting and body:
                        return i
                    i = self.close(i)
                    expecting = False
                    continue
                if v in stops:
                    return i
                if v in ("(", "["):
                    i = self.close(i)
                    expecting = False
                    continue
                if v == "<":
                    i = self.close_angle(i)
                    expecting = False
                    continue
                expecting = v in ("|", "&", "=>", ":", "?", ",", "...", "-", "@", ".")
            else:
                expecting = kind == "id" and v in ("keyof", "typeof", "readonly", "unique", "infer", "extends", "is",
                                                   "asserts", "new", "abstract")
            i += 1
        return i

    def type_info(self, a, b):
        """{"text", "union", "members", "sig"} of the type tokens a..b."""
        toks = self.t[a:b]
        info = {"text": text_of(toks), "union": None, "members": None, "sig": None}
        if not toks:
            return info
        if self.v(a) == "{" and self.close(a) == b:
            info["members"] = self.members(a + 1, b - 1)
            return info
        sig = self.function_type(a, b)
        if sig is not None:
            info["sig"] = sig
            return info
        parts, depth, cur, conditional = [], 0, [], False
        for kind, v, line in toks:
            if kind == "p" and v in "([{<":
                depth += 1
            elif kind == "p" and v in ")]}>":
                depth -= 1
            if depth == 0 and kind == "p" and v in ("=>", "?", ":"):
                conditional = True
            if depth == 0 and kind == "p" and v == "|":
                if cur:
                    parts.append(cur)
                cur = []
                continue
            cur.append((kind, v, line))
        if cur:
            parts.append(cur)
        if len(parts) > 1 and not conditional:
            info["union"] = sorted({text_of(p) for p in parts})
        return info

    def function_type(self, a, b):
        """The signature of a function type "(params) => R" (or "<T>(params) => R", "new ..."),
        or None."""
        i = a
        if self.v(i) == "abstract":
            i += 1
        if self.v(i) == "new":
            i += 1
        tparams = ""
        if self.v(i) == "<":
            j = self.close_angle(i)
            tparams = text_of(self.t[i:j])
            i = j
        if self.v(i) != "(":
            return None
        j = self.close(i)
        if self.v(j) != "=>":
            return None
        return {"params": self.params(i + 1, j - 1), "ret": self.type_info(j + 1, b)["text"], "tparams": tparams}

    # ---- parameters and members
    def params(self, a, b):
        out, i = [], a
        while i < b:
            j = i
            while j < b and self.v(j) != ",":
                if self.v(j) in _OPEN:
                    j = self.close(j)
                    continue
                if self.v(j) == "<":
                    j = self.close_angle(j)
                    continue
                j += 1
            p = self.param(i, j)
            if p is not None:
                out.append(p)
            i = j + 1
        return out

    def param(self, a, b):
        i = a
        while i < b and self.v(i) == "@":                    # decorators
            i += 1
            while i < b and (self.k(i) == "id" or self.v(i) == "."):
                i += 1
            if self.v(i) == "(":
                i = self.close(i)
        while i < b and self.k(i) == "id" and self.v(i) in _MODIFIERS and self.v(i + 1) not in (":", "?", ",", ")", "="):
            i += 1
        if i >= b:
            return None
        rest = self.v(i) == "..."
        if rest:
            i += 1
        if self.v(i) in ("{", "["):
            j = self.close(i)
            name = "{...}" if self.v(i) == "{" else "[...]"
        else:
            name, j = self.v(i) or "", i + 1
        optional = self.v(j) == "?"
        if optional:
            j += 1
        typ = {"text": "", "union": None, "members": None, "sig": None}
        if self.v(j) == ":":
            end = min(self.type_end(j + 1, stops=(",", "=")), b)
            typ = self.type_info(j + 1, end)
            j = end
        if j < b and self.v(j) == "=":
            optional = True
        return {"name": name, "optional": optional, "rest": rest, "type": typ}

    def signature(self, i, end, arrow=False):
        """(signature, index past it) for "<T>(params): R" at i; the return type stops at a body
        (with `arrow`, at the "=>" of an arrow function)."""
        tparams = ""
        if self.v(i) == "<":
            j = self.close_angle(i)
            tparams = text_of(self.t[i:j])
            i = j
        if self.v(i) != "(":
            return None, i
        j = self.close(i)
        params = self.params(i + 1, j - 1)
        ret = ""
        if self.v(j) == ":":
            r = self.type_end(j + 1, stops=(";", ",", "}", ")", "=") + (("=>",) if arrow else ()), body=True,
                              newline=True)
            r = min(r, end)
            ret = self.type_info(j + 1, r)["text"]
            j = r
        return {"params": params, "ret": ret, "tparams": tparams}, j

    def members(self, a, b, cls=False):
        """{name: member} of an interface, object type or class body (tokens a..b); a
        constructor is "constructor"; private members, index signatures and static blocks are
        left out."""
        out, i = {}, a
        while i < b:
            if self.v(i) in (";", ","):
                i += 1
                continue
            start = i
            mods = set()
            while (i < b and self.k(i) == "id" and self.v(i) in _MODIFIERS | {"get", "set"}
                   and self.v(i + 1) not in ("(", ":", "?", "!", ";", ",", "=", "<")
                   and not (self.t[i + 1][2] > self.t[i][2] if i + 1 < b else False)):
                mods.add(self.v(i))
                i += 1
            if i >= b:
                break
            if cls and self.v(i) == "static" and self.v(i + 1) == "{":
                i = self.close(i + 1)
                continue
            private = "private" in mods or self.v(i) == "#"
            if self.v(i) == "#":
                i += 1
            if self.v(i) == "[":                              # an index signature or a computed name
                j = self.close(i)
                end = self.member_end(j, b)
                i = end
                continue
            if self.v(i) in ("(", "<"):                       # a call signature
                _, j = self.signature(i, b)
                i = self.member_end(j, b)
                continue
            if self.v(i) == "new" and self.v(i + 1) in ("(", "<"):   # a construct signature
                _, j = self.signature(i + 1, b)
                i = self.member_end(j, b)
                continue
            name = self.v(i)
            if self.k(i) == "str":
                name = name[1:-1]
            elif self.k(i) not in ("id", "num"):
                i = self.member_end(i + 1, b)
                continue
            line = self.line(i)
            i += 1
            optional = self.v(i) == "?"
            if optional or self.v(i) == "!":
                i += 1
            if self.v(i) in ("(", "<"):
                sig, j = self.signature(i, b)
                if self.v(j) == "{":
                    j = self.close(j)
                    if sig is not None:
                        sig["implementation"] = True
                i = self.member_end(j, b)
                if sig is None or private:
                    continue
                if mods & {"get", "set"}:                    # an accessor is a property
                    known = out.get(name)
                    typ = ({"text": sig["ret"], "union": None, "members": None, "sig": None} if "get" in mods else
                           sig["params"][0]["type"] if sig["params"] else {"text": "", "union": None, "members": None,
                                                                          "sig": None})
                    if known is not None and known["kind"] == "property" and known["type"]["text"] and "set" in mods:
                        typ = known["type"]
                    out[name] = {"kind": "property", "optional": False, "type": typ, "sigs": [], "line": line,
                                 "static": "static" in mods,
                                 "readonly": "set" not in mods and not (known is not None and not known["readonly"])}
                    continue
                key = "constructor" if name == "constructor" and cls else name
                m = out.get(key)
                if m is None or m["kind"] != "method":
                    m = out[key] = {"kind": "method", "optional": optional, "readonly": False, "sigs": [], "type": None,
                                    "static": "static" in mods, "line": line}
                m["sigs"].append(sig)
                continue
            typ = {"text": "", "union": None, "members": None, "sig": None}
            if self.v(i) == ":":
                end = min(self.type_end(i + 1, stops=(";", ",", "}", "="), newline=True), b)
                typ = self.type_info(i + 1, end)
                i = end
            if self.v(i) == "=":                            # an initializer (source)
                sig = self.arrow(i + 1) if self.source and not typ["text"] else None
                if sig is not None:                          # post = (amount: number): void => {...}
                    typ = {"text": "", "union": None, "members": None, "sig": sig}
                i = self.member_end(i, b)
            else:
                i = self.member_end(i, b)
            if private:
                continue
            out[name] = {"kind": "property", "optional": optional, "readonly": "readonly" in mods or (
                "get" in mods and "set" not in mods), "type": typ, "sigs": [], "static": "static" in mods, "line": line}
            if i == start:
                i += 1
        for m in out.values():
            _overloaded(m)
        return out

    def member_end(self, i, b):
        """Past the end of a member: its ";" or ",", or where the next member starts on a new line."""
        while i < b:
            v = self.v(i)
            if v in (";", ","):
                return i + 1
            if v in _OPEN:
                i = self.close(i)
                continue
            if i > 0 and self.t[i][2] > self.t[i - 1][2] and self.v(i - 1) not in _CONTINUES and (
                    self.k(i) in ("id", "str", "num") or v in ("[", "#", "(")):
                return i
            i += 1
        return b

    # ---- declarations
    def declaration(self, i):
        """(name, declaration or None, index past it) for a declaration at i (after export/declare)."""
        start_line = self.line(i)
        while self.v(i) in ("declare", "abstract", "async", "const") and self.v(i + 1) in (
                "function", "class", "enum", "abstract", "namespace", "module", "async", "interface"):
            if self.v(i) == "abstract" and self.v(i + 1) == "class":
                break
            i += 1
        v = self.v(i)
        if v == "abstract" and self.v(i + 1) == "class":
            name, d, j = self.class_decl(i + 1)
            if d is not None:
                d["abstract"] = True
            return name, d, j
        if v == "function":
            return self.function_decl(i)
        if v == "class":
            return self.class_decl(i)
        if v == "interface":
            return self.interface_decl(i)
        if v == "type" and self.k(i + 1) == "id":
            return self.type_decl(i)
        if v == "enum":
            return self.enum_decl(i)
        if v in ("namespace", "module") and self.k(i + 1) in ("id", "str"):
            return self.namespace_decl(i)
        if v in ("const", "let", "var"):
            return self.variable_decl(i)
        if v == "global":
            return None, None, self.statement_end(i + 1, stop_brace=True)
        return None, None, self.statement_end(i)

    def function_decl(self, i):
        line = self.line(i)
        i += 1
        if self.v(i) == "*":
            i += 1
        name = self.v(i) if self.k(i) == "id" else "default"
        if self.k(i) == "id":
            i += 1
        sig, j = self.signature(i, self.n)
        if self.v(j) == "{":
            j = self.close(j)
            if sig is not None:
                sig["implementation"] = True
        elif self.v(j) == ";":
            j += 1
        if sig is None:
            return name, None, self.statement_end(j)
        return name, {"kind": "function", "sigs": [sig], "line": line}, j

    def class_decl(self, i):
        line = self.line(i)
        i += 1
        name = "default"
        if self.k(i) == "id" and self.v(i) not in ("extends", "implements"):
            name = self.v(i)
            i += 1
        tparams = ""
        if self.v(i) == "<":
            j = self.close_angle(i)
            tparams = text_of(self.t[i:j])
            i = j
        extends, implements = "", []
        while i < self.n and self.v(i) != "{":
            if self.v(i) == "extends":
                j = self.heritage_end(i + 1)
                extends = text_of(self.t[i + 1:j])
                i = j
            elif self.v(i) == "implements":
                j = self.heritage_end(i + 1)
                implements = [x.strip() for x in text_of(self.t[i + 1:j]).split(",") if x.strip()]
                i = j
            else:
                i += 1
        if i >= self.n:
            return name, None, i
        j = self.close(i)
        members = self.members(i + 1, j - 1, cls=True)
        ctor = members.pop("constructor", None)
        return name, {"kind": "class", "members": members, "ctor": ctor["sigs"] if ctor else [], "extends": extends,
                      "implements": implements, "abstract": False, "tparams": tparams, "line": line}, j

    def heritage_end(self, i):
        while i < self.n and self.v(i) not in ("{", "implements", "extends"):
            if self.v(i) == "<":
                i = self.close_angle(i)
                continue
            if self.v(i) in ("(", "["):
                i = self.close(i)
                continue
            i += 1
        return i

    def interface_decl(self, i):
        line = self.line(i)
        name = self.v(i + 1)
        i += 2
        tparams = ""
        if self.v(i) == "<":
            j = self.close_angle(i)
            tparams = text_of(self.t[i:j])
            i = j
        extends = []
        if self.v(i) == "extends":
            j = self.heritage_end(i + 1)
            extends = [x.strip() for x in text_of(self.t[i + 1:j]).split(",") if x.strip()]
            i = j
        while i < self.n and self.v(i) != "{":
            i += 1
        j = self.close(i)
        return name, {"kind": "interface", "members": self.members(i + 1, j - 1), "extends": extends,
                      "tparams": tparams, "line": line}, j

    def type_decl(self, i):
        line = self.line(i)
        name = self.v(i + 1)
        i += 2
        tparams = ""
        if self.v(i) == "<":
            j = self.close_angle(i)
            tparams = text_of(self.t[i:j])
            i = j
        if self.v(i) != "=":
            return name, None, self.statement_end(i)
        end = self.type_end(i + 1, stops=(";", ")", "]", "}"))
        info = self.type_info(i + 1, end)
        j = end + 1 if self.v(end) == ";" else end
        return name, {"kind": "type", "type": info, "tparams": tparams, "line": line}, j

    def enum_decl(self, i):
        line = self.line(i)
        name = self.v(i + 1)
        i += 2
        while i < self.n and self.v(i) != "{":
            i += 1
        j = self.close(i)
        members, k = [], i + 1
        while k < j - 1:
            if self.k(k) in ("id", "str"):
                members.append(self.v(k) if self.k(k) == "id" else self.v(k)[1:-1])
                k += 1
                while k < j - 1 and self.v(k) != ",":
                    if self.v(k) in _OPEN:
                        k = self.close(k)
                        continue
                    k += 1
            k += 1
        return name, {"kind": "enum", "members": sorted(set(members)), "line": line}, j

    def namespace_decl(self, i):
        line = self.line(i)
        name = self.v(i + 1)
        i += 2
        while self.v(i) == ".":                               # namespace A.B.C
            name += "." + (self.v(i + 1) or "")
            i += 2
        if self.v(i) != "{":
            return name, None, self.statement_end(i)
        j = self.close(i)
        inner = _Reader(self.t[i + 1:j - 1], self.source).module(ambient=not self.source)
        return name, {"kind": "namespace", "exports": inner["exports"], "line": line}, j

    def variable_decl(self, i):
        """The first declarator of const/let/var (an export list names the others)."""
        line = self.line(i)
        const = self.v(i) == "const"
        i += 1
        if self.v(i) in ("{", "["):                          # destructuring: names not read
            return None, None, self.statement_end(i)
        name = self.v(i)
        i += 1
        if self.v(i) == "!":
            i += 1
        typ = {"text": "", "union": None, "members": None, "sig": None}
        if self.v(i) == ":":
            end = self.type_end(i + 1, stops=(",", ";", "=", ")", "]", "}"))
            typ = self.type_info(i + 1, end)
            i = end
        if self.v(i) == "=":
            init = i + 1
            sig = self.arrow(init) if self.source else None
            if sig is not None and not typ["text"]:
                typ = {"text": "", "union": None, "members": None, "sig": sig}
            elif not typ["text"] and self.k(init) in ("str", "num") and not self.source:
                typ = {"text": self.v(init), "union": None, "members": None, "sig": None}
        return name, {"kind": "variable", "type": typ, "const": const, "line": line}, self.statement_end(i)

    def arrow(self, i):
        """The signature of an arrow function or function expression at i (source), or None."""
        if self.v(i) == "async":
            i += 1
        if self.v(i) == "function":
            i += 1
            if self.v(i) == "*":
                i += 1
            if self.k(i) == "id":
                i += 1
            sig, _ = self.signature(i, self.n)
            return sig
        if self.k(i) == "id" and self.v(i + 1) == "=>":
            return {"params": [{"name": self.v(i), "optional": False, "rest": False,
                                "type": {"text": "", "union": None, "members": None, "sig": None}}],
                    "ret": "", "tparams": ""}
        if self.v(i) not in ("(", "<"):
            return None
        sig, j = self.signature(i, self.n, arrow=True)
        if sig is None:
            return None
        return sig if self.v(j) == "=>" else None

    def export_list(self, i):
        """[(exported name, local name)], index past the "}"."""
        j = self.close(i)
        out, k = [], i + 1
        while k < j - 1:
            if self.v(k) == "type":
                k += 1
            if self.k(k) in ("id", "str"):
                local = self.v(k) if self.k(k) == "id" else self.v(k)[1:-1]
                exported = local
                if self.v(k + 1) == "as" and self.k(k + 2) in ("id", "str"):
                    exported = self.v(k + 2) if self.k(k + 2) == "id" else self.v(k + 2)[1:-1]
                    k += 2
                out.append((exported, local))
            k += 1
            while k < j - 1 and self.v(k) != ",":
                k += 1
            k += 1
        return out, j

    def module(self, ambient=False):
        exports, locals_, stars, imports, aliases = {}, {}, [], {}, []
        i = 0
        while i < self.n:
            v, kind = self.v(i), self.k(i)
            if kind != "id":
                i = self.statement_end(i + 1) if v not in ("}", ")", "]") else i + 1
                continue
            if v == "import" and self.v(i + 1) != "(":
                i = self.import_decl(i, imports)
                continue
            if v == "export":
                i = self.export_decl(i + 1, exports, locals_, stars, aliases)
                continue
            if v in ("declare", "function", "class", "interface", "type", "const", "let", "var", "enum", "abstract",
                     "async", "namespace", "module") and (v != "type" or self.k(i + 1) == "id"):
                j = i + 1 if v == "declare" else i
                name, d, end = self.declaration(j)
                if name and d is not None:
                    self.merge(exports if ambient else locals_, name, d)
                i = max(end, i + 1)
                continue
            i = self.statement_end(i + 1)
        for d in list(exports.values()) + list(locals_.values()):
            _overloaded(d)
        for exported, local in aliases:
            if local in locals_:
                exports[exported] = locals_[local]
            elif local in exports:                        # export { collect as charge }, collect exported too
                exports[exported] = exports[local]
            elif local in imports:
                spec, name = imports[local]
                exports[exported] = {"kind": "reexport", "from": spec, "name": name, "line": 0}
        return {"exports": exports, "imports": imports, "stars": stars, "locals": locals_}

    @staticmethod
    def merge(table, name, d):
        """Overloads (and a namespace merged with a function) keep every signature."""
        old = table.get(name)
        if old is not None and old["kind"] == "function" and d["kind"] == "function":
            old["sigs"].extend(d["sigs"])
        elif old is None or old["kind"] == "namespace":
            table[name] = d

    def import_decl(self, i, imports):
        """Read an import statement into {local: [specifier, imported name]}; index past it."""
        j = i + 1
        if self.v(j) == "type":
            j += 1
        names, spec = [], None
        while j < self.n:
            v, kind = self.v(j), self.k(j)
            if kind == "str":
                spec = v[1:-1]
                j += 1
                break
            if v == "{":
                end = self.close(j)
                k = j + 1
                while k < end - 1:
                    if self.v(k) == "type":
                        k += 1
                    if self.k(k) in ("id", "str"):
                        orig = self.v(k) if self.k(k) == "id" else self.v(k)[1:-1]
                        local = orig
                        if self.v(k + 1) == "as":
                            local = self.v(k + 2)
                            k += 2
                        names.append((local, orig))
                    k += 1
                    while k < end - 1 and self.v(k) != ",":
                        k += 1
                    k += 1
                j = end
                continue
            if v == "*" and self.v(j + 1) == "as":
                names.append((self.v(j + 2), "*"))
                j += 3
                continue
            if v == "=" and self.v(j + 1) == "require" and self.k(j + 3) == "str":   # import x = require("y")
                spec = self.v(j + 3)[1:-1]
                names.append((self.v(j - 1), "*"))
                j += 5
                break
            if kind == "id" and v not in ("from", "type") and self.v(j + 1) in (",", "from"):
                names.append((v, "default"))
            if v in (";",) or (j > i + 1 and self.new_statement(j)):
                break
            j += 1
        if spec is not None:
            for local, orig in names:
                imports[local] = [spec, orig]
        if self.v(j) in ("assert", "with") and self.v(j + 1) == "{":
            j = self.close(j + 1)
        if self.v(j) == ";":
            j += 1
        return j

    def export_decl(self, i, exports, locals_, stars, aliases):
        v = self.v(i)
        if v == "default":
            i += 1
            if self.v(i) in ("function", "class", "abstract", "async", "interface"):
                _, d, j = self.declaration(i)
                if d is not None:
                    exports["default"] = d
                return max(j, i + 1)
            if self.k(i) == "id" and (self.v(i + 1) in (";", None) or self.new_statement(i + 1)):
                aliases.append(("default", self.v(i)))
                return i + 2 if self.v(i + 1) == ";" else i + 1
            sig = self.arrow(i) if self.source else None
            exports["default"] = {"kind": "variable", "type": {"text": "", "union": None, "members": None, "sig": sig},
                                  "const": True, "line": self.line(i)}
            return self.statement_end(i)
        if v == "=":                                          # export = name
            if self.k(i + 1) == "id":
                aliases.append(("=", self.v(i + 1)))
            return self.statement_end(i + 1)
        if v == "as" and self.v(i + 1) == "namespace":        # export as namespace X (UMD)
            return self.statement_end(i)
        if v == "*":
            j = i + 1
            alias = None
            if self.v(j) == "as":
                alias = self.v(j + 1)
                j += 2
            if self.v(j) == "from" and self.k(j + 1) == "str":
                spec = self.v(j + 1)[1:-1]
                if alias:
                    exports[alias] = {"kind": "reexport", "from": spec, "name": "*", "line": self.line(i)}
                else:
                    stars.append(spec)
                j += 2
            return j + 1 if self.v(j) == ";" else j
        if v == "type" and self.v(i + 1) == "{":
            i += 1
            v = "{"
        if v == "{":
            items, j = self.export_list(i)
            if self.v(j) == "from" and self.k(j + 1) == "str":
                spec = self.v(j + 1)[1:-1]
                for exported, local in items:
                    exports[exported] = {"kind": "reexport", "from": spec, "name": local, "line": self.line(i)}
                j += 2
            else:
                aliases.extend(items)
            return j + 1 if self.v(j) == ";" else j
        if v == "import":                                     # export import A = B.C
            return self.statement_end(i)
        j = i + 1 if v == "declare" else i
        name, d, end = self.declaration(j)
        if name and d is not None:
            self.merge(exports, name, d)
            if d["kind"] == "variable" and self.v(end - 1) != ";":
                pass
        return max(end, i + 1)


def _overloaded(d):
    """A function or method declared by overloads (source): its implementation's signature, the
    one with a body, cannot be called from outside, so it is left out."""
    sigs = d.get("sigs") or []
    declared = [s for s in sigs if not s.get("implementation")]
    if declared and len(declared) < len(sigs):
        d["sigs"] = declared


def read(text, source=False):
    """The module a declaration file (or, with source, a .ts file) declares: {"exports", "imports",
    "stars", "locals"}. Never raises: what it cannot read is left out."""
    return read_tokens(tokens(text, source), source)


def read_tokens(toks, source=False):
    """read() from tokens already made."""
    try:
        return _Reader(toks, source).module()
    except (IndexError, TypeError, RecursionError):
        return {"exports": {}, "imports": {}, "stars": []}


# ------------------------------------------------------------------------------ comparing
ANY = ["any"]
_NULLISH = ("undefined", "null")
_PRIMITIVES = {"number": "number", "string": "string", "boolean": "boolean", "bigint": "bigint", "true": "boolean",
               "false": "boolean"}
_NUMBER = re.compile(r"-?\s*(?:0[xXbBoO][0-9a-fA-F_]+|\d[\d_]*(?:\.[\d_]*)?(?:[eE][+-]?\d+)?|\.\d[\d_]*"
                     r"(?:[eE][+-]?\d+)?)(n?)")


def _member(name):
    return ["member", name]


def parts(text):
    """A type's parts, from its text: the members of a union, else the type alone."""
    toks = tokens(text or "")
    info = _Reader(toks, False).type_info(0, len(toks))
    return info["union"] or [info["text"]]


def _kind_of(text):
    """The one kind of value a type allows, from its text: "number", "string", "boolean" or
    "bigint" for a primitive, a literal of one, or a union of those; None for anything else (an
    alias, an object, a union of kinds, null)."""
    return _kind_of_parts(parts(text))


def _kind_of_parts(found):
    kinds = set()
    for part in found:
        m = _NUMBER.fullmatch(part)
        if part in _PRIMITIVES:
            kinds.add(_PRIMITIVES[part])
        elif m:
            kinds.add("bigint" if m.group(1) else "number")
        elif len(part) >= 2 and part[0] in "'\"`" and part[-1] == part[0]:
            kinds.add("string")
        else:
            return None
    return kinds.pop() if len(kinds) == 1 else None


def accepts(text, kind):
    """Whether a type, from its text, takes a value of `kind` (a kind, "undefined" or "null"):
    one with no type written does, any and unknown do, as does a union with a part of that kind
    (void for undefined); an alias or an object type is taken not to."""
    if not text:
        return True
    for part in parts(text):
        if part in ("any", "unknown") or part == kind or (kind == "undefined" and part == "void"):
            return True
        if kind not in _NULLISH and part in ("{ }", "Object"):
            return True
    return False


class _Found:
    """What one comparison found: {reason: verdict}, in the order found, and for each breaking
    reason the uses it can break, as conditions ``tsimports`` reads ({reason: [condition]}):

    * ``["any"]``: every use;
    * ``["member", m]``: a use in a file that names ``m`` (a method or property of a class or
      an interface, an enum member, a namespace's export);
    * ``["at", m, condition]``: a use in a file that names ``m`` where a call of ``.m(...)``
      meets the condition (one for a call, below), or that has no such call to tell by;
    * ``["args_at_least", n]``: a call that passes ``n`` arguments or more;
    * ``["args_between", low, high]``: a call that passes from ``low`` to ``high`` arguments
      (``high`` None: no end);
    * ``["operand", kind]``: a call whose result meets arithmetic or a comparison that only
      ``kind`` ("number" or "bigint") takes, or ``===`` (``!==``, ``==``, ``!=``) with a literal
      of ``kind``;
    * ``["result_member"]``: a call whose result is used through a member most kinds of value
      lack (``f().length``); ``["result_member", "all"]``: through any member, or an index,
      without ``?.`` (``f().toString()``, ``f()[0]``);
    * ``["passed_on", kind]``: a call whose result goes on unchanged to where a value of
      ``kind`` may not be taken: returned (``return f()``, ``=> f()``), given a declared type
      that does not take it (``const n: number = f()``), or passed to a function of the same
      file whose parameter there does not take it.

    A use that is not a call (the function passed on, or named in a type) meets every condition
    about calls: what it does is not known.
    """

    def __init__(self):
        self.found, self.breaks = {}, {}

    @property
    def verdict(self):
        return worst(*self.found.values())

    @property
    def reasons(self):
        return list(self.found)

    def add(self, verdict, reason, *conditions):
        self.found[reason] = worst(self.found.get(reason, NONE), verdict)
        if verdict == BREAKING:
            known = self.breaks.setdefault(reason, [])
            for c in conditions or (ANY,):
                if c not in known:
                    known.append(c)
        return self

    def take(self, other, prefix="", member=None):
        """Add another comparison's findings, each reason after `prefix`; with `member`, they are
        about that member of the export: its uses are the files that name it, and a condition
        about calls is met where the file calls it (.member(...))."""
        for reason, verdict in other.found.items():
            conditions = other.breaks.get(reason, ())
            if member is not None:
                conditions = [_member(member) if c == ANY else ["at", member, c] for c in conditions or (ANY,)]
            self.add(verdict, prefix + reason, *conditions)
        return self


def _param_type_change(name, old, new, as_input=True):
    """(verdict, reason) of a parameter's (or property's) type change."""
    if not old["text"] or not new["text"] or old["text"] == new["text"]:
        return NONE, ""
    ou, nu = old.get("union"), new.get("union")
    if ou and nu and set(nu) < set(ou):
        return REVIEW, f"{name}: type narrowed"
    if ou and nu and set(nu) > set(ou) or (ou and not nu and new["text"] in ou):
        return (COMPATIBLE if as_input else REVIEW), f"{name}: type widened" if ou and nu else f"{name}: type narrowed"
    if nu and old["text"] in nu:
        return (COMPATIBLE if as_input else REVIEW), f"{name}: type widened"
    was, now = _kind_of(old["text"]), _kind_of(new["text"])
    if was and now and was != now:                       # "EUR" passed where a number is wanted
        return (BREAKING if as_input else REVIEW), f"{name}: type changed from {was} to {now}"
    return REVIEW, f"{name}: type changed"


def _named(params):
    """Whether a parameter list's names tell its parameters apart: each a plain name, once."""
    names = [p["name"] for p in params]
    return all(_ID.fullmatch(n or "") for n in names) and len(set(names)) == len(names)


def _pairs(po, pn):
    """{old index: new index} of the parameters both lists have. Calls pass arguments by
    position, so names only say which parameter is which: a name kept is the same parameter,
    wherever it is now, and one renamed in place (the same position, neither name on the
    other side) is too. Where names cannot tell them apart, parameters pair by position."""
    if not (_named(po) and _named(pn)):
        return {k: k for k in range(min(len(po), len(pn)))}
    names_o, names_n = [p["name"] for p in po], [p["name"] for p in pn]
    pairs = {k: names_n.index(n) for k, n in enumerate(names_o) if n in names_n}
    for k in range(min(len(po), len(pn))):
        if k not in pairs and k not in pairs.values() and names_o[k] not in names_n and names_n[k] not in names_o:
            pairs[k] = k
    return pairs


def _params(old, new, owner=""):
    """What changed between two parameter lists (a _Found). A parameter that moved breaks the
    calls that pass it, whatever its type: the arguments go where they went before."""
    pre = f"{owner}: " if owner else ""
    po = [p for p in old if p["name"] != "this"]
    pn = [p for p in new if p["name"] != "this"]
    found = _Found()

    def add(v, r, *conditions):
        found.add(v, pre + r, *conditions)
    pairs = _pairs(po, pn)
    order = [pairs[k] for k in sorted(pairs)]
    if order != sorted(order):
        add(BREAKING, "parameters reordered")
    before = {j for j in range(len(pn)) if j not in pairs.values() and any(i > j for i in pairs.values())}
    for j in sorted(before):
        add(BREAKING, f"parameter {pn[j]['name']} placed before existing ones")
    for k, p in enumerate(po):
        q = pn[pairs[k]] if k in pairs else None
        if q is None:
            add(BREAKING, f"{'rest ' if p['rest'] else ''}parameter {p['name']} removed")
            continue
        if p["rest"] and not q["rest"]:
            add(BREAKING, f"rest parameter {p['name']} removed")
            continue
        if q["rest"] and not p["rest"]:
            was, now = p["type"]["text"], q["type"]["text"]
            if was and was == now:                       # f(prices) passes the array where a price goes
                add(BREAKING, f"parameter {p['name']} made a rest parameter", ["args_at_least", pairs[k] + 1])
            elif was and was == _element(now):           # f(price) still passes one
                add(COMPATIBLE, f"parameter {p['name']} became rest parameter {q['name']}")
            else:
                add(REVIEW, f"parameter {p['name']} became rest parameter {q['name']}")
            continue
        if p["optional"] and not q["optional"] and not q["rest"]:
            add(BREAKING, f"parameter {q['name']} made required")
        elif q["optional"] and not p["optional"]:
            add(COMPATIBLE, f"parameter {q['name']} made optional")
        v, r = _param_type_change(f"parameter {q['name']}", p["type"], q["type"])
        if r:
            add(v, r, ["args_at_least", pairs[k] + 1])
    for j, q in enumerate(pn):
        if j in pairs.values() or j in before:
            continue
        if q["rest"]:
            add(COMPATIBLE, f"rest parameter {q['name']} added")
        elif q["optional"]:
            add(COMPATIBLE, f"optional parameter {q['name']} added")
        else:
            add(BREAKING, f"required parameter {q['name']} added")
    return found


def _element(text):
    """The type of an array's elements, from the array type's text ("T[]", "Array<T>"), or ""."""
    if text.endswith("[]"):
        return text[:-2]
    if text.startswith("Array<") and text.endswith(">"):
        return text[6:-1]
    return ""


def _promise(found):
    return any(p == "Promise" or p.startswith("Promise<") for p in found)


def _returns(found, pre, old, new):
    """Add what a changed return type does to the calls (a _Found): breaking where what a call
    gets now breaks what it does with the result, else for review."""
    po, pn = parts(old), parts(new)
    if set(po) == set(pn):                               # a union's members in another order
        return
    if _promise(pn) and not _promise(po):                # made async: whatever a call did with it, it waits for nothing
        found.add(BREAKING, pre + "return type changed to a Promise", ANY)
        return
    core_o, core_n = [p for p in po if p not in _NULLISH], [p for p in pn if p not in _NULLISH]
    was, now = _kind_of_parts(core_o), _kind_of_parts(core_n)
    gained = [p for p in _NULLISH if p in pn and p not in po]
    if was and now and was != now:                       # number to string: f() * 2 breaks, `${f()}` does not
        found.add(BREAKING, pre + f"return type changed from {was} to {now}", ["operand", was], ["result_member"],
                  ["passed_on", now])
    elif gained and core_o and set(core_o) == set(core_n):    # f() * 2 and f().x break, `${f()}` and f()?.x do not
        found.add(BREAKING, pre + f"return type may now be {' or '.join(gained)}",
                  *([["operand", was]] if was in ("number", "bigint") else []), ["result_member", "all"],
                  ["passed_on", gained[0]])
    else:
        found.add(REVIEW, pre + "return type changed")


def _signature(old, new, owner=""):
    pre = f"{owner}: " if owner else ""
    found = _params(old["params"], new["params"], owner)
    if old["ret"] and new["ret"] and old["ret"] != new["ret"]:
        _returns(found, pre, old["ret"], new["ret"])
    if old.get("tparams", "") != new.get("tparams", ""):
        found.add(REVIEW, pre + "type parameters changed")
    return found


def _arity(sig):
    """["args_between", low, high]: how many arguments a call of this signature can pass."""
    params = [p for p in sig["params"] if p["name"] != "this"]
    low = sum(1 for p in params if not p["optional"] and not p["rest"])
    return ["args_between", low, None if any(p["rest"] for p in params) else len(params)]


def _sig_text(sig):
    params = ", ".join(("..." if p["rest"] else "") + p["name"] + ("?" if p["optional"] else "")
                       + (f": {p['type']['text']}" if p["type"]["text"] else "") for p in sig["params"])
    return f"{sig.get('tparams', '')}({params})" + (f": {sig['ret']}" if sig["ret"] else "")


def _signatures(old, new, owner=""):
    """Overloads: identical signatures match first; each other old signature against the new
    one it fares best with. An old overload left without one was removed, which breaks the
    calls that pass as many arguments as it took; a new one is compatible."""
    pre = f"{owner}: " if owner else ""
    found = _Found()
    if not old and not new:
        return found
    if not new:
        return found.add(BREAKING, pre + "no longer callable")
    keys_old, keys_new = {_sig_text(s) for s in old}, {_sig_text(s) for s in new}
    old_left = [s for s in old if _sig_text(s) not in keys_new]
    new_left = [s for s in new if _sig_text(s) not in keys_old]

    def fares(o, n):
        f = _signature(o, n, owner)
        return _RANK[f.verdict], len(f.found)
    for o in old_left:
        if not new_left:
            found.add(BREAKING, f"{pre}overload {_sig_text(o)} removed", _arity(o))
            continue
        best = min(new_left, key=lambda n: fares(o, n))
        new_left.remove(best)
        found.take(_signature(o, best, owner))
    for n in new_left:
        found.add(COMPATIBLE, f"{pre}overload {_sig_text(n)} added")
    return found


def _members(old, new, is_input, owner, cls=False):
    """What changed between two sets of members (a _Found). A breaking change to one member
    breaks the uses in the files that name it; a required property added to an input, or made
    required there, breaks every use: a file that builds one need not name it."""
    found = _Found()
    add = found.add
    for name in sorted(set(old) - set(new)):
        what = "method" if old[name]["kind"] == "method" else "property"
        add(BREAKING, f"{what} {owner}.{name} removed", _member(name))
    for name in sorted(set(new) - set(old)):
        m = new[name]
        what = "method" if m["kind"] == "method" else "property"
        if m["optional"] or cls:
            add(COMPATIBLE, f"{'optional ' if m['optional'] else ''}{what} {owner}.{name} added")
        elif is_input:
            add(BREAKING, f"required {what} {owner}.{name} added")
        else:
            add(REVIEW, f"required {what} {owner}.{name} added")
    for name in sorted(set(old) & set(new)):
        a, b = old[name], new[name]
        label = f"{owner}.{name}"
        if a["kind"] != b["kind"]:
            sa, sb = _member_sigs(a), _member_sigs(b)
            if sa and sb:                                # a method and a property of a function type
                found.take(_signatures(sa, sb, label), member=name)
            elif (b if sa else a)["type"] and (b if sa else a)["type"].get("text"):    # .balance() on a getter
                add(BREAKING, f"{label} changed from a {a['kind']} to a {b['kind']}", _member(name))
            else:                                        # what the property holds is not written
                add(REVIEW, f"{label} changed from a {a['kind']} to a {b['kind']}")
            continue
        if a["kind"] == "method":
            found.take(_signatures(a["sigs"], b["sigs"], label), member=name)
            if a["optional"] != b["optional"]:
                add(REVIEW, f"{label} made {'optional' if b['optional'] else 'required'}")
            continue
        if a["optional"] and not b["optional"]:
            add(BREAKING if is_input else (COMPATIBLE if cls else REVIEW), f"property {label} made required")
        elif b["optional"] and not a["optional"]:
            add(COMPATIBLE if is_input and not cls else REVIEW, f"property {label} made optional")
        if b["readonly"] and not a["readonly"]:
            add(REVIEW, f"property {label} made read-only")
        sa, sb = (a["type"] or {}).get("sig"), (b["type"] or {}).get("sig")
        if sa and sb:
            found.take(_signature(sa, sb, label), member=name)
            continue
        v, r = _param_type_change(f"property {label}", a["type"] or {"text": ""}, b["type"] or {"text": ""},
                                  as_input=is_input)
        if r:
            add(v, r, _member(name))
    return found


def _member_sigs(m):
    """The signatures a member can be called with: a method's, or a property's of a function type."""
    if m["kind"] == "method":
        return m["sigs"]
    sig = (m["type"] or {}).get("sig")
    return [sig] if sig else []


def signatures(d):
    """The signatures an export can be called with (a function, or a variable or type of a
    function type), else None."""
    return _callable(d)


def _callable(d):
    if d["kind"] == "function":
        return d["sigs"]
    if d["kind"] in ("variable", "type") and (d["type"] or {}).get("sig"):
        return [d["type"]["sig"]]
    return None


def shape(d):
    """The members of an interface or an object type, else None."""
    if d["kind"] == "interface":
        return d["members"]
    if d["kind"] == "type" and d["type"].get("members") is not None:
        return d["type"]["members"]
    return None


def compare_export(name, old, new, is_input=False):
    """What changed in one export (a _Found)."""
    oc, nc = _callable(old), _callable(new)
    if oc is not None and nc is not None:
        return _signatures(oc, nc)
    os_, ns = shape(old), shape(new)
    if os_ is not None and ns is not None:
        found = _members(os_, ns, is_input, name)
        if old.get("tparams", "") != new.get("tparams", ""):
            found.add(REVIEW, "type parameters changed")
        if old["kind"] == "interface" and new["kind"] == "interface" and old["extends"] != new["extends"]:
            found.add(REVIEW, "extends changed")
        return found
    found = _Found()
    if old["kind"] != new["kind"]:
        return found.add(REVIEW, f"changed from a {old['kind']} to a {new['kind']}")
    kind = old["kind"]
    if kind == "class":
        if new["abstract"] and not old["abstract"]:
            found.add(BREAKING, "made abstract")
        found.take(_signatures(old["ctor"] or [{"params": [], "ret": "", "tparams": ""}],
                               new["ctor"] or [{"params": [], "ret": "", "tparams": ""}], "constructor"))
        found.take(_members(old["members"], new["members"], False, name, cls=True))
        if old["extends"] != new["extends"]:
            found.add(REVIEW, "base class changed")
        if old.get("tparams", "") != new.get("tparams", ""):
            found.add(REVIEW, "type parameters changed")
        return found
    if kind == "enum":
        for m in sorted(set(old["members"]) - set(new["members"])):
            found.add(BREAKING, f"member {m} removed", _member(m))
        for m in sorted(set(new["members"]) - set(old["members"])):
            found.add(COMPATIBLE, f"member {m} added")
        return found
    if kind == "namespace":
        for sub in sorted(set(old["exports"]) | set(new["exports"])):
            a, b = old["exports"].get(sub), new["exports"].get(sub)
            if a is None:
                found.add(COMPATIBLE, f"{sub} added")
            elif b is None:
                found.add(BREAKING, f"{sub} removed", _member(sub))
            else:
                found.take(compare_export(f"{name}.{sub}", a, b), prefix=f"{sub}: ", member=sub)
        return found
    if kind == "reexport":
        if (old["from"], old["name"]) != (new["from"], new["name"]):
            found.add(REVIEW, "re-exported from elsewhere")
        return found
    if kind in ("type", "variable"):
        v, r = _param_type_change("type", old["type"], new["type"], as_input=False)
        if r:
            found.add(v, r)
        if old.get("tparams", "") != new.get("tparams", ""):
            found.add(REVIEW, "type parameters changed")
    return found


def inputs(module):
    """The names of a module's exported interfaces and object types used as an input: named in
    the type of a parameter of one of its exported functions, methods or constructors."""
    names = set()

    def from_type(t):
        if t and t.get("text"):
            names.update(_ID.findall(t["text"]))

    def from_sigs(sigs):
        for s in sigs or ():
            for p in s["params"]:
                from_type(p["type"])
    for d in module["exports"].values():
        from_sigs(_callable(d))
        if d["kind"] == "class":
            from_sigs(d["ctor"])
            for m in d["members"].values():
                from_sigs(m["sigs"])
        if shape(d):
            for m in shape(d).values():
                from_sigs(m["sigs"])
    return names


def taking(module, broken):
    """[(export, reason, conditions)]: what breaking changes to interfaces and object types do to
    the exported functions, constructors and methods of `module` that take one. `broken`:
    {a name the module knows the type by: {breaking reason: [condition]}}. A caller passes an
    object of the type without naming it, so a function taking it is changed too, for each
    parameter: a required property added breaks its calls; a property removed, those in the
    files that name it."""
    out = []
    for name, d in sorted(module["exports"].items()):
        sigs = [(None, "", s) for s in _callable(d) or ()]
        if d["kind"] == "class":
            sigs += [(None, "constructor: ", s) for s in d["ctor"]]
            sigs += [(m, f"{name}.{m}: ", s) for m, member in sorted(d["members"].items()) for s in member["sigs"]]
        for member, pre, sig in sigs:
            for p in sig["params"]:
                for ident in sorted(set(_ID.findall(p["type"]["text"] or "")) - {name}):
                    for reason, conditions in (broken.get(ident) or {}).items():
                        if member is not None:
                            conditions = [_member(member) if c == ANY else ["at", member, c] for c in conditions]
                        out.append((name, f"{pre}parameter {p['name']}: {reason}", conditions))
    return out


def compare(old, new, used_as_input=frozenset()):
    """[(export name, kind, verdict, reasons, breaks)] between two versions of one module (from
    read); kind is "added", "removed" or "modified", and breaks says which uses each breaking
    reason breaks ({reason: [condition]}, see _Found). An export not in `used_as_input` (beyond
    the module's own inputs) is not taken as an input."""
    found = set(used_as_input) | inputs(old) | inputs(new)
    out = []
    oe, ne = old["exports"], new["exports"]
    for name in sorted(set(oe) - set(ne)):
        out.append((name, "removed", BREAKING, ["export removed"], {"export removed": [ANY]}))
    for name in sorted(set(ne) - set(oe)):
        out.append((name, "added", COMPATIBLE, ["export added"], {}))
    for name in sorted(set(oe) & set(ne)):
        f = compare_export(name, oe[name], ne[name], is_input=name in found)
        if f.found:
            out.append((name, "modified", f.verdict, f.reasons, f.breaks))
    if sorted(old.get("stars", [])) != sorted(new.get("stars", [])):
        gone = [f"export * from {s} removed" for s in sorted(set(old.get("stars", [])) - set(new.get("stars", [])))]
        if gone:
            out.append(("*", "modified", BREAKING, gone, {r: [ANY] for r in gone}))
    return out
