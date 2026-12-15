"""TypeScript imports in one copy of the code: which file a specifier names, through relative
paths and a tsconfig's ``baseUrl`` and ``paths`` aliases, and which files use an export of a
module, with the lines they use it on.

A use needs import evidence: the file imports the module (directly, or through re-exports, at
most ``MAX_HOPS`` of them), and names what it imported outside the import itself (a named or
default import by its local name, a namespace import as ``ns.name``). Which of those are calls,
and what they pass, is not resolved: uses are heuristic. A change can say which uses it breaks
(``dts``): then a use counts only where it meets one of its conditions, read from the tokens
around it: a change to one method of a class counts only in a file that names that method, a
return type that now holds a string only where the call's result meets arithmetic
(``total(p) * 1.2``), ``=== 0``, or goes on unchanged to where a string is not taken
(``return total(p)``, ``const n: number = total(p)``, a function of the same file taking a
number there), and a parameter whose type changed only where a call passes it. An export
removed also breaks the files that re-export it by name (``export { total } from "./cart"``).

tsconfig files are read leniently (comments and trailing commas allowed) and their ``extends``
chain is followed through relative paths; a package's config (``"@scope/base"``) is not read.
``paths`` are relative to ``baseUrl`` when one is set, else to the tsconfig that sets them; the
pattern with the longest prefix before its ``*`` wins, as the compiler does.
"""
import json
import os
import posixpath
import re

from orchestraty.livemap import dts

TS_EXTS = (".ts", ".tsx", ".mts", ".cts")
JS_EXTS = (".js", ".jsx", ".mjs", ".cjs")
CODE_EXTS = TS_EXTS + JS_EXTS
TRY = (".ts", ".tsx", ".d.ts", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
JS_TO_TS = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}
MAX_HOPS = 3
MAX_EXTENDS = 8
_ARITHMETIC = {"-", "*", "/", "%"}                 # "**" is two "*"; a "+" takes a string too
_COMPARE = {"<", ">"}                              # with a number: "<=" is "<", "="
_NUMERIC = ("number", "bigint")
_COMMON = {"toString", "valueOf", "toLocaleString"}    # members every primitive has
FILE_WIDE = ("member", "at")                       # conditions on the file, not on one use of it
_COMMENT = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', re.S)
_TRAILING_COMMA = re.compile(r'"(?:\\.|[^"\\])*"|,(\s*[}\]])', re.S)


def is_typescript(path):
    return path.endswith(TS_EXTS) and not path.endswith((".d.ts", ".d.mts", ".d.cts"))


def lenient_json(text):
    """A tsconfig's JSON: comments and trailing commas allowed. None when it does not parse."""
    text = _COMMENT.sub(lambda m: m.group(0) if m.group(0).startswith('"') else "", text)
    text = _TRAILING_COMMA.sub(lambda m: m.group(0) if m.group(0).startswith('"') else m.group(1), text)
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


class TsConfig:
    """The module resolution settings of one tsconfig.json (its extends chain merged): its
    folder, baseUrl and paths, as posix paths inside the copy of the code."""

    def __init__(self, path, read):
        """`path`: the tsconfig's posix path in the copy; `read(path)`: its text, or None."""
        self.path = path
        self.folder = posixpath.dirname(path)
        self.base_url = None            # posix folder, or None
        self.paths = []                 # [(pattern, [target folder-relative patterns], folder they are relative to)]
        self.options = {}               # compilerOptions, the extends chain merged
        self.ok = False
        self._load(path, read, 0, set())

    def _load(self, path, read, depth, seen):
        if depth > MAX_EXTENDS or path in seen:
            return
        seen.add(path)
        text = read(path)
        data = lenient_json(text) if text is not None else None
        if data is None:
            return
        self.ok = True
        folder = posixpath.dirname(path)
        parents = data.get("extends")
        for parent in [parents] if isinstance(parents, str) else parents if isinstance(parents, list) else []:
            if isinstance(parent, str) and parent.startswith("."):
                target = posixpath.normpath(posixpath.join(folder, parent))
                if not target.endswith(".json"):
                    target += ".json"
                self._load(target, read, depth + 1, seen)      # the parent first: this file overrides it
        options = data.get("compilerOptions")
        if not isinstance(options, dict):
            return
        self.options.update(options)
        if isinstance(options.get("baseUrl"), str):
            self.base_url = posixpath.normpath(posixpath.join(folder, options["baseUrl"]))
        if isinstance(options.get("paths"), dict):
            self.paths = [(pattern, [t for t in targets if isinstance(t, str)], folder)
                          for pattern, targets in options["paths"].items() if isinstance(targets, list)]

    def targets(self, spec):
        """The candidate paths (without extension) an alias gives `spec`, best match first."""
        best, out = None, []
        for pattern, targets, folder in self.paths:
            if "*" in pattern:
                head, _, tail = pattern.partition("*")
                if spec.startswith(head) and spec.endswith(tail) and len(spec) >= len(head) + len(tail):
                    star = spec[len(head):len(spec) - len(tail)]
                    if best is None or len(head) > best[0]:
                        best = (len(head), [(t.replace("*", star), folder) for t in targets])
            elif pattern == spec:
                best = (len(pattern) + 1, [(t, folder) for t in targets])
                break
        if best is not None:
            root = self.base_url if self.base_url is not None else None
            for target, folder in best[1]:
                out.append(posixpath.normpath(posixpath.join(root if root is not None else folder, target)))
        if self.base_url is not None:
            out.append(posixpath.normpath(posixpath.join(self.base_url, spec)))
        return out


class Resolver:
    """Specifiers to files, in one copy of the code: `files` is the set of its posix paths and
    `read(path)` gives a file's text (for its tsconfigs)."""

    def __init__(self, files, read):
        self.files = files
        self.read = read
        self._configs = {}

    def config_for(self, path):
        """The nearest tsconfig.json at or above a file's folder, or None."""
        folder = posixpath.dirname(path)
        while True:
            candidate = posixpath.join(folder, "tsconfig.json") if folder else "tsconfig.json"
            if candidate not in self._configs:
                text = self.read(candidate)
                self._configs[candidate] = TsConfig(candidate, self.read) if text is not None else None
            if self._configs[candidate] is not None:
                return self._configs[candidate]
            if not folder:
                return None
            folder = posixpath.dirname(folder)

    def file(self, candidate):
        """The file a candidate path names: as written, its .js mapped to .ts, with an extension
        added, or as a folder's index."""
        stem, ext = posixpath.splitext(candidate)
        options = []
        if ext in TRY:
            options.append(candidate)
            options += [stem + e for e in JS_TO_TS.get(ext, ())]
        options += [candidate + e for e in TRY] + [candidate + "/index" + e for e in TRY]
        for path in options:
            if path in self.files:
                return path
        return None

    def resolve(self, importer, spec):
        """The file in this copy that `spec`, imported from `importer`, names, or None (a package,
        or nothing that exists)."""
        if not spec:
            return None
        if spec.startswith("."):
            return self.file(posixpath.normpath(posixpath.join(posixpath.dirname(importer), spec)))
        config = self.config_for(importer)
        if config is None:
            return None
        for candidate in config.targets(spec):
            found = self.file(candidate)
            if found:
                return found
        return None


def _skip_import(toks, k):
    """Past an import statement, or an export list or "export *" (re-exports name no use)."""
    n = len(toks)
    j = k + 1
    if toks[k][1] == "export":
        if toks[j][1] == "type":
            j += 1
        if toks[j][1] == "{":
            depth = 0
            while j < n:
                depth += {"{": 1, "}": -1}.get(toks[j][1], 0)
                j += 1
                if depth == 0:
                    break
            if j < n and toks[j][1] == "from":
                j += 2
            return j
    while j < n and toks[j][0] != "str" and toks[j][1] != ";":
        j += 1
    return j + 1


def _substitutions(template, line):
    """The tokens of a template literal's ${...} expressions, on the lines they are on."""
    out, j, n = [], 1, len(template)
    while j < n - 1:
        c = template[j]
        if c == "\\":
            j += 2
        elif c == "$" and template[j + 1] == "{":
            end = dts._expression_end(template, j + 2)
            first = line + template.count("\n", 0, j + 2)
            out += [(kind, v, first + at - 1) for kind, v, at in dts.tokens(template[j + 2:end - 1], source=True)]
            j = end
        else:
            j += 1
    return out


def _with_substitutions(toks):
    """The tokens, each template literal followed by the tokens of its ${...} expressions, each
    closed by a ";" so that nothing after the literal reads as an operand of what is inside."""
    out = []
    for tok in toks:
        out.append(tok)
        if tok[0] == "str" and tok[1].startswith("`") and "${" in tok[1]:
            inner = _with_substitutions(_substitutions(tok[1], tok[2]))
            out += inner + [("p", ";", inner[-1][2])] if inner else []
    return out


def _occurrences(toks, local, member=None):
    """The indexes in `toks` (template literals' expressions put in) where a local name is used,
    outside strings, comments and import or re-export statements: `local`, or with `member`, the
    member's own token in `local.member`."""
    out, k, n = [], 0, len(toks)
    while k < n:
        kind, v, _line = toks[k]
        if kind == "id" and ((v == "import" and k + 1 < n and toks[k + 1][1] not in ("(", "."))
                             or (v == "export" and k + 1 < n and toks[k + 1][1] in ("{", "*", "type")
                                 and (toks[k + 1][1] != "type" or (k + 2 < n and toks[k + 2][1] == "{")))):
            k = _skip_import(toks, k)
            continue
        if kind == "id" and v == local and not (k > 0 and toks[k - 1][1] in (".", "?.")):
            if member is None:
                out.append(k)
            elif k + 2 < n and toks[k + 1][1] in (".", "?.") and toks[k + 2][1] == member:
                out.append(k + 2)
        k += 1
    return out


def local_uses(toks, local, member=None):
    """The lines where a local name is used (outside strings, comments and import or re-export
    statements, and inside a template literal's ${...} expressions): `local`, or with `member`,
    `local.member`."""
    toks = _with_substitutions(toks)
    return sorted({toks[k][2] for k in _occurrences(toks, local, member)})


def names(toks):
    """The names a file's code holds: its identifiers, and the text of its strings (obj["post"])."""
    return {v if kind == "id" else v[1:-1] for kind, v, _line in toks if kind in ("id", "str")}


def _close(toks, i):
    """The index of the bracket matching the one at i."""
    depth = 0
    for j in range(i, len(toks)):
        if toks[j][0] == "p" and toks[j][1] in ("(", "[", "{"):
            depth += 1
        elif toks[j][0] == "p" and toks[j][1] in (")", "]", "}"):
            depth -= 1
            if depth == 0:
                return j
    return len(toks) - 1


def _call(toks, k):
    """(index of "(", index of its ")") when the name at k is called: k(...) or k<T>(...)."""
    n, j = len(toks), k + 1
    if j < n and toks[j][:2] == ("p", "<"):
        depth = 0
        while j < n and not (toks[j][0] == "p" and toks[j][1] in (";", "{", "}")):
            depth += {"<": 1, ">": -1}.get(toks[j][1], 0) if toks[j][0] == "p" else 0
            j += 1
            if depth == 0:
                break
    if j < n and toks[j][:2] == ("p", "("):
        return j, _close(toks, j)
    return None


def _arguments(toks, start, end):
    """How many arguments the call between the parentheses at start and end passes; None when
    one is spread (...args), which can be any number."""
    count, depth, empty = 0, 0, True
    for kind, v, _line in toks[start + 1:end]:
        punct = v if kind == "p" else None
        if depth == 0 and punct == ",":
            count, empty = count + (0 if empty else 1), True
            continue
        if depth == 0 and punct == "..." and empty:
            return None
        depth += 1 if punct in ("(", "[", "{") else -1 if punct in (")", "]", "}") else 0
        empty = False
    return count + (0 if empty else 1)


def _literal(tok, kind):
    """Whether a token is a literal of `kind`: 1 (number), 1n (bigint), "a" (string), true (boolean)."""
    if tok[0] == "num":
        return kind == ("bigint" if tok[1].endswith("n") else "number")
    if tok[0] == "str":
        return kind == "string"
    return kind == "boolean" and tok[:2] in (("id", "true"), ("id", "false"))


def _equal_after(toks, i):
    """The index of what an equality operator at i (==, ===, != or !==) compares with, or None."""
    n = len(toks)
    if i + 1 < n and toks[i][:2] == ("p", "!") and toks[i + 1][:2] == ("p", "="):
        j = i + 2
    elif i + 1 < n and toks[i][:2] == ("p", "=") and toks[i + 1][:2] == ("p", "="):
        j = i + 2
    else:
        return None
    if j < n and toks[j][:2] == ("p", "="):
        j += 1
    return j if j < n else None


def _equal_before(toks, first):
    """The index of what an equality operator just before `first` compares with, or None."""
    j = first - 1
    if j >= 2 and toks[j][:2] == ("p", "=") and toks[j - 1][:2] in (("p", "="), ("p", "!")):
        j -= 2 if toks[j - 1][1] == "!" else 1
        if toks[j][:2] == ("p", "=") and toks[j + 1][:2] == ("p", "="):
            j -= 1
            if j >= 0 and toks[j][:2] in (("p", "="), ("p", "!")):
                j -= 1
        return j if j >= 0 else None
    return None


def _operand(toks, first, end, kind="number"):
    """Whether the result of the call from `first` (its name, or its namespace's) to the ")" at
    `end` meets what only a value of `kind` takes: ===, !==, == or != with a literal of `kind`
    on the other side, and for a number (or bigint), arithmetic or a comparison: a "-", "*", "/"
    or "%" on either side (and -=, *=), a "+" with a number on the other side, or "<", ">" with
    a number. A unary minus is not counted: it takes a string too."""
    n = len(toks)
    other = _equal_after(toks, end + 1)
    if other is None:
        other = _equal_before(toks, first)
    if other is not None:
        if toks[other][:2] == ("p", "-") and other + 1 < n:              # === -1
            other += 1
        return _literal(toks[other], kind)
    if kind not in _NUMERIC:
        return False
    after = end + 1
    while after < n and toks[after][:2] == ("p", "!"):                  # a non-null assertion
        after += 1
    nxt = toks[after][1] if after < n and toks[after][0] == "p" else None
    if nxt in (".", "?.", "[", "("):
        return False                                                   # what is used is a part of the result
    beyond = after + 2 if after + 1 < n and toks[after + 1][:2] == ("p", "=") else after + 1
    if nxt in _ARITHMETIC or (nxt in _COMPARE | {"+"} and beyond < n and toks[beyond][0] == "num"):
        return True
    prev = toks[first - 1] if first > 0 and toks[first - 1][0] == "p" else None
    before = toks[first - 2] if first > 1 else None
    if prev is None or before is None:
        return False
    if prev[1] == "=" and before[:2] in {("p", op) for op in _ARITHMETIC}:     # x -= f()
        return True
    if prev[1] == "=" and before[:2] in (("p", "<"), ("p", ">")):            # 1 <= f()
        prev, before = before, toks[first - 3] if first > 2 else None
    if before is None:
        return False
    ends_operand = before[0] in ("id", "num", "str") or before[:2] in (("p", ")"), ("p", "]"))
    if prev[1] in _ARITHMETIC:
        return ends_operand and before[1] not in ("return", "typeof", "case", "in", "of", "void", "await", "yield")
    return prev[1] in _COMPARE | {"+"} and before[0] == "num"


def _result_member(toks, end, every=False):
    """Whether the call's result (its ")" at `end`) is used through a member most kinds of
    value lack: f().length, f()?.toFixed(2). With `every`, through any member or an index, but
    not ?. or after a "!": what a value that may be undefined breaks."""
    n, after = len(toks), end + 1
    if every:
        return after < n and toks[after][:2] in (("p", "."), ("p", "["))
    while after < n and toks[after][:2] == ("p", "!"):
        after += 1
    return (after + 1 < n and toks[after][0] == "p" and toks[after][1] in (".", "?.")
            and toks[after + 1][0] == "id" and toks[after + 1][1] not in _COMMON)


def _declared(toks, eq):
    """The text of the type declared for what the "=" at `eq` gives a value (const n: number =,
    with " | undefined" when it is optional: total?: number =), or None when none is written
    there: on its line, or within brackets that close on it."""
    j, depth = eq - 1, 0
    while j > max(0, eq - 64):
        kind, v, line = toks[j]
        if depth == 0 and line != toks[eq][2]:
            return None
        if kind == "p" and v in (")", "]", "}", ">"):
            depth += 1
        elif kind == "p" and v in ("(", "[", "{", "<"):
            if depth == 0:
                return None
            depth -= 1
        elif depth == 0 and kind == "p" and v == ":":
            if toks[j - 1][0] == "id":
                return dts.text_of(toks[j + 1:eq])
            if toks[j - 1][:2] == ("p", "?") and j > 1 and toks[j - 2][0] == "id":
                return dts.text_of(toks[j + 1:eq]) + " | undefined"
            return None
        elif depth == 0 and (kind == "p" and v in (";", ",", "=", "=>") or kind == "id" and v in (
                "const", "let", "var", "return")):
            return None
        j -= 1
    return None


def _argument(toks, first):
    """(callee's name, position) when the expression at `first` is an argument of a call by a
    plain name, g(x, f()): else None."""
    j, depth, position = first - 1, 0, 0
    while j >= 0:
        kind, v, _line = toks[j]
        if kind == "p" and v in (")", "]", "}"):
            depth += 1
        elif kind == "p" and v in ("(", "[", "{"):
            if depth == 0:
                if v != "(" or j == 0 or toks[j - 1][0] != "id" or (j > 1 and toks[j - 2][1] in (".", "?.")):
                    return None
                return toks[j - 1][1], position
            depth -= 1
        elif depth == 0 and kind == "p" and v == ",":
            position += 1
        elif depth == 0 and kind == "p" and v == ";":
            return None
        j -= 1
    return None


def _takes(sigs, position, kind):
    """Whether a function of these signatures takes a value of `kind` as its argument at
    `position`: a signature with no parameter there (but a rest one) does not tell, so it takes it."""
    for sig in sigs:
        params = [p for p in sig["params"] if p["name"] != "this"]
        if position < len(params) and not params[position]["rest"]:
            p = params[position]
            text = p["type"]["text"]
        elif params and params[-1]["rest"]:
            p = params[-1]
            text = p["type"]["text"]
            text = text[:-2] if text.endswith("[]") else text[6:-1] if text.startswith("Array<") else ""
        else:
            continue
        if (p["optional"] and kind == "undefined") or dts.accepts(text, kind):
            return True
    return False


def _passed_on(toks, first, end, kind, functions):
    """Whether the result of the call from `first` to the ")" at `end` goes on unchanged to where
    a value of `kind` may not be taken: returned (return f(), => f()), given a declared type
    that does not take it (const n: number = f()), or passed to a function of this file
    (`functions`: {name: [signature]}) whose parameter there does not take it."""
    n, after = len(toks), end + 1
    if after < n and toks[after][1] not in (";", ")", "]", "}", ",") and toks[after][2] == toks[end][2]:
        return False                                                   # it meets something more first
    if after < n and toks[after][0] == "p" and toks[after][1] not in (";", ")", "]", "}", ","):
        return False                                                   # an operator on the next line
    if first == 0:
        return False
    prev = toks[first - 1]
    if prev[:2] in (("id", "return"), ("p", "=>")):
        return True
    if prev[:2] == ("p", "=") and first > 1 and (toks[first - 2][0] != "p" or toks[first - 2][1] in (")", "]", ">")):
        declared = _declared(toks, first - 1)
        return declared is not None and not dts.accepts(declared, kind)
    if prev[:2] in (("p", "("), ("p", ",")):
        call = _argument(toks, first)
        if call is not None and call[0] in (functions or {}):
            return not _takes(functions[call[0]], call[1], kind)
    return False


def meets(toks, k, condition, named, functions=None):
    """Whether the use at index k of `toks` can break under one condition of a change (dts):
    ["any"], every use; ["member", m], a use in a file that names m (`named`: names(toks));
    ["at", m, c], one in a file that names m, where a call of .m(...) meets c or none is
    there to tell; ["args_at_least", n], a call that passes n arguments or more; ["operand",
    kind], a call whose result meets arithmetic or a comparison with a number, or === with a
    literal of kind; ["args_between", low, high], a call that passes from low to high
    arguments (high None: no end); ["result_member"], a call whose result is used through a
    member (["result_member", "all"]: any member); ["passed_on", kind], a call whose result goes
    on to where kind may not be taken (`functions`: {name: [signature]} of the file's own
    functions). A use that is not a call, or a call that spreads its arguments, meets every
    condition about calls: what it does is not known. So does a condition this version does
    not know."""
    what = condition[0]
    if what == "member":
        return condition[1] in named
    if what == "at":
        if condition[1] not in named:
            return False
        spots = [i for i in range(1, len(toks)) if toks[i][:2] == ("id", condition[1])
                 and toks[i - 1][:2] in (("p", "."), ("p", "?."))]
        return not spots or any(meets(toks, i, condition[2], named, functions) for i in spots)
    if what not in ("args_at_least", "args_between", "operand", "result_member", "passed_on"):
        return True
    call = _call(toks, k)
    if call is None:
        return True
    start, end = call
    first = k - 2 if k > 1 and toks[k - 1][:2] in (("p", "."), ("p", "?.")) else k    # ns.total(...)
    if what == "operand":
        return _operand(toks, first, end, condition[1] if len(condition) > 1 else "number")
    if what == "result_member":
        return _result_member(toks, end, every=condition[1:] == ["all"])
    if what == "passed_on":
        return _passed_on(toks, first, end, condition[1], functions)
    count = _arguments(toks, start, end)
    if what == "args_between":
        return count is None or (condition[1] <= count and (condition[2] is None or count <= condition[2]))
    return count is None or count >= condition[1]


class Imports:
    """Who uses what in one copy of the code. `texts`: {posix path: text} of its TypeScript and
    JavaScript files; `resolver`: a Resolver over the same copy."""

    def __init__(self, texts, resolver):
        self.texts = texts
        self.r = resolver
        self._resolved, self._tokens, self._modules, self._spliced, self._names = {}, {}, {}, {}, {}
        self._functions = {}

    def _resolve(self, importer, spec):
        key = (importer, spec)
        if key not in self._resolved:
            self._resolved[key] = self.r.resolve(importer, spec)
        return self._resolved[key]

    def tokens(self, path):
        if path not in self._tokens:
            self._tokens[path] = dts.tokens(self.texts.get(path) or "", source=True)
        return self._tokens[path]

    def spliced(self, path):
        """A file's tokens with its template literals' expressions put in (local_uses)."""
        if path not in self._spliced:
            self._spliced[path] = _with_substitutions(self.tokens(path))
        return self._spliced[path]

    def named(self, path):
        if path not in self._names:
            self._names[path] = names(self.spliced(path))
        return self._names[path]

    def functions(self, path):
        """{name: [signature]} of the functions a file declares, exported or not."""
        if path not in self._functions:
            m = self.module(path)
            table = {}
            for scope in (m.get("locals") or {}, m["exports"]):
                for name, d in scope.items():
                    sigs = dts.signatures(d)
                    if sigs:
                        table[name] = sigs
            self._functions[path] = table
        return self._functions[path]

    def module(self, path):
        """What a file exports and imports (the declaration reader, on its source)."""
        if path not in self._modules:
            self._modules[path] = dts.read_tokens(self.tokens(path), source=not path.endswith(".d.ts"))
        return self._modules[path]

    def origin(self, file, name, hops=0):
        """The (module, export name) an export of `file` comes from, following re-exports (an
        export list naming an import, "export ... from", "export *"); (file, name) when the file
        declares it, or when where it comes from is not known."""
        if file is None or hops >= MAX_HOPS:
            return file, name
        m = self.module(file)
        d = m["exports"].get(name)
        if d is not None and d["kind"] == "reexport" and d["name"] != "*":
            target = self._resolve(file, d["from"])
            return self.origin(target, d["name"], hops + 1) if target else (file, name)
        if d is not None:
            return file, name
        for spec in m["stars"]:
            target = self._resolve(file, spec)
            if target and target != file:
                found = self.origin(target, name, hops + 1)
                if found[0] is not None and name in self.module(found[0])["exports"]:
                    return found
        return file, name

    def uses(self, module, name, conditions=None, removed=False):
        """{file: sorted lines} of the files of this copy that import `name` from `module` (or from
        a file re-exporting it) and use it; with `conditions` (a breaking reason's, from dts), only
        the uses that meet one of them. With `removed` (the export is gone), a file that
        re-exports it by name (export { name } from) uses it there. Heuristic: calls are not
        resolved."""
        out = {}
        needle = name if name not in ("default", "*") else posixpath.splitext(posixpath.basename(module))[0]
        for path, text in sorted(self.texts.items()):
            if path == module or needle not in (text or ""):
                continue
            lines = set()
            if removed:
                for d in self.module(path)["exports"].values():
                    if d["kind"] == "reexport" and d["name"] != "*":
                        target = self._resolve(path, d["from"])
                        if target is not None and self.origin(target, d["name"]) == (module, name):
                            lines.add(d["line"])
            for local, (spec, imported) in self.module(path)["imports"].items():
                target = self._resolve(path, spec)
                if target is None:
                    continue
                if imported == "*":
                    if self.origin(target, name) != (module, name):
                        continue
                    member = name
                elif self.origin(target, imported) == (module, name):
                    member = None
                else:
                    continue
                toks = self.spliced(path)
                found = _occurrences(toks, local, member)
                if conditions is not None and found:
                    whole = [c for c in conditions if c[0] in FILE_WIDE]      # the same for every use: once
                    funcs = self.functions(path)
                    if not any(meets(toks, found[0], c, self.named(path), funcs) for c in whole):
                        each = [c for c in conditions if c[0] not in FILE_WIDE]
                        found = [k for k in found if any(meets(toks, k, c, self.named(path), funcs) for c in each)]
                lines.update(toks[k][2] for k in found)
            if lines:
                out[path] = sorted(lines)
        return out
