"""A blank table cell is drawn at the row's own type size -- offline, no
PowerPoint needed.

PowerPoint sizes a paragraph with no text by its end mark. It ignores the
size on an empty run, and with no sized end mark it draws the line at its
18pt default. So a blank cell (a week nobody bought spots in) held its row
open at 21.6pt however small the table's type was: the sizer measured one
6pt line and reserved 14.4pt, PowerPoint drew 21.6pt, and the schedule
table ran into the block below it (the broadcast schedule's subtotal row,
found 2026-12-07 by tests/validate_text_metrics.py, present since the
sizer first tightened that row on 2026-08-11).

The expectation here is PowerPoint's rule, not the sizer's output: every
blank paragraph in a sized table must carry an end mark no larger than the
largest type in its row. tests/validate_text_metrics.py is the half that
asks PowerPoint itself.

    python tests/test_blank_cell_size.py
"""
import copy
import os
import sys
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)

import assembly                                # noqa: E402
import db                                      # noqa: E402
import wideorbit                               # noqa: E402
from pptx import Presentation                   # noqa: E402
from pptx.oxml.ns import qn                     # noqa: E402
from pptx.util import Inches, Pt                # noqa: E402

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}{'  -- ' + str(detail) if detail else ''}")
        failures.append(label)


def blank_cells_over_row_type(table):
    """[(row, column, blank pt, row pt)] for every blank paragraph PowerPoint
    would draw larger than the largest type in its row."""
    over = []
    for r, row in enumerate(table.rows):
        sizes = [run.font.size.pt for cell in row.cells
                 for para in cell.text_frame.paragraphs
                 for run in para.runs if run.text and run.font.size]
        if not sizes:
            continue
        for c, cell in enumerate(row.cells):
            for para in cell.text_frame.paragraphs:
                pt = assembly.blank_paragraph_pt(para)
                if pt is not None and pt > max(sizes):
                    over.append((r, c, pt, max(sizes)))
    return over


def check_one_cell():
    print("\nA blank cell, tightened")
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    table = slide.shapes.add_table(1, 3, Inches(1), Inches(1), Inches(6), Inches(0.3)).table

    # Text, then emptied the way _set_cell empties it: the run stays, its
    # text is "". This is the shape a week with no spots has.
    blank = table.cell(0, 0)
    blank.text_frame.paragraphs[0].add_run().text = "x"
    blank.text_frame.paragraphs[0].runs[0].font.size = Pt(12)
    assembly._set_cell(table, 0, 0, "")
    para = blank.text_frame.paragraphs[0]
    check("before: an empty run and no end mark is drawn at PowerPoint's default",
          assembly.blank_paragraph_pt(para) == assembly.POWERPOINT_DEFAULT_PT,
          assembly.blank_paragraph_pt(para))

    assembly._tighten_cell_paragraphs(blank, 6, force=True)
    end = para._p.find(qn("a:endParaRPr"))
    check("after: the blank paragraph has an end mark at the row's size",
          end is not None and end.get("sz") == "600",
          None if end is None else end.attrib)
    check("the end mark is the paragraph's last element",
          end is not None and para._p[-1] is end)
    check("the empty run is kept, so a later fill still finds it", len(para.runs) == 1)

    # A cell with text is left as it was: no end mark is added for it.
    full = table.cell(0, 1)
    full.text_frame.paragraphs[0].add_run().text = "WUSA"
    assembly._tighten_cell_paragraphs(full, 6, force=True)
    check("a cell with text gets no end mark added",
          full.text_frame.paragraphs[0]._p.find(qn("a:endParaRPr")) is None)
    check("and reports no blank size", assembly.blank_paragraph_pt(full.text_frame.paragraphs[0]) is None)

    # No size asked for (the callers that only strip padding): nothing added.
    bare = table.cell(0, 2)
    bare.text_frame.paragraphs[0].add_run().text = ""
    assembly._tighten_cell_paragraphs(bare)
    check("no size given: the paragraph is left alone",
          bare.text_frame.paragraphs[0]._p.find(qn("a:endParaRPr")) is None)

    # An end mark that is already there is resized, not doubled.
    assembly._tighten_cell_paragraphs(blank, 8, force=True)
    ends = para._p.findall(qn("a:endParaRPr"))
    check("a second pass resizes the one end mark", len(ends) == 1 and ends[0].get("sz") == "800",
          [e.attrib for e in ends])


def synthetic_schedule(programs=12, weeks=20):
    """A schedule with hiatus weeks: weeks 2, 5 and 6 of every ten carry no
    spots in any program, so the subtotal row has blank week cells."""
    start = date(2026, 9, 7)
    all_weeks = [start + timedelta(days=7 * i) for i in range(weeks)]
    dark = {i for i in range(weeks) if i % 10 in (1, 4, 5)}
    rows = []
    for p in range(programs):
        spots = {w: 1 for i, w in enumerate(all_weeks) if i not in dark and (i + p) % 4 == 0}
        total = sum(spots.values())
        rows.append(wideorbit.ScheduleRow(
            station="WQAT", time="Su 1:00p-4:15p", days="",
            program=f"QA-TEST Football Game {p + 1}", length=":30", rate=2500.0,
            spots_per_week=spots, total_spots=total, impressions=40000.0 * total,
            demo="A25-54"))
    total_spots = sum(r.total_spots for r in rows)
    summary = wideorbit.ScheduleSummary(
        flight_start=all_weeks[0], flight_end=all_weeks[-1] + timedelta(days=6),
        total_spots=total_spots, gross_cost=sum(r.cost for r in rows),
        impressions=sum(r.impressions for r in rows), demo_label="A25-54", station="WQAT")
    return wideorbit.Schedule(rows=rows, summary=summary, source_format="synthetic",
                              source_name="qa-test", flight_weeks=all_weeks,
                              week_header_style="date")


def check_schedule_slides():
    print("\nA broadcast schedule with weeks nobody bought")
    master, _, _ = db.master_deck(str(REPO / "TEGNA_MASTER_DECK_v1_1.pptx"))
    selections = copy.deepcopy(assembly.SELECTIONS)
    selections["preset"] = "standard"
    selections["market"] = "DC"
    selections["products"] = dict(selections["products"])
    selections["products"]["total_tv"] = True
    selections["broadcast_schedule_imported"] = True
    prs, _, _ = assembly.build_presentation(master, selections)
    assembly.build_broadcast_schedule_slides(
        prs, synthetic_schedule(), "QA-TEST schedule", "full_flight", True)

    tables = []
    for slide in prs.slides:
        shape = assembly._find_table_shape(slide)
        if shape is None or "QA-TEST Football" not in assembly.slide_map.extract_slide_text(slide):
            continue
        tables.append(shape.table)
    check("the schedule slides were built", len(tables) >= 2, len(tables))

    blank_cells = sum(1 for t in tables for row in t.rows for cell in row.cells
                      if not cell.text.strip())
    check("the fixture really has blank cells", blank_cells > 50, blank_cells)
    totals_blank = [sum(1 for cell in list(t.rows[len(t.rows) - 1].cells)[5:] if not cell.text.strip())
                    for t in tables]
    check("including blank week cells in a subtotal row", max(totals_blank) >= 3, totals_blank)

    over = [(i, *hit) for i, t in enumerate(tables) for hit in blank_cells_over_row_type(t)]
    check("no blank cell is drawn larger than its row's type", not over,
          f"{len(over)} cell(s), first (table, row, column, blank pt, row pt): {over[:3]}")


def main():
    check_one_cell()
    check_schedule_slides()
    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
