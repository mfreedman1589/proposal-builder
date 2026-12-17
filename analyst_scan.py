"""The built-in sold-vehicle scan: the Auto-Sales Analyst's engine
(auto_analyst_engine, pinned in requirements.txt) run as a background job.

No Streamlit here. A scan is identified by its input (the page visits and the
report month), runs on its own thread so the page stays usable, and keeps
three kinds of memory:

- each page's last result (`PageCache`, table analyst_page_cache): a page is
  never fetched twice, and a scan that was interrupted picks up where it
  stopped. A page found SOLD is kept with no expiry; an available one for 7
  days; one that could not be reached for a day.
- the finished scan (table analyst_scan_jobs), so Generate never rescans.
- the MarketCheck call count and inventory cache it SHARES with the Analyst
  app (`SharedStore`): one monthly cap for both apps.

MarketCheck is never spent by a scan on its own. Stores whose sites block the
scan are reported as not scanned; `estimate()` prices looking them up (both
routes per store, the cheaper chosen) and `start(..., marketcheck=...)` spends
only on the stores the rep ticked, one budget pass, never past the monthly cap.
"""
import hashlib
import json
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import db

APP_NAME = "proposal-builder"
ACTIVE_DAYS = 7           # an available page / active vehicle is trusted this long
ERROR_DAYS = 1            # a page that could not be reached is retried after this
NOT_SCANNED = "not_scanned"
NAME_ROW = "dealer-name:"  # a page-cache row holding the name a site's pages gave for its dealer
UNCHECKED_SHARE = 0.2     # more of a site's vehicle pages unchecked than this: not scanned
MIN_VEHICLE_PAGES = 10    # fewer vehicle pages than this: no scan is offered
SETTINGS = {              # secret name -> (EngineConfig field, cast)
    "MARKETCHECK_KEY": ("marketcheck_key", str),
    "MARKETCHECK_ENDPOINT": ("marketcheck_endpoint", str),
    "MARKETCHECK_PAGE_SIZE": ("page_size", int),
    "MARKETCHECK_PAGE_CAP": ("page_cap", int),
    "MARKETCHECK_BUDGET": ("budget", int),
    "MARKETCHECK_MONTHLY_CAP": ("monthly_cap", int),
    "ANALYST_SCAN_PER_SITE": ("per_domain_concurrency", int),
    "ANALYST_SCAN_GAP_SECONDS": ("per_domain_min_gap_seconds", float),
    "ANALYST_SCAN_BLOCK_LIMIT": ("blocked_domain_breaker", int),
    "ANALYST_SCAN_WORKERS": ("max_workers", int),
}


def engine():
    """The engine module, or None when it isn't installed (the scan is then
    not offered and the upload route is the only one)."""
    try:
        import auto_analyst_engine
        return auto_analyst_engine
    except Exception:                                                     # noqa: BLE001
        return None


def config_from(get):
    """An EngineConfig from the app's settings (`get(name)` -> value or None).
    Defaults are the engine's: the free-tier MarketCheck values and the polite
    per-site limits. A run never continues past its budget on its own."""
    eng = engine()
    values = {}
    for name, (field, cast) in SETTINGS.items():
        raw = get(name)
        if raw in (None, ""):
            continue
        try:
            values[field] = cast(raw)
        except (TypeError, ValueError):
            continue
    values["auto_continue"] = 0
    values["cache_days"] = ACTIVE_DAYS
    return eng.EngineConfig(**values)


def _domain(url):
    text = str(url or "").split("//", 1)[-1].split("/", 1)[0].lower()
    return text[4:] if text.startswith("www.") else text


def scan_key(by_url, month):
    """The scan's identity: its page visits and report month."""
    digest = hashlib.sha1()
    digest.update(f"{month[0]}-{month[1]:02d}".encode())
    for url in sorted(by_url or {}):
        digest.update(f"\n{url}\t{int(by_url[url] or 0)}".encode("utf-8"))
    return digest.hexdigest()


def prepare(by_url):
    """The engine's rows for these page visits, or None when there is too
    little to scan."""
    eng = engine()
    if eng is None or not by_url:
        return None
    import pandas as pd
    frame = pd.DataFrame({"Page Url": list(by_url),
                          "Attributed Unique Visitors": [int(v or 0) for v in by_url.values()]})
    try:
        prepared = eng.prepare_page_visits(frame)
    except Exception:                                                     # noqa: BLE001
        return None
    rows = prepared.rows
    if int((rows["Category"] == "VDP").sum()) < MIN_VEHICLE_PAGES:
        return None
    return rows


def scan_size(rows):
    """(vehicle pages, sites) a scan of these rows covers."""
    pages = rows[rows["Category"] == "VDP"]["Page Url"]
    return int(pages.nunique()), len({_domain(u) for u in pages})


# ---------------------------------------------------------------------------
# The shared MarketCheck store (ledger + inventory cache), through db.py
# ---------------------------------------------------------------------------
class SharedStore:
    """auto_analyst_engine's store interface over db.py. A failure raises,
    which the engine reads as: spend nothing / no cache."""

    def calls_this_month(self):
        calls, warning = db.fetch_marketcheck_calls_this_month()
        if calls is None:
            raise RuntimeError(warning or "the MarketCheck call count is unavailable")
        return calls

    def record_calls(self, n, domain=None, app=None, job_id=None):
        ok, error = db.record_marketcheck_calls(n, domain=domain, app=app, job_id=job_id)
        if not ok:
            raise RuntimeError(error)

    def get_inventory(self, domain):
        record, warning = db.fetch_marketcheck_inventory(domain)
        if warning:
            raise RuntimeError(warning)
        return record

    def put_inventory(self, domain, record):
        ok, error = db.save_marketcheck_inventory(domain, record)
        if not ok:
            raise RuntimeError(error)


# ---------------------------------------------------------------------------
# The page cache
# ---------------------------------------------------------------------------
def _parse_time(value):
    if isinstance(value, datetime):
        stamp = value
    else:
        try:
            stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def page_is_fresh(status, checked_at, now, url=""):
    """SOLD: always. Could not be reached: a day. Anything else: 7 days. A
    dealer-name row (NAME_ROW) is kept."""
    status = str(status or "")
    if status.startswith("SOLD") or str(url).startswith(NAME_ROW):
        return True
    stamp = _parse_time(checked_at)
    if stamp is None:
        return False
    limit = ERROR_DAYS if status.startswith("ERROR") else ACTIVE_DAYS
    return now - stamp <= timedelta(days=limit)


class PageCache:
    """The engine's page_cache hook (get/put), kept in memory for the scan and
    written through `save` in batches so an interrupted scan keeps its pages.
    `vin_of(url)` supplies the VIN the page showed, stored beside its result
    so a later scan reports the same VIN without fetching the page."""

    BATCH = 200

    def __init__(self, loaded=None, save=None, now=None, vin_of=None, retry_unreached=False):
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._save = save
        self._vin_of = vin_of
        self._lock = threading.Lock()
        self._pending = []
        self.failed = None
        self.pages = {}
        current = self._now()
        for url, entry in (loaded or {}).items():
            status = entry.get("status")
            if retry_unreached and str(status or "").startswith("ERROR"):
                continue
            if page_is_fresh(status, entry.get("checked_at"), current, url):
                self.pages[url] = dict(entry)

    def vins(self):
        return {url: e["vin"] for url, e in self.pages.items()
                if e.get("vin") and not url.startswith(NAME_ROW)}

    def names(self):
        """{domain: dealer name read off its pages} from earlier scans."""
        return {url[len(NAME_ROW):]: e["status"] for url, e in self.pages.items()
                if url.startswith(NAME_ROW)}

    def put_name(self, domain, name):
        url = NAME_ROW + domain
        if not name or (self.pages.get(url) or {}).get("status") == name:
            return
        entry = {"status": str(name), "checked_at": self._now().isoformat(), "vin": None}
        with self._lock:
            self.pages[url] = entry
            self._pending.append({"url": url, "domain": domain, **entry})

    def get(self, url):
        entry = self.pages.get(url)
        return entry["status"] if entry else None

    def put(self, url, status):
        vin = None
        if self._vin_of is not None:
            try:
                vin = self._vin_of(url)
            except Exception:                                             # noqa: BLE001
                vin = None
        entry = {"status": str(status), "checked_at": self._now().isoformat(), "vin": vin}
        with self._lock:
            self.pages[url] = entry
            self._pending.append({"url": url, "domain": _domain(url), **entry})
            batch = self._take() if len(self._pending) >= self.BATCH else None
        if batch:
            self._write(batch)

    def _take(self):
        batch, self._pending = self._pending, []
        return batch

    def _write(self, batch):
        if self._save is None:
            return
        ok, error = self._save(batch)
        if not ok:
            self.failed = error

    def flush(self):
        with self._lock:
            batch = self._take()
        if batch:
            self._write(batch)


# ---------------------------------------------------------------------------
# Facts
# ---------------------------------------------------------------------------
def site_coverage(frame):
    """{domain: {"vehicles", "unchecked"}} over the scan's vehicle rows."""
    out = {}
    if frame is None:
        return out
    rows = frame[frame["Category"].astype(str).str.contains("VDP", na=False)]
    for url, status in zip(rows["Page Url"], rows["Sold_Status"]):
        entry = out.setdefault(_domain(url), {"vehicles": 0, "unchecked": 0})
        entry["vehicles"] += 1
        if str(status).startswith("ERROR"):
            entry["unchecked"] += 1
    return out


def unscanned_sites(coverage, withheld=()):
    """Sites whose sold figures can't be stated: too many vehicle pages went
    unchecked, or the engine withheld the site's result."""
    out = {d for d, c in coverage.items()
           if c["vehicles"] and c["unchecked"] / c["vehicles"] > UNCHECKED_SHARE}
    return out | {str(d).lower() for d in withheld or ()}


def mark_unscanned(facts, unscanned):
    """Mark each unscanned site in the facts so nothing downstream shows it
    as zero sold: its site entry gets data_status "not_scanned"."""
    if not facts:
        return facts
    for site in facts.get("sites") or []:
        if _domain(site.get("domain") or site.get("url")) in unscanned:
            site["data_status"] = NOT_SCANNED
            site["data_note"] = "This site could not be scanned for sold vehicles."
            block = (facts.get("by_site") or {}).get(site.get("site_id"))
            if block is not None:
                block["data_status"] = NOT_SCANNED
    facts.setdefault("meta", {})["sites_not_scanned"] = sorted(unscanned)
    return facts


def build_facts(eng, state, result, month, report_id):
    """The facts JSON (schema v2) for a finished scan, with unscanned sites
    marked. Built in the state the scan ran in."""
    with eng.use_state(state):
        frame = eng.normalize_report_frame(result.df)
        vehicles = frame[frame["Category"].astype(str).str.contains("VDP", na=False)]
        sold = vehicles[vehicles["Is Sold"]]
        facts = eng.build_facts_json(
            frame, vehicles, sold, None,
            {"min_visitors": 1, "vdp_mode": "highlight", "he_threshold": 5},
            report_id, report_month=month)
    coverage = site_coverage(result.df)
    withheld = [w.get("domain") for w in result.summary.withheld_domains or []]
    unscanned = unscanned_sites(coverage, withheld)
    facts = mark_unscanned(facts, unscanned)
    if facts and unscanned:
        # The same figures over the scanned sites only, computed as the engine
        # computes a block, so a partly covered group still has a New and a
        # Used Look-to-Book that claim nothing about the stores left out.
        domains = vehicles["Page Url"].map(_domain)
        pool, hit = vehicles[~domains.isin(unscanned)], sold[~sold["Page Url"].map(_domain)
                                                             .isin(unscanned)]
        part = {"domains": sorted(set(domains) - unscanned - {""}),
                "vehicles_shopped": len(pool), "vehicles_sold": len(hit)}
        for label, cond in (("new", "New"), ("used", "Used")):
            viewed = int((pool["Type"] == cond).sum())
            part[f"look_to_book_pct_{label}"] = (
                round(int((hit["Type"] == cond).sum()) / viewed * 100, 1) if viewed else None)
        facts["totals"]["scanned_sites"] = part
    return facts, coverage


# ---------------------------------------------------------------------------
# The job
# ---------------------------------------------------------------------------
class Job:
    def __init__(self, key, month):
        self.key, self.month = key, month
        self.id = uuid.uuid4().hex[:12]
        self.status = "running"            # running | done | stopped | failed
        self.done = self.total = 0
        self.message = ""
        self.started = time.time()
        self.finished = None
        self.result = None                 # the stored result dict (see _result)
        self.error = None
        self.stop = threading.Event()
        self.thread = None
        self.state = None                  # the engine state, reused by a follow-up run
        self.pages = None                  # the PageCache, reused by a follow-up run

    def progress(self):
        return {"status": self.status, "done": self.done, "total": self.total,
                "message": self.message, "seconds": round((self.finished or time.time())
                                                          - self.started)}


_JOBS = {}
_LOCK = threading.Lock()


def job_for(key):
    with _LOCK:
        return _JOBS.get(key)


def _result(job, eng, result, facts, coverage, previous):
    summary = result.summary.as_dict()
    unscanned = sorted((facts or {}).get("meta", {}).get("sites_not_scanned") or [])
    blocked = {d: keys for d, keys in (summary.get("blocked_vehicles") or {}).items()}
    try:
        pages = _frame_pages(eng, result.df)
    except Exception as exc:                                              # noqa: BLE001
        print(f"[analyst_scan] vehicle pages not kept: {exc!r}")
        pages = None
    return {"facts": facts, "summary": summary, "coverage": coverage, "unscanned": unscanned,
            "pages": pages, "spot_check": spot_checks(eng, result.df),
            # What a lookup would have to answer, kept from the scan that found
            # the stores blocked (a later lookup run reports none left).
            "blocked": blocked or (previous or {}).get("blocked") or {},
            "listing_counts": (previous or {}).get("listing_counts") or {},
            "month": list(job.month), "finished_at": datetime.now(timezone.utc).isoformat()}


def spot_checks(eng, frame):
    """Per site, how many of its sold vehicles are listing-ID pages that were
    not found and never showed a VIN: [{"site", "not_found_no_vin"}], sites
    with none left out. Only the count is kept. Whether a store is flagged,
    and the sold figure beside the count, come from the store's own row on
    the panel (`scan_notes`), so the flag can never quote a sold figure the
    table does not show. A note for the rep; it changes no figure."""
    try:
        own = eng.store_frame(frame, store_col="")
        sold = own[own["Is Sold"]]
        counts = {}
        for url, status, vin in zip(sold["Page Url"], sold["Sold_Status"],
                                    sold["VIN"] if "VIN" in sold.columns else [""] * len(sold)):
            if (str(status).startswith("SOLD (404") and not _is_vin(str(vin).strip())
                    and eng.listing_id(url)):
                counts[_domain(url)] = counts.get(_domain(url), 0) + 1
        return [{"site": site, "not_found_no_vin": n} for site, n in sorted(counts.items())]
    except Exception as exc:                                              # noqa: BLE001
        print(f"[analyst_scan] spot checks not worked out: {exc!r}")
        return []


SPOT_CHECK_SHARE = 0.5      # more than this share of a store's sold vehicles


def scan_notes(result, names=None, sold=None):
    """What the rep should know about a finished scan beyond its figures, as
    {"check": [sentence], "info": [sentence]}: "check" lines ask for a look at
    the dealer's site before the report goes out, "info" lines only report.
    For the builder page, never the deck. `names` is {site: store name};
    `sold` is {store name: the sold figure on that store's row of the panel}.
    A store is flagged when more than half of that figure is listing-ID
    pages that were not found and never showed a VIN; the line quotes the
    row's own sold figure, and a store with no row figure is never flagged."""
    names = names or {}
    out = {"check": [], "info": []}
    bare = {}
    for f in (result or {}).get("spot_check") or []:
        store = names.get(f["site"]) or f["site"]
        bare[store] = bare.get(store, 0) + int(f.get("not_found_no_vin") or 0)
    flags = []
    for store, count in bare.items():
        row_sold = int((sold or {}).get(store) or 0)
        count = min(count, row_sold)
        if row_sold and count / row_sold > SPOT_CHECK_SHARE:
            flags.append({"store": store, "not_found_no_vin": count, "sold": row_sold})
    if flags:
        who = ", ".join(f"{f['store']} ({f['not_found_no_vin']:,} of "
                        f"{f['sold']:,} sold)" for f in flags)
        one = len(flags) == 1
        where = "this store's site" if one else "these stores' sites"
        out["check"].append(
            f"Open a few sold vehicles on {where} "
            f"before sending: {who}. Most of {'its' if one else 'their'} sold vehicles are pages "
            f"that now say \"page not found\" and never showed a VIN, so the page alone can't "
            f"confirm the sale.")
    recheck = ((result or {}).get("summary") or {}).get("recheck") or {}
    used, kept, over = (int(recheck.get(k) or 0) for k in ("used", "flipped", "over_limit"))
    if used:
        line = (f"{used:,} vehicle page{'s' if used != 1 else ''} that came back \"page not "
                f"found\" {'were' if used != 1 else 'was'} checked again at the site's other "
                f"used or certified address")
        out["info"].append(line + (f": {kept:,} {'are' if kept != 1 else 'is'} still for sale "
                                   f"and not counted as sold." if kept else
                                   ", and none turned out to be still for sale."))
    if over:
        out["check"].append(
            f"{over:,} vehicle page{'s' if over != 1 else ''} that came back \"page not "
            f"found\" {'were' if over != 1 else 'was'} not checked a second time (the scan "
            f"rechecks up to {int(recheck.get('limit') or 0):,} per report) and "
            f"{'stay' if over != 1 else 'stays'} counted as sold. Open a few sold vehicles "
            f"on the dealer's site before sending.")
    return out


def start(key, rows, month, config, *, report_id="Report", marketcheck=None, routes=None,
          store=None, session_factory=None, load_pages=None, save_pages=None, save_job=None,
          previous=None, retry_unreached=False, wait=False, now=None):
    """Start (or return the running) scan for this input.

    `marketcheck` is the set of blocked store domains the rep chose to look
    up (None or empty: spend nothing). `previous` is the stored result of the
    scan this run follows, whose pages are all served from the cache.
    `load_pages(domains)` / `save_pages(rows)` / `save_job(key, status,
    progress, result)` are the persistence hooks (db.py's, by default)."""
    eng = engine()
    if eng is None:
        return None
    with _LOCK:
        running = _JOBS.get(key)
        if running is not None and running.status == "running":
            return running
        job = Job(key, month)
        earlier = _JOBS.get(key)
        _JOBS[key] = job
    load_pages = load_pages or db.fetch_scan_pages
    save_pages = save_pages or db.save_scan_pages
    save_job = save_job or db.save_scan_job
    store = store or SharedStore()

    def run():
        try:
            state = eng.new_state(config=config)
            job.state = state
            if earlier is not None and earlier.state is not None and not retry_unreached:
                state.harvested_vins.update(earlier.state.harvested_vins)
                state.harvested_dealer_names.update(earlier.state.harvested_dealer_names)
            vin_key = eng.pages._vin_key
            domains = sorted({_domain(u) for u in rows["Page Url"]} - {""})
            loaded, _warning = load_pages(domains)
            if earlier is not None and earlier.pages is not None:
                loaded = {**loaded, **earlier.pages.pages}
            pages = PageCache(loaded, save=save_pages, now=now,
                              vin_of=lambda url: state.harvested_vins.get(vin_key(url)),
                              retry_unreached=retry_unreached)
            job.pages = pages
            for url, vin in pages.vins().items():
                state.harvested_vins.setdefault(vin_key(url), vin)
            for domain, name in pages.names().items():
                state.harvested_dealer_names.setdefault(domain, name)

            def progress(done, total, message):
                if message:
                    job.message = message
                else:
                    job.done, job.total = done or 0, total or 0

            save_job(key, "running", job.progress(), previous or {})
            result = eng.run_scan(
                rows, config=config, store=store, session_factory=session_factory,
                progress=progress, should_stop=job.stop.is_set, page_cache=pages,
                marketcheck_domains=set(marketcheck or ()), marketcheck_routes=routes or {},
                state=state, app=APP_NAME, job_id=job.id)
            # Pages the scan left alone once their site kept refusing carry the
            # site's refusal too, so a rerun within the day asks for none of them.
            for url, status in (result.page_results or {}).items():
                if str(status).startswith("ERROR") and pages.get(url) is None:
                    pages.put(url, status)
            for domain, name in dict(state.harvested_dealer_names).items():
                pages.put_name(domain, name)
            pages.flush()
            if result.df is None:
                job.status = "stopped"
                save_job(key, "stopped", job.progress(), previous or {})
                return
            facts, coverage = build_facts(eng, state, result, month, report_id)
            job.result = _result(job, eng, result, facts, coverage, previous)
            job.status = "done"
            save_job(key, "done", job.progress(), job.result)
        except Exception as exc:                                          # noqa: BLE001
            job.error = repr(exc)
            job.status = "failed"
            print(f"[analyst_scan] scan failed: {exc!r}")
            try:
                if job.pages is not None:
                    job.pages.flush()
                save_job(key, "failed", job.progress(), previous or {})
            except Exception:                                             # noqa: BLE001
                pass
        finally:
            job.finished = time.time()

    job.thread = threading.Thread(target=run, name=f"analyst-scan-{job.id}", daemon=True)
    job.thread.start()
    if wait:
        job.thread.join()
    return job


def stop(key):
    job = job_for(key)
    if job is not None:
        job.stop.set()


def stored(key, fetch_job=None):
    """The scan saved for this input: {"status", "progress", "result"} from
    this process's job when there is one, else from storage, else None. A
    stored "running" scan with no live job was interrupted."""
    job = job_for(key)
    if job is not None:
        return {"status": job.status, "progress": job.progress(), "result": job.result,
                "error": job.error, "live": True}
    row, _warning = (fetch_job or db.fetch_scan_job)(key)
    if not row:
        return None
    status = row.get("status")
    return {"status": "interrupted" if status == "running" else status,
            "progress": row.get("progress") or {}, "result": row.get("result") or None,
            "error": None, "live": False}


def store_rows(result):
    """One row per site for the panel's table, from a finished scan's stored
    result: {"store", "site", "viewed", "sold", "unchecked", "note"}.

    `viewed` and `sold` are vehicles, the site's own block of the facts, so
    the rows add up to the group line. `unchecked` is vehicle PAGES the scan
    could not read (the scan's own count; a vehicle can have more than one
    page). A site that blocked the scan has no `sold`; a site with no vehicle
    pages in the export has neither figure. Never a zero for either."""
    facts = result.get("facts") or {}
    coverage = result.get("coverage") or {}
    blocks = facts.get("by_site") or {}
    rows = []
    for site in facts.get("sites") or []:
        domain = _domain(site.get("domain") or site.get("url"))
        block = blocks.get(site.get("site_id")) or {}
        status = site.get("data_status") or block.get("data_status") or "ok"
        row = {"store": site.get("dealer_name") or domain, "site": domain,
               "viewed": block.get("vehicles_shopped"), "sold": block.get("vehicles_sold"),
               "unchecked": (coverage.get(domain) or {}).get("unchecked", 0), "note": ""}
        if status == NOT_SCANNED:
            row["sold"] = None
            row["viewed"] = row["viewed"] or (coverage.get(domain) or {}).get("vehicles")
            row["note"] = "Blocked the scan"
        elif status != "ok" or row["viewed"] is None:
            row["viewed"] = row["sold"] = None
            row["note"] = "No vehicle pages in the export"
        elif row["unchecked"]:
            row["note"] = "Some pages could not be read"
        rows.append(row)
    rows.sort(key=lambda r: (r["viewed"] is None, -(r["viewed"] or 0), r["store"]))
    return rows


# ---------------------------------------------------------------------------
# Vehicles, by the report's own rules (group reports)
# ---------------------------------------------------------------------------
FAILED_CHECK_MIN_PAGES = 10   # a site this size where EVERY vehicle page reads sold
_VIN_RE = None


def _is_vin(value):
    global _VIN_RE
    if _VIN_RE is None:
        import re
        _VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
    return bool(_VIN_RE.match(str(value or "").upper()))


SCAN_MAX_PERIOD_DAYS = 45      # longer than this is not one month's report
SCAN_MAX_AGE_DAYS = 30         # days since the period ended


def today():
    """Today; `PROPOSAL_BUILDER_TODAY` (YYYY-MM-DD, OS environment only)
    pins it for the tests, as app.today does."""
    import os
    pinned = os.environ.get("PROPOSAL_BUILDER_TODAY")
    try:
        return datetime.strptime(pinned, "%Y-%m-%d").date() if pinned else datetime.now().date()
    except ValueError:
        return datetime.now().date()


def scan_availability(period_start, period_end, on=None):
    """(offered, reason). The scan reads each site as it is on the day it
    runs, so it is offered only for one month's report whose period ended
    within the last 30 days: never for a campaign-to-date report, and never
    for an older period. `reason` is one plain line for the rep, "" when the
    scan is offered."""
    on = on or today()
    if period_start and period_end and (period_end - period_start).days > SCAN_MAX_PERIOD_DAYS:
        return False, ("No sold-vehicle scan for a campaign-to-date report: the scan reads each "
                       "site as it is today, so it only fits one month.")
    if period_end and (on - period_end).days > SCAN_MAX_AGE_DAYS:
        return False, ("No sold-vehicle scan for this period: it ended more than 30 days ago, "
                       "and the scan reads each site as it is today.")
    return True, ""


def _page_state(status):
    text = str(status or "")
    return "S" if text.startswith("SOLD") else "A" if text.startswith("Available") else "E"


def vehicle_keys(urls, vins):
    """One key per vehicle page, the engine's own (`vehicle_keys`): the VIN,
    else the listing ID of a listing-ID page, else "" (its own vehicle)."""
    urls = [str(u) for u in urls]
    vins = [str(v or "").upper() for v in vins]
    eng = engine()
    if eng is None or not hasattr(eng, "vehicle_keys"):
        return [v if _is_vin(v) else "" for v in vins]
    import pandas as pd
    keys = eng.vehicle_keys(pd.DataFrame({"Page Url": urls, "VIN": vins}))
    return [k if isinstance(k, str) else "" for k in keys]


def vehicle_pages(urls, visits, statuses, vins):
    """The scan's vehicle pages as compact rows, [domain, key, state, type,
    model, visits]: state "S" sold, "A" still listed, "E" not read; key the
    VIN, or "LID:<listing id>" for a listing-ID page that showed none, or ""
    when the page has neither. What `vehicle_view` reads, and what a finished
    scan stores so its figures never drift from the pages it read."""
    import analyst_categories
    import vehicle_models
    urls = list(urls)
    rows = []
    for url, n, status, key in zip(urls, visits, statuses, vehicle_keys(urls, vins)):
        rows.append([_domain(url), key, _page_state(status),
                     "N" if analyst_categories.extract_type(url) == "New" else "U",
                     vehicle_models.model_from_url(url), int(n or 0)])
    return rows


def _frame_pages(eng, frame):
    """vehicle_pages for a scan's result frame (research and model-landing
    pages are not vehicles, as in the engine's own count)."""
    rows = frame[frame["Category"].astype(str).str.contains("VDP", na=False)]
    try:
        research = (rows["Page Url"].map(eng.pages.is_research_page)
                    | eng.pages.model_landing_mask(rows)
                    | rows["Page Url"].astype(str).str.lower().str.contains("offerdetail",
                                                                            regex=False))
        rows = rows[~research]
    except Exception:                                                     # noqa: BLE001
        pass
    vins = rows["VIN"] if "VIN" in rows.columns else [""] * len(rows)
    return vehicle_pages(rows["Page Url"], rows["Attributed Unique Visitors"],
                         rows["Sold_Status"], vins)


def pages_from_cache(rows, load_pages=None):
    """vehicle_pages for a scan stored before its pages were kept, rebuilt
    from the page cache with nothing fetched. None when the cache no longer
    holds every vehicle page (a rescan is needed)."""
    eng = engine()
    if eng is None or rows is None:
        return None
    vdp = rows[rows["Category"] == "VDP"]
    urls = list(vdp["Page Url"])
    cached, warning = (load_pages or db.fetch_scan_pages)(sorted({_domain(u) for u in urls}))
    if warning or any(u not in cached for u in urls):
        return None
    extract = eng.vehicles.extract_vin
    return vehicle_pages(urls, vdp["Attributed Unique Visitors"],
                         [cached[u].get("status") for u in urls],
                         [cached[u].get("vin") or extract(u) for u in urls])


def vehicle_view(pages, store_sites, group_sites=()):
    """The report's sold-vehicle figures from a scan's vehicle pages: the
    engine's `count_vehicles`, the one counting function every app shares.

    `store_sites` is {domain: store key}; `group_sites` the group's own
    site(s). A site in neither is not counted anywhere.

      * A vehicle is its key (VIN, or listing ID); a page with no key is its
        own vehicle.
      * A vehicle is sold only when no site still lists it.
      * The group line counts each vehicle once, across STORE sites only.
      * A store counts every vehicle viewed on its own site(s), so store lines
        can add up to more than the group line (`stores_exceed_group`).
      * A group site shows vehicles viewed and never a sold figure.
      * A site where every vehicle page reads sold failed its check: no sold
        figure, out of the group line, named in `failed`.

    Returns {"group": figures, "stores": {key: figures}, "group_sites":
    {domain: {"viewed", "models"}}, "failed": [domain], "store_sum":
    {"viewed", "sold"}, "stores_exceed_group": bool}."""
    import auto_analyst_engine
    import vehicle_models
    return auto_analyst_engine.count_vehicles(
        pages, store_sites, group_sites, failed_min_pages=FAILED_CHECK_MIN_PAGES,
        skip_model=vehicle_models.is_placeholder)


def result_pages(result, rows=None, load_pages=None):
    """A stored result's vehicle pages: its own, else rebuilt from the page
    cache, else None (rescan needed)."""
    if not result:
        return None
    if result.get("pages") is not None:
        return result["pages"]
    return pages_from_cache(rows, load_pages)


def facts_bytes(result):
    """The scan's facts as the bytes analyst_import.parse_analyst_facts reads."""
    return json.dumps((result or {}).get("facts") or {}).encode("utf-8")


# ---------------------------------------------------------------------------
# MarketCheck: the pre-spend estimate
# ---------------------------------------------------------------------------
def estimate(result, config, store=None):
    """What looking up the unscanned stores would cost, per store, both
    routes, the cheaper one chosen: the engine's estimate_marketcheck plus a
    plain "available" reason when nothing can be spent."""
    eng = engine()
    blocked = (result or {}).get("blocked") or {}
    if eng is None or not blocked:
        return None
    store = store or SharedStore()
    try:
        out = eng.estimate_marketcheck(blocked, config, store,
                                       listing_counts=(result or {}).get("listing_counts") or {})
    except Exception as exc:                                              # noqa: BLE001
        return {"stores": {}, "unavailable": "ledger", "detail": repr(exc)}
    out["unavailable"] = None if config.marketcheck_key else "no_key"
    return out


def selection_cost(est, domains):
    """(calls, unknown stores) for the stores the rep ticked, including the
    run's one reachability call."""
    stores = (est or {}).get("stores") or {}
    known = [stores[d]["calls"] for d in domains if d in stores and stores[d]["calls"] is not None]
    unknown = [d for d in domains if d in stores and stores[d]["calls"] is None]
    live = sum(known)
    return (live + (1 if live or unknown else 0)), unknown


def probe_sizes(key, result, config, domains, store=None, session_factory=None, save_job=None):
    """Spend one call per store to learn its listing count (the full-pull
    route's cost) and keep it on the stored result. Returns the engine's
    probe report."""
    eng = engine()
    store = store or SharedStore()
    report = eng.probe_listing_counts(domains, config, store, session_factory=session_factory,
                                      app=APP_NAME, job_id=f"sizes-{key[:8]}")
    if report.get("counts"):
        result["listing_counts"] = {**(result.get("listing_counts") or {}), **report["counts"]}
        job = job_for(key)
        if job is not None and job.result is not None:
            job.result["listing_counts"] = result["listing_counts"]
        (save_job or db.save_scan_job)(key, "done", {}, result)
    return report
