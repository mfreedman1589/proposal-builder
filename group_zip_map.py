"""The group report's ZIP maps: "Where the Campaign Is Working" (one panel
per market area, every panel on one five-group scale) and a store's optional
"Where it's working" page.

ZIP codes are shaded by attributed rate in five equal groups; a ZIP code
with fewer than MIN_IMPRESSIONS impressions is left unshaded; stores are
marked. Reuses the report's own ZCTA choropleth (targeting_map). The deck
never cautions about ZIP concentration; an unusually high ZIP is a line on
the rep's review list (`outlier_checks`), so it is checked before the map
goes out.
"""
import io
import statistics

from PIL import Image, ImageDraw

import geo_resolver
import market_lookup
import report_charts as rc
import targeting_map

MIN_IMPRESSIONS = 500
MIN_PANEL_ZIPS = 5
MAX_PANELS = 3
OUTLIER_MIN_IMPRESSIONS = 2000
OUTLIER_MULTIPLE = 5.0
_NAVY = (0, 9, 70)
_GREY = (107, 114, 128)


def zip_rows(attribution):
    """[{"zip","impressions","attributed","rate"}] from an attribution
    export's ZIP tab."""
    rows = []
    for row in getattr(attribution, "by_zip", None) or []:
        code = str(getattr(row, "label", "")).strip()
        if not (code.isdigit() and len(code) <= 5):
            continue
        delivered = int(getattr(row, "delivered_impressions", 0) or 0)
        attributed = int(getattr(row, "attributed_impressions", 0) or 0)
        if delivered:
            rows.append({"zip": code.zfill(5), "impressions": delivered,
                         "attributed": attributed, "rate": attributed / delivered})
    return rows


def _rated(rows):
    return [r for r in rows if r["impressions"] >= MIN_IMPRESSIONS]


def _areas(rows):
    """{market name: [rows]} for the rated ZIP codes, by the market each is in."""
    try:
        resolved = geo_resolver.zips_to_markets([r["zip"] for r in rows]).resolved
    except Exception:                                                     # noqa: BLE001
        return {}
    by_zip = {r["zip"]: r for r in rows}
    out = {}
    for key, entry in resolved.items():
        name = market_lookup.client_market_name(key) or key
        out[name] = [by_zip[z] for z in entry.get("zips", []) if z in by_zip]
    return out


def _legend_png(thresholds, width_px, height_px, stores):
    img = Image.new("RGBA", (width_px, height_px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    font = rc._font(max(12, int(height_px * 0.42)))
    labels = targeting_map._choropleth_legend_labels(thresholds, lambda v: f"{v * 100:.1f}%")
    x, mid, box = 2, height_px / 2, int(height_px * 0.5)
    for color, label in zip(targeting_map.CHOROPLETH_RAMP, labels):
        draw.rectangle([x, mid - box / 2, x + box, mid + box / 2],
                       fill=targeting_map._hex_to_rgb(color))
        x += box + 6
        draw.text((x, mid), label, font=font, fill=_GREY, anchor="lm")
        x += draw.textlength(label, font=font) + 16
    if stores:
        r = box / 2
        draw.ellipse([x, mid - r, x + box, mid + r], fill=(255, 255, 255), outline=_NAVY, width=3)
        x += box + 6
        draw.text((x, mid), "Store", font=font, fill=_GREY, anchor="lm")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


PANEL_PLACE_LABELS = 5       # per panel: few, and large enough to read on the slide
PANEL_LABEL_INCHES = 0.13


def _markers(store_zips):
    points = geo_resolver._data()["zip_points"]
    return [tuple(points[z]) for z in (str(s).zfill(5) for s in store_zips or ()) if z in points]


def _stores_by_area(store_zips):
    """{market name: [store ZIP]}: each store under the market its ZIP code
    is in, so a panel shows its own market's stores and no other's."""
    codes = sorted({str(z).zfill(5) for z in store_zips or () if z})
    return {name: [r["zip"] for r in rows]
            for name, rows in _areas([{"zip": z} for z in codes]).items()}


def group_map(attribution, store_zips=(), campaign_month=None, width_in=12.33, height_in=3.9,
              site_words="a site"):
    """The group ZIP map slide's facts ({"png","legend_png","headline",
    "sentence","footnote","panels"}), or None when there is too little to
    map."""
    rows = zip_rows(attribution)
    rated = _rated(rows)
    if len(rated) < MIN_PANEL_ZIPS:
        return None
    areas = {name: zs for name, zs in _areas(rated).items() if len(zs) >= MIN_PANEL_ZIPS}
    if not areas:
        return None
    names = sorted(areas, key=lambda n: -sum(z["impressions"] for z in areas[n]))[:MAX_PANELS]
    shown = [z for n in names for z in areas[n]]
    thresholds = targeting_map.quantile_thresholds([z["rate"] for z in shown])
    low = {r["zip"] for r in rows if r["impressions"] < MIN_IMPRESSIONS}
    low_areas = _areas([r for r in rows if r["zip"] in low]) if low else {}
    stores = _stores_by_area(store_zips)
    markers = _markers(store_zips)
    dpi = rc.PRINT_DPI
    total_w, total_h = int(width_in * dpi), int(height_in * dpi)
    gap, title_h = int(0.12 * dpi), int(0.26 * dpi)
    panel_w = (total_w - gap * (len(names) - 1)) // len(names)
    canvas = Image.new("RGB", (total_w, total_h), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    font = rc._font(int(0.15 * dpi))
    drawn = []
    for i, name in enumerate(names):
        # Framed on this market's own shaded ZIP codes, with this market's
        # stores only.
        png, _missing = targeting_map.render_choropleth(
            {z["zip"]: z["rate"] for z in areas[name]}, width_px=panel_w,
            height_px=total_h - title_h, thresholds=thresholds,
            plain_zips=[z["zip"] for z in low_areas.get(name, [])],
            markers=_markers(stores.get(name, [])), legend=False, frame_plain=False,
            place_labels={"max": PANEL_PLACE_LABELS, "size": int(PANEL_LABEL_INCHES * dpi)})
        if not png:
            continue
        left = i * (panel_w + gap)
        canvas.paste(Image.open(io.BytesIO(png)).convert("RGB"), (left, title_h))
        draw.text((left + 4, title_h / 2), f"{name.split(',')[0]} area", font=font, fill=_NAVY,
                  anchor="lm")
        draw.rectangle([left, title_h, left + panel_w - 1, total_h - 1], outline=(214, 216, 232))
        drawn.append(name)
    if not drawn:
        return None
    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    from group_story import ZIP_TIER_MONTHS, _join
    sentence = ""
    if campaign_month and campaign_month <= ZIP_TIER_MONTHS:
        first = "the first month" if campaign_month == 1 else "an early month"
        sentence = (f"This is {first} of ZIP-level response. By month three, the trend will show "
                    f"which ZIP codes belong in each store's A tier, earning more impressions, "
                    f"and which move to a B tier.")
    areas_text = _join([n.split(",")[0] for n in drawn])
    return {
        "png": buf.getvalue(),
        "legend_png": _legend_png(thresholds, int(4.42 * dpi), int(0.26 * dpi), bool(markers)),
        "headline": f"Site response by ZIP code across the {areas_text} "
                    f"area{'s' if len(drawn) != 1 else ''}",
        "sentence": sentence, "panels": drawn,
        "footnote": (f"Attributed rate: share of ads in a ZIP code followed by a visit to "
                     f"{site_words}. ZIP codes are shaded in five equal groups; ZIP codes with "
                     f"fewer than {MIN_IMPRESSIONS} impressions are left unshaded."),
    }


def outlier_checks(attribution):
    """Review-list lines (never the deck): a ZIP code whose attributed rate
    is far above the rest on meaningful volume."""
    rated = _rated(zip_rows(attribution))
    if len(rated) < 10:
        return []
    median = statistics.median(r["rate"] for r in rated)
    out = []
    for r in sorted(rated, key=lambda r: -r["rate"]):
        if (median and r["impressions"] >= OUTLIER_MIN_IMPRESSIONS
                and r["rate"] >= OUTLIER_MULTIPLE * median):
            out.append({"kind": "zip_outlier", "subject": r["zip"],
                        "text": (f"ZIP code {r['zip']}: attributed rate {r['rate']:.1%} on "
                                 f"{r['impressions']:,} impressions, against a median of "
                                 f"{median:.1%}. Check it before the map goes out.")})
    return out[:8]


def store_page(attribution, store_zip=None, width_in=7.4, height_in=4.6):
    """A store's "Where it's working" page from ITS OWN attribution export
    (the group export's ZIP tab cannot be split across stores whose ZIP
    lists overlap), or None with too little to map."""
    rows = zip_rows(attribution)
    rated = _rated(rows)
    if len(rated) < MIN_PANEL_ZIPS:
        return None
    dpi = rc.PRINT_DPI
    png, _missing = targeting_map.render_choropleth(
        {z["zip"]: z["rate"] for z in rated}, width_px=int(width_in * dpi),
        height_px=int(height_in * dpi),
        plain_zips=[r["zip"] for r in rows if r["impressions"] < MIN_IMPRESSIONS],
        markers=_markers([store_zip] if store_zip else ()))
    if not png:
        return None
    top = sorted(rated, key=lambda r: -r["rate"])[:8]
    return {"png": png, "rows": top,
            "headline": f"Site response by ZIP code, {len(rated)} ZIP codes with "
                        f"{MIN_IMPRESSIONS}+ impressions",
            "footnote": (f"Attributed rate: share of ads in a ZIP code followed by a visit to "
                         f"the store's site or the group site. ZIP codes with fewer than "
                         f"{MIN_IMPRESSIONS} impressions are left unshaded and out of the table.")}


NEW_ZIP_GREEN = "#12965B"


def tier_map(facts, width_in=4.5, height_in=3.1):
    """A store's ZIP page map (store_zip_tiers.zip_page facts): its ZIP codes
    shaded by attributed rate, the unrated ones outlined, the store marked,
    new ZIP codes outlined in dashed green with no shading. None when
    nothing can be drawn."""
    dpi = rc.PRINT_DPI
    center = facts.get("center")
    png, _missing = targeting_map.render_choropleth(
        {r["zip"]: r["rate"] for r in facts["rows"]}, width_px=int(width_in * dpi),
        height_px=int(height_in * dpi), plain_zips=facts.get("unrated") or (),
        markers=[tuple(center)] if center else None,
        targeted_zips=[r["zip"] for r in facts["new"]],
        targeted_style={"color": NEW_ZIP_GREEN, "dashed": True, "label": "New ZIP codes"},
        legend=False, place_labels={"max": 6, "size": int(PANEL_LABEL_INCHES * dpi)})
    return png
