"""Group reports (2026-12): one report for a grouped advertiser, derived from
the export set alone. Synthetic data throughout (tests/group_report_fixture.py,
QA-TEST names); the real group's files are local only
(tests/test_group_report_real.py).

    python tests/test_group_report.py

What is held here:
  * stores, RFPIDs, the central pixel and each store's site come from the
    exports with no roster; a guess is a question for the rep, never a block
  * one store under two advertiser names is one store with a row per campaign
  * a campaign with no store-pixel attribution shows a dash, never 0%
  * the data checks go to the rep's review list and never into the deck
  * a roster's messy RFPIDs (whitespace, blanks, repeats, do-not-air rows)
    never raise
  * a saved profile is found by the RFPIDs and names an upload shares with it
  * the feature is off unless the GROUP_REPORTS flag is set, and a normal
    two-advertiser report is untouched when the rep unticks group mode
"""
import os
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
os.chdir(REPO)
os.environ["PROPOSAL_BUILDER_TEST_MODE"] = "1"
os.environ.setdefault("PROPOSAL_BUILDER_TODAY", "2026-12-04")
os.environ.pop("GROUP_REPORTS", None)

import openpyxl  # noqa: E402

import attribution_import as ai  # noqa: E402
import group_report as gr  # noqa: E402
import group_roster_import as gri  # noqa: E402
from group_report_fixture import (CENTRAL, G, GROUP_SITE, PERIOD, ROWS, STRAY_SITE, adv,  # noqa: E402
                                  delivery_for, retargeting_for, write_attribution)

TMP = Path(tempfile.mkdtemp(prefix="group_report_"))
TEMPLATE = REPO / "REPORT_MASTER_v0_19.pptx"
failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}" + (f"  -- {str(detail)[:400]}" if detail else ""))


ATTRIBUTION_PATH = write_attribution(TMP / "attribution.xlsx")
ATTRIBUTION = ai.parse_attribution_export(str(ATTRIBUTION_PATH))
DELIVERY = delivery_for()
OTT = retargeting_for()


def store_named(group, part):
    return next((s for s in group.stores if part in s.name), None)


# ---------------------------------------------------------------------------
def check_rfpid_cleaning():
    print("\n== RFPIDs are cleaned of pasted whitespace ==")
    for raw, want in (("\t\nRFPID-900104", "RFPID-900104"), ("RFPID-900104  ", "RFPID-900104"),
                      ("RFPID - 900103", "RFPID-900103"), (" rfpid_900101", "RFPID-900101"),
                      (900104, "RFPID-900104"), ("", ""), (None, ""), ("TBD", "")):
        check(f"{raw!r} -> {want!r}", gr.clean_rfpid(raw) == want, gr.clean_rfpid(raw))
    check("domain_of drops www and the path",
          gr.domain_of("https://www.Example.test/a/b?x=1") == "example.test")


def check_derivation():
    print("\n== Stores from the exports alone ==")
    check("the Advertiser tab keeps every row, no-pixel rows included",
          len(ATTRIBUTION.by_advertiser) == 3 * len(ROWS) - 1, len(ATTRIBUTION.by_advertiser))
    check("more than one advertiser suggests a group", gr.looks_like_group(ATTRIBUTION))
    check("the pixel under several advertisers is the central pixel",
          gr.central_pixel_of(ATTRIBUTION) == CENTRAL)
    g = gr.build_group(ATTRIBUTION, DELIVERY, OTT)
    check("every campaign has its RFPID, tied by its figures",
          sorted(c.rfpid for c in g.campaigns) == sorted(f"RFPID-{r[1]}" for r in ROWS),
          [c.rfpid for c in g.campaigns])
    check("14 campaigns roll up to 13 stores", (len(g.campaigns), len(g.stores)) == (14, 13),
          (len(g.campaigns), len(g.stores)))
    south = store_named(g, "Southside")
    check("one store under two advertiser names keeps a row per campaign",
          south is not None and len(south.campaigns) == 2
          and {c.label for c in south.campaigns} == {"Spanish-language campaign",
                                                     "Streaming TV campaign"},
          south and [c.label for c in south.campaigns])
    check("that guess is a question for the rep",
          any(q["kind"] == "same_store" for q in g.questions), g.questions)
    check("a retargeting ad's destination names the site",
          store_named(g, "North Ford").sites == ["qatestmotorsnorthford.test"])
    east = store_named(g, "East Toyota")
    check("a store whose ad lands on another store's site is matched by name instead",
          east.sites == ["qatestmotorstoyotaeast.test"], east.sites)
    check("... and that goes on the review list",
          any(c["kind"] == "retargeting_site" and "East Toyota" in c["text"] for c in g.checks))
    check("a site with no campaign joins the store its ad creative names",
          STRAY_SITE in store_named(g, "Lakeside").sites, store_named(g, "Lakeside").sites)
    check("the group's own site is not a store", g.group_sites == [GROUP_SITE], g.group_sites)
    check("no site is left unassigned", g.unassigned_sites == [], g.unassigned_sites)
    check("own + central attributed impressions are the campaign's attributed impressions",
          all(c.attributed == (r[3] or 0) + r[4] for c, r in
              ((g.campaign_for_rfpid(f"RFPID-{r[1]}"), r) for r in ROWS)))
    check("the Spanish buy's goal is counted once, not once per line",
          g.campaign_for_rfpid("RFPID-900103").booked == round(150000 / 1.004),
          g.campaign_for_rfpid("RFPID-900103").booked)
    check("the group name comes from the central pixel", g.name == G, g.name)
    check("a dealer group is recognised as automotive", g.is_auto)
    return g


def check_no_central_pixel():
    print("\n== A group with no central pixel ==")
    path = write_attribution(TMP / "no_central.xlsx", central=None)
    g = gr.build_group(ai.parse_attribution_export(str(path)), DELIVERY, OTT)
    check("no central pixel", g.central_pixel == "")
    check("stores still derive", len(g.stores) == 13, len(g.stores))
    check("central attributed impressions are zero", g.totals["attributed_central"] == 0)


def check_data_checks(g):
    print("\n== Data checks: the rep's review list ==")
    kinds = {}
    for c in g.checks:
        kinds.setdefault(c["kind"], []).append(c["text"])
    check("no store-pixel attribution is named",
          any("store pixel not connected to this advertiser" in t
              for t in kinds.get("no_store_pixel", [])), kinds.get("no_store_pixel"))
    check("a rate over 3x the group median is flagged",
          any("North Ford" in t and "Check pixel/landing page" in t
              for t in kinds.get("rate_high", [])), kinds.get("rate_high"))
    check("a rate under a third of the median is flagged",
          any("Harbor Volvo" in t for t in kinds.get("rate_low", [])), kinds.get("rate_low"))
    check("an outsized share of the central pixel is flagged",
          any("Spanish" in t and "Check central pixel setup" in t
              for t in kinds.get("central_share", [])), kinds.get("central_share"))
    check("delivery under 95% of goal is flagged",
          any("Harbor Volvo" in t and "80%" in t for t in kinds.get("pacing", [])),
          kinds.get("pacing"))
    summit = g.campaign_for_rfpid("RFPID-900114")
    pace = gr.pacing(summit, g.as_of)
    check("a goal is prorated for a flight still running",
          pace is not None and 0.95 <= pace <= 1.05
          and not any("Summit" in t for t in kinds.get("pacing", [])), pace)
    check("mid-period launches are noted",
          any("Bayview Nissan" in t for t in kinds.get("mid_period_launch", [])),
          kinds.get("mid_period_launch"))
    check("a paused retargeting campaign is never flagged",
          not any("paused" in c["text"].lower() for c in g.checks))
    extra = [{"campaign": "STN - QA-TEST Other Client - PREM OTT/CTV - RFPID - 900199",
              "start": PERIOD[0], "end": PERIOD[1], "booked": 1000, "delivered": 990}]
    g2 = gr.build_group(ATTRIBUTION, delivery_for(extra=extra), OTT)
    check("a delivering campaign with no store is flagged",
          any(c["kind"] == "no_store" and "900199" in c["text"] for c in g2.checks))
    profile = gr.confirm_profile(g.profile)
    profile["stores"].append({"id": "s99", "name": f"{G} Closed Store", "rfpids": ["RFPID-900150"],
                              "advertisers": [adv("Closed Store")], "sites": [], "market": "",
                              "active": True, "confirmed": True, "campaign_labels": {}})
    g3 = gr.build_group(ATTRIBUTION, DELIVERY, OTT, profile=profile)
    check("a profile store with no delivery is flagged",
          any(c["kind"] == "no_delivery" and "Closed Store" in c["text"] for c in g3.checks))
    check("a confirmed profile asks nothing again", g3.questions == [], g3.questions)


def check_scoreboard(g):
    print("\n== Scoreboard ==")
    rows = gr.scoreboard_rows(g)
    check("every campaign is a row", len(rows) == 14)
    rated = [r["rate"] for r in rows if r["rate"] is not None]
    check("sorted by attributed rate, best first", rated == sorted(rated, reverse=True))
    last = rows[-1]
    check("no store-pixel attribution sorts last with no rate and no attributed figure",
          last["rate"] is None and last["attributed"] is None and "Southside" in last["store"],
          last)
    check("rows split across slides past 12, evenly",
          [len(p) for p in gr.scoreboard_pages(rows)] == [7, 7],
          [len(p) for p in gr.scoreboard_pages(rows)])
    check("19 rows read 10 + 9", [len(p) for p in gr.scoreboard_pages(list(range(19)))] == [10, 9])
    check("no Market column without markets", not g.show_market_column)
    profile = gr.confirm_profile(g.profile)
    for i, store in enumerate(profile["stores"]):
        store["market"] = "Market One" if i % 2 else "Market Two"
    g2 = gr.build_group(ATTRIBUTION, DELIVERY, OTT, profile=profile)
    check("a Market column once stores span more than one market", g2.show_market_column)
    for store in profile["stores"]:
        store["market"] = "Market One"
    check("... and not when they share one",
          not gr.build_group(ATTRIBUTION, DELIVERY, OTT, profile=profile).show_market_column)


def check_text(g):
    print("\n== Summary, highlights and takeaways ==")
    lines = gr.summary_lines(g)
    site_line = next((d for h, d in lines if "group site" in h.lower()), "")
    added = str(g.totals["store_site_visits"] + g.totals["group_site_visits"])
    check("one line sets store-site visits beside the group site's, never added",
          "counted in each" in site_line and added not in site_line.replace(",", ""), site_line)
    highs = gr.highlights(g)
    check("3-4 highlights", 3 <= len(highs) <= 4, len(highs))
    text = " ".join(h + " " + d for h, d in highs + gr.takeaways(g))
    check("no highlight or takeaway names delivery or pacing beside a rate",
          not any(word in text.lower() for word in ("pacing", "of goal", "booked")), text)
    check("no highlight leads with online conversions",
          "conversion" not in " ".join(h for h, _d in highs).lower())
    check("every takeaway carries a figure",
          all(any(ch.isdigit() for ch in d) for _h, d in gr.takeaways(g)))
    sentences = [s for _h, d in gr.takeaways(g) + highs for s in d.split(". ")]
    check("no sentence gives ads and households as one figure",
          not any(" ads " in f" {s} " and "household" in s for s in sentences), sentences)
    sports = SimpleNamespace(delivered_impressions=168000, package_type="PREM TV - LIVE NFL",
                             rfpids=["RFPID-900201"])
    delivery = delivery_for()
    delivery.live_sports = sports
    g2 = gr.build_group(ATTRIBUTION, delivery, OTT)
    line = next((d for h, d in gr.summary_lines(g2) if "sports" in h.lower()), "")
    check("live sports is one summary line, impressions only",
          "168,000" in line and "goal" not in line and "%" not in line, line)


def check_roster():
    print("\n== The optional roster ==")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Campaign Details"
    ws.append([f"{G} campaign details"])
    ws.append([])
    ws.append(["Month", "Store", "CTV impressions", "Store address", "Notes",
               "Store homepage URL", "RFPID", "Campaign"])
    month = datetime(2026, 11, 1)
    for name, rf, d, _own, _c, _v, site, _rt in ROWS:
        rfpid = f"RFPID-{rf}"
        campaign = "Group"
        store = adv(name)
        if name == "East Toyota":
            rfpid = f"\t\nRFPID-{rf}"
        if name == "West Toyota":
            rfpid = f"RFPID-{rf}  "
        if name == "Bayview Nissan":
            rfpid = None                    # blank on purpose
        if name == "Southside Ford":
            rfpid, campaign, store = "  ", "Spanish CTV", adv("Ford of Southside")
        ws.append([month, store, d, "1 Main St, Townsville, VA 22182", None,
                   f"https://www.{site}/", rfpid, campaign])
    ws.append([month, adv("Closed Kia"), 0, "2 Main St, Townsville, MD 21117",
               "Sold — do not air", "https://www.qatestmotorsclosedkia.test/", "RFPID-900160",
               "Group"])
    ws.append([month, adv("North Ford"), 200000, None, None, None, "RFPID-900101", "Group"])
    ws.append([datetime(2026, 12, 1), adv("North Ford"), 1, None, None, None, "RFPID-900101",
               "Group"])
    path = TMP / "roster.xlsx"
    wb.save(path)
    rows, note = gri.parse_roster(str(path), month=date(2026, 11, 15),
                                  zip_to_market=lambda z: {"22182": "Market One",
                                                           "21117": "Market Two"}.get(z, ""))
    check("the roster reads with no note", note is None and len(rows) == 16, (note, len(rows)))
    by_store = {}
    for r in rows:
        by_store.setdefault(r["store"], []).append(r)
    check("pasted whitespace is stripped from RFPIDs",
          by_store[adv("East Toyota")][0]["rfpid"] == "RFPID-900104"
          and by_store[adv("West Toyota")][0]["rfpid"] == "RFPID-900105")
    check("two blank RFPIDs are plain rows", sum(1 for r in rows if r["rfpid"] == "") == 2)
    check("a do-not-air row is inactive", by_store[adv("Closed Kia")][0]["active"] is False)
    check("the month filter drops other months", len(by_store[adv("North Ford")]) == 2)
    g = gr.build_group(ATTRIBUTION, DELIVERY, OTT, roster=rows)
    check("the roster's stores are the report's stores", len(g.stores) == 13, len(g.stores))
    south = store_named(g, "Southside")
    check("a blank RFPID is filled from the exports",
          south is not None and sorted(c.rfpid for c in south.campaigns)
          == ["RFPID-900102", "RFPID-900103"], south and [c.rfpid for c in south.campaigns])
    check("... and the roster's campaign type labels the row",
          south and {c.label for c in south.campaigns} == {"Spanish-language campaign",
                                                           "Group campaign"},
          south and [c.label for c in south.campaigns])
    bay = store_named(g, "Bayview")
    check("the other blank RFPID is filled too",
          bay is not None and bay.campaigns[0].rfpid == "RFPID-900109")
    check("a do-not-air store raises no 'no delivery' flag",
          not any(c["kind"] == "no_delivery" for c in g.checks),
          [c for c in g.checks if c["kind"] == "no_delivery"])
    check("markets come from the store address", bool(g.markets), g.markets)
    check("the roster settles the same-store guess",
          not any(q["kind"] == "same_store" for q in g.questions), g.questions)
    unreadable = TMP / "not_a_roster.xlsx"
    wb2 = openpyxl.Workbook()
    wb2.active.append(["nothing", "useful"])
    wb2.save(unreadable)
    rows2, note2 = gri.parse_roster(str(unreadable))
    check("a workbook with no roster table is a sentence, not an error",
          rows2 == [] and note2 and "Store column" in note2, note2)
    rows3, note3 = gri.parse_roster(str(TMP / "missing.xlsx"))
    check("a file that will not open is a sentence, not an error", rows3 == [] and bool(note3))


def check_renamed_advertiser():
    """An advertiser renamed after its first campaign was booked (found on a
    real group, 2026-12-11). The attribution export now lists both campaigns
    under the new name, so its rows are two RFPID rows added up; the older
    campaign's delivery and retargeting lines still carry the old name. The
    roster lists both RFPIDs on the store's row. Figures by hand:
    RFPID-900101 200,000 delivered / 3,000 attributed (1.50%),
    RFPID-900102 100,000 / 9,000 (9.00%); the advertiser's rows 300,000 and
    12,000 (8,000 store site + 4,000 group site)."""
    print("\n== An advertiser renamed since: the roster's RFPIDs decide ==")
    central, own = "QA-TEST Motors - Direct Pixels", "QA-TEST Harbor Ford Pixels"
    attribution = SimpleNamespace(
        by_advertiser=[
            {"client": "QA-TEST Harbor Ford", "pixel": central, "delivered": 4000,
             "attributed": 4000, "visitors": 400},
            {"client": "QA-TEST Harbor Ford", "pixel": own, "delivered": 8000,
             "attributed": 8000, "visitors": 600},
            {"client": "QA-TEST Harbor Ford", "pixel": "", "delivered": 288000,
             "attributed": 0, "visitors": 0},
            {"client": "QA-TEST Ridge Kia", "pixel": central, "delivered": 1000,
             "attributed": 1000, "visitors": 90},
            {"client": "QA-TEST Ridge Kia", "pixel": "QA-TEST Ridge Kia Pixels", "delivered": 2000,
             "attributed": 2000, "visitors": 150},
            {"client": "QA-TEST Ridge Kia", "pixel": "", "delivered": 147000,
             "attributed": 0, "visitors": 0},
        ],
        rfpid_breakdown=[
            {"rfpid": "RFPID-900101", "delivered_impressions": 200000, "attributed_impressions": 3000},
            {"rfpid": "RFPID-900102", "delivered_impressions": 100000, "attributed_impressions": 9000},
            {"rfpid": "RFPID-900103", "delivered_impressions": 150000, "attributed_impressions": 3000},
        ],
        by_url={"https://www.qatestharborford.com/": 700, "https://www.qatestridgekia.com/": 200,
                "https://www.qatestmotors.com/": 500},
        delivered_impressions=450000, attributed_impressions=15000)
    delivery = SimpleNamespace(booked_lines=[
        {"campaign": "QA - QA-TEST Ford of Harbor - AUTO Intenders - PREM OTT/CTV - RFPID - 900101",
         "start": date(2026, 11, 1), "end": date(2026, 11, 30), "booked": 200000, "delivered": 200000},
        {"campaign": "QA - QA-TEST Harbor Ford - PREM OTT/CTV - RFPID - 900102",
         "start": date(2026, 11, 1), "end": date(2026, 11, 30), "booked": 100000, "delivered": 100000},
        {"campaign": "QA - QA-TEST Ridge Kia - PREM OTT/CTV - RFPID - 900103",
         "start": date(2026, 11, 1), "end": date(2026, 11, 30), "booked": 150000, "delivered": 150000},
    ])
    ott = SimpleNamespace(by_creative=[], campaign_lines=[
        {"name": "PR1_QA_QA-TEST Ford of Harbor_OTT_Retargeting_RFPID-900101", "impressions": 30000,
         "clicks": 150}])
    roster = [
        {"store": "QA-TEST Harbor Ford", "rfpid": "RFPID-900101", "campaign_type": "Group",
         "homepage": "https://www.qatestharborford.com/", "market": "", "active": True},
        {"store": "QA-TEST Harbor Ford", "rfpid": "RFPID-900102", "campaign_type": "Conquest",
         "homepage": "https://www.qatestharborford.com/", "market": "", "active": True},
        {"store": "QA-TEST Ridge Kia", "rfpid": "RFPID-900103", "campaign_type": "Group",
         "homepage": "https://www.qatestridgekia.com/", "market": "", "active": True},
    ]

    def judge(g, how):
        harbor = [c for c in g.campaigns if c.rfpid in ("RFPID-900101", "RFPID-900102")]
        check(f"{how}: three campaigns, two stores", (len(g.campaigns), len(g.stores)) == (3, 2),
              (len(g.campaigns), len(g.stores)))
        check(f"{how}: both of the renamed advertiser's campaigns are on one store",
              len(harbor) == 2 and len({c.store_id for c in harbor}) == 1 and harbor[0].store_id,
              [(c.rfpid, c.store_id) for c in g.campaigns])
        check(f"{how}: no line is left without a store",
              not any(c["kind"] == "no_store" for c in g.checks),
              [c["text"] for c in g.checks if c["kind"] == "no_store"])
        by = {c.rfpid: c for c in harbor}
        old, new_ = by.get("RFPID-900101"), by.get("RFPID-900102")
        if old is None or new_ is None:
            return
        check(f"{how}: each campaign's rate is its own RFPID row's (1.50% and 9.00%)",
              (old.delivered, old.attributed, new_.delivered, new_.attributed)
              == (200000, 3000, 100000, 9000) and abs(old.rate - 0.015) < 1e-9
              and abs(new_.rate - 0.09) < 1e-9,
              (old.delivered, old.attributed, new_.delivered, new_.attributed))
        check(f"{how}: the old name's delivery and retargeting lines landed on its RFPID",
              old.delivery_delivered == 200000 and old.booked == 200000
              and (old.retargeting or {}).get("impressions") == 30000
              and new_.delivery_delivered == 100000 and new_.retargeting is None,
              (old.delivery_delivered, old.retargeting, new_.delivery_delivered))
        check(f"{how}: store-site and group-site figures still add up to the advertiser's rows",
              (old.attributed_own + new_.attributed_own, old.attributed_central
               + new_.attributed_central, old.visitors_own + new_.visitors_own,
               old.visitors_central + new_.visitors_central) == (8000, 4000, 600, 400),
              (old.attributed_own, new_.attributed_own, old.attributed_central,
               new_.attributed_central))
        check(f"{how}: the group's totals are the export's",
              g.totals["attributed_own"] + g.totals["attributed_central"] == 15000
              and sum(c.delivered for c in g.campaigns) == 450000)
        check(f"{how}: one review line says the two share an advertiser name",
              [c["kind"] for c in g.checks].count("shared_advertiser") == 1,
              [c["kind"] for c in g.checks])

    g = gr.build_group(attribution, delivery, ott, roster=roster)
    judge(g, "with the roster")
    store = next(s for s in g.stores if "Harbor" in s.name)
    check("the roster's campaign types label the two rows",
          sorted(c.label for c in store.campaigns) == ["Conquest campaign", "Group campaign"],
          [c.label for c in store.campaigns])
    judge(gr.build_group(attribution, delivery, ott), "from the exports alone")

    # Last month's profile knew the store by its old name and old RFPID only.
    profile = gr.new_profile("QA-TEST Motors")
    profile["stores"] = [{"id": "s1", "name": "QA-TEST Ford of Harbor", "rfpids": ["RFPID-900101"],
                          "advertisers": ["QA-TEST Ford of Harbor"],
                          "sites": ["qatestharborford.com"], "market": "", "active": True,
                          "confirmed": True, "campaign_labels": {}}]
    profile["sites"] = {"qatestharborford.com": "s1"}
    g3 = gr.build_group(attribution, delivery, ott, profile=profile)
    judge(g3, "with last month's profile")
    check("the store's old name is kept as one of its names, beside the new one",
          {"QA-TEST Ford of Harbor", "QA-TEST Harbor Ford"}
          <= set(next(s for s in g3.profile["stores"] if s["id"] == "s1")["advertisers"]),
          g3.profile["stores"])

    # An old-name line whose RFPID was cut off still finds the store.
    cut = SimpleNamespace(booked_lines=[dict(delivery.booked_lines[0],
                                             campaign="QA - QA-TEST Ford of Harbor - AUTO Inten")]
                          + delivery.booked_lines[2:])
    solo = SimpleNamespace(
        by_advertiser=[r for r in attribution.by_advertiser if "Ridge" in r["client"]] + [
            {"client": "QA-TEST Harbor Ford", "pixel": own, "delivered": 3000, "attributed": 3000,
             "visitors": 300},
            {"client": "QA-TEST Harbor Ford", "pixel": "", "delivered": 197000, "attributed": 0,
             "visitors": 0}],
        rfpid_breakdown=[attribution.rfpid_breakdown[0], attribution.rfpid_breakdown[2]],
        by_url=attribution.by_url, delivered_impressions=350000, attributed_impressions=6000)
    g4 = gr.build_group(solo, cut, SimpleNamespace(by_creative=[], campaign_lines=[]),
                        profile=profile)
    check("a line under the store's old name, its RFPID cut off, still finds the store",
          not any(c["kind"] == "no_store" for c in g4.checks)
          and g4.campaign_for_rfpid("RFPID-900101").delivery_delivered == 200000,
          [c["text"] for c in g4.checks if c["kind"] == "no_store"])


def check_profile_matching(g):
    print("\n== A saved profile is found by overlap ==")
    saved = gr.confirm_profile(g.profile)
    other = gr.new_profile("QA-TEST Other Group")
    other["stores"] = [{"id": "s1", "name": "Elsewhere", "rfpids": ["RFPID-800001"],
                        "advertisers": ["QA-TEST Elsewhere"], "sites": []}]
    signals = gr.upload_signals(ATTRIBUTION, DELIVERY, OTT)
    check("the profile sharing RFPIDs and names is found",
          gr.match_profile([other, saved], signals) is saved)
    check("an unrelated profile is not", gr.match_profile([other], signals) is None)
    check("the profile id is generated, not the advertiser set",
          len(saved["id"]) == 36 and G not in saved["id"])
    fewer = [r for r in ROWS if r[0] not in ("Harbor Volvo", "Summit Buick")]
    more = fewer + [("New Store Acura", 900120, 90000, 900, 90, 80,
                     "qatestmotorsnewstoreacura.test", None)]
    path = write_attribution(TMP / "next_month.xlsx", rows=more)
    nxt = ai.parse_attribution_export(str(path))
    found = gr.match_profile([other, saved], gr.upload_signals(nxt))
    check("dropping two stores and adding one keeps the profile", found is saved)
    g2 = gr.build_group(nxt, delivery_for(more), retargeting_for(more), profile=saved)
    check("the profile's id is unchanged", g2.profile["id"] == saved["id"])
    check("only the new store is unconfirmed",
          [s.name for s in g2.stores if not s.confirmed] == [adv("New Store Acura")],
          [s.name for s in g2.stores if not s.confirmed])
    check("a dropped store with no delivery is on the review list",
          sum(1 for c in g2.checks if c["kind"] == "no_delivery") == 2)
    renamed = gr.confirm_profile(g.profile)
    next(s for s in renamed["stores"] if "North Ford" in s["name"])["name"] = "QA-TEST North"
    g3 = gr.build_group(ATTRIBUTION, DELIVERY, OTT, profile=renamed)
    check("a rep's store name is kept", store_named(g3, "QA-TEST North") is not None)


def _deck_text(path):
    from pptx import Presentation
    import slide_map

    def text_of(slide):
        parts = []
        for shape in slide_map.iter_all_shapes(slide.shapes):
            if shape.has_text_frame:
                parts.append(shape.text_frame.text)
            if shape.has_table:
                for row in shape.table.rows:
                    parts.append(" | ".join(c.text_frame.text for c in row.cells))
        return "\n".join(parts)

    prs = Presentation(str(path))
    return [slide_map.notes_key(s) for s in prs.slides], [text_of(s) for s in prs.slides]


def check_deck(g):
    print("\n== The deck ==")
    if not TEMPLATE.exists():
        print("  SKIP  REPORT_MASTER_v0_19.pptx not present")
        return
    import group_report_slides as gs
    import group_story as story
    import package_check
    out = TMP / "group.pptx"
    gs.build_group_deck(str(TEMPLATE), g, ATTRIBUTION, DELIVERY, str(out),
                        report_title="November 2026 Group Report", whats_next=None)
    problems = package_check.check_package(str(out))
    check("the deck is a sound package", not problems, problems)
    keys, texts = _deck_text(out)
    stores = len(g.stores)
    want = (["report:recap", gs.SUMMARY_KEY, gs.SHOPPERS_KEY, gs.SCOREBOARD_KEY, gs.COMPARE_KEY,
             "report:delivery_recap", "report:takeaways"] + [gs.STORE_KEY] * stores
            + [gs.SITE_KEY])
    check("slide order: cover, two summaries, scoreboard, comparison, delivery, takeaways, "
          "a page per store, the group site", keys == want, keys)
    by_key = dict(zip(keys, texts))
    c = story.counts(g)
    check("the cover's counts come from the data",
          f"{c['stores']} stores, {c['campaigns']} streaming TV campaigns" in texts[0]
          and f"video retargeting for {c['retargeting_stores']} stores" in texts[0], texts[0][:400])
    check("the summary has What ran and What it did, and no weekly chart or Highlights slide",
          "WHAT RAN" in by_key[gs.SUMMARY_KEY] and "WHAT IT DID" in by_key[gs.SUMMARY_KEY]
          and not any("Highlights" in t.splitlines()[0] for t in texts if t))
    board = by_key[gs.SCOREBOARD_KEY]
    check("the scoreboard is one slide, a row per store",
          keys.count(gs.SCOREBOARD_KEY) == 1 and all(s.name in board for s in g.stores))
    check("... with its columns", "Store | Impressions | Attributed rate | vs. median | "
          "Site visitors | Visitor rate | Standout" in board, board[:300])
    check("... closing on the median and the group total",
          board.index("Group median") < board.index("Group total"))
    dash_row = next((line for line in board.splitlines() if "Bayview" in line), "")
    rows = story.store_rows(g)
    unrated = [r for r in rows if r["rate"] is None]
    check("no store-pixel attribution shows a dash, never 0%",
          all(any(r["name"] in line and gr.NO_VALUE in line and "0.00%" not in line
                  for line in board.splitlines()) for r in unrated), dash_row)
    check("no token is left unfilled", not any("{{" in t for t in texts),
          [t[:200] for t in texts if "{{" in t][:2])
    everything = "\n".join(texts)
    check("no data check reaches the deck",
          not any(phrase in everything for phrase in
                  ("Check pixel", "Check central pixel", "Assumed:", "per visiting household",
                   "Check it before the map")))
    check("households reached is labelled by store, never unique",
          "Households reached, by store" in by_key["report:delivery_recap"]
          and "unique households" not in everything.lower())
    took = by_key["report:takeaways"]
    check("with no next steps the takeaways slide carries the takeaways alone",
          "{{WHATS_NEXT" not in took and "WHAT'S NEXT" not in took, took[:200])
    store_text = next(t for k, t in zip(keys, texts) if k == gs.STORE_KEY and "Southside" in t)
    check("a store with two campaigns gets a campaign table of exact figures only",
          "YOUR CAMPAIGNS" in store_text and "Campaign | Impressions | Attr. rate" in store_text,
          store_text[:500])
    one = next(t for k, t in zip(keys, texts) if k == gs.STORE_KEY and "North Ford" in t)
    check("a store with one campaign gets the labelled lines", "YOUR CAMPAIGN\n" in one + "\n"
          and "YOUR CAMPAIGNS" not in one, one[:300])
    check("every store page closes on a takeaway",
          all("TAKEAWAY" in t for k, t in zip(keys, texts) if k == gs.STORE_KEY))
    site = by_key[gs.SITE_KEY]
    check("the group's own site has a page with views and no sold figure",
          GROUP_SITE in site and "sold" not in site.lower(), site[:300])
    out2 = TMP / "group_next.pptx"
    gs.build_group_deck(str(TEMPLATE), g, ATTRIBUTION, None, str(out2),
                        whats_next=story.whats_next(["Refresh creative in January"],
                                                    polk_planned=True, campaign_month=1),
                        takeaways={g.stores[0].store_id: "QA-TEST edited takeaway."})
    keys2, texts2 = _deck_text(out2)
    check("no delivery export: no delivery slide", "report:delivery_recap" not in keys2)
    took = texts2[keys2.index("report:takeaways")]
    check("typed next steps appear", "Refresh creative in January" in took)
    check("... with the Polk line when Polk is planned", "30-day window" in took)
    check("... and the ZIP tier line in months one and two", "A tier" in took)
    check("a rep's edited takeaway is the one on the store's page",
          any("QA-TEST edited takeaway." in t for t in texts2))
    check("store pages lead with households by default, and close the page table on a total",
          "Households that visited the site" in one and "Page views, from" not in one
          and story.OTHER_PAGES in one and story.ALL_PAGE_VIEWS in one, one[:600])
    out3 = TMP / "group_views.pptx"
    gs.build_group_deck(str(TEMPLATE), g, ATTRIBUTION, DELIVERY, str(out3),
                        lead_with=story.LEAD_PAGE_VIEWS)
    keys3, texts3 = _deck_text(out3)
    pages3 = [t for k, t in zip(keys3, texts3) if k == gs.STORE_KEY]
    rated = [r for r in story.store_rows(g) if r["visitors"]]
    check("Lead with total page views: the tile shows page views, from N households",
          all(any(f"Page views, from {r['visitors']:,} households" in t for t in pages3)
              for r in rated) and not any("Households that visited the site" in t
                                          for t in pages3 if "Page views, from" in t))
    check("... and the scoreboard still counts households",
          texts3[keys3.index(gs.SCOREBOARD_KEY)] == by_key[gs.SCOREBOARD_KEY])
    check("the page count is page views, never visits",
          not any("page visits" in t.lower() for t in texts3))


def analyst_facts(skip=("Harbor Volvo", "Summit Buick")):
    """A facts JSON v2 as analyst_import leaves it: a block per scanned
    site, none for the stores in `skip` (a firewall blocked them)."""
    sites, blocks, seen = [], {}, set()
    for name, _rf, _d, _own, _c, _v, site, _rt in ROWS:
        if name in skip or site in seen:
            continue
        seen.add(site)
        slug = site.split(".")[0]
        sites.append({"site_id": slug, "dealer_name": adv(name), "domain": site,
                      "is_group_site": False})
        blocks[slug] = {"vehicles_shopped": 100, "vehicles_sold": 40, "look_to_book_pct": 40.0,
                        "look_to_book_pct_new": 30.0, "look_to_book_pct_used": 55.0}
    sites.append({"site_id": "group", "dealer_name": G, "domain": GROUP_SITE,
                  "is_group_site": True})
    blocks["group"] = {"vehicles_shopped": 50, "vehicles_sold": 10, "look_to_book_pct": 20.0,
                       "look_to_book_pct_new": None, "look_to_book_pct_used": 20.0}
    return {"schema_version": 2, "is_group": True, "period_start": "2026-11-01",
            "period_end": "2026-11-30", "sites": sites, "by_site": blocks,
            "totals": {"vehicles_shopped": 1150, "vehicles_sold": 450,
                       "look_to_book_pct_new": 30.0, "look_to_book_pct_used": 52.0}}


def check_sold_vehicles():
    print("\n== Sold-vehicle figures: coverage, dashes, wording ==")
    g = gr.build_group(ATTRIBUTION, DELIVERY, OTT)
    gr.attach_analyst(g, analyst_facts())
    a = g.analyst
    check("coverage says which store sites the figures cover",
          a["coverage"] == "based on 11 of 13 store sites and the group site", a["coverage"])
    harbor = store_named(g, "Harbor Volvo")
    check("a store that was not scanned has no figures, not zeros",
          harbor.store_id not in a["by_store"])
    check("... and is on the review list",
          any(c["kind"] == "not_scanned" and "Harbor Volvo" in c["text"] for c in g.checks))
    check("totals are summed from the sites that were scanned",
          (a["totals"]["viewed"], a["totals"]["sold"]) == (11 * 100 + 50, 11 * 40 + 10),
          a["totals"])
    check("the file's Look-to-Book is not claimed for sites it does not cover",
          a["totals"]["new_pct"] is None and a["totals"]["used_pct"] is None)
    # A site the scan could not read is IN the file, with every vehicle
    # unverified: it must read as not scanned, never as zero sold.
    blocked = analyst_facts(skip=())
    volvo = "qatestmotorsharborvolvo"
    blocked["by_site"][volvo] = {"vehicles_shopped": 60, "vehicles_sold": None,
                                 "shopped_vehicle_status": {"available": None, "sold": None,
                                                            "unverified": 60}}
    buick = "qatestmotorssummitbuick"
    blocked["by_site"][buick]["data_status"] = "not_scanned"
    scanned = [s["domain"] for s in blocked["sites"] if s["site_id"] not in (volvo, buick)]
    blocked["totals"]["scanned_sites"] = {"domains": scanned, "vehicles_shopped": 1150,
                                          "vehicles_sold": 450, "look_to_book_pct_new": 31.0,
                                          "look_to_book_pct_used": 53.0}
    part = gr.build_group(ATTRIBUTION, DELIVERY, OTT)
    gr.attach_analyst(part, blocked)
    check("a site whose vehicles all went unchecked is not scanned, not zero sold",
          store_named(part, "Harbor Volvo").store_id not in part.analyst["by_store"]
          and store_named(part, "Summit Buick").store_id not in part.analyst["by_store"]
          and part.analyst["coverage"] == "based on 11 of 13 store sites and the group site",
          part.analyst["coverage"])
    check("a scan's New and Used Look-to-Book over the sites it scanned stand",
          (part.analyst["totals"]["new_pct"], part.analyst["totals"]["used_pct"]) == (31.0, 53.0),
          part.analyst["totals"])
    blocked["totals"]["scanned_sites"]["domains"] = scanned[:-1]
    other = gr.build_group(ATTRIBUTION, DELIVERY, OTT)
    gr.attach_analyst(other, blocked)
    check("... but not when they cover different sites than the report shows",
          other.analyst["totals"]["new_pct"] is None)
    full = gr.build_group(ATTRIBUTION, DELIVERY, OTT)
    gr.attach_analyst(full, analyst_facts(skip=()))
    check("with every site scanned the file's New and Used Look-to-Book stand",
          (full.analyst["totals"]["new_pct"], full.analyst["totals"]["used_pct"]) == (30.0, 52.0))
    highs = gr.highlights(full)
    check("New vs Used Look-to-Book leads the highlights",
          "30.0% for new" in highs[0][1] and "52.0% for used" in highs[0][1], highs[0])
    text = " ".join(h + " " + d for h, d in gr.summary_lines(full) + highs + gr.takeaways(full))
    check("the wording is viewed, never shopped, and never credits a sale",
          "viewed" in text and not any(w in text.lower() for w in
                                       ("shopped", "units sold", "sold by the campaign",
                                        "missed opportunit")), text)
    check("every sold-vehicle sentence states its coverage",
          all("store sites" in d for h, d in gr.summary_lines(full) + highs + gr.takeaways(full)
              if "sold" in d or "Look-to-Book" in d))
    if not TEMPLATE.exists():
        print("  SKIP  REPORT_MASTER_v0_19.pptx not present")
        return
    from pptx import Presentation
    import group_report_slides as gs
    import slide_map
    out = TMP / "group_vehicles.pptx"
    gs.build_group_deck(str(TEMPLATE), g, ATTRIBUTION, DELIVERY, str(out))
    rows = []
    for slide in Presentation(str(out)).slides:
        for shape in slide_map.iter_all_shapes(slide.shapes):
            if shape.has_table and slide_map.notes_key(slide) == gs.SCOREBOARD_KEY:
                rows += [[c.text_frame.text for c in r.cells] for r in shape.table.rows]
    header = rows[0]
    check("the scoreboard gains Viewed vehicles sold and % sold",
          header[-3:-1] == ["Viewed vehicles sold", "% sold"], header)
    harbor_row = next(r for r in rows if "Harbor Volvo" in r[0])
    check("an unscanned store shows a dash, never zero",
          harbor_row[-3:-1] == [gr.NO_VALUE, gr.NO_VALUE], harbor_row)
    north = next(r for r in rows if "North Ford" in r[0])
    check("a scanned store shows sold of viewed and its share",
          north[-3:-1] == ["40 of 100", "40%"], north)


def check_vehicle_rules():
    print("\n== Vehicles: one VIN once, store sites only, a failed check ==")
    import analyst_scan as scan

    def vin(n):
        return f"1HGTESTVH{n:08d}"

    def page(domain, n, state, kind="U", model="QA Make Model", visits=1):
        return [domain, vin(n) if n else "", state, kind, model, visits]

    pages = [page("a.test", 1, "S", visits=9), page("a.test", 2, "A", "N"), page("a.test", 3, "S"),
             page("a.test", 3, "S"),                       # a second URL for the same vehicle
             page("b.test", 1, "A"), page("b.test", 4, "S", "N", "QA Make Other"),
             page("b.test", 0, "S"), page("b.test", 0, "A"), page("b.test", 6, "E")]
    pages += [page("group.test", n, "S") for n in (2, 5, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16)]
    pages += [page("f.test", n, "S") for n in range(20, 30)]
    pages += [page("other.test", 40, "S")]
    view = scan.vehicle_view(pages, {"a.test": "A", "b.test": "B", "f.test": "F"},
                             ["group.test"])
    g = view["group"]
    check("the group line counts each VIN once across store sites, and each no-VIN page",
          g["viewed"] == 7, g)
    check("a VIN still listed on any site is not sold; an unread page is never sold",
          g["sold"] == 3 and g["unread"] == 1, g)
    check("no-VIN pages are counted and said", g["no_vin"] == 2)
    check("new and used follow the same rules",
          (g["new_viewed"], g["new_sold"], g["used_viewed"], g["used_sold"]) == (2, 1, 5, 2), g)
    a, b = view["stores"]["A"], view["stores"]["B"]
    check("a store counts every VIN viewed on its own site, once",
          (a["viewed"], a["sold"], b["viewed"], b["sold"]) == (3, 1, 5, 2), (a, b))
    check("so store lines can add up to more than the group line",
          view["store_sum"]["viewed"] == 8 > g["viewed"])
    check("sold-by-model follows the same rules",
          [(m["model"], m["viewed"], m["sold"]) for m in g["models"]]
          == [("QA Make Model", 6, 2), ("QA Make Other", 1, 1)], g["models"])
    check("the group site has vehicles viewed and no sold figure",
          view["group_sites"]["group.test"] == {
              "viewed": 12, "models": [{"model": "QA Make Model", "viewed": 12}]},
          view["group_sites"])
    check("the group site never makes a store's vehicle sold or takes its credit",
          "group.test" in view["failed"] and a["viewed"] == 3)
    check("a site where every vehicle page reads sold failed its check",
          "f.test" in view["failed"] and "F" not in view["stores"], view["failed"])
    check("a site that is neither a store's nor the group's is not counted",
          all(vin(40) != p for p in ()) and g["viewed"] == 7)
    grp = gr.build_group(ATTRIBUTION, DELIVERY, OTT)
    first, second = grp.stores[0], grp.stores[1]
    view = scan.vehicle_view(
        [page(first.sites[0], n, "S" if n % 2 else "A") for n in range(1, 13)]
        + [page(second.sites[0], n, "S") for n in range(50, 62)]
        + [page(grp.group_sites[0], n, "S") for n in range(70, 82)],
        {d: s.store_id for s in grp.stores for d in s.sites}, grp.group_sites)
    gr.attach_vehicles(grp, view, "2026-12-11")
    check("attached to the group by store",
          grp.analyst["by_store"][first.store_id]["sold"] == 6
          and grp.analyst["totals"]["viewed"] == 12, grp.analyst["totals"])
    check("a failed store site is one line on the review list",
          sum(1 for c in grp.checks if c["kind"] == "scan_failed") == 1
          and any(second.name in c["text"] for c in grp.checks if c["kind"] == "scan_failed"))
    check("the group site carries views only", grp.analyst["group_site"]["viewed"] == 12
          and "sold" not in grp.analyst["group_site"])


def check_model_names():
    print("\n== Model names ==")
    import vehicle_models as vm
    cases = {"Toyota 4RUNNER": "Toyota 4Runner", "KIA Telluride": "Kia Telluride",
             "RAM 1500": "Ram 1500", "Hyundai Santa FE": "Hyundai Santa Fe",
             "Acura MDX IN Richmond": "Acura MDX", "ford f150": "Ford F-150",
             "Ford F 250": "Ford F-250 Super Duty", "Ford F-350": "Ford F-350 Super Duty",
             "Ford F-250 Super Duty": "Ford F-250 Super Duty",
             "Toyota RAV4, VA": "Toyota RAV4", "Honda CR-V": "Honda CR-V",
             "Land Rover Land Rover Defender IN Richmond": "Land Rover Defender"}
    for raw, want in cases.items():
        check(f"{raw!r} reads {want!r}", vm.clean_model(raw) == want, vm.clean_model(raw))
    check("a city tail the caller knows is stripped",
          vm.clean_model("Toyota Camry Falls Church VA", ["Falls Church"]) == "Toyota Camry")
    check("the make is dropped when every row shares it",
          vm.drop_shared_make(["Toyota RAV4", "Toyota 4Runner"]) == ["RAV4", "4Runner"])
    check("... and kept when they differ, or when the model would not read alone",
          vm.drop_shared_make(["Ford F-150", "Toyota RAV4"]) == ["Ford F-150", "Toyota RAV4"]
          and vm.drop_shared_make(["Ram 1500", "Ram 2500"]) == ["Ram 1500", "Ram 2500"])
    check("a full-size pickup is recognized with or without its make",
          vm.is_full_size_pickup("Ford F-150") and vm.is_full_size_pickup("Sierra 1500")
          and vm.is_full_size_pickup("Ram 1500") and not vm.is_full_size_pickup("Toyota Tacoma"))


def check_story(g):
    print("\n== What the deck says: counts, scoreboard, findings, takeaways ==")
    import group_story as story
    import group_takeaways as gt
    c = story.counts(g)
    check("counts come from the built group",
          c["stores"] == len(g.stores) and c["campaigns"] == len(g.campaigns)
          and c["retargeting_campaigns"] == sum(1 for x in g.campaigns if x.retargeting))
    lines = [{"campaign": f"QA - {adv('North Ford')} - line {i} - RFPID - 900101",
              "start": date(2026, 11, 1), "end": date(2026, 11, 30), "booked": 500000,
              "delivered": 250000} for i in (1, 2)]
    twice = gr.build_group(ATTRIBUTION, SimpleNamespace(booked_lines=lines), None)
    north = twice.campaign_for_rfpid("RFPID-900101")
    check("an RFPID with several delivery lines is booked once",
          north.booked == 500000 and story.counts(twice)["booked"] == 500000, north.booked)
    board = story.scoreboard(g)
    rows = board["rows"]
    rated = [r["rate"] for r in rows if r["rate"] is not None]
    check("one scoreboard row per store, best attributed rate first",
          len(rows) == len(g.stores) and rated == sorted(rated, reverse=True))
    import statistics
    check("the median is the stores' median", board["median"]["rate"] == statistics.median(rated))
    check("every store has a standout line or none, never a guess about another store",
          set(board["standouts"]) == {s.store_id for s in g.stores}
          and board["standouts"][rows[0]["store"].store_id].startswith("Highest attributed rate"),
          board["standouts"][rows[0]["store"].store_id])
    south = next(r for r in rows if "Southside" in r["name"])
    facts = story.store_facts(g, south, board["median"]["rate"])
    check("a two-campaign store's campaigns carry impressions and rate only, nothing prorated",
          len(facts["campaigns"]) == 2
          and all(set(x) == {"label", "impressions", "rate"} for x in facts["campaigns"]),
          facts["campaigns"])
    check("its visitors are the store's own, exact",
          south["visitors"] == sum(x.visitors_own for x in south["store"].campaigns
                                   if x.rate is not None))
    items = story.findings(g, rows)
    check("up to four findings, each computed", len(items) <= 4
          and all(h and d for h, d in items), items)
    text = " ".join(h + " " + d for h, d in
                    story.what_ran(g, DELIVERY) + story.what_it_did(g, DELIVERY)
                    + story.takeaways(g, DELIVERY) + items)
    check("no pacing, daypart, publisher or ZIP advice, and nothing 'shopped' or 'unique'",
          not any(w in text.lower() for w in ("pacing", "daypart", "publisher", "zip",
                                               "shopped", "unique households", "missed")), text)
    check("what's next: the rep's lines, then Polk and the ZIP tiers when they apply",
          story.whats_next(["One"], True, 2) == ["One", story.POLK_NEXT, story.ZIP_TIER_NEXT]
          and story.whats_next([], False, 3) == [])
    flags = story.household_checks(g, [
        {**rows[0], "ads_per_household": 40.0}, {**rows[1], "ads_per_household": 10.0},
        {**rows[2], "ads_per_household": 10.0}, {**rows[3], "ads_per_household": 4.0}])
    check("a store far from the group's ads per visiting household is on the review list",
          [f["subject"] for f in flags] == [rows[0]["name"], rows[3]["name"]], flags)

    # Standouts: no kind on more than two rows.
    kinds = {}
    for items in story.standout_parts(g, rows).values():
        for kind, _text in items:
            kinds[kind] = kinds.get(kind, 0) + 1
    check("no kind of standout is used more than twice",
          kinds and max(kinds.values()) <= story.STANDOUT_TYPE_MAX, kinds)

    # "Lead with": the store page's site tile; everything else stays on households.
    check("the site tile leads with households by default",
          story.visits_tile(facts) == (f"{facts['visitors']:,}",
                                       "Households that visited the site"))
    check("... and with page views, the households under them, when chosen",
          story.visits_tile(facts, story.LEAD_PAGE_VIEWS)
          == (f"{facts['total_views']:,}", f"Page views, from {facts['visitors']:,} households"))
    check("an unknown stored choice is the default",
          story.lead_with("visits") == story.LEAD_HOUSEHOLDS and story.lead_with(None)
          == story.LEAD_HOUSEHOLDS)
    check("a store's page types close on Other pages and add up to its page views",
          facts["page_rows"][-1]["label"] == story.OTHER_PAGES
          and sum(r["views"] for r in facts["page_rows"]) == facts["total_views"],
          facts["page_rows"])
    with_creative = gr.build_group(ATTRIBUTION, DELIVERY, OTT)
    for x in with_creative.campaigns:
        x.details = {"creative": "Dynamic ad, personalized to the store."}
    with_creative.campaigns[0].details = {}
    check("What ran names the creative when the roster has it, even with a store missing it",
          story.creative_line(with_creative) and story.creative_line(with_creative)[0]
          == f"One ad, personalized {len(with_creative.stores)} ways."
          and story.creative_line(g) is None, story.creative_line(with_creative))

    # Store takeaways: one call, each checked against its own store's facts.
    by_store = {r["store"].store_id: story.store_facts(g, r, board["median"]["rate"])
                for r in rows[:3]}
    ids = list(by_store)
    f0 = by_store[ids[0]]
    good = f"{f0['impressions']:,} impressions reached your audience."

    def numbers(texts, payload):
        import re
        def found(blob):
            return {t.rstrip(".").replace(",", "") for t in re.findall(r"\d[\d,.]*%?", blob)}
        allowed = found(str(payload))
        return [("takeaway", t) for _label, text in texts for t in sorted(found(text) - allowed)]

    calls = []

    def call(prompt):
        calls.append(prompt)
        return {"takeaways": {ids[0]: good, ids[1]: "987,654 households shopped your site.",
                              ids[2]: "Your audience shopped the lot."}}, None

    texts, rejected, error = gt.draft(G, "November 2026", by_store, call_json=call,
                                      number_check=numbers)
    check("one model call for the whole group", len(calls) == 1
          and all(f["name"] in calls[0] for f in by_store.values()))
    check("a takeaway that passes is used", texts[ids[0]] == good, texts[ids[0]])
    check("a figure not in the store's facts falls back to the code-built sentence",
          texts[ids[1]] == story.store_takeaway(by_store[ids[1]])
          and any("987654" in why for why in rejected[ids[1]]), rejected.get(ids[1]))
    check("wording the report never uses falls back too",
          texts[ids[2]] == story.store_takeaway(by_store[ids[2]]) and ids[2] in rejected)
    none, _r, _e = gt.draft(G, "November 2026", by_store)
    check("with no model call every store gets its code-built sentence",
          none == {sid: story.store_takeaway(f) for sid, f in by_store.items()})
    failed, _r, err = gt.draft(G, "November 2026", by_store,
                               call_json=lambda p: (None, "no response"))
    check("a failed call falls back for every store", failed == none and err == "no response")
    south_facts = story.store_facts(g, south, board["median"]["rate"])
    check("a store's campaigns are not in the facts a takeaway is written from",
          "campaigns" not in gt.payload(south_facts) and "campaign" not in gt.build_prompt(
              G, "November 2026", {"s": south_facts}).split("STORES:")[1].lower())
    check("a takeaway that sets a store's campaigns against each other is set aside",
          any("campaigns" in why for why in gt.problems(
              "Your Spanish campaign led your other campaign.", south_facts)))

    # The response fact a takeaway may state (Matt, 2026-12-14).
    def store(i=0, **over):
        base = {"name": f"QA-TEST Store {i}", "market": "Testville, VA", "impressions": 100000,
                "visitors": 300 + i, "rate": 0.02, "median_rate": 0.01, "rate_multiple": 2.0,
                "visitor_rate": 0.003 + i / 10000, "total_views": 1000,
                "service_views": 40 + 5 * i, "flagged": False, "page_rows": [],
                "viewed_models": [{"model": "Ford F-150", "views": 90},
                                  {"model": "Ford Mustang", "views": 40}],
                "vehicles": {"viewed": 200 + i, "sold": 60 + 2 * i, "new_viewed": 100,
                             "new_sold": 20 + i, "used_viewed": 100 + i, "used_sold": 40 + i},
                "sold_models": [{"model": "Ford F-150", "viewed": 50, "sold": 19 + i},
                                {"model": "Ford Mustang", "viewed": 20, "sold": 9}]}
        return {**base, **over}

    flagged = store(flagged=True, rate=0.1204, rate_multiple=8.5, lead="sold")
    built = story.store_takeaway(flagged)
    check("a store the review list flags gets no response figure in its takeaway",
          story.takeaway_response(flagged) is None
          and not any(w in built.lower() for w in ("household", "median", "12.04", "8.5x",
                                                    "site visit"))
          and "attributed_rate" not in gt.payload(flagged)
          and "households_that_visited_the_site" not in gt.payload(flagged), built)
    check("a drafted response figure for a flagged store is set aside",
          any("flagged" in why for why in gt.problems(
              "60 of the 200 vehicles your audience viewed have since sold. 12.04% of your ads "
              "were followed by a site visit, 8.5x the group median.", flagged))
          and any("flagged" in why for why in gt.problems(
              "60 of the 200 vehicles your audience viewed have since sold. 300 households "
              "visited your site.", flagged)))
    check("the review list's pixel and landing checks name their store",
          all(c.get("store_id") for c in g.checks
              if c["kind"] in story.RESPONSE_FLAG_KINDS)
          and story.response_flagged(g) == {c["store_id"] for c in g.checks
                                            if c["kind"] in story.RESPONSE_FLAG_KINDS})
    kinds = {m: (story.takeaway_response(store(rate_multiple=m, rate_rank=rank)) or ("",))[0]
             for m, rank in ((1.1, 9), (1.2, 5), (2.2, 3), (3.0, 2), (3.4, 2))}
    check("a multiple of the median is stated only from 1.2x to 3x",
          kinds == {1.1: "households", 1.2: "multiple", 2.2: "multiple", 3.0: "multiple",
                    3.4: "households"}, kinds)
    first = story.takeaway_response(store(rate_multiple=3.4, rate_rank=1))
    check("above 3x, only the first-ranked store gets rank wording, with no multiple",
          first == ("rank", "Your ads drew the strongest response in the group."), first)
    mid = store(lead="sold")
    check("a drafted multiple outside the band, or rank wording for another store, is set aside",
          gt.problems("60 of the 200 vehicles your audience viewed have since sold. 2.00% of "
                      "your ads were followed by a site visit, 2.0x the group median.", mid) == []
          and gt.problems("60 of the 200 vehicles your audience viewed have since sold. Ads "
                          "ran at 8.5x the group median.", mid)
          and gt.problems("60 of the 200 vehicles your audience viewed have since sold, the "
                          "strongest response in the group.", mid))

    # The opening fact varies by store; no kind opens more than six.
    many = story.plan_takeaways({f"s{i}": store(i) for i in range(18)})
    leads = [f["lead"] for f in many.values()]
    check("no more than six stores open on the same kind of fact",
          max(leads.count(k) for k in set(leads)) <= story.TAKEAWAY_LEAD_MAX
          and len(set(leads)) >= 3, {k: leads.count(k) for k in set(leads)})
    check("every code-built takeaway opens on its store's lead fact and passes its own checks",
          all(gt.opening_problem(story.store_takeaway(f), f) == ""
              and gt.problems(story.store_takeaway(f), f) == [] for f in many.values()),
          [(f["lead"], story.store_takeaway(f), gt.problems(story.store_takeaway(f), f))
           for f in many.values() if gt.problems(story.store_takeaway(f), f)][:2])
    bare = story.plan_takeaways({f"s{i}": store(i, vehicles=None, sold_models=[],
                                                service_views=0) for i in range(12)})
    bare_leads = [f["lead"] for f in bare.values()]
    check("with households the only fact, the stores past six open on their most-viewed models",
          bare_leads.count("households") == 6 and bare_leads.count("viewed_models") == 6
          and len(bare_leads) == 12, {k: bare_leads.count(k) for k in set(bare_leads)})
    service = store(lead="service")
    check("a drafted takeaway that opens on another fact is set aside",
          gt.opening_problem("60 of the 200 vehicles your audience viewed have since sold.",
                             service)
          and gt.opening_problem("Service pages drew 40 of your site's 1,000 page views.",
                                 service) == "")
    check("wording a takeaway never uses: served an ad, most-sold",
          gt.problems("60 of the 200 vehicles your audience viewed have since sold. 300 "
                      "households visited your site after being served an ad.", mid)
          and gt.problems("The most-sold models your audience viewed were the F-150 and "
                          "Mustang.", store(lead="top_models")))
    check("the second sentence never repeats a model named in the first",
          gt.repeated_models("60 of the 200 vehicles your audience viewed have since sold, led "
                             "by 19 F-150s and 9 Mustangs. The most-viewed models were the "
                             "F-150 and Mustang.", mid) in ("F-150", "Mustang")
          and gt.repeated_models("60 of the 200 vehicles your audience viewed have since sold, "
                                 "led by 19 F-150s. 300 households visited your site.", mid) == ""
          and all(gt.repeated_models(story.store_takeaway(f), f) == "" for f in many.values()))
    flagged_second = story.takeaway_second(flagged)
    check("a flagged store's second sentence is its new/used mix, not a response figure or a "
          "repeat of its models", flagged_second and flagged_second[0] == "new_used"
          and gt.problems(story.store_takeaway(flagged), flagged) == [],
          (flagged_second, gt.problems(story.store_takeaway(flagged), flagged)))
    one_store = story.plan_takeaways({"s": store(flagged=True)})["s"]
    check("a flagged store never opens on its households",
          one_store["lead"] != "households", one_store["lead"])

    import vehicle_models
    check("a page address the scan engine cannot read names no model",
          vehicle_models.clean_model("Unknown Vehicle") == ""
          and vehicle_models.is_placeholder("Unknown Vehicle")
          and not vehicle_models.is_placeholder("Ford F-150"))


def check_sports_and_zips():
    print("\n== Live sports and ZIP codes ==")
    import group_story as story
    import group_zip_map as gz

    def event(day, name, package, n, network="QA Net"):
        return SimpleNamespace(day=date(2026, 11, day), league="", network=network, event=name,
                               delivered_impressions=n, completed_impressions=n - 1, vcr=0.99,
                               rfpid="RFPID-900201" if "NFL" in package else "RFPID-900202",
                               package=package)

    def block(events):
        import attribution_import
        return SimpleNamespace(live_sports=SimpleNamespace(
            delivered_impressions=sum(e.delivered_impressions for e in events), vcr=0.99,
            events=events, by_network=[("QA Net", sum(e.delivered_impressions for e in events))],
            markets=[("Washington, D.C.", 1)], flight_goal=999999,
            games=lambda: attribution_import.aggregate_games(events)))

    named = block([event(9, "QA Home at QA Away", "LIVE NFL REGULAR SEASON", 600),
                   event(14, "QA State at QA Tech", "LIVE NCAAF REGULAR SEASON", 400)])
    facts = story.sports(named)
    check("live sports: impressions, completion, packages, networks, game days, named games",
          facts["impressions"] == 1000 and [p["package"] for p in facts["packages"]]
          == ["NFL", "College football"] and facts["networks"][0]["share"] == 1.0
          and len(facts["days"]) == 2 and facts["games"] == ["QA Home at QA Away",
                                                             "QA State at QA Tech"], facts)
    check("... never delivered against goal", "goal" not in str(facts).lower())
    check("... the market in a client's words", facts["market"] == "Washington, DC")
    unnamed = story.sports(block([event(9, "", "LIVE NFL REGULAR SEASON", 600)]))
    check("no game names: packages and networks only", unnamed["games"] == []
          and set(unnamed["packages"][0]) == {"package", "impressions"})
    check("a sport's tile never carries a game count",
          all("games" not in p for p in facts["packages"]))
    shows = block([event(9, "QA Home at QA Away", "LIVE NFL REGULAR SEASON", 600),
                   event(9, "QA Field Pass - QA Home at QA Away", "LIVE NFL REGULAR SEASON", 300),
                   event(9, "QA Playbook: QA Home at QA Away", "LIVE NFL REGULAR SEASON", 300),
                   event(14, "QA Pregame Show: QA State vs QA Tech", "LIVE NCAAF REGULAR SEASON",
                         300),
                   event(14, "QA Small at QA Tiny", "LIVE NCAAF REGULAR SEASON", 5)])
    check("a show around a game is never listed as a game, nor is a game with almost no "
          "impressions", story.sports(shows)["games"] == ["QA Home at QA Away"],
          story.sports(shows)["games"])
    check("no live sports block: no slide", story.sports(SimpleNamespace(live_sports=None)) is None)
    att = SimpleNamespace(
        delivered_impressions=1000, attributed_impressions=40, attributed_rate=0.04,
        attributed_unique_visitors=12,
        rfpid_breakdown=[{"rfpid": "RFPID-900201", "delivered_impressions": 600,
                          "attributed_impressions": 30},
                         {"rfpid": "RFPID-900202", "delivered_impressions": 400,
                          "attributed_impressions": 10}],
        by_url={f"https://www.{GROUP_SITE}/used/2025/make/model/1HGTESTVH00000001": 7,
                f"https://www.{GROUP_SITE}/": 3},
        by_recency={"00 - 03 DAYS": 30, "04 - 07 DAYS": 20, "08 - 11 DAYS": 50})
    with_att = story.sports(named, att)["attribution"]
    check("a live sports attribution export adds its headline figures",
          (with_att["rate"], with_att["visitors"], with_att["attributed"]) == (0.04, 12, 40))
    check("... the rate by package",
          {p["package"]: round(p["rate"], 3) for p in with_att["by_package"]}
          == {"NFL": 0.05, "College football": 0.025}, with_att["by_package"])
    check("... where sports viewers went",
          with_att["page_rows"][0] == {"label": "Vehicle pages", "views": 7, "share": 0.7}
          and with_att["page_total"] == 10, with_att["page_rows"])
    check("... and recency as a share only", with_att["week_share"] == 0.5)

    def zips(rows):
        return SimpleNamespace(by_zip=[SimpleNamespace(
            label=z, delivered_impressions=d, attributed_impressions=a) for z, d, a in rows])

    rows = [(f"2{i:04d}", 3000, 60) for i in range(1, 13)]
    rows += [("20999", 5000, 1500), ("20998", 400, 300)]
    flags = gz.outlier_checks(zips(rows))
    check("a ZIP far above the rest on real volume is on the review list",
          [f["subject"] for f in flags] == ["20999"], flags)
    check("a small ZIP is never rated", all(r["zip"] != "20998" for r in gz._rated(gz.zip_rows(
        zips(rows)))))
    check("too little to map: no slide", gz.group_map(zips(rows[:3])) is None)
    import targeting_map
    check("a place label drops its Census type",
          [targeting_map.plain_place_name(n) for n in
           ("Reston CDP", "Alexander City city", "Vienna town", "City")]
          == ["Reston", "Alexander City", "Vienna", "City"])


def check_page():
    print("\n== The page: behind the flag, and the rep can switch it off ==")
    import db
    db.fetch_audiences = lambda: (None, "stubbed for test isolation")
    import group_report_page
    check("the flag is off by default", not group_report_page.group_reports_enabled())
    from streamlit.testing.v1 import AppTest

    def run(flag):
        if flag:
            os.environ["GROUP_REPORTS"] = "1"
        else:
            os.environ.pop("GROUP_REPORTS", None)
        at = AppTest.from_file(str(REPO / "app.py"), default_timeout=300)
        at.session_state["authed"] = True
        at.session_state["page_choice"] = "Attribution reports"
        at.session_state["attr_attribution_upload_path"] = str(ATTRIBUTION_PATH)
        at.run()
        return at

    def labels(at):
        return [c.label for c in at.checkbox]

    def subheaders(at):
        return [s.value for s in at.subheader]

    off = run(False)
    check("flag off: no exception", not off.exception, off.exception)
    check("flag off: no group checkbox", "Build this as a group report" not in labels(off))
    check("flag off: the usual page carries on", "Group report" not in subheaders(off))
    on = run(True)
    check("flag on: no exception", not on.exception, on.exception)
    check("flag on: group mode is suggested", "Build this as a group report" in labels(on))
    check("flag on: the group section takes the page",
          "Group report" in subheaders(on) and "2. Confirm the client" not in subheaders(on),
          subheaders(on))
    buttons = [b.label for b in on.button]
    check("Generate is offered with guesses unconfirmed", "Generate group report" in buttons,
          buttons)
    box = next(c for c in on.checkbox if c.label == "Build this as a group report")
    box.uncheck().run()
    check("unticked: no exception", not on.exception, on.exception)
    # With the flag on and the scan engine installed, a report with vehicle
    # pages also offers the optional sold-vehicle scan ("Sold vehicles"); it
    # does nothing until the rep starts it. Everything else is the usual page.
    usual = [h for h in subheaders(on) if h != "Sold vehicles"]
    check("unticked: the usual report carries on, unchanged",
          "Group report" not in usual and usual == subheaders(off),
          (subheaders(on), subheaders(off)))
    os.environ.pop("GROUP_REPORTS", None)


def main():
    check_rfpid_cleaning()
    g = check_derivation()
    check_no_central_pixel()
    check_data_checks(g)
    check_scoreboard(g)
    check_text(g)
    check_roster()
    check_renamed_advertiser()
    check_profile_matching(g)
    check_deck(g)
    check_sold_vehicles()
    check_vehicle_rules()
    check_model_names()
    check_story(g)
    check_sports_and_zips()
    check_page()
    print()
    if failures:
        print(f"{len(failures)} FAILED:")
        for label in failures:
            print(f"  - {label}")
        sys.exit(1)
    print("All group report checks passed.")


if __name__ == "__main__":
    main()
