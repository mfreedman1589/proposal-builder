"""Group reports: one report for a grouped advertiser (a dealer group, an
agency account across markets), derived from the export set alone.

Pure: parsed exports in, a `Group` out. No Streamlit, no database, no network.

What the exports give, and how it is tied together:

  * The attribution export's Advertiser tab lists each client up to three
    times: its own site pixel, the group's central pixel, and a no-pixel
    remainder. A pixel under more than one client is the group's central-site
    pixel (a group may have none). A client's rows sum to exactly one RFPID
    row's delivered and attributed impressions, which is how a client gets
    its RFPID with no roster.
  * The delivery export's campaign names and the retargeting export's
    campaign names both carry the RFPID. RFPID is the key for everything:
    `campaign_for_rfpid` is the one lookup (the filtered-report comparison
    reuses it).
  * A retargeting creative's Destination URL names the store's site. A site
    with no such tie is matched to a store by name.

Stores, sites and names are kept in a **group profile** (a plain dict, saved
by the caller). `propose_profile` fills whatever the profile does not already
say with a guess; a guess never blocks anything, it is listed for the rep
(`Group.questions`, `Group.checks`).

Two units that are never presented as the same thing: attributed impressions
count ADS, unique visitors count HOUSEHOLDS. Store-level visitors do not sum
to the group's (a household that visits two stores is in both).
"""
import itertools
import re
import statistics
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from urllib.parse import urlparse

import analyst_categories
import service_pages
import analyst_import

PROFILE_VERSION = 1
GROUP_SITE = "group"          # a site assignment: the group's central site
IGNORED_SITE = "ignore"       # a site the rep said is not part of the group

RATE_HIGH_MULTIPLE = 3.0      # a store rate above 3x the group median
RATE_LOW_MULTIPLE = 1 / 3     # ... or under a third of it
PACING_LOW, PACING_HIGH = 0.95, 1.05
CENTRAL_SHARE_MULTIPLE = 3.0  # central-pixel share vs impression share
CENTRAL_SHARE_FLOOR = 0.10
SCOREBOARD_ROWS_PER_SLIDE = 12
NO_VALUE = "—"

_STOP_TOKENS = {"of", "the", "and", "at", "in", "direct", "pixels", "pixel", "inc", "llc"}
# How a brand reads in a web address.
_TOKEN_ALIASES = {"chevrolet": ("chevy",), "volkswagen": ("vw",), "mercedes": ("mb",),
                  "chrysler": ("cdjr", "jeep", "dodge", "ram"),
                  "dodge": ("cdjr", "jeep", "chrysler", "ram"),
                  "jeep": ("cdjr",), "ram": ("cdjr", "jeep", "dodge", "chrysler")}
_RFPID_RE = re.compile(r"RFPID\s*[-_ ]?\s*(\d{4,})", re.I)
_SPANISH_RE = re.compile(r"spanish|bilingual|hispanic|espa", re.I)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def clean_rfpid(value):
    """"RFPID-900104" from any spelling: tabs, newlines, non-breaking spaces,
    "RFPID - 900104", a bare number. "" when there is none."""
    text = re.sub(r"[\s ​﻿]+", " ", str(value or "")).strip()
    if not text:
        return ""
    match = _RFPID_RE.search(text)
    if match:
        return f"RFPID-{match.group(1)}"
    return f"RFPID-{text}" if re.fullmatch(r"\d{4,}", text) else ""


def rfpids_in(text):
    return [f"RFPID-{n}" for n in _RFPID_RE.findall(str(text or ""))]


def domain_of(url):
    """The site a URL is on: lower case, no "www."."""
    text = str(url or "").strip()
    if not text:
        return ""
    host = urlparse(text if "//" in text else f"//{text}").netloc.lower()
    host = host.split("@")[-1].split(":")[0]
    return host[4:] if host.startswith("www.") else host


def _norm(name):
    return " ".join(re.findall(r"[a-z0-9]+", str(name or "").lower()))


def _tokens(name):
    return [t for t in _norm(name).split() if t not in _STOP_TOKENS and not t.isdigit()]


def _domain_core(domain):
    """The part of a web address a name can be read in."""
    return re.sub(r"[^a-z0-9]", "", domain.rsplit(".", 1)[0] if "." in domain else domain)


def _token_in_core(token, core):
    if len(token) < 3:
        return token in _TOKEN_ALIASES and any(a in core for a in _TOKEN_ALIASES[token])
    return token in core or any(a in core for a in _TOKEN_ALIASES.get(token, ()))


def _only_common_words(core, common):
    """True when a web address is made of nothing but the words the whole
    group shares: the group's own name."""
    rest = core
    for token in sorted(common, key=len, reverse=True):
        rest = rest.replace(token, "")
    return bool(core) and not rest


def name_score(tokens, domain):
    """How many of a name's words read in a web address."""
    core = _domain_core(domain)
    return sum(1 for t in set(tokens) if _token_in_core(t, core))


def tidy_name(name):
    """An export's advertiser name as a client reads it."""
    text = re.sub(r"\s+", " ", str(name or "")).strip()
    return re.sub(r"\s+-\s+", "-", text) if re.search(r"\w - \w", text) and len(text) < 60 else text


def _as_date(value):
    if isinstance(value, date):
        return value if type(value) is date else value.date()
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------
@dataclass
class Campaign:
    """One advertiser name in the exports = one scoreboard row."""
    advertiser: str                    # the export's own name
    rfpid: str = ""
    delivered: int = 0                 # the attribution export's own count (the rate's base)
    attributed_own: int = 0            # ads that led to the store's own site
    attributed_central: int = 0        # ads that led to the group's central site
    visitors_own: int = 0              # households, the store's own site
    visitors_central: int = 0
    has_store_pixel: bool = False
    delivery_delivered: int = None     # the delivery export's count, None without the file
    booked: int = None
    flight_start: date = None
    flight_end: date = None
    spanish: bool = False
    retargeting: dict = None           # {"impressions","clicks","ctr","destination","creatives","start"}
    details: dict = field(default_factory=dict)   # the roster's optional columns:
                                       # {"zip_count","audience","creative","preview"}
    store_id: str = ""
    label: str = ""                    # "Spanish-language", "Group campaign": set when a
                                       # store carries more than one campaign
    market: str = ""
    shares_advertiser: tuple = ()      # the RFPIDs listed with this one under one advertiser
                                       # name in the attribution export (split_shared_advertisers)

    @property
    def attributed(self):
        return self.attributed_own + self.attributed_central

    @property
    def rate(self):
        """Attributed impressions over delivered, or None when the store's
        own pixel is not connected to this advertiser: a dash on a slide,
        never 0%."""
        if not self.has_store_pixel or not self.delivered:
            return None
        return self.attributed / self.delivered

    @property
    def impressions(self):
        return self.delivery_delivered if self.delivery_delivered is not None else self.delivered


@dataclass
class Store:
    store_id: str
    name: str
    sites: list = field(default_factory=list)
    market: str = ""
    active: bool = True
    confirmed: bool = False
    campaigns: list = field(default_factory=list)      # [Campaign]


@dataclass
class Group:
    name: str = ""
    central_pixel: str = ""
    group_sites: list = field(default_factory=list)
    campaigns: list = field(default_factory=list)
    stores: list = field(default_factory=list)
    inactive_stores: list = field(default_factory=list)   # profile/roster stores marked not airing
    site_visits: dict = field(default_factory=dict)       # {domain: page visits}
    site_pages: dict = field(default_factory=dict)        # {domain: {url: visits}}
    unassigned_sites: list = field(default_factory=list)
    totals: dict = field(default_factory=dict)
    live_sports: dict = None        # {"impressions","label","rfpids"}: impressions only
    period: tuple = (None, None)
    as_of: date = None
    profile: dict = field(default_factory=dict)
    questions: list = field(default_factory=list)   # the confirm panel's rows
    checks: list = field(default_factory=list)      # the rep review list
    is_auto: bool = False
    # Sold-vehicle figures (attach_analyst): None until an Analyst facts file
    # or a built-in scan supplies them.
    analyst: dict = None
    scan_date: date = None          # the day the sold-vehicle scan read the sites
    # Stores inside ONE account (account_stores.build_account): the lines,
    # each store's rate and its basis, the modeled lift. None for a group of
    # advertisers.
    account: dict = None

    def campaign_for_rfpid(self, rfpid):
        """THE lookup by RFPID (campaigns, delivery, retargeting, and the
        filtered-report comparison all go through it)."""
        wanted = clean_rfpid(rfpid)
        return next((c for c in self.campaigns
                     if wanted and wanted in c.rfpid.split(" + ")), None)

    def store(self, store_id):
        return next((s for s in self.stores if s.store_id == store_id), None)

    @property
    def markets(self):
        return sorted({s.market for s in self.stores if s.market})

    @property
    def show_market_column(self):
        """A Market column only when the stores span more than one market
        and every store on the scoreboard has one."""
        return len(self.markets) > 1 and all(s.market for s in self.stores)


def advertiser_clients(attribution):
    """The distinct client names on the Advertiser tab, in the export's order."""
    seen = []
    for row in getattr(attribution, "by_advertiser", None) or []:
        if row["client"] and row["client"] not in seen:
            seen.append(row["client"])
    return seen


def looks_like_group(attribution):
    """More than one client on the Advertiser tab: worth SUGGESTING a group
    report. The rep decides; a normal report with two advertisers is left
    exactly as it was."""
    return len(advertiser_clients(attribution)) > 1


def central_pixel_of(attribution):
    """The pixel listed under more than one client (under the most, when
    several are), or "" -- a group may have none."""
    clients_of = {}
    for row in getattr(attribution, "by_advertiser", None) or []:
        if row["pixel"]:
            clients_of.setdefault(row["pixel"], set()).add(row["client"])
    shared = {p: len(c) for p, c in clients_of.items() if len(c) > 1}
    return max(shared, key=shared.get) if shared else ""


# ---------------------------------------------------------------------------
# Campaigns from the exports
# ---------------------------------------------------------------------------
def _campaigns_from_attribution(attribution, central):
    campaigns = {}
    for row in getattr(attribution, "by_advertiser", None) or []:
        c = campaigns.setdefault(row["client"], Campaign(advertiser=row["client"]))
        c.delivered += row["delivered"]
        if not row["pixel"]:
            continue
        if row["pixel"] == central:
            c.attributed_central += row["attributed"]
            c.visitors_central += row["visitors"]
        else:
            c.attributed_own += row["attributed"]
            c.visitors_own += row["visitors"]
            c.has_store_pixel = True
    return list(campaigns.values())


def _tie_rfpids(campaigns, attribution, delivery, ott):
    """Each campaign's RFPID: the RFPID row its Advertiser-tab rows sum to
    exactly; failing that, the delivery or retargeting campaign that names
    the advertiser."""
    rows = getattr(attribution, "rfpid_breakdown", None) or []
    by_figures = {}
    for row in rows:
        key = (row["delivered_impressions"], row["attributed_impressions"])
        by_figures.setdefault(key, []).append(clean_rfpid(row["rfpid"]))
    taken = set()
    for c in campaigns:
        match = by_figures.get((c.delivered, c.attributed), [])
        if len(match) == 1 and match[0]:
            c.rfpid = match[0]
            taken.add(match[0])
    named = []
    for line in (getattr(delivery, "booked_lines", None) or []):
        named.append(line["campaign"])
    for line in (getattr(ott, "campaign_lines", None) or []):
        named.append(line["name"])
    for c in campaigns:
        if c.rfpid:
            continue
        wanted = _norm(c.advertiser)
        found = sorted({r for name in named if wanted and wanted in _norm(name)
                        for r in rfpids_in(name) if r not in taken})
        if found:
            c.rfpid = " + ".join(found)
            taken.update(found)


def store_hints(roster=None, profile=None):
    """What the roster and the saved profile already say about which RFPIDs
    and which names are one store: [{"rfpids": set, "names": set}]. A
    store's names are every name it has gone by (the roster's, the profile's
    and each advertiser name the profile has seen), so an advertiser renamed
    since still finds its store."""
    hints = []

    def hint_for(rfpids, names):
        rfpids, names = set(rfpids) - {""}, set(names) - {""}
        hit = next((h for h in hints if h["rfpids"] & rfpids or h["names"] & names), None)
        if hit is None:
            hit = {"rfpids": set(), "names": set()}
            hints.append(hit)
        hit["rfpids"] |= rfpids
        hit["names"] |= names

    for store in (profile or {}).get("stores") or []:
        hint_for([clean_rfpid(r) for r in store.get("rfpids") or []],
                 [_norm(store.get("name"))] + [_norm(a) for a in store.get("advertisers") or []])
    for row in roster or []:
        hint_for([clean_rfpid(row.get("rfpid"))], [_norm(row.get("store"))])
    return hints


def _hint_for_rfpid(hints, rfpid):
    return next((h for h in hints or [] if rfpid and rfpid in h["rfpids"]), None)


def _campaign_for_line(campaigns, name, hints=None):
    """The campaign a delivery or retargeting line belongs to: by the RFPID
    in its name; else, when the roster or the profile gives that RFPID to a
    store, that store's one campaign; else by the advertiser name it carries
    (a truncated name has lost its RFPID), a store's earlier names
    included."""
    for rfpid in rfpids_in(name):
        hit = next((c for c in campaigns if rfpid in c.rfpid.split(" + ")), None)
        if hit is not None:
            return hit
    for rfpid in rfpids_in(name):
        hint = _hint_for_rfpid(hints, rfpid)
        if hint is not None:
            mine = [c for c in campaigns
                    if set(c.rfpid.split(" + ")) & hint["rfpids"] or _norm(c.advertiser) in hint["names"]]
            if len(mine) == 1:
                return mine[0]
    text = _norm(name)
    hits = [c for c in campaigns if _norm(c.advertiser) and _norm(c.advertiser) in text]
    # The longest name wins: "Ford of Southside" must not go to "Ford".
    if hits:
        return max(hits, key=lambda c: len(c.advertiser))
    for hint in hints or []:
        if any(alias and alias in text for alias in hint["names"]):
            mine = [c for c in campaigns
                    if set(c.rfpid.split(" + ")) & hint["rfpids"] or _norm(c.advertiser) in hint["names"]]
            if len(mine) == 1:
                return mine[0]
    return None


def _share_out(total, weights):
    """`total` in whole numbers, in proportion to `weights`, summing to it
    exactly (the remainder to the largest weight)."""
    whole = sum(weights)
    if not whole:
        return [total] + [0] * (len(weights) - 1)
    parts = [total * w // whole for w in weights]
    parts[max(range(len(weights)), key=lambda i: weights[i])] += total - sum(parts)
    return parts


def split_shared_advertisers(campaigns, attribution, hints=None):
    """One advertiser name over several RFPIDs (an advertiser renamed since
    an earlier campaign was booked: both campaigns now report under the new
    name) is one campaign per RFPID.

    Found from figures, never from names: the advertiser's rows are exactly
    the sum of two or more RFPID rows no other advertiser accounts for. The
    roster or the profile says which RFPIDs to try first; without them a
    pair or a triple that sums exactly, when only one does.

    Each campaign takes its own RFPID row's delivered and attributed
    impressions, so its rate is its own. The export does not say how each
    RFPID's attributed impressions and visitors divide between the store's
    site and the group's: those are shared in proportion to attributed
    impressions and still sum to the advertiser's rows."""
    rows = {clean_rfpid(r["rfpid"]): r
            for r in getattr(attribution, "rfpid_breakdown", None) or [] if clean_rfpid(r["rfpid"])}
    figures = {}
    for rfpid, row in rows.items():
        figures.setdefault((row["delivered_impressions"], row["attributed_impressions"]),
                           []).append(rfpid)
    out = []
    tied = {c.rfpid for c in campaigns
            if figures.get((c.delivered, c.attributed)) == [c.rfpid]}
    for c in campaigns:
        if c.rfpid in tied or not c.delivered:
            out.append(c)
            continue
        free = [r for r in rows if r not in tied]

        def fits(group):
            return (len(group) >= 2
                    and sum(rows[r]["delivered_impressions"] for r in group) == c.delivered
                    and sum(rows[r]["attributed_impressions"] for r in group) == c.attributed)

        found = None
        mine = set(c.rfpid.split(" + ")) - {""}
        for hint in hints or []:
            if mine & hint["rfpids"] or _norm(c.advertiser) in hint["names"]:
                group = sorted(r for r in free if r in hint["rfpids"])
                if fits(group):
                    found = group
                    break
        if found is None:
            candidates = [list(g) for n in (2, 3) for g in itertools.combinations(sorted(free), n)
                          if (not mine or mine & set(g)) and fits(g)]
            found = candidates[0] if len(candidates) == 1 else None
        if found is None:
            out.append(c)
            continue
        weights = [rows[r]["attributed_impressions"] for r in found]
        shared = {key: _share_out(getattr(c, key), weights)
                  for key in ("attributed_own", "visitors_own", "visitors_central")}
        for i, rfpid in enumerate(found):
            row = rows[rfpid]
            out.append(Campaign(
                advertiser=c.advertiser, rfpid=rfpid, delivered=row["delivered_impressions"],
                attributed_own=shared["attributed_own"][i],
                attributed_central=row["attributed_impressions"] - shared["attributed_own"][i],
                visitors_own=shared["visitors_own"][i],
                visitors_central=shared["visitors_central"][i],
                has_store_pixel=c.has_store_pixel,
                shares_advertiser=tuple(r for r in found if r != rfpid)))
            tied.add(rfpid)
    campaigns[:] = out


def _attach_delivery(campaigns, delivery, hints=None):
    unmatched = []
    lines_of = {}
    for line in (getattr(delivery, "booked_lines", None) or []):
        c = _campaign_for_line(campaigns, line["campaign"], hints)
        if c is None:
            unmatched.append(line)
        else:
            lines_of.setdefault(id(c), (c, []))[1].append(line)
    for c, lines in lines_of.values():
        c.delivery_delivered = sum(int(line.get("delivered") or 0) for line in lines)
        goals = [int(line.get("booked") or 0) for line in lines]
        # One goal listed on every line of a campaign (a Spanish buy's two
        # audience lines) is one goal, not two.
        c.booked = goals[0] if len(set(goals)) == 1 else sum(goals)
        starts = [_as_date(line.get("start")) for line in lines if line.get("start")]
        ends = [_as_date(line.get("end")) for line in lines if line.get("end")]
        c.flight_start = min((d for d in starts if d), default=None)
        c.flight_end = max((d for d in ends if d), default=None)
        c.spanish = any(_SPANISH_RE.search(line["campaign"]) for line in lines)
    return unmatched


_LINE_DATES = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{2,4})\s*-\s*\d{1,2}/\d{1,2}/\d{2,4}")


def _line_start(name):
    """The start date a campaign line's name ends with ("..._11/23/26-3/31/27")."""
    match = _LINE_DATES.search(str(name or ""))
    if not match:
        return None
    month, day, year = (int(g) for g in match.groups())
    try:
        return date(year + 2000 if year < 100 else year, month, day)
    except ValueError:
        return None


def _attach_retargeting(campaigns, ott, hints=None):
    unmatched = []
    creatives = {}
    for row in (getattr(ott, "by_creative", None) or []):
        creatives.setdefault(getattr(row, "campaign", ""), []).append(row)
    for line in (getattr(ott, "campaign_lines", None) or []):
        c = _campaign_for_line(campaigns, line["name"], hints)
        if c is None:
            unmatched.append(line)
            continue
        rows = creatives.get(line["name"], [])
        base = c.retargeting or {"impressions": 0, "clicks": 0, "destinations": [], "creatives": []}
        base["impressions"] += int(line.get("impressions") or 0)
        base["clicks"] += int(line.get("clicks") or 0)
        base["ctr"] = base["clicks"] / base["impressions"] if base["impressions"] else None
        base["destinations"] += [d for d in (domain_of(r.destination_url) for r in rows)
                                 if d and d not in base["destinations"]]
        base["creatives"] += [r.creative_name for r in rows if r.creative_name]
        started = _line_start(line["name"])
        if started and (base.get("start") is None or started < base["start"]):
            base["start"] = started
        c.retargeting = base
    return unmatched


def _sites(attribution):
    visits, pages = {}, {}
    for url, count in (getattr(attribution, "by_url", None) or {}).items():
        domain = domain_of(url)
        if not domain:
            continue
        visits[domain] = visits.get(domain, 0) + int(count or 0)
        pages.setdefault(domain, {})[url] = int(count or 0)
    return visits, pages


# ---------------------------------------------------------------------------
# The profile: stores, sites, names
# ---------------------------------------------------------------------------
def new_profile(name=""):
    return {"version": PROFILE_VERSION, "id": str(uuid.uuid4()), "name": name,
            "central_pixel": "", "stores": [], "sites": {}}


def upload_signals(attribution, delivery=None, ott=None):
    """What an upload is recognised by: its RFPIDs, advertiser names and
    central pixel."""
    rfpids = {clean_rfpid(r["rfpid"]) for r in getattr(attribution, "rfpid_breakdown", None) or []}
    for line in (getattr(delivery, "booked_lines", None) or []):
        rfpids.update(rfpids_in(line["campaign"]))
    for line in (getattr(ott, "campaign_lines", None) or []):
        rfpids.update(rfpids_in(line["name"]))
    return {"rfpids": {r for r in rfpids if r},
            "advertisers": {_norm(c) for c in advertiser_clients(attribution)},
            "central_pixel": central_pixel_of(attribution)}


def profile_signals(profile):
    stores = profile.get("stores") or []
    return {"rfpids": {clean_rfpid(r) for s in stores for r in s.get("rfpids") or []} - {""},
            "advertisers": {_norm(a) for s in stores for a in s.get("advertisers") or []} - {""},
            "central_pixel": profile.get("central_pixel") or ""}


def match_profile(profiles, signals):
    """The saved profile an upload belongs to, or None: the one sharing the
    most RFPIDs and advertiser names. Adding or dropping a store keeps the
    profile; the central pixel is one signal, never the key."""
    best, best_score = None, 0
    for profile in profiles or []:
        known = profile_signals(profile)
        shared_rfpids = len(signals["rfpids"] & known["rfpids"])
        shared_names = len(signals["advertisers"] & known["advertisers"])
        pixel = bool(signals["central_pixel"] and signals["central_pixel"] == known["central_pixel"])
        if not (shared_rfpids or shared_names >= 2 or (pixel and shared_names)):
            continue
        score = 2 * shared_rfpids + shared_names + (1 if pixel else 0)
        if score > best_score:
            best, best_score = profile, score
    return best


def _common_tokens(names):
    """Words most of the group's advertiser names share (the group's own
    name): no help telling stores apart."""
    counts = {}
    for name in names:
        for token in set(_tokens(name)):
            counts[token] = counts.get(token, 0) + 1
    floor = max(2, round(len(names) * 0.6))
    return {t for t, n in counts.items() if n >= floor}


def guess_group_name(central_pixel, names):
    """A display name the rep can change: the central pixel's own name with
    the station and "Direct"/"Pixels" boilerplate dropped, else the word
    the advertiser names share."""
    parts = [p.strip() for p in re.split(r"\s+-\s+", central_pixel or "") if p.strip()]
    parts = [p for p in parts if not re.fullmatch(r"[A-Z]{3,5}\d?", p)
             and _norm(p) not in ("direct", "direct pixels", "pixels", "pixel")]
    if parts:
        return re.sub(r"\s+(Direct\s+)?Pixels?$", "", parts[0], flags=re.I).strip()
    common = sorted(_common_tokens(names), key=len, reverse=True)
    return common[0].title() if common else ""


def _store_for_campaign(profile, campaign):
    rfpids = set(campaign.rfpid.split(" + ")) - {""}
    for store in profile["stores"]:
        if rfpids & {clean_rfpid(r) for r in store.get("rfpids") or []}:
            return store
    wanted = _norm(campaign.advertiser)
    for store in profile["stores"]:
        if wanted in {_norm(a) for a in store.get("advertisers") or []}:
            return store
    return None


def _next_store_id(profile):
    used = {s["id"] for s in profile["stores"]}
    n = len(used) + 1
    while f"s{n}" in used:
        n += 1
    return f"s{n}"


def propose_profile(campaigns, site_visits, central_pixel="", existing=None, roster=None):
    """(profile, questions). The existing profile's answers stand; a roster
    fills what it can; everything else is a guess, marked unconfirmed.

    `questions` are the guesses a rep can confirm once: {"kind", "text",
    ...}. Nothing here blocks: an unanswered question keeps its guess."""
    profile = _copy_profile(existing) if existing else new_profile()
    questions = []
    names = [c.advertiser for c in campaigns]
    common = _common_tokens(names)
    if central_pixel:
        profile["central_pixel"] = central_pixel
    if not profile.get("name"):
        profile["name"] = guess_group_name(central_pixel, names)

    if roster:
        _merge_roster(profile, roster, campaigns, common)

    # Stores: one per campaign, unless a known store already owns it or its
    # name is another campaign's name re-ordered ("Ford of X" / "X Ford").
    def key_tokens(name):
        return frozenset(t for t in _tokens(name) if t not in common)

    for c in campaigns:
        store = _store_for_campaign(profile, c)
        if store is None:
            twin = next((s for s in profile["stores"]
                         if not s.get("confirmed") and key_tokens(c.advertiser)
                         and any(key_tokens(a) == key_tokens(c.advertiser)
                                 for a in s.get("advertisers") or [])), None)
            if twin is not None:
                store = twin
                questions.append({
                    "kind": "same_store", "store_id": twin["id"], "advertiser": c.advertiser,
                    "text": (f"\"{c.advertiser}\" and \"{twin['advertisers'][0]}\" look like one "
                             f"store. They are reported as one store with a row per campaign.")})
            else:
                store = {"id": _next_store_id(profile), "name": tidy_name(c.advertiser),
                         "rfpids": [], "advertisers": [], "sites": [], "market": "",
                         "active": True, "confirmed": False, "campaign_labels": {}}
                profile["stores"].append(store)
        for rfpid in c.rfpid.split(" + "):
            if rfpid and rfpid not in store["rfpids"]:
                store["rfpids"].append(rfpid)
        if c.advertiser not in store["advertisers"]:
            store["advertisers"].append(c.advertiser)
        c.store_id = store["id"]

    questions += _assign_sites(profile, campaigns, site_visits, common)
    return profile, questions


def _copy_profile(profile):
    copy = {k: v for k, v in profile.items() if k not in ("stores", "sites")}
    copy["stores"] = [{**s, "rfpids": list(s.get("rfpids") or []),
                       "advertisers": list(s.get("advertisers") or []),
                       "sites": list(s.get("sites") or []),
                       "campaign_labels": dict(s.get("campaign_labels") or {}),
                       "details": {k: dict(v) for k, v in (s.get("details") or {}).items()}}
                      for s in profile.get("stores") or []]
    copy["sites"] = dict(profile.get("sites") or {})
    copy.setdefault("version", PROFILE_VERSION)
    copy.setdefault("id", str(uuid.uuid4()))
    return copy


def _merge_roster(profile, roster, campaigns, common):
    """A roster's stores into the profile. A row is matched to a campaign by
    RFPID, else by name; a blank RFPID is filled from the exports."""
    def key_tokens(name):
        return frozenset(t for t in _tokens(name) if t not in common)

    for row in roster:
        rfpid = clean_rfpid(row.get("rfpid"))
        campaign = next((c for c in campaigns if rfpid and rfpid in c.rfpid.split(" + ")), None)
        store = None
        if rfpid:
            store = next((s for s in profile["stores"] if rfpid in s.get("rfpids", [])), None)
        if store is None:
            store = next((s for s in profile["stores"]
                          if _norm(s["name"]) == _norm(row["store"])), None)
        if campaign is None and not rfpid:
            wanted = key_tokens(row["store"])
            label = _norm(row.get("campaign_type"))
            pool = [c for c in campaigns if wanted and wanted == key_tokens(c.advertiser)
                    and not _roster_claims(roster, c)]
            # Two campaigns for one store: the row's campaign type picks.
            campaign = next((c for c in pool if c.spanish == ("spanish" in label)),
                            pool[0] if pool else None)
        if store is None:
            store = {"id": _next_store_id(profile), "name": row["store"], "rfpids": [],
                     "advertisers": [], "sites": [], "market": "", "active": True,
                     "confirmed": True, "campaign_labels": {}}
            profile["stores"].append(store)
        store["confirmed"] = True
        store["name"] = store.get("name") or row["store"]
        if row.get("market") and not store.get("market"):
            store["market"] = row["market"]
        site = domain_of(row.get("homepage"))
        if site:
            if site not in store["sites"]:
                store["sites"].append(site)
            profile["sites"].setdefault(site, store["id"])
        filled = rfpid or (campaign.rfpid if campaign else "")
        for one in filled.split(" + "):
            if one and one not in store["rfpids"]:
                store["rfpids"].append(one)
            if one and row.get("campaign_type"):
                store["campaign_labels"].setdefault(one, row["campaign_type"])
            detail = {k: row[k] for k in ("zip_count", "audience", "creative", "preview")
                      if row.get(k)}
            if one and detail:
                store.setdefault("details", {})[one] = detail
        if row.get("polk"):
            profile["polk_planned"] = True
        if row.get("store_zip"):
            store["zip"] = row["store_zip"]
        if campaign is not None and campaign.advertiser not in store["advertisers"]:
            store["advertisers"].append(campaign.advertiser)
        if row.get("active") is False and not any(
                r.get("active", True) for r in roster if _norm(r["store"]) == _norm(row["store"])):
            store["active"] = False


def _roster_claims(roster, campaign):
    return any(clean_rfpid(r.get("rfpid")) in campaign.rfpid.split(" + ")
               for r in roster if clean_rfpid(r.get("rfpid")))


def _assign_sites(profile, campaigns, site_visits, common):
    """Fill `profile["sites"]` for every site the profile does not already
    place. Returns the confirm-panel questions for what was guessed."""
    questions = []
    sites = profile["sites"]
    by_store = {s["id"]: s for s in profile["stores"]}

    def tokens_of(c, with_creatives=False):
        words = [t for t in _tokens(c.advertiser) if t not in common]
        if with_creatives and c.retargeting:
            for name in c.retargeting["creatives"]:
                words += [t for t in _tokens(name) if t not in common]
        return words

    def place(domain, store_id, confirmed=False):
        sites[domain] = store_id
        if store_id in by_store and domain not in by_store[store_id]["sites"]:
            by_store[store_id]["sites"].append(domain)

    # 1. A retargeting ad's destination names the store's site.
    claims = {}
    for c in campaigns:
        for domain in (c.retargeting or {}).get("destinations", []):
            claims.setdefault(domain, []).append(c)
    for domain, claimants in claims.items():
        if domain in sites:
            continue
        stores = {c.store_id for c in claimants}
        if len(stores) == 1:
            place(domain, claimants[0].store_id)
            continue
        scored = sorted(claimants, key=lambda c: name_score(tokens_of(c), domain), reverse=True)
        if name_score(tokens_of(scored[0]), domain) > name_score(tokens_of(scored[1]), domain):
            place(domain, scored[0].store_id)

    # 2. A campaign with no site yet: the site its name reads in.
    all_domains = sorted(set(site_visits) | set(sites))
    for c in campaigns:
        store = by_store[c.store_id]
        if store["sites"]:
            continue
        scored = sorted(((name_score(tokens_of(c), d), d) for d in all_domains
                         if sites.get(d) not in (GROUP_SITE, IGNORED_SITE)), reverse=True)
        if not scored or scored[0][0] < 1:
            continue
        best_score, best = scored[0]
        tied = len(scored) > 1 and scored[1][0] == best_score
        if tied or (best_score < 2 and len(tokens_of(c)) > 1):
            continue
        owner = sites.get(best)
        if owner and owner != c.store_id:
            # The site already belongs to another store: the same rooftop
            # under a second advertiser name.
            other = by_store.get(owner)
            if other is not None and not store.get("confirmed") and len(store["advertisers"]) == 1:
                _fold_store(profile, campaigns, store, other)
                by_store = {s["id"]: s for s in profile["stores"]}
                questions.append({
                    "kind": "same_store", "store_id": other["id"], "advertiser": c.advertiser,
                    "text": (f"\"{c.advertiser}\" and \"{other['advertisers'][0]}\" share the site "
                             f"{best}. They are reported as one store with a row per campaign.")})
            continue
        place(best, c.store_id)
        elsewhere = [d for d in (c.retargeting or {}).get("destinations", []) if d != best]
        if not store.get("confirmed") and (elsewhere or best_score < 2):
            questions.append({
                "kind": "site", "domain": best, "store_id": c.store_id,
                "text": (f"{best} was matched to {store['name']} by name"
                         + (f" (its retargeting ad lands on {elsewhere[0]})" if elsewhere else "")
                         + ".")})

    # 3. The group's central site: the address that is the shared word
    #    itself, else (with a central pixel) the busiest site left over.
    if GROUP_SITE not in sites.values():
        left = [d for d in site_visits if d not in sites]
        exact = [d for d in left if _only_common_words(_domain_core(d), common)]
        if exact:
            place(exact[0], GROUP_SITE)
        elif left and profile.get("central_pixel"):
            central_words = [t for t in _tokens(profile["central_pixel"])]
            scored = sorted(left, key=lambda d: (name_score(central_words, d), site_visits[d]),
                            reverse=True)
            unclaimed = [d for d in scored
                         if max((name_score(tokens_of(c, True), d) for c in campaigns),
                                default=0) < 2]
            if unclaimed:
                place(unclaimed[0], GROUP_SITE)
                questions.append({"kind": "group_site", "domain": unclaimed[0],
                                  "text": f"{unclaimed[0]} is treated as the group's own site."})

    # 4. Any other site: the store whose name or ad creative reads in it.
    for domain in sorted(d for d in site_visits if d not in sites):
        scored = sorted(((name_score(tokens_of(c, True), domain), c.advertiser, c)
                         for c in campaigns), key=lambda t: (t[0], t[1]), reverse=True)
        if scored and scored[0][0] >= 2 and (len(scored) == 1 or scored[1][0] < scored[0][0]
                                             or scored[1][2].store_id == scored[0][2].store_id):
            store = by_store[scored[0][2].store_id]
            place(domain, store["id"])
            questions.append({"kind": "site", "domain": domain, "store_id": store["id"],
                              "text": f"{domain} is counted with {store['name']}."})
        else:
            questions.append({"kind": "unassigned_site", "domain": domain,
                              "text": f"{domain} is not matched to a store."})
    return questions


def _fold_store(profile, campaigns, store, into):
    """`store` is `into` under another advertiser name."""
    for key in ("rfpids", "advertisers", "sites"):
        for value in store.get(key) or []:
            if value not in into[key]:
                into[key].append(value)
    into["campaign_labels"].update(store.get("campaign_labels") or {})
    into.setdefault("details", {}).update(store.get("details") or {})
    profile["stores"] = [s for s in profile["stores"] if s["id"] != store["id"]]
    for domain, owner in list(profile["sites"].items()):
        if owner == store["id"]:
            profile["sites"][domain] = into["id"]
    for c in campaigns:
        if c.store_id == store["id"]:
            c.store_id = into["id"]


def confirm_profile(profile):
    """The profile with every current guess marked as the rep's answer."""
    confirmed = _copy_profile(profile)
    for store in confirmed["stores"]:
        store["confirmed"] = True
    return confirmed


# ---------------------------------------------------------------------------
# Building the group
# ---------------------------------------------------------------------------
def build_group(attribution, delivery=None, ott=None, profile=None, roster=None, as_of=None):
    """A `Group` from the parsed exports. `profile` is a saved profile (its
    answers stand), `roster` the optional parsed roster rows."""
    central = central_pixel_of(attribution)
    campaigns = _campaigns_from_attribution(attribution, central)
    _tie_rfpids(campaigns, attribution, delivery, ott)
    # The roster's and the saved profile's RFPIDs say which campaigns are
    # which store's, ahead of any name.
    hints = store_hints(roster, profile)
    split_shared_advertisers(campaigns, attribution, hints)
    unmatched_delivery = _attach_delivery(campaigns, delivery, hints)
    unmatched_retargeting = _attach_retargeting(campaigns, ott, hints)
    site_visits, site_pages = _sites(attribution)
    profile, questions = propose_profile(campaigns, site_visits, central, existing=profile,
                                         roster=roster)

    group = Group(name=profile.get("name") or "", central_pixel=central, campaigns=campaigns,
                  site_visits=site_visits, site_pages=site_pages, profile=profile,
                  questions=questions)
    group.group_sites = sorted(d for d, owner in profile["sites"].items()
                               if owner == GROUP_SITE and d in site_visits)
    group.unassigned_sites = sorted(d for d in site_visits if d not in profile["sites"])
    _market_from_exports(campaigns, attribution)

    for record in profile["stores"]:
        mine = [c for c in campaigns if c.store_id == record["id"]]
        store = Store(store_id=record["id"], name=record.get("name") or "",
                      sites=[d for d in record.get("sites") or []],
                      market=record.get("market") or next((c.market for c in mine if c.market), ""),
                      active=record.get("active", True), confirmed=bool(record.get("confirmed")),
                      campaigns=mine)
        if not mine:
            group.inactive_stores.append(store)
            continue
        _label_campaigns(store, record)
        for c in mine:
            c.market = store.market
            c.details = next((dict(record["details"][r]) for r in c.rfpid.split(" + ")
                              if r in (record.get("details") or {})), {})
        group.stores.append(store)

    starts = [c.flight_start for c in campaigns if c.flight_start]
    ends = [c.flight_end for c in campaigns if c.flight_end]
    group.period = (min(starts, default=getattr(attribution, "flight_start", None)),
                    max(ends, default=getattr(attribution, "flight_end", None)))
    daily = [_as_date(d) for d, _n in (getattr(delivery, "daily_delivery", None) or [])]
    group.as_of = as_of or max((d for d in daily if d), default=None) or group.period[1]
    group.totals = _totals(group, attribution, delivery, ott)
    group.live_sports = _live_sports(delivery)
    group.is_auto = _is_auto(site_pages)
    group.checks = data_checks(group, unmatched_delivery, unmatched_retargeting)
    return group


def _market_from_exports(campaigns, attribution):
    """A campaign whose impressions are exactly one market row's is in that
    market: the only market the exports themselves can place."""
    rows = getattr(attribution, "by_market", None) or []
    for c in campaigns:
        hits = [r.label for r in rows if r.delivered_impressions == c.delivered and c.delivered]
        if len(hits) == 1:
            c.market = market_label(hits[0])


def market_label(raw):
    """An export's market name as a client reads it: the principal city,
    with Nielsen's secondary cities and parentheticals dropped
    ("RICHMOND-PETERSBURG" -> "Richmond", "WASHINGTON, DC (HAGRSTWN)" ->
    "Washington, DC")."""
    text = re.sub(r"\([^)]*\)", " ", str(raw or ""))
    text = re.sub(r"\s+", " ", text).strip(" ,-")
    city, _, state = text.partition(",")
    city = city.split("-")[0].strip().title()
    state = state.strip().upper()
    return f"{city}, {state}" if re.fullmatch(r"[A-Z]{2}", state) else city


def _label_campaigns(store, record):
    """A store with more than one campaign: each row says which."""
    if len(store.campaigns) < 2:
        return
    labels = record.get("campaign_labels") or {}
    for c in store.campaigns:
        given = next((labels[r] for r in c.rfpid.split(" + ") if labels.get(r)), "")
        c.label = ("Spanish-language campaign" if c.spanish
                   else f"{given} campaign" if given and "campaign" not in given.lower()
                   else given or "Streaming TV campaign")
    if len({c.label for c in store.campaigns}) < len(store.campaigns):
        for c in store.campaigns:
            c.label = c.rfpid or c.advertiser


def _totals(group, attribution, delivery, ott):
    campaigns = group.campaigns
    delivered = sum(c.delivered for c in campaigns)
    attributed = sum(c.attributed for c in campaigns)
    booked = [c for c in campaigns if c.booked]
    store_site_visits = sum(v for d, v in group.site_visits.items()
                            if group.profile["sites"].get(d) not in (GROUP_SITE, IGNORED_SITE, None))
    return {
        "impressions": (getattr(delivery, "delivered_impressions", None)
                        or getattr(attribution, "delivered_impressions", 0) or delivered),
        "attribution_impressions": getattr(attribution, "delivered_impressions", 0) or delivered,
        "attributed": getattr(attribution, "attributed_impressions", 0) or attributed,
        "rate": (getattr(attribution, "attributed_rate", 0)
                 or (attributed / delivered if delivered else 0)),
        "visitors": getattr(attribution, "attributed_unique_visitors", 0),
        "households_reached": getattr(delivery, "uniques", None),
        "booked": sum(c.booked for c in booked) or None,
        "delivered_against_booked": sum(c.impressions for c in booked) or None,
        "attributed_own": sum(c.attributed_own for c in campaigns),
        "attributed_central": sum(c.attributed_central for c in campaigns),
        "retargeting_impressions": getattr(ott, "impressions", None),
        "retargeting_clicks": getattr(ott, "clicks", None),
        "retargeting_ctr": getattr(ott, "ctr", None),
        "store_site_visits": store_site_visits,
        "group_site_visits": sum(group.site_visits.get(d, 0) for d in group.group_sites),
        "median_rate": statistics.median([c.rate for c in campaigns if c.rate is not None] or [0]),
    }


def _live_sports(delivery):
    sports = getattr(delivery, "live_sports", None)
    if sports is None or not getattr(sports, "delivered_impressions", 0):
        return None
    return {"impressions": sports.delivered_impressions,
            "package": getattr(sports, "package_type", "") or "",
            "rfpids": list(getattr(sports, "rfpids", None) or [])}


def _is_auto(site_pages):
    total = vehicle = 0
    for pages in site_pages.values():
        for url, visits in pages.items():
            total += visits
            if analyst_categories.categorize(url).endswith(("VDP", "Search")):
                vehicle += visits
    return bool(total) and vehicle / total >= 0.10


# ---------------------------------------------------------------------------
# Sold-vehicle figures (the Auto-Sales Analyst's facts JSON, schema v2)
# ---------------------------------------------------------------------------
def _vehicle_figures(block):
    return {"viewed": block.get("vehicles_shopped") or 0, "sold": block.get("vehicles_sold") or 0,
            "new_pct": block.get("look_to_book_pct_new"),
            "used_pct": block.get("look_to_book_pct_used")}


def attach_analyst(group, analyst):
    """Tie the Analyst's per-site blocks to the group's stores, by site.

    `group.analyst` = {"totals", "by_store": {store_id: figures}, "group_site":
    figures or None, "scanned", "store_sites", "coverage"}. A store whose
    site was not scanned (blocked, or absent from the file) has NO entry: it
    shows a dash, never zero, and is left out of Look-to-Book. Totals are
    summed from the sites that were scanned, so they never claim a store
    they do not cover. Inventory movement, never sales credited to the
    campaign."""
    if not analyst:
        group.analyst = None
        return group
    sites = {s.get("site_id"): s for s in analyst.get("sites") or []}
    blocks = analyst.get("by_site") or {}
    by_domain = {}
    for site_id, block in blocks.items():
        site = sites.get(site_id) or {}
        if analyst_import.store_has_vehicle_data(analyst, site_id, block):
            by_domain[domain_of(site.get("domain") or site.get("url"))] = block
    by_store = {}
    for store in group.stores:
        mine = [by_domain[d] for d in store.sites if d in by_domain]
        if mine:
            by_store[store.store_id] = _vehicle_figures(
                max(mine, key=lambda b: b.get("vehicles_shopped") or 0))
    group_block = next((by_domain[d] for d in group.group_sites if d in by_domain), None)
    with_sites = [s for s in group.stores if s.sites]
    covered = list(by_store.values()) + ([_vehicle_figures(group_block)] if group_block else [])
    totals = analyst.get("totals") or {}
    whole = len(by_store) == len(with_sites) and len(by_domain) == len(blocks)
    # A built-in scan states the same rates over just the sites it scanned;
    # they stand when those are exactly the sites this report shows.
    part = totals.get("scanned_sites") or {}
    rates = totals if whole else (
        part if part and set(part.get("domains") or []) == set(by_domain) else {})
    group.analyst = {
        "by_store": by_store,
        "group_site": _vehicle_figures(group_block) if group_block else None,
        "scanned": len(by_store), "store_sites": len(with_sites),
        "totals": {"viewed": sum(f["viewed"] for f in covered),
                   "sold": sum(f["sold"] for f in covered),
                   # The file's own new/used rates stand only when the file and
                   # the report cover the same sites.
                   "new_pct": rates.get("look_to_book_pct_new"),
                   "used_pct": rates.get("look_to_book_pct_used")},
        "coverage": (f"based on {len(by_store)} of {len(with_sites)} store sites"
                     + (" and the group site" if group_block else "")),
    }
    for store in with_sites:
        if store.store_id not in by_store:
            group.checks.append({
                "kind": "not_scanned", "subject": store.name,
                "text": (f"{store.name}: site not scanned for sold vehicles. The deck shows "
                         f"\"{NO_VALUE}\" and leaves it out of Look-to-Book.")})
    return group


def attach_vehicles(group, view, scanned_on=None):
    """Tie the built-in scan's vehicle view (analyst_scan.vehicle_view, keyed
    by store id) to the group. Same shape as `attach_analyst` leaves, with
    the report's own rules already applied: the group line is store sites
    only with each VIN once, a store counts every VIN viewed on its own
    site, and a group site carries views and never a sold figure."""
    if not view:
        group.analyst = None
        return group

    def figures(f):
        out = dict(f)
        for kind in ("new", "used"):
            viewed = f.get(f"{kind}_viewed") or 0
            out[f"{kind}_pct"] = round(f.get(f"{kind}_sold", 0) / viewed * 100, 1) if viewed else None
        return out

    by_store = {sid: figures(f) for sid, f in (view.get("stores") or {}).items()
                if group.store(sid) is not None and f.get("viewed")}
    with_sites = [s for s in group.stores if s.sites]
    site = next((view["group_sites"][d] for d in group.group_sites
                 if d in (view.get("group_sites") or {})), None)
    group.analyst = {
        "by_store": by_store, "group_site": site, "totals": figures(view["group"]),
        "store_sum": view.get("store_sum") or {}, "failed": list(view.get("failed") or []),
        "scanned": len(by_store), "store_sites": len(with_sites),
        "coverage": f"based on {len(by_store)} of {len(with_sites)} store sites",
    }
    group.scan_date = _as_date(scanned_on)
    failed = set(view.get("failed") or [])
    for domain in sorted(failed):
        if domain in group.group_sites:
            continue
        owner = next((s.name for s in group.stores if domain in s.sites), domain)
        group.checks.append({
            "kind": "scan_failed", "subject": owner,
            "text": (f"{owner}: every vehicle page on {domain} read as sold, so its check is "
                     f"treated as failed. The deck shows no sold figure for it.")})
    for store in with_sites:
        if store.store_id not in by_store and not failed & set(store.sites):
            group.checks.append({
                "kind": "not_scanned", "subject": store.name,
                "text": (f"{store.name}: no sold-vehicle figures for its site. The deck shows "
                         f"\"{NO_VALUE}\".")})
    return group


def look_to_book_text(figures):
    """"44.6% new, 79.2% used", New first, or "" when neither is known."""
    parts = [f"{figures[key]:.1f}% {word}" for key, word in (("new_pct", "new"), ("used_pct", "used"))
             if figures.get(key) is not None]
    return ", ".join(parts)


def vehicles_line(group):
    """The group summary's sold-vehicle line, or None. Viewed, never
    "shopped"; influence, never credit; coverage always stated."""
    a = group.analyst
    if not a or not a["totals"]["viewed"]:
        return None
    t = a["totals"]
    l2b = look_to_book_text(t)
    return ("Viewed Vehicles Sold.",
            f"Of the {_int(t['viewed'])} vehicles our audience viewed, {_int(t['sold'])} have "
            f"since sold" + (f". Look-to-Book: {l2b}" if l2b else "") + f" ({a['coverage']}).")


# ---------------------------------------------------------------------------
# Pacing
# ---------------------------------------------------------------------------
def prorated_goal(campaign, as_of):
    """The share of the campaign's goal due by `as_of`: the whole goal once
    its flight has ended, the elapsed share of its days before that."""
    if not campaign.booked:
        return None
    start, end = campaign.flight_start, campaign.flight_end
    if not (start and end and as_of) or as_of >= end:
        return campaign.booked
    if as_of < start:
        return None
    total = (end - start).days + 1
    return campaign.booked * ((as_of - start).days + 1) / total


def pacing(campaign, as_of):
    """Delivered over the goal due so far, or None with no goal."""
    goal = prorated_goal(campaign, as_of)
    if not goal or campaign.delivery_delivered is None:
        return None
    return campaign.delivery_delivered / goal


# ---------------------------------------------------------------------------
# Data checks: the rep review list. Never in the deck, never blocking.
# ---------------------------------------------------------------------------
def data_checks(group, unmatched_delivery=(), unmatched_retargeting=()):
    checks = []

    def add(kind, subject, text, store_id=""):
        checks.append({"kind": kind, "subject": subject, "text": text,
                       **({"store_id": store_id} if store_id else {})})

    for line in unmatched_delivery:
        if int(line.get("delivered") or 0) > 0:
            add("no_store", line["campaign"],
                f"Delivery campaign \"{line['campaign']}\" is delivering but matches no store.")
    for line in unmatched_retargeting:
        if int(line.get("impressions") or 0) > 0:
            add("no_store", line["name"],
                f"Retargeting campaign \"{line['name']}\" is delivering but matches no store.")
    for store in group.inactive_stores:
        if store.active:
            add("no_delivery", store.name,
                f"{store.name} is in the group profile but has no delivery in these exports.")
    median = group.totals["median_rate"]
    total_central = group.totals["attributed_central"]
    total_delivered = sum(c.delivered for c in group.campaigns)
    start = group.period[0]
    told = set()
    for c in group.campaigns:
        store = group.store(c.store_id)
        name = (store.name if store else c.advertiser) + (f" ({c.label})" if c.label else "")
        if c.shares_advertiser and c.advertiser not in told:
            told.add(c.advertiser)
            rfpids = ", ".join(sorted((c.rfpid,) + tuple(c.shares_advertiser)))
            add("shared_advertiser", c.advertiser,
                f"The attribution export lists {rfpids} under one advertiser name, "
                f"\"{c.advertiser}\". Each is its own row with its own impressions and attributed "
                f"rate; their store-site and group-site figures and visitors are that advertiser's, "
                f"shared in proportion.")
        if c.delivered and not c.has_store_pixel:
            add("no_store_pixel", name,
                f"{name}: store pixel not connected to this advertiser. The deck shows "
                f"\"{NO_VALUE}\" for its attributed rate.",
                    store_id=c.store_id)
        rate = c.rate
        if rate is not None and median:
            if rate > RATE_HIGH_MULTIPLE * median:
                add("rate_high", name, f"{name}: attributed rate {rate:.2%} is "
                                       f"{rate / median:.1f}x the group median. Check pixel/landing page.",
                    store_id=c.store_id)
            elif rate < RATE_LOW_MULTIPLE * median:
                add("rate_low", name, f"{name}: attributed rate {rate:.2%} is "
                                      f"{rate / median:.2f}x the group median. Check pixel/landing page.",
                    store_id=c.store_id)
        if total_central and total_delivered and c.attributed_central:
            central_share = c.attributed_central / total_central
            impression_share = c.delivered / total_delivered
            if (central_share >= CENTRAL_SHARE_FLOOR
                    and central_share > CENTRAL_SHARE_MULTIPLE * impression_share):
                add("central_share", name,
                    f"{name}: {central_share:.0%} of the central pixel's attributed impressions on "
                    f"{impression_share:.0%} of impressions. Check central pixel setup.")
        pace = pacing(c, group.as_of)
        if pace is not None and not PACING_LOW <= pace <= PACING_HIGH:
            add("pacing", name, f"{name}: delivery is {pace:.0%} of goal for the flight to date.")
        if start and c.flight_start and (c.flight_start - start) > timedelta(days=1):
            add("mid_period_launch", name,
                f"{name}: launched {c.flight_start.strftime('%b')} {c.flight_start.day}, after the "
                f"period began.")
        elsewhere = [d for d in (c.retargeting or {}).get("destinations", [])
                     if store and d not in store.sites and d not in group.group_sites]
        if elsewhere:
            add("retargeting_site", name,
                f"{name}: retargeting ad lands on another store's site ({elsewhere[0]}).")
    for question in group.questions:
        add("guess:" + question["kind"], question.get("domain") or question.get("advertiser", ""),
            "Assumed: " + question["text"] + " Confirm it in \"Stores and sites\".")
    return checks


# ---------------------------------------------------------------------------
# Scoreboard, store pages, text
# ---------------------------------------------------------------------------
def campaign_name(group, campaign):
    store = group.store(campaign.store_id)
    name = store.name if store else tidy_name(campaign.advertiser)
    return f"{name}: {campaign.label}" if campaign.label else name


def scoreboard_rows(group):
    """One row per campaign, best attributed rate first; a campaign with no
    store-pixel attribution (a dash) last."""
    rows = []
    for c in group.campaigns:
        rows.append({"campaign": c, "store": campaign_name(group, c), "market": c.market,
                     "impressions": c.impressions, "pacing": pacing(c, group.as_of),
                     "attributed": c.attributed if c.rate is not None else None,
                     "rate": c.rate,
                     "retargeting_ctr": (c.retargeting or {}).get("ctr"),
                     "vehicles": ((group.analyst or {}).get("by_store") or {}).get(c.store_id)})
    rows.sort(key=lambda r: (r["rate"] is None, -(r["rate"] or 0), r["store"]))
    return rows


def scoreboard_pages(rows, per_slide=SCOREBOARD_ROWS_PER_SLIDE):
    """Rows split across slides, evenly: 19 rows read 10 + 9, not 12 + 7."""
    if len(rows) <= per_slide:
        return [rows]
    pages = -(-len(rows) // per_slide)
    size = -(-len(rows) // pages)
    return [rows[i:i + size] for i in range(0, len(rows), size)]


def page_categories(group, sites, limit=6):
    """[{"category","visits","share"}] for a set of sites: the Analyst's own
    page categories on a dealer site, the site's sections otherwise. Shares
    are of page visits (never households: page counts cannot be summed into
    reach)."""
    tally = {}
    for domain in sites:
        for url, visits in (group.site_pages.get(domain) or {}).items():
            category = (service_pages.category(url) if group.is_auto
                        else _section(url))
            tally[category] = tally.get(category, 0) + visits
    total = sum(tally.values())
    rows = sorted(tally.items(), key=lambda kv: (-kv[1], kv[0]))
    shown = [r for r in rows if r[0] != "Other"][:limit]
    # A category under 1% of visits is noise on a slide, once three are shown.
    shown = shown[:3] + [r for r in shown[3:] if total and r[1] / total >= 0.01]
    return ([{"category": name, "visits": visits, "share": visits / total}
             for name, visits in shown] if total else []), total


def _section(url):
    path = [p for p in urlparse(url if "//" in url else f"//{url}").path.split("/") if p]
    if not path:
        return "Homepage"
    return re.sub(r"[-_]+", " ", path[0]).strip().title() or "Other"


def _int(n):
    return f"{int(round(n)):,}"


def _pct(fraction, decimals=2):
    return f"{fraction * 100:.{decimals}f}%"


def summary_lines(group):
    """The group summary's (head, detail) lines, written in code."""
    t = group.totals
    lines = [(f"{len(group.stores)} stores, {len(group.campaigns)} campaigns"
              + (f", {len(group.markets)} markets" if len(group.markets) > 1 else "") + ".",
              f"{_int(t['attributed'])} ads were followed by a site visit.")]
    if t["group_site_visits"] and t["store_site_visits"]:
        lines.append(("Store sites and the group site.",
                      f"Store sites received {_int(t['store_site_visits'])} attributed page visits "
                      f"and the group site {_int(t['group_site_visits'])}. A household that "
                      f"visited both is counted in each."))
    if vehicles_line(group):
        lines.insert(1, vehicles_line(group))
    if group.live_sports:
        lines.append(("Live sports.",
                      f"A further {_int(group.live_sports['impressions'])} impressions for the "
                      f"group."))
    return lines


def highlights(group):
    """3-4 (head, detail) pairs: standout stores and patterns. No DMA is
    named, no delivery or pacing figure sits beside a rate, and online
    conversions never lead."""
    t = group.totals
    out = []
    a = group.analyst
    if a and a["totals"]["new_pct"] is not None and a["totals"]["used_pct"] is not None:
        # New vs Used Look-to-Book leads an auto group's highlights.
        out.append(("New and used vehicles moved at different rates.",
                    f"Look-to-Book was {a['totals']['new_pct']:.1f}% for new vehicles our "
                    f"audience viewed and {a['totals']['used_pct']:.1f}% for used "
                    f"({a['coverage']})."))
    rated = [r for r in scoreboard_rows(group) if r["rate"] is not None]
    if rated:
        top = rated[0]
        out.append((f"{top['store']} led the group.",
                    f"{_pct(top['rate'])} of its impressions were followed by a site visit, against "
                    f"{_pct(t['rate'])} for the group."))
    above = [r for r in rated if r["rate"] > t["rate"]]
    if len(rated) >= 4 and 1 < len(above) < len(rated):
        names = ", ".join(r["store"] for r in above[1:4])
        out.append((f"{len(above)} of {len(rated)} campaigns ran above the group rate.",
                    f"After the leader: {names}." if names else ""))
    clicked = sorted((c for c in group.campaigns
                      if c.retargeting and c.retargeting["clicks"] >= 25),
                     key=lambda c: c.retargeting["ctr"], reverse=True)
    if clicked:
        c = clicked[0]
        out.append((f"{campaign_name(group, c)} had the strongest retargeting response.",
                    f"{_pct(c.retargeting['ctr'])} click-through on "
                    f"{_int(c.retargeting['impressions'])} retargeting impressions, against "
                    f"{_pct(t['retargeting_ctr'])} for the group."))
    store_sites = [d for d, owner in group.profile["sites"].items()
                   if owner not in (GROUP_SITE, IGNORED_SITE)]
    rows, total = page_categories(group, store_sites + group.group_sites, limit=10)
    if group.is_auto and total:
        vdp = sum(r["visits"] for r in rows if r["category"].endswith("VDP"))
        if vdp:
            out.append(("Visitors went to vehicles.",
                        f"{_pct(vdp / total, 0)} of attributed page visits were to vehicle detail "
                        f"pages ({_int(vdp)} page visits)."))
    elif rows:
        out.append((f"{rows[0]['category']} pages drew the most visits.",
                    f"{_pct(rows[0]['share'], 0)} of attributed page visits "
                    f"({_int(rows[0]['visits'])})."))
    return out[:4]


def takeaways(group):
    """Group takeaways: conclusions, each with a figure."""
    t = group.totals
    out = []
    reach = (f" and reached {_int(t['households_reached'])} households"
             if t.get("households_reached") else "")
    out.append(("The campaign put the group in front of its market.",
                f"{_int(t['impressions'])} impressions across {len(group.stores)} stores{reach}."))
    out.append(("Streaming TV sent viewers to the stores' sites.",
                f"{_int(t['attributed'])} ads were followed by a site visit, {_pct(t['rate'])} of "
                f"impressions. {_int(t['visitors'])} households visited a site."))
    if vehicles_line(group):
        out.append(("Vehicles our audience viewed went on to sell.", vehicles_line(group)[1]))
    rated = [r for r in scoreboard_rows(group) if r["rate"] is not None]
    if len(rated) >= 3:
        out.append(("Response differed by store.",
                    f"Attributed rates ran from {_pct(rated[-1]['rate'])} to "
                    f"{_pct(rated[0]['rate'])}, with a median of {_pct(t['median_rate'])}."))
    if t.get("retargeting_clicks"):
        with_rt = sum(1 for c in group.campaigns if c.retargeting)
        out.append(("Retargeting brought viewers back.",
                    f"{_int(t['retargeting_clicks'])} clicks at {_pct(t['retargeting_ctr'])} "
                    f"click-through across {with_rt} campaigns."))
    return out[:4]


VISITORS_FOOTNOTE = ("Visitors are households. A household that visits more than one store is "
                     "counted at each, so store figures do not add up to the group total.")
NO_PIXEL_FOOTNOTE = (f"{NO_VALUE} The store's site pixel is not connected to this campaign, so "
                     f"its site visits cannot be attributed.")
RATE_FOOTNOTE = "Attributed impressions count ads followed by a site visit; visitors count households."
