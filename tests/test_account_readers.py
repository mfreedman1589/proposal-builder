"""The three readers behind a campaign-to-date report for stores inside one
account: a contract's ZIP lists (contract_import), Polk sales by ZIP
(polk_zip_sales) and the attribution modeling workbook
(attribution_modeling). Synthetic QA-TEST data throughout; the real files
are local only (tests/test_account_stores_real.py).

    python tests/test_account_readers.py
"""
import sys
import tempfile
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import openpyxl  # noqa: E402

import attribution_modeling as am  # noqa: E402
import contract_import as ci  # noqa: E402
import polk_zip_sales as pz  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="account_readers_"))
failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}" + (f"  -- {str(detail)[:300]}" if detail else ""))


# A contract's tables as pdfplumber returns them: one "Zip Codes" table per
# geo target, the second target's list continued on the next page without
# its header, and address numbers that look like ZIP codes in the names.
HEADER = ["RFPI", "Geography", "GEO Target Name", "Included Zip Codes", "Excluded Zip Codes"]
CONTRACT_TABLES = [
    [["Product Summary", None, None, None, None]],
    [["RFPI", "Exception", "Start Date", "End Date", "Product", "Package", "Geography Included",
      "Geography Excluded", "Impressions", "Net CPM", "Net Cost"],
     ["RFPI -900001", "None", "05/07/2026", "05/31/2026", "PREM OTT/CTV", "PREM TV - RON",
      "Zip Option - 5 Mile Radius 10100 Test St-Northtown", "", "218,750", "32.00", "$ 7,000.00"]],
    [["Zip Codes", None, None, None, None], HEADER,
     ["RFPI -900001, RFPI\n-900002", "", "Zip Option - 5 Mile Radius\n10100 Test St-Northtown",
      "20001,20002,20003,20004,20005,20006,\n20007,20008,20009,20010,20011,20012", "20099"],
     ["", None, None, None, None]],
    [["Zip Codes", None, None, None, None], HEADER, ["", "", "", "3 of 7", ""]],
    [["", None, None, None, None],
     ["RFPI -900003, RFPI\n-900004", "", "Zip Option - 5 Mile Radius 20200\nAuto Park Cir-Southtown",
      "20101,20102,20103,\n20104,20105", ""]],
    [["Zip Codes", None, None, None, None], HEADER,
     ["RFPI -900005", "", "Zip Option - 5 Mile Radius 20200 Auto Park", "20201,20202", ""]],
]


def check_contract():
    print("\n== A contract's ZIP lists ==")
    targets = ci.targets_from_tables(CONTRACT_TABLES)
    check("one target per geo name, with its ZIP codes in order",
          [(t.name, len(t.zips)) for t in targets]
          == [("Zip Option - 5 Mile Radius 10100 Test St-Northtown", 12),
              ("Zip Option - 5 Mile Radius 20200 Auto Park Cir-Southtown", 5),
              ("Zip Option - 5 Mile Radius 20200 Auto Park", 2)],
          [(t.name, len(t.zips)) for t in targets])
    check("a list that continues on the next page is read without its header",
          targets[1].zips == ["20101", "20102", "20103", "20104", "20105"])
    check("an address number in the name is never a ZIP code, and excluded ZIP codes stay apart",
          "10100" not in targets[0].zips and "20200" not in targets[1].zips
          and targets[0].excluded == ["20099"] and "20099" not in targets[0].zips)
    check("each target keeps its RFPIs", targets[0].rfpis == ["900001", "900002"])
    lines = ["Zip Option - 5 Mile Radius 10100 Test St",            # suffix dropped mid-flight
             "Zip Option - 5 Mile Radius 10100 Test St-Northtown",
             "Zip Option - 5 Mile Radius 20200 Auto Park Cir",
             "Zip Option - 5 Mile Radius 20200 Auto Park-Southtown",
             "Zip Option - Zip List 2026"]
    matched = ci.match_targets(targets, lines)
    check("a delivery line's geo matches its target on the stem, with or without the suffix",
          [len(matched[n].zips) for n in lines[:4]] == [12, 12, 5, 2],
          {n: len(t.zips) for n, t in matched.items()})
    check("two addresses that share their first words are different targets",
          matched[lines[2]] is not matched[lines[3]])
    check("a line with no list in the contract gets none", lines[4] not in matched)
    check("a pasted list is read in order, each ZIP code once",
          ci.parse_zip_paste("20001, 20002\n20003 20001; 2000 200044") == ["20001", "20002",
                                                                           "20003"])
    not_pdf = TMP / "not_a_contract.pdf"
    not_pdf.write_text("QA-TEST not a pdf")
    try:
        ci.parse_contract_pdf(str(not_pdf))
        check("a file that is not a PDF is refused in plain words", False)
    except ci.ContractParseError as exc:
        check("a file that is not a PDF is refused in plain words", "paste" in str(exc).lower())


def polk_file(name, dealer, rows, market="QA-TEST MARKET"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Sale Zip Code", "Dealer", "Dealer - YoY - Total Vol"])
    for row in rows:
        ws.append(list(row))
    wb.create_sheet("Sheet 2").append([dealer])
    third = wb.create_sheet("Sheet 3")
    third.append(["DEALER_DMA (Custom SQL Query2)"])
    third.append([market])
    path = TMP / name
    wb.save(path)
    return str(path)


def check_polk():
    print("\n== Polk sales by ZIP ==")
    north = pz.parse_polk_zip_sales(polk_file(
        "a.xlsx", "QA-TEST MOTORS NORTHTOWN FORD",
        [("20001", 40, 999), ("20002", 10, -5), ("01581", 1, 1), ("20003", 0, -1),
         (20105, 4, 2)]))
    check("sales are read by buyer ZIP code; a ZIP with none is left out",
          north.sales == {"20001": 40, "20002": 10, "01581": 1, "20105": 4} and north.total == 55,
          north.sales)
    check("the year-over-year column is never read",
          999 not in north.sales.values() and not hasattr(north, "yoy"))
    check("the dealer and market come from inside the file",
          north.dealer == "QA-TEST MOTORS NORTHTOWN FORD" and north.market == "QA-TEST MARKET")
    check("the share of sales in a set of ZIP codes",
          abs(north.share(["20001", "20002", "29999"]) - 50 / 55) < 1e-9)
    # The file NAMED for the Ford store holds the Lincoln dealer.
    lincoln = pz.parse_polk_zip_sales(polk_file(
        "QA-TEST southtown Ford.xlsx", "QA-TEST MOTORS SOUTHTOWN LINCOL", [("20101", 6, 0)]))
    combined = pz.parse_polk_zip_sales(polk_file(
        "b.xlsx", "QA-TEST MOTORS SOUTHTOWN LINCOL", [("20101", 6, 0), ("20102", 30, 0)]))
    chevy = pz.parse_polk_zip_sales(polk_file("c.xlsx", "QA-TEST MOTORS CHEVROLET",
                                              [("20201", 44, 0)]))
    stores = {"n": "QA-TEST Motors Ford of Northtown", "s": "QA-TEST Motors Ford of Southtown",
              "l": "QA-TEST Motors Lincoln of Southtown", "c": "QA-TEST Motors Chevrolet"}
    assigned, review = pz.assign_to_stores([north, lincoln, chevy], stores)
    check("a file goes to the store its dealer name matches, whatever the file is called",
          {sid: f.dealer for sid, f in assigned.items()}
          == {"n": north.dealer, "l": lincoln.dealer, "c": chevy.dealer} and not review,
          ({sid: f.dealer for sid, f in assigned.items()}, review))
    assigned, review = pz.assign_to_stores([lincoln, combined], stores)
    check("two files for one dealer: the first is used and the review list says so",
          assigned["l"] is lincoln and len(review) == 1 and "Two Polk files" in review[0]
          and "6 and 36" in review[0], review)
    again, review = pz.assign_to_stores([lincoln, lincoln], stores)
    check("the same file twice is not a review line", again["l"] is lincoln and not review)
    plain = {"n": "Ford (Northtown)", "s": "Ford (Southtown)", "l": "Lincoln (Southtown)"}
    group_files = [pz.sales_from_rows([("Sale Zip Code", "Dealer"), ("20001", 3)],
                                      dealer=name, source=name)
                   for name in ("QA-TEST GROUP NORTHTOWN FORD", "QA-TEST GROUP SOUTHTOWN FORD",
                                "QA-TEST GROUP SOUTHTOWN LINCOLN")]
    assigned, review = pz.assign_to_stores(group_files, plain)
    check("the words every dealer name shares are not needed in a store's name",
          {sid: f.dealer.split()[-2:] for sid, f in assigned.items()}
          == {"n": ["NORTHTOWN", "FORD"], "s": ["SOUTHTOWN", "FORD"],
              "l": ["SOUTHTOWN", "LINCOLN"]} and not review, (assigned, review))
    alone, review = pz.assign_to_stores(group_files[:1], plain)
    check("one file alone still needs its whole dealer name", not alone and len(review) == 1)
    stray = pz.sales_from_rows([("Sale Zip Code", "Dealer"), ("20001", 3)],
                               dealer="QA-TEST OTHER DEALER", source="stray")
    assigned, review = pz.assign_to_stores([stray], stores)
    check("a file that fits no store is left out, with a review line",
          not assigned and len(review) == 1 and "no store" in review[0], review)
    assigned, review = pz.assign_to_stores([stray], stores, chosen={"stray": "s"})
    check("the rep's own choice of store wins", assigned == {"s": stray} and not review)
    try:
        pz.sales_from_rows([("ZIP", "Units"), ("20001", 3)])
        check("a workbook without the two columns is refused", False)
    except pz.PolkZipParseError:
        check("a workbook without the two columns is refused", True)


def modeling_file():
    wb = openpyxl.Workbook()
    wb.active.title = "Request Sheet"
    for month, rows in (("JUNE 2026", [("900", "QATV", "QA-TEST Motors & QA-TEST Southtown",
                                        600000, 20000, "31,000 – 36,000", "~34,000", 1800,
                                        "3,600 – 3,700", "~3,650", "Low", "note"),
                                       ("901", "QATV", "QA-TEST Other Advertiser", 100, 5,
                                        "6 – 8", "~7", 1, "1 – 2", "~2", "Good", "note")]),
                        ("JULY 2026", [("900", "QATV", "QA-TEST Motors & QA-TEST Southtown",
                                        600000, 17500, "36,000 – 36,000", "~36,000", 1300,
                                        "2,700 – 2,700", "~2,700", "Low", "note")])):
        ws = wb.create_sheet(f"{month.split()[0].title()} Completed Accounts")
        ws.append([month])
        ws.append(["Advertiser ID", "Station", "Advertiser", "Impressions",
                   "Attributed impressions (observed)", "Attributed impressions (estimated range)",
                   "Attributed impressions (central value)", "Unique visitors (observed)",
                   "Unique visitors (estimate range)", "Unique visitors (central value)",
                   "Confidence", "Guidance / reason"])
        for row in rows:
            ws.append(list(row))
    path = TMP / "modeling.xlsx"
    wb.save(path)
    return str(path)


def check_modeling():
    print("\n== Modeled months ==")
    rows = am.parse_modeling_sheet(modeling_file())
    mine = am.for_advertiser(rows, "QA-TEST Motors & QA-TEST Southtown")
    june, july = date(2026, 6, 1), date(2026, 7, 1)
    check("each modeled month is read with its central value, not its range",
          sorted(mine) == [june, july] and mine[june].attributed_modeled == 34000
          and mine[june].attributed_observed == 20000 and mine[july].attributed_modeled == 36000
          and mine[june].visitors_modeled == 3650, mine)
    check("another advertiser's rows are not this one's",
          am.for_advertiser(rows, "QA-TEST Nobody") == {}
          and list(am.for_advertiser(rows, "QA-TEST Other Advertiser")) == [june])
    # Observed for the whole campaign: 300,000 attributed. The model adds
    # 14,000 in June and 18,500 in July.
    whole = am.lift(300000, mine)
    check("a period's lift is modeled attributed over observed attributed",
          abs(whole - 332500 / 300000) < 1e-9, whole)
    check("a period before the modeled months has no lift, and one that ends in June has "
          "June's only",
          am.lift(50000, mine, date(2026, 1, 1), date(2026, 4, 30)) == 1.0
          and abs(am.lift(100000, mine, date(2026, 5, 7), date(2026, 6, 30)) - 1.14) < 1e-9)
    own = am.lift(300000, mine, observed_by_month={june: 21000, july: 18000})
    check("the report's own monthly figures are what the central value replaces",
          abs(own - (300000 + 13000 + 18000) / 300000) < 1e-9, own)
    check("households are scaled by the lift and rounded to the nearest hundred, never added "
          "month by month",
          am.about_households(13188, 1.0958) == 14500
          and am.about_households(13188, 1.0958) != 13188 + mine[june].visitors_modeled)
    check("one small footnote names the modeled months",
          am.footnote(am.modeled_months_in(mine)) == "June and July website response is modeled."
          and am.footnote(am.modeled_months_in(mine, date(2026, 7, 1))) ==
          "July website response is modeled."
          and am.footnote([]) == "")
    try:
        am.parse_modeling_sheet(polk_file("not_modeling.xlsx", "QA-TEST", [("20001", 1, 1)]))
        check("another workbook is refused", False)
    except am.ModelingParseError:
        check("another workbook is refused", True)


def main():
    check_contract()
    check_polk()
    check_modeling()
    if failures:
        print(f"\n{len(failures)} FAILED:")
        for label in failures:
            print(f"  - {label}")
        sys.exit(1)
    print("\nAll account reader checks passed.")


if __name__ == "__main__":
    main()
