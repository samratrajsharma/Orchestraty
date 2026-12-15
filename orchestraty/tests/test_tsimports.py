"""TypeScript imports (livemap.tsimports): specifiers resolved through relative paths and a
tsconfig's baseUrl and paths aliases, and the files that import and use an export. No Node."""
from orchestraty.livemap import tsimports


def copy(files):
    """(Resolver, Imports) over a copy of the code given as {posix path: text}."""
    resolver = tsimports.Resolver(set(files), files.get)
    texts = {p: t for p, t in files.items() if p.endswith(tsimports.CODE_EXTS)}
    return resolver, tsimports.Imports(texts, resolver)


BASE = """{
  // a base config, with comments and trailing commas
  "compilerOptions": {
    "baseUrl": "./src",
    "paths": {"@lib/*": ["lib/*", "fallback/*"], "@pay": ["lib/pay/index.ts"],},
  },
}
"""


def test_aliases_from_a_tsconfig_and_its_extends():
    files = {
        "tsconfig.base.json": BASE,
        "tsconfig.json": '{"extends": "./tsconfig.base", "compilerOptions": {"strict": true}}',
        "src/lib/pay/index.ts": "export function charge(a: number) { return a }\n",
        "src/lib/money.ts": "export const x = 1\n",
        "src/fallback/only.ts": "export const y = 1\n",
        "src/app/main.ts": "",
        "src/util.ts": "",
    }
    r, _ = copy(files)
    assert r.resolve("src/app/main.ts", "@lib/money") == "src/lib/money.ts"           # paths, under baseUrl
    assert r.resolve("src/app/main.ts", "@lib/only") == "src/fallback/only.ts"        # the second target
    assert r.resolve("src/app/main.ts", "@pay") == "src/lib/pay/index.ts"             # an exact pattern
    assert r.resolve("src/app/main.ts", "util") == "src/util.ts"                      # baseUrl alone
    assert r.resolve("src/app/main.ts", "../lib/money.js") == "src/lib/money.ts"      # .js names the .ts
    assert r.resolve("src/app/main.ts", "../lib/pay") == "src/lib/pay/index.ts"       # a folder's index
    assert r.resolve("src/app/main.ts", "react") is None                              # a package
    assert r.resolve("src/app/main.ts", "@lib/nothing") is None


def test_paths_without_a_base_url_are_relative_to_their_tsconfig():
    files = {"packages/web/tsconfig.json": '{"compilerOptions": {"paths": {"~/*": ["./src/*"]}}}',
             "packages/web/src/a.ts": "", "packages/web/src/deep/b.ts": ""}
    r, _ = copy(files)
    assert r.resolve("packages/web/src/deep/b.ts", "~/a") == "packages/web/src/a.ts"   # the nearest tsconfig
    assert tsimports.lenient_json('{"a": "// not a comment", /* x */ "b": [1,],}') == {"a": "// not a comment",
                                                                                      "b": [1]}
    assert tsimports.lenient_json("{ nope") is None


PAY = "export function charge(amount: number, currency: string): number { return amount }\nexport const other = 1\n"


def test_a_use_needs_import_evidence():
    files = {
        "tsconfig.json": '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}',
        "src/pay.ts": PAY,
        "src/index.ts": 'export { charge as pay } from "./pay"\nexport * from "./pay"\n',
        "src/named.ts": 'import { charge } from "./pay"\n\nexport const a = charge(1, "EUR")\n',
        "src/aliased.ts": 'import { charge as c } from "@/pay"\nconst x = 1\nexport const b = () => c(2, "EUR")\n',
        "src/namespace.ts": 'import * as payments from "./pay"\nexport const n = payments.charge(3, "EUR")\n'
                            "payments.other\n",
        "src/barrel.ts": 'import { pay, charge } from "./index"\nexport const d = pay(4, "EUR") + charge(5, "EUR")\n',
        "src/unrelated.ts": "function charge(x: number) { return x }\nexport const e = charge(1)\n",
        "src/typeonly.ts": 'import type { charge } from "./pay"\n',
        "src/string.ts": 'import { other } from "./pay"\nexport const s = "charge(1)" + other\n',
    }
    _, imports = copy(files)
    assert imports.uses("src/pay.ts", "charge") == {
        "src/named.ts": [3], "src/aliased.ts": [3], "src/namespace.ts": [2], "src/barrel.ts": [2]}
    assert imports.uses("src/pay.ts", "other") == {"src/namespace.ts": [3], "src/string.ts": [2]}
    assert imports.origin("src/index.ts", "pay") == ("src/pay.ts", "charge")
    assert imports.origin("src/index.ts", "other") == ("src/pay.ts", "other")           # through export *


def test_a_use_inside_a_template_literal_counts():
    files = {"src/price.ts": 'export function price(a: number, c: string = "EUR"): string { return `${a} ${c}` }\n',
             "src/cart.ts": 'import { price } from "./price";\n\nexport const line = (n: string) => `${n}: ${price(1)}`;\n'
                            'export const nested = `a ${`b ${price(2)}`}\n${\n  price(3)\n}`;\n'
                            'export const text = `price(4) is only words here`;\n'}
    _, imports = copy(files)
    assert imports.uses("src/price.ts", "price") == {"src/cart.ts": [3, 4, 6]}


def test_a_default_export_and_its_local_name():
    files = {"src/pay.ts": "export default function charge(a: number) { return a }\n",
             "src/use.ts": 'import pay from "./pay"\nexport const u = pay(1)\n'}
    _, imports = copy(files)
    assert imports.uses("src/pay.ts", "default") == {"src/use.ts": [2]}


def test_a_change_to_one_member_counts_where_the_member_is_named():
    files = {"src/ledger.ts": "export class Ledger {\n  post(a: number) {}\n  balance() { return 0 }\n}\n",
             "src/pay.ts": 'import { Ledger } from "./ledger"\nexport const l = new Ledger()\nl.post(1)\n',
             "src/audit.ts": 'import { Ledger } from "./ledger"\nexport const b = new Ledger().balance()\n',
             "src/keyed.ts": 'import * as m from "./ledger"\nconst l = new m.Ledger()\nexport const p = l["post"]\n'}
    _, imports = copy(files)
    assert imports.uses("src/ledger.ts", "Ledger") == {"src/pay.ts": [2], "src/audit.ts": [2], "src/keyed.ts": [2]}
    assert imports.uses("src/ledger.ts", "Ledger", [["member", "post"]]) == {"src/pay.ts": [2], "src/keyed.ts": [2]}
    assert imports.uses("src/ledger.ts", "Ledger", [["member", "balance"], ["any"]]) == imports.uses(
        "src/ledger.ts", "Ledger")
    assert imports.uses("src/ledger.ts", "Ledger", [["a condition of a later version"]]) == imports.uses(
        "src/ledger.ts", "Ledger")


def test_a_return_type_of_another_kind_counts_where_the_result_meets_what_it_took():
    """total() returned a number and now a string: a call whose result meets arithmetic or a
    comparison with a number, or a member a string lacks, breaks; one put in a template does not."""
    files = {"src/cart.ts": "export function total(p: number[]): number { return 0 }\n",
             "src/tax.ts": 'import { total } from "./cart"\nexport const t = (p: number[]) => total(p) * 1.2\n',
             "src/rate.ts": 'import { total } from "./cart"\nexport const r = (a: number) => a / total([a])\n',
             "src/sign.ts": 'import * as cart from "./cart"\nexport const s = (p: number[]) => 1 <= cart.total(p)\n',
             "src/more.ts": 'import { total } from "./cart"\nlet sum = 0\nsum -= total([])\nexport const m = sum\n',
             "src/plus.ts": 'import { total } from "./cart"\nexport const one = total([]) + 1\n',
             "src/fixed.ts": 'import { total } from "./cart"\nexport const f = total([])!.toFixed(2)\n',
             "src/label.ts": 'import { total } from "./cart"\nexport const l = `${total([])}` + "x" + -total([])\n'
                             "export const n = String(total([])) + total([]).toString()\n",
             "src/passed.ts": 'import { total } from "./cart"\nexport const all = [[1]].map(total)\n'}
    _, imports = copy(files)
    kind = [["operand", "number"], ["result_member"]]
    assert imports.uses("src/cart.ts", "total", kind) == {
        "src/tax.ts": [2], "src/rate.ts": [2], "src/sign.ts": [2], "src/more.ts": [3], "src/plus.ts": [2],
        "src/fixed.ts": [2], "src/passed.ts": [2]}               # passed on: what it does with it is not known


def test_a_result_compared_with_a_literal_of_the_kind_it_was_counts():
    """total() === 0 and 0 !== total() break once total returns a string (J20 of the sample);
    total() === "0" does not, nor total() === limit (what limit holds is not known)."""
    files = {"src/cart.ts": "export function total(p: number[]): number { return 0 }\n",
             "src/a.ts": 'import { total } from "./cart"\nexport const a = total([]) === 0\n',
             "src/b.ts": 'import { total } from "./cart"\nexport const b = 0 !== total([])\n',
             "src/c.ts": 'import { total } from "./cart"\nexport const c = total([]) != -1 || total([]) == 2\n',
             "src/d.ts": 'import { total } from "./cart"\nexport const d = total([]) === "0"\n',
             "src/e.ts": 'import { total } from "./cart"\nconst limit = 3\nexport const e = total([]) === limit\n'}
    _, imports = copy(files)
    assert imports.uses("src/cart.ts", "total", [["operand", "number"]]) == {
        "src/a.ts": [2], "src/b.ts": [2], "src/c.ts": [2]}
    assert imports.uses("src/cart.ts", "total", [["operand", "string"]]) == {"src/d.ts": [2]}


def test_a_result_that_goes_on_unchanged_counts_where_its_new_kind_is_not_taken():
    """A result returned (J16 of the sample), given a declared type, or passed to a function of
    the same file (H3) goes on unchanged: it breaks where a string is not taken."""
    files = {"src/cart.ts": "export function total(p: number[]): number { return 0 }\n",
             "src/back.ts": 'import { total } from "./cart"\nexport function t(p: number[]): number {\n'
                            "  return total(p)\n}\n",
             "src/arrow.ts": 'import { total } from "./cart"\nexport const a = (p: number[]): number => total(p)\n',
             "src/typed.ts": 'import { total } from "./cart"\nconst n: number = total([])\nexport const x = n\n',
             "src/text.ts": 'import { total } from "./cart"\nconst s: string | number = total([])\nexport const y = s\n',
             "src/field.ts": 'import { total } from "./cart"\nexport class A {\n  t?: number = total([])\n}\n',
             "src/default.ts": 'import { total } from "./cart"\nexport function d(x: number = total([])) {\n'
                               "  return x >= total([])\n}\n",
             "src/loose.ts": 'import { total } from "./cart"\nconst u = total([])\nexport const z = u\n'
                             "export class B {\n  x: number = 0\n  t = total([])\n}\n",
             "src/own.ts": 'import { total } from "./cart"\nfunction round(n: number): number {\n  return n\n}\n'
                           "function show(n: string | number): string {\n  return `${n}`\n}\n"
                           "export const r = round(total([])) + show(total([]))\n",
             "src/far.ts": 'import { total } from "./cart"\nimport { round } from "./round"\n'
                           "export const f = round(total([]))\n"}
    _, imports = copy(files)
    assert imports.uses("src/cart.ts", "total", [["passed_on", "string"]]) == {
        "src/back.ts": [3], "src/arrow.ts": [2], "src/typed.ts": [2], "src/own.ts": [8], "src/field.ts": [3],
        "src/default.ts": [2]}
    assert imports.uses("src/cart.ts", "total", [["passed_on", "undefined"]]) == {     # an optional field takes it
        "src/back.ts": [3], "src/arrow.ts": [2], "src/typed.ts": [2], "src/text.ts": [2], "src/own.ts": [8],
        "src/default.ts": [2]}
    nullable = {"src/cart.ts": files["src/cart.ts"],
                "src/opt.ts": 'import { total } from "./cart"\nfunction f(n?: number) {\n  return n\n}\n'
                              "export const o = f(total([]))\n",
                "src/member.ts": 'import { total } from "./cart"\nexport const a = total([]).toString()\n'
                                 "export const b = total([])?.toFixed()\nexport const c = total([])!.toFixed()\n"}
    _, imports = copy(nullable)
    assert imports.uses("src/cart.ts", "total", [["passed_on", "undefined"]]) == {}
    assert imports.uses("src/cart.ts", "total", [["result_member", "all"]]) == {"src/member.ts": [2]}
    assert imports.uses("src/cart.ts", "total", [["result_member"]]) == {"src/member.ts": [3, 4]}   # toFixed: ?. and !


def test_a_named_re_export_of_a_removed_export_uses_it():
    """export { cents } from "./money" breaks once cents is gone (J2 of the sample); export * does
    not, and a re-export is no use for any other change."""
    files = {"src/money.ts": "export function cents(a: number) { return a }\n",
             "src/index.ts": 'export * from "./money"\nexport { cents } from "./money"\n',
             "src/all.ts": 'export * from "./money"\n',
             "src/named.ts": 'export { cents as toCents } from "./index"\n'}
    _, imports = copy(files)
    assert imports.uses("src/money.ts", "cents") == {}
    assert imports.uses("src/money.ts", "cents", [["any"]], removed=True) == {"src/index.ts": [2], "src/named.ts": [1]}


def test_a_call_that_passes_an_argument_counts_for_a_change_to_it():
    files = {"src/pay.ts": "export function charge(a: number, c?: string) { return a }\n",
             "src/one.ts": 'import { charge } from "./pay"\nexport const one = charge(1)\n',
             "src/two.ts": 'import { charge } from "./pay"\nexport const two = charge(1, "EUR")\n',
             "src/typed.ts": 'import { charge } from "./pay"\nexport const t = charge<number>((1), `${"EUR"}`,)\n',
             "src/spread.ts": 'import { charge } from "./pay"\nconst args: [number] = [1]\nexport const s = charge(...args)\n'}
    _, imports = copy(files)
    assert imports.uses("src/pay.ts", "charge", [["args_at_least", 2]]) == {
        "src/two.ts": [2], "src/typed.ts": [2], "src/spread.ts": [3]}
    method = {"src/ledger.ts": "export class Ledger {\n  total(): number { return 0 }\n}\n",
              "src/a.ts": 'import { Ledger } from "./ledger"\nexport const a = new Ledger().total() * 2\n',
              "src/b.ts": 'import { Ledger } from "./ledger"\nexport const b = `${new Ledger().total()}`\n',
              "src/c.ts": 'import { Ledger } from "./ledger"\nexport const c = new Ledger()\n'}
    _, imports = copy(method)
    assert imports.uses("src/ledger.ts", "Ledger", [["at", "total", ["operand", "number"]]]) == {"src/a.ts": [2]}


def test_an_overload_removed_counts_for_the_calls_of_its_arity():
    files = {"src/parse.ts": "export function parse(t: string, radix?: number) { return parseInt(t, radix) }\n",
             "src/one.ts": 'import { parse } from "./parse"\nexport const n = ["1"].map((line) => parse(line))\n',
             "src/two.ts": 'import { parse } from "./parse"\nexport const hex = (t: string) => parse(t, 16)\n',
             "src/passed.ts": 'import { parse } from "./parse"\nexport const all = ["1"].map(parse)\n'}
    _, imports = copy(files)
    assert imports.uses("src/parse.ts", "parse", [["args_between", 2, 2]]) == {"src/two.ts": [2], "src/passed.ts": [2]}
    assert imports.uses("src/parse.ts", "parse", [["args_between", 1, None]]) == {
        "src/one.ts": [2], "src/two.ts": [2], "src/passed.ts": [2]}
