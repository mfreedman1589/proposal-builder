"""Polk sales by ZIP: the company's Polk dashboard export for one dealer.

One workbook per dealer: the dealer's new-vehicle sales by buyer ZIP code,
year to date ("Sale Zip Code", "Dealer"), the dealer's name on the second
sheet and its market on the third. The sales are the dealer's own, not tied
to a campaign: every slide that shows them says so (`FOOTNOTE`).

The export's year-over-year column is never read.

A file belongs to the store its dealer name matches (`assign_to_stores`);
file names are not used (a file named for one store has been seen holding
another's dealer). Pure apart from `parse_polk_zip_sales`, which opens the
workbook.
"""
import re
from dataclasses import dataclass, field

ZIP_HEADER = "sale zip code"
SALES_HEADER = "dealer"
FOOTNOTE = ("Sales: all of the store's new-vehicle sales by buyer ZIP code, year to date (Polk); "
            "they are not tied to the campaign.")
_STOP = {"of", "the", "and", "inc", "llc"}


class PolkZipParseError(Exception):
    """The file is not a Polk sales-by-ZIP export; the message is written
    for a rep."""


@dataclass
class PolkZipSales:
    dealer: str = ""
    market: str = ""
    sales: dict = field(default_factory=dict)        # {zip: sales}, zero rows left out
    source: str = ""

    @property
    def total(self):
        return sum(self.sales.values())

    def share(self, zips):
        """The share of the dealer's sales in a set of ZIP codes, or None
        with no sales."""
        return sum(self.sales.get(z, 0) for z in zips) / self.total if self.total else None


def _norm(value):
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip()


def _zip(value):
    text = _norm(value)
    if re.fullmatch(r"\d+(?:\.0+)?", text):
        text = text.split(".")[0].zfill(5)
    return text if re.fullmatch(r"\d{5}", text) else ""


def sales_from_rows(rows, dealer="", market="", source=""):
    """PolkZipSales from the first sheet's rows (header first). Only the ZIP
    and sales columns are read."""
    rows = [tuple(r or ()) for r in rows]
    header = [_norm(c).lower() for c in (rows[0] if rows else ())]
    if ZIP_HEADER not in header or SALES_HEADER not in header:
        raise PolkZipParseError(
            "That file isn't a Polk sales-by-ZIP export: its first sheet needs a \"Sale Zip "
            "Code\" column and a \"Dealer\" column.")
    zip_col, sales_col = header.index(ZIP_HEADER), header.index(SALES_HEADER)
    sales = {}
    for row in rows[1:]:
        if max(zip_col, sales_col) >= len(row):
            continue
        z = _zip(row[zip_col])
        try:
            n = int(float(row[sales_col] or 0))
        except (TypeError, ValueError):
            continue
        if z and n > 0:
            sales[z] = sales.get(z, 0) + n
    return PolkZipSales(dealer=_norm(dealer), market=_norm(market), sales=sales, source=source)


def parse_polk_zip_sales(path, source_name=None):
    import openpyxl
    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    except Exception as exc:                                              # noqa: BLE001
        raise PolkZipParseError("That file could not be opened as an Excel workbook.") from exc
    sheets = wb.worksheets
    rows = list(sheets[0].iter_rows(values_only=True)) if sheets else []

    def first_value(sheet, skip_header=False):
        values = [_norm(r[0]) for r in sheet.iter_rows(values_only=True) if r and _norm(r[0])]
        values = values[1:] if skip_header and len(values) > 1 else values
        return values[0] if values else ""

    dealer = first_value(sheets[1]) if len(sheets) > 1 else ""
    market = first_value(sheets[2], skip_header=True) if len(sheets) > 2 else ""
    return sales_from_rows(rows, dealer, market, source_name or str(path))


def _tokens(name):
    return [t for t in re.findall(r"[a-z0-9]+", str(name or "").lower()) if t not in _STOP]


def _same(a, b):
    """Two name tokens that are one word: equal, or one a cut-off of the
    other (the export trims a long dealer name: "LINCOL")."""
    short, long_ = sorted((a, b), key=len)
    return a == b or (len(short) >= 4 and long_.startswith(short))


def shared_words(dealers):
    """The words every one of two or more different dealer names has (a
    group's own name): they tell no store from another, so a store's name
    need not carry them."""
    sets = [set(_tokens(d)) for d in dict.fromkeys(dealers) if _tokens(d)]
    return set.intersection(*sets) if len(sets) >= 2 else set()


def match_score(dealer, store_name, ignore=()):
    """How many of the dealer name's words the store's name has, or 0 unless
    every one of them is there. `ignore` are words left out of the dealer's
    name first (`shared_words`)."""
    dealer_tokens, store_tokens = _tokens(dealer), _tokens(store_name)
    dealer_tokens = [t for t in dealer_tokens if t not in ignore] or dealer_tokens
    if not dealer_tokens:
        return 0
    hits = sum(1 for d in dealer_tokens if any(_same(d, s) for s in store_tokens))
    return hits if hits == len(dealer_tokens) else 0


def assign_to_stores(files, stores, chosen=None):
    """({store_id: PolkZipSales}, [review line]) for uploaded files.

    `stores` is {store_id: store name}; `chosen` is the rep's own
    {source: store_id} and wins. A file goes to the one store that has every
    word of its dealer name, leaving out the words all the uploaded dealers
    share (the group's name). Two files for one dealer: the first is used and
    a review line names both. A file that fits no store, or more than one,
    is left unassigned with a review line."""
    chosen = chosen or {}
    assigned, review, seen_dealer = {}, [], {}
    common = shared_words([f.dealer for f in files])
    for f in files:
        store_id = chosen.get(f.source)
        if store_id is None:
            scores = {sid: match_score(f.dealer, name, common) for sid, name in stores.items()}
            best = max(scores.values(), default=0)
            winners = [sid for sid, score in scores.items() if score == best and best]
            if len(winners) != 1:
                review.append(
                    f"Polk file for \"{f.dealer or f.source}\" matches "
                    f"{'no store' if not winners else 'more than one store'}. Pick its store.")
                continue
            store_id = winners[0]
        if store_id in assigned:
            first = seen_dealer[store_id]
            line = (f"Two Polk files name the dealer \"{f.dealer}\" ({first.total:,} and "
                    f"{f.total:,} sales). The first one is used. Remove the one that is not "
                    f"{stores.get(store_id, 'this store')}'s.")
            if first.sales != f.sales and line not in review:
                review.append(line)
            continue
        assigned[store_id] = f
        seen_dealer[store_id] = f
    return assigned, review
