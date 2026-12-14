"""Charts for the group report deck, drawn with Pillow like the rest of the
report's charts (report_charts.py)."""
from PIL import Image, ImageDraw

import report_charts as rc

_NAVY = (0, 9, 70, 255)
_LAVENDER = (153, 153, 255, 255)
_GREY = (107, 114, 128, 255)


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
