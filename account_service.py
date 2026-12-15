"""The service spot and the retargeting section for stores inside one account
(pure: no Streamlit, no DB).

A creative is a service spot only when the rep ticks it: nothing here reads
a creative's name to guess. A ticked spot is set against other spots only
over the same months:

  * with the optional latest-month export, the spots in that export;
  * without it, the spots the delivery export shows on air in exactly the
    spot's own months (none, usually, for a spot that joined late).

It is never set against a campaign-to-date average: a one-month spot and an
eleven-month average are different periods. In retargeting, the spot is set
against the ads that launched with it (the same destination address).
"""
import re
from datetime import date

SERVICE_LABEL, MAIN_LABEL, OTHER_LABEL = "Service spot", "Main campaign spot", "Other spots"


def creative_key(name):
    """A creative's name without its file extension, for matching one export
    against another."""
    return re.sub(r"\.(mp4|mov|m4v|mpg|mpeg|avi)$", "", str(name or "").strip(), flags=re.I).lower()


def creative_names(attribution):
    """The creatives a rep can tick, most impressions first."""
    rows = sorted(getattr(attribution, "by_creative", None) or [],
                  key=lambda r: -r.delivered_impressions)
    return [r.label for r in rows if r.label]


def _months(delivery, keys):
    """({(year, month)}, first day, last day) the delivery export shows the
    creatives on air."""
    flights = [f for f in getattr(delivery, "creative_flights", None) or []
               if creative_key(f["name"]) in keys and f.get("start") and f.get("end")]
    months = {(f["start"].year, f["start"].month) for f in flights}
    return (months, min((f["start"] for f in flights), default=None),
            max((f["end"] for f in flights), default=None))


def _sum_rows(rows):
    delivered = sum(r.delivered_impressions for r in rows)
    attributed = sum(r.attributed_impressions for r in rows)
    return {"impressions": delivered, "rate": attributed / delivered if delivered else None}


def _labelled(rows, keys):
    """[{"label","impressions","rate"}]: the service spot, the largest other
    spot as the main campaign spot, the rest together."""
    mine = [r for r in rows if creative_key(r.label) in keys]
    others = sorted((r for r in rows if creative_key(r.label) not in keys),
                    key=lambda r: -r.delivered_impressions)
    out = [{"label": SERVICE_LABEL, **_sum_rows(mine)}] if mine else []
    if others:
        out.append({"label": MAIN_LABEL, **_sum_rows(others[:1])})
    if len(others) > 1:
        out.append({"label": OTHER_LABEL, **_sum_rows(others[1:])})
    return out


def month_words(start, end):
    """"November" for dates inside one calendar month, else None."""
    if start and end and (start.year, start.month) == (end.year, end.month):
        return f"{start:%B}"
    return None


def same_advertiser(attribution, latest):
    """True when a second export is the same advertiser's (its pixel, else
    its client name)."""
    for field in ("advertiser_pixel", "client_name"):
        a, b = getattr(attribution, field, ""), getattr(latest, field, "")
        if a and b:
            return str(a).strip().lower() == str(b).strip().lower()
    return False


def spot_facts(attribution, delivery, ott, spots, latest=None):
    """The service spot's figures, or None when no ticked creative is in the
    attribution export:

      impressions, rate          the spot's own rows, summed
      start, end                 its dates on air, from the delivery export
      compare                    [{"label","impressions","rate"}] over the
                                 same months, the spot first; [] with nothing
                                 fair to set it against
      compare_period             "November", or the dates
      retargeting                {"impressions","clicks","ctr","compare":[...]}
                                 or None
      latest                     True when the figures are the latest-month
                                 export's
    """
    keys = {creative_key(s) for s in spots or () if s}
    rows = [r for r in getattr(attribution, "by_creative", None) or []
            if creative_key(r.label) in keys]
    if not keys or not rows:
        return None
    months, start, end = _months(delivery, keys)
    facts = {**_sum_rows(rows), "start": start, "end": end, "compare": [],
             "compare_period": "", "retargeting": None, "latest": False}
    latest_rows = [r for r in getattr(latest, "by_creative", None) or []] if latest else []
    if any(creative_key(r.label) in keys for r in latest_rows):
        facts["compare"] = _labelled(latest_rows, keys)
        facts["latest"] = True
        ls, le = getattr(latest, "flight_start", None), getattr(latest, "flight_end", None)
        facts["compare_period"] = month_words(ls, le) or _dates(ls, le)
        facts["impressions"], facts["rate"] = (facts["compare"][0]["impressions"],
                                               facts["compare"][0]["rate"])
        facts["start"], facts["end"] = ls or start, le or end
    elif months:
        # Without a latest-month export: only spots on air in exactly the
        # same months are a fair comparison.
        peers = []
        for row in getattr(attribution, "by_creative", None) or []:
            key = creative_key(row.label)
            if key in keys or _months(delivery, {key})[0] == months:
                peers.append(row)
        if len(peers) > len(rows):
            facts["compare"] = _labelled(peers, keys)
            facts["compare_period"] = month_words(start, end) or _dates(start, end)
    if len(facts["compare"]) < 2:
        facts["compare"] = []
    facts["retargeting"] = _spot_retargeting(ott, keys)
    return facts


def _dates(start, end):
    if not (start and end):
        return ""
    if start.year == end.year:
        return f"{start:%b} {start.day} to {end:%b} {end.day}, {end.year}"
    return f"{start:%b} {start.day}, {start.year} to {end:%b} {end.day}, {end.year}"


def spot_dates(facts):
    """The spot's time on air in words: "November" or its dates."""
    return month_words(facts["start"], facts["end"]) or _dates(facts["start"], facts["end"])


def _click_rows(rows):
    impressions = sum(r.impressions for r in rows)
    clicks = sum(r.clicks for r in rows)
    return {"impressions": impressions, "clicks": clicks,
            "ctr": clicks / impressions if impressions else None}


def _spot_retargeting(ott, keys):
    rows = list(getattr(ott, "by_creative", None) or [])
    mine = [r for r in rows if creative_key(r.creative_name) in keys]
    if not mine or not sum(r.impressions for r in mine):
        return None
    out = _click_rows(mine)
    launched = {r.destination_url for r in mine if r.destination_url}
    beside = sorted((r for r in rows if r not in mine and r.destination_url in launched),
                    key=lambda r: -r.impressions)
    compare = [{"label": SERVICE_LABEL, **out}]
    if beside:
        compare.append({"label": MAIN_LABEL, **_click_rows(beside[:1])})
    if len(beside) > 1:
        compare.append({"label": OTHER_LABEL, **_click_rows(beside[1:])})
    out["compare"] = compare if len(compare) > 1 else []
    return out


def spot_sentence(facts):
    """One sentence for the Service slide's band, or ""."""
    if facts["rate"] is None:
        return ""
    rate = f"{facts['rate'] * 100:.2f}%"
    when = spot_dates(facts)
    if facts["compare"]:
        other = facts["compare"][1]
        return (f"In {facts['compare_period']} the service spot drew site visits at an "
                f"attributed rate of {rate}, against {other['rate'] * 100:.2f}% for the "
                f"{other['label'].lower()} in the same period.")
    ran = f"in {when}" if month_words(facts["start"], facts["end"]) else f"from {when}"
    if not when:
        return f"The service spot drew site visits at an attributed rate of {rate}."
    return f"The service spot ran {ran} and drew site visits at an attributed rate of {rate}."


RETARGETING_MIN_CLICKS = 25


def retargeting(ott, spots=()):
    """The retargeting section's facts, or None without a retargeting export:
    impressions, clicks and click rate, by month and by creative."""
    if ott is None or not getattr(ott, "impressions", 0):
        return None
    keys = {creative_key(s) for s in spots or () if s}
    by_month = {}
    for day, impressions, clicks in getattr(ott, "daily", None) or []:
        if not isinstance(day, date):
            continue
        slot = by_month.setdefault(date(day.year, day.month, 1), [0, 0])
        slot[0] += impressions or 0
        slot[1] += clicks or 0
    months = [{"month": m, "impressions": i, "clicks": c, "ctr": c / i if i else None}
              for m, (i, c) in sorted(by_month.items())]
    grouped = {}
    for row in getattr(ott, "by_creative", None) or []:
        slot = grouped.setdefault(creative_key(row.creative_name), [0, 0])
        slot[0] += row.impressions
        slot[1] += row.clicks
    ranked = sorted(grouped.items(), key=lambda kv: -kv[1][0])
    service = [kv for kv in ranked if kv[0] in keys]
    others = [kv for kv in ranked if kv[0] not in keys]

    def line(label, items):
        impressions = sum(v[0] for _k, v in items)
        clicks = sum(v[1] for _k, v in items)
        return {"label": label, "impressions": impressions, "clicks": clicks,
                "ctr": clicks / impressions if impressions else None}

    creatives = []
    if others:
        creatives.append(line(MAIN_LABEL, others[:1]))
    if service:
        creatives.append(line(SERVICE_LABEL, service))
    if len(others) > 1:
        creatives.append(line(OTHER_LABEL if len(others) > 2 else "Second campaign spot",
                              others[1:]))
    days = [d for d, _i, _c in getattr(ott, "daily", None) or [] if isinstance(d, date)]
    sentence = ""
    solid = [m for m in months if m["clicks"] >= RETARGETING_MIN_CLICKS]
    if len(solid) >= 3:
        best = max(solid, key=lambda m: m["ctr"])
        if best["ctr"] > min(m["ctr"] for m in solid):
            sentence = (f"{best['month']:%B} had the highest click rate of the campaign, "
                        f"{best['ctr'] * 100:.2f}%.")
    return {"impressions": ott.impressions, "clicks": ott.clicks,
            "ctr": ott.clicks / ott.impressions, "months": months,
            "creatives": creatives if len(creatives) > 1 else [],
            "start": min(days, default=None), "end": max(days, default=None),
            "sentence": sentence}
