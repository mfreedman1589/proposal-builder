"""Report fixes from a bank wrap-up of four two-week flights (2026-12-17).
Synthetic data throughout -- the real exports are local only
(tests/test_flighted_report_real.py holds the check figures).

    python tests/test_flighted_report_fixes.py

What is held here, by the review's item number:
  5   creative names sharing a leading spot code are one spot; never a name
      by position
  6   audiences that ran one after another are never compared or ranked;
      a "nearly the same rate" heading can't sit over a 1.5x table
  7   no flight-schedule advice, no comment on the time between flights
  8   a single-day tail week joins the week before it
  9   day of week only when every weekday ran four times
  10  no causal claim from the referral cut; a bucket at zero that was over
      10% before goes to the review list and is not narrated
  11  the top ZIP table: above average, 1%+ of impressions, by attributed
      impressions
  12  no market slide when one market has 99% of impressions
  13  the one-sheet: no smartphone line, plain words, by-flight chart
  14  the ZIP count on the cover; banks have customers; no dark dates
  16  "Cost per visiting household"
  17  the ZIP map frames on ZIPs with 0.25%+ of impressions
  18  ZIP codes to leave out of the ZIP slides
  19  the ZIP plan
  20-22  Where Visitors Went: one slide, fixed sections, merged and named pages
  23  the by-flight slide
  25  "Clear / new report" moves every uploader to a fresh key
"""
import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)
os.environ["PROPOSAL_BUILDER_TEST_MODE"] = "1"
os.environ.setdefault("PROPOSAL_BUILDER_TODAY", "2026-12-17")

import attribution_import as ai  # noqa: E402
import report_assembly as ra  # noqa: E402
import report_wrapup as rw  # noqa: E402
import zip_plan as zp  # noqa: E402
from attribution_import import AttributionRow, DateSeriesPoint  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="flighted_"))
TEMPLATE = REPO / "REPORT_MASTER_v0_19.pptx"
SITE = "https://www.qa-test-bank.example"
CLIENT = "QA-TEST Bank"
failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}" + (f"  -- {str(detail)[:400]}" if detail else ""))


def row(label, delivered, attributed):
    return AttributionRow(label, delivered, attributed, attributed / delivered if delivered else 0)


# ---------------------------------------------------------------------------
# Four two-week flights, Monday to the second Sunday, 7,000 impressions a
# day. Audience ONE's lines end Sep 8; audience TWO's begin Sep 9. Three
# spots, each trafficked under its bare code and under a titled name.
# ---------------------------------------------------------------------------
FLIGHTS = [(date(2026, 8, 3), date(2026, 8, 16)), (date(2026, 8, 31), date(2026, 9, 13)),
           (date(2026, 9, 28), date(2026, 10, 11)), (date(2026, 11, 9), date(2026, 11, 22))]
FLIGHT_RATES = [0.005, 0.010, 0.012, 0.009]
PER_DAY = 7000
ONE, TWO = "DEMO Age A35-64,FIN Business Owner Small,HH Income 150K Plus", \
    "DEMO Age A35-64,HH Income 150K Plus"


def daily():
    out = []
    for start, end in FLIGHTS:
        d = start
        while d <= end:
            out.append((d, PER_DAY))
            d += timedelta(days=1)
    return out


def weekly():
    """The export's weekly buckets: Sunday-to-Saturday weeks under a Monday
    label, so each flight's last day (a Sunday) is a bucket of its own."""
    days = dict(daily())
    buckets = {}
    for (start, end), rate in zip(FLIGHTS, FLIGHT_RATES):
        d = start
        while d <= end:
            sunday = d - timedelta(days=(d.weekday() + 1) % 7)
            b = buckets.setdefault(sunday, [0, 0.0])
            b[0] += days[d]
            b[1] += days[d] * rate
            d += timedelta(days=1)
    return [DateSeriesPoint(sunday + timedelta(days=1), n, round(a), a / n)
            for sunday, (n, a) in sorted(buckets.items())]


# 30 ZIP codes around one centre, one far away, one in another state.
def zip_table():
    table = {}
    for i in range(12):                 # strong: above the campaign rate, real volume
        table[f"2120{i:01d}" if i < 10 else f"2121{i - 10}"] = (9000 + 300 * i, 0.016)
    for i in range(14):                 # weaker, staying in the plan
        table[f"2122{i:01d}" if i < 10 else f"2123{i - 10}"] = (7000 - 200 * i, 0.005)
    table["21240"] = (400, 0.0)         # too little delivery to judge
    table["21241"] = (300, 0.02)
    table["21250"] = (5000, 0.0010)     # low, on real volume: removed
    table["21251"] = (4000, 0.0015)
    table["21502"] = (20000, 0.0006)    # a long way off
    table["20137"] = (150, 0.0)         # another state
    return table


ZIPS = zip_table()
TOTAL_D = PER_DAY * 14 * 4


def attribution(urls=None, referral=None, by_day=True):
    zips = [row(z, d, round(d * r)) for z, (d, r) in ZIPS.items()]
    weeks = weekly()
    attributed = sum(w.attributed_impressions for w in weeks)
    spots = [("QATV26301", 40_000, 380), ("QATV26301 Local Decisions", 96_000, 890),
             ("QATV26302", 30_000, 300), ("QATV26302 Known Not Numbered", 80_000, 770),
             ("QATV26303", 50_000, 440), ("QATV26303 Community-Driven", 96_000, 760)]
    urls = urls if urls is not None else {
        f"{SITE}/": 345, f"{SITE}/business-banking/": 299,
        f"{SITE}/business-banking/%3Fgad_source%3D5%26gad_campaignid%3D99&gclid=AbC": 1,
        f"{SITE}/business-banking/loans/": 153, f"{SITE}/team-member/pat-example/": 61,
        f"{SITE}/personal-banking/": 54, f"{SITE}/personal-banking/checking/": 11,
        f"{SITE}/about/locations/": 30, f"{SITE}/about/locations/md-glen-burnie/": 29,
        f"{SITE}/business-banking-contact/": 27, f"{SITE}/about/careers/": 15,
        f"{SITE}/team-member/sam-example-2/": 4}
    a = ai.AttributionExport(
        delivered_impressions=TOTAL_D, attributed_impressions=attributed,
        attributed_rate=attributed / TOTAL_D, attributed_unique_visitors=800,
        attributed_unique_visitor_rate=800 / TOTAL_D,
        by_audience=[row(ONE, 147_000, 880), row(TWO, 245_000, 2660)],
        by_market=[row("BALTIMORE", TOTAL_D - 150, attributed), row("WASHINGTON, DC (HAGRSTWN)", 150, 0)],
        by_zip=zips, zip_heat={z.label: z.attributed_impressions for z in zips}, by_url=urls,
        by_referral_domain=referral if referral is not None else
        {"Direct": 230, "External Website Referral": 330, "Organic Search": 130,
         "Paid Search / Display": 140},
        by_recency={"00 - 03 DAYS": 250, "04 - 07 DAYS": 200, "08 - 15 DAYS": 350},
        by_day_of_week=([row(d, TOTAL_D // 7, round(TOTAL_D / 7 * 0.009))
                         for d in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")] if by_day else []),
        weekly_trend=weeks, flight_start=FLIGHTS[0][0], flight_end=FLIGHTS[-1][1],
        exported_on=date(2026, 12, 16), client_name=CLIENT)
    a.by_creative, a.merged_creatives = ai._merge_attribution_spots(
        [row(n, d, x) for n, d, x in spots])
    return a


def delivery(days=None):
    days = days if days is not None else daily()
    lines = [(f"QA - {CLIENT} - {ONE} - PREM OTT/CTV - RFPID - 1", FLIGHTS[0][0], FLIGHTS[0][1]),
             (f"QA - {CLIENT} - {ONE} - PREM OTT/CTV - RFPID - 1", FLIGHTS[1][0], date(2026, 9, 8)),
             (f"QA - {CLIENT} - {TWO} - PREM OTT/CTV - RFPID - 2", date(2026, 9, 9), FLIGHTS[1][1]),
             (f"QA - {CLIENT} - {TWO} - PREM OTT/CTV - RFPID - 2", FLIGHTS[2][0], FLIGHTS[2][1]),
             (f"QA - {CLIENT} - {TWO} - PREM OTT/CTV - RFPID - 2", FLIGHTS[3][0], FLIGHTS[3][1])]
    total = sum(n for _d, n in days)
    d = ai.DeliveryExport(
        delivered_impressions=total, vcr=0.986, frequency=3.6, uniques=106_000,
        daily_delivery=days, zip_option_geos=True, by_geo=[("Ziplist Tier 1 & 2", total)],
        geo_vcr={"Ziplist Tier 1 & 2": 0.986},
        delivery_map={z: v[0] for z, v in ZIPS.items()},
        top_zipcodes=[(z, v[0], round(v[0] / total * 100, 2)) for z, v in ZIPS.items()],
        top_publishers=[("QA Stream", 90_000, 23.0), ("QA Plus", 40_000, 10.2)],
        channel_vcr={"QA Stream": 0.99, "QA Plus": 0.98},
        by_daypart=[("6AM - 9AM", 100_000), ("7PM - MID", 292_000)],
        by_device_category=[("Connected TV", total - 150)], ctv_impressions=total - 150,
        booked_impressions=total - 3000,
        booked_lines=[{"campaign": c, "start": s, "end": e, "booked": 1, "delivered": 1}
                      for c, s, e in lines],
        flights=[{"start": s, "end": e, "impressions": PER_DAY * 14, "uniques": 25_000,
                  "booked": PER_DAY * 14, "frequency": 3.9} for s, e in FLIGHTS])
    d.by_creative = [("QATV26301", 40_000, 30, 300, 0.98), ("QATV26301 Local Decisions", 96_000, 30, 700, 0.99)]
    d.creative_flights = [
        {"name": "QATV26301", "start": FLIGHTS[3][0], "end": FLIGHTS[3][1], "impressions": 40_000, "vcr": 0.98},
        {"name": "QATV26301 Local Decisions", "start": FLIGHTS[0][0], "end": FLIGHTS[0][1],
         "impressions": 96_000, "vcr": 0.99}]
    ai._merge_delivery_spots(d)
    return d


# ---------------------------------------------------------------------------
def check_spots():
    print("\n5. Names that share a leading spot code are one spot")
    check("a code with words after it shares the bare code's spot",
          ai.spot_names(["QATV26301", "QATV26301 Local Decisions", "QATV26302"])
          == {"QATV26301": "QATV26301 Local Decisions",
              "QATV26301 Local Decisions": "QATV26301 Local Decisions"})
    check("a word glued to a year is a name, not a code",
          ai.spot_code("SPRING2026 Sale") is None and ai.spot_code("QATV26301 X") == "QATV26301"
          and ai.spot_names(["SPRING2026 A", "SPRING2026 B"]) == {})
    a = attribution()
    by = {r.label: r for r in a.by_creative}
    check("six export rows are three spots, impressions summed and the rate from the sums",
          len(by) == 3 and by["QATV26301 Local Decisions"].delivered_impressions == 136_000
          and abs(by["QATV26301 Local Decisions"].attributed_rate - 1270 / 136_000) < 1e-6,
          [(r.label, r.delivered_impressions, r.attributed_rate) for r in a.by_creative])
    check("the merge is recorded", a.merged_creatives["QATV26302 Known Not Numbered"]
          == ["QATV26302", "QATV26302 Known Not Numbered"], a.merged_creatives)
    d = delivery()
    check("the delivery file's creative rows and creative flights merge the same way",
          [c[0] for c in d.by_creative] == ["QATV26301 Local Decisions"]
          and d.by_creative[0][1] == 136_000
          and {c["name"] for c in d.creative_flights} == {"QATV26301 Local Decisions"}
          and abs(d.by_creative[0][4] - (40_000 * 0.98 + 96_000 * 0.99) / 136_000) < 1e-5,
          (d.by_creative, d.creative_flights))
    names = ra.default_creative_names([("QATV26301", 9), ("QATV26302", 5),
                                       ("QATV26303 Community-Driven", 3)])
    check("a code-only spot is named from its code, never by position",
          names == {"QATV26301": "spot 26301", "QATV26302": "spot 26302",
                    "QATV26303 Community-Driven": "the Community-Driven"}, names)


def check_sequential_audiences():
    print("\n6. Audiences that ran one after another are not compared")
    a, d = attribution(), delivery()
    seq = ra.audience_sequence(a, d)
    check("the delivery lines show one audience ending as the other began",
          seq is not None and [u["raw"] for u in seq] == [ONE, TWO]
          and seq[0]["end"] == date(2026, 9, 8) and seq[1]["start"] == date(2026, 9, 9), seq)
    stamped = ra.with_targeting(a, None, d)
    check("no side-by-side comparison, and the breakdown table is never by audience",
          not ra.audience_comparison_applies(stamped)
          and ra.audience_comparison_facts(stamped, delivery=d) is None
          and ra.pick_breakdown_dimension(stamped, delivery=d)[0] != "Audience",
          ra.pick_breakdown_dimension(stamped, delivery=d)[0])
    bullets = " ".join(f"{h} {t}" for h, t in ra.default_highlight_bullets(stamped, d))
    check("no highlight names a top audience", "audience" not in bullets.lower(), bullets)
    facts = ra.build_facts_payload(a, d, goals=[], notes="", client_name=CLIENT, report_type="wrap")
    check("the facts name no top audience and say the audiences ran one after another",
          facts["audience"]["top"] is None and facts["audience"]["ran_one_after_another"]
          and facts["audiences_compared"] is None
          and all(r.get("ran") for r in facts["audience"]["rows"]), facts["audience"])
    overlap = delivery()
    overlap.booked_lines[2]["start"] = date(2026, 9, 1)      # the second audience starts early
    check("audiences that overlap are still compared",
          ra.audience_sequence(a, overlap) is None
          and ra.audience_comparison_applies(ra.with_targeting(a, None, overlap)))
    units = [{"label": "A", "rate": 0.0108}, {"label": "B", "rate": 0.0072}]
    check("1.08% and 0.72% are not \"nearly the same rate\" (the heading must agree with its table)",
          ra.even_audience_pairs(units) == []
          and len(ra.even_audience_pairs([{"label": "A", "rate": 0.0108},
                                          {"label": "B", "rate": 0.0100}])) == 1)
    check("the market note claims nothing the export doesn't show",
          "different markets" not in ra.MARKET_MIX_UNKNOWN_NOTE)


def check_flights():
    print("\n8, 23. Weeks, and the by-flight slide's facts")
    a, d = attribution(), delivery()
    weeks = [w for w in ra.delivery_weeks(a, d) if not w["dark"]]
    check("each flight's last day joins the week before it: two weeks a flight, eight in all",
          len(weeks) == 8 and all((w["end"] - w["start"]).days >= 5 for w in weeks)
          and weeks[1]["end"] == date(2026, 8, 16) and weeks[1]["delivered"] == PER_DAY * 8,
          [(w["label"], w["delivered"]) for w in weeks])
    dark = [w for w in ra.delivery_weeks(a, d) if w["dark"]]
    check("the off-air weeks between flights are still marked for the chart", len(dark) >= 3,
          [w["label"] for w in dark])
    b = rw.by_flight_facts(a, d)
    check("four flights, each with its own dates, impressions and rate",
          b is not None and [f["impressions"] for f in b["flights"]] == [PER_DAY * 14] * 4
          and [round(f["rate"], 4) for f in b["flights"]] == [0.005, 0.010, 0.012, 0.009],
          b and [(f["dates"], f["rate"]) for f in b["flights"]])
    check("the audience column says which audience each flight ran to, and when both did",
          b["show_audience"] and b["flights"][1]["audience"] == "Both audiences"
          and b["flights"][0]["audience"] != b["flights"][2]["audience"]
          and b["flights"][2]["audience"] == b["flights"][3]["audience"],
          [f["audience"] for f in b["flights"]])
    check("the campaign row is the flights added up",
          b["total"]["impressions"] == TOTAL_D
          and abs(b["total"]["rate"] - a.attributed_impressions / TOTAL_D) < 1e-4, b["total"])
    check("the title counts the flights and the narrative states each rate",
          b["title"] == "Momentum Across Four Flights"
          and all(x in b["narrative"] for x in ("0.50%", "1.00%", "1.20%", "0.90%")),
          (b["title"], b["narrative"]))
    trend = ra.trend_facts(a, d)
    sentence = ra.trend_sentence(trend)
    check("the trend line reads by flight, never weeks in a row across the breaks",
          sentence == ("The attributed rate was 0.50% in the first flight, then 1.00%, 1.20% and "
                       "0.90% in the flights that followed.")
          and "week" not in (ra.peak_meaning(trend) or "").lower()
          and ra.trend_thread(trend)["head"] == "Response Stepped Up After the First Flight",
          (sentence, ra.peak_meaning(trend)))
    two = delivery()
    two.flights = two.flights[:2]
    two.daily_delivery = [(day, n) for day, n in daily() if day <= FLIGHTS[1][1]]
    early = attribution()
    early.weekly_trend = [w for w in weekly() if w.day <= FLIGHTS[1][1]]
    check("two flights keep the weekly reading (the by-flight line starts at three)",
          ra.flight_trend(ra.trend_facts(early, two)) is None)
    one = delivery()
    one.flights = one.flights[:1]
    check("a campaign that ran straight through has no by-flight slide",
          rw.by_flight_facts(a, one) is None)
    ctx = ra.wrapup_context(ra.with_targeting(a, None, d), d, None, "wrap", None, CLIENT)
    check("a flighted wrap-up shows flights, not the weekly momentum slide, and offers no "
          "steady-pacing card",
          ctx["by_flight"] and ctx["momentum"] is None
          and "steady_pacing" not in [c["id"] for c in ctx["roadmap_candidates"]],
          [c["id"] for c in ctx["roadmap_candidates"]])


def check_weekdays():
    print("\n9. Day of week only when every weekday ran four times")
    a = attribution()
    check("eight on-air weeks: day of week stays",
          ra.weekday_view(a, delivery()).by_day_of_week)
    two_weeks = [(d, n) for d, n in daily() if d >= FLIGHTS[3][0]]
    short = ra.weekday_view(a, delivery(two_weeks))
    check("a two-week flight (two of each weekday): day of week is skipped everywhere",
          short.by_day_of_week == [] and ra.day_of_week_facts(short) is None
          and ra.weekday_runs(a, delivery(two_weeks)) == {i: 2 for i in range(7)})
    three = [(d, n) for d, n in daily() if d >= FLIGHTS[2][0]]
    check("four of each weekday is enough", ra.weekday_view(a, delivery(three)).by_day_of_week)
    check("with_targeting applies it", ra.with_targeting(a, None, delivery(two_weeks)).by_day_of_week == [])


def check_referral():
    print("\n10. The referral cut")
    full = attribution()
    hole = attribution(referral={"Direct": 0, "External Website Referral": 110,
                                 "Organic Search": 42, "Paid Search / Display": 83})
    prior = ra.report_headline_facts(full, delivery())
    check("a logged report keeps its referral shares",
          abs(prior["referral_shares"]["Direct"] - 230 / 830) < 1e-3, prior.get("referral_shares"))
    flagged = ra.with_referral_check(hole, [prior])
    check("Direct at zero after 28% in the last report is withheld",
          [f["source"] for f in flagged.referral_withheld] == ["Direct"]
          and flagged.referral_withheld[0]["basis"] == "the last report", flagged.referral_withheld)
    check("...so the mix is not narrated", ra.referral_facts(flagged)["reliable"] is False
          and ra.search_line(ra.referral_facts(flagged)) is None)
    message = ra.referral_withheld_message(flagged)
    check("...and the rep is told in the review list",
          message and "Direct (0 visits here, 28% in the last report)" in message
          and any(e.get("message") == message for e in ra.data_reconciliation_facts(flagged)),
          message)
    check("nothing to compare against: nothing withheld",
          ra.with_referral_check(hole, []) is hole and ra.with_referral_check(full, [prior]) is full)
    check("a bucket that was small before is not flagged",
          ra.referral_zero_buckets(hole, {"Direct": 0.08}) == [])
    searchy = attribution(referral={"Direct": 100, "External Website Referral": 100,
                                    "Organic Search": 300, "Paid Search / Display": 300})
    line = ra.search_line(ra.referral_facts(searchy))
    check("the search sentence states a share and no cause",
          line and "prompted" not in line and line.endswith("came from search or display."), line)


def check_zip_table():
    print("\n11, 17. The top ZIP table and the map's frame")
    a = attribution()
    rows, _dropped, qualified = ra.zip_slide_rows(a)
    by = {r.label: r for r in a.by_zip}
    members = [by[r["zip"]] for r in rows]
    check("every row is above the campaign rate with at least 1% of impressions",
          qualified and all(m.attributed_rate > a.attributed_rate
                            and m.delivered_impressions / a.delivered_impressions >= 0.01
                            for m in members), [r["zip"] for r in rows])
    check("ranked by attributed impressions, most first",
          [m.attributed_impressions for m in members]
          == sorted((m.attributed_impressions for m in members), reverse=True))
    check("the subtitle describes that list", "most attributed impressions first" in ra.ZIP_SUBTITLE_QUALIFIED)
    check("the one-sheet's top ZIP is the table's first row, by its share of the response",
          rows[0]["zip"] in ra.summary_geo_line(a) and "of attributed impressions" in ra.summary_geo_line(a),
          ra.summary_geo_line(a))
    trimmed, _d = zp.leave_out(a, None, ["21502", "20137"])
    rows2, _dr, _q = ra.zip_slide_rows(trimmed)
    remain = sum(z.delivered_impressions for z in trimmed.by_zip)
    first = by[rows2[0]["zip"]]
    check("with ZIP codes left out, shares are worked out across the ZIP codes that remain",
          rows2[0]["share"] == ra._pct(first.delivered_impressions / remain, 1), rows2[0])
    shaded, outlined = ra.zip_map_layers(a)
    total = sum(z.delivered_impressions for z in a.by_zip)
    check("the map shades (and frames on) ZIPs with 0.25%+ of impressions and outlines the rest",
          all(by[z].delivered_impressions / total >= 0.0025 for z in shaded)
          and set(outlined) == {"21240", "21241", "20137"}, outlined)


def check_single_market():
    print("\n12. One market with 99% of impressions is the campaign")
    a = attribution()
    check("the market list is that one market: no market slide, no \"led all markets\"",
          [r.label for r in ra.campaign_market_rows(a)] == ["BALTIMORE"]
          and "led all markets" not in " ".join(h for h, _t in ra.default_highlight_bullets(a, delivery())))
    two = attribution()
    two.by_market = [row("BALTIMORE", 300_000, 2700), row("WASHINGTON, DC (HAGRSTWN)", 92_000, 800)]
    check("two real markets are still two", len(ra.campaign_market_rows(two)) == 2)


def check_cover_words():
    print("\n14, 16. The cover, customers and the cost label")
    d = delivery()
    check("one ZIP list reads as its ZIP count, not \"1 ZIP region\"",
          rw.geography_tile_label(None, d) == f"{len(ZIPS)} ZIP codes", rw.geography_tile_label(None, d))
    _a, trimmed = zp.leave_out(None, d, ["21502", "20137"])
    check("...without the ZIP codes left out", rw.geography_tile_label(None, trimmed) == f"{len(ZIPS) - 2} ZIP codes")
    check("a bank has customers", ra.customers_not_members("Drive new member acquisition", CLIENT)
          == "Drive new customer acquisition"
          and ra.customers_not_members("New Members and memberships", CLIENT) == "New Customers and accounts")
    check("a credit union keeps its members; any other client is left alone",
          ra.customers_not_members("new members", "QA-TEST Federal Credit Union") == "new members"
          and ra.customers_not_members("new members", "QA-TEST Fitness") == "new members")
    check("the cost label", ra.CPV_TILE_LABEL == "Cost per visiting household")
    check("the schedule alone never earns a continuity line",
          ra.continuity_action({"qualifies": True, "dark_gaps": ["Aug 17-30"], "reasons": ["rising_weeks"]})
          is None)


def check_continuity_on_evidence():
    print("\n7. Flight continuity: only on evidence")
    import app
    d = delivery()

    def shaped(factors):
        """The campaign with each later flight's first week at `factor` x the
        rate of the flight before it (1.0: it opens where the last closed)."""
        out = attribution()
        weeks = list(out.weekly_trend)
        for n, factor in zip((1, 2, 3), factors):
            i = next(k for k, w in enumerate(weeks) if w.day >= FLIGHTS[n][0])
            w = weeks[i]
            rate = FLIGHT_RATES[n - 1] * factor
            weeks[i] = DateSeriesPoint(w.day, w.delivered_impressions,
                                       round(w.delivered_impressions * rate), rate)
        out.weekly_trend = weeks
        return out
    calm = ra.trend_facts(shaped((1.0, 1.0, 1.0)), d)
    check("every flight opened where the last one closed: nothing about the breaks",
          calm["restarts"] == [] and not calm["restart_evidence"] and calm["dark_gaps"] == []
          and ra.continuity_action(calm) is None, calm["restarts"])
    once = ra.trend_facts(shaped((0.6, 1.0, 1.0)), d)
    check("one flight restarting low is not enough",
          [r["flight"] for r in once["restarts"]] == [2] and not once["restart_evidence"]
          and ra.continuity_action(once) is None and once["dark_gaps"] == [], once["restarts"])
    twice = ra.trend_facts(shaped((0.6, 0.75, 1.0)), d)
    line = ra.continuity_action(twice)
    check("two flights whose first week ran at 0.75x or less of the last full week before: the "
          "line may appear",
          twice["restart_evidence"] and [r["flight"] for r in twice["restarts"]] == [2, 3]
          and line and "in two flights the first week back ran at three-quarters or less" in line
          and twice["dark_gaps"], (twice["restarts"], line))
    check("0.8x is not a restart", ra.trend_facts(shaped((0.8, 0.8, 0.8)), d)["restarts"] == [])
    draft = {"threads": [{"head": "t", "finding": "f", "meaning": "m",
                          "action": "Run the next flights back to back, without a break."}]}
    check("a drafted continuity line is removed without the evidence and allowed with it",
          app._flight_schedule_violations(draft, {"trend": calm})
          and app._flight_schedule_violations(draft, {"trend": twice}) == [])


def check_zip_plan():
    print("\n18, 19. ZIP codes to leave out, and the ZIP plan")
    a, d = attribution(), delivery()
    flags = zp.suggest_for(a, d)
    check("pre-flagged: the far-away ZIP and the ZIP in another state, each with its reason",
          {f["zip"]: f["reason"] for f in flags} == {"21502": zp.FAR_AWAY, "20137": zp.OUTSIDE_STATE},
          flags)
    points, states, distance = zp.lookups()
    region = {z: 5000 for z in ("21201", "21202", "21205", "21740", "21742", "21502", "21501")}
    check("a campaign bought across a region has no \"rest\" to be far from: nothing is flagged "
          "for distance",
          not [f for f in zp.suggested_left_out(region, points, states, distance)
               if f["reason"] == zp.FAR_AWAY])
    a2, d2 = zp.leave_out(a, d, [f["zip"] for f in flags])
    check("a left-out ZIP is gone from every ZIP table; the headline totals do not change",
          len(a2.by_zip) == len(ZIPS) - 2 and "21502" not in d2.delivery_map
          and "21502" not in a2.zip_heat and all(t[0] != "21502" for t in d2.top_zipcodes)
          and a2.delivered_impressions == a.delivered_impressions
          and a2.attributed_impressions == a.attributed_impressions
          and d2.delivered_impressions == d.delivered_impressions and len(a.by_zip) == len(ZIPS))
    check("nothing chosen: the objects come back as they were", zp.leave_out(a, d, []) == (a, d))
    check("the plan applies from the third flight or month, not before",
          zp.applies(d2, a2) and not zp.applies(SimpleNamespace(flights=d.flights[:2]), None))
    plan = ra.zip_plan_facts(a2, d2)
    tiers = {t: {z["zip"] for z in plan[t]["zips"]} for t in ("a", "b", "remove")}
    check("Group A: at or above the campaign rate on 1,500+ impressions (12 ZIP codes)",
          len(tiers["a"]) == 12 and all(z.startswith(("2120", "2121")) for z in tiers["a"]), tiers["a"])
    check("Remove: a quarter of the rate or below on real volume",
          tiers["remove"] == {"21250", "21251"}, tiers["remove"])
    check("Group B: the rest, including ZIPs with too little delivery to judge",
          {"21240", "21241"} <= tiers["b"] and len(tiers["b"]) == len(ZIPS) - 2 - 12 - 2)
    check("the three groups hold every ZIP once and their shares add to 100%",
          sum(plan[t]["count"] for t in ("a", "b", "remove")) == plan["zip_count"]
          and abs(sum(plan[t]["delivery_share"] for t in ("a", "b", "remove")) - 1) < 1e-9)
    check("60/40, and the period it was set from", plan["weights"] == (0.6, 0.4)
          and plan["period_label"] == "four flights", plan["period_label"])
    rows = [(z.label, z.delivered_impressions, z.attributed_impressions) for z in a2.by_zip]
    check("removals are capped at 10% of the ZIP codes; the rest stay in Group B",
          zp.plan(rows[:19] + [(f"2130{i}", 5000, 0) for i in range(6)], a2.attributed_rate)["remove"]["count"] == 2)
    check("no group under five ZIP codes: no plan",
          zp.plan(rows[:4] + rows[12:22], a2.attributed_rate) is None)
    other = [[(z, 5000, 80) if z == "21250" else (z, 5000, 2) for z in ("21250", "21251")]]
    kept = zp.plan(rows, a2.attributed_rate, other_periods=other)
    check("a ZIP that responded in another period is not removed",
          {z["zip"] for z in kept["remove"]["zips"]} == {"21251"})
    check("the rep is told when Group A already has 55% of delivery",
          (zp.changes_little_note(plan) is not None) == (plan["a"]["delivery_share"] >= 0.55))
    card = next(c for c in rw.roadmap_candidates(zip_plan=plan) if c["id"] == "zip_groups")
    check("the roadmap card is the plan: 60/40 and the ZIP codes to remove",
          "60% of delivery" in card["how"] and "21250" in card["how"] and "21251" in card["how"], card["how"])


def check_pages():
    print("\n20-22. Where Visitors Went")
    a = attribution()
    rows = {r["label"]: r["visitors"] for r in ra.page_rows(a)}
    check("a query string written into the path is stripped and the page merged",
          rows.get("Business Banking") == 300 and not any("gad" in k.lower() for k in rows), rows)
    check("location pages are \"<Town> branch\", team pages \"Team page: <Name>\"",
          rows.get("Glen Burnie branch") == 29 and rows.get("Team page: Pat Example") == 61
          and rows.get("Team page: Sam Example") == 4, rows)
    check("not a town, not a person: the path names it",
          ra.special_page_label("/about/locations/corporate-offices") is None
          and ra.special_page_label("/about/team") is None
          and ra.special_page_label("/locations/springfield-va") == "Springfield location")
    f = ra.where_visitors_went_facts(a)
    labels = [s["label"] for s in f["sections"]]
    check("a bank's business and personal banking are separate sections, named in code",
          "Business banking" in labels and "Personal banking" in labels
          and set(labels) <= {lbl for _k, lbl in ra.BANK_SECTIONS} | {ra.OTHER_SECTION}, labels)
    check("every page is in one section: the shares add to 100%",
          abs(sum(s["share"] for s in f["sections"]) - 1) < 1e-9
          and sum(s["page_views"] for s in f["sections"]) == f["total"] == sum(rows.values()))
    top = f["top_pages"]
    check("top pages: households, and that as a share of all visiting households",
          top[0] == {"label": "Homepage", "households": 345, "share": 345 / 800}
          and top[1]["label"] == "Business Banking" and top[1]["households"] == 300, top[:2])
    text = " ".join([f["headline"], f["narrative"], f["footnote"]])
    check("the slide says page views and households, never page visits",
          "page visits" not in text.lower() and "page views" in text and "households" in text, text)
    again = ra.where_visitors_went_facts(attribution())
    check("the same export names the same sections every time",
          [s["label"] for s in again["sections"]] == labels)
    check("the one-sheet sidebar reads the same sections",
          ra.section_sidebar_rows(a)[0] == (ra._pct(f["lead"]["share"], 0), f"{f['lead']['label']} pages"),
          ra.section_sidebar_rows(a))


def check_sentence_rules():
    print("\n6, 7, 10, 14, 16, 20. Drafted sentences")
    import app
    facts = {"audience": {"ran_one_after_another": True,
                          "rows": [{"label": "Adults 35-64, HH income $150K+"},
                                   {"label": "Adults 35-64, Business Owner Small, HH income $150K+"}]},
             "cost_per_visit": {"ctv_per_visit": 15.15}}
    draft = {"threads": [
        {"head": "a", "finding": "The three dark gaps interrupted momentum each time it built.",
         "meaning": "Keeping future flights continuous would let the rate compound.",
         "action": "Run longer flights next year."},
        {"head": "b", "finding": "The Adults 35-64, HH income $150K+ segment was the top audience at 1.08%.",
         "meaning": "The rate was 0.54% in the first flight.", "action": ""},
        {"head": "c", "finding": "TV prompted search: half of visits came from search.",
         "meaning": "28% of visits arrived direct.", "action": ""}],
        "attribution_narrative": "Cost per site visitor was $15.15. 134 page visits went to contact pages."}
    v = app._sentence_rule_violations(draft, facts)
    check("flight-schedule advice and gap comments are caught (three sentences)",
          len(v["flight_schedule"]) == 3, v["flight_schedule"])
    check("ranking sequential audiences is caught; a flight's own rate is not",
          [s for _f, s in v["sequential_audience"]]
          == ["The Adults 35-64, HH income $150K+ segment was the top audience at 1.08%."],
          v["sequential_audience"])
    check("a causal referral claim is caught; a plain share is not",
          [s for _f, s in v["referral_cause"]] == ["TV prompted search: half of visits came from search."],
          v["referral_cause"])
    idea = {"threads": [{"head": "i", "finding": "f", "meaning": "m",
                         "action": "Add OTT Retargeting to drive more direct return visits."}]}
    check("a recommendation's aim (\"to drive more direct return visits\") is not a causal claim",
          app._referral_cause_violations(idea) == [])
    weekly_line = {"threads": [{"head": "Response Built Week Over Week", "kind": "trend",
                                "finding": "The attributed rate rose four weeks in a row, to 1.30%.",
                                "meaning": "The weekly attributed rate climbed from 0.50% to 1.30% "
                                           "over five weeks.",
                                "takeaway_head": "Response Built Over Five Weeks", "action": None}]}
    a, d = attribution(), delivery()
    wrap_facts = ra.build_facts_payload(a, d, goals=[], notes="", client_name=CLIENT,
                                        report_type="wrap")
    fixed_trend = next(t for t in app._enforce_draft_rules(weekly_line, wrap_facts, a)["threads"]
                       if t.get("kind") == "trend")
    check("a drafted trend line counting weeks across the flights is rewritten by flight",
          "week" not in " ".join(str(fixed_trend.get(k) or "") for k in
                                 ("head", "finding", "meaning", "takeaway_head")).lower()
          and "0.50% in the first flight" in fixed_trend["finding"], fixed_trend)
    fixed = app._say_page_views(app._name_cost_per_household(
        {"attribution_narrative": draft["attribution_narrative"]}))
    check("cost per visiting household, and page views",
          fixed["attribution_narrative"]
          == "Cost per visiting household was $15.15. 134 page views went to contact pages.",
          fixed["attribution_narrative"])
    bank = SimpleNamespace(client_name=CLIENT)
    out = app._bank_customer_words({"threads": [{"finding": "New members visited.", "meaning": "",
                                                 "action": ""}],
                                    "recap_goals": ["Drive new memberships"]}, {}, bank)
    check("a bank's drafted lines and goals say customers",
          out["threads"][0]["finding"] == "New customers visited."
          and out["recap_goals"] == ["Drive new accounts"], out)


def check_upload_reset():
    print("\n25. \"Clear / new report\" moves every uploader to a fresh key")
    import app
    real = app.st
    stub = SimpleNamespace(session_state={})
    app.st = stub
    try:
        before = app.report_uploader_key("attr_attribution_upload")
        # A rep uploads: the widget holds the file, and the page parses it.
        stub.session_state.update({before: "the uploaded file", "attr_parsed_attribution": {"x": 1},
                                   "attr_attribution_path": "a.xlsx", "attr_parsed_delivery": {"y": 2},
                                   "attr_delivery_path": "d.xlsx", "plan_options": ["kept"]})
        app.clear_attribution_report_state()
        after = app.report_uploader_key("attr_attribution_upload")
        check("the uploader's key changes, so the browser's old file has nowhere to land",
              after != before and after not in stub.session_state, (before, after))
        check("the parsed exports and their paths are cleared",
              not any(k.startswith("attr_") for k in stub.session_state), list(stub.session_state))
        check("nothing outside the page is touched, and the counter survives the sweep",
              stub.session_state.get("plan_options") == ["kept"]
              and stub.session_state.get(app.REPORT_UPLOAD_GENERATION_KEY) == 1)
        app.clear_attribution_report_state()
        check("every reset moves the keys again",
              app.report_uploader_key("attr_delivery_upload") == "attr_delivery_upload_2")
    finally:
        app.st = real
    source = (REPO / "app.py").read_text(encoding="utf-8")
    import re
    uploaders = re.findall(r"st\.file_uploader\(\s*\"[^\"]+\"[^)]*?key=([^,\n]+)", source, re.S)
    attr = [k for k in uploaders if "attr_" in k]
    check("every uploader on the Attribution reports page takes its key from the counter",
          len(attr) >= 9 and all(k.strip().startswith("report_uploader_key(") for k in attr), attr)


def check_deck():
    print("\nThe deck, built")
    if not TEMPLATE.exists():
        print("  SKIP  the report template isn't present")
        return
    from pptx import Presentation
    import slide_map
    a, d = attribution(), delivery()
    a, d = zp.leave_out(a, d, ["21502", "20137"])
    out = TMP / "report.pptx"
    _prs, warnings = ra.build_report_deck(
        str(TEMPLATE), a, d, str(out), client_name=CLIENT, goals_bullets=[],
        whats_next_bullets=[], vertical="banking", report_type="wrap")
    prs = Presentation(str(out))
    slides = {}
    for s in prs.slides:
        text = []
        for sh in s.shapes:
            if sh.has_text_frame:
                text.append(sh.text_frame.text)
            if getattr(sh, "has_table", False) and sh.has_table:
                text += [" | ".join(c.text for c in r.cells) for r in sh.table.rows]
        slides[slide_map.notes_key(s)] = "\n".join(text)
    everything = "\n".join(slides.values())
    breakdown = slides.get("report:attribution_breakdown", "")
    check("no audience comparison, no breakdown by audience or market, no second table of the "
          "flights",
          not ({"report:audience_comparison", "report:delivery_breakdown"} & set(slides))
          and "BY AUDIENCE" not in breakdown.upper() and "BY MARKET" not in breakdown.upper(),
          (sorted(slides), breakdown[:300]))
    flight = slides.get("report:momentum", "")
    check("the by-flight slide: four flights, the audience column and the campaign row",
          "Momentum Across Four Flights" in flight and "Flight | Audience | Impressions | Attributed rate" in flight
          and "Both audiences" in flight and "Full campaign" in flight
          and "BY WEEK" not in flight.upper(), flight[:500])
    cover = slides.get("report:recap", "")
    check("the cover: the ZIP count, and no dark dates",
          f"{len(ZIPS) - 2} ZIP codes" in cover and "Dark" not in cover and "ZIP region" not in cover,
          cover[:400])
    check("nothing in the deck comments on the time between flights",
          "dark" not in everything.lower() and "impressions a day" not in everything.lower())
    plan = slides.get("report:zip_plan", "")
    check("the ZIP plan slide: three groups and the 60/40 split",
          "ZIP Code Plan for the Next Campaign" in plan and "Group A | 12 |" in plan
          and "60% of delivery" in plan and "40% of delivery" in plan and "Remove | 2 |" in plan
          and "21250" in plan, plan[:600])
    zips = slides.get("report:zip_analysis", "")
    check("the ZIP slide carries the plan's own group line, not a second set of groups",
          "12 ZIP codes produced" in zips and "1.2x" not in zips and "21502" not in zips, zips[-400:])
    pages = slides.get("report:key_pages", "")
    check("Where Visitors Went is one slide: sections, and top pages with households",
          ra.SECTIONS_HEADER in pages and "Page | Households | % of visitors" in pages
          and "Homepage | 345 | 43%" in pages and "report:top_pages" not in slides
          and "page visits" not in pages.lower(), pages[:500])
    recap = slides.get("report:delivery_recap", "")
    check("the delivery tiles: the connected-TV share, whatever it rounds to",
          ra.CTV_SHARE_RUNNING_LABEL in recap and ra.DELIVERED_VS_BOOKED_LABEL not in recap, recap[:300])
    check("the rep is told the split changes little, when it does",
          any("ZIP plan" in str(w) for w in warnings)
          == bool(zp.changes_little_note(ra.zip_plan_facts(a, d))))
    summary = TMP / "summary.pptx"
    ra.build_summary_slide(str(TEMPLATE), str(summary), attribution=a, delivery=d,
                           client_name=CLIENT, threads=None, accepted_optimizations=[], goals=[],
                           vertical="banking", report_type="wrap")
    text = "\n".join(sh.text_frame.text for s in Presentation(str(summary)).slides
                     for sh in s.shapes if sh.has_text_frame)
    check("the one-sheet: no smartphone line, plain words, the chart by flight",
          "smartphone" not in text.lower() and "Planning + action" not in text
          and "Attributed rate by flight" in text and "page visits" not in text.lower(), text[:600])


def main():
    check_spots()
    check_sequential_audiences()
    check_flights()
    check_weekdays()
    check_referral()
    check_zip_table()
    check_single_market()
    check_cover_words()
    check_continuity_on_evidence()
    check_zip_plan()
    check_pages()
    check_sentence_rules()
    check_upload_reset()
    check_deck()
    print()
    if failures:
        print(f"{len(failures)} FAILED:")
        for f in failures:
            print("  -", f)
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
