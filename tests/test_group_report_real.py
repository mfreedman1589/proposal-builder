"""Group reports against a real group's export set and roster (local only:
tests/fixtures/group_report/ is gitignored and never committed). Figures and
counts only; no client, store or site name appears in this file.

    python tests/test_group_report_real.py
"""
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)
os.environ["PROPOSAL_BUILDER_TEST_MODE"] = "1"

import attribution_import as ai  # noqa: E402
import group_report as gr  # noqa: E402
import group_roster_import as gri  # noqa: E402

FIXTURES = REPO / "tests" / "fixtures" / "group_report"
TEMPLATE = REPO / "REPORT_MASTER_v0_19.pptx"
failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}" + (f"  -- {str(detail)[:300]}" if detail else ""))


def pick(word):
    return next((p for p in sorted(FIXTURES.glob("*.xlsx"))
                 if word in p.name and "Live Sports" not in p.name), None)


def main():
    paths = {k: pick(w) for k, w in (("attribution", "Attribution"), ("delivery", "OTT"),
                                     ("retargeting", "Marketplace"), ("roster", "Manager"))}
    if not all(paths.values()):
        print("  SKIP  tests/fixtures/group_report/ does not hold the four files")
        return
    attribution = ai.parse_attribution_export(str(paths["attribution"]))
    delivery = ai.parse_delivery_export(str(paths["delivery"]))
    ott = ai.parse_ott_retargeting_export(str(paths["retargeting"]))

    print("\n== From the exports alone ==")
    g = gr.build_group(attribution, delivery, ott)
    check("19 campaigns, 18 stores", (len(g.campaigns), len(g.stores)) == (19, 18),
          (len(g.campaigns), len(g.stores)))
    check("every campaign has one RFPID",
          all(c.rfpid and " + " not in c.rfpid for c in g.campaigns)
          and len({c.rfpid for c in g.campaigns}) == 19)
    check("own + central attributed impressions tie to the export's total",
          g.totals["attributed_own"] + g.totals["attributed_central"]
          == attribution.attributed_impressions == 93922)
    check("one central pixel, one group site", bool(g.central_pixel) and len(g.group_sites) == 1)
    check("every site is placed", g.unassigned_sites == [], g.unassigned_sites)
    check("every store has a site", all(s.sites for s in g.stores))
    check("one campaign has no store-pixel attribution",
          sum(1 for c in g.campaigns if c.rate is None) == 1)
    check("the Spanish buy's goal is counted once", g.totals["booked"] == 3616667,
          g.totals["booked"])
    check("nothing is off pace", not any(c["kind"] == "pacing" for c in g.checks))
    kinds = [c["kind"] for c in g.checks]
    check("the data checks found: 3 high rates, 2 low, 2 central-pixel shares, 2 launches",
          (kinds.count("rate_high"), kinds.count("rate_low"), kinds.count("central_share"),
           kinds.count("mid_period_launch")) == (3, 2, 2, 2), kinds)
    check("one retargeting ad lands on another store's site",
          kinds.count("retargeting_site") == 1)
    check("three guesses to confirm", len(g.questions) == 3, [q["kind"] for q in g.questions])
    check("live sports is impressions only",
          g.live_sports and g.live_sports["impressions"] == 168683
          and set(g.live_sports) == {"impressions", "package", "rfpids"})
    import group_story as story
    counts = story.counts(g)
    check("counts from the data: 19 campaigns, retargeting on 17, at 17 stores",
          (counts["campaigns"], counts["retargeting_campaigns"], counts["retargeting_stores"])
          == (19, 17, 17), counts)
    board = story.scoreboard(g)
    check("the scoreboard is one slide, a row per store",
          len(board["rows"]) == 18 and len(story.scoreboard_pages(board["rows"])) == 1)

    print("\n== Sold vehicles, from the scan's stored pages ==")
    pages_file = FIXTURES / "scan_pages_2026-11.json"
    if not pages_file.exists():
        print("  SKIP  scan_pages_2026-11.json not present")
    else:
        import json
        import analyst_scan as scan
        pages = json.loads(pages_file.read_text())
        group_site = g.group_sites[0]
        view = scan.vehicle_view(pages, {d: s.store_id for s in g.stores for d in s.sites},
                                 g.group_sites)
        check("store sites only, each VIN once: 1,388 of 4,140",
              (view["group"]["sold"], view["group"]["viewed"]) == (1388, 4140), view["group"])
        check("every vehicle page on the group site read sold, so its check failed",
              view["failed"] == [group_site], view["failed"])
        check("the group site shows vehicles viewed and no sold figure",
              view["group_sites"][group_site]["viewed"] == 1716
              and "sold" not in view["group_sites"][group_site])
        check("store rows count a vehicle at each store it was viewed on: 1,390 of 4,148",
              (view["store_sum"]["sold"], view["store_sum"]["viewed"]) == (1390, 4148),
              view["store_sum"])
        top = view["group"]["models"][0]
        check("the top model sold is the F-150, 101 of 287",
              (top["model"], top["sold"], top["viewed"]) == ("Ford F-150", 101, 287), top)

    print("\n== Live sports, with its own attribution export ==")
    sports_file = next(iter(sorted(FIXTURES.glob("Live Sports*.xlsx"))), None)
    if sports_file is None:
        print("  SKIP  the Live Sports Website Attribution export is not present")
    else:
        sports_att = ai.parse_attribution_export(str(sports_file), slot="sports")
        facts = story.sports(delivery, sports_att)
        check("the sports export's own figures: 6,908 attributed ads from 1,654 households",
              (facts["attribution"]["attributed"], facts["attribution"]["visitors"])
              == (6908, 1654), facts["attribution"])
        check("a rate for each sport, from its own RFPID",
              {p["package"] for p in facts["attribution"]["by_package"]}
              == {"NFL", "College football"}, facts["attribution"]["by_package"])
        check("no sport carries a game count, and a 72-impression game is not named",
              all(set(p) == {"package", "impressions"} for p in facts["packages"])
              and facts["games"] == [], (facts["packages"], facts["games"]))

    print("\n== With the roster ==")
    rows, note = gri.parse_roster(str(paths["roster"]), month=date(2026, 11, 1),
                                  zip_to_market=lambda z: "M" + z[:2])
    check("the roster reads: 20 rows, two blank RFPIDs, one not airing",
          note is None and len(rows) == 20 and sum(1 for r in rows if not r["rfpid"]) == 2
          and sum(1 for r in rows if not r["active"]) == 1,
          (note, len(rows)))
    check("no RFPID keeps its pasted whitespace",
          all(r["rfpid"] == r["rfpid"].strip() and "\n" not in r["rfpid"] for r in rows))
    g2 = gr.build_group(attribution, delivery, ott, roster=rows)
    check("the same 18 stores", len(g2.stores) == 18, len(g2.stores))
    check("the roster confirmed every RFPID the exports derived",
          {c.rfpid for c in g2.campaigns} == {c.rfpid for c in g.campaigns})
    check("the store not airing raises no flag",
          len(g2.inactive_stores) == 1 and not any(c["kind"] == "no_delivery" for c in g2.checks))
    check("one guess left: the site with no campaign", len(g2.questions) == 1)
    check("every store has a market", all(s.market for s in g2.stores))

    print("\n== The deck ==")
    if not TEMPLATE.exists():
        print("  SKIP  REPORT_MASTER_v0_19.pptx not present")
    else:
        import group_report_slides as gs
        import package_check
        from pptx import Presentation
        out = Path(tempfile.mkdtemp(prefix="group_real_")) / "group.pptx"
        gs.build_group_deck(str(TEMPLATE), g2, attribution, delivery, str(out))
        check("the deck is a sound package", not package_check.check_package(str(out)))
        check("27 slides: 8 up front, 18 stores, the group site",
              len(Presentation(str(out)).slides) == 27, len(Presentation(str(out)).slides))
        board = story.scoreboard(g2)
        kinds = {}
        for items in story.standout_parts(g2, board["rows"]).values():
            for kind, _text in items:
                kinds[kind] = kinds.get(kind, 0) + 1
        check("every store has a standout, and no kind is used more than twice",
              all(board["standouts"].values()) and max(kinds.values()) <= 2, kinds)
        check("What ran names the creative from the roster",
              story.creative_line(g2) is not None, story.what_ran(g2, delivery))
    print()
    if failures:
        print(f"{len(failures)} FAILED:")
        for label in failures:
            print(f"  - {label}")
        sys.exit(1)
    print("All real group report checks passed.")


if __name__ == "__main__":
    main()
