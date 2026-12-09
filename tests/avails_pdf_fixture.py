"""A synthetic Premion avails PDF, written on demand.

Real avails documents are gitignored and never reach CI. This one is a
QA-TEST document with made-up audiences, RFPI ids, address and figures, laid
out the way the Salesforce export lays a page out: filled rectangles for the
cells, small text inside them. It has two audience blocks:

  page 2 -- an ordinary block, every Product Details cell on one line
  page 3 -- the wrapped layout (first seen on a real document, 2026-12): a
            long audience name narrows the other columns, so the header
            prints "Geography" over "Excluded", the id prints "RFPI" over
            "-9000002", the product "PREM" over "OTT/CTV", and the audience
            and geography each run onto a second line

The expected values below are stated by hand, so a test holds the parser to
them and not to whatever the parser returned.

    from avails_pdf_fixture import avails_path, EXPECTED

No PDF library is used (none is a dependency): the file is written directly,
with the standard Helvetica font, which needs no embedding.
"""
import atexit
import tempfile
from datetime import date
from pathlib import Path

FILENAME = "qa_test_avails_wrapped.pdf"
PAGE_W, PAGE_H = 841.88, 595.28
SMALL, TITLE = 5.2, 13.5

RFPID = "RFPID-900273"
ADVERTISER = "QA-TEST Flooring"
GEO_NAME = "10 mile radius zips 100 Test Rd A Testville Md 20001"
ZIP_LINES = [
    "20001,20002,20003,20004,20005,20006,20007,20008,20009,20010,20011,20012,",
    "20015,20016,20017,20018,20019,20020,20024,20032,20036,20037,",
    "20045,20052",
]
ZIPS = [z for line in ZIP_LINES for z in line.strip(",").split(",")]

AUDIENCE_PLAIN = "(QA-TEST Home Services) AND (HH Income 150K Plus)"
AUDIENCE_WRAPPED = "(QA-TEST Lifestage Mover or Homeowner) AND (HH Income 150K Plus)"

EXPECTED = {
    "rfpid": RFPID,
    "advertiser": ADVERTISER,
    "agency": "Direct - No Agency",
    "flight": (date(2027, 1, 1), date(2027, 1, 31)),
    "total_impressions": 550646,          # 296,255 + 254,391
    "geo_name": GEO_NAME,
    "radius_miles": 10.0,
    "zips": ZIPS,                         # 24, the same list on both pages
    "groups": [
        {"rfpi": "RFPI-9000001", "audience": AUDIENCE_PLAIN, "impressions": 296255},
        {"rfpi": "RFPI-9000002", "audience": AUDIENCE_WRAPPED, "impressions": 254391},
    ],
    "wrapped_page": 3,                    # 1-based, as an error message would name it
}

WHITE, GREEN, HEAD = (1, 1, 1), (0.4, 0.86667, 0.09804), (0.8, 0.8, 1.0)


def _header_page():
    lines = [
        (36, RFPID),
        (60, "This Media Plan is valid for 60 days. Expiration date: 02/06/2027"),
        (90, "Media Plan Details"),
        (110, "Agency Direct - No Agency Total Impressions 550,646"),
        (122, f"Advertiser {ADVERTISER} Advertiser Website qa-test.example"),
        (134, "Flight Start Date 01/01/2027"),
        (146, "Flight End Date 01/31/2027"),
        (170, "Premion Sales Contact QA Tester Billing Calendar Monthly Frequency Cap 8/24"),
        (182, "CoSeller QA Tester"),
        (194, "Attribution Premion Website"),
        (206, "Notes"),
    ]
    return [], [(42, top, 8, text) for top, text in lines]


def _block_page(wrapped, rfpi_digits, audience_lines, impressions):
    """One audience block. Rectangle positions are the export's own, for the
    ordinary and the wrapped page respectively; (x0, top, x1, bottom)."""
    summary_x = ([44.2, 93.9, 144.1, 194.1, 242.3, 418.3, 464.0, 509.8] if wrapped
                 else [44.2, 93.9, 144.1, 194.1, 242.3, 401.4, 447.1, 492.9])
    if wrapped:
        detail_x = [44.2, 90.0, 135.8, 181.5, 227.2, 276.2, 325.8, 520.8, 581.1, 754.9, 800.6]
        detail_bottom, shift = 235.9, 5.3
    else:
        detail_x = [44.2, 90.4, 136.1, 181.9, 227.6, 277.2, 327.4, 525.0, 586.0, 745.2, 790.9]
        detail_bottom, shift = 230.6, 0.0
    zip_x = [44.2, 124.7, 205.2, 285.6, 562.2, 800.6]

    rects = [(42.0, 36.0, 799.9, 423.9 + shift, WHITE),
             (42.0, 55.0, 799.9, 56.5, GREEN),
             (42.0, 132.3, 799.9, 133.8, GREEN),
             (42.0, 249.0 + shift, 799.9, 250.5 + shift, GREEN),
             (42.0, 388.6 + shift, 799.9, 390.1 + shift, GREEN)]

    def band(xs, top, bottom, fill, pad):
        for left, right in zip(xs, xs[1:]):
            rects.append((left - pad, top, right - 3.0 + pad, bottom, fill))

    band(summary_x, 75.7, 95.2, HEAD, 0.0)
    band(summary_x, 97.4, 113.8, WHITE, 0.7)
    band(detail_x, 189.6, 209.1, HEAD, 0.0)
    band(detail_x, 212.1, detail_bottom, WHITE, 0.7)
    band(zip_x, 288.7 + shift, 308.2 + shift, HEAD, 0.0)
    band(zip_x, 310.5 + shift, 370.2 + shift, WHITE, 0.7)

    audience = " ".join(audience_lines)
    text = [(42.0, 39.9, TITLE, "Product Summary"),
            (42.0, 154.6, TITLE, "Product Details"),
            (42.0, 271.3 + shift, TITLE, "Zip Codes")]

    def cells(xs, top, values):
        for left, value in zip(xs, values):
            if value:
                text.append((left + 4.0, top, SMALL, value))

    cells(summary_x, 81.7, ["Product", "Package", "Flight Start Date", "Flight End Date",
                            "Audience Target", "Video Length", "Impressions"])
    cells(summary_x, 103.4, ["PREM OTT/CTV", "PREM TV - RON", "01/01/2027", "01/31/2027",
                             audience, ":15/:30", str(impressions)])

    cells(detail_x, 195.6, ["RFPI", "Exception", "Start Date", "End Date", "Product", "Package",
                            "Geography Included",
                            "Geography" if wrapped else "Geography Excluded",
                            "Audience Target", "Impressions"])
    geo = "Zip Option - " + GEO_NAME
    if wrapped:
        geo_1, geo_2 = geo.rsplit(" ", 1)
        text.append((detail_x[7] + 4.0, 203.0, SMALL, "Excluded"))
        cells(detail_x, 218.1, ["RFPI", "", "", "", "PREM", "PREM TV -", geo_1, "",
                                audience_lines[0], ""])
        cells(detail_x, 221.8, ["", "None", "01/01/2027", "01/31/2027", "", "", "", "", "",
                                f"{impressions:,}"])
        cells(detail_x, 225.5, [f"-{rfpi_digits}", "", "", "", "OTT/CTV", "RON", geo_2, "",
                                audience_lines[1], ""])
    else:
        cells(detail_x, 219.2, [f"RFPI -{rfpi_digits}", "None", "01/01/2027", "01/31/2027",
                                "PREM OTT/CTV", "PREM TV - RON", geo, "", audience,
                                f"{impressions:,}"])

    cells(zip_x, 294.7 + shift, ["RFPI", "Geography", "GEO Target Name", "Included Zip Codes",
                                 "Excluded Zip Codes"])
    for i, line in enumerate(ZIP_LINES):
        text.append((287.9, 315.0 + shift + 7.4 * i, SMALL, line))
    text.append((208.9, 323.7 + shift, SMALL, "Zip Option - 10 mile radius"))
    text.append((48.0, 340.7 + shift, SMALL, f"RFPI -{rfpi_digits}"))
    text.append((208.9, 340.7 + shift, SMALL, "zips 100 Test Rd"))
    text.append((208.9, 357.6 + shift, SMALL, "A Testville Md 20001"))
    return rects, text


def _terms_page():
    return [], [(42, 40, TITLE, "Premion Terms & Conditions"),
                (42, 70, 8, "Standard Terms: QA-TEST document, no terms apply.")]


def _content(rects, text):
    out = []
    for x0, top, x1, bottom, (r, g, b) in rects:
        out.append(f"{r} {g} {b} rg {x0:.2f} {PAGE_H - bottom:.2f} {x1 - x0:.2f} {bottom - top:.2f} re f")
    out.append("0 0 0 rg")
    for x, top, size, value in text:
        value = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        # `top` is where the line's top edge sits; the baseline is ~0.93 em below it.
        out.append(f"BT /F1 {size} Tf {x:.2f} {PAGE_H - top - 0.93 * size:.2f} Td ({value}) Tj ET")
    return "\n".join(out).encode("latin-1")


def build_pdf_bytes():
    half = len(AUDIENCE_WRAPPED.split()) - 1
    wrapped_lines = [" ".join(AUDIENCE_WRAPPED.split()[:half]), AUDIENCE_WRAPPED.split()[-1]]
    pages = [
        _header_page(),
        _block_page(False, "9000001", [AUDIENCE_PLAIN], 296255),
        _block_page(True, "9000002", wrapped_lines, 254391),
        _terms_page(),
    ]
    objects = {1: b"<< /Type /Catalog /Pages 2 0 R >>",
               3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"}
    kids = []
    for i, (rects, text) in enumerate(pages):
        page_id, stream_id = 4 + 2 * i, 5 + 2 * i
        stream = _content(rects, text)
        objects[stream_id] = (b"<< /Length %d >>\nstream\n" % len(stream)) + stream + b"\nendstream"
        objects[page_id] = (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] "
                            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {stream_id} 0 R >>"
                            ).encode("latin-1")
        kids.append(f"{page_id} 0 R")
    objects[2] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode("latin-1")

    out = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for number in sorted(objects):
        offsets[number] = len(out)
        out += b"%d 0 obj\n" % number + objects[number] + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n" % (len(objects) + 1)
    out += b"0000000000 65535 f \n"
    for number in sorted(objects):
        out += b"%010d 00000 n \n" % offsets[number]
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


_tmp = None


def avails_path():
    """Path to the synthetic PDF, written once per process into a temp
    folder that is removed at exit."""
    global _tmp
    if _tmp is None:
        _tmp = tempfile.TemporaryDirectory(prefix="qa_test_avails_")
        atexit.register(_tmp.cleanup)
        (Path(_tmp.name) / FILENAME).write_bytes(build_pdf_bytes())
    return Path(_tmp.name) / FILENAME
