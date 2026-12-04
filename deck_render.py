"""deck_render.py -- render a generated .pptx to one PNG per slide.

Test tooling, not part of the app. It exists because every layout failure
this project has shipped was invisible to an assertion and obvious in a
picture: a Comscore footer read as a programme row, a table whose declared
height cleared the floor while the rendered one didn't, per-page impressions
that contradicted their own spot counts. Geometry checks confirm what you
thought to measure; a rendering shows what's actually there.

Uses PowerPoint itself through COM rather than LibreOffice. Not a preference
-- LibreOffice is blocked by policy on this machine -- but it turns out to be
the better answer anyway: this is the same renderer the client will open the
deck in, so what it draws is what they see, including font substitution and
autofit behaviour a converter would approximate.

    python deck_render.py some_deck.pptx out_dir/

Requires Windows with PowerPoint and `pywin32`. `render_deck` raises
`RenderUnavailable` anywhere else, and callers are expected to skip rather
than fail -- a machine without PowerPoint can still run every other suite.
"""

import os
import tempfile
import shutil
import subprocess
import sys
import time
from pathlib import Path


class RenderUnavailable(RuntimeError):
    """No renderer on this machine. Callers should skip, not fail."""


# How an unattended run may use PowerPoint (local_checks.py sets it):
#   unset  today's behaviour, for a run somebody is watching
#   "off"  no PowerPoint at all: every render check skips
#   "own"  only an instance this run starts. If PowerPoint is already open it
#          is somebody's window, and a COM Dispatch would attach to it, so the
#          render checks are deferred instead: every caller skips, and the
#          file named by PROPOSAL_BUILDER_POWERPOINT_DEFERRED records it.
POWERPOINT_ENV = "PROPOSAL_BUILDER_POWERPOINT"
DEFERRED_ENV = "PROPOSAL_BUILDER_POWERPOINT_DEFERRED"
_OWN_WAIT_SECONDS = 30      # an instance this run just quit takes a moment to exit


def renderer_available():
    if sys.platform != "win32":
        return False
    policy = (os.environ.get(POWERPOINT_ENV) or "").strip().lower()
    if policy == "off":
        return False
    try:
        import win32com.client  # noqa: F401
    except ImportError:
        return False
    if policy == "own" and not _powerpoint_is_free():
        return False
    return True


def _powerpoint_is_free():
    """No PowerPoint process is up, so one started now is this run's own.
    Once a run finds one open it stays deferred, so its checks agree."""
    marker = os.environ.get(DEFERRED_ENV)
    if marker and os.path.exists(marker):
        return False
    deadline = time.time() + _OWN_WAIT_SECONDS
    while powerpoint_is_running():
        if time.time() >= deadline:
            print("DEFERRED -- PowerPoint is open; render checks wait for a run when it isn't.")
            if marker:
                try:
                    with open(marker, "a", encoding="utf-8") as handle:
                        handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {sys.argv[0]}\n")
                except OSError:
                    pass
            return False
        time.sleep(2)
    return True


def quit_if_ours(powerpoint, borrowed):
    """Quit PowerPoint only when this process started it and nothing else is
    open in it. PowerPoint is one process per machine: a window somebody
    opens while a hidden render is running lands in the same process, and
    quitting then would close their work."""
    if powerpoint is None or borrowed:
        return
    try:
        if powerpoint.Presentations.Count or powerpoint.Windows.Count:
            return
    except Exception:                                            # noqa: BLE001
        return
    try:
        powerpoint.Quit()
    except Exception:                                            # noqa: BLE001
        pass


# Where rendered decks and images go. Deliberately NOT inside the repo: the
# project lives in a OneDrive-synced folder, and OneDrive treats a generated
# .pptx there as co-authored -- PowerPoint then raises a modal "resolve
# conflict" prompt, which blocks COM automation entirely (every subsequent
# call fails with "Cannot perform this action with a modal dialog displayed")
# and needs a human to dismiss it. Same family as the file-lock problems this
# renderer already works around. Override with PROPOSAL_BUILDER_RENDER_DIR.
RENDER_DIR_ENV = "PROPOSAL_BUILDER_RENDER_DIR"


def render_root():
    """Local, non-synced directory to write rendered output into."""
    configured = os.environ.get(RENDER_DIR_ENV)
    if configured:
        return Path(configured)
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return Path(base) / "Temp" / "proposal-builder-renders" if os.environ.get("LOCALAPPDATA")         else Path(base) / "proposal-builder-renders"


def powerpoint_is_running():
    """Is a PowerPoint window already open? Windows only; False elsewhere.

    Asked before automating it, for two separate reasons. A COM Dispatch
    attaches to an existing instance rather than starting its own, so
    quitting afterwards would close the user's PowerPoint and whatever they
    had unsaved in it. And a modal dialog in that window (OneDrive's "resolve
    conflict" prompt is the one this project hits) blocks every COM call with
    "Cannot perform this action with a modal dialog displayed".
    """
    if sys.platform != "win32":
        return False
    try:
        result = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq POWERPNT.EXE", "/NH"],
            capture_output=True, text=True, timeout=20)
    except Exception:                                            # noqa: BLE001
        return False
    return "POWERPNT" in (result.stdout or "").upper()


def render_deck(pptx_path, out_dir, width=1600):
    """Render every slide to PNG. Returns the list of image paths, in order.

    The deck is opened without a window and closed again whatever happens --
    an orphaned PowerPoint process holds a file lock that makes the next run
    fail with a bare PackageNotFoundError, which is a genuinely confusing way
    to discover you left one running.
    """
    if not renderer_available():
        raise RenderUnavailable(
            "Rendering needs Windows with PowerPoint and pywin32 installed.")

    import pythoncom
    import win32com.client

    source = Path(pptx_path).resolve()
    target = Path(out_dir).resolve()
    # Clear the old images individually rather than removing the directory:
    # this repo lives in a OneDrive folder, and sync holds a handle on a
    # directory it's mid-upload, which turns rmtree into PermissionError.
    target.mkdir(parents=True, exist_ok=True)
    for stale in target.glob("slide_*.png"):
        try:
            stale.unlink()
        except OSError:
            pass

    # Whether PowerPoint was already up decides whether we may close it
    # afterwards. Dispatch attaches to a running instance, so quitting one we
    # didn't start closes the user's windows and their unsaved work.
    borrowed = powerpoint_is_running()

    pythoncom.CoInitialize()
    powerpoint = presentation = None
    try:
        powerpoint = win32com.client.Dispatch("PowerPoint.Application")
        # ReadOnly and WithWindow=False: the deck is a build artefact, and a
        # visible window steals focus from whoever is using the machine.
        # One retry: OneDrive can still hold a freshly written 25MB deck when
        # PowerPoint first reaches for it, which surfaces as a flat "could
        # not open the file" on a deck that is perfectly well formed.
        for attempt in range(2):
            try:
                presentation = powerpoint.Presentations.Open(
                    str(source), ReadOnly=True, WithWindow=False)
                break
            except Exception:                                    # noqa: BLE001
                if attempt:
                    raise
                time.sleep(3)
        height = int(width * presentation.PageSetup.SlideHeight
                     / presentation.PageSetup.SlideWidth)
        for index in range(1, presentation.Slides.Count + 1):
            slide = presentation.Slides(index)
            slide.Export(str(target / f"slide_{index:03d}.png"), "PNG", width, height)
    except Exception as exc:                                     # noqa: BLE001
        raise RenderUnavailable(f"PowerPoint couldn't render this deck: {exc}") from exc
    finally:
        try:
            if presentation is not None:
                presentation.Close()
        finally:
            # Only an instance we started. Leaving one we started running
            # is an orphan holding file locks; closing one we didn't is
            # shutting down an application somebody is using.
            quit_if_ours(powerpoint, borrowed)
            pythoncom.CoUninitialize()

    return sorted(target.glob("slide_*.png"))


def render_presentation(prs, out_dir, name="deck", width=1600):
    """Same, for an in-memory Presentation -- saves it beside the images so
    the .pptx that produced a suspect slide is always at hand."""
    target = Path(out_dir).resolve()
    target.mkdir(parents=True, exist_ok=True)
    saved = target / f"{name}.pptx"
    prs.save(str(saved))
    return render_deck(saved, target / f"{name}_slides"), saved


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    out = argv[2] if len(argv) > 2 else "rendered"
    try:
        images = render_deck(argv[1], out)
    except RenderUnavailable as exc:
        print(f"SKIP -- {exc}")
        return 0
    print(f"{len(images)} slide(s) -> {Path(out).resolve()}")
    for image in images:
        print("  ", image.name)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
