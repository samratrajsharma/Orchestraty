"""The JavaScript and TypeScript mask is what it always was: parsing._js_mask against the
engine's earlier implementation, kept here as it was, on random text made of the characters
that open, escape and close comments and strings, and on real components."""
import os
import random

from orch_engine import parsing


# ---------------------------------------------------------------- the earlier implementation
def _ref_js_mask(source):
    """Replace string/comment CONTENT with spaces (newlines preserved) so declaration
    scanning never fires inside a comment or string literal, while byte offsets and line
    numbers stay exact."""
    out = list(source)
    i, n = 0, len(source)
    st = None  # None | "//" | "/*" | "'" | '"' | '`'
    while i < n:
        c = source[i]; nxt = source[i + 1] if i + 1 < n else ""
        if st is None:
            if c == "/" and nxt == "/":
                st = "//"; i += 2; continue
            if c == "/" and nxt == "*":
                st = "/*"; out[i] = out[i + 1] = " "; i += 2; continue
            if c in "'\"`":
                st = c; i += 1; continue
            i += 1; continue
        if st == "//":
            if c == "\n": st = None
            else: out[i] = " "
            i += 1; continue
        if st == "/*":
            if c == "*" and nxt == "/": out[i] = out[i + 1] = " "; st = None; i += 2; continue
            if c != "\n": out[i] = " "
            i += 1; continue
        # inside a string/template
        if c == "\\" and st in "'\"`":
            out[i] = " ";
            if i + 1 < n and source[i + 1] != "\n": out[i + 1] = " "
            i += 2; continue
        if c == st:
            st = None; i += 1; continue
        if c != "\n": out[i] = " "
        i += 1
    return "".join(out)



def test_random_text_is_masked_as_it_was():
    rng = random.Random(7)
    alphabet = "//**''\"\"``\\\\\n\n ab\r$"
    for _ in range(200000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randrange(0, 24)))
        assert parsing._js_mask(text) == _ref_js_mask(text), repr(text)


def test_components_are_masked_as_they_were(monkeypatch):
    monkeypatch.syspath_prepend(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "benchmarks"))
    import index_bench
    texts = [text for rel, text in index_bench.files(600, 2, packages=2, modules=6) if rel.endswith(".ts")]
    texts += ["const s = 'it\\'s'; // a 'quote'\nlet t = `a ${b} \\` c`; /* x\n*/ f('\\\n');\n",
              "unterminated = 'abc", "block = /* open", "line = 1 // to the end", "end = 'a\\"]
    for text in texts:
        assert parsing._js_mask(text) == _ref_js_mask(text), text[:80]
    assert len(texts) > 20
