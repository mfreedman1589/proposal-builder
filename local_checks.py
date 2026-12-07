"""The local half of the test gate: one full run a day, detached, read back later.

GitHub Actions runs everything a public runner can (ci.yml). What it can't --
tests needing real client files, the master deck, live Supabase data, the
network, the deck's fonts or PowerPoint (tests/run_all.py LOCAL_ONLY) -- runs
on this machine.

WHEN (Matt, 2026-12-07). Not after every commit: a commit gets the suites it
affects (python tests/run_all.py <pattern> --chunks 1) and CI on push. The
full run here is started once a day, right before the nightly merge, with
PowerPoint closed. The one exception is a change to MIDDAY_PATHS (deck
assembly, text measurement, the master deck): `plan` says so, and a full run
is started mid-day as well.

    python local_checks.py plan            what a run would cover, and whether
                                           a mid-day full run applies
    python local_checks.py start           start the full run detached; returns at once
    python local_checks.py status          the result for HEAD (exit 0 = passed)
    python local_checks.py status --wait 9 poll up to 9 minutes for it to finish

`start` goes through PowerShell's Start-Process so the run is not a child of
the shell that started it and survives that shell being closed. Output goes
to a log file; `status` reads the record and the log.

WHAT RUNS is decided from the files changed since the last local pass (or
since origin/main when there is none):

    code or data changed       every LOCAL_ONLY file, WITH PowerPoint, then
                               tests/render_scenarios.py and
                               tests/validate_text_metrics.py
    only tests changed         the changed test files that are LOCAL_ONLY
    only docs changed          nothing

POWERPOINT. Render checks run only in a PowerPoint this run starts itself.
If PowerPoint is already open it is somebody's window: the render checks are
deferred (never attached to it, never closed), the deferral is recorded, and
the next `start` retries them. `status` says so when they are still deferred
after that retry. A deferral does not fail the run.

State lives outside the repo (it names commits and holds test output):
%LOCALAPPDATA%/Temp/proposal-builder-local-checks.
"""
import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "tests"))
import run_all  # noqa: E402 -- LOCAL_ONLY and its tags are the one list

# A change to any of these does not wait for the daily run: proposal deck
# assembly, text measurement and the master deck. A mistake here reaches every
# deck, and only the full run with PowerPoint shows it.
MIDDAY_PATHS = (
    "assembly.py", "slide_map.py", "slide_inheritance.py", "text_metrics.py",
    "build_master_*.py", "tests/ci/decks/master*",
)
# Test files that draw through PowerPoint when it is there.
RENDER_TESTS = tuple(sorted(
    {name for name, tags in run_all.LOCAL_ONLY.items() if run_all.COM in tags}
    | {"test_draft_regression.py", "test_case_study_import.py", "test_group_scenarios.py"}))
RENDER_SCRIPTS = ("tests/render_scenarios.py", "tests/validate_text_metrics.py")
# Changes that can't move a test result.
DOC_PATHS = ("*.md", "*.docx", ".gitignore", ".github/*", "qa/*", "user_guide_assets/*",
             ".claude/*")


def state_dir():
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) / "Temp" if base else Path(tempfile.gettempdir())
    path = root / "proposal-builder-local-checks"
    path.mkdir(parents=True, exist_ok=True)
    return path


def git(*args):
    return subprocess.run(["git", *args], cwd=str(REPO), capture_output=True,
                          text=True, encoding="utf-8", errors="replace").stdout.strip()


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, data):
    Path(path).write_text(json.dumps(data, indent=1), encoding="utf-8")


def _matches(path, patterns):
    return any(fnmatch.fnmatch(path, p) for p in patterns)


def changed_since(base, head="HEAD"):
    out = git("diff", "--name-only", base, head)
    return [line.strip().replace("\\", "/") for line in out.splitlines() if line.strip()]


def base_commit():
    """The last commit the local half passed on, when HEAD descends from it;
    otherwise where dev left main."""
    last = read_json(state_dir() / "last_pass.json") or {}
    commit = last.get("commit")
    if commit and subprocess.run(["git", "merge-base", "--is-ancestor", commit, "HEAD"],
                                 cwd=str(REPO), capture_output=True).returncode == 0:
        return commit, "the last local pass"
    return git("merge-base", "origin/main", "HEAD"), "origin/main"


def decide(changed, render_pending=False, renders_only=False):
    """{"files": None (every LOCAL_ONLY file) | [names], "powerpoint": bool,
    "scripts": [...], "why": [...], "midday": [paths]} for a list of changed
    paths. Pure. `midday` names the changed MIDDAY_PATHS files: non-empty
    means this change gets a full run now rather than at the end of the day."""
    tests = [Path(p).name for p in changed
             if p.startswith("tests/") and Path(p).name.startswith("test_") and p.endswith(".py")]
    docs = [p for p in changed if _matches(p, DOC_PATHS)]
    midday = [p for p in changed if _matches(p, MIDDAY_PATHS)]
    code = [p for p in changed
            if p not in docs and not (p.startswith("tests/") and Path(p).name in tests)]
    why = []
    if renders_only:
        files, code = list(RENDER_TESTS), []
        why.append("render checks only")
    elif code:
        files = None
        why.append(f"code or data changed ({len(code)} file(s), e.g. {code[0]}): "
                   f"every local-only file and the PowerPoint render checks")
    else:
        files = sorted(t for t in set(tests) if t in run_all.LOCAL_ONLY)
        if files:
            why.append(f"only tests changed: the {len(files)} changed local-only file(s)")
        else:
            why.append("nothing that needs this machine changed")
    touches_render_test = bool(files) and any(t in RENDER_TESTS for t in files)
    powerpoint = bool(code) or renders_only or touches_render_test
    if midday:
        why.append(f"deck assembly, text measurement or the master deck changed "
                   f"({', '.join(midday[:4])}{', ...' if len(midday) > 4 else ''}): "
                   f"a full run now, not only before the nightly merge")
    if render_pending and not powerpoint:
        powerpoint = True
        files = sorted(set(files) | set(RENDER_TESTS)) if files is not None else None
        why.append("render checks deferred by an earlier run: retried now")
    scripts = list(RENDER_SCRIPTS) if (code or renders_only or render_pending) else []
    return {"files": files, "powerpoint": powerpoint, "scripts": scripts, "why": why,
            "midday": midday}


def current_plan(renders_only=False):
    base, base_name = base_commit()
    head = git("rev-parse", "HEAD")
    changed = changed_since(base) if base and base != head else []
    pending = read_json(state_dir() / "render_pending.json")
    plan = decide(changed, render_pending=bool(pending), renders_only=renders_only)
    plan.update({"head": head, "base": base, "base_name": base_name, "changed": len(changed)})
    return plan


def nothing_to_run(plan):
    return plan["files"] == [] and not plan["scripts"]


def describe(plan):
    lines = [f"dev HEAD {plan['head'][:7]}; {plan['changed']} file(s) changed since "
             f"{plan['base_name']} ({(plan['base'] or '')[:7]})"]
    lines += [f"  - {w}" for w in plan["why"]]
    if nothing_to_run(plan):
        lines.append("Runs: nothing.")
        return "\n".join(lines)
    count = len(run_all.LOCAL_ONLY) if plan["files"] is None else len(plan["files"])
    lines.append(f"Runs: {count} test file(s)"
                 + (f" + {', '.join(plan['scripts'])}" if plan["scripts"] else "")
                 + f"; PowerPoint: {'its own instance only' if plan['powerpoint'] else 'not used'}")
    return "\n".join(lines)


# -- start -------------------------------------------------------------------

def _pid_alive(pid):
    if not pid:
        return False
    try:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                             capture_output=True, text=True, timeout=20).stdout
    except Exception:                                            # noqa: BLE001
        return False
    return str(pid) in out


def latest_record():
    pointer = read_json(state_dir() / "latest.json") or {}
    return read_json(pointer.get("record", "")) if pointer.get("record") else None


def cmd_start(args):
    if git("status", "--porcelain"):
        print("local checks: the working tree has uncommitted changes -- commit first, "
              "so the result belongs to a commit.")
        return 1
    running = latest_record()
    if running and running.get("state") == "running" and _pid_alive(running.get("pid")):
        print(f"local checks: a run is already going on {running['head'][:7]} "
              f"(log: {running['log']}).")
        return 2
    plan = current_plan(renders_only=args.renders)
    print(describe(plan))
    if nothing_to_run(plan):
        return 0
    run_id = f"{plan['head'][:7]}_{time.strftime('%Y%m%d_%H%M%S')}"
    record_path = state_dir() / f"run_{run_id}.json"
    log_path = state_dir() / f"run_{run_id}.log"
    record = {"id": run_id, "head": plan["head"], "plan": plan, "state": "starting",
              "log": str(log_path), "record": str(record_path),
              "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    write_json(record_path, record)
    write_json(state_dir() / "latest.json", {"record": str(record_path)})
    # Start-Process, hidden: not a child of this shell, so it outlives it.
    command = ("Start-Process -FilePath '{exe}' -ArgumentList '-u','local_checks.py','run',"
               "'--record','{rec}' -WorkingDirectory '{cwd}' -WindowStyle Hidden").format(
                   exe=sys.executable, rec=record_path, cwd=REPO)
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                          capture_output=True, text=True)
    if done.returncode != 0:
        print(f"local checks: could not start ({done.stderr.strip()[:300]})")
        return 1
    print(f"Started detached. Log: {log_path}\nRead it with: python local_checks.py status")
    return 0


# -- run (the detached process) ----------------------------------------------

def cmd_run(args):
    record = read_json(args.record)
    plan = record["plan"]
    marker = state_dir() / f"deferred_{record['id']}.txt"
    if marker.exists():
        marker.unlink()
    env = {**os.environ, "PYTHONIOENCODING": "utf-8",
           "PROPOSAL_BUILDER_POWERPOINT": "own" if plan["powerpoint"] else "off",
           "PROPOSAL_BUILDER_POWERPOINT_DEFERRED": str(marker)}
    record.update({"state": "running", "pid": os.getpid(), "steps": []})
    write_json(args.record, record)
    started = time.time()
    steps = []
    if plan["files"] is None or plan["files"]:
        cmd = [sys.executable, "-u", "tests/run_all.py", "--local-only"]
        if plan["files"] is not None:
            cmd += ["--files", ",".join(plan["files"])]
        steps.append(("tests", cmd))
    for script in plan["scripts"]:
        steps.append((script, [sys.executable, "-u", script]))
    with open(record["log"], "a", encoding="utf-8", errors="replace") as log:
        for name, cmd in steps:
            log.write(f"\n##### {name}: {' '.join(cmd[2:])}\n")
            log.flush()
            code = subprocess.run(cmd, cwd=str(REPO), env=env, stdout=log,
                                  stderr=subprocess.STDOUT).returncode
            record["steps"].append({"name": name, "exit": code})
            write_json(args.record, record)
    head_now = git("rev-parse", "HEAD")
    clean = not git("status", "--porcelain")
    deferred = marker.exists()
    failed = [s["name"] for s in record["steps"] if s["exit"] != 0]
    record.update({
        "state": "done", "finished": time.strftime("%Y-%m-%d %H:%M:%S"),
        "minutes": round((time.time() - started) / 60, 1),
        "failed_steps": failed,
        "same_commit": head_now == record["head"] and clean,
        "renders": ("not needed" if not plan["powerpoint"]
                    else "deferred" if deferred else "ran"),
    })
    record["passed"] = not failed and record["same_commit"]
    write_json(args.record, record)
    pending_path = state_dir() / "render_pending.json"
    if plan["powerpoint"]:
        if deferred:
            pending = read_json(pending_path) or {"since": record["head"], "attempts": 0}
            pending["attempts"] += 1
            write_json(pending_path, pending)
        elif pending_path.exists():
            pending_path.unlink()
    if record["passed"] and not args_renders_only(plan):
        write_json(state_dir() / "last_pass.json",
                   {"commit": record["head"], "at": record["finished"]})
    return 0 if record["passed"] else 1


def args_renders_only(plan):
    return plan["why"][:1] == ["render checks only"]


# -- status ------------------------------------------------------------------

_LOG_LINES = re.compile(r"\d+ passed, \d+ failed|\[(?:FAIL|TIMEOUT)\]|^CHUNKS WITH FAILURES|"
                        r"^DEFERRED|FAILED to build|^Sweep complete|OVERLAP|drift", re.IGNORECASE)


def _log_summary(path, limit=40):
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    picked = [line.rstrip() for line in lines if _LOG_LINES.search(line)]
    return picked[-limit:]


def _render_note():
    pending = read_json(state_dir() / "render_pending.json")
    if not pending:
        return None
    if pending.get("attempts", 0) >= 2:
        return (f"RENDER CHECKS STILL DEFERRED after a retry ({pending['attempts']} runs since "
                f"{pending['since'][:7]} found PowerPoint open). They need a run with "
                f"PowerPoint closed: python local_checks.py start --renders")
    return (f"Render checks deferred (PowerPoint was open) since {pending['since'][:7]}; "
            f"the next start retries them.")


def status_once():
    head = git("rev-parse", "HEAD")
    record = latest_record()
    note = _render_note()
    if record and record.get("head") == head:
        if record.get("state") in ("starting", "running"):
            if record.get("state") == "running" and not _pid_alive(record.get("pid")):
                print(f"local checks: the run on {head[:7]} stopped without finishing "
                      f"(log: {record['log']}). Start it again.")
                return 1
            print(f"local checks: running on {head[:7]} since {record['started']} "
                  f"(log: {record['log']})")
            for line in _log_summary(record["log"], 6):
                print(f"  {line}")
            return 2
        verdict = "PASSED" if record.get("passed") else "FAILED"
        print(f"local checks: {verdict} on {head[:7]} in {record.get('minutes')} min; "
              f"render checks: {record.get('renders')} (log: {record['log']})")
        for why in record["plan"]["why"]:
            print(f"  - {why}")
        if not record.get("same_commit"):
            print("  The tree or HEAD changed while it ran, so the result is not for this "
                  "commit. Start it again.")
        if record.get("failed_steps"):
            print(f"  Failed: {', '.join(record['failed_steps'])}")
        for line in _log_summary(record["log"]):
            print(f"  {line}")
        if note:
            print(note)
        return 0 if record.get("passed") else 1
    plan = current_plan()
    if nothing_to_run(plan):
        print(f"local checks: nothing to run for {head[:7]} "
              f"({plan['why'][-1]}; base {plan['base_name']}).")
        if note:
            print(note)
        return 0
    print(f"local checks: no full run for {head[:7]} yet (one runs before the nightly "
          f"merge). python local_checks.py start")
    if plan.get("midday"):
        print(f"  Due now, not tonight: {', '.join(plan['midday'])} changed "
              f"(deck assembly, text measurement or the master deck).")
    return 3


def cmd_status(args):
    deadline = time.time() + args.wait * 60
    while True:
        code = status_once()
        if code != 2 or time.time() >= deadline:
            return code
        time.sleep(30)
        print()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("plan")
    start = sub.add_parser("start")
    start.add_argument("--renders", action="store_true",
                       help="only the PowerPoint render checks (a deferred retry)")
    run = sub.add_parser("run")
    run.add_argument("--record", required=True)
    status = sub.add_parser("status")
    status.add_argument("--wait", type=float, default=0, help="minutes to poll while running")
    args = parser.parse_args()
    if args.command == "plan":
        print(describe(current_plan()))
        return 0
    return {"start": cmd_start, "run": cmd_run, "status": cmd_status}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
