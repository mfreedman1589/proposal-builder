"""Modeled website response for the months the tracking pixel under-recorded
(June and July 2026): the "Attribution Modeling Request List" workbook.

Each "<Month> Completed Accounts" sheet has one row per advertiser: the
month's impressions, the attributed impressions and unique visitors the
pixel observed, and the modeled central values. A report that covers a
modeled month replaces that month's observed attributed impressions with
the central value.

Rows that can't be split by month (an audience, a creative, a ZIP code, the
deduplicated household count) are scaled by the lift of the period they
cover (`lift`): modeled attributed over observed attributed for that period.
Households are never added month by month (a household would be counted once
for every month it visited); the deduplicated count is scaled and shown as
"about", rounded to the nearest hundred (`about_households`).

The deck carries one small footnote (`footnote`) and never calls out the
scaling. Pure apart from `parse_modeling_sheet`, which opens the workbook.
"""
import re
from dataclasses import dataclass
from datetime import date

_MONTHS = {name: i + 1 for i, name in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"))}
_STOP = {"the", "and", "of", "inc", "llc", "direct"}


class ModelingParseError(Exception):
    """The file is not the modeling workbook; the message is written for a rep."""


@dataclass
class ModeledMonth:
    month: date                       # first day of the month
    advertiser: str = ""
    advertiser_id: str = ""
    impressions: int = 0
    attributed_observed: int = 0
    attributed_modeled: int = 0
    visitors_observed: int = 0
    visitors_modeled: int = 0
    confidence: str = ""

    @property
    def added(self):
        """Attributed impressions the model adds to what the pixel observed
        (never negative)."""
        return max(0, self.attributed_modeled - self.attributed_observed)


def _norm(value):
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip()


def _int(value):
    digits = re.sub(r"[^\d.]", "", _norm(value).split("–")[0].split(" - ")[0])
    try:
        return int(round(float(digits)))
    except ValueError:
        return 0


def _month_of(text):
    match = re.search(r"\b([A-Za-z]+)\s+(20\d\d)\b", _norm(text))
    if match and match.group(1).lower() in _MONTHS:
        return date(int(match.group(2)), _MONTHS[match.group(1).lower()], 1)
    return None


def _column(header, *words, without=()):
    for i, cell in enumerate(header):
        if all(w in cell for w in words) and not any(w in cell for w in without):
            return i
    return None


def months_from_rows(rows, title=""):
    """[ModeledMonth] from one month sheet's rows. The month is read from the
    sheet's first rows (or `title`); the header row is the one with an
    "Advertiser ID" column."""
    rows = [tuple(r or ()) for r in rows]
    month = None
    for row in rows[:3]:
        month = month or _month_of(row[0] if row else "")
    month = month or _month_of(title)
    head_at = next((i for i, r in enumerate(rows[:8])
                    if any(_norm(c).lower() == "advertiser id" for c in r)), None)
    if month is None or head_at is None:
        return []
    header = [_norm(c).lower() for c in rows[head_at]]
    cols = {
        "id": _column(header, "advertiser id"),
        "name": next((i for i, c in enumerate(header) if c == "advertiser"), None),
        "impressions": next((i for i, c in enumerate(header) if c == "impressions"), None),
        "att_obs": _column(header, "attributed", "observed"),
        "att_mod": _column(header, "attributed", "central"),
        "vis_obs": _column(header, "uniq", "observed"),
        "vis_mod": _column(header, "uniq", "central"),
        "confidence": _column(header, "confidence"),
    }
    if cols["name"] is None or cols["att_obs"] is None or cols["att_mod"] is None:
        return []

    def cell(row, key):
        i = cols[key]
        return row[i] if i is not None and i < len(row) else None

    out = []
    for row in rows[head_at + 1:]:
        name = _norm(cell(row, "name"))
        if not name:
            continue
        out.append(ModeledMonth(
            month=month, advertiser=name, advertiser_id=_norm(cell(row, "id")).split(".")[0],
            impressions=_int(cell(row, "impressions")),
            attributed_observed=_int(cell(row, "att_obs")),
            attributed_modeled=_int(cell(row, "att_mod")),
            visitors_observed=_int(cell(row, "vis_obs")),
            visitors_modeled=_int(cell(row, "vis_mod")),
            confidence=_norm(cell(row, "confidence"))))
    return out


def parse_modeling_sheet(path):
    """Every modeled advertiser-month in the workbook's "Completed Accounts"
    sheets."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    except Exception as exc:                                              # noqa: BLE001
        raise ModelingParseError("That file could not be opened as an Excel workbook.") from exc
    out = []
    for ws in wb.worksheets:
        if "completed" in ws.title.lower():
            out += months_from_rows(list(ws.iter_rows(values_only=True)), ws.title)
    if not out:
        raise ModelingParseError(
            "That file isn't the attribution modeling workbook: it has no \"Completed "
            "Accounts\" sheet with modeled values.")
    return out


def _tokens(name):
    return {t for t in re.findall(r"[a-z0-9]+", str(name or "").lower()) if t not in _STOP}


def for_advertiser(rows, advertiser):
    """{month: ModeledMonth} for one advertiser: the rows under its exact
    name, else under a name that shares every word of the shorter one."""
    want = _tokens(advertiser)
    exact = [r for r in rows if _tokens(r.advertiser) == want]
    close = exact or [r for r in rows if want and _tokens(r.advertiser)
                      and (want <= _tokens(r.advertiser) or _tokens(r.advertiser) <= want)
                      and len(want & _tokens(r.advertiser)) >= 2]
    names = {r.advertiser for r in close}
    if len(names) > 1 and not exact:
        return {}                      # two different advertisers fit: the rep picks
    return {r.month: r for r in close}


def lift(attributed_observed, modeled, start=None, end=None, observed_by_month=None):
    """The factor a period's observed attributed figures are scaled by:
    (observed + what the model adds in the modeled months inside the period)
    over observed. `modeled` is {month: ModeledMonth}; a month counts when it
    falls inside the months [start, end] touch. What the model adds to a
    month is its central value less the attributed impressions the report's
    own export shows for that month (`observed_by_month`, {month:
    attributed}); without that, less the workbook's own observed figure.
    1.0 with nothing to add."""
    if not attributed_observed:
        return 1.0
    added = 0
    for month in modeled_months_in(modeled, start, end):
        row = modeled[month]
        seen = (observed_by_month or {}).get(month)
        added += max(0, row.attributed_modeled - seen) if seen is not None else row.added
    return (attributed_observed + added) / attributed_observed


def modeled_months_in(modeled, start=None, end=None):
    """The modeled months inside a period, in order."""
    return sorted(m for m in (modeled or {})
                  if (start is None or (m.year, m.month) >= (start.year, start.month))
                  and (end is None or (m.year, m.month) <= (end.year, end.month)))


def about_households(households, factor):
    """The deduplicated household count scaled by the period's lift, to the
    nearest hundred. Shown as "about"."""
    return int(round(households * factor / 100.0)) * 100


def footnote(months):
    """"June and July website response is modeled.", or "" with none."""
    names = [m.strftime("%B") for m in months]
    if not names:
        return ""
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f"{joined} website response is modeled."
