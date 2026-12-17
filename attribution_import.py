"""attribution_import.py -- parse a Premion Website Attribution export and
its (optional) companion Delivery export into one shape apiece.

Pure -- no Streamlit, no DB. `parse_attribution_export(path)` and
`parse_delivery_export(path)` each return their own dataclass or raise
AttributionParseError with a message aimed at a seller, the same convention
as wideorbit.py / avails_pdf_import.py / notes_file_import.py.

**Tabs are identified by header row, never by name** (ATTRIBUTION_ROADMAP_
ADDENDUM.md's own Phase 1 rule) -- the export tool emits "Untitled Widget",
"ATTRIBUTED RATE AND CONVERSIO_2" and similar auto-numbered names that carry
no meaning at all. Header text is normalized (BOM and non-breaking-space
stripped everywhere, not just at the ends -- "ATTRIBUTED RATE\xa0AND
CONVERSION " carries the NBSP mid-string -- whitespace collapsed, lowercased)
before any comparison.

**Four separate real gotchas found building this against real MW/Cardinal
exports, all load-bearing:**

1. Several dimension pairs share BYTE-IDENTICAL headers but different
   content -- a "ranked" tab (Attributed Rate, Conversion Rate, dimension
   name -- 3 columns, dimension LAST) and a "detail" tab (dimension name,
   Delivered/Attributed Impressions, Attributed Rate, Conversion Impressions/
   Rate -- 6 columns, dimension FIRST). Always take the fuller one; the
   ranked one is the same data, resorted, with less information. Since the
   dimension name column is always first in the detail tab and always last
   (or absent) in the ranked one, matching on the FULL expected header tuple
   (dimension name first) picks the right one without needing a separate
   "which is fuller" heuristic.
2. Three or four date-keyed tabs share the IDENTICAL header (Date |
   Delivered Impressions | Attributed Impressions | Attributed Rate |
   Conversion Impressions | Conversion Impressions Rate) and can only be
   told apart by the GAP between consecutive dates and, for the 1-day-gap
   case, a sum check: 1-day gaps ARE a weekday aggregate -- the dashboard's
   own "Day of Week" tab, named accurately -- CORRECTED 2026-09-10 from a
   wrong Phase 1 finding that called this "a trailing daily window of the
   most recent several calendar days." That finding was never checked
   against a sum: all three real fixtures on hand (WAEPA, MW, Cardinal)
   carry EXACTLY 7 rows here, and every one sums to the export's own
   headline delivered-impressions total to the last impression -- a real
   trailing window of arbitrary recent days could never do that. The 7
   dates are LABELS from one fixed reference calendar week (e.g. a real
   WAEPA pull labeled its rows Sep 9-15, 2026, though the flight itself ran
   March-June) -- resolve the real weekday via `date.weekday()` on each
   label, never trust the date's OWN calendar position. `_classify_date_
   series` uses the sum-equals-total signature as the actual discriminator
   now, not just the row count, so a differently-shaped 1-day-gap tab (none
   confirmed to exist, but not ruled out) still falls back to the old
   "daily" bucket rather than being misread as a weekday aggregate it isn't.
   7-day gaps are the weekly trend (the one that actually spans the
   reported period), ~28-31-day gaps are the monthly rollup. Classify each
   candidate independently by its own date deltas -- never by tab name or
   position.
3. An advertiser pixel can carry more than one RFPID. **Two real shapes,
   and only a rep can tell them apart -- this module no longer refuses
   either one.** A GLS/Twin Pine-style lifetime rollup (confirmed against
   two real samples, one with 180 RFPIDs, 180+ zips, years of history) and
   a WAEPA-style split IO (2 RFPIDs, 549,296 + 60,464 impressions, the
   SAME audiences/creatives, overlapping dates -- one campaign issued as
   two orders) look identical to this parser: it has no per-RFPID dates or
   per-RFPID dimension rows to tell them apart by. `result.rfpid_breakdown`
   carries every RFPID's own delivered/attributed/conversion figures (one
   entry even for an ordinary single-RFPID file, so a caller never has to
   special-case count==1); the caller decides, informed by the count and
   figures, whether to treat it as one campaign -- see `app.py`'s confirm
   gate. `result.rfpid` becomes a " + "-joined string when there's more
   than one, which nothing downstream parses structurally (confirmed --
   it's a display value only, unlike the avails-PDF importer's own RFPID,
   which IS a dedup key elsewhere).
4. The delivery export packs a count and a percentage into ONE string cell
   ("112320 - 12.24%") on several of its tabs, rather than two numeric
   columns. Parsed by `_split_count_pct`; a plain numeric cell (no "-")
   still works the same way.

**Conversions are a per-export OPTIONAL layer, not a fifth pair of MW/
Cardinal-shaped fields.** MW and Cardinal both carry the per-dimension
"Conversion Impressions"/"Conversion Impressions Rate" columns already
(`AttributionRow.conversion_impressions`/`.conversion_rate` predate WAEPA)
-- they are simply always zero there, columns present, no data. The real
signal that an export actually HAS conversions is the top-line "Attributed
Conversions"/"Sales Amount" widget: present with a real value on WAEPA
(37, $0), absent entirely on both MW and Cardinal (not present-and-zero --
genuinely missing as a tab). `has_conversions` is true only when that
widget tab exists AND its value is > 0 -- checking existence alone would
call it "present" on a hypothetical export that has the widget tab but
happened to convert zero times, which is a real, valid no-conversions
report and must read as one. `conversions_by_url` (`ATTRIBUTED CONVERSIONS
BY URL`) is the same idea, one level down -- report_assembly.py folds it
into the URL slide's own intent classes, tagged by the same
`classify_url_intent` the visits already use.

Nothing here resolves a client to a proposal, matches an advertiser name, or
draws a slide -- this module only ever reports what the export says.
"""
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

import openpyxl


class AttributionParseError(Exception):
    """Raised with a message intended for a seller, not a developer."""


# ---------------------------------------------------------------------------
# Header normalization + tab lookup
# ---------------------------------------------------------------------------

_INVISIBLE_RE = re.compile("[﻿\xa0]")
_WHITESPACE_RE = re.compile(r"\s+")


def _normalize_cell(value):
    text = _INVISIBLE_RE.sub(" ", str(value if value is not None else ""))
    return _WHITESPACE_RE.sub(" ", text).strip().lower()


# A stitched workbook (the interim format for stitched/projected exports
# until multi-file attribution exists -- a stitched heating workbook, 2026-11) puts the
# combined block first and the per-period blocks to its right, after a
# "Source period" column. Only the block left of it is the export.
_SOURCE_PERIOD = "source period"


def _sheet_header(ws):
    row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), None)
    if not row:
        return ()
    cells = [_normalize_cell(c) for c in row]
    if _SOURCE_PERIOD in cells:
        cells = cells[:cells.index(_SOURCE_PERIOD)]
    while cells and not cells[-1]:
        cells.pop()
    return tuple(cells)


def _sheet_rows(ws):
    """This sheet's data rows as plain dicts keyed by its own header (only
    the columns the header covers -- a stitched block to the right of a
    "Source period" column is never read)."""
    header = _sheet_header(ws)
    out = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        row = tuple(row or ())[:len(header)]
        if not row or all(c is None for c in row):
            continue
        out.append(dict(zip(header, row)))
    return out


# The stitched workbook's "Period Summary" tab: one row per source period,
# with the factor each period's figures were projected by (a tracking gap
# was filled with an estimate). It never feeds a total.
_PERIOD_SUMMARY = ("period", "delivered impressions")


def _parse_period_summary(wb):
    """[{"period", "impression_factor", "visitor_factor", "estimated"}] from a
    "Period Summary" tab, or []. A period is estimated when either factor
    isn't 1, or its reported figures differ from the ones used."""
    out = []
    for ws in wb.worksheets:
        header = _sheet_header(ws)
        if _normalize_cell(ws.title) != "period summary" and header[:2] != _PERIOD_SUMMARY:
            continue
        for row in _sheet_rows(ws):
            period = str(row.get("period") or "").strip()
            # Period rows carry figures; the notes below them and the
            # "... total" row don't.
            if (not period or row.get("delivered impressions") is None
                    or re.search(r"\btotal\b", period, re.IGNORECASE)):
                continue
            factors = [_clean_float(row.get(k)) if row.get(k) is not None else 1.0
                       for k in ("impression factor", "visitor factor")]
            pairs = [("reported attributed impressions", "attributed impressions"),
                     ("reported unique visitors", "unique visitors")]
            differs = any(row.get(a) is not None and row.get(b) is not None
                          and _clean_int(row.get(a)) != _clean_int(row.get(b)) for a, b in pairs)
            out.append({"period": period, "impression_factor": factors[0],
                        "visitor_factor": factors[1],
                        "estimated": differs or any(abs(f - 1.0) > 1e-9 for f in factors)})
        break
    return out


def _empty_core_tabs(wb, index, result):
    """The core tabs a usable export needs that came out empty, by the name
    a rep sees in Excel, or [] when the file is usable: the totals tab
    (delivered/attributed impressions) and at least one breakdown (audience,
    creative, market, ZIP or page URL)."""
    def tab(header, fallback):
        ws = _find_one(index, header)
        return f"\"{ws.title.strip()}\"" if ws is not None else f"{fallback} (not found)"
    failed = []
    if not result.delivered_impressions:
        failed.append(tab(_HEADLINE_A, "the delivered/attributed totals tab"))
    if not any((result.by_audience, result.by_creative, result.by_market, result.by_zip,
                result.by_url)):
        failed += [tab(("audience name",) + _DIMENSION_DETAIL_SUFFIX, "the audience tab"),
                   tab(_BY_URL, "the page-visits-by-URL tab")]
    return failed


def _index_by_header(wb):
    """{header_tuple: [worksheet, ...]} -- more than one sheet can share a
    header, which is the whole reason this exists rather than a plain dict.
    """
    index = {}
    for ws in wb.worksheets:
        index.setdefault(_sheet_header(ws), []).append(ws)
    return index


def _find_one(index, header):
    sheets = index.get(header)
    if not sheets:
        return None
    return sheets[0]


def _clean_int(value):
    if value is None:
        return 0
    try:
        return int(round(float(str(value).replace(",", "").strip())))
    except (TypeError, ValueError):
        return 0


def _clean_float(value):
    if value is None:
        return 0.0
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return 0.0


_COUNT_PCT_RE = re.compile(r"^\s*([\d,]+(?:\.\d+)?)\s*(?:-\s*([\d.]+)\s*%)?\s*$")


def _split_count_pct(value):
    """"112320 - 12.24%" -> (112320, 12.24); a bare number -> (n, None).
    The delivery export's own convention -- see gotcha 4 above.
    """
    if value is None:
        return 0, None
    match = _COUNT_PCT_RE.match(str(value))
    if not match:
        return _clean_int(value), None
    count = _clean_int(match.group(1))
    pct = float(match.group(2)) if match.group(2) else None
    return count, pct


def _date_gaps(dates):
    ordered = sorted({d for d in dates if d is not None})
    if len(ordered) < 2:
        return []
    return [(ordered[i + 1] - ordered[i]).days for i in range(len(ordered) - 1)]


_DAY_OF_WEEK_LABELS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _gaps_are_weekly_cadence(gaps):
    """True when every gap is a whole multiple of ~7 days and at least one
    gap is a genuine single week -- Netmaker Communications real find,
    2026-09-21: a weekly trend tab paused for 3 weeks mid-flight reports a
    21-day gap on the date it resumes, alongside its ordinary 7-day gaps.
    The OLD rule (`6 <= max_gap <= 8`) let one pause disqualify the whole
    tab, which is backwards -- the pause is a fact to surface (see
    `weekly_pause_facts`), not a reason to discard the only tab that spans
    the report period. Requiring at least one plain 7-day gap is what keeps
    a genuinely monthly series (gaps of 28-31, which are themselves
    nominally "~4x7") from being misread as weekly -- a monthly tab never
    has a single-week gap in it."""
    if not gaps or not (6 <= min(gaps) <= 8):
        return False
    for g in gaps:
        nearest = round(g / 7) * 7
        if nearest == 0 or abs(g - nearest) > 1:
            return False
    return True


def _classify_date_series(dates, row_sum, expected_total):
    """"day_of_week" / "daily" / "weekly" / "monthly" / None -- see gotcha 2
    above. The 1-day-gap case is decided by the SUM signature, not just the
    gap: `row_sum` (this candidate's own delivered-impressions total) equal
    to `expected_total` (the export's headline delivered_impressions) is
    what a real Day of Week aggregate does and a trailing window of
    arbitrary recent days structurally can't. `expected_total` of 0/None
    (no headline widget found) can't confirm anything, so that case falls
    back to "daily" rather than guessing."""
    gaps = _date_gaps(dates)
    if not gaps:
        return None
    max_gap = max(gaps)
    if max_gap <= 1:
        if expected_total and row_sum == expected_total:
            return "day_of_week"
        return "daily"
    if _gaps_are_weekly_cadence(gaps):
        return "weekly"
    if 25 <= max_gap <= 35:
        return "monthly"
    return None


def _day_of_week_rows(rows, dates):
    """[AttributionRow] sorted Mon->Sun from a raw Day of Week sheet's rows.

    The sheet's own dates are LABELS from one fixed reference calendar
    week, not real dates the campaign ran on (see gotcha 2) -- `label` is
    resolved via `date.weekday()` on each row's own label date, and rows
    are sorted by that weekday, Monday first. Caller has already confirmed
    the sum-equals-total signature before calling this.
    """
    paired = sorted(((d, r) for d, r in zip(dates, rows) if d is not None),
                    key=lambda pair: pair[0].weekday())
    return [
        AttributionRow(
            label=_DAY_OF_WEEK_LABELS[day.weekday()],
            delivered_impressions=_clean_int(row.get("delivered impressions")),
            attributed_impressions=_clean_int(row.get("attributed impressions")),
            attributed_rate=_clean_float(row.get("attributed rate")),
            conversion_impressions=_clean_int(row.get("conversion impressions")),
            conversion_rate=_clean_float(row.get("conversion impressions rate")),
        )
        for day, row in paired
    ]


# ---------------------------------------------------------------------------
# Attribution export
# ---------------------------------------------------------------------------

_HEADLINE_A = ("delivered impressions", "attributed impressions", "attributed rate")
_HEADLINE_B = ("attributed unique visitors", "attributed unique visitor rate")
_HEADLINE_CONVERSIONS = ("attributed conversions", "sales amount")
_CONVERSIONS_BY_URL = ("page url", "attributed conversions")
_DIMENSION_DETAIL_SUFFIX = ("delivered impressions", "attributed impressions",
                            "attributed rate", "conversion impressions",
                            "conversion impressions rate")
_ZIP_HEAT = ("attributed impressions", "zipcode")
_BY_URL = ("page url", "attributed unique visitors")
_BY_RECENCY = ("attributed unique visitors", "recency")
_BY_REFERRAL = ("attributed unique visitors", "referral domain")
_BY_DEVICE = ("attributed impressions", "device type")
_DATE_HEADER = ("date",) + _DIMENSION_DETAIL_SUFFIX
# Netmaker Communications real find, 2026-09-21: a rate-only monthly rollup
# tab (Date | Attributed Rate | Conversion Impressions Rate -- no delivered/
# attributed impressions columns at all) exists alongside the full 6-column
# tab and was invisible to the old single `_DATE_HEADER` match -- it never
# even became a classification candidate. It still supplies a real period
# and a within-flight rate trend, just no volume, so `_date_series` matches
# it separately and restricts it to weekly/monthly classification only (see
# `_date_series`'s own comment for why day_of_week/daily are excluded).
_DATE_HEADER_RATE_ONLY = ("date", "attributed rate", "conversion impressions rate")
_BY_RFPID = ("rfpid",) + _DIMENSION_DETAIL_SUFFIX
_ADVERTISER = ("client", "advertiser pixel", "delivered impressions",
              "attributed impressions", "attributed unique visitors")

# Longest first: "wusa9" must not be shadowed by a bare "wusa" substring
# check, and this dict is also matched by simple substring search so a
# station name embedded anywhere in the pixel string is found.
_STATION_MARKETS = {"wusa9": "DC", "wusa": "DC", "wpmt": "Harrisburg", "fox43": "Harrisburg"}


@dataclass
class AttributionRow:
    label: str
    delivered_impressions: int
    attributed_impressions: int
    attributed_rate: float
    conversion_impressions: int = 0
    conversion_rate: float = 0.0


@dataclass
class DateSeriesPoint:
    day: date
    delivered_impressions: int
    attributed_impressions: int
    attributed_rate: float


@dataclass
class AttributionExport:
    source_name: str = ""
    rfpid: str = ""
    client_name: str = ""
    advertiser_pixel: str = ""
    market_hint: str = None                # "DC" / "Harrisburg" / None
    delivered_impressions: int = 0         # this file's OWN figure -- the
                                            # rate-math denominator, never
                                            # the deck's headline (see
                                            # ATTRIBUTION_REPORT_PLAN.md
                                            # Correction 3)
    attributed_impressions: int = 0
    attributed_rate: float = 0.0
    attributed_unique_visitors: int = 0
    attributed_unique_visitor_rate: float = 0.0
    by_audience: list = field(default_factory=list)     # [AttributionRow]
    by_creative: list = field(default_factory=list)
    # {kept name: [names merged into it]} -- one spot trafficked under several
    # names sharing its leading spot code (_merge_attribution_spots).
    merged_creatives: dict = field(default_factory=dict)
    by_market: list = field(default_factory=list)
    by_zip: list = field(default_factory=list)
    by_channel: list = field(default_factory=list)
    zip_heat: dict = field(default_factory=dict)         # {zip: attributed_impressions}
    by_url: dict = field(default_factory=dict)            # {url: unique_visitors}
    by_recency: dict = field(default_factory=dict)        # {bucket: unique_visitors}
    by_referral_domain: dict = field(default_factory=dict)
    by_device: dict = field(default_factory=dict)
    by_day_of_week: list = field(default_factory=list)    # [AttributionRow], label="Mon".."Sun",
                                                            # sorted Mon-first -- see gotcha 2's
                                                            # 2026-09-10 correction; empty when no
                                                            # candidate tab confirmed the sum signature
    daily_trend: list = field(default_factory=list)       # [DateSeriesPoint] -- a genuine trailing
                                                            # window, IF one ever exists; every real
                                                            # fixture checked (WAEPA/MW/Cardinal) has
                                                            # no such tab at all, only Day of Week
    weekly_trend: list = field(default_factory=list)      # [DateSeriesPoint], spans the report period
    monthly_trend: list = field(default_factory=list)     # [DateSeriesPoint]
    # [(first day of month, attributed rate)] from the rate-only monthly tab,
    # whatever gaps it has (a campaign off air for months is still one row
    # per month it ran). Campaign-to-date reports read it; nothing else does.
    month_rates: list = field(default_factory=list)
    weekly_pauses: list = field(default_factory=list)      # [{"weeks","resumed"}] -- see
                                                            # `_weekly_pauses`; a gap in `weekly_trend`
                                                            # wider than one week (Netmaker real find,
                                                            # 2026-09-21), never silently dropped
    flight_start: date = None                              # derived from the trend tabs' own dates
    flight_end: date = None
    rfpid_breakdown: list = field(default_factory=list)    # [{"rfpid","delivered_impressions",
                                                            #   "attributed_impressions","attributed_rate",
                                                            #   "conversion_impressions","conversion_rate"}]
                                                            # one entry even for an ordinary single-RFPID
                                                            # file -- a caller never special-cases count==1.
                                                            # See gotcha 3 above for why this module no
                                                            # longer rejects more than one.
    attributed_conversions: int = 0        # 0 whether the widget is absent (MW/Cardinal) or
                                            # genuinely zero -- has_conversions is what tells them apart
    sales_amount: float = 0.0
    has_conversions: bool = False          # the top-line widget tab exists AND its value is > 0
    conversions_by_url: dict = field(default_factory=dict)  # {url: attributed_conversions}
    # Which kind of export this looks like (2026-11, Live Sports attribution):
    # a standard file carries an audience and a channel tab; a Live Sports
    # one carries neither, plus a conversions-by-URL tab. Tab PRESENCE, not
    # row count -- an empty tab still says what kind of file it is.
    has_audience_tab: bool = False
    has_channel_tab: bool = False
    has_conversions_by_url_tab: bool = False
    # Not parsed: set by report_assembly (with_targeting) from the linked
    # proposal's ZIPs or a ZIP-option delivery file -- the market keys the
    # campaign targeted, which decide what counts as spillover. None = unknown.
    targeted_markets: set = None
    # Not parsed either: the rep's "Campaign landing page(s)" -- [{"pattern",
    # "audience"}] -- set by report_assembly.with_landing_pages. None = use
    # the suggested ones (suggest_landing_pages).
    landing_pages: list = None
    # Not parsed: which audiences a linked proposal aimed at each market --
    # {market_key: [frozenset(audience terms), ...]} from its targeting
    # groups -- set by report_assembly.with_market_audiences.
    market_audiences: dict = None
    # Not parsed: the rep's display names for audiences ({export label: name},
    # "Commercial -- SMB Owners & Execs"), set by report_assembly.
    # with_audience_names. An audience without one reads humanized.
    audience_names: dict = None
    # The Advertiser tab, one row per pixel: [{"pixel", "client",
    # "attributed", "visitors"}]. Two or more = the campaign tracked two
    # sites (a dealer group's site and the store's own).
    by_pixel: list = field(default_factory=list)
    # Every Advertiser tab row, the no-pixel ones included: [{"client",
    # "pixel", "delivered", "attributed", "visitors"}]. A grouped advertiser
    # lists each client up to three times (its own pixel, the group's
    # central pixel, the no-pixel remainder); group_report.py reads this.
    by_advertiser: list = field(default_factory=list)
    # A stitched workbook's "Period Summary" tab: [{"period",
    # "impression_factor", "visitor_factor", "estimated"}]; [] for a plain
    # export. Estimated periods are footnoted, never shown as actuals.
    period_summary: list = field(default_factory=list)
    # Not parsed: the export's audience labels merged into one Spanish-
    # language audience (report_assembly.merge_spanish_audience); None
    # when the audiences are left as exported.
    merged_audiences: list = None
    # Not parsed: the delivery file's package as an audience reads it
    # ("Spanish-language"), which names an untargeted line -- "All
    # Spanish-language viewers". Set by report_assembly (with_targeting /
    # with_audience_names). None = "streaming".
    audience_package: str = None
    # When the export was pulled -- the workbook's own creation stamp, which
    # the dashboard writes at export time. None when the file carries none.
    # Attributed visits keep arriving for 15 days after an ad, so weeks that
    # close within that window of this date are still accruing.
    exported_on: date = None
    warnings: list = field(default_factory=list)


# Live Sports attribution (2026-11) -------------------------------------------

DEFAULT_SPORTS_LABEL = "Live Sports"
# Leagues written as a client reads them. A word after "LIVE" that's in
# neither table gives the neutral label.
_LEAGUE_NAMES = {"NCAAF": "College Football", "NCAAB": "College Basketball",
                 "CFB": "College Football", "CBB": "College Basketball"}
_LEAGUE_ACRONYMS = {"NFL", "NBA", "WNBA", "MLB", "NHL", "MLS", "NWSL", "PGA", "LPGA", "UFC",
                    "WWE", "NASCAR", "SEC", "ACC"}
_LABEL_STOP_WORDS = {"REGULAR", "SEASON", "PLAYOFF", "PLAYOFFS", "POSTSEASON", "HOME", "TEAM",
                     "PACKAGE", "GAMES", "GAME"}


# The 2027 packages whose names don't come out of the league rule below
# (sports_lineup.py), matched on the package type's words, first match wins.
# Retired package types (playoffs, home team) still read by their league.
# Not "RON": the OTT side's own package is "PREM TV - RON" (regular
# streaming), so it says nothing about a live package.
_PACKAGE_LABELS = (
    (("LIVE", "SPORTS", "SELECT"), "Live Sports Select"),
    (("ALL", "LIVE", "SPORTS"), "Live Sports Select"),
    (("MOTORSPORTS",), "Live Motorsports"),
    (("NASCAR",), "Live Motorsports"),
    (("INDYCAR",), "Live Motorsports"),
    (("GOLF",), "Live Golf"),
    (("PGA",), "Live Golf"),
    (("NCAAMB",), "Live College Basketball"),
    (("NCAA", "BASKETBALL"), "Live College Basketball"),
    (("NCAA", "FOOTBALL"), "Live College Football"),
    (("NCAAF",), "Live College Football"),
    (("CFB",), "Live College Football"),
)


def _package_label(package):
    words = set(re.sub(r"[^A-Za-z0-9 ]", " ", package).upper().split())
    for needles, label in _PACKAGE_LABELS:
        if set(needles) <= words:
            return label
    return None


def sports_label_from_package(package_type):
    """"PREM TV - LIVE NFL REGULAR SEASON" -> "Live NFL". The words after
    LIVE up to the season/package words, leagues as a client reads them.
    Several packages naming different leagues, or no LIVE at all, give the
    neutral "Live Sports". Only ever the package type: a creative name says
    nothing reliable about the league (Matt, 2026-11). The 2027 lineup's own
    names come first (_PACKAGE_LABELS)."""
    labels = []
    for package in str(package_type or "").split(" + "):
        named = _package_label(package)
        if named:
            labels.append(named)
            continue
        words = re.sub(r"[^A-Za-z0-9 ]", " ", package).upper().split()
        if "LIVE" not in words:
            continue
        league = []
        for word in words[words.index("LIVE") + 1:]:
            if word in _LABEL_STOP_WORDS:
                break
            league.append(word)
        # Only a league this module knows names a label; anything else is
        # the neutral "Live Sports" (2027 lineup: unknown -> Live Sports).
        if not league or not all(w in _LEAGUE_NAMES or w in _LEAGUE_ACRONYMS for w in league):
            labels.append(DEFAULT_SPORTS_LABEL)
            continue
        named = " ".join(_LEAGUE_NAMES.get(w) or w for w in league)
        labels.append(f"Live {named}")
    return labels[0] if labels and len(set(labels)) == 1 else DEFAULT_SPORTS_LABEL


def slot_mismatch_warning(attribution, slot):
    """A rep-facing sentence when a file looks like the OTHER attribution
    type than the slot it was uploaded to, else None. Never blocks: the
    signals are tab presence, and a rep may know better.

    Sports slot: a Live Sports attribution export has no audience or channel
    tab, so either one says this is a standard export. Standard slot:
    neither tab plus a conversions-by-URL tab is the Live Sports shape."""
    if slot == "sports" and (attribution.has_audience_tab or attribution.has_channel_tab):
        return ("The Live Sports attribution file has audience or channel tabs, which a "
                "Live Sports export doesn't have -- it looks like a standard Website "
                "Attribution export. Check it's in the right slot.")
    if (slot == "standard" and not attribution.has_audience_tab and not attribution.has_channel_tab
            and attribution.has_conversions_by_url_tab):
        return ("The Website Attribution file has no audience or channel tabs and looks like a "
                "Live Sports attribution export. If it is, move it to the Live Sports slot.")
    return None


def sports_rfpid_warning(sports_attribution, delivery):
    """Several RFPIDs are normal for a sports package, so the sports file is
    checked against the delivery file's sports block rather than warned
    about for having more than one. A sentence only on a mismatch; None when
    they agree, or when there's no sports block to check against."""
    if delivery is None or getattr(delivery, "live_sports", None) is None:
        return None
    expected = {r for r in delivery.live_sports.rfpids if r}
    found = {r["rfpid"] for r in (sports_attribution.rfpid_breakdown or []) if r.get("rfpid")}
    if not expected or not found or found == expected:
        return None
    missing, extra = sorted(expected - found), sorted(found - expected)
    parts = []
    if extra:
        parts.append(f"{', '.join(extra)} {'is' if len(extra) == 1 else 'are'} in the Live "
                     f"Sports attribution file but not the delivery file's sports block")
    if missing:
        parts.append(f"{', '.join(missing)} {'is' if len(missing) == 1 else 'are'} in the "
                     f"delivery file's sports block but not the attribution file")
    return ("The Live Sports files don't cover the same RFPIDs: " + "; ".join(parts)
            + ". Check both files are from the same sports package before sending.")


def _market_hint_from_pixel(pixel):
    lowered = (pixel or "").lower()
    for station, market in _STATION_MARKETS.items():
        if station in lowered:
            return market
    return None


# One spot trafficked under two names: "ABCDV26301" in one flight and
# "ABCDV26301 Local Decisions" in the next. Names that share the same leading
# spot code are ONE spot everywhere (bank wrap-up review, 2026-12-17), so they
# are merged as the export is read, before anything compares creatives. A
# word glued to a year ("SPRING2026") is a name, not a code.
_SPOT_CODE_RE = re.compile(r"^[A-Z]{2,}(\d{3,})[A-Z0-9]*$")


def spot_code(name):
    """The leading spot code of a creative name ("ABCDV26301 Local
    Decisions" -> "ABCDV26301"), or None when it has none."""
    tokens = str(name or "").split()
    if not tokens:
        return None
    m = _SPOT_CODE_RE.match(tokens[0])
    if not m or re.fullmatch(r"(?:19|20)\d\d", m.group(1)):
        return None
    return tokens[0]


def spot_names(names):
    """{name: the one name its spot goes by} for names that share a leading
    spot code with another name; a name on its own is left out. The spot
    takes its most descriptive name (the longest; the first seen on a tie)."""
    by_code = {}
    for name in names:
        code = spot_code(name)
        if code and name not in by_code.setdefault(code, []):
            by_code[code].append(name)
    out = {}
    for group in by_code.values():
        if len(group) > 1:
            keep = max(group, key=len)
            out.update({name: keep for name in group})
    return out


def _merge_attribution_spots(rows):
    """`by_creative` with same-spot rows summed and the rate from the sums.
    Returns (rows, {kept name: [every name merged into it]})."""
    names = spot_names([r.label for r in rows])
    if not names:
        return rows, {}
    out, at, merged = [], {}, {}
    for r in rows:
        keep = names.get(r.label, r.label)
        if keep not in at:
            at[keep] = len(out)
            out.append(AttributionRow(keep, 0, 0, 0.0, 0, 0.0))
        row = out[at[keep]]
        row.delivered_impressions += r.delivered_impressions or 0
        row.attributed_impressions += r.attributed_impressions or 0
        row.conversion_impressions += r.conversion_impressions or 0
        if r.label in names:
            merged.setdefault(keep, []).append(r.label)
    for row in out:
        d = row.delivered_impressions
        row.attributed_rate = round(row.attributed_impressions / d, 6) if d else 0.0
        row.conversion_rate = round(row.conversion_impressions / d, 6) if d else 0.0
    return out, merged


def _merge_delivery_spots(result):
    """The delivery export's creative rows and creative flights with
    same-spot names merged: impressions and hours summed, completion rate
    weighted by impressions."""
    names = spot_names([c[0] for c in result.by_creative]
                       + [c["name"] for c in result.creative_flights])
    if not names:
        return
    rows, at = [], {}
    for name, delivered, length, hours, vcr in result.by_creative:
        keep = names.get(name, name)
        if keep not in at:
            at[keep] = len(rows)
            rows.append([keep, 0, length, 0, 0.0])
        row = rows[at[keep]]
        row[4] += (vcr or 0.0) * (delivered or 0)
        row[1] += delivered or 0
        row[3] += hours or 0
    result.by_creative = [(n, d, ln, h, round(v / d, 6) if d else 0.0) for n, d, ln, h, v in rows]
    flights, at = [], {}
    for c in result.creative_flights:
        key = (names.get(c["name"], c["name"]), c["start"], c["end"])
        if key not in at:
            at[key] = len(flights)
            flights.append({"name": key[0], "start": c["start"], "end": c["end"],
                            "impressions": 0, "vcr": 0.0})
        row = flights[at[key]]
        row["vcr"] += (c.get("vcr") or 0.0) * (c.get("impressions") or 0)
        row["impressions"] += c.get("impressions") or 0
    for row in flights:
        row["vcr"] = round(row["vcr"] / row["impressions"], 6) if row["impressions"] else 0.0
    result.creative_flights = flights


def _dimension_rows(index, dimension_label):
    header = (dimension_label,) + _DIMENSION_DETAIL_SUFFIX
    ws = _find_one(index, header)
    if ws is None:
        return []
    rows = []
    for row in _sheet_rows(ws):
        rows.append(AttributionRow(
            label=str(row.get(dimension_label) or "").strip(),
            delivered_impressions=_clean_int(row.get("delivered impressions")),
            attributed_impressions=_clean_int(row.get("attributed impressions")),
            attributed_rate=_clean_float(row.get("attributed rate")),
            conversion_impressions=_clean_int(row.get("conversion impressions")),
            conversion_rate=_clean_float(row.get("conversion impressions rate")),
        ))
    return rows


def _date_series(index, expected_total):
    """{"day_of_week": [AttributionRow], "daily": [...], "weekly": [...],
    "monthly": [...]} from every candidate date-headed tab, classified
    independently (gotcha 2). `expected_total` is the export's own headline
    delivered_impressions, used to confirm the day_of_week signature.

    Two header shapes are matched: the full 6-column `_DATE_HEADER` (volume
    + rate) and the rate-only `_DATE_HEADER_RATE_ONLY` (Netmaker find -- see
    that constant's own comment). A rate-only tab is restricted to weekly/
    monthly classification: it carries no delivered-impressions column, so
    the day_of_week sum signature can never confirm against it, and letting
    it fall through to "daily" would fabricate a zero-volume trailing series
    that doesn't really exist. A rate-only candidate also never overwrites a
    bucket a fuller, full-header candidate already won -- the full-header
    tab is strictly more informative when both exist.
    """
    out = {"day_of_week": [], "daily": [], "weekly": [], "monthly": []}
    for header, allowed_kinds in (
        (_DATE_HEADER, ("day_of_week", "daily", "weekly", "monthly")),
        (_DATE_HEADER_RATE_ONLY, ("weekly", "monthly")),
    ):
        for ws in index.get(header, []):
            rows = _sheet_rows(ws)
            dates = [r.get("date").date() if hasattr(r.get("date"), "date") else r.get("date")
                    for r in rows]
            row_sum = sum(_clean_int(r.get("delivered impressions")) for r in rows)
            kind = _classify_date_series(dates, row_sum, expected_total)
            if kind is None or kind not in allowed_kinds or out.get(kind):
                continue
            if kind == "day_of_week":
                dow_rows = _day_of_week_rows(rows, dates)
                if dow_rows:
                    out["day_of_week"] = dow_rows
                continue
            points = []
            for row, day in zip(rows, dates):
                if day is None:
                    continue
                points.append(DateSeriesPoint(
                    day=day,
                    delivered_impressions=_clean_int(row.get("delivered impressions")),
                    attributed_impressions=_clean_int(row.get("attributed impressions")),
                    attributed_rate=_clean_float(row.get("attributed rate")),
                ))
            points.sort(key=lambda p: p.day)
            if points:
                out[kind] = points
    return out


def _month_rates(index):
    """[(first day of month, attributed rate)] from a rate-only date tab
    whose every date is the first of a month, in date order; [] otherwise."""
    for ws in index.get(_DATE_HEADER_RATE_ONLY, []):
        points = []
        for row in _sheet_rows(ws):
            day = row.get("date")
            day = day.date() if hasattr(day, "date") and callable(day.date) else day
            if isinstance(day, date):
                points.append((day, _clean_float(row.get("attributed rate"))))
        if points and all(day.day == 1 for day, _rate in points):
            return sorted(points)
    return []


def _weekly_pauses(points):
    """[{"weeks", "resumed"}, ...] -- every gap in an already-classified
    weekly trend series wider than one week, oldest-first. `weeks` is the
    raw gap in week-multiples (a 21-day gap between two otherwise-7-day-
    apart points reads "paused three weeks," matching how the export
    itself was described by the rep who found this -- Netmaker
    Communications, 2026-09-21). `resumed` is the date delivery picked
    back up, an ISO string (this module's own json-safety convention --
    see `DECISIONS.md` on `date` round-tripping through storage). The old
    classifier discarded a weekly tab outright the moment it saw a pause;
    now it surfaces the pause as a fact instead."""
    out = []
    for prev, cur in zip(points, points[1:]):
        gap_days = (cur.day - prev.day).days
        weeks = round(gap_days / 7)
        if weeks >= 2:
            out.append({"weeks": weeks, "resumed": cur.day.isoformat()})
    return out


def parse_attribution_export(path, source_name=None, slot="standard", strict=True):
    """AttributionExport, or raises AttributionParseError.

    `slot` is which upload it came in through: "standard" (Website
    Attribution) or "sports" (Live Sports Website Attribution). Several
    RFPIDs are normal for a sports package -- one per game-package buy --
    so the sports slot doesn't warn about them; `sports_slot_warnings`
    checks them against the delivery file's sports block instead.

    `strict` (default) raises when the core tabs come out empty; a unit test
    reading a deliberately partial workbook (one tab under test) turns it
    off -- every upload path keeps it on."""
    source_name = source_name or str(path)
    try:
        wb = openpyxl.load_workbook(path, data_only=True)
    except Exception as exc:                                              # noqa: BLE001
        raise AttributionParseError(
            f"Couldn't open \"{source_name}\" as an Excel file: {exc}") from exc

    index = _index_by_header(wb)
    result = AttributionExport(source_name=source_name)
    stamp = getattr(wb.properties, "created", None) or getattr(wb.properties, "modified", None)
    result.exported_on = stamp.date() if hasattr(stamp, "date") else None

    ws = _find_one(index, _HEADLINE_A)
    if ws is not None:
        rows = _sheet_rows(ws)
        if rows:
            result.delivered_impressions = _clean_int(rows[0].get("delivered impressions"))
            result.attributed_impressions = _clean_int(rows[0].get("attributed impressions"))
            result.attributed_rate = _clean_float(rows[0].get("attributed rate"))
    ws = _find_one(index, _HEADLINE_B)
    if ws is not None:
        rows = _sheet_rows(ws)
        if rows:
            result.attributed_unique_visitors = _clean_int(rows[0].get("attributed unique visitors"))
            result.attributed_unique_visitor_rate = _clean_float(
                rows[0].get("attributed unique visitor rate"))

    ws = _find_one(index, _HEADLINE_CONVERSIONS)
    if ws is not None:
        rows = _sheet_rows(ws)
        if rows:
            result.attributed_conversions = _clean_int(rows[0].get("attributed conversions"))
            result.sales_amount = _clean_float(rows[0].get("sales amount"))
    result.has_conversions = ws is not None and result.attributed_conversions > 0

    result.by_audience = _dimension_rows(index, "audience name")
    result.by_creative, result.merged_creatives = _merge_attribution_spots(
        _dimension_rows(index, "creative name"))
    result.by_market = _dimension_rows(index, "market")
    result.by_channel = _dimension_rows(index, "channel name")
    result.has_audience_tab = _find_one(index, ("audience name",) + _DIMENSION_DETAIL_SUFFIX) is not None
    result.has_channel_tab = _find_one(index, ("channel name",) + _DIMENSION_DETAIL_SUFFIX) is not None
    result.has_conversions_by_url_tab = _find_one(index, _CONVERSIONS_BY_URL) is not None

    ws = _find_one(index, ("zipcode",) + _DIMENSION_DETAIL_SUFFIX)
    if ws is not None:
        for row in _sheet_rows(ws):
            zip_code = str(row.get("zipcode") or "").strip().zfill(5)
            if not zip_code:
                continue
            result.by_zip.append(AttributionRow(
                label=zip_code,
                delivered_impressions=_clean_int(row.get("delivered impressions")),
                attributed_impressions=_clean_int(row.get("attributed impressions")),
                attributed_rate=_clean_float(row.get("attributed rate")),
                conversion_impressions=_clean_int(row.get("conversion impressions")),
                conversion_rate=_clean_float(row.get("conversion impressions rate")),
            ))

    ws = _find_one(index, _ZIP_HEAT)
    if ws is not None:
        for row in _sheet_rows(ws):
            zip_code = str(row.get("zipcode") or "").strip().zfill(5)
            if zip_code:
                result.zip_heat[zip_code] = _clean_int(row.get("attributed impressions"))

    ws = _find_one(index, _BY_URL)
    if ws is not None:
        for row in _sheet_rows(ws):
            url = str(row.get("page url") or "").strip()
            if url:
                result.by_url[url] = _clean_int(row.get("attributed unique visitors"))

    ws = _find_one(index, _CONVERSIONS_BY_URL)
    if ws is not None:
        for row in _sheet_rows(ws):
            url = str(row.get("page url") or "").strip()
            if url:
                result.conversions_by_url[url] = _clean_int(row.get("attributed conversions"))

    ws = _find_one(index, _BY_RECENCY)
    if ws is not None:
        for row in _sheet_rows(ws):
            bucket = str(row.get("recency") or "").strip()
            if bucket:
                result.by_recency[bucket] = _clean_int(row.get("attributed unique visitors"))

    ws = _find_one(index, _BY_REFERRAL)
    if ws is not None:
        for row in _sheet_rows(ws):
            domain = str(row.get("referral domain") or "").strip()
            if domain:
                result.by_referral_domain[domain] = _clean_int(row.get("attributed unique visitors"))

    ws = _find_one(index, _BY_DEVICE)
    if ws is not None:
        for row in _sheet_rows(ws):
            device = str(row.get("device type") or "").strip()
            if device:
                result.by_device[device] = _clean_int(row.get("attributed impressions"))

    trend = _date_series(index, result.delivered_impressions)
    result.by_day_of_week = trend["day_of_week"]
    result.daily_trend = trend["daily"]
    result.weekly_trend = trend["weekly"]
    result.monthly_trend = trend["monthly"]
    result.month_rates = _month_rates(index)
    result.weekly_pauses = _weekly_pauses(trend["weekly"])
    # The daily/trailing series reflects whenever the export was PULLED, not
    # the campaign's own flight -- confirmed against two real exports, both
    # pulled well after (MW) or during a gap past (Cardinal) the window
    # their own weekly trend covers. Only the weekly/monthly series actually
    # spans the reported period (gotcha 2 above), so flight span is derived
    # from those two alone, never the daily one.
    span_days = [p.day for series in (trend["weekly"], trend["monthly"]) for p in series]
    if span_days:
        result.flight_start = min(span_days)
        result.flight_end = max(span_days)
    else:
        result.warnings.append(
            "No weekly or monthly trend tab was found to derive a flight span from -- "
            "report period will need to be entered by hand.")

    ws = _find_one(index, _BY_RFPID)
    rfpid_rows = _sheet_rows(ws) if ws is not None else []
    for row in rfpid_rows:
        result.rfpid_breakdown.append({
            "rfpid": str(row.get("rfpid") or "").strip(),
            "delivered_impressions": _clean_int(row.get("delivered impressions")),
            "attributed_impressions": _clean_int(row.get("attributed impressions")),
            "attributed_rate": _clean_float(row.get("attributed rate")),
            "conversion_impressions": _clean_int(row.get("conversion impressions")),
            "conversion_rate": _clean_float(row.get("conversion impressions rate")),
        })
    if rfpid_rows:
        result.rfpid = " + ".join(r["rfpid"] for r in result.rfpid_breakdown if r["rfpid"])
    if len(rfpid_rows) > 1 and slot != "sports":
        result.warnings.append(
            f"\"{source_name}\" covers {len(rfpid_rows)} RFPIDs, not one -- confirm this is a "
            f"single campaign (a split IO) before generating the report, not a lifetime/"
            f"advertiser rollup.")

    ws = _find_one(index, _ADVERTISER)
    if ws is not None:
        rows = [r for r in _sheet_rows(ws) if r.get("advertiser pixel")]
        # Every pixel row: a dealer group's report has one per site (the
        # group site and the store's own, auto group review 2026-11), each
        # with its own attributed impressions and unique visitors.
        result.by_pixel = [{"pixel": str(r.get("advertiser pixel") or "").strip(),
                            "client": str(r.get("client") or "").strip(),
                            "attributed": _clean_int(r.get("attributed impressions")),
                            "visitors": _clean_int(r.get("attributed unique visitors"))}
                           for r in rows if not isinstance(r.get("advertiser pixel"), (int, float))]
        result.by_advertiser = [
            {"client": str(r.get("client") or "").strip(),
             "pixel": ("" if isinstance(r.get("advertiser pixel"), (int, float))
                       else str(r.get("advertiser pixel") or "").strip()),
             "delivered": _clean_int(r.get("delivered impressions")),
             "attributed": _clean_int(r.get("attributed impressions")),
             "visitors": _clean_int(r.get("attributed unique visitors"))}
            for r in _sheet_rows(ws) if str(r.get("client") or "").strip()]
        if rows:
            result.client_name = str(rows[0].get("client") or "").strip()
            result.advertiser_pixel = str(rows[0].get("advertiser pixel") or "").strip()
            result.market_hint = _market_hint_from_pixel(result.advertiser_pixel)
        else:
            result.warnings.append(
                "No advertiser/pixel row was found -- client name will need to be entered by hand.")

    result.period_summary = _parse_period_summary(wb)
    # A file that parses to nothing is never a report of zeros (a stitched
    # heating workbook, 2026-11: a stitched workbook read as 0 impressions, no
    # client, no audiences -- and no warning).
    failed = _empty_core_tabs(wb, index, result) if strict else []
    if failed:
        raise AttributionParseError(
            f"\"{source_name}\" couldn't be read as a website attribution export: "
            f"{', '.join(failed)} came out empty. Re-export the file from the dashboard, or, for a "
            f"stitched workbook, keep each tab's combined figures in the columns left of "
            f"\"Source period\".")
    return result


# ---------------------------------------------------------------------------
# Delivery export (optional companion file)
# ---------------------------------------------------------------------------

_KPI_DELIVERY = ("delivered impressions", "vcr")
_KPI_PERFORMANCE = ("frequency", "uniques")
_DAILY_DELIVERY = ("date", "delivered impressions")
_CREATIVE_DELIVERY = ("creative name", "delivered impressions", "creative length",
                      "hours watched", "vcr")
_TOP_CHANNELS = ("channel name", "delivered impressions")
_CHANNEL_VCR = ("channel name", "delivered impressions", "vcr", "q1 - 25%", "q2 - 50%",
               "q3 - 75%", "complete")
_TOP_ZIPCODES = ("zipcode", "delivered impressions")
_DELIVERY_MAP = ("delivered impressions", "zipcode")

# Live sports appears as a DISTINCT BLOCK inside the same delivery workbook --
# its own KPI/detail/breakdown tabs, sharing the file with the OTT tabs above
# rather than a separate upload. Detection is the "IMPRESSION BY EVENT"
# header (game-level rows), never a sheet name -- Excel disambiguates a
# colliding name ("KPI DELIVERY" appears on both blocks) with BOM padding
# characters this module already strips everywhere, so relying on a name
# would be fragile in a way the header text isn't. The one header that looks
# almost identical to the OTT side's own KPI tab is the actual proof the two
# blocks are separable at all: this tab reads "VCR %" where the OTT one reads
# bare "VCR" -- confirmed against a real community college
# export (RFPID-900113, a PREM TV live-sports package riding alongside the
# OTT campaign's RFPID-900110).
#
# The 2026-11 export format broke all of that silently (live_sports came back
# None, no warning): the event tab lost "league" and gained client/RFPID/
# package columns, "VCR %" became "VCR" everywhere -- so the sports KPI tab
# now has EXACTLY the OTT KPI tab's header -- the details tab lost "delivered
# geo", and geography moved to a "Markets" tab. So detection matches on the
# columns a tab must have, with league/delivered geo optional and either VCR
# spelling, and the two KPI tabs are told apart by their totals (the sports
# one equals the sports details/events sum), never by header or position.
_SPORTS_EVENT_COLUMNS = ("date", "network", "event", "delivered impressions",
                         "completed impressions")
_SPORTS_DETAILS_COLUMNS = ("rfpid", "package type", "flight start date", "flight end date",
                           "flight goal", "delivered impressions", "completed impressions")
_SPORTS_BY_NETWORK = ("network", "delivered impressions")
_SPORTS_BY_LEAGUE = ("league", "delivered impressions")
_SPORTS_GEO_HEADERS = (("markets", "delivered impressions"),
                       ("delivered geo", "delivered impressions"))


def _has_columns(header, columns):
    return set(columns) <= set(header)


def _vcr_column(header):
    """"vcr %" (the older format) or "vcr" (2026-11), or None."""
    return "vcr %" if "vcr %" in header else ("vcr" if "vcr" in header else None)


def _sheets_with(wb, columns, need_vcr=False):
    return [ws for ws in wb.worksheets
            if _has_columns(_sheet_header(ws), columns)
            and (not need_vcr or _vcr_column(_sheet_header(ws)))]


def _looks_like_event_tab(ws):
    """Any tab that sets out to list games: an "event" column, or a title
    naming events. Used only to WARN when such a tab can't be read -- a
    sports block must never disappear without the rep being told."""
    title = _normalize_cell(ws.title)
    return "event" in _sheet_header(ws) or "by event" in title
# Two DIFFERENT device tabs, and picking the wrong one answers a different
# question. "DEVICE DISTRIBUTION" (grouping) splits OTT vs Desktop vs
# Mobile-Web -- essentially always ~100% OTT, since this is a CTV product.
# "OTT DISTRIBUTION" (device category name) splits WITHIN OTT: Connected TV
# vs Mobile In-App vs Tablet In-App. The report's "% that ran on CTV
# screens" tile is the SECOND one -- on real files that's 94.2% (MW) vs
# 99.9% (Cardinal), where the first tab would have said 99.99% and 100.00%
# and told a client nothing.
_OTT_DISTRIBUTION = ("delivered impressions", "device category name")
_DAYPART = ("delivered impressions", "daypart distribution")
_TOP_GEO = ("geo", "delivered impressions")

# The daypart labels carry a sort prefix ("A.MID - 2AM", "B.2AM - 6AM") that
# exists only to order them -- it is not something a client should read.
# Stripped for display, kept for ordering (see _split_daypart_label).
_DAYPART_PREFIX_RE = re.compile(r"^\s*([A-Z])\s*\.\s*(.+)$")
# The geo values are a rep-authored zip-option label, not a DMA. On MW they
# read "Zip Option - Raleigh Market"; on Cardinal, "Zip Option - Primary Zip
# List". The shared prefix is noise in both cases; what's left is the rep's
# own words, which the Generate step lets them edit before the deck builds.
_ZIP_OPTION_PREFIX_RE = re.compile(r"^\s*zip\s+option\s*-\s*", re.I)

# What counts as a Connected TV screen in the OTT DISTRIBUTION tab. Matched
# case-insensitively against the whole category name, never a substring --
# "Mobile In-App" and "Tablet In-App" are also OTT but are not TV screens,
# which is the entire distinction this tile exists to draw.
_CTV_CATEGORY = "connected tv"


def _split_daypart_label(raw):
    """("A", "MID - 2AM") for "A.MID - 2AM"; (None, text) when there is no
    sort prefix. The prefix orders the buckets and is never displayed."""
    text = str(raw or "").strip()
    match = _DAYPART_PREFIX_RE.match(text)
    if match:
        return match.group(1), match.group(2).strip()
    return None, text


def strip_zip_option_prefix(label):
    """"Zip Option - Raleigh Market" -> "Raleigh Market". Leaves anything
    without the prefix alone, so a differently-named option survives
    untouched rather than being partially eaten."""
    return _ZIP_OPTION_PREFIX_RE.sub("", str(label or "")).strip()
_UNTITLED_FLIGHT_DETAIL = ("campaign name", "flight start date", "flight end date", "geo",
                          "booked impressions", "delivered impressions", "vcr",
                          "campaign id", "group id")
# "DETAILS BY FLIGHT": one row per campaign (geo) per flight, with that
# flight's own uniques and frequency -- the only tab that says when the
# campaign actually ran. Week labels on the attribution side are bucket
# names, not run dates (St. James, Oct 2026: a "7/27" week held one day of
# delivery, Aug 1).
_FLIGHT_DETAIL = ("campaign id", "campaign name", "flight start date", "flight end date", "geo",
                  "total impressions", "uniques", "frequency")
# Per audience line (auto group review, 2026-11): the package bought, the data segment
# each line targeted, and each line's own households and frequency.
_PRODUCT_PACKAGE = ("package type", "delivered impressions")
_DATA_SEGMENT = ("segment name", "delivered impressions")
_CAMPAIGN_DETAIL_COLUMNS = ("campaign name", "campaign total impressions",
                            "campaign total uniques", "campaign frequency")
# "Creatives": one row per creative per flight -- which dates each creative
# actually ran, so two creatives are only ever compared over shared dates.
_CREATIVE_FLIGHTS = ("creative name", "creative image", "creative length", "flight start date",
                     "flight end date", "delivered impressions", "hours watched", "vcr",
                     "q1 - 25%", "q2 - 50%", "q3 - 75%", "complete")


def _as_date(value):
    """A cell's date, from a real datetime or an ISO-ish string ("2026-08-01");
    None for "-" placeholders and anything unparseable."""
    if value is None:
        return None
    if hasattr(value, "date") and callable(value.date):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def _campaign_id(value):
    """A Campaign ID cell as digits ("2170087"), or "" for TOTAL and blanks."""
    text = str(value if value is not None else "").strip()
    text = text[:-2] if text.endswith(".0") else text
    return text if text.isdigit() else ""


def merge_flights(rows):
    """[{"start", "end", "impressions", "uniques", "booked"}] -> the campaign's
    real on-air runs, oldest first. Rows sharing dates (one per geo) are
    summed; runs that touch or overlap (next start <= end + 1 day -- ordinary
    month-by-month flight rows) merge into one, so only a genuine dark gap
    produces a second flight. Uniques are summed across geos, which are
    disjoint ZIP lists; across merged months they're summed too and are an
    upper bound, which is why `frequency` is recomputed from the totals."""
    by_dates = {}
    for row in rows:
        if not row.get("start") or not row.get("end"):
            continue
        key = (row["start"], row["end"])
        agg = by_dates.setdefault(key, {"start": row["start"], "end": row["end"],
                                        "impressions": 0, "uniques": 0, "booked": 0})
        for field_name in ("impressions", "uniques", "booked"):
            agg[field_name] += int(row.get(field_name) or 0)
    merged = []
    for run in sorted(by_dates.values(), key=lambda r: (r["start"], r["end"])):
        if merged and run["start"] <= merged[-1]["end"] + timedelta(days=1):
            last = merged[-1]
            last["end"] = max(last["end"], run["end"])
            for field_name in ("impressions", "uniques", "booked"):
                last[field_name] += run[field_name]
        else:
            merged.append(dict(run))
    for run in merged:
        run["frequency"] = run["impressions"] / run["uniques"] if run["uniques"] else None
    return merged


@dataclass
class LiveSportsEvent:
    day: date
    league: str
    network: str
    event: str
    delivered_impressions: int
    completed_impressions: int
    vcr: float
    rfpid: str = ""          # the 2026-11 format names each row's RFPID; "" on the older one
    package: str = ""        # the row's own Package Type, when the tab names one


# A matchup names two teams ("Green Bay Packers - Dallas Cowboys"). An event
# without one ("NFL") is the export's generic label for a broadcast it didn't
# name, and two of those on one date can be different games.
_MATCHUP_RE = re.compile(r"\s(?:-|v\.?|vs\.?|at|@)\s", re.I)


def _is_matchup(event_name):
    return bool(_MATCHUP_RE.search(event_name or ""))


def aggregate_games(events):
    """One row per game: the same date and the same named matchup are summed
    across RFPIDs and networks (a simulcast on ESPN and ABC, bought under two
    RFPIDs, is one game to a client -- the 2026-11 NWFCU export lists 49ers v.
    Commanders four times). A generic event name ("NFL") stays as listed, one
    row per export row, since the export doesn't say which game it was.
    Networks are listed largest first; VCR is recomputed from the sums.
    Sorted by delivered impressions, largest first."""
    games, order = {}, []
    for index, e in enumerate(events):
        if not is_game(e):
            continue
        key = (e.day, e.event) if _is_matchup(e.event) else ("row", index)
        if key not in games:
            games[key] = {"day": e.day, "league": e.league, "event": e.event, "networks": {},
                          "delivered": 0, "completed": 0, "rfpids": [],
                          "package": getattr(e, "package", "")}
            order.append(key)
        game = games[key]
        game["networks"][e.network] = game["networks"].get(e.network, 0) + e.delivered_impressions
        game["delivered"] += e.delivered_impressions
        game["completed"] += e.completed_impressions
        if e.rfpid and e.rfpid not in game["rfpids"]:
            game["rfpids"].append(e.rfpid)
    out = []
    for key in order:
        g = games[key]
        networks = [n for n, _ in sorted(g["networks"].items(), key=lambda kv: -kv[1]) if n]
        out.append(LiveSportsEvent(
            day=g["day"], league=g["league"], network=" / ".join(networks), event=g["event"],
            delivered_impressions=g["delivered"], completed_impressions=g["completed"],
            vcr=g["completed"] / g["delivered"] if g["delivered"] else 0.0,
            rfpid=" + ".join(g["rfpids"]), package=g["package"]))
    return sorted(out, key=lambda e: -e.delivered_impressions)


def is_game(event):
    """A row with an event name is a game. A network-only row (no event name)
    is delivery the export couldn't tie to a game -- its impressions count
    toward the package total, but it is never a game (community college
    review, 2026-11-23: 29 of 69 rows had no event, so "All 69 games" was 40
    games and 29 unnamed slots)."""
    return bool(str(getattr(event, "event", "") or "").strip())


def sport_name(package):
    """The sport a package carries, as a client reads it mid-sentence --
    "NFL", "college football" -- or "" when the package names none."""
    label = sports_label_from_package(package)
    if label == DEFAULT_SPORTS_LABEL:
        return ""
    name = label[len("Live "):] if label.startswith("Live ") else label
    return name if name.isupper() else name.lower()


def _rfpid_number(rfpid):
    digits = re.sub(r"\D", "", str(rfpid or ""))
    return int(digits) if digits else None


def _nfl_first_key(package):
    """NFL before college football, everything else after, file order kept
    within each (the fallback when the rows don't say which was booked first)."""
    words = set(re.sub(r"[^A-Za-z0-9 ]", " ", str(package)).upper().split())
    if "NFL" in words:
        return 0
    if words & {"NCAAF", "NCAA", "COLLEGE"}:
        return 1
    return 2


def booking_order_packages(detail_rows):
    """Each package type once, in the order it was booked -- by its RFPID
    number, which Premion assigns in sequence (community college follow-up,
    2026-11-23: the file listed college football first though NFL was booked
    first). When a package has no RFPID number, NFL comes before college
    football and file order holds otherwise -- never alphabetical."""
    first_seen, numbers = [], {}
    for r in detail_rows:
        package = str(r.get("package type") or "").strip()
        if not package:
            continue
        if package not in first_seen:
            first_seen.append(package)
        number = _rfpid_number(r.get("rfpid"))
        if number is not None:
            numbers[package] = min(numbers.get(package, number), number)
    if first_seen and all(p in numbers for p in first_seen):
        return sorted(first_seen, key=lambda p: (numbers[p], first_seen.index(p)))
    return sorted(first_seen, key=lambda p: (_nfl_first_key(p), first_seen.index(p)))


def plain_package_names(package_type):
    """"PREM TV - LIVE NCAAF REGULAR SEASON + PREM TV - LIVE NFL REGULAR
    SEASON" -> ["Live College Football", "Live NFL"]: each package by its
    client-facing name, duplicates dropped. A package naming no league reads
    "Live Sports"."""
    out = []
    for package in str(package_type or "").split(" + "):
        if package.strip():
            name = sports_label_from_package(package)
            if name not in out:
                out.append(name)
    return out


def event_display_name(event_name, package=""):
    """A game as the table names it: a matchup as listed; the export's generic
    league label ("NFL", "College Football") as "NFL game" / "College
    football game", since it names a broadcast the export didn't identify."""
    name = str(event_name or "").strip()
    if not name or _is_matchup(name):
        return name
    words = re.sub(r"[^A-Za-z0-9 ]", " ", name).upper().split()
    league = (" ".join(_LEAGUE_NAMES.get(w) or w for w in words)
              if words and all(w in _LEAGUE_NAMES or w in _LEAGUE_ACRONYMS for w in words)
              else None)
    if league is None and name.lower() in {"college football", "college basketball"}:
        league = name.title()
    if league is None:
        return name
    league = league if league.isupper() else league[:1].upper() + league[1:].lower()
    return f"{league} game"


@dataclass
class LiveSportsDelivery:
    """The live-sports block found inside a delivery workbook -- its own
    RFPID, its own flight, its own goal, entirely separate from the OTT
    figures the rest of DeliveryExport describes. `delivered_impressions`
    here is NEVER folded into DeliveryExport.delivered_impressions itself
    (that field keeps meaning "the OTT delivery figure," unchanged, for
    every existing caller) -- a caller that wants the combined headline
    adds the two explicitly. See report_assembly.py's report:live_sports
    slide and its headline-combining note."""
    rfpid: str = ""
    rfpi: str = ""
    client: str = ""             # the details tab's Client column -- a sports attribution
                                 # export names no client, so a sports-only report uses this
    package_type: str = ""
    delivered_geo: str = ""
    flight_start: date = None
    flight_end: date = None
    flight_goal: int = 0
    delivered_impressions: int = 0
    completed_impressions: int = 0
    vcr: float = 0.0
    events: list = field(default_factory=list)      # [LiveSportsEvent], full list, not capped --
                                                      # report_assembly picks its own top-N for display
    by_network: list = field(default_factory=list)   # [(network, delivered_impressions)]
    by_league: list = field(default_factory=list)    # [(league, delivered_impressions)] -- almost
                                                      # always one league; report_assembly shows this
                                                      # breakdown only when there's more than one
    rfpids: list = field(default_factory=list)       # every RFPID in the block, first-seen order;
                                                      # `rfpid` is these joined with " + "
    markets: list = field(default_factory=list)      # [(market, delivered)] largest first, from
                                                      # the geo tab ("Markets" or "Delivered Geo")

    def games(self):
        """The event rows aggregated per game -- see aggregate_games. Rows
        with no event name are not games (`is_game`)."""
        return aggregate_games(self.events)

    def games_by_sport(self):
        """[(sport, game count)] in first-seen order -- "NFL", "college
        football" -- from each game's own package, else the block's single
        package. Empty when no game names a sport."""
        counts = {}
        single = self.package_type if " + " not in (self.package_type or "") else ""
        for game in self.games():
            sport = sport_name(game.package or single) or sport_name(game.league)
            if sport:
                counts[sport] = counts.get(sport, 0) + 1
        return list(counts.items())


@dataclass
class DeliveryExport:
    source_name: str = ""
    delivered_impressions: int = 0     # THE headline figure when this file exists
                                        # (ATTRIBUTION_REPORT_PLAN.md Correction 3)
    vcr: float = 0.0
    frequency: float = 0.0
    uniques: int = 0
    top_publishers: list = field(default_factory=list)   # [(channel, delivered, pct_or_None)]
    channel_vcr: dict = field(default_factory=dict)       # {channel: vcr} -- a SEPARATE tab from
                                                           # top_publishers (real per-channel VCR,
                                                           # not the share-of-total pct the "Top 10
                                                           # Channels" tabs carry); missing/absent
                                                           # tab means an empty dict, never a guess
    by_creative: list = field(default_factory=list)       # [(name, delivered, length_sec, hours_watched, vcr)]
    top_zipcodes: list = field(default_factory=list)      # [(zip, delivered, pct_or_None)]
    delivery_map: dict = field(default_factory=dict)      # {zip: delivered_impressions}
    daily_delivery: list = field(default_factory=list)    # [(date, delivered_impressions)] -- a REAL
                                                           # full daily series, unlike the attribution
                                                           # file's trailing-window-only "Day of Week" tab
    by_device_category: list = field(default_factory=list)  # [(category, delivered)] within OTT
    ctv_impressions: int = 0                # Connected TV alone, 0 when the tab is absent
    by_daypart: list = field(default_factory=list)   # [(label, delivered)] in the export's own
                                                      # order, sort prefix stripped from the label
    geo_vcr: dict = field(default_factory=dict)      # {geo label: vcr} -- IMPRESSION-WEIGHTED
                                                      # across that geo's flight rows, not a
                                                      # plain mean: a geo's rows differ in size
                                                      # by 10x+ in the real files, so averaging
                                                      # the rates would let a tiny month move
                                                      # the number as much as a big one. Keyed
                                                      # by the SAME stripped label by_geo uses.
    by_geo: list = field(default_factory=list)       # [(label, delivered)] -- the rep-authored
                                                      # zip-option label, "Zip Option - " stripped.
                                                      # NOT a market/DMA: Cardinal's read "Primary
                                                      # Zip List", MW's read "Raleigh Market", and
                                                      # only the rep knows which is client-facing,
                                                      # which is why the label is editable at
                                                      # Generate rather than trusted here.
    booked_impressions: int = None
    booked_lines: list = field(default_factory=list)  # [{"campaign", "start", "end", "booked",
                                                       #   "delivered"}] per campaign line
    flights: list = field(default_factory=list)      # [{"start","end","impressions","uniques",
                                                      #   "booked","frequency"}] -- merged on-air
                                                      # runs (`merge_flights`); 2+ only when the
                                                      # campaign genuinely went dark between runs
    creative_flights: list = field(default_factory=list)  # [{"name","start","end","impressions",
                                                           #   "vcr"}] -- which dates each creative ran
    zip_option_geos: bool = False      # every bought geo is a "Zip Option - ..." list: delivery
                                        # then only reaches bought ZIPs, so delivered ZIPs ARE the
                                        # targeting (report_assembly.targeted_markets)
    live_sports: LiveSportsDelivery = None  # or None -- most delivery exports don't carry
                                             # a sports block at all
    # auto group review, 2026-11: what each audience line bought and reached.
    packages: list = field(default_factory=list)       # [(package type, delivered)] --
                                                        # "PREM TV - BILINGUAL SPANISH"
    segments: list = field(default_factory=list)       # [(segment name, delivered)] --
                                                        # "No Data Targeting", "DEMO Spanish Speakers"
    # One row per campaign line per flight ("DETAILS BY FLIGHT"), each with its
    # Campaign ID: [{"campaign_id","name","geo","start","end","impressions",
    # "uniques","frequency"}]. `line_booked` is the booked/delivered tab's rows
    # with theirs: [{"campaign_id","geo","start","end","booked","delivered"}].
    line_flights: list = field(default_factory=list)
    line_booked: list = field(default_factory=list)
    campaign_lines: list = field(default_factory=list)  # [{"name","segment","impressions",
                                                         #   "households","frequency"}] --
                                                         # DETAILS BY CAMPAIGN, one per line,
                                                         # its segment matched from the
                                                         # segments tab (None = unmatched)
    warnings: list = field(default_factory=list)

    @property
    def ctv_share(self):
        """Connected TV as a fraction of total delivery, or None when
        either side is missing -- never 0.0, which would render as a
        confident "0.0% ran on CTV" on a slide."""
        if not self.delivered_impressions or not self.ctv_impressions:
            return None
        return self.ctv_impressions / self.delivered_impressions


def _pick_channel_tab(candidates):
    """The delivery file repeats "top channels" with an identical header --
    one carries a literal TOTAL row and no percentages, the other carries
    real percentages and no TOTAL row. Prefer the one with percentages;
    strip a TOTAL row defensively from whichever is used either way.
    """
    best = None
    for ws in candidates:
        rows = _sheet_rows(ws)
        has_pct = any(_split_count_pct(r.get("delivered impressions"))[1] is not None for r in rows)
        if has_pct:
            return rows
        if best is None:
            best = rows
    return best or []


def parse_delivery_export(path, source_name=None):
    """DeliveryExport, or raises AttributionParseError."""
    source_name = source_name or str(path)
    try:
        wb = openpyxl.load_workbook(path, data_only=True)
    except Exception as exc:                                              # noqa: BLE001
        raise AttributionParseError(
            f"Couldn't open \"{source_name}\" as an Excel file: {exc}") from exc

    index = _index_by_header(wb)
    result = DeliveryExport(source_name=source_name)

    ws = _find_one(index, _KPI_DELIVERY)
    if ws is not None:
        rows = _sheet_rows(ws)
        if rows:
            result.delivered_impressions = _clean_int(rows[0].get("delivered impressions"))
            result.vcr = _clean_float(rows[0].get("vcr"))
    else:
        result.warnings.append("No KPI delivery tab found -- delivered impressions/VCR missing.")

    ws = _find_one(index, _KPI_PERFORMANCE)
    if ws is not None:
        rows = _sheet_rows(ws)
        if rows:
            result.frequency = _clean_float(rows[0].get("frequency"))
            result.uniques = _clean_int(rows[0].get("uniques"))

    ws = _find_one(index, _CREATIVE_DELIVERY)
    if ws is not None:
        for row in _sheet_rows(ws):
            name = str(row.get("creative name") or "").strip()
            if name:
                result.by_creative.append((
                    name,
                    _clean_int(row.get("delivered impressions")),
                    _clean_int(row.get("creative length")),
                    _clean_int(row.get("hours watched")),
                    _clean_float(row.get("vcr")),
                ))

    for row in _pick_channel_tab(index.get(_TOP_CHANNELS, [])):
        name = str(row.get("channel name") or "").strip()
        if not name or name.upper() == "TOTAL":
            continue
        count, pct = _split_count_pct(row.get("delivered impressions"))
        result.top_publishers.append((name, count, pct))

    ws = _find_one(index, _CHANNEL_VCR)
    if ws is not None:
        for row in _sheet_rows(ws):
            name = str(row.get("channel name") or "").strip()
            if name and name.upper() != "TOTAL":
                result.channel_vcr[name] = _clean_float(row.get("vcr"))

    ws = _find_one(index, _OTT_DISTRIBUTION)
    if ws is not None:
        for row in _sheet_rows(ws):
            category = str(row.get("device category name") or "").strip()
            if not category or category.upper() == "TOTAL":
                continue
            count, _pct = _split_count_pct(row.get("delivered impressions"))
            result.by_device_category.append((category, count))
            if category.lower() == _CTV_CATEGORY:
                result.ctv_impressions = count
        if not result.ctv_impressions and result.by_device_category:
            result.warnings.append(
                "The OTT distribution tab has no 'Connected TV' row -- CTV share will be "
                "left off the report rather than guessed from the other categories.")

    ws = _find_one(index, _DAYPART)
    if ws is not None:
        buckets = []
        for row in _sheet_rows(ws):
            prefix, label = _split_daypart_label(row.get("daypart distribution"))
            if not label:
                continue
            count, _pct = _split_count_pct(row.get("delivered impressions"))
            buckets.append((prefix, label, count))
        # Sorted by the export's own prefix when every bucket has one; left
        # in sheet order otherwise, rather than sorting alphabetically on a
        # label like "MID - 2AM" and putting midnight after 4PM.
        if buckets and all(p for p, _l, _c in buckets):
            buckets.sort(key=lambda b: b[0])
        result.by_daypart = [(label, count) for _p, label, count in buckets]

    ws = _find_one(index, _TOP_GEO)
    if ws is not None:
        raw_geos = []
        for row in _sheet_rows(ws):
            label = strip_zip_option_prefix(row.get("geo"))
            if not label or label.upper() == "TOTAL":
                continue
            raw_geos.append(str(row.get("geo") or ""))
            count, _pct = _split_count_pct(row.get("delivered impressions"))
            result.by_geo.append((label, count))
        result.zip_option_geos = bool(raw_geos) and all(
            _ZIP_OPTION_PREFIX_RE.match(g) for g in raw_geos)

    ws = _find_one(index, _TOP_ZIPCODES)
    if ws is not None:
        for row in _sheet_rows(ws):
            zip_code = str(row.get("zipcode") or "").strip().zfill(5)
            if not zip_code:
                continue
            count, pct = _split_count_pct(row.get("delivered impressions"))
            result.top_zipcodes.append((zip_code, count, pct))

    ws = _find_one(index, _DELIVERY_MAP)
    if ws is not None:
        for row in _sheet_rows(ws):
            zip_code = str(row.get("zipcode") or "").strip().zfill(5)
            if zip_code:
                result.delivery_map[zip_code] = _clean_int(row.get("delivered impressions"))

    ws = _find_one(index, _DAILY_DELIVERY)
    if ws is not None:
        points = []
        for row in _sheet_rows(ws):
            day = row.get("date")
            day = day.date() if hasattr(day, "date") else day
            if day is None:
                continue
            points.append((day, _clean_int(row.get("delivered impressions"))))
        points.sort(key=lambda p: p[0])
        result.daily_delivery = points

    ws = _find_one(index, _UNTITLED_FLIGHT_DETAIL)
    if ws is not None:
        rows = [r for r in _sheet_rows(ws) if str(r.get("campaign name") or "").strip()]
        if rows:
            result.booked_impressions = sum(_clean_int(r.get("booked impressions")) for r in rows)
            # Each line's own goal and dates -- what a pacing sentence has to
            # prorate against (a full-flight total set against mid-flight
            # delivery reads as a shortfall).
            result.booked_lines = [
                {"campaign": str(r.get("campaign name") or "").strip(),
                 "start": _as_date(r.get("flight start date")),
                 "end": _as_date(r.get("flight end date")),
                 "booked": _clean_int(r.get("booked impressions")),
                 "delivered": _clean_int(r.get("delivered impressions"))}
                for r in rows]
            # Per-geo VCR lives ONLY here -- the "TOP 10 GEO BY IMPRESSIONS"
            # tab that by_geo comes from carries impressions and nothing
            # else. Verified against both real files that this tab's
            # per-geo impressions reconcile exactly with that one
            # (MW 1,862,614 / 1,241,940; Cardinal 458,737 / 458,714), so
            # the two are describing the same split and joining them on the
            # stripped label is sound rather than a coincidence of naming.
            weighted, totals = {}, {}
            for row in rows:
                label = strip_zip_option_prefix(row.get("geo"))
                if not label:
                    continue
                delivered = _clean_int(row.get("delivered impressions"))
                if not delivered:
                    continue
                weighted[label] = weighted.get(label, 0.0) + delivered * _clean_float(row.get("vcr"))
                totals[label] = totals.get(label, 0) + delivered
            result.geo_vcr = {label: weighted[label] / totals[label]
                             for label in totals if totals[label]}

    # Flights: DETAILS BY FLIGHT first (it carries uniques), the untitled
    # booked/delivered tab otherwise. Booked impressions ride along from the
    # untitled tab by matching dates, so a by-flight table can show both.
    booked_by_dates = {}
    ws = _find_one(index, _UNTITLED_FLIGHT_DETAIL)
    if ws is not None:
        for row in _sheet_rows(ws):
            key = (_as_date(row.get("flight start date")), _as_date(row.get("flight end date")))
            booked_by_dates[key] = booked_by_dates.get(key, 0) + _clean_int(row.get("booked impressions"))
            if _campaign_id(row.get("campaign id")):
                result.line_booked.append({
                    "campaign_id": _campaign_id(row.get("campaign id")),
                    "geo": strip_zip_option_prefix(row.get("geo")), "start": key[0], "end": key[1],
                    "booked": _clean_int(row.get("booked impressions")),
                    "delivered": _clean_int(row.get("delivered impressions"))})
    flight_rows = []
    ws = _find_one(index, _FLIGHT_DETAIL)
    if ws is not None:
        for row in _sheet_rows(ws):
            if str(row.get("campaign id") or "").strip().upper() == "TOTAL":
                continue
            start, end = _as_date(row.get("flight start date")), _as_date(row.get("flight end date"))
            flight_rows.append({"start": start, "end": end,
                                "impressions": _clean_int(row.get("total impressions")),
                                "uniques": _clean_int(row.get("uniques"))})
            if _campaign_id(row.get("campaign id")):
                result.line_flights.append({
                    "campaign_id": _campaign_id(row.get("campaign id")),
                    "name": str(row.get("campaign name") or "").strip(),
                    "geo": strip_zip_option_prefix(row.get("geo")), "start": start, "end": end,
                    "impressions": _clean_int(row.get("total impressions")),
                    "uniques": _clean_int(row.get("uniques")),
                    "frequency": _clean_float(row.get("frequency")) or None})
        # Booked is per (dates, geo) on the untitled tab; give each date pair's
        # booked total to the first row carrying it so the merge sums it once.
        seen = set()
        for row in flight_rows:
            key = (row["start"], row["end"])
            row["booked"] = booked_by_dates.get(key, 0) if key not in seen else 0
            seen.add(key)
    elif booked_by_dates:
        ws = _find_one(index, _UNTITLED_FLIGHT_DETAIL)
        for row in _sheet_rows(ws):
            flight_rows.append({"start": _as_date(row.get("flight start date")),
                                "end": _as_date(row.get("flight end date")),
                                "impressions": _clean_int(row.get("delivered impressions")),
                                "uniques": 0, "booked": _clean_int(row.get("booked impressions"))})
    result.flights = merge_flights(flight_rows)

    ws = _find_one(index, _CREATIVE_FLIGHTS)
    if ws is not None:
        for row in _sheet_rows(ws):
            name = str(row.get("creative name") or "").strip()
            start, end = _as_date(row.get("flight start date")), _as_date(row.get("flight end date"))
            if name and start and end:
                result.creative_flights.append({
                    "name": name, "start": start, "end": end,
                    "impressions": _clean_int(row.get("delivered impressions")),
                    "vcr": _clean_float(row.get("vcr"))})

    _merge_delivery_spots(result)
    result.live_sports = _detect_live_sports(wb, index, result.warnings)
    if result.live_sports is not None:
        _settle_ott_kpi(index, result)
    _parse_campaign_lines(wb, index, result)

    return result


def _parse_campaign_lines(wb, index, result):
    """Packages, data segments and each campaign line's own households and
    frequency. A line's segment is the data segment its campaign name
    carries ("... - DEMO Spanish Speakers - PREM OTT/CTV ..."); a line
    naming none takes a segment whose delivered impressions match its own
    exactly (the two tabs sum the same rows) -- "No Data Targeting"."""
    for header, out in ((_PRODUCT_PACKAGE, result.packages), (_DATA_SEGMENT, result.segments)):
        ws = _find_one(index, header)
        if ws is not None:
            for row in _sheet_rows(ws):
                name = str(row.get(header[0]) or "").strip()
                if name and name.upper() != "TOTAL":
                    out.append((name, _clean_int(row.get("delivered impressions"))))
    sheets = _sheets_with(wb, _CAMPAIGN_DETAIL_COLUMNS)
    if not sheets:
        return
    named = sorted((s for s, _n in result.segments), key=len, reverse=True)
    lines = []
    for row in _sheet_rows(sheets[0]):
        name = str(row.get("campaign name") or "").strip()
        if not name or str(row.get("campaign id") or "").strip().upper() == "TOTAL":
            continue
        impressions = _clean_int(row.get("campaign total impressions"))
        segment = next((s for s in named if s.lower() in name.lower()), None)
        geo = strip_zip_option_prefix(row.get("geo")) if row.get("geo") not in (None, "-") else ""
        lines.append({"name": name, "segment": segment, "impressions": impressions,
                      "campaign_id": _campaign_id(row.get("campaign id")),
                      "start": _as_date(row.get("campaign start date")),
                      "end": _as_date(row.get("campaign end date")),
                      "households": _clean_int(row.get("campaign total uniques")) or None,
                      "frequency": _clean_float(row.get("campaign frequency")) or None,
                      # wrap-up bank review (2026-11-30): the line's own geo and its
                      # VCR, for the per-campaign region delivery table.
                      "geo": geo, "vcr": result.geo_vcr.get(geo) if geo else None})
    taken = {line["segment"] for line in lines if line["segment"]}
    for line in lines:
        if line["segment"] is None:
            match = [s for s, n in result.segments if n == line["impressions"] and s not in taken]
            if len(match) == 1:
                line["segment"] = match[0]
                taken.add(match[0])
    result.campaign_lines = lines


def _detect_live_sports(wb, index, warnings):
    """The live-sports block, or None. Both export formats are read (see the
    _SPORTS_EVENT_COLUMNS note). A tab that sets out to list games but can't
    be read is reported in `warnings` rather than dropped -- the rep would
    otherwise get a report silently missing a package the client paid for."""
    event_tabs = _sheets_with(wb, _SPORTS_EVENT_COLUMNS, need_vcr=True)
    for ws in event_tabs:
        sports = _parse_live_sports(wb, index, ws)
        if sports.events:
            return sports
    unreadable = [ws.title for ws in wb.worksheets if _looks_like_event_tab(ws)]
    if unreadable:
        names = ", ".join(f"\"{_normalize_cell(t).upper()}\"" for t in unreadable)
        warnings.append(
            f"This delivery file has a live sports games tab ({names}) that couldn't be read, "
            f"so the live sports section is left out of the report. Please use \"Report an "
            f"issue\" so the new layout can be supported.")
    return None


def _settle_ott_kpi(index, result):
    """With a sports block present, two KPI tabs can share the OTT header
    exactly (the 2026-11 format). The OTT figure is the one that ISN'T the
    sports total; the first-found tab is only trusted when it doesn't match
    the sports block, so the two can never be swapped by tab order."""
    sports_total = result.live_sports.delivered_impressions
    candidates = [rows[0] for rows in (_sheet_rows(ws) for ws in index.get(_KPI_DELIVERY, []))
                  if rows]
    ott = [r for r in candidates if _clean_int(r.get("delivered impressions")) != sports_total]
    if ott:
        result.delivered_impressions = _clean_int(ott[0].get("delivered impressions"))
        result.vcr = _clean_float(ott[0].get("vcr"))


def _parse_live_sports(wb, index, event_ws):
    """The live-sports block, found via `event_ws` (its game-level tab --
    see _SPORTS_EVENT_COLUMNS). Reads both formats: league, delivered geo and
    the per-row RFPID are each optional, and VCR is "VCR %" or "VCR"."""
    header = _sheet_header(event_ws)
    vcr_col = _vcr_column(header)
    events = []
    for row in _sheet_rows(event_ws):
        day = row.get("date")
        day = day.date() if hasattr(day, "date") else day
        if day is None:
            continue
        events.append(LiveSportsEvent(
            day=day,
            league=str(row.get("league") or "").strip(),
            network=str(row.get("network") or "").strip(),
            event=str(row.get("event") or "").strip(),
            delivered_impressions=_clean_int(row.get("delivered impressions")),
            completed_impressions=_clean_int(row.get("completed impressions")),
            vcr=_clean_float(row.get(vcr_col)),
            rfpid=str(row.get("rfpid") or "").strip(),
            package=str(row.get("package type") or "").strip(),
        ))
    events.sort(key=lambda e: e.day)

    result = LiveSportsDelivery(events=events)

    # DETAILS BY CAMPAIGN (sports) carries each package's identity and goal,
    # one row per RFPI. The older format had one row; the 2026-11 NWFCU file
    # has three across two RFPIDs, so totals sum every row, the flight spans
    # earliest start to latest end, and every RFPID is kept.
    details = _sheets_with(wb, _SPORTS_DETAILS_COLUMNS)
    detail_rows = [r for r in (_sheet_rows(details[0]) if details else []) if r.get("rfpid")]
    if detail_rows:
        first = detail_rows[0]
        for r in detail_rows:
            rfpid = str(r.get("rfpid") or "").strip()
            if rfpid and rfpid not in result.rfpids:
                result.rfpids.append(rfpid)
        result.rfpid = " + ".join(result.rfpids)
        result.rfpi = str(first.get("rfpi") or "").strip()
        result.client = str(first.get("client") or "").strip()
        result.package_type = " + ".join(booking_order_packages(detail_rows))
        result.delivered_geo = str(first.get("delivered geo") or "").strip()
        starts = [_as_date(r.get("flight start date")) for r in detail_rows]
        ends = [_as_date(r.get("flight end date")) for r in detail_rows]
        result.flight_start = min((d for d in starts if d), default=None)
        result.flight_end = max((d for d in ends if d), default=None)
        result.flight_goal = sum(_clean_int(r.get("flight goal")) for r in detail_rows)
        result.delivered_impressions = sum(_clean_int(r.get("delivered impressions")) for r in detail_rows)
        result.completed_impressions = sum(_clean_int(r.get("completed impressions")) for r in detail_rows)
    else:
        # Shouldn't happen on a real export (the details tab is what names
        # the RFPID/goal), but never leave headline figures at zero when the
        # event rows themselves have them.
        result.delivered_impressions = sum(e.delivered_impressions for e in events)
        result.completed_impressions = sum(e.completed_impressions for e in events)
        for e in events:
            if e.rfpid and e.rfpid not in result.rfpids:
                result.rfpids.append(e.rfpid)
        result.rfpid = " + ".join(result.rfpids)
    # VCR recomputed from the summed totals rather than trusted per-row --
    # impression-weighted by construction, the same discipline geo_vcr
    # already follows, and correct in the multi-row case.
    result.vcr = (result.completed_impressions / result.delivered_impressions
                 if result.delivered_impressions else 0.0)

    ws = _find_one(index, _SPORTS_BY_NETWORK)
    if ws is not None:
        for row in _sheet_rows(ws):
            name = str(row.get("network") or "").strip()
            if name:
                result.by_network.append((name, _clean_int(row.get("delivered impressions"))))

    ws = _find_one(index, _SPORTS_BY_LEAGUE)
    if ws is not None:
        for row in _sheet_rows(ws):
            name = str(row.get("league") or "").strip()
            if name:
                result.by_league.append((name, _clean_int(row.get("delivered impressions"))))

    for geo_header in _SPORTS_GEO_HEADERS:
        ws = _find_one(index, geo_header)
        if ws is not None:
            for row in _sheet_rows(ws):
                name = str(row.get(geo_header[0]) or "").strip()
                if name:
                    result.markets.append((name, _clean_int(row.get("delivered impressions"))))
            break
    result.markets.sort(key=lambda m: -m[1])
    if not result.delivered_geo and result.markets:
        result.delivered_geo = result.markets[0][0]

    return result


# ---------------------------------------------------------------------------
# OTT Retargeting (Audience Marketplace) export -- a THIRD, separate export
# type from a THIRD dashboard, never part of the Attribution/Delivery
# delivery set. ATTRIBUTION_REPORT_PLAN.md's own OTT retargeting slide spec
# (2026-09-10, Matt) -- pure parsing only; the slide-fill code is blocked on
# Matt's own v0_6 template, same as the response-profile addition above.
# ---------------------------------------------------------------------------

_OTT_KPI = ("impressions", "clicks", "ctr", "actions")
_OTT_CREATIVE_DETAIL = ("campaign name", "creative name", "destination url",
                        "impressions", "clicks", "ctr", "actions")
_OTT_AD_SIZE = ("ad size", "impressions", "clicks", "ctr")
_OTT_SCREEN = ("clicks", "screen")
_OTT_BLENDED = ("blended impressions", "uniques", "blended frequency")
_OTT_CREATIVE_PREVIEW = ("ad", "preview", "impressions", "clicks", "ctr")
_OTT_DAILY = ("date", "impressions", "clicks", "ctr")

# Plain-English IAB names, per Matt's own spec -- the export only ever
# carries the bare WxH string.
_AD_SIZE_LABELS = {
    "320x50": "mobile banner",
    "300x250": "medium rectangle",
    "728x90": "leaderboard",
    "300x600": "half page",
    "160x600": "skyscraper",
}


@dataclass
class OTTCreativeRow:
    creative_name: str
    destination_url: str
    ad_size: str            # "" when no known size matched the filename
    impressions: int
    clicks: int
    ctr: float
    campaign: str = ""      # the creative's own campaign line (names its RFPID)


@dataclass
class OTTCreativeGroup:
    """One real creative CONCEPT, summed across every ad size it ran in --
    Matt's own rule: a slide shows one row per creative idea, not one per
    file. `base_name` is the raw filename with its size suffix and
    extension stripped (see `_creative_base_name`) -- a rep-facing label
    is a Generate-time, app.py-level concern (editable, like the delivery
    geo cell already is), not this module's job."""
    base_name: str
    impressions: int
    clicks: int
    ctr: float
    sizes: list = field(default_factory=list)


@dataclass
class OTTAdSizeRow:
    ad_size: str
    label: str               # plain-English IAB name, or ad_size itself if unrecognized
    impressions: int
    clicks: int
    ctr: float


@dataclass
class OTTRetargetingExport:
    source_name: str = ""
    impressions: int = 0
    clicks: int = 0
    ctr: float = 0.0
    actions: int = 0
    has_actions: bool = False        # present-and->0, same detection rule as conversions
    by_creative: list = field(default_factory=list)      # [OTTCreativeRow], raw, one per file
    creative_groups: list = field(default_factory=list)  # [OTTCreativeGroup], summed per concept
    by_ad_size: list = field(default_factory=list)        # [OTTAdSizeRow]
    by_screen: list = field(default_factory=list)         # [(screen, clicks)], export's own order
    blended_impressions: int = 0     # CTV (Premion) + this retargeting layer, combined
    blended_uniques: int = 0
    blended_frequency: float = 0.0   # = blended_impressions / blended_uniques on the one real
                                      # fixture checked (950,329 / 14,572 = 65.22) -- a real
                                      # computed average, not a mislabeled field, but see
                                      # DECISIONS.md for why 65x reads so high and is still real
    creative_previews: dict = field(default_factory=dict)  # {creative_name: preview image URL}
    # [{"name", "rfpid", "impressions", "clicks", "ctr"}] -- one per campaign
    # line that names its RFPID (the per-audience retargeting lines), from any
    # campaign-detail tab, de-duplicated by name. The multi-audience slide
    # ties a line to its audience through the RFPID.
    campaign_lines: list = field(default_factory=list)
    # [(date, impressions, clicks)] -- the CAMPAIGN SUMMARY tab's daily rows,
    # days with no impressions dropped (wrap-up review: weekly click-through).
    daily: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


def _match_known_ad_size(creative_name, known_sizes):
    """The ad size embedded in a creative filename, matched against the
    real sizes THIS export's own AD SIZE DETAILS tab reported -- never a
    bare regex guess, so a campaign name that happens to contain digits
    can't be mistaken for a size. "" when none of the known sizes appears
    in the name (an export with no ad-size tab, or a naming convention
    that doesn't embed the size)."""
    for size in known_sizes:
        if size in creative_name:
            return size
    return ""


_CREATIVE_EXT_RE = re.compile(r"\.(jpg|jpeg|png|gif)$", re.IGNORECASE)

# A/B-variant markers on an otherwise identical creative name -- NWFCU
# review, 2026-09-17, a real find: "ROS", "ROS_ALT" and "ROS (1)" are one
# creative CONCEPT run as three uploaded variants, not three creatives, and
# a client reading three near-identical rows reads it as clutter, not
# insight. Stripped the same way an ad-size suffix already is, trailing
# only (never mid-string, so a creative genuinely named "ALT-Text-Version"
# up front is untouched).
_CREATIVE_VARIANT_RE = re.compile(r"[\s_-]*\(\d+\)$|[\s_-]+ALT\d*$", re.IGNORECASE)


def _creative_base_name(creative_name, ad_size):
    """The creative's identity with its own ad-size suffix, file extension,
    and A/B-variant marker stripped -- two creatives sharing this are the
    SAME creative CONCEPT (different sizes, or different uploaded variants
    of the same creative -- "ROS"/"ROS_ALT"/"ROS (1)" all reduce to "ROS"),
    per Matt's own rule: a BY CREATIVE table shown "only when creative
    names differ beyond their size suffix." """
    name = creative_name
    if ad_size:
        name = name.replace(f"_{ad_size}", "").replace(f"-{ad_size}", "").replace(ad_size, "")
    name = _CREATIVE_EXT_RE.sub("", name)
    name = _CREATIVE_VARIANT_RE.sub("", name)
    return name.strip("_- ")


def _group_ott_creatives(rows):
    """[OTTCreativeGroup] -- one per distinct base creative name (see
    _creative_base_name), impressions/clicks SUMMED across every size of
    that creative and CTR recomputed from the summed totals, never
    averaged per-row. Order preserved from the export's own row order,
    first-seen basis."""
    groups, order = {}, []
    for row in rows:
        base = _creative_base_name(row.creative_name, row.ad_size)
        if base not in groups:
            groups[base] = {"impressions": 0, "clicks": 0, "sizes": []}
            order.append(base)
        bucket = groups[base]
        bucket["impressions"] += row.impressions
        bucket["clicks"] += row.clicks
        bucket["sizes"].append(row.ad_size)
    out = []
    for base in order:
        bucket = groups[base]
        ctr = bucket["clicks"] / bucket["impressions"] if bucket["impressions"] else 0.0
        out.append(OTTCreativeGroup(base_name=base, impressions=bucket["impressions"],
                                    clicks=bucket["clicks"], ctr=ctr, sizes=bucket["sizes"]))
    return out


def ott_creative_table_applies(groups):
    """Whether the BY CREATIVE table has anything to say -- Matt's own
    rule: shown only when creative names differ beyond their size suffix.
    One base name (Cardinal: one creative, five sizes) means there's
    nothing to break out; 2+ distinct base names (MW: three offers) means
    there is."""
    return len(groups) > 1


_OTT_CAMPAIGN_DETAIL = ("campaign name", "impressions", "clicks", "ctr", "actions")
_RFPID_IN_NAME_RE = re.compile(r"RFPID\s*-\s*(\d+)", re.I)


def parse_ott_retargeting_export(path, source_name=None):
    """OTTRetargetingExport, or raises AttributionParseError. Detected by
    the CAMPAIGN KPIs tab (Impressions | Clicks | CTR | Actions, Matt's own
    chosen anchor) -- absence of that tab means this isn't an Audience
    Marketplace / OTT Retargeting export at all.

    **The real Cardinal fixture on hand carries THREE byte-identical copies
    of the same KPI numbers** -- "CAMPAIGN KPIs", "DISPLAY KPIs" and "OTT
    RETARGETING KPIs" all held the exact same four figures (this "Audience
    Marketplace" product apparently has no separate non-retargeting
    inventory on this order to differ from). Several other tabs are
    similarly duplicated (creative details, ad size, etc., under both a
    bare and an "OTT RETARGETING "-prefixed name). CAMPAIGN KPIs is the
    one this module reads; the duplicates are never touched.
    """
    source_name = source_name or str(path)
    try:
        wb = openpyxl.load_workbook(path, data_only=True)
    except Exception as exc:                                              # noqa: BLE001
        raise AttributionParseError(
            f"Couldn't open \"{source_name}\" as an Excel file: {exc}") from exc

    index = _index_by_header(wb)
    ws = _find_one(index, _OTT_KPI)
    if ws is None:
        raise AttributionParseError(
            f"\"{source_name}\" doesn't look like an OTT Retargeting / Audience "
            f"Marketplace export -- no \"CAMPAIGN KPIs\" tab (Impressions | Clicks | "
            f"CTR | Actions) found.")

    result = OTTRetargetingExport(source_name=source_name)
    rows = _sheet_rows(ws)
    if rows:
        result.impressions = _clean_int(rows[0].get("impressions"))
        result.clicks = _clean_int(rows[0].get("clicks"))
        result.ctr = _clean_float(rows[0].get("ctr"))
        result.actions = _clean_int(rows[0].get("actions"))
    result.has_actions = result.actions > 0

    known_sizes = []
    ws = _find_one(index, _OTT_AD_SIZE)
    if ws is not None:
        for row in _sheet_rows(ws):
            size = str(row.get("ad size") or "").strip()
            if not size:
                continue
            known_sizes.append(size)
            result.by_ad_size.append(OTTAdSizeRow(
                ad_size=size,
                label=_AD_SIZE_LABELS.get(size, size),
                impressions=_clean_int(row.get("impressions")),
                clicks=_clean_int(row.get("clicks")),
                ctr=_clean_float(row.get("ctr")),
            ))

    ws = _find_one(index, _OTT_CREATIVE_DETAIL)
    creative_rows = []
    if ws is not None:
        for row in _sheet_rows(ws):
            name = str(row.get("creative name") or "").strip()
            if not name:
                continue
            creative_rows.append(OTTCreativeRow(
                creative_name=name,
                destination_url=str(row.get("destination url") or "").strip(),
                ad_size=_match_known_ad_size(name, known_sizes),
                impressions=_clean_int(row.get("impressions")),
                clicks=_clean_int(row.get("clicks")),
                ctr=_clean_float(row.get("ctr")),
                campaign=str(row.get("campaign name") or "").strip(),
            ))
    result.by_creative = creative_rows
    result.creative_groups = _group_ott_creatives(creative_rows)

    ws = _find_one(index, _OTT_SCREEN)
    if ws is not None:
        for row in _sheet_rows(ws):
            screen = str(row.get("screen") or "").strip()
            if screen:
                result.by_screen.append((screen, _clean_int(row.get("clicks"))))

    ws = _find_one(index, _OTT_BLENDED)
    if ws is not None:
        rows = _sheet_rows(ws)
        if rows:
            result.blended_impressions = _clean_int(rows[0].get("blended impressions"))
            result.blended_uniques = _clean_int(rows[0].get("uniques"))
            result.blended_frequency = _clean_float(rows[0].get("blended frequency"))

    ws = _find_one(index, _OTT_CREATIVE_PREVIEW)
    if ws is not None:
        for row in _sheet_rows(ws):
            name = str(row.get("ad") or "").strip()
            preview = str(row.get("preview") or "").strip()
            if name and preview:
                result.creative_previews[name] = preview

    if not result.by_creative and not result.by_ad_size:
        result.warnings.append(
            "No creative or ad-size detail found in this OTT Retargeting export -- "
            "only the top-line KPIs will be available.")

    seen = set()
    for ws in index.get(_OTT_CAMPAIGN_DETAIL, []):
        for row in _sheet_rows(ws):
            name = str(row.get("campaign name") or "").strip()
            match = _RFPID_IN_NAME_RE.search(name)
            if not name or not match or name in seen:
                continue
            seen.add(name)
            impressions, clicks = _clean_int(row.get("impressions")), _clean_int(row.get("clicks"))
            result.campaign_lines.append({
                "name": name, "rfpid": f"RFPID-{match.group(1)}", "impressions": impressions,
                "clicks": clicks, "ctr": clicks / impressions if impressions else 0.0})

    ws = _find_one(index, _OTT_DAILY)
    if ws is not None:
        for row in _sheet_rows(ws):
            day = row.get("date")
            day = day.date() if hasattr(day, "date") else day
            impressions = _clean_int(row.get("impressions"))
            if isinstance(day, date) and impressions:
                result.daily.append((day, impressions, _clean_int(row.get("clicks"))))
        result.daily.sort()

    return result
