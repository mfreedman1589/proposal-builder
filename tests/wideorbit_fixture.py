"""A synthetic Wide Orbit Campaign Schedule Report (.xlsx), written on demand.

Real client schedules are gitignored and never reach CI. The tests that only
need *a* schedule to drive the form (not Wide Orbit's own formats, which
tests/test_wideorbit.py reads from the real exports, locally) use this one:
the same sheet layout wideorbit._parse_campaign_schedule_xlsx reads, a
QA-TEST campaign, made-up programs and figures.

The figures are chosen, not copied: the expected totals below are stated
here by hand so a test can hold the parser and the form to them, rather
than to whatever the parser returned.

    from wideorbit_fixture import schedule_path, EXPECTED
"""
import atexit
import os
import tempfile
from datetime import date, timedelta
from pathlib import Path

FILENAME = "qa_test_campaign_schedule.xlsx"
STATION = "WUSA"                      # the station's call sign is what maps the line to DC
FLIGHT_START = date(2026, 9, 7)       # a Monday
WEEKS = 12                            # 9/07 .. 11/23, three calendar months
DEMO = "A25-54"

# (day/time, program, rate, weeks with one spot each, impressions per spot)
PROGRAMS = [
    ("M-F 5:00a-7:00a", "QA-TEST Morning News", 400.0, range(0, 12), 20000),
    ("M-F 6:00p-6:30p", "QA-TEST Evening News", 900.0, (0, 1, 2, 3, 6, 7, 8, 9), 45000),
    ("Su 1:00p-4:15p", "QA-TEST Football Game", 6000.0, (0, 2, 5, 9), 150000),
    ("Sa 7:00p-8:00p", "QA-TEST Weekend Magazine", 650.0, (1, 3, 5, 7, 9, 11), 30000),
]
# Weeks 4 and 10 carry only the morning show; nothing is bought twice a week.

# Worked by hand from the table above.
#   spots: 12 + 8 + 4 + 6 = 30
#   cost:  12*400 + 8*900 + 4*6000 + 6*650 = 4,800 + 7,200 + 24,000 + 3,900 = 39,900
#   imps:  12*20,000 + 8*45,000 + 4*150,000 + 6*30,000
#          = 240,000 + 360,000 + 600,000 + 180,000 = 1,380,000
EXPECTED = {
    "station": STATION,
    "programs": 4,
    "total_spots": 30,
    "gross_cost": 39900.0,
    "impressions": 1380000.0,
    "cpm": round(39900.0 / 1380000.0 * 1000, 2),     # 28.91
    "reach": 41.2,
    "frequency": 2.6,
    "demo_label": DEMO,
    "flight_start": FLIGHT_START,
    "flight_end": FLIGHT_START + timedelta(days=7 * WEEKS - 1),
    "weeks": WEEKS,
    "active_months": 3,
}


def write_campaign_schedule(path):
    """Write the workbook to `path` and return it."""
    import openpyxl

    weeks = [FLIGHT_START + timedelta(days=7 * i) for i in range(WEEKS)]
    end = EXPECTED["flight_end"]
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Campaign Schedule"

    # The header block: one "Label:<padding>value" cell per line, padded with
    # non-breaking spaces the way Wide Orbit pads its own.
    pad = "\xa0" * 6
    for r, line in enumerate([
            f"Campaign:{pad}QA-TEST Fall Campaign 2026",
            f"Market(s):{pad}Washington, DC",
            f"Spot Length(s):{pad}:30",
            f"Campaign Dates:{pad}{FLIGHT_START:%m/%d/%y}-{end:%m/%d/%y}",
            f"Book(s):{pad}QA-TEST Book",
            f"AE/SR:{pad}QA-TEST Seller",
            f"Exported:{pad}08/20/26",
    ], start=2):
        sheet.cell(r, 2, line)

    header_row = 11
    labels = (["Property", "Day/Time", "Program Name", "Book", "Length", "Rate"]
              + [f"{w.month}/{w.day:02d}" for w in weeks]
              + ["Spots", "Totals $", "Rtg", "CPP", "IMPs", "CPM"])
    for offset, label in enumerate(labels):
        sheet.cell(header_row, 2 + offset, label)
    col = {label: 2 + offset for offset, label in enumerate(labels)}
    week_col = {i: 8 + i for i in range(WEEKS)}

    r = header_row + 1
    for time, program, rate, bought, per_spot in PROGRAMS:
        bought = list(bought)
        spots = len(bought)
        cost, imps = rate * spots, per_spot * spots
        sheet.cell(r, col["Property"], STATION)
        sheet.cell(r, col["Day/Time"], time)
        sheet.cell(r, col["Program Name"], program)
        sheet.cell(r, col["Book"], "QA-TEST Book")
        sheet.cell(r, col["Length"], ":30")
        sheet.cell(r, col["Rate"], rate)
        for i in bought:
            sheet.cell(r, week_col[i], 1)
        sheet.cell(r, col["Spots"], spots)
        sheet.cell(r, col["Totals $"], cost)
        sheet.cell(r, col["Rtg"], round(spots * 0.8, 1))
        sheet.cell(r, col["CPP"], round(rate / 0.8, 2))
        sheet.cell(r, col["IMPs"], imps)                 # raw, as this report writes them
        sheet.cell(r, col["CPM"], round(cost / imps * 1000, 2))
        r += 1

    sheet.cell(r, col["Rate"], "Totals")
    sheet.cell(r, col["Spots"], EXPECTED["total_spots"])
    sheet.cell(r, col["Totals $"], EXPECTED["gross_cost"])
    sheet.cell(r, col["Rtg"], 24.0)
    sheet.cell(r, col["IMPs"], EXPECTED["impressions"])
    sheet.cell(r, col["CPM"], EXPECTED["cpm"])
    # Footer lines land in the Property column, as in a real export; the
    # parser has to stop at the totals row rather than read them as programs.
    sheet.cell(r + 2, col["Property"], "QA-TEST audience estimates. Synthetic test data.")

    summary = book.create_sheet("General Summary")
    for offset, label in enumerate(["General", "Spots", "Imps", "Reach", "Freq"]):
        summary.cell(3, 2 + offset, label)
    summary.cell(4, 2, f"Total ({DEMO})")
    summary.cell(4, 3, EXPECTED["total_spots"])
    summary.cell(4, 4, EXPECTED["impressions"])
    summary.cell(4, 5, EXPECTED["reach"])
    summary.cell(4, 6, EXPECTED["frequency"])

    book.save(str(path))
    return Path(path)


_written = None


def schedule_path():
    """The workbook, written once per process into a temp folder."""
    global _written
    if _written is None or not _written.exists():
        folder = Path(tempfile.mkdtemp(prefix="qa_test_wideorbit_"))
        _written = write_campaign_schedule(folder / FILENAME)
        atexit.register(_cleanup, folder)
    return _written


def _cleanup(folder):
    try:
        for item in Path(folder).iterdir():
            os.remove(item)
        os.rmdir(folder)
    except OSError:
        pass
