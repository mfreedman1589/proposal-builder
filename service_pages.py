"""Service and parts pages on a dealer's site (pure: no Streamlit, no DB).

The Auto-Sales Analyst's page categories (analyst_categories.py) keep a
"Service" category, but it misses service pages whose address does not say
"service" (a quick-lane appointment form, an oil-change or tire page) and
files a store's service specials under offers. The group and account
reports count service as its own page type beside new and used, so they
read a page's address here first:

    scheduling   the address names scheduling or an appointment
    specials     a service or parts page whose address says "special"
    parts        a service or parts page whose address says "parts"
    center       every other service page (service, repair, quick lane,
                 oil change, tires, brakes, battery, maintenance, collision)

A vehicle page, a form's confirmation page, the homepage and a blog or
research page are never service pages, whatever their address says.
Accessories pages are not service pages.
"""
import re
from urllib.parse import urlparse

import analyst_categories

SCHEDULING, CENTER, SPECIALS, PARTS = "scheduling", "center", "specials", "parts"
KINDS = (SCHEDULING, CENTER, SPECIALS, PARTS)
LABELS = {SCHEDULING: "Schedule service", CENTER: "Service center and repair",
          SPECIALS: "Service and parts specials", PARTS: "Parts"}
TILE_LABELS = {SCHEDULING: "On scheduling pages", CENTER: "On service center and repair pages",
               SPECIALS: "On service and parts specials", PARTS: "On parts pages"}
CATEGORY = "Service"

# "appmt" is how one common site platform spells its appointment forms
# (serviceappmt, quicklaneappmt).
_SCHEDULING = re.compile(r"schedul|appointment|appt|appmt")
_SERVICE = re.compile(r"servic|repair|quick-?lane|oil-?change|(?<![a-z])tires?(?![a-z])|brake|"
                      r"battery|maint|collision|body-?shop")
_NEVER = ("New VDP", "Used VDP", "Online Conversions", "Homepage")


def _path(url):
    text = str(url or "")
    try:
        return urlparse(text if "://" in text else "http://" + text).path.lower()
    except Exception:                                                     # noqa: BLE001
        return text.lower()


def service_kind(url):
    """One of KINDS for a service or parts page, else None."""
    if analyst_categories.is_research_page(url):
        return None
    if analyst_categories.categorize(url) in _NEVER:
        return None
    path = _path(url)
    if _SCHEDULING.search(path):
        return SCHEDULING
    parts = "parts" in path
    if not (parts or _SERVICE.search(path)):
        return None
    if "special" in path:
        return SPECIALS
    return PARTS if parts else CENTER


def category(url):
    """A dealer page's type for the group and account reports: "Service" for
    a service or parts page, else the Analyst's own category."""
    return CATEGORY if service_kind(url) else analyst_categories.categorize(url)


def breakdown(pages):
    """{"total", "scheduling", "center", "specials", "parts"} page views for
    {url: views}."""
    out = dict.fromkeys(KINDS, 0)
    for url, views in (pages or {}).items():
        kind = service_kind(url)
        if kind:
            out[kind] += views
    out["total"] = sum(out[k] for k in KINDS)
    return out
