"""report_assembly.py -- fills the report master deck (REPORT_MASTER_vN.pptx,
CLAUDE.md/REPORT_MASTER_README.md name the version currently active -- never
hardcode it here, same rule as the proposal master deck) from a parsed
attribution/delivery export pair into a client-ready attribution report.

Pure deck-editing (python-pptx + report_charts) -- no Streamlit, no DB. The
caller (app.py) supplies the template path, the already-parsed
AttributionExport/DeliveryExport dataclasses (attribution_import.py), and
whatever content genuinely can't be derived from the export alone (goals,
what's-next -- see ATTRIBUTION_REPORT_PLAN.md's own token-source notes).
**No-proposal mode only** (Phase 3-4 of that plan) -- the proposal-linked
content path (goals/audience/geo from a real form_json, the targeted-vs-
visitor zip overlay) is Phase 5, and is not this module's job yet.

Slide map is a bare `key:` scan, not the proposal master's anchor/carry-
forward machinery -- this is a second, much smaller deck where every slide
already carries its own key (REPORT_MASTER_README.md), so there is nothing
to fall back to and nothing to carry forward.

Fill convention matches assembly.py's own rule exactly: run-level replace
only (never `text_frame.text`, which collapses run formatting), and multi-
item content is filled by deep-copying the tokenized paragraph/row and
inserting clones as siblings. This module reuses assembly.py's primitives
(`fill_bullet_list`, `clone_table_row`, `_replace_tokens_in_text_frame`,
`_tighten_cell_paragraphs`, `_find_shape_by_name`, `delete_slide`) rather
than re-implementing the same XML-cloning logic a second time -- assembly.py
is a pure python-pptx module already, not Streamlit-coupled, so importing it
here carries no extra weight.

**Every expected token must resolve to a real value before Generate.**
`MissingTokenError` names the slide/token/reason rather than the caller
ever shipping a literal "{{TOKEN}}" or a blank cell into a client-facing
deck. `WHATS_NEXT_BULLETS` has no export-derived signal at all and is a
REQUIRED, non-defaulted parameter for exactly that reason: a rep types it
(Phase 3) or Claude drafts it from notes (Phase 4's own drafting schema);
this module never invents it. `GOALS_BULLETS` was the same until the Part
2 rework (2026-09-21) made it optional -- empty deletes its shape outright
rather than raising, since "no goals" is now expected, not an error.
`FLIGHT_LABEL` is the one OTHER token allowed to resolve to an empty string
(REPORT_MASTER_README.md's own documented exception -- "delete that tile's
shapes or leave the label with an empty value") -- Phase 3 always leaves it
blank, since deriving a real campaign flight separate from the report
period needs either a linked proposal (Phase 5) or the delivery file's own
per-campaign flight-detail tab, which -- see DECISIONS.md's attribution-
report-builder section -- turned out to carry more than one campaign's
worth of rows in the one real delivery fixture on hand, so extracting a
single flight from it isn't a Phase 3 problem with a clean answer yet.
"""
import bisect
import calendar
import copy
import fnmatch
import functools
import gzip
import io
import json
import math
import re
import types
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import unquote, urlparse

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN
from pptx.util import Emu

import analyst_import
import assembly
import attribution_benchmarks
import geo_resolver
import market_lookup
import analyst_categories
import page_stages
import report_charts
import report_wrapup
import slide_map
import targeting_map
import zip_groups as zip_groups_module
import zip_plan as zip_plan_module
from attribution_import import AttributionRow

DELIVERY_SET_RE = re.compile(r"^\s*delivery_set\s*:\s*true\s*$", re.IGNORECASE)
# Same marker-scan shape as delivery_set (ATTRIBUTION_REPORT_PLAN.md Phase 6,
# the one-slide-summary/case-study work, v0_9): a slide carrying this line
# is a standalone deliverable -- report:summary, report:case_study -- never
# part of the normal multi-slide report build. Driven off the deck itself,
# not a hardcoded key list, same reason delivery_set is: a future standalone
# slide needs no code change here to be dropped correctly.
STANDALONE_RE = re.compile(r"^\s*standalone\s*:\s*true\s*$", re.IGNORECASE)

# Longest-first, mirroring attribution_import._STATION_MARKETS -- a plain-
# language fallback for a station-pixel hint when the export's own by_market
# breakdown (the reliable source, see below) isn't populated.
_STATION_MARKET_NAMES = {"DC": "Washington, DC", "Harrisburg": "Harrisburg, PA"}


class MissingTokenError(Exception):
    """Raised naming the slide, token and reason -- never a silent blank or
    a literal "{{TOKEN}}" left in a client-facing deck."""


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------

def _int(n):
    return f"{int(round(n or 0)):,}"


def _pct(fraction, decimals=2):
    return f"{(fraction or 0.0) * 100:.{decimals}f}%"


def _money(amount):
    # Real find (Ted Britt's negative ROI, 2026-09-21): a naive f"${amount:,.0f}"
    # puts the sign AFTER the dollar sign for a negative amount ("$-30,476"),
    # since Python's own ",.0f" sign lands right before the digits, not before
    # the literal prefix. "-$30,476" is the only reading a rep would write by
    # hand -- sign first, then the currency mark.
    sign = "-" if amount < 0 else ""
    return f"{sign}${abs(amount):,.0f}"


def _money_prose(amount):
    """A dollar figure inside a sentence, rounded the way a person says it:
    "$6.3M", "$950K" (Matt, 2026-10-27: round currency in prose only; tiles
    and tables keep the exact figure)."""
    sign, value = ("-" if amount < 0 else ""), abs(amount)
    for size, suffix in ((1e9, "B"), (1e6, "M")):
        if value >= size:
            return f"{sign}${value / size:.1f}".rstrip("0").rstrip(".") + suffix
    if value >= 1e4:
        return f"{sign}${value / 1e3:.0f}K"
    return f"{sign}${value:,.0f}"


def _date_range_label(start, end):
    """"June 2026" for a whole calendar month; "Jun 1 - Jul 13, 2026"
    otherwise. Never invents a period the export didn't state -- returns
    None when either date is missing, which the caller turns into a loud
    MissingTokenError rather than a silently blank slide.

    Formats the day number by hand (`str(d.day)`, no leading zero) rather
    than strftime's `%-d`/`%#d` -- those flags are platform-specific
    (glibc/BSD vs. MSVCRT) and this app runs on Windows.
    """
    if not start or not end:
        return None
    next_month_first = date(end.year + (end.month == 12), (end.month % 12) + 1, 1)
    last_day_of_month = (next_month_first - timedelta(days=1)).day
    if start.year == end.year and start.month == end.month and start.day == 1 and end.day == last_day_of_month:
        return start.strftime("%B %Y")
    start_label = f"{start.strftime('%b')} {start.day}"
    end_label = f"{end.strftime('%b')} {end.day}, {end.year}"
    if start.year != end.year:
        start_label += f", {start.year}"
    return f"{start_label} - {end_label}"


# ---------------------------------------------------------------------------
# Slide map -- a bare key: scan, no anchors, no carry-forward
# ---------------------------------------------------------------------------

def _slide_by_key(prs):
    """{condition_key: slide_index} -- the last slide wins a duplicate key,
    matching slide_map.notes_key's own "last key: line wins" rule one level
    up. Every slide in this template carries its own key (README), so an
    untagged slide is a template defect, not a case this handles."""
    out = {}
    for index, slide in enumerate(prs.slides):
        key = slide_map.notes_key(slide)
        if key:
            out[key] = index
    return out


def _is_delivery_set(slide):
    if not slide.has_notes_slide:
        return False
    return any(DELIVERY_SET_RE.match(line)
              for line in slide.notes_slide.notes_text_frame.text.splitlines())


def _is_standalone(slide):
    if not slide.has_notes_slide:
        return False
    return any(STANDALONE_RE.match(line)
              for line in slide.notes_slide.notes_text_frame.text.splitlines())


_ATTRIBUTION_ROW_LIST_FIELDS = ("by_audience", "by_creative", "by_market", "by_zip",
                                "by_channel", "by_day_of_week")


def rehydrate_attribution(attribution_dict):
    """A duck-typed stand-in for a real `attribution_import.
    AttributionExport`, built from the STORED flattened dict (`dataclasses.
    asdict()`'s own shape -- `report_json["attribution"]`, the same shape a
    freshly-parsed export flattens to at upload time). Gives every *_facts()/
    top_*_rows() function in this module the same attribute access a
    freshly-parsed export has, so they can be reused UNCHANGED for the one-
    slide-summary/case-study "regenerate later, no second draft call" path
    (ATTRIBUTION_REPORT_PLAN.md Phase 6) -- this is what makes that promise
    real rather than needing a second, dict-native copy of every fact
    function this module already has.

    Only the row-list fields need reconstructing into real `AttributionRow`
    instances (their own `.label`/`.delivered_impressions`/etc. attribute
    access, which a plain dict doesn't have) -- everything else this module
    actually reads (`by_url`, `conversions_by_url`, `by_recency`, `by_
    referral_domain`, `by_device`, scalar fields) is already a plain value
    or dict either way, which `types.SimpleNamespace` alone covers.

    Known, accepted gap: `daily_trend`/`weekly_trend`/`monthly_trend`
    (`DateSeriesPoint` lists) pass through as plain dicts, unreconstructed --
    no summary/case-study token reads them today. Reconstruct them the same
    way if one ever does.

    `flight_start`/`flight_end` need the same treatment for a different
    reason: `db._json_safe` (the thing that actually makes `dataclasses.
    asdict()`'s output jsonb-safe at `log_attribution_report` time, per that
    call site's own comment) round-trips a `date` through `date.isoformat()`
    -- so what comes BACK out of storage is a plain "2026-08-03" string, not
    a `date`. Every caller that formats a period (`_date_range_label`,
    `report_headline_facts`) calls `.year`/`.strftime` on these two fields,
    so leaving them as strings would raise the moment a regenerated summary
    tried to render its own subtitle. Reconstructed here, once, rather than
    taught to every caller.
    """
    data = dict(attribution_dict or {})
    for field_name in _ATTRIBUTION_ROW_LIST_FIELDS:
        data[field_name] = [AttributionRow(**row) for row in (data.get(field_name) or [])]
    for field_name in ("flight_start", "flight_end"):
        value = data.get(field_name)
        if isinstance(value, str):
            try:
                data[field_name] = date.fromisoformat(value[:10])
            except ValueError:
                data[field_name] = None
    return types.SimpleNamespace(**data)


def rehydrate_delivery(delivery_dict):
    """`rehydrate_attribution`'s counterpart for a stored `report_json[
    "delivery"]` dict, or None when no delivery file was ever uploaded for
    this report (same None-means-absent convention the rest of this module
    uses). No row-list fields need reconstructing -- every list field on
    `DeliveryExport` this module actually reads (`top_publishers`, `by_
    creative`) is a list of plain tuples already, not a dataclass row.

    Known, accepted gap: `live_sports`, if present, stays a plain dict
    rather than a real `LiveSportsDelivery` -- no summary/case-study token
    reads it today.
    """
    if delivery_dict is None:
        return None
    return types.SimpleNamespace(**delivery_dict)


# ---------------------------------------------------------------------------
# Facts derived from the parsed export(s) alone -- no proposal, no DB
# ---------------------------------------------------------------------------

_GEOGRAPHY_TILE_MAX_MARKETS = 2  # a tile holds one short value -- 2026-09-06 correction

# Real find, Netmaker Communications review, 2026-09-22: a bare `.title()`
# on the export's own raw DMA string ("WASHINGTON, DC (HAGRSTWN)") produced
# "Washington, Dc (Hagrstwn)" -- a state code wrongly re-cased, and a
# Nielsen short-form DMA abbreviation title-cased into a garbled word
# rather than either expanded or left recognizable as an abbreviation.
# `_dma_display_name` fixes both, confirmed against real MW/Cardinal/WAEPA/
# Netmaker fixtures (Cardinal and WAEPA carry the identical raw
# "WASHINGTON, DC (HAGRSTWN)" string, so this was already a live, silent
# defect on both before this fix). A two-letter token right after a comma
# is a US state/territory code and is forced uppercase; the parenthetical
# short-form is expanded via a small table seeded from confirmed real
# exports (HAGRSTWN/FAYETVLLE, both seen verbatim in real fixtures), or
# left UPPERCASE -- never title-cased into a fake word -- when this table
# doesn't recognize it, since an honest abbreviation reads better than a
# typo-looking one. Deliberately narrow: a multi-word market name like
# "GREENSBORO-H.POINT-W.SALEM" is untouched -- expanding "H.Point"/
# "W.Salem" is a bigger, unconfirmed guess this fix doesn't attempt.
_DMA_STATE_CODES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN", "IA",
    "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT",
    "VA", "WA", "WV", "WI", "WY", "DC", "PR",
}
_DMA_ABBREVIATION_EXPANSIONS = {"HAGRSTWN": "Hagerstown", "FAYETVLLE": "Fayetteville"}
_DMA_STATE_CODE_RE = re.compile(r",\s*([A-Za-z]{2})\b")
_DMA_PAREN_RE = re.compile(r"\(([^)]+)\)\s*$")


# The Advertiser tab names the pixel's ACCOUNT ("Northwest Federal Credit
# Union - Direct", "Northgate Automotive - Direct"); the client is the part
# before the suffix (NWFCU, 2026-11).
_CLIENT_SUFFIX_RE = re.compile(r"\s*(?:[-\u2013\u2014|]\s*|\()\s*(?:direct|agency|house|local)"
                               r"(?:\s+pixels?)?\s*\)?\s*$", re.IGNORECASE)


def clean_client_name(name):
    """A client name as a title shows it: "Northwest Federal Credit Union -
    Direct" -> "Northwest Federal Credit Union"."""
    text = str(name or "").strip()
    return _CLIENT_SUFFIX_RE.sub("", text).strip() or text


# Words two different advertisers share -- they never make two names match.
_GENERIC_NAME_WORDS = {"the", "of", "and", "a", "an", "inc", "llc", "co", "company", "corp", "group",
                       "direct", "agency", "auto", "automotive", "motors", "motor", "dealer",
                       "dealership", "cars", "credit", "union", "federal", "bank", "banking",
                       "financial", "health", "healthcare", "medical", "law", "firm", "center",
                       "services", "service", "home", "homes", "college", "university", "school",
                       "county", "city", "state", "north", "south", "east", "west", "new", "used",
                       "pixels", "pixel", "tegna", "wusa", "wusa9", "wpmt", "fox43", "premion"}
_STATION_PREFIX_RE = re.compile(r"^(?:[A-Z]{3,5}\d{0,2})$")


def _name_tokens(name):
    words = re.findall(r"[a-z0-9]+", str(name or "").lower())
    return {w for w in words if w not in _GENERIC_NAME_WORDS and not w.isdigit()}


def names_match(a, b):
    """Whether two advertiser names are the same client: one inside the
    other, or a distinctive word in common ("Northgate Rivertown Ford" /
    "Northgate Automotive"); generic words (credit, union, ford...) don't
    count."""
    na, nb = clean_client_name(a).lower(), clean_client_name(b).lower()
    if not na or not nb:
        return True
    if na in nb or nb in na:
        return True
    makes = {m.lower() for m in analyst_import._MAKE_ALIASES}
    return bool((_name_tokens(na) & _name_tokens(nb)) - makes)


def delivery_client_name(delivery):
    """The client the delivery file is for, from its campaign names
    ("WUSA - Northgate Rivertown Ford - PREM OTT/CTV - RFPID - 100001" -> "Northgate
    Rivertown Ford") or the sports block's own client; None when it names
    none."""
    for line in _get(delivery, "campaign_lines") or []:
        parts = [x.strip() for x in str(line.get("name") or "").split(" - ") if x.strip()]
        if parts and _STATION_PREFIX_RE.match(parts[0]):
            parts = parts[1:]
        if parts:
            return parts[0]
    sports = _get(delivery, "live_sports")
    client = _get(sports, "client") if sports else None
    return clean_client_name(client) if client else None


CROSS_FILE_IMPRESSION_TOLERANCE = 0.10


def cross_file_mismatches(attribution, delivery, client_name=None, sports_only=False):
    """Plain-language reasons the uploaded files may not be one campaign --
    [] when they agree. Checked: the attribution file's advertiser against
    the delivery file's client and the report's client, and the two files'
    delivered impressions (beyond +/-10%). A NWFCU report (2026-11-05) was
    built from another client's attribution file and NWFCU's delivery file:
    1,330 visitors against 601,561 impressions."""
    out = []
    attr_name = clean_client_name(_get(attribution, "client_name") or "")
    deliv_name = delivery_client_name(delivery) if delivery is not None else None
    if attr_name and deliv_name and not names_match(attr_name, deliv_name):
        out.append(f"The website attribution file is for \"{attr_name}\", but the delivery file "
                   f"is for \"{deliv_name}\".")
    report = clean_client_name(client_name or "")
    if attr_name and report and not names_match(attr_name, report):
        out.append(f"The website attribution file is for \"{attr_name}\", but this report is for "
                   f"\"{report}\".")
    a = int(_get(attribution, "delivered_impressions") or 0)
    d = 0
    if delivery is not None:
        sports = _get(delivery, "live_sports")
        d = int((_get(sports, "delivered_impressions") if sports_only and sports
                 else _get(delivery, "delivered_impressions")) or 0)
    if a and d and abs(a - d) / d > CROSS_FILE_IMPRESSION_TOLERANCE:
        out.append(f"The website attribution file counts {_int(a)} delivered impressions; the "
                   f"delivery file counts {_int(d)} ({abs(a - d) / d:.0%} apart). The two normally "
                   f"agree within {CROSS_FILE_IMPRESSION_TOLERANCE:.0%}.")
    return out


def _dma_display_name(raw_label):
    """The client-facing display form of a raw DMA string, e.g. "WASHINGTON,
    DC (HAGRSTWN)" -> "Washington, DC". See the module-level comment above
    for what this does and doesn't attempt.

    Community college review (2026-11-23): one sports export spelled the same
    market three ways -- "Washington DC (Hagerstown MD)(511)", "Washington,
    D.C." and "WASHINGTON, DC (HAGRSTWN)". Every parenthetical goes (the
    secondary city, and the Nielsen DMA code, which never reaches a client),
    "D.C." is "DC", and a trailing state code gets its comma, so all three
    read "Washington, DC" and `merge_market_rows` can fold them together."""
    text = re.sub(r"\([^)]*\)", " ", str(raw_label or ""))
    text = re.sub(r"\bD\.\s*C\.?", "DC", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip(" ,-")
    titled = text.title()

    def _fix_state(match):
        token = match.group(1)
        return f", {token.upper()}" if token.upper() in _DMA_STATE_CODES else match.group(0)
    titled = _DMA_STATE_CODE_RE.sub(_fix_state, titled)
    # "Washington Dc" -- a state code with no comma before it.
    words = titled.rsplit(" ", 1)
    if len(words) == 2 and words[1].upper() in _DMA_STATE_CODES and not words[0].endswith(","):
        titled = f"{words[0]}, {words[1].upper()}"
    # St. James review, 2026-10-09: the parenthetical is Nielsen's secondary
    # city, not part of the name a client knows the market by -- "Washington,
    # DC", never "Washington, DC (Hagerstown)".
    return _DMA_PAREN_RE.sub("", titled).strip()


def merge_market_rows(rows):
    """[(display name, impressions)] largest first: every raw market label
    normalized by `_dma_display_name` and the duplicates it reveals summed
    ("Washington DC (Hagerstown MD)(511)" and "Washington, D.C." are one
    market)."""
    merged, order = {}, []
    for label, count in rows or []:
        name = _dma_display_name(label)
        if not name:
            continue
        if name not in merged:
            merged[name] = 0
            order.append(name)
        merged[name] += int(count or 0)
    return sorted(((n, merged[n]) for n in order), key=lambda r: -r[1])


# A rep-authored zip-option label that names nothing a client would know
# ("Primary Zip List") -- the bought geos are only used as the Geography
# label when every one of them reads as a real place.
_GENERIC_GEO_WORDS = re.compile(r"\b(primary|secondary|tertiary|list|option|test|default|"
                                r"all|targeting|campaign|geo|priority|tier)\b", re.IGNORECASE)
# "High Priority Regions" / "Low Priority Regions" (multi-audience bank review,
# 2026-11) are an audience's targeting TIERS over the same places, not places:
# counting them made the cover say "8 markets" beside a 7-market export. Any
# such label sends the Geography tile back to the export's own markets.


def bought_geo_labels(delivery):
    """The delivery file's own bought geos as client-facing labels
    ("Springfield ZIPs", "Bethesda ZIPs"), or None when there are none or
    any of them is a generic list name. Preferred over DMA names for the
    recap's Geography tile: they're what the client actually bought, and a
    DMA list includes spillover markets (St. James: Baltimore, 6%)."""
    labels = [label for label, _count in (_get(delivery, "by_geo") or [])] if delivery else []
    if not labels:
        return None
    out = []
    for label in labels:
        stripped = re.sub(r"\bzips?\b", "", label, flags=re.IGNORECASE).strip(" -,")
        if not stripped or _GENERIC_GEO_WORDS.search(stripped):
            return None
        out.append(geo_display_label(label))
    return out


def geo_display_label(label):
    """A bought geo as a client reads it -- "Springfield Zips" -> "Springfield
    ZIPs"."""
    return re.sub(r"\bzips?\b", "ZIPs", str(label or ""), flags=re.IGNORECASE)


# Audience segment names as the catalog writes them ("DEMO Age A25-64,HH
# Income 150K Plus") -> how a client reads them ("Adults 25-64, HH income
# $150K+"). Stacked segments are comma-joined; each part loses its category
# prefix (the catalog's own upper-case codes) and has its age/income
# shorthand spelled out.
_SEGMENT_PREFIX_RE = re.compile(r"^(?:[A-Z][A-Z0-9&]{1,9})\s+(?=[A-Z0-9])")
_AGE_RE = re.compile(r"^Age\s+([AMWFPT])(\d{2})\s*[-–]\s*(\d{2})(\+)?$", re.IGNORECASE)
_AGE_OPEN_RE = re.compile(r"^Age\s+([AMWFPT])(\d{2})\s*(\+|Plus)$", re.IGNORECASE)
_AGE_WHO = {"a": "Adults", "m": "Men", "w": "Women", "f": "Women", "p": "People", "t": "Teens"}
_INCOME_RE = re.compile(r"^HH\s+Income\s+\$?(\d+)\s*K\s*(?:(Plus|\+)|[-–]\s*\$?(\d+)\s*K)?$",
                        re.IGNORECASE)


def audience_name(attribution, raw):
    """An audience as the slides name it: the rep's own name ("Audience
    names" in setup) when there is one, else `default_audience_name`. The
    export truncates long segment names, so the rep's name is often the
    only readable one."""
    names = getattr(attribution, "audience_names", None) or {}
    return (names.get(raw) or "").strip() or default_audience_name(
        raw, getattr(attribution, "audience_package", None),
        as_audience=has_untargeted_audience(attribution))


def with_audience_names(attribution, names, package=None):
    """A copy of `attribution` carrying the rep's audience names, and the
    package phrase (`audience_package_phrase`) an untargeted line is named
    by."""
    if attribution is None:
        return None
    out = copy.copy(attribution)
    out.audience_names = dict(names or {}) or None
    if package is not None:
        out.audience_package = package
    return out


# A line bought with no data segment ("NO DATA TARGETING") reached everyone
# watching what the package bought -- "All Spanish-language viewers", never
# "TARGETING" (auto group review, 2026-11). Package names as the delivery file writes
# them, after "PREM TV - ".
_UNTARGETED_RE = re.compile(r"^\s*(?:no data targeting|no data|untargeted|no targeting)\s*$",
                            re.IGNORECASE)
_PACKAGE_PHRASES = {"BILINGUAL SPANISH": "Spanish-language", "SPANISH": "Spanish-language",
                    "HISPANIC": "Spanish-language", "RON": "streaming",
                    "RUN OF NETWORK": "streaming"}
_PACKAGE_PREFIX_RE = re.compile(r"^\s*(?:PREM(?:ION)?\s*(?:TV|OTT|CTV)?)\s*-\s*", re.IGNORECASE)


def audience_package_phrase(delivery):
    """The delivery file's one product package as an audience reads it
    ("PREM TV - BILINGUAL SPANISH" -> "Spanish-language"); "streaming" for
    run of network, several packages, or none."""
    packages = [name for name, _n in (_get(delivery, "packages") or [])] if delivery else []
    if len(packages) != 1:
        return "streaming"
    rest = _PACKAGE_PREFIX_RE.sub("", str(packages[0])).strip().upper()
    return _PACKAGE_PHRASES.get(rest) or (rest.title() if rest else "streaming")


def is_untargeted_audience(raw):
    return bool(_UNTARGETED_RE.match(str(raw or "")))


def has_untargeted_audience(attribution):
    return any(is_untargeted_audience(r.label) for r in getattr(attribution, "by_audience", None) or [])


# Plain language for segment names (community college review, 2026-11-23):
# "Career Govt Employee" is "Government Employees" to a client, and a stack
# "Higher Education Intender, Vocational School" is one audience,
# "Higher Education & Vocational School Intenders". Whole words only.
_SEGMENT_ABBREVIATIONS = {"govt": "Government", "gov't": "Government", "gov": "Government",
                          "mgmt": "Management", "mgr": "Manager", "mgrs": "Managers",
                          "svc": "Service", "svcs": "Services", "edu": "Education",
                          "univ": "University", "assn": "Association", "prof": "Professional",
                          "profs": "Professionals", "exec": "Executive", "execs": "Executives",
                          "hlth": "Health", "ins": "Insurance", "fin": "Financial"}
# A segment's last word when it names WHO the people are -- written plural.
_SEGMENT_ROLE_NOUNS = {"employee", "intender", "owner", "professional", "worker", "buyer",
                       "shopper", "parent", "student", "homeowner", "renter", "enthusiast",
                       "traveler", "speaker", "viewer", "manager", "executive", "veteran",
                       "retiree", "graduate", "decision maker", "planner", "seeker", "member"}
_SEGMENT_CATEGORY_LEADS = {"career", "occupation", "lifestage", "lifestyle", "interest"}


def _plural_role(phrase):
    words = phrase.split()
    if not words:
        return phrase, False
    last = words[-1]
    two = " ".join(words[-2:]).lower() if len(words) > 1 else ""
    if two in _SEGMENT_ROLE_NOUNS:
        return phrase + "s", True
    if last.lower() in _SEGMENT_ROLE_NOUNS:
        return " ".join(words[:-1] + [last + "s"]), True
    if last.lower().rstrip("s") in _SEGMENT_ROLE_NOUNS and last.lower().endswith("s"):
        return phrase, True
    return phrase, False


def plain_segment_name(name):
    """A humanized segment name in plain language: abbreviations spelled
    out, a category lead word ("Career") dropped before a role, the role
    plural, and a two-part stack whose second part names no role folded into
    the first's role ("Higher Education Intenders" + "Vocational School" ->
    "Higher Education & Vocational School Intenders"). Anything else is
    returned as it came."""
    parts = [p.strip() for p in str(name or "").split(",") if p.strip()]
    if not parts:
        return str(name or "")
    out = []
    for part in parts:
        words = [_SEGMENT_ABBREVIATIONS.get(w.lower(), w) for w in part.split()]
        text, is_role = _plural_role(" ".join(words))
        # "Career Govt Employee": a category word before a singular role --
        # the catalog's own pattern -- goes. A plural name the catalog
        # already wrote for people ("Career Business Owners Executives")
        # stays as written.
        if (len(words) > 2 and words[0].lower() in _SEGMENT_CATEGORY_LEADS
                and text != " ".join(words)):
            text, is_role = _plural_role(" ".join(words[1:]))
        out.append((text, is_role))
    if (len(out) == 2 and out[0][1] and not out[1][1]
            and not re.search(r"\d|\$|income|age", out[1][0], re.IGNORECASE)):
        role_words = out[0][0].split()
        role = role_words[-1]
        if len(role_words) > 1:
            return f"{' '.join(role_words[:-1])} & {out[1][0]} {role}"
    return ", ".join(text for text, _role in out)


def default_audience_name(raw, package=None, as_audience=True):
    """An export audience label as a client reads it, before any rep edit:
    an untargeted line is "All <package> viewers"; a segment loses its
    category prefix. Beside an untargeted line (`as_audience`) a segment
    reads as an audience -- "All Spanish-language viewers" vs. "Spanish
    Speakers audience" -- so the two read as two kinds of line; otherwise
    the bare name ("Ford Intenders") as before."""
    if is_untargeted_audience(raw):
        return f"All {package or 'streaming'} viewers"
    name = plain_segment_name(humanize_segment(raw))
    if not as_audience or not name or name.lower().endswith("audience"):
        return name
    return f"{name} audience"


# A Bilingual Spanish buy reaches ONE audience: the server splits it into an
# untargeted line and a "DEMO Spanish Speakers" line, but both are Spanish
# speakers watching Spanish-language streaming (Matt, 2026-11). Comparing
# the two as audiences -- rates, households, frequency -- describes how the
# server split the order, not two audiences.
SPANISH_AUDIENCE_NAME = "Spanish speakers, reached through Spanish-language streaming"
_SPANISH_SEGMENT_RE = re.compile(r"\b(?:spanish|hispanic|latin[oax]?)\b", re.IGNORECASE)


def is_spanish_buy(attribution, delivery):
    """True when the audience lines are one Spanish-language audience: the
    delivery file's one package is Spanish-language, or (no package tab)
    an untargeted line rides beside a Spanish-language segment."""
    rows = list(getattr(attribution, "by_audience", None) or [])
    if len(rows) < 2:
        return False
    packages = [name for name, _n in (_get(delivery, "packages") or [])] if delivery else []
    if packages:
        return len(packages) == 1 and audience_package_phrase(delivery) == "Spanish-language"
    return (any(is_untargeted_audience(r.label) for r in rows)
            and all(is_untargeted_audience(r.label) or _SPANISH_SEGMENT_RE.search(str(r.label))
                    for r in rows))


def merge_spanish_audience(attribution, delivery):
    """A copy of `attribution` whose Spanish-language lines are one audience
    row (`SPANISH_AUDIENCE_NAME`), impressions summed and the rate taken from
    the sums; unchanged otherwise. Idempotent. The by-audience breakdown and
    the audience comparison then have nothing to compare and drop out."""
    if attribution is None or not is_spanish_buy(attribution, delivery):
        return attribution
    rows = list(attribution.by_audience)
    delivered = sum(r.delivered_impressions for r in rows)
    attributed = sum(r.attributed_impressions for r in rows)
    out = copy.copy(attribution)
    out.by_audience = [AttributionRow(SPANISH_AUDIENCE_NAME, delivered, attributed,
                                      attributed / delivered if delivered else 0.0,
                                      sum(r.conversion_impressions for r in rows), 0.0)]
    out.merged_audiences = [r.label for r in rows]
    names = dict(getattr(attribution, "audience_names", None) or {})
    names.setdefault(SPANISH_AUDIENCE_NAME, SPANISH_AUDIENCE_NAME)
    out.audience_names = names
    return out


def audience_delivery_lines(attribution, delivery):
    """{export audience label: delivery campaign line} for audiences that
    ran as exactly ONE campaign line -- that line's households and frequency
    are the audience's own. An audience split across several lines (geo
    splits) gets none: households across lines overlap and can't be
    summed."""
    lines = list(_get(delivery, "campaign_lines") or []) if delivery else []
    if not lines:
        return {}
    by_segment = {}
    for line in lines:
        if line.get("segment"):
            by_segment.setdefault(str(line["segment"]).strip().lower(), []).append(line)

    def key(text):
        return re.sub(r"[^a-z0-9]", "", humanize_segment(text).lower())
    out = {}
    for row in attribution.by_audience or []:
        raw = str(row.label or "").strip().lower()
        found = by_segment.get(raw) or next(
            (ls for seg, ls in by_segment.items() if key(seg) == key(row.label)), None) or next(
            # "Finance - Banking Intenders" (delivery) vs "FIN Banking
            # Intenders" (attribution): the same segment under two prefixes.
            (ls for seg, ls in by_segment.items()
             if len(key(row.label)) >= 6 and (key(seg).endswith(key(row.label))
                                             or key(row.label).endswith(key(seg)))), None)
        if found and len(found) == 1:
            out[row.label] = found[0]
        elif found and _distinct_zip_geos(found):
            # E1 (wrap-up bank review, 2026-11-30): lines on separate ZIP
            # lists reach separate households, so they add up; frequency is
            # the audience's impressions over those households.
            impressions = sum(int(l.get("impressions") or 0) for l in found)
            households = sum(int(l.get("households") or 0) for l in found)
            out[row.label] = {"name": found[0].get("name"), "segment": found[0].get("segment"),
                              "impressions": impressions, "households": households or None,
                              "frequency": impressions / households if households else None,
                              "summed_geo_lines": len(found)}
    return out


def _distinct_zip_geos(lines):
    """Every line on its own named geo (a Zip Option list), none repeated."""
    geos = [str(l.get("geo") or "").strip().lower() for l in lines]
    return all(geos) and len(set(geos)) == len(geos) and all(l.get("households") for l in lines)


_FAMILY_DROP_RE = re.compile(r"^(\d+s?|\d+_\d+_?|v\d+|_+)$", re.I)


def creative_family(names, client_name=None):
    """The words a unit's creatives share once the client's name, lengths and
    version suffixes are gone -- "Commercial Chef 15_1" and "Commercial Chef
    30" -> "Commercial Chef". None when they share nothing."""
    client = {w.lower() for w in re.findall(r"[A-Za-z]+", client_name or "")}
    word_lists = []
    for name in names or []:
        words = [w for w in re.split(r"[\s_\-]+", str(name or "")) if w]
        word_lists.append([w for w in words if w.lower() not in client
                           and not _FAMILY_DROP_RE.match(w) and not w.isdigit()])
    if not word_lists or not all(word_lists):
        return None
    common = [w for w in word_lists[0] if all(w.lower() in {x.lower() for x in ws}
                                              for ws in word_lists[1:])]
    return " ".join(common) or None


def banner_offer_pages(ott, attribution):
    """{RFPID: {"page", "page_visits"}} -- where each campaign's retargeting
    banners point (the destination URL carrying the most impressions), with
    that page's attributed visitors from the export (E1)."""
    by_rfpid = {}
    for row in getattr(ott, "by_creative", None) or []:
        match = re.search(r"RFPID\s*-\s*(\d+)", row.campaign or "", re.I)
        if not match or not row.destination_url:
            continue
        path = urlparse(row.destination_url).path.rstrip("/").lower()
        bucket = by_rfpid.setdefault(f"RFPID-{match.group(1)}", {})
        bucket[path] = bucket.get(path, 0) + int(row.impressions or 0)
    visits = {}
    for url, count in (getattr(attribution, "by_url", None) or {}).items():
        path = urlparse(url).path.rstrip("/").lower()
        visits[path] = visits.get(path, 0) + int(count or 0)
    out = {}
    for rfpid, paths in by_rfpid.items():
        path = max(paths, key=paths.get)
        if path not in visits:
            continue
        leaf = re.sub(r"\.(s?html?|php|aspx?)$", "", path.rsplit("/", 1)[-1], flags=re.I)
        out[rfpid] = {"page": leaf.replace("-", " ").replace("_", " ").title() or path,
                      "page_visits": visits[path]}
    return out


def _audience_noun(name):
    """"Spanish Speakers audience" as it is; "Banking Intenders" (a rep's
    own name) gains the word."""
    return name if str(name).lower().endswith(("audience", "viewers")) else f"{name} audience"


def humanize_segment(label):
    """See the comment above. A part none of the patterns recognize keeps its
    own words, only its category prefix removed."""
    parts = []
    for raw in str(label or "").split(","):
        part = raw.strip()
        if not part:
            continue
        for _ in range(2):   # "CUSTOM FOOD Grocery ..." carries two codes
            if part.upper().startswith("HH ") or _AGE_RE.match(part) or _INCOME_RE.match(part):
                break
            stripped = _SEGMENT_PREFIX_RE.sub("", part).strip()
            if stripped == part:
                break
            part = stripped
        age = _AGE_RE.match(part)
        age_open = _AGE_OPEN_RE.match(part)
        income = _INCOME_RE.match(part)
        if age:
            who = _AGE_WHO.get(age.group(1).lower(), "Adults")
            parts.append(f"{who} {age.group(2)}–{age.group(3)}{'+' if age.group(4) else ''}")
        elif age_open:
            parts.append(f"{_AGE_WHO.get(age_open.group(1).lower(), 'Adults')} {age_open.group(2)}+")
        elif income:
            low, plus, high = income.group(1), income.group(2), income.group(3)
            parts.append(f"HH income ${low}K+" if plus or not high
                         else f"HH income ${low}K–${high}K")
        else:
            parts.append(part)
    return ", ".join(parts) or str(label or "")


def _resolved_market_names(attribution):
    """The export's own real market names, by_market first (confirmed
    against the real MW file that the station-pixel `market_hint` can be
    flatly wrong for where a campaign actually attributed -- MW's real
    by_market rows are all North Carolina/Virginia DMAs, despite a
    DC-station pixel), falling back to a zip->market resolution. None
    when neither source has anything -- `market_hint` is a SEPARATE,
    later fallback in `geography_label` itself, not folded in here, since
    it's a single hint string, never a list to apply the 2026-09-06
    2-or-fewer rule to."""
    if attribution.by_market:
        # Spillover markets aren't where the campaign ran (campaign_market_rows).
        labels = [_dma_display_name(row.label) for row in campaign_market_rows(attribution)
                  if row.label]
        if labels:
            return labels
    if attribution.by_zip:
        zips = [row.label for row in attribution.by_zip]
        resolution = geo_resolver.zips_to_markets(zips)
        if resolution.resolved:
            return sorted((market_lookup.market_name(k) if market_lookup.available() else None) or k
                         for k in resolution.resolved)
    return None


def geography_label_from_names(names):
    """The Geography tile's one short value, given an already-resolved list
    of market names -- the shared collapse rule (2026-09-06: a tile holds
    one short value -- if a value would run past one line, it's the wrong
    container, not a fit problem) both `geography_label` (export-derived
    names) and Phase 5's proposal-linked path (`target_market_labels`-
    derived names) apply. Up to 2 real names are joined; 3 or more
    collapses to "N markets" (the full list belongs in
    `geography_overflow_bullet_from_names` instead -- never a truncated
    "X, Y, +N more" squeezed into the tile). None for an empty/falsy
    `names` -- the caller decides what to fall back to (a station-pixel
    hint for the export path; nothing at all for Phase 5, which omits the
    override entirely rather than passing an empty list)."""
    if not names:
        return None
    if len(names) > _GEOGRAPHY_TILE_MAX_MARKETS:
        return f"{len(names)} markets"
    return ", ".join(names)


def geography_overflow_bullet_from_names(names):
    """The full market list, as its own Audience-bullets line -- produced
    only when `geography_label_from_names` would collapse to "N markets"
    (more than `_GEOGRAPHY_TILE_MAX_MARKETS`). None when there's nothing to
    overflow. Shared by `geography_overflow_bullet` and Phase 5's
    proposal-linked path, same reasoning as `geography_label_from_names`."""
    if names and len(names) > _GEOGRAPHY_TILE_MAX_MARKETS:
        return "Markets: " + ", ".join(names)
    return None


def geography_label(attribution):
    """The Geography tile's one short value, from the EXPORT's own
    resolved market names, falling back to the station-pixel hint. See
    `geography_label_from_names` for the collapse rule itself."""
    label = geography_label_from_names(_resolved_market_names(attribution))
    if label:
        return label
    if attribution.market_hint:
        return _STATION_MARKET_NAMES.get(attribution.market_hint, attribution.market_hint)
    return None


def geography_overflow_bullet(attribution):
    """The export-derived overflow bullet -- see
    `geography_overflow_bullet_from_names`."""
    return geography_overflow_bullet_from_names(_resolved_market_names(attribution))


def _bucket_url(url):
    """A raw URL -> a client-readable label. Never the raw URL itself (up
    to 186 characters in a real export, meaningless to a client) --
    ATTRIBUTION_REPORT_PLAN.md's own rule for this slide. The second path
    segment is used when the first is a generic wrapper ("collections",
    "products", ...), so "/collections/beautyrest" reads as "Beautyrest"
    rather than every product page collapsing into one "Collections"
    bucket."""
    segments = [s for s in urlparse(url).path.split("/") if s]
    if not segments:
        return "Homepage"
    generic_wrappers = {"collections", "products", "category", "categories", "pages"}
    label_segment = segments[1] if segments[0].lower() in generic_wrappers and len(segments) > 1 else segments[0]
    return label_segment.replace("-", " ").replace("_", " ").title()


_GOAL_KEYWORD_STOPWORDS = {
    "the", "and", "for", "with", "this", "that", "from", "campaign", "goal",
    "goals", "drive", "driving", "measure", "measuring", "client", "over",
    "into", "about", "what", "when", "were", "have", "does", "than", "more",
    "most", "increase", "improve", "improving", "understand", "understanding",
    "evaluate", "evaluating", "whether", "concentrating", "within", "across",
}


def extract_goal_keywords(goals, notes=None):
    """A plain set of lowercase words (4+ letters, common connective words
    excluded) from the campaign's own stated goals and rep notes -- NWFCU
    review, 2026-09-17: "84 visitors on the Commanders sponsorship page" is
    goal-relevant, and this is what lets `top_url_rows` recognize that a
    page's own LABEL names something the goals talk about, deterministically
    (a substring match, never a fuzzy/ML one) rather than needing the model
    to somehow reach past the table's own row cap after the fact."""
    text = " ".join(list(goals or []) + ([notes] if notes else []))
    words = re.findall(r"[a-z][a-z'-]{3,}", text.lower())
    return {w for w in words if w not in _GOAL_KEYWORD_STOPWORDS}


def _exact_reach(page_visitors, page_count, total_visitors):
    """A row's REACH (share of the campaign's attributed unique visitors),
    or None when it can't be known. The export gives unique visitors PER
    PAGE; a row that aggregates several pages sums those, counting a visitor
    once per page they viewed -- that sum is page visits, not visitors
    (Ted Britt, Aug 2026: 8,694 page-visitor counts over 2,671 visitors, an
    "Other pages" row at 285%). Only a single-page row's reach is exact."""
    if page_count != 1 or not total_visitors:
        return None
    reach = page_visitors / total_visitors
    return reach if reach <= 1 else None


def assert_shares_within_bounds(rows, keys=("_share_raw", "_visit_share_raw", "reach")):
    """Raise ValueError if any share-like figure in `rows` exceeds 100%.
    Unreachable by construction (visit shares are parts of a whole, reach
    is only ever computed for a single page) -- this is the guard that
    keeps it that way."""
    for row in rows:
        for key in keys:
            value = row.get(key)
            if isinstance(value, (int, float)) and value > 1 + 1e-9:
                raise ValueError(f"{row.get('label')!r} {key} is {value:.1%} -- a share of "
                                 f"visitors or visits can't exceed 100%")


# ---------------------------------------------------------------------------
# Pages, page groups, confirmation pages and the goal path (St. James review,
# 2026-10-09). The export counts unique visitors PER PAGE, so a page row is a
# real visitor count -- and a row that adds several pages together is not
# (a visitor who saw both is counted twice). Page tables therefore show one
# page per row, labelled "Visitors", and nothing here sums pages into a
# visitor total.
# ---------------------------------------------------------------------------

_GENERIC_PATH_WRAPPERS = {"collections", "products", "category", "categories", "pages", "en"}


# A query string the export wrote INTO the path ("/business-banking/%3Fgad_
# source%3D5%26gclid=..."): once decoded it starts at "?", "#" or an "&name="
# pair, and everything from there is tracking, not a page (bank wrap-up
# review, 2026-12-17: it showed as a page of its own with a garbage name).
_PATH_QUERY_RE = re.compile(r"[?#]|&(?=[A-Za-z_][\w.-]*=)")


def _without_path_query(path):
    return _PATH_QUERY_RE.split(path, 1)[0]


# A location page is "<Town> branch" (a bank's) or "<Town> location"; a team
# member's page is "Team page: <Name>" (2026-12-17). Read from the address:
# a locations or team folder, then one page under it.
_LOCATION_FOLDERS = {"locations", "location", "branches", "branch", "branch-locations",
                     "our-locations", "offices", "find-a-branch", "find-a-location"}
_TEAM_FOLDERS = {"team-member", "team-members", "team", "our-team", "staff", "our-staff",
                 "people", "our-people", "bio", "bios", "leadership", "meet-the-team",
                 "meet-our-team", "bankers", "lenders", "advisors", "agents", "attorneys",
                 "providers", "doctors", "physicians"}
_NOT_A_TOWN = {"corporate", "offices", "office", "headquarters", "hq", "atm", "atms", "map",
               "hours", "all", "list", "search", "main", "online", "mobile", "virtual"}
_STATE_CODES = {"al", "ak", "az", "ar", "ca", "co", "ct", "de", "dc", "fl", "ga", "hi", "id", "il",
                "in", "ia", "ks", "ky", "la", "me", "md", "ma", "mi", "mn", "ms", "mo", "mt", "ne",
                "nv", "nh", "nj", "nm", "ny", "nc", "nd", "oh", "ok", "or", "pa", "ri", "sc", "sd",
                "tn", "tx", "ut", "vt", "va", "wa", "wv", "wi", "wy"}
_BANK_SITE_RE = re.compile(r"\b(?:bank|banks|banking|credit-?union|cu|fcu)\b|bank", re.IGNORECASE)


def _title_words(tokens):
    return " ".join(t.upper() if len(t) == 1 else t.capitalize() for t in tokens)


def special_page_label(path, branch_word="location"):
    """"<Town> branch" for a page under a locations folder, "Team page:
    <Name>" for one under a team folder, else None (the path names it)."""
    segments = [s for s in str(path or "").lower().split("/") if s]
    for i, seg in enumerate(segments[:-1]):
        leaf = segments[i + 1]
        if i + 2 != len(segments):
            continue                      # only the page directly under the folder
        tokens = [t for t in re.split(r"[-_+ ]+", leaf) if t]
        if seg in _TEAM_FOLDERS:
            while tokens and tokens[-1].isdigit():
                tokens = tokens[:-1]      # "teresa-a-meley-2": a CMS duplicate marker
            if 2 <= len(tokens) <= 5 and all(t.isalpha() for t in tokens):
                return f"Team page: {_title_words(tokens)}"
        if seg in _LOCATION_FOLDERS:
            if len(tokens) > 1 and tokens[0] in _STATE_CODES:
                tokens = tokens[1:]
            elif len(tokens) > 1 and tokens[-1] in _STATE_CODES:
                tokens = tokens[:-1]
            if tokens and all(t.isalpha() for t in tokens) and len(tokens) <= 4 \
                    and not (set(tokens) & _NOT_A_TOWN):
                return f"{_title_words(tokens)} {branch_word}"
    return None


def _page_key(url):
    """One page, however the export spelled it: host without "www." or its
    TLD (mybrb.com and mybrb.bank are one site -- multi-audience bank
    review, 2026-11), path decoded and lower-cased without a trailing slash,
    "index.html*" or an ".html"/".htm" extension, and with the query string
    (utm_*, gclid, ...) and fragment dropped. Anything after a space in the
    decoded path is a tracking leftover ("forgot%208601...") and goes too."""
    parsed = urlparse(str(url or ""))
    host = (parsed.netloc or "").lower().split(":")[0]
    host = host[4:] if host.startswith("www.") else host
    host = host.rsplit(".", 1)[0] if host.count(".") >= 1 else host
    path = _without_path_query(unquote(parsed.path or "")).lower().split(" ")[0]
    path = re.sub(r"/index\.html?[^/]*$", "", path)
    path = re.sub(r"\.html?$", "", path).rstrip("/")
    return host, path


# Everyday web words a CMS runs together in a path ("openhouse",
# "enrollmentsteps", "promisescholarship") -- split only when a segment
# splits WHOLLY into known words (`_split_words`).
_COMMON_PAGE_WORDS = ("open", "house", "enrollment", "steps", "promise", "scholarship",
                      "scholarships", "adult", "education", "esl", "high", "school", "skilled",
                      "trades", "financial", "aid", "new", "student", "students", "register",
                      "online", "pay", "bill", "apply", "now", "get", "started", "find", "program",
                      "programs", "course", "courses", "career", "careers", "contact", "about",
                      "visit", "tour", "event", "events", "sign", "shop", "sale", "gift", "card",
                      "home", "page", "free", "trial", "book", "membership", "member", "join",
                      "special", "specials", "offer", "offers", "service", "services", "schedule",
                      "appointment", "local", "impact", "grant", "alert", "news", "letter")


def _page_source_path(url):
    """`_page_key`'s path with the URL's own capitals kept."""
    path = _without_path_query(unquote(urlparse(str(url or "")).path or "")).split(" ")[0]
    path = re.sub(r"/index\.html?[^/]*$", "", path, flags=re.IGNORECASE)
    return re.sub(r"\.html?$", "", path, flags=re.IGNORECASE).rstrip("/")


def _site_vocabulary(urls, extra_words=()):
    """Words the site itself uses (every hyphen/underscore token in every
    path), plus `extra_words` and `_COMMON_PAGE_WORDS` -- what a run-together
    subdomain like "performanceclub" or path like "openhouse" is split
    against."""
    vocab = {w.lower() for w in tuple(extra_words) + _COMMON_PAGE_WORDS if len(w) >= 3}
    for url in urls:
        for seg in urlparse(str(url or "")).path.split("/"):
            vocab.update(t for t in re.split(r"[-_.]+", seg.lower()) if len(t) >= 3 and t.isalpha())
    return vocab


# Words a page label keeps in capitals (community college follow-up,
# 2026-11-23: "Nursing Lpn Certificate"). Never a word that is also an
# ordinary lowercase word in a URL ("us" in about-us, "as", "act").
_LABEL_ACRONYMS = {
    "lpn", "rn", "cna", "ged", "esl", "hvac", "cdl", "it", "emt", "bsn", "msn", "adn", "lvn",
    "cpr", "ems", "stem", "cad", "cnc", "asl", "gpa", "fafsa", "faq", "ai", "tv", "ctv", "ott",
    "atm", "apr", "heloc", "ira", "hsa", "fsa", "suv", "vin", "cpa", "dui", "dwi", "llc", "ada",
    "nfl", "ncaa", "usa", "dc", "ev", "ac", "hr", "pga", "mba", "phd", "ce", "cte", "esol",
    "aas", "aa", "aos", "bas", "bsw", "msw", "lmsw", "ccna", "dmv",
    "gmc", "cdjr", "cjdr", "bmw", "vw",
}
_LABEL_ACRONYM_PLURALS = {"faqs": "FAQs", "cnas": "CNAs", "lpns": "LPNs", "rns": "RNs",
                          "suvs": "SUVs", "evs": "EVs", "atms": "ATMs", "iras": "IRAs"}


def _label_word(word):
    """One word of a page label: a known acronym in capitals, a word already
    all capitals in the source URL kept as it is, anything else capitalized."""
    if not word:
        return word
    low = word.lower()
    if low in _LABEL_ACRONYM_PLURALS:
        return _LABEL_ACRONYM_PLURALS[low]
    if low in _LABEL_ACRONYMS:
        return word.upper()
    if len(word) >= 2 and (word.isupper() or any(c.isupper() for c in word[1:])):
        return word
    return word.title() if word.isalpha() else word[:1].upper() + word[1:]


def _label_title(text):
    """str.title() for a page label, acronyms kept (`_label_word`)."""
    return " ".join(_label_word(w) for w in str(text or "").split(" "))


def _split_words(text, vocab):
    """"performanceclub" -> "Performance Club" when it splits wholly into
    known words (longest match first); else the text title-cased."""
    words, rest = [], text.lower()
    while rest:
        match = next((rest[:n] for n in range(len(rest), 2, -1) if rest[:n] in vocab), None)
        if match is None:
            return _label_title(text)
        words.append(match)
        rest = rest[len(match):]
    return " ".join(_label_word(w) for w in words)


def _host_words(host, vocab):
    """The client-readable name of a non-www subdomain ("performanceclub" ->
    "Performance Club"), or None for the main site. `host` is a _page_key
    host -- "www." and the TLD already gone ("club.example", "example")."""
    parts = (host or "").split(".")
    if len(parts) < 2 or parts[0] in ("www", "m"):
        return None
    return _split_words(parts[0], vocab)


_PAGE_FILE_EXT_RE = re.compile(r"\.(?:aspx?|html?|php|jsp|cfm)$", re.IGNORECASE)


# A one-segment folder name no client can read ("hs", "vssc") -- shown only
# as its child section's hub, or as its path (community college review,
# 2026-11-23: "Hs" was the second-most-visited page on two slides). Short
# words a reader does know stay.
_READABLE_SHORT_SEGMENTS = {"faq", "faqs", "blog", "news", "home", "shop", "cart", "menu", "team",
                            "jobs", "help", "give", "tour", "food", "golf", "spa", "pool", "deals",
                            "sale", "auto", "cars", "loan", "rates", "pay", "book", "join", "apply",
                            "art", "arts", "camp", "kids", "gym", "swim", "about", "events", "store"}


def _bare_segment(segment):
    seg = str(segment or "").lower()
    return (seg.isalpha() and len(seg) <= 4 and seg not in _READABLE_SHORT_SEGMENTS
            and seg not in _GENERIC_PATH_WRAPPERS)


# Vehicle brands a dealer's URLs run together ("tysonschevygmc"): split on,
# and cased by `_label_word` (GMC, CDJR, BMW, VW are in _LABEL_ACRONYMS).
_LABEL_BRANDS = {"chevy", "chevrolet", "gmc", "cdjr", "cjdr", "ford", "toyota", "honda", "nissan",
                 "hyundai", "kia", "subaru", "mazda", "jeep", "dodge", "chrysler", "ram", "buick",
                 "cadillac", "lincoln", "bmw", "audi", "vw", "volkswagen", "lexus", "acura",
                 "infiniti", "volvo", "mitsubishi", "genesis", "porsche", "mercedes", "benz",
                 "fiat", "jaguar", "mini"}
# Words a page label may hold even when the site never writes them apart.
_KNOWN_LABEL_WORDS = (set(_COMMON_PAGE_WORDS) | _LABEL_BRANDS | _READABLE_SHORT_SEGMENTS
                      | {"campaign", "landing", "inventory", "used", "search", "vehicle", "vehicles",
                         "location", "locations", "trade", "sell", "buy", "finance", "lease",
                         "parts", "certified", "staff", "work", "with", "under", "all", "and",
                         "the", "for", "our", "your", "you", "us", "my", "of", "to", "in", "at",
                         "map", "buy", "car", "new", "now", "pre", "own", "via", "all",
                         "thank", "saved", "payment", "calc", "calculator", "qualify", "hours",
                         "value", "trade", "credit", "test", "drive", "directions"})
# Two-letter words a run-together page name ends with ("contactus", "mysaved...").
_SHORT_LABEL_WORDS = {"us", "my"}
# An ID, not a word: a VIN, a hash, a long number ("1g1yu3d65g5611106").
# Letters and digits interleaved, or a long number; a word then a number
# ("america250", "sierra1500") is a name, not an ID.
_ID_TOKEN_RE = re.compile(r"^(?=[a-z0-9]{6,}$)(?:[a-z]*\d+[a-z]+\d|\d+[a-z]+[a-z]*\d)[a-z0-9]*$"
                          r"|^\d{6,}$", re.IGNORECASE)
_CAMPAIGN_PATH_RE = re.compile(r"campaign|landing|(?:^|/)lp(?:/|$|[-_])|promo", re.IGNORECASE)


def _split_known(text, words, min_len=3):
    """`text` split wholly into `words` with the fewest parts, or None."""
    text = text.lower()
    best = {0: []}
    for i in range(len(text)):
        if i not in best:
            continue
        for j in range(len(text), i, -1):
            part = text[i:j]
            if part in words and (len(part) >= min_len or part in _LABEL_BRANDS
                                  or part in _SHORT_LABEL_WORDS
                                  or part in _LABEL_ACRONYMS):
                if j not in best or len(best[j]) > len(best[i]) + 1:
                    best[j] = best[i] + [part]
    return best.get(len(text))


# Brands that split a run-together store name on their own; the others
# ("ford", "ram", "kia") end ordinary names ("Stratford", "Cranford") and
# split only beside a second brand ("...chevygmc").
_STRONG_BRANDS = {"chevy", "chevrolet", "gmc", "cdjr", "cjdr", "toyota", "honda", "nissan", "hyundai",
                  "subaru", "mazda", "chrysler", "cadillac", "volkswagen", "lexus", "acura",
                  "infiniti", "mitsubishi", "bmw", "vw"}


def _token_label(token, vocab, whole=False):
    """(label, readable) for one hyphen-separated URL token: a known word as
    it is; a whole segment run together split as before ("newspecials" ->
    "New Specials"); a store name run into brand words ("clarksvillechevygmc"
    -> "Clarksville Chevy GMC"); an ID, or a word behind a stray code
    ("fdcampaign"), is not readable."""
    low = token.lower()
    if not low.isalnum():
        return _label_title(token), True
    if low.isdigit():
        # A number in words is a number ("awarded-870000-..."); a segment
        # that is only a long number is an ID.
        return token, not (whole and len(low) >= 6)
    if _ID_TOKEN_RE.match(low):
        return token, False
    if not low.isalpha() or low in _KNOWN_LABEL_WORDS or low in _LABEL_ACRONYMS:
        return _label_word(token), True
    words = (set(vocab or ()) | _KNOWN_LABEL_WORDS) - {low}
    if whole and len(low) >= 8:
        # The site's own words first, longest match first, as before; then
        # only everyday words, fewest parts ("newspecials" -> "New Specials",
        # where "news" first leaves "pecials").
        split = _split_words(low, words)
        if " " in split:
            return split, True
        parts = _split_known(low, _KNOWN_LABEL_WORDS)
        if parts and len(parts) > 1:
            return " ".join(_label_word(w) for w in parts), True
    if len(low) >= 7:
        # A store name ahead of brand words ("tysons" + chevy gmc).
        for i in range(4, len(low) - 1):
            tail = _split_known(low[i:], _LABEL_BRANDS, min_len=2)
            if tail and (len(tail) >= 2 or tail[0] in _STRONG_BRANDS):
                return " ".join([_label_word(low[:i])] + [_label_word(w) for w in tail]), True
    if len(low) >= 6 and token == low:   # "TDClient": capitals the site wrote on purpose
        # A known word behind a stray code of 2-3 consonants ("fd" + campaign);
        # never a plural or suffix ("trucks", "finder"), never one letter
        # ("p" + lease).
        for n in (2, 3):
            word, code = low[n:], low[:n]
            if len(word) >= 4 and word in words and code not in words \
                    and code not in _LABEL_ACRONYMS and not set(code) & set("aeiouy"):
                return token, False
    return _label_word(token), True


def _segment_label(segment, vocab=None):
    """(label, readable) for one path segment; see `_token_label`. An ID
    beside real words is a tracking leftover and is dropped ("...-gt-<VIN>");
    a plain number stays ("donates-250000")."""
    seg = re.sub(r"-{2,}", " & ", str(segment or ""))
    seg = re.sub(r"\s+", " ", seg.replace("-", " ").replace("_", " ")).strip()
    tokens = [t for t in seg.split(" ") if t]
    worded = [t for t in tokens if t.isdigit() or not _ID_TOKEN_RE.match(t)]
    if any(t.isalpha() and len(t) >= 3 for t in worded) and len(worded) < len(tokens):
        tokens = worded
    out, readable = [], True
    for token in tokens:
        if token == "&":
            out.append(token)
            continue
        label, ok = _token_label(token, vocab, whole=len(tokens) == 1)
        readable = readable and ok
        out.append(label)
    return " ".join(out), readable


def _segment_title(segment, vocab=None):
    """"records--registration" -> "Records & Registration" (a CMS writes "&"
    as a double hyphen); "enrollmentsteps" -> "Enrollment Steps" when the
    site's own words split it wholly."""
    seg = re.sub(r"-{2,}", " & ", str(segment or ""))
    seg = seg.replace("-", " ").replace("_", " ")
    seg = re.sub(r"\s+", " ", seg).strip()
    if vocab and " " not in seg and len(seg) >= 8 and seg.isalpha():
        split = _split_words(seg, set(vocab) - {seg.lower()})
        if " " in split:
            return split
    return _label_title(seg)


def _path_label(path, vocab=None, hub_label=None):
    segments = [_PAGE_FILE_EXT_RE.sub("", s) for s in path.split("/") if s]
    segments = [s for s in segments if s and s.lower() != "default"]
    if segments and segments[0].lower() in _GENERIC_PATH_WRAPPERS and len(segments) > 1:
        segments = segments[1:]
    if not segments:
        return "Homepage"
    if len(segments) == 1 and _bare_segment(segments[0]):
        return hub_label or path
    if len(segments) > 1 and _bare_segment(segments[0]):
        segments = segments[1:]
        if len(segments) == 1 and _bare_segment(segments[0]):
            return path
    if len(segments) > 1 and _ID_TOKEN_RE.match(segments[-2]) and len(segments[-1]) <= 3:
        return None                      # "/inventory/<VIN>/cta": a code under an ID
    shown = [segments[0]] if len(segments) == 1 else [segments[0], segments[-1]]
    titled = [_segment_label(seg, vocab) for seg in shown]
    if not all(ok for _, ok in titled):
        return None                      # a raw slug: page_labels falls back
    titled = [label for label, _ in titled]
    return titled[0] if len(titled) == 1 else f"{titled[0]} / {titled[-1]}"


# A 17-character VIN (no I, O or Q) in a vehicle page's address.
_VIN_RE = re.compile(r"(?<![a-z0-9])(?=[a-hj-npr-z0-9]*\d)[a-hj-npr-z0-9]{17}(?![a-z0-9])", re.IGNORECASE)


def _vin_vehicle_label(url):
    """The vehicle a page with a VIN in its address shows, or None (a year
    in a news story's address is not a vehicle)."""
    return _auto_vehicle_label(url) if _VIN_RE.search(_page_source_path(url)) else None


def slug_fallback_label(url, vocab=None):
    """A page whose address reads as no words ("Fdcampaign Do", a VIN):
    the vehicle it shows, "Campaign landing page" for a campaign URL, its
    readable folder ("Programs page"), else "Website page" -- never the raw
    slug (Matt, 2026-11-24). The page's own title, once read, wins over all
    of these (`page_rows`)."""
    vehicle = _vin_vehicle_label(url)
    if vehicle:
        return vehicle
    path = _page_source_path(url)
    if _VIN_RE.search(path):
        return "Vehicle page"              # a VIN and no model year to name it by
    if _CAMPAIGN_PATH_RE.search(path):
        return "Campaign landing page"
    for seg in [_PAGE_FILE_EXT_RE.sub("", x) for x in path.split("/") if x][:-1]:
        label, ok = _segment_label(seg, vocab)
        if ok and any(c.isalpha() for c in seg) and not _bare_segment(seg) \
                and seg.lower() not in _GENERIC_PATH_WRAPPERS:
            return f"{label} page"
    return "Website page"


def _hub_labels(paths, vocab=None):
    """{bare one-segment path: "<child section> hub"} for a bare folder
    whose child pages mostly sit in one section ("/hs" -> "Records &
    Registration hub"); a folder without one dominant child section gets
    none (its path is shown)."""
    out = {}
    for path in paths:
        segs = [s for s in path.split("/") if s]
        if len(segs) != 1 or not _bare_segment(segs[0]):
            continue
        children = [[s for s in other.split("/") if s] for other in paths
                    if other.startswith(path + "/")]
        seconds = [c[1] for c in children if len(c) > 1]
        if not seconds:
            continue
        top = max(set(seconds), key=seconds.count)
        if seconds.count(top) * 2 >= len(seconds) and not _bare_segment(top):
            out[path] = f"{_segment_title(top, vocab)} hub"
    return out


def page_labels(urls, extra_words=()):
    """{page_key: label}; see `page_labels_with_slugs`."""
    return page_labels_with_slugs(urls, extra_words)[0]


def page_labels_with_slugs(urls, extra_words=()):
    """{page_key: label} for every page in `urls` -- a path-derived label,
    qualified by the subdomain only where two different pages would
    otherwise read the same (two sites' homepages: "Homepage" and
    "Performance Club Homepage"). Never a bare URL folder ("Hs"): see
    `_path_label`/`_hub_labels`."""
    vocab = _site_vocabulary(urls, extra_words)
    keys = {_page_key(u) for u in urls}
    # The label reads the URL as written, so a word in capitals there
    # ("/programs/HVAC-tech") stays in capitals; the key stays lower-case.
    source = {}
    for u in urls:
        source.setdefault(_page_key(u), _page_source_path(u))
    hubs = _hub_labels({k[1] for k in keys}, vocab)
    # A bank's or credit union's locations are branches.
    branch_word = "branch" if any(_BANK_SITE_RE.search(f"{k[0]} {k[1]}") for k in keys) \
        else "location"
    url_of = {}
    for u in urls:
        url_of.setdefault(_page_key(u), u)
    base, slugs, fallback = {}, set(), set()
    for k in keys:
        # A vehicle page (a VIN in its address) is named the Analyst's way --
        # "2020 Lexus GX 460 Premium Pkg", not the URL's "Used Fairfax 2020
        # Lexus GX 460++Premium+Pkg".
        label = _vin_vehicle_label(url_of[k]) \
            or special_page_label(k[1], branch_word) \
            or _path_label(source.get(k) or k[1], vocab, hubs.get(k[1]))
        if label is None:             # the address reads as no words
            label = slug_fallback_label(url_of[k], vocab)
            fallback.add(k)
            # A vehicle page is named by its vehicle; anything else wants
            # its own title read.
            if label != _vin_vehicle_label(url_of[k]):
                slugs.add(k)
        base[k] = label
    # Two pages a fallback would name alike: each wants its title, and
    # until one is read they're numbered so no two rows read the same.
    groups = {}
    for k in sorted(fallback):
        if k in slugs:                # vehicle pages share their model's name, as the Analyst's do
            groups.setdefault(base[k], []).append(k)
    for label, members in groups.items():
        taken = any(v == label for kk, v in base.items() if kk not in fallback)
        if len(members) + taken < 2:
            continue
        for n, k in enumerate(members, 2 if taken else 1):
            slugs.add(k)
            if n > 1:
                base[k] = f"{label} #{n}"     # "(n)" would read as a visitor count

    counts = {}
    for label in base.values():
        counts[label] = counts.get(label, 0) + 1
    out = {}
    for key, label in base.items():
        if counts[label] > 1:
            words = _host_words(key[0], vocab)
            if words:
                label = f"{words} homepage" if label == "Homepage" else f"{label} ({words})"
        out[key] = label
    return out, slugs


def page_rows(attribution, vertical=None):
    """[{"key", "url", "label", "visitors"}] -- one row per real page, most
    visited first, noise URLs dropped. Variants of the same page (a trailing
    slash, index.html, a query string) are one page. On an auto site a page
    is named the Analyst's way -- a vehicle for a vehicle detail page, its
    category ("New Car Search") otherwise -- never a raw path like
    "Searchnew.Aspx"."""
    by_key, url_for = {}, {}
    for url, visitors in (attribution.by_url or {}).items():
        if _is_noise_url(url):
            continue
        key = _page_key(url)
        by_key[key] = by_key.get(key, 0) + int(visitors or 0)
        if key not in url_for or (visitors or 0) > (attribution.by_url.get(url_for[key]) or 0):
            url_for[key] = url
    # The campaign's own creative names are words the site's pages use too
    # (a "Bright Scholarship" spot -> "/go/brightscholarship").
    creative_words = [w for c in (getattr(attribution, "by_creative", None) or [])
                      for w in re.findall(r"[A-Za-z]{3,}", str(c.label))]
    labels, slugs = page_labels_with_slugs(list(url_for.values()), extra_words=creative_words)
    if vertical == "auto":
        for key, url in url_for.items():
            intent = classify_url_intent(url, "auto")
            labels[_page_key(url)] = ((_auto_vehicle_label(url) if intent.endswith("_vdp") else None)
                                      or url_intent_label(intent))
    # A page whose address reads as no words takes its own title once the
    # stage classifier has read it ("slug": the classifier should read it).
    titles = (getattr(attribution, "page_stages", None) or {}).get("titles") or {}
    rows = []
    for k, v in by_key.items():
        slug = _page_key(url_for[k]) in slugs
        title = titles.get(page_stages.page_id(k)) if slug else None
        rows.append({"key": k, "url": url_for[k], "label": title or labels[_page_key(url_for[k])],
                     "visitors": v, **({"slug": True} if slug and not title else {})})
    return sorted(rows, key=lambda r: (-r["visitors"], r["label"]))


_CONFIRMATION_MARKERS = ("thank-you", "thankyou", "thank_you", "confirmation", "confirmed",
                         "order-complete", "order-received", "tour-scheduled",
                         "appointment-confirmed", "booking-confirmed", "submission-received",
                         "registration-complete", "request-received")
_CONFIRMATION_WHOLE_SEGMENTS = ("thanks", "success", "complete", "submitted")
_CONFIRMATION_EXCLUDE = ("logout", "log-out", "signout", "sign-out", "unsubscribe",
                         "preferences-center", "preferences", "password", "reset")


def is_confirmation_url(url):
    """A page a visitor reaches only by completing something -- thank-you,
    confirmation, tour-scheduled, order-complete and the like. A logout
    "success" or an email-preferences "confirm" page is not."""
    segments = [s.lower() for s in urlparse(str(url or "")).path.split("/") if s]
    if any(seg in _CONFIRMATION_EXCLUDE or seg.startswith("preferences") for seg in segments):
        return False
    for seg in segments:
        if any(m in seg for m in _CONFIRMATION_MARKERS):
            return True
        if seg in _CONFIRMATION_WHOLE_SEGMENTS or any(
                seg.endswith("-" + w) for w in _CONFIRMATION_WHOLE_SEGMENTS):
            return True
    return False


def confirmation_pages(attribution, goals=None, notes=None, vertical=None, overrides=None):
    """[{"label", "visitors"}] -- every confirmation page, each with its own
    visitor count, most visited first. Never summed: two thank-you pages are
    two facts. A rep's "Page grouping" choice moves a page in or out."""
    if not overrides:
        return [{"label": r["label"], "visitors": r["visitors"]}
                for r in page_rows(attribution) if is_confirmation_url(r["url"])]
    terms = goal_terms(goals, notes, attribution)
    return [{"label": r["label"], "visitors": r["visitors"]}
            for r in page_rows(attribution, vertical)
            if page_step(r["url"], terms, vertical, overrides) == "confirmation"]


_GOAL_TERM_STOPWORDS = _GOAL_KEYWORD_STOPWORDS | {
    "they", "their", "them", "promoting", "promote", "promotes", "promotion", "new", "goal",
    "awareness", "visits", "traffic", "website", "site", "people", "sales", "leads", "also",
    "want", "wants", "would", "like", "focus", "focused", "launch", "launching",
}


def _stem(word):
    if word.endswith("ies") and len(word) > 5:
        return word[:-3] + "y"
    if word.endswith("s") and not word.endswith("ss") and len(word) > 4:
        return word[:-1]
    return word


# A goal that asks for store visits is matched by the pages that actually
# signal one -- store locator, locations, directions, hours, booking -- never
# by the literal word: Mattress Warehouse's only "in-store" page was a blog
# post (2026-10-27).
_IN_STORE_GOAL_WORDS = ("in-store", "instore", "in-person", "showroom")
_IN_STORE_SIGNAL_TOKENS = ("store-locator", "storelocator", "locations", "location", "stores",
                           "store", "directions", "hours", "find-us", "visit-us", "book",
                           "booking", "schedule", "appointment")
# An article ABOUT shopping in store ("/blogs/buying-in-store-vs-online") is
# reading, not a visit signal.
_IN_STORE_NOT_A_SIGNAL = ("blog", "blogs", "news", "article", "articles", "resources")
IN_STORE_STEP_LABEL = "Store / location pages"
# A goal term found in the host of at least this share of the site's pages is
# the client's own name ("Mattress Warehouse" on mattresswarehouse.com,
# "Plumbing" on cardinalplumbingva.com): every page "matches" it, so it says
# nothing about what a page is for. Real exports: 100% for those, 7% at most
# for any other term (St. James's performanceclub subdomain).
_BRAND_HOST_SHARE = 0.5
SITE_PAGES_LABEL = "Site pages"


def goal_terms(goals, notes, attribution):
    """[{"label", "patterns"}] -- the locations, products and offers the
    goals name THAT THE SITE ITSELF HAS PAGES FOR, in the order the goal
    names them ("Springfield", "Bethesda", "Performance Club", "Membership"
    for St. James). Two adjacent goal words the site writes as one name
    ("performance-club", "performanceclub") become one term. A goal word
    no page mentions ("promoting") never becomes a group.

    A store-visit word ("in-store") becomes a term with "signals" instead:
    it matches pages by their store-locator/location/hours tokens. A term
    that is the client's own name (in most pages' host) carries "brand":
    a page matching only that is a site page, never a goal page."""
    text = " ".join(list(goals or []) + ([notes] if notes else [])).lower()
    words = [w for w in re.findall(r"[a-z][a-z'-]{3,}", text) if w not in _GOAL_TERM_STOPWORDS]
    urls = list((attribution.by_url or {}).keys())
    places = [f"{urlparse(u).netloc} {urlparse(u).path}".lower() for u in urls]

    def uses(patterns):
        return sum(1 for place in places if any(p in place for p in patterns))

    stems = [_stem(w) for w in words]
    # Adjacent goal words the site writes as ONE name, most-used first, so
    # "performance club" (a whole subdomain) wins over "Bethesda performance"
    # (one thank-you page that happens to run the two words together).
    pairs = []
    for i in range(len(stems) - 1):
        patterns = [f"{stems[i]}-{stems[i + 1]}", f"{stems[i]}{stems[i + 1]}",
                    f"{stems[i]}_{stems[i + 1]}"]
        count = uses(patterns)
        if count:
            pairs.append((count, i, patterns))
    used, chosen = set(), {}
    for count, i, patterns in sorted(pairs, key=lambda p: (-p[0], p[1])):
        if count >= 2 and i not in used and i + 1 not in used:
            chosen[i] = {"label": f"{stems[i]} {stems[i + 1]}".title(), "patterns": patterns}
            used.update((i, i + 1))
    terms = []
    for i, stem in enumerate(stems):
        if i in chosen:
            terms.append(chosen[i])
        elif stem in _IN_STORE_GOAL_WORDS:
            if any(_url_has_token(u, _IN_STORE_SIGNAL_TOKENS) for u in urls) and not any(
                    t.get("signals") for t in terms):
                terms.append({"label": stem.title(), "patterns": [],
                              "signals": _IN_STORE_SIGNAL_TOKENS})
        elif i not in used and uses([stem]) and not any(
                stem in t["label"].lower().split() for t in terms):
            terms.append({"label": stem.title(), "patterns": [stem]})
    hosts = [urlparse(u).netloc.lower() for u in urls]
    for term in terms:
        if term["patterns"] and hosts and sum(
                1 for h in hosts if any(p in h for p in term["patterns"])) / len(hosts) \
                >= _BRAND_HOST_SHARE:
            term["brand"] = True
            # Two goal words the domain writes as one ("mattresswarehouse")
            # are the client's NAME: no page is a goal page for carrying it.
            # One word ("plumbing" in cardinalplumbingva.com) is a product
            # the domain happens to carry: its path matches still count.
            term["name"] = " " in term["label"]
    return terms


def _match_goal_term(url, terms, loose=False):
    """(term, site_only): the goal term a page belongs to, or None. A
    store-visit term (its "signals") is checked first, on the path only; then
    the first term (goal order) the PATH names, then the first a non-brand
    term's HOST names. `site_only` is True when the only match is the
    client's own domain (a brand term's host) or name (a two-word brand term,
    anywhere) -- never a goal page.
    `loose` also accepts the first five letters of a term's word -- the
    re-categorization pass when "Other" is still too big."""
    parsed = urlparse(str(url or ""))
    path, host = (parsed.path or "").lower(), (parsed.netloc or "").lower()
    for term in terms:
        if (term.get("signals") and _url_has_token(url, term["signals"])
                and not _url_has_token(url, _IN_STORE_NOT_A_SIGNAL)):
            return term, False
    brand_host = False
    for in_host, where in ((False, path), (True, host)):
        for term in terms:
            if term.get("signals"):
                continue
            pats = list(term["patterns"])
            if loose:
                pats += [w[:5] for w in term["label"].lower().split() if len(w) >= 5]
            if any(p in where for p in pats):
                if term.get("name") or (in_host and term.get("brand")):
                    brand_host = True
                    continue
                return term, False
    return None, brand_host


def _goal_term_for(url, terms, loose=False):
    """The label of the goal term a page belongs to (`_match_goal_term`), or
    None -- including a page that only carries the client's own domain."""
    term, _site = _match_goal_term(url, terms, loose)
    return term["label"] if term else None


_SIGNUP_TOKENS = ("join", "signup", "sign-up", "register", "registration", "free-trial", "trial",
                  "enroll", "get-started", "contact", "contact-us", "quote", "request", "book",
                  "booking", "schedule", "appointment", "consultation", "estimate", "inquiry",
                  "apply")
_PURCHASE_TOKENS = ("purchase", "checkout", "cart", "payment", "order", "buy", "billing")


def _url_has_token(url, tokens):
    for seg in (s.lower() for s in urlparse(str(url or "")).path.split("/") if s):
        parts = re.split(r"[-_]+", seg)
        for token in tokens:
            if seg == token or token in parts or ("-" in token and token in seg):
                return True
    return False


# ---------------------------------------------------------------------------
# Key pages and why they matter (multi-audience bank review, 2026-11)
#
# The URL slide's goal-path bars couldn't answer "which pages matter and why"
# -- the rep pasted a raw dashboard screenshot instead, and the bars said
# "Key pages: 425" while the two offer pages had 3,646 visits. The slide is
# now one table of page GROUPS, each with its page visits and a fixed,
# code-written reason it matters. Groups, in order:
#   campaign offer(s)        the rep's landing pages (or the suggested ones)
#   homepage
#   product research         split personal/business when the paths say so
#   ready to act             locations, contact, a banker/agent, open/apply
#   confirmations            thank-you pages
#   existing-customer service  online banking, payments, notices -- shown
#                            last, never counted as interest
#   other                    careers, privacy, search -- not shown
# ---------------------------------------------------------------------------

# A page outside the homepage drawing at least this share of all page visits
# is suggested as a campaign landing page (the offer pages drew 39% and 14%).
LANDING_PAGE_SUGGEST_SHARE = 0.10

_KP_CONFIRM = {"thank", "thanks", "thankyou", "confirmation", "confirm", "confirmed", "success",
               "submitted", "received"}
_KP_SERVICE = {"login", "logon", "signin", "online-banking", "digital-banking", "mobile-banking",
               "account-services", "payment", "payments", "pay", "billpay", "bill-pay", "routing",
               "fraud", "notice", "notices", "notice-details", "forgot", "statements",
               "estatements", "estatement", "reset-password", "card-services", "lost-stolen"}
_KP_READY = {"location", "locations", "locator", "branch", "branches", "hours", "atm", "contact",
             "contact-us", "banker", "bankers", "find-a-banker", "agent", "agents",
             "find-an-agent", "open-account", "open-an-account", "apply", "application",
             "applications", "request-info", "appointment", "schedule", "get-started"}
_KP_OTHER = {"careers", "career", "jobs", "privacy", "terms", "search", "sitemap",
             "accessibility", "disclosure", "disclosures", "legal", "news", "press",
             "investor", "investors", "community", "welcome", "blog", "leadership", "board"}
_KP_PRODUCT = {"checking", "savings", "cd", "cds", "certificates", "certificate", "deposit",
               "rates", "rate", "loan", "loans", "mortgage", "mortgages", "lending", "credit",
               "card", "cards", "accounts", "account", "money-market", "ira", "kasasa",
               "insurance", "products", "product", "services", "compare", "pricing", "sba",
               "treasury", "merchant", "heloc", "auto", "plans", "coverage"}
_KP_PERSONAL = {"personal", "consumer", "individual"}
_KP_BUSINESS = {"business", "commercial", "small-business", "sba", "corporate", "treasury"}

KEY_PAGE_GROUPS = (
    ("homepage", "Homepage", "Entry point for visitors who looked the business up by name"),
    ("research", "Product research", "Comparing products and rates: active consideration"),
    ("research_personal", "Personal product research",
     "Comparing personal products and rates: active consideration"),
    ("research_business", "Business product research",
     "Comparing business products and services: active consideration"),
    ("ready", "Ready to act",
     "Locations and hours, contact, finding someone to talk to, opening an account or applying"),
    ("confirmation", "Confirmations", "Thank-you pages reached after submitting a form"),
    ("service", "Existing customer service",
     "Online banking, payments and notices: current customers, not new interest"),
)
KEY_PAGES_FOOTNOTE = ("Page visits: a visitor who viewed several pages in a group counts once per "
                      "page. Careers, privacy and other site pages are not shown.")


def _path_words(url):
    """Every path segment, lower-cased with its file extension dropped, plus
    the words inside it ("locations-hours.html" -> "locations-hours",
    "locations", "hours")."""
    words = set()
    for seg in urlparse(str(url or "")).path.lower().split("/"):
        seg = re.sub(r"\.(html?|aspx?|php)$", "", seg)
        if not seg:
            continue
        words.add(seg)
        words.update(w for w in re.split(r"[-_.]+", seg) if w)
    return words


def landing_page_matches(url, pattern):
    """Whether a page is the landing page `pattern` names: a full URL or a
    path is the same page (host and TLD ignored, as _page_key does); a
    pattern with "*" is a wildcard over the path; a bare word is a substring
    of the path."""
    pattern = str(pattern or "").strip()
    if not pattern:
        return False
    _host, path = _page_key(url)
    if "*" in pattern:
        p_path = urlparse(pattern).path if "//" in pattern else pattern
        p_path = re.sub(r"\.html?(?=\*|$)", "", p_path.lower()).rstrip("/")
        if not p_path.startswith(("/", "*")):
            p_path = "/" + p_path
        return fnmatch.fnmatch(path, p_path)
    if "/" in pattern or "." in pattern:
        target = pattern if "//" in pattern else "https://x" + (
            pattern if pattern.startswith("/") else "/" + pattern)
        return _page_key(target)[1] == path
    return pattern.lower() in path


def suggest_landing_pages(attribution):
    """[url] -- pages other than the homepage drawing at least
    LANDING_PAGE_SUGGEST_SHARE of all page visits, most visited first: the
    shape of a campaign landing page. A suggestion only; the rep's own
    "Campaign landing page(s)" wins."""
    rows = page_rows(attribution)
    total = sum(r["visitors"] for r in rows)
    if not total:
        return []
    return [r["url"] for r in rows
            if _page_key(r["url"])[1] and r["visitors"] / total >= LANDING_PAGE_SUGGEST_SHARE]


def landing_pages_for(attribution):
    """The landing pages a report uses: the rep's (attribution.landing_pages,
    [{"pattern", "audience"}]) when set, else the suggestions. Each entry
    {"pattern", "audience"}; audience None when the rep didn't name one."""
    chosen = getattr(attribution, "landing_pages", None)
    if chosen is not None:
        return [lp for lp in chosen if str(lp.get("pattern") or "").strip()]
    return [{"pattern": url, "audience": None} for url in suggest_landing_pages(attribution)]


def key_page_group(url):
    """A non-landing page's group key (KEY_PAGE_GROUPS), or "other"."""
    words = _path_words(url)
    _host, path = _page_key(url)
    if words & _KP_CONFIRM or "thank-you" in path or "thankyou" in path:
        return "confirmation"
    if words & _KP_SERVICE:
        return "service"
    if words & _KP_READY:
        return "ready"
    if words & _KP_OTHER:
        return "other"
    if not path:
        return "homepage"
    if words & (_KP_PRODUCT | _KP_PERSONAL | _KP_BUSINESS):
        if words & _KP_BUSINESS:
            return "research_business"
        if words & _KP_PERSONAL:
            return "research_personal"
        return "research"
    return "other"


# ---------------------------------------------------------------------------
# Page-group SETS (community college review, 2026-11-23). The key-pages table
# put a college's pages under "Personal product research" and "Existing
# customer service" -- the banking set was the only set. A report now picks
# its set from the client's vertical; with no vertical, from the site's own
# vocabulary (unmistakable banking or education words on enough of the
# page visits); and otherwise groups by the site's own top-level sections. A
# set never borrows another vertical's wording.
# ---------------------------------------------------------------------------

EDU_PAGE_GROUPS = (
    ("homepage", "Homepage", "Entry point for visitors who looked the college up by name"),
    ("programs", "Programs & courses",
     "Exploring what to study: program pages, the program finder and course listings"),
    ("admissions", "Admissions & registration",
     "Enrollment steps, registration and new-student orientation: getting ready to enroll"),
    ("paying", "Paying for college", "Tuition, payment options, financial aid and scholarships"),
    ("visit", "Visit & contact",
     "Open house, events, locations and contact pages: ready to talk to someone"),
    ("confirmation", "Confirmations", "Thank-you pages reached after submitting a form"),
    ("current", "Current students & services",
     "Advising, testing, calendars and transcripts: mostly current students, not new interest"),
)
EDU_KEY_PAGES_FOOTNOTE = ("Page visits: a visitor who viewed several pages in a group counts once "
                          "per page. Site search, news and other site pages are not shown.")
SECTIONS_KEY_PAGES_FOOTNOTE = ("Page visits: a visitor who viewed several pages in a section counts "
                               "once per page. Site search, privacy and other site pages are not "
                               "shown.")
SECTIONS_MAX_ROWS = 6

# "Success" names student-success programs and galas on a college site, not
# a form's thank-you page.
_EDU_CONFIRM = {"thank", "thanks", "thankyou", "confirmation", "confirmed", "submitted"}
_EDU_CURRENT = {"advising", "advisor", "navigate", "testing", "placement", "calendar",
                "academic-calendar", "transcript", "transcripts", "canvas", "self-service",
                "support-services", "tutoring", "elearning", "owlalert", "login", "myaccount",
                "library", "libraries", "bookstore", "clubs", "clubs-and-organizations", "faq",
                "faqs", "hours-and-schedule", "student-resources", "student-life", "blackboard",
                "student-portal", "portal", "email", "parking", "graduation", "commencement",
                "grades", "schedule-of-classes"}
_EDU_PAYING = {"paying-for-college", "tuition", "tuition-and-costs", "costs", "cost",
               "financial-aid", "aid", "scholarship", "scholarships", "grant", "grants", "payment",
               "payments", "payment-options", "refund", "fafsa", "waiver", "waivers", "billing"}
_EDU_VISIT = {"openhouse", "open-house", "events", "event", "visit", "tour", "tours", "locations",
              "location", "maps", "directions", "contact", "contact-us", "info-session",
              "info-sessions", "request-info", "visit-us", "campus-tour"}
_EDU_ADMISSIONS = {"admissions", "admission", "apply", "application", "applications", "enroll",
                   "enrollment", "enrollmentsteps", "enrollment-steps", "registration", "register",
                   "registrate", "orientation", "new-student-orientation", "new-students",
                   "getting-started", "get-started", "dual-enrollment", "registrar"}
_EDU_PROGRAMS = {"programs", "program", "programs-courses", "courses", "course", "program-finder",
                 "continuing-education", "degree", "degrees", "certificate", "certificates",
                 "certification", "licensure", "majors", "major", "academics", "pathways",
                 "apprenticeships", "apprenticeship", "workforce", "catalog", "class-schedules",
                 "nursing", "health-care", "healthcare", "allied-health", "skilledtrades", "trades",
                 "ged", "esl", "cna", "phlebotomy", "dental", "welding", "hvac", "culinary",
                 "cdl", "automotive", "cybersecurity", "paralegal", "radiography"}
# Long words a CMS runs together ("promisescholarship", "enrollmentsteps").
_EDU_RUN_TOGETHER = (("scholarship", "paying"), ("tuition", "paying"), ("openhouse", "visit"),
                     ("enrollment", "admissions"), ("registration", "admissions"),
                     ("admission", "admissions"), ("orientation", "admissions"),
                     ("education", "programs"), ("trades", "programs"))

# Words only a bank's or a college's site uses -- what picks a set when the
# report has no vertical.
_SET_EVIDENCE = {
    "banking": {"checking", "savings", "mortgage", "mortgages", "heloc", "online-banking",
                "digital-banking", "mobile-banking", "routing", "kasasa", "money-market",
                "cds", "banking", "bank", "branch", "branches", "banker", "bankers", "lending",
                "deposit", "deposits", "ira", "loans", "loan"},
    "education": {"admissions", "admission", "tuition", "financial-aid", "scholarship",
                  "scholarships", "registration", "registrar", "programs-courses",
                  "program-finder", "enrollment", "enroll", "academics", "academic", "campus",
                  "students", "student", "orientation", "transcript", "transcripts", "degree",
                  "degrees", "continuing-education", "paying-for-college", "faculty", "majors"},
}
_SET_EVIDENCE_MIN_SHARE = 0.15
_VERTICAL_PAGE_SETS = {"banking": "banking", "education": "education"}
_VERTICAL_NOUN = {"education": "the college", "banking": "the bank", "healthcare": "the practice",
                  "auto": "the dealership", "legal": "the firm", "dining_qsr": "the restaurant",
                  "travel": "the destination"}


def with_vertical(attribution, vertical):
    """A copy of `attribution` carrying the report's vertical, which picks
    the key-pages page-group set (`page_group_set`)."""
    if attribution is None:
        return None
    out = copy.copy(attribution)
    out.report_vertical = vertical
    return out


def page_group_set(attribution, vertical=None):
    """"banking" | "education" | "sections" -- the page-group set a report
    uses. The vertical's own set when it has one; with no vertical, the set
    whose unmistakable words cover the most page visits (at least
    _SET_EVIDENCE_MIN_SHARE of non-homepage visits); otherwise the site's
    own sections."""
    vertical = vertical or getattr(attribution, "report_vertical", None)
    if vertical and vertical != "none":
        return _VERTICAL_PAGE_SETS.get(vertical, "sections")
    # Campaign landing pages are the offer, not the site's own vocabulary.
    landing = [lp["pattern"] for lp in landing_pages_for(attribution)]
    rows = [r for r in page_rows(attribution) if _page_key(r["url"])[1]
            and not any(landing_page_matches(r["url"], pattern) for pattern in landing)]
    total = sum(r["visitors"] for r in rows)
    if not total:
        return "sections"
    scores = {name: sum(r["visitors"] for r in rows if _path_words(r["url"]) & words)
              for name, words in _SET_EVIDENCE.items()}
    best = max(scores, key=scores.get)
    return best if scores[best] / total >= _SET_EVIDENCE_MIN_SHARE else "sections"


def _path_phrases(url):
    """`_path_words` plus every adjacent word pair, hyphen-joined, so a set
    entry like "support-services" or "financial-aid" matches inside a longer
    segment ("student-life-support-services")."""
    words = set(_path_words(url))
    for seg in urlparse(str(url or "")).path.lower().split("/"):
        tokens = [t for t in re.split(r"[-_.]+", re.sub(r"\.(html?|aspx?|php)$", "", seg)) if t]
        words.update(f"{a}-{b}" for a, b in zip(tokens, tokens[1:]))
    return words


def education_page_group(url):
    """A college page's group key (EDU_PAGE_GROUPS), or "other"."""
    words = _path_phrases(url)
    _host, path = _page_key(url)
    if not path:
        return "homepage"
    if words & _EDU_CONFIRM or "thank-you" in path or "thankyou" in path:
        return "confirmation"
    if words & _EDU_CURRENT:
        return "current"
    if words & _EDU_PAYING:
        return "paying"
    if words & _EDU_VISIT:
        return "visit"
    if words & _EDU_ADMISSIONS:
        return "admissions"
    if words & _EDU_PROGRAMS:
        return "programs"
    for word in words:
        for needle, key in _EDU_RUN_TOGETHER:
            if len(word) > len(needle) and needle in word:
                return key
    return "other"


def _site_section(url):
    """A page's top-level section path ("/programs-courses"), or "" for the
    homepage."""
    _host, path = _page_key(url)
    segs = [s for s in path.split("/") if s]
    if segs and segs[0] in _GENERIC_PATH_WRAPPERS and len(segs) > 1:
        segs = segs[1:]
    return "/" + segs[0] if segs else ""


def _group_bare_by_children(rows, groups_of):
    """A bare one-segment folder page ("/hs") the classifier can't place
    takes the group its own child pages mostly fall in, by visitors."""
    for r in rows:
        if groups_of[r["key"]] != "other":
            continue
        path = r["key"][1]
        segs = [s for s in path.split("/") if s]
        if len(segs) != 1 or not _bare_segment(segs[0]):
            continue
        votes = {}
        for c in rows:
            if c["key"][1].startswith(path + "/") and groups_of[c["key"]] != "other":
                votes[groups_of[c["key"]]] = votes.get(groups_of[c["key"]], 0) + c["visitors"]
        if votes:
            groups_of[r["key"]] = max(votes, key=votes.get)


def key_pages_facts(attribution, audience_labels=None, vertical=None):
    """{"rows": [{"key", "group", "page_visits", "why", "pages", "audience"}],
    "set", "total_page_visits", "interest_page_visits", "offer_page_visits",
    "offer_share", "landing_pages", "footnote", "excluded_keys"} -- the
    key-pages table, computed, in the page-group set the report uses
    (`page_group_set`). Offer rows come first (one per landing page, its
    matched pages summed), then the set's groups in order; the set's
    current-customer group is last and left out of interest_page_visits,
    and "other" isn't a row at all. Banking: personal and business research
    stay split only when both have pages; otherwise they read as one
    "Product research" row."""
    group_set = page_group_set(attribution, vertical)
    landing = landing_pages_for(attribution)
    rows = page_rows(attribution)
    total = sum(r["visitors"] for r in rows)
    offers = [{"pattern": lp["pattern"], "audience": lp.get("audience"), "pages": []}
              for lp in landing]
    if group_set == "banking":
        spec, excluded, footnote = list(KEY_PAGE_GROUPS), {"service"}, KEY_PAGES_FOOTNOTE
        groups_of = {r["key"]: key_page_group(r["url"]) for r in rows}
    elif group_set == "education":
        spec, excluded, footnote = list(EDU_PAGE_GROUPS), {"current"}, EDU_KEY_PAGES_FOOTNOTE
        groups_of = {r["key"]: education_page_group(r["url"]) for r in rows}
        _group_bare_by_children(rows, groups_of)
    else:
        excluded, footnote = set(), SECTIONS_KEY_PAGES_FOOTNOTE
        groups_of, visits = {}, {}
        for r in rows:
            section = _site_section(r["url"])
            if not section:
                groups_of[r["key"]] = "homepage"
            elif _path_words(r["url"]) & _KP_OTHER:
                groups_of[r["key"]] = "other"
            else:
                groups_of[r["key"]] = section
                visits[section] = visits.get(section, 0) + r["visitors"]
        top = sorted(visits, key=lambda g: -visits[g])[:SECTIONS_MAX_ROWS]
        labels = page_labels([r["url"] for r in rows])
        noun = _VERTICAL_NOUN.get(vertical or getattr(attribution, "report_vertical", None),
                                  "the business")
        spec = [("homepage", "Homepage", f"Entry point for visitors who looked {noun} up by name")]
        for g in top:
            hub = next((r for r in rows if r["key"][1] == g), None)
            label = ((labels.get(hub["key"]) if hub else None) or _segment_title(g.strip("/")))
            label = re.sub(r" hub$", "", label.split(" / ")[0])
            spec.append((g, label, f"Pages in the site's {label} section"))
        groups_of = {k: (g if g == "homepage" or g in top else "other")
                     for k, g in groups_of.items()}
    groups = {key: [] for key, _label, _why in spec}
    other = []
    for r in rows:
        page = {"label": r["label"], "visitors": r["visitors"], "url": r["url"]}
        offer = next((o for o in offers if landing_page_matches(r["url"], o["pattern"])), None)
        if offer is not None:
            offer["pages"].append(page)
            continue
        key = groups_of[r["key"]]
        (groups[key] if key in groups else other).append(page)
    if group_set == "banking":
        if groups["research_personal"] and groups["research_business"]:
            # A site with its own personal and business sections: its unlabelled
            # product pages (rates, CD specials) are the consumer side.
            groups["research_personal"] += groups["research"]
            groups["research"] = []
        else:
            groups["research"] += groups["research_personal"] + groups["research_business"]
            groups["research_personal"], groups["research_business"] = [], []
    out = []
    for o in offers:
        if not o["pages"]:
            continue
        lead = max(o["pages"], key=lambda p: p["visitors"])
        audience = o["audience"]
        out.append({"key": "offer", "group": f"Offer: {lead['label']}",
                    "page_visits": sum(p["visitors"] for p in o["pages"]),
                    "why": (f"The {_audience_noun(audience_name(attribution, audience))}'s offer: "
                            f"direct response to the ad message"
                            if audience else "The campaign's offer: direct response to the ad message"),
                    "pages": o["pages"], "audience": audience, "pattern": o["pattern"]})
    for key, label, why in spec:
        if groups[key]:
            out.append({"key": key, "group": label, "why": why, "pages": groups[key],
                        "page_visits": sum(p["visitors"] for p in groups[key]), "audience": None})
    offer_visits = sum(r["page_visits"] for r in out if r["key"] == "offer")
    return {"rows": out, "set": group_set, "total_page_visits": total,
            "interest_page_visits": sum(r["page_visits"] for r in out if r["key"] not in excluded),
            "offer_page_visits": offer_visits,
            "offer_share": offer_visits / total if total else 0.0,
            "other_page_visits": sum(p["visitors"] for p in other),
            "landing_pages": [o["pattern"] for o in offers if o["pages"]],
            "footnote": footnote, "excluded_keys": sorted(excluded)}


_EDU_PROSE = {"programs": "program", "admissions": "registration", "paying": "paying-for-college",
              "visit": "visit and contact"}
# Program "pages" that are really indexes, never a program a visitor chose.
_PROGRAM_INDEX_SEGMENTS = {"programs", "programs-courses", "program-finder", "continuing-education",
                           "courses", "academics", "degrees", "certificates", "pathways", "catalog"}
_CAMPAIGN_WORD_STOP = {"seconds", "second", "broadcast", "english", "spanish", "generic", "spring",
                       "summer", "winter", "autumn", "version", "final", "origins", "general",
                       "brand", "branding", "awareness", "registration"}


def _page_leaf(label):
    return str(label or "").split(" / ")[-1]


def campaign_pages(facts, creative_names):
    """[{"label", "visitors", "creative"}] -- pages whose path carries every
    distinctive word (5+ letters, at least two) of a creative's name: the
    page a spot sends people to (a "Bright Scholarship" spot -> the
    scholarship page). Most visited first."""
    out, seen = [], set()
    pages = [p for r in facts["rows"] if r["key"] != "offer" for p in r["pages"]]
    for creative in creative_names or []:
        core = re.sub(r"^the\s+", "", str(creative or ""), flags=re.IGNORECASE)
        words = {w.lower() for w in re.findall(r"[A-Za-z]{5,}", core)} - _CAMPAIGN_WORD_STOP
        if len(words) < 2:
            continue
        matches = [page for page in pages if page["url"] not in seen and all(
            w in _page_key(page["url"])[1].replace("-", "").replace("_", "") for w in words)]
        if matches:
            page = max(matches, key=lambda pg: pg["visitors"])
            seen.add(page["url"])
            out.append({"label": page["label"], "visitors": page["visitors"], "creative": core})
    return sorted(out, key=lambda p: -p["visitors"])


def top_program_pages(facts, limit=5):
    """The most-visited single program pages (never the program finder or
    another index), for the key-pages narrative."""
    row = next((r for r in facts["rows"] if r["key"] == "programs"), None)
    if not row:
        return []
    pages = []
    for p in row["pages"]:
        segs = [s for s in _page_key(p["url"])[1].split("/") if s]
        if len(segs) < 2 or segs[-1] in _PROGRAM_INDEX_SEGMENTS or p["label"].startswith("/"):
            continue
        pages.append(p)
    return sorted(pages, key=lambda p: -p["visitors"])[:limit]


def action_pages(facts, limit=2):
    """The most-visited single pages in the admissions and visit groups --
    the pages that show interest in enrolling. Never a hub."""
    pages = [p for r in facts["rows"] if r["key"] in ("admissions", "visit") for p in r["pages"]
             if not p["label"].endswith(" hub")]
    return sorted(pages, key=lambda p: -p["visitors"])[:limit]


def key_pages_headline(facts):
    """The slide's subtitle, from facts only."""
    offers = [r for r in facts["rows"] if r["key"] == "offer"]
    if facts.get("set") == "education":
        prose = list(dict.fromkeys(_EDU_PROSE[r["key"]] for r in facts["rows"]
                                   if r["key"] in _EDU_PROSE))[:3]
        return ("Visitors moved beyond the homepage to " + _join_words(prose) + " pages."
                if prose else "")
    if facts.get("set") == "sections":
        sections = [r["group"] for r in facts["rows"] if r["key"] not in ("offer", "homepage")][:3]
        if not sections:
            return ""
        return ("Visitors moved beyond the homepage to the " + _join_words(sections)
                + (" section." if len(sections) == 1 else " sections."))
    moved = [r["group"].lower() for r in facts["rows"]
             if r["key"] in ("research", "research_personal", "research_business", "ready")]
    if offers:
        noun = "offer page" if len(offers) == 1 else f"{_number_word(len(offers))} offer pages"
        text = f"The {noun} drew {_pct(facts['offer_share'], 0)} of all page visits"
        if moved:
            text += ", and visitors moved on to " + _join_words(list(dict.fromkeys(
                _KP_PROSE.get(m, m) for m in moved)))
        return text + "."
    if moved:
        return "Visitors moved beyond the homepage to " + _join_words(list(dict.fromkeys(
            _KP_PROSE.get(m, m) for m in moved))) + "."
    return ""


def key_pages_narrative(facts, creative_names=None):
    """The panel under the table, from facts only. A college names its
    specific pages: the top program pages, then the pages that show
    interest in enrolling and the page a spot points to. A bank
    reads its largest offer, research and ready-to-act visits, then
    confirmations. A site grouped by sections names its top sections."""
    if facts.get("set") == "education":
        bits = []
        programs = top_program_pages(facts)
        if programs:
            bits.append("Program pages drew the most activity, led by " + _join_words(
                [f"{_page_leaf(p['label'])} ({_int(p['visitors'])})" for p in programs]) + ".")
        moving = action_pages(facts)
        named = [f"{_page_leaf(p['label'])} ({_int(p['visitors'])})" for p in moving]
        shown = {p["label"] for p in moving}
        named += [f"the {_page_leaf(p['label'])} page ({_int(p['visitors'])})"
                  for p in campaign_pages(facts, creative_names) if p["label"] not in shown][:2]
        if named:
            bits.append(_sentence_case(_join_words(named)) + " show interest in enrolling.")
        return " ".join(bits)
    if facts.get("set") == "sections":
        sections = [r for r in facts["rows"] if r["key"] not in ("offer", "homepage")][:3]
        if not sections:
            return ""
        return ("Beyond the homepage, visits went to " + _join_words(
            [f"the {r['group']} section ({_int(r['page_visits'])} page visits)" for r in sections])
            + ".")
    rows = {r["key"]: r for r in facts["rows"] if r["key"] != "offer"}
    offers = sorted((r for r in facts["rows"] if r["key"] == "offer"),
                    key=lambda r: -r["page_visits"])
    bits = []
    if offers:
        lead = offers[0]
        bits.append(f"{lead['group'][len('Offer: '):]} drew {_int(lead['page_visits'])} page visits"
                    + (f", the most of any page." if len(offers) == 1 or
                       lead["page_visits"] > offers[1]["page_visits"] else "."))
    research = sum(rows[k]["page_visits"] for k in ("research", "research_personal",
                                                     "research_business") if k in rows)
    beyond = []
    if research:
        beyond.append(f"{_int(research)} visits went to product research pages")
    if "ready" in rows:
        beyond.append(f"{_int(rows['ready']['page_visits'])} to locations, contact and "
                      f"ready-to-act pages")
    if beyond:
        bits.append(("Beyond the offers, " if offers else "") + _join_words(beyond) + ".")
    if "confirmation" in rows:
        n = rows["confirmation"]["page_visits"]
        bits.append(f"{_int(n)} confirmation-page {'visit' if n == 1 else 'visits'} show "
                    f"interest turning into action.")
    return " ".join(bits)


_KP_PROSE = {"product research": "product research", "personal product research": "product research",
             "business product research": "product research",
             "ready to act": "locations and contact pages"}


def _number_word(n):
    return {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}.get(n, str(n))

# ---------------------------------------------------------------------------
# The combined goal path (St. James URL redesign, 2026-10-09): ONE column of
# steps grouped by what a page is FOR, whatever location it belongs to, each
# step the sum of its pages' attributed visitors -- labelled "page visits",
# never "visitors", because a visitor who viewed two pages in a step counts
# twice. A single page's own count is the only figure called "visitors".
# ---------------------------------------------------------------------------

PAGE_VISITS_FOOTNOTE = "Page visits: a visitor who viewed several pages in a step counts once per page."
_PRICING_TOKENS = ("pricing", "price", "prices", "rates")
# Sign-up families, named from the pages that actually matched.
_SIGNUP_FAMILIES = (("Free trial", ("free-trial", "trial")), ("Join", ("join", "join-now")),
                    ("Sign-up", ("signup", "sign-up", "register", "registration", "enroll",
                                 "get-started")),
                    ("Contact / booking", ("contact", "contact-us", "quote", "request", "book",
                                           "booking", "schedule", "appointment", "consultation",
                                           "estimate", "inquiry")),
                    ("Application", ("apply",)))
COMBINED_STEP_KEYS = ("explore", "signup", "purchase", "confirmation")


# Pages that never count toward the goal path, whatever goal term their URL
# carries (St. James follow-ups, 2026-10-09): contact and party-request forms
# (a general inquiry isn't a step toward the product), kids' programs (camps,
# academy, Laugh Learn Play -- a different product with a different buyer),
# and site utility pages. Ambiguous means excluded: the rep can move any page
# back in under "Page grouping".
_PATH_EXCLUDE_TOKENS = ("contact", "contact-us", "birthday", "party", "parties",
                        "laugh-learn-play", "camp", "camps", "summer-camp", "academy", "kids",
                        "youth", "children", "childcare", "child-care", "policies", "policy",
                        "privacy", "terms", "help", "faq", "account", "login", "careers", "jobs",
                        "blog", "news")
# A membership page (and any page under one) is what the product costs --
# Pricing & purchase, not a location page.
_MEMBERSHIP_TOKENS = ("membership", "memberships")
PATH_STEP_EXCLUDED = "excluded"


def _combined_step(url, terms, vertical=None):
    """Which combined step a page belongs to, or None (excluded).
    Confirmation beats the exclusions beat purchase/pricing/memberships beat
    sign-up beat the goal's own pages; a page that matches none of them is
    excluded rather than guessed into a step."""
    if is_confirmation_url(url) or classify_url_intent(url, vertical) == "auto_conversions":
        return "confirmation"
    if _url_has_token(url, _PATH_EXCLUDE_TOKENS):
        return None
    if (_url_has_token(url, _PURCHASE_TOKENS) or _url_has_token(url, _PRICING_TOKENS)
            or _url_has_token(url, _MEMBERSHIP_TOKENS)):
        return "purchase"
    if (classify_url_intent(url, vertical) in ("auto_finance", "auto_trade_in")
            or _url_has_token(url, _SIGNUP_TOKENS)):
        return "signup"
    if terms:
        return "explore" if _goal_term_for(url, terms) else None
    intent = classify_url_intent(url, vertical)
    return "explore" if intent not in ("homepage", "other") else None


def page_step(url, terms, vertical=None, overrides=None):
    """The step a page lands in -- the rep's own choice under "Page grouping"
    when there is one (it always wins), else the rules. None = excluded."""
    choice = (overrides or {}).get(str(url or ""))
    if choice:
        return None if choice == PATH_STEP_EXCLUDED else (
            choice if choice in COMBINED_STEP_KEYS else _combined_step(url, terms, vertical))
    return _combined_step(url, terms, vertical)


def _explore_label(goals, notes, attribution, delivery=None, matched=None):
    """"Club / location pages" for St. James: the goal's own product noun
    (the last word of a multi-word goal term) beside "location" when the
    goal also names places. The client's own name is never a label, and a
    store-visit term names the step only for pages that signal a visit:
    "Store / location pages", or "Mattress Sale / store pages" when
    another term's pages (`matched`, the labels that drew a page) share it."""
    all_terms = goal_terms(goals, notes, attribution)
    terms = [t["label"] for t in all_terms if not t.get("brand")]
    locations = set(goal_locations(goals, notes, attribution, delivery))
    products = [t for t in terms if t not in locations]
    signal = next((t["label"] for t in all_terms if t.get("signals")), None)
    if signal in products and (matched is None or signal in matched):
        others = [t for t in products if t != signal and (matched is None or t in matched)]
        return f"{others[0].title()} / store pages" if others else IN_STORE_STEP_LABEL
    products = [t for t in products if t != signal]
    noun = products[0].split()[-1].title() if products and " " in products[0] else None
    if noun and locations:
        return f"{noun} / location pages"
    if locations:
        return "Location pages"
    if products:
        return f"{products[0].title()} pages"
    return "Key pages"


def goal_path_combined(attribution, goals=None, notes=None, vertical=None, delivery=None,
                       overrides=None):
    """[{"key", "step", "page_visits", "pages": [{"label", "visitors", "url"}]}]
    -- the goal path as one column of steps grouped by page purpose
    (location/product pages -> sign-up -> pricing & purchase -> confirmation),
    each step's `page_visits` the sum of its pages' own visitor counts.
    Steps with no page are left out."""
    terms = goal_terms(goals, notes, attribution)
    steps = {key: [] for key in COMBINED_STEP_KEYS}
    # The rep's campaign landing pages are the path's first step (multi-
    # audience bank review, 2026-11: the path said "Key pages: 425" while the
    # two offer pages had 3,646 visits). Only pages the rep confirmed --
    # suggestions never reshape a path on their own.
    landing = [lp["pattern"] for lp in (getattr(attribution, "landing_pages", None) or [])
               if str(lp.get("pattern") or "").strip()]
    offer_pages = []
    for row in page_rows(attribution, vertical):
        if landing and any(landing_page_matches(row["url"], pat) for pat in landing):
            offer_pages.append({"label": row["label"], "visitors": row["visitors"],
                                "url": row["url"]})
            continue
        key = page_step(row["url"], terms, vertical, overrides)
        if key:
            steps[key].append({"label": row["label"], "visitors": row["visitors"],
                               "url": row["url"]})
    families = {}
    for page in steps["signup"]:
        for name, tokens in _SIGNUP_FAMILIES:
            if _url_has_token(page["url"], tokens):
                families[name] = families.get(name, 0) + page["visitors"]
                break
    signup_label = " / ".join(n for n, _v in sorted(families.items(), key=lambda kv: -kv[1])[:2]) \
        or "Sign-up"
    has_pricing = any(_url_has_token(p["url"], _PRICING_TOKENS + _MEMBERSHIP_TOKENS)
                      for p in steps["purchase"])
    matched = {_goal_term_for(p["url"], terms) for p in steps["explore"]} - {None}
    labels = {"explore": _explore_label(goals, notes, attribution, delivery, matched),
              "signup": signup_label,
              "purchase": "Pricing & purchase" if has_pricing else "Purchase / checkout",
              "confirmation": "Confirmation pages"}
    path = [{"key": key, "step": labels[key],
             "page_visits": sum(p["visitors"] for p in steps[key]), "pages": steps[key]}
            for key in COMBINED_STEP_KEYS if steps[key]]
    if offer_pages:
        path.insert(0, {"key": "offer", "step": ("Campaign landing page" if len(offer_pages) == 1
                                                 else "Campaign landing pages"),
                        "page_visits": sum(p["visitors"] for p in offer_pages),
                        "pages": offer_pages})
    return path


def with_landing_pages(attribution, landing_pages):
    """A copy of `attribution` carrying the rep's landing pages
    ([{"pattern", "audience"}], or None to fall back to the suggestions)."""
    if attribution is None:
        return None
    out = copy.copy(attribution)
    out.landing_pages = landing_pages
    return out


def goal_path_location_split(path, locations):
    """{step key: {location: page visits}} -- the "Compare locations" view
    (off by default): each step's pages split by the location their URL
    names; pages naming none are left out of every location column."""
    out = {}
    for step in path:
        out[step["key"]] = {loc: sum(p["visitors"] for p in step["pages"]
                                     if loc.lower() in urlparse(p["url"]).path.lower())
                            for loc in locations}
    return out


# What a confirmation page confirms, read off its own URL -- the specific
# detail a URL bullet leads with ("34 of the 114 confirmation-page visits
# were tour bookings").
_CONFIRMATION_KINDS = (("tour", "tour bookings"), ("appointment", "appointment bookings"),
                       ("booking", "bookings"), ("reservation", "reservations"),
                       ("order", "completed orders"), ("purchase", "completed purchases"),
                       ("checkout", "completed purchases"), ("trial", "free-trial sign-ups"),
                       ("registration", "registrations"), ("application", "applications"),
                       ("quote", "quote requests"))
_PATH_NOUNS = ("membership", "enrollment", "registration", "subscription", "application",
               "reservation", "booking", "appointment", "purchase", "sale", "lead")


def path_noun(goals=None, notes=None, conversion_definition=None):
    """"membership" for "the goal is new membership" -- the word the URL
    slide calls the path by ("the membership path"); "goal" otherwise."""
    text = " ".join([str(conversion_definition or "")] + [str(g) for g in (
        goals if isinstance(goals, (list, tuple)) else [goals or ""])] + [str(notes or "")]).lower()
    for noun in _PATH_NOUNS:
        if re.search(rf"\b{noun}s?\b", text):
            return noun
    return "goal"


def confirmation_kind(url):
    path = urlparse(str(url or "")).path.lower()
    return next((kind for token, kind in _CONFIRMATION_KINDS if token in path), None)


def goal_path_bullets(path):
    """2-3 short fallback bullets about THIS campaign's own pages -- what
    the confirmation step was made of, the sign-up and pricing pages that
    drew the most visitors. Never a generic funnel line, never a flow verb
    between steps, at most two figures from the table."""
    if not path:
        return []
    bullets = []
    steps = {st["key"]: st for st in path}
    confirm = steps.get("confirmation")
    if confirm:
        kinds = {}
        for page in confirm["pages"]:
            kind = confirmation_kind(page["url"])
            if kind:
                kinds.setdefault(kind, []).append(page)
        if kinds:
            kind, pages = max(kinds.items(), key=lambda kv: sum(p["visitors"] for p in kv[1]))
            n = sum(p["visitors"] for p in pages)
            where = (f"the {pages[0]['label']} page" if len(pages) == 1 else
                     f"{len(pages)} pages")
            bullets.append(f"{_int(n)} of the {_int(confirm['page_visits'])} confirmation-page "
                           f"visits were {kind} ({where}).")
        else:
            top = confirm["pages"][0]
            bullets.append(f"{top['label']} was the most-visited confirmation page, with "
                           f"{_int(top['visitors'])} visitors.")
    signup = steps.get("signup")
    if signup:
        top = signup["pages"][0]
        bullets.append(f"{top['label']} was the most-visited {signup['step'].lower()} page, with "
                       f"{_int(top['visitors'])} visitors.")
    purchase = steps.get("purchase")
    if purchase and len(bullets) < 3:
        top = purchase["pages"][0]
        bullets.append(f"{_int(top['visitors'])} visitors viewed {top['label']}.")
    if not bullets:
        top = path[0]["pages"][0]
        bullets.append(f"{top['label']} drew {_int(top['visitors'])} visitors.")
    return bullets[:3]


def goal_path_headline(path, noun="goal"):
    """The URL slide's subtitle: the headline finding in one sentence, in
    the "reached" form -- summed page visits never "lead to" or "drive"
    another step (St. James follow-ups)."""
    if not path:
        return "Where attributed visitors went on the site."
    first, last = path[0], path[-1]
    if last["key"] == "confirmation":
        reach = ("every step of" if len(path) == len(COMBINED_STEP_KEYS)
                 else f"{len(path)} steps of" if len(path) > 1 else "")
        where = f"{reach} the {noun} path" if reach else f"the {noun} path's confirmation step"
        return (f"Attributed visitors reached {where}, including "
                f"{_int(last['page_visits'])} confirmation-page visits.")
    return (f"Attributed visitors reached {len(path)} step{'s' if len(path) != 1 else ''} of the "
            f"{noun} path, with {_int(first['page_visits'])} page visits to "
            f"{first['step'].lower()}.")


_LOCATION_PATH_MAX = 3   # columns the slide's table can carry beside the step


@functools.lru_cache(maxsize=1)
def _place_names():
    return frozenset(_clean_place_name(p["name"]).lower() for p in _places_for_zip_lookup()
                     if p.get("name"))


def goal_locations(goals, notes, attribution, delivery=None):
    """The goal terms that are LOCATIONS -- named in a bought geo
    ("Springfield ZIPs") or a real place name -- in goal order. St. James:
    Springfield, Bethesda (not Performance Club, not Membership)."""
    geo_text = " ".join(label for label, _c in (_get(delivery, "by_geo") or [])).lower() \
        if delivery is not None else ""
    places = _place_names()
    return [t["label"] for t in goal_terms(goals, notes, attribution)
            if " " not in t["label"].strip() and (t["label"].lower() in geo_text
                                                    or t["label"].lower() in places)]


_OTHER_MAX_SHARE = 0.40


def goal_page_groups(attribution, goals=None, notes=None, vertical=None):
    """{"classes": [{"intent", "label", "visits", "visit_share", "pages"}],
    "noise_visits"} -- the goal-aware version of `intent_facts`: pages are
    grouped by what the goal names first (each location/product/offer, plus
    a "Confirmation pages" group), then by the standard intent classes.
    "Other" is always the LAST class, however big; and when it's still over
    40% of page visits, its pages are re-read against the goal terms with a
    looser match before giving up. `visits` is page visits (a visitor counts
    once per page), `visit_share` its share of all page visits -- the one
    percentage a class carries. `pages` lists the group's top pages, each
    with its OWN visitor count."""
    terms = goal_terms(goals, notes, attribution)
    rows = page_rows(attribution, vertical)

    def classify(url, loose=False):
        if is_confirmation_url(url):
            return "confirmation", "Confirmation pages"
        term, site_only = _match_goal_term(url, terms, loose=loose)
        if term:
            return f"goal:{term['label'].lower()}", term["label"]
        intent = classify_url_intent(url, vertical)
        if site_only and intent not in ("store_visit", "lead", "purchase"):
            # Only the client's own domain or name points here: homepage,
            # sale and brand pages are a neutral group, never a goal or
            # intent label. A cart or contact page keeps its own class.
            return "site", SITE_PAGES_LABEL
        return intent, url_intent_label(intent)

    def classify_loose(url, loose_terms):
        term = _goal_term_for(url, loose_terms, loose=True)
        return (f"goal:{term.lower()}", term) if term else ("other", url_intent_label("other"))

    assigned = [(r, *classify(r["url"])) for r in rows]
    total = sum(r["visitors"] for r in rows) or 1
    other = sum(r["visitors"] for r, key, _l in assigned if key == "other")
    if other / total > _OTHER_MAX_SHARE:
        # Re-read "Other" against EVERY goal word, loosely (its first five
        # letters: "membership" finds "/members-area/") -- including words
        # no URL spelled out in full, which is why they aren't terms yet.
        loose = list(terms)
        text = " ".join(list(goals or []) + ([notes] if notes else [])).lower()
        for word in re.findall(r"[a-z][a-z'-]{4,}", text):
            stem = _stem(word)
            if stem in _GOAL_TERM_STOPWORDS or any(stem in t["label"].lower() for t in loose):
                continue
            loose.append({"label": stem.title(), "patterns": [stem[:5]]})
        if loose:
            assigned = [(r, *(classify_loose(r["url"], loose) if key == "other" else (key, label)))
                        for r, key, label in assigned]
    groups = {}
    for row, key, label in assigned:
        g = groups.setdefault(key, {"intent": key, "label": label, "visits": 0, "pages": []})
        g["visits"] += row["visitors"]
        g["pages"].append({"label": row["label"], "visitors": row["visitors"]})
    classes = []
    for g in groups.values():
        g["visit_share"] = g["visits"] / total
        g["pages"] = g["pages"][:5]
        classes.append(g)
    classes.sort(key=lambda g: (g["intent"] == "other", -g["visits"]))
    return {"classes": classes,
            "noise_visits": sum(int(v or 0) for u, v in (attribution.by_url or {}).items()
                                if _is_noise_url(u))}


_GOAL_FORCED_ROW_CAP = 2


def top_url_rows(attribution, limit=8, include_conversions=False, goal_keywords=None,
                 vertical=None):
    """`include_conversions` (default off, explicit opt-in -- WAEPA's own
    "no half-states" rule) adds a "converted" key, bucketed the SAME way
    visits are (`_bucket_url`), from `attribution.conversions_by_url`.

    `share` is the page's share of all attributed PAGE VISITS (2026-09-30
    correction, reversing the 2026-09-17 reach reading): a bucket sums the
    per-page unique-visitor counts of every URL it groups, so it counts
    visits, and dividing it by unique visitors overstated reach -- past
    100% on multi-site exports. `reach` is kept, exact, only when the
    bucket is a single URL (see `_exact_reach`); None otherwise.

    `vertical="auto"`: rows are the most-visited vehicle detail pages, named
    as vehicles ("2025 Ford Bronco Badlands") -- a dealer site's search and
    homepage traffic is already in the intent table, and a path bucket like
    "Searchnew.Aspx" means nothing to a client. Shares stay of ALL page
    visits. Falls back to ordinary buckets when no VDP is found.

    `goal_keywords` (`extract_goal_keywords`'s own output, optional) forces
    in a page whose bucket LABEL names something the campaign's goals talk
    about, even when its own visitor count wouldn't make the top `limit` --
    a real find: NWFCU's Commanders sponsorship page (84 visitors) is
    goal-relevant regardless of reach, and the old cap silently dropped it.
    A goal-forced row is APPENDED past the ranked top `limit`, never
    displacing a bigger page, and is marked `"goal_match": True` so a
    caller can tell "ranked in" from "surfaced because a goal named it."
    """
    buckets, pages = {}, {}
    all_visits = 0
    vehicle_rows = vertical == "auto"
    if not vehicle_rows:
        # One row per real page (St. James review, 2026-10-09): a bucket
        # summing several URLs counted a visitor once per page, so its
        # figure was page visits, not visitors -- "Homepage 1,232" added two
        # different sites' homepages together.
        page_list = page_rows(attribution)
        for row in page_list:
            all_visits += row["visitors"]
            buckets[row["label"]] = buckets.get(row["label"], 0) + row["visitors"]
            pages[row["label"]] = pages.get(row["label"], 0) + 1
    for url, visitors in (attribution.by_url or {}).items() if vehicle_rows else ():
        if _is_noise_url(url):
            continue
        all_visits += int(visitors or 0)
        label = _bucket_url(url)
        if not classify_url_intent(url, "auto").endswith("_vdp"):
            continue
        label = _auto_vehicle_label(url) or label
        buckets[label] = buckets.get(label, 0) + int(visitors or 0)
        pages[label] = pages.get(label, 0) + 1
    if vehicle_rows and not buckets:
        return top_url_rows(attribution, limit=limit, include_conversions=include_conversions,
                            goal_keywords=goal_keywords)
    conv_buckets = {}
    if include_conversions:
        label_for_key = ({r["key"]: r["label"] for r in page_list} if not vehicle_rows else {})
        for url, conversions in (attribution.conversions_by_url or {}).items():
            b = (label_for_key.get(_page_key(url), _bucket_url(url)) if not vehicle_rows
                 else _bucket_url(url))
            conv_buckets[b] = conv_buckets.get(b, 0) + int(conversions or 0)
    ranked = sorted(buckets.items(), key=lambda kv: kv[1], reverse=True)
    top = ranked[:limit]
    top_labels = {label for label, _ in top}
    forced = []
    if goal_keywords:
        # At most two pages forced in, each for a goal word none of the
        # ranked rows (or an earlier forced row) already names -- per-page
        # rows match goal words far more often than path buckets did.
        covered = {kw for kw in goal_keywords for label, _v in top if kw in label.lower()}
        for label, visitors in ranked[limit:]:
            label_lower = label.lower()
            new_words = {kw for kw in goal_keywords if kw in label_lower} - covered
            if new_words and len(forced) < _GOAL_FORCED_ROW_CAP:
                forced.append((label, visitors))
                covered |= new_words
    visit_total = all_visits or 1
    visitor_total = int(attribution.attributed_unique_visitors or 0)
    out = []
    for label, visits in top + forced:
        # A single vehicle is ~1% of a dealer group's visits; whole
        # percents would print "1%" on every row.
        row = {"label": label, "visits": _int(visits),
               "share": f"{visits / visit_total * 100:.{1 if vehicle_rows else 0}f}%",
               "_visit_share_raw": visits / visit_total,
               "reach": _exact_reach(visits, pages[label], visitor_total)}
        if include_conversions:
            row["converted"] = _int(conv_buckets.get(label, 0))
        if label not in top_labels:
            row["goal_match"] = True
        out.append(row)
    assert_shares_within_bounds(out)
    return out


# ---------------------------------------------------------------------------
# URL intent classification -- the deterministic half of the URL slide.
#
# Python tags each URL with an intent class from its path, and ONLY that:
# it counts, it never interprets. The model is handed these aggregates plus
# the campaign's goals and asked to connect the two (Phase 4) -- it quotes
# these numbers verbatim and computes nothing, the same facts-payload
# contract every other Claude call in this app already follows.
#
# Patterns are matched against each path SEGMENT (so "/collections/beautyrest"
# is tagged on "collections"), longest-and-most-specific class first, and a
# trailing "*" makes a prefix match -- which is what "/find-a-*" in the
# settled spec needs, and what catches "thank-you-offers" alongside
# "thank-you".
#
# Extended from the two real exports beyond the starter taxonomy, per the
# instruction to do so: MW contributes `store-locator` (its real
# foot-traffic path, 667 visits), `collections` and `search`; Cardinal
# contributes `thank-you*` (conversion confirmation pages -- the strongest
# completed-lead signal either file carries), `service-areas`, `offers`,
# `maintenance-plan` and `shop`. `careers` is deliberately mapped to
# `other`, not `lead`: a job seeker is not a campaign outcome, and letting
# it score as a lead would inflate exactly the number a client cares most
# about.
# ---------------------------------------------------------------------------

URL_INTENT_CLASSES = ("store_visit", "lead", "purchase", "consider", "learn",
                      "homepage", "other")

URL_INTENT_LABELS = {
    "store_visit": "Store visit intent",
    "lead": "Lead / contact intent",
    "purchase": "Purchase intent",
    "consider": "Product consideration",
    "learn": "Research / learning",
    "homepage": "Homepage",
    "other": "Other pages",
}

# Order matters: the first class whose pattern matches a segment wins, so
# the more committed intents are checked before the broader ones.
URL_INTENT_PATTERNS = (
    ("store_visit", ("locations", "location", "stores", "store", "store-locator",
                     "storelocator", "hours", "directions", "find-a-*", "find-us",
                     "visit-us")),
    ("lead", ("contact", "contact-us", "quote", "schedule", "book", "booking",
              "request", "appointment", "estimate", "consultation", "thank-you*",
              "get-started")),
    ("purchase", ("cart", "checkout", "financing", "finance", "apply", "buy",
                  "order", "purchase", "payment")),
    ("consider", ("products", "product", "collections", "collection", "catalog",
                  "inventory", "shop", "services", "service", "service-areas",
                  "search", "offers", "specials", "deals", "maintenance-plan",
                  "compare", "pricing")),
    ("learn", ("blog", "blogs", "about", "about-us", "faq", "faqs", "reviews",
               "why-*", "guide", "guides", "resources", "news", "how-*",
               "*-guide", "*-information")),
)

# A segment naming a job-listing page, checked BEFORE any pattern below --
# NWFCU review, 2026-09-17, a real find: a careers page whose path also
# contains a generic word like "apply" ("/careers/apply-now") was matching
# the base taxonomy's own "purchase" pattern (which lists "apply" for a
# financing application) via that later segment, so a job seeker counted as
# purchase intent. A job seeker is never a campaign outcome regardless of
# what else is in the path -- checked first and wins outright.
_CAREERS_SEGMENTS = ("careers", "career", "jobs", "job", "employment")

# Vertical-aware sub-classification (NWFCU review, 2026-09-17): checked
# BEFORE the base taxonomy above when a vertical is known and has its own
# entry here, so a more specific class wins over "consider"/"learn" for a
# segment this vertical's own real exports show has a sharper meaning.
# Falls through to the base taxonomy for anything not matched here -- this
# is an ADDITION, never a replacement, and every class it introduces gets
# its own label below. Extend per-vertical from real exports as they're
# reviewed; never guess a vertical's own page structure ahead of one.
VERTICAL_URL_INTENT_PATTERNS = {
    "banking": (
        # Real, but not acquisition -- an existing member managing their own
        # account is not a prospect, so a highlight can't fold them into
        # "potential new members" the way the base "consider"/"other"
        # classes would invite. Checked first within this vertical: an
        # existing-member page (e.g. "/online-banking/login") never falls
        # through to a "consider" match below even if it also mentions a
        # product name.
        ("existing_member", ("login", "sign-in", "signin", "online-banking",
                             "digital-banking", "mobile-banking", "my-account",
                             "account-access", "loan-payment", "loan-payments",
                             "make-a-payment", "bill-pay")),
        ("consider_certificates", ("certificates", "certificate", "cds", "cd-rates",
                                   "share-certificates")),
        ("consider_auto_financing", ("auto-loans", "auto-loan", "auto-financing",
                                     "vehicle-loans", "car-loans")),
        ("consider_cards", ("credit-cards", "credit-card", "debit-cards", "debit-card",
                            "cards")),
        ("consider_mortgage", ("mortgage", "mortgages", "home-loans", "home-loan",
                               "home-equity")),
        ("consider_membership", ("membership", "become-a-member", "join",
                                 "eligibility", "join-now")),
    ),
}

VERTICAL_URL_INTENT_LABELS = {
    "auto_new_vdp": "New VDP",
    "auto_used_vdp": "Used VDP",
    "auto_new_search": "New Car Search",
    "auto_used_search": "Used Car Search",
    "auto_general_search": "General Search",
    "auto_service": "Service",
    "auto_finance": "Finance / Credit App",
    "auto_trade_in": "Trade-In",
    "auto_offers": "Incentives/Offers",
    "auto_conversions": "Online Conversions",
    "existing_member": "Existing-member service",
    "consider_certificates": "Certificates",
    "consider_auto_financing": "Auto financing",
    "consider_cards": "Cards",
    "consider_mortgage": "Mortgage",
    "consider_membership": "Membership",
}


# Automotive: a port of the Auto-Sales Analyst's own `categorize`/
# `extract_type` (its app.py, July 2026 copy), so the fallback url_report
# slide and the Analyst slide name the same traffic the same way. The
# Analyst matches substrings of the WHOLE lowercased URL (query string
# included -- DealerOn's "searchnew.aspx?..."), not path segments, so this
# does too. Two additions the Analyst files under Other: finance/credit-app
# and trade-in pages.
_AUTO_YEAR_RE = re.compile(r"(?:^|[^0-9])((?:19|20)\d{2})(?:$|[^0-9])")
_AUTO_FINANCE = ("finance", "financing", "credit-app", "creditapp", "credit-application",
                 "get-approved", "pre-qualify", "prequalify", "pre-approval")
_AUTO_TRADE_IN = ("trade-in", "tradein", "value-your-trade", "valueyourtrade", "trade-value",
                  "/trade.", "sell-your-car", "sell-us-your-car", "instant-offer",
                  "instant-cash-offer")


def _auto_vdp_type(u):
    if "used" in u and "new" not in u:
        return "used"
    if "new" in u and "used" not in u:
        return "new"
    if any(m in u for m in ("/used", "-used-", "=used", "preowned")):
        return "used"
    if any(m in u for m in ("/new", "-new-", "=new")):
        return "new"
    return "new" if re.search(r"202[5-7]", u) else "used"


def _auto_search_class(u):
    if "new" in u:
        return "auto_new_search"
    if "used" in u or "preowned" in u:
        return "auto_used_search"
    return "auto_general_search"


def _classify_auto_url(url):
    u = str(url or "").lower()
    if any(x in u for x in ("thank", "confirm", "success")):
        return "auto_conversions"
    if not [s for s in urlparse(u).path.split("/") if s]:
        return "homepage"
    if any(x in u for x in ("service", "parts", "collision", "appointment", "maintenance")):
        return "auto_service"
    if any(x in u for x in _AUTO_FINANCE):
        return "auto_finance"
    if any(x in u for x in _AUTO_TRADE_IN):
        return "auto_trade_in"
    if any(x in u for x in ("incentive", "offers", "specials", "promotions", "rebate")):
        return "auto_offers"
    path = urlparse(u).path
    if ("index.htm" in u or path.endswith(("searchnew.aspx", "searchused.aspx",
                                           "searchall.aspx"))):
        return _auto_search_class(u)
    if _AUTO_YEAR_RE.search(u):
        return f"auto_{_auto_vdp_type(u)}_vdp"
    if any(x in u for x in ("search", "inventory", "vehicles")):
        return _auto_search_class(u)
    return "other"


_AUTO_LABEL_JUNK = {"new", "used", "preowned", "inventory", "parts", "service", "finance",
                    "incentives", "offers", "suv", "truck", "coupe", "sedan", "vehicle",
                    "vehicles", "htm", "html", "aspx", "cta"}


def _auto_vehicle_label(url):
    """A VDP URL -> "2026 Ford Mustang Dark Horse SC", the way the Analyst's
    own `clean_name_universal` names a vehicle: model year, make, then the
    path tokens after the year, minus VIN-like tokens and page boilerplate.
    None when the URL carries no model year."""
    parsed = urlparse(str(url or ""))
    text = parsed.path + (("?" + parsed.query) if parsed.query else "")
    match = _AUTO_YEAR_RE.search(text)
    if not match:
        return None
    year = match.group(1)
    rest = text[match.end(1):]
    tokens = re.split(r"[/\-+_.\s]+", rest)
    words = [t for t in tokens
             if t and not (len(t) > 10 and any(c.isdigit() for c in t))
             and t.lower() not in _AUTO_LABEL_JUNK and t != year]
    if not words:
        return None
    label = analyst_import._title_label(" ".join([year] + words).upper())
    # "Ford-F-150" splits into "F 150" -- rejoin a lone letter and its model number.
    return re.sub(r"\b([A-Z]) (\d{2,4}[A-Z]*)\b", r"\1-\2", label)


_MULTIWORD_MAKES = ("LAND ROVER", "MERCEDES BENZ", "ALFA ROMEO", "ASTON MARTIN")


def _vdp_make_model(label, makes):
    """("FORD", "F-150 LARIAT") from "2026 Ford F-150 Lariat", or None.
    `makes` are canonical makes (the Analyst's own, e.g. MERCEDES-BENZ)."""
    rest = str(label or "").upper().split(" ", 1)
    rest = rest[1] if len(rest) > 1 else ""
    norm = re.sub(r"[^A-Z0-9 ]", " ", rest)
    for make in sorted(set(makes) | set(_MULTIWORD_MAKES), key=len, reverse=True):
        key = re.sub(r"[^A-Z0-9 ]", " ", make)
        if norm.startswith(key + " "):
            canonical = next((m for m in makes if re.sub(r"[^A-Z0-9 ]", " ", m) == key), make)
            return canonical, rest[len(make):].strip()
    return None


def is_auto_report(vertical=None, analyst=None):
    """An auto dealer's report: the auto vertical, or an Auto-Sales Analyst
    file in use. Its story is qualified traffic -> vehicles viewed ->
    vehicles sold; online-conversion pages (confirmation, thank-you,
    checkout) stay in the URL detail and never lead it (auto group review, 2026-11)."""
    return vertical == "auto" or bool(analyst)


# How a group report leads (auto group review, 2026-11 -- Matt's call for the 18-store
# rollout is pending): "combined" states the group's total, then the client
# store's own figures; "store_first" leads with the store. app_settings key
# `auto_reports`.headline_lead decides; this is the fallback.
STORE_LEADS = ("combined", "store_first")
DEFAULT_STORE_LEAD = "combined"
GROUP_SITE_NOTE = ("{site} lists inventory from stores across the group, so its sales reflect "
                   "group-wide inventory.")
GROUP_SITES_NOTE = ("{sites} list inventory from stores across the group, so their sales reflect "
                    "group-wide inventory.")
_GROUP_SITE_SUFFIX = " (group site)"


def prose_store_name(name):
    """A store as a sentence names it -- the scoreboard's "(group site)"
    marker belongs to the table."""
    name = str(name or "")
    return name[:-len(_GROUP_SITE_SUFFIX)] if name.endswith(_GROUP_SITE_SUFFIX) else name


def group_sites_note(stores):
    """The note for every group site among `stores`, or None."""
    names = [prose_store_name(st["store"]) for st in stores or [] if st.get("is_group_site")]
    if not names:
        return None
    if len(names) == 1:
        return GROUP_SITE_NOTE.format(site=names[0])
    return GROUP_SITES_NOTE.format(sites=_join_words(names))


def vdp_page_visits(analyst_facts):
    """Visits to vehicle detail pages (Used VDP + New VDP in the Traffic
    Mix) -- page visits, a sum of pages."""
    rows = (analyst_facts or {}).get("traffic_mix") or []
    total = sum(int(r.get("visits") or 0) for r in rows
                if str(r.get("label") or "").lower() in ("used vdp", "new vdp"))
    return total or None


def _store_condition_clause(store):
    """", with used vehicles at 40.6%" -- the store's higher-rate condition,
    a figure only (never a recommendation to shift toward it)."""
    new, used = store.get("look_to_book_pct_new"), store.get("look_to_book_pct_used")
    if new is None or used is None or new == used:
        return ""
    side, pct = ("used", used) if used > new else ("new", new)
    return f", with {side} vehicles at {_ltb(pct)}"


def store_sentence(store, lead=False):
    """One client store's own figures. `lead` -- the store opens the story
    ("At X, 93 of the 352 vehicles our audience viewed have since sold, an
    est. $3.7M (26.4% Look-to-Book)"); otherwise it follows a group total
    ("At X, 93 have sold, with used vehicles at 40.6%")."""
    sold = store.get("vehicles_sold_since")
    if sold is None:
        return None
    name = prose_store_name(store["store"])
    if lead:
        value = store.get("est_value_sold")
        return (f"At {name}, {_int(sold)} of the {_int(store.get('vehicles_viewed'))} "
                f"vehicles our audience viewed have since sold"
                + (f", an est. {_money_prose(value)}" if value is not None else "")
                + (f" ({_ltb(store['look_to_book_pct'])} Look-to-Book)"
                   if store.get("look_to_book_pct") is not None else "") + ".")
    return f"At {name}, {_int(sold)} have sold{_store_condition_clause(store)}."


def auto_store_facts(analyst, analyst_facts, client_name=None, client_stores=None, store_lead=None):
    """The model-facing additions for an auto report: vehicle-page visits,
    the client's own store(s) with their own figures (`client_stores` are
    rep-confirmed DOMAINS; the client-name guess otherwise), which leads a
    group headline, and the group-site note."""
    out = {"vdp_page_visits": vdp_page_visits(analyst_facts)}
    stores = (analyst_facts or {}).get("stores") or []
    if len(stores) >= 2:
        domains = set(client_stores if client_stores is not None
                      else guess_client_stores(analyst, client_name))
        out["client_stores"] = [dict(st) for st in stores if st.get("domain") in domains]
        out["headline_lead"] = store_lead if store_lead in STORE_LEADS else DEFAULT_STORE_LEAD
        note = group_sites_note(stores)
        if note:
            out["group_site_note"] = note
    return out


def auto_story_threads(analyst_facts, unique_visitors=None):
    """The auto report's lead threads, written from the facts (never
    drafted): qualified traffic (vehicle-page visits, vehicles viewed) and
    vehicles sold. Each carries `kind` and `protected`, so the slide cap
    never trims it and a re-run is idempotent. On a group run the client
    store's own figures sit beside the group's, in `headline_lead` order."""
    a = analyst_facts or {}
    threads = []
    vdp, total = vdp_page_visits(a), a.get("visits_total")
    viewed = a.get("vehicles_viewed")
    visitors = a.get("unique_visitors") or unique_visitors
    if vdp and total and viewed:
        phrase = share_phrase(vdp / total)
        finding = (f"{phrase[0].upper() + phrase[1:]} attributed site visits ({_int(vdp)} of "
                   f"{_int(total)}) were vehicle detail pages"
                   + (f": {_int(visitors)} visitors looked at {_int(viewed)} specific vehicles."
                      if visitors else f", across {_int(viewed)} specific vehicles."))
        threads.append({
            # Heads fit the one-sheet's five-word cap (_SUMMARY_HEAD_MAX_WORDS).
            "head": "Shoppers Went to the Cars", "takeaway_head": "Qualified Shoppers, Not Browsers",
            "anchor": "goal", "finding": finding,
            "meaning": (f"{phrase[0].upper() + phrase[1:]} attributed visits were vehicle detail "
                        f"pages, with {_int(visitors)} visitors looking at {_int(viewed)} specific "
                        f"vehicles." if visitors else finding),
            "action": None, "action_tier": 1, "protected": True, "kind": "auto_traffic"})
    sold = a.get("vehicles_sold_since")
    if sold:
        value = a.get("est_value_sold")
        group = (f"{_int(sold)} of those vehicles have since sold"
                 + (f", an est. {_money_prose(value)} in value" if value is not None else "")
                 + (f" ({_ltb(a['look_to_book_pct'])} Look-to-Book)"
                    if a.get("look_to_book_pct") is not None else "") + ".")
        stores = [st for st in a.get("client_stores") or [] if st.get("vehicles_sold_since") is not None]
        lead = a.get("headline_lead") == "store_first" and stores
        if lead:
            parts = [store_sentence(st, lead=True) for st in stores[:2]]
            parts.append(f"Across every site, {_int(sold)} have since sold"
                         + (f" (est. {_money_prose(value)})" if value is not None else "") + ".")
        else:
            parts = [group] + [store_sentence(st) for st in stores[:2]]
        finding = " ".join(p for p in parts if p)
        threads.append({
            "head": "Those Vehicles Are Selling",
            "takeaway_head": "The Vehicles They Viewed Are Selling", "anchor": "goal",
            "finding": finding, "meaning": finding,
            "action": None, "action_tier": 1, "protected": True, "kind": "auto_sold"})
    return threads


def auto_sidebar_rows(analyst_facts):
    """The one-sheet's "From site visit to sale" panel: [(value, label)] --
    vehicle page visits, vehicles viewed, viewed vehicles sold, est. value
    sold. On a store-first group report the client store's own figures."""
    a = analyst_facts or {}
    stores = a.get("client_stores") or []
    if a.get("headline_lead") == "store_first" and stores:
        st = stores[0]
        rows = [(st.get("vdp_page_visits"), "Vehicle page visits"),
                (st.get("vehicles_viewed"), "Vehicles viewed"),
                (st.get("vehicles_sold_since"), "Viewed vehicles sold")]
        value = st.get("est_value_sold")
    else:
        rows = [(vdp_page_visits(a), "Vehicle page visits"), (a.get("vehicles_viewed"), "Vehicles viewed"),
                (a.get("vehicles_sold_since"), "Viewed vehicles sold")]
        value = a.get("est_value_sold")
    out = [(_int(v), label) for v, label in rows if v]
    if value is not None:
        out.append((_money_prose(value), "Est. value sold"))
    return out


def store_figures(site, block, site_count=1):
    """One store's own figures from the Analyst's by_site block, named by its
    dealer (`analyst_import.with_store_names` settles page-title names) and
    marked "(group site)" when it is the group's all-store site among
    several."""
    site = site or {}
    name = analyst_import.store_label(site) or site.get("site_id")
    if site_count > 1:
        name = analyst_import.group_site_label(site, name)
    return {"store": name, "domain": site.get("domain"),
            "is_group_site": analyst_import.is_group_site(site),
            "visits": block.get("visits_total"),
            "vdp_page_visits": vdp_page_visits(block),
            "vehicles_viewed": block.get("vehicles_shopped"),
            "vehicles_sold_since": block.get("vehicles_sold"),
            "vehicles_sold_since_new": block.get("vehicles_sold_new"),
            "vehicles_sold_since_used": block.get("vehicles_sold_used"),
            "look_to_book_pct": block.get("look_to_book_pct"),
            "look_to_book_pct_new": block.get("look_to_book_pct_new"),
            "look_to_book_pct_used": block.get("look_to_book_pct_used"),
            "est_value_sold": block.get("est_revenue_sold")}


def analyst_cross_facts(analyst, attribution):
    """What the Analyst JSON can't say alone, joined with the attribution
    export's own vehicle pages (each VDP URL is one viewed vehicle -- Ted
    Britt Aug 2026: 1,696 URLs = the Analyst's vehicles_shopped). Python
    computes every figure here; the model only cites them. VINs are used to
    join, never emitted. "Viewed", never "shopped", in every key the model
    reads (positioning, 2026-10-01). Returns {} when the export carries no
    VDP pages."""
    totals = analyst.get("totals") or {}
    makes = ({m.get("make", "").upper() for m in totals.get("sold_by_make") or []}
             | set(analyst_import._MAKE_ALIASES.values()))
    vdps = []
    for url, visits in (attribution.by_url or {}).items():
        intent = classify_url_intent(url, "auto")
        if not intent.endswith("_vdp"):
            continue
        label = _auto_vehicle_label(url)
        vin = re.search(r"([A-HJ-NPR-Z0-9]{17})", urlparse(str(url)).path.upper())
        vdps.append({"label": label, "visits": int(visits or 0),
                     "type": "new" if intent == "auto_new_vdp" else "used",
                     "make_model": _vdp_make_model(label, makes),
                     "vin": vin.group(1) if vin else None})
    if not vdps:
        return {}

    def family(make, model):
        return (str(make or "").upper(), analyst_import.model_family_key(model))

    def first_word(model):
        # "F150"/"F250 SUPER DUTY" display as F-150/F-250 (normalize_model).
        model = analyst_import.normalize_model(model)
        return str(model or "").split()[0] if model else ""

    # Viewed vs sold by make + model family. Viewed comes from the Analyst's
    # own shopped_by_make_model when the file has it (v2), else from the
    # export's vehicle pages; sold always from the JSON. A family with more
    # sold than viewed can't be joined honestly and is left out, never forced.
    sold, display = {}, {}
    for m in sorted(totals.get("sold_by_make_model") or [], key=lambda m: len(m.get("model") or "")):
        key = family(m.get("make"), m.get("model"))
        sold[key] = sold.get(key, 0) + int(m.get("count") or 0)
        display.setdefault(key, analyst_import._title_label(
            f"{m.get('make', '')} {first_word(m.get('model'))}"))
    viewed, visits = {}, {}
    native_viewed = totals.get("shopped_by_make_model") or []
    for v in vdps:
        if v["make_model"]:
            key = family(*v["make_model"])
            visits[key] = visits.get(key, 0) + v["visits"]
            display.setdefault(key, analyst_import._title_label(
                f"{v['make_model'][0]} {first_word(v['make_model'][1])}"))
            if not native_viewed:
                viewed[key] = viewed.get(key, 0) + 1
    for m in native_viewed:
        key = family(m.get("make"), m.get("model"))
        viewed[key] = viewed.get(key, 0) + int(m.get("count") or 0)
        display.setdefault(key, analyst_import._title_label(
            f"{m.get('make', '')} {first_word(m.get('model'))}"))
    models = []
    for key, n in sorted(viewed.items(), key=lambda kv: -kv[1]):
        s = sold.get(key, 0)
        if not n or s > n:
            continue
        models.append({"model": display[key], "viewed": n, "vdp_visits": visits.get(key),
                       "sold_since": s, "look_to_book_pct": round(s / n * 100, 1)})

    # New vs used: where interest is (VDP visits) and where it converts.
    new_visits = sum(v["visits"] for v in vdps if v["type"] == "new")
    used_visits = sum(v["visits"] for v in vdps if v["type"] == "used")
    vdp_total = (new_visits + used_visits) or 1
    new_used = {
        "new_vdp_visit_share": new_visits / vdp_total,
        "used_vdp_visit_share": used_visits / vdp_total,
        "new_vehicles_viewed": sum(1 for v in vdps if v["type"] == "new"),
        "used_vehicles_viewed": sum(1 for v in vdps if v["type"] == "used"),
        "look_to_book_pct_new": totals.get("look_to_book_pct_new"),
        "look_to_book_pct_used": totals.get("look_to_book_pct_used"),
    }
    ltb_new, ltb_used = new_used["look_to_book_pct_new"], new_used["look_to_book_pct_used"]
    if ltb_new is not None and ltb_used is not None:
        # Look-to-Book is a rate, not a speed: the side that "sold at a higher
        # rate", and no winner at all when the Analyst calls it EVEN.
        side = analyst_import.higher_rate_condition(totals)
        if side:
            high, low = max(ltb_new, ltb_used), min(ltb_new, ltb_used)
            new_used["higher_rate_side"] = side
            new_used["look_to_book_gap_material"] = analyst_import.material_gap(high, low)
        else:
            new_used["look_to_book_gap_material"] = False

    # Price tiers: share of sold always; share of viewed (and so over-index)
    # from v2's shopped_by_price_tier when present.
    sold_total = int(totals.get("vehicles_sold") or 0)
    viewed_tiers = {t.get("tier"): t.get("count") for t in totals.get("shopped_by_price_tier") or []}
    viewed_total = sum(c or 0 for c in viewed_tiers.values())
    tiers = []
    for t in totals.get("sold_by_price_tier") or []:
        row = {"tier": t.get("label"), "sold": t.get("count"),
               "share_of_sold": (t.get("count") or 0) / sold_total if sold_total else None,
               "share_of_viewed": None, "over_indexes": None}
        if viewed_total and viewed_tiers.get(t.get("tier")) is not None:
            row["share_of_viewed"] = viewed_tiers[t.get("tier")] / viewed_total
            if row["share_of_sold"] is not None and row["share_of_sold"] > row["share_of_viewed"]:
                row["over_indexes"] = analyst_import.material_gap(
                    row["share_of_sold"], row["share_of_viewed"])
            else:
                row["over_indexes"] = False
        tiers.append(row)

    # Per store (group runs): identified by DOMAIN (site_id/by_site keys are
    # name slugs that change on a rename); named by the Analyst's own display
    # name. Only stores with vehicles; the strongest/weakest gap is a finding
    # only when material.
    sites = {s.get("site_id"): s for s in analyst.get("sites") or []}
    stores = sorted(
        (store_figures(sites.get(site_id), s, len(analyst.get("by_site") or {}))
         for site_id, s in (analyst.get("by_site") or {}).items()
         if analyst_import.store_has_vehicle_data(analyst, site_id, s)
         and s.get("look_to_book_pct") is not None),
        key=lambda r: -r["look_to_book_pct"])
    store_gap = None
    if len(stores) >= 2:
        best, worst = stores[0], stores[-1]
        store_gap = {"strongest": prose_store_name(best["store"]),
                     "strongest_pct": best["look_to_book_pct"],
                     "weakest": prose_store_name(worst["store"]),
                     "weakest_pct": worst["look_to_book_pct"],
                     "material": analyst_import.material_gap(best["look_to_book_pct"],
                                                             worst["look_to_book_pct"])}

    # Missed Opportunities and top sold units, with year/trim and new/used
    # joined from the export's own page by VIN (never emitted).
    by_vin = {}
    for v in vdps:
        if v["vin"]:
            by_vin.setdefault(v["vin"], v)

    def page_for(item):
        return by_vin.get(str(item.get("vin") or "").upper())

    def vehicle_name(item, page):
        """Year + the Analyst's own model name + at most two trim words from
        the page ("2021 Ford F-250SD XL 4WD", not the URL's whole option
        list)."""
        base = analyst_import._title_label(item.get("label", ""))
        if not page or not page.get("label"):
            return base
        words = page["label"].split()
        year, rest = words[0], words[1:]
        # Skip a page word the base already carries ("460" after "GX-460").
        have = {p.lower() for w in base.split() for p in [w] + w.split("-")}
        extras = [w for w in rest[len(base.split()):] if w.lower() not in have][:2]
        return " ".join([year, base] + extras)

    missed = []
    for m in analyst_import.dedupe_vehicles((totals.get("missed_opportunities") or {}).get("vehicles")):
        page = page_for(m)
        missed.append({"vehicle": vehicle_name(m, page),
                       "new_or_used": page["type"] if page else None,
                       "visits": m.get("attributed_visits", m.get("visits")),
                       "est_value": m.get("est_value")})
    # Specific examples only ("the 2025 Ford Bronco Badlands drew 37 campaign
    # visits before it sold") -- never a ratio or an influence claim.
    top_sold = []
    for u in analyst_import.dedupe_vehicles(totals.get("top_sold_units"))[:5]:
        page = page_for(u)
        top_sold.append({"vehicle": vehicle_name(u, page),
                         "campaign_visits_before_it_sold": u.get("attributed_visits")})

    return {"models_viewed_vs_sold": models[:10], "new_vs_used": new_used,
            "price_tiers": tiers, "stores": stores, "store_gap": store_gap,
            "missed_opportunities": missed, "top_sold_examples": top_sold}


def url_intent_label(intent):
    """The display label for any base OR vertical-specific intent class --
    the one lookup every caller uses instead of indexing URL_INTENT_LABELS
    directly, so a vertical-specific class (unknown to that dict alone)
    never raises a KeyError."""
    return VERTICAL_URL_INTENT_LABELS.get(intent) or URL_INTENT_LABELS.get(intent, intent)


# Not pages a visitor meaningfully "went to" -- Shopify emits per-session
# tracking-pixel URLs (MW's export carries several, e.g.
# "/web-pixels@0d88c59a.../..."). Counting them as destinations would put
# machine noise in a client-facing table. Dropped before any tallying, and
# reported as a count so the drop is never silent.
_URL_NOISE_PREFIXES = ("web-pixels@", "cdn-cgi", "wpm@", ".well-known")


def _segment_matches(segment, pattern):
    if pattern.startswith("*") and pattern.endswith("*"):
        return pattern.strip("*") in segment
    if pattern.startswith("*"):
        return segment.endswith(pattern[1:])
    if pattern.endswith("*"):
        return segment.startswith(pattern[:-1])
    return segment == pattern


def classify_url_intent(url, vertical=None):
    """One of URL_INTENT_CLASSES (or, when `vertical` names one with its own
    entry in VERTICAL_URL_INTENT_PATTERNS, one of that vertical's own extra
    classes) for a raw URL, from its path alone. "other" is a real answer,
    not a failure -- a client-specific service page ("/plumbing", "/hvac")
    genuinely cannot be told from a blog category by pattern, and guessing
    would be worse than saying so."""
    segments = [s.lower() for s in urlparse(str(url or "")).path.split("/") if s]
    if not segments:
        # Its own class, not "other" -- added after checking the real data,
        # which is the whole reason the spec said to extend the taxonomy from
        # the exports. The homepage is 92% of everything MW would otherwise
        # have filed under "Other pages" (1,688 of 1,837 visits) and 66% of
        # Cardinal's (131 of 197). Folding the single largest destination on
        # the site into a bucket labelled "Other" on a client-facing slide is
        # actively misleading, and it was hiding how little genuinely
        # unclassifiable traffic there is: splitting it out takes real
        # "other" from 25% to 2% on MW and 62% to 21% on Cardinal.
        return "homepage"
    if any(seg in _CAREERS_SEGMENTS for seg in segments):
        return "other"
    if vertical == "auto":
        return _classify_auto_url(url)
    for intent, patterns in VERTICAL_URL_INTENT_PATTERNS.get(vertical, ()):
        for segment in segments:
            for pattern in patterns:
                if _segment_matches(segment, pattern):
                    return intent
    for intent, patterns in URL_INTENT_PATTERNS:
        for segment in segments:
            for pattern in patterns:
                if _segment_matches(segment, pattern):
                    return intent
    return "other"


def _is_noise_url(url):
    segments = [s.lower() for s in urlparse(str(url or "")).path.split("/") if s]
    return any(seg.startswith(p) for seg in segments for p in _URL_NOISE_PREFIXES)


def intent_summary_rows(attribution, include_conversions=False, vertical=None):
    """[{intent, label, visits, share, _visits_raw}] -- one row per intent
    class that actually occurs, biggest first, plus the counts the model is
    given to reason about. Never emits a class with zero visits: a table row
    reading "Purchase intent 0 0%" invites a client question whose answer is
    "that category doesn't apply to your site."

    **`share` is the class's share of attributed PAGE VISITS (2026-09-30
    correction, reversing 2026-09-17's reach reading).** The export gives
    unique visitors per PAGE; a class sums its pages' counts, which counts a
    visitor once per page -- page visits. Dividing that by the campaign's
    unique visitors (the 2026-09-17 "reach") overstated every multi-page
    class, past 100% on real exports: MW product pages 101%, NWFCU "Other"
    116%, Ted Britt "Other pages" 285%. Visit shares sum to 100% and match
    the Auto-Sales Analyst's own "% of visits". `reach` survives only
    where it's exact -- a class backed by a single page (a one-site
    homepage: NWFCU's 72% is real) -- and is None otherwise.
    `visit_share`/`_visit_share_raw` are kept as aliases of `share`.

    `include_conversions` (default off, explicit opt-in) adds a "converted"
    key per row, tallied from `attribution.conversions_by_url` and folded
    into "Other" in EXACT lockstep with whichever visit-classes fold there
    -- a class's conversions can't survive in the table under a row its own
    visits no longer have, or the two columns would silently disagree about
    which classes exist.
    """
    tallies, pages = _intent_tallies(attribution, vertical)
    conv_tallies = {}
    if include_conversions:
        for url, conversions in (attribution.conversions_by_url or {}).items():
            if _is_noise_url(url):
                continue
            intent = classify_url_intent(url, vertical)
            conv_tallies[intent] = conv_tallies.get(intent, 0) + int(conversions or 0)
    visit_total = sum(tallies.values()) or 1
    visitor_total = int(attribution.attributed_unique_visitors or 0)
    # Anything that would round to "0%" of visits is folded into Other rather
    # than given its own row -- consistent with what the table now actually
    # displays. Two reasons, both about the client reading it: a row saying
    # "Purchase intent  5  0%" invites a question whose honest answer is
    # "that is statistically nothing", and the fold is what keeps this
    # inside the 1-6 rows the template's IntentSummaryTable expects (MW
    # otherwise produces 7). The visits are NOT discarded -- they move into
    # Other.
    #
    # `intent_facts()` below deliberately does NOT fold: the model reasoning
    # about goals gets every class at full precision, because "8 lead-intent
    # visits" can be worth a sentence even when it is not worth a table row.
    folded, other_extra, other_pages = {}, 0, 0
    folded_conv, other_conv_extra = {}, 0
    folded_pages = {}
    for intent, count in tallies.items():
        if not count:
            continue
        if intent != "other" and round(count / visit_total * 100) < 1:
            other_extra += count
            other_pages += pages[intent]
            other_conv_extra += conv_tallies.get(intent, 0)
        else:
            folded[intent] = folded.get(intent, 0) + count
            folded_pages[intent] = folded_pages.get(intent, 0) + pages[intent]
            folded_conv[intent] = folded_conv.get(intent, 0) + conv_tallies.get(intent, 0)
    if other_extra:
        folded["other"] = folded.get("other", 0) + other_extra
        folded_pages["other"] = folded_pages.get("other", 0) + other_pages
        folded_conv["other"] = folded_conv.get("other", 0) + other_conv_extra
    rows = []
    for intent, count in folded.items():
        if not count:
            continue
        share = count / visit_total
        row = {"intent": intent,
              "label": url_intent_label(intent),
              "visits": _int(count),
              "share": f"{share * 100:.0f}%",
              "visit_share": f"{share * 100:.0f}%",
              "_visits_raw": count,
              "_share_raw": share,
              "_visit_share_raw": share,
              "reach": _exact_reach(count, folded_pages[intent], visitor_total)}
        if include_conversions:
            row["converted"] = _int(folded_conv.get(intent, 0))
        rows.append(row)
    rows.sort(key=lambda r: -r["_visits_raw"])
    assert_shares_within_bounds(rows)
    return rows


def _intent_tallies(attribution, vertical):
    """({intent: page visits}, {intent: page count}) over every non-noise
    URL -- one pass shared by the table and the model's facts."""
    tallies, pages = {}, {}
    for url, visitors in (attribution.by_url or {}).items():
        if _is_noise_url(url):
            continue
        intent = classify_url_intent(url, vertical)
        tallies[intent] = tallies.get(intent, 0) + int(visitors or 0)
        pages[intent] = pages.get(intent, 0) + 1
    return tallies, pages


def intent_facts(attribution, include_conversions=False, vertical=None):
    """The intent half of the facts payload Phase 4 hands the model, next to
    the campaign's goals. Deliberately numbers only -- no wording, no claim
    about alignment. `noise_visits` is reported rather than hidden so a
    later reader can tell a small total from a filtered one.

    Per class: `visits` (page visits -- a visitor counts once per page),
    `visit_share` (share of all attributed page visits; sums to 100%), and
    `reach` (share of attributed unique visitors) ONLY when the class is a
    single page and so exactly knowable, else None -- the 2026-09-30
    correction described on `intent_summary_rows`. There is no `share` key
    any more: its old meaning (reach for every class) was the overcount.

    `include_conversions` (default off, explicit opt-in -- never inferred
    from `attribution.has_conversions` here, since the caller,
    `build_facts_payload`, is where the rep's own toggle decides whether
    the model sees conversions at all) adds a "conversions" key per class,
    at the same full, unfolded precision as "visits" -- the model
    connecting an 8-conversion class to a goal is exactly this slide's job.
    """
    tallies, pages = _intent_tallies(attribution, vertical)
    conv_tallies = {}
    if include_conversions:
        for url, conversions in (attribution.conversions_by_url or {}).items():
            if _is_noise_url(url):
                continue
            intent = classify_url_intent(url, vertical)
            conv_tallies[intent] = conv_tallies.get(intent, 0) + int(conversions or 0)
    visit_total = sum(tallies.values()) or 1
    visitor_total = int(attribution.attributed_unique_visitors or 0)
    ordered = sorted(((i, c) for i, c in tallies.items() if c), key=lambda kv: -kv[1])
    classes = [{"intent": intent, "label": url_intent_label(intent),
               "visits": count, "visit_share": count / visit_total,
               "reach": _exact_reach(count, pages[intent], visitor_total)}
              for intent, count in ordered]
    assert_shares_within_bounds(classes, keys=("visit_share", "reach"))
    if include_conversions:
        for entry in classes:
            entry["conversions"] = conv_tallies.get(entry["intent"], 0)
    return {
        "classes": classes,
        "noise_visits": sum(int(v or 0) for u, v in (attribution.by_url or {}).items()
                            if _is_noise_url(u)),
    }


# A zip must carry at least this share of campaign impressions to be called
# an outperformer. 2026-09-06 ruling, and the reason it exists: the
# dashboard sorts zips by attributed impressions, so a zip can lead on
# volume at a perfectly average rate; sort by RATE instead and the top of
# the list is a zip with 40 impressions and one visit. Neither is "where
# the campaign worked best." Requiring above-average rate AND real volume
# is. Measured against both real datasets at 1.0%: MW yields 12 eligible
# of 242 zips, Cardinal 7 of 22 -- neither below five, so the floor trims
# the long tail without emptying a small campaign. (Cardinal is not
# actually limited by this floor at all -- dropping it to 0.25% still
# yields 7, because its binding constraint is the above-average-rate test.)
ZIP_MIN_SHARE = 1.0

_PLACE_TYPE_SUFFIXES = (" city", " town", " village", " borough", " CDP", " municipality")

# A place farther than this from a zip's own centroid is a sign the lookup
# is scraping the bottom of the barrel (a bad/missing centroid), not a real
# nearest town -- past this, DMA is the honest, coarser answer.
_PLACE_MAX_MILES = 15.0


def _clean_place_name(name):
    for suffix in _PLACE_TYPE_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


@functools.lru_cache(maxsize=1)
def _places_for_zip_lookup():
    data = targeting_map._places()
    return tuple(data.get("places", [])) if data else ()


ZIP_CITIES_PATH = Path(__file__).resolve().parent / "zip_cities.json.gz"


@functools.lru_cache(maxsize=1)
def _zip_cities():
    """{zip: [city, state code]} from zip_cities.json.gz (build_zip_cities.py,
    GeoNames postal codes); {} when the file is missing."""
    try:
        with gzip.open(ZIP_CITIES_PATH, "rt", encoding="utf-8") as fh:
            return json.load(fh).get("zips") or {}
    except (OSError, ValueError):
        return {}


def zip_place_name(zip_code):
    """A ZIP's own city from the postal lookup table ("Hyattsville" for
    20783; a DC ZIP is "Washington, DC") -- None when the table doesn't
    list it, and the caller falls back to the DMA/market.

    Community college review, 2026-11-23: this used to name the Census place
    nearest the ZIP's centroid (NWFCU review, 2026-09-17, which rightly
    asked for a town rather than a DMA). Nearest-place is a guess, and wrong
    where a ZIP crosses town lines -- 20011 (Washington, DC) read "Takoma
    Park", 20783 (Hyattsville) "College Park". A ZIP's city is a postal
    fact, so it now comes from a postal table, never a guess.
    """
    entry = _zip_cities().get(str(zip_code or "").strip().zfill(5))
    if not entry:
        return None
    city, state = entry[0], (entry[1] if len(entry) > 1 else "")
    city = re.sub(r"\bMc (?=[A-Z])", "Mc", city)        # USPS "Mc Lean" -> "McLean"
    return f"{city}, DC" if state == "DC" else city


@functools.lru_cache(maxsize=1)
def _places_by_latitude():
    """(latitudes, entries) with entries (lat, original index, place), sorted
    by latitude -- the search order _nearest_place walks outward in."""
    entries = sorted((place["lat"], index, place)
                     for index, place in enumerate(_places_for_zip_lookup()))
    return [e[0] for e in entries], entries


@functools.lru_cache(maxsize=4096)
def _nearest_place(point):
    """(place, miles) nearest `point`, exactly as a scan of every place in
    file order would pick it (the earliest of equal distances), without
    measuring every place: walking outward from the point's latitude, a
    place whose latitude alone is farther than the best distance so far
    can't be nearer -- a great-circle distance is never shorter than its
    north-south component. The bound carries a small slack so rounding can
    only ever make the walk look at more places, never fewer."""
    lats, entries = _places_by_latitude()
    if not entries:
        return None
    miles_per_degree = geo_resolver.EARTH_RADIUS_MILES * math.pi / 180
    best, best_dist, best_index = None, None, None
    up = bisect.bisect_left(lats, point[0])
    down = up - 1
    while down >= 0 or up < len(entries):
        gap_down = point[0] - lats[down] if down >= 0 else math.inf
        gap_up = lats[up] - point[0] if up < len(entries) else math.inf
        step_down = gap_down <= gap_up
        gap = gap_down if step_down else gap_up
        if best_dist is not None and gap * miles_per_degree > best_dist + 1e-6:
            break
        lat, index, place = entries[down] if step_down else entries[up]
        if step_down:
            down -= 1
        else:
            up += 1
        dist = geo_resolver.haversine_miles(point, (lat, place["lon"]))
        if best_dist is None or dist < best_dist or (dist == best_dist and index < best_index):
            best, best_dist, best_index = place, dist, index
    return best, best_dist


ZIP_DISPLAY_MIN_MULTIPLE = 1.2   # the zip slide's table: at least this x the campaign average


def zip_slide_rows(attribution, limit=10, include_conversions=False):
    """(rows, dropped_zips, qualified) -- the zip slide's table, the
    one-sheet's top ZIP and the model's zip facts: ONLY zips above the
    campaign's attributed rate with at least `ZIP_MIN_SHARE`% of the
    impressions, ranked by attributed impressions, most first (bank wrap-up
    review, 2026-12-17; it ranked by multiple of the average, which put a
    small ZIP with a high rate above the ZIPs that produced the response).
    Never backfilled with average zips, so the table and its subtitle can't
    disagree. With none qualifying, `qualified` is False and the rows are the
    highest-volume zips instead (the subtitle says so)."""
    rows, dropped = top_zip_rows(attribution, limit=limit, include_conversions=include_conversions,
                                 strict=True)
    if rows:
        return rows, dropped, True
    rows, dropped = top_zip_rows(attribution, limit=limit, include_conversions=include_conversions)
    return rows, dropped, False


ZIP_GROUP_LOW_MULTIPLE = 0.5


def zip_group_summary(attribution):
    """The zip slide's group line (St. James round 2): for ZIPs at 1.2x the
    campaign average or better, and for ZIPs at 0.5x or below, the count,
    their share of impressions and their share of attributed impressions.
    Only ZIPs above the optimization engine's own volume floor count -- a
    handful of impressions can put any ZIP at 10x or 0x. None with no ZIPs."""
    floor = _OPT_MIN_IMPRESSIONS_FLOOR["zip"]
    rows = [r for r in (attribution.by_zip or []) if r.delivered_impressions >= floor]
    baseline = attribution.attributed_rate or 0.0
    delivered = sum(r.delivered_impressions for r in attribution.by_zip or [])
    attributed = sum(r.attributed_impressions for r in attribution.by_zip or [])
    if not rows or not baseline or not delivered or not attributed:
        return None

    def group(members):
        return {"count": len(members),
                "impression_share": sum(r.delivered_impressions for r in members) / delivered,
                "attributed_share": sum(r.attributed_impressions for r in members) / attributed}
    return {"high": group([r for r in rows if r.attributed_rate >= baseline * ZIP_DISPLAY_MIN_MULTIPLE]),
            "low": group([r for r in rows if r.attributed_rate <= baseline * ZIP_GROUP_LOW_MULTIPLE])}


def zip_group_summary_text(summary):
    if not summary:
        return None
    parts = []
    for key, name in (("high", f"{ZIP_DISPLAY_MIN_MULTIPLE}x the average or better"),
                      ("low", f"{ZIP_GROUP_LOW_MULTIPLE}x or below")):
        g = summary[key]
        if g["count"]:
            parts.append(f"{g['count']} ZIPs at {name}: {_pct(g['impression_share'], 0)} of "
                         f"impressions, {_pct(g['attributed_share'], 0)} of attributed impressions.")
    return " ".join(parts) or None


def _lowest_multiple(rows):
    """The smallest "1.26x" among table rows (they are ranked by attributed
    impressions, so the last row is not the lowest multiple)."""
    def value(row):
        try:
            return float(str(row.get("multiple") or "").rstrip("x"))
        except ValueError:
            return float("inf")
    return min(rows, key=value)["multiple"]


def zip_weight_action(zip_rows, qualified, cap=3):
    """The What's Next ZIP item, naming the high-response ZIPs from the data
    (St. James round 2: never "the ZIPs surrounding each club" unless those
    are the ZIPs). None when no ZIP qualified."""
    if not qualified or not zip_rows:
        return None
    shown = zip_rows[:cap]
    names = [f"{r['area']} ({r['zip']})" for r in shown]
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return (f"Shift Streaming TV weight toward the highest-response ZIPs — {listed}, each at "
            f"{_lowest_multiple(shown)} the campaign average or better.")


def zip_thread(zip_facts, cap=3):
    """The geography/ZIP thread (St. James follow-ups): the slot a
    per-location page thread held when "Compare locations" is off. Figures
    straight from the ZIP slide's own qualifying rows; None without one."""
    rows, qualified = (zip_facts or {}).get("rows") or [], (zip_facts or {}).get("qualified")
    if not qualified or not rows:
        return None
    shown = rows[:cap]
    names = [f"{r['area']} ({r['zip']})" if r.get("area") else str(r["zip"]) for r in shown]
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return {
        "head": "Top ZIPs Outperformed",
        # A conclusion, never the action -- "Weight Toward Top ZIPs" repeated
        # What's Next (St. James review decisions).
        "takeaway_head": zip_takeaway_head(rows, qualified),
        "anchor": "goal", "goal_ref": None, "protected": True, "kind": "geo",
        "finding": (f"{listed} each drew an attributed rate at {_lowest_multiple(shown)} the "
                    f"campaign average or better."),
        "meaning": zip_cluster_meaning(rows, qualified, figure=False),
        "action": zip_weight_action(rows, qualified, cap), "action_tier": 1,
    }


def _zip_county(zip_code):
    """"DC" / "Prince George's County" for a ZIP's (first) county, or None."""
    try:
        counties = geo_resolver._data()["zip_counties"].get(str(zip_code).strip()[:5]) or []
    except Exception:
        return None
    name = geo_resolver.county_name(counties[0]) if counties else None
    if not name:
        return None
    place = name.rsplit(",", 1)[0].strip()
    return "DC" if place == "District of Columbia" else place


def zip_cluster(rows):
    """Where the high-response ZIPs sit: the one or two counties holding most
    of them ("DC and Prince George's County"), or None when they're spread
    out or the crosswalk doesn't know them. Read off the ZIPs, never guessed
    from a location name."""
    counts = {}
    for row in rows or []:
        county = _zip_county(row.get("zip"))
        if county:
            counts[county] = counts.get(county, 0) + 1
    if not counts:
        return None
    ranked = sorted(counts.items(), key=lambda kv: -kv[1])
    top = [name for name, n in ranked[:2] if n >= 2 or len(rows) <= 2]
    if not top or sum(counts[n] for n in top) < 0.6 * len(rows):
        return None
    return top[0] if len(top) == 1 else f"{top[0]} and {top[1]}"


def tile_values(attribution, delivery=None):
    """{stat: displayed text} for every rounded stat a tile shows -- what
    `app._match_tile_rounding` holds the narrative to."""
    out = {"attributed_rate": _pct(attribution.attributed_rate)}
    if delivery is not None:
        if delivery.frequency:
            out["frequency"] = f"{delivery.frequency:.1f}"
        if delivery.vcr:
            out["vcr"] = _pct(delivery.vcr, 1)
    return out


def zip_takeaway_head(rows, qualified=True):
    """The geography takeaway's heading -- where response concentrated."""
    cluster = zip_cluster(rows) if qualified else None
    if cluster and len(cluster) <= 34:
        return f"Response Concentrated in {cluster}"
    return "Response Concentrated in Top ZIPs"


def zip_cluster_meaning(rows, qualified=True, figure=True):
    """One sentence interpreting the ZIP table -- where the top ZIPs cluster
    and which one led -- with a single figure (none with `figure=False`, the
    takeaway's form, so it doesn't repeat the ZIP slide), never a row-by-row
    recap."""
    if not rows:
        return None
    lead = rows[0]
    lead_name = f"{lead['area']} ({lead['zip']})" if lead.get("area") else str(lead["zip"])
    if not qualified:
        return f"The most attributed visits came from {lead_name} and its neighboring ZIPs."
    cluster = zip_cluster(rows)
    where = f"cluster in {cluster}" if cluster else "are spread across the bought area"
    multiple = (f" at {lead['multiple']} the campaign average" if figure and lead.get("multiple")
                else "")
    return f"The ZIPs responding above the campaign average {where}, led by {lead_name}{multiple}."


def top_zip_rows(attribution, limit=10, include_conversions=False, strict=False):
    """(rows, dropped_zips) -- "where the campaign worked best", not
    "biggest" and not "highest rate". See ZIP_MIN_SHARE above for why
    either of those alone is the wrong list.

    Eligible = attributed rate strictly above the campaign average AND
    impression share >= ZIP_MIN_SHARE. Eligible zips rank by attributed
    impressions, descending, capped at `limit`. If fewer than `limit`
    qualify, the remainder is filled from the next-highest by attributed
    impressions REGARDLESS of rate, each carrying `outperformer: False`
    so the narrative can't describe a filler row as one -- the row is
    still worth showing (it is real volume) but it did not beat the
    average, and the deck must not imply it did.

    A zip whose own area can't be resolved (no market lookup installed,
    or the zip itself has no county/market -- a real, deliverable
    PO-box-only zip has no ZCTA at all, 2026-09-13's Ashburn/20149 find)
    tries two coarser fallbacks (`market_lookup.zip3_market_fallback`/
    `zip3_state_fallback` -- see their own docstrings) before being
    DROPPED from `rows` outright and named in `dropped_zips` instead: a
    blank Area cell ships to a client either way, and "20149 | | 0.4%"
    teaches nothing while still advertising the hole. The caller decides
    what to do with `dropped_zips` (`_fill_zip_analysis` logs it as a dev
    warning); this function never guesses a place it can't support.

    `include_conversions` (default off, explicit opt-in) adds a
    "conversions" key (the zip's own `AttributionRow.conversion_impressions`)
    -- WAEPA's own explicit ruling: this table is already five columns
    wide and does NOT gain a sixth for conversions; this is for the facts
    payload/narrative to cite instead, never the deck's own zip table.
    """
    zips_all = list(attribution.by_zip or [])
    if not zips_all:
        return [], []
    # Denominator: the file's own headline delivered count, falling back to
    # the sum of the zip rows. On both real datasets these are identical, so
    # the choice is invisible today -- the fallback exists for an export
    # whose zip tab is a partial cut of total delivery, where dividing by
    # the (smaller) zip sum would overstate every share.
    denominator = attribution.delivered_impressions or sum(
        z.delivered_impressions for z in zips_all) or 0
    # ZIP codes the rep left out of the ZIP slides (zip_plan.leave_out):
    # shares are worked out across the ZIP codes that remain.
    if getattr(attribution, "left_out_zips", None):
        denominator = sum(z.delivered_impressions for z in zips_all) or 0
    baseline = attribution.attributed_rate or 0.0

    def share_pct(row):
        return (row.delivered_impressions / denominator * 100) if denominator else 0.0

    by_volume = sorted(zips_all, key=lambda r: r.attributed_impressions, reverse=True)
    eligible = [r for r in by_volume
               if baseline and r.attributed_rate > baseline and share_pct(r) >= ZIP_MIN_SHARE]
    # `strict`: the eligible ZIPs alone, in the same order (by attributed
    # impressions), with no filler rows.
    chosen = [(r, True) for r in eligible[:limit]]
    if len(chosen) < limit and not strict:
        already = {id(r) for r, _ in chosen}
        for row in by_volume:
            if len(chosen) >= limit:
                break
            if id(row) not in already:
                chosen.append((row, False))

    resolution = geo_resolver.zips_to_markets([r.label for r, _ in chosen]) if chosen else None
    zip_to_market = {}
    if resolution and resolution.resolved:
        for market_key, info in resolution.resolved.items():
            name = (market_lookup.market_name(market_key) if market_lookup.available() else None) or market_key
            for z in info["zips"]:
                zip_to_market[z] = name

    # A blank Area cell ships to a client either way -- "20149 | | 0.4%"
    # teaches nothing and just as notices the hole (2026-09-13, the
    # Ashburn/WAEPA find: a real, deliverable PO-box-only zip has no
    # ZCTA and so no county/market of its own). Two coarser fallbacks,
    # tried in order, before the row is dropped outright:
    #   1. the market every OTHER real, resolved zip sharing this zip's
    #      3-digit prefix agrees on (market_lookup.zip3_market_fallback)
    #      -- a PO-box zip still sits inside a normal USPS geographic
    #      numbering block, so its neighbors' unanimous market is almost
    #      always right for it too.
    #   2. failing that, the STATE those same neighbors agree on
    #      (market_lookup.zip3_state_fallback) -- coarser, but still a
    #      real place, never a guess across a boundary (both fallbacks
    #      require UNANIMOUS agreement among real zips sharing the
    #      prefix, not a majority -- a confident-looking wrong answer at
    #      an actual DMA/state line is worse than falling through).
    # A genuinely unresolvable zip (no listed fallback state has been
    # observed in practice) is dropped, not shown with no place --
    # logged by the caller (`_fill_zip_analysis`) as a dev warning
    # naming the zip, never a rep-facing one. No backfill to keep the
    # table at `limit` rows -- a dropped row just isn't replaced today.
    out, dropped_zips = [], []
    for row, outperformer in chosen:
        # PLACE first (NWFCU review, 2026-09-17: "20171" reading "Herndon"
        # answers what a client actually asks; "Washington, DC" is the
        # right answer to a coarser question nobody asked here) -- DMA/
        # market, then the zip3 fallbacks below, only when no real place
        # resolves.
        area = zip_place_name(row.label) or zip_to_market.get(row.label, "")
        if not area and market_lookup.available():
            fallback_market = market_lookup.zip3_market_fallback(row.label)
            if fallback_market:
                area = market_lookup.market_name(fallback_market) or fallback_market
            else:
                area = market_lookup.zip3_state_fallback(row.label) or ""
        if not area:
            dropped_zips.append(row.label)
            continue
        multiple = f"{row.attributed_rate / baseline:.2f}x" if baseline else "--"
        entry = {
            "zip": row.label,
            "area": area,
            "share": f"{share_pct(row):.1f}%",
            "rate": _pct(row.attributed_rate),
            "multiple": multiple,
            "outperformer": outperformer,
        }
        if include_conversions:
            entry["conversions"] = row.conversion_impressions
        out.append(entry)
    return out, dropped_zips


# ---------------------------------------------------------------------------
# Recency / referral / day-of-week (ATTRIBUTION_REPORT_PLAN.md, 2026-09-10) --
# all three were already parsed (attribution_import.py) and never surfaced
# anywhere: no slide, no facts. report:response_profile is the new slide;
# these are the pure, testable-now facts derivation it and the drafting
# prompt's highlight/takeaway rules will both draw on. Slide-fill code is
# blocked on Matt's own v0_6 template -- this module only computes facts.
# ---------------------------------------------------------------------------

_RECENCY_BUCKET_RE = re.compile(r"(\d+)\s*-\s*(\d+)")

# ---------------------------------------------------------------------------
# Data reconciliation (item 3, Netmaker Communications review, 2026-09-22) --
# Matt's own confirmed finding: recency/referral coverage sits well under
# 100% on EVERY real fixture on hand (MW 55%/51%, Cardinal 36%/36%, WAEPA
# 23%/60%, Netmaker 5%/5%), not something specific to Netmaker's own
# export -- a real, ongoing discrepancy in Premion's export tool itself,
# being checked at the dashboard, not app-side data loss. Two jobs: warn
# the rep at upload with the real n vs. expected, and make sure an under/
# over-covered tab can never silently feed a thread or highlight -- it may
# still appear on its OWN slide, with the real count stated plainly ("Of
# the 9 visitors with a known referral source, 6 came from organic
# search").
# ---------------------------------------------------------------------------

RECONCILIATION_MIN_RATIO = 0.5   # item 3's own "start at <50% coverage"
RECONCILIATION_MAX_RATIO = 1.5   # "or exceeds it materially" -- a PARTITIONED tab (one row per
                                  # visitor/impression, confirmed on every real fixture to sum
                                  # to exactly 100% of its headline) should sum close to it;
                                  # never applied to a multi-membership tab (a visitor can touch
                                  # more than one page) -- see "page/intent" in
                                  # `data_reconciliation_facts` below, lower-bound only.
RECONCILIATION_MIN_SAMPLE = 30   # item 3's own "start at 30 visitors" -- a tab can clear the
                                  # ratio check and still be too small a sample to generalize a
                                  # percentage from.


def _reconciliation_entry(tab, n, expected, expected_label, lower_only=False):
    """One coverage record -- {"tab", "n", "expected", "expected_label",
    "ratio", "flagged", "message"}. `flagged` is what gates a tab out of
    thread/highlight material (item 3B); `message` is the rep-facing
    sentence (the upload warning and the Review-before-sending item),
    None when nothing's wrong. A tab this small a sample (`n` below
    RECONCILIATION_MIN_SAMPLE) is flagged regardless of its own ratio -- a
    clean 100%-covered tab of 12 visitors is still too few to generalize a
    percentage from."""
    ratio = (n / expected) if expected else None
    message = None
    if ratio is not None and ratio < RECONCILIATION_MIN_RATIO:
        message = (f"The {tab} tab accounts for {n:,} of {expected:,} {expected_label} "
                   f"({ratio * 100:.0f}%) -- the export may be incomplete. Check the "
                   f"dashboard before sending.")
    elif ratio is not None and not lower_only and ratio > RECONCILIATION_MAX_RATIO:
        message = (f"The {tab} tab totals {n:,}, well above the {expected:,} {expected_label} "
                   f"it should sum to ({ratio * 100:.0f}%) -- check the export for a "
                   f"duplication before sending.")
    elif n < RECONCILIATION_MIN_SAMPLE:
        message = (f"The {tab} tab covers only {n:,} {expected_label} -- too small a sample "
                   f"to generalize a percentage from.")
    return {"tab": tab, "n": n, "expected": expected, "expected_label": expected_label,
            "ratio": ratio, "flagged": message is not None, "message": message}


def recency_facts(attribution):
    """{"total", "buckets": [{"bucket", "visitors", "share"}, ...],
    "share_within_0_3_days", "reliable"} from `attribution.by_recency`. The
    "0-3 days" share is picked out by parsing each bucket's own LOW bound
    (never a hardcoded label string like "00 - 03 DAYS" -- a real export's
    own spacing/padding isn't guaranteed) and summing whichever bucket(s)
    start at 0; there is exactly one on every real export checked. None
    when the export carries no recency tab at all (nothing to divide
    into). `reliable` (item 3, 2026-09-22 review) is False when this tab's
    own coverage against `attribution.attributed_unique_visitors` is
    flagged by `_reconciliation_entry` -- the drafting prompt is told never
    to cite this dict's numbers in a thread/highlight when it's False,
    only (with the real count stated) in this slide's own narrative."""
    buckets = attribution.by_recency or {}
    total = sum(buckets.values())
    if not total:
        return None
    rows = []
    immediate = 0
    for label, visitors in buckets.items():
        rows.append({"bucket": label, "label": recency_bucket_label(label),
                     "visitors": visitors, "share": visitors / total,
                     "share_phrase": share_phrase(visitors / total)})
        match = _RECENCY_BUCKET_RE.search(label)
        if match and int(match.group(1)) == 0:
            immediate += visitors
    reliable = not _reconciliation_entry(
        "recency", total, attribution.attributed_unique_visitors,
        "attributed unique visitors")["flagged"]
    return {"total": total, "buckets": rows, "share_within_0_3_days": immediate / total,
            "reliable": reliable}


# A referral bucket that reads zero in this export but carried more than this
# share in the prior report (or the campaign to date) is almost always a
# hole in the export, not a change in how people arrived (bank wrap-up
# review, 2026-12-17: Direct read 0 in a flight's export and 28% to date).
# The referral mix is then left out of the narrative and the rep is told.
REFERRAL_ZERO_PRIOR_MIN_SHARE = 0.10


def referral_shares(attribution):
    """{source: share of the visits with referral data}, {} with no tab."""
    sources = getattr(attribution, "by_referral_domain", None) or {}
    total = sum(sources.values())
    return {s: v / total for s, v in sources.items()} if total else {}


def referral_zero_buckets(attribution, prior_shares):
    """[{"source", "prior_share"}] -- referral buckets at zero here that were
    over `REFERRAL_ZERO_PRIOR_MIN_SHARE` in `prior_shares` ({source: share},
    from the prior report or the campaign to date). [] with nothing to
    compare."""
    now = getattr(attribution, "by_referral_domain", None) or {}
    if not sum(now.values()) or not prior_shares:
        return []
    return [{"source": source, "prior_share": share}
            for source, share in prior_shares.items()
            if share > REFERRAL_ZERO_PRIOR_MIN_SHARE and not now.get(source)]


def with_referral_check(attribution, prior_periods=None, to_date_shares=None):
    """A copy of `attribution` carrying `referral_withheld` when a referral
    bucket reads zero but was over 10% before: in the most recent prior
    report that kept its referral shares (`prior_periods`, oldest first), or
    in `to_date_shares`. Unchanged otherwise."""
    if attribution is None:
        return None
    prior = dict(to_date_shares or {})
    basis = "the campaign to date" if prior else None
    if not prior:
        for period in reversed(list(prior_periods or [])):
            if (period or {}).get("referral_shares"):
                prior, basis = period["referral_shares"], "the last report"
                break
    flagged = referral_zero_buckets(attribution, prior)
    if not flagged:
        return attribution
    out = copy.copy(attribution)
    out.referral_withheld = [dict(f, basis=basis) for f in flagged]
    return out


def referral_withheld_message(attribution):
    """The rep's review line for a withheld referral mix, or None."""
    flagged = getattr(attribution, "referral_withheld", None) or []
    if not flagged:
        return None
    named = _join_words([f"{f['source']} (0 visits here, {_pct(f['prior_share'], 0)} in "
                         f"{f['basis']})" for f in flagged])
    return (f"How visitors arrived: {named}. A source dropping to zero usually means the "
            f"export's referral tab is incomplete, so the report says nothing about how "
            f"visitors arrived. Check the export before sending.")


def referral_facts(attribution):
    """{"total", "sources": [{"source", "visitors", "share"}, ...],
    "direct_share", "reliable"} from `attribution.by_referral_domain`.
    `direct_share` is its own top-level key (not just another row) because
    Matt's own interpretation rule treats Direct as the strongest single
    signal -- the model should be able to cite it without hunting the row
    list. None when the export carries no referral tab. `reliable` -- see
    `recency_facts`'s own docstring, same rule, same reconciliation check."""
    sources = attribution.by_referral_domain or {}
    total = sum(sources.values())
    if not total:
        return None
    rows = [{"source": s, "visitors": v, "share": v / total,
             "share_phrase": share_phrase(v / total)} for s, v in sources.items()]
    reliable = not _reconciliation_entry(
        "referral", total, attribution.attributed_unique_visitors,
        "attributed unique visitors")["flagged"]
    # A bucket at zero that was over 10% before (with_referral_check): the
    # mix can't be trusted, so it is never narrated.
    if getattr(attribution, "referral_withheld", None):
        reliable = False
    search = sum(v for s, v in sources.items() if "search" in s.lower()) / total
    return {"total": total, "sources": rows,
            "direct_share": sources.get("Direct", 0) / total, "reliable": reliable,
            # St. James review, 2026-10-09: paid + organic search together --
            # at half or more of the referral share, the response narrative
            # carries a "TV prompted search" line (`search_line`).
            "search_share": search, "search_share_phrase": share_phrase(search),
            "search_prompted": search >= SEARCH_PROMPTED_MIN_SHARE}


SEARCH_PROMPTED_MIN_SHARE = 0.5
RECENCY_REFERRAL_FOOTNOTE = "Based on visits where timing and referral data was captured."


def recency_bucket_label(raw):
    """"12 - 15 DAYS" -> "12–15 days": the source's own bounds, never
    re-derived -- the label a client reads must say exactly what the export
    measured (a deck once read "12-18 days" for a 12-15 bucket). A bucket
    with no recognizable range keeps its own words, lower-cased."""
    text = str(raw or "").strip()
    match = re.match(r"^\s*(\d+)\s*-\s*(\d+)\s*(days?)?\s*$", text, re.IGNORECASE)
    if match:
        return f"{int(match.group(1))}–{int(match.group(2))} days"
    match = re.match(r"^\s*(\d+)\s*\+\s*(days?)?\s*$", text, re.IGNORECASE)
    if match:
        return f"{int(match.group(1))}+ days"
    return text.lower()


def recency_bucket_bounds(attribution):
    """{(low, high)} -- every day range the recency tab actually reports, for
    checking a drafted "N-M days" against the source."""
    out = set()
    for label in (attribution.by_recency or {}):
        match = _RECENCY_BUCKET_RE.search(str(label))
        if match:
            out.add((int(match.group(1)), int(match.group(2))))
    return out


_SHARE_FRACTIONS = ((1 / 4, "about 1 in 4"), (1 / 3, "about 1 in 3"), (1 / 2, "about half"),
                    (2 / 3, "about 2 in 3"), (3 / 4, "about 3 in 4"))


def share_phrase(share):
    """A share in plain words, computed here so a narrative never has to:
    "about 3 in 10", "about 1 in 4", "about half", "nearly all"."""
    if share is None:
        return None
    if share >= 0.95:
        return "nearly all"
    if share < 0.05:
        return "fewer than 1 in 20"
    for value, phrase in _SHARE_FRACTIONS:
        if abs(share - value) <= 0.015:
            return phrase
    tenths = round(share * 10)
    return "fewer than 1 in 10" if tenths == 0 else f"about {tenths} in 10"


_NUMBER_WORD_SPANS = {1: "one week", 2: "two weeks", 3: "three weeks", 4: "four weeks"}


def recency_headline(recency):
    """The Response Timing slide's headline, from the buckets' own shape (St.
    James round 2): when the largest share is NOT the first bucket, lead
    with the spread -- "Response spread across two weeks; the largest share
    came 12-15 days after exposure." -- not "1 in 4 within 3 days", which
    reads as fast response when most of it wasn't. Shares only."""
    buckets = [b for b in (recency or {}).get("buckets") or []]
    if not buckets:
        return None
    parsed = []
    for b in buckets:
        match = _RECENCY_BUCKET_RE.search(str(b["bucket"]))
        parsed.append((int(match.group(1)), int(match.group(2))) if match else (None, None))
    largest = max(range(len(buckets)), key=lambda i: buckets[i]["share"])
    if parsed[largest][0] == 0 or largest == 0:
        phrase = share_phrase(recency["share_within_0_3_days"])
        high = parsed[largest][1] if parsed[largest][1] is not None else 3
        return (f"{phrase[0].upper() + phrase[1:]} visits with timing data came within {high} "
                f"days of exposure.")
    top_high = max((h for _l, h in parsed if h is not None), default=None)
    weeks = round(top_high / 7) if top_high else 0
    span = _NUMBER_WORD_SPANS.get(weeks, f"{top_high} days") if top_high else "several days"
    return (f"Response spread across {span}; the largest share came "
            f"{buckets[largest]['label']} after exposure.")


# "Paid Search / Display" is search OR display -- named that way everywhere a
# client reads it (St. James round 2).
_REFERRAL_DISPLAY_NAMES = {"paid search / display": "Search or display"}


def referral_display_name(source):
    return _REFERRAL_DISPLAY_NAMES.get(str(source or "").strip().lower(), source)


# The referral chart's bars keep the export's own source label (Matt's call,
# St. James review decisions): "Paid search / display" names the source; the
# "search or display" wording is for sentences only.
_REFERRAL_CHART_LABELS = {"paid search / display": "Paid search / display"}


def referral_chart_label(source):
    return _REFERRAL_CHART_LABELS.get(str(source or "").strip().lower(), source)


def search_line(referral):
    """The response narrative's search sentence, as a share -- or None when
    search is under half of the referral share. A share, never a cause: the
    referral cut says how visitors arrived, not what sent them (bank wrap-up
    review, 2026-12-17; it read "TV prompted search")."""
    if not referral or not referral.get("search_prompted") or not referral.get("reliable", True):
        return None
    phrase = referral["search_share_phrase"]
    return f"{phrase[:1].upper() + phrase[1:]} visits with referral data came from search or display."


def response_profile_payload(attribution):
    """`response_profile_facts` with every visitor COUNT removed -- what the
    model sees. The pixel doesn't capture timing/referral for every
    attributed visitor, so a count from these tabs reads as smaller than the
    campaign really was; only shares (and Python's own share phrases) go to
    the narrative."""
    facts = response_profile_facts(attribution)
    recency, referral = facts.get("recency"), facts.get("referral")
    if recency:
        facts["recency"] = {
            "buckets": [{"label": b["label"], "share": b["share"], "share_phrase": b["share_phrase"]}
                        for b in recency["buckets"]],
            "share_within_0_3_days": recency["share_within_0_3_days"],
            "share_within_0_3_days_phrase": share_phrase(recency["share_within_0_3_days"]),
            "reliable": recency["reliable"]}
    if referral:
        facts["referral"] = {
            "sources": [{"source": referral_display_name(s["source"]), "share": s["share"],
                         "share_phrase": s["share_phrase"]} for s in referral["sources"]],
            "direct_share": referral["direct_share"], "reliable": referral["reliable"],
            "search_share": referral["search_share"],
            "search_share_phrase": referral["search_share_phrase"],
            "search_prompted": referral["search_prompted"]}
    facts["coverage_note"] = RECENCY_REFERRAL_FOOTNOTE
    return facts


# "Uneven" is a NAMED, code-level definition (Matt's own instruction) so
# the same threshold governs both the facts payload's own "uneven" flag
# (what the drafting prompt is told it may claim a weekday pattern from)
# and, later, the response_profile slide's own day-of-week table --
# CONDITIONAL, deleted with its header when the week is flat. A day below
# the impression floor is excluded from the max/min comparison entirely --
# a near-zero-volume day's rate is noise (one attributed visit on a
# thousand-impression day can swing a rate wildly), not a real pattern,
# and letting it drive "uneven" would make the flag fire on volume
# starvation rather than a genuine weekday effect.
_DAY_OF_WEEK_UNEVEN_RATIO = 1.5
_DAY_OF_WEEK_MIN_IMPRESSIONS_FLOOR = 1000


# Day of week is read only when every weekday ran at least this many times
# (bank wrap-up review, 2026-12-17): a two-week flight has two Tuesdays, and
# "Tuesday was the best day" from two days is noise.
WEEKDAY_MIN_RUNS = 4


def weekday_runs(attribution, delivery=None):
    """{weekday 0-6: days on air} from the delivery file's daily series (else
    the attribution export's), or None when neither has one."""
    days = [d for d, n in _daily_series(delivery).items() if n] if delivery is not None else []
    if not days:
        days = [_as_day(_get(p, "day")) for p in (getattr(attribution, "daily_trend", None) or [])
                if _get(p, "delivered_impressions")]
        days = [d for d in days if d]
    if not days:
        return None
    runs = {i: 0 for i in range(7)}
    for day in days:
        runs[day.weekday()] += 1
    return runs


def weekday_view(attribution, delivery=None):
    """A copy of `attribution` with its day-of-week rows emptied unless every
    weekday ran at least `WEEKDAY_MIN_RUNS` times, so nothing downstream (the
    slide, the facts, the optimization checks) reads them. With no daily
    series, the on-air weekly buckets stand in: fewer than four is too few.
    Unchanged when the rows pass or there are none."""
    if attribution is None or not getattr(attribution, "by_day_of_week", None):
        return attribution
    runs = weekday_runs(attribution, delivery)
    if runs is not None:
        enough = min(runs.values()) >= WEEKDAY_MIN_RUNS
    else:
        weeks = [p for p in (getattr(attribution, "weekly_trend", None) or [])
                 if _get(p, "delivered_impressions")]
        enough = len(weeks) >= WEEKDAY_MIN_RUNS + 1    # an edge bucket is often a part week
    if enough:
        return attribution
    out = copy.copy(attribution)
    out.by_day_of_week = []
    out.day_of_week_skipped = True
    return out


def day_of_week_facts(attribution):
    """{"days": [{"day", "attributed_rate", "delivered_impressions"}, ...],
    "uneven", "best_day", "worst_day"} from `attribution.by_day_of_week`
    (attribution_import.py's own 2026-09-10 correction -- see that
    module's gotcha 2 for why this is a real weekday aggregate, not a
    trailing window). "uneven" is true when the best/worst day's
    attributed-rate RATIO clears `_DAY_OF_WEEK_UNEVEN_RATIO`, considering
    only days that clear `_DAY_OF_WEEK_MIN_IMPRESSIONS_FLOOR`. None when
    the export has no day_of_week tab, or fewer than two days clear the
    floor (nothing to compare)."""
    rows = attribution.by_day_of_week or []
    eligible = [r for r in rows if r.delivered_impressions >= _DAY_OF_WEEK_MIN_IMPRESSIONS_FLOOR]
    if len(eligible) < 2:
        return None
    best = max(eligible, key=lambda r: r.attributed_rate)
    worst = min(eligible, key=lambda r: r.attributed_rate)
    uneven = bool(worst.attributed_rate) and (best.attributed_rate / worst.attributed_rate
                                              ) >= _DAY_OF_WEEK_UNEVEN_RATIO
    return {
        "days": [{"day": r.label, "attributed_rate": r.attributed_rate,
                  "delivered_impressions": r.delivered_impressions} for r in rows],
        "uneven": uneven,
        # St. James review, 2026-10-09: day of week is a highlight only when
        # best vs. worst clears the report's usual material-swing floor --
        # and never, on its own, a What's Next action.
        "material_swing": bool(worst.attributed_rate) and (
            best.attributed_rate / worst.attributed_rate - 1) >= _OPT_MATERIAL_RELATIVE_DIFF,
        "best_day": {"day": best.label, "attributed_rate": best.attributed_rate},
        "worst_day": {"day": worst.label, "attributed_rate": worst.attributed_rate},
    }


def response_profile_facts(attribution):
    """{"recency", "referral", "day_of_week"} -- the whole report:
    response_profile facts bundle, each key None-when-absent per this
    file's own convention. A single grouped call so `build_facts_payload`
    doesn't need three separate optional keys at its own top level."""
    return {
        "recency": recency_facts(attribution),
        "referral": referral_facts(attribution),
        "day_of_week": day_of_week_facts(attribution),
    }


def data_reconciliation_facts(attribution):
    """[entry, ...] -- one `_reconciliation_entry` per tab that's supposed
    to sum to a headline total: recency/referral (vs. attributed unique
    visitors), page/intent (vs. the same, LOWER-BOUND only -- a visitor
    touching several pages is normal and expected, confirmed to run
    106%-190% on every real fixture on hand, so an upper-bound check there
    would fire on every single report), day of week (vs. delivered
    impressions -- the same sum the classifier itself already relies on to
    confirm a day_of_week tab in attribution_import.py), and each of
    market/creative/audience/zip/channel TWICE (delivered and attributed
    sums, each vs. the matching headline total) -- these five are true
    PARTITIONS of the data (every impression falls into exactly one row),
    confirmed to sum to exactly 100% on every real fixture on hand, so this
    half is a safety net for a genuinely malformed future export more than
    something expected to ever fire in practice. Always returns every
    applicable entry, flagged or not, so `facts["data_reconciliation"]` can
    carry the full picture into the drafting prompt; `reconciliation_
    warnings` below filters to the flagged ones for the rep-facing upload
    warning / Review-before-sending list. A dimension with no rows at all
    contributes no entries (nothing to reconcile)."""
    entries = []
    visitors = attribution.attributed_unique_visitors
    recency = recency_facts(attribution)
    if recency:
        entries.append(_reconciliation_entry("recency", recency["total"], visitors,
                                             "attributed unique visitors"))
    referral = referral_facts(attribution)
    if referral:
        entries.append(_reconciliation_entry("referral", referral["total"], visitors,
                                             "attributed unique visitors"))
        withheld = referral_withheld_message(attribution)
        if withheld:
            entries.append({"tab": "referral source", "n": referral["total"],
                            "expected": visitors, "expected_label": "attributed unique visitors",
                            "ratio": None, "flagged": True, "message": withheld})
    if attribution.by_url:
        entries.append(_reconciliation_entry(
            "page/intent", sum(attribution.by_url.values()), visitors,
            "attributed unique visitors", lower_only=True))
    if attribution.by_day_of_week:
        entries.append(_reconciliation_entry(
            "day of week", sum(r.delivered_impressions for r in attribution.by_day_of_week),
            attribution.delivered_impressions, "delivered impressions"))
    for label, rows in (("market", attribution.by_market), ("creative", attribution.by_creative),
                        ("audience", attribution.by_audience), ("zip", attribution.by_zip),
                        ("channel", attribution.by_channel)):
        if not rows:
            continue
        entries.append(_reconciliation_entry(
            f"{label} (delivered)", sum(r.delivered_impressions for r in rows),
            attribution.delivered_impressions, "delivered impressions"))
        entries.append(_reconciliation_entry(
            f"{label} (attributed)", sum(r.attributed_impressions for r in rows),
            attribution.attributed_impressions, "attributed impressions"))
    return entries


def reconciliation_warnings(entries):
    """The flagged entries' own `message`s, in the order found -- the exact
    list both the upload-time warnings and the Review-before-sending panel
    show, so the two can never disagree about what's flagged."""
    return [e["message"] for e in (entries or []) if e["flagged"]]


# The device tab counts attributed site VISITS by device -- never "attributed
# impressions", which reads as ad delivery (St. James review, 2026-10-09).
DEVICE_STAT_LABEL = "of attributed site visits were on a {device}"


def device_split_facts(attribution):
    """{"device", "share", "count"} for the top device type by ATTRIBUTED
    impressions, from `attribution.by_device` ({device_type: attributed_
    impressions}) -- the one-slide summary's own sidebar second block
    (ATTRIBUTION_REPORT_PLAN.md Phase 6), deliberately generic rather than
    goal-specific (device mix isn't a thing a campaign goal targets). None
    when the export carries no device breakdown at all, or every device's
    count is zero."""
    by_device = attribution.by_device or {}
    total = sum(int(v or 0) for v in by_device.values())
    if not total:
        return None
    top_device, top_count = max(by_device.items(), key=lambda kv: int(kv[1] or 0))
    return {"device": top_device, "share": int(top_count or 0) / total, "count": int(top_count or 0)}


# ---------------------------------------------------------------------------
# OTT Retargeting (Audience Marketplace export) -- a THIRD, separate export
# from a THIRD dashboard (attribution_import.parse_ott_retargeting_export),
# never part of the delivery set. Pure facts derivation only, same reason
# as response_profile above.
# ---------------------------------------------------------------------------

def ott_retargeting_facts(ott, client_name=None):
    """{"impressions", "clicks", "ctr", "actions" (optional), "by_ad_size",
    "creative_groups" (optional), "top_screen", "blended" (optional)} from
    an `attribution_import.OTTRetargetingExport`, or None when no OTT
    retargeting export was uploaded -- mirrors `build_facts_payload`'s own
    "delivery"/"live_sports" None-when-absent convention. "actions" is
    present only when > 0 (the same present-and->0 rule `has_conversions`
    already follows -- Cardinal's own real Actions column is 0, and a
    fact the model could turn into a false claim never enters the
    payload). "creative_groups" is present only when there's more than
    one distinct creative CONCEPT (Cardinal: one creative in five sizes,
    so this key is absent for it) -- the same "shown only when creative
    names differ beyond their size suffix" rule the slide itself follows,
    computed once here rather than re-derived by the drafting prompt.

    **"blended" removed entirely (item 5, 2026-09-22 review, Matt's own
    call): the campaign-to-date/single-period mismatch described above was
    never actually resolvable from the export, and the figure it produced
    was faulty on real reports.** Disabled pending a real fix -- see
    ATTRIBUTION_REPORT_PLAN.md. `_ott_blended_stat`/`BlendedHeader`/
    `BlendedStat` are gone from the slide fill the same way; nothing in
    this payload or the drafting prompt references it any more.

    `client_name` (item 5) cleans each creative group's own display name
    (`clean_creative_name`) the same way `build_facts_payload`'s own
    "creative" section does, so the model sees the identical label the
    deck's own CreativeTable will show.
    """
    if ott is None:
        return None
    facts = {
        "impressions": ott.impressions,
        "clicks": ott.clicks,
        "ctr": ott.ctr,
        "by_ad_size": [{"ad_size": r.ad_size, "label": r.label, "impressions": r.impressions,
                        "clicks": r.clicks, "ctr": r.ctr} for r in ott.by_ad_size],
        "top_screen": [{"screen": s, "clicks": c} for s, c in ott.by_screen] or None,
    }
    if ott.has_actions:
        facts["actions"] = ott.actions
    if len(ott.creative_groups) > 1:
        facts["creative_groups"] = [
            {"name": clean_creative_name(g.base_name, client_name), "impressions": g.impressions,
             "clicks": g.clicks, "ctr": g.ctr}
            for g in ott.creative_groups]
    return facts


# ---------------------------------------------------------------------------
# Optimization engine (attribution-module-framework.md §4-6; ATTRIBUTION_
# REPORT_PLAN.md Phase 6, built after the advertiser spine landed). Pure
# derivation only, same reason as every other *_facts function in this file
# -- no DB, no Streamlit. Deterministic Python identifies candidates; the
# model turns a qualifying one into a thread's own "action" (never a
# parallel list -- see app.build_attr_draft_prompt's own optimization
# rules). Every number here rides the SAME facts-only tracing every other
# section of this payload does (app._attr_payload_numbers walks the whole
# dict); only a key prefixed "_internal" is exempt, matching "zip"."_
# internal_min_share_pct"'s own convention -- an eligibility RULE, never a
# fact about any one candidate.
# ---------------------------------------------------------------------------

OPTIMIZATION_DIMENSIONS = ("zip", "market", "creative", "day_of_week", "publisher")

# Publisher defaults OFF (Matt's ruling, 2026-09-14): the framework's own
# seasonality caveat ("a sports network looks weak until the playoffs
# start") makes a publisher-level cut unreliable enough that a rep should
# turn this on deliberately rather than have it silently recommend against
# a publisher about to turn around. Every other dimension defaults on.
OPTIMIZATION_DIMENSIONS_DEFAULT_ON = frozenset({"zip", "market", "creative", "day_of_week"})

# The material-swing floor, reused verbatim from the threads work's own rule
# (app.py's drafting prompt: "a 5x ZIP, a 2x market gap... are swings; a
# 0.02-point difference never is") -- one definition of "material" across
# this app, not a second one invented for this engine.
_OPT_MATERIAL_RELATIVE_DIFF = 0.20   # >= 20% relative difference on a rate

# A value with fewer delivered impressions than this floor is noise, not a
# finding -- day_of_week_facts's own _DAY_OF_WEEK_MIN_IMPRESSIONS_FLOOR
# idea, generalized across dimensions. Zips run far smaller than days/
# markets/creatives/publishers by nature, so they get their own, lower
# floor (matches ZIP_MIN_SHARE's own real-volume reasoning above).
_OPT_MIN_IMPRESSIONS_FLOOR = {"zip": 200, "market": 1000, "creative": 1000,
                              "day_of_week": 1000, "publisher": 1000}

# A value already running at less than this share of its dimension's own
# peer-average impressions was a MEDIA-BUY choice, not a performance
# result -- MW's "removed Wednesdays" is the reference case (CLAUDE.md).
# An underperforming value this suppressed already is reported as ALREADY
# limited, never re-discovered as a new cut.
_OPT_ALREADY_LIMITED_IMPRESSION_RATIO = 0.5

# Low/Moderate/High cap how many candidates SURFACE, never a target -- a
# flat count cap (day of week maxes at 7 rows, market/creative/publisher
# are typically a handful, so a percentage cap wouldn't mean anything for
# any of them). Zip used to get its own percentage-of-total-rows cap here
# (framework §6's original "10-20% of the zips" design) before round 3
# replaced zip-level optimization with the grouped tier engine below
# (ZIP_GROUP_A/B/REMOVE_MULTIPLE, ZIP_GROUP_MIN_SIZE) -- "zip" no longer
# reaches this function at all (optimization_candidates skips it
# entirely), so the percentage-cap branch and its constants were removed
# as dead code rather than left to rot; see zip_optimization_groups() for
# the dimension's own real cap-equivalent now (the minimum group size).
_OPT_SMALL_DIMENSION_CAP = {"low": 1, "moderate": 2, "high": 3}


def _month_key(d):
    return (d.year, d.month)


def _parse_period_bound(value):
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def evidence_periods(attribution, prior_periods=None):
    """The count of distinct calendar-month periods of evidence behind this
    account -- NWFCU review, 2026-09-17, a real find: the gate used to
    count only PRIOR LOGGED REPORTS (`len(prior_periods) + 1`), so a
    3-month wrap recap -- real monthly data inside ONE export, zero prior
    reports logged -- read as "first report, no optimizations" while
    genuinely carrying 3 months of evidence; the panel itself was already
    offering ZIP cuts built from that same data, contradicting the note.

    Counts the distinct (year, month) pairs in THIS export's own
    `monthly_trend` (each point is one real calendar month), unioned with
    every prior report's own logged period span -- deduplicated, since a
    prior report's period can overlap this export's own months (a monthly
    report re-covering part of a prior wrap's range). `optimization_
    candidates` and the draft prompt's own timing note both call this --
    one function, so neither can disagree with the other about how much
    evidence exists.

    Two real bugs caught testing this fix, both the same shape -- THIS
    export contributing zero when it has no monthly-granularity data of
    its own, undercounting even the pre-fix baseline (which always counted
    "this report" as at least 1) and silently reopening the exact "first
    report, no optimizations" bug this function exists to close, just from
    the other direction:
      1. A flight whose own date-tab classifies as WEEKLY rather than
         monthly (MW's real 6-week flight, `monthly_trend` genuinely
         empty) -- falls back to the one month `flight_start` falls in.
      2. A synthetic export with no flight dates set AT ALL (every
         test_optimization_engine.py fixture) -- `flight_start` is None
         too, so even fallback 1 has nothing to key on. Falls back further
         to a private sentinel that can never collide with a real
         `(year, month)` tuple, so "this report" still counts as its own
         one period regardless.
    """
    months = {_month_key(point.day) for point in (attribution.monthly_trend or [])}
    if not months:
        months.add(_month_key(attribution.flight_start) if attribution.flight_start
                  else ("this-report", None))
    for i, period in enumerate(prior_periods or []):
        start = _parse_period_bound(period.get("period_start"))
        end = _parse_period_bound(period.get("period_end"))
        if not (start and end):
            # A logged prior report whose own dates don't parse is still a
            # real prior report -- the same "at least one period" guarantee
            # as "this report"'s own sentinel above, keyed by position so
            # two unparseable priors don't collapse into a single period.
            months.add(("prior", i))
            continue
        idx = _month_index(start)
        end_idx = _month_index(end)
        while idx <= end_idx:
            year, month0 = divmod(idx - 1, 12)
            months.add((year, month0 + 1))
            idx += 1
    return len(months) or 1


def resolve_open_series(prior_reports, new_period_start, max_gap_months=1):
    """The `series_id` to auto-link a freshly-logged report into -- cross-
    month evidence work, item 2 ("REPORT SERIES link/unlink"). `prior_
    reports` is every report row already logged for this advertiser
    (`db.fetch_attribution_reports`'s own shape, any order); a row with no
    `series_id` (never linked, or deliberately unlinked) contributes no
    evidence to this decision, same as it contributes none to the engine
    itself. `new_period_start` is this report's own `attribution.flight_
    start` (a `date`, not a string) -- None returns None outright, since an
    export with no flight dates has nothing to be adjacent to.

    For each series still in play, take its LATEST linked report's own
    `period_end` and measure the calendar-month gap to `new_period_start`:
    0 means the same month or an overlapping one (a re-pull, or a report
    that starts before the last one technically ended); 1 is the ordinary
    back-to-back monthly gap. A gap outside `[0, max_gap_months]` --
    negative (this period starts BEFORE that series' latest one even
    started, so it isn't a continuation) or a real skip beyond the default
    of one month -- excludes that series; a rep still has the Report
    history tab's own manual link for anything this misses. No series
    survives that test: None, and a fresh, unlinked report is logged (the
    common case for a first report, or a client with no open series).

    A period_end that won't parse doesn't disqualify a series outright --
    the most recent report BY ROW is still a real, ongoing series even if
    its own dates are malformed (evidence_periods' own sentinel-fallback
    reasoning) -- so an unparseable date sorts as "adjacent" via a plain
    row-order fallback instead of being dropped from consideration.

    Ties (two series equally adjacent) go to whichever series' latest
    report was logged most recently (`created_at`) -- the one a rep is
    most likely mid-way through right now.
    """
    if not new_period_start:
        return None
    new_month = _month_index(new_period_start)
    by_series = {}
    for row in prior_reports or []:
        series_id = row.get("series_id")
        if not series_id:
            continue
        headline = (row.get("report_json") or {}).get("headline_facts") or {}
        period_end = _parse_period_bound(headline.get("period_end"))
        created_at = row.get("created_at") or ""
        current = by_series.get(series_id)
        if current is None or (created_at or "") >= (current["created_at"] or ""):
            by_series[series_id] = {"period_end": period_end, "created_at": created_at}
    candidates = []
    for series_id, info in by_series.items():
        if info["period_end"] is None:
            gap = 0  # unparseable date: treat the most-recent row as adjacent
        else:
            gap = new_month - _month_index(info["period_end"])
        if 0 <= gap <= max_gap_months:
            candidates.append((series_id, info))
    if not candidates:
        return None
    candidates.sort(key=lambda kv: kv[1]["created_at"] or "", reverse=True)
    return candidates[0][0]


def momentum_deltas(attribution, series_period_facts):
    """Month-over-month reference facts (cross-month evidence work, item 5)
    -- this period's headline metrics against the single most recent PRIOR
    period in the series (`series_period_facts`, oldest first; the last
    entry is the most recent prior). None -- not a dict of Nones -- when
    there's no prior period to compare against (a standalone report, or
    the first report in a fresh series), so a caller's `if momentum:` is
    the one gate that covers every no-history case at once.

    Flat, self-describing keys (`attributed_rate_now`, never a nested
    `attributed_rate: {"now": ...}`) -- deliberately, so `app._attr_
    payload_numbers`'s own key-name rate/share heuristic (it reads the
    IMMEDIATE dict key at each leaf, which would be the uninformative
    "now"/"then" under a nested shape) still recognizes `attributed_rate_
    now`/`_then` as 0-1 fractions needing the ×100 percentage forms, while
    `attributed_delta_points` (already a point value, not a fraction)
    correctly does NOT get treated as one.

    `attributed_delta_points` (percentage points, since attributed
    rate is already a small percentage where percent-of-percent reads
    oddly) and `attributed_unique_visitors_delta_percent` (a relative percent
    change) are the two the highlight tiles need; both are None when the
    prior period is missing that figure rather than dividing by zero or
    fabricating 0%. This is the data half of the toggle -- the deck-side
    caption itself needs a template round (new token names on the four
    Highlights tiles), not yet built; a rep can be shown this dict today
    even before that lands.
    """
    if not series_period_facts:
        return None
    prior = series_period_facts[-1]
    now_rate, then_rate = attribution.attributed_rate, prior.get("campaign_rate")
    rate_delta = (now_rate - then_rate) * 100 if (now_rate is not None
                                                  and then_rate is not None) else None
    now_visitors = attribution.attributed_unique_visitors
    then_visitors = prior.get("campaign_visitors")
    visitors_delta = (((now_visitors - then_visitors) / then_visitors) * 100
                      if then_visitors else None)
    # "vs May 2026," never a bare "vs last month" -- a rep or a client
    # reading the deck weeks later has no fixed "now" to measure "last"
    # from; the prior period's own real month is the only version that
    # still means the same thing on a later read. `%B %Y`, not `%-m`
    # (POSIX-only, this app runs on Windows) -- same convention `within_
    # flight_trend_facts` already uses.
    prior_start = _parse_period_bound(prior.get("period_start"))
    return {
        "prior_period_start": prior.get("period_start"), "prior_period_end": prior.get("period_end"),
        "prior_month_label": prior_start.strftime("%B %Y") if prior_start else None,
        "attributed_rate_now": now_rate, "attributed_rate_then": then_rate,
        "attributed_delta_points": rate_delta,
        "attributed_unique_visitors_now": now_visitors, "attributed_unique_visitors_then": then_visitors,
        "attributed_unique_visitors_delta_percent": visitors_delta,
    }


def series_trend_facts(attribution, series_period_facts):
    """[{"period_label", "attributed_rate"}, ...] oldest-first, one point
    per PERIOD in the series (this report's own linked chain) rather than
    per WEEK within this one export -- cross-month evidence work, item 5:
    "the trend chart made series-aware instead of just this-export's-own
    weekly data." A rep reporting monthly sees the account's real
    trajectory across every period logged, not just this month's own
    week-by-week wiggle, which for a short flight is often 2-3 points and
    barely a line at all.

    Prefers this reading whenever the series has 2+ periods including the
    current one (real cross-month evidence -- the whole point of this
    work); `_fill_weekly_trend_chart` falls back to `weekly_trend_facts`'s
    own within-export weekly points only when the series doesn't clear
    that bar, so a standalone report keeps exactly its old chart. `period_
    label` reads a period's own `period_start` (month/year, e.g. "6/26")
    -- built manually, never `strftime`'s POSIX-only `%-m` (this app runs
    on Windows) -- falling back to "This period" for the current export
    when its own flight_start is unset (a synthetic/test export).
    """
    if not series_period_facts:
        return None

    def _label(period_start_str, fallback):
        d = _parse_period_bound(period_start_str)
        return f"{d.month}/{str(d.year)[-2:]}" if d else fallback

    points = [{"period_label": _label(pf.get("period_start"), "?"),
              "attributed_rate": pf.get("campaign_rate")}
             for pf in series_period_facts]
    points.append({"period_label": _label(str(attribution.flight_start)
                                          if attribution.flight_start else None, "This period"),
                  "attributed_rate": attribution.attributed_rate})
    return points if len(points) >= 2 else None


def weekly_trend_facts(attribution):
    """[{"week_label", "attributed_rate"}, ...] oldest-first, from
    `attribution.weekly_trend` -- the weekly attributed-rate line chart
    (2026-09-17 follow-up to the NWFCU review: "display a weekly line
    graph of the attributed rate over time"). `week_label` is built
    manually (`month/day`), never `strftime`'s own `%-m`/`%-d` flags --
    those are POSIX-only and this app runs on Windows. None when fewer
    than 2 weeks exist (a single point has no line to draw, matching
    `report_charts.render_line_chart`'s own "nothing to plot" contract).
    """
    points = attribution.weekly_trend or []
    if len(points) < 2:
        return None
    # B7: the export's Monday label is a Sunday-to-Saturday week.
    return [{"week_label": report_wrapup.day_label(
                p.day - timedelta(days=1) if p.day.weekday() == 0 else p.day),
             "attributed_rate": p.attributed_rate}
            for p in points]


# ---------------------------------------------------------------------------
# Flights, the real report period, delivery weeks and trend (St. James
# review, 2026-10-09). The attribution export's week rows are BUCKET labels,
# not run dates: St. James's "7/27" week held one day of delivery (Aug 1) and
# the campaign went dark Aug 15-22 between two flights, none of which the week
# labels show. The delivery file's own flight rows say when the campaign ran;
# its daily series says which days each week bucket actually covered.
# ---------------------------------------------------------------------------

# Attributed visits keep arriving for this many days after an ad, so a week
# that closed fewer days than this before the export was pulled is still
# accruing: its rate will rise, and a drop there is never a decline
# (multi-audience bank review, 2026-11).
ACCRUAL_DAYS = 15


def week_accruing(week_end, exported_on):
    """Whether a week ending `week_end` was still accruing when the export
    was pulled. False when either date is unknown."""
    week_end, exported_on = _as_day(week_end), _as_day(exported_on)
    return bool(week_end and exported_on) and week_end + timedelta(days=ACCRUAL_DAYS) > exported_on


def export_date_facts(attribution, delivery=None):
    """{"exported_on", "label", "accrual_complete", "accruing_weeks",
    "accruing_from", "accruing_to", "data_end", "complete_on",
    "flight_end", "campaign_running"} or None when the export carries no
    date.

    Maturity is measured from the LAST DATA DATE, never the booked flight's
    end (community college review, 2026-11-23: data to Oct 31 pulled Nov 23
    read "still coming in" because the flight was booked to Dec 31). The
    data is mature -- no notice, no "will rise" -- once the pull date is
    ACCRUAL_DAYS past the last data date (`complete_on`, also the re-pull
    date); otherwise only the dates within ACCRUAL_DAYS of the pull are
    flagged. `flight_end`/`campaign_running` say only that the campaign is
    still on air."""
    exported_on = _as_day(getattr(attribution, "exported_on", None))
    if not exported_on:
        return None
    data_start, last_data = (_as_day(d) for d in report_period(attribution, delivery))
    flight_end = booked_beyond_data(attribution, delivery) or last_data
    complete_on = last_data + timedelta(days=ACCRUAL_DAYS) if last_data else None
    accrual_complete = not complete_on or exported_on >= complete_on
    weeks = ([] if accrual_complete else
             [w for w in delivery_weeks(attribution, delivery) if w.get("accruing")])
    # Every DATE within ACCRUAL_DAYS of the export, not just whole weeks:
    # An auto group's report (exported Nov 5) said "the weeks from Oct 19-25"
    # when Oct 21-31 was still arriving (2026-11).
    window_start = exported_on - timedelta(days=ACCRUAL_DAYS)
    accruing_from = (max(d for d in (data_start, window_start) if d)
                     if last_data and not accrual_complete else None)
    if accruing_from and last_data and accruing_from > last_data:
        accruing_from = None
    return {"exported_on": exported_on, "label": _long_date(exported_on),
            "accrual_complete": accrual_complete,
            "accruing_weeks": [w["label"] for w in weeks],
            "accruing_from": accruing_from, "accruing_to": last_data if accruing_from else None,
            "data_end": last_data, "complete_on": complete_on,
            "flight_end": flight_end,
            "campaign_running": bool(flight_end and flight_end > exported_on)}


def _day_span_label(start, end):
    """"Oct 21–31", "Oct 21 – Nov 4", "Oct 31"."""
    if start == end:
        return f"{start.strftime('%b')} {start.day}"
    if (start.year, start.month) == (end.year, end.month):
        return f"{start.strftime('%b')} {start.day}\u2013{end.day}"
    return f"{start.strftime('%b')} {start.day} \u2013 {end.strftime('%b')} {end.day}"


def export_date_note(facts):
    """The recap's line under the cards."""
    if not facts:
        return None
    note = f"Data as of {facts['label']}."
    start, end = facts.get("accruing_from"), facts.get("accruing_to")
    if start and end:
        same_month = (start.year, start.month) == (end.year, end.month)
        tail = (f", so late-{start.strftime('%B')} figures will rise" if same_month and start.day >= 16
                else ", so figures for those dates will rise")
        return note + (f" Visits from {_day_span_label(start, end)} are still arriving (attributed "
                       f"visits keep coming in for {ACCRUAL_DAYS} days after an ad){tail}.")
    if facts["accruing_weeks"]:
        weeks = facts["accruing_weeks"]
        note += (f" Visits for {'the week of ' + weeks[0] if len(weeks) == 1 else 'the weeks from ' + weeks[0]}"
                 f" are still arriving (attributed visits keep coming in for {ACCRUAL_DAYS} days "
                 f"after an ad).")
    return note


def export_date_warning(facts):
    """A rep-facing sentence when the export was pulled too early to be
    final, else None. The re-pull date is the last data date plus
    ACCRUAL_DAYS -- never the booked flight's end."""
    if not facts or facts["accrual_complete"]:
        return None
    return (f"This export was pulled {facts['label']}, before every visit is in: attributed visits "
            f"keep arriving for {ACCRUAL_DAYS} days after an ad, and the data runs to "
            f"{_long_date(facts['data_end'])}. The latest weeks will rise; re-pull on or after "
            f"{_long_date(facts['complete_on'])} for final figures. The report says so, and never "
            f"calls a drop in those weeks a decline.")


def _long_date(day):
    return f"{day.strftime('%b')} {day.day}, {day.year}" if day else ""


# "Rises for 3 or more weeks in a row" -- three week-over-week increases among
# on-air weeks (a dark week neither breaks nor extends a run).
TREND_MIN_CONSECUTIVE_RISES = 3


def _as_day(value):
    if value is None:
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _get(obj, name, default=None):
    """Attribute or key -- a fresh parse carries dataclasses, a rehydrated
    stored report carries plain dicts."""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _short_day(d):
    return f"{d.strftime('%b')} {d.day}"


def span_label(start, end):
    """"Aug 1-14" / "Aug 23-Sep 5" / "Aug 1" with an en dash -- a date range
    as a client reads it, never zero-padded, never the year (the caller adds
    one where the slide needs it)."""
    if start == end:
        return _short_day(start)
    if (start.year, start.month) == (end.year, end.month):
        return f"{_short_day(start)}–{end.day}"
    return f"{_short_day(start)}–{_short_day(end)}"


def campaign_flights(delivery):
    """The delivery file's merged on-air runs (`attribution_import.merge_
    flights`), dates normalized for a rehydrated stored report too. [] with
    no delivery file or no flight tab."""
    out = []
    for f in (_get(delivery, "flights") or []) if delivery is not None else []:
        start, end = _as_day(_get(f, "start")), _as_day(_get(f, "end"))
        if start and end:
            out.append({"start": start, "end": end,
                        "impressions": int(_get(f, "impressions") or 0),
                        "uniques": int(_get(f, "uniques") or 0),
                        "booked": int(_get(f, "booked") or 0),
                        "frequency": _get(f, "frequency")})
    return sorted(out, key=lambda f: f["start"])


def dark_gaps(flights):
    """[(first_dark_day, last_dark_day)] between consecutive flights."""
    return [(a["end"] + timedelta(days=1), b["start"] - timedelta(days=1))
            for a, b in zip(flights, flights[1:]) if (b["start"] - a["end"]).days > 1]


def data_end(attribution, delivery=None):
    """The last day the report has data for: the delivery file's last day
    with impressions, else the end of the export's last week, else None."""
    daily = [d for d, c in _daily_series(delivery).items() if c > 0]
    if daily:
        return max(daily)
    weeks = [_as_day(_get(p, "day")) for p in (getattr(attribution, "weekly_trend", None) or [])]
    weeks = [w for w in weeks if w]
    return max(weeks) + timedelta(days=6) if weeks else None


def data_flights(attribution, delivery=None):
    """The delivery file's flights cut at data_end -- the period the report
    covers, not the booked flight (multi-audience bank review, 2026-11: a
    flight booked to Nov 22 read "Sep 15 – Nov 22" on data through Oct 31)."""
    flights = campaign_flights(delivery)
    end = data_end(attribution, delivery)
    if not end:
        return flights
    return [{**f, "end": min(f["end"], end)} for f in flights if f["start"] <= end]


def booked_beyond_data(attribution, delivery=None):
    """The booked flight's last day when it runs past the data, else None."""
    flights = campaign_flights(delivery)
    end = data_end(attribution, delivery)
    if flights and end and flights[-1]["end"] > end:
        return flights[-1]["end"]
    return None


def report_period(attribution, delivery=None):
    """(start, end) the report covers: the delivery file's flights up to the
    last day with data (data_flights), else the export's own span."""
    flights = data_flights(attribution, delivery)
    if flights:
        return flights[0]["start"], flights[-1]["end"]
    return attribution.flight_start, attribution.flight_end


def report_period_label(attribution, delivery=None):
    """The recap's Report period value. With flights: each run, joined --
    "Aug 1–14 · Aug 23–Sep 5, 2026" -- so a dark gap is visible
    between them, each cut at the last day with data. Without:
    `_date_range_label` over the export's own span."""
    flights = data_flights(attribution, delivery)
    if not flights:
        return _date_range_label(attribution.flight_start, attribution.flight_end)
    if len(flights) == 1:
        return _date_range_label(flights[0]["start"], flights[0]["end"])
    years = {f["start"].year for f in flights} | {f["end"].year for f in flights}
    if len(years) == 1:
        return " · ".join(span_label(f["start"], f["end"]) for f in flights) + \
            f", {flights[-1]['end'].year}"
    return " · ".join(f"{span_label(f['start'], f['end'])}, {f['end'].year}" for f in flights)


def dark_gap_note(delivery):
    """"Dark Aug 15–22" (every gap, joined), or None with no gap."""
    gaps = dark_gaps(campaign_flights(delivery))
    if not gaps:
        return None
    return "Dark " + ", ".join(span_label(a, b) for a, b in gaps)


def _daily_series(delivery):
    out = {}
    for item in (_get(delivery, "daily_delivery") or []) if delivery is not None else []:
        day, count = (item[0], item[1]) if isinstance(item, (list, tuple)) else (
            _get(item, "day"), _get(item, "delivered_impressions"))
        day = _as_day(day)
        if day:
            out[day] = out.get(day, 0) + int(count or 0)
    return out


def _week_offset(points, daily):
    """How many days the export's week label sits after the first day its
    bucket covers -- found by matching each week's delivered impressions to
    the delivery file's daily series (St. James: label "8/3" = Aug 2-8, so
    -1). 0 (the label IS the first day) when there's no daily series or no
    offset reconciles."""
    if not points:
        return 0
    if not daily:
        # B7 (wrap-up bank review, 2026-11-30): with nothing to reconcile
        # against, a Monday label is the export's own Sunday-to-Saturday
        # week, so the bucket starts the day before.
        days = [_as_day(_get(p, "day")) for p in points]
        return -1 if days and all(d is not None and d.weekday() == 0 for d in days) else 0
    best, best_err = 0, None
    total = sum(int(_get(p, "delivered_impressions") or 0) for p in points) or 1
    for offset in range(-6, 7):
        err = 0
        for p in points:
            day = _as_day(_get(p, "day"))
            start = day + timedelta(days=offset)
            err += abs(int(_get(p, "delivered_impressions") or 0) -
                       sum(daily.get(start + timedelta(days=i), 0) for i in range(7)))
        if best_err is None or err < best_err:
            best, best_err = offset, err
    return best if best_err is not None and best_err <= total * 0.005 else 0


def _fold_single_day_tails(weeks):
    """A week bucket holding ONE on-air day that directly follows another
    on-air week (a flight ending on a Sunday leaves its last day in a bucket
    of its own) is added to the week before it: one day's rate is noise, in
    every chart (bank wrap-up review, 2026-12-17). The folded week keeps its
    own bucket start, so the weeks after it are placed as before."""
    out = []
    for w in weeks:
        prev = out[-1] if out else None
        if (prev is not None and w["start"] == w["end"]
                and w["start"] == prev["end"] + timedelta(days=1)):
            prev["delivered"] = int(prev["delivered"] or 0) + int(w["delivered"] or 0)
            prev["attributed"] = int(prev["attributed"] or 0) + int(w["attributed"] or 0)
            if prev["delivered"]:
                prev["attributed_rate"] = prev["attributed"] / prev["delivered"]
            prev["accruing"] = bool(prev.get("accruing") or w.get("accruing"))
            prev["end"] = w["end"]
            prev["label"] = span_label(prev["start"], prev["end"])
            prev["tail_bucket_start"] = w["bucket_start"]
            continue
        out.append(w)
    return out


def delivery_weeks(attribution, delivery=None):
    """[{"start", "end", "label", "dark", "delivered", "attributed",
    "attributed_rate"}] oldest-first -- one per weekly attribution bucket,
    labeled with the days it actually delivered on ("Aug 2–8", "Aug 1"),
    plus a `dark: True` entry for every week the campaign was off air
    between two buckets. [] with no weekly tab."""
    points = sorted((p for p in (attribution.weekly_trend or []) if _as_day(_get(p, "day"))),
                    key=lambda p: _as_day(_get(p, "day")))
    if not points:
        return []
    daily = _daily_series(delivery)
    flights = campaign_flights(delivery)
    offset = _week_offset(points, daily)
    weeks = []
    for p in points:
        start = _as_day(_get(p, "day")) + timedelta(days=offset)
        end = start + timedelta(days=6)
        on_air = sorted(d for d, c in daily.items() if start <= d <= end and c > 0)
        if on_air:
            first, last = on_air[0], on_air[-1]
        else:
            first, last = start, end
            for f in flights:
                if f["start"] <= end and f["end"] >= start:
                    first, last = max(start, f["start"]), min(end, f["end"])
                    break
        delivered = int(_get(p, "delivered_impressions") or 0)
        attributed = int(_get(p, "attributed_impressions") or 0)
        weeks.append({"start": first, "end": last, "bucket_start": start,
                      "label": span_label(first, last), "dark": False,
                      "accruing": week_accruing(end, getattr(attribution, "exported_on", None)),
                      "delivered": delivered, "attributed": attributed,
                      "attributed_rate": _get(p, "attributed_rate") or (
                          attributed / delivered if delivered else 0.0)})
    weeks = _fold_single_day_tails(weeks)
    out = []
    gaps = dark_gaps(flights)
    for prev, cur in zip([None] + weeks, weeks):
        if prev is not None:
            gap_weeks = round((cur["bucket_start"]
                               - prev.get("tail_bucket_start", prev["bucket_start"])).days / 7)
            dark = []
            for k in range(1, gap_weeks):
                d_start = prev.get("tail_bucket_start", prev["bucket_start"]) + timedelta(days=7 * k)
                dark.append([d_start, d_start + timedelta(days=6)])
            # The dark entries carry the campaign's ACTUAL off-air dates
            # (St. James round 2: "Aug 15-22", not the bucket's "Aug 16-22"):
            # the first starts the day after the last on-air day, the last
            # ends the day before delivery resumes.
            gap = next((g for g in gaps if dark and g[0] <= dark[-1][1] and g[1] >= dark[0][0]),
                       None)
            if dark and gap:
                dark[0][0], dark[-1][1] = gap[0], gap[1]
            for d_start, d_end in dark:
                out.append({"start": d_start, "end": d_end, "bucket_start": d_start,
                            "label": span_label(d_start, d_end), "dark": True,
                            "delivered": 0, "attributed": 0, "attributed_rate": None})
        out.append(cur)
    return out


def flight_rates(attribution, delivery=None):
    """[{"label", "start", "end", "impressions", "households", "frequency",
    "booked", "attributed", "attributed_rate"}] -- one per flight, with each
    flight's attributed rate built from the delivery weeks that fall inside
    it. Only meaningful with 2+ flights; [] otherwise. A week is assigned to
    the flight holding its first on-air day."""
    flights = campaign_flights(delivery)
    if len(flights) < 2:
        return []
    weeks = [w for w in delivery_weeks(attribution, delivery) if not w["dark"]]
    out = []
    for n, f in enumerate(flights, 1):
        inside = [w for w in weeks if f["start"] <= w["start"] <= f["end"]]
        delivered = sum(w["delivered"] for w in inside)
        attributed = sum(w["attributed"] for w in inside)
        out.append({"label": f"Flight {n}", "dates": span_label(f["start"], f["end"]),
                    "start": f["start"], "end": f["end"],
                    "impressions": f["impressions"] or delivered,
                    "households": f["uniques"] or None,
                    "frequency": f["frequency"],
                    "booked": f["booked"] or None,
                    "attributed": attributed,
                    "attributed_rate": (attributed / delivered) if delivered else None})
    return out


def trend_facts(attribution, delivery=None):
    """The campaign's within-flight trend, decided by Python. None with no
    weekly tab. Otherwise {"weeks", "flights", "consecutive_rises",
    "rising_from_label", "rising_to_label", "rising_to_rate",
    "flight_swing", "qualifies", "reasons", "dark_gaps"}.

    It QUALIFIES as a highlight thread when either the on-air weekly rate
    rose `TREND_MIN_CONSECUTIVE_RISES`+ weeks in a row, or (2+ flights) the
    last flight's rate differs from the first's by the material-swing floor
    (`_OPT_MATERIAL_RELATIVE_DIFF`) -- the same floor every other comparison
    in this report uses. `flight_swing["multiple"]` (last / first) is a
    Python-computed figure the narrative may quote."""
    weeks = delivery_weeks(attribution, delivery)
    if not weeks:
        return None
    # A still-accruing week's rate is incomplete: it neither extends a rise
    # nor counts as a fall.
    on_air = [w for w in weeks if not w["dark"] and w["attributed_rate"] is not None
              and not w.get("accruing")]
    best_run, run, run_start = 0, 0, 0
    best_span = (None, None)
    for i in range(1, len(on_air)):
        if on_air[i]["attributed_rate"] > on_air[i - 1]["attributed_rate"]:
            if run == 0:
                run_start = i - 1
            run += 1
            if run > best_run:
                best_run, best_span = run, (run_start, i)
        else:
            run = 0
    flights = flight_rates(attribution, delivery)
    swing = None
    rated = [f for f in flights if f["attributed_rate"]]
    if len(rated) >= 2:
        first, last = rated[0]["attributed_rate"], rated[-1]["attributed_rate"]
        rel = (last - first) / first if first else None
        swing = {"first_label": rated[0]["label"], "last_label": rated[-1]["label"],
                 "first_rate": first, "last_rate": last,
                 "multiple": round(last / first, 1) if first else None,
                 "direction": "up" if last > first else "down",
                 "material": rel is not None and abs(rel) >= _OPT_MATERIAL_RELATIVE_DIFF}
        # A last flight still accruing hasn't finished falling or rising: a
        # drop there is never a material swing.
        last_end = _as_day(rated[-1].get("end"))
        if swing["direction"] == "down" and week_accruing(
                last_end, getattr(attribution, "exported_on", None)):
            swing["material"] = False
            swing["accruing"] = True
    restarts = flight_restarts(attribution, delivery)
    reasons = []
    if best_run >= TREND_MIN_CONSECUTIVE_RISES:
        reasons.append("rising_weeks")
    if swing and swing["material"]:
        reasons.append("flight_swing")
    lo, hi = best_span
    # B1 (wrap-up bank review, 2026-11-30): the peak is read over EVERY
    # mature on-air week -- never the end of the longest rise -- and "the
    # last week on air" is only ever the final on-air week.
    peak_i = (max(range(len(on_air)), key=lambda i: on_air[i]["attributed_rate"])
              if on_air else None)
    all_on_air = [w for w in weeks if not w["dark"]]
    peak_week = on_air[peak_i] if peak_i is not None else None
    return {
        "weeks": [{"label": w["label"], "dark": w["dark"],
                   "attributed_rate": w["attributed_rate"],
                   "still_accruing": bool(w.get("accruing"))} for w in weeks],
        "peak_label": peak_week["label"] if peak_week else None,
        "peak_rate": peak_week["attributed_rate"] if peak_week else None,
        "peak_week_number": (all_on_air.index(peak_week) + 1) if peak_week else None,
        "on_air_weeks": len(all_on_air),
        "peak_is_last_week_on_air": bool(peak_week) and peak_week is all_on_air[-1],
        "last_week_on_air_label": all_on_air[-1]["label"] if all_on_air else None,
        "flights": [{k: f[k] for k in ("label", "dates", "impressions", "households",
                                       "frequency", "attributed_rate")} for f in flights],
        "consecutive_rises": best_run,
        "rising_from_label": on_air[lo]["label"] if lo is not None else None,
        "rising_to_label": on_air[hi]["label"] if hi is not None else None,
        "rising_from_rate": on_air[lo]["attributed_rate"] if lo is not None else None,
        "rising_to_rate": on_air[hi]["attributed_rate"] if hi is not None else None,
        "flight_swing": swing,
        "qualifies": bool(reasons),
        "reasons": reasons,
        # The breaks are a fact to narrate only on evidence (flight_restarts).
        "restarts": [{"flight": r["flight"], "dates": r["dates"],
                      "first_week_rate": round(r["first_week_rate"], 4),
                      "prior_last_full_week_rate": round(r["prior_week_rate"], 4)}
                     for r in restarts],
        "restart_evidence": len(restarts) >= RESTART_MIN_FLIGHTS,
        "dark_gaps": ([span_label(a, b) for a, b in dark_gaps(campaign_flights(delivery))]
                      if len(restarts) >= RESTART_MIN_FLIGHTS else []),
    }


_NUMBER_WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight",
                 9: "nine", 10: "ten"}


def trend_sentence(trend):
    """One Python-written sentence stating the trend, or None when it doesn't
    qualify -- what leads the one-sheet's bottom line and fills an inserted
    trend thread. At most one percentage (the percent-discipline rule): the
    flight comparison is stated as a multiple."""
    if not trend or not trend.get("qualifies"):
        return None
    flights = flight_trend(trend)
    if flights:
        return flight_trend_sentence(flights)
    swing = trend.get("flight_swing") or {}
    rises = trend.get("consecutive_rises") or 0
    parts = []
    if "rising_weeks" in trend["reasons"]:
        n = _NUMBER_WORDS.get(rises, str(rises))
        if trend.get("peak_label") and trend["peak_label"] != trend.get("rising_to_label"):
            # The rise ended before the peak (B1): name the peak, read over
            # every mature week.
            parts.append(f"the attributed rate rose {n} weeks in a row and peaked in the week of "
                         f"{trend['peak_label']} ({_pct(trend['peak_rate'])})")
        else:
            parts.append(f"the attributed rate rose {n} weeks in a row, to "
                         f"{_pct(trend['rising_to_rate'])}")
    if "flight_swing" in trend["reasons"] and swing.get("multiple"):
        if swing["direction"] == "up":
            parts.append(f"{swing['last_label'].lower()} ran at {swing['multiple']:.1f}x "
                         f"{swing['first_label'].lower()}'s rate")
        else:
            parts.append(f"{swing['last_label'].lower()} ran below {swing['first_label'].lower()}'s "
                         f"rate")
    if not parts:
        return None
    lead = ("Response built the longer the campaign ran" if swing.get("direction", "up") == "up"
            or "rising_weeks" in trend["reasons"] else "Response eased across the campaign")
    body = ", and ".join(parts)
    return f"{lead}: {body}."


# A campaign that ran in three or more flights is read by flight (bank
# wrap-up review, 2026-12-17): "rose four weeks in a row" and "over five
# weeks" count weeks on either side of the breaks as one run. Two flights
# keep the weekly reading (St. James, 2026-10-09).
FLIGHT_TREND_MIN_FLIGHTS = 3


def flight_trend(trend):
    """[{"dates"/"label", "attributed_rate"}] when the trend reads by flight
    (three or more flights, each with a rate), else None."""
    flights = [f for f in (trend or {}).get("flights") or []
               if f.get("attributed_rate") is not None]
    return flights if len(flights) >= FLIGHT_TREND_MIN_FLIGHTS else None


def flight_trend_sentence(flights):
    """"The attributed rate was 0.54% in the first flight, then 1.02%, 1.24%
    and 0.91% in the flights that followed." -- each flight's own rate."""
    rates = [_pct(f["attributed_rate"]) for f in flights]
    first, rest = flights[0]["attributed_rate"], [f["attributed_rate"] for f in flights[1:]]
    if all(r > first for r in rest):
        return (f"The attributed rate was {rates[0]} in the first flight, then "
                f"{_join_words(rates[1:])} in the flights that followed.")
    if all(r < first for r in rest):
        return (f"The attributed rate was highest in the first flight, at {rates[0]}, then "
                f"{_join_words(rates[1:])}.")
    return f"The attributed rate by flight was {_join_words(rates)}."


def flight_trend_meaning(flights):
    best = max(flights, key=lambda f: f["attributed_rate"])
    return (f"The {best.get('dates') or best.get('label')} flight was the strongest, at "
            f"{_pct(best['attributed_rate'])}.")


def flight_trend_head(flights):
    first, rest = flights[0]["attributed_rate"], [f["attributed_rate"] for f in flights[1:]]
    if all(r > first for r in rest):
        return "Response Stepped Up After the First Flight"
    if all(r < first for r in rest):
        return "Response Was Strongest in the First Flight"
    return "Response Varied by Flight"


def trend_thread(trend):
    """A Python-built thread for a qualifying trend the draft didn't cover --
    the trend is always a highlight when it qualifies. `protected` keeps
    `distribute_threads`' cap from trimming it."""
    sentence = trend_sentence(trend)
    if not sentence:
        return None
    flights = flight_trend(trend)
    if flights:
        return {"head": flight_trend_head(flights), "anchor": "signal", "goal_ref": None,
                "protected": True, "finding": sentence, "meaning": flight_trend_meaning(flights),
                "action": None, "action_tier": 1}
    rising = "rising_weeks" in trend["reasons"] or (
        (trend.get("flight_swing") or {}).get("direction") == "up")
    finding = sentence[0].upper() + sentence[1:]
    return {
        "head": "Response Built Week Over Week" if rising else "Response Eased Over the Flight",
        "anchor": "signal", "goal_ref": None, "protected": True,
        "finding": finding,
        # A specific, never a restatement of the head (St. James round 2).
        "meaning": peak_meaning(trend) if rising else (
            f"{(trend.get('flight_swing') or {}).get('last_label', 'The later flight')} "
            f"ran softer than the first; worth watching going into the next flight."),
        "action": None, "action_tier": 1,
    }


def trend_takeaway_head(trend):
    """The trend takeaway's heading when the peak came before the last week
    on air: the rise, which is what the line under it leads with."""
    flights = flight_trend(trend)
    if flights:
        return flight_trend_head(flights)
    number = trend.get("peak_week_number") or 0
    if number > 1:
        return f"Response Built Over {_NUMBER_WORDS.get(number, str(number)).capitalize()} Weeks"
    return "Response Peaked Early"


def peak_meaning(trend):
    """The rising trend's takeaway, true to where the peak fell (B1): "the
    last week on air" only when the peak WAS the final on-air week."""
    flights = flight_trend(trend)
    if flights:
        return flight_trend_meaning(flights)
    swing = trend.get("flight_swing") or {}
    label, number = trend.get("peak_label"), trend.get("peak_week_number")
    if label and trend.get("peak_is_last_week_on_air"):
        return (f"Response peaked in the last week on air ({label}), so the next flight starts "
                f"from a stronger base.")
    if label and number:
        # Rise first, with its figures; then the easing (follow-ups,
        # 2026-12-01). Never an unanchored negative.
        word = _NUMBER_WORDS.get(number, str(number))
        on_air = [w for w in trend.get("weeks") or [] if not w.get("dark")]
        first = on_air[0]["attributed_rate"] if on_air else None
        text = (f"The weekly attributed rate climbed from {_pct(first)} to "
                f"{_pct(trend['peak_rate'])} over {word} weeks"
                if first is not None and number > 1 and first < trend["peak_rate"] else
                f"The weekly attributed rate peaked at {_pct(trend['peak_rate'])} in week {word} "
                f"({label})")
        later = [w for w in on_air[number:] if not w.get("still_accruing")]
        if later and later[-1]["attributed_rate"] < trend["peak_rate"]:
            n = len(later)
            # The easing is told by when it came, never by a delivery or
            # pacing change beside it (pacing is not a cause, 2026-12-03).
            text += (f", then eased over the following "
                     f"{'week' if n == 1 else _NUMBER_WORDS.get(n, str(n)) + ' weeks'}")
        return text + "."
    if swing.get("direction") == "up":
        return (f"{swing.get('last_label', 'The later flight')} outperformed the first, so the "
                f"next flight starts from a stronger base.")
    return None


_PEAK_WORD_RE = re.compile(r"\b(peak(?:ed|s)?|highest|best week|strongest week)\b", re.I)
_EVERY_WEEK_RE = re.compile(r"\b(rose|rising|climbed|climbing|grew|growing|built|building|increased)"
                            r"\b[^.]*\b(each|every)\b( of the)?( first| last)?( single)?( \w+)? "
                            r"weeks?\b|\b(each|every) week\b[^.]*\b(rose|climbed|grew|increased)"
                            r"\b|\bweek after week\b", re.I)
_LAST_WEEK_RE = re.compile(r"\b(last|final) week (?:on air|of the flight|of the campaign)\b",
                           re.I)


def peak_claim_violation(text, trend):
    """B1's check on a drafted sentence: one that puts the peak in "the last
    week on air" when the peak was earlier, or names a week as the peak that
    isn't the computed peak. None when the sentence is fine."""
    if not text or not trend or not trend.get("peak_label"):
        return None
    if _EVERY_WEEK_RE.search(text) and (trend.get("peak_week_number") or 0) - 1 > (
            trend.get("consecutive_rises") or 0):
        return (f"says the rate rose every week; it rose {trend.get('consecutive_rises') or 0} "
                f"weeks in a row and dipped before the {trend['peak_label']} peak")
    if not _PEAK_WORD_RE.search(text):
        return None
    if _LAST_WEEK_RE.search(text) and not trend.get("peak_is_last_week_on_air"):
        return (f"puts the peak in the last week on air; the peak was the week of "
                f"{trend['peak_label']}")
    named = [w["label"] for w in trend.get("weeks") or []
             if w.get("label") and w["label"] in text and not w.get("dark")]
    if named and trend["peak_label"] not in named:
        return f"names {named[0]} as the peak; the peak was the week of {trend['peak_label']}"
    return None


# Flight continuity is recommended on evidence, never from the schedule alone
# (Matt, 2026-12-17). The evidence: a flight whose first week ran at
# RESTART_MAX_RATIO or less of the prior flight's last full week, in at
# least RESTART_MIN_FLIGHTS flights. Without it the report says nothing about
# the time between flights.
RESTART_MAX_RATIO = 0.75
RESTART_MIN_FLIGHTS = 2
RESTART_FULL_WEEK_DAYS = 6      # a "full" week ran at least this many days
RESTART_FIRST_WEEK_DAYS = 4     # a first week shorter than this is too thin to read


def flight_restarts(attribution, delivery=None):
    """[{"flight", "dates", "first_week_rate", "prior_week_rate", "ratio"}]
    -- every flight after the first whose first week back ran at
    `RESTART_MAX_RATIO` or less of the prior flight's last full week. A
    first week still accruing visits, or under four days long, is not read;
    a prior flight with no full week gives nothing to compare."""
    flights = campaign_flights(delivery)
    if len(flights) < 2:
        return []
    weeks = [w for w in delivery_weeks(attribution, delivery)
             if not w["dark"] and w.get("attributed_rate") is not None and w.get("delivered")]

    def days(w):
        return (w["end"] - w["start"]).days + 1
    by_flight = [[w for w in weeks if f["start"] <= w["start"] <= f["end"]] for f in flights]
    out = []
    for n in range(1, len(flights)):
        mine, before = by_flight[n], by_flight[n - 1]
        full = [w for w in before if days(w) >= RESTART_FULL_WEEK_DAYS and not w.get("accruing")]
        if not mine or not full:
            continue
        first, prior = mine[0], full[-1]
        if first.get("accruing") or days(first) < RESTART_FIRST_WEEK_DAYS or not prior["attributed_rate"]:
            continue
        ratio = first["attributed_rate"] / prior["attributed_rate"]
        if ratio <= RESTART_MAX_RATIO:
            out.append({"flight": n + 1, "dates": span_label(flights[n]["start"], flights[n]["end"]),
                        "first_week_rate": first["attributed_rate"],
                        "prior_week_rate": prior["attributed_rate"], "ratio": ratio})
    return out


def continuity_action(trend):
    """The "run the flights back to back" What's Next item, or None. Only on
    evidence (`trend["restart_evidence"]`: two or more flights restarted at
    three-quarters or less of where the last one left off); never from the
    schedule alone."""
    restarts = (trend or {}).get("restarts") or []
    if not (trend or {}).get("restart_evidence"):
        return None
    n = _NUMBER_WORDS.get(len(restarts), str(len(restarts)))
    return (f"Run the next flights back to back: in {n} flights the first week back ran at "
            f"three-quarters or less of the rate in the last full week before the break.")


_CREATIVE_CODE_TOKEN_RE = re.compile(r"^[A-Z]{2,}\d{3,}\w*$")


def creative_short_name(name):
    """"TSJV26302 TSJ Anniversary 30" -> "TSJ Anniversary 30": a leading
    trafficking code dropped when words remain after it."""
    tokens = str(name or "").split()
    if len(tokens) > 1 and _CREATIVE_CODE_TOKEN_RE.match(tokens[0]):
        tokens = tokens[1:]
    return " ".join(tokens) or str(name or "")


_SPOT_LENGTHS = {"6", "10", "15", "20", "30", "45", "60", "90", "120"}
_REVISION_TOKENS = {"rev", "final", "new", "edit", "v1", "v2", "v3", "hd", "sd"}


# Underscore-separated trafficking fields that describe the FILE, not the
# spot -- "Generic_26Fall Registration_30 Sec_ENGLISH (1)" is the "Fall
# Registration" spot (community college review, 2026-11-23). The first field
# is the spot's own name; a later field matching this is dropped.
_CREATIVE_META_FIELD_RE = re.compile(
    r"^(?:generic|broadcast|cc|hd|sd|final|rev\w*|v\d+|english|spanish|eng|spa|"
    r"fall|spring|summer|winter|holiday|\(\d+\))(?:\s*\(\d+\))?$", re.IGNORECASE)
_CREATIVE_LENGTH_FIELD_RE = re.compile(r"^:?(\d+)\s*(?:s|sec|secs|second|seconds)\.?$",
                                       re.IGNORECASE)


def _creative_core(name, client_name=None):
    """(words, spot length or None): a creative's own name with the file's
    trafficking fields and tags removed -- a leading "Generic" field, later
    season/language/format fields, a "30 Seconds" field (kept as the length),
    a leading take number ("03"), a year glued to a word ("26Fall"), and a
    trailing "CC" or "(1)"."""
    text = clean_creative_name(name, client_name)
    fields = [f.strip() for f in text.split("_") if f.strip()]
    length, kept = None, []
    for i, field in enumerate(fields):
        m = _CREATIVE_LENGTH_FIELD_RE.match(field)
        if m and m.group(1) in _SPOT_LENGTHS:
            length = ":" + m.group(1)
            continue
        if (i > 0 or len(fields) > 1 and field.lower() == "generic") and \
                _CREATIVE_META_FIELD_RE.match(field):
            continue
        kept.append(field)
    words = " ".join(kept or fields[:1]).split()
    words = [re.sub(r"^\d{2}(?=[A-Za-z]{3,}$)", "", w) for w in words]
    words = [w for w in words if w]
    while len(words) > 1 and re.fullmatch(r"\d{1,2}", words[0]):
        words = words[1:]
    while len(words) > 1 and re.fullmatch(r"cc|\(\d+\)|broadcast", words[-1], re.IGNORECASE):
        words = words[:-1]
    return words, length


def plain_creative_name(name, client_name=None):
    """A creative as a table names it -- "Bright Scholarship", "Owl Stories
    Ana Ruiz" -- no "the", no spot length, no trafficking code; falls
    back to `clean_creative_name` when only a code is left."""
    human = humanize_creative_name(name, client_name)
    if not human:
        return clean_creative_name(name, client_name)
    human = re.sub(r"^the\s+", "", human)
    return re.sub(r"\s+:\d+$", "", human)


def humanize_creative_name(name, client_name=None):
    """"TSJV26302 TSJ Anniversary 30" -> "the Anniversary :30" (St. James
    follow-ups): the trafficking code, an advertiser abbreviation and a
    revision tag dropped, a trailing spot length written as ":30". None
    when nothing but a code is left ("TSJV26301_Rev") -- the caller names
    that one ("the main spot") or the rep does, under "Creative names".
    File fields are dropped first (`_creative_core`)."""
    words, field_length = _creative_core(name, client_name)
    if words and _CREATIVE_CODE_TOKEN_RE.match(words[0]):
        words = words[1:]
    while words and words[-1].lower() in _REVISION_TOKENS:
        words = words[:-1]
    if len(words) > 1 and re.fullmatch(r"[A-Z]{2,4}", words[0]):
        words = words[1:]
    length = field_length
    if len(words) > 1 and words[-1].lstrip(":") in _SPOT_LENGTHS:
        length = ":" + words.pop().lstrip(":")
    if not words or all(_CREATIVE_CODE_TOKEN_RE.match(w) for w in words):
        return None
    return "the " + " ".join(words + ([length] if length else []))


def default_creative_names(names_and_impressions, client_name=None):
    """{raw name: display name} for every creative -- humanized; a creative
    only a code names is "spot <the code's number>" ("ABCDV26301" -> "spot
    26301"), the same name in every report. Never a name by position ("the
    main spot", "spot 2": which spot that is changes from one report to the
    next -- bank wrap-up review, 2026-12-17). The rep can edit each in setup."""
    rows = sorted(names_and_impressions, key=lambda r: -(r[1] or 0))
    out, coded = {}, {}
    for raw, _imps in rows:
        human = humanize_creative_name(raw, client_name)
        if human is None:
            digits = re.findall(r"\d{3,}", str(raw or ""))
            coded[raw] = human = f"spot {digits[0]}" if digits else clean_creative_name(
                raw, client_name)
        out[raw] = human
    for raw, label in coded.items():
        if sum(1 for other in coded.values() if other == label) > 1:
            out[raw] = clean_creative_name(raw, client_name)    # two codes, one number
    return out


def creative_names_for(attribution, delivery=None, client_name=None, overrides=None):
    """Every creative's display name: the defaults, then the rep's own."""
    seen = {}
    for c in (_get(delivery, "creative_flights") or []) if delivery is not None else []:
        name = _get(c, "name")
        seen[name] = seen.get(name, 0) + int(_get(c, "impressions") or 0)
    for r in getattr(attribution, "by_creative", None) or []:
        seen.setdefault(r.label, int(getattr(r, "delivered_impressions", 0) or 0))
    names = default_creative_names(list(seen.items()), client_name)
    names.update({k: str(v).strip() for k, v in (overrides or {}).items()
                  if k in names and str(v or "").strip()})
    return names


def _sentence_case(text):
    return text[:1].upper() + text[1:] if text else text


def creative_heading(display):
    """"the Anniversary :30" -> "Anniversary Spot Outperformed" -- a heading
    that states the finding."""
    core = re.sub(r"^the\s+", "", str(display or ""), flags=re.IGNORECASE)
    core = re.sub(r"\s*:\d+$", "", core).strip()
    core = " ".join(w[:1].upper() + w[1:] for w in core.split()) or "One Spot"
    if not re.search(r"\b(?:spot|ad|creative|commercial)$", core, re.IGNORECASE):
        core += " Spot"
    return f"{core} Outperformed"


def creative_comparison_qualifies(comparison):
    """A shared-dates comparison worth a test: the creatives' rates differ by
    the report's material-swing floor."""
    rows = (comparison or {}).get("creatives") or []
    if len(rows) < 2 or comparison.get("lifetime_rates_comparable", True):
        return False
    hi, lo = rows[0]["attributed_rate"], rows[-1]["attributed_rate"]
    return bool(lo) and (hi - lo) / lo >= _OPT_MATERIAL_RELATIVE_DIFF


def creative_comparison_thread(comparison):
    """The creative line a report always carries when creatives ran on
    different dates (St. James round 2) -- a takeaway-or-highlight thread,
    Python-written from `creative_comparison`, with a "rotate evenly" test
    as its action when the gap clears the material floor. None otherwise."""
    rows = (comparison or {}).get("creatives") or []
    if len(rows) < 2 or comparison.get("lifetime_rates_comparable", True):
        return None
    lead, other = rows[0], rows[-1]
    main = max(rows, key=lambda r: r["impressions"])
    small = min(rows, key=lambda r: r["impressions"])

    def name(r):
        return r.get("display") or ("the main spot" if r is main else creative_short_name(r["name"]))
    rate = _pct(lead["attributed_rate"])
    article = "an" if re.match(r"(?:8|11|18)(?:\.|%|\d{2})", rate) else "a"
    finding = (f"Over {comparison['window_label']}, when both ran, {name(lead)} drew {article} "
               f"{rate} attributed rate to {name(other)}'s "
               f"{_pct(other['attributed_rate'])}")
    if comparison.get("directional"):
        finding += (f" — directional, since {name(small)} ran on {_int(small['impressions'])} "
                    f"impressions")
    finding = _sentence_case(finding) + "."
    qualifies = creative_comparison_qualifies(comparison)
    test_name = name(small) if small is not main else name(lead)
    partner = name(main) if main is not small else name(lead)
    return {
        # The heading states the finding; "directional" lives in the detail.
        "head": creative_heading(name(lead)),
        "takeaway_head": "A Creative Worth Testing",
        "anchor": "signal", "goal_ref": None, "protected": True,
        "finding": finding,
        "meaning": _sentence_case(
            f"{test_name} hasn't run on enough impressions to call yet, but the gap is wide "
            f"enough to test." if comparison.get("directional") else
            f"{name(lead)} is the stronger performer over the dates both ran."),
        "action": (f"Rotate {test_name} and {partner} evenly in the next flight to test "
                   f"whether its stronger response holds." if qualifies else None),
        "action_tier": 1,
    }


def creative_comparison(attribution, delivery=None, client_name=None, creative_names=None):
    """Two creatives compared ONLY over the dates both ran. The attribution
    export's per-creative rates are lifetime figures, so when creatives ran
    on different dates (St. James: the Anniversary spot ran in flight 2
    only, the main spot in both) those rates aren't comparable -- flight 2
    was a stronger period for everything. The main spot's flight-window
    figures are derived: its impressions from the delivery file's Creatives
    tab, its attributed impressions as the window's weekly total minus the
    creatives that ran only inside the window. None when there's nothing to
    compare, or the window can't be reconciled.

    {"window_label", "creatives": [{"name", "impressions", "attributed_rate",
    "share_of_window"}], "directional", "lifetime_rates_comparable"} --
    `directional` is True when the smaller creative carried under 5% of the
    window's impressions."""
    runs = [c for c in (_get(delivery, "creative_flights") or [])] if delivery is not None else []
    by_name = {}
    for c in runs:
        by_name.setdefault(_get(c, "name"), set()).add(
            (_as_day(_get(c, "start")), _as_day(_get(c, "end")), int(_get(c, "impressions") or 0)))
    if len(by_name) < 2:
        return None
    date_sets = {name: {(s, e) for s, e, _i in v} for name, v in by_name.items()}
    if len({frozenset(d) for d in date_sets.values()}) == 1:
        return {"lifetime_rates_comparable": True, "window_label": None, "creatives": [],
                "directional": False}
    common = set.intersection(*date_sets.values())
    if not common:
        return None
    attr_by_name = {r.label: r for r in (attribution.by_creative or [])}
    weeks = [w for w in delivery_weeks(attribution, delivery) if not w["dark"]]
    window_delivered = window_attributed = 0
    for s, e in common:
        inside = [w for w in weeks if s <= w["start"] <= e]
        window_delivered += sum(w["delivered"] for w in inside)
        window_attributed += sum(w["attributed"] for w in inside)
    if not window_delivered:
        return None
    rows, unresolved = [], []
    for name, entries in by_name.items():
        impressions = sum(i for s, e, i in entries if (s, e) in common)
        if date_sets[name] <= common and name in attr_by_name:
            row = attr_by_name[name]
            rows.append({"name": name, "impressions": impressions,
                         "attributed": row.attributed_impressions})
        else:
            unresolved.append({"name": name, "impressions": impressions})
    if len(unresolved) != 1:
        return None
    rest = unresolved[0]
    rest["attributed"] = window_attributed - sum(r["attributed"] for r in rows)
    rows.append(rest)
    if any(r["attributed"] < 0 or not r["impressions"] for r in rows):
        return None
    total = sum(r["impressions"] for r in rows) or 1
    names = creative_names_for(attribution, delivery, client_name, creative_names)
    out_rows = [{"name": clean_creative_name(r["name"], client_name),
                 "display": names.get(r["name"]) or humanize_creative_name(r["name"], client_name),
                 "impressions": r["impressions"],
                 "attributed_rate": r["attributed"] / r["impressions"],
                 "share_of_window": r["impressions"] / total}
                for r in sorted(rows, key=lambda r: -r["attributed"] / r["impressions"])]
    labels = sorted(common)
    return {"lifetime_rates_comparable": False,
            "window_label": ", ".join(span_label(s, e) for s, e in labels),
            "creatives": out_rows,
            "directional": min(r["share_of_window"] for r in out_rows) < 0.05}


# v0_9's own WHAT STOOD OUT card/header/bullets widths, restored on a
# slide whose TrendChartRegion had nothing to draw (2026-09-18, landed
# with v0_10) -- see _widen_highlights_card's own docstring for why these
# are read back from a real prior template rather than guessed.
_HIGHLIGHTS_CARD_FULL_WIDTH = Emu(11277295)   # 12.333in
_HIGHLIGHTS_INNER_FULL_WIDTH = Emu(10728655)  # 11.733in


def _widen_highlights_card(slide, bullets):
    """Reflow the WHAT STOOD OUT card (and its header/bullets) back to
    v0_9's own full width when this slide's TrendChartRegion has nothing
    to draw -- "a monthly report with one month of weekly data may not
    earn a chart," Matt's own v0_10 spec. The card and its header text box
    are NOT named shapes (Matt didn't need to name them to build the
    template), so they're found by their spatial/textual relationship to
    `bullets` (HIGHLIGHTBullets, reliably named) instead of by a name that
    isn't guaranteed stable across a template Matt didn't build with code
    touching it in mind: the card is the AUTO_SHAPE whose bounding box
    CONTAINS the bullets box; the header is whichever text frame literally
    reads "WHAT STOOD OUT". Both widen; nothing else on the slide moves.
    """
    for shape in slide.shapes:
        if shape is bullets:
            continue
        if shape.has_text_frame and shape.text_frame.text == "WHAT STOOD OUT":
            shape.width = _HIGHLIGHTS_INNER_FULL_WIDTH
        elif (shape.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE
              and shape.left is not None and shape.left <= bullets.left
              and shape.top is not None and shape.top <= bullets.top
              and shape.width is not None
              and shape.left + shape.width >= bullets.left + bullets.width
              and shape.height and shape.height > bullets.height):
            shape.width = _HIGHLIGHTS_CARD_FULL_WIDTH
    bullets.width = _HIGHLIGHTS_INNER_FULL_WIDTH


def trend_chart_weeks(attribution, delivery=None):
    """(weeks, flight_names) for `report_charts.render_trend_chart` -- the
    delivery weeks with their flight index, or ([], None)."""
    weeks = fold_stub_weeks(delivery_weeks(attribution, delivery))
    flights = campaign_flights(delivery)
    out = []
    for w in weeks:
        index = next((n for n, f in enumerate(flights) if f["start"] <= w["start"] <= f["end"]),
                     None) if len(flights) >= 2 else None
        # B7: each week labelled by the first day it ran ("Sep 20"), the
        # header saying "by week starting"; a dark week keeps its span.
        label = w["label"] if w["dark"] else (
            report_wrapup.day_label(w["start"]) + ("*" if w.get("accruing") else ""))
        out.append({"label": label, "dark": w["dark"], "attributed_rate": w["attributed_rate"],
                    "flight": index, "accruing": bool(w.get("accruing"))})
    names = [f"Flight {n}" for n in range(1, len(flights) + 1)] if len(flights) >= 2 else None
    return out, names


def fold_stub_weeks(weeks):
    """`delivery_weeks` with an edge week of `STUB_WEEK_MAX_DAYS` on-air days
    or fewer (a flight ending on a Sunday leaves one day in a bucket of its
    own) folded into its on-air neighbour: one day's rate is noise on a
    chart. Dark weeks and anything with fewer than three weeks untouched."""
    weeks = [dict(w) for w in weeks]
    on_air = [w for w in weeks if not w["dark"]]
    if len(on_air) < 3:
        return weeks

    def days(w):
        return (w["end"] - w["start"]).days + 1

    def merge(into, stub, before):
        into["delivered"] = int(into["delivered"] or 0) + int(stub["delivered"] or 0)
        into["attributed"] = int(into["attributed"] or 0) + int(stub["attributed"] or 0)
        into["attributed_rate"] = (into["attributed"] / into["delivered"]
                                   if into["delivered"] else into["attributed_rate"])
        into["accruing"] = bool(into.get("accruing") or stub.get("accruing"))
        if before:
            into["start"] = stub["start"]
        else:
            into["end"] = stub["end"]
        into["label"] = span_label(into["start"], into["end"])

    max_days = report_wrapup.STUB_WEEK_MAX_DAYS
    if not weeks[-1]["dark"] and days(weeks[-1]) <= max_days and not weeks[-2]["dark"]:
        merge(weeks[-2], weeks[-1], before=False)
        weeks.pop()
    if not weeks[0]["dark"] and days(weeks[0]) <= max_days and not weeks[1]["dark"]:
        merge(weeks[1], weeks[0], before=True)
        weeks.pop(0)
    return weeks


def trend_chart_png(attribution, delivery, width, height, compact=False, on_dark=False):
    weeks, names = trend_chart_weeks(attribution, delivery)
    if not weeks:
        return None
    return report_charts.render_trend_chart(weeks, width, height, flights=names, compact=compact,
                                            on_dark=on_dark)


def _fill_weekly_trend_chart(prs, attribution, series_period_facts=None, delivery=None):
    """Optional, deck-wide: only acts when SOME slide in the template
    carries a shape literally named "TrendChartRegion" (2026-09-17 follow-
    up to the NWFCU review, template landed as v0_10 2026-09-18) -- an
    optional "TrendChartRegionLabel" gets the same treatment `ChartRegion`/
    `ChartRegionLabel` already get elsewhere. A template without this
    shape is a safe no-op, same "activates on its own once the template
    has room" shape as every other pending capacity in this module. Scans
    every slide rather than one known key, since Matt could in principle
    move this shape to a different slide without this function needing to
    change (v0_10 puts it on report:highlights).

    Series-aware (cross-month evidence work, item 5): `series_trend_facts`
    (one point per PERIOD in the report's own linked series) is preferred
    whenever it clears its own 2-point floor -- a real, multi-month
    account trajectory beats one month's own week-by-week wiggle. Falls
    back to `weekly_trend_facts` (this export's own within-flight weeks)
    for a standalone report or the first period of a fresh series, exactly
    the chart this slide always drew before series evidence existed.

    When NEITHER clears 2 points, the chart shapes are DELETED, not left
    empty -- v0_10's own instruction: "a monthly report with one month of
    weekly data may not earn a chart," and the WHAT STOOD OUT card
    (narrowed in the template to make room for the chart) widens back to
    its full v0_9 width rather than leaving a blank gap, the same reflow
    discipline the recap's FlightTile already follows.
    """
    region, label_shape, header_shape, target_slide = None, None, None, None
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.name == "TrendChartRegion":
                region, target_slide = shape, slide
            elif shape.name == "TrendChartRegionLabel":
                label_shape = shape
            elif shape.name == "TrendChartHeader":
                header_shape = shape
        if region is not None:
            break
    if region is None or label_shape is None:
        # Both-or-neither, matching _place_image's own two-shape
        # convention (ChartRegion/ChartRegionLabel elsewhere) -- a region
        # with no matching label shape is a half-built template addition,
        # not something to guess a placement for.
        return
    series_trend = series_trend_facts(attribution, series_period_facts)
    if not series_trend:
        # St. James review, 2026-10-09: real week dates, a y-axis, flight
        # names and the dark gap -- whenever the export has a weekly tab.
        png = trend_chart_png(attribution, delivery, region.width, region.height)
        if png:
            _place_image(target_slide, region, label_shape, png)
            return
    if series_trend:
        labels = [t["period_label"] for t in series_trend]
        rates = [t["attributed_rate"] for t in series_trend]
    else:
        weekly_trend = weekly_trend_facts(attribution)
        if not weekly_trend:
            names_to_drop = ["TrendChartRegion", "TrendChartRegionLabel"]
            if header_shape is not None:
                names_to_drop.append("TrendChartHeader")
            _delete_named_shapes(target_slide, *names_to_drop)
            _widen_highlights_card(target_slide, _shape(target_slide, "HIGHLIGHTBullets"))
            return
        labels = [t["week_label"] for t in weekly_trend]
        rates = [t["attributed_rate"] for t in weekly_trend]
    png = report_charts.render_line_chart(
        labels, rates, region.width, region.height, axis_suffix="%")
    _place_image(target_slide, region, label_shape, png)


_MOMENTUM_CAPTION_SHAPES = {
    # Bare token names -- `_fill_tokens`/`assembly._replace_tokens_in_
    # text_frame` wrap these in "{{...}}" themselves (`_placeholder`); a
    # pre-wrapped key here never matches the run's own literal "{{...}}"
    # text and silently leaves the token unfilled (caught live, v0_11).
    "RateTileDelta": ("RATE_DELTA", "attributed_delta_points", "{:+.1f}pt vs {month}"),
    "VisitorsTileDelta": ("VISITORS_DELTA", "attributed_unique_visitors_delta_percent",
                          "{:+.0f}% vs {month}"),
}


def _fill_momentum_captions(prs, momentum):
    """Optional month-over-month delta captions (cross-month evidence
    work, item 5) -- "RateTileDelta"/"VisitorsTileDelta", each a named
    shape carrying its own `{{RATE_DELTA}}`/`{{VISITORS_DELTA}}` token,
    the ordinary token-fill convention rather than a new one, wherever
    Matt places them (report:highlights, near RateTile/VisitorsTile, is
    the obvious home, but this scans every slide the same way `_fill_
    weekly_trend_chart` does so a future move needs no code change here).

    Names the prior period's own real month ("vs May 2026"), never a bare
    "vs last month" -- a rep or a client reading the deck weeks after it
    shipped has no fixed "now" to measure "last" relative to, and the
    prior period's own month is the only phrasing that still means the
    same thing on a later read. Falls back to "vs the prior period" only
    when `momentum_deltas` couldn't resolve a real month (no parseable
    flight_start on that period -- a synthetic/test export).

    Both-or-nothing per shape: a shape that exists but has nothing to say
    (`momentum` is None -- a standalone report, or the first period of a
    fresh series) is DELETED outright, same "activates on its own once
    the template has room" shape as the trend chart above -- never a
    blank or stale caption left on the slide. A template with neither
    shape is a safe no-op, exactly like every other pending capacity in
    this module.
    """
    month = (momentum or {}).get("prior_month_label") or "the prior period"
    for shape_name, (token, momentum_key, fmt) in _MOMENTUM_CAPTION_SHAPES.items():
        for slide in prs.slides:
            target = assembly._find_shape_by_name(slide.shapes, shape_name)
            if target is None:
                continue
            value = momentum.get(momentum_key) if momentum else None
            if value is None:
                _delete_named_shapes(slide, shape_name)
            else:
                _fill_tokens(slide, {token: fmt.format(value, month=month)})
            break


def within_flight_trend_facts(attribution, flagged_window=None):
    """[{"month", "attributed_rate", "known_tracking_issue"}, ...] or None
    -- NWFCU review, 2026-09-17, a real find: `prior_periods` (cross-REPORT
    trend) is empty for a first report, but a wrap/full recap's own export
    can span several calendar months in ONE file (NWFCU: 2.5% -> 2.1% ->
    8.1%), which IS a real trend the account's first report can already
    tell -- "no prior reports" isn't "no history." Built from `attribution.
    monthly_trend` alone; None when there are fewer than 2 months (nothing
    to trend). `flagged_window` (optional `(start, end)` dates, e.g. app.py's
    own `PIXEL_ISSUE_WINDOW_START/_END`) marks `known_tracking_issue: True`
    on any month whose calendar span overlaps it, kept decoupled from any
    one specific incident -- this module doesn't need to know WHY a window
    is flagged, only that it is."""
    points = attribution.monthly_trend or []
    if len(points) < 2:
        return None
    out = []
    for p in points:
        entry = {"month": p.day.strftime("%B %Y"), "attributed_rate": p.attributed_rate}
        if flagged_window:
            w_start, w_end = flagged_window
            month_start = date(p.day.year, p.day.month, 1)
            month_end = date(p.day.year, p.day.month,
                            calendar.monthrange(p.day.year, p.day.month)[1])
            if month_start <= w_end and month_end >= w_start:
                entry["known_tracking_issue"] = True
        out.append(entry)
    return out


def _optimization_dimension_rows(attribution, dimension):
    """The real AttributionRow list backing one optimization dimension, or
    [] when the export doesn't carry it (e.g. no channel-name tab)."""
    return {
        "zip": attribution.by_zip,
        "market": attribution.by_market,
        "creative": attribution.by_creative,
        "day_of_week": attribution.by_day_of_week,
        "publisher": attribution.by_channel,
    }.get(dimension, [])


def _optimization_cap(dimension, level, total_count):
    """The maximum number of candidates this dimension/level may surface --
    "zip" never reaches here (optimization_candidates skips it outright;
    see the module-level comment above), so `total_count` is accepted but
    unused, kept only so every dimension's call site stays uniform."""
    return _OPT_SMALL_DIMENSION_CAP[level]


# Level sets the TIMING GATE (cross-month evidence work, item 4,
# 2026-09-18) -- replaces the old flat "fewer than 2 periods of evidence
# means no optimizations for anyone." Each level's own minimum evidence_
# periods before anything may graduate from `forming` to a real
# `candidates` recommendation; NONE never opens (handled separately, see
# `optimization_candidates`'s own early return). HIGH alone may recommend
# from the very first month -- but pays for the early start with a
# TIGHTER material-swing floor and a smaller cap at that one thinnest
# point (`periods == 1` only); from its second period on it uses the same
# standard threshold/cap every other level does, since real corroborating
# evidence exists by then.
_LEVEL_GATE_MIN_PERIODS = {"high": 1, "moderate": 2, "low": 3}
_HIGH_MONTH1_RELATIVE_DIFF = 0.30
_HIGH_MONTH1_CAP = 2


def _period_dimension_rows(period_facts, dimension):
    return {r["label"]: r for r in (period_facts or {}).get(dimension) or []}


def _consistency_verdict(dimension, label, series_period_facts):
    """Cross-period consistency for one value that's already material-
    below THIS period's own baseline -- THE PRINCIPLE ("the engine must
    never optimize on one month when more exist. Consistency across
    periods is the evidence, not magnitude in the latest one"). Walks
    every PRIOR linked period (`series_period_facts`, oldest first, never
    including the current one), classifying each as under/over against
    THAT period's own campaign rate -- a value is judged against a moving
    baseline every time, never one period's baseline applied to another
    period's numbers.

    `over_count > 0` anywhere is a WASH, excluded outright regardless of
    how the majority math would otherwise go -- "a ZIP that's up one
    month and down the next is a wash," not merely outvoted. Otherwise a
    STRICT MAJORITY of every period the value appeared in (this one
    included -- it's already known material-under, that's how it got
    here) must be under for `is_consistent`; a minority is real signal,
    not yet a recommendation (see `forming` in `optimization_candidates`).

    A value with no history at all (a brand-new zip that just started
    running, or simply no linked series) reduces to `periods_seen=1,
    under_count=1` -- consistent by construction, the exact single-period
    behavior this engine always had before series evidence existed.
    """
    under, over, periods_seen = 1, 0, 1  # this period's own material-under observation
    for pf in series_period_facts or []:
        campaign_rate = pf.get("campaign_rate")
        row = _period_dimension_rows(pf, dimension).get(label)
        if row is None or not campaign_rate:
            continue
        periods_seen += 1
        diff = (campaign_rate - row["rate"]) / campaign_rate
        if diff >= _OPT_MATERIAL_RELATIVE_DIFF:
            under += 1
        elif diff <= -_OPT_MATERIAL_RELATIVE_DIFF:
            over += 1
    is_wash = over > 0
    is_consistent = (not is_wash) and (under > periods_seen / 2)
    return {"periods_seen": periods_seen, "under_count": under, "over_count": over,
           "is_wash": is_wash, "is_consistent": is_consistent}


def optimization_candidates(attribution, level, dimensions, prior_periods=None,
                            in_effect_values=None, series_period_facts=None):
    """`facts["optimizations"]` -- candidates to recommend REDUCING or
    REMOVING, ranked consistency-first-then-magnitude and capped per
    dimension/level, plus what's real but not yet a recommendation
    (`forming`), what qualified but overflowed the cap (`watch_list`), and
    what was already suppressed in the media plan rather than newly
    discovered (`already_limited`).

    Optimize by subtraction, structurally, not by prompt instruction alone
    (framework §4): every candidate here is a value whose OWN attributed
    rate sits materially BELOW the campaign baseline -- there is no
    over-performing-value candidate type in this structure at all, so "add
    more of X" has no data to build itself from. The drafting prompt still
    tells the model to phrase actions as remove/reduce (belt and suspenders
    against it reaching for an over-performer named elsewhere in the
    payload), but the candidate list itself cannot contain a growth
    recommendation.

    **Cross-month evidence (2026-09-18) -- THE PRINCIPLE: the engine must
    never optimize on one month when more exist. Consistency across
    periods is the evidence, not magnitude in the latest one.** A value
    material-below baseline in the current export is no longer, by
    itself, a candidate -- `_consistency_verdict` checks it against every
    PRIOR period in `series_period_facts` (this report's own linked
    series, oldest first, from `resolve_open_series`/`fetch_series_
    reports`; empty for a standalone report, which reduces this whole
    section to exactly the single-period behavior this engine always had).
    A value that flips sign across periods (over-average in even one) is a
    WASH and is dropped outright. A value under-average in a STRICT
    MAJORITY of the periods it appeared in is `is_consistent` and can
    become a real `candidates`/`watch_list` entry; everything else that
    cleared the material-swing floor THIS period but hasn't earned
    majority consistency yet lands in `forming` instead -- visible,
    named, explicitly not recommended. `candidates` within a dimension
    are ranked consistency fraction first (3-for-3 beats 2-for-2 beats a
    1-for-1 first-time appearance), then by how much evidence backs that
    fraction, then by magnitude -- never magnitude alone; a single wild
    month is not allowed to outrank a smaller but persistent gap.

    Timing is now a property of LEVEL, not a flat threshold (item 4):
    `_LEVEL_GATE_MIN_PERIODS` -- High opens from month 1 (at a tighter
    swing floor and a smaller cap, since one month alone is thin
    evidence), Moderate from month 2, Low from month 3. Below its own
    level's gate, an account still gets the FULL consistency analysis --
    nothing is suppressed -- but every item that would otherwise have been
    a `candidates`/`watch_list` entry is routed into `forming` instead,
    with `timing_note` naming the gap. This replaces the old flat "fewer
    than 2 periods means nothing at all for anyone" rule with the same
    "seen, not silently hidden" shape as everything else in this module.

    `level == "none"` (the optimization-sequence work, ATTRIBUTION_REPORT_
    PLAN.md Phase 6): a client who wants reporting only. The whole loop
    below never runs -- "no candidates render, no checklist" -- but this
    function is still called every time (never skipped by the caller),
    because the SEPARATE in-effect measurement (`optimizations_in_effect`/
    `optimization_history`, below) is unconditional: continuity on a PAST
    accepted optimization doesn't stop mattering just because new
    recommendations are off this month.

    `in_effect_values` ({(dimension, value), ...}, optional) excludes a
    value already accepted in a PRIOR report from candidacy here -- it's
    being measured (did it work), not re-discovered as if new. Same
    exclusion shape as `already_limited`, a different reason.

    A dimension the rep didn't enable, or one the export has no rows for
    (e.g. a single-market campaign has nothing to say about "market"), is
    silently absent from every list -- never a fabricated empty finding.
    """
    periods = evidence_periods(attribution, prior_periods)
    result = {
        "level": level,
        "dimensions_enabled": sorted(d for d in dimensions if d in OPTIMIZATION_DIMENSIONS),
        "_internal_evidence_periods": periods,
        "candidates": [],
        "watch_list": [],
        "forming": [],
        "already_limited": [],
    }
    if level == "none":
        result["timing_note"] = ("Optimization level is set to None for this client -- "
                                 "reporting only. No new recommendations this month.")
        return result
    min_periods = _LEVEL_GATE_MIN_PERIODS[level]
    gate_open = periods >= min_periods
    if gate_open:
        result["timing_note"] = (f"{periods} periods of evidence for this account "
                                 f"(counting every distinct calendar month across this "
                                 f"export, its linked series, and any prior logged reports).")
    else:
        result["timing_note"] = (
            f"{level.capitalize()} needs at least {min_periods} period(s) of evidence; this "
            f"account has {periods}. What's below is forming, not yet recommended -- it'll "
            f"graduate once the trend has enough months behind it.")

    exclude = in_effect_values or set()
    baseline_rate = attribution.attributed_rate
    high_month1 = level == "high" and periods == 1
    material_diff = _HIGH_MONTH1_RELATIVE_DIFF if high_month1 else _OPT_MATERIAL_RELATIVE_DIFF
    for dimension in result["dimensions_enabled"]:
        if dimension == "zip":
            # Round-3 review (2026-09-22), item 3, Matt's own ruling: "we
            # don't buy single ZIPs, we batch them" -- flat single-zip
            # candidates are gone from THIS engine entirely; ZIP-level
            # analysis is `zip_optimization_groups` below, a separate
            # function with a genuinely different output shape (three
            # possible GROUPS, not a ranked list of individual values). A
            # single zip is still a valid HIGHLIGHT (the zip table/facts
            # are untouched), just never an optimization recommendation.
            continue
        rows = _optimization_dimension_rows(attribution, dimension)
        if not rows:
            continue
        floor = _OPT_MIN_IMPRESSIONS_FLOOR[dimension]
        eligible = [r for r in rows if r.delivered_impressions >= floor
                   and (dimension, r.label) not in exclude]
        if not eligible:
            continue
        peer_avg_impressions = sum(r.delivered_impressions for r in eligible) / len(eligible)

        qualifying, forming, limited = [], [], []
        # Markets with audiences that differ: judged against their own
        # audience's rate, or not at all (market_audience_basis).
        basis = market_audience_basis(attribution) if dimension == "market" else None
        if basis is not None:
            result.setdefault("market_basis", basis)
        for row in eligible:
            row_baseline = baseline_rate
            if basis is not None:
                row_baseline = basis["baselines"].get(row.label)
                if row_baseline is None:
                    continue
            if not row_baseline or row.attributed_rate >= row_baseline:
                continue
            relative_diff = (row_baseline - row.attributed_rate) / row_baseline
            if relative_diff < material_diff:
                continue
            entry = {
                "dimension": dimension, "value": row.label, "metric": "attributed_rate",
                "value_rate": row.attributed_rate, "campaign_rate": row_baseline,
                "multiple": round(row_baseline / row.attributed_rate, 1) if row.attributed_rate else None,
                "delivered_impressions": row.delivered_impressions,
            }
            if basis is not None:
                entry["baseline"] = "audience"
                entry["audience"] = basis["audiences"].get(row.label)
            if row.delivered_impressions < peer_avg_impressions * _OPT_ALREADY_LIMITED_IMPRESSION_RATIO:
                limited.append(entry)
                continue
            verdict = _consistency_verdict(dimension, row.label, series_period_facts)
            if verdict["is_wash"]:
                continue
            entry["consistency"] = verdict
            if verdict["is_consistent"] and gate_open:
                qualifying.append(entry)
            else:
                forming.append(entry)

        # Consistency first, then how much evidence backs it, then
        # magnitude -- never magnitude alone (THE PRINCIPLE, above).
        qualifying.sort(key=lambda e: (
            -(e["consistency"]["under_count"] / e["consistency"]["periods_seen"]),
            -e["consistency"]["periods_seen"], e["value_rate"]))
        cap = _HIGH_MONTH1_CAP if high_month1 else _optimization_cap(dimension, level, len(rows))
        result["candidates"].extend(qualifying[:cap])
        result["watch_list"].extend(qualifying[cap:])
        result["forming"].extend(forming)
        result["already_limited"].extend(limited)

    return result


# ---------------------------------------------------------------------------
# ZIP grouping (round 3, Netmaker Communications review, 2026-09-22, Matt's
# own confirmed thresholds and rules -- item 3: "we don't buy single ZIPs,
# we REMOVE zips or BATCH them." Three possible groups, ranked by the SAME
# "row rate / campaign baseline" multiple convention `top_zip_rows` already
# shows a rep on the zip table itself (never the flat optimization engine's
# own inverted baseline/row convention) -- a rep reading "1.68x" on the
# table and a group recommendation must be reading the same direction.
# ---------------------------------------------------------------------------

ZIP_GROUP_A_MULTIPLE = 1.2   # >= this, consistently -> Group A (increase weight)
ZIP_GROUP_B_MULTIPLE = 0.8   # < this and > ZIP_REMOVE_MULTIPLE, consistently -> Group B (restrict)
ZIP_REMOVE_MULTIPLE = 0.5    # <= this, consistently -> Remove (cut entirely). Deliberately the
                              # stricter of the two under-thresholds (Matt's own ruling): removal
                              # costs reach permanently and restriction doesn't, so it needs the
                              # clearly worse number, not just "somewhat below the 0.8x line."
ZIP_GROUP_MIN_SIZE = 3       # fewer than this and the group isn't proposed at all -- a Remove
                              # group under this size folds into Group B instead of proposing a
                              # cut of one or two zips (Matt's own ruling).


def _zip_multiple(rate, baseline):
    return (rate / baseline) if baseline else None


def _zip_tier(multiple):
    """"a" / "b" / "remove" / None (untouched, ZIP_GROUP_B_MULTIPLE to
    ZIP_GROUP_A_MULTIPLE) for one multiple reading, Matt's own three
    thresholds. None input (no baseline) is untouched too."""
    if multiple is None:
        return None
    if multiple >= ZIP_GROUP_A_MULTIPLE:
        return "a"
    if multiple <= ZIP_REMOVE_MULTIPLE:
        return "remove"
    if multiple < ZIP_GROUP_B_MULTIPLE:
        return "b"
    return None


_ZIP_TIER_SIDE = {"a": "over", "b": "under", "remove": "under"}


def _zip_group_consistency(label, current_side, series_period_facts):
    """Cross-period consistency for one zip's own SIDE (over/under), the
    same shape `_consistency_verdict` already uses for the flat
    optimization engine -- a strict majority of every period the zip
    appeared in (this one included) must land on the SAME side as
    `current_side`, and a period on the OPPOSITE side even once is a
    WASH, dropped outright. THIS period's own tier (a/b/remove) decides
    which group a consistent zip lands in; consistency only asks whether
    the DIRECTION holds up across time -- a zip can read "Remove" one
    month and "Group B" the next while staying genuinely, consistently
    under-average throughout, and this still counts it consistent. A
    period where the zip's own multiple falls in the untouched band
    (neither over nor under enough to count) still adds to the
    denominator without adding to either side -- the same "neutral
    periods work against consistency" shape `_consistency_verdict` uses.
    """
    same, opposite, periods_seen = 1, 0, 1
    for pf in series_period_facts or []:
        campaign_rate = pf.get("campaign_rate")
        row = _period_dimension_rows(pf, "zip").get(label)
        if row is None or not campaign_rate:
            continue
        periods_seen += 1
        side = _ZIP_TIER_SIDE.get(_zip_tier(_zip_multiple(row["rate"], campaign_rate)))
        if side is None:
            continue
        if side == current_side:
            same += 1
        else:
            opposite += 1
    is_wash = opposite > 0
    is_consistent = (not is_wash) and (same > periods_seen / 2)
    return {"periods_seen": periods_seen, "same_count": same, "opposite_count": opposite,
           "is_wash": is_wash, "is_consistent": is_consistent}


_ZIP_GROUP_LABELS = {"a": "Group A", "b": "Group B", "remove": "Remove"}


def _build_zip_group(tier, entries, total_delivered):
    """One group's own combined stats -- combined SHARE (this group's own
    delivered impressions over the campaign's total, matching the zip
    table's own share convention) and a real, impression-WEIGHTED combined
    rate (sum attributed / sum delivered across the group, never an
    average of the individual rates, which would let a tiny zip's own
    rate skew the group's stated number as much as a large one). `rows`
    carries the raw per-zip entries (not just the label list) so a rep's
    own edit (dropping a zip from the group on the checklist -- "editable
    lists") can recompute the combined stats for the trimmed set via
    `rebuild_zip_group` below, rather than the app re-deriving delivered/
    attributed sums itself."""
    delivered = sum(e["delivered_impressions"] for e in entries)
    attributed = sum(e["attributed_impressions"] for e in entries)
    combined_rate = (attributed / delivered) if delivered else 0.0
    return {
        "tier": tier, "label": _ZIP_GROUP_LABELS[tier],
        "zips": [e["value"] for e in entries],
        "rows": entries,
        "total_delivered": total_delivered,
        "combined_share": (delivered / total_delivered) if total_delivered else 0.0,
        "combined_rate": combined_rate,
        "campaign_rate": entries[0]["campaign_rate"] if entries else None,
        "delivered_impressions": delivered,
        "count": len(entries),
    }


def rebuild_zip_group(group, kept_zips):
    """`group`, recomputed for a rep-edited subset of its own zips
    (`kept_zips`, a set/list of labels still included) -- the "editable
    lists" half of the checklist. `group["rows"]` already carries every
    original zip's own delivered/attributed figures, so this is a plain
    re-filter-and-recombine, never a re-derivation from the export. None
    if the edit removed every zip (nothing left to recommend)."""
    kept = set(kept_zips)
    rows = [r for r in group.get("rows") or [] if r["value"] in kept]
    if not rows:
        return None
    return _build_zip_group(group["tier"], rows, group["total_delivered"])


def zip_optimization_groups(attribution, level, prior_periods=None, in_effect_values=None,
                            series_period_facts=None):
    """`facts["zip_groups"]` -- Group A (increase weight)/Group B
    (restrict)/Remove (cut), each proposed only when at least
    `ZIP_GROUP_MIN_SIZE` zips qualify; a Remove tier that doesn't clear
    that floor folds its zips into Group B instead of proposing a cut of
    one or two (Matt's own ruling). Shares the SAME timing gate
    (`_LEVEL_GATE_MIN_PERIODS`/`evidence_periods`), `ZIP_MIN_SHARE`
    eligibility floor, `in_effect_values` exclusion, and "already limited"
    exclusion (`_OPT_ALREADY_LIMITED_IMPRESSION_RATIO`, Group B/Remove
    only -- it has no meaning for an over-performing Group A candidate)
    that `optimization_candidates` already uses for every other dimension,
    so the two engines agree about what counts as real evidence.

    `level == "none"` returns the same shape with everything empty, same
    convention as `optimization_candidates`.
    """
    periods = evidence_periods(attribution, prior_periods)
    result = {"level": level, "groups": [], "forming": []}
    if level == "none":
        result["timing_note"] = ("Optimization level is set to None for this client -- "
                                 "reporting only. No new recommendations this month.")
        return result
    min_periods = _LEVEL_GATE_MIN_PERIODS[level]
    gate_open = periods >= min_periods
    if gate_open:
        result["timing_note"] = (f"{periods} periods of evidence for this account.")
    else:
        result["timing_note"] = (
            f"{level.capitalize()} needs at least {min_periods} period(s) of evidence; this "
            f"account has {periods}. What's below is forming, not yet recommended.")

    exclude = in_effect_values or set()
    baseline_rate = attribution.attributed_rate
    rows = attribution.by_zip or []
    if not rows or not baseline_rate:
        return result
    floor = _OPT_MIN_IMPRESSIONS_FLOOR["zip"]
    total_delivered = attribution.delivered_impressions or sum(r.delivered_impressions for r in rows) or 0
    eligible = [r for r in rows if r.delivered_impressions >= floor
               and ("zip", r.label) not in exclude
               and total_delivered and r.delivered_impressions / total_delivered * 100 >= ZIP_MIN_SHARE]
    if not eligible:
        return result
    peer_avg_impressions = sum(r.delivered_impressions for r in eligible) / len(eligible)

    by_tier = {"a": [], "b": [], "remove": []}
    forming = []
    limited = []
    for row in eligible:
        multiple = _zip_multiple(row.attributed_rate, baseline_rate)
        tier = _zip_tier(multiple)
        if tier is None:
            continue  # within the untouched band -- not a finding at all
        side = _ZIP_TIER_SIDE[tier]
        entry = {
            "dimension": "zip", "value": row.label, "metric": "attributed_rate",
            "value_rate": row.attributed_rate, "campaign_rate": baseline_rate,
            "multiple": round(multiple, 2), "delivered_impressions": row.delivered_impressions,
            "attributed_impressions": row.attributed_impressions,
        }
        if side == "under" and row.delivered_impressions < peer_avg_impressions * _OPT_ALREADY_LIMITED_IMPRESSION_RATIO:
            limited.append(entry)
            continue
        verdict = _zip_group_consistency(row.label, side, series_period_facts)
        if verdict["is_wash"]:
            continue
        entry["consistency"] = verdict
        if verdict["is_consistent"] and gate_open:
            by_tier[tier].append(entry)
        else:
            forming.append(entry)

    # A Remove group that doesn't clear the minimum folds into Group B
    # (Matt's own ruling) -- those zips are still genuinely, consistently
    # under-average, just not enough of them to propose cutting outright.
    if 0 < len(by_tier["remove"]) < ZIP_GROUP_MIN_SIZE:
        by_tier["b"].extend(by_tier["remove"])
        by_tier["remove"] = []

    for tier in ("a", "b", "remove"):
        entries = by_tier[tier]
        if len(entries) < ZIP_GROUP_MIN_SIZE:
            forming.extend(entries)
            continue
        result["groups"].append(_build_zip_group(tier, entries, total_delivered))
    result["forming"] = forming
    result["already_limited"] = limited
    return result


# ---------------------------------------------------------------------------
# Accept/edit/decline, and the memory between monthly reports (ATTRIBUTION_
# REPORT_PLAN.md Phase 6, the optimization-sequence work). Pure derivation
# only, same reason as the rest of this file.
# ---------------------------------------------------------------------------

_OPT_DIMENSION_SUBJECT = {
    "zip": "ZIP {value}", "market": "the {value} market",
    "creative": 'the "{value}" creative', "day_of_week": "{value}",
    "publisher": "{value}",
}
_OPT_DIMENSION_PLURAL = {"zip": "ZIPs", "market": "markets", "creative": "creatives",
                         "day_of_week": "days", "publisher": "publishers"}
_OPT_DAY_NAMES = {"Mon": "Monday", "Tue": "Tuesday", "Wed": "Wednesday", "Thu": "Thursday",
                  "Fri": "Friday", "Sat": "Saturday", "Sun": "Sunday"}


def describe_optimization_candidate(candidate):
    """A deterministic, Python-composed recommendation sentence for one
    candidate -- what a rep reviews on the accept/edit/decline checklist
    BEFORE any model call happens. Never the model's job: the rep has to
    be able to read and edit this pre-draft, and a candidate declined here
    must never reach the model at all (never merely be told not to use it).
    """
    dimension = candidate["dimension"]
    raw_value = candidate["value"]
    value = _OPT_DAY_NAMES.get(raw_value, raw_value) if dimension == "day_of_week" else raw_value
    subject = _OPT_DIMENSION_SUBJECT.get(dimension, "{value}").format(value=value)
    multiple = candidate.get("multiple")
    magnitude = f"{multiple}x below" if multiple else "well below"
    rate_pct = candidate["campaign_rate"] * 100
    impressions = candidate["delivered_impressions"]
    plural = _OPT_DIMENSION_PLURAL.get(dimension, dimension + "s")
    return (f"Reduce or remove delivery in {subject} ({magnitude} the campaign's "
            f"{rate_pct:.2f}% attributed rate, {impressions:,} impressions) and "
            f"reallocate to stronger-performing {plural}.")


_ZIP_GROUP_VERBS = {"a": "Shift weight toward", "b": "Restrict", "remove": "Remove"}


def describe_zip_group(group):
    """A deterministic, Python-composed recommendation sentence for ONE
    zip group -- same pre-model, rep-reviewable role `describe_
    optimization_candidate` plays for the flat engine, one call per group
    so the checklist can show/accept/edit/decline each group
    independently. Always Premion Streaming TV (Matt's own ruling -- every
    zip-level weight adjustment happens on that one product, never
    Geofencing or any other line, since ZIP groups are a targeting change
    to the campaign already running, not a new product)."""
    verb = _ZIP_GROUP_VERBS[group["tier"]]
    # "Remove" (the verb) + "Remove" (the group's own label) would read as
    # "Remove Remove (...)" -- the label is skipped for that one tier,
    # where the verb alone already says what's happening.
    subject = f"{group['count']} ZIPs" if group["tier"] == "remove" else group["label"]
    zips = ", ".join(group["zips"])
    share_pct = group["combined_share"] * 100
    rate = _pct(group["combined_rate"])
    tail = ("from the current Premion Streaming TV plan." if group["tier"] == "remove"
           else "within the current Premion Streaming TV plan.")
    return (f"{verb} {subject} ({zips} -- {share_pct:.0f}% of impressions, "
           f"{rate} avg rate) {tail}")


def accepted_optimizations_from_report_json(report_json):
    """Every accepted-or-edited entry from a prior report's own stored
    `report_json["optimizations"]` log -- declined ones are excluded, they
    were never acted on and carry nothing to measure."""
    entries = (report_json or {}).get("optimizations") or []
    return [e for e in entries if e.get("decision") in ("accepted", "edited")]


_DIMENSION_TO_ATTRIBUTION_KEY = {
    "zip": "by_zip", "market": "by_market", "creative": "by_creative",
    "day_of_week": "by_day_of_week", "publisher": "by_channel",
}


def _find_dimension_row_in_dict(attribution_dict, dimension, value):
    key = _DIMENSION_TO_ATTRIBUTION_KEY.get(dimension)
    for row in (attribution_dict or {}).get(key) or []:
        if row.get("label") == value:
            return row
    return None


def _find_dimension_row_in_export(attribution, dimension, value):
    for row in _optimization_dimension_rows(attribution, dimension):
        if row.label == value:
            return row
    return None


def measure_optimization_effect(entry, then_attribution_dict, now_attribution):
    """Before/after for one accepted optimization -- "did it work," the
    most persuasive sentence a later report can carry. `entry` is a stored
    `report_json["optimizations"]` entry (accepted or edited); `then_
    attribution_dict` is the ORIGINATING report's own stored `report_
    json["attribution"]` dict (the export as it looked when the cut was
    decided -- a plain dict, `dataclasses.asdict()`'s own shape, never
    re-parsed from a file that may no longer exist locally); `now_
    attribution` is the CURRENT export's real `AttributionExport`.

    A value that no longer appears in the current export at all (delivery
    there may have gone to genuine zero) is reported as such via
    `found_now=False` and zero impressions -- never silently skipped, since
    "it's gone" is itself the finding for a real cut that worked.
    """
    dimension, value = entry["dimension"], entry["value"]
    then_row = _find_dimension_row_in_dict(then_attribution_dict, dimension, value)
    now_row = _find_dimension_row_in_export(now_attribution, dimension, value)
    then_key = _DIMENSION_TO_ATTRIBUTION_KEY.get(dimension)
    then_total = sum((r.get("delivered_impressions") or 0)
                     for r in (then_attribution_dict or {}).get(then_key) or [])
    now_total = sum(r.delivered_impressions
                    for r in _optimization_dimension_rows(now_attribution, dimension))
    then_impressions = (then_row or {}).get("delivered_impressions") or 0
    now_impressions = now_row.delivered_impressions if now_row else 0
    return {
        "dimension": dimension, "value": value,
        "final_text": entry.get("final_text"),
        "delivered_impressions_then": then_impressions,
        "delivered_impressions_now": now_impressions,
        "share_then": (then_impressions / then_total) if then_total else None,
        "share_now": (now_impressions / now_total) if now_total else None,
        "campaign_rate_then": (then_attribution_dict or {}).get("attributed_rate"),
        "campaign_rate_now": now_attribution.attributed_rate,
        "found_now": now_row is not None,
    }


def optimizations_in_effect(prior_reports, now_attribution):
    """(in_effect_values, in_effect_facts) for an ORDINARY (non-wrap)
    report. `prior_reports` is every prior logged report for this
    advertiser, OLDEST FIRST (app.py's own `prior_periods` convention) --
    only the MOST RECENT one's own accepted optimizations are "in effect"
    here; a report is a snapshot against last month, not the whole history
    (that's `optimization_history`, the wrap's own job, below).

    `in_effect_values` is a `{(dimension, value), ...}` set for
    `optimization_candidates()`'s own exclusion -- a value already acted on
    is measured, never re-discovered as a new candidate. `in_effect_facts`
    is the measured list this function computes unconditionally (see
    `optimization_candidates`'s own "level == none" docstring paragraph for
    why this never gates on the current report's level).
    """
    if not prior_reports:
        return set(), []
    latest_report_json = prior_reports[-1].get("report_json") or {}
    accepted = accepted_optimizations_from_report_json(latest_report_json)
    then_dict = latest_report_json.get("attribution")
    facts = [measure_optimization_effect(entry, then_dict, now_attribution) for entry in accepted]
    values = {(e["dimension"], e["value"]) for e in accepted}
    return values, facts


def optimization_history(prior_reports, now_attribution):
    """`facts["optimization_history"]` for a WRAP report -- every accepted
    optimization across EVERY prior report, in chronological order, each
    measured against the wrap's own (final) export -- the full journey,
    not just the last step. `prior_reports` oldest-first."""
    history = []
    for report_row in prior_reports:
        report_json = report_row.get("report_json") or {}
        headline = report_json.get("headline_facts") or {}
        then_dict = report_json.get("attribution")
        for entry in accepted_optimizations_from_report_json(report_json):
            measured = measure_optimization_effect(entry, then_dict, now_attribution)
            measured["period_start"] = headline.get("period_start")
            measured["period_end"] = headline.get("period_end")
            history.append(measured)
    return history


def series_summary_facts(series_period_facts):
    """`facts["series"]` for a WRAP report (cross-month evidence work,
    item 6, "wrap reads whole series") -- one row per PRIOR linked period
    (oldest first; the wrap's own current export is `facts["headline"]`
    already and isn't repeated here), each `{"period_start", "period_end",
    "attributed_rate", "delivered_impressions", "attributed_unique_
    visitors"}`. Lets a wrap's own takeaways span the whole flight ("rate
    held steady across all five months") rather than only ever comparing
    this month to last, which is all `momentum`/`prior_periods` alone can
    do. None (never an empty list) with no linked series -- a standalone
    wrap has nothing to summarize here, same convention as `momentum_
    deltas`.
    """
    if not series_period_facts:
        return None
    return [{"period_start": pf.get("period_start"), "period_end": pf.get("period_end"),
            "attributed_rate": pf.get("campaign_rate"),
            "delivered_impressions": pf.get("campaign_delivered"),
            "attributed_unique_visitors": pf.get("campaign_visitors")}
           for pf in series_period_facts]


_SERIES_RECONCILIATION_MATERIAL_DIFF = 0.10


def series_reconciliation_facts(attribution, series_period_facts):
    """Wrap-vs-series-sum reconciliation (item 6) -- a wrap's own export
    typically covers the WHOLE flight in one fresh pull, which should
    roughly equal the SUM of delivered/attributed impressions already
    reported, period by period, across the series that led up to it. A
    material disagreement (`_SERIES_RECONCILIATION_MATERIAL_DIFF`, the
    same 10%-ish order of magnitude every other "is this real" floor in
    this module uses) is worth NAMING to the rep -- a late-arriving month,
    a re-pull that used a different date range, or a genuine data problem
    -- never silently absorbed into whichever number happens to be shown.

    None (not a dict of Nones/zeroes) with no linked series -- there is
    nothing to reconcile a standalone report's own numbers against.
    `delivered`/`attributed` each carry `wrap_total`, `series_sum` (the
    prior periods' own totals, NOT including this wrap export itself --
    reconciling the wrap against what came before it, not against its own
    number), `relative_diff_pct`, and `material` (the flag a takeaway/
    thread would actually act on).
    """
    if not series_period_facts:
        return None

    def _reconcile(wrap_total, series_sum):
        if not series_sum:
            return {"wrap_total": wrap_total, "series_sum": series_sum,
                   "relative_diff_pct": None, "material": False}
        diff = abs(wrap_total - series_sum) / series_sum
        return {"wrap_total": wrap_total, "series_sum": series_sum,
               "relative_diff_pct": diff, "material": diff >= _SERIES_RECONCILIATION_MATERIAL_DIFF}

    series_delivered = sum(pf.get("campaign_delivered") or 0 for pf in series_period_facts)
    series_attributed = sum(pf.get("campaign_attributed") or 0 for pf in series_period_facts)
    return {
        "periods_reconciled": len(series_period_facts),
        "delivered_impressions": _reconcile(attribution.delivered_impressions, series_delivered),
        "attributed_impressions": _reconcile(attribution.attributed_impressions, series_attributed),
    }


def pick_breakdown_dimension(attribution, dimension_override=None, delivery=None):
    """(dimension_label, rows) -- the ONE breakdown table this slide shows.
    Market wins whenever the export has more than one, and is never
    overridable -- there is nothing to judge when the data itself already
    has more than one market to show. Otherwise `dimension_override`
    ("Audience"/"Creative"), when it names a dimension this export actually
    has rows for, is Phase 4's Claude-driven judgment call replacing the
    heuristic below -- an override naming a dimension with nothing to show
    is ignored rather than fabricating rows that don't exist. With no
    override (Claude unreachable, or a rep hasn't drafted), falls back to
    the deterministic stand-in: creative only pre-empts audience when it's
    genuinely the standout -- at least two creatives ran AND the leader's
    attributed rate beats the runner-up's by 50%+.
    """
    markets = campaign_market_rows(attribution)
    # Audiences that ran one after another are never set side by side.
    audiences = ([] if audiences_sequential(attribution, delivery)
                 else substantive_rows(attribution.by_audience))
    creatives = (substantive_rows(attribution.by_creative)
                 if creative_rates_comparable(attribution, delivery) else [])
    if len(markets) > 1:
        return "Market", markets
    if dimension_override == "Audience" and len(audiences) > 1:
        return "Audience", audiences
    if dimension_override == "Creative" and len(creatives) >= 2:
        return "Creative", creatives
    creatives = sorted(creatives, key=lambda r: r.attributed_rate, reverse=True)
    if len(creatives) >= 2 and creatives[0].attributed_rate >= creatives[1].attributed_rate * 1.5:
        return "Creative", creatives
    if len(audiences) > 1:
        return "Audience", audiences
    if len(creatives) > 1:
        return "Creative", creatives
    if attribution.by_audience:
        return "Audience", attribution.by_audience
    return "Market", attribution.by_market


# St. James review, 2026-10-09: a breakdown row under this share of its
# dimension's impressions is spillover, not a comparison (Baltimore: 6% of a
# campaign bought on two DC-area ZIP lists). It's left off the table, and a
# dimension needs two rows above it to be a breakdown at all.
BREAKDOWN_MIN_ROW_SHARE = 0.10


# Markets follow their own rule, not BREAKDOWN_MIN_ROW_SHARE (multi-audience
# bank review, 2026-11): the 10% row floor dropped the campaign's TOP market
# (9.2% of impressions, the highest attributed rate) as "spillover", and the
# narrative then counted seven markets beside a four-row table. A market is
# spillover only when it carries under SPILLOVER_MAX_SHARE of impressions AND
# sits outside the targeting; anything with meaningful delivery is a market
# the campaign ran in, whatever a proposal's DMA list says.
SPILLOVER_MAX_SHARE = 0.02
MARKET_ROW_LIMIT = 8   # every non-spillover market fits the breakdown table


def targeted_markets(targeted_zips=None, delivery=None):
    """Market keys the campaign targeted, or None when that can't be known:
    the linked proposal's resolved ZIPs when there are any; else, when the
    delivery file's geos are ZIP-option lists (delivery only reaches bought
    ZIPs), the markets of its delivered ZIPs."""
    zips = list(targeted_zips or [])
    if not zips and delivery is not None and _get(delivery, "zip_option_geos"):
        zips = list((_get(delivery, "delivery_map") or {}).keys())
    if not zips:
        return None
    resolution = geo_resolver.zips_to_markets([str(z).zfill(5) for z in zips])
    return set(resolution.resolved or []) or None


def _first_word(name):
    words = re.findall(r"[a-z]+", str(name or "").lower())
    return words[0] if words else ""


def _in_targeting(label, targeted):
    """Whether an export market label ("NORFOLK-PORTSMTH-NEWPT NWS") is one
    of the targeted market keys. The export abbreviates names the lookup
    spells out, so they're matched on the first word ("norfolk"); only ever
    consulted for a market already under SPILLOVER_MAX_SHARE."""
    word = _first_word(label)
    for key in targeted:
        name = (market_lookup.market_name(key) if market_lookup.available() else None) or key
        if word and word == _first_word(name.replace("_", " ")):
            return True
    return False


def is_spillover_market(row, total, targeted=None):
    """Under SPILLOVER_MAX_SHARE of the campaign's impressions and not a
    targeted market. With no targeting known, the share alone decides."""
    if not total or row.delivered_impressions / total >= SPILLOVER_MAX_SHARE:
        return False
    if targeted is None:
        return True
    return not _in_targeting(row.label, targeted)


def with_targeting(attribution, targeted_zips=None, delivery=None):
    """A copy of `attribution` carrying its targeted markets (targeted_markets),
    so every market list built from it applies the same spillover rule."""
    if attribution is None:
        return None
    out = copy.copy(weekday_view(merge_spanish_audience(attribution, delivery), delivery))
    out.targeted_markets = targeted_markets(targeted_zips, delivery)
    out.audience_sequence = audience_sequence(out, delivery)
    if delivery is not None and not getattr(out, "audience_package", None):
        out.audience_package = audience_package_phrase(delivery)
    return out


# "Lead with" on an auto dealer's report (2026-12-14): the highlights' site
# tile leads with unique households (the default, the tile as it always was)
# or with total page views, the households under them. The same setting a
# group report's store pages have (group_story.visits_tile). Page views,
# never "visits": the export counts households per page, not sessions.
VISITS_LEAD_HOUSEHOLDS, VISITS_LEAD_PAGE_VIEWS = "households", "page_views"
VISITS_LEAD_OPTIONS = {VISITS_LEAD_HOUSEHOLDS: "Unique households",
                       VISITS_LEAD_PAGE_VIEWS: "Total page views"}


def with_visits_lead(attribution, lead):
    """A copy of `attribution` carrying the rep's "Lead with" choice
    (visits_lead); anything but total page views is the default."""
    if attribution is None:
        return None
    out = copy.copy(attribution)
    out.visits_lead = (VISITS_LEAD_PAGE_VIEWS if lead == VISITS_LEAD_PAGE_VIEWS
                       else VISITS_LEAD_HOUSEHOLDS)
    return out


def page_view_total(attribution):
    """Every page's count in the URL report, summed: page views."""
    by_url = getattr(attribution, "by_url", None) or {}
    values = by_url.values() if isinstance(by_url, dict) else [
        getattr(r, "visitors", 0) for r in by_url]
    return sum(int(v or 0) for v in values)


def visits_tile(attribution):
    """(value, label) for the highlights' site tile, or None for the
    template's own unique-visitors tile (the default)."""
    if getattr(attribution, "visits_lead", None) != VISITS_LEAD_PAGE_VIEWS:
        return None
    total = page_view_total(attribution)
    if not total:
        return None
    return (_int(total),
            f"Page views, from {_int(attribution.attributed_unique_visitors)} households")


# Banks have customers; only credit unions have members (bank wrap-up review,
# 2026-12-17). A drafted line about a bank says "customers".
_CREDIT_UNION_RE = re.compile(r"\bcredit\s+union\b|\bF?CU\b|\bfederal credit\b", re.IGNORECASE)
_BANK_RE = re.compile(r"\bbank(?:s|ing|shares|corp)?\b|\bsavings (?:and|&) loan\b|\btrust company\b",
                      re.IGNORECASE)
_MEMBER_WORDS = (
    (re.compile(r"\bmemberships\b", re.IGNORECASE), "accounts"),
    (re.compile(r"\bmembership\b", re.IGNORECASE), "account"),
    (re.compile(r"\bmembers\b", re.IGNORECASE), "customers"),
    (re.compile(r"\bmember\b", re.IGNORECASE), "customer"),
)


def bank_has_customers(client_name):
    """True for a bank that is not a credit union: its people are customers."""
    name = str(client_name or "")
    return bool(_BANK_RE.search(name)) and not _CREDIT_UNION_RE.search(name)


def customers_not_members(text, client_name):
    """`text` with member / membership wording swapped for customer / account
    wording when the client is a bank (never for a credit union, never for
    any other kind of client). Capitalization follows the word replaced."""
    if not text or not bank_has_customers(client_name):
        return text

    def swap(word):
        def inner(m):
            found = m.group(0)
            return (word.upper() if found.isupper() else
                    word.capitalize() if found[:1].isupper() else word)
        return inner
    out = str(text)
    for pattern, word in _MEMBER_WORDS:
        out = pattern.sub(swap(word), out)
    return out


def campaign_market_rows(attribution, targeted=None):
    """The markets the campaign ran in: every by_market row except spillover
    (is_spillover_market). The ONE list behind the recap, the breakdown
    table, the facts' market count and the breakdown check, so the text and
    the table always agree."""
    targeted = targeted if targeted is not None else getattr(attribution, "targeted_markets", None)
    rows = list(attribution.by_market or [])
    total = sum(r.delivered_impressions for r in rows)
    kept = [r for r in rows if not is_spillover_market(r, total, targeted)]
    # One market with 99% or more of the impressions IS the campaign: there
    # is nothing to set it against, so it is the only market, the market
    # slide drops and no sentence says it "led" (bank wrap-up review,
    # 2026-12-17: a market slide compared 380,589 impressions with 128).
    whole = [r for r in kept if total and r.delivered_impressions / total >= SINGLE_MARKET_SHARE]
    return whole or kept


SINGLE_MARKET_SHARE = 0.99


def spillover_market_rows(attribution, targeted=None):
    targeted = targeted if targeted is not None else getattr(attribution, "targeted_markets", None)
    rows = list(attribution.by_market or [])
    total = sum(r.delivered_impressions for r in rows)
    return [r for r in rows if is_spillover_market(r, total, targeted)]


# A market is judged against its OWN audience's average when audiences differ
# (multi-audience bank review, 2026-11): the old What's Next cut DC and
# Greensboro for trailing the campaign average 3x, but those were commercial-
# audience markets set beside retail-heavy ones -- the gap was the audience.
MARKET_MIX_UNKNOWN_NOTE = ("Audiences responded at different rates, and the exports don't "
                           "show which audience a market's impressions came from, so markets "
                           "aren't compared with the campaign average.")


def audience_terms(label):
    """An audience's segments as a set: the export joins them with commas,
    a proposal's targeting group lists them."""
    return frozenset(t.strip().lower() for t in str(label or "").split(",") if t.strip())


def with_market_audiences(attribution, market_audiences):
    """A copy of `attribution` carrying a linked proposal's market ->
    audiences map ({market_key: [frozenset(terms)]}), or None."""
    if attribution is None:
        return None
    out = copy.copy(attribution)
    out.market_audiences = market_audiences
    return out


def market_audience_basis(attribution):
    """How a market's rate may be judged, or None when the campaign average
    is fair (one audience, or audiences within the material-difference rule
    of each other). Otherwise {"known", "baselines": {market label: rate or
    None}, "audiences": {market label: audience label}, "note"}: a market a
    linked proposal aimed at ONE audience is judged against that audience's
    rate; any other market has no baseline and is never called above or
    below average, nor cut."""
    audiences = [r for r in (attribution.by_audience or [])
                 if r.delivered_impressions >= _OPT_MIN_IMPRESSIONS_FLOOR["market"]]
    if len(audiences) < 2:
        return None
    rates = [r.attributed_rate for r in audiences]
    low, high = min(rates), max(rates)
    if not low or (high / low - 1) < _OPT_MATERIAL_RELATIVE_DIFF:
        return None
    # One market is the whole campaign: there is no other market to set it
    # against, and a ZIP sentence naming its city isn't a market judgment
    # (community college review, 2026-11-23: every ZIP line naming
    # "Washington, DC" was stripped on a one-market campaign).
    if len(campaign_market_rows(attribution)) < 2:
        return None
    by_terms = {audience_terms(r.label): r for r in audiences}
    mapping = getattr(attribution, "market_audiences", None) or {}
    baselines, owners = {}, {}
    for market in attribution.by_market or []:
        word = _first_word(market.label)
        aimed = set()
        for key, term_sets in mapping.items():
            name = (market_lookup.market_name(key) if market_lookup.available() else None) or key
            if word and word == _first_word(name.replace("_", " ")):
                aimed.update(term_sets)
        rows = [by_terms[t] for t in aimed if t in by_terms]
        if len(aimed) == 1 and len(rows) == 1:
            baselines[market.label] = rows[0].attributed_rate
            owners[market.label] = rows[0].label
        else:
            baselines[market.label] = None
    known = any(v is not None for v in baselines.values())
    return {"known": known, "baselines": baselines, "audiences": owners,
            "note": None if known else MARKET_MIX_UNKNOWN_NOTE}


def _audience_basis_fact(attribution):
    basis = market_audience_basis(attribution)
    if basis is None:
        return None
    judged = {_dma_display_name(label): {"audience": audience_name(attribution, basis["audiences"][label]),
                                         "audience_rate": rate}
              for label, rate in basis["baselines"].items() if rate is not None}
    return {"known": basis["known"], "judged_markets": judged,
            "not_comparable": [_dma_display_name(label) for label, rate in basis["baselines"].items()
                               if rate is None],
            "note": basis["note"]}


def substantive_rows(rows):
    """The rows carrying at least `BREAKDOWN_MIN_ROW_SHARE` of their
    dimension's delivered impressions."""
    rows = list(rows or [])
    total = sum(r.delivered_impressions for r in rows)
    if not total:
        return rows
    return [r for r in rows if r.delivered_impressions / total >= BREAKDOWN_MIN_ROW_SHARE]


def creative_rates_comparable(attribution, delivery=None):
    """False when the delivery file shows the creatives ran on different
    dates -- their lifetime attributed rates then compare two different
    periods, not two creatives (`creative_comparison`)."""
    comparison = creative_comparison(attribution, delivery) if delivery is not None else None
    return comparison is None or comparison.get("lifetime_rates_comparable", True)


# Real find, Netmaker Communications review, 2026-09-22: a creative's raw
# file-derived name routinely carries the client's own name as a prefix, a
# file extension, and a trailing format/quality tag Premion's own export
# tool appends ("Netmaker Communications - Small Business Female VoIP
# 2025-HI-RES TV BROADCAST" should read "Small Business Female VoIP" on a
# client-facing slide). `clean_creative_name` strips all three, verified
# against every real creative name across MW/Cardinal/WAEPA/Netmaker before
# being wired in anywhere -- a naive "strip trailing ALL-CAPS tokens" rule
# was tried first and rejected because it would have eaten MW's own real
# creative name "MW GEOVAST" (both tokens are legitimately all-caps
# content, not metadata). The trailing-tag strip is anchored on a token
# that STARTS WITH A 4-DIGIT YEAR (or a bare 4-digit resolution tag like
# "1080") specifically so it can never fire on a name with no such token --
# from that trigger to the end of the string, every remaining token must
# also be all-uppercase/digits/hyphens, or nothing is stripped at all
# (conservative: a name like "Call 1800 Today" is left alone, since "Today"
# breaks the run).
_CREATIVE_FILE_EXT_RE = re.compile(r"\.(jpg|jpeg|png|gif|mp4|mov|wmv|avi|m4v)$", re.IGNORECASE)
_CREATIVE_LEGAL_SUFFIX_RE = re.compile(
    r"\s*,?\s*(LLC|L\.L\.C\.|Inc\.?|Incorporated|Corp\.?|Corporation|Co\.?|Company|Ltd\.?)\s*$",
    re.IGNORECASE)
_CREATIVE_TRAILING_TRIGGER_RE = re.compile(r"^\d{4}")
_CREATIVE_TRAILING_TOKEN_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]*$")


def _normalize_client_prefix(client_name):
    """"Netmaker Communications LLC" -> "Netmaker Communications" -- a
    creative filename routinely omits the legal suffix the advertiser
    record carries, so matching the raw suffix-and-all name against a
    creative would never strip anything."""
    return _CREATIVE_LEGAL_SUFFIX_RE.sub("", str(client_name or "").strip()).strip()


def _strip_creative_trailing_tag(name):
    tokens = name.split()
    for i, token in enumerate(tokens):
        if not _CREATIVE_TRAILING_TRIGGER_RE.match(token):
            continue
        if all(_CREATIVE_TRAILING_TOKEN_RE.match(t) for t in tokens[i:]):
            kept = tokens[:i]
            return " ".join(kept) if kept else name
        break
    return name


def clean_creative_name(name, client_name=None):
    """The client-facing display form of a raw creative name -- strips a
    leading client-name prefix (when `client_name` is supplied and
    genuinely matches), a trailing file extension, and a trailing format/
    quality tag (see the module comment above). Never returns an empty
    string -- falls back to the original name whenever stripping would
    leave nothing."""
    original = str(name or "").strip()
    cleaned = _CREATIVE_FILE_EXT_RE.sub("", original)
    prefix = _normalize_client_prefix(client_name)
    if prefix and cleaned[:len(prefix)].lower() == prefix.lower():
        rest = cleaned[len(prefix):]
        if rest[:1] in (" ", "-", "_", ":"):
            cleaned = rest.lstrip(" -_:").strip()
    cleaned = _strip_creative_trailing_tag(cleaned)
    cleaned = cleaned.strip()
    tokens = cleaned.split()
    if len(tokens) > 1 and _CREATIVE_CODE_TOKEN_RE.match(tokens[0]):
        cleaned = " ".join(tokens[1:])
    return cleaned or original


def breakdown_rows(rows, limit=6):
    """`_attributed_raw` rides alongside the formatted `attributed` string so
    a caller building a chart from these SAME rows can't drift out of sync
    with what the table shows -- the ordering/limiting happens exactly
    once, here, not re-derived a second time from the unsorted input.

    `conv_rate` is always computed (cheap, and every `AttributionRow`
    already carries `conversion_rate`, real or a harmless zero) -- whether
    it's actually shown is the caller's call, made by whether "conv_rate"
    is in the `fields` list handed to `_fill_named_table`, not by anything
    computed here."""
    ordered = sorted(rows, key=lambda r: r.attributed_impressions, reverse=True)[:limit]
    return [{"label": r.label, "delivered": _int(r.delivered_impressions),
            "attributed": _int(r.attributed_impressions), "rate": _pct(r.attributed_rate),
            "conv_rate": _pct(r.conversion_rate),
            "_attributed_raw": r.attributed_impressions}
           for r in ordered]


# ---------------------------------------------------------------------------
# Cross-month evidence (ATTRIBUTION_REPORT_PLAN.md, 2026-09-18 -- "the
# engine must never optimize on one month when more exist"). period_facts
# is the dimension-level snapshot stored on EVERY logged report
# (report_json["period_facts"]) -- headline_facts is top-line only, and
# this is the raw material both the optimization engine's cross-period
# consistency check and a re-parse-free wrap need. Additive jsonb, no DDL.
# ---------------------------------------------------------------------------

# "publisher" (never "channel") to match OPTIMIZATION_DIMENSIONS verbatim --
# period_facts's whole purpose is feeding the optimization engine's own
# per-dimension consistency check, so it has to speak the engine's own
# dimension names, not reinvent one for the same `by_channel` attribute.
PERIOD_FACTS_DIMENSIONS = ("zip", "creative", "market", "day_of_week", "publisher", "audience")

_PERIOD_FACTS_TO_ATTR_KEY = {
    "zip": "by_zip", "creative": "by_creative", "market": "by_market",
    "day_of_week": "by_day_of_week", "publisher": "by_channel", "audience": "by_audience",
}


def period_facts_for_report(attribution, analyst=None, delivery=None):
    """The dimension-level snapshot to store alongside `headline_facts` at
    log time -- `report_json["period_facts"]`. One list per dimension
    (`PERIOD_FACTS_DIMENSIONS`), each row `{"label", "delivered",
    "attributed", "rate", "share"}` -- `share` is that row's own delivered
    impressions over the DIMENSION's own total (the same per-dimension
    percentage `ZIP_MIN_SHARE` already judges zips by), never a cross-
    dimension share. `campaign_rate`/`campaign_delivered` are this
    period's own baseline, read back by series analysis instead of
    re-deriving it every time. `intent` is `intent_facts()`'s own reach-
    basis classes (2026-09-17 correction), so a cross-month intent
    comparison is possible later with no re-parse.

    Backfilling an already-logged report: re-parse its stored export (a
    real file must still exist locally or in the reports bucket) and call
    this the same way Generate does -- there's no DB-only reconstruction,
    since the raw AttributionRow data was never stored before this shipped.
    """
    facts = {"campaign_rate": attribution.attributed_rate,
             "campaign_delivered": attribution.delivered_impressions,
             "campaign_attributed": attribution.attributed_impressions,
             "campaign_visitors": attribution.attributed_unique_visitors,
             # Same fields, same source, as `report_headline_facts` -- so a
             # month-over-month/series-trend read never needs a second
             # fetch of the row's own `headline_facts` just to get a date.
             "period_start": (str(report_period(attribution, delivery)[0])
                              if report_period(attribution, delivery)[0] else None),
             "period_end": (str(report_period(attribution, delivery)[1])
                            if report_period(attribution, delivery)[1] else None)}
    for dimension, attr_key in _PERIOD_FACTS_TO_ATTR_KEY.items():
        rows = getattr(attribution, attr_key, None) or []
        total = sum(r.delivered_impressions for r in rows) or 1
        facts[dimension] = [
            {"label": r.label, "delivered": r.delivered_impressions,
             "attributed": r.attributed_impressions, "rate": r.attributed_rate,
             "share": r.delivered_impressions / total}
            for r in rows
        ]
    facts["intent"] = intent_facts(attribution)["classes"]
    # D4 (wrap-up bank review, 2026-11-30): each page's own visitors, so the
    # next report in the series can say "up from N through October".
    facts["pages"] = [{"label": r["label"], "visitors": int(r["visitors"])}
                      for r in sorted(page_rows(attribution), key=lambda r: -r["visitors"])[:40]]
    if analyst:
        # Kept for later cross-report analysis only -- never shown, never
        # cited. Stores keyed by DOMAIN, the identity that survives a rename.
        domains = analyst_import.site_domains(analyst)
        facts["analyst"] = {
            "visit_bands": analyst_import.visit_band_facts(analyst),
            "look_to_book_pct": (analyst.get("totals") or {}).get("look_to_book_pct"),
            "stores": [{"domain": domains.get(site_id), "vehicles_viewed": s.get("vehicles_shopped"),
                        "vehicles_sold": s.get("vehicles_sold"),
                        "look_to_book_pct": s.get("look_to_book_pct")}
                       for site_id, s in (analyst.get("by_site") or {}).items()
                       if domains.get(site_id)
                       and analyst_import.store_has_vehicle_data(analyst, site_id, s)],
        }
    return facts


def _row_fact(row, label=None):
    """An AttributionRow reduced to the plain numbers a facts payload can
    hand the model -- label plus every raw figure, never a pre-formatted
    string, so the model quotes a number and Python's own _int/_pct
    formatters (the same ones every deterministic slide uses) are what
    actually put it on the deck. `label` overrides `row.label` when given
    -- the display-cleaned form (`_dma_display_name`/`clean_creative_name`)
    for a market/creative row, so the model never sees the raw export
    string to (correctly, per its own facts-only contract) quote back."""
    return {"label": label if label is not None else row.label,
            "delivered_impressions": row.delivered_impressions,
            "attributed_impressions": row.attributed_impressions,
            "attributed_rate": row.attributed_rate}


def build_facts_payload(attribution, delivery, *, goals=None, notes=None, include_conversions=False,
                        budget=None, proposal_flight_label=None, proposal_geography_label=None,
                        ott=None, vertical=None, conversion_definition=None, prior_periods=None,
                        plan_vs_actual=None, optimizations=None, zip_groups=None,
                        optimization_history_facts=None,
                        not_yet_live=None, within_flight_trend=None, series_period_facts=None,
                        show_momentum=True, polk=None, polk_projected=False, polk_roi=None,
                        cost_per_visit=None, client_name=None, analyst=None,
                        compare_locations=False, page_overrides=None, creative_names=None,
                        sports_attribution=None, sports_label=None, sports_only=False,
                        targeted_zips=None, analyst_client_stores=None, store_lead=None,
                        audience_shift_min_points=None, report_type=None, zip_group_map=None,
                        campaign_attributions=None):
    """The complete, Python-computed facts payload Phase 4 hands the model,
    alongside the campaign goals and any rep notes -- app.py's
    `build_attribution_prompt` needs nothing else. Every value here is a raw
    number/string derived straight from the parsed export(s), or one of this
    module's own row/table helpers (`top_url_rows`, `top_zip_rows`,
    `intent_facts`, `breakdown_rows`) -- never a number invented for the
    model. The facts-only contract (ATTRIBUTION_REPORT_PLAN.md Phase 4):
    the model SELECTS which of these to mention and PHRASES the sentence;
    it does not compute a number that isn't sitting in this dict somewhere.

    `include_conversions` is the caller's call (same contract as
    `build_report_deck`'s own parameter of the same name) -- pass True only
    when BOTH `attribution.has_conversions` and the rep's own toggle are
    true. When False, "conversions" is None and every other section
    (`intent`, `top_pages`, `zip`) carries no conversion figures at all --
    the model must never even see them to accidentally mention, matching
    WAEPA's "no half-states" rule.

    `intent` is `intent_facts()`'s full, unfolded precision -- never
    `intent_summary_rows()`'s folded table -- because the URL slide's whole
    point is connecting a class the folded table would round away (an 8-visit
    lead-intent class) to a stated goal. `market`/`audience`/`creative` each
    carry every row, not just `breakdown_rows`'s capped/sorted table, so the
    model can cite a segment that isn't in the slide's own table too (e.g. a
    highlight bullet naming the top audience segment while the breakdown
    slide happens to be showing markets).

    `goals`/`notes` ride along in the same dict purely so one object is the
    complete input to one prompt call -- they are echoed back exactly as
    given, never interpreted here. `notes` is optional and may be empty:
    Phase 4's design rule is that a report can always be drafted from goals
    and computed facts alone; notes only add rep-supplied context on top.

    `headline`.`delivered_impressions` is OTT + live sports COMBINED
    whenever a sports block is present (`combined_headline_impressions`) --
    the one number the model is told is "impressions delivered." `live_sports`
    (None when the delivery file carries no sports block) carries the
    sports-only figures separately, so a drafted `live_sports_narrative` can
    still name the sports-specific numbers without recomputing anything.

    `budget` (ATTRIBUTION_REPORT_PLAN.md Phase 5) is the linked proposal's
    OWN full-flight total, in dollars -- there is no recap slot for it (a
    client already knows what they spent); it exists purely so Python can
    compute `facts["budget"]["cost_per_attributed_visit"]`/
    `["cost_per_conversion"]`, the derived figures WAEPA's own notes asked
    the reporting to show, as facts the model may cite like any other.
    `cost_per_conversion` is None unless `include_conversions` and the
    export genuinely has conversions -- the same "no half-states" rule the
    conversions layer already follows. `facts["budget"]` is None (never a
    half-filled dict) with no proposal linked, matching `delivery`/
    `live_sports`'s own None-when-absent convention.

    `proposal_flight_label`/`proposal_geography_label` (also Phase 5) ride
    into `facts["proposal"]` purely so the model can compare a rep's own
    note against the LINKED PROPOSAL's stated flight/geography, not just
    the export's computed facts -- the same "notes never override a fact,
    the disagreement is named in goal_alignment_notes instead" precedence
    rule this prompt already applies to every other fact here. Neither
    token is filled from the model's own kwargs; FLIGHT_LABEL/GEOGRAPHY_LABEL
    are always Python-derived (see `build_report_deck`'s own
    `geography_names_override`) -- this section exists only so a
    contradiction can be NOTICED, never so one could be introduced.

    `facts["response_profile"]` (`response_profile_facts`, ATTRIBUTION_
    REPORT_PLAN.md, 2026-09-10) is unconditional -- recency/referral/day-
    of-week were already parsed and never surfaced; this is what lets the
    existing highlight/takeaway rules cite them even before the new
    report:response_profile slide exists to show them directly.

    `ott` (also 2026-09-10, optional) is an already-parsed `attribution_
    import.OTTRetargetingExport` from a THIRD, separate export -- never
    part of the attribution/delivery pair. `facts["ott_retargeting"]` is
    None when it's not supplied, matching `delivery`/`live_sports`'s own
    convention.

    Highlights/Takeaways rework additions (all optional, all None/absent by
    default -- app.py supplies them once it has them):

    `vertical` (a plain string, the app's own vertical label or None) is
    stored as `facts["vertical"]` -- literally `"unknown"` when None, never
    guessed. `facts["benchmark"]` is computed from it here via
    `attribution_benchmarks.benchmark_facts` against this campaign's own
    `attributed_rate`/`attributed_unique_visitor_rate` -- callers never
    import `attribution_benchmarks` themselves. **The whole "benchmark"
    subtree must stay out of `app._attr_payload_numbers`'s traced-number
    set** -- the benchmark row's own percentage is context, never a
    citable campaign fact.

    `conversion_definition` (a rep-typed string, or None) rides straight
    into `facts["conversion_definition"]` -- what the export's conversion
    figure actually means for this client ("application starts"), so the
    model can name it instead of the generic word.

    `prior_periods` (a list of this same module's own `report_headline_
    facts()` dicts, oldest-first, or None) rides straight into
    `facts["prior_periods"]` -- the account's own trend, pulled from
    previously logged reports for the same advertiser (app.py's job; this
    module never touches the database).

    `plan_vs_actual` (`plan_vs_actual_facts()`'s own return, or None) rides
    straight into `facts["plan_vs_actual"]` -- gated entirely by the rep's
    own toggle in app.py, since this is never a thread on its own unless a
    stated goal names it (same gating as delivery metrics, below).

    `optimizations` (`optimization_candidates()`'s own return, or None) --
    the deterministic optimization engine (ATTRIBUTION_REPORT_PLAN.md Phase
    6). Computed in app.py from the rep's own level/dimension toggles and
    handed in here unchanged (already filtered to accepted/edited-only, and
    already carrying an `"in_effect"` key of `optimizations_in_effect()`'s
    own measured list, when app.py added one); None when the rep hasn't
    enabled it for this report. See `optimization_candidates`'s own
    docstring for the shape.

    `optimization_history_facts` (`optimization_history()`'s own return, or
    None) -- the WRAP-only full chain of every accepted optimization across
    the flight, each measured against THIS report's own export. Rides into
    `facts["optimization_history"]` unchanged; None for an ordinary
    (non-wrap) report, which uses `optimizations["in_effect"]` instead (one
    prior month, not the whole flight).

    `polk` (an already-parsed `polk_import.PolkExport`, or None -- Phase 7)
    is an outcome measure (did the campaign drive registrations/sales), not
    a delivery dimension to cut -- there is no optimization hook for it.
    `facts["polk"]` is None when not supplied, matching every other
    optional export's own convention. `polk_projected` (the rep's own
    "Project for match rate" toggle, default off) controls whether
    `facts["polk"]` carries `projected_matched_households`/
    `projected_target_dealer_sales` (via `project_for_match_rate`) --
    present only when the toggle is on, so the model can never accidentally
    cite a projected figure the rep hasn't asked to see; either way, the
    RAW matched figures and the match rate itself are always present, so a
    thread can state plainly that they're a floor. A goal thread only when
    a stated goal mentions sales/registrations/conversions to a dealer; a
    signal thread otherwise (the prompt names this).

    Phase 8 additions to `facts["polk"]` (unaffected by whether ROI is on):
    `msrp_sold` (`total_msrp_sold`) and `roi` (`polk_roi` -- app.py's own
    already-computed `compute_roi` result, or None when the toggle is off
    or there's no cost yet; present verbatim, since it already carries
    gross_profit/net_return/multiple/cost as plain numbers for the model to
    cite, not a pre-formatted string). `polk` itself is assumed ALREADY
    NORMALIZED for months-covered by the caller -- see `_fill_automotive_
    registrations`'s own note; this function performs no division either.

    `cost_per_visit` (`compute_cost_per_visit`'s own return, or None --
    independent of Polk, live for every report with a linked proposal)
    rides into `facts["cost_per_visit"]` unchanged. **Never blended**: the
    dict carries `ctv_per_visit`/`retargeting_per_click` as two separate
    keys, and the model must cite them in separate clauses, exactly the
    same discipline the deck-side caption (`_fill_highlights`) already
    follows -- this is stated in the prompt, not enforced here.

    `client_name` (item 5, 2026-09-22 review) is used only to clean a
    creative's own display name (`clean_creative_name`) before it enters
    "creative"."rows"/"top" -- the model sees exactly the same label the
    deck itself will show, never the raw file-derived name. `market`'s own
    rows go through `_dma_display_name` unconditionally (no client name
    needed for that one).

    `analyst` (an `analyst_import.parse_analyst_facts` dict, or None) is
    the Auto-Sales Analyst's facts export -- already period-gated by the
    caller, so a non-overlapping file never reaches here. `facts["analyst"]`
    is `analyst_import.payload_facts`'s compact slice, None when absent.
    """
    # Live Sports attribution (2026-11): a sports-only report reads the
    # sports export as its main attribution, without its day-of-week rows
    # (they follow the game schedule); see build_report_deck.
    full_delivery = delivery
    if sports_only:
        attribution = sports_view(attribution)
        sports_attribution = attribution
        delivery = sports_core_delivery(full_delivery)
    elif sports_attribution is not None:
        sports_attribution = sports_view(sports_attribution)
    attribution = with_vertical(attribution, vertical)
    if sports_attribution is not None and not sports_label:
        sports_label = (attribution_import_sports_label(full_delivery.live_sports)
                        if live_sports_applies(full_delivery) else "Live Sports")

    # Targeting (and the Spanish-language merge) first, so every figure below
    # -- the top audience included -- reads the audiences the deck shows.
    attribution = with_targeting(attribution, targeted_zips, delivery)
    attribution = with_offer_pages(attribution, ott)
    dimension, _rows = pick_breakdown_dimension(attribution, delivery=delivery)
    market_rows = [_row_fact(r, label=_dma_display_name(r.label)) for r in attribution.by_market]
    # St. James review, 2026-10-09: two creatives' LIFETIME rates compare two
    # different periods when they ran on different dates -- the model gets
    # the shared-dates comparison instead, never the lifetime rates.
    comparison = creative_comparison(attribution, delivery, client_name=client_name,
                                     creative_names=creative_names)
    display_names = creative_names_for(attribution, delivery, client_name, creative_names)
    rates_comparable = comparison is None or comparison.get("lifetime_rates_comparable", True)
    creative_rows = [_row_fact(r, label=display_names.get(r.label)
                               or clean_creative_name(r.label, client_name))
                     for r in attribution.by_creative]
    if not rates_comparable:
        creative_rows = [{"label": r["label"], "delivered_impressions": r["delivered_impressions"]}
                         for r in creative_rows]
    goal_groups = goal_page_groups(attribution, goals, notes, vertical=vertical)
    zip_rows, _dropped_zips, zips_qualified = zip_slide_rows(
        attribution, include_conversions=include_conversions)
    trend = trend_facts(attribution, delivery)
    top_audience = (max(attribution.by_audience, key=lambda r: r.attributed_impressions)
                    if attribution.by_audience else None)
    _targeted = attribution.targeted_markets
    _sequence = getattr(attribution, "audience_sequence", None) or []
    _sequence_dates = {u["raw"]: _day_span_label(u["start"], u["end"]) for u in _sequence}
    facts = {
        "goals": list(goals or []),
        "notes": (notes or "").strip(),
        "headline": {
            "delivered_impressions": combined_headline_impressions(attribution, delivery),
            "attributed_unique_visitors": attribution.attributed_unique_visitors,
            "attributed_unique_visitor_rate": attribution.attributed_unique_visitor_rate,
            "attributed_rate": attribution.attributed_rate,
        },
        # When the campaign actually ran -- the delivery file's own flights.
        # The gaps between them are never a fact to narrate (2026-12-17).
        "period": {
            "label": report_period_label(attribution, delivery),
            "flights": [{"dates": span_label(f["start"], f["end"])}
                        for f in campaign_flights(delivery)],
            "dark_gaps": (trend or {}).get("dark_gaps") or [],
        },
        "audience": {
            # One audience followed another (audience_sequence): there is no
            # top audience, and each row says when it ran.
            "top": (_row_fact(top_audience, label=audience_name(attribution, top_audience.label))
                    if top_audience and not _sequence else None),
            "rows": [dict(_row_fact(r, label=audience_name(attribution, r.label)),
                          **({"ran": _sequence_dates[r.label]} if r.label in _sequence_dates
                             else {}))
                     for r in attribution.by_audience],
            **({"ran_one_after_another": True,
                "note": "These audiences ran at different times, one after the other. Never "
                        "compare their rates, rank them or name a top audience; say what the "
                        "rate was in each flight (wrapup.by_flight)."} if _sequence else {}),
        },
        "market": {
            # The markets the table shows (campaign_market_rows), so "N markets" in the
            # narrative is the table's own count.
            "count": len(campaign_market_rows(attribution, _targeted)),
            "top": (max(market_rows, key=lambda d: d["attributed_impressions"])
                   if market_rows else None),
            "rows": market_rows,
            # Markets under BREAKDOWN_MIN_ROW_SHARE of impressions are
            # spillover, never a finding or a comparison.
            "spillover": [_dma_display_name(r.label)
                          for r in spillover_market_rows(attribution, _targeted)],
            # Audiences that differ (market_audience_basis): which markets may
            # be compared at all, and against what. None = the campaign
            # average is fair.
            "audience_basis": _audience_basis_fact(attribution),
        },
        "creative": {
            "top": (max(creative_rows, key=lambda d: d["attributed_rate"])
                   if creative_rows and rates_comparable else None),
            "rows": creative_rows,
            "lifetime_rates_comparable": rates_comparable,
        },
        "creative_comparison": ({**comparison,
                                 "qualifies_for_test": creative_comparison_qualifies(comparison)}
                                if comparison and not rates_comparable else None),
        "breakdown": {
            # None (not a value) when there's a genuine judgment call to
            # make -- Phase 4's own "breakdown_dimension" schema field only
            # means anything in that case. Forced when the export already
            # has more than one substantive market: there is nothing to judge.
            "dimension_forced": (dimension if len(campaign_market_rows(attribution, _targeted)) > 1
                                 else None),
            "audience_available": len(substantive_rows(attribution.by_audience)) > 1,
            "creative_available": (len(substantive_rows(attribution.by_creative)) >= 2
                                   and rates_comparable),
            # NWFCU review, 2026-09-17: False when every dimension tops out
            # at one row -- the slide itself is dropped entirely
            # (attribution_breakdown_applies), so there's no table for a
            # "breakdown_dimension" pick or an attribution_narrative about
            # a comparison to describe.
            "applies": attribution_breakdown_applies(attribution, delivery),
        },
        # Pages grouped by what the goal names (St. James review, 2026-10-09)
        # -- "visit_share" is the one figure a group carries; its "pages"
        # carry their OWN visitor counts. A group's summed page-visit count
        # stays out: it adds pages together (a live draft quoted "114 page
        # visits reached a confirmation page" off it).
        # St. James round 2: no page-visit percentages either -- a group is
        # its pages, each with its own visitor count.
        "intent": {"classes": [{k: v for k, v in c.items() if k not in ("visits", "visit_share")}
                               for c in goal_groups["classes"]],
                   "noise_visits": goal_groups["noise_visits"]},
        "goal_terms": [t["label"] for t in goal_terms(goals, notes, attribution)],
        "goal_locations": goal_locations(goals, notes, attribution, delivery),
        # Only when the rep turned on "Compare locations": each step's page
        # visits split by the location the page names.
        "goal_path_by_location": (
            {"locations": goal_locations(goals, notes, attribution, delivery)[:2],
             "split": goal_path_location_split(
                 goal_path_combined(attribution, goals, notes, vertical=vertical,
                                    delivery=delivery, overrides=page_overrides),
                 goal_locations(goals, notes, attribution, delivery)[:2])}
            if compare_locations and len(goal_locations(goals, notes, attribution, delivery)) >= 2
            else None),
        # One row per real page, each with its own visitor count -- never a
        # sum of pages, never a percentage.
        "top_pages": [{"label": r["label"], "visitors": int(str(r["visits"]).replace(",", "")),
                       **({"converted": r["converted"]} if "converted" in r else {}),
                       **({"goal_match": True} if r.get("goal_match") else {})}
                      for r in top_url_rows(attribution, limit=8,
                                            include_conversions=include_conversions,
                                            goal_keywords=extract_goal_keywords(goals, notes),
                                            vertical=vertical)],
        # The goal path, combined across locations (St. James URL redesign):
        # each step's "page_visits" is a SUM of pages -- "page visits", never
        # "visitors"; each of its "top_pages" is one page -- "visitors".
        "goal_path": [{"step": st["step"], "page_visits": st["page_visits"],
                       "top_pages": [{"label": pg["label"], "visitors": pg["visitors"]}
                                     for pg in st["pages"][:3]]}
                      for st in goal_path_combined(attribution, goals, notes, vertical=vertical,
                                                   delivery=delivery, overrides=page_overrides)],
        "confirmation_pages": confirmation_pages(attribution, goals, notes, vertical,
                                                 page_overrides),
        # Specific, Python-written lines about THIS campaign's own pages --
        # what the confirmation step was made of, the busiest sign-up and
        # pricing pages. The URL bullets draw from these.
        "goal_path_details": goal_path_bullets(goal_path_combined(
            attribution, goals, notes, vertical=vertical, delivery=delivery,
            overrides=page_overrides)),
        "path_noun": path_noun(goals, notes, conversion_definition),
        "zip": {
            "baseline_rate": attribution.attributed_rate,
            # dropped_zips ignored here -- the model reads only real,
            # placed rows; the deck-side caller is what logs the drop.
            # EXACTLY the zip slide's own table (`zip_slide_rows`): zips at
            # 1.2x the average or better on real volume, by multiple --
            # or, with none, the highest-volume zips ("qualified": false).
            "rows": zip_rows,
            "qualified": zips_qualified,
            # The slide's ZIP-group line: >=1.2x and <=0.5x groups' count and
            # shares (Python-computed, quoted as written).
            "group_summary": zip_group_summary(attribution),
            # Where the qualifying ZIPs sit (counties), for the ZIP
            # narrative to interpret rather than recap the table.
            "cluster": zip_cluster(zip_rows) if zips_qualified else None,
            # The ELIGIBILITY floor, not a fact about any zip -- ZIP_MIN_SHARE
            # decides which zips reached "rows" at all; it must never be
            # narrated back as if it were a real per-zip observation ("both
            # carrying more than 1% share" restates the selection rule, not
            # a finding). "_internal" keys are excluded from the facts-only
            # checker's traced-number set the same way "benchmark" is -- see
            # app._attr_payload_numbers.
            "_internal_min_share_pct": ZIP_MIN_SHARE,
        },
        "trend": trend,
        "delivery": None,
        "live_sports": None,
        "conversions": ({
            "attributed": attribution.attributed_conversions,
            "sales_amount": attribution.sales_amount or None,
            "rate_of_attributed_impressions": (
                attribution.attributed_conversions / attribution.attributed_impressions
                if attribution.attributed_impressions else None),
        } if include_conversions and attribution.has_conversions else None),
        "budget": ({
            "total": budget,
            # The "Include CPV" toggle owns cost per visitor (St. James
            # review, 2026-10-09): off means the figure appears nowhere,
            # not even as a budget-derived fact the model could cite.
            "cost_per_attributed_visit": (
                budget / attribution.attributed_unique_visitors
                if attribution.attributed_unique_visitors and cost_per_visit else None),
            "cost_per_conversion": (
                budget / attribution.attributed_conversions
                if include_conversions and attribution.has_conversions
                and attribution.attributed_conversions else None),
        } if budget else None),
        "proposal": ({
            "flight_label": proposal_flight_label or None,
            "geography_label": proposal_geography_label or None,
        } if (proposal_flight_label or proposal_geography_label) else None),
        "vertical": vertical or "unknown",
        "benchmark": attribution_benchmarks.benchmark_facts(
            vertical, attribution.attributed_rate, attribution.attributed_unique_visitor_rate),
        "conversion_definition": (conversion_definition or None),
        "prior_periods": list(prior_periods or []),
        "plan_vs_actual": plan_vs_actual,
        "optimizations": optimizations,
        # Round 3 (2026-09-22 review), item 3: ZIP-level optimization is
        # GROUPS now, a separate key from "optimizations" -- see
        # `zip_optimization_groups`'s own docstring for the engine side.
        # `zip_groups` (the caller's already-resolved accept/edit/decline
        # list, `app._resolve_zip_group_decisions`'s own "final_groups"
        # return) is [] rather than None when nothing qualified, matching
        # "optimizations"."candidates"'s own empty-list-not-null contract.
        "zip_groups": zip_groups or [],
        "optimization_history": optimization_history_facts,
        # NWFCU review, 2026-09-17: a product bought and scheduled to start
        # later in the flight is neither "not yet activated" (that phrasing
        # reads as broken/forgotten) nor a candidate for What's Next to
        # recommend "adding" (it's already sold) -- it's a fact the
        # narrative states plainly. [{"product", "starts"}, ...] or None;
        # app.py resolves it from a linked proposal's own plan rows when one
        # exists, or a rep-typed field when it doesn't -- this function
        # doesn't care which.
        "not_yet_live": (list(not_yet_live) if not_yet_live else None),
        "within_flight_trend": (list(within_flight_trend) if within_flight_trend else None),
        # The weekly line chart's own data, echoed into the facts payload
        # too (2026-09-17 follow-up) so a thread MAY cite a real weekly
        # swing when one clears the usual material-swing floor -- the
        # chart itself is Python-rendered, never something the model draws
        # conclusions the numbers don't support about.
        # Superseded by "trend" (real date ranges, dark weeks, flights) when
        # the export has a weekly tab.
        "weekly_trend": None if trend else weekly_trend_facts(attribution),
        # Netmaker Communications real find, 2026-09-21: a mid-flight pause
        # (delivery stopped for one or more full weeks, then resumed) is a
        # real fact about the campaign, not a reason to discard the weekly
        # tab it appears in (see attribution_import.py's `_weekly_pauses`).
        # None when the export shows no pause, matching every other
        # optional fact's own convention.
        "delivery_pauses": (list(attribution.weekly_pauses)
                            if getattr(attribution, "weekly_pauses", None) else None),
        # Cross-month evidence work, item 5 -- month-over-month reference,
        # against the series' own most recent prior period. None with no
        # prior period to compare against; a thread MAY cite it the same
        # way it may cite `weekly_trend` above, ahead of the deck-side
        # caption itself, which still needs a template round.
        "momentum": momentum_deltas(attribution, series_period_facts) if show_momentum else None,
        # Wrap-only in practice (item 6, "wrap reads whole series") but
        # computed here unconditionally on whatever series evidence exists
        # -- a monthly report with real series history gets it too, at no
        # cost, since both are None with no linked series regardless.
        "series": series_summary_facts(series_period_facts),
        "series_reconciliation": series_reconciliation_facts(attribution, series_period_facts),
    }
    # `show_momentum` (item 5's rep-facing toggle, default ON) scopes to
    # `facts["momentum"]` alone -- `series`/`series_reconciliation` above
    # are a WRAP feature (item 6), unaffected by a Monthly report's own
    # Every stat a tile shows, as the tile shows it -- a sentence repeating
    # one uses the same rounding (frequency "4.6", never "4.57").
    facts["tile_values"] = tile_values(attribution, delivery)
    # momentum toggle.
    if delivery is not None:
        facts["delivery"] = {
            "delivered_impressions": delivery.delivered_impressions,
            "vcr": delivery.vcr,
            "frequency": delivery.frequency,
            "uniques": delivery.uniques,
            "ctv_share": delivery.ctv_share,
            "top_publishers": [{"name": name, "impressions": count}
                               for name, count, _pct in delivery.top_publishers],
            # While the booked flight runs, no full-flight booked total
            # reaches the narrative -- only goals prorated to the data's last
            # day (`line_pacing_facts`, whose sentence the slide adds itself).
            "booked_impressions": (None if booked_beyond_data(attribution, delivery)
                                   else _get(delivery, "booked_impressions") or None),
            "campaign_running": booked_beyond_data(attribution, delivery) is not None,
            "pacing": (line_pacing_facts(delivery, data_end(attribution, delivery))
                       if booked_beyond_data(attribution, delivery) else None),
            "flights": [{"dates": f["dates"], "impressions": f["impressions"],
                         "households": f["households"], "frequency": f["frequency"],
                         "attributed_rate": f["attributed_rate"]}
                        for f in flight_rates(attribution, delivery)],
            "breakdown_applies": delivery_breakdown_applies(delivery),
            "by_geo": [{"label": label, "impressions": count} for label, count in (delivery.by_geo or [])],
            "by_creative": [{"name": clean_creative_name(name, client_name), "impressions": count,
                             "vcr": vcr}
                            for name, count, _length, _hours, vcr in (delivery.by_creative or [])],
        }
        if live_sports_applies(delivery):
            facts["live_sports"] = live_sports_facts(delivery.live_sports)
    # Shares only -- see `response_profile_payload`.
    facts["response_profile"] = response_profile_payload(attribution)
    device = device_split_facts(attribution)
    facts["device"] = ({"device": device["device"], "share": device["share"],
                        "label": DEVICE_STAT_LABEL.format(device=device["device"])}
                       if device else None)
    # Item 3B, 2026-09-22 review: report:response_profile itself can now be
    # DROPPED (see `response_profile_applies`) when every tab it would show
    # is reconciliation-flagged and the week is flat -- the model needs to
    # know that explicitly rather than assuming the slide always exists the
    # way it used to.
    facts["response_profile_applies"] = response_profile_applies(attribution)
    # Item 3, 2026-09-22 review: every tab's own coverage against its
    # headline total, flagged or not -- so the model can see WHY a
    # "reliable": false recency/referral is off-limits for a thread, and
    # so a flagged dimension tab (the safety-net half, never seen flagged
    # on a real export yet) would be visible too if it ever were.
    facts["data_reconciliation"] = data_reconciliation_facts(attribution)
    facts["ott_retargeting"] = ott_retargeting_facts(ott, client_name=client_name)
    facts["polk"] = None
    if polk is not None:
        facts["polk"] = {
            "matched_households": polk.matched_households,
            "target_dealer_sales": polk.target_dealer_sales,
            "has_target_dealer_sales": polk.has_target_dealer_sales,
            "buy_rate": polk.buy_rate,
            "matched_impressions": polk.matched_impressions,
            "match_rate": polk.match_rate,
            "campaign_lift": polk.campaign_lift,
            "projected": polk_projected,
            "projected_matched_households": (
                project_for_match_rate(polk.matched_households, polk.match_rate)
                if polk_projected else None),
            "projected_target_dealer_sales": (
                project_for_match_rate(polk.target_dealer_sales, polk.match_rate)
                if polk_projected else None),
            "projected_msrp_sold": (
                project_for_match_rate(total_msrp_sold(polk), polk.match_rate)
                if polk_projected else None),
            "top_audience": polk.top_audience,
            "top_creative": polk.top_creative,
            "top_publisher": polk.top_publisher,
            "target_dealers": polk.target_dealers,
            "msrp_sold": total_msrp_sold(polk),
            "roi": polk_roi,
        }
    facts["cost_per_visit"] = cost_per_visit
    analyst = analyst_import.with_store_names(analyst, client_name) if analyst else analyst
    facts["analyst"] = (analyst_import.payload_facts(analyst, client_name=client_name)
                        if analyst else None)
    if facts["analyst"] is not None:
        facts["analyst"].update(analyst_cross_facts(analyst, attribution))
        facts["analyst"].update(auto_store_facts(analyst, facts["analyst"], client_name,
                                                 analyst_client_stores, store_lead))
    if sports_attribution is not None:
        facts["live_sports_attribution"] = sports_attribution_facts(
            sports_attribution, full_delivery, sports_label, client_name=client_name,
            vertical=vertical)
        if live_sports_applies(full_delivery) and "live_sports" not in facts:
            facts["live_sports"] = live_sports_facts(full_delivery.live_sports)
    if sports_attribution is not None and not sports_only:
        facts["campaign_summary"] = campaign_summary_facts(attribution, sports_attribution,
                                                           full_delivery, sports_label)
        facts["campaign_comparison"] = campaign_comparison_facts(
            attribution, sports_attribution, full_delivery, sports_label)
    facts["sports_only"] = bool(sports_only)
    # When the export was pulled, and which weeks are still accruing (a drop
    # there is never a decline).
    facts["export"] = export_date_facts(attribution, delivery)
    # A stitched workbook's projected periods: every figure from them is an
    # estimate, said so wherever it's cited.
    if estimated_periods(attribution):
        facts["estimated_periods"] = {
            "periods": estimated_periods(attribution),
            "note": "These periods' figures are estimates filling a tracking gap: any sentence "
                    "citing them says they are estimated, and none presents them as actuals."}
    # Key pages (template v0_18) and the audience comparison: the slides'
    # own computed figures, so the narrative cites what they show.
    _kp = key_pages_facts(attribution)
    _creatives = [humanize_creative_name(c.label) or c.label
                  for c in (getattr(attribution, "by_creative", None) or [])]
    _excluded_group = next((r["group"] for r in _kp["rows"] if r["key"] in _kp["excluded_keys"]),
                           None)
    facts["key_pages"] = {
        "groups": [{"group": r["group"], "page_visits": r["page_visits"],
                    "top_pages": [{"label": pg["label"], "visitors": pg["visitors"]}
                                  for pg in sorted(r["pages"], key=lambda pg: -pg["visitors"])[:3]],
                    **({"audience": audience_name(attribution, r["audience"])}
                       if r.get("audience") else {})}
                   for r in _kp["rows"]],
        "offer_share_of_page_visits": _kp["offer_share"],
        # The specific pages the slide names: program pages, and the pages
        # tied to the campaign's own spots (a scholarship spot -> its page).
        "program_pages": [{"label": _page_leaf(pg["label"]), "visitors": pg["visitors"]}
                          for pg in top_program_pages(_kp)],
        "campaign_pages": [{"label": _page_leaf(pg["label"]), "visitors": pg["visitors"],
                            "creative": pg["creative"]}
                           for pg in campaign_pages(_kp, _creatives)],
        "note": (f"{_excluded_group} is current customers, never new interest."
                 if _excluded_group else None),
    }
    # One grouping (community college review, 2026-11-23): when the
    # key-pages slide is the deck's URL slide (no Analyst file, no "Compare
    # locations"), the goal path and page classes the highlights and
    # takeaways draw on ARE its groups -- the highlights once cited "6,413
    # page visits to student pages" beside a slide whose groups said
    # something else.
    # Only for the purpose-built sets: a site grouped by its own sections
    # keeps the St. James goal path (its confirmation step and the rules
    # built on it), since sections say where a page sits, not what it's for.
    if not analyst and not compare_locations and _kp["rows"] and _kp["set"] in (
            "education", "banking"):
        _interest = [r for r in _kp["rows"]
                     if r["key"] not in ("homepage", *_kp["excluded_keys"])]
        facts["goal_path"] = [
            {"step": r["group"], "page_visits": r["page_visits"],
             "top_pages": [{"label": pg["label"], "visitors": pg["visitors"]}
                           for pg in sorted(r["pages"], key=lambda pg: -pg["visitors"])[:3]]}
            for r in _interest]
        facts["intent"] = {"classes": [
            {"intent": r["key"], "label": r["group"],
             "pages": [{"label": pg["label"], "visitors": pg["visitors"]}
                       for pg in sorted(r["pages"], key=lambda pg: -pg["visitors"])[:5]]}
            for r in _kp["rows"]], "noise_visits": facts["intent"].get("noise_visits")
            if isinstance(facts.get("intent"), dict) else None}
        facts["goal_path_details"] = [d for d in (key_pages_narrative(_kp, _creatives),) if d]
    # Page stages (phase 1, 2026-11-24): when the report carries them, the
    # stages ARE the page groups the highlights and takeaways cite -- the
    # key-pages slide shows them, and no other page-group figure reaches
    # the model (goal_path/intent/key_pages become the stages). The goal
    # path slide, its bars and its confirmation rules don't read this.
    if page_stages_active(attribution) and not analyst and not compare_locations \
            and not sports_only:
        _stages = stage_payload(attribution)
        facts["page_stages"] = _stages
        facts["key_pages"] = None
        if _stages.get("page_types"):
            # A dealer: the page types are the groups (and the only figures).
            facts["goal_path"] = [{"step": t["page_type"], "page_visits": t["page_visits"],
                                   "top_pages": t["top_pages"]} for t in _stages["page_types"]
                                  if t["page_type"] not in ("Homepage", "Other")]
            facts["intent"] = {"classes": [{"intent": t["stage"], "label": t["page_type"],
                                            "pages": t["top_pages"]} for t in _stages["page_types"]],
                               "noise_visits": None}
        else:
            _steps = [s for s in _stages["stages"] if s["stage"] not in ("Entry", "Other")]
            facts["goal_path"] = [{"step": s["label"], "page_visits": s["page_visits"],
                                   "top_pages": s["top_pages"]} for s in _steps]
            facts["intent"] = {"classes": [{"intent": s["stage"], "label": s["label"],
                                            "pages": s["top_pages"]} for s in _stages["stages"]],
                               "noise_visits": None}
        facts["goal_path_details"] = [d for d in (stage_narrative(stage_facts(
            attribution, _creatives)),) if d]
    _sites = site_facts(attribution, analyst, client_name) if not sports_only else None
    facts["sites"] = None if _sites is None else {
        "sites": [{k: s[k] for k in ("label", "visitors", "page_visits", "attributed", "is_group")}
                  for s in _sites["sites"]],
        "unique_visitors_all_sites": _sites["total"]["visitors"],
        "visited_more_than_one_site_about": _sites["overlap_rounded"],
        "note": "A visitor is counted once per site, so per-site visitors are never added up.",
    }
    if getattr(attribution, "merged_audiences", None):
        facts["audience_merged"] = {
            "audience": SPANISH_AUDIENCE_NAME, "export_lines": attribution.merged_audiences,
            "note": "One Spanish-language audience the server split into lines; never compare the "
                    "lines as audiences."}
    _shift_points = (AUDIENCE_SHIFT_MIN_POINTS if audience_shift_min_points is None
                     else audience_shift_min_points)
    _aud = audience_comparison_facts(attribution, ott, client_name=client_name, delivery=delivery,
                                     min_points=_shift_points)
    facts["audiences_compared"] = None if _aud is None else {
        "audiences": [{"audience": u["label"], "impressions": u["delivered"],
                       "attributed_impressions": u["attributed"], "attributed_rate": u["rate"],
                       "impression_share": u["impression_share"],
                       "attributed_share": u["attributed_share"],
                       "retargeting_ctr": u["retargeting_ctr"],
                       "households": u["households"], "frequency": u["frequency"],
                       "offer": u["offer"],
                       # Community college review, 2026-11-23: when the
                       # audience ran, whether its lines have ended, and the
                       # one spot it saw when it saw only one.
                       "ran": (_day_span_label(u["ran_from"], u["ran_to"])
                               if u.get("ran_from") and u.get("ran_to") else None),
                       "ended": u.get("ended", False),
                       "only_creative": u.get("only_creative")} for u in _aud["units"]],
        "frequency_differs_2x": _aud["frequency_gap"],
        "each_ran_its_own_creative": _aud["creatives_separate"],
        "responding_evenly": [{"audiences": [a, b], "gap_points": g}
                              for a, b, g in _aud.get("even_pairs") or []],
        "shift_min_points": _shift_points,
        "caveats": _aud["caveats"] + ([AUDIENCE_PAGES_FOOTNOTE] if _aud["pages_footnote"] else []),
    }
    # Two campaigns firing one pixel: how many visitors overlap is unknown,
    # so nothing is "incremental".
    facts["visitor_overlap_unknown"] = sports_attribution is not None and not sports_only
    # Wrap-up bank review (2026-11-30): the report type, and the wrap-up
    # slides' own figures (momentum, regions, banner sets, roadmap
    # candidates) -- the same context build_report_deck fills them from.
    facts["report_type"] = report_type or None
    if not sports_only:
        facts["wrapup"] = wrapup_facts(wrapup_context(
            attribution, delivery, ott, report_type, zip_group_map, client_name,
            campaign_attributions))
    # Bought by named ZIP regions (several Zip Option lines) or reported
    # with a ZIP-group file: highlights and takeaways speak in those regions,
    # never in DMA markets (2026-12-02).
    _basis = region_geography_basis(delivery if not sports_only else None, facts.get("wrapup"))
    if _basis:
        facts["geography_basis"] = _basis
    # B8: counts too small to lead.
    facts["small_count_min"] = report_wrapup.SMALL_COUNT_MIN
    # Every confirmation page as one total under one plain label: what a
    # highlight or takeaway says instead of a page title (2026-12-03).
    facts["confirmation_total"] = confirmation_summary(facts)
    return facts


# Highlights/Takeaways rework's own cap -- goal threads never lose a slot to
# a signal thread. Matches this slide's own long-standing "up to 4" rule.
_THREAD_SLIDE_CAP = 4
# Tier 2 "Ideas to consider" have their own cap, independent of the thread
# cap above: retargeting's reserved slot plus up to this many earned ideas.
_TIER2_EARNED_CAP = 2


def tier2_ideas(ordered_threads):
    """Tier 2 actions from EVERY thread, in priority order -- not only the
    threads that survived `_THREAD_SLIDE_CAP`. A Tier 2 idea is a What's
    Next item, not a thread competing for a slide slot (2026-09-30, Ted
    Britt: a valid Dynamic Ads idea was the 5th of 5 threads and vanished).
    Capped on its own: one retargeting idea (its reserved slot) plus up to
    `_TIER2_EARNED_CAP` others."""
    return _cap_tier2_ideas([str(t.get("action") or "").strip() for t in ordered_threads
                             if t.get("action_tier") == 2 and str(t.get("action") or "").strip()])


def _cap_tier2_ideas(actions):
    """One OTT Retargeting idea (its reserved slot) + up to
    `_TIER2_EARNED_CAP` others, in order, duplicates removed."""
    retargeting, earned = [], []
    for action in actions:
        lower = action.lower()
        # The reserved slot is OTT Retargeting; Site Retargeting is an
        # ordinary earned idea in the framework's own table.
        is_ott = "retargeting" in lower and "site retargeting" not in lower
        bucket = retargeting if is_ott else earned
        if action not in bucket:
            bucket.append(action)
    return retargeting[:1] + earned[:_TIER2_EARNED_CAP]


def _action_subject(text):
    lower = text.lower()
    if "dynamic ad" in lower:
        return "dynamic"
    return "listing" if _is_listing(text) else "other"


def _tidy_clause(clause):
    clause = re.sub(r"^(?:and\s+)?(?:separately|also|additionally),?\s+", "", clause.strip(),
                    flags=re.IGNORECASE)
    clause = clause.rstrip(";").strip()
    clause = clause[:1].upper() + clause[1:]
    return clause if clause.endswith((".", "!", "?")) else clause + "."


def _split_action_by_subject(head, action, tier):
    """[(head, action, tier), ...]. An action mixing subjects is split at
    sentence/semicolon boundaries into one item per run of the same subject,
    so a listing check stands alone (Tier 1) and a Dynamic Ads pitch is
    always an idea (Tier 2). Real Ted Britt drafts did both: "maintain the
    audience mix; monitor the Missed Opportunities watch list", and a watch-
    list action ending "Consider Dynamic Ads to feature these vehicles"."""
    pieces = [p for p in re.split(r"(?<=[.;!?])\s+", action) if p.strip()]
    tier_for = {"listing": 1, "dynamic": 2}
    subjects = [_action_subject(p) for p in pieces]
    if len(set(subjects)) <= 1:
        return [(head, action, tier_for.get(subjects[0] if subjects else "other", tier))]
    groups = []
    for piece, subject in zip(pieces, subjects):
        if groups and groups[-1][0] == subject:
            groups[-1][1].append(piece)
        else:
            groups.append((subject, [piece]))
    return [(head, _tidy_clause(" ".join(parts)), tier_for.get(subject, tier))
            for subject, parts in groups]


_LISTING_SUBJECT_MARKERS = ("missed opportunit", "vdp", "listing", "photo", "call for price",
                            "merchandis", "pricing outlier")


def _is_listing(text):
    return any(m in text.lower() for m in _LISTING_SUBJECT_MARKERS)


def _split_listing_clause(head, action):
    """[(head, action), ...] -- an action that joins a listing check to an
    unrelated recommendation with a semicolon ("Shift emphasis toward used
    inventory; separately, review the Missed Opportunities watch list ...",
    a real Ted Britt draft) becomes two items, so the listing check stands
    on its own. Anything else is returned unchanged."""
    clauses = [c.strip() for c in re.split(r";\s+", action) if c.strip()]
    if len(clauses) < 2 or all(_is_listing(c) for c in clauses) or not any(
            _is_listing(c) for c in clauses):
        return [(head, action)]

    def tidy(clause):
        clause = re.sub(r"^(?:and\s+)?(?:separately|also|additionally),?\s+", "", clause,
                        flags=re.IGNORECASE)
        clause = clause[:1].upper() + clause[1:]
        return clause if clause.endswith((".", "!", "?")) else clause + "."

    other = "; ".join(c for c in clauses if not _is_listing(c))
    out = [(head, tidy(other))]
    out += [(head, tidy(c)) for c in clauses if _is_listing(c)]
    return out


def merge_listing_actions(head_actions):
    """[action, ...] from [(head, action), ...]. Actions about the dealer's
    own listings -- Missed Opportunities, listing/photo/pricing checks, VDP
    merchandising -- are one subject, so What's Next carries one: the action
    on the thread HEADED Missed Opportunities (a different thread's action
    can mention the watch list in passing -- a real Ted Britt draft's
    "maintain the audience mix ... and use the Missed Opportunities watch
    list"), else one whose text names it, else the first. Every Ted Britt
    draft on 2026-09-30 produced the watch list plus a separate "check the
    listings" action despite the prompt's own same-subject rule, hence a
    mechanical merge. A compound action is split first
    (`_split_listing_clause`), so the listing check is always its own item.
    Order kept."""
    head_actions = [pair for h, a in head_actions for pair in _split_listing_clause(h, a)]
    listing = [(h, a) for h, a in head_actions if _is_listing(a)]
    if len(listing) < 2:
        return [a for _h, a in head_actions]
    keep = (next((p for p in listing if "missed opportunit" in p[0].lower()), None)
            or next((p for p in listing if "missed opportunit" in p[1].lower()), None)
            or listing[0])
    return [a for h, a in head_actions if (h, a) not in listing or (h, a) == keep]


_STAT_RE = re.compile(r"(?<![\d,.])\d[\d,]*(?:\.\d+)?(?:%|x\b)?")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_CLAUSE_SPLIT_RE = re.compile(r";\s+|,\s+(?=(?:with|and|while|plus)\b)|\s+and\s+(?=(?:an?\s+"
                              r"(?:additional|further)\s+)?\d)|(?<=\.)\s+")


def _stats(text):
    """The figures a highlight states -- counts of 10+, every percentage and
    multiple -- never a day of the month ("Aug 30")."""
    out = set()
    for match in _STAT_RE.finditer(text):
        token = match.group()
        before = text[max(0, match.start() - 4):match.start()].strip().lower()
        if before[-3:] in _MONTHS or text[max(0, match.start() - 1):match.start()] in ("–", "-"):
            continue
        core = token.rstrip("%x").replace(",", "")
        try:
            value = float(core)
        except ValueError:
            continue
        if token.endswith(("%", "x")) or value >= 10:
            out.add(token.replace(",", ""))
    return out


def dedupe_highlight_stats(highlight_bullets):
    """No figure appears in two highlight bullets (St. James round 2: the 49
    thank-you visits were in bullets 1 and 4). Walking the bullets in rank
    order, a later bullet loses any clause restating a figure an earlier one
    already gave; a bullet left with nothing is dropped (its thread keeps
    its takeaway)."""
    seen, out = set(), []
    for head, finding in highlight_bullets:
        clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(str(finding or "")) if c.strip()]
        kept = []
        for clause in clauses:
            stats = _stats(clause)
            if stats & seen:
                continue
            kept.append(clause)
        for clause in kept:
            seen |= _stats(clause)
        if not kept:
            continue
        if len(kept) == len(clauses):
            out.append((head, finding))   # nothing repeated -- the bullet's own wording
            continue
        text = "; ".join(c.rstrip(".;") for c in kept) if len(kept) > 1 else kept[0].rstrip(".;")
        out.append((head, text[0].upper() + text[1:] + "."))
    return out


def _norm_head(text):
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip()


IDEAS_HEADING = "Ideas to consider:"


# What a site's confirmation pages are, in plain words (2026-12-03): a
# highlight or takeaway never shows a raw page title ("Thank You / Contact
# Popup"), it gives every confirmation page summed under one label.
_CONFIRMATION_LABELS = (("contact", "completed contact forms"),
                        ("inquir", "completed contact forms")) + _CONFIRMATION_KINDS
CONFIRMATION_GENERIC_LABEL = "confirmation-page visits"


def confirmation_summary(facts_payload):
    """{"total", "label"} for the site's confirmation pages, or None without
    any. The total is the goal path's confirmation step when it has one
    (page visits), else every confirmation page's visitors added up. The
    label names what was completed (`_CONFIRMATION_LABELS`) only when one
    kind of page holds most of the total and no second kind is present; otherwise it is "confirmation-page visits"."""
    pages = (facts_payload or {}).get("confirmation_pages") or []
    if not pages:
        return None
    summed = sum(int(p.get("visitors") or 0) for p in pages)
    step = next((st.get("page_visits") for st in (facts_payload or {}).get("goal_path") or []
                 if st.get("step") == "Confirmation pages"), None)
    total = int(step or summed)
    by_kind = {}
    for page in pages:
        name = str(page.get("label") or "").lower()
        label = next((words for token, words in _CONFIRMATION_LABELS if token in name), None)
        if label:
            by_kind[label] = by_kind.get(label, 0) + int(page.get("visitors") or 0)
    label = CONFIRMATION_GENERIC_LABEL
    if len(by_kind) == 1 and summed and next(iter(by_kind.values())) * 2 > summed:
        label = next(iter(by_kind))
    return {"total": total, "label": label}


def distribute_threads(threads):
    """(highlight_bullets, takeaway_bullets, whats_next_bullets) -- Python's
    own deterministic distribution of the model's `threads` array (the
    Highlights/Takeaways rework, replacing three independently-drafted model
    outputs with one structure Python fans out). Each item in `threads` is
    `{"head", "anchor": "goal"|"signal", "goal_ref", "finding", "meaning",
    "action"}`; the model supplies goal threads FIRST, in its own inferred
    priority order, then up to two signal threads -- that ordering is what
    this function treats as the priority, not a separate field.

    **One selection, both slides (2026-09-12 real find, WAEPA):** the
    surviving threads are chosen ONCE, capped at `_THREAD_SLIDE_CAP` (4),
    and BOTH slides render from that same set -- never two independent
    caps. The earlier version built the highlight pool and the takeaway
    pool separately (filtering to "has a finding" / "has a meaning" BEFORE
    capping) and capped each on its own; when one thread happened to lack a
    finding and a different thread happened to lack a meaning, the two caps
    trimmed different threads off the end, and Highlights/Takeaways showed
    two DIFFERENT sets of four -- a goal thread (frequency) landed on
    Takeaways only while a signal thread (direct visits) landed on
    Highlights only, arguing different points on the two slides that are
    supposed to open and close the same story. Now: rank once (goal
    threads first in listed order, then signal threads in listed order),
    trim signal threads off the end first until at most 4 remain (a goal
    thread never loses its slot to a signal thread), and every surviving
    thread contributes a highlight (when it has a finding) AND a takeaway
    (when it has a meaning) from that one shared set. The only permitted
    asymmetry is the one designed in: a thread with a meaning but no
    finding is closing-only (takeaway, no highlight) -- never the reverse,
    since a highlight is only added here when a takeaway is added for the
    same thread too, which is what makes "every highlight has a takeaway"
    a mechanical guarantee rather than a hope about model compliance.

    - A takeaway is `(head, meaning)` for every SURVIVING thread whose
      `meaning` is non-empty. A thread with no meaning contributes nothing
      at all -- malformed model output, not a place to guess one.
    - A highlight is `(head, finding)` for every surviving thread that got
      a takeaway AND whose `finding` is non-empty -- a thread with no
      finding (a closing-only signal, e.g. "direct visits at 31%") simply
      doesn't contribute one.
    - A Tier 1 what's-next item is `action` for every surviving thread that
      got a takeaway and has one -- no cap of its own beyond the shared one
      (see the no-orphan-actions note below). Tier 2 ideas are the
      exception: collected from every thread under their own cap
      (`tier2_ideas`), never trimmed by the thread cap.

    Malformed input (not a list, or a thread missing `head`/`meaning`
    outright) degrades rather than raises -- this is model output, and a
    thread `apply_attr_draft` can't use is one fewer bullet, not a crash.
    """
    threads = [t for t in (threads or []) if isinstance(t, dict) and str(t.get("head") or "").strip()]
    goal_threads = [t for t in threads if t.get("anchor") == "goal"]
    signal_threads = [t for t in threads if t.get("anchor") != "goal"]
    ordered = goal_threads + signal_threads
    # Only a thread with a meaning can reach either slide, so only those
    # compete for the four slots -- one whose meaning a rule stripped used
    # to hold a slot and push a real finding (and its action) off both
    # slides (auto group review, 2026-11). Tier 2 ideas still come from
    # every thread (`ordered`).
    competing = [t for t in ordered if str(t.get("meaning") or "").strip()]
    goal_threads = [t for t in competing if t.get("anchor") == "goal"]
    signal_threads = [t for t in competing if t.get("anchor") != "goal"]
    is_goal_flags = [True] * len(goal_threads) + [False] * len(signal_threads)

    # One cap, applied once, to the ranked thread list itself -- not to a
    # derived pairs list -- so both slides read from identical survivors.
    survivors = list(zip(goal_threads + signal_threads, is_goal_flags))
    while len(survivors) > _THREAD_SLIDE_CAP:
        # Drop the LAST signal thread; if none remain, the cap is being
        # asked to drop a goal thread -- shouldn't happen given the
        # prompt's own 3-4 goal + up to 2 signal guidance, but falls back
        # to dropping from the end rather than raising. A `protected`
        # thread (a qualifying trend, confirmation pages -- St. James
        # review, 2026-10-09: always a highlight when present) is never
        # the one dropped.
        droppable = [i for i, (t, _g) in enumerate(survivors) if not t.get("protected")]
        if not droppable:
            break
        signal_indices = [i for i in droppable if not survivors[i][1]]
        drop_index = signal_indices[-1] if signal_indices else droppable[-1]
        survivors.pop(drop_index)
    survivor_threads = [t for t, _is_goal in survivors]

    highlight_bullets, takeaway_triples, takeaway_alt_heads = [], [], []
    for thread in survivor_threads:
        head = str(thread.get("head") or "").strip()
        finding = str(thread.get("finding") or "").strip()
        meaning = str(thread.get("meaning") or "").strip()
        action = str(thread.get("action") or "").strip()
        if not meaning:
            continue
        # Round 3 (2026-09-22 review), the two-tier product framework: a
        # thread's own "action_tier" (1, the default -- an adjustment to
        # the campaign as bought; or 2 -- a new/different product idea)
        # rides along with its action so what's-next (below) can place it
        # correctly -- captured HERE, in the same pass that decides which
        # threads survive, rather than re-matching threads to actions
        # afterward (a real bug caught building this: `takeaway_triples`
        # skips any thread with no meaning, so zipping it back against
        # `survivor_threads` after the fact silently misaligns the two).
        action_tier = 2 if thread.get("action_tier") == 2 else 1
        takeaway_triples.append((head, meaning, action, action_tier))
        takeaway_alt_heads.append(str(thread.get("takeaway_head") or "").strip())
        if finding:
            highlight_bullets.append((head, finding))

    # Takeaways never repeat a highlight's headline (St. James review,
    # 2026-10-09): a thread's own `takeaway_head` when it's genuinely
    # different, else the meaning stands alone. Identical meanings collapse.
    highlight_bullets = dedupe_highlight_stats(highlight_bullets)
    highlight_heads = {_norm_head(h) for h, _f in highlight_bullets}
    takeaway_bullets, seen_meanings = [], set()
    for (head, meaning, _action, _tier), alt in zip(takeaway_triples, takeaway_alt_heads):
        key = _norm_head(meaning)
        if key in seen_meanings:
            continue
        seen_meanings.add(key)
        shown = alt if alt and _norm_head(alt) not in highlight_heads | {_norm_head(head)} else ""
        if not shown and _norm_head(head) not in highlight_heads:
            shown = head
        takeaway_bullets.append((shown, meaning))
    # No orphan actions (2026-09-11 finding): an action belongs to what's-
    # next ONLY when its own thread's meaning made the takeaways slide --
    # `takeaway_triples` already IS that set, since both are built from the
    # same `survivor_threads` pass above.
    #
    # Tier 1 actions list first, in the same thread-priority order as
    # everywhere else; any Tier 2 actions are held back and appended AFTER
    # a single separator line, "Ideas to consider" -- Matt's own spec: "a
    # short, separate group at the end of what's-next," not interleaved
    # with the Tier 1 adjustments. A plain string in the same bullet list
    # (never a template shape of its own), matching how every other
    # section header on this app's own generated content works.
    # Every action is split by SUBJECT first (`_split_action_by_subject`): a
    # listing check is always one Tier 1 item, a Dynamic Ads pitch always a
    # Tier 2 idea, whatever tier the model put the sentence under.
    items = [(h, a, 1) for h, _m, a, tier in takeaway_triples if a and tier == 1]
    items += [(str(t.get("head") or "").strip(), str(t.get("action") or "").strip(), 2)
              for t in ordered
              if t.get("action_tier") == 2 and str(t.get("action") or "").strip()]
    items = [piece for h, a, tier in items for piece in _split_action_by_subject(h, a, tier)]
    tier1_actions = merge_listing_actions([(h, a) for h, a, tier in items if tier == 1])
    tier2_actions = _cap_tier2_ideas([a for _h, a, tier in items if tier == 2])
    whats_next = list(tier1_actions)
    if tier2_actions:
        whats_next.append(IDEAS_HEADING)
        whats_next.extend(tier2_actions)
    return highlight_bullets, takeaway_bullets, whats_next


def report_headline_facts(attribution, delivery, include_conversions=False, vertical=None,
                          goals=None, notes=None):
    """The compact per-report summary logged alongside every attribution
    report (`db.log_attribution_report`'s `report_json["headline_facts"]`)
    -- the foundation both this rework's own prior-period trend and Phase 6
    (Polk) build on. Deliberately small: a handful of scalars, not the raw
    export.

    `period_start`/`period_end` come from the export's OWN flight dates
    (`attribution.flight_start`/`flight_end`), never the report's upload
    date -- trend has to be ordered by when the campaign ran, not when the
    report was generated. `attributed_conversions` is None (never 0) unless
    both `include_conversions` and `attribution.has_conversions` are true --
    the same "no half-states" rule every other conversions surface in this
    module already follows. `top_intent_label`/`top_intent_visit_share` come from
    `intent_facts`'s own top class (None when there are no classified visits
    at all).
    """
    # Goal-aware groups when goals were given -- "Other pages" is never the
    # top row (St. James review, 2026-10-09).
    intent = (goal_page_groups(attribution, goals, notes, vertical=vertical) if goals
              else intent_facts(attribution, vertical=vertical))
    classes = [c for c in (intent.get("classes") or []) if c.get("intent") != "other"] or (
        intent.get("classes") or [])
    top = classes[0] if classes else None
    # The period the campaign actually ran (the delivery file's flights when
    # there is one) -- St. James review, 2026-10-09.
    period_start, period_end = report_period(attribution, delivery)
    return {
        "period_start": str(period_start) if period_start else None,
        "period_end": str(period_end) if period_end else None,
        "attributed_rate": attribution.attributed_rate,
        "attributed_unique_visitors": attribution.attributed_unique_visitors,
        "attributed_conversions": (attribution.attributed_conversions
                                  if include_conversions and attribution.has_conversions else None),
        "top_intent_label": top["label"] if top else None,
        # Share of page VISITS since 2026-09-30. Reports logged before then
        # carry "top_intent_share" (the old, overcounted reach) -- a new key
        # so a trend never compares the two as if they measured one thing.
        "top_intent_visit_share": top["visit_share"] if top else None,
        # How visitors arrived, kept so the next report can tell a source
        # that really fell away from a hole in its export (2026-12-17).
        "referral_shares": {k: round(v, 4) for k, v in referral_shares(attribution).items()},
    }


def _normalize_geo_label(label):
    return " ".join(str(label or "").split()).lower()


def _geo_labels_match(plan_label, delivery_label):
    a, b = _normalize_geo_label(plan_label), _normalize_geo_label(delivery_label)
    if not a or not b:
        return False
    return a == b or a in b or b in a


def plan_vs_actual_facts(plan_rows, delivery_by_geo):
    """Best-effort planned-vs-delivered join, by normalized market label --
    `plan_rows` (a linked proposal's own media-plan rows, `{"geo",
    "impressions", ...}`, `app.linked_proposal_report_fields`'s `plan_rows`)
    against `delivery_by_geo` (`[(label, delivered_impressions), ...]`,
    `DeliveryExport.by_geo`).

    Market-label matching is inherently fuzzy -- a rep-typed/derived plan Geo
    string ("Washington, DC, Baltimore") and the Premion export's own DMA
    name ("Washington, DC") were never designed to agree byte-for-byte -- so
    this is a normalized-fold, substring-either-direction match, not an exact
    one, and a plan row that matches nothing simply isn't included in `rows`
    (it still counts against `total_markets`, just not `matched_count`).

    Returns None when `plan_rows` is empty (nothing to compare). Otherwise
    `{"rows": [{"label", "planned", "delivered", "pct_of_plan"}, ...matched
    only...], "matched_count", "total_markets", "totals": {"planned",
    "delivered", "pct_of_plan"}}`. `pct_of_plan` is None when `planned` is 0
    (never a fabricated infinity/zero).
    """
    plan_rows = plan_rows or []
    if not plan_rows:
        return None
    delivery_by_geo = list(delivery_by_geo or [])
    rows = []
    for plan_row in plan_rows:
        planned = plan_row.get("planned")
        if planned is None:
            continue
        label = plan_row.get("geo") or ""
        matched = [count for d_label, count in delivery_by_geo if _geo_labels_match(label, d_label)]
        if not matched:
            continue
        delivered = sum(matched)
        rows.append({
            "label": label,
            "planned": planned,
            "delivered": delivered,
            "pct_of_plan": (delivered / planned if planned else None),
        })
    total_planned = sum(r["planned"] for r in rows)
    total_delivered = sum(r["delivered"] for r in rows)
    return {
        "rows": rows,
        "matched_count": len(rows),
        "total_markets": len(plan_rows),
        "totals": {
            "planned": total_planned,
            "delivered": total_delivered,
            "pct_of_plan": (total_delivered / total_planned if total_planned else None),
        },
    }


def named_table_column_count(template_path, slide_key, table_name):
    """The real column count of `table_name` on the slide tagged `slide_key`
    in the report template at `template_path` -- lets a caller gate a UI
    control on whether the template has actually been widened yet (the same
    guard shape TopZipTable's own 5-column widen used), rather than offering
    a toggle that changes nothing on the rendered slide. None if the slide
    or table isn't present at all (an older template, or a typo'd name) --
    never raises, since this is a UI-gating query, not a fill operation."""
    prs = Presentation(template_path)
    keys = _slide_by_key(prs)
    if slide_key not in keys:
        return None
    shape = _shape_or_none(prs.slides[keys[slide_key]], table_name)
    if shape is None or not shape.has_table:
        return None
    return len(shape.table.columns)


def default_highlight_bullets(attribution, delivery, client_name=None):
    """Up to 4 (head, detail) pairs, grounded strictly in computed facts --
    deliberately plain, not client-ready prose. This is the FALLBACK used
    when no Claude draft is available (Claude unreachable, or a rep hasn't
    drafted) -- ATTRIBUTION_REPORT_PLAN.md Phase 4's `apply_attribution_
    draft` supplies `highlight_bullets` straight to `build_report_deck`
    instead, in the normal case."""
    out = []
    sized = [r for r in (attribution.by_audience or [])
             if r.delivered_impressions >= _OPT_MIN_IMPRESSIONS_FLOOR["market"]]
    if len(sized) >= 2 and audiences_sequential(attribution, delivery):
        pass        # one audience followed another: no top audience to name
    elif len(sized) >= 2:
        # Several audiences: the strongest by RATE (multi-audience bank review,
        # 2026-11 -- ranking by attributed impressions crowned the audience
        # with the lower rate "top-performing").
        top = max(sized, key=lambda r: r.attributed_rate)
        out.append((f"{_pct(top.attributed_rate)} attributed rate",
                    f"for {audience_name(attribution, top.label)}, the strongest-responding audience."))
    elif attribution.by_audience:
        top = max(attribution.by_audience, key=lambda r: r.attributed_impressions)
        out.append((f"{_pct(top.attributed_rate)} attributed rate",
                    f"led by {audience_name(attribution, top.label)}, the top-performing audience segment."))
    if len(campaign_market_rows(attribution)) > 1:
        top = max(campaign_market_rows(attribution), key=lambda r: r.attributed_impressions)
        out.append((f"{_dma_display_name(top.label)} led all markets",
                    f"with {_int(top.attributed_impressions)} attributed impressions."))
    out.append((f"{_int(attribution.attributed_unique_visitors)} unique visitors",
               f"attributed back to the campaign ({_pct(attribution.attributed_unique_visitor_rate)} of delivery)."))
    if delivery is not None:
        out.append((f"{_pct(delivery.vcr, 1)} video completion rate",
                    f"across {_int(delivery.delivered_impressions)} delivered impressions."))
    elif attribution.by_creative:
        top = max(attribution.by_creative, key=lambda r: r.attributed_rate)
        out.append((f"{clean_creative_name(top.label, client_name)} was the top creative",
                    f"at a {_pct(top.attributed_rate)} attributed rate."))
    return out[:4]


def default_takeaway_bullets(attribution, delivery):
    """Same fallback role as default_highlight_bullets -- used only when no
    Claude draft is available."""
    out = [("Attribution confirmed real site engagement",
           f"{_int(attribution.attributed_impressions)} attributed impressions across the flight.")]
    dimension, rows = pick_breakdown_dimension(attribution, delivery=delivery)
    if rows and len(rows) > 1 and not (dimension == "Audience"
                                       and audiences_sequential(attribution, delivery)):
        top = max(rows, key=lambda r: r.attributed_impressions)
        out.append((f"{dimension} concentration", f"{top.label} drove the strongest response."))
    if delivery is not None and delivery.top_publishers:
        top_pub = max(delivery.top_publishers, key=lambda p: p[1])
        out.append((f"{top_pub[0]} was the leading publisher",
                    f"by delivered impressions among {len(delivery.top_publishers)} publishers."))
    return out[:4]


# ---------------------------------------------------------------------------
# Deck assembly
# ---------------------------------------------------------------------------

def build_report_deck(template_path, attribution, delivery, output_path, *,
                      client_name=None, report_title="Website Attribution Report",
                      goals_bullets, whats_next_bullets, flight_label="",
                      audience_bullets=None, highlight_bullets=None,
                      takeaway_bullets=None, headline_notes=None,
                      narratives=None, breakdown_dimension_override=None,
                      geography_label_override=None, geography_names_override=None,
                      targeted_zips=None, include_conversions=False,
                      extra_deck_path=None, ott=None, plan_vs_actual=None,
                      campaign_flight_start=None, campaign_flight_end=None,
                      vertical=None, goal_keywords=None, series_period_facts=None,
                      show_momentum=True, polk=None, polk_projected=False, polk_roi=None,
                      polk_client_dealer_names=None, polk_dealer_group_siblings=None,
                      polk_sales_through=None, cost_per_visit=None, analyst=None,
                      analyst_client_stores=None, recap_goals_bullets=None, goal_notes=None,
                      compare_locations=False, url_bullets=None, page_overrides=None,
                      sports_attribution=None, sports_label=None, sports_detail="simple",
                      sports_only=False, landing_pages=None, audience_shift_min_points=None,
                      report_type=None, zip_group_map=None, campaign_attributions=None,
                      roadmap_cards=None):
    """Fill the report master deck at `template_path` and save to
    `output_path`. Returns (output_path, warnings) -- warnings is a list of plain-language strings
    from any table that still overflows its measured floor even after the
    row cap and the shrink-to-fit pass (see `_fill_delivery_recap`'s own
    STOPGAP-turned-real-fix note); empty in the ordinary case.

    This module never fetches a linked proposal itself -- app.py (Phase 5,
    ATTRIBUTION_REPORT_PLAN.md) reads `form_json` and hands the results
    through as keyword arguments here, same as it always has for goals/
    audience/what's-next. `flight_label` defaults to "" (no automatic
    campaign flight separate from the report period without a linked
    proposal) -- a linked proposal passes a real one from its own flight.
    `geography_names_override` (a list of market names, e.g. from
    `target_market_labels`) is Phase 5's geography source -- prefer it over
    `geography_label_override` (a plain string) when both are available; it
    also drives the recap's overflow-bullet collapse for 3+ markets, which
    a bare string override can't (see `geography_label_from_names`/
    `geography_overflow_bullet_from_names`). Pass None (never an empty
    list) when there's nothing to override with, so the export-derived
    default still applies. `targeted_zips` (an iterable of zip codes, e.g.
    the union of a linked proposal's `targeting_groups[].resolved_zips`) is
    Phase 5's targeted-vs-visitor zip overlay -- None (default) draws
    exactly the visitor-only choropleth Phase 3 always drew; a proposal
    with no resolved zips (avails_mode off, or no avails import ever ran --
    the common case for a hand-typed proposal) must produce an identical
    map, never a crash or an empty second series. See
    `targeting_map.render_choropleth`'s own docstring for the overlay
    mechanism.

    `extra_deck_path` (2026-09-08 -- the Auto-Sales Analyst integration) is
    an optional .pptx whose slides are appended WHOLESALE, in order, after
    every slide this function itself filled -- no parsing, no facts
    extracted from it, nothing absorbed into the payload; it rides along
    exactly as uploaded. Deliberately the LAST step, after every token fill
    above, so appended slides can never shift a `_slide_by_key` lookup this
    function still needs to make. `polk` (Phase 7, an already-parsed
    `polk_import.PolkExport`, default None) drives report:automotive_
    registrations the same independent-of-the-delivery-set way `ott` drives
    report:ott_retargeting -- None drops the slide outright when the
    template has it; a real export fills it, honoring `polk_projected` (the
    rep's own toggle). Per the confirmed deck-order call, this slide
    belongs immediately before any appended Auto-Sales Analyst slides --
    achieved by construction as long as report:automotive_registrations is
    the LAST real (non-appended) slide in the template, since `extra_deck_
    path` always appends after every other fill above.

    Phase 8 additions, all optional and all None by default (`polk`,
    already normalized for months-covered by the caller, is unaffected
    either way): `polk_roi` (`compute_roi`'s own return, or None -- the
    rep's ROI toggle) and `polk_client_dealer_names`/`polk_dealer_group_
    siblings` (rep-confirmed sets of exact dealer names) thread straight
    into `_fill_automotive_registrations`. `polk_sales_through` (a date, or
    None) fills report:recap's own `PolkSalesWindowNote` -- Polk's sales
    period lags the website's, so the recap states both periods rather
    than implying they're the same; None (a rep hasn't entered Polk's own
    "through" date) degrades to a period-agnostic sentence rather than a
    fabricated date. `cost_per_visit` (`compute_cost_per_visit`'s own
    return, or None -- a toggle independent of Polk, live for every
    report) fills `report:highlights`' own `CostPerVisitNote`.

    `whats_next_bullets` is REQUIRED -- no export signal produces it, so
    this raises MissingTokenError if it's empty; a rep types it, or Claude
    drafts it from notes (ATTRIBUTION_REPORT_PLAN.md Phase 4, `app.
    apply_attribution_draft`). `goals_bullets` is OPTIONAL as of the Part 2
    rework (2026-09-21) -- "every client wants awareness and conversions in
    some capacity; a rep shouldn't have to type that to get a report."
    Empty/None drops the recap's own `GoalsBullets` shape outright (same
    "deleted, never a blank line" convention as `PolkSalesWindowNote`) --
    never a fabricated goal. The drafting prompt has its own "No goals
    supplied" rule (app.build_attr_draft_prompt) that replaces goal threads
    with the largest, most obvious findings in the data instead.
    `audience_bullets`/`highlight_bullets`/`takeaway_bullets` default to
    this module's own computed facts when not overridden; `headline_notes`
    (a dict of the three *_HEADLINE_NOTE tokens, keyed "attribution"/"url"/
    "zip") and `narratives` (a dict of narrative-sentence tokens, keyed
    "attribution"/"delivery"/"delivery_breakdown"/"url_intent"/"zip"/
    "live_sports" -- the last only meaningful when the delivery file
    carries a sports block -- plus "response_profile" and
    "ott_retargeting", v0_6) likewise default to a plain computed sentence
    per slide when not supplied. `ott` (an `attribution_import.
    OTTRetargetingExport`, default None) drives report:ott_retargeting the
    same way `delivery` drives the delivery-set slides -- None drops the
    slide outright when the template has it; a real export fills it. `breakdown_dimension_override` ("Audience"/"Creative") is
    `pick_breakdown_dimension`'s own override parameter, threaded through
    unchanged. `include_conversions` (default False -- WAEPA's own "no
    half-states" rule) fills the highlights slide's fourth tile, adds a
    conv_rate/converted column to the breakdown and URL-report tables, and
    is the caller's responsibility to set true only when BOTH
    `attribution.has_conversions` and the rep's own toggle are true --
    this module never reads `has_conversions` itself, so a caller can
    always override it (a test forcing the column on against a template
    that doesn't have conversions data, for instance).

    `plan_vs_actual` (Highlights/Takeaways rework, `plan_vs_actual_facts()`'s
    own return or None) is the caller's own toggle -- app.py is responsible
    for gating it on the template actually having room (`named_table_
    column_count`) before ever passing a non-None value; this module just
    fills whatever it's handed, gracefully degrading via `_fill_named_
    table`'s own column-count check if it's passed against a narrower
    template anyway (a test doing so deliberately, say).

    `series_period_facts` (cross-month evidence work, item 5 -- every
    PRIOR report's own `period_facts`, oldest first, from this report's
    resolved series; app.py's own `resolve_open_series`/`fetch_series_
    reports`) makes `TrendChartRegion` series-aware -- see `_fill_weekly_
    trend_chart`'s own docstring. None/empty (a standalone report, or the
    first period of a fresh series) falls back to exactly the within-
    export weekly chart this slide always drew. `show_momentum` (the rep's
    own toggle, default ON) gates ONLY the RateTileDelta/VisitorsTileDelta
    captions (`_fill_momentum_captions`) -- off is exactly the same as
    having no prior period at all, never a half-filled caption; the trend
    chart above is unaffected by this toggle.

    `analyst` (an `analyst_import.parse_analyst_facts` dict, or None) fills
    report:url_report from the Auto-Sales Analyst instead of the export's
    own URL tab -- same slide, same shapes, its headers rewritten (see
    `_fill_url_report_from_analyst`). The caller period-gates it first. On a
    v0_15+ template it also fills the native `analyst_set` slides
    (`analyst_slides_apply` decides which stay); `analyst_client_stores`
    (rep-confirmed store names) marks the scoreboard's "Client" rows.
    """
    client_name = clean_client_name(client_name or attribution.client_name) or client_name
    # Wrap-up bank review (2026-11-30), bug A: a report never blocks on
    # what's next. Empty, the What's Next panel is omitted (the caller puts
    # a note in the review panel); a wrap-up carries a roadmap instead.
    whats_next_bullets = [str(b).strip() for b in (whats_next_bullets or []) if str(b).strip()]

    prs = Presentation(template_path)
    keys = _slide_by_key(prs)
    for required in ("report:recap", "report:highlights", "report:attribution_breakdown",
                    "report:response_profile", "report:url_report", "report:zip_analysis",
                    "report:takeaways"):
        if required not in keys:
            raise MissingTokenError(f"template is missing a slide tagged key: {required}")

    # The wrap-up slides are cloned from the (still unfilled) breakdown slide
    # before any template slide is dropped; each starts at the end of the
    # deck and `place_wrapup_slides` moves it into the story afterwards.
    import report_wrapup_slides as wrap_slides
    wrap_ctx = wrapup_context(attribution, None if sports_only else delivery, ott, report_type,
                              zip_group_map, client_name, campaign_attributions)
    if sports_only:
        wrap_ctx.update(region_tables=[], regions=None, branches=None, momentum=None,
                        by_flight=None, zip_plan=None)
    wrap_new = {}
    if wrap_ctx["momentum"] or wrap_ctx["by_flight"]:
        wrap_new["report:momentum"] = wrap_slides.clone_for(prs, keys, "report:momentum")
    # Plan vs. actual lives in the geography table's Planned / % of plan
    # columns: with it on, that table stays.
    if wrap_ctx["region_tables"] and not plan_vs_actual:
        wrap_new["report:delivery_by_region"] = wrap_slides.clone_for(
            prs, keys, "report:delivery_by_region")
    if wrap_ctx["regions"]:
        wrap_new["report:region_performance"] = wrap_slides.clone_for(
            prs, keys, "report:region_performance")
    if wrap_ctx["branches"]:
        wrap_new["report:branch_response"] = wrap_slides.clone_for(
            prs, keys, "report:branch_response")
    if wrap_ctx["zip_plan"] and "report:zip_analysis" in keys:
        wrap_new["report:zip_plan"] = wrap_slides.clone_for(prs, keys, "report:zip_plan")
    if roadmap_cards is None and wrap_ctx["wrap"]:
        roadmap_cards, _notes = report_wrapup.apply_roadmap_draft(
            wrap_ctx["roadmap_candidates"], None)
    if wrap_ctx["wrap"] and roadmap_cards:
        wrap_new["report:roadmap"] = wrap_slides.clone_for(prs, keys, "report:roadmap")
    wrap_new = {k: v for k, v in wrap_new.items() if v is not None}
    keys = _slide_by_key(prs)
    for required in ("report:delivery_recap", "report:delivery_breakdown"):
        if required not in keys:
            raise MissingTokenError(f"template is missing a slide tagged key: {required}")

    # Live Sports website attribution (template v0_17). Three shapes:
    #   standard only -- `sports_attribution` None, everything as before;
    #   both -- `attribution` is the standard export, `sports_attribution`
    #     the sports one: the executive summary goes side by side and the
    #     comparison slide is added;
    #   sports only -- `sports_only`, `attribution` IS the sports export.
    #     The standard-only slides (audience/channel breakdown, response
    #     profile, URL, ZIP) and the OTT delivery slides are dropped; the
    #     sports section carries that content, and the recap/highlights read
    #     the sports package's own flight and delivery (sports_core_delivery).
    # Either way a sports file never reaches anything with its day-of-week
    # rows: they follow the game schedule (sports_view).
    full_delivery = delivery
    if sports_only:
        attribution = sports_view(attribution)
        sports_attribution = attribution
        delivery = sports_core_delivery(full_delivery)
    elif sports_attribution is not None:
        sports_attribution = sports_view(sports_attribution)
    both = sports_attribution is not None and not sports_only
    sports_detail = sports_detail if sports_detail in SPORTS_DETAIL_LEVELS else "simple"
    sports_label = sports_label or (
        attribution_import_sports_label(full_delivery.live_sports)
        if live_sports_applies(full_delivery) else "Live Sports")
    attribution = with_targeting(attribution, targeted_zips, delivery)
    attribution = with_offer_pages(attribution, ott)
    attribution = with_vertical(attribution, vertical)
    if landing_pages is not None:
        attribution = with_landing_pages(attribution, landing_pages)
    if sports_only and not audience_bullets:
        # A sports export has no audience tab: the audience is whoever
        # watches the games the package bought.
        audience_bullets = [sports_viewers_label(full_delivery, sports_label)]
    elif both:
        # The sports campaign is not an audience segment (community college
        # review, 2026-11-23: the recap listed "Live Sports" beside the
        # segments). A typed line naming it goes; the recap names the
        # viewers of the games that ran instead.
        typed = audience_bullets if audience_bullets else [
            audience_name(attribution, row.label) for row in attribution.by_audience[:3]]
        audience_bullets = ([b for b in typed if not is_sports_audience_line(b, sports_label)]
                            + [sports_viewers_label(full_delivery, sports_label)])
    optional_drop = []
    if not both:
        optional_drop += ["report:highlights_combined", "report:campaign_comparison"]
    elif "report:highlights_combined" in keys:
        optional_drop.append("report:highlights")
    if sports_attribution is None:
        optional_drop.append("report:live_sports_attribution")
    if sports_attribution is None or sports_detail != "extended":
        optional_drop += ["report:live_sports_response", "report:live_sports_creative_geo"]
    if sports_only:
        optional_drop += ["report:attribution_breakdown", "report:response_profile",
                          "report:url_report", "report:zip_analysis"]
    # Template v0_18: Key pages replaces the goal-path URL slide in an
    # ordinary report; the Analyst version and "Compare locations" keep it.
    # The audience comparison only with two or more audiences or RFPIDs.
    if "report:key_pages" in keys:
        if analyst or compare_locations or sports_only:
            optional_drop.append("report:key_pages")
        else:
            optional_drop.append("report:url_report")
    if not audience_comparison_applies(attribution) or sports_only:
        optional_drop.append("report:audience_comparison")
    sites = None if sports_only else site_facts(attribution, analyst, client_name)
    if sites is None:
        optional_drop.append("report:site_comparison")
    optional_drop = sorted({keys[k] for k in optional_drop if k in keys}, reverse=True)
    for index in optional_drop:
        assembly.delete_slide(prs, index)
    if optional_drop:
        keys = _slide_by_key(prs)  # indices shifted

    # Standalone slides (v0_9: report:summary, report:case_study) are never
    # part of the normal multi-slide report -- they're their OWN separate
    # single-slide deliverables (build_single_slide), built on demand from
    # the same stored threads/facts. Dropped unconditionally, same highest-
    # index-first reasoning the delivery-set drop below uses.
    standalone_indices = sorted((i for i, slide in enumerate(prs.slides) if _is_standalone(slide)),
                                reverse=True)
    for index in standalone_indices:
        assembly.delete_slide(prs, index)
    if standalone_indices:
        keys = _slide_by_key(prs)  # indices shifted

    # The delivery SET -- every slide whose notes carry `delivery_set: true`
    # -- is dropped wholesale when no delivery file was uploaded. Driven off
    # the marker in the deck rather than a hardcoded key list, so a third
    # delivery slide added to a future template needs no code change here.
    # Dropped highest-index-first: deleting a slide shifts every index after
    # it, and collecting the indices up front then deleting low-to-high
    # would delete the wrong slides.
    # Every delivery-set slide is dropped by ONE rule -- a per-slide
    # applicability check, called uniformly whether `delivery` is None or
    # not. `delivery_breakdown_applies`/`live_sports_applies` already treat
    # `delivery is None` as "doesn't apply" on their own, so no separate
    # branch is needed for that case at all. This used to be TWO
    # independently-hardcoded lists -- one for `delivery is None`, one for
    # real delivery -- and that shape is exactly what caused a real bug:
    # report:live_sports was added to the second list when it was built
    # and never carried over to the first, so a no-delivery report left
    # the slide in the deck completely unfilled, every {{SPORTS_...}}
    # token still literal (caught 2026-09-10 rendering a real WAEPA
    # report). Matt's own ruling on the fix: any list of slide keys that
    # exists in two places is stale the moment the first one grows -- so
    # there is now exactly one list, this dict, and a fourth delivery-set
    # slide needs one new entry here, never two.
    delivery_set_applies = {
        "report:delivery_recap": lambda d: d is not None,
        "report:delivery_breakdown": delivery_breakdown_applies,
        "report:live_sports": live_sports_applies,
    }
    if sports_only:
        delivery_set_applies["report:delivery_recap"] = lambda d: False
        delivery_set_applies["report:delivery_breakdown"] = lambda d: False
    if "report:delivery_by_region" in wrap_new:
        # The per-campaign region tables carry what the geography table did.
        delivery_set_applies["report:delivery_breakdown"] = lambda d: False
    if wrap_ctx["by_flight"] and len(delivery.by_geo or []) <= 1:
        # The by-flight slide already lists every flight; a second table of
        # the same flights says nothing more.
        delivery_set_applies["report:delivery_breakdown"] = lambda d: False
    drop_keys = [key for key, applies in delivery_set_applies.items()
                 if not applies(full_delivery if key == "report:live_sports" else delivery)]
    # report:live_sports is OPTIONAL in the template -- it doesn't exist at
    # all in v0_4 and earlier, and most delivery files never carry a sports
    # block even once the template does. Only ever act on it when it's
    # actually present, the one exception to every other key in this list
    # being required (checked above).
    drop_keys = [k for k in drop_keys if k != "report:live_sports" or "report:live_sports" in keys]
    for key in drop_keys:
        if not _is_delivery_set(prs.slides[keys[key]]):
            raise MissingTokenError(
                f"{key} is missing its `delivery_set: true` notes line -- "
                f"can't tell whether it's safe to drop.")
    for index in sorted((keys[k] for k in drop_keys), reverse=True):
        assembly.delete_slide(prs, index)
    if drop_keys:
        keys = _slide_by_key(prs)  # indices shifted

    # report:ott_retargeting is independent of the delivery set -- driven
    # entirely by whether an OTT retargeting export was uploaded at all,
    # per Matt's own instruction that this slide is explicitly NOT
    # delivery_set. Optional in the template the same way report:live_sports
    # is (absent from every template before v0_6), so only ever act on it
    # when it's actually present.
    if ott is None and "report:ott_retargeting" in keys:
        assembly.delete_slide(prs, keys["report:ott_retargeting"])
        keys = _slide_by_key(prs)  # indices shifted

    # report:automotive_registrations (Phase 7) is the same shape as
    # report:ott_retargeting immediately above -- an independent, optional
    # upload, never part of the delivery set. Optional in the template
    # until Matt builds it.
    if polk is None and "report:automotive_registrations" in keys:
        assembly.delete_slide(prs, keys["report:automotive_registrations"])
        keys = _slide_by_key(prs)  # indices shifted

    # NWFCU review, 2026-09-17: same treatment as the OTT slide immediately
    # above, but keyed on the attribution export's OWN dimension richness
    # rather than delivery-file presence -- report:attribution_breakdown is
    # NOT part of the delivery set (it's always in the template regardless
    # of delivery), so it needs its own drop check rather than joining
    # `delivery_set_applies`.
    if "report:attribution_breakdown" in keys and not attribution_breakdown_applies(attribution, delivery):
        assembly.delete_slide(prs, keys["report:attribution_breakdown"])
        keys = _slide_by_key(prs)  # indices shifted
    # The client's own regions replace the market (DMA) breakdown: a campaign
    # bought as ZIP lists is judged by those lists, not by Nielsen markets.
    if ("report:region_performance" in wrap_new and "report:attribution_breakdown" in keys
            and breakdown_dimension_override is None
            and len(campaign_market_rows(attribution)) > 1):
        assembly.delete_slide(prs, keys["report:attribution_breakdown"])
        keys = _slide_by_key(prs)

    # Real find, 2026-09-21: same shape as the attribution-breakdown drop
    # above, for an export that carries neither a recency nor a referral
    # tab at all (see response_profile_applies's own docstring).
    if "report:response_profile" in keys and not response_profile_applies(attribution):
        assembly.delete_slide(prs, keys["report:response_profile"])
        keys = _slide_by_key(prs)  # indices shifted

    # Native Analyst slides (v0_15+): every `analyst_set: true` slide that
    # doesn't apply to this report is dropped by its marker -- the same
    # one-rule shape as the delivery set above. A template without them
    # (v0_14 and earlier) has nothing to drop.
    analyst = analyst_import.with_store_names(analyst, client_name) if analyst else analyst
    analyst_cross = analyst_cross_facts(analyst, attribution) if analyst else {}
    analyst_applies = analyst_slides_apply(analyst, analyst_cross)
    analyst_drop = sorted((i for i, slide in enumerate(prs.slides) if _is_analyst_set(slide)
                           and not analyst_applies.get(slide_map.notes_key(slide), False)),
                          reverse=True)
    for index in analyst_drop:
        assembly.delete_slide(prs, index)
    if analyst_drop:
        keys = _slide_by_key(prs)  # indices shifted

    narratives = narratives or {}
    # The recap shows the goal as the CLIENT reads it (`recap_goals_bullets`,
    # drafted from the rep's notes) when one was drafted; the rep's own words
    # otherwise. The rep's words still drive everything else (goal keywords,
    # the page groups) -- only the slide text differs.
    # B6 (wrap-up bank review, 2026-11-30): a campaign bought as ZIP lists
    # names them on the Geography tile -- the client's branches and regions
    # from the ZIP-group file, else the delivery export's own Zip Option
    # lines -- never the DMA count those ZIPs happen to fall in. A linked
    # proposal's own target markets still win.
    zip_tile = (None if geography_names_override or geography_label_override else
                report_wrapup.geography_tile_label(wrap_ctx["groups"], delivery))
    # Follow-ups, 2026-12-01: with no typed audience lines, two campaigns
    # read "<campaign>: <audience>" and a retargeting export adds its own
    # line. 2026-12-02 (Matt): the app never writes goals for a client. With
    # none typed, the box stays, titled "Campaign overview", and is filled
    # from the campaign's setup -- tactics, audiences, geography, flight --
    # on every report type. Goals appear only when the rep typed them (the
    # model restates typed goals; goals it drafted with none typed are not
    # shown).
    cover_notes = []
    if not audience_bullets and not sports_only:
        audience_bullets = report_wrapup.campaign_audience_bullets(
            attribution, delivery, ott, wrap_ctx["groups"], client_name)
    cover_goals = (recap_goals_bullets or goals_bullets) if goals_bullets else None
    overview = None if cover_goals else report_wrapup.campaign_overview_lines(
        attribution, delivery, ott, wrap_ctx["groups"], client_name,
        sports_label=sports_label if (sports_only or sports_attribution is not None
                                      or live_sports_applies(full_delivery)) else None,
        sports_only=sports_only)
    _fill_recap(prs.slides[keys["report:recap"]], attribution, client_name, report_title,
               cover_goals, audience_bullets, flight_label, overview_lines=overview,
               geography_label_override=geography_label_override or zip_tile,
               geography_names_override=geography_names_override,
               zip_geography=bool(zip_tile),
               campaign_flight_start=campaign_flight_start,
               campaign_flight_end=campaign_flight_end,
               polk=polk, polk_sales_through=polk_sales_through, delivery=delivery)
    # Template v0_18: when the data was pulled, and whether the latest weeks
    # are still accruing.
    recap_slide = prs.slides[keys["report:recap"]]
    if wrap_ctx["wrap"]:
        eyebrow = next((sh for sh in recap_slide.shapes if sh.has_text_frame
                        and sh.text_frame.text.strip() == "CAMPAIGN RECAP"), None)
        if eyebrow is not None:
            _set_shape_text(eyebrow, "CAMPAIGN WRAP-UP")
    if _shape_or_none(recap_slide, "ExportDateNote") is not None:
        note = export_date_note(export_date_facts(attribution, delivery))
        if note:
            _fill_tokens(recap_slide, {"EXPORT_DATE_NOTE": note})
        else:
            _delete_named_shapes(recap_slide, "ExportDateNote")
    warnings = list(cover_notes)
    if "report:highlights_combined" in keys:
        warnings += _fill_highlights_combined(
            prs.slides[keys["report:highlights_combined"]],
            campaign_summary_facts(attribution, sports_attribution, full_delivery, sports_label),
            attribution, delivery, highlight_bullets, client_name=client_name)
    if "report:highlights" in keys:
        _fill_highlights(prs.slides[keys["report:highlights"]], attribution, delivery,
                         highlight_bullets, include_conversions=include_conversions,
                         cost_per_visit=cost_per_visit, client_name=client_name, ott=ott)
    if delivery is not None and "report:delivery_recap" in keys:
        warnings += _fill_delivery_recap(prs.slides[keys["report:delivery_recap"]], delivery,
                                         narrative_override=narratives.get("delivery"),
                                         plan_vs_actual=plan_vs_actual, attribution=attribution)
    if (delivery is not None and delivery_breakdown_applies(delivery)
            and "report:delivery_breakdown" in keys):
        warnings += _fill_delivery_breakdown(
            prs.slides[keys["report:delivery_breakdown"]], delivery,
            narrative_override=narratives.get("delivery_breakdown"),
            plan_vs_actual=plan_vs_actual, attribution=attribution)
    if live_sports_applies(full_delivery) and "report:live_sports" in keys:
        warnings += _fill_live_sports(
            prs.slides[keys["report:live_sports"]], full_delivery.live_sports,
            narrative_override=narratives.get("live_sports"), label=sports_label)
    if sports_attribution is not None:
        sports_facts = sports_attribution_facts(sports_attribution, full_delivery, sports_label,
                                                client_name=client_name, vertical=vertical)
        if "report:live_sports_attribution" in keys:
            warnings += _fill_sports_attribution(
                prs.slides[keys["report:live_sports_attribution"]], sports_facts,
                full_delivery.live_sports if live_sports_applies(full_delivery) else None,
                narrative_override=narratives.get("live_sports_attribution"))
        if "report:live_sports_response" in keys:
            warnings += _fill_sports_response(prs.slides[keys["report:live_sports_response"]],
                                              sports_facts, sports_attribution)
        if "report:live_sports_creative_geo" in keys:
            warnings += _fill_sports_creative_geo(
                prs.slides[keys["report:live_sports_creative_geo"]], sports_facts)
    if "report:campaign_comparison" in keys:
        warnings += _fill_campaign_comparison(
            prs.slides[keys["report:campaign_comparison"]],
            campaign_comparison_facts(attribution, sports_attribution, full_delivery, sports_label))
    # Community college review, 2026-11-23: two audience slides said the
    # same thing. When the audience comparison slide carries the audiences
    # (and no market split takes the breakdown), the breakdown slide becomes
    # Creative Performance and follows it; with fewer than two spots, it goes.
    creative_performance = None
    if ("report:attribution_breakdown" in keys and "report:audience_comparison" in keys
            and len(campaign_market_rows(attribution)) <= 1):
        creative_performance = creative_performance_facts(
            attribution, delivery, client_name,
            campaign_label=STANDARD_CAMPAIGN_LABEL if both else None)
        if creative_performance is None:
            assembly.delete_slide(prs, keys["report:attribution_breakdown"])
            keys = _slide_by_key(prs)
    if "report:attribution_breakdown" in keys:
        warnings += _fill_attribution_breakdown(
            prs.slides[keys["report:attribution_breakdown"]], attribution,
            (headline_notes or {}).get("attribution"),
            narrative_override=narratives.get("attribution"),
            dimension_override=breakdown_dimension_override,
            include_conversions=include_conversions,
            delivery=delivery, client_name=client_name,
            creative_performance=creative_performance)
    if "report:audience_comparison" in keys:
        warnings += _fill_audience_comparison(
            prs.slides[keys["report:audience_comparison"]],
            audience_comparison_facts(attribution, ott, client_name=client_name,
                                      delivery=delivery, min_points=audience_shift_min_points))
    if creative_performance is not None:
        move_slide_after(prs, keys["report:attribution_breakdown"],
                         keys["report:audience_comparison"])
        keys = _slide_by_key(prs)
    if "report:site_comparison" in keys and sites is not None:
        warnings += _fill_site_comparison(prs.slides[keys["report:site_comparison"]], sites)
    if "report:key_pages" in keys:
        if page_stages_active(attribution):
            # The top-10 pages table doesn't fit beside the stage table: its
            # own slide, right after (Matt, 2026-11-24).
            top_slide = add_top_pages_slide(prs, keys["report:key_pages"])
            warnings += _fill_top_pages(top_slide, attribution)
            keys = _slide_by_key(prs)
        warnings += _fill_key_pages(prs.slides[keys["report:key_pages"]], attribution,
                                    series_period_facts)
    if "report:response_profile" in keys:
        warnings += _fill_response_profile(prs.slides[keys["report:response_profile"]], attribution,
                                           narrative_override=narratives.get("response_profile"),
                                           retargeting=ott is not None)
    if "report:url_report" not in keys:
        pass
    elif analyst:
        warnings += _fill_url_report_from_analyst(
            prs.slides[keys["report:url_report"]], analyst,
            (headline_notes or {}).get("url"),
            narrative_override=narratives.get("url_intent"))
    else:
        warnings += _fill_url_report(prs.slides[keys["report:url_report"]], attribution,
                                     (headline_notes or {}).get("url"),
                                     narrative_override=narratives.get("url_intent"),
                                     include_conversions=include_conversions,
                                     vertical=vertical, goal_keywords=goal_keywords,
                                     goals=goals_bullets, notes=goal_notes, delivery=delivery,
                                     compare_locations=compare_locations,
                                     narrative_bullets=url_bullets,
                                     page_overrides=page_overrides)
    if "report:zip_analysis" in keys:
        warnings += _fill_zip_analysis(prs.slides[keys["report:zip_analysis"]], attribution,
                                       (headline_notes or {}).get("zip"),
                                       narrative_override=narratives.get("zip"),
                                       targeted_zips=targeted_zips,
                                       zip_plan=wrap_ctx["zip_plan"])
    if ott is not None and "report:ott_retargeting" in keys:
        warnings += _fill_ott_retargeting(
            prs.slides[keys["report:ott_retargeting"]], ott,
            narrative_override=narratives.get("ott_retargeting"), client_name=client_name,
            weeks=(wrap_ctx["momentum"] or {}).get("weeks") or report_wrapup.wrap_weeks(
                attribution, delivery, ott),
            banner_sets=wrap_ctx["banner_sets"],
            step=(wrap_ctx["momentum"] or {}).get("step") or (
                report_wrapup.step_change(delivery.daily_delivery) if delivery is not None
                else None))
    if polk is not None and "report:automotive_registrations" in keys:
        warnings += _fill_automotive_registrations(
            prs.slides[keys["report:automotive_registrations"]], polk,
            projected=polk_projected, roi=polk_roi,
            client_dealer_names=polk_client_dealer_names,
            dealer_group_siblings=polk_dealer_group_siblings,
            narrative_override=narratives.get("automotive_registrations"))
    if "report:analyst_inventory" in keys:
        warnings += _fill_analyst_inventory(prs.slides[keys["report:analyst_inventory"]], analyst,
                                            analyst_cross,
                                            narrative_override=narratives.get("analyst_inventory"))
    if "report:analyst_high_engagement" in keys:
        warnings += _fill_analyst_high_engagement(
            prs.slides[keys["report:analyst_high_engagement"]], analyst)
    if "report:analyst_watchlist" in keys:
        warnings += _fill_analyst_watchlist(prs.slides[keys["report:analyst_watchlist"]], analyst,
                                            analyst_cross,
                                            narrative_override=narratives.get("analyst_watchlist"))
    if "report:analyst_group" in keys:
        warnings += _fill_analyst_group(prs.slides[keys["report:analyst_group"]], analyst,
                                        analyst_cross, client_stores=analyst_client_stores,
                                        narrative_override=narratives.get("analyst_group"),
                                        client_name=client_name)
    takeaways_slide = prs.slides[keys["report:takeaways"]]
    if "report:roadmap" in wrap_new:
        wrap_slides.make_takeaways_full_width(takeaways_slide)
        _fill_takeaways(takeaways_slide, attribution, delivery, takeaway_bullets, [])
    else:
        _fill_takeaways(takeaways_slide, attribution, delivery, takeaway_bullets,
                        whats_next_bullets)
        if not whats_next_bullets:
            _omit_whats_next_panel(takeaways_slide)
    # The wrap-up slides, filled from the one context the facts also read.
    if "report:momentum" in wrap_new:
        if wrap_ctx["by_flight"]:
            warnings += wrap_slides.fill_by_flight(wrap_new["report:momentum"],
                                                   wrap_ctx["by_flight"])
        else:
            warnings += wrap_slides.fill_momentum(wrap_new["report:momentum"],
                                                  wrap_ctx["momentum"])
    if "report:delivery_by_region" in wrap_new:
        headline, narrative = report_wrapup.region_delivery_narrative(
            wrap_ctx["region_tables"], wrap_ctx["region_delivery_in_full"])
        warnings += wrap_slides.fill_delivery_by_region(
            wrap_new["report:delivery_by_region"], wrap_ctx["region_tables"], headline, narrative,
            delivery_map=_get(delivery, "delivery_map"))
    if "report:region_performance" in wrap_new:
        warnings += wrap_slides.fill_region_performance(wrap_new["report:region_performance"],
                                                        wrap_ctx["regions"])
    if "report:branch_response" in wrap_new:
        warnings += wrap_slides.fill_branch_response(wrap_new["report:branch_response"],
                                                     wrap_ctx["branches"])
    if "report:zip_plan" in wrap_new:
        warnings += wrap_slides.fill_zip_plan(
            wrap_new["report:zip_plan"], wrap_ctx["zip_plan"],
            next_word="campaign" if wrap_ctx["wrap"] else "flight")
        note = zip_plan_module.changes_little_note(wrap_ctx["zip_plan"])
        if note:
            warnings.append(note)
    if "report:roadmap" in wrap_new:
        flight_end = campaign_flight_end or (
            delivery.flights[-1]["end"] if delivery is not None and delivery.flights
            else getattr(attribution, "flight_end", None))
        warnings += wrap_slides.fill_roadmap(
            wrap_new["report:roadmap"], roadmap_cards,
            report_wrapup.roadmap_subtitle(roadmap_cards, _as_day(flight_end)))
    _fill_weekly_trend_chart(prs, attribution, series_period_facts=series_period_facts,
                             delivery=delivery)
    if not sports_only:
        _fill_impression_basis_notes(prs, attribution, delivery)
    # The chart marks a still-accruing week with an asterisk; say why.
    if "report:highlights" in keys and not series_period_facts:
        accruing = [w for w in fold_stub_weeks(delivery_weeks(attribution, delivery))
                    if w.get("accruing") and not w["dark"]]
        if accruing:
            first = report_wrapup.day_label(accruing[0]["start"])
            _add_basis_footnote(
                prs.slides[_slide_by_key(prs)["report:highlights"]],
                (f"*Week starting {first} is still accruing" if len(accruing) == 1 else
                 f"*Weeks starting {first} onward are still accruing")
                + ": visits can be credited up to 15 days after an ad is seen.")
    _fill_momentum_captions(
        prs, momentum_deltas(attribution, series_period_facts) if show_momentum else None)

    if extra_deck_path:
        append_slide_deck(prs, extra_deck_path)
    # Takeaways closes the deck: Polk (after it in the template) and the
    # appended Analyst slides land before it. Last step, after every
    # `_slide_by_key` lookup above.
    move_slide_to_end(prs, _slide_by_key(prs)["report:takeaways"])
    wrap_slides.place_wrapup_slides(prs)
    # B9: no em dash in any generated sentence, wherever it came from.
    sweep_em_dashes(prs)

    prs.save(output_path)
    return output_path, [w for w in warnings if w]


def sweep_em_dashes(prs):
    """Every sentence on every slide without an em dash: "A — B" reads
    "A, B" (B9). Table cells keep theirs (a lone dash there means "no
    value", not punctuation); date-range en dashes are untouched."""
    def runs_of(shape):
        # A section header ("ATTRIBUTED RATE BY ZIP — HEAT MAP") is the
        # template's own label, not a sentence: all caps, left alone.
        if shape.has_text_frame and not shape.text_frame.text.isupper():
            for para in shape.text_frame.paragraphs:
                yield from para.runs
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            for inner in shape.shapes:
                yield from runs_of(inner)
    for slide in prs.slides:
        for shape in slide.shapes:
            for run in runs_of(shape):
                if "—" in run.text:
                    run.text = report_wrapup.no_em_dashes(run.text)


def _omit_whats_next_panel(slide):
    """No what's-next items: the panel goes and the takeaways card widens
    to the full width, rather than an empty card on a client slide."""
    box = _shape_or_none(slide, "WhatsNextBullets")
    card = _containing_auto_shape(slide, box) if box is not None else None
    header = next((sh for sh in slide.shapes if sh.has_text_frame
                   and sh.text_frame.text == "WHAT'S NEXT"), None)
    for shape in (box, card, header):
        if shape is not None:
            shape._element.getparent().remove(shape._element)
    title = next((sh for sh in slide.shapes if sh.has_text_frame
                  and sh.text_frame.text == "Takeaways & What's Next"), None)
    if title is not None:
        _set_shape_text(title, "Key Takeaways")
    bullets = _shape_or_none(slide, "TAKEAWAYBullets")
    takeaway_card = _containing_auto_shape(slide, bullets) if bullets is not None else None
    if takeaway_card is not None:
        takeaway_card.width = Emu(int(12.33 * 914400))
    for shape in (bullets, next((sh for sh in slide.shapes if sh.has_text_frame
                                 and sh.text_frame.text == "KEY TAKEAWAYS"), None)):
        if shape is not None:
            shape.width = Emu(int(11.73 * 914400))


def move_slide_to_end(prs, index):
    """Reorder only -- the slide's part and relationships are untouched."""
    sld_id_lst = prs.slides._sldIdLst
    entry = sld_id_lst[index]
    sld_id_lst.remove(entry)
    sld_id_lst.append(entry)


def build_single_slide(template_path, key, output_path, fill_fn):
    """Keep only the slide tagged `key`, delete every other slide, fill the
    survivor via `fill_fn(slide)`, save. `assembly.build_avails_only_deck`'s
    exact shape (one standalone slide, kept and filled, nothing else in the
    package) -- used here for report:summary and report:case_study (v0_9),
    both tagged `standalone: true` so the ordinary multi-slide report build
    drops them, and both built on their own through this function instead.

    `fill_fn` takes the one surviving slide and does the actual token-
    filling -- kept as a plain callback rather than this function knowing
    about summary/case-study tokens itself, so a third standalone slide
    (a future case-study variant, framework's own "brand lift, Arrivalist,
    sales" list) needs only its own fill function, never a change here.
    """
    prs = Presentation(template_path)
    keys = _slide_by_key(prs)
    if key not in keys:
        raise MissingTokenError(f"template is missing a slide tagged key: {key}")
    keep_index = keys[key]
    for index in range(len(prs.slides._sldIdLst) - 1, -1, -1):
        if index != keep_index:
            assembly.delete_slide(prs, index)
    fill_fn(prs.slides[0])
    prs.save(output_path)
    return output_path


def append_slide_deck(prs, path):
    """Append every slide of the .pptx at `path`, in order, to the END of
    `prs` -- an external deck (the Auto-Sales Analyst's own summary, image
    charts, no native chart parts -- confirmed against a real 8-slide
    export) grafted in wholesale, no picking, no placement choice. Reuses
    assembly.py's own cross-deck copy primitives (`copy_slide_into`/
    `ImportCache`) -- the same mechanism case studies and slide vault
    entries already use in the proposal builder, and the same reason:
    rId remapping and part importing across two different python-pptx
    packages is real, load-bearing work, not something to reimplement a
    third time. Returns the number of slides appended.
    """
    cache = assembly.ImportCache(prs)
    source = Presentation(path)
    position = len(prs.slides._sldIdLst)
    count = len(source.slides._sldIdLst)
    for index in range(count):
        assembly.copy_slide_into(path, index, prs, position=position, cache=cache)
        position += 1
    return count


def _shape(slide, name):
    found = assembly._find_shape_by_name(slide.shapes, name)
    if found is None:
        raise MissingTokenError(f"named shape '{name}' not found on this slide")
    return found


def _delete_named_shapes(slide, *names):
    """Remove named shapes outright -- used when a tile's value has
    nothing to show (FLIGHT_LABEL blank in Phase 3), mirroring ChartRegion/
    MapRegion's own "delete both shapes when there's nothing to place"
    convention rather than leaving an empty-but-visible box."""
    for name in names:
        shape = assembly._find_shape_by_name(slide.shapes, name)
        if shape is not None:
            shape._element.getparent().remove(shape._element)


# The recap's three tiles, left to right. Generic list, not Flight-specific
# -- _reflow_tile_row below treats any subset going blank the same way, per
# Matt's 2026-09-06 ruling, even though FLIGHT_LABEL is the only one that
# can actually be blank today (REPORT_PERIOD_LABEL/GEOGRAPHY_LABEL both
# raise MissingTokenError rather than resolving to nothing).
_RECAP_TILE_ROW = ("ReportPeriodTile", "FlightTile", "GeographyTile")
# The delivery recap's own five-tile row (v0_3). Same mechanism, different
# names -- which is the point of `tile_names` being a parameter rather than
# this module knowing about one hardcoded row.
_DELIVERY_TILE_ROW = ("DeliveredTile", "VcrTile", "FrequencyTile", "UniquesTile",
                      "CtvShareTile")
# The highlights slide's own tile row (WAEPA conversions layer) -- SAME
# mechanism, and requires the template's existing three tiles to gain these
# names too (they predate this convention -- see ATTRIBUTION_REPORT_PLAN.md's
# conversions section for the exact rename spec). Until that rename lands,
# `_shape_or_none` finds none of these four by name, `_reflow_tile_row`'s own
# `if not present: return` makes the reflow call below a safe no-op, and the
# three original (unnamed) tiles keep filling exactly as they did before this
# was added -- this module never assumes the template has caught up.
_HIGHLIGHTS_TILE_ROW = ("ImpressionsTile", "VisitorsTile", "RateTile", "ConversionsTile")


def _reflow_tile_row(slide, blank_tiles, tile_names=_RECAP_TILE_ROW):
    """When one or more of `_RECAP_TILE_ROW`'s tiles has nothing to show,
    redistribute the SURVIVING tiles evenly across the row's original span
    -- 2026-09-06 ruling: a deleted tile leaves a gap, not a hole. Two
    survivors become half-width each (three become a third each, and so
    on), with the SAME gap preserved between them that the template's own
    tiles use -- measured from the template, never assumed, so a future
    template with different spacing still reflows correctly. Each
    survivor's Value/Label children are resized in lockstep, preserving
    THEIR OWN side padding relative to their tile (also measured, not
    assumed). Deletes the blank tile(s)' own three shapes each afterward,
    since their original geometry is what "the row's span" is measured
    against, and reflowing has to happen before they're gone.

    Generic over how many/which tiles are blank -- not Flight-specific,
    even though only `FLIGHT_LABEL` can actually be blank today.
    """
    present = [(name, _shape_or_none(slide, name)) for name in tile_names]
    present = [(name, shape) for name, shape in present if shape is not None]
    if not present:
        return
    survivors = [(name, shape) for name, shape in present if name not in blank_tiles]
    if len(survivors) == len(present):
        return  # nothing blank -- nothing to reflow

    ordered = sorted(present, key=lambda t: t[1].left)
    row_left = ordered[0][1].left
    row_right = max(shape.left + shape.width for _n, shape in present)
    gap = (ordered[1][1].left - (ordered[0][1].left + ordered[0][1].width)
          if len(ordered) > 1 else Emu(0))

    if survivors:
        ordered_survivors = sorted(survivors, key=lambda t: t[1].left)
        count = len(ordered_survivors)
        new_width = Emu(int((row_right - row_left - gap * (count - 1)) / count))
        left = row_left
        for name, tile_shape in ordered_survivors:
            value_shape = _shape_or_none(slide, f"{name}Value")
            label_shape = _shape_or_none(slide, f"{name}Label")
            # Measured from the ORIGINAL tile position, before it moves.
            value_pad_left = (value_shape.left - tile_shape.left) if value_shape else Emu(0)
            value_pad_total = (tile_shape.width - value_shape.width) if value_shape else Emu(0)
            label_pad_left = (label_shape.left - tile_shape.left) if label_shape else Emu(0)
            label_pad_total = (tile_shape.width - label_shape.width) if label_shape else Emu(0)
            tile_shape.left = left
            tile_shape.width = new_width
            if value_shape is not None:
                value_shape.left = Emu(int(left) + int(value_pad_left))
                value_shape.width = Emu(int(new_width) - int(value_pad_total))
            if label_shape is not None:
                label_shape.left = Emu(int(left) + int(label_pad_left))
                label_shape.width = Emu(int(new_width) - int(label_pad_total))
            left = Emu(int(left) + int(new_width) + int(gap))

    for name in blank_tiles:
        _delete_named_shapes(slide, name, f"{name}Value", f"{name}Label")


def _shape_or_none(slide, name):
    return assembly._find_shape_by_name(slide.shapes, name)


def _clone_tile(slide, base, new_name):
    """Copy a tile (its box, Value and Label shapes) under a new name, placed
    right after the original in z-order -- for a row that needs one more
    tile than the template drew (CPV alongside conversions). Positioned by
    the caller (`_layout_tiles`)."""
    ids = [int(el.get("id")) for el in slide.shapes._spTree.iter(assembly.qn("p:cNvPr"))
           if str(el.get("id") or "").isdigit()]
    next_id = max(ids or [0]) + 1
    anchor = None
    for suffix in ("", "Value", "Label"):
        src = _shape_or_none(slide, base + suffix)
        if src is None:
            continue
        el = copy.deepcopy(src._element)
        c_nv_pr = el.find(".//" + assembly.qn("p:cNvPr"))
        c_nv_pr.set("name", new_name + suffix)
        c_nv_pr.set("id", str(next_id))
        next_id += 1
        (anchor if anchor is not None else src._element).addnext(el)
        anchor = el
    return _shape_or_none(slide, new_name)


def _layout_tiles(slide, names, span_names):
    """Lay the tiles named in `names` out evenly, in that order, across the
    span the tiles in `span_names` occupy in the template (measured before
    anything moves, the same gap between them), Value/Label children moving
    with their tile. Every tile in `span_names` not in `names` is deleted.
    A `{name}Delta` caption, when the template has one, follows its tile."""
    present = [(n, _shape_or_none(slide, n)) for n in span_names]
    present = [(n, sh) for n, sh in present if sh is not None]
    if not present:
        return
    ordered = sorted(present, key=lambda t: t[1].left)
    row_left = ordered[0][1].left
    row_right = max(sh.left + sh.width for _n, sh in present)
    gap = (ordered[1][1].left - (ordered[0][1].left + ordered[0][1].width)
           if len(ordered) > 1 else Emu(0))
    keep = [n for n in names if _shape_or_none(slide, n) is not None]
    count = max(1, len(keep))
    width = Emu(int((row_right - row_left - gap * (count - 1)) / count))
    left = row_left
    for name in keep:
        tile = _shape_or_none(slide, name)
        children = {}
        for suffix in ("Value", "Label", "Delta"):
            child = _shape_or_none(slide, f"{name}{suffix}")
            if child is not None:
                children[suffix] = (child, child.left - tile.left, tile.width - child.width)
        tile.left, tile.width = left, width
        for child, pad_left, pad_total in children.values():
            child.left = Emu(int(left) + int(pad_left))
            child.width = Emu(max(int(width) - int(pad_total), int(width) // 2))
        left = Emu(int(left) + int(width) + int(gap))
    for name in span_names:
        if name not in keep:
            _delete_named_shapes(slide, name, f"{name}Value", f"{name}Label", f"{name}Delta")


def cpv_tile_value(cost_per_visit):
    """"$18.92" -- the CPV tile's value, or None when the toggle is off or
    there's no CTV cost per visitor to show."""
    value = (cost_per_visit or {}).get("ctv_per_visit")
    return f"${value:,.2f}" if value else None


# Cost divided by unique visitors, under one name everywhere (bank wrap-up
# review, 2026-12-17): never "Cost per visit" or "Cost per site visitor".
CPV_TILE_LABEL = "Cost per visiting household"


def _fill_tokens(slide, values):
    """Sweep every text frame on the slide -- including table cells, since
    BREAKDOWN_DIMENSION_LABEL sits in BreakdownTable's own HEADER row, not
    a separate text box."""
    for shape in slide_map.iter_all_shapes(slide.shapes):
        if shape.has_text_frame:
            assembly._replace_tokens_in_text_frame(shape.text_frame, values)
        if shape.has_table:
            for row in shape.table.rows:
                for cell in row.cells:
                    assembly._replace_tokens_in_text_frame(cell.text_frame, values)


def _set_cell_text(cell, value):
    """Write into a template table cell that carries NO token -- every named
    table here has exactly one token, in its data row's first cell; every
    other cell in that row is a genuinely empty paragraph (no runs at all,
    confirmed against the real template), so there's no existing run to
    replace via the usual token-swap path. Writes into the first existing
    run if the clone already has one (a cell cloned from a row that already
    got a value written into it), else adds one -- never `cell.text = ...`,
    which would blow away whatever paragraph-level formatting the template
    cell carries."""
    para = cell.text_frame.paragraphs[0]
    if para.runs:
        para.runs[0].text = str(value)
        for extra in para.runs[1:]:
            extra.text = ""
    else:
        para.add_run().text = str(value)


# B3 (wrap-up bank review, 2026-11-30): no report table is set below 9pt. A
# table that won't fit at 9pt runs long (warned) rather than shrinking.
REPORT_TABLE_MIN_FONT_PT = 9
REPORT_FOOTNOTE_MIN_FONT_PT = 7


def _fill_named_table(slide, table_name, token, rows, fields, full_fields=None,
                      min_font_pt=REPORT_TABLE_MIN_FONT_PT):
    """Fill a repeating table section by NAME -- required here because the
    delivery recap slide carries two tables (TopPublishersTable,
    CreativeTable), so "the first table on the slide"
    (assembly._find_table_shape's own rule, and assembly.fill_table_rows
    which relies on it) can't disambiguate. Row shape matches the real
    template exactly (REPORT_MASTER_README.md): the data row's first cell
    carries `token`; every other cell is empty and is written into
    directly, positionally, via `fields[1:]`.

    `rows` is a list of dicts; `fields` is the column order, `fields[0]`
    naming which dict key fills the tokened first cell.

    `full_fields` (2026-09-13 ruling, superseding the earlier "blank, never
    '--'" one): the table's own MAXIMAL column-to-field mapping, in real
    physical order -- which is not always `fields` with optional ones
    appended at the end (DeliveryByGeoTable interleaves Planned/% of plan
    between the two required columns). When the real template still has
    exactly `len(full_fields)` columns, any field present in `full_fields`
    but absent from `fields` names a column with nothing to show for THIS
    report, and it is REMOVED ENTIRELY -- gridCol and every row's tc
    deleted (`assembly.remove_table_column`), freed width given to column
    0 (the label column), same precedent as `assembly._fill_broadcast_
    slide`'s own empty-Days-column removal. An empty column on a client
    slide reads as missing data, not as "nothing to show here" -- a
    3-column table renders as 3 columns; a template carrying 5 is a
    capacity, not a promise. A template that DOESN'T match `full_fields`'s
    column count (an older, narrower one) is left alone here and falls
    through to the graceful column_warning below unchanged, so a stray
    pre-widened template stays exactly as safe as it always was.

    2026-09-06: after filling, runs the SAME measured shrink-to-fit pass
    the proposal master's avails table uses (`assembly.condense_avails_
    table`, given this table by name since it can't rely on "the only
    table on the slide") -- the row COUNT is a fixed design cap chosen by
    the caller (`_fill_delivery_recap`'s PUBLISHER_ROW_CAP/CREATIVE_ROW_CAP),
    and this is the safety net underneath it, not a substitute for it.
    Returns the overflow warning string (or None) if even the minimum font
    still doesn't fit.
    """
    table_shape = _shape(slide, table_name)
    table = table_shape.table
    tbl = table._tbl
    if full_fields and len(table.columns) == len(full_fields):
        drop_indices = sorted(
            (i for i, f in enumerate(full_fields) if f not in fields), reverse=True)
        if drop_indices:
            freed = sum(int(table.columns[i].width) for i in drop_indices)
            for i in drop_indices:
                assembly.remove_table_column(table, i)
            table.columns[0].width = Emu(int(table.columns[0].width) + freed)
    # A field list longer than the table has columns would silently drop the
    # tail (zip() stops at the shorter side) -- which is exactly how a
    # client-facing table loses a column nobody notices is missing. Report
    # it instead. This is expected and benign while a template revision is
    # in flight (the 5-column TopZipTable arrives with v0_3; today's
    # template has 3), which is why it warns rather than raising -- a
    # half-filled table is still a better interim state than no deck.
    column_warning = None
    if len(fields) > len(table.columns):
        dropped = ", ".join(fields[len(table.columns):])
        column_warning = (
            f"{table_name} has {len(table.columns)} columns but {len(fields)} were supplied -- "
            f"not showing: {dropped}. (Expected until the template revision that widens it "
            f"lands; see ATTRIBUTION_REPORT_PLAN.md.)")
    template_tr = tbl.tr_lst[1]  # header row is row 0, template data row is row 1
    trs = [template_tr]
    last_tr = template_tr
    for _ in rows[1:]:
        new_tr = assembly.clone_table_row(table, last_tr)
        trs.append(new_tr)
        last_tr = new_tr
    for tr, row_data in zip(trs, rows):
        row_index = tbl.tr_lst.index(tr)
        cells = list(table.rows[row_index].cells)
        assembly._replace_tokens_in_text_frame(cells[0].text_frame, {token: str(row_data[fields[0]])})
        assembly._tighten_cell_paragraphs(cells[0])
        for cell, field in zip(cells[1:], fields[1:]):
            _set_cell_text(cell, row_data[field])
            assembly._tighten_cell_paragraphs(cell)
    fit_warning = assembly.condense_avails_table(slide, len(rows), table_shape=table_shape,
                                                 min_font_pt=min_font_pt)
    # Both are real, independent facts about this table; neither should mask
    # the other, so the caller gets whichever fired (or both).
    return [w for w in (column_warning, fit_warning) if w]


def _fill_bullets(slide, token, items):
    text_frame = assembly._find_text_frame_with_token(slide.shapes, token)
    if text_frame is None:
        raise MissingTokenError(f"token {{{{{token}}}}} not found on this slide")
    assembly.fill_bullet_list(text_frame, token, [str(i) for i in items])


def _fill_head_detail_bullets(slide, box_name, items, max_items):
    """items: [(head, detail), ...], up to max_items -- extra template
    paragraphs beyond len(items) are deleted whole, per README's own
    "delete unused paragraphs whole" rule for HIGHLIGHTBullets/
    TAKEAWAYBullets."""
    box = _shape(slide, box_name)
    tf = box.text_frame
    paragraphs = list(tf.paragraphs)
    if len(items) > len(paragraphs):
        raise MissingTokenError(f"{box_name} has {len(paragraphs)} template paragraphs, "
                                f"but {len(items)} items were supplied")
    for para, (head, detail) in zip(paragraphs, items):
        for run in para.runs:
            # lambda replacements -- re.sub treats a plain string replacement
            # as a backreference template ("\1" etc.), which a rep-typed
            # head/detail sentence could contain by accident.
            run.text = re.sub(r"\{\{\w+_HEAD_\d\}\}", lambda _m: head, run.text)
            run.text = re.sub(r"\{\{\w+_DETAIL_\d\}\}", lambda _m: detail, run.text)
    for para in paragraphs[len(items):]:
        para._p.getparent().remove(para._p)


def _month_index(d):
    return d.year * 12 + d.month


def flight_progress_label(campaign_start, campaign_end, period_start, period_end):
    """"Months 1-3 of 6" (or "Month 3 of 6" when the report covers exactly
    one) -- NWFCU review, 2026-09-17: a recap always says where THIS
    report's period sits within the full campaign flight, not just the
    period's own dates. Every argument a `date` (or None); returns None
    when the campaign's own flight isn't known (a report with no linked
    proposal and no rep-supplied campaign flight) or period is entirely
    outside it, rather than a nonsensical "Month -2 of 6" or "Month 9 of
    6" -- clamped only for a period that legitimately overruns the nominal
    flight by a few days (a report generated slightly early/late), not
    silently hidden as if the flight were unknown.
    """
    if not (campaign_start and campaign_end and period_start and period_end):
        return None
    # No overlap at all -- a linked proposal whose flight genuinely doesn't
    # correspond to this export's own period (a mismatched real-world
    # find: a WAEPA fixture pairing carries exactly this shape) -- checked
    # on the RAW dates, before any month-index math, so this can't be
    # confused with the "overruns by a few days" case the clamp below is
    # actually for.
    if period_end < campaign_start or period_start > campaign_end:
        return None
    total = _month_index(campaign_end) - _month_index(campaign_start) + 1
    if total < 1:
        return None
    start_n = _month_index(period_start) - _month_index(campaign_start) + 1
    end_n = _month_index(period_end) - _month_index(campaign_start) + 1
    start_n = max(1, min(start_n, total))
    end_n = max(1, min(end_n, total))
    if start_n > end_n:
        return None
    label = f"Month {start_n}" if start_n == end_n else f"Months {start_n}-{end_n}"
    return f"{label} of {total}"


_MONTH_ABBREVS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
                  "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
_MONTH_START_RE = re.compile(r"\b(" + "|".join(_MONTH_ABBREVS) + r")[a-z]*\.?\s*(\d{4})?", re.I)


def _flight_start_month(flight_text, fallback_year):
    """The earliest calendar month a plan row's own Flight shorthand string
    names (e.g. "Sep 21-30, Oct-Nov, Dec 1-20" -> September), or None when
    the string names none -- never a guess. A bare month with no year
    (the common case, since `format_flight_shorthand` omits the year unless
    the flight spans more than one calendar year) takes `fallback_year`,
    the report's own period year -- close enough to correctly order "does
    this start after the report period" without needing the plan's full,
    unparsed flight context."""
    if not flight_text:
        return None
    match = _MONTH_START_RE.search(str(flight_text))
    if not match:
        return None
    month = _MONTH_ABBREVS[match.group(1).lower()]
    year = int(match.group(2)) if match.group(2) else fallback_year
    return date(year, month, 1)


def not_yet_live_facts_from_plan_rows(plan_rows, period_end):
    """[{"product", "starts"}, ...] -- NWFCU review, 2026-09-17: with a
    linked proposal, a plan row whose own Flight text names a month AFTER
    the report's period end is bought and scheduled, not "not yet
    activated." `plan_rows` needs each row's "tactic"/"flight" (added to
    `linked_proposal_report_fields`'s own reduced shape alongside "geo"/
    "planned" for exactly this). A row whose Flight can't be parsed for a
    month at all is silently skipped -- never guessed -- since most rows
    share the deck-wide flight and start on day one; only a row a rep
    edited to reflect a real later start (a sports package, typically)
    produces a fact here. Empty list, never None, when nothing qualifies
    (build_facts_payload treats an empty list the same as None)."""
    if not period_end:
        return []
    facts = []
    for row in plan_rows or []:
        start = _flight_start_month(row.get("flight"), fallback_year=period_end.year)
        if start and start > period_end:
            facts.append({"product": row.get("tactic") or "(untitled)",
                          "starts": start.strftime("%B %Y")})
    return facts


def _containing_auto_shape(slide, anchor):
    """The AUTO_SHAPE whose bounding box most tightly contains `anchor` --
    the same spatial-containment technique `_widen_highlights_card` already
    uses for an unnamed decorative background shape (Matt's templates don't
    always name a card's own background rectangle). "Most tightly" is
    smallest-area among every containing candidate, so a big whole-slide
    background auto-shape is never picked over the card's own real
    background. None when `anchor` is None or no containing shape exists."""
    if anchor is None or anchor.left is None:
        return None
    best, best_area = None, None
    for shape in slide.shapes:
        if shape is anchor or shape.shape_type != MSO_SHAPE_TYPE.AUTO_SHAPE:
            continue
        if shape.left is None or shape.top is None or shape.width is None or shape.height is None:
            continue
        if not (shape.left <= anchor.left and shape.top <= anchor.top
               and shape.left + shape.width >= anchor.left + anchor.width
               and shape.top + shape.height >= anchor.top + anchor.height):
            continue
        area = shape.width * shape.height
        if best is None or area < best_area:
            best, best_area = shape, area
    return best


def _widen_audience_card_when_goals_absent(slide):
    """When the Goals card is about to be dropped (no goals supplied), widen
    the Audience card -- its own header ("Text 17"), body
    ("AudienceBullets"), AND its own decorative background rectangle (an
    unnamed AUTO_SHAPE, found by `_containing_auto_shape`) -- to fill the
    full two-card row the Goals card used to share with it. The Goals
    card's OWN background rectangle is deleted outright, same as its
    header/bullets. Item 6, 2026-09-22 review, a real bug caught by
    rendering: widening only the TEXT shapes left both cards' decorative
    backgrounds exactly where they always were -- a half-width background
    rectangle sitting empty on the right, with the widened Audience text
    now overlapping both backgrounds instead of visually filling the row.
    Measured from the template's own real geometry (the row's own left
    edge, from the Goals header's current position, read BEFORE it's
    deleted; the row's own right edge, from where Audience's own shapes
    already end) -- never a hardcoded width, so a future template redesign
    of this slide still reflows correctly. A no-op if either card's text
    shapes can't be found by name (an older template without them); the
    background rectangles are optional (found geometrically, not by name)
    and simply skipped if none is found."""
    goals_header = _shape_or_none(slide, "Text 14")
    goals_body = _shape_or_none(slide, "GoalsBullets")
    audience_header = _shape_or_none(slide, "Text 17")
    audience_body = _shape_or_none(slide, "AudienceBullets")
    if goals_header is None or audience_header is None or audience_body is None:
        return
    goals_card_bg = _containing_auto_shape(slide, goals_body or goals_header)
    audience_card_bg = _containing_auto_shape(slide, audience_body)
    new_left = goals_header.left
    new_width = Emu(int(audience_header.left) + int(audience_header.width) - int(new_left))
    for shape in (audience_header, audience_body, audience_card_bg):
        if shape is not None:
            shape.left = new_left
            shape.width = new_width
    if goals_card_bg is not None:
        goals_card_bg._element.getparent().remove(goals_card_bg._element)


def _fill_recap(slide, attribution, client_name, report_title, goals_bullets, audience_bullets,
                flight_label, geography_label_override=None, geography_names_override=None,
                zip_geography=False,
                campaign_flight_start=None, campaign_flight_end=None, polk=None,
                polk_sales_through=None, delivery=None, overview_lines=None):
    # St. James review, 2026-10-09: the period is when the campaign RAN --
    # the delivery file's own flights, each shown, with any dark gap named
    # under it -- never the attribution export's week-bucket labels.
    period = report_period_label(attribution, delivery)
    if period is None:
        raise MissingTokenError("report:recap/REPORT_PERIOD_LABEL: the export carries no "
                                "weekly/monthly trend tab to derive a period from -- "
                                f"warnings: {attribution.warnings}")
    # `geography_names_override` (Phase 5's target-market-derived list) wins
    # over `geography_label_override` (a bare string, Phase 4's own
    # plumbing) which wins over the export's own derivation -- see
    # `build_report_deck`'s docstring for why a list is preferred when both
    # are available (it also drives the overflow bullet below).
    if geography_names_override:
        geo = geography_label_from_names(geography_names_override)
    else:
        geo = (geography_label_override
               or geography_label_from_names(bought_geo_labels(delivery))
               or geography_label(attribution))
    if geo is None:
        raise MissingTokenError("report:recap/GEOGRAPHY_LABEL: no by-market breakdown, "
                                "station-pixel hint or zip data to derive a market from")
    name = client_name or attribution.client_name
    if not name:
        raise MissingTokenError("report:recap/CLIENT_NAME: not in the export and none supplied "
                                "-- confirm the advertiser first")
    audiences = ([plain_segment_name(humanize_segment(a)) for a in audience_bullets] if audience_bullets else
                 [audience_name(attribution, row.label) for row in attribution.by_audience[:4]])
    # 2026-09-06: when the Geography tile collapsed a 3+-market list down to
    # "N markets," the full list isn't lost -- it lands here, as its own
    # Audience-bullets line, never as a truncated join back in the tile.
    # Drawn from the SAME name source as the tile itself -- the override
    # list when one was given, never a stale export-derived overflow next
    # to an overridden tile.
    # A campaign bought as ZIP lists names its lists on the tile (B6), so a
    # bullet listing the DMAs those ZIPs fall in would contradict it.
    overflow = (geography_overflow_bullet_from_names(geography_names_override)
               if geography_names_override else
               None if zip_geography else geography_overflow_bullet(attribution))
    if overflow:
        audiences.append(overflow)
    if not audiences:
        raise MissingTokenError("report:recap/AUDIENCE_BULLETS: the export has no audience "
                                "breakdown and none was supplied")
    _fill_tokens(slide, {
        "CLIENT_NAME": name, "REPORT_TITLE": report_title,
        "REPORT_PERIOD_LABEL": period, "GEOGRAPHY_LABEL": geo,
    })
    gap = None      # the period label never lists dark dates (2026-12-17)
    # The booked flight running past the data (decision 2026-11): the period
    # is the data's, and the tile says the campaign carries on.
    booked = booked_beyond_data(attribution, delivery)
    period_label_shape = _shape_or_none(slide, "ReportPeriodTileLabel")
    if period_label_shape is not None and (gap or booked):
        bits = ["Report period"] + ([gap] if gap else []) + (
            [f"campaign runs through {booked.strftime('%b')} {booked.day}"] if booked else [])
        _set_shape_text(period_label_shape, " · ".join(bits[:1]) + (
            " · " + " · ".join(bits[1:]) if gap else f" (campaign runs through "
                                                      f"{booked.strftime('%b')} {booked.day})"))
    _shrink_to_one_line(_shape_or_none(slide, "ReportPeriodTileValue"), slide)
    _shrink_to_one_line(_shape_or_none(slide, "GeographyTileValue"), slide)
    if flight_label:
        progress = flight_progress_label(campaign_flight_start, campaign_flight_end,
                                         *report_period(attribution, delivery))
        _fill_tokens(slide, {
            "FLIGHT_LABEL": f"{flight_label} · {progress}" if progress else flight_label,
        })
    else:
        # 2026-09-06: a blank value with the tile still drawn read as a
        # broken box, not an intentional omission. Reflow, don't just
        # delete -- Matt's ruling: the survivors redistribute evenly across
        # the row's original span rather than leaving a gap, since Flight
        # is blank on EVERY Phase 3 report (this is the default look, not
        # an edge case) until Phase 5 links a proposal.
        _reflow_tile_row(slide, {"FlightTile"})
    if goals_bullets:
        _fill_bullets(slide, "GOALS_BULLETS", goals_bullets)
    elif overview_lines is not None:
        # No goals typed (2026-12-02): the box stays as "Campaign overview",
        # filled from the campaign's setup -- never goals written for the
        # client. Geography and flight are the tiles' own values.
        header = _shape_or_none(slide, "Text 14")
        if header is not None:
            _set_shape_text(header, report_wrapup.OVERVIEW_HEADER)
        flight = period if not flight_label else f"{period} (booked flight: {flight_label})"
        _fill_bullets(slide, "GOALS_BULLETS",
                      list(overview_lines) + [f"Geography: {geo}", f"Flight: {flight}"])
    else:
        # A caller that supplies neither (an older call site): the card is
        # dropped whole and the Audience card widens (item 6, 2026-09-22) --
        # never an empty card.
        _widen_audience_card_when_goals_absent(slide)
        _delete_named_shapes(slide, "GoalsBullets", "Text 14")
    _fill_bullets(slide, "AUDIENCE_BULLETS", audiences)

    # Phase 8: Polk's own sales window lags the website attribution period
    # above (a 30-day sales window, and the export itself carries no dates
    # to derive this from -- it's a rep-typed field, `polk_sales_through`).
    # Named shape `PolkSalesWindowNote` / token `{{POLK_SALES_WINDOW_NOTE}}`
    # -- deleted outright (never a blank line) whenever no Polk file is
    # attached to this report at all.
    if polk is not None:
        if polk_sales_through is not None:
            # %#d (Windows) vs %-d (Linux/Mac) both strip a leading zero from
            # the day -- this app runs on Windows (CLAUDE.md), so %d plus a
            # plain int() is used instead of either platform-specific flag.
            through = (f"{polk_sales_through.strftime('%b')} {polk_sales_through.day}, "
                      f"{polk_sales_through.year}")
            note = (f"Polk sales data: through {through} (30-day sales window) -- a separate "
                    f"period from the website attribution above.")
        else:
            note = "Polk sales data reflects a separate period from the website attribution above."
        _fill_tokens(slide, {"POLK_SALES_WINDOW_NOTE": note})
    else:
        _delete_named_shapes(slide, "PolkSalesWindowNote")


def _fill_highlights(slide, attribution, delivery, highlight_bullets, include_conversions=False,
                     cost_per_visit=None, client_name=None, ott=None):
    """`include_conversions` fills a fourth tile, {{HEADLINE_CONVERSIONS}}
    -- the count, with the sales amount appended only when it's genuinely
    > 0 (WAEPA's own $0 case is real: a count without a value, and a tile
    reading "37 ($0)" would be a confident wrong claim). When it's False
    (conversions absent, or the rep's own toggle turned them off), the
    fourth tile is reflowed away -- see _HIGHLIGHTS_TILE_ROW's own note on
    why that reflow is a safe no-op on a template that hasn't been updated
    to name its tiles yet.

    HEADLINE_IMPRESSIONS is OTT + live sports COMBINED when a sports block
    is present -- see combined_headline_impressions's own docstring for the
    2026-09-08 finding this settles (a client who bought both bought one
    campaign; sports stays visibly broken out on its own report:live_sports
    slide, never silently folded in with nothing to show for it)."""
    headline_impressions = combined_headline_impressions(attribution, delivery)
    tokens = {
        "HEADLINE_IMPRESSIONS": _int(headline_impressions),
        "HEADLINE_UNIQUE_VISITORS": _int(attribution.attributed_unique_visitors),
        "HEADLINE_ATTRIBUTED_RATE": _pct(attribution.attributed_rate),
    }
    lead_tile = visits_tile(attribution)
    if lead_tile:
        # "Lead with: Total page views": the page views lead, the households
        # go under them, and the tile's month-over-month caption (a change in
        # unique visitors) goes, since it would read as a change in page views.
        tokens["HEADLINE_UNIQUE_VISITORS"] = lead_tile[0]
        label = _shape_or_none(slide, "VisitorsTileLabel")
        if label is not None:
            _set_shape_text(label, lead_tile[1])
        _delete_named_shapes(slide, "VisitorsTileDelta")
    cpv = cpv_tile_value(cost_per_visit)
    tiles = ["ImpressionsTile", "VisitorsTile", "RateTile"]
    if include_conversions:
        value = _int(attribution.attributed_conversions)
        if attribution.sales_amount:
            value = f"{value} ({_money(attribution.sales_amount)})"
        tokens["HEADLINE_CONVERSIONS"] = value
        tiles.append("ConversionsTile")
    elif cpv:
        # CPV takes the conversions slot when there are no conversions.
        tokens["HEADLINE_CONVERSIONS"] = cpv
        tiles.append("ConversionsTile")
        label = _shape_or_none(slide, "ConversionsTileLabel")
        if label is not None:
            _set_shape_text(label, CPV_TILE_LABEL)
    combined = retargeting_combined_impressions(headline_impressions, ott)
    if combined:
        # E3 (wrap-up bank review, 2026-11-30): with retargeting on the order,
        # the tile is everything delivered, the split its label.
        tokens["HEADLINE_IMPRESSIONS"] = _int(combined["total"])
        label = _shape_or_none(slide, "ImpressionsTileLabel")
        if label is not None:
            _set_shape_text(label, combined["label"])
    _fill_tokens(slide, tokens)
    span = list(_HIGHLIGHTS_TILE_ROW)
    if include_conversions and cpv and _shape_or_none(slide, "ConversionsTile") is not None:
        _clone_tile(slide, "ConversionsTile", "CpvTile")
        _set_shape_text(_shape(slide, "CpvTileValue"), cpv)
        _set_shape_text(_shape(slide, "CpvTileLabel"), CPV_TILE_LABEL)
        tiles.append("CpvTile")
        span.append("CpvTile")
    if tiles != list(_HIGHLIGHTS_TILE_ROW):
        _layout_tiles(slide, tiles, span)
    items = highlight_bullets or default_highlight_bullets(attribution, delivery, client_name=client_name)
    _fill_head_detail_bullets(slide, "HIGHLIGHTBullets", items, max_items=4)
    _shrink_bullet_box_to_fit(slide, "HIGHLIGHTBullets")

    # Phase 8's Cost Per Visit toggle -- named shape `CostPerVisitNote` /
    # token `{{COST_PER_VISIT_NOTE}}`, same "PlanVsActualNote" slot style
    # (a short caption under a KPI row), deleted outright whenever there's
    # nothing to show (the toggle is off, or `compute_cost_per_visit`
    # produced neither half). CTV and retargeting are named on SEPARATE
    # clauses, never blended into one figure -- see that function's own
    # docstring for why.
    # Two decimals, not `_money`'s whole-dollar rounding -- a retargeting
    # cost per CLICK is routinely sub-dollar, where "$0" or "$1" would be a
    # confident wrong claim in either direction.
    # St. James review, 2026-10-09: CTV cost per visitor is a TILE now
    # (above); the caption only ever carries the retargeting cost per click,
    # a different unit that has no tile of its own.
    cpv_bits = []
    if cost_per_visit and cost_per_visit.get("retargeting_per_click"):
        cpv_bits.append(f"OTT retargeting cost per click: "
                        f"${cost_per_visit['retargeting_per_click']:,.2f}")
    if cpv_bits:
        _fill_tokens(slide, {"COST_PER_VISIT_NOTE": ". ".join(cpv_bits) + "."})
    else:
        _delete_named_shapes(slide, "CostPerVisitNote")


def retargeting_combined_impressions(streaming_impressions, ott):
    """{"total", "streaming", "retargeting", "label"} -- streaming TV plus
    the retargeting banners, for the impressions tile (E3); None without a
    retargeting export."""
    rt = int(getattr(ott, "impressions", 0) or 0) if ott is not None else 0
    if not rt or not streaming_impressions:
        return None
    return {"total": int(streaming_impressions) + rt, "streaming": int(streaming_impressions),
            "retargeting": rt,
            "label": f"{_int(streaming_impressions)} streaming TV + {_int(rt)} retargeting"}


TOP_PUBLISHERS_ROW_CAP = 5  # 2026-09-06: a design rule (what a client reads), not a fit guess
DELIVERED_VS_BOOKED_LABEL = "Delivered vs. booked"
CTV_SHARE_RUNNING_LABEL = "Delivered on Connected TV"
# A line that has ended "delivered in full" at this share of its goal; a
# running line is "on pace" at this share of its goal prorated to date.
PACING_FULL_SHARE = 0.98
PACING_ON_PACE_SHARE = 0.95


def line_pacing_facts(delivery, as_of):
    """{"flights": [...], "sentence"} or None -- delivery against each line's
    own goal, PRORATED to `as_of` (the report's last data date) for a line
    still running. Lines are grouped by their dates; each group is "ended"
    or "running". The sentence is written only when every group can be
    stated ("delivered in full" / "is on pace" / "has delivered N% of its
    goal to date"); a full-flight goal is never set against part of a
    flight (community college review, 2026-11-23). None without per-line
    goals or an `as_of` date."""
    as_of = _as_day(as_of)
    lines = [l for l in (_get(delivery, "booked_lines") or []) if _get(l, "booked")
             and _as_day(_get(l, "start")) and _as_day(_get(l, "end"))]
    if not lines or not as_of:
        return None
    # A flight is the lines that start together; each line is prorated on
    # its own dates (a line stopped early counts its own goal, in full).
    groups = {}
    for line in lines:
        start, end = _as_day(_get(line, "start")), _as_day(_get(line, "end"))
        if start > as_of:
            continue
        booked, delivered = int(_get(line, "booked") or 0), int(_get(line, "delivered") or 0)
        ended = end <= as_of
        goal = booked if ended else booked * ((as_of - start).days + 1) / ((end - start).days + 1)
        g = groups.setdefault(start, {"end": end, "booked": 0, "delivered": 0, "goal": 0.0,
                                      "ended": True})
        g["end"] = max(g["end"], end)
        g["booked"] += booked
        g["delivered"] += delivered
        g["goal"] += goal
        g["ended"] = g["ended"] and ended
    flights = []
    for start, g in sorted(groups.items()):
        flights.append({"start": start, "end": g["end"], "label": _day_span_label(start, g["end"]),
                        "ended": g["ended"], "booked": g["booked"], "delivered": g["delivered"],
                        "goal_to_date": round(g["goal"]),
                        "share_of_goal_to_date": g["delivered"] / g["goal"] if g["goal"] else None})
    if not flights or any(f["share_of_goal_to_date"] is None for f in flights):
        return None
    full = [f["label"] for f in flights if f["ended"] and f["share_of_goal_to_date"] >= PACING_FULL_SHARE]
    on_pace = [f["label"] for f in flights if not f["ended"]
               and f["share_of_goal_to_date"] >= PACING_ON_PACE_SHARE]
    other = [f for f in flights if f["label"] not in full and f["label"] not in on_pace]
    bits = []
    if full:
        bits.append(f"the {_join_words(full)} flight{'s' if len(full) > 1 else ''} "
                    f"delivered in full")
    if on_pace:
        bits.append(f"the {_join_words(on_pace)} flight{'s' if len(on_pace) > 1 else ''} "
                    f"{'are' if len(on_pace) > 1 else 'is'} on pace")
    for f in other:
        bits.append(f"the {f['label']} flight "
                    + (f"delivered {_pct(f['share_of_goal_to_date'], 0)} of its goal" if f["ended"]
                       else f"has delivered {_pct(f['share_of_goal_to_date'], 0)} of its goal to date"))
    joined = bits[0] if len(bits) == 1 else ", ".join(bits[:-1]) + ", and " + bits[-1]
    sentence = _sentence_case(joined) + "."
    return {"flights": flights, "sentence": sentence}


def _fill_delivery_recap(slide, delivery, narrative_override=None, plan_vs_actual=None,
                         attribution=None):
    """v0_3: five tiles (CTV share joins the four originals), the publisher
    table alone in the left column, and the chart region now carrying the
    DAYPART breakdown -- the publisher bar chart was dropped because it and
    the publisher table said the same thing, and the table carries VCR too.
    CreativeTable moved off this slide to report:delivery_breakdown.

    `attribution` (NWFCU review, 2026-09-17, optional -- None degrades to
    today's name/impressions/vcr shape exactly) joins the delivery export's
    own publisher names against `attribution.by_channel`'s per-channel
    attributed rate, ADDING a "rate" column via `_fill_named_table`'s own
    graceful column-count degrade -- same "activates on its own once the
    template has room" shape as BreakdownTable's conv_rate column. A
    publisher name that doesn't match any `by_channel` row (the two exports
    don't always name channels identically) simply shows "--" for rate,
    never a guess.

    `plan_vs_actual` (Highlights/Takeaways rework, `plan_vs_actual_facts()`'s
    own return or None) fills v0_7's named `PlanVsActualNote` shape
    (`{{PLAN_VS_ACTUAL_NOTE}}`, sitting under `DeliveryNarrative`) with a
    one-line planned-vs-delivered summary -- the fallback for markets that
    didn't match the geo table's own row-level augmentation (see
    `_fill_delivery_breakdown`). **The shape is DELETED, not left with an
    unfilled token, whenever there's no note to show** (`plan_vs_actual` is
    None, or genuinely has nothing to say) -- Matt's own v0_7 instruction,
    so a blank line never renders. A template older than v0_7 simply
    doesn't have this shape at all, so `_delete_named_shapes` no-ops on it.
    """
    narrative = narrative_override or (
        f"Delivered {_int(delivery.delivered_impressions)} impressions "
        f"at a {_pct(delivery.vcr, 1)} completion rate.")
    pacing = (line_pacing_facts(delivery, data_end(attribution, delivery))
              if attribution is not None and booked_beyond_data(attribution, delivery) else None)
    if pacing and pacing["sentence"] not in narrative:
        narrative = f"{narrative.rstrip()} {pacing['sentence']}"
    _fill_tokens(slide, {
        "DELIVERED_IMPRESSIONS": _int(delivery.delivered_impressions),
        "VCR": _pct(delivery.vcr, 1),
        "FREQUENCY": f"{delivery.frequency:.1f}",
        "UNIQUES": _int(delivery.uniques),
        "DELIVERY_NARRATIVE": narrative,
    })
    if plan_vs_actual:
        totals = plan_vs_actual["totals"]
        pct = (f"{totals['pct_of_plan'] * 100:.0f}% of plan"
              if totals["pct_of_plan"] is not None else "plan not stated")
        _fill_tokens(slide, {
            "PLAN_VS_ACTUAL_NOTE": (
                f"Planned vs. delivered: {_int(totals['planned'])} planned, "
                f"{_int(totals['delivered'])} delivered ({pct}) across "
                f"{plan_vs_actual['matched_count']} of {plan_vs_actual['total_markets']} "
                f"markets matched."),
        })
    else:
        _delete_named_shapes(slide, "PlanVsActualNote")
    # ctv_share is None (never 0.0) when the export has no OTT-distribution
    # tab -- a tile reading "0.0%" would be a confident wrong claim, so the
    # whole tile is removed and the remaining four reflow across the row,
    # exactly as the Flight tile does on the recap slide.
    # St. James review, 2026-10-09: a CTV share that rounds to 100.0% tells
    # a client nothing on a CTV product -- that slot shows delivered vs.
    # booked instead, when the export carries a booked figure.
    # Community college review, 2026-11-23: while the booked flight is still
    # running, delivered vs. booked sets part of a flight against all of it
    # ("67.1%") -- the tile shows the Connected TV share instead, to two
    # decimals when one would round it to 100.0%. Pacing, when the lines'
    # own goals allow it, is a prorated sentence (`line_pacing_facts`).
    booked = _get(delivery, "booked_impressions")
    running = attribution is not None and booked_beyond_data(attribution, delivery) is not None
    # The same fifth tile in a monthly, a multi-month and a wrap-up report
    # (bank wrap-up review, 2026-12-17): the share delivered on connected
    # TV whenever the export has it. It used to give way to "Delivered vs.
    # booked" once the share rounded to 100.0%, so one campaign's monthly and
    # wrap-up reports showed different tiles. Delivered vs. booked is the
    # fallback for an ended flight with no device split, never mid-flight.
    if delivery.ctv_share is not None:
        share = delivery.ctv_share
        digits = 1 if round(share * 1000) < 1000 or share >= 1 else 2
        _fill_tokens(slide, {"CTV_SHARE": _pct(share, digits)})
        label = _shape_or_none(slide, "CtvShareTileLabel")
        if label is not None:
            _set_shape_text(label, CTV_SHARE_RUNNING_LABEL)
    elif booked and delivery.delivered_impressions and not running:
        _fill_tokens(slide, {"CTV_SHARE": _pct(delivery.delivered_impressions / booked, 1)})
        label = _shape_or_none(slide, "CtvShareTileLabel")
        if label is not None:
            _set_shape_text(label, DELIVERED_VS_BOOKED_LABEL)
    else:
        _reflow_tile_row(slide, {"CtvShareTile"}, tile_names=_DELIVERY_TILE_ROW)

    publishers = sorted(delivery.top_publishers, key=lambda p: p[1],
                        reverse=True)[:TOP_PUBLISHERS_ROW_CAP]
    channel_rate = ({row.label: row.attributed_rate for row in attribution.by_channel}
                    if attribution is not None and attribution.by_channel else {})
    pub_fields = ["name", "impressions", "vcr"]
    pub_full_fields = ["name", "impressions", "vcr", "rate"]
    warnings = _fill_named_table(
        slide, "TopPublishersTable", "TOP_PUBLISHERS_ROWS",
        [{"name": name, "impressions": _int(count),
          "vcr": _pct(delivery.channel_vcr[name], 1) if name in delivery.channel_vcr else "--",
          "rate": _pct(channel_rate[name], 2) if name in channel_rate else "--"}
         for name, count, _pct_share in publishers],
        pub_fields + (["rate"] if channel_rate else []), full_fields=pub_full_fields)

    region = _shape(slide, "ChartRegion")
    label_shape = _shape(slide, "ChartRegionLabel")
    png = report_charts.render_bar_chart(
        [label for label, _count in delivery.by_daypart],
        [count for _label, count in delivery.by_daypart],
        region.width, region.height,
        value_labels=[_int(count) for _label, count in delivery.by_daypart])
    _place_image(slide, region, label_shape, png)
    return warnings


FLIGHT_TABLE_COLUMNS = ("Dates", "Impressions", "Households", "Frequency", "Attributed rate")


def _fill_delivery_breakdown_by_flight(slide, delivery, attribution, narrative_override=None):
    """report:delivery_breakdown for a campaign with 2+ flights (St. James
    review, 2026-10-09): one row per flight -- Dates | Impressions |
    Households | Frequency | Attributed rate -- in the geography table's own
    slot, and the geography split (when there's more than one geo) moved to
    the slide's second table slot. Every figure is the delivery file's own,
    except the attributed rate, which comes from the weeks inside each
    flight (`flight_rates`)."""
    flights = flight_rates(attribution, delivery)
    warnings = _fill_named_table(
        slide, "DeliveryByGeoTable", "DELIVERY_BY_GEO_ROWS",
        [{"dates": f["dates"], "impressions": _int(f["impressions"]),
          "households": _int(f["households"]) if f["households"] else "--",
          "frequency": f"{f['frequency']:.1f}" if f["frequency"] else "--",
          "rate": _pct(f["attributed_rate"]) if f["attributed_rate"] is not None else "--"}
         for f in flights],
        ["dates", "impressions", "households", "frequency", "rate"])
    table = _shape(slide, "DeliveryByGeoTable").table
    for cell, text in zip(table.rows[0].cells, FLIGHT_TABLE_COLUMNS):
        _set_cell_text(cell, text)
    header = _shape_or_none(slide, "DeliveryByGeoHeader")
    if header is not None:
        _set_shape_text(header, "DELIVERY BY FLIGHT")
    geo = sorted(delivery.by_geo or [], key=lambda g: -g[1])
    creative_table = _shape_or_none(slide, "DeliveryByCreativeTable")
    if len(geo) > 1 and creative_table is not None and len(creative_table.table.columns) == 3:
        warnings += _fill_named_table(
            slide, "DeliveryByCreativeTable", "DELIVERY_BY_CREATIVE_ROWS",
            [{"label": geo_display_label(label), "impressions": _int(count),
              "vcr": _pct(delivery.geo_vcr[label], 1) if label in delivery.geo_vcr else "--"}
             for label, count in geo],
            ["label", "impressions", "vcr"])
        for cell, text in zip(creative_table.table.rows[0].cells, ("Geography", "Delivered", "VCR")):
            _set_cell_text(cell, text)
        geo_header = _shape_or_none(slide, "DeliveryByCreativeHeader")
        if geo_header is not None:
            _set_shape_text(geo_header, "DELIVERY BY GEOGRAPHY")
    else:
        _delete_named_shapes(slide, "DeliveryByCreativeTable", "DeliveryByCreativeHeader")
    _delete_named_shapes(slide, "ChartRegion", "ChartRegionLabel", "Text 5")
    fallback = f"The campaign ran in {len(flights)} flights"
    _fill_tokens(slide, {
        "DELIVERY_BREAKDOWN_NOTE": "How delivery split across flights"
                                   + (" and geography." if len(geo) > 1 else "."),
        "DELIVERY_BREAKDOWN_NARRATIVE": narrative_override or fallback + ".",
    })
    return warnings


def _fill_delivery_breakdown(slide, delivery, narrative_override=None, plan_vs_actual=None,
                             attribution=None):
    if attribution is not None and len(campaign_flights(delivery)) >= 2:
        return _fill_delivery_breakdown_by_flight(slide, delivery, attribution,
                                                  narrative_override=narrative_override)
    return _fill_delivery_breakdown_by_geo(slide, delivery, narrative_override=narrative_override,
                                           plan_vs_actual=plan_vs_actual)


def _fill_delivery_breakdown_by_geo(slide, delivery, narrative_override=None, plan_vs_actual=None):
    """report:delivery_breakdown -- geography ONLY (item 1, 2026-09-22
    review, superseding v0_3's own two-table design). Creative moved off
    this slide entirely: it used to show a 3-column, 3-row creative table
    here AND a 6-column creative table on report:attribution_breakdown --
    the same creatives, different columns, on two different slides. That's
    now ONE merged table on attribution_breakdown (`_fill_attribution_
    breakdown`'s own Creative-dimension branch), and this slide carries
    only what it's actually named for. `DeliveryByCreativeTable`/
    `DeliveryByCreativeHeader` and the VCR-by-creative chart
    (`ChartRegion`/`ChartRegionLabel`/`Text 5`, "COMPLETION RATE BY
    CREATIVE") are deleted UNCONDITIONALLY now, never filled -- see the
    v0_14 migration for the template side of this. The caller decides
    whether this slide exists at all -- see `delivery_breakdown_applies`,
    now geography-only too.

    `plan_vs_actual` (Highlights/Takeaways rework, `plan_vs_actual_facts()`'s
    own return or None) supplies DeliveryByGeoTable's `planned`/`pct_of_plan`
    values, matched per row by the SAME normalized-label match
    `plan_vs_actual_facts` already used. **Superseded 2026-09-13: Planned/
    % of plan are no longer left blank when the toggle is off -- those two
    columns are REMOVED from the table entirely** (`_fill_named_table`'s
    `full_fields` mechanism), because an empty column on a client slide
    reads as missing data, not as "nothing to show here." `geo_fields` is
    the 5-field list only when `plan_vs_actual` is truthy; otherwise the
    plain 3-field list, with `full_fields` always the 5-field list so
    `_fill_named_table` can tell which two columns to drop -- but only
    when the real template still HAS 5 columns, so a pre-v0_7 3-column
    template (which structurally can't show them regardless of the toggle)
    still falls through to the old graceful column_warning unchanged.
    """
    geo = list(delivery.by_geo or [])
    total = delivery.delivered_impressions or sum(c for _l, c in geo) or 0

    warnings = []
    # v0_7 widened DeliveryByGeoTable to 5 columns -- Geography |
    # Planned | Delivered | % of plan | VCR. Matt's 2026-09-13 ruling:
    # with no plan data (toggle off), Planned/% of plan are REMOVED,
    # not left blank -- `full_fields` below is what lets
    # `_fill_named_table` know which two columns to drop, and only
    # does so when the real template still has all 5 (a pre-v0_7
    # 3-column template can't show them regardless of the toggle, and
    # falls through to the old graceful column_warning unchanged).
    geo_fields = (["label", "planned", "impressions", "pct_of_plan", "vcr"] if plan_vs_actual
                 else ["label", "impressions", "vcr"])
    plan_by_label = {}
    if plan_vs_actual:
        for row in plan_vs_actual["rows"]:
            for label, _count in geo:
                if _geo_labels_match(row["label"], label):
                    plan_by_label[label] = row
    # B4 (wrap-up bank review, 2026-11-30): the creative block goes BEFORE
    # the table is sized -- its header at 4.25in used to be the floor an
    # eight-row table was squeezed above, at 6pt -- and the freed right half
    # carries a map of where the impressions ran.
    region = _shape_or_none(slide, "ChartRegion")
    map_box = ((region.left, region.top, region.width,
                Emu(int(_shape(slide, "DeliveryBreakdownNarrative").top) - int(region.top)
                    - int(0.15 * 914400)))
               if region is not None and _shape_or_none(slide, "DeliveryBreakdownNarrative")
               is not None else None)
    map_header = _shape_or_none(slide, "Text 5")
    _delete_named_shapes(slide, "DeliveryByCreativeTable", "DeliveryByCreativeHeader",
                         "ChartRegion", "ChartRegionLabel")
    warnings += _fill_named_table(
        slide, "DeliveryByGeoTable", "DELIVERY_BY_GEO_ROWS",
        [{"label": geo_display_label(label),
          "impressions": _int(count),
          # Real, impression-weighted VCR from the flight-detail tab --
          # the geo tab itself carries impressions only. "--" only when
          # that tab genuinely can't supply one, never a borrowed number.
          "vcr": (_pct(delivery.geo_vcr[label], 1)
                  if label in delivery.geo_vcr else "--"),
          "planned": (_int(plan_by_label[label]["planned"]) if label in plan_by_label else ""),
          "pct_of_plan": (_pct(plan_by_label[label]["pct_of_plan"], 0)
                         if label in plan_by_label and plan_by_label[label]["pct_of_plan"] is not None
                         else "")}
         for label, count in sorted(geo, key=lambda g: -g[1])],
        geo_fields,
        full_fields=["label", "planned", "impressions", "pct_of_plan", "vcr"])

    zip_values = {z: v for z, v in (delivery.delivery_map or {}).items() if v}
    png = None
    if map_box is not None and len(zip_values) >= 3:
        png, _missing = report_charts.render_zip_map(
            zip_values, map_box[2], map_box[3], legend_title="Impressions delivered",
            value_format=lambda v: f"{v:,.0f}")
    if png:
        _place_picture(slide, map_box[0], map_box[1], map_box[2], map_box[3], png)
        if map_header is not None:
            _set_shape_text(map_header, "WHERE THE IMPRESSIONS RAN")
    elif map_header is not None:
        map_header._element.getparent().remove(map_header._element)

    lead_geo = max(geo, key=lambda g: g[1]) if geo else None
    note = "How delivery split across geography."
    narrative_bits = []
    if lead_geo and total:
        narrative_bits.append(
            f"{lead_geo[0]} took {lead_geo[1] / total * 100:.0f}% of delivery")
    _fill_tokens(slide, {
        "DELIVERY_BREAKDOWN_NOTE": note,
        "DELIVERY_BREAKDOWN_NARRATIVE": narrative_override or (
            "; ".join(narrative_bits) + "." if narrative_bits else ""),
    })

    return warnings


def attribution_breakdown_applies(attribution, delivery=None):
    """Whether report:attribution_breakdown has anything to say -- NWFCU
    review, 2026-09-17, a real find: `pick_breakdown_dimension` always
    returns SOME dimension, falling back to Market even when the export
    has just one market, so a single-market/single-audience/single-
    creative campaign was rendering a one-row "breakdown" table that
    breaks nothing down. Dropped entirely when every dimension tops out
    at one row -- the same show-what-matters rule `delivery_breakdown_
    applies` (below) already follows for its own slide."""
    return (len(campaign_market_rows(attribution)) > 1
           or (len(substantive_rows(attribution.by_audience)) > 1
               and not audiences_sequential(attribution, delivery))
           or (len(substantive_rows(attribution.by_creative)) > 1
               and creative_rates_comparable(attribution, delivery)))


def response_profile_applies(attribution):
    """Whether report:response_profile has anything to show -- real find,
    2026-09-21 (a Ted Britt attribution export that genuinely carries
    neither a recency nor a referral-domain tab, confirmed by reading the
    file, not assumed from a warning -- the parser emits none for either
    tab's absence). This slide was built "always present" (2026-09-10)
    because every real fixture on hand at the time had both; a real export
    missing both turned that assumption into a hard MissingTokenError that
    blocked Generate entirely, for a client whose export otherwise parses
    cleanly. Dropped entirely when NEITHER `recency_facts` nor
    `referral_facts` has anything -- the same show-what-matters rule
    `attribution_breakdown_applies`/`delivery_breakdown_applies` already
    follow for their own slides. Deliberately narrower than a full partial-
    degrade: when only ONE of the two is missing, `_fill_response_profile`
    still raises -- that half's shapes (`Text 2`/`Text 3`/`ChartRegion` for
    recency, `Text 4`/`ReferralTable` for referral) aren't uniquely named
    for a safe per-half delete the way `DayOfWeekHeader`/`DayOfWeekTable`
    are, and no real fixture has exercised that combination yet to justify
    naming them for it.

    **Item 3B, 2026-09-22 review:** when BOTH recency and referral are
    present but BOTH are reconciliation-flagged (`data_reconciliation_
    facts`'s own coverage/sample check, via each dict's own "reliable"
    key) and the week itself isn't uneven either, there is no reliable
    content left for this slide to show -- dropped entirely rather than
    presenting a slide built from nothing but caveated numbers. Confirmed
    against Netmaker's own real export (recency 8/177 visitors, referral
    9/177, a flat week). Deliberately narrow: this new check only fires
    when both tabs are genuinely PRESENT -- the "one tab missing entirely"
    gap noted above is untouched, since no real fixture has exercised it
    either way.
    """
    recency = recency_facts(attribution)
    referral = referral_facts(attribution)
    if recency is None and referral is None:
        return False
    if recency is not None and referral is not None:
        if not recency["reliable"] and not referral["reliable"]:
            day_of_week = day_of_week_facts(attribution)
            if not (day_of_week and day_of_week.get("uneven")):
                return False
    return True


def delivery_breakdown_applies(delivery):
    """Whether report:delivery_breakdown has anything to say. Geography
    ONLY now (item 1, 2026-09-22 review -- creative moved to
    attribution_breakdown's own merged table, see `_fill_delivery_
    breakdown`'s docstring): one geo option is not a breakdown, so the
    slide is dropped entirely -- Netmaker's own real case, a single-DMA
    campaign that used to render with a blank geography section and a
    creative table that duplicated attribution_breakdown's own."""
    if delivery is None:
        return False
    return len(delivery.by_geo or []) > 1 or len(campaign_flights(delivery)) >= 2


LIVE_SPORTS_EVENT_ROW_CAP = 10  # 2026-09-08: a design rule (what a client reads), same
                                # reasoning as TOP_PUBLISHERS_ROW_CAP
_LIVE_SPORTS_TILE_ROW = ("SportsImpressionsTile", "SportsVcrTile", "SportsPacingTile")


def live_sports_applies(delivery):
    """Whether report:live_sports has anything to show -- a live-sports
    package detected inside the delivery workbook (attribution_import.py's
    own _SPORTS_EVENT detection). Most delivery exports don't carry one, so
    this is False far more often than True."""
    return delivery is not None and delivery.live_sports is not None



def live_sports_games_label(live_sports):
    """The games tile's label -- "Live games: 15 NFL, 25 college football" --
    or "Live games" when no game names its sport."""
    split = live_sports.games_by_sport() if live_sports is not None else []
    if not split:
        return "Live games"
    return "Live games: " + ", ".join(f"{n} {sport}" for sport, n in split)


def live_sports_market_label(live_sports):
    """The sports package's market(s) as a client reads them: the export's
    labels normalized and merged (`merge_market_rows`), at most two named."""
    markets = merge_market_rows(getattr(live_sports, "markets", None) or [])
    names = [name for name, _count in markets]
    if not names:
        names = [_dma_display_name(getattr(live_sports, "delivered_geo", ""))]
    names = [n for n in names if n]
    if len(names) > 2:
        return f"{len(names)} markets"
    return " and ".join(names)


def sports_viewers_label(delivery, sports_label=None):
    """The recap's audience line for a sports package: "Live NFL & college
    football viewers" from the games' own sports, else "<label> viewers"."""
    ls = delivery.live_sports if live_sports_applies(delivery) else None
    sports = [sport for sport, _n in ls.games_by_sport()] if ls is not None else []
    if sports:
        return f"Live {' & '.join(sports)} viewers"
    return f"{sports_label or 'Live Sports'} viewers"


def is_sports_audience_line(text, sports_label=None):
    """Whether a typed audience line just names the sports campaign ("Live
    Sports", the sports label) rather than an audience."""
    norm = re.sub(r"[^a-z ]", "", str(text or "").lower()).strip()
    names = {"live sports", "sports", re.sub(r"[^a-z ]", "", str(sports_label or "").lower()).strip()}
    return norm in names


def live_sports_facts(ls):
    """facts["live_sports"]: what the sports delivery slide shows. No
    flight goal and no delivered-vs-goal figure -- a full-flight goal set
    against mid-flight delivery reads as a shortfall (community college
    review, 2026-11-23). Games are rows with an event name (`is_game`);
    packages and markets are client-facing names, never RFPIDs or DMA
    codes."""
    import attribution_import
    games = ls.games()   # the same game across RFPIDs/networks counted once
    return {
        "packages": attribution_import.plain_package_names(ls.package_type),
        "market": live_sports_market_label(ls),
        "delivered_impressions": ls.delivered_impressions,
        "vcr": ls.vcr,
        "game_count": len(games),
        "games_by_sport": [{"sport": sport, "games": n} for sport, n in ls.games_by_sport()],
        "top_events": [{"event": attribution_import.event_display_name(e.event, e.package),
                        "network": e.network, "date": e.day.isoformat() if e.day else None,
                        "impressions": e.delivered_impressions}
                       for e in games[:5]],
        "by_network": [{"network": n, "impressions": c} for n, c in ls.by_network],
    }


def attribution_import_sports_label(live_sports):
    """The default sports label ("Live NFL") from the package type."""
    import attribution_import
    return attribution_import.sports_label_from_package(
        getattr(live_sports, "package_type", "") if live_sports is not None else "")

def combined_headline_impressions(attribution, delivery):
    """OTT + live sports, combined -- a real WAEPA-adjacent finding
    (a community college's live-sports package, 2026-09-08): the export's own totals
    NEVER combine the two blocks (confirmed against the real file's own
    DETAILS BY FLIGHT/KPI DELIVERY totals, both OTT-only), because Premion's
    dashboard treats them as two separate campaigns. But a client who bought
    both OTT and a live-sports package bought one combined flight, and the
    Highlights tile is the ONE number a client remembers -- reporting only
    the OTT half of what they paid for undercounts the campaign. Sports
    stays visibly BROKEN OUT on its own report:live_sports slide (its own
    tiles, its own event table) rather than folded silently into the
    Highlights number with nothing to show for it -- "combined, with sports
    broken out" is the settled shape, not a plain sum with no trace of where
    the sports share went. `DeliveryExport.delivered_impressions` itself is
    never mutated to include sports -- every other caller of that field
    (delivery recap, delivery breakdown, facts payload's own "delivery"
    section) keeps meaning "OTT only," unchanged."""
    base = delivery.delivered_impressions if delivery is not None else attribution.delivered_impressions
    sports = delivery.live_sports.delivered_impressions if live_sports_applies(delivery) else 0
    return base + sports


# When the two files' impression totals differ (auto group, Oct 2026: 150,206
# delivered vs. 153,205 in the attribution file), each slide says which one
# it shows (auto group review, 2026-11). Delivery-based: the headline tiles and the
# delivery slides. Attribution-based: anything that splits impressions by
# audience, creative, market or ZIP, and every attributed rate.
IMPRESSION_BASIS_SLIDES = {"report:highlights": "delivery", "report:delivery_recap": "delivery",
                           "report:attribution_breakdown": "attribution",
                           "report:audience_comparison": "attribution",
                           "report:zip_analysis": "attribution"}


IMPRESSION_BASIS_MIN_DIFF = 0.005


def impression_basis_note(attribution, delivery, basis):
    """The footnote for a slide built on `basis` ("delivery"/"attribution"),
    or None when there's no delivery file or the two totals agree.

    The comparison is campaign to campaign: the attribution file's own count
    against the SAME campaign's delivery (the targeted OTT figure; the
    sports block's on a sports-only report, whose `delivery` is already the
    sports view). Never against the targeted + sports combined headline --
    that read "differs from the 1,664,580 delivered" on a targeted file that
    matched its own 1,074,362 exactly (community college review,
    2026-11-23)."""
    if delivery is None or attribution is None:
        return None
    shown = int(delivery.delivered_impressions or 0)
    own = int(attribution.delivered_impressions or 0)
    if not own or shown == own:
        return None
    # B2 (wrap-up bank review, 2026-11-30): a difference under half a
    # percent is rounding between two systems, not worth a footnote on
    # every slide (the bank's two files differed by one impression).
    if abs(shown - own) < max(shown, own) * IMPRESSION_BASIS_MIN_DIFF:
        return None
    # The attribution file's own total is the rates' denominator, never a
    # figure on a slide (ATTRIBUTION_REPORT_PLAN.md Correction 3), so the
    # note names the report, not its number.
    if basis == "delivery":
        return (f"Impressions: {_int(shown)} delivered, per the delivery report. Attributed rates "
                f"use the attribution report's own impression count, which differs.")
    return (f"Impressions on this slide are the attribution report's own count, which differs from "
            f"the {_int(shown)} delivered in the delivery report.")


_MONTH_NAMES = ("january", "february", "march", "april", "may", "june", "july", "august",
                "september", "october", "november", "december")


def estimated_periods(attribution):
    """The stitched workbook's estimated periods ("June", "July"), in order --
    figures projected to fill a tracking gap. [] for an ordinary export."""
    return [p["period"] for p in getattr(attribution, "period_summary", None) or []
            if p.get("estimated")]


def estimated_periods_note(attribution):
    """"June\u2013July figures are estimated (tracking gap)." -- or None.
    Consecutive single months read as a range; anything else is listed."""
    periods = estimated_periods(attribution)
    if not periods:
        return None
    months = [_MONTH_NAMES.index(p.strip().lower()) if p.strip().lower() in _MONTH_NAMES else None
              for p in periods]
    if (len(periods) > 1 and None not in months
            and months == list(range(months[0], months[0] + len(months)))):
        label = f"{periods[0]}\u2013{periods[-1]}"
    else:
        label = _join_words(periods)
    return f"{label} figures are estimated (tracking gap)."


# Slides that show attributed figures -- each carries the estimated-periods
# note when there is one (never estimates presented as actuals).
ESTIMATED_NOTE_SLIDES = ("report:recap", "report:highlights", "report:highlights_combined",
                         "report:attribution_breakdown", "report:audience_comparison",
                         "report:site_comparison", "report:response_profile",
                         "report:key_pages", "report:url_report", "report:zip_analysis",
                         "report:takeaways")


def _add_basis_footnote(slide, text):
    """A one-line footnote on the logo row, right of the logos, right-aligned
    -- every report slide keeps that strip clear."""
    inch = 914400
    existing = _shape_or_none(slide, "ImpressionBasisNote")
    if existing is not None:
        # One strip, one line: a second note joins the first.
        run = existing.text_frame.paragraphs[0].runs[0]
        if text not in run.text:
            run.text = f"{run.text}  {text}"
            _shrink_to_one_line(existing, slide, min_pt=REPORT_FOOTNOTE_MIN_FONT_PT)
        return existing
    box = slide.shapes.add_textbox(Emu(int(2.75 * inch)), Emu(int(7.02 * inch)),
                                   Emu(int(10.08 * inch)), Emu(int(0.26 * inch)))
    box.name = "ImpressionBasisNote"
    frame = box.text_frame
    frame.word_wrap = False
    frame.margin_top = frame.margin_bottom = 0
    para = frame.paragraphs[0]
    para.alignment = PP_ALIGN.RIGHT
    run = para.add_run()
    run.text = text
    run.font.size = assembly.Pt(8)
    run.font.color.rgb = RGBColor(0x6B, 0x72, 0x80)
    if not _shrink_to_one_line(box, slide, min_pt=REPORT_FOOTNOTE_MIN_FONT_PT):
        # Past the 7pt floor the footnote takes a second line, upward.
        box.top = Emu(int(box.top) - int(0.14 * inch))
        box.height = Emu(int(0.4 * inch))
    return box


def _fill_impression_basis_notes(prs, attribution, delivery):
    """The footer line: which impression total the slide shows, and which
    periods are estimated -- one line, both when both apply."""
    keys = _slide_by_key(prs)
    estimated = estimated_periods_note(attribution)
    for key in dict.fromkeys(list(IMPRESSION_BASIS_SLIDES) + list(ESTIMATED_NOTE_SLIDES)):
        if key not in keys:
            continue
        parts = [impression_basis_note(attribution, delivery, IMPRESSION_BASIS_SLIDES[key])
                 if key in IMPRESSION_BASIS_SLIDES else None,
                 estimated if key in ESTIMATED_NOTE_SLIDES else None]
        note = " ".join(p for p in parts if p)
        if note:
            _add_basis_footnote(prs.slides[keys[key]], note)


def _fill_live_sports(slide, live_sports, narrative_override=None, label=None):
    """report:live_sports -- a live-sports package riding inside the same
    delivery workbook as the OTT figures (attribution_import.py's own
    _SPORTS_EVENT detection note has the full story).

    Three tiles -- delivered, VCR, and the number of live games split by
    sport ("40" / "Live games: 15 NFL, 25 college football"). The third tile
    used to be delivery against the flight goal ("590,218 of 1,664,608");
    mid-flight that compares part of a flight with all of it and reads as a
    shortfall, so it's gone (community college review, 2026-11-23). Games
    are rows with an event name (`attribution_import.is_game`); a network-
    only row's impressions still count in the total row.

    ONE table: the game-level event breakdown, top N by impressions
    (LIVE_SPORTS_EVENT_ROW_CAP), with a final rolled-up row summing EVERY
    event row (not just the shown top N, and including network-only rows)
    so the true total is always visible. An optional league breakdown
    (SportsByLeagueTable) is shown only when more than one league actually
    ran. Package names are client-facing ("Live NFL + Live College
    Football"), the market is normalized and merged, and no RFPID or RFPI
    appears on the slide.
    """
    import attribution_import
    games = live_sports.games()   # a game bought under two RFPIDs or simulcast counts once
    packages = attribution_import.plain_package_names(live_sports.package_type)
    _fill_tokens(slide, {
        # v0_17 titles the slide "{{SPORTS_LABEL}} Delivery"; earlier
        # templates have no token and this is a no-op there.
        "SPORTS_LABEL": label or attribution_import_sports_label(live_sports),
        "SPORTS_IMPRESSIONS": _int(live_sports.delivered_impressions),
        "SPORTS_VCR": _pct(live_sports.vcr, 1),
        "SPORTS_PACING": _int(len(games)),
        "SPORTS_PACKAGE_TYPE": " + ".join(packages),
        "SPORTS_RFPID": "",
        "SPORTS_GEO": live_sports_market_label(live_sports),
    })
    _delete_named_shapes(slide, "SportsRfpidCaption")
    if games:
        tile_label = _shape_or_none(slide, "SportsPacingTileLabel")
        if tile_label is not None:
            _set_shape_text(tile_label, live_sports_games_label(live_sports))
    else:
        _reflow_tile_row(slide, {"SportsPacingTile"}, tile_names=_LIVE_SPORTS_TILE_ROW)

    top_events = games[:LIVE_SPORTS_EVENT_ROW_CAP]
    event_rows = [{
        "date": f"{e.day.strftime('%b')} {e.day.day}",
        "event": attribution_import.event_display_name(e.event, e.package), "network": e.network,
        "impressions": _int(e.delivered_impressions), "vcr": _pct(e.vcr, 1),
    } for e in top_events]
    total_impressions = sum(e.delivered_impressions for e in live_sports.events)
    total_completed = sum(e.completed_impressions for e in live_sports.events)
    total_vcr = total_completed / total_impressions if total_impressions else 0.0
    event_rows.append({
        "date": "", "event": f"All {label or attribution_import.DEFAULT_SPORTS_LABEL} delivery",
        "network": "", "impressions": _int(total_impressions), "vcr": _pct(total_vcr, 1),
    })
    warnings = _fill_named_table(
        slide, "SportsEventTable", "SPORTS_EVENT_ROWS", event_rows,
        ["date", "event", "network", "impressions", "vcr"])

    if len(live_sports.by_league) > 1:
        warnings += _fill_named_table(
            slide, "SportsByLeagueTable", "SPORTS_BY_LEAGUE_ROWS",
            [{"label": name, "impressions": _int(count)}
             for name, count in sorted(live_sports.by_league, key=lambda l: -l[1])],
            ["label", "impressions"])
    else:
        _delete_named_shapes(slide, "SportsByLeagueTable", "SportsByLeagueHeader")

    top_event = games[0] if games else None
    top_network = (max(live_sports.by_network, key=lambda n: n[1])
                  if live_sports.by_network else None)
    narrative_bits = []
    if top_event:
        narrative_bits.append(f"{attribution_import.event_display_name(top_event.event)} led all events with "
                              f"{_int(top_event.delivered_impressions)} impressions")
    if top_network:
        narrative_bits.append(f"{top_network[0]} was the leading network")
    _fill_tokens(slide, {
        "LIVE_SPORTS_NARRATIVE": narrative_override or (
            "; ".join(narrative_bits) + "." if narrative_bits else ""),
    })
    return warnings


# ---------------------------------------------------------------------------
# Live Sports website attribution (2026-11)
#
# A second, optional attribution export for the live-sports package: the same
# workbook format as the standard one, minus the audience and channel tabs.
# A report can carry standard only, sports only, or both. Everything here is
# computed facts; the comparison text is written by this code, and the
# drafting model is handed the facts only.
#
# Two rules that shape all of it:
#   * Unique visitors are never summed. Both campaigns fire the same pixel,
#     so the same person can be counted by each. Only additive figures
#     (delivered and attributed impressions, and the rate built from their
#     sums) get a combined value.
#   * Day of week is never shown or recommended for sports: a sports file's
#     day-of-week rows are the game schedule, not audience behaviour.
#     `sports_view` empties them before anything reads them.
# ---------------------------------------------------------------------------

SPORTS_OVERLAP_FOOTNOTE = "Visitors may overlap between campaigns."
STANDARD_CAMPAIGN_LABEL = "Targeted Streaming"
SPORTS_TOP_PAGES = 5
SPORTS_DETAIL_LEVELS = ("simple", "extended")
# Two flights count as the same period when both their starts and their ends
# are within this many days (Matt, 2026-11: "same months"). Unique-visitor
# rates are compared only then -- they fall as a flight gets longer, so a
# longer flight's lower rate says nothing about the campaign.
SAME_PERIOD_TOLERANCE_DAYS = 14
_COMPARISON_TOP_PAGES = 10
_COMPARISON_TOP_ZIPS = 10


def sports_view(attribution):
    """The sports file as every reader should see it: day-of-week rows
    emptied (they follow the game schedule), and no audience or channel rows
    (a sports export has none; a misfiled one shouldn't leak any). A copy --
    the parsed export itself is untouched."""
    if attribution is None:
        return None
    view = copy.copy(attribution)
    view.by_day_of_week = []
    view.by_audience = []
    view.by_channel = []
    return view


def export_data_period(attribution):
    """(start, end) of the dates an export's own data covers: the first
    weekly (else monthly) bucket's start, and the earlier of the last week's
    end and the last month's end -- a week bucket can run past the data
    (week of Oct 26 ends Nov 1 on data pulled through Oct 31) where the month
    bucket stops. Falls back to the export's flight span. (None, None) when
    the export has neither."""
    if attribution is None:
        return None, None
    weeks = [_as_day(_get(p, "day")) for p in (getattr(attribution, "weekly_trend", None) or [])]
    months = [_as_day(_get(p, "day")) for p in (getattr(attribution, "monthly_trend", None) or [])]
    weeks, months = [w for w in weeks if w], [m for m in months if m]
    start = min(weeks) if weeks else (min(months) if months else _as_day(attribution.flight_start))
    ends = []
    if weeks:
        ends.append(max(weeks) + timedelta(days=6))
    if months:
        last = max(months)
        ends.append(date(last.year + (last.month == 12), last.month % 12 + 1, 1) - timedelta(days=1))
    end = min(ends) if ends else _as_day(attribution.flight_end)
    return start, end


def sports_flight(sports_attribution, delivery=None):
    """(start, end) the sports slides report on: the sports attribution
    export's own data dates, held inside the sports package's booked flight
    when the delivery file carries one. Never the booked flight alone --
    "Aug 29 - Dec 12" on data through Oct 31 described a period the report
    doesn't cover (community college review, 2026-11-23)."""
    ls = delivery.live_sports if live_sports_applies(delivery) else None
    booked = ((_as_day(ls.flight_start), _as_day(ls.flight_end))
              if ls is not None and ls.flight_start and ls.flight_end else (None, None))
    start, end = export_data_period(sports_attribution)
    if not (start and end):
        return booked
    if booked[0] and booked[1]:
        start, end = max(start, booked[0]), min(end, booked[1])
        if start > end:
            return booked
    return start, end


def sports_delivered(sports_attribution, delivery=None):
    """Sports delivered impressions: the delivery file's sports block when
    present (the delivery figure is the headline everywhere else too), else
    the sports attribution export's own."""
    if live_sports_applies(delivery):
        return delivery.live_sports.delivered_impressions
    return sports_attribution.delivered_impressions if sports_attribution is not None else 0


def periods_match(first, second, tolerance_days=SAME_PERIOD_TOLERANCE_DAYS):
    """Whether two (start, end) flights are the same period: both starts and
    both ends within `tolerance_days`. False when any date is missing."""
    (a_start, a_end), (b_start, b_end) = first, second
    if not all((a_start, a_end, b_start, b_end)):
        return False
    return (abs((a_start - b_start).days) <= tolerance_days
            and abs((a_end - b_end).days) <= tolerance_days)


def _share_map(counts):
    total = sum(int(v or 0) for v in (counts or {}).values())
    return {k: int(v or 0) / total for k, v in (counts or {}).items()} if total else {}


def _material(a, b):
    """The existing material-difference rule (_OPT_MATERIAL_RELATIVE_DIFF):
    the larger at least 20% above the smaller. False when either is 0."""
    low, high = sorted((a or 0, b or 0))
    return bool(low) and (high / low - 1) >= _OPT_MATERIAL_RELATIVE_DIFF


def sports_creative_rows(sports_attribution, client_name=None):
    """[{"name", "delivered", "attributed", "rate", "eligible"}] largest first.
    Names follow the report's own creative naming (default_creative_names).
    `eligible` is the existing creative volume floor -- below it a rate is
    shown but never called a difference."""
    rows = sorted(sports_attribution.by_creative or [], key=lambda r: -r.delivered_impressions)
    names = default_creative_names([(r.label, r.delivered_impressions) for r in rows], client_name)
    floor = _OPT_MIN_IMPRESSIONS_FLOOR["creative"]
    out = []
    for r in rows:
        name = names.get(r.label) or r.label
        name = name[4:] if name.lower().startswith("the ") else name
        out.append({"name": name[:1].upper() + name[1:], "delivered": r.delivered_impressions,
                    "attributed": r.attributed_impressions, "rate": r.attributed_rate,
                    "eligible": r.delivered_impressions >= floor})
    return out


def sports_market_split(sports_attribution):
    """{"target": {"market", "delivered", "attributed", "rate"}, "outside":
    {"markets", "delivered", "share"} or None}. The target market is the one
    carrying the most delivery; everything else is out-of-market spill (tiny
    on a local sports buy) and only ever a footnote, never a row."""
    rows = sorted(sports_attribution.by_market or [], key=lambda r: -r.delivered_impressions)
    if not rows:
        return None
    target, rest = rows[0], rows[1:]
    total = sum(r.delivered_impressions for r in rows)
    outside = None
    if rest:
        spill = sum(r.delivered_impressions for r in rest)
        outside = {"markets": len(rest), "delivered": spill,
                   "share": spill / total if total else 0.0}
    return {"target": {"market": target.label, "delivered": target.delivered_impressions,
                       "attributed": target.attributed_impressions,
                       "rate": target.attributed_rate},
            "outside": outside}


def outside_market_note(split):
    """"Outside the target market: 12,427 impressions (2.3%) across 7 other
    markets." -- or None when everything ran in the target market."""
    if not split or not split.get("outside"):
        return None
    o = split["outside"]
    markets = "market" if o["markets"] == 1 else "markets"
    return (f"Outside the target market: {_int(o['delivered'])} impressions "
            f"({_pct(o['share'], 1)}) across {o['markets']} other {markets}.")


def sports_attribution_facts(sports_attribution, delivery=None, label=None, client_name=None,
                             vertical=None):
    """Everything the sports section shows, computed. `sports_attribution`
    should already be `sports_view`'d (no day-of-week)."""
    a = sports_attribution
    start, end = sports_flight(a, delivery)
    pages = [{"page": r["label"], "visitors": r["visitors"]}
             for r in page_rows(a, vertical)[:SPORTS_TOP_PAGES]]
    recency = recency_facts(a)
    referral = referral_facts(a)
    device_shares = _share_map(a.by_device)
    split = sports_market_split(a)
    facts = {
        "label": label or "Live Sports",
        "flight": {"start": start, "end": end, "label": _date_range_label(start, end)},
        "delivered_impressions": sports_delivered(a, delivery),
        "attribution_delivered_impressions": a.delivered_impressions,
        "attributed_impressions": a.attributed_impressions,
        "attributed_rate": a.attributed_rate,
        "unique_visitors": a.attributed_unique_visitors,
        "unique_visitor_rate": a.attributed_unique_visitor_rate,
        "top_pages": pages,
        "weekly": weekly_trend_facts(a) or [],
        "recency": recency,
        "referral": referral,
        "device_shares": device_shares,
        "smartphone_share": device_shares.get("smartphone"),
        "creatives": sports_creative_rows(a, client_name),
        "market_split": split,
        "outside_market_note": outside_market_note(split),
    }
    # Conversions and sales only when either is above zero (a $0 or a 0 is a
    # confident claim of nothing, not a finding).
    if (a.attributed_conversions or 0) > 0 or (a.sales_amount or 0) > 0:
        facts["conversions"] = a.attributed_conversions or 0
        facts["sales_amount"] = a.sales_amount or 0
    return facts


def campaign_summary_facts(standard, sports, delivery=None, sports_label=None):
    """The executive summary's side-by-side table, when both attribution
    files are present: one column per campaign and a combined column ONLY for
    additive figures. Unique visitors and their rate are never combined --
    the same pixel, overlapping people (SPORTS_OVERLAP_FOOTNOTE).

    Delivered impressions come from the delivery file when it has them (the
    combined value is then exactly `combined_headline_impressions`); the
    combined attributed rate is sum attributed / sum delivered, each
    campaign's delivered being its own export's rate denominator."""
    std_delivered = delivery.delivered_impressions if delivery is not None and \
        delivery.delivered_impressions else standard.delivered_impressions
    sp_delivered = sports_delivered(sports, delivery)
    attr_denominator = (standard.delivered_impressions or 0) + (sports.delivered_impressions or 0)
    attributed = (standard.attributed_impressions or 0) + (sports.attributed_impressions or 0)
    rows = [
        {"metric": "Delivered impressions", "standard": std_delivered, "sports": sp_delivered,
         "combined": std_delivered + sp_delivered, "kind": "count"},
        {"metric": "Attributed impressions", "standard": standard.attributed_impressions,
         "sports": sports.attributed_impressions, "combined": attributed, "kind": "count"},
        {"metric": "Attributed rate", "standard": standard.attributed_rate,
         "sports": sports.attributed_rate,
         "combined": attributed / attr_denominator if attr_denominator else None, "kind": "rate"},
        {"metric": "Unique website visitors", "standard": standard.attributed_unique_visitors,
         "sports": sports.attributed_unique_visitors, "combined": None, "kind": "count"},
        {"metric": "Unique visitor rate", "standard": standard.attributed_unique_visitor_rate,
         "sports": sports.attributed_unique_visitor_rate, "combined": None, "kind": "rate"},
    ]
    conv = (standard.attributed_conversions or 0, sports.attributed_conversions or 0)
    if any(conv):
        rows.append({"metric": "Attributed conversions", "standard": conv[0], "sports": conv[1],
                     "combined": sum(conv), "kind": "count"})
    return {"standard_label": STANDARD_CAMPAIGN_LABEL, "sports_label": sports_label or "Live Sports",
            "rows": rows, "footnote": SPORTS_OVERLAP_FOOTNOTE}


def _top_page_shares(attribution):
    rows = page_rows(attribution)[:_COMPARISON_TOP_PAGES]
    total = sum(r["visitors"] for r in page_rows(attribution))
    return {r["label"]: r["visitors"] / total for r in rows} if total else {}


def _top_zip_set(attribution):
    rows, _dropped = top_zip_rows(attribution, limit=_COMPARISON_TOP_ZIPS)
    return [r["zip"] for r in rows]


def campaign_comparison_facts(standard, sports, delivery=None, sports_label=None):
    """How the two campaigns work together, computed -- and the slide's
    sentences, written here from those facts.

    Same period (periods_match): whole-flight figures on both sides, unique
    visitor rates compared. Different periods: still whole-flight attributed
    rates (a response rate holds up across periods), each campaign's own
    dates stated, and NO unique-visitor-rate comparison. Nothing is ever
    trimmed. A difference is called only past the existing material rule
    (20% relative) with both sides over the existing volume floors;
    otherwise the measure reads as similar. Differences are strengths of
    one campaign, never a ranking of the two."""
    sports_label = sports_label or "Live Sports"
    std_label = STANDARD_CAMPAIGN_LABEL
    std_period = report_period(standard, delivery)
    sp_period = sports_flight(sports, delivery)
    same = periods_match(std_period, sp_period)
    floor = _OPT_MIN_IMPRESSIONS_FLOOR["market"]
    volume_ok = (standard.delivered_impressions >= floor and sports.delivered_impressions >= floor)

    measures, strengths = [], {"standard": [], "sports": []}

    def compare(key, label, std_value, sp_value, fmt, strength_text, reliable=True):
        called = volume_ok and reliable and _material(std_value, sp_value)
        leader = None
        if called:
            leader = "standard" if (std_value or 0) > (sp_value or 0) else "sports"
            strengths[leader].append(strength_text.format(
                lead=fmt(std_value if leader == "standard" else sp_value),
                other=fmt(sp_value if leader == "standard" else std_value)))
        measures.append({"key": key, "label": label, "standard": std_value, "sports": sp_value,
                         "standard_display": fmt(std_value) if std_value is not None else "—",
                         "sports_display": fmt(sp_value) if sp_value is not None else "—",
                         "difference": called, "leader": leader})

    rate = lambda v: _pct(v, 2)
    share = lambda v: _pct(v, 0)
    if same:
        # Same data dates (community college review, 2026-11-23): unique
        # visitors and their rate sit beside the attributed rate, and the
        # attributed rate alone is never "more response per impression" --
        # it counts every exposure behind a visit, so a campaign showing the
        # same households more often earns a higher one.
        measures.append({"key": "unique_visitors", "label": "Unique website visitors",
                         "standard": standard.attributed_unique_visitors,
                         "sports": sports.attributed_unique_visitors,
                         "standard_display": _int(standard.attributed_unique_visitors),
                         "sports_display": _int(sports.attributed_unique_visitors),
                         "difference": False, "leader": None, "display_only": True})
        compare("unique_visitor_rate", "Unique visitor rate",
                standard.attributed_unique_visitor_rate, sports.attributed_unique_visitor_rate,
                lambda v: _pct(v, 2),
                "More unique visitors per impression: a {lead} unique visitor rate, against {other}.")
    uv = next((m for m in measures if m["key"] == "unique_visitor_rate"), None)
    exposures = bool(uv and uv["difference"]) and (
        (standard.attributed_rate or 0) > (sports.attributed_rate or 0)) != (uv["leader"] == "standard")
    compare("attributed_rate", "Attributed rate", standard.attributed_rate, sports.attributed_rate,
            rate, ("A higher attributed rate ({lead} vs. {other}), reflecting more ad exposures "
                   "behind each visit." if exposures else
                   "A higher attributed rate: {lead}, against {other}."))
    std_dev, sp_dev = _share_map(standard.by_device), _share_map(sports.by_device)
    if std_dev and sp_dev:
        compare("smartphone_share", "Visits from smartphones", std_dev.get("smartphone", 0.0),
                sp_dev.get("smartphone", 0.0), share,
                "More visits from smartphones: {lead}, against {other}.")
    std_rec, sp_rec = recency_facts(standard), recency_facts(sports)
    if std_rec and sp_rec:
        compare("recency_0_3", "Visits within 0–3 days", std_rec["share_within_0_3_days"],
                sp_rec["share_within_0_3_days"], share,
                "Quicker response: {lead} of visits within 0–3 days of an ad, against {other}.",
                reliable=std_rec["reliable"] and sp_rec["reliable"])
    std_ref, sp_ref = referral_facts(standard), referral_facts(sports)
    referral = None
    if std_ref and sp_ref:
        top = lambda f: max(f["sources"], key=lambda s: s["visitors"])
        referral = {"standard": {"source": top(std_ref)["source"], "share": top(std_ref)["share"]},
                    "sports": {"source": top(sp_ref)["source"], "share": top(sp_ref)["share"]}}
        compare("direct_share", "Visits arriving direct", std_ref["direct_share"],
                sp_ref["direct_share"], share,
                "More visitors arriving directly: {lead}, against {other}.",
                reliable=std_ref["reliable"] and sp_ref["reliable"])

    # Pages that over-index: a page in both campaigns' top 10 whose share of
    # that campaign's page visits is materially higher than in the other.
    std_pages, sp_pages = _top_page_shares(standard), _top_page_shares(sports)
    over_index = {"standard": [], "sports": []}
    for page in std_pages.keys() & sp_pages.keys():
        if page == "Homepage" or not _material(std_pages[page], sp_pages[page]):
            continue
        side = "standard" if std_pages[page] > sp_pages[page] else "sports"
        over_index[side].append({"page": page, "standard_share": std_pages[page],
                                 "sports_share": sp_pages[page]})
    for side in over_index:
        over_index[side].sort(key=lambda p: -max(p["standard_share"], p["sports_share"]))
        over_index[side] = over_index[side][:2]
        for p in over_index[side]:
            strengths[side].append(
                f"A larger share of visits to {p['page']}: "
                f"{_pct(p[side + '_share'], 1)} of page visits, against "
                f"{_pct(p['sports_share' if side == 'standard' else 'standard_share'], 1)}.")

    std_zips, sp_zips = _top_zip_set(standard), _top_zip_set(sports)
    zips = None
    if std_zips and sp_zips:
        shared = [z for z in std_zips if z in sp_zips]
        zips = {"shared": shared, "standard_only": [z for z in std_zips if z not in sp_zips],
                "sports_only": [z for z in sp_zips if z not in std_zips]}

    if same:
        period_note = f"Both campaigns measured over the same period: {_date_range_label(*std_period)}."
    else:
        period_note = (f"Different periods: {std_label} {_date_range_label(*std_period)}; "
                       f"{sports_label} {_date_range_label(*sp_period)}. Whole-flight attributed "
                       f"rates are compared; unique visitor rates aren't, since they fall as a "
                       f"flight gets longer.")

    lines = []
    for side, label in (("standard", std_label), ("sports", sports_label)):
        for text in strengths[side]:
            lines.append({"campaign": label, "text": text})
    similar = [m["label"].lower() for m in measures if not m["difference"]
               and not m.get("display_only")
               and m["standard"] is not None and m["sports"] is not None]
    if similar:
        lines.append({"campaign": None, "text": "Similar on " + _join_words(similar) + "."})
    if zips:
        n = len(zips["shared"])
        text = (f"{n} of each campaign's top {_COMPARISON_TOP_ZIPS} ZIP codes "
                f"{'is' if n == 1 else 'are'} shared" if n else "None of the top ZIP codes are shared")
        uniq = []
        if zips["standard_only"]:
            uniq.append(f"{std_label} adds {len(zips['standard_only'])} of its own")
        if zips["sports_only"]:
            uniq.append(f"{sports_label} adds {len(zips['sports_only'])}")
        lines.append({"campaign": None, "text": text + ("; " + " and ".join(uniq) if uniq else "")
                      + ", so together they reach more of the market than either alone."})
    return {
        "standard_label": std_label, "sports_label": sports_label,
        "same_period": same,
        "standard_period": {"start": std_period[0], "end": std_period[1],
                            "label": _date_range_label(*std_period)},
        "sports_period": {"start": sp_period[0], "end": sp_period[1],
                          "label": _date_range_label(*sp_period)},
        "period_note": period_note,
        "measures": measures,
        "referral": referral,
        "pages_over_index": over_index,
        "zips": zips,
        "strengths": strengths,
        "lines": lines,
    }


def _join_words(items):
    items = list(items)
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


# Live Sports attribution -- the slides (template v0_17) -----------------------

_DEVICE_NAMES = {"smartphone": "Smartphone", "phablet": "Smartphone", "desktop": "Desktop",
                 "tablet": "Tablet"}


def sports_core_delivery(delivery):
    """For a sports-only report: the delivery file as the report's main
    campaign should see it -- the sports package's own flight, delivered
    impressions and VCR, and no OTT figures or sports sub-block. None when
    there's no sports block (the report then runs on the attribution
    export's own figures, as a report with no delivery file does)."""
    if not live_sports_applies(delivery):
        return None
    from attribution_import import DeliveryExport
    ls = delivery.live_sports
    flights = []
    if ls.flight_start and ls.flight_end:
        flights = [{"start": ls.flight_start, "end": ls.flight_end,
                    "impressions": ls.delivered_impressions, "uniques": 0,
                    "booked": ls.flight_goal, "frequency": None}]
    return DeliveryExport(source_name=delivery.source_name,
                          delivered_impressions=ls.delivered_impressions, vcr=ls.vcr,
                          flights=flights, live_sports=None)


def _fill_paragraphs(slide, shape_name, token, lines):
    """One paragraph per line in the box whose first paragraph carries
    `token`, each a copy of that paragraph so its formatting is kept."""
    shape = _shape(slide, shape_name)
    tf = shape.text_frame
    first = tf.paragraphs[0]
    template_p = copy.deepcopy(first._p)
    _fill_tokens(slide, {token: lines[0] if lines else ""})
    anchor = first._p
    for line in lines[1:]:
        clone = copy.deepcopy(template_p)
        anchor.addnext(clone)
        anchor = clone
        assembly._replace_tokens_in_text_frame(tf, {token: line})
    return shape


def _market_display(label):
    """"WASHINGTON, DC (HAGRSTWN)" -> "Washington, DC" -- the same rule as
    every other market label (`_dma_display_name`); the sports slides once
    had their own and kept "(Hagrstwn)" (NWFCU, 2026-11)."""
    return _dma_display_name(label)


def sports_attribution_narrative(facts, live_sports=None):
    """The Simple slide's panel, written from facts only."""
    label = facts["label"]
    lines = [f"{label} drove {_int(facts['unique_visitors'])} unique website visitors "
             f"({_pct(facts['unique_visitor_rate'])} of the impressions measured) and "
             f"{_int(facts['attributed_impressions'])} attributed impressions, a "
             f"{_pct(facts['attributed_rate'])} attributed rate."]
    beyond_home = [p for p in facts["top_pages"] if p["page"] != "Homepage"]
    if beyond_home:
        lines.append(f"Beyond the homepage, {beyond_home[0]['page']} drew the most visitors "
                     f"({_int(beyond_home[0]['visitors'])}).")
    games = live_sports.games() if live_sports is not None else []
    if games:
        top = games[0]
        lines.append(f"The most-watched game, {top.event} ({top.day.strftime('%b')} "
                     f"{top.day.day}), carried {_int(top.delivered_impressions)} impressions.")
    return " ".join(lines)


def _sports_table(slide, table_name, token, rows, fields):
    """_fill_named_table, then every value cell in the data rows given the
    first cell's text size. A value written into an empty template cell
    carries no size of its own; the shrink-to-fit pass sizes it when it
    runs, and when it doesn't (a table with nothing below it) the value
    would render at the 18pt default beside 10pt labels."""
    warnings = _fill_named_table(slide, table_name, token, rows, fields)
    table = _shape(slide, table_name).table
    for row in list(table.rows)[1:]:
        first = row.cells[0].text_frame.paragraphs[0].runs
        size = first[0].font.size if first else None
        if size is None:
            continue
        for cell in list(row.cells)[1:]:
            for para in cell.text_frame.paragraphs:
                for run in para.runs:
                    if run.font.size is None:
                        run.font.size = size
    return [w for w in warnings if w] if isinstance(warnings, list) else warnings


def _fill_sports_attribution(slide, facts, live_sports=None, narrative_override=None):
    """report:live_sports_attribution -- the Simple sports section."""
    tokens = {
        "SPORTS_LABEL": facts["label"],
        "SPORTS_ATTR_SUBTITLE": (f"{facts['flight']['label']}  ·  website visits attributed to "
                                 f"{facts['label']} ads"),
        "SPORTS_ATTR_IMPRESSIONS": _int(facts["attributed_impressions"]),
        "SPORTS_ATTR_RATE": _pct(facts["attributed_rate"]),
        "SPORTS_VISITORS": _int(facts["unique_visitors"]),
        "SPORTS_VISITOR_RATE": _pct(facts["unique_visitor_rate"]),
        "SPORTS_ATTR_NARRATIVE": narrative_override or sports_attribution_narrative(
            facts, live_sports),
    }
    if "conversions" in facts:
        note = f"Attributed conversions: {_int(facts['conversions'])}"
        if facts.get("sales_amount"):
            note += f"  ·  sales: {_money(facts['sales_amount'])}"
        tokens["SPORTS_CONVERSIONS_NOTE"] = note
    else:
        _delete_named_shapes(slide, "SportsConversionsNote")
    _fill_tokens(slide, tokens)
    rows = [{"page": p["page"], "visitors": _int(p["visitors"])} for p in facts["top_pages"]]
    if not rows:
        _delete_named_shapes(slide, "SportsTopPagesHeader", "SportsTopPagesTable",
                             "SportsPagesFootnote")
        return []
    return _sports_table(slide, "SportsTopPagesTable", "SPORTS_TOP_PAGE_ROWS", rows,
                             ["page", "visitors"])


def _fill_sports_response(slide, facts, sports_attribution):
    """report:live_sports_response -- Extended: weekly trend, recency,
    referral, device. Never day of week (see sports_view)."""
    warnings = []
    bits = []
    recency, referral = facts.get("recency"), facts.get("referral")
    if recency:
        bits.append(f"{_pct(recency['share_within_0_3_days'], 0)} of visits came within 0–3 "
                    f"days of an ad")
    if referral:
        top = max(referral["sources"], key=lambda s: s["visitors"])
        bits.append(f"{top['source']} was the top way visitors arrived "
                    f"({_pct(top['share'], 0)})")
    _fill_tokens(slide, {"SPORTS_LABEL": facts["label"],
                         "SPORTS_RESPONSE_SUBTITLE": "; ".join(bits) + "." if bits else ""})

    region = _shape_or_none(slide, "SportsTrendRegion")
    png = (trend_chart_png(sports_attribution, None, region.width, region.height)
           if region is not None and len(facts.get("weekly") or []) >= 2 else None)
    if png:
        _place_image(slide, region, _shape(slide, "SportsTrendRegionLabel"), png)
    else:
        _delete_named_shapes(slide, "SportsTrendHeader", "SportsTrendRegion",
                             "SportsTrendRegionLabel")

    if recency:
        warnings += _sports_table(
            slide, "SportsRecencyTable", "SPORTS_RECENCY_ROWS",
            [{"label": b["label"], "visitors": _int(b["visitors"]), "share": _pct(b["share"], 0)}
             for b in recency["buckets"]], ["label", "visitors", "share"])
    else:
        _delete_named_shapes(slide, "SportsRecencyHeader", "SportsRecencyTable")
    if referral:
        warnings += _sports_table(
            slide, "SportsReferralTable", "SPORTS_REFERRAL_ROWS",
            [{"source": s["source"], "visitors": _int(s["visitors"]), "share": _pct(s["share"], 0)}
             for s in sorted(referral["sources"], key=lambda s: -s["visitors"])],
            ["source", "visitors", "share"])
    else:
        _delete_named_shapes(slide, "SportsReferralHeader", "SportsReferralTable")
    shares = {}
    for device, share in (facts.get("device_shares") or {}).items():
        name = _DEVICE_NAMES.get(device.lower(), "Other")
        shares[name] = shares.get(name, 0.0) + share
    if shares:
        warnings += _sports_table(
            slide, "SportsDeviceTable", "SPORTS_DEVICE_ROWS",
            [{"device": d, "share": _pct(s, 0)} for d, s in
             sorted(shares.items(), key=lambda kv: -kv[1]) if s >= 0.005],
            ["device", "share"])
    else:
        _delete_named_shapes(slide, "SportsDeviceHeader", "SportsDeviceTable")
    return warnings


def sports_creative_geo_narrative(facts):
    """The Extended creative/geography slide's narrative, from facts only.
    A creative difference is called only when both clear the existing
    creative volume floor and the existing material rule; never a ranking."""
    lines = []
    eligible = [c for c in facts["creatives"] if c["eligible"]]
    if len(eligible) >= 2:
        hi = max(eligible, key=lambda c: c["rate"])
        lo = min(eligible, key=lambda c: c["rate"])
        if _material(hi["rate"], lo["rate"]):
            lines.append(f"{hi['name']} drew a {_pct(hi['rate'])} attributed rate across "
                         f"{_int(hi['delivered'])} impressions; {lo['name']} carried more of the "
                         f"delivery at {_pct(lo['rate'])}." if lo["delivered"] > hi["delivered"]
                         else f"{hi['name']} drew a {_pct(hi['rate'])} attributed rate, against "
                              f"{_pct(lo['rate'])} for {lo['name']}.")
        else:
            lines.append("The creatives drew similar attributed rates.")
    split = facts.get("market_split")
    if split:
        t = split["target"]
        share = t["delivered"] / (t["delivered"] + (split["outside"] or {}).get("delivered", 0))
        lines.append(f"{_pct(share, 0)} of impressions ran in {_market_display(t['market'])}, "
                     f"at a {_pct(t['rate'])} attributed rate.")
    return " ".join(lines)


def _fill_sports_creative_geo(slide, facts):
    """report:live_sports_creative_geo -- Extended: creative comparison and
    the target market; other markets only as a footnote line."""
    warnings = []
    _fill_tokens(slide, {
        "SPORTS_LABEL": facts["label"],
        "SPORTS_CREATIVE_GEO_SUBTITLE": f"{facts['flight']['label']}",
        "SPORTS_CREATIVE_GEO_NARRATIVE": sports_creative_geo_narrative(facts),
    })
    if facts["creatives"]:
        warnings += _sports_table(
            slide, "SportsCreativeTable", "SPORTS_CREATIVE_ROWS",
            [{"name": c["name"], "delivered": _int(c["delivered"]), "rate": _pct(c["rate"])}
             for c in facts["creatives"]], ["name", "delivered", "rate"])
    else:
        _delete_named_shapes(slide, "SportsCreativeHeader", "SportsCreativeTable")
    split = facts.get("market_split")
    if split:
        t = split["target"]
        warnings += _sports_table(
            slide, "SportsGeoTable", "SPORTS_GEO_ROWS",
            [{"market": _market_display(t["market"]), "delivered": _int(t["delivered"]),
              "rate": _pct(t["rate"])}], ["market", "delivered", "rate"])
        if facts.get("outside_market_note"):
            _fill_tokens(slide, {"SPORTS_OUTSIDE_MARKET_NOTE": facts["outside_market_note"]})
        else:
            _delete_named_shapes(slide, "SportsOutsideMarketNote")
    else:
        _delete_named_shapes(slide, "SportsGeoHeader", "SportsGeoTable", "SportsOutsideMarketNote")
    return warnings


def _summary_value(value, kind):
    if value is None:
        return "—"
    return _pct(value) if kind == "rate" else _int(value)


def _fill_highlights_combined(slide, summary, attribution, delivery, highlight_bullets,
                              client_name=None):
    """report:highlights_combined -- the executive summary with both
    campaigns side by side. Combined only for additive rows; unique visitors
    are never summed (SPORTS_OVERLAP_FOOTNOTE)."""
    _fill_tokens(slide, {"SPORTS_LABEL": summary["sports_label"],
                         "CAMPAIGN_SUMMARY_FOOTNOTE": summary["footnote"]})
    rows = [{"metric": r["metric"], "standard": _summary_value(r["standard"], r["kind"]),
             "sports": _summary_value(r["sports"], r["kind"]),
             "combined": _summary_value(r["combined"], r["kind"])} for r in summary["rows"]]
    warnings = _sports_table(slide, "CampaignSummaryTable", "CAMPAIGN_SUMMARY_ROWS", rows,
                                 ["metric", "standard", "sports", "combined"])
    items = highlight_bullets or default_highlight_bullets(attribution, delivery, client_name=client_name)
    _fill_head_detail_bullets(slide, "HIGHLIGHTBullets", items, max_items=4)
    _shrink_bullet_box_to_fit(slide, "HIGHLIGHTBullets")
    return warnings


def _fill_campaign_comparison(slide, comparison):
    """report:campaign_comparison -- "How They Work Together". Every word
    on it is written by campaign_comparison_facts."""
    _fill_tokens(slide, {"SPORTS_LABEL": comparison["sports_label"],
                         "COMPARISON_PERIOD_NOTE": comparison["period_note"]})
    rows = [{"label": m["label"], "standard": m["standard_display"],
             "sports": m["sports_display"]} for m in comparison["measures"]]
    if comparison.get("referral"):
        r = comparison["referral"]
        rows.append({"label": "Top way visitors arrived",
                     "standard": f"{r['standard']['source']} ({_pct(r['standard']['share'], 0)})",
                     "sports": f"{r['sports']['source']} ({_pct(r['sports']['share'], 0)})"})
    warnings = _sports_table(slide, "ComparisonTable", "COMPARISON_ROWS", rows,
                                 ["label", "standard", "sports"])
    lines = comparison["lines"]
    box = _fill_paragraphs(slide, "ComparisonNarrative", "COMPARISON_NARRATIVE",
                           [line["text"] for line in lines])
    from pptx.util import Pt
    for para, line in zip(box.text_frame.paragraphs, lines):
        para.space_after = Pt(9)
        if line["campaign"] and para.runs:
            lead = copy.deepcopy(para.runs[0]._r)
            para.runs[0]._r.addprevious(lead)
            para.runs[0].text = f"{line['campaign']}: "
            para.runs[0].font.bold = True
    return warnings


# ---------------------------------------------------------------------------
# Audiences side by side (multi-audience bank review, 2026-11)
#
# Added automatically when the export carries two or more audiences (or
# RFPIDs). Everything on the slide is computed here; the caveats are fixed:
# when each audience ran its own creative, audience and message can't be
# separated, and page visits are never split by audience.
# ---------------------------------------------------------------------------

AUDIENCE_COMPARISON_MAX = 3
_CREATIVE_ASSIGN_MAX = 16          # creatives searched exhaustively for an exact split
AUDIENCE_PAGES_FOOTNOTE = "Page visits are reported for the whole campaign, not split by audience."
AUDIENCE_CREATIVE_CAVEAT = ("Each audience ran its own creative, so the difference reflects "
                            "audience and message together.")


# Two or more tracked sites (auto group review, 2026-11): the Advertiser tab
# has one row per pixel -- the group's site and the store's own -- each with
# its own unique visitors. A visitor is counted once per site, so the sites'
# visitors sum past the campaign's unique total by the people who visited
# both: the overlap, implied, never a figure the export states.
SITE_COMPARISON_MAX = 4


def _pixel_name(pixel):
    """"TEGNA - WUSA - Northgate Rivertown Ford Pixels" -> "Northgate Rivertown Ford"."""
    parts = [x.strip() for x in str(pixel or "").split(" - ") if x.strip()]
    parts = [x for x in parts if x.upper() not in ("TEGNA", "PREMION") and not _STATION_PREFIX_RE.match(x)]
    name = " - ".join(parts)
    name = re.sub(r"\s*pixels?\s*$", "", name, flags=re.IGNORECASE)
    return clean_client_name(name)


def _domain_of(url):
    return urlparse(str(url or "")).netloc.lower().removeprefix("www.")


def site_facts(attribution, analyst=None, client_name=None):
    """{"sites": [{label, domain, visitors, page_visits, attributed,
    is_group}], "total": {...}, "overlap", "overlap_phrase", "headline",
    "footnote", "narrative", "one_sheet_line", "title"} -- or None unless
    the Advertiser tab lists 2+ pixels with visitors. Each pixel is matched
    to the site domain its name best fits (page visits come from that
    domain's pages); a site that names no vehicle make beside one that does
    is the group site (dealer groups); its label is the domain."""
    pixels = [px for px in getattr(attribution, "by_pixel", None) or [] if px.get("visitors")]
    if len(pixels) < 2:
        return None
    visits_by_domain = {}
    for url, visitors in (attribution.by_url or {}).items():
        dom = _domain_of(url)
        if dom:
            visits_by_domain[dom] = visits_by_domain.get(dom, 0) + int(visitors or 0)
    stores = {}
    if analyst:
        for s in (analyst_import.with_store_names(analyst, client_name).get("sites") or []):
            if s.get("domain"):
                stores[s["domain"].lower().removeprefix("www.")] = s

    def score(px, dom):
        stem = dom.split(".")[0]
        words = [w for w in re.findall(r"[a-z0-9]+", _pixel_name(px["pixel"]).lower())
                 if len(w) >= 3 and w not in _GENERIC_NAME_WORDS]
        return sum(1 for w in words if w in stem)
    pairs = sorted(((score(px, dom), -len(dom), i, dom) for i, px in enumerate(pixels)
                    for dom in visits_by_domain), reverse=True)
    assigned, taken = {}, set()
    for sc, _l, i, dom in pairs:
        if sc and i not in assigned and dom not in taken:
            assigned[i] = dom
            taken.add(dom)
    named = [dom for dom in assigned.values()
             if analyst_import.names_a_make(dom.split(".")[0], run_together=True)]
    sites = []
    for i, px in enumerate(pixels[:SITE_COMPARISON_MAX]):
        dom = assigned.get(i)
        site = stores.get(dom) if dom else None
        is_group = bool(dom) and (analyst_import.is_group_site(site) if site
                                  else bool(named) and dom not in named)
        if is_group:
            label = f"{dom} (group site)"
        else:
            store = (analyst_import.store_label(site) if site else None) or _pixel_name(px["pixel"])
            label = f"{store} site"
        sites.append({"label": label, "domain": dom, "visitors": px["visitors"],
                      "page_visits": visits_by_domain.get(dom) if dom else None,
                      "attributed": px.get("attributed") or 0, "is_group": is_group})
    sites.sort(key=lambda s: -s["visitors"])
    total = {"visitors": int(attribution.attributed_unique_visitors or 0),
             "page_visits": sum(s["page_visits"] or 0 for s in sites) or None,
             "attributed": sum(s["attributed"] for s in sites)}
    overlap = max(0, sum(s["visitors"] for s in sites) - total["visitors"])
    rounded = int(round(overlap, -1 if overlap < 1000 else -2)) if overlap >= 100 else overlap
    share = share_phrase(overlap / total["visitors"]) if total["visitors"] and overlap else None
    names = [s["domain"] if s["is_group"] else f"the {s['label']}" for s in sites]
    both = "both" if len(sites) == 2 else "more than one"
    reached = (f"{_int(sites[0]['visitors'])} visitors reached {names[0]}"
               + "".join(f" and {_int(s['visitors'])} reached {n}" for s, n in zip(sites[1:], names[1:])))
    headline = reached + (f"; about {_int(rounded)} visited {both}." if overlap else ".")
    one_sheet = (f"{_int(sites[0]['visitors'])} visitors reached {names[0]}"
                 + "".join(f" and {_int(s['visitors'])} {n}" for s, n in zip(sites[1:], names[1:]))
                 + (f"; about {_int(rounded)} visited {both}." if overlap else "."))
    footnote = (f"Visitors are counted once per site; {_int(total['visitors'])} unique visitors "
                f"across {both if len(sites) == 2 else 'all'} sites"
                + (f", so about {_int(rounded)} appear on {both} sites." if overlap else "."))
    lead = sites[0]
    narrative = [f"Most attributed visitors browsed {names[0]}"
                 + (", where every store's inventory is listed" if lead["is_group"] else "")
                 + f", and {names[1]} drew {share_phrase(sites[1]['visitors'] / total['visitors'])} "
                   f"of all visitors."]
    if share:
        phrase = share.replace("about ", "")
        narrative.append(f"Roughly {phrase}{' of' if ' in ' not in phrase else ''} visitors looked "
                         f"at {both}.")
    rate = _pct(attribution.attributed_rate)
    lead = re.match(r"\d+", rate).group(0)
    article = "an" if lead.startswith("8") or lead in ("11", "18") else "a"   # "an 8.02%"
    narrative.append(f"Overall, the campaign posted {article} {rate} attributed rate.")
    return {"sites": sites, "total": total, "overlap": overlap, "overlap_rounded": rounded,
            "overlap_phrase": share, "headline": headline, "footnote": footnote,
            "narrative": " ".join(narrative), "one_sheet_line": one_sheet,
            "title": ("Where Visitors Went: Group Site vs. Store Site"
                      if any(s["is_group"] for s in sites) else "Where Visitors Went: Site by Site")}


def _fill_site_comparison(slide, facts):
    """report:site_comparison (template v0_19): visitors, page visits and
    attributed impressions per site, the deduplicated total, the implied
    overlap, and a unique-visitors bar chart -- all computed."""
    _fill_tokens(slide, {"SITE_TITLE": facts["title"], "SITE_HEADLINE": facts["headline"],
                         "SITE_FOOTNOTE": facts["footnote"], "SITE_NARRATIVE": facts["narrative"]})
    rows = [{"site": s["label"], "visitors": _int(s["visitors"]),
             "page_visits": _int(s["page_visits"]) if s["page_visits"] is not None else "--",
             "attributed": _int(s["attributed"])} for s in facts["sites"]]
    t = facts["total"]
    rows.append({"site": "Total (unique)", "visitors": _int(t["visitors"]),
                 "page_visits": _int(t["page_visits"]) if t["page_visits"] else "--",
                 "attributed": _int(t["attributed"])})
    warnings = _fill_named_table(slide, "SiteTable", "SITE_ROWS", rows,
                                 ["site", "visitors", "page_visits", "attributed"])
    table_shape = _shape(slide, "SiteTable")
    for cell in table_shape.table.rows[len(table_shape.table.rows) - 1].cells:
        for para in cell.text_frame.paragraphs:
            for run in para.runs:
                run.font.bold = True
    footnote = _shape_or_none(slide, "SiteFootnote")
    if footnote is not None:
        footnote.top = Emu(int(table_shape.top) + sum(int(r.height) for r in table_shape.table.rows)
                           + int(0.12 * 914400))
    region = _shape_or_none(slide, "SiteChartRegion")
    if region is not None:
        png = report_charts.render_bar_chart(
            [s["label"] for s in facts["sites"]], [s["visitors"] for s in facts["sites"]],
            region.width, region.height, value_labels=[_int(s["visitors"]) for s in facts["sites"]])
        if png:
            _place_image(slide, region, _shape(slide, "SiteChartRegionLabel"), png)
    _fit_wrapped(_shape_or_none(slide, "SiteNarrative"), slide)
    return warnings


def audience_sequence(attribution, delivery):
    """The audiences oldest first, [{"label", "raw", "start", "end",
    "delivered", "attributed", "rate"}], when one ended as the next began:
    every audience has its own dates on the delivery file's lines and none
    of them overlap. None otherwise. Audiences that never ran at the same
    time are different periods, not a comparison (bank wrap-up review,
    2026-12-17): no side-by-side slide, no top audience; the by-flight table
    carries the change."""
    rows = list(getattr(attribution, "by_audience", None) or [])
    if len(rows) < 2 or delivery is None or getattr(attribution, "merged_audiences", None):
        return None
    out = []
    for r in rows:
        start, end = audience_line_dates(delivery, r.label)
        if not start or not end:
            return None
        out.append({"label": audience_name(attribution, r.label), "raw": r.label,
                    "start": start, "end": end, "delivered": r.delivered_impressions,
                    "attributed": r.attributed_impressions, "rate": r.attributed_rate})
    out.sort(key=lambda u: u["start"])
    if any(b["start"] <= a["end"] for a, b in zip(out, out[1:])):
        return None
    return out


def audiences_sequential(attribution, delivery=None):
    """True when the audiences ran one after another (audience_sequence):
    read off the stamp with_targeting leaves, or worked out from `delivery`."""
    stamp = getattr(attribution, "audience_sequence", None)
    if stamp is None and delivery is not None:
        stamp = audience_sequence(attribution, delivery)
    return bool(stamp)


def audience_comparison_applies(attribution, delivery=None):
    # A merged Spanish-language buy is one audience whatever its RFPIDs.
    if getattr(attribution, "merged_audiences", None):
        return False
    # Audiences that ran one after another are not compared side by side.
    if audiences_sequential(attribution, delivery):
        return False
    return len(_comparison_units(attribution)) >= 2


def _comparison_units(attribution):
    """[{"label", "raw", "delivered", "attributed", "rate", "rfpid"}] -- the
    audiences when there are 2+ (each matched to its RFPID by delivered
    impressions), else the RFPIDs themselves."""
    rfpids = {int(r.get("delivered_impressions") or 0): r.get("rfpid")
              for r in (attribution.rfpid_breakdown or []) if r.get("rfpid")}
    audiences = list(attribution.by_audience or [])
    if len(audiences) >= 2:
        units = [{"label": audience_name(attribution, r.label), "raw": r.label,
                  "delivered": r.delivered_impressions, "attributed": r.attributed_impressions,
                  "rate": r.attributed_rate, "rfpid": rfpids.get(r.delivered_impressions)}
                 for r in audiences]
    else:
        units = [{"label": r["rfpid"], "raw": None,
                  "delivered": int(r.get("delivered_impressions") or 0),
                  "attributed": int(r.get("attributed_impressions") or 0),
                  "rate": r.get("attributed_rate") or 0.0, "rfpid": r["rfpid"]}
                 for r in (attribution.rfpid_breakdown or []) if r.get("rfpid")]
    units.sort(key=lambda u: -u["delivered"])
    return units[:AUDIENCE_COMPARISON_MAX]


def assign_creatives_to_units(creatives, units):
    """{unit index: [creative rows]} when the creatives split EXACTLY into
    the units' delivered impressions (the same campaign rows summed two ways,
    so an exact split is evidence, not a guess), else None. Searched
    exhaustively up to _CREATIVE_ASSIGN_MAX creatives."""
    creatives = list(creatives or [])
    if not creatives or len(units) < 2 or len(creatives) > _CREATIVE_ASSIGN_MAX:
        return None
    if sum(c.delivered_impressions for c in creatives) != sum(u["delivered"] for u in units):
        return None
    targets = [u["delivered"] for u in units]

    def search(i, remaining, chosen):
        if i == len(creatives):
            return chosen if all(r == 0 for r in remaining) else None
        for k in range(len(units)):
            if remaining[k] >= creatives[i].delivered_impressions:
                remaining[k] -= creatives[i].delivered_impressions
                found = search(i + 1, remaining, chosen + [k])
                remaining[k] += creatives[i].delivered_impressions
                if found is not None:
                    return found
        return None

    order = sorted(range(len(creatives)), key=lambda i: -creatives[i].delivered_impressions)
    sorted_creatives = [creatives[i] for i in order]
    creatives = sorted_creatives
    found = search(0, list(targets), [])
    if found is None:
        return None
    out = {k: [] for k in range(len(units))}
    for creative, k in zip(creatives, found):
        out[k].append(creative)
    return out


# Frequency this far apart (2x or more) moves per-impression rates: the
# higher-frequency line counts more impressions per household that visits,
# so its attributed rate runs higher for that reason alone (auto group review, 2026-11).
FREQUENCY_GAP_MULTIPLE = 2.0


def frequency_gap(units):
    """(high-frequency unit, low-frequency unit, multiple) when two units'
    frequencies differ by FREQUENCY_GAP_MULTIPLE or more, else None."""
    known = [u for u in units if u.get("frequency")]
    if len(known) < 2:
        return None
    hi = max(known, key=lambda u: u["frequency"])
    lo = min(known, key=lambda u: u["frequency"])
    multiple = hi["frequency"] / lo["frequency"]
    return (hi, lo, multiple) if multiple >= FREQUENCY_GAP_MULTIPLE else None


def _the(label, start=False):
    """"the Spanish Speakers audience" -- a label ending in "audience" takes
    the article; a name ("All Spanish-language viewers") doesn't."""
    text = f"the {label}" if str(label).lower().endswith("audience") else str(label)
    return text[:1].upper() + text[1:] if start else text


def frequency_gap_sentence(gap):
    """The comparison's frequency caveat, one sentence (the narrative's
    second; follow-ups 2026-12-01 capped that box at two)."""
    hi, lo, _m = gap
    return (f"Frequency ran {hi['frequency']:.1f} impressions per household for {_the(hi['label'])} "
            f"vs. {lo['frequency']:.1f} for {_the(lo['label'])}, which affects per-impression "
            f"rates.")


def reach_credit_sentence(gap):
    """The lower-frequency audience's reach, credited -- a footnote line."""
    hi, lo, _m = gap
    reach = (f": {_int(lo['households'])} households vs. {_int(hi['households'])}"
             if lo.get("households") and hi.get("households") else "")
    return f"{_the(lo['label'], True)} delivered the broader reach{reach}."


AUDIENCE_NARRATIVE_MAX_SENTENCES = 2
AUDIENCE_NARRATIVE_MAX_WORDS = 45


def cap_narrative(sentences, max_sentences=AUDIENCE_NARRATIVE_MAX_SENTENCES,
                  max_words=AUDIENCE_NARRATIVE_MAX_WORDS):
    """(kept text, sentences left over): whole sentences in order, at most
    `max_sentences` and `max_words` in all. The first sentence always
    stays; a later one that would pass the word cap is left over (the
    caller footnotes it) rather than cut mid-thought."""
    kept, left, words = [], [], 0
    for sentence in [x.strip() for x in sentences if x and x.strip()]:
        n = len(sentence.split())
        if not kept or (len(kept) < max_sentences and words + n <= max_words):
            kept.append(sentence)
            words += n
        else:
            left.append(sentence)
    return " ".join(kept), left


def audience_comparison_facts(attribution, ott=None, client_name=None, delivery=None,
                              min_points=None):
    """{"units": [...], "headline", "narrative", "caveats", "footnote",
    "creatives_separate"} -- the audience comparison, computed. Each unit:
    label, delivered, attributed, rate, impression_share, attributed_share,
    creative_range (min, max) or None, creative_names, offer (its landing
    page's group label and page visits) or None, retargeting_ctr or None,
    and households/frequency from the delivery file's campaign line (None
    when the audience isn't exactly one line)."""
    if not audience_comparison_applies(attribution, delivery):
        return None
    units = _comparison_units(attribution)
    lines = audience_delivery_lines(attribution, delivery)
    for u in units:
        line = lines.get(u["raw"]) or {}
        u["households"] = line.get("households")
        u["frequency"] = line.get("frequency")
    total_d = sum(u["delivered"] for u in units)
    total_a = sum(u["attributed"] for u in units)
    assignment = assign_creatives_to_units(attribution.by_creative, units)
    names = default_creative_names(
        [(c.label, c.delivered_impressions) for c in (attribution.by_creative or [])], client_name)
    pages = key_pages_facts(attribution)
    offers = {}
    for row in pages["rows"]:
        if row["key"] == "offer" and row.get("audience"):
            offers.setdefault(row["audience"], row)
    ctr_by_rfpid = {l["rfpid"]: l["ctr"] for l in (getattr(ott, "campaign_lines", None) or [])}
    banner_pages = banner_offer_pages(ott, attribution) if ott is not None else {}
    for i, u in enumerate(units):
        u["impression_share"] = u["delivered"] / total_d if total_d else 0.0
        u["attributed_share"] = u["attributed"] / total_a if total_a else 0.0
        creatives = (assignment or {}).get(i) or []
        rates = [c.attributed_rate for c in creatives]
        u["creative_range"] = (min(rates), max(rates)) if rates else None
        u["creative_names"] = sorted({names.get(c.label, c.label) for c in creatives})
        offer = offers.get(u["raw"])
        u["offer"] = ({"page": offer["group"][len("Offer: "):], "page_visits": offer["page_visits"]}
                      if offer else banner_pages.get(u["rfpid"]))
        u["creative_family"] = creative_family([c.label for c in creatives], client_name)
        u["retargeting_ctr"] = ctr_by_rfpid.get(u["rfpid"])
    separate = bool(assignment) and all(
        not (set(units[i]["creative_names"]) & set(units[j]["creative_names"]))
        for i in range(len(units)) for j in range(i + 1, len(units)))
    hi = max(units, key=lambda u: u["rate"])
    lo = min(units, key=lambda u: u["rate"])
    gap = frequency_gap(units)
    if gap and gap[0] is hi and gap[1] is lo and gap[1].get("households") and gap[0].get("households"):
        # The rate gap rides on frequency: say both, and credit reach.
        headline = (f"{_the(hi['label'], True)} posted {hi['rate'] / lo['rate']:.1f}x the attributed "
                    f"rate at {gap[2]:.1f}x the frequency; {_the(lo['label'])} reached "
                    f"{lo['households'] / hi['households']:.1f}x the households.")
    elif _material(hi["rate"], lo["rate"]):
        headline = (f"{_the(hi['label'], True)} responded at {hi['rate'] / lo['rate']:.1f}x the rate "
                    f"of {_the(lo['label'])}, and each played a different role.")
    else:
        headline = (f"{_join_words([_the(u['label']) for u in units])} responded at similar "
                    f"rates.")
        headline = headline[:1].upper() + headline[1:]
    lead = max(units, key=lambda u: u["attributed_share"] - u["impression_share"])
    narrative = [f"{_the(lead['label'], True)} drove {_pct(lead['attributed_share'], 0)} of the "
                 f"response on {_pct(lead['impression_share'], 0)} of the impressions."]
    top_offer = max((u for u in units if u["offer"]), key=lambda u: u["offer"]["page_visits"],
                    default=None)
    if top_offer and top_offer is not lead:
        narrative.append(f"{top_offer['label']}'s offer, {top_offer['offer']['page']}, drew "
                         f"{_int(top_offer['offer']['page_visits'])} page visits.")
    # The frequency caveat first: it changes how the rates read.
    caveats = ([frequency_gap_sentence(gap)] if gap else []) + (
        [AUDIENCE_CREATIVE_CAVEAT] if separate else [])
    reach_credit = [reach_credit_sentence(gap)] if gap else []
    # Community college review, 2026-11-23: each audience's own run dates
    # (an audience whose lines all ended before the data's last day has
    # ended); audiences within `min_points` of each other "responded at
    # nearly the same rate" -- never a gap worth shifting weight over; and
    # an audience that saw one creative alone can't be split from it.
    last_day = data_end(attribution, delivery)
    for u in units:
        start, end = audience_line_dates(delivery, u["raw"])
        u["ran_from"], u["ran_to"] = start, end
        u["ended"] = bool(end and last_day and end < last_day)
    even = even_audience_pairs(
        units, AUDIENCE_SHIFT_MIN_POINTS if min_points is None else min_points)
    single = single_creative_units(attribution.by_creative, units)
    for i, creative in single.items():
        units[i]["only_creative"] = plain_creative_name(creative.label, client_name)
    if even:
        a, b, _points = even[0]
        if not gap or not (gap[0] is hi and gap[1] is lo):
            headline = f"{_the(a, True)} and {_the(b)} responded at nearly the same rate."
        pair = [u for u in units if u["label"] in (a, b)]
        if len(pair) == 2 and abs(pair[0]["attributed_share"] - pair[1]["attributed_share"]) < 0.05:
            narrative = [f"{_the(a, True)} ({_pct(pair[0]['rate'])}) and {_the(b)} "
                         f"({_pct(pair[1]['rate'])}) each drove about "
                         f"{_pct((pair[0]['attributed_share'] + pair[1]['attributed_share']) / 2, 0)} "
                         f"of the response on "
                         f"{_pct((pair[0]['impression_share'] + pair[1]['impression_share']) / 2, 0)} "
                         f"of the impressions."]
    for i, u in enumerate(units):
        if not u["ended"] or not u["ran_from"]:
            continue
        spot = f" with the {u['only_creative']} spot" if u.get("only_creative") else ""
        narrative.append(f"{_the(u['label'], True)} ran {_day_span_label(u['ran_from'], u['ran_to'])}"
                         f"{spot} and reached {_pct(u['rate'])}.")
    single_caveats = [f"{_the(u['label'], True)} saw only the {u['only_creative']} spot, so its "
                      f"rate reflects audience and creative together."
                      for u in units if u.get("only_creative") and not separate]
    # Two sentences, about 45 words (follow-ups, 2026-12-01): the lead, then
    # the caveat that changes how the rates read. Whatever doesn't fit is
    # still on the slide, on the footnote line.
    text, left_over = cap_narrative(narrative[:1] + caveats + narrative[1:] + reach_credit)
    pages_note = [AUDIENCE_PAGES_FOOTNOTE] if any(u["offer"] for u in units) else []
    return {"units": units, "headline": headline, "narrative": text,
            "caveats": caveats + reach_credit + single_caveats, "creatives_separate": separate,
            "frequency_gap": bool(gap), "even_pairs": even,
            "pages_footnote": bool(pages_note),
            # A caveat that didn't fit stays on the slide; a left-over figure
            # sentence doesn't need to (the table carries it).
            "footnote": " ".join(pages_note + [x for x in left_over if x in caveats]) or None}

# ---------------------------------------------------------------------------
# Page stages (universal page groups, phase 1 -- 2026-11-24). The stage
# classifier (page_stages.py) gives every page a stage; when a report carries
# them (`with_page_stages`), the key-pages slide, a top-10 pages slide, the
# drafting facts and the one-sheet sidebar all read stage numbers, every one
# counted here from page_rows. The goal path (bars, confirmation rules) is
# untouched; replacing it with stages is phase 2.
# ---------------------------------------------------------------------------
STAGE_FOOTNOTE = ("Page visits add each page's own visitor count, so a visitor who viewed two "
                  "pages counts twice. Pages are grouped by what they're for, from each page's "
                  "address and title.")
DEALER_FOOTNOTE = ("Page types are the Auto-Sales Analyst's own categories. Page visits add each "
                   "page's own visitor count, so a visitor who viewed two pages counts twice. "
                   "Service pages are existing customers, not new interest.")
TOP_PAGES_FOOTNOTE = ("Visitors: each page's own count of unique visitors. Stage: what the page "
                      "is for, as on the previous slide.")
TOP_PAGES_KEY = "report:top_pages"
CAMPAIGN_PAGE_MIN = 10   # visitors, for a campaign page to be named in the narrative
STAGE_SIDEBAR_CAPTION = "Page visits by stage"
# The sidebar's first row: the Evaluate & Act share (the stage labels joined
# run past the row's width and shrink to unreadable).
# Plain words (bank wrap-up review, 2026-12-17; it read "Planning + action
# page visits"), and short enough for the sidebar at its normal size.
STAGE_SIDEBAR_SHARE_LABEL = "Product and contact page views"


def with_page_stages(attribution, stages):
    """A copy of `attribution` carrying its page stages: {"labels": {stage:
    label}, "pages": {page_id: stage}} (`page_stages_payload`), keyed by
    page id so it stores as JSON and a logged report rebuilds with the same
    stages. None clears them."""
    if attribution is None:
        return None
    out = copy.copy(attribution)
    out.page_stages = stages or None
    return out


OFFER_PAGES_LABEL = "Campaign offer pages"
OFFER_SIDEBAR_SHARE_LABEL = "Page visits on offer pages"
OFFER_SIDEBAR_CAPTION = "Where page visits went"


def retargeting_offer_urls(ott):
    """The pages the retargeting banners point to (their Destination URLs,
    query strings dropped), most impressions first: the campaign's own
    landing pages (follow-ups, 2026-12-01)."""
    weight = {}
    for row in getattr(ott, "by_creative", None) or []:
        url = str(getattr(row, "destination_url", None) or "").strip()
        if not url:
            continue
        parts = urlparse(url if "//" in url else f"https://{url}")
        if not parts.netloc or not parts.path.strip("/"):
            continue   # a banner pointing at the homepage names no offer page
        clean = f"{parts.scheme}://{parts.netloc}{parts.path}"
        weight[clean] = weight.get(clean, 0) + int(getattr(row, "impressions", 0) or 0)
    return sorted(weight, key=lambda u: -weight[u])


def with_offer_pages(attribution, ott):
    """A copy of `attribution` whose page stages carry the retargeting
    banners' landing pages ("offer_pages"), so every slide, the facts and a
    logged report's rebuild read the same list. Unchanged without page
    stages or without a retargeting export."""
    stages = getattr(attribution, "page_stages", None)
    urls = retargeting_offer_urls(ott) if ott is not None else []
    if not stages or not urls or stages.get("dealer") or stages.get("offer_pages") == urls:
        return attribution
    return with_page_stages(attribution, {**stages, "offer_pages": urls})


def page_stages_payload(result):
    """What `with_page_stages` and the logged report keep from a
    page_stages.classify_site result."""
    if not result:
        return None
    titles = {pid: e["title"] for pid, e in ((result.get("map") or {}).get("pages") or {}).items()
              if e.get("title")}
    titles.update({pid: t for pid, t in (result.get("fetched") or {}).items() if t})
    return {"labels": dict(result["labels"]),
            "pages": {page_stages.page_id(k): s for k, s in result["stage_of"].items()},
            "vertical": result.get("vertical"),
            **({"titles": titles} if titles else {}),
            # A dealer's site: the slide's groups are the Auto-Sales Analyst's
            # page categories (`dealer_category_rows`).
            **({"dealer": True} if result.get("dealer") else {})}


def page_stages_active(attribution):
    return bool(getattr(attribution, "page_stages", None))


def _label_in_sentence(label):
    """"Tuition & aid" -> "tuition & aid"; "HVAC services" and "FAQs" keep
    their capitals."""
    text = str(label or "")
    if len(text) > 1 and text[1:2].isupper():
        return text
    return text[:1].lower() + text[1:]


def _creative_names_of(attribution):
    return [humanize_creative_name(c.label) or c.label
            for c in (getattr(attribution, "by_creative", None) or [])]


def stage_facts(attribution, creative_names=None):
    """The stage numbers every slide and the narrative read, counted from
    page_rows: page_stages.stage_rollup plus "campaign_pages" (the
    campaign's landing pages, then pages a creative points to, each with its
    own visitors and stage). A page the stored map doesn't name is Other, so
    the totals always reconcile."""
    stored = getattr(attribution, "page_stages", None) or {}
    labels = {**page_stages.DEFAULT_LABELS, **(stored.get("labels") or {})}
    by_page = stored.get("pages") or {}
    rows = page_rows(attribution)
    stage_of = {}
    for r in rows:
        stage = by_page.get(page_stages.page_id(r["key"]))
        stage_of[r["key"]] = stage if stage in page_stages.STAGES else "other"
    rollup = page_stages.stage_rollup(rows, stage_of, labels, top_n=3, top_pages=10)
    label_of = {s["stage"]: s["label"] for s in rollup["stages"]}
    _split_offer_pages(rollup, rows, stage_of, stored.get("offer_pages") or [])
    campaign, seen = [], set()
    for lp in landing_pages_for(attribution):
        for r in rows:
            if r["key"] not in seen and landing_page_matches(r["url"], lp["pattern"]):
                seen.add(r["key"])
                campaign.append({"label": r["label"], "visitors": r["visitors"],
                                 "stage": label_of[stage_of[r["key"]]], "why": "landing page"})
    by_url = {r["url"]: r for r in rows}
    tied = campaign_pages({"rows": [{"key": "all", "pages": [
        {"label": r["label"], "visitors": r["visitors"], "url": r["url"]}
        for r in rows if r["key"] not in seen]}]}, creative_names or [])
    for p in tied:
        r = next((r for r in by_url.values()
                  if r["label"] == p["label"] and r["visitors"] == p["visitors"]), None)
        if r is not None:
            campaign.append({"label": r["label"], "visitors": r["visitors"],
                             "stage": label_of[stage_of[r["key"]]], "creative": p["creative"],
                             "why": "creative"})
    rollup["campaign_pages"] = campaign
    rollup["labels"] = label_of
    rollup["stage_of"] = stage_of
    if stored.get("dealer"):
        rollup["categories"] = dealer_category_rows(rows, stage_of, label_of)
        group_of = {key: c["group"] for c in rollup["categories"] for key in c["keys"]}
        for p in rollup["top_pages"]:
            p["stage_label"] = group_of.get(p["key"], p["stage_label"])
    return rollup


def _split_offer_pages(rollup, rows, stage_of, offer_urls):
    """Takes the retargeting banners' landing pages out of their stages into
    rollup["offer"] ({"label", "visits", "share", "pages"}); every stage is
    recounted without them, so the rows still add up to the page total."""
    offer = [r for r in rows if any(landing_page_matches(r["url"], u) for u in offer_urls)]
    total = rollup["total"]
    if not offer or not total:
        return
    keys = {r["key"] for r in offer}
    for stage in rollup["stages"]:
        members = sorted((r for r in rows if stage_of[r["key"]] == stage["stage"]
                          and r["key"] not in keys), key=lambda r: -r["visitors"])
        stage["visits"] = sum(r["visitors"] for r in members)
        stage["share"] = stage["visits"] / total
        stage["page_count"] = len(members)
        stage["pages"] = [{"label": r["label"], "visits": r["visitors"], "key": r["key"]}
                          for r in members[:3]]
    visits = sum(r["visitors"] for r in offer)
    if visits + sum(st["visits"] for st in rollup["stages"]) != total:
        raise ValueError("stage totals don't add up to the page total")
    share = {st["stage"]: st["share"] for st in rollup["stages"]}
    rollup["evaluate_act_visits"] = sum(st["visits"] for st in rollup["stages"]
                                        if st["stage"] in ("evaluate", "act"))
    rollup["evaluate_act_share"] = share["evaluate"] + share["act"]
    rollup["other_share"] = share["other"]
    for p in rollup["top_pages"]:
        if p["key"] in keys:
            p["stage_label"] = OFFER_PAGES_LABEL
    rollup["offer"] = {"label": OFFER_PAGES_LABEL, "visits": visits, "share": visits / total,
                       "page_count": len(offer),
                       "pages": [{"label": r["label"], "visits": r["visitors"], "key": r["key"]}
                                 for r in sorted(offer, key=lambda r: -r["visitors"])]}


def dealer_group(row, stage, act_label):
    """A dealer page's group on the slide: its Auto-Sales Analyst category
    ("New VDP", "Used Car Search", ...), except that a page the Analyst files
    under "Other" which is Act (a store page, contact, directions) is shown
    under the Act label ("Store locations & contact")."""
    if not row["key"][1]:
        return "Homepage"
    category = analyst_categories.categorize(row["url"])
    if category == "Other" and stage == "act":
        return act_label
    return category


def dealer_category_rows(rows, stage_of, label_of):
    """[{"group", "stage", "visits", "page_count", "pages", "keys"}] in the
    Analyst's order (the Act row after Online Conversions), groups with page
    visits only -- the dealer slide's rows, which add up to the page total."""
    act_label = label_of.get("act") or "Act"
    order = list(analyst_categories.CATEGORIES)
    order.insert(order.index("Online Conversions") + 1, act_label)
    groups = {}
    for r in rows:
        group = dealer_group(r, stage_of[r["key"]], act_label)
        groups.setdefault(group, []).append(r)
    out = []
    for group in sorted(groups, key=lambda g: order.index(g) if g in order else len(order)):
        members = sorted(groups[group], key=lambda r: -r["visitors"])
        out.append({"group": group, "stage": stage_of[members[0]["key"]],
                    "visits": sum(r["visitors"] for r in members), "page_count": len(members),
                    "pages": [{"label": r["label"], "visits": r["visitors"]} for r in members[:3]],
                    "keys": [r["key"] for r in members]})
    return [c for c in out if c["visits"]]


def stage_rows_shown(facts):
    """The stages with any page visits, in path order."""
    return [s for s in facts["stages"] if s["visits"]]


def stage_headline(facts):
    """The key-pages slide's subtitle -- the headline metric: the share of
    page visits on Evaluate and Act pages, named in the client's words."""
    shown = {s["stage"]: s for s in stage_rows_shown(facts)}
    named = [_label_in_sentence(shown[s]["label"]) for s in ("evaluate", "act") if s in shown]
    offer = facts.get("offer")
    if offer:
        # The campaign's own landing pages lead (the retargeting banners'
        # destinations; follow-ups, 2026-12-01).
        count = offer["page_count"]
        pages = ("the campaign's offer page" if count == 1 else
                 f"the campaign's {_number_word(count)} offer pages")
        tail = (f", and {_pct(facts['evaluate_act_share'], 0)} went to {_join_words(named)} pages"
                if named else "")
        return f"{_pct(offer['share'], 0)} of page visits went to {pages}{tail}."
    if named:
        return (f"{_pct(facts['evaluate_act_share'], 0)} of page visits went to "
                f"{_join_words(named)} pages.")
    if "explore" in shown:
        return (f"Visitors moved beyond the homepage to "
                f"{_label_in_sentence(shown['explore']['label'])} pages.")
    return ""


def stage_narrative(facts):
    """The panel under the stage table: the specific pages, led by the
    campaign's own (landing pages, then pages a spot points to), then the
    busiest pages where visitors weighed up or acted. Existing-customer
    pages are described as existing customers."""
    bits = []
    # A campaign page with almost no visits says nothing worth a line.
    campaign = [p for p in facts.get("campaign_pages") or [] if p["visitors"] >= CAMPAIGN_PAGE_MIN]
    if campaign:
        named = [f"{_page_leaf(p['label'])} ({_int(p['visitors'])} "
                 f"{'visitor' if p['visitors'] == 1 else 'visitors'})" for p in campaign[:2]]
        noun = "The campaign's own pages" if len(named) > 1 else "The campaign's own page"
        bits.append(f"{noun}: {_join_words(named)}.")
    shown_labels = {p["label"] for p in campaign[:2]}
    acting = sorted((p for s in facts["stages"] if s["stage"] in ("evaluate", "act")
                     for p in s["pages"] if p["label"] not in shown_labels),
                    key=lambda p: -p["visits"])[:3]
    if acting:
        bits.append("The busiest pages for weighing up and acting were " + _join_words(
            [f"{_page_leaf(p['label'])} ({_int(p['visits'])})" for p in acting]) + ".")
    existing = next((s for s in facts["stages"] if s["stage"] == "existing" and s["visits"]), None)
    if existing:
        bits.append(f"{existing['label']} ({_int(existing['visits'])} page visits) are existing "
                    f"customers, not new interest.")
    return " ".join(bits)


def prior_page_visitors(series_period_facts):
    """({page label: visitors}, "October") from the latest earlier report in
    the series that stored its pages, or ({}, None)."""
    for period in reversed(list(series_period_facts or [])):
        pages = (period or {}).get("pages")
        end = _as_day(_parse_iso((period or {}).get("period_end")))
        if pages and end:
            return ({p["label"]: int(p.get("visitors") or 0) for p in pages},
                    calendar.month_name[end.month])
    return {}, None


def _parse_iso(text):
    try:
        return date.fromisoformat(str(text)[:10]) if text else None
    except ValueError:
        return None


def _page_with_prior(label, visits, prior):
    """"High Interest Business Accounts (3,110, up from 2,670 through
    October)" when an earlier report counted the page lower; else the plain
    "(3,110)"."""
    counts, through = prior or ({}, None)
    before = counts.get(label)
    if through and before and visits > before:
        return f"{_page_leaf(label)} ({_int(visits)}, up from {_int(before)} through {through})"
    return f"{_page_leaf(label)} ({_int(visits)})"


def stage_table_rows(facts, prior=None):
    """The stage table: one row per stage with page visits and its top 2-3
    pages (each with its own visitor count), then the total. `prior`
    (`prior_page_visitors`) adds "up from N through <month>" to a row's
    lead page when the series' last report counted it lower (D4)."""
    rows = []
    groups = facts.get("categories") or [{**s, "group": s["label"]} for s in stage_rows_shown(facts)]
    offer = facts.get("offer")
    if offer and not facts.get("categories"):
        # Every offer page named, each with its own count.
        rows.append({"group": offer["label"], "visits": _int(offer["visits"]),
                     "why": ", ".join(_page_with_prior(p["label"], p["visits"], prior)
                                      for p in offer["pages"][:4])})
    for s in groups:
        pages = ", ".join(
            _page_with_prior(p["label"], p["visits"], prior) if i == 0 else
            f"{_page_leaf(p['label'])} ({_int(p['visits'])})"
            for i, p in enumerate(s["pages"][:3]))
        if s["stage"] == "entry" and s["page_count"] > 1:
            # Two hosts' homepages share the label "Homepage": name the main
            # one with its own figure and the rest together, so the top-10
            # slide's "Homepage" figure is never contradicted here.
            lead = s["pages"][0]
            pages = (f"{lead['label']} ({_int(lead['visits'])}), other sites' homepages "
                     f"({_int(s['visits'] - lead['visits'])})")
        rows.append({"group": s["group"], "visits": _int(s["visits"]), "why": pages})
    rows.append({"group": "All pages", "visits": _int(facts["total"]), "why": ""})
    return rows


def _set_header_cells(table, texts):
    for cell, text in zip(table.rows[0].cells, texts):
        _set_cell_text(cell, text)


def _bold_last_row(table):
    for cell in table.rows[len(table.rows) - 1].cells:
        for para in cell.text_frame.paragraphs:
            for run in para.runs:
                run.font.bold = True


def _place_footnote_under(slide, table_shape):
    bottom = int(table_shape.top) + sum(int(r.height) for r in table_shape.table.rows)
    footnote = _shape_or_none(slide, "KeyPagesFootnote")
    if footnote is not None:
        footnote.top = Emu(bottom + int(0.12 * 914400))


def _fill_key_pages_stages(slide, attribution, series_period_facts=None):
    """report:key_pages with page stages: the stage table (page visits, top
    pages, a total row), the Evaluate & Act headline and the narrative."""
    facts = stage_facts(attribution, _creative_names_of(attribution))
    dealer = bool(facts.get("categories"))
    _fill_tokens(slide, {"KEY_PAGES_HEADLINE": stage_headline(facts),
                         "KEY_PAGES_NARRATIVE": "" if dealer else stage_narrative(facts),
                         "KEY_PAGES_FOOTNOTE": DEALER_FOOTNOTE if dealer else STAGE_FOOTNOTE})
    if dealer:
        # The Analyst's page types run to a dozen rows: the table takes the
        # narrative panel's room (its busiest pages are in the table already)
        # and the footnote waits below while it's sized, as on the top-10 slide.
        _remove_narrative_panel(slide)
        footnote = _shape_or_none(slide, "KeyPagesFootnote")
        if footnote is not None:
            footnote.top = Emu(int(6.75 * 914400))
    header = _shape_or_none(slide, "KeyPagesHeader")
    if header is not None:
        _set_shape_text(header, "WHERE VISITORS WENT, BY PAGE TYPE" if facts.get("categories")
                        else "WHERE VISITORS WENT, BY STAGE")
    table_shape = _shape(slide, "KeyPagesTable")
    _set_header_cells(table_shape.table, ["Page type" if facts.get("categories") else "Stage",
                                          "Page visits", "Top pages (visitors)"])
    warnings = _fill_named_table(slide, "KeyPagesTable", "KEY_PAGE_ROWS",
                                 stage_table_rows(facts, prior_page_visitors(series_period_facts)),
                                 ["group", "visits", "why"])
    _bold_last_row(table_shape.table)
    _place_footnote_under(slide, table_shape)
    return warnings


def top_pages_headline(facts):
    top = facts["top_pages"]
    if not top:
        return ""
    share = sum(p["visits"] for p in top) / facts["total"] if facts["total"] else 0
    return (f"The {_number_word(len(top))} most-visited pages drew {_pct(share, 0)} of page "
            f"visits.")


def _remove_narrative_panel(slide):
    """Drops the key-pages narrative and the empty panel shape drawn behind it."""
    narrative = _shape_or_none(slide, "KeyPagesNarrative")
    if narrative is None:
        return
    top = int(narrative.top)
    doomed = [narrative]
    for shape in slide.shapes:
        if shape._element is narrative._element or getattr(shape, "has_table", False) \
                or shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
            continue
        empty = not shape.has_text_frame or not shape.text_frame.text.strip()
        if empty and int(shape.top) <= top <= int(shape.top) + int(shape.height) \
                and int(shape.width) >= int(narrative.width):
            doomed.append(shape)
    for shape in doomed:
        shape._element.getparent().remove(shape._element)


def _fill_top_pages(slide, attribution):
    """The top-10 pages slide (a copy of report:key_pages placed right after
    it): each page with its own visitors and its stage. No narrative panel
    -- the table is the slide."""
    facts = stage_facts(attribution, _creative_names_of(attribution))
    _fill_tokens(slide, {"KEY_PAGES_HEADLINE": top_pages_headline(facts),
                         "KEY_PAGES_NARRATIVE": "", "KEY_PAGES_FOOTNOTE": TOP_PAGES_FOOTNOTE})
    _remove_narrative_panel(slide)
    footnote = _shape_or_none(slide, "KeyPagesFootnote")
    if footnote is not None:
        # Out of the table's way while it's sized (the fit pass stops at the
        # first shape below it), then placed under the table.
        footnote.top = Emu(int(6.75 * 914400))
    header = _shape_or_none(slide, "KeyPagesHeader")
    if header is not None:
        _set_shape_text(header, f"TOP {len(facts['top_pages'])} PAGES")
    table_shape = _shape(slide, "KeyPagesTable")
    _set_header_cells(table_shape.table, ["Page", "Visitors",
                                          "Page type" if facts.get("categories") else "Stage"])
    rows = [{"page": p["label"], "visits": _int(p["visits"]), "stage": p["stage_label"]}
            for p in facts["top_pages"]]
    warnings = _fill_named_table(slide, "KeyPagesTable", "KEY_PAGE_ROWS", rows,
                                 ["page", "visits", "stage"])
    _place_footnote_under(slide, table_shape)
    return warnings


def add_top_pages_slide(prs, key_pages_index):
    """Copies the (still unfilled) key-pages slide to sit right after it,
    tagged report:top_pages. Returns the new slide."""
    source = prs.slides[key_pages_index]
    new = assembly.duplicate_slide(prs, source, insert_at=key_pages_index + 1)
    new.notes_slide.notes_text_frame.text = f"key: {TOP_PAGES_KEY}"
    return new


def stage_payload(attribution):
    """The drafting facts for page stages: the only page-group numbers the
    highlights and takeaways may cite."""
    facts = stage_facts(attribution, _creative_names_of(attribution))
    if facts.get("categories"):
        return _dealer_stage_payload(facts)
    return {
        "stages": [{"stage": s["name"], "label": s["label"], "page_visits": s["visits"],
                    "share_of_page_visits": round(s["share"], 4),
                    "top_pages": [{"label": p["label"], "visitors": p["visits"]}
                                  for p in s["pages"]]}
                   for s in stage_rows_shown(facts)],
        "total_page_visits": facts["total"],
        "evaluate_act_page_visits": facts["evaluate_act_visits"],
        "evaluate_act_share_of_page_visits": round(facts["evaluate_act_share"], 4),
        "headline": stage_headline(facts),
        **({"campaign_offer_pages": {
            "page_visits": facts["offer"]["visits"],
            "share_of_page_visits": round(facts["offer"]["share"], 4),
            "pages": [{"label": p["label"], "visitors": p["visits"]}
                      for p in facts["offer"]["pages"]],
            "note": ("The pages the campaign's retargeting banners point to: the campaign's "
                     "own landing pages, counted apart from the stages.")}}
           if facts.get("offer") else {}),
        "top_pages": [{"label": p["label"], "visitors": p["visits"], "stage": p["stage_label"]}
                      for p in facts["top_pages"]],
        **({"page_types": [{"page_type": c["group"], "page_visits": c["visits"],
                            "top_pages": [{"label": p["label"], "visitors": p["visits"]}
                                          for p in c["pages"]]}
                           for c in facts["categories"]]} if facts.get("categories") else {}),
        "campaign_pages": [{**{k: p[k] for k in ("label", "visitors", "stage")},
                            **({"creative": p["creative"]} if p.get("creative") else {})}
                           for p in facts["campaign_pages"] if p["visitors"] >= CAMPAIGN_PAGE_MIN],
        "note": ("Page visits add each page's own visitors; a stage's figure is page visits, "
                 "never visitors. Existing-customer pages are existing customers, never new "
                 "interest. Cite page groups only by these stages" + (
                     " or, on this dealer site, by these page types (the Auto-Sales Analyst's "
                     "own categories)." if facts.get("categories") else ".")),
    }


def _dealer_stage_payload(facts):
    """stage_payload for a dealer's site: the page types (the Auto-Sales
    Analyst's categories, the slide's rows) are the only page-group figures;
    the stages go by name, for the headline's wording."""
    return {
        "page_types": [{"page_type": c["group"], "stage": page_stages.STAGE_NAMES[c["stage"]],
                        "page_visits": c["visits"],
                        "top_pages": [{"label": p["label"], "visitors": p["visits"]}
                                      for p in c["pages"]]}
                       for c in facts["categories"]],
        "stages": [{"stage": s["name"], "label": s["label"]} for s in stage_rows_shown(facts)],
        "total_page_visits": facts["total"],
        "evaluate_act_page_visits": facts["evaluate_act_visits"],
        "evaluate_act_share_of_page_visits": round(facts["evaluate_act_share"], 4),
        "headline": stage_headline(facts),
        "top_pages": [{"label": p["label"], "visitors": p["visits"], "page_type": p["stage_label"]}
                      for p in facts["top_pages"]],
        "campaign_pages": [{**{k: p[k] for k in ("label", "visitors", "stage")},
                            **({"creative": p["creative"]} if p.get("creative") else {})}
                           for p in facts["campaign_pages"] if p["visitors"] >= CAMPAIGN_PAGE_MIN],
        "note": ("A dealer's site: cite page groups only by these page types (the Auto-Sales "
                 "Analyst's own categories, named exactly), each with its own page_visits -- the "
                 "slide's rows. Page visits add each page's own visitors; never visitors. Service "
                 "pages are existing customers, never new interest."),
    }


SECTION_SIDEBAR_CAPTION = "Page views"


def section_sidebar_rows(attribution, vertical=None):
    """The one-sheet sidebar from the Where Visitors Went slide's sections:
    the leading section's share of page views, then its busiest pages with
    their households. [] with no section to lead with."""
    facts = where_visitors_went_facts(attribution, vertical)
    lead = facts.get("lead")
    if not lead:
        return []
    # An offer row is one landing page (and its variants): "Springfield
    # offer page", not "Offer: Springfield pages".
    label = (f"{lead['label'][len('Offer: '):]} offer page" if lead["label"].startswith("Offer: ")
             else f"{lead['label']} pages")
    return [(_pct(lead["share"], 0), label)] + [
        (_int(p["visitors"]), _page_leaf(p["label"])) for p in lead["pages"][:3]]


def stage_sidebar_rows(attribution):
    """The one-sheet sidebar under page stages: the Evaluate & Act share,
    then each stage's page visits -- the key-pages slide's own numbers."""
    facts = stage_facts(attribution, _creative_names_of(attribution))
    if facts.get("categories"):
        # A dealer: the slide's own page-type rows, busiest first.
        shown = sorted((c for c in facts["categories"] if c["group"] not in ("Homepage", "Other")),
                       key=lambda c: -c["visits"])[:3]
        rows = [(_pct(facts["evaluate_act_share"], 0), STAGE_SIDEBAR_SHARE_LABEL)] \
            if facts["evaluate_act_visits"] else []
        return rows + [(_int(c["visits"]), c["group"]) for c in shown]
    shown = [s for s in stage_rows_shown(facts) if s["stage"] not in ("entry", "other")]
    offer = facts.get("offer")
    if offer:
        # The offer pages' share leads, then each offer page, then the
        # busiest stages in the room left.
        rows = [(_pct(offer["share"], 0), OFFER_SIDEBAR_SHARE_LABEL)]
        rows += [(_int(p["visits"]), _page_leaf(p["label"])) for p in offer["pages"][:2]]
        rows += [(_int(s["visits"]), s["label"])
                 for s in sorted(shown, key=lambda s: -s["visits"])]
        return rows
    rows = []
    ea = [s for s in shown if s["stage"] in ("evaluate", "act")]
    if ea:
        rows.append((_pct(facts["evaluate_act_share"], 0), STAGE_SIDEBAR_SHARE_LABEL))
    rows += [(_int(s["visits"]), s["label"]) for s in shown]
    return rows


# ---------------------------------------------------------------------------
# Where Visitors Went, one slide (bank wrap-up review, 2026-12-17): the site's
# sections on the left with their share of page views, the top pages on the
# right with the households that viewed each and that as a share of all
# visiting households. Section names are fixed here, in code, so two runs of
# one campaign never name them differently; a bank's business and personal
# banking pages are always separate sections. The slide says "page views" and
# "households".
# ---------------------------------------------------------------------------
BANK_SECTIONS = (
    ("research_business", "Business banking"),
    ("research_personal", "Personal banking"),
    ("research", "Rates and other products"),
    ("ready", "Branches, team and contact"),
    ("homepage", "Homepage"),
    ("confirmation", "Confirmations"),
    ("service", "Online banking and service"),
)
OTHER_SECTION = "Other pages"
SECTIONS_HEADER = "SHARE OF PAGE VIEWS BY SECTION"
TOP_PAGES_HEADER = "TOP PAGES"
TOP_PAGES_MAX = 9
SECTIONS_MAX = 7
WHERE_VISITORS_FOOTNOTE = ("Households: attributed unique visitors to each page; one household "
                           "can view several pages, so percentages do not add to 100%. Page "
                           "views add up each page's households.")


def page_sections(attribution, vertical=None):
    """{"sections": [{"key", "label", "page_views", "share", "pages"}],
    "total", "set"} -- every page in exactly one section, biggest first,
    "Other pages" last, shares of all page views (they add to 100%). A bank:
    the fixed `BANK_SECTIONS`, each page by its own address (a business
    banking landing page is a business banking page). Any other site: the
    key-pages groups (`key_pages_facts`), whose names are fixed in code too."""
    facts = key_pages_facts(attribution, vertical=vertical)
    rows = page_rows(attribution)
    total = sum(r["visitors"] for r in rows)
    sections = []
    if facts["set"] == "banking":
        by = {}
        for r in rows:
            # A team member's page is someone to talk to: with the branches.
            key = "ready" if r["label"].startswith("Team page: ") else key_page_group(r["url"])
            by.setdefault(key, []).append(
                {"label": r["label"], "visitors": r["visitors"], "url": r["url"]})
        for key, label in BANK_SECTIONS:
            if by.get(key):
                sections.append({"key": key, "label": label, "pages": by[key]})
        other = by.get("other") or []
    else:
        named = set()
        for row in facts["rows"]:
            sections.append({"key": row["key"], "label": row["group"], "pages": row["pages"]})
            named.update(p["url"] for p in row["pages"])
        other = [{"label": r["label"], "visitors": r["visitors"], "url": r["url"]}
                 for r in rows if r["url"] not in named]
    for s in sections:
        s["page_views"] = sum(p["visitors"] for p in s["pages"])
    sections.sort(key=lambda s: -s["page_views"])
    if len(sections) > SECTIONS_MAX:
        for s in sections[SECTIONS_MAX:]:
            other = other + s["pages"]
        sections = sections[:SECTIONS_MAX]
    if other:
        sections.append({"key": "other", "label": OTHER_SECTION, "pages": other,
                         "page_views": sum(p["visitors"] for p in other)})
    for s in sections:
        s["share"] = s["page_views"] / total if total else 0.0
        s["pages"] = sorted(s["pages"], key=lambda p: -p["visitors"])
    return {"sections": sections, "total": total, "set": facts["set"]}


def top_page_rows(attribution, limit=TOP_PAGES_MAX):
    """[{"label", "households", "share"}] -- the most-viewed pages, each
    with its own households and that as a share of all visiting households
    (attributed unique visitors); share None when the export has no total."""
    visitors = int(getattr(attribution, "attributed_unique_visitors", 0) or 0)
    return [{"label": r["label"], "households": r["visitors"],
             "share": (r["visitors"] / visitors) if visitors else None}
            for r in page_rows(attribution)[:limit]]


def where_visitors_went_facts(attribution, vertical=None):
    """Everything the one slide shows, computed: {"sections", "total",
    "set", "top_pages", "lead", "headline", "narrative", "footnote"}.
    `lead` is the biggest section that is not the homepage or Other."""
    out = page_sections(attribution, vertical)
    out["top_pages"] = top_page_rows(attribution)
    named = [s for s in out["sections"] if s["key"] not in ("homepage", "other")]
    lead = out["lead"] = named[0] if named else None
    if lead:
        out["headline"] = (f"{lead['label']} pages drew {_pct(lead['share'], 0)} of page views, "
                           f"the most of any section.")
    else:
        out["headline"] = "The pages viewed by households that saw the ad."
    sentences = []
    if lead:
        pages = [p for p in lead["pages"] if p["visitors"] >= 2][:3]
        if pages:
            sentences.append(
                _join_words([f"{_int(p['visitors'])} households viewed {_page_leaf(p['label'])}"
                             if i == 0 else f"{_int(p['visitors'])} {_page_leaf(p['label'])}"
                             for i, p in enumerate(pages)]) + ".")
    if len(named) > 1:
        second = named[1]
        sentences.append(f"{second['label']} pages drew {_pct(second['share'], 0)} of page views.")
    out["narrative"] = " ".join(sentences)
    out["footnote"] = WHERE_VISITORS_FOOTNOTE
    return out


def _fill_where_visitors_went(slide, attribution, series_period_facts=None):
    """The one-slide Where Visitors Went (see the block comment above). In a
    series, the busiest page of the leading section says what it was through
    the last report (D4)."""
    facts = where_visitors_went_facts(attribution)
    if not facts["sections"] or not facts["top_pages"]:
        raise MissingTokenError("report:key_pages: the export has no page visits to show")
    narrative = facts["narrative"]
    counts, through = prior_page_visitors(series_period_facts)
    lead_pages = (facts.get("lead") or {}).get("pages") or []
    if through and lead_pages:
        page = lead_pages[0]
        before = counts.get(page["label"])
        if before and page["visitors"] > before:
            narrative = (f"{narrative} {_page_leaf(page['label'])} is up from {_int(before)} "
                         f"households through {through}.").strip()
    _fill_tokens(slide, {"KEY_PAGES_HEADLINE": facts["headline"],
                         "KEY_PAGES_NARRATIVE": narrative,
                         "KEY_PAGES_FOOTNOTE": ""})
    if not narrative:
        _remove_narrative_panel(slide)
    # The footnote goes on the logo row, clear of the table and the panel.
    _delete_named_shapes(slide, "KeyPagesFootnote")
    _add_basis_footnote(slide, facts["footnote"])
    inch = 914400
    header = _shape_or_none(slide, "KeyPagesHeader")
    table_shape = _shape(slide, "KeyPagesTable")
    left_w, gap = int(5.5 * inch), int(0.33 * inch)
    right_left = int(table_shape.left) + left_w + gap
    right_w = int(table_shape.left) + int(table_shape.width) - right_left
    # Left: the sections, as bars.
    if header is not None:
        second = copy.deepcopy(header._element)
        header._element.addnext(second)
        _set_shape_text(header, SECTIONS_HEADER)
        header.width = Emu(left_w)
        pages_header = next(s for s in slide.shapes if s._element is second)
        pages_header.name = "TopPagesHeader"
        _set_shape_text(pages_header, TOP_PAGES_HEADER)
        pages_header.left, pages_header.width = Emu(right_left), Emu(right_w)
    shown = facts["sections"]
    chart_top = int(table_shape.top)
    chart_h = int(min(3.15, 0.42 * len(shown) + 0.35) * inch)
    png = report_charts.render_bar_chart(
        [s["label"] for s in shown], [s["share"] for s in shown], Emu(left_w), Emu(chart_h),
        value_labels=["Under 1%" if 0 < s["share"] < 0.005 else _pct(s["share"], 0)
                      for s in shown])
    if png:
        _place_picture(slide, Emu(int(table_shape.left)), Emu(chart_top), Emu(left_w),
                       Emu(chart_h), png)
    # Right: the top pages.
    table = table_shape.table
    table_shape.left, table_shape.width = Emu(right_left), Emu(right_w)
    widths = (0.56, 0.20, 0.24)
    for column, share in zip(table.columns, widths):
        column.width = Emu(int(right_w * share))
    _set_header_cells(table, ["Page", "Households", "% of visitors"])
    rows = [{"page": p["label"], "households": _int(p["households"]),
             "share": _pct(p["share"], 0) if p["share"] is not None else "--"}
            for p in facts["top_pages"]]
    warnings = _fill_named_table(slide, "KeyPagesTable", "KEY_PAGE_ROWS", rows,
                                 ["page", "households", "share"])
    return warnings


def _fill_key_pages(slide, attribution, series_period_facts=None):
    """report:key_pages (template v0_18) -- the page groups, their page
    visits and why each matters, all from key_pages_facts. The footnote
    sits under the table's own bottom, so a short table never leaves it
    floating and a long one never runs into the panel. With page stages,
    the stage version (`_fill_key_pages_stages`)."""
    if page_stages_active(attribution):
        return _fill_key_pages_stages(slide, attribution, series_period_facts)
    return _fill_where_visitors_went(slide, attribution, series_period_facts)


def _fill_key_pages_table(slide, attribution, series_period_facts=None):
    """The key-pages table as it was before 2026-12-17 (page groups, page
    visits, why each matters). Kept for reference and its tests; the deck
    draws `_fill_where_visitors_went`."""
    facts = key_pages_facts(attribution)
    if not facts["rows"]:
        raise MissingTokenError("report:key_pages: no page on the site falls in a page group")
    creatives = [humanize_creative_name(c.label) or c.label
                 for c in (getattr(attribution, "by_creative", None) or [])]
    _fill_tokens(slide, {"KEY_PAGES_HEADLINE": key_pages_headline(facts),
                         "KEY_PAGES_NARRATIVE": key_pages_narrative(facts, creatives),
                         "KEY_PAGES_FOOTNOTE": facts.get("footnote") or KEY_PAGES_FOOTNOTE})
    counts, through = prior_page_visitors(series_period_facts)

    def why(r):
        # D4: an offer page the series' last report counted lower.
        pages = r.get("pages") or []
        before = counts.get(pages[0]["label"]) if r["key"] == "offer" and pages else None
        if through and before and r["page_visits"] > before:
            return f"{r['why'].rstrip('.')}. Up from {_int(before)} through {through}."
        return r["why"]
    rows = [{"group": r["group"], "visits": _int(r["page_visits"]), "why": why(r)}
            for r in facts["rows"]]
    warnings = _fill_named_table(slide, "KeyPagesTable", "KEY_PAGE_ROWS", rows,
                                 ["group", "visits", "why"])
    table_shape = _shape(slide, "KeyPagesTable")
    bottom = int(table_shape.top) + sum(int(r.height) for r in table_shape.table.rows)
    footnote = _shape_or_none(slide, "KeyPagesFootnote")
    if footnote is not None:
        footnote.top = Emu(bottom + int(0.12 * 914400))
    return warnings


# ---------------------------------------------------------------------------
# Audience evenness, ended lines, one-creative audiences and the creative
# performance slide (community college review, 2026-11-23).
# ---------------------------------------------------------------------------

# Audiences whose attributed rates sit within this many percentage points are
# "responding at nearly the same rate": no recommendation shifts weight
# between them. A setting (app_settings `report_rules`,
# {"audience_shift_min_points": N}); this is the default when it's missing.
AUDIENCE_SHIFT_MIN_POINTS = 1.0


def _segment_key(text):
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def audience_line_dates(delivery, raw_label):
    """(first start, last end) of the delivery file's campaign lines whose
    name carries this audience's segment, or (None, None)."""
    key = _segment_key(raw_label)
    if not key or delivery is None:
        return None, None
    lines = [l for l in (_get(delivery, "booked_lines") or [])
             if key in _segment_key(_get(l, "campaign"))]
    starts = [_as_day(_get(l, "start")) for l in lines if _as_day(_get(l, "start"))]
    ends = [_as_day(_get(l, "end")) for l in lines if _as_day(_get(l, "end"))]
    return (min(starts) if starts else None), (max(ends) if ends else None)


def single_creative_units(creatives, units):
    """{unit index: creative row} for each audience that saw exactly one
    creative which ran to it alone -- the creative's delivered impressions
    equal the audience's exactly. Then the audience's rate is its creative's
    rate too, and the two can't be told apart."""
    out = {}
    for i, u in enumerate(units):
        match = [c for c in creatives or [] if c.delivered_impressions == u["delivered"]
                 and u["delivered"]]
        if len(match) == 1:
            out[i] = match[0]
    return out


def even_audience_pairs(units, min_points=AUDIENCE_SHIFT_MIN_POINTS):
    """[(label, label, gap in points)] for audiences whose attributed rates
    are within `min_points` percentage points of each other."""
    out = []
    for i in range(len(units)):
        for j in range(i + 1, len(units)):
            gap = abs((units[i]["rate"] or 0) - (units[j]["rate"] or 0)) * 100
            # Within the point gap AND not materially apart: at a low rate
            # (1.08% against 0.72%) a small point gap is still 1.5x, and a
            # heading that says "nearly the same" would contradict its table.
            if gap < min_points and not _material(units[i]["rate"], units[j]["rate"]):
                out.append((units[i]["label"], units[j]["label"], round(gap, 2)))
    return out


def _points_phrase(points):
    if points <= 0.5:
        return "half a point"
    if points < 1:
        return "a point"
    return f"{points:.1f} points"


def creative_performance_facts(attribution, delivery=None, client_name=None, campaign_label=None):
    """The creative performance slide (the breakdown slide re-pointed at
    creatives when the audience comparison slide carries the audiences):
    {"rows", "headline", "narrative", "single_creative"}. Every sentence is
    written here from the attributed-rate-by-creative tab; None when fewer
    than two creatives are substantive or their rates aren't comparable."""
    if not creative_rates_comparable(attribution, delivery):
        return None
    # Every spot that delivered, not just the substantive ones: a creative
    # isn't spillover, and a small spot's rate still describes the spot.
    creatives = sorted((c for c in attribution.by_creative or [] if c.delivered_impressions),
                       key=lambda c: -c.attributed_rate)[:6]
    if len(creatives) < 2:
        return None
    units = [{"raw": r.label, "label": audience_name(attribution, r.label),
              "delivered": r.delivered_impressions} for r in attribution.by_audience]
    single = single_creative_units(creatives, units) if len(units) >= 2 else {}
    confounded = {c.label: units[i] for i, c in single.items()}
    rest = sorted((c for c in creatives if c.label not in confounded),
                  key=lambda c: -c.attributed_rate)
    name = lambda c: plain_creative_name(c.label, client_name)
    bits = []
    if len(rest) >= 2:
        lo, hi = rest[-1].attributed_rate, rest[0].attributed_rate
        noun = "other spots" if confounded else "spots"
        bits.append(f"The {_number_word(len(rest))} {noun} performed within "
                    f"{_points_phrase((hi - lo) * 100)} of each other "
                    f"({_pct(lo, 1)} to {_pct(hi, 1)}).")
        volume = sorted(c.delivered_impressions for c in rest)[len(rest) // 2]
        lead = max((c for c in rest if c.delivered_impressions >= volume),
                   key=lambda c: c.attributed_rate)
        tied = [p for p in campaign_pages(key_pages_facts(attribution),
                                          [humanize_creative_name(lead.label, client_name)])]
        bits.append(f"{name(lead)} led the high-volume spots"
                    + (f", and its page drew {_int(tied[0]['visitors'])} page visits." if tied
                       else "."))
    for label, unit in confounded.items():
        row = next(c for c in creatives if c.label == label)
        bits.append(f"The {name(row)} spot ran only to the {unit['label']} audience, so its "
                    f"{_pct(row.attributed_rate)} reflects audience and creative together.")
    return {"rows": creatives,
            "headline": (f"How each spot performed in {campaign_label}." if campaign_label
                         else "How each spot performed."),
            "narrative": " ".join(bits),
            "single_creative": [{"creative": name(next(c for c in creatives if c.label == l)),
                                 "audience": u["label"]} for l, u in confounded.items()]}


_BREAKDOWN_CREATIVE_TITLES = {"Website Attribution": "Creative Performance",
                              "ATTRIBUTED RATE BY DIMENSION": "ATTRIBUTED RATE BY CREATIVE",
                              "HOW THE DIMENSIONS COMPARE": "HOW THE SPOTS COMPARE"}


def _retitle_breakdown_for_creatives(slide):
    for shape in slide.shapes:
        if shape.has_text_frame and shape.text_frame.text.strip() in _BREAKDOWN_CREATIVE_TITLES:
            _set_shape_text(shape, _BREAKDOWN_CREATIVE_TITLES[shape.text_frame.text.strip()])


def move_slide_after(prs, index, after_index):
    """Move the slide at `index` to sit immediately after `after_index`.
    Reorder only -- parts and relationships untouched."""
    sld_id_lst = prs.slides._sldIdLst
    entry = sld_id_lst[index]
    anchor = sld_id_lst[after_index]
    sld_id_lst.remove(entry)
    anchor.addnext(entry)


def _fill_audience_comparison(slide, facts):
    """report:audience_comparison (template v0_18): metrics x audiences,
    the share chart and the code-written headline, narrative and caveats.
    Rows with nothing for any audience (no creative split, no offer page,
    no retargeting file) are left out rather than shown blank."""
    units = facts["units"]
    tokens = {"AUDIENCE_HEADLINE": facts["headline"], "AUDIENCE_NARRATIVE": facts["narrative"]}
    for i in range(AUDIENCE_COMPARISON_MAX):
        tokens[f"AUDIENCE_{i}"] = units[i]["label"] if i < len(units) else ""
    # The footnote sits on the logo row: under the table it ran into the
    # narrative box once the table gained rows (follow-ups, 2026-12-01).
    _delete_named_shapes(slide, "AudienceFootnote")
    _fill_tokens(slide, tokens)
    if facts.get("footnote"):
        _add_basis_footnote(slide, facts["footnote"])

    def line(label, cell):
        values = [cell(u) for u in units]
        return None if all(v is None for v in values) else (
            {"metric": label, **{f"a{i}": (v if v is not None else "—") for i, v in enumerate(values)}})

    rows = [line("Creative", lambda u: (f"\u201c{u['creative_family']}\u201d spots"
                                        if u.get("creative_family") else None)),
            line("Impressions", lambda u: _int(u["delivered"])),
            line("Households reached", lambda u: _int(u["households"]) if u.get("households") else None),
            line("Average frequency", lambda u: f"{u['frequency']:.1f}" if u.get("frequency") else None),
            line("Attributed impressions", lambda u: _int(u["attributed"])),
            line("Attributed rate", lambda u: _pct(u["rate"])),
            line("Rate range across creatives", lambda u: (
                f"{_pct(u['creative_range'][0])} – {_pct(u['creative_range'][1])}"
                if u["creative_range"] else None)),
            line("Offer page visitors", lambda u: (
                f"{_int(u['offer']['page_visits'])} ({u['offer']['page']})" if u["offer"] else None)),
            line("Retargeting click-through", lambda u: (
                _pct(u["retargeting_ctr"], 3) if u["retargeting_ctr"] is not None else None))]
    rows = [r for r in rows if r]
    fields = ["metric"] + [f"a{i}" for i in range(len(units))]
    warnings = _fill_named_table(slide, "AudienceComparisonTable", "AUDIENCE_ROWS", rows, fields,
                                 full_fields=["metric"] + [f"a{i}" for i in
                                                           range(AUDIENCE_COMPARISON_MAX)])
    region = _shape_or_none(slide, "AudienceChartRegion")
    if region is not None:
        png = report_charts.render_grouped_bar_chart(
            [u["label"] for u in units],
            [("Share of impressions", [u["impression_share"] for u in units]),
             ("Share of attributed impressions", [u["attributed_share"] for u in units])],
            region.width, region.height)
        if png:
            _place_image(slide, region, _shape(slide, "AudienceChartRegionLabel"), png)
    return warnings

def _attribution_breakdown_vcr_by_creative(delivery, client_name):
    """{cleaned creative name: vcr} from the DELIVERY export's own
    by_creative tuples, keyed by the SAME `clean_creative_name` transform
    the attribution-side rows go through below -- matching on the cleaned
    name is what lets two exports with slightly different raw formatting
    still line up on the same real creative concept. {} when there's no
    delivery file at all."""
    if delivery is None:
        return {}
    return {plain_creative_name(name, client_name): vcr
            for name, _count, _length, _hours, vcr in (delivery.by_creative or [])}


def attribution_breakdown_display(attribution, dimension_override=None, delivery=None,
                                  client_name=None, creative_rows=None):
    """(dimension, table_rows, show_vcr) -- the exact dimension and DISPLAY-
    ready rows report:attribution_breakdown's own table shows, factored out
    of `_fill_attribution_breakdown` (item 2, 2026-09-22 review) so a
    drafted-narrative checker (app.py's own `_attribution_breakdown_shown_
    labels`) can compute the SAME shown labels the slide will actually
    carry -- cleaned (`_dma_display_name`/`clean_creative_name`), not the
    raw export strings `breakdown_rows` alone would return. See `_fill_
    attribution_breakdown`'s own docstring for the merged-creative-table
    design (item 1) this display logic implements.
    """
    if creative_rows:
        # The creative performance slide (`creative_performance_facts`).
        dimension, rows = "Creative", list(creative_rows)
    else:
        dimension, rows = pick_breakdown_dimension(attribution, dimension_override, delivery)
    table_rows = breakdown_rows(rows, limit=MARKET_ROW_LIMIT if dimension == "Market" else 6)
    if creative_rows:
        rate_of = {r.label: r.attributed_rate for r in creative_rows}
        table_rows.sort(key=lambda r: -(rate_of.get(r["label"]) or 0))
    show_vcr = False
    if dimension == "Market":
        for row in table_rows:
            row["label"] = _dma_display_name(row["label"])
    elif dimension == "Audience":
        for row in table_rows:
            row["label"] = audience_name(attribution, row["label"])
    elif dimension == "Creative":
        for row in table_rows:
            row["label"] = plain_creative_name(row["label"], client_name)
        vcr_by_creative = _attribution_breakdown_vcr_by_creative(delivery, client_name)
        for row in table_rows:
            vcr = vcr_by_creative.get(row["label"])
            if vcr is not None:
                row["vcr"] = _pct(vcr, 1)
                show_vcr = True
            else:
                row["vcr"] = "--"
    return dimension, table_rows, show_vcr


def _fill_attribution_breakdown(slide, attribution, headline_note, narrative_override=None,
                                dimension_override=None, include_conversions=False,
                                delivery=None, client_name=None, creative_performance=None):
    """item 1 (2026-09-22 review): when the picked dimension is Creative,
    BreakdownTable is now the ONE creative table in the whole deck --
    Creative | Impressions | VCR | Attributed | Rate -- merging what used to
    be two separate, overlapping tables (this slide's own 4-column
    attribution-side table, and report:delivery_breakdown's own 3-column
    Impressions/VCR table showing the SAME creatives). VCR comes from the
    DELIVERY export's own by_creative tab (`delivery`, a new optional
    parameter -- None degrades to exactly the old 4-column behaviour), row-
    matched to this table's attribution-side rows by cleaned creative name.
    The "vcr" column itself only enters `fields` (and so only ever renders)
    when at least one row actually matched -- no delivery file, or a
    Creative dimension whose names never line up with the delivery export's
    own, drops the whole column via `full_fields` rather than showing a
    column of bare "--" placeholders; an individual unmatched row inside an
    otherwise-matched table still shows "--", never a fabricated rate.

    Market rows go through `_dma_display_name`, Creative rows through
    `clean_creative_name(..., client_name)` -- the same display cleanup
    used everywhere else a raw export name would otherwise reach a client-
    facing slide (or the model's own facts payload). See
    `attribution_breakdown_display` for the actual computation.
    """
    dimension, table_rows, show_vcr = attribution_breakdown_display(
        attribution, dimension_override, delivery, client_name,
        creative_rows=(creative_performance or {}).get("rows"))
    # B5 (wrap-up bank review, 2026-11-30): table and chart both run highest
    # rate first, so the slide reads as a ranking and its lead row is the
    # finding.
    table_rows.sort(key=lambda r: -_rate_value(r.get("rate")))
    if creative_performance:
        # Community college review, 2026-11-23: with the audience comparison
        # slide carrying the audiences, this slide is Creative Performance --
        # titled for it, every sentence code-written.
        _retitle_breakdown_for_creatives(slide)
        headline_note = creative_performance["headline"]
        narrative_override = creative_performance["narrative"]
    else:
        _name_breakdown_headers(slide, dimension)
    _fill_tokens(slide, {
        "ATTRIBUTION_HEADLINE_NOTE": headline_note or breakdown_finding(dimension, table_rows) or (
            f"Attribution broke out by {dimension.lower()}, "
            f"{_pct(attribution.attributed_rate)} overall attributed rate."),
        "BREAKDOWN_DIMENSION_LABEL": dimension,
        "ATTRIBUTION_NARRATIVE": narrative_override or (
            f"{table_rows[0]['label']} led all {dimension.lower()}s at a "
            f"{table_rows[0]['rate']} attributed rate." if table_rows else ""),
    })
    # A sixth column, "conv_rate" -- present only when `include_conversions`
    # is True. When it's False, `full_fields` tells `_fill_named_table` to
    # REMOVE the column outright (2026-09-13 ruling) rather than leave it
    # blank, on a real v0_8+ template; an older, narrower one falls through
    # to the graceful column_warning unchanged. Same mechanism, same
    # reasoning, now also governs the "vcr" column above.
    breakdown_fields = ["label", "delivered"]
    if show_vcr:
        breakdown_fields.append("vcr")
    breakdown_fields += ["attributed", "rate"]
    if include_conversions:
        breakdown_fields.append("conv_rate")
    warnings = _fill_named_table(
        slide, "BreakdownTable", "BREAKDOWN_ROWS", table_rows, breakdown_fields,
        full_fields=["label", "delivered", "vcr", "attributed", "rate", "conv_rate"])
    region = _shape(slide, "ChartRegion")
    label_shape = _shape(slide, "ChartRegionLabel")
    # Bar length is the rate the label states (it used to be attributed
    # impressions, so a 1.18% bar outran an 8.33% one).
    png = report_charts.render_bar_chart(
        [r["label"] for r in table_rows], [_rate_value(r["rate"]) for r in table_rows],
        region.width, region.height, value_labels=[r["rate"] for r in table_rows])
    _place_image(slide, region, label_shape, png)
    return warnings


def _rate_value(text):
    try:
        return float(str(text or "0").replace("%", "").replace(",", "").strip() or 0)
    except ValueError:
        return 0.0


_DIMENSION_PLURALS = {"Market": "markets", "Audience": "audiences", "Creative": "creatives",
                      "Channel": "channels", "Publisher": "publishers", "Region": "regions"}


def _name_breakdown_headers(slide, dimension):
    """"ATTRIBUTED RATE BY DIMENSION" / "HOW THE DIMENSIONS COMPARE" name the
    dimension the slide actually breaks out (B5)."""
    plural = _DIMENSION_PLURALS.get(dimension, dimension.lower() + "s")
    for shape in slide.shapes:
        if not shape.has_text_frame:
            continue
        if shape.text_frame.text == "ATTRIBUTED RATE BY DIMENSION":
            _set_shape_text(shape, f"ATTRIBUTED RATE BY {dimension.upper()}")
        elif shape.text_frame.text == "HOW THE DIMENSIONS COMPARE":
            _set_shape_text(shape, f"{plural.upper()}, HIGHEST RATE FIRST")


def breakdown_finding(dimension, table_rows):
    """The breakdown slide's subtitle as its finding: the leader and the
    trailer, each at its own rate -- never a market judged against the
    blended campaign rate (multi-audience bank review). None with fewer
    than two rows."""
    if len(table_rows) < 2:
        return None
    top, bottom = table_rows[0], table_rows[-1]
    plural = _DIMENSION_PLURALS.get(dimension, dimension.lower() + "s")
    return (f"{top['label']} led the {plural} at a {top['rate']} attributed rate; "
            f"{bottom['label']} trailed at {bottom['rate']}.")


# v0_3's url_report is laid out for a fixed 4 intent rows and 7 URL rows,
# and does NOT auto-reflow (Matt's own note). Both real datasets produce 5-6
# intent rows after folding, so this fires on every real report.
_INTENT_ROWS_IN_TEMPLATE = 4
_URL_ROWS_IN_TEMPLATE = 7
_URL_ROWS_FLOOR = 4          # never trim the actual subject of the slide below this
_INTENT_ROWS_CAP = 6         # the template's own stated 1-6 expectation


def _header_above(slide, table_shape):
    """The section header sitting immediately above a table -- found by
    GEOMETRY, not by name or by matching its text. v0_3 leaves these headers
    generically named ("Text 4"), and matching on the literal
    "TOP PAGES BY ATTRIBUTED VISITS" would silently stop working the first
    time someone rewords it in PowerPoint. The lowest shape that starts
    above the table and overlaps it horizontally is unambiguous here.
    """
    best = None
    left, right = table_shape.left, table_shape.left + table_shape.width
    for shape in slide_map.iter_all_shapes(slide.shapes):
        if shape is table_shape or shape.top is None or shape.left is None:
            continue
        if shape.top >= table_shape.top:
            continue
        if shape.left + (shape.width or 0) <= left or shape.left >= right:
            continue
        if best is None or shape.top > best.top:
            best = shape
    return best


def _url_intent_narrative(intent_rows, url_rows):
    """Two facts about where visitors went, stated without inventing a link
    between them and without saying the same thing twice.

    Three real shapes this has to survive, all seen in the two real
    renders: the leading intent class is a category ("Product
    consideration") and the top page belongs to a different class
    (MW -- Homepage); the leading class IS the homepage (Cardinal), where
    "landed on homepage pages" is broken English and naming Homepage twice
    is redundant; and no intent data at all.
    """
    if not intent_rows:
        return ""
    lead = intent_rows[0]
    if lead["intent"] == "homepage":
        first = f"{lead['share']} of attributed page visits landed on the homepage"
    else:
        # Auto labels are the Analyst's proper names ("New VDP"); the base
        # taxonomy's read as ordinary words mid-sentence.
        label = lead["label"] if lead["intent"].startswith("auto_") else lead["label"].lower()
        first = f"{lead['share']} of attributed page visits went to {label} pages"
    # The second fact names the most-visited page the first sentence has not
    # already named -- otherwise Cardinal reads "landed on the homepage.
    # Homepage was the single most-visited destination", which is one fact
    # wearing two sentences.
    named = "homepage" if lead["intent"] == "homepage" else None
    nxt = next((r for r in url_rows if r["label"].strip().lower() != named), None)
    if nxt is None:
        return first + "."
    if lead["intent"] == "homepage":
        return (f"{first}, and {nxt['label']} was the most-visited page beyond it "
               f"({nxt['share']}).")
    return f"{first}. {nxt['label']} was the single most-visited destination ({nxt['share']})."


def _response_profile_narrative(recency, referral, day_of_week):
    """Deterministic fallback when no Claude narrative was supplied -- the
    response-profile equivalent of `_url_intent_narrative`. Shares only,
    in words (`share_phrase`) -- never a visitor count from these tabs (the
    pixel doesn't capture timing/referral for every visitor). The day-of-
    week pattern only when it actually cleared the uneven threshold."""
    parts = []
    if referral and referral.get("direct_share"):
        phrase = share_phrase(referral["direct_share"])
        parts.append(f"{phrase[0].upper() + phrase[1:]} visits with referral data arrived direct.")
    if recency:
        phrase = share_phrase(recency["share_within_0_3_days"])
        parts.append(f"{phrase[0].upper() + phrase[1:]} visits with timing data came within 3 "
                     f"days of exposure.")
    if day_of_week and day_of_week.get("uneven"):
        parts.append(f"{day_of_week['best_day']['day']} had the strongest attributed rate, "
                     f"{day_of_week['worst_day']['day']} the weakest.")
    return " ".join(parts)


_TIMING_WEEKDAY_RE = re.compile(
    r"\b(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)days?\b|"
    r"\b(?:Mon|Tue|Tues|Wed|Thu|Thur|Thurs|Fri|Sat|Sun)\b|"
    r"\bday[- ]of[- ](?:the[- ])?week\b|\bweekends?\b|\bweekdays?\b|"
    r"\b(?:across|through|throughout|during) the week\b|\bbetween days\b|\bday to day\b",
    re.IGNORECASE)
LATE_RESPONSE_MIN_SHARE = 0.30     # of visits with timing data, 8-15 days after an ad
RETARGETING_REFERRAL_NOTE = ("External website referrals include clicks from the retargeting "
                             "banners.")


def late_response_share(recency):
    """The share of visits (with timing data) arriving 8 to 15 days after
    an ad: every bucket starting on day 8 or later, ending by day 15. None
    when the export's buckets don't split there."""
    share, found = 0.0, False
    for bucket in (recency or {}).get("buckets") or []:
        match = _RECENCY_BUCKET_RE.search(str(bucket.get("bucket") or ""))
        if not match:
            continue
        low, high = int(match.group(1)), int(match.group(2))
        if low < 8 <= high or high > 15 >= low:
            return None    # a bucket straddles the window's edge
        if low >= 8:
            share += bucket["share"]
            found = True
    return share if found else None


def response_timing_narrative(narrative, recency, referral, day_of_week, retargeting=False):
    """The Response Timing panel's text, drafted or computed, held to its
    rules in code (follow-ups, 2026-12-01):
      * day of week only when the best-vs-worst swing is material (4.05%
        against 3.90% is not): any sentence about weekdays goes otherwise;
      * the share arriving 8-15 days after an ad, when it is
        LATE_RESPONSE_MIN_SHARE or more;
      * with a retargeting export, a line saying external website
        referrals include the banners' clicks."""
    sentences = [x for x in re.split(r"(?<=[.!?])\s+", str(narrative or "").strip()) if x]
    if not (day_of_week or {}).get("material_swing"):
        sentences = [x for x in sentences if not _TIMING_WEEKDAY_RE.search(x)]
    text = " ".join(sentences)
    late = late_response_share(recency)
    if (late is not None and late >= LATE_RESPONSE_MIN_SHARE
            and not re.search(r"\b8\s*(?:-|\u2013|to)\s*15\b", text)):
        sentences.append(f"{_pct(late, 0)} of visits with timing data came 8 to 15 days after "
                         f"an ad.")
    external = any("external" in str(r.get("source") or "").lower() and r.get("share")
                   for r in (referral or {}).get("sources") or [])
    if retargeting and external and RETARGETING_REFERRAL_NOTE not in text:
        sentences.append(RETARGETING_REFERRAL_NOTE)
    return " ".join(sentences).strip()


def _place_picture(slide, left, top, width, height, png_bytes):
    if png_bytes:
        slide.shapes.add_picture(io.BytesIO(png_bytes), left, top, width, height)


def _add_footnote(slide, text, left, top, width, height=Emu(201168), like=None,
                  name="ResponseProfileFootnote", size=9):
    """A one-line footnote text box. Styled like `like` (a template text
    shape whose first run's font is copied) when given."""
    box = slide.shapes.add_textbox(left, top, width, height)
    frame = box.text_frame
    frame.word_wrap = True
    frame.margin_left = frame.margin_right = 0
    frame.margin_top = frame.margin_bottom = 0
    run = frame.paragraphs[0].add_run()
    run.text = text
    run.font.size = assembly.Pt(size)
    run.font.color.rgb = RGBColor(0x5F, 0x63, 0x68)
    if like is not None and like.has_text_frame and like.text_frame.paragraphs[0].runs:
        src = like.text_frame.paragraphs[0].runs[0].font
        if src.name:
            run.font.name = src.name
        try:
            if src.color and src.color.type is not None and src.color.rgb is not None:
                run.font.color.rgb = src.color.rgb
        except AttributeError:
            pass
    box.name = name
    return box


def _fill_response_profile(slide, attribution, narrative_override=None, retargeting=False):
    """report:response_profile -- two share-only bar charts side by side:
    days from exposure to visit (left) and how visitors arrived (right;
    replaces the old Source/Visitors/Share table), each bar labelled with
    its percentage only, and one footnote under both: these tabs cover only
    the visits where timing and referral were captured, so nothing here --
    slide, narrative or one-sheet -- ever states a visitor count from them
    (St. James review, 2026-10-09). The day-of-week table below stays
    conditional on a genuinely uneven week."""
    recency = recency_facts(attribution)
    referral = referral_facts(attribution)
    day_of_week = day_of_week_facts(attribution)
    if recency is None:
        raise MissingTokenError("report:response_profile: the export has no recency breakdown")
    if referral is None:
        raise MissingTokenError("report:response_profile: the export has no referral breakdown")

    phrase = share_phrase(recency["share_within_0_3_days"])
    narrative = response_timing_narrative(
        narrative_override or _response_profile_narrative(recency, referral, day_of_week),
        recency, referral, day_of_week, retargeting=retargeting) or _response_profile_narrative(
            recency, referral, None)
    line = search_line(referral)
    if line and "search" not in narrative.lower():
        narrative = f"{narrative} {line}".strip()
    _fill_tokens(slide, {
        "RECENCY_STAT": recency_headline(recency),
        "RESPONSE_PROFILE_NARRATIVE": narrative,
    })

    region = _shape(slide, "ChartRegion")
    label_shape = _shape(slide, "ChartRegionLabel")
    table_shape = _shape(slide, "ReferralTable")
    card = _shape_or_none(slide, "Shape 7")
    chart_bottom = Emu(int(card.top) - 228600) if card is not None else Emu(
        int(region.top) + int(region.height))
    chart_height = Emu(max(int(chart_bottom) - int(region.top), 457200))
    buckets = recency["buckets"]
    png = report_charts.render_bar_chart(
        [b["label"] for b in buckets], [b["share"] for b in buckets],
        region.width, chart_height, value_labels=[_pct(b["share"], 0) for b in buckets])
    _place_picture(slide, region.left, region.top, region.width, chart_height, png)
    sources = sorted(referral["sources"], key=lambda r: r["share"], reverse=True)
    png = report_charts.render_bar_chart(
        [referral_chart_label(r["source"]) for r in sources], [r["share"] for r in sources],
        table_shape.width, chart_height, value_labels=[_pct(r["share"], 0) for r in sources])
    _place_picture(slide, table_shape.left, region.top, table_shape.width, chart_height, png)
    _delete_named_shapes(slide, "ChartRegion", "ChartRegionLabel", "ReferralTable")
    _add_footnote(slide, RECENCY_REFERRAL_FOOTNOTE, region.left, chart_bottom,
                  Emu(int(table_shape.left) + int(table_shape.width) - int(region.left)))

    warnings = []
    if day_of_week is not None and day_of_week["uneven"]:
        warnings += _fill_named_table(slide, "DayOfWeekTable", "DAY_OF_WEEK_ROWS", [
            {"day": d["day"], "rate": _pct(d["attributed_rate"], 2)}
            for d in day_of_week["days"]
        ], ["day", "rate"])
    else:
        _delete_named_shapes(slide, "DayOfWeekHeader", "DayOfWeekTable")
    return warnings


def _fold_intent_rows(rows, keep):
    """Keep the `keep` largest named classes; fold the rest (and any
    existing Other row) into one trailing "Other pages" row, so the table
    still accounts for every visit. Shares are of visits, so they add."""
    named = [r for r in rows if r["intent"] != "other"]
    if len(rows) <= keep + 1 and len(named) <= keep:
        return rows
    shown, rest = named[:keep], [r for r in rows if r not in named[:keep]]
    visits = sum(r["_visits_raw"] for r in rest)
    share = sum(r["_share_raw"] for r in rest)
    other = {"intent": "other", "label": url_intent_label("other"), "visits": _int(visits),
             "share": f"{share * 100:.0f}%", "visit_share": f"{share * 100:.0f}%",
             "_visits_raw": visits, "_share_raw": share, "_visit_share_raw": share,
             "reach": None}
    if rest and "converted" in rest[0]:
        other["converted"] = _int(sum(int(str(r["converted"]).replace(",", "")) for r in rest))
    return shown + [other]


GOAL_PATH_HEADER = "GOAL PATH"
GOAL_PATH_COLUMNS = ("Step", "Page visits")
_LOCATION_COMPARE_MAX = 2   # location columns the table carries beside Step / Page visits


def _set_bullet_paragraphs(shape, items):
    """Replace a text box's text with one bulleted paragraph per item,
    keeping the first run's formatting (the never-`text_frame.text` rule)."""
    _set_shape_text(shape, items[0] if items else "")
    tf = shape.text_frame
    first = tf.paragraphs[0]
    for item in items[1:]:
        new_p = copy.deepcopy(first._p)
        first._p.getparent().append(new_p)
    for para, item in zip(tf.paragraphs, items):
        runs = para.runs
        if runs:
            runs[0].text = item
            for extra in runs[1:]:
                extra.text = ""
        p_pr = para._p.get_or_add_pPr()
        for child in list(p_pr):
            if child.tag in (assembly.qn("a:buChar"), assembly.qn("a:buNone"),
                             assembly.qn("a:buAutoNum")):
                p_pr.remove(child)
        p_pr.set("marL", "228600")
        p_pr.set("indent", "-228600")
        bu = p_pr.makeelement(assembly.qn("a:buChar"), {"char": "\u2022"})
        successor = next((c for c in p_pr if c.tag in (assembly.qn("a:tabLst"),
                                                        assembly.qn("a:defRPr"),
                                                        assembly.qn("a:extLst"))), None)
        if successor is not None:
            successor.addprevious(bu)
        else:
            p_pr.append(bu)
        para.space_after = assembly.Pt(6)


def _fill_url_report(slide, attribution, headline_note, narrative_override=None,
                     include_conversions=False, vertical=None, goal_keywords=None,
                     goals=None, notes=None, delivery=None, compare_locations=False,
                     narrative_bullets=None, page_overrides=None):
    """report:url_report (St. James URL redesign, 2026-10-09): ONE goal-path
    table -- each step a page purpose (location/product pages, sign-up,
    pricing & purchase, confirmation), whatever location the page belongs
    to, with the sum of its pages' attributed visitors labelled "Page
    visits" and a footnote saying so. The top-pages table is gone. Location
    columns appear only when the rep turns on "Compare locations". The
    narrative is 2-3 short bullets; the subtitle is the headline finding."""
    path = goal_path_combined(attribution, goals, notes, vertical=vertical, delivery=delivery,
                              overrides=page_overrides)
    if not path:
        raise MissingTokenError("report:url_report: no page on the site maps to a goal-path step")
    intent_table = _shape(slide, "IntentSummaryTable")
    intent_header = _header_above(slide, intent_table)
    url_table = _shape_or_none(slide, "TopUrlTable")
    if url_table is not None:
        url_header = _header_above(slide, url_table)
        _delete_named_shapes(slide, "TopUrlTable")
        if url_header is not None:
            url_header._element.getparent().remove(url_header._element)
    locations = (goal_locations(goals, notes, attribution, delivery)[:_LOCATION_COMPARE_MAX]
                 if compare_locations else [])
    if len(locations) < 2:
        locations = []
    if not locations:
        # St. James follow-ups: the combined path as horizontal bars, one
        # per step, sized to fill the left panel; the table only carries a
        # location comparison.
        if intent_header is not None:
            _set_shape_text(intent_header, GOAL_PATH_HEADER)
        bottom = _draw_goal_path_bars(slide, _shape(slide, "IntentSummaryTable"), path)
        _delete_named_shapes(slide, "IntentSummaryTable")
        footnote = _shape_or_none(slide, "UrlReachFootnote")
        if footnote is not None:
            _set_shape_text(footnote, PAGE_VISITS_FOOTNOTE)
            footnote.top = Emu(bottom + int(0.1 * 914400))
        _fill_url_narrative(slide, path, headline_note, narrative_bullets, narrative_override,
                            goals, notes)
        return []
    split = goal_path_location_split(path, locations) if locations else {}
    cols = [f"c{i}" for i in range(len(locations))]
    rows = [{"step": step["step"], "page_visits": _int(step["page_visits"]),
             **{c: _int(split[step["key"]][loc]) for c, loc in zip(cols, locations)}}
            for step in path]
    warnings = _fill_named_table(slide, "IntentSummaryTable", "INTENT_SUMMARY_ROWS", rows,
                                 ["step", "page_visits"] + cols,
                                 full_fields=["step", "page_visits", "c0", "c1"])
    table = _shape(slide, "IntentSummaryTable").table
    for cell, text in zip(table.rows[0].cells, list(GOAL_PATH_COLUMNS) + locations):
        _set_cell_text(cell, text)
    total_w = sum(int(c.width) for c in table.columns)
    shares = (0.55, 0.45) if not locations else (0.4,) + (0.6 / (1 + len(locations)),) * (
        1 + len(locations))
    for column, share in zip(table.columns, shares):
        column.width = Emu(int(total_w * share))
    # The goal path is the slide's one table now -- sized to read as such
    # rather than as a small table above a gap.
    for index, row in enumerate(table.rows):
        row.height = Emu(int(0.5 * 914400))
        for cell in row.cells:
            for para in cell.text_frame.paragraphs:
                for run in para.runs:
                    run.font.size = assembly.Pt(16 if index else 14)
    if intent_header is not None:
        _set_shape_text(intent_header, GOAL_PATH_HEADER)
    footnote = _shape_or_none(slide, "UrlReachFootnote")
    if footnote is not None:
        _set_shape_text(footnote, PAGE_VISITS_FOOTNOTE)
        table_shape = _shape(slide, "IntentSummaryTable")
        footnote.top = Emu(int(table_shape.top) + sum(int(r.height) for r in table.rows)
                           + int(0.12 * 914400))
    _fill_url_narrative(slide, path, headline_note, narrative_bullets, narrative_override,
                        goals, notes)
    return warnings


def _fill_url_narrative(slide, path, headline_note, narrative_bullets, narrative_override,
                        goals, notes):
    bullets = [b for b in (narrative_bullets or []) if str(b).strip()][:3]
    if not bullets and narrative_override:
        bullets = [narrative_override]
    if not bullets:
        bullets = goal_path_bullets(path)
    _fill_tokens(slide, {"URL_HEADLINE_NOTE": headline_note or goal_path_headline(
        path, path_noun(goals, notes)),
                         "URL_INTENT_NARRATIVE": bullets[0]})
    narrative_shape = _shape_or_none(slide, "UrlIntentNarrative")
    if narrative_shape is not None:
        _set_bullet_paragraphs(narrative_shape, bullets)


_PATH_BAR_COLOR = RGBColor(0x1F, 0x3A, 0x5F)
_PATH_TEXT_COLOR = RGBColor(0x1F, 0x29, 0x37)
_PATH_PANEL_BOTTOM = Emu(int(6.45 * 914400))   # just above the footnote line


def _path_text(slide, name, text, left, top, width, height, size, bold=False, like=None):
    box = slide.shapes.add_textbox(left, top, width, height)
    frame = box.text_frame
    frame.word_wrap = False
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    run = frame.paragraphs[0].add_run()
    run.text = text
    run.font.size = assembly.Pt(size)
    run.font.bold = bold
    run.font.color.rgb = _PATH_TEXT_COLOR
    if like is not None and like.has_text_frame and like.text_frame.paragraphs[0].runs:
        font_name = like.text_frame.paragraphs[0].runs[0].font.name
        if font_name:
            run.font.name = font_name
    box.name = name
    return box


def _draw_goal_path_bars(slide, anchor, path):
    """One horizontal bar per goal-path step inside `anchor`'s column, from
    its top down to the footnote line: the step's name above its bar, the
    page-visit count at the bar's end. Returns the bottom of the last bar
    (EMU). Bars are native shapes, so a rep can still edit them."""
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR
    inch = 914400
    left, top, width = int(anchor.left), int(anchor.top) + int(0.1 * inch), int(anchor.width)
    row_h = (int(_PATH_PANEL_BOTTOM) - top) // max(len(path), 1)
    label_h = int(min(0.34 * inch, row_h * 0.32))
    bar_h = int(min(0.55 * inch, row_h * 0.45))
    count_w = int(1.1 * inch)
    max_w = width - count_w - int(0.1 * inch)
    peak = max(step["page_visits"] for step in path) or 1
    like = _shape_or_none(slide, "UrlIntentNarrative")
    bottom = top
    for i, step in enumerate(path, 1):
        y = top + (i - 1) * row_h
        _path_text(slide, f"GoalPathLabel{i}", step["step"], Emu(left), Emu(y), Emu(width),
                   Emu(label_h), 14, like=like)
        bar_top = y + label_h + int(0.04 * inch)
        bar_w = max(int(max_w * step["page_visits"] / peak), int(0.08 * inch))
        bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Emu(left), Emu(bar_top), Emu(bar_w),
                                     Emu(bar_h))
        bar.name = f"GoalPathBar{i}"
        bar.fill.solid()
        bar.fill.fore_color.rgb = _PATH_BAR_COLOR
        bar.line.fill.background()
        bar.shadow.inherit = False
        count = _path_text(slide, f"GoalPathCount{i}", _int(step["page_visits"]),
                           Emu(left + bar_w + int(0.1 * inch)), Emu(bar_top), Emu(count_w),
                           Emu(bar_h), 18, bold=True, like=like)
        count.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        bottom = bar_top + bar_h
    return bottom


# The Analyst's own metric names (its appended deck uses the same words).
_ANALYST_MIX_HEADER = "TRAFFIC MIX"
_ANALYST_MODELS_HEADER = "TOP SOLD MODELS"
_ANALYST_MIX_COLUMNS = ("Page type", "Visits", "% of visits")
_ANALYST_MODEL_COLUMNS = ("Model", "Sold", "% of sold")
# The Analyst's own section name for its traffic mix (its deck and PDF), with
# "Browsed" for its "Shopped" -- our audience viewed; it didn't buy.
_ANALYST_URL_TITLE = "Traffic Mix: Where the Audience Browsed"
_URL_REPORT_TITLE = "Where Visitors Went"


def _filter_caveat_suffix(analyst):
    caveat = analyst_import.filter_caveat(analyst)
    return f" {caveat}" if caveat else ""


def _set_shape_text(shape, text):
    """Replace a text box's whole text while keeping its first run's
    formatting -- the same never-`text_frame.text` rule `_set_cell_text`
    follows, for a shape with more than one paragraph or run."""
    paragraphs = shape.text_frame.paragraphs
    first = paragraphs[0]
    if first.runs:
        first.runs[0].text = text
        for extra in first.runs[1:]:
            extra.text = ""
    else:
        first.add_run().text = text
    for extra_para in paragraphs[1:]:
        extra_para._p.getparent().remove(extra_para._p)


def analyst_headline_note(analyst):
    """Plain-computed subtitle: the inventory-movement claim in its approved
    shape -- vehicles our audience viewed that have since sold."""
    totals = analyst.get("totals") or {}
    viewed, sold = totals.get("vehicles_shopped"), totals.get("vehicles_sold")
    limited_to = analyst_import.filter_threshold(analyst)
    if viewed and sold and limited_to:
        # Filter mode: these totals are the N+ visit subset, never the full
        # report, so the headline says so itself.
        return (f"Of the {_int(viewed)} vehicles with {limited_to}+ campaign visits, "
                f"{_int(sold)} have since sold.")
    if viewed and sold:
        return (f"Of the {_int(viewed)} vehicles our audience viewed, {_int(sold)} have since "
                f"sold.")
    return "Where attributed visitors went on the dealer sites."


def analyst_narrative(analyst):
    """Plain-computed fallback for the Analyst version's WHAT THIS SIGNALS
    box. Inventory movement, never sales the campaign made; every dollar
    figure "estimated"."""
    totals = analyst.get("totals") or {}
    parts = []
    vdp = analyst_import.vdp_visit_share(analyst)
    if vdp:
        parts.append(f"{_pct(vdp, 0)} of attributed visits landed on vehicle detail pages: the "
                     f"campaign is driving high-intent traffic to specific vehicles.")
    ltb, sold = totals.get("look_to_book_pct"), totals.get("vehicles_sold")
    if ltb is not None and sold:
        sentence = (f"{_int(sold)} of the vehicles they viewed have since moved off the lot, a "
                    f"{ltb:.1f}% Look-to-Book")
        new, used = totals.get("look_to_book_pct_new"), totals.get("look_to_book_pct_used")
        if new is not None and used is not None:
            sentence += f" ({new:.1f}% new, {used:.1f}% used)"
        parts.append(sentence + ".")
        if totals.get("est_revenue_sold"):
            parts.append(f"Est. value sold: {_money_prose(totals['est_revenue_sold'])}.")
    return " ".join(parts)


def _fill_url_report_from_analyst(slide, analyst, headline_note, narrative_override=None):
    """report:url_report filled from the Auto-Sales Analyst facts export.
    Same slide and shapes as `_fill_url_report`, repurposed: the intent
    table becomes where attributed visits went (the Analyst's traffic mix,
    visit shares that sum to 100%), the top-pages table becomes the models
    those visitors shopped that have since sold, and the reach footnote
    becomes the Analyst's own definition of "sold". Section headers are
    found by geometry (`_header_above`) and rewritten, as are the header
    rows -- the Converted column is removed, since the Analyst carries no
    conversions. The title becomes the Analyst's own section name,
    `_ANALYST_URL_TITLE`, so the slide reads as the Analyst's Traffic Mix.
    """
    mix_rows = analyst_import.traffic_mix_rows(analyst)
    model_rows = analyst_import.top_model_rows(analyst)
    if not mix_rows:
        raise MissingTokenError("report:url_report: the Analyst file has no traffic mix")

    intent_table = _shape(slide, "IntentSummaryTable")
    url_table = _shape(slide, "TopUrlTable")
    intent_header = _header_above(slide, intent_table)
    url_header = _header_above(slide, url_table)
    row_height = intent_table.table.rows[1].height
    overflow = max(0, len(mix_rows) - _INTENT_ROWS_IN_TEMPLATE)
    if overflow:
        shift = int(row_height) * overflow
        url_table.top = Emu(int(url_table.top) + shift)
        if url_header is not None:
            url_header.top = Emu(int(url_header.top) + shift)
        model_rows = model_rows[:max(_URL_ROWS_FLOOR, _URL_ROWS_IN_TEMPLATE - overflow)]

    _fill_tokens(slide, {
        "URL_HEADLINE_NOTE": headline_note or analyst_headline_note(analyst),
        "URL_INTENT_NARRATIVE": narrative_override or analyst_narrative(analyst),
    })
    warnings = _fill_named_table(
        slide, "IntentSummaryTable", "INTENT_SUMMARY_ROWS",
        [{"label": r["label"], "visits": _int(r["visits"]), "share": _pct(r["share"], 0)}
         for r in mix_rows],
        ["label", "visits", "share"], full_fields=["label", "visits", "share", "converted"])
    if model_rows:
        warnings += _fill_named_table(
            slide, "TopUrlTable", "TOP_URL_ROWS",
            [{"label": r["label"], "count": _int(r["count"]),
              "share": _pct(r["share"], 0) if r["share"] is not None else ""}
             for r in model_rows],
            ["label", "count", "share"], full_fields=["label", "count", "share", "converted"])
    else:
        _delete_named_shapes(slide, "TopUrlTable")
        if url_header is not None:
            url_header._element.getparent().remove(url_header._element)
            url_header = None

    for table_shape, columns in ((intent_table, _ANALYST_MIX_COLUMNS),
                                 (url_table, _ANALYST_MODEL_COLUMNS)):
        if table_shape._element.getparent() is None:
            continue
        for cell, text in zip(table_shape.table.rows[0].cells, columns):
            _set_cell_text(cell, text)
    if intent_header is not None:
        _set_shape_text(intent_header, _ANALYST_MIX_HEADER)
    if url_header is not None:
        _set_shape_text(url_header, _ANALYST_MODELS_HEADER)
    for shape in slide.shapes:
        if shape.has_text_frame and shape.text_frame.text.strip() == _URL_REPORT_TITLE:
            _set_shape_text(shape, _ANALYST_URL_TITLE)

    footnote = _shape_or_none(slide, "UrlReachFootnote")
    if footnote is not None:
        period = _date_range_label(date.fromisoformat(analyst["period_start"]),
                                   date.fromisoformat(analyst["period_end"]))
        _set_shape_text(footnote, (
            f"Source: Auto-Sales Analyst, {period}. Sold = vehicles our attributed audience "
            f"viewed that have since left the dealer's live inventory -- inventory movement, "
            f"not purchases by our visitors."))
    return warnings


# ---------------------------------------------------------------------------
# Native Auto-Sales Analyst slides (REPORT_MASTER_v0_15+): report:analyst_
# inventory / analyst_watchlist / analyst_group, notes-marked `analyst_set:
# true`. Spec: ATTRIBUTION_REPORT_PLAN.md "Handoff to Matt: native Analyst
# slides". Same influence framing as everywhere else: viewed vehicles that
# have since sold, never sales the campaign made; dollar figures estimated.
# ---------------------------------------------------------------------------

ANALYST_SET_KEYS = ("report:analyst_inventory", "report:analyst_high_engagement",
                    "report:analyst_watchlist", "report:analyst_group")
_ANALYST_ROW1_TILES = ("AnalystRevenueTile", "AnalystUnitsTile", "AnalystPipelineTile")
_ANALYST_ROW2_TILES = ("AnalystLtbTile", "AnalystLtbNewTile", "AnalystLtbUsedTile")
_ANALYST_HE_TILES = ("AnalystHeSoldTile", "AnalystHeValueTile", "AnalystHeShareTile")
_ANALYST_MODEL_ROWS_CAP = 6
_ANALYST_WATCHLIST_ROWS_CAP = 10


def _is_analyst_set(slide):
    if not slide.has_notes_slide:
        return False
    return any(line.strip().lower() == "analyst_set: true"
               for line in slide.notes_slide.notes_text_frame.text.splitlines())


def analyst_slides_apply(analyst, cross):
    """{key: bool} -- which native Analyst slides this report keeps."""
    usable = bool(analyst) and not analyst_import.unusable_reason(analyst)
    cross = cross or {}
    return {
        "report:analyst_inventory": usable,
        # v0_16+: highlight-mode files with 3+ high-engagement sales only.
        "report:analyst_high_engagement": (usable
                                           and analyst_import.high_engagement(analyst) is not None),
        "report:analyst_watchlist": usable and bool(cross.get("missed_opportunities")),
        "report:analyst_group": (usable and bool(analyst.get("is_group"))
                                 and len(cross.get("stores") or []) >= 2),
    }


def _ltb(value):
    return f"{value:.1f}%" if value is not None else None


def analyst_period_label(analyst):
    return _date_range_label(date.fromisoformat(analyst["period_start"]),
                             date.fromisoformat(analyst["period_end"]))


def _scan_label(analyst):
    scanned = analyst_import._as_date(analyst.get("inventory_scanned_at"))
    return f"{scanned.strftime('%b')} {scanned.day}, {scanned.year}" if scanned else None


def analyst_inventory_narrative(analyst, cross):
    """Plain-computed fallback for AnalystInventoryNarrative. The new-vs-used
    finding leads when the gap is material."""
    totals = analyst.get("totals") or {}
    parts = []
    nu = (cross or {}).get("new_vs_used") or {}
    if nu.get("look_to_book_gap_material"):
        higher = nu["higher_rate_side"]
        lower = "new" if higher == "used" else "used"
        parts.append(f"{higher.capitalize()} vehicles sold at a higher rate: "
                     f"{_ltb(nu[f'look_to_book_pct_{higher}'])} Look-to-Book vs. "
                     f"{_ltb(nu[f'look_to_book_pct_{lower}'])} for {lower}.")
    models = (cross or {}).get("models_viewed_vs_sold") or []
    if models:
        top = models[0]
        parts.append(f"The {top['model']} was the most-viewed model: {_int(top['viewed'])} "
                     f"viewed, {_int(top['sold_since'])} since sold.")
    if not parts and totals.get("look_to_book_pct") is not None:
        parts.append(f"{_ltb(totals['look_to_book_pct'])} of the vehicles our audience viewed "
                     f"have since sold.")
    return " ".join(parts)


def _fill_analyst_inventory(slide, analyst, cross, narrative_override=None):
    totals = analyst.get("totals") or {}
    sold = totals.get("vehicles_sold")
    values = {
        "ANALYST_INVENTORY_HEADLINE": analyst_headline_note(analyst),
        "ANALYST_UNITS_SOLD": _int(sold) if sold is not None else None,
        "ANALYST_REVENUE_SOLD": (_money(totals["est_revenue_sold"])
                                 if totals.get("est_revenue_sold") is not None else None),
        "ANALYST_PIPELINE_VALUE": (_money(totals["est_pipeline_value"])
                                   if totals.get("est_pipeline_value") is not None else None),
        "ANALYST_LTB": _ltb(totals.get("look_to_book_pct")),
        "ANALYST_LTB_NEW": _ltb(totals.get("look_to_book_pct_new")),
        "ANALYST_LTB_USED": _ltb(totals.get("look_to_book_pct_used")),
        "ANALYST_INVENTORY_NARRATIVE": narrative_override or analyst_inventory_narrative(analyst, cross),
        "ANALYST_FOOTNOTE": (
            f"Source: Auto-Sales Analyst, {analyst_period_label(analyst)}"
            + (f", dealer sites checked {_scan_label(analyst)}" if _scan_label(analyst) else "")
            + ". Viewed vehicles sold = vehicles our attributed audience viewed that have since "
              "left the dealer's live inventory -- inventory movement, not purchases by our "
              "visitors. Look-to-Book = viewed vehicles sold / vehicles viewed. Dollar figures "
              "are MSRP-based estimates; Est. total value viewed includes the vehicles sold."),
        # Filter mode's caveat rides here, in the header band, where it can't
        # be missed (and the footnote has no room left for it).
        "ANALYST_INVENTORY_NOTE": analyst_inventory_note(analyst),
    }
    if values["ANALYST_INVENTORY_NOTE"] is None:
        _delete_named_shapes(slide, "AnalystInventoryNote")
    tile_tokens = {"AnalystRevenueTile": "ANALYST_REVENUE_SOLD", "AnalystUnitsTile": "ANALYST_UNITS_SOLD",
                   "AnalystPipelineTile": "ANALYST_PIPELINE_VALUE", "AnalystLtbTile": "ANALYST_LTB",
                   "AnalystLtbNewTile": "ANALYST_LTB_NEW", "AnalystLtbUsedTile": "ANALYST_LTB_USED"}
    blank = {tile for tile, token in tile_tokens.items() if values[token] is None}
    _reflow_tile_row(slide, blank & set(_ANALYST_ROW1_TILES), tile_names=_ANALYST_ROW1_TILES)
    _reflow_tile_row(slide, blank & set(_ANALYST_ROW2_TILES), tile_names=_ANALYST_ROW2_TILES)
    _fill_tokens(slide, {k: v for k, v in values.items() if v is not None})
    # The narrative box is ~1.3in tall; a long draft overran the footnote
    # and logo on a real Ted Britt render, so it's measured and shrunk.
    _fit_wrapped(_shape_or_none(slide, "AnalystInventoryNarrative"), slide)

    warnings = []
    models = (cross.get("models_viewed_vs_sold") or [])[:_ANALYST_MODEL_ROWS_CAP]
    if models:
        warnings += _fill_named_table(slide, "AnalystModelsTable", "ANALYST_MODEL_ROWS", [
            {"model": m["model"], "viewed": _int(m["viewed"]), "sold": _int(m["sold_since"]),
             "ltb": _ltb(m["look_to_book_pct"])} for m in models],
            ["model", "viewed", "sold", "ltb"])
    else:
        _delete_named_shapes(slide, "AnalystModelsHeader", "AnalystModelsTable")
    tiers = cross.get("price_tiers") or []
    if tiers:
        has_viewed = any(t.get("share_of_viewed") is not None for t in tiers)
        fields = ["tier", "sold", "share_sold"] + (["share_viewed"] if has_viewed else [])
        warnings += _fill_named_table(slide, "AnalystTierTable", "ANALYST_TIER_ROWS", [
            {"tier": t["tier"], "sold": _int(t["sold"]),
             "share_sold": _pct(t["share_of_sold"], 0) if t["share_of_sold"] is not None else "--",
             "share_viewed": (_pct(t["share_of_viewed"], 0)
                              if t.get("share_of_viewed") is not None else "--")}
            for t in tiers], fields, full_fields=["tier", "sold", "share_sold", "share_viewed"])
        # v0_15's own header said "Units sold"; the Analyst's metric is
        # Viewed Vehicles Sold, and this column already sits under that tile.
        header = _shape(slide, "AnalystTierTable").table.rows[0].cells
        if len(header) > 1 and header[1].text.strip().lower() == "units sold":
            _set_cell_text(header[1], "Sold")
    else:
        _delete_named_shapes(slide, "AnalystTierHeader", "AnalystTierTable")
    return warnings


def analyst_inventory_note(analyst):
    """The Executive Summary's accent line under the headline: the
    high-engagement callout (highlight mode), the filter caveat (filter
    mode), or None -- a file from before the filter shows neither. Counts
    and value only; any Look-to-Book comparison lives on the High-Engagement
    slide, under comparison_holds."""
    he = analyst_import.high_engagement(analyst)
    if he is not None:
        n = analyst_import.high_engagement_threshold(analyst, he)
        sold = (analyst.get("totals") or {}).get("vehicles_sold")
        text = (f"{_int(he['sold'])} of the {_int(sold)} viewed vehicles sold drew {n}+ "
                f"campaign visits" if sold else
                f"{_int(he['sold'])} viewed vehicles sold drew {n}+ campaign visits")
        if he.get("est_value_sold") is not None:
            text += f", representing an est. {_money_prose(he['est_value_sold'])} in value sold"
        return text + "."
    return analyst_import.filter_caveat(analyst)


def _price_phrase(label):
    """"Core ($30k-$60k)" -> "priced $30k–$60k"; "Budget (<$30k)" -> "priced
    under $30k"; "Premium ($60k+)" -> "priced $60k and up"."""
    match = re.search(r"\(([^)]*)\)", str(label or ""))
    inner = (match.group(1) if match else str(label or "")).strip()
    if inner.startswith("<"):
        return f"priced under {inner[1:].strip()}"
    if inner.endswith("+"):
        return f"priced {inner[:-1].strip()} and up"
    if "-" in inner:
        low, high = (part.strip() for part in inner.split("-", 1))
        return f"priced {low}–{high}"
    return f"in the {label} tier"


def analyst_high_engagement_narrative(analyst, he):
    """The High-Engagement slide's reading, computed (never drafted). A
    Look-to-Book comparison appears ONLY when the Analyst's comparison_holds
    is true, worded as a higher rate -- Look-to-Book is a share sold, not a
    time measure -- and like-for-like within New or Used when one condition
    holds most of the sales. Otherwise the slide reports its mix alone."""
    n = analyst_import.high_engagement_threshold(analyst, he)
    sold = he.get("sold") or 0
    parts = []
    dominant = analyst_import.dominant_condition(he)
    if analyst_import.comparison_holds(he):
        if (dominant and dominant.get("look_to_book_pct") is not None
                and dominant.get("below_look_to_book_pct") is not None):
            condition = str(dominant.get("condition", "")).lower()
            parts.append(f"Among {condition} vehicles, those with {n}+ campaign visits sold at a "
                         f"higher rate: {_ltb(dominant['look_to_book_pct'])} Look-to-Book vs. "
                         f"{_ltb(dominant['below_look_to_book_pct'])} for those with fewer.")
        else:
            below = he.get("below_threshold") or {}
            parts.append(f"Vehicles with {n}+ campaign visits sold at a higher rate: "
                         f"{_ltb(he.get('look_to_book_pct'))} Look-to-Book vs. "
                         f"{_ltb(below.get('look_to_book_pct'))} for vehicles with fewer.")
    mix = []
    rows = [r for r in he.get("by_condition") or [] if isinstance(r.get("sold"), (int, float))]
    if sold and rows:
        top = max(rows, key=lambda r: r["sold"])
        mix.append(f"{_pct(top['sold'] / sold, 0)} of high-engagement sales were "
                   f"{str(top.get('condition', '')).lower()} vehicles")
    tiers = [t for t in he.get("sold_by_price_tier") or [] if isinstance(t.get("count"), (int, float))]
    if sold and tiers:
        top = max(tiers, key=lambda t: t["count"])
        share = _pct(top["count"] / sold, 0)
        mix.append(f"{share} were {_price_phrase(top.get('label'))}" if mix else
                   f"{share} of high-engagement sales were {_price_phrase(top.get('label'))}")
    if mix:
        parts.append(", and ".join(mix) + ".")
    return " ".join(parts)


def _fill_analyst_high_engagement(slide, analyst):
    """report:analyst_high_engagement (v0_16+): the N+ campaign-visit subset
    of the viewed vehicles sold. `analyst_slides_apply` has already dropped
    this slide unless `analyst_import.high_engagement` returns a block."""
    he = analyst_import.high_engagement(analyst)
    n = analyst_import.high_engagement_threshold(analyst, he)
    sold = (analyst.get("totals") or {}).get("vehicles_sold")
    holds = analyst_import.comparison_holds(he)
    scan = _scan_label(analyst)
    values = {
        "ANALYST_HE_THRESHOLD": str(n),
        "ANALYST_HE_HEADLINE": (
            f"Of the {_int(sold)} viewed vehicles sold, {_int(he['sold'])} drew {n}+ campaign "
            f"visits, where our audience engaged most deeply." if sold else
            f"{_int(he['sold'])} viewed vehicles sold drew {n}+ campaign visits, where our "
            f"audience engaged most deeply."),
        "ANALYST_HE_SOLD": _int(he["sold"]),
        "ANALYST_HE_VALUE": (_money(he["est_value_sold"])
                             if he.get("est_value_sold") is not None else None),
        "ANALYST_HE_SHARE": (f"{he['share_of_sold_pct']:.1f}%"
                             if he.get("share_of_sold_pct") is not None else None),
        "ANALYST_HE_NARRATIVE": analyst_high_engagement_narrative(analyst, he),
        "ANALYST_HE_FOOTNOTE": (
            f"High-Engagement Sales = viewed vehicles sold that drew {n}+ unique visits from the "
            f"campaign audience; a conservative subset of Viewed Vehicles Sold. Every other "
            f"Analyst figure in this report includes all viewed vehicles. Source: Auto-Sales "
            f"Analyst, {analyst_period_label(analyst)}"
            + (f", dealer sites checked {scan}" if scan else "")
            + ". Values are MSRP-based estimates."
            + (" Look-to-Book = viewed vehicles sold / vehicles viewed." if holds else "")),
    }
    tile_tokens = {"AnalystHeSoldTile": "ANALYST_HE_SOLD", "AnalystHeValueTile": "ANALYST_HE_VALUE",
                   "AnalystHeShareTile": "ANALYST_HE_SHARE"}
    blank = {tile for tile, token in tile_tokens.items() if values[token] is None}
    _reflow_tile_row(slide, blank, tile_names=_ANALYST_HE_TILES)
    _fill_tokens(slide, {k: v for k, v in values.items() if v is not None})
    _fit_wrapped(_shape_or_none(slide, "AnalystHeNarrative"), slide)

    warnings = []
    conditions = [r for r in he.get("by_condition") or [] if r.get("condition")]
    if conditions:
        fields = ["condition", "viewed", "sold"] + (["ltb", "below_ltb"] if holds else [])
        warnings += _fill_named_table(slide, "AnalystHeConditionTable", "ANALYST_HE_CONDITION_ROWS", [
            {"condition": str(r["condition"]).capitalize(),
             "viewed": _int(r["viewed"]) if r.get("viewed") is not None else "--",
             "sold": _int(r["sold"]) if r.get("sold") is not None else "--",
             "ltb": _ltb(r.get("look_to_book_pct")) or "--",
             "below_ltb": _ltb(r.get("below_look_to_book_pct")) or "--"}
            for r in conditions], fields,
            full_fields=["condition", "viewed", "sold", "ltb", "below_ltb"])
        if holds:
            header = _shape(slide, "AnalystHeConditionTable").table.rows[0].cells
            _set_cell_text(header[3], f"Look-to-Book, {n}+ visits")
            _set_cell_text(header[4], f"Look-to-Book, under {n}")
    else:
        _delete_named_shapes(slide, "AnalystHeConditionHeader", "AnalystHeConditionTable")
    tiers = [t for t in he.get("sold_by_price_tier") or [] if isinstance(t.get("count"), (int, float))]
    if tiers and he.get("sold"):
        warnings += _fill_named_table(slide, "AnalystHeTierTable", "ANALYST_HE_TIER_ROWS", [
            {"tier": t.get("label") or t.get("tier") or "", "sold": _int(t["count"]),
             "share": _pct(t["count"] / he["sold"], 0)}
            for t in sorted(tiers, key=lambda t: t["count"], reverse=True)],
            ["tier", "sold", "share"])
    else:
        _delete_named_shapes(slide, "AnalystHeTierHeader", "AnalystHeTierTable")
    return warnings


def analyst_watchlist_narrative(cross):
    """The Watch List's own slide text: interest that hasn't sold yet, with at
    most a light suggestion -- never a directive to the dealer (auto group
    review, 2026-11: the Watch List is context, not a finding)."""
    missed = (cross.get("missed_opportunities") or [])[:2]
    named = [f"the {m['vehicle']} ({_int(m['visits'])})" if m.get("visits") is not None
             else f"the {m['vehicle']}" for m in missed]
    lead = (f"These vehicles drew strong campaign traffic and are still listed, including "
            f"{_join_words(named)}." if named
            else "These vehicles drew strong campaign traffic and are still listed.")
    return (lead + " A quick check of each listing (photos, price, a clear call to action) can "
            "help turn that interest into a visit to the store.")


_COUNT_WORDS = ("Zero", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine",
                "Ten", "Eleven", "Twelve")


def _count_word(n):
    return _COUNT_WORDS[n] if 0 <= n < len(_COUNT_WORDS) else _int(n)


def _fill_analyst_watchlist(slide, analyst, cross, narrative_override=None):
    missed = (cross.get("missed_opportunities") or [])[:_ANALYST_WATCHLIST_ROWS_CAP]
    count = len(missed)
    scan = _scan_label(analyst)
    _fill_tokens(slide, {
        "ANALYST_WATCHLIST_HEADLINE": (
            f"{_count_word(count)} vehicle{'s' if count != 1 else ''} still listed that drew strong "
            f"campaign interest, worth a quick look."),
        "ANALYST_WATCHLIST_NARRATIVE": narrative_override or analyst_watchlist_narrative(cross),
        "ANALYST_WATCHLIST_FOOTNOTE": (
            "Active vehicles with above-average campaign traffic that haven't sold"
            + (f", as of {scan}" if scan else "") + ". Visits are attributed campaign visits; "
            "prices are MSRP-based estimates." + _filter_caveat_suffix(analyst)),
    })
    _fit_wrapped(_shape_or_none(slide, "AnalystWatchlistNarrative"), slide)
    has_price = any(m.get("est_value") is not None for m in missed)
    fields = ["vehicle", "type", "visits"] + (["price"] if has_price else [])
    return _fill_named_table(slide, "AnalystWatchlistTable", "ANALYST_WATCHLIST_ROWS", [
        {"vehicle": m["vehicle"], "type": (m.get("new_or_used") or "--").capitalize(),
         "visits": _int(m["visits"]) if m.get("visits") is not None else "--",
         "price": _money(m["est_value"]) if m.get("est_value") is not None else "--"}
        for m in missed], fields, full_fields=["vehicle", "type", "visits", "price"])


def client_store_rows(cross, client_stores):
    """The scoreboard rows for the client's own store(s), by DOMAIN."""
    domains = set(client_stores or [])
    return [st for st in cross.get("stores") or [] if st.get("domain") in domains]


def group_site_note(cross):
    return group_sites_note(cross.get("stores"))


def analyst_group_narrative(cross, client_stores=None):
    """The client store's own figures first (auto group review, 2026-11: per-store
    figures wherever group totals appear), or, without a client store, how
    the stores compared. The group-site note is the footnote's."""
    mine = client_store_rows(cross, client_stores)
    gap = cross.get("store_gap")
    if mine:
        st = mine[0]
        parts = [f"{prose_store_name(st['store'])}: {_int(st['vehicles_sold_since'])} of "
                 f"{_int(st['vehicles_viewed'])} viewed vehicles sold"
                 + (f" (est. {_money_prose(st['est_value_sold'])})"
                    if st.get("est_value_sold") is not None else "")
                 + f"{_store_condition_clause(st)}."]
        if gap and gap["material"]:
            parts.append(f"Across the group, {gap['strongest']} led at "
                         f"{_ltb(gap['strongest_pct'])} Look-to-Book and {gap['weakest']} "
                         f"trailed at {_ltb(gap['weakest_pct'])}.")
        # The group-site note sits in the slide's footnote, once.
        return " ".join(parts)
    gap = cross.get("store_gap")
    if not gap:
        return ""
    if gap["material"]:
        return (f"{gap['strongest']} moved the most of what our audience viewed, at "
                f"{_ltb(gap['strongest_pct'])} Look-to-Book; {gap['weakest']} trailed at "
                f"{_ltb(gap['weakest_pct'])}.")
    return (f"Look-to-Book was similar across the group's stores, from "
            f"{_ltb(gap['weakest_pct'])} to {_ltb(gap['strongest_pct'])}.")


def _fill_analyst_group(slide, analyst, cross, client_stores=None, narrative_override=None,
                        client_name=None):
    """`client_stores` are DOMAINS (rep-confirmed) -- a store's identity;
    site_id/by_site keys are name slugs that change on a rename. None means
    no rep answer yet: the client-name guess stands in. The "Client" tag
    goes on the report's own store, never the group site its name shares
    a word with."""
    stores = cross.get("stores") or []
    if client_stores is None:
        client_stores = guess_client_stores(analyst, client_name)
    client_domains = set(client_stores or [])
    mine = client_store_rows(cross, client_stores)
    names = {s.get("site_id"): analyst_import.store_label(s) for s in analyst.get("sites") or []}
    left_out = [names.get(site_id) or site_id
                for site_id, s in (analyst.get("by_site") or {}).items()
                if not analyst_import.store_has_vehicle_data(analyst, site_id, s)]
    gap = cross.get("store_gap") or {}
    _fill_tokens(slide, {
        "ANALYST_GROUP_HEADLINE": (
            f"{prose_store_name(mine[0]['store'])} sold {_int(mine[0]['vehicles_sold_since'])} of the "
            f"{_int(mine[0]['vehicles_viewed'])} vehicles our audience viewed on its site"
            + (", at a similar rate to the group." if gap and not gap.get("material") else ".")
            if mine else
            f"Look-to-Book ranged from {_ltb(gap.get('weakest_pct'))} to "
            f"{_ltb(gap.get('strongest_pct'))} across the group's {len(stores)} stores."
            if gap else "How each store moved the inventory our audience viewed."),
        "ANALYST_GROUP_NARRATIVE": narrative_override or analyst_group_narrative(cross, client_stores),
        "ANALYST_GROUP_FOOTNOTE": (
            "Look-to-Book = viewed vehicles sold / vehicles viewed, per store. Values are "
            "MSRP-based estimates."
            + (f" {group_site_note(cross)}" if group_site_note(cross) else "")
            + (f" Not shown (campaign traffic, no vehicle pages): {', '.join(left_out)}."
               if left_out else "")
            + _filter_caveat_suffix(analyst)),
    })
    _fit_wrapped(_shape_or_none(slide, "AnalystGroupNarrative"), slide)
    return _fill_named_table(slide, "AnalystGroupTable", "ANALYST_GROUP_ROWS", [
        {"store": s["store"], "traffic": _int(s["visits"]) if s.get("visits") is not None else "--",
         "viewed": _int(s["vehicles_viewed"]), "sold": _int(s["vehicles_sold_since"]),
         "ltb": _ltb(s["look_to_book_pct"]),
         "value": _money(s["est_value_sold"]) if s.get("est_value_sold") is not None else "--",
         "marker": "Client" if s.get("domain") in client_domains else ""}
        for s in stores], ["store", "traffic", "viewed", "sold", "ltb", "value", "marker"])


def guess_client_stores(analyst, client_name):
    """DOMAINS of the stores the client's own name points at -- a pre-guess
    the rep confirms, never a final answer. See
    `analyst_import.client_store_domains`."""
    return analyst_import.client_store_domains(analyst, client_name)


def dma_zcta_coverage_warnings(zips):
    """Dev-facing, run at UPLOAD time (2026-09-12 follow-up to the West
    Virginia find) -- the same DMA -> states technique that found WV
    missing, moved earlier so a coverage gap is a warning at upload, not
    26 centroid dots discovered on a client's map at Generate.

    `zips` (an export's own real zip codes, e.g. `attribution.by_zip`'s
    labels) resolve to their DMA(s) via `geo_resolver.zips_to_markets`.
    For each DMA actually present, EVERY state its own counties span
    (`market_lookup.states_for_market` -- not just the states THESE
    particular zips happen to touch) must already have a built ZCTA file,
    or a later zip from the same DMA repeats the identical silent gap.
    Degrades to an empty list, never raises, when the market lookup isn't
    installed -- this is a diagnostic, not a gate on anything.
    """
    if not geo_resolver.market_lookup_available():
        return []
    resolution = geo_resolver.zips_to_markets([str(z) for z in (zips or []) if z])
    warnings = []
    for market_key in sorted(resolution.resolved):
        states = market_lookup.states_for_market(market_key)
        missing = sorted(s for s in states
                         if not (targeting_map.ZCTA_DIR / f"zcta_{s}.json.gz").exists())
        if missing:
            name = market_lookup.market_name(market_key) or market_key
            warnings.append(
                f"{name} reaches {', '.join(missing)}, which "
                f"{'has' if len(missing) == 1 else 'have'} no ZCTA boundary file built -- "
                f"run build_zcta_boundaries.py --add {' '.join(missing)}.")
    return warnings


ZIP_SUBTITLE_QUALIFIED = ("ZIP codes above the campaign's attributed rate with at least 1% of "
                          "impressions, most attributed impressions first.")
ZIP_SUBTITLE_UNQUALIFIED = ("No ZIP code ran above the campaign's attributed rate on at least 1% "
                            "of impressions, so the highest-volume ZIP codes are shown instead.")
# The map frames on the ZIP codes that carry the campaign: one with under
# this share of the ZIP impressions is drawn where it falls in frame, with
# no shading, and never stretches the map (bank wrap-up review, 2026-12-17).
ZIP_MAP_MIN_SHARE = 0.0025


def zip_map_layers(attribution):
    """({zip: attributed rate} to shade, [zip] to outline only): the ZIP
    codes with at least `ZIP_MAP_MIN_SHARE` of the ZIP impressions are
    shaded and frame the map; the rest are outlined."""
    rows = [r for r in (attribution.by_zip or []) if r.delivered_impressions > 0]
    total = sum(r.delivered_impressions for r in rows)
    shaded = {r.label: r.attributed_rate for r in rows
              if total and r.delivered_impressions / total >= ZIP_MAP_MIN_SHARE}
    if not shaded:
        return {r.label: r.attributed_rate for r in rows}, []
    return shaded, [r.label for r in rows if r.label not in shaded]
ZIP_MAP_HEADER = "ATTRIBUTED RATE BY ZIP — HEAT MAP"


def zip_table_sentence(attribution, rows):
    """The ZIP table in one sentence: what share of the impressions its ZIP
    codes received and what share of the attributed impressions they
    produced, both across the ZIP codes on the slides."""
    by = {r.label: r for r in attribution.by_zip or []}
    members = [by[r["zip"]] for r in rows if r["zip"] in by]
    delivered = sum(r.delivered_impressions for r in attribution.by_zip or [])
    attributed = sum(r.attributed_impressions for r in attribution.by_zip or [])
    if not members or not delivered or not attributed:
        return ""
    n = len(members)
    lead = rows[0]
    return (f"{'This ZIP code' if n == 1 else f'These {n} ZIP codes'} received "
            f"{_pct(sum(r.delivered_impressions for r in members) / delivered, 0)} of impressions "
            f"and produced {_pct(sum(r.attributed_impressions for r in members) / attributed, 0)} "
            f"of attributed impressions, led by {lead['zip']} ({lead['area']}).")


def zip_plan_sentence(plan):
    """"17 ZIP codes produced 76% of the response on 59% of delivery." --
    the ZIP plan's Group A, the one group line a deck with a plan carries."""
    a = plan["a"]
    return (f"{a['count']} ZIP codes produced {_pct(a['response_share'], 0)} of the response "
            f"on {_pct(a['delivery_share'], 0)} of delivery.")


def _fill_zip_analysis(slide, attribution, headline_note, narrative_override=None, targeted_zips=None,
                       zip_plan=None):
    """St. James review, 2026-10-09: the table and its subtitle can't
    disagree -- the table holds only zips at 1.2x the average or better on
    real volume, by multiple (`zip_slide_rows`), and the subtitle is
    Python's own sentence describing exactly that set (a drafted headline
    note is not used here). The map's title names the metric its legend
    shades by: attributed RATE."""
    rows, dropped_zips, qualified = zip_slide_rows(attribution)
    if not rows:
        raise MissingTokenError("report:zip_analysis: the export has no zip-code breakdown")
    if qualified:
        narrative = zip_table_sentence(attribution, rows)
    else:
        narrative = ("No ZIP code combined an above-average attributed rate with "
                     "meaningful delivery volume; the table shows the highest-volume "
                     "zip codes instead.")
    _fill_tokens(slide, {
        "ZIP_HEADLINE_NOTE": ZIP_SUBTITLE_QUALIFIED if qualified else ZIP_SUBTITLE_UNQUALIFIED,
        "ZIP_NARRATIVE": narrative_override or narrative,
    })
    map_header = _header_above(slide, _shape(slide, "MapRegion"))
    if map_header is not None:
        _set_shape_text(map_header, ZIP_MAP_HEADER)
    warnings = _fill_named_table(slide, "TopZipTable", "TOP_ZIP_ROWS", rows,
                                ["zip", "area", "share", "rate", "multiple"])
    # The ZIP-group line (St. James round 2), right under the table when it
    # fits above the narrative; folded into the narrative otherwise.
    group_text = zip_group_summary_text(zip_group_summary(attribution))
    if zip_plan is not None:
        # One set of groups in the deck: the plan's (the next slide).
        group_text = zip_plan_sentence(zip_plan)
    if group_text:
        table_shape = _shape(slide, "TopZipTable")
        bottom = int(table_shape.top) + sum(int(r.height) for r in table_shape.table.rows)
        narrative_shape = _shape_or_none(slide, "ZipNarrative")
        limit = int(narrative_shape.top) if narrative_shape is not None else int(6.0 * 914400)
        top = bottom + int(0.08 * 914400)
        if top + int(0.45 * 914400) <= limit:
            _add_footnote(slide, group_text, table_shape.left, Emu(top), table_shape.width,
                          height=Emu(int(0.45 * 914400)), name="ZipGroupSummary", size=11)
        elif narrative_shape is not None:
            _set_shape_text(narrative_shape, f"{narrative_shape.text_frame.text} {group_text}")
    if dropped_zips:
        # Dev-facing (2026-09-13 Ashburn/20149 ruling): a client never sees
        # "20149 | | 0.4%" -- the row is dropped from the table entirely,
        # but a rep/dev still needs to know it happened and which zip(s),
        # same "never silent" discipline as the map's own missing-polygon
        # warning just below.
        warnings.append(
            f"{len(dropped_zips)} zip code(s) qualified for the zip table but had no "
            f"resolvable area (no county on file, and no market/state agreement among "
            f"other zips sharing their prefix either) and were dropped rather than "
            f"shown with a blank Area cell: {', '.join(sorted(dropped_zips))}.")
    region = _shape(slide, "MapRegion")
    label_shape = _shape(slide, "MapRegionLabel")
    # Attributed RATE is the weight, not impressions: the slide's question
    # is where the campaign worked hardest, not where it delivered most --
    # the same distinction the table's own ranking rule draws.
    shaded, outlined = zip_map_layers(attribution)
    png, missing_polygons = report_charts.render_zip_map(
        shaded, region.width, region.height, targeted_zips=targeted_zips, plain_zips=outlined)
    _place_image(slide, region, label_shape, png)
    if missing_polygons:
        # Reported, never silent -- same discipline as the Shopify pixel
        # drop on the URL slide. Most of these draw as centroid dots
        # rather than shaded areas; a zip with no point at all (2026-09-13
        # Ashburn/20149 find -- a real, deliverable PO-box-only zip has no
        # ZCTA and so no coordinate either) can't be drawn at all and is
        # omitted from the map entirely -- named here either way, so a
        # WHOLE STATE missing its ZCTA file (`build_zcta_boundaries.py
        # --add <ST>`) is visible as a big number rather than looking like
        # a slightly sparse map, and a genuinely unplaceable zip doesn't
        # just vanish with nothing to show for it.
        warnings.append(
            f"{len(missing_polygons)} zip code(s) have no ZCTA boundary -- most render "
            f"as points rather than shaded areas, and any with no resolvable location "
            f"at all are omitted from the map entirely "
            f"(e.g. {', '.join(sorted(missing_polygons)[:4])}). PO-box-only zips and "
            f"retired ZCTAs are expected; a large count usually means a state hasn't "
            f"been built -- see build_zcta_boundaries.py --add.")
    return warnings


def _ott_screen_stat(by_screen):
    if not by_screen:
        return "--"
    total = sum(clicks for _screen, clicks in by_screen)
    if not total:
        return "--"
    top_screen, top_clicks = max(by_screen, key=lambda pair: pair[1])
    return (f"{top_screen} led with {_int(top_clicks)} of {_int(total)} total clicks "
           f"({_pct(top_clicks / total, 0)}).")


def _ott_unit_label(ad_size, label):
    """"Video Video" bug, item 5 (2026-09-22 review): `_AD_SIZE_LABELS`
    only maps known DISPLAY pixel dimensions ("320x50" -> "mobile banner")
    -- a non-pixel unit like "Video" has no entry, so `label` falls back to
    the bare `ad_size` string itself, and the caller's own
    `f"{ad_size} {label}"` then reads the SAME word twice. Deduped here
    rather than in `_AD_SIZE_LABELS`, since the underlying bug is generic
    (any future unmapped unit would hit it the same way), not specific to
    "Video"."""
    if str(ad_size).strip().lower() == str(label).strip().lower():
        return str(ad_size).strip()
    return f"{ad_size} {label}"


def _fill_ott_retargeting(slide, ott, narrative_override=None, client_name=None, weeks=None,
                          banner_sets=None, step=None):
    """report:ott_retargeting (v0_6) -- present only when an OTT
    retargeting export was uploaded; the caller decides that via
    `build_report_deck`'s `ott` parameter, never the delivery-file
    presence check every other conditional slide in this module uses --
    per Matt, this slide is explicitly NOT part of the delivery set.

    The creative table and its header are deleted together, with
    AdSizeHeader/AdSizeTable shifted up by the exact freed height (read
    from the template, not assumed), whenever there's only one creative
    CONCEPT to show -- the same "shift the block below up to close the
    gap" idea `_fill_url_report`'s intent-table overflow uses, run in the
    opposite direction (closing a gap instead of opening one).

    `client_name` cleans each creative concept's own display name
    (`clean_creative_name`), item 5.

    **BlendedHeader/BlendedStat are now ALWAYS deleted (item 5, 2026-09-22
    review, Matt's own call) -- the blended CTV+display figure is disabled
    pending a real fix, not merely hidden when absent.** `_ott_blended_stat`
    is gone; nothing here computes or fills it any more. The tile label
    itself reads "Retargeting impressions," not "Display impressions" --
    the largest real unit on a real export is video, not display, so the
    OLD static label was already wrong; fixed directly in the template
    (see the v0_14 migration), not here.
    """
    # E2 (wrap-up bank review, 2026-11-30): the creatives grouped into banner
    # sets (campaign + version), the weekly click-through on the right.
    weekly = [w for w in (weeks or []) if w.get("ctr") is not None]
    sets = banner_sets if banner_sets is not None else report_wrapup.banner_sets(ott, client_name)
    narrative = narrative_override or ott_retargeting_narrative(ott, weekly, sets)
    # Two banner sets in one campaign 1.5x apart on click-through: the
    # narrative says so with both figures, drafted or not (follow-ups,
    # 2026-12-01).
    contrast_line = banner_contrast_sentence(sets)
    if contrast_line:
        contrast = report_wrapup.banner_set_contrast(sets)
        figures = (_pct(contrast["strong"]["ctr"]), _pct(contrast["weak"]["ctr"]))
        if not all(f in narrative for f in figures):
            narrative = f"{narrative} {contrast_line}".strip()
    screen = _ott_screen_stat(ott.by_screen)
    if len(weekly) >= 4 and screen and "obile" not in narrative and "creen" not in narrative:
        narrative = f"{narrative} {ott_screen_sentence(ott.by_screen) or ''}".strip()
    _fill_tokens(slide, {
        "OTT_IMPRESSIONS": _int(ott.impressions),
        "OTT_CLICKS": _int(ott.clicks),
        "OTT_CTR": _pct(ott.ctr, 2),
        "OTT_RETARGETING_NARRATIVE": report_wrapup.no_em_dashes(narrative),
    })

    warnings = []
    if len(sets) > 1:
        header = _shape_or_none(slide, "CreativeHeader")
        if header is not None:
            _set_shape_text(header, "BY BANNER SET")
        table = _shape(slide, "CreativeTable").table
        _set_header_cells(table, ["Banner set", "Impressions", "Clicks", "CTR"])
        warnings += _fill_named_table(slide, "CreativeTable", "OTT_CREATIVE_ROWS", [
            {"creative": s_["label"], "impressions": _int(s_["impressions"]),
             "clicks": _int(s_["clicks"]), "ctr": _pct(s_["ctr"], 2)}
            for s_ in sets], ["creative", "impressions", "clicks", "ctr"])
        _stack_ad_size_under_creatives(slide)
    elif len(ott.creative_groups) > 1:
        warnings += _fill_named_table(slide, "CreativeTable", "OTT_CREATIVE_ROWS", [
            {"creative": clean_creative_name(g.base_name, client_name),
             "impressions": _int(g.impressions),
             "clicks": _int(g.clicks), "ctr": _pct(g.ctr, 2)}
            for g in ott.creative_groups
        ], ["creative", "impressions", "clicks", "ctr"])
    else:
        creative_header = _shape(slide, "CreativeHeader")
        ad_size_header = _shape(slide, "AdSizeHeader")
        ad_size_table = _shape(slide, "AdSizeTable")
        shift = int(ad_size_header.top) - int(creative_header.top)
        _delete_named_shapes(slide, "CreativeHeader", "CreativeTable")
        ad_size_header.top = Emu(int(ad_size_header.top) - shift)
        ad_size_table.top = Emu(int(ad_size_table.top) - shift)

    warnings += _fill_named_table(slide, "AdSizeTable", "OTT_AD_SIZE_ROWS", [
        {"unit": _ott_unit_label(r.ad_size, r.label), "impressions": _int(r.impressions),
         "clicks": _int(r.clicks), "ctr": _pct(r.ctr, 2)}
        for r in ott.by_ad_size
    ], ["unit", "impressions", "clicks", "ctr"])

    if len(weekly) >= 4:
        # The weekly click-through takes the right column's top; the screen
        # split moves into the narrative.
        screen_header = _shape_or_none(slide, "ScreenHeader")
        stat = _shape_or_none(slide, "ScreenStat")
        if screen_header is not None:
            _set_shape_text(screen_header, "CLICK-THROUGH, BY WEEK STARTING")
            left, top, width = screen_header.left, int(screen_header.top) + int(0.32 * 914400), \
                screen_header.width
            narrative_box = _shape_or_none(slide, "OttRetargetingNarrative")
            bottom = int(narrative_box.top) - int(0.1 * 914400) if narrative_box is not None \
                else top + int(1.9 * 914400)
            png = report_charts.render_week_bars(
                [w["label"] for w in weekly], [w["ctr"] for w in weekly], width, Emu(bottom - top),
                emphasis=_after_step(weekly, step), rotate=True)
            _place_picture(slide, left, Emu(top), width, Emu(bottom - top), png)
        _delete_named_shapes(slide, *[n for n in ("ScreenStat",) if stat is not None])
    else:
        _fill_tokens(slide, {"OTT_SCREEN_STAT": _ott_screen_stat(ott.by_screen)})

    _delete_named_shapes(slide, "BlendedHeader", "BlendedStat")

    return warnings


def _after_step(weeks, step):
    """Bars from a delivery step change on drawn dark; None without one."""
    if not step:
        return None
    return [w["end"] >= step["date"] for w in weeks]


def _stack_ad_size_under_creatives(slide):
    """BY UNIT SIZE sits under the creative table as it was actually filled
    (it used to sit at a fixed spot and a four-row table ran into it)."""
    table_shape = _shape(slide, "CreativeTable")
    header, ad_table = _shape_or_none(slide, "AdSizeHeader"), _shape_or_none(slide, "AdSizeTable")
    if header is None or ad_table is None:
        return
    bottom = int(table_shape.top) + sum(int(r.height) for r in table_shape.table.rows)
    gap = int(ad_table.top) - int(header.top)
    header.top = Emu(bottom + int(0.15 * 914400))
    ad_table.top = Emu(int(header.top) + gap)


def ott_screen_sentence(by_screen):
    """"Mobile drove 86% of clicks." -- the top screen's share; None when
    there's no screen split."""
    rows = [(name, int(clicks or 0)) for name, clicks in (by_screen or [])]
    total = sum(c for _n, c in rows)
    if not rows or not total:
        return None
    name, clicks = max(rows, key=lambda r: r[1])
    return f"{name} drove {_pct(clicks / total, 0)} of clicks."


def banner_contrast_sentence(sets):
    """"Commercial v2 banners earned twice the click-through of the original
    Commercial banners (0.20% vs. 0.10%)." -- or None without a contrast."""
    contrast = report_wrapup.banner_set_contrast(sets or [])
    if not contrast:
        return None
    hi, lo = contrast["strong"], contrast["weak"]
    return (f"{hi['phrase'][:1].upper() + hi['phrase'][1:]} earned "
            f"{report_wrapup.multiple_words(contrast['multiple'])} the click-through of "
            f"{lo['phrase']} ({_pct(hi['ctr'])} vs. {_pct(lo['ctr'])}).")


def ott_retargeting_narrative(ott, weekly=None, sets=None):
    """The retargeting slide's computed narrative: the weekly click-through
    trend and the banner-set contrast when they exist, else the totals."""
    parts = []
    if weekly and len(weekly) >= 4:
        story = report_wrapup._ctr_story(weekly)
        if story and story["direction"] == "up":
            parts.append(f"Click-through rose from {_pct(story['low']['ctr'])} in the week of "
                         f"{story['low']['label']} to {_pct(story['last']['ctr'])} in the final "
                         f"week.")
    contrast_line = banner_contrast_sentence(sets)
    if contrast_line:
        parts.append(contrast_line)
    if not parts:
        parts.append(f"The retargeting campaign delivered {_int(ott.impressions)} display "
                     f"impressions at a {_pct(ott.ctr, 2)} click-through rate.")
    return " ".join(parts)


POLK_TARGET_DEALERS_ROW_CAP = 5  # 2026-09-18 (Phase 7): a design rule, same "what a client
                                  # reads regardless of slide space" discipline
                                  # TOP_PUBLISHERS_ROW_CAP/LIVE_SPORTS_EVENT_ROW_CAP already use --
                                  # the real fixture on hand has only 2 target dealers, so this
                                  # cap has no fallback-truncation case to test against yet, but a
                                  # client with more target dealers needs it.


def project_for_match_rate(value, match_rate):
    """`value / match_rate` -- the whole mechanism behind the Phase 7 "Project
    for match rate" toggle, shared by Polk and (later) sales match-back per
    ATTRIBUTION_REPORT_PLAN.md's own "one toggle serves both, build it once"
    call. A matched outcome under a match rate below 100% is a FLOOR, not a
    total -- the unmatched remainder genuinely happened, it just couldn't be
    tied back to a household. Pure, no rounding (the caller's own `_int`/
    `_pct` formatting decides display precision) -- returns `value`
    unchanged when `match_rate` is falsy, never a ZeroDivisionError (a
    0%/unset match rate has nothing to project against anyway)."""
    if not match_rate:
        return value
    return value / match_rate


def automotive_registrations_applies(polk):
    """Whether report:automotive_registrations has anything to show -- a
    Polk automotive match-back file was uploaded at all. Independent of the
    delivery set, the same way report:ott_retargeting is (Matt's own
    instruction for that slide applies here too): Polk is its own, separate,
    optional upload, never gated on whether a delivery file exists."""
    return polk is not None


def total_msrp_sold(polk):
    """Phase 8's MSRP tile -- sum of avg_msrp * models_sold across every
    make/model row. `avg_msrp` is a PER-VEHICLE average on that row (the
    export's own column, "Average MSRP 1"), so a row's own contribution to
    the total is avg_msrp * models_sold, never avg_msrp alone.

    This function itself stays a pure, UNPROJECTED sum -- projection (via
    `project_for_match_rate`) is applied by the caller, same as sales/
    households in `_fill_automotive_registrations`, confirmed 2026-09-21:
    MSRP sold has to move by the same factor as sales/households when the
    "Project for match rate" toggle is on, or the Sales/MSRP/ROI tiles
    would disagree with each other side by side on one slide (a real find
    -- 5 sales projecting to 6 while the vehicles those 5 sales represent
    stayed un-projected reads as internally contradictory)."""
    return sum(r["avg_msrp"] * r["models_sold"] for r in polk.make_model_rows)


def compute_roi(sales, profit_per_vehicle, cost):
    """Phase 8's ROI toggle: `(sales * profit_per_vehicle)` against `cost`.
    Returns None when `cost` is falsy -- ROI needs a real spend figure to
    divide against; the caller (app.py) is what gates the toggle on having
    one at all. Returns a dict, never a bare float or ratio string, because
    both the tile and the narrative need to cite gross profit, net return
    AND the multiple in the same breath ("$45,000 est. gross profit on
    $30,000 spend (1.5x)") -- one number never carries that whole claim.
    `sales` is the caller's own choice of raw vs. projected (`app.py` reads
    the "Project for match rate" toggle and passes the already-resolved
    figure in) -- this function has no opinion on projection, matching
    every other pure calculator in this module.
    """
    if not cost:
        return None
    gross_profit = sales * profit_per_vehicle
    return {
        "sales": sales, "profit_per_vehicle": profit_per_vehicle, "cost": cost,
        "gross_profit": gross_profit, "net_return": gross_profit - cost,
        "multiple": gross_profit / cost,
    }


def compute_cost_per_visit(ctv_cost, attributed_unique_visitors, retargeting_cost,
                           retargeting_clicks):
    """Phase 8's Cost Per Visit toggle -- CTV cost per attributed unique
    visitor and OTT retargeting cost per click, computed and returned
    SEPARATELY. **Never blended** -- Matt's own hard rule: a visit and a
    click are different units, so a plan that ran both products would
    produce a "cost per X" that doesn't answer any real question if the
    two spends and outcomes were combined. Either half is None when its
    own cost is falsy or its own denominator is zero, matching every other
    "no fabricated ratio" convention in this module; the caller decides
    what to render (a caption naming only whichever half(s) fired)."""
    return {
        "ctv_cost": ctv_cost or None,
        "ctv_per_visit": (ctv_cost / attributed_unique_visitors
                          if ctv_cost and attributed_unique_visitors else None),
        "retargeting_cost": retargeting_cost or None,
        "retargeting_per_click": (retargeting_cost / retargeting_clicks
                                  if retargeting_cost and retargeting_clicks else None),
    }


# Tactic-label prefixes app.py's own PRODUCTS catalog uses for the two
# retargeting line types -- the same strings STREAMING_RETARGETING/SITE_
# RETARGETING products are labeled with. Kept here (not imported from
# app.py, which this module never imports) as a small, explicit list, the
# same shape `COVIEWING_ELIGIBLE_TACTIC_PREFIXES` already uses elsewhere in
# this app for "tell one line type from another by its label."
_RETARGETING_TACTIC_PREFIXES = ("Streaming Retargeting", "Site Retargeting")


def estimate_plan_cost_by_channel(plan_rows, months=1):
    """Phase 8's cost PRE-FILL for the ROI/CPV toggles -- buckets a linked
    proposal's own plan rows (`linked_proposal_report_fields`'s own
    `plan_rows`, each carrying `tactic`/`cost`) into CTV/OTT vs. OTT
    retargeting by tactic-label prefix, sums each bucket's own row costs,
    and multiplies by `months`.

    **This is a pre-fill, not an authoritative cost** -- Matt's own spec
    for both toggles is "pull the cost..., show it, let the rep confirm or
    edit," so this deliberately does no per-row custom-flighting or exact
    date-range reconciliation; each row's own stored cost (its MONTHLY
    figure, or a Full-Flight-breakout option's one-time figure) is simply
    multiplied by the month count the caller supplies, the same
    "approximate but rep-confirmed" precision the case study's pre-Phase-8
    `budget` parameter (option 0, no finer date math) already ships with.
    A row with no parseable cost is skipped, never treated as $0.
    """
    ctv_cost = 0.0
    retargeting_cost = 0.0
    for row in plan_rows or []:
        cost = row.get("cost")
        if not cost:
            continue
        tactic = row.get("tactic") or ""
        if tactic.startswith(_RETARGETING_TACTIC_PREFIXES):
            retargeting_cost += cost
        else:
            ctv_cost += cost
    return {"ctv": ctv_cost * months, "retargeting": retargeting_cost * months}


def _polk_all_dealer_rows(polk):
    """Every dealer with a sale from the exposed audience, ranked by sales
    -- Matt's Phase 8 redesign merges the Target Dealer(s) tab (which
    carries market_rank/campaign_rank but only lists the advertiser's own
    target dealer group) with the All Dealers tab (broader, campaign_share
    only) into ONE list, by dealer name. A dealer present in both keeps
    the richer Target Dealer(s) row; one that's only in All Dealers gets
    None for both ranks -- never a guessed 0, since "rank 0" would read as
    "ranked first.\""""
    merged = {d["name"]: {"name": d["name"], "new_sales": d["new_sales"],
                          "market_rank": None, "campaign_rank": None}
             for d in polk.all_dealers}
    for d in polk.target_dealers:
        merged[d["name"]] = {"name": d["name"], "new_sales": d["new_sales"],
                             "market_rank": d["market_rank"], "campaign_rank": d["campaign_rank"]}
    return sorted(merged.values(), key=lambda d: d["new_sales"], reverse=True)


def _polk_dealer_msrp_by_name(polk):
    totals = {}
    for r in polk.make_model_rows:
        totals[r["dealer"]] = totals.get(r["dealer"], 0.0) + r["avg_msrp"] * r["models_sold"]
    return totals


def polk_dealer_table_rows(polk, client_dealer_names, dealer_group_siblings, cap):
    """The dealer table's own rows -- ranked by sales, capped at `cap`
    (`POLK_TARGET_DEALERS_ROW_CAP`), with the client's own dealership(s)
    ALWAYS present even if their sales rank falls outside the cap (the
    whole point of this table is showing how the client did against
    competitors, so a client row silently falling off the bottom would
    defeat it) -- sibling (halo-group) rows get no such guarantee and
    follow the ordinary cap like everyone else.

    `client_dealer_names`/`dealer_group_siblings` are already-confirmed
    sets of exact dealer names (a rep's own picks from a multiselect /
    typed textarea in app.py, matched case-insensitively here) -- this
    function does no fuzzy identity guessing of its own, matching this
    codebase's "name it, let the rep confirm" rule throughout.
    """
    client_dealer_names = {n.strip().lower() for n in (client_dealer_names or ())}
    dealer_group_siblings = {n.strip().lower() for n in (dealer_group_siblings or ())}
    msrp_by_name = _polk_dealer_msrp_by_name(polk)

    rows = []
    for d in _polk_all_dealer_rows(polk):
        key = d["name"].strip().lower()
        is_client = key in client_dealer_names
        is_sibling = (not is_client) and key in dealer_group_siblings
        rows.append({**d, "msrp": msrp_by_name.get(d["name"], 0.0),
                    "is_client": is_client, "is_sibling": is_sibling,
                    "marker": "Client" if is_client else ("Group" if is_sibling else "")})

    client_rows = [r for r in rows if r["is_client"]]
    others = [r for r in rows if not r["is_client"]]
    room = max(cap - len(client_rows), 0)
    combined = client_rows + others[:room]
    return sorted(combined, key=lambda d: d["new_sales"], reverse=True)


def _polk_share_callout(polk):
    """"Where the matched impressions went" -- CREATIVE AND AUDIENCE ONLY
    (Matt's own Phase 8 ruling: publisher is never named in this sentence
    any more), and only when there's genuinely more than one value to
    compare -- "X led all audiences" is a meaningless claim when X is the
    only audience the campaign ran. This is a mechanical readout of which
    row is largest in each already-parsed list, the same kind of fallback
    `_fill_live_sports`'s own narrative-bits sentence is, not a judgment
    call -- so it's computed here unconditionally rather than requiring a
    model draft."""
    bits = []
    if len(polk.audience_by_impressions) > 1 and polk.top_audience:
        bits.append(f"{polk.top_audience['segment']} led all audiences with "
                    f"{_pct(polk.top_audience['share'], 0)} of matched impressions")
    if len(polk.creative_by_impressions) > 1 and polk.top_creative:
        bits.append(f"{polk.top_creative['creative']} was the leading creative "
                    f"({_pct(polk.top_creative['share'], 0)} of matched impressions)")
    return "; ".join(bits) + "." if bits else ""


def _polk_dealer_narrative(dealer_rows):
    """"Exposed households also bought at X and Y" (the top non-client,
    non-sibling competitors by sales) / "N sales landed at other Group
    stores" (Matt's halo-group line) -- both Python-composed from
    `dealer_rows`'s own is_client/is_sibling flags, never a model guess."""
    bits = []
    competitors = [r for r in dealer_rows if not r["is_client"] and not r["is_sibling"]][:2]
    if competitors:
        names = [r["name"] for r in competitors]
        joined = names[0] if len(names) == 1 else f"{names[0]} and {names[1]}"
        bits.append(f"Exposed households also bought at {joined}")
    siblings = [r for r in dealer_rows if r["is_sibling"]]
    if siblings:
        sibling_sales = sum(r["new_sales"] for r in siblings)
        bits.append(f"{_int(sibling_sales)} sale{'s' if sibling_sales != 1 else ''} landed at "
                    f"other group stores")
    return ". ".join(bits) + "." if bits else ""


_POLK_TILE_ROW = ("PolkSalesTile", "PolkMsrpTile", "PolkLiftTile", "PolkRoiTile")


def _fill_automotive_registrations(slide, polk, projected=False, roi=None,
                                   client_dealer_names=None, dealer_group_siblings=None,
                                   narrative_override=None):
    """report:automotive_registrations, rebuilt for Phase 8
    (ATTRIBUTION_REPORT_PLAN.md) -- optional in the template, the same way
    report:live_sports and report:ott_retargeting were before their own
    templates landed; the caller only ever fills this when the key exists
    AND `polk` is not None (see `build_report_deck`). `polk` is assumed
    ALREADY NORMALIZED for months-covered (`polk_import.normalize_for_
    months`) -- this function has no months parameter of its own and never
    divides anything by a month count; that correction happens once, at
    the point of upload, so every downstream reader (this function, the
    facts payload, the narrative) sees the true per-month figures already.

    **Four tiles**, replacing Phase 7's original four (Matched Households/
    Buy Rate moved below, see POLK_MATCH_RATE_NOTE): Target Dealer Sales,
    Total MSRP Sold, Campaign Lift (dropped and reflowed when lift <= 0 --
    a real campaign CAN show negative or flat lift, and a tile reading
    "-0.2x" is a worse look than the row simply not carrying it), ROI
    (dropped and reflowed whenever `roi` is None -- the toggle is off, or
    there's no cost to divide against yet).

    `projected` is the rep's own "Project for match rate" toggle (default
    off, unchanged from Phase 7) -- divides Target Dealer Sales, Matched
    Households (now living in the note line), AND Total MSRP Sold by the
    match rate, confirmed 2026-09-21 so the three tiles never disagree
    side by side. Buy Rate/Campaign Lift are never projected -- both are
    ratios of two already-equally-scaled figures (see `compute_roi`'s own
    sibling functions' docstrings for why). ROI is computed by the caller
    from an already-projection-resolved `sales` figure, so it has no
    projection logic of its own to speak of here.

    **The dealer table** (`polk_dealer_table_rows`) is a completely
    different query than Phase 7's -- ranked by SALES across every dealer
    that sold to the exposed audience (Target Dealer(s) merged with All
    Dealers), not just the advertiser's own target-dealer group ranked by
    campaign rank. Columns: Dealer | Sales | MSRP Sold | (marker -- "Client"
    or "Group", blank otherwise).

    `client_dealer_names`/`dealer_group_siblings` are rep-confirmed sets of
    exact dealer names (app.py's job to collect and confirm) -- absent or
    empty, the table and narrative degrade to "every dealer, ranked by
    sales, nothing marked," which is still a real, useful table.
    """
    sales = polk.target_dealer_sales
    households = polk.matched_households
    msrp_sold = total_msrp_sold(polk)
    if projected:
        sales = project_for_match_rate(sales, polk.match_rate)
        households = project_for_match_rate(households, polk.match_rate)
        # Real find (Matt, 2026-09-21): MSRP sold has to move by the SAME
        # factor as sales/households, or the three tiles disagree with each
        # other side by side -- 5 target dealer sales projecting to 6 while
        # the vehicles those 5 sales represent stayed un-projected read as
        # contradictory on one slide. `total_msrp_sold` itself stays a pure,
        # unprojected sum (the caller decides, same pattern as sales/
        # households above); buy_rate is the one figure that stays
        # deliberately un-projected either way -- confirmed against Matt's
        # own real multi-month decks, where it's a ratio of two ALREADY-
        # stacked totals (19/126,056 = 0.02%, 15/131,783 = 0.01%), not a
        # count that itself needs floor-correcting.
        msrp_sold = project_for_match_rate(msrp_sold, polk.match_rate)
    suffix = " (projected)" if projected else ""

    tokens = {
        "POLK_TARGET_DEALER_SALES": f"{_int(sales)}{suffix}",
        "POLK_MSRP_SOLD": f"{_money(msrp_sold)}{suffix}",
        "POLK_MATCH_RATE_NOTE": (
            f"{_int(households)}{suffix} matched households at a {_pct(polk.buy_rate, 3)} buy "
            f"rate and a {_pct(polk.match_rate, 2)} match rate -- matched figures are a floor, "
            f"not the campaign's full reach."),
        # v0_12/pre-v0_13 COMPAT: these two tokens fed their own standalone
        # tiles (PolkHouseholdsTile/PolkBuyRateTile) before this rebuild --
        # kept filled so a report generated against the still-live v0_12
        # template doesn't show a broken literal "{{POLK_MATCHED_
        # HOUSEHOLDS}}" the moment this code ships, ahead of Matt's own
        # v0_13 build. Once v0_13 removes those two tile shapes (per the
        # v0_13 handoff spec), these tokens simply match nothing and the
        # fill is a silent no-op, same convention as every other slide
        # transition in this deck.
        "POLK_MATCHED_HOUSEHOLDS": f"{_int(households)}{suffix}",
        "POLK_BUY_RATE": _pct(polk.buy_rate, 3),
    }
    blank_tiles = set()
    if polk.campaign_lift > 0:
        tokens["POLK_CAMPAIGN_LIFT"] = f"{polk.campaign_lift:.1f}x"
    else:
        blank_tiles.add("PolkLiftTile")
    if roi:
        # The tile shows the MULTIPLE only (Matt, 2026-09-21) -- the net
        # dollar figure was crowding the tile at real negative-ROI widths
        # (Ted Britt's "$-30,476 net (projected) (0.3x)" ran to two lines).
        # The net dollars still reach the rep, just not here: they're in
        # facts["polk"]["roi"]["net_return"] for the narrative to cite, and
        # in the "Review before sending" panel's own negative-ROI warning
        # (attr_actionable_review_items, app.py) when the multiple is < 1.0.
        tokens["POLK_ROI"] = f"{roi['multiple']:.1f}x{suffix}"
    else:
        blank_tiles.add("PolkRoiTile")

    _fill_tokens(slide, tokens)
    if blank_tiles:
        _reflow_tile_row(slide, blank_tiles, tile_names=_POLK_TILE_ROW)

    # v0_12/pre-v0_13 COMPAT: PolkTargetDealersTable is still Dealer |
    # Market Rank | Campaign Rank (3 columns) until Matt's v0_13 build
    # widens it to the new Dealer | Sales | MSRP Sold | marker shape (4).
    # `_fill_named_table`'s own column-count degrade (zip stops at the
    # shorter side) would otherwise write SALES/MSRP numbers into cells
    # still headed "Market Rank"/"Campaign Rank" -- wrong content under a
    # real client-facing header, not just a warning -- so this checks the
    # table's ACTUAL column count and picks the matching query/field list,
    # rather than always sending the new one and hoping the degrade masks
    # it. Detected by shape, not a version flag, so a real v0_13 template
    # flips this over automatically; no code change needed when it lands.
    table_shape = _shape_or_none(slide, "PolkTargetDealersTable")
    is_new_table = (table_shape is not None and table_shape.has_table
                    and len(table_shape.table.columns) >= 4)
    warnings = []
    dealer_rows = None
    if is_new_table:
        dealer_rows = polk_dealer_table_rows(polk, client_dealer_names, dealer_group_siblings,
                                             POLK_TARGET_DEALERS_ROW_CAP)
        if dealer_rows:
            warnings += _fill_named_table(
                slide, "PolkTargetDealersTable", "POLK_TARGET_DEALER_ROWS",
                [{"dealer": d["name"], "sales": _int(d["new_sales"]),
                  "msrp": _money(d["msrp"]), "marker": d["marker"]} for d in dealer_rows],
                ["dealer", "sales", "msrp", "marker"])
        else:
            _delete_named_shapes(slide, "PolkTargetDealersTable", "PolkTargetDealersHeader")
    else:
        top_dealers = sorted(polk.target_dealers, key=lambda d: d["campaign_rank"])[
            :POLK_TARGET_DEALERS_ROW_CAP]
        if top_dealers:
            warnings += _fill_named_table(
                slide, "PolkTargetDealersTable", "POLK_TARGET_DEALER_ROWS",
                [{"dealer": d["name"], "market_rank": _int(d["market_rank"]),
                  "campaign_rank": _int(d["campaign_rank"])} for d in top_dealers],
                ["dealer", "market_rank", "campaign_rank"])
        else:
            _delete_named_shapes(slide, "PolkTargetDealersTable", "PolkTargetDealersHeader")

    narrative = narrative_override or (
        " ".join(filter(None, [_polk_share_callout(polk), _polk_dealer_narrative(dealer_rows)]))
        if dealer_rows is not None else _polk_share_callout(polk))
    _fill_tokens(slide, {"POLK_NARRATIVE": narrative})
    return warnings


def _style_ideas_heading(slide, box_name, heading=IDEAS_HEADING):
    """"Ideas to consider:" is a sub-heading inside the What's Next list, not
    one of its items (St. James review, 2026-10-09): no bullet, no hanging
    indent, bold, a little space above it."""
    box = _shape_or_none(slide, box_name)
    if box is None:
        return
    for para in box.text_frame.paragraphs:
        if "".join(r.text for r in para.runs).strip() != heading:
            continue
        p_pr = para._p.get_or_add_pPr()
        for child in list(p_pr):
            if child.tag in (assembly.qn("a:buChar"), assembly.qn("a:buAutoNum"),
                             assembly.qn("a:buFont"), assembly.qn("a:buNone"),
                             assembly.qn("a:buBlip")):
                p_pr.remove(child)
        p_pr.set("marL", "0")
        p_pr.set("indent", "0")
        bu_none = p_pr.makeelement(assembly.qn("a:buNone"), {})
        successor = next((c for c in p_pr if c.tag in (assembly.qn("a:tabLst"),
                                                        assembly.qn("a:defRPr"),
                                                        assembly.qn("a:extLst"))), None)
        if successor is not None:
            successor.addprevious(bu_none)
        else:
            p_pr.append(bu_none)
        para.space_before = assembly.Pt(8)
        for run in para.runs:
            run.font.bold = True


def _fill_takeaways(slide, attribution, delivery, takeaway_bullets, whats_next_bullets):
    items = takeaway_bullets or default_takeaway_bullets(attribution, delivery)
    _fill_head_detail_bullets(slide, "TAKEAWAYBullets", items, max_items=4)
    # Empty, or the box already gone (a wrap-up's roadmap carries what's
    # next): the caller removes the panel; nothing to fill here.
    if whats_next_bullets and _shape_or_none(slide, "WhatsNextBullets") is not None:
        _fill_bullets(slide, "WHATS_NEXT_BULLETS", whats_next_bullets)
        _style_ideas_heading(slide, "WhatsNextBullets")
        _shrink_bullet_box_to_fit(slide, "WhatsNextBullets")
    _shrink_bullet_box_to_fit(slide, "TAKEAWAYBullets")


# ---------------------------------------------------------------------------
# report:summary / report:case_study (v0_9, ATTRIBUTION_REPORT_PLAN.md Phase
# 6's "one-slide summary and case study") -- both STANDALONE (see
# `_is_standalone` above), built one at a time via `build_single_slide`,
# never part of the normal multi-slide report. Both render from EXACTLY the
# same stored `threads`/`attribution`/`delivery` a full report build already
# used -- `rehydrate_attribution`/`rehydrate_delivery` above are what make
# "regenerate later from a logged report, no second draft call" true rather
# than aspirational: every fact function below is called identically whether
# it's handed a freshly-parsed export or a rehydrated stored one.
# ---------------------------------------------------------------------------

def _lead_thread_head(threads):
    """The framing line for a panel that leads with the model's own
    priority -- the first GOAL thread's `head` when one exists (goal
    threads always sort first, `distribute_threads`'s own ordering rule),
    falling back to the first thread of any kind. None when `threads` has
    nothing usable at all."""
    threads = [t for t in (threads or []) if isinstance(t, dict) and str(t.get("head") or "").strip()]
    if not threads:
        return None
    goal_threads = [t for t in threads if t.get("anchor") == "goal"]
    return (goal_threads[0] if goal_threads else threads[0])["head"].strip()


def _lead_thread_meaning(threads):
    """The synthesis line for BOTTOM_LINE/CS_TAKEAWAY -- the first GOAL
    thread's own `meaning` (what a goal thread's finding actually means for
    the campaign, `distribute_threads`'s own field), falling back to the
    first thread of any kind that has one. None when no surviving thread
    carries a meaning at all."""
    threads = [t for t in (threads or []) if isinstance(t, dict) and str(t.get("meaning") or "").strip()]
    if not threads:
        return None
    goal_threads = [t for t in threads if t.get("anchor") == "goal"]
    return (goal_threads[0] if goal_threads else threads[0])["meaning"].strip()


def _accepted_optimization_texts(accepted_optimizations):
    """The rep-approved wording of every accepted-or-edited optimization
    this period -- `entry["final_text"]` from `accepted_optimizations_
    from_report_json`'s own return (declined/watch-list candidates are
    already excluded there, never re-filtered here). Both artifacts read
    from this ONE list so a declined candidate structurally cannot surface
    in either -- there is no separate path that could re-derive one."""
    return [e["final_text"] for e in (accepted_optimizations or []) if e.get("final_text")]


def accepted_optimizations_clause(accepted_optimizations):
    """A trailing clause for BOTTOM_LINE naming this period's accepted
    optimization(s), or "" when none were accepted -- appended to, never
    replacing, the thread-derived synthesis sentence."""
    texts = _accepted_optimization_texts(accepted_optimizations)
    if not texts:
        return ""
    if len(texts) == 1:
        return f" This period also applied one optimization: {texts[0]}"
    return f" This period also applied {len(texts)} optimizations, including: {texts[0]}"


def _optimization_col_note(accepted_optimizations):
    """CS_COL_3_NOTE's own compact form of the same accepted-only list --
    None (shape deleted) when nothing was accepted this period."""
    texts = _accepted_optimization_texts(accepted_optimizations)
    return f"Optimization applied: {texts[0]}" if texts else None


# A case study is white-labeled by DEFAULT (opt-in "Name the client," never
# assumed) -- "a case study is a claim to a prospect," and a prospect's own
# claim can't carry a competitor's name. The noun here is deliberately BARE
# (no article) -- used once, in CS_EYEBROW's own "{NOUN} CASE STUDY" phrase,
# which reads correctly without one ("REGIONAL BANK CASE STUDY").  Verticals
# with no entry fall back to the generic "Premion client" rather than
# guessing.
_WHITE_LABEL_VERTICAL_NOUN = {
    "auto": "auto dealer", "banking": "regional bank", "healthcare": "healthcare provider",
    "retail": "retailer", "home_improvement": "home improvement retailer",
    "education": "education client", "travel": "travel brand",
    "entertainment": "entertainment venue", "dining_qsr": "QSR brand",
    "legal": "law firm", "real_estate": "real estate company",
}


def white_label_vertical_noun(vertical):
    return _WHITE_LABEL_VERTICAL_NOUN.get(vertical, "Premion client")


_WHITE_LABEL_STOPWORDS = {
    "the", "and", "of", "for", "inc", "llc", "co", "corp", "corporation",
    "company", "group", "holdings", "partners", "national", "regional",
}


def white_label_text(text, client_name):
    """Strip the client's identity from `text`, case-insensitively,
    replacing each match with "the campaign" -- a literal-string redaction
    pass, deliberately not NLP.

    Two passes, not one: the FULL name phrase first (the safe, precise
    match this always did), then each individual word of it that is 4+
    characters and not a generic connector (`_WHITE_LABEL_STOPWORDS`) --
    added 2026-09-15 after a real leak: a drafted thread's own `meaning`
    referred to "Cardinal Plumbing" as just "Cardinal," which the full-
    phrase-only pass let straight through onto a client-facing slide (a
    real vault-insertion verification caught it, not a synthetic test).
    Natural writing routinely shortens a multi-word client name to its
    distinctive word ("Cardinal", "Mattress Warehouse" -> "MW" in this
    very codebase's own shorthand) -- a full-phrase match alone can't
    catch that.

    This trades a small amount of over-redaction for the thing that
    actually matters here: a generic industry word inside the client's own
    name ("Plumbing", "Warehouse", "Bank") can occasionally also get
    swapped out of an unrelated, legitimate sentence -- accepted, since
    the alternative is a real identity leak in front of a prospect, and
    the word list already excludes the most common short connectors. A
    single-word name (e.g. "WAEPA") is unaffected -- the second pass has
    nothing left to add once the first pass already covers it.

    A blank `text` or `client_name` passes through unchanged.

    A trailing mechanical cleanup collapses a doubled "the the" -- a real,
    visible artifact caught live (2026-09-15, walking the Cardinal Plumbing
    case study through the app): "...moving qualified prospects into the
    Cardinal services funnel" became "...into the the campaign services
    funnel" once "Cardinal" was swapped for "the campaign" right after an
    article the original sentence already had. This is a plain string fix
    (never grammar-aware beyond this one specific, mechanical collision),
    same "literal, not NLP" discipline as the rest of this function.
    """
    name = str(client_name or "").strip()
    if not text or not name:
        return text
    out = re.sub(re.escape(name), "the campaign", text, flags=re.IGNORECASE)
    for word in name.split():
        stripped = word.strip(".,")
        if len(stripped) < 4 or stripped.lower() in _WHITE_LABEL_STOPWORDS:
            continue
        out = re.sub(r"\b" + re.escape(stripped) + r"\b", "the campaign", out, flags=re.IGNORECASE)
    return re.sub(r"\bthe\s+the\s+campaign\b", "the campaign", out, flags=re.IGNORECASE)


_SUMMARY_VALUE_LABEL_GAP = Emu(45720)  # 0.05in breathing room between a value's own
                                        # measured text and where its label starts
_SUMMARY_HEAD_MAX_WORDS = 5            # item 1e -- a head is a label, not a sentence; the
                                        # detail field carries the specifics
_SUMMARY_BOTTOM_LINE_MAX_SENTENCES = 3  # item 1d


def _frame_max_pt(frame):
    """The largest explicit run size in a text frame, or None."""
    sizes = [r.font.size.pt for p in frame.paragraphs for r in p.runs if r.font.size is not None]
    return max(sizes) if sizes else None


def _min_scale_for(frame, min_pt):
    """The smallest scale that keeps every explicitly sized run in `frame`
    at or above `min_pt` (B3), or 0 with no floor / no explicit sizes."""
    if not min_pt:
        return 0.0
    sizes = [r.font.size.pt for p in frame.paragraphs for r in p.runs if r.font.size is not None]
    return min(1.0, min_pt / min(sizes)) if sizes else 0.0


def _shrink_to_one_line(shape, slide, max_width_emu=None, min_pt=REPORT_TABLE_MIN_FONT_PT):
    """Shrink `shape`'s text (font scale only, via assembly's own TITLE
    ladder/measurement) until its single line fits within `max_width_emu`
    (the shape's own width when None) -- never wraps, never moves the box.
    Item 1a/1b, Netmaker Communications review round 2 (2026-09-22): the
    one-sheet's short value/label fields had word_wrap off with nothing
    keeping the rendered text inside its own box, so a real render showed
    values overlapping their own labels and a subtitle clipping off its
    box. `assembly.fit_no_wrap_title`'s own 2-phase (shrink, then wrap)
    behavior assumes room to grow the box UPWARD (true for the Campaign
    Specs title it was built for, not for several of these fields --
    SummarySubtitle sits directly under the client name with no gap) --
    this is phase 1 of that function alone, reused rather than duplicated,
    with no phase-2 wrap fallback. A no-op (returns None) if `shape` is
    missing."""
    if shape is None:
        return None
    frame = shape.text_frame
    frame.word_wrap = False
    width_emu = max_width_emu if max_width_emu is not None else shape.width
    usable = max(1.0, (int(width_emu) - frame.margin_left - frame.margin_right)
                / assembly._EMU_PER_POINT)
    # B3 (wrap-up bank review, 2026-11-30): never below `min_pt` -- a label
    # that won't fit at the floor wraps onto a second line instead (the
    # one-sheet once drew labels at 4.7pt).
    floor = _min_scale_for(frame, min_pt)
    for scale in assembly._TITLE_STEPS:
        if scale < floor:
            break
        if assembly._widest_line_pt(frame, slide, scale) <= usable:
            if scale < 1.0:
                assembly._apply_font_scale(frame, scale)
            return True
    if floor:
        assembly._apply_font_scale(frame, max(floor, assembly._TITLE_MIN_SCALE))
        frame.word_wrap = True
        return False
    assembly._apply_font_scale(frame, assembly._TITLE_MIN_SCALE)
    return False


def _fit_value_before_label(slide, value_name, label_name, gap_emu=_SUMMARY_VALUE_LABEL_GAP):
    """Shrink a value shape (`_shrink_to_one_line`) to the real gap before
    its own label shape starts, so the two can never overlap regardless of
    how wide the template's own value box was drawn -- item 1b. A no-op if
    either shape is missing, or the label doesn't actually sit to the
    value's right (an older/different template layout)."""
    value_shape = _shape_or_none(slide, value_name)
    label_shape = _shape_or_none(slide, label_name)
    if (value_shape is None or label_shape is None
            or value_shape.left is None or label_shape.left is None):
        return
    available = int(label_shape.left) - int(value_shape.left) - int(gap_emu)
    if available <= 0:
        return
    _shrink_to_one_line(value_shape, slide, max_width_emu=Emu(available))


def _fit_wrapped(shape, slide):
    """word_wrap on, then the SAME measured shrink-to-fit HIGHLIGHTBullets/
    TAKEAWAYBullets already use (`assembly.fit_text_frame`), budgeted
    against the shape's OWN declared height/width -- item 1a, for a field
    meant to wrap onto more than one line within its own fixed box
    (SummaryTakeaway Head/Detail, BottomLine), rather than the single-line
    shrink `_shrink_to_one_line` uses. A no-op if the shape is missing."""
    if shape is None or shape.height is None or shape.width is None:
        return
    shape.text_frame.word_wrap = True
    fit_with_floor(shape.text_frame, shape.height, shape.width)


def fit_with_floor(frame, height, width, min_pt=REPORT_TABLE_MIN_FONT_PT):
    """`assembly.fit_text_frame`, but never below `min_pt` (B3): past the
    floor the text is shortened -- its last sentence dropped, until it fits
    or one sentence is left -- rather than shrunk. True when it fits."""
    floor = _min_scale_for(frame, min_pt)
    steps = [sc for sc in assembly._SPECS_STEPS if sc >= floor] or [1.0]
    while True:
        for scale in steps:
            if assembly._estimate_frame_height(frame, width, scale) <= height:
                if scale < 1.0:
                    assembly._apply_font_scale(frame, scale)
                return True
        runs = [r for p in frame.paragraphs for r in p.runs]
        text = runs[-1].text if runs else ""
        sentences = re.split(r"(?<=[.!?])\s+", text.strip())
        if len(sentences) <= 1 or len(frame.paragraphs) > 1:
            assembly._apply_font_scale(frame, steps[-1])
            return False
        runs[-1].text = " ".join(sentences[:-1])


def _cap_words(text, max_words=_SUMMARY_HEAD_MAX_WORDS):
    """The first `max_words` words of `text` -- item 1e, a mechanical
    backstop for a drafted thread head that ran longer than the model's
    own "3-6 words" schema instruction. Blunt on purpose (this module
    never rewrites drafted prose): `_fit_wrapped`'s wrap+shrink still runs
    on top of this, so an occasional awkward truncation still renders
    intact rather than overflowing."""
    words = str(text or "").split()
    if len(words) <= max_words:
        return str(text or "")
    words = words[:max_words]
    # A cut heading never ends on a dangling word ("...Reached at Every").
    while len(words) > 2 and words[-1].lower() in _DANGLING_HEAD_WORDS:
        words = words[:-1]
    return " ".join(words)


_DANGLING_HEAD_WORDS = {"a", "an", "the", "at", "of", "to", "in", "on", "for", "with", "from",
                        "by", "and", "or", "but", "vs", "vs.", "every", "each", "all", "its",
                        "their", "across", "into", "than", "as"}


_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def _cap_sentences(text, max_sentences=_SUMMARY_BOTTOM_LINE_MAX_SENTENCES):
    """The first `max_sentences` sentences of `text`, split on sentence-
    ending punctuation (this module's own "literal, not NLP" discipline,
    matching `white_label_text`'s own style) -- item 1d, a plain length
    cap, not summarization. Text with fewer sentences than the cap is
    returned unchanged."""
    text = str(text or "").strip()
    if not text:
        return text
    parts = _SENTENCE_SPLIT_RE.split(text)
    return " ".join(parts[:max_sentences]).strip()


SUMMARY_TAKEAWAY_SLOTS = 3
SUMMARY_BOTTOM_LINE_MAX_WORDS = 30


def cap_words_at_sentence(text, max_words=SUMMARY_BOTTOM_LINE_MAX_WORDS):
    """`text` held to `max_words`: whole sentences while they fit; a first
    sentence that is itself too long is cut at its last clause boundary
    inside the cap (a comma, colon or semicolon), else at the last whole
    word. Always ends on a full stop."""
    text = str(text or "").strip()
    if len(text.split()) <= max_words:
        return text
    kept, words = [], 0
    for sentence in _SENTENCE_SPLIT_RE.split(text):
        n = len(sentence.split())
        if words + n > max_words:
            break
        kept.append(sentence)
        words += n
    if kept:
        return " ".join(kept).strip()
    head = " ".join(text.split()[:max_words])
    cut = max(head.rfind(", "), head.rfind("; "), head.rfind(": "))
    if cut > len(head) * 0.4:
        head = head[:cut]
    head = re.sub(r"[\s,;:]+(?:and|but|or|with|while|which|the|a|an|of|to|in|on|at)?$", "", head)
    return head.rstrip(" ,;:(") + "."


def summary_fallback_takeaways(attribution, delivery, client_name=None, covered=""):
    """[(head, detail)] written from computed facts, for one-sheet takeaway
    slots the drafted threads didn't fill (follow-ups, 2026-12-01: a
    one-sheet always shows three). In order: how the audiences compared, the
    campaign's offer pages, how fast visits came, completion and frequency,
    then delivery and response -- which every report has. `covered` is the
    text already on the slide: a fact it names isn't offered again."""
    covered = str(covered or "").lower()
    out = []
    comparison = (audience_comparison_facts(attribution, None, client_name, delivery=delivery)
                  if audience_comparison_applies(attribution, delivery) else None)
    if comparison:
        units = sorted(comparison["units"], key=lambda u: -u["rate"])
        hi, lo = units[0], units[-1]
        if not (hi["label"].lower() in covered and lo["label"].lower() in covered):
            out.append(("How the Audiences Compared",
                        f"{_the(hi['label'], True)} posted a {_pct(hi['rate'])} attributed rate "
                        f"against {_pct(lo['rate'])} for {_the(lo['label'])}."))
    if page_stages_active(attribution):
        offer = stage_facts(attribution, _creative_names_of(attribution)).get("offer")
        if offer and not any(_page_leaf(p["label"]).lower() in covered for p in offer["pages"]):
            named = _join_words([f"{_page_leaf(p['label'])} ({_int(p['visits'])} visitors)"
                                 for p in offer["pages"][:2]])
            out.append(("Offer Pages Led the Visits",
                        f"{_pct(offer['share'], 0)} of page visits went to the campaign's offer "
                        f"{'page' if offer['page_count'] == 1 else 'pages'}: {named}."))
    recency = recency_facts(attribution)
    if recency and recency.get("reliable") and "days" not in covered:
        phrase = share_phrase(recency["share_within_0_3_days"])
        out.append(("How Fast Visitors Responded",
                    f"{phrase[0].upper() + phrase[1:]} visits with timing data came within 3 "
                    f"days of an ad."))
    vcr, frequency = _get(delivery, "vcr"), _get(delivery, "frequency")
    # Ad completion already on the slide, never "completed contact forms".
    if vcr and not re.search(r"completion|completed\s+[\d.]+%|watched through", covered):
        tail = (f", at an average frequency of {frequency:.1f} per household" if frequency else "")
        out.append(("Ads Were Watched Through",
                    f"Viewers completed {_pct(vcr, 1)} of the streaming ads{tail}."))
    out.append(("Delivery and Response",
                f"{_int(combined_headline_impressions(attribution, delivery))} impressions "
                f"brought {_int(attribution.attributed_unique_visitors)} attributed visitors to "
                f"the site, a {_pct(attribution.attributed_rate)} attributed rate."))
    return out


def _fill_summary_takeaways(slide, highlight_bullets):
    """SummaryTakeaway{1,2,3}Head/Detail -- the first three surviving
    threads' own (head, finding) pairs, in the SAME rank `distribute_
    threads` already produced for the full deck's own Highlights slide
    (never re-ranked here). Fewer than 3 deletes the trailing row(s) and
    the divider(s) BETWEEN surviving rows outright -- a vertical list, not
    a tile row, so nothing reflows to fill the gap; the remaining rows
    already sit in their own fixed template slots.

    Head is word-capped (`_cap_words`, item 1e) -- the one-sheet's own box
    is a fraction of the full deck's Highlights slide, and a head that's
    really a sentence ("Creative Performance Led by Small Business Female
    VoIP") belongs in Detail, not here. Both Head and Detail get the same
    wrap+shrink treatment (`_fit_wrapped`, item 1a) as a structural
    backstop regardless."""
    pairs = list(highlight_bullets or [])[:3]
    values = {}
    for n in range(1, 4):
        if n <= len(pairs):
            head, detail = pairs[n - 1]
            values[f"SUMMARY_TAKEAWAY_{n}_HEAD"] = _cap_words(head)
            values[f"SUMMARY_TAKEAWAY_{n}_DETAIL"] = detail
        else:
            _delete_named_shapes(slide, f"SummaryTakeaway{n}Num",
                                 f"SummaryTakeaway{n}Head", f"SummaryTakeaway{n}Detail")
    if len(pairs) < 3:
        _delete_named_shapes(slide, "SummaryTakeawayDivider2")
    if len(pairs) < 2:
        _delete_named_shapes(slide, "SummaryTakeawayDivider1")
    _fill_tokens(slide, values)
    slide_ref = slide
    heads = [_shape_or_none(slide_ref, f"SummaryTakeaway{n}Head") for n in range(1, len(pairs) + 1)]
    _fit_uniform([h for h in heads if h is not None])
    for n in range(1, len(pairs) + 1):
        _fit_wrapped(_shape_or_none(slide_ref, f"SummaryTakeaway{n}Detail"), slide_ref)


def _fit_uniform(shapes):
    """Every takeaway heading at ONE size (St. James follow-ups: takeaway 02
    rendered smaller than its neighbours) -- the size the longest heading
    needs to fit its box, applied to all of them."""
    scales, floor = [], 0.0
    for shape in shapes:
        if shape.height is None or shape.width is None:
            continue
        shape.text_frame.word_wrap = True
        floor = max(floor, _min_scale_for(shape.text_frame, REPORT_TABLE_MIN_FONT_PT))
        scales.append(next((sc for sc in assembly._SPECS_STEPS
                            if assembly._estimate_frame_height(shape.text_frame, shape.width, sc)
                            <= shape.height), assembly._SPECS_MIN_SCALE))
    # B3: one size for every heading, never below 9pt.
    scale = max(min(scales), floor) if scales else 1.0
    if scale < 1.0:
        for shape in shapes:
            assembly._apply_font_scale(shape.text_frame, scale)


_SUMMARY_TILE_ROW = ("SummaryTile1", "SummaryTile2", "SummaryTile3", "SummaryTile4")
_SIDEBAR_STEP_LABELS = {"Reached a confirmation page": "Confirmation page"}
_PAREN_QUALIFIER_RE = re.compile(r"\s*\([^)]*\)")
_SUMMARY_EDGE_GAP = Emu(320040)   # 0.35in between the left column's content and the sidebar


AUTO_SIDEBAR_HEADLINE = "Qualified Shoppers, Selling Inventory"
AUTO_SIDEBAR_CAPTION = "From site visit to sale"
AUTO_BOTTOM_LINE = ("Streaming is putting in-market shoppers on {client}'s vehicle pages, and the "
                    "vehicles they viewed are selling.")


def _space_values_from_labels(slide, rows, right_edge):
    """The sidebar's value column is as wide as its widest MEASURED value
    ("$12.2M", "3,174") plus a gap, and every label starts after it -- a
    fixed 1.1in offset let a wide value run under its label (auto group
    one-sheet, 2026-11). One column for every row; labels shrink to the
    panel."""
    if not rows:
        return
    gap = int(0.12 * 914400)
    widths = []
    for value_shape, _label in rows:
        frame = value_shape.text_frame
        widths.append(int(assembly._widest_line_pt(frame, slide, 1.0) * assembly._EMU_PER_POINT)
                      + int(frame.margin_left) + int(frame.margin_right))
    column = max(max(widths) + gap, int(1.1 * 914400))
    for value_shape, label_shape in rows:
        value_shape.width = Emu(column - gap)
        label_shape.left = Emu(int(value_shape.left) + column)
        if right_edge is not None:
            label_shape.width = Emu(max(int(0.5 * 914400), right_edge - int(label_shape.left)))
        _shrink_to_one_line(label_shape, slide)


def _thread_mentions(thread, *words):
    text = " ".join(str(thread.get(k) or "") for k in ("head", "finding", "meaning")).lower()
    return any(w in text for w in words)


_GEO_THREAD_WORDS = ("zip", "geograph", "market", "dma", "county", "neighborhood", "area")


def is_location_thread(thread, locations):
    """A thread about ONE location's pages ("Springfield Driving Strong
    Intent", "Bethesda Free Trial Page Active") -- shown only when the rep
    turned on "Compare locations". A ZIP/geography thread that names a
    location is not one; neither is a Python story thread."""
    if not isinstance(thread, dict) or thread.get("kind") or not locations:
        return False

    def named(text):
        return {loc for loc in locations
                if re.search(rf"\b{re.escape(str(loc))}\b", str(text or ""), re.IGNORECASE)}
    heads = f"{thread.get('head') or ''} {thread.get('takeaway_head') or ''}"
    # Headed for a location, or a finding that sets two locations' pages side
    # by side ("1,399 visitors viewed the Springfield page and 627 reached
    # the Bethesda Free Trial page" under "Both Clubs Drawing Visitors").
    if not named(heads) and len(named(thread.get("finding"))) < 2:
        return False
    text = " ".join(str(thread.get(k) or "") for k in ("head", "finding")).lower()
    return not any(w in text for w in _GEO_THREAD_WORDS)


_PATH_THREAD_RE = re.compile(r"\b(?:every|each|all|full|whole|entire)\s+(?:\w+\s+)?(?:steps?|stages?)\b|"
                             r"\bpath\b", re.IGNORECASE)


def is_path_thread(thread):
    """A drafted thread about the goal path as a whole -- the one-sheet's
    own combined-path takeaway already says it. Story threads never are."""
    if not isinstance(thread, dict) or thread.get("kind"):
        return False
    return bool(_PATH_THREAD_RE.search(f"{thread.get('head') or ''} "
                                       f"{thread.get('takeaway_head') or ''}"))


def combined_path_takeaway(path, noun="goal"):
    """(head, detail) -- the one-sheet's takeaway for the combined path,
    standing in for per-location takeaways when "Compare locations" is off."""
    if not path:
        return None
    bullets = goal_path_bullets(path)
    detail = goal_path_headline(path, noun)
    if bullets and path[-1]["key"] == "confirmation":
        detail += " " + bullets[0]
    head = (f"Every {noun.title()} Step Reached" if len(path) == len(COMBINED_STEP_KEYS)
            else f"{noun.title()} Path Reached")
    return head, detail


def _is_trend_thread(thread):
    if thread.get("kind"):
        return thread["kind"] == "trend"
    if thread.get("protected") and _thread_mentions(thread, "week", "flight"):
        return True
    return _thread_mentions(thread, "week in a row", "weeks in a row", "week over week",
                            "week-over-week", "flight 1", "flight 2")


def _is_confirmation_thread(thread):
    if thread.get("kind"):
        return thread["kind"] == "confirmation"
    return _thread_mentions(thread, "confirmation page", "confirmation-page")


def summary_geo_line(attribution, delivery=None):
    """The one-sheet's single geography line -- the strongest qualifying ZIP
    when there is one, else where the campaign ran."""
    rows, _dropped, qualified = zip_slide_rows(attribution, limit=1)
    if qualified and rows:
        r = rows[0]
        # The top ZIP is the one that produced the most response (it is
        # ranked by attributed impressions), so that is what the line says.
        attributed = sum(z.attributed_impressions for z in attribution.by_zip or [])
        mine = next((z.attributed_impressions for z in attribution.by_zip or []
                     if z.label == r["zip"]), 0)
        if attributed and mine:
            return (f"Top ZIP: {r['area']} ({r['zip']}), {_pct(mine / attributed, 0)} of "
                    f"attributed impressions.")
        return f"Top ZIP: {r['area']} ({r['zip']}), {r['multiple']} the campaign average."
    names = bought_geo_labels(delivery) or _resolved_market_names(attribution)
    label = geography_label_from_names(names) if names else None
    return f"Geography: {label}." if label else None


def _summary_line_box(slide, like_name, name, text, left, top, width, height):
    """A one-line text box on the one-sheet, styled like an existing shape
    (copied XML, so font/colour match), with `text` in place."""
    like = _shape_or_none(slide, like_name)
    if like is None:
        return None
    el = copy.deepcopy(like._element)
    like._element.addnext(el)
    c_nv_pr = el.find(".//" + assembly.qn("p:cNvPr"))
    c_nv_pr.set("name", name)
    ids = [int(e.get("id")) for e in slide.shapes._spTree.iter(assembly.qn("p:cNvPr"))
           if str(e.get("id") or "").isdigit()]
    c_nv_pr.set("id", str(max(ids or [0]) + 1))
    box = _shape(slide, name)
    box.left, box.top, box.width, box.height = left, top, width, height
    _set_shape_text(box, text)
    return box


def fill_summary_slide(slide, attribution, delivery, client_name, threads,
                       accepted_optimizations, include_conversions=False, footnote=None,
                       cost_per_visit=None, goals=None, notes=None, vertical=None,
                       page_overrides=None, compare_locations=False, analyst_facts=None,
                       report_type=None):
    """report:summary (v0_9) -- the whole one-slide summary. `threads` is
    the model's own stored `draft["threads"]` array (the SAME shape
    `distribute_threads` already fans out for the full deck) -- no new
    drafting happens here, ever; that's what makes regenerating this later
    from a logged report a pure Python re-render. `accepted_optimizations`
    is `accepted_optimizations_from_report_json(report_json)`'s own
    return -- declined/watch-list candidates are excluded upstream, by
    construction, so they cannot reach BOTTOM_LINE. `footnote` is a plain
    string the CALLER supplies (e.g. app.py's own pixel-issue-window
    check); None (default) deletes the shape.

    St. James review, 2026-10-09 layout:
      * Tiles: impressions, visitors, attributed rate, and cost per site
        visitor when the "Include CPV" toggle supplied `cost_per_visit`
        (conversions join as a fifth tile when they're on). The Unique
        Visitor Rate tile is gone.
      * Sidebar: the confirmation pages, each with its own visitor count
        (else the goal path); a mini trend line; the bottom line, which
        LEADS with the trend whenever it qualifies.
      * One geography line and the device line under the takeaways.
      * Key takeaways never repeat the sidebar's headline or the trend the
        bottom line already states.
      * Fit: the client name keeps a margin from the sidebar, the subtitle
        gets the full width, and every sidebar label is shrunk to the
        panel -- nothing overlaps or runs off the slide.

    Auto dealer reports (`analyst_facts`, the logged facts.analyst; auto group
    review, 2026-11): the sidebar is "From site visit to sale" (`auto_sidebar_rows`)
    in place of the goal path, which counted URLs containing "vehicle", and
    no confirmation/checkout theme reaches the panel or the takeaways.
    """
    threads = [t for t in (threads or []) if isinstance(t, dict)]
    highlight_bullets, _takeaways, _whats_next = distribute_threads(threads)
    by_head = {str(t.get("head") or "").strip(): t for t in threads}

    period = report_period_label(attribution, delivery)
    kind = "Website Attribution Wrap-Up" if report_wrapup.is_wrap(report_type) else \
        "Website Attribution"
    subtitle = f"{kind} \u00b7 {period}" if period else kind
    name = clean_client_name(client_name or attribution.client_name)
    if not name:
        raise MissingTokenError("report:summary/CLIENT_NAME: not in the export and none supplied")
    values = {"CLIENT_NAME": name, "SUMMARY_SUBTITLE": subtitle}

    # --- Tiles ------------------------------------------------------------
    cpv = cpv_tile_value(cost_per_visit)
    tiles = [(_int(combined_headline_impressions(attribution, delivery)), "Impressions Delivered"),
             (_int(attribution.attributed_unique_visitors), "Site Visitors"),
             (_pct(attribution.attributed_rate), "Attributed Rate")]
    if include_conversions and getattr(attribution, "has_conversions", False):
        tiles.append((_int(attribution.attributed_conversions), "Conversions"))
    if cpv:
        tiles.append((cpv, CPV_TILE_LABEL))
    if len(tiles) == 5:
        _clone_tile(slide, "SummaryTile4", "SummaryTile5")
    names = [f"SummaryTile{n}" for n in range(1, len(tiles) + 1)]
    for n, (value, label) in enumerate(tiles, 1):
        values[f"SUMMARY_TILE_{n}_VALUE"] = value
        values[f"SUMMARY_TILE_{n}_LABEL"] = label
    if len(tiles) == 5:
        _set_shape_text(_shape(slide, "SummaryTile5Value"), tiles[4][0])
        _set_shape_text(_shape(slide, "SummaryTile5Label"), tiles[4][1])
    if len(tiles) != 4:
        span = list(_SUMMARY_TILE_ROW) + (["SummaryTile5"] if len(tiles) == 5 else [])
        _layout_tiles(slide, names, span)

    # --- Sidebar: the combined goal path (page visits per step) ----------
    auto = is_auto_report(vertical, analyst_facts)
    if auto:
        threads = [t for t in threads if not _is_confirmation_thread(t)]
        highlight_bullets = [(h, d) for h, d in highlight_bullets
                             if not _is_confirmation_thread(by_head.get(h, {"head": h, "finding": d}))]
        confirmations, path = [], []
    else:
        confirmations = confirmation_pages(attribution, goals, notes, vertical, page_overrides)
        path = goal_path_combined(attribution, goals, notes, vertical=vertical, delivery=delivery,
                                  overrides=page_overrides)
    stat_rows = [(_int(step["page_visits"]), step["step"]) for step in path][:4]
    caption = "Goal path (page views)"
    stages_on = page_stages_active(attribution) and not compare_locations and not analyst_facts
    if not stages_on and not auto and not compare_locations and not analyst_facts:
        # The Where Visitors Went slide's own sections (2026-12-17): its
        # leading section's share of page views, then that section's pages.
        section_rows = section_sidebar_rows(attribution, vertical)
        if section_rows:
            stat_rows, caption = section_rows[:4], SECTION_SIDEBAR_CAPTION
    dealer_types = stages_on and bool((getattr(attribution, "page_stages", None) or {}).get("dealer"))
    if stages_on and (not auto or dealer_types):
        # Page stages (phase 1): the sidebar shows the key-pages slide's own
        # stage numbers, so no two slides give the same pages two figures.
        stat_rows = stage_sidebar_rows(attribution)[:4]
        caption = ("Page visits by page type" if dealer_types else
                   OFFER_SIDEBAR_CAPTION if stat_rows and stat_rows[0][1] == OFFER_SIDEBAR_SHARE_LABEL
                   else STAGE_SIDEBAR_CAPTION)
    # B8 (wrap-up bank review, 2026-11-30): a confirmation count under
    # SMALL_COUNT_MIN (17 visitors on the bank's report) can't be the
    # one-sheet's headline; the next thread leads.
    confirmed = sum(int(c.get("visitors") or 0) for c in confirmations or [])
    small_confirmations = bool(confirmations) and confirmed < report_wrapup.SMALL_COUNT_MIN
    lead_thread = (None if small_confirmations else
                   next((t for t in threads if _is_confirmation_thread(t)), None)) or next(
        (t for t in threads if not _is_trend_thread(t) and not (
            small_confirmations and _is_confirmation_thread(t))), None)
    by_location = True   # the path rows: one size for every row (see the layout below)
    lead_head = (str(lead_thread.get("head")).strip() if lead_thread
                 else _lead_thread_head(threads))
    if auto and analyst_facts:
        stat_rows = auto_sidebar_rows(analyst_facts)[:4]
        caption = AUTO_SIDEBAR_CAPTION
        lead_head = AUTO_SIDEBAR_HEADLINE
    values["SIDEBAR_HEADLINE"] = lead_head or (
        "Visitors Reached Confirmation Pages" if confirmations and not small_confirmations
        else "What Stood Out")
    values["SIDEBAR_STAT_DETAIL"] = caption
    if stat_rows:
        values["SIDEBAR_STAT_VALUE"], values["SIDEBAR_STAT_LABEL"] = stat_rows[0]
    else:
        _delete_named_shapes(slide, "SidebarStatValue", "SidebarStatLabel", "SidebarStatDetail")
    for n in range(1, 4):
        if n < len(stat_rows):
            values[f"SIDEBAR_SUB_{n}_VALUE"], values[f"SIDEBAR_SUB_{n}_LABEL"] = stat_rows[n]
        else:
            _delete_named_shapes(slide, f"SidebarSub{n}Value", f"SidebarSub{n}Label")

    # --- Bottom line: the trend leads when it qualifies -------------------
    trend = trend_facts(attribution, delivery)
    trend_line = trend_sentence(trend)
    meaning = (_lead_thread_meaning([t for t in threads if not _is_trend_thread(t)])
               or _lead_thread_meaning(threads))
    bottom = " ".join(x for x in (trend_line, meaning) if x) or (
        "This period's campaign performance is summarized above.")
    if auto and analyst_facts and stat_rows:
        # The sidebar's figures already tell the story; the bottom line
        # says what they add up to.
        bottom = AUTO_BOTTOM_LINE.format(client=name)
    bottom += accepted_optimizations_clause(accepted_optimizations)
    values["BOTTOM_LINE"] = cap_words_at_sentence(_cap_sentences(bottom))

    # --- Key takeaways: never the sidebar headline, never the trend the
    # bottom line already leads with ---------------------------------------
    skip_heads = {_norm_head(lead_head)} if lead_head else set()
    # The deck's own highlights first (same rank), then any other drafted
    # thread with a finding -- the one-sheet has room the four-slot cap
    # doesn't, and a fresh finding beats repeating the bottom line.
    candidates = list(highlight_bullets) + [
        (str(t.get("head")).strip(), str(t.get("finding")).strip()) for t in threads
        if str(t.get("head") or "").strip() and str(t.get("finding") or "").strip()
        and str(t.get("head")).strip() not in {h for h, _d in highlight_bullets}]
    # Then the threads that close on a meaning alone (a retargeting thread
    # with no finding), a small count last: a figure-bearing line beats an
    # empty slot (follow-ups, 2026-12-01).
    listed = {h for h, _d in candidates}
    closing = [t for t in threads if str(t.get("head") or "").strip()
               and str(t.get("head")).strip() not in listed
               and not str(t.get("finding") or "").strip()
               and re.search(r"\d", str(t.get("meaning") or ""))]
    candidates += [(str(t["head"]).strip(), str(t["meaning"]).strip()) for t in closing]
    if not compare_locations:
        # Per-location threads only with "Compare locations" on; the
        # combined path takes their place (St. James follow-ups).
        locations = goal_locations(goals, notes, attribution, delivery)
        candidates = [(h, d) for h, d in candidates
                      if not is_location_thread(by_head.get(h, {"head": h, "finding": d}),
                                                locations)]
        combined = None if stages_on else combined_path_takeaway(path, path_noun(goals, notes))
        if combined and locations:
            # A drafted thread restating the whole path ("Membership Path
            # Reached at Every Step") would say the same thing twice.
            candidates = [(h, d) for h, d in candidates
                          if not is_path_thread(by_head.get(h, {"head": h, "finding": d}))]
            candidates.insert(0, combined)
    if str(summary_geo_line(attribution, delivery) or "").startswith("Top ZIP"):
        # The geography line already names the top ZIP.
        # Any ZIP thread, drafted or Python's -- the line names the top ZIP.
        candidates = [(h, d) for h, d in candidates
                      if (by_head.get(h) or {}).get("kind") != "geo"
                      and not re.search(r"\bzips?\b", f"{h} {d}", re.IGNORECASE)]
    # A count too small to lead (B8) is never a one-sheet takeaway: a
    # computed fact takes the slot instead.
    pairs = [(h, d) for h, d in candidates
             if _norm_head(h) not in skip_heads
             and not (by_head.get(h) or {}).get("small_count")
             and not (small_confirmations and _is_confirmation_thread(
                 by_head.get(h, {"head": h, "finding": d})))
             and not (trend_line and _is_trend_thread(by_head.get(h, {})))][:3]
    if len(pairs) < SUMMARY_TAKEAWAY_SLOTS:
        # A one-sheet always fills its three takeaways: computed facts take
        # the slots the threads left, never a blank row.
        on_slide = " ".join([f"{h} {d}" for h, d in pairs]
                            + [str((lead_thread or {}).get("finding") or ""), bottom])
        for pair in summary_fallback_takeaways(attribution, delivery, name, covered=on_slide):
            if len(pairs) >= SUMMARY_TAKEAWAY_SLOTS:
                break
            pairs.append(pair)

    footnote = " ".join(x for x in (footnote, estimated_periods_note(attribution),
                                    impression_basis_note(attribution, delivery, "delivery"))
                        if x) or None
    if footnote:
        values["SUMMARY_FOOTNOTE"] = footnote
    else:
        _delete_named_shapes(slide, "SummaryFootnote")

    # --- Sidebar second block: the mini trend line (device split without one)
    sidebar = _shape_or_none(slide, "SidebarPanel")
    second_header = _shape_or_none(slide, "SidebarSecondHeader")
    # A campaign that ran in flights draws its flights, one bar each (bank
    # wrap-up review, 2026-12-17); any other campaign keeps the weekly line.
    by_flight = report_wrapup.by_flight_facts(attribution, delivery)
    mini, mini_header = None, "Attributed rate by week"
    if second_header is not None and by_flight:
        mini = report_charts.render_week_bars(
            [f["dates"] for f in by_flight["flights"]], [f["rate"] for f in by_flight["flights"]],
            Emu(2651760), Emu(1143000), on_dark=True,
            rotate=len(by_flight["flights"]) > 3)
        mini_header = "Attributed rate by flight"
    if second_header is not None and mini is None:
        mini = trend_chart_png(attribution, delivery, Emu(2651760), Emu(1143000), compact=True,
                               on_dark=True)
    # The smartphone line is gone from the one-sheet (2026-12-17): neither a
    # proof line nor a sidebar block.
    device, device_text = None, None
    if mini:
        values["SIDEBAR_SECOND_HEADER"] = mini_header
        _delete_named_shapes(slide, "SidebarSecondValue", "SidebarSecondUnit", "SidebarSecondDetail")
    elif device:
        values["SIDEBAR_SECOND_HEADER"] = "Device Split"
        values["SIDEBAR_SECOND_VALUE"] = f"{device['share'] * 100:.0f}%"
        values["SIDEBAR_SECOND_DETAIL"] = DEVICE_STAT_LABEL.format(device=device["device"])
        _delete_named_shapes(slide, "SidebarSecondUnit")
        device_text = None   # already in the sidebar
    else:
        _delete_named_shapes(slide, "SidebarSecondHeader", "SidebarSecondValue",
                             "SidebarSecondUnit", "SidebarSecondDetail", "SidebarDivider")

    _fill_tokens(slide, values)
    _fill_summary_takeaways(slide, pairs)

    # --- Geometry ---------------------------------------------------------
    inch = 914400
    content_right = (int(sidebar.left) - int(_SUMMARY_EDGE_GAP)) if sidebar is not None else None
    title = _shape_or_none(slide, "SummaryClientName")
    subtitle_shape = _shape_or_none(slide, "SummarySubtitle")
    if content_right is not None:
        for shape in (title, subtitle_shape):
            if shape is not None:
                shape.width = Emu(content_right - int(shape.left))
    _shrink_to_one_line(title, slide)
    _shrink_to_one_line(subtitle_shape, slide)

    sidebar_right = None
    if sidebar is not None:
        sidebar_right = int(sidebar.left) + int(sidebar.width) - int(0.3 * inch)

    def place(shape_name, top, height=None):
        shape = _shape_or_none(slide, shape_name)
        if shape is not None:
            shape.top = Emu(int(top * inch))
            if height is not None:
                shape.height = Emu(int(height * inch))
        return shape

    place("SidebarHeadline", 0.94, 0.62)
    place("SidebarStatDetail", 1.62, 0.26)
    stat_tops = (1.92, 2.34, 2.74, 3.14)
    value_rows = []
    pairs_of_shapes = [("SidebarStatValue", "SidebarStatLabel")] + [
        (f"SidebarSub{n}Value", f"SidebarSub{n}Label") for n in range(1, 4)]
    for (value_name, label_name), top in zip(pairs_of_shapes, stat_tops):
        value_shape = place(value_name, top)
        label_shape = place(label_name, top + 0.07)
        if value_shape is not None and label_shape is not None:
            label_shape.left = Emu(int(value_shape.left) + int((1.1 if by_location else 0.8) * inch))
            if sidebar_right is not None:
                label_shape.width = Emu(sidebar_right - int(label_shape.left))
            if by_location:
                # One size for every row, so "1,399 / 616" and "352" read as
                # the same kind of figure.
                for shape, size in ((value_shape, 18), (label_shape, 11)):
                    for para in shape.text_frame.paragraphs:
                        for run in para.runs:
                            run.font.size = assembly.Pt(size)
                    shape.text_frame.word_wrap = False
                value_rows.append((value_shape, label_shape))
            else:
                _shrink_to_one_line(label_shape, slide)
                _fit_value_before_label(slide, value_name, label_name)
    _space_values_from_labels(slide, value_rows, sidebar_right)
    place("SidebarDivider", 3.62)
    place("SidebarSecondHeader", 3.78, 0.25)
    if mini and second_header is not None:
        slide.shapes.add_picture(io.BytesIO(mini), second_header.left, Emu(int(4.10 * inch)),
                                 Emu(2651760), Emu(1143000))
    else:
        place("SidebarSecondValue", 4.12)
        place("SidebarSecondDetail", 4.57)
    place("BottomLineHeader", 5.45, 0.25)
    bottom_shape = place("BottomLine", 5.78, 1.42)
    if bottom_shape is not None and sidebar_right is not None:
        bottom_shape.width = Emu(sidebar_right - int(bottom_shape.left))

    # One geography line, and the device line when the sidebar didn't take it.
    anchor = _shape_or_none(slide, "TakeawaysHeader")
    sites = site_facts(attribution, None, name)
    site_line = sites["one_sheet_line"] if sites else None
    strip_lines = [x for x in (summary_geo_line(attribution, delivery), site_line or device_text) if x]
    if anchor is not None and content_right is not None:
        for k, text in enumerate(strip_lines[:2]):
            box = _summary_line_box(slide, "SummarySubtitle", f"SummaryContextLine{k + 1}",
                                    text, anchor.left, Emu(int((6.38 + 0.3 * k) * inch)),
                                    Emu(content_right - int(anchor.left)), Emu(int(0.28 * inch)))
            if box is not None:
                _shrink_to_one_line(box, slide)
    footnote_shape = _shape_or_none(slide, "SummaryFootnote")
    if footnote_shape is not None and content_right is not None:
        footnote_shape.top = Emu(int(7.02 * inch))
        footnote_shape.width = Emu(content_right - int(footnote_shape.left))
        _shrink_to_one_line(footnote_shape, slide, min_pt=REPORT_FOOTNOTE_MIN_FONT_PT)
    for shape_name in ("BottomLine", "SidebarStatDetail"):
        _fit_wrapped(_shape_or_none(slide, shape_name), slide)
    # The headline stays on one line over the stats -- wrapped, it ran into
    # the caption under it.
    _shrink_to_one_line(_shape_or_none(slide, "SidebarHeadline"), slide,
                        max_width_emu=Emu(sidebar_right - int(_shape(slide, "SidebarHeadline").left))
                        if sidebar_right is not None and _shape_or_none(slide, "SidebarHeadline")
                        else None)


_CS_TILE_ROW = ("CsTile1", "CsTile2", "CsTile3", "CsTile4", "CsTile5")


def _case_study_zip_narrative(rows):
    """(headline, body) for CS_COL_3, from `top_zip_rows`'s own rows --
    the SAME "outperformer" rule the full zip_analysis slide uses (rate
    strictly above campaign average AND real volume), condensed to the
    single strongest one. (None, None) when nothing in the table actually
    beat the average -- the case study leads with a real outperformer or
    it doesn't run this column's own headline claim at all."""
    outperformers = [r for r in (rows or []) if r["outperformer"]]
    if not outperformers:
        return None, None
    lead = outperformers[0]
    headline = f"{lead['area']} led at {lead['rate']}"
    body = (f"ZIP {lead['zip']} ({lead['area']}) delivered the strongest response at "
           f"{lead['rate']} attributed -- {lead['multiple']} the campaign average.")
    return headline, body


def fill_case_study_slide(slide, attribution, delivery, threads, accepted_optimizations,
                          client_name, vertical=None, white_label=True):
    """report:case_study (v0_9) -- the vault-bound case study. Facts-only
    contract applies with full force here: every number is Python-computed
    from the same export a full report already used, never re-derived by a
    model. White-labeled by DEFAULT (`white_label=True`) -- "Name the
    client" is an explicit, opt-in caller choice (app.py), never assumed.

    White-label mode changes CS_EYEBROW/CS_HEADLINE structurally (not a
    redaction of the named-mode text -- genuinely different content), then
    sweeps every OTHER composed string through `white_label_text` as a
    safety net, since a thread's own `finding`/`meaning` (model output,
    drawn from real notes) can mention the client by name even when this
    function's own Python composition never does.
    """
    name = clean_client_name(client_name or attribution.client_name)
    if not name:
        raise MissingTokenError("report:case_study/CS_HEADLINE: not in the export and none supplied")
    # When the campaign ran -- the delivery file's flights when it has them.
    period_start, period_end = report_period(attribution, delivery)
    period = report_period_label(attribution, delivery)

    def short_date(d):
        return f"{d.month}/{d.day}/{d.strftime('%y')}" if d else None
    date_range = (f"{short_date(period_start)} - {short_date(period_end)}"
                 if period_start and period_end else None)

    values = {}
    if white_label:
        values["CS_EYEBROW"] = (f"{white_label_vertical_noun(vertical).upper()} CASE STUDY"
                                + (f" | {date_range}" if date_range else ""))
        # Falls back to a fact-only claim rather than raising when there's
        # no drafted thread at all (a report generated before a narrative
        # existed, or one whose draft call failed) -- same "degrade, don't
        # block" rule fill_summary_slide's own BOTTOM_LINE/SIDEBAR_HEADLINE
        # already follow. Found via a test scenario using an empty stub
        # draft (2026-09-15): raising here meant "Create case study" had no
        # working path at all for such a report.
        values["CS_HEADLINE"] = (_lead_thread_head(threads)
                                 or f"{_pct(attribution.attributed_rate)} Attributed Response Rate")
    else:
        values["CS_EYEBROW"] = "STREAMING OTT" + (f" | {date_range}" if date_range else "")
        values["CS_HEADLINE"] = name

    subhead_parts = [
        f"{_int(combined_headline_impressions(attribution, delivery))} impressions delivered",
        f"{_int(attribution.attributed_unique_visitors)} attributed visitors",
    ]
    if period:
        subhead_parts.append(period)
    values["CS_SUBHEAD"] = " · ".join(subhead_parts)

    # Tiles 1/2 are fixed; 3 (cost per visitor) is conditional on a linked
    # proposal's own budget; 4/5 are the export's top two intent classes --
    # the same deterministic ranking the summary slide's sidebar uses.
    values["CS_TILE_1_VALUE"] = _pct(attribution.attributed_rate)
    values["CS_TILE_1_LABEL"] = "Attributed Rate"
    values["CS_TILE_2_VALUE"] = _int(attribution.attributed_unique_visitors)
    values["CS_TILE_2_LABEL"] = "Unique Visitors"

    blank_tiles = set()
    budget = getattr(attribution, "_case_study_budget", None)  # see build_case_study_slide
    if budget and attribution.attributed_unique_visitors:
        values["CS_TILE_3_VALUE"] = _money(budget / attribution.attributed_unique_visitors)
        values["CS_TILE_3_LABEL"] = "Cost Per Visitor"
    else:
        blank_tiles.add("CsTile3")

    intent_rows = intent_summary_rows(attribution)
    for offset, tile_n in ((0, 4), (1, 5)):
        if offset < len(intent_rows):
            row = intent_rows[offset]
            values[f"CS_TILE_{tile_n}_VALUE"] = row["share"]
            values[f"CS_TILE_{tile_n}_LABEL"] = row["label"]
        else:
            blank_tiles.add(f"CsTile{tile_n}")

    # Column 1 -- where visitors went. Reuses the SAME deterministic
    # narrative the full url_report slide falls back to when no Claude
    # narrative override was supplied, so this column never invents a
    # second voice for the same fact.
    url_rows = top_url_rows(attribution)
    if not intent_rows or not url_rows:
        raise MissingTokenError("report:case_study/CS_COL_1: the export has no URL/intent "
                                "breakdown to build this column from")
    top_intent = intent_rows[0]
    values["CS_COL_1_LABEL"] = "WHERE THEY WENT"
    values["CS_COL_1_HEADLINE"] = f"{top_intent['share']} {top_intent['label']}"
    values["CS_COL_1_BODY"] = _url_intent_narrative(intent_rows, url_rows)

    # Column 2 -- how visitors responded. Same reuse of the response-
    # profile slide's own deterministic fallback narrative.
    recency = recency_facts(attribution)
    referral = referral_facts(attribution)
    day_of_week = day_of_week_facts(attribution)
    if recency is None or referral is None:
        raise MissingTokenError("report:case_study/CS_COL_2: the export has no recency/referral "
                                "breakdown to build this column from")
    values["CS_COL_2_LABEL"] = "HOW THEY RESPONDED"
    if referral.get("direct_share"):
        values["CS_COL_2_HEADLINE"] = f"{_pct(referral['direct_share'], 1)} Direct"
    else:
        values["CS_COL_2_HEADLINE"] = f"{_pct(recency['share_within_0_3_days'], 1)} Responded Fast"
    values["CS_COL_2_BODY"] = _response_profile_narrative(recency, referral, day_of_week)

    # Column 3 -- where it worked best, plus an accepted-optimization note
    # (accepted-only, by construction -- see _accepted_optimization_texts).
    zip_rows, _dropped = top_zip_rows(attribution)
    col3_headline, col3_body = _case_study_zip_narrative(zip_rows)
    if not col3_headline:
        raise MissingTokenError("report:case_study/CS_COL_3: no zip code beat the campaign "
                                "average on meaningful volume to lead this column with")
    values["CS_COL_3_LABEL"] = "WHERE IT WORKED BEST"
    values["CS_COL_3_HEADLINE"] = col3_headline
    values["CS_COL_3_BODY"] = col3_body
    note = _optimization_col_note(accepted_optimizations)
    if note:
        values["CS_COL_3_NOTE"] = note
    else:
        _delete_named_shapes(slide, "CsCol3Note")

    takeaway = _lead_thread_meaning(threads) or "This campaign delivered measurable results."
    values["CS_TAKEAWAY"] = takeaway
    values["CS_SOURCE"] = f"Source: Premion Website Attribution data{f', {period}' if period else ''}."

    if white_label:
        # CS_EYEBROW is pure Python composition (vertical noun + date) and
        # never carries model text -- the only key skipped. CS_HEADLINE is
        # deliberately NOT skipped: it's a model-drafted thread `head`
        # (real 2026-09-15 finding, testing this against a thread whose own
        # head named the client -- "Mattress Warehouse saw strong response"
        # shipped unredacted the first time this was written, since the
        # branch above treats CS_HEADLINE as "already the white-label
        # content" when it's really just "not the bare client name," which
        # isn't the same guarantee).
        for key in list(values.keys()):
            if key == "CS_EYEBROW":
                continue
            values[key] = white_label_text(values[key], name)

    _fill_tokens(slide, values)
    if blank_tiles:
        _reflow_tile_row(slide, blank_tiles, tile_names=_CS_TILE_ROW)


def build_summary_slide(template_path, output_path, *, attribution, delivery, client_name,
                        threads, accepted_optimizations, include_conversions=False, footnote=None,
                        cost_per_visit=None, goals=None, notes=None, vertical=None,
                        page_overrides=None, compare_locations=False, analyst_facts=None,
                        report_type=None, ott=None):
    """The one-slide summary deliverable -- report:summary, isolated via
    `build_single_slide`. Never makes an API call; `threads` is always a
    STORED value (a fresh report's own draft, or a logged report's `report_
    json["draft"]["threads"]` on the regenerate-later path)."""
    return build_single_slide(template_path, "report:summary", output_path, lambda slide: (
        fill_summary_slide(slide, with_offer_pages(attribution, ott), delivery, client_name, threads,
                          accepted_optimizations, include_conversions=include_conversions,
                          footnote=footnote, cost_per_visit=cost_per_visit, goals=goals,
                          notes=notes, vertical=vertical, page_overrides=page_overrides,
                          compare_locations=compare_locations, analyst_facts=analyst_facts,
                          report_type=report_type)))


def build_case_study_slide(template_path, output_path, *, attribution, delivery, threads,
                           accepted_optimizations, client_name, vertical=None,
                           white_label=True, budget=None, ctv_cost=None):
    """The vault-bound case-study deliverable -- report:case_study,
    isolated via `build_single_slide`. `budget` (a linked proposal's own
    full-flight total, or None) drives CS_TILE_3's conditional cost-per-
    visitor -- threaded through as a private attribute on `attribution`
    rather than a new `fill_case_study_slide` parameter of its own, since
    it's the one value on this slide that comes from neither the export
    nor the threads and every other value-source on this slide already
    hangs off `attribution`/`delivery`.

    `ctv_cost` (Phase 8's CPV split -- `compute_cost_per_visit`'s own
    `ctv_cost` key, the CTV/OTT-only spend, never blended with retargeting)
    takes PRECEDENCE over `budget` when both are supplied, since "never
    blended" is a hard rule for this figure and `budget` alone is a
    proposal's full-flight total, which may include retargeting dollars.
    `budget` alone (the pre-Phase-8 behavior) is the fallback for a caller
    that hasn't wired the split -- nothing already shipping changes
    behavior for a report with no retargeting product in play, since CTV
    cost and blended budget are the same number there anyway."""
    attribution = types.SimpleNamespace(**vars(attribution))
    attribution._case_study_budget = ctv_cost if ctv_cost is not None else budget
    return build_single_slide(template_path, "report:case_study", output_path, lambda slide: (
        fill_case_study_slide(slide, attribution, delivery, threads, accepted_optimizations,
                             client_name, vertical=vertical, white_label=white_label)))


def _shrink_bullet_box_to_fit(slide, shape_name):
    """Measured shrink-to-fit for a bullet box, by real shape NAME --
    HIGHLIGHTBullets, TAKEAWAYBullets, WhatsNextBullets. Real finds
    (2026-09-11, rendering WAEPA), in two rounds: first What's Next
    overflowed (it has no cap -- the rework's own "every action" rule
    means a multi-goal report routinely produces more items than a single-
    goal one does); the first fix assumed HIGHLIGHTBullets/TAKEAWAYBullets
    were safe because they're capped at 4 and the template's own paragraph
    slots are sized for that many -- WRONG, a second render (4 real,
    substantial takeaways, not the earlier draft's shorter ones) overflowed
    TAKEAWAYBullets too. The cap bounds ITEM COUNT, not the text each item
    actually carries -- a real takeaway can run several lines. All three
    boxes get the same treatment now, not just the one that overflowed
    first.

    Reuses `assembly.fit_text_frame` -- the SAME measured shrink Campaign
    Specs and the case-study flatten pass already use -- rather than
    building a second one. Deliberately unconditional (not gated on the
    shape carrying its own `<a:normAutofit>`, the way `assembly.py`'s own
    `_apply_flattened_fit` is): none of these three boxes were authored
    with autofit at all, so gating on it would just never fire.
    """
    shape = assembly._find_shape_by_name(slide.shapes, shape_name)
    if shape is None or shape.height is None or shape.width is None:
        return
    body_pr = shape.text_frame._txBody.find(assembly.qn("a:bodyPr"))
    t_ins = assembly._inset(body_pr, "tIns", assembly._DEFAULT_CELL_INSET) if body_pr is not None else assembly._DEFAULT_CELL_INSET
    b_ins = assembly._inset(body_pr, "bIns", assembly._DEFAULT_CELL_INSET) if body_pr is not None else assembly._DEFAULT_CELL_INSET
    l_ins = assembly._inset(body_pr, "lIns", assembly._DEFAULT_SIDE_INSET) if body_pr is not None else assembly._DEFAULT_SIDE_INSET
    r_ins = assembly._inset(body_pr, "rIns", assembly._DEFAULT_SIDE_INSET) if body_pr is not None else assembly._DEFAULT_SIDE_INSET
    available = int((shape.height - t_ins - b_ins) * assembly._FLATTENED_FIT_MARGIN)
    width = shape.width - l_ins - r_ins
    if available > 0 and width > 0:
        assembly.fit_text_frame(shape.text_frame, available, width)


def _place_image(slide, region_shape, label_shape, png_bytes):
    """Place png_bytes into region_shape's footprint, then delete BOTH the
    region rectangle and its label -- README's own two-shape convention.
    Does nothing (leaving both template shapes in place) when there's
    nothing to plot, matching assembly.place_targeting_map's own
    None-does-nothing rule -- a slide with no chart data at all is a
    template defect worth seeing, not one this silently patches over."""
    if not png_bytes:
        return
    left, top, width, height = region_shape.left, region_shape.top, region_shape.width, region_shape.height
    slide.shapes.add_picture(io.BytesIO(png_bytes), left, top, width, height)
    region_shape._element.getparent().remove(region_shape._element)
    label_shape._element.getparent().remove(label_shape._element)


# ---------------------------------------------------------------------------
# Wrap-up reports (wrap-up bank review, 2026-11-30): one context, computed
# once, that both the drafting facts and the deck read -- the momentum
# weeks, the region delivery tables, the ZIP-group rollups, retargeting
# banner sets and the roadmap's candidates. See report_wrapup.py.
# ---------------------------------------------------------------------------
def action_page_counts(attribution):
    """(action page visits, confirmation visitors) -- the "ready to act"
    group and the confirmation pages, from the key pages grouping (or the
    page stages' Act stage when there's no such group)."""
    kp = key_pages_facts(attribution)
    acts = sum(r["page_visits"] for r in kp["rows"] if r["key"] == "ready")
    confirms = sum(r["page_visits"] for r in kp["rows"] if r["key"] == "confirmation")
    if page_stages_active(attribution):
        # The deck's Where Visitors Went shows the stages: cite its Act row.
        facts = stage_facts(attribution)
        acts = sum(s["visits"] for s in facts["stages"] if s["name"] == "Act") or acts
    if not confirms:
        confirms = sum(int(p.get("visitors") or 0) for p in confirmation_pages(attribution) or [])
    return acts, confirms


def zip_plan_facts(attribution, delivery=None):
    """The ZIP plan for the next campaign (zip_plan.plan) from the report's
    own ZIP rows, from the campaign's third month or third flight; None
    before that, with no ZIP rows, or when a group would be under five ZIP
    codes. Carries "period_label" ("four flights", "three months") and
    "next_word" ("campaign" at a wrap-up's end, else "flight")."""
    if attribution is None or not zip_plan_module.applies(delivery, attribution):
        return None
    rows = [(r.label, r.delivered_impressions, r.attributed_impressions)
            for r in (attribution.by_zip or [])]
    plan = zip_plan_module.plan(rows, attribution.attributed_rate or 0.0,
                                place_of=zip_place_name)
    if plan is None:
        return None
    flights, months = zip_plan_module.periods_on_air(delivery, attribution)
    n, noun = (flights, "flight") if flights >= zip_plan_module.PLAN_MIN_PERIODS else (months, "month")
    plan["period_label"] = f"{report_wrapup.NUMBER_WORDS.get(n, n)} {noun}s"
    return plan


def wrapup_context(attribution, delivery=None, ott=None, report_type=None, zip_groups=None,
                   client_name=None, campaign_attributions=None):
    """Everything the wrap-up slides and facts need, computed once."""
    groups = zip_groups_module.from_dict(zip_groups)
    client_name = client_name or getattr(attribution, "client_name", None)
    ctx = {"report_type": report_type or None, "wrap": report_wrapup.is_wrap(report_type),
           "groups": groups}
    # A wrap-up for a campaign that ran in flights shows each flight, not
    # each week (by_flight_facts); the weekly momentum slide is for a
    # campaign that ran straight through.
    ctx["by_flight"] = (report_wrapup.by_flight_facts(attribution, delivery)
                        if ctx["wrap"] else None)
    ctx["momentum"] = (report_wrapup.momentum_facts(attribution, delivery, ott, report_type)
                       if report_wrapup.momentum_applies_to(report_type)
                       and not ctx["by_flight"] else None)
    ctx["region_tables"] = (report_wrapup.region_delivery_tables(delivery, attribution, groups)
                            if delivery is not None else [])
    ctx["region_delivery_in_full"] = report_wrapup.delivered_in_full(delivery, ctx["region_tables"])
    ctx["regions"] = (report_wrapup.region_performance_facts(attribution, groups,
                                                             campaign_attributions)
                      if groups is not None else None)
    ctx["branches"] = (report_wrapup.branch_response_facts(attribution, groups)
                       if groups is not None else None)
    ctx["banner_sets"] = report_wrapup.banner_sets(ott, client_name) if ott is not None else []
    ctx["zip_plan"] = zip_plan_facts(attribution, delivery)
    ctx["roadmap_candidates"] = []
    if ctx["wrap"]:
        acts, confirms = action_page_counts(attribution)
        tracked = bool(getattr(attribution, "has_conversions", False)) or bool(
            getattr(ott, "has_actions", False))
        ctx["roadmap_candidates"] = report_wrapup.roadmap_candidates(
            momentum=ctx["momentum"], zip_summary=zip_group_summary(attribution),
            zip_plan=ctx["zip_plan"],
            banner_contrast=report_wrapup.banner_set_contrast(ctx["banner_sets"]),
            conversions_tracked=tracked, action_visits=acts, confirmation_visitors=confirms)
    return ctx


def region_geography_basis(delivery, wrapup=None):
    """{"basis": "zip_regions", "regions": [...], "response_by_region",
    "note"} when the campaign's geography is the client's own ZIP regions --
    a ZIP-group file's regions, else two or more named Zip Option lines in
    the delivery export -- and None otherwise. `response_by_region` is true
    only with a ZIP-group file: the delivery export's lines carry delivery
    by region, never response."""
    rows = ((wrapup or {}).get("regions") or {}).get("rows") or []
    if rows:
        return {"basis": "zip_regions", "regions": [r["region"] for r in rows],
                "response_by_region": True,
                "note": ("Geography threads (highlights and takeaways) name these regions, with "
                         "the figures in wrapup.regions; never a DMA market.")}
    lines = [l for l in (_get(delivery, "campaign_lines") or []) if l.get("geo")]
    names = []
    for line in lines:
        if line["geo"] not in names:
            names.append(line["geo"])
    # NAMED regions only: "Primary Zip List" / "Secondary Zip List" (a
    # plumbing client) and priority tiers are list labels, not places a
    # client would read as its geography.
    named = [n for n in names if not _GENERIC_GEO_WORDS.search(
        re.sub(r"\bzips?\b", "", n, flags=re.IGNORECASE))]
    if _get(delivery, "zip_option_geos") and len(named) >= 2:
        return {"basis": "zip_regions", "regions": [report_wrapup.region_display(n) for n in names],
                # No note for the model: the rule is enforced in code, and
                # telling it cost unrelated threads in the live suite.
                "response_by_region": False}
    return None


def wrapup_facts(ctx):
    """The drafting facts' wrap-up section: every figure a wrap-up sentence
    or roadmap card may cite. None when nothing applies."""
    if not ctx:
        return None
    out = {"report_type": ctx["report_type"]}
    if ctx.get("by_flight"):
        out["by_flight"] = report_wrapup.by_flight_payload(ctx["by_flight"])
    if ctx["momentum"]:
        out["weekly_momentum"] = report_wrapup.momentum_payload(ctx["momentum"])
    if ctx["regions"]:
        r = ctx["regions"]
        out["regions"] = {"noun": r["noun"],
                          "rows": [{"region": x["group"], "impressions": x["delivered"],
                                    "attributed_impressions": x["attributed"],
                                    "attributed_rate": round(x["rate"], 4),
                                    "vs_campaign": round(x["multiple"], 2) if x["multiple"] else None,
                                    "impression_share": round(x["impression_share"], 4),
                                    "response_share": round(x["response_share"], 4)}
                                   for x in r["rows"]],
                          "tiers": [{"tier": t["tier"], "attributed_rate": round(t["rate"], 4)}
                                    for t in r["tiers"]],
                          "summary": r["headline"] + " " + r["narrative"],
                          "note": r["footnote"]}
    if ctx["branches"]:
        b = ctx["branches"]
        out["branch_areas"] = {"noun": b["area"], "count": b["count"],
                               "at_1_5x_or_better": b["strong_count"],
                               "summary": b["headline"] + " " + b["narrative"]}
    if ctx["region_tables"]:
        out["delivery_by_region"] = [
            {"campaign": t["title"], "rows": [{k: r[k] for k in ("geo", "delivered", "households")}
                                              | {"frequency": round(r["frequency"] or 0, 1)}
                                              for r in t["rows"]],
             "total_frequency": round(t["total"]["frequency"] or 0, 1)}
            for t in ctx["region_tables"]]
    if ctx["banner_sets"]:
        out["retargeting_banner_sets"] = [{"set": s["label"], "impressions": s["impressions"],
                                           "clicks": s["clicks"], "ctr": round(s["ctr"], 5)}
                                          for s in ctx["banner_sets"]]
    if ctx["wrap"]:
        out["roadmap"] = {"candidates": [{k: c[k] for k in ("id", "headline", "why", "how", "facts")}
                                         for c in ctx["roadmap_candidates"]]}
    return out
