"""Stores inside one account: store lines by Campaign ID, each store's rate
and its basis, lines that are no store's, modeled months. Synthetic QA-TEST
data (tests/account_stores_fixture.py); the real account is local only
(tests/test_account_stores_real.py).

    python tests/test_account_stores.py
"""
import sys
import tempfile
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

import openpyxl  # noqa: E402

import account_stores as acc  # noqa: E402
import account_stores_fixture as fx  # noqa: E402
import attribution_import as ai  # noqa: E402
import group_roster_import as gri  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="account_stores_"))
failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}" + (f"  -- {str(detail)[:300]}" if detail else ""))


def near(a, b, tol=5e-6):
    return a is not None and abs(a - b) < tol


def store_by_line(group):
    return {cid: sid for sid, ids in group.account["store_lines"].items() for cid in ids}


def check_lines():
    print("\n== Lines by Campaign ID ==")
    lines = acc.delivery_lines(fx.delivery())
    check("one line per Campaign ID, largest first, with its segments and both geo names",
          list(lines)[:2] in ([fx.NORTH, fx.SOUTH], [fx.SOUTH, fx.NORTH])
          and lines[fx.NORTH].impressions == 700000
          and lines[fx.LINCOLN].impressions == 350000
          and lines[fx.LINCOLN].segments == ["AUTO Make Lincoln", "AUTO Make Lincoln Expanded"]
          and len(lines[fx.NORTH].geos) == 2,
          {c: (l.impressions, l.segments, l.geos) for c, l in lines.items()})
    check("a line's dates are the months it ran, not its booked end date",
          (lines[fx.NORTH].start, lines[fx.NORTH].end) == (date(2026, 5, 7), date(2026, 9, 30))
          and lines[fx.OLD].end == date(2026, 1, 31))
    check("a line's contract, make and place are read from its own names",
          lines[fx.NORTH].rfpid == fx.RFPID and lines[fx.OLD].rfpid == fx.OLD_RFPID
          and lines[fx.NORTH].makes == ["Ford"] and lines[fx.NORTH].place == "Northtown"
          and lines[fx.LINCOLN].makes == ["Lincoln"])
    check("households in an average full month, to the nearest hundred (the part month is out)",
          acc.households_per_month([lines[fx.NORTH]]) == 20000
          and acc.households_per_month([lines[fx.LINCOLN]]) == 6000
          and acc.households_per_month([lines[fx.OLD]]) == 18000)
    check("monthly frequency is over full months",
          near(acc.monthly_frequency([lines[fx.NORTH]]), 8.0)
          and near(acc.monthly_frequency([lines[fx.CHEVY]]), 4.0)
          and near(acc.monthly_frequency([lines[fx.LINCOLN]]), 320000 / 24000))
    check("the lines on air at the end of the period are the four store lines",
          sorted(acc.on_air_at_end(lines, fx.PERIOD[1]))
          == sorted([fx.NORTH, fx.SOUTH, fx.LINCOLN, fx.CHEVY]))
    check("one client, several lines and sites: stores inside one account is suggested",
          acc.looks_like_account(fx.attribution(), fx.delivery()))


def check_build():
    print("\n== The account, from the exports alone ==")
    g = acc.build_account(fx.attribution(), fx.delivery(), modeled=fx.modeled(),
                          store_zips=None)
    a = g.account
    by_line = store_by_line(g)
    check("each line on air at the end is a store; the January line is not",
          len(g.stores) == 4 and a["other_lines"] == [fx.OLD] and fx.OLD not in by_line,
          (len(g.stores), a["other_lines"]))
    check("the January line counts in the totals and not in the store rows",
          g.totals["impressions"] == 2200000 and a["stores_total"]["impressions"] == 2100000
          and a["other_impressions"] == 100000
          and sum(c.impressions for c in g.campaigns) == 2100000)
    check("each store's site is the domain its make and place read in; a stray site is no "
          "store's",
          {cid: g.store(sid).sites for cid, sid in by_line.items()}
          == {cid: [site] for cid, site in fx.SITES.items()}
          and g.unassigned_sites == [fx.STRAY_SITE],
          {cid: g.store(sid).sites for cid, sid in by_line.items()})
    check("an unnamed store is a question for the rep, and never blocks",
          sum(1 for q in g.questions if q["kind"] == "store_name") == 4
          and all(not s.confirmed for s in g.stores))
    rates = {cid: a["rates"][sid] for cid, sid in by_line.items()}
    check("two stores on one audience line share its rate, each naming the other",
          near(rates[fx.NORTH]["rate"], 0.07 * 160200 / 127800)
          and rates[fx.NORTH]["rate"] == rates[fx.SOUTH]["rate"]
          and rates[fx.NORTH]["basis"] == rates[fx.SOUTH]["basis"] == "shared"
          and rates[fx.NORTH]["shared_with"] == [by_line[fx.SOUTH]], rates[fx.NORTH])
    check("a store alone on its audience has its line's rate",
          rates[fx.CHEVY]["basis"] == "line"
          and near(rates[fx.CHEVY]["rate"], 0.04 * 160200 / 127800), rates[fx.CHEVY])
    check("an audience that also ran on a line outside the store rows is the audience's rate, "
          "scaled by the lift of the whole period it covers",
          rates[fx.LINCOLN]["basis"] == "audience"
          and near(rates[fx.LINCOLN]["rate"], 22500 / 450000 * 165700 / 133300),
          rates[fx.LINCOLN])
    check("the store rows together are their contract's own row, modeled",
          near(a["stores_total"]["rate"], 160200 / 2100000), a["stores_total"])
    check("the account total is modeled once: 7.53%",
          near(g.totals["rate"], 165700 / 2200000) and f"{g.totals['rate']:.2%}" == "7.53%"
          and a["modeled_months"] == [date(2026, 6, 1), date(2026, 7, 1)])
    check("households are the deduplicated count scaled by the lift, about 7,500",
          g.totals["visitors"] == 7500 and g.totals["visitors_about"] is True)
    check("each store's households per month and frequency come from its own line",
          {cid: a["households_month"][sid] for cid, sid in by_line.items()}
          == {fx.NORTH: 20000, fx.SOUTH: 16000, fx.LINCOLN: 6000, fx.CHEVY: 20000})
    review = [c["text"] for c in g.checks]
    check("the review list names the line that is no store's and the audience that spans",
          any(fx.OLD in t and "totals" in t for t in review)
          and any("covering only the store-line dates" in t for t in review))
    plain = acc.build_account(fx.attribution(), fx.delivery())
    check("with no modeled months nothing is scaled and households are exact",
          near(plain.totals["rate"], 133300 / 2200000) and plain.totals["visitors"] == 6000
          and plain.totals["visitors_about"] is False and plain.account["lift"] == 1.0
          and near(plain.account["rates"][store_by_line(plain)[fx.NORTH]]["rate"], 0.07))


def check_roster_and_profile():
    print("\n== Roster, saved profile, per-store export, ZIP lists ==")
    g = acc.build_account(fx.attribution(), fx.delivery(), roster=fx.roster(),
                          modeled=fx.modeled(),
                          store_zips=None)
    by_line = store_by_line(g)
    check("the roster's Campaign ID names each store and its homepage places its site",
          {cid: g.store(sid).name for cid, sid in by_line.items()} == fx.NAMES
          and all(g.store(sid).confirmed for sid in by_line.values())
          and not [q for q in g.questions if q["kind"] == "store_name"],
          {cid: g.store(sid).name for cid, sid in by_line.items()})
    again = acc.build_account(fx.attribution(), fx.delivery(), profile=g.profile,
                              modeled=fx.modeled())
    check("a saved profile's stores stand without the roster",
          {s.store_id: (s.name, s.sites) for s in again.stores}
          == {s.store_id: (s.name, s.sites) for s in g.stores}
          and again.profile["kind"] == acc.PROFILE_KIND)
    zips = {by_line[fx.NORTH]: fx.STORE_ZIPS[fx.NORTH], by_line[fx.SOUTH]: fx.STORE_ZIPS[fx.SOUTH]}
    with_zips = acc.build_account(fx.attribution(), fx.delivery(), profile=g.profile,
                                  modeled=fx.modeled(), store_zips=zips)
    directional = with_zips.account["directional"]
    lift = 165700 / 133300
    check("a directional rate uses only the ZIP codes that store alone runs in",
          near(directional[by_line[fx.NORTH]], 8000 / 200000 * lift)
          and near(directional[by_line[fx.SOUTH]], 6000 / 50000 * lift), directional)
    notes = acc.rate_footnotes(with_zips)
    check("the shared-line footnote names both stores once, with the directional rates",
          len([n for n in notes if "share one audience line" in n]) == 1
          and "5.0% for QA-TEST Ford of Northtown" in notes[0]
          and "14.9% for QA-TEST Ford of Southtown" in notes[0], notes)
    check("without ZIP lists the footnote has no directional rate",
          "ZIP codes" not in acc.rate_footnotes(g)[0], acc.rate_footnotes(g)[0])
    check("an audience that spans contracts is footnoted",
          any("QA-TEST Lincoln of Southtown" in n and n.startswith("†") for n in notes), notes)
    own = ai.AttributionExport(source_name="own", delivered_impressions=350000,
                               attributed_impressions=21000, attributed_rate=0.06)
    with_own = acc.build_account(fx.attribution(), fx.delivery(), profile=g.profile,
                                 modeled=fx.modeled(),
                                 store_exports={by_line[fx.LINCOLN]: own})
    rate = with_own.account["rates"][by_line[fx.LINCOLN]]
    check("a store's own export is used instead of its audience's row",
          rate["basis"] == "own" and near(rate["rate"], 0.06 * 160200 / 127800)
          and not any(n.startswith("†") for n in acc.rate_footnotes(with_own)), rate)

    # The roster file itself: a Campaign ID column, with or without an RFPID.
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Store", "Campaign ID", "Homepage"])
    ws.append([fx.NAMES[fx.NORTH], int(fx.NORTH), f"https://www.{fx.SITES[fx.NORTH]}/"])
    ws.append([fx.NAMES[fx.LINCOLN], f"{fx.LINCOLN}, {fx.OLD}", ""])
    path = TMP / "roster.xlsx"
    wb.save(path)
    rows, note = gri.parse_roster(str(path))
    check("a roster with a Campaign ID column and no RFPID column is read",
          note is None and [r["campaign_ids"] for r in rows] == [[fx.NORTH],
                                                                 [fx.LINCOLN, fx.OLD]]
          and rows[0]["rfpid"] == "", (rows, note))
    listed = acc.build_account(fx.attribution(), fx.delivery(), roster=rows)
    lincoln = next(s for s in listed.stores if s.name == fx.NAMES[fx.LINCOLN])
    check("a store can own an earlier line too: it leaves the other lines, and its audience is "
          "its own",
          listed.account["store_lines"][lincoln.store_id] == [fx.LINCOLN, fx.OLD]
          and listed.account["other_lines"] == []
          and listed.account["rates"][lincoln.store_id]["basis"] == "line",
          listed.account["store_lines"])


def check_period():
    print()
    print("== Campaign to date: months, the off-air gap, no scan ==")
    import analyst_scan as scan
    import group_report_charts as charts
    from pptx.util import Inches
    g = acc.build_account(fx.attribution(), fx.delivery(), modeled=fx.modeled())
    months = g.account["months"]
    check("every calendar month of the period is there, on air or not",
          [m["month"].month for m in months] == list(range(1, 10))
          and [m["on_air"] for m in months] == [True, False, False, False] + [True] * 5,
          [(m["month"].month, m["on_air"]) for m in months])
    check("a month off air has no rate (a gap, never a zero)",
          all(m["rate"] is None and m["impressions"] == 0 for m in months[1:4]))
    check("a modeled month's rate is its central value over its impressions",
          months[5]["modeled"] and near(months[5]["rate"], 32400 / 480000)
          and months[6]["modeled"] and near(months[6]["rate"], 28800 / 480000)
          and not months[4]["modeled"] and near(months[4]["rate"], 0.07))
    check("the months add up to the modeled total",
          near(sum(m["attributed"] or 0 for m in months), 165700, 1e-3))
    check("a span's rate is over its own months",
          near(acc.span_rate(months, date(2026, 5, 1), date(2026, 6, 1)), 45000 / 660000)
          and acc.span_rate(months, date(2026, 2, 1), date(2026, 4, 1)) is None)
    mo = acc.momentum(months)
    check("momentum sets the run's last three months against the months before them",
          mo["early"][:2] == (date(2026, 5, 1), date(2026, 6, 1))
          and near(mo["early"][2], 45000 / 660000)
          and mo["late"][:2] == (date(2026, 7, 1), date(2026, 9, 1))
          and near(mo["late"][2], 115200 / 1440000) and mo["strongest"] is False, mo)
    check("a run shorter than four months has no momentum split",
          acc.momentum(months[:7]) is None)
    png = charts.render_month_bars(months, Inches(7.4), Inches(3.2))
    check("the monthly chart is drawn, and not for a single month",
          png is not None and charts.render_month_bars(months[:1], Inches(7), Inches(3)) is None)
    start, end = g.period
    check("no sold-vehicle scan for a campaign-to-date report, with one line saying why",
          scan.scan_availability(start, end, on=date(2026, 10, 5))[0] is False
          and "campaign-to-date" in scan.scan_availability(start, end, on=date(2026, 10, 5))[1])
    month = (date(2026, 9, 1), date(2026, 9, 30))
    check("one month's report is offered the scan for 30 days after the period ends",
          scan.scan_availability(*month, on=date(2026, 10, 30)) == (True, "")
          and scan.scan_availability(*month, on=date(2026, 10, 31))[0] is False
          and "30 days" in scan.scan_availability(*month, on=date(2026, 10, 31))[1])
    check("a month that starts a few days early is still one month's report",
          scan.scan_availability(date(2026, 8, 28), date(2026, 9, 30),
                                 on=date(2026, 10, 5))[0] is True)


def one_line_group(**kw):
    first = acc.build_account(fx.one_line_attribution(), fx.one_line_delivery())
    rows = [{"_id": first.stores[0].store_id, "Store": "QA-TEST Honda",
             "Sites": fx.ONE_SITES["QA-TEST Honda"], "Campaign IDs": fx.ONE_LINE},
            {"Store": "QA-TEST Ford", "Sites": fx.ONE_SITES["QA-TEST Ford"], "Campaign IDs": ""},
            {"Store": "QA-TEST Ford Commercial",
             "Sites": "https://www." + fx.ONE_SITES["QA-TEST Ford Commercial"] + "/",
             "Campaign IDs": ""}]
    profile = acc.apply_store_table(first.profile, rows, fx.ONE_ADVERTISER)
    return first, acc.build_account(fx.one_line_attribution(), fx.one_line_delivery(),
                                    profile=profile, **kw)


def check_one_line():
    print()
    print("== One line that serves several stores ==")
    import analyst_csv_import as csv_in
    import analyst_scan as scan
    import group_report as gr
    import group_story as story
    check("one line and several sites is offered, unticked",
          acc.looks_like_account(fx.one_line_attribution(), fx.one_line_delivery())
          and not acc.several_lines(fx.one_line_delivery())
          and acc.several_lines(fx.delivery()))
    first, g = one_line_group()
    check("from the exports alone the line is one store; the other sites are review lines",
          len(first.stores) == 1 and first.stores[0].sites == [fx.ONE_SITES["QA-TEST Honda"]]
          and sorted(first.unassigned_sites) == sorted(
              [fx.ONE_SITES["QA-TEST Ford"], fx.ONE_SITES["QA-TEST Ford Commercial"]])
          and sum(1 for c in first.checks if c["kind"] == "site_no_store") == 2,
          (first.stores[0].sites, first.unassigned_sites))
    check("a make is read from the audience's auto layer only",
          first.stores[0].name == "Honda"
          and acc.audience_label(first.account["lines"][fx.ONE_LINE])
          == "Honda shoppers in households with income of $75,000 or more",
          first.stores[0].name)
    check("the advertiser row with no pixel and no attributed impressions raises no review line "
          "(every export has one)",
          not any(c["kind"] == "idle_pixel" or "second row" in c["text"] or "145,500" in c["text"]
                  for c in g.checks), [c["text"][:80] for c in g.checks])
    a = g.account
    check("a store added in the table takes the account's only line",
          len(g.stores) == 3 and all(ids == [fx.ONE_LINE] for ids in a["store_lines"].values())
          and not g.unassigned_sites, a["store_lines"])
    rates = [a["rates"][s.store_id] for s in g.stores]
    check("every store shows the line's rate, shared with the other two; no per-store rate",
          all(near(r["rate"], 0.03) and r["basis"] == "shared" and len(r["shared_with"]) == 2
              for r in rates) and len(acc.rate_footnotes(g)) == 1
          and "share one audience line" in acc.rate_footnotes(g)[0], rates)
    check("the line's impressions and goal are counted once, however many stores it serves",
          a["stores_total"]["impressions"] == 150000 and g.totals["impressions"] == 150000
          and story.counts(g)["campaigns"] == 1 and story.counts(g)["booked"] == 149000
          and story.counts(g)["delivered_against_booked"] == 150000, story.counts(g))
    check("the account reads as one line serving three stores",
          acc.line_words(g) == "One campaign line serving 3 stores" and acc.all_on_one_line(g)
          and story.campaigns_phrase(g) == "One streaming TV campaign line serving 3 stores")
    roster = [{"store": name, "rfpid": "", "campaign_ids": [fx.ONE_LINE],
               "homepage": f"https://www.{site}/", "active": True}
              for name, site in fx.ONE_SITES.items()]
    listed = acc.build_account(fx.one_line_attribution(), fx.one_line_delivery(), roster=roster)
    check("a roster with one Campaign ID on three rows does the same",
          {s.name: s.sites for s in listed.stores} == {n: [d] for n, d in fx.ONE_SITES.items()}
          and all(r["basis"] == "shared" for r in listed.account["rates"].values()))

    print()
    print("== The Analyst's Full Analysis file ==")
    parsed = csv_in.pages_from_rows(fx.analyst_rows())
    from datetime import date as _date
    check("the Analyst file's run date is read from a run-date column, else from its name",
          csv_in.run_date([{"Page Url": "x", "Run Date": "2026-12-09"}]) == _date(2026, 12, 9)
          and csv_in.run_date([{"Page Url": "x", "Generated On": "12/09/2026 4:15 PM"}])
          == _date(2026, 12, 9)
          and csv_in.run_date([], "QA-TEST Group - 2026-12-09 - Full_Analysis.csv") == _date(2026, 12, 9)
          and csv_in.run_date([], "QA-TEST Group 12_09_2026 Full_Analysis.csv") == _date(2026, 12, 9))
    check("a file with no date (a time in its name is not one) gives none: the page falls back "
          "to today",
          csv_in.run_date(fx.analyst_rows(), "QA-TEST Group (3 Sites) - 12_18 PM ET_Full_Analysis.csv")
          is None and csv_in.run_date([], "") is None)
    # The file's Category is de-duplicated (a shared car's second copy reads
    # "Other"); "Traffic Category" is what the page is, and what is counted.
    shared = [{"Page Url": "https://www.qa-test-a.example/used/2022-make-model-0a0a0a0a0a0a",
               "Attributed Unique Visitors": "4", "Category": "Used VDP",
               "Traffic Category": "Used VDP", "Dealer": "QA-TEST A",
               "Sold_Status": "Available", "Is Sold": "False", "VIN": "N/A", "Type": "Used"},
              {"Page Url": "https://www.qa-test-b.example/used/2022-make-model-0a0a0a0a0a0a",
               "Attributed Unique Visitors": "2", "Category": "Other",
               "Traffic Category": "Used VDP", "Dealer": "QA-TEST B",
               "Sold_Status": "Available", "Is Sold": "False", "VIN": "N/A", "Type": "Used"}]
    both = csv_in.pages_from_rows(shared)
    check("a car viewed on two stores' sites is a vehicle page at both, whatever the file's "
          "de-duplicated Category says",
          both["rows"] == 2 and {p[0] for p in both["pages"]}
          == {csv_in.site_key("QA-TEST A"), csv_in.site_key("QA-TEST B")}, both)
    check("only vehicle rows are read; a row that joined addresses is counted",
          parsed["rows"] == 8 and parsed["joined"] == 1 and len(parsed["dealers"]) == 4, parsed)
    names = {s.store_id: s.name for s in g.stores}
    matched, loose = csv_in.match_dealers(parsed["dealers"], names)
    check("each dealer is matched to its store by name; one that is no store is left out",
          {d: names[s] for d, s in matched.items()} == {n: n for n in fx.ONE_SITES}
          and loose == ["QA-TEST Other Dealer"], (matched, loose))
    view = scan.vehicle_view(parsed["pages"],
                             {csv_in.site_key(d): sid for d, sid in matched.items()})
    by_name = {names[sid]: f for sid, f in view["stores"].items()}
    check("a joined row is split into its addresses and none is counted as sold",
          by_name["QA-TEST Ford"]["viewed"] == 5 and by_name["QA-TEST Ford"]["sold"] == 1,
          by_name["QA-TEST Ford"])
    check("with no VIN a vehicle is its listing ID: /new and /cpo are one vehicle",
          by_name["QA-TEST Honda"]["viewed"] == 2 and by_name["QA-TEST Honda"]["sold"] == 1,
          by_name["QA-TEST Honda"])
    check("the group line counts a vehicle once across sites, and a vehicle one site still "
          "lists is not sold",
          view["group"]["viewed"] == 7 and view["group"]["sold"] == 2
          and view["store_sum"]["viewed"] == 8, (view["group"], view["store_sum"]))
    check("the rep's own choice moves a dealer to another store",
          csv_in.match_dealers(parsed["dealers"], names,
                               chosen={"QA-TEST Other Dealer": g.stores[0].store_id})[1] == [])
    check("a listing ID, a VIN and an address with neither",
          csv_in.vehicle_key("https://x.test/used/2020-kia-soul-99AA11bb22cc/") == "99aa11bb22cc"
          and csv_in.vehicle_key("https://x.test/a", "1FTFW1E50NFA00001") == "1FTFW1E50NFA00001"
          and csv_in.vehicle_key("https://x.test/work-truck/2026-ford-f-550-25655462") == "")
    import vehicle_models
    check("a work truck's cab or roof word is not its model",
          vehicle_models.clean_model("Ford F-550 Super Duty Super") == "Ford F-550 Super Duty"
          and vehicle_models.clean_model("Ford Transit 250 LOW") == "Ford Transit 250"
          and vehicle_models.clean_model("Ford Transit 350 HD") == "Ford Transit 350 HD")

    print()
    print("== The deck for one line and three stores ==")
    template = REPO / "REPORT_MASTER_v0_19.pptx"
    if not template.exists():
        print("  SKIP  REPORT_MASTER_v0_19.pptx not present")
        return
    import group_report_slides as slides
    import package_check
    import slide_map
    from pptx import Presentation
    gr.attach_vehicles(g, view, date(2026, 12, 15))
    out = TMP / "account.pptx"
    slides.build_group_deck(str(template), g, fx.one_line_attribution(), fx.one_line_delivery(),
                            str(out), report_title="November 2026 Report",
                            whats_next=None, lead_with=story.LEAD_PAGE_VIEWS)
    check("the deck is a sound package", not package_check.check_package(str(out)))
    prs = Presentation(str(out))
    keys = [slide_map.notes_key(s) for s in prs.slides]
    # 2026-12-17: an account is one advertiser on one pixel, so its deck
    # carries the standard report's ZIP slide (and the response-profile
    # slide when the export has timing or referral data), before delivery.
    one_line = fx.one_line_attribution()
    import report_assembly as _ra
    check("an account's deck has the standard ZIP slide when the export has ZIP rows",
          (slides.ACCOUNT_ZIP_KEY in keys) == bool(_ra.zip_slide_rows(one_line)[0])
          and (slides.ACCOUNT_ZIP_KEY not in keys
               or keys.index(slides.ACCOUNT_ZIP_KEY) < keys.index("report:takeaways")), keys)
    check("...and the response-profile slide only when the export has timing or referral data",
          (slides.ACCOUNT_RESPONSE_KEY in keys) == bool(_ra.response_profile_applies(one_line)), keys)
    check("no unfilled token on any slide",
          not [sh.text_frame.text for s in prs.slides for sh in s.shapes
               if sh.has_text_frame and "{{" in sh.text_frame.text])
    texts = []
    for s in prs.slides:
        parts = []
        for shape in s.shapes:
            if shape.has_text_frame:
                parts.append(shape.text_frame.text)
            if getattr(shape, "has_table", False) and shape.has_table:
                parts += [c.text for r in shape.table.rows for c in r.cells]
        texts.append(" | ".join(parts))
    whole = " || ".join(texts)
    card = texts[keys.index(slides.SCOREBOARD_KEY)]
    check("the scorecard has no rate, median or rank per store; the line's rate is stated once",
          "vs. median" not in card and "Standout" not in card and "Attributed rate" not in card
          and "One campaign line serving 3 stores: 150,000 impressions and a 3.00% attributed "
              "rate" in card and "Service page views" in card, card[:400])
    check("stores that share one rate are not ranked against each other",
          slides.COMPARE_KEY not in keys and "median" not in whole.lower(), keys)
    pages = [t for k, t in zip(keys, texts) if k == slides.STORE_KEY]
    check("each store's page names the line as shared and leads with its page views",
          len(pages) == 3 and all("Impressions, shared line" in t
                                  and "Attributed rate, shared line" in t
                                  and "Page views on the site" in t
                                  and "share one campaign line" in t for t in pages))
    check("the goal is the line's, never three times it",
          "149,000 booked" in whole and "447,000" not in whole
          and "One campaign line serving 3 stores" in texts[0])
    check("the wording stays inside the report's rules: viewed, never shopped; no credit",
          "shopped" not in whole.lower() and "not sales credited to the campaign" in whole)


def check_site_rows():
    print()
    print("== Stores and sites: one row per site, a tick each, nothing to type ==")
    import analyst_csv_import as csv_in
    import group_report as gr
    att, dlv = fx.one_line_attribution(), fx.one_line_delivery()
    visits, _pages = gr._sites(att)
    honda, ford, work = (fx.ONE_SITES[k] for k in ("QA-TEST Honda", "QA-TEST Ford",
                                                   "QA-TEST Ford Commercial"))
    first = acc.build_account(att, dlv)
    names = csv_in.dealer_by_site(fx.analyst_rows())
    check("the Analyst file names each site by the dealer its pages carry",
          names.get(honda) == "QA-TEST Honda" and names.get(ford) == "QA-TEST Ford", names)
    rows = acc.site_rows(first, visits, saved=False, analyst_names=names, account="QA-TEST Motors")
    by = {r["site"]: r for r in rows}
    check("no saved stores: one row per site found in the export",
          sorted(by) == sorted([honda, ford, work]) and len(rows) == 3, [r["site"] for r in rows])
    check("...each ticked, since each has 5% or more of the page views",
          all(r["use"] and r["share"] >= 0.05 and not r["note"] for r in rows),
          [(r["site"], r["use"], round(r["share"], 3)) for r in rows])
    check("a name guessed from the line's audience gives way to the Analyst file's dealer",
          first.stores[0].name == "Honda" and by[honda]["store"] == "QA-TEST Honda", by[honda])
    check("...named from the Analyst file, and with no file the account plus the site",
          by[ford]["store"] == "QA-TEST Ford"
          and {r["site"]: r["store"] for r in acc.site_rows(first, visits, account="QA-TEST Motors")}[ford]
          == f"QA-TEST Motors ({ford})")
    small = dict(visits)
    small["qa-test-parts.example"] = 3
    low = {r["site"]: r for r in acc.site_rows(first, small, account="QA-TEST Motors")}
    check("a site under 5% of the page views is a row, unticked",
          low["qa-test-parts.example"]["use"] is False and low[ford]["use"] is True)
    working = acc.apply_site_rows(first.profile, rows, "QA-TEST Motors")
    g = acc.build_account(att, dlv, profile=working)
    check("the ticked rows are the stores: three stores on the account's one line, no site "
          "left over",
          len(g.stores) == 3 and not g.unassigned_sites
          and all(ids == [fx.ONE_LINE] for ids in g.account["store_lines"].values()),
          ([s.name for s in g.stores], g.unassigned_sites))
    unticked = [dict(r, use=(r["site"] != work)) for r in rows]
    w2 = acc.apply_site_rows(first.profile, unticked, "QA-TEST Motors")
    g2 = acc.build_account(att, dlv, profile=w2)
    check("an unticked row is not a store, is not placed with one, and raises no review line",
          len(g2.stores) == 2 and work not in [d for st_ in g2.stores for d in st_.sites]
          and w2["sites"][work] == gr.IGNORED_SITE and not g2.unassigned_sites
          and not any(c["kind"] == "site_no_store" for c in g2.checks),
          ([s.sites for s in g2.stores], g2.unassigned_sites))
    part = [dict(r, part_of=("QA-TEST Ford" if r["site"] == work else "")) for r in rows]
    w3 = acc.apply_site_rows(first.profile, part, "QA-TEST Motors")
    g3 = acc.build_account(att, dlv, profile=w3)
    fords = next(s for s in g3.stores if s.name == "QA-TEST Ford")
    check("\"Part of\" puts a site with another row's store; nothing merges without it",
          len(g3.stores) == 2 and sorted(fords.sites) == sorted([ford, work]), fords.sites)

    saved = gr.confirm_profile(w2)                  # two stores saved; the third site left out
    again = acc.build_account(att, dlv, profile=saved)
    more = dict(visits)
    more["qa-test-new.example"] = 400
    rows2 = acc.site_rows(again, more, saved=True, analyst_names=names, account="QA-TEST Motors")
    by2 = {r["site"]: r for r in rows2}
    check("saved stores come back exactly as saved, ticked",
          [s.name for s in again.stores] == [s.name for s in g2.stores]
          and all(by2[d]["use"] for st_ in again.stores for d in st_.sites))
    check("a site found since is an unticked row marked new, whatever its page views",
          by2["qa-test-new.example"]["use"] is False
          and by2["qa-test-new.example"]["note"] == acc.NEW_SITE_NOTE
          and by2["qa-test-new.example"]["share"] > 0.05, by2["qa-test-new.example"])
    check("a site left out before stays unticked and is not new again",
          by2[work]["use"] is False and by2[work]["note"] == "")
    untouched = acc.build_account(att, dlv, profile=acc.apply_site_rows(again.profile, rows2,
                                                                        "QA-TEST Motors"))
    check("nothing is added to a saved account's report unless the rep ticks it",
          [(s.name, sorted(s.sites)) for s in untouched.stores]
          == [(s.name, sorted(s.sites)) for s in again.stores])
    multi = acc.build_account(fx.attribution(), fx.delivery())
    mv, _p = gr._sites(fx.attribution())
    mrows = acc.site_rows(multi, mv, account="QA-TEST Motors")
    check("a store that is its own campaign line stays ticked whatever its site carries",
          all(r["use"] for r in mrows if r["_id"]) and len([r for r in mrows if r["_id"]]) >= len(multi.stores),
          [(r["store"], r["use"]) for r in mrows])
    same = acc.build_account(fx.attribution(), fx.delivery(),
                             profile=acc.apply_site_rows(multi.profile, mrows, multi.name))
    check("...and laying the untouched rows back changes no store",
          [sorted(s.sites) for s in same.stores if s.sites]
          == [sorted(s.sites) for s in multi.stores if s.sites]
          and same.account["store_lines"] == multi.account["store_lines"],
          (same.account["store_lines"], multi.account["store_lines"]))


def check_audience_mismatch():
    print()
    print("== Audience mismatch: a store whose make has no audience while another make does ==")
    check("a store's make is read from its name, else its site",
          acc.store_make("QA-TEST Honda") == "Honda"
          and acc.store_make("QA-TEST Motors (qa-test-ford.example)", ["qa-test-ford.example"]) == "Ford"
          and acc.store_make("QA-TEST Land Rover") == "Land Rover")
    check("a commercial, truck or used-only site has no make; a name with two makes gives both",
          acc.store_make("QA-TEST Ford Commercial") == ""
          and acc.store_make("QA-TEST Ford", ["qa-worktrucks.example"]) == ""
          and acc.store_make("QA-TEST Used Cars") == ""
          and acc.store_makes("QA-TEST Ford Lincoln") == ["Ford", "Lincoln"]
          and acc.store_makes("QA-TEST Lincoln Ford") == ["Lincoln", "Ford"]
          and acc.store_makes("QA-TEST Stratford") == [])
    multi = acc.build_account(fx.attribution(), fx.delivery())
    have = acc.make_audiences(multi.account["lines"])
    found = acc.audience_mismatches(multi)
    makes = {s.name: acc.store_make(s.name, s.sites) for s in multi.stores}
    check("the makes with a make audience come from the delivery export's segment names",
          have and all(isinstance(m, str) for m in have), have)
    check("a store is a mismatch exactly when its make has no audience and another make does",
          {m["store"] for m in found} == {n for n, mk in makes.items() if mk and mk not in have}
          and all(m["make"] not in have for m in found), (found, makes, have))
    if found:
        line = acc.mismatch_review_line(found[0])
        check("the review line names the store, its make and the makes that do have an audience",
              found[0]["store"] in line and f"{found[0]['make']} shoppers" in line
              and f"{have[0]} shoppers" in line, line)
        check("the next step, only when ticked, reads \"Add an audience for <make> shoppers\"",
              acc.mismatch_next_step(found[0]["make"]) == f"Add an audience for {found[0]['make']} shoppers")
    att, dlv = fx.one_line_attribution(), fx.one_line_delivery()
    first = acc.build_account(att, dlv)
    import group_report as gr
    visits, _p = gr._sites(att)
    import analyst_csv_import as csv_in
    rows = acc.site_rows(first, visits, analyst_names=csv_in.dealer_by_site(fx.analyst_rows()),
                         account="QA-TEST Motors")
    g = acc.build_account(att, dlv, profile=acc.apply_site_rows(first.profile, rows, "QA-TEST Motors"))
    one = acc.audience_mismatches(g)
    check("one Honda line serving a Honda store, a Ford store and a commercial site: only the "
          "Ford store is a mismatch",
          [(m["store"], m["make"]) for m in one] == [("QA-TEST Ford", "Ford")], one)
    off = [dict(r, use=(r["store"] != "QA-TEST Ford")) for r in rows]
    g_off = acc.build_account(att, dlv, profile=acc.apply_site_rows(first.profile, off, "QA-TEST Motors"))
    check("an unticked store is never a mismatch", acc.audience_mismatches(g_off) == [])
    # A store named for two makes is checked against both.
    def renamed(new_name):
        out = acc.build_account(att, dlv, profile=acc.apply_site_rows(
            first.profile, [dict(r, store=(new_name if r["store"] == "QA-TEST Ford" else r["store"]))
                            for r in rows], "QA-TEST Motors"))
        return [(m["store"], m["make"]) for m in acc.audience_mismatches(out)]
    check("two makes, one with an audience: no mismatch",
          renamed("QA-TEST Ford Honda") == [], renamed("QA-TEST Ford Honda"))
    both_missing = renamed("QA-TEST Ford Lincoln")
    check("two makes, neither with an audience: one mismatch naming both",
          both_missing == [("QA-TEST Ford Lincoln", "Ford and Lincoln")]
          and acc.mismatch_next_step(both_missing[0][1])
          == "Add an audience for Ford and Lincoln shoppers", both_missing)
    no_make = acc.build_account(att, dlv)
    for line in no_make.account["lines"].values():
        line.segments = ["HH Income 75K Plus"]
    check("an account with no make audience at all has nothing to be mismatched with",
          acc.audience_mismatches(no_make) == [])


def check_service():
    print()
    print("== Service and parts pages ==")
    import group_story as story
    import service_pages as sp
    site = "https://www.qa-test-store.test"
    kinds = {
        "/service/schedule-service.htm": sp.SCHEDULING,
        "/serviceappmt.aspx": sp.SCHEDULING,
        "/quicklaneappmt.html": sp.SCHEDULING,
        "/serviceapptform.html": sp.SCHEDULING,
        "/service-appointment.htm": sp.SCHEDULING,
        "/service-parts-specials.html": sp.SPECIALS,
        "/offerdetails-service--parts-qa-spring-service-special-100": sp.SPECIALS,
        "/service-and-parts-center.htm": sp.PARTS,
        "/orderparts.aspx": sp.PARTS,
        "/service.html": sp.CENTER,
        "/quick-lane.html": sp.CENTER,
        "/oil-change-advice.html": sp.CENTER,
        "/new-tires": sp.CENTER,
        "/auto-repair-qa-town": sp.CENTER,
        "/offerdetails-oem-qa-town-mobile-service-200": sp.CENTER,
        "/ford-accessories.aspx": None,
        "/blog/category/battery": None,
        "/entire-inventory/index.htm": None,
        "/service-appointment-thank-you.htm": None,
        "/new/Ford/2026-Ford-F-150-service-body-1FTFW1E50NFA00001.htm": None,
        "/": None,
    }
    got = {path: sp.service_kind(site + path) for path in kinds}
    check("a page's kind is read from its address: scheduling (with the appmt forms), "
          "specials, parts, service center; never a vehicle, a blog, a thank-you page or "
          "accessories", got == kinds, {k: v for k, v in got.items() if v != kinds[k]})
    check("a service special is a service page, not an offer; other pages keep their type",
          sp.category(site + "/service-parts-specials.html") == "Service"
          and sp.category(site + "/new-specials.html") == "Incentives/Offers"
          and sp.category(site + "/") != "Service")

    g = acc.build_account(fx.attribution(), fx.delivery(), modeled=fx.modeled())
    facts = story.service(g)
    check("the stores together: 212 service and parts page views, 126 on scheduling pages, "
          "48 service center, 20 specials, 18 parts",
          facts and facts["total"] == {"scheduling": 126, "center": 48, "specials": 20,
                                       "parts": 18, "total": 212}, facts and facts["total"])
    check("a row a store, most service views first, each adding up to its own total",
          [r["total"] for r in facts["rows"]] == [56, 54, 52, 50]
          and all(r["total"] == sum(r[k] for k in sp.KINDS) for r in facts["rows"]),
          facts["rows"])
    check("the sentence counts scheduling page views",
          facts["sentence"].startswith("126 of the 212 service and parts page views were on "
                                       "scheduling pages"), facts["sentence"])
    views = story.page_types(g, story.store_site_list(g), rest_label="Other", only=("Service",))
    check("the page-type table's service row is the same total",
          views[0][0]["views"] == 212 and views[0][0]["label"] == "Service and parts", views[0])
    row = next(r for r in story.scoreboard(g)["rows"])
    store_facts = story.store_facts(g, row, None)
    check("a store's facts carry its own service views by kind",
          store_facts["service"]["total"] == store_facts["service_views"]
          and store_facts["service"]["scheduling"] >= 30, store_facts["service"])
    plain = acc.build_account(fx.attribution(), fx.delivery())
    plain.site_pages = {d: {u: v for u, v in pages.items() if "service" not in u
                            and "parts" not in u} for d, pages in plain.site_pages.items()}
    check("no service pages, no Service slide", story.service(plain) is None)

    template = REPO / "REPORT_MASTER_v0_19.pptx"
    if not template.exists():
        print("  SKIP  REPORT_MASTER_v0_19.pptx not present")
        return
    import group_report_slides as slides
    import package_check
    import slide_map
    from pptx import Presentation
    out = TMP / "account_service.pptx"
    slides.build_group_deck(str(template), g, fx.attribution(), fx.delivery(), str(out),
                            report_title="Campaign Review", whats_next=None,
                            lead_with=story.LEAD_PAGE_VIEWS)
    check("the deck is a sound package", not package_check.check_package(str(out)))
    prs = Presentation(str(out))
    keys = [slide_map.notes_key(sl) for sl in prs.slides]
    check("the Service slide follows the scorecard",
          slides.SERVICE_KEY in keys
          and keys.index(slides.SERVICE_KEY) > keys.index(slides.SCOREBOARD_KEY)
          and keys.index(slides.SERVICE_KEY) < keys.index(slides.STORE_KEY), keys)
    slide = prs.slides[keys.index(slides.SERVICE_KEY)]
    table = next(sh.table for sh in slide.shapes if getattr(sh, "has_table", False)
                 and sh.has_table)
    cells = [[c.text for c in r.cells] for r in table.rows]
    check("its table is a row a store by kind of page, then the stores together",
          cells[0] == ["Store", "Service and parts", "Scheduling", "Service center", "Specials",
                       "Parts"]
          and cells[-1] == ["All four stores", "212", "126", "48", "20", "18"]
          and len(cells) == 6, cells)
    text = " | ".join(sh.text_frame.text for sh in slide.shapes if sh.has_text_frame)
    check("its tiles give the total and each kind",
          all(label in text for label in ("Service and parts page views", "On scheduling pages",
                                          "On service center and repair pages",
                                          "On service and parts specials", "On parts pages")),
          text[:300])
    card = prs.slides[keys.index(slides.SCOREBOARD_KEY)]
    card_text = " | ".join(sh.text_frame.text for sh in card.shapes if sh.has_text_frame)
    check("the scorecard draws page views by store as a chart",
          "page views by store" in card_text.lower()
          and any(sh.shape_type == 13 for sh in card.shapes))
    pages = [" | ".join(sh.text_frame.text for sh in sl.shapes if sh.has_text_frame)
             for sl, k in zip(prs.slides, keys) if k == slides.STORE_KEY]
    check("each store's page has a service tile with its scheduling count",
          len(pages) == 4 and all("Service views · 3" in t and "scheduling" in t for t in pages),
          [t[:200] for t in pages])
    check("a store on its own line is never labelled as sharing a line",
          not any("shared line" in t for t in pages))


def _spot_exports():
    """The four-store fixture with two creatives (a main spot all year, a
    service spot in November), a November export and a retargeting export."""
    import account_service as svc  # noqa: F401
    main_spot, service_spot = "QATESTMAIN0626_30", "QATESTSERVICE1026"
    att, dlv = fx.attribution(), fx.delivery()
    att.by_creative = [fx._row(main_spot, 2000000, 130000), fx._row(service_spot, 100000, 8000)]
    dlv.creative_flights = (
        [{"name": main_spot, "start": date(2026, m, 1), "end": date(2026, m, 28),
          "impressions": 200000, "vcr": 0.98} for m in (5, 6, 7, 8, 9, 10, 11)]
        + [{"name": service_spot, "start": date(2026, 11, 1), "end": date(2026, 11, 30),
            "impressions": 100000, "vcr": 0.98}])
    latest = fx.attribution()
    latest.by_creative = [fx._row(main_spot, 200000, 18000), fx._row(service_spot, 100000, 8000)]
    latest.flight_start, latest.flight_end = date(2026, 11, 2), date(2026, 11, 30)
    latest.by_url = {u: 2 for u in fx.pages() if "schedule-service" in u}
    launch = "https://www.qa-test.test/?utm_campaign=launch_11.4.26"
    ott = ai.OTTRetargetingExport(
        source_name="synthetic", impressions=700000, clicks=1700, ctr=1700 / 700000,
        by_creative=[
            ai.OTTCreativeRow(main_spot + ".mp4", "https://www.qa-test.test/?utm_campaign=first",
                              "", 500000, 1000, 0.002),
            ai.OTTCreativeRow(main_spot, launch, "", 100000, 300, 0.003),
            ai.OTTCreativeRow(service_spot, launch, "", 100000, 400, 0.004)],
        daily=[(date(2026, m, 15), 100000, clicks)
               for m, clicks in ((5, 150), (6, 200), (7, 200), (8, 200), (9, 100), (10, 150),
                                 (11, 700))])
    return att, dlv, ott, latest, main_spot, service_spot


def check_service_spot():
    print()
    print("== The service spot and retargeting ==")
    import account_service as svc
    import group_story as story
    att, dlv, ott, latest, main_spot, service_spot = _spot_exports()
    check("the creatives a rep can tick are the export's own, most impressions first",
          svc.creative_names(att) == [main_spot, service_spot])
    check("no creative is a service spot until one is ticked",
          svc.spot_facts(att, dlv, ott, []) is None
          and acc.build_account(att, dlv, ott).account["service_spot"] is None)
    alone = svc.spot_facts(att, dlv, ott, [service_spot])
    check("without a latest-month export the spot's figures stand alone, with its dates: "
          "nothing ran in exactly its months",
          alone["impressions"] == 100000 and near(alone["rate"], 0.08)
          and alone["compare"] == [] and (alone["start"], alone["end"])
          == (date(2026, 11, 1), date(2026, 11, 30)) and not alone["latest"], alone)
    check("its sentence gives its own rate and no comparison",
          svc.spot_sentence(alone) == "The service spot ran in November and drew site visits at "
                                      "an attributed rate of 8.00%.", svc.spot_sentence(alone))
    both = svc.spot_facts(att, dlv, ott, [service_spot], latest)
    check("with the latest-month export it is set beside the other spot in that month",
          [(r["label"], r["impressions"], round(r["rate"], 4)) for r in both["compare"]]
          == [("Service spot", 100000, 0.08), ("Main campaign spot", 200000, 0.09)]
          and both["compare_period"] == "November" and both["latest"], both["compare"])
    check("never against the campaign-to-date rate (6.50% for the main spot all year)",
          "6.50" not in svc.spot_sentence(both) and "9.00%" in svc.spot_sentence(both),
          svc.spot_sentence(both))
    rt = both["retargeting"]
    check("its retargeting click rate, beside the ad that launched with it",
          near(rt["ctr"], 0.004) and [(r["label"], r["impressions"]) for r in rt["compare"]]
          == [("Service spot", 100000), ("Main campaign spot", 100000)], rt)
    same = svc.spot_facts(att, dlv, ott, [main_spot.lower() + ".mp4"])
    check("a creative is matched whatever its case or file extension",
          same is not None and same["impressions"] == 2000000)
    other = fx.one_line_attribution()
    check("a latest-month export from another advertiser is not the same advertiser's",
          svc.same_advertiser(att, latest) and not svc.same_advertiser(att, other))

    facts = svc.retargeting(ott, [service_spot])
    check("retargeting: impressions, clicks and click rate, by month and by spot",
          facts["impressions"] == 700000 and facts["clicks"] == 1700
          and [m["clicks"] for m in facts["months"]] == [150, 200, 200, 200, 100, 150, 700]
          and [(r["label"], r["impressions"], r["clicks"]) for r in facts["creatives"]]
          == [("Main campaign spot", 600000, 1300), ("Service spot", 100000, 400)],
          facts["creatives"])
    check("its sentence names the best month",
          facts["sentence"] == "November had the highest click rate of the campaign, 0.70%.",
          facts["sentence"])
    check("no retargeting export, no section", svc.retargeting(None) is None)

    first = acc.build_account(att, dlv, ott)
    profile = dict(first.profile, service_spots=[service_spot])
    g = acc.build_account(att, dlv, ott, profile=profile, latest=latest)
    service = story.service(g)
    check("the build carries the spot, and each store's service views in the latest month",
          g.account["service_spot"]["latest"] and service["latest_label"] == "November"
          and [r["latest"] for r in service["rows"]] == [2, 2, 2, 2], service["rows"])

    template = REPO / "REPORT_MASTER_v0_19.pptx"
    if not template.exists():
        print("  SKIP  REPORT_MASTER_v0_19.pptx not present")
        return
    import group_report_slides as slides
    import package_check
    import slide_map
    from pptx import Presentation
    out = TMP / "account_spot.pptx"
    slides.build_group_deck(str(template), g, att, dlv, str(out), report_title="Campaign Review",
                            whats_next=None, lead_with=story.LEAD_PAGE_VIEWS)
    check("the deck is a sound package", not package_check.check_package(str(out)))
    prs = Presentation(str(out))
    keys = [slide_map.notes_key(sl) for sl in prs.slides]

    def text_of(key):
        parts = []
        for shape in prs.slides[keys.index(key)].shapes:
            if shape.has_text_frame:
                parts.append(shape.text_frame.text)
            if getattr(shape, "has_table", False) and shape.has_table:
                parts += [c.text for r in shape.table.rows for c in r.cells]
        return " | ".join(parts)

    page = text_of(slides.SERVICE_KEY)
    check("the Service slide gives the spot's impressions, rate and retargeting click rate",
          all(t in page for t in ("100,000", "8.00%", "0.40%", "Service spot impressions",
                                  "Service spot retargeting click rate", "In November")),
          page[:500])
    check("and the other spot for the same month only",
          "9.00%" in page and "6.50%" not in page and "Main campaign spot" in page)
    check("no creative code reaches the deck",
          not any(code in text_of(k) for code in (main_spot, service_spot)
                  for k in (slides.SERVICE_KEY, slides.RETARGETING_KEY)))
    check("the retargeting slide follows the delivery recap",
          slides.RETARGETING_KEY in keys
          and keys.index(slides.RETARGETING_KEY) == keys.index("report:delivery_recap") + 1,
          keys)
    rt_page = text_of(slides.RETARGETING_KEY)
    check("it gives impressions, clicks, the click rate and the spots",
          all(t in rt_page for t in ("700,000", "1,700", "0.24%", "Clicks to the site",
                                     "Service spot", "November had the highest click rate")),
          rt_page[:400])
    plain = TMP / "account_plain.pptx"
    slides.build_group_deck(str(template), acc.build_account(fx.attribution(), fx.delivery()),
                            fx.attribution(), fx.delivery(), str(plain),
                            report_title="Campaign Review", whats_next=None)
    check("without a retargeting export there is no retargeting slide",
          slides.RETARGETING_KEY not in [slide_map.notes_key(sl)
                                         for sl in Presentation(str(plain)).slides])


def check_zip_tiers():
    print()
    print("== Store ZIP pages: tiers, short lists, new ZIP codes ==")
    import store_zip_tiers as zt
    check("the page starts in the third month of the store's own line",
          zt.campaign_month(date(2026, 5, 7), date(2026, 6, 30)) == 2
          and zt.campaign_month(date(2026, 5, 7), date(2026, 7, 31)) == 3
          and zt.campaign_month(None, date(2026, 7, 31)) is None)
    # Twelve ZIP codes: rates 1% to 12%; the median is 6.5%.
    zips = [f"200{n:02d}" for n in range(1, 13)]
    rows = [{"zip": z, "impressions": 10000, "attributed": 100 * (i + 1)}
            for i, z in enumerate(zips)]
    rows.append({"zip": "20099", "impressions": 10000, "attributed": 900})      # another line's
    rows.append({"zip": "20098", "impressions": 100, "attributed": 50})         # too little
    sales = {"20001": 10, "20002": 2, "20007": 3, "20012": 5, "20099": 30, "20097": 3,
             "20050": 40, "20098": 4}
    facts = zt.zip_page(zips + ["20098"], rows, sales, home_zip="20003",
                        new_zips=["20099", "20097"])
    tier = {r["zip"]: (r["tier"], r["why"]) for r in facts["rows"]}
    check("A tier: at or above the median rate, the store's own ZIP code, or 5% of its "
          "in-list sales",
          facts["mode"] == "tiers" and tier["20010"] == ("A", "rate")
          and tier["20003"] == ("A", "home") and tier["20001"] == ("A", "sales")
          and tier["20002"] == ("A", "sales") and tier["20004"] == ("B", ""), tier)
    check("three ZIP codes below the median would be a B tier of three, so the two lowest "
          "that are A on rate alone join it",
          tier["20008"] == ("B", "") and tier["20009"] == ("B", "")
          and facts["a"]["count"] == 7 and facts["b"]["count"] == 5, tier)
    check("a ZIP code with fewer than 500 impressions is left off and counted",
          facts["unrated"] == ["20098"] and "20098" not in tier)
    check("a tier's rate is its ZIP codes' impressions together, not an average of rates",
          near(facts["b"]["rate"], (400 + 500 + 600 + 800 + 900) / 50000), facts["b"])
    check("rows run largest sales first",
          [r["zip"] for r in facts["rows"]][:3] == ["20001", "20012", "20007"])
    new = {r["zip"]: r for r in facts["new"]}
    check("a new ZIP code among the store's five largest by sales is A, the others B",
          new["20099"]["tier"] == "A" and new["20097"]["tier"] == "B", new)
    check("a new ZIP code's rate is the other lines' response there, or none",
          near(new["20099"]["rate"], 0.09) and new["20097"]["rate"] is None)
    check("sales shares are of all the store's sales, today and with the additions",
          near(facts["sales_today"], 24 / 97) and near(facts["sales_with_new"], 57 / 97),
          (facts["sales_today"], facts["sales_with_new"]))
    lifted = zt.zip_page(zips, rows, sales, home_zip="20003", factor=1.1)
    check("every rate carries the period's modeled lift",
          near(next(r["rate"] for r in lifted["rows"] if r["zip"] == "20012"), 0.132))

    # No tier under five: the B tier takes the A tier's lowest rate-only ZIP codes.
    heavy = {z: 10 for z in zips[:4]}                    # four low-rate ZIPs are A on sales
    short = zt.zip_page(zips, rows, heavy, home_zip="20005")
    tier = {r["zip"]: (r["tier"], r["why"]) for r in short["rows"]}
    check("a short B tier takes the lowest-rate ZIP codes that are A on rate alone",
          short["b"]["count"] == 5 and tier["20006"][0] == "B"
          and [tier[z][0] for z in ("20007", "20008", "20009", "20010")] == ["B"] * 4
          and tier["20011"] == ("A", "rate"), tier)
    check("never the store's own ZIP code, never one that is A for its sales",
          tier["20005"] == ("A", "home") and all(tier[z] == ("A", "sales") for z in zips[:4]))

    few = zt.zip_page(zips[:5], rows, sales, home_zip="20003", new_zips=["20099"])
    check("fewer than ten ZIP codes: no tiers, today's list and the ZIP codes to add",
          few["mode"] == "list" and "a" not in few and few["new"][0]["tier"] == ""
          and all(r["tier"] == "" for r in few["rows"]))
    check("a store with no rated ZIP code in its list has no page",
          zt.zip_page(["20098"], rows, sales) is None)

    points = {"20099": (38.9, -77.0), "20097": (38.9, -77.1), "20050": (40.5, -77.0),
              "20098": (38.9, -77.0), "20001": (38.9, -77.0)}

    def miles(a, b):
        return (abs(a[0] - b[0]) + abs(a[1] - b[1])) * 60

    suggested = zt.suggest_new(zips, sales, (38.9, -77.0), points, miles)
    check("suggested: outside the list, within 12 miles, 1.5% or more of sales, largest first",
          suggested == ["20099", "20098", "20097"], suggested)
    check("no suggestion without sales or without where the store is",
          zt.suggest_new(zips, {}, (38.9, -77.0), points, miles) == []
          and zt.suggest_new(zips, sales, None, points, miles) == [])

    # Sister stores: one account's stores never reach for the same ZIP code.
    account = {
        "a": {"zips": zips, "sales": sales, "center": (38.9, -77.0)},
        "b": {"zips": ["20099"], "sales": {"20099": 5, "20097": 50, "20098": 9, "20001": 3},
              "center": (38.9, -77.1)}}
    shared = zt.suggest_for_account(account, points, miles)
    check("a ZIP code on a sister store's list is never suggested to another store",
          "20099" not in shared["a"] and "20001" not in shared["b"], shared)
    check("a ZIP code that qualifies for two stores goes only to the nearer one",
          shared == {"a": ["20098"], "b": ["20097"]}, shared)
    check("one store alone gets the same suggestion as before",
          zt.suggest_for_account({"a": account["a"]}, points, miles)
          == {"a": ["20099", "20098", "20097"]})
    account["a"]["makes"], account["b"]["makes"] = ["Ford"], ["Lincoln"]
    apart = zt.suggest_for_account(account, points, miles)
    check("stores of different makes are not sisters: each keeps its own suggestion",
          apart == {"a": ["20099", "20098", "20097"], "b": ["20097", "20098", "20001"]}, apart)
    account["b"]["makes"] = ["Ford", "Lincoln"]
    check("a make in common makes them sisters again",
          zt.suggest_for_account(account, points, miles) == shared)

    # The build and the deck.
    import polk_zip_sales as pz
    att = fx.attribution()
    dc = [f"200{n:02d}" for n in (1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 15)]
    att.by_zip = [fx._row(z, 20000, 600 + 150 * i) for i, z in enumerate(dc)]
    att.by_zip += [fx._row("20016", 20000, 1800), fx._row("20017", 20000, 1000)]
    first = acc.build_account(att, fx.delivery(), modeled=fx.modeled())
    by_line = store_by_line(first)
    north, south = by_line[fx.NORTH], by_line[fx.SOUTH]
    polk = {north: pz.PolkZipSales(dealer="QA-TEST North", sales={
                "20001": 30, "20002": 5, "20016": 25, "20017": 4, "20020": 1, "21201": 60}),
            south: pz.PolkZipSales(dealer="QA-TEST South", sales={"20001": 9, "20018": 6})}
    g = acc.build_account(att, fx.delivery(), modeled=fx.modeled(),
                          store_zips={north: dc, south: dc[:4]}, polk=polk,
                          store_points={north: {"zip": "20005"}, south: {"zip": "20001"}})
    pages = g.account["zip_pages"]
    check("a store with ten or more ZIP codes gets tiers; a short list gets the two tables",
          pages[north]["mode"] == "tiers" and pages[south]["mode"] == "list",
          {k: v["mode"] for k, v in pages.items()})
    check("the suggestion is the store's nearby sales outside its list (a ZIP code far away, "
          "or with little of its sales, is not suggested)",
          pages[north]["suggested"] == ["20016", "20017"]
          and [r["zip"] for r in pages[north]["new"]] == ["20016", "20017"],
          pages[north]["suggested"])
    picked = acc.build_account(att, fx.delivery(), modeled=fx.modeled(),
                               store_zips={north: dc}, polk=polk,
                               store_points={north: {"zip": "20005"}},
                               new_zips={north: ["20017"]})
    check("the rep's own picks replace the suggestion, which is kept beside them",
          [r["zip"] for r in picked.account["zip_pages"][north]["new"]] == ["20017"]
          and picked.account["zip_pages"][north]["suggested"] == ["20016", "20017"])
    check("a store with no ZIP list has no ZIP page",
          set(pages) == {north, south})
    early = acc.build_account(fx.one_line_attribution(), fx.one_line_delivery())
    one = acc.build_account(fx.one_line_attribution(), fx.one_line_delivery(),
                            store_zips={early.stores[0].store_id: dc})
    check("no ZIP page in a line's first month", one.account["zip_pages"] == {})

    template = REPO / "REPORT_MASTER_v0_19.pptx"
    if not template.exists():
        print("  SKIP  REPORT_MASTER_v0_19.pptx not present")
        return
    import group_report_slides as slides
    import group_story as story
    import package_check
    import slide_map
    from pptx import Presentation
    out = TMP / "account_tiers.pptx"
    slides.build_group_deck(str(template), g, att, fx.delivery(), str(out),
                            report_title="Campaign Review", whats_next=None,
                            lead_with=story.LEAD_PAGE_VIEWS)
    check("the deck is a sound package", not package_check.check_package(str(out)))
    prs = Presentation(str(out))
    keys = [slide_map.notes_key(sl) for sl in prs.slides]
    names = {s.store_id: s.name for s in g.stores}

    def page_text(store_id):
        for sl, key in zip(prs.slides, keys):
            if key != slides.STORE_ZIP_KEY:
                continue
            parts = []
            for shape in sl.shapes:
                if shape.has_text_frame:
                    parts.append(shape.text_frame.text)
                if getattr(shape, "has_table", False) and shape.has_table:
                    parts += [c.text for r in shape.table.rows for c in r.cells]
            text = " | ".join(parts)
            if text.startswith(names[store_id]) or f"{names[store_id]}:" in text:
                return text, sl
        return "", None

    text, slide = page_text(north)
    check("each store's ZIP page follows its own page",
          keys.count(slides.STORE_ZIP_KEY) == 2
          and all(keys[i - 1] == slides.STORE_KEY for i, k in enumerate(keys)
                  if k == slides.STORE_ZIP_KEY), keys)
    check("the tiers page: A and B tiles, both tables, the new ZIP codes marked",
          all(t in text for t in ("ZIP Code Tiers", "A tier rate", "B tier rate",
                                  "PROPOSED A TIER".title().replace("A Tier", "A tier"),
                                  "New ZIP codes", "New", "†"))
          or all(t in text for t in ("ZIP Code Tiers", "A tier rate", "B tier rate",
                                     "New ZIP codes", "†")), text[:500])
    check("its footnote says the response is the whole account's and the sales are not tied "
          "to the campaign",
          "every campaign in the account" in text and "not tied to the campaign" in text)
    check("the map is drawn", slide is not None
          and any(sh.shape_type == 13 for sh in slide.shapes))
    text, _slide = page_text(south)
    check("the short-list page: today's ZIP codes and the ZIP codes to add, no tiers",
          "ZIP codes today".lower() in text.lower() and "ZIP codes to add".lower() in text.lower()
          and "tier" not in text.lower() and "Of new-vehicle" in text, text[:500])


def check_audiences_and_widen():
    print()
    print("== Audiences to test, and the widen nudge ==")
    import csv
    import audience_tests as aud
    import group_story as story
    rows = list(csv.DictReader(open(aud.PATH, encoding="utf-8")))
    known = {r["segment"] for r in csv.DictReader(
        open(REPO / "audience_segment_tags.csv", encoding="utf-8"))}
    check("every suggestion's segment is a real catalog segment, none of them custom",
          rows and all(r["segment"] in known and not r["segment"].upper().startswith("CUSTOM")
                       for r in rows), [r["segment"] for r in rows if r["segment"] not in known])
    check("the kinds are conquest, body style and lifecycle; lifecycle only on the any-make row",
          {r["kind"] for r in rows} == {"conquest", "body style", "lifecycle"}
          and all(r["make"] == "*" for r in rows if r["kind"] == "lifecycle"))
    labels = " ".join(r["label"].lower() for r in rows)
    check("no travel, lifestyle or outdoor audience, and none of the three removed labels",
          not any(w in labels for w in ("outdoor", "travel", "famil", "minivan", "performance",
                                        "luxury shoppers", "gm brand", "tesla")))
    check("a Kia store: two conquest makes, then its first body style",
          aud.for_makes(["Kia"]) == ["Hyundai shoppers", "Toyota shoppers", "SUV shoppers"],
          aud.for_makes(["Kia"]))
    check("a Lincoln store: two conquest makes, then luxury vehicle shoppers",
          aud.for_makes(["Lincoln"])
          == ["Cadillac shoppers", "Lexus shoppers", "Luxury vehicle shoppers"],
          aud.for_makes(["Lincoln"]))
    check("a store already running the SUV segment gets its next body style instead",
          aud.for_makes(["Kia"], ["AUTO Body Style SUV Intender"])
          == ["Hyundai shoppers", "Toyota shoppers", "Electric vehicle shoppers"])
    check("a segment that only sounds alike does not count as running: a campaign on AFIRST "
          "Luxury Shoppers still gets Luxury vehicle shoppers",
          aud.for_makes(["Lincoln"], ["AFIRST Luxury Shoppers"])
          == ["Cadillac shoppers", "Lexus shoppers", "Luxury vehicle shoppers"])
    check("a conquest the account runs on any line is skipped, its Expanded version too, and "
          "a stacked line is read segment by segment",
          aud.for_makes(["Kia"], ["HH Income 75K Plus, AUTO Make Hyundai Intenders Expanded"])
          == ["Toyota shoppers", "Honda shoppers", "SUV shoppers"],
          aud.for_makes(["Kia"], ["HH Income 75K Plus, AUTO Make Hyundai Intenders Expanded"]))
    check("the fallbacks appear only when fewer than three are left",
          aud.for_makes(["Buick"], ["AUTO Make RAM"])
          == ["Ford shoppers", "SUV shoppers", "Lease ending soon"]
          and "Lease ending soon" not in aud.for_makes(["Ford"]))
    check("a make the file does not list gets the any-make rows; no make, nothing",
          aud.for_makes(["Qa-Test-Make"])
          == ["SUV shoppers", "Lease ending soon", "New-vehicle shoppers"]
          and aud.for_makes([]) == [])
    check("a store that sells two makes is never offered its own make as a conquest",
          "Chevrolet shoppers" not in aud.for_makes(["Ford", "Chevrolet"])
          and "Ford shoppers" not in aud.for_makes(["Ford", "Chevrolet"]),
          aud.for_makes(["Ford", "Chevrolet"]))

    g = acc.build_account(fx.attribution(), fx.delivery(), modeled=fx.modeled())
    tests = g.account["audience_tests"]
    running = {seg for line in g.account["lines"].values() for seg in line.segments}
    check("the build gives each store at most three, none the account runs on any line",
          tests and all(len(v) <= 3 for v in tests.values())
          and not {aud.segment_key(r["segment"]) for r in rows
                   if r["label"] in {label for v in tests.values() for label in v}
                   and r["make"] != "*"} & aud.running_keys(running), tests)
    first = g.stores[0].store_id
    edited = acc.build_account(fx.attribution(), fx.delivery(), modeled=fx.modeled(),
                               profile=dict(g.profile, audience_tests={first: ["Hybrid vehicle shoppers"]}))
    cleared = acc.build_account(fx.attribution(), fx.delivery(), modeled=fx.modeled(),
                                profile=dict(g.profile, audience_tests={first: []}))
    check("the rep's own list wins, and an empty one clears the store's",
          edited.account["audience_tests"][first] == ["Hybrid vehicle shoppers"]
          and cleared.account["audience_tests"][first] == [])

    check("the widen nudge names the stores and never a number",
          story.widen_next(["QA-TEST North", "QA-TEST South"]).startswith(
              "Widen the geography and audiences for QA-TEST North and QA-TEST South")
          and not any(ch.isdigit() for ch in story.widen_next(["North"]) + story.WIDEN_STORE)
          and story.widen_next([]) == "")
    lines = story.whats_next(["Add the service spot."], widen=["QA-TEST North"])
    check("What's Next carries it once, after the rep's own lines",
          lines[0] == "Add the service spot." and sum("Widen" in line for line in lines) == 1
          and story.whats_next(["Widen it ourselves."], widen=["QA-TEST North"])
          == ["Widen it ourselves."], lines)
    g.account["frequency"] = {s.store_id: 6.2 for s in g.stores}
    high = [s.store_id for s in g.stores
            if g.account["frequency"][s.store_id] > acc.WIDEN_FREQUENCY]
    check("a store is nudged above five a month", len(high) == len(g.stores)
          and acc.WIDEN_FREQUENCY == 5.0)

    template = REPO / "REPORT_MASTER_v0_19.pptx"
    if not template.exists():
        print("  SKIP  REPORT_MASTER_v0_19.pptx not present")
        return
    import group_report_slides as slides
    import slide_map
    from pptx import Presentation
    att = fx.attribution()
    dc = [f"200{n:02d}" for n in (1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12, 15)]
    att.by_zip = [fx._row(z, 20000, 600 + 150 * i) for i, z in enumerate(dc)]
    built = acc.build_account(att, fx.delivery(), modeled=fx.modeled(),
                              store_zips={first: dc})
    built.account["widen"] = [first]
    out = TMP / "account_audiences.pptx"
    slides.build_group_deck(str(template), built, att, fx.delivery(), str(out),
                            report_title="Campaign Review",
                            whats_next=story.whats_next([], widen=[built.stores[0].name]),
                            lead_with=story.LEAD_PAGE_VIEWS)
    prs = Presentation(str(out))
    keys = [slide_map.notes_key(sl) for sl in prs.slides]
    texts = [" | ".join(sh.text_frame.text for sh in sl.shapes if sh.has_text_frame)
             for sl in prs.slides]
    zip_page = texts[keys.index(slides.STORE_ZIP_KEY)]
    wanted = built.account["audience_tests"][first]
    check("the store's ZIP page shows its audiences to test",
          "audiences to test" in zip_page.lower() and wanted
          and all(label in zip_page for label in wanted), (wanted, zip_page[-300:]))
    nudged = [t for k, t in zip(keys, texts) if k == slides.STORE_KEY and "Widen the geography" in t]
    check("only the nudged store's page carries the nudge, and What's Next names it",
          len(nudged) == 1 and any("Widen the geography and audiences for" in t
                                   for k, t in zip(keys, texts) if k == "report:takeaways"),
          len(nudged))
    # The delivery recap is the report template's own slide (its frequency
    # tile is every report's); nothing the account build writes names one.
    ours = " || ".join(t for k, t in zip(keys, texts) if k != "report:delivery_recap").lower()
    check("the nudge and the pages it sits on never state a frequency",
          "frequency" not in ours and "times a month" not in ours
          and "per household" not in ours)


def check_dynamic_ad():
    print()
    print("== The optional Dynamic Video Ads slide ==")
    import assembly
    import group_report_slides as slides
    import group_story as story
    import package_check
    import slide_map
    from pptx import Presentation
    template = REPO / "REPORT_MASTER_v0_19.pptx"
    master = REPO / assembly.MASTER_DECK_PATH
    if not (template.exists() and master.exists()):
        print("  SKIP  the report template or the master deck is not present")
        return
    g = acc.build_account(fx.attribution(), fx.delivery(), modeled=fx.modeled())

    def build(name, **kw):
        out = TMP / name
        warnings = slides.build_group_deck(str(template), g, fx.attribution(), fx.delivery(),
                                           str(out), report_title="Campaign Review",
                                           whats_next=None, lead_with=story.LEAD_PAGE_VIEWS, **kw)
        prs = Presentation(str(out))
        return out, warnings, prs, [slide_map.notes_key(sl) for sl in prs.slides]

    _out, _w, _prs, plain = build("account_no_dynamic.pptx")
    out, warnings, prs, keys = build("account_dynamic.pptx", dynamic_ad_from=str(master))
    at = keys.index("report:takeaways") + 1
    text = " ".join(sh.text_frame.text for sh in prs.slides[at].shapes if sh.has_text_frame)
    check("ticked, the master deck's Dynamic Video Ad slide follows What's Next",
          len(keys) == len(plain) + 1 and "Dynamic Video Ad" in text
          and keys[at + 1] == slides.STORE_KEY, (keys, text[:120]))
    check("the deck is still a sound package, with no warning",
          not package_check.check_package(str(out)) and not warnings, warnings)
    check("unticked, the deck is unchanged", "Dynamic Video Ad" not in " ".join(
        sh.text_frame.text for sl in _prs.slides for sh in sl.shapes if sh.has_text_frame))
    _out, warnings, _prs2, without = build("account_dynamic_missing.pptx",
                                           dynamic_ad_from=str(template))
    check("a master with no such slide adds nothing and says so on the console",
          len(without) == len(plain) and any("no dynamic_creative slide" in w for w in warnings),
          warnings)


def check_momentum():
    print()
    print("== Momentum, and the modeled footnote ==")
    g = acc.build_account(fx.attribution(), fx.delivery(), modeled=fx.modeled())
    facts = acc.momentum_facts(g)
    months = g.account["months"]
    check("a campaign to date with three or more months on air has a Momentum slide",
          facts is not None and facts["months"] == months and facts["off_air"]
          and facts["modeled"])
    split = acc.momentum(months)
    check("its tiles and sentence are the last three months against the months before them",
          facts["spans"] and near(facts["spans"][1][1], split["late"][2])
          and f"{split['late'][2] * 100:.1f}%" in facts["sentence"]
          and f"{split['early'][2] * 100:.1f}%" in facts["sentence"], facts["sentence"])
    check("the modeled footnote names the months and nothing else",
          acc.modeled_note(g) and acc.modeled_note(g).endswith("website response is modeled.")
          and acc.modeled_note(acc.build_account(fx.attribution(), fx.delivery())) == "",
          acc.modeled_note(g))
    one = acc.build_account(fx.one_line_attribution(), fx.one_line_delivery())
    check("a one-month report has no Momentum slide", acc.momentum_facts(one) is None)

    template = REPO / "REPORT_MASTER_v0_19.pptx"
    if not template.exists():
        print("  SKIP  REPORT_MASTER_v0_19.pptx not present")
        return
    import group_report_slides as slides
    import group_story as story
    import slide_map
    from pptx import Presentation
    out = TMP / "account_momentum.pptx"
    slides.build_group_deck(str(template), g, fx.attribution(), fx.delivery(), str(out),
                            report_title="Campaign Review", whats_next=None,
                            lead_with=story.LEAD_PAGE_VIEWS)
    prs = Presentation(str(out))
    keys = [slide_map.notes_key(sl) for sl in prs.slides]
    texts = [" | ".join(sh.text_frame.text for sh in sl.shapes if sh.has_text_frame)
             for sl in prs.slides]
    check("Momentum follows the campaign summary, with its chart",
          slides.MOMENTUM_KEY in keys
          and keys.index(slides.MOMENTUM_KEY) == keys.index(slides.SUMMARY_KEY) + 1
          and any(sh.shape_type == 13 for sh in prs.slides[keys.index(slides.MOMENTUM_KEY)].shapes),
          keys)
    note = acc.modeled_note(g)
    check("the modeled footnote is on the summary, Momentum, the scorecard and every store page",
          all(note in texts[keys.index(k)] for k in (slides.SUMMARY_KEY, slides.MOMENTUM_KEY,
                                                    slides.SCOREBOARD_KEY))
          and all(note in t for k, t in zip(keys, texts) if k == slides.STORE_KEY),
          [k for k, t in zip(keys, texts) if note not in t])
    whole = " || ".join(texts).lower()
    check("nothing else calls out the scaling", "scaled" not in whole and "lift" not in whole
          and "estimat" not in whole)


def main():
    check_lines()
    check_build()
    check_roster_and_profile()
    check_period()
    check_one_line()
    check_site_rows()
    check_audience_mismatch()
    check_service()
    check_service_spot()
    check_zip_tiers()
    check_audiences_and_widen()
    check_dynamic_ad()
    check_momentum()
    if failures:
        print(f"\n{len(failures)} FAILED:")
        for label in failures:
            print(f"  - {label}")
        sys.exit(1)
    print("\nAll account stores checks passed.")


if __name__ == "__main__":
    main()
