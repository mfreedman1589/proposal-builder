"""Rebuild the community college report from its real exports (local only:
client data, in the gitignored tests/fixtures/college/).

    python tests/regen_college_report.py            # replay the logged draft
    python tests/regen_college_report.py --live     # draft afresh (one Claude call)
    python tests/regen_college_report.py --render   # also render PNGs over COM

Mirrors the Generate block of the Attribution reports page: the same parse,
`build_facts_payload`, `apply_attr_draft` and `build_report_deck` calls, fed
the inputs the rep's run logged (`logged_report.json`: goals, creative names,
sports label). Writes `regenerated.pptx` (and `regenerated_draft.json` with
--live) beside the fixtures. Not a test -- `test_college_report_real.py`
asserts on what this builds.
"""
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)
os.environ.setdefault("PROPOSAL_BUILDER_TODAY", "2026-11-23")

FIXTURES = REPO / "tests" / "fixtures" / "college"
TEMPLATE = REPO / "REPORT_MASTER_v0_19.pptx"


def inputs():
    logged = json.loads((FIXTURES / "logged_report.json").read_text())
    rj = logged["report_json"]
    return {
        "client_name": rj["attribution"].get("client_name"),
        "goals": list((rj.get("draft") or {}).get("recap_goals") or []),
        # The rep's run used the default names unedited; today's defaults stand.
        "creative_names": None,
        "typed_audience": json.loads((FIXTURES / "inputs.json").read_text()).get("typed_audience"),
        "sports_label": rj.get("sports_label") or "Live Sports",
        "sports_detail": rj.get("sports_detail") or "simple",
        "draft": rj.get("draft"),
        "whats_next": rj.get("whats_next") or [],
    }


def build(live=False, out_name="regenerated.pptx", draft=None):
    """(output path, facts payload, draft used, review items)."""
    import app
    import attribution_import as ai
    import report_assembly as ra

    app.install_market_lookup()
    cfg = inputs()
    client = cfg["client_name"]
    attribution = ai.parse_attribution_export(str(FIXTURES / "attribution.xlsx"))
    delivery = ai.parse_delivery_export(str(FIXTURES / "delivery.xlsx"))
    sports = ai.parse_attribution_export(str(FIXTURES / "sports_attribution.xlsx"), slot="sports")
    attribution = ra.merge_spanish_audience(attribution, delivery)
    creative_names = cfg["creative_names"] or ra.creative_names_for(attribution, delivery, client)
    # The Vertical box's prefill, as the page now computes it (no linked
    # proposal and no stored advertiser vertical on this run).
    vertical = app.report_vertical_hint(client, " ".join(cfg["goals"]))
    facts = ra.build_facts_payload(
        attribution, delivery, goals=cfg["goals"], notes="", vertical=vertical,
        creative_names=creative_names, client_name=client,
        sports_attribution=sports, sports_label=cfg["sports_label"],
        within_flight_trend=ra.within_flight_trend_facts(
            attribution, flagged_window=(app.PIXEL_ISSUE_WINDOW_START, app.PIXEL_ISSUE_WINDOW_END)))
    if draft is None:
        if live:
            draft, error = app.call_claude_attr_draft(facts, attribution=attribution,
                                                      client_name=client)
            if error:
                raise SystemExit(f"draft failed: {error}")
            (FIXTURES / "regenerated_draft.json").write_text(json.dumps(draft, indent=1))
        else:
            draft = cfg["draft"]
    kwargs, review = app.apply_attr_draft(draft, facts, attribution=attribution,
                                          client_name=client)
    whats_next = [str(x).strip() for x in app.drafted_whats_next_bullets(draft) if str(x).strip()]
    out = FIXTURES / out_name
    _, warnings = ra.build_report_deck(
        str(TEMPLATE), attribution, delivery, str(out), client_name=client,
        goals_bullets=cfg["goals"], whats_next_bullets=whats_next or cfg["whats_next"],
        audience_bullets=cfg["typed_audience"],
        vertical=vertical, goal_keywords=ra.extract_goal_keywords(cfg["goals"], ""),
        sports_attribution=sports, sports_label=cfg["sports_label"],
        sports_detail=cfg["sports_detail"], goal_notes="", **kwargs)
    return out, facts, draft, review + list(warnings or [])


def main():
    live = "--live" in sys.argv
    out, _facts, _draft, review = build(live=live)
    print(out)
    for item in review:
        print("  review:", str(item)[:200])
    if "--render" in sys.argv:
        import deck_render
        target = deck_render.render_root() / "college" / out.stem
        print(deck_render.render_deck(str(out), str(target)))


if __name__ == "__main__":
    main()
