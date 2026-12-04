"""The wrap-up bank review (2026-11-30): a wrap-up report never blocks on
what's next, carries a momentum slide, the client's own regions and
branches, per-campaign region delivery, a roadmap, and the deck-wide fixes
(peak over every mature week, no near-equal impression footnote, a 9pt
floor, a breakdown named for its dimension, ZIP-list geography, real week
dates, small counts never lead, no em dashes). Synthetic data throughout --
the real client's files are local only (tests/test_wrapup_real.py).

    python tests/test_wrapup_report.py

QA rules R93-R109 (R103-R109: the 2026-12-01/02 follow-ups).
"""
import copy
import dataclasses
import re
import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)
os.environ["PROPOSAL_BUILDER_TEST_MODE"] = "1"
os.environ.setdefault("PROPOSAL_BUILDER_TODAY", "2026-11-30")

import attribution_import as ai  # noqa: E402
import report_assembly as ra  # noqa: E402
import report_wrapup as rw  # noqa: E402
import zip_groups as zg  # noqa: E402
from attribution_import import AttributionRow, DateSeriesPoint  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="wrapup_"))
TEMPLATE = REPO / "REPORT_MASTER_v0_19.pptx"
SITE = "https://www.example.com"
failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}" + (f"  -- {str(detail)[:300]}" if detail else ""))


def row(label, delivered, rate):
    return AttributionRow(label, delivered, round(delivered * rate), rate)


# ---------------------------------------------------------------------------
# A two-campaign wrap-up: retail on three regions, commercial on two tiers.
# The flight runs Tue Sep 15 - Sun Nov 22; the export's weekly buckets carry
# Monday labels for Sunday-to-Saturday weeks; delivery steps down ~1/3 on
# Oct 19 and the rate peaks in week six, then eases.
# ---------------------------------------------------------------------------
FLIGHT = (date(2026, 9, 15), date(2026, 11, 22))
RATES = [0.039, 0.042, 0.043, 0.046, 0.044, 0.047, 0.041, 0.035, 0.032, 0.018, 0.012]


def daily():
    out, d = [], FLIGHT[0]
    while d <= FLIGHT[1]:
        out.append((d, 32_000 if d < date(2026, 10, 19) else 21_000))
        d += timedelta(days=1)
    return out


def weekly():
    days = dict(daily())
    weeks = []
    for i, rate in enumerate(RATES):
        sunday = date(2026, 9, 13) + timedelta(weeks=i)
        delivered = sum(v for d, v in days.items() if sunday <= d <= sunday + timedelta(days=6))
        weeks.append(DateSeriesPoint(sunday + timedelta(days=1), delivered,
                                     round(delivered * rate), rate))
    return weeks


ZIPS = {  # zip: (delivered, rate)
    "22901": (300_000, 0.080), "22902": (250_000, 0.070), "23451": (200_000, 0.060),
    "23452": (150_000, 0.030), "23454": (150_000, 0.028), "22801": (100_000, 0.020),
    "22802": (100_000, 0.012), "27401": (90_000, 0.010), "27403": (80_000, 0.009),
    "23219": (60_000, 0.050), "23220": (30_000, 0.040),
}


def attribution(exported_on=date(2026, 11, 30), confirmations=17):
    zips = [row(z, d, r) for z, (d, r) in ZIPS.items()]
    total_d = sum(z.delivered_impressions for z in zips)
    total_a = sum(z.attributed_impressions for z in zips)
    urls = {f"{SITE}/": 1700, f"{SITE}/high-interest-business.html": 3100,
            f"{SITE}/high-interest-personal.html": 1200, f"{SITE}/compare.html": 190,
            f"{SITE}/contact-us.html": 157, f"{SITE}/thank-you.html": confirmations}
    return ai.AttributionExport(
        delivered_impressions=total_d + 1, attributed_impressions=total_a,
        attributed_rate=total_a / total_d, attributed_unique_visitors=4856,
        by_audience=[AttributionRow("DEMO Business Owners", 1_000_000, 34_000, 0.034),
                     AttributionRow("FIN Banking Intenders", 510_000, 24_500, 0.048)],
        by_market=[row("NORFOLK-PORTSMTH-NEWPT NWS", 600_000, 0.054),
                   row("RICHMOND-PETERSBURG", 500_000, 0.039),
                   row("CHARLOTTESVILLE", 200_000, 0.083),
                   row("WASHINGTON, DC (HAGRSTWN)", 210_000, 0.012)],
        by_zip=zips, zip_heat={z.label: z.attributed_impressions for z in zips}, by_url=urls,
        rfpid_breakdown=[{"rfpid": "RFPID-1", "delivered_impressions": 1_000_000,
                          "attributed_impressions": 34_000, "attributed_rate": 0.034},
                         {"rfpid": "RFPID-2", "delivered_impressions": 510_000,
                          "attributed_impressions": 24_500, "attributed_rate": 0.048}],
        weekly_trend=weekly(), flight_start=FLIGHT[0], flight_end=FLIGHT[1],
        exported_on=exported_on, client_name="Example Bank")


def delivery():
    lines = [("Example - Finance - Banking Intenders - RFPID - 2", "Finance - Banking Intenders",
              geo, imp, hh) for geo, imp, hh in (("North", 250_000, 60_000), ("South", 160_000, 50_000),
                                                ("West", 100_000, 40_000))]
    lines += [("Example - DEMO Business Owners - RFPID - 1", "DEMO Business Owners", geo, imp, hh)
              for geo, imp, hh in (("High Priority Regions", 750_000, 90_000),
                                   ("Low Priority Regions", 250_000, 40_000))]
    total = sum(l[3] for l in lines)
    return ai.DeliveryExport(
        delivered_impressions=total, vcr=0.96, frequency=5.0, uniques=280_000,
        daily_delivery=daily(), zip_option_geos=True,
        by_geo=[(l[2], l[3]) for l in lines], geo_vcr={l[2]: 0.96 for l in lines},
        delivery_map={z: v[0] for z, v in ZIPS.items()},
        campaign_lines=[{"name": n, "segment": seg, "geo": geo, "impressions": imp,
                         "households": hh, "frequency": imp / hh, "vcr": 0.96}
                        for n, seg, geo, imp, hh in lines],
        booked_lines=[{"campaign": l[0], "booked": l[3] - 1000, "delivered": l[3]} for l in lines],
        flights=[{"start": FLIGHT[0], "end": FLIGHT[1], "impressions": total, "uniques": 280_000,
                  "booked": total, "frequency": 5.0}])


def ott():
    camp_b = "PR1_WUSA_Example Bank_OTT_Retargeting_Display_RFPID-1_9/15/26-11/22/26"
    camp_r = "PR2_WUSA_Example Bank_OTT_Retargeting_Display_RFPID-2_9/15/26-11/22/26"
    rows = [ai.OTTCreativeRow("Premion-Retarget-Commercial_300x250_v2.png",
                              f"{SITE}/high-interest-business.html", "300x250", 300_000, 600, 0.002,
                              campaign=camp_b),
            ai.OTTCreativeRow("Premion-Retarget-Commercial_320x50_v2-1.png",
                              f"{SITE}/high-interest-business.html", "320x50", 100_000, 200, 0.002,
                              campaign=camp_b),
            ai.OTTCreativeRow("Premion-EB-Retarget-Commercial_320x50.png",
                              f"{SITE}/high-interest-business.html", "320x50", 200_000, 200, 0.001,
                              campaign=camp_b),
            ai.OTTCreativeRow("Premion-EB-Retarget-Retail_300x250",
                              f"{SITE}/high-interest-personal.html", "300x250", 500_000, 700,
                              0.0014, campaign=camp_r)]
    days = []
    for d, _v in daily():
        ctr = 0.0008 if d < date(2026, 10, 19) else 0.0008 + 0.0004 * ((d - date(2026, 10, 19)).days // 7 + 1)
        days.append((d, 18_000, round(18_000 * ctr)))
    return ai.OTTRetargetingExport(
        impressions=1_100_000, clicks=1_700, ctr=1_700 / 1_100_000, by_creative=rows,
        campaign_lines=[{"name": camp_b, "rfpid": "RFPID-1", "impressions": 600_000,
                         "clicks": 1000, "ctr": 1000 / 600_000},
                        {"name": camp_r, "rfpid": "RFPID-2", "impressions": 500_000,
                         "clicks": 700, "ctr": 0.0014}],
        by_screen=[("Mobile", 1462), ("Desktop", 238)], daily=days)


def groups_csv():
    path = TMP / "zip_groups.csv"
    path.write_text("ZIP,Region,Branch\n"
                    "22901,Piedmont,Mineral\n22902,Piedmont,Louisa\n"
                    "23451,Coast,Beach\n23452,Coast,Harbor\n23454,Coast,Harbor\n"
                    "22801,Valley,Luray\n22802,Valley,Luray\n27401,Triad,Greensboro\n"
                    "27403,Triad,Greensboro\n"
                    # 10002 again: a shared rotation -- its first group (Piedmont) owns it
                    "22902,Coast,Beach\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
def check_week_labels():
    print("\nR98 (B7). Weeks are labelled by the days they ran")
    a, d = attribution(), delivery()
    weeks = rw.wrap_weeks(a, d)
    check("the Monday-labelled bucket of Sep 14 is the week of Sun Sep 13, starting on air Sep 15",
          weeks[0]["label"] == "Sep 15" and weeks[1]["label"] == "Sep 20",
          [w["label"] for w in weeks])
    check("the one-day bucket after the last full week folds into it (10 weeks, not 11)",
          len(weeks) == 10 and weeks[-1]["end"] == FLIGHT[1], [w["range_label"] for w in weeks])
    no_delivery = ra.delivery_weeks(a, None)
    check("with no delivery file to reconcile, a Monday label still reads as the Sunday week",
          no_delivery[1]["label"].startswith("Sep 20"), no_delivery[1]["label"])
    chart = ra.trend_chart_weeks(a, d)[0]
    check("the highlights chart labels each week by its first day, accruing ones starred",
          chart[0]["label"] == "Sep 15" and chart[-1]["label"].endswith("*"),
          [w["label"] for w in chart])


def check_peak():
    print("\nR93 (B1). A peak is read over every mature week")
    a, d = attribution(), delivery()
    t = ra.trend_facts(a, d)
    check("the peak is week six (Oct 18), not the end of the first three-week rise (Oct 4)",
          t["peak_label"].startswith("Oct 18") and t["peak_week_number"] == 6
          and t["rising_to_label"].startswith("Oct 4"), (t["peak_label"], t["rising_to_label"]))
    check("...and it isn't the last week on air", not t["peak_is_last_week_on_air"])
    meaning = ra.trend_thread(t)["meaning"]
    check("the trend takeaway never says the last week on air, and reads to the week-six peak",
          "last week on air" not in meaning and "to 4.70% over six weeks" in meaning, meaning)
    check("a drafted 'peaked in the last week on air' is caught",
          ra.peak_claim_violation("Response peaked in the last week on air (Oct 4–10).", t))
    check("a drafted peak naming the wrong week is caught",
          ra.peak_claim_violation("The week of Oct 4–10 marked the peak.", t))
    check("'rose every week' is caught when the rate dipped before the peak",
          ra.peak_claim_violation("The rate rose each week to 4.70% by week six.", t))
    check("the true sentence passes",
          ra.peak_claim_violation("Response peaked in the week of Oct 18–24.", t) is None)


def check_momentum():
    print("\nR99 (D1). Momentum: weekly rate over daily delivery, a step change as timing")
    a, d, o = attribution(), delivery(), ott()
    step = rw.step_change(d.daily_delivery)
    check("the 1/3 drop on Oct 19 is found, with both levels",
          step and step["date"] == date(2026, 10, 19) and round(step["before"]) == 32_000
          and round(step["after"]) == 21_000, step)
    flat = [(day, 30_000 + (500 if day.day % 2 else -500)) for day, _v in daily()]
    check("day-to-day wobble is no step", rw.step_change(flat) is None)
    m = rw.momentum_facts(a, d, o, "wrap")
    check("the narrative tells the rate trend by its own figures, never delivery (R110)",
          "It eased in November, to 3.20% in the last complete week." in m["narrative"]
          and not re.search(r"deliver|impressions|pacing|because|due to", m["narrative"]),
          m["narrative"])
    check("retargeting click-through per week rides the same weeks",
          all(w["ctr"] is not None for w in m["weeks"]) and m["ctr"]["direction"] == "up")
    check("a monthly report gets no momentum slide",
          not rw.momentum_applies_to("monthly") and rw.momentum_applies_to("multi_month"))


def check_zip_groups():
    print("\nR95 (C2). ZIP groups: parsed, rolled up, reconciled")
    g = zg.parse_zip_groups(str(groups_csv()))
    check("the CSV reads as regions with branch subgroups",
          g.groups == ["Piedmont", "Coast", "Valley", "Triad"] and g.subgroup_noun == "branch"
          and g.group_noun == "region", (g.groups, g.group_noun, g.subgroup_noun))
    a = attribution()
    roll = zg.group_rollup(g, a.by_zip)
    check("group totals reconcile exactly with the export's ZIP table",
          roll["delivered"] == sum(z.delivered_impressions for z in a.by_zip)
          and roll["attributed"] == sum(z.attributed_impressions for z in a.by_zip))
    by = {r["group"]: r for r in roll["rows"]}
    check("a ZIP listed under two groups counts toward the first one only",
          by["Piedmont"]["delivered"] == 550_000, by["Piedmont"]["delivered"])
    check("ZIPs in no list land on their own last row", roll["rows"][-1]["outside"]
          and roll["rows"][-1]["delivered"] == 90_000, roll["rows"][-1])
    subs = {s["subgroup"]: s for grp in zg.subgroup_rollup(g, a.by_zip) for s in grp["subgroups"]}
    check("a ZIP shared by two branches counts toward both",
          subs["Beach"]["delivered"] == 200_000 + 250_000, subs["Beach"]["delivered"])
    facts = rw.region_performance_facts(a, g)
    check("the rollup is sorted by rate and its footnote says campaigns are combined",
          [r["group"] for r in facts["rows"]][0] == "Piedmont" and "combine all campaigns"
          in facts["footnote"], (facts["rows"][0]["group"], facts["footnote"]))
    per = rw.region_performance_facts(a, g, campaign_attributions=[("Retail", a), ("Commercial", a)])
    check("one export per campaign: a rollup per campaign, and the footnote changes",
          len(per["per_campaign"]) == 2 and "one table per campaign" in per["footnote"])
    check("no ZIP-group file: no rollup", rw.region_performance_facts(a, None) is None)
    bad = TMP / "bad.csv"
    bad.write_text("Name,City\nA,B\n", encoding="utf-8")
    try:
        zg.parse_zip_groups(str(bad))
        check("a file with no ZIP column is refused with a reason", False)
    except zg.ZipGroupParseError as exc:
        check("a file with no ZIP column is refused with a reason", "ZIP" in str(exc), exc)


def check_region_delivery():
    print("\nR96 (C1). Delivery by region, one table per campaign")
    a, d = attribution(), delivery()
    tables = rw.region_delivery_tables(d, a, None)
    check("two campaigns, two tables, each with its own geo lines",
          len(tables) == 2 and {len(t["rows"]) for t in tables} == {2, 3}, [t["title"] for t in tables])
    t = next(t for t in tables if len(t["rows"]) == 3)
    check("a total row whose frequency is delivered / households",
          t["total"]["delivered"] == 510_000 and abs(t["total"]["frequency"] - 510_000 / 150_000) < 1e-9)
    tiers = next(t for t in tables if len(t["rows"]) == 2)
    check("priority lines read as tiers, hyphenated",
          tiers["row_noun"] == "Tier" and tiers["rows"][0]["geo"] == "High-priority regions",
          tiers["rows"])
    many = copy.deepcopy(d)
    many.campaign_lines += [dict(l, name=l["name"] + " B") for l in d.campaign_lines]
    check("more than two campaigns keep the geography table", not rw.region_delivery_applies(many))
    one = copy.deepcopy(d)
    for l in one.campaign_lines:
        l["geo"] = ""
    check("no geo lines: no region tables", not rw.region_delivery_applies(one))
    # One campaign on two ZIP lists, no audience row (a mattress retailer,
    # follow-ups 2026-12-01): its table is never headed by an RFPID.
    solo = copy.deepcopy(d)
    solo.campaign_lines = [dict(l, name="Example - PREM OTT/CTV - RFPID - 5", segment="")
                           for l in d.campaign_lines[:2]]
    bare = attribution()
    bare.by_audience, bare.rfpid_breakdown = [], [{"rfpid": "RFPID-5", "delivered_impressions": 410_000,
                                                   "attributed_impressions": 1, "attributed_rate": 0.0}]
    solo_tables = rw.region_delivery_tables(solo, bare, None)
    check("one campaign with no audience name: the table is headed 'Delivery by region'",
          len(solo_tables) == 1 and "RFPID" not in solo_tables[0]["title"].upper(),
          [t["title"] for t in solo_tables])
    _h, solo_text = rw.region_delivery_narrative(solo_tables, True)
    check("...and the slide says which region took how much of delivery",
          solo_text == "North took 61% of delivery.", solo_text)


def check_roadmap_and_whats_next():
    print("\nR94/R100 (A, D2, D3). What's next never blocks; a wrap-up carries a roadmap")
    import app
    a, d, o = attribution(), delivery(), ott()
    facts = ra.build_facts_payload(a, d, goals=[], ott=o, report_type="wrap")
    cands = facts["wrapup"]["roadmap"]["candidates"]
    ids = [c["id"] for c in cands]
    check("candidates: steady pacing, ZIP groups, banner refresh, conversion tagging",
          ids == ["steady_pacing", "zip_groups", "retargeting_refresh", "conversion_tagging"], ids)
    nothing = {"threads": [{"head": "A", "anchor": "signal", "finding": "x", "meaning": "y",
                            "action": None}]}
    out = app.report_whats_next(nothing, facts, typed=[])
    check("a draft with every action null still gets a roadmap (the bug A report)",
          len(out["roadmap_cards"]) == 4 and len(out["items"]) == 4 and not out["notes"], out)
    drafted = {"roadmap": [{"id": "zip_groups", "headline": "Weight ZIPs toward response",
                            "why": "12 ZIPs did 99%.", "how": "Two groups."}]}
    out = app.report_whats_next(drafted, facts)
    check("a drafted card keeps its wording, but a figure it invented reverts to the computed WHY",
          out["roadmap_cards"][0]["headline"] == "Weight ZIPs toward response"
          and out["roadmap_cards"][0]["why"] == cands[1]["why"] and out["notes"], out)
    monthly = ra.build_facts_payload(a, d, goals=[], ott=o, report_type="monthly")
    out = app.report_whats_next(nothing, monthly)
    check("a non-wrap report with nothing drafted: no items, one review note",
          out["items"] == [] and out["notes"] == [app.NO_WHATS_NEXT_NOTE], out)
    check("typed lines always win", app.report_whats_next(nothing, facts, ["Mine"])["items"] == ["Mine"])
    plain = ra.build_facts_payload(a, None, goals=[], report_type="wrap")
    ids = [c["id"] for c in plain["wrapup"]["roadmap"]["candidates"]]
    check("without delivery or retargeting files, only the moves the data supports",
          "steady_pacing" not in ids and "retargeting_refresh" not in ids, ids)


def check_banner_sets():
    print("\nR101 (E2). Retargeting banner sets")
    sets = rw.banner_sets(ott(), "Example Bank")
    labels = {s["label"]: s for s in sets}
    check("creatives group by campaign and version suffix (v2 and v2-1 are one set)",
          set(labels) == {"Commercial, original", "Commercial, v2", "Retail"}
          and labels["Commercial, v2"]["impressions"] == 400_000, list(labels))
    contrast = rw.banner_set_contrast(sets)
    check("the v2 set out-clicks the original by 2x", contrast and contrast["strong"]["label"] ==
          "Commercial, v2" and abs(contrast["multiple"] - 2) < 0.01, contrast)


def check_small_counts_and_dashes():
    print("\nR97 (B8, B9). Small counts never lead; no em dashes")
    import app
    a, d = attribution(confirmations=17), delivery()
    facts = ra.build_facts_payload(a, d, goals=[], report_type="wrap")
    draft = {"threads": [{"head": "Visitors Reached Confirmation Pages", "kind": "confirmation",
                          "protected": True, "anchor": "goal", "finding": "17 visitors confirmed.",
                          "meaning": "Visitors are completing actions — a good sign.",
                          "action": None},
                         {"head": "Offers Drew Visitors", "anchor": "signal",
                          "finding": "3,100 visitors viewed the business offer.",
                          "meaning": "The offers did the work.", "action": None}],
             "zip_narrative": "Palmyra led — by far."}
    out = app._wrapup_draft_rules(draft, facts)
    small = next(t for t in out["threads"] if t.get("kind") == "confirmation")
    check("a 17-visitor confirmation thread is no highlight of its own (R111)",
          small["finding"] is None and small["meaning"] is None and small["small_count"],
          out["threads"])
    hi, ta, _wn = ra.distribute_threads(out["threads"])
    check("...so Highlights and Takeaways carry only the other thread",
          [h for h, _x in hi] == ["Offers Drew Visitors"] and len(ta) == 1, (hi, ta))
    check("...and the review list says why",
          any("too few to stand as a highlight" in n for n in out["_review_notes"]),
          out["_review_notes"])
    check("no em dash survives in a thread or a narrative",
          "—" not in str(out), out["zip_narrative"])
    check("no_em_dashes reads a spaced dash as a comma",
          rw.no_em_dashes("A — B") == "A, B")
    big = ra.build_facts_payload(attribution(confirmations=60), d, goals=[], report_type="wrap")
    out = app._wrapup_draft_rules(draft, big)
    check("60 confirmation visitors keep the lead", out["threads"][0]["kind"] == "confirmation")
    check("...as one total under a plain label, the drafted lines kept (no page title in them)",
          out["threads"][0]["finding"] == "17 visitors confirmed.", out["threads"][0])


def check_basis_note_and_tiles():
    print("\nR98 (B2, B6, E3). Footnote threshold, geography tile, combined impressions")
    a, d = attribution(), delivery()
    check("a 1-impression difference gets no impression-basis footnote",
          ra.impression_basis_note(a, d, "delivery") is None)
    far = copy.deepcopy(d)
    far.delivered_impressions = int(a.delivered_impressions * 1.02)
    check("a 2% difference still does", ra.impression_basis_note(a, far, "delivery"))
    g = zg.parse_zip_groups(str(groups_csv()))
    check("ZIP groups name the tile in branches and regions",
          rw.geography_tile_label(g, d) == "6 branches · 4 regions", rw.geography_tile_label(g, d))
    check("without them, the delivery file's Zip Option lines, priority tiers apart",
          rw.geography_tile_label(None, d) == "3 ZIP regions · 2 priority tiers",
          rw.geography_tile_label(None, d))
    combined = ra.retargeting_combined_impressions(d.delivered_impressions, ott())
    check("the impressions tile adds retargeting, the split as its label",
          combined["total"] == d.delivered_impressions + 1_100_000
          and combined["label"].endswith("streaming TV + 1,100,000 retargeting"), combined)


def check_deck():
    print("\nThe wrap-up deck (R93-R101 together)")
    if not TEMPLATE.exists():
        print("  SKIP  REPORT_MASTER_v0_19.pptx not present")
        return
    from pptx import Presentation
    import slide_map
    a, d, o = attribution(), delivery(), ott()
    g = zg.parse_zip_groups(str(groups_csv()))
    out = TMP / "wrap.pptx"
    _, warnings = ra.build_report_deck(str(TEMPLATE), a, d, str(out), client_name="Example Bank",
                                       goals_bullets=[], whats_next_bullets=[], ott=o,
                                       report_type="wrap", zip_group_map=zg.to_dict(g))
    prs = Presentation(str(out))
    keys = [slide_map.notes_key(s) for s in prs.slides]
    check("the story order: momentum after highlights, regions after delivery, roadmap last",
          keys.index("report:momentum") == keys.index("report:highlights") + 1
          and keys.index("report:delivery_by_region") < keys.index("report:region_performance")
          < keys.index("report:branch_response") and keys[-2:] == ["report:takeaways",
                                                                   "report:roadmap"], keys)
    check("the geography breakdown and the DMA breakdown give way to the client's regions",
          "report:delivery_breakdown" not in keys and "report:attribution_breakdown" not in keys)
    texts = {k: " ".join(sh.text_frame.text for sh in s.shapes if sh.has_text_frame)
             for k, s in zip(keys, prs.slides)}
    check("the cover says wrap-up and names the branches and regions",
          "CAMPAIGN WRAP-UP" in texts["report:recap"] and "6 branches · 4 regions" in texts["report:recap"])
    check("the takeaways slide is takeaways alone; the roadmap has four numbered cards",
          "WHAT'S NEXT" not in texts["report:takeaways"] and "Key Takeaways" in texts["report:takeaways"]
          and all(f"Roadmap{w}" in {sh.name for sh in prs.slides[-1].shapes}
                  for w in ("Head1", "Head4", "Why1", "How4")), texts["report:takeaways"][:200])
    sizes = [run.font.size.pt for s in prs.slides for sh in s.shapes if sh.has_table
             for r in sh.table.rows for c in r.cells for p in c.text_frame.paragraphs
             for run in p.runs if run.font.size is not None and run.text.strip()]
    check("no table text below 9pt (B3)", sizes and min(sizes) >= 9, min(sizes) if sizes else None)
    notes = [sh.text_frame.text for s in prs.slides for sh in s.shapes if sh.name == "ImpressionBasisNote"]
    check("no 'differs' footnote for a 1-impression difference (B2)",
          not any("differs" in n for n in notes), notes)
    sentences = {k: " ".join(sh.text_frame.text for sh in s.shapes if sh.has_text_frame
                             and not sh.text_frame.text.isupper())
                 for k, s in zip(keys, prs.slides)}
    check("no em dash in any sentence (B9; an all-caps section header keeps the template's)",
          not any("—" in t for t in sentences.values()),
          [k for k, t in sentences.items() if "—" in t])
    check("no warning from the fill", not warnings, warnings)
    # D4: the series' last report counted the business offer lower.
    earlier = attribution()
    earlier.by_url = {u: max(1, v - 400) for u, v in earlier.by_url.items()}
    prior = ra.period_facts_for_report(earlier)
    prior["period_end"] = "2026-10-31"
    series = TMP / "series.pptx"
    ra.build_report_deck(str(TEMPLATE), a, d, str(series), client_name="Example Bank",
                         goals_bullets=[], whats_next_bullets=[], ott=o, report_type="wrap",
                         series_period_facts=[prior])
    sp = Presentation(str(series))
    kp = sp.slides[[slide_map.notes_key(s) for s in sp.slides].index("report:key_pages")]
    kp_text = " ".join(c.text_frame.text for sh in kp.shapes if sh.has_table
                       for r in sh.table.rows for c in r.cells)
    check("a report in a series says the offer page is up from the last report's count (D4)",
          "Up from 2,700 through October" in kp_text, kp_text[:400])
    monthly = TMP / "monthly.pptx"
    ra.build_report_deck(str(TEMPLATE), a, d, str(monthly), client_name="Example Bank",
                         goals_bullets=[], whats_next_bullets=[], ott=o, report_type="monthly")
    mk = [slide_map.notes_key(s) for s in Presentation(str(monthly)).slides]
    tk = Presentation(str(monthly)).slides[mk.index("report:takeaways")]
    check("a monthly report with no what's next builds, its panel omitted (bug A)",
          "report:roadmap" not in mk and "report:momentum" not in mk
          and not any(sh.name == "WhatsNextBullets" for sh in tk.shapes), mk)


def staged(a):
    """`a` with page stages, as the page attaches them after the classifier."""
    import page_stages as ps
    stage = {"": "entry", "/compare": "evaluate", "/contact-us": "act", "/thank-you": "act"}
    pages = {ps.page_id(r["key"]): stage.get(r["key"][1], "explore") for r in ra.page_rows(a)}
    return ra.with_page_stages(a, {"labels": dict(ps.DEFAULT_LABELS), "pages": pages})


def _slide_text(path, key=None):
    from pptx import Presentation
    import slide_map
    prs = Presentation(str(path))
    slides = [s for s in prs.slides if key is None or slide_map.notes_key(s) == key]
    return slides[0], {sh.name: sh.text_frame.text for sh in slides[0].shapes if sh.has_text_frame}


def check_one_sheet():
    print("\nR103. The one-sheet always fills three takeaways; the bottom line stops at 30 words")
    if not TEMPLATE.exists():
        print("  SKIP  REPORT_MASTER_v0_19.pptx not present")
        return
    a, d, o = staged(attribution()), delivery(), ott()
    trend_only = [{"head": "Response Built Week Over Week", "kind": "trend", "anchor": "goal",
                   "finding": "The rate rose three weeks in a row.",
                   "meaning": "The weekly rate climbed from 3.90% to 4.70% over six weeks."}]
    small = trend_only + [{"head": "Visitors Reached Confirmation Pages", "kind": "confirmation",
                           "small_count": True, "anchor": "signal",
                           "finding": "17 visitors reached a confirmation page.",
                           "meaning": "17 visitors confirmed."}]
    # R111's supporting detail says "completed contact forms": that is not ad
    # completion, and must not cost the one-sheet its completion takeaway.
    detail = trend_only + [{"head": "Offer Pages Led", "kind": "offer", "anchor": "signal",
                            "finding": "The offer pages led, plus 17 completed contact forms.",
                            "meaning": "The offer pages led, plus 17 completed contact forms."},
                           {"head": "Visitors Reached Confirmation Pages", "small_count": True,
                            "kind": "confirmation", "anchor": "signal", "finding": None,
                            "meaning": None}]
    for label, threads in (("no threads at all", []), ("only the trend thread", trend_only),
                           ("a trend and a 17-visitor confirmation thread", small),
                           ("a takeaway carrying 'plus 17 completed contact forms'", detail)):
        out = TMP / f"sheet_{len(threads)}.pptx"
        ra.build_summary_slide(str(TEMPLATE), str(out), attribution=a, delivery=d,
                               client_name="Example Bank", threads=threads,
                               accepted_optimizations=[], goals=[], ott=o, report_type="wrap")
        _slide, text = _slide_text(out)
        slots = [(text.get(f"SummaryTakeaway{n}Head", ""), text.get(f"SummaryTakeaway{n}Detail", ""))
                 for n in (1, 2, 3)]
        check(f"{label}: takeaways 01, 02 and 03 each have a heading and a line",
              all(h.strip() and dt.strip() and "{{" not in h + dt for h, dt in slots), slots)
        check(f"{label}: every takeaway line carries a figure",
              all(any(ch.isdigit() for ch in dt) for _h, dt in slots), slots)
        check(f"{label}: no takeaway is the small confirmation count or said twice",
              not any("confirmation" in h.lower() for h, _d in slots)
              and len({h for h, _d in slots}) == 3, slots)
        check(f"{label}: the bottom line is 30 words or fewer",
              0 < len(text.get("BottomLine", "").split()) <= 30, text.get("BottomLine"))
    long_line = ("Response built the longer the campaign ran: the attributed rate rose three weeks "
                 "in a row and peaked in the week of Oct 18 at a rate well above launch. The two "
                 "offer pages together dominated attributed site activity across the whole flight.")
    capped = ra.cap_words_at_sentence(long_line)
    check("a long bottom line keeps whole sentences inside the cap",
          capped.endswith("launch.") and len(capped.split()) <= 30, capped)
    one = " ".join(["word"] * 20) + ", " + " ".join(["more"] * 20) + "."
    check("one over-long sentence is cut at a clause, on a full stop",
          len(ra.cap_words_at_sentence(one).split()) <= 30
          and ra.cap_words_at_sentence(one).endswith("word."), ra.cap_words_at_sentence(one))


def check_cover():
    print("\nR104. The cover: goals, campaign-labelled audiences, a retargeting line")
    a, d, o = attribution(), delivery(), ott()
    labels = rw.campaign_labels(a, d, o, None, "Example Bank")
    check("each campaign is named by its banner set (no ZIP-group campaigns here)",
          labels == {"DEMO Business Owners": "Commercial", "FIN Banking Intenders": "Retail"}, labels)
    bullets = rw.campaign_audience_bullets(a, d, o, None, "Example Bank")
    check("two campaigns: '<campaign>: <audience>', then the retargeting line",
          bullets and bullets[0].startswith("Commercial: ") and bullets[1].startswith("Retail: ")
          and bullets[-1] == rw.RETARGETING_AUDIENCE_LINE and len(bullets) == 3, bullets)
    check("no retargeting export and no campaign names: the cover keeps its plain list",
          rw.campaign_audience_bullets(a, d, None, None, "Example Bank") is None)
    lines = rw.campaign_overview_lines(a, d, o, None, "Example Bank")
    check("the overview's setup lines: tactics and campaigns, no goal and no figure",
          lines == ["Tactics: Streaming TV and display retargeting",
                    "Campaigns: Commercial and Retail"], lines)
    check("one audience, no retargeting: the audience is named",
          rw.campaign_overview_lines(
              ai.AttributionExport(by_audience=[AttributionRow("FIN Banking Intenders", 1, 0, 0.0)]),
              None) == ["Tactics: Streaming TV", "Audience: Banking Intenders"])
    if not TEMPLATE.exists():
        print("  SKIP  REPORT_MASTER_v0_19.pptx not present")
        return
    for report_type in ("wrap", "monthly"):
        out = TMP / f"cover_{report_type}.pptx"
        _, warnings = ra.build_report_deck(
            str(TEMPLATE), a, d, str(out), client_name="Example Bank", goals_bullets=[],
            whats_next_bullets=[], ott=o, report_type=report_type,
            recap_goals_bullets=["Build brand awareness across connected TV"])
        _slide, text = _slide_text(out, "report:recap")
        cover = " | ".join(text.values())
        check(f"{report_type}, no goals typed: the box stays, titled Campaign overview",
              "CAMPAIGN OVERVIEW" in cover and "CAMPAIGN GOALS" not in cover, cover[:500])
        check(f"{report_type}: it is filled from the setup (tactics, campaigns, geography, flight)",
              all(x in text.get("GoalsBullets", "") for x in (
                  "Tactics: Streaming TV and display retargeting", "Campaigns: Commercial and Retail",
                  "Geography: ", "Flight: Sep 15 - Nov 22, 2026")), text.get("GoalsBullets"))
        check(f"{report_type}: no goal is written for the client, drafted or computed",
              "Build" not in text.get("GoalsBullets", "") and "awareness" not in cover.lower(),
              text.get("GoalsBullets"))
        check(f"{report_type}: the audiences are labelled by campaign, with a retargeting line",
              "Retail: " in cover and "Retargeting: display banners" in cover, cover[:600])
    typed = TMP / "cover_typed.pptx"
    _, warnings = ra.build_report_deck(str(TEMPLATE), a, d, str(typed), client_name="Example Bank",
                                       goals_bullets=["Grow deposits"], whats_next_bullets=[],
                                       audience_bullets=["Savers"], ott=o, report_type="wrap")
    cover = " | ".join(_slide_text(typed, "report:recap")[1].values())
    check("typed goals show as Campaign goals and win; typed audience lines are untouched",
          "CAMPAIGN GOALS" in cover and "CAMPAIGN OVERVIEW" not in cover and "Grow deposits" in cover
          and "Tactics:" not in cover and "Savers" in cover and "Retargeting:" not in cover,
          cover[:400])


def check_regions_not_dmas():
    print("\nR109. Bought by ZIP region: highlights and takeaways use the regions, never DMAs")
    import app
    a, d, o = attribution(), delivery(), ott()
    g = zg.to_dict(zg.parse_zip_groups(str(groups_csv())))
    dma = {"head": "Charlottesville Led Market Response", "anchor": "signal",
           "finding": "Charlottesville posted the highest attributed rate among all four markets "
                      "at 8.30%, followed by Norfolk-Portsmth-Newpt Nws at 5.40%.",
           "meaning": "Charlottesville and Norfolk drove the strongest rates at 8.30% and 5.40%.",
           "action": "Shift weight toward the Charlottesville market."}
    zips = {"head": "Top ZIPs", "anchor": "signal",
            "finding": "ZIP 22901 responded at 8.00%.", "meaning": "ZIP 22901 ran at 8.00%."}
    with_file = ra.build_facts_payload(a, d, goals=[], ott=o, report_type="wrap", zip_group_map=g)
    check("a ZIP-group file sets the geography basis to its regions, with response",
          with_file["geography_basis"]["regions"][:1] == ["Piedmont"]
          and with_file["geography_basis"]["response_by_region"], with_file.get("geography_basis"))
    out = app._wrapup_draft_rules({"threads": [copy.deepcopy(dma), copy.deepcopy(zips)]}, with_file)
    region = next((t for t in out["threads"] if t.get("kind") == "region"), None)
    text = " ".join(f"{h} {x}" for pairs in ra.distribute_threads(out["threads"])[:2]
                    for h, x in pairs)
    check("the DMA thread is replaced by the region thread, with the regions' own figures",
          region and "Piedmont" in region["head"] and "7.5" in region["finding"]
          and not any(t.get("head") == dma["head"] for t in out["threads"]), out["threads"])
    check("no highlight or takeaway names a DMA market; the ZIP thread stays",
          "Norfolk" not in text and "markets" not in text and "22901" in text, text)
    check("...and the review list says what was replaced",
          any("compared DMA markets" in n for n in out["_review_notes"]), out["_review_notes"])
    check("idempotent: a second pass changes nothing",
          app._wrapup_draft_rules(copy.deepcopy(out), with_file)["threads"] == out["threads"])
    no_file = ra.build_facts_payload(a, d, goals=[], ott=o, report_type="monthly")
    basis = no_file.get("geography_basis") or {}
    check("no file, but several Zip Option lines: the regions are the delivery lines, delivery only",
          "North" in basis.get("regions", []) and basis.get("response_by_region") is False, basis)
    out = app._wrapup_draft_rules({"threads": [copy.deepcopy(dma), copy.deepcopy(zips)]}, no_file)
    hi, ta, _wn = ra.distribute_threads(out["threads"])
    check("...the DMA thread loses its slot and its action, with a note naming the fix",
          [h for h, _x in hi] == ["Top ZIPs"] and [x for _h, x in ta] == [zips["meaning"]]
          and not any(t.get("action") for t in out["threads"])
          and any("Upload a ZIP-group file" in n for n in out["_review_notes"]),
          (hi, out.get("_review_notes")))
    approved = dict(no_file, optimizations={"candidates": [
        {"dimension": "market", "value": "CHARLOTTESVILLE"}]})
    out = app._wrapup_draft_rules({"threads": [copy.deepcopy(dma)]}, approved)
    check("a market the optimization engine named keeps its thread and its action",
          out["threads"][0]["finding"] == dma["finding"] and out["threads"][0]["action"],
          out["threads"])
    pages = {"head": "Store Locator Visits", "anchor": "signal",
             "finding": "312 visitors opened the store locator for the Norfolk-Portsmth-Newpt Nws "
                        "stores.", "meaning": "312 visitors looked up a store."}
    out = app._wrapup_draft_rules({"threads": [pages]}, no_file)
    check("a page thread that only mentions a city makes no geography claim, and stays",
          out["threads"][0]["finding"] == pages["finding"], out["threads"])
    lists = copy.deepcopy(d)
    for line, geo in zip(lists.campaign_lines, ["Primary Zip List", "Secondary Zip List"] * 3):
        line["geo"] = geo
    check("generic list names (Primary / Secondary Zip List) are not named regions",
          "geography_basis" not in ra.build_facts_payload(a, lists, goals=[], report_type="monthly"))
    check("...and with delivery lines only, the drafting prompt is left as it was",
          "geography_basis" not in app.attr_wrapup_prompt_rules(no_file)["rules"])
    named = {"head": "North Led Delivery", "anchor": "signal",
             "finding": "North took 250,000 impressions, the most of any region.",
             "meaning": "North took 250,000 impressions."}
    kept = app._wrapup_draft_rules({"threads": [named]}, no_file)["threads"][0]
    check("a thread about the campaign's own regions is left alone", kept["finding"], kept)
    plain = copy.deepcopy(d)
    for line in plain.campaign_lines:
        line["geo"] = ""
    plain.zip_option_geos = False
    dma_facts = ra.build_facts_payload(a, plain, goals=[], report_type="monthly")
    out = app._wrapup_draft_rules({"threads": [copy.deepcopy(dma)]}, dma_facts)
    check("a campaign bought by DMA keeps its market threads",
          "geography_basis" not in dma_facts and out["threads"][0]["finding"] == dma["finding"])
    prompt = app.attr_wrapup_prompt_rules(with_file)["rules"]
    check("the drafting prompt names the regions as the campaign's geography",
          "facts.geography_basis.regions" in prompt, prompt[:300])


def check_audience_narrative():
    print("\nR105. The audience comparison narrative: two sentences, about 45 words")
    a, d = attribution(), delivery()
    facts = ra.audience_comparison_facts(a, ott(), "Example Bank", delivery=d)
    sentences = [x for x in facts["narrative"].replace("vs.", "vs").split(". ") if x.strip()]
    check("at most two sentences and 45 words",
          len(sentences) <= 2 and len(facts["narrative"].split()) <= 45, facts["narrative"])
    check("the frequency caveat is the second sentence when frequency is 2x apart",
          facts["frequency_gap"] and "affects per-impression rates" in facts["narrative"],
          facts["narrative"])
    check("what didn't fit is on the footnote line, not lost",
          all(c in facts["narrative"] + " " + (facts["footnote"] or "")
              for c in facts["caveats"] if "broader reach" not in c), facts["footnote"])
    text, left = ra.cap_narrative(["One two three.", " ".join(["w"] * 50) + ".", "Short one."])
    check("cap_narrative never cuts a sentence: the long one is left over",
          text == "One two three. Short one." and len(left) == 1, (text, left))
    if not TEMPLATE.exists():
        print("  SKIP  REPORT_MASTER_v0_19.pptx not present")
        return
    out = TMP / "audience.pptx"
    ra.build_report_deck(str(TEMPLATE), a, d, str(out), client_name="Example Bank",
                         goals_bullets=[], whats_next_bullets=[], ott=ott(), report_type="wrap")
    slide, _text = _slide_text(out, "report:audience_comparison")
    note = next((sh for sh in slide.shapes if sh.name == "ImpressionBasisNote"), None)
    body = next(sh for sh in slide.shapes if sh.has_text_frame
                and sh.text_frame.text.strip() == facts["narrative"])
    panels = [sh for sh in slide.shapes if sh is not body and sh is not note
              and sh.top <= body.top and sh.top + sh.height >= body.top + body.height
              and sh.left <= body.left and sh.width >= body.width]
    floor = max([body.top + body.height] + [sh.top + sh.height for sh in panels
                                            if sh.height < 3 * 914400])
    check("the footnote sits clear below the narrative box",
          note is not None and note.top >= floor - 12700
          and not any(sh.name == "AudienceFootnote" for sh in slide.shapes),
          (note.top if note is not None else None, floor))


def check_offer_pages():
    print("\nR106. Campaign offer pages (the retargeting banners' landing pages)")
    a, o = staged(attribution()), ott()
    check("destination URLs name the offer pages, query strings dropped",
          ra.retargeting_offer_urls(ai.OTTRetargetingExport(by_creative=[ai.OTTCreativeRow(
              "x_300x250", f"{SITE}/high-interest-business.html?utm_source=premion", "300x250",
              10, 1, 0.1)])) == [f"{SITE}/high-interest-business.html"])
    plain = ra.stage_facts(a)
    with_offer = ra.stage_facts(ra.with_offer_pages(a, o))
    offer = with_offer.get("offer")
    check("without a retargeting export nothing changes",
          "offer" not in plain and ra.with_offer_pages(a, None) is a
          and "offer" not in ra.stage_headline(plain), ra.stage_headline(plain))
    check("with one, the two offer pages are their own group, each page named",
          offer and offer["visits"] == 4300 and [p["visits"] for p in offer["pages"]] == [3100, 1200],
          offer)
    rows = ra.stage_table_rows(with_offer)
    numbers = [int(r["visits"].replace(",", "")) for r in rows]
    check("the table's first row is 'Campaign offer pages' and the rows still add up",
          rows[0]["group"] == "Campaign offer pages" and "High Interest Business (3,100)" in
          rows[0]["why"] and sum(numbers[:-1]) == numbers[-1] == with_offer["total"], rows)
    share = f"{round(4300 / with_offer['total'] * 100)}%"
    check("the headline leads with their share of page visits",
          ra.stage_headline(with_offer).startswith(f"{share} of page visits went to the "
                                                   f"campaign's two offer pages"),
          ra.stage_headline(with_offer))
    side = ra.stage_sidebar_rows(ra.with_offer_pages(a, o))
    check("the one-sheet sidebar leads with it too, then each offer page",
          side[0] == (share, ra.OFFER_SIDEBAR_SHARE_LABEL) and side[1][0] == "3,100", side)
    facts = ra.build_facts_payload(a, delivery(), goals=[], ott=o, report_type="wrap")
    payload = (facts.get("page_stages") or {}).get("campaign_offer_pages") or {}
    check("the drafting facts carry the offer pages and their share",
          payload.get("page_visits") == 4300 and len(payload.get("pages") or []) == 2, payload)
    import app
    made = app._ensure_story_threads({"threads": []}, facts)["threads"]
    thread = next((t for t in made if t.get("kind") == "offer"), None)
    check("an offer-pages thread is always there, with figures in both lines",
          thread and "3,100" in thread["finding"] and share in thread["meaning"]
          and thread.get("takeaway_head"), thread)


def check_pacing_is_not_a_cause():
    print("\nR110. Pacing is not a cause: no delivery or pacing change beside the rate")
    import app
    a, d = attribution(), delivery()
    facts = ra.build_facts_payload(a, d, goals=[], ott=ott(), report_type="wrap")
    bank = ("The campaign built response steadily over six weeks at roughly 32,000 average daily "
            "impressions, reaching a peak attributed rate of 4.70% during Oct 18\u201324; the rate "
            "eased in November after daily delivery stepped down from about 32,000 to about "
            "21,000 impressions on Oct 19.")
    draft = {"threads": [
        {"head": "Steady Weight Drove the Peak", "takeaway_head": "Steady Weight Drove the Peak",
         "anchor": "goal", "finding": "The attributed rate rose from 3.90% to 4.70% by week six. "
                                      "After daily delivery stepped down on Oct 19, the rate eased.",
         "meaning": bank, "action": "Hold a steady weight for the full flight."},
        {"head": "Offers Drew Visitors", "anchor": "signal",
         "finding": "3,100 visitors viewed the business offer.",
         "meaning": "3,100 visitors viewed the business offer, the most of any page."}],
        "attribution_narrative": "The rate eased in November once pacing slowed. Banking "
                                 "Intenders responded at 4.80%.",
        "delivery_narrative": "Daily delivery stepped down from about 32,000 to about 21,000 "
                              "impressions on Oct 19, and the campaign delivered in full."}
    hits = app._pacing_cause_violations(draft)
    check("the bank takeaway, the 'after daily delivery stepped down' highlight, the heading "
          "and the narrative sentence are all caught",
          {f for f, _s in hits} == {"thread 1 finding", "thread 1 meaning",
                                    "thread 1 takeaway_head", "attribution_narrative"}, hits)
    check("...a delivery narrative and an action are not read",
          not any("delivery_narrative" in f or "action" in f for f, _s in hits), hits)
    check("the corrective retry is told the rule", "pacing_cause" in app._RULE_CORRECTIONS
          and "pacing_cause" in app._sentence_rule_violations(draft, facts))
    out = app._enforce_draft_rules(copy.deepcopy(draft), facts, a)
    trend = next(t for t in out["threads"] if t.get("kind") == "trend")
    shown = " ".join(str(t.get(k) or "") for t in out["threads"]
                     for k in ("head", "takeaway_head", "finding", "meaning"))
    check("no highlight or takeaway names delivery, pacing, weight or daily impressions",
          not re.search(r"deliver|pacing|\bweight\b|daily|impressions a day", shown, re.I), shown)
    check("...the heading is the rate trend's own",
          trend["head"] == "Response Built Over Six Weeks"
          and trend["takeaway_head"] == "The Rate Peaked in Week Six", trend)
    _hi, ta, _wn = ra.distribute_threads(out["threads"])
    check("...and the takeaway keeps a heading of its own (never blank)",
          ta[0][0] == "The Rate Peaked in Week Six", ta)
    check("...and the takeaway is Python's: the rise, then the easing",
          trend["meaning"] == "The weekly attributed rate climbed from 3.90% to 4.70% over six "
                              "weeks, then eased over the following three weeks.", trend["meaning"])
    check("the rate sentence beside the removed one stays",
          "rose from 3.90% to 4.70%" in str(trend["finding"]), trend["finding"])
    check("the narrative keeps its other sentence and loses the pacing one",
          out["attribution_narrative"] == "Banking Intenders responded at 4.80%.",
          out["attribution_narrative"])
    check("the delivery narrative and the action are untouched",
          out["delivery_narrative"] == draft["delivery_narrative"]
          and trend["action"] == "Hold a steady weight for the full flight.")
    check("the review list names what was removed",
          sum("pacing is not a cause" in n for n in out["_review_notes"]) >= 3
          and any("Replaced the heading \"Steady Weight Drove the Peak\"" in n
                  for n in out["_review_notes"]), out["_review_notes"])
    again = app._enforce_draft_rules(copy.deepcopy(out), facts, a)
    check("idempotent: a second pass changes nothing", again["threads"] == out["threads"])
    for ok in ("The attributed rate rose from 3.90% to 4.70% by week six.",
               "Retargeting click-through rose from 0.08% to 0.27%.",
               "Piedmont delivered 44% of impressions and 70% of the response.",
               "The campaign delivered 1,834,176 impressions in full."):
        check(f"left alone: {ok[:48]}", not app._pacing_cause_problem(ok, True))
    monthly = ra.build_facts_payload(a, d, goals=[], report_type="monthly")
    out = app._enforce_draft_rules(copy.deepcopy(draft), monthly, a)
    shown = " ".join(str(t.get(k) or "") for t in out["threads"]
                     for k in ("head", "takeaway_head", "finding", "meaning"))
    check("a mid-flight (monthly) report is held to the same rule",
          not re.search(r"deliver|pacing|\bweight\b|daily", shown, re.I), shown)
    repeats = [n for t in out["threads"] for k in ("finding", "meaning")
               for s_ in app._split_sentences(str(t.get(k) or ""))
               for n in set(re.findall(r"\d[\d,.]*%?", s_)) if len(n) > 2
               and len(re.findall(re.escape(n) + r"(?![\d,.%])", s_)) > 1]
    check("no sentence repeats the same figure", not repeats, repeats)

    # Roadmap cards (2026-12-04): the WHY is evidence about response, never
    # a delivery or pacing change; no part of a card quotes daily impressions.
    cands = facts["wrapup"]["roadmap"]["candidates"]
    steady = next(c for c in cands if c["id"] == "steady_pacing")
    check("the steady-weight card's WHY is the rate trend, with no delivery figure",
          steady["why"] == "Response built for six weeks, and visitors per impression kept rising."
          and not any("daily" in k for k in steady["facts"]), steady)
    check("...its headline and HOW still recommend a steady weight",
          "steady weight" in steady["headline"] and "launch weight" in steady["how"], steady)
    card_text = " ".join(c[k] for c in cands for k in ("headline", "why", "how"))
    check("no computed card quotes daily impressions or a delivery step",
          not re.search(r"impressions a day|daily|stepped down|delivery (?:stepped|eased|fell)",
                        card_text, re.I), card_text)
    drafted = {"roadmap": [{
        "id": "steady_pacing", "headline": "Hold a steady weight all flight",
        "why": "Response built for six weeks and eased after delivery stepped down.",
        "how": "Pace the next flight evenly from start to finish."}]}
    got = app.report_whats_next(drafted, facts)
    card = got["roadmap_cards"][0]
    check("a drafted WHY naming a delivery change reverts to the computed one, with a note",
          card["why"] == steady["why"] and card["headline"] == "Hold a steady weight all flight"
          and any("delivery or pacing change" in n for n in got["notes"]), got)
    drafted["roadmap"][0]["why"] = "Response built for six weeks."
    drafted["roadmap"][0]["how"] = "Hold about 32,000 impressions a day for the full flight."
    got = app.report_whats_next(drafted, facts)
    check("a drafted HOW quoting daily impressions reverts too",
          got["roadmap_cards"][0]["how"] == steady["how"]
          and got["roadmap_cards"][0]["why"] == "Response built for six weeks.", got)


def check_response_on_impressions():
    print("\nR15. Two percentages: one quantity stated twice is caught; a response share "
          "beside an impression share is allowed")
    import app
    a, d = attribution(), delivery()
    facts = ra.build_facts_payload(a, d, goals=[], ott=ott(), report_type="wrap")
    bank = ("A smaller group of 65 ZIP codes returned 67% of the attributed response while "
            "accounting for 20% of impressions, pointing to a clear geographic concentration "
            "of response.")
    on = ("65 ZIP codes returned 67% of the attributed response on 20% of impressions, while "
          "147 ZIP codes returned 13% of the response on 53% of impressions.")
    # Allowed: two different quantities (the concentration framing).
    allowed = (
        bank, on,
        "65 ZIPs returned 67% of the response on 20% of impressions; 147 ZIPs returned 13% on 53%.",
        "147 ZIPs returned 13% on 53% of impressions.",
        "Piedmont and Hampton Roads delivered 44% of impressions and 70% of the response.",
        "20% of impressions drove 67% of the response.",
        "65 ZIP codes returned 67% of the attributed response.",
        "The attributed rate rose from 3.90% to 4.70% by week six.",
        "Banking Intenders responded at 4.80% against 3.40% for business owners.",
        "About 50% of page visits went to the two offer pages.")
    for ok in allowed:
        check(f"allowed: {ok[:60]}", not app._double_percent_problem(ok))
    # Caught: the same quantity twice.
    same = (
        ("a page's share of visits and its share of visitors",
         "The offer page drew 12% of page visits and 9% of visitors."),
        ("a share restated in parentheses",
         "65 ZIP codes returned 67% of the attributed response (67.2%)."),
        ("a share and what it reached", "The page took 31% of visits and reached 28%."),
        ("a restated share after an allowed pair",
         "65 ZIPs returned 67% of the response on 20% of impressions (20.3%)."),
        ("a ZIP's rate and its impression share (R15, St. James)",
         "ZIP 22101 posted a 20.98% attributed rate at a 1.8% share of impressions."))
    for label, bad in same:
        check(f"caught: {label}", app._double_percent_problem(bad), bad)

    draft = {"threads": [
        {"head": "ZIP Response Concentrated in Key Areas", "anchor": "signal", "finding": None,
         "meaning": bank, "action": None},
        {"head": "Offers Drew Visitors", "anchor": "signal",
         "finding": "3,100 visitors viewed the business offer.",
         "meaning": "3,100 visitors viewed the business offer, the most of any page."}],
        "zip_narrative": on + " " + same[1][1]}
    hits = app._double_percent_violations(draft)
    check("in a draft, only the restated share is a violation",
          hits == [("zip_narrative", same[1][1])], hits)
    out = app._strip_rule_violations(copy.deepcopy(draft), facts, a)
    check("the bank's ZIP takeaway is kept as drafted, both shares in it",
          out["threads"][0]["meaning"] == bank, out["threads"][0]["meaning"])
    check("the ZIP narrative keeps both groups' shares and loses only the restated one",
          out["zip_narrative"] == on, out["zip_narrative"])
    check("...with one review note, for the removed sentence",
          sum("67.2%" in n for n in out.get("_review_notes") or []) == 1
          and not any("of impressions" in n for n in out.get("_review_notes") or []),
          out.get("_review_notes"))


def check_confirmation_wording():
    print("\nR111. Confirmation pages: one total, a plain label, never a page title")
    import app
    d = delivery()

    def bank(contact, popup, generic):
        a = attribution(confirmations=0)
        urls = {u: v for u, v in a.by_url.items() if "thank-you" not in u}
        urls.update({f"{SITE}/thank-you/contact.html": contact,
                     f"{SITE}/thank-you/contact-popup.html": popup,
                     f"{SITE}/thank-you/thank-you.html": generic})
        return staged(dataclasses.replace(a, by_url=urls))

    a = bank(11, 4, 2)
    facts = ra.build_facts_payload(a, d, goals=[], ott=ott(), report_type="wrap")
    titles = [p["label"] for p in facts["confirmation_pages"]]
    check("the facts carry the pages summed under one label",
          facts["confirmation_total"] == {"total": 17, "label": "completed contact forms"},
          (facts.get("confirmation_total"), titles))
    draft = {"threads": [
        {"head": "Visitors Reached Confirmation Pages", "anchor": "signal",
         "finding": f"Attributed visitors reached a confirmation page: {titles[0]} drew 11 "
                    f"visitors, {titles[1]} 4 and {titles[2]} 2.",
         "meaning": f"The {titles[0]} page drew the most confirmation-page visits (11 visitors)."},
        {"head": "Rates Compared", "anchor": "signal",
         "finding": f"190 visitors viewed the compare page. The {titles[0]} page drew 11.",
         "meaning": "190 visitors compared rates."}]}
    out = app._enforce_draft_rules(copy.deepcopy(draft), facts, a)
    hi, ta, _wn = ra.distribute_threads(out["threads"])
    shown = " ".join(f"{h} {x}" for h, x in hi + ta)
    check("under 25: no confirmation highlight or takeaway of its own",
          not any("Confirmation" in h or "Completing" in h for h, _x in hi + ta), (hi, ta))
    check("...and no page title anywhere in Highlights or Takeaways",
          not any(t.lower() in shown.lower() for t in titles), shown)
    offer = next(t for t in out["threads"] if t.get("kind") == "offer")
    check("...the count rides on the offer pages' takeaway as a supporting detail",
          offer["meaning"].endswith(", plus 17 completed contact forms."), offer["meaning"])
    check("...and 17 traces to the facts (the facts-only check passes it)",
          not app._attr_draft_number_violations([("takeaway", offer["meaning"])], facts))
    again = app._enforce_draft_rules(copy.deepcopy(out), facts, a)
    check("idempotent: the detail is added once",
          next(t for t in again["threads"] if t.get("kind") == "offer")["meaning"]
          == offer["meaning"] and again["threads"] == out["threads"])
    a = bank(40, 15, 5)
    facts = ra.build_facts_payload(a, d, goals=[], ott=ott(), report_type="wrap")
    out = app._enforce_draft_rules(copy.deepcopy(draft), facts, a)
    confirm = next(t for t in out["threads"] if t.get("kind") == "confirmation")
    check("25 or more: one highlight, the total under its plain label",
          confirm["finding"] == "60 completed contact forms came from attributed visitors."
          and "60 completed contact forms" in confirm["meaning"], confirm)
    shown = " ".join(str(t.get(k) or "") for t in out["threads"] for k in ("finding", "meaning"))
    check("...still no page title, in that thread or any other",
          not any(t.lower() in shown.lower() for t in titles), shown)
    check("...and the offer takeaway carries no 'plus' detail",
          "plus" not in next(t for t in out["threads"] if t.get("kind") == "offer")["meaning"])
    mixed = {"confirmation_pages": [{"label": "Thank You / Tour", "visitors": 20},
                                    {"label": "Thank You / Contact", "visitors": 30}]}
    check("two kinds of confirmation page: the plain generic label",
          ra.confirmation_summary(mixed) == {"total": 50, "label": "confirmation-page visits"})
    check("a minority kind doesn't name the total",
          ra.confirmation_summary({"confirmation_pages": [
              {"label": "Thank You", "visitors": 40}, {"label": "Tour Scheduled", "visitors": 25}]})
          == {"total": 65, "label": "confirmation-page visits"})


def check_takeaway_figures():
    print("\nR107. Every takeaway carries a figure; a rise then an easing is told rise first")
    import app
    a, d = attribution(), delivery()
    facts = ra.build_facts_payload(a, d, goals=[], ott=ott(), report_type="wrap")
    draft = {"threads": [
        {"head": "Trend", "kind": "trend", "anchor": "goal", "protected": True,
         "finding": "The rate rose three weeks in a row.",
         "meaning": "Response peaked in week six, so the later weeks show where momentum slipped."},
        {"head": "Offers Drew Visitors", "anchor": "signal",
         "finding": "3,100 visitors viewed the business offer.",
         "meaning": "The offers did the work."},
        {"head": "Good Vibes", "anchor": "signal", "finding": "People liked it.",
         "meaning": "The campaign resonated."},
        {"head": "Fine", "anchor": "signal", "finding": "x",
         "meaning": "4,856 attributed visitors reached the site."}]}
    out = app._wrapup_draft_rules(draft, facts)
    by_head = {t["head"]: t for t in out["threads"]}
    trend = by_head["Trend"]["meaning"]
    check("the trend takeaway leads with the rise: from X% to Y% over N weeks",
          trend.startswith("The weekly attributed rate climbed from 3.90% to 4.70% over six weeks"),
          trend)
    check("...then the easing, by when it came and never beside a delivery change (R110)",
          trend.endswith("then eased over the following three weeks.")
          and "deliver" not in trend, trend)
    check("'momentum slipped' is gone, with a review note",
          "momentum" not in trend.lower()
          and any("no figure behind it" in n for n in out["_review_notes"]), out["_review_notes"])
    check("a takeaway with no figure is rewritten from its finding when that has one",
          by_head["Offers Drew Visitors"]["meaning"] == "3,100 visitors viewed the business offer.")
    check("...and removed when nothing it says traces to a figure (the thread gets no slot)",
          by_head["Good Vibes"]["meaning"] is None
          and "Good Vibes" not in [h for h, _d in ra.distribute_threads(out["threads"])[1]]
          and any("cites no figure" in n for n in out["_review_notes"]), list(by_head))
    check("a takeaway that already carries a figure is left alone",
          by_head["Fine"]["meaning"] == "4,856 attributed visitors reached the site.")
    check("a date, a week number or a ZIP is not a figure",
          not app._carries_fact_figure("It peaked Oct 18-24 in week 6 near ZIP 22901.", facts)
          and app._carries_fact_figure("About 3 in 10 came back.", facts))
    check("the rules are idempotent", app._wrapup_draft_rules(copy.deepcopy(out), facts)["threads"]
          == out["threads"])
    last = dict(facts["trend"], peak_is_last_week_on_air=True)
    check("a peak in the last week on air keeps its own line",
          "last week on air" in ra.peak_meaning(last), ra.peak_meaning(last))


def check_timing_and_retargeting_narratives():
    print("\nR108. Response timing and retargeting narratives, held in code")
    recency = {"buckets": [{"bucket": "00 - 03 DAYS", "share": 0.31},
                           {"bucket": "04 - 07 DAYS", "share": 0.24},
                           {"bucket": "08 - 11 DAYS", "share": 0.23},
                           {"bucket": "12 - 15 DAYS", "share": 0.22}]}
    referral = {"sources": [{"source": "External Website Referral", "share": 0.46},
                            {"source": "Direct", "share": 0.2}]}
    flat = {"material_swing": False}
    drafted = ("About 5 in 10 visits came from external sites. Response was consistent across "
               "the week, with Thursday highest at 4.05% and Tuesday lowest at 3.90%.")
    text = ra.response_timing_narrative(drafted, recency, referral, flat, retargeting=True)
    check("4.05% vs 3.90% is no weekday story: the sentence goes",
          "Thursday" not in text and "across the week" not in text, text)
    check("45% arriving 8 to 15 days after an ad is stated (30% or more)",
          "45% of visits with timing data came 8 to 15 days after an ad." in text, text)
    check("with a retargeting export, external referrals are explained",
          text.endswith(ra.RETARGETING_REFERRAL_NOTE), text)
    kept = ra.response_timing_narrative(drafted, recency, referral, {"material_swing": True})
    check("a material weekday swing keeps its sentence; no retargeting, no banner line",
          "Thursday" in kept and ra.RETARGETING_REFERRAL_NOTE not in kept, kept)
    early = {"buckets": [{"bucket": "00 - 03 DAYS", "share": 0.75},
                         {"bucket": "08 - 15 DAYS", "share": 0.25}]}
    check("under 30% in days 8-15: no late-response sentence",
          "8 to 15" not in ra.response_timing_narrative("Fast.", early, referral, flat))
    sets = rw.banner_sets(ott(), "Example Bank")
    line = ra.banner_contrast_sentence(sets)
    check("banner sets 1.5x apart in one campaign: both click-through figures",
          line and "0.20% vs. 0.10%" in line, line)
    other = [dict(s, campaign="RFPID-9") if s["version"] else s for s in sets]
    check("sets in different campaigns are not compared", ra.banner_contrast_sentence(other) is None)
    if not TEMPLATE.exists():
        print("  SKIP  REPORT_MASTER_v0_19.pptx not present")
        return
    out = TMP / "rt.pptx"
    ra.build_report_deck(str(TEMPLATE), attribution(), delivery(), str(out),
                         client_name="Example Bank", goals_bullets=[], whats_next_bullets=[],
                         ott=ott(), report_type="wrap",
                         narratives={"ott_retargeting": "The banners delivered 1,100,000 impressions."})
    text = " ".join(_slide_text(out, "report:ott_retargeting")[1].values())
    check("a drafted retargeting narrative that left the contrast out gets it added",
          "0.20% vs. 0.10%" in text, text[-400:])


def check_branch_chart():
    print("\nThe branch chart: labels neither collide nor lose letters")
    from PIL import ImageDraw, Image
    import report_charts as rc
    drawn = []
    real = rc._rotated_text

    def spy(img, xy, text, font, fill, angle=35):
        drawn.append(text)
        return real(img, xy, text, font, fill, angle)
    rc._rotated_text = spy
    try:
        groups = [{"group": "Piedmont", "subgroups": [
            {"subgroup": "Mineral", "rate": 0.263}, {"subgroup": "Louisa", "rate": 0.250},
            {"subgroup": "Virginia Beach Oceanfront", "rate": 0.078}]},
            {"group": "Coast", "subgroups": [{"subgroup": f"Branch {i}", "rate": 0.02 + i / 1000}
                                             for i in range(24)]}]
        png, shortened = rc.render_group_bars(groups, 0.0395, 11274552, 2971800)
    finally:
        rc._rotated_text = real
    check("a long branch name is drawn whole, never cut mid-word",
          png and "Virginia Beach Oceanfront" in drawn and not any("…" in t or "..." in t
                                                                   for t in drawn), drawn[:4])
    check("the two tall bars are shortened and named for the footnote",
          shortened == ["Mineral", "Louisa"], shortened)


def main():
    check_week_labels()
    check_peak()
    check_momentum()
    check_zip_groups()
    check_region_delivery()
    check_roadmap_and_whats_next()
    check_banner_sets()
    check_small_counts_and_dashes()
    check_basis_note_and_tiles()
    check_one_sheet()
    check_cover()
    check_regions_not_dmas()
    check_audience_narrative()
    check_offer_pages()
    check_takeaway_figures()
    check_pacing_is_not_a_cause()
    check_response_on_impressions()
    check_confirmation_wording()
    check_timing_and_retargeting_narratives()
    check_branch_chart()
    check_deck()
    print(f"\n{'FAILED: ' + str(len(failures)) if failures else 'All checks passed.'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
