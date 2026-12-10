"""Merged plan lines, and the checks a multi-showroom build needed (2026-12).

A real proposal came in with five avails files, one per showroom, five
audience rows each. The notes asked for one consumer line per showroom
(three audience rows as one OR audience) and one commercial line (the
contractor and architect rows across all five showrooms). The app had no
way to draft "these rows are one line": every row became its own line at
the merged line's full count, the rest sat at $0, the deck's totals were
more than double the notes', and Generate asked for 21 separate ticks.

Synthetic throughout (QA-TEST names, made-up audiences, ZIPs and figures).
Every expected figure is worked by hand from the notes below, never read
back from the app:

  Good, a month:   5 consumer lines x 42,000 x $32/1000 = 5 x $1,344 = $6,720
                   commercial 90,000 x $32/1000                      = $2,880
                   retargeting 200,000 x $5.50/1000                  = $1,100
                                                                      $10,700
  Better, a month: 5 x 70,000 x $32/1000 = 5 x $2,240 = $11,200
                   150,000 x $32/1000                 =  $4,800
                   300,000 x $5.50/1000               =  $1,650
                                                        $17,650

    python tests/test_merged_lines.py
"""
import copy
import os
import sys
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.chdir(REPO)
os.environ.setdefault("PROPOSAL_BUILDER_TEST_MODE", "1")
os.environ.setdefault("PROPOSAL_BUILDER_TODAY", "2026-12-09")

import db                                      # noqa: E402
db.fetch_audiences = lambda: (None, "stubbed for test isolation")

import app                                     # noqa: E402
import avails_grid                             # noqa: E402
import targeting_groups as tg                  # noqa: E402

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}{'  -- ' + str(detail) if detail else ''}")
        failures.append(label)


CLIENT = "QA-TEST-Harbor Flooring"
STORES = ["Northfield", "Easton", "Southport", "Westbrook", "Midvale"]
CONSUMER = [["RETAIL Home Services Flooring", "HH Income 150K Plus"],
            ["LIFESTAGE New Mover or Homeowner", "HH Income 150K Plus"],
            ["RETAIL Home Remodel", "HH Income 150K Plus"]]
COMMERCIAL = [["DEMO Career Contractor"], ["DEMO Career Architects"]]
# Monthly avails per row, the same in every store (stated here, by hand).
AVAILS = {0: 300_000, 1: 250_000, 2: 260_000, 3: 320_000, 4: 350_000}
MONTHS = 3
CTV_CPM, RT_CPM = 32.0, 5.50
AREA = "All five showroom areas"

NOTES = f"""{CLIENT}: five showrooms ({', '.join(STORES)}), one avails file each.
Flight Jan 1 - Mar 31, 2027, billed monthly. Two options, Good and Better.
Consumer: ONE line per showroom, merging its three consumer audiences (flooring intenders,
new movers/homeowners, home remodel -- any of them, $150K+ income).
Commercial: ONE line merging the contractor and architect rows across all five showrooms.
Good: 42,000 impressions a month on each consumer line, 90,000 a month on the commercial
line, plus 200,000 retargeting display impressions a month, {AREA}. Total $10,700/month.
Better: 70,000 a month on each consumer line, 150,000 a month on the commercial line, plus
300,000 retargeting display impressions a month, {AREA}. Total $17,650/month.
"""
GOOD_TOTAL, BETTER_TOTAL = 10_700, 17_650        # the notes' own figures


def gid(store, row):
    return f"g{store}{row}"


def groups():
    rows = []
    for s, store in enumerate(STORES):
        zips = [f"2{s}{n:03d}" for n in range(1, 5)]
        for r, terms in enumerate(CONSUMER + COMMERCIAL):
            rows.append({
                "id": gid(s, r), "op": "AND", "name": f"{store} 10-mi radius", "terms": list(terms),
                "geo_def": {"kind": "zips", "zips": zips}, "resolved_zips": list(zips),
                "resolved_markets": ["baltimore"],
                "entity_id": gid(s, r), "entity_label": "", "entity_locked": False,
                "avails_monthly": AVAILS[r], "avails_full_flight": AVAILS[r],
                "avails_doc_monthly": AVAILS[r], "avails_doc_full_flight": AVAILS[r],
                "avails_doc_start": "2027-01-01", "avails_doc_end": "2027-01-31",
                "include_in_plan": False, "include_locked": False,
                "color": "#4C78A8", "color_locked": False,
                "avails_source": f"RFPID-90000{s}", "avails_rfpi": f"900{s}{r}",
                "avails_geo_raw": store, "avails_geo_variant": store,
                "avails_geo_label": f"{store} 10-mi radius",
            })
    return rows


def merged(consumer, commercial):
    lines = [{"label": f"Consumer, {store}", "ids": [gid(s, r) for r in range(3)],
              "geo_label": None, "allocation": {"impressions": consumer, "period": "month"}}
             for s, store in enumerate(STORES)]
    lines.append({"label": "Commercial",
                  "ids": [gid(s, r) for s in range(5) for r in (3, 4)],
                  "geo_label": AREA, "allocation": {"impressions": commercial, "period": "month"}})
    return lines


def option(name, total, consumer, commercial, retargeting, rt_line=None):
    return {"name": name, "total_budget": total, "total_budget_period": "month",
            "breakout": "monthly", "group_selection": {"mode": "none"}, "group_cpm": None,
            "merged_lines": merged(consumer, commercial),
            "media_plan_lines": [rt_line or {
                "product": "streaming_retargeting_display", "geo_label": AREA,
                "allocation": {"impressions": retargeting, "period": "month"}}]}


DRAFT = {
    "client_name": CLIENT, "vertical": "home_improvement", "target_markets": [],
    "total_budget": 0, "total_budget_period": "month", "breakout": "monthly",
    "stated_flight": {"months": 3, "start": "2027-01-01", "end": "2027-03-31", "year_stated": True},
    "options_requested": 2, "media_plan_lines": [],
    "options": [option("Good", GOOD_TOTAL, 42_000, 90_000, 200_000),
                option("Better", BETTER_TOTAL, 70_000, 150_000, 300_000)],
    "total_tv": False, "show_sov": False, "audiences": [], "attribution": ["web"], "sports": [],
    "campaign_specs": {"goals": ["Bring homeowners and trade buyers into five showrooms."],
                       "audience": ["Homeowners, new movers and remodelers; contractors and architects."],
                       "geography": ["A 10-mile radius around each of five showrooms."],
                       "budget": [], "placements": ["Premion Streaming TV and retargeting display."],
                       "timing": ["January through March 2027."]},
    "strategy_summary": "", "review_items": [], "unresolved": [], "unresolved_internal": [],
    "cover_headline_1": "Growing Harbor Flooring", "cover_headline_2": "Five Showrooms, One Plan",
    "cover_subtitle": "Streaming TV reaches homeowners and trade buyers near every showroom.",
    "budget_source": "client", "stated_budget": None, "allocation_strategy": "",
}


class _StubSt:
    def __init__(self):
        self.session_state = {}

    def __getattr__(self, name):
        return lambda *a, **k: None


def apply(draft, group_rows=None, notes=NOTES):
    real, stub = app.st, _StubSt()
    stub.session_state.update({
        "targeting_groups": copy.deepcopy(groups() if group_rows is None else group_rows),
        "market_choice": "DC", "flight_start": date(2027, 1, 1), "flight_end": date(2027, 3, 31),
        "avails_basis": app.AVAILS_BASIS_MONTHLY,
        "avails_documents": [{"name": "synthetic_avails.pdf"}],
        "draft_source_notes": notes, "client_name": CLIENT,
    })
    app.st = stub
    try:
        app.apply_draft_to_form(copy.deepcopy(draft), notes=notes)
    finally:
        app.st = real
    return stub.session_state


def opt(state, name):
    return next((o for o in state.get("plan_options") or [] if o["name"] == name), None)


def streaming(option_):
    return [r for r in option_["rows"] if r["Tactic"].startswith("Premion Streaming TV")]


def retargeting(option_):
    return [r for r in option_["rows"] if "Retargeting" in r["Tactic"]]


def findings_for(state, notes=NOTES):
    gbi = {g["id"]: g for g in state["targeting_groups"]}
    results = [app.compute_plan_totals(o["rows"], o["breakout"], MONTHS, "", groups_by_id=gbi)
               for o in state["plan_options"]]
    return app.plan_sanity_findings(state["plan_options"], results,
                                    state.get("draft_plan_checks"), notes, date(2027, 1, 1),
                                    groups_by_id=gbi, as_of=date(2026, 12, 9)), results


def check_merged_plan():
    print("1. Rows the notes merge become one line each")
    state = apply(DRAFT)
    for name, consumer, commercial, rt, total in (("Good", 42_000, 90_000, 200_000, GOOD_TOTAL),
                                                  ("Better", 70_000, 150_000, 300_000, BETTER_TOTAL)):
        o = opt(state, name)
        check(f"{name} is on the plan", o is not None, [x["name"] for x in state["plan_options"]])
        if o is None:
            continue
        lines = streaming(o)
        check(f"{name}: six Streaming TV lines (five consumer, one commercial), not 25",
              len(lines) == 6, [(r["Tactic"], r["Geo"]) for r in lines])
        check(f"{name}: seven lines in all", len(o["rows"]) == 7, len(o["rows"]))
        consumer_lines = [r for r in lines if len(r.get("_group_ids") or []) == 3]
        commercial_lines = [r for r in lines if len(r.get("_group_ids") or []) == 10]
        check(f"{name}: each consumer line is backed by its showroom's three rows",
              sorted(tuple(r["_group_ids"]) for r in consumer_lines)
              == sorted(tuple(gid(s, r) for r in range(3)) for s in range(5)),
              [r.get("_group_ids") for r in lines])
        check(f"{name}: the commercial line is backed by all ten contractor/architect rows",
              len(commercial_lines) == 1
              and set(commercial_lines[0]["_group_ids"]) == {gid(s, r) for s in range(5) for r in (3, 4)},
              [r.get("_group_ids") for r in commercial_lines])
        check(f"{name}: every consumer line plans {consumer:,} a month, once",
              [r["Impressions"] for r in consumer_lines] == [float(consumer)] * 5,
              [r["Impressions"] for r in consumer_lines])
        check(f"{name}: a consumer line costs {consumer:,} x $32 / 1000",
              all(abs(r["Cost"] - consumer * CTV_CPM / 1000) < 0.01 for r in consumer_lines),
              [r["Cost"] for r in consumer_lines])
        check(f"{name}: the commercial line plans {commercial:,} a month",
              commercial_lines and commercial_lines[0]["Impressions"] == float(commercial),
              [r["Impressions"] for r in commercial_lines])
        check(f"{name}: no line costs $0", all(r["Cost"] > 0 for r in o["rows"]),
              [(r["Tactic"], r["Cost"]) for r in o["rows"]])
        monthly = sum(r["Cost"] for r in o["rows"])
        check(f"{name}: the month adds up to the notes' ${total:,}", abs(monthly - total) < 0.5,
              monthly)
        targeting = consumer_lines[0]["Targeting"] if consumer_lines else ""
        check(f"{name}: a consumer line's audience is its three audiences joined with OR",
              targeting.count(" OR ") == 2 and all(t[0] in targeting for t in CONSUMER), targeting)
        check(f"{name}: the commercial line names each audience once, not once per store",
              commercial_lines and commercial_lines[0]["Targeting"]
              == "DEMO Career Contractor OR DEMO Career Architects",
              commercial_lines[0]["Targeting"] if commercial_lines else None)
        check(f"{name}: a consumer line's Geo is its own showroom",
              sorted(r["Geo"] for r in consumer_lines) == sorted(f"{s} 10-mi radius" for s in STORES),
              [r["Geo"] for r in consumer_lines])
        check(f'{name}: the commercial line\'s Geo is the notes\' "{AREA}"',
              commercial_lines and commercial_lines[0]["Geo"] == AREA,
              [r["Geo"] for r in commercial_lines])
    on_plan = [g["id"] for g in state["targeting_groups"] if g.get("include_in_plan")]
    check("all 25 avails rows are ticked onto the plan", len(on_plan) == 25, len(on_plan))
    return state


def check_geo_label(state):
    print("\n5. The notes' name for where a line runs goes in Geo, not Tactic")
    for name in ("Good", "Better"):
        rows = retargeting(opt(state, name))
        check(f"{name}: one retargeting line", len(rows) == 1, [r["Tactic"] for r in rows])
        if rows:
            check(f'{name}: its Geo is "{AREA}"', rows[0]["Geo"] == AREA, rows[0]["Geo"])
            check(f"{name}: its Tactic is the product's own name",
                  "showroom" not in rows[0]["Tactic"].lower()
                  and rows[0]["Tactic"] == app.line_product_spec("streaming_retargeting_display")[0],
                  rows[0]["Tactic"])
    # The shape the real draft came back in: the place written as the label.
    as_label = copy.deepcopy(DRAFT)
    for o in as_label["options"]:
        line = o["media_plan_lines"][0]
        line.pop("geo_label")
        line["label"] = AREA
    relabelled = apply(as_label)
    row = retargeting(opt(relabelled, "Good"))[0]
    check("a place written as the line's label is moved to Geo",
          row["Geo"] == AREA and "showroom" not in row["Tactic"].lower(), (row["Tactic"], row["Geo"]))
    check("is_place_phrase: places yes, line names no",
          app.is_place_phrase("All five showroom areas") and app.is_place_phrase("Both markets")
          and not app.is_place_phrase("Commercial") and not app.is_place_phrase("All Sports Package")
          and not app.is_place_phrase("Retail"))


def check_combined_avails(state):
    print("\n4. A merged line is judged against its rows' combined avails")
    gbi = {g["id"]: g for g in state["targeting_groups"]}
    good = opt(state, "Good")
    commercial = next(r for r in streaming(good) if len(r["_group_ids"]) == 10)
    consumer = next(r for r in streaming(good) if len(r["_group_ids"]) == 3)
    check("commercial: 5 x (320,000 + 350,000) = 3,350,000 a month",
          app.matched_avails_for_row(commercial, gbi) == 5 * (AVAILS[3] + AVAILS[4]),
          app.matched_avails_for_row(commercial, gbi))
    check("consumer: 300,000 + 250,000 + 260,000 = 810,000 a month",
          app.matched_avails_for_row(consumer, gbi) == AVAILS[0] + AVAILS[1] + AVAILS[2],
          app.matched_avails_for_row(consumer, gbi))
    found, _results = findings_for(state)
    check("the merged plan trips no pre-Generate check", found == [], [f["text"] for f in found])

    # Small avails (20,000 a row). With the counts stated in the notes the
    # lines were asked for: a note, nothing to tick. Lines at 75%+ of their
    # avails: Better's five consumer lines (70,000 of 3 x 20,000 = 117%) and
    # its commercial line (150,000 of 10 x 20,000 = 75%).
    tight = groups()
    for g in tight:
        g["avails_monthly"] = 20_000
    tight_state = apply(DRAFT, group_rows=tight)
    found, _results = findings_for(tight_state)
    notes_ = [f for f in found if f["key"].startswith("avails")]
    check("six asked-for lines near their avails raise ONE note", len(notes_) == 1,
          [f["key"] for f in found])
    if notes_:
        check("...with nothing to tick", notes_[0].get("soft") is True, notes_[0])
        check("...listing each line once", notes_[0]["text"].count("\n- ") == 6, notes_[0]["text"])

    # The same plan against notes that state no counts: nobody asked for
    # these shares. Over half: Good's five consumer lines (42,000 of 60,000 =
    # 70%), Better's five (117%) and Better's commercial line (75%) -- eleven.
    # Good's commercial line is 90,000 of 200,000 = 45%, under half.
    silent = "Plan for five showrooms, two options."
    found, _results = findings_for(tight_state, notes=silent)
    over = [f for f in found if f["key"].startswith("avails")]
    check("eleven lines over half their avails raise ONE finding", len(over) == 1,
          [f["key"] for f in found])
    if over:
        check("...that needs one tick (not blocking outright, not soft)",
              not over[0].get("soft") and not over[0].get("hard") and not over[0].get("block"), over[0])
        check("...and lists each line once", over[0]["text"].count("\n- ") == 11, over[0]["text"])
        # Never 42,000 of one row's 20,000 (210%).
        check("...with a consumer line at 70% of its three rows' combined avails",
              "70% (42,000 of 60,000 a month)" in over[0]["text"], over[0]["text"])
        check("...and the commercial line at 75% of its ten rows' combined avails",
              "75% (150,000 of 200,000 a month)" in over[0]["text"], over[0]["text"])
        check("...and nothing judged against a single row", "of 20,000 a month" not in over[0]["text"],
              over[0]["text"])


def check_guards():
    print("\n2 and 3. The plan the app used to build is stopped before Generate")
    state = apply(DRAFT)
    gbi = {g["id"]: g for g in state["targeting_groups"]}
    good = opt(state, "Good")
    # What shipped: one line per avails row at the merged line's full count,
    # and rows nobody priced left at $0.
    template = streaming(good)[0]
    rows = []
    for g in state["targeting_groups"]:
        s, r = int(g["id"][1]), int(g["id"][2])
        priced = r != 1 if r < 3 else True
        imps = (42_000 if r < 3 else 90_000) if priced else 0
        rows.append({**template, "Tactic": "Premion Streaming TV", "_group_ids": [g["id"]],
                     "Geo": f"{STORES[s]} 10-mi radius", "Targeting": tg.audience_label(g),
                     "Impressions": float(imps), "CPM": CTV_CPM, "Cost": imps * CTV_CPM / 1000})
    good["rows"] = rows + retargeting(good)
    good["dirty"] = [False] * len(good["rows"])
    good["driver"] = [app.DRIVER_IMPRESSIONS] * len(good["rows"])
    found, _results = findings_for(state)
    zero = [f for f in found if f["key"].startswith("zero_cost")]
    check("five $0 lines raise one finding", len(zero) == 1, [f["key"] for f in found])
    if zero:
        check("...that blocks Generate with no tick", zero[0].get("block") is True, zero[0])
        check("...and names the lines", "5 plan lines" in zero[0]["text"]
              and "Northfield 10-mi radius" in zero[0]["text"], zero[0]["text"])
    # 10 consumer rows x 42,000 + 10 commercial x 90,000 at $32, + $1,100.
    shipped = (10 * 42_000 + 10 * 90_000) * CTV_CPM / 1000 + 200_000 * RT_CPM / 1000
    total = [f for f in found if f["key"].startswith("stated_total")]
    check("the Good total against the notes' figure raises a finding", len(total) == 1,
          [f["key"] for f in found])
    if total:
        check("...naming both figures",
              f"${shipped:,.0f} a month" in total[0]["text"]
              and f"${GOOD_TOTAL:,} a month" in total[0]["text"], total[0]["text"])
        check("...that a rep can tick past", not total[0].get("block") and not total[0].get("hard"),
              total[0])
    check("Better, untouched, raises neither",
          not any('"Better"' in f["text"] for f in found if f["key"].split(":")[0]
                  in ("stated_total", "zero_cost")), [f["text"] for f in found])

    unstated = apply(DRAFT, notes=NOTES.replace("Total $10,700/month.", "")
                     .replace("Total $17,650/month.", ""))
    opt(unstated, "Good")["rows"][0]["Cost"] *= 3
    found, _results = findings_for(unstated, notes=NOTES.replace("Total $10,700/month.", "")
                                   .replace("Total $17,650/month.", ""))
    check("no total in the notes, nothing to hold the plan to",
          not any(f["key"].startswith("stated_total") for f in found), [f["text"] for f in found])

    added_value = copy.deepcopy(opt(apply(DRAFT), "Good"))
    added_value["rows"].append({**added_value["rows"][0], "Tactic": "Great Day Washington",
                                "Type": app.ROW_TYPE_ADDED_VALUE, "Cost": 1500.0})
    check("an Added Value line is never a $0 line",
          app.zero_cost_lines([added_value]) == [], app.zero_cost_lines([added_value]))
    priced = {"Tactic": "Streaming Retargeting - Display", "Cost": 1100.0}
    unpriced = {"Tactic": "Premion Streaming TV", "Cost": 0.0}
    check("a $0 line beside a priced one is",
          len(app.zero_cost_lines([{"name": "Good", "rows": [priced, unpriced]}])) == 1)
    check("a plan nobody has priced yet is left to the rep, as before",
          app.zero_cost_lines([{"name": "Good", "rows": [unpriced, dict(unpriced)]}]) == [])


def check_reprice(state):
    print("\nA re-price keeps a merged line one line")
    gbi = {g["id"]: g for g in state["targeting_groups"]}
    before = copy.deepcopy(state["plan_options"])
    app.reconcile_group_plan_lines(
        state["plan_options"], state["targeting_groups"],
        seed_group_row=lambda group, breakout: {}, intent=state.get("draft_plan_intent"),
        realloc=True, flight_label="", default_targeting="", n_months=MONTHS)
    for was, now in zip(before, state["plan_options"]):
        check(f'{now["name"]}: same lines, same figures',
              [(r["Tactic"], r["Geo"], r["Impressions"], round(r["Cost"], 2), r.get("_group_ids"))
               for r in was["rows"]]
              == [(r["Tactic"], r["Geo"], r["Impressions"], round(r["Cost"], 2), r.get("_group_ids"))
                  for r in now["rows"]],
              [(r["Tactic"], r["Impressions"], r["Cost"]) for r in now["rows"]])
    intent = (state.get("draft_plan_intent") or {}).get("options") or []
    check("the merged lines are kept with the plan intent",
          intent and len(intent[0].get("merged_lines") or []) == 6,
          [len(o.get("merged_lines") or []) for o in intent])
    del gbi


def check_shares_beside_a_count():
    """What the live model wrote for the real notes (2026-12-10): the two
    merged lines as 70% / 30% of the total, beside a retargeting line sized
    by its impressions. By hand, a month: retargeting 100,000 x $5.50 = $550;
    the shares divide the other $9,450 -> $6,615 and $2,835; total $10,000,
    the budget the notes state."""
    print("\nShares that add up to the whole budget, beside a line sized by its count")
    draft = copy.deepcopy(DRAFT)
    one = option("Good", 10_000, 0, 0, 100_000)
    one["merged_lines"] = [
        {"label": "Homeowners", "geo_label": AREA, "allocation": {"percent_of_total": 70},
         "ids": [gid(s, r) for s in range(5) for r in range(3)]},
        {"label": "Trade", "geo_label": AREA, "allocation": {"percent_of_total": 30},
         "ids": [gid(s, r) for s in range(5) for r in (3, 4)]}]
    draft["options"], draft["options_requested"] = [one], 1
    notes = "Budget is $10,000 a month. Split 70% homeowners / 30% trade. Retargeting 100K a month."
    state = apply(draft, notes=notes)
    good = opt(state, "Good")
    costs = sorted(round(float(r["Cost"])) for r in good["rows"])
    check("three lines: $550, $2,835 and $6,615 a month", costs == [550, 2835, 6615], costs)
    check("the plan totals the $10,000 the notes state", sum(costs) == 10_000, sum(costs))
    found, _ = findings_for(state, notes)
    check("no budget finding", not any(f["key"].startswith("stated_total") for f in found),
          [f["key"] for f in found])
    app.reconcile_group_plan_lines(
        state["plan_options"], state["targeting_groups"],
        seed_group_row=lambda group, breakout: {}, intent=state.get("draft_plan_intent"),
        realloc=True, flight_label="", default_targeting="", n_months=MONTHS)
    again = sorted(round(float(r["Cost"])) for r in opt(state, "Good")["rows"])
    check("a re-price lands on the same three figures", again == costs, again)


def check_avails_slide(state):
    print("\n7. The avails slide: one row per audience, one column per showroom")
    on_plan = app.groups_on_plan(state["targeting_groups"], state["plan_options"])
    check("every row behind a merged line is on the slide", len(on_plan) == 25, len(on_plan))
    grid = avails_grid.build_grid(on_plan, lambda g: g["avails_monthly"])
    check("five audiences", len(grid["audiences"]) == 5, grid["audiences"])
    check("five showrooms", len(grid["geos"]) == 5, grid["geos"])
    check("a cell is that audience in that showroom, unmerged",
          all(v in AVAILS.values() for v in grid["cells"].values()) and len(grid["cells"]) == 25,
          sorted(set(grid["cells"].values())))

    # One showroom's file writes an audience with its segments the other way
    # round, and another in different case.
    varied = copy.deepcopy(on_plan)
    by_id = {g["id"]: g for g in varied}
    by_id[gid(2, 1)]["terms"] = list(reversed(CONSUMER[1]))
    by_id[gid(3, 3)]["terms"] = ["Demo Career  Contractor"]
    grid = avails_grid.build_grid(varied, lambda g: g["avails_monthly"])
    check("one audience written two ways is still one row", len(grid["audiences"]) == 5,
          grid["audiences"])
    check("...with a figure in all five showrooms",
          all(sum(1 for (a, _i) in grid["cells"] if a == aud) == 5 for aud in grid["audiences"]),
          {aud: sum(1 for (a, _i) in grid["cells"] if a == aud) for aud in grid["audiences"]})
    names = {tg.audience_label(by_id[gid(2, 1)]): "New Movers & Homeowners, $150K+"}
    payload = avails_grid.grid_payload(grid, names=names)
    check("a plain name set on either spelling names the row",
          "New Movers & Homeowners, $150K+" in [r["audience"] for r in payload["rows"]],
          [r["audience"] for r in payload["rows"]])
    check("a different audience is still a different row",
          avails_grid.audience_identity({"terms": ["A", "B"], "op": "AND"})
          != avails_grid.audience_identity({"terms": ["A", "B"], "op": "OR"})
          and avails_grid.audience_identity({"terms": ["A"]})
          != avails_grid.audience_identity({"terms": ["A", "B"], "op": "AND"}))

    gbi = {g["id"]: g for g in state["targeting_groups"]}
    consumer = next(r for r in streaming(opt(state, "Good")) if len(r["_group_ids"]) == 3)
    shown = app.client_targeting(consumer, gbi, {})
    check("the plan names a merged line's audiences the way the slide does, joined with OR",
          shown.count(" OR ") == 2 and "RETAIL" not in shown and "LIFESTAGE" not in shown, shown)


def check_prompt():
    print("\nThe drafting prompt")
    with_groups = app.build_draft_prompt(NOTES, existing_groups=groups())
    without = app.build_draft_prompt(NOTES)
    check('"merged_lines" is explained when avails rows exist', '"merged_lines"' in with_groups)
    check("...and only then", '"merged_lines"' not in without)
    check('"geo_label" is explained for any line', '"geo_label"' in without)


def check_no_merges_unchanged():
    print("\nA draft with no merged lines prices as before")
    plain = copy.deepcopy(DRAFT)
    plain["options"] = [{
        "name": "Good", "total_budget": 9_600, "total_budget_period": "month", "breakout": "monthly",
        "group_selection": {"mode": "named", "ids": [gid(0, 0), gid(1, 0)]},
        "group_allocation": {"split_evenly": True}, "media_plan_lines": []}]
    plain["options_requested"] = 1
    state = apply(plain)
    rows = streaming(state["plan_options"][0])
    check("two rows, one per avails row", [r.get("_group_ids") for r in rows] == [[gid(0, 0)], [gid(1, 0)]],
          [r.get("_group_ids") for r in rows])
    check("$9,600 a month split evenly: $4,800 each", [round(r["Cost"]) for r in rows] == [4800, 4800],
          [r["Cost"] for r in rows])


def import_later(state, new_groups):
    """What importing another avails file does to a drafted proposal: the
    app's own import hook, then the one re-price main() runs after it."""
    real, stub = app.st, _StubSt()
    stub.session_state = state
    app.st = stub
    try:
        added = app.apply_draft_plan_intent_to_new_groups(copy.deepcopy(new_groups))
    finally:
        app.st = real
    state["targeting_groups"] = list(state["targeting_groups"]) + added
    app.reconcile_group_plan_lines(
        state["plan_options"], state["targeting_groups"],
        seed_group_row=lambda group, breakout: {"Tactic": "Premion Streaming TV", "Cost": 0.0,
                                                "Impressions": 0.0, "CPM": CTV_CPM,
                                                "_group_ids": [group["id"]]},
        intent=state.get("draft_plan_intent"), realloc=True, flight_label="",
        default_targeting="", n_months=MONTHS)
    return added


def check_import_after_draft():
    print("\nAvails imported after the draft join the lines the draft wrote")
    everything = groups()
    first = [g for g in everything if int(g["id"][1]) < 3]        # three showrooms
    later = [g for g in everything if int(g["id"][1]) >= 3]       # two more
    stranger = {**copy.deepcopy(later[0]), "id": "gX", "terms": ["LIFESTYLE Pet Owners"],
                "avails_rfpi": "90099"}
    state = apply(DRAFT, group_rows=first)
    good = opt(state, "Good")
    check("drafted with three showrooms: three consumer lines and the commercial line",
          sorted(len(r["_group_ids"]) for r in streaming(good)) == [3, 3, 3, 6],
          [r.get("_group_ids") for r in streaming(good)])

    added = import_later(state, later + [stranger])
    for name, consumer, commercial, total in (("Good", 42_000, 90_000, GOOD_TOTAL),
                                              ("Better", 70_000, 150_000, BETTER_TOTAL)):
        o = opt(state, name)
        lines = streaming(o)
        check(f"{name}: still one consumer line per showroom (five) and one commercial line",
              sorted(len(r["_group_ids"]) for r in lines) == [3, 3, 3, 3, 3, 10],
              [(r["Tactic"], r["Geo"], r.get("_group_ids")) for r in lines])
        new_lines = [r for r in lines if len(r["_group_ids"]) == 3
                     and int(r["_group_ids"][0][1]) >= 3]
        check(f"{name}: the two new showrooms' lines carry their own three rows",
              sorted(tuple(r["_group_ids"]) for r in new_lines)
              == sorted(tuple(gid(s, r) for r in range(3)) for s in (3, 4)),
              [r["_group_ids"] for r in new_lines])
        check(f"{name}: ...in their own Geo, priced like the others ({consumer:,} a month)",
              sorted(r["Geo"] for r in new_lines) == ["Midvale 10-mi radius", "Westbrook 10-mi radius"]
              and all(r["Impressions"] == float(consumer) for r in new_lines),
              [(r["Geo"], r["Impressions"]) for r in new_lines])
        commercial_line = next(r for r in lines if len(r["_group_ids"]) == 10)
        check(f"{name}: the commercial line still plans {commercial:,}, once, in \"{AREA}\"",
              commercial_line["Impressions"] == float(commercial) and commercial_line["Geo"] == AREA,
              (commercial_line["Impressions"], commercial_line["Geo"]))
        check(f"{name}: no line costs $0", all(r["Cost"] > 0 for r in o["rows"]),
              [(r["Tactic"], r["Cost"]) for r in o["rows"]])
        check(f"{name}: the month is the notes' ${total:,}, the same plan as importing first",
              abs(sum(r["Cost"] for r in o["rows"]) - total) < 0.5, sum(r["Cost"] for r in o["rows"]))
    by_id = {g["id"]: g for g in added}
    check("the ten matched rows are ticked onto the plan",
          all(by_id[g["id"]].get("include_in_plan") for g in later), 
          [g["id"] for g in later if not by_id[g["id"]].get("include_in_plan")])
    check("the row that fits no line is left off the plan", not by_id["gX"].get("include_in_plan"))
    found, _results = findings_for(state)
    unmerged = [f for f in found if f["key"].startswith("unmerged")]
    check("...and raises one finding with a tick", len(unmerged) == 1
          and not unmerged[0].get("block") and not unmerged[0].get("hard")
          and "Pet Owners" in unmerged[0]["text"], [f["text"] for f in found])
    check("...and nothing else", [f for f in found if not f["key"].startswith("unmerged")] == [],
          [f["text"] for f in found])
    by_id["gX"]["include_in_plan"] = True
    state["targeting_groups"] = [g if g["id"] != "gX" else by_id["gX"] for g in state["targeting_groups"]]
    found, _results = findings_for(state)
    check("ticking Plan on that row settles it",
          not any(f["key"].startswith("unmerged") for f in found), [f["text"] for f in found])


HOMEOWNER_SEGMENTS = ["LIFESTAGE New Mover or Homeowner", "HH Income 150K Plus"]   # in the catalog
NO_AVAILS_DRAFT = {
    **{k: v for k, v in DRAFT.items() if k != "options"},
    "options_requested": 1, "total_budget": 0, "total_budget_period": "month",
    "media_plan_lines": [
        {"product": "premion_streaming_tv", "label": "Homeowners", "geo_label": AREA,
         "audience_track": "Homeowners and new movers, $150K+ household income",
         "segments": HOMEOWNER_SEGMENTS, "allocation": {"impressions": 210_000, "period": "month"}},
        {"product": "premion_streaming_tv", "label": "Contractors", "geo_label": AREA,
         "audience_track": "Contractors and architects", "segments": [],
         "allocation": {"impressions": 90_000, "period": "month"}},
        {"product": "streaming_retargeting_display", "geo_label": AREA,
         "allocation": {"impressions": 200_000, "period": "month"}},
    ],
}


def check_import_after_a_draft_with_no_avails():
    print("\nThe draft ran before any avails: imported rows join the lines it wrote")
    real, stub = app.st, _StubSt()
    stub.session_state.update({
        "targeting_groups": [], "market_choice": "DC",
        "flight_start": date(2027, 1, 1), "flight_end": date(2027, 3, 31),
        "avails_basis": app.AVAILS_BASIS_MONTHLY, "draft_source_notes": NOTES,
        "client_name": CLIENT})
    app.st = stub
    try:
        app.apply_draft_to_form(copy.deepcopy(NO_AVAILS_DRAFT), notes=NOTES)
        state = stub.session_state
        state.setdefault("draft_last_json", copy.deepcopy(NO_AVAILS_DRAFT))
        before = copy.deepcopy(state["plan_options"][0]["rows"])
        stranger = {**copy.deepcopy(groups()[0]), "id": "gX", "terms": ["LIFESTYLE Pet Owners"]}
        added = app.apply_draft_plan_intent_to_new_groups(groups() + [stranger])
    finally:
        app.st = real
    state["targeting_groups"] = added
    rows = state["plan_options"][0]["rows"]
    check("still three lines", len(rows) == 3 and len(before) == 3,
          [(r["Tactic"], r.get("_group_ids")) for r in rows])
    homeowners = next(r for r in rows if "Homeowners" in r["Tactic"])
    contractors = next(r for r in rows if "Contractors" in r["Tactic"])
    check("the homeowner line gains the 15 consumer rows (the segment it buys is on each)",
          set(homeowners.get("_group_ids") or []) == {gid(s, r) for s in range(5) for r in range(3)},
          homeowners.get("_group_ids"))
    check("the contractor line gains the 10 contractor and architect rows (named in its wording)",
          set(contractors.get("_group_ids") or []) == {gid(s, r) for s in range(5) for r in (3, 4)},
          contractors.get("_group_ids"))
    check("the lines keep their drafted figures, wording and Geo",
          [(r["Tactic"], r["Geo"], r["Targeting"], r["Impressions"], r["Cost"]) for r in rows]
          == [(r["Tactic"], r["Geo"], r["Targeting"], r["Impressions"], r["Cost"]) for r in before],
          [(r["Tactic"], r["Geo"]) for r in rows])
    check(f'...Geo "{AREA}" on all three', all(r["Geo"] == AREA for r in rows), [r["Geo"] for r in rows])
    by_id = {g["id"]: g for g in added}
    check("the 25 matched rows are ticked onto the plan, the stranger is not",
          sum(1 for g in added if g.get("include_in_plan")) == 25
          and not by_id["gX"].get("include_in_plan"),
          sum(1 for g in added if g.get("include_in_plan")))
    check("the homeowner line is now judged against 5 x (300,000 + 250,000 + 260,000) avails",
          app.matched_avails_for_row(homeowners, by_id) == 5 * (AVAILS[0] + AVAILS[1] + AVAILS[2]),
          app.matched_avails_for_row(homeowners, by_id))
    found, _results = findings_for(state)
    unmerged = [f for f in found if f["key"].startswith("unmerged")]
    check("the row that fits no line raises one finding with a tick",
          len(unmerged) == 1 and "Pet Owners" in unmerged[0]["text"], [f["text"] for f in found])
    app.reconcile_group_plan_lines(
        state["plan_options"], state["targeting_groups"],
        seed_group_row=lambda group, breakout: {"Tactic": "Premion Streaming TV", "Cost": 0.0,
                                                "_group_ids": [group["id"]]},
        intent=state.get("draft_plan_intent"), realloc=True, flight_label="",
        default_targeting="", n_months=MONTHS)
    check("the next rerun adds no line and removes none",
          [(r["Tactic"], r["Cost"]) for r in state["plan_options"][0]["rows"]]
          == [(r["Tactic"], r["Cost"]) for r in before],
          [(r["Tactic"], r["Cost"]) for r in state["plan_options"][0]["rows"]])


def main():
    state = check_merged_plan()
    check_geo_label(state)
    check_combined_avails(state)
    check_guards()
    check_reprice(state)
    check_shares_beside_a_count()
    check_avails_slide(state)
    check_prompt()
    check_no_merges_unchanged()
    check_import_after_draft()
    check_import_after_a_draft_with_no_avails()
    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        return 1
    print("Rows the notes merge are one plan line each; a $0 line, a total off the notes' "
          "figure and lines over half their avails are stopped or flagged before Generate.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
