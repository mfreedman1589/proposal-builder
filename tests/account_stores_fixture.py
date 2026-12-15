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


# ---------------------------------------------------------------------------
# One campaign line that serves three stores (each with its own site).
# ---------------------------------------------------------------------------
ONE_LINE = "9100416"
ONE_ADVERTISER = "QA-TEST Auto Group"
ONE_SEGMENT = "HH Income 75K Plus, AUTO Make Honda Intenders"
ONE_SITES = {"QA-TEST Honda": "qatesthonda.test", "QA-TEST Ford": "qatestford.test",
             "QA-TEST Ford Commercial": "qatestford.worktrucks.test"}
ONE_PERIOD = (date(2026, 11, 16), date(2026, 11, 30))


def one_line_pages():
    out = {}
    for i, site in enumerate(ONE_SITES.values()):
        base = f"https://www.{site}"
        out[f"{base}/"] = 50 + i
        for n in range(3):
            out[f"{base}/new/2026-honda-accord-sport-{i}{n}aa11bb22cc"] = 10 + n
            out[f"{base}/used/2022-ford-f-150-xlt-{i}{n}dd33ee44ff"] = 6 + n
        out[f"{base}/service/schedule-service.htm"] = 4 + i
    return out


def one_line_delivery():
    name = f"QATV - {ONE_ADVERTISER} - {ONE_SEGMENT} - PREM OTT/CTV - RFPID - 910111"
    start, end = ONE_PERIOD
    return ai.DeliveryExport(
        source_name="synthetic", delivered_impressions=150000, vcr=0.985, frequency=6.25,
        uniques=24000, booked_impressions=149000,
        daily_delivery=[(date(2026, 11, 16 + i), 10000) for i in range(15)],
        campaign_lines=[{"name": name, "segment": ONE_SEGMENT, "campaign_id": ONE_LINE,
                         "geo": "ZIP LIST", "impressions": 150000, "households": 24000,
                         "frequency": 6.25, "start": start, "end": date(2026, 12, 31),
                         "vcr": 0.985}],
        line_flights=[{"campaign_id": ONE_LINE, "name": name, "geo": "ZIP LIST", "start": start,
                       "end": end, "impressions": 150000, "uniques": 24000, "frequency": 6.25}],
        line_booked=[{"campaign_id": ONE_LINE, "geo": "ZIP LIST", "start": start, "end": end,
                      "booked": 149000, "delivered": 150000}],
        top_publishers=[("Channel A", 90000, None), ("Channel B", 60000, None)])


def one_line_attribution():
    return ai.AttributionExport(
        source_name="synthetic", client_name=ONE_ADVERTISER, rfpid="RFPID-910111",
        delivered_impressions=150000, attributed_impressions=4500, attributed_rate=0.03,
        attributed_unique_visitors=640,
        # The attribution export spells the stacked audience without the space.
        by_audience=[_row(ONE_SEGMENT.replace(", ", ","), 150000, 4500)],
        by_url=one_line_pages(),
        by_advertiser=[{"client": ONE_ADVERTISER, "pixel": f"QATV - {ONE_ADVERTISER} Pixels",
                        "delivered": 4500, "attributed": 4500, "visitors": 640},
                       {"client": ONE_ADVERTISER, "pixel": "", "delivered": 145500,
                        "attributed": 0, "visitors": 0}],
        rfpid_breakdown=[{"rfpid": "RFPID-910111", "delivered_impressions": 150000,
                          "attributed_impressions": 4500, "attributed_rate": 0.03,
                          "conversion_impressions": 0, "conversion_rate": 0.0}],
        month_rates=[(date(2026, 11, 1), 0.03)], flight_start=ONE_PERIOD[0],
        flight_end=ONE_PERIOD[1])


def analyst_rows():
    """The Analyst's Full Analysis rows for the three dealers: a vehicle
    listed under /new and /cpo on one site, the same vehicle on two sites, a
    VIN, a row that joined three addresses and reads sold, and pages that
    are not vehicles."""
    def row(url, dealer, category, status, views=3, vin="N/A", kind="Used", name=""):
        return {"Page Url": url, "Attributed Unique Visitors": str(views), "Category": category,
                "Dealer": dealer, "Sold_Status": status, "Is Sold": str(status.startswith("SOLD")),
                "Vehicle Name": name, "VIN": vin, "Type": kind}
    honda, ford, work = (f"https://www.{s}" for s in ONE_SITES.values())
    return [
        row(f"{honda}/", "QA-TEST Honda", "Homepage", "N/A"),
        row(f"{honda}/new/2026-honda-accord-sport-00aa11bb22cc", "QA-TEST Honda", "New VDP",
            "SOLD (404 Error)", 9, kind="New"),
        row(f"{honda}/cpo/2026-honda-accord-sport-00aa11bb22cc", "QA-TEST Honda", "Used VDP",
            "SOLD (404 Error)", 2),
        row(f"{honda}/used/2022-ford-f-150-xlt-00dd33ee44ff", "QA-TEST Honda", "Used VDP",
            "Available", 5),
        row(f"{ford}/used/2022-ford-f-150-xlt-00dd33ee44ff", "QA-TEST Ford", "Used VDP",
            "SOLD (404 Error)", 4),
        row(f"{ford}/new/2026-ford-f-150-lariat-10aa11bb22cc", "QA-TEST Ford", "New VDP",
            "SOLD (Out of Stock Overlay)", 7, vin="1FTFW1E50NFA00001", kind="New"),
        row(f"{ford}/new/2026-ford-f-150-xl-11aa11bb22cc%0Ahttps:/www.qatestford.test/used/"
            f"2021-ford-escape-se-12aa11bb22cc%0Ahttps:/www.qatestford.test/used/"
            f"2020-ford-edge-sel-13aa11bb22cc", "QA-TEST Ford", "New VDP", "SOLD (404 Error)", 1,
            kind="New"),
        row(f"{work}/work-truck/2026-ford-f-550-super-cab-drw-dump-truck-25655462",
            "QA-TEST Ford Commercial", "New VDP", "Available", 6, vin="1FDUF5HT5TDA00002",
            kind="New"),
        row(f"{work}/service", "QA-TEST Ford Commercial", "Service", "N/A"),
        row("https://www.qatestother.test/used/2020-kia-soul-99aa11bb22cc", "QA-TEST Other Dealer",
            "Used VDP", "SOLD (404 Error)", 2),
    ]
