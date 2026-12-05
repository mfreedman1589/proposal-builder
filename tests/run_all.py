"""Run every tests/test_*.py file and report one pass/fail/skip summary --
the full-sweep gate this project's own history shows a curated list can't
replace: a hand-picked "suites I thought were relevant" run has already
missed real regressions (the "Avail dates" column breaking three OTHER
suites' `st.data_editor` monkeypatches at once is the concrete example
that prompted this script) that only a run of literally everything would
have caught before a commit, not after.

    python tests/run_all.py                 # every tests/test_*.py (minus EXCLUDED)
    python tests/run_all.py avails           # only files whose name contains "avails"
    python tests/run_all.py --timeout 600    # per-file timeout in seconds (default 600)
    python tests/run_all.py --include-live   # also runs Tier 2 -- see EXCLUDED below
    python tests/run_all.py --chunk 1/3      # one third of the files -- see CHUNKING below
    python tests/run_all.py --ci             # what GitHub Actions runs -- see LOCAL_ONLY
    python tests/run_all.py --local-only     # the local half -- see below

**WHO RUNS THIS (2026-12-04).** Nobody runs the whole sweep by hand any more.
GitHub Actions runs `--ci` on every push to dev and every pull request to
main (.github/workflows/ci.yml; read it with `python ci_status.py`). The
local half (`--local-only`, the LOCAL_ONLY files below) is started detached
by `python local_checks.py start`, which picks the files from what changed
and decides whether PowerPoint is needed; `python local_checks.py status`
reads the result. The live tests (`*_live.py`) are their own weekly workflow
(.github/workflows/tier2.yml). A substring or `--files` run is still the way
to check one suite while working. The notes below on chunking are why the
runs are shaped as they are.

**CHUNKING, for an unattended run that has to actually finish.** The full
sweep found real minutes-long outliers (Tier 1 alone: 4m27s) -- run to run,
the whole thing has taken 40-50 minutes, longer than some harnesses (and
some CI runners, and some patience) will let a single command run before
being killed. `--chunk I/N` splits the file list into N groups and runs
only group I (1-indexed) -- run all N invocations (any order, even in
parallel terminals) and add up their final summary lines by eye; there is
no merge step because there is nothing to merge beyond arithmetic. The
split is ROUND-ROBIN (`files[I-1::N]`), not a contiguous alphabetical
block: the slow files are not evenly distributed alphabetically (the
`test_avails_*` cluster alone is minutes of the total), so a contiguous
split would load one chunk far more than another. Two or three chunks is
enough to bring each invocation comfortably under a 30-minute wall clock
at the timings measured while building this.

This is a SEPARATE command from Tier 1 (`test_draft_regression.py`) on
purpose, not a widening of it: Tier 1's whole value is being free, offline,
and (documented) ~1 minute, cheap enough to run before every push touching
drafting/assembly/the rate card. This sweep is neither fast nor uniformly
runnable -- several suites SKIP without gitignored real client PDFs, and
the whole run takes much longer than Tier 1 -- so it's a coarser, less
frequent gate: run it before starting a phase (a baseline) and before
declaring one done (the actual gate), not on every edit.

**EXCLUDED BY DEFAULT: any `*_live.py` file, by NAME, automatically.**
These make real, paid Anthropic API calls and assert only probabilistic
model-layer behaviour (each one's own docstring says to re-run once before
concluding anything) -- a routine, unattended sweep must never spend real
money or fail the gate on model drift that isn't a code regression.
`test_draft_live.py`, `test_categorize_live.py` and `test_attribution_
draft_live.py` were each independently missed from a purely hand-maintained
exclusion list before someone noticed a routine sweep quietly spending real
API money -- the SAME miss, three separate times, which is what made this a
naming-convention rule rather than a fourth entry in a list (2026-09-10).
`discover()` excludes any file matching `*_live.py` by name alone;
`EXCLUDED_BY_DEFAULT` is now only for a live test that does NOT follow that
suffix (there is currently none -- it stays as the documented escape hatch,
and as the place each known live test's own incident is written down).
Tier 2 stays its own explicit, occasional command per CLAUDE.md's own rule:
run the specific file before pushing a change to the prompt, the draft
schema, the audience catalog, or the model version. `--include-live`
overrides this for the rare case someone wants every live test folded into
one run anyway.

Each test file already runs standalone as `python tests/test_X.py` and
follows one convention this script leans on: exit 0 means "nothing this
file checked came back wrong" (which includes a graceful, printed
"SKIP -- reason" when a gitignored fixture is missing), and a non-zero
exit or an uncaught exception means a real failure. This script does not
import any test module -- each one runs in its own subprocess, exactly as
a human would invoke it, so one file's `sys.modules`/monkeypatches/session
state can never bleed into another's the way importing them all into one
process could (and, per DECISIONS.md's own AppTest findings, demonstrably
does for some of these suites).

A TIMEOUT is reported like any other failure, never silently swallowed --
found live on this script's first real run: Tier 1 alone took 4m27s
standalone on a loaded machine (this project's own docs say "~1 minute"),
so the default here is deliberately generous rather than tuned to the
fastest observed run. A file that times out even at a generous budget is
real information (`test_targeting_map.py` did, inconsistently, across
runs -- see DECISIONS.md/BACKLOG.md), not a reason to raise the number
again without looking at why.
"""
import argparse
import os
import re
import shutil
import subprocess
import tempfile
import sys
import time
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
REPO = TESTS_DIR.parent

# The app's date-relative checks (a flight starting in the past holds
# Generate; a yearless flight resolves to its next occurrence) read
# app.today(). The fixtures carry fixed 2026 dates, so the gate pins
# "today" before all of them -- otherwise every suite whose flight the
# calendar has passed fails for a reason that isn't a regression. Every
# child inherits it; set it yourself to run one suite directly
# (PROPOSAL_BUILDER_TODAY=2026-08-01 python tests/test_x.py).
GATE_TODAY = "2026-08-01"
os.environ.setdefault("PROPOSAL_BUILDER_TODAY", GATE_TODAY)

_LIVE_NAME_RE = re.compile(r"_live\.py$")


def is_live_by_name(filename):
    """True for any test_*_live.py file -- the actual, automatic exclusion
    mechanism (2026-09-10). See this module's own docstring ("EXCLUDED BY
    DEFAULT") for why a hand-maintained list alone isn't enough: three
    separate live-test files were each independently missed from one
    before someone noticed a routine sweep quietly spending real API
    money. A new *_live.py file needs no entry anywhere to be excluded --
    the suffix alone is the rule."""
    return bool(_LIVE_NAME_RE.search(filename))


# name -> why it's excluded from the default sweep, for a live test that does
# NOT follow the *_live.py naming convention above (there is currently none).
# Every entry here also happens to match that convention today -- kept for
# the incident history each one documents, not because the match still needs
# it to be excluded. Checked via `in`, so this is an exact filename match,
# never a substring guess.
EXCLUDED_BY_DEFAULT = {
    "test_draft_live.py": "Tier 2 -- real, paid Anthropic API calls; probabilistic "
                          "model-layer assertions, not a code regression gate. Run "
                          "explicitly (python tests/test_draft_live.py) before pushing "
                          "a prompt/schema/catalog/model change, per CLAUDE.md.",
    "test_categorize_live.py": "Same shape as test_draft_live.py above, missed when this "
                          "set was first built: a real, paid call to "
                          "app.call_claude_categorize (~100 components, ~70s) compared "
                          "against the hand-made markup. Found by timing the full sweep "
                          "for FLOW_REWORK_PLAN.md Phase 3 (2026-08-28) -- it was quietly "
                          "spending real API money on every routine run. Run explicitly "
                          "(python tests/test_categorize_live.py) before a categorization-"
                          "prompt or audience-usage-import change.",
    "test_attribution_draft_live.py": "Same shape again, same miss: the Attribution Report "
                          "Builder's own Tier 2 (ATTRIBUTION_REPORT_PLAN.md Phase 4/WAEPA "
                          "section) never got added here either. Found 2026-09-10 when a "
                          "routine sweep failed on 'a highlight bullet cites the lead-intent "
                          "fact' -- a real, paid call to call_claude_attr_draft, and the "
                          "SAME scenario (Cardinal monthly -- service calls) had already "
                          "passed cleanly on a manual re-run minutes earlier, confirming "
                          "probabilistic drift, not a code regression. Run explicitly "
                          "(python tests/test_attribution_draft_live.py) before pushing a "
                          "change to build_attr_draft_prompt or the attribution draft schema.",
}


# The CI / local split (2026-10-29). GitHub Actions runs every file NOT listed
# here (`--ci`); the nightly merge runs these locally (`--local-only`). A file
# is listed when it needs something a public CI run must never have: real
# client files (gitignored, never on GitHub in any form), the master deck or a
# report template (gitignored .pptx, fetched from Supabase storage locally),
# live Supabase data (no Supabase key in CI -- dev and prod share one
# database), the network, PowerPoint, or the deck's own fonts (a Linux runner
# has neither Proxima Nova nor Calibri, so text is measured by a character-
# width estimate and a fit check means nothing there). The list was made by running the
# sweep against a clean checkout with no secrets, no gitignored files and the
# network blocked: every file that skipped or failed there is here. `--ci`
# counts a SKIP as a failure, so a new file that quietly needs one of these
# turns CI red instead of silently losing coverage -- list it here.
#
# Since 2026-11-03 CI also has stand-ins (tests/ci/): the master deck and
# report templates as skeletons extracted from the active versions
# (deck_skeleton.py, drift-checked by --local-only), and the audience catalog
# and market profiles rebuilt from committed data (stand_ins.py). DECK and DATA
# below are what those stand-ins can't supply -- a test that reads a deck's
# real text, a brochure-only segment, or real case study/vault rows. A file
# came off this list only after passing the CI simulation: a clean copy of the
# repo, no secrets, network blocked, no COM and no fonts.
CLIENT = "real client fixtures"
DECK = "master deck / report template"
DATA = "live Supabase data"
NET = "network"
COM = "PowerPoint"
FONTS = "installed fonts"
ENGINE = "the scan engine (auto_analyst_engine, not yet pinned in requirements.txt)"
LOCAL_ONLY = {
    "test_analyst_scan.py": (ENGINE,),
    "test_analyst_import.py": (CLIENT,),
    "test_attribution_import.py": (CLIENT,),
    "test_attribution_report_rules.py": (CLIENT, DECK),
    "test_attribution_reports_page.py": (CLIENT,),
    "test_attribution_reports_page_2.py": (CLIENT,),
    "test_auto_dealer_real.py": (CLIENT,),
    "test_avails_import_notes.py": (CLIENT,),
    "test_avails_import_proration.py": (CLIENT,),
    "test_avails_multi_file.py": (CLIENT,),
    "test_avails_pdf_import.py": (CLIENT,),
    "test_avails_pdf_wiring.py": (CLIENT,),
    "test_avails_plan_basis.py": (CLIENT,),
    "test_avails_reach.py": (CLIENT, DATA),
    "test_broadcast_e2e.py": (CLIENT,),
    "test_college_report_real.py": (CLIENT, DECK),
    "test_case_study_import.py": (CLIENT,),
    "test_draft_group_ownership.py": (CLIENT,),
    "test_draft_regression.py": (CLIENT, DECK, DATA),  # Wide Orbit file; brochure-only segments; vault
    "test_draft_review_notes.py": (CLIENT,),
    "test_entity_inference.py": (CLIENT,),
    "test_entity_label.py": (CLIENT,),
    "test_form_state.py": (CLIENT, DECK),
    "test_geo_resolver.py": (NET,),
    "test_group_backward_compat.py": (CLIENT,),
    "test_group_geo_autofill.py": (CLIENT,),          # a Wide Orbit schedule
    "test_group_plan_order_invariance.py": (CLIENT,),
    "test_group_report_real.py": (CLIENT, DECK),      # a real group's exports and roster
    "test_group_plan_selection.py": (CLIENT,),
    "test_group_scenarios.py": (CLIENT, NET),
    "test_intake_area.py": (CLIENT,),
    "test_live_sports_real.py": (CLIENT,),
    "test_multi_audience_real.py": (CLIENT,),
    "test_wrapup_real.py": (CLIENT, DECK),
    "test_notes_file_import.py": (CLIENT,),
    "test_optimization_engine.py": (CLIENT,),
    "test_polk_import.py": (CLIENT,),
    "test_redraft_keeps_avail_group.py": (CLIENT,),
    "test_report_assembly.py": (CLIENT, DECK, DATA),
    "test_report_summary_case_study.py": (CLIENT, DECK),
    "test_segment_catalog.py": (CLIENT,),
    "test_slide_vault.py": (CLIENT,),                # a real case study deck
    "test_sports_deck.py": (DECK,),                    # the newest local master
    "test_standalone_avails_builder.py": (CLIENT, DECK),
    "test_stitched_attribution_real.py": (CLIENT,),
    "test_targeting_map.py": (CLIENT, DECK, COM),
    "test_tegna_terms.py": (FONTS,),                 # first CI run: 0.37in overflow on an estimate
    "test_vertical_none_shows_all.py": (DATA,),       # real case study and vault rows
    "test_wideorbit.py": (CLIENT, DECK),
    "test_burch_oil_fixes.py": (DECK,),  # the real avails and attribution overview slides
    "test_burch_oil_real.py": (CLIENT,),  # real notes, avails PDF and a recorded live draft
    "test_cover_v2.py": (DECK, COM),  # the v2 master (gitignored) and PowerPoint geometry
    "test_zip_optimization_groups.py": (CLIENT,),
}


def discover(pattern=None, include_live=False, chunk=None, scope=None, names=None):
    files = sorted(TESTS_DIR.glob("test_*.py"))
    if names is not None:
        files = [f for f in files if f.name in names]
    if not include_live:
        files = [f for f in files
                if not is_live_by_name(f.name) and f.name not in EXCLUDED_BY_DEFAULT]
    if scope == "ci":
        files = [f for f in files if f.name not in LOCAL_ONLY]
    elif scope == "local":
        files = [f for f in files if f.name in LOCAL_ONLY]
    if pattern:
        pattern = pattern.lower()
        files = [f for f in files if pattern in f.name.lower()]
    if chunk:
        index, count = chunk
        if scope == "local":
            files = _balanced_chunk(files, index, count)
        else:
            files = files[index - 1::count]
    return files


# The local half is run one chunk per foreground call (the nightly merge's
# step 1), so every chunk has to finish well inside 10 minutes. Round-robin
# can't promise that -- measured 2026-11-03, its worst of 8 chunks was 10.0
# min -- so local chunks are filled longest-first from these measured
# runtimes (seconds, one file alone on this machine; anything unlisted ran
# under 45s and counts as 20). A stale number only unbalances the chunks; it
# never drops or repeats a file. LOCAL_CHUNKS of 6 gave 6.2-7.2 min each.
LOCAL_SECONDS = {
    "test_attribution_reports_page.py": 350,
    "test_attribution_reports_page_2.py": 300,
    "test_draft_regression.py": 210,
    "test_form_state.py": 180,
    "test_group_geo_autofill.py": 150,
    "test_group_plan_selection.py": 140,
    "test_avails_pdf_wiring.py": 110,
    "test_avails_multi_file.py": 90,
    "test_entity_label.py": 90,
    "test_broadcast_e2e.py": 80,
    "test_avails_import_proration.py": 70,
    "test_group_backward_compat.py": 60,
    "test_case_study_import.py": 50,
    "test_group_scenarios.py": 50,
    "test_intake_area.py": 50,
}
LOCAL_CHUNKS = 6


def _balanced_chunk(files, index, count):
    """Group `index` of `count`, filled longest-first: each file goes to the
    group with the least estimated time so far. Deterministic, so every
    `--chunk i/N` invocation agrees on the same split."""
    groups = [[0, []] for _ in range(count)]
    for f in sorted(files, key=lambda f: (-LOCAL_SECONDS.get(f.name, 20), f.name)):
        group = min(groups, key=lambda g: g[0])
        group[0] += LOCAL_SECONDS.get(f.name, 20)
        group[1].append(f)
    return sorted(groups[index - 1][1])


# How many batches a default sweep is split into, each run by its OWN fresh
# `run_all.py --chunk i/N` subprocess.
#
# Measured 2026-09-07, and the reason this exists: the identical file is ~4x
# slower inside one 78-file invocation than in a short one. test_form_state.py
# is 47s standalone, 48.7s as the only file under this script (so the harness
# itself costs ~nothing), 45.6s in a 10-file chunk -- and 181.9s in the full
# sweep. The multiplier is uniform across every file in a chunk, hits files
# that do essentially no work (0.1s -> 0.4s) exactly as hard as the heavy
# ones, and does NOT grow with position (file 2 of 78 was already 4.2x). So
# it is neither per-file harness overhead nor state accumulating across
# children -- it is something about the long-running parent process that we
# have deliberately not chased further. Re-invoking a fresh parent per chunk
# is the empirical fix: it takes the full sweep from ~78 min back to ~20.
DEFAULT_CHUNKS = 8

# Files whose real runtime sits near the default per-file timeout, with their
# own ceiling. The attribution page suite drove the whole page through 12
# AppTest sessions: 353s and 553s in earlier sweeps, 607s standalone on a
# loaded machine (2026-10-21), so the 600s default false-failed it under
# load. Split in two on 2026-11-03 (300-353s each on a loaded machine); each
# half keeps a ceiling above the default, not a higher default for all, so a
# genuinely hung file elsewhere is still caught at 600s.
SLOW_FILE_TIMEOUTS = {"test_attribution_reports_page.py": 900,
                      "test_attribution_reports_page_2.py": 900}


def parse_chunk(value):
    """'I/N' -> (I, N), 1-indexed, validated. argparse type= callback."""
    try:
        index_str, count_str = value.split("/")
        index, count = int(index_str), int(count_str)
    except ValueError:
        raise argparse.ArgumentTypeError(f"--chunk must look like 'I/N', got {value!r}")
    if not (1 <= index <= count):
        raise argparse.ArgumentTypeError(f"--chunk {value}: I must be between 1 and N")
    return index, count


def suite_temp_env(path):
    """(env, temp dir): the child's own temp folder (TMP/TEMP/TMPDIR).

    The app's download caches, scratch dirs and test outputs live under
    tempfile.gettempdir(), so two suites running at once (two chunks, or two
    files run by hand side by side) shared them, and one suite's cleanup
    deleted a report template another had just cached
    (test_attribution_reports_page, 2026-11-24). A suite now downloads what
    it needs into its own folder, removed when it finishes."""
    temp = tempfile.mkdtemp(prefix=f"run_all_{Path(path).stem}_")
    return {**os.environ, "TMP": temp, "TEMP": temp, "TMPDIR": temp}, temp


def run_one(path, timeout):
    start = time.time()
    env, temp = suite_temp_env(path)
    try:
        proc = subprocess.run(
            [sys.executable, str(path)], cwd=str(REPO),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=env)
        elapsed = time.time() - start
        output = proc.stdout + proc.stderr
        if proc.returncode != 0:
            return "FAIL", elapsed, output
        if any(line.strip().startswith("SKIP") for line in output.splitlines()):
            return "SKIP", elapsed, output
        return "PASS", elapsed, output
    except subprocess.TimeoutExpired as exc:
        elapsed = time.time() - start
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", "replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", "replace")
        return "TIMEOUT", elapsed, stdout + stderr
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def run_chunked(args, chunks):
    """The default sweep: run each chunk in its OWN `run_all.py --chunk i/N`
    subprocess and combine the results.

    Each test FILE already runs in its own subprocess, so this is not about
    isolating tests from each other -- it is about not leaving one parent
    process alive across all 78 of them (see DEFAULT_CHUNKS above for the
    measurement). Child output is streamed through unchanged so the run
    still reads like one sweep; only the per-chunk banners are added.

    Exit code is the max of the children's, so a failure anywhere still
    fails the gate.
    """
    started = time.time()
    worst = 0
    tallies = []
    for index in range(1, chunks + 1):
        print(f"\n{'=' * 78}\nCHUNK {index}/{chunks}\n{'=' * 78}")
        cmd = [sys.executable, str(Path(__file__).resolve()),
               "--chunk", f"{index}/{chunks}", "--timeout", str(args.timeout)]
        if args.pattern:
            cmd.append(args.pattern)
        if args.include_live:
            cmd.append("--include-live")
        if args.scope:
            cmd.append("--ci" if args.scope == "ci" else "--local-only")
        if args.files:
            cmd += ["--files", args.files]
        proc = subprocess.run(cmd, cwd=str(REPO),
                              env={**os.environ, "RUN_ALL_DRIFT_CHECKED": "1"})
        worst = max(worst, proc.returncode)
        tallies.append((index, proc.returncode))
    elapsed = time.time() - started
    print(f"\n{'=' * 78}")
    bad = [i for i, rc in tallies if rc != 0]
    print(f"Sweep complete in {elapsed / 60:.1f} min across {chunks} chunks.")
    if bad:
        print(f"CHUNKS WITH FAILURES: {', '.join(str(i) for i in bad)} "
              f"-- scroll up to each chunk's own FAILED section for detail.")
    else:
        print("All chunks passed.")
    return worst


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("pattern", nargs="?", default=None,
                        help="Only run files whose name contains this substring.")
    parser.add_argument("--timeout", type=float, default=600,
                        help="Per-file timeout in seconds (default 600).")
    parser.add_argument("--include-live", action="store_true",
                        help="Also run Tier 2 (test_draft_live.py) -- real API cost, "
                             "probabilistic assertions. Off by default; see this "
                             "file's own docstring.")
    parser.add_argument("--chunk", type=parse_chunk, default=None,
                        help="'I/N' -- run only round-robin group I of N (1-indexed). "
                             "A default sweep already splits itself into "
                             f"{DEFAULT_CHUNKS} of these automatically; pass this "
                             "explicitly only to run one group by hand.")
    parser.add_argument("--chunks", type=int, default=None,
                        help=f"How many self-invoked batches a default sweep splits "
                             f"into (default {DEFAULT_CHUNKS}, or {LOCAL_CHUNKS} with --local-only). "
                             f"--chunks 1 restores the "
                             f"old single-process behaviour, which measures ~4x slower; "
                             f"see DEFAULT_CHUNKS in this file.")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--ci", dest="scope", action="store_const", const="ci",
                       help="Only files safe for a public CI run (not in LOCAL_ONLY); "
                            "a SKIP counts as a failure.")
    scope.add_argument("--local-only", dest="scope", action="store_const", const="local",
                       help="Only the LOCAL_ONLY files -- the nightly merge's local half.")
    parser.add_argument("--files", default=None,
                        help="Comma-separated file names: run only these (what "
                             "local_checks.py passes for a change that touched only tests).")
    args = parser.parse_args()
    names = None
    if args.files:
        names = {n.strip() for n in args.files.split(",") if n.strip()}
        missing = sorted(n for n in names if not (TESTS_DIR / n).exists())
        if missing:
            print(f"--files names files that don't exist: {', '.join(missing)}")
            return 1
    if args.chunks is None:
        args.chunks = LOCAL_CHUNKS if args.scope == "local" else DEFAULT_CHUNKS
    if names is not None and len(names) <= 12:
        args.chunks = 1         # a short list: splitting only adds process startup

    stale = sorted(n for n in LOCAL_ONLY if not (TESTS_DIR / n).exists())
    if stale:
        print(f"WARNING: LOCAL_ONLY names files that don't exist: {', '.join(stale)}")

    # CI tests the master deck and report template through skeletons extracted
    # from them (tests/ci/deck_skeleton.py). The local half is the one place
    # that can see Supabase, so it confirms they still match the active
    # versions before anything else -- a stale one is re-extracted and fails
    # the run, so CI never quietly keeps testing an old layout.
    # Runs in an unchunked local run, or in chunk 1 when the merge routine
    # runs the chunks one call at a time -- but not again in chunk 1 when a
    # chunked parent already ran it (it sets RUN_ALL_DRIFT_CHECKED).
    if args.scope == "local" and (args.chunk is None or (
            args.chunk[0] == 1 and not os.environ.get("RUN_ALL_DRIFT_CHECKED"))):
        drift = subprocess.run([sys.executable, str(TESTS_DIR / "ci" / "deck_skeleton.py"),
                                "check"], cwd=str(REPO))
        if drift.returncode != 0:
            return drift.returncode

    # The default sweep re-invokes itself once per chunk. Skipped when the
    # caller already named a single chunk (that IS a child invocation), asked
    # for one batch, or narrowed to a pattern -- a filtered run is short by
    # construction and splitting it just adds process startup.
    if args.chunk is None and args.chunks > 1 and not args.pattern:
        return run_chunked(args, args.chunks)

    files = discover(args.pattern, include_live=args.include_live, chunk=args.chunk,
                     scope=args.scope, names=names)
    if not files:
        print(f"No test_*.py files matched {args.pattern!r}.")
        return 1

    if not args.include_live and not args.pattern:
        all_names = {f.name for f in TESTS_DIR.glob("test_*.py")}
        excluded_present = sorted(
            name for name in all_names
            if is_live_by_name(name) or name in EXCLUDED_BY_DEFAULT)
        if excluded_present:
            print("Excluded by default (see this script's docstring): "
                  + ", ".join(excluded_present))
            print("Pass --include-live to include them.\n")

    if args.chunk:
        index, count = args.chunk
        split = "longest-first" if args.scope == "local" else "round-robin"
        print(f"Chunk {index}/{count} ({split}) -- combine this run's summary line "
              f"with the other {count - 1} chunk(s)' to get the full-sweep result.\n")

    print(f"Running {len(files)} test file(s)...\n")
    results = []
    for i, path in enumerate(files, 1):
        print(f"[{i:>3}/{len(files)}] {path.name} ...", end=" ", flush=True)
        status, elapsed, output = run_one(
            path, max(args.timeout, SLOW_FILE_TIMEOUTS.get(path.name, 0)))
        print(f"{status} ({elapsed:.1f}s)")
        results.append((path.name, status, elapsed, output))

    passed = [r for r in results if r[1] == "PASS"]
    skipped = [r for r in results if r[1] == "SKIP"]
    failed = [r for r in results if r[1] in ("FAIL", "TIMEOUT")]
    if args.scope == "ci" and skipped:
        # In CI a SKIP means a file needs something CI doesn't have -- see
        # LOCAL_ONLY. Fail, so the coverage loss is seen rather than absorbed.
        failed += [(n, "SKIP in CI -- add to LOCAL_ONLY", e, o) for n, _s, e, o in skipped]
        skipped = []

    print("\n" + "=" * 78)

    if skipped:
        print(f"\nSKIPPED ({len(skipped)}) -- gitignored fixtures, PowerPoint, or similar not present:")
        for name, _status, _elapsed, _output in skipped:
            print(f"  {name}")

    if failed:
        print(f"\nFAILED ({len(failed)}):")
        for name, status, _elapsed, _output in failed:
            print(f"  {name} [{status}]")
        for name, status, _elapsed, output in failed:
            print(f"\n--- {name} [{status}] (last 4000 chars) ---")
            print(output[-4000:])
        if os.environ.get("GITHUB_ACTIONS") == "true":
            # A job's log needs a GitHub login to read; its annotations
            # don't, so ci_status.py can show what failed without one.
            for name, status, _elapsed, output in failed:
                tail = output[-3000:].replace("%", "%25").replace("\r", "").replace("\n", "%0A")
                print(f"::error file=tests/{name},title={name} [{status}]::{tail}")

    total_time = sum(r[2] for r in results)
    print(f"\n{len(passed)} passed, {len(failed)} failed, {len(skipped)} skipped "
          f"out of {len(results)} test files, {total_time:.0f}s total")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
