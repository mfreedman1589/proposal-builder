"""Stores inside one account: store lines by Campaign ID, each store's rate
and its basis, lines that are no store's, modeled months. Synthetic QA-TEST
data (tests/account_stores_fixture.py); the real account is local only
(tests/test_account_stores_real.py).

    python tests/test_account_stores.py
"""
import sys
import tempfile
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

import openpyxl  # noqa: E402

import account_stores as acc  # noqa: E402
import account_stores_fixture as fx  # noqa: E402
import attribution_import as ai  # noqa: E402
import group_roster_import as gri  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="account_stores_"))
failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}" + (f"  -- {str(detail)[:300]}" if detail else ""))


def near(a, b, tol=5e-6):
    return a is not None and abs(a - b) < tol


def store_by_line(group):
    return {cid: sid for sid, ids in group.account["store_lines"].items() for cid in ids}


def check_lines():
    print("\n== Lines by Campaign ID ==")
    lines = acc.delivery_lines(fx.delivery())
    check("one line per Campaign ID, largest first, with its segments and both geo names",
          list(lines)[:2] in ([fx.NORTH, fx.SOUTH], [fx.SOUTH, fx.NORTH])
          and lines[fx.NORTH].impressions == 700000
          and lines[fx.LINCOLN].impressions == 350000
          and lines[fx.LINCOLN].segments == ["AUTO Make Lincoln", "AUTO Make Lincoln Expanded"]
          and len(lines[fx.NORTH].geos) == 2,
          {c: (l.impressions, l.segments, l.geos) for c, l in lines.items()})
    check("a line's dates are the months it ran, not its booked end date",
          (lines[fx.NORTH].start, lines[fx.NORTH].end) == (date(2026, 5, 7), date(2026, 9, 30))
          and lines[fx.OLD].end == date(2026, 1, 31))
    check("a line's contract, make and place are read from its own names",
          lines[fx.NORTH].rfpid == fx.RFPID and lines[fx.OLD].rfpid == fx.OLD_RFPID
          and lines[fx.NORTH].makes == ["Ford"] and lines[fx.NORTH].place == "Northtown"
          and lines[fx.LINCOLN].makes == ["Lincoln"])
    check("households in an average full month, to the nearest hundred (the part month is out)",
          acc.households_per_month([lines[fx.NORTH]]) == 20000
          and acc.households_per_month([lines[fx.LINCOLN]]) == 6000
          and acc.households_per_month([lines[fx.OLD]]) == 18000)
    check("monthly frequency is over full months",
          near(acc.monthly_frequency([lines[fx.NORTH]]), 8.0)
          and near(acc.monthly_frequency([lines[fx.CHEVY]]), 4.0)
          and near(acc.monthly_frequency([lines[fx.LINCOLN]]), 320000 / 24000))
    check("the lines on air at the end of the period are the four store lines",
          sorted(acc.on_air_at_end(lines, fx.PERIOD[1]))
          == sorted([fx.NORTH, fx.SOUTH, fx.LINCOLN, fx.CHEVY]))
    check("one client, several lines and sites: stores inside one account is suggested",
          acc.looks_like_account(fx.attribution(), fx.delivery()))


def check_build():
    print("\n== The account, from the exports alone ==")
    g = acc.build_account(fx.attribution(), fx.delivery(), modeled=fx.modeled(),
                          store_zips=None)
    a = g.account
    by_line = store_by_line(g)
    check("each line on air at the end is a store; the January line is not",
          len(g.stores) == 4 and a["other_lines"] == [fx.OLD] and fx.OLD not in by_line,
          (len(g.stores), a["other_lines"]))
    check("the January line counts in the totals and not in the store rows",
          g.totals["impressions"] == 2200000 and a["stores_total"]["impressions"] == 2100000
          and a["other_impressions"] == 100000
          and sum(c.impressions for c in g.campaigns) == 2100000)
    check("each store's site is the domain its make and place read in; a stray site is no "
          "store's",
          {cid: g.store(sid).sites for cid, sid in by_line.items()}
          == {cid: [site] for cid, site in fx.SITES.items()}
          and g.unassigned_sites == [fx.STRAY_SITE],
          {cid: g.store(sid).sites for cid, sid in by_line.items()})
    check("an unnamed store is a question for the rep, and never blocks",
          sum(1 for q in g.questions if q["kind"] == "store_name") == 4
          and all(not s.confirmed for s in g.stores))
    rates = {cid: a["rates"][sid] for cid, sid in by_line.items()}
    check("two stores on one audience line share its rate, each naming the other",
          near(rates[fx.NORTH]["rate"], 0.07 * 160200 / 127800)
          and rates[fx.NORTH]["rate"] == rates[fx.SOUTH]["rate"]
          and rates[fx.NORTH]["basis"] == rates[fx.SOUTH]["basis"] == "shared"
          and rates[fx.NORTH]["shared_with"] == [by_line[fx.SOUTH]], rates[fx.NORTH])
    check("a store alone on its audience has its line's rate",
          rates[fx.CHEVY]["basis"] == "line"
          and near(rates[fx.CHEVY]["rate"], 0.04 * 160200 / 127800), rates[fx.CHEVY])
    check("an audience that also ran on a line outside the store rows is the audience's rate, "
          "scaled by the lift of the whole period it covers",
          rates[fx.LINCOLN]["basis"] == "audience"
          and near(rates[fx.LINCOLN]["rate"], 22500 / 450000 * 165700 / 133300),
          rates[fx.LINCOLN])
    check("the store rows together are their contract's own row, modeled",
          near(a["stores_total"]["rate"], 160200 / 2100000), a["stores_total"])
    check("the account total is modeled once: 7.53%",
          near(g.totals["rate"], 165700 / 2200000) and f"{g.totals['rate']:.2%}" == "7.53%"
          and a["modeled_months"] == [date(2026, 6, 1), date(2026, 7, 1)])
    check("households are the deduplicated count scaled by the lift, about 7,500",
          g.totals["visitors"] == 7500 and g.totals["visitors_about"] is True)
    check("each store's households per month and frequency come from its own line",
          {cid: a["households_month"][sid] for cid, sid in by_line.items()}
          == {fx.NORTH: 20000, fx.SOUTH: 16000, fx.LINCOLN: 6000, fx.CHEVY: 20000})
    review = [c["text"] for c in g.checks]
    check("the review list names the line that is no store's and the audience that spans",
          any(fx.OLD in t and "totals" in t for t in review)
          and any("covering only the store-line dates" in t for t in review))
    plain = acc.build_account(fx.attribution(), fx.delivery())
    check("with no modeled months nothing is scaled and households are exact",
          near(plain.totals["rate"], 133300 / 2200000) and plain.totals["visitors"] == 6000
          and plain.totals["visitors_about"] is False and plain.account["lift"] == 1.0
          and near(plain.account["rates"][store_by_line(plain)[fx.NORTH]]["rate"], 0.07))


def check_roster_and_profile():
    print("\n== Roster, saved profile, per-store export, ZIP lists ==")
    g = acc.build_account(fx.attribution(), fx.delivery(), roster=fx.roster(),
                          modeled=fx.modeled(),
                          store_zips=None)
    by_line = store_by_line(g)
    check("the roster's Campaign ID names each store and its homepage places its site",
          {cid: g.store(sid).name for cid, sid in by_line.items()} == fx.NAMES
          and all(g.store(sid).confirmed for sid in by_line.values())
          and not [q for q in g.questions if q["kind"] == "store_name"],
          {cid: g.store(sid).name for cid, sid in by_line.items()})
    again = acc.build_account(fx.attribution(), fx.delivery(), profile=g.profile,
                              modeled=fx.modeled())
    check("a saved profile's stores stand without the roster",
          {s.store_id: (s.name, s.sites) for s in again.stores}
          == {s.store_id: (s.name, s.sites) for s in g.stores}
          and again.profile["kind"] == acc.PROFILE_KIND)
    zips = {by_line[fx.NORTH]: fx.STORE_ZIPS[fx.NORTH], by_line[fx.SOUTH]: fx.STORE_ZIPS[fx.SOUTH]}
    with_zips = acc.build_account(fx.attribution(), fx.delivery(), profile=g.profile,
                                  modeled=fx.modeled(), store_zips=zips)
    directional = with_zips.account["directional"]
    lift = 165700 / 133300
    check("a directional rate uses only the ZIP codes that store alone runs in",
          near(directional[by_line[fx.NORTH]], 8000 / 200000 * lift)
          and near(directional[by_line[fx.SOUTH]], 6000 / 50000 * lift), directional)
    notes = acc.rate_footnotes(with_zips)
    check("the shared-line footnote names both stores once, with the directional rates",
          len([n for n in notes if "share one audience line" in n]) == 1
          and "5.0% for QA-TEST Ford of Northtown" in notes[0]
          and "14.9% for QA-TEST Ford of Southtown" in notes[0], notes)
    check("without ZIP lists the footnote has no directional rate",
          "ZIP codes" not in acc.rate_footnotes(g)[0], acc.rate_footnotes(g)[0])
    check("an audience that spans contracts is footnoted",
          any("QA-TEST Lincoln of Southtown" in n and n.startswith("†") for n in notes), notes)
    own = ai.AttributionExport(source_name="own", delivered_impressions=350000,
                               attributed_impressions=21000, attributed_rate=0.06)
    with_own = acc.build_account(fx.attribution(), fx.delivery(), profile=g.profile,
                                 modeled=fx.modeled(),
                                 store_exports={by_line[fx.LINCOLN]: own})
    rate = with_own.account["rates"][by_line[fx.LINCOLN]]
    check("a store's own export is used instead of its audience's row",
          rate["basis"] == "own" and near(rate["rate"], 0.06 * 160200 / 127800)
          and not any(n.startswith("†") for n in acc.rate_footnotes(with_own)), rate)

    # The roster file itself: a Campaign ID column, with or without an RFPID.
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Store", "Campaign ID", "Homepage"])
    ws.append([fx.NAMES[fx.NORTH], int(fx.NORTH), f"https://www.{fx.SITES[fx.NORTH]}/"])
    ws.append([fx.NAMES[fx.LINCOLN], f"{fx.LINCOLN}, {fx.OLD}", ""])
    path = TMP / "roster.xlsx"
    wb.save(path)
    rows, note = gri.parse_roster(str(path))
    check("a roster with a Campaign ID column and no RFPID column is read",
          note is None and [r["campaign_ids"] for r in rows] == [[fx.NORTH],
                                                                 [fx.LINCOLN, fx.OLD]]
          and rows[0]["rfpid"] == "", (rows, note))
    listed = acc.build_account(fx.attribution(), fx.delivery(), roster=rows)
    lincoln = next(s for s in listed.stores if s.name == fx.NAMES[fx.LINCOLN])
    check("a store can own an earlier line too: it leaves the other lines, and its audience is "
          "its own",
          listed.account["store_lines"][lincoln.store_id] == [fx.LINCOLN, fx.OLD]
          and listed.account["other_lines"] == []
          and listed.account["rates"][lincoln.store_id]["basis"] == "line",
          listed.account["store_lines"])


def main():
    check_lines()
    check_build()
    check_roster_and_profile()
    if failures:
        print(f"\n{len(failures)} FAILED:")
        for label in failures:
            print(f"  - {label}")
        sys.exit(1)
    print("\nAll account stores checks passed.")


if __name__ == "__main__":
    main()
