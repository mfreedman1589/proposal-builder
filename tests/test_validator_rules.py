"""tests/validate_text_metrics.py's rule for a table's bottom -- offline.

The validator itself needs PowerPoint; the decision it makes about a drawn
table's bottom does not. A table drawn into the shape below it is what a
client would see, and fails. A table that merely sits closer to that shape
than the sizer's clearance does not: the avails caption (0.04in under the
table) and a report slide's footnote are placed there by the builder after
sizing. Ten such slides read OVERLAP on every run until 2026-12-07.

    python tests/test_validator_rules.py
"""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

import assembly                      # noqa: E402
import validate_text_metrics as v    # noqa: E402

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        print(f"  FAIL  {label}{'  -- ' + str(detail) if detail else ''}")
        failures.append(label)


def main():
    print("\nA drawn table's bottom against the shape below it")
    inch = 72.0
    clearance = assembly._TABLE_CLEARANCE / v.EMU_PER_POINT
    # Figures from the 2026-12-07 run: the avails caption 0.04in under a
    # table ending at 6.01in.
    kind, line = v.bottom_finding(6.01 * inch, 6.05 * inch, "AvailsCaption")
    check("a caption 0.04in under the table is not an overlap", kind == "close", (kind, line))
    check("...and its line does not say OVERLAP", line and "OVERLAP" not in line, line)
    check("...but names the shape", line and "AvailsCaption" in line, line)

    kind, line = v.bottom_finding(6.11 * inch, 6.05 * inch, "AvailsCaption")
    check("a table drawn 0.06in into the caption is an overlap",
          kind == "overlap" and "OVERLAP" in line and "0.06in" in line, (kind, line))

    kind, line = v.bottom_finding(6.05 * inch + 0.5, 6.05 * inch, "Footer")
    check("PowerPoint's rounding (half a point) is not an overlap", kind == "close", (kind, line))
    kind, line = v.bottom_finding(6.05 * inch + 1.5, 6.05 * inch, "Footer")
    check("a point and a half past the shape is", kind == "overlap", (kind, line))

    kind, line = v.bottom_finding(5.0 * inch, 5.0 * inch + clearance, "Footer")
    check("exactly the sizer's clearance: nothing reported", (kind, line) == (None, None), (kind, line))
    kind, line = v.bottom_finding(3.0 * inch, 6.0 * inch, "Footer")
    check("well clear: nothing reported", (kind, line) == (None, None), (kind, line))

    kind, line = v.bottom_finding(6.2 * inch, 6.0 * inch, "")
    check("an unnamed shape is still reported", kind == "overlap" and "the shape below" in line, line)

    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
