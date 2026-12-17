"""report_charts.py -- chart/map PNGs for the attribution report deck.

Pillow-only rendering -- no Streamlit, no DB, and deliberately no new
pinned dependency (matplotlib isn't in requirements.txt and this project's
existing chart/map feature, targeting_map.py, already established "Pillow
alone, no filesystem font lookup" as the house convention for exactly this
kind of rendering -- see CLAUDE.md's Zip/map builder note). Every image is
rendered at the real EMU footprint of its named template region
(ChartRegion/MapRegion), converted to inches and then to pixels at
PRINT_DPI, never a screen-preview default -- because these slides get
copied into proposal decks later (create-case-study-from-report, the slide
vault) and have to hold up printed. This is also why ATTRIBUTION_REPORT_
PLAN.md rules out native pptx charts for this deck: an image survives a
cross-deck slide copy the way a live pptx chart object never does (see
CLAUDE.md's case-study-copying rules -- "a chart is not a leaf").
"""
import io

from PIL import Image, ImageDraw, ImageFont

import targeting_map

PRINT_DPI = 200
_EMU_PER_INCH = 914400
_BAR_COLOR = (0, 9, 70, 255)       # navy 000946, this deck's own header color


def region_pixels(width_emu, height_emu, dpi=PRINT_DPI):
    """(width_px, height_px) for a named template region at print DPI."""
    return (max(1, round(width_emu / _EMU_PER_INCH * dpi)),
            max(1, round(height_emu / _EMU_PER_INCH * dpi)))


def _font(size):
    return ImageFont.load_default(size=size)


def _txt(text):
    """Pillow's built-in font has no en/em dash glyph (it draws a box), so a
    label like "Aug 2–8" is drawn with a plain hyphen."""
    return str(text).replace("–", "-").replace("—", "-")


# A design rule (item 7, 2026-09-22 review): the label column never eats
# more than this fraction of the chart's own width, so the bars themselves
# always have room to read regardless of how long a (cleaned) creative name
# still is. A label that would need more is truncated with an ellipsis
# instead (`_truncate_label`) -- never shrunk below the font floor already
# in force below, and never left to overflow the canvas or crush the bars
# to nothing.
_BAR_LABEL_MAX_WIDTH_FRACTION = 0.42


def _truncate_label(draw, text, font, max_width):
    """`text`, or the longest prefix of it (plus "...") that fits within
    `max_width` at `font` -- binary search over character count, since
    Pillow has no built-in "fit to width" primitive. Returns "..." itself
    in the (pathological, never seen on a real label) case where even that
    doesn't fit, rather than an empty string."""
    if draw.textlength(text, font=font) <= max_width:
        return text
    ellipsis = "..."
    lo, hi, best = 0, len(text), ellipsis
    while lo < hi:
        mid = (lo + hi + 1) // 2
        candidate = text[:mid].rstrip() + ellipsis
        if draw.textlength(candidate, font=font) <= max_width:
            best = candidate
            lo = mid
        else:
            hi = mid - 1
    return best


def render_bar_chart(labels, values, width_emu, height_emu, value_labels=None,
                     color=_BAR_COLOR):
    """A horizontal bar chart PNG (bytes), one bar per (label, value) pair,
    sized to a named ChartRegion's own EMU footprint. Draws exactly the
    rows it's given -- no ranking or filtering of its own; the caller
    (report_assembly) has already picked what belongs on the chart. A
    label too long to read at this chart's size is truncated with an
    ellipsis (`_truncate_label`, item 7) -- the one exception to "draws
    exactly what it's given," since an unreadable or canvas-overflowing
    label serves nobody. `value_labels`, if given, is one already-formatted
    string per bar (e.g. "1.36%") drawn at the end of its bar -- never
    recomputed here from the raw value, so the chart can never disagree
    with the table showing the same rows. None when there's nothing to
    plot, matching assembly.place_targeting_map's own "nothing to draw"
    convention.
    """
    if not labels or not values:
        return None
    width_px, height_px = region_pixels(width_emu, height_emu)
    img = Image.new("RGBA", (width_px, height_px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    n = len(labels)
    font_size = max(10, min(16, int(height_px / n * 0.32)))
    font = _font(font_size)
    row_h = height_px / n
    bar_h = row_h * 0.5
    # A consistent left margin, item 5's "same padding on all four sides"
    # applied here too -- a row label drawn flush at x=0 isn't clipped
    # (left-anchored text only grows rightward), but it touched the image
    # edge with no breathing room at all.
    left_margin = 4
    max_label_w = width_px * _BAR_LABEL_MAX_WIDTH_FRACTION
    display_labels = [_truncate_label(draw, _txt(label), font, max_label_w) for label in labels]
    label_w = max(draw.textlength(label, font=font) for label in display_labels) + 14
    max_value = max(values) or 1
    value_label_w = (max(draw.textlength(str(v), font=font) for v in value_labels) + 10
                     if value_labels else 0)
    bar_area_w = max(10, width_px - left_margin - label_w - value_label_w - left_margin)
    for i, (label, value) in enumerate(zip(display_labels, values)):
        y_center = row_h * i + row_h / 2
        top, bottom = y_center - bar_h / 2, y_center + bar_h / 2
        draw.text((left_margin, y_center), label, font=font, fill=color, anchor="lm")
        bar_w = max(2, bar_area_w * (value / max_value)) if value else 2
        left = left_margin + label_w
        draw.rectangle([left, top, left + bar_w, bottom], fill=color)
        if value_labels:
            draw.text((left + bar_w + 6, y_center), _txt(value_labels[i]), font=font,
                      fill=color, anchor="lm")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


_SERIES_COLORS = ((153, 153, 255, 255), _BAR_COLOR)   # lavender (the titles'), navy


def render_grouped_bar_chart(groups, series, width_emu, height_emu):
    """Vertical bars, one cluster per group and one bar per series, each
    labelled with its own value -- the audience slide's "share of delivery
    vs share of response" (multi-audience bank review, 2026-11). `groups`
    are the cluster labels; `series` is [(legend label, [fraction per
    group])]. Fractions are drawn as whole percents. None with nothing to
    draw."""
    if not groups or not series:
        return None
    width_px, height_px = region_pixels(width_emu, height_emu)
    img = Image.new("RGBA", (width_px, height_px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    font = _font(max(12, min(22, int(height_px * 0.045))))
    legend_h = int(height_px * 0.12)
    label_h = int(height_px * 0.10)
    top_pad = int(height_px * 0.10)
    plot_bottom = height_px - legend_h - label_h
    plot_h = plot_bottom - top_pad
    peak = max(max(values) for _name, values in series) or 1
    cluster_w = width_px / len(groups)
    bar_w = cluster_w * 0.7 / len(series)
    draw.line([(0, plot_bottom), (width_px, plot_bottom)], fill=_GRID_COLOR, width=2)
    for g, group in enumerate(groups):
        left = cluster_w * g + cluster_w * 0.15
        for k, (_name, values) in enumerate(series):
            value = values[g]
            h = plot_h * (value / peak)
            x0 = left + k * bar_w + bar_w * 0.06
            x1 = left + (k + 1) * bar_w - bar_w * 0.06
            draw.rectangle([x0, plot_bottom - h, x1, plot_bottom], fill=_SERIES_COLORS[k % 2])
            draw.text(((x0 + x1) / 2, plot_bottom - h - 6), f"{value * 100:.0f}%", font=font,
                      fill=_MUTED, anchor="md")
        center = cluster_w * g + cluster_w / 2
        label = _truncate_label(draw, _txt(group), font, cluster_w * 0.95)
        draw.text((center, plot_bottom + label_h / 2), label, font=font, fill=_MUTED, anchor="mm")
    x = width_px / 2 - sum(draw.textlength(n, font=font) + 60 for n, _v in series) / 2
    y = height_px - legend_h / 2
    for k, (name, _values) in enumerate(series):
        draw.rectangle([x, y - 8, x + 16, y + 8], fill=_SERIES_COLORS[k % 2])
        draw.text((x + 24, y), _txt(name), font=font, fill=_MUTED, anchor="lm")
        x += draw.textlength(name, font=font) + 60
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _evenly_spaced_indices(n, max_count):
    """Up to `max_count` indices into range(n), evenly spaced, always
    including the first and last -- so a sparse x-axis still anchors the
    chart's real start/end dates rather than an arbitrary subset."""
    if n <= max_count:
        return list(range(n))
    if max_count <= 1:
        return [0]
    step = (n - 1) / (max_count - 1)
    return sorted({round(i * step) for i in range(max_count)})


def render_line_chart(labels, values, width_emu, height_emu, max_ticks=8, axis_suffix=None,
                      color=_BAR_COLOR):
    """A line-chart PNG (bytes) plotting one value per label left-to-right,
    sized to a named ChartRegion's own EMU footprint -- the weekly/monthly
    attributed-rate trend, same Pillow-only, no-new-dependency convention
    as `render_bar_chart`. Draws every point's dot and the connecting line,
    in order -- no sorting, filtering or truncation of the DATA. None when
    there's nothing to plot (fewer than 2 points -- a single point has no
    line to draw), matching `render_bar_chart`'s own "nothing to draw"
    convention.

    **"It's a shape, not a table" (item 7, 2026-09-22 review, a real find
    against a weekly trend spanning 30+ weeks):** no per-point value labels
    any more -- the deck's own table/narrative already state the exact
    figures, and a label crowded onto every one of 30+ points read as
    noise, not signal. The x-axis date/period label is thinned to at most
    `max_ticks` evenly spaced labels (`_evenly_spaced_indices`, always
    including the first and last point) rather than one per point, for the
    same reason. `axis_suffix` ("%"), when given, is drawn once as a small
    caption in the plot's own top-left corner instead of repeated on every
    point -- this chart has no numeric y-axis ticks (a deliberately plain
    sparkline, matching this module's existing house style), so one
    caption is what "labelling the axis" means here.
    """
    if not labels or not values or len(values) < 2:
        return None
    width_px, height_px = region_pixels(width_emu, height_emu)
    img = Image.new("RGBA", (width_px, height_px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    font_size = max(9, min(14, int(height_px * 0.05)))
    font = _font(font_size)
    axis_font = _font(max(8, font_size - 2))
    radius = 4
    n = len(values)

    # Real find, 2026-09-22 review: every edge here used a fixed few-pixel
    # margin (e.g. a bare "6"), not one computed from what actually draws
    # there -- a real render (876x520) showed the first marker cut in
    # half and the first x-axis label ("12/28") losing its leading "1",
    # both because the label is drawn CENTER-anchored on its own point,
    # so a margin smaller than half that label's own width clips it. Each
    # margin below is the real max of everything that can extend past
    # that edge: a marker's own radius, half the first/last tick label's
    # width (center-anchored), and the axis caption's width on the left.
    tick_indices = _evenly_spaced_indices(n, max_ticks)
    tick_labels = [str(labels[i]) for i in tick_indices]
    label_widths = [draw.textlength(t, font=font) for t in tick_labels]
    left_margin = max(radius, label_widths[0] / 2 if label_widths else 0)
    right_margin = max(radius, label_widths[-1] / 2 if label_widths else 0)
    if axis_suffix:
        left_margin = max(left_margin, draw.textlength(axis_suffix, font=axis_font))
    axis_h = (font_size + 2) if axis_suffix else 0
    top_margin = max(radius, axis_h)
    bottom_margin = font_size + 8

    plot_top, plot_bottom = top_margin, height_px - bottom_margin
    plot_left, plot_right = left_margin, width_px - right_margin
    plot_w = max(1, plot_right - plot_left)
    plot_h = max(1, plot_bottom - plot_top)

    lo, hi = min(values), max(values)
    span = (hi - lo) or (abs(hi) or 1)
    step = plot_w / (n - 1)

    def point_xy(i, v):
        x = plot_left + step * i
        y = plot_bottom - ((v - lo) / span) * plot_h
        return x, y

    points = [point_xy(i, v) for i, v in enumerate(values)]
    draw.line(points, fill=color, width=3, joint="curve")
    for x, y in points:
        draw.ellipse([x - radius, y - radius, x + radius, y + radius], fill=color)

    for i in tick_indices:
        x, _y = points[i]
        draw.text((x, plot_bottom + 4), str(labels[i]), font=font, fill=color, anchor="ma")

    if axis_suffix:
        draw.text((0, 0), axis_suffix, font=axis_font, fill=color, anchor="la")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


_GRID_COLOR = (0, 9, 70, 40)
_DARK_FILL = (0, 9, 70, 22)
_MUTED = (90, 96, 120, 255)


def _nice_step(span, max_ticks):
    """A round tick step (1/2/2.5/5 x 10^n) giving at most `max_ticks`."""
    import math
    if span <= 0:
        return 1.0
    raw = span / max(1, max_ticks)
    mag = 10 ** math.floor(math.log10(raw))
    for mult in (1, 2, 2.5, 5, 10):
        if raw <= mult * mag:
            return mult * mag
    return 10 * mag


def render_trend_chart(weeks, width_emu, height_emu, flights=None, compact=False,
                       color=_BAR_COLOR, on_dark=False):
    """The weekly attributed-rate trend (St. James review, 2026-10-09), as a
    PNG: one slot per delivery week, oldest first, each labelled with the
    real days it ran ("Aug 2-8"); a y-axis with percentage values; a shaded,
    labelled band over every dark week, where the line breaks instead of
    pretending the campaign ran; and each flight's name over its own weeks.

    `weeks` is [{"label", "dark", "attributed_rate", "flight"}] -- `flight`
    the 0-based flight index (None with a single flight). `flights` is
    ["Flight 1", ...] or None. `compact` (the one-sheet's mini trend line)
    drops the axis and week labels and keeps the line, the dark band, the
    flight names and the last week's value. None with fewer than 2 on-air
    weeks."""
    on_air = [w for w in weeks if not w.get("dark") and w.get("attributed_rate") is not None]
    if len(on_air) < 2:
        return None
    muted, dark_fill, grid = _MUTED, _DARK_FILL, _GRID_COLOR
    if on_dark:   # the one-sheet's navy sidebar
        color, muted = (255, 255, 255, 255), (200, 205, 225, 255)
        dark_fill, grid = (255, 255, 255, 38), (255, 255, 255, 50)
    width_px, height_px = region_pixels(width_emu, height_emu)
    img = Image.new("RGBA", (width_px, height_px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Sized for the printed slide (200 DPI): ~8pt labels on the full chart,
    # ~7pt on the one-sheet's mini line.
    font_size = (max(16, min(22, int(height_px * 0.085))) if compact
                 else max(18, min(26, int(height_px * 0.045))))
    font = _font(font_size)
    small = _font(max(14, font_size - 2))

    hi = max(w["attributed_rate"] for w in on_air)
    step = _nice_step(hi, 3 if compact else 5)
    top_value = step * (int(hi / step) + 1)
    ticks = [step * i for i in range(int(round(top_value / step)) + 1)]

    def pct_text(v):
        pct = v * 100
        return f"{pct:.0f}%" if abs(pct - round(pct)) < 1e-9 else f"{pct:.1f}%"

    # Up to a dozen weeks, each point carries its own value and the y-axis
    # goes (wrap-up review, 2026-11-30): the labels say what the axis did.
    labelled = not compact and len(on_air) <= 12
    axis_w = 0 if compact or labelled else max(draw.textlength(pct_text(t), font=small)
                                              for t in ticks) + 8
    flight_band_h = (font_size + 6) if flights else 0
    top_margin = flight_band_h + font_size // 2 + 2
    bottom_margin = (font_size + 6) if compact else (font_size * 2 + 10)
    n = len(weeks)
    slot_w = (width_px - axis_w - 4) / n
    plot_left = axis_w + slot_w / 2
    plot_top, plot_bottom = top_margin, height_px - bottom_margin
    plot_h = max(1, plot_bottom - plot_top)

    def x_of(i):
        return plot_left + slot_w * i

    def y_of(v):
        return plot_bottom - (v / top_value) * plot_h

    if not compact and not labelled:
        for t in ticks:
            y = y_of(t)
            draw.line([(axis_w, y), (width_px - 2, y)], fill=grid, width=1)
            draw.text((axis_w - 6, y), pct_text(t), font=small, fill=muted, anchor="rm")

    # Dark weeks: a shaded band and the word "Dark" -- the gap is a fact
    # about the campaign, so the chart says it out loud.
    for i, w in enumerate(weeks):
        if w.get("dark"):
            left, right = x_of(i) - slot_w / 2, x_of(i) + slot_w / 2
            draw.rectangle([left, plot_top, right, plot_bottom], fill=dark_fill)
            draw.text(((left + right) / 2, (plot_top + plot_bottom) / 2), "Dark", font=small,
                      fill=muted, anchor="mm")

    # Still-accruing weeks (the export was pulled within 15 days of their
    # end): hatched and labelled, so a low last point never reads as a fall.
    accruing = [i for i, w in enumerate(weeks) if w.get("accruing") and not w.get("dark")]
    if accruing:
        left, right = x_of(accruing[0]) - slot_w / 2, x_of(accruing[-1]) + slot_w / 2
        step_px = max(8, int(slot_w / 6))
        for x0 in range(int(left) - int(plot_h), int(right), step_px):
            draw.line([(max(x0, left), plot_bottom - max(0, left - x0)),
                       (min(x0 + plot_h, right), plot_bottom - min(plot_h, right - x0))],
                      fill=dark_fill, width=2)
        if not compact and not labelled:
            draw.text(((left + right) / 2, plot_top + font_size // 2), "Still accruing",
                      font=small, fill=muted, anchor="mm")

    # The line, broken at every dark week.
    run = []
    for i, w in enumerate(weeks):
        if w.get("dark") or w.get("attributed_rate") is None:
            if len(run) > 1:
                draw.line(run, fill=color, width=3, joint="curve")
            run = []
            continue
        run.append((x_of(i), y_of(w["attributed_rate"])))
    if len(run) > 1:
        draw.line(run, fill=color, width=3, joint="curve")
    radius = 4 if not compact else 3
    for i, w in enumerate(weeks):
        if not w.get("dark") and w.get("attributed_rate") is not None:
            x, y = x_of(i), y_of(w["attributed_rate"])
            if w.get("accruing"):   # open: this week's figure isn't final
                draw.ellipse([x - radius - 1, y - radius - 1, x + radius + 1, y + radius + 1],
                             outline=color, width=2, fill=(255, 255, 255, 255))
            else:
                draw.ellipse([x - radius, y - radius, x + radius, y + radius], fill=color)
    if labelled:
        last_i = max(i for i, w in enumerate(weeks) if not w.get("dark"))
        for i, w in enumerate(weeks):
            if w.get("dark") or w.get("attributed_rate") is None:
                continue
            x, y = x_of(i), y_of(w["attributed_rate"])
            below = i == last_i and w.get("accruing")
            draw.text((x, y + radius + 5 if below else y - radius - 5),
                      _pct_label(w["attributed_rate"]), font=small, fill=color,
                      anchor="ma" if below else "md")
    if compact:
        last_i = max(i for i, w in enumerate(weeks) if not w.get("dark"))
        x, y = x_of(last_i), y_of(weeks[last_i]["attributed_rate"])
        draw.text((min(x, width_px - 4), y - radius - 2), pct_text(weeks[last_i]["attributed_rate"]),
                  font=small, fill=color, anchor="rd" if x > width_px * 0.8 else "md")

    # Flight names, centered over each flight's own weeks, with a rule.
    if flights:
        for f_index, name in enumerate(flights):
            idx = [i for i, w in enumerate(weeks) if w.get("flight") == f_index]
            if not idx:
                continue
            left, right = x_of(idx[0]) - slot_w / 2 + 4, x_of(idx[-1]) + slot_w / 2 - 4
            draw.line([(left, flight_band_h - 2), (right, flight_band_h - 2)], fill=color, width=2)
            draw.text(((left + right) / 2, flight_band_h - 5), name, font=small, fill=color,
                      anchor="md")

    if not compact:
        for i, w in enumerate(weeks):
            label = _txt(w.get("label") or "")
            max_w = slot_w - 4
            lines = [label]
            if draw.textlength(label, font=small) > max_w and "-" in label:
                head, tail = label.split("-", 1)
                lines = [head + "-", tail]
            for k, text in enumerate(lines):
                draw.text((x_of(i), plot_bottom + 5 + k * (font_size + 1)),
                          _truncate_label(draw, text, small, max_w), font=small,
                          fill=muted if w.get("dark") else color, anchor="ma")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_zip_map(zip_values, width_emu, height_emu, legend_title="Attributed rate",
                   targeted_zips=None, value_format=None, plain_zips=None, thresholds=None,
                   legend=True):
    """The zip slide's choropleth -- zips shaded by attributed rate,
    quantile-binned, via targeting_map.render_choropleth.

    `zip_values` is {zip: attributed_rate}. Returns `(png, missing_zips)` --
    zips with a value but no ZCTA polygon, which the caller reports rather
    than dropping silently. `(None, [])` when there is nothing to plot,
    matching assembly.place_targeting_map's own convention, so the caller
    leaves the template's placeholder region alone.

    `targeted_zips` (ATTRIBUTION_REPORT_PLAN.md Phase 5, optional) is a
    linked proposal's own targeted zip codes, stroked as an outline layer
    over the choropleth -- see `targeting_map.render_choropleth`'s own
    docstring for the composition. None (default) draws exactly the
    visitor-only map this function always drew.

    Requires `market_lookup.install()` for place labels to resolve;
    degrades to a plainer map rather than raising when it hasn't been
    called.
    """
    if not zip_values:
        return None, []
    width_px, height_px = region_pixels(width_emu, height_emu)
    # `plain_zips` are outlined with no shading and never widen the frame
    # (ZIP codes with too little delivery to rate); `thresholds` fixes the
    # bins (the ZIP plan's map colours by group).
    extra = {}
    if plain_zips:
        extra.update(plain_zips=list(plain_zips), frame_plain=False)
    if thresholds:
        extra.update(thresholds=list(thresholds))
    if not legend:
        extra.update(legend=False)
    return targeting_map.render_choropleth(
        zip_values, width_px=width_px, height_px=height_px, legend_title=legend_title,
        targeted_zips=targeted_zips, value_format=value_format, **extra)


# ---------------------------------------------------------------------------
# Wrap-up charts (wrap-up bank review, 2026-11-30)
# ---------------------------------------------------------------------------
_LAVENDER = (153, 153, 255, 255)
_LAVENDER_SOFT = (200, 200, 240, 255)


def _pct_label(fraction):
    v = (fraction or 0.0) * 100
    return f"{v:.2f}%" if v < 1 else f"{v:.1f}%"


def _png(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _k(n):
    n = float(n or 0)
    return f"{n / 1000:.1f}K" if n >= 1000 else f"{n:.0f}"


def _dashed_line(draw, start, end, fill, width=3, dash=10, gap=8):
    import math
    (x0, y0), (x1, y1) = start, end
    length = math.hypot(x1 - x0, y1 - y0) or 1
    step = dash + gap
    for k in range(int(length // step) + 1):
        a = k * step / length
        if a >= 1:
            break
        b = min(1.0, (k * step + dash) / length)
        draw.line([(x0 + (x1 - x0) * a, y0 + (y1 - y0) * a),
                   (x0 + (x1 - x0) * b, y0 + (y1 - y0) * b)], fill=fill, width=width)


def _rotated_text(img, xy, text, font, fill, angle=35):
    """Text drawn at `angle` degrees with its END at `xy` (an x-axis label
    under a bar)."""
    probe = ImageDraw.Draw(img)
    w = int(probe.textlength(text, font=font)) + 4
    h = int(font.size * 1.4) + 4
    tile = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(tile).text((0, h / 2), text, font=font, fill=fill, anchor="lm")
    rotated = tile.rotate(angle, expand=True, resample=Image.BICUBIC)
    x, y = xy
    img.alpha_composite(rotated, (max(0, int(x - rotated.width)), int(y)))


def render_momentum_chart(weeks, width_emu, height_emu, step=None):
    """The momentum slide's left chart: the weekly attributed rate as a line
    (each point labelled; a still-accruing week an open point reached by a
    dashed segment) over bars of average daily impressions, with "About
    32.4K impressions a day" over each side of a delivery step. `weeks` is
    report_wrapup.wrap_weeks' list. None with fewer than 2 rated weeks."""
    rated = [w for w in weeks if w.get("rate") is not None]
    if len(rated) < 2:
        return None
    width_px, height_px = region_pixels(width_emu, height_emu)
    img = Image.new("RGBA", (width_px, height_px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    font = _font(max(18, min(30, int(height_px * 0.052))))
    small = _font(max(16, min(26, int(height_px * 0.046))))
    n = len(weeks)
    legend_h = int(height_px * 0.10)
    label_h = int(height_px * 0.08)
    axis_y = height_px - legend_h - label_h
    bars_h = int(axis_y * 0.36)
    line_top, line_bottom = int(height_px * 0.09), int(axis_y * 0.50)
    slot = width_px / n
    xs = [slot * i + slot / 2 for i in range(n)]
    peak_avg = max((w.get("avg_daily") or 0) for w in weeks) or 1
    for x, w in zip(xs, weeks):
        if w.get("avg_daily"):
            h = bars_h * (w["avg_daily"] / peak_avg)
            draw.rectangle([x - slot * 0.31, axis_y - h, x + slot * 0.31, axis_y],
                           fill=_LAVENDER_SOFT)
    draw.line([(0, axis_y), (width_px, axis_y)], fill=_GRID_COLOR, width=2)
    if step:
        split = next((i for i, w in enumerate(weeks) if w["end"] >= step["date"]), None)
        if split:
            for lo, hi, level in ((0, split, step["before"]), (split, n, step["after"])):
                seg = [w for w in weeks[lo:hi] if w.get("avg_daily")]
                if not seg:
                    continue
                top = axis_y - bars_h * (max(w["avg_daily"] for w in seg) / peak_avg)
                cx = (xs[lo] + xs[hi - 1]) / 2
                draw.text((cx, top - 8), f"About {_k(level)} impressions a day", font=small,
                          fill=_MUTED, anchor="md")
    hi_rate = max(w["rate"] for w in rated)
    lo_rate = min(w["rate"] for w in rated)
    span = (hi_rate - lo_rate) or hi_rate or 1

    def y_of(v):
        return line_bottom - (v - lo_rate) / span * (line_bottom - line_top)

    points = [(xs[i], y_of(w["rate"]), w) for i, w in enumerate(weeks) if w.get("rate") is not None]
    for (x0, y0, _w0), (x1, y1, w1) in zip(points, points[1:]):
        if w1.get("accruing"):
            _dashed_line(draw, (x0, y0), (x1, y1), _BAR_COLOR, width=4)
        else:
            draw.line([(x0, y0), (x1, y1)], fill=_BAR_COLOR, width=4)
    r = max(6, int(height_px * 0.011))
    for i, (x, y, w) in enumerate(points):
        if w.get("accruing"):
            draw.ellipse([x - r, y - r, x + r, y + r], outline=_BAR_COLOR, width=3,
                         fill=(255, 255, 255, 255))
        else:
            draw.ellipse([x - r, y - r, x + r, y + r], fill=_BAR_COLOR)
        below = i == len(points) - 1 and w.get("accruing")
        draw.text((x, y + r + 6 if below else y - r - 6), _pct_label(w["rate"]), font=font,
                  fill=_BAR_COLOR, anchor="ma" if below else "md")
    for x, w in zip(xs, weeks):
        draw.text((x, axis_y + 8), w["label"] + ("*" if w.get("accruing") else ""), font=small,
                  fill=_MUTED, anchor="ma")
    y = height_px - legend_h / 2
    items = [("line", "Attributed rate"), ("bar", "Average daily impressions")]
    total = sum(60 + draw.textlength(t, font=small) + 50 for _kind, t in items)
    x = (width_px - total) / 2
    for kind, text in items:
        if kind == "line":
            draw.line([(x, y), (x + 44, y)], fill=_BAR_COLOR, width=4)
            draw.ellipse([x + 16, y - 6, x + 28, y + 6], fill=_BAR_COLOR)
        else:
            draw.rectangle([x + 6, y - 10, x + 38, y + 10], fill=_LAVENDER_SOFT)
        draw.text((x + 56, y), text, font=small, fill=_MUTED, anchor="lm")
        x += 60 + draw.textlength(text, font=small) + 50
    return _png(img)


def render_week_bars(labels, values, width_emu, height_emu, emphasis=None, rotate=False,
                     on_dark=False):
    """Vertical bars, one per week, each labelled with its value as a
    percent. `emphasis` is one bool per bar: True draws it navy, False
    lavender (the weeks after a delivery step). `rotate` slants the x labels
    for a narrow chart. `on_dark` writes the labels in white (the one-sheet's
    navy sidebar). None with nothing to draw."""
    pairs = [(l, v) for l, v in zip(labels, values) if v is not None]
    if len(pairs) < 2:
        return None
    width_px, height_px = region_pixels(width_emu, height_emu)
    img = Image.new("RGBA", (width_px, height_px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    font = _font(max(16, min(30, int(height_px * 0.065))))
    n = len(labels)
    label_h = int(height_px * (0.24 if rotate else 0.11))
    axis_y = height_px - label_h
    top_pad = int(font.size * 1.6)
    peak = max(v for _l, v in pairs) or 1
    slot = width_px / n
    for i, (label, value) in enumerate(zip(labels, values)):
        x = slot * i + slot / 2
        if value is not None:
            h = (axis_y - top_pad) * (value / peak)
            color = _BAR_COLOR if (emphasis and emphasis[i]) else _LAVENDER
            draw.rectangle([x - slot * 0.3, axis_y - h, x + slot * 0.3, axis_y], fill=color)
            draw.text((x, axis_y - h - 6), _pct_label(value), font=font,
                      fill=(255, 255, 255, 255) if on_dark else _BAR_COLOR, anchor="md")
        muted = (220, 222, 245, 255) if on_dark else _MUTED
        if rotate:
            _rotated_text(img, (x + font.size * 0.3, axis_y + 6), _txt(label), font, muted)
        else:
            draw.text((x, axis_y + 8), _txt(label), font=font, fill=muted, anchor="ma")
    draw.line([(0, axis_y), (width_px, axis_y)], fill=_GRID_COLOR, width=2)
    return _png(img)


def render_group_bars(groups, campaign_rate, width_emu, height_emu):
    """Attributed rate by subgroup, bars grouped under their group's name
    (a rule over each group), sorted within a group by rate; a dashed line
    at the campaign rate, labelled. Bars at or above the campaign rate are
    navy, below it lavender. A bar more than twice the third-highest rate
    is cut short with a break mark (the caller's footnote says so).
    `groups` is zip_groups.subgroup_rollup's list. (png, shortened names)."""
    bars = [(g["group"], s) for g in groups for s in g["subgroups"]]
    if len(bars) < 3:
        return None, []
    width_px, height_px = region_pixels(width_emu, height_emu)
    img = Image.new("RGBA", (width_px, height_px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    gap = 1.0
    n_slots = len(bars) + (len(groups) - 1) * gap
    font = _font(max(14, min(26, int(height_px * 0.05))))
    header_h = int(font.size * 2.4)
    # Axis labels are never cut mid-word (follow-ups, 2026-12-01): the band
    # under the axis grows to hold the longest one, up to 42% of the chart;
    # a label still too long loses whole trailing words. The plot starts far
    # enough in from the left that the first labels don't run off the image
    # (clamped at the edge, they sat on top of each other).
    cos_a, sin_a = 0.819, 0.574           # the labels' 35 degrees
    max_label_h = int(height_px * 0.42)
    names = {}
    for _g, sub in bars:
        text = _txt(sub["subgroup"])
        limit = (max_label_h - 8) / sin_a - font.size
        while draw.textlength(text, font=font) > limit and " " in text:
            text = text.rsplit(" ", 1)[0].rstrip(" ,-/&")
        names[id(sub)] = text
    longest = max(draw.textlength(t, font=font) for t in names.values())
    label_h = max(int(height_px * 0.30),
                  min(max_label_h, int((longest + font.size) * sin_a) + 12))
    axis_y = height_px - label_h
    slot = width_px / n_slots
    pad_left = 0.0
    for _ in range(3):
        slot = (width_px - pad_left) / n_slots
        x_probe, need = pad_left, 0.0
        for gi, g in enumerate(groups):
            for sub in g["subgroups"]:
                reach = (draw.textlength(names[id(sub)], font=font) + 4) * cos_a + font.size * 0.9
                need = max(need, reach - (x_probe + slot / 2 + font.size * 0.5))
                x_probe += slot
            x_probe += slot * gap
        if need <= 1:
            break
        pad_left += need
    # A bar's value label is never wider than its slot: the type comes down
    # to fit (not below 9pt on the slide), and two labels that would still
    # touch are set on different lines.
    px_per_pt = width_px / (width_emu / 12700)
    value_floor = max(10, int(round(9 * px_per_pt)))
    value_font = _font(min(font.size, max(value_floor, int(slot * 0.42))))
    widest = max(draw.textlength(_pct_label(sub["rate"]), font=value_font) for _g, sub in bars)
    while widest > slot * 0.94 and value_font.size > value_floor:
        value_font = _font(value_font.size - 1)
        widest = max(draw.textlength(_pct_label(sub["rate"]), font=value_font)
                     for _g, sub in bars)
    top = header_h + int(font.size * 1.8)
    rates = sorted((s["rate"] for _g, s in bars), reverse=True)
    cap = rates[2] * 2 if len(rates) >= 3 and rates[0] > rates[2] * 2 else rates[0]
    scale_top = (cap * 1.08) or 1
    shortened = []
    top += value_font.size + 2          # room for a value label raised a line

    def y_of(v):
        return axis_y - (axis_y - top) * min(v, scale_top) / scale_top

    x = pad_left
    last_label = None       # (right edge, top, bottom) of the previous bar's value label
    for gi, g in enumerate(groups):
        start_x = x
        for s in g["subgroups"]:
            cx = x + slot / 2
            v = s["rate"]
            y = y_of(min(v, cap))
            above = v >= campaign_rate
            draw.rectangle([cx - slot * 0.32, y, cx + slot * 0.32, axis_y],
                           fill=_BAR_COLOR if above else _LAVENDER)
            if v > cap:
                shortened.append(s["subgroup"])
                by = y + (axis_y - y) * 0.2
                draw.polygon([(cx - slot * 0.42, by + 6), (cx + slot * 0.42, by - 10),
                              (cx + slot * 0.42, by - 2), (cx - slot * 0.42, by + 14)],
                             fill=(255, 255, 255, 255))
            text = _pct_label(v)
            half = draw.textlength(text, font=value_font) / 2
            label_y = y - 6
            if (last_label is not None and cx - half < last_label[0] + 3
                    and label_y - value_font.size < last_label[2]
                    and label_y > last_label[1]):
                label_y = last_label[1] - 2      # the line above its neighbour's
            draw.text((cx, label_y), text, font=value_font,
                      fill=_BAR_COLOR if above else _MUTED, anchor="md")
            last_label = (cx + half, label_y - value_font.size, label_y)
            _rotated_text(img, (cx + font.size * 0.5, axis_y + 4), names[id(s)], font,
                          _BAR_COLOR)
            x += slot
        end_x = x
        draw.line([(start_x + slot * 0.1, header_h - 2), (end_x - slot * 0.1, header_h - 2)],
                  fill=_LAVENDER, width=2)
        # The group's name over its bars: on one line when it fits the
        # group's span (plus the gaps either side), else on two.
        room = end_x - start_x + slot * gap * 0.9
        name = _txt(g["group"]).upper()
        lines = [name]
        if draw.textlength(name, font=font) > room and " " in name:
            words = name.split()
            half = max(1, len(words) // 2)
            lines = [" ".join(words[:half]), " ".join(words[half:])]
        for k, text in enumerate(reversed(lines)):
            text = _truncate_label(draw, text, font, room)
            half = draw.textlength(text, font=font) / 2
            cx = min(max((start_x + end_x) / 2, half + 2), width_px - half - 2)
            draw.text((cx, header_h - 10 - k * (font.size + 2)), text, font=font,
                      fill=_LAVENDER, anchor="md")
        if gi < len(groups) - 1:
            x += slot * gap
    draw.line([(pad_left, axis_y), (width_px, axis_y)], fill=_GRID_COLOR, width=2)
    if campaign_rate:
        y = y_of(campaign_rate)
        _dashed_line(draw, (pad_left, y), (width_px, y), _MUTED, width=2, dash=8, gap=6)
        draw.text((width_px - 4, y - 6), f"Campaign rate {campaign_rate * 100:.2f}%", font=font,
                  fill=_MUTED, anchor="rd")
    return _png(img), shortened
