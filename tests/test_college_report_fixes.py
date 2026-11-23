"""Attribution report fixes from the community college review (2026-11-23).

    python tests/test_college_report_fixes.py

Synthetic exports only (a QA-TEST client, CI); tests/test_college_report_real.py
checks the real fixture locally. One section per review item:

   1. Maturity: measured from the last data date, never the booked flight.
   2. No full-flight goal comparisons mid-flight: no "Delivered vs. flight
      goal" sports tile, no "Delivered vs. booked" recap tile while the flight
      runs; pacing only against goals prorated to the report's last data day.
   3. Games: rows with an event name; generic events read "NFL game"; the
      total row is "All <label> delivery".
   4. Market names normalized and merged; no DMA codes.
   5. Page groups fit the client: an education set, a site-sections
      fallback, the vertical's own wording, and one grouping behind the key
      pages, the goal path and the page classes the narrative reads.
   6. Page labels: never a bare URL folder.
   7. Each export's own data dates; "same period" decided from them, and the
      attributed rate alone is never "more response per impression".
   8. Recommendation rules: even audiences, ended lines, "incremental",
      daypart/publisher optimization.
   9. One audience slide; the breakdown slide becomes Creative Performance
      with plain creative names.
  10. The impression footnote compares a campaign with its own delivery.
  11. ZIP areas from the postal lookup table.
  12. Client-facing names: no RFPID/RFPI, plain package and segment names,
      the sports campaign is not an audience.
"""
import copy
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)
os.environ["PROPOSAL_BUILDER_TEST_MODE"] = "1"

from pptx import Presentation  # noqa: E402

import app  # noqa: E402
import attribution_import as ai  # noqa: E402
import report_assembly as ra  # noqa: E402
from attribution_import import AttributionRow, DateSeriesPoint  # noqa: E402

failures = []
CLIENT = "QA-TEST Lakeside Community College"
TEMPLATE = REPO / "REPORT_MASTER_v0_19.pptx"


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}" + (f"  -- {str(detail)[:300]}" if detail else ""))


def row(label, delivered, rate):
    return AttributionRow(label, delivered, round(delivered * rate), rate)


def weeks(first, n, delivered=100_000, rate=0.10):
    return [DateSeriesPoint(date.fromordinal(first.toordinal() + 7 * i), delivered,
                            round(delivered * rate), rate) for i in range(n)]


def months(*firsts):
    return [DateSeriesPoint(d, 300_000, 30_000, 0.10) for d in firsts]


URLS = {
    "https://www.lakeside.edu/": 12000,   # no other page reaches the 10% landing-page line
    "https://www.lakeside.edu/hs": 2400,
    "https://www.lakeside.edu/hs/records--registration": 950,
    "https://www.lakeside.edu/hs/records--registration/credit-student-registration": 680,
    "https://www.lakeside.edu/hs/records--registration/transcript-request": 660,
    "https://www.lakeside.edu/programs-courses/program-finder": 2000,
    "https://www.lakeside.edu/programs-courses/program-finder/nursing-lpn-certificate": 460,
    "https://www.lakeside.edu/programs-courses/program-finder/radiography-aas": 350,
    "https://www.lakeside.edu/programs-courses/academic-calendar": 1800,
    "https://www.lakeside.edu/enrollmentsteps": 1200,
    "https://www.lakeside.edu/openhouse": 1100,
    "https://www.lakeside.edu/go/brightscholarship": 930,
    "https://www.lakeside.edu/go/utc": 210,
    "https://www.lakeside.edu/paying-for-college/financial-aid": 430,
    "https://www.lakeside.edu/student-life-support-services/advising": 670,
    "https://www.lakeside.edu/student-life-support-services/student-success-programs": 17,
    "https://www.lakeside.edu/search": 1500,
    "https://www.lakeside.edu/vssc": 690,
}
CREATIVES = [row("Generic_26Fall Registration_30 Sec_ENGLISH (1)", 34_000, 0.1498),
             row("LC Bright Scholarship_Fall_30 Seconds", 205_000, 0.1497),
             row("03 Owl Stories Ana Ruiz CC", 198_000, 0.1470),
             row("01 Owl Stories Ben Cho CC", 196_000, 0.1469),
             row("02 Owl Stories Cara Diaz CC", 196_000, 0.1462),
             row("Spanish Fall_Broadcast (1)", 245_000, 0.1172)]
AUDIENCES = [row("DEMO Career Govt Employee", 414_000, 0.1500),
             row("LIFESTAGE Higher Education Intender,LIFESTYLE Vocational School", 415_000, 0.1452),
             row("DEMO Spanish Speakers", 245_000, 0.1172)]


def targeted(exported_on=date(2026, 11, 23)):
    delivered = sum(a.delivered_impressions for a in AUDIENCES)
    attributed = sum(a.attributed_impressions for a in AUDIENCES)
    return ai.AttributionExport(
        client_name=CLIENT, delivered_impressions=delivered, attributed_impressions=attributed,
        attributed_rate=attributed / delivered, attributed_unique_visitors=7_860,
        attributed_unique_visitor_rate=7_860 / delivered,
        by_audience=list(AUDIENCES), by_creative=list(CREATIVES),
        by_market=[row("WASHINGTON, DC (HAGRSTWN)", delivered, attributed / delivered)],
        by_zip=[row("20011", 105_000, 0.342), row("20783", 33_000, 0.398),
                row("20705", 14_000, 0.18), row("20019", 73_000, 0.05)],
        by_url=dict(URLS), weekly_trend=weeks(date(2026, 8, 31), 9),
        monthly_trend=months(date(2026, 9, 1), date(2026, 10, 1)),
        flight_start=date(2026, 8, 31), flight_end=date(2026, 10, 26), exported_on=exported_on)


def sports_attr():
    a = targeted()
    return ai.AttributionExport(
        client_name="", delivered_impressions=590_000, attributed_impressions=46_100,
        attributed_rate=46_100 / 590_000, attributed_unique_visitors=5_326,
        attributed_unique_visitor_rate=5_326 / 590_000, by_url=dict(URLS),
        by_zip=list(a.by_zip), weekly_trend=weeks(date(2026, 8, 31), 9),
        monthly_trend=months(date(2026, 9, 1), date(2026, 10, 1)),
        flight_start=date(2026, 8, 31), flight_end=date(2026, 10, 26),
        exported_on=date(2026, 11, 23))


NFL = "PREM TV - LIVE NFL REGULAR SEASON"
NCAAF = "PREM TV - LIVE NCAAF REGULAR SEASON"


def event(day, network, name, delivered, package):
    return ai.LiveSportsEvent(day=day, league="", network=network, event=name,
                              delivered_impressions=delivered,
                              completed_impressions=round(delivered * 0.986), vcr=0.986,
                              rfpid="RFPID-900001", package=package)


def sports_block():
    events = [event(date(2026, 10, 18), "NBC", "Team Alpha - Team Bravo", 21_000, NFL),
              event(date(2026, 10, 25), "NBC", "NFL", 20_000, NFL),
              event(date(2026, 9, 24), "ESPN", "State U - Tech U", 20_500, NCAAF),
              event(date(2026, 9, 3), "ESPN", "College Football", 19_000, NCAAF),
              event(date(2026, 9, 19), "BTN", "North U - South U", 18_000, NCAAF),
              event(date(2026, 9, 1), "ESPN2", "", 300_000, NCAAF),     # network-only rows
              event(date(2026, 9, 2), "ESPN", "", 191_500, NCAAF)]
    return ai.LiveSportsDelivery(
        rfpid="RFPID-900001 + RFPID-900002", rfpi="RFPI -1234567", client=CLIENT,
        package_type=f"{NCAAF} + {NFL}", delivered_geo="Washington DC (Hagerstown MD)(511)",
        flight_start=date(2026, 8, 29), flight_end=date(2026, 12, 12), flight_goal=1_664_608,
        delivered_impressions=590_000, completed_impressions=round(590_000 * 0.986), vcr=0.986,
        events=events, by_network=[("ESPN", 230_000), ("NBC", 41_000)],
        rfpids=["RFPID-900001", "RFPID-900002"],
        markets=[("Washington DC (Hagerstown MD)(511)", 582_000), ("Washington, D.C.", 8_000)])


def campaign_name(segment, rfpid):
    return f"WXYZ - {CLIENT} - {segment} - PREM OTT/CTV - RFPID - {rfpid}"


def delivery(running=True):
    end = date(2026, 12, 31) if running else date(2026, 10, 31)
    lines = []
    for segment, sep, octo in (("DEMO Career Govt Employee", 238_000, 176_000),
                               ("LIFESTAGE Higher Education Intender,LIFESTYLE Vocational School",
                                238_000, 177_000)):
        lines += [{"campaign": campaign_name(segment, "900010"), "start": date(2026, 8, 31),
                   "end": date(2026, 9, 30), "booked": 238_095, "delivered": sep},
                  {"campaign": campaign_name(segment, "900022"), "start": date(2026, 10, 1),
                   "end": end, "booked": 439_776 if running else 177_000, "delivered": octo}]
    lines += [{"campaign": campaign_name("DEMO Spanish Speakers", "900010"),
               "start": date(2026, 8, 31), "end": date(2026, 9, 30), "booked": 238_095,
               "delivered": 239_000},
              {"campaign": campaign_name("DEMO Spanish Speakers", "900022"),
               "start": date(2026, 10, 1), "end": date(2026, 10, 2), "booked": 6_000,
               "delivered": 6_000}]
    delivered = sum(a.delivered_impressions for a in AUDIENCES)
    return ai.DeliveryExport(
        delivered_impressions=delivered, vcr=0.983, frequency=3.5, uniques=304_000,
        top_publishers=[("Pluto TV", 131_000, None), ("Hulu", 111_000, None)],
        by_daypart=[("A.MID - 2AM", 100_000), ("D.9AM - 4PM", 300_000)],
        by_creative=[(c.label, c.delivered_impressions, 30, 1000, 0.983) for c in CREATIVES],
        by_geo=[("Lakeside County & DC Zips", delivered)],
        by_device_category=[("Connected TV", delivered - 244)], ctv_impressions=delivered - 244,
        daily_delivery=[(date.fromordinal(date(2026, 8, 31).toordinal() + i), 17_000)
                        for i in range(62)],
        flights=[{"start": date(2026, 8, 31), "end": end, "impressions": delivered,
                  "uniques": 304_000, "booked": 1_600_000, "frequency": 3.5}],
        booked_impressions=sum(l["booked"] for l in lines), booked_lines=lines,
        live_sports=sports_block())


def check_maturity():
    print("1. Maturity is measured from the last data date")
    e = ra.export_date_facts(targeted(date(2026, 11, 23)), delivery())
    check("data to Oct 31 pulled Nov 23, flight to Dec 31: mature, no notice",
          e["accrual_complete"] and not e["accruing_weeks"] and not e["accruing_from"], e)
    check("...the note says only when the data is from",
          ra.export_date_note(e) == "Data as of Nov 23, 2026.", ra.export_date_note(e))
    check("...no rep warning", ra.export_date_warning(e) is None)
    check("...the flight end only says the campaign is running", e["campaign_running"])
    late = targeted(date(2026, 11, 23))
    late.weekly_trend = weeks(date(2026, 9, 28), 8)          # last week Nov 16-22
    late.monthly_trend = months(date(2026, 10, 1), date(2026, 11, 1))
    d = delivery()
    d.daily_delivery = [(date.fromordinal(date(2026, 9, 28).toordinal() + i), 17_000)
                        for i in range(54)]               # through Nov 20
    e = ra.export_date_facts(late, d)
    check("data to Nov 20 pulled Nov 23: not mature", not e["accrual_complete"], e)
    check("...re-pull date is the last data date + 15 (Dec 5)",
          e["complete_on"] == date(2026, 12, 5), e["complete_on"])
    check("...only the recent weeks are named (the last two)",
          e["accruing_weeks"] and len(e["accruing_weeks"]) <= 2, e["accruing_weeks"])
    check("...the dates flagged start within 15 days of the pull",
          e["accruing_from"] == date(2026, 11, 8), e["accruing_from"])
    warning = ra.export_date_warning(e) or ""
    check("...the warning names Dec 5, never the flight end",
          "Dec 5, 2026" in warning and "Dec 31" not in warning, warning)


def check_goal_comparisons():
    print("\n2. No full-flight goal comparisons mid-flight")
    d = delivery()
    pacing = ra.line_pacing_facts(d, date(2026, 10, 31))
    check("pacing prorates each line to the data's last day",
          pacing and pacing["sentence"] == "The Aug 31 – Sep 30 flight delivered in full, and "
                                            "the Oct 1 – Dec 31 flight is on pace.", pacing)
    behind = copy.deepcopy(d)
    for line in behind.booked_lines:
        if line["end"] == date(2026, 12, 31):
            line["delivered"] = 60_000
    sentence = ra.line_pacing_facts(behind, date(2026, 10, 31))["sentence"]
    check("a line behind its prorated goal says how far, not 'on pace'",
          "on pace" not in sentence and "of its goal to date" in sentence, sentence)
    facts = ra.build_facts_payload(targeted(), d, goals=[], vertical="education",
                                   client_name=CLIENT)
    check("facts carry no full-flight booked total while the flight runs",
          facts["delivery"]["booked_impressions"] is None and facts["delivery"]["campaign_running"])
    ls = facts["live_sports"]
    check("sports facts carry no flight goal or pacing note",
          "flight_goal" not in ls and "pacing_note" not in ls, list(ls))


def check_games():
    print("\n3. Live sports games")
    ls = sports_block()
    check("network-only rows are not games (5 named of 7 rows)", len(ls.games()) == 5,
          len(ls.games()))
    check("games split by sport from each row's package",
          ls.games_by_sport() == [("NFL", 2), ("college football", 3)], ls.games_by_sport())
    check("generic events read as games",
          [ai.event_display_name(n) for n in ("NFL", "College Football", "Team A - Team B")]
          == ["NFL game", "College football game", "Team A - Team B"])
    check("tile label", ra.live_sports_games_label(ls) == "Live games: 2 NFL, 3 college football",
          ra.live_sports_games_label(ls))


def check_markets():
    print("\n4. Market names")
    for raw in ("Washington DC (Hagerstown MD)(511)", "Washington, D.C.", "WASHINGTON, DC (HAGRSTWN)"):
        check(f"{raw!r} -> 'Washington, DC'", ra._dma_display_name(raw) == "Washington, DC",
              ra._dma_display_name(raw))
    check("duplicates merge", ra.merge_market_rows(sports_block().markets)
          == [("Washington, DC", 590_000)], ra.merge_market_rows(sports_block().markets))
    check("no DMA code client-facing", "511" not in ra.live_sports_market_label(sports_block()))


def check_page_groups():
    print("\n5. Page groups fit the client")
    a = targeted()
    kp = ra.key_pages_facts(a, vertical="education")
    groups = [r["group"] for r in kp["rows"]]
    check("education set", kp["set"] == "education" and groups == [
        "Homepage", "Programs & courses", "Admissions & registration", "Paying for college",
        "Visit & contact", "Current students & services"], groups)
    check("no banking wording", not any(w in " ".join(r["why"] for r in kp["rows"])
                                        for w in ("banking", "product", "business ")))
    check("why-it-matters names the college", "the college" in kp["rows"][0]["why"])
    check("a student-success page is not a confirmation",
          not any(r["key"] == "confirmation" for r in kp["rows"]))
    check("the bare /hs folder joins its children's group (admissions)",
          any(p["url"].endswith("/hs") for r in kp["rows"] if r["key"] == "admissions"
              for p in r["pages"]))
    check("current students are not interest",
          kp["interest_page_visits"] == kp["total_page_visits"] - kp["other_page_visits"]
          - next(r["page_visits"] for r in kp["rows"] if r["key"] == "current"))
    check("with no vertical, the site's own words pick the education set",
          ra.key_pages_facts(a)["set"] == "education")
    hvac = ra.with_vertical(a, "home_improvement")
    sections = ra.key_pages_facts(hvac)
    check("a vertical with no set groups by the site's own sections",
          sections["set"] == "sections" and all(
              r["why"].startswith(("Pages in the site's", "Entry point")) for r in sections["rows"]),
          [(r["group"], r["why"]) for r in sections["rows"]])
    creatives = [ra.humanize_creative_name(c.label) for c in CREATIVES]
    narrative = ra.key_pages_narrative(kp, creatives)
    check("the narrative names program pages and the campaign's scholarship page",
          "Nursing LPN Certificate (460)" in narrative and "Radiography AAS (350)" in narrative and "Bright Scholarship page (930)" in narrative
          and "Open House (1,100)" in narrative, narrative)
    facts = ra.build_facts_payload(a, delivery(), goals=["Drive new student enrollment"],
                                   vertical="education", client_name=CLIENT)
    path = {s["step"]: s["page_visits"] for s in facts["goal_path"]}
    slide = {r["group"]: r["page_visits"] for r in kp["rows"]
             if r["key"] not in ("homepage", "current")}
    check("the goal path IS the key pages' interest groups (one grouping)", path == slide,
          (path, slide))
    check("page classes are the same groups",
          [c["label"] for c in facts["intent"]["classes"]] == groups)
    check("the vertical prefill reads the client's name",
          app.report_vertical_hint(CLIENT) == "education", app.report_vertical_hint(CLIENT))


def check_page_labels():
    print("\n6. Page labels")
    labels = {r["url"].rsplit("lakeside.edu", 1)[1]: r["label"] for r in ra.page_rows(targeted())}
    check("/hs is labeled from its child pages", labels["/hs"] == "Records & Registration hub",
          labels["/hs"])
    check("a child page drops the bare folder and reads '&'",
          labels["/hs/records--registration"] == "Records & Registration",
          labels["/hs/records--registration"])
    check("a bare folder with no children shows its path", labels["/vssc"] == "/vssc")
    check("a bare page under a bare folder shows its path", labels["/go/utc"] == "/go/utc")
    check("run-together words split", labels["/openhouse"] == "Open House"
          and labels["/enrollmentsteps"] == "Enrollment Steps",
          (labels["/openhouse"], labels["/enrollmentsteps"]))
    check("no label is a bare folder name",
          not any(l in ("Hs", "Vssc", "Utc", "Go") for l in labels.values()))


def check_periods():
    print("\n7. Each export's own data dates")
    s = sports_attr()
    check("the sports export's data dates, not the package's booked flight",
          ra.sports_flight(s, delivery()) == (date(2026, 8, 31), date(2026, 10, 31)),
          ra.sports_flight(s, delivery()))
    c = ra.campaign_comparison_facts(targeted(), s, delivery(), "Live Sports")
    check("same period decided from data dates", c["same_period"])
    keys = [m["key"] for m in c["measures"]]
    check("unique visitors and their rate sit beside the attributed rate",
          keys[:3] == ["unique_visitors", "unique_visitor_rate", "attributed_rate"], keys)
    text = " ".join(l["text"] for l in c["lines"])
    check("no 'more response per impression' on attributed rate alone",
          "response per impression" not in text, text)
    check("the attributed-rate lead reads as more exposures per visit",
          "reflecting more ad exposures behind each visit" in text, text)


def check_recommendations():
    print("\n8. Recommendation rules")
    facts = ra.build_facts_payload(targeted(), delivery(), goals=[], vertical="education",
                                   client_name=CLIENT, sports_attribution=sports_attr(),
                                   sports_label="Live Sports")
    aud = facts["audiences_compared"]
    check("the two English audiences respond evenly (within 1 point)",
          [set(p["audiences"]) for p in aud["responding_evenly"]]
          == [{"Government Employees", "Higher Education & Vocational School Intenders"}],
          aud["responding_evenly"])
    spanish = next(a for a in aud["audiences"] if a["audience"] == "Spanish Speakers")
    check("Spanish Speakers' lines ended Oct 2", spanish["ended"] and spanish["ran"]
          == "Aug 31 – Oct 2", spanish)
    check("Spanish Speakers saw one spot", spanish["only_creative"] == "Spanish Fall", spanish)
    check("the threshold is a setting",
          ra.build_facts_payload(targeted(), delivery(), goals=[], client_name=CLIENT,
                                 audience_shift_min_points=0.25)["audiences_compared"]
          ["responding_evenly"] == [])
    draft = {"threads": [
        {"head": "a", "finding": "x.", "meaning": "x.",
         "action": "Shift impression weight toward Government Employees, away from Higher "
                   "Education Intenders."},
        {"head": "b", "finding": "x.", "meaning": "x.",
         "action": "Review the Spanish Speakers creative and targeting to improve its rate."},
        {"head": "c", "finding": "x.", "meaning": "x.", "takeaway_head":
         "Live Sports Adds Incremental Attributed Visitors",
         "action": "Shift weight toward the late-night daypart and the top publishers."},
        {"head": "d", "finding": "x.", "meaning": "x.",
         "action": "Keep both English audiences running through Dec 31."}]}
    v = app._sentence_rule_violations(draft, facts)
    check("shifting between even audiences is caught", len(v["even_audience_shift"]) == 1,
          v["even_audience_shift"])
    check("a recommendation about an ended line is caught", len(v["ended_line"]) == 1,
          v["ended_line"])
    check("'incremental' is caught", len(v["incremental"]) == 1, v["incremental"])
    check("daypart/publisher optimization is caught", len(v["optimize_dimension"]) == 1,
          v["optimize_dimension"])
    check("keeping both audiences is fine",
          not any("Keep both" in s for hits in v.values() for _f, s in hits))
    stripped = app._strip_rule_violations(copy.deepcopy(draft), facts)
    check("'incremental' is dropped as a word, the head kept",
          stripped["threads"][2]["takeaway_head"] == "Live Sports Adds Attributed Visitors",
          stripped["threads"][2]["takeaway_head"])
    check("the even-audience shift and the ended-line action are stripped",
          not stripped["threads"][0]["action"] and not stripped["threads"][1]["action"])


def build_deck():
    out = Path(tempfile.mkdtemp()) / "college.pptx"
    ra.build_report_deck(
        str(TEMPLATE), targeted(), delivery(), str(out), client_name=CLIENT,
        goals_bullets=["Drive new student enrollment"],
        whats_next_bullets=["Keep both English audiences running."],
        audience_bullets=["Career Govt Employee", "Higher Education Intender, Vocational School",
                          "Spanish Speakers", "Live Sports"],
        vertical="education", sports_attribution=sports_attr(), sports_label="Live Sports")
    return Presentation(str(out))


def slide_text(slide):
    bits = []
    for shape in slide.shapes:
        if shape.has_text_frame:
            bits.append(shape.text_frame.text)
        if shape.has_table:
            bits += [c.text for r in shape.table.rows for c in r.cells]
    return " | ".join(bits)


def check_deck():
    print("\n2/3/9/10/11/12. The deck")
    if not TEMPLATE.exists():
        print(f"  SKIP  {TEMPLATE.name} not present")
        return
    prs = build_deck()
    keys = ra._slide_by_key(prs)
    text = {k: slide_text(prs.slides[i]) for k, i in keys.items()}
    sports = text["report:live_sports"]
    check("sports tile: games, not 'flight goal'", "flight goal" not in sports
          and "Live games: 2 NFL, 3 college football" in sports, sports[:300])
    check("sports total row", "All Live Sports delivery" in sports)
    check("no RFPID/RFPI anywhere", not any("RFPI" in t for t in text.values()))
    check("plain package names and the merged market",
          "Live College Football + Live NFL" in sports and "Washington, DC" in sports
          and "Hagerstown" not in sports and "(511)" not in sports, sports[:200])
    recap = text["report:delivery_recap"]
    check("recap: no delivered-vs-booked while running; CTV share to 2 decimals",
          "booked" not in recap and "Delivered on Connected TV" in recap and "99.98%" in recap,
          recap[:400])
    check("recap: the prorated pacing sentence", "is on pace" in recap)
    check("no impression-basis footnote when a campaign matches its own delivery",
          not any("differs" in t for t in text.values()))
    order = sorted(keys, key=keys.get)
    check("one audience slide, then Creative Performance right after it",
          order.index("report:attribution_breakdown") == order.index("report:audience_comparison") + 1,
          order)
    creative = text["report:attribution_breakdown"]
    check("creative slide titled and named plainly",
          "Creative Performance" in creative and "Fall Registration" in creative
          and "Bright Scholarship" in creative and "_" not in creative
          and "reflects audience and creative together" in creative, creative[:500])
    check("audience slide: evenness headline",
          "responded at nearly the same rate" in text["report:audience_comparison"])
    zips = text["report:zip_analysis"]
    check("ZIP areas from the postal table", "Washington, DC" in zips and "Hyattsville" in zips
          and "Beltsville" in zips and "Takoma Park" not in zips and "College Park" not in zips,
          zips[:400])
    recap_slide = text["report:recap"]
    check("recap audiences: plain names, sports viewers, no 'Live Sports' audience",
          "Government Employees" in recap_slide and "Live NFL & college football viewers" in recap_slide
          and "| Live Sports |" not in recap_slide and not recap_slide.rstrip().endswith("Live Sports"),
          recap_slide)
    comparison = text["report:campaign_comparison"]
    check("comparison: same period from the data dates",
          "same period: Aug 31 - Oct 31, 2026" in comparison, comparison[:200])


def check_names():
    print("\n12. Client-facing names")
    check("segment names in plain language",
          [ra.default_audience_name(a.label, as_audience=False) for a in AUDIENCES]
          == ["Government Employees", "Higher Education & Vocational School Intenders",
              "Spanish Speakers"])
    check("plain creative names",
          [ra.plain_creative_name(c.label) for c in CREATIVES]
          == ["Fall Registration", "Bright Scholarship", "Owl Stories Ana Ruiz",
              "Owl Stories Ben Cho", "Owl Stories Cara Diaz", "Spanish Fall"],
          [ra.plain_creative_name(c.label) for c in CREATIVES])
    check("a sports campaign line is not an audience",
          ra.is_sports_audience_line("Live Sports", "Live Sports")
          and not ra.is_sports_audience_line("Spanish Speakers", "Live Sports"))


def check_zip_table():
    print("\n11. ZIP areas")
    names = [ra.zip_place_name(z) for z in ("20011", "20783", "20705")]
    check("20011 Washington, DC / 20783 Hyattsville / 20705 Beltsville",
          names == ["Washington, DC", "Hyattsville", "Beltsville"], names)
    check("a ZIP the table doesn't list is None (the caller falls back to the DMA)",
          ra.zip_place_name("00000") is None)


def main():
    check_maturity()
    check_goal_comparisons()
    check_games()
    check_markets()
    check_page_groups()
    check_page_labels()
    check_periods()
    check_recommendations()
    check_names()
    check_zip_table()
    check_deck()
    print()
    print(f"{len(failures)} failure(s)" if failures else "All checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
