"""A synthetic account whose stores are lines of ONE advertiser (QA-TEST
names throughout), as the parsers leave the exports. Every figure a test
asserts is stated here by hand.

Four store lines on contract RFPID-900033 (May 7 to Sep 30), one earlier
line on RFPID-800721 (January). Two Ford stores share one audience line;
the Lincoln audience also ran on the January line; Chevrolet has its own.

    delivered   2,200,000  (store lines 2,100,000; January 100,000)
    attributed    133,300  observed; June and July are modeled
    households      6,000
"""
import calendar
from datetime import date

import attribution_import as ai
import attribution_modeling as am

ADVERTISER = "QA-TEST Motors & QA-TEST Southtown"
RFPID, OLD_RFPID = "RFPID-900033", "RFPID-800721"
NORTH, SOUTH, LINCOLN, CHEVY, OLD = "9000087", "9000088", "9000089", "9000091", "8000019"
SITES = {NORTH: "qatestnorthtownford.test", SOUTH: "qatestsouthtownford.test",
         LINCOLN: "qatestlincolnofsouthtown.test", CHEVY: "qatestchevrolet.test"}
STRAY_SITE = "qatesttruckshop.test"
NAMES = {NORTH: "QA-TEST Ford of Northtown", SOUTH: "QA-TEST Ford of Southtown",
         LINCOLN: "QA-TEST Lincoln of Southtown", CHEVY: "QA-TEST Chevrolet"}
PERIOD = (date(2026, 1, 1), date(2026, 9, 30))
FULL_MONTHS = (6, 7, 8, 9)

# (campaign id, segment, geo before the suffix was dropped, geo after, May
#  impressions, impressions in each full month, households in May, households
#  in each full month)
LINES = [
    (NORTH, "AUTO Ford Intenders", "5 Mile Radius 10100 Test St-Northtown",
     "5 Mile Radius 10100 Test St", 60000, 160000, 9000, 20000),
    (SOUTH, "AUTO Ford Intenders", "5 Mile Radius 20200 Auto Park-Southtown",
     "5 Mile Radius 20200 Auto Park", 60000, 160000, 8000, 16000),
    (LINCOLN, "AUTO Make Lincoln", "5 Mile Radius 20210 Auto Park Cir-Southtown",
     "5 Mile Radius 20210 Auto Park Cir", 20000, 70000, 3000, 5000),
    (LINCOLN, "AUTO Make Lincoln Expanded", "5 Mile Radius 20210 Auto Park Cir-Southtown",
     "5 Mile Radius 20210 Auto Park Cir-Southtown", 10000, 10000, 1000, 1000),
    (CHEVY, "AUTO Make Chevrolet", "5 Mile Radius 30300 Pike-Westville",
     "5 Mile Radius 30300 Pike-Westville", 30000, 80000, 6000, 20000),
]
# Month -> (delivered, the export's own attributed rate).
MONTHS = {1: (100000, 0.055), 5: (180000, 0.07), 6: (480000, 0.03), 7: (480000, 0.03),
          8: (480000, 0.08), 9: (480000, 0.10)}
# The export's audience rows: (delivered, attributed).
AUDIENCES = {"AUTO Ford Intenders": (1400000, 98000), "AUTO Make Lincoln": (400000, 20000),
             "AUTO Make Lincoln Expanded": (50000, 2500), "AUTO Make Chevrolet": (350000, 14000)}
ZIP_ROWS = {"20001": (100000, 5000), "20002": (100000, 3000), "20003": (200000, 20000),
            "20004": (50000, 6000)}
STORE_ZIPS = {NORTH: ["20001", "20002", "20003"], SOUTH: ["20003", "20004"]}
HOUSEHOLDS = 6000


def _campaign(segment, rfpid=RFPID):
    return f"QATV - {ADVERTISER} - {segment} - PREM OTT/CTV - RFPID - {rfpid.split('-')[1]}"


def _month(month):
    last = calendar.monthrange(2026, month)[1]
    return date(2026, month, 7 if month == 5 else 1), date(2026, month, last)


def delivery():
    campaign_lines, flights, booked = [], [], []
    for cid, segment, geo_a, geo_b, may, full, may_hh, full_hh in LINES:
        total = may + full * len(FULL_MONTHS)
        split = may + full * 2            # the suffix is dropped from August
        parts = [(geo_a, total)] if geo_a == geo_b else [(geo_a, split), (geo_b, total - split)]
        for geo, n in parts:
            campaign_lines.append({
                "name": _campaign(segment), "segment": segment, "campaign_id": cid, "geo": geo,
                "impressions": n, "households": None,
                "frequency": None, "start": date(2026, 5, 7), "end": date(2026, 12, 31),
                "vcr": 0.98})
        for month in (5,) + FULL_MONTHS:
            start, end = _month(month)
            geo = geo_a if month < 8 else geo_b
            n, hh = (may, may_hh) if month == 5 else (full, full_hh)
            flights.append({"campaign_id": cid, "name": _campaign(segment), "geo": geo,
                            "start": start, "end": end, "impressions": n, "uniques": hh,
                            "frequency": n / hh})
            booked.append({"campaign_id": cid, "geo": geo, "start": start, "end": end,
                           "booked": n - 100, "delivered": n})
    campaign_lines.append({
        "name": _campaign("AUTO Make Lincoln", OLD_RFPID), "segment": "AUTO Make Lincoln",
        "campaign_id": OLD, "geo": "Zip List 2026", "impressions": 100000, "households": 18000,
        "frequency": 5.6, "start": date(2026, 1, 1), "end": date(2026, 4, 30), "vcr": 0.98})
    flights.append({"campaign_id": OLD, "name": _campaign("AUTO Make Lincoln", OLD_RFPID),
                    "geo": "Zip List 2026", "start": date(2026, 1, 1), "end": date(2026, 1, 31),
                    "impressions": 100000, "uniques": 18000, "frequency": 5.6})
    booked.append({"campaign_id": OLD, "geo": "Zip List 2026", "start": date(2026, 1, 1),
                   "end": date(2026, 1, 31), "booked": 100000, "delivered": 100000})
    daily = []
    for month, (n, _rate) in MONTHS.items():
        start, end = _month(month)
        days = end.day - start.day + 1
        daily += [(date(2026, month, start.day + i), n // days + (n % days if i == 0 else 0))
                  for i in range(days)]
    return ai.DeliveryExport(
        source_name="synthetic", delivered_impressions=sum(n for n, _r in MONTHS.values()),
        vcr=0.98, frequency=8.0, uniques=250000,
        booked_impressions=sum(b["booked"] for b in booked), daily_delivery=daily,
        campaign_lines=campaign_lines, line_flights=flights, line_booked=booked,
        top_publishers=[("Channel A", 900000, None), ("Channel B", 500000, None)])


def _row(label, delivered, attributed):
    return ai.AttributionRow(label=label, delivered_impressions=delivered,
                             attributed_impressions=attributed,
                             attributed_rate=attributed / delivered,
                             conversion_impressions=0, conversion_rate=0.0)


def pages():
    """{url: page views}: vehicle, service and other pages on each store's
    site, and one stray site that is no store's."""
    out = {}
    for i, (cid, site) in enumerate(SITES.items()):
        base = f"https://www.{site}"
        out[f"{base}/"] = 100 + 10 * i
        for n in range(4 + i):
            out[f"{base}/new/Ford/2026-Ford-F-150-qa{cid}{n:02d}1FTFW1E50NFA{i}{n:04d}.htm"] = 20 + n
        for n in range(3):
            out[f"{base}/used/Ford/2023-Ford-Explorer-qa{cid}{n:02d}1FMSK8DH0PGA{i}{n:04d}.htm"] = 9 + n
        out[f"{base}/service/schedule-service.htm"] = 30 + i
        out[f"{base}/service/index.htm"] = 12
        out[f"{base}/service-specials.html"] = 5
        out[f"{base}/parts/index.htm"] = 3 + i
    out[f"https://www.{STRAY_SITE}/"] = 7
    return out


def attribution():
    delivered = sum(n for n, _r in MONTHS.values())
    attributed = round(sum(n * r for n, r in MONTHS.values()))
    store_attributed = attributed - 5500
    return ai.AttributionExport(
        source_name="synthetic", client_name=ADVERTISER, rfpid=RFPID,
        delivered_impressions=delivered, attributed_impressions=attributed,
        attributed_rate=attributed / delivered, attributed_unique_visitors=HOUSEHOLDS,
        by_audience=[_row(name, d, a) for name, (d, a) in AUDIENCES.items()],
        by_zip=[_row(z, d, a) for z, (d, a) in ZIP_ROWS.items()],
        by_url=pages(),
        by_advertiser=[{"client": ADVERTISER, "pixel": f"QATV - {ADVERTISER} Pixel",
                        "delivered": attributed, "attributed": attributed,
                        "visitors": HOUSEHOLDS}],
        rfpid_breakdown=[
            {"rfpid": RFPID, "delivered_impressions": delivered - 100000,
             "attributed_impressions": store_attributed,
             "attributed_rate": store_attributed / (delivered - 100000),
             "conversion_impressions": 0, "conversion_rate": 0.0},
            {"rfpid": OLD_RFPID, "delivered_impressions": 100000, "attributed_impressions": 5500,
             "attributed_rate": 0.055, "conversion_impressions": 0, "conversion_rate": 0.0}],
        month_rates=[(date(2026, m, 1), rate) for m, (_n, rate) in MONTHS.items()],
        flight_start=PERIOD[0], flight_end=PERIOD[1])


def modeled():
    """June and July modeled: the central values replace the export's own
    14,400 in each month (the workbook's observed column differs a little,
    as the real one does)."""
    return {date(2026, 6, 1): am.ModeledMonth(month=date(2026, 6, 1), advertiser=ADVERTISER,
                                              impressions=480000, attributed_observed=14300,
                                              attributed_modeled=32400, visitors_observed=700,
                                              visitors_modeled=1500),
            date(2026, 7, 1): am.ModeledMonth(month=date(2026, 7, 1), advertiser=ADVERTISER,
                                              impressions=480000, attributed_observed=14400,
                                              attributed_modeled=28800, visitors_observed=700,
                                              visitors_modeled=1300)}


def roster():
    """Roster rows as group_roster_import leaves them, with Campaign IDs."""
    return [{"store": NAMES[cid], "rfpid": RFPID, "campaign_ids": [cid],
             "homepage": f"https://www.{SITES[cid]}/", "market": "", "active": True}
            for cid in (NORTH, SOUTH, LINCOLN, CHEVY)]
