#!/usr/bin/env python3
"""Live faces for the round mini screen.

Started by the plugin's service (Esferas.qml). Draws five 480×480 faces with
Pillow into ~/.cache/corico.minipantalla/esferas/:

    reloj      the time, with CPU and GPU use in two rings
    sistema    CPU, RAM and GPU, with their temperatures
    claude     your Claude plan limits (needs Claudito)
    claudito   Claudito wearing the hat of what Claude Code is doing
    musica     the cover of what's playing (MPRIS) and its progress round the edge
    pomodoro   the pomodoro of the keyboard plugin (corico.keyboard) as a ring that empties
    mundo      the cities of the bar's Elsewhen widget, on a 24-hour ring
    raton      the mouse battery and its forecast (corico.mouse); when it gets low it
               goes on top of whatever is showing for a few seconds, once per charge
    nucleo     Núcleo's reactor (corico.nucleo, when installed): CPU, GPU, RAM and
               disk as four rings, the CPU in the middle; while one of Núcleo's
               warnings lasts it turns over (the theme's text as background) with
               the hot value large, and goes on top if Núcleo asks for it

At the start it draws them all once, so the panel can pick them like any other
file. After that it redraws only the one on the screen, and only when something
visible changes; the minipantalla service sees the new file and sends it.
With "what's playing on top" on, music puts the music face up and, when it
stops, your picture comes back.

    esferas.py                        the service
    esferas.py set musicOverlay on|off
"""
import sys

sys.dont_write_bytecode = True   # new files in the plugin folder reload the shell

import configparser  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import urllib.request  # noqa: E402

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
OUT_DIR = os.path.join(HOME, ".cache", "corico.minipantalla", "esferas")
STATE_DIR = os.path.join(HOME, ".local", "state", "corico.minipantalla")
STATE_FILE = os.path.join(STATE_DIR, "esferas.json")
LCD_SETTINGS = os.path.join(HOME, ".config", "AppotechLCD", "settings.ini")
RUNTIME = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
SHOWING = os.path.join(RUNTIME, "minipantalla", "estado.json")   # written by the minipantalla service
NUCLEO_READING = os.path.join(RUNTIME, "corico.nucleo", "reading.json")   # Núcleo's latest, every 2 s
NUCLEO_ALERT = os.path.join(RUNTIME, "corico.nucleo", "alert.json")       # its warnings, when they change
NUCLEO_SUMMARY = os.path.join(RUNTIME, "corico.nucleo", "summary.json")   # the day's summary, once a day
SUMMARY_SECONDS = 600                                                     # shown on Núcleo's face this long
NUCLEO_MANIFEST = os.path.join(HOME, ".config", "omarchy", "plugins", "corico.nucleo", "manifest.json")


def find_tool():
    """The CLI: the one its ./install.sh puts in ~/.local/bin, or the package's in /usr/bin."""
    local = os.path.join(HOME, ".local", "bin", "minipantalla")
    if os.access(local, os.X_OK):
        return local
    return shutil.which("minipantalla") or local


TOOL = find_tool()
CLAUDITO_VIEW = os.path.join(RUNTIME, "claudito", "view.json")
STATUSLINE = os.path.join(RUNTIME, "claudito", "statusline.json")
POMODORO = os.path.join(HOME, ".local", "state", "corico.keyboard", "pomodoro.json")
MOUSE_BATTERY = os.path.join(HOME, ".local", "state", "corico.mouse", "battery.json")
SHELL_JSON = os.path.join(HOME, ".config", "omarchy", "shell.json")

FACES = ("reloj", "sistema", "claude", "claudito", "musica", "pomodoro", "mundo", "raton", "nucleo")
SIZE = 480
TICK = 1.0
LIVE_EVERY = 3.0       # the system face's numbers move all the time: redraw it at most this often
MUSIC_EVERY = 2.0      # with the music face on the screen (its bar moves)
MUSIC_SAFETY = 60.0    # without it, only in case a signal was missed
MUSIC_GONE_SECONDS = 6     # this long silent and the music face leaves the screen
ART_MAX_BYTES = 3 * 1024 * 1024
ART_TIMEOUT = 5
LOW_BATTERY = 15           # the mouse face turns red, and goes on top once per charge
LOW_ON_TOP_SECONDS = 20
BATTERY_EVERY = 60.0       # the battery history only changes every 5 minutes
MAX_CITIES = 4

# Colors: the Omarchy theme's (colors.toml), or these without a theme.
THEME_FILES = (os.path.join(HOME, ".local", "state", "omarchy", "current", "theme", "colors.toml"),
               os.path.join(HOME, ".config", "omarchy", "current", "theme", "colors.toml"))
DARK = {"bg": (20, 20, 26), "text": (244, 241, 230), "blue": (95, 179, 240), "coral": (238, 126, 85),
        "green": (62, 155, 110), "amber": (242, 179, 61), "red": (230, 80, 70)}
CLAUDE = (217, 119, 87)   # Claudito is this color whatever the theme

BG, RING_BG, TEXT, DIM = DARK["bg"], (44, 43, 51), DARK["text"], (170, 166, 154)
ACCENT = DARK["blue"]
BLUE, CORAL, GREEN, AMBER, RED = DARK["blue"], DARK["coral"], DARK["green"], DARK["amber"], DARK["red"]


def mix(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def hex_rgb(value):
    v = str(value).strip().lstrip("#")
    if len(v) != 6:
        raise ValueError(value)
    return tuple(int(v[k:k + 2], 16) for k in (0, 2, 4))


def theme_file():
    return next((p for p in THEME_FILES if os.path.isfile(p)), None)


def theme_stamp():
    p = theme_file()
    try:
        return p, os.stat(p).st_mtime_ns if p else None
    except OSError:
        return None


def load_palette(path=None):
    """Takes the theme's colors (or the usual dark ones)."""
    global BG, RING_BG, TEXT, DIM, BLUE, CORAL, GREEN, AMBER, RED, ACCENT
    colors = {}
    path = path or theme_file()
    if path:
        try:
            import tomllib
            with open(path, "rb") as f:
                colors = tomllib.load(f)
        except (OSError, ValueError, ImportError):
            colors = {}

    def pick(key, fallback):
        try:
            return hex_rgb(colors[key])
        except (KeyError, ValueError):
            return fallback
    BG = pick("background", DARK["bg"])
    TEXT = pick("foreground", DARK["text"])
    DIM = mix(TEXT, BG, 0.42)
    RING_BG = mix(BG, TEXT, 0.13)
    BLUE = pick("blue", DARK["blue"])
    CORAL = pick("orange", pick("bright_red", DARK["coral"]))
    GREEN = pick("green", DARK["green"])
    AMBER = pick("yellow", DARK["amber"])
    RED = pick("red", DARK["red"])
    ACCENT = pick("accent", BLUE)


MODE_COLORS = {
    "build": (242, 179, 61), "terminal": (92, 90, 82), "search": (46, 95, 168),
    "explore": (62, 155, 110), "lead": (31, 58, 104), "plan": (126, 87, 194),
    "create": (212, 93, 140), "work": (138, 133, 119), "thinking": (238, 126, 85),
    "waiting": (238, 126, 85), "done": (242, 179, 61),
}


# ---------- Text ----------

def lang_stamp():
    p = os.path.join(HOME, ".config", "omarchy", "language")
    try:
        return os.stat(p).st_mtime_ns
    except OSError:
        return None


def language():
    try:
        with open(os.path.join(HOME, ".config", "omarchy", "language"), encoding="utf-8") as f:
            code = f.read().strip()
    except OSError:
        return "en"
    return code if code.replace("-", "").isalpha() and 2 <= len(code) <= 6 else "en"


def catalog():
    """The plugin's strings in Omarchy's language, with English underneath."""
    out = {}
    lang = language()
    for name in ("en", lang.split("-")[0], lang):
        try:
            with open(os.path.join(HERE, "i18n", name + ".json"), encoding="utf-8") as f:
                out.update({k: v for k, v in json.load(f).items() if isinstance(v, str)})
        except (OSError, ValueError):
            pass
    return out


# ---------- Drawing ----------

def font_path(bold):
    try:
        out = subprocess.run(["fc-match", "-f", "%{file}",
                              "JetBrainsMono Nerd Font:bold" if bold else "JetBrainsMono Nerd Font"],
                             capture_output=True, text=True, timeout=3).stdout.strip()
        return out if os.path.isfile(out) else None
    except (OSError, subprocess.SubprocessError):
        return None


class Fonts:
    def __init__(self):
        self.paths = {True: font_path(True), False: font_path(False)}
        self.cache = {}

    def get(self, size, bold=False):
        key = (size, bold)
        if key not in self.cache:
            path = self.paths[bold]
            self.cache[key] = ImageFont.truetype(path, size * K) if path else ImageFont.load_default(size * K)
        return self.cache[key]


K = 3                  # drawn at 3× and scaled down at the end: smooth edges
GAUGE = (135, 270)     # gauges start at the bottom left and leave the bottom free


def canvas(bg=None):
    img = Image.new("RGB", (SIZE * K, SIZE * K), bg or BG)
    return img, ImageDraw.Draw(img, "RGBA")


def finish(img):
    return img.resize((SIZE, SIZE), Image.LANCZOS)


def arc(d, r, width, start, sweep, color):
    """An arc with round ends. r is the radius of its center line (in 480 px)."""
    if sweep <= 0:
        return
    c, w = SIZE * K / 2, width * K
    outer = (r + width / 2) * K
    if sweep >= 360:
        d.ellipse((c - outer, c - outer, c + outer, c + outer), outline=color, width=round(w))
        return
    d.arc((c - outer, c - outer, c + outer, c + outer), start, start + sweep, fill=color, width=round(w))
    for a in (start, start + sweep):
        x, y = c + r * K * math.cos(math.radians(a)), c + r * K * math.sin(math.radians(a))
        d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=color)


def gauge(d, r, width, fraction, color, start=GAUGE[0], sweep=GAUGE[1]):
    arc(d, r, width, start, sweep, RING_BG)
    fraction = max(0.0, min(1.0, fraction or 0))
    if fraction > 0:
        arc(d, r, width, start, max(1.0, sweep * fraction), color)


def ring(d, radius, width, fraction, color):
    """A full ring starting at the top (the music bar uses it)."""
    gauge(d, radius, width, fraction, color, -90, 360)


def text(d, x, y, value, font, fill=None, anchor="mm"):
    d.text((x * K, y * K), value, font=font, fill=fill or TEXT, anchor=anchor)


def centered(d, y, value, font, fill=None):
    text(d, SIZE / 2, y, value, font, fill)


def dot_label(d, x, y, color, label, value, fonts):
    """● CPU 34 %, centrado en x."""
    lf, vf = fonts.get(19, True), fonts.get(19)
    gap = 8 * K
    lw, vw = d.textlength(label, font=lf), d.textlength(value, font=vf)
    total = 12 * K + gap + lw + 6 * K + vw
    x0 = x * K - total / 2
    r = 6 * K
    d.ellipse((x0, y * K - r, x0 + 2 * r, y * K + r), fill=color)
    d.text((x0 + 2 * r + gap, y * K), label, font=lf, fill=TEXT, anchor="lm")
    d.text((x0 + 2 * r + gap + lw + 6 * K, y * K), value, font=vf, fill=DIM, anchor="lm")


def clip(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def pct(v):
    return "–" if v is None else "%d%%" % round(v)


def mmss(seconds):
    seconds = max(0, int(seconds or 0))
    return "%d:%02d" % (seconds // 60, seconds % 60)


def long_date(t, lt):
    """'Thursday' and 'December 4' (or 'jueves' and '4 de diciembre'), with the catalog's names."""
    days = (t.get("face.days") or "Monday,Tuesday,Wednesday,Thursday,Friday,Saturday,Sunday").split(",")
    months = (t.get("face.months") or "January,February,March,April,May,June,July,August,September,"
              "October,November,December").split(",")
    day = days[lt.tm_wday] if len(days) == 7 else time.strftime("%A", lt)
    month = months[lt.tm_mon - 1] if len(months) == 12 else time.strftime("%B", lt)
    return day, (t.get("face.date") or "%2 %1").replace("%1", str(lt.tm_mday)).replace("%2", month)


# ---------- Data ----------

class Stats:
    """CPU, RAM, GPU and temperatures, read without starting anything heavy."""

    def __init__(self):
        self.prev = None
        self.cpu = None
        self.gpu = None
        self.gpu_temp = None
        self.nvidia = None

    def update(self, want_gpu):
        try:
            with open("/proc/stat") as f:
                fields = [int(x) for x in f.readline().split()[1:]]
            idle, total = fields[3] + fields[4], sum(fields)
            if self.prev:
                dt = total - self.prev[1]
                self.cpu = 100.0 * (1 - (idle - self.prev[0]) / dt) if dt > 0 else self.cpu
            self.prev = (idle, total)
        except (OSError, ValueError, IndexError):
            pass
        if want_gpu:
            self.read_gpu()
        elif self.nvidia:
            self.nvidia.terminate()
            self.nvidia = None

    def read_gpu(self):
        for path in sorted(os.listdir("/sys/class/drm")) if os.path.isdir("/sys/class/drm") else []:
            busy = os.path.join("/sys/class/drm", path, "device", "gpu_busy_percent")
            try:
                with open(busy) as f:
                    self.gpu = float(f.read())
                return
            except (OSError, ValueError):
                continue
        if self.nvidia is None and os.access("/usr/bin/nvidia-smi", os.X_OK):
            try:   # one process reporting every 2 s, instead of one per reading
                self.nvidia = subprocess.Popen(
                    ["/usr/bin/nvidia-smi", "--query-gpu=utilization.gpu,temperature.gpu",
                     "--format=csv,noheader,nounits", "-l", "2"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
                threading.Thread(target=self.read_nvidia, args=(self.nvidia,), daemon=True).start()
            except OSError:
                self.nvidia = False

    def read_nvidia(self, proc):
        for line in proc.stdout:
            try:
                util, temp = (float(x) for x in line.split(",")[:2])
                self.gpu, self.gpu_temp = util, temp
            except ValueError:
                continue

    @staticmethod
    def ram():
        try:
            info = {}
            with open("/proc/meminfo") as f:
                for line in f:
                    k, v = line.split(":")
                    info[k] = int(v.split()[0])
            return 100.0 * (1 - info["MemAvailable"] / info["MemTotal"])
        except (OSError, ValueError, KeyError, ZeroDivisionError):
            return None

    @staticmethod
    def cpu_temp():
        for h in sorted(os.listdir("/sys/class/hwmon")) if os.path.isdir("/sys/class/hwmon") else []:
            base = os.path.join("/sys/class/hwmon", h)
            try:
                with open(os.path.join(base, "name")) as f:
                    if f.read().strip() not in ("k10temp", "coretemp", "zenpower"):
                        continue
                with open(os.path.join(base, "temp1_input")) as f:
                    return int(f.read()) / 1000
            except (OSError, ValueError):
                continue
        return None


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def claude_limits(now):
    data = read_json(STATUSLINE) or {}
    out = {}
    for key in ("five_hour", "seven_day"):
        lim = (data.get("rate_limits") or {}).get(key) or {}
        p, resets = lim.get("used_percentage"), lim.get("resets_at")
        if isinstance(resets, (int, float)) and resets < now:
            p, resets = 0, None
        out[key] = (p if isinstance(p, (int, float)) else None, resets if isinstance(resets, (int, float)) else None)
    return out


def pomodoro_state():
    """The keyboard plugin's pomodoro: {phase, round, startedAt, endsAt}, or None."""
    raw = read_json(POMODORO)
    if not isinstance(raw, dict) or raw.get("phase") not in ("focus", "break"):
        return None
    try:
        out = {"phase": raw["phase"], "round": max(1, min(99, int(raw["round"]))),
               "startedAt": float(raw["startedAt"]), "endsAt": float(raw["endsAt"])}
    except (KeyError, TypeError, ValueError):
        return None
    return out if out["endsAt"] > out["startedAt"] else None


def mouse_forecast(samples):
    """Hours left and % a day at the pace since the last charge (as corico.mouse
    works it out), or None while there is too little of it."""
    if not samples or samples[-1][2]:
        return None
    run = []
    for s in reversed(samples):
        if s[2] or (run and s[1] < run[-1][1]):
            break
        run.append(s)
    run.reverse()
    span, drop = run[-1][0] - run[0][0], run[0][1] - run[-1][1]
    if span < 3 * 3600 or drop < 3:
        return None
    per_hour = drop / (span / 3600)
    return {"hoursLeft": run[-1][1] / per_hour, "perDay": per_hour * 24}


def mouse_battery():
    """{percent, charging, at, lastCharge, forecast} from corico.mouse's history, or None."""
    raw = read_json(MOUSE_BATTERY)
    samples = raw.get("samples") if isinstance(raw, dict) else None
    if not isinstance(samples, list):
        return None
    samples = [x for x in samples[-5000:] if isinstance(x, list) and len(x) == 3
               and isinstance(x[0], (int, float)) and isinstance(x[1], int) and 0 <= x[1] <= 100
               and isinstance(x[2], bool)]
    if not samples:
        return None
    at, percent, charging = samples[-1]
    last_charge = max((x[0] for x in samples if x[2]), default=0)
    return {"percent": percent, "charging": charging, "at": at, "lastCharge": last_charge,
            "forecast": mouse_forecast(samples)}


def local_zone():
    try:
        link = os.readlink("/etc/localtime")
        return link.split("zoneinfo/", 1)[1] if "zoneinfo/" in link else None
    except OSError:
        return os.environ.get("TZ")


def world_cities():
    """[{name, zone}] from the Elsewhen widget in shell.json (its first copy on the bar)."""
    found = []

    def walk(o):
        if found:
            return
        if isinstance(o, dict):
            if o.get("id") == "omarchy.elsewhen" and isinstance(o.get("cities"), list):
                found.append(o["cities"])
                return
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(read_json(SHELL_JSON))
    out = []
    for c in (found[0] if found else [])[:MAX_CITIES]:
        if isinstance(c, dict) and isinstance(c.get("zone"), str) and isinstance(c.get("name"), str):
            out.append({"name": clip(c["name"], 12), "zone": c["zone"][:64]})
    return out


class Music:
    """What's playing, over MPRIS (the D-Bus session bus)."""

    def __init__(self):
        self.bus = None
        self.art_url, self.art = None, None
        self.changed = threading.Event()
        self.changed.set()
        self.listening = self.listen()

    def listen(self):
        """Listens on another thread to the players' signals (start, pause,
        track change, close), so as not to ask blindly. False if it can't:
        then it asks as before."""
        try:
            import dbus
            from dbus.mainloop.glib import DBusGMainLoop
            from gi.repository import GLib
            # Kept on the object: a local one would close on leaving here.
            self.signal_bus = bus = dbus.SessionBus(private=True, mainloop=DBusGMainLoop())
            bus.add_signal_receiver(lambda *a, **k: self.changed.set(), signal_name="PropertiesChanged",
                                    dbus_interface="org.freedesktop.DBus.Properties",
                                    path="/org/mpris/MediaPlayer2")
            bus.add_signal_receiver(lambda name, *_: str(name).startswith("org.mpris.MediaPlayer2.")
                                    and self.changed.set(), signal_name="NameOwnerChanged",
                                    dbus_interface="org.freedesktop.DBus")
            threading.Thread(target=GLib.MainLoop().run, daemon=True).start()
            return True
        except Exception:   # noqa: BLE001 - no GLib or no D-Bus
            return False

    def due(self, now, last, on_screen):
        """Whether it's time to ask again what's playing."""
        if on_screen:
            return now - last >= MUSIC_EVERY
        if not self.listening:
            return now - last >= MUSIC_EVERY
        return self.changed.is_set() or now - last >= MUSIC_SAFETY

    def now_playing(self):
        """{title, artist, art, position, length} of the player that's playing, or None."""
        self.changed.clear()
        try:
            import dbus
            if self.bus is None:
                self.bus = dbus.SessionBus()
            for name in self.bus.list_names():
                if not str(name).startswith("org.mpris.MediaPlayer2."):
                    continue
                obj = self.bus.get_object(name, "/org/mpris/MediaPlayer2")
                props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
                p = "org.mpris.MediaPlayer2.Player"
                if str(props.Get(p, "PlaybackStatus")) != "Playing":
                    continue
                meta = props.Get(p, "Metadata")
                try:
                    position = int(props.Get(p, "Position")) / 1e6
                except Exception:   # noqa: BLE001 - not every player gives it
                    position = None
                length = int(meta.get("mpris:length", 0)) / 1e6 or None
                artists = meta.get("xesam:artist") or []
                return {"title": clip(meta.get("xesam:title", ""), 40),
                        "artist": clip(", ".join(str(a) for a in artists), 40),
                        "art": str(meta.get("mpris:artUrl", "")),
                        "position": position, "length": length}
        except Exception:   # noqa: BLE001 - D-Bus gone, a player closing halfway
            self.bus = None
        return None

    @staticmethod
    def _safe_https_url(url):
        import ipaddress
        import socket
        import urllib.parse
        p = urllib.parse.urlparse(url)
        if p.scheme != "https" or not p.hostname:
            return False
        try:
            infos = socket.getaddrinfo(p.hostname, p.port or 443, type=socket.SOCK_STREAM)
        except OSError:
            return False
        for info in infos:
            try:
                ip = ipaddress.ip_address(info[4][0])
                if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
                    return False
            except ValueError:
                return False
        return True

    def artwork(self, url):
        """The cover as an image, or None. Only file:// and public https://, with a size cap."""
        if url == self.art_url:
            return self.art
        img = None
        try:
            if url.startswith("file://"):
                path = urllib.request.url2pathname(url[7:])
                if os.path.getsize(path) <= ART_MAX_BYTES:
                    cand = Image.open(path)
                    if cand.width * cand.height <= 4096 * 4096:
                        cand.load()
                        img = cand
            elif url.startswith("https://") and self._safe_https_url(url):
                check = self._safe_https_url

                class _SafeRedirect(urllib.request.HTTPRedirectHandler):
                    def redirect_request(self, req, fp, code, msg, headers, newurl):
                        if not check(newurl):
                            raise ValueError("blocked redirect")
                        return super().redirect_request(req, fp, code, msg, headers, newurl)

                opener = urllib.request.build_opener(_SafeRedirect)
                with opener.open(url, timeout=ART_TIMEOUT) as r:
                    if r.headers.get_content_type().startswith("image/"):
                        data = r.read(ART_MAX_BYTES + 1)
                        if len(data) <= ART_MAX_BYTES:
                            cand = Image.open(io.BytesIO(data))
                            if cand.width * cand.height <= 4096 * 4096:
                                cand.load()
                                img = cand
        except Exception:   # noqa: BLE001 - broken or unreachable cover: a disc is drawn
            img = None
        self.art_url, self.art = url, img.convert("RGB") if img else None
        return self.art


# ---------- Faces ----------

def face_clock(fonts, t, stats, now, known=None):
    """Clock face: minute marks (those already past this hour in color), the
    time in large type, the day and date, and CPU and GPU below."""
    lt = time.localtime(now)
    key = ("reloj", time.strftime("%H:%M %d", lt), round((stats.cpu or 0) / 3), round((stats.gpu or 0) / 3))
    if key == known:
        return key, None
    img, d = canvas()
    c = SIZE * K / 2
    for i in range(60):
        hour = i % 5 == 0
        a = math.radians(i * 6 - 90)
        r1, r2 = 226, 226 - (16 if hour else 7)
        color = BLUE if i <= lt.tm_min and i else (TEXT if hour else RING_BG)
        if i == 0:
            color = BLUE if lt.tm_min == 0 else TEXT
        w = (5 if hour else 3) * K
        d.line((c + r1 * K * math.cos(a), c + r1 * K * math.sin(a), c + r2 * K * math.cos(a),
                c + r2 * K * math.sin(a)), fill=color, width=w)
    day, date = long_date(t, lt)
    centered(d, 148, day, fonts.get(26), DIM)
    centered(d, 232, time.strftime("%H:%M", lt), fonts.get(106, True))
    centered(d, 314, date, fonts.get(26))
    dot_label(d, 180, 372, BLUE, "CPU", pct(stats.cpu), fonts)
    dot_label(d, 300, 372, CORAL, "GPU", pct(stats.gpu), fonts)
    return key, finish(img)


def face_system(fonts, t, stats, now, known=None):
    """Three gauges (CPU, RAM, GPU), the CPU temperature in the middle and the
    legend in the gap at the bottom."""
    ram = stats.ram()
    temp = stats.cpu_temp()
    key = ("sistema", round((stats.cpu or 0) / 3), round((ram or 0) / 3), round((stats.gpu or 0) / 3),
           round(temp or 0), round(stats.gpu_temp or 0))
    if key == known:
        return key, None
    img, d = canvas()
    gauge(d, 212, 18, (stats.cpu or 0) / 100, BLUE)
    gauge(d, 186, 18, (ram or 0) / 100, GREEN)
    gauge(d, 160, 18, (stats.gpu or 0) / 100, CORAL)
    hot = temp is not None and temp >= 85
    centered(d, 168, "CPU", fonts.get(22, True), DIM)
    centered(d, 228, "–" if temp is None else "%d°" % temp, fonts.get(84, True), RED if hot else TEXT)
    if stats.gpu_temp is not None:
        centered(d, 292, "GPU %d°" % stats.gpu_temp, fonts.get(22), DIM)
    dot_label(d, 172, 410, BLUE, "CPU", pct(stats.cpu), fonts)
    dot_label(d, 308, 410, GREEN, "RAM", pct(ram), fonts)
    dot_label(d, 240, 442, CORAL, "GPU", pct(stats.gpu), fonts)
    return key, finish(img)


def face_claude(fonts, t, stats, now, known=None):
    limits = claude_limits(now)
    five, five_reset = limits["five_hour"]
    week, _ = limits["seven_day"]
    key = ("claude", five, week, five_reset)
    if key == known:
        return key, None
    img, d = canvas()
    alarm = (five or 0) >= 80
    gauge(d, 208, 24, (five or 0) / 100, RED if alarm else CLAUDE)
    gauge(d, 178, 10, (week or 0) / 100, BLUE)
    centered(d, 150, "Claude", fonts.get(26, True), CLAUDE)
    centered(d, 230, pct(five), fonts.get(100, True), RED if alarm else TEXT)
    centered(d, 300, t.get("face.fiveHour", "5-hour window"), fonts.get(22), DIM)
    if five is None:
        centered(d, 336, t.get("face.noClaude", "no data"), fonts.get(19), DIM)
    elif five_reset:
        centered(d, 336, t.get("face.resets", "resets %1").replace(
            "%1", time.strftime("%H:%M", time.localtime(five_reset))), fonts.get(20), DIM)
    dot_label(d, 240, 412, BLUE, t.get("face.weekLabel", "Week"), pct(week), fonts)
    return key, finish(img)


def draw_claudito(d, cx, top, scale, hat_color, eyes=True):
    """Blocky Claudito: hat, body, eyes and legs."""
    s = scale
    body = (cx - 20 * s, top + 8 * s, cx + 20 * s, top + 38 * s)
    if hat_color:
        d.rectangle((cx - 14 * s, top, cx + 14 * s, top + 8 * s), fill=hat_color)
        d.rectangle((cx - 18 * s, top + 6 * s, cx + 18 * s, top + 9 * s), fill=hat_color)
    d.rectangle(body, fill=CLAUDE)
    d.rectangle((cx - 24 * s, top + 20 * s, cx - 20 * s, top + 26 * s), fill=CLAUDE)
    d.rectangle((cx + 20 * s, top + 20 * s, cx + 24 * s, top + 26 * s), fill=CLAUDE)
    eye = (20, 20, 26)
    if eyes:
        d.rectangle((cx - 11 * s, top + 17 * s, cx - 6 * s, top + 23 * s), fill=eye)
        d.rectangle((cx + 6 * s, top + 17 * s, cx + 11 * s, top + 23 * s), fill=eye)
    else:   # asleep
        d.rectangle((cx - 12 * s, top + 21 * s, cx - 5 * s, top + 23 * s), fill=eye)
        d.rectangle((cx + 5 * s, top + 21 * s, cx + 12 * s, top + 23 * s), fill=eye)
    for x in (-15, -6, 3, 12):
        d.rectangle((cx + x * s, top + 38 * s, cx + (x + 3) * s, top + 44 * s), fill=CLAUDE)


def face_claudito(fonts, t, stats, now, known=None):
    """Claudito wearing the hat of what Claude Code is doing, in a ring of its color."""
    view = read_json(CLAUDITO_VIEW) or {}
    mode = view.get("mode") if isinstance(view.get("mode"), str) else "sleep"
    project = clip(view.get("project"), 24)
    hat = MODE_COLORS.get(mode)
    asleep = mode == "sleep"
    blink = not asleep and int(now) % 6 == 0
    key = ("claudito", mode, project, blink)
    if key == known:
        return key, None
    img, d = canvas()
    arc(d, 226, 8, 0, 360, mix(hat, BG, 0.25) if hat else RING_BG)
    if not asleep:
        c = SIZE * K / 2
        glow = Image.new("L", img.size, 0)
        ImageDraw.Draw(glow).ellipse((c - 150 * K, c - 170 * K, c + 150 * K, c + 130 * K), fill=40)
        img.paste(Image.new("RGB", img.size, hat or CLAUDE), (0, 0),
                  glow.filter(ImageFilter.GaussianBlur(60 * K)))
        d = ImageDraw.Draw(img, "RGBA")
    draw_claudito(d, SIZE * K // 2, 112 * K, 4 * K, hat, eyes=not asleep and not blink)
    if mode == "waiting":
        f = fonts.get(36, True)
        d.rounded_rectangle((318 * K, 88 * K, 352 * K, 136 * K), radius=8 * K, fill=CLAUDE)
        d.text((335 * K, 112 * K), "!", font=f, fill=(20, 20, 26), anchor="mm")
    label = t.get("face.mode." + mode) or t.get("face.mode.sleep", "Zzz…")
    centered(d, 334, clip(label, 22), fonts.get(32, True), DIM if asleep else TEXT)
    if project and not asleep:
        centered(d, 374, project, fonts.get(22), DIM)
    return key, finish(img)


def rounded_cover(art, size, radius):
    cover = ImageOps.fit(art, (size, size), Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    return cover, mask


def face_music(fonts, t, stats, now, playing, art, known=None):
    white, soft = (250, 248, 242), (214, 210, 200)
    if not playing:
        if known == ("musica", None):
            return known, None
        img, d = canvas()
        c = SIZE * K / 2
        y = 205 * K
        for r, fill in ((104, mix(BG, TEXT, 0.10)), (86, None), (70, None), (54, None)):
            box = (c - r * K, y - r * K, c + r * K, y + r * K)
            if fill:
                d.ellipse(box, fill=fill)
            else:
                d.ellipse(box, outline=RING_BG, width=2 * K)
        d.ellipse((c - 32 * K, y - 32 * K, c + 32 * K, y + 32 * K), fill=CORAL)
        d.ellipse((c - 6 * K, y - 6 * K, c + 6 * K, y + 6 * K), fill=BG)
        centered(d, 358, t.get("face.nothing", "Nothing playing"), fonts.get(26), DIM)
        return ("musica", None), finish(img)
    pos, length = playing.get("position"), playing.get("length")
    progress = (pos / length) if pos and length else 0
    key = ("musica", playing["title"], playing["artist"], playing["art"], round(progress * 120))
    if key == known:
        return key, None
    big = SIZE * K
    if art is not None:
        bg = ImageOps.fit(art, (120, 120), Image.LANCZOS).filter(ImageFilter.GaussianBlur(10))
        img = bg.resize((big, big), Image.BICUBIC)
    else:
        img = Image.new("RGB", (big, big), mix(BG, (20, 20, 26), 0.6))
    img = Image.blend(img, Image.new("RGB", img.size, (10, 10, 14)), 0.55)
    d = ImageDraw.Draw(img, "RGBA")
    size, top = 212, 78
    x0 = (SIZE - size) // 2
    shadow = Image.new("L", img.size, 0)
    ImageDraw.Draw(shadow).rounded_rectangle((x0 * K, (top + 8) * K, (x0 + size) * K, (top + size + 8) * K),
                                             radius=20 * K, fill=150)
    img.paste((0, 0, 0), (0, 0), shadow.resize((SIZE // 2, SIZE // 2)).filter(ImageFilter.GaussianBlur(7))
              .resize(img.size, Image.BICUBIC))
    d = ImageDraw.Draw(img, "RGBA")
    if art is not None:
        cover, mask = rounded_cover(art, size * K, 18 * K)
        img.paste(cover, (x0 * K, top * K), mask)
    else:
        d.rounded_rectangle((x0 * K, top * K, (x0 + size) * K, (top + size) * K), radius=18 * K, fill=CORAL)
        cx, cy = SIZE / 2 * K, (top + size / 2) * K
        d.ellipse((cx - 50 * K, cy - 50 * K, cx + 50 * K, cy + 50 * K), outline=white, width=5 * K)
        d.ellipse((cx - 12 * K, cy - 12 * K, cx + 12 * K, cy + 12 * K), fill=white)
    arc(d, 227, 6, 0, 360, (255, 255, 255, 50))
    if progress > 0:
        arc(d, 227, 6, -90, max(1.0, 360 * min(1, progress)), white)
    centered(d, 330, clip(playing["title"], 24), fonts.get(28, True), white)
    if playing["artist"]:
        centered(d, 366, clip(playing["artist"], 30), fonts.get(21), soft)
    if length:
        centered(d, 404, "%s / %s" % (mmss(pos), mmss(length)), fonts.get(18), (180, 176, 168))
    return key, finish(img)


def face_pomodoro(fonts, t, stats, now, known=None):
    """The keyboard's pomodoro: a ring that empties from the top, the time
    left, the phase, one dot per round and when it ends."""
    pomo = pomodoro_state()
    if pomo is None:
        key = ("pomodoro", None)
        if key == known:
            return key, None
        img, d = canvas()
        ring(d, 214, 18, 0, GREEN)
        centered(d, 226, "--:--", fonts.get(92, True), DIM)
        centered(d, 300, t.get("face.pomo.none", "No pomodoro"), fonts.get(24, True), DIM)
        centered(d, 336, t.get("face.pomo.hint", "Start one in Omarchy RGB"), fonts.get(18), DIM)
        return key, finish(img)
    focus = pomo["phase"] == "focus"
    left = max(0, int(math.ceil(pomo["endsAt"] - now)))
    total = pomo["endsAt"] - pomo["startedAt"]
    key = ("pomodoro", pomo["phase"], pomo["round"], left)
    if key == known:
        return key, None
    color = GREEN if focus else BLUE
    img, d = canvas()
    ring(d, 214, 18, left / total if total > 0 else 0, color)
    centered(d, 226, mmss(left), fonts.get(92, True))
    centered(d, 298, t.get("face.pomo.focus" if focus else "face.pomo.break",
                           "FOCUS" if focus else "BREAK"), fonts.get(22, True), color)
    done = pomo["round"] - 1 if focus else pomo["round"]
    dots = min(8, max(4, done + 1))
    r, gap = 7, 26
    x0 = SIZE / 2 - gap * (dots - 1) / 2
    for i in range(dots):
        cx, cy = (x0 + i * gap) * K, 342 * K
        d.ellipse((cx - r * K, cy - r * K, cx + r * K, cy + r * K), fill=color if i < done else RING_BG)
        if i == done and focus:   # the round under way: a ring
            d.ellipse((cx - r * K, cy - r * K, cx + r * K, cy + r * K), outline=color, width=2 * K)
    centered(d, 388, t.get("face.pomo.ends", "ends %1").replace(
        "%1", time.strftime("%H:%M", time.localtime(pomo["endsAt"]))), fonts.get(18), DIM)
    return key, finish(img)


def sun_or_moon(d, x, y, day, r=7):
    """A sun (filled) or a moon (crescent) centered on x, y in 480 px."""
    x, y, r = x * K, y * K, r * K
    if day:
        d.ellipse((x - r, y - r, x + r, y + r), fill=AMBER)
    else:
        d.ellipse((x - r, y - r, x + r, y + r), fill=DIM)
        o = r * 0.55
        d.ellipse((x - r + o, y - r - o * 0.4, x + r + o, y + r - o * 0.4), fill=BG)


def city_now(city, now):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    try:
        return datetime.fromtimestamp(now, ZoneInfo(city["zone"]))
    except (KeyError, ValueError, OSError):
        return None


def face_world(fonts, t, stats, now, known=None):
    """The Elsewhen widget's cities: the first one large, the rest under it,
    with day or night and the difference with your time, and every city as a
    dot on a 24-hour ring (noon at the top)."""
    from datetime import datetime
    cities = world_cities()
    here = local_zone()
    local = datetime.fromtimestamp(now).astimezone()
    rows = []
    for c in cities:
        dt = city_now(c, now)
        if dt is None:
            continue
        diff = (dt.utcoffset() - local.utcoffset()).total_seconds() / 3600
        rows.append({"name": c["name"], "time": dt.strftime("%H:%M"), "hour": dt.hour + dt.minute / 60,
                     "day": 7 <= dt.hour < 19, "diff": diff, "wday": dt.weekday(),
                     "otherDay": dt.date() != local.date(), "here": c["zone"] == here})
    key = ("mundo", local.strftime("%H:%M"), tuple((r["name"], r["time"]) for r in rows))
    if key == known:
        return key, None
    img, d = canvas()
    arc(d, 226, 4, 0, 360, RING_BG)
    arc(d, 226, 4, 180, 180, mix(RING_BG, AMBER, 0.25))     # 6:00 to 18:00, the daylight half
    c = SIZE * K / 2
    for r in rows:
        a = math.radians(-90 + (r["hour"] - 12) * 15)
        x, y, rad = c + 226 * K * math.cos(a), c + 226 * K * math.sin(a), 7 * K
        d.ellipse((x - rad, y - rad, x + rad, y + rad), fill=ACCENT if r["here"] else TEXT, outline=BG, width=2 * K)
    if not rows:
        centered(d, 220, local.strftime("%H:%M"), fonts.get(92, True))
        centered(d, 296, t.get("face.world.none", "Add cities to the Elsewhen widget"), fonts.get(18), DIM)
        return key, finish(img)
    days = (t.get("face.days") or "Monday,Tuesday,Wednesday,Thursday,Friday,Saturday,Sunday").split(",")

    def offset(r):
        if abs(r["diff"]) < 0.01:
            return t.get("face.world.same", "your time")
        h = ("%+.1f" % r["diff"]).replace(".0", "")
        return t.get("face.world.diff", "%1 h").replace("%1", h.replace("-", "−"))

    def sub(r, y, x, size):
        label = offset(r)
        if r["otherDay"] and len(days) == 7:
            label = days[r["wday"]][:3] + " · " + label
        f = fonts.get(size)
        w = d.textlength(label, font=f) / K
        sun_or_moon(d, x - w / 2 - 6, y, r["day"], 6)
        text(d, x + 8, y, label, f, DIM)

    top, rest = rows[0], rows[1:]
    single = not rest
    ty = 200 if single else 128
    text(d, SIZE / 2, ty, top["name"].upper(), fonts.get(20, True), ACCENT if top["here"] else DIM)
    text(d, SIZE / 2, ty + 52, top["time"], fonts.get(76 if single else 64, True))
    sub(top, ty + 100 if single else ty + 96, SIZE / 2, 18)
    if rest:
        d.line((130 * K, 254 * K, 350 * K, 254 * K), fill=RING_BG, width=2 * K)
        gap = {1: 0, 2: 140, 3: 112}[len(rest)]
        x0 = SIZE / 2 - gap * (len(rest) - 1) / 2
        for i, r in enumerate(rest):
            x = x0 + i * gap
            text(d, x, 288, r["name"].upper(), fonts.get(16, True), ACCENT if r["here"] else DIM)
            text(d, x, 326, r["time"], fonts.get(38 if len(rest) < 3 else 32, True))
            sub(r, 364, x, 15)
    return key, finish(img)


def battery_left(t, forecast):
    if not forecast:
        return ""
    hours, per_day = forecast["hoursLeft"], forecast["perDay"]
    if hours >= 48:
        left = t.get("face.mouse.days", "~%1 days").replace("%1", str(round(hours / 24)))
    else:
        left = t.get("face.mouse.hours", "~%1 h").replace("%1", str(max(1, round(hours))))
    return t.get("face.mouse.pace", "%1 · %2 %/day").replace("%1", left).replace("%2", str(round(per_day)))


def face_mouse(fonts, t, stats, now, known=None, battery=None):
    """corico.mouse's battery: a gauge, the forecast and a battery icon. Red
    from 15 %."""
    b = battery if battery is not None else mouse_battery()
    if b is None:
        key = ("raton", None)
        if key == known:
            return key, None
        img, d = canvas()
        gauge(d, 200, 22, 0, ACCENT)
        centered(d, 222, "–", fonts.get(92, True), DIM)
        centered(d, 300, t.get("face.mouse.none", "No mouse data"), fonts.get(20), DIM)
        return key, finish(img)
    low = b["percent"] <= LOW_BATTERY and not b["charging"]
    hours_ago = int((now - b["at"]) // 3600)
    line = (t.get("face.mouse.charging", "Charging") if b["charging"]
            else battery_left(t, b["forecast"]))
    key = ("raton", b["percent"], b["charging"], line, low, min(hours_ago, 48))
    if key == known:
        return key, None
    color = RED if low else (GREEN if b["charging"] else ACCENT)
    img, d = canvas()
    gauge(d, 200, 22, b["percent"] / 100, color)
    centered(d, 214, "%d%%" % b["percent"], fonts.get(92, True), RED if low else TEXT)
    if low:
        centered(d, 278, t.get("face.mouse.low", "Charge the mouse"), fonts.get(22, True), RED)
    elif line:
        centered(d, 278, line, fonts.get(20), GREEN if b["charging"] else DIM)
    # a battery: body, tip and the charge inside
    x0, y0, w, h = 205, 312, 64, 32
    d.rectangle((x0 * K, y0 * K, (x0 + w) * K, (y0 + h) * K), outline=DIM, width=3 * K)
    d.rectangle(((x0 + w) * K, (y0 + 9) * K, (x0 + w + 6) * K, (y0 + h - 9) * K), fill=DIM)
    inner = (w - 10) * b["percent"] / 100
    if inner > 0:
        d.rectangle(((x0 + 5) * K, (y0 + 5) * K, (x0 + 5 + inner) * K, (y0 + h - 5) * K), fill=color)
    if hours_ago >= 2:
        centered(d, 384, t.get("face.mouse.ago", "read %1 h ago").replace("%1", str(hours_ago)),
                 fonts.get(16), DIM)
    else:
        centered(d, 384, "DAREU A950", fonts.get(16, True), DIM)
    return key, finish(img)


def nucleo_reading(now):
    """Núcleo's latest reading, or None when it is not running (nothing for 30 s)."""
    r = read_json(NUCLEO_READING)
    if not isinstance(r, dict) or not isinstance(r.get("cpu"), (int, float)) or now - (r.get("t") or 0) > 30:
        return None
    return r


def nucleo_hot(r):
    """The warning to show large: (label key, value text) or None."""
    over = [o for o in (r.get("over") or []) if isinstance(o, dict) and isinstance(o.get("value"), (int, float))]
    order = {"gpuTemp": 0, "cpuTemp": 1, "ram": 2}
    over.sort(key=lambda o: order.get(o.get("key"), 9))
    if not over:
        return None
    o = over[0]
    return o.get("key"), ("%d%%" if o.get("key") == "ram" else "%d°") % round(o["value"])


def face_nucleo(fonts, t, stats, now, known=None):
    """Núcleo's reactor: CPU outside (thickest), then GPU, RAM and disk."""
    r = nucleo_reading(now)
    if r is None:
        key = ("nucleo", None)
        if key == known:
            return key, None
        img, d = canvas()
        for radius in (212, 184, 162, 142):
            arc(d, radius, 4, -90, 360, RING_BG)
        centered(d, 220, "Núcleo", fonts.get(34, True), DIM)
        centered(d, 262, t.get("face.nucleo.off", "not running"), fonts.get(20), DIM)
        return key, finish(img)

    def num(v):
        return max(0.0, min(100.0, float(v))) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0
    gpu = r.get("gpu") if isinstance(r.get("gpu"), dict) else {}
    values = [num(r.get("cpu")), num(gpu.get("util")), num((r.get("ram") or {}).get("pct")),
              num((r.get("disk") or {}).get("pct"))]
    hot = nucleo_hot(r)
    if not hot:
        s = nucleo_summary(now)
        if s:
            return face_summary(fonts, t, s, known)
    cpu_temp, gpu_temp = r.get("cpuTemp"), gpu.get("temp")
    key = ("nucleo", round(values[0] / 2), round(values[1] / 3), round(values[2] / 3), round(values[3]),
           round(cpu_temp) if isinstance(cpu_temp, (int, float)) else None,
           round(gpu_temp) if isinstance(gpu_temp, (int, float)) else None, hot)
    if key == known:
        return key, None
    ink, paper = (BG, TEXT) if hot else (TEXT, BG)
    track = mix(paper, ink, 0.16)
    img, d = canvas(paper)
    for (radius, width), value in zip(((212, 22), (184, 12), (162, 12), (142, 12)), values):
        arc(d, radius, width, -90, 360, track)
        if value > 0:
            arc(d, radius, width, -90, max(1.0, 3.6 * value), ink)
    dim = mix(ink, paper, 0.42)
    if hot:
        label = {"cpuTemp": "face.nucleo.cpuHot", "gpuTemp": "face.nucleo.gpuHot", "ram": "face.nucleo.ramHot"}
        centered(d, 180, t.get(label.get(hot[0], ""), "!").upper(), fonts.get(20, True), ink)
        centered(d, 238, hot[1], fonts.get(96, True), ink)
    else:
        centered(d, 180, "CPU", fonts.get(22, True), dim)
        centered(d, 238, "%d%%" % round(values[0]), fonts.get(96, True), ink)
    temps = []
    if isinstance(cpu_temp, (int, float)):
        temps.append("CPU %d°" % round(cpu_temp))
    if isinstance(gpu_temp, (int, float)):
        temps.append("GPU %d°" % round(gpu_temp))
    if temps:
        centered(d, 300, " · ".join(temps), fonts.get(22), dim)
    return key, finish(img)


def nucleo_summary(now):
    """Núcleo's summary of the day, for ten minutes after it comes."""
    s = read_json(NUCLEO_SUMMARY)
    if not isinstance(s, dict) or s.get("kind") != "summary":
        return None
    try:
        age = now - os.path.getmtime(NUCLEO_SUMMARY)
    except OSError:
        return None
    return s if 0 <= age <= SUMMARY_SECONDS else None


def face_summary(fonts, t, s, known=None):
    """The day: time played (the ring fills over eight hours), the peak and the culprits."""
    def whole(v):
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else 0
    game, live, culprits = whole(s.get("game")), whole(s.get("live")), whole(s.get("culprits"))
    peak = s.get("peak") if isinstance(s.get("peak"), (int, float)) else None
    key = ("summary", s.get("day"), game // 60, live // 60, culprits, peak)
    if key == known:
        return key, None
    img, d = canvas()
    arc(d, 212, 22, -90, 360, RING_BG)
    shown = game or live
    if shown:
        arc(d, 212, 22, -90, max(1.0, 360 * min(1.0, shown / (8 * 3600))), TEXT)
    centered(d, 150, t.get("face.summary.title", "today").upper(), fonts.get(22, True), DIM)
    centered(d, 222, "%dh%02d" % (shown // 3600, shown // 60 % 60), fonts.get(84, True), TEXT)
    centered(d, 278, t.get("face.summary.game" if game else "face.summary.live" if live else "face.summary.none",
                           "played"), fonts.get(22), DIM)
    lines = []
    if peak is not None:
        lines.append(t.get("face.summary.peak", "peak %d°").replace("%d", str(round(peak))))
    lines.append(t.get("face.summary.culprits", "culprits: %d").replace("%d", str(culprits)))
    centered(d, 328, " · ".join(lines), fonts.get(20), DIM)
    return key, finish(img)


def nucleo_installed():
    return os.path.isfile(NUCLEO_MANIFEST)


def nucleo_wants_top():
    """The warnings Núcleo wants on the mini screen now (its own switch decides)."""
    data = read_json(NUCLEO_ALERT)
    if not isinstance(data, dict) or (data.get("show") or {}).get("mini") is not True:
        return set()
    return {o["key"] for o in data.get("over") or [] if isinstance(o, dict) and isinstance(o.get("key"), str)}


# ---------- Files ----------

def face_path(name):
    return os.path.join(OUT_DIR, name + ".png")


def save(img, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".esfera-", suffix=".png")
    try:
        with os.fdopen(fd, "wb") as f:
            img.save(f, "PNG", optimize=False)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def lcd_settings():
    cp = configparser.ConfigParser()
    cp.optionxform = str
    try:
        cp.read(LCD_SETTINGS, encoding="utf-8")
        return dict(cp["settings"]) if cp.has_section("settings") else {}
    except (OSError, configparser.Error):
        return {}


def face_of(path):
    for name in FACES:
        if path == face_path(name):
            return name
    return None


def showing_now():
    """What the service has on the screen now (it may come from a playlist), or None if it doesn't say."""
    e = read_json(SHOWING)
    return e.get("archivo") if isinstance(e, dict) and isinstance(e.get("archivo"), str) else None


def active_face(settings, showing=None):
    """The face on the screen. First what the service says; if it says nothing
    (an older version, or stopped), what's on top or what was picked."""
    if showing:
        return face_of(showing)
    return face_of(settings.get("Encima") or "") or face_of(settings.get("ResPath", ""))


def load_state():
    s = read_json(STATE_FILE)
    s = s if isinstance(s, dict) else {}
    low = s.get("lowShownAt")
    return {"musicOverlay": s.get("musicOverlay") is True,
            "previous": s.get("previous") if isinstance(s.get("previous"), str) else "",
            "lowShownAt": low if isinstance(low, (int, float)) else 0}


def save_state(state):
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=STATE_DIR, prefix=".esferas-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state, f)
        os.replace(tmp, STATE_FILE)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def cli(*args):
    """Runs the minipantalla CLI. True if it went well."""
    if not os.access(TOOL, os.X_OK):
        return False
    try:
        return subprocess.run([TOOL, *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=20, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def put(path, fit):
    """Asks the minipantalla CLI to send path."""
    args = ["poner", path]
    if fit in ("cover", "contain", "stretch"):
        args += ["--fit", fit]
    cli(*args)


# ---------- Service ----------

def run():
    parent = os.getppid()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    fonts, stats, music = Fonts(), Stats(), Music()
    t = catalog()
    lang_ver = lang_stamp()
    keys, drawn_at = {}, {}
    playing, music_at, silent_since = None, 0.0, None
    first, put_at, theme = True, 0.0, False
    music_face = face_path("musica")
    mouse_face = face_path("raton")
    nucleo_face = face_path("nucleo")
    nucleo_top = set()     # the Núcleo warnings it went on top for
    battery, battery_at, low_until = None, -BATTERY_EVERY, 0.0
    try:
      while os.getppid() == parent:
        now = time.time()
        redraw_all = first
        stamp = theme_stamp()
        if stamp != theme:                     # new theme: every face in its colors
            theme = stamp
            load_palette()
            keys.clear()
            redraw_all = True
        cur_lang = lang_stamp()
        if cur_lang != lang_ver:               # language switched: reload strings
            lang_ver = cur_lang
            t = catalog()
            keys.clear()
            redraw_all = True
        settings = lcd_settings()
        active = active_face(settings, showing_now())
        state = load_state()
        on_top = settings.get("Encima", "") == music_face

        if state["musicOverlay"] or active == "musica" or first:
            if first or music.due(now, music_at, active == "musica"):
                playing, music_at = music.now_playing(), now
        want_on_top = False
        # A Núcleo warning goes above everything, music included, while it lasts.
        hot = nucleo_wants_top() if nucleo_installed() else set()
        if hot and (hot - nucleo_top or settings.get("Encima", "") != nucleo_face):
            if hot - nucleo_top:        # a new one: up, drawn in its warning colors first
                keys.pop("nucleo", None)
                key, img = face_nucleo(fonts, t, stats, now, None)
                save(img, nucleo_face)
                keys["nucleo"] = key
                if cli("encima", nucleo_face):
                    active = "nucleo"
            nucleo_top = hot
        elif not hot and nucleo_top:
            nucleo_top = set()
            if settings.get("Encima", "") == nucleo_face:
                cli("encima", "--quitar")
        if nucleo_top:
            pass                        # the music waits for the warning to end
        elif state["musicOverlay"]:
            if playing:
                silent_since = None
                if active != "musica":
                    active, want_on_top = "musica", True
                    keys.pop("musica", None)   # up to date before it goes up
            else:
                silent_since = silent_since or now
                if now - silent_since >= MUSIC_GONE_SECONDS:
                    if on_top:
                        cli("encima", "--quitar")
                    elif state["previous"] and settings.get("ResPath") == music_face:   # a CLI without `encima`
                        put(state["previous"], settings.get("Fit"))
                        state["previous"] = ""
                        save_state(state)
        elif on_top:                           # "what's playing" turned off with the music on top
            cli("encima", "--quitar")

        # The mouse battery: once a minute, and on top for a few seconds when it
        # gets low, once per charge (not over the music, which has its own rule).
        if now - battery_at >= BATTERY_EVERY:
            battery, battery_at = mouse_battery(), now
        low = (battery and not battery["charging"] and battery["percent"] <= LOW_BATTERY
               and now - battery["at"] < 3600)
        if low and state["lowShownAt"] <= battery["lastCharge"] \
                and not settings.get("Encima") and not want_on_top:
            state["lowShownAt"] = now
            save_state(state)
            keys.pop("raton", None)
            key, img = face_mouse(fonts, t, stats, now, None, battery)
            save(img, mouse_face)
            keys["raton"] = key
            if cli("encima", mouse_face):
                low_until = now + LOW_ON_TOP_SECONDS
        if low_until and now >= low_until:
            low_until = 0.0
            if settings.get("Encima", "") == mouse_face:
                cli("encima", "--quitar")

        stats.update(active in ("reloj", "sistema"))
        faces = FACES if nucleo_installed() else tuple(f for f in FACES if f != "nucleo")
        todo = faces if redraw_all else ([active] if active in faces else [])
        for name in todo:
            if name in ("sistema", "nucleo") and not redraw_all and now - drawn_at.get(name, 0) < LIVE_EVERY:
                continue
            # Each face works out its key first and is drawn only if it changed:
            # drawing it at K times the size and scaling down is what costs.
            known = keys.get(name)
            if name == "reloj":
                key, img = face_clock(fonts, t, stats, now, known)
            elif name == "sistema":
                key, img = face_system(fonts, t, stats, now, known)
            elif name == "claude":
                key, img = face_claude(fonts, t, stats, now, known)
            elif name == "claudito":
                key, img = face_claudito(fonts, t, stats, now, known)
            elif name == "pomodoro":
                key, img = face_pomodoro(fonts, t, stats, now, known)
            elif name == "mundo":
                key, img = face_world(fonts, t, stats, now, known)
            elif name == "raton":
                key, img = face_mouse(fonts, t, stats, now, known, battery)
            elif name == "nucleo":
                key, img = face_nucleo(fonts, t, stats, now, known)
            else:
                art = music.artwork(playing["art"]) if playing and playing["art"] else None
                key, img = face_music(fonts, t, stats, now, playing, art, known)
            if img is not None:
                save(img, face_path(name))
                keys[name] = key
                drawn_at[name] = now
        if want_on_top and now - put_at >= 10:     # don't retry every second
            if not cli("encima", music_face):      # an older CLI without `encima`: the old way
                state["previous"] = settings.get("ResPath", "")
                save_state(state)
                put(music_face, "cover")
            put_at = now
        first = False
        time.sleep(TICK)
    finally:
        if stats.nvidia and stats.nvidia is not False:
            stats.nvidia.terminate()
            try:
                stats.nvidia.wait(timeout=2)
            except subprocess.TimeoutExpired:
                stats.nvidia.kill()


def main(argv):
    if not argv:
        run()
        return 0
    if argv[0] == "set" and len(argv) == 3 and argv[1] == "musicOverlay" and argv[2] in ("on", "off"):
        state = load_state()
        state["musicOverlay"] = argv[2] == "on"
        save_state(state)
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        pass
