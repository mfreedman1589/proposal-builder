"""Rebuild the wrap-up bank report from its real exports (local only:
client data, in the gitignored tests/fixtures/wrap_bank/).

    python tests/regen_wrap_bank_report.py              # replay the cached draft
    python tests/regen_wrap_bank_report.py --live       # draft afresh (Claude calls)
    python tests/regen_wrap_bank_report.py --render     # also render PNGs over COM
    python tests/regen_wrap_bank_report.py --no-groups  # without the IO's ZIP groups

Mirrors the Attribution reports page's Generate block for a wrap-up with an
OTT retargeting export: the parse, page stages (the stage map is cached beside
the fixtures after the first --live run), build_facts_payload, the draft,
apply_attr_draft, build_report_deck and the one-sheet. Not a test --
tests/test_wrapup_real.py asserts on what this builds. Output goes under
deck_render.render_root()/wrap_bank, outside the repo: it holds client data.
"""
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)
os.environ.setdefault("PROPOSAL_BUILDER_TODAY", "2026-11-30")

FIXTURES = REPO / "tests" / "fixtures" / "wrap_bank"
TEMPLATE = REPO / "REPORT_MASTER_v0_19.pptx"
GOALS = []          # the rep's run left goals blank (the recap's goals were drafted)
REPORT_TYPE = "wrap"
AUDIENCE_NAMES = {"FIN Banking Intenders": "Banking Intenders",
                  "DEMO Career Business Owners Executives Small": "SMB Business Owners & Executives"}


def present():
    return all((FIXTURES / n).exists()
               for n in ("attribution.xlsx", "delivery.xlsx", "retargeting.xlsx"))


def parsed(groups=True):
    """(attribution, delivery, ott, zip_groups) as the page has them after upload."""
    import app
    import attribution_import as ai
    import report_assembly as ra

    app.install_market_lookup()
    attribution = ai.parse_attribution_export(str(FIXTURES / "attribution.xlsx"))
    delivery = ai.parse_delivery_export(str(FIXTURES / "delivery.xlsx"))
    ott = ai.parse_ott_retargeting_export(str(FIXTURES / "retargeting.xlsx"))
    attribution = ra.merge_spanish_audience(attribution, delivery)
    zip_groups = None
    if groups and (FIXTURES / "io.pdf").exists():
        import zip_groups as zg
        zip_groups = zg.parse_zip_groups(str(FIXTURES / "io.pdf"))
    return attribution, delivery, ott, zip_groups


def stage_map(attribution, live=False):
    import page_stages as ps
    import report_assembly as ra

    path = FIXTURES / "stage_map.json"
    saved = json.loads(path.read_text()) if path.exists() else None
    if saved is None and not live:
        return attribution
    rows = ra.page_rows(attribution)
    site = ps.site_domain(list((attribution.by_url or {}).items()))
    landing = ra.landing_pages_for(attribution)
    landing_keys = [r["key"] for r in rows
                    if any(ra.landing_page_matches(r["url"], lp["pattern"]) for lp in landing)]
    client = attribution.client_name or ""
    result = ps.classify_site(rows, site=site, vertical="banking", goals=GOALS,
                              landing_keys=landing_keys,
                              creatives=ra._creative_names_of(attribution)[:12],
                              saved_map=saved, site_words=[site.split(".")[0]] + client.split()[:2])
    path.write_text(json.dumps(result["map"], indent=1))
    return ra.with_page_stages(attribution, ra.page_stages_payload(result))


def build(live=False, groups=True, out_dir=None):
    """(deck path, summary path, facts, draft, review lines)."""
    import app
    import deck_render
    import report_assembly as ra

    attribution, delivery, ott, zip_groups = parsed(groups)
    attribution = stage_map(attribution, live=live)
    # The names the rep gave the two audiences in setup.
    attribution = ra.with_audience_names(attribution, AUDIENCE_NAMES)
    client = attribution.client_name or ""
    vertical = app.report_vertical_hint(client, " ".join(GOALS)) or "banking"
    creative_names = ra.creative_names_for(attribution, delivery, client)
    extra = {}
    if zip_groups is not None:
        extra["zip_group_map"] = zip_groups
    facts = ra.build_facts_payload(
        attribution, delivery, goals=GOALS, notes="", ott=ott, vertical=vertical,
        creative_names=creative_names, client_name=client,
        report_type=REPORT_TYPE, **extra,
        within_flight_trend=ra.within_flight_trend_facts(
            attribution, flagged_window=(app.PIXEL_ISSUE_WINDOW_START, app.PIXEL_ISSUE_WINDOW_END)))
    draft_path = FIXTURES / ("draft.json" if groups else "draft_no_groups.json")
    if live:
        draft, error = app.call_claude_attr_draft(facts, attribution=attribution,
                                                  client_name=client)
        if error:
            raise SystemExit(f"draft failed: {error}")
        draft_path.write_text(json.dumps(draft, indent=1))
    else:
        draft = json.loads(draft_path.read_text()) if draft_path.exists() else None
    kwargs, review = ({}, [])
    if draft is not None:
        # Generate's drafts have been through the draft rules; a cached one may predate them.
        draft = app._enforce_draft_rules(draft, facts, attribution)
        kwargs, review = app.apply_attr_draft(draft, facts, attribution=attribution,
                                              client_name=client)
    whats_next = app.report_whats_next(draft, facts, typed=[])
    out_dir = Path(out_dir or (Path(deck_render.render_root()) / "wrap_bank" / "after"))
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "report.pptx"
    _, warnings = ra.build_report_deck(
        str(TEMPLATE), attribution, delivery, str(out), client_name=client,
        goals_bullets=GOALS, whats_next_bullets=whats_next["items"], ott=ott,
        vertical=vertical, goal_keywords=ra.extract_goal_keywords(GOALS, ""),
        goal_notes="", report_type=REPORT_TYPE, **extra, **kwargs)
    summary = out_dir / "summary.pptx"
    ra.build_summary_slide(str(TEMPLATE), str(summary), attribution=attribution, delivery=delivery,
                           client_name=client, threads=(draft or {}).get("threads"),
                           accepted_optimizations=[], goals=GOALS, vertical=vertical, ott=ott,
                           report_type=REPORT_TYPE)
    return out, summary, facts, draft, list(review) + whats_next["notes"] + list(warnings or [])


def main():
    if not present():
        print("SKIP -- the wrap-up bank fixtures aren't present")
        return
    out, summary, _facts, _draft, review = build(live="--live" in sys.argv,
                                                 groups="--no-groups" not in sys.argv)
    print(out)
    for item in review:
        print("  review:", str(item)[:220])
    if "--render" in sys.argv:
        import deck_render
        print(deck_render.render_deck(str(out), str(out.parent / "png")))
        print(deck_render.render_deck(str(summary), str(out.parent / "png_summary")))


if __name__ == "__main__":
    main()
