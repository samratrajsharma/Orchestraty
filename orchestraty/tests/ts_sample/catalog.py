"""The scenarios of the TypeScript sample, played on tests/fixtures/ts_shop.

Each scenario is two sessions in worktrees of their own, both from the shop's one commit:
session A changes the shop's exported API (`change`), and session B edits a file of the shop
(`edits`), most often one that uses what A changed, without touching that use. The ids group
them: P parameters, E exports, D a default export, C a class, Y types, V overloads, R return
types, X controls where A's change breaks nothing B does, N a new file of B's. The H scenarios
(HELD_OUT) were written after the fixes the first forty led to, and labelled before they first
ran: whether those fixes hold on scenarios they were not made from. The J scenarios (SECOND)
were written once all of those were measured, from common refactors the first 52 do not cover
(a function made async, a return value that may be undefined, a move behind export *, an
arrow function, a getter, a rest parameter, a result returned or compared), and labelled before
they first ran. The K scenarios (THIRD) were written after the fixes those led to, and labelled
before they first ran, as the H scenarios were.
"""
from dataclasses import dataclass, field
from pathlib import Path

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "ts_shop"


def text(rel):
    return (FIXTURE / rel).read_text(encoding="utf-8")


BILLING, RECEIPT, MONEY = text("src/billing.ts"), text("src/receipt.ts"), text("src/money.ts")
TOUCH = "\nexport const reviewed = true\n"          # B's edit when it changes nothing A's change meets


def edit(original, *pairs):
    """`original` with each (old, new) replaced; each old must occur exactly once."""
    out = original
    for old, new in pairs:
        assert out.count(old) == 1, f"not exactly once: {old!r}"
        out = out.replace(old, new)
    return out


def billing(*pairs):
    return {"src/billing.ts": edit(BILLING, *pairs)}


def touch(rel):
    """B's edit of `rel`: a line added at its end, away from what it uses."""
    return {rel: text(rel) + TOUCH}


CHARGE = "export function charge(amount: Cents, currency: string): Cents {\n  return amount + fee(amount)\n}\n"
REFUND = "export function refund(id: string, amount: Cents): boolean {"
REFUND_BODY = REFUND + "\n  return id.length > 0 && amount > 0\n}\n"
TRANSFER = "export function transfer(from: string, to: string, amount: Cents): string {"
TRANSFER_BODY = TRANSFER + "\n  return `${from}->${to}:${amount}`\n}\n"
SUBTOTAL = "export function subtotal(prices: Cents[]): number {\n  return prices.reduce((sum, price) => sum + price, 0)\n}"
POST = "  post(amount: Cents, memo: string): void {"
BALANCE = "  balance(): Cents {\n    return this.entries.reduce((sum, entry) => sum + entry, 0)\n  }\n"
OPTIONS = "  currency: string\n  note?: string\n"
PARSE_TWO = "export function parse(text: string, radix: number): Cents\n"
PARSE = ("export function parse(text: string): Cents\n" + PARSE_TWO +
         "export function parse(text: string, radix = 10): Cents {\n  return parseInt(text, radix)\n}\n")
RECEIPT_SIG = "export default function receipt(id: string, total: number): string {"
REFUNDS_TS = 'import type { Cents } from "./money"\n\n' + REFUND_BODY

# Session A's changes in the move scenarios: refund leaves billing.ts for refunds.ts.
MOVED = {"src/billing.ts": edit(BILLING, (REFUND_BODY + "\n", "")), "src/refunds.ts": REFUNDS_TS}
MOVED_REEXPORTED = {"src/billing.ts": edit(BILLING, (REFUND_BODY + "\n", 'export { refund } from "./refunds"\n\n')),
                    "src/refunds.ts": REFUNDS_TS}
REFORMATTED = edit(BILLING, (CHARGE, "/** Charges `amount`, with the fee. */\nexport function charge(\n"
                                     "  amount: Cents,   // in cents\n  currency: string,\n): Cents {\n"
                                     "  return amount + fee(amount)\n}\n"),
                   (TRANSFER, "export function transfer(\n  from: string,\n  to: string,\n  amount: Cents\n): string {"))


@dataclass(frozen=True)
class Scenario:
    """One play: session A's files and session B's ({path: text}, None deletes)."""
    id: str
    what: str
    change: dict
    edits: dict = field(default_factory=dict)


SCENARIOS = [
    # parameters
    Scenario("P1.renamed", "charge's parameters renamed", billing(
        (CHARGE, "export function charge(cents: Cents, code: string): Cents {\n  return cents + fee(cents)\n}\n")),
        touch("src/checkout.ts")),
    Scenario("P2.optional_added", "an optional parameter added to refund",
             billing((REFUND, "export function refund(id: string, amount: Cents, reason?: string): boolean {")),
             touch("src/support.ts")),
    Scenario("P3.required_added", "a required parameter added to refund",
             billing((REFUND, "export function refund(id: string, amount: Cents, reason: string): boolean {")),
             touch("src/support.ts")),
    Scenario("P4.reordered", "transfer's parameters reordered, amount first",
             billing((TRANSFER, "export function transfer(amount: Cents, from: string, to: string): string {")),
             touch("src/support.ts")),
    Scenario("P5.swapped", "transfer's from and to swapped: the same types, in another order",
             billing((TRANSFER, "export function transfer(to: string, from: string, amount: Cents): string {")),
             touch("src/support.ts")),
    Scenario("P6.removed", "charge's currency parameter removed",
             billing((CHARGE, CHARGE.replace(", currency: string", ""))), touch("src/checkout.ts")),
    Scenario("P7.type_kind", "charge's currency a number instead of a string",
             billing((CHARGE, CHARGE.replace("currency: string", "currency: number"))), touch("src/checkout.ts")),
    Scenario("P8.made_optional", "charge's currency given a default",
             billing((CHARGE, CHARGE.replace("currency: string", 'currency = "EUR"'))), touch("src/checkout.ts")),
    # exports
    Scenario("E1.removed", "transfer removed", billing((TRANSFER_BODY + "\n", "")), touch("src/support.ts")),
    Scenario("E2.moved", "refund moved to refunds.ts, billing.ts not re-exporting it", MOVED, touch("src/support.ts")),
    Scenario("E3.moved_reexported", "refund moved to refunds.ts, re-exported from billing.ts", MOVED_REEXPORTED,
             touch("src/support.ts")),
    Scenario("E4.alias_kept", "charge renamed collect, both exported: export { collect as charge }", billing(
        (CHARGE, CHARGE.replace("function charge", "function collect") + "\nexport { collect as charge }\n")),
        touch("src/checkout.ts")),
    Scenario("E5.alias_kept_local", "charge renamed collect, not exported, export { collect as charge }", billing(
        (CHARGE, CHARGE.replace("export function charge", "function collect") + "\nexport { collect as charge }\n")),
        touch("src/checkout.ts")),
    Scenario("E6.renamed", "charge renamed collect, nothing kept",
             billing((CHARGE, CHARGE.replace("function charge", "function collect"))), touch("src/checkout.ts")),
    Scenario("E7.barrel", "parse removed; audit.ts imports it through index.ts's export *",
             billing((PARSE + "\n", "")), touch("src/audit.ts")),
    # a default export
    Scenario("D1.default_changed", "the default export receipt takes a required currency",
             {"src/receipt.ts": edit(RECEIPT, (RECEIPT_SIG, RECEIPT_SIG.replace("total: number", "total: number, "
                                                                                "currency: string")))},
             touch("src/report.ts")),
    Scenario("D2.default_removed", "receipt a named export instead of the default one",
             {"src/receipt.ts": edit(RECEIPT, ("export default function", "export function"))}, touch("src/report.ts")),
    Scenario("D3.default_optional", "the default export receipt takes an optional currency",
             {"src/receipt.ts": edit(RECEIPT, (RECEIPT_SIG, RECEIPT_SIG.replace("total: number", "total: number, "
                                                                                "currency?: string")))},
             touch("src/report.ts")),
    # a class
    Scenario("C1.method_changed", "Ledger.post takes a required date; checkout.ts calls post",
             billing((POST, "  post(amount: Cents, memo: string, at: Date): void {")), touch("src/checkout.ts")),
    Scenario("C2.method_not_called", "Ledger.post takes a required date; audit.ts calls balance only",
             billing((POST, "  post(amount: Cents, memo: string, at: Date): void {")), touch("src/audit.ts")),
    Scenario("C3.method_removed", "Ledger.balance removed; audit.ts calls it",
             billing(("\n" + BALANCE, "")), touch("src/audit.ts")),
    Scenario("C4.method_added", "Ledger.reset added",
             billing((BALANCE, BALANCE + "\n  reset(): void {\n    this.entries = []\n  }\n")), touch("src/checkout.ts")),
    Scenario("C5.constructor", "Ledger's constructor takes a required owner; audit.ts constructs one",
             billing(("  private entries: Cents[] = []\n",
                      "  private entries: Cents[] = []\n\n  constructor(readonly owner: string) {}\n")),
             touch("src/audit.ts")),
    # types
    Scenario("Y1.alias_equivalent", "subtotal takes number[] instead of Cents[] (Cents is number)",
             billing((SUBTOTAL, SUBTOTAL.replace("prices: Cents[]", "prices: number[]"))), touch("src/report.ts")),
    Scenario("Y2.input_required", "ChargeOptions, quote's input, gets a required region; checkout.ts passes a literal",
             billing((OPTIONS, OPTIONS + "  region: string\n")), touch("src/checkout.ts")),
    Scenario("Y3.input_optional", "ChargeOptions gets an optional region",
             billing((OPTIONS, OPTIONS + "  region?: string\n")), touch("src/checkout.ts")),
    Scenario("Y4.input_unused_removed", "ChargeOptions loses note, which checkout.ts never passes",
             billing((OPTIONS, "  currency: string\n")), touch("src/checkout.ts")),
    # overloads
    Scenario("V1.overload_added", "parse gets an overload for a number", billing(
        (PARSE, "export function parse(text: string): Cents\n" + PARSE_TWO + "export function parse(text: number): Cents\n"
                "export function parse(text: string | number, radix = 10): Cents {\n"
                "  return parseInt(String(text), radix)\n}\n")),
        touch("src/audit.ts")),
    Scenario("V2.overload_removed_called", "parse's overload with a radix removed; B adds a call with a radix",
             billing((PARSE_TWO, "")),
             {"src/audit.ts": text("src/audit.ts") + "\nexport const hex = (text: string) => parse(text, 16)\n"}),
    Scenario("V3.overload_removed_not_called", "parse's overload with a radix removed; audit.ts passes one argument",
             billing((PARSE_TWO, "")), touch("src/audit.ts")),
    # return types
    Scenario("R1.return_kind_arithmetic", "subtotal returns a string; report.ts multiplies its result", billing(
        (SUBTOTAL, "export function subtotal(prices: Cents[]): string {\n"
                   "  return prices.reduce((sum, price) => sum + price, 0).toFixed(2)\n}")),
        touch("src/report.ts")),
    Scenario("R2.return_kind_text", "subtotal returns a string; audit.ts puts its result in a template", billing(
        (SUBTOTAL, "export function subtotal(prices: Cents[]): string {\n"
                   "  return prices.reduce((sum, price) => sum + price, 0).toFixed(2)\n}")),
        touch("src/audit.ts")),
    Scenario("R3.return_inferred", "rate returns a string, its return type not written; report.ts multiplies it",
             {"src/money.ts": edit(MONEY, ("  return RATES[currency] ?? 1\n", "  return (RATES[currency] ?? 1).toFixed(2)\n"))},
             touch("src/report.ts")),
    # controls: A's change breaks nothing B's file does
    Scenario("X1.body", "charge's body changed", billing((CHARGE, CHARGE.replace("amount + fee(amount)",
                                                                                 "Math.max(0, amount + fee(amount))"))),
             touch("src/checkout.ts")),
    Scenario("X2.reformatted", "billing.ts reformatted and commented", {"src/billing.ts": REFORMATTED},
             touch("src/checkout.ts")),
    Scenario("X3.new_export", "a new export, cancel", billing(
        (REFUND_BODY, REFUND_BODY + "\nexport function cancel(id: string): boolean {\n  return id.length > 0\n}\n")),
        touch("src/support.ts")),
    Scenario("X4.internal", "fee, which billing.ts does not export, takes a required rate", billing(
        ("function fee(amount: Cents): Cents {\n  return Math.round(amount * 0.03)",
         "function fee(amount: Cents, rate: number): Cents {\n  return Math.round(amount * rate)"),
        ("amount + fee(amount)", "amount + fee(amount, 0.03)")),
        touch("src/checkout.ts")),
    Scenario("X5.elsewhere", "transfer removed; B edits checkout.ts, which does not use it",
             billing((TRANSFER_BODY + "\n", "")), touch("src/checkout.ts")),
    Scenario("X6.same_name", "charge takes a required note; legacy.ts has a charge of its own and names charge in text",
             billing((CHARGE, CHARGE.replace("currency: string)", "currency: string, note: string)"))),
             touch("src/legacy.ts")),
    # a new file of B's
    Scenario("N1.new_file", "refund takes a required reason; B adds credit.ts, which calls refund",
             billing((REFUND, "export function refund(id: string, amount: Cents, reason: string): boolean {")),
             {"src/credit.ts": 'import { refund } from "./billing"\n\nexport function credit(id: string): boolean {\n'
                               "  return refund(id, 100)\n}\n"}),
]

HELD_OUT = [
    Scenario("H1.renamed_in_place", "transfer's three parameters renamed where they are",
             billing((TRANSFER_BODY, "export function transfer(source: string, target: string, amount: Cents): string {\n"
                                     "  return `${source}->${target}:${amount}`\n}\n")),
             touch("src/support.ts")),
    Scenario("H2.literal_kind", 'charge\'s currency narrowed to "EUR" | "USD"; checkout.ts passes "EUR"',
             billing((CHARGE, CHARGE.replace("currency: string", 'currency: "EUR" | "USD"'))), touch("src/checkout.ts")),
    Scenario("H3.result_passed_on", "subtotal returns a string; legacy.ts passes its result to a number parameter",
             billing((SUBTOTAL, "export function subtotal(prices: Cents[]): string {\n"
                                "  return prices.reduce((sum, price) => sum + price, 0).toFixed(2)\n}")),
             touch("src/legacy.ts")),
    Scenario("H4.input_read_only", "ChargeOptions gets a required region; B's new file only reads one it is given",
             billing((OPTIONS, OPTIONS + "  region: string\n")),
             {"src/describe.ts": 'import type { ChargeOptions } from "./billing"\n\n'
                                 "export function describe(options: ChargeOptions): string {\n"
                                 "  return options.currency\n}\n"}),
    Scenario("H5.namespace_call", "charge's currency removed; B's new file calls billing.charge through a namespace",
             billing((CHARGE, CHARGE.replace(", currency: string", ""))),
             {"src/express.ts": 'import * as billing from "./billing"\n\n'
                                'export const express = (amount: number) => billing.charge(amount, "EUR")\n'}),
    Scenario("H6.two_changes", "transfer removed, and refund takes a required reason",
             billing((TRANSFER_BODY + "\n", ""),
                     (REFUND, "export function refund(id: string, amount: Cents, reason: string): boolean {")),
             touch("src/support.ts")),
    Scenario("H7.inferred_required", "rate, its return type not written, takes a required date",
             {"src/money.ts": edit(MONEY, ("export function rate(currency: string) {",
                                           "export function rate(currency: string, on: Date) {"))},
             touch("src/report.ts")),
    Scenario("H8.method_made_optional", "Ledger.post's memo made optional",
             billing((POST, "  post(amount: Cents, memo?: string): void {")), touch("src/checkout.ts")),
    Scenario("H9.overload_one_removed", "parse's one-argument overload removed; audit.ts calls parse(line)",
             billing(("export function parse(text: string): Cents\n" + PARSE_TWO, PARSE_TWO)), touch("src/audit.ts")),
    Scenario("H10.optional_chain", "Ledger.post takes a required date; B's new file calls ledger?.post",
             billing((POST, "  post(amount: Cents, memo: string, at: Date): void {")),
             {"src/batch.ts": 'import { Ledger } from "./billing"\n\n'
                              "export function batch(ledger: Ledger | undefined): void {\n"
                              '  ledger?.post(1, "batch")\n}\n'}),
    Scenario("H11.default_param_kind", "the default export receipt takes its total as a string",
             {"src/receipt.ts": edit(RECEIPT, (RECEIPT_SIG, RECEIPT_SIG.replace("total: number", "total: string")))},
             touch("src/report.ts")),
    Scenario("H12.compared", "subtotal returns a string; B's new file compares its result with a number",
             billing((SUBTOTAL, "export function subtotal(prices: Cents[]): string {\n"
                                "  return prices.reduce((sum, price) => sum + price, 0).toFixed(2)\n}")),
             {"src/limit.ts": 'import { subtotal } from "./billing"\n\n'
                              "export const over = (prices: number[]) => subtotal(prices) > 100\n"}),
]

SUBTOTAL_TEXT = ("export function subtotal(prices: Cents[]): string {\n"
                 "  return prices.reduce((sum, price) => sum + price, 0).toFixed(2)\n}")
OPTIONS_TS = 'import type { ChargeOptions } from "./billing"\n\n'

SECOND = [
    Scenario("J1.moved_star", "refund moved to refunds.ts, billing.ts re-exporting all of it with export *",
             {"src/billing.ts": edit(BILLING, (REFUND_BODY + "\n", 'export * from "./refunds"\n\n')),
              "src/refunds.ts": REFUNDS_TS},
             touch("src/support.ts")),
    Scenario("J2.reexport_broken", 'cents removed from money.ts; index.ts names it in export { cents } from "./money"',
             {"src/money.ts": edit(MONEY, ("export function cents(amount: number): Cents {\n"
                                           "  return Math.round(amount * 100)\n}\n\n", ""))},
             touch("src/index.ts")),
    Scenario("J3.return_nullable", "subtotal may return undefined; report.ts multiplies its result", billing(
        (SUBTOTAL, "export function subtotal(prices: Cents[]): number | undefined {\n"
                   "  return prices.length ? prices.reduce((sum, price) => sum + price, 0) : undefined\n}")),
        touch("src/report.ts")),
    Scenario("J4.return_nullable_text", "subtotal may return undefined; audit.ts puts its result in a template", billing(
        (SUBTOTAL, "export function subtotal(prices: Cents[]): number | undefined {\n"
                   "  return prices.length ? prices.reduce((sum, price) => sum + price, 0) : undefined\n}")),
        touch("src/audit.ts")),
    Scenario("J5.made_async", "subtotal made async; report.ts multiplies its result", billing(
        (SUBTOTAL, SUBTOTAL.replace("export function subtotal(prices: Cents[]): number",
                                    "export async function subtotal(prices: Cents[]): Promise<number>"))),
        touch("src/report.ts")),
    Scenario("J6.async_condition", "refund made async; support.ts tests its result in an if", billing(
        (REFUND, "export async function refund(id: string, amount: Cents): Promise<boolean> {")),
        touch("src/support.ts")),
    Scenario("J7.arrow_function", "charge rewritten as an arrow function, its signature the same",
             billing((CHARGE, "export const charge = (amount: Cents, currency: string): Cents => amount + fee(amount)\n")),
             touch("src/checkout.ts")),
    Scenario("J8.alias_const", "charge renamed collect, kept as export const charge = collect", billing(
        (CHARGE, CHARGE.replace("function charge", "function collect") + "\nexport const charge = collect\n")),
        touch("src/checkout.ts")),
    Scenario("J9.options_object", "refund takes one object { id, amount } instead of two parameters", billing(
        (REFUND, "export function refund({ id, amount }: { id: string; amount: Cents }): boolean {")),
        touch("src/support.ts")),
    Scenario("J10.property_read_removed", "ChargeOptions loses note; B's new file reads options.note",
             billing((OPTIONS, "  currency: string\n")),
             {"src/notes.ts": OPTIONS_TS + "export function noteOf(options: ChargeOptions): string {\n"
                                           '  return options.note ?? ""\n}\n'}),
    Scenario("J11.import_renamed", "charge's currency removed; B's new file imports charge as pay and calls it",
             billing((CHARGE, CHARGE.replace(", currency: string", ""))),
             {"src/pay.ts": 'import { charge as pay } from "./billing"\n\n'
                            'export const settle = (amount: number) => pay(amount, "EUR")\n'}),
    Scenario("J12.rest_parameter", "subtotal takes its prices as a rest parameter; report.ts passes an array",
             billing((SUBTOTAL, SUBTOTAL.replace("(prices: Cents[])", "(...prices: Cents[])"))),
             touch("src/report.ts")),
    Scenario("J13.getter", "Ledger.balance made a getter; audit.ts calls ledger.balance()",
             billing(("  balance(): Cents {", "  get balance(): Cents {")), touch("src/audit.ts")),
    Scenario("J14.alias_narrowed", 'charge\'s currency typed Currency, "EUR" | "USD"; checkout.ts passes "EUR"',
             billing((CHARGE, 'export type Currency = "EUR" | "USD"\n\n' + CHARGE.replace("currency: string",
                                                                                       "currency: Currency"))),
             touch("src/checkout.ts")),
    Scenario("J15.readonly_array", "subtotal takes readonly Cents[]",
             billing((SUBTOTAL, SUBTOTAL.replace("(prices: Cents[])", "(prices: readonly Cents[])"))),
             touch("src/report.ts")),
    Scenario("J16.result_returned", "subtotal returns a string; B's new file returns its result as a number",
             billing((SUBTOTAL, SUBTOTAL_TEXT)),
             {"src/total.ts": 'import { subtotal } from "./billing"\n\n'
                              "export function total(prices: number[]): number {\n  return subtotal(prices)\n}\n"}),
    Scenario("J17.type_renamed", "ChargeOptions renamed QuoteOptions; B's new file types a constant ChargeOptions",
             billing(("export interface ChargeOptions {", "export interface QuoteOptions {"),
                     ("options: ChargeOptions", "options: QuoteOptions")),
             {"src/options.ts": OPTIONS_TS + 'export const euros: ChargeOptions = { currency: "EUR" }\n'}),
    Scenario("J18.constructor_optional", "Ledger's constructor takes an optional owner; audit.ts constructs one",
             billing(("  private entries: Cents[] = []\n",
                      "  private entries: Cents[] = []\n\n  constructor(readonly owner?: string) {}\n")),
             touch("src/audit.ts")),
    Scenario("J19.default_and_named", "receipt exported by name as well as by default",
             {"src/receipt.ts": RECEIPT + "\nexport { receipt }\n"}, touch("src/report.ts")),
    Scenario("J20.strict_equal", "subtotal returns a string; B's new file checks whether its result === 0",
             billing((SUBTOTAL, SUBTOTAL_TEXT)),
             {"src/empty.ts": 'import { subtotal } from "./billing"\n\n'
                              "export const empty = (prices: number[]) => subtotal(prices) === 0\n"}),
]
NULLABLE = ("export function subtotal(prices: Cents[]): number | undefined {\n"
            "  return prices.length ? prices.reduce((sum, price) => sum + price, 0) : undefined\n}")
CENTS = "export function cents(amount: number): Cents {\n  return Math.round(amount * 100)\n}\n"

THIRD = [
    Scenario("K1.method_async_returned", "Ledger.balance made async; B's new file returns its result as Cents",
             billing(("  balance(): Cents {", "  async balance(): Promise<Cents> {")),
             {"src/closing.ts": 'import { Ledger } from "./billing"\nimport type { Cents } from "./money"\n\n'
                                "export function closing(ledger: Ledger): Cents {\n  return ledger.balance()\n}\n"}),
    Scenario("K2.method_nullable_text", "Ledger.balance may return undefined; audit.ts puts it in a template",
             billing(("  balance(): Cents {", "  balance(): Cents | undefined {")), touch("src/audit.ts")),
    Scenario("K3.nullable_passed_own", "subtotal may return undefined; B's new file passes it to a function of its own",
             billing((SUBTOTAL, NULLABLE)),
             {"src/round.ts": 'import { subtotal } from "./billing"\n\nfunction whole(amount: number): number {\n'
                              "  return Math.round(amount)\n}\n\n"
                              "export const rounded = (prices: number[]) => whole(subtotal(prices))\n"}),
    Scenario("K4.nullable_defaulted", "subtotal may return undefined; B's new file defaults it with ?? 0",
             billing((SUBTOTAL, NULLABLE)),
             {"src/safe.ts": 'import { subtotal } from "./billing"\n\n'
                             "export const gross = (prices: number[]) => (subtotal(prices) ?? 0) * 1.2\n"}),
    Scenario("K5.moved_star_reexported", "cents moved to units.ts, money.ts re-exporting it with export *; "
                                         'index.ts names it in export { cents } from "./money"',
             {"src/money.ts": edit(MONEY, (CENTS + "\n", 'export * from "./units"\n\n')),
              "src/units.ts": 'import type { Cents } from "./money"\n\n' + CENTS},
             touch("src/index.ts")),
    Scenario("K6.reexport_renamed_removed", "transfer removed; B's new file re-exports it as send",
             billing((TRANSFER_BODY + "\n", "")), {"src/api.ts": 'export { transfer as send } from "./billing"\n'}),
    Scenario("K7.rest_of_element", "refund's amount made a rest parameter of amounts; support.ts passes one", billing(
        (REFUND_BODY, "export function refund(id: string, ...amounts: Cents[]): boolean {\n"
                      "  return id.length > 0 && amounts.every((amount) => amount > 0)\n}\n")),
        touch("src/support.ts")),
    Scenario("K8.compared_with_variable", "subtotal returns a string; B's new file compares it with a number it is given",
             billing((SUBTOTAL, SUBTOTAL_TEXT)),
             {"src/cap.ts": 'import { subtotal } from "./billing"\n\n'
                            "export const capped = (prices: number[], cap: number) => subtotal(prices) > cap\n"}),
    Scenario("K9.assigned_then_used", "subtotal returns a string; B's new file keeps it in a const and multiplies it",
             billing((SUBTOTAL, SUBTOTAL_TEXT)),
             {"src/vat.ts": 'import { subtotal } from "./billing"\n\nexport function vat(prices: number[]): number {\n'
                            "  const net = subtotal(prices)\n  return net * 0.2\n}\n"}),
    Scenario("K10.async_callback", "cents made async; B's new file maps amounts with it into a number[]",
             {"src/money.ts": edit(MONEY, ("export function cents(amount: number): Cents {",
                                           "export async function cents(amount: number): Promise<Cents> {"))},
             {"src/prices.ts": 'import { cents } from "./money"\n\n'
                               "export const inCents = (amounts: number[]): number[] => amounts.map(cents)\n"}),
    Scenario("K11.input_made_optional_read", "ChargeOptions.currency made optional; B's new file upper-cases it",
             billing((OPTIONS, "  currency?: string\n  note?: string\n")),
             {"src/code.ts": OPTIONS_TS + "export const code = (options: ChargeOptions) => options.currency.toUpperCase()\n"}),
    Scenario("K12.method_to_arrow", "Ledger.post made an arrow function property, its signature the same",
             billing((POST + "\n    this.entries.push(amount)\n  }\n",
                      "  post = (amount: Cents, memo: string): void => {\n    this.entries.push(amount)\n  }\n")),
             touch("src/checkout.ts")),
]
ALL = SCENARIOS + HELD_OUT + SECOND + THIRD
