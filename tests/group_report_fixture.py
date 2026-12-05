"""A synthetic grouped advertiser for tests/test_group_report.py: 14 advertiser
names, 13 stores, one central pixel. QA-TEST names only; nothing here comes
from a real client's files.

The attribution export is written as a real workbook (so the parser is under
test too); delivery and retargeting are built as the parser leaves them.
"""
from datetime import date, datetime

import openpyxl

import attribution_import as ai

G = "QA-TEST Motors"
CENTRAL = f"STN - {G} - Direct Pixels"
# (advertiser, rfpid, delivered, own attributed or None, central attributed,
#  own visitors, site, retargeting (impressions, clicks, destination, creative) or None)
ROWS = [
    ("North Ford", 900101, 200000, 24000, 1200, 900, "qatestmotorsnorthford.test",
     (20000, 110, None, "North Ford 30")),
    ("Ford of Southside", 900102, 230000, None, 300, 0, "qatestmotorsfordsouthside.test",
     (21000, 120, None, "Southside Ford 30")),
    ("Southside Ford", 900103, 150000, 5800, 5400, 520, "qatestmotorsfordsouthside.test", None),
    ("East Toyota", 900104, 260000, 3400, 320, 330, "qatestmotorstoyotaeast.test",
     (42000, 228, "qatestmotorstoyotawest.test", "East Toyota 30")),
    ("West Toyota", 900105, 100000, 1400, 130, 150, "qatestmotorstoyotawest.test",
     (15000, 60, None, "West Toyota 30")),
    ("Lakeside GMC", 900106, 230000, 3200, 900, 300, "qatestmotorsgmclakeside.test",
     (30000, 120, None, "Lakeside Chevy GMC 30")),
    ("Riverton Honda", 900107, 260000, 3300, 380, 310, "qatestmotorsrivertonhonda.test",
     (40000, 190, None, "Riverton Honda 30")),
    ("Hilltop Kia", 900108, 160000, 2100, 200, 210, "qatestmotorshilltopkia.test",
     (16000, 75, None, "Hilltop Kia 30")),
    ("Bayview Nissan", 900109, 170000, 2200, 30, 200, "qatestmotorsbayviewnissan.test", None),
    ("Parkway Subaru", 900110, 200000, 1600, 300, 160, "qatestmotorsparkwaysubaru.test",
     (22000, 100, None, "Parkway Subaru 30")),
    ("Midtown Mazda", 900111, 165000, 1340, 240, 130, "qatestmotorsmidtownmazda.test",
     (17000, 90, None, "Midtown Mazda 30")),
    ("Old Mill Hyundai", 900112, 130000, 1100, 140, 110, "qatestmotorsoldmillhyundai.test",
     (13000, 60, None, "Old Mill Hyundai 30")),
    ("Harbor Volvo", 900113, 100000, 250, 30, 30, "qatestmotorsharborvolvo.test",
     (9000, 33, None, "Harbor Volvo 30")),
    ("Summit Buick", 900114, 300000, 2500, 270, 250, "qatestmotorssummitbuick.test",
     (47000, 210, None, "Summit Buick 30")),
]
GROUP_SITE = "qatestmotors.test"
STRAY_SITE = "qatestmotorschevylakeside.test"   # no campaign of its own
PERIOD = (date(2026, 11, 1), date(2026, 11, 30))


def adv(name):
    return f"{G} {name}"


def vehicle_urls(site, index, count):
    """`count` more vehicle pages for a site, each with its own made-up VIN."""
    return [[f"https://www.{site}/{'new' if i % 2 else 'used'}/2025/make/model/"
             f"1HGTESTVH{index:02d}{i:06d}", 4 + i % 5] for i in range(count)]


def write_attribution(path, rows=ROWS, central=CENTRAL, extra_vehicles=0):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    def tab(title, header, data):
        ws = wb.create_sheet(title)
        ws.append(header)
        for line in data:
            ws.append(line)

    delivered = sum(r[2] for r in rows)
    attributed = sum((r[3] or 0) + (r[4] if central else 0) for r in rows)
    tab("Untitled Widget", ["Delivered Impressions", "Attributed Impressions", "Attributed Rate"],
        [[delivered, attributed, attributed / delivered]])
    tab("Untitled Widget_1", ["Attributed Unique Visitors", "Attributed Unique Visitor Rate"],
        [[2900, 2900 / delivered]])
    dims = ["Delivered Impressions", "Attributed Impressions", "Attributed Rate",
            "Conversion Impressions", "Conversion Impressions Rate"]
    tab("BY AUDIENCE", ["Audience Name"] + dims,
        [["AUTO Intenders", delivered, attributed, attributed / delivered, 0, 0.0]])
    urls, seen = [], set()
    for _name, _rf, _d, _own, _c, _v, site, _rt in rows:
        if site in seen:
            continue
        seen.add(site)
        urls += [[f"https://www.{site}/", 40],
                 [f"https://www.{site}/new-inventory/index.htm", 25],
                 [f"https://www.{site}/new/2026/make/model/1HGCM82633A004352", 30],
                 [f"https://www.{site}/used/2022/make/model/2HGFC2F59NH512345", 35],
                 [f"https://www.{site}/service/schedule.htm", 6]]
        urls += vehicle_urls(site, len(seen), extra_vehicles)
    urls += [[f"https://www.{GROUP_SITE}/", 50],
             [f"https://www.{GROUP_SITE}/used/2021/make/model/3FA6P0H75HR123456", 120],
             [f"https://www.{STRAY_SITE}/", 2]]
    tab("PAGE VISITS", ["Page Url", "Attributed Unique Visitors"], urls)
    weeks = [datetime(2026, 11, d) for d in (2, 9, 16, 23)]
    share = [0.2, 0.25, 0.3, 0.25]
    tab("BY WEEK", ["Date"] + dims,
        [[w, round(delivered * s), round(attributed * s), attributed / delivered, 0, 0.0]
         for w, s in zip(weeks, share)])
    tab("BY RFPID", ["Rfpid"] + dims,
        [[f"RFPID-{rf}", d, (own or 0) + (c if central else 0),
          ((own or 0) + (c if central else 0)) / d, 0, 0.0]
         for _n, rf, d, own, c, _v, _s, _rt in rows])
    advertiser = []
    for name, _rf, d, own, c, visitors, _s, _rt in rows:
        used = 0
        if own is not None:
            advertiser.append([adv(name), f"STN - {adv(name)} Pixel", own, own, visitors])
            used += own
        if central:
            advertiser.append([adv(name), central, c, c, max(1, c // 10)])
            used += c
        advertiser.append([adv(name), None, d - used, 0, 0])
    tab("WEBSITE ATTRIBUTION ADVERTISER",
        ["Client", "Advertiser Pixel", "Delivered Impressions", "Attributed Impressions",
         "Attributed Unique Visitors"], advertiser)
    wb.save(path)
    return path


def delivery_for(rows=ROWS, extra=()):
    """A delivery export as the parser leaves it. Southside's Spanish buy is
    two lines sharing one goal; Bayview launched mid-month; Harbor is short
    of goal; Summit's flight runs past the data."""
    lines = []
    for name, rf, d, *_rest in rows:
        start, end, booked, got = PERIOD[0], PERIOD[1], round(d / 1.004), d - 300
        campaign = f"STN - {adv(name)} - AUTO Intenders - PREM OTT/CTV - RFPID - {rf}"
        if name == "Southside Ford":
            start = date(2026, 11, 10)
            lines.append({"campaign": f"STN - {adv(name)} - DEMO Spanish Speakers - PREM OTT/CTV "
                                      f"- RFPID - {rf}", "start": start, "end": end,
                          "booked": booked, "delivered": round(got * 0.3)})
            lines.append({"campaign": f"STN - {adv(name)} - PREM OTT/CTV - RFPID - {rf}",
                          "start": start, "end": end, "booked": booked,
                          "delivered": got - round(got * 0.3)})
            continue
        if name == "Bayview Nissan":
            start = date(2026, 11, 17)
        if name == "Harbor Volvo":
            got = round(booked * 0.80)
        if name == "Summit Buick":
            end, booked = date(2026, 12, 30), round(d * 2)
        lines.append({"campaign": campaign, "start": start, "end": end, "booked": booked,
                      "delivered": got})
    lines += list(extra)
    total = sum(line["delivered"] for line in lines)
    return ai.DeliveryExport(
        source_name="synthetic", delivered_impressions=total, vcr=0.97, frequency=5.2,
        uniques=400000, booked_lines=lines,
        daily_delivery=[(date(2026, 11, d), total // 30) for d in range(1, 31)],
        top_publishers=[("Channel A", total // 2, None), ("Channel B", total // 4, None)],
        channel_vcr={"Channel A": 0.98, "Channel B": 0.96},
        by_daypart=[("9AM - 4PM", total // 2), ("7PM - MID", total // 2)],
        ctv_impressions=round(total * 0.98))


def retargeting_for(rows=ROWS):
    ott = ai.OTTRetargetingExport(source_name="synthetic")
    for name, rf, _d, _own, _c, _v, site, rt in rows:
        if not rt:
            continue
        impressions, clicks, destination, creative = rt
        line = (f"PR1_STN_{adv(name)}_OTT_Retargeting_PreRoll_RFPID-{rf}_11/20/26-3/31/27"
                f"_PAUSED")
        ott.campaign_lines.append({"name": line, "rfpid": f"RFPID-{rf}",
                                   "impressions": impressions, "clicks": clicks,
                                   "ctr": clicks / impressions})
        ott.by_creative.append(ai.OTTCreativeRow(
            creative_name=creative, destination_url=f"https://www.{destination or site}/?utm=x",
            ad_size="", impressions=impressions, clicks=clicks, ctr=clicks / impressions,
            campaign=line))
        ott.impressions += impressions
        ott.clicks += clicks
    ott.ctr = ott.clicks / ott.impressions
    return ott
