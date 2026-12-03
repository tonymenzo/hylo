"""The file dialog of the machine the hub runs on, for a setup row that
holds a path.

A page in a browser cannot learn a path from its own file dialog, so the
hub opens the system's: ``osascript`` on macOS, ``zenity`` or ``kdialog``
on Linux with a display. It is offered only where that dialog would
appear in front of the person at the page: not in a container, not over
SSH, not without a display, and not when ``HYLO_FILE_DIALOG=off``.
Nothing is saved here: the answer is a path, or None when the dialog was
closed, and the page then saves it as it would a typed one.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

PICKS = ("file", "folder")
TIMEOUT_S = 600.0
_lock = threading.Lock()


class ChooseError(Exception):
    pass


def _tool() -> str | None:
    env = os.environ
    if env.get("HYLO_FILE_DIALOG", "").lower() in ("off", "0", "no"):
        return None
    if env.get("SSH_CONNECTION") or env.get("SSH_TTY") or Path("/.dockerenv").exists() or Path("/run/.containerenv").exists():
        return None
    if sys.platform == "darwin":
        return shutil.which("osascript")
    if sys.platform.startswith("linux") and (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        return shutil.which("zenity") or shutil.which("kdialog")
    return None


def available() -> bool:
    return _tool() is not None


def _start(current: str) -> str:
    """Where the dialog opens: the nearest existing folder at or above
    the current value, else the home folder."""
    home = str(Path.home())
    if not current:
        return home
    p = Path(current).expanduser()
    for d in (p, *p.parents):
        if d.is_dir():
            return str(d) if str(d) != "/" else home
    return home


# The panel is opened by AppKit directly: it comes up at once and in front (a plain
# ``choose folder`` opens behind the window that asked, and ``activate`` costs two
# seconds). The pick, the prompt and the start folder are arguments, never script
# text. It is centred on the front window of the application that was in front
# when it was asked for (the one showing the page). A program can sit inside an
# application's bundle, so a file panel opens bundles as folders.
_MAC_PANEL = """ObjC.import("AppKit"); ObjC.import("CoreGraphics");
function run(argv) {
  var folder = argv[0] === "folder";
  var over = null;
  try {
    var pid = $.NSWorkspace.sharedWorkspace.frontmostApplication.processIdentifier;
    var ws = ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo(1 | 16, 0)));
    for (var i = 0; i < ws.length && !over; i++) if (ws[i].kCGWindowOwnerPID == pid && ws[i].kCGWindowLayer == 0) over = ws[i].kCGWindowBounds;
  } catch (e) {}
  var app = $.NSApplication.sharedApplication;
  app.setActivationPolicy($.NSApplicationActivationPolicyAccessory);
  var p = $.NSOpenPanel.openPanel;
  p.canChooseDirectories = folder; p.canChooseFiles = !folder;
  p.allowsMultipleSelection = false; p.treatsFilePackagesAsDirectories = !folder;
  p.message = argv[1]; p.prompt = "Choose";
  p.directoryURL = $.NSURL.fileURLWithPath(argv[2]);
  if (over) {
    var H = $.NSScreen.screens.objectAtIndex(0).frame.size.height, f = p.frame;
    p.setFrameOrigin($.NSMakePoint(over.X + (over.Width - f.size.width) / 2, H - over.Y - over.Height + (over.Height - f.size.height) / 2));
  }
  app.activateIgnoringOtherApps(true);
  p.makeKeyAndOrderFront(null);
  return p.runModal() == 1 ? p.URL.path.js : "";
}"""


def argv(tool: str, pick: str, prompt: str, start: str) -> list[str]:
    name = Path(tool).name
    if name == "osascript":
        return [tool, "-l", "JavaScript", "-e", _MAC_PANEL, pick, prompt, start]
    if name == "zenity":
        out = [tool, "--file-selection", f"--title={prompt}", f"--filename={start.rstrip('/')}/"]
        return out + ["--directory"] if pick == "folder" else out
    return [tool, "--title", prompt, "--getexistingdirectory" if pick == "folder" else "--getopenfilename", start]


def choose(pick: str, prompt: str, current: str = "") -> str | None:
    """Open the dialog and wait for it. The chosen path, or None when it
    was closed without a choice."""
    if pick not in PICKS:
        raise ChooseError("not a kind of path this page can choose")
    tool = _tool()
    if tool is None:
        raise ChooseError("this hub cannot open a file dialog here")
    if not _lock.acquire(blocking=False):
        raise ChooseError("a file dialog is already open")
    try:
        done = subprocess.run(argv(tool, pick, prompt, _start(current)), stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=TIMEOUT_S, shell=False)
    except subprocess.TimeoutExpired:
        return None
    except OSError as exc:
        raise ChooseError(f"the file dialog could not be opened ({type(exc).__name__})") from None
    finally:
        _lock.release()
    if done.returncode != 0:
        return None                                        # closed, or cancelled
    path = done.stdout.decode("utf-8", errors="replace").strip()
    if not path or any(ord(ch) < 32 for ch in path):
        return None
    return path.rstrip("/") if len(path) > 1 else path
