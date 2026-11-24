"""Build (and render) a report deck with page stages from a real export --
local only: client files, live calls.

    python tests/render_page_stages.py ATTRIBUTION.xlsx [--delivery D.xlsx]
        [--sports S.xlsx] [--goals "line; line"] [--name NAME] [--live-draft]
        [--render] [--reclassify]

Mirrors the Attribution reports page's Generate block with page stages on:
the classifier (page_stages.classify_site, two Claude calls), its result
attached (report_assembly.with_page_stages), build_facts_payload, the draft
(a live call with --live-draft; otherwise no draft, the plain computed
summary), apply_attr_draft, build_report_deck and the one-sheet. The
website's stage map is cached beside the output (the stand-in for
db.page_stage_maps), so a second run makes no classify call unless
--reclassify. Output goes under deck_render.render_root()/page_stages/NAME,
outside the repo: it holds client data. No client name lives in this file.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)
os.environ.setdefault("PROPOSAL_BUILDER_TODAY", "2026-11-24")

TEMPLATE = REPO / "REPORT_MASTER_v0_19.pptx"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("attribution")
    parser.add_argument("--delivery")
    parser.add_argument("--sports")
    parser.add_argument("--goals", default="")
    parser.add_argument("--name", default=None)
    parser.add_argument("--live-draft", action="store_true")
    parser.add_argument("--render", action="store_true")
    parser.add_argument("--reclassify", action="store_true")
    parser.add_argument("--host", default=None,
                        help="keep only this website's pages (a single store cut from a group "
                             "export), e.g. the host without www. and its TLD")
    args = parser.parse_args()

    import app
    import attribution_import as ai
    import deck_render
    import page_stages as ps
    import report_assembly as ra

    app.install_market_lookup()
    name = args.name or Path(args.attribution).stem.replace(" ", "_")
    out_dir = Path(deck_render.render_root()) / "page_stages" / name
    out_dir.mkdir(parents=True, exist_ok=True)

    attribution = ai.parse_attribution_export(args.attribution)
    delivery = ai.parse_delivery_export(args.delivery) if args.delivery else None
    sports = ai.parse_attribution_export(args.sports, slot="sports") if args.sports else None
    attribution = ra.merge_spanish_audience(attribution, delivery)
    if args.host:
        import copy
        attribution = copy.copy(attribution)
        attribution.by_url = {u: v for u, v in (attribution.by_url or {}).items()
                              if ra._page_key(u)[0] == args.host}
    client = attribution.client_name or ""
    goals = [g.strip() for g in args.goals.split(";") if g.strip()]
    vertical = app.report_vertical_hint(client, " ".join(goals)) or None
    creative_names = ra.creative_names_for(attribution, delivery, client)

    # --- the classifier, as start_page_stage_job runs it -------------------
    rows = ra.page_rows(attribution)
    site = ps.site_domain(list((attribution.by_url or {}).items()))
    map_path = out_dir / "stage_map.json"
    saved = None if args.reclassify or not map_path.exists() else json.loads(map_path.read_text())
    landing = ra.landing_pages_for(attribution)
    landing_keys = [r["key"] for r in rows
                    if any(ra.landing_page_matches(r["url"], lp["pattern"]) for lp in landing)]
    started = time.monotonic()
    result = ps.classify_site(rows, site=site, vertical=vertical, goals=goals,
                              landing_keys=landing_keys,
                              creatives=ra._creative_names_of(attribution)[:12],
                              saved_map=saved, site_words=[site.split(".")[0]] + client.split()[:2])
    map_path.write_text(json.dumps(result["map"], indent=1))
    tin, tout, dollars = ps.usage_cost(result["usage"])
    print(f"classify: {result['calls']} call(s), {tin} in / {tout} out, ${dollars:.4f}, "
          f"{time.monotonic() - started:.1f}s; Other {result['rollup']['other_share']:.1%}; "
          f"E+A {result['rollup']['evaluate_act_share']:.1%}")
    for note in result["notes"]:
        print("  note:", note)
    attribution = ra.with_page_stages(attribution, ra.page_stages_payload(result))
    stage_facts = ra.stage_facts(attribution)
    print(f"dealer: {result.get('dealer')}; store pages: {len(result.get('store_pages') or [])}")
    print("stages:", "; ".join(f"{s['name']} ({s['label']}) {s['visits']:,} {s['share']:.1%}"
                               for s in stage_facts["stages"] if s["visits"]))
    print("headline:", ra.stage_headline(stage_facts))
    for c in stage_facts.get("categories") or []:
        print(f"  {c['group']:<28} {c['visits']:>7,}  {c['visits'] / stage_facts['total']:6.1%}  "
              f"[{c['stage']}]  " + ", ".join(f"{p['label']} ({p['visits']})" for p in c["pages"]))

    # --- the facts, the draft and the deck ----------------------------------
    facts = ra.build_facts_payload(
        attribution, delivery, goals=goals, notes="", vertical=vertical,
        creative_names=creative_names, client_name=client,
        sports_attribution=sports, sports_label="Live Sports" if sports else None,
        within_flight_trend=ra.within_flight_trend_facts(
            attribution, flagged_window=(app.PIXEL_ISSUE_WINDOW_START, app.PIXEL_ISSUE_WINDOW_END)))
    draft, kwargs, review, whats_next = None, {}, [], ["Review the page stages with the client."]
    draft_path = out_dir / "draft.json"
    if args.live_draft:
        started = time.monotonic()
        draft, error = app.call_claude_attr_draft(facts, attribution=attribution, client_name=client)
        print(f"draft: {time.monotonic() - started:.1f}s" + (f" FAILED {error}" if error else ""))
        if draft:
            draft_path.write_text(json.dumps(draft, indent=1))
    elif draft_path.exists():
        draft = json.loads(draft_path.read_text())
    if draft:
        kwargs, review = app.apply_attr_draft(draft, facts, attribution=attribution,
                                              client_name=client)
        whats_next = [str(x).strip() for x in app.drafted_whats_next_bullets(draft)
                      if str(x).strip()] or whats_next
    (out_dir / "facts_page_stages.json").write_text(json.dumps(facts.get("page_stages"), indent=1))
    out = out_dir / "report.pptx"
    _, warnings = ra.build_report_deck(
        str(TEMPLATE), attribution, delivery, str(out), client_name=client,
        goals_bullets=goals or ["Drive visits to the website."], whats_next_bullets=whats_next,
        vertical=vertical, goal_keywords=ra.extract_goal_keywords(goals, ""),
        sports_attribution=sports, sports_label="Live Sports" if sports else None,
        goal_notes="", **kwargs)
    summary = out_dir / "summary.pptx"
    ra.build_summary_slide(str(TEMPLATE), str(summary), attribution=attribution, delivery=delivery,
                           client_name=client, threads=(draft or {}).get("threads"),
                           accepted_optimizations=[], goals=goals, vertical=vertical)
    print(out)
    for item in list(review) + list(warnings or []):
        print("  review:", str(item)[:200])
    if args.render:
        print(deck_render.render_deck(str(out), str(out_dir / "png")))
        print(deck_render.render_deck(str(summary), str(out_dir / "png_summary")))


if __name__ == "__main__":
    main()
