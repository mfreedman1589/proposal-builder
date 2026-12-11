"""What the group report says: every figure, table row, standout, finding
and code-built sentence on its slides, computed from a `Group`.

Pure (no Streamlit, no database, no network, no model call). The deck
(group_report_slides.py) draws what this returns; the one model call
(group_takeaways.py) rewrites only the store takeaways, from `store_facts`.

Standing rules: sold-vehicle figures are inventory the audience viewed that
has since moved, never sales credited to the campaign; "viewed", never
"shopped"; new vs used leads the vehicle story; households and ads are never
one figure; nothing prorated (a figure an export does not give per campaign
is not shown per campaign); no pacing commentary; no daypart, publisher or
ZIP-concentration advice.
"""
import statistics

import analyst_categories
import group_report as gr
import vehicle_models

NO_VALUE = gr.NO_VALUE
SCOREBOARD_ROWS_PER_SLIDE = 22
HOUSEHOLD_ADS_HIGH, HOUSEHOLD_ADS_LOW = 2.0, 0.5    # attributed ads per visiting household
                                                    # vs the group median (review list only)
ZIP_TIER_MONTHS = 2          # the ZIP-tier line shows in months one and two

# The Analyst's page categories in a client's words.
PAGE_LABELS = {
    "New VDP": "New vehicle pages", "Used VDP": "Used vehicle pages", "Homepage": "Homepage",
    "New Car Search": "New inventory search", "Used Car Search": "Used inventory search",
    "General Search": "Inventory search", "Incentives/Offers": "Offers and incentives",
    "Online Conversions": "Forms and tools", "Service": "Service", "Other": "Other pages",
}


def _int(n):
    return f"{int(round(n)):,}"


def _pct(fraction, decimals=2):
    return f"{fraction * 100:.{decimals}f}%"


def _share(part, whole):
    return part / whole if whole else None


def _join(names):
    names = [n for n in names if n]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _ordinal_word(n):
    return {1: "", 2: "second-", 3: "third-"}.get(n)


def _number_word(n):
    return {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight",
            9: "nine", 10: "ten"}.get(n, str(n))


def _median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def _date(d):
    return f"{d.strftime('%b')} {d.day}" if d else ""


# ---------------------------------------------------------------------------
# Counts (cover, summary): from the built group, never typed
# ---------------------------------------------------------------------------
def counts(group):
    """{"stores","campaigns","retargeting_stores","retargeting_campaigns",
    "booked","delivered_against_booked"}. A campaign's goal is counted once
    however many delivery lines its RFPID has (group_report._attach_delivery
    already folds a goal repeated on every line)."""
    booked = [c for c in group.campaigns if c.booked]
    return {
        "stores": len(group.stores), "campaigns": len(group.campaigns),
        "retargeting_campaigns": sum(1 for c in group.campaigns if c.retargeting),
        "retargeting_stores": sum(1 for s in group.stores
                                  if any(c.retargeting for c in s.campaigns)),
        "booked": sum(c.booked for c in booked) or None,
        "delivered_against_booked": sum(c.impressions for c in booked) or None,
    }


def vehicles(group, store=None):
    """The sold-vehicle figures for the group (store sites, each VIN once) or
    one store, or None."""
    a = group.analyst
    if not a:
        return None
    if store is None:
        return a["totals"] if a["totals"].get("viewed") else None
    return (a.get("by_store") or {}).get(store.store_id)


def _sold_pct(figures, kind=None):
    if not figures:
        return None
    if kind is None:
        return _share(figures["sold"], figures["viewed"])
    return _share(figures.get(f"{kind}_sold", 0), figures.get(f"{kind}_viewed", 0))


def new_used_text(figures):
    """"25% new · 45% used", or "" when neither is known."""
    parts = [f"{_sold_pct(figures, kind) * 100:.0f}% {kind}" for kind in ("new", "used")
             if _sold_pct(figures, kind) is not None]
    return "  ·  ".join(parts)


# ---------------------------------------------------------------------------
# Stores
# ---------------------------------------------------------------------------
def store_rows(group):
    """One row per store, best attributed rate first (a store with no
    store-pixel attribution last). Rates are over the attribution export's
    own impression count; `visitors` are households on the store's own
    site(s); nothing here is prorated."""
    rows = []
    for store in group.stores:
        rated = [c for c in store.campaigns if c.rate is not None]
        base = sum(c.delivered for c in rated)
        attributed = sum(c.attributed for c in rated)
        visitors = sum(c.visitors_own for c in rated) if rated else None
        figures = vehicles(group, store)
        rows.append({
            "store": store, "name": store.name, "market": store.market,
            "impressions": sum(c.impressions for c in store.campaigns),
            "attributed": attributed if rated else None,
            "rate": _share(attributed, base) if rated else None,
            "visitors": visitors,
            "visitor_rate": _share(visitors, base) if rated else None,
            "central_visitors": sum(c.visitors_central for c in store.campaigns) or None,
            "ads_per_household": _share(attributed, visitors) if rated and visitors else None,
            "vehicles": figures, "sold_pct": _sold_pct(figures),
        })
    rows.sort(key=lambda r: (r["rate"] is None, -(r["rate"] or 0), r["name"]))
    return rows


def medians(rows):
    return {"rate": _median(r["rate"] for r in rows),
            "visitor_rate": _median(r["visitor_rate"] for r in rows),
            "sold_pct": _median(r["sold_pct"] for r in rows)}


def _ranks(rows, key):
    """{store_id: rank} (1 = highest) over the rows that have the value; a
    tie shares the better rank."""
    have = sorted((r for r in rows if r.get(key) is not None), key=lambda r: -r[key])
    out, last, rank = {}, None, 0
    for i, r in enumerate(have, 1):
        if r[key] != last:
            rank, last = i, r[key]
        out[r["store"].store_id] = rank
    return out


def top_viewed_models(group, sites, limit=5, places=()):
    """[{"model","views"}] for a set of sites: page views of vehicle pages by
    model, from the URL report."""
    tally = {}
    for domain in sites:
        for url, visits in (group.site_pages.get(domain) or {}).items():
            if not analyst_categories.categorize(url).endswith("VDP"):
                continue
            model = vehicle_models.model_from_url(url, places)
            if model:
                tally[model] = tally.get(model, 0) + visits
    rows = sorted(tally.items(), key=lambda kv: (-kv[1], kv[0]))
    return [{"model": m, "views": v} for m, v in rows[:limit]]


def standouts(group, rows):
    """{store_id: one line}: what is notable about each store on the
    scoreboard, computed. "" when nothing is."""
    metrics = (("rate", "attributed rate"), ("visitor_rate", "visitor rate"),
               ("sold_pct", "share of viewed vehicles sold"))
    ranks = {key: _ranks(rows, key) for key, _label in metrics}
    size = _ranks(rows, "impressions")
    sold_count = _ranks([{**r, "sold_n": (r["vehicles"] or {}).get("sold")} for r in rows], "sold_n")
    med = medians(rows)
    out = {}
    for r in rows:
        sid = r["store"].store_id
        parts = []
        for key, label in metrics:
            rank = ranks[key].get(sid)
            if rank in (1, 2) and len(ranks[key]) >= 3:
                parts.append(f"{_ordinal_word(rank)}highest {label}")
        if size.get(sid) == 1 and len(size) >= 3:
            parts.append("largest campaign")
        if sold_count.get(sid) == 1 and len(sold_count) >= 3:
            parts.append("most viewed vehicles sold")
        if not parts:
            rate_rank, visit_rank = ranks["rate"].get(sid), ranks["visitor_rate"].get(sid)
            if rate_rank and visit_rank and rate_rank - visit_rank >= 3:
                parts.append("ranks higher on visitors than on attributed rate")
            elif (r["sold_pct"] is not None and med["sold_pct"] is not None
                  and r["sold_pct"] >= med["sold_pct"] and r["rate"] is not None
                  and med["rate"] and r["rate"] < med["rate"]):
                parts.append("above the median on viewed vehicles sold")
            else:
                top = top_viewed_models(group, r["store"].sites, limit=1)
                if top:
                    model = vehicle_models.short_model(top[0]["model"])
                    parts.append(f"{model} was the most-viewed model")
        text = " and ".join(parts[:2])
        out[sid] = text[:1].upper() + text[1:]
    return out


def scoreboard(group):
    """{"rows", "median", "total", "standouts"} for the Store Scoreboard."""
    rows = store_rows(group)
    med = medians(rows)
    t = group.totals
    total = {"impressions": t["impressions"], "rate": t["rate"], "visitors": t["visitors"],
             "visitor_rate": _share(t["visitors"], t["attribution_impressions"]),
             "vehicles": vehicles(group), "sold_pct": _sold_pct(vehicles(group))}
    return {"rows": rows, "median": med, "total": total, "standouts": standouts(group, rows)}


def scoreboard_pages(rows, per_slide=SCOREBOARD_ROWS_PER_SLIDE):
    return gr.scoreboard_pages(rows, per_slide)


# ---------------------------------------------------------------------------
# Group findings (How the Stores Compare): up to four, each computed
# ---------------------------------------------------------------------------
def _area(market):
    """"Washington, DC" -> "Washington-area"."""
    return f"{market.split(',')[0]}-area" if market else ""


def findings(group, rows=None):
    """Up to four (head, detail) findings, strongest pattern first."""
    rows = rows if rows is not None else store_rows(group)
    rated = [r for r in rows if r["rate"] is not None]
    out = []

    # 1. One market holds the top of the table.
    if len({r["market"] for r in rated if r["market"]}) > 1 and len(rated) >= 4:
        lead = rated[0]["market"]
        run = 0
        for r in rated:
            if r["market"] != lead:
                break
            run += 1
        if lead and 3 <= run < len(rated):
            names = _join([r["name"] for r in rated[:2]])
            out.append((f"{_area(lead)} stores led",
                        f"The {_number_word(run)} highest attributed rates all came from "
                        f"{_area(lead)} stores, led by {names}."))

    # 2. Visitor rate against attributed rate.
    rate_rank, visit_rank = _ranks(rows, "rate"), _ranks(rows, "visitor_rate")
    if len(visit_rank) >= 4:
        top_rate = {sid for sid, k in rate_rank.items() if k <= 2}
        top_visit = {sid for sid, k in visit_rank.items() if k <= 2}
        movers = [r["name"] for r in sorted(rows, key=lambda r: visit_rank.get(r["store"].store_id, 99))
                  if rate_rank.get(r["store"].store_id) and visit_rank.get(r["store"].store_id)
                  and rate_rank[r["store"].store_id] - visit_rank[r["store"].store_id] >= 3][:3]
        head = ("Visitor rate tells a similar story" if top_rate == top_visit
                else "Visitor rate ranks the stores differently")
        lead = ("The same two stores lead on households visiting."
                if top_rate == top_visit else
                f"{_join([r['name'] for r in rows if r['store'].store_id in top_visit])} "
                f"lead on households visiting.")
        if movers:
            out.append((head, f"{lead} {_join(movers)} "
                              f"{'rank' if len(movers) > 1 else 'ranks'} higher on visitors than "
                              f"on attributed rate."))
        elif top_rate == top_visit:
            out.append((head, lead))

    # 3. Used against new (leads the vehicle story).
    both = [r for r in rows if _sold_pct(r["vehicles"], "new") is not None
            and _sold_pct(r["vehicles"], "used") is not None]
    whole = vehicles(group)
    if len(both) >= 2 and whole:
        used_ahead = sum(1 for r in both
                         if _sold_pct(r["vehicles"], "used") > _sold_pct(r["vehicles"], "new"))
        lead_kind, n = (("used", used_ahead) if used_ahead * 2 >= len(both)
                        else ("new", len(both) - used_ahead))
        out.append((f"A larger share of {lead_kind} vehicles sold",
                    f"At {n} of {len(both)} stores, a larger share of the {lead_kind} vehicles "
                    f"the audience viewed has sold. Across store sites, "
                    f"{_sold_pct(whole) * 100:.0f}% of all viewed vehicles have since sold."))

    # 4. What drew the views.
    leaders = []
    for r in rows:
        top = top_viewed_models(group, r["store"].sites, limit=1)
        if top:
            leaders.append((r, top[0]["model"]))
    if len(leaders) >= 3:
        pickups = sum(1 for _r, model in leaders if vehicle_models.is_full_size_pickup(model))
        tally = {}
        for _r, model in leaders:
            if not vehicle_models.is_full_size_pickup(model):
                tally[model] = tally.get(model, 0) + 1
        other = max(tally.items(), key=lambda kv: kv[1], default=None)
        parts = []
        if pickups >= 2:
            parts.append(f"A full-size pickup was the most-viewed model at {pickups} of "
                         f"{len(leaders)} stores")
        if other and other[1] >= 2:
            name = vehicle_models.short_model(other[0])
            parts.append(f"{name} led at {_number_word(other[1])} stores" if parts
                         else f"{name} was the most-viewed model at {other[1]} of "
                              f"{len(leaders)} stores")
        if parts:
            head = ("Trucks drew the views" if pickups >= 2 else
                    f"{vehicle_models.short_model(other[0])} drew the views")
            out.append((head, ", and ".join(parts) + "."))
    return out[:4]


def compare_headline(rows):
    med = medians(rows)["rate"]
    rated = [r for r in rows if r["rate"] is not None]
    if med is None or not rated:
        return "Every store against the group median"
    above = sum(1 for r in rated if r["rate"] >= med)
    return (f"{above} of {len(rated)} stores ran at or above the group's median attributed rate "
            f"of {_pct(med)}")


# ---------------------------------------------------------------------------
# Pages by type, models (group and store)
# ---------------------------------------------------------------------------
def store_site_list(group):
    return [d for s in group.stores for d in s.sites]


def page_types(group, sites, limit=6, rest_label=None):
    """([{"label","views","share"}], total) for a set of sites, in a
    client's words. With `rest_label`, the rows past `limit` (and "Other")
    are folded into one closing row so the table adds up."""
    tally = {}
    for domain in sites:
        for url, visits in (group.site_pages.get(domain) or {}).items():
            category = analyst_categories.categorize(url) if group.is_auto else gr._section(url)
            tally[category] = tally.get(category, 0) + visits
    total = sum(tally.values())
    if not total:
        return [], 0
    ranked = sorted(((c, v) for c, v in tally.items() if c != "Other"),
                    key=lambda kv: (-kv[1], kv[0]))
    shown = ranked[:limit - 1] if rest_label else ranked[:limit]
    rows = [{"label": PAGE_LABELS.get(c, c), "views": v, "share": v / total, "category": c}
            for c, v in shown]
    if rest_label:
        rest = total - sum(r["views"] for r in rows)
        if rest:
            rows.append({"label": rest_label, "views": rest, "share": rest / total,
                         "category": "rest"})
    return rows, total


def _category_views(group, sites):
    out = {}
    for domain in sites:
        for url, visits in (group.site_pages.get(domain) or {}).items():
            category = analyst_categories.categorize(url)
            out[category] = out.get(category, 0) + visits
    return out


def shoppers(group):
    """The Shoppers and Vehicles slide's facts, or None with nothing to show.
    Store sites only."""
    sites = store_site_list(group)
    views = _category_views(group, sites) if group.is_auto else {}
    total = sum(views.values())
    figures = vehicles(group)
    if not total and not figures:
        return None
    new, used = views.get("New VDP", 0), views.get("Used VDP", 0)
    rows, _total = page_types(group, sites, limit=5, rest_label="Searches, offers and other")
    sold_models = ([{"model": m["model"], "viewed": m["viewed"], "sold": m["sold"]}
                    for m in figures.get("models") or [] if m["sold"]][:8] if figures else [])
    sentence = ""
    new_pct, used_pct = _sold_pct(figures, "new"), _sold_pct(figures, "used")
    if new_pct is not None and used_pct is not None and new + used:
        lead, lead_pct, other, other_pct = (("used", used_pct, "new", new_pct)
                                            if used_pct >= new_pct else
                                            ("new", new_pct, "used", used_pct))
        lead_views = used if lead == "used" else new
        sentence = (f"{lead.capitalize()} vehicles drew {lead_views / (new + used) * 100:.0f}% of "
                    f"vehicle page views, and a larger share of them has sold: "
                    f"{lead_pct * 100:.0f}% of the {lead} vehicles viewed have since sold, against "
                    f"{other_pct * 100:.0f}% of the {other}.")
    return {"vehicles": figures, "new_views": new, "used_views": used,
            "service_views": views.get("Service", 0), "vehicle_views": new + used,
            "page_rows": rows, "total_views": total,
            "viewed_models": top_viewed_models(group, sites, limit=8),
            "sold_models": sold_models, "sentence": sentence,
            "stores": len([s for s in group.stores if s.sites])}


# ---------------------------------------------------------------------------
# Group summary
# ---------------------------------------------------------------------------
def _used_ahead(rows):
    both = [r for r in rows if _sold_pct(r["vehicles"], "new") is not None
            and _sold_pct(r["vehicles"], "used") is not None]
    ahead = sum(1 for r in both
                if _sold_pct(r["vehicles"], "used") > _sold_pct(r["vehicles"], "new"))
    return ahead, len(both)


def _sports_words(group):
    """"live NFL and college football", from the live sports packages."""
    sports = group.live_sports or {}
    text = (sports.get("package") or "").upper()
    names = [word for key, word in (("NFL", "NFL"), ("NCAAF", "college football"),
                                    ("NCAAB", "college basketball"), ("NBA", "NBA"),
                                    ("MLB", "MLB"), ("NHL", "NHL"), ("GOLF", "golf"),
                                    ("MOTORSPORT", "motorsports"), ("SOCCER", "soccer"))
             if key in text]
    return f"live {_join(names)}" if names else "live sports"


def what_ran(group, delivery=None):
    c = counts(group)
    lines = []
    audiences = {(x.details or {}).get("audience") for x in group.campaigns
                 if not x.spanish and len((group.store(x.store_id) or gr.Store("", "")).campaigns) < 2}
    reach = ""
    if len(audiences) == 1 and None not in audiences and "" not in audiences:
        zips = all((x.details or {}).get("zip_count") for x in group.campaigns)
        reach = (f", each reaching {next(iter(audiences)).lower()}"
                 + (" in the ZIP codes around the store" if zips else ""))
    lines.append(("Streaming TV for every store.",
                  f"{c['campaigns']} campaigns across {c['stores']} stores{reach}."))
    creatives = {(x.details or {}).get("creative") for x in group.campaigns}
    if len(creatives) == 1 and "dynamic" in str(next(iter(creatives)) or "").lower():
        lines.append((f"One ad, personalized {c['stores']} ways.",
                      "A dynamic ad that shows each viewer their nearest store."))
    t = group.totals
    if c["retargeting_stores"] and t.get("retargeting_impressions"):
        starts = [x.retargeting.get("start") for x in group.campaigns
                  if x.retargeting and x.retargeting.get("start")]
        since = f" from {_date(min(starts))}" if starts else ""
        lines.append(("Video retargeting.",
                      f"Follow-up video to households that saw the TV ad, live for "
                      f"{c['retargeting_stores']} stores{since}: "
                      f"{_int(t['retargeting_impressions'])} impressions and "
                      f"{_int(t['retargeting_clicks'] or 0)} clicks."))
    added = [(s, x) for s in group.stores if len(s.campaigns) > 1 for x in s.campaigns
             if x.spanish or (x.label and "streaming tv" not in x.label.lower()
                              and x is not max(s.campaigns, key=lambda k: k.impressions))]
    if added:
        names = _join([f"{x.label.replace(' campaign', '')} for {s.name}" for s, x in added[:3]])
        lines.append((f"{_number_word(len(added)).capitalize()} added "
                      f"campaign{'s' if len(added) != 1 else ''}.", f"{names}."))
    if group.live_sports:
        lines.append(("Live sports.",
                      f"{_int(group.live_sports['impressions'])} impressions in "
                      f"{_sports_words(group)} for the group."))
    return lines


def what_it_did(group, delivery=None):
    t = group.totals
    c = counts(group)
    lines = []
    vcr = getattr(delivery, "vcr", None)
    watched = f", watched to the end {vcr * 100:.1f}% of the time" if vcr else ""
    if c["booked"] and c["delivered_against_booked"] / c["booked"] >= 0.98:
        lines.append(("Delivered in full.",
                      f"{_int(t['impressions'])} streaming TV impressions, "
                      f"{min(100, round(c['delivered_against_booked'] / c['booked'] * 100)):.0f}% "
                      f"of booked{watched}."))
    else:
        lines.append(("Delivered.", f"{_int(t['impressions'])} streaming TV impressions{watched}."))
    lines.append(("Sent shoppers to the sites.",
                  f"{_int(t['attributed'])} ads were followed by a site visit, from "
                  f"{_int(t['visitors'])} households."))
    s = shoppers(group)
    if s and s["vehicle_views"] and s["total_views"]:
        lines.append(("Visitors went to vehicles.",
                      f"{s['vehicle_views'] / s['total_views'] * 100:.0f}% of the page views on "
                      f"store sites were vehicle pages ({_int(s['vehicle_views'])} of "
                      f"{_int(s['total_views'])})."))
    figures = vehicles(group)
    if figures:
        ahead, of = _used_ahead(store_rows(group))
        tail = (f" A larger share of used than new sold at {ahead} of {of} stores."
                if of >= 2 and ahead * 2 >= of else "")
        lines.append(("Those vehicles are moving.",
                      f"Of the {_int(figures['viewed'])} vehicles the audience viewed on store "
                      f"sites, {_int(figures['sold'])} have since sold.{tail}"))
    return lines


def summary_tiles(group):
    t = group.totals
    tiles = [(_int(t["impressions"]), "Streaming TV impressions")]
    if group.live_sports:
        tiles.append((_int(group.live_sports["impressions"]), "Live sports impressions"))
    tiles.append((_int(t["visitors"]), "Households that visited a site"))
    tiles.append((_pct(t["rate"]), "Attributed rate"))
    figures = vehicles(group)
    if figures:
        tiles.append((f"{_int(figures['sold'])} of {_int(figures['viewed'])}",
                      "Viewed vehicles sold, store sites"))
    elif t.get("retargeting_clicks"):
        tiles.append((_int(t["retargeting_clicks"]), "Retargeting clicks"))
    return tiles


def products_line(group):
    c = counts(group)
    parts = ["Streaming TV for every store"]
    if c["retargeting_stores"]:
        parts.append(f"video retargeting for {c['retargeting_stores']} "
                     f"store{'s' if c['retargeting_stores'] != 1 else ''}")
    if group.live_sports:
        parts.append("live sports for the group")
    return _join(parts) if len(parts) < 3 else ", ".join(parts)


def as_of_text(group):
    return _date(group.scan_date) if getattr(group, "scan_date", None) else ""


def sold_footnote(group, scope="the audience viewed on store sites"):
    when = f" as of {as_of_text(group)}" if as_of_text(group) else ""
    return (f"Viewed vehicles sold: vehicles {scope} that are no longer listed{when}; inventory "
            f"that has since moved, not sales credited to the campaign.")


# ---------------------------------------------------------------------------
# Takeaways and what's next
# ---------------------------------------------------------------------------
def takeaways(group, delivery=None):
    t = group.totals
    c = counts(group)
    out = []
    sports = (f", plus {_int(group.live_sports['impressions'])} in {_sports_words(group)}"
              if group.live_sports else "")
    out.append(("Delivered." if not (c["booked"] and c["delivered_against_booked"] / c["booked"]
                                     >= 0.98) else "Delivered in full.",
                f"{c['campaigns']} streaming TV campaigns across {c['stores']} stores delivered "
                f"{_int(t['impressions'])} impressions{sports}."))
    s = shoppers(group)
    pages = (f", and {s['vehicle_views'] / s['total_views'] * 100:.0f}% of the page views on "
             f"store sites were vehicle pages" if s and s["vehicle_views"] and s["total_views"]
             else "")
    out.append(("Shoppers came to the sites.",
                f"{_int(t['visitors'])} households visited a site after seeing an ad{pages}."))
    figures = vehicles(group)
    rows = store_rows(group)
    if figures:
        ahead, of = _used_ahead(rows)
        tail = (f" A larger share of used than new sold at {ahead} of {of} stores."
                if of >= 2 and ahead * 2 >= of else "")
        out.append(("The vehicles they viewed are moving.",
                    f"{_int(figures['sold'])} of the {_int(figures['viewed'])} vehicles viewed on "
                    f"store sites have since sold.{tail}"))
    rated = [r for r in rows if r["rate"] is not None]
    if len(rated) >= 3:
        out.append(("Every store has its own story.",
                    f"Attributed rates ran from {_pct(rated[-1]['rate'])} to "
                    f"{_pct(rated[0]['rate'])} around a median of {_pct(medians(rows)['rate'])}. "
                    f"The store pages that follow show each store's results and top models."))
    return out[:4]


def takeaways_headline(group):
    t = group.totals
    return (f"{len(group.stores)} stores, {_int(t['impressions'])} impressions and "
            f"{_int(t['visitors'])} households visiting a site")


POLK_NEXT = ("Polk new-vehicle sales matching is next. Polk matches sales over a 30-day window, "
             "so this period's sales results will follow in a later report.")
ZIP_TIER_NEXT = ("By month three, the trend data will support ZIP code tiers for each store: an "
                 "A tier that earns more impressions and a B tier that gets fewer.")


def whats_next(rep_lines, polk_planned=False, campaign_month=None):
    """The rep's own lines, then the standing ones this report earns."""
    lines = [line.strip() for line in (rep_lines or []) if line and line.strip()]
    if polk_planned and not any("polk" in line.lower() for line in lines):
        lines.append(POLK_NEXT)
    if (campaign_month and campaign_month <= ZIP_TIER_MONTHS
            and not any("tier" in line.lower() for line in lines)):
        lines.append(ZIP_TIER_NEXT)
    return lines


# ---------------------------------------------------------------------------
# A store's page
# ---------------------------------------------------------------------------
def _campaign_label(group, campaign):
    """A campaign's name inside its store's "Your campaigns" table."""
    if campaign.spanish:
        label = "Spanish"
    else:
        audience = (campaign.details or {}).get("audience") or ""
        label = (audience.replace("In-market ", "").capitalize() if audience
                 else (campaign.label or "Streaming TV").replace(" campaign", ""))
    start = group.period[0]
    if start and campaign.flight_start and (campaign.flight_start - start).days > 1:
        label += f", from {_date(campaign.flight_start)}"
    return label


def store_facts(group, row, median_rate, places=(), standing=""):
    """Everything a store's page shows, as plain values: the page is drawn
    from this, and the takeaway (code-built or drafted) is written from it."""
    store = row["store"]
    campaigns = sorted(store.campaigns, key=lambda c: -c.impressions)
    lead = campaigns[0]
    details = lead.details or {}
    figures = row["vehicles"]
    retargeting = [c.retargeting for c in campaigns if c.retargeting]
    rt = None
    if retargeting:
        impressions = sum(r["impressions"] for r in retargeting)
        clicks = sum(r["clicks"] for r in retargeting)
        starts = [r.get("start") for r in retargeting if r.get("start")]
        rt = {"impressions": impressions, "clicks": clicks,
              "ctr": _share(clicks, impressions), "start": min(starts) if starts else None}
    pages, total = page_types(group, store.sites, limit=6)
    viewed = top_viewed_models(group, store.sites, limit=5, places=places)
    sold = [m for m in (figures or {}).get("models") or [] if m["sold"]][:5]
    products = ["Streaming TV"] + (["video retargeting"] if rt else [])
    return {
        "name": store.name, "market": store.market, "products": products,
        "impressions": row["impressions"], "visitors": row["visitors"], "rate": row["rate"],
        "median_rate": median_rate,
        "rate_multiple": (row["rate"] / median_rate if row["rate"] is not None and median_rate
                          else None),
        "vehicles": ({k: v for k, v in figures.items() if k != "models"} if figures else None),
        "new_used": new_used_text(figures) if figures else "",
        "audience": details.get("audience") or "", "zip_count": details.get("zip_count") or 0,
        "creative": details.get("creative") or "", "preview": details.get("preview") or "",
        "retargeting": rt, "central_visitors": row["central_visitors"],
        "group_site": (group.group_sites[0] if group.group_sites else ""),
        "campaigns": ([{"label": _campaign_label(group, c), "impressions": c.impressions,
                        "rate": c.rate} for c in campaigns] if len(campaigns) > 1 else []),
        "page_rows": pages, "total_views": total,
        "viewed_models": viewed, "sold_models": sold, "standing": standing,
    }


def store_takeaway(facts):
    """One or two sentences on a store, built from its facts alone (the
    fallback for the drafted takeaway, and what a store gets with no model
    call)."""
    v = facts["vehicles"]
    first = ""
    if v and v["viewed"]:
        models = vehicle_models.drop_shared_make([m["model"] for m in facts["sold_models"]])
        led = ""
        if len(models) >= 2:
            led = (f", led by {models[0]} ({facts['sold_models'][0]['sold']}) and {models[1]} "
                   f"({facts['sold_models'][1]['sold']})")
        first = (f"{_int(v['sold'])} of the {_int(v['viewed'])} vehicles your audience viewed "
                 f"have since sold{led}.")
    elif facts["viewed_models"]:
        models = vehicle_models.drop_shared_make([m["model"] for m in facts["viewed_models"]])
        first = f"{_join(models[:2])} drew the most page views on the site."
    second = ""
    multiple = facts["rate_multiple"]
    if multiple is not None and facts["rate"] is not None:
        if multiple >= 1.15:
            second = (f"Ads sent households to the site at {multiple:.1f}x the group median "
                      f"rate.")
        elif facts["visitors"]:
            second = (f"{_int(facts['visitors'])} households visited the site after seeing an "
                      f"ad, an attributed rate of {_pct(facts['rate'])}.")
    elif facts["impressions"]:
        second = f"The campaign delivered {_int(facts['impressions'])} impressions."
    return " ".join(part for part in (first, second) if part)


# ---------------------------------------------------------------------------
# The group's own site
# ---------------------------------------------------------------------------
def group_site(group):
    """The group site page's facts (views only: never a sold figure), or None."""
    if not group.group_sites:
        return None
    sites = group.group_sites
    views = _category_views(group, sites)
    total = sum(views.values())
    vehicle_views = views.get("New VDP", 0) + views.get("Used VDP", 0)
    scan = (group.analyst or {}).get("group_site") or {}
    counted = {m["model"]: m["viewed"] for m in scan.get("models") or []}
    models = [{"model": m["model"], "vehicles": counted.get(m["model"]), "views": m["views"]}
              for m in top_viewed_models(group, sites, limit=8)]
    senders = sorted(((s.name, sum(c.visitors_central for c in s.campaigns)) for s in group.stores),
                     key=lambda kv: -kv[1])
    return {"name": ", ".join(sites), "views": total,
            "attributed": group.totals["attributed_central"],
            "vehicle_share": _share(vehicle_views, total), "vehicles_viewed": scan.get("viewed"),
            "models": models,
            "senders": [{"store": n, "households": h} for n, h in senders[:8] if h]}


# ---------------------------------------------------------------------------
# Review list additions (for the rep only, never the deck)
# ---------------------------------------------------------------------------
def household_checks(group, rows=None):
    """A store whose attributed ads per visiting household is far from the
    group's: it explains a gap between its attributed rate and its visitor
    rate."""
    rows = rows if rows is not None else store_rows(group)
    med = _median(r["ads_per_household"] for r in rows)
    out = []
    if not med:
        return out
    for r in rows:
        value = r["ads_per_household"]
        if value is None:
            continue
        if value >= HOUSEHOLD_ADS_HIGH * med or value <= HOUSEHOLD_ADS_LOW * med:
            out.append({"kind": "ads_per_household", "subject": r["name"],
                        "text": (f"{r['name']}: {value:.0f} attributed ads per visiting household, "
                                 f"against a group median of {med:.0f}. That is why its attributed "
                                 f"rate and its visitor rate rank differently.")})
    return out


# ---------------------------------------------------------------------------
# Live sports (impressions only; attribution figures only from its own export)
# ---------------------------------------------------------------------------
_PACKAGE_WORDS = (("NFL", "NFL"), ("NCAAF", "College football"), ("NCAAB", "College basketball"),
                  ("NBA", "NBA"), ("MLB", "MLB"), ("NHL", "NHL"), ("GOLF", "Golf"),
                  ("MOTORSPORT", "Motorsports"), ("SOCCER", "Soccer"))


def _package_word(package):
    text = str(package or "").upper()
    return next((word for key, word in _PACKAGE_WORDS if key in text), "")


def sports(delivery, sports_attribution=None):
    """The Live Sports slide's facts, or None when the delivery export has no
    live sports block. No delivered-vs-goal. With no game names in the
    export, `games` is empty and the slide shows packages and networks only.
    `sports_attribution` (the separate Live Sports Website Attribution
    export) adds its headline figures; recency is a share only."""
    block = getattr(delivery, "live_sports", None)
    if block is None or not getattr(block, "delivered_impressions", 0):
        return None
    total = block.delivered_impressions
    packages, days = {}, {}
    for e in block.events:
        word = _package_word(getattr(e, "package", "")) or "Live sports"
        packages[word] = packages.get(word, 0) + e.delivered_impressions
        if e.day:
            entry = days.setdefault(e.day, {"impressions": 0, "packages": {}})
            entry["impressions"] += e.delivered_impressions
            entry["packages"][word] = entry["packages"].get(word, 0) + e.delivered_impressions
    games = [g for g in block.games() if gr_is_matchup(g.event)]
    game_counts = {}
    for g in games:
        word = _package_word(getattr(g, "package", "")) or "Live sports"
        game_counts[word] = game_counts.get(word, 0) + 1
    top_days = sorted(days.items(), key=lambda kv: -kv[1]["impressions"])[:6]
    networks = [(n, v) for n, v in (block.by_network or []) if v][:6]
    out = {
        "impressions": total, "vcr": block.vcr or None,
        "packages": [{"package": p, "impressions": v, "games": game_counts.get(p, 0)}
                     for p, v in sorted(packages.items(), key=lambda kv: -kv[1])],
        "networks": [{"network": n, "impressions": v, "share": v / total} for n, v in networks],
        "days": [{"day": d, "impressions": v["impressions"],
                  "package": max(v["packages"], key=v["packages"].get)}
                 for d, v in sorted(top_days, key=lambda kv: kv[0])],
        "top_day_share": _share(sum(v["impressions"] for _d, v in top_days), total),
        "games": [g.event for g in games[:6]],
        "market": (gr.market_label(block.markets[0][0].replace("D.C.", "DC"))
                   if block.markets else ""),
        "attribution": None,
    }
    if sports_attribution is not None and getattr(sports_attribution, "delivered_impressions", 0):
        a = sports_attribution
        by_package = []
        for row in getattr(a, "rfpid_breakdown", None) or []:
            word = next((_package_word(getattr(e, "package", "")) for e in block.events
                         if gr.clean_rfpid(row.get("rfpid")) in str(getattr(e, "rfpid", ""))), "")
            if word and row.get("delivered_impressions"):
                by_package.append((word, row["delivered_impressions"],
                                   row["attributed_impressions"]))
        rates = {}
        for word, delivered, attributed in by_package:
            entry = rates.setdefault(word, [0, 0])
            entry[0] += delivered
            entry[1] += attributed
        pages = {}
        for url, visits in (getattr(a, "by_url", None) or {}).items():
            pages[_sports_page(url)] = pages.get(_sports_page(url), 0) + int(visits or 0)
        page_total = sum(pages.values())
        ranked = sorted(((k, v) for k, v in pages.items() if k != "All other pages"),
                        key=lambda kv: -kv[1])[:4]
        rest = page_total - sum(v for _k, v in ranked)
        page_rows = [{"label": k, "views": v, "share": v / page_total} for k, v in ranked]
        if rest and page_total:
            page_rows.append({"label": "All other pages", "views": rest,
                              "share": rest / page_total})
        out["attribution"] = {
            "rate": a.attributed_rate, "attributed": a.attributed_impressions,
            "visitors": a.attributed_unique_visitors,
            "by_package": [{"package": w, "rate": _share(v[1], v[0])} for w, v in rates.items()
                           if len(rates) > 1],
            "page_rows": page_rows, "page_total": page_total,
            "week_share": _week_share(getattr(a, "by_recency", None)),
            "site": gr.domain_of(next(iter(getattr(a, "by_url", None) or {}), "")),
        }
    return out


def gr_is_matchup(event):
    import attribution_import
    return attribution_import._is_matchup(event)


def _sports_page(url):
    category = analyst_categories.categorize(url)
    if category.endswith("VDP"):
        return "Vehicle pages"
    if category.endswith("Search"):
        return "Shop inventory"
    return {"Homepage": "Homepage", "Service": "Service",
            "Incentives/Offers": "Offers and incentives"}.get(category, "All other pages")


def _week_share(recency):
    """The share of visits that came within a week of the ad, from the
    export's recency rows ({"00 - 03 DAYS": n, ...}), or None. A share only,
    never a count."""
    import re
    items = recency.items() if isinstance(recency, dict) else []
    total = within = 0
    for label, value in items:
        days = [int(n) for n in re.findall(r"\d+", str(label))]
        total += int(value or 0)
        if days and max(days) <= 7:
            within += int(value or 0)
    return within / total if total and within else None
