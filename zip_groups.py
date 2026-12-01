"""ZIP groups: a client's own regions (and, optionally, the branches or
stores inside them) as lists of ZIP codes, and the attributed-rate rollups
built from them (wrap-up bank review, 2026-11-30).

Two sources, one shape:
  * an uploaded CSV/XLSX -- columns ZIP, group, optional subgroup (and,
    optionally, campaign and tier);
  * an insertion order's exhibit tables (PDF) -- any table with a "ZIP
    Codes" column, a region-like column (Market/Region/Group) and a first
    column naming the branch/store. Each exhibit's title ("Retail ZIP
    Targeting by Branch") names its campaign.

No rep step is required: without a ZIP-group file the report is unchanged.

**A ZIP counts toward exactly one group** -- the first group the source
lists it under -- so group totals reconcile exactly with the attribution
export's own ZIP table; a ZIP in no list falls in an "outside the ZIP lists"
row. Subgroups are different: a ZIP on a shared rotation counts toward every
branch that lists it (the slide's footnote says so), because a branch area is
a catchment, not a partition. Pure: no Streamlit, no DB.
"""
import csv
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

ZIP_RE = re.compile(r"\b(\d{5})(?:-\d{4})?\b")
OUTSIDE_LABEL = "Outside the ZIP lists"
GROUP_HEADERS = ("region", "market", "group", "area", "territory", "dma")
SUBGROUP_HEADERS = ("branch", "location", "store", "subgroup", "office", "site", "dealer")
TIER_HEADERS = ("priority", "tier")
CAMPAIGN_HEADERS = ("campaign", "audience", "line")
ZIP_HEADERS = ("zip", "zipcode", "zip code", "postal", "zips")


class ZipGroupParseError(Exception):
    """A plain-language reason the file can't be read as ZIP groups."""


@dataclass
class ZipGroupRow:
    zip: str
    group: str
    subgroup: str = ""
    tier: str = ""
    campaign: str = ""


@dataclass
class ZipGroups:
    source: str = ""                 # "upload" or "io"
    source_name: str = ""
    rows: list = field(default_factory=list)          # [ZipGroupRow], source order
    group_noun: str = "region"
    subgroup_noun: str = ""           # "" when the source has no subgroup column
    campaigns: list = field(default_factory=list)    # campaign labels, source order
    warnings: list = field(default_factory=list)

    @property
    def groups(self):
        return list(dict.fromkeys(r.group for r in self.rows if r.group))

    @property
    def has_subgroups(self):
        return any(r.subgroup for r in self.rows)


def _norm_zip(value):
    text = str(value or "").strip()
    if re.fullmatch(r"\d{3,4}(\.0)?", text):     # a spreadsheet dropped the leading zeros
        text = text.split(".")[0].zfill(5)
    match = ZIP_RE.search(text)
    return match.group(1) if match else None


def _clean(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _title_case_region(text):
    text = _clean(text)
    return text[:1].upper() + text[1:] if text else text


def _find_col(headers, names):
    for i, h in enumerate(headers):
        if any(h == n or h.startswith(n) for n in names):
            return i
    return None


def _noun_from_header(header, default):
    h = (header or "").strip().lower()
    if h in ("market", "region", "area", "territory"):
        return "region"
    return h.rstrip("s") or default


def _rows_from_table(table, campaign=""):
    """ZipGroupRows from one table (list of rows, first row the header), or
    None when it isn't a ZIP-group table. A cell may hold one ZIP or a list."""
    if not table or len(table) < 2:
        return None, None
    headers = [_clean(c).lower() for c in table[0]]
    zip_col = next((i for i, h in enumerate(headers) if "zip code" in h), None)
    if zip_col is None:
        zip_col = _find_col(headers, ZIP_HEADERS)
    group_col = _find_col(headers, GROUP_HEADERS)
    if zip_col is None or group_col is None:
        return None, None
    sub_col = _find_col(headers, SUBGROUP_HEADERS)
    if sub_col is None and group_col != 0 and zip_col != 0:
        sub_col = 0                     # the exhibit's first column names the branch
    tier_col = _find_col(headers, TIER_HEADERS)
    camp_col = _find_col(headers, CAMPAIGN_HEADERS)
    count_col = next((i for i, h in enumerate(headers) if h in ("zips", "zip count", "count")
                      and i != zip_col), None)
    rows, warnings = [], []
    for raw in table[1:]:
        cells = list(raw) + [None] * (len(headers) - len(raw))
        group = _title_case_region(cells[group_col])
        if not group:
            continue
        zips = [m.group(1) for m in ZIP_RE.finditer(_clean(cells[zip_col]))]
        if not zips:
            one = _norm_zip(cells[zip_col])
            zips = [one] if one else []
        sub = _clean(cells[sub_col]) if sub_col is not None else ""
        if count_col is not None:
            try:
                expected = int(str(cells[count_col]).strip())
            except (TypeError, ValueError):
                expected = None
            if expected is not None and expected != len(zips):
                warnings.append(f"{sub or group}: the table says {expected} ZIPs and lists "
                                f"{len(zips)}.")
        for z in zips:
            rows.append(ZipGroupRow(
                zip=z, group=group, subgroup=sub,
                tier=_clean(cells[tier_col]) if tier_col is not None else "",
                campaign=_clean(cells[camp_col]) if camp_col is not None else campaign))
    meta = {"group_noun": _noun_from_header(headers[group_col], "region"),
            "subgroup_noun": (_noun_from_header(headers[sub_col], "") if sub_col is not None
                              else ""),
            "warnings": warnings}
    return rows, meta


_EXHIBIT_TITLE_RE = re.compile(r"Exhibit\s+\S+\s*[·:–—-]\s*(.+?)\s+ZIP\s+Targeting", re.I)


def parse_io_pdf(path):
    """ZipGroups from an insertion order's exhibit tables, or None when the
    PDF has none. The exhibit title on each page names the campaign."""
    import pdfplumber

    rows, meta_seen, warnings = [], None, []
    with pdfplumber.open(str(path)) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            title = _EXHIBIT_TITLE_RE.search(text)
            campaign = _clean(title.group(1)) if title else ""
            for table in page.extract_tables() or []:
                got, meta = _rows_from_table(table, campaign)
                if got:
                    rows += got
                    meta_seen = meta_seen or meta
                    warnings += meta["warnings"]
    if not rows:
        return None
    return ZipGroups(source="io", source_name=Path(str(path)).name, rows=rows,
                     group_noun=meta_seen["group_noun"], subgroup_noun=meta_seen["subgroup_noun"],
                     campaigns=list(dict.fromkeys(r.campaign for r in rows if r.campaign)),
                     warnings=warnings)


def _table_from_spreadsheet(path):
    suffix = Path(str(path)).suffix.lower()
    if suffix == ".csv":
        raw = Path(str(path)).read_bytes().decode("utf-8-sig", errors="replace")
        return [list(r) for r in csv.reader(io.StringIO(raw))]
    import openpyxl
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    for ws in wb.worksheets:
        table = [list(r) for r in ws.iter_rows(values_only=True) if any(c not in (None, "") for c in r)]
        # The header row is the first row naming a ZIP column.
        for i, row in enumerate(table[:10]):
            if any(_clean(c).lower() in ZIP_HEADERS or "zip" in _clean(c).lower() for c in row):
                return table[i:]
    return []


def parse_spreadsheet(path):
    """ZipGroups from a CSV/XLSX: ZIP, group, optional subgroup (header names
    are matched loosely). Raises ZipGroupParseError naming what's missing."""
    table = _table_from_spreadsheet(path)
    if not table:
        raise ZipGroupParseError("The file has no rows.")
    headers = [_clean(c).lower() for c in table[0]]
    if _find_col(headers, ZIP_HEADERS) is None:
        raise ZipGroupParseError("The file needs a ZIP column.")
    if _find_col(headers, GROUP_HEADERS) is None:
        # Two columns and no recognisable group header: the second column is the group.
        if len(headers) >= 2:
            zip_col = _find_col(headers, ZIP_HEADERS)
            other = next(i for i in range(len(headers)) if i != zip_col)
            headers[other] = "group"
            table = [headers] + table[1:]
        else:
            raise ZipGroupParseError("The file needs a group column beside the ZIPs.")
    rows, meta = _rows_from_table(table)
    if not rows:
        raise ZipGroupParseError("No ZIP codes were found under the ZIP column.")
    return ZipGroups(source="upload", source_name=Path(str(path)).name, rows=rows,
                     group_noun=meta["group_noun"] if meta["group_noun"] != "group" else "group",
                     subgroup_noun=meta["subgroup_noun"],
                     campaigns=list(dict.fromkeys(r.campaign for r in rows if r.campaign)),
                     warnings=meta["warnings"])


def parse_zip_groups(path):
    """ZipGroups from any supported file, or None when a PDF carries no
    exhibit. Raises ZipGroupParseError for an unreadable spreadsheet."""
    if Path(str(path)).suffix.lower() == ".pdf":
        return parse_io_pdf(path)
    return parse_spreadsheet(path)


def to_dict(groups):
    """JSON-safe form (stored on the logged report so a rebuild matches)."""
    if groups is None:
        return None
    return {"source": groups.source, "source_name": groups.source_name,
            "group_noun": groups.group_noun, "subgroup_noun": groups.subgroup_noun,
            "campaigns": list(groups.campaigns), "warnings": list(groups.warnings),
            "rows": [[r.zip, r.group, r.subgroup, r.tier, r.campaign] for r in groups.rows]}


def from_dict(data):
    if not data:
        return None
    if isinstance(data, ZipGroups):
        return data
    return ZipGroups(source=data.get("source", ""), source_name=data.get("source_name", ""),
                     group_noun=data.get("group_noun") or "region",
                     subgroup_noun=data.get("subgroup_noun") or "",
                     campaigns=list(data.get("campaigns") or []),
                     warnings=list(data.get("warnings") or []),
                     rows=[ZipGroupRow(*r) for r in data.get("rows") or []])


# ---------------------------------------------------------------------------
# Rollups
# ---------------------------------------------------------------------------
def group_of_zip(groups):
    """{zip: group}: the FIRST group the source lists each ZIP under."""
    out = {}
    for r in groups.rows:
        out.setdefault(r.zip, r.group)
    return out


def _rate(attributed, delivered):
    return attributed / delivered if delivered else 0.0


def group_rollup(groups, zip_rows):
    """Attributed rate by group from the export's ZIP rows (objects with
    .label, .delivered_impressions, .attributed_impressions). Each ZIP counts
    once; the totals equal the export's. Returns {"rows": [{"group",
    "delivered", "attributed", "rate", "multiple", "impression_share",
    "response_share"}] sorted by rate (an "outside" row last), "delivered",
    "attributed", "rate"}."""
    owner = group_of_zip(groups)
    sums = {}
    for z in zip_rows or []:
        key = owner.get(str(z.label).zfill(5), OUTSIDE_LABEL)
        d, a = sums.get(key, (0, 0))
        sums[key] = (d + int(z.delivered_impressions or 0), a + int(z.attributed_impressions or 0))
    delivered = sum(d for d, _a in sums.values())
    attributed = sum(a for _d, a in sums.values())
    campaign_rate = _rate(attributed, delivered)
    rows = []
    for g, (d, a) in sums.items():
        if not d and g == OUTSIDE_LABEL:
            continue
        rows.append({"group": g, "delivered": d, "attributed": a, "rate": _rate(a, d),
                     "multiple": (_rate(a, d) / campaign_rate) if campaign_rate else None,
                     "impression_share": d / delivered if delivered else 0.0,
                     "response_share": a / attributed if attributed else 0.0,
                     "outside": g == OUTSIDE_LABEL})
    rows.sort(key=lambda r: (r["outside"], -r["rate"]))
    return {"rows": rows, "delivered": delivered, "attributed": attributed, "rate": campaign_rate}


def tier_rollup(groups, zip_rows):
    """Attributed rate by tier (e.g. High/Low priority), when the source has
    tiers. A ZIP counts toward the first tier listing it. [] otherwise."""
    tier_of = {}
    for r in groups.rows:
        if r.tier:
            tier_of.setdefault(r.zip, r.tier)
    if len(set(tier_of.values())) < 2:
        return []
    sums = {}
    for z in zip_rows or []:
        t = tier_of.get(str(z.label).zfill(5))
        if not t:
            continue
        d, a = sums.get(t, (0, 0))
        sums[t] = (d + int(z.delivered_impressions or 0), a + int(z.attributed_impressions or 0))
    return [{"tier": t, "delivered": d, "attributed": a, "rate": _rate(a, d)}
            for t, (d, a) in sorted(sums.items(), key=lambda kv: -_rate(kv[1][1], kv[1][0]))]


def subgroup_rollup(groups, zip_rows):
    """Attributed rate by subgroup, grouped by group: [{"group", "rate",
    "subgroups": [{"subgroup", "delivered", "attributed", "rate", "zips"}]
    sorted by rate}] with groups in the group rollup's rate order. A ZIP
    listed under two subgroups counts toward both. [] without subgroups."""
    if not groups.has_subgroups:
        return []
    by_zip = {str(z.label).zfill(5): z for z in zip_rows or []}
    members, parent = {}, {}
    for r in groups.rows:
        if not r.subgroup:
            continue
        key = (r.group, r.subgroup)
        members.setdefault(key, set()).add(r.zip)
        parent.setdefault(r.subgroup, r.group)
    # A subgroup listed under two groups (rare) stays with its first group.
    merged = {}
    for (g, s), zips in members.items():
        if parent[s] != g:
            continue
        merged.setdefault((g, s), set()).update(zips)
    for (g, s), zips in members.items():
        if parent[s] != g:
            merged[(parent[s], s)].update(zips)
    order = [r["group"] for r in group_rollup(groups, zip_rows)["rows"]]
    out = {}
    for (g, s), zips in merged.items():
        d = sum(int(by_zip[z].delivered_impressions or 0) for z in zips if z in by_zip)
        a = sum(int(by_zip[z].attributed_impressions or 0) for z in zips if z in by_zip)
        if not d:
            continue
        out.setdefault(g, []).append({"subgroup": s, "delivered": d, "attributed": a,
                                      "rate": _rate(a, d), "zips": len(zips)})
    result = []
    for g in order:
        if g in out:
            subs = sorted(out[g], key=lambda r: -r["rate"])
            result.append({"group": g, "subgroups": subs})
    return result
