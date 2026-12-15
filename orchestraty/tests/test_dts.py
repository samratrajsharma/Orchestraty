"""The TypeScript declaration reader and comparer (livemap.dts), on pairs of declaration files
the way the compiler writes them, and on source for the fallback. No Node needed."""
from orchestraty.livemap import dts


def changes(old, new, source=False):
    """{export: (kind, verdict, reasons)} between two versions of one module."""
    a, b = dts.read(old, source), dts.read(new, source)
    return {name: (kind, verdict, reasons) for name, kind, verdict, reasons, _breaks in dts.compare(a, b)}


def breaks(old, new, source=False):
    """{export: {breaking reason: [condition]}} between two versions of one module."""
    a, b = dts.read(old, source), dts.read(new, source)
    return {name: found for name, _kind, _verdict, _reasons, found in dts.compare(a, b) if found}


def test_a_parameter_removed_or_made_required_is_breaking():
    old = "export declare function charge(amount: number, currency?: string, note?: string): number;\n"
    assert changes(old, "export declare function charge(amount: number, currency?: string): number;\n") == {
        "charge": ("modified", "breaking", ["parameter note removed"])}
    assert changes(old, "export declare function charge(amount: number, currency: string, note?: string): number;\n") == {
        "charge": ("modified", "breaking", ["parameter currency made required"])}
    one, two = "export declare function f(a: number): void;\n", "export declare function f(a: number, b: string): void;\n"
    assert changes(one, two) == {"f": ("modified", "breaking", ["required parameter b added"])}


def test_an_optional_parameter_or_a_new_export_is_compatible():
    old = "export declare function charge(amount: number): number;\n"
    new = old.replace("amount: number)", "amount: number, currency?: string)") + "export declare const LIMIT = 10;\n"
    assert changes(old, new) == {"charge": ("modified", "compatible", ["optional parameter currency added"]),
                                 "LIMIT": ("added", "compatible", ["export added"])}
    renamed = "export declare function charge(cents: number): number;\n"            # calls pass it by position
    assert changes(old, renamed) == {}
    reformatted = "export   declare function charge(\n    amount: number,\n): number;\n"
    assert changes(old, reformatted) == {}


def test_parameters_that_moved_are_breaking():
    """Calls pass arguments by position: names only say which parameter is which."""
    old = "export declare function transfer(from: string, to: string, amount: number): string;\n"

    def now(params):
        return changes(old, old.replace("from: string, to: string, amount: number", params))
    assert now("amount: number, from: string, to: string") == {
        "transfer": ("modified", "breaking", ["parameters reordered"])}
    assert now("to: string, from: string, amount: number") == {                 # the same types: still moved
        "transfer": ("modified", "breaking", ["parameters reordered"])}
    assert now("from: string, amount: number") == {"transfer": ("modified", "breaking", ["parameter to removed"])}
    assert now("from: string, to: string, fee: number, amount: number") == {
        "transfer": ("modified", "breaking", ["parameter fee placed before existing ones"])}
    assert now("source: string, target: string, cents: number") == {}           # renamed in place
    assert now("source: string, to: string, amount: number, note?: string") == {
        "transfer": ("modified", "compatible", ["optional parameter note added"])}
    destructured = "export declare function f({ a }: A, b: string): void;\n"   # names that tell nothing: positions
    assert changes(destructured, destructured.replace("b: string", "c: string")) == {}
    source = "export function transfer(from: string, to: string, amount = 0): string {\n  return from\n}\n"
    assert changes(source, source.replace("from: string, to: string", "to: string, from: string"), source=True) == {
        "transfer": ("modified", "breaking", ["parameters reordered"])}


def test_an_export_removed_is_breaking():
    old = "export declare function a(): void;\nexport interface B {\n    x: number;\n}\n"
    assert changes(old, "export declare function a(): void;\n") == {"B": ("removed", "breaking", ["export removed"])}


def test_a_return_type_changed_or_a_type_narrowed_is_for_review():
    assert changes("export declare function f(): number;\n", "export declare function f(): Cents;\n") == {
        "f": ("modified", "review", ["return type changed"])}
    old = "export declare function f(v: string | number | null): void;\n"
    assert changes(old, "export declare function f(v: string | number): void;\n") == {
        "f": ("modified", "review", ["parameter v: type narrowed"])}
    assert changes(old, "export declare function f(v: string | number | null | undefined): void;\n") == {
        "f": ("modified", "compatible", ["parameter v: type widened"])}
    assert changes(old, "export declare function f(v: Date): void;\n") == {
        "f": ("modified", "review", ["parameter v: type changed"])}
    assert changes('export type Status = "ok" | "failed" | "pending";\n', 'export type Status = "ok" | "failed";\n') == {
        "Status": ("modified", "review", ["type: type narrowed"])}


def test_a_type_that_holds_another_kind_of_value():
    """number to string: a parameter's breaks the calls that pass it; a return type's, the calls
    whose result meets arithmetic or a comparison with a number, or a member the new kind lacks,
    or goes on to where a string is not taken."""
    old = "export declare function charge(amount: number, currency: string): number;\n"
    assert breaks(old, old.replace("currency: string", "currency: number")) == {"charge": {
        "parameter currency: type changed from string to number": [["args_at_least", 2]]}}
    kind = [["operand", "number"], ["result_member"], ["passed_on", "string"]]
    assert breaks(old, old.replace("): number", "): string")) == {"charge": {
        "return type changed from number to string": kind}}
    assert breaks(old, old.replace("): number", '): "ok" | "failed"')) == {"charge": {
        "return type changed from number to string": kind}}
    assert breaks(old, old.replace("currency: string", "currency: 1 | 2")) == {"charge": {   # literals
        "parameter currency: type changed from string to number": [["args_at_least", 2]]}}
    assert changes(old, old.replace("): number", "): boolean")) == {"charge": (
        "modified", "breaking", ["return type changed from number to boolean"])}
    for same_kind in ("): 1 | 2", "): Cents", "): string | number"):              # not another kind
        assert breaks(old, old.replace("): number", same_kind)) == {}
    method = "export declare class Cart {\n    total(): number;\n}\n"         # a method's: where it is called
    assert breaks(method, method.replace("): number", "): string")) == {"Cart": {
        "Cart.total: return type changed from number to string": [["at", "total", c] for c in kind]}}
    typed = "export interface Opts {\n    currency: string;\n}\nexport declare function f(o: Opts): void;\n"
    assert breaks(typed, typed.replace("currency: string", "currency: number")) == {"Opts": {
        "property Opts.currency: type changed from string to number": [["member", "currency"]]}}
    source = "export function total(prices: number[]): number {\n  return 0\n}\n"
    assert changes(source, source.replace("): number", "): string"), source=True) == {"total": (
        "modified", "breaking", ["return type changed from number to string"])}


def test_a_return_type_that_is_now_a_promise_breaks_every_call():
    """A function made async: whatever a call did with its result, it now has a Promise, and it
    waits for nothing (J5, J6 of the sample)."""
    old = "export declare function refund(id: string): boolean;\n"
    assert breaks(old, old.replace("): boolean", "): Promise<boolean>")) == {"refund": {
        "return type changed to a Promise": [["any"]]}}
    void = "export declare function save(): void;\n"
    assert changes(void, void.replace("): void", "): Promise<void>")) == {"save": (
        "modified", "breaking", ["return type changed to a Promise"])}
    already = "export declare function load(): Promise<number>;\n"                # a Promise before as well
    assert changes(already, already.replace("Promise<number>", "Promise<string>")) == {"load": (
        "modified", "review", ["return type changed"])}
    source = "export function refund(id: string): boolean {\n  return true\n}\n"
    assert changes(source, source.replace("function refund(id: string): boolean", "async function refund(id: string): "
                                          "Promise<boolean>"), source=True) == {"refund": (
        "modified", "breaking", ["return type changed to a Promise"])}


def test_a_return_type_that_may_now_be_undefined_breaks_what_needs_a_value():
    """number to number | undefined: arithmetic, a member, or a place that takes no undefined
    breaks; a template, f()?.x and f() ?? 0 do not (J3, J4 of the sample)."""
    old = "export declare function subtotal(p: number[]): number;\n"
    assert breaks(old, old.replace("): number", "): number | undefined")) == {"subtotal": {
        "return type may now be undefined": [["operand", "number"], ["result_member", "all"],
                                             ["passed_on", "undefined"]]}}
    user = "export declare function find(id: string): User;\n"
    assert breaks(user, user.replace("): User", "): User | null")) == {"find": {
        "return type may now be null": [["result_member", "all"], ["passed_on", "null"]]}}
    assert changes(user, user.replace("): User", "): Admin | undefined")) == {"find": (   # not the same type
        "modified", "review", ["return type changed"])}
    maybe = "export declare function find(id: string): User | undefined;\n"         # undefined before as well
    assert changes(maybe, maybe.replace("User | undefined", "undefined | User")) == {}


def test_a_parameter_that_took_an_array_made_a_rest_parameter_is_breaking():
    """subtotal(prices) passes the array where one price goes now (J12 of the sample); a
    parameter that took one value made a rest parameter of them still takes it."""
    old = "export declare function subtotal(prices: number[]): number;\n"
    assert breaks(old, old.replace("(prices", "(...prices")) == {"subtotal": {
        "parameter prices made a rest parameter": [["args_at_least", 1]]}}
    one = "export declare function add(price: number): number;\n"
    assert changes(one, one.replace("price: number", "...prices: number[]")) == {"add": (
        "modified", "compatible", ["parameter price became rest parameter prices"])}
    assert changes(one, one.replace("price: number", "...prices: Array<number>")) == {"add": (
        "modified", "compatible", ["parameter price became rest parameter prices"])}
    assert changes(one, one.replace("price: number", "...prices: string[]")) == {"add": (
        "modified", "review", ["parameter price became rest parameter prices"])}


def test_a_method_made_a_property_that_cannot_be_called_is_breaking():
    """ledger.balance() on a getter is no call (J13 of the sample), and a value read from what
    is now a method is a function: both break the files that name the member. A method made a
    property of a function type is compared by its signatures."""
    old = "export declare class Ledger {\n    balance(): number;\n    total: number;\n}\n"
    assert breaks(old, old.replace("    balance(): number;", "    get balance(): number;")) == {"Ledger": {
        "Ledger.balance changed from a method to a property": [["member", "balance"]]}}
    assert breaks(old, old.replace("    total: number;", "    total(): number;")) == {"Ledger": {
        "Ledger.total changed from a property to a method": [["member", "total"]]}}
    assert changes(old, old.replace("balance(): number;", "balance: () => number;")) == {}
    assert changes(old, old.replace("balance(): number;", "balance: (at: Date) => number;")) == {"Ledger": (
        "modified", "breaking", ["Ledger.balance: required parameter at added"])}
    source = "export class Ledger {\n  post(amount: number): void {}\n  total(): number {\n    return 0\n  }\n}\n"
    assert changes(source, source.replace("post(amount: number): void {}", "post = (amount: number): void => {}"),
                   source=True) == {}                                           # an arrow function: the same calls
    assert changes(source, source.replace("total(): number {", "get total() {"), source=True) == {"Ledger": (
        "modified", "review", ["Ledger.total changed from a method to a property"])}   # what it holds is not written


def test_which_types_take_a_value_of_a_kind():
    assert [dts.accepts(t, "string") for t in ("number", "Cents", "string | number", "", "any", "unknown", "{}",
                                               '"EUR" | "USD"')] == [False, False, True, True, True, True, True, False]
    assert [dts.accepts(t, "undefined") for t in ("number", "number | undefined", "void", "{}", "any")] == [
        False, True, True, False, True]
    module = dts.read("function own(a: number): number {\n  return a\n}\nexport const x = own(1)\n", source=True)
    assert set(module["locals"]) == {"own"} and set(module["exports"]) == {"x"}


def test_a_required_property_added_to_an_interface_used_as_an_input_is_breaking():
    old = ("export interface Opts {\n    currency: string;\n}\n"
           "export declare function charge(amount: number, opts: Opts): number;\n"
           "export interface Receipt {\n    id: string;\n}\n")
    new = old.replace("currency: string;", "currency: string;\n    key: string;\n    note?: string;").replace(
        "id: string;", "id: string;\n    total: number;")
    assert changes(old, new) == {
        "Opts": ("modified", "breaking", ["required property Opts.key added", "optional property Opts.note added"]),
        "Receipt": ("modified", "review", ["required property Receipt.total added"])}     # not seen as an input
    assert changes(old, old.replace("    currency: string;\n", "")) == {
        "Opts": ("modified", "breaking", ["property Opts.currency removed"])}


def test_classes_methods_constructors_and_accessors():
    old = ("export declare class Cart {\n    readonly id: string;\n    private secret;\n"
           "    constructor(id: string, owner?: string);\n    add(item: string, qty?: number): this;\n"
           "    get size(): number;\n}\n")
    new = old.replace("add(item: string, qty?: number)", "add(item: string)").replace(
        "constructor(id: string, owner?: string)", "constructor(id: string, owner: string)")
    assert changes(old, new) == {"Cart": ("modified", "breaking", [
        "constructor: parameter owner made required", "Cart.add: parameter qty removed"])}
    assert changes(old, old.replace("    get size(): number;\n", "")) == {
        "Cart": ("modified", "breaking", ["property Cart.size removed"])}
    assert changes(old, old.replace("private secret;", "private other;")) == {}        # private: not the API
    assert changes(old, old.replace("export declare class", "export declare abstract class")) == {
        "Cart": ("modified", "breaking", ["made abstract"])}


def test_a_breaking_change_to_one_member_breaks_the_files_that_name_it():
    """Which uses each breaking reason breaks: a method's or a property's change, only the files
    that name that member; the constructor, an export removed or a required property added to
    an input, every use."""
    old = ("export declare class Ledger {\n    post(amount: number, memo: string): void;\n    balance(): number;\n"
           "    readonly owner: string;\n}\n"
           "export interface Opts {\n    currency: string;\n    note?: string;\n}\n"
           "export declare function quote(amount: number, opts: Opts): string;\n"
           "export declare enum Color {\n    Red = 0,\n    Green = 1\n}\n"
           "export declare namespace Util {\n    function fmt(n: number): string;\n}\n"
           "export declare function gone(): void;\n")
    new = (old.replace("post(amount: number, memo: string)", "post(amount: number, memo: string, at: Date)")
              .replace("    readonly owner: string;\n", "    constructor(owner: string);\n")
              .replace("    note?: string;\n", "    region: string;\n")
              .replace("    Green = 1\n", "").replace("fmt(n: number)", "fmt(n: number, sep: string)")
              .replace("export declare function gone(): void;\n", ""))
    assert breaks(old, new) == {
        "Ledger": {"constructor: required parameter owner added": [["any"]],
                   "Ledger.post: required parameter at added": [["member", "post"]],
                   "property Ledger.owner removed": [["member", "owner"]]},
        "Opts": {"property Opts.note removed": [["member", "note"]], "required property Opts.region added": [["any"]]},
        "Color": {"member Green removed": [["member", "Green"]]},
        "Util": {"fmt: required parameter sep added": [["member", "fmt"]]},
        "gone": {"export removed": [["any"]]}}


def test_overloads_consts_enums_namespaces_and_reexports():
    old = ("export declare function charge(amount: number): number;\n"
           "export declare function charge(amount: Money): number;\n"
           "export declare const total: (a: number, b?: number) => number;\n"
           "export declare enum Color {\n    Red = 0,\n    Green = 1\n}\n"
           "export declare namespace Util {\n    function fmt(n: number): string;\n}\n"
           'export { Money } from "./money";\nexport * from "./money";\n')
    new = (old.replace("export declare function charge(amount: Money): number;\n", "")
              .replace("(a: number, b?: number) => number", "(a: number) => number")
              .replace("    Green = 1\n", "    Blue = 2\n")
              .replace("fmt(n: number)", "fmt(n: number, sep: string)")
              .replace('export * from "./money";\n', ""))
    assert changes(old, new) == {
        "charge": ("modified", "breaking", ["overload (amount: Money): number removed"]),
        "total": ("modified", "breaking", ["parameter b removed"]),
        "Color": ("modified", "breaking", ["member Green removed", "member Blue added"]),
        "Util": ("modified", "breaking", ["fmt: required parameter sep added"]),
        "*": ("modified", "breaking", ["export * from ./money removed"])}


def test_an_overload_removed_breaks_the_calls_of_its_arity():
    """In source, an overloaded function's implementation cannot be called from outside: only its
    overloads are its API, as in its declarations. An overload removed breaks the calls that
    pass as many arguments as it took."""
    source = ("export function parse(text: string): number\nexport function parse(text: string, radix: number): number\n"
              "export function parse(text: string, radix = 10): number {\n  return parseInt(text, radix)\n}\n"
              "export class Reader {\n  read(): string\n  read(n: number): string\n  read(n?: number): string {\n"
              "    return String(n)\n  }\n}\n")
    module = dts.read(source, source=True)
    assert [len(s["params"]) for s in module["exports"]["parse"]["sigs"]] == [1, 2]
    assert [len(s["params"]) for s in module["exports"]["Reader"]["members"]["read"]["sigs"]] == [0, 1]
    fewer = source.replace("export function parse(text: string, radix: number): number\n", "").replace(
        "  read(n: number): string\n", "")
    assert breaks(source, fewer, source=True) == {
        "parse": {"overload (text: string, radix: number): number removed": [["args_between", 2, 2]]},
        "Reader": {"Reader.read: overload (n: number): string removed": [["at", "read", ["args_between", 1, 1]]]}}
    more = source.replace("export function parse(text: string, radix = 10)",
                          "export function parse(text: number): number\nexport function parse(text: any, radix = 10)")
    assert changes(source, more, source=True) == {"parse": ("modified", "compatible", ["overload (text: number): number added"])}
    declared = "export declare function f(a: string, ...more: string[]): void;\nexport declare function f(): void;\n"
    assert breaks(declared, "export declare function f(): void;\n") == {
        "f": {"overload (a: string, ...more: string[]): void removed": [["args_between", 1, None]]}}


def test_export_lists_and_defaults_name_local_declarations():
    old = ("declare function charge(amount: number): number;\ndeclare const _default: {\n    run(): void;\n};\n"
           "export { charge as pay };\nexport default _default;\n")
    new = old.replace("charge(amount: number)", "charge()")
    assert changes(old, new) == {"pay": ("modified", "breaking", ["parameter amount removed"])}
    module = dts.read(old)
    assert set(module["exports"]) == {"pay", "default"}


def test_an_export_list_can_name_an_export_under_another_name():
    """A function renamed and kept under its old name: export { collect as charge } names the
    exported collect, so charge is the same function as before, and so is a default."""
    old = ("export function charge(amount: number): number {\n  return amount\n}\n"
           "export function receipt(id: string): string {\n  return id\n}\nexport default receipt\n")
    new = old.replace("function charge", "function collect") + "export { collect as charge }\n"
    assert changes(old, new, source=True) == {"collect": ("added", "compatible", ["export added"])}
    declared = ("export declare function charge(amount: number): number;\n"
                "export declare function receipt(id: string): string;\nexport default receipt;\n")
    renamed = declared.replace("function charge", "function collect") + "export { collect as charge };\n"
    assert changes(declared, renamed) == {"collect": ("added", "compatible", ["export added"])}
    assert set(dts.read(declared)["exports"]) == {"charge", "receipt", "default"}


def test_the_source_fallback_reads_exports_and_skips_bodies():
    old = ("import { Money } from './money'\n"
           "const RE = /}{/g\n"
           "export function charge(amount: number, currency = 'EUR'): number {\n"
           "  const s = `${amount} {`\n  return amount\n}\n"
           "export const total = (a: number, b?: number): number => a + (b ?? 0)\n"
           "export class Cart {\n  readonly id: string\n  private secret = 1\n"
           "  add(item: string, qty = 1) { return this }\n}\n"
           "export interface Opts { currency: string }\n")
    module = dts.read(old, source=True)
    assert set(module["exports"]) == {"charge", "total", "Cart", "Opts"}
    assert module["imports"] == {"Money": ["./money", "Money"]}
    new = old.replace("currency = 'EUR'", "currency: string").replace("b?: number", "b: number").replace(
        "qty = 1", "qty: number")
    assert changes(old, new, source=True) == {
        "charge": ("modified", "breaking", ["parameter currency made required"]),
        "total": ("modified", "breaking", ["parameter b made required"]),
        "Cart": ("modified", "breaking", ["Cart.add: parameter qty made required"])}


def test_what_cannot_be_read_is_left_out_rather_than_guessed():
    broken = dts.read("export declare function (((\nexport declare function ok(a: number): void;\n")
    assert set(broken) == {"exports", "imports", "stars", "locals"} and "ok" not in broken["exports"] or broken["exports"]["ok"]
    weird = "export const x = make()\nexport const y: Foo = 1\n"
    old, new = dts.read(weird, source=True), dts.read(weird.replace("make()", "other()"), source=True)
    assert dts.compare(old, new) == []                        # the type of x is not written: nothing is said


def test_source_caught_mid_edit_does_not_balance():
    def whole(text):
        return dts.balanced(dts.tokens(text, source=True))
    assert whole("export function a(s: string): number {\n  return /[}]/.test(s) ? 1 : 2\n}\n")   # a regex's brace
    assert whole('export const s = "{" + `${a}}`\n')
    assert not whole("export function a() {\n  if (x) {\n    return 1\n}\n")                 # a brace left open
    assert not whole("export const t = `abc\n")
    assert not whole("export const a = 1 /* never closed\n")
    assert not whole("const x = (a]\n")
    # JSX: an apostrophe in its text is no string, and "</" and "/>" start no regular expression
    tsx = ("export function List({ items }: { items: string[] }) {\n"
           "  return <ul>{items.map(i => <li key={i}>Don't {i}</li>)}<Item {...rest} /></ul>\n}\n"
           "export function Other(): null {\n  return null\n}\n")
    assert whole(tsx) and sorted(dts.read(tsx, source=True)["exports"]) == ["List", "Other"]


def test_a_breaking_change_to_an_input_reaches_the_functions_that_take_it():
    """Callers pass an object of the interface without naming it: quote(paid, { currency }) breaks
    when ChargeOptions gets a required region, and only a file that names note when it loses note."""
    module = dts.read("export interface Opts {\n    currency: string;\n    note?: string;\n}\n"
                      "export declare function quote(amount: number, options: Opts): string;\n"
                      "export declare function total(amount: number): number;\n"
                      "export declare class Ledger {\n    constructor(options?: Opts);\n"
                      "    post(entry: Opts | null): void;\n}\n")
    broken = {"Opts": {"required property Opts.region added": [["any"]],
                       "property Opts.note removed": [["member", "note"]]}}
    assert dts.taking(module, broken) == [
        ("Ledger", "constructor: parameter options: required property Opts.region added", [["any"]]),
        ("Ledger", "constructor: parameter options: property Opts.note removed", [["member", "note"]]),
        ("Ledger", "Ledger.post: parameter entry: required property Opts.region added", [["member", "post"]]),
        ("Ledger", "Ledger.post: parameter entry: property Opts.note removed", [["at", "post", ["member", "note"]]]),
        ("quote", "parameter options: required property Opts.region added", [["any"]]),
        ("quote", "parameter options: property Opts.note removed", [["member", "note"]])]
