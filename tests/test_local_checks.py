"""local_checks.decide: what the daily full run covers, which changes get a
full run mid-day, and that CI and the local run share no test file. No
processes started (one read-only `git ls-files`).

Also the two PowerPoint promises an unattended run makes (deck_render): with
the policy "off" nothing renders, and with "own" a PowerPoint that is already
open defers the render checks instead of being attached to.
"""
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import deck_render      # noqa: E402
import local_checks     # noqa: E402
import run_all          # noqa: E402

failures = []


def check(label, ok, detail=None):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"  -- {detail}" if not ok and detail is not None else ""))
    if not ok:
        failures.append(label)


def check_decide():
    print("\nWhat a run covers")
    d = local_checks.decide

    plan = d(["CLAUDE.md", "qa/QA_RULES.md", ".github/workflows/ci.yml"])
    check("docs only: nothing runs", plan["files"] == [] and not plan["scripts"]
          and not plan["powerpoint"], plan)

    # The full run is the daily one, so it always carries the render checks.
    for path in ("app.py", "db.py", "sports_lineup.py", "report_assembly.py", "assembly.py"):
        plan = d([path, "tests/test_wrapup_report.py"])
        check(f"code changed ({path}): every local-only file, with PowerPoint and the "
              f"render scripts",
              plan["files"] is None and plan["powerpoint"]
              and plan["scripts"] == list(local_checks.RENDER_SCRIPTS), plan)

    plan = d(["tests/test_wideorbit.py", "tests/test_dev_mode.py"])
    check("only tests changed: just the changed local-only one (CI has the other)",
          plan["files"] == ["test_wideorbit.py"] and not plan["powerpoint"]
          and not plan["scripts"], plan)

    plan = d(["tests/test_dev_mode.py"])
    check("only a CI test changed: nothing runs here", plan["files"] == [] and not plan["scripts"])

    plan = d(["tests/test_cover_v2.py"])
    check("a changed PowerPoint test runs with PowerPoint",
          plan["files"] == ["test_cover_v2.py"] and plan["powerpoint"], plan)

    plan = d(["tests/group_scenario_fixtures.py"])
    check("a test helper is code: every local-only file", plan["files"] is None, plan)

    plan = d(["CLAUDE.md"], render_pending=True)
    check("a deferred render is retried even on a docs-only change",
          plan["powerpoint"] and set(plan["files"]) == set(local_checks.RENDER_TESTS)
          and plan["scripts"], plan)

    plan = d([], renders_only=True)
    check("--renders: the render tests and scripts, with PowerPoint",
          plan["files"] == list(local_checks.RENDER_TESTS) and plan["powerpoint"]
          and plan["scripts"], plan)

    check("every render test is a local-only file",
          all(t in run_all.LOCAL_ONLY for t in local_checks.RENDER_TESTS),
          local_checks.RENDER_TESTS)


def check_midday():
    """Which changes get a full run now instead of waiting for the daily one
    (Matt, 2026-12-07): deck assembly, text measurement, the master deck."""
    print("\nWhen a full run is due mid-day")
    d = local_checks.decide
    for path in ("assembly.py", "slide_map.py", "slide_inheritance.py", "text_metrics.py",
                 "build_master_cover_v2.py", "tests/ci/decks/master.json.gz"):
        check(f"due mid-day: {path}", d([path, "app.py"])["midday"] == [path], d([path])["midday"])
    for path in ("app.py", "db.py", "report_assembly.py", "group_report_slides.py",
                 "analyst_scan.py", "tests/test_wideorbit.py", "CLAUDE.md",
                 "tests/ci/decks/report.json.gz", "requirements.txt"):
        check(f"waits for the daily run: {path}", d([path])["midday"] == [], d([path])["midday"])
    plan = d(["text_metrics.py"])
    check("the plan says why", any("a full run now" in w for w in plan["why"]), plan["why"])
    listed = [p for p in local_checks.MIDDAY_PATHS if "*" not in p]
    check("every named mid-day path exists", all((REPO / p).exists() for p in listed),
          [p for p in listed if not (REPO / p).exists()])
    import fnmatch
    import subprocess
    tracked = subprocess.run(["git", "ls-files"], cwd=str(REPO), capture_output=True,
                             text=True).stdout.split()
    for pattern in (p for p in local_checks.MIDDAY_PATHS if "*" in p):
        check(f"the pattern matches a tracked file: {pattern}",
              any(fnmatch.fnmatch(t, pattern) for t in tracked))


def check_lists():
    """CI and the local run split the test files between them: no file in
    both, none in neither except the live-model tests."""
    print("\nThe CI and local lists")
    every = {p.name for p in (REPO / "tests").glob("test_*.py")}
    ci = {f.name for f in run_all.discover(scope="ci")}
    local = {f.name for f in run_all.discover(scope="local")}
    check("no file is in both", not (ci & local), sorted(ci & local))
    check("every local-only entry is a real file", not (set(run_all.LOCAL_ONLY) - every),
          sorted(set(run_all.LOCAL_ONLY) - every))
    neither = every - ci - local
    live = {n for n in every if run_all.is_live_by_name(n) or n in run_all.EXCLUDED_BY_DEFAULT}
    check("the only files in neither are the live-model tests", neither == live,
          sorted(neither ^ live))
    check("the local list is exactly LOCAL_ONLY", local == set(run_all.LOCAL_ONLY) - live,
          sorted(local ^ set(run_all.LOCAL_ONLY)))


def check_powerpoint_policy():
    print("\nPowerPoint in an unattended run")
    saved = {k: os.environ.get(k) for k in (deck_render.POWERPOINT_ENV, deck_render.DEFERRED_ENV)}
    real_running, real_wait = deck_render.powerpoint_is_running, deck_render._OWN_WAIT_SECONDS
    real_platform = deck_render.sys.platform
    marker = Path(tempfile.mkdtemp()) / "deferred.txt"
    try:
        os.environ[deck_render.POWERPOINT_ENV] = "off"
        check("off: no renderer, whatever the machine has", not deck_render.renderer_available())

        os.environ[deck_render.POWERPOINT_ENV] = "own"
        os.environ[deck_render.DEFERRED_ENV] = str(marker)
        deck_render._OWN_WAIT_SECONDS = 0
        deck_render.powerpoint_is_running = lambda: True
        check("own, PowerPoint already open: not free", not deck_render._powerpoint_is_free())
        check("...and the deferral is written down", marker.exists())
        deck_render.powerpoint_is_running = lambda: False
        check("...and stays deferred for the rest of that run",
              not deck_render._powerpoint_is_free())
        marker.unlink()
        check("own, PowerPoint not open: free", deck_render._powerpoint_is_free())
        check("...with nothing recorded", not marker.exists())

        class Counts:
            def __init__(self, n):
                self.Count = n

        class FakePowerPoint:
            def __init__(self, presentations=0, windows=0):
                self.Presentations, self.Windows = Counts(presentations), Counts(windows)
                self.quit = False

            def Quit(self):
                self.quit = True

        ours = FakePowerPoint()
        deck_render.quit_if_ours(ours, borrowed=False)
        check("an instance this run started, nothing else in it: quit", ours.quit)
        theirs = FakePowerPoint()
        deck_render.quit_if_ours(theirs, borrowed=True)
        check("one that was already open: never quit", not theirs.quit)
        joined = FakePowerPoint(presentations=1, windows=1)
        deck_render.quit_if_ours(joined, borrowed=False)
        check("ours, but somebody opened a deck in it meanwhile: never quit", not joined.quit)
    finally:
        deck_render.powerpoint_is_running = real_running
        deck_render._OWN_WAIT_SECONDS = real_wait
        deck_render.sys.platform = real_platform
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def main():
    check_decide()
    check_midday()
    check_lists()
    check_powerpoint_policy()
    print(f"\n{'ALL PASSED' if not failures else str(len(failures)) + ' FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
