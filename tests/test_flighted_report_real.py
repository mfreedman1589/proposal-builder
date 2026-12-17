"""The flighted bank wrap-up fixes against the real exports (local only:
client data, in the gitignored tests/fixtures/bank_flights/). The synthetic
versions CI runs are tests/test_flighted_report_fixes.py.

    python tests/test_flighted_report_real.py

The fixture is two attribution and two delivery exports of one campaign that
ran four two-week flights: the campaign to date, and its last flight alone.
The expected values are the review's own check figures (2026-12-17), with
ZIP codes 21157 and 20137 left out of the ZIP slides.
"""
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
os.chdir(REPO)
os.environ["PROPOSAL_BUILDER_TEST_MODE"] = "1"
os.environ["PROPOSAL_BUILDER_TODAY"] = "2026-12-17"

FIXTURES = REPO / "tests" / "fixtures" / "bank_flights"
TEMPLATE = REPO / "REPORT_MASTER_v0_19.pptx"
TO_DATE = ("attribution_45.xlsx", "delivery_20.xlsx")
LAST_FLIGHT = ("attribution_44.xlsx", "delivery_19.xlsx")
LEFT_OUT = ["21157", "20137"]
failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}" + (f"  -- {str(detail)[:400]}" if detail else ""))


def main():
    if not all((FIXTURES / n).exists() for n in TO_DATE + LAST_FLIGHT) or not TEMPLATE.exists():
        print("SKIP -- the flighted bank fixtures (or the report template) aren't present")
        return 0
    import app
    import attribution_import as ai
    import report_assembly as ra
    import report_wrapup as rw
    import zip_plan as zp
    from pptx import Presentation
    import slide_map

    app.install_market_lookup()
    a = ai.parse_attribution_export(str(FIXTURES / TO_DATE[0]))
    d = ai.parse_delivery_export(str(FIXTURES / TO_DATE[1]))
    last = ai.parse_attribution_export(str(FIXTURES / LAST_FLIGHT[0]))
    last_d = ai.parse_delivery_export(str(FIXTURES / LAST_FLIGHT[1]))

    print("Flights and spots")
    b = rw.by_flight_facts(a, d)
    check("four flights at 0.54%, 1.02%, 1.24% and 0.91%",
          [f"{f['rate']:.2%}" for f in b["flights"]] == ["0.54%", "1.02%", "1.24%", "0.91%"],
          [f"{f['rate']:.2%}" for f in b["flights"]])
    check("the second flight ran to both audiences; the last two to one",
          b["flights"][1]["audience"] == "Both audiences"
          and b["flights"][2]["audience"] == b["flights"][3]["audience"] != b["flights"][0]["audience"],
          [f["audience"] for f in b["flights"]])
    check("three spots at 0.93%, 0.97% and 0.90% (six export names merged by spot code)",
          sorted(f"{r.attributed_rate:.2%}" for r in a.by_creative) == ["0.90%", "0.93%", "0.97%"]
          and len(a.merged_creatives) == 3,
          [(r.delivered_impressions, f"{r.attributed_rate:.2%}") for r in a.by_creative])
    check("the audiences ran one after another: never compared",
          ra.audience_sequence(a, d) is not None
          and not ra.audience_comparison_applies(ra.with_targeting(a, None, d)))
    weeks = [w for w in ra.delivery_weeks(a, d) if not w["dark"]]
    check("no single-day week: eight on-air weeks, each flight's last day in its second week",
          len(weeks) == 8 and all(w["start"] != w["end"] for w in weeks),
          [(str(w["start"]), str(w["end"])) for w in weeks])
    check("day of week: kept across four flights, skipped for the two-week flight alone",
          ra.weekday_view(a, d).by_day_of_week and ra.weekday_view(last, last_d).by_day_of_week == [])

    print("\nReferral")
    flagged = ra.with_referral_check(last, None, to_date_shares=ra.referral_shares(a))
    check("the last flight's Direct bucket (0 here, over 10% to date) is withheld and the rep told",
          [f["source"] for f in getattr(flagged, "referral_withheld", [])] == ["Direct"]
          and ra.referral_facts(flagged)["reliable"] is False
          and "0 visits here" in (ra.referral_withheld_message(flagged) or ""),
          getattr(flagged, "referral_withheld", None))

    print("\nZIP codes")
    flags = zp.suggest_for(a, d)
    check("pre-flagged: exactly the ZIP 25+ miles off and the ZIP outside the campaign's states",
          sorted(f["zip"] for f in flags) == sorted(LEFT_OUT), flags)
    a2, d2 = zp.leave_out(a, d, LEFT_OUT)
    check("43 ZIP codes remain; the headline totals do not change",
          len(a2.by_zip) == 43 and len(d2.delivery_map) == 43
          and (a2.delivered_impressions, a2.attributed_impressions)
          == (a.delivered_impressions, a.attributed_impressions)
          and rw.geography_tile_label(None, d2) == "43 ZIP codes")
    plan = ra.zip_plan_facts(a2, d2)
    check("Group A: 17 ZIP codes with 59% of delivery and 76% of response",
          plan["a"]["count"] == 17 and f"{plan['a']['delivery_share']:.0%}" == "59%"
          and f"{plan['a']['response_share']:.0%}" == "76%",
          (plan["a"]["count"], plan["a"]["delivery_share"], plan["a"]["response_share"]))
    check("Group B: 24 ZIP codes", plan["b"]["count"] == 24, plan["b"]["count"])
    check("Remove: 21042 and 21219",
          sorted(z["zip"] for z in plan["remove"]["zips"]) == ["21042", "21219"],
          [z["zip"] for z in plan["remove"]["zips"]])
    check("Group A already has 55%+ of delivery: the rep is told the split changes little",
          zp.changes_little_note(plan) is not None)
    rows, _dropped, qualified = ra.zip_slide_rows(a2)
    by = {r.label: r for r in a2.by_zip}
    check("the top ZIP table: above the campaign rate, 1%+ of impressions, most attributed "
          "impressions first",
          qualified and [by[r["zip"]].attributed_impressions for r in rows]
          == sorted((by[r["zip"]].attributed_impressions for r in rows), reverse=True)
          and all(by[r["zip"]].attributed_rate > a2.attributed_rate for r in rows),
          [r["zip"] for r in rows])

    print("\nPages")
    pages = {r["label"]: r["visitors"] for r in ra.page_rows(a)}
    check("the address with a tracking string in its path is merged into its page (300 households)",
          pages.get("Business Banking") == 300 and not any("gad" in k.lower() for k in pages))
    check("branch and team pages are named for the town and the person",
          any(k.endswith(" branch") for k in pages) and any(k.startswith("Team page: ") for k in pages))
    f = ra.where_visitors_went_facts(a)
    labels = [s["label"] for s in f["sections"]]
    check("business and personal banking are separate sections; shares add to 100%",
          "Business banking" in labels and "Personal banking" in labels
          and abs(sum(s["share"] for s in f["sections"]) - 1) < 1e-9, labels)
    check("top pages: the homepage at 43% of visiting households, the business page at 38%",
          [f"{p['share']:.0%}" for p in f["top_pages"][:2]] == ["43%", "38%"], f["top_pages"][:2])

    print("\nThe deck")
    out = Path(tempfile.mkdtemp(prefix="flighted_real_")) / "report.pptx"
    client = a2.client_name or ""
    _prs, warnings = ra.build_report_deck(
        str(TEMPLATE), a2, d2, str(out), client_name=client, goals_bullets=[],
        whats_next_bullets=[], vertical="banking", report_type="wrap")
    prs = Presentation(str(out))
    slides = {}
    for s in prs.slides:
        text = [sh.text_frame.text for sh in s.shapes if sh.has_text_frame]
        for sh in s.shapes:
            if getattr(sh, "has_table", False) and sh.has_table:
                text += [" | ".join(c.text for c in r.cells) for r in sh.table.rows]
        slides[slide_map.notes_key(s)] = "\n".join(text)
    everything = "\n".join(slides.values())
    check("by flight, the ZIP plan and one Where Visitors Went slide; no audience comparison, "
          "market slide or second flight table",
          {"report:momentum", "report:zip_plan", "report:key_pages"} <= set(slides)
          and not ({"report:audience_comparison", "report:delivery_breakdown", "report:top_pages"}
                   & set(slides))
          and "BY MARKET" not in everything.upper() and "BY AUDIENCE" not in everything.upper(),
          sorted(slides))
    check("the cover shows 43 ZIP codes and no dark dates",
          "43 ZIP codes" in slides["report:recap"] and "Dark" not in slides["report:recap"])
    check("nothing about the time between flights, impressions a day, or a top audience",
          not any(x in everything.lower() for x in ("dark", "impressions a day", "top audience",
                                                    "strongest-responding", "led all markets")))
    check("the ZIP plan slide carries the check figures",
          "Group A | 17 | 59% | 76%" in slides["report:zip_plan"]
          and "Group B | 24 |" in slides["report:zip_plan"]
          and "Remove | 2 |" in slides["report:zip_plan"], slides["report:zip_plan"][:500])
    check("the left-out ZIP codes are on no ZIP slide",
          not any(z in slides[k] for z in LEFT_OUT for k in ("report:zip_analysis", "report:zip_plan")))
    check("no client-facing \"member\" for a bank, no \"page visits\" on Where Visitors Went",
          "member" not in everything.lower().replace("team-member", "")
          and "page visits" not in slides["report:key_pages"].lower())

    print()
    if failures:
        print(f"{len(failures)} FAILED:")
        for item in failures:
            print("  -", item)
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
