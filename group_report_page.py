"""The group report's part of the Attribution reports page.

Off unless the GROUP_REPORTS flag is set (OS environment or st.secrets). With
it on, an attribution export that lists more than one advertiser gets one
checkbox suggesting a group report; unticked, the page carries on exactly as
it always has. Ticked, this module renders the rest: the optional roster,
the optional "Stores and sites" panel, the rep's review list and Generate.

Nothing here blocks Generate: an unanswered guess keeps its guess and goes
on the review list.
"""
import hashlib
import json
import os
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

import analyst_scan_page
import app_shell
import attribution_import
import db
import group_report as gr
import group_report_slides
import group_roster_import
import group_story as gs
import group_takeaways
import group_zip_map
from catalog_shared import PPTX_MIME

FLAG_ENV = "GROUP_REPORTS"
TAKEAWAYS_LIVE_ENV = "PROPOSAL_BUILDER_GROUP_TAKEAWAYS_LIVE"   # test mode: allow the model call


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


def _campaign_month(profile, period_end):
    """(month number, first month "YYYY-MM"): how far into the campaign this
    report is, from the first month the profile has seen."""
    this = f"{period_end.year}-{period_end.month:02d}" if period_end else ""
    first = profile.get("first_month") or this
    if not (first and this):
        return 1, first
    fy, fm = (int(x) for x in first.split("-"))
    return max(1, (period_end.year - fy) * 12 + period_end.month - fm + 1), first


def _store_exports(uploads, save_upload, group):
    """{store_id: parsed attribution export} for the optional per-store
    exports, each matched to its store by RFPID, else by advertiser name."""
    out, unmatched = {}, []
    for upload in uploads or []:
        target, sig = save_upload(upload)
        cache = st.session_state.setdefault("group_store_exports", {})
        if sig not in cache:
            try:
                cache[sig] = attribution_import.parse_attribution_export(str(target))
            except Exception as exc:                                      # noqa: BLE001
                print(f"[group_report] store export not read: {exc!r}")
                cache[sig] = None
        export = cache[sig]
        if export is None:
            unmatched.append(upload.name)
            continue
        campaign = next((c for r in gr.rfpids_in(getattr(export, "rfpid", "")) or []
                         for c in [group.campaign_for_rfpid(r)] if c), None)
        if campaign is None:
            wanted = gr._norm(getattr(export, "client_name", ""))
            campaign = next((c for c in group.campaigns if wanted and wanted == gr._norm(c.advertiser)),
                            None)
        if campaign is None or not campaign.store_id:
            unmatched.append(upload.name)
        else:
            out[campaign.store_id] = export
    return out, unmatched


def render(attribution, delivery, ott, *, template_path_fn, save_upload, test_mode_upload,
           signature, analyst=None, sports_attribution=None, call_json=None,
           number_check=None):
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
        "Group roster (optional)", type=["xlsx"],
        # The page's upload generation: "Clear / new report" moves it to a
        # fresh key, or the browser sends the last roster back.
        key=f"group_roster_upload_{int(st.session_state.get('report_upload_generation') or 0)}",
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
        # What the store pages lead with rides on the profile, so a saved
        # group keeps its choice month to month.
        working["lead_with"] = gs.lead_with(
            st.session_state.get(f"group_lead_{signature[:12]}", working.get("lead_with")))
        working.setdefault("first_month", _campaign_month(
            working, proposed.period[1] or attribution.flight_end)[1])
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

    # Sold-vehicle figures: the built-in scan, by the report's own rules (store
    # sites only, each vehicle once; the group site never has a sold figure).
    # An uploaded Auto-Sales Analyst file is not used in a group report.
    period_end = group.period[1] or attribution.flight_end
    scanned = analyst_scan_page.render(
        getattr(attribution, "by_url", None), period_end, uploaded=analyst,
        report_id=group.name or "Group report", period_start=group.period[0],
        group={"store_sites": {d: s.store_id for s in group.stores for d in s.sites},
               "group_sites": list(group.group_sites),
               "names": {s.store_id: s.name for s in group.stores}})
    if scanned:
        gr.attach_vehicles(group, scanned["view"], scanned["scanned_on"])
    group.checks += gs.household_checks(group) + group_zip_map.outlier_checks(attribution)

    c = gs.counts(group)
    st.markdown(app_shell.md_dollars(
        f"**{c['stores']} stores, {c['campaigns']} campaigns.** "
        f"{group.totals['impressions']:,} impressions, "
        f"{group.totals['rate'] * 100:.2f}% attributed rate."))

    with st.expander(f"Review before sending ({len(group.checks)})", expanded=bool(group.checks)):
        if not group.checks:
            st.caption("Nothing to check.")
        for check in group.checks:
            st.markdown(app_shell.md_dollars(f"- {check['text']}"))
        st.caption("For you only. None of this appears in the deck.")

    month_default, first_month = _campaign_month(working, period_end)
    working["first_month"] = first_month
    left, right, lead_col = st.columns(3)
    with lead_col:
        lead = st.radio(
            "Lead with", list(gs.LEAD_OPTIONS), format_func=gs.LEAD_OPTIONS.get,
            index=list(gs.LEAD_OPTIONS).index(gs.lead_with(working.get("lead_with"))),
            key=f"group_lead_{signature[:12]}",
            help="The main number on each store page's site tile. Total page views shows "
                 "the households under it. The scoreboard, takeaways and group findings use "
                 "households either way. Saved with the group for next month.")
    with left:
        campaign_month = st.number_input(
            "Month of the campaign", min_value=1, value=month_default, step=1,
            key=f"group_month_{signature[:12]}",
            help="In months one and two the deck says ZIP code tiers come at month three.")
    with right:
        polk = st.checkbox("Polk sales matching is planned",
                           value=bool(working.get("polk_planned")),
                           key=f"group_polk_{signature[:12]}",
                           help="Adds a line to What's next: sales matching follows in a later "
                                "report, because Polk uses a 30-day sales window.")
    store_uploads = st.file_uploader(
        "Each store's own attribution export (optional)", type=["xlsx"],
        accept_multiple_files=True, key=f"group_store_exports_{signature[:12]}",
        help="Only a store's own export can map its ZIP codes: the group export's ZIP tab "
             "can't be split across stores whose ZIP lists overlap.")
    store_exports, unmatched = _store_exports(store_uploads, save_upload, group)
    store_zip_pages = False
    if store_exports:
        store_zip_pages = st.checkbox(
            f"Add a \"Where it's working\" page for {len(store_exports)} "
            f"store{'s' if len(store_exports) != 1 else ''}", value=False,
            key=f"group_store_zips_{signature[:12]}")
    if unmatched:
        st.caption("Not matched to a store, so not used: " + ", ".join(unmatched) + ".")

    whats_next = st.text_area("Next steps (one per line, optional)",
                              key=f"group_next_{signature[:12]}",
                              help="Left blank, the deck closes on the takeaways and any "
                                   "standing lines above.")

    facts_by_store = group_report_slides.store_facts_for(group)
    names = {sid: f["name"] for sid, f in facts_by_store.items()}
    take_key = f"group_takeaways_{signature[:12]}"
    facts_stamp = hashlib.sha1(json.dumps(
        {sid: group_takeaways.payload(f) for sid, f in facts_by_store.items()},
        sort_keys=True, default=str).encode()).hexdigest()
    live = call_json is not None and (
        not app_shell.test_mode_active() or os.environ.get(TAKEAWAYS_LIVE_ENV) == "1")

    def draft_now():
        texts, rejected, error = group_takeaways.draft(
            group.name, group_report_slides.month_label(group), facts_by_store,
            call_json=call_json if live else None, number_check=number_check)
        for sid, why in rejected.items():
            print(f"[group_report] takeaway for {names.get(sid)} set aside: {'; '.join(why)}")
        if error:
            print(f"[group_report] takeaway draft failed: {error}")
        st.session_state[take_key] = {"stamp": facts_stamp, "texts": texts}
        return texts

    stored = st.session_state.get(take_key)
    current = stored["texts"] if stored and stored.get("stamp") == facts_stamp else None
    with st.expander("Store takeaways (optional)", expanded=False):
        st.caption("One or two sentences close each store's page. They are written when you "
                   "generate the report; write them now to read or edit them first.")
        if st.button("Write the store takeaways" if current is None else "Write them again",
                     key=f"group_take_go_{signature[:12]}"):
            draft_now()
            st.rerun()      # so the button reads "Write them again" beside the takeaways
        if current is not None:
            # One wrapping box per store, two across: a grid cell cuts a
            # sentence off at the column's width until it is clicked.
            columns = st.columns(2)
            edited_takes = {}
            for i, sid in enumerate(facts_by_store):
                edited_takes[sid] = columns[i % 2].text_area(
                    names[sid], value=current.get(sid, ""), height=110,
                    key=f"group_take_edit_{signature[:12]}_{facts_stamp[:8]}_{sid}")
            current = {sid: str(text or "").strip() for sid, text in edited_takes.items()}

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
                takeaways = current if current is not None else draft_now()
                store_zip = {s["id"]: s.get("zip") for s in working["stores"]}
                site_words = (f"a {group.name.split()[0]} site" if group.name else "a site")
                extras = {
                    "sports": gs.sports(delivery, sports_attribution),
                    "zip_map": group_zip_map.group_map(
                        attribution, [z for z in store_zip.values() if z],
                        campaign_month=int(campaign_month), site_words=site_words),
                    "store_zips": ({sid: page for sid, page in (
                        (sid, group_zip_map.store_page(export, store_zip.get(sid)))
                        for sid, export in store_exports.items()) if page}
                        if store_zip_pages else {}),
                }
                warnings = group_report_slides.build_group_deck(
                    template_path, group, attribution, delivery, str(out_path),
                    report_title=report_title,
                    whats_next=gs.whats_next((whats_next or "").splitlines(), polk_planned=polk,
                                             campaign_month=int(campaign_month)),
                    takeaways={sid: text for sid, text in takeaways.items() if text},
                    extras=extras, lead_with=lead)
            except Exception as exc:                                      # noqa: BLE001
                st.error("The group report couldn't be built. Use \"Report an issue\" so it "
                         "can be looked at.")
                st.session_state["last_group_report_failure"] = repr(exc)
                print(f"[group_report] build failed: {exc!r}")
            else:
                for warning in warnings:
                    print(f"[group_report] {warning}")
                st.session_state[state_key] = {"path": str(out_path), "signature": signature}
                if existing and gs.lead_with(existing.get("lead_with")) != lead:
                    # A saved group keeps the choice its last report was built with.
                    ok, error = db.save_group_profile(
                        {**existing, "lead_with": lead},
                        updated_by=st.session_state.get("user_name"))
                    if not ok:
                        print(f"[group_report] lead_with not saved: {error}")
    generated = st.session_state.get(state_key)
    if generated and generated.get("signature") == signature and Path(generated["path"]).exists():
        with open(generated["path"], "rb") as handle:
            st.download_button("⬇ Download group report .pptx", data=handle.read(),
                               file_name=Path(generated["path"]).name, mime=PPTX_MIME,
                               key="group_download")
    return True
