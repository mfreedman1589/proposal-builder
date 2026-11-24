"""Migration check for the page stage classifier (local only, live calls).

    python tests/compare_page_stages.py [--out DIR] [--no-fetch] [substring ...]

Runs the stage classifier (page_stages.py) beside the current page-group
sets (banking / education / site sections) on every real attribution export
it finds -- the gitignored files at the repo root and under tests/fixtures/
-- and writes, per export, the old groups' totals, the new stages' totals,
every top page whose bucket changed, the call cost and the time taken. No
client name or file name is written into this file; the output goes outside
the repo (default: the render root) because it holds client data.

Two Claude calls per export (the classifier and its review) at the drafting
model's price; opaque URLs are fetched for their page titles unless
--no-fetch.
"""
import argparse
import glob
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)
os.environ["PROPOSAL_BUILDER_TEST_MODE"] = "1"

import app  # noqa: E402
import attribution_import as ai  # noqa: E402
import page_stages as ps  # noqa: E402
import report_assembly as ra  # noqa: E402

# Old group key -> the stage it most nearly is, so a page "moved" only when
# it really changed meaning (not just its label).
OLD_TO_STAGE = {
    "homepage": "entry", "offer": "act",
    # banking
    "research": "explore", "research_personal": "explore", "research_business": "explore",
    "ready": "act", "confirmation": "act", "service": "existing",
    # education
    "programs": "explore", "admissions": "act", "paying": "evaluate", "visit": "act",
    "current": "existing",
    "other": "other",
}


def exports(filters):
    seen, out = set(), []
    for path in sorted(glob.glob("*.xlsx")) + sorted(glob.glob("tests/fixtures/*/*.xlsx")):
        if filters and not any(f.lower() in path.replace("\\", "/").lower() for f in filters):
            continue
        try:
            a = ai.parse_attribution_export(path)
        except Exception:                                               # noqa: BLE001
            continue
        if not a.by_url:
            continue
        sig = (round(sum(a.by_url.values())), len(a.by_url))
        if sig in seen:                       # the same export saved under two names
            continue
        seen.add(sig)
        out.append((path, a))
    return out


def old_groups(a, vertical):
    """({row key: old group key}, {old group label: visits}, set name)."""
    kp = ra.key_pages_facts(ra.with_vertical(a, vertical) if vertical else a)
    group_of_url = {}
    totals = {}
    for row in kp["rows"]:
        totals[row["group"]] = row["page_visits"]
        for page in row["pages"]:
            group_of_url[ra._page_key(page["url"])] = (row["key"], row["group"])
    return group_of_url, totals, kp.get("set") or ra.page_group_set(a, vertical)


def run_one(path, a, fetch=True, find=()):
    client = a.client_name or ""
    vertical = app.report_vertical_hint(client) or None
    rows = ra.page_rows(a)
    urls = list((a.by_url or {}).items())
    site = ps.site_domain(urls)
    creatives = [ra.plain_creative_name(c.label) for c in (a.by_creative or [])][:12]
    landing = ra.landing_pages_for(a)      # once: it scans every page
    landing_keys = [r["key"] for r in rows
                    if any(ra.landing_page_matches(r["url"], lp["pattern"]) for lp in landing)]
    result = ps.classify_site(rows, site=site, vertical=vertical, goals=[],
                              landing_keys=landing_keys, creatives=creatives,
                              fetch=ps.fetch_page_title if fetch else None,
                              site_words=[w for w in (site or "").split(".")[:1]] + client.split()[:2])
    group_of, old_totals, old_set = old_groups(a, vertical)
    total = sum(r["visitors"] for r in rows)
    moved = []
    for r in sorted(rows, key=lambda r: -r["visitors"])[:60]:
        old_key, old_label = group_of.get(r["key"], ("other", "Other (not a row)"))
        new = result["stage_of"][r["key"]]
        if OLD_TO_STAGE.get(old_key, "explore" if old_set == "sections" and old_key != "other" else "other") != new:
            moved.append({"page": r["label"], "path": r["key"][1] or "/", "visits": r["visitors"],
                          "old": old_label, "new": f"{ps.STAGE_NAMES[new]} ({result['labels'].get(new)})"})
    tin, tout, dollars = ps.usage_cost(result["usage"])
    return {
        "export": Path(path).name, "site": site, "vertical_hint": vertical,
        "vertical_guess": result["map"].get("vertical_guess"), "old_set": old_set,
        "page_total": total, "pages": len(rows), "classified": result["classified"],
        "inherited": result["inherited"], "inherited_by_prefix": result.get("inherited_by_prefix"),
        "found": [(r["key"][1], r["visitors"], result["stage_of"][r["key"]]) for r in rows
                  if find and any(all(w in r["key"][1].lower() for w in t.lower().split())
                                  for t in find)][:20],
        "fetched_titles": len(result["fetched"]),
        "failed_fetches": len(result["failed_fetch"]), "low_confidence": len(result["low_confidence"]),
        "review_moved_to_other": sum(1 for e in result["map"]["pages"].values()
                                     if e.get("source") == "review"),
        "old_totals": old_totals,
        "new_totals": {f"{s['name']}: {s['label']}": s["visits"] for s in result["rollup"]["stages"]},
        "evaluate_act_share": round(result["rollup"]["evaluate_act_share"], 4),
        "other_share": round(result["rollup"]["other_share"], 4),
        "top_pages": [(p["label"], p["visits"], p["stage_label"]) for p in result["rollup"]["top_pages"]],
        "moved_top60": moved, "notes": result["notes"],
        "tokens_in": tin, "tokens_out": tout, "cost_usd": dollars, "calls": result["calls"],
        "seconds": result["seconds"],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("filters", nargs="*")
    parser.add_argument("--out", default=None)
    parser.add_argument("--no-fetch", action="store_true")
    parser.add_argument("--find", action="append", default=[],
                        help="report the stage of pages whose path has all these words")
    parser.add_argument("--name", default="comparison.json")
    args = parser.parse_args()
    import deck_render
    out_dir = Path(args.out or (Path(deck_render.render_root()) / "page_stages_migration"))
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for path, a in exports(args.filters):
        print(f"... {Path(path).name}", flush=True)
        try:
            results.append(run_one(path, a, fetch=not args.no_fetch, find=args.find))
        except Exception as exc:                                        # noqa: BLE001
            results.append({"export": Path(path).name, "error": f"{type(exc).__name__}: {exc}"})
        r = results[-1]
        print(json.dumps({k: r.get(k) for k in ("site", "old_set", "evaluate_act_share",
                                                "other_share", "inherited_by_prefix", "cost_usd",
                                                "seconds", "found", "error")}))
    (out_dir / args.name).write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    print(f"\nWrote {out_dir / args.name}")


if __name__ == "__main__":
    main()
