"""Hand-labelled routes, plans and team-aware local callers for the sample."""

from team_sample import catalog
from team_sample.catalog import Scenario

REAL, HARMLESS, FALSE = "real", "harmless", "false"
API, BILLING, REFUNDS, REPORTS = "shop/api.py", "shop/billing.py", "shop/refunds.py", "shop/reports.py"
API_TEXT, REFUNDS_TEXT = catalog.API, catalog.REFUNDS
BASE_ROUTE = '@app.post("/refunds")'
OTHER_APP = "shop/ops_api.py"
PLAN_CHANGE = {"shop/notes.py": "NOTE = 2\n"}


def endpoint(method, path, handler, response, parameters=""):
    return f'\n\n@app.{method}("{path}")\ndef {handler}({parameters}):\n    return {response}\n'


def api_route(decorator):
    return {API: API_TEXT.replace(BASE_ROUTE, decorator)}


def add_route(method, path, handler, response, parameters=""):
    return {API: API_TEXT + endpoint(method, path, handler, response, parameters)}


SAME_HEALTH = add_route("get", "/health", "health", '{"alive": True}')
REGION_REQUIRED = catalog.signature('def charge(amount, currency="EUR", *, retries=0, region):')
REGION_OPTIONAL = catalog.signature('def charge(amount, currency="EUR", *, retries=0, region=None):')
REFUND_FIXED = REFUNDS_TEXT.replace("charge(a, currency=c)", 'charge(a, currency=c, region="EU")')
FLAT_FIXED = REFUND_FIXED.replace("charge(10)", 'charge(10, region="EU")')

# Each case gives its ground truth, a one-line reason, and the labelled candidate findings.
CASES = (
    (
        Scenario("Q01.duplicate_endpoint", add_route("post", "/refunds/audit", "write_audit", '{"recorded": True}'),
                 edits=add_route("post", "/refunds/audit", "start_audit", '{"scheduled": True}')),
        REAL, "Two different handlers would occupy the same method and path on one app.",
        (("O5", API, REAL),),
    ),
    (
        Scenario("Q02.divergent_route_paths", api_route('@app.post("/refund")'),
                 edits=api_route('@app.post("/refund-orders")')),
        REAL, "Both replace the existing POST endpoint with different paths, so one change would be lost.",
        (("O5", API, REAL),),
    ),
    (
        Scenario("Q03.remove_versus_remethod", {API: API_TEXT.split(BASE_ROUTE)[0]},
                 edits=api_route('@app.put("/refunds")')),
        REAL, "Deleting the handler would discard the other person's change from POST to PUT.",
        (("O5", API, REAL),),
    ),
    (
        Scenario("Q04.same_path_different_methods", api_route('@app.post("/refund-orders")'),
                 edits=add_route("get", "/refunds", "list_refunds", "[]")),
        FALSE, "Moving POST and adding GET can both ship because the old path has different HTTP methods.",
        (("O5", API, FALSE),),
    ),
    (
        Scenario("Q05.identical_endpoint", SAME_HEALTH, edits=SAME_HEALTH),
        HARMLESS, "Both copies add exactly the same endpoint and implementation, so merging keeps it once.",
        (("O5", API, HARMLESS),),
    ),
    (
        Scenario("Q06.new_route_destination", api_route('@app.post("/refund-ledger")'),
                 edits=add_route("post", "/refund-ledger", "append_ledger", '{"appended": True}')),
        REAL, "The new destination of the moved POST endpoint collides with the new ledger handler.",
        (("O5", API, REAL),),
    ),
    (
        Scenario("Q07.separate_apps", SAME_HEALTH,
                 edits={OTHER_APP: "from fastapi import FastAPI\n\napp = FastAPI()\n"
                                   + endpoint("get", "/health", "ops_health", '{"worker": True}')}),
        FALSE, "Two separately served FastAPI apps can each expose their own GET /health.",
        (("O5", OTHER_APP, FALSE),),
    ),
    (
        Scenario("Q08.renamed_route_capture",
                 add_route("get", "/refunds/{rid}", "lookup_refund", '{"rid": rid}', "rid: str"),
                 edits=add_route("get", "/refunds/{ref}", "get_refund", '{"ref": ref}', "ref: str")),
        REAL, "Renaming an untyped capture leaves the same URL pattern, so the two GET handlers compete.",
        (("O5", API, REAL),),
    ),
    (
        Scenario("Q09.same_declared_file", PLAN_CHANGE, declare=(REFUNDS,), claims=(("file", REFUNDS, ""),)),
        REAL, "Alice's file reservation and Bob's file plan cover the same work before either edits it.",
        (("O7", REFUNDS, REAL),),
    ),
    (
        Scenario("Q10.claim_matches_twice", PLAN_CHANGE, declare=(REFUNDS,),
                 claims=(("area", "shop", ""), ("file", REFUNDS, ""))),
        REAL, "The folder and file claims both meet the same declared file, which needs a single warning.",
        (("O7", REFUNDS, REAL),),
    ),
    (
        Scenario("Q11.symbol_inside_declared_file", PLAN_CHANGE, declare=(BILLING,),
                 claims=(("symbol", f"{BILLING}::Invoice.total", BILLING),)),
        REAL, "A plan for the whole billing file covers the claimed method.",
        (("O7", BILLING, REAL),),
    ),
    (
        Scenario("Q12.two_files_inside_declared_area", PLAN_CHANGE, declare=("shop",),
                 claims=(("file", REFUNDS, ""), ("file", REPORTS, ""))),
        REAL, "Bob plans the whole shop folder, which includes both of Alice's reserved files.",
        (("O7", REFUNDS, REAL), ("O7", REPORTS, REAL)),
    ),
    (
        Scenario("Q13.sibling_prefix_is_disjoint", PLAN_CHANGE, declare=("shopper/notes.py",),
                 edits={"shopper/notes.py": "NOTE = 1\n"}, claims=(("area", "shop", ""),)),
        FALSE, "The shopper folder shares a spelling prefix with shop and lies outside the reserved tree.",
        (("O7", "shopper/notes.py", FALSE),),
    ),
    (
        Scenario("Q14.edit_is_not_a_declaration", PLAN_CHANGE, edits=catalog.K1,
                 claims=(("file", REFUNDS, ""),)),
        FALSE, "Bob's edit alone can receive a claim notice but does not create an O7 shared plan.",
        (("O7", REFUNDS, FALSE),),
    ),
    (
        Scenario("Q15.all_callers_fixed_by_teammate", {REFUNDS: FLAT_FIXED}, edits=REGION_REQUIRED, local_o6=True),
        FALSE, "Alice supplies the new required region in both existing calls, so Bob has no caller left behind.",
        (("O6", BILLING, FALSE),),
    ),
    (
        Scenario("Q16.one_caller_fixed_by_teammate", {REFUNDS: REFUND_FIXED}, edits=REGION_REQUIRED, local_o6=True),
        REAL, "Alice repairs refund, but flat still needs the new region in the caller file she is editing.",
        (("O3", REFUNDS, REAL), ("O6", BILLING, REAL)),
    ),
    (
        Scenario("Q17.optional_argument_no_caller_left", catalog.K1, edits=REGION_OPTIONAL, local_o6=True),
        FALSE, "An added optional region argument leaves the old calls valid and gives Bob no O6 work.",
        (("O6", BILLING, FALSE),),
    ),
    (
        Scenario("Q18.edited_caller_still_broken", catalog.K1, edits=REGION_REQUIRED, local_o6=True),
        REAL, "Alice's input normalization fixes neither old call, so Bob still has callers left behind.",
        (("O3", REFUNDS, REAL), ("O6", BILLING, REAL)),
    ),
)
