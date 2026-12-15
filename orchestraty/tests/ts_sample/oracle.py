"""The oracle of the TypeScript sample: for each scenario, the findings session B should get about
session A's change, in the files B is changing. It was written from what each change does to
B's file (would B's code break, or do something else, once both branches are merged?), before
the sample was first run, and is not changed to fit what the code gives.

    ORACLE[scenario id] -> [(rule, file)]

`[]` means silence is expected. Only O2 to O4 are counted, and only findings about a file B is
changing: a latent finding (a file B is not changing) is not shown, and O1 (the same file) is
weak, for orch status only.
"""
CHECKOUT, SUPPORT, REPORT, AUDIT = "src/checkout.ts", "src/support.ts", "src/report.ts", "src/audit.ts"

ORACLE = {
    "P1.renamed": [],                             # calls pass arguments by position: a name is no contract
    "P2.optional_added": [],
    "P3.required_added": [("O3", SUPPORT)],       # refund(id, 500) lacks the reason
    "P4.reordered": [("O3", SUPPORT)],            # transfer("shop", id, 500): "shop" is no amount
    "P5.swapped": [("O3", SUPPORT)],              # compiles, and the money goes the other way
    "P6.removed": [("O3", CHECKOUT)],             # charge(amount, "EUR"): one argument too many
    "P7.type_kind": [("O3", CHECKOUT)],           # charge(amount, "EUR"): "EUR" is no number
    "P8.made_optional": [],
    "E1.removed": [("O4", SUPPORT)],              # the import of transfer fails
    "E2.moved": [("O4", SUPPORT)],                # the import of refund from billing fails
    "E3.moved_reexported": [],                    # billing still exports refund
    "E4.alias_kept": [],                          # charge is still exported, the same function
    "E5.alias_kept_local": [],
    "E6.renamed": [("O4", CHECKOUT)],             # the import of charge fails
    "E7.barrel": [("O4", AUDIT)],                 # index.ts re-exports billing.ts: the import fails
    "D1.default_changed": [("O3", REPORT)],       # receipt(id, n) lacks the currency
    "D2.default_removed": [("O4", REPORT)],       # import receipt from "./receipt": no default export
    "D3.default_optional": [],
    "C1.method_changed": [("O3", CHECKOUT)],      # ledger.post(paid, "checkout") lacks the date
    "C2.method_not_called": [],                   # audit.ts makes a Ledger and calls balance only
    "C3.method_removed": [("O3", AUDIT)],         # ledger.balance() is gone
    "C4.method_added": [],
    "C5.constructor": [("O3", AUDIT)],            # new Ledger() lacks the owner
    "Y1.alias_equivalent": [],                    # Cents is number
    "Y2.input_required": [("O3", CHECKOUT)],      # quote(paid, { currency: "EUR" }) lacks the region
    "Y3.input_optional": [],
    "Y4.input_unused_removed": [],                # checkout.ts never passes note
    "V1.overload_added": [],
    "V2.overload_removed_called": [("O3", AUDIT)],  # parse(text, 16): no overload takes a radix
    "V3.overload_removed_not_called": [],         # parse(line) still has its overload
    "R1.return_kind_arithmetic": [("O3", REPORT)],  # subtotal(prices) * 1.2 on a string
    "R2.return_kind_text": [],                    # `${subtotal(amounts)}` takes a string as well
    "R3.return_inferred": [("O3", REPORT)],       # amount * rate(currency) on a string
    "X1.body": [],
    "X2.reformatted": [],
    "X3.new_export": [],
    "X4.internal": [],                            # fee is not exported
    "X5.elsewhere": [],                           # checkout.ts does not use transfer
    "X6.same_name": [],                           # legacy.ts's charge is its own; the others are text
    "N1.new_file": [("O3", "src/credit.ts")],     # refund(id, 100) lacks the reason
    # held out: written after the fixes the forty above led to, and labelled before they first ran
    "H1.renamed_in_place": [],
    "H2.literal_kind": [],                        # "EUR" is still one of them
    "H3.result_passed_on": [("O3", "src/legacy.ts")],   # its own charge(amount: number) gets a string
    "H4.input_read_only": [],                     # describe reads currency, which every ChargeOptions has
    "H5.namespace_call": [("O3", "src/express.ts")],    # billing.charge(amount, "EUR"): one argument too many
    "H6.two_changes": [("O4", SUPPORT), ("O3", SUPPORT)],
    "H7.inferred_required": [("O3", REPORT)],     # rate(currency) lacks the date
    "H8.method_made_optional": [],
    "H9.overload_one_removed": [("O3", AUDIT)],   # parse(line): no overload takes one argument
    "H10.optional_chain": [("O3", "src/batch.ts")],     # ledger?.post(1, "batch") lacks the date
    "H11.default_param_kind": [("O3", REPORT)],   # receipt(id, prices.length): a number is no string
    "H12.compared": [("O3", "src/limit.ts")],     # subtotal(prices) > 100 on a string
    # the second round: common refactors the 52 above do not cover, labelled before they first ran
    "J1.moved_star": [],                          # billing.ts still exports refund, through export *
    "J2.reexport_broken": [("O4", "src/index.ts")],     # export { cents } from "./money": there is none
    "J3.return_nullable": [("O3", REPORT)],       # subtotal(prices) * 1.2: possibly undefined
    "J4.return_nullable_text": [],                # a template takes undefined as well
    "J5.made_async": [("O3", REPORT)],            # subtotal(prices) * 1.2 on a Promise
    "J6.async_condition": [("O3", SUPPORT)],      # if (refund(id, 500)): a Promise is always true
    "J7.arrow_function": [],
    "J8.alias_const": [],                         # charge is still exported, the same function
    "J9.options_object": [("O3", SUPPORT)],       # refund(id, 500): one object expected
    "J10.property_read_removed": [("O3", "src/notes.ts")],   # options.note is gone
    "J11.import_renamed": [("O3", "src/pay.ts")],        # pay(amount, "EUR"): one argument too many
    "J12.rest_parameter": [("O3", REPORT)],       # subtotal(prices): an array is no Cents
    "J13.getter": [("O3", AUDIT)],                # ledger.balance(): a number is not callable
    "J14.alias_narrowed": [],                     # "EUR" is a Currency
    "J15.readonly_array": [],                     # a Cents[] is a readonly Cents[]
    "J16.result_returned": [("O3", "src/total.ts")],     # a string returned as a number
    "J17.type_renamed": [("O4", "src/options.ts")],      # the import of ChargeOptions fails
    "J18.constructor_optional": [],
    "J19.default_and_named": [],
    "J20.strict_equal": [("O3", "src/empty.ts")],        # subtotal(prices) === 0: a string is never 0
    # the third round: written after the fixes the second led to, labelled before they first ran
    "K1.method_async_returned": [("O3", "src/closing.ts")],     # a Promise returned as Cents
    "K2.method_nullable_text": [],                # a template takes undefined as well
    "K3.nullable_passed_own": [("O3", "src/round.ts")],         # whole(subtotal(prices)): possibly undefined
    "K4.nullable_defaulted": [],                  # subtotal(prices) ?? 0 is a number
    "K5.moved_star_reexported": [],               # money.ts still exports cents, through export *
    "K6.reexport_renamed_removed": [("O4", "src/api.ts")],      # export { transfer as send }: there is none
    "K7.rest_of_element": [],                     # refund(id, 500) passes one amount
    "K8.compared_with_variable": [("O3", "src/cap.ts")],        # subtotal(prices) > cap: a string and a number
    "K9.assigned_then_used": [("O3", "src/vat.ts")],            # net * 0.2 on a string
    "K10.async_callback": [("O3", "src/prices.ts")],            # amounts.map(cents) is a Promise<number>[]
    "K11.input_made_optional_read": [("O3", "src/code.ts")],    # options.currency is possibly undefined
    "K12.method_to_arrow": [],                    # ledger.post(paid, "checkout") still calls it
}
