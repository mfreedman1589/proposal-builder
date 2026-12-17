"""The "stores inside one account" section of the Attribution reports page.

One advertiser under one pixel whose stores are campaign lines (or several
stores on one line): suggested when the export has one client, a line on air
and two or more sites. Behind the group-reports flag. The rep names the
stores and their sites in one table; everything else is optional. The deck
is the group deck, drawn from account_stores.build_account.
"""
import hashlib
import json
import os
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

import account_service
import account_stores
import analyst_csv_import
import analyst_scan
import app_shell
import attribution_import
import attribution_modeling
import audience_tests
import contract_import
import db
import group_report as gr
import group_report_page
import group_report_slides
import group_roster_import
import group_story as gs
import group_takeaways
import polk_zip_sales
import store_zip_tiers

PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def _stores_frame(group, lines):
    rows = [{"Store": s.name, "Sites": ", ".join(s.sites),
             "Campaign IDs": ", ".join(group.account["store_lines"].get(s.store_id, [])),
             "_id": s.store_id} for s in group.stores]
    return pd.DataFrame(rows, columns=["Store", "Sites", "Campaign IDs", "_id"])


def _analyst_names(sig, save_upload, test_mode_upload):
    """{site: dealer name} from the Auto-Sales Analyst file when one has been
    uploaded further down the page (its uploader keeps the file across
    reruns), else {}. Names a site's row when the account has no saved name
    for it."""
    upload = st.session_state.get(f"account_analyst_{sig}")
    injected = test_mode_upload("account_analyst_upload_path")
    if injected is not None:
        upload = injected
    if upload is None:
        return {}
    try:
        target, _digest = save_upload(upload)
        return analyst_csv_import.read_dealer_by_site(str(target))
    except Exception as exc:                                              # noqa: BLE001
        print(f"[account_report] Analyst names not read: {exc!r}")
        return {}


def _line_caption(lines):
    parts = [f"{cid} ({', '.join(line.segments) or 'no audience'}, {line.impressions:,} "
             f"impressions)" for cid, line in lines.items()]
    return "Campaign lines in the delivery export: " + "; ".join(parts) + "."


@st.cache_data(show_spinner=False)
def _parse_latest(path, digest):                 # noqa: ARG001 -- the digest is the cache key
    return attribution_import.parse_attribution_export(path)


@st.cache_data(show_spinner=False)
def _parse_modeling(path, digest):               # noqa: ARG001
    return attribution_modeling.parse_modeling_sheet(path)


@st.cache_data(show_spinner=False)
def _parse_contract(path, digest):               # noqa: ARG001
    return contract_import.parse_contract_pdf(path)


@st.cache_data(show_spinner=False)
def _parse_polk(path, digest, name):             # noqa: ARG001
    return polk_zip_sales.parse_polk_zip_sales(path, source_name=name)


@st.cache_data(show_spinner=False, ttl=86400)
def _geocode(address):
    """(lat, lon) or None. Never called in test mode: the geocoder is a
    network service."""
    import geo_resolver
    return geo_resolver.geocode_address(address)


def _zip_state(zips):
    import report_assembly
    states = [(report_assembly._zip_cities().get(str(z).zfill(5)) or ["", ""])[1] for z in zips]
    states = [s for s in states if s]
    return max(set(states), key=states.count) if states else ""


def _campaign_inputs(group, attribution, sig, save_upload, test_mode_upload):
    """The optional campaign-to-date inputs: modeled months, each store's
    ZIP list, Polk sales by ZIP, where each store is, the new ZIP codes and
    the audiences to test. Returns the keyword arguments for
    account_stores.build_account, the stores' own audience lists, and
    review lines."""
    import geo_resolver
    names = {s.store_id: s.name for s in group.stores}
    lines = group.account["lines"]
    out = {"modeled": None, "store_zips": {}, "polk": {}, "store_points": {}, "new_zips": {}}
    audiences, review = {}, []
    with st.expander("Campaign to date: modeled months, ZIP codes and sales (optional)",
                     expanded=False):
        def upload(label, kinds, key, help_text, env, many=False):
            got = st.file_uploader(label, type=kinds, key=f"{key}_{sig}", help=help_text,
                                   accept_multiple_files=many)
            injected = test_mode_upload(env)
            if injected is not None:
                got = [injected] if many else injected
            return got

        # Modeled months.
        modeling = upload("Attribution modeling workbook", ["xlsx"], "account_modeling",
                          "The modeling request list. Months modeled for this advertiser are "
                          "applied to the report's response figures, with one footnote.",
                          "account_modeling_upload_path")
        if modeling is not None:
            target, digest = save_upload(modeling)
            try:
                rows = _parse_modeling(str(target), digest)
            except attribution_modeling.ModelingParseError as exc:
                st.warning(str(exc))
                rows = []
            mine = attribution_modeling.for_advertiser(
                rows, getattr(attribution, "client_name", "") or group.name)
            months = attribution_modeling.modeled_months_in(mine, group.period[0],
                                                            group.period[1])
            if months:
                out["modeled"] = mine
                st.caption(attribution_modeling.footnote(months))
            elif rows:
                st.caption("That workbook has no modeled month for this advertiser in the "
                           "report's period, so nothing changes.")

        # Each store's ZIP list: the contract's, or pasted.
        contract = upload("Premion contract PDF", ["pdf"], "account_contract",
                          "The contract lists each store's ZIP codes. A store with no list "
                          "gets no ZIP page.", "account_contract_upload_path")
        targets = []
        if contract is not None:
            target, digest = save_upload(contract)
            try:
                targets = _parse_contract(str(target), digest).targets
            except contract_import.ContractParseError as exc:
                st.warning(str(exc))
        geo_of = {}
        for store in group.stores:
            geos = [g for cid in group.account["store_lines"].get(store.store_id, ())
                    if cid in lines for g in lines[cid].geos]
            found = contract_import.match_targets(targets, geos)
            if found:
                geo, hit = next(iter(found.items()))
                out["store_zips"][store.store_id] = list(hit.zips)
                geo_of[store.store_id] = geo
            elif geos:
                geo_of[store.store_id] = geos[0]
        polk_files = upload("Polk sales by ZIP (one file per store)", ["xlsx"], "account_polk",
                            "The Polk dashboard export of a dealer's new-vehicle sales by buyer "
                            "ZIP code. Files are matched to stores by the dealer name inside "
                            "them.", "account_polk_upload_path", many=True)
        parsed = []
        for item in polk_files or []:
            target, digest = save_upload(item)
            try:
                parsed.append(_parse_polk(str(target), digest, getattr(item, "name", str(target))))
            except polk_zip_sales.PolkZipParseError as exc:
                st.warning(f"{getattr(item, 'name', 'That file')}: {exc}")
        chosen = {}
        if parsed:
            auto, _review = polk_zip_sales.assign_to_stores(parsed, names)
            auto_of = {f.source: sid for sid, f in auto.items()}
            options = [""] + list(names)
            for f in parsed:
                default = auto_of.get(f.source, "")
                pick = st.selectbox(
                    f"{f.dealer or f.source} ({f.total:,} sales)", options,
                    index=options.index(default),
                    format_func=lambda sid: names.get(sid, "Not used"),
                    key=f"account_polk_store_{sig}_{f.source}")
                chosen[f.source] = pick or None
            used = [f for f in parsed if chosen.get(f.source)]
            out["polk"], review = polk_zip_sales.assign_to_stores(
                used, names, {f.source: chosen[f.source] for f in used})
            review += [f"The Polk file for \"{f.dealer or f.source}\" is not matched to a "
                       f"store, so its sales are not used." for f in parsed
                       if not chosen.get(f.source)]

        # Per store: its ZIP list (pasted when the contract has none) and where it is.
        points = geo_resolver._data()["zip_points"]
        for store in group.stores:
            sid = store.store_id
            st.markdown(f"**{store.name}**")
            zip_col, home_col = st.columns([3, 1])
            have = out["store_zips"].get(sid)
            with zip_col:
                pasted = st.text_input(
                    "ZIP codes" + (f" ({len(have)} from the contract)" if have else ""),
                    key=f"account_zips_{sig}_{sid}",
                    placeholder="Paste the store's ZIP codes to replace the contract's"
                    if have else "Paste the store's ZIP codes",
                    help="Leave blank to use the contract's list.")
            typed = contract_import.parse_zip_paste(pasted)
            if typed:
                out["store_zips"][sid] = typed
            zips = out["store_zips"].get(sid)
            with home_col:
                home = st.text_input(
                    "Store ZIP", key=f"account_home_{sig}_{sid}", max_chars=5,
                    help="Optional. The store's own ZIP code, when the address the contract "
                         "names can't be found or is wrong.")
            home = home.strip() if home and home.strip().isdigit() else ""
            point = None
            if zips and not home and not app_shell.test_mode_active():
                address = contract_import.radius_address(geo_of.get(sid, ""), _zip_state(zips))
                point = _geocode(address) if address else None
                home = store_zip_tiers.nearest_zip(point, points,
                                                   geo_resolver.haversine_miles) or ""
            if zips:
                out["store_points"][sid] = {"zip": home or None, "point": point}

    return out, audiences, review


def render(attribution, delivery, ott, *, template_path_fn, save_upload, test_mode_upload,
           signature, call_json=None, number_check=None, master_path_fn=None, **_unused):
    """Render the section. Returns True when it owns the rest of the page
    (the caller stops), False when the normal report carries on."""
    if not group_report_page.group_reports_enabled() or attribution is None or delivery is None:
        return False
    if not account_stores.looks_like_account(attribution, delivery):
        return False
    sig = signature[:12]
    lines = account_stores.delivery_lines(delivery)
    sites, _pages = gr._sites(attribution)
    st.divider()
    on = st.checkbox(
        "Report each store separately", value=account_stores.several_lines(delivery),
        key=f"account_mode_{sig}",
        help="For one advertiser whose stores share this account: a store scorecard and a page "
             "for each store. Untick it for the usual single-advertiser report.")
    st.caption(f"This export covers one advertiser with {len(lines)} campaign "
               f"line{'s' if len(lines) != 1 else ''} and {len(sites)} sites.")
    if not on:
        return False

    st.subheader("Stores in one account")
    saved, _saved_warning = db.fetch_group_profiles()
    existing = gr.match_profile(saved, gr.upload_signals(attribution, delivery, ott))
    if existing and existing.get("kind") != account_stores.PROFILE_KIND:
        existing = None

    roster_upload = st.file_uploader(
        "Store roster (optional)", type=["xlsx"], key=f"account_roster_{sig}",
        help="A workbook with a Store column and a Campaign ID column and, if it has it, each "
             "store's homepage. It pre-fills the stores below. The report never needs it.")
    injected = test_mode_upload("account_roster_upload_path")
    if injected is not None:
        roster_upload = injected
    roster = None
    if roster_upload is not None:
        target, _sig = save_upload(roster_upload)
        roster, note = group_roster_import.parse_roster(str(target))
        if note:
            st.warning(note)

    proposed = account_stores.build_account(attribution, delivery, ott, profile=existing,
                                            roster=roster)
    name_col, title_col = st.columns(2)
    with name_col:
        name = st.text_input("Account name", value=proposed.name, key=f"account_name_{sig}")
    period_end = proposed.period[1] or attribution.flight_end
    with title_col:
        report_title = st.text_input(
            "Report title", key=f"account_title_{sig}",
            value=f"{period_end.strftime('%B %Y')} Report" if period_end else "Report")

    # The service spot: only what the rep ticks, never read from a file name.
    creatives = account_service.creative_names(attribution)
    spots, latest = [], None
    if creatives:
        saved_spots = [c for c in proposed.profile.get("service_spots") or [] if c in creatives]
        spots = st.multiselect(
            "Service spot (optional)", creatives, default=saved_spots,
            key=f"account_service_spot_{sig}",
            help="Tick the creative that is the service spot. The Service slide then shows its "
                 "own impressions, attributed rate and retargeting click rate.")
    if spots:
        ticked = account_service.spot_facts(attribution, delivery, ott, spots)
        if ticked:
            when = account_service.spot_dates(ticked)
            st.caption(f"Service spot: {', '.join(spots)}. {ticked['impressions']:,} impressions"
                       + (f", {ticked['rate']:.2%} attributed rate" if ticked["rate"] is not None
                          else "") + (f", on air {when if ' to ' in when else 'in ' + when}." if when else "."))
        latest_upload = st.file_uploader(
            "Attribution export for the spot's latest month (optional)", type=["xlsx"],
            key=f"account_latest_{sig}",
            help="The same attribution export, pulled for one month. It sets the service spot "
                 "beside the other spots for that month and adds that month's service page "
                 "views by store. Without it the spot's figures stand on their own.")
        injected = test_mode_upload("account_latest_upload_path")
        if injected is not None:
            latest_upload = injected
        if latest_upload is not None:
            target, digest = save_upload(latest_upload)
            try:
                latest = _parse_latest(str(target), digest)
            except Exception as exc:                                      # noqa: BLE001
                print(f"[account_report] latest-month export unreadable: {exc!r}")
                st.warning("That file couldn't be read as an attribution export, so it isn't "
                           "used.")
                latest = None
            if latest is not None and not account_service.same_advertiser(attribution, latest):
                st.warning("That export is for a different advertiser, so it isn't used.")
                latest = None

    # One row per site, each with a tick; nothing to type (2026-12-17). A saved
    # account keeps its stores as saved and shows a site found since as an
    # unticked row marked "new"; an account with no saved stores gets every
    # site, ticked at 5% of the page views or more.
    base_rows = account_stores.site_rows(
        proposed, sites, saved=bool(existing), account=name,
        analyst_names=_analyst_names(sig, save_upload, test_mode_upload))
    new_sites = sum(1 for r in base_rows if r["note"] == account_stores.NEW_SITE_NOTE)
    with st.expander("Stores and sites", expanded=bool(new_sites) or not existing):
        st.caption(
            ("These are the stores saved for this account. " if existing else
             "One row for each site in the export. A site with 5% or more of the page views "
             "is ticked. ")
            + (f"{new_sites} site{'s have' if new_sites != 1 else ' has'} appeared since and "
               f"{'are' if new_sites != 1 else 'is'} marked new: tick "
               f"{'one' if new_sites != 1 else 'it'} to add it to the report. " if new_sites else "")
            + "Tick the rows that are stores in this report. If a site belongs to another "
              "row's store, pick that store under \"Part of\". Nothing here needs typing.")
        st.caption(_line_caption(lines))
        frame = pd.DataFrame([{
            "In the report": r["use"], "Store": r["store"], "Site": r["site"],
            "Page views": r["page_views"], "Share": round(r["share"] * 100, 1),
            "Part of": r["part_of"], "": r["note"]} for r in base_rows])
        store_names = list(dict.fromkeys(r["store"] for r in base_rows))
        edited = st.data_editor(
            frame, key=f"account_sites_{sig}_{'saved' if existing else 'open'}",
            hide_index=True, use_container_width=True,
            disabled=["Store", "Site", "Page views", "Share", ""],
            column_config={
                "Page views": st.column_config.NumberColumn(format="%d"),
                "Share": st.column_config.NumberColumn(format="%.1f%%",
                                                       help="Share of the export's page views."),
                "Part of": st.column_config.SelectboxColumn(
                    options=store_names, required=False,
                    help="Pick a store when this site belongs to it. The site's page views "
                         "then count with that store."),
                "": st.column_config.TextColumn(width="small")})
        chosen_rows = [dict(r, use=bool(e.get("In the report")),
                            part_of=str(e.get("Part of") or "").strip())
                       for r, e in zip(base_rows, edited.to_dict("records"))]
        working = account_stores.apply_site_rows(proposed.profile, chosen_rows, name)
        working["service_spots"] = list(spots)
        if st.button("Save these stores for next time", key=f"account_save_{sig}"):
            ok, error = db.save_group_profile(gr.confirm_profile(working),
                                              updated_by=st.session_state.get("user_name"))
            if ok:
                st.success("Saved. Later reports for this account start from these stores.")
            else:
                st.warning("The stores couldn't be saved, so this report uses them but the next "
                           "one starts from the exports again.")
                print(f"[account_report] save_group_profile failed: {error}")

    first = account_stores.build_account(attribution, delivery, ott, profile=working,
                                         latest=latest)
    inputs, _audiences, input_review = _campaign_inputs(first, attribution, sig, save_upload,
                                                        test_mode_upload)
    group = account_stores.build_account(attribution, delivery, ott, profile=working,
                                         latest=latest, **inputs)
    names = {s.store_id: s.name for s in group.stores}

    # What the ZIP pages will say, for the rep to change: the new ZIP codes
    # and the audiences to test. The suggestion is the default for both.
    pages = group.account.get("zip_pages") or {}
    own_audiences, picks = {}, {}
    if pages:
        import report_assembly
        with st.expander(f"Store ZIP pages ({len(pages)})", expanded=False):
            st.caption("Each store with a ZIP list gets a ZIP page from its third month. "
                       "Change the ZIP codes to add and the audiences to test here.")
            for sid, facts in pages.items():
                sales = getattr(inputs["polk"].get(sid), "sales", None) or {}
                st.markdown(f"**{names[sid]}**")
                if sales and not facts.get("center"):
                    st.caption("Add the store's ZIP code above to suggest new ZIP codes.")
                if sales:
                    options = list(dict.fromkeys(
                        facts["suggested"] + store_zip_tiers.candidates(
                            inputs["store_zips"].get(sid), sales)))
                    stamp = hashlib.sha1(",".join(facts["suggested"]).encode()).hexdigest()[:8]
                    chosen = st.multiselect(
                        "ZIP codes to add (with the store's sales there)", options,
                        default=facts["suggested"],
                        format_func=lambda z, sales=sales: (
                            f"{z} {report_assembly.zip_place_name(z) or ''}"
                            f" · {sales.get(z, 0)}"),
                        key=f"account_newzips_{sig}_{sid}_{stamp}")
                    if chosen != facts["suggested"]:
                        picks[sid] = chosen
                default = ", ".join(group.account["audience_tests"].get(sid) or [])
                stamp = hashlib.sha1(default.encode()).hexdigest()[:8]
                typed = st.text_input(
                    "Audiences to test", value=default,
                    key=f"account_audiences_{sig}_{sid}_{stamp}",
                    help="Up to three, separated by commas. Clear the box to leave them off "
                         "the page.")
                if typed.strip() != default:
                    own_audiences[sid] = audience_tests.clean(typed.split(","))
    if picks or own_audiences:
        if own_audiences:
            working = dict(working, audience_tests={**(working.get("audience_tests") or {}),
                                                    **own_audiences})
        group = account_stores.build_account(
            attribution, delivery, ott, profile=working, latest=latest,
            **{**inputs, "new_zips": picks})
    for line in input_review:
        group.checks.append({"kind": "polk_file", "subject": "", "text": line})
    # A store whose make has no audience while another make does: a review
    # line, and a next step only if the rep ticks it (below).
    mismatches = account_stores.audience_mismatches(group)
    for m in mismatches:
        group.checks.append({"kind": "audience_mismatch", "subject": m["store"],
                             "text": account_stores.mismatch_review_line(m)})

    # Sold vehicles: the Auto-Sales Analyst's Full Analysis file, counted by
    # the report's own rules.
    st.divider()
    st.subheader("Sold vehicles")
    offered, reason = analyst_scan.scan_availability(group.period[0], group.period[1])
    analyst_upload = st.file_uploader(
        "Auto-Sales Analyst file (optional)", type=["csv"], key=f"account_analyst_{sig}",
        help="The Analyst's Full Analysis CSV for these sites. Its rows are matched to the "
             "stores by the file's Dealer column.")
    injected = test_mode_upload("account_analyst_upload_path")
    if injected is not None:
        analyst_upload = injected
    if analyst_upload is None and not offered:
        st.caption(reason)
    if analyst_upload is not None:
        target, _sig = save_upload(analyst_upload)
        try:
            parsed = analyst_csv_import.parse_full_analysis(str(target))
        except analyst_csv_import.AnalystCsvError as exc:
            st.warning(str(exc))
            parsed = None
        if parsed:
            chosen = {}
            matched, loose = analyst_csv_import.match_dealers(parsed["dealers"], names)
            with st.expander("Dealers in the Analyst file" + (
                    f": {len(loose)} to assign" if loose else ""), expanded=bool(loose)):
                options = [""] + list(names)
                for dealer in parsed["dealers"]:
                    default = matched.get(dealer, "")
                    pick = st.selectbox(
                        dealer, options, index=options.index(default),
                        format_func=lambda sid: names.get(sid, "Not in this report"),
                        key=f"account_dealer_{sig}_{dealer}")
                    if pick:
                        chosen[dealer] = pick
            view = analyst_scan.vehicle_view(
                parsed["pages"],
                {analyst_csv_import.site_key(d): sid for d, sid in chosen.items()})
            # The file's own run date when it carries one (a column, or a
            # date in its name); today only when it carries neither. The key
            # holds the date found, so a different file's date is taken up.
            file_date = analyst_csv_import.read_run_date(
                str(target), getattr(analyst_upload, "name", "") or "")
            run_on = st.date_input(
                "Date the Analyst file was run", value=file_date or analyst_scan.today(),
                key=f"account_analyst_date_{sig}_{file_date or 'today'}",
                help=("Read from the Analyst file." if file_date else
                      "The file doesn't say when it was run, so this is today. Change it if "
                      "the file was run on another day: the deck's \"as of\" line uses it."))
            gr.attach_vehicles(group, view, run_on)
            g = view["group"]
            st.markdown(f"Of the {g['viewed']:,} vehicles viewed on store sites (each vehicle "
                        f"counted once), {g['sold']:,} have since sold.")
            st.dataframe(pd.DataFrame([
                {"Store": names.get(sid, sid), "Viewed": f["viewed"], "Sold": f["sold"],
                 "New viewed": f["new_viewed"], "New sold": f["new_sold"],
                 "Used viewed": f["used_viewed"], "Used sold": f["used_sold"]}
                for sid, f in view["stores"].items()]), hide_index=True,
                use_container_width=True)
            extra = view["store_sum"]["viewed"] - g["viewed"]
            notes = []
            if extra > 0:
                notes.append(f"Store rows add up to {extra:,} more than the first line: a "
                             f"vehicle viewed on two stores' sites is counted at each.")
            if parsed["joined"]:
                notes.append(f"{parsed['joined']} row{'s' if parsed['joined'] != 1 else ''} in "
                             f"the file joined several addresses; each was split and none is "
                             f"counted as sold.")
            if notes:
                st.caption(" ".join(notes))
            for dealer in parsed["dealers"]:
                if dealer not in chosen:
                    group.checks.append({
                        "kind": "dealer_no_store", "subject": dealer,
                        "text": f"The Analyst file's dealer \"{dealer}\" is not matched to a "
                                f"store, so its vehicles are not counted."})

    st.markdown(f"**{account_stores.line_words(group)}.** "
                f"{group.totals['impressions']:,} impressions, "
                f"{group.totals['rate']:.2%} attributed rate.")
    with st.expander(f"Review before sending ({len(group.checks)})", expanded=bool(group.checks)):
        if not group.checks:
            st.caption("Nothing to review.")
        for check in group.checks:
            st.markdown(app_shell.md_dollars(f"- {check['text']}"))

    month_col, _spacer = st.columns([1, 2])
    with month_col:
        first = min((line.start for line in lines.values() if line.start), default=None)
        default_month = (max(1, (period_end.year - first.year) * 12 + period_end.month
                             - first.month + 1) if first and period_end else 1)
        campaign_month = st.number_input("Month of the campaign", min_value=1, step=1,
                                         value=default_month, key=f"account_month_{sig}")
    whats_next = st.text_area("Next steps (optional)", key=f"account_next_{sig}", height=90,
                              help="One line per next step. Left blank, the deck closes on the "
                                   "takeaways and any standing lines.")

    mismatch_steps = []
    for make in dict.fromkeys(m["make"] for m in mismatches):
        step = account_stores.mismatch_next_step(make)
        if st.checkbox(f"Add to the next steps: \"{step}\"", value=False,
                       key=f"account_mismatch_{sig}_{make}",
                       help="From the review list: a store that sells this make has no audience "
                            "for it in the delivery export."):
            mismatch_steps.append(step)

    dynamic_ad = False
    if master_path_fn is not None:
        dynamic_ad = st.checkbox(
            "Add the Dynamic Video Ads slide after What's Next", value=False,
            key=f"account_dynamic_{sig}",
            help="The Dynamic Video Ad slide from the proposal deck, as it stands today.")

    facts_by_store = group_report_slides.store_facts_for(group)
    take_key = f"account_takeaways_{sig}"
    stamp = hashlib.sha1(json.dumps(
        {sid: group_takeaways.payload(f) for sid, f in facts_by_store.items()},
        sort_keys=True, default=str).encode()).hexdigest()
    live = call_json is not None and (
        not app_shell.test_mode_active()
        or os.environ.get(group_report_page.TAKEAWAYS_LIVE_ENV) == "1")

    def draft_now():
        texts, rejected, error = group_takeaways.draft(
            group.name, group_report_slides.month_label(group), facts_by_store,
            call_json=call_json if live else None, number_check=number_check)
        for sid, why in rejected.items():
            print(f"[account_report] takeaway for {names.get(sid)} set aside: {'; '.join(why)}")
        if error:
            print(f"[account_report] takeaway draft failed: {error}")
        st.session_state[take_key] = {"stamp": stamp, "texts": texts}
        return texts

    stored = st.session_state.get(take_key)
    current = stored["texts"] if stored and stored.get("stamp") == stamp else None
    with st.expander("Store takeaways (optional)", expanded=False):
        st.caption("One or two sentences close each store's page. They are written when you "
                   "generate the report; write them now to read or edit them first.")
        if st.button("Write the store takeaways" if current is None else "Write them again",
                     key=f"account_take_go_{sig}"):
            draft_now()
            st.rerun()
        if current is not None:
            columns = st.columns(2)
            edits = {}
            for i, sid in enumerate(facts_by_store):
                edits[sid] = columns[i % 2].text_area(
                    names[sid], value=current.get(sid, ""), height=110,
                    key=f"account_take_edit_{sig}_{stamp[:8]}_{sid}")
            current = {sid: str(text or "").strip() for sid, text in edits.items()}

    state_key = "account_generated"
    if st.button("Generate report", type="primary", key=f"account_generate_{sig}"):
        template_path, template_warning = template_path_fn()
        if template_warning:
            print(f"[account_report] {template_warning}")
        if not template_path:
            st.error("The report template isn't available right now. Try again in a moment.")
        else:
            safe = "".join(ch if ch.isalnum() else "_" for ch in (group.name or "account"))[:40]
            out_path = Path(db.scratch_dir("group_reports")) / (
                f"{safe}_report_{datetime.now():%Y%m%d_%H%M%S}.pptx")
            try:
                master_path = None
                if dynamic_ad:
                    master_path, master_warning = master_path_fn()
                    if master_warning or not master_path:
                        print(f"[account_report] dynamic ad slide left out: {master_warning}")
                        st.caption("The Dynamic Video Ads slide couldn't be loaded, so the report "
                                   "was built without it.")
                        master_path = None
                takeaways = current if current is not None else draft_now()
                next_lines = gs.whats_next(
                    (whats_next or "").splitlines() + mismatch_steps, polk_planned=False,
                    campaign_month=int(campaign_month),
                    widen=[names[sid] for sid in group.account.get("widen") or ()])
                if account_stores.all_on_one_line(group):
                    # Stores on one line share one ZIP list: no per-store tiers ahead.
                    next_lines = [line for line in next_lines if line != gs.ZIP_TIER_NEXT]
                warnings = group_report_slides.build_group_deck(
                    template_path, group, attribution, delivery, str(out_path),
                    report_title=report_title,
                    whats_next=next_lines,
                    takeaways={sid: text for sid, text in takeaways.items() if text},
                    extras={"sports": None}, lead_with=gs.LEAD_PAGE_VIEWS,
                    dynamic_ad_from=master_path)
            except Exception as exc:                                      # noqa: BLE001
                st.error("The report couldn't be built. Use \"Report an issue\" so it can be "
                         "looked at.")
                st.session_state["last_group_report_failure"] = repr(exc)
                print(f"[account_report] build failed: {exc!r}")
            else:
                for warning in warnings:
                    print(f"[account_report] {warning}")
                st.session_state[state_key] = {"path": str(out_path), "signature": signature}
    generated = st.session_state.get(state_key)
    if generated and generated.get("signature") == signature and Path(generated["path"]).exists():
        with open(generated["path"], "rb") as handle:
            st.download_button("⬇ Download report .pptx", data=handle.read(),
                               file_name=Path(generated["path"]).name, mime=PPTX_MIME,
                               key="account_download")
    return True
