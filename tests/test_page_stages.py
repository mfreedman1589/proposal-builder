"""The universal page stage classifier (page_stages.py), offline.

    python tests/test_page_stages.py

Synthetic QA-TEST sites for four verticals -- education, auto, legal, home
services -- each with opaque URLs. The Claude call is a stub that reads the
prompt the way the model would (path and title words), so what's checked is
everything code owns: which pages are sent, title fetches for opaque URLs,
validation (every page once, low confidence -> Other), the review pass
(a disagreement -> Other), inheritance from a parent folder, the counting
(stage totals reconcile with the page total), the saved map reused by a
later report (only new pages classified), rep corrections, and the
Other-share note.
"""
import json
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)
os.environ["PROPOSAL_BUILDER_TEST_MODE"] = "1"

import page_stages as ps  # noqa: E402
import report_assembly as ra  # noqa: E402

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}" + (f"  -- {str(detail)[:400]}" if detail else ""))


# ---------------------------------------------------------------------------
# Synthetic sites
# ---------------------------------------------------------------------------
SITES = {
    "education": ("https://www.qa-test-lakeside.edu", {
        "/": 4000, "/programs": 1500, "/programs/nursing-lpn-certificate": 900,
        "/programs/hvac-technician": 600, "/tuition-and-fees": 700, "/financial-aid": 500,
        "/apply": 800, "/admissions/visit-campus": 300, "/current-students": 650,
        "/my-lakeside-login": 400, "/go/x7k2": 550, "/hs": 450, "/news/spring-gala": 120,
        "/programs/nursing-lpn-certificate/requirements": 40, "/zz9/q1": 30,
    }),
    "auto": ("https://www.qa-test-ridgeway-motors.com", {
        "/": 3000, "/new-inventory": 1800, "/used-inventory": 1500, "/vehicle/3c4nj": 600,
        "/financing": 500, "/specials": 450, "/schedule-service": 700, "/service-department": 400,
        "/contact-us": 300, "/my-account": 200, "/careers": 80,
        "/used-inventory/suv": 35,
    }),
    "legal": ("https://www.qa-test-harbor-law.com", {
        "/": 2500, "/practice-areas/car-accidents": 1200, "/practice-areas/workplace-injury": 800,
        "/results": 600, "/reviews": 450, "/free-consultation": 700, "/contact": 500,
        "/client-portal": 150, "/p/48213": 400, "/blog/what-to-do-after-a-crash": 200,
        "/practice-areas/car-accidents/rideshare": 30,
    }),
    "home_services": ("https://www.qa-test-summit-heating.com", {
        "/": 2800, "/services/ac-repair": 1100, "/services/furnace-installation": 900,
        "/financing": 400, "/coupons": 600, "/schedule": 750, "/contact": 350,
        "/blog/furnace-filters": 150, "/s/9f2": 300, "/pay-my-bill": 200,
        "/services/ac-repair/emergency": 25,
    }),
}
# These small sites put a few pages past 85% of visits; the checks that read
# a specific page's stage classify to 99% so only the deliberate tail pages
# (the inheritance cases, under 1% each) are left to inherit.
COV = 0.99
TITLES = {   # what a title fetch returns; a URL missing here fails to fetch
    "/go/x7k2": {"title": "Spring Registration Is Open | QA-TEST Lakeside", "h1": "Spring Registration"},
    "/vehicle/3c4nj": {"title": "New 2026 Compass Latitude | QA-TEST Ridgeway Motors", "h1": ""},
    "/p/48213": {"title": "Wrongful Death Attorneys | QA-TEST Harbor Law", "h1": "Wrongful Death"},
}
LABELS = {
    "education": {"explore": "Programs & courses", "evaluate": "Tuition & aid",
                  "act": "Apply & visit", "existing": "Current students"},
    "auto": {"explore": "New & used inventory", "evaluate": "Financing & specials",
             "act": "Contact & service", "existing": "Owner accounts"},
    "legal": {"explore": "Practice areas", "evaluate": "Results & reviews",
              "act": "Free consultation", "existing": "Client portal"},
    "home_services": {"explore": "Heating & cooling services", "evaluate": "Financing & coupons",
                      "act": "Schedule service", "existing": "Pay my bill"},
}
RULES = [  # (word in path or title, stage) -- the stub's reading of a page
    ("login", "existing"), ("my-account", "existing"), ("portal", "existing"),
    ("current-students", "existing"), ("pay-my-bill", "existing"),
    ("schedule-service", "act"), ("service-department", "service"),
    ("apply", "act"), ("visit", "act"), ("consultation", "act"), ("contact", "act"),
    ("schedule", "act"), ("registration", "act"),
    ("tuition", "evaluate"), ("financial-aid", "evaluate"), ("financing", "evaluate"),
    ("specials", "evaluate"), ("coupons", "evaluate"), ("results", "evaluate"), ("reviews", "evaluate"),
    ("programs", "explore"), ("inventory", "explore"), ("vehicle", "explore"), ("compass", "explore"),
    ("practice-areas", "explore"), ("attorneys", "explore"), ("services", "explore"),
    ("news", "other"), ("blog", "other"), ("careers", "other"),
]


def attribution_for(vertical, extra=None):
    base, paths = SITES[vertical]
    urls = {f"{base}{p if p != '/' else '/'}": v for p, v in {**paths, **(extra or {})}.items()}
    return SimpleNamespace(by_url=urls, by_creative=[])


def rows_for(vertical, extra=None):
    return ra.page_rows(attribution_for(vertical, extra))


def make_stub(vertical, review_disagree=(), fail_first=False):
    """A stand-in for the model: classifies from path/title words, returns
    the compact form; the review names `review_disagree` paths."""
    seen = {"classify": [], "review": []}

    def call(prompt, label, usage_out, max_tokens):
        usage_out.append({"label": label, "input_tokens": len(prompt) // 4, "output_tokens": 50})
        pages = [json.loads(line) for line in prompt.splitlines() if line.startswith('{"id"')]
        if label == "page_stages":
            seen["classify"].append(pages)
            if fail_first:
                return None, "Claude couldn't be reached."
            goal = re.search(r"Campaign goal: (.*)", prompt).group(1).lower()
            stages = {s: [] for s in ("explore", "evaluate", "act", "existing", "other")}
            low, medium = [], []
            for p in pages:
                text = f"{p['page']} {p.get('title') or ''}".lower()
                stage = next((st for word, st in RULES if word in text), None)
                if stage == "service":
                    stage = "act" if "service" in goal else "existing"
                if stage is None:
                    stage, _ = "explore", low.append(p["id"])
                stages[stage].append(p["id"])
            return {"vertical": vertical, "labels": LABELS[vertical], "stages": stages,
                    "medium": medium, "low": low}, None
        seen["review"].append(pages)
        # `review_disagree`: paths (the review says Other) or {path: stage}.
        wanted = review_disagree if isinstance(review_disagree, dict) else             {path: "other" for path in review_disagree}
        return {"disagree": [{"id": p["id"], "stage": wanted[p["page"]]} for p in pages
                             if p["page"] in wanted]}, None
    return call, seen


def fetch(url):
    from urllib.parse import urlparse
    return TITLES.get(urlparse(url).path)


def stage_of_path(result, rows, path):
    return next(result["stage_of"][r["key"]] for r in rows if r["key"][1] == path.rstrip("/"))


# ---------------------------------------------------------------------------
def check_four_verticals():
    print("1. Four verticals, opaque URLs included")
    expect = {
        "education": {"": "entry", "/programs/nursing-lpn-certificate": "explore",
                      "/tuition-and-fees": "evaluate", "/apply": "act", "/current-students": "existing",
                      "/go/x7k2": "act",            # opaque: read from its title
                      "/hs": "other",               # opaque, title fetch failed: never a guess
                      "/programs/nursing-lpn-certificate/requirements": "explore",   # inherited
                      "/zz9/q1": "other"},          # beyond coverage, no classified parent
        "auto": {"/new-inventory": "explore", "/vehicle/3c4nj": "explore", "/financing": "evaluate",
                 "/schedule-service": "existing",   # dealer, sales goal: by rule
                 "/service-department": "existing", "/my-account": "existing",
                 "/used-inventory/suv": "explore"},
        "legal": {"/practice-areas/car-accidents": "explore", "/results": "evaluate",
                  "/free-consultation": "act", "/client-portal": "existing", "/p/48213": "explore",
                  "/practice-areas/car-accidents/rideshare": "explore"},
        "home_services": {"/services/ac-repair": "explore", "/coupons": "evaluate", "/schedule": "act",
                          "/pay-my-bill": "existing", "/s/9f2": "other",
                          "/services/ac-repair/emergency": "explore"},
    }
    for vertical, wants in expect.items():
        rows = rows_for(vertical)
        call, seen = make_stub(vertical)
        result = ps.classify_site(rows, site=f"qa-test-{vertical}", vertical=vertical,
                                  goals=["Drive new enrollments" if vertical == "education" else "Drive leads"],
                                  call=call, fetch=fetch, other_note_share=0.99, coverage=COV, min_pages=0)
        got = {p: stage_of_path(result, rows, p) for p in wants}
        check(f"{vertical}: every page in its stage", got == wants,
              {p: (got[p], wants[p]) for p in wants if got[p] != wants[p]})
        check(f"{vertical}: labels in the client's words",
              result["rollup"]["stages"][1]["label"] == LABELS[vertical]["explore"])
        roll = result["rollup"]
        check(f"{vertical}: stage totals reconcile with the page total",
              sum(s["visits"] for s in roll["stages"]) == roll["total"]
              == sum(r["visitors"] for r in rows), roll["total"])
        check(f"{vertical}: Evaluate + Act share computed by code",
              abs(roll["evaluate_act_share"]
                  - (roll["stages"][2]["visits"] + roll["stages"][3]["visits"]) / roll["total"]) < 1e-9)
        check(f"{vertical}: two calls (classify + review), tokens recorded",
              result["calls"] == 2 and len(result["usage"]) == 2, result["usage"])
        sent = {p["page"] for p in seen["classify"][0]}
        check(f"{vertical}: the homepage isn't sent (Entry by rule)", "/" not in sent, sent)


def check_auto_goal():
    print("\n2. The campaign goal decides a dealer's service pages")
    rows = rows_for("auto")
    call, _ = make_stub("auto")
    fixed_ops = ps.classify_site(rows, site="qa-test-auto", goals=["Grow service department visits"],
                                 call=call, fetch=fetch, coverage=COV, min_pages=0)
    check("service pages are Act for a fixed-ops campaign",
          stage_of_path(fixed_ops, rows, "/service-department") == "act")
    sales = ps.classify_site(rows, site="qa-test-auto", goals=["Sell new vehicles"], call=call, fetch=fetch,
                             coverage=COV, min_pages=0)
    check("... and Existing customer otherwise",
          stage_of_path(sales, rows, "/service-department") == "existing")
    call, _ = make_stub("auto", review_disagree=("/schedule-service", "/service-department"))
    doubted = ps.classify_site(rows, site="qa-test-auto", vertical="auto", goals=["Sell new vehicles"],
                               call=call, fetch=fetch, coverage=COV, min_pages=0)
    check("dealer, sales goal: service and schedule-service are Existing customer even when the "
          "review sends them to Other",
          stage_of_path(doubted, rows, "/schedule-service") == "existing"
          and stage_of_path(doubted, rows, "/service-department") == "existing")
    no_goal = ps.classify_site(rows, site="qa-test-auto", vertical="auto", goals=[],
                               call=call, fetch=fetch, coverage=COV, min_pages=0)
    check("... a dealer with no stated goal is a sales campaign",
          stage_of_path(no_goal, rows, "/schedule-service") == "existing")
    call, _ = make_stub("auto")
    fixed = ps.classify_site(rows, site="qa-test-auto", vertical="auto", goals=["Grow service department visits"],
                             call=call, fetch=fetch, coverage=COV, min_pages=0)
    check("... a service goal leaves them to the model (Act)",
          stage_of_path(fixed, rows, "/schedule-service") == "act")
    check("... and the Act label stops naming service once its pages have moved",
          ps.drop_service_from_label("Contact, directions & service") == "Contact & directions"
          and ps.drop_service_from_label("Book a test drive") == "Book a test drive")
    check("the rule is the dealer's only",
          ps.dealer_sales_service_stage(("h", "/services/ac-repair"), ps.is_dealer("home_services"), []) is None
          and ps.is_dealer("auto") and ps.is_dealer(None, None, "Car dealership"))
    check("the prompt carries the goal",
          "Campaign goal: Grow service department visits" in ps.build_classify_prompt(
              [], "x", goals=["Grow service department visits"]))


def check_title_fetch():
    print("\n3. Opaque URLs and a failed title fetch")
    check("opaque: short code, ID, hash", all(ps.is_opaque_path(p) for p in ("/hs", "/p/48213", "/x7k2q", "/s/9f2")))
    check("readable: words, known short words, the homepage",
          not any(ps.is_opaque_path(p) for p in ("", "/apply", "/programs/nursing", "/faq", "/go/brightscholarship")))
    rows = rows_for("education")
    calls = []

    def counting_fetch(url):
        calls.append(url)
        return fetch(url)
    call, seen = make_stub("education")
    result = ps.classify_site(rows, site="qa-test-lakeside.edu", call=call, fetch=counting_fetch, coverage=COV, min_pages=0)
    check("only opaque pages are fetched", sorted(u.rsplit("/", 1)[-1] for u in calls) == ["hs", "x7k2"],
          calls)
    sent = {p["page"]: p for p in seen["classify"][0]}
    check("the fetched title goes to the model, site name dropped",
          sent["/go/x7k2"].get("title") == "Spring Registration Is Open", sent["/go/x7k2"])
    check("a failed fetch is sent as unreadable", sent["/hs"].get("note", "").startswith("unreadable"))
    check("... and lands in Other at low confidence, whatever the model said",
          stage_of_path(result, rows, "/hs") == "other"
          and result["map"]["pages"]["qa-test-lakeside:/hs"]["confidence"] == "low")
    check("a failed fetch is reported", result["failed_fetch"] == ["qa-test-lakeside:/hs"], result["failed_fetch"])
    check("the site name is dropped from a title", ps.clean_title("Rates | QA-TEST Bank", ["qa-test"]) == "Rates")


def check_review_pass():
    print("\n4. The second pass")
    rows = rows_for("legal")
    call, seen = make_stub("legal", review_disagree=("/results",))
    result = ps.classify_site(rows, site="qa-test-harbor-law", call=call, fetch=fetch, coverage=COV, min_pages=0)
    check("a page the review says fits no stage moves to Other",
          stage_of_path(result, rows, "/results") == "other", result["map"]["pages"].get("qa-test-harbor-law:/results"))
    entry = result["map"]["pages"]["qa-test-harbor-law:/results"]
    check("... recorded as the review's call, the first stage kept for the panel",
          entry["source"] == "review" and entry["first_stage"] == "evaluate", entry)
    check("the review sees at most 50 pages, none already in Other",
          0 < len(seen["review"][0]) <= ps.REVIEW_TOP
          and all(p["stage"] != "other" for p in seen["review"][0]))
    check("an agreeing review changes nothing",
          stage_of_path(result, rows, "/reviews") == "evaluate")
    call, seen = make_stub("legal", review_disagree={"/results": "act", "/reviews": "entry"})
    result = ps.classify_site(rows, site="qa-test-harbor-law", call=call, fetch=fetch, coverage=COV, min_pages=0)
    check("a page the review puts in another stage moves to that stage, not Other",
          stage_of_path(result, rows, "/results") == "act"
          and result["map"]["pages"]["qa-test-harbor-law:/results"]["first_stage"] == "evaluate")
    check("... and a review naming Entry for a page that isn't the homepage sends it to Other",
          stage_of_path(result, rows, "/reviews") == "other")
    check("the review prompt asks for the stage that fits, Other only when none does",
          "Use \"other\" only when no stage fits" in ps.build_review_prompt([], "x"))
    landing = [r["key"] for r in rows if r["key"][1] == "/free-consultation"]
    call, seen = make_stub("legal", review_disagree=("/free-consultation",))
    result = ps.classify_site(rows, site="qa-test-harbor-law", call=call, fetch=fetch, coverage=COV,
                              min_pages=0, landing_keys=landing)
    sent = {p["page"]: p for p in seen["classify"][0]}
    check("a campaign landing page is flagged to the model",
          sent["/free-consultation"].get("campaign_landing_page") is True)
    check("... and the review never demotes it to Other",
          stage_of_path(result, rows, "/free-consultation") == "act"
          and all(p["page"] != "/free-consultation" for p in seen["review"][0]))


def check_validation():
    print("\n5. Validation")
    out, notes = ps.validate_assignments(
        {"stages": {"explore": [1, 2], "act": [2], "bogus": [3], "evaluate": [4]}, "low": [4]}, {1, 2, 3, 4, 5})
    check("one page, one stage: a page given two stages is Other", out[2] == ("other", "low"), out)
    check("an unknown stage is Other", out[3][0] == "other")
    check("low confidence is Other", out[4][0] == "other")
    check("a missing page is Other, and noted", out[5][0] == "other" and any("5" in n for n in notes), notes)
    check("a normal page keeps its stage", out[1] == ("explore", "high"))
    out, _ = ps.validate_assignments({"stages": {"entry": [1]}}, {1})
    check("only the homepage is Entry (code's rule)", out[1][0] == "explore")
    try:
        ps.stage_rollup([{"key": ("x", "/a"), "label": "A", "visitors": 5}], {}, {})
        raised = False
    except ValueError:
        raised = True
    check("an unassigned page stops the count rather than shipping a wrong total", raised)


def check_failed_call():
    print("\n6. A failed call never stops the report")
    rows = rows_for("home_services")
    call, _ = make_stub("home_services", fail_first=True)
    result = ps.classify_site(rows, site="qa-test-summit", call=call, fetch=fetch)
    check("every page still has a stage", len(result["stage_of"]) == len(rows))
    check("unclassified pages are Other; the homepage is still Entry",
          stage_of_path(result, rows, "/coupons") == "other" and stage_of_path(result, rows, "/") == "entry")
    check("an internal note says so, and the Other share note fires",
          any("failed" in n for n in result["notes"]) and any("Other" in n for n in result["notes"]),
          result["notes"])
    check("no review call after a failed first call", result["calls"] == 1)


def check_saved_map():
    print("\n7. A later report reuses the saved map")
    rows = rows_for("education")
    call, seen = make_stub("education")
    first = ps.classify_site(rows, site="qa-test-lakeside.edu", call=call, fetch=fetch)
    saved = json.loads(json.dumps(first["map"]))           # what the store round-trips
    again = ps.classify_site(rows, site="qa-test-lakeside.edu", call=call, fetch=fetch, saved_map=saved)
    check("same pages: no call at all", again["calls"] == 0, again["calls"])
    check("... and the same groups", again["stage_of"] == first["stage_of"])
    rows2 = rows_for("education", {"/programs/welding-certificate": 2500})
    seen["classify"].clear()
    later = ps.classify_site(rows2, site="qa-test-lakeside.edu", call=call, fetch=fetch, saved_map=saved)
    sent = [p["page"] for p in seen["classify"][0]] if seen["classify"] else []
    check("a new page: only that page is classified", sent == ["/programs/welding-certificate"], sent)
    check("the earlier pages keep their stages",
          all(later["stage_of"][r["key"]] == first["stage_of"][r["key"]] for r in rows))
    check("labels carry over", later["labels"]["explore"] == "Programs & courses")


def check_corrections():
    print("\n8. Rep corrections are saved and win")
    rows = rows_for("education")
    call, _ = make_stub("education")
    first = ps.classify_site(rows, site="qa-test-lakeside.edu", call=call, fetch=fetch)
    fixed = ps.apply_corrections(first["map"], moves={"qa-test-lakeside:/hs": "existing"},
                                 labels={"existing": "Student services"}, vertical="education")
    again = ps.classify_site(rows, site="qa-test-lakeside.edu", call=call, fetch=fetch, saved_map=fixed)
    check("a moved page stays where the rep put it", stage_of_path(again, rows, "/hs") == "existing")
    check("a renamed label stays", again["labels"]["existing"] == "Student services")
    rows2 = rows_for("education", {"/programs/welding-certificate": 2500})
    later = ps.classify_site(rows2, site="qa-test-lakeside.edu", call=call, fetch=fetch, saved_map=again["map"])
    check("... even after a new classification run",
          later["labels"]["existing"] == "Student services" and stage_of_path(later, rows2, "/hs") == "existing")
    check("the vertical the rep chose is kept", later["vertical"] == "education")


def check_other_note():
    print("\n9. The Other-share note")
    rows = rows_for("education")
    call, _ = make_stub("education")
    quiet = ps.classify_site(rows, site="x", call=call, fetch=fetch)
    check("under 20%: no note", not any("in Other" in n for n in quiet["notes"]), quiet["notes"])
    loud = ps.classify_site(rows, site="x", call=call, fetch=fetch, other_note_share=0.01)
    check("over the setting: an internal note", any("in Other" in n for n in loud["notes"]))


def check_selection():
    print("\n10. Which pages are sent")
    rows = [{"key": ("x", f"/p{i}"), "url": f"https://x.com/p{i}", "label": f"P{i}",
             "visitors": 1000 - i} for i in range(400)]
    chosen = ps.pages_to_classify(rows)
    total = sum(r["visitors"] for r in rows)
    check("at most 250 pages", len(chosen) == 250)
    small = rows[:20]
    picked = ps.pages_to_classify(small, floor=0)
    covered = sum(r["visitors"] for r in picked) / sum(r["visitors"] for r in small)
    check("enough pages to cover 85% of visits, no more than needed",
          covered >= 0.85 and sum(r["visitors"] for r in picked[:-1]) / sum(r["visitors"] for r in small) < 0.85)
    must = ps.pages_to_classify(rows, cap=5, must=[("x", "/p399")])
    check("a landing page is sent wherever it ranks", ("x", "/p399") in [r["key"] for r in must])
    check("total unchanged", total == sum(r["visitors"] for r in rows))
    check("at least 30 pages on a small site", len(ps.pages_to_classify(small)) == 20
          and len(ps.pages_to_classify(rows, coverage=0.01)) == ps.MIN_PAGES)
    home = [{"key": ("x", ""), "url": "https://x.com/", "label": "Homepage", "visitors": 100000}] + small
    check("the homepage neither counts toward coverage nor is sent",
          ("x", "") not in [r["key"] for r in ps.pages_to_classify(home, floor=0)]
          and len(ps.pages_to_classify(home, floor=0)) == len(picked))


def check_prefix_inheritance():
    print("\n11. Flat dealer pages inherit from classified pages sharing a URL prefix")
    base = "https://www.qa-test-ridgeway-motors.com"
    paths = {"/": 5000, "/used-2021-honda-civic-a1": 400, "/used-2022-ford-escape-b2": 380,
             "/used-2020-kia-soul-c3": 360, "/new-2026-jeep-compass-d4": 350,
             "/new-2026-jeep-cherokee-e5": 340, "/inventory/used/2021/ford/f150/1ft001": 300,
             "/inventory/used/2023/gmc/sierra/1gt002": 290, "/service-oil-change": 200,
             "/certified-pre-owned-honda-f6": 150,
             # the tail, past the classified pages: no parent folder is a page
             "/used-2019-mazda-cx5-z9": 4, "/new-2026-jeep-wrangler-y8": 4,
             "/inventory/used/2020/chevy/tahoe/1gn003": 3, "/certified-pre-owned-kia-x7": 3,
             "/random-tail-page": 2}
    urls = {f"{base}{p}": v for p, v in paths.items()}
    rows = ra.page_rows(SimpleNamespace(by_url=urls, by_creative=[]))

    def call(prompt, label, usage_out, max_tokens):
        pages = [json.loads(line) for line in prompt.splitlines() if line.startswith('{"id"')]
        if label != "page_stages":
            return {"disagree": []}, None
        stages = {"explore": [], "evaluate": [], "act": [], "existing": [], "other": []}
        for p in pages:
            stages["act" if "service" in p["page"] else "evaluate" if "certified" in p["page"]
                   else "explore"].append(p["id"])
        low = [p["id"] for p in pages if p["page"] == "/used-2020-kia-soul-c3"]
        return {"vertical": "auto", "labels": LABELS["auto"], "stages": stages, "low": low}, None
    classified = [p for p in paths if paths[p] >= 150 and p != "/"]
    result = ps.classify_site(rows, site="qa-test-ridgeway-motors.com", call=call, fetch=None,
                              coverage=0.97, min_pages=0)
    got = lambda p: stage_of_path(result, rows, p)     # noqa: E731
    check("the classified pages are the ones over the tail",
          result["classified"] == len(classified), result["classified"])
    check("/used-... and /new-... flat pages take their prefix's stage",
          got("/used-2019-mazda-cx5-z9") == "explore" and got("/new-2026-jeep-wrangler-y8") == "explore")
    check("a VIN page under /inventory/used/... takes the folder's classified pages' stage",
          got("/inventory/used/2020/chevy/tahoe/1gn003") == "explore")
    check("one classified sibling isn't enough (certified-...: 1 page)",
          got("/certified-pre-owned-kia-x7") == "other")
    check("a page with no prefix match stays Other", got("/random-tail-page") == "other")
    check("a low-confidence vehicle page takes its confident prefix siblings' stage",
          got("/used-2020-kia-soul-c3") == "explore")
    check("counted as inherited by prefix", result["inherited_by_prefix"] == 4,
          result["inherited_by_prefix"])
    split = {**paths, "/used-parts-g7": 160, "/used-parts-h8": 155, "/used-2018-audi-a4-y1": 2}
    urls2 = {f"{base}{p}": v for p, v in split.items()}
    rows2 = ra.page_rows(SimpleNamespace(by_url=urls2, by_creative=[]))

    def call2(prompt, label, usage_out, max_tokens):
        pages = [json.loads(line) for line in prompt.splitlines() if line.startswith('{"id"')]
        if label != "page_stages":
            return {"disagree": []}, None
        stages = {"explore": [], "evaluate": [], "act": [], "existing": [], "other": []}
        for p in pages:
            stages["act" if "parts" in p["page"] else "explore"].append(p["id"])
        return {"labels": LABELS["auto"], "stages": stages}, None
    r2 = ps.classify_site(rows2, site="x", call=call2, fetch=None, coverage=0.97, min_pages=0)
    check("a prefix whose classified pages disagree (3 explore, 2 act) passes nothing on",
          stage_of_path(r2, rows2, "/used-2018-audi-a4-y1") == "other")
    failed = ps.classify_site(rows, site="x", call=lambda *a: (None, "down"), fetch=None)
    check("a failed first call is flagged, so the report keeps its old page groups",
          failed["failed"] and not result["failed"])


def main():
    check_four_verticals()
    check_auto_goal()
    check_title_fetch()
    check_review_pass()
    check_validation()
    check_failed_call()
    check_saved_map()
    check_corrections()
    check_other_note()
    check_selection()
    check_prefix_inheritance()
    print()
    print(f"{len(failures)} failure(s)" if failures else "All checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
