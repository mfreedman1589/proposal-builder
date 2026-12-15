"""Charts for the group report deck, drawn with Pillow like the rest of the
report's charts (report_charts.py)."""
from PIL import Image, ImageDraw

import report_charts as rc

_NAVY = (0, 9, 70, 255)
_LAVENDER = (153, 153, 255, 255)
_GREY = (107, 114, 128, 255)
_GREEN = (0, 150, 94, 255)
_PALE = (214, 217, 224, 255)


def render_store_bars(labels, values, median, width_emu, height_emu, value_labels=None):
    """Every store's attributed rate as a horizontal bar against the group
    median (a dashed line, labelled). Bars at or above the median are navy,
    below it lavender. A bar more than twice the third-highest is cut short
    with a break mark; its label still shows the full rate. The median line
    never crosses a value label. Returns (png, names of the shortened bars)."""
    rows = [(label, value) for label, value in zip(labels, values) if value is not None]
    if len(rows) < 2:
        return None, []
    shown = value_labels or [f"{v * 100:.2f}%" for _l, v in rows]
    width_px, height_px = rc.region_pixels(width_emu, height_emu)
    img = Image.new("RGBA", (width_px, height_px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    n = len(rows)
    header_h = int(height_px * 0.07) if median else 0
    row_h = (height_px - header_h) / n
    font = rc._font(max(13, min(24, int(row_h * 0.52))))
    names = [rc._truncate_label(draw, rc._txt(label), font, width_px * 0.40) for label, _v in rows]
    label_w = max(draw.textlength(name, font=font) for name in names) + 16
    value_w = max(draw.textlength(text, font=font) for text in shown) + 14
    ranked = sorted((v for _l, v in rows), reverse=True)
    cap = max(ranked[2] * 2, median * 2 if median else 0) if n >= 4 else ranked[0]
    cap = min(cap, ranked[0]) or ranked[0] or 1
    area = max(20, width_px - label_w - value_w - 8)
    median_x = label_w + area * min(median, cap) / cap if median else None
    shortened = []
    for i, ((label, value), name, text) in enumerate(zip(rows, names, shown)):
        y = header_h + row_h * i + row_h / 2
        half = row_h * 0.30
        color = _NAVY if median is None or value >= median else _LAVENDER
        draw.text((4, y), name, font=font, fill=_NAVY, anchor="lm")
        clipped = value > cap * 1.0001
        bar = max(3, area * min(value, cap) / cap)
        draw.rectangle([label_w, y - half, label_w + bar, y + half], fill=color)
        if clipped:
            shortened.append(label)
            x = label_w + bar * 0.86
            draw.polygon([(x, y - half - 2), (x + 10, y - half - 2), (x + 4, y + half + 2),
                          (x - 6, y + half + 2)], fill=(255, 255, 255, 255))
        # A value label the median line would run through sits just right of
        # the line instead, so the line never crosses a figure.
        text_x = label_w + bar + 7
        if median_x is not None and text_x - 5 <= median_x <= text_x + draw.textlength(
                text, font=font) + 5:
            text_x = median_x + 8
        draw.text((text_x, y), text, font=font, fill=_NAVY, anchor="lm")
    if median:
        x = median_x
        rc._dashed_line(draw, (x, header_h), (x, height_px - 2), _GREY, width=2)
        draw.text((x + 6, header_h / 2), f"Median {median * 100:.2f}%", font=font, fill=_GREY,
                  anchor="lm")
    return rc._png(img), shortened


def render_month_bars(months, width_emu, height_emu, decimals=1):
    """The attributed rate for every month of a campaign-to-date period, one
    bar per month with its rate above it. A month off air has no bar: the
    run of such months is bracketed and labelled "Off air", so the gap reads
    as a gap and never as a zero. A modeled month is drawn lighter. `months`
    is account_stores.monthly_series. Returns the png, or None with fewer
    than two months on air."""
    on_air = [m for m in months if m["rate"] is not None]
    if len(on_air) < 2:
        return None
    width_px, height_px = rc.region_pixels(width_emu, height_emu)
    img = Image.new("RGBA", (width_px, height_px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    n = len(months)
    slot = width_px / n
    font = rc._font(max(13, min(26, int(slot * 0.26))))
    small = rc._font(max(12, min(22, int(slot * 0.22))))
    top, bottom = int(height_px * 0.12), int(height_px * 0.84)
    peak = max(m["rate"] for m in on_air) or 1
    years = {m["month"].year for m in months}
    for i, m in enumerate(months):
        x0, x1 = slot * i + slot * 0.16, slot * (i + 1) - slot * 0.16
        label = m["month"].strftime("%b") + (f" '{m['month']:%y}" if len(years) > 1 else "")
        draw.text(((x0 + x1) / 2, bottom + 8), label, font=small,
                  fill=_NAVY if m["rate"] is not None else _GREY, anchor="ma")
        if m["rate"] is None:
            continue
        y = bottom - (bottom - top) * m["rate"] / peak
        draw.rectangle([x0, y, x1, bottom], fill=_LAVENDER if m["modeled"] else _NAVY)
        draw.text(((x0 + x1) / 2, y - 6), f"{m['rate'] * 100:.{decimals}f}%", font=font, fill=_NAVY,
                  anchor="mb")
    draw.line([(0, bottom), (width_px, bottom)], fill=_GREY, width=2)
    # Each run of months off air: a dashed bracket with one label.
    i = 0
    while i < n:
        if months[i]["rate"] is not None:
            i += 1
            continue
        j = i
        while j + 1 < n and months[j + 1]["rate"] is None:
            j += 1
        x0, x1 = slot * i + slot * 0.2, slot * (j + 1) - slot * 0.2
        y = bottom - (bottom - top) * 0.22
        rc._dashed_line(draw, (x0, y), (x1, y), _GREY, width=2)
        draw.text(((x0 + x1) / 2, y - 6), "Off air", font=small, fill=_GREY, anchor="mb")
        i = j + 1
    return rc._png(img)


def render_page_view_bars(rows, width_emu, height_emu):
    """Each store's site page views as one stacked bar: new vehicle pages,
    used vehicle pages, every other page, then service and parts pages in
    green with their count beside the bar. `rows` is [{"name", "page_views",
    "new_views", "used_views", "service_views"}]. Returns the png, or None
    with fewer than two stores or no page views."""
    rows = [r for r in rows if r["page_views"]]
    if len(rows) < 2:
        return None
    width_px, height_px = rc.region_pixels(width_emu, height_emu)
    img = Image.new("RGBA", (width_px, height_px), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    n = len(rows)
    legend_h = int(height_px * 0.16)
    row_h = (height_px - legend_h) / n
    font = rc._font(max(13, min(24, int(row_h * 0.46))))
    names = [rc._truncate_label(draw, rc._txt(r["name"]), font, width_px * 0.30) for r in rows]
    label_w = max(draw.textlength(name, font=font) for name in names) + 16
    notes = [f"{r['service_views']:,} service" if r["service_views"] else "" for r in rows]
    note_w = max(draw.textlength(text, font=font) for text in notes) + 14
    area = max(20, width_px - label_w - note_w - 8)
    peak = max(r["page_views"] for r in rows)
    for i, (r, name, note) in enumerate(zip(rows, names, notes)):
        y = legend_h + row_h * i + row_h / 2
        half = row_h * 0.30
        draw.text((4, y), name, font=font, fill=_NAVY, anchor="lm")
        other = r["page_views"] - r["new_views"] - r["used_views"] - r["service_views"]
        x = label_w
        for value, color in ((r["new_views"], _NAVY), (r["used_views"], _LAVENDER),
                             (other, _PALE), (r["service_views"], _GREEN)):
            if value <= 0:
                continue
            w = max(4 if color == _GREEN else 1, area * value / peak)
            draw.rectangle([x, y - half, x + w, y + half], fill=color)
            x += w
        if note:
            draw.text((x + 7, y), note, font=font, fill=_GREEN, anchor="lm")
    x = label_w
    for text, color in (("New vehicle pages", _NAVY), ("Used vehicle pages", _LAVENDER),
                        ("Other pages", _PALE), ("Service and parts pages", _GREEN)):
        size = int(legend_h * 0.38)
        top = (legend_h - size) / 2 - 2
        draw.rectangle([x, top, x + size, top + size], fill=color)
        draw.text((x + size + 6, top + size / 2), text, font=font, fill=_NAVY, anchor="lm")
        x += size + 6 + draw.textlength(text, font=font) + 26
    return rc._png(img)
