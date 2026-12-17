"""Stores inside one account: one advertiser, one pixel, several store lines.

A dealer group can also be bought as ONE advertiser whose stores are campaign
lines under one pixel. The attribution export then has no row per store: a
store is a delivery line (a Campaign ID on the delivery export's "DETAILS BY
CAMPAIGN" tab), its response is its audience's row on the attribution
export, and its site is one of the domains the one pixel reports.

What ties a store together:

  * Its line(s), by **Campaign ID** (the roster's optional Campaign ID
    column, or the saved profile). With neither, every line still on air in
    the period's last month is proposed as a store, for the rep to name.
  * Its site, by domain: the roster's homepage, else the domain the line's
    make and place read in.
  * Its rate: the attribution export's audience row(s) for the segments its
    line targets. Two stores on one audience line share that line's rate
    (`basis` "shared": shown for both, with a footnote). An audience that
    other, non-store lines also ran on (an earlier contract) is shown as the
    audience's rate with a footnote (`basis` "audience"), unless an export
    covering only the store-line dates is supplied. A store's own export,
    when uploaded, is used instead (`basis` "own").
  * A directional rate, for the footnote only: the attributed rate over the
    ZIP codes that store alone runs in (`directional_rates`).

A line that is no store's (an earlier contract's lines) counts in the
account's totals and never in a store row.

Modeled months (attribution_modeling) are applied here once: the totals use
the modeled attributed figure, a row that cannot be split by month is scaled
by the lift of the period it covers, and households are the deduplicated
count scaled by the whole period's lift, shown as "about".

Pure: parsed exports in, a `group_report.Group` out (so the group deck's own
story functions read it), with everything account-specific on
`group.account`. No Streamlit, no database, no network.
"""
import calendar
import re
from dataclasses import dataclass, field
from datetime import date

import attribution_modeling as am
import account_service
import audience_tests
import group_report as gr
import service_pages
import store_zip_tiers

PROFILE_KIND = "account"
HOUSEHOLD_ROUND = 100
_SEGMENT_NOISE = {"auto", "make", "intenders", "intender", "expanded", "in", "market", "owners",
                  "shoppers"}


@dataclass
class Line:
    """One Campaign ID on the delivery export."""
    campaign_id: str
    rfpid: str = ""
    names: list = field(default_factory=list)
    segments: list = field(default_factory=list)      # audience segments, largest first
    geos: list = field(default_factory=list)          # geo names, "Zip Option - " removed
    impressions: int = 0
    booked: int = 0
    start: date = None
    end: date = None
    months: list = field(default_factory=list)        # [{"start","end","impressions","uniques"}]

    @property
    def place(self):
        """The place a geo name ends in ("...Test St-Northtown" -> "Northtown")."""
        for geo in self.geos:
            match = re.search(r"-([A-Za-z][A-Za-z .']*)$", geo)
            if match:
                return match.group(1).strip()
        return ""

    @property
    def makes(self):
        """The words a line's segments name once the audience vocabulary is
        taken out ("AUTO Make Lincoln Expanded" -> ["Lincoln"])."""
        out = []
        for segment in self.segments:
            for part in segment.split(","):
                if not part.strip().upper().startswith("AUTO"):
                    continue            # an income or age layer names no make
                for word in re.findall(r"[A-Za-z][A-Za-z-]+", part):
                    if word.lower() not in _SEGMENT_NOISE and word not in out:
                        out.append(word)
        return out


def _join(names):
    names = list(names)
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _full_month(start, end):
    return (start and end and start.day == 1 and (start.year, start.month) == (end.year, end.month)
            and end.day == calendar.monthrange(end.year, end.month)[1])


def delivery_lines(delivery):
    """{campaign_id: Line} from the delivery export, largest first."""
    lines = {}
    for row in getattr(delivery, "campaign_lines", None) or []:
        cid = row.get("campaign_id")
        if not cid:
            continue
        line = lines.setdefault(cid, Line(campaign_id=cid))
        line.impressions += int(row.get("impressions") or 0)
        if row.get("name") and row["name"] not in line.names:
            line.names.append(row["name"])
        if row.get("geo") and row["geo"] not in line.geos:
            line.geos.append(row["geo"])
        if row.get("segment"):
            line.segments.append((row["segment"], int(row.get("impressions") or 0)))
        line.start = min((d for d in (line.start, row.get("start")) if d), default=None)
        line.end = max((d for d in (line.end, row.get("end")) if d), default=None)
        line.rfpid = line.rfpid or next(iter(gr.rfpids_in(row.get("name") or "")), "")
    for line in lines.values():
        sized = {}
        for segment, n in line.segments:
            sized[segment] = sized.get(segment, 0) + n
        line.segments = sorted(sized, key=lambda s: (-sized[s], s))
    by_month = {}
    for row in getattr(delivery, "line_flights", None) or []:
        if row.get("campaign_id") in lines and row.get("start") and row.get("end"):
            key = (row["campaign_id"], row["start"], row["end"])
            month = by_month.setdefault(key, {"start": row["start"], "end": row["end"],
                                              "impressions": 0, "uniques": 0})
            month["impressions"] += int(row.get("impressions") or 0)
            month["uniques"] += int(row.get("uniques") or 0)
            if row.get("geo") and row["geo"] not in lines[row["campaign_id"]].geos:
                lines[row["campaign_id"]].geos.append(row["geo"])
    for (cid, _s, _e), month in sorted(by_month.items(), key=lambda kv: kv[0][1]):
        lines[cid].months.append(month)
    for row in getattr(delivery, "line_booked", None) or []:
        if row.get("campaign_id") in lines:
            lines[row["campaign_id"]].booked += int(row.get("booked") or 0)
    for line in lines.values():
        if line.months:      # the months the line actually ran, not its booked end date
            line.start = min(m["start"] for m in line.months)
            line.end = max(m["end"] for m in line.months)
    return dict(sorted(lines.items(), key=lambda kv: (-kv[1].impressions, kv[0])))


def households_per_month(lines):
    """A store's households reached in an average full month, to the nearest
    hundred: its lines' monthly households over the months they ran from the
    first day to the last. None with no full month."""
    months = {}
    for line in lines:
        for m in line.months:
            if _full_month(m["start"], m["end"]):
                months[m["start"]] = months.get(m["start"], 0) + m["uniques"]
    if not months:
        return None
    return int(round(sum(months.values()) / len(months) / HOUSEHOLD_ROUND)) * HOUSEHOLD_ROUND


WIDEN_FREQUENCY = 5.0        # monthly frequency above this earns the widen nudge


def monthly_frequency(lines):
    """Impressions per household in an average full month, or None. Never
    printed: it only decides whether a store gets the widen-the-audience
    nudge."""
    shown = households = 0
    for line in lines:
        for m in line.months:
            if _full_month(m["start"], m["end"]) and m["uniques"]:
                shown += m["impressions"]
                households += m["uniques"]
    return shown / households if households else None


def on_air_at_end(lines, period_end):
    """The Campaign IDs still on air in the period's last month."""
    if not period_end:
        return list(lines)
    return [cid for cid, line in lines.items()
            if line.end and (line.end.year, line.end.month) == (period_end.year, period_end.month)]


def looks_like_account(attribution, delivery):
    """One client on the attribution export, a line on air at the end of
    the period and two or more sites: worth SUGGESTING stores inside one
    account (several lines, or one line that serves several stores). The rep
    decides."""
    if len(gr.advertiser_clients(attribution)) > 1:
        return False
    lines = delivery_lines(delivery)
    end = max((line.end for line in lines.values() if line.end), default=None)
    sites, _pages = gr._sites(attribution)
    return len(on_air_at_end(lines, end)) >= 1 and len(sites) >= 2


def several_lines(delivery):
    """Two or more lines on air at the end of the period: stores inside one
    account is the likely reading (ticked by default). One line serving
    several sites is offered unticked."""
    lines = delivery_lines(delivery)
    end = max((line.end for line in lines.values() if line.end), default=None)
    return len(on_air_at_end(lines, end)) >= 2


def audience_label(line):
    """A line's audience as a client reads it: "Ford shoppers", or "Honda
    shoppers in households with income of $75,000 or more" when the line
    stacks an income layer on the make."""
    makes = line.makes
    words = f"{' and '.join(makes[:2])} shoppers" if makes else "In-market auto shoppers"
    income = next((m.group(1) for s in line.segments
                   for m in [re.search(r"income\s+(\d+)\s*k\s*plus", s, re.I)] if m), None)
    return words + (f" in households with income of ${income},000 or more" if income else "")


def line_words(group):
    """How an account's lines and stores read: "One campaign line serving 3
    stores", "4 campaign lines, one for each store", "3 campaign lines for 4
    stores"."""
    account = group.account
    lines = len({cid for ids in account["store_lines"].values() for cid in ids})
    stores = len(group.stores)
    if lines == 1:
        return f"One campaign line serving {stores} store{'s' if stores != 1 else ''}"
    if lines == stores:
        return f"{lines} campaign lines, one for each store"
    return f"{lines} campaign lines for {stores} stores"


def all_on_one_line(group):
    """True when every store is on the same line(s): the rate is the line's,
    stated once, and no store is ranked on it."""
    sets = {tuple(sorted(ids)) for ids in group.account["store_lines"].values()}
    return len(sets) == 1 and len(group.stores) > 1


# ---------------------------------------------------------------------------
# The profile: which lines and which site are which store
# ---------------------------------------------------------------------------
def _next_id(profile):
    return gr._next_store_id(profile)


def propose_account_profile(lines, site_visits, advertiser="", existing=None, roster=None,
                            period_end=None):
    """(profile, questions). The saved profile's answers stand; the roster's
    Campaign IDs and homepages fill what they can; a line still on air at
    the period's end that no store owns becomes a store the rep names.
    Nothing here blocks: an unanswered question keeps its guess."""
    profile = gr._copy_profile(existing) if existing else gr.new_profile()
    profile["kind"] = PROFILE_KIND
    for store in profile["stores"]:
        store["campaign_ids"] = [str(c) for c in store.get("campaign_ids") or []]
    profile["name"] = profile.get("name") or gr.tidy_name(advertiser)
    questions = []

    def owner(cid):
        return next((s for s in profile["stores"] if cid in s["campaign_ids"]), None)

    for row in roster or []:
        ids = [c for c in row.get("campaign_ids") or [] if c in lines]
        if not ids:
            continue
        store = next((s for s in profile["stores"]
                      if gr._norm(s.get("name")) == gr._norm(row["store"])), None)
        if store is None:
            store = {"id": _next_id(profile), "name": row["store"], "rfpids": [],
                     "advertisers": [], "sites": [], "campaign_ids": [],
                     "market": row.get("market") or "", "active": row.get("active", True),
                     "confirmed": True, "campaign_labels": {}, "details": {}}
            profile["stores"].append(store)
        for cid in ids:                 # one line may serve several stores
            if cid not in store["campaign_ids"]:
                store["campaign_ids"].append(cid)
        domain = gr.domain_of(row.get("homepage") or "")
        if domain and domain not in profile["sites"]:
            profile["sites"][domain] = store["id"]
            if domain not in store["sites"]:
                store["sites"].append(domain)
        details = {k: row[k] for k in ("zip_count", "audience", "creative", "preview")
                   if row.get(k)}
        if details:
            store.setdefault("details", {}).update(details)

    for cid in on_air_at_end(lines, period_end):
        if owner(cid) is not None:
            continue
        line = lines[cid]
        make = " and ".join(line.makes[:2]) or "Store"
        name = f"{make} ({line.place})" if line.place else make
        store = {"id": _next_id(profile), "name": name, "rfpids": [], "advertisers": [],
                 "sites": [], "campaign_ids": [cid], "market": "", "active": True,
                 "confirmed": False, "campaign_labels": {}, "details": {}}
        profile["stores"].append(store)
        questions.append({"kind": "store_name", "store_id": store["id"], "campaign_id": cid,
                          "text": f"Line {cid} ({', '.join(line.segments) or 'no audience'}"
                                  f"{', ' + line.geos[0] if line.geos else ''}) is reported as "
                                  f"a store named \"{name}\". Name it."})

    # Sites: the domain a store's make and place read in, best fit first.
    open_sites = [d for d in sorted(site_visits, key=lambda d: -site_visits[d])
                  if d not in profile["sites"]]
    scored = []
    for store in profile["stores"]:
        if store["sites"]:
            continue
        tokens = set(gr._tokens(store["name"]))
        for cid in store["campaign_ids"]:
            if cid in lines:
                tokens |= {w.lower() for w in lines[cid].makes}
                tokens |= set(gr._tokens(lines[cid].place))
        for domain in open_sites:
            score = gr.name_score(tokens, domain)
            if score:
                scored.append((-score, -site_visits[domain], store["id"], domain))
    taken, placed = set(), set()
    for neg, _v, sid, domain in sorted(scored):
        if sid in placed or domain in taken:
            continue
        rivals = [s for n, _vv, s, d in scored if d == domain and n == neg and s != sid
                  and s not in placed]
        store = next(s for s in profile["stores"] if s["id"] == sid)
        if rivals:
            continue                    # two stores fit one site equally: the rep assigns it
        store["sites"].append(domain)
        profile["sites"][domain] = sid
        taken.add(domain)
        placed.add(sid)
        questions.append({"kind": "site", "store_id": sid, "domain": domain,
                          "text": f"{domain} is reported as {store['name']}'s site."})
    return profile, questions


# ---------------------------------------------------------------------------
# Rates
# ---------------------------------------------------------------------------
def observed_by_month(attribution, delivery):
    """{first day of month: attributed impressions} the export itself shows:
    its monthly rate times the month's delivered impressions. {} when either
    is missing."""
    delivered = {}
    for day, n in getattr(delivery, "daily_delivery", None) or []:
        day = gr._as_date(day)
        if day:
            key = date(day.year, day.month, 1)
            delivered[key] = delivered.get(key, 0) + int(n or 0)
    return {month: rate * delivered[month]
            for month, rate in getattr(attribution, "month_rates", None) or []
            if month in delivered and rate is not None}


def monthly_series(attribution, delivery, modeled=None, period=(None, None)):
    """Every calendar month of the period, on air or not:
    [{"month","impressions","attributed","rate","modeled","on_air"}]. A
    modeled month's attributed figure is its central value; an off-air month
    has no rate (the chart shows the gap)."""
    delivered = {}
    for day, n in getattr(delivery, "daily_delivery", None) or []:
        day = gr._as_date(day)
        if day:
            key = date(day.year, day.month, 1)
            delivered[key] = delivered.get(key, 0) + int(n or 0)
    rates = dict(getattr(attribution, "month_rates", None) or [])
    keys = sorted(set(delivered) | set(rates))
    start = period[0] or (keys[0] if keys else None)
    end = period[1] or (keys[-1] if keys else None)
    if not (start and end):
        return []
    out, month = [], date(start.year, start.month, 1)
    while month <= end:
        shown = delivered.get(month, 0)
        row = (modeled or {}).get(month)
        attributed = None
        if shown and row is not None:
            attributed = float(row.attributed_modeled)
        elif shown and rates.get(month) is not None:
            attributed = rates[month] * shown
        out.append({"month": month, "impressions": shown, "attributed": attributed,
                    "rate": attributed / shown if shown and attributed is not None else None,
                    "modeled": bool(shown and row is not None), "on_air": bool(shown)})
        month = date(month.year + month.month // 12, month.month % 12 + 1, 1)
    return out


def span_rate(months, first, last):
    """The attributed rate over the months from `first` to `last` (first
    days of months), or None when none of them has a rate."""
    rows = [m for m in months if first <= m["month"] <= last and m["rate"] is not None]
    shown = sum(m["impressions"] for m in rows)
    return sum(m["attributed"] for m in rows) / shown if shown else None


MOMENTUM_LATE_MONTHS = 3
MOMENTUM_MIN_RUN = 4


def momentum(months):
    """The latest unbroken run on air, split into its last three months and
    the months before them: {"early": (first, last, rate), "late": (...),
    "strongest": the late months are the campaign's three best}. None when
    the run is shorter than four months."""
    run = []
    for m in months:
        if m["rate"] is None:
            run = []
        else:
            run.append(m)
    if len(run) < MOMENTUM_MIN_RUN:
        return None
    early, late = run[:-MOMENTUM_LATE_MONTHS], run[-MOMENTUM_LATE_MONTHS:]
    best = sorted((m for m in months if m["rate"] is not None), key=lambda m: -m["rate"])
    return {
        "early": (early[0]["month"], early[-1]["month"],
                  span_rate(months, early[0]["month"], early[-1]["month"])),
        "late": (late[0]["month"], late[-1]["month"],
                 span_rate(months, late[0]["month"], late[-1]["month"])),
        "strongest": ({m["month"] for m in best[:MOMENTUM_LATE_MONTHS]}
                      == {m["month"] for m in late}),
    }


def period_lift(modeled, observed, start=None, end=None):
    """The lift of a period: its months' observed attributed impressions,
    with the modeled months' central values in place, over the observed."""
    if not modeled:
        return 1.0
    inside = [m for m in observed
              if (start is None or (m.year, m.month) >= (start.year, start.month))
              and (end is None or (m.year, m.month) <= (end.year, end.month))]
    seen = sum(observed[m] for m in inside)
    return am.lift(seen, modeled, start, end, observed_by_month=observed) if seen else 1.0


def _segment_key(label):
    """An audience name as both exports spell it ("A, B" and "A,B" are one)."""
    return re.sub(r"\s*,\s*", ",", re.sub(r"\s+", " ", str(label or ""))).strip().lower()


def _audience_rows(attribution):
    return {_segment_key(row.label): row
            for row in getattr(attribution, "by_audience", None) or []}


def store_rate(store_ids, lines, store_of_line, attribution, modeled=None, observed=None,
               stores_lines=None, store_id=None):
    """{"rate","basis","shared_with"} for a store's lines. `store_of_line`
    is {campaign id: [store ids]} (a line may serve several stores).

    `basis`: "line" (its audiences ran on its lines alone), "shared"
    (another store's line ran on the same audience: `shared_with` lists
    those stores) or "audience" (a line that is no store's also ran on it).
    rate None when the export has no row for the line's audiences."""
    rows = _audience_rows(attribution)
    mine = [lines[c] for c in store_ids if c in lines]
    segments = [s for line in mine for s in line.segments]
    keys = list(dict.fromkeys(_segment_key(s) for s in segments))
    found = [rows[k] for k in keys if k in rows]
    delivered = sum(r.delivered_impressions for r in found)
    if not found or not delivered:
        return {"rate": None, "basis": None, "shared_with": [], "raw_rate": None}
    on_same = [line for line in lines.values()
               if {_segment_key(s) for s in line.segments} & set(keys)]
    mine_id = store_id
    shared_with = sorted({sid for line in on_same
                          for sid in store_of_line.get(line.campaign_id, ())} - {mine_id})
    outside = [line for line in on_same if not store_of_line.get(line.campaign_id)]
    basis = "audience" if outside else "shared" if shared_with else "line"
    start = min((line.start for line in on_same if line.start), default=None)
    end = max((line.end for line in on_same if line.end), default=None)
    raw = sum(r.attributed_impressions for r in found) / delivered
    factor = period_lift(modeled, observed or {}, start, end)
    return {"rate": raw * factor, "raw_rate": raw, "basis": basis, "shared_with": shared_with}


def directional_rates(attribution, store_zips, factor=1.0):
    """{store_id: attributed rate} over the ZIP codes only that store runs
    in (a ZIP code on two stores' lists counts for neither). For a footnote
    only. A store with no ZIP code of its own is left out."""
    owners = {}
    for sid, zips in store_zips.items():
        for z in zips:
            owners.setdefault(z, set()).add(sid)
    sums = {}
    for row in getattr(attribution, "by_zip", None) or []:
        mine = owners.get(str(row.label).zfill(5))
        if mine and len(mine) == 1:
            sid = next(iter(mine))
            shown, led = sums.get(sid, (0, 0))
            sums[sid] = (shown + row.delivered_impressions, led + row.attributed_impressions)
    return {sid: led / shown * factor for sid, (shown, led) in sums.items() if shown}


# ---------------------------------------------------------------------------
# The build
# ---------------------------------------------------------------------------
def build_account(attribution, delivery, ott=None, profile=None, roster=None, modeled=None,
                  store_exports=None, store_zips=None, as_of=None, latest=None,
                  polk=None, store_points=None, new_zips=None):
    """A `Group` for stores inside one account. `modeled` is
    {month: attribution_modeling.ModeledMonth} for this advertiser;
    `store_exports` {store_id: attribution export} for a store that has its
    own; `store_zips` {store_id: [ZIP codes]} (the contract's lists);
    `latest` the optional latest-month attribution export (the service
    spot's month). The service spot is the profile's `service_spots`: the
    creatives the rep ticked, never a guess. For the store ZIP pages:
    `polk` {store_id: polk_zip_sales.PolkZipSales}, `store_points`
    {store_id: {"zip": the store's own ZIP code, "point": (lat, lon)}} and
    `new_zips` {store_id: [ZIP codes]} (the rep's picks; absent, the
    suggestion)."""
    lines = delivery_lines(delivery)
    site_visits, site_pages = gr._sites(attribution)
    advertiser = (getattr(attribution, "client_name", "")
                  or next(iter(gr.advertiser_clients(attribution)), ""))
    daily = [gr._as_date(d) for d, _n in (getattr(delivery, "daily_delivery", None) or [])]
    daily = [d for d in daily if d]
    period = (min(daily, default=min((l.start for l in lines.values() if l.start), default=None)),
              max(daily, default=max((l.end for l in lines.values() if l.end), default=None)))
    profile, questions = propose_account_profile(lines, site_visits, advertiser, existing=profile,
                                                 roster=roster, period_end=period[1])
    store_of_line = {}
    for s in profile["stores"]:
        for cid in s["campaign_ids"]:
            if cid in lines:
                store_of_line.setdefault(cid, []).append(s["id"])
    observed = observed_by_month(attribution, delivery)
    modeled = modeled or {}
    whole = period_lift(modeled, observed, period[0], period[1])

    group = gr.Group(name=profile.get("name") or "", profile=profile, questions=questions,
                     site_visits=site_visits, site_pages=site_pages, period=period,
                     as_of=as_of or period[1])
    group.unassigned_sites = sorted(d for d in site_visits if d not in profile["sites"])
    account = {"advertiser": advertiser, "lines": lines, "store_lines": {}, "rates": {},
               "households_month": {}, "frequency": {}, "lift": whole,
               "modeled_months": am.modeled_months_in(modeled, period[0], period[1]),
               "other_lines": [cid for cid in lines if cid not in store_of_line],
               "months": monthly_series(attribution, delivery, modeled, period)}
    for record in profile["stores"]:
        ids = [cid for cid in record["campaign_ids"] if cid in lines]
        store = gr.Store(store_id=record["id"], name=record.get("name") or "",
                         sites=list(record.get("sites") or []), market=record.get("market") or "",
                         active=record.get("active", True), confirmed=bool(record.get("confirmed")))
        if not ids:
            group.inactive_stores.append(store)
            continue
        mine = [lines[cid] for cid in ids]
        own = (store_exports or {}).get(record["id"])
        if own is not None and getattr(own, "delivered_impressions", 0):
            start = min((l.start for l in mine if l.start), default=None)
            end = max((l.end for l in mine if l.end), default=None)
            raw = own.attributed_impressions / own.delivered_impressions
            rate = {"rate": raw * period_lift(modeled, observed, start, end), "raw_rate": raw,
                    "basis": "own", "shared_with": []}
        else:
            rate = store_rate(ids, lines, store_of_line, attribution, modeled, observed,
                              store_id=record["id"])
        impressions = sum(l.impressions for l in mine)
        details = dict(record.get("details") or {})
        details.setdefault("audience", audience_label(mine[0]))
        details["shared_line"] = any(len(store_of_line[cid]) > 1 for cid in ids)
        campaign = gr.Campaign(
            advertiser=store.name, rfpid=" + ".join(dict.fromkeys(l.rfpid for l in mine if l.rfpid)),
            delivered=impressions, delivery_delivered=impressions,
            attributed_own=int(round((rate["rate"] or 0) * impressions)),
            has_store_pixel=rate["rate"] is not None,
            booked=sum(l.booked for l in mine) or None,
            flight_start=min((l.start for l in mine if l.start), default=None),
            flight_end=max((l.end for l in mine if l.end), default=None),
            store_id=store.store_id, market=store.market, details=details)
        store.campaigns = [campaign]
        group.campaigns.append(campaign)
        group.stores.append(store)
        account["store_lines"][store.store_id] = ids
        account["rates"][store.store_id] = rate
        account["households_month"][store.store_id] = households_per_month(mine)
        account["frequency"][store.store_id] = monthly_frequency(mine)

    # The store rows together: their contracts' own row on the export, when
    # those contracts hold store lines only.
    store_rfpids = {lines[c].rfpid for c in store_of_line if lines[c].rfpid}
    other_rfpids = {lines[c].rfpid for c in account["other_lines"]}
    rows = [r for r in getattr(attribution, "rfpid_breakdown", None) or []
            if gr.clean_rfpid(r.get("rfpid")) in {gr.clean_rfpid(x) for x in store_rfpids}]
    store_lines = [lines[c] for c in store_of_line]         # each line once
    start = min((l.start for l in store_lines if l.start), default=None)
    end = max((l.end for l in store_lines if l.end), default=None)
    shown = sum(r["delivered_impressions"] for r in rows)
    account["stores_total"] = {
        "impressions": sum(l.impressions for l in store_lines), "start": start, "end": end,
        "rate": (sum(r["attributed_impressions"] for r in rows) / shown
                 * period_lift(modeled, observed, start, end)
                 if rows and shown and not (store_rfpids & other_rfpids) else None)}
    account["other_impressions"] = sum(lines[c].impressions for c in account["other_lines"])
    if store_zips:
        account["directional"] = directional_rates(attribution, store_zips, whole)

    delivered = (getattr(delivery, "delivered_impressions", None)
                 or getattr(attribution, "delivered_impressions", 0))
    attributed = getattr(attribution, "attributed_impressions", 0) or 0
    households = getattr(attribution, "attributed_unique_visitors", 0) or 0
    group.totals = {
        "impressions": delivered,
        "attribution_impressions": getattr(attribution, "delivered_impressions", 0) or delivered,
        "attributed": int(round(attributed * whole)),
        "rate": attributed * whole / delivered if delivered else 0,
        "visitors": (am.about_households(households, whole) if account["modeled_months"]
                     else households),
        "visitors_about": bool(account["modeled_months"]),
        "households_reached": getattr(delivery, "uniques", None),
        "booked": getattr(delivery, "booked_impressions", None) or None,
        "delivered_against_booked": delivered if getattr(delivery, "booked_impressions", None)
        else None,
        "attributed_own": int(round(attributed * whole)), "attributed_central": 0,
        "retargeting_impressions": getattr(ott, "impressions", None),
        "retargeting_clicks": getattr(ott, "clicks", None),
        "retargeting_ctr": getattr(ott, "ctr", None),
        "store_site_visits": sum(v for d, v in site_visits.items()
                                 if profile["sites"].get(d) not in (None, gr.IGNORED_SITE)),
        "group_site_visits": 0,
        "median_rate": 0,
    }
    rated = sorted(c.rate for c in group.campaigns if c.rate is not None)
    if rated:
        mid = len(rated) // 2
        group.totals["median_rate"] = (rated[mid] if len(rated) % 2
                                       else (rated[mid - 1] + rated[mid]) / 2)
    group.is_auto = gr._is_auto(site_pages)
    on_stores = [lines[c] for c in store_of_line]
    labels = list(dict.fromkeys(audience_label(line) for line in on_stores))
    account["audience"] = labels[0] if len(labels) == 1 else ""
    account["booked"] = sum(line.booked for line in on_stores) or None
    account["idle_pixels"] = [row for row in getattr(attribution, "by_advertiser", None) or []
                              if not row.get("attributed")]
    spots = list(profile.get("service_spots") or [])
    account["service_spot"] = account_service.spot_facts(attribution, delivery, ott, spots,
                                                         latest)
    account["retargeting"] = account_service.retargeting(ott, spots)
    account["service_latest"] = None
    if latest is not None:
        _visits, latest_pages = gr._sites(latest)
        label = account_service.month_words(getattr(latest, "flight_start", None),
                                            getattr(latest, "flight_end", None))
        if label:
            account["service_latest"] = {
                "label": label,
                "by_store": {s.store_id: sum(
                    service_pages.breakdown(latest_pages.get(d))["total"] for d in s.sites)
                    for s in group.stores}}
    # Audiences to test: by the make each store's lines target, never one the
    # account already runs on any line, unless the rep set or cleared the
    # store's own (profile "audience_tests").
    own = profile.get("audience_tests") or {}
    running = [seg for line in lines.values() for seg in line.segments]
    account["audience_tests"] = {
        s.store_id: (audience_tests.clean(own[s.store_id]) if s.store_id in own
                     else audience_tests.for_makes(
                         [m for c in account["store_lines"].get(s.store_id, ())
                          if c in lines for m in lines[c].makes], running))
        for s in group.stores}
    # The widen nudge: a store whose households see the ad more than five
    # times a month. The frequency itself is never printed.
    account["widen"] = [s.store_id for s in group.stores
                        if (account["frequency"].get(s.store_id) or 0) > WIDEN_FREQUENCY]
    account["zip_pages"] = zip_pages(group, account, attribution, lines, period, whole,
                                     store_zips, polk, store_points, new_zips)
    group.account = account
    group.checks = account_checks(group)
    return group


def zip_pages(group, account, attribution, lines, period, factor, store_zips=None, polk=None,
              store_points=None, new_zips=None):
    """{store_id: store_zip_tiers.zip_page facts} for each store with a ZIP
    list whose line has been on air into its third month. Response by ZIP
    code is the whole account's."""
    if not store_zips:
        return {}
    import geo_resolver
    import report_assembly
    points = geo_resolver._data()["zip_points"]
    rows = [{"zip": str(r.label).strip().zfill(5), "impressions": r.delivered_impressions,
             "attributed": r.attributed_impressions}
            for r in getattr(attribution, "by_zip", None) or []
            if str(r.label).strip().isdigit() and r.delivered_impressions]
    ready = {}
    for store in group.stores:
        zips = store_zips.get(store.store_id)
        starts = [lines[c].start for c in account["store_lines"].get(store.store_id, ())
                  if c in lines and lines[c].start]
        month = store_zip_tiers.campaign_month(min(starts, default=None), period[1])
        if not zips:
            continue
        where = (store_points or {}).get(store.store_id) or {}
        home = str(where.get("zip") or "").strip() or None
        center = where.get("point") or (points.get(home.zfill(5)) if home else None)
        ready[store.store_id] = {
            "zips": zips, "home": home, "center": tuple(center) if center else None,
            "month": month, "sales": getattr((polk or {}).get(store.store_id), "sales", None),
            "makes": [m for c in account["store_lines"].get(store.store_id, ())
                      if c in lines for m in lines[c].makes]}
    # Suggested across the account's stores together: never a ZIP code a
    # sister store (the same make) already runs in, and a candidate two
    # sister stores share goes to the nearer one.
    suggested = store_zip_tiers.suggest_for_account(ready, points, geo_resolver.haversine_miles)
    out = {}
    for sid, s in ready.items():
        if s["month"] is None or s["month"] < store_zip_tiers.PAGE_FROM_MONTH:
            continue
        picks = (new_zips or {}).get(sid)
        facts = store_zip_tiers.zip_page(s["zips"], rows, s["sales"], s["home"],
                                         suggested[sid] if picks is None else picks, factor,
                                         report_assembly.zip_place_name)
        if facts:
            facts.update(center=s["center"], suggested=suggested[sid], month=s["month"])
            out[sid] = facts
    return out


def modeled_note(group):
    """The one small footnote for modeled months ("June and July website
    response is modeled."), or "". Nothing else in the deck calls out the
    scaling."""
    return am.footnote((group.account or {}).get("modeled_months") or [])


MOMENTUM_SLIDE_MONTHS = 3


def momentum_facts(group):
    """The Momentum slide's facts for a campaign-to-date account, or None
    with fewer than three months on air: the monthly series, the campaign's
    rate, and (four or more months in the latest run) its last three months
    against the months before them, with one sentence."""
    account = group.account or {}
    months = account.get("months") or []
    on_air = [m for m in months if m["rate"] is not None]
    if len(on_air) < MOMENTUM_SLIDE_MONTHS:
        return None
    split = momentum(months)
    sentence = ""

    def span(first, last):
        return f"{first:%B}" if first == last else f"{first:%B} to {last:%B}"

    spans = None
    if split and split["early"][2] is not None and split["late"][2] is not None:
        early, late = split["early"], split["late"]
        spans = [(span(early[0], early[1]), early[2]), (span(late[0], late[1]), late[2])]
        if late[2] > early[2]:
            sentence = (f"The attributed rate rose from {early[2] * 100:.1f}% for "
                        f"{spans[0][0]} to {late[2] * 100:.1f}% for {spans[1][0]}"
                        + (", the campaign's three strongest months." if split["strongest"]
                           else "."))
        else:
            sentence = (f"The attributed rate was {early[2] * 100:.1f}% for {spans[0][0]} and "
                        f"{late[2] * 100:.1f}% for {spans[1][0]}.")
    return {"months": months, "rate": group.totals["rate"], "spans": spans,
            "sentence": sentence, "off_air": any(m["rate"] is None for m in months),
            "modeled": any(m.get("modeled") for m in months)}


def rate_footnotes(group):
    """The footnote sentences a store's rate needs, in store order, each
    once: a shared audience line (with the directional rates when the ZIP
    lists allow them) and an audience that ran on other lines too."""
    account = group.account
    names = {s.store_id: s.name for s in group.stores}
    out, told = [], set()
    for store in group.stores:
        rate = account["rates"].get(store.store_id) or {}
        if rate.get("basis") == "shared":
            key = tuple(sorted({store.store_id, *rate["shared_with"]}))
            if key in told:
                continue
            told.add(key)
            text = (f"* {_join([names[s] for s in key if s in names])} share one "
                    f"audience line, so their attributed rate is reported together")
            directional = account.get("directional") or {}
            if all(s in directional for s in key):
                parts = [f"{directional[s] * 100:.1f}% for {names[s]}" for s in key]
                text += ("; in ZIP codes where only one of them runs, the rate was "
                         + _join(parts))
            out.append(text + ".")
        elif rate.get("basis") == "audience":
            out.append(f"† {store.name}'s attributed rate is for its audience across the "
                       f"whole campaign, including the lines that ran before the store lines.")
    return out


def account_checks(group):
    """The rep review list for an account (never in the deck)."""
    account, checks = group.account, []
    for cid in account["other_lines"]:
        line = account["lines"][cid]
        checks.append({"kind": "line_no_store", "subject": cid,
                       "text": (f"Line {cid} ({', '.join(line.segments) or 'no audience'}, "
                                f"{line.impressions:,} impressions) is no store's. It counts in "
                                f"the totals and not in a store row.")})
    for store in group.stores:
        rate = account["rates"].get(store.store_id) or {}
        if rate.get("rate") is None:
            checks.append({"kind": "no_audience_row", "subject": store.name,
                           "store_id": store.store_id,
                           "text": f"{store.name}: the attribution export has no row for its "
                                   f"line's audience, so its attributed rate is a dash."})
        elif rate.get("basis") == "audience":
            checks.append({"kind": "audience_spans", "subject": store.name,
                           "store_id": store.store_id,
                           "text": (f"{store.name}: its audience also ran on a line outside the "
                                    f"store rows, so its rate includes that line. Upload an "
                                    f"export covering only the store-line dates to separate "
                                    f"them.")})
        if not store.sites:
            checks.append({"kind": "no_site", "subject": store.name, "store_id": store.store_id,
                           "text": f"{store.name} has no site assigned. Assign one in "
                                   f"\"Stores and sites\"."})
    for domain in group.unassigned_sites:
        checks.append({"kind": "site_no_store", "subject": domain,
                       "text": (f"{domain} ({group.site_visits.get(domain, 0):,} page views) is "
                                f"no store's site. Assign it to a store, or add it as its own "
                                f"store, in \"Stores and sites\".")})
    # No review line for an advertiser row with no pixel and no attributed
    # impressions (2026-12-17): every export has one. It is the delivered
    # impressions that no attributed visit followed, not a missing site.
    for question in group.questions:
        checks.append({"kind": "guess:" + question["kind"],
                       "subject": question.get("domain") or question.get("campaign_id", ""),
                       "text": "Assumed: " + question["text"]})
    return checks


# ---------------------------------------------------------------------------
# Audience mismatch (2026-12-17). A store whose make has no make audience in
# the delivery export's segment names, while another make has one: a Ford
# store in an account whose only make audience is Honda shoppers. For the
# rep's review list only, never client copy by itself; if the rep ticks it,
# the next steps gain "Add an audience for <make> shoppers". A store with no
# make (a commercial or used-only site) is never a mismatch.
# ---------------------------------------------------------------------------
_NO_MAKE_RE = re.compile(r"\b(?:commercial|fleet|work ?trucks?|trucks?|used|pre-?owned|"
                         r"wholesale|outlet|budget|collision|rental)\b|worktruck", re.IGNORECASE)


def _make_names():
    """The makes on file (audience_tests.csv), longest first, as written."""
    names = [m for m in audience_tests.table() if m != audience_tests.ANY_MAKE]
    return sorted(names, key=lambda m: (-len(m), m))


def _make_pattern(make):
    return re.compile(r"(?<![a-z])" + re.escape(make).replace("\\ ", "[ -]?").replace("\\-", "[ -]?")
                      + r"(?![a-z])", re.IGNORECASE)


def _display_make(make):
    special = {"bmw": "BMW", "gmc": "GMC", "mercedes-benz": "Mercedes-Benz"}
    return special.get(make, make.title())


def store_makes(name, sites=()):
    """The makes a store sells, in the order its name gives them ("QA Ford
    Lincoln" -> ["Ford", "Lincoln"]), read from its name, else from its
    site's address ("qatesthonda.example" -> ["Honda"]). [] for a store with
    none: a commercial, fleet, truck or used-only site, or a name and site
    that read as no make."""
    text = str(name or "")
    if _NO_MAKE_RE.search(text) or any(_NO_MAKE_RE.search(str(d)) for d in sites or ()):
        return []
    found = [(m, _make_pattern(m).search(text)) for m in _make_names()]
    found = [(hit.start(), m) for m, hit in found if hit]
    if not found:
        hosts = " ".join(str(d).split(".")[0] for d in sites or ()).replace("-", "")
        for m in _make_names():
            hit = re.search(re.escape(m.replace(" ", "").replace("-", "")), hosts, re.IGNORECASE)
            if hit:
                found.append((hit.start(), m))
    out = []
    for _at, m in sorted(found):
        if _display_make(m) not in out:
            out.append(_display_make(m))
    return out


def store_make(name, sites=()):
    """The one make a store sells, or "" when it has none or several."""
    makes = store_makes(name, sites)
    return makes[0] if len(makes) == 1 else ""


def make_audiences(lines):
    """The makes that have a make audience in the delivery export's segment
    names ("AUTO Make Honda Intenders" -> Honda), as display names."""
    out = []
    for line in (lines or {}).values():
        for segment in line.segments:
            for part in str(segment).split(","):
                if not re.match(r"\s*AUTO\b.*\bmake\b", part, re.IGNORECASE):
                    continue
                for make in _make_names():
                    if _make_pattern(make).search(part) and _display_make(make) not in out:
                        out.append(_display_make(make))
    return out


def audience_mismatches(group):
    """[{"store_id", "store", "make", "makes", "have"}] -- each store in the
    report none of whose makes has a make audience while another make does.
    A store named for two makes is checked against both: one of them having
    an audience is enough, and with neither, "make" names both ("Ford and
    Lincoln"). [] when the account runs no make audience at all (nothing to
    be mismatched with)."""
    have = make_audiences((group.account or {}).get("lines") or {})
    if not have:
        return []
    out = []
    for store in group.stores:
        makes = store_makes(store.name, store.sites)
        if makes and not any(m in have for m in makes):
            out.append({"store_id": store.store_id, "store": store.name, "makes": makes,
                        "make": " and ".join(makes), "have": list(have)})
    return out


def mismatch_review_line(m):
    return (f"{m['store']}: the delivery export has no audience for "
            f"{' or '.join(m.get('makes') or [m['make']])} shoppers; it "
            f"has one for {_join_makes(m['have'])}. Tick the line under Next steps to "
            f"recommend adding one.")


def mismatch_next_step(make):
    return f"Add an audience for {make} shoppers"


def _join_makes(makes):
    makes = [f"{m} shoppers" for m in makes]
    return makes[0] if len(makes) == 1 else ", ".join(makes[:-1]) + " and " + makes[-1]


# ---------------------------------------------------------------------------
# "Stores and sites", by site (2026-12-17). One row per site found in the
# export, each with a tick: nothing to type. An account with saved stores
# keeps them exactly as saved, and a site found since is an unticked row
# marked new. An account with no saved stores gets every site as a row,
# ticked at SITE_TICK_SHARE of the page views or more. No site is ever merged
# into a store by a rule: the rep picks "Part of" when a site belongs to
# another row's store.
# ---------------------------------------------------------------------------
SITE_TICK_SHARE = 0.05
NEW_SITE_NOTE = "new"


def site_rows(group, site_visits, saved=False, analyst_names=None, account=""):
    """The panel's rows, [{"use", "store", "site", "page_views", "share",
    "part_of", "note", "_id", "lines"}]: first the proposal's stores (one row
    per store site; a store with no site keeps one row with a blank site),
    then every site no store has, most page views first.

    `saved`: the account's stores came from a saved profile. Then every saved
    store's row is ticked whatever its share, and a site no store has is
    unticked and noted "new". Otherwise a row is ticked when its site carries
    `SITE_TICK_SHARE` of the page views or more. A store that is a campaign
    line of its own stays ticked whatever its site carries (a store with no
    site, or a store with a line in an account of several lines): the line
    makes it a store, and unticking is the rep's call.

    A row's name: the store's own (the saved list, or the roster), else the
    Analyst file's dealer for that site (`analyst_names`), else the account
    name plus the site."""
    site_visits = {d: int(n or 0) for d, n in (site_visits or {}).items()}
    total = sum(site_visits.values())
    analyst_names = analyst_names or {}
    store_lines = (group.account or {}).get("store_lines") or {}

    def share(domain):
        return site_visits.get(domain, 0) / total if total else 0.0

    several_lines = len({cid for ids in store_lines.values() for cid in ids}) > 1
    confirmed = {s["id"]: bool(s.get("confirmed")) for s in group.profile.get("stores") or []}

    def named(domain):
        return analyst_names.get(domain) or (f"{account} ({domain})" if account else domain)
    rows, seen = [], set()
    for store in group.stores:
        lines = list(store_lines.get(store.store_id, []))
        sites = list(store.sites) or [""]
        # A name the app guessed from a line's audience ("Honda") gives way
        # to the Analyst file's dealer, else the account plus the site; a
        # saved or roster name stands.
        guessed = not saved and not confirmed.get(store.store_id) and len(sites) == 1 and sites[0]
        label = named(sites[0]) if guessed else store.name
        for domain in sites:
            seen.add(domain)
            rows.append({
                "use": (True if saved or not domain or (lines and several_lines)
                        else share(domain) >= SITE_TICK_SHARE),
                "store": label, "site": domain, "page_views": site_visits.get(domain, 0),
                "share": share(domain), "part_of": "", "note": "",
                "_id": store.store_id, "lines": lines})
    left_out = {d for d, owner in (group.profile.get("sites") or {}).items()
                if owner == gr.IGNORED_SITE}
    for domain in sorted((d for d in site_visits if d not in seen),
                         key=lambda d: (-site_visits[d], d)):
        name = named(domain)
        # A site the rep left out before stays unticked and is not "new".
        known = domain in left_out
        rows.append({"use": False if saved or known else share(domain) >= SITE_TICK_SHARE,
                     "store": name, "site": domain, "page_views": site_visits[domain],
                     "share": share(domain), "part_of": "",
                     "note": NEW_SITE_NOTE if saved and not known else "", "_id": "",
                     "lines": []})
    return rows


def apply_site_rows(profile, rows, name=None):
    """The site rows laid over a profile (`store_table_from_site_rows`, then
    `apply_store_table`). A site whose row is unticked is recorded as left
    out, so no rule places it with a store behind the rep's back and a saved
    account does not offer it as new again."""
    out = apply_store_table(profile, store_table_from_site_rows(rows), name)
    for r in rows:
        if r.get("site") and r["site"] not in out["sites"]:
            out["sites"][r["site"]] = gr.IGNORED_SITE
    return out


def store_table_from_site_rows(rows):
    """The ticked site rows as `apply_store_table` records ({"_id", "Store",
    "Sites", "Campaign IDs"}): a row with "part_of" adds its site to that
    store (named by its row's store name) and is no store itself; rows of one
    store share one record; an unticked row is left out, so its site belongs
    to no store and its store, if it has no other ticked row, is not in the
    report."""
    records, order = {}, []
    ticked = [r for r in rows if r.get("use")]
    names = {str(r["store"]).strip() for r in ticked if not str(r.get("part_of") or "").strip()}
    for r in ticked:
        target = str(r.get("part_of") or "").strip()
        if target and target in names and target != str(r["store"]).strip():
            continue                                    # placed below, with its store
        key = r.get("_id") or f"name:{str(r['store']).strip()}"
        if key not in records:
            records[key] = {"_id": r.get("_id") or None, "Store": str(r["store"]).strip(),
                            "Sites": [], "Campaign IDs": ", ".join(r.get("lines") or [])}
            order.append(key)
        if r.get("site"):
            records[key]["Sites"].append(r["site"])
    by_name = {records[k]["Store"]: records[k] for k in order}
    for r in ticked:
        target = str(r.get("part_of") or "").strip()
        if target and target in by_name and target != str(r["store"]).strip() and r.get("site"):
            by_name[target]["Sites"].append(r["site"])
    return [dict(records[k], Sites=", ".join(dict.fromkeys(records[k]["Sites"]))) for k in order]


def apply_store_table(profile, rows, name=None):
    """The rep's "Stores and sites" table laid over a profile: each row is
    {"_id", "Store", "Sites", "Campaign IDs"}. A row with no id is a new
    store (a site that is its own store on a line another store already
    has); a store whose row was removed is dropped. A new store with no
    Campaign ID takes the account's only line when there is one."""
    out = gr._copy_profile(profile)
    out["kind"] = PROFILE_KIND
    if name is not None:
        out["name"] = name.strip() or out.get("name") or ""
    known = {s["id"]: s for s in out["stores"]}
    every = sorted({cid for s in out["stores"] for cid in s.get("campaign_ids") or []})
    stores, sites = [], {}
    for row in rows:
        store_name = str(row.get("Store") or "").strip()
        if not store_name:
            continue
        sid = row.get("_id") if row.get("_id") in known else None
        store = dict(known[sid]) if sid else {
            "id": "", "rfpids": [], "advertisers": [], "market": "", "active": True,
            "campaign_labels": {}, "details": {}}
        store["name"] = store_name
        store["confirmed"] = True
        ids = re.findall(r"\d{5,}", str(row.get("Campaign IDs") or ""))
        store["campaign_ids"] = ids or (list(every) if len(every) == 1 else [])
        domains = [gr.domain_of(part) for part in str(row.get("Sites") or "").split(",")]
        store["sites"] = [d for d in dict.fromkeys(domains) if d]
        stores.append(store)
    used = {s["id"] for s in stores if s["id"]}
    n = 1
    for store in stores:
        if not store["id"]:
            while f"s{n}" in used:
                n += 1
            store["id"] = f"s{n}"
            used.add(store["id"])
        for domain in store["sites"]:
            sites.setdefault(domain, store["id"])
    out["stores"], out["sites"] = stores, sites
    return out
