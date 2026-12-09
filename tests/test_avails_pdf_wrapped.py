"""A wrapped Product Details table parses (avails_pdf_import).

When an audience name is long, the export narrows the other Product Details
columns and wraps them: the header prints "Geography" over "Excluded", the
line's id prints "RFPI" over "-NNNNNNN", the product "PREM" over "OTT/CTV".
The table then reaches the page frame, and pdfplumber returns it inside the
page's outer table (header on the fourth row, padded with empty columns)
instead of as a table of its own. The importer used to stop there with
"Couldn't find a Product Details table on page N".

Runs in CI on the synthetic QA-TEST document from tests/avails_pdf_fixture.py,
whose expected values are stated by hand there. The real document this was
found on is checked in tests/test_avails_pdf_import.py (local only).

    python tests/test_avails_pdf_wrapped.py
"""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pdfplumber  # noqa: E402

import avails_pdf_import as api  # noqa: E402
from avails_pdf_fixture import EXPECTED, avails_path  # noqa: E402

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}{'  -- ' + str(detail) if detail else ''}")
        failures.append(label)


def main():
    path = avails_path()
    needed = ("Geography Included", "Audience Target", "Impressions")

    print("The fixture really is the wrapped layout (read with pdfplumber, not the importer)")
    with pdfplumber.open(path) as pdf:
        page = pdf.pages[EXPECTED["wrapped_page"] - 1]
        text = page.extract_text() or ""
        tables = page.extract_tables()
    first_rows = [[str(c or "").strip() for c in t[0]] for t in tables if t and t[0]]
    check("no table on the wrapped page starts with the Product Details header "
          "(what the importer used to require)",
          not any(all(n in row for n in needed) for row in first_rows), first_rows)
    check("the header splits 'Geography Excluded' over two lines",
          "Geography Excluded" not in text and "\nExcluded\n" in text, text[:400])
    check("the RFPI id is split from its number", "RFPI -9000002 None" not in text
          and "\n-9000002 " in text, text[:600])
    check("the product is split over two lines", "RFPI PREM PREM TV -" in text, text[:600])

    print("\nThe document parses")
    doc = api.parse_avails_pdf(str(path))
    check("RFPID", doc.rfpid == EXPECTED["rfpid"], doc.rfpid)
    check("advertiser", doc.advertiser == EXPECTED["advertiser"], doc.advertiser)
    check("agency", doc.agency == EXPECTED["agency"], doc.agency)
    check("flight", (doc.flight_start, doc.flight_end) == EXPECTED["flight"],
          (doc.flight_start, doc.flight_end))
    check("header total", doc.total_impressions == EXPECTED["total_impressions"],
          doc.total_impressions)
    check("two groups", len(doc.groups) == len(EXPECTED["groups"]), len(doc.groups))
    check("the groups' impressions add up to the header total",
          sum(g.impressions for g in doc.groups) == EXPECTED["total_impressions"],
          [g.impressions for g in doc.groups])

    for label, group, want in zip(("ordinary page", "wrapped page"), doc.groups, EXPECTED["groups"]):
        print(f"\n{label}")
        check("RFPI id, rejoined", group.rfpi == want["rfpi"], group.rfpi)
        check("audience on one line", group.audience_text == want["audience"],
              repr(group.audience_text))
        check("impressions", group.impressions == want["impressions"], group.impressions)
        check("one row, one period", group.row_count == 1 and len(group.periods) == 1,
              (group.row_count, group.periods))
        check("the period is the flight, with the row's impressions",
              len(group.periods) == 1
              and (group.periods[0].start, group.periods[0].end) == EXPECTED["flight"]
              and group.periods[0].impressions == want["impressions"], group.periods)
        check("radius geography", group.geo_kind == api.GEO_KIND_RADIUS, group.geo_kind)
        check("geography name on one line", group.geo_name == EXPECTED["geo_name"],
              repr(group.geo_name))
        check("radius miles", group.radius_miles == EXPECTED["radius_miles"], group.radius_miles)
        check("ZIP list", group.zips == EXPECTED["zips"], group.zips)

    print("\nA page with no Product Details header still says so")
    header, rows = api._find_product_details_table(
        [[["Product Summary", None], ["Product", "Package"], ["PREM OTT/CTV", "PREM TV - RON"]]])
    check("no header row, nothing returned", header is None and rows is None, (header, rows))

    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        return 1
    print("A wrapped Product Details table parses to the same result as an unwrapped one.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
