"""The group report deck (group_report.py's `Group`, drawn).

Built from the active report template with no template change: the cover,
summary, delivery recap and takeaways are the template's own slides; the
store scoreboard and the store pages are clones of the breakdown slide, as
the wrap-up slides are (report_wrapup_slides.py), and the highlights slide
is a clone of the takeaways slide.

    1  cover                      report:recap
    2  group summary              report:highlights
    3  store scoreboard (1..n)    report:group_scoreboard   one row per campaign
    4  highlights                 report:group_highlights
    5  delivery recap             report:delivery_recap     with a delivery export
    6  takeaways and next steps   report:takeaways
    7  appendix, a slide a store  report:group_store        then the group's own site

Every sentence is written in code from the group's figures. Attributed
impressions are always labelled as ads and visitors as households.
"""
from pptx import Presentation
from pptx.util import Emu

import assembly
import group_report as gr
import report_assembly as ra
import report_charts
import report_wrapup_slides as rws
import slide_map

INCH = 914400
KEEP = ("report:recap", "report:highlights", "report:delivery_recap", "report:takeaways")
SCOREBOARD_KEY = "report:group_scoreboard"
HIGHLIGHTS_KEY = "report:group_highlights"
STORE_KEY = "report:group_store"


def _fmt_int(n):
    return f"{int(round(n)):,}" if n is not None else gr.NO_VALUE


def _fmt_pct(fraction, decimals=2):
    return f"{fraction * 100:.{decimals}f}%" if fraction is not None else gr.NO_VALUE


def _fmt_goal(pace):
    return f"{pace * 100:.0f}%" if pace is not None else gr.NO_VALUE


def _fmt_sold(figures):
    return f"{figures['sold']:,} of {figures['viewed']:,}" if figures else gr.NO_VALUE


def _fmt_l2b(figures):
    if not figures or figures.get("new_pct") is None and figures.get("used_pct") is None:
        return gr.NO_VALUE
    return " / ".join(f"{figures[k]:.1f}%" if figures.get(k) is not None else gr.NO_VALUE
                      for k in ("new_pct", "used_pct"))


def _flight(c):
    if not (c.flight_start and c.flight_end):
        return gr.NO_VALUE
    return ra.span_label(c.flight_start, c.flight_end)


def period_label(group):
    start, end = group.period
    if not (start and end):
        return ""
    return ra._date_range_label(start, end)


# ---------------------------------------------------------------------------
def _fill_cover(slide, group, report_title, attribution, delivery):
    t = group.totals
    products = ["Streaming TV"]
    with_rt = sum(1 for c in group.campaigns if c.retargeting)
    if with_rt:
        products.append(f"retargeting on {with_rt} campaigns")
    if group.live_sports:
        products.append("live sports for the group")
    overview = [f"{len(group.stores)} stores, {len(group.campaigns)} campaigns",
                "Products: " + ", ".join(products),
                f"{_fmt_int(t['impressions'])} streaming impressions delivered"]
    in_report = ["Group summary and store scoreboard", "Highlights and delivery",
                 "Takeaways and next steps", "Appendix: a page for each store"]
    ra._fill_tokens(slide, {"CLIENT_NAME": group.name, "REPORT_TITLE": report_title,
                            "REPORT_PERIOD_LABEL": period_label(group),
                            "FLIGHT_LABEL": f"{len(group.stores)} stores"})
    marker = rws._by_text(slide, "CAMPAIGN RECAP")
    rws._set_text(marker, "GROUP REPORT")
    rws._set_text(ra._shape_or_none(slide, "FlightTileLabel"), "Stores in this report")
    markets = group.markets
    if markets:
        ra._fill_tokens(slide, {"GEOGRAPHY_LABEL": (" · ".join(markets) if len(markets) <= 3
                                                    else f"{len(markets)} markets")})
        rws._set_text(ra._shape_or_none(slide, "GeographyTileLabel"),
                      "Market" if len(markets) == 1 else "Markets")
        ra._shrink_to_one_line(ra._shape_or_none(slide, "GeographyTileValue"), slide)
    else:
        ra._reflow_tile_row(slide, {"GeographyTile"})
    rws._set_text(ra._shape_or_none(slide, "Text 14"), "CAMPAIGN OVERVIEW")
    ra._fill_bullets(slide, "GOALS_BULLETS", overview)
    rws._set_text(ra._shape_or_none(slide, "Text 17"), "IN THIS REPORT")
    ra._fill_bullets(slide, "AUDIENCE_BULLETS", in_report)
    ra._delete_named_shapes(slide, "PolkSalesWindowNote")
    note = None
    try:
        note = ra.export_date_note(ra.export_date_facts(attribution, delivery))
    except Exception:                                                     # noqa: BLE001
        note = None
    if note:
        ra._fill_tokens(slide, {"EXPORT_DATE_NOTE": note})
    else:
        ra._delete_named_shapes(slide, "ExportDateNote")


def _fill_summary(slide, group, attribution, delivery):
    t = group.totals
    rws._set_text(rws._by_text(slide, "Top Highlights"), "Group Summary")
    ra._fill_tokens(slide, {
        "HEADLINE_IMPRESSIONS": _fmt_int(t["impressions"]),
        "HEADLINE_UNIQUE_VISITORS": _fmt_int(t["visitors"]),
        "HEADLINE_ATTRIBUTED_RATE": _fmt_pct(t["rate"]),
        "HEADLINE_CONVERSIONS": _fmt_int(t["retargeting_clicks"] or 0),
    })
    rws._set_text(ra._shape_or_none(slide, "VisitorsTileLabel"),
                  "Households that visited a site")
    if t.get("retargeting_clicks"):
        rws._set_text(ra._shape_or_none(slide, "ConversionsTileLabel"), "Retargeting clicks")
    else:
        ra._reflow_tile_row(slide, {"ConversionsTile"},
                            tile_names=("ImpressionsTile", "VisitorsTile", "RateTile",
                                        "ConversionsTile"))
    ra._delete_named_shapes(slide, "RateTileDelta", "VisitorsTileDelta", "CostPerVisitNote")
    rws._set_text(rws._by_text(slide, "WHAT STOOD OUT"), "THE GROUP AT A GLANCE")
    lines = gr.summary_lines(group)
    box = ra._shape(slide, "HIGHLIGHTBullets")
    capacity = len(box.text_frame.paragraphs)
    ra._fill_head_detail_bullets(slide, "HIGHLIGHTBullets", lines[:capacity], capacity)
    region = ra._shape_or_none(slide, "TrendChartRegion")
    png = None
    if region is not None:
        try:
            png = ra.trend_chart_png(attribution, delivery, region.width, region.height,
                                     compact=True)
        except Exception:                                                 # noqa: BLE001
            png = None
    if png:
        ra._place_image(slide, region, ra._shape(slide, "TrendChartRegionLabel"), png)
        rws._set_text(ra._shape_or_none(slide, "TrendChartHeader"),
                      "GROUP ATTRIBUTED RATE BY WEEK")
    else:
        ra._delete_named_shapes(slide, "TrendChartHeader", "TrendChartRegion",
                                "TrendChartRegionLabel")
    ra._add_basis_footnote(slide, gr.RATE_FOOTNOTE)


def _table_slide(slide, title, subtitle, header):
    """A cloned breakdown slide reduced to title, subtitle, one header and
    its table, the table across the full width."""
    parts = rws._parts(slide)
    rws._set_text(parts["title"], title)
    rws._set_text(parts["subtitle"], subtitle)
    rws._set_text(parts["left_header"], header)
    rws._geom(parts["left_header"], 0.5, 2.1, 12.33)
    rws._geom(parts["table"], 0.5, 2.45, 12.33)
    rws._drop(parts["right_header"], parts["chart"], parts["chart_label"], parts["narrative"],
              parts["panel"])
    return parts


def _fill_scoreboard(slide, group, rows, page, pages, total_row):
    title = "Store Scoreboard" + (f" ({page} of {pages})" if pages > 1 else "")
    parts = _table_slide(slide, title,
                         "Every campaign in the group, ranked by attributed rate.",
                         "CAMPAIGNS BY ATTRIBUTED RATE")
    market = group.show_market_column
    vehicles = bool(group.analyst)
    fields = (["store"] + (["market"] if market else []) + ["imps", "goal", "attr", "rate", "ctr"]
              + (["sold", "l2b"] if vehicles else []))
    headers = (["Store"] + (["Market"] if market else [])
               + ["Impressions", "Delivery vs. goal", "Attributed impressions", "Attributed rate",
                  "Retargeting CTR"]
               + (["Viewed Vehicles Sold", "Look-to-Book new / used"] if vehicles else []))

    def cells(r):
        return {"store": r["store"], "market": r.get("market") or "",
                "imps": _fmt_int(r["impressions"]), "goal": _fmt_goal(r["pacing"]),
                "attr": _fmt_int(r["attributed"]), "rate": _fmt_pct(r["rate"]),
                "ctr": _fmt_pct(r["retargeting_ctr"]),
                "sold": _fmt_sold(r.get("vehicles")), "l2b": _fmt_l2b(r.get("vehicles"))}

    warnings = rws._fill_table(slide, parts["table"], headers, [cells(r) for r in rows], fields,
                               total_row)
    notes = []
    if any(r["rate"] is None for r in rows):
        notes.append("A dash in the attributed columns: the store's site pixel is not connected "
                     "to that campaign.")
    if any(r["retargeting_ctr"] is None for r in rows):
        notes.append("A dash under Retargeting CTR: no retargeting ran.")
    notes.append("Attributed impressions count ads followed by a site visit.")
    if vehicles:
        notes.append(f"Vehicle figures are per store, {group.analyst['coverage']}: vehicles our "
                     f"audience viewed that have since sold, not sales credited to the campaign.")
    ra._add_basis_footnote(slide, " ".join(notes))
    return warnings


def _total_row(group):
    t = group.totals
    goal = (t["delivered_against_booked"] / t["booked"]) if t.get("booked") else None
    return {"store": "Group total", "market": "", "imps": _fmt_int(t["impressions"]),
            "goal": _fmt_goal(goal), "attr": _fmt_int(t["attributed"]),
            "rate": _fmt_pct(t["rate"]), "ctr": _fmt_pct(t["retargeting_ctr"]),
            "sold": _fmt_sold((group.analyst or {}).get("totals")),
            "l2b": _fmt_l2b((group.analyst or {}).get("totals"))}


def _fill_highlights(slide, group):
    rws.make_takeaways_full_width(slide)
    rws._set_text(rws._by_text(slide, "Key Takeaways"), "Highlights")
    rws._set_text(rws._by_text(slide, "WHAT THE CAMPAIGN SHOWED"), "WHAT STOOD OUT")
    items = gr.highlights(group)
    box = ra._shape(slide, "TAKEAWAYBullets")
    capacity = len(box.text_frame.paragraphs)
    ra._fill_head_detail_bullets(slide, "TAKEAWAYBullets", items[:capacity], capacity)


def _fill_takeaways(slide, group, whats_next):
    items = gr.takeaways(group)
    box = ra._shape(slide, "TAKEAWAYBullets")
    capacity = len(box.text_frame.paragraphs)
    ra._fill_head_detail_bullets(slide, "TAKEAWAYBullets", items[:capacity], capacity)
    lines = [line.strip() for line in (whats_next or []) if line and line.strip()]
    if lines:
        ra._fill_bullets(slide, "WHATS_NEXT_BULLETS", lines)
    else:
        ra._omit_whats_next_panel(slide)


def delivery_narrative(group, delivery):
    t = group.totals
    text = (f"{len(group.campaigns)} campaigns delivered {_fmt_int(delivery.delivered_impressions)} "
            f"impressions at a {delivery.vcr * 100:.1f}% completion rate")
    if t.get("booked"):
        text += (f", {t['delivered_against_booked'] / t['booked'] * 100:.0f}% of the "
                 f"{_fmt_int(t['booked'])} booked for the period")
    text += "."
    if group.live_sports:
        text += (f" Live sports added {_fmt_int(group.live_sports['impressions'])} impressions "
                 f"for the group.")
    return text


def _categories_block(slide, parts, group, sites, top):
    """Page categories: a table on the left, the same rows as bars on the
    right. Returns warnings."""
    rows, total = gr.page_categories(group, sites)
    if not rows:
        rws._drop(parts["right_header"], parts["chart"], parts["chart_label"])
        return None
    header = rws._clone_shape(slide, parts["left_header"], "CategoryHeader")
    rws._set_text(header, "TOP PAGE CATEGORIES, BY ATTRIBUTED PAGE VISITS")
    rws._geom(header, 0.5, top, 5.97)
    table = rws._clone_shape(slide, parts["table"], "CategoryTable")
    rws._geom(table, 0.5, top + 0.35, 5.97)
    return header, table, rows, total


def _fill_store(slide, group, store):
    campaigns = store.campaigns
    market = f" · {store.market}" if store.market else ""
    parts = rws._parts(slide)
    rws._set_text(parts["title"], store.name)
    figures = ((group.analyst or {}).get("by_store") or {}).get(store.store_id)
    vehicles = ""
    if group.analyst:
        vehicles = (f" · Viewed Vehicles Sold: {_fmt_sold(figures)}"
                    + (f" · Look-to-Book: {gr.look_to_book_text(figures)}"
                       if figures and gr.look_to_book_text(figures) else "")
                    if figures else f" · Viewed Vehicles Sold: {gr.NO_VALUE} (site not scanned)")
    rws._set_text(parts["subtitle"], f"Store detail{market}{vehicles}")
    rws._set_text(parts["left_header"], "CAMPAIGN RESULTS")
    rws._geom(parts["left_header"], 0.5, 2.1, 12.33)
    rws._geom(parts["table"], 0.5, 2.45, 12.33)
    rws._drop(parts["narrative"], parts["panel"])
    # The category table is cloned from the still-unfilled campaign table.
    top = 2.45 + 0.42 * (len(campaigns) + 1) + 0.3
    block = _categories_block(slide, parts, group, store.sites, top)
    any_rt = any(c.retargeting for c in campaigns)
    fields = ["name", "flight", "imps", "goal", "attr", "rate", "visitors"] + (
        ["clicks", "ctr"] if any_rt else [])
    headers = ["Campaign", "Flight", "Impressions", "Delivery vs. goal", "Attributed impressions",
               "Attributed rate", "Site visitors (households)"] + (
        ["Retargeting clicks", "Retargeting CTR"] if any_rt else [])
    rows = [{"name": c.label or "Streaming TV", "flight": _flight(c),
             "imps": _fmt_int(c.impressions), "goal": _fmt_goal(gr.pacing(c, group.as_of)),
             "attr": _fmt_int(c.attributed if c.rate is not None else None),
             "rate": _fmt_pct(c.rate),
             "visitors": _fmt_int(c.visitors_own if c.has_store_pixel else None),
             "clicks": _fmt_int((c.retargeting or {}).get("clicks")),
             "ctr": _fmt_pct((c.retargeting or {}).get("ctr"))} for c in campaigns]
    warnings = rws._fill_table(slide, parts["table"], headers, rows, fields)
    warnings += _draw_categories(slide, parts, block, top)
    notes = [gr.VISITORS_FOOTNOTE]
    if any(c.rate is None for c in campaigns):
        notes.insert(0, "A dash: the store's site pixel is not connected to that campaign.")
    ra._add_basis_footnote(slide, " ".join(notes))
    return warnings


def _draw_categories(slide, parts, block, top):
    if not block:
        return []
    _header, table, rows, _total = block
    warnings = rws._fill_table(
        slide, table, ["Page category", "Page visits", "Share of visits"],
        [{"c": r["category"], "v": _fmt_int(r["visits"]), "s": _fmt_pct(r["share"], 0)}
         for r in rows], ["c", "v", "s"])
    rws._set_text(parts["right_header"], "WHERE VISITORS WENT")
    rws._geom(parts["right_header"], 6.87, top, 5.97)
    height = max(1.6, 6.85 - (top + 0.35))
    png = report_charts.render_bar_chart(
        [r["category"] for r in rows], [r["visits"] for r in rows],
        Emu(int(5.97 * INCH)), Emu(int(height * INCH)),
        value_labels=[_fmt_int(r["visits"]) for r in rows])
    rws._drop(parts["chart"], parts["chart_label"])
    rws._picture(slide, png, 6.87, top + 0.35, 5.97, height)
    return warnings


def _fill_group_site(slide, group):
    t = group.totals
    parts = rws._parts(slide)
    name = ", ".join(group.group_sites)
    rws._set_text(parts["title"], f"{group.name} group site")
    figures = (group.analyst or {}).get("group_site")
    rws._set_text(parts["subtitle"], f"{name}: the group's own site, not a store."
                  + (f" Viewed Vehicles Sold: {_fmt_sold(figures)}." if figures else ""))
    rws._set_text(parts["left_header"], "GROUP SITE RESULTS")
    rws._geom(parts["left_header"], 0.5, 2.1, 12.33)
    rws._geom(parts["table"], 0.5, 2.45, 12.33)
    rws._drop(parts["narrative"], parts["panel"])
    top = 2.45 + 0.42 * 2 + 0.3
    block = _categories_block(slide, parts, group, group.group_sites, top)
    warnings = rws._fill_table(
        slide, parts["table"],
        ["Site", "Attributed page visits", "Attributed impressions (all campaigns)"],
        [{"s": name, "v": _fmt_int(t["group_site_visits"]),
          "a": _fmt_int(t["attributed_central"])}], ["s", "v", "a"])
    warnings += _draw_categories(slide, parts, block, top)
    ra._add_basis_footnote(slide, "Attributed impressions count ads followed by a visit to the "
                                  "group site, from every store's campaign.")
    return warnings


# ---------------------------------------------------------------------------
def build_group_deck(template_path, group, attribution, delivery, output_path, *,
                     report_title=None, whats_next=None):
    """Write the group report deck. Returns warnings (layout notes for the
    console, never for the rep)."""
    prs = Presentation(template_path)
    keys = ra._slide_by_key(prs)
    missing = [k for k in ("report:recap", "report:highlights", "report:takeaways",
                           rws.SOURCE_KEY) if k not in keys]
    if missing:
        raise ra.MissingTokenError(f"the report template has no {', '.join(missing)} slide")
    warnings = []
    rows = gr.scoreboard_rows(group)
    pages = gr.scoreboard_pages(rows)
    # Clones first, while every source slide is still unfilled.
    scoreboards = [rws.clone_for(prs, keys, SCOREBOARD_KEY) for _ in pages]
    highlights = assembly.duplicate_slide(prs, prs.slides[keys["report:takeaways"]])
    highlights.notes_slide.notes_text_frame.text = f"key: {HIGHLIGHTS_KEY}"
    store_slides = [(store, rws.clone_for(prs, keys, STORE_KEY)) for store in group.stores]
    group_site = rws.clone_for(prs, keys, STORE_KEY) if group.group_sites else None

    title = report_title or "Group Report"
    _fill_cover(prs.slides[keys["report:recap"]], group, title, attribution, delivery)
    _fill_summary(prs.slides[keys["report:highlights"]], group, attribution, delivery)
    for i, (slide, page_rows) in enumerate(zip(scoreboards, pages)):
        last = i == len(pages) - 1
        warnings += _fill_scoreboard(slide, group, page_rows, i + 1, len(pages),
                                     _total_row(group) if last else None)
    _fill_highlights(highlights, group)
    keep = set(KEEP)
    if delivery is not None and "report:delivery_recap" in keys:
        warnings += ra._fill_delivery_recap(prs.slides[keys["report:delivery_recap"]], delivery,
                                            narrative_override=delivery_narrative(group, delivery))
    else:
        keep.discard("report:delivery_recap")
    _fill_takeaways(prs.slides[keys["report:takeaways"]], group, whats_next)
    for store, slide in store_slides:
        warnings += _fill_store(slide, group, store)
    if group_site is not None:
        warnings += _fill_group_site(group_site, group)

    ours = {SCOREBOARD_KEY, HIGHLIGHTS_KEY, STORE_KEY}
    for index in sorted((i for i, s in enumerate(prs.slides)
                         if slide_map.notes_key(s) not in keep | ours), reverse=True):
        assembly.delete_slide(prs, index)

    # Order: cover, summary, scoreboard, highlights, delivery, takeaways,
    # appendix. The clones were appended in scoreboard / highlights / store
    # order; the template's own slides are already in theirs.
    lst = prs.slides._sldIdLst
    entries = list(lst)
    by_key = {}
    for slide, entry in zip(prs.slides, entries):
        by_key.setdefault(slide_map.notes_key(slide), []).append(entry)
    ordered = [e for key in ("report:recap", "report:highlights", SCOREBOARD_KEY, HIGHLIGHTS_KEY,
                             "report:delivery_recap", "report:takeaways", STORE_KEY)
               for e in by_key.get(key, [])]
    for entry in entries:
        lst.remove(entry)
    for entry in ordered:
        lst.append(entry)
    ra.sweep_em_dashes(prs)
    prs.save(output_path)
    return [w for w in warnings if w]
