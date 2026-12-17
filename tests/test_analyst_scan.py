"""The built-in sold-vehicle scan (analyst_scan.py) on synthetic dealer sites
and a stubbed MarketCheck: no network.

What is held here: a scan spends nothing on MarketCheck by itself; a store
whose site blocks the scan is marked not scanned (never zero sold); the same
input a second time fetches no page and spends no call; a stopped scan keeps
its pages; a lookup spends only on the stores chosen, the cheaper route, and
never past the monthly cap; sold answers never expire.

    python tests/test_analyst_scan.py

Needs the scan engine (auto_analyst_engine); SKIPs without it.
"""
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import analyst_scan as scan                                              # noqa: E402

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}{'  -- ' + str(detail) if detail else ''}")
        failures.append(label)


eng = scan.engine()
if eng is None:
    print("SKIP: auto_analyst_engine is not installed")
    sys.exit(0)

import auto_analyst_engine.marketcheck as _mc                            # noqa: E402
import analyst_import                                                    # noqa: E402
import analyst_scan_fixture as fx                                        # noqa: E402

_mc.time.sleep = lambda s: None          # the governor paces each call by 0.22s


def config(**kw):
    base = {"MARKETCHECK_KEY": "test-key", "ANALYST_SCAN_GAP_SECONDS": "0"}
    base.update(kw)
    return scan.config_from(base.get)


def run(storage, store, session, *, marketcheck=None, routes=None, previous=None, cfg=None,
        fresh_process=False, **kw):
    if fresh_process:
        scan._JOBS.clear()
    rows = scan.prepare(fx.by_url())
    key = scan.scan_key(fx.by_url(), fx.MONTH)
    job = scan.start(key, rows, fx.MONTH, cfg or config(), report_id="QA-TEST Motors",
                     marketcheck=marketcheck, routes=routes, store=store,
                     session_factory=lambda: session, load_pages=storage.load_pages,
                     save_pages=storage.save_pages, save_job=storage.save_job,
                     previous=previous, wait=True, **kw)
    return key, job


def sites(result):
    return {s["domain"]: s for s in result["facts"]["sites"]}


def check_settings():
    print("\nSettings")
    cfg = scan.config_from({}.get)
    check("free-tier MarketCheck defaults",
          (cfg.marketcheck_key, cfg.page_size, cfg.page_cap, cfg.budget, cfg.monthly_cap)
          == (None, 10, 500, 75, 450), cfg)
    check("dealerships endpoint by default",
          cfg.marketcheck_endpoint == "https://api.marketcheck.com/v2/dealerships/inventory")
    check("polite per-site defaults", (cfg.per_domain_concurrency, cfg.per_domain_min_gap_seconds,
                                        cfg.blocked_domain_breaker, cfg.max_workers)
          == (4, 0.15, 8, 30), cfg)
    check("a run never continues past its budget on its own", cfg.auto_passes() == 1)
    cfg = scan.config_from({"MARKETCHECK_BUDGET": "20", "ANALYST_SCAN_PER_SITE": "2"}.get)
    check("settings override the defaults", (cfg.budget, cfg.per_domain_concurrency) == (20, 2))


def check_page_rules():
    print("\nPage cache rules")
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    old = (now - timedelta(days=400)).isoformat()
    check("a sold page never expires", scan.page_is_fresh("SOLD (404)", old, now))
    check("an available page is trusted 7 days",
          scan.page_is_fresh("Available", (now - timedelta(days=6)).isoformat(), now)
          and not scan.page_is_fresh("Available", (now - timedelta(days=8)).isoformat(), now))
    check("an unreachable page is retried after a day",
          scan.page_is_fresh("ERROR (403)", (now - timedelta(hours=20)).isoformat(), now)
          and not scan.page_is_fresh("ERROR (403)", (now - timedelta(hours=30)).isoformat(), now))
    check("too few vehicle pages: no scan offered",
          scan.prepare({u: 3 for u in fx.OPEN_PAGES[:5]}) is None)
    check("the scan is identified by its input",
          scan.scan_key(fx.by_url(), fx.MONTH) == scan.scan_key(dict(reversed(fx.by_url().items())),
                                                               fx.MONTH)
          and scan.scan_key(fx.by_url(), fx.MONTH) != scan.scan_key(fx.by_url(7), fx.MONTH)
          and scan.scan_key(fx.by_url(), fx.MONTH) != scan.scan_key(fx.by_url(), (2026, 12)))


def check_listing_id_vehicles():
    """A page with no VIN is keyed on its listing ID (the engine's rule), so
    one car is one vehicle across /used and /cpo and across sister stores."""
    print("\nListing-ID vehicles")
    one, two = "qa-test-one.test", "qa-test-two.test"
    vin = "1HGTESTVH00000001"
    urls = [f"https://www.{one}/used/2023-make-model-0a1b2c3d4e5f",
            f"https://www.{one}/cpo/2023-make-model-0a1b2c3d4e5f",
            f"https://www.{two}/used/2023-make-model-0a1b2c3d4e5f",
            f"https://www.{two}/used/2022-make-model-bbbbbbbbbbbb",
            f"https://www.{two}/inventory/used-2022-make-model/123/",
            f"https://www.{one}/used/make-model-cccccccccccc",
            f"https://www.{one}/new/2025-make-model-dddddddddddd"]
    statuses = ["SOLD (404 Error)"] * 6 + ["Available"]
    pages = scan.vehicle_pages(urls, [5, 2, 3, 1, 1, 1, 4], statuses, [""] * 6 + [vin])
    keys = [p[1] for p in pages]
    check("a listing-ID page with no VIN is keyed on its listing ID",
          keys[:4] == ["LID:0a1b2c3d4e5f"] * 3 + ["LID:bbbbbbbbbbbb"], keys)
    check("any other link keeps no key, and a VIN always wins",
          keys[4:] == ["", "", vin], keys)
    view = scan.vehicle_view(pages, {one: "one", two: "two"})
    check("the group counts the car once", (view["group"]["viewed"], view["group"]["sold"]) == (5, 4),
          view["group"])
    check("each store counts the car on its own site, once across /used and /cpo",
          (view["stores"]["one"]["viewed"], view["stores"]["one"]["sold"]) == (3, 2)
          and (view["stores"]["two"]["viewed"], view["stores"]["two"]["sold"]) == (3, 3),
          view["stores"])
    check("store rows above the group are flagged",
          view["stores_exceed_group"] is True and view["store_sum"] == {"viewed": 6, "sold": 5},
          view["store_sum"])
    check("a listing-ID vehicle is still counted as having no VIN", view["group"]["no_vin"] == 4,
          view["group"]["no_vin"])


def check_scan_notes():
    """The rep's notes under a finished scan: the spot-check flag for a
    listing-ID site whose sales rest on "page not found", and what the scan
    rechecked. Plain sentences; a scan with nothing to say says nothing."""
    print("\nScan notes for the rep")
    import pandas as pd
    one, two = "qa-test-one.test", "qa-test-two.test"
    frame = pd.DataFrame({
        "Page Url": [f"https://www.{one}/used/2023-make-model-{i:012x}" for i in range(1, 5)]
                    + [f"https://www.{two}/inventory/used-2022-make-model/{i}/" for i in range(3)],
        "Attributed Unique Visitors": [4, 3, 2, 1, 3, 2, 1],
        "Category": ["Used VDP"] * 7,
        "Sold_Status": ["SOLD (404 Error)"] * 3 + ["Available"] + ["SOLD (404 Error)"] * 3,
        "VIN": [""] * 7})
    frame["Is Sold"] = frame["Sold_Status"].str.startswith("SOLD")
    flags = scan.spot_checks(eng, frame)
    check("only the listing-ID site has a count, and the count is all that is kept",
          flags == [{"site": one, "not_found_no_vin": 3}], flags)
    pages = scan._frame_pages(eng, frame)
    view = scan.vehicle_view(pages, {one: "one", two: "two"})
    rows = {"QA-TEST One": view["stores"]["one"]["sold"], two: view["stores"]["two"]["sold"]}
    result = {"spot_check": flags,
              "summary": {"recheck": {"used": 300, "flipped": 4, "refused": 1, "over_limit": 12,
                                      "limit": 300}}}
    notes = scan.scan_notes(result, {one: "QA-TEST One"}, rows)
    check("the flag names the store, and its sold figure is the store row's own",
          len(notes["check"]) == 2 and rows["QA-TEST One"] == 3 and notes["check"][0].startswith(
              "Open a few sold vehicles on this store's site before sending: QA-TEST One "
              "(3 of 3 sold). Most of its sold vehicles are pages"), notes["check"])
    check("the same counts against a bigger row: the flag quotes the row, or drops out",
          "(3 of 5 sold)" in scan.scan_notes(result, {one: "QA-TEST One"},
                                             {"QA-TEST One": 5})["check"][0]
          and len(scan.scan_notes(result, {one: "QA-TEST One"}, {"QA-TEST One": 6})["check"]) == 1)
    check("a count can never exceed the row it is quoted against",
          "(2 of 2 sold)" in scan.scan_notes(result, {one: "QA-TEST One"},
                                             {"QA-TEST One": 2})["check"][0])
    check("a store with no row figure is never flagged",
          len(scan.scan_notes(result, {one: "QA-TEST One"})["check"]) == 1)
    both = scan.scan_notes({"spot_check": flags + [{"site": two, "not_found_no_vin": 5}]},
                           {one: "QA-TEST One"}, {"QA-TEST One": 3, two: 6})
    check("several flagged stores are one line, not one each",
          len(both["check"]) == 1 and "these stores' sites before sending: QA-TEST One (3 of 3 "
          "sold), " + two + " (5 of 6 sold). Most of their" in both["check"][0], both["check"])
    shared = scan.scan_notes({"spot_check": [{"site": one, "not_found_no_vin": 2},
                                             {"site": two, "not_found_no_vin": 2}]},
                             {one: "QA-TEST Both", two: "QA-TEST Both"}, {"QA-TEST Both": 5})
    check("a store with two sites is one flag, its sites' counts added",
          len(shared["check"]) == 1 and "QA-TEST Both (4 of 5 sold)" in shared["check"][0],
          shared["check"])
    check("the recheck line gives the count and how many were still for sale",
          notes["info"] == ['300 vehicle pages that came back "page not found" were checked again '
                            "at the site's other used or certified address: 4 are still for sale "
                            "and not counted as sold."], notes["info"])
    check("pages past the limit are named with the limit",
          notes["check"][1].startswith("12 vehicle pages") and "up to 300 per report" in
          notes["check"][1], notes["check"][1])
    quiet = scan.scan_notes({"summary": {"recheck": {"used": 0, "flipped": 0, "over_limit": 0}}})
    check("nothing rechecked and nothing flagged: no notes", quiet == {"check": [], "info": []},
          quiet)
    check("a scan stored before the notes existed shows none",
          scan.scan_notes({"facts": {}}) == {"check": [], "info": []})
    one_page = scan.scan_notes({"summary": {"recheck": {"used": 1, "flipped": 0}}})["info"]
    check("one page reads as one page", one_page == [
        "1 vehicle page that came back \"page not found\" was checked again at the site's other "
        "used or certified address, and none turned out to be still for sale."], one_page)


def check_scan_and_rerun():
    print("\nA scan, then the same input again")
    storage, store, market = fx.Storage(), eng.InMemoryStore(), fx.MarketCheck()
    session = fx.Session(market)
    key, job = run(storage, store, session, fresh_process=True)
    result = job.result
    check("the scan finishes", job.status == "done", job.error)
    check("nothing is spent on MarketCheck by a scan", market.calls == 0
          and store.calls_this_month() == 0)
    by = sites(result)
    check("the open store is scanned", by[fx.OPEN]["data_status"] == "ok", by[fx.OPEN])
    check("both blocked stores are marked not scanned",
          by[fx.BLOCKED]["data_status"] == by[fx.BLOCKED_2]["data_status"] == scan.NOT_SCANNED
          and result["unscanned"] == sorted([fx.BLOCKED, fx.BLOCKED_2]), result["unscanned"])
    blocks = result["facts"]["by_site"]
    open_block = blocks[by[fx.OPEN]["site_id"]]
    check("open store: 12 viewed, 4 sold",
          (open_block["vehicles_shopped"], open_block["vehicles_sold"]) == (12, 4), open_block)
    parsed = analyst_import.parse_analyst_facts(scan.facts_bytes(result))
    check("the facts read as an Analyst file", parsed["period_start"] == "2026-11-01"
          and len(parsed["sites"]) == 3, parsed.get("period_start"))
    unscanned = [s["site_id"] for s in parsed["sites"] if s["domain"] != fx.OPEN]
    check("a not-scanned store has no vehicle figures to show",
          not any(analyst_import.store_has_vehicle_data(parsed, sid, parsed["by_site"][sid])
                  for sid in unscanned)
          and analyst_import.store_has_vehicle_data(
              parsed, by[fx.OPEN]["site_id"], parsed["by_site"][by[fx.OPEN]["site_id"]]))
    table = {r["site"]: r for r in scan.store_rows(result)}
    check("the per-store table has a row for each of the three sites", len(table) == 3, table)
    check("... the open store's row: 12 viewed, 4 sold, nothing unchecked",
          (table[fx.OPEN]["viewed"], table[fx.OPEN]["sold"], table[fx.OPEN]["unchecked"],
           table[fx.OPEN]["note"]) == (12, 4, 0, ""), table[fx.OPEN])
    check("... a blocked store's row has no sold figure, never a zero, and says why",
          all(table[d]["sold"] is None and table[d]["note"] == "Blocked the scan"
              and table[d]["unchecked"] > 0 and table[d]["viewed"] for d in (fx.BLOCKED, fx.BLOCKED_2)),
          [table[fx.BLOCKED], table[fx.BLOCKED_2]])
    by_hand = scan.store_rows({
        "coverage": {"a.example": {"vehicles": 10, "unchecked": 1}},
        "facts": {"sites": [{"domain": "a.example", "site_id": "a", "dealer_name": "QA-TEST A",
                             "data_status": "ok"},
                            {"domain": "b.example", "site_id": "b", "dealer_name": "QA-TEST B",
                             "data_status": "no_vehicle_data"}],
                  "by_site": {"a": {"vehicles_shopped": 9, "vehicles_sold": 3},
                              "b": {"vehicles_shopped": None, "vehicles_sold": None}}}})
    check("... a page that could not be read is counted on its store's row; a site with no "
          "vehicle pages shows no figures",
          [(r["store"], r["viewed"], r["sold"], r["unchecked"], r["note"]) for r in by_hand]
          == [("QA-TEST A", 9, 3, 1, "Some pages could not be read"),
              ("QA-TEST B", None, None, 0, "No vehicle pages in the export")], by_hand)
    check("the blocked stores' vehicles are kept for the estimate",
          {d: len(v) for d, v in result["blocked"].items()} == {fx.BLOCKED: 12, fx.BLOCKED_2: 14},
          result["blocked"])
    limit = 8 * 2 + len(fx.OPEN_PAGES) + 2     # plus a homepage per unnamed site
    check("a blocked site is left alone after 8 refusals",
          sum(1 for u in session.fetched if fx.BLOCKED in u and "/inventory/" in u) <= 8
          and len(session.fetched) <= limit, len(session.fetched))
    check("the finished scan is stored", storage.jobs[key]["status"] == "done"
          and scan.stored(key, storage.fetch_job)["status"] == "done")

    again = fx.Session(market)
    _key, job2 = run(storage, store, again, fresh_process=True)
    vehicle_fetches = [u for u in again.fetched if "/inventory/" in u]
    check("second run of the same input fetches no vehicle page", vehicle_fetches == [],
          len(vehicle_fetches))
    check("second run: 0 MarketCheck calls", market.calls == 0)
    check("second run: same facts", job2.result["facts"]["by_site"] == result["facts"]["by_site"]
          and job2.result["facts"]["totals"] == result["facts"]["totals"]
          and job2.result["unscanned"] == result["unscanned"])
    check("second run: same VINs without the pages",
          sorted(v["vin"] for v in job2.result["facts"]["by_site"][by[fx.OPEN]["site_id"]]
                 .get("sold_vehicles", []) if v.get("vin"))
          == sorted(v["vin"] for v in open_block.get("sold_vehicles", []) if v.get("vin")))
    return storage, store, market, result


def check_stop_and_resume():
    print("\nA scan stopped part-way")
    storage, store, market = fx.Storage(), eng.InMemoryStore(), fx.MarketCheck()
    scan._JOBS.clear()
    rows = scan.prepare(fx.by_url())
    key = scan.scan_key(fx.by_url(), fx.MONTH)
    stop = threading.Event()
    session = fx.Session(market, stop_after=5, stop_event=stop)
    cfg = config(ANALYST_SCAN_WORKERS="1", ANALYST_SCAN_PER_SITE="1")
    job = scan.start(key, rows, fx.MONTH, cfg, store=store, session_factory=lambda: session,
                     load_pages=storage.load_pages, save_pages=storage.save_pages,
                     save_job=storage.save_job)
    stop.wait(20)
    scan.stop(key)
    job.thread.join(30)
    check("the scan stops when asked", job.status == "stopped", job.status)
    kept = len([u for u in storage.pages if "/inventory/" in u])
    check("the pages it finished are kept", 0 < kept < 38, kept)
    scan._JOBS.clear()
    check("a scan cut off by a restart reads as interrupted",
          scan.stored(key, lambda k: ({"status": "running", "progress": {}, "result": {}}, None))
          ["status"] == "interrupted")
    resumed = fx.Session(market)
    _key, job2 = run(storage, store, resumed)
    refetched = set(resumed.fetched) & {u for u, e in storage.pages.items()} & set(session.fetched)
    check("resuming finishes the scan", job2.status == "done", job2.error)
    check("resuming fetches no page twice", not refetched, sorted(refetched)[:3])
    fresh_storage = fx.Storage()
    _key, cold = run(fresh_storage, eng.InMemoryStore(), fx.Session(market), fresh_process=True)
    check("a resumed scan ends where a clean one does",
          job2.result["facts"]["totals"] == cold.result["facts"]["totals"]
          and job2.result["unscanned"] == cold.result["unscanned"])


def check_estimate_and_lookup(storage, store, market, result):
    print("\nThe pre-spend estimate")
    key = scan.scan_key(fx.by_url(), fx.MONTH)
    cfg = config()
    est = scan.estimate(result, cfg, store)
    east, kia = est["stores"][fx.BLOCKED], est["stores"][fx.BLOCKED_2]
    check("per-vehicle route priced per store", (east["vehicle_calls"], kia["vehicle_calls"])
          == (12, 14), (east, kia))
    check("the pull route is unknown until the store's size is known",
          east["pull_unknown"] and east["pull_calls"] is None)
    check("calls left this month are stated", (est["calls_this_month"], est["monthly_cap"],
                                               est["calls_left_this_month"]) == (0, 450, 450))
    report = scan.probe_sizes(key, result, cfg, [fx.BLOCKED, fx.BLOCKED_2], store=store,
                              session_factory=lambda: fx.Session(market),
                              save_job=storage.save_job)
    check("learning store sizes costs one call a store", report["calls_used"] == 2
          and market.calls == 2 and store.calls_this_month() == 2, report)
    est = scan.estimate(result, cfg, store)
    east, kia = est["stores"][fx.BLOCKED], est["stores"][fx.BLOCKED_2]
    size = len(market.inventory[fx.BLOCKED])
    check("both routes priced: pull = listings / 10, rounded up",
          east["pull_calls"] == -(-size // 10) and east["listing_count"] == size, east)
    check("the cheaper route is chosen",
          east["calls"] == min(east["pull_calls"], east["vehicle_calls"])
          and kia["calls"] == min(kia["pull_calls"], kia["vehicle_calls"]), (east, kia))
    cost, unknown = scan.selection_cost(est, [fx.BLOCKED])
    check("a selection's cost is its stores plus one reachability call",
          cost == east["calls"] + 1 and unknown == [], cost)
    check("nothing selected costs nothing", scan.selection_cost(est, []) == (0, []))
    no_key = scan.estimate(result, config(MARKETCHECK_KEY=""), store)
    check("no key: the estimate says lookups aren't set up", no_key["unavailable"] == "no_key")

    print("\nLooking up one chosen store")
    before_calls = market.calls
    session = fx.Session(market)
    _key, job = run(storage, store, session, marketcheck={fx.BLOCKED}, routes=est["routes"],
                    previous=result)
    looked = job.result
    spent = market.calls - before_calls
    by = sites(looked)
    check("no page is fetched for the lookup", [u for u in session.fetched if "/inventory/" in u]
          == [], len(session.fetched))
    check("the chosen store is now scanned, the other still not",
          by[fx.BLOCKED]["data_status"] == "ok"
          and by[fx.BLOCKED_2]["data_status"] == scan.NOT_SCANNED, looked["unscanned"])
    listed = market.listed(fx.BLOCKED)
    expect_sold = sum(1 for i in range(12) if fx.vin(100 + i) not in listed)
    block = looked["facts"]["by_site"][by[fx.BLOCKED]["site_id"]]
    check("its sold count is what MarketCheck no longer lists",
          (block["vehicles_shopped"], block["vehicles_sold"]) == (12, expect_sold), block)
    check("the spend is within the estimate and on the ledger",
          0 < spent <= cost and store.calls_this_month() == 2 + spent, (spent, cost))
    check("only the chosen store was charged",
          set(looked["summary"]["marketcheck"]["calls_by_domain"]) == {fx.BLOCKED},
          looked["summary"]["marketcheck"]["calls_by_domain"])
    check("the other store can still be looked up later", fx.BLOCKED_2 in looked["blocked"])

    before_calls = market.calls
    _key, job = run(storage, store, fx.Session(market), marketcheck={fx.BLOCKED},
                    routes=est["routes"], previous=looked, fresh_process=True)
    check("the same lookup again: 0 calls", market.calls == before_calls
          and sites(job.result)[fx.BLOCKED]["data_status"] == "ok", market.calls - before_calls)
    est2 = scan.estimate(job.result, cfg, store)
    check("the estimate no longer charges the finished store",
          est2["stores"][fx.BLOCKED]["calls"] == 0, est2["stores"][fx.BLOCKED])

    print("\nThe monthly cap")
    store.record_calls(450)
    before_calls = market.calls
    _key, job = run(storage, store, fx.Session(market), marketcheck={fx.BLOCKED_2},
                    routes=est["routes"], previous=looked, fresh_process=True)
    check("at the cap nothing is sent", market.calls == before_calls, market.calls - before_calls)
    check("and the store stays not scanned",
          sites(job.result)[fx.BLOCKED_2]["data_status"] == scan.NOT_SCANNED)
    check("the stop is reported as the monthly cap",
          job.result["summary"]["marketcheck"]["stop_reason"] == "monthly",
          job.result["summary"]["marketcheck"])

    class Broken(eng.InMemoryStore):
        def calls_this_month(self):
            raise RuntimeError("down")

    market2 = fx.MarketCheck()
    _key, job = run(fx.Storage(), Broken(), fx.Session(market2), marketcheck={fx.BLOCKED},
                    fresh_process=True)
    check("an unreadable call count spends nothing", market2.calls == 0
          and job.result["summary"]["marketcheck"]["status"] == "ledger_unavailable")


def check_budget_stop():
    print("\nA budget stop keeps its work")
    storage, store, market = fx.Storage(), eng.InMemoryStore(), fx.MarketCheck(filler=60)
    _key, first = run(storage, store, fx.Session(market), fresh_process=True)
    cfg = config(MARKETCHECK_BUDGET="4")
    routes = {fx.BLOCKED: "vehicles", fx.BLOCKED_2: "vehicles"}
    _key, job = run(storage, store, fx.Session(market), marketcheck={fx.BLOCKED, fx.BLOCKED_2},
                    routes=routes, previous=first.result, cfg=cfg)
    summary = job.result["summary"]["marketcheck"]
    check("the run stops at its budget and does not continue on its own",
          market.calls == 4 and summary["stop_reason"] == "budget" and summary["passes"] == 1,
          summary)
    spent = market.calls
    _key, job = run(storage, store, fx.Session(market), marketcheck={fx.BLOCKED, fx.BLOCKED_2},
                    routes=routes, previous=job.result, cfg=config(), fresh_process=True)
    total_cold = 12 + 14 + 1
    check("the next run spends only on vehicles it has not seen",
          0 < market.calls - spent < total_cold, market.calls - spent)
    check("and finishes both stores", job.result["unscanned"] == [], job.result["unscanned"])


if __name__ == "__main__":
    check_settings()
    check_page_rules()
    check_listing_id_vehicles()
    check_scan_notes()
    state = check_scan_and_rerun()
    check_stop_and_resume()
    check_estimate_and_lookup(*state)
    check_budget_stop()
    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        sys.exit(1)
    print("ALL PASS")
