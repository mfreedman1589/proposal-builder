"""Auto-Sales Analyst facts JSON -> the report builder.

Covers analyst_import.py (parse, period gate, visitor cross-check, the slide
and payload helpers), report:url_report filled from it, and the facts
payload + facts-only checker accepting the Analyst's own numbers.

Real fixtures (gitignored client data; the real-file checks SKIP without
them): Ted Britt's August 2026 website attribution export and the Analyst's
facts export for the same group and month. Expected values are taken from
the Analyst file's own totals block and the attribution export's own
advertiser tab -- never from the helpers under test.

    python tests/test_analyst_import.py
"""
import json
import re
import sys
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import market_lookup  # noqa: E402
import package_check  # noqa: E402
from pptx import Presentation  # noqa: E402

import analyst_import as an  # noqa: E402
import app  # noqa: E402
import attribution_import as ai  # noqa: E402
import report_assembly as ra  # noqa: E402
import slide_map  # noqa: E402

TEMPLATE = REPO / "REPORT_MASTER_v0_14.pptx"
ATTRIBUTION_TB930 = REPO / "Premion Website Attribution and Reach Extension TB930.xlsx"
# Schema v2 (the Analyst's 2026-10-01 export); the older v1 file still parses
# and is used where the checks are about v1 compatibility.
ANALYST_TB_AUG = REPO / "ted_britt_aug2026_facts.json"
ANALYST_TB_AUG_V1 = REPO / "auto-group-5-sites-12-07-pm-et_2026-08-01_2026-08-31_facts.json"
OUT_DIR = REPO / "tests" / "_manual_output"

market_lookup.install()

failures = []
skipped = []


def _thread(draft, head):
    """The thread headed `head`, or None -- Python's own auto threads lead
    the list now, so tests find threads by head, not position."""
    return next((t for t in draft.get("threads") or [] if t.get("head") == head), None)


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}{'  -- ' + str(detail) if detail else ''}")
        failures.append(label)


def skip(label):
    print(f"  SKIP  {label}")
    skipped.append(label)


def _synthetic(**overrides):
    data = {
        "schema_version": 1,
        "meta": {"group_name": "Test Group", "is_group": True, "site_count": 2,
                 "analysis_period": {"start": "2026-08-01", "end": "2026-08-31",
                                     "source": "rep_entered_report_month"},
                 "inventory_scanned_at": "2026-09-30", "lookback_days": 30},
        "sites": [{"site_id": "a", "dealer_name": "Alpha Ford", "domain": "alpha.com"},
                  {"site_id": "b", "dealer_name": "Beta Chevy", "domain": "beta.com"}],
        "totals": {
            "vehicles_shopped": 200, "vehicles_sold": 80, "look_to_book_pct": 40.0,
            "est_revenue_sold": 3_200_000, "est_pipeline_value": 8_000_000,
            "visits_total": 1000, "unique_visitors": 400,
            "traffic_mix": [
                {"category": "NEW_VDP", "label": "New VDP", "visits": 300},
                {"category": "OTHER", "label": "Other", "visits": 250},
                {"category": "USED_VDP", "label": "Used VDP", "visits": 200},
                {"category": "HOMEPAGE", "label": "Homepage", "visits": 100},
                {"category": "SERVICE", "label": "Service", "visits": 80},
                {"category": "NEW_CAR_SEARCH", "label": "New Car Search", "visits": 70},
            ],
            "sold_by_make_model": [
                {"make": "FORD", "model": "MUSTANG MACH-E", "label": "FORD MUSTANG MACH-E", "count": 7},
                {"make": "GMC", "model": "SIERRA 1500", "label": "GMC SIERRA 1500", "count": 12},
                {"make": "FORD", "model": "F-150", "label": "FORD F-150", "count": 20},
            ],
            "missed_opportunities": {"count": 1, "vehicles": [
                {"make": "FORD", "model": "BRONCO", "label": "FORD BRONCO", "visits": 44,
                 "vin": "1FMEE9BP3SLB32625"}]},
        },
        "by_site": {"b": {"visits_total": 5, "traffic_mix": []}},
    }
    data.update(overrides)
    return json.dumps(data).encode()


def _raises(source):
    try:
        an.parse_analyst_facts(source)
    except an.AnalystParseError as exc:
        return str(exc)
    return None


def check_parser():
    print("\nParser -- shape, errors a rep can act on")
    parsed = an.parse_analyst_facts(_synthetic())
    check("a valid export parses, dates kept as ISO strings",
          parsed["period_start"] == "2026-08-01" and parsed["period_end"] == "2026-08-31",
          (parsed["period_start"], parsed["period_end"]))
    check("dealer names carried from the sites list",
          [s["dealer_name"] for s in parsed["sites"]] == ["Alpha Ford", "Beta Chevy"])
    check("the parsed dict is JSON-safe (it's logged with the report)",
          json.loads(json.dumps(parsed)) == parsed)

    msg = _raises(b"{not json")
    check("unreadable JSON -> plain message pointing at the Analyst's facts download",
          msg is not None and "facts" in msg and "Traceback" not in msg, msg)
    msg = _raises(json.dumps({"hello": 1}).encode())
    check("some other JSON file -> named as not an Analyst facts export",
          msg is not None and "isn't an Auto-Sales Analyst" in msg, msg)
    msg = _raises(_synthetic(schema_version=3))
    check("a schema version newer than v2 is refused, never half-read",
          msg is not None and "3" in msg, msg)
    bad_period = json.loads(_synthetic())
    bad_period["meta"]["analysis_period"]["start"] = "August"
    msg = _raises(json.dumps(bad_period).encode())
    check("an unreadable analysis period is refused (the period gate depends on it)",
          msg is not None and "August" in msg, msg)
    empty = json.loads(_synthetic())
    empty["totals"] = {"visits_total": 0}
    msg = _raises(json.dumps(empty).encode())
    check("a file with no traffic or vehicle data is refused", msg is not None, msg)
    bom = b"\xef\xbb\xbf" + _synthetic()
    check("a UTF-8 BOM (Windows save) still parses", _raises(bom) is None, _raises(bom))


def check_gates():
    print("\nPeriod overlap and visitor cross-check")
    parsed = an.parse_analyst_facts(_synthetic())
    check("overlapping window (Jul 27 - Aug 31) -> used",
          an.periods_overlap(parsed, date(2026, 7, 27), date(2026, 8, 31)))
    check("one shared day at the edge counts as overlap",
          an.periods_overlap(parsed, date(2026, 8, 31), date(2026, 9, 30)))
    check("June report vs August Analyst -> not used",
          not an.periods_overlap(parsed, date(2026, 6, 1), date(2026, 6, 30)))
    check("ISO-string bounds work the same as dates (manual period entry stores strings)",
          not an.periods_overlap(parsed, "2026-06-01", "2026-06-30")
          and an.periods_overlap(parsed, "2026-08-10", "2026-08-12"))
    check("a missing report bound never blocks the file",
          an.periods_overlap(parsed, None, date(2026, 6, 30)))
    check("matching visitor counts -> no mismatch", an.visitor_count_mismatch(parsed, 400) is None)
    check("differing counts -> both named, Analyst first",
          an.visitor_count_mismatch(parsed, 390) == (400, 390), an.visitor_count_mismatch(parsed, 390))
    check("no export count -> nothing to compare", an.visitor_count_mismatch(parsed, 0) is None)

    check("a normal file (80 sold) is usable", an.unusable_reason(parsed) is None)
    zero = json.loads(_synthetic())
    zero["totals"]["vehicles_sold"] = 0
    reason = an.unusable_reason(an.parse_analyst_facts(json.dumps(zero).encode()))
    check("0 sold with vehicles shopped -> set aside, per the Sales Assist's own rule",
          reason is not None and "0 vehicles sold" in reason, reason)
    check("scan 30 days after period end (the recommended window) -> no advisory",
          an.scan_delay_days(parsed) == 30 and an.lookback_advisory(parsed) is None,
          an.scan_delay_days(parsed))
    late = json.loads(_synthetic())
    late["meta"]["inventory_scanned_at"] = "2026-11-24"
    late_parsed = an.parse_analyst_facts(json.dumps(late).encode())
    advisory = an.lookback_advisory(late_parsed)
    check("scanned 85 days after period end -> advisory naming the days (scan date, not "
          "lookback_days, decides)", advisory is not None and "85 days" in advisory, advisory)
    facts = {"analyst": an.payload_facts(late_parsed)}
    items = app.attr_actionable_review_items(facts)
    check("...and the same fact reaches Review before sending",
          any("85 days" in i for i in items), items)
    no_scan = json.loads(_synthetic())
    no_scan["meta"].pop("inventory_scanned_at")
    no_scan["meta"]["lookback_days"] = 90
    check("no scan date -> falls back to lookback_days",
          an.scan_delay_days(an.parse_analyst_facts(json.dumps(no_scan).encode())) == 90)

    check("franchise makes come from the client and dealer names",
          an.franchise_makes(parsed, "Alpha Ford Lincoln") == ["CHEVROLET", "FORD", "LINCOLN"],
          an.franchise_makes(parsed, "Alpha Ford Lincoln"))
    stafford = {"sites": [{"dealer_name": "Stafford Honda"}, {"dealer_name": "Dominion Motors"}]}
    check("short makes need a whole word (Stafford isn't Ford, Dominion isn't Mini)",
          an.franchise_makes(stafford) == ["HONDA"], an.franchise_makes(stafford))
    check("run-together domain names still match a long make (Tedbrittchevrolet)",
          an.franchise_makes({"sites": [{"dealer_name": "Tedbrittchevrolet"}]}) == ["CHEVROLET"])
    unverified = json.loads(_synthetic())
    unverified["totals"]["shopped_vehicle_status"] = {"available": 100, "sold": 80, "unverified": 20}
    payload = an.payload_facts(an.parse_analyst_facts(json.dumps(unverified).encode()))
    check("'Inventory Unavailable' vehicles ride separately, never inside the sold count",
          payload["vehicles_status_unconfirmed"] == 20 and payload["vehicles_sold_since"] == 80,
          payload)


def check_slide_helpers():
    print("\nSlide helpers -- traffic mix and top models")
    parsed = an.parse_analyst_facts(_synthetic())
    rows = an.traffic_mix_rows(parsed)
    labels = [r["label"] for r in rows]
    check("named categories largest-first, capped, remainder row last",
          labels == ["New VDP", "Used VDP", "Homepage", "Service", "All other pages"], labels)
    check("the Analyst's own 'Other' never appears beside 'All other pages'",
          "Other" not in labels, labels)
    check("the table accounts for every visit (sums to visits_total = 1000)",
          sum(r["visits"] for r in rows) == 1000, sum(r["visits"] for r in rows))
    check("visit shares sum to 100%", abs(sum(r["share"] for r in rows) - 1) < 1e-9)
    models = an.top_model_rows(parsed)
    check("models sorted by units, not file order",
          [m["count"] for m in models] == [20, 12, 7], models)
    check("labels title-cased, model codes and acronyms kept",
          [m["label"] for m in models] == ["Ford F-150", "GMC Sierra 1500", "Ford Mustang Mach-E"],
          [m["label"] for m in models])
    check("model share is of vehicles sold (20 of 80 = 25%)", abs(models[0]["share"] - 0.25) < 1e-9)
    check("VDP share counts new + used VDP visits only (500 of 1000)",
          abs(an.vdp_visit_share(parsed) - 0.5) < 1e-9, an.vdp_visit_share(parsed))

    payload = an.payload_facts(parsed)
    check("payload carries no VINs", "1FMEE9BP3SLB32625" not in json.dumps(payload))
    check("payload keeps the full, unfolded mix (Service and Other both present)",
          {m["label"] for m in payload["traffic_mix"]} >= {"Service", "Other"})
    check("payload names what sold as 'vehicles_sold_since' (the wording the prompt teaches)",
          payload["vehicles_sold_since"] == 80)


def check_real_ted_britt():
    print("\nReal Ted Britt, August 2026 -- export + Analyst for the same group and month")
    for path in (ATTRIBUTION_TB930, ANALYST_TB_AUG, TEMPLATE):
        if not path.exists():
            skip(f"{path.name} not present")
            return
    attribution = ai.parse_attribution_export(str(ATTRIBUTION_TB930))
    analyst = an.parse_analyst_facts(str(ANALYST_TB_AUG))
    raw = json.loads(ANALYST_TB_AUG.read_text(encoding="utf-8"))

    check("export's own unique-visitor count is 2,671 (advertiser tab)",
          attribution.attributed_unique_visitors == 2671, attribution.attributed_unique_visitors)
    check("...and the Analyst's matches it, so no mismatch warning fires",
          an.visitor_count_mismatch(analyst, attribution.attributed_unique_visitors) is None)
    check("August Analyst overlaps the Jul 27 - Aug 31 report period",
          an.periods_overlap(analyst, attribution.flight_start, attribution.flight_end),
          (attribution.flight_start, attribution.flight_end))
    mix = an.traffic_mix_rows(analyst)
    check("slide's traffic table sums to the file's visits_total (8,694)",
          sum(r["visits"] for r in mix) == raw["totals"]["visits_total"] == 8694,
          sum(r["visits"] for r in mix))
    check("a truck-shop site with only visits in by_site doesn't break parsing",
          "tedbritttruckshop" in analyst["by_site"])

    OUT_DIR.mkdir(exist_ok=True)
    with_path = OUT_DIR / "TB930_with_analyst.pptx"
    _, warnings = ra.build_report_deck(
        str(TEMPLATE), attribution, None, str(with_path),
        client_name="Ted Britt Ford & Ted Britt Chantilly", goals_bullets=[],
        whats_next_bullets=["Analyst check: what's-next placeholder"], analyst=analyst)
    check("deck builds with no fit/column warnings", not warnings, warnings)
    prs = Presentation(str(with_path))
    url = next(s for s in prs.slides if s.has_notes_slide
               and slide_map.notes_key(s) == "report:url_report")
    texts = [sh.text_frame.text for sh in slide_map.iter_all_shapes(url.shapes) if sh.has_text_frame]
    tables = {sh.name: sh.table for sh in slide_map.iter_all_shapes(url.shapes)
              if getattr(sh, "has_table", False) and sh.has_table}
    all_text = " ".join(texts) + " ".join(
        c.text for t in tables.values() for r in t.rows for c in r.cells)
    check("no token left unfilled on the slide", "{{" not in all_text)
    check("section headers rewritten for the Analyst data",
          ra._ANALYST_MIX_HEADER in texts and ra._ANALYST_MODELS_HEADER in texts, texts)
    check("old URL-report headers gone", "VISITORS BY INTENT" not in texts, texts)
    mix_table = tables["IntentSummaryTable"]
    check("traffic table header is Page type | Visits | % of visits (no Converted column)",
          [c.text for c in mix_table.rows[0].cells] == list(ra._ANALYST_MIX_COLUMNS),
          [c.text for c in mix_table.rows[0].cells])
    check("first traffic row is New VDP, 2,818 visits (the file's largest category)",
          [c.text for c in mix_table.rows[1].cells][:2] == ["New VDP", "2,818"],
          [c.text for c in mix_table.rows[1].cells])
    model_table = tables["TopUrlTable"]
    check("models table's top row is the F-150 at 100 units (file's top_sellers[0])",
          [c.text for c in model_table.rows[1].cells][:2] == ["Ford F-150", "100"],
          [c.text for c in model_table.rows[1].cells])
    check("subtitle is the approved inventory-movement shape, counts from the file (1,696 / 939)",
          "Of the 1,696 vehicles our audience viewed, 939 have since sold." in texts,
          texts)
    check("section headers use the Analyst's own names (Traffic Mix, Top Sold Models)",
          "TRAFFIC MIX" in texts and "TOP SOLD MODELS" in texts, texts)
    check("footnote defines 'sold' as inventory movement and names the source and month",
          any("Auto-Sales Analyst, August 2026" in t
              and "not purchases by our visitors" in t
              for t in texts), texts)
    check("package is structurally clean", not package_check.check_package(str(with_path)),
          package_check.check_package(str(with_path)))

    without_path = OUT_DIR / "TB930_without_analyst.pptx"
    ra.build_report_deck(
        str(TEMPLATE), attribution, None, str(without_path),
        client_name="Ted Britt Ford & Ted Britt Chantilly", goals_bullets=[],
        whats_next_bullets=["Analyst check: what's-next placeholder"])
    prs2 = Presentation(str(without_path))
    url2 = next(s for s in prs2.slides if s.has_notes_slide
                and slide_map.notes_key(s) == "report:url_report")
    texts2 = [sh.text_frame.text for sh in slide_map.iter_all_shapes(url2.shapes) if sh.has_text_frame]
    # St. James review (2026-10-09): the fallback slide is the goal path plus
    # one page per row, counted in visitors.
    check("without the Analyst (and no vertical) the fallback URL report still builds, "
          "as the combined goal path", ra.GOAL_PATH_HEADER in texts2, texts2)

    facts = ra.build_facts_payload(attribution, None, analyst=analyst,
                                   client_name="Ted Britt Ford & Ted Britt Chantilly")
    check("facts payload carries the Analyst slice", facts["analyst"] is not None)
    check("Ted Britt's franchise makes are Ford, Chevrolet and Lincoln -- so Ford-heavy "
          "movement there is inventory mix, not audience proof",
          facts["analyst"]["franchise_makes"] == ["CHEVROLET", "FORD", "LINCOLN"],
          facts["analyst"]["franchise_makes"])
    check("scan was 31 days after period end (Oct 1 vs Aug 31) -- no timing item",
          facts["analyst"]["days_scanned_after_period_end"] == 31
          and not any("Auto-Sales Analyst" in i for i in app.attr_actionable_review_items(facts)))
    check("...and None without it", ra.build_facts_payload(attribution, None)["analyst"] is None)
    sentence = ("939 of the 1,696 vehicles our audience viewed have since sold, a 55.4% "
                "look-to-book rate worth an estimated $39.2M; 57% of visits hit a vehicle "
                "detail page and the F-150 led with 100 units, with Ford at 537.")
    violations = app._attr_draft_number_violations([("thread", sentence)], facts)
    check("the facts-only checker traces every Analyst number a narrative would cite",
          not violations, violations)
    invented = app._attr_draft_number_violations(
        [("thread", "an estimated $41.2M in inventory sold")], facts)
    check("...and still flags one the file doesn't contain", bool(invented), invented)
    prompt = app.build_attr_draft_prompt(facts)
    check("the drafting prompt carries the Analyst section and its data",
          "Auto-Sales Analyst" in prompt and '"vehicles_sold_since": 939' in prompt)


REACH_FIXTURES = [
    "MW attribution excel.xlsx", "Premion Website Attribution Cardinal.xlsx",
    "Premion Website Attribution and Reach Extension (13).xlsx",
    "Premion Website Attribution and Reach Extension (15).xlsx",
    "Premion Website Attribution and Reach Extension TB.xlsx",
    "Premion Website Attribution and Reach Extension TB930.xlsx",
]


def check_fallback_url_report():
    """The fallback "Where Visitors Went" -- what every report without the
    Analyst file gets. Two fixes guarded here: (1) no share on it exceeds
    100% (the export's per-page unique-visitor counts were being summed
    into class "reach", 285% for Ted Britt's "Other pages"), and (2) an auto
    site's pages are named the Analyst's way, never by raw path."""
    print("\nFallback URL slide -- shares bounded, automotive names")
    present = [REPO / f for f in REACH_FIXTURES if (REPO / f).exists()]
    if not present:
        skip("no real attribution exports present")
    for path in present:
        attribution = ai.parse_attribution_export(str(path))
        for vertical in (None, "auto"):
            rows = (ra.intent_summary_rows(attribution, vertical=vertical)
                    + ra.top_url_rows(attribution, vertical=vertical))
            classes = ra.intent_facts(attribution, vertical=vertical)["classes"]
            worst = max([r["_visit_share_raw"] for r in rows]
                        + [r["reach"] for r in rows + classes if r.get("reach") is not None]
                        + [c["visit_share"] for c in classes])
            check(f"{path.name} ({vertical or 'no vertical'}): no share or reach over 100% "
                  f"(max {worst:.0%})", worst <= 1)
            share_sum = sum(r["_share_raw"] for r in ra.intent_summary_rows(attribution, vertical=vertical))
            check(f"{path.name} ({vertical or 'no vertical'}): Traffic Mix shares sum to 100%",
                  abs(share_sum - 1) < 1e-6, share_sum)
    try:
        ra.assert_shares_within_bounds([{"label": "Other pages", "_share_raw": 2.85}])
        raised = False
    except ValueError:
        raised = True
    check("the bounds assertion itself fires on the old 285% figure", raised)

    if not (ATTRIBUTION_TB930.exists() and ANALYST_TB_AUG.exists() and TEMPLATE.exists()):
        skip("Ted Britt August fixtures not present")
        return
    attribution = ai.parse_attribution_export(str(ATTRIBUTION_TB930))
    old = {r["intent"]: r for r in ra.intent_summary_rows(attribution)}
    check("Ted Britt with no vertical: 'Other pages' is now a share of visits, well under 100% "
          "(was 285% of visitors)", old["other"]["_share_raw"] < 1, old["other"]["share"])
    raw = json.loads(ANALYST_TB_AUG.read_text(encoding="utf-8"))
    analyst_mix = {m["label"]: m["visits"] for m in raw["totals"]["traffic_mix"]}
    ours = {c["label"]: c["visits"] for c in ra.intent_facts(attribution, vertical="auto")["classes"]}
    shared = [label for label in analyst_mix if label != "Other"]
    mismatched = {label: (ours.get(label), analyst_mix[label]) for label in shared
                  if ours.get(label) != analyst_mix[label]}
    check("auto categories reproduce the Analyst file's own Traffic Mix, same names, same "
          "visit counts (New VDP 2,818, Used VDP 2,113, ...)", not mismatched, mismatched)
    check("the Analyst's 'Other' equals our Other + Finance + Trade-In (the two classes we "
          "split out of it)",
          ours.get("Other pages", 0) + ours.get("Finance / Credit App", 0)
          + ours.get("Trade-In", 0) == analyst_mix["Other"],
          (ours.get("Other pages"), ours.get("Finance / Credit App"), ours.get("Trade-In"),
           analyst_mix["Other"]))

    OUT_DIR.mkdir(exist_ok=True)
    out = OUT_DIR / "TB930_fallback_auto.pptx"
    _, warnings = ra.build_report_deck(
        str(TEMPLATE), attribution, None, str(out), client_name="Ted Britt",
        goals_bullets=[], whats_next_bullets=["fallback check"], vertical="auto")
    prs = Presentation(str(out))
    url = next(s for s in prs.slides if s.has_notes_slide
               and slide_map.notes_key(s) == "report:url_report")
    text = " ".join(
        [sh.text_frame.text for sh in slide_map.iter_all_shapes(url.shapes) if sh.has_text_frame]
        + [c.text for sh in slide_map.iter_all_shapes(url.shapes)
           if getattr(sh, "has_table", False) and sh.has_table
           for r in sh.table.rows for c in r.cells])
    check("no raw path ('Searchnew.Aspx', '.aspx') anywhere on the fallback slide",
          "searchnew" not in text.lower() and ".aspx" not in text.lower(), text[:300])
    # URL redesign (2026-10-09): the top-pages table (where vehicles were
    # named) is gone; the slide is the combined goal path alone.
    check("the slide is the combined goal path alone (no top-pages table)",
          not any(sh.name == "TopUrlTable" for sh in slide_map.iter_all_shapes(url.shapes)),
          [sh.name for sh in slide_map.iter_all_shapes(url.shapes)])
    check("no percentage over 100 on the slide",
          all(float(p) <= 100 for p in re.findall(r"(\d+(?:\.\d+)?)%", text)),
          re.findall(r"(\d+(?:\.\d+)?)%", text))
    check("fallback deck builds without fit warnings", not warnings, warnings)

    # URL redesign (2026-10-09): one goal-path table, each step's page visits
    # (a sum, so it may exceed the visitor total) -- whole counts, no
    # percentages, no top-pages table.
    bad = []
    for sh in slide_map.iter_all_shapes(url.shapes):
        if not (getattr(sh, "has_table", False) and sh.has_table):
            continue
        for row in list(sh.table.rows)[1:]:
            cells = [c.text for c in row.cells]
            if any("%" in c for c in cells) or not cells[-1].replace(",", "").isdigit():
                bad.append(cells)
    check("every goal-path cell is a whole count (no percentages)", not bad, bad)
    check("the page-visits footnote explains the step sums", ra.PAGE_VISITS_FOOTNOTE in text,
          text[-300:])

    nwfcu = REPO / "Premion Website Attribution and Reach Extension (15).xlsx"
    if nwfcu.exists():
        n_att = ai.parse_attribution_export(str(nwfcu))
        home = next(r for r in ra.intent_summary_rows(n_att) if r["intent"] == "homepage")
        check("NWFCU homepage: the table shows its share of visits (36%); its genuine 72% "
              "reach stays out of the column, available to the narrative as 'reach'",
              home["share"] == "36%" and round(home["reach"] * 100) == 72,
              (home["share"], home["reach"]))

    stacked = {"threads": [{"head": "Inventory", "meaning":
               "An estimated $38,063,252 in revenue sold and an estimated $75,200,770 "
               "Pipeline Value across all shopped inventory."}]}
    alone = {"threads": [{"head": "Inventory", "meaning":
             "The campaign drove traffic to an estimated $75,200,770 Pipeline Value."}]}
    check("the pipeline check flags Revenue Sold and Pipeline Value side by side (the real "
          "Ted Britt draft's phrasing)", bool(app._pipeline_stack_violations(stacked)))
    check("...and passes Pipeline Value cited alone",
          not app._pipeline_stack_violations(alone), app._pipeline_stack_violations(alone))
    plus = {"url_intent_narrative": "$38M sold plus $37M still in the pipeline."}
    check("...and flags a '$X sold plus $Y pipeline' sentence with no 'revenue' word",
          bool(app._pipeline_stack_violations(plus)))
    representing = {"url_intent_narrative": (
        "Of the 1,696 vehicles those visitors shopped, 918 have since sold, representing an "
        "estimated Pipeline Value of $75,200,770 across all vehicles attributed visitors viewed.")}
    check("...and flags Pipeline tied to the sold count with one dollar figure (a real draft: "
          "'918 have since sold, representing an estimated Pipeline Value')",
          bool(app._pipeline_stack_violations(representing)))
    # v2 vocabulary (2026-10-01): the same rule under the new name. "Est." is
    # an abbreviation -- the splitter used to cut there, so the sold count and
    # the total landed in different "sentences" and both of these passed.
    v2_stacked = {"url_intent_narrative": (
        "An estimated $39,168,431 in Est. value sold and an Est. total value viewed of "
        "$75,200,770.")}
    v2_tied = {"url_intent_narrative": (
        "Of the 1,696 vehicles our audience viewed, 939 have since sold, with an Est. total "
        "value viewed of $75,200,770.")}
    v2_alone = {"url_intent_narrative": (
        "Of the 1,696 vehicles our audience viewed, 939 have since sold. The Est. total value "
        "viewed reached an estimated $75,200,770.")}
    check("v2: Est. value sold beside Est. total value viewed is flagged",
          bool(app._pipeline_stack_violations(v2_stacked)))
    check("v2: Est. total value viewed tied to the sold count is flagged ('Est.' doesn't end "
          "the sentence)", bool(app._pipeline_stack_violations(v2_tied)))
    check("v2: Est. total value viewed in a sentence of its own passes",
          not app._pipeline_stack_violations(v2_alone), app._pipeline_stack_violations(v2_alone))
    shopper = app._enforce_draft_rules(
        {"analyst_watchlist_narrative": "Keeps high-intent shoppers moving; vehicles they shopped.",
         "url_intent_narrative": ("The campaign drove 8,694 visits from in-market shoppers. "
                                  "Shoppers viewed 1,696 vehicles and 939 have since sold."),
         "threads": [{"head": "Website",
                      "meaning": "Streaming TV drove 8,694 visits from shoppers to the site."}]},
        {"analyst": {"period_end": "2026-08-31", "vehicles_viewed": 1696,
                     "vehicles_sold_since": 939, "visits_total": 8694}})
    check("'shopped'/'shoppers' become 'viewed'/'visitors' in Analyst text (a real v2 draft "
          "wrote 'high-intent shoppers')",
          shopper["analyst_watchlist_narrative"] == "Keeps high-intent visitors moving; vehicles they viewed.",
          shopper["analyst_watchlist_narrative"])
    check("...but website-attribution language is left alone: 'drove ... visits from in-market "
          "shoppers' stays, only the sentence citing Analyst sales changes (scope correction, "
          "2026-10-01)",
          shopper["url_intent_narrative"] == ("The campaign drove 8,694 visits from in-market "
                                              "shoppers. Visitors viewed 1,696 vehicles and 939 "
                                              "have since sold.")
          and _thread(shopper, "Website")["meaning"] == "Streaming TV drove 8,694 visits from "
                                                       "shoppers to the site.",
          (shopper["url_intent_narrative"], _thread(shopper, "Website")))
    nu_facts = {"analyst": {"period_end": "2026-08-31", "new_vs_used": {
        "look_to_book_gap_material": True, "higher_rate_side": "used",
        "look_to_book_pct_new": 43.0, "look_to_book_pct_used": 73.1}}}
    no_action = {"threads": [
        {"head": "New & Used VDP Demand", "finding": "New VDP pages drew 32.4% of visits.",
         "meaning": "m", "action": None},
        {"head": "Used Inventory Moving Faster",
         "finding": "Used vehicles carry a 73.1% Look-to-Book rate versus 43.0% for new.",
         "meaning": "m", "action": None, "action_tier": None}]}
    filled = app._enforce_draft_rules(no_action, nu_facts)
    # Auto group review (2026-11): used outselling new is normal dealer behaviour,
    # never a campaign finding -- the thread goes, and no action shifts
    # creative toward either side (the old fixed action is gone).
    check("a material New vs. Used gap is no longer a thread, and no 'shift toward used' action "
          "is supplied",
          _thread(filled, "Used Inventory Moving Faster") is None
          and not any("toward used" in str(t.get("action") or "") for t in filled["threads"]),
          filled["threads"])
    shift = {"threads": [{"head": "Website Visits Climbed", "finding": "f", "meaning": "m",
                          "action": "Shift Streaming TV creative emphasis toward used vehicle "
                                    "inventory. Keep all three spots in rotation."}]}
    check("...and a drafted 'shift creative toward used' sentence is removed, the rest kept",
          _thread(app._enforce_draft_rules(shift, nu_facts), "Website Visits Climbed")["action"]
          == "Keep all three spots in rotation.")
    check("...and nothing is swapped without the Analyst",
          app._swap_analyst_vocabulary({"url_intent_narrative": "shoppers"}, {"analyst": None})
          ["url_intent_narrative"] == "shoppers")
    sped = app._swap_analyst_vocabulary(
        {"threads": [{"head": "Used Inventory Moving Faster",
                      "finding": "57% of visits went to new inventory, but used is moving faster: "
                                 "73.1% Look-to-Book vs. 43.0% for new."}]}, nu_facts)["threads"][0]
    check("Look-to-Book is a rate: a drafted 'moving faster' becomes 'sold at a higher rate'",
          sped["head"] == "Used Inventory Sold at a Higher Rate"
          and sped["finding"] == "57% of visits went to new inventory, but used sold at a higher "
                                 "rate: 73.1% Look-to-Book vs. 43.0% for new.", sped)

    # The deterministic backstops after the retry -- real sentences from the
    # Ted Britt drafts that survived a corrective retry.
    # vdp_visit_share carries the real 56.7% the kept sentence quotes -- the
    # number-trace rule (QA-007) would otherwise remove it too, correctly.
    facts_ott = {"analyst": {"period_end": "2026-08-31", "vdp_visit_share": 0.567},
                 "ott_retargeting": {"impressions": 1}}
    survived = {
        "url_intent_narrative": (
            "56.7% of all attributed page visits landed on New or Used VDP pages. An estimated "
            "$38,063,252 in vehicles that attributed visitors shopped have since sold, with an "
            "additional estimated $75,200,770 in Pipeline Value across all shopped inventory."),
        "threads": [
            {"head": "Idea", "action_tier": 2, "meaning": "m",
             "action": "Add OTT Retargeting to build multi-screen frequency."},
            {"head": "Site", "action_tier": 2, "meaning": "m",
             "action": "Consider Site Retargeting for lead-page visitors."}],
        "goal_alignment_notes": []}
    fixed = app._enforce_draft_rules(survived, facts_ott)
    check("a stacked Pipeline sentence that survived the retry is removed; the rest stays",
          # "page views", never "page visits", in drafted text (2026-12-17).
          fixed["url_intent_narrative"] == "56.7% of all attributed page views landed on New "
                                           "or Used VDP pages."
          and not app._pipeline_stack_violations(fixed), fixed["url_intent_narrative"])
    check("an 'add OTT Retargeting' idea is dropped when retargeting is already running; "
          "Site Retargeting (a different product) is kept",
          fixed["threads"][0]["action"] is None
          and fixed["threads"][1]["action"] == "Consider Site Retargeting for lead-page visitors.",
          fixed["threads"])
    check("both removals are recorded in the draft notes, never silent",
          len(fixed["goal_alignment_notes"]) == 2, fixed["goal_alignment_notes"])
    only_stacked = {"url_intent_narrative": "An estimated $38M sold and a $75M Pipeline Value."}
    check("a field left empty becomes None, so the slide uses its computed sentence",
          app._strip_pipeline_stacking(only_stacked, facts_ott)["url_intent_narrative"] is None)


ANALYST_DECK = REPO / "Auto Group (5 Sites) - 10_51 AM ET_Summary (1).pptx"


def check_cross_facts_and_order():
    """Ted Britt review, 2026-10-01: richer facts joined from the export's
    own vehicle pages, and Takeaways closing the deck."""
    print("\nCross-source Analyst facts, and Takeaways last")
    check("model families match across the two sources' spellings",
          [an.model_family_key(m) for m in ("F-150", "F 150 Lariat", "GX-460", "Gx 460 Premium",
                                            "SILVERADO 2500 HD", "Q7 55 Prestige")]
          == ["F150", "F150", "GX460", "GX460", "SILVERADO", "Q7"])
    check("a short letter code before a model number stays a code (GX 460, not Gx 460)",
          an._title_label("2020 LEXUS GX 460 PREMIUM PKG") == "2020 Lexus GX 460 Premium Pkg",
          an._title_label("2020 LEXUS GX 460 PREMIUM PKG"))
    if not (ATTRIBUTION_TB930.exists() and ANALYST_TB_AUG.exists() and TEMPLATE.exists()):
        skip("Ted Britt August fixtures not present")
        return
    attribution = ai.parse_attribution_export(str(ATTRIBUTION_TB930))
    analyst = an.parse_analyst_facts(str(ANALYST_TB_AUG))
    raw = json.loads(ANALYST_TB_AUG.read_text(encoding="utf-8"))["totals"]
    x = ra.analyst_cross_facts(analyst, attribution)
    nu = x["new_vs_used"]
    check("the export's vehicle pages total the Analyst's own vehicles viewed (1,696)",
          nu["new_vehicles_viewed"] + nu["used_vehicles_viewed"] == raw["vehicles_shopped"] == 1696)
    check("new/used viewed counts reproduce the Analyst's OWN Look-to-Book from its sold counts "
          "(430/1,000 = 43.0%, 509/696 = 73.1%)",
          round(raw["vehicles_sold_new"] / nu["new_vehicles_viewed"] * 100, 1) == raw["look_to_book_pct_new"]
          and round(raw["vehicles_sold_used"] / nu["used_vehicles_viewed"] * 100, 1)
          == raw["look_to_book_pct_used"], nu)
    check("used sold at the higher rate and the gap is material", nu["higher_rate_side"] == "used"
          and nu["look_to_book_gap_material"], nu)
    check("no model is emitted with more sold than viewed",
          all(m["sold_since"] <= m["viewed"] for m in x["models_viewed_vs_sold"]))
    f150_viewed = sum(m["count"] for m in raw["shopped_by_make_model"]
                      if an.model_family_key(m["model"]) == "F150")
    f150_sold = sum(m["count"] for m in raw["sold_by_make_model"]
                    if an.model_family_key(m["model"]) == "F150")
    top = x["models_viewed_vs_sold"][0]
    check(f"F-150 is the most-viewed family, {f150_viewed} viewed / {f150_sold} sold (the file's "
          "own by-model rows, every F-150 trim folded together)",
          (top["model"], top["viewed"], top["sold_since"]) == ("Ford F-150", f150_viewed, f150_sold), top)
    gap = x["store_gap"]
    check("store gap: Chantilly 59.5% vs Chevrolet 43.0%, material, by the Analyst's own store names",
          (gap["strongest"], gap["strongest_pct"], gap["weakest"], gap["weakest_pct"], gap["material"])
          == ("Ted Britt Ford of Chantilly", 59.5, "Ted Britt Chevrolet", 43.0, True), gap)
    check("stores are keyed on their domain (a store's identity; site ids are name slugs)",
          x["stores"][0]["domain"] == "tedbrittchantilly.com", x["stores"][:1])
    check("a store with traffic but no vehicles (the truck shop) isn't in the scoreboard",
          not any("truckshop" in s["store"].lower() for s in x["stores"]), x["stores"])
    check("every Missed Opportunity is joined to its page: year/trim, new/used and Est. price",
          all(m["new_or_used"] for m in x["missed_opportunities"])
          and x["missed_opportunities"][0] == {"vehicle": "2026 Ford Mustang Dark Horse SC",
                                               "new_or_used": "new", "visits": 58, "est_value": 45000},
          x["missed_opportunities"][:2])
    lexus = [m["vehicle"] for m in x["missed_opportunities"] if "Lexus" in m["vehicle"]]
    check("a trim word the model name already carries isn't repeated (GX-460, not 'Gx-460 460')",
          lexus == ["2020 Lexus GX-460 Premium Pkg"], lexus)
    tiers = {t["tier"]: t for t in x["price_tiers"]}
    viewed_total = sum(t["count"] for t in raw["shopped_by_price_tier"])
    check("price tiers carry % of viewed from the file's own shopped_by_price_tier",
          abs(tiers["Budget (<$30k)"]["share_of_viewed"] - 305 / viewed_total) < 1e-9
          and abs(sum(t["share_of_sold"] for t in x["price_tiers"]) - 1) < 1e-9, tiers)
    check("Budget over-indexes (24% of sold vs 18% of viewed); Core and Premium don't",
          [t["tier"] for t in x["price_tiers"] if t["over_indexes"]] == ["Budget (<$30k)"],
          x["price_tiers"])
    facts = ra.build_facts_payload(attribution, None, analyst=analyst, client_name="Ted Britt Ford")
    blob = json.dumps(facts["analyst"])
    vins = [v["vin"] for v in raw["missed_opportunities"]["vehicles"] if v.get("vin")]
    check(f"none of the file's {len(vins)} VINs reach the model-facing facts",
          vins and not any(v in blob for v in vins))
    check("the model never sees 'shopped', 'pipeline', a benchmark, an influence count or the "
          "visit bands (v2 fields the report deliberately leaves out)",
          not re.findall(r"shopped|pipeline|benchmark|influence|visit_band", blob.lower()),
          re.findall(r"\w*(?:shopped|pipeline|benchmark|influence|visit_band)\w*", blob.lower()))
    period = ra.period_facts_for_report(attribution, analyst=analyst)["analyst"]
    check("visit bands ride in period_facts only (for later months), never the draft payload",
          period["visit_bands"] and "look_to_book_by_visit_band" not in blob, period)

    for label, deck in (("without", None), ("with", ANALYST_DECK)):
        if deck is not None and not deck.exists():
            skip(f"{deck.name} not present")
            continue
        out = OUT_DIR / f"TB930_order_{label}_append.pptx"
        ra.build_report_deck(str(TEMPLATE), attribution, None, str(out),
                             client_name="Ted Britt", goals_bullets=[],
                             whats_next_bullets=["order check"], analyst=analyst,
                             extra_deck_path=str(deck) if deck else None)
        prs = Presentation(str(out))
        last = prs.slides[len(prs.slides._sldIdLst) - 1]
        check(f"Takeaways is the last slide ({label} the Analyst deck appended)",
              last.has_notes_slide and slide_map.notes_key(last) == "report:takeaways")
        check(f"...and the package is structurally clean ({label} append)",
              not package_check.check_package(str(out)))


TEMPLATE_V015 = REPO / "REPORT_MASTER_v0_15.pptx"


def _slide_texts(prs, key):
    slide = next((s for s in prs.slides if s.has_notes_slide and slide_map.notes_key(s) == key), None)
    if slide is None:
        return None, None
    texts, tables = [], {}
    for sh in slide_map.iter_all_shapes(slide.shapes):
        if sh.has_text_frame:
            texts.append(sh.text_frame.text)
        if getattr(sh, "has_table", False) and sh.has_table:
            tables[sh.name] = [[c.text for c in r.cells] for r in sh.table.rows]
    return texts, tables


def check_native_slides():
    """REPORT_MASTER_v0_15's native Analyst slides (Matt's build_v0_15.py).
    A v2 file fills every column; a v1 file hides the v2-only columns."""
    print("\nNative Analyst slides (v0_15)")
    v2 = an.parse_analyst_facts(json.dumps(dict(json.loads(_synthetic()), schema_version=2)).encode())
    check("a schema_version 2 file is accepted", v2["schema_version"] == 2)
    draft = {"threads": [{"head": "W", "meaning": "m",
                          "action": "Prioritize the Missed Opportunities watch list below -- check photos."}],
             "url_intent_narrative": "The Store Scoreboard above shows it."}
    cleaned = app._strip_list_position_words(draft)
    check("'watch list below' / 'Scoreboard above' lose the position word, keep the name",
          cleaned["threads"][0]["action"] == "Prioritize the Missed Opportunities watch list -- check photos."
          and cleaned["url_intent_narrative"] == "The Store Scoreboard shows it.", cleaned)
    for path in (ATTRIBUTION_TB930, ANALYST_TB_AUG, TEMPLATE_V015):
        if not path.exists():
            skip(f"{path.name} not present")
            return
    attribution = ai.parse_attribution_export(str(ATTRIBUTION_TB930))
    analyst = an.parse_analyst_facts(str(ANALYST_TB_AUG))
    client = "Ted Britt Ford & Ted Britt Chantilly"
    check("client-store pre-guess finds the store named in the client's own name, by domain",
          ra.guess_client_stores(analyst, client) == ["tedbrittchantilly.com"],
          ra.guess_client_stores(analyst, client))

    def build(name, data, stores=None):
        out = OUT_DIR / name
        _, w = ra.build_report_deck(str(TEMPLATE_V015), attribution, None, str(out),
                                    client_name=client, goals_bullets=[],
                                    whats_next_bullets=["native check"], vertical="auto",
                                    analyst=data, analyst_client_stores=stores)
        return Presentation(str(out)), out, w

    prs, out, w = build("TB930_v015_v2.pptx", analyst, ["tedbrittchantilly.com"])
    keys = [slide_map.notes_key(s) for s in prs.slides]
    check("all three native slides present, after zip/ott and before Takeaways (last)",
          keys[-4:] == ["report:analyst_inventory", "report:analyst_watchlist",
                        "report:analyst_group", "report:takeaways"], keys)
    check("no fit warnings, package clean", not w and not package_check.check_package(str(out)),
          w)
    all_text = " ".join(sh.text_frame.text for s in prs.slides for sh in slide_map.iter_all_shapes(s.shapes)
                        if sh.has_text_frame)
    all_cells = " ".join(c.text for s in prs.slides for sh in slide_map.iter_all_shapes(s.shapes)
                         if getattr(sh, "has_table", False) and sh.has_table
                         for r in sh.table.rows for c in r.cells)
    check("no token left anywhere", "{{" not in all_text + all_cells)
    check("no 'shopped', 'pipeline' or influence wording anywhere in the deck",
          not re.findall(r"shopp|pipeline|influenc", (all_text + all_cells).lower()),
          re.findall(r"\w*(?:shopp|pipeline|influenc)\w*", (all_text + all_cells).lower()))
    texts, tables = _slide_texts(prs, "report:analyst_inventory")
    check("inventory tiles carry the file's own figures (939 / $39,168,431 / $75,200,770 / "
          "55.4% / 43.0% / 73.1%) under the v2 labels",
          all(v in texts for v in ("939", "$39,168,431", "$75,200,770", "55.4%", "43.0%", "73.1%",
                                   "Est. value sold", "Viewed vehicles sold", "Est. total value viewed")),
          texts)
    check("the two dollar tiles are never side by side (the units tile sits between them)",
          ra._ANALYST_ROW1_TILES == ("AnalystRevenueTile", "AnalystUnitsTile", "AnalystPipelineTile"),
          ra._ANALYST_ROW1_TILES)
    check("no influence tile, whatever the file carries (sold_above_benchmark is ignored)",
          not any("campaign visits" in t for t in texts), texts)
    check("tier table is Tier | Sold | % of sold | % of viewed (never 'Units sold')",
          tables["AnalystTierTable"][0] == ["Tier", "Sold", "% of sold", "% of viewed"],
          tables["AnalystTierTable"][0])
    check("models table header and first row: Ford F-150, 213 viewed / 121 sold",
          tables["AnalystModelsTable"][0][:3] == ["Model", "Viewed", "Sold"]
          and tables["AnalystModelsTable"][1][:3] == ["Ford F-150", "213", "121"],
          tables["AnalystModelsTable"][:2])
    texts, tables = _slide_texts(prs, "report:analyst_watchlist")
    check("watch list: Est. price column, 10 rows, no VIN",
          tables["AnalystWatchlistTable"][0] == ["Vehicle", "New/Used", "Visits", "Est. price"]
          and tables["AnalystWatchlistTable"][1][-1] == "$45,000"
          and len(tables["AnalystWatchlistTable"]) == 11
          and "1FA6P8GJ3T5551409" not in str(tables), tables["AnalystWatchlistTable"][:2])
    texts, tables = _slide_texts(prs, "report:analyst_group")
    rows = tables["AnalystGroupTable"][1:]
    # The Analyst flags both Ford sites as group sites, but each names a
    # make -- they're stores, so no "(group site)" (Matt, 2026-11).
    check("scoreboard: the Analyst's own dealer names, sorted by Look-to-Book, the client "
          "marked by domain; named stores never labelled group sites",
          [r[0] for r in rows] == ["Ted Britt Ford of Chantilly", "Ted Britt Chantilly Lincoln",
                                   "Ted Britt Ford of Fairfax", "Ted Britt Chevrolet"]
          and rows[0][-1] == "Client" and all(r[-1] == "" for r in rows[1:]), rows)
    check("the truck shop (traffic, no vehicles) is named in the footnote by its domain -- its "
          "dealer_name is only the slug run together",
          any("tedbritttruckshop.com" in t for t in texts)
          and not any("Tedbritttruckshop" in t for t in texts), texts)
    check("store_label keeps a real dealer name and falls back to the domain only for a slug",
          an.store_label({"dealer_name": "Ted Britt Chevrolet", "domain": "tedbrittchevrolet.com"})
          == "Ted Britt Chevrolet"
          and an.store_label({"dealer_name": "Tedbritttruckshop", "domain": "tedbritttruckshop.com"})
          == "tedbritttruckshop.com")

    if ANALYST_TB_AUG_V1.exists():
        prs1, out1, w1 = build("TB930_v015_v1.pptx", an.parse_analyst_facts(str(ANALYST_TB_AUG_V1)))
        _t1, t1 = _slide_texts(prs1, "report:analyst_inventory")
        _t2, t2 = _slide_texts(prs1, "report:analyst_watchlist")
        check("a v1 file still builds: no '% of viewed' tier column, no 'Est. price' (v2-only)",
              t1["AnalystTierTable"][0] == ["Tier", "Sold", "% of sold"]
              and t2["AnalystWatchlistTable"][0] == ["Vehicle", "New/Used", "Visits"]
              and not w1 and not package_check.check_package(str(out1)),
              (t1["AnalystTierTable"][0], t2["AnalystWatchlistTable"][0], w1))
    else:
        skip(f"{ANALYST_TB_AUG_V1.name} not present")

    prs3, _o3, _w3 = build("TB930_v015_none.pptx", None)
    keys3 = [slide_map.notes_key(s) for s in prs3.slides]
    check("no Analyst file: every analyst_set slide dropped, Takeaways still last",
          not any(k.startswith("report:analyst_") for k in keys3 if k) and keys3[-1] == "report:takeaways",
          keys3)


TEMPLATE_V016 = REPO / "REPORT_MASTER_v0_16.pptx"
HE_FIXTURES = REPO / "tests" / "fixtures" / "analyst"
ANALYST_HIGHLIGHT = HE_FIXTURES / "ted_britt_aug2026_highlight.json"
ANALYST_FILTER = HE_FIXTURES / "ted_britt_aug2026_filter.json"
ANALYST_OFF = HE_FIXTURES / "ted_britt_aug2026_off.json"
ANALYST_PRECHANGE = HE_FIXTURES / "ted_britt_aug2026_prechange_v2.json"
# Written by the code as it stood BEFORE the High-Engagement Filter change,
# against v0_15 -- the "renders exactly as before" reference.
PRECHANGE_SLIDES_BEFORE = HE_FIXTURES / "prechange_v2_v015_slides_before.json"
PRECHANGE_PAYLOAD_BEFORE = HE_FIXTURES / "prechange_v2_payload_before.json"
# The ONLY differences a pre-change file may show against that reference:
# the wording changes the Analyst handoff asked for everywhere (2026-10-26).
PRECHANGE_ALLOWED_CHANGES = {
    "Where Visitors Went": "Traffic Mix: Where the Audience Browsed",
    # Response Timing states the 8-15 day share at 30%+ (follow-ups, 2026-12-01).
    ("About 2 in 10 visits with referral data arrived direct. About 1 in 4 visits with timing "
     "data came within 3 days of exposure."):
        ("About 2 in 10 visits with referral data arrived direct. About 1 in 4 visits with timing "
         "data came within 3 days of exposure. 55% of visits with timing data came 8 to 15 days "
         "after an ad."),
    "Units sold": "Sold",
    "% of units sold": "% of sold",
    # The breakdown table names audiences as the rest of the deck does --
    # humanized, or the rep's own name (multi-audience bank review, 2026-11).
    "AUTO Ford Intenders": "Ford Intenders",
    "AUTO Make Chevrolet": "Make Chevrolet",
    "AUTO Make Lincoln": "Make Lincoln",
    # ZIP areas come from the postal lookup table, not the nearest Census
    # place (community college review, 2026-11-23).
    "Herndon": "Chantilly",
    "Leesburg": "Ashburn",
    "Vienna": "McLean",
    # The breakdown slide names its dimension and leads with the finding
    # (wrap-up bank review, 2026-11-30, B5).
    "ATTRIBUTED RATE BY DIMENSION": "ATTRIBUTED RATE BY AUDIENCE",
    "HOW THE DIMENSIONS COMPARE": "AUDIENCES, HIGHEST RATE FIRST",
    "Attribution broke out by audience -- 6.14% overall attributed rate.":
        "Ford Intenders led the audiences at a 6.62% attributed rate; Make Lincoln trailed at "
        "4.95%.",
}
# ...and the one in-sentence change: Look-to-Book is a rate, not a speed
# (Matt, 2026-10-27), so the new-vs-used sentence and its payload key changed.
PRECHANGE_ALLOWED_PHRASES = {"Used inventory is moving fastest:": "Used vehicles sold at a higher rate:",
                             "20151 (Herndon)": "20151 (Chantilly)",
                             # Currency in prose is rounded; tiles keep the exact figure (2026-10-27).
                             "Est. value sold: $39,168,431.": "Est. value sold: $39.2M.",
                             # Several audiences: the default bullet names the strongest by
                             # rate (multi-audience bank review, 2026-11).
                             "AUTO Ford Intenders led all audiences": "Ford Intenders led all audiences",
                             "attributed rate led by Ford Intenders, the top-performing audience "
                             "segment.": "attributed rate for Ford Intenders, the strongest-"
                                         "responding audience."}
PRECHANGE_PAYLOAD_RENAMES = {"faster_side": "higher_rate_side"}
# Client-facing wording the handoff rules out (QA rule R34).
BANNED_WORDS = re.compile(r"shopp|units? sold", re.IGNORECASE)
# Any rate/speed comparison for high-engagement vehicles (QA rule R35).
LIFT_WORDS = re.compile(r"faster|higher rate|lift|outperform|more likely|quicker|sold more",
                        re.IGNORECASE)


def _he_synthetic(mode="highlight", sold=12, holds=False, below_viewed=40, he_viewed=30,
                  conditions=((("USED", 10, 8, 80.0, 30, 15, 50.0)), ("NEW", 20, 4, 20.0, 10, 2, 20.0))):
    data = json.loads(_synthetic())
    data["schema_version"] = 2
    data["meta"].update(vdp_filter_mode=mode, vdp_visit_threshold=1 if mode == "highlight" else 5)
    if mode == "highlight":
        data["meta"]["high_engagement_threshold_visits"] = 5
        data["totals"]["high_engagement"] = {
            "threshold_visits": 5, "viewed": he_viewed, "sold": sold, "look_to_book_pct": 60.0,
            "est_value_sold": 480000, "est_value_viewed": 900000, "share_of_sold_pct": 15.0,
            "below_threshold": {"viewed": below_viewed, "sold": 18, "look_to_book_pct": 45.0},
            "lift_pts": 15.0, "comparison_holds": holds, "min_group_viewed": 20,
            "by_condition": [{"condition": c, "viewed": v, "sold": s, "look_to_book_pct": l,
                              "below_viewed": bv, "below_sold": bs, "below_look_to_book_pct": bl}
                             for c, v, s, l, bv, bs, bl in conditions],
            "sold_by_price_tier": [{"tier": "CORE_30K_60K", "label": "Core ($30k-$60k)", "count": 9},
                                   {"tier": "BUDGET_30K", "label": "Budget (<$30k)", "count": 3}],
        }
    return an.parse_analyst_facts(json.dumps(data).encode())


def _deck_text(prs):
    out = []
    for s in prs.slides:
        for sh in slide_map.iter_all_shapes(s.shapes):
            if sh.has_text_frame:
                out.append(sh.text_frame.text)
            if getattr(sh, "has_table", False) and sh.has_table:
                out += [c.text for r in sh.table.rows for c in r.cells]
    return " ".join(out)


def check_high_engagement():
    """The Analyst's High-Engagement Filter (app_build 2026.10.26, schema
    still v2): highlight mode adds a high-engagement callout and slide, filter
    mode caveats every figure, and a file from before it renders as it did."""
    print("\nHigh-Engagement Filter")
    pre = an.parse_analyst_facts(_synthetic())
    check("a file without vdp_filter_mode parses to exactly the old keys",
          not {"vdp_filter_mode", "vdp_visit_threshold", "high_engagement_threshold_visits"} & set(pre)
          and an.filter_mode(pre) is None and an.high_engagement(pre) is None
          and an.filter_caveat(pre) is None, sorted(pre))
    check("...and its payload gets no filter key and no high-engagement block",
          not re.findall(r"high_engagement|min_campaign_visits",
                         json.dumps(an.payload_facts(pre))))

    for sold, expected in ((2, False), (3, True), (0, False)):
        he = _he_synthetic(sold=sold)
        check(f"section {'shown' if expected else 'skipped'} with {sold} high-engagement sales "
              f"(skip under 3)", (an.high_engagement(he) is not None) == expected
              and ra.analyst_slides_apply(he, {})["report:analyst_high_engagement"] == expected)
    check("a highlight file with no high_engagement block shows no section",
          an.high_engagement(_he_synthetic(mode="highlight") | {"totals": {}}) is None)

    he_file = _he_synthetic()
    block = an.high_engagement(he_file)
    check("comparison_holds false -> no comparison", not an.comparison_holds(block))
    check("comparison_holds true with 20+ viewed on both sides -> comparison",
          an.comparison_holds(an.high_engagement(_he_synthetic(holds=True))))
    check("comparison_holds true but a side under 20 viewed -> no comparison (the per-store rule)",
          not an.comparison_holds(an.high_engagement(_he_synthetic(holds=True, below_viewed=19)))
          and not an.comparison_holds(an.high_engagement(_he_synthetic(holds=True, he_viewed=19))))

    text = ra.analyst_high_engagement_narrative(he_file, block)
    check("comparison_holds false: the narrative reports the mix only, no rate or speed claim",
          text and not LIFT_WORDS.search(text), text)
    held = _he_synthetic(holds=True, conditions=(("USED", 10, 8, 80.0, 30, 15, 50.0),
                                                 ("NEW", 20, 4, 20.0, 10, 2, 20.0)))
    text = ra.analyst_high_engagement_narrative(held, an.high_engagement(held))
    check("comparison_holds true, mostly used: like-for-like used rate, 'sold at a higher rate', "
          "never 'faster'",
          text.startswith("Among used vehicles, those with 5+ campaign visits sold at a higher "
                          "rate: 80.0% Look-to-Book vs. 50.0%") and "faster" not in text, text)
    mixed = _he_synthetic(holds=True, conditions=(("USED", 15, 6, 40.0, 30, 9, 30.0),
                                                  ("NEW", 15, 6, 40.0, 10, 3, 30.0)))
    text = ra.analyst_high_engagement_narrative(mixed, an.high_engagement(mixed))
    check("comparison_holds true, no dominant condition: the overall rate (60.0% vs. 45.0%)",
          text.startswith("Vehicles with 5+ campaign visits sold at a higher rate: 60.0% "
                          "Look-to-Book vs. 45.0%"), text)
    note = ra.analyst_inventory_note(he_file)
    check("Executive Summary callout: counts and value only",
          note == "12 of the 80 viewed vehicles sold drew 5+ campaign visits, representing an "
                  "est. $480K in value sold." and not LIFT_WORDS.search(note), note)

    flt = _he_synthetic(mode="filter")
    check("filter mode: no high-engagement section, a caveat naming the threshold",
          an.high_engagement(flt) is None
          and an.filter_caveat(flt) == "Based on vehicles with 5+ campaign visits, not every "
                                       "vehicle our audience viewed."
          and ra.analyst_inventory_note(flt) == an.filter_caveat(flt))
    check("filter mode: the headline says the totals are the 5+ visit subset",
          ra.analyst_headline_note(flt) == "Of the 200 vehicles with 5+ campaign visits, 80 have "
                                           "since sold.", ra.analyst_headline_note(flt))
    check("filter mode: the model is told the figures are limited to 5+ visits",
          an.payload_facts(flt).get("figures_limited_to_min_campaign_visits") == 5)

    for path in (ATTRIBUTION_TB930, TEMPLATE_V016, TEMPLATE_V015):
        if not path.exists():
            skip(f"{path.name} not present")
            return
    attribution = ai.parse_attribution_export(str(ATTRIBUTION_TB930))
    client = "Ted Britt Ford & Ted Britt Chantilly"

    def build(template, name, data):
        out = OUT_DIR / name
        _, w = ra.build_report_deck(str(template), attribution, None, str(out),
                                    client_name=client, goals_bullets=[],
                                    whats_next_bullets=["native check"], vertical="auto",
                                    analyst=data, analyst_client_stores=["tedbrittchantilly.com"])
        return Presentation(str(out)), out, w

    OUT_DIR.mkdir(exist_ok=True)
    if ANALYST_HIGHLIGHT.exists():
        data = an.parse_analyst_facts(str(ANALYST_HIGHLIGHT))
        raw = json.loads(ANALYST_HIGHLIGHT.read_text(encoding="utf-8"))
        he_raw = raw["totals"]["high_engagement"]
        check("the highlight fixture is the one this was written against (comparison_holds "
              "false, 153 of 939 sold, 5+ visits)",
              he_raw["comparison_holds"] is False and he_raw["sold"] == 153
              and raw["totals"]["vehicles_sold"] == 939 and he_raw["threshold_visits"] == 5)
        prs, out, w = build(TEMPLATE_V016, "TB930_v016_highlight.pptx", data)
        keys = [slide_map.notes_key(s) for s in prs.slides]
        check("Executive Summary then High-Engagement Sales, then the watch list",
              keys[keys.index("report:analyst_inventory") + 1] == "report:analyst_high_engagement"
              and keys[keys.index("report:analyst_high_engagement") + 1]
              == "report:analyst_watchlist", keys)
        check("no fit warnings, package clean, no token left",
              not w and not package_check.check_package(str(out)) and "{{" not in _deck_text(prs),
              w)
        texts, tables = _slide_texts(prs, "report:analyst_inventory")
        check("Executive Summary keeps the FULL headline and tiles (1,696 / 939 / $39,168,431)",
              "Executive Summary" in texts
              and "Of the 1,696 vehicles our audience viewed, 939 have since sold." in texts
              and "939" in texts and "$39,168,431" in texts, texts)
        check("the new-vs-used sentence reads the TOTALS (73.1% / 43.0%), not the "
              "high-engagement block", any("Used vehicles sold at a higher rate: 73.1% Look-to-Book "
                                           "vs. 43.0% for new." in t for t in texts), texts)
        check("...plus the high-engagement callout, from the file's own block",
              "153 of the 939 viewed vehicles sold drew 5+ campaign visits, representing an "
              "est. $6.3M in value sold." in texts, texts)
        check("...rounded in the sentence only: the High-Engagement slide's tile keeps "
              "$6,343,957", ra._money_prose(6343957) == "$6.3M"
              and ra._money_prose(950400) == "$950K" and ra._money_prose(1499) == "$1,499")
        texts, tables = _slide_texts(prs, "report:analyst_high_engagement")
        slide_text = " ".join(texts) + " ".join(c for row in sum(tables.values(), []) for c in row)
        check("High-Engagement slide: title with N, tiles 153 / $6,343,957 / 16.3%",
              "High-Engagement Sales: 5+ Campaign Visits" in texts
              and all(v in texts for v in ("153", "$6,343,957", "16.3%")), texts)
        check("comparison_holds false: no Look-to-Book columns and no rate or speed claim on the "
              "slide", tables["AnalystHeConditionTable"][0] == ["Condition", "Viewed", "Sold"]
              and not LIFT_WORDS.search(slide_text), tables["AnalystHeConditionTable"])
        check("condition and tier rows are the file's own (New 148/64, Used 126/89; Core 101)",
              tables["AnalystHeConditionTable"][1:] == [["New", "148", "64"], ["Used", "126", "89"]]
              and tables["AnalystHeTierTable"][1][:2] == ["Core ($30k-$60k)", "101"], tables)
        check("glossary entry in the footnote",
              any("a conservative subset of Viewed Vehicles Sold" in t for t in texts), texts)
        deck = _deck_text(prs)
        check("no 'shopped' or 'units sold' anywhere in the deck", not BANNED_WORDS.search(deck),
              BANNED_WORDS.findall(deck))
        check("section titles match the Analyst's own deck",
              all(t in deck for t in ("Traffic Mix: Where the Audience Browsed", "Executive Summary",
                                      "Missed Opportunities: The Watch List",
                                      "Auto Group Performance")))
    else:
        skip(f"{ANALYST_HIGHLIGHT.name} not present")

    if ANALYST_FILTER.exists():
        data = an.parse_analyst_facts(str(ANALYST_FILTER))
        raw = json.loads(ANALYST_FILTER.read_text(encoding="utf-8"))
        n = raw["meta"]["vdp_visit_threshold"]
        check("the filter fixture is a filter-mode export with no high_engagement block",
              raw["meta"]["vdp_filter_mode"] == "filter" and "high_engagement" not in raw["totals"])
        prs, out, w = build(TEMPLATE_V016, "TB930_v016_filter.pptx", data)
        keys = [slide_map.notes_key(s) for s in prs.slides]
        deck = _deck_text(prs)
        texts, _t = _slide_texts(prs, "report:analyst_inventory")
        check("filter mode: no High-Engagement slide; the caveat on Executive Summary",
              "report:analyst_high_engagement" not in keys
              and f"Based on vehicles with {n}+ campaign visits, not every vehicle our audience "
                  f"viewed." in texts, (keys, texts))
        # 153 of 274 is the figure Matt checked in the file by hand before sending it.
        check("filter mode: the headline is the 5+ visit subset (153 of 274)",
              "Of the 274 vehicles with 5+ campaign visits, 153 have since sold." in texts, texts)
        check("filter mode: no 'shopped'/'units sold', package clean",
              not BANNED_WORDS.search(deck) and not package_check.check_package(str(out)))
    else:
        skip(f"{ANALYST_FILTER.name} not present -- drop the Analyst's filter-mode export there")

    if ANALYST_PRECHANGE.exists() and PRECHANGE_SLIDES_BEFORE.exists():
        data = an.parse_analyst_facts(str(ANALYST_PRECHANGE))
        check("the pre-change fixture predates the filter (no vdp_filter_mode)",
              "vdp_filter_mode" not in json.loads(ANALYST_PRECHANGE.read_text(encoding="utf-8"))["meta"])
        payload = ra.build_facts_payload(attribution, None, analyst=data, client_name=client)["analyst"]
        before = json.loads(PRECHANGE_PAYLOAD_BEFORE.read_text(encoding="utf-8"))["analyst"]
        nu_before = before.get("new_vs_used") or {}
        for old, new in PRECHANGE_PAYLOAD_RENAMES.items():
            if old in nu_before:
                nu_before[new] = nu_before.pop(old)
        check("pre-change file: the model-facing payload is identical to before (apart from the "
              "renamed new-vs-used side key)",
              json.loads(json.dumps(payload, default=str)) == before)
        prs, out, w = build(TEMPLATE_V015, "TB930_v015_prechange.pptx", data)
        reference = json.loads(PRECHANGE_SLIDES_BEFORE.read_text(encoding="utf-8"))
        now = []
        for s in prs.slides:
            items = []
            for sh in slide_map.iter_all_shapes(s.shapes):
                if sh.has_text_frame:
                    items.append([sh.name, sh.text_frame.text])
                if getattr(sh, "has_table", False) and sh.has_table:
                    items.append([sh.name, [[c.text for c in r.cells] for r in sh.table.rows]])
            now.append([slide_map.notes_key(s), items])

        # 2026-12-02: with no goals typed the cover keeps its box as
        # "Campaign overview" (it used to be dropped). Checked here, then
        # set aside so the rest of the cover is compared as before.
        overview = [i for i in now[0][1] if i[0] in ("Shape 13", "Text 14", "GoalsBullets")]
        check("pre-change file: the cover's box is the Campaign overview, from the setup",
              ["Text 14", "CAMPAIGN OVERVIEW"] in overview
              and any(i[0] == "GoalsBullets" and i[1].split(chr(10))[:2] == ["Tactics: Streaming TV", "Audiences: 3 segments"]
                      for i in overview), overview)
        now[0][1] = [i for i in now[0][1] if i not in overview]

        def allowed(value):
            if isinstance(value, list):
                return [allowed(v) for v in value]
            if isinstance(value, str):
                for old, new in PRECHANGE_ALLOWED_PHRASES.items():
                    value = value.replace(old, new)
            return PRECHANGE_ALLOWED_CHANGES.get(value, value)
        # 2026-12-17: the ZIP slide's table is ranked by attributed impressions
        # (it ranked by multiple of the average) under a new subtitle. Checked
        # here, then set aside so every other slide is compared as before.
        zip_now = next((items for key, items in now if key == "report:zip_analysis"), [])
        zip_rows = next((i[1] for i in zip_now if i[0] == "TopZipTable"), [])
        check("pre-change file: the ZIP slide carries the new subtitle and its table",
              any(i[1] == ra.ZIP_SUBTITLE_QUALIFIED for i in zip_now if isinstance(i[1], str))
              and len(zip_rows) >= 2, zip_now[:4])
        now = [s for s in now if s[0] != "report:zip_analysis"]
        reference["slides"] = [s for s in reference["slides"] if s[0] != "report:zip_analysis"]
        check("pre-change file on v0_15: every slide's text identical to before, apart from the "
              "requested wording changes", allowed(reference["slides"]) == now and not w,
              [(k, i) for (k, i), (k2, i2) in zip(allowed(reference["slides"]), now) if i != i2][:2])
        prs, out, w = build(TEMPLATE_V016, "TB930_v016_prechange.pptx", data)
        keys = [slide_map.notes_key(s) for s in prs.slides]
        texts, _t = _slide_texts(prs, "report:analyst_inventory")
        check("pre-change file on v0_16: no High-Engagement slide, no callout or caveat line",
              "report:analyst_high_engagement" not in keys
              and not any(("campaign visits, representing" in t or t.startswith("Based on vehicles")) for t in texts)
              and not w, (keys, texts))
    else:
        skip(f"{ANALYST_PRECHANGE.name} / its pre-change reference not present")

    # New vs. used: a rate, never a speed; the Analyst's own call decides the side.
    even = {"look_to_book_pct_new": 50.0, "look_to_book_pct_used": 51.0,
            "higher_sell_through_condition": "EVEN"}
    check("higher_sell_through_condition decides the side; EVEN names no winner",
          an.higher_rate_condition({**even, "higher_sell_through_condition": "USED"}) == "used"
          and an.higher_rate_condition({**even, "higher_sell_through_condition": "NEW"}) == "new"
          and an.higher_rate_condition(even) is None
          and an.higher_rate_condition({"look_to_book_pct_new": 43.0, "look_to_book_pct_used": 73.1,
                                        "faster_condition": "USED"}) == "used")
    cross_even = {"new_vs_used": {"look_to_book_pct_new": 30.0, "look_to_book_pct_used": 60.0,
                                  "look_to_book_gap_material": False}}
    check("...and with no side there's no winner sentence on Executive Summary",
          "higher rate" not in ra.analyst_inventory_narrative({"totals": {}}, cross_even))

    # A store the Analyst marks with no vehicle data is left off the scoreboard and named
    # in the footnote, never shown as zeros -- by its data_status when the export has one.
    flagged = {"sites": [{"site_id": "a", "data_status": "ok"},
                         {"site_id": "b", "data_status": "no_vehicle_data"}, {"site_id": "c"}]}
    check("data_status other than 'ok' leaves a store off the scoreboard, whatever its counts; "
          "an older export without it goes by vehicles viewed",
          an.store_has_vehicle_data(flagged, "a", {"vehicles_shopped": 10})
          and not an.store_has_vehicle_data(flagged, "b", {"vehicles_shopped": 10})
          and an.store_has_vehicle_data(flagged, "c", {"vehicles_shopped": 3})
          and not an.store_has_vehicle_data(flagged, "c", {"vehicles_shopped": 0}))

    if ANALYST_OFF.exists():
        data = an.parse_analyst_facts(str(ANALYST_OFF))
        raw = json.loads(ANALYST_OFF.read_text(encoding="utf-8"))
        # 938 of 1,685 is the figure Matt read from the file by hand before sending it.
        check("the off fixture is an off-mode export with no high_engagement block",
              raw["meta"]["vdp_filter_mode"] == "off" and "high_engagement" not in raw["totals"])
        check("off mode: no filter key for the model, no high-engagement section",
              "figures_limited_to_min_campaign_visits" not in an.payload_facts(data)
              and an.high_engagement(data) is None and ra.analyst_inventory_note(data) is None)
        prs, out, w = build(TEMPLATE_V016, "TB930_v016_off.pptx", data)
        keys = [slide_map.notes_key(s) for s in prs.slides]
        texts, _t = _slide_texts(prs, "report:analyst_inventory")
        check("off mode: the full headline (938 of 1,685), no callout or caveat line, no "
              "High-Engagement slide",
              "Of the 1,685 vehicles our audience viewed, 938 have since sold." in texts
              and not any(("campaign visits, representing" in t or t.startswith("Based on vehicles")) for t in texts)
              and "report:analyst_high_engagement" not in keys, (keys, texts))
        check("off mode: 'Used vehicles sold at a higher rate' from the totals (73.2% vs. 43.3%)",
              any("Used vehicles sold at a higher rate: 73.2% Look-to-Book vs. 43.3% for new."
                  in t for t in texts), texts)
        group_texts, group_tables = _slide_texts(prs, "report:analyst_group")
        check("off mode: Ted Britt Truck Shop (data_status no_vehicle_data) is named in the "
              "footnote, not a scoreboard row",
              any("Not shown (campaign traffic, no vehicle pages): Ted Britt Truck Shop." in t
                  for t in group_texts)
              and not any("Truck" in " ".join(row) for rows in group_tables.values() for row in rows),
              (group_texts, group_tables))
        deck = _deck_text(prs)
        check("off mode: no 'shopped'/'units sold'/'moving fast', package clean, no fit warning",
              not BANNED_WORDS.search(deck) and "moving fast" not in deck.lower()
              and not package_check.check_package(str(out)) and not w, w)
        # Looks the way it did before: the same slides carrying the same shapes as a file
        # from before the filter existed (the numbers differ -- the newer export's cleanup).
        if ANALYST_PRECHANGE.exists():
            def layout(p):
                return [(slide_map.notes_key(s), sorted(sh.name for sh in s.shapes)) for s in p.slides]
            before, _o, _w = build(TEMPLATE_V016, "TB930_v016_prechange_layout.pptx",
                                   an.parse_analyst_facts(str(ANALYST_PRECHANGE)))
            check("off mode: the same slides and shapes as a pre-change file on v0_16",
                  layout(prs) == layout(before),
                  [(a, b) for a, b in zip(layout(prs), layout(before)) if a != b][:2])
    else:
        skip(f"{ANALYST_OFF.name} not present -- drop the Analyst's off-mode export there")


def main():
    check_high_engagement()
    check_native_slides()
    check_parser()
    check_gates()
    check_slide_helpers()
    check_real_ted_britt()
    check_fallback_url_report()
    check_cross_facts_and_order()
    print()
    print(f"{len(failures)} failure(s), {len(skipped)} skipped" if failures
          else f"All checks passed ({len(skipped)} skipped)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
