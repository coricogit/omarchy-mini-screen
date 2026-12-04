#!/usr/bin/env python3
"""Estado de la mini pantalla para el panel, sin tocar el USB.

    lcdstate.py state   -> JSON: conectada, carpeta, archivos, actual, rotación, ajuste

Solo lee sysfs y los ajustes que guarda `minipantalla`; nunca abre el
dispositivo, así que es seguro llamarlo a menudo y mientras se guarda algo.
"""
import configparser
import glob
import json
import os
import shutil
import subprocess
import sys

VID, PID = "2a55", "9990"
HOME = os.path.expanduser("~")
FOLDER = os.environ.get("MINIPANTALLA_DIR") or os.path.join(HOME, "Pictures", "minipantalla")


def find_tool():
    """El CLI: el de su ./install.sh (~/.local/bin) o el del paquete (/usr/bin)."""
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
    """¿Está en marcha el servicio que transmite a la pantalla?"""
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
        if ext in EXTS and e.is_file():
            st = e.stat()
            out.append({"path": e.path, "name": e.name, "video": ext in VIDEO,
                        "size": st.st_size, "mtime": st.st_mtime})
    out.sort(key=lambda f: f["mtime"], reverse=True)
    return out


FACES_DIR = os.path.join(HOME, ".cache", "corico.minipantalla", "esferas")
FACES_STATE = os.path.join(HOME, ".local", "state", "corico.minipantalla", "esferas.json")
FACE_NAMES = ("reloj", "sistema", "claude", "claudito", "musica")


def faces():
    """Las esferas en vivo que ya dibujó esferas.py, y si la música va encima."""
    try:
        with open(FACES_STATE, encoding="utf-8") as f:
            overlay = json.load(f).get("musicOverlay") is True
    except (OSError, ValueError, AttributeError):
        overlay = False
    out = []
    for name in FACE_NAMES:
        path = os.path.join(FACES_DIR, name + ".png")
        if os.path.isfile(path):
            out.append({"name": name, "path": path})
    return {"list": out, "musicOverlay": overlay}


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
