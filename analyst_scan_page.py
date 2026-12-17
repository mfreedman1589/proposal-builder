"""The sold-vehicle scan's panel on the Attribution reports page.

Behind the GROUP_REPORTS flag, and only when the scan engine is installed
and the export has enough vehicle pages. An uploaded Auto-Sales Analyst
facts file always wins: with one loaded, this panel is not shown.

The scan runs in the background (analyst_scan.py); the page reads its
progress and, once done, its stored result. Generate never scans. Stores
whose sites block the scan stay "not scanned" unless the rep ticks them in
the estimate below and spends MarketCheck calls on them.
"""
import os
from datetime import date

import pandas as pd
import streamlit as st

import analyst_import
import analyst_scan as scan
import app_shell
import db

FLAG_ENV = "GROUP_REPORTS"
STUB_ENV = "PROPOSAL_BUILDER_SCAN_STUB"      # test mode only: synthetic sites, no network


def enabled():
    if scan.engine() is None:
        return False
    if app_shell._secret_truthy(os.environ.get(FLAG_ENV, "")):
        return True
    try:
        return app_shell._secret_truthy(st.secrets.get(FLAG_ENV, ""))
    except Exception:                                                     # noqa: BLE001
        return False


def _hooks(by_url):
    """Persistence and network hooks: db.py's and the real network, or (test
    mode with STUB_ENV set) synthetic sites and in-memory storage."""
    if not (app_shell.test_mode_active() and os.environ.get(STUB_ENV) == "1"):
        return {}
    if "_stub" not in _STUB:
        import sys
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).parent / "tests"))
        import analyst_scan_fixture as fx
        import auto_analyst_engine as eng
        import auto_analyst_engine.marketcheck as mc
        mc.time.sleep = lambda s: None
        storage, market = fx.Storage(), fx.StubMarket(list(by_url))
        _STUB["_stub"] = {
            "store": eng.InMemoryStore(),
            "session_factory": lambda: fx.StubSession(market, delay=0.05),
            "load_pages": storage.load_pages, "save_pages": storage.save_pages,
            "save_job": storage.save_job, "fetch_job": storage.fetch_job}
    return _STUB["_stub"]


_STUB = {}


def _config(hooks):
    if hooks:
        return scan.config_from({"MARKETCHECK_KEY": "stub", "ANALYST_SCAN_GAP_SECONDS": "0.05"}.get)
    return scan.config_from(db._secret)


def _start(key, rows, month, config, hooks, report_id, **kw):
    start_hooks = {k: v for k, v in hooks.items() if k != "fetch_job"}
    scan.start(key, rows, month, config, report_id=report_id, **start_hooks, **kw)


def _progress_text(progress):
    done, total = progress.get("done") or 0, progress.get("total") or 0
    if progress.get("message"):
        return progress["message"]
    return f"{done:,} of {total:,} vehicle pages checked" if total else "Starting the scan"


@st.fragment(run_every=2)
def _running(key):
    job = scan.job_for(key)
    if job is None or job.status != "running":
        st.rerun()
        return
    progress = job.progress()
    done, total = progress.get("done") or 0, progress.get("total") or 0
    st.progress(min(1.0, done / total) if total else 0.0, text=_progress_text(progress))
    st.caption("You can keep working on the report. Pages already checked are kept if the "
               "scan is stopped.")
    if st.button("Stop the scan", key=f"scan_stop_{key[:12]}"):
        scan.stop(key)


def _estimate_table(est, result):
    rows = []
    for domain in sorted(est["stores"]):
        store = est["stores"][domain]
        if domain not in (result.get("unscanned") or []):
            continue
        rows.append({
            "Look up": False, "Site": domain, "Viewed vehicles": store["viewed"],
            "Already known": store["cached"],
            "Full inventory (calls)": store["pull_calls"],
            "Per vehicle (calls)": (store["vehicle_calls"] if not store.get("no_vin")
                                    else None),
            "Calls": store["calls"]})
    return pd.DataFrame(rows)


def _lookups(key, rows, month, config, hooks, result, report_id):
    """The pre-spend estimate for the stores the scan could not read, and
    the rep's opt-in."""
    unscanned = result.get("unscanned") or []
    if not unscanned:
        return
    cache_key = f"scan_estimate_{key[:12]}"
    stamp = (result.get("finished_at"), len(result.get("listing_counts") or {}))
    cached = st.session_state.get(cache_key)
    if not cached or cached[0] != stamp:
        cached = (stamp, scan.estimate(result, config, hooks.get("store")))
        st.session_state[cache_key] = cached
    est = cached[1]
    count = len(unscanned)
    st.markdown(f"**{count} site{'s' if count != 1 else ''} blocked the scan.** The deck shows "
                f"\"—\" for {'them' if count != 1 else 'it'} and leaves "
                f"{'them' if count != 1 else 'it'} out of Look-to-Book.")
    if not est or not est.get("stores"):
        return
    if est.get("unavailable") == "no_key":
        st.caption("Market lookups aren't set up for this app, so these sites stay unscanned.")
        return
    if est.get("unavailable") == "ledger":
        st.caption("The monthly lookup count can't be read right now, so no lookups can run.")
        print(f"[analyst_scan] estimate unavailable: {est.get('detail')}")
        return
    frame = _estimate_table(est, result)
    if frame.empty:
        return
    st.caption("Their vehicles can be checked against market listings instead. That uses "
               "MarketCheck calls, so nothing is looked up unless you tick a site.")
    edited = st.data_editor(
        frame, key=f"scan_lookup_{key[:12]}_{stamp[1]}", hide_index=True,
        use_container_width=True,
        disabled=[c for c in frame.columns if c != "Look up"],
        column_config={
            "Full inventory (calls)": st.column_config.NumberColumn(
                help="Pulling the site's whole inventory, 10 listings a call. Blank until the "
                     "site's size is known."),
            "Per vehicle (calls)": st.column_config.NumberColumn(
                help="One lookup for each viewed vehicle not already known. Blank where the "
                     "site's links carry no VIN, so only the full inventory works."),
            "Calls": st.column_config.NumberColumn(help="The cheaper of the two.")})
    left, cap = est.get("calls_left_this_month"), est.get("monthly_cap")
    month_line = (f"{est['calls_this_month']:,} of {cap:,} MarketCheck calls used this month, "
                  f"{left:,} left." if cap else
                  f"{est['calls_this_month']:,} MarketCheck calls used this month.")
    st.caption(f"{month_line} One run stops at {est['run_budget']} calls and keeps what it "
               f"finished.")

    unsized = [d for d, s in est["stores"].items() if s["pull_unknown"] and d in unscanned
               and s["route"] != "cached"]
    if unsized:
        fits = left is None or len(unsized) <= left
        if st.button(f"Check site sizes ({len(unsized)} call{'s' if len(unsized) != 1 else ''})",
                     key=f"scan_sizes_{key[:12]}", disabled=not fits,
                     help="One call per site shows how many vehicles it lists, which prices "
                          "the full-inventory route."):
            report = scan.probe_sizes(key, result, config, unsized, store=hooks.get("store"),
                                      session_factory=hooks.get("session_factory"),
                                      save_job=hooks.get("save_job"))
            if report.get("stop_reason") or report.get("status") != "ran":
                st.session_state[f"scan_note_{key[:12]}"] = (
                    "The size check stopped early. What it learned is kept.")
                print(f"[analyst_scan] size check: {report}")
            st.rerun()

    chosen = [row["Site"] for row in edited.to_dict("records") if row.get("Look up")]
    cost, unknown = scan.selection_cost(est, chosen)
    blocker = None
    if unknown:
        blocker = "Check site sizes first: the cost of a ticked site isn't known yet."
    elif left is not None and cost > left:
        blocker = (f"That is {cost:,} calls and {left:,} are left this month. Untick a site.")
    elif chosen and cost > est["run_budget"]:
        st.caption(f"That is more than one run's {est['run_budget']} calls. The run stops "
                   f"there and keeps what it finished; run it again for the rest.")
    if blocker:
        st.caption(blocker)
    label = (f"Look up {len(chosen)} site{'s' if len(chosen) != 1 else ''} ({cost:,} calls)"
             if chosen else "Look up the ticked sites")
    if st.button(label, key=f"scan_lookup_go_{key[:12]}",
                 disabled=not chosen or bool(blocker) or cost == 0):
        _start(key, rows, month, config, hooks, report_id, marketcheck=set(chosen),
               routes=est.get("routes") or {}, previous=result)
        st.session_state.pop(f"scan_stored_{key[:12]}", None)
        st.rerun()


def _summary(result):
    facts = result.get("facts") or {}
    totals = facts.get("totals") or {}
    part = totals.get("scanned_sites") or {}
    viewed = part.get("vehicles_shopped", totals.get("vehicles_shopped")) or 0
    sold = part.get("vehicles_sold", totals.get("vehicles_sold")) or 0
    coverage = result.get("coverage") or {}
    sites = len([d for d, c in coverage.items() if c.get("vehicles")])
    scanned = sites - len(result.get("unscanned") or [])
    where = (f"on {scanned} of {sites} sites" if sites > 1 else "")
    return (f"**Scan finished.** Of the {viewed:,} vehicles viewed {where}".rstrip()
            + f", {sold:,} have since sold.")


def _store_table(result):
    """Under the group line: every site's viewed and sold vehicles, and the
    vehicle pages the scan could not read."""
    rows = scan.store_rows(result)
    if len(rows) < 2:
        return
    unchecked = sum(r["unchecked"] or 0 for r in rows)
    frame = pd.DataFrame([{
        "Store": r["store"], "Site": r["site"], "Viewed": r["viewed"], "Sold": r["sold"],
        "Pages not checked": r["unchecked"], "Note": r["note"]} for r in rows])
    if not unchecked:
        frame = frame.drop(columns=["Pages not checked"])
    if not any(r["note"] for r in rows):
        frame = frame.drop(columns=["Note"])
    st.dataframe(
        frame, hide_index=True, use_container_width=True,
        column_config={
            "Viewed": st.column_config.NumberColumn(
                format="%d", help="Vehicles your audience viewed on this site."),
            "Sold": st.column_config.NumberColumn(
                format="%d", help="Viewed vehicles no longer listed for sale. Blank where "
                                  "the site could not be scanned."),
            "Pages not checked": st.column_config.NumberColumn(
                format="%d", help="Vehicle pages the scan could not read. They count as "
                                  "viewed, never as sold.")})
    blocked = len(result.get("unscanned") or [])
    if unchecked:
        st.caption(f"{unchecked:,} vehicle page{'s' if unchecked != 1 else ''} could not be "
                   f"read. \"Scan again\" retries them.")
    elif not blocked:
        st.caption("Every vehicle page on every site was checked.")


def _scan_notes(result, names=None, sold=None):
    """Rep-only notes under a finished scan (never in the deck): what to look
    at on the dealer's site before sending, then what the scan rechecked.
    `sold` is each store's sold figure as the table above shows it."""
    notes = scan.scan_notes(result, names, sold)
    for line in notes["check"]:
        st.warning(app_shell.md_dollars(line))
    for line in notes["info"]:
        st.caption(app_shell.md_dollars(line))


def _group_view(key, rows, result, group, hooks):
    """The report's own vehicle figures for a group (analyst_scan.
    vehicle_view), or None when the stored scan's pages are gone and a
    rescan is needed. Cached for the stored result."""
    cache_key = f"scan_view_{key[:12]}"
    stamp = (result.get("finished_at"), tuple(sorted(group["store_sites"].items())),
             tuple(group["group_sites"]))
    cached = st.session_state.get(cache_key)
    if cached and cached[0] == stamp:
        return cached[1]
    pages = scan.result_pages(result, rows, hooks.get("load_pages"))
    view = (scan.vehicle_view(pages, group["store_sites"], group["group_sites"])
            if pages is not None else None)
    st.session_state[cache_key] = (stamp, view)
    return view


def _group_table(view, group, result):
    """The deduped group line, then every store by the same rules as the
    deck: each store counts every vehicle viewed on its own site."""
    g = view["group"]
    st.markdown(f"**Scan finished.** Of the {g['viewed']:,} vehicles viewed on store sites "
                f"(each vehicle counted once), {g['sold']:,} have since sold.")
    names = group.get("names") or {}
    rows = [{"Store": names.get(sid, sid), "Viewed": f["viewed"], "Sold": f["sold"],
             "New viewed": f["new_viewed"], "New sold": f["new_sold"],
             "Used viewed": f["used_viewed"], "Used sold": f["used_sold"],
             "Pages not checked": f["unread"]}
            for sid, f in view["stores"].items()]
    rows.sort(key=lambda r: -r["Viewed"])
    frame = pd.DataFrame(rows)
    if not frame.empty and not frame["Pages not checked"].any():
        frame = frame.drop(columns=["Pages not checked"])
    if not frame.empty:
        st.dataframe(frame, hide_index=True, use_container_width=True)
    notes = []
    extra = view["store_sum"]["viewed"] - g["viewed"]
    if extra > 0:
        notes.append(f"Store rows add up to {extra:,} more than the group line: a vehicle "
                     f"viewed on two stores' sites is counted at each.")
    for domain, site in (view.get("group_sites") or {}).items():
        notes.append(f"{domain} is the group's own site: {site['viewed']:,} "
                     f"vehicle{'s' if site['viewed'] != 1 else ''} viewed, "
                     f"and no sold figure.")
    failed = [d for d in view.get("failed") or [] if d not in (view.get("group_sites") or {})]
    if failed:
        notes.append(f"Every vehicle page on {', '.join(failed)} read as sold, so that check "
                     f"is treated as failed and the site shows no sold figure.")
    if notes:
        st.caption(" ".join(notes))


def render(by_url, period_end, *, uploaded=None, report_id="Report", group=None,
           period_start=None):
    """Render the panel and return the scan's parsed facts (the dict an
    uploaded Analyst file parses to), or None when there is no finished
    scan or an uploaded file is in use.

    `group` ({"store_sites": {domain: store id}, "group_sites": [domain],
    "names": {store id: name}}) switches the panel to a group report's own
    rules; it then returns {"view", "scanned_on"} (or None), and an uploaded
    Analyst file is not used."""
    if (uploaded and group is None) or not enabled():
        return None
    if not by_url or not isinstance(period_end, date):
        return None
    hooks = _hooks(by_url)
    month = (period_end.year, period_end.month)
    key = scan.scan_key(by_url, month)
    rows_key = f"scan_rows_{key[:12]}"
    if rows_key not in st.session_state:
        st.session_state[rows_key] = scan.prepare(by_url)
    rows = st.session_state[rows_key]
    if rows is None:
        return None
    config = _config(hooks)

    stored_key = f"scan_stored_{key[:12]}"
    state = None
    if scan.job_for(key) is None:
        if stored_key not in st.session_state:
            st.session_state[stored_key] = scan.stored(key, hooks.get("fetch_job"))
        state = st.session_state[stored_key]
    else:
        state = scan.stored(key)
    status = (state or {}).get("status")
    result = (state or {}).get("result") or None
    pages, sites = scan.scan_size(rows)

    # No scan for a campaign-to-date report or a period that ended more than
    # 30 days ago: no button, one line saying why. A scan that finished while
    # the period was current is still shown.
    offered, reason = scan.scan_availability(period_start, period_end)
    if not offered and (period_start and (period_end - period_start).days
                        > scan.SCAN_MAX_PERIOD_DAYS or status not in ("done", "running")):
        st.divider()
        st.subheader("Sold vehicles")
        st.caption(reason)
        return None

    st.divider()
    st.subheader("Sold vehicles")
    note = st.session_state.pop(f"scan_note_{key[:12]}", None)
    if note:
        st.caption(note)
    if status == "running":
        _running(key)
    elif status == "done" and result and result.get("facts") and group is not None:
        if uploaded:
            st.caption("A group report uses this scan, not the uploaded Auto-Sales Analyst "
                       "file: the file has no vehicle-level detail to count each vehicle once.")
        view = _group_view(key, rows, result, group, hooks)
        if view is None:
            st.markdown("**Rescan needed.** This scan was stored without its vehicle pages, "
                        "so the group's figures can't be recomputed. \"Scan again\" rebuilds "
                        "them.")
        else:
            _group_table(view, group, result)
            store_names = group.get("names") or {}
            _scan_notes(result, {d: store_names.get(sid, sid)
                                 for d, sid in group["store_sites"].items()},
                        {store_names.get(sid, sid): f["sold"]
                         for sid, f in view["stores"].items()})
    elif status == "done" and result and result.get("facts"):
        st.markdown(_summary(result))
        _store_table(result)
        table_rows = scan.store_rows(result)
        _scan_notes(result, {r["site"]: r["store"] for r in table_rows},
                    {r["store"]: r["sold"] for r in table_rows})
        _lookups(key, rows, month, config, hooks, result, report_id)
        if st.button("Scan again", key=f"scan_again_{key[:12]}",
                     help="Checks every page that isn't known to be sold again, including "
                          "sites that blocked the last scan."):
            _start(key, rows, month, config, hooks, report_id, retry_unreached=True)
            st.session_state.pop(stored_key, None)
            st.rerun()
    else:
        if status in ("stopped", "interrupted", "failed"):
            st.caption("The scan stopped before it finished. The pages it checked are kept."
                       if status != "failed" else
                       "The scan ran into a problem. The pages it checked are kept. Use "
                       "\"Report an issue\" if it happens again.")
            label = "Resume the scan"
        else:
            st.caption(f"Checks the {pages:,} vehicle pages your audience viewed on "
                       f"{sites} site{'s' if sites != 1 else ''} to see which have since sold. "
                       f"It runs in the background while you work. Or upload an Auto-Sales "
                       f"Analyst file instead.")
            label = "Scan for sold vehicles"
        if st.button(label, key=f"scan_start_{key[:12]}"):
            _start(key, rows, month, config, hooks, report_id, previous=result)
            st.session_state.pop(stored_key, None)
            st.rerun()

    if not (result and result.get("facts")):
        return None
    if group is not None:
        view = _group_view(key, rows, result, group, hooks) if status == "done" else None
        return ({"view": view, "scanned_on": str(result.get("finished_at") or "")[:10]}
                if view else None)
    parsed_key = f"scan_parsed_{key[:12]}"
    cached = st.session_state.get(parsed_key)
    if not cached or cached[0] != result.get("finished_at"):
        try:
            parsed = analyst_import.parse_analyst_facts(scan.facts_bytes(result))
        except analyst_import.AnalystParseError as exc:
            print(f"[analyst_scan] facts not usable: {exc}")
            parsed = None
        cached = (result.get("finished_at"), parsed)
        st.session_state[parsed_key] = cached
    return cached[1]
