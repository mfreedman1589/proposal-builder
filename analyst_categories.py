"""The Auto-Sales Analyst's page categories (its Traffic Mix), ported.

Pure: a URL (and an optional page title) in, a category out. No network, no
Streamlit. The rules are the Analyst's own `categorize`, `get_year` and
`extract_type` (auto-analyst app.py), kept line for line so the two tools
put the same page in the same category and the category names match the
Analyst's report exactly. The Analyst reads the URL only; `title` is
accepted for the caller's convenience and deliberately not used, since
using it would make the two tools disagree.

Each category maps to a universal page stage (page_stages.STAGES) so the
dealer report's headline, takeaways and saved page map keep working:

    Homepage              -> entry
    New Car Search        -> explore
    Used Car Search       -> explore
    General Search        -> explore
    New VDP               -> evaluate
    Used VDP              -> evaluate
    Incentives/Offers     -> evaluate
    Online Conversions    -> act
    Service               -> existing (sales goal); act (a service goal)
    Other                 -> no stage of its own: the page keeps the stage
                             classifier's answer (a store page is Act)
"""
import re
from urllib.parse import urlparse

CATEGORIES = ("Homepage", "New Car Search", "Used Car Search", "General Search", "New VDP",
              "Used VDP", "Incentives/Offers", "Online Conversions", "Service", "Other")

CATEGORY_STAGE = {
    "Homepage": "entry",
    "New Car Search": "explore", "Used Car Search": "explore", "General Search": "explore",
    "New VDP": "evaluate", "Used VDP": "evaluate", "Incentives/Offers": "evaluate",
    "Online Conversions": "act",
    "Service": "existing",
    "Other": None,
}

_SERVICE_GOAL = re.compile(r"\b(service|parts|fixed[ -]ops|maintenance|oil change|tires?|repair|"
                           r"collision)\b", re.I)


def get_year(url):
    match = re.search(r'(?:^|[^0-9])((?:19|20)\d{2})(?:$|[^0-9])', str(url))
    return match.group(1) if match else None


def extract_type(url):
    u = str(url).lower()
    if 'used' in u and 'new' not in u:
        return 'Used'
    if 'new' in u and 'used' not in u:
        return 'New'
    if '/used' in u or '-used-' in u or '=used' in u or 'preowned' in u:
        return 'Used'
    if '/new' in u or '-new-' in u or '=new' in u:
        return 'New'
    return 'New' if re.search(r'202[5-7]', u) else 'Used'


RESEARCH_PAGE_PATTERNS = (
    '/blog', '/blogs/', '/news/', '/article', '/research/', '-vs-', '-versus-',
    'comparison', 'trim-level', 'trim-guide', 'buyers-guide', 'buying-guide',
    '-review', '/reviews/', 'model-research', 'showroom/', '/research', '-research',
)


def is_research_page(url):
    """Blog posts, comparisons and model guides carry a year in the URL but
    are not vehicles (the Analyst's own rule)."""
    if extract_vin(url) != 'N/A':
        return False                       # a page carrying a real VIN is a vehicle
    try:
        path = urlparse(str(url) if '://' in str(url) else 'http://' + str(url)).path.lower()
    except Exception:                                                     # noqa: BLE001
        path = str(url).lower()
    return any(p in path for p in RESEARCH_PAGE_PATTERNS)


def _categorize(u):
    """The Analyst's `categorize` as of its TEGNA-public branch (2026-11-05),
    unchanged: 'VDP' before New/Used. Research pages are Other; offers and
    specials come before Service; a URL carrying a real VIN is a vehicle."""
    u = str(u).lower()
    if is_research_page(u):
        return 'Other'
    if any(x in u for x in ['thank', 'confirm', 'success']):
        return 'Online Conversions'
    if u.endswith('.com/') or u.endswith('.com'):
        return 'Homepage'
    if any(x in u for x in ['incentive', 'offers', 'offerdetail', 'specials', 'promotions',
                            'rebate']):
        return 'Incentives/Offers'
    if get_year(u) and extract_vin(u) != 'N/A':
        return 'VDP'
    if any(x in u for x in ['service', 'parts', 'collision', 'appointment', 'maintenance']):
        return 'Service'
    if 'index.htm' in u or u.endswith('searchnew.aspx') or u.endswith('searchused.aspx')             or u.endswith('searchall.aspx'):
        if 'new' in u:
            return 'New Car Search'
        if 'used' in u or 'preowned' in u:
            return 'Used Car Search'
        return 'General Search'
    if get_year(u):
        return 'VDP'
    if any(x in u for x in ['search', 'inventory', 'vehicles']):
        if 'new' in u:
            return 'New Car Search'
        if 'used' in u or 'preowned' in u:
            return 'Used Car Search'
        return 'General Search'
    return 'Other'


def categorize(url, title=None):          # noqa: ARG001 -- the Analyst reads the URL only
    """The Analyst's Traffic Mix category for `url`: one of CATEGORIES. A
    vehicle page is "New VDP" or "Used VDP" by the Analyst's `extract_type`,
    exactly as its report relabels 'VDP'."""
    category = _categorize(url)
    return f"{extract_type(url)} VDP" if category == "VDP" else category


def category_stage(category, goals=()):
    """The universal stage for an Analyst category, or None for "Other"
    (the page keeps the classifier's stage). Service is Existing customer
    unless the campaign goal is about service, when it is Act."""
    if category == "Service" and any(_SERVICE_GOAL.search(str(g or "")) for g in goals or ()):
        return "act"
    return CATEGORY_STAGE.get(category)


# A store's own page on a dealer group's site: under a locations/stores
# folder, or one path segment that is a store name run into a brand
# ("/tysonschevygmc", "/eastside-tysons-toyota").
_STORE_FOLDERS = {"locations", "location", "stores", "store", "dealerships", "dealership",
                  "dealers", "our-dealerships", "our-stores", "our-locations"}
_STORE_BRANDS = ("chevy", "chevrolet", "gmc", "cdjr", "cjdr", "toyota", "honda", "nissan", "hyundai",
                 "kia", "subaru", "mazda", "jeep", "dodge", "chrysler", "ram", "buick", "cadillac",
                 "lincoln", "bmw", "audi", "volkswagen", "vw", "lexus", "acura", "infiniti", "volvo",
                 "mitsubishi", "genesis", "porsche", "mercedes", "ford")
_WEAK_BRANDS = {"ford", "ram", "kia", "mini", "audi", "jeep", "dodge", "lincoln", "genesis", "acura"}
_STORE_NOT = ("parts", "service", "inventory", "search", "new", "used", "specials", "offers",
              "finance", "models", "trucks", "suvs", "cars", "vehicles", "lease")


def is_store_page(url):
    """True for a store location page on a dealer group site."""
    segs = [s for s in urlparse(str(url or "")).path.lower().split("/") if s]
    if not segs:
        return False
    if segs[0] in _STORE_FOLDERS and len(segs) == 2:
        return True
    if len(segs) != 1:
        return False
    seg = re.sub(r"\.(aspx?|html?|php)$", "", segs[0])
    if any(w in seg for w in _STORE_NOT) or get_year(seg):
        return False
    words = re.split(r"[-_]", seg)
    # A store name and a brand as words: "eastside-tysons-toyota".
    if len(words) > 1 and any(w in _STORE_BRANDS for w in words[1:]):
        return True
    # Run together: "tysons" + chevy gmc. A brand that ends ordinary words
    # ("program", "stratford", "mini") counts only beside a second brand.
    last = words[-1]
    for brand in _STORE_BRANDS:
        if last.endswith(brand) and len(last) - len(brand) >= 4:
            rest = last[:-len(brand)]
            if brand not in _WEAK_BRANDS or any(rest.endswith(b) for b in _STORE_BRANDS):
                return True
    return False


# ISO 3779 VIN check-digit transliteration (the Analyst's `extract_vin`
# and `is_plausible_vin`): how a dealer site is recognised from its pages.
_VIN_TRANS = {**{str(d): d for d in range(10)},
              **dict(zip("ABCDEFGHJKLMNPRSTUVWXYZ",
                         [1, 2, 3, 4, 5, 6, 7, 8, 1, 2, 3, 4, 5, 7, 9, 2, 3, 4, 5, 6, 7, 8, 9]))}
_VIN_WEIGHTS = [8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2]


def vin_check_digit_ok(vin):
    try:
        vin = str(vin).upper()
        if len(vin) != 17 or re.search(r'[IOQ]', vin):
            return False
        total = sum(_VIN_TRANS[c] * _VIN_WEIGHTS[i] for i, c in enumerate(vin))
        rem = total % 11
        return vin[8] == ("X" if rem == 10 else str(rem))
    except Exception:                                                   # noqa: BLE001
        return False


def is_plausible_vin(candidate):
    c = str(candidate).upper()
    if len(c) != 17 or re.search(r'[IOQ]', c) or not re.fullmatch(r'[A-HJ-NPR-Z0-9]{17}', c):
        return False
    if vin_check_digit_ok(c):
        return True
    return bool(re.search(r'[G-HJ-NP-Z]', c))


def extract_vin(url):
    """The VIN in a vehicle page's address, or "N/A"."""
    try:
        path = urlparse(str(url)).path.upper().strip('/')
        match = re.search(r'(?:^|[-/])([A-HJ-NPR-Z0-9]{17})(?:[-/\.]|$)', path)
        if match and is_plausible_vin(match.group(1)):
            return match.group(1)
        for token in re.split(r'[^A-HJ-NPR-Z0-9]+', path):
            if len(token) == 17 and is_plausible_vin(token):
                return token
        return "N/A"
    except Exception:                                                   # noqa: BLE001
        return "N/A"
