"""A store's ZIP page for stores inside one account (pure: no Streamlit, no
DB, no network).

Inputs are the store's ZIP list (the contract's), the account's response by
ZIP code (the attribution export's ZIP tab: every line in the account, never
one store's), and optionally the store's Polk sales by buyer ZIP code and
where the store is.

Ten or more ZIP codes: A and B tiers.
    A  at or above the store's median attributed rate, OR the store's own
       ZIP code, OR 5% or more of the store's sales inside its list
    B  the rest
  No tier is smaller than five: the ZIP codes nearest the other tier by rate
  move across, a ZIP code that is in the A tier on its rate alone first,
  never the store's own ZIP code and never one there for its sales.
Fewer than ten: no tiers, "ZIP codes today" and "ZIP codes to add".

New ZIP codes (needs Polk and where the store is): the store's ZIP codes
outside its list, within 12 miles, with 1.5% or more of its sales, largest
first. Between sister stores (the same make) a ZIP code already on the
other's list is never suggested, and one that qualifies for both goes only
to the nearer (`suggest_for_account`). One among the store's five
largest by sales goes to the A tier, the others to B. The rep's own picks
replace the suggestion. A new ZIP code's
rate is the response to the account's other lines already running there,
or None when none runs there.
"""
import statistics

TIER_MIN_ZIPS = 10
TIER_MIN_SIZE = 5
SALES_SHARE_A = 0.05
NEW_MILES = 12.0
NEW_MIN_SHARE = 0.015
NEW_TOP_SALES = 5
NEW_MAX = 6
MIN_IMPRESSIONS = 500
PAGE_FROM_MONTH = 3


def campaign_month(first_on_air, period_end):
    """Which month of the store's campaign the period ends in (1 for the
    month it went on air), or None."""
    if not (first_on_air and period_end):
        return None
    return ((period_end.year - first_on_air.year) * 12 + period_end.month
            - first_on_air.month + 1)


def _zip(code):
    return str(code or "").strip().zfill(5)


HOME_ZIP_MILES = 5.0


def nearest_zip(point, points, distance, within=HOME_ZIP_MILES):
    """The ZIP code whose centroid is nearest `point` (lat, lon), or None
    when none is within `within` miles. The default for a store's own ZIP
    code when its address was geocoded; the rep's "Store ZIP" corrects it."""
    if not point:
        return None
    best = min(((distance(tuple(point), tuple(p)), z) for z, p in points.items()),
               default=None)
    return best[1] if best and best[0] <= within else None


def candidates(store_zips, sales, limit=20):
    """[zip] the rep may pick as new: the store's largest sales ZIP codes
    outside its list."""
    mine = {_zip(z) for z in store_zips or ()}
    ranked = sorted(((n, _zip(z)) for z, n in (sales or {}).items() if _zip(z) not in mine),
                    key=lambda t: (-t[0], t[1]))
    return [z for _n, z in ranked[:limit]]


def suggest_new(store_zips, sales, center, points, distance, limit=NEW_MAX, taken=()):
    """[zip] to suggest adding, largest sales first: outside the list,
    within NEW_MILES of `center` (lat, lon) by ZIP centroid, with
    NEW_MIN_SHARE or more of the store's sales. `points` is {zip: (lat,
    lon)}; `distance` (a, b) -> miles; `taken` are ZIP codes never
    suggested (another store's). [] without sales or a center."""
    total = sum((sales or {}).values())
    if not total or not center:
        return []
    mine = {_zip(z) for z in store_zips} | {_zip(z) for z in taken or ()}
    out = []
    for code, count in sorted(sales.items(), key=lambda kv: (-kv[1], kv[0])):
        code = _zip(code)
        if code in mine or round(count / total, 3) < NEW_MIN_SHARE:
            continue
        point = points.get(code)
        if point and distance(center, tuple(point)) <= NEW_MILES:
            out.append(code)
    return out[:limit] if limit else out


def suggest_for_account(stores, points, distance, limit=NEW_MAX):
    """{store_id: [zip]} for the stores of one account, so two stores never
    reach for the same ZIP code. `stores` is {store_id: {"zips", "sales",
    "center", "makes"}}. Sister stores are the ones that sell a make in
    common (every other store, for a store whose make is not known): they
    advertise to the same shoppers. A store of another make in the account
    is not a sister, so its list does not close a ZIP code to this one.

      * A ZIP code on a sister store's own list is never suggested: that
        store already runs there.
      * A ZIP code that qualifies for two sister stores goes only to the
        nearer.

    Each store's list is then cut to `limit`, largest sales first."""
    listed = {sid: {_zip(z) for z in s.get("zips") or ()} for sid, s in stores.items()}
    makes = {sid: {str(m).lower() for m in s.get("makes") or ()} for sid, s in stores.items()}

    def sisters(a, b):
        return a != b and (not makes[a] or not makes[b] or bool(makes[a] & makes[b]))

    wide = {}
    for sid, s in stores.items():
        others = set().union(*[z for other, z in listed.items() if sisters(sid, other)]
                             or [set()])
        wide[sid] = suggest_new(s.get("zips") or (), s.get("sales"), s.get("center"), points,
                                distance, limit=None, taken=others)
    out = {}
    for sid, codes in wide.items():
        keep = []
        for code in codes:
            mine = distance(stores[sid]["center"], tuple(points[code]))
            rivals = [(distance(stores[o]["center"], tuple(points[code])), o)
                      for o in wide if sisters(sid, o) and code in wide[o]]
            if all((mine, sid) < rival for rival in rivals):
                keep.append(code)
        out[sid] = keep[:limit] if limit else keep
    return out


def _tiers(rows, home_zip):
    """Set r["tier"] and r["why"] on the current rows (in place)."""
    rates = [r["rate"] for r in rows]
    median = statistics.median(rates)
    for r in rows:
        if r["zip"] == home_zip:
            r["tier"], r["why"] = "A", "home"
        elif r["in_list_share"] is not None and r["in_list_share"] >= SALES_SHARE_A:
            r["tier"], r["why"] = "A", "sales"
        elif r["rate"] >= median:
            r["tier"], r["why"] = "A", "rate"
        else:
            r["tier"], r["why"] = "B", ""
    a = [r for r in rows if r["tier"] == "A"]
    b = [r for r in rows if r["tier"] == "B"]
    # A short B tier takes the A tier's lowest rates that are there on rate
    # alone; a short A tier takes the B tier's highest rates.
    movable = sorted((r for r in a if r["why"] == "rate"), key=lambda r: r["rate"])
    while len(b) < TIER_MIN_SIZE and movable and len(a) > TIER_MIN_SIZE:
        r = movable.pop(0)
        r["tier"], r["why"] = "B", ""
        a.remove(r)
        b.append(r)
    up = sorted(b, key=lambda r: -r["rate"])
    while len(a) < TIER_MIN_SIZE and up and len(b) > TIER_MIN_SIZE:
        r = up.pop(0)
        r["tier"], r["why"] = "A", "rate"
        b.remove(r)
        a.append(r)
    return median


def _rate(rows, factor):
    shown = sum(r["impressions"] for r in rows)
    return sum(r["attributed"] for r in rows) / shown * factor if shown else None


def zip_page(store_zips, zip_rows, sales=None, home_zip=None, new_zips=None, factor=1.0,
             area=None):
    """The page's facts, or None with no rated ZIP code in the list.

    `zip_rows` is [{"zip","impressions","attributed"}] for the whole account;
    `sales` {zip: the store's sales}; `new_zips` the ZIP codes to add (the
    suggestion or the rep's picks); `factor` the period's modeled lift,
    applied to every rate; `area` zip -> place name.

        mode      "tiers" or "list"
        rows      current ZIP codes, largest sales first (then impressions):
                  zip, area, share (of impressions in the list), rate, sales,
                  tier ("A"/"B", tiers mode)
        new       ZIP codes to add: zip, area, sales, sales_share, rate (None
                  when no other line runs there), tier
        a, b      {"rate","count"} over current ZIP codes (tiers mode)
        unrated   list ZIP codes left off the tables (under 500 impressions)
        sales_today, sales_with_new   shares of all the store's sales
    """
    area = area or (lambda z: "")
    listed = list(dict.fromkeys(_zip(z) for z in store_zips or ()))
    by_zip = {_zip(r["zip"]): r for r in zip_rows or ()}
    sales = {_zip(z): n for z, n in (sales or {}).items() if n}
    home_zip = _zip(home_zip) if home_zip else None
    in_list = [by_zip[z] for z in listed if z in by_zip]
    list_impressions = sum(r["impressions"] for r in in_list)
    rated = [r for r in in_list if r["impressions"] >= MIN_IMPRESSIONS]
    if not rated:
        return None
    total_sales = sum(sales.values())
    list_sales = sum(sales.get(z, 0) for z in listed)
    rows = [{"zip": _zip(r["zip"]), "area": area(_zip(r["zip"])) or "",
             "impressions": r["impressions"], "attributed": r["attributed"],
             "share": r["impressions"] / list_impressions,
             "rate": r["attributed"] / r["impressions"] * factor,
             "sales": sales.get(_zip(r["zip"])) if sales else None,
             "in_list_share": (sales.get(_zip(r["zip"]), 0) / list_sales if list_sales else None),
             "tier": "", "why": ""} for r in rated]
    mode = "tiers" if len(listed) >= TIER_MIN_ZIPS and len(rows) >= 2 * TIER_MIN_SIZE else "list"
    median = _tiers(rows, home_zip) if mode == "tiers" else None
    rows.sort(key=lambda r: (-(r["sales"] or 0), -r["impressions"], r["zip"]))

    top_sales = [z for z, _n in sorted(sales.items(), key=lambda kv: (-kv[1], kv[0]))
                 ][:NEW_TOP_SALES]
    new = []
    for code in dict.fromkeys(_zip(z) for z in new_zips or ()):
        if code in listed:
            continue
        other = by_zip.get(code)
        new.append({
            "zip": code, "area": area(code) or "", "sales": sales.get(code, 0),
            "sales_share": sales.get(code, 0) / total_sales if total_sales else None,
            "rate": (other["attributed"] / other["impressions"] * factor
                     if other and other["impressions"] >= MIN_IMPRESSIONS else None),
            "tier": ("A" if code in top_sales else "B") if mode == "tiers" else ""})
    new.sort(key=lambda r: (-r["sales"], r["zip"]))
    out = {"mode": mode, "rows": rows, "new": new, "median": median, "home_zip": home_zip,
           "listed": len(listed), "has_sales": bool(sales),
           "unrated": [z for z in listed if z not in {r["zip"] for r in rows}],
           "new_sales": sum(r["sales"] for r in new),
           "sales_today": list_sales / total_sales if total_sales else None,
           "sales_with_new": ((list_sales + sum(r["sales"] for r in new)) / total_sales
                              if total_sales else None)}
    if mode == "tiers":
        for tier in ("A", "B"):
            mine = [r for r in rows if r["tier"] == tier]
            out[tier.lower()] = {"rate": _rate(mine, factor), "count": len(mine)}
    return out
