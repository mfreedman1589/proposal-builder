"""A Premion contract PDF's ZIP lists: geo target name -> ZIP codes.

A contract lists each geo target in its own "Zip Codes" table (RFPI,
Geography, GEO Target Name, Included Zip Codes, Excluded Zip Codes). A table
that breaks across a page continues on the next page without its header. A
store's ZIP list is the target whose name matches the geo name on the
store's delivery line. Names drop a suffix mid-flight ("5 Mile Radius 10100
Test St-Northtown" becomes "5 Mile Radius 10100 Test St"), so the match is on
the stem (`geo_stem`).

A list is read or pasted, never estimated: a store with no list has none.

Pure apart from `parse_contract_pdf`, which opens the file with pdfplumber.
"""
import re
from dataclasses import dataclass, field

ZIP_RE = re.compile(r"(?<!\d)(\d{5})(?!\d)")
_RFPID_RE = re.compile(r"RFPID-\d+", re.I)
_RFPI_RE = re.compile(r"RFPI\s*-\s*(\d+)", re.I)
_GEO_HEADER = "geo target name"
_INCLUDED_HEADER = "included zip codes"
_EXCLUDED_HEADER = "excluded zip codes"


class ContractParseError(Exception):
    """The file is not a contract this reader understands; the message is
    written for a rep."""


@dataclass
class GeoTarget:
    name: str
    zips: list = field(default_factory=list)          # included, in the contract's order
    excluded: list = field(default_factory=list)
    rfpis: list = field(default_factory=list)

    @property
    def stem(self):
        return geo_stem(self.name)


@dataclass
class Contract:
    rfpid: str = ""
    targets: list = field(default_factory=list)       # [GeoTarget], in document order


def _text(cell):
    return re.sub(r"\s+", " ", str(cell or "")).strip()


def _zips(cell):
    seen, out = set(), []
    for z in ZIP_RE.findall(str(cell or "")):
        if z not in seen:
            seen.add(z)
            out.append(z)
    return out


def geo_stem(name):
    """A geo name without its "Zip Option - " lead and without a trailing
    "-Place" suffix, lower case: what a contract's target and a delivery
    line's geo share when one of them dropped the suffix."""
    text = _text(name)
    text = re.sub(r"^zip option\s*-\s*", "", text, flags=re.I)
    text = re.sub(r"-[A-Za-z][A-Za-z .']*$", "", text)
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def radius_address(name, state=""):
    """The street address a radius geo is drawn round, for the geocoder:
    "Zip Option - 5 Mile Radius 100 Main St-Anytown" -> "100 Main St,
    Anytown" (with `state` added when given). "" for a name that is not a
    radius round an address."""
    match = re.search(r"mile radius\s+(\d.*)$", _text(name), flags=re.I)
    if not match:
        return ""
    street, _dash, place = match.group(1).strip().rpartition("-")
    if not street or not re.fullmatch(r"[A-Za-z][A-Za-z .']*", place.strip()):
        street, place = match.group(1).strip(), ""
    parts = [street.strip(), place.strip(), str(state or "").strip()]
    return ", ".join(part for part in parts if part)


def targets_from_tables(tables):
    """[GeoTarget] from a document's tables in reading order (each a list of
    rows of cells, as pdfplumber returns them). A target named twice has its
    lists merged."""
    columns = None
    by_stem, order = {}, []
    for table in tables:
        for row in table or ():
            cells = [_text(c) for c in row]
            low = [c.lower() for c in cells]
            if _GEO_HEADER in low and _INCLUDED_HEADER in low:
                columns = (low.index(_GEO_HEADER), low.index(_INCLUDED_HEADER),
                           low.index(_EXCLUDED_HEADER) if _EXCLUDED_HEADER in low else None)
                continue
            if columns is None or not cells or not _RFPI_RE.match(cells[0]):
                continue
            geo, included, excluded = columns
            if max(geo, included) >= len(cells) or not cells[geo]:
                continue
            zips = _zips(row[included])
            if not zips:
                continue
            target = GeoTarget(name=cells[geo], zips=zips,
                               excluded=_zips(row[excluded]) if excluded is not None
                               and excluded < len(row) else [],
                               rfpis=_RFPI_RE.findall(cells[0]))
            known = by_stem.get(target.stem)
            if known is None:
                by_stem[target.stem] = target
                order.append(target)
            else:
                known.zips += [z for z in target.zips if z not in known.zips]
                known.excluded += [z for z in target.excluded if z not in known.excluded]
                known.rfpis += [r for r in target.rfpis if r not in known.rfpis]
    return order


def parse_contract_pdf(path):
    """The contract's geo targets and their ZIP lists. Raises
    ContractParseError (worded for a rep) when the file has no text layer or
    no ZIP table."""
    import pdfplumber
    try:
        with pdfplumber.open(path) as pdf:
            text = "\n".join((page.extract_text() or "") for page in pdf.pages)
            tables = [t for page in pdf.pages for t in page.extract_tables()]
    except Exception as exc:                                              # noqa: BLE001
        raise ContractParseError(
            "That file could not be read as a PDF. Upload the Premion contract PDF, or paste "
            "each store's ZIP codes instead.") from exc
    if not text.strip():
        raise ContractParseError(
            "That PDF is a scan with no text in it, so its ZIP codes can't be read. Upload the "
            "contract PDF from Salesforce, or paste each store's ZIP codes instead.")
    targets = targets_from_tables(tables)
    if not targets:
        raise ContractParseError(
            "No ZIP code lists were found in that PDF. A Premion contract lists them under "
            "\"Zip Codes\" for each geo target. Paste each store's ZIP codes instead.")
    match = _RFPID_RE.search(text)
    return Contract(rfpid=match.group(0).upper() if match else "", targets=targets)


def match_targets(targets, geo_names):
    """{geo name: GeoTarget} for each delivery-line geo name whose stem is a
    contract target's. A name with no target is left out: it has no list."""
    by_stem = {t.stem: t for t in targets}
    return {name: by_stem[geo_stem(name)] for name in geo_names if geo_stem(name) in by_stem}


def parse_zip_paste(text):
    """The ZIP codes a rep pasted, in order, each once."""
    return _zips(text)
