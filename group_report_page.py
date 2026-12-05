"""The group report's part of the Attribution reports page.

Off unless the GROUP_REPORTS flag is set (OS environment or st.secrets). With
it on, an attribution export that lists more than one advertiser gets one
checkbox suggesting a group report; unticked, the page carries on exactly as
it always has. Ticked, this module renders the rest: the optional roster,
the optional "Stores and sites" panel, the rep's review list and Generate.

Nothing here blocks Generate: an unanswered guess keeps its guess and goes
on the review list.
"""
import os
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

import analyst_scan_page
import app_shell
import db
import group_report as gr
import group_report_slides
import group_roster_import
from catalog_shared import PPTX_MIME

FLAG_ENV = "GROUP_REPORTS"


def group_reports_enabled():
    """The feature flag: off unless GROUP_REPORTS is truthy in the OS
    environment or in st.secrets."""
    if app_shell._secret_truthy(os.environ.get(FLAG_ENV, "")):
        return True
    try:
        return app_shell._secret_truthy(st.secrets.get(FLAG_ENV, ""))
    except Exception:                                                     # noqa: BLE001
        return False


def _zip_to_market(zip_code):
    import geo_resolver
    import market_lookup
    resolved = geo_resolver.zips_to_markets([zip_code]).resolved
    return market_lookup.client_market_name(next(iter(resolved))) if resolved else ""


def _split_seed(existing, split_names, clients):
    """A profile in which each advertiser name the rep said is its own store
    already has one, so the two are not folded together."""
    if not split_names:
        return existing
    seed = gr._copy_profile(existing) if existing else gr.new_profile()
    known = {a for s in seed["stores"] for a in s.get("advertisers") or []}
    for name in clients:
        if name in split_names and name not in known:
            seed["stores"].append({"id": gr._next_store_id(seed), "name": gr.tidy_name(name),
                                   "rfpids": [], "advertisers": [name], "sites": [],
                                   "market": "", "active": True, "confirmed": True,
                                   "campaign_labels": {}})
    return seed


def _stores_frame(group):
    return pd.DataFrame([{
        "Store": s.name, "Market": s.market, "Sites": ", ".join(s.sites),
        "Advertiser names": "; ".join(c.advertiser for c in s.campaigns),
        "RFPIDs": ", ".join(c.rfpid for c in s.campaigns if c.rfpid),
        "_id": s.store_id} for s in group.stores])


def _apply_edits(profile, edited, group_sites_text, group_name):
    """The rep's edits (store names, markets, sites, the group's own site)
    laid over a proposed profile."""
    out = gr._copy_profile(profile)
    out["name"] = (group_name or "").strip() or out.get("name") or ""
    by_id = {s["id"]: s for s in out["stores"]}
    store_sites = {}
    for row in edited.to_dict("records"):
        store = by_id.get(row.get("_id"))
        if store is None:
            continue
        store["name"] = str(row.get("Store") or "").strip() or store["name"]
        store["market"] = str(row.get("Market") or "").strip()
        sites = [gr.domain_of(part) for part in str(row.get("Sites") or "").split(",")]
        store["sites"] = [d for d in sites if d]
        for domain in store["sites"]:
            store_sites[domain] = store["id"]
    group_sites = [gr.domain_of(p) for p in str(group_sites_text or "").split(",")]
    ignored = {d: o for d, o in out["sites"].items() if o == gr.IGNORED_SITE}
    out["sites"] = {**ignored, **store_sites, **{d: gr.GROUP_SITE for d in group_sites if d}}
    return out


def render(attribution, delivery, ott, *, template_path_fn, save_upload, test_mode_upload,
           signature, analyst=None):
    """Render group mode. Returns True when the group report owns the rest
    of the page (the caller stops), False when the normal report carries on.

    `attribution`/`delivery`/`ott` are the parsed exports (delivery and ott
    may be None)."""
    if not group_reports_enabled() or attribution is None:
        return False
    clients = gr.advertiser_clients(attribution)
    if len(clients) < 2:
        return False
    st.divider()
    on = st.checkbox(
        "Build this as a group report", value=True, key=f"group_mode_{signature[:12]}",
        help="One report for the whole group: a store scoreboard and a page for each store. "
             "Untick it for the usual single-advertiser report.")
    st.caption(f"This export covers {len(clients)} advertisers.")
    if not on:
        return False

    st.subheader("Group report")
    saved, saved_warning = db.fetch_group_profiles()
    existing = gr.match_profile(saved, gr.upload_signals(attribution, delivery, ott))

    roster_upload = st.file_uploader(
        "Group roster (optional)", type=["xlsx"], key="group_roster_upload",
        help="A workbook listing each store with its RFPID and, if it has them, homepage, "
             "campaign type and address. It pre-fills the stores below. The report never "
             "needs it.")
    injected = test_mode_upload("group_roster_upload_path")
    if injected is not None:
        roster_upload = injected
    roster = None
    if roster_upload is not None:
        target, _sig = save_upload(roster_upload)
        month = attribution.flight_end or attribution.flight_start
        roster, note = group_roster_import.parse_roster(str(target), month=month,
                                                        zip_to_market=_zip_to_market)
        if note:
            st.warning(note)

    split_names = {name for name in clients
                   if st.session_state.get(f"group_split_{signature[:12]}_{name}") is False}
    seed = _split_seed(existing, split_names, clients)
    proposed = gr.build_group(attribution, delivery, ott, profile=seed, roster=roster)

    name_col, title_col = st.columns(2)
    with name_col:
        group_name = st.text_input("Group name", value=proposed.name,
                                   key=f"group_name_{signature[:12]}")
    period_end = proposed.period[1] or attribution.flight_end
    default_title = (f"{period_end.strftime('%B %Y')} Group Report" if period_end
                     else "Group Report")
    with title_col:
        report_title = st.text_input("Report title", value=default_title,
                                     key=f"group_title_{signature[:12]}")

    questions = proposed.questions
    label = "Stores and sites (optional)" + (
        f": {len(questions)} to confirm" if questions else "")
    with st.expander(label, expanded=False):
        if existing and not questions:
            st.caption("Using the stores saved for this group.")
        for q in questions:
            if q["kind"] == "same_store":
                st.checkbox(q["text"], value=True,
                            key=f"group_split_{signature[:12]}_{q['advertiser']}",
                            help="Untick to report them as two stores.")
            else:
                st.markdown(f"- {q['text']}")
        for name in sorted(split_names):
            st.checkbox(f"\"{name}\" is reported as its own store.", value=False,
                        key=f"group_split_{signature[:12]}_{name}",
                        help="Tick to report it with the store that shares its name.")
        edited = st.data_editor(
            _stores_frame(proposed), key=f"group_stores_{signature[:12]}_{len(split_names)}",
            hide_index=True, use_container_width=True,
            column_config={"_id": None,
                           "Market": st.column_config.TextColumn(width="medium"),
                           "Advertiser names": st.column_config.TextColumn(disabled=True),
                           "RFPIDs": st.column_config.TextColumn(disabled=True),
                           "Sites": st.column_config.TextColumn(
                               help="The store's website(s), separated by commas.")})
        group_sites_text = st.text_input(
            "The group's own site", value=", ".join(proposed.group_sites),
            key=f"group_site_{signature[:12]}",
            help="A site that belongs to the whole group, not one store. Leave blank if the "
                 "group has none.")
        working = _apply_edits(proposed.profile, edited, group_sites_text, group_name)
        if st.button("Save these stores for next time", key=f"group_save_{signature[:12]}"):
            ok, error = db.save_group_profile(gr.confirm_profile(working),
                                              updated_by=st.session_state.get("user_name"))
            if ok:
                st.success("Saved. Later reports for this group start from these stores.")
            else:
                st.warning("The stores couldn't be saved, so this report uses them but the next "
                           "one starts from the exports again.")
                print(f"[group_report] save_group_profile failed: {error}")
        if saved_warning:
            st.caption("Saved stores aren't available right now; this report is built from "
                       "the exports.")

    group = gr.build_group(attribution, delivery, ott, profile=working, roster=None)
    group.questions = questions
    group.checks = [c for c in group.checks if not c["kind"].startswith("guess:")] + [
        {"kind": "guess:" + q["kind"], "subject": q.get("domain") or q.get("advertiser", ""),
         "text": "Assumed: " + q["text"]} for q in questions]

    # Sold-vehicle figures: an uploaded Auto-Sales Analyst facts file, else the
    # built-in scan's; used only when the period overlaps the report's.
    scanned = analyst_scan_page.render(
        getattr(attribution, "by_url", None), group.period[1] or attribution.flight_end,
        uploaded=analyst, report_id=group.name or "Group report")
    analyst = analyst or scanned
    if analyst:
        import analyst_import
        if analyst_import.periods_overlap(analyst, *group.period):
            gr.attach_analyst(group, analyst)
        else:
            group.checks.append({
                "kind": "analyst_period", "subject": "",
                "text": "The Auto-Sales Analyst file covers a different period than this "
                        "report, so its sold-vehicle figures are left out."})

    st.markdown(app_shell.md_dollars(
        f"**{len(group.stores)} stores, {len(group.campaigns)} campaigns.** "
        f"{group.totals['impressions']:,} impressions, "
        f"{group.totals['rate'] * 100:.2f}% attributed rate."))

    with st.expander(f"Review before sending ({len(group.checks)})", expanded=bool(group.checks)):
        if not group.checks:
            st.caption("Nothing to check.")
        for check in group.checks:
            st.markdown(app_shell.md_dollars(f"- {check['text']}"))
        st.caption("For you only. None of this appears in the deck.")

    whats_next = st.text_area("Next steps (one per line, optional)",
                              key=f"group_next_{signature[:12]}",
                              help="Left blank, the deck closes on the takeaways alone.")

    state_key = "group_generated"
    if st.button("Generate group report", type="primary", key=f"group_generate_{signature[:12]}"):
        template_path, template_warning = template_path_fn()
        if template_warning:
            print(f"[group_report] {template_warning}")
        if not template_path:
            st.error("The report template isn't available right now. Try again in a moment.")
        else:
            safe = "".join(ch if ch.isalnum() else "_" for ch in (group.name or "group"))[:40]
            out_dir = db.scratch_dir("group_reports")
            out_path = Path(out_dir) / f"{safe}_group_report_{datetime.now():%Y%m%d_%H%M%S}.pptx"
            try:
                warnings = group_report_slides.build_group_deck(
                    template_path, group, attribution, delivery, str(out_path),
                    report_title=report_title,
                    whats_next=[line for line in (whats_next or "").splitlines() if line.strip()])
            except Exception as exc:                                      # noqa: BLE001
                st.error("The group report couldn't be built. Use \"Report an issue\" so it "
                         "can be looked at.")
                st.session_state["last_group_report_failure"] = repr(exc)
                print(f"[group_report] build failed: {exc!r}")
            else:
                for warning in warnings:
                    print(f"[group_report] {warning}")
                st.session_state[state_key] = {"path": str(out_path), "signature": signature}
    generated = st.session_state.get(state_key)
    if generated and generated.get("signature") == signature and Path(generated["path"]).exists():
        with open(generated["path"], "rb") as handle:
            st.download_button("⬇ Download group report .pptx", data=handle.read(),
                               file_name=Path(generated["path"]).name, mime=PPTX_MIME,
                               key="group_download")
    return True
