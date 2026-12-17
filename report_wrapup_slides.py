"""The wrap-up report's own slides (wrap-up bank review, 2026-11-30), built
at Generate time by cloning a template slide -- report:attribution_breakdown,
whose header band, two section headers, table, chart region and narrative
panel cover every layout here -- so no new template version is needed and a
report without these facts is byte-for-byte what it was.

  report:momentum            weekly rate over daily delivery, + retargeting CTR
  report:delivery_by_region  one delivery table per campaign (Zip Option geos)
  report:region_performance  attributed rate by ZIP group, share chart
  report:branch_response     attributed rate by subgroup, grouped by group
  report:roadmap             3-4 numbered cards: headline, WHY, HOW

`clone_for` runs BEFORE build_report_deck drops any template slide, so the
source still exists; each new slide starts at the end of the deck and
`place_wrapup_slides` moves it into position after everything is filled.
"""
import copy

from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Emu, Pt

import assembly
import report_assembly as ra
import report_charts
import report_wrapup as rw
import slide_map

INCH = 914400
NAVY = RGBColor(0x00, 0x09, 0x46)
LAVENDER = RGBColor(0x99, 0x99, 0xFF)
CARD_FILL = RGBColor(0xF1, 0xF1, 0xFA)
BODY = RGBColor(0x1A, 0x1A, 0x2E)
FONT = "Arial"     # the report template's own face
SOURCE_KEY = "report:attribution_breakdown"
NEW_KEYS = ("report:momentum", "report:delivery_by_region", "report:region_performance",
            "report:branch_response", "report:roadmap", "report:zip_plan")
TABLE_FONT_PT = 10
TABLE_MIN_FONT_PT = 9


def clone_for(prs, keys, key):
    """A copy of the (still unfilled) source slide at the end of the deck,
    tagged `key`. None when the template has no source slide."""
    if SOURCE_KEY not in keys:
        return None
    new = assembly.duplicate_slide(prs, prs.slides[keys[SOURCE_KEY]])
    new.notes_slide.notes_text_frame.text = f"key: {key}"
    return new


def _get(slide, name):
    return next((s for s in slide.shapes if s.name == name), None)


def _by_text(slide, text):
    return next((s for s in slide.shapes if s.has_text_frame and s.text_frame.text == text), None)


def _drop(*shapes):
    for shape in shapes:
        if shape is not None:
            shape._element.getparent().remove(shape._element)


def _set_text(shape, text):
    if shape is not None:
        ra._set_shape_text(shape, text)


def _geom(shape, left, top, width, height=None):
    shape.left, shape.top, shape.width = Emu(int(left * INCH)), Emu(int(top * INCH)), Emu(int(width * INCH))
    if height is not None:
        shape.height = Emu(int(height * INCH))


def _parts(slide):
    """The cloned source slide's named parts."""
    return {"title": _by_text(slide, "Website Attribution"),
            "subtitle": next((s for s in slide.shapes if s.has_text_frame
                              and "{{ATTRIBUTION_HEADLINE_NOTE}}" in s.text_frame.text), None),
            "left_header": _by_text(slide, "ATTRIBUTED RATE BY DIMENSION"),
            "right_header": _by_text(slide, "HOW THE DIMENSIONS COMPARE"),
            "table": _get(slide, "BreakdownTable"),
            "chart": _get(slide, "ChartRegion"), "chart_label": _get(slide, "ChartRegionLabel"),
            "narrative": _get(slide, "AttributionNarrative"),
            "panel": next((s for s in slide.shapes if s.shape_type == 1 and s.name == "Shape 7"), None)}


def _clone_shape(slide, shape, name):
    el = copy.deepcopy(shape._element)
    slide.shapes._spTree.append(el)
    new = slide.shapes[-1]
    new.name = name
    return new


def _narrative(parts, text):
    if text:
        _set_text(parts["narrative"], rw.no_em_dashes(text))
    else:
        _drop(parts["panel"], parts["narrative"])


def _picture(slide, png, left, top, width, height):
    if png:
        ra._place_picture(slide, Emu(int(left * INCH)), Emu(int(top * INCH)),
                          Emu(int(width * INCH)), Emu(int(height * INCH)), png)


def _fill_table(slide, table_shape, headers, rows, fields, total=None):
    """Fill a cloned BreakdownTable: header cells, one row per dict, an
    optional bold total row, surplus columns removed. Font floor 9pt (B3)."""
    table = table_shape.table
    while len(table.columns) > len(fields):
        assembly.remove_table_column(table, len(table.columns) - 1)
    while len(table.columns) < len(fields):   # an older, narrower template table
        assembly.clone_table_column(table, len(table.columns) - 1)
    # The label column takes a third; the figures share the rest evenly, so
    # no header wraps mid-word on a half-width table.
    span = int(table_shape.width)
    first = int(span * (0.30 if len(fields) >= 5 else 0.38))
    rest = (span - first) // max(1, len(fields) - 1)
    table.columns[0].width = Emu(first)
    for i in range(1, len(fields)):
        table.columns[i].width = Emu(rest)
    ra._set_header_cells(table, headers)
    # The first data cell carries the template's token; write it plainly.
    cell = table.rows[1].cells[0]
    for para in cell.text_frame.paragraphs:
        for run in para.runs:
            run.text = run.text.replace("{{BREAKDOWN_ROWS}}", "{{WRAP_ROWS}}")
    table_shape.name = table_shape.name if table_shape.name != "BreakdownTable" else "WrapTable"
    all_rows = rows + ([total] if total else [])
    warnings = ra._fill_named_table(slide, table_shape.name, "WRAP_ROWS", all_rows, fields,
                                    min_font_pt=TABLE_MIN_FONT_PT)
    if total:
        ra._bold_last_row(table)
    return warnings


def _table_bottom(table_shape):
    return (int(table_shape.top) + sum(int(r.height) for r in table_shape.table.rows)) / INCH


def _tile(slide, left, top, width, height, value, label):
    box = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Emu(int(left * INCH)),
                                 Emu(int(top * INCH)), Emu(int(width * INCH)),
                                 Emu(int(height * INCH)))
    box.adjustments[0] = 0.08
    box.fill.solid()
    box.fill.fore_color.rgb = NAVY
    box.line.fill.background()
    frame = box.text_frame
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = frame.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = value
    r.font.name = FONT
    r.font.size, r.font.bold = Pt(22), True
    r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
    p2 = frame.add_paragraph()
    p2.alignment = PP_ALIGN.CENTER
    r2 = p2.add_run()
    r2.text = label
    r2.font.name = FONT
    r2.font.size = Pt(11)
    r2.font.color.rgb = RGBColor(0xE6, 0xE6, 0xF5)
    return box


def _fmt_int(n):
    return f"{int(n):,}" if n is not None else ""


def _fmt_freq(f):
    return f"{f:.1f}" if f else ""


def _fmt_vcr(v):
    return f"{v * 100:.1f}%" if v else ""


# ---------------------------------------------------------------------------
def fill_momentum(slide, m):
    parts = _parts(slide)
    _set_text(parts["title"], "Momentum Over the Flight")
    _set_text(parts["subtitle"], m["headline"])
    _drop(parts["table"])
    ctr = m.get("ctr")
    weeks = m["weeks"]
    left_w = 6.1 if ctr else 12.33
    _set_text(parts["left_header"], "ATTRIBUTED RATE AND DAILY DELIVERY, BY WEEK STARTING")
    _geom(parts["left_header"], 0.5, 2.1, left_w)
    # No "impressions a day" notes on the chart (2026-12-17): the bars show
    # delivery, and a daily level beside the rate reads as a cause.
    png = report_charts.render_momentum_chart(weeks, Emu(int(left_w * INCH)), Emu(int(3.2 * INCH)))
    _picture(slide, png, 0.5, 2.45, left_w, 3.2)
    if ctr:
        _set_text(parts["right_header"], "RETARGETING CLICK-THROUGH, BY WEEK STARTING")
        step = m.get("step")
        emphasis = [bool(step and w["end"] >= step["date"]) for w in weeks]
        png = report_charts.render_week_bars([w["label"] for w in weeks],
                                             [w["ctr"] for w in weeks],
                                             parts["chart"].width, Emu(int(3.0 * INCH)),
                                             emphasis=emphasis if any(emphasis) else None)
        _picture(slide, png, parts["chart"].left / INCH, 2.6, parts["chart"].width / INCH, 3.0)
    else:
        _drop(parts["right_header"])
    _drop(parts["chart"], parts["chart_label"])
    _narrative(parts, m["narrative"])
    if m.get("footnote"):
        ra._add_basis_footnote(slide, m["footnote"])
    return []


def fill_by_flight(slide, b):
    """The by-flight slide: bars of the attributed rate by flight on the left,
    the flights' table on the right (dates, audience when there is more than
    one, impressions, rate, and the campaign row). No weekly chart."""
    parts = _parts(slide)
    _set_text(parts["title"], b["title"])
    _set_text(parts["subtitle"], b["headline"])
    _set_text(parts["left_header"], "ATTRIBUTED RATE BY FLIGHT")
    _set_text(parts["right_header"], "BY FLIGHT")
    flights = b["flights"]
    fields = ["f", "a", "d", "r"] if b["show_audience"] else ["f", "d", "r"]
    headers = (["Flight", "Audience", "Impressions", "Attributed rate"] if b["show_audience"]
               else ["Flight", "Impressions", "Attributed rate"])
    rows = [{"f": f["dates"], "a": f["audience"], "d": _fmt_int(f["impressions"]),
             "r": ra._pct(f["rate"])} for f in flights]
    total = {"f": "Full campaign", "a": "", "d": _fmt_int(b["total"]["impressions"]),
             "r": ra._pct(b["total"]["rate"])}
    warnings = _fill_table(slide, parts["table"], headers, rows, fields, total)
    png = report_charts.render_week_bars([f["dates"] for f in flights],
                                         [f["rate"] for f in flights],
                                         parts["chart"].width, parts["chart"].height)
    if png:
        ra._place_image(slide, parts["chart"], parts["chart_label"], png)
    else:
        _drop(parts["chart"], parts["chart_label"])
    _narrative(parts, b["narrative"])
    ra._add_basis_footnote(slide, b["footnote"])
    return warnings


# The ZIP plan's map colours: one step of the report's own ramp per group.
ZIP_PLAN_COLORS = {"a": "#000946", "b": "#7178C9", "remove": "#D8DAF2"}
ZIP_PLAN_VALUES = {"remove": 0.0, "b": 2.0, "a": 4.0}       # bins of the five-step ramp
ZIP_PLAN_THRESHOLDS = (1.0, 2.0, 3.0, 4.0)


def _share(fraction):
    return "Under 1%" if 0 < fraction < 0.005 else ("0%" if not fraction else ra._pct(fraction, 0))


def zip_plan_group_lines(plan, next_word="campaign"):
    """[(heading, ZIP codes by place)] for the plan's three groups, a group
    with no ZIP codes left out."""
    out = [("Group A: at or above the campaign rate", rw.zip_plan.place_line(plan["a"]["zips"])),
           ("Group B: below the campaign rate, or too little delivery to judge",
            rw.zip_plan.place_line(plan["b"]["zips"]))]
    if plan["remove"]["count"]:
        out.append(("Remove: little response in any period",
                    rw.zip_plan.place_line(plan["remove"]["zips"])))
    return out


def fill_zip_plan(slide, plan, next_word="campaign"):
    """The ZIP plan: the three groups' table and their ZIP codes on the left,
    the map coloured by group on the right."""
    parts = _parts(slide)
    periods = plan.get("period_label") or ""
    _set_text(parts["title"], f"ZIP Code Plan for the Next {next_word.capitalize()}")
    _set_text(parts["subtitle"], f"Two groups, set from {periods} of response."
              if periods else "Two groups, set from the campaign's response by ZIP code.")
    _set_text(parts["left_header"], "THE PLAN")
    _set_text(parts["right_header"], "ZIP CODES BY GROUP")
    _drop(parts["narrative"], parts["panel"])
    a_w, b_w = plan["weights"]
    rows = [{"g": "Group A", "n": _fmt_int(plan["a"]["count"]),
             "d": _share(plan["a"]["delivery_share"]), "r": _share(plan["a"]["response_share"]),
             "t": ra._pct(plan["a"]["rate"]), "x": f"{round(a_w * 100)}% of delivery"},
            {"g": "Group B", "n": _fmt_int(plan["b"]["count"]),
             "d": _share(plan["b"]["delivery_share"]), "r": _share(plan["b"]["response_share"]),
             "t": ra._pct(plan["b"]["rate"]), "x": f"{round(b_w * 100)}% of delivery"}]
    if plan["remove"]["count"]:
        rows.append({"g": "Remove", "n": _fmt_int(plan["remove"]["count"]),
                     "d": _share(plan["remove"]["delivery_share"]),
                     "r": _share(plan["remove"]["response_share"]),
                     "t": ra._pct(plan["remove"]["rate"]), "x": "None"})
    warnings = _fill_table(slide, parts["table"],
                           ["Group", "ZIP codes", "Share of delivery", "Share of response",
                            "Attributed rate", f"Next {next_word}"],
                           rows, ["g", "n", "d", "r", "t", "x"])
    table_shape = _get(slide, "WrapTable") or parts["table"]
    y = _table_bottom(table_shape) + 0.15
    width = table_shape.width / INCH
    lines = zip_plan_group_lines(plan, next_word)
    # Each group's ZIP codes, as tall as its own text; the type steps down
    # (never below 9pt) only when the three together don't fit.
    pt = 10.5
    while True:
        heights = [_text_height(text, width, pt) for _head, text in lines]
        if sum(heights) + 0.36 * len(lines) <= 6.6 - y or pt <= 9:
            break
        pt -= 0.5
    for i, ((head, text), h) in enumerate(zip(lines, heights)):
        _text(slide, f"ZipPlanHead{i + 1}", 0.5, y, width, 0.24, head, 10, bold=True, color=NAVY)
        _text(slide, f"ZipPlanZips{i + 1}", 0.5, y + 0.24, width, h + 0.05, text, pt, color=BODY)
        y += 0.24 + h + 0.12
    values = {}
    for tier in ("a", "b", "remove"):
        for z in plan[tier]["zips"]:
            values[z["zip"]] = ZIP_PLAN_VALUES[tier]
    region = parts["chart"]
    png, _missing = report_charts.render_zip_map(values, region.width, region.height,
                                                 thresholds=ZIP_PLAN_THRESHOLDS, legend=False)
    if png:
        ra._place_image(slide, region, parts["chart_label"], png)
    else:
        _drop(parts["chart"], parts["chart_label"])
    # The key, under the map: a swatch and a name per group.
    left = region.left / INCH
    top = (region.top + region.height) / INCH + 0.1
    for i, (tier, label) in enumerate((("a", "Group A"), ("b", "Group B"), ("remove", "Remove"))):
        if not plan[tier]["count"]:
            continue
        swatch = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Emu(int((left + i * 1.5) * INCH)),
                                        Emu(int((top + 0.04) * INCH)), Emu(int(0.2 * INCH)),
                                        Emu(int(0.16 * INCH)))
        swatch.fill.solid()
        swatch.fill.fore_color.rgb = RGBColor.from_string(ZIP_PLAN_COLORS[tier].lstrip("#"))
        swatch.line.color.rgb = RGBColor(0x9A, 0x9A, 0xB0)
        swatch.name = f"ZipPlanKey{tier.upper()}"
        _text(slide, f"ZipPlanKeyLabel{tier.upper()}", left + i * 1.5 + 0.27, top - 0.02, 1.2, 0.26,
              label, 10, color=BODY)
    ra._add_basis_footnote(
        slide, f"Group A: ZIP codes at or above the campaign attributed rate "
               f"({ra._pct(plan['campaign_rate'])}) with at least "
               f"{plan['min_impressions']:,} impressions. Group B: all other ZIP codes staying "
               f"in the plan."
               + (f" Remove: at {rw.zip_plan.REMOVE_MULTIPLE}x the campaign rate or below."
                  if plan["remove"]["count"] else ""))
    return warnings


def fill_delivery_by_region(slide, tables, headline, narrative, delivery_map=None):
    parts = _parts(slide)
    _set_text(parts["title"], "Delivery by Region")
    _set_text(parts["subtitle"], headline)
    _drop(parts["chart"], parts["chart_label"])
    warnings = []
    fields = ["geo", "delivered", "households", "frequency", "vcr"]

    def rows_of(t):
        return [{"geo": r["geo"], "delivered": _fmt_int(r["delivered"]),
                 "households": _fmt_int(r["households"]), "frequency": _fmt_freq(r["frequency"]),
                 "vcr": _fmt_vcr(r["vcr"])} for r in t["rows"]]

    def total_of(t):
        tt = t["total"]
        return {"geo": "Total", "delivered": _fmt_int(tt["delivered"]),
                "households": _fmt_int(tt["households"]), "frequency": _fmt_freq(tt["frequency"]),
                "vcr": ""}

    if len(tables) == 1:
        t = tables[0]
        _set_text(parts["left_header"], t["title"].upper())
        # One campaign: its table on the left, where the impressions ran on
        # the right (the delivery export's ZIP map), so half the slide is
        # never empty; no map data, the table takes the width.
        zip_values = {z: v for z, v in (delivery_map or {}).items() if v}
        png = None
        if len(zip_values) >= 3:
            png, _missing = report_charts.render_zip_map(
                zip_values, Emu(int(5.97 * INCH)), Emu(int(3.1 * INCH)),
                legend_title="Impressions delivered", value_format=lambda v: f"{v:,.0f}")
        width = 5.97 if png else 12.33
        _geom(parts["left_header"], 0.5, 2.1, width)
        _geom(parts["table"], 0.5, 2.45, width)
        if png:
            _set_text(parts["right_header"], "WHERE THE IMPRESSIONS RAN")
            _geom(parts["right_header"], 6.87, 2.1, 5.97)
            _picture(slide, png, 6.87, 2.45, 5.97, 3.1)
        else:
            _drop(parts["right_header"])
        warnings += _fill_table(slide, parts["table"], [t["row_noun"], "Delivered", "Households",
                                                        "Frequency", "VCR"], rows_of(t), fields,
                                total_of(t))
    else:
        left, right = tables[0], tables[1]
        if len(tables) > 2:   # several campaigns: one table, campaign-prefixed rows
            rows = [{**r, "geo": f"{t['campaign'] or t['audience']}: {r['geo']}"}
                    for t in tables[1:] for r in t["rows"]]
            right = {"title": "Other campaigns", "row_noun": "Region",
                     "rows": rows, "total": {"delivered": sum(t["total"]["delivered"] for t in tables[1:]),
                                             "households": sum(t["total"]["households"] for t in tables[1:]),
                                             "frequency": None}}
            right["total"]["frequency"] = (right["total"]["delivered"] / right["total"]["households"]
                                           if right["total"]["households"] else None)
        _set_text(parts["left_header"], left["title"].upper())
        _geom(parts["left_header"], 0.5, 2.1, 5.97)
        _geom(parts["table"], 0.5, 2.45, 5.97)
        second = _clone_shape(slide, parts["table"], "WrapTable2")
        _set_text(parts["right_header"], right["title"].upper())
        _geom(parts["right_header"], 6.87, 2.1, 5.97)
        _geom(second, 6.87, 2.45, 5.97)
        warnings += _fill_table(slide, parts["table"], [left["row_noun"], "Delivered", "Households",
                                                        "Frequency", "VCR"],
                                rows_of(left), fields, total_of(left))
        warnings += _fill_table(slide, second, [right["row_noun"], "Delivered", "Households",
                                                "Frequency", "VCR"],
                                rows_of(right), fields, total_of(right))
        # Exposures per household, one tile per campaign, under the shorter table.
        shorter = min((parts["table"], left), (second, right), key=lambda p: len(p[1]["rows"]))
        tile_top = _table_bottom(shorter[0]) + 0.35
        if tile_top + 1.1 <= 5.65 and len(tables) == 2:
            x0 = shorter[0].left / INCH
            w = (shorter[0].width / INCH - 0.2) / 2
            for i, t in enumerate(tables[:2]):
                if t["total"]["frequency"]:
                    word = t["campaign"] or t["audience"]
                    _tile(slide, x0 + i * (w + 0.2), tile_top, w, 1.05,
                          f"{t['total']['frequency']:.1f}", f"{word} exposures per household")
    _narrative(parts, narrative)
    return [w for w in warnings if w]


def fill_region_performance(slide, facts):
    parts = _parts(slide)
    noun = facts["noun"].capitalize()
    _set_text(parts["title"], f"Performance by {noun}")
    _set_text(parts["subtitle"], facts["headline"])
    _set_text(parts["left_header"], f"ATTRIBUTED RATE BY {noun.upper()}")
    _set_text(parts["right_header"], "SHARE OF DELIVERY VS. SHARE OF RESPONSE")
    rows = facts["rows"] + ([facts["outside"]] if facts.get("outside") else [])
    table_rows = [{"g": r["group"], "d": _fmt_int(r["delivered"]), "a": _fmt_int(r["attributed"]),
                   "r": ra._pct(r["rate"]),
                   "m": f"{r['multiple']:.2f}x" if r.get("multiple") is not None else ""}
                  for r in rows]
    total = facts["total"]
    warnings = _fill_table(slide, parts["table"], [noun, "Impressions", "Attributed", "Rate", "vs. avg"],
                           table_rows, ["g", "d", "a", "r", "m"],
                           {"g": "Total", "d": _fmt_int(total["delivered"]),
                            "a": _fmt_int(total["attributed"]), "r": ra._pct(total["rate"]), "m": ""})
    png = report_charts.render_grouped_bar_chart(
        [r["group"] for r in facts["rows"]],
        [("Share of impressions", [r["impression_share"] for r in facts["rows"]]),
         ("Share of attributed impressions", [r["response_share"] for r in facts["rows"]])],
        parts["chart"].width, parts["chart"].height)
    if png:
        ra._place_image(slide, parts["chart"], parts["chart_label"], png)
    _narrative(parts, facts["narrative"])
    ra._add_basis_footnote(slide, facts["footnote"])
    return warnings


def fill_branch_response(slide, facts):
    parts = _parts(slide)
    _set_text(parts["title"], f"Response by {facts['noun'].capitalize()}")
    _set_text(parts["subtitle"], facts["headline"])
    _drop(parts["table"], parts["right_header"])
    group_noun = "region"
    _set_text(parts["left_header"],
              f"ATTRIBUTED RATE BY {facts['area'].upper()}, GROUPED BY {group_noun.upper()}")
    _geom(parts["left_header"], 0.5, 2.1, 12.33)
    png, shortened = report_charts.render_group_bars(
        facts["groups"], facts["campaign_rate"], Emu(int(12.33 * INCH)), Emu(int(3.25 * INCH)))
    _picture(slide, png, 0.5, 2.4, 12.33, 3.25)
    _drop(parts["chart"], parts["chart_label"])
    _narrative(parts, facts["narrative"])
    footnote = facts["footnote"]
    if shortened:
        footnote += (f" Bars for {rw._join(shortened)} are shortened to fit.")
    ra._add_basis_footnote(slide, footnote)
    return []


def make_takeaways_full_width(slide):
    """Wrap-ups: the takeaways slide carries the takeaways alone, full
    width; what's next moves to the roadmap slide."""
    title = _by_text(slide, "Takeaways & What's Next")
    _set_text(title, "Key Takeaways")
    header = _by_text(slide, "KEY TAKEAWAYS")
    _set_text(header, "WHAT THE CAMPAIGN SHOWED")
    bullets = _get(slide, "TAKEAWAYBullets")
    card = ra._containing_auto_shape(slide, bullets) if bullets is not None else None
    whats_next = _get(slide, "WhatsNextBullets")
    next_card = ra._containing_auto_shape(slide, whats_next) if whats_next is not None else None
    _drop(_by_text(slide, "WHAT'S NEXT"), whats_next, next_card)
    if card is not None:
        _geom(card, 0.5, card.top / INCH, 12.33)
    for shape in (header, bullets):
        if shape is not None:
            _geom(shape, shape.left / INCH, shape.top / INCH, 11.73)


def fill_roadmap(slide, cards, subtitle):
    parts = _parts(slide)
    _set_text(parts["title"], "Roadmap for the Next Flight")
    _set_text(parts["subtitle"], subtitle)
    _drop(parts["table"], parts["chart"], parts["chart_label"], parts["left_header"],
          parts["right_header"], parts["narrative"], parts["panel"])
    n = len(cards)
    cols = 2 if n == 4 or n == 2 else n
    rows = 2 if n == 4 else 1
    gap = 0.3
    width = (12.33 - gap * (cols - 1)) / cols
    top0, bottom = 2.1, 6.95
    height = (bottom - top0 - gap * (rows - 1)) / rows
    body_pt = 12 if rows == 2 and cols == 2 else 12
    for i, card in enumerate(cards):
        r, c = divmod(i, cols)
        left, top = 0.5 + c * (width + gap), top0 + r * (height + gap)
        _card(slide, i + 1, card, left, top, width, height, body_pt)
    return []


def _card(slide, number, card, left, top, width, height, body_pt):
    panel = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Emu(int(left * INCH)), Emu(int(top * INCH)),
                                   Emu(int(width * INCH)), Emu(int(height * INCH)))
    panel.fill.solid()
    panel.fill.fore_color.rgb = CARD_FILL
    panel.line.fill.background()
    panel.name = f"RoadmapCard{number}"
    accent = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Emu(int(left * INCH)), Emu(int(top * INCH)),
                                    Emu(int(0.08 * INCH)), Emu(int(height * INCH)))
    accent.fill.solid()
    accent.fill.fore_color.rgb = LAVENDER
    accent.line.fill.background()
    circle = slide.shapes.add_shape(MSO_SHAPE.OVAL, Emu(int((left + 0.35) * INCH)),
                                    Emu(int((top + 0.3) * INCH)), Emu(int(0.58 * INCH)),
                                    Emu(int(0.58 * INCH)))
    circle.fill.solid()
    circle.fill.fore_color.rgb = NAVY
    circle.line.fill.background()
    cf = circle.text_frame
    cf.margin_left = cf.margin_right = cf.margin_top = cf.margin_bottom = 0
    cf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = cf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    run = p.add_run()
    run.text = str(number)
    run.font.name = FONT
    run.font.size, run.font.bold = Pt(16), True
    run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
    text_left = left + 1.15
    text_w = width - 1.15 - 0.3
    _text(slide, f"RoadmapHead{number}", text_left, top + 0.3, text_w, 0.58,
          card["headline"], 15, bold=True, color=NAVY, anchor=MSO_ANCHOR.MIDDLE)
    # WHY then HOW, each as tall as its own text: the type steps down (never
    # below 9pt) only when the two together don't fit the card.
    body_top, body_bottom = top + 1.05, top + height - 0.15
    pt = body_pt
    while True:
        heights = [_text_height(card[key], text_w, pt) for key in ("why", "how")]
        if sum(heights) + 0.18 <= body_bottom - body_top or pt <= 9:
            break
        pt -= 0.5
    y = body_top
    for (label, key), h in zip((("WHY", "why"), ("HOW", "how")), heights):
        _text(slide, f"Roadmap{label.title()}Label{number}", left + 0.35, y + 0.02, 0.7, 0.25,
              label, 9, bold=True, color=LAVENDER)
        _text(slide, f"Roadmap{label.title()}{number}", text_left, y, text_w, h + 0.05,
              card[key], pt, color=BODY)
        y += h + 0.18


def _text_height(text, width_in, pt):
    """Inches a wrapped paragraph of `text` takes at `pt` in a box
    `width_in` wide (Arial, measured)."""
    lines = assembly._wrapped_lines(rw.no_em_dashes(text), int(width_in * INCH), pt,
                                    typeface=FONT, side_insets_emu=0)
    return lines * pt * 1.2 / 72


def _text(slide, name, left, top, width, height, text, size, bold=False, color=BODY,
          anchor=MSO_ANCHOR.TOP, fit=False):
    box = slide.shapes.add_textbox(Emu(int(left * INCH)), Emu(int(top * INCH)),
                                   Emu(int(width * INCH)), Emu(int(height * INCH)))
    box.name = name
    frame = box.text_frame
    frame.word_wrap = True
    frame.vertical_anchor = anchor
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    run = frame.paragraphs[0].add_run()
    run.text = rw.no_em_dashes(text)
    run.font.name = FONT
    run.font.size, run.font.bold = Pt(size), bold
    run.font.color.rgb = color
    if fit:
        fit_with_floor(box, size)
    return box


def fit_with_floor(box, size, floor=9):
    """Step the box's type down from `size` until its text fits the box,
    never below `floor` (B3). True when it fits; False means the copy is
    too long for the box at the floor and stays at the floor."""
    frame = box.text_frame
    text = frame.text
    pt = size
    while True:
        lines = assembly._wrapped_lines(text, int(box.width), pt, side_insets_emu=0)
        if lines * pt * 1.2 * 12700 <= int(box.height) or pt <= floor:
            break
        pt -= 0.5
    for para in frame.paragraphs:
        for run in para.runs:
            run.font.size = Pt(pt)
    return lines * pt * 1.2 * 12700 <= int(box.height)


def place_wrapup_slides(prs):
    """Move each wrap-up slide to its place in the story: momentum after
    the highlights, the region slides where the delivery breakdown and the
    market breakdown stood, the roadmap right after the takeaways (which
    build_report_deck has already moved to the end)."""
    def keys():
        return {slide_map.notes_key(s): i for i, s in enumerate(prs.slides)}

    k = keys()
    order = [("report:momentum", ["report:highlights_combined", "report:highlights"]),
             ("report:delivery_by_region", ["report:delivery_breakdown", "report:delivery_recap",
                                            "report:momentum", "report:highlights"]),
             ("report:region_performance", ["report:delivery_by_region",
                                            "report:delivery_breakdown", "report:delivery_recap",
                                            "report:momentum", "report:highlights"]),
             ("report:branch_response", ["report:region_performance"]),
             ("report:zip_plan", ["report:zip_analysis"])]
    for key, anchors in order:
        if key not in k:
            continue
        anchor = next((a for a in anchors if a in k), None)
        if anchor is None:
            continue
        ra.move_slide_after(prs, k[key], k[anchor])
        k = keys()
    if "report:roadmap" in k and "report:takeaways" in k:
        ra.move_slide_to_end(prs, k["report:roadmap"])
