"""An optional group roster (a campaign manager's workbook) read into rows
that pre-fill a group profile: store name, homepage, RFPID, campaign type.

Pure: a path in, rows out. The roster is never required, and nothing in it
can stop a report: a workbook this module cannot read comes back as no rows
plus a sentence saying so.

The header row is found by its column names, wherever it sits and on
whichever tab. RFPIDs are cleaned of the whitespace a pasted cell carries
(tabs, newlines, non-breaking spaces); a blank or repeated RFPID and a
"do not air" row are ordinary rows, not errors.
"""
import re
from datetime import date, datetime

import openpyxl

from group_report import clean_rfpid

_DO_NOT_AIR = re.compile(r"do\s*not\s*air|not\s+airing|paused\s+indefinitely", re.I)
_ZIP = re.compile(r"\b(\d{5})(?:-\d{4})?\b")


def _header(cell):
    return re.sub(r"\s+", " ", str(cell or "")).strip().lower()


def _columns(header_row):
    """{field: column index} for the columns this module reads, or None when
    the row is not a roster header (it needs a store and an RFPID column)."""
    found = {}
    for i, cell in enumerate(header_row):
        text = _header(cell)
        if not text:
            continue
        if text in ("store", "store name", "dealer", "dealership", "location", "advertiser"):
            found.setdefault("store", i)
        elif text in ("rfpid", "rfp id", "rfpid #", "rfp"):
            found.setdefault("rfpid", i)
        elif "homepage" in text or text in ("website", "site", "store url", "url", "store website"):
            found.setdefault("homepage", i)
        elif text in ("campaign", "campaign type", "type"):
            found.setdefault("campaign_type", i)
        elif text in ("month", "period", "flight month"):
            found.setdefault("month", i)
        elif "address" in text:
            found.setdefault("address", i)
        elif text in ("notes", "note", "comments", "status"):
            found.setdefault("notes", i)
        elif "impressions" in text and "retarget" not in text:
            found.setdefault("impressions", i)
        elif text in ("market", "dma"):
            found.setdefault("market", i)
    return found if "store" in found and "rfpid" in found else None


def _month_of(value):
    if isinstance(value, (datetime, date)):
        return (value.year, value.month)
    match = re.search(r"(20\d\d)[-/ ]?(\d{1,2})", str(value or ""))
    return (int(match.group(1)), int(match.group(2))) if match else None


def parse_roster(path, month=None, zip_to_market=None):
    """(rows, note). rows: [{"store", "rfpid", "homepage", "campaign_type",
    "market", "active"}]; note: None, or one plain sentence when nothing
    could be read.

    `month` (a date) keeps only that month's rows when the roster has a
    month column and carries that month. `zip_to_market(zip)` turns the
    store address's ZIP into a market name; without it, or without an
    address, the market is left blank."""
    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    except Exception as exc:                                              # noqa: BLE001
        return [], f"The roster couldn't be opened as an Excel file ({exc})."
    wanted = (month.year, month.month) if month else None
    best = []
    for ws in wb.worksheets:
        rows = _sheet_rows(ws, wanted, zip_to_market)
        if len(rows) > len(best):
            best = rows
    if not best:
        return [], ("No roster table was found: it needs a row with a Store column and an RFPID "
                    "column. The report is built from the exports alone.")
    return best, None


def _sheet_rows(ws, wanted, zip_to_market):
    columns, out = None, []
    for raw in ws.iter_rows(values_only=True):
        if columns is None:
            columns = _columns(raw)
            continue

        def cell(name):
            i = columns.get(name)
            return raw[i] if i is not None and i < len(raw) else None

        store = re.sub(r"\s+", " ", str(cell("store") or "")).strip()
        if not store or store.lower() in ("total", "totals", "store"):
            continue
        notes = str(cell("notes") or "")
        impressions = cell("impressions")
        zero = isinstance(impressions, (int, float)) and impressions == 0
        market = re.sub(r"\s+", " ", str(cell("market") or "")).strip()
        if not market and zip_to_market is not None:
            zips = _ZIP.findall(str(cell("address") or ""))
            if zips:
                try:
                    market = zip_to_market(zips[-1]) or ""
                except Exception:                                         # noqa: BLE001
                    market = ""
        out.append({"store": store, "rfpid": clean_rfpid(cell("rfpid")),
                    "homepage": str(cell("homepage") or "").strip(),
                    "campaign_type": re.sub(r"\s+", " ", str(cell("campaign_type") or "")).strip(),
                    "market": market, "month": _month_of(cell("month")),
                    "active": not (_DO_NOT_AIR.search(notes) or zero)})
    if wanted and any(r["month"] == wanted for r in out):
        out = [r for r in out if r["month"] == wanted]
    else:
        # No month column, or not this month: each store/RFPID once, the
        # latest row winning.
        latest = {}
        for row in out:
            latest[(row["store"].lower(), row["rfpid"], row["campaign_type"].lower())] = row
        out = list(latest.values())
    for row in out:
        row.pop("month", None)
    return out
