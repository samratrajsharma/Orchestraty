"""Additional Python cases and their labels, written before running the sample.

The scenario label describes what the two changes mean together. The finding labels
describe what a call about the named file would mean. A false finding label tests
that the sample stays silent on that rule and file.
"""
from team_sample import catalog

REAL, HARMLESS, FALSE = "real", "harmless", "false"
BILLING, REFUNDS, REPORTS = "shop/billing.py", "shop/refunds.py", "shop/reports.py"
PRICING, RECEIPT = "shop/pricing.py", "shop/receipt.py"
PRICE = catalog.text(PRICING)


def refunds(expression, name="charge"):
    return {REFUNDS: f"from shop.billing import {name}\n\n\ndef refund():\n    return {expression}\n"}


def reports(*body):
    return {REPORTS: "from shop.billing import Invoice\n\n\ndef report():\n"
            + "".join(f"    {line}\n" for line in body)}


def receipt(expression):
    return {RECEIPT: "from shop.pricing import subtotal\n\n\ndef receipt():\n"
            f"    return {expression}\n"}


def billing(old, new):
    return {BILLING: catalog.BILLING.replace(old, new)}


RENAMED = billing("def charge(", "def collect(")
RENAMED_ALIAS = {BILLING: RENAMED[BILLING].replace("\n\nclass Invoice:", "\n\ncharge = collect\n\n\nclass Invoice:")}
MOVE = {**billing(catalog.CHARGE, ""), "shop/payments.py": catalog.CHARGE}
MOVE_ALIAS = {**MOVE, **billing(catalog.CHARGE, "from shop.payments import charge\n\n\n")}
KEYWORD = catalog.signature('def charge(amount, *, currency="EUR", retries=0):')
METHOD_KEYWORD = billing("def total(self, tax):", "def total(self, *, tax):")
CLASS_METHOD = billing(catalog.TOTAL, "\n    @classmethod\n    def total(cls, tax):\n        return 5 * (1 + tax)\n")


CASES = (
    (catalog.Scenario("P01.rename_old_import", RENAMED, edits=catalog.K1), REAL,
     "The edited refund still imports charge, whose old name no longer exists.", (("O4", REFUNDS, REAL),)),
    (catalog.Scenario("P02.rename_keeps_alias", RENAMED_ALIAS, edits=catalog.K1), HARMLESS,
     "The charge alias keeps the old import and its calling convention available.", (("O4", REFUNDS, FALSE),)),
    (catalog.Scenario("P03.rename_caller_adapted", RENAMED, edits=refunds("collect(9)", "collect")), HARMLESS,
     "The changed caller imports and calls the replacement name in the combined code.", (("O4", REFUNDS, FALSE),)),
    (catalog.Scenario("P04.move_without_reexport", MOVE, edits=refunds('charge(9, "USD")')), REAL,
     "The old module no longer exports charge, so its remaining import needs to move.", (("O3", REFUNDS, REAL),)),
    (catalog.Scenario("P05.move_with_reexport", MOVE_ALIAS, edits=refunds('charge(9, "USD")')), HARMLESS,
     "Re-exporting charge at the old module preserves the existing import and call.", (("O3", REFUNDS, FALSE),)),
    (catalog.Scenario("P06.move_and_keyword_only", {**MOVE, "shop/payments.py": KEYWORD[BILLING].split("\n\nclass")[0]},
                      edits=refunds('charge(9, "USD")')), REAL,
     "The old import is gone and its positional currency argument also needs an update.", (("O3", REFUNDS, REAL),)),
    (catalog.Scenario("P07.default_added", catalog.signature('def charge(amount=0, currency="EUR", *, retries=0):'),
                      edits=refunds('charge(9, "USD")')), HARMLESS,
     "Adding a default for amount preserves explicitly supplied amounts.", (("O3", REFUNDS, FALSE),)),
    (catalog.Scenario("P08.keyword_only_named", KEYWORD, edits=refunds('charge(9, currency="USD")')), HARMLESS,
     "The edited caller already passes currency by keyword.", (("O3", REFUNDS, FALSE),)),
    (catalog.Scenario("P09.keyword_only_positional", KEYWORD, edits=refunds('charge(9, "USD")')), REAL,
     "The two positional arguments exceed the new single positional slot.", (("O3", REFUNDS, REAL),)),
    (catalog.Scenario("P10.keyword_only_one_unpacked", KEYWORD, edits=refunds("charge(*(9,))")), HARMLESS,
     "The literal tuple supplies one positional argument and currency still has its default.", (("O3", REFUNDS, FALSE),)),
    (catalog.Scenario("P11.return_widened", {PRICING: PRICE.replace("-> int:", "-> int | float:")},
                      edits=receipt("str(subtotal(9))")), HARMLESS,
     "The implementation still returns an integer and display accepts either annotated type.", (("O3", RECEIPT, FALSE),)),
    (catalog.Scenario("P12.return_str_breaks_arithmetic",
                      {PRICING: PRICE.replace("-> int:", "-> str:")
                                     .replace("return max(cents, minimum) * multiplier",
                                              "return str(max(cents, minimum) * multiplier)")},
                      edits=receipt("subtotal(9) + 1")), REAL,
     "Adding an integer to the new string result raises TypeError.", (("O3", RECEIPT, REAL),)),
    (catalog.Scenario("P13.return_annotation_removed", {PRICING: PRICE.replace(" -> int", "")},
                      edits=receipt("subtotal(9) + 1")), HARMLESS,
     "Removing the annotation leaves the integer result and the arithmetic unchanged.", (("O3", RECEIPT, FALSE),)),
    (catalog.Scenario("P14.method_renamed", billing("def total(", "def sum_total("),
                      edits=reports("invoice: Invoice = Invoice(7)", "return invoice.total(0.2)")), REAL,
     "The typed instance still calls the removed Invoice.total name.", (("O4", REPORTS, REAL),)),
    (catalog.Scenario("P15.method_keyword_only_named", METHOD_KEYWORD,
                      edits=reports("invoice: Invoice = Invoice(7)", "return invoice.total(tax=0.2)")), HARMLESS,
     "The typed instance already passes the tax argument by keyword.", (("O3", REPORTS, FALSE),)),
    (catalog.Scenario("P16.method_keyword_only_positional", METHOD_KEYWORD,
                      edits=reports("invoice: Invoice = Invoice(7)", "return invoice.total(0.2)")), REAL,
     "The instance call still passes tax positionally after it becomes keyword-only.", (("O3", REPORTS, REAL),)),
    (catalog.Scenario("P17.method_on_constructor_result", METHOD_KEYWORD,
                      edits=reports("return Invoice(7).total(0.2)")), REAL,
     "The constructed instance also passes tax positionally to the keyword-only method.", (("O3", REPORTS, REAL),)),
    (catalog.Scenario("P18.classmethod_on_class", CLASS_METHOD,
                      edits=reports("return Invoice.total(Invoice(5), 0.25)")), REAL,
     "The classmethod already receives cls, so the explicit instance becomes an extra argument.", (("O3", REPORTS, REAL),)),
    (catalog.Scenario("P19.classmethod_on_instance", CLASS_METHOD,
                      edits=reports("invoice: Invoice = Invoice(5)", "return invoice.total(0.25)")), HARMLESS,
     "The instance call still supplies one tax argument and this invoice has the same total.", (("O3", REPORTS, FALSE),)),
    (catalog.Scenario("P20.same_function_disjoint", {PRICING: PRICE.replace("int(amount)", "int(round(amount))")},
                      edits={PRICING: PRICE.replace("* multiplier\n", "* multiplier + 1\n")}), HARMLESS,
     "Rounding the input and adding a fee to the result change separate lines and compose.", (("O2", PRICING, HARMLESS),)),
    (catalog.Scenario("P21.same_function_conflict", {PRICING: PRICE.replace("multiplier = 1", "multiplier = 2")},
                      edits={PRICING: PRICE.replace("multiplier = 1", "multiplier = 3")}), REAL,
     "The two incompatible multipliers replace the same assignment and need a decision.", (("O2", PRICING, REAL),)),
    (catalog.Scenario("P22.same_function_identical", {PRICING: PRICE.replace("minimum = 0", "minimum = 10")},
                      edits={PRICING: PRICE.replace("minimum = 0", "minimum = 10")}), HARMLESS,
     "Both people make the identical edit to the minimum and Git can keep it once.", (("O2", PRICING, HARMLESS),)),
    (catalog.Scenario("P23.unrelated_same_name", RENAMED,
                      edits={RECEIPT: "def charge(amount):\n    return amount\n\n\ndef receipt():\n    return charge(9)\n"}),
     FALSE, "The local function named charge is distinct from the renamed import.", (("O4", RECEIPT, FALSE),)),
    (catalog.Scenario("P24.import_without_call", RENAMED,
                      edits={REFUNDS: "from shop.billing import charge\n\n\ndef refund():\n    return 9\n"}), REAL,
     "The stale from-import fails as soon as Python loads the edited module, even without a call.", (("O4", REFUNDS, REAL),)),
)
