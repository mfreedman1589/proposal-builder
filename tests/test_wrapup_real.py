"""The wrap-up bank fixes against the real exports, IO and cached draft
(local only: client data, in the gitignored tests/fixtures/wrap_bank/). The
synthetic versions CI runs are tests/test_wrapup_report.py.

    python tests/test_wrapup_real.py

Expected values are the hand-revised target deck's own figures ("the
wrap-up bank fixture (2026-11-30)").
"""
import json
import re
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
os.chdir(REPO)
os.environ["PROPOSAL_BUILDER_TEST_MODE"] = "1"
os.environ["PROPOSAL_BUILDER_TODAY"] = "2026-11-30"

import regen_wrap_bank_report as regen  # noqa: E402

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}" + (f"  -- {str(detail)[:300]}" if detail else ""))


def main():
    if not regen.present() or not (regen.FIXTURES / "io.pdf").exists():
        print("SKIP -- the wrap-up bank fixtures aren't present")
        return 0
    import app
    import report_assembly as ra
    import report_wrapup as rw
    import zip_groups as zg
    from pptx import Presentation
    import slide_map

    a, d, o, g = regen.parsed(True)

    print("C2. The IO's ZIP exhibit, rolled up")
    check("27 branches in 6 regions, two campaigns",
          len({r.subgroup for r in g.rows}) == 27 and len(g.groups) == 6
          and g.campaigns == ["Retail", "Commercial"], (g.groups, g.campaigns))
    roll = zg.group_rollup(g, a.by_zip)
    by = {r["group"]: r for r in roll["rows"]}
    check("totals reconcile with the export: 1,834,175 impressions, 72,413 attributed",
          roll["delivered"] == 1_834_175 and roll["attributed"] == 72_413)
    check("Piedmont 281,178 / 21,165 / 7.53%; Greater Triad 1.12%",
          by["Piedmont"]["delivered"] == 281_178 and by["Piedmont"]["attributed"] == 21_165
          and f"{by['Piedmont']['rate']:.2%}" == "7.53%"
          and f"{by['Greater Triad']['rate']:.2%}" == "1.12%")
    check("High-priority regions 4.69%, Low-priority 1.75%",
          [f"{t['rate']:.2%}" for t in zg.tier_rollup(g, a.by_zip)] == ["4.69%", "1.75%"])
    facts = rw.region_performance_facts(a, g)
    check("the headline: Piedmont and Hampton Roads, 44% of impressions and 70% of the response",
          facts["headline"] == "Piedmont and Hampton Roads delivered 44% of impressions and 70% "
                               "of the response.", facts["headline"])
    b = rw.branch_response_facts(a, g)
    check("strongest around Mineral, Louisa, Charlottesville and Virginia Beach Oceanfront",
          b["headline"] == "Response was strongest around Mineral, Louisa, Charlottesville and "
                           "Virginia Beach Oceanfront.", b["headline"])
    check("seven of 27 branch areas at 1.5x or better", b["strong_count"] == 7 and b["count"] == 27)

    print("\nD1. Momentum")
    m = rw.momentum_facts(a, d, o, "wrap")
    check("rose from 3.87% in launch week to 4.74% in week six",
          f"{m['first']['rate']:.2%}" == "3.87%" and f"{m['peak']['rate']:.2%}" == "4.74%"
          and m["peak_week_number"] == 6)
    check("delivery stepped down on Oct 19 from about 32.4K a day",
          m["step"]["label"] == "Oct 19" and rw.thousands(m["step"]["before"]) == "32.4K")
    check("retargeting click-through from 0.08% to 0.28%",
          f"{m['ctr']['low']['ctr']:.2%}" == "0.08%" and f"{m['ctr']['last']['ctr']:.2%}" == "0.28%")
    check("ten weeks, Sep 15 to Nov 15, the last still accruing",
          [w["label"] for w in m["weeks"]][::9] == ["Sep 15", "Nov 15"] and len(m["weeks"]) == 10
          and m["weeks"][-1]["accruing"] and not m["weeks"][-2]["accruing"])

    print("\nC1, E2, E3, B6")
    tables = rw.region_delivery_tables(d, a, g)
    check("Retail: 735,601 / 219,492 households / 3.4; Commercial: 1,098,575 / 142,229 / 7.7",
          [(t["campaign"], t["total"]["delivered"], t["total"]["households"],
            round(t["total"]["frequency"], 1)) for t in tables]
          == [("Retail", 735_601, 219_492, 3.4), ("Commercial", 1_098_575, 142_229, 7.7)],
          [(t["campaign"], t["total"]) for t in tables])
    sets = {s["label"]: (s["impressions"], s["clicks"]) for s in rw.banner_sets(o, a.client_name)}
    check("banner sets: Commercial v2 496,926 / 977, original 212,296 / 208, Retail 522,923 / 733",
          sets == {"Commercial, v2": (496_926, 977), "Commercial, original": (212_296, 208),
                   "Retail": (522_923, 733)}, sets)
    check("the impressions tile: 3,066,321, streaming TV + retargeting",
          ra.retargeting_combined_impressions(d.delivered_impressions, o)["total"] == 3_066_321)
    check("the geography tile: 27 branches · 6 regions",
          rw.geography_tile_label(g, d) == "27 branches · 6 regions")

    print("\nA. The original draft (every action null) no longer blocks")
    before = json.loads((regen.FIXTURES / "draft_before.json").read_text())
    full = ra.build_facts_payload(a, d, goals=[], ott=o, report_type="wrap", zip_group_map=g,
                                  client_name=a.client_name)
    resolved = app.report_whats_next(before, full, typed=[])
    check("it gets four roadmap cards", len(resolved["roadmap_cards"]) == 4,
          [c["id"] for c in resolved["roadmap_cards"]])

    print("\nThe rebuilt deck")
    out, _summary, _facts, _draft, review = regen.build(live=False, groups=True)
    prs = Presentation(str(out))
    keys = [slide_map.notes_key(s) for s in prs.slides]
    check("the target's slide order",
          keys == ["report:recap", "report:highlights", "report:momentum",
                   "report:delivery_recap", "report:delivery_by_region",
                   "report:region_performance", "report:branch_response",
                   "report:audience_comparison", "report:response_profile", "report:key_pages",
                   # the ZIP plan follows the ZIP slide from the third month (2026-12-17)
                   "report:top_pages", "report:zip_analysis", "report:zip_plan",
                   "report:ott_retargeting",
                   "report:takeaways", "report:roadmap"], keys)
    # One shape per line: a tile and the narrative under it are never one
    # sentence (they read as one while the fifth tile's label held a period).
    sentences = "\n".join(sh.text_frame.text for s in prs.slides for sh in s.shapes
                          if sh.has_text_frame and not sh.text_frame.text.isupper())
    check("B1: nothing says the peak was the last week on air",
          "last week on air" not in sentences)
    check("B2: no impression-basis footnote for a 1-impression difference", "differs" not in sentences)
    check("B9: no em dash in a sentence", "—" not in sentences)
    story = " ".join(sh.text_frame.text for key in ("report:highlights", "report:momentum",
                                                    "report:takeaways")
                     for sh in prs.slides[keys.index(key)].shapes
                     if sh.has_text_frame and not sh.text_frame.text.isupper())
    check("R110: no highlight, takeaway or momentum line names delivery, pacing, weight or "
          "daily impressions",
          not re.search(r"daily (?:delivery|impressions)|average daily|impressions a day|stepped down|"
                        r"pacing|\bweight\b|32[,.]4",
                        story, re.IGNORECASE), story[:600])
    check("R110: the trend takeaway is the rise, then the easing",
          "climbed from 3.87% to 4.74% over six weeks, then eased over the following three "
          "weeks." in story, story[-900:])
    repeats = [(n, s_) for s_ in re.split(r"(?<=[.!?])\s+|[\n\v]", sentences)
               for n in set(re.findall(r"\d[\d,]*(?:\.\d+)?%?", s_)) if len(n.strip(",")) > 2
               and len(re.findall(r"(?<![\d,.])" + re.escape(n) + r"(?![\d,.%])", s_)) > 1]
    check("R110: no sentence in the deck repeats a figure", not repeats, repeats[:3])
    check("R111: no confirmation page title in Highlights or Takeaways; 17 completed contact "
          "forms ride on the offer pages' takeaway",
          "Thank You" not in story and "plus 17 completed contact forms." in story, story[-900:])
    sizes = [run.font.size.pt for s in prs.slides for sh in s.shapes if sh.has_table
             for r in sh.table.rows for c in r.cells for p in c.text_frame.paragraphs
             for run in p.runs if run.font.size is not None and run.text.strip()]
    check("B3: no table text below 9pt", min(sizes) >= 9, min(sizes))

    print("\nFollow-ups (2026-12-01), against the target's figures")
    text = {k: {sh.name: sh.text_frame.text for sh in sl.shapes if sh.has_text_frame}
            for k, sl in zip(keys, prs.slides)}
    cover = " | ".join(text["report:recap"].values())
    check("the cover has a Campaign overview box (no goals typed) and campaign-labelled "
          "audiences, retail first",
          "CAMPAIGN OVERVIEW" in cover and "CAMPAIGN GOALS" not in cover
          and "Tactics: Streaming TV and display retargeting" in cover
          and "Campaigns: Retail and Commercial" in cover
          and "Geography: 27 branches · 6 regions" in cover
          and "Flight: Sep 15 - Nov 22, 2026" in cover and "Retail: Banking Intenders" in cover
          and "Commercial: SMB Business Owners & Executives" in cover
          and cover.index("Retail: ") < cover.index("Commercial: ")
          and "Retargeting: display banners" in cover, cover[-500:])
    pages = prs.slides[keys.index("report:key_pages")]
    rows = [[c.text_frame.text for c in r.cells] for sh in pages.shapes if sh.has_table
            for r in sh.table.rows]
    # 1,237 since 2026-12-17: an address with its tracking string written
    # into the path is merged into its page.
    check("Where Visitors Went: the two offer pages are the first row, 3,110 and 1,237",
          rows[1][0] == "Campaign offer pages" and rows[1][1] == "4,347"
          and "High Interest Business Accounts (3,110)" in rows[1][2]
          and "High Interest Personal Accounts (1,237)" in rows[1][2], rows[1])
    check("...the rows still add up to 8,730 page visits",
          sum(int(r[1].replace(",", "")) for r in rows[1:-1]) == 8730 == int(rows[-1][1].replace(",", "")))
    check("...and the headline leads with half of page visits on the offers",
          any(v.startswith("50% of page visits went to the campaign's two offer pages")
              for v in text["report:key_pages"].values()), text["report:key_pages"])
    timing = " ".join(text["report:response_profile"].values())
    check("Response Timing: no weekday line (4.05% vs 3.90%), 45% in days 8-15, the banner line",
          "Thursday" not in timing and "4.05%" not in timing
          and "45% of visits with timing data came 8 to 15 days after an ad." in timing
          and ra.RETARGETING_REFERRAL_NOTE in timing, timing[-500:])
    check("Retargeting: Commercial v2 against the original, 0.20% vs. 0.10%",
          "0.20% vs. 0.10%" in " ".join(text["report:ott_retargeting"].values()))
    narrative = next((v for v in text["report:audience_comparison"].values()
                      if "of the response on" in v), "")
    check("the audience narrative is two sentences, 45 words at most",
          narrative and len(narrative.split()) <= 45
          and len([x for x in narrative.replace("vs.", "vs").split(". ") if x.strip()]) <= 2,
          narrative)
    story = (text["report:highlights"].get("HIGHLIGHTBullets", "") + " "
             + text["report:takeaways"].get("TAKEAWAYBullets", ""))
    check("highlights and takeaways speak in the client's regions, never DMA markets",
          "Piedmont" in story and not any(x in story for x in (
              "Norfolk-Portsmth", "Newpt Nws", "Richmond-Petersburg", "seven markets", " DMA")),
          story)
    takeaways = text["report:takeaways"].get("TAKEAWAYBullets", "")
    check("every takeaway line carries a figure, none says momentum slipped",
          takeaways and all(any(ch.isdigit() for ch in line) for line in takeaways.split("\n")
                            if line.strip()) and "slipped" not in takeaways, takeaways)
    check("the offer pages are a highlight: 3,110 and 1,236",
          "3,110" in text["report:highlights"].get("HIGHLIGHTBullets", "")
          and "1,236" in text["report:highlights"].get("HIGHLIGHTBullets", ""))
    sheet = {sh.name: sh.text_frame.text for sh in Presentation(str(_summary)).slides[0].shapes
             if sh.has_text_frame}
    check("the one-sheet fills takeaways 01-03 and its bottom line is 30 words or fewer",
          all(sheet.get(f"SummaryTakeaway{n}{part}", "").strip()
              for n in (1, 2, 3) for part in ("Head", "Detail"))
          and len(sheet.get("BottomLine", "").split()) <= 30, sheet)
    check("the one-sheet sidebar leads with 50% on the offer pages",
          sheet.get("SidebarStatValue") == "50%" and sheet.get("SidebarSub1Value") == "3,110", sheet)
    print(f"\n{'FAILED: ' + str(len(failures)) if failures else 'All checks passed.'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
