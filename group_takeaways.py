"""Store takeaways for a group report: ONE model call for the whole group.

Code computes every fact (group_story.store_facts). The model is handed each
store's facts and returns one or two sentences per store; each comes back
through the report's number checker against that store's own facts and
through the wording rules below, and a store whose sentence fails either
gets the code-built sentence (group_story.store_takeaway) instead. A rep can
edit any takeaway before Generate and never has to.

A takeaway opens on the fact its store stands highest on against the other
stores (sold vehicles, top models sold, the new/used mix, service page views
or households; no kind opens more than six), then gives one more fact
(group_story.plan_takeaways / takeaway_second). Its site-response fact
follows group_story.takeaway_response: none for a store the review list
flags for a pixel or landing check, a multiple of the median only from 1.2x
to 3x, rank wording only for the first-ranked store. It never sets a store's
campaigns against each other: the "Your campaigns" table carries that, so
the per-campaign figures are not in the facts the model reads.

Pure apart from the two callables the caller passes in: `call_json(prompt)
-> (dict, error)` (claude_client._call_claude_json) and `number_check(
[(label, text)], facts) -> violations` (the report's own checker).
"""
import json
import re

import group_story as gs
import vehicle_models

MAX_WORDS = 60
MAX_SENTENCES = 2

# Wording a store takeaway never uses (the report's standing rules).
_BANNED = (
    (r"\bshopp(?:ed|ing)\b", "says \"shopped\""),
    (r"\b(?:credit(?:ed)?|drove|generated|produced|resulted in|because of|thanks to)\b",
     "credits sales to the campaign"),
    (r"\bmissed\b", "a missed-opportunity line"),
    (r"\b(?:pacing|paced|under-?deliver\w*|over-?deliver\w*)\b", "pacing commentary"),
    (r"\b(?:daypart\w*|publisher\w*|prime ?time|overnight)\b", "a daypart or publisher line"),
    (r"\bzip\b", "a ZIP line"),
    (r"\b(?:should|recommend\w*|consider|shift|increase|decrease)\b", "a recommendation"),
    (r"\b(?:faster|quicker)\b", "a speed claim"),
    (r"\b(?:lead form|form fill|conversion)s?\b|\bconvert\w*\b", "an online-conversion line"),
    (r"\bsales?\b", "says \"sales\""),
    (r"\bvisits? per\b|\btimes each\b", "a visit-count claim"),
    (r"—", "an em dash"),
    (r"\bserved\b", "says \"served an ad\""),
    (r"\b(?:most|best|top)[- ]s(?:old|elling)\b|\bbest[- ]?sellers?\b",
     "reads like the dealer's best sellers"),
    (r"\b(?:both|two|either|each|other|second|first) campaigns?\b|\bcampaigns\b"
     r"|\b(?:spanish|english)(?:-language)?\b",
     "compares the store's campaigns"),
)


_OPEN_WITH = {
    "sold": "how many of the vehicles the audience viewed have since sold, as N of M, with the "
            "top models sold and their counts",
    "top_models": "the top two or three models sold, with their counts",
    "new_used": "the share of the used vehicles viewed that have since sold, beside the share "
                "of the new",
    "service": "the page views on service pages, out of all page views on the site",
    "households": "how the site responded to the ads: the attributed rate against the group "
                  "median when the store's facts carry one, otherwise the households that "
                  "visited the site",
    "viewed_models": "the most-viewed models",
}
_THEN = {
    "sold": "how many of the vehicles the audience viewed have since sold, as N of M",
    "multiple": "the attributed rate against the group median",
    "rank": "that the store's ads drew the strongest response in the group",
    "households": "the households that visited the site",
    "viewed": "the most-viewed models",
    "new_used": "the share of the used vehicles viewed that have since sold, beside the share "
                "of the new",
    "service": "the page views on service pages, out of all page views on the site",
}


def payload(facts):
    """A store's facts as the model reads them (and as the number checker
    traces them): display strings beside the raw counts. Only the response
    fact the store may state is here (group_story.takeaway_response): a
    store the review list flags has none."""
    v = facts.get("vehicles") or {}
    lead = gs.takeaway_lead(facts)
    second = gs.takeaway_second(facts)
    response = gs.takeaway_response(facts)
    kinds = {lead, second[0] if second else None}
    if lead == "households" and response:
        kinds.add(response[0])          # set against the median when the store may be
    out = {
        "store": facts["name"], "market": facts["market"],
        "open_with": _OPEN_WITH[lead],
        "then": _THEN[second[0]] if second else None,
        "impressions": facts["impressions"],
        "most_viewed_models": [{"model": m["model"], "page_views": m["views"]}
                               for m in facts["viewed_models"]],
        "page_types": [{"page_type": r["label"], "page_views": r["views"],
                        "share_of_page_views": f"{r['share'] * 100:.0f}%"}
                       for r in facts["page_rows"]],
    }
    if "households" in kinds:
        out["households_that_visited_the_site"] = facts["visitors"]
    if "multiple" in kinds:
        out["attributed_rate"] = gs._pct(facts["rate"])
        out["group_median_attributed_rate"] = gs._pct(facts["median_rate"])
        out["attributed_rate_vs_median"] = f"{facts['rate_multiple']:.1f}x"
    if "rank" in kinds:
        out["response_standing"] = "the strongest response in the group"
    if "service" in kinds:
        out["service_page_views"] = facts["service_views"]
        out["all_page_views"] = facts["total_views"]
    if v:
        out["vehicles_viewed"] = v["viewed"]
        out["viewed_vehicles_since_sold"] = v["sold"]
        for kind in ("new", "used"):
            if v.get(f"{kind}_viewed"):
                out[f"{kind}_vehicles_viewed"] = v[f"{kind}_viewed"]
                out[f"{kind}_vehicles_viewed_that_have_since_sold"] = v[f"{kind}_sold"]
                out[f"share_of_viewed_{kind}_vehicles_that_have_since_sold"] = (
                    f"{v[f'{kind}_sold'] / v[f'{kind}_viewed'] * 100:.0f}%")
        if v["viewed"]:
            out["share_of_all_viewed_vehicles_sold"] = f"{v['sold'] / v['viewed'] * 100:.0f}%"
        out["top_models_sold"] = [{"model": m["model"], "viewed": m["viewed"], "sold": m["sold"]}
                                  for m in facts["sold_models"]]
    rt = facts.get("retargeting")
    if rt:
        out["video_retargeting"] = {"impressions": rt["impressions"], "clicks": rt["clicks"],
                                    "start": gs._date(rt["start"])}
    return {k: val for k, val in out.items() if val not in (None, [], "")}


def build_prompt(group_name, period, facts_by_store):
    stores = {sid: payload(f) for sid, f in facts_by_store.items()}
    return (
        f"You are writing the store pages of a monthly streaming TV report for {group_name}, "
        f"a group of auto dealerships ({period}). Each store's page is sent to that store's "
        f"dealer on its own.\n\n"
        "For EACH store below, write a takeaway of one or two sentences, addressed to the "
        "dealer (\"your audience\", \"your site\"), from that store's facts alone.\n\n"
        "How to write it:\n"
        "- The first sentence states the fact named in the store's \"open_with\", and begins "
        "with it. Stores open on different facts on purpose.\n"
        "- The second sentence states the one fact named in the store's \"then\". A store "
        "with no \"then\" gets one sentence.\n"
        "- Vehicles sold are written as N of M (\"118 of the 380 vehicles your audience viewed "
        "have since sold\"), and models with their counts (\"led by 19 F-150s and 9 "
        "Mustangs\").\n"
        "- Models that have since sold are written as \"led the models your audience viewed "
        "that have since sold\" or \"led by 19 F-150s\": they are models the audience "
        "viewed.\n"
        "- A household's visit is written \"after seeing an ad\".\n"
        "- A model named in the first sentence is left out of the second.\n"
        "- Write about the store as a whole.\n"
        "- Describe sold vehicles as vehicles the audience viewed that have since sold. They "
        "show inventory that moved after the audience viewed it.\n"
        "- Say \"viewed\" for what the audience did with a vehicle, and \"have since sold\" for "
        "what happened to it (\"9 of the Ram 1500s your audience viewed have since sold\").\n"
        "- The attributed rate is the share of ads followed by a site visit. When \"then\" names "
        "it, write it this way: \"2.94% of your ads were followed by a site visit, 2.2x the "
        "group median\".\n"
        "- How the site responded to the ads is stated only through the fact \"open_with\" or "
        "\"then\" names.\n"
        "- Use only figures that appear in the store's facts, written exactly as given. Quote "
        "at most four figures. State figures as they are; leave sums, differences and ratios "
        "to the facts.\n"
        "- Plain statements in the past tense about this month. Leave next steps, advice, "
        "delivery timing, ZIP codes, time of day and publishers to other pages.\n"
        "- Plain punctuation: commas, periods, parentheses and colons.\n"
        f"- At most {MAX_WORDS} words per store.\n\n"
        "Return JSON only, in this shape, with every store id present:\n"
        "{\"takeaways\": {\"<store id>\": \"<one or two sentences>\"}}\n\n"
        "STORES:\n" + json.dumps(stores, indent=1, default=str))


_RESPONSE_WORDS = (r"\bhouseholds?\b|followed by a site visit|\battributed\b|\bmedian\b"
                   r"|\bresponse\b|\bvisitors?\b|\d\s?x\b")
_RANK_WORDS = r"\bstrongest\b|\bhighest\b|\bbest response\b|\b(?:led|leads|first in) the group\b"
_MULTIPLE = r"(\d+(?:\.\d+)?)\s?x\b"


def _sentences(text):
    return [s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def opening_problem(text, facts):
    """Why a takeaway does not open on its store's lead fact ("" when it
    does). The lead facts differ across stores on purpose
    (group_story.plan_takeaways)."""
    lead = gs.takeaway_lead(facts)
    first = (_sentences(text) or [""])[0].lower()
    v = facts.get("vehicles") or {}
    sold_first = bool(re.match(r"\s*[\d,]+ of (?:the|your) ", first))
    if lead == "sold":
        ok = gs._int(v.get("sold", 0)) in first and gs._int(v.get("viewed", 0)) in first
    elif lead == "top_models":
        top = (facts.get("sold_models") or [{}])[0].get("model", "")
        ok = bool(top) and vehicle_models.short_model(top).lower() in first and not sold_first
    elif lead == "new_used":
        ok = bool(re.search(r"\bnew\b", first) and re.search(r"\bused\b", first))
    elif lead == "service":
        ok = "service" in first and not sold_first
    elif lead == "households":
        ok = ("households" in first or "site visit" in first) and not sold_first
    else:
        ok = True
    return "" if ok else f"does not open on the store's lead fact ({lead})"


def repeated_models(text, facts):
    """A model the first sentence names that the second names again, or ""."""
    parts = _sentences(text)
    if len(parts) < 2:
        return ""
    names = {vehicle_models.short_model(m["model"])
             for m in (facts.get("sold_models") or []) + (facts.get("viewed_models") or [])}
    first, rest = parts[0].lower(), " ".join(parts[1:]).lower()

    def named(name, blob):
        return re.search(rf"(?<![\w-]){re.escape(name.lower())}(?![\w-]*\d)", blob)

    for name in sorted(names, key=len, reverse=True):
        if name and named(name, first) and named(name, rest):
            return name
    return ""


def response_problems(text, facts):
    """Response wording a store's takeaway may not carry: any response
    figure for a store the review list flags; a multiple of the median
    outside 1.2x to 3x (or other than the store's own); rank wording for a
    store that is not first."""
    out = []
    response = gs.takeaway_response(facts)
    kind = response[0] if response else None
    if facts.get("flagged") and re.search(_RESPONSE_WORDS, text, re.I):
        out.append("a response figure for a store flagged on the review list")
    for match in re.finditer(_MULTIPLE, text, re.I):
        value = float(match.group(1))
        if kind != "multiple" or not gs.MULTIPLE_MIN <= value <= gs.MULTIPLE_MAX \
                or f"{value:.1f}" != f"{facts['rate_multiple']:.1f}":
            out.append("a multiple of the median the store may not state")
            break
    if kind != "multiple" and re.search(r"\bmedian\b", text, re.I) and not out:
        out.append("a comparison with the median the store may not state")
    if kind != "rank" and re.search(_RANK_WORDS, text, re.I):
        out.append("rank wording for a store that is not first")
    return out


def problems(text, facts, number_check=None):
    """Why a drafted takeaway cannot be used ([] when it can)."""
    text = (text or "").strip()
    out = []
    if not text:
        return ["empty"]
    if len(text.split()) > MAX_WORDS:
        out.append(f"over {MAX_WORDS} words")
    if len([s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]) > MAX_SENTENCES:
        out.append(f"more than {MAX_SENTENCES} sentences")
    for pattern, why in _BANNED:
        if re.search(pattern, text, re.I):
            out.append(why)
    out += response_problems(text, facts)
    repeated = repeated_models(text, facts)
    if repeated:
        out.append(f"the second sentence repeats a model from the first ({repeated})")
    opening = opening_problem(text, facts)
    if opening:
        out.append(opening)
    if number_check is not None:
        try:
            bad = number_check([("takeaway", text)], payload(facts))
        except Exception as exc:                                          # noqa: BLE001
            bad = [("takeaway", f"check failed: {exc!r}")]
        out += [f"figure not in the store's facts: {token}" for _field, token in bad]
    return out


def apply_draft(draft, facts_by_store, number_check=None):
    """({store_id: text}, {store_id: [why]}): each store's drafted takeaway
    when it passes, else its code-built sentence, with the reasons a drafted
    one was set aside."""
    drafted = (draft or {}).get("takeaways") if isinstance(draft, dict) else None
    drafted = drafted if isinstance(drafted, dict) else {}
    texts, rejected = {}, {}
    for sid, facts in facts_by_store.items():
        text = re.sub(r"\s+", " ", str(drafted.get(sid) or "")).strip()
        why = problems(text, facts, number_check)
        if why:
            texts[sid] = gs.store_takeaway(facts)
            if text:
                rejected[sid] = why
        else:
            texts[sid] = text
    return texts, rejected


def draft(group_name, period, facts_by_store, call_json=None, number_check=None):
    """One model call for every store. Returns (texts, rejected, error);
    with no `call_json`, or when the call fails, every store gets its
    code-built sentence."""
    if call_json is None or not facts_by_store:
        return {sid: gs.store_takeaway(f) for sid, f in facts_by_store.items()}, {}, None
    try:
        result, error = call_json(build_prompt(group_name, period, facts_by_store))
    except Exception as exc:                                              # noqa: BLE001
        result, error = None, repr(exc)
    texts, rejected = apply_draft(result, facts_by_store, number_check)
    return texts, rejected, error
