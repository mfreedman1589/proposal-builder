"""The community college review fixes against the real exports (local only:
client data, in the gitignored tests/fixtures/college/). The synthetic
version CI runs is tests/test_college_report_fixes.py.

    python tests/test_college_report_real.py

Builds the report through tests/regen_college_report.py with the rep's
logged draft (no Claude call), then checks each review item against the
exports and, where the rep's hand-revised deck states the answer (the ZIP
areas, the game count, the tables), against that deck -- read at run time,
so no client text lives in this file.
"""
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
os.chdir(REPO)
os.environ["PROPOSAL_BUILDER_TEST_MODE"] = "1"

FIXTURES = REPO / "tests" / "fixtures" / "college"
NEEDED = ("attribution.xlsx", "sports_attribution.xlsx", "delivery.xlsx", "revised.pptx",
          "logged_report.json", "inputs.json")
failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}" + (f"  -- {str(detail)[:300]}" if detail else ""))


def slides(path):
    from pptx import Presentation
    out = []
    for slide in Presentation(str(path)).slides:
        texts, tables = [], []
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text.strip():
                texts.append(shape.text_frame.text.strip())
            if shape.has_table:
                tables.append([[c.text for c in r.cells] for r in shape.table.rows])
        out.append({"text": " | ".join(texts), "tables": tables})
    return out


def table_after(deck, title):
    """The first table on the slide whose text starts with `title`."""
    for s in deck:
        if s["text"].startswith(title) and s["tables"]:
            return s["tables"][0]
    return None


def main():
    if not all((FIXTURES / n).exists() for n in NEEDED):
        print("SKIP -- the community college fixtures aren't present")
        return 0
    import attribution_import as ai
    import report_assembly as ra
    import regen_college_report as regen

    out, facts, _draft, _review = regen.build(out_name="test_regenerated.pptx")
    deck, revised = slides(out), slides(FIXTURES / "revised.pptx")
    a = ai.parse_attribution_export(str(FIXTURES / "attribution.xlsx"))
    s = ai.parse_attribution_export(str(FIXTURES / "sports_attribution.xlsx"), slot="sports")
    d = ai.parse_delivery_export(str(FIXTURES / "delivery.xlsx"))
    all_text = " ".join(x["text"] + " " + " ".join(c for t in x["tables"] for r in t for c in r)
                        for x in deck)

    print("1. Maturity")
    e = facts["export"]
    check("data to Oct 31 pulled Nov 23: mature", e["accrual_complete"], e)
    check("no 'will rise' / 'still arriving' on the deck",
          "will rise" not in all_text and "still arriving" not in all_text)

    print("\n2. No full-flight goal comparisons")
    check("no flight-goal tile", "flight goal" not in all_text.lower())
    check("no delivered-vs-booked tile", "Delivered vs. booked" not in all_text)
    recap = next(x for x in deck if x["text"].startswith("Delivery Recap"))
    rev_recap = next(x for x in revised if x["text"].startswith("Delivery Recap"))
    check("CTV share tile as the revised deck shows it",
          "99.98%" in recap["text"] and "99.98%" in rev_recap["text"])
    check("pacing prorated to the data's last day", "is on pace" in recap["text"], recap["text"])

    print("\n3. Games")
    ls = d.live_sports
    check("40 games (29 network-only rows aren't games)", len(ls.games()) == 40, len(ls.games()))
    sports = next(x for x in deck if x["text"].startswith("Live Sports Delivery"))
    rev_sports = next(x for x in revised if x["text"].startswith("Live Sports Delivery"))
    check("the games tile matches the revised deck's",
          "Live games: 15 NFL, 25 college football" in sports["text"]
          and "Live games: 15 NFL, 25 college football" in rev_sports["text"])
    events = [r[1] for r in sports["tables"][0][1:]]
    rev_events = [r[1] for r in rev_sports["tables"][0][1:]]
    check("game rows and the total row match the revised deck", events == rev_events,
          list(zip(events, rev_events)))

    print("\n4. Market names")
    check("one merged market, no DMA code",
          ra.live_sports_market_label(ls) == "Washington, DC" and "(511)" not in all_text)

    print("\n5. Page groups")
    kp = ra.key_pages_facts(ra.with_vertical(a, "education"))
    groups = [r["group"] for r in kp["rows"]]
    rev_groups = [r[0] for r in table_after(revised, "Where Visitors Went")[1:]]
    check("the revised deck's page groups", groups == rev_groups, (groups, rev_groups))
    check("no banking wording on the deck",
          not any(w in all_text for w in ("Personal product research", "Existing customer service",
                                          "the business up by name")))
    check("highlights and key pages share one grouping",
          {st["step"] for st in facts["goal_path"]} <= set(groups))

    print("\n6. Page labels")
    labels = [r["label"] for r in ra.page_rows(a)[:20]]
    check("no bare folder label in the top pages", not any(
        len(l) <= 4 and l.isalpha() for l in labels), labels)

    print("\n7. Periods")
    check("sports slides use the sports export's data dates",
          ra.sports_flight(s, d) == ra.report_period(a, d), ra.sports_flight(s, d))
    check("same period, unique visitor rates side by side",
          facts["campaign_comparison"]["same_period"]
          and "Unique visitor rate" in str(next(x for x in deck
                                                if x["text"].startswith("How They Work Together"))))

    print("\n8. Recommendation facts")
    aud = facts["audiences_compared"]
    check("the two English audiences respond evenly",
          len(aud["responding_evenly"]) == 1, aud["responding_evenly"])
    check("the Spanish line ended", any(x["ended"] for x in aud["audiences"]))
    check("overlap unknown", facts["visitor_overlap_unknown"])

    print("\n9. Slides")
    titles = [x["text"].split(" | ")[0] for x in deck]
    check("one audience slide, Creative Performance right after it",
          "Website Attribution" not in titles
          and titles.index("Creative Performance") == titles.index("How the Audiences Compare") + 1,
          titles)
    creative = [r[0] for r in table_after(deck, "Creative Performance")[1:]]
    rev_creative = [r[0] for r in table_after(revised, "Creative Performance")[1:]]
    check("creative rows in the revised deck's order (names may differ in punctuation)",
          [c.replace(":", "") for c in creative] == [c.replace(":", "") for c in rev_creative],
          (creative, rev_creative))

    print("\n10. Footnote")
    check("no 'differs from the ... delivered' footnote", "differs" not in all_text)

    print("\n11. ZIP areas")
    zips = [r[:2] for r in table_after(deck, "Where Visitors Came From")[1:]]
    rev_zips = [r[:2] for r in table_after(revised, "Where Visitors Came From")[1:]]
    # The table is ranked by attributed impressions since 2026-12-17, so its
    # rows are compared by ZIP: every ZIP both tables show names the same area.
    now_areas, rev_areas = dict(map(tuple, zips)), dict(map(tuple, rev_zips))
    shared = set(now_areas) & set(rev_areas)
    check("ZIP areas match the revised deck", len(shared) >= 5
          and all(now_areas[z] == rev_areas[z] for z in shared), (zips, rev_zips))

    print("\n12. Client-facing names")
    check("no RFPID or RFPI on any slide", "RFPI" not in all_text)
    check("sports package names are plain",
          "Live NFL" in sports["text"] and "Live College Football" in sports["text"]
          and "PREM TV" not in all_text)
    recap_slide = deck[0]["text"]
    check("recap audiences: no 'Live Sports' audience, sports viewers named",
          "Live NFL & college football viewers" in recap_slide
          and "| Live Sports |" not in recap_slide, recap_slide)
    # Code-written surfaces only: the replayed draft is the rep's original,
    # written before the facts carried plain names.
    cells = " ".join(c for x in deck for t in x["tables"] for r in t for c in r) + " " + recap_slide
    check("segment names in plain language", "Govt" not in cells and "Intender," not in cells)

    print()
    print(f"{len(failures)} failure(s)" if failures else "All checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
