"""Synthetic dealer sites and a stubbed MarketCheck for tests/test_analyst_scan.py.
QA-TEST names, made-up VINs, no network: every request a scan makes is
answered here.
"""
import io
import json
import threading
from urllib.parse import parse_qs, urlparse

import requests
from requests.structures import CaseInsensitiveDict

OPEN = "qatestmotorsnorthford.test"            # answers normally
BLOCKED = "qatestmotorstoyotaeast.test"        # firewall on every page
BLOCKED_2 = "qatestmotorshilltopkia.test"      # firewall on every page
MONTH = (2026, 11)

AVAILABLE = """<!DOCTYPE html><html><head>
<title>New 2025 Ford F-150 XLT | QA-TEST Motors North Ford</title>
<meta property="og:site_name" content="QA-TEST Motors North Ford">
<script type="application/ld+json">
{"@context": "https://schema.org", "@type": "Vehicle", "name": "2025 Ford F-150 XLT",
 "vehicleIdentificationNumber": "__VIN__",
 "offers": {"@type": "Offer", "availability": "https://schema.org/InStock",
            "seller": {"@type": "AutoDealer", "name": "QA-TEST Motors North Ford"}}}
</script></head><body><h1>New 2025 Ford F-150 XLT</h1><p>VIN: __VIN__</p>
<p>Price: $48,250. Schedule a test drive today.</p></body></html>"""
FIREWALL = ("<!DOCTYPE html><html><head><title>403 Forbidden</title></head><body>"
            "<h1>Access denied</h1><p>Your request was blocked by the site's firewall.</p>"
            "</body></html>")
NOT_FOUND = ("<!DOCTYPE html><html><head><title>Page not found</title></head><body>"
             "<h1>404</h1><p>We can't find that page.</p></body></html>")


def vin(n):
    return f"1HGTESTVH{n:08d}"


def vdp(domain, n, year=2025, cond="new", model="ford-f-150"):
    return f"https://www.{domain}/inventory/{cond}-{year}-{model}-{vin(n)}/"


OPEN_PAGES = [vdp(OPEN, i) for i in range(12)]                     # 8 listed, 4 gone (404)
BLOCKED_PAGES = [vdp(BLOCKED, 100 + i, year=2022, cond="used", model="toyota-camry")
                 for i in range(12)]
BLOCKED_2_PAGES = [vdp(BLOCKED_2, 200 + i, model="kia-sorento") for i in range(14)]
OTHER_PAGES = [f"https://www.{OPEN}/", f"https://www.{OPEN}/service/schedule.htm",
               f"https://www.{BLOCKED}/new-inventory/index.htm"]


def by_url(visits=6):
    return {u: visits for u in OPEN_PAGES + BLOCKED_PAGES + BLOCKED_2_PAGES + OTHER_PAGES}


class Response:
    def __init__(self, status, text="", url=""):
        self.status_code, self.text, self.url = status, text, url


def _json(url, payload):
    r = requests.Response()
    r.status_code = 200
    r.headers = CaseInsensitiveDict({"content-type": "application/json"})
    r.url = url
    r.encoding = "utf-8"
    r._content = json.dumps(payload).encode("utf-8")
    r._content_consumed = True
    r.raw = io.BytesIO()
    return r


class MarketCheck:
    """Each blocked store lists every third viewed vehicle plus filler, so
    the same question always gets the same answer."""

    def __init__(self, filler=20):
        self.calls = 0
        self.lock = threading.Lock()
        self.inventory = {}
        for domain, pages, base in ((BLOCKED, BLOCKED_PAGES, 100), (BLOCKED_2, BLOCKED_2_PAGES, 200)):
            rows = [{"vin": vin(base + i), "year": 2022, "car_type": "used", "price": 21000 + i,
                     "vdp_url": u} for i, u in enumerate(pages) if i % 3 == 0]
            rows += [{"vin": vin(9000 + base + i), "year": 2021, "car_type": "used",
                      "price": 15000 + i, "vdp_url": f"https://www.{domain}/inventory/x{i}"}
                     for i in range(filler)]
            self.inventory[domain] = rows

    def listed(self, domain):
        return {r["vin"] for r in self.inventory[domain]}

    def handle(self, url, params):
        q = {k: v[0] for k, v in parse_qs(urlparse(
            requests.Request("GET", url, params=params).prepare().url).query).items()}
        with self.lock:
            self.calls += 1
        rows = self.inventory.get(str(q.get("source", "")).replace("www.", "").lower(), [])
        if "vin" in q:
            rows = [r for r in rows if r["vin"] == q["vin"].upper()]
        if "vins" in q:
            want = set(q["vins"].upper().split(","))
            rows = [r for r in rows if r["vin"] in want]
        if "year" in q:
            years = {int(y) for y in q["year"].split(",")}
            rows = [r for r in rows if r["year"] in years]
        if "year_range" in q:
            lo, hi = (int(x) for x in q["year_range"].split("-"))
            rows = [r for r in rows if lo <= r["year"] <= hi]
        if "car_type" in q:
            rows = [r for r in rows if r["car_type"] == q["car_type"]]
        if "price_range" in q:
            lo, hi = (int(x) for x in q["price_range"].split("-"))
            rows = [r for r in rows if lo <= r["price"] <= hi]
        start, n = int(q.get("start", 0) or 0), int(q.get("rows", 10) or 10)
        return _json(url, {"num_found": len(rows), "listings": rows[start:start + n]})


class Session:
    """Serves the synthetic sites; MarketCheck requests go to the stub.
    `stop_after` sets an event once that many pages were fetched."""

    def __init__(self, marketcheck=None, stop_after=None, stop_event=None):
        self.marketcheck = marketcheck
        self.fetched = []
        self.lock = threading.Lock()
        self.stop_after, self.stop_event = stop_after, stop_event
        self.pages = {u: AVAILABLE.replace("__VIN__", vin(i)) for i, u in enumerate(OPEN_PAGES[:8])}

    def get(self, url, params=None, headers=None, timeout=None, allow_redirects=True):
        if "api.marketcheck.com" in url:
            return self.marketcheck.handle(url, params)
        with self.lock:
            self.fetched.append(url)
            if self.stop_after and len(self.fetched) >= self.stop_after:
                self.stop_event.set()
        host = url.split("/")[2].replace("www.", "")
        if host in (BLOCKED, BLOCKED_2):
            return Response(403, FIREWALL, url)
        if url in self.pages:
            return Response(200, self.pages[url], url)
        return Response(404, NOT_FOUND, url)

    def mount(self, *a, **k):
        pass


class Storage:
    """In-memory stand-ins for the db.py hooks a scan uses."""

    def __init__(self):
        self.pages, self.jobs = {}, {}

    def load_pages(self, domains):
        return {u: {k: v for k, v in e.items() if k != "domain"} for u, e in self.pages.items()
                if e["domain"] in set(domains)}, None

    def save_pages(self, rows):
        for row in rows:
            self.pages[row["url"]] = {"status": row["status"], "checked_at": row["checked_at"],
                                      "vin": row.get("vin"), "domain": row["domain"]}
        return True, None

    def save_job(self, key, status, progress=None, result=None, updated_by=None):
        self.jobs[key] = {"scan_key": key, "status": status, "progress": progress or {},
                          "result": json.loads(json.dumps(result or {}))}
        return True, None

    def fetch_job(self, key):
        return self.jobs.get(key), None


# ---------------------------------------------------------------------------
# A generic stub for walking the page (test mode): any synthetic site answers.
# ---------------------------------------------------------------------------
import hashlib
import re

_VIN = re.compile(r"(?:^|[-/])([A-HJ-NPR-Z0-9]{17})(?:[-/.]|$)")
PLAIN_PAGE = ("<!DOCTYPE html><html><head><title>2025 Vehicle</title></head><body>"
              "<h1>2025 Vehicle</h1><p>VIN: __VIN__</p><p>Price: $31,400. In stock.</p>"
              "</body></html>")


def _gone(vin_text):
    return int(hashlib.sha1(vin_text.encode()).hexdigest(), 16) % 3 == 0


def stub_blocked(host):
    """Which synthetic sites refuse the scan."""
    return "toyota" in host or "kia" in host


class StubMarket(MarketCheck):
    """Lists every viewed vehicle of a blocked site that is not `_gone`, plus filler."""

    def __init__(self, urls, filler=25):
        self.calls, self.lock, self.inventory = 0, threading.Lock(), {}
        for url in urls:
            host = str(url).split("//", 1)[-1].split("/", 1)[0].replace("www.", "").lower()
            found = _VIN.search(urlparse(str(url)).path.upper().strip("/"))
            if not found or not stub_blocked(host):
                continue
            rows = self.inventory.setdefault(host, [
                {"vin": vin(7000 + i), "year": 2021, "car_type": "used", "price": 15000 + i,
                 "vdp_url": f"https://www.{host}/inventory/x{i}"} for i in range(filler)])
            if not _gone(found.group(1)):
                rows.append({"vin": found.group(1), "year": 2024,
                             "car_type": "new" if "/new" in str(url) else "used",
                             "price": 30000, "vdp_url": str(url)})


class StubSession:
    def __init__(self, market, delay=0.0):
        self.market, self.delay = market, delay

    def get(self, url, params=None, headers=None, timeout=None, allow_redirects=True):
        if "api.marketcheck.com" in url:
            return self.market.handle(url, params)
        if self.delay:
            import time
            time.sleep(self.delay)
        host = url.split("/")[2].replace("www.", "")
        if stub_blocked(host):
            return Response(403, FIREWALL, url)
        found = _VIN.search(urlparse(url).path.upper().strip("/"))
        if found and not _gone(found.group(1)):
            return Response(200, PLAIN_PAGE.replace("__VIN__", found.group(1)), url)
        return Response(404, NOT_FOUND, url)

    def mount(self, *a, **k):
        pass
