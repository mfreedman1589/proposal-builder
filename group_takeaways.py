"""Store takeaways for a group report: ONE model call for the whole group.

Code computes every fact (group_story.store_facts). The model is handed each
store's facts and returns one or two sentences per store; each comes back
through the report's number checker against that store's own facts and
through the wording rules below, and a store whose sentence fails either
gets the code-built sentence (group_story.store_takeaway) instead. A rep can
edit any takeaway before Generate and never has to.

A takeaway leads with the viewed vehicles that have since sold and the top
models sold, then gives one site-response fact. It never sets a store's
campaigns against each other: the "Your campaigns" table carries that, so
the per-campaign figures are not in the facts the model reads.

Pure apart from the two callables the caller passes in: `call_json(prompt)
-> (dict, error)` (claude_client._call_claude_json) and `number_check(
[(label, text)], facts) -> violations` (the report's own checker).
"""
import json
import re

import group_story as gs

MAX_WORDS = 60
ABOVE_MEDIAN = 1.15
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
    (r"\b(?:both|two|either|each|other|second|first) campaigns?\b|\bcampaigns\b"
     r"|\b(?:spanish|english)(?:-language)?\b",
     "compares the store's campaigns"),
)


def payload(facts):
    """A store's facts as the model reads them (and as the number checker
    traces them): display strings beside the raw counts."""
    v = facts.get("vehicles") or {}
    # A store is set against the group median only when it is clearly above
    # it (the code-built sentence's own rule); otherwise its site-response
    # fact is the households that visited.
    above = facts["rate_multiple"] is not None and facts["rate_multiple"] >= ABOVE_MEDIAN
    out = {
        "store": facts["name"], "market": facts["market"],
        "impressions": facts["impressions"],
        "households_that_visited_the_site": facts["visitors"],
        "attributed_rate": gs._pct(facts["rate"]) if facts["rate"] is not None else None,
        "group_median_attributed_rate": (gs._pct(facts["median_rate"])
                                         if facts["median_rate"] and above else None),
        "attributed_rate_vs_median": f"{facts['rate_multiple']:.1f}x" if above else None,
        "most_viewed_models": [{"model": m["model"], "page_views": m["views"]}
                               for m in facts["viewed_models"]],
        "page_types": [{"page_type": r["label"], "page_views": r["views"],
                        "share_of_page_views": f"{r['share'] * 100:.0f}%"}
                       for r in facts["page_rows"]],
    }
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
    if facts.get("standing"):
        out["standing_in_group"] = facts["standing"]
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
        "- Lead with the vehicles: how many of the vehicles the audience viewed have since "
        "sold, as N of M (\"118 of the 380 vehicles your audience viewed have since sold\"), "
        "and the top two or three models sold with their counts.\n"
        "- Then give ONE site-response fact: the attributed rate against the group median "
        "when the store's facts include that comparison, otherwise the households that "
        "visited the site.\n"
        "- A store with no vehicle figures leads with its most-viewed models instead.\n"
        "- Write about the store as a whole. The page table lists its campaigns.\n"
        "- Describe sold vehicles as vehicles the audience viewed that have since sold. They "
        "show inventory that moved after the audience viewed it.\n"
        "- Say \"viewed\" for what the audience did with a vehicle, and \"have since sold\" for "
        "what happened to it (\"9 of the Ram 1500s your audience viewed have since sold\").\n"
        "- The attributed rate is the share of ads followed by a site visit. Write it that "
        "way: \"7.54% of your ads were followed by a site visit, 2.2x the group median\".\n"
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
