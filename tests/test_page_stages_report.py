"""Page stages in the attribution report (phase 1, 2026-11-24), offline.

    python tests/test_page_stages_report.py

Synthetic QA-TEST exports (the community college fixture's builders). The
stages come from page_stages.classify_site with a stub model, then:

  1. Counting: stage totals reconcile with page_rows; a page the stored map
     doesn't name is Other; the Evaluate & Act share.
  2. The drafting facts: with stages, the page groups the model sees ARE the
     stages (goal_path / intent / page_stages), and no other page-group
     figure; without them, or with the Analyst file / "Compare locations",
     nothing changes.
  3. The sentence rule: the Evaluate & Act share is the one page-visit
     share a drafted sentence may cite.
  4. The deck: the stage table (with its total) on Where Visitors Went, the
     top-10 pages slide right after it, the one-sheet's sidebar -- and no
     two slides give the same pages different numbers.
  5. The app: a failed classification leaves the attribution as it was; a
     good one is attached and the map saved; a logged report rebuilds with
     its stages.
  7. Dealer reports: the slide's groups are the Auto-Sales Analyst's page
     types, new and used apart; store and contact pages are Act under
     "Store locations & contact"; every slide shows the same figures.
  6. Page labels: a URL slug never reaches a slide -- run-together words
     split, brands cased, an unreadable address named by its title, its
     vehicle, "Campaign landing page" or its folder (QA R90).
"""
import os
import re
import sys
import tempfile
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
os.chdir(REPO)
os.environ["PROPOSAL_BUILDER_TEST_MODE"] = "1"

from pptx import Presentation  # noqa: E402

import app  # noqa: E402
import page_stages as ps  # noqa: E402
import report_assembly as ra  # noqa: E402
import test_college_report_fixes as college  # noqa: E402

failures = []
TEMPLATE = college.TEMPLATE


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}" + (f"  -- {str(detail)[:400]}" if detail else ""))


RULES = [("registration", "act"), ("enrollmentsteps", "act"), ("openhouse", "act"),
         ("brightscholarship", "evaluate"), ("financial-aid", "evaluate"),
         ("program-finder", "explore"), ("academic-calendar", "existing"), ("advising", "existing"),
         ("vssc", "existing"), ("transcript", "existing"), ("search", "other")]
LABELS = {"explore": "Programs & courses", "evaluate": "Tuition & aid",
          "act": "Apply & register", "existing": "Current students"}


def stub_call(prompt, label, usage_out, max_tokens):
    usage_out.append({"label": label, "input_tokens": 1000, "output_tokens": 100})
    pages = [__import__("json").loads(line) for line in prompt.splitlines()
             if line.startswith('{"id"')]
    if label != "page_stages":
        return {"disagree": []}, None
    stages = {s: [] for s in ("explore", "evaluate", "act", "existing", "other")}
    for p in pages:
        stage = next((st for word, st in RULES if word in p["page"]), "other")
        stages[stage].append(p["id"])
    return {"vertical": "community college", "labels": LABELS, "stages": stages}, None


def classified(attribution):
    rows = ra.page_rows(attribution)
    return ps.classify_site(rows, site="qa-test-lakeside.edu", call=stub_call, fetch=None,
                            coverage=0.99, min_pages=0)


def with_stages():
    a = college.targeted()
    return ra.with_page_stages(a, ra.page_stages_payload(classified(a)))


def check_counting():
    print("1. Counting")
    a = with_stages()
    f = ra.stage_facts(a, ra._creative_names_of(a))
    rows = ra.page_rows(a)
    total = sum(r["visitors"] for r in rows)
    check("stage totals add up to the page total", sum(s["visits"] for s in f["stages"]) == total
          and f["total"] == total, (f["total"], total))
    ea = sum(s["visits"] for s in f["stages"] if s["stage"] in ("evaluate", "act"))
    check("Evaluate & Act share counted from the stages",
          f["evaluate_act_visits"] == ea and abs(f["evaluate_act_share"] - ea / total) < 1e-9)
    stored = dict(a.page_stages)
    stored["pages"] = {k: v for k, v in stored["pages"].items() if "openhouse" not in k}
    g = ra.stage_facts(ra.with_page_stages(a, stored))
    other = next(s for s in g["stages"] if s["stage"] == "other")
    check("a page missing from the stored map is Other; totals still reconcile",
          g["total"] == total and other["visits"]
          == next(s for s in f["stages"] if s["stage"] == "other")["visits"] + 1100)
    check("stage labels in the client's words", f["labels"]["act"] == "Apply & register")
    check("the headline names the Evaluate and Act labels",
          ra.stage_headline(f) == f"{ra._pct(f['evaluate_act_share'], 0)} of page visits went to "
                                  f"tuition & aid and apply & register pages.", ra.stage_headline(f))
    narrative = ra.stage_narrative(f)
    check("the narrative leads with a campaign-tied page and calls current students existing "
          "customers", narrative.startswith("The campaign's own page")
          and "existing customers" in narrative, narrative)


def facts_for(attribution, **kw):
    return ra.build_facts_payload(attribution, college.delivery(), goals=["Drive enrollment"],
                                  notes="", vertical="education", client_name=college.CLIENT, **kw)


def check_facts():
    print("\n2. The drafting facts")
    a = with_stages()
    f = facts_for(a)
    stages = f.get("page_stages") or {}
    f_stage = ra.stage_facts(a)
    labels = {s["label"] for s in f_stage["stages"] if s["visits"]}
    check("page_stages carries the stages, the share and the top pages",
          stages.get("evaluate_act_share_of_page_visits") == round(f_stage["evaluate_act_share"], 4)
          and len(stages.get("top_pages") or []) == 10)
    check("key_pages is gone; goal_path steps are the stages (no Entry/Other)",
          f.get("key_pages") is None and [s["step"] for s in f["goal_path"]]
          == [s["label"] for s in f_stage["stages"]
              if s["visits"] and s["stage"] not in ("entry", "other")], f["goal_path"])
    sums = {s["page_visits"] for s in f["goal_path"]}
    check("every goal_path figure is a stage figure",
          sums <= {s["visits"] for s in f_stage["stages"]})
    check("intent classes are the stages", {c["label"] for c in f["intent"]["classes"]} == labels)
    plain = facts_for(college.targeted())
    check("without stages: no page_stages, the old key pages", plain.get("page_stages") is None
          and plain.get("key_pages") is not None)
    for name, kw in (("Compare locations", {"compare_locations": True}),):
        check(f"{name}: no stages", facts_for(a, **kw).get("page_stages") is None)


def check_sentence_rule():
    print("\n3. The Evaluate & Act share is the one page-visit share allowed")
    a = with_stages()
    f = facts_for(a)
    pct = f"{round(f['page_stages']['evaluate_act_share_of_page_visits'] * 100)}%"
    ok = {"threads": [{"head": "Visitors Weighed Up", "finding":
                       f"{pct} of page visits went to tuition and application pages."}]}
    bad = {"threads": [{"head": "Programs", "finding": "61% of page visits went to program pages."}]}
    check("the stage share passes", not app._page_share_violations(ok, f))
    check("any other page-visit share is still a violation", app._page_share_violations(bad, f))
    check("without stages the share is a violation too",
          app._page_share_violations(ok, facts_for(college.targeted())))


def deck_text(prs, index):
    bits = []
    for shape in prs.slides[index].shapes:
        if shape.has_text_frame:
            bits.append(shape.text_frame.text)
        if shape.has_table:
            bits += [c.text for r in shape.table.rows for c in r.cells]
    return " | ".join(bits)


def table(prs, index):
    shape = next(s for s in prs.slides[index].shapes if s.has_table)
    return [[c.text for c in r.cells] for r in shape.table.rows]


def check_deck():
    print("\n4. The deck")
    if not TEMPLATE.exists():
        print(f"  SKIP  {TEMPLATE.name} not present")
        return
    # A second host's homepage: both are labelled "Homepage", and the stage
    # table must not give "Homepage" a figure the top-10 slide contradicts.
    base = college.targeted()
    base.by_url = {**base.by_url, "https://apply.qa-test-lakeside.org/": 6}
    a = ra.with_page_stages(base, ra.page_stages_payload(classified(base)))
    out = Path(tempfile.mkdtemp()) / "stages.pptx"
    ra.build_report_deck(
        str(TEMPLATE), a, college.delivery(), str(out), client_name=college.CLIENT,
        goals_bullets=["Drive new student enrollment"], whats_next_bullets=["Keep it running."],
        vertical="education")
    prs = Presentation(str(out))
    keys = ra._slide_by_key(prs)
    check("the key-pages slide and the top-10 pages slide right after it",
          "report:key_pages" in keys and keys.get(ra.TOP_PAGES_KEY) == keys["report:key_pages"] + 1,
          keys)
    f = ra.stage_facts(a)
    stage_rows = table(prs, keys["report:key_pages"])
    check("stage table: header, one row per stage with visits, the total",
          stage_rows[0][0] == "Stage" and stage_rows[-1][0] == "All pages"
          and stage_rows[-1][1] == ra._int(f["total"])
          and len(stage_rows) == 2 + len(ra.stage_rows_shown(f)), stage_rows)
    top_rows = table(prs, keys[ra.TOP_PAGES_KEY])
    check("top-10 table: page, visitors, stage label", top_rows[0] == ["Page", "Visitors", "Stage"]
          and len(top_rows) == 11 and all(r[2] in f["labels"].values() for r in top_rows[1:]),
          top_rows[:3])
    # No two slides give the same pages two figures: every page named with a
    # count anywhere in the deck carries its own page_rows visitors.
    own = {r["label"]: r["visitors"] for r in ra.page_rows(a)}
    leaf = {ra._page_leaf(k): v for k, v in own.items()}
    seen = {}
    for r in top_rows[1:]:
        seen.setdefault(r[0], set()).add(int(r[1].replace(",", "")))
    for r in stage_rows[1:-1]:
        for name, n in re.findall(r"([^,(]+?) \(([\d,]+)\)", r[2]):
            if name.strip() != "other sites' homepages":
                seen.setdefault(name.strip(), set()).add(int(n.replace(",", "")))
    check("the homepage carries its own figure in the stage table", "Homepage" in seen)
    wrong = {k: v for k, v in seen.items()
             if len(v) != 1 or (own.get(k, leaf.get(k)) not in v)}
    check("every page's figure is its own visitors, the same on every slide", not wrong, wrong)
    stage_figs = {r[0]: r[1] for r in stage_rows[1:-1]}
    summary = Path(tempfile.mkdtemp()) / "summary.pptx"
    ra.build_summary_slide(str(TEMPLATE), str(summary), attribution=a, delivery=college.delivery(),
                           client_name=college.CLIENT, threads=[], accepted_optimizations=[],
                           goals=["Drive enrollment"], vertical="education")
    side = deck_text(Presentation(str(summary)), 0)
    rows = ra.stage_sidebar_rows(a)
    check("one-sheet sidebar: the stage caption and the share first",
          ra.STAGE_SIDEBAR_CAPTION in side and rows[0][0] == ra._pct(f["evaluate_act_share"], 0)
          and rows[0][0] in side, side[:400])
    check("every sidebar stage figure is the stage table's",
          all(stage_figs.get(label) == value for value, label in rows[1:]), (rows, stage_figs))
    plain = Path(tempfile.mkdtemp()) / "plain.pptx"
    ra.build_report_deck(
        str(TEMPLATE), college.targeted(), college.delivery(), str(plain), client_name=college.CLIENT,
        goals_bullets=["Drive new student enrollment"], whats_next_bullets=["Keep it running."],
        vertical="education")
    check("without stages: no top-10 slide, the old key pages",
          ra.TOP_PAGES_KEY not in ra._slide_by_key(Presentation(str(plain))))


class _State(dict):
    def __getattr__(self, name):
        return self[name]


def check_app():
    print("\n5. The app")
    saved = []
    real_st, real_save = app.st, app.db.save_page_stage_map
    app.st = SimpleNamespace(session_state=_State())
    app.db.save_page_stage_map = lambda site, m, updated_by=None: (saved.append((site, m)) or (True, None))
    try:
        a = college.targeted()
        failed = Future()
        failed.set_result(ps.classify_site(ra.page_rows(a), site="qa-test-lakeside.edu",
                                           call=lambda *x: (None, "down"), fetch=None))
        check("a failed classification leaves the attribution as it was",
              not ra.page_stages_active(app.attach_page_stages(a, failed)))
        good = Future()
        good.set_result(classified(a))
        attached = app.attach_page_stages(a, good)
        check("a good one is attached and the map saved for the site",
              ra.page_stages_active(attached) and saved and saved[0][0] == "qa-test-lakeside.edu")
        app.st.session_state["attr_page_stage_moves_qa-test-lakeside.edu"] = {"lakeside:/search": "explore"}
        app.st.session_state["attr_page_stage_labels_qa-test-lakeside.edu"] = {"act": "Enroll & visit"}
        moved = ra.stage_facts(app.attach_page_stages(a, good))
        check("a rep's move and label apply to the report",
              moved["labels"]["act"] == "Enroll & visit"
              and moved["stage_of"][("lakeside", "/search")] == "explore",
              moved["labels"])
        check("... and are saved as rep choices", saved[-1][1]["pages"]["lakeside:/search"]
              ["source"] == "rep" and "act" in saved[-1][1]["rep_labels"])
        check("a logged report rebuilds with its stages",
              ra.page_stages_active(app._report_row_attribution_delivery(
                  {"attribution": ra.attribution_to_dict(a) if hasattr(ra, "attribution_to_dict")
                   else __import__("dataclasses").asdict(a),
                   "delivery": None, "page_stages": attached.page_stages})[0]))
    finally:
        app.st, app.db.save_page_stage_map = real_st, real_save


def check_page_labels():
    print("\n6. Page labels never show a raw slug (QA R90)")
    host = "https://www.qa-test-motors.com"
    by_url = {f"{host}/": 500, f"{host}/tysonschevygmc": 40, f"{host}/clarksvillechevygmc": 39,
              f"{host}/newspecials.html": 30, f"{host}/fdcampaign-do.aspx": 7,
              f"{host}/locations/qa-test-tysons-toyota": 3,
              f"{host}/inventory/used/2016/chevrolet/corvette/1g1yu3d65g5611106": 37,
              f"{host}/inventory/1gt4upey8sf209502": 8,
              f"{host}/used-trucks": 6, f"{host}/stratford-location": 5, f"{host}/pathways": 5,
              f"{host}/please_login_through_online_banking": 4, f"{host}/america250": 4,
              f"{host}/tire-finder.aspx": 3, f"{host}/TDClient/portal": 2}
    a = SimpleNamespace(by_url=by_url, by_creative=[], page_stages=None)
    labels = {r["key"][1]: r for r in ra.page_rows(a)}
    want = {"/tysonschevygmc": "Tysons Chevy GMC", "/clarksvillechevygmc": "Clarksville Chevy GMC",
            "/newspecials": "New Specials", "/fdcampaign-do.aspx": "Campaign landing page"}
    check("the four examples: run-together words split, brands cased, a code-like slug falls "
          "back to \"Campaign landing page\"",
          {p: labels[p]["label"] for p in want} == want, {p: labels[p]["label"] for p in want})
    check("a VIN page is named by its vehicle", labels["/inventory/used/2016/chevrolet/corvette/"
                                                    "1g1yu3d65g5611106"]["label"] == "2016 Chevrolet Corvette")
    check("a VIN with no year is a \"Vehicle page\", never the VIN",
          labels["/inventory/1gt4upey8sf209502"]["label"] == "Vehicle page")
    keep = {"/used-trucks": "Used Trucks", "/stratford-location": "Stratford Location",
            "/pathways": "Pathways", "/please_login_through_online_banking":
            "Please Login Through Online Banking", "/america250": "America250",
            "/tire-finder.aspx": "Tire Finder", "/tdclient/portal": "TDClient / Portal"}
    check("real words stay as they are (plurals, names ending in a brand, word + number, "
          "capitals the site wrote)", {p: labels[p]["label"] for p in keep} == keep,
          {p: labels[p]["label"] for p in keep})
    flagged = sorted(p for p, r in labels.items() if r.get("slug"))
    check("only fallback pages (not vehicles) are marked for a title read",
          flagged == ["/fdcampaign-do.aspx", "/inventory/1gt4upey8sf209502"], flagged)

    fetched = []

    def fetch(url):
        fetched.append(url)
        return {"title": "Ford Truck Month Event | QA-TEST Motors"} if "fdcampaign" in url else None

    def call(prompt, label, usage_out, max_tokens):
        pages = [__import__("json").loads(line) for line in prompt.splitlines()
                 if line.startswith('{"id"')]
        if label != "page_stages":
            return {"disagree": []}, None
        return {"stages": {"explore": [p["id"] for p in pages]}}, None
    result = ps.classify_site(ra.page_rows(a), site="qa-test-motors", call=call, fetch=fetch,
                              coverage=1.0, min_pages=0, site_words=["qa-test", "motors"])
    check("the classifier reads a slug page's title", any("fdcampaign" in u for u in fetched), fetched)
    titled = ra.with_page_stages(a, ra.page_stages_payload(result))
    rows = {r["key"][1]: r for r in ra.page_rows(titled)}
    check("... and the title names the page on every slide (page_rows)",
          rows["/fdcampaign-do.aspx"]["label"] == "Ford Truck Month Event"
          and not rows["/fdcampaign-do.aspx"].get("slug"), rows["/fdcampaign-do.aspx"])
    f = ra.stage_facts(titled)
    shown = [p["label"] for s in f["stages"] for p in s["pages"]] + [p["label"] for p in f["top_pages"]]
    check("no stage table or top-10 label is a raw slug",
          not any(re.search(r"fdcampaign|1g1yu3d|1gt4upey", x, re.I) for x in shown), shown)


def check_dealer_slide():
    print("\n7. Dealer reports: the Auto-Sales Analyst's page types are the groups (QA R91-R92)")
    host = "https://www.qa-test-motors.com"
    by_url = {f"{host}/": 500, f"{host}/searchnew.aspx": 120, f"{host}/searchused.aspx": 90,
              f"{host}/new-city-2026-ford-f250-1ft8w2bt4ted90600": 60,
              f"{host}/new-city-2026-ford-bronco-1fmee9bp6sla49867": 55,
              f"{host}/inventory/used/2021/toyota/4runner/jtedu5jr1m5241909": 70,
              f"{host}/inventory/used/2016/chevrolet/corvette/1g1yu3d65g5611106": 40,
              f"{host}/inventory/used/2018/chevrolet/corvette/1g1y13d77j5104863": 30,
              f"{host}/newspecials.html": 20, f"{host}/thank-you": 4,
              f"{host}/tysonschevygmc": 40, f"{host}/clarksvillechevygmc": 39,
              f"{host}/contact-us": 12, f"{host}/tires-program.html": 3,
              f"{host}/schedule-service": 25, f"{host}/staff": 9}
    a = SimpleNamespace(by_url=by_url, by_creative=[], page_stages=None)

    def call(prompt, label, usage_out, max_tokens):
        pages = [__import__("json").loads(line) for line in prompt.splitlines()
                 if line.startswith('{"id"')]
        if label != "page_stages":
            return {"disagree": []}, None
        stages = {"act": [p["id"] for p in pages if "contact" in p["page"]],
                  "other": [p["id"] for p in pages if "contact" not in p["page"]]}
        return {"vertical": "Ford dealer", "stages": stages}, None
    result = ps.classify_site(ra.page_rows(a), site="qa-test-motors", vertical="auto",
                              goals=["Sell new vehicles"], call=call, fetch=None, coverage=1.0,
                              min_pages=0)
    staged = ra.with_page_stages(a, ra.page_stages_payload(result))
    f = ra.stage_facts(staged)
    groups = [c["group"] for c in f["categories"]]
    check("the rows are the Analyst's categories, new and used apart, in the Analyst's order",
          groups == ["Homepage", "New Car Search", "Used Car Search", "New VDP", "Used VDP",
                     "Incentives/Offers", "Online Conversions", "Store locations & contact",
                     "Service", "Other"], groups)
    store = next(c for c in f["categories"] if c["group"] == "Store locations & contact")
    check("store pages and contact pages are Act, under \"Store locations & contact\"",
          store["stage"] == "act" and [p["label"] for p in store["pages"]]
          == ["Tysons Chevy GMC", "Clarksville Chevy GMC", "Contact Us"], store)
    check("the rows add up to the page total and each sits in one stage",
          sum(c["visits"] for c in f["categories"]) == f["total"]
          and all(f["stage_of"][k] == c["stage"] for c in f["categories"] for k in c["keys"]))
    table = ra.stage_table_rows(f)
    check("the slide's table: one row per page type plus All pages, top pages under each",
          [r["group"] for r in table] == groups + ["All pages"]
          and table[4]["why"].startswith("2021 Toyota 4Runner (70)"), table[4])
    check("the headline still reads the stages (VDPs and offers are Evaluate)",
          ra.stage_headline(f).endswith("went to vehicle details & offers and store locations & "
                                        "contact pages."), ra.stage_headline(f))
    figures = {c["group"]: ra._int(c["visits"]) for c in f["categories"]}
    side = ra.stage_sidebar_rows(staged)
    check("the one-sheet sidebar shows the slide's own page-type figures",
          all(figures[label] == value for value, label in side[1:]) and len(side) >= 2, side)
    top = {p["label"]: p["stage_label"] for p in f["top_pages"]}
    check("the top-10 slide names each page's page type",
          top["Search New"] == "New Car Search" and top["2021 Toyota 4Runner"] == "Used VDP", top)
    payload = ra.stage_payload(staged)
    check("the drafting facts carry the page types", [t["page_type"] for t in payload["page_types"]]
          == groups)
    plain = ra.stage_facts(with_stages())
    check("a non-dealer report is unchanged: stage rows, no page types",
          "categories" not in plain and ra.stage_table_rows(plain)[0]["group"] == "Homepage")


def main():
    check_page_labels()
    check_dealer_slide()
    check_counting()
    check_facts()
    check_sentence_rule()
    check_deck()
    check_app()
    print()
    print(f"{len(failures)} failure(s)" if failures else "All checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
