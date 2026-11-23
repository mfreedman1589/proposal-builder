"""Follow-ups to the community college review fixes (63f9650), one check
group per item. Synthetic inputs only (CI).

    python tests/test_college_followups.py

  A1. Page labels keep acronyms ("Nursing LPN Certificate") and any word the
      URL itself writes in capitals.
  A2. Sports packages are listed in booking order (RFPID sequence), else NFL
      before college football -- never alphabetically.
  A3. Creative names keep the source's punctuation after a series prefix and
      never gain a colon.
  A4. Taking "incremental" out of a sentence that then doesn't read rewrites
      the sentence (one small call); a failed rewrite removes it.
"""
import copy
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.chdir(REPO)
os.environ["PROPOSAL_BUILDER_TEST_MODE"] = "1"

import app  # noqa: E402
import attribution_import as ai  # noqa: E402
import report_assembly as ra  # noqa: E402

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"  PASS  {label}")
    else:
        failures.append(label)
        print(f"  FAIL  {label}" + (f"  -- {str(detail)[:300]}" if detail else ""))


def check_acronyms():
    print("A1. Acronyms in page labels")
    site = "https://www.qa-test-lakeside.edu"
    labels = ra.page_labels([f"{site}/programs/nursing-lpn-certificate",
                             f"{site}/programs/hvac-technician",
                             f"{site}/programs/cdl-class-a",
                             f"{site}/programs/XRT-imaging",
                             f"{site}/programs/CompTIA-security",
                             f"{site}/ged-and-esl",
                             f"{site}/about-us",
                             f"{site}/faqs"])
    got = {k[1]: v for k, v in labels.items()}
    expect = {"/programs/nursing-lpn-certificate": "Programs / Nursing LPN Certificate",
              "/programs/hvac-technician": "Programs / HVAC Technician",
              "/programs/cdl-class-a": "Programs / CDL Class A",
              "/programs/xrt-imaging": "Programs / XRT Imaging",
              "/programs/comptia-security": "Programs / CompTIA Security",
              "/ged-and-esl": "GED And ESL",
              "/about-us": "About Us",
              "/faqs": "FAQs"}
    for path, want in expect.items():
        check(f"{path} -> {want}", got.get(path) == want, got.get(path))
    check("an ordinary word is not an acronym ('us' in about-us)", got["/about-us"] == "About Us")


def check_package_order():
    print("\nA2. Package order")
    ncaaf, nfl = "PREM TV - LIVE NCAAF REGULAR SEASON", "PREM TV - LIVE NFL REGULAR SEASON"
    rows = [{"rfpid": "RFPID-900113", "package type": ncaaf},
            {"rfpid": "RFPID-900111", "package type": nfl},
            {"rfpid": "RFPID-900113", "package type": ncaaf}]
    order = ai.booking_order_packages(rows)
    check("booked first (lower RFPID) comes first, though the file lists it second",
          order == [nfl, ncaaf], order)
    check("plain names follow that order",
          ai.plain_package_names(" + ".join(order)) == ["Live NFL", "Live College Football"])
    later = [{"rfpid": "RFPID-900120", "package type": nfl},
             {"rfpid": "RFPID-900111", "package type": ncaaf}]
    check("booking order wins over the NFL-first fallback",
          ai.booking_order_packages(later) == [ncaaf, nfl])
    no_ids = [{"rfpid": "", "package type": ncaaf}, {"rfpid": "", "package type": nfl}]
    check("no RFPIDs: NFL before college football",
          ai.booking_order_packages(no_ids) == [nfl, ncaaf])
    other = "PREM TV - LIVE NBA REGULAR SEASON"
    check("no RFPIDs and no NFL: file order, not alphabetical",
          ai.booking_order_packages([{"package type": ncaaf}, {"package type": other}])
          == [ncaaf, other])


def check_creative_punctuation():
    print("\nA3. Creative names keep their punctuation")
    cases = {"03 Lakeside Stories Ana Ruiz CC": "Lakeside Stories Ana Ruiz",
             "03 Lakeside Stories: Ana Ruiz CC": "Lakeside Stories: Ana Ruiz",
             "Lakeside Stories - Ana Ruiz_30 Sec": "Lakeside Stories - Ana Ruiz",
             "Lakeside Stories | Ep 2_ENGLISH": "Lakeside Stories | Ep 2"}
    for raw, want in cases.items():
        got = ra.plain_creative_name(raw)
        check(f"{raw!r} -> {want!r}", got == want, got)


def check_incremental_rewrite():
    print("\nA4. 'incremental' removal never leaves a broken sentence")
    facts = {"visitor_overlap_unknown": True}

    def draft(text):
        return {"threads": [{"head": "Live sports", "finding": text, "meaning": "x.", "action": None}]}

    clean = "Live sports added incremental reach across the market. The NFL games led."
    out = app._strip_rule_violations(draft(clean), facts, rewrite=lambda s: "SHOULD NOT RUN")
    check("an adjective drops as a word, no rewrite",
          out["threads"][0]["finding"] == "Live sports added reach across the market. The NFL games led.",
          out["threads"][0]["finding"])
    calls = []

    def rewrite(sentence):
        calls.append(sentence)
        return "Those visitors came from the live games."
    broken = "Those visitors were incremental. The NFL games led."
    out = app._strip_rule_violations(copy.deepcopy(draft(broken)), facts, rewrite=rewrite)
    check("a predicate 'incremental' is rewritten, not trimmed to 'were.'",
          calls == ["Those visitors were incremental."]
          and out["threads"][0]["finding"] == "Those visitors came from the live games. The NFL games led.",
          (calls, out["threads"][0]["finding"]))
    for text in ("Live sports drew an incremental 1,200 visitors.",
                 "The visitors were incremental to the targeted campaign.",
                 "Incrementality was strong."):
        dropped = app._drop_incremental_word(text)
        check(f"broken after the drop: {dropped!r}", app._incremental_drop_is_broken(text, dropped))
    out = app._strip_rule_violations(copy.deepcopy(draft(broken)), facts, rewrite=lambda s: None)
    check("a failed rewrite removes the sentence, with a review note",
          out["threads"][0]["finding"] == "The NFL games led."
          and any("incremental" in n.lower() or "overlap" in n.lower()
                  for n in out.get("_review_notes") or []),
          (out["threads"][0]["finding"], out.get("_review_notes")))
    check("a word dropped at the start keeps the capital",
          app._drop_incremental_word("Incremental visitors came from live games.")
          == "Visitors came from live games.")


def main():
    check_acronyms()
    check_package_order()
    check_creative_punctuation()
    check_incremental_rewrite()
    print()
    print(f"{len(failures)} failure(s)" if failures else "All checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
