#!/usr/bin/env python3
"""The mini screen's state for the panel, without touching USB.

    lcdstate.py state   -> JSON: connected, folder, files, current, rotation, fit

It only reads sysfs and the settings `minipantalla` keeps; it never opens the
device, so it's safe to call often and while something is being saved.
"""
import configparser
import glob
import json
import os
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True

VID, PID = "2a55", "9990"
HOME = os.path.expanduser("~")
FOLDER = os.environ.get("MINIPANTALLA_DIR") or os.path.join(HOME, "Pictures", "minipantalla")


def find_tool():
    """The CLI: the one its ./install.sh puts in ~/.local/bin, or the package's in /usr/bin."""
    local = os.path.join(HOME, ".local", "bin", "minipantalla")
    if os.access(local, os.X_OK):
        return local
    return shutil.which("minipantalla") or local


TOOL = find_tool()
SETTINGS = os.path.join(HOME, ".config", "AppotechLCD", "settings.ini")
EXTS = {".gif", ".png", ".jpg", ".jpeg", ".bmp", ".mp4", ".mkv", ".webm", ".mov", ".avi"}
FITS = ("cover", "contain", "stretch")
VIDEO = {".mp4", ".mkv", ".webm", ".mov", ".avi"}


def connected():
    for vendor in glob.glob("/sys/bus/usb/devices/*/idVendor"):
        base = os.path.dirname(vendor)
        try:
            with open(vendor) as f, open(os.path.join(base, "idProduct")) as g:
                if f.read().strip() == VID and g.read().strip() == PID:
                    return True
        except OSError:
            continue
    return False


def streaming():
    """Is the service that sends to the screen running?"""
    try:
        r = subprocess.run(["systemctl", "--user", "-q", "is-active", "minipantalla.service"],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=3)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def settings():
    cp = configparser.ConfigParser()
    cp.optionxform = str
    try:
        cp.read(SETTINGS, encoding="utf-8")
    except (OSError, configparser.Error):
        return {}
    return dict(cp["settings"]) if cp.has_section("settings") else {}


def media_files():
    try:
        os.makedirs(FOLDER, exist_ok=True)
        entries = list(os.scandir(FOLDER))
    except OSError:
        return []
    out = []
    for e in entries:
        ext = os.path.splitext(e.name)[1].lower()
        if ext in EXTS:
            try:
                if not e.is_file():
                    continue
                st = e.stat()
            except OSError:
                continue
            out.append({"path": e.path, "name": e.name, "video": ext in VIDEO,
                        "size": st.st_size, "mtime": st.st_mtime})
    out.sort(key=lambda f: f["mtime"], reverse=True)
    return out


FACES_DIR = os.path.join(HOME, ".cache", "corico.minipantalla", "esferas")
FACES_STATE = os.path.join(HOME, ".local", "state", "corico.minipantalla", "esferas.json")
FACE_NAMES = ("reloj", "sistema", "claude", "claudito", "musica", "pomodoro", "mundo", "raton")


SITUATIONS = ("waiting", "battery", "game", "pomodoro", "music")   # as esferas.py


def faces():
    """The live faces esferas.py has drawn, whether music goes on top, and the
    automatic face: on or off, the order of its situations and the ignored ones."""
    try:
        with open(FACES_STATE, encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    saved = saved if isinstance(saved, dict) else {}
    order = saved.get("autoOrder") if isinstance(saved.get("autoOrder"), list) else []
    order = [x for x in order if isinstance(x, str) and x in SITUATIONS]
    ignored = saved.get("autoOff") if isinstance(saved.get("autoOff"), list) else []
    out = []
    for name in FACE_NAMES:
        path = os.path.join(FACES_DIR, name + ".png")
        try:
            st = os.stat(path)
            if os.path.isfile(path):
                out.append({"name": name, "path": path, "mtime": st.st_mtime_ns})
        except OSError:
            continue
    return {"list": out, "musicOverlay": saved.get("musicOverlay") is True,
            "auto": saved.get("auto") is True,
            "autoOrder": list(dict.fromkeys(order + list(SITUATIONS))),
            "autoOff": [x for x in SITUATIONS if x in ignored]}


def state():
    s = settings()
    try:
        rotation = int(s.get("LcdDir", 0)) & 3
    except ValueError:
        rotation = 0
    return {
        "connected": connected(),
        "folder": FOLDER,
        "files": media_files(),
        "current": s.get("ResPath", ""),
        "rotation": rotation,
        "fit": s.get("Fit") if s.get("Fit") in FITS else "cover",
        "streaming": streaming(),
        "installed": os.access(TOOL, os.X_OK),
        "tool": TOOL,
        "faces": faces(),
    }


if __name__ == "__main__":
    if sys.argv[1:] != ["state"]:
        print("uso: lcdstate.py state", file=sys.stderr)
        sys.exit(2)
    print(json.dumps(state()))
