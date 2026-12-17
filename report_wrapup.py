"""Wrap-up report pieces (wrap-up bank review, 2026-11-30): the facts and
Python-written sentences behind the momentum slide, the region and branch
rollups, the per-campaign region delivery tables, retargeting banner sets
and the roadmap's candidate moves.

Everything here is computed; nothing is drafted. The model may reword a
roadmap card, but a card's numbers come from its candidate here, and when
the model writes nothing usable the candidate's own text stands -- which is
what guarantees a wrap-up always has a what's-next (bug A).

Pure: no Streamlit, no DB. `report_assembly` imports this module; anything
needed back from it is imported inside the function that uses it.
"""
import re
from datetime import timedelta

import zip_groups as zg

WRAP_REPORT_TYPES = ("wrap",)
MOMENTUM_REPORT_TYPES = ("wrap", "multi_month")
STEP_CHANGE_MIN_SHIFT = 0.25      # a sustained 25%+ move in average daily delivery
STEP_CHANGE_MIN_DAYS = 7          # on each side, and in the first week after it
STUB_WEEK_MAX_DAYS = 2            # an edge bucket with this few on-air days joins its neighbour
SMALL_COUNT_MIN = 25              # a count below this can support a takeaway line, never a lead
BANNER_SET_MIN_IMPRESSIONS = 50000
BANNER_SET_MIN_MULTIPLE = 1.5
ROADMAP_MAX_CARDS = 4
NUMBER_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven",
                8: "eight", 9: "nine", 10: "ten", 11: "eleven", 12: "twelve"}
ORDINALS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven",
            8: "eight", 9: "nine", 10: "ten", 11: "eleven", 12: "twelve", 13: "thirteen"}
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_FULL_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
                "September", "October", "November", "December")


import zip_plan  # noqa: E402  (pure; the ZIP plan's rules)


def is_wrap(report_type):
    return (report_type or "") in WRAP_REPORT_TYPES


def momentum_applies_to(report_type):
    return (report_type or "") in MOMENTUM_REPORT_TYPES


def day_label(d):
    return f"{_MONTHS[d.month - 1]} {d.day}" if d else ""


def pct(fraction, decimals=2):
    return f"{(fraction or 0.0) * 100:.{decimals}f}%"


def pct_short(fraction):
    """0.0474 -> "4.7%", 0.0028 -> "0.28%" -- a chart label."""
    v = (fraction or 0.0) * 100
    return f"{v:.2f}%" if v < 1 else f"{v:.1f}%"


def thousands(n):
    """32412 -> "32.4K"."""
    n = float(n or 0)
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1000:
        return f"{n / 1000:.1f}K"
    return f"{n:.0f}"


def no_em_dashes(text):
    """B9: generated narrative never carries an em dash. A spaced one reads
    as a comma; an unspaced one between words as a comma too."""
    if not isinstance(text, str) or "—" not in text:
        return text
    text = re.sub(r"\s*—\s*$", ".", text)
    text = re.sub(r"\s+—\s+", ", ", text)
    text = re.sub(r"(?<=\w)—(?=\w)", ", ", text)
    return text.replace("—", ", ")


def _day(value):
    if value is None:
        return None
    return value.date() if hasattr(value, "date") and callable(value.date) else value


# ---------------------------------------------------------------------------
# Weeks: the momentum slide's x-axis
# ---------------------------------------------------------------------------
def _daily_map(series):
    out = {}
    for row in series or []:
        day, value = (row[0], row[1]) if isinstance(row, (list, tuple)) else (row.get("date"),
                                                                              row.get("impressions"))
        day = _day(day)
        if day is not None:
            out[day] = out.get(day, 0) + int(value or 0)
    return out


def wrap_weeks(attribution, delivery=None, ott=None):
    """[{"label", "start", "end", "bucket_start", "bucket_end", "rate",
    "delivered", "attributed", "accruing", "on_air_days", "avg_daily",
    "ctr", "rt_impressions", "rt_clicks"}] oldest first: the on-air weekly
    attribution buckets, each labelled by the first day it actually ran
    (B7: the export's weeks run Sunday to Saturday under a Monday label), an
    edge bucket of `STUB_WEEK_MAX_DAYS` on-air days or fewer folded into its
    neighbour, with the delivery file's average daily impressions and the
    retargeting click-through over the same days. [] with no weekly tab."""
    import report_assembly as ra

    weeks = [dict(w) for w in ra.delivery_weeks(attribution, delivery) if not w["dark"]]
    if not weeks:
        return []
    daily = _daily_map(getattr(delivery, "daily_delivery", None)) if delivery is not None else {}
    for w in weeks:
        w["bucket_end"] = w.get("tail_bucket_start", w["bucket_start"]) + timedelta(days=6)
        w["on_air_days"] = (sum(1 for d, v in daily.items() if w["start"] <= d <= w["end"] and v)
                            if daily else (w["end"] - w["start"]).days + 1)
    # Fold a stub bucket (a flight that ends on a Sunday leaves one day in a
    # bucket of its own) into its neighbour: one day's rate is noise.
    if len(weeks) > 2 and weeks[-1]["on_air_days"] <= STUB_WEEK_MAX_DAYS:
        stub = weeks.pop()
        _merge_week(weeks[-1], stub)
    if len(weeks) > 2 and weeks[0]["on_air_days"] <= STUB_WEEK_MAX_DAYS:
        stub = weeks.pop(0)
        _merge_week(weeks[0], stub, before=True)
    rt_daily = {}
    for row in getattr(ott, "daily", None) or []:
        rt_daily[_day(row[0])] = (int(row[1] or 0), int(row[2] or 0))
    out = []
    for w in weeks:
        days_on = [d for d, v in daily.items() if w["start"] <= d <= w["end"] and v]
        avg = (sum(daily[d] for d in days_on) / len(days_on)) if days_on else None
        rt = [v for d, v in rt_daily.items() if w["bucket_start"] <= d <= w["bucket_end"]]
        rt_imp = sum(i for i, _c in rt)
        rt_clk = sum(c for _i, c in rt)
        delivered, attributed = int(w["delivered"] or 0), int(w["attributed"] or 0)
        out.append({
            "label": day_label(w["start"]), "start": w["start"], "end": w["end"],
            "bucket_start": w["bucket_start"], "bucket_end": w["bucket_end"],
            "range_label": w["label"],
            "rate": (attributed / delivered) if delivered else w.get("attributed_rate"),
            "delivered": delivered, "attributed": attributed,
            "accruing": bool(w.get("accruing")), "on_air_days": w["on_air_days"],
            "avg_daily": avg,
            "ctr": (rt_clk / rt_imp) if rt_imp else None,
            "rt_impressions": rt_imp, "rt_clicks": rt_clk})
    return out


def _merge_week(into, stub, before=False):
    into["delivered"] = int(into["delivered"] or 0) + int(stub["delivered"] or 0)
    into["attributed"] = int(into["attributed"] or 0) + int(stub["attributed"] or 0)
    into["attributed_rate"] = (into["attributed"] / into["delivered"]) if into["delivered"] else None
    into["on_air_days"] += stub["on_air_days"]
    into["accruing"] = bool(into.get("accruing") or stub.get("accruing"))
    if before:
        into["start"], into["bucket_start"] = stub["start"], stub["bucket_start"]
    else:
        into["end"], into["bucket_end"] = stub["end"], stub["bucket_end"]


def step_change(daily_series, min_shift=STEP_CHANGE_MIN_SHIFT, min_days=STEP_CHANGE_MIN_DAYS):
    """The one sustained step in average daily delivery, or None: the split
    day that most separates the average before from the average after, kept
    only when both sides run `min_days`+ days, the averages differ by
    `min_shift`+ of the earlier level, and the first `min_days` days after
    the split already sit at the new level (sustained, not a blip). The
    flight's first and last on-air days are left out (partial days).
    {"date", "label", "before", "after", "change", "direction"}."""
    daily = sorted((d, v) for d, v in _daily_map(daily_series).items() if v)
    if len(daily) < 2 * min_days + 2:
        return None
    daily = daily[1:-1]
    values = [v for _d, v in daily]
    best = None
    for i in range(min_days, len(daily) - min_days + 1):
        before, after = values[:i], values[i:]
        b, a = sum(before) / len(before), sum(after) / len(after)
        if not b:
            continue
        change = (a - b) / b
        if best is None or abs(change) > abs(best[1]):
            best = (i, change, b, a)
    if best is None or abs(best[1]) < min_shift:
        return None
    i, change, b, a = best
    first_week = values[i:i + min_days]
    first_avg = sum(first_week) / len(first_week)
    if abs((first_avg - b) / b) < min_shift * 0.8:
        return None
    day = daily[i][0]
    return {"date": day, "label": day_label(day), "before": b, "after": a, "change": change,
            "direction": "down" if change < 0 else "up"}


def _ordinal_week(n):
    return f"week {ORDINALS.get(n, n)}"


def momentum_facts(attribution, delivery=None, ott=None, report_type=None):
    """The momentum slide's facts, or None when there are fewer than four
    on-air weeks. Every statement about a peak or a trend reads ALL mature
    weeks (B1); "last week on air" is only ever said of the final week.

    {"weeks", "first", "peak", "last_mature", "peak_is_last_on_air",
    "eased", "step", "ctr": {...} or None, "headline", "narrative",
    "footnote", "applies"}"""
    weeks = wrap_weeks(attribution, delivery, ott)
    if len(weeks) < 4:
        return None
    mature = [w for w in weeks if not w["accruing"] and w["rate"] is not None]
    if len(mature) < 3:
        return None
    first = mature[0]
    peak_i = max(range(len(mature)), key=lambda i: mature[i]["rate"])
    peak = mature[peak_i]
    last = mature[-1]
    week_no = weeks.index(peak) + 1
    peak_is_last_on_air = peak is weeks[-1]
    eased = (peak is not last and last["rate"] < peak["rate"] * 0.9)
    step = step_change(getattr(delivery, "daily_delivery", None)) if delivery is not None else None
    ctr = _ctr_story(weeks)
    accruing = [w for w in weeks if w["accruing"]]
    footnote = (f"*Week starting {accruing[0]['label']} is still accruing: visits can be "
                f"credited up to 15 days after an ad is seen." if len(accruing) == 1 else
                f"*Weeks starting {accruing[0]['label']} onward are still accruing: visits can "
                f"be credited up to 15 days after an ad is seen." if accruing else None)
    sentences = []
    if peak is not first and peak["rate"] > first["rate"]:
        sentences.append(f"The attributed rate rose from {pct(first['rate'])} in launch week to "
                         f"{pct(peak['rate'])} in {_ordinal_week(week_no)}.")
    else:
        sentences.append(f"The attributed rate was highest in launch week, at "
                         f"{pct(first['rate'])}.")
    if eased:
        # The rate trend by its own figures. The chart's bars show delivery;
        # the narrative never sets a delivery change beside the rate
        # (pacing is not a cause, 2026-12-03).
        month = _FULL_MONTHS[last["start"].month - 1]
        sentences.append(f"It eased in {month}, to {pct(last['rate'])} in the last complete "
                         f"week.")
    if ctr and ctr["direction"] == "up":
        verb = "moved the other way, rising" if eased else "rose"
        sentences.append(f"Retargeting click-through {verb} from {pct(ctr['low']['ctr'])} in the "
                         f"week of {ctr['low']['label']} to {pct(ctr['last']['ctr'])} in the "
                         f"final week.")
    n_build = mature.index(peak) + 1
    if peak is not first and n_build >= 3:
        headline = f"Response built through the first {NUMBER_WORDS.get(n_build, n_build)} weeks"
    elif eased:
        headline = "Response was strongest early in the flight"
    else:
        headline = "Response held steady across the flight"
    if ctr and ctr["direction"] == "up":
        headline += ", and retargeting click-through kept climbing to the end."
    else:
        headline += "."
    return {"weeks": weeks, "first": first, "peak": peak, "peak_week_number": week_no,
            "last_mature": last, "peak_is_last_on_air": peak_is_last_on_air, "eased": eased,
            "step": step, "ctr": ctr, "headline": headline, "narrative": " ".join(sentences),
            "footnote": footnote, "applies": True}


# ---------------------------------------------------------------------------
# By flight (bank wrap-up review, 2026-12-17). A wrap-up for a campaign that
# ran in flights shows each flight, not each week: bars by flight and a table
# of dates, audience, impressions and rate. Flights are the delivery file's
# own runs, split wherever delivery stopped (report_assembly.flight_rates).
# ---------------------------------------------------------------------------
BY_FLIGHT_MIN_FLIGHTS = 2
BY_FLIGHT_FOOTNOTE = "Rates are attributed impressions divided by delivered impressions."


def flight_audiences(attribution, delivery, start, end):
    """The display names of the audiences whose delivery lines ran inside
    start..end, in the export's order; [] when the lines don't say."""
    import report_assembly as ra

    out = []
    for row in getattr(attribution, "by_audience", None) or []:
        key = ra._segment_key(row.label)
        for line in (ra._get(delivery, "booked_lines") or []) if delivery is not None else []:
            a, b = ra._as_day(ra._get(line, "start")), ra._as_day(ra._get(line, "end"))
            if key and key in ra._segment_key(ra._get(line, "campaign")) and a and b \
                    and a <= end and b >= start:
                out.append(ra.audience_name(attribution, row.label))
                break
    return out


def by_flight_facts(attribution, delivery=None):
    """The by-flight slide's facts for a campaign that ran in two or more
    flights, else None. {"flights": [{"label", "dates", "start", "end",
    "audience", "impressions", "attributed", "rate"}], "total": {...},
    "show_audience", "title", "headline", "narrative", "footnote"}. The
    audience column appears only when the campaign ran more than one
    audience; a flight two audiences shared says so."""
    import report_assembly as ra

    if delivery is None:
        return None
    rows = ra.flight_rates(attribution, delivery)
    if len(rows) < BY_FLIGHT_MIN_FLIGHTS or any(r.get("attributed_rate") is None for r in rows):
        return None
    n_audiences = len(getattr(attribution, "by_audience", None) or [])
    flights = []
    for r in rows:
        names = flight_audiences(attribution, delivery, r["start"], r["end"]) \
            if n_audiences > 1 else []
        audience = ("" if not names else names[0] if len(names) == 1 else
                    "Both audiences" if len(names) == 2 == n_audiences else
                    "All audiences" if len(names) == n_audiences else _join(names))
        flights.append({"label": r["label"], "dates": r["dates"], "start": r["start"],
                        "end": r["end"], "audience": audience,
                        "impressions": int(r["impressions"] or 0),
                        "attributed": int(r.get("attributed") or 0),
                        "rate": r["attributed_rate"]})
    delivered = sum(f["impressions"] for f in flights)
    attributed = sum(f["attributed"] for f in flights)
    total = {"dates": ra.span_label(flights[0]["start"], flights[-1]["end"]),
             "impressions": delivered, "attributed": attributed,
             "rate": attributed / delivered if delivered else 0.0}
    n = len(flights)
    rates = [pct(f["rate"]) for f in flights]
    first, rest = flights[0], flights[1:]
    if all(f["rate"] > first["rate"] for f in rest):
        lead = (f"The attributed rate was {rates[0]} in the first flight, then "
                f"{_join(rates[1:])} in the {'flight' if n == 2 else 'flights'} that followed.")
    elif all(f["rate"] < first["rate"] for f in rest):
        lead = (f"The attributed rate was highest in the first flight, at {rates[0]}, then "
                f"{_join(rates[1:])}.")
    else:
        lead = f"The attributed rate by flight was {_join(rates)}."
    best = max(flights, key=lambda f: f["rate"])
    sentences = [lead]
    if best is not first and n > 2:
        sentences.append(f"The {best['dates']} flight was the strongest, at {pct(best['rate'])}.")
    return {"flights": flights, "total": total, "show_audience": any(f["audience"] for f in flights),
            "title": f"Momentum Across {NUMBER_WORDS.get(n, n).capitalize()} Flights",
            "headline": "Share of impressions followed by a site visit, by flight.",
            "narrative": " ".join(sentences), "footnote": BY_FLIGHT_FOOTNOTE}


def by_flight_payload(b):
    """What the drafting facts carry about the flights (dates, audience and
    rates only)."""
    if not b:
        return None
    return {"flights": [{"dates": f["dates"], "audience": f["audience"] or None,
                         "impressions": f["impressions"],
                         "attributed_rate": round(f["rate"], 4)} for f in b["flights"]],
            "campaign": {"impressions": b["total"]["impressions"],
                         "attributed_rate": round(b["total"]["rate"], 4)},
            "summary": b["narrative"],
            "note": "Report each flight's own result. Never recommend a change to the flight "
                    "schedule and never comment on the time between flights."}


def _ctr_story(weeks):
    rated = [w for w in weeks if w["ctr"] is not None and w["rt_impressions"] >= 1000]
    if len(rated) < 4:
        return None
    last = rated[-1]
    low_value = min(w["ctr"] for w in rated[:-1])
    # The LAST week at the low, so "rising from X in mid-October" names
    # where the climb began.
    low = [w for w in rated[:-1] if abs(w["ctr"] - low_value) < 1e-12][-1]
    direction = ("up" if last["ctr"] >= low["ctr"] * 1.5 and rated.index(last) > rated.index(low)
                 else "flat")
    return {"weeks": rated, "low": low, "last": last, "direction": direction}


def momentum_payload(m):
    """What the drafting facts carry about momentum (labels and rates only)."""
    if not m:
        return None
    return {"weeks": [{"week_starting": w["label"], "attributed_rate": round(w["rate"] or 0, 4),
                       "avg_daily_impressions": round(w["avg_daily"]) if w["avg_daily"] else None,
                       "retargeting_ctr": round(w["ctr"], 5) if w["ctr"] is not None else None,
                       "still_accruing": w["accruing"]} for w in m["weeks"]],
            "launch_rate": round(m["first"]["rate"], 4),
            "peak": {"week_starting": m["peak"]["label"], "week_number": m["peak_week_number"],
                     "attributed_rate": round(m["peak"]["rate"], 4)},
            "peak_is_last_week_on_air": m["peak_is_last_on_air"],
            "last_complete_week": {"week_starting": m["last_mature"]["label"],
                                   "attributed_rate": round(m["last_mature"]["rate"], 4)},
            "delivery_step_change": ({"date": m["step"]["label"],
                                      "avg_daily_before": round(m["step"]["before"]),
                                      "avg_daily_after": round(m["step"]["after"]),
                                      "note": "For the chart and the roadmap card only, never beside the rate."}
                                     if m["step"] else None),
            "summary": m["narrative"]}


# ---------------------------------------------------------------------------
# Retargeting banner sets (E2)
# ---------------------------------------------------------------------------
_SIZE_RE = re.compile(r"[_\-\s]?\d{2,4}x\d{2,4}", re.I)
_VERSION_RE = re.compile(r"[_\-\s]v(\d+)(?:[_\-]\d+)?", re.I)
_NOISE_WORDS = {"premion", "retarget", "retargeting", "ott", "display", "banner", "banners",
                "png", "jpg", "jpeg", "gif", "html", "static", "ad", "ads"}


def _client_initials(client_name):
    words = [w for w in re.findall(r"[A-Za-z]+", client_name or "") if w[0].isupper()]
    return "".join(w[0] for w in words).lower() if len(words) >= 2 else ""


def banner_set_key(creative_name, client_name=None):
    """("Commercial", 2) for "Premion-Retarget-Commercial_300x250_v2.png";
    ("Commercial", None) for "Premion-XYZ-Retarget-Commercial_320x50.png" (XYZ the client's initials)."""
    name = re.sub(r"\.(png|jpe?g|gif|html?)$", "", str(creative_name or ""), flags=re.I)
    version = _VERSION_RE.search(name)
    name = _VERSION_RE.sub("", name)
    name = _SIZE_RE.sub("", name)
    initials = _client_initials(client_name)
    client_words = {w.lower() for w in re.findall(r"[A-Za-z]+", client_name or "")}
    words = [w for w in re.split(r"[_\-\s]+", name) if w]
    kept = [w for w in words if w.lower() not in _NOISE_WORDS and w.lower() != initials
            and w.lower() not in client_words and not w.isdigit()]
    base = " ".join(w[:1].upper() + w[1:] for w in kept) or "Banners"
    return base, int(version.group(1)) if version else None


def banner_sets(ott, client_name=None):
    """[{"label", "name", "version", "campaign", "impressions", "clicks",
    "ctr", "creatives"}] -- the retargeting creatives grouped by campaign
    line and version suffix, sizes summed, largest first. A name that runs
    in one version only carries no version in its label."""
    rows = list(getattr(ott, "by_creative", None) or [])
    if not rows:
        return []
    sets = {}
    for r in rows:
        base, version = banner_set_key(r.creative_name, client_name)
        rfpid = re.search(r"RFPID\s*-\s*(\d+)", r.campaign or "", re.I)
        key = (rfpid.group(1) if rfpid else "", base, version)
        s = sets.setdefault(key, {"name": base, "version": version,
                                  "campaign": f"RFPID-{rfpid.group(1)}" if rfpid else "",
                                  "impressions": 0, "clicks": 0, "creatives": []})
        s["impressions"] += int(r.impressions or 0)
        s["clicks"] += int(r.clicks or 0)
        s["creatives"].append(r.creative_name)
    versions_by_name = {}
    for (_c, base, version) in sets:
        versions_by_name.setdefault(base, set()).add(version)
    out = []
    for s in sets.values():
        s["ctr"] = s["clicks"] / s["impressions"] if s["impressions"] else 0.0
        several = len(versions_by_name[s["name"]]) > 1
        s["label"] = (f"{s['name']}, v{s['version']}" if several and s["version"]
                      else f"{s['name']}, original" if several else s["name"])
        # How a sentence names the set: "Commercial v2 banners", "the
        # original Commercial banners".
        s["phrase"] = (f"{s['name']} v{s['version']} banners" if several and s["version"]
                       else f"the original {s['name']} banners" if several
                       else f"{s['name']} banners")
        out.append(s)
    out.sort(key=lambda s: (s["name"], s["version"] or 0))
    return out


def banner_set_contrast(sets):
    """The clearest pair of banner sets WITHIN ONE CAMPAIGN (same campaign
    line and name) where one set out-clicks the other by
    `BANNER_SET_MIN_MULTIPLE`x, both on real volume -- or None."""
    best = None
    by_name = {}
    for s in sets:
        by_name.setdefault((s.get("campaign") or "", s["name"]), []).append(s)
    for members in by_name.values():
        live = [s for s in members if s["impressions"] >= BANNER_SET_MIN_IMPRESSIONS and s["ctr"]]
        if len(live) < 2:
            continue
        hi = max(live, key=lambda s: s["ctr"])
        lo = min(live, key=lambda s: s["ctr"])
        if hi["clicks"] < 50 or lo["ctr"] <= 0:
            continue
        multiple = hi["ctr"] / lo["ctr"]
        if multiple >= BANNER_SET_MIN_MULTIPLE and (best is None or multiple > best["multiple"]):
            best = {"strong": hi, "weak": lo, "multiple": multiple}
    return best


def multiple_words(m):
    if 1.9 <= m < 2.15:
        return "twice"
    if 2.85 <= m < 3.15:
        return "three times"
    return f"{m:.1f}x"


# ---------------------------------------------------------------------------
# Per-campaign region delivery tables (C1)
# ---------------------------------------------------------------------------
_PRIORITY_RE = re.compile(r"^(high|low|medium|top|core|secondary)\s+priority\b", re.I)


def region_display(label):
    """"High Priority Regions" -> "High-priority regions"."""
    text = str(label or "").strip()
    m = _PRIORITY_RE.match(text)
    if m:
        return f"{m.group(1).capitalize()}-priority{text[m.end():].lower()}"
    return text


REGION_TABLE_MAX_CAMPAIGNS = 2   # side by side; more campaigns keep the geography table


def region_delivery_applies(delivery):
    """More than one Zip Option geo, carried by one or two campaigns, each
    campaign's geos distinct (a campaign split by region, not by audience).
    Anything else keeps the delivery breakdown's geography table: four
    audience lines on the same two ZIP lists (a plumbing client, 2026-11)
    read as four tables of raw campaign names."""
    lines = [l for l in (getattr(delivery, "campaign_lines", None) or []) if l.get("geo")]
    geos = {l["geo"] for l in lines}
    if not (delivery is not None and getattr(delivery, "zip_option_geos", False) and len(geos) > 1):
        return False
    by_campaign = {}
    for l in lines:
        by_campaign.setdefault(l["name"], []).append(l["geo"])
    return (len(by_campaign) <= REGION_TABLE_MAX_CAMPAIGNS
            and all(len(g) == len(set(g)) for g in by_campaign.values()))


def _campaign_label_for(geos, groups):
    """The ZIP-group campaign ("Retail") whose groups or tiers these geos
    name, or None."""
    if groups is None or not groups.campaigns:
        return None
    best, best_score = None, 0
    for campaign in groups.campaigns:
        names = {r.group.lower() for r in groups.rows if r.campaign == campaign}
        tiers = {r.tier.lower() for r in groups.rows if r.campaign == campaign and r.tier}
        score = sum(1 for g in geos if g.lower() in names
                    or any(t and g.lower().startswith(t) for t in tiers))
        if score > best_score:
            best, best_score = campaign, score
    return best


RETARGETING_AUDIENCE_LINE = ("Retargeting: display banners to households that saw the "
                             "streaming ads")
def campaign_labels(attribution, delivery=None, ott=None, groups=None, client_name=None):
    """{audience label as the export writes it: "Retail"} for a report with
    two or more campaigns, each named the way the client's own files name
    it: the ZIP-group file's campaign whose regions that campaign's delivery
    lines ran on, else the one banner-set name its retargeting line carries.
    {} unless every campaign gets a name and no two share one."""
    import report_assembly as ra

    units = [u for u in ra._comparison_units(attribution) if u.get("raw") and u.get("rfpid")]
    if len(units) < 2:
        return {}
    sets = banner_sets(ott, client_name) if ott is not None else []
    out = {}
    for u in units:
        digits = re.sub(r"\D", "", str(u["rfpid"]))
        geos = [l["geo"] for l in (getattr(delivery, "campaign_lines", None) or [])
                if l.get("geo") and digits and digits in re.sub(r"\D", " ", str(l.get("name"))).split()]
        label = _campaign_label_for(geos, groups) if geos else None
        if not label:
            names = {s["name"] for s in sets if re.sub(r"\D", "", s["campaign"]) == digits}
            label = names.pop() if len(names) == 1 else None
        if not label:
            return {}
        out[u["raw"]] = label
    return out if len(set(out.values())) == len(out) else {}


def campaign_audience_bullets(attribution, delivery=None, ott=None, groups=None,
                              client_name=None):
    """The cover's audience bullets when nobody typed any (follow-ups,
    2026-12-01): "<campaign>: <audience>" per campaign when the campaigns
    can be named, and a retargeting line when a retargeting export is
    present. None when neither applies (the cover keeps its plain list)."""
    import report_assembly as ra

    labels = campaign_labels(attribution, delivery, ott, groups, client_name)
    rows = list(getattr(attribution, "by_audience", None) or [])[:4]
    if not rows or (not labels and ott is None):
        return None
    order = list(getattr(groups, "campaigns", None) or [])
    if labels:
        rows.sort(key=lambda r: order.index(labels[r.label]) if labels.get(r.label) in order
                  else len(order))
    bullets = [f"{labels[r.label]}: {ra.audience_name(attribution, r.label)}" if labels.get(r.label)
               else ra.audience_name(attribution, r.label) for r in rows]
    if ott is not None:
        bullets.append(RETARGETING_AUDIENCE_LINE)
    return bullets


OVERVIEW_HEADER = "CAMPAIGN OVERVIEW"


def campaign_overview_lines(attribution, delivery=None, ott=None, groups=None, client_name=None,
                            sports_label=None, sports_only=False):
    """The cover's "Campaign overview" lines that come from the campaign's
    setup, for a report with no goals typed (2026-12-02: the app never
    writes goals for a client): the tactics run and the audiences bought.
    The cover adds geography and flight from its own tiles' sources."""
    import report_assembly as ra

    tactics = [sports_label or "Live Sports"] if sports_only else ["Streaming TV"]
    if sports_label and not sports_only:
        tactics.append(sports_label)
    if ott is not None:
        tactics.append("display retargeting")
    lines = [f"Tactics: {_join(tactics)}"]
    rows = list(getattr(attribution, "by_audience", None) or [])
    labels = campaign_labels(attribution, delivery, ott, groups, client_name)
    if labels and not sports_only:
        order = list(getattr(groups, "campaigns", None) or [])
        named = sorted(set(labels.values()),
                       key=lambda x: (order.index(x) if x in order else len(order), x))
        lines.append(f"Campaigns: {_join(named)}")
    elif len(rows) >= 2:
        lines.append(f"Audiences: {len(rows)} segments")
    elif len(rows) == 1:
        lines.append(f"Audience: {ra.audience_name(attribution, rows[0].label)}")
    return lines


def region_delivery_tables(delivery, attribution=None, groups=None):
    """[{"title", "row_noun", "rows": [{"geo", "delivered", "households",
    "frequency", "vcr"}], "total"}] -- one per campaign line group (an RFPID),
    when the delivery export has more than one Zip Option geo. Rows largest
    first; the total row's frequency is delivered / households."""
    import report_assembly as ra

    if not region_delivery_applies(delivery):
        return []
    by_campaign = {}
    for line in delivery.campaign_lines:
        if not line.get("geo"):
            continue
        by_campaign.setdefault(line["name"], []).append(line)
    units = {u.get("rfpid"): u for u in (ra._comparison_units(attribution)
                                         if attribution is not None else [])}
    tables = []
    for name, lines in by_campaign.items():
        rfpid = re.search(r"RFPID\s*-\s*(\d+)", name, re.I)
        unit = units.get(f"RFPID-{rfpid.group(1)}") if rfpid else None
        audience = unit["label"] if unit else (
            ra.humanize_segment(lines[0]["segment"]) if lines[0].get("segment") else
            "This campaign")
        campaign = _campaign_label_for([l["geo"] for l in lines], groups)
        title = f"{campaign}: {audience}" if campaign else audience
        if re.fullmatch(r"RFPID\s*-?\s*\d+", str(title).strip(), re.I):
            # One campaign with no audience row: an RFPID is our reference
            # number, never a heading the client reads (follow-ups, 2026-12-01).
            title = "Delivery by region"
        rows = sorted(({"geo": region_display(l["geo"]), "delivered": int(l["impressions"] or 0),
                        "households": int(l["households"] or 0),
                        "frequency": l.get("frequency"), "vcr": l.get("vcr")} for l in lines),
                      key=lambda r: -r["delivered"])
        delivered = sum(r["delivered"] for r in rows)
        households = sum(r["households"] for r in rows)
        tiers = all(_PRIORITY_RE.match(l["geo"]) for l in lines)
        tables.append({"title": title, "campaign": campaign, "audience": audience,
                       "rfpid": f"RFPID-{rfpid.group(1)}" if rfpid else None,
                       "row_noun": "Tier" if tiers else "Region", "rows": rows,
                       "total": {"geo": "Total", "delivered": delivered, "households": households,
                                 "frequency": delivered / households if households else None,
                                 "vcr": None}})
    order = list(groups.campaigns) if groups is not None else []
    tables.sort(key=lambda t: (order.index(t["campaign"]) if t["campaign"] in order else 99,
                               -t["total"]["delivered"]))
    return tables


def region_delivery_narrative(tables, in_full=False):
    """(headline, narrative) for the Delivery by Region slide. `in_full`:
    every line met its booked goal (`delivered_in_full`)."""
    if not tables:
        return None, None
    nouns = {t["row_noun"] for t in tables}
    what = "region and tier" if nouns == {"Region", "Tier"} else (
        "tier" if nouns == {"Tier"} else "region")
    headline = (f"Every {what} delivered in full." if in_full else
                "How delivery split across the campaign's regions.")
    parts = []
    if len(tables) >= 2:
        hi = max(tables, key=lambda t: t["total"]["frequency"] or 0)
        lo = min(tables, key=lambda t: t["total"]["frequency"] or 0)
        if hi is not lo and hi["total"]["frequency"] and lo["total"]["frequency"]:
            parts.append(f"{_campaign_word(hi)} households saw the ads about "
                         f"{hi['total']['frequency']:.1f} times across the flight, against "
                         f"{lo['total']['frequency']:.1f} for {_campaign_word(lo).lower()}.")
    widest = max(tables, key=lambda t: len(t["rows"]))
    freq_rows = [r for r in widest["rows"] if r["frequency"]]
    if len(freq_rows) >= 3:
        hi = max(freq_rows, key=lambda r: r["frequency"])
        lo = min(freq_rows, key=lambda r: r["frequency"])
        within = f"Within {_campaign_word(widest).lower()}, " if len(tables) >= 2 else ""
        parts.append(f"{within}frequency ran from {hi['frequency']:.1f} in {hi['geo']} to "
                     f"{lo['frequency']:.1f} in {lo['geo']}, where {lo['delivered']:,} "
                     f"impressions were spread across {lo['households']:,} households.")
        parts[-1] = parts[-1][:1].upper() + parts[-1][1:]
    if not parts and len(tables) == 1 and len(tables[0]["rows"]) >= 2 and tables[0]["total"]["delivered"]:
        # Two regions, one campaign: which took how much (what the
        # geography breakdown said before this slide replaced it).
        lead = tables[0]["rows"][0]
        parts.append(f"{lead['geo']} took "
                     f"{lead['delivered'] / tables[0]['total']['delivered'] * 100:.0f}% of delivery.")
    return headline, " ".join(parts) or None


def _campaign_word(table):
    return table.get("campaign") or table.get("audience") or "This campaign"


def delivered_in_full(delivery, tables):
    """True when every campaign line in the tables met its booked goal."""
    booked = {}
    for line in getattr(delivery, "booked_lines", None) or []:
        booked[(line.get("campaign"), line.get("delivered"))] = line.get("booked")
    flags = []
    for t in tables:
        for r in t["rows"]:
            b = next((v for (c, d), v in booked.items() if d == r["delivered"]), None)
            if b:
                flags.append(r["delivered"] >= b * 0.98)
    return bool(flags) and all(flags)


# ---------------------------------------------------------------------------
# Region and branch rollups (C2/C3)
# ---------------------------------------------------------------------------
def plural(noun):
    noun = noun or "region"
    if noun.endswith("ch") or noun.endswith("s"):
        return noun + "es"
    if noun.endswith("y") and noun[-2:-1] not in "aeiou":
        return noun[:-1] + "ies"
    return noun + "s"


def _join(items):
    items = [str(i) for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def region_performance_facts(attribution, groups, campaign_attributions=None):
    """The group rollup, computed: {"noun", "rows", "total", "tiers",
    "headline", "narrative", "footnote", "per_campaign"} or None without
    ZIP groups or ZIP rows. `campaign_attributions` -- [(label,
    AttributionExport)], one per RFPID -- adds a rollup per campaign (C3)
    and changes the footnote: groups no longer combine campaigns."""
    groups = zg.from_dict(groups) if not isinstance(groups, zg.ZipGroups) else groups
    if groups is None or not getattr(attribution, "by_zip", None):
        return None
    roll = zg.group_rollup(groups, attribution.by_zip)
    rows = [r for r in roll["rows"] if not r["outside"]]
    if len(rows) < 2:
        return None
    noun = groups.group_noun or "region"
    nouns = plural(noun)
    strong = [r for r in rows if (r["multiple"] or 0) >= 1.2]
    narrative = []
    if strong and len(strong) < len(rows):
        imp = sum(r["impression_share"] for r in strong)
        resp = sum(r["response_share"] for r in strong)
        headline = (f"{_join([r['group'] for r in strong])} delivered {pct(imp, 0)} of impressions "
                    f"and {pct(resp, 0)} of the response.")
    else:
        top = rows[0]
        headline = f"{top['group']} responded at {top['multiple']:.2f}x the campaign rate."
    biggest = max(rows, key=lambda r: r["impression_share"])
    weakest = min(rows, key=lambda r: r["rate"])
    narrative.append(f"{biggest['group']} took the largest share of impressions "
                     f"({pct(biggest['impression_share'], 0)}) and returned "
                     f"{pct(biggest['response_share'], 0)} of the response")
    if weakest is not biggest:
        narrative[-1] += (f"; {weakest['group']} took {pct(weakest['impression_share'], 0)} "
                          f"and returned {pct(weakest['response_share'], 0)}.")
    else:
        narrative[-1] += "."
    tiers = zg.tier_rollup(groups, attribution.by_zip)
    if len(tiers) >= 2:
        hi, lo = tiers[0], tiers[-1]
        narrative.append(f"The priority tiers held up: {region_display(hi['tier'] + ' ' + nouns)} "
                         f"responded at {pct(hi['rate'])}, against {pct(lo['rate'])} for "
                         f"{region_display(lo['tier'] + ' ' + nouns)}.")
    per_campaign = []
    for label, att in campaign_attributions or []:
        if getattr(att, "by_zip", None):
            r = zg.group_rollup(groups, att.by_zip)
            per_campaign.append({"label": label, "rows": [x for x in r["rows"] if not x["outside"]],
                                 "rate": r["rate"], "delivered": r["delivered"],
                                 "attributed": r["attributed"]})
    if per_campaign:
        footnote = (f"{nouns.capitalize()} follow the campaign's ZIP lists, one table per "
                    f"campaign's own attribution export.")
    elif len(groups.campaigns) >= 2 or len(getattr(attribution, "rfpid_breakdown", None) or []) >= 2:
        footnote = (f"{nouns.capitalize()} follow the campaign's ZIP lists and combine all "
                    f"campaigns' impressions; the attribution report does not split a ZIP by "
                    f"campaign.")
    else:
        footnote = f"{nouns.capitalize()} follow the campaign's ZIP lists."
    outside = next((r for r in roll["rows"] if r["outside"]), None)
    if outside:
        footnote += (f" {outside['delivered']:,} impressions ran in ZIPs outside the lists "
                     f"and are shown on their own row.")
    return {"noun": noun, "nouns": nouns, "rows": rows, "outside": outside,
            "total": {"delivered": roll["delivered"], "attributed": roll["attributed"],
                      "rate": roll["rate"]},
            "tiers": tiers, "headline": headline, "narrative": " ".join(narrative),
            "footnote": footnote, "per_campaign": per_campaign, "source": groups.source}


def branch_response_facts(attribution, groups):
    """The subgroup rollup: {"groups": [...], "count", "strong_count",
    "headline", "narrative", "footnote", "noun"} or None without subgroups."""
    groups = zg.from_dict(groups) if not isinstance(groups, zg.ZipGroups) else groups
    if groups is None or not groups.has_subgroups or not getattr(attribution, "by_zip", None):
        return None
    rolled = zg.subgroup_rollup(groups, attribution.by_zip)
    subs = [s for g in rolled for s in g["subgroups"]]
    if len(subs) < 3:
        return None
    campaign_rate = attribution.attributed_rate or zg.group_rollup(groups, attribution.by_zip)["rate"]
    total_delivered = sum(int(z.delivered_impressions or 0) for z in attribution.by_zip)
    total_attributed = sum(int(z.attributed_impressions or 0) for z in attribution.by_zip)
    noun = groups.subgroup_noun or "location"
    area = f"{noun} area" if noun in ("branch", "store", "office", "location") else noun
    floor = total_delivered * 0.0025   # a headline area needs real volume behind its rate
    ranked = sorted((s for s in subs if s["delivered"] >= floor), key=lambda s: -s["rate"])
    strong = [s for s in subs if campaign_rate and s["rate"] >= campaign_rate * 1.5]
    top = [s["subgroup"] for s in ranked[:4]]
    headline = f"Response was strongest around {_join(top)}."
    narrative = [f"{NUMBER_WORDS.get(len(strong), len(strong)).capitalize()} of {len(subs)} "
                 f"{plural(area)} ran at 1.5x the campaign rate or better."]
    # The lightest: the three lowest-rate areas with real volume (2%+ of
    # impressions), their ZIPs counted once.
    light = [s for s in sorted(subs, key=lambda s: s["rate"])
             if s["delivered"] >= total_delivered * 0.02][:3]
    if len(light) >= 2 and total_delivered and total_attributed:
        names = {s["subgroup"] for s in light}
        zips = {r.zip for r in groups.rows if r.subgroup in names}
        by_zip = {str(z.label).zfill(5): z for z in attribution.by_zip}
        d = sum(int(by_zip[z].delivered_impressions or 0) for z in zips if z in by_zip)
        a = sum(int(by_zip[z].attributed_impressions or 0) for z in zips if z in by_zip)
        narrative.append(f"The lightest response came from {_join([s['subgroup'] for s in light])}, "
                         f"which together took {pct(d / total_delivered, 0)} of impressions and "
                         f"returned {pct(a / total_attributed, 0)} of the response.")
    shared = len({r.zip for r in groups.rows if r.subgroup}) < sum(
        1 for r in groups.rows if r.subgroup)
    source = "insertion order's" if groups.source == "io" else "uploaded"
    footnote = (f"{plural(area).capitalize()} follow the {source} ZIP mapping"
                + (", all campaigns combined" if len(groups.campaigns) >= 2 else "")
                + ("; a ZIP shared by two " + plural(noun) + " counts toward both" if shared else "")
                + ".")
    return {"groups": rolled, "count": len(subs), "strong_count": len(strong), "noun": noun,
            "area": area, "campaign_rate": campaign_rate, "headline": headline,
            "narrative": " ".join(narrative), "footnote": footnote}


def geography_tile_label(groups=None, delivery=None):
    """B6: the cover's Geography tile for a campaign bought as ZIP lists --
    "27 branches · 6 regions" from ZIP groups, else the delivery export's
    own geo lines ("8 ZIP regions"). None when neither applies."""
    groups = zg.from_dict(groups) if groups is not None and not isinstance(groups, zg.ZipGroups) \
        else groups
    if groups is not None and groups.rows:
        regions = len(groups.groups)
        if groups.has_subgroups:
            subs = len({r.subgroup for r in groups.rows if r.subgroup})
            return f"{subs} {plural(groups.subgroup_noun or 'location')} · {regions} " \
                   f"{plural(groups.group_noun or 'region')}"
        return f"{regions} {plural(groups.group_noun or 'region')}"
    if delivery is not None and getattr(delivery, "zip_option_geos", False):
        geos = [g for g, _d in (getattr(delivery, "by_geo", None) or [])]
        # A "High Priority Regions" line is a tier over the same ground, not
        # a region of its own (the multi-audience bank review's "8 markets").
        tiers = [g for g in geos if _PRIORITY_RE.match(g)]
        regions = [g for g in geos if g not in tiers]
        if len(regions) == 1 and not tiers:
            # One ZIP list is not "1 ZIP region": the count of ZIP codes it
            # ran in says more (bank wrap-up review, 2026-12-17). ZIP codes
            # the rep left out of the ZIP slides are not counted.
            zips = [z for z, n in (getattr(delivery, "delivery_map", None) or {}).items() if n]
            if zips:
                return f"{len(zips)} ZIP {'code' if len(zips) == 1 else 'codes'}"
        if regions:
            label = f"{len(regions)} ZIP {'region' if len(regions) == 1 else 'regions'}"
            if tiers:
                label += f" · {len(tiers)} priority {'tier' if len(tiers) == 1 else 'tiers'}"
            return label
    return None


# ---------------------------------------------------------------------------
# The roadmap (D2/D3)
# ---------------------------------------------------------------------------
def roadmap_candidates(*, momentum=None, zip_summary=None, banner_contrast=None,
                       conversions_tracked=True, action_visits=None, confirmation_visitors=None,
                       next_label=None, zip_plan=None):
    """The roadmap's candidate moves, most important first: [{"id",
    "headline", "why", "how", "facts"}]. Each one is written here in full,
    from figures computed here; the draft may reword a card but never adds
    a figure (`apply_roadmap_draft`). Existing recommendation rules hold:
    ZIP moves are Group A/Group B groups, never a tactic already bought,
    never daypart or publisher optimization."""
    out = []
    step = (momentum or {}).get("step")
    if (momentum and momentum.get("eased") and step and step["direction"] == "down"
            and step["date"] <= momentum["last_mature"]["start"]):
        weeks_built = momentum["weeks"].index(momentum["peak"]) + 1
        out.append({
            "id": "steady_pacing",
            "headline": "Keep the campaign on air at a steady weight",
            # Pacing is not a cause (R110): the evidence is the rate trend,
            # never the delivery step that made this a candidate.
            "why": (f"Response built for {NUMBER_WORDS.get(weeks_built, weeks_built)} weeks, and "
                    "visitors per impression kept rising."),
            "how": ("Pace the next flight evenly from start to finish. To grow, hold the launch "
                    "weight for the full flight."),
            "facts": {"weeks_built": weeks_built,
                      "launch_rate": round(momentum["first"]["rate"], 4),
                      "peak_rate": round(momentum["peak"]["rate"], 4)}})
    high = (zip_summary or {}).get("high") or {}
    low = (zip_summary or {}).get("low") or {}
    if zip_plan:
        # The ZIP plan slide's own groups and split, so the card and the
        # slide can't disagree.
        a, b, gone = zip_plan["a"], zip_plan["b"], zip_plan["remove"]
        wa, wb = (round(w * 100) for w in zip_plan["weights"])
        how = f"Set two ZIP groups: Group A takes {wa}% of delivery and Group B takes {wb}%."
        if gone["count"]:
            how += (f" Remove {NUMBER_WORDS.get(gone['count'], gone['count'])} ZIP "
                    f"{'code' if gone['count'] == 1 else 'codes'}: "
                    f"{_join([(z['place'] + ' ' + z['zip']).strip() for z in gone['zips']])}.")
        out.append({
            "id": "zip_groups",
            "headline": "Weight ZIP codes toward what responds",
            "why": (f"{a['count']} ZIP codes produced {pct(a['response_share'], 0)} of the "
                    f"response on {pct(a['delivery_share'], 0)} of delivery."),
            "how": how,
            "facts": {"group_a_zips": a["count"],
                      "group_a_response_share": round(a["response_share"], 4),
                      "group_a_delivery_share": round(a["delivery_share"], 4),
                      "group_b_zips": b["count"], "removed_zips": gone["count"],
                      "group_a_weight": wa, "group_b_weight": wb}})
    elif high.get("count", 0) >= 3 and low.get("count", 0) >= 3:
        out.append({
            "id": "zip_groups",
            "headline": "Weight ZIP codes toward what responds",
            "why": (f"{high['count']} ZIPs returned {pct(high['attributed_share'], 0)} of the "
                    f"response on {pct(high['impression_share'], 0)} of impressions; "
                    f"{low['count']} ZIPs returned {pct(low['attributed_share'], 0)} on "
                    f"{pct(low['impression_share'], 0)}."),
            "how": "Run two ZIP groups: more weight to Group A, less to Group B.",
            "facts": {"group_a_zips": high["count"], "group_a_response_share": round(high["attributed_share"], 4),
                      "group_a_impression_share": round(high["impression_share"], 4),
                      "group_b_zips": low["count"], "group_b_response_share": round(low["attributed_share"], 4),
                      "group_b_impression_share": round(low["impression_share"], 4)}})
    if banner_contrast:
        hi, lo = banner_contrast["strong"], banner_contrast["weak"]
        out.append({
            "id": "retargeting_refresh",
            "headline": "Lead retargeting with the stronger banner set",
            "why": (f"{hi['phrase'][:1].upper() + hi['phrase'][1:]} earned "
                    f"{multiple_words(banner_contrast['multiple'])} the click-through of "
                    f"{lo['phrase']} ({pct(hi['ctr'])} vs. {pct(lo['ctr'])})."),
            "how": ("Move the weaker set's delivery to the stronger one, and refresh the weaker "
                    "banners with the stronger set's message before the next flight."),
            "facts": {"strong_set": hi["label"], "strong_ctr": round(hi["ctr"], 5),
                      "weak_set": lo["label"], "weak_ctr": round(lo["ctr"], 5),
                      "multiple": round(banner_contrast["multiple"], 2)}})
    acts = int(action_visits or 0)
    confirms = int(confirmation_visitors or 0)
    if not conversions_tracked and (acts or confirms):
        parts = []
        if acts:
            parts.append(f"{acts:,} visits reached action pages")
        if confirms:
            parts.append(f"{confirms:,} visitors reached a confirmation page")
        out.append({
            "id": "conversion_tagging",
            "headline": "Measure actions, not just visits",
            "why": f"{_join(parts)}, but no conversion actions were tagged this flight.",
            "how": ("Tag form completions and the key action pages before launch, so the next "
                    "report ties actions to audience and region."),
            "facts": {"action_page_visits": acts, "confirmation_visitors": confirms}})
    return out[:ROADMAP_MAX_CARDS]


_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(text):
    return {n.replace(",", "") for n in _NUM_RE.findall(text or "")}


def _allowed_numbers(cand):
    """Every number a card may cite: those in the candidate's own text, and
    each of its facts written the ways a sentence writes them -- whole,
    rounded to the hundred ("32,400" for 32,359), in thousands ("32.4") and
    as a percent ("67")."""
    allowed = _numbers(" ".join([cand["headline"], cand["why"], cand["how"]]))
    for value in (cand.get("facts") or {}).values():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        allowed.add(str(int(round(value))))
        if value >= 1000:
            allowed.add(str(int(round(value, -2))))
            allowed.add(f"{value / 1000:.1f}")
        if 0 < value < 1:
            allowed |= {f"{value * 100:.0f}", f"{value * 100:.1f}", f"{value * 100:.2f}"}
    return allowed


def apply_roadmap_draft(candidates, drafted, check=None):
    """(cards, notes): the roadmap cards, one per candidate the draft kept
    (in the draft's order), each card's wording the draft's when every
    number in it is one its candidate's own text carries, else the
    candidate's. With no usable draft, every candidate's own card. `notes`
    are review lines for anything replaced. `check(text, key)` returns what
    is wrong with a drafted headline, why or how, or None."""
    by_id = {c["id"]: c for c in candidates}
    notes, cards = [], []
    picked = []
    for item in drafted or []:
        if isinstance(item, dict) and item.get("id") in by_id and item["id"] not in picked:
            picked.append(item["id"])
    ids = picked or [c["id"] for c in candidates]
    drafted_by_id = {i.get("id"): i for i in drafted or [] if isinstance(i, dict)}
    for cid in ids[:ROADMAP_MAX_CARDS]:
        cand = by_id[cid]
        allowed = _allowed_numbers(cand)
        card = {"id": cid}
        for key in ("headline", "why", "how"):
            text = no_em_dashes(str((drafted_by_id.get(cid) or {}).get(key) or "").strip())
            problem = check(text, key) if (check and text) else None
            if text and _numbers(text) <= allowed and not problem:
                card[key] = text
            else:
                if text:
                    notes.append(f"Roadmap card \"{cand['headline']}\": the drafted {key} "
                                 + (problem if problem else "cited a figure the data doesn't carry")
                                 + ", so the computed wording stands.")
                card[key] = cand[key]
        cards.append(card)
    return cards, notes


def roadmap_subtitle(cards, flight_end=None):
    n = NUMBER_WORDS.get(len(cards), str(len(cards))).capitalize()
    noun = "move" if len(cards) == 1 else "moves"
    if flight_end is not None and getattr(flight_end, "month", 0) >= 10:
        return f"{n} {noun} to carry these results into {flight_end.year + 1}."
    return f"{n} {noun} to carry these results into the next flight."


def whats_next_from_cards(cards):
    """A roadmap's cards as plain what's-next lines (the logged report, the
    one-sheet, the reports list)."""
    return [f"{c['headline']}: {c['how']}" for c in cards]
