"""The Auto-Sales Analyst's "Full Analysis" CSV for a group or account
report: one row per page address, with its dealer, page category, vehicle
and sold status.

A group report counts vehicles by its own rules (analyst_scan.vehicle_view),
so this module turns the file into the same vehicle pages a built-in scan
stores, cleaned on the way in so an older file still comes out right:

  * A row whose address is several addresses joined together ("%0A" between
    them) is split into its addresses, and none of them is counted as sold:
    the file's status belongs to no one of them.
  * A vehicle is its VIN. With no VIN it is the 12-character listing ID its
    address ends in, so one vehicle listed under /new, /used and /cpo, or on
    two sites, is one vehicle in the group line. With neither, the page is
    its own vehicle.
  * A row belongs to the store its Dealer column names (the rep may
    reassign a dealer); each store counts the vehicles viewed on its own
    pages.

Pure apart from `parse_full_analysis`, which opens the file.
"""
import csv
import re

import vehicle_models

_VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
_LISTING_RE = re.compile(r"-([0-9a-f]{12})/?$", re.I)
_JOIN_RE = re.compile(r"%0A|\n|\r", re.I)
REQUIRED = ("page url", "category", "dealer")


class AnalystCsvError(Exception):
    """The file is not a Full Analysis CSV; the message is written for a rep."""


def site_key(dealer):
    """The key a dealer's pages carry in place of a domain."""
    return f"dealer:{dealer}"


def _clean_url(part):
    part = part.strip()
    return re.sub(r"^(https?):/(?!/)", r"\1://", part)


def split_addresses(value):
    """The addresses in one Page Url cell: one, or several when the cell
    joined them."""
    return [u for u in (_clean_url(p) for p in _JOIN_RE.split(str(value or ""))) if u]


def vehicle_key(url, vin=""):
    """What makes a page one vehicle: its VIN, else the listing ID its
    address ends in, else "" (the page is its own vehicle)."""
    vin = str(vin or "").strip().upper()
    if _VIN_RE.match(vin):
        return vin
    match = _LISTING_RE.search(str(url or "").split("?")[0].split("#")[0])
    return match.group(1).lower() if match else ""


def _model(url, name):
    model = vehicle_models.model_from_url(url)
    if model:
        return model
    text = re.sub(r"^\s*(?:19|20)\d\d\s+", "", str(name or ""))
    words = text.split()[:2]
    return vehicle_models.clean_model(" ".join(words)) if len(words) == 2 else ""


def dealer_by_site(rows):
    """{site: dealer name} from the file's rows: the Dealer each site's pages
    carry most often. What names a site's row in "Stores and sites" when the
    account has no saved stores."""
    counts = {}
    for raw in rows or []:
        row = {str(k or "").strip().lower(): v for k, v in raw.items()}
        dealer = str(row.get("dealer") or "").strip()
        if not dealer:
            continue
        for url in split_addresses(row.get("page url")):
            host = re.sub(r"^https?://", "", str(url).strip().lower()).split("/")[0]
            host = host.split("@")[-1].split(":")[0]
            host = host[4:] if host.startswith("www.") else host
            if host:
                counts.setdefault(host, {}).setdefault(dealer, 0)
                counts[host][dealer] += 1
    return {site: max(by, key=lambda d: (by[d], d)) for site, by in counts.items()}


def read_dealer_by_site(path):
    """`dealer_by_site` for a Full Analysis CSV on disk; {} when unreadable."""
    try:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            return dealer_by_site(list(csv.DictReader(handle)))
    except Exception:                                                     # noqa: BLE001
        return {}


# The date the Analyst file was run feeds the deck's "as of" line. The file
# says it in a column, when it has one, or in its name; a file that says
# neither leaves the date to the rep (2026-12-17).
RUN_DATE_COLUMNS = ("run date", "run_date", "report date", "report_date", "scan date",
                    "scan_date", "scanned on", "scanned_on", "generated", "generated on",
                    "generated_on", "as of", "as_of", "date run", "date_run")
_DATE_PATTERNS = (
    (re.compile(r"(?<!\d)(20\d\d)[-_.](\d{1,2})[-_.](\d{1,2})(?!\d)"), ("y", "m", "d")),
    (re.compile(r"(?<!\d)(\d{1,2})[-_./](\d{1,2})[-_./](20\d\d)(?!\d)"), ("m", "d", "y")),
    (re.compile(r"(?<!\d)(20\d\d)(\d\d)(\d\d)(?!\d)"), ("y", "m", "d")),
)


def _date_in(text):
    """The first calendar date written in `text`, or None. A time alone
    ("12_18 PM") is not a date."""
    from datetime import date
    for pattern, order in _DATE_PATTERNS:
        for match in pattern.finditer(str(text or "")):
            parts = dict(zip(order, (int(g) for g in match.groups())))
            try:
                return date(parts["y"], parts["m"], parts["d"])
            except ValueError:
                continue
    return None


def run_date(rows=None, file_name=""):
    """The date the Analyst file was run, from the file itself: a run-date
    column (`RUN_DATE_COLUMNS`, its first dated value), else a date in the
    file's name. None when the file carries neither."""
    for raw in rows or []:
        row = {str(k or "").strip().lower(): v for k, v in raw.items()}
        for column in RUN_DATE_COLUMNS:
            found = _date_in(row.get(column))
            if found:
                return found
        break                       # the column is on every row or on none
    return _date_in(file_name)


def read_run_date(path, file_name=""):
    """`run_date` for a Full Analysis CSV on disk; None when unreadable."""
    try:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            first = next(csv.DictReader(handle), None)
    except Exception:                                                     # noqa: BLE001
        first = None
    return run_date([first] if first else [], file_name)


def pages_from_rows(rows):
    """({"pages": [[site key, vehicle key, state, type, model, page views]],
    "dealers": [dealer, in the file's order], "rows": vehicle rows read,
    "joined": rows that were several addresses}) from the file's rows
    (dicts keyed by its header)."""
    pages, dealers, read, joined = [], [], 0, 0
    for raw in rows:
        row = {str(k or "").strip().lower(): v for k, v in raw.items()}
        # What the page IS: the file's own Category has already been
        # de-duplicated (a car viewed on two stores' sites keeps "VDP" on one
        # row and reads "Other" on the rest), which took those cars off the
        # other stores' rows. "Traffic Category" is the page's real kind, and
        # is what the engine's own count reads (found 2026-12-17: 179 / 149
        # viewed here against the engine's 186 / 151 on one file).
        kind_of_page = str(row.get("traffic category") or row.get("category") or "")
        if "vdp" not in kind_of_page.lower():
            continue
        dealer = str(row.get("dealer") or "").strip()
        if not dealer:
            continue
        read += 1
        if dealer not in dealers:
            dealers.append(dealer)
        try:
            views = int(float(row.get("attributed unique visitors") or 0))
        except (TypeError, ValueError):
            views = 0
        addresses = split_addresses(row.get("page url"))
        several = len(addresses) > 1 or bool(_JOIN_RE.search(str(row.get("page url") or "")))
        joined += 1 if several else 0
        status = str(row.get("sold_status") or "")
        sold = str(row.get("is sold") or "").strip().lower() == "true" or status.startswith("SOLD")
        state = "E" if several else "S" if sold else "A" if status.startswith("Available") else "E"
        for url in addresses:
            kind = str(row.get("type") or "").strip().lower()
            if several or kind not in ("new", "used"):
                kind = "new" if re.search(r"/new[/-]", url.lower()) else "used"
            pages.append([site_key(dealer), vehicle_key(url, "" if several else row.get("vin")),
                          state, "N" if kind == "new" else "U",
                          _model(url, "" if several else row.get("vehicle name")), views])
    return {"pages": pages, "dealers": dealers, "rows": read, "joined": joined}


def parse_full_analysis(path):
    try:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
    except Exception as exc:                                              # noqa: BLE001
        raise AnalystCsvError("That file could not be read as a CSV.") from exc
    header = {str(k or "").strip().lower() for k in (rows[0] if rows else {})}
    if not all(name in header for name in REQUIRED):
        raise AnalystCsvError(
            "That file isn't the Auto-Sales Analyst's Full Analysis CSV: it needs Page Url, "
            "Category and Dealer columns.")
    return pages_from_rows(rows)


def match_dealers(dealers, stores, chosen=None):
    """({dealer: store_id}, [dealer with no store]). `stores` is {store_id:
    name}; `chosen` is the rep's own {dealer: store_id} and wins. A dealer
    goes to the store with the same name (ignoring case and punctuation)."""
    def norm(name):
        return " ".join(re.findall(r"[a-z0-9]+", str(name or "").lower()))

    by_name = {norm(name): sid for sid, name in stores.items()}
    out, loose = {}, []
    for dealer in dealers:
        sid = (chosen or {}).get(dealer) or by_name.get(norm(dealer))
        if sid in stores:
            out[dealer] = sid
        else:
            loose.append(dealer)
    return out, loose
