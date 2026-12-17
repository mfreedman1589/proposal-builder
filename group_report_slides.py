"""The group report deck (group_report.py's `Group`, drawn).

Built from the active report template with no template change: the cover,
delivery recap and takeaways are the template's own slides; every other
slide is a clone of the breakdown slide (as the wrap-up slides are,
report_wrapup_slides.py) cleared to its title and subtitle and drawn on.

    1  cover                                report:recap
    2  group summary                        report:group_summary
       momentum                             report:group_momentum     an account, 3+ months on air
    3  group summary: shoppers & vehicles   report:group_shoppers
    4  store scoreboard (1..n)              report:group_scoreboard   one row per store
    5  how the stores compare               report:group_compare
       service                              report:group_service      stores in one account
    6  where the campaign is working        report:group_zip_map      with ZIP data
       where visitors came from             report:zip_analysis       stores in one account
       response timing and source           report:response_profile   stores in one account
    7  live sports                          report:group_sports       with a live sports block
    8  delivery recap                       report:delivery_recap     with a delivery export
       video retargeting                    report:group_retargeting  an account's retargeting
    9  takeaways and what's next            report:takeaways
       dynamic video ads (optional)         the proposal master's own slide
   10  a page per store                     report:group_store
   11  the group's own site                 report:group_site

Every figure and sentence comes from group_story.py; the store takeaways may
be the drafted ones the caller passes (group_takeaways.py), each already
checked against its store's facts.
"""
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu, Pt

import account_service
import account_stores
import assembly
import group_report as gr
import group_report_charts
import group_story as gs
import group_zip_map
import polk_zip_sales
import report_assembly as ra
import report_wrapup as rw
import report_wrapup_slides as rws
import service_pages
import slide_map
import vehicle_models

INCH = 914400
KEEP = ("report:recap", "report:delivery_recap", "report:takeaways")
SUMMARY_KEY = "report:group_summary"
MOMENTUM_KEY = "report:group_momentum"
SHOPPERS_KEY = "report:group_shoppers"
SCOREBOARD_KEY = "report:group_scoreboard"
COMPARE_KEY = "report:group_compare"
SERVICE_KEY = "report:group_service"
RETARGETING_KEY = "report:group_retargeting"
ZIP_MAP_KEY = "report:group_zip_map"
SPORTS_KEY = "report:group_sports"
STORE_KEY = "report:group_store"
STORE_ZIP_KEY = "report:group_store_zips"
SITE_KEY = "report:group_site"
# An account is one advertiser on one pixel, so the standard report's ZIP
# slide and response-profile slide apply to it as they are (2026-12-17).
ACCOUNT_ZIP_KEY, ACCOUNT_RESPONSE_KEY = "report:zip_analysis", "report:response_profile"
ORDER = ("report:recap", SUMMARY_KEY, MOMENTUM_KEY, SHOPPERS_KEY, SCOREBOARD_KEY, COMPARE_KEY, SERVICE_KEY,
         ZIP_MAP_KEY, ACCOUNT_ZIP_KEY, ACCOUNT_RESPONSE_KEY, SPORTS_KEY, "report:delivery_recap",
         RETARGETING_KEY,
         "report:takeaways", STORE_KEY, SITE_KEY)
GREY = RGBColor(0x6B, 0x72, 0x80)
FOOTNOTE_PT = 7
MIN_PT = 9


def _fmt_int(n):
    return f"{int(round(n)):,}" if n is not None else gr.NO_VALUE


def _fmt_pct(fraction, decimals=2):
    return f"{fraction * 100:.{decimals}f}%" if fraction is not None else gr.NO_VALUE


def _fmt_sold(figures):
    return f"{figures['sold']:,} of {figures['viewed']:,}" if figures else gr.NO_VALUE


def period_label(group):
    start, end = group.period
    if not (start and end):
        return ""
    return ra._date_range_label(start, end)


def month_label(group):
    start, end = group.period
    if start and end and (start.year, start.month) == (end.year, end.month):
        return end.strftime("%B %Y")
    return period_label(group)


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------
def _blank(slide, title, subtitle):
    """A cloned breakdown slide cleared to its title and subtitle. Returns
    the slide's still-unfilled table, the prototype every table on the slide
    is cloned from (dropped by `_done`)."""
    parts = rws._parts(slide)
    rws._set_text(parts["title"], title)
    rws._set_text(parts["subtitle"], rw.no_em_dashes(subtitle))
    rws._drop(parts["left_header"], parts["right_header"], parts["chart"], parts["chart_label"],
              parts["narrative"], parts["panel"])
    return parts["table"]


def _done(proto):
    rws._drop(proto)


def _header(slide, text, left, top, width):
    return rws._text(slide, "Header", left, top, width, 0.26, text.upper(), 11, bold=True,
                     color=rws.NAVY)


def _panel(slide, left, top, width, height):
    box = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Emu(int(left * INCH)),
                                 Emu(int(top * INCH)), Emu(int(width * INCH)),
                                 Emu(int(height * INCH)))
    box.adjustments[0] = 0.05
    box.fill.solid()
    box.fill.fore_color.rgb = rws.CARD_FILL
    box.line.fill.background()
    box.shadow.inherit = False
    box.name = "Panel"
    return box


def _tiles(slide, tiles, top=2.08, height=0.92, limit=5):
    """A row of up to five tiles across the slide (six where the caller asks):
    a value over its label."""
    tiles = [t for t in tiles if t][:limit]
    if not tiles:
        return
    gap = 0.19
    width = (12.33 - gap * (len(tiles) - 1)) / len(tiles)
    for i, (value, label) in enumerate(tiles):
        left = 0.5 + i * (width + gap)
        _panel(slide, left, top, width, height)
        size = 20 if len(value) <= 11 else 18 if len(value) <= 15 else 14 if len(value) <= 22 else 11
        size = min(size, 20 if width >= 2.2 else 18)
        box = rws._text(slide, "TileValue", left + 0.1, top + 0.08, width - 0.2, 0.5, value, size,
                        bold=True, color=rws.NAVY, anchor=MSO_ANCHOR.MIDDLE)
        box.text_frame.paragraphs[0].alignment = PP_ALIGN.CENTER
        box.text_frame.word_wrap = False
        sub = rws._text(slide, "TileLabel", left + 0.1, top + 0.6, width - 0.2, 0.27, label, 9.5,
                        color=rws.BODY)
        sub.text_frame.paragraphs[0].alignment = PP_ALIGN.CENTER


def _lines_height(lines, width, pt, space=6):
    """The height in inches a `_lines` box needs at `pt`."""
    total = 0
    for line in lines:
        text = line if isinstance(line, str) else f"{line[0]} {line[1]}"
        total += rws._text_height(text, width, pt) + space / 72
    return total


def _lines(slide, left, top, width, height, lines, size=11.5, name="Lines", space=6):
    """A text box of (head, detail) paragraphs: the head bold, the detail
    plain; or plain strings. Type steps down to fit, never under 9pt."""
    box = slide.shapes.add_textbox(Emu(int(left * INCH)), Emu(int(top * INCH)),
                                   Emu(int(width * INCH)), Emu(int(height * INCH)))
    box.name = name
    frame = box.text_frame
    frame.word_wrap = True
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0

    def needed(pt):
        total = 0
        for line in lines:
            text = line if isinstance(line, str) else f"{line[0]} {line[1]}"
            total += rws._text_height(text, width, pt) + space / 72
        return total

    pt = size
    while needed(pt) > height and pt > MIN_PT:
        pt -= 0.5
    for i, line in enumerate(lines):
        para = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
        para.space_after = Pt(space)
        pieces = [(line, False)] if isinstance(line, str) else [(line[0] + " ", True),
                                                                 (line[1], False)]
        for text, bold in pieces:
            if not text.strip():
                continue
            run = para.add_run()
            run.text = rw.no_em_dashes(text)
            run.font.name, run.font.size, run.font.bold = rws.FONT, Pt(pt), bold
            run.font.color.rgb = rws.NAVY if bold else rws.BODY
    return box


def _footnote(slide, text):
    """The logo row's footnote: 7pt, right of the logos, up to two lines."""
    box = slide.shapes.add_textbox(Emu(int(2.75 * INCH)), Emu(int(6.93 * INCH)),
                                   Emu(int(10.08 * INCH)), Emu(int(0.30 * INCH)))
    box.name = "ImpressionBasisNote"
    frame = box.text_frame
    frame.word_wrap = True
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    frame.vertical_anchor = MSO_ANCHOR.BOTTOM
    para = frame.paragraphs[0]
    para.alignment = PP_ALIGN.RIGHT
    run = para.add_run()
    run.text = rw.no_em_dashes(text)
    run.font.name, run.font.size = rws.FONT, Pt(FOOTNOTE_PT)
    run.font.color.rgb = GREY
    return box


def _table(slide, proto, name, left, top, width, headers, rows, widths=None, bold_last=0,
           bold_cells=(), pt=10, row_h=0.3, left_cols=(0,)):
    """A table cloned from the slide's prototype. `rows` are lists of cell
    text; `widths` are column fractions; the last `bold_last` rows and each
    (row, column) in `bold_cells` are bold; `left_cols` are left-aligned
    (the rest are figures, right-aligned). Every cell is set in the report's
    face at `pt` and every row at `row_h` inches. Returns warnings."""
    if not rows:
        return []
    table_shape = rws._clone_shape(slide, proto, name)
    rws._geom(table_shape, left, top, width)
    fields = [f"c{i}" for i in range(len(headers))]
    data = [dict(zip(fields, [str(cell) for cell in row])) for row in rows]
    warnings = rws._fill_table(slide, table_shape, headers, data, fields)
    table = table_shape.table
    if widths:
        span = int(table_shape.width)
        total = sum(widths)
        for column, fraction in zip(table.columns, widths):
            column.width = Emu(int(span * fraction / total))
    n = len(table.rows)

    def bold(cell):
        for para in cell.text_frame.paragraphs:
            for run in para.runs:
                run.font.bold = True

    for r in range(max(1, n - bold_last), n):
        for cell in table.rows[r].cells:
            bold(cell)
    for r, c in bold_cells:
        if r + 1 < n and c < len(table.columns):
            bold(table.rows[r + 1].cells[c])
    for r in range(n):
        table.rows[r].height = Emu(int((row_h if r else max(row_h, 0.3)) * INCH))
        for c, cell in enumerate(table.rows[r].cells):
            cell.margin_top = cell.margin_bottom = Emu(int(0.03 * INCH))
            cell.margin_left = cell.margin_right = Emu(int(0.07 * INCH))
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            for para in cell.text_frame.paragraphs:
                para.alignment = PP_ALIGN.LEFT if c in left_cols else PP_ALIGN.RIGHT
                for run in para.runs:
                    run.font.name, run.font.size = rws.FONT, Pt(pt)
    # The fill's own fit pass judges a table against the whole slide; these
    # tables are placed and sized here, so its note does not apply.
    return [w for w in warnings if w and "more than the slide can hold" not in w]


def _band(slide, text, top=6.3, height=0.56, label=None, size=11):
    """The full-width sentence band above the logo row."""
    if not text:
        return
    _panel(slide, 0.5, top, 12.33, height)
    left = 0.75
    if label:
        rws._text(slide, "BandLabel", 0.72, top, 1.2, height, label.upper(), 10, bold=True,
                  color=rws.NAVY, anchor=MSO_ANCHOR.MIDDLE)
        left = 1.9
    rws._text(slide, "Band", left, top + 0.04, 12.6 - left, height - 0.08, text, size,
              anchor=MSO_ANCHOR.MIDDLE, fit=True)


# ---------------------------------------------------------------------------
# Slides
# ---------------------------------------------------------------------------
def _fill_cover(slide, group, report_title, attribution, delivery, extras):
    t = group.totals
    c = gs.counts(group)
    overview = [(account_stores.line_words(group) if group.account
                 else f"{c['stores']} stores, {c['campaigns']} streaming TV campaigns"),
                gs.products_line(group),
                f"{_fmt_int(t['impressions'])} streaming TV impressions delivered"]
    middle = (["store comparison"] if extras.get("compare", True) else []) + (["ZIP map"] if extras.get("zip_map") else []) + (
        ["live sports"] if extras.get("sports") else []) + (["delivery"] if delivery else [])
    in_report = ["Campaign summary and store scorecard" if group.account
                 else "Group summary and store scoreboard",
                 (gs._join(middle)[:1].upper() + gs._join(middle)[1:]),
                 "Takeaways and next steps", "A page for each store"]
    ra._fill_tokens(slide, {"CLIENT_NAME": group.name, "REPORT_TITLE": report_title,
                            "REPORT_PERIOD_LABEL": month_label(group),
                            "FLIGHT_LABEL": f"{c['stores']} stores"})
    marker = rws._by_text(slide, "CAMPAIGN RECAP")
    rws._set_text(marker, "CAMPAIGN REPORT" if group.account else "GROUP REPORT")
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


def _products_words(group):
    words = ["streaming TV"]
    if any(c.retargeting for c in group.campaigns):
        words.append("video retargeting")
    if group.live_sports:
        words.append("live sports")
    return gs._join(words)


def _fill_summary(slide, group, delivery):
    proto = _blank(slide, "Campaign Summary" if group.account else "Group Summary",
                   f"{month_label(group)}: {_products_words(group)} across "
                   f"{len(group.stores)} stores")
    _tiles(slide, gs.summary_tiles(group))
    boxes = ((0.5, "What ran", gs.what_ran(group, delivery)),
             (6.82, "What it did", gs.what_it_did(group, delivery)))
    # Both boxes are as tall as the longer one's text needs, never taller.
    size, space = 11.5, 6
    text_h = max(_lines_height(lines, 5.5, size, space) for _l, _h, lines in boxes)
    text_h = min(2.65, text_h + 0.05)
    for left, head, lines in boxes:
        _panel(slide, left, 3.25, 6.01, 0.55 + text_h + 0.12)
        _header(slide, head, left + 0.25, 3.42, 5.5)
        _lines(slide, left + 0.25, 3.80, 5.5, text_h, lines, size=size, space=space)
    notes = ["Households are counted once across the stores." if group.account
             else "Households are counted once across the group."]
    if gs.vehicles(group):
        notes.append(gs.sold_footnote(group))
    if group.account:
        notes.append(account_stores.modeled_note(group))
    _footnote(slide, " ".join(n for n in notes if n))
    _done(proto)
    return []


def _fill_momentum(slide, group, facts):
    """An account's campaign to date, month by month: a bar a month with the
    off-air months bracketed, and the latest three months against the
    months before them."""
    proto = _blank(slide, "Momentum", f"The attributed rate by month, {period_label(group)}")
    tiles = [(_fmt_pct(facts["rate"]), "Attributed rate, campaign to date")]
    for words, rate in facts["spans"] or ():
        tiles.append((_fmt_pct(rate), words))
    _tiles(slide, tiles)
    png = group_report_charts.render_month_bars(facts["months"], int(12.33 * INCH),
                                                int(2.75 * INCH))
    if png:
        _header(slide, "Attributed rate by month", 0.5, 3.22, 8.0)
        rws._picture(slide, png, 0.5, 3.5, 12.33, 2.75)
    _band(slide, facts["sentence"], top=6.35, height=0.5)
    notes = ["Attributed rate: the share of ads followed by a visit to one of the stores' "
             "sites."]
    if facts["off_air"]:
        notes.append("Off air: months with no impressions.")
    if facts["modeled"]:
        notes.append("Lighter bars: " + account_stores.modeled_note(group))
    _footnote(slide, " ".join(notes))
    _done(proto)
    return []


def _model_rows(rows, value_keys):
    names = vehicle_models.drop_shared_make([r["model"] for r in rows])
    return [[name] + [_fmt_int(r[k]) if r.get(k) is not None else gr.NO_VALUE for k in value_keys]
            for name, r in zip(names, rows)]


def _fill_shoppers(slide, group):
    s = gs.shoppers(group)
    proto = _blank(slide, ("Shoppers and Vehicles" if group.account
                           else "Group Summary: Shoppers and Vehicles"),
                   f"What the campaign audience did on the {s['stores']} store sites, and what "
                   f"happened to the vehicles they viewed")
    v = s["vehicles"]
    tiles = []
    if v:
        tiles.append((_fmt_sold(v),
                      f"Viewed vehicles sold ({v['sold'] / v['viewed'] * 100:.0f}%)"))
        if gs.new_used_text(v):
            tiles.append((gs.new_used_text(v), "Share of viewed vehicles sold"))
    tiles += [(_fmt_int(s["new_views"]), "New vehicle page views"),
              (_fmt_int(s["used_views"]), "Used vehicle page views"),
              (_fmt_int(s["service_views"]), "Service and parts page views"
               + (f", {_fmt_int(s['service']['scheduling'])} scheduling"
                  if s["service"]["scheduling"] else ""))]
    _tiles(slide, tiles)
    warnings = []
    _header(slide, "Where visitors went, all store sites", 0.5, 3.22, 4.4)
    rows = [[r["label"], _fmt_int(r["views"]), _fmt_pct(r["share"], 0)] for r in s["page_rows"]]
    rows.append(["All store-site page views", _fmt_int(s["total_views"]), "100%"])
    warnings += _table(slide, proto, "PageTypes", 0.5, 3.52, 4.2, ["Page type", "Page views", "Share"],
                       rows, (2.5, 1.0, 0.7), bold_last=1)
    _header(slide, "Most-viewed models", 4.95, 3.22, 3.9)
    warnings += _table(slide, proto, "ViewedModels", 4.95, 3.52, 3.7, ["Model", "Page views"],
                       [[r["model"], _fmt_int(r["views"])] for r in s["viewed_models"]],
                       (2.6, 1.1))
    if s["sold_models"]:
        _header(slide, "Top models sold", 8.9, 3.22, 3.9)
        warnings += _table(slide, proto, "SoldModels", 8.9, 3.52, 3.93, ["Model", "Viewed", "Sold"],
                           [[r["model"], _fmt_int(r["viewed"]), _fmt_int(r["sold"])]
                            for r in s["sold_models"]], (2.33, 0.8, 0.8))
    _band(slide, s["sentence"])
    note = "Store sites only" + (f"; {group.group_sites[0]} has its own page. "
                                 if group.group_sites else ". ")
    _footnote(slide, note + (gs.sold_footnote(group, "the audience viewed") if v else ""))
    _done(proto)
    return warnings


def _fill_scoreboard(slide, group, board, rows, page, pages, last):
    title = "Store Scoreboard" + (f" ({page} of {pages})" if pages > 1 else "")
    proto = _blank(slide, title,
                   "Every store, ranked by attributed rate and compared with the group median")
    med = board["median"]
    vehicles = bool(group.analyst)
    headers = (["Store", "Impressions", "Attributed rate", "vs. median", "Site visitors",
                "Visitor rate"] + (["Viewed vehicles sold", "% sold"] if vehicles else [])
               + ["Standout"])
    widths = [2.35, 0.9, 0.82, 0.62, 0.72, 0.72] + ([1.0, 0.52] if vehicles else []) + [
        3.7 if vehicles else 5.2]
    table_rows, bold = [], []

    def at_or_above(value, key):
        return value is not None and med[key] is not None and value >= med[key]

    for i, r in enumerate(rows):
        row = [r["name"], _fmt_int(r["impressions"]), _fmt_pct(r["rate"]),
               (f"{r['rate'] / med['rate']:.1f}x" if r["rate"] is not None and med["rate"]
                else gr.NO_VALUE),
               _fmt_int(r["visitors"]), _fmt_pct(r["visitor_rate"])]
        if at_or_above(r["rate"], "rate"):
            bold += [(i, 2), (i, 3)]
        if at_or_above(r["visitor_rate"], "visitor_rate"):
            bold.append((i, 5))
        if vehicles:
            row += [_fmt_sold(r["vehicles"]), _fmt_pct(r["sold_pct"], 0)]
            if at_or_above(r["sold_pct"], "sold_pct"):
                bold.append((i, 7))
        row.append(board["standouts"].get(r["store"].store_id, ""))
        table_rows.append(row)
    closing = 0
    if last:
        t = board["total"]
        median_row = ["Group median", "", _fmt_pct(med["rate"]), "1.0x", "",
                      _fmt_pct(med["visitor_rate"])]
        total_row = ["Group total", _fmt_int(t["impressions"]), _fmt_pct(t["rate"]), "",
                     _fmt_int(t["visitors"]), _fmt_pct(t["visitor_rate"])]
        if vehicles:
            median_row += ["", _fmt_pct(med["sold_pct"], 0)]
            total_row += [_fmt_sold(t["vehicles"]), _fmt_pct(t["sold_pct"], 0)]
        table_rows += [median_row + [""], total_row + [""]]
        closing = 2
    row_h = min(0.3, (6.78 - 2.08 - 0.36) / max(1, len(table_rows)))
    warnings = _table(slide, proto, "Scoreboard", 0.5, 2.08, 12.33, headers, table_rows, widths,
                      bold_last=closing, bold_cells=bold, pt=9 if row_h < 0.26 else 10,
                      row_h=row_h, left_cols=(0, len(headers) - 1))
    sites = f" or {group.group_sites[0]}" if group.group_sites else ""
    notes = ["Bold marks a figure at or above the group median.",
             f"Attributed rate: share of ads followed by a visit to the store's site{sites}.",
             "Site visitors: households that visited the store's own site; a household that "
             "visited more than one store is counted at each."]
    if vehicles:
        notes.append("Viewed vehicles sold: inventory the audience viewed that has since moved, "
                     "not sales credited to the campaign; a vehicle viewed at two stores is "
                     "counted at each.")
    _footnote(slide, " ".join(notes))
    _done(proto)
    return warnings


def account_scorecard(group):
    """The Store Scorecard's rows for stores inside one account: each
    store's site response (page views by type, most-viewed model, viewed
    vehicles sold), largest site first, then the stores together. A store's
    impressions and rate are its line's: shown per store only when the
    stores are on different lines."""
    rows = []
    for row in gs.store_rows(group):
        store = row["store"]
        views = gs._category_views(group, store.sites)
        top = gs.top_viewed_models(group, store.sites, limit=1)
        rate = group.account["rates"].get(store.store_id) or {}
        rows.append({**row, "page_views": sum(views.values()), "new_views": views.get("New VDP", 0),
                     "used_views": views.get("Used VDP", 0),
                     "service_views": views.get("Service", 0),
                     "top_model": top[0]["model"] if top else "",
                     "mark": {"shared": " *", "audience": " †"}.get(rate.get("basis"), "")})
    rows.sort(key=lambda r: (-r["page_views"], r["name"]))
    return rows


def _fill_account_scorecard(slide, group, board):
    one_line = account_stores.all_on_one_line(group)
    rows = account_scorecard(group)
    t = group.totals
    subtitle = ("Each store's site, and what the campaign audience viewed on it" if one_line
                else "Each store's campaign, the response to it and what shoppers viewed on "
                     "its site")
    proto = _blank(slide, "Store Scorecard", subtitle)
    vehicles = bool(group.analyst)
    headers = ["Store"] + ([] if one_line else ["Impressions", "Attributed rate"]) + [
        "Site page views", "New vehicle page views", "Used vehicle page views",
        "Service page views"] + (["Viewed vehicles sold", "% sold"] if vehicles else []) + [
        "Most-viewed model"]
    widths = [2.6] + ([] if one_line else [1.0, 0.95]) + [0.95, 1.05, 1.05, 0.95] + (
        [1.15, 0.6] if vehicles else []) + [2.2]
    table_rows = []
    for r in rows:
        row = [r["name"]]
        if not one_line:
            row += [_fmt_int(r["impressions"]), _fmt_pct(r["rate"]) + r["mark"]]
        row += [_fmt_int(r["page_views"]), _fmt_int(r["new_views"]), _fmt_int(r["used_views"]),
                _fmt_int(r["service_views"])]
        if vehicles:
            row += [_fmt_sold(r["vehicles"]), _fmt_pct(r["sold_pct"], 0)]
        table_rows.append(row + [r["top_model"]])
    figures = gs.vehicles(group)
    total = [f"All {gs._number_word(len(rows))} stores" if len(rows) > 1 else "Total"]
    if not one_line:
        st = group.account["stores_total"]
        total += [_fmt_int(st["impressions"]), _fmt_pct(st["rate"])]
    total += [_fmt_int(sum(r[k] for r in rows)) for k in ("page_views", "new_views",
                                                         "used_views", "service_views")]
    if vehicles:
        total += [_fmt_sold(figures), _fmt_pct(gs._sold_pct(figures), 0)]
    table_rows.append(total + [""])
    warnings = _table(slide, proto, "Scoreboard", 0.5, 2.08, 12.33, headers, table_rows, widths,
                      bold_last=1, left_cols=(0, len(headers) - 1))
    y = 2.08 + 0.3 * (len(table_rows) + 1) + 0.25
    if one_line:
        line = (f"{account_stores.line_words(group)}: {_fmt_int(t['impressions'])} impressions "
                f"and a {_fmt_pct(t['rate'])} attributed rate for the stores together. The "
                f"stores share the line, so the rate is reported once and not by store.")
        _band(slide, line, top=y, height=0.6, label="Campaign")
        y += 0.78
    # Page views by store: one stacked bar a store, service in green.
    height = min(0.36 * len(rows) + 0.4, 6.6 - (y + 0.3))
    if height >= 1.1:
        png = group_report_charts.render_page_view_bars(
            rows, int(8.6 * INCH), int(height * INCH))
        if png:
            _header(slide, "Page views by store", 0.5, y, 6.0)
            rws._picture(slide, png, 0.5, y + 0.3, 8.6, height)
    notes = ["Page views count each household once per page."]
    notes += [n.lstrip("*† ") if one_line else n for n in account_stores.rate_footnotes(group)
              if not one_line]
    notes.append(account_stores.modeled_note(group))
    notes = [n for n in notes if n]
    if vehicles:
        notes.append("Viewed vehicles sold: inventory the audience viewed that has since moved, "
                     "not sales credited to the campaign; a vehicle viewed at two stores is "
                     "counted at each.")
        if figures and sum((r["vehicles"] or {}).get("viewed", 0) for r in rows) > figures["viewed"]:
            notes.append("The stores together count each vehicle once.")
    _footnote(slide, " ".join(notes))
    _done(proto)
    return warnings


def _fill_compare(slide, group, board):
    rows = board["rows"]
    proto = _blank(slide, "How the Stores Compare", gs.compare_headline(rows))
    _header(slide, "Attributed rate by store", 0.5, 2.08, 6.6)
    rated = [r for r in rows if r["rate"] is not None]
    png, shortened = group_report_charts.render_store_bars(
        [r["name"] for r in rated], [r["rate"] for r in rated], board["median"]["rate"],
        Emu(int(6.6 * INCH)), Emu(int(4.4 * INCH)))
    rws._picture(slide, png, 0.5, 2.36, 6.6, 4.4)
    items = gs.findings(group, rows)
    height = 1.12
    for i, (head, detail) in enumerate(items):
        top = 2.08 + i * (height + 0.1)
        _panel(slide, 7.4, top, 5.43, height)
        rws._text(slide, "FindingHead", 7.65, top + 0.1, 5.05, 0.24, head, 11, bold=True,
                  color=rws.NAVY)
        rws._text(slide, "Finding", 7.65, top + 0.36, 5.05, height - 0.44, detail, 10.5, fit=True)
    if len(shortened) == 1:
        _footnote(slide, f"The bar for {shortened[0]} is shortened to fit; its label shows the "
                         f"full rate.")
    elif shortened:
        _footnote(slide, f"The bars for {gs._join(shortened)} are shortened to fit; their "
                         f"labels show the full rate.")
    _done(proto)
    return []


def _fill_service(slide, group, facts):
    """Service for stores inside one account: service and parts page views
    by kind and by store and, with a service spot ticked, the spot's own
    figures beside the spots that ran over the same period."""
    total, rows, spot = facts["total"], facts["rows"], facts["spot"]
    stores = gs._number_word(len(rows))
    latest = facts["latest_label"] if any(r["latest"] is not None for r in rows) else ""
    headers = ["Store", "Service and parts", "Scheduling", "Service center", "Specials", "Parts"]
    table_rows = [[r["name"], _fmt_int(r["total"])] + [_fmt_int(r[k]) for k, _l in facts["kinds"]]
                  + ([_fmt_int(r["latest"] or 0)] if latest else []) for r in rows]
    table_rows.append([f"All {stores} stores", _fmt_int(total["total"])]
                      + [_fmt_int(total[k]) for k, _l in facts["kinds"]]
                      + ([_fmt_int(sum(r["latest"] or 0 for r in rows))] if latest else []))
    if latest:
        headers.append(f"In {latest}")
    page_note = (f"Service page views cover {period_label(group)} and count each household "
                 f"once per page.")
    if not spot:
        proto = _blank(slide, "Service", f"What the campaign audience viewed on the {stores} "
                                         f"stores' service and parts pages")
        _tiles(slide, [(_fmt_int(total["total"]), "Service and parts page views")]
               + [(_fmt_int(total[k]), service_pages.TILE_LABELS[k])
                  for k, _label in facts["kinds"] if total[k]])
        _header(slide, "Service page views by store", 0.5, 3.22, 12.0)
        widths = (4.33, 1.8, 1.55, 1.75, 1.45, 1.45)
        if latest:
            widths = (3.63, 1.7, 1.45, 1.65, 1.3, 1.2, 1.4)
        warnings = _table(slide, proto, "ServiceByStore", 0.5, 3.52, 12.33, headers, table_rows,
                          widths, bold_last=1)
        if facts["sentence"]:
            _band(slide, facts["sentence"])
        _footnote(slide, page_note + " Scheduling pages are the sites' service appointment "
                                     "pages.")
        _done(proto)
        return warnings
    when = account_service.spot_dates(spot)
    rt = spot["retargeting"]
    proto = _blank(slide, "Service",
                   "The service spot" + (f", on air {'in ' + when if ' to ' not in when else when}"
                                         if when else "")
                   + (", on TV and in retargeting" if rt else ""))
    tiles = [(_fmt_int(spot["impressions"]), "Service spot impressions"),
             (_fmt_pct(spot["rate"]), "Service spot attributed rate")]
    if rt:
        tiles.append((_fmt_pct(rt["ctr"]), "Service spot retargeting click rate"))
    tiles += [(_fmt_int(total["total"]), "Service and parts page views"),
              (_fmt_int(total["scheduling"]), "Views of service scheduling pages")]
    _tiles(slide, tiles)
    _header(slide, "Service page views by store", 0.5, 3.22, 7.6)
    widths = (2.5, 1.15, 1.05, 1.15, 0.95, 0.8) + ((1.1,) if latest else ())
    scale = 7.9 / sum(widths)
    warnings = _table(slide, proto, "ServiceByStore", 0.5, 3.52, 7.9, headers, table_rows,
                      tuple(w * scale for w in widths), bold_last=1, pt=9.5)
    y = 3.22
    period = spot["compare_period"] or when
    tv_rows = spot["compare"] or [{"label": account_service.SERVICE_LABEL,
                                   "impressions": spot["impressions"], "rate": spot["rate"]}]
    _header(slide, "Streaming TV" + (f" in {period}" if period and " to " not in period
                                     else f", {period}" if period else ""), 8.65, y, 4.2)
    warnings += _table(slide, proto, "SpotTv", 8.65, y + 0.3, 4.18,
                       ["Spot", "Impressions", "Attributed rate"],
                       [[r["label"], _fmt_int(r["impressions"]), _fmt_pct(r["rate"])]
                        for r in tv_rows], (1.9, 1.14, 1.14), pt=9.5)
    if rt:
        y += 0.3 * (len(tv_rows) + 1) + 0.5
        rt_rows = rt["compare"] or [{"label": account_service.SERVICE_LABEL, **rt}]
        _header(slide, "Video retargeting" + (", launched together" if rt["compare"] else ""),
                8.65, y, 4.2)
        warnings += _table(slide, proto, "SpotRetargeting", 8.65, y + 0.3, 4.18,
                           ["Spot", "Impressions", "Click rate"],
                           [[r["label"], _fmt_int(r["impressions"]), _fmt_pct(r["ctr"])]
                            for r in rt_rows], (1.9, 1.14, 1.14), pt=9.5)
    _band(slide, account_service.spot_sentence(spot))
    _footnote(slide, (f"Service spot figures are for {when}. " if when else "") + page_note)
    _done(proto)
    return warnings


def _fill_retargeting(slide, group, facts):
    """An account's video retargeting: totals, the click rate by month and
    the spots."""
    since = f", from {gs._date(facts['start'])}" if facts["start"] else ""
    proto = _blank(slide, "Video Retargeting",
                   f"Ads that followed up online with households the TV campaign "
                   f"reached{since}")
    _tiles(slide, [(_fmt_int(facts["impressions"]), "Impressions"),
                   (_fmt_int(facts["clicks"]), "Clicks to the site"),
                   (_fmt_pct(facts["ctr"]), "Click rate")])
    warnings = []
    months = [{"month": m["month"], "rate": m["ctr"], "modeled": False} for m in facts["months"]]
    wide = not facts["creatives"]
    chart_w = 12.33 if wide else 6.9
    png = group_report_charts.render_month_bars(months, int(chart_w * INCH), int(2.6 * INCH),
                                                decimals=2)
    if png:
        _header(slide, "Click rate by month", 0.5, 3.22, 6.0)
        rws._picture(slide, png, 0.5, 3.55, chart_w, 2.6)
    if facts["creatives"]:
        _header(slide, "By spot", 7.75, 3.22, 5.0)
        warnings += _table(slide, proto, "RetargetingSpots", 7.75, 3.52, 5.08,
                           ["Spot", "Impressions", "Clicks", "Click rate"],
                           [[r["label"], _fmt_int(r["impressions"]), _fmt_int(r["clicks"]),
                             _fmt_pct(r["ctr"])] for r in facts["creatives"]],
                           (2.0, 1.2, 0.88, 1.0))
    _band(slide, facts["sentence"])
    _footnote(slide, "Click rate: clicks to the site for every 100 retargeting impressions.")
    _done(proto)
    return warnings


def _fill_sports(slide, group, facts):
    where = f" across the {facts['market']} market" if facts["market"] else ""
    names = gs._join([p["package"] if p["package"] in ("NFL", "NBA", "MLB", "NHL")
                      else p["package"].lower() for p in facts["packages"]])
    proto = _blank(slide, "Live Sports", f"{group.name} in live {names}{where}")
    att = facts.get("attribution")
    tiles = [(_fmt_int(facts["impressions"]), "Live sports impressions")]
    if facts["vcr"]:
        tiles.append((f"{facts['vcr'] * 100:.1f}%", "Watched to completion"))
    if att:
        tiles.append((_fmt_pct(att["rate"]), "Attributed rate"))
        tiles.append((_fmt_int(att["visitors"]),
                      f"Households visiting {att['site'] or 'the site'}"))
        if att["by_package"]:
            tiles.append(("  ·  ".join(f"{p['package'].split()[0]} {p['rate'] * 100:.1f}%"
                                       for p in att["by_package"][:2]),
                          "Attributed rate by sport"))
    else:
        # The sport alone: most impressions carry no game name, so a count of
        # games would be a count of the few rows that do.
        for p in facts["packages"][:3]:
            tiles.append((_fmt_int(p["impressions"]), p["package"]))
    _tiles(slide, tiles)
    warnings = []
    wide = not att
    chart_w = 7.0 if wide else 5.4
    net_left = 0.5 if wide else 6.2
    chart_left = 5.8 if wide else 0.5
    if facts["days"]:
        _header(slide, f"The {gs._number_word(len(facts['days']))} biggest game days",
                chart_left, 3.22, chart_w)
        png, _cut = group_report_charts.render_store_bars(
            [f"{d['day'].strftime('%a %b')} {d['day'].day}  {d['package']}" for d in facts["days"]],
            [d["impressions"] for d in facts["days"]], None,
            Emu(int(chart_w * INCH)), Emu(int(2.3 * INCH)),
            value_labels=[_fmt_int(d["impressions"]) for d in facts["days"]])
        rws._picture(slide, png, chart_left, 3.5, chart_w, 2.3)
    _header(slide, "Where the games aired", net_left, 3.22, 3.1)
    warnings += _table(slide, proto, "Networks", net_left, 3.52, 4.9 if wide else 3.0,
                       ["Network", "Impressions", "Share"],
                       [[n["network"], _fmt_int(n["impressions"]), _fmt_pct(n["share"], 0)]
                        for n in facts["networks"]], (1.3, 1.08, 0.62))
    sentences = []
    if att:
        _header(slide, "Where sports viewers went", 9.45, 3.22, 3.4)
        rows = [[r["label"], _fmt_int(r["views"]), _fmt_pct(r["share"], 0)]
                for r in att["page_rows"]]
        rows.append(["Total", _fmt_int(att["page_total"]), "100%"])
        warnings += _table(slide, proto, "SportsPages", 9.45, 3.52, 3.38,
                           [f"{att['site'] or 'Site'} page", "Page views", "Share"], rows,
                           (1.75, 0.95, 0.68), bold_last=1)
        text = (f"{_fmt_int(att['attributed'])} live sports ads were followed by a visit to "
                f"{att['site'] or 'the site'}, from {_fmt_int(att['visitors'])} households.")
        if att["week_share"]:
            text += f" {att['week_share'] * 100:.0f}% of visits came within a week of the ad."
        sentences.append(text)
    if facts["games"]:
        lead = (f"The {gs._number_word(len(facts['days']))} biggest game days carried "
                f"{facts['top_day_share'] * 100:.0f}% of the impressions. "
                if facts["days"] and facts["top_day_share"] else "")
        sentences.append(f"{lead}Games included {gs._join(facts['games'])}.")
    if len(sentences) == 1:
        _band(slide, sentences[0], top=5.95, height=0.7, size=10.5)
    elif sentences:
        _panel(slide, 0.5, 5.95, 12.33, 0.92)
        _lines(slide, 0.75, 6.03, 11.85, 0.8, sentences, size=10.5, space=3)
    _done(proto)
    return warnings


def _fill_zip_map(slide, group, facts):
    proto = _blank(slide, "Where the Campaign Is Working", facts["headline"])
    rws._picture(slide, facts["png"], 0.5, 2.0, 12.33, 3.9)
    if facts.get("legend_png"):
        rws._picture(slide, facts["legend_png"], 0.5, 5.95, 4.42, 0.26)
    _band(slide, facts.get("sentence") or "")
    _footnote(slide, facts["footnote"])
    _done(proto)
    return []


def _campaign_block(slide, proto, facts, left, top, width):
    """The store page's "Your campaign" block: a small table for a store
    with more than one campaign, then the labelled lines."""
    warnings = []
    many = bool(facts["campaigns"])
    _header(slide, "Your campaigns" if many else "Your campaign", left, 3.22, width)
    y = top
    if many:
        rows = [[c["label"], _fmt_int(c["impressions"]), _fmt_pct(c["rate"])]
                for c in facts["campaigns"]]
        warnings += _table(slide, proto, "Campaigns", left, y, width,
                           ["Campaign", "Impressions", "Attr. rate"], rows, (1.5, 1.05, 0.8),
                           pt=9.5, row_h=0.27)
        y += 0.27 * len(rows) + 0.3 + 0.1
    lines = []
    if facts["audience"] and not many:
        lines.append(("Audience", facts["audience"], None))
    if facts["zip_count"]:
        lines.append(("Geography", f"{facts['zip_count']} ZIP codes around the store", None))
    if facts["creative"] or facts["preview"]:
        lines.append(("Creative", (facts["creative"] or "Streaming TV ad").rstrip(".") + ".",
                      facts["preview"]))
    rt = facts["retargeting"]
    if rt:
        since = f", from {gs._date(rt['start'])}" if rt["start"] else ""
        clicks = (f", {_fmt_int(rt['clicks'])} clicks ({_fmt_pct(rt['ctr'])})"
                  if rt["clicks"] else "")
        lines.append(("Retargeting", f"Video{since}: {_fmt_int(rt['impressions'])} impressions"
                                     f"{clicks}", None))
    if facts.get("widen"):
        lines.append(("Next", gs.WIDEN_STORE, None))
    if facts["central_visitors"] and facts["group_site"]:
        lines.append(("Group site", f"{_fmt_int(facts['central_visitors'])} households also "
                                    f"visited {facts['group_site']}", None))
    if not lines:
        return warnings
    box = slide.shapes.add_textbox(Emu(int((left + 0.05) * INCH)), Emu(int((y + 0.1) * INCH)),
                                   Emu(int((width - 0.1) * INCH)), Emu(int((5.85 - y) * INCH)))
    size = 10
    while size > MIN_PT and sum(
            rws._text_height(f"{label}  {text}" + ("  Watch the ad" if link else ""),
                             width - 0.1, size) + 4 / 72 for label, text, link in lines) > 5.8 - y:
        size -= 0.5
    box.name = "CampaignLines"
    frame = box.text_frame
    frame.word_wrap = True
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    for i, (label, text, link) in enumerate(lines):
        para = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
        para.space_after = Pt(4)
        for piece, bold, url in ((label + "  ", True, None), (text, False, None),
                                 ("  Watch the ad" if link else "", True, link)):
            if not piece:
                continue
            run = para.add_run()
            run.text = rw.no_em_dashes(piece)
            run.font.name, run.font.size, run.font.bold = rws.FONT, Pt(size), bold
            run.font.color.rgb = rws.NAVY if bold else rws.BODY
            if url:
                run.hyperlink.address = url
    return warnings


def _fill_store(slide, group, facts, takeaway, lead=gs.LEAD_HOUSEHOLDS):
    products = gs._join(facts["products"])
    subtitle = "  ·  ".join(part for part in (
        f"{facts['market']} market" if facts["market"] else "", month_label(group),
        products[:1].upper() + products[1:]) if part)
    proto = _blank(slide, facts["name"], subtitle)
    v = facts["vehicles"]
    median = (f" (median {_fmt_pct(facts['median_rate'])})" if facts["median_rate"] else "")
    shared, rate_notes = "", []
    if group.account:
        # A store inside one account: its line's impressions and rate, never
        # set against a median. A line it shares with another store is named
        # as shared; a rate it shares through its audience says so.
        lead, median = gs.LEAD_PAGE_VIEWS, ""
        lines = group.account["store_lines"]
        sid = next((s.store_id for s in group.stores if s.name == facts["name"]), None)
        mine = set(lines.get(sid) or ())
        if any(mine & set(ids) for other, ids in lines.items() if other != sid):
            shared = ", shared line"
        else:
            basis = (group.account["rates"].get(sid) or {}).get("basis")
            median = {"shared": ", shared audience", "audience": ", its audience"}.get(basis, "")
            rate_notes = [n.lstrip("*† ") for n in account_stores.rate_footnotes(group)
                          if facts["name"] in n]
    tiles = [(_fmt_int(facts["impressions"]), f"Impressions{shared}" if shared
              else "Impressions delivered"),
             gs.visits_tile(facts, lead),
             (_fmt_pct(facts["rate"]), f"Attributed rate{shared or median}")]
    if v:
        tiles.append((_fmt_sold(v), "Viewed vehicles sold"))
        if facts["new_used"]:
            tiles.append((facts["new_used"], "Share of viewed vehicles sold"))
    service = facts.get("service") or {}
    if group.account and service.get("total", 0) >= gs.SERVICE_MIN_VIEWS:
        tiles.append((_fmt_int(service["total"]),
                      "Service views" + (f" · {_fmt_int(service['scheduling'])} scheduling"
                                         if service["scheduling"] else "")))
    _tiles(slide, tiles, limit=6)
    warnings = _campaign_block(slide, proto, facts, 0.5, 3.52, 3.3)
    if facts["page_rows"]:
        _header(slide, "Where visitors went", 3.95, 3.22, 3.1)
        rows = [[r["label"], _fmt_int(r["views"]), _fmt_pct(r["share"], 0)]
                for r in facts["page_rows"]]
        rows.append([gs.ALL_PAGE_VIEWS, _fmt_int(facts["total_views"]), "100%"])
        warnings += _table(slide, proto, "PageTypes", 3.95, 3.52, 3.15,
                           ["Page type", "Page views", "Share"], rows, (1.6, 0.92, 0.63),
                           bold_last=1, row_h=0.28)
    if facts["viewed_models"]:
        _header(slide, "Most-viewed models", 7.25, 3.22, 2.6)
        warnings += _table(slide, proto, "ViewedModels", 7.25, 3.52, 2.65, ["Model", "Page views"],
                           _model_rows(facts["viewed_models"], ("views",)), (1.7, 0.95))
    if facts["sold_models"]:
        _header(slide, "Top models sold", 10.05, 3.22, 2.8)
        warnings += _table(slide, proto, "SoldModels", 10.05, 3.52, 2.78,
                           ["Model", "Viewed", "Sold"],
                           _model_rows(facts["sold_models"], ("viewed", "sold")),
                           (1.6, 0.62, 0.56))
    _band(slide, takeaway, top=5.98, height=0.78, label="Takeaway")
    notes = []
    if facts["rate"] is None:
        notes.append("A dash: the store's site pixel is not connected to this campaign.")
    if shared:
        notes.append("The stores share one campaign line, so impressions and the attributed "
                     "rate are the line's, for the stores together.")
    notes += rate_notes
    if group.account and account_stores.modeled_note(group):
        notes.append(account_stores.modeled_note(group))
    if v:
        notes.append(gs.sold_footnote(group, "the campaign audience viewed on the store's site"))
    if notes:
        _footnote(slide, " ".join(notes))
    _done(proto)
    return warnings


def _fill_group_site(slide, group, facts):
    name = facts["name"]
    proto = _blank(slide, name,
                   "The group site: where shoppers from every store campaign also landed")
    tiles = [(_fmt_int(facts["views"]), f"Attributed page views on {name}"),
             (_fmt_int(facts["attributed"]), f"Ads followed by a {name} visit")]
    if facts["vehicle_share"]:
        tiles.append((_fmt_pct(facts["vehicle_share"], 0), "Of page views were vehicle pages"))
    if facts["vehicles_viewed"]:
        tiles.append((_fmt_int(facts["vehicles_viewed"]), "Vehicles viewed"))
    _tiles(slide, tiles)
    warnings = []
    if facts["models"]:
        _header(slide, f"Most-viewed models on {name}", 0.5, 3.22, 6.0)
        counted = any(m["vehicles"] for m in facts["models"])
        headers = ["Model"] + (["Vehicles"] if counted else []) + ["Page views"]
        rows = [[m["model"]] + ([_fmt_int(m["vehicles"])] if counted else [])
                + [_fmt_int(m["views"])] for m in facts["models"]]
        warnings += _table(slide, proto, "SiteModels", 0.5, 3.52, 6.0, headers, rows,
                           (3.4, 1.3, 1.3) if counted else (4.4, 1.6))
    if facts["senders"]:
        _header(slide, f"Stores sending the most households to {name}", 6.83, 3.22, 6.0)
        warnings += _table(slide, proto, "Senders", 6.83, 3.52, 6.0,
                           ["Store campaign", "Households"],
                           [[s["store"], _fmt_int(s["households"])] for s in facts["senders"]],
                           (4.4, 1.6))
    _footnote(slide, f"A household that saw more than one store's ad and visited {name} is "
                     f"counted for each of those stores.")
    _done(proto)
    return warnings


def _fill_takeaways(slide, group, delivery, whats_next):
    items = gs.takeaways(group, delivery)
    box = ra._shape(slide, "TAKEAWAYBullets")
    capacity = len(box.text_frame.paragraphs)
    ra._fill_head_detail_bullets(slide, "TAKEAWAYBullets", items[:capacity], capacity)
    lines = [line.strip() for line in (whats_next or []) if line and line.strip()]
    if lines:
        ra._fill_bullets(slide, "WHATS_NEXT_BULLETS", lines)
    else:
        ra._omit_whats_next_panel(slide)


def _fill_account_standard(prs, keys, keep, group, attribution, delivery, has_zip_map):
    """The standard report's own slides, for stores inside one account: Where
    Visitors Came From (the account's response by ZIP; left off when the
    group ZIP map is drawn, which shows the same ground) and Response Timing
    & Source. Each is kept only when the export has something to show; the
    template's slide is filled in place by the standard report's own code,
    so the two reports can never draw it differently."""
    warnings = []
    view = ra.weekday_view(attribution, delivery)
    note = account_stores.modeled_note(group)
    if (ACCOUNT_ZIP_KEY in keys and not has_zip_map and (view.by_zip or [])
            and ra.zip_slide_rows(view)[0]):
        slide = prs.slides[keys[ACCOUNT_ZIP_KEY]]
        warnings += ra._fill_zip_analysis(slide, view, None)
        if note:
            ra._add_basis_footnote(slide, note)
        keep.add(ACCOUNT_ZIP_KEY)
    if ACCOUNT_RESPONSE_KEY in keys and ra.response_profile_applies(view):
        slide = prs.slides[keys[ACCOUNT_RESPONSE_KEY]]
        warnings += ra._fill_response_profile(slide, view)
        keep.add(ACCOUNT_RESPONSE_KEY)
    return warnings


def delivery_narrative(group, delivery):
    c = gs.counts(group)
    who = (account_stores.line_words(group) if group.account
           else f"{c['campaigns']} campaigns across {c['stores']} stores")
    text = (f"{who} delivered "
            f"{_fmt_int(delivery.delivered_impressions)} streaming TV impressions at a "
            f"{delivery.vcr * 100:.1f}% completion rate")
    if c["booked"]:
        text += (f", {c['delivered_against_booked'] / c['booked'] * 100:.0f}% of the "
                 f"{_fmt_int(c['booked'])} booked for the period")
    if group.account:
        return text + "."
    return text + ". Households are counted for each store campaign that reached them."


def _relabel_delivery(slide):
    """Households reached in a group is a per-campaign sum: never "unique"."""
    rws._set_text(ra._shape_or_none(slide, "UniquesTileLabel"), "Households reached, by store")
    rws._set_text(ra._shape_or_none(slide, "FrequencyTileLabel"), "Average frequency per store")


# ---------------------------------------------------------------------------
MASTER_DYNAMIC_AD_KEY = "dynamic_creative"


def add_dynamic_ad(prs, master_path, after_key="report:takeaways"):
    """Copy the proposal master deck's own "Dynamic Video Ad" slide into the
    report, straight after What's Next. It is read from the master by its
    slide key each time, so it changes when the master does; nothing is
    kept in the vault or redrawn here. Returns a warning for the console
    when the master has no such slide, else None."""
    source = Presentation(master_path)
    keys = slide_map.build_slide_map_from_prs(source)
    number = next((n for n, key in sorted(keys.items()) if key == MASTER_DYNAMIC_AD_KEY), None)
    if number is None:
        return f"the master deck has no {MASTER_DYNAMIC_AD_KEY} slide; none was added"
    ours = [slide_map.notes_key(s) for s in prs.slides]
    position = ours.index(after_key) + 1 if after_key in ours else len(ours)
    assembly.copy_slide_into(master_path, number - 1, prs, position=position)
    return None


def build_group_deck(template_path, group, attribution, delivery, output_path, *,
                     report_title=None, whats_next=None, takeaways=None, extras=None,
                     lead_with=None, dynamic_ad_from=None):
    """Write the group report deck. `takeaways` is {store_id: text} (a
    missing store gets the code-built sentence); `extras` carries the
    optional slides' facts ({"sports", "zip_map", "store_zips"});
    `lead_with` is what each store page's site tile leads with (unique
    households by default, or total page views). The scoreboard, takeaways
    and group findings use households whichever is chosen.
    `dynamic_ad_from` is the proposal master deck's path: its Dynamic Video
    Ad slide is added after What's Next. Returns warnings (layout notes for
    the console, never for the rep)."""
    extras = dict(extras or {})
    takeaways = takeaways or {}
    prs = Presentation(template_path)
    keys = ra._slide_by_key(prs)
    missing = [k for k in ("report:recap", "report:takeaways", rws.SOURCE_KEY) if k not in keys]
    if missing:
        raise ra.MissingTokenError(f"the report template has no {', '.join(missing)} slide")
    warnings = []
    board = gs.scoreboard(group)
    pages = gs.scoreboard_pages(board["rows"])
    sports = extras.get("sports") if "sports" in extras else gs.sports(delivery)
    extras["sports"] = sports
    zip_map = extras.get("zip_map")
    site_facts = gs.group_site(group)
    has_shoppers = gs.shoppers(group) is not None

    def clone(key):
        return rws.clone_for(prs, keys, key)

    # Clones first, while the source slide is still unfilled.
    summary = clone(SUMMARY_KEY)
    momentum = account_stores.momentum_facts(group) if group.account else None
    momentum_slide = clone(MOMENTUM_KEY) if momentum else None
    shoppers = clone(SHOPPERS_KEY) if has_shoppers else None
    if group.account:
        pages = pages[:1]           # the scorecard is one table
    scoreboards = [clone(SCOREBOARD_KEY) for _ in pages]
    rates = {round(r["rate"], 6) for r in board["rows"] if r["rate"] is not None}
    compare = clone(COMPARE_KEY) if not group.account or len(rates) >= 3 else None
    service = gs.service(group)
    service_slide = clone(SERVICE_KEY) if service else None
    retargeting = (group.account or {}).get("retargeting")
    retargeting_slide = clone(RETARGETING_KEY) if retargeting else None
    zip_slide = clone(ZIP_MAP_KEY) if zip_map else None
    sports_slide = clone(SPORTS_KEY) if sports else None
    store_slides = []
    tier_pages = (group.account or {}).get("zip_pages") or {}
    for row in board["rows"]:
        store_slides.append((row, clone(STORE_KEY)))
        if (tier_pages.get(row["store"].store_id)
                or (extras.get("store_zips") or {}).get(row["store"].store_id)):
            store_slides.append((row, clone(STORE_ZIP_KEY)))
    site_slide = clone(SITE_KEY) if site_facts else None

    extras["compare"] = compare is not None
    _fill_cover(prs.slides[keys["report:recap"]], group, report_title or "Group Report",
                attribution, delivery, extras)
    warnings += _fill_summary(summary, group, delivery)
    if momentum_slide is not None:
        warnings += _fill_momentum(momentum_slide, group, momentum)
    if shoppers is not None:
        warnings += _fill_shoppers(shoppers, group)
    for i, (slide, page_rows) in enumerate(zip(scoreboards, pages)):
        if group.account:
            warnings += _fill_account_scorecard(slide, group, board)
            continue
        warnings += _fill_scoreboard(slide, group, board, page_rows, i + 1, len(pages),
                                     i == len(pages) - 1)
    if compare is not None:
        warnings += _fill_compare(compare, group, board)
    if service_slide is not None:
        warnings += _fill_service(service_slide, group, service)
    if retargeting_slide is not None:
        warnings += _fill_retargeting(retargeting_slide, group, retargeting)
    if zip_slide is not None:
        warnings += _fill_zip_map(zip_slide, group, zip_map)
    if sports_slide is not None:
        warnings += _fill_sports(sports_slide, group, sports)
    keep = set(KEEP)
    if group.account and attribution is not None:
        warnings += _fill_account_standard(prs, keys, keep, group, attribution, delivery,
                                           zip_slide is not None)
    if delivery is not None and "report:delivery_recap" in keys:
        recap = prs.slides[keys["report:delivery_recap"]]
        warnings += ra._fill_delivery_recap(recap, delivery,
                                            narrative_override=delivery_narrative(group, delivery))
        if not group.account:
            _relabel_delivery(recap)
    else:
        keep.discard("report:delivery_recap")
    _fill_takeaways(prs.slides[keys["report:takeaways"]], group, delivery, whats_next)
    planned = store_facts_for(group)
    for row, slide in store_slides:
        store = row["store"]
        if slide_map.notes_key(slide) == STORE_ZIP_KEY:
            if tier_pages.get(store.store_id):
                warnings += _fill_store_tiers(slide, group, row, tier_pages[store.store_id])
                continue
            warnings += _fill_store_zips(slide, group, row,
                                         extras["store_zips"][store.store_id])
            continue
        facts = planned[store.store_id]
        text = takeaways.get(store.store_id) or gs.store_takeaway(facts)
        warnings += _fill_store(slide, group, facts, text, gs.lead_with(lead_with))
    if site_slide is not None:
        warnings += _fill_group_site(site_slide, group, site_facts)

    ours = {SUMMARY_KEY, MOMENTUM_KEY, SHOPPERS_KEY, SCOREBOARD_KEY, COMPARE_KEY, SERVICE_KEY, ZIP_MAP_KEY,
            SPORTS_KEY, RETARGETING_KEY,
            STORE_KEY, STORE_ZIP_KEY, SITE_KEY}
    for index in sorted((i for i, s in enumerate(prs.slides)
                         if slide_map.notes_key(s) not in keep | ours), reverse=True):
        assembly.delete_slide(prs, index)

    # Order. The clones were appended in the order above (a store's ZIP page
    # directly after its own page), so store pages keep their sequence.
    lst = prs.slides._sldIdLst
    entries = list(lst)
    by_key = {}
    for slide, entry in zip(prs.slides, entries):
        key = slide_map.notes_key(slide)
        by_key.setdefault(STORE_KEY if key == STORE_ZIP_KEY else key, []).append(entry)
    ordered = [e for key in ORDER for e in by_key.get(key, [])]
    for entry in entries:
        lst.remove(entry)
    for entry in ordered:
        lst.append(entry)
    ra.sweep_em_dashes(prs)
    if dynamic_ad_from:
        warnings.append(add_dynamic_ad(prs, dynamic_ad_from))
    prs.save(output_path)
    return [w for w in warnings if w]


def _fill_store_zips(slide, group, row, facts):
    """A store's optional second page: its ZIP heat map and top ZIPs."""
    proto = _blank(slide, f"{row['name']}: Where It's Working", facts["headline"])
    rws._picture(slide, facts["png"], 0.5, 2.08, 7.4, 4.6)
    _header(slide, "Top ZIP codes by attributed rate", 8.2, 2.08, 4.6)
    warnings = _table(slide, proto, "TopZips", 8.2, 2.4, 4.63,
                      ["ZIP code", "Impressions", "Attributed rate"],
                      [[z["zip"] + (f" {z['place']}" if z.get("place") else ""),
                        _fmt_int(z["impressions"]), _fmt_pct(z["rate"])]
                       for z in facts["rows"]], (2.2, 1.2, 1.2))
    _footnote(slide, facts["footnote"])
    _done(proto)
    return warnings


TIER_TABLE_ROWS = 18


def _tier_tiles(slide, tiles, left=0.5, top=2.08, width=4.4, height=1.0):
    """The ZIP page's tiles: up to three in the left column, a value over a
    two-line label."""
    tiles = [t for t in tiles if t][:3]
    gap = 0.12
    w = (width - gap * (len(tiles) - 1)) / len(tiles)
    for i, (value, first, second) in enumerate(tiles):
        x = left + i * (w + gap)
        _panel(slide, x, top, w, height)
        box = rws._text(slide, "TileValue", x + 0.05, top + 0.06, w - 0.1, 0.42, value, 18,
                        bold=True, color=rws.NAVY, anchor=MSO_ANCHOR.MIDDLE)
        box.text_frame.paragraphs[0].alignment = PP_ALIGN.CENTER
        for j, line in enumerate((first, second)):
            sub = rws._text(slide, "TileLabel", x + 0.03, top + 0.5 + 0.21 * j, w - 0.06, 0.22,
                            line, 9, color=rws.BODY)
            sub.text_frame.paragraphs[0].alignment = PP_ALIGN.CENTER
            sub.text_frame.word_wrap = False


def _zip_table(slide, proto, name, left, width, title, headers, rows, widths, also=""):
    """One of the ZIP page's two tables, its rows sized to the space under
    the title. Past TIER_TABLE_ROWS the rows at the foot are named in one
    line under the table (`also` starts that line), so every ZIP code is
    still on the page."""
    _header(slide, title, left, 2.08, width)
    rest = rows[TIER_TABLE_ROWS:]
    rows = rows[:TIER_TABLE_ROWS]
    row_h = max(0.22, min(0.27, 4.2 / (len(rows) + 1)))
    warnings = _table(slide, proto, name, left, 2.38, width, headers, rows, widths, pt=9,
                      row_h=row_h, left_cols=(0, 1))
    if rest:
        rws._text(slide, name + "Also", left, 2.38 + row_h * (len(rows) + 1) + 0.08, width, 0.4,
                  f"{also or 'Also'}: {gs._join([r[0] for r in rest])}.", 9, color=rws.BODY)
    return warnings


def _fill_store_tiers(slide, group, row, facts):
    """A store's ZIP page: its ZIP codes by response and sales, in A and B
    tiers (ten or more ZIP codes) or as today's list and the ZIP codes to
    add (store_zip_tiers.zip_page)."""
    tiers = facts["mode"] == "tiers"
    sales, new = facts["has_sales"], facts["new"]
    proto = _blank(slide, f"{row['name']}: " + ("ZIP Code Tiers" if tiers else "ZIP Codes"),
                   ("The store's ZIP codes by response" + (" and sales" if sales else "")
                    if tiers else "The store's ZIP codes today")
                   + (", and where it sells outside them" if new else ""))
    plural = lambda n, word: f"{n} {word}{'' if n == 1 else 's'}"      # noqa: E731
    if tiers:
        tiles = [(_fmt_pct(facts[t]["rate"], 1), f"{t.upper()} tier rate",
                  plural(facts[t]["count"], "current ZIP code")) for t in ("a", "b")]
        if new:
            tiles.append((f"+{len(new)}", "New ZIP code" + ("" if len(new) == 1 else "s"),
                          f"{_fmt_int(facts['new_sales'])} sales"))
    else:
        tiles = [(str(facts["listed"]), "ZIP codes in the", "store's list today")]
        if sales and facts["sales_today"] is not None:
            tiles.append((_fmt_pct(facts["sales_today"], 0), "Of new-vehicle", "sales today"))
            if new:
                tiles.append((_fmt_pct(facts["sales_with_new"], 0), "Of sales with",
                              f"{plural(len(new), 'ZIP code')} added"))
    _tier_tiles(slide, tiles)
    audiences = (group.account.get("audience_tests") or {}).get(row["store"].store_id) or []
    map_h = 2.3 if audiences else 2.9
    png = group_zip_map.tier_map(facts, 4.4, map_h)
    if png:
        rws._text(slide, "MapKey", 0.5, 3.16, 4.4, 0.22,
                  "Darker: higher attributed rate." + (" Green dashed outline: new ZIP codes."
                                                       if new else ""), 9, color=GREY)
        rws._picture(slide, png, 0.5, 3.4, 4.4, map_h)
    if audiences:
        # Up to four, two to a row under the map.
        _header(slide, "Audiences to test", 0.5, 5.78, 4.4)
        for i, label in enumerate(audiences[:4]):
            x, y = 0.5 + (i % 2) * 2.25, 6.06 + (i // 2) * 0.33
            pill = _panel(slide, x, y, 2.15, 0.28)
            pill.adjustments[0] = 0.5
            pill.name = "AudiencePill"
            text = rws._text(slide, "AudienceToTest", x, y, 2.15, 0.28, label, 9.5,
                             color=rws.NAVY, anchor=MSO_ANCHOR.MIDDLE)
            text.text_frame.paragraphs[0].alignment = PP_ALIGN.CENTER

    def rate(r):
        return _fmt_pct(r["rate"], 1) if r["rate"] is not None else gr.NO_VALUE

    def current(r):
        return [r["zip"], r["area"], _fmt_pct(r["share"], 1), rate(r)] + (
            [_fmt_int(r["sales"] or 0)] if sales else [])

    headers = ["ZIP", "Area", "Share", "Attr. rate"] + (["Sales"] if sales else [])
    widths = (0.62, 1.38, 0.6, 0.72) + ((0.56,) if sales else ())
    warnings = []
    if tiers:
        for tier, left, width in (("A", 5.1, 3.85), ("B", 9.1, 3.73)):
            rows = [(-(r["sales"] or 0), i, current(r))
                    for i, r in enumerate(facts["rows"]) if r["tier"] == tier]
            rows += [(-r["sales"], -1, [r["zip"], r["area"], "New",
                                        rate(r) + (" †" if r["rate"] is not None else ""),
                                        _fmt_int(r["sales"])])
                     for r in new if r["tier"] == tier]
            warnings += _zip_table(slide, proto, f"Tier{tier}", left, width,
                                   f"Proposed {tier} tier", headers,
                                   [cells for _s, _i, cells in sorted(rows, key=lambda t: t[:2])],
                                   widths, also=f"Also in the {tier} tier")
    else:
        warnings += _zip_table(slide, proto, "ZipsToday", 5.1, 3.6, "ZIP codes today", headers,
                               [current(r) for r in facts["rows"]], widths)
        if new:
            others = (f"Response to other {group.name} stores" if len(group.name) <= 18
                      else "Response to the other stores")
            warnings += _zip_table(
                slide, proto, "ZipsToAdd", 8.85, 3.98, "ZIP codes to add",
                ["ZIP", "Area", "Sales", "Share of sales", others],
                [[r["zip"], r["area"], _fmt_int(r["sales"]),
                  _fmt_pct(r["sales_share"], 1) if r["sales_share"] is not None else gr.NO_VALUE,
                  rate(r)] for r in new], (0.62, 1.2, 0.56, 0.7, 0.9))
    notes = []
    if tiers:
        notes.append("A tier: at or above the store's median attributed rate, the store's own "
                     "ZIP code" + (", or 5% or more of its sales in the list" if sales else "")
                     + ("; a new ZIP code among its five largest by sales is also A." if new
                        else "."))
        if any(r["rate"] is not None for r in new):
            notes.append("† Response to the account's other campaigns there.")
    elif new:
        notes.append("Response to the other stores: the attributed rate in that ZIP code from "
                     "the account's other campaigns; a dash means none runs there.")
    notes.append("Share is of impressions in the store's ZIP codes; rates count every campaign "
                 "in the account.")
    if sales:
        notes.append(polk_zip_sales.FOOTNOTE)
    if facts["unrated"]:
        notes.append(f"{plural(len(facts['unrated']), 'ZIP code')} with fewer than 500 "
                     f"impressions {'is' if len(facts['unrated']) == 1 else 'are'} not listed.")
    notes.append(account_stores.modeled_note(group))
    notes = [n for n in notes if n]
    _footnote(slide, " ".join(notes))
    _done(proto)
    return warnings


def store_facts_for(group):
    """{store_id: facts} in scoreboard order: what each store's page shows
    and what its takeaway is written from."""
    board = gs.scoreboard(group)
    places = [s.market.split(",")[0] for s in group.stores if s.market]
    return gs.plan_takeaways({row["store"].store_id: gs.store_facts(
        group, row, board["median"]["rate"], places,
        board["standouts"].get(row["store"].store_id, "")) for row in board["rows"]})
