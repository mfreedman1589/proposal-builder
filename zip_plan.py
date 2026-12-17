"""ZIP handling for attribution reports (bank wrap-up review, 2026-12-17).

Pure: no Streamlit, no database, no drawing. Three things live here.

  * ZIP codes to leave out of the ZIP slides. `suggested_left_out` pre-flags
    a ZIP outside the campaign's states and a ZIP more than 25 miles from the
    centre of the campaign's delivery; the rep ticks or unticks them, nothing
    is typed. `leave_out` then removes the chosen ZIP codes from every
    ZIP-level table on the attribution and delivery objects, so the map, the
    tables, the groups and the recommendations never see them and ZIP shares
    are worked out across the ZIP codes that remain. Headline totals are not
    ZIP-level and do not change.

  * The ZIP plan (`plan`): Group A is every ZIP at or above the campaign's
    attributed rate on meaningful volume, Group B the rest, Remove a ZIP at a
    quarter of the rate or below in every period it can be judged in. No plan
    when either group would hold fewer than five ZIP codes; removals are
    capped at 10% of the ZIP codes; the next campaign splits 60/40.

  * When the plan applies (`applies`): from the campaign's third month or
    third flight.
"""
import copy

OUTSIDE_STATE, FAR_AWAY = "outside_state", "far_away"
FAR_MILES = 25.0
STATE_MIN_SHARE = 0.01          # a state with this share of ZIP delivery is one the campaign ran in
COMPACT_SHARE = 0.90            # "far away" is only asked of a compact campaign: this share of
                                # its delivery within FAR_MILES of its centre

PLAN_MIN_IMPRESSIONS = 1500     # meaningful volume: below it a ZIP can't be judged
REMOVE_MULTIPLE = 0.25          # at or below this x the campaign rate, in every period
GROUP_MIN_ZIPS = 5
REMOVE_MAX_SHARE = 0.10         # of the ZIP codes in the plan
GROUP_A_WEIGHT, GROUP_B_WEIGHT = 0.60, 0.40
ALREADY_WEIGHTED_SHARE = 0.55   # Group A already has this much delivery: the split changes little
PLAN_MIN_PERIODS = 3            # third month or third flight


def _zip(code):
    text = str(code or "").strip()
    return text.zfill(5) if text.isdigit() and len(text) <= 5 else text


def _zip_delivery(delivery, attribution=None):
    """{zip: impressions} from the delivery file's ZIP map, else the
    attribution export's ZIP rows."""
    out = {}
    for code, n in (getattr(delivery, "delivery_map", None) or {}).items():
        if n:
            out[_zip(code)] = out.get(_zip(code), 0) + int(n)
    if not out:
        for row in getattr(attribution, "by_zip", None) or []:
            if row.delivered_impressions:
                out[_zip(row.label)] = int(row.delivered_impressions)
    return out


def suggested_left_out(zip_delivery, points=None, states=None, distance=None):
    """[{"zip", "reason", "impressions", "detail"}] -- the ZIP codes worth
    leaving out of the ZIP slides, most impressions first:

      outside_state  the ZIP is in a state that carries under 5% of the ZIP
                     delivery (the campaign's states carry the rest);
      far_away       the ZIP is more than 25 miles from the centre of the
                     campaign's delivery (each ZIP weighted by impressions),
                     on a compact campaign only: one with 90% of its
                     delivery inside those 25 miles. A campaign bought
                     across a region has no "rest" to be far from, and
                     nothing is flagged for distance.

    `points` is {zip: (lat, lon)}, `states` {zip: state key}, `distance`
    (a, b) -> miles; a ZIP with no point or state is never flagged for it."""
    zip_delivery = {_zip(z): int(n or 0) for z, n in (zip_delivery or {}).items() if n}
    total = sum(zip_delivery.values())
    if not total:
        return []
    flagged = {}
    states = states or {}
    by_state = {}
    for code, n in zip_delivery.items():
        if states.get(code):
            by_state[states[code]] = by_state.get(states[code], 0) + n
    known = sum(by_state.values())
    home = {s for s, n in by_state.items() if known and n / known >= STATE_MIN_SHARE}
    for code in zip_delivery:
        if home and states.get(code) and states[code] not in home:
            flagged[code] = (OUTSIDE_STATE, "Outside the campaign's states")
    points = points or {}
    placed = {c: tuple(points[c][:2]) for c in zip_delivery if points.get(c)}
    weight = sum(zip_delivery[c] for c in placed)
    if distance is not None and weight and len(placed) >= 3:
        centre = (sum(placed[c][0] * zip_delivery[c] for c in placed) / weight,
                  sum(placed[c][1] * zip_delivery[c] for c in placed) / weight)
        miles_of = {code: distance(point, centre) for code, point in placed.items()}
        near = sum(zip_delivery[c] for c, m in miles_of.items() if m <= FAR_MILES)
        if near / weight >= COMPACT_SHARE:
            for code, miles in miles_of.items():
                if miles > FAR_MILES and code not in flagged:
                    flagged[code] = (FAR_AWAY, f"{round(miles):,} miles from the rest")
    return sorted(({"zip": c, "reason": r, "detail": d, "impressions": zip_delivery[c]}
                   for c, (r, d) in flagged.items()),
                  key=lambda f: (-f["impressions"], f["zip"]))


def lookups():
    """(points, states, distance) from the app's own ZIP data, for
    `suggested_left_out`: a ZIP's state is its first county's."""
    import geo_resolver

    data = geo_resolver._data()
    counties = data.get("zip_counties") or {}
    states = {code: str(fips[0])[:2] for code, fips in counties.items() if fips}
    return data.get("zip_points") or {}, states, geo_resolver.haversine_miles


def suggest_for(attribution, delivery=None):
    """`suggested_left_out` for a report's own exports."""
    points, states, distance = lookups()
    return suggested_left_out(_zip_delivery(delivery, attribution), points, states, distance)


def leave_out(attribution, delivery, zips):
    """(attribution, delivery) copies with the chosen ZIP codes gone from
    every ZIP-level table: the attribution export's ZIP rows and heat map,
    the delivery file's ZIP map and top-ZIP list (its shares worked out
    again across what remains). The headline totals, markets, audiences and
    pages are untouched. Each copy carries `left_out_zips`. With nothing to
    leave out, the objects come back as they were."""
    chosen = {_zip(z) for z in (zips or []) if str(z or "").strip()}
    if not chosen:
        return attribution, delivery
    a = attribution
    if attribution is not None:
        a = copy.copy(attribution)
        a.by_zip = [r for r in (attribution.by_zip or []) if _zip(r.label) not in chosen]
        heat = getattr(attribution, "zip_heat", None)
        if isinstance(heat, dict):
            a.zip_heat = {k: v for k, v in heat.items() if _zip(k) not in chosen}
        elif heat:
            a.zip_heat = [r for r in heat
                          if _zip(getattr(r, "label", None) or (r[0] if isinstance(r, (list, tuple))
                                                                else "")) not in chosen]
        a.left_out_zips = sorted(chosen)
    d = delivery
    if delivery is not None and hasattr(delivery, "delivery_map"):
        d = copy.copy(delivery)
        d.delivery_map = {k: v for k, v in (delivery.delivery_map or {}).items()
                          if _zip(k) not in chosen}
        kept = [t for t in (delivery.top_zipcodes or []) if _zip(t[0]) not in chosen]
        total = sum(int(v or 0) for v in d.delivery_map.values())
        d.top_zipcodes = [(t[0], t[1], round(t[1] / total * 100, 2) if total else 0.0) + tuple(t[3:])
                          for t in kept]
        d.left_out_zips = sorted(chosen)
    return a, d


def periods_on_air(delivery=None, attribution=None):
    """(flights, months): how many flights the delivery file shows and how
    many calendar months the data covers."""
    flights = list(getattr(delivery, "flights", None) or [])
    months = set()
    for f in flights:
        day, end = f.get("start"), f.get("end")
        if day and end:
            y, m = day.year, day.month
            while (y, m) <= (end.year, end.month):
                months.add((y, m))
                y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    if not months:
        for p in getattr(attribution, "monthly_trend", None) or []:
            day = getattr(p, "day", None)
            if day is not None:
                months.add((day.year, day.month))
    return len(flights), len(months)


def applies(delivery=None, attribution=None):
    """The ZIP plan is offered from the third month or the third flight."""
    flights, months = periods_on_air(delivery, attribution)
    return flights >= PLAN_MIN_PERIODS or months >= PLAN_MIN_PERIODS


def plan(zip_rows, campaign_rate, other_periods=(), place_of=None):
    """The ZIP plan, or None when it can't be made.

    `zip_rows` is [(zip, delivered, attributed)] for the report's period (the
    left-out ZIP codes already gone); `campaign_rate` the campaign's own
    attributed rate; `other_periods` more periods of the same shape
    ([[(zip, delivered, attributed)]]) when the report has them. A ZIP is
    removed only when it sits at `REMOVE_MULTIPLE` x the rate or below, on
    meaningful volume, in the report's period and in every other period it
    ran in.

    {"a", "b", "remove": {"zips": [{"zip", "place", "delivered",
    "attributed", "rate"}], "count", "delivered", "attributed",
    "delivery_share", "response_share", "rate"}, "campaign_rate",
    "min_impressions", "weights": (0.6, 0.4), "changes_little": bool,
    "removal_capped": n dropped back into Group B}"""
    rows = [(_zip(z), int(d or 0), int(a or 0)) for z, d, a in zip_rows or [] if int(d or 0) > 0]
    if not rows or not campaign_rate:
        return None
    others = [{_zip(z): (int(d or 0), int(a or 0)) for z, d, a in period or []}
              for period in other_periods or []]

    def rate(d, a):
        return a / d if d else 0.0

    def low_everywhere(code):
        for period in others:
            d, a = period.get(code, (0, 0))
            if d and rate(d, a) > campaign_rate * REMOVE_MULTIPLE:
                return False
        return True

    group_a, group_b, remove = [], [], []
    for code, d, a in rows:
        judged = d >= PLAN_MIN_IMPRESSIONS
        if judged and rate(d, a) >= campaign_rate:
            group_a.append((code, d, a))
        elif judged and rate(d, a) <= campaign_rate * REMOVE_MULTIPLE and low_everywhere(code):
            remove.append((code, d, a))
        else:
            group_b.append((code, d, a))
    # Removals are capped at 10% of the ZIP codes: the lowest rates go, the
    # rest stay in Group B.
    cap = int(len(rows) * REMOVE_MAX_SHARE)
    remove.sort(key=lambda r: (rate(r[1], r[2]), -r[1]))
    capped = remove[cap:]
    remove = remove[:cap]
    group_b += capped
    if len(group_a) < GROUP_MIN_ZIPS or len(group_b) < GROUP_MIN_ZIPS:
        return None
    delivered = sum(d for _z, d, _a in rows)
    attributed = sum(a for _z, _d, a in rows)

    def block(members):
        d, a = sum(m[1] for m in members), sum(m[2] for m in members)
        members = sorted(members, key=lambda m: -m[2])
        return {"zips": [{"zip": z, "place": (place_of(z) if place_of else "") or "",
                          "delivered": zd, "attributed": za, "rate": rate(zd, za)}
                         for z, zd, za in members],
                "count": len(members), "delivered": d, "attributed": a,
                "delivery_share": d / delivered if delivered else 0.0,
                "response_share": a / attributed if attributed else 0.0, "rate": rate(d, a)}
    a_block = block(group_a)
    return {"a": a_block, "b": block(group_b), "remove": block(remove),
            "campaign_rate": campaign_rate, "min_impressions": PLAN_MIN_IMPRESSIONS,
            "zip_count": len(rows), "weights": (GROUP_A_WEIGHT, GROUP_B_WEIGHT),
            "changes_little": a_block["delivery_share"] >= ALREADY_WEIGHTED_SHARE,
            "removal_capped": len(capped), "periods": 1 + len(others)}


def by_place(zips):
    """[(place, [zip, ...])] -- a group's ZIP codes under their place names,
    places in alphabetical order, a ZIP with no place under ""."""
    out = {}
    for z in zips:
        out.setdefault(z.get("place") or "", []).append(z["zip"])
    return sorted(((place, sorted(codes)) for place, codes in out.items()),
                  key=lambda pc: (pc[0] == "", pc[0]))


def place_line(zips):
    """"Annapolis 21401, 21409  ·  Arnold 21012" for a group's ZIP codes."""
    return "  ·  ".join(f"{place} {', '.join(codes)}".strip() for place, codes in by_place(zips))


def changes_little_note(p):
    """The rep's review-panel line when Group A already carries most of the
    delivery, else None."""
    if not p or not p.get("changes_little"):
        return None
    share = round(p["a"]["delivery_share"] * 100)
    return (f"ZIP plan: Group A already has {share}% of delivery, so a "
            f"{round(GROUP_A_WEIGHT * 100)}/{round(GROUP_B_WEIGHT * 100)} split changes little. "
            f"The slide still shows the plan; say so if the client asks what will change.")
