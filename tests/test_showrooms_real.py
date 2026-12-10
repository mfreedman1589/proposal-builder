"""The five-showroom build, replayed on the real files (local only: client data).

Five avails PDFs, one per showroom (RFPID-273140 to RFPID-273144), and the
notes a rep drafted from, in the gitignored tests/fixtures/showrooms/:

    notes.txt          the rep's notes, as pasted
    *RFPID-27314N*.pdf the five avails files (also found in tests/fixtures/
                       or the repo root)
    draft.live.json    the model's response to those notes with the five
                       files imported -- written by `--live`, with each row
                       id replaced by its RFPI so it survives a fresh import

The notes ask for homeowners as one line across all five showrooms,
contractors as one line, and display retargeting. What the app is held to:

  - three lines per option, none at $0;
  - Geo "All five showroom areas" on each;
  - each option's total within 2% of a budget the notes state (read from
    the notes by this file, not by the app);
  - nothing holding Generate that a rep can't tick.

    python tests/test_showrooms_real.py          replay draft.live.json
    python tests/test_showrooms_real.py --live   call the model once (a few
                                                 cents), save and report what
                                                 it wrote, then run the checks

The synthetic version CI runs is tests/test_merged_lines.py.
"""
import copy
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.chdir(REPO)
os.environ.setdefault("PROPOSAL_BUILDER_TODAY", "2026-12-10")

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "showrooms"
NOTES_PATH = FIXTURES / "notes.txt"
DRAFT_PATH = FIXTURES / "draft.live.json"
RFPIDS = [f"RFPID-2731{n}" for n in range(40, 45)]
AREA = "All five showroom areas"
CLIENT = "QA-TEST-Showrooms"          # never the real name: it reaches no assertion

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}" + (f"  -- {detail}" if detail != "" else ""))
        failures.append(label)


def avails_files():
    found = {}
    for folder in (FIXTURES, FIXTURES.parent, REPO):
        for rfpid in RFPIDS:
            if rfpid not in found:
                hits = sorted(folder.glob(f"*{rfpid}*.pdf"))
                if hits:
                    found[rfpid] = hits[0]
    return found


class _StubSt:
    def __init__(self):
        self.session_state = {}
        self.secrets = {}


def imported_groups(app, paths):
    """The app's own import, one file after another, as the intake uploader
    runs it."""
    import avails_pdf_import
    real, stub = app.st, _StubSt()
    app.st = stub
    try:
        flight = None
        for path in paths:
            document = avails_pdf_import.parse_avails_pdf(str(path), path.name)
            if flight is None:
                flight = (document.flight_start, document.flight_end)
                stub.session_state.update({
                    "flight_start": flight[0], "flight_end": flight[1],
                    "avails_basis": app.AVAILS_BASIS_MONTHLY, "avails_mode": True,
                    "market_choice": "DC"})
            new_groups, report = app.apply_avails_import(document)
            app._finish_avails_import(document, new_groups, report)
        groups = [g for g in stub.session_state["targeting_groups"] if g.get("terms")]
    finally:
        app.st = real
    return groups, flight


def _walk_ids(draft, fix):
    """Apply `fix` to every list of row ids a draft carries."""
    def visit(scope):
        for key in ("group_selection",):
            if isinstance(scope.get(key), dict) and scope[key].get("ids"):
                scope[key]["ids"] = [fix(i) for i in scope[key]["ids"]]
        for key in ("merged_lines", "group_allocations", "group_entities"):
            for entry in scope.get(key) or []:
                if isinstance(entry, dict) and entry.get("ids"):
                    entry["ids"] = [fix(i) for i in entry["ids"]]
    visit(draft)
    for option in draft.get("options") or []:
        if isinstance(option, dict):
            visit(option)
    return draft


def portable(draft, groups):
    by_id = {g["id"]: g.get("avails_rfpi") for g in groups}
    return _walk_ids(copy.deepcopy(draft),
                     lambda i: f"rfpi:{by_id[i]}" if by_id.get(i) else i)


def local_ids(draft, groups):
    by_rfpi = {f"rfpi:{g.get('avails_rfpi')}": g["id"] for g in groups if g.get("avails_rfpi")}
    return _walk_ids(copy.deepcopy(draft), lambda i: by_rfpi.get(i, i))


def apply(app, draft, notes, groups, flight):
    real, stub = app.st, _StubSt()
    stub.session_state.update({
        "targeting_groups": copy.deepcopy(groups), "market_choice": "DC",
        "flight_start": flight[0], "flight_end": flight[1],
        "avails_basis": app.AVAILS_BASIS_MONTHLY, "avails_mode": True,
        "draft_source_notes": notes, "client_name": CLIENT})
    app.st = stub
    try:
        app.apply_draft_to_form(local_ids(draft, groups), notes=notes)
    finally:
        app.st = real
    return stub.session_state


def live_draft(app, notes, groups, flight):
    """One live call, the way the app makes it (the key comes from
    st.secrets; it is never printed)."""
    import streamlit as st
    if not st.secrets.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY is not set in .streamlit/secrets.toml -- no live call made.")
        return None
    st.session_state["targeting_groups"] = copy.deepcopy(groups)
    st.session_state["market_choice"] = "DC"
    st.session_state["flight_start"], st.session_state["flight_end"] = flight
    st.session_state["avails_basis"] = app.AVAILS_BASIS_MONTHLY
    draft, error = app.call_claude_draft(notes)
    if error:
        print(f"The live call failed: {error}")
        return None
    return draft


def report_draft(draft, groups):
    """What the model wrote about the plan, with rows named by RFPI,
    audience and store -- no client name."""
    by_id = {g["id"]: g for g in groups}
    import targeting_groups as tg

    def row_name(i):
        g = by_id.get(i)
        return (f"{g.get('avails_rfpi')}: {tg.audience_label(g)} @ {g.get('avails_source')}"
                if g else f"{i} (not a row on the table)")

    scopes = draft.get("options") or [draft]
    for scope in scopes:
        print(f"\n  option: {scope.get('name') or '(single plan)'}  "
              f"total_budget={scope.get('total_budget')} period={scope.get('total_budget_period')}")
        print(f"    group_selection: {json.dumps(scope.get('group_selection'))[:300]}")
        print(f"    group_allocation: {json.dumps(scope.get('group_allocation'))}")
        merged = scope.get("merged_lines") or []
        print(f"    merged_lines: {len(merged)}")
        for entry in merged:
            print(f"      - label={entry.get('label')!r} geo_label={entry.get('geo_label')!r} "
                  f"allocation={json.dumps(entry.get('allocation'))} rows={len(entry.get('ids') or [])}")
            for i in entry.get("ids") or []:
                print(f"          {row_name(i)}")
        for line in scope.get("media_plan_lines") or []:
            print(f"    line: product={line.get('product')} label={line.get('label')!r} "
                  f"geo_label={line.get('geo_label')!r} allocation={json.dumps(line.get('allocation'))}")


_DOLLARS = re.compile(r"\$\s*(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*([kK])?")


def dollar_figures(notes):
    """Every dollar figure of $1,000 or more the notes state (this file's
    own reading, so a rate like $32 is never a budget)."""
    out = []
    for number, k in _DOLLARS.findall(notes):
        value = float(number.replace(",", "")) * (1000 if k else 1)
        if value >= 1000:
            out.append(value)
    return out


def run_checks(app, state, notes, flight):
    options = state.get("plan_options") or []
    check("the plan has at least one option", bool(options), options)
    months = max(1, len(app.month_list(*flight))) if hasattr(app, "month_list") else 1
    ctx_months = None
    stated = dollar_figures(notes)
    print(f"  (budget figures this file reads in the notes: {[f'${v:,.0f}' for v in stated]})")
    for option in options:
        name = option["name"]
        rows = option["rows"]
        ctx_months = ((option.get("_draft") or {}).get("context") or {}).get("n_months") or months
        for r in rows:
            print(f"    {r['Tactic']} | {r.get('Geo')} | {float(r.get('Impressions') or 0):,.0f} imps"
                  f" | ${float(r['Cost']):,.0f} | {str(r.get('Targeting'))[:110]}")
        check(f"{name}: three lines", len(rows) == 3,
              [(r["Tactic"], r["Geo"], len(r.get("_group_ids") or [])) for r in rows])
        check(f'{name}: Geo is "{AREA}" on every line',
              all(str(r.get("Geo") or "").strip().lower() == AREA.lower() for r in rows),
              [r.get("Geo") for r in rows])
        check(f"{name}: no line costs $0", all(float(r["Cost"]) > 0 for r in rows),
              [(r["Tactic"], r["Cost"]) for r in rows])
        per_month = option.get("breakout") == app.BREAKOUT_MONTHLY
        monthly = sum(float(r["Cost"]) for r in rows) / (1 if per_month else ctx_months)
        full = monthly * ctx_months
        near = [v for v in stated if abs(monthly - v) <= 0.02 * v or abs(full - v) <= 0.02 * v
                or abs(monthly * 1.15 - v) <= 0.02 * v or abs(full * 1.15 - v) <= 0.02 * v]
        check(f"{name}: the total is within 2% of a budget the notes state",
              bool(near), f"${monthly:,.0f} a month, ${full:,.0f} for the flight")
        merged = [r for r in rows if len(r.get("_group_ids") or []) > 1]
        check(f"{name}: the streaming lines each stand on several avails rows",
              len(merged) == 2, [(r["Tactic"], len(r.get("_group_ids") or [])) for r in rows])
    groups_by_id = {g["id"]: g for g in state["targeting_groups"]}
    results = [app.compute_plan_totals(o["rows"], o.get("breakout"), ctx_months or months, "",
                                       groups_by_id=groups_by_id) for o in options]
    found = app.plan_sanity_findings(options, results, state.get("draft_plan_checks"), notes,
                                     flight[0], groups_by_id=groups_by_id, as_of=date(2026, 12, 10))
    held = [f["text"] for f in found if f.get("hard") or f.get("block")]
    check("nothing holds Generate outright", not held, held)
    for f in found:
        print(f"  (finding: {f['text'][:300]})")


def main():
    live = "--live" in sys.argv
    files = avails_files()
    missing = [r for r in RFPIDS if r not in files]
    if missing or not NOTES_PATH.exists():
        print("SKIP: the five-showroom fixtures aren't on this machine -- missing "
              + ", ".join(missing + ([] if NOTES_PATH.exists() else ["showrooms/notes.txt"])))
        return 0
    if not live and not DRAFT_PATH.exists():
        print("SKIP: no recorded draft (tests/fixtures/showrooms/draft.live.json) -- run with --live once.")
        return 0
    import db
    db.fetch_audiences = lambda: (None, "stubbed for test isolation")
    import app
    notes = NOTES_PATH.read_text("utf-8")
    groups, flight = imported_groups(app, [files[r] for r in RFPIDS])
    print(f"Imported {len(groups)} avails rows from {len(files)} files")
    check("25 rows: five files, five audience rows each", len(groups) == 25, len(groups))

    if live:
        draft = live_draft(app, notes, groups, flight)
        if draft is None:
            return 1
        DRAFT_PATH.write_text(json.dumps(portable(draft, groups), indent=2), "utf-8")
        print(f"Saved the model's response to {DRAFT_PATH.name} (gitignored)")
    else:
        draft = local_ids(json.loads(DRAFT_PATH.read_text("utf-8")), groups)
    print("\nWhat the model wrote")
    report_draft(local_ids(draft, groups) if not live else draft, groups)
    wrote_merges = any((scope.get("merged_lines") or [])
                       for scope in (draft.get("options") or [draft]))
    check("the model wrote merged_lines", wrote_merges)

    print("\nThe plan the app builds from it")
    state = apply(app, portable(draft, groups) if live else draft, notes, groups, flight)
    run_checks(app, state, notes, flight)

    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        return 1
    print("The five-showroom notes draft to three lines an option, on the notes' budgets.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
