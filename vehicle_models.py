"""Vehicle model names as a client reads them: one cleaner for every place a
model is shown (the URL report's most-viewed models and the sold-vehicle
scan's sold-by-model), so "F150", "F 150" and "F-150" are one row.

Pure. `model_from_url` reads a vehicle page's address with the scan engine's
own reader when the engine is installed (None without it); `clean_model`
tidies any label, whatever read it.
"""
import re

MULTIWORD_MAKES = ("Land Rover", "Mercedes-Benz", "Alfa Romeo", "Aston Martin", "Rolls-Royce")

# Words written one way whatever case they arrive in.
_WORDS = {
    "4runner": "4Runner", "kia": "Kia", "ram": "Ram", "fe": "Fe", "max": "Max", "bmw": "BMW",
    "gmc": "GMC", "hd": "HD", "ev": "EV", "gt": "GT", "rav4": "RAV4", "cr-v": "CR-V",
    "hr-v": "HR-V", "br-v": "BR-V", "mini": "MINI", "amg": "AMG", "trd": "TRD", "srt": "SRT",
    "zr2": "ZR2", "z71": "Z71", "gr86": "GR86", "bz4x": "bZ4X", "id.4": "ID.4", "ioniq": "Ioniq",
    "mercedes-benz": "Mercedes-Benz", "rolls-royce": "Rolls-Royce", "mach-e": "Mach-E",
    "e-tron": "e-tron", "f-type": "F-TYPE", "f-pace": "F-PACE", "e-pace": "E-PACE",
    "i-pace": "I-PACE", "rio": "Rio", "fit": "Fit", "van": "Van", "cab": "Cab", "s": "S", "x": "X",
}
_SUPER_DUTY = ("F-250", "F-350", "F-450", "F-550")
_US_STATES = {"al", "ak", "az", "ar", "ca", "co", "ct", "de", "dc", "fl", "ga", "hi", "id", "il",
              "in", "ia", "ks", "ky", "la", "me", "md", "ma", "mi", "mn", "ms", "mo", "mt", "ne",
              "nv", "nh", "nj", "nm", "ny", "nc", "nd", "oh", "ok", "or", "pa", "ri", "sc", "sd",
              "tn", "tx", "ut", "vt", "va", "wa", "wv", "wi", "wy"}

# Full-size pickups, by cleaned model name (the make dropped).
_FULL_SIZE_PICKUPS = re.compile(
    r"^(F-150( Lightning)?|F-[2345]50 Super Duty|Silverado( EV)? ?(1500|2500 HD|3500 HD)?|"
    r"Sierra( EV)? ?(1500|2500 HD|3500 HD)?|(Ram )?(1500|2500|3500)( Classic)?|Tundra|Titan( XD)?)$")


def _word(token):
    low = token.lower()
    if low in _WORDS:
        return _WORDS[low]
    if re.fullmatch(r"[a-z]{1,3}", low) or any(ch.isdigit() for ch in token):
        # Short codes and alphanumerics are badges: MDX, RX, XC90, CT5, Q7.
        return token.upper()
    if "-" in token:
        return "-".join(_word(part) if len(part) > 1 else part.upper()
                        for part in token.split("-"))
    return token[:1].upper() + token[1:].lower()


def is_placeholder(label):
    """True for a label that names no model: the scan engine's own "Unknown
    Vehicle" for a page address it could not read. Such a page is counted as
    a vehicle and never shown as a model."""
    return str(label or "").strip().lower().startswith("unknown")


def clean_model(label, places=()):
    """A model label as a client reads it ("Toyota 4Runner", "Ford F-250
    Super Duty", "Kia Telluride"), or "" for nothing usable.

    Strips "in <city>" and city/state tails (`places`: city names the
    caller knows, e.g. the stores' own), fixes case, and writes the F-Series
    and other hyphenated badges one way."""
    text = re.sub(r"\s+", " ", str(label or "").replace("+", " ").replace("_", " ")).strip()
    if not text or is_placeholder(text):
        return ""
    text = re.sub(r"\s+in\s+[A-Za-z].*$", "", text, flags=re.I)
    for place in sorted((p for p in places if p), key=len, reverse=True):
        text = re.sub(rf"[\s,]+{re.escape(place)}(?:[\s,]+[A-Za-z]{{2}})?$", "", text, flags=re.I)
    match = re.search(r",\s*([A-Za-z]{2})$", text)
    if match and match.group(1).lower() in _US_STATES:
        text = text[:match.start()]
    text = text.strip(" ,-")
    # F 150 / F150 / F-150
    text = re.sub(r"\bF[\s-]?([1-5]50)\b", r"F-\1", text, flags=re.I)
    text = re.sub(r"\b(\d500)\s?HD\b", r"\1 HD", text, flags=re.I)
    text = re.sub(r"\bMach[\s-]E\b", "Mach-E", text, flags=re.I)
    text = re.sub(r"\b([A-Z]{1,3})[\s-]Class\b", lambda m: f"{m.group(1).upper()}-Class", text,
                  flags=re.I)
    text = re.sub(r"\bSuper\s*Duty\b", "Super Duty", text, flags=re.I)
    words = [_word(t) for t in text.split(" ") if t]
    # A make written twice ("Land Rover Land Rover Defender").
    for make in MULTIWORD_MAKES:
        n = len(make.split())
        if [w.lower() for w in words[:2 * n]] == [w.lower() for w in make.split()] * 2:
            words = words[n:]
    if len(words) >= 2 and words[0].lower() == words[1].lower():
        words = words[1:]
    out = " ".join(words)
    for make in MULTIWORD_MAKES:
        if out.lower().startswith(make.lower() + " ") or out.lower() == make.lower():
            out = make + out[len(make):]
    for badge in _SUPER_DUTY:
        if re.search(rf"\b{badge}\b", out) and "Super Duty" not in out:
            out = re.sub(rf"\b{badge}\b", f"{badge} Super Duty", out)
    # A work truck's address runs on into its cab or roof ("f-550-super-cab",
    # "transit-250-low-roof"): the first word of that is not the model.
    out = re.sub(r"(?<=\d)(?: Super Duty)? (?:Super|Regular|Crew|LOW|Low|MEDIUM|Medium|HIGH|High)$",
                 lambda m: " Super Duty" if "Super Duty" in m.group(0) else "", out)
    return out


def split_make(label):
    """(make, model) of a cleaned label; ("", label) for a one-word label."""
    for make in MULTIWORD_MAKES:
        if label.startswith(make + " "):
            return make, label[len(make) + 1:]
    make, _, rest = label.partition(" ")
    return (make, rest) if rest else ("", label)


def short_model(label):
    """A label without its make ("RAV4"), unless what is left would not read
    as a model on its own ("Ram 1500" stays whole)."""
    make, model = split_make(label)
    return label if not make or model.split(" ")[0].isdigit() else model


def drop_shared_make(labels):
    """The labels with their make removed when every one shares it (a Toyota
    store's table reads "RAV4", "Tacoma"); unchanged otherwise."""
    labels = list(labels)
    parts = [split_make(label) for label in labels]
    makes = {make for make, _model in parts}
    if len(labels) >= 2 and len(makes) == 1 and "" not in makes:
        return [short_model(label) for label in labels]
    return labels


def is_full_size_pickup(label):
    """True for a full-size pickup's cleaned label, with or without its make."""
    _make, model = split_make(label)
    return bool(_FULL_SIZE_PICKUPS.match(label) or _FULL_SIZE_PICKUPS.match(model))


def model_from_url(url, places=()):
    """The cleaned make and model a vehicle page's address names, or "" when
    it names none or the scan engine is not installed."""
    try:
        from auto_analyst_engine import vehicles
    except Exception:                                                     # noqa: BLE001
        return ""
    try:
        raw = vehicles.display_model_name(vehicles.clean_name_universal(url))
    except Exception:                                                     # noqa: BLE001
        raw = None
    return clean_model(raw, places) if raw else ""
