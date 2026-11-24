"""Universal page stages for the attribution report -- every advertiser, any
category, gets page groups with no rep step.

Five stages, each labelled in the client's own words by the model:

    entry     the homepage
    explore   what they offer (programs, inventory, practice areas, services)
    evaluate  price, financing, proof (rates, tuition, reviews, specials)
    act       apply, schedule, contact, visit -- and the campaign goal's pages
    existing  existing customers (login, support, account tasks)
    other     anything uncertain -- never a guess

The model only assigns stages and writes labels; code does every count
(`stage_rollup`) and checks that every page is assigned exactly once and the
stage totals add up to the page total. A second, smaller call reviews the top
pages; a disagreement moves the page to Other. The result is saved per
website (db.page_stage_maps) and a later report classifies only new pages.

No Streamlit and no db import here: the Claude call, the title fetch and the
store are passed in (`classify_site`), so tests run offline.
"""
import html
import json
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.parse import urlparse

import analyst_categories

STAGES = ("entry", "explore", "evaluate", "act", "existing", "other")
STAGE_NAMES = {"entry": "Entry", "explore": "Explore", "evaluate": "Evaluate", "act": "Act",
               "existing": "Existing customer", "other": "Other"}
DEFAULT_LABELS = {"entry": "Homepage", "explore": "What they offer",
                  "evaluate": "Pricing & proof", "act": "Apply, book & contact",
                  "existing": "Existing customers", "other": "Other pages"}
CLASSIFIED_SOURCES = ("model", "review", "rep", "homepage")

COVERAGE = 0.85          # classify the top pages covering this share of page visits
MAX_PAGES = 250          # ... but never more than this many
MIN_PAGES = 30           # ... and never fewer (a small or homepage-heavy site)
REVIEW_TOP = 50          # the second pass checks this many top pages
OTHER_NOTE_SHARE = 0.20  # an internal note when Other is above this share
MAX_TITLE_FETCHES = 40
TITLE_TIMEOUT = 4.0
TITLE_STEP_TIMEOUT = 12.0   # all of one run's title fetches together
MAP_VERSION = 1

_TITLE_CACHE = {}


# ---------------------------------------------------------------------------
# Pages and websites
# ---------------------------------------------------------------------------
def page_id(row_key):
    """The map's key for a page: "host:/path" from a `_page_key` tuple."""
    host, path = row_key
    return f"{host}:{path}"


def site_domain(urls_by_visits):
    """The website a map is saved under: the registrable domain ("lakeside.edu")
    of the most-visited page's host, "www." dropped."""
    best = None
    for url, visits in urls_by_visits:
        host = (urlparse(str(url or "")).netloc or "").lower().split(":")[0]
        if host and (best is None or visits > best[1]):
            best = (host, visits)
    if not best:
        return None
    parts = best[0].split(".")
    if parts[0] == "www":
        parts = parts[1:]
    tail = 3 if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "org", "ac", "gov") else 2
    return ".".join(parts[-tail:])


_READABLE_SHORT = {"faq", "faqs", "blog", "news", "home", "shop", "cart", "menu", "team", "jobs",
                   "help", "give", "tour", "food", "golf", "spa", "pool", "deals", "sale", "auto",
                   "cars", "loan", "rates", "pay", "book", "join", "apply", "art", "arts", "camp",
                   "kids", "gym", "swim", "about", "events", "store", "login", "map", "visit",
                   "used", "new", "parts", "law", "hvac", "suv", "suvs", "evs", "rv", "rvs", "rent", "buy", "sell", "dine", "bar"}


def is_opaque_path(path):
    """True when a page's own name has no readable word -- a short code, an
    ID, a hash ("/hs", "/p/48213", "/x7k2q"). The homepage is never opaque."""
    segments = [s for s in str(path or "").split("/") if s]
    if not segments:
        return False
    last = re.sub(r"\.(?:aspx?|html?|php|jsp|cfm)$", "", segments[-1], flags=re.IGNORECASE)
    tokens = [t for t in re.split(r"[-_.+~%]+", last.lower()) if t]
    for token in tokens:
        if token in _READABLE_SHORT:
            return False
        if token.isalpha() and len(token) >= 4 and re.search(r"[aeiouy]", token) \
                and not re.search(r"[^aeiouy]{7,}", token):
            return False
    return True


def clean_title(title, site_words=()):
    """A page title as a label: the site-name half of "Page | Site" dropped,
    whitespace collapsed, at most 80 characters."""
    text = re.sub(r"\s+", " ", html.unescape(str(title or ""))).strip()
    parts = [p.strip() for p in re.split(r"\s+[|\-–—:]\s+", text) if p.strip()]
    if len(parts) > 1:
        lows = [w.lower() for w in site_words if w]
        keep = [p for p in parts if not any(w and w in p.lower() for w in lows)]
        text = (keep or parts)[0]
    return text[:80].strip()


def fetch_page_title(url, timeout=TITLE_TIMEOUT):
    """{"title", "h1"} read from the page's HTML (a plain GET, the first
    256 KB only), or None when the fetch fails. Cached per URL for the
    process."""
    if url in _TITLE_CACHE:
        return _TITLE_CACHE[url]
    found = None
    try:
        request = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0 (compatible; report-page-title/1.0)",
                          "Accept": "text/html"})
        with urllib.request.urlopen(request, timeout=timeout) as response:   # noqa: S310
            if "html" in str(response.headers.get("Content-Type") or "html").lower():
                body = response.read(262144).decode("utf-8", errors="replace")
                title = re.search(r"<title[^>]*>(.*?)</title>", body, re.IGNORECASE | re.DOTALL)
                h1 = re.search(r"<h1[^>]*>(.*?)</h1>", body, re.IGNORECASE | re.DOTALL)

                def text(m):
                    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))).strip() \
                        if m else ""
                if text(title) or text(h1):
                    found = {"title": text(title)[:200], "h1": text(h1)[:200]}
    except Exception:                                                   # noqa: BLE001
        found = None
    _TITLE_CACHE[url] = found
    return found


# ---------------------------------------------------------------------------
# What gets classified
# ---------------------------------------------------------------------------
def pages_to_classify(rows, coverage=COVERAGE, cap=MAX_PAGES, must=(), floor=MIN_PAGES):
    """The top pages by visits covering `coverage` of the page visits that
    aren't the homepage's (the homepage is Entry by rule; counting it let one
    homepage-heavy site send two pages), at least `floor` pages, at most
    `cap`, plus any page in `must` (landing pages, pages matching a
    creative) wherever it ranks. `rows` are `report_assembly.page_rows`."""
    rows = [r for r in rows if r["key"][1] != ""]
    total = sum(r["visitors"] for r in rows) or 0
    chosen, running = [], 0
    for r in rows:
        if len(chosen) >= cap or (len(chosen) >= floor and total and running >= coverage * total):
            break
        chosen.append(r)
        running += r["visitors"]
    keys = {r["key"] for r in chosen}
    chosen += [r for r in rows if r["key"] in set(must) and r["key"] not in keys]
    return chosen


def _parent_paths(path):
    segs = [s for s in str(path or "").split("/") if s]
    return ["/" + "/".join(segs[:i]) for i in range(len(segs) - 1, 0, -1)]


def inherit_stage(key, known):
    """The stage of `key`'s nearest classified parent folder on the same host
    ("/programs/nursing/lpn" takes "/programs/nursing"'s), or None. `known`
    is {page_id: entry}; Other, inherited and homepage entries don't pass on."""
    host, path = key
    for parent in _parent_paths(path):
        entry = known.get(f"{host}:{parent}")
        if entry and entry.get("source") in ("model", "review", "rep") and entry.get("stage") != "other":
            return entry["stage"]
    return None


# Dealer sites (Matt, 2026-11-24): the Auto-Sales Analyst's own page
# categories decide the stage (analyst_categories), so the report and the
# Analyst agree; a page the Analyst files under "Other" keeps the
# classifier's stage, and a store's own page on a group site is Act. One
# rule: it replaced the earlier "service in the address" rule. A rep's move
# in the Page groups panel still wins.
_DEALER_WORDS = re.compile(r"\b(auto|automotive|dealer|dealership|car|cars|vehicles?)\b", re.I)
DEALER_MIN_VINS = 5          # vehicle pages with a VIN before a site reads as a dealer's
DEALER_LABELS = {"explore": "Inventory search", "evaluate": "Vehicle details & offers",
                 "act": "Contact & online forms", "existing": "Service"}
STORE_ACT_LABEL = "Store locations & contact"


def is_dealer(*verticals):
    return any(_DEALER_WORDS.search(str(v or "").replace("_", " ")) for v in verticals)


def dealer_site(rows, *verticals):
    """A dealer's site: the vertical says so, or its pages carry VINs."""
    if is_dealer(*verticals):
        return True
    vins = 0
    for r in rows:
        if analyst_categories.extract_vin(r["url"]) != "N/A":
            vins += 1
            if vins >= DEALER_MIN_VINS:
                return True
    return False


def dealer_stage(row, goals=()):
    """(stage, why) for a dealer page by rule, or (None, None) when the
    classifier decides (the Analyst's "Other", not a store page)."""
    category = analyst_categories.categorize(row["url"])
    stage = analyst_categories.category_stage(category, goals)
    if stage:
        return stage, category
    if analyst_categories.is_store_page(row["url"]):
        return "act", "store"
    return None, None


_PREFIX_SIBLINGS = 2      # classified pages sharing a prefix before a flat page inherits
_PREFIX_AGREEMENT = 0.67  # ... and this share of them on one stage


def _url_prefixes(key):
    """A page's URL prefixes, most specific first: the leading word of its
    own name within its folder ("/used-2019-honda-civic-x7k2" -> "used-"),
    then each enclosing folder, deepest first ("/inventory/used/2021/acura/
    tlx/<vin>" -> "/inventory/used/2021/acura/tlx", ... "/inventory"). The
    site root is never a prefix."""
    host, path = key
    segs = [s for s in str(path or "").split("/") if s]
    if not segs:
        return []
    out = []
    m = re.match(r"([a-z]{3,})[-_]", segs[-1].lower())
    if m:
        out.append(("word", host, "/".join(segs[:-1]), m.group(1)))
    out += [("dir", host, "/".join(segs[:i])) for i in range(len(segs) - 1, 0, -1)]
    return out


def prefix_stage_index(known):
    """{url prefix: stage} from the classified pages in `known`: a prefix
    ("/new-...", "/used-...", "/certified-...", "/service-...", or a folder
    like "/inventory/used") whose classified pages mostly agree on one
    stage. Dealer sites name thousands of vehicle pages flat at the root or
    deep under folders that are never pages themselves, so the parent-folder
    rule finds nothing to inherit from."""
    counts = {}
    for pid, entry in known.items():
        if entry.get("source") not in ("model", "review", "rep") or entry.get("stage") == "other":
            continue
        host, _, path = pid.partition(":")
        for pre in _url_prefixes((host, path)):
            counts.setdefault(pre, {}).setdefault(entry["stage"], 0)
            counts[pre][entry["stage"]] += 1
    index = {}
    for pre, by_stage in counts.items():
        n = sum(by_stage.values())
        stage, top = max(by_stage.items(), key=lambda kv: kv[1])
        if n >= _PREFIX_SIBLINGS and top / n >= _PREFIX_AGREEMENT:
            index[pre] = stage
    return index


def inherit_prefix(key, index):
    """The stage shared by classified pages with `key`'s most specific URL
    prefix that has one, or None."""
    for pre in _url_prefixes(key):
        if pre in index:
            return index[pre]
    return None


# ---------------------------------------------------------------------------
# The two calls
# ---------------------------------------------------------------------------
_STAGE_GUIDE = """Stages (use these keys):
- "entry": the homepage only.
- "explore": what the business offers -- programs, courses, products, inventory, services, practice areas, menus, locations as offerings.
- "evaluate": weighing it up -- prices, tuition, rates, financing, specials, reviews, testimonials, results, comparisons, FAQs about cost or fit.
- "act": taking a step -- apply, enroll, register, schedule, book, request a quote, contact, directions, visit, buy, checkout, confirmation/thank-you pages. Any page that serves the campaign goal is "act" (a dealer's service and schedule-service pages are "act" for a service or fixed-ops campaign and "existing" for a sales campaign -- never "other").
- "existing": existing customers -- login, account, online banking, student portals, current students, support, pay a bill, returns.
- "other": careers, news, blog, policies, unrelated content, or ANY page you are not sure about.

Worked examples (other businesses, for calibration):
- explore: "/programs/nursing-lpn" (college), "/new-inventory/suv" (dealer), "/practice-areas/personal-injury" (law firm), "/checking-accounts" (bank).
- evaluate: "/tuition-and-fees" (college), "/specials/lease-offers" (dealer), "/rates/auto-loans" (bank), "/reviews" (home services).
- act: "/apply" (college), "/schedule-service" (dealer, service campaign), "/contact-us", "/locations/downtown-branch" (bank directions), "/request-a-quote" (home services).
- existing: "/online-banking-login", "/make-a-loan-payment" and "/loan-payments" (bank -- paying an existing loan), "/current-students" and "/academic-calendar" (college), "/my-account".
- other: "/careers", "/blog/2024-holiday-hours", "/privacy-policy", "/news/press-release".

Confidence: "high" when the URL/title plainly says what the page is; "medium" when it is a reasonable reading; "low" when you are guessing. A low-confidence page is treated as "other", so never guess -- say "low"."""


def build_classify_prompt(pages, site, vertical=None, goals=(), landing_pages=(), creatives=()):
    """The first call's prompt. `pages` are [{"id", "path", "visits", "title",
    "opaque"}] -- ids, not URLs, come back, so nothing is matched on text."""
    lines = []
    for p in pages:
        item = {"id": p["id"], "page": p["path"], "visits": p["visits"]}
        if p.get("landing"):
            item["campaign_landing_page"] = True
        if p.get("title"):
            item["title"] = p["title"]
        elif p.get("opaque"):
            item["title"] = None
            item["note"] = "unreadable URL and the page title could not be read"
        lines.append(json.dumps(item, ensure_ascii=False))
    goal_text = "; ".join(str(g) for g in goals if str(g).strip()) or "not stated"
    return (
        "You classify a website's pages for a client report on a streaming TV campaign. "
        "Assign every page below to one stage of a visitor's path and label each stage in this "
        "client's own language.\n\n"
        f"Website: {site}\nVertical (may be a guess): {vertical or 'unknown'}\n"
        f"Campaign goal: {goal_text}\n"
        f"Campaign landing pages: {', '.join(landing_pages) or 'none named'}\n"
        f"Creatives: {', '.join(creatives) or 'none named'}\n\n"
        f"{_STAGE_GUIDE}\n\n"
        "A page marked campaign_landing_page is where the ad sends viewers: classify it by what "
        "it is (an offer or product page is explore or evaluate, a sign-up or booking page is "
        "act) -- never other.\n\n"
        "Labels: for each stage, 2-4 words a reader at this business would use for those pages "
        "(\"Programs & courses\", \"New and used inventory\", \"Practice areas\", \"Apply & "
        "register\", \"Current students\"). Use \"&\" not \"and\" to join two things. Describe "
        "only pages you put in the stage.\n\n"
        "Pages (one JSON object per line):\n" + "\n".join(lines) + "\n\n"
        "Return JSON only, no commentary -- page ids listed under their stage, and every id "
        "whose confidence is not high listed again under \"medium\" or \"low\":\n"
        '{"vertical": "<one or two words for the business type>", '
        '"labels": {"explore": "...", "evaluate": "...", "act": "...", "existing": "..."}, '
        '"stages": {"explore": [<ids>], "evaluate": [<ids>], "act": [<ids>], '
        '"existing": [<ids>], "other": [<ids>]}, '
        '"medium": [<ids>], "low": [<ids>]}\n'
        "Every id exactly once across the stages.")


def build_review_prompt(pages, site, goals=()):
    """The second call: the top pages with their stages; the model names only
    the ids it would not put there."""
    lines = [json.dumps({"id": p["id"], "page": p["path"], "title": p.get("title") or None,
                         "stage": p["stage"]}, ensure_ascii=False) for p in pages]
    goal_text = "; ".join(str(g) for g in goals if str(g).strip()) or "not stated"
    return (
        f"Check page classifications for {site}. Campaign goal: {goal_text}\n\n{_STAGE_GUIDE}\n\n"
        "Pages:\n" + "\n".join(lines) + "\n\n"
        "List ONLY the ids whose stage you disagree with, each with the stage that fits it "
        "better. Use \"other\" only when no stage fits the page. Return JSON only: "
        '{"disagree": [{"id": <id>, "stage": "<the stage that fits>"}]} -- an empty list when '
        "all are right.")


def label_case(label):
    """"Programs & Courses" -> "Programs & courses": sentence case, a word in
    capitals (HVAC, FAQ) or with inner capitals kept."""
    words = str(label or "").split()
    out = []
    for i, w in enumerate(words):
        if i == 0 or (len(w) >= 2 and (w.isupper() or any(c.isupper() for c in w[1:]))):
            out.append(w[:1].upper() + w[1:] if i == 0 else w)
        else:
            out.append(w.lower())
    return " ".join(out)


def _norm_stage(value):
    v = str(value or "").strip().lower().replace(" ", "_")
    aliases = {"existing_customer": "existing", "existing_customers": "existing", "home": "entry"}
    v = aliases.get(v, v)
    return v if v in STAGES else None


def validate_assignments(response, ids):
    """({id: (stage, confidence)}, notes) from the first call's JSON: every id
    in `ids` exactly once -- a missing id, an unknown stage, a duplicate that
    disagrees with itself, or a low confidence is Other."""
    notes, out, seen = [], {}, {}
    items = list((response or {}).get("pages") or [])
    # The compact form: {"stages": {stage: [ids]}, "medium": [ids], "low": [ids]}.
    conf_of = {}
    for level in ("medium", "low"):
        for pid in (response or {}).get(level) or []:
            try:
                pid = int(pid)
            except (TypeError, ValueError):
                continue
            conf_of[pid] = "low" if level == "low" or conf_of.get(pid) == "low" else level
    for stage, members in ((response or {}).get("stages") or {}).items():
        for pid in members if isinstance(members, list) else []:
            try:
                items.append({"id": int(pid), "stage": stage, "confidence": conf_of.get(int(pid), "high")})
            except (TypeError, ValueError):
                continue
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            pid = int(item.get("id"))
        except (TypeError, ValueError):
            continue
        if pid not in ids:
            continue
        stage = _norm_stage(item.get("stage"))
        conf = str(item.get("confidence") or "low").strip().lower()
        conf = conf if conf in ("high", "medium", "low") else "low"
        if pid in seen and seen[pid] != (stage, conf):
            stage, conf = "other", "low"
            notes.append(f"page {pid} was given two stages")
        seen[pid] = (stage, conf)
    for pid in ids:
        stage, conf = seen.get(pid, (None, "low"))
        if pid not in seen:
            notes.append(f"page {pid} came back unassigned")
        if stage is None or conf == "low":
            stage = "other"
        if stage == "entry":
            stage = "explore" if conf != "low" else "other"   # only the homepage is Entry
        out[pid] = (stage, conf)
    return out, notes


# ---------------------------------------------------------------------------
# Counting (code only)
# ---------------------------------------------------------------------------
def stage_rollup(rows, stage_of, labels, top_n=3, top_pages=10):
    """{"stages": [{"stage", "name", "label", "visits", "share", "pages":
    [{"label", "visits"}]}], "top_pages": [{"label", "visits", "stage",
    "stage_label"}], "total", "evaluate_act_share", "other_share"} from
    `rows` (page_rows) and {row key: stage}. Raises ValueError when a page
    is unassigned or the totals don't reconcile -- a report never ships
    numbers that don't add up."""
    total = sum(r["visitors"] for r in rows)
    missing = [r["key"] for r in rows if stage_of.get(r["key"]) not in STAGES]
    if missing:
        raise ValueError(f"{len(missing)} page(s) have no stage")
    by_stage = {s: [] for s in STAGES}
    for r in rows:
        by_stage[stage_of[r["key"]]].append(r)
    stages = []
    for s in STAGES:
        members = sorted(by_stage[s], key=lambda r: -r["visitors"])
        visits = sum(r["visitors"] for r in members)
        stages.append({"stage": s, "name": STAGE_NAMES[s], "label": labels.get(s) or DEFAULT_LABELS[s],
                       "visits": visits, "share": (visits / total) if total else 0.0,
                       "page_count": len(members),
                       "pages": [{"label": r["label"], "visits": r["visitors"], "key": r["key"]}
                                 for r in members[:top_n]]})
    if sum(st["visits"] for st in stages) != total or sum(st["page_count"] for st in stages) != len(rows):
        raise ValueError("stage totals don't add up to the page total")
    label_of = {st["stage"]: st["label"] for st in stages}
    top = [{"label": r["label"], "visits": r["visitors"], "key": r["key"],
            "stage": stage_of[r["key"]], "stage_label": label_of[stage_of[r["key"]]]}
           for r in sorted(rows, key=lambda r: -r["visitors"])[:top_pages]]
    share = {st["stage"]: st["share"] for st in stages}
    return {"stages": stages, "top_pages": top, "total": total,
            "evaluate_act_visits": sum(st["visits"] for st in stages if st["stage"] in ("evaluate", "act")),
            "evaluate_act_share": share["evaluate"] + share["act"],
            "other_share": share["other"]}


# ---------------------------------------------------------------------------
# The whole run
# ---------------------------------------------------------------------------
def _default_call(prompt, label, usage_out, max_tokens):
    from claude_client import _call_claude_json   # pulls in Streamlit; only when really calling
    # Temperature 0: the same site classifies the same way run to run.
    return _call_claude_json(prompt, label=label, attempts=2, usage_out=usage_out,
                             max_tokens=max_tokens, temperature=0)


def classify_site(rows, site=None, vertical=None, goals=(), landing_keys=(), creatives=(),
                  saved_map=None, call=None, fetch=fetch_page_title, coverage=COVERAGE,
                  cap=MAX_PAGES, review_top=REVIEW_TOP, other_note_share=OTHER_NOTE_SHARE,
                  site_words=(), min_pages=MIN_PAGES):
    """Every page in `rows` (report_assembly.page_rows) given a stage.

    Returns {"stage_of": {row key: stage}, "map": the map to save,
    "rollup": stage_rollup(...), "labels", "vertical", "usage": [token
    records], "seconds", "calls", "notes": [internal notes], "fetched",
    "low_confidence"}.

    `call(prompt, label, usage_out, max_tokens) -> (dict|None, error)` is
    the Claude call (tests pass a stub); `fetch(url) -> {"title","h1"}|None`
    reads an opaque page's title. A failed first call leaves every
    unclassified page Other and says so -- the report never stops."""
    started = time.monotonic()
    call = call or _default_call
    saved = saved_map if isinstance(saved_map, dict) else {}
    known = dict(saved.get("pages") or {})
    labels = dict(DEFAULT_LABELS)
    labels.update({k: v for k, v in (saved.get("labels") or {}).items() if k in STAGES and v})
    rep_labels = set(saved.get("rep_labels") or [])
    usage, notes, calls = [], [], 0
    by_key = {r["key"]: r for r in rows}

    # The homepage is Entry by rule.
    for r in rows:
        if r["key"][1] == "" and known.get(page_id(r["key"]), {}).get("source") != "rep":
            known[page_id(r["key"])] = {"stage": "entry", "confidence": "high", "source": "homepage"}

    landing_set = set(landing_keys or ())
    chosen = pages_to_classify(rows, coverage, cap, must=landing_set, floor=min_pages)
    dealer = dealer_site(rows, saved.get("vertical"), vertical, saved.get("vertical_guess"))
    todo = [r for r in chosen
            if known.get(page_id(r["key"]), {}).get("source") not in CLASSIFIED_SOURCES
            and not (dealer and dealer_stage(r, goals)[0])]

    # Opaque URLs: read the page title first (in parallel, capped).
    fetched, failed_fetch = {}, set()
    # ... and a page whose address reads as no words (report_assembly marks
    # it "slug"), so its title can name it on the slides.
    opaque = [r for r in todo if is_opaque_path(r["key"][1]) or r.get("slug")][:MAX_TITLE_FETCHES]
    if opaque and fetch:
        # The whole step is bounded: a site that drips its HTML slowly can
        # hold one GET far past its socket timeout. Unfinished = failed.
        pool = ThreadPoolExecutor(max_workers=8)
        futures = {pool.submit(fetch, r["url"]): r for r in opaque}
        done, _pending = wait(futures, timeout=TITLE_STEP_TIMEOUT)
        pool.shutdown(wait=False, cancel_futures=True)
        for future, r in futures.items():
            got = future.result() if future in done and not future.exception() else None
            if got and (got.get("title") or got.get("h1")):
                fetched[r["key"]] = clean_title(got.get("title"), site_words) \
                    or clean_title(got.get("h1"), site_words)
            else:
                failed_fetch.add(r["key"])

    low_confidence = []
    first_ids = {}
    failed = False
    if todo:
        multi_host = len({r["key"][0] for r in rows}) > 1
        pages = []
        for i, r in enumerate(todo, 1):
            first_ids[i] = r["key"]
            path = r["key"][1] or "/"
            pages.append({"id": i, "path": (f"{r['key'][0]}{path}" if multi_host else path),
                          "visits": r["visitors"], "title": fetched.get(r["key"]),
                          "opaque": is_opaque_path(r["key"][1]) or bool(r.get("slug")),
                          "landing": r["key"] in landing_set})
        landing_paths = [by_key[k]["key"][1] or "/" for k in landing_keys if k in by_key]
        response, error = call(build_classify_prompt(pages, site, vertical, goals, landing_paths,
                                                     creatives), "page_stages", usage, 8000)
        calls += 1
        if response is None:
            failed = True
            notes.append(f"Page classification call failed ({error}); "
                         f"{len(todo)} page(s) left in Other.")
            assigned = {i: ("other", "low") for i in first_ids}
        else:
            assigned, check_notes = validate_assignments(response, set(first_ids))
            notes += [f"Classifier: {n}" for n in check_notes]
            for k, v in ((response or {}).get("labels") or {}).items():
                stage = _norm_stage(k)
                if stage in ("explore", "evaluate", "act", "existing") and str(v or "").strip() \
                        and stage not in rep_labels:
                    labels[stage] = label_case(str(v).strip()[:40])
            if response.get("vertical"):
                saved = {**saved, "vertical_guess": str(response["vertical"]).strip()[:40]}
        for i, key in first_ids.items():
            stage, conf = assigned[i]
            if key in failed_fetch and conf != "low":
                conf = "low"          # an opaque page whose title couldn't be read: never a guess
                stage = "other"
            if conf == "low":
                low_confidence.append(key)
            known[page_id(key)] = {"stage": stage, "confidence": conf, "source": "model",
                                   **({"title": fetched[key]} if key in fetched else {})}

        # Second pass over the top pages that were just classified.
        # Landing pages aren't reviewed: the campaign's own page is never
        # demoted to Other on a doubt (a bank's two offer pages were 69% of visits).
        review = [r for r in sorted(todo, key=lambda r: -r["visitors"])
                  if known[page_id(r["key"])]["stage"] != "other"
                  and r["key"] not in landing_set][:review_top]
        if review and response is not None:
            ids = {}
            items = []
            for j, r in enumerate(review, 1):
                ids[j] = r["key"]
                items.append({"id": j, "path": r["key"][1] or "/", "title": fetched.get(r["key"]),
                              "stage": known[page_id(r["key"])]["stage"]})
            verdict, error = call(build_review_prompt(items, site, goals), "page_stages_review",
                                  usage, 2000)
            calls += 1
            if verdict is None:
                notes.append(f"Page classification review call failed ({error}); first pass kept.")
            else:
                for item in verdict.get("disagree") or []:
                    try:
                        key = ids.get(int((item or {}).get("id")))
                    except (TypeError, ValueError):
                        key = None
                    if key is None:
                        continue
                    entry = known[page_id(key)]
                    # The review names the stage that fits; Other only when
                    # it says none does (or names no real stage).
                    suggested = _norm_stage((item or {}).get("stage"))
                    if suggested == "entry":
                        suggested = "other" if key[1] else "entry"
                    if suggested != entry["stage"]:
                        known[page_id(key)] = {**entry, "stage": suggested or "other",
                                               "source": "review", "first_stage": entry["stage"]}

    # Every page gets a stage: its own, its nearest classified parent's, the
    # stage its URL prefix's classified pages share, or Other.
    stage_of, inherited, by_prefix = {}, 0, 0
    prefix_index = prefix_stage_index(known)
    dealer = dealer or is_dealer(saved.get("vertical_guess"))
    store_pages = []
    for r in rows:
        entry = known.get(page_id(r["key"]))
        if dealer and r["key"][1] and not (entry and entry.get("source") == "rep"):
            rule, why = dealer_stage(r, goals)
            if rule:
                stage_of[r["key"]] = rule
                if why == "store":
                    store_pages.append(page_id(r["key"]))
                continue
        # A low-confidence page isn't a guess either way: it takes what its
        # confidently classified parent or prefix siblings agree on, else
        # Other (a dealer's vehicle pages came back "low" in bulk on one run).
        unsure = entry and entry.get("source") == "model" and entry.get("confidence") == "low"
        if entry and entry.get("source") in CLASSIFIED_SOURCES and not unsure:
            stage_of[r["key"]] = entry["stage"]
            continue
        parent = inherit_stage(r["key"], known)
        if not parent:
            parent = inherit_prefix(r["key"], prefix_index)
            by_prefix += bool(parent)
        stage_of[r["key"]] = parent or "other"
        inherited += bool(parent)

    if dealer:
        # A page the Analyst files under "Other" is Act (a contact or
        # directions page the classifier found) or stays Other, so every
        # Analyst category sits wholly in one stage and the slide's
        # category rows add up to the stage figures.
        for r in rows:
            entry = known.get(page_id(r["key"])) or {}
            if r["key"][1] and entry.get("source") != "rep" and stage_of[r["key"]] != "act" \
                    and not dealer_stage(r, goals)[0]:
                stage_of[r["key"]] = "other"

    if dealer:
        # Two or more store pages: a group site's store locations.
        dealer_labels = {**DEALER_LABELS, **({"act": STORE_ACT_LABEL} if len(store_pages) >= 2 else {})}
        labels.update({k: v for k, v in dealer_labels.items() if k not in rep_labels})
    rollup = stage_rollup(rows, stage_of, labels)
    if rollup["other_share"] > other_note_share:
        notes.append(f"{rollup['other_share']:.0%} of page visits are in Other (over "
                     f"{other_note_share:.0%}) -- check the Page groups panel.")
    new_map = {"version": MAP_VERSION, "site": site, "labels": labels,
               "rep_labels": sorted(rep_labels),
               "vertical": saved.get("vertical") or vertical,
               "vertical_guess": saved.get("vertical_guess"),
               "pages": {pid: e for pid, e in known.items()
                         if e.get("source") in CLASSIFIED_SOURCES}}
    return {"stage_of": stage_of, "map": new_map, "rollup": rollup, "labels": labels,
            "vertical": new_map["vertical"] or new_map["vertical_guess"], "usage": usage,
            "seconds": round(time.monotonic() - started, 2), "calls": calls, "notes": notes,
            "fetched": {page_id(k): v for k, v in fetched.items()},
            "failed_fetch": [page_id(k) for k in failed_fetch],
            "low_confidence": [page_id(k) for k in low_confidence],
            "classified": len(todo), "inherited": inherited, "inherited_by_prefix": by_prefix,
            "dealer": dealer, "store_pages": store_pages,
            # The first call failed: the caller keeps its old page groups
            # rather than ship a report with every new page in Other.
            "failed": failed}


# ---------------------------------------------------------------------------
# Rep corrections (the "Page groups" panel)
# ---------------------------------------------------------------------------
def apply_corrections(stage_map, moves=None, labels=None, vertical=None):
    """The saved map with the rep's changes: `moves` {page_id: stage},
    `labels` {stage: label}, `vertical`. A rep's choice is source "rep" and
    is never overwritten by a later classification."""
    out = json.loads(json.dumps(stage_map or {}))
    pages = out.setdefault("pages", {})
    for pid, stage in (moves or {}).items():
        stage = _norm_stage(stage)
        if stage:
            pages[pid] = {**pages.get(pid, {}), "stage": stage, "confidence": "high", "source": "rep"}
    rep_labels = set(out.get("rep_labels") or [])
    for stage, label in (labels or {}).items():
        stage = _norm_stage(stage)
        if stage and str(label or "").strip():
            out.setdefault("labels", {})[stage] = str(label).strip()[:40]
            rep_labels.add(stage)
    out["rep_labels"] = sorted(rep_labels)
    if vertical:
        out["vertical"] = vertical
    return out


def usage_cost(usage, input_per_mtok=3.0, output_per_mtok=15.0):
    """(input tokens, output tokens, dollars) over a run's usage records, at
    the drafting model's list price per million tokens."""
    tin = sum(int(u.get("input_tokens") or 0) for u in usage or [])
    tout = sum(int(u.get("output_tokens") or 0) for u in usage or [])
    return tin, tout, round(tin / 1e6 * input_per_mtok + tout / 1e6 * output_per_mtok, 4)
