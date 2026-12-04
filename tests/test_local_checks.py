"""local_checks.decide: which local-only tests a change needs, and whether it
needs PowerPoint. Pure -- no git, no processes, nothing started.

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
    print("\nWhat runs for a change")
    d = local_checks.decide

    plan = d(["CLAUDE.md", "qa/QA_RULES.md", ".github/workflows/ci.yml"])
    check("docs only: nothing runs", plan["files"] == [] and not plan["scripts"]
          and not plan["powerpoint"], plan)

    plan = d(["app.py", "tests/test_wrapup_report.py"])
    check("app code: every local-only file", plan["files"] is None, plan)
    check("...without PowerPoint, and no render scripts",
          not plan["powerpoint"] and not plan["scripts"], plan)

    plan = d(["assembly.py"])
    check("slide-assembly code: every local-only file, with PowerPoint",
          plan["files"] is None and plan["powerpoint"], plan)
    check("...and the render scripts", plan["scripts"] == list(local_checks.RENDER_SCRIPTS), plan)

    for path in ("report_wrapup_slides.py", "build_master_cover_v2.py", "assets/gdw/a.png",
                 "tests/ci/decks/master.json", "text_metrics.py", "targeting_map.py"):
        check(f"a deck path gets PowerPoint: {path}", d([path])["powerpoint"])
    for path in ("db.py", "sports_lineup.py", "audience_catalog.py", "page_stages.py"):
        check(f"not a deck path: {path}", not d([path])["powerpoint"])

    plan = d(["tests/test_wideorbit.py", "tests/test_dev_mode.py"])
    check("only tests changed: just the changed local-only one (CI has the other)",
          plan["files"] == ["test_wideorbit.py"] and not plan["powerpoint"], plan)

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

    plan = d(["db.py"], render_pending=True)
    check("...and rides along with a code change",
          plan["files"] is None and plan["powerpoint"] and plan["scripts"], plan)

    plan = d([], renders_only=True)
    check("--renders: the render tests and scripts, with PowerPoint",
          plan["files"] == list(local_checks.RENDER_TESTS) and plan["powerpoint"]
          and plan["scripts"], plan)

    check("every render test is a local-only file",
          all(t in run_all.LOCAL_ONLY for t in local_checks.RENDER_TESTS),
          local_checks.RENDER_TESTS)
    listed = [p for p in local_checks.DECK_PATHS if "*" not in p]
    check("every named deck path exists", all((REPO / p).exists() for p in listed),
          [p for p in listed if not (REPO / p).exists()])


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
    check_powerpoint_policy()
    print(f"\n{'ALL PASSED' if not failures else str(len(failures)) + ' FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
