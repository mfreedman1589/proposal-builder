"""Build the ZIP -> city lookup the attribution report's ZIP table names its
Area column from (community college review, 2026-11-23).

    python build_zip_cities.py [--out zip_cities.json.gz] [--source US.zip|US.txt]

The ZIP slide's Area column used to name the Census place nearest the ZIP's
own centroid -- a guess, and a wrong one where ZIPs cross town lines (20011,
a DC ZIP, read "Takoma Park"; 20783 "College Park"; 20705 "Greenbelt"). A
ZIP's city is a postal fact, so it comes from a postal table instead.

Source: GeoNames postal codes, US file (https://download.geonames.org/export/
zip/US.zip), licensed CC BY 4.0 -- attribution: "GeoNames
(https://www.geonames.org)". One row per ZIP: postal code, place name (the
USPS city), state name, state code. Written as {zip: [city, state code]},
about 300KB gzipped. Downloads cache under ../proposal-builder-assets/geo,
same as the other build_*.py scripts. Output is deterministic for a given
input file; rerun to refresh.
"""
import gzip
import io
import json
import sys
import urllib.request
import zipfile
from pathlib import Path

SOURCE_URL = "https://download.geonames.org/export/zip/US.zip"
REPO = Path(__file__).resolve().parent
CACHE = REPO.parent / "proposal-builder-assets" / "geo"
DEFAULT_OUT = REPO / "zip_cities.json.gz"


def _read_source(source):
    """The GeoNames US.txt text, from a local .zip/.txt or the cached/fresh
    download."""
    if source is None:
        CACHE.mkdir(parents=True, exist_ok=True)
        source = CACHE / "geonames_US.zip"
        if not source.exists():
            print(f"downloading {SOURCE_URL}")
            urllib.request.urlretrieve(SOURCE_URL, source)
    source = Path(source)
    if source.suffix.lower() == ".zip":
        with zipfile.ZipFile(source) as zf:
            return zf.read("US.txt").decode("utf-8")
    return source.read_text(encoding="utf-8")


def build(text):
    out = {}
    for line in io.StringIO(text):
        cols = line.rstrip("\n").split("\t")
        if len(cols) < 5 or cols[0] != "US":
            continue
        zip_code, city, state = cols[1].strip().zfill(5), cols[2].strip(), cols[4].strip()
        if zip_code and city and zip_code not in out:
            out[zip_code] = [city, state]
    return dict(sorted(out.items()))


def main(argv):
    out_path, source = DEFAULT_OUT, None
    if "--out" in argv:
        out_path = Path(argv[argv.index("--out") + 1])
    if "--source" in argv:
        source = argv[argv.index("--source") + 1]
    table = build(_read_source(source))
    payload = {"source": SOURCE_URL, "license": "CC BY 4.0 -- GeoNames (https://www.geonames.org)",
               "zips": table}
    with gzip.open(out_path, "wt", encoding="utf-8") as fh:
        json.dump(payload, fh, separators=(",", ":"), sort_keys=True)
    print(f"{len(table):,} ZIPs -> {out_path} ({out_path.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main(sys.argv[1:])
