"""Audiences to test, by make (pure: no Streamlit, no DB).

`audience_tests.csv` has one row per suggestion: make, label (the client's
wording), segment (the exact Premion segment name, every one of them in
audience_segment_tags.csv, none CUSTOM) and kind:

    conquest     shoppers for a competing make
    body style   a kind of vehicle (trucks, SUVs, luxury vehicles, ...)
    lifecycle    the two fallbacks, on the "*" row only

A store is shown at most three (Matt, 2026-12-16): up to two conquest rows,
then body-style rows to make three (a luxury make's "Luxury vehicle
shoppers" is its first body-style row), then the fallbacks only when fewer
than three are left. A suggestion the account already runs is never shown:
its segment is matched against the segment names on every line in the
delivery export, an "Expanded" version counting as the same segment. A make
the file does not list gets the "*" rows. The rep may edit or clear a
store's list; nothing here books a segment.
"""
import csv
import functools
import re
from pathlib import Path

PATH = Path(__file__).resolve().parent / "audience_tests.csv"
MAX_AUDIENCES = 3
MAX_CONQUEST = 2
ANY_MAKE = "*"
CONQUEST, BODY_STYLE, LIFECYCLE = "conquest", "body style", "lifecycle"


@functools.lru_cache(maxsize=1)
def table():
    """{make, lower case: [{"label","segment","kind"}]} in the file's order;
    {} when the file is missing."""
    out = {}
    try:
        with open(PATH, newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                make = (row.get("make") or "").strip().lower()
                label, segment = (row.get("label") or "").strip(), (row.get("segment") or "").strip()
                kind = (row.get("kind") or "").strip().lower()
                if make and label and segment and kind in (CONQUEST, BODY_STYLE, LIFECYCLE):
                    out.setdefault(make, []).append(
                        {"label": label, "segment": segment, "kind": kind})
    except OSError:
        return {}
    return out


def segment_key(name):
    """A segment name for matching: lower case, one space, no "Expanded"."""
    text = re.sub(r"\s+", " ", str(name or "")).strip().lower()
    return re.sub(r"\s+expanded$", "", text)


def running_keys(segments):
    """The segments an account already runs, as keys. A delivery line may
    stack several in one name, separated by commas."""
    out = set()
    for name in segments or ():
        for part in str(name or "").split(","):
            if part.strip():
                out.add(segment_key(part))
    return out


def suggest(makes, running=()):
    """Up to three suggestions [{"label","segment","kind"}] for a store that
    sells `makes`, given the segment names the account's lines run. [] with
    no make at all (nothing is guessed)."""
    makes = [str(m).strip().lower() for m in makes or () if str(m).strip()]
    if not makes:
        return []
    rows = table()
    taken = running_keys(running)
    seen, pool = set(), []
    for make in makes:
        for row in rows.get(make) or [r for r in rows.get(ANY_MAKE, ())
                                      if r["kind"] != LIFECYCLE]:
            # Never the store's own make as a conquest, never one twice,
            # never one the account already runs.
            own = row["kind"] == CONQUEST and any(
                row["label"].lower().startswith(m + " ") for m in makes)
            if row["label"] in seen or own or segment_key(row["segment"]) in taken:
                continue
            seen.add(row["label"])
            pool.append(row)
    out = [r for r in pool if r["kind"] == CONQUEST][:MAX_CONQUEST]
    out += [r for r in pool if r["kind"] == BODY_STYLE][:MAX_AUDIENCES - len(out)]
    if len(out) < MAX_AUDIENCES:
        fallbacks = [r for r in rows.get(ANY_MAKE, ()) if r["kind"] == LIFECYCLE
                     and r["label"] not in seen and segment_key(r["segment"]) not in taken]
        out += fallbacks[:MAX_AUDIENCES - len(out)]
    return out


def for_makes(makes, running=()):
    """`suggest`, as the labels the slide shows."""
    return [r["label"] for r in suggest(makes, running)]


def clean(labels):
    """The rep's own list: trimmed, each once, at most three."""
    out = []
    for label in labels or ():
        label = str(label or "").strip()
        if label and label not in out:
            out.append(label)
    return out[:MAX_AUDIENCES]
