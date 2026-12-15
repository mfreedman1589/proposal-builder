"""The account-stores readers against one real account's files (local only:
tests/fixtures/account_stores/ is gitignored and never committed). Figures
and counts only; no client, store, dealer or site name appears in this file.

    python tests/test_account_stores_real.py
"""
import sys
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import openpyxl  # noqa: E402

import attribution_modeling as am  # noqa: E402
import contract_import as ci  # noqa: E402
import polk_zip_sales as pz  # noqa: E402

FIXTURES = REPO / "tests" / "fixtures" / "account_stores"
failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}" + (f"  -- {str(detail)[:300]}" if detail else ""))


def sheet(path, title_word):
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    ws = next(w for w in wb.worksheets if title_word.lower() in w.title.lower())
    return [tuple(r) for r in ws.iter_rows(values_only=True)]


def main():
    contract = FIXTURES / "contract.pdf"
    export = next(iter(sorted(FIXTURES.glob("*Attribution*(40).xlsx"))), None)
    delivery = next(iter(sorted(FIXTURES.glob("*OTT*.xlsx"))), None)
    modeling = next(iter(sorted(FIXTURES.glob("*Modeling*.xlsx"))), None)
    if not (contract.exists() and export and delivery and modeling):
        print("  SKIP  tests/fixtures/account_stores/ does not hold the account's files")
        return

    print("\n== The contract's ZIP lists ==")
    parsed = ci.parse_contract_pdf(str(contract))
    check("four geo targets with 34, 22, 5 and 5 ZIP codes",
          [len(t.zips) for t in parsed.targets] == [34, 22, 5, 5],
          [len(t.zips) for t in parsed.targets])
    check("the two five-ZIP lists are the contract's own",
          parsed.targets[2].zips == ["20120", "20151", "20152", "20171", "22033"]
          and parsed.targets[3].zips == ["20164", "20165", "20170", "20190", "20194"])
    check("the contract's RFPID is read", parsed.rfpid == "RFPID-261033", parsed.rfpid)
    lines = [(str(r[0]), str(r[2])) for r in sheet(delivery, "DETAILS BY CAMPAIGN")[1:]
             if r and str(r[0]).isdigit()]
    matched = ci.match_targets(parsed.targets, {geo for _id, geo in lines})
    by_line = {}
    for campaign_id, geo in lines:
        if geo in matched:
            by_line.setdefault(campaign_id, set()).add(len(matched[geo].zips))
    check("every store line's geo names, with and without the suffix, reach one ZIP list",
          by_line == {"2170088": {34}, "2170087": {22}, "2170089": {5}, "2170091": {5}}, by_line)
    check("the earlier contract's lines have no list here",
          not any(geo in matched for cid, geo in lines if cid.startswith("2082")))

    print("\n== Polk sales by ZIP ==")
    files = []
    for path in sorted(FIXTURES.glob("*.xlsx")):
        try:
            files.append(pz.parse_polk_zip_sales(str(path)))
        except pz.PolkZipParseError:
            pass
    dealers = sorted({f.dealer for f in files})
    check("six files hold four dealers", len(files) == 6 and len(dealers) == 4,
          (len(files), len(dealers)))
    stores = {d: d.title() for d in dealers}           # each dealer's own name as its store
    combined = [f for f in files if f.total == 1198]
    own = [f for f in files if f.total != 1198]
    assigned, review = pz.assign_to_stores(own, stores)
    totals = sorted(f.total for f in assigned.values())
    check("the four dealers' own files: 409, 439, 789 and 818 sales",
          totals == [409, 439, 789, 818] and not review, (totals, review))
    by_total = {f.total: f for f in assigned.values()}
    check("the stores' largest ZIP codes by sales: 40 in 20105, 44 in 20164",
          by_total[789].sales.get("20105") == 40 and by_total[439].sales.get("20164") == 44
          and max(by_total[789].sales, key=by_total[789].sales.get) == "20105")
    check("the two combined files carry one dealer's name and are the same data",
          len(combined) == 2 and combined[0].sales == combined[1].sales
          and combined[0].dealer == by_total[409].dealer)
    _a, review = pz.assign_to_stores(own + combined, stores)
    check("uploaded beside that dealer's own file, a combined file is a review line, not data",
          len(review) == 1 and "409" in review[0] and "1,198" in review[0], review)

    print("\n== Modeled months ==")
    advertiser = str(sheet(export, "ADVERTISER")[1][0])
    modeled = am.for_advertiser(am.parse_modeling_sheet(str(modeling)), advertiser)
    june, july = date(2026, 6, 1), date(2026, 7, 1)
    check("June and July are modeled: central values 34,006 and 36,354",
          sorted(modeled) == [june, july] and modeled[june].attributed_modeled == 34006
          and modeled[july].attributed_modeled == 36354, modeled)
    # The export's own monthly figures: its monthly rate times the month's
    # delivered impressions (read here straight from the workbooks).
    delivered = {}
    for row in sheet(delivery, "IMPRESSION DELIVERY")[1:]:
        if row and row[0] is not None:
            day = row[0]
            delivered[(day.year, day.month)] = delivered.get((day.year, day.month), 0) + int(row[1])
    rates = {(r[0].year, r[0].month): float(r[1])
             for r in sheet(export, "CONVERSIO_4")[1:] if r and r[0] is not None}
    observed = {date(y, m, 1): rates[(y, m)] * n for (y, m), n in delivered.items()
                if (y, m) in rates}
    total_attributed = int(sheet(export, "Untitled Widget")[1][1])
    total_delivered = sum(delivered.values())
    check("the delivery export totals 5,117,981 impressions", total_delivered == 5117981,
          total_delivered)
    whole = am.lift(total_attributed, modeled, observed_by_month=observed)
    check("campaign to date with June and July modeled: 7.06%",
          f"{total_attributed * whole / total_delivered:.2%}" == "7.06%",
          total_attributed * whole / total_delivered)

    def period_rate(months):
        seen = sum(observed[date(2026, m, 1)] for m in months)
        factor = am.lift(seen, modeled, date(2026, months[0], 1), date(2026, months[-1], 28),
                         observed_by_month=observed)
        return seen * factor / sum(delivered[(2026, m)] for m in months)

    check("6.01% May to August, 8.82% September to November",
          f"{period_rate([5, 6, 7, 8]):.2%}" == "6.01%"
          and f"{period_rate([9, 10, 11]):.2%}" == "8.82%",
          (period_rate([5, 6, 7, 8]), period_rate([9, 10, 11])))
    households = int(sheet(export, "Untitled Widget_1")[1][0])
    check("households: 13,188 scaled by the same lift is about 14,500",
          households == 13188 and am.about_households(households, whole) == 14500,
          am.about_households(households, whole))
    check("the footnote names the two months",
          am.footnote(am.modeled_months_in(modeled))
          == "June and July website response is modeled.")

    print()
    print("== The account build ==")
    import account_stores as acc
    import attribution_import as ai
    att = ai.parse_attribution_export(str(export))
    dlv = ai.parse_delivery_export(str(delivery))
    check("one advertiser with several lines and sites is suggested as stores in one account",
          acc.looks_like_account(att, dlv))
    first = acc.build_account(att, dlv, modeled=modeled)
    zips = {}
    for store in first.stores:
        geos = [g for cid in first.account["store_lines"][store.store_id]
                for g in first.account["lines"][cid].geos]
        found = ci.match_targets(parsed.targets, geos)
        if found:
            zips[store.store_id] = next(iter(found.values())).zips
    g = acc.build_account(att, dlv, modeled=modeled, store_zips=zips)
    a = g.account
    by_line = {cid: sid for sid, ids in a["store_lines"].items() for cid in ids}
    check("four store lines by Campaign ID: 4,615,810 impressions from May 7 to Nov 30",
          sorted(by_line) == ["2170087", "2170088", "2170089", "2170091"]
          and a["stores_total"]["impressions"] == 4615810
          and (a["stores_total"]["start"], a["stores_total"]["end"])
          == (date(2026, 5, 7), date(2026, 11, 30)), a["stores_total"])
    check("the January contract (502,171 impressions) is in the totals, not the store rows",
          a["other_impressions"] == 502171 and len(a["other_lines"]) == 3
          and g.totals["impressions"] == 5117981)
    shown = {cid: g.store(sid).campaigns[0].impressions for cid, sid in by_line.items()}
    check("each store line's impressions",
          shown == {"2170088": 1536376, "2170087": 1536398, "2170091": 771315,
                    "2170089": 771721}, shown)
    rates = {cid: a["rates"][sid] for cid, sid in by_line.items()}
    check("the two stores on one audience line share 7.88%; the store alone on its line: 5.50%",
          f"{rates['2170087']['rate']:.2%}" == f"{rates['2170088']['rate']:.2%}" == "7.88%"
          and rates["2170087"]["basis"] == "shared"
          and f"{rates['2170091']['rate']:.2%}" == "5.50%"
          and rates["2170091"]["basis"] == "line",
          {c: (r["rate"], r["basis"]) for c, r in rates.items()})
    check("the audience that also ran in January is footnoted as the audience's rate",
          rates["2170089"]["basis"] == "audience"
          and sum(1 for n in acc.rate_footnotes(g) if n.startswith("†")) == 1)
    check("all four stores 7.21%; campaign to date 7.06%; about 14,500 households",
          f"{a['stores_total']['rate']:.2%}" == "7.21%" and f"{g.totals['rate']:.2%}" == "7.06%"
          and g.totals["visitors"] == 14500 and g.totals["visitors_about"])
    check("the directional rates in ZIP codes only one of the two stores runs in: 5.8% and "
          "12.4%",
          f"{a['directional'][by_line['2170088']] * 100:.1f}" == "5.8"
          and f"{a['directional'][by_line['2170087']] * 100:.1f}" == "12.4", a["directional"])
    check("households reached in an average full month: 28,200, 26,900, 9,800 and 6,100",
          {cid: a["households_month"][sid] for cid, sid in by_line.items()}
          == {"2170088": 28200, "2170087": 26900, "2170091": 9800, "2170089": 6100})
    views = {cid: sum(g.site_visits[d] for d in g.store(sid).sites)
             for cid, sid in by_line.items()}
    check("each store's site is found by domain: 19,856, 22,940, 16,760 and 7,634 page views",
          views == {"2170088": 19856, "2170087": 22940, "2170091": 16760, "2170089": 7634}
          and g.totals["store_site_visits"] == 67190 and len(g.unassigned_sites) == 1, views)
    import group_story as story
    service = {cid: story.service_views(g, g.store(sid).sites) for cid, sid in by_line.items()}
    check("scheduling page views by store are 287, 292, 92 and 75: 746",
          {cid: v["scheduling"] for cid, v in service.items()}
          == {"2170088": 287, "2170087": 292, "2170091": 92, "2170089": 75},
          {cid: v["scheduling"] for cid, v in service.items()})
    check("service and parts page views by store: 530, 529, 243 and 135",
          {cid: v["total"] for cid, v in service.items()}
          == {"2170088": 530, "2170087": 529, "2170091": 243, "2170089": 135}
          and story.service(g)["total"]["total"] == 1437,
          {cid: v["total"] for cid, v in service.items()})

    polk = {}
    for f in files:
        if f.total == 1198:
            continue                                   # the combined files are not a store's
        words = {s.store_id: sum(w in f.dealer.lower() for w in s.name.lower()
                                 .replace("(", " ").replace(")", " ").split())
                 for s in g.stores}
        best = max(words.values())
        if best and list(words.values()).count(best) == 1:
            polk[max(words, key=words.get)] = f
    homes = {"2170088": "22030", "2170087": "20151", "2170089": "20151", "2170091": "20164"}
    tiered = acc.build_account(att, dlv, modeled=modeled, store_zips=zips, polk=polk,
                               store_points={by_line[c]: {"zip": z} for c, z in homes.items()})
    pages = {cid: tiered.account["zip_pages"].get(sid) for cid, sid in by_line.items()}
    check("every store with a ZIP list has a ZIP page: tiers for the two long lists",
          {c: p and p["mode"] for c, p in pages.items()}
          == {"2170088": "tiers", "2170087": "tiers", "2170089": "list", "2170091": "list"},
          {c: p and p["mode"] for c, p in pages.items()})
    f, c = pages["2170088"], pages["2170087"]
    check("the 34-ZIP store: A tier at 8.1% and B tier of 11 ZIP codes at 4.3%",
          f and f"{f['a']['rate']:.1%}" == "8.1%" and f"{f['b']['rate']:.1%}" == "4.3%"
          and f["b"]["count"] == 11, f and (f["a"], f["b"]))
    check("the 22-ZIP store: A tier of 13 ZIP codes at 8.8%, B tier at 5.3%",
          c and f"{c['a']['rate']:.1%}" == "8.8%" and f"{c['b']['rate']:.1%}" == "5.3%"
          and c["a"]["count"] == 13, c and (c["a"], c["b"]))
    check("its largest sales ZIP code (40 sales) is outside its list and goes to the A tier",
          c and c["new"][0]["zip"] == "20105" and c["new"][0]["sales"] == 40
          and c["new"][0]["tier"] == "A", c and c["new"][:1])
    check("a ZIP code on the sister store's list is not suggested: the 34-ZIP store's one new "
          "ZIP code is 20110",
          f and [r["zip"] for r in f["new"]] == ["20110"], f and [r["zip"] for r in f["new"]])
    check("stores of other makes keep their suggestions (six each)",
          all(len(pages[c]["new"]) == 6 for c in ("2170089", "2170091")),
          {c: len(pages[c]["new"]) for c in ("2170089", "2170091")})

    months = a["months"]
    mo = acc.momentum(months)
    check("eleven months with February to April off air; June and July modeled",
          len(months) == 11 and [m["month"].month for m in months if not m["on_air"]] == [2, 3, 4]
          and [m["month"].month for m in months if m["modeled"]] == [6, 7])
    check("momentum: 6.01% May to August against 8.82% September to November, the three "
          "strongest months",
          f"{mo['early'][2]:.2%}" == "6.01%" and f"{mo['late'][2]:.2%}" == "8.82%"
          and (mo["early"][0].month, mo["early"][1].month, mo["late"][0].month,
               mo["late"][1].month) == (5, 8, 9, 11) and mo["strongest"], mo)
    import analyst_scan as scan
    check("no sold-vehicle scan is offered for this campaign-to-date period",
          scan.scan_availability(*g.period, on=date(2026, 12, 15))[0] is False)

    if failures:
        print(f"\n{len(failures)} FAILED:")
        for label in failures:
            print(f"  - {label}")
        sys.exit(1)
    print("\nAll real account-stores checks passed.")


if __name__ == "__main__":
    main()
